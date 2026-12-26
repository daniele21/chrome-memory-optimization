"""Offline cross-campaign inventory. Pareto comparisons only within identical baseline + protocol."""
import hashlib
import html
import json
from pathlib import Path


def pareto(points):
    """Lower footprint, latency and CPU is better; equal points stay tied."""
    return [p for p in points if not any(
        all(q[k]<=p[k] for k in ("idle","latency","cpu")) and
        any(q[k]<p[k] for k in ("idle","latency","cpu")) for q in points if q is not p)]


def dashboard(root, output, loader, comparator):
    root,output=Path(root).resolve(),Path(output).resolve()
    if output.exists():
        raise ValueError("Dashboard output already exists")
    groups={}
    other=[]
    for run in sorted(root.iterdir()):
        if not run.is_dir() or not (run/"campaign.json").is_file():
            continue
        manifests=[]
        try:
            manifests=loader(run)
            cal=run/"calibration-manifests.json"
            result=comparator(manifests,calibration=json.loads(cal.read_text()) if cal.exists() else None)
        except (ValueError,TypeError,KeyError,OSError) as exc:
            result={"status":"INCONCLUSIVE","reasons":["Invalid persisted evidence"]}
        if not manifests or result.get("status")!="PASS_SCREENING":
            other.append((run.name,result["status"]))
            continue
        a=next(m for m in manifests if m["variant"]=="A")
        ident={"host":a["host"],"metric":a["metric"],"upstream":a["upstream"],
               "browser_product":a["browser_product"],"harness":a["harness_hash"],
               "workload":a["workload_hash"],"binary":a["binary_sha256"],"flags":a["flags"],
               "build":a["build_id"],"config":{k:v for k,v in a["config"].items()
                                              if k not in {"experiment","pairs_planned"}}}
        group=hashlib.sha256(json.dumps(ident,sort_keys=True).encode()).hexdigest()[:12]
        metrics=result["metrics"]
        p={"name":run.name,"experiment":a["config"]["experiment"],
           "idle":metrics["idle_mib"]["B"],"latency":metrics["latency_p95_ms"]["B"],
           "cpu":metrics["observed_cpu_s"]["B"],"delta_mib":metrics["idle_mib"]["paired_delta"]}
        groups.setdefault(group,{"label":a["config"]["scenario"],"points":[]})["points"].append(p)
    esc=lambda t:html.escape(str(t))
    sections=[]
    for key,group in groups.items():
        front={p["name"] for p in pareto(group["points"])}
        rows="".join(f"<tr><td>{esc(p['name'])}</td><td>{esc(p['experiment'])}</td>"
                     f"<td>{p['idle']:.1f}</td><td>{p['delta_mib']:+.1f}</td>"
                     f"<td>{p['latency']:.1f}</td><td>{p['cpu']:.2f}</td>"
                     f"<td>{'Pareto' if p['name'] in front else 'Dominated'}</td></tr>" for p in group["points"])
        sections.append(f"<h2>{esc(group['label'])} · {key}</h2><table><tr><th>Campaign</th><th>Treatment</th>"
                        f"<th>Idle MiB</th><th>Paired Δ MiB</th><th>p95 ms</th><th>CPU s</th><th>Frontier</th></tr>{rows}</table>")
    other_rows="".join(f"<tr><td>{esc(name)}</td><td>{esc(status)}</td></tr>" for name,status in other)
    output.parent.mkdir(parents=True,exist_ok=True)
    with output.open("x") as f:
        f.write("""<!doctype html><meta charset="utf-8"><title>MemoryLab experiments</title><style>
body{font:15px system-ui;max-width:1060px;margin:32px auto;padding:0 16px;color:#192630}
table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}th,td{text-align:right;padding:10px;border-bottom:1px solid #dfe5e8}
th:first-child,td:first-child{text-align:left}h2{font-size:20px}</style>
<h1>Chromium memory experiment ledger</h1><p>Only screened candidates with identical baseline, host, workload and protocol share a Pareto frontier. Lower footprint, input latency and observed CPU are better. Screening is not confirmed runtime activation.</p>"""+
                ("".join(sections) or "<p>No comparable screened candidate groups.</p>")+
                "<h2>Other campaigns</h2><table><tr><th>Campaign</th><th>Status</th></tr>"+other_rows+"</table>")
    return {"groups":len(groups),"other":len(other)}
