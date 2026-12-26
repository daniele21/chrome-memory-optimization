"""MemoryInfra scalar extraction and local offline timeline visualization."""
import csv
import html
import json
from pathlib import Path


def dump_rows(trace):
    """Legacy MemoryInfra JSON values are often hex strings. Do not sum ownership-overlapping nodes."""
    if not isinstance(trace, dict) or not isinstance(trace.get("traceEvents"), list):
        raise ValueError("Expected Chrome legacy JSON trace with traceEvents")
    for event in trace["traceEvents"]:
        dumps = event.get("args", {}).get("dumps", {})
        allocators = dumps.get("allocators", {})
        if not isinstance(allocators, dict):
            continue
        for path, node in allocators.items():
            for metric, attr in node.get("attrs", {}).items():
                if not isinstance(attr, dict) or attr.get("type") != "scalar":
                    continue
                value = attr.get("value")
                try:
                    value = int(value, 16) if isinstance(value, str) else int(value)
                except (TypeError, ValueError):
                    continue
                yield {"timestamp_us": event.get("ts"), "dump_id": str(event.get("id", event.get("id2", ""))),
                       "pid": event.get("pid"), "allocator": path,
                       "metric": metric, "unit": attr.get("units"), "value":value}


def extract(trace_path, out):
    rows = list(dump_rows(json.loads(Path(trace_path).read_text())))
    if not rows:
        raise ValueError("Trace has no recognized MemoryInfra allocator scalars; inspect in Perfetto")
    with Path(out).open("x", newline="") as f:
        writer=csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    return len(rows)


def timeline(samples, path):
    complete = [s for s in samples if s.get("footprint_bytes") is not None]
    if not complete:
        return
    types = sorted({t for s in samples for t in s.get("by_type_bytes", {})})
    payload = [{"t":s["t_s"], "total":s.get("footprint_bytes"),
                "phase":s.get("phase","monitor"), "types":s.get("by_type_bytes",{}),
                "complete":s.get("complete", False)} for s in samples]
    data=json.dumps(payload, allow_nan=False).replace("<","\\u003c")
    names="".join(f"<th>{html.escape(t)} MiB</th>" for t in types)
    rows=[]
    for s in payload:
        total = f"{s['total']/1048576:.1f}" if s["total"] is not None else "N/A"
        rows.append(f"<tr><td>{s['t']:.1f}</td><td>{html.escape(s['phase'])}</td><td>{total}</td>"
                    + "".join(f"<td>{s['types'].get(t,0)/1048576:.1f}</td>" if s["complete"] else "<td>N/A</td>"
                              for t in types)+"</tr>")
    Path(path).write_text("""<!doctype html><meta charset="utf-8"><title>MemoryLab time series</title>
<style>body{font:15px system-ui;max-width:1000px;margin:32px auto;padding:0 16px}
canvas{width:100%;height:auto;border:1px solid #dfe5e8}table{width:100%;border-collapse:collapse}
th,td{text-align:right;padding:8px;border-bottom:1px solid #eee}td:nth-child(2){text-align:left}</style>
<h1>Chromium memory timeline</h1><p>Measured footprint (MiB). Gaps indicate missing process measurements.</p>
<canvas id="chart" width="1000" height="360" aria-label="Process footprint over time"></canvas>
<script type="application/json" id="data">"""+data+"""</script>
<script>
const data=JSON.parse(document.getElementById('data').textContent), c=document.getElementById('chart'), ctx=c.getContext('2d');
const max=Math.max(1,...data.map(s=>s.total||0))/1048576, tmax=Math.max(1,...data.map(s=>s.t));
const x=t=>64+t/tmax*908, y=v=>320-v/max*288;
ctx.font='13px system-ui';ctx.fillStyle='#18252e';
for(let i=0;i<=4;i++){let v=max*i/4;ctx.strokeStyle='#dfe5e8';ctx.beginPath();ctx.moveTo(64,y(v));ctx.lineTo(972,y(v));ctx.stroke();ctx.fillText(v.toFixed(0),6,y(v)+4)}
ctx.strokeStyle='#2563eb';ctx.lineWidth=3;let pen=false;ctx.beginPath();
for(const s of data){if(s.total===null){pen=false;continue}let xx=x(s.t),yy=y(s.total/1048576);if(pen)ctx.lineTo(xx,yy);else ctx.moveTo(xx,yy);pen=true;}ctx.stroke();
ctx.fillText('seconds',908,348);ctx.fillText('0',64,348);ctx.fillText(tmax.toFixed(1),951,348);
</script><h2>Samples by process type</h2><table><thead><tr><th>Seconds</th><th>Phase</th><th>Total MiB</th>"""
    + names + "</tr></thead><tbody>" + "".join(rows) + "</tbody></table>")


def memorylab_events(trace):
    """Output exact event args and observed timestamp/pid, not inferred RAM savings."""
    names={"MemoryLab.PA.Reclaim","MemoryLab.PA.BackgroundReclaim","MemoryLab.PA.BackgroundBaseline",
           "MemoryLab.Blink.PressureBudget","MemoryLab.GPU.PressureBudget","MemoryLab.MC.Update"}
    events=trace.get("traceEvents")
    if not isinstance(events,list):
        raise ValueError("Expected Chrome traceEvents JSON")
    return [{"name":e["name"],"pid":e.get("pid"),"timestamp_us":e.get("ts"),"args":e.get("args",{})}
            for e in events if e.get("name") in names]


def extract_events(trace_path, out):
    events=memorylab_events(json.loads(Path(trace_path).read_text()))
    counts={}
    for event in events:
        counts[event["name"]]=counts.get(event["name"],0)+1
    result={"status":"EVENTS_OBSERVED" if events else "NO_EVENTS_OBSERVED",
            "counts":counts,"events":events,
            "note":"Trace-only evidence. Empty events are not activation. Decommitted bytes are not unique physical RAM savings."}
    with Path(out).open("x") as f:
        json.dump(result,f,indent=2)
    return result
