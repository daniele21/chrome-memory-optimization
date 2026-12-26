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
         "min_positive_pair_fraction": 0.8,
         "max_llm_tps_regression_pct":5,"max_llm_ttft_regression_pct":10,"llm_ttft_floor_ms":50,
         "max_coload_footprint_regression_pct":5,"coload_floor_mib":32}


def quantile(values, q):
    if not values:
        raise ValueError("empty sample")
    ordered = sorted(values)
    i = (len(ordered) - 1) * q
    lo = int(i)
    return ordered[lo] + (ordered[min(lo+1, len(ordered)-1)]-ordered[lo])*(i-lo)


def summarize(samples, latencies, state_ok, llm=None):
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
    result = {
        "idle_mib": statistics.median(s["footprint_bytes"]/MIB for s in tail),
        "peak_mib": max(s["footprint_bytes"]/MIB for s in samples),
        "latency_p95_ms": quantile(latencies, .95),
        "latency_samples": len(latencies),
        "observed_cpu_s": sum(cpu.values()),
        "idle_samples": len(idle), "samples": len(samples),
        "state_ok": bool(state_ok),
    }
    if llm is not None:
        coload=[s["footprint_bytes"]/MIB for s in samples if s["phase"]=="coload"]
        if not llm or len(coload)<2:
            raise ValueError("Incomplete co-load evidence")
        for r in llm:
            if any(not isinstance(r.get(k),(int,float)) or not math.isfinite(r[k]) or r[k]<=0
                   for k in ("ttft_ms","tokens_per_second_e2e","completion_tokens","prompt_tokens","elapsed_s")):
                raise ValueError("Invalid co-load measurement")
        result.update({"coload_mib":statistics.median(coload),
                       "llm_tps_e2e":statistics.median(r["tokens_per_second_e2e"] for r in llm),
                       "llm_ttft_p95_ms":quantile([r["ttft_ms"] for r in llm],.95),
                       "llm_token_counts":[[r["prompt_tokens"],r["completion_tokens"],r["finish_reason"]] for r in llm],
                       "llm_models":[r["model"] for r in llm]})
    return result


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
    experiment=base["config"].get("experiment","")
    is_aa = experiment=="aa" or experiment.endswith("-aa")
    if is_aa != (treatment["A"] == treatment["B"]):
        return result("INCONCLUSIVE", ["Treatment identities contradict experiment"])
    metrics = ["idle_mib", "peak_mib", "latency_p95_ms", "observed_cpu_s"]
    coload=bool(base["config"].get("llm_url"))
    if coload:
        metrics += ["coload_mib","llm_tps_e2e","llm_ttft_p95_ms"]
    rows = []
    for i, p in sorted(pairs.items()):
        a, b = p["A"], p["B"]
        if a["position"] != (1 if i % 2 else 2) or b["position"] != (2 if i % 2 else 1):
            return result("INCONCLUSIVE", ["AB/BA order not respected"])
        if coload:
            for m in (a,b):
                if (m["summary"].get("llm_models")!=[base["config"]["llm_model"]]*base["config"]["llm_requests"]
                    or len(m["summary"].get("llm_token_counts",[]))!=base["config"]["llm_requests"]):
                    return result("INCONCLUSIVE", ["Missing or different co-load model/token evidence"])
            if a["summary"]["llm_token_counts"]!=b["summary"]["llm_token_counts"]:
                return result("INCONCLUSIVE", ["Co-load token workload differs between arms"])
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
    if coload:
        for r in rows:
            if r["delta"]["llm_tps_e2e"] < -r["A"]["llm_tps_e2e"]*rules["max_llm_tps_regression_pct"]/100:
                reasons.append("LLM end-to-end throughput regression guard failed");break
        for k,pct,floor in (("llm_ttft_p95_ms","max_llm_ttft_regression_pct","llm_ttft_floor_ms"),
                            ("coload_mib","max_coload_footprint_regression_pct","coload_floor_mib")):
            if any(r["delta"][k]>max(r["A"][k]*rules[pct]/100,rules[floor]) for r in rows):
                reasons.append(f"{k} regression guard failed")
    if base["metric"] != "macos_sum_phys_footprint_bytes" or base["headless"] or base["trace"]:
        status = "DIAGNOSTIC_ONLY"
        reasons.append("Qualification requires headed macOS physical-footprint runs without tracing")
    elif experiment not in {"aa","custom-build"} and not base["config"].get("build_receipt_verified"):
        status = "DIAGNOSTIC_ONLY"
        reasons.append("Pinned feature qualification requires a matching build receipt")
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
                guard_specs=[
                    ("peak_mib","max_peak_regression_pct","peak_floor_mib"),
                    ("latency_p95_ms","max_latency_regression_pct","latency_floor_ms"),
                    ("observed_cpu_s","max_cpu_regression_pct","cpu_floor_s"),
                ]
                if coload:
                    guard_specs.extend([("llm_ttft_p95_ms","max_llm_ttft_regression_pct","llm_ttft_floor_ms"),
                                        ("coload_mib","max_coload_footprint_regression_pct","coload_floor_mib")])
                    m=c["metrics"]["llm_tps_e2e"]
                    if max(abs(m["min_delta"]),abs(m["max_delta"])) > m["A"]*rules["max_llm_tps_regression_pct"]/100:
                        status="INCONCLUSIVE"
                        reasons.append("A/A LLM throughput noise exceeds guard")
                for k,pct,floor in guard_specs:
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
    metric_headers="".join(f"<th>{esc(k)}</th>" for k in result.get("metrics",{}))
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
<h2>Pair deltas (B - A)</h2><table><tr><th>Pair</th>{metric_headers}</tr>{''.join(pair_rows)}</table>
<details><summary>Decision rules</summary><pre>{rules}</pre></details>
<p>CPU is an observed lower bound; processes that start and exit between samples may be missed.
Sum of macOS per-process footprint is a consistent proxy, not a unique physical-page accounting.</p></html>""")
