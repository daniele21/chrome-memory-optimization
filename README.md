# Chromium Memory Optimization

A measurement-first laboratory for Chromium memory efficiency on Apple Silicon. Optimize real physical footprint, not just RSS or virtual reservations. Retain page state and responsiveness; never weaken sandbox or Site Isolation.

## Status

- **Implemented:** macOS native process footprint collector, Linux PSS diagnostic fallback, read-only live monitor, isolated synthetic workload runner, paired A/B comparison, MemoryInfra tracing, offline HTML reports and raw evidence.
- **Implemented, experimental:** pinned Chromium C++ patchset for reclaimer telemetry, background renderer reclaim, Blink pressure budget, GPU shader-cache pressure budget and browser Memory Coordinator dispatch/budget. All behavior changes default off. V8 reducer A/B, local inference co-load, opportunity-specific workload and campaign ledger/Pareto support are also implemented.
- **Not yet qualified:** C++ patches apply cleanly to the exact upstream file contents and include scheduler cancellation tests, but the full native build, real browser trace and Apple Silicon campaigns must still run. Runtime activation and savings are not established.
- **Safety:** separate temporary profile, ephemeral localhost CDP endpoint and local workload server; never attach to or modify the user's normal session in campaigns. Live monitoring only reads OS counters. No sandbox-disabling flags. Results stay local and are gitignored.

## Setup on a Mac

From the repository root (Python 3.10+):

```bash
git clone https://github.com/daniele21/chrome-memory-optimization.git
cd chrome-memory-optimization
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
```

Playwright connects to the installed binary, not a Playwright-downloaded browser. No extra browser install needed. Run from a logged-in macOS desktop session for headed campaigns.

## 1. Measure the actual Chrome already running

```bash
python -m memorylab monitor --seconds 120 --interval-s 5 \
  --output results/live-001
open results/live-001/timeline.html
```

Live console and persisted JSONL report native macOS physical footprint by browser process type, plus system compression/swap diagnostics. This is read-only and intentionally does not collect URLs, page content or command lines. Includes supported Chrome/Chromium app bundles; unknown helpers and process exits can make snapshots incomplete. A sum of per-process footprints is an accounting proxy, not a count of unique physical pages.

## 2. Verify the harness and estimate measurement noise

```bash
CHROME="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"

# Quick pilot: two runs, insufficient for any value decision (exit 2 expected).
python -m memorylab campaign --baseline "$CHROME" --experiment aa \
  --scenario release --pairs 1 --tabs 3 --payload-mib 16 \
  --idle-s 12 --interval-s 2 --rest-s 5 --output results/pilot-001
open results/pilot-001/report.html

# Five independent paired runs, alternating AB / BA; about 15 minutes.
python -m memorylab campaign --baseline "$CHROME" --experiment aa \
  --scenario release --pairs 5 --output results/aa-release-001
open results/aa-release-001/report.html
```

A/A uses the same binary and treatment twice and measures natural variability. It does NOT prove an optimization. Do not advance to a candidate while A/A noise is comparable to the proposed decision thresholds. Repeat A/A for each scenario and measurement configuration.

Three workload types:

- `multi-tab`: same-site synthetic tabs with touched ArrayBuffers and DOM objects.
- `multi-window`: separate top-level windows with the same workload; actual window ID count verified in headed mode.
- `release`: frees half of synthetic JS references and DOM nodes before waiting. No forced GC, so retention/reclaim behavior can be observed.

Use the same parameters for candidate tests. These are small synthetic workloads, not a substitute for application replay or native allocator microbenchmarks. We deliberately avoid claiming that a typed-array payload isolates PartitionAlloc.

## 3. Diagnose memory by allocator and process

Run a separate diagnostic campaign (trace overhead excludes it from qualification):

```bash
python -m memorylab campaign --baseline "$CHROME" --experiment aa \
  --scenario release --pairs 1 --trace --tabs 3 --payload-mib 16 \
  --idle-s 12 --interval-s 2 --rest-s 5 --output results/trace-001
python -m memorylab inspect-trace results/trace-001/pair-01-A/trace.json \
  --output results/trace-001/pair-01-A/allocators.csv
```

Open trace.json in [Perfetto](https://ui.perfetto.dev/) locally. MemoryInfra detailed dumps are requested at loaded, released (release scenario), idle and end. Dump GUID/stage mapping lives in dump-index.json. Raw allocator nodes may overlap; never sum all sizes. The extractor reads legacy JSON scalars; if a release emits a different format, it fails rather than inventing data. The trace may include local machine details; inspect before sharing.

## 4. Low-level candidates and pinned build

See [Low-level experiments and build guide](docs/LOW_LEVEL.md) for all patches, the pinned checkout, apply/revert commands, and exact A/A and A/B templates. The v0.2 source preflight requires that exact pinned revision; use the build helper and receipt for qualification.

### First candidate: PartitionAlloc adaptive reclaim

This experiment uses the **same pinned Chromium binary** with an upstream allocator feature explicitly disabled (A) or enabled (B). It requires a verified source checkout containing the feature. See [experiment PA-001](experiments/PA-001.md) for hypotheses, build setup and runtime evidence requirements.

```bash
CHROMIUM_SRC="$HOME/Personal/chromium/src"
CHROMIUM="$CHROMIUM_SRC/out/MemoryLab/Chromium.app/Contents/MacOS/Chromium"
RECEIPT="$CHROMIUM_SRC/out/MemoryLab/memorylab-build.json"

# Calibration with the exact A treatment (feature disabled in both arms).
python -m memorylab campaign --baseline "$CHROMIUM" \
  --experiment pa-adaptive-aa --source-dir "$CHROMIUM_SRC" \
  --build-receipt "$RECEIPT" \
  --scenario release --pairs 5 --output results/pa001-aa-release-001

python -m memorylab campaign --baseline "$CHROMIUM" \
  --experiment pa-adaptive --source-dir "$CHROMIUM_SRC" \
  --build-receipt "$RECEIPT" \
  --calibration results/pa001-aa-release-001 \
  --scenario release --pairs 5 --output results/pa001-release-001
open results/pa001-release-001/report.html
```

The matching calibration is required for PASS_SCREENING; the tool checks its raw evidence and rejects noise comparable to the decision thresholds. The calibration manifest snapshot is saved with the candidate campaign. Repeat on multi-tab AND multi-window. Source presence and CLI intent do not prove the binary was built at that revision or that the feature activated. Verify build provenance and runtime reclaim behavior per the experiment note before declaring value.

For future C++ patches, build baseline and candidate from the same upstream revision and GN arguments; retain distinct build identifiers. First run an `aa` campaign using the baseline executable, the same full upstream SHA, `--build-a BASELINE_COMMIT_AND_GN_ID` and identical workload options, saving it to results/custom-aa-001:

```bash
python -m memorylab campaign --experiment custom-build \
  --baseline /absolute/path/to/baseline/Chromium \
  --candidate /absolute/path/to/candidate/Chromium \
  --upstream FULL_40_HEX_UPSTREAM_COMMIT \
  --build-a BASELINE_COMMIT_AND_GN_ID --build-b CANDIDATE_COMMIT_AND_GN_ID \
  --calibration results/custom-aa-001 \
  --scenario release --pairs 5 --output results/custom-001
```

Replace placeholders with actual paths, upstream SHA and build provenance. The binary SHA-256, Chromium product version, flags, source declaration, host/config and harness hash are recorded automatically.

## 5. Decision rules

Defaults are provisional screening thresholds to validate against A/A; not claims of statistical significance.

| Metric / constraint | Rule |
|---|---|
| Idle physical footprint | Median paired reduction at least 5% AND 64 MiB |
| Consistency | Reduction in at least 80% of 5+ independent pairs |
| Peak footprint | No pair exceeds max(5%, 32 MiB) regression |
| Reactivation probe p95 | No pair exceeds max(10%, 10 ms) regression |
| Observed browser CPU | No pair exceeds max(10%, 0.2 s) regression |
| Page state / integrity | All pages must retain marker, buffers, DOM count, checksum and accept clicks |
| Evidence | Complete telemetry, matching host, workload, protocol, browser product and stable variants; no partial campaigns |

Status: `PASS_SCREENING`, `NO_GO`, `INCONCLUSIVE`, `CALIBRATION`, or `DIAGNOSTIC_ONLY`. Only headed macOS no-trace candidate comparisons with a matching low-noise A/A calibration can pass screening. Pinned feature experiments also require a matching build receipt. An experimental C++ patch is not promoted by a screening result: inspect runtime feature activation and repeat independently. CPU is an observed cumulative lower bound (short-lived missed processes are not counted); the latency probe includes automation and input dispatch but is not INP. Real-world replay, patch activation and repeatability checks remain required for promotion.

Results are never overwritten by a new campaign. Recompute the decision against persisted raw evidence:

```bash
python -m memorylab report results/pa001-release-001
```

Each campaign contains report.html, comparison.json, campaign.json, and one directory per pair/variant: manifest.json, samples.jsonl, latencies.json, page-checks.json, timeline.html, and optional MemoryInfra trace and dump index. Invalid/partial evidence cannot pass. Exit 2 indicates no-go, inconclusive or execution/preflight failure; inspect reports.

See [methodology](docs/METHODOLOGY.md) and [roadmap](docs/ROADMAP.md).

## 6. Cross-campaign dashboard

```bash
python -m memorylab dashboard --results results --output results/ledger.html
open results/ledger.html
```

The ledger recomputes results from raw evidence, groups only comparable baseline/treatment protocols and displays a Pareto frontier across idle footprint, input latency and observed CPU. The thresholds favor memory reduction; CPU-only gains remain visible but are not memory-screening passes. See the low-level guide for GPU, V8, simulated pressure and Korgis co-load scenarios.
