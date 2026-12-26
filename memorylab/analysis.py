"""Reproducible, fail-closed paired comparison; no claim of statistical proof."""
import html
import json
import math
import statistics
from pathlib import Path

MIB = 1024**2
RULES = {"min_pairs": 5, "min_idle_saving_pct": 5, "min_idle_saving_mib": 64,
         "max_latency_regression_pct": 10, "latency_floor_ms": 10,
         "max_cpu_regression_pct": 10, "cpu_floor_s": 0.2,
         "max_peak_regression_pct": 5, "peak_floor_mib": 32,
         "min_positive_pair_fraction": 0.8}


def quantile(values, q):
    if not values:
        raise ValueError("empty sample")
    ordered = sorted(values)
    i = (len(ordered) - 1) * q
    lo = int(i)
    return ordered[lo] + (ordered[min(lo+1, len(ordered)-1)]-ordered[lo])*(i-lo)


def summarize(samples, latencies, state_ok):
    if not samples or not latencies or any(not s["complete"] for s in samples):
        raise ValueError("Incomplete telemetry or latency probe")
    idle = [s for s in samples if s["phase"] == "idle"]
    if len(idle) < 3:
        raise ValueError("Need at least three idle samples")
    tail = idle[len(idle)//2:]
    cpu = {}
    for s in samples:
        for p in s["processes"]:
            key = (p["pid"], p["start_id"])
            cpu[key] = max(cpu.get(key, 0), p["cpu_s"])
    return {
        "idle_mib": statistics.median(s["footprint_bytes"]/MIB for s in tail),
        "peak_mib": max(s["footprint_bytes"]/MIB for s in samples),
        "latency_p95_ms": quantile(latencies, .95),
        "latency_samples": len(latencies),
        "observed_cpu_s": sum(cpu.values()),
        "idle_samples": len(idle), "samples": len(samples),
        "state_ok": bool(state_ok),
    }


def compare(manifests, rules=None, calibration=None):
    rules = {**RULES, **(rules or {})}
    def result(status, reasons, **rest):
        return {"status": status, "reasons": reasons, "rules": rules, **rest}
    if not manifests:
        return result("INCONCLUSIVE", ["No runs"])
    pairs = {}
    # All fields are fixed by the campaign; no comparisons between different workloads/hosts.
    keys = ("schema", "campaign", "host", "workload_hash", "config", "upstream",
            "browser_product", "metric", "trace", "headless", "harness_hash")
    base = manifests[0]
    for m in manifests:
        if any(m.get(k) != base.get(k) for k in keys):
            return result("INCONCLUSIVE", ["Incompatible run metadata"])
        if m.get("status") != "complete" or not m.get("summary", {}).get("state_ok"):
            return result("INCONCLUSIVE", ["Failed run or lost page state"])
        if m.get("variant") not in {"A", "B"} or not isinstance(m.get("pair"), int):
            return result("INCONCLUSIVE", ["Invalid run identity"])
        pair = pairs.setdefault(m["pair"], {})
        if m["variant"] in pair:
            return result("INCONCLUSIVE", ["Duplicate pair/variant"])
        pair[m["variant"]] = m
    if any(set(p) != {"A", "B"} for p in pairs.values()):
        return result("INCONCLUSIVE", ["Unpaired runs"])
    if sorted(pairs) != list(range(1, len(pairs)+1)):
        return result("INCONCLUSIVE", ["Nonconsecutive pair identities"])
    if base.get("config", {}).get("pairs_planned") != len(pairs):
        return result("INCONCLUSIVE", ["Campaign not fully collected"])
    if len(pairs) < rules["min_pairs"]:
        return result("INCONCLUSIVE", ["Insufficient pairs"], pairs=len(pairs))
    treatment = {}
    for variant in ("A", "B"):
        identities = {(p[variant]["binary_sha256"], tuple(p[variant]["flags"]),
                       p[variant]["build_id"]) for p in pairs.values()}
        if len(identities) != 1:
            return result("INCONCLUSIVE", ["Variant changed during campaign"])
        treatment[variant] = next(iter(identities))
    is_aa = base["config"].get("experiment") in {"aa", "pa-adaptive-aa"}
    if is_aa != (treatment["A"] == treatment["B"]):
        return result("INCONCLUSIVE", ["Treatment identities contradict experiment"])
    metrics = ["idle_mib", "peak_mib", "latency_p95_ms", "observed_cpu_s"]
    rows = []
    for i, p in sorted(pairs.items()):
        a, b = p["A"], p["B"]
        if a["position"] != (1 if i % 2 else 2) or b["position"] != (2 if i % 2 else 1):
            return result("INCONCLUSIVE", ["AB/BA order not respected"])
        for m in (a, b):
            if any(not isinstance(m["summary"].get(k), (int, float))
                   or not math.isfinite(m["summary"][k]) or m["summary"][k] < 0 for k in metrics):
                return result("INCONCLUSIVE", ["Invalid metric"])
        rows.append({"pair": i, "A": a["summary"], "B": b["summary"],
                     "delta": {k: b["summary"][k]-a["summary"][k] for k in metrics}})
    stats = {}
    for k in metrics:
        av = [r["A"][k] for r in rows]
        bv = [r["B"][k] for r in rows]
        if any(v <= 0 for v in av):
            return result("INCONCLUSIVE", ["Zero baseline prevents relative comparison"])
        d = [r["delta"][k] for r in rows]
        stats[k] = {"A": statistics.median(av), "B": statistics.median(bv),
                    "paired_delta": statistics.median(d),
                    "paired_pct": statistics.median(100*di/ai for di, ai in zip(d, av)),
                    "min_delta": min(d), "max_delta": max(d)}
    reasons = []
    idle = stats["idle_mib"]
    positive = sum(r["delta"]["idle_mib"] < 0 for r in rows) / len(rows)
    if idle["paired_delta"] > -rules["min_idle_saving_mib"] or idle["paired_pct"] > -rules["min_idle_saving_pct"]:
        reasons.append("Idle memory benefit below both-required thresholds")
    if positive < rules["min_positive_pair_fraction"]:
        reasons.append("Inconsistent memory improvement across pairs")
    for k, pct, floor in (
        ("peak_mib", "max_peak_regression_pct", "peak_floor_mib"),
        ("latency_p95_ms", "max_latency_regression_pct", "latency_floor_ms"),
        ("observed_cpu_s", "max_cpu_regression_pct", "cpu_floor_s"),
    ):
        # Tail guard: median and each observed pair must stay within the larger of relative and absolute tolerance.
        if any(r["delta"][k] > max(r["A"][k]*rules[pct]/100, rules[floor]) for r in rows):
            reasons.append(f"{k} regression guard failed")
    if base["metric"] != "macos_sum_phys_footprint_bytes" or base["headless"] or base["trace"]:
        status = "DIAGNOSTIC_ONLY"
        reasons.append("Qualification requires headed macOS physical-footprint runs without tracing")
    elif is_aa:
        status = "CALIBRATION"
        reasons = ["Identical treatment A/A; deltas estimate repeatability, not value."]
    else:
        status = "PASS_SCREENING" if not reasons else "NO_GO"
        if status == "PASS_SCREENING":
            # Qualify the test setup with a separately collected, matching A/A campaign.
            c = compare(calibration or [], rules)
            shape = lambda cfg: {k:v for k,v in cfg.items() if k not in {"experiment","pairs_planned"}}
            match = c["status"] == "CALIBRATION" and all(
                all(m.get(k)==base.get(k) for k in ("host","workload_hash","upstream","browser_product","metric","harness_hash","headless","trace"))
                and shape(m["config"])==shape(base["config"])
                and (m["binary_sha256"], tuple(m["flags"]), m["build_id"])==treatment["A"]
                for m in calibration or [])
            if not match:
                status="INCONCLUSIVE"
                reasons.append("Matching headed macOS A/A calibration required")
            else:
                cm=c["metrics"]["idle_mib"]
                noise=max(abs(cm["min_delta"]),abs(cm["max_delta"]))
                detect=max(rules["min_idle_saving_mib"],cm["A"]*rules["min_idle_saving_pct"]/100)
                if noise >= detect or noise >= -idle["paired_delta"]:
                    status="INCONCLUSIVE"
                    reasons.append(f"A/A idle noise ({noise:.1f} MiB) comparable to threshold or gain")
                # A/A guards apply to absolute noise in both directions.
                for k, pct, floor in (
                    ("peak_mib","max_peak_regression_pct","peak_floor_mib"),
                    ("latency_p95_ms","max_latency_regression_pct","latency_floor_ms"),
                    ("observed_cpu_s","max_cpu_regression_pct","cpu_floor_s"),
                ):
                    m=c["metrics"][k]
                    if max(abs(m["min_delta"]),abs(m["max_delta"])) > max(m["A"]*rules[pct]/100,rules[floor]):
                        status="INCONCLUSIVE"
                        reasons.append(f"A/A {k} noise exceeds guard")
    return result(status, reasons, pairs=len(rows), metrics=stats, details=rows,
                  positive_pair_fraction=positive)


def write_report(result, destination):
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    (destination/"comparison.json").write_text(json.dumps(result, indent=2, allow_nan=False))
    esc = lambda x: html.escape(str(x))
    body = []
    for k, v in result.get("metrics", {}).items():
        body.append(f"<tr><td>{esc(k)}</td><td>{v['A']:.2f}</td><td>{v['B']:.2f}</td>"
                    f"<td>{v['paired_delta']:+.2f}</td><td>{v['paired_pct']:+.1f}%</td>"
                    f"<td>{v['min_delta']:+.2f} / {v['max_delta']:+.2f}</td></tr>")
    pair_rows = []
    for r in result.get("details", []):
        pair_rows.append("<tr><td>%s</td>%s</tr>" % (r["pair"], "".join(
            f"<td>{v:+.2f}</td>" for v in r["delta"].values())))
    reasons = "".join(f"<li>{esc(r)}</li>" for r in result["reasons"]) or "<li>None</li>"
    rules = esc(json.dumps(result["rules"], indent=2))
    (destination/"report.html").write_text(f"""<!doctype html><html lang="en"><meta charset="utf-8">
<title>MemoryLab A/B comparison</title><style>
body{{font:16px system-ui;max-width:1000px;margin:32px auto;padding:0 16px;color:#18252e}}
table{{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}}
th,td{{padding:10px;text-align:right;border-bottom:1px solid #dfe5e8}}
th:first-child,td:first-child{{text-align:left}}h1{{font-size:28px}}code,pre{{background:#f4f6f7;padding:8px}}
</style><h1>Chromium memory comparison</h1><h2>{esc(result['status'])}</h2>
<p>Paired runs: {esc(result.get('pairs',0))}. Screening only, not a significance test or proof of general improvement.</p>
<ul>{reasons}</ul><h2>Paired measurements</h2><table><thead><tr><th>Metric</th><th>A median</th><th>B median</th>
<th>Median paired delta</th><th>Median paired %</th><th>Min / max delta</th></tr></thead><tbody>{''.join(body)}</tbody></table>
<h2>Pair deltas (B - A)</h2><table><tr><th>Pair</th><th>Idle MiB</th><th>Peak MiB</th><th>p95 ms</th><th>Observed CPU s</th></tr>{''.join(pair_rows)}</table>
<details><summary>Decision rules</summary><pre>{rules}</pre></details>
<p>CPU is an observed lower bound; processes that start and exit between samples may be missed.
Sum of macOS per-process footprint is a consistent proxy, not a unique physical-page accounting.</p></html>""")
