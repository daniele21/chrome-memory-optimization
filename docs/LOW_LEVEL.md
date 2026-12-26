# v0.2 · Low-level optimization suite

## Pinned baseline and implementation status

Chromium revision: [c6fa7ec2d01758cc8247ab1111557c31ece54258](https://github.com/chromium/chromium/commit/c6fa7ec2d01758cc8247ab1111557c31ece54258).
V8 DEPS revision: [9985c229aff02a92b5264bd1a11aae89c2bc895b](https://github.com/v8/v8/commit/9985c229aff02a92b5264bd1a11aae89c2bc895b).

Five patches are stored in patches/, in defined order, with a combined diff and SHA-256 manifest. The exact upstream file bytes were retrieved and checked; both individual sequential application and combined application pass git apply --check and git diff --check. Two C++ scheduler tests are included, but not compiled or executed yet: this environment lacks the full Chromium build dependency tree and macOS. No measured memory improvement is claimed.

| ID | Treatment | Expected mechanism | Test workload |
|---|---|---|---|
| PA-001 | pa-adaptive | Existing upstream reclaim interval adaptation | release, multi-window |
| PA-002 | trace on patched build | Yield (empty-slot-span decommitted bytes), elapsed time, interval, foreground and baseline background reclaim | release + diagnostic trace |
| PA-003 | pa-background | Replace renderer's old one-off aggressive reclaim with 3s initial / 15s periodic bounded ReclaimFast, only while generation stays backgrounded | multi-tab, multi-window; inspect actual renderer topology |
| MC-001 | blink-budget | Halve only recoverable strong-reference cache target when memory limit <100% | image-cache + moderate pressure |
| MC-002 | mc-budget | Scale a moderate MemoryCache consumer's policy request to 75% of requested limit, not a global memory cap; dispatch/aggregate trace | image-cache + moderate pressure |
| V8-001 | v8-reducer | Existing V8 memory-reducer delay 8s → 4s, no hard heap cap or forced GC | js-churn |
| GPU-001 | gpu-budget | Halve shader-cache budget under pressure, via existing LRU eviction and non-destructive limit update | gpu-shader + moderate pressure |
| PERF-001 | --llm-url / --llm-model | Benchmark loaded local LLM concurrently with browser | repeat a passing candidate with co-load, separately calibrated |

All custom behavioral features are disabled by default; the instrumentation is always compiled in so both arms use the same binary. A/B enables just one candidate. Blink and coordinator trials both enable upstream StrongReference/ReleaseResourceStrongReferences features in both arms to permit the same pressure notification. GPU treatment only operates on regenerable in-memory shader cache entries, not live textures. The synthetic WebGL program workload validates pixel checksums; it does not guarantee a cache hit on a particular GPU backend, which must be checked using traces. Similarly, a single browser pressure notification does not prove child consumers received it. No sandbox/process-isolation changes.

The PA background policy is intentionally renderer-only on macOS, bounded by existing ReclaimFast semantics and delayed scheduling, with a generation check to invalidate pending tasks after foreground transition or reschedule; it is not a permanent aggressive reclaim or a tab discard. A remaining renderer may share active frames, so validate actual renderer state. Reclaimed byte counts are empty-slot-span decommit yield, not total pages discarded or RSS reduction.

## Build one binary (later, on the Mac)

Follow [official Mac build instructions](https://chromium.googlesource.com/chromium/src/+/main/docs/mac_build_instructions.md) to install depot_tools and fetch Chromium into a dedicated checkout. This requires substantial disk and build time; do not use an existing modified source checkout. From Chromium src, checkout the exact SHA and sync DEPS:

```bash
cd "$HOME/Personal/chromium/src"
git checkout --detach c6fa7ec2d01758cc8247ab1111557c31ece54258
gclient sync
```

From **this lab repository root**, with its virtualenv active:

```bash
SRC="$HOME/Personal/chromium/src"
python -m memorylab source status --source-dir "$SRC"
python -m memorylab source apply --source-dir "$SRC"
scripts/build-mac.sh "$SRC"
```

The source helper refuses a different HEAD, staged or unrelated tracked changes, partial patching or changed patch checksum. It validates each touched file before and after. Revert explicitly with `python -m memorylab source revert --source-dir "$SRC"` only after verifying no other tracked modifications. The build helper emits memorylab-build.json with source/patch/V8/args/binary hashes; this is a local receipt, not full reproducible-build attestation. Archive the existing receipt before rebuilding rather than overwriting evidence.

If native C++ build/tests are available, compile and run the focused target:
```bash
cd "$SRC"
autoninja -C out/MemoryLab base_unittests
out/MemoryLab/base_unittests --gtest_filter='MemoryReclaimerSupportTest.*'
```
The exact test binary path can differ by macOS build configuration; consult the output directory. Review compiler errors before changing pinned source; never force-apply hunks.

## Test each feature independently

From the lab root:

```bash
SRC="$HOME/Personal/chromium/src"
BIN="$SRC/out/MemoryLab/Chromium.app/Contents/MacOS/Chromium"
RECEIPT="$SRC/out/MemoryLab/memorylab-build.json"

EXPERIMENT=pa-background
SCENARIO=multi-window
PRESSURE=none
# Calibrate the exact A treatment, not a stock browser with different flags.
python -m memorylab campaign --baseline "$BIN" --source-dir "$SRC" \
  --build-receipt "$RECEIPT" --experiment "${EXPERIMENT}-aa" \
  --scenario "$SCENARIO" --pressure "$PRESSURE" --pairs 5 \
  --output "results/${EXPERIMENT}-aa-001"
python -m memorylab campaign --baseline "$BIN" --source-dir "$SRC" \
  --build-receipt "$RECEIPT" --experiment "$EXPERIMENT" \
  --scenario "$SCENARIO" --pressure "$PRESSURE" --pairs 5 \
  --calibration "results/${EXPERIMENT}-aa-001" \
  --output "results/${EXPERIMENT}-ab-001"
```

Use the experiment/workload/pressure combinations from the table; set pressure=moderate for blink-budget, mc-budget and gpu-budget. The `--pressure` option simulates a Chromium pressure event via CDP (not OS memory pressure). Set idle duration >= 60 seconds for policy effects, longer for V8 reducer. For faster setup check `--pairs 1 --tabs 2 --payload-mib 8 --idle-s 12 --interval-s 2` first, but the result is diagnostic/inconclusive, not a value decision.

### Trace the mechanism separately

Add `--trace --pairs 1` to an independent diagnostic run and choose a new output directory. Then:

```bash
python -m memorylab inspect-events results/pa-background-trace-001/pair-01-B/trace.json \
  --output results/pa-background-trace-001/pair-01-B/reclaim-events.json
```

Check event counts, arguments, PIDs and time series in Perfetto. Absence of events means no runtime evidence. PA baseline/periodic/background events indicate exact measured yield and duration. MC dispatch events include consumer name, effective limit and release intent; Blink/GPU events include requested cache target, GPU remaining bytes. Events confirm mechanism, not physical footprint savings. V8 tracing includes disabled-by-default-v8.gc; inspect GC timing and heap dump without conflating external ArrayBuffer bytes with live JS objects. Do not qualify a traced run.

### Korgis co-load (already-running model, no automatic loading)

Repeat both same-flag calibration and candidate with:
```bash
--llm-url http://127.0.0.1:1235/v1 --llm-model EXACT_MODEL_ID --llm-requests 2 --llm-tokens 64
```

Only literal loopback HTTP URLs are accepted. Start Korgis separately, select and warm the same model, fix context/quantization and other runtime settings, and use a stable environment. Stream requires OpenAI-compatible SSE, finish reason, exact returned model, completion and prompt token usage, terminal DONE. No response text or credentials are persisted; outputs contain token counts, TTFT, wall-time, and end-to-end tokens/s (not pure decoding throughput). The model identity reported by the server is not a hash of the GGUF: record model artifact, Korgis version, settings and warmup in the experiment log. Separate A/A calibration with co-load is mandatory. Reject unequal token workloads, >5% throughput loss, TTFT regression or co-load footprint regression. Start tests with short token budget and ensure system pressure is safe.

## Promotion

Screening is not promotion, even with a build receipt: verify runtime event/trace activation, repeat independently with real sanitized workloads, prove consistent memory benefit, and check latency/CPU/state/LLM metrics. The experiment ledger groups same protocol and baseline, never ranks incompatible runs. CPU-only improvements are recorded and may merit a future separate energy/CPU objective but do not pass the default memory-value screen. No patch should merge upstream or be installed for normal browsing before native build and qualification.
