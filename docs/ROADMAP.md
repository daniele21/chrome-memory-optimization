# Roadmap: evidence before changing Chromium

| ID | Stage | Validation | Status |
|---|---|---|---|
| LAB-001 | Native process monitor, workload, paired report | A/A; stable metadata, complete samples, no state loss | Implemented; native Mac pilot pending |
| LAB-002 | MemoryInfra trace and raw allocator extraction | Cross-check footprint and ownership, trace overhead separate | Implemented; native trace pilot pending |
| PA-001 | Upstream adaptive reclaim interval | AB/BA release, multi-window, multi-tab; trace activation | Candidate wired; unqualified |
| PA-002 | Byte yield + duration telemetry | Sample current cadence/yield; compare same upstream instrumented A/A | C++ patch + trace extractor; build pending |
| PA-003 | Background renderer reclaim policy | Patch flag, paired tests / CPU and latency guards, cancellation tests | C++ patch and focused native tests; build pending |
| MC-001 | Blink consumer cache budget | Component effective size, simulated moderate pressure and image workload | C++ patch; build pending |
| MC-002 | Coordinator-side cache budget and dispatch trace | Verify requested vs effective limit; pressure simulation and image workload | C++ patch; build pending |
| V8-001 | Memory reducer delay | JS object churn, heap and GC traces, no active-tab jank | Pinned upstream flag wired; build pending |
| GPU-001 | Graphics shader cache | GPU ownership metrics, cache events, redraw correctness | C++ patch + WebGL workload; build pending |
| PERF-001 | Korgis co-load | Native memory, swap, TTFT, E2E tok/s, equal token workloads | Loopback SSE benchmark + guards; live server pilot pending |
| LAB-003 | Campaign ledger and Pareto | Recompute raw evidence, compatible baseline/protocol only | Implemented; real campaigns pending |

No patch is accepted without exact upstream/build provenance; a falsifiable hypothesis; A/A calibration; paired raw evidence and report; correctness, security and performance guards; runtime confirmation; rollback flag; second independent run. Do not run local/self-hosted runner workflows from public PRs. Local runs are explicit; no remote runner credentials or user data belong in this public repo.
