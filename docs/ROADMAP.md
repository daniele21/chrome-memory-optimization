# Roadmap: evidence before changing Chromium

| ID | Stage | Hypothesis | Validation | Status |
|---|---|---|---|---|
| LAB-001 | Native process monitor, workload, paired report | Repeatability sufficient for 5% / 64 MiB screen | A/A; stable metadata, complete samples, no state loss | Implemented, native Mac pilot pending |
| LAB-002 | MemoryInfra trace and raw allocator extraction | Attribution distinguishes live allocation from reclaimable retention | Cross-check footprint and ownership, trace overhead separate | Implemented, native trace pilot pending |
| PA-001 | Existing adaptive reclaim interval | Better footprint/CPU trade-off | AB/BA release, multi-window, multi-tab; trace activation | Candidate wired, not qualified |
| PA-002 | Byte yield + duration telemetry | Reclaim scheduling misses idle opportunities | Sample current cadence/yield; compare same upstream instrumented A/A | Planned, requires pinned source |
| PA-003 | Reclaim by background state | Idle renderers retain recoverable memory | Patch flag, paired tests / CPU and latency guards | Blocked on PA-002 evidence |
| MC-001 | Memory coordinator consumer budgets | Cache retention dominates inactive footprint | Component-level effective size and replay | Planned |
| V8-001 | GC slack | Idle heaps retain committed pages above live objects | Heap and GC traces, no active-tab jank | Investigate only |
| GPU-001 | Graphics resource cache | High GPU memory after windows become inactive | GPU ownership metrics, redraw correctness | Investigate only |
| PERF-001 | Korgis co-load | Browser memory changes improve local LLM concurrency | Native memory, swap, token/s, model latency | Planned |

No patch is accepted without: exact upstream/build provenance; a falsifiable hypothesis; A/A calibration; paired raw evidence and report; correctness, security and performance guards; runtime confirmation; rollback flag; second independent run. Do not run local/self-hosted runner workflows from public PRs. Local runs are explicit; no remote runner credentials or user data belong in this public repo.
