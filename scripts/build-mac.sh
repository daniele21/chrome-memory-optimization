#!/usr/bin/env bash
# Explicitly run on the Mac from the lab repo; requires an existing pinned gclient checkout.
set -euo pipefail
if [[ "$(uname -s)" != Darwin || "$(uname -m)" != arm64 ]]; then
  echo "This build helper requires macOS arm64" >&2; exit 2
fi
if [[ "$#" != 1 ]]; then
  echo "Usage: scripts/build-mac.sh /absolute/path/to/chromium/src" >&2; exit 2
fi
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SRC="$(cd "$1" && pwd)"
cd "$ROOT"
python -m memorylab source status --source-dir "$SRC"
command -v gn >/dev/null
command -v autoninja >/dev/null
# Build all experimental policies into one binary; runtime feature flags select a single policy.
cd "$SRC"
if [[ -e out/MemoryLab/memorylab-build.json ]]; then
  echo "Archive existing memorylab-build.json before rebuilding; never overwrite provenance" >&2; exit 2
fi
gn gen out/MemoryLab --args='is_debug=false is_component_build=false target_cpu="arm64" symbol_level=1'
autoninja -C out/MemoryLab chrome
cd "$ROOT"
python -m memorylab build-receipt --source-dir "$SRC" --output-dir "$SRC/out/MemoryLab"
