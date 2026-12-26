"""CLI: monitor a live Mac, run isolated A/B campaigns, regenerate reports."""
import argparse
import json
import platform
import re
import time
import uuid
from pathlib import Path

from .analysis import compare, write_report, summarize
from .diagnostics import extract, extract_events, timeline
from .source import EXPERIMENTS, treatment, patch_source, build_receipt, digest
from .coload import endpoint
from .dashboard import dashboard
from .runner import run_one, host_identity
from .telemetry import ProcessReader, aggregate, live_chrome_processes, system_sample, command, MIB



def bounded_number(value, lo, hi, kind):
    v = kind(value)
    if not lo <= v <= hi:
        raise argparse.ArgumentTypeError(f"Expected {lo}..{hi}")
    return v


def validate_binary(path):
    p = Path(path).expanduser().resolve()
    if not p.is_file():
        raise ValueError(f"Browser executable not found: {p}")
    return p


def preflight(args):
    a = validate_binary(args.baseline)
    b = validate_binary(args.candidate or args.baseline)
    if bool(args.llm_url)!=bool(args.llm_model):
        raise ValueError("Provide both --llm-url and --llm-model")
    if args.llm_url:
        endpoint(args.llm_url)
    if args.scenario in {"js-churn","image-cache","gpu-shader"} and args.tabs*args.units>512:
        raise ValueError("Special workload cap: tabs * units <= 512")
    if args.tabs * args.payload_mib > 2048:
        raise ValueError("Synthetic payload exceeds 2048 MiB safety cap")
    if args.idle_s < 2*args.interval_s:
        raise ValueError("Idle duration must allow at least three samples")
    flags_a, flags_b = [], []
    upstream = args.upstream
    state, patch_hash = None, None
    if args.experiment not in {"aa","custom-build"}:
        if a != b or not args.source_dir:
            raise ValueError("Feature experiments require one identical executable and --source-dir")
        flags_a,flags_b,pinned,state,patch_hash=treatment(args.source_dir,args.experiment,args.pressure)
        if args.upstream not in ("stock",pinned):
            raise ValueError("--upstream does not match pinned revision")
        upstream=pinned
    elif args.experiment == "custom-build":
        if a == b or not re.fullmatch(r"[a-fA-F0-9]{40}", upstream):
            raise ValueError("custom-build requires distinct executables and full --upstream commit SHA")
        if not args.build_a or not args.build_b or args.build_a == args.build_b:
            raise ValueError("Provide distinct --build-a / --build-b identifiers (patch/build provenance)")
    elif a != b:
        raise ValueError("AA calibration requires the same executable")
    if args.build_receipt:
        receipt=json.loads(Path(args.build_receipt).read_text())
        if (receipt.get("binary_sha256")!=digest(a) or receipt.get("upstream")!=upstream
            or receipt.get("source_state")!=state or receipt.get("patch_sha256")!=patch_hash or a!=b):
            raise ValueError("Build receipt does not match the candidate source/binary")
        args.build_a=args.build_b="gn:"+receipt["gn_args_sha256"]+":"+receipt["binary_sha256"]
    return a, b, flags_a, flags_b, upstream, state, patch_hash


def campaign(args):
    a,b,flags_a,flags_b,upstream,state,patch_hash = preflight(args)
    calibration=load_manifests(Path(args.calibration)) if args.calibration else None
    if calibration is not None and compare(calibration)["status"]!="CALIBRATION":
        raise ValueError("Calibration must be a complete qualifying A/A campaign")
    out = Path(args.output)
    out.mkdir(parents=True, exist_ok=False)
    config = {k:getattr(args,k) for k in ("scenario","tabs","payload_mib","nodes",
                                         "idle_s","interval_s","probes","headless","trace","experiment","pressure","units","llm_url","llm_model","llm_tokens","llm_requests")}
    config["rest_s"] = args.rest_s
    config["source_state"],config["patch_sha256"] = state,patch_hash
    config["build_receipt_verified"] = bool(args.build_receipt)
    config["pairs_planned"] = args.pairs
    identifier = uuid.uuid4().hex
    (out/"campaign.json").write_text(json.dumps({"id":identifier,"config":config,
                                                  "host":host_identity(),"upstream":upstream}, indent=2))
    if args.build_receipt:
        (out/"build-receipt.json").write_text(Path(args.build_receipt).read_text())
    if calibration is not None:
        (out/"calibration-manifests.json").write_text(json.dumps(calibration, indent=2))
    manifests = []
    for pair in range(1,args.pairs+1):
        order = ["A","B"] if pair%2 else ["B","A"]
        for pos,variant in enumerate(order,1):
            if manifests and args.rest_s:
                time.sleep(args.rest_s)
            m = run_one(out/f"pair-{pair:02d}-{variant}", a if variant=="A" else b,
                        variant, pair, pos, identifier, config, flags_a if variant=="A" else flags_b,
                        upstream, (args.build_a if variant=="A" or (args.experiment=="aa" or args.experiment.endswith("-aa")) else args.build_b) or
                        ("reported-"+upstream))
            manifests.append(m)
            if m["status"] != "complete":
                write_report(compare(manifests,calibration=calibration), out)
                return 2
    result = compare(manifests,calibration=calibration)
    write_report(result,out)
    print(f"{result['status']}: {out/'report.html'}")
    return 0 if result["status"] in {"PASS_SCREENING","CALIBRATION","DIAGNOSTIC_ONLY"} else 2


def load_manifests(out):
    manifests = []
    for p in sorted(out.glob("pair-*/manifest.json")):
        m=json.loads(p.read_text())
        if m.get("status")=="complete":
            try:
                if m["config"].get("build_receipt_verified"):
                    receipt=json.loads((out/"build-receipt.json").read_text())
                    if (receipt.get("binary_sha256")!=m["binary_sha256"] or receipt.get("upstream")!=m["upstream"]
                        or receipt.get("patch_sha256")!=m["config"].get("patch_sha256")
                        or receipt.get("source_state")!=m["config"].get("source_state")
                        or m["build_id"]!="gn:"+receipt["gn_args_sha256"]+":"+receipt["binary_sha256"]):
                        raise ValueError("Build receipt mismatch")
                samples=[json.loads(line) for line in (p.parent/"samples.jsonl").read_text().splitlines()]
                latency=json.loads((p.parent/"latencies.json").read_text())
                checks=json.loads((p.parent/"page-checks.json").read_text())
                ok=(len(checks)==m["config"]["tabs"] and all(c["before"]==c["after"] and c["state_ok"] for c in checks))
                llm=json.loads((p.parent/"llm.json").read_text()) if m["config"].get("llm_url") else None
                rebuilt=summarize(samples,latency,ok,llm=llm)
                if rebuilt!=m["summary"]:
                    raise ValueError("Raw data does not reproduce summary")
            except (OSError,ValueError,KeyError,TypeError):
                m["status"]="invalid-evidence"
        manifests.append(m)
    return manifests


def report(args):
    out=Path(args.campaign)
    manifests=load_manifests(out)
    archive=out/"calibration-manifests.json"
    calibration=json.loads(archive.read_text()) if archive.exists() else None
    result = compare(manifests,calibration=calibration)
    write_report(result,out)
    print(result["status"], out/"report.html")
    return 0 if result["status"] in {"PASS_SCREENING","CALIBRATION","DIAGNOSTIC_ONLY"} else 2


def monitor(args):
    if platform.system()!="Darwin":
        raise ValueError("Live monitor supports macOS only")
    output=Path(args.output)
    output.mkdir(parents=True,exist_ok=False)
    reader=ProcessReader()
    start=time.monotonic()
    rows=[]
    with (output/"monitor.jsonl").open("w") as f:
        while True:
            s=aggregate(live_chrome_processes(),reader)
            s.update({"t_s":round(time.monotonic()-start,3),"system":system_sample()})
            rows.append(s)
            f.write(json.dumps(s)+"\n")
            f.flush()
            total=s["footprint_bytes"]
            print(f"{s['t_s']:7.1f}s  "
                  + (f"{total/MIB:.0f} MiB" if total is not None else "N/A (incomplete/no Chrome)")
                  + "  " + ", ".join(f"{k}={v/MIB:.0f} MiB" for k,v in sorted(s["by_type_bytes"].items())),
                  flush=True)
            remain=args.seconds-(time.monotonic()-start)
            if remain<=0:
                break
            time.sleep(min(remain,args.interval_s))
    timeline(rows,output/"timeline.html")
    print(output/"monitor.jsonl")
    return 0


def inspect_trace(args):
    count=extract(args.trace,args.output)
    print(f"{count} allocator scalar rows; do not sum overlapping allocator nodes")
    return 0


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest="action",required=True)
    p=sub.add_parser("campaign")
    p.add_argument("--baseline",required=True,help="Absolute browser executable (not .app)")
    p.add_argument("--candidate")
    p.add_argument("--experiment",choices=EXPERIMENTS,default="aa")
    p.add_argument("--upstream",default="stock")
    p.add_argument("--source-dir")
    p.add_argument("--calibration",help="Completed matching A/A campaign (required for candidate PASS_SCREENING)")
    p.add_argument("--build-a")
    p.add_argument("--build-receipt",help="Verified local build-receipt JSON for single-binary feature experiments")
    p.add_argument("--build-b")
    p.add_argument("--output",required=True)
    p.add_argument("--scenario",choices=["multi-tab","multi-window","release","js-churn","image-cache","gpu-shader"],default="release")
    p.add_argument("--pairs",type=lambda s:bounded_number(s,1,30,int),default=5)
    p.add_argument("--tabs",type=lambda s:bounded_number(s,1,32,int),default=8)
    p.add_argument("--payload-mib",type=lambda s:bounded_number(s,1,256,int),default=32)
    p.add_argument("--nodes",type=lambda s:bounded_number(s,0,10000,int),default=2000)
    p.add_argument("--idle-s",type=lambda s:bounded_number(s,2,900,float),default=60)
    p.add_argument("--interval-s",type=lambda s:bounded_number(s,.5,30,float),default=5)
    p.add_argument("--rest-s",type=lambda s:bounded_number(s,0,600,float),default=15)
    p.add_argument("--probes",type=lambda s:bounded_number(s,5,50,int),default=5)
    p.add_argument("--pressure",choices=["none","moderate","critical"],default="none",
                   help="Simulated CDP browser memory pressure (not OS memory pressure)")
    p.add_argument("--units",type=lambda s:bounded_number(s,1,128,int),default=24,
                   help="Object chunks / image resources / shader programs per tab")
    p.add_argument("--llm-url",help="Optional loopback OpenAI-compatible base URL, e.g. http://127.0.0.1:1235/v1")
    p.add_argument("--llm-model")
    p.add_argument("--llm-tokens",type=lambda s:bounded_number(s,8,512,int),default=64)
    p.add_argument("--llm-requests",type=lambda s:bounded_number(s,1,5,int),default=2)
    p.add_argument("--headless",action="store_true")
    p.add_argument("--trace",action="store_true",help="Diagnostic MemoryInfra trace; never qualifies")
    p.set_defaults(fn=campaign)
    p=sub.add_parser("report")
    p.add_argument("campaign")
    p.set_defaults(fn=report)
    p=sub.add_parser("monitor")
    p.add_argument("--output",required=True)
    p.add_argument("--seconds",type=lambda s:bounded_number(s,1,7200,float),default=60)
    p.add_argument("--interval-s",type=lambda s:bounded_number(s,.5,30,float),default=5)
    p.set_defaults(fn=monitor)
    p=sub.add_parser("inspect-trace")
    p.add_argument("trace")
    p.add_argument("--output",required=True)
    p.set_defaults(fn=inspect_trace)
    p=sub.add_parser("source")
    p.add_argument("operation",choices=["status","apply","revert"])
    p.add_argument("--source-dir",required=True)
    p.set_defaults(fn=lambda a: (print(patch_source(a.source_dir,a.operation)) or 0))
    p=sub.add_parser("build-receipt")
    p.add_argument("--source-dir",required=True)
    p.add_argument("--output-dir",required=True)
    p.set_defaults(fn=lambda a: (print(build_receipt(a.source_dir,a.output_dir)["binary_sha256"]) or 0))
    p=sub.add_parser("inspect-events")
    p.add_argument("trace")
    p.add_argument("--output",required=True)
    p.set_defaults(fn=lambda a: (print(extract_events(a.trace,a.output)["counts"]) or 0))
    p=sub.add_parser("dashboard")
    p.add_argument("--results",required=True)
    p.add_argument("--output",required=True)
    p.set_defaults(fn=lambda a: (print(dashboard(a.results,a.output,load_manifests,compare)) or 0))
    args=parser.parse_args()
    try:
        return args.fn(args)
    except (ValueError,OSError,RuntimeError) as exc:
        parser.exit(2, f"Error: {exc}\n")


if __name__=="__main__":
    raise SystemExit(main())
