"""Isolated browser runner, raw telemetry, CDP MemoryInfra traces."""
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import platform
import subprocess
import tempfile
import time
from pathlib import Path

from . import __version__
from .analysis import summarize
from .diagnostics import timeline
from .telemetry import ProcessReader, aggregate, command, system_sample, MIB
from .workload import PAGE, local_server
from .coload import requests as llm_requests


def sha(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1024*1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def harness_hash():
    digest = hashlib.sha256()
    for path in sorted(Path(__file__).parent.glob("*.py")):
        digest.update(path.name.encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def host_identity():
    system = platform.system()
    machine = command("sysctl", "-n", "hw.model") if system == "Darwin" else platform.machine()
    ram = command("sysctl", "-n", "hw.memsize") if system == "Darwin" else None
    # Avoid exposing raw hostname, serial number or account information.
    host_token = hashlib.sha256(platform.node().encode()).hexdigest()[:16]
    return {"os": system, "release": platform.release(), "arch": platform.machine(),
            "model": machine, "ram_bytes": int(ram) if ram and ram.isdigit() else None,
            "host_token": host_token}


def wait_for_port(proc, directory, seconds=25):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"Browser exited during startup ({proc.returncode})")
        try:
            port = int((Path(directory)/"DevToolsActivePort").read_text().splitlines()[0])
            if 1 <= port <= 65535:
                return port
        except (OSError, ValueError, IndexError):
            pass
        time.sleep(.1)
    raise RuntimeError("Timed out waiting for isolated DevTools endpoint")


def stop_browser(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)


class Trace:
    def __init__(self, cdp, path):
        self.cdp, self.path, self.dumps = cdp, path, []
        self.end_event = None

    def start(self):
        self.cdp.on("Tracing.tracingComplete", self.complete)
        self.cdp.send("Tracing.start", {
            "transferMode": "ReturnAsStream", "streamFormat": "json",
            "traceConfig": {"includedCategories": ["disabled-by-default-memory-infra",
                                                 "memory-infra", "base", "v8", "blink", "gpu", "memory", "disabled-by-default-v8.gc"],
                            "recordMode": "recordUntilFull",
                            "traceBufferSizeInKb": 65536}})

    def complete(self, event):
        self.end_event = event

    def dump(self, phase):
        reply = self.cdp.send("Tracing.requestMemoryDump", {"levelOfDetail": "detailed",
                                                            "deterministic": False})
        self.dumps.append({"phase": phase, **reply})
        if not reply.get("success"):
            raise RuntimeError(f"MemoryInfra dump unsuccessful: {phase}")

    def finish(self, page):
        self.cdp.send("Tracing.end")
        end = time.monotonic() + 30
        while self.end_event is None and time.monotonic() < end:
            page.wait_for_timeout(100)
        event = self.end_event or {}
        if event.get("dataLossOccurred") or not event.get("stream"):
            raise RuntimeError("Trace missing stream or data loss reported")
        handle = event["stream"]
        try:
            with self.path.open("wb") as f:
                while True:
                    data = self.cdp.send("IO.read", {"handle": handle, "size": 512*1024})
                    chunk = data.get("data", "")
                    f.write(base64.b64decode(chunk) if data.get("base64Encoded") else chunk.encode())
                    if data.get("eof"):
                        break
        finally:
            self.cdp.send("IO.close", {"handle": handle})
        self.path.with_name("dump-index.json").write_text(json.dumps(self.dumps, indent=2))


def make_page(context, cdp, scenario, i):
    if scenario == "multi-window" and i > 0:
        with context.expect_page(timeout=10000) as event:
            cdp.send("Target.createTarget", {"url":"about:blank", "newWindow":True})
        return event.value
    return context.new_page()


def run_one(path, binary, variant, pair, position, campaign, config, flags, upstream, build_id):
    from playwright.sync_api import sync_playwright
    path = Path(path)
    path.mkdir(parents=True, exist_ok=False)
    reader = ProcessReader()
    manifest = {"schema": 1, "harness_version": __version__, "harness_hash": harness_hash(),
                "campaign": campaign, "pair": pair, "position": position, "variant": variant,
                "host": host_identity(), "workload_hash": hashlib.sha256(PAGE.encode()).hexdigest(),
                "config": config, "upstream": upstream, "build_id": build_id,
                "binary_sha256": sha(binary), "flags": flags, "metric": reader.metric,
                "trace": config["trace"], "headless": config["headless"], "status": "running"}
    target = path/"manifest.json"
    target.write_text(json.dumps(manifest, indent=2))
    samples, latencies, checks, page_checks = [], [], [], []
    llm=[]
    start = time.monotonic()

    def sample(cdp, phase, f):
        reading = aggregate(cdp.send("SystemInfo.getProcessInfo")["processInfo"], reader)
        reading.update({"phase": phase, "t_s": round(time.monotonic()-start, 3),
                        "system": system_sample()})
        samples.append(reading)
        f.write(json.dumps(reading, allow_nan=False)+"\n")
        f.flush()
        value = reading["footprint_bytes"]
        msg = f"{value/MIB:.0f} MiB" if value is not None else "INCOMPLETE"
        print(f"[{pair}/{variant}] {phase:12} {reading['t_s']:6.1f}s  {msg} "
              f"({reading['measured_processes']}/{reading['expected_processes']} processes)", flush=True)

    try:
        with tempfile.TemporaryDirectory(prefix="memorylab-profile-") as profile, local_server() as port:
            # Raw browser stderr can contain paths; keep private and outside tracked results.
            with tempfile.TemporaryFile() as logs, (path/"samples.jsonl").open("w") as raw:
                args = [str(binary), f"--user-data-dir={profile}", "--remote-debugging-port=0",
                        "--remote-debugging-address=127.0.0.1", "--no-first-run",
                        "--no-default-browser-check", "--disable-background-networking", *flags]
                if config["headless"]:
                    args += ["--headless=new"]
                args += ["about:blank"]
                proc = subprocess.Popen(args, stdout=logs, stderr=logs)
                try:
                    debug_port = wait_for_port(proc, profile)
                    with sync_playwright() as pw:
                        browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{debug_port}", timeout=15000)
                        cdp = browser.new_browser_cdp_session()
                        manifest["browser_product"] = cdp.send("Browser.getVersion")["product"]
                        target.write_text(json.dumps(manifest, indent=2))
                        ctx = browser.contexts[0]
                        ctx.set_default_timeout(10000)
                        original_pages = list(ctx.pages)
                        trace = Trace(cdp, path/"trace.json") if config["trace"] else None
                        if trace:
                            trace.start()
                        sample(cdp, "startup", raw)
                        pages, expected = [], []
                        for i in range(config["tabs"]):
                            page = make_page(ctx, cdp, config["scenario"], i)
                            url = f"http://127.0.0.1:{port}/?page={i}"
                            # A new window does not imply a new renderer. Record actual process topology.
                            page.goto(url, wait_until="load")
                            page.evaluate("([mb,nodes]) => allocateLab(mb,nodes)",
                                          [config["payload_mib"], config["nodes"]])
                            if config["scenario"]=="js-churn":
                                page.evaluate("units => objectsLab(units)",config["units"])
                            if config["scenario"]=="image-cache":
                                page.evaluate("units => imagesLab(units)",config["units"])
                            if config["scenario"]=="gpu-shader":
                                page.evaluate("units => shadersLab(units)",config["units"])
                            pages.append(page)
                            expected.append(page.evaluate("stateLab()"))
                            sample(cdp, "loading", raw)
                        window_ids = []
                        if not config["headless"]:
                            for page in pages:
                                session=ctx.new_cdp_session(page)
                                target_id=session.send("Target.getTargetInfo")["targetInfo"]["targetId"]
                                session.detach()
                                window_ids.append(cdp.send("Browser.getWindowForTarget",
                                                           {"targetId":target_id})["windowId"])
                            desired = config["tabs"] if config["scenario"]=="multi-window" else 1
                            if len(set(window_ids)) != desired:
                                raise RuntimeError("Browser did not create the requested window layout")
                        manifest["window_ids"] = window_ids
                        for page in original_pages:
                            if not page.is_closed():
                                page.close()
                        pages[-1].bring_to_front()
                        sample(cdp, "loaded", raw)
                        if trace:
                            trace.dump("loaded")
                        if config["scenario"] == "release":
                            for page in pages:
                                page.evaluate("releaseLab()")
                            expected = [page.evaluate("stateLab()") for page in pages]
                            sample(cdp, "released", raw)
                            if trace:
                                trace.dump("released")
                        if config.get("pressure","none")!="none":
                            session=ctx.new_cdp_session(pages[-1])
                            try:
                                session.send("Memory.simulatePressureNotification",{"level":config["pressure"]})
                            finally:
                                session.detach()
                            sample(cdp,"sim_pressure",raw)
                            if trace:
                                trace.dump("sim_pressure")
                        idle_until = time.monotonic() + config["idle_s"]
                        while True:
                            sample(cdp, "idle", raw)
                            remaining = idle_until-time.monotonic()
                            if remaining <= 0:
                                break
                            pages[-1].wait_for_timeout(1000*min(config["interval_s"], remaining))
                        if trace:
                            trace.dump("idle")
                        if config.get("llm_url"):
                            # Server must already be running with the exact selected model loaded.
                            # Only the HTTP request is concurrent; browser CDP stays on its own sequence.
                            with ThreadPoolExecutor(max_workers=1) as pool:
                                future=pool.submit(llm_requests,config["llm_url"],config["llm_model"],
                                                   config["llm_tokens"],config["llm_requests"])
                                while not future.done():
                                    sample(cdp,"coload",raw)
                                    pages[-1].wait_for_timeout(1000*config["interval_s"])
                                llm=future.result()
                                sample(cdp,"coload",raw)
                            if trace:
                                trace.dump("coload")
                        # Reactivate and verify every page's identity/state; never hide reloads.
                        for page, before in zip(pages, expected):
                            page.bring_to_front()
                            after = page.evaluate("typeof stateLab === 'function' ? stateLab() : null")
                            ok = after == before
                            checks.append(ok)
                            page_checks.append({"page":len(page_checks), "before":before, "after":after, "state_ok":ok})
                            if not ok:
                                raise RuntimeError("Page reloaded or state changed")
                            for _ in range(config["probes"]):
                                t = time.perf_counter()
                                page.locator("#ping").click(timeout=5000)
                                latencies.append((time.perf_counter()-t)*1000)
                            if page.evaluate("lab.ticks") != config["probes"]:
                                raise RuntimeError("Interaction probe did not update state")
                            sample(cdp, "reactivate", raw)
                        if trace:
                            trace.dump("end")
                            trace.finish(pages[-1])
                        # Disconnect Playwright; terminate only this owned browser in finally.
                        browser.close()
                finally:
                    stop_browser(proc)
        manifest["summary"] = summarize(samples, latencies, all(checks) and len(checks)==config["tabs"],
                                        llm=llm if config.get("llm_url") else None)
        manifest["status"] = "complete"
    except (Exception, KeyboardInterrupt) as exc:
        # Keep raw partial data, but do not claim a successful measurement.
        manifest["status"] = "failed"
        manifest["error"] = type(exc).__name__ + ": " + str(exc)[:600]
        print(f"FAILED {pair}/{variant}: {manifest['error']}", flush=True)
        if isinstance(exc, KeyboardInterrupt):
            raise
    finally:
        (path/"latencies.json").write_text(json.dumps(latencies))
        if config.get("llm_url"):
            (path/"llm.json").write_text(json.dumps(llm,indent=2))
        (path/"page-checks.json").write_text(json.dumps(page_checks, indent=2))
        target.write_text(json.dumps(manifest, indent=2, allow_nan=False))
        timeline(samples, path/"timeline.html")
    return manifest
