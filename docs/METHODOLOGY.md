# Measurement contract

## Metrics and limitations

- macOS `proc_pid_rusage(RUSAGE_INFO_V0)` returns `ri_phys_footprint` and resident size for each PID.
- Campaign PID inventory is from browser-level CDP SystemInfo.getProcessInfo. Processes can share memory or appear/disappear between samples; any missed read invalidates the run. The summed footprint is a stable comparison proxy, not unique physical RAM.
- Linux uses PSS via smaps_rollup solely for diagnostics. Never mix Linux and Mac results.
- System compression/swap are context only, because other workloads also affect them. Inspect raw telemetry for background activity; repeat on the same machine and macOS version, power conditions, and quiescent system.
- Browser CPU uses observed maximum cumulative CPU seconds per PID/start identity. Processes disappearing between samples can be missed; if process topology changes substantially, investigate separately using traces.
- Peak is the sampled maximum, not the instantaneous peak. Idle is the median of the final half of idle samples. All runs must retain the exact page state (marker, payload count, checksum, DOM count) and actual window topology. p95 is computed from all wall-clock button probes after reactivation; report per-run probe counts. It measures automation plus browser interaction, not production page INP.
- Synthetic payload touches every 4 KiB to avoid confusing address-space reserve with resident use.
- MemoryInfra trace mode is separate; instrumentation affects CPU and memory. Do not compare traced runs to untraced ones.
- Profiling may reveal encoded/decoded resources, live V8/DOM objects, committed vs allocated PartitionAlloc bytes, decommittable bytes, thread cache or GPU memory. Allocator graphs can overlap; use effective size / ownership in Perfetto and analyze the same node/process over time.

## Experiment protocol

1. Record a live snapshot, then isolate the test browser. Ensure there are no active models, downloads, CI or heavy apps during pure-browser qualification.
2. Run A/A with at least five pairs and AB/BA ordering (fresh profile every run). If noise is near the acceptance threshold, investigate and repeat rather than changing criteria after seeing B.
3. Save exact common upstream SHA, clean baseline, patch SHA/diff, identical GN args, compiler/build version and observed runtime feature activation. SHA-256 of executable alone is not a full app-bundle hash.
4. Choose one intervention, one hypothesis, same workload/timing. Alternate AB/BA and fixed post-run rest. A campaign ID prevents mixing historical runs.
5. Check on release, multi-tab and multi-window. Report A/B medians, within-pair changes, spread, full raw series, failure cases and guards. Do not cherry-pick or silently drop a failed run.
6. If screening passes, repeat independently with real application replay (sanitized, user-provided), longer idle, CPU/energy and swap/pressure stress, and actual user interactions. Validate no lost state, reloads or crashes. Do not expose debug endpoint or disable browser sandbox/site isolation.
7. Promote only after a result is reproducible and low-level evidence confirms the mechanism. Record accepted/rejected/inconclusive in the experiment registry. Use A/A variation as a minimum detectable effect; the CLI also requires matching A/A calibration for PASS_SCREENING and rejects idle variability comparable to the threshold or observed gain, as well as excessive peak/CPU/latency noise. This is not a formal confidence interval.
8. For Korgis integration, use separate co-load campaign with fixed model, context, prompt, repeat count, runtime settings; measure tokens/s and startup latency alongside memory. Implemented in v0.2 as an optional loopback SSE OpenAI-compatible co-load with fixed prompt, requested model, token budget, usage validation, TTFT and end-to-end tokens/s. The server must already be running with the exact model loaded. Do not mix browser-only and co-load results; the guard rejects different token workloads and throughput/TTFT regressions.

## Diagnostic mapping

| Observation | Investigate | Candidate intervention |
|---|---|---|
| Committed memory high, live allocations low | PartitionAlloc dump nodes, bucket occupancy, decommittable bytes | Reclaim cadence and thread cache |
| Large V8 live heap | DevTools heap snapshot / allocation sampling | Distinguish application retention from GC slack |
| Large decoded image/cache data | Blink/resource cache + effective size | Budget and eviction policy |
| GPU footprint | GPU, Skia, shared resource ownership | Dynamic cache limits |
| More renderer processes | CDP process topology, window/page count, Performance Manager | Lifecycle management without compromising isolation |

## Source references

- [Chromium MemoryInfra](https://chromium.googlesource.com/chromium/src/+/main/docs/memory-infra/)
- [Native heap profiling](https://chromium.googlesource.com/chromium/src/+/main/docs/memory-infra/heap_profiler.md)
- [Memory dump provider](https://chromium.googlesource.com/chromium/src/+/main/base/trace_event/malloc_dump_provider.cc)
- [CDP SystemInfo](https://chromedevtools.github.io/devtools-protocol/tot/SystemInfo/)
- [CDP Tracing](https://chromedevtools.github.io/devtools-protocol/tot/Tracing/)
- [Darwin rusage ABI](https://github.com/apple/darwin-xnu/blob/main/bsd/sys/resource.h)
