"""Pinned source patch management: exact source hashes, no force and no network."""
import hashlib
import json
import subprocess
from pathlib import Path

PATCH_DIR = Path(__file__).resolve().parent.parent / "patches"
FEATURES = {
    "pa-adaptive":"PartitionAllocAdaptiveMemoryReclaimInterval",
    "pa-background":"MemoryLabBackgroundReclaim",
    "blink-budget":"MemoryLabBlinkPressureBudget",
    "gpu-budget":"MemoryLabGpuPressureBudget",
    "mc-budget":"MemoryLabCoordinatorBudget",
}
EXPERIMENTS = ["aa", "custom-build"] + [x+s for x in (*FEATURES,"v8-reducer") for s in ("","-aa")]


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def lock():
    spec=json.loads((PATCH_DIR/"manifest.json").read_text())
    if digest(PATCH_DIR/"combined.patch") != spec["combined_sha256"]:
        raise ValueError("Patchset checksum mismatch")
    return spec


def git(src,*args):
    p=subprocess.run(["git","-C",str(src),*args],capture_output=True,check=False,text=True)
    if p.returncode:
        raise ValueError(f"git {' '.join(args[:2])} failed: {p.stderr.strip()[:300]}")
    return p.stdout


def source_state(src):
    src=Path(src).expanduser().resolve()
    spec=lock()
    if git(src,"rev-parse","--show-toplevel").strip()!=str(src):
        raise ValueError("Specify the Chromium src checkout root")
    if git(src,"rev-parse","HEAD").strip()!=spec["upstream"]:
        raise ValueError(f"Expected pinned Chromium HEAD {spec['upstream']}")
    if git(src,"diff","--cached","--name-only"):
        raise ValueError("Staged changes present; use a dedicated lab checkout")
    changed=set(git(src,"diff","--name-only","HEAD","-z").split("\0"))-{""}
    observed={p:digest(src/p) for p in spec["files"]}
    is_original=all(observed[p]==v["before"] for p,v in spec["files"].items())
    is_patched=all(observed[p]==v["after"] for p,v in spec["files"].items())
    if is_original and not changed:
        return "upstream"
    if is_patched and changed==set(spec["files"]):
        return "patched"
    raise ValueError("Unknown or partially patched tracked worktree; refusing to modify/use it")


def patch_source(src, action):
    src=Path(src).expanduser().resolve()
    state=source_state(src)
    if action=="status":
        return state
    patch=str(PATCH_DIR/"combined.patch")
    if action=="apply" and state=="upstream":
        git(src,"apply","--check",patch)
        git(src,"apply",patch)
        if source_state(src)!="patched":
            raise ValueError("Post-apply verification failed; inspect checkout")
        return "patched"
    if action=="revert" and state=="patched":
        git(src,"apply","--reverse","--check",patch)
        git(src,"apply","--reverse",patch)
        if source_state(src)!="upstream":
            raise ValueError("Post-revert verification failed; inspect checkout")
        return "upstream"
    raise ValueError(f"{action} not valid in state {state}; no changes made")


def treatment(src, experiment, pressure):
    base=experiment.removesuffix("-aa")
    aa=experiment.endswith("-aa")
    spec=lock()
    src=Path(src).expanduser().resolve()
    state=source_state(src)
    # Patched binary baseline disables all custom policies; only one treatment differs.
    if base in {"pa-background","blink-budget","gpu-budget","mc-budget"} and state!="patched":
        raise ValueError("Apply the pinned MemoryLab patchset first")
    if base in {"blink-budget","gpu-budget","mc-budget"} and pressure!="moderate":
        raise ValueError("Cache budget experiments require --pressure moderate")
    if base=="v8-reducer":
        v8=src/"v8"
        if git(v8,"rev-parse","HEAD").strip()!=spec["v8_revision"] or git(v8,"status","--porcelain","--untracked-files=no"):
            raise ValueError("V8 checkout does not match the clean pinned DEPS revision")
        flags=(v8/"src/flags/flag-definitions.h").read_text()
        if "DEFINE_UINT(memory_reducer_delay_ms," not in flags:
            raise ValueError("V8 memory reducer delay flag not present")
    all_features=list(FEATURES.values()) if state=="patched" else [FEATURES["pa-adaptive"]]
    common=["ReleaseResourceStrongReferencesOnMemoryPressure","MemoryCacheStrongReference"] if base in {"blink-budget","mc-budget"} else []
    def flags(variant):
        enabled=list(common)
        chosen=FEATURES.get(base) if variant=="B" and not aa else None
        if chosen:
            enabled.append(chosen)
        disabled=[f for f in all_features if f!=chosen]
        out=["--disable-features="+",".join(disabled)]
        if enabled:
            out.append("--enable-features="+",".join(enabled))
        if base=="v8-reducer":
            delay=4000 if variant=="B" and not aa else 8000
            out.append(f"--js-flags=--memory-reducer --memory-reducer-delay-ms={delay}")
        return out
    return flags("A"),flags("B"),spec["upstream"],state,spec["combined_sha256"] if state=="patched" else None


def build_receipt(src, output):
    """Record local source and build outputs; not a cryptographic build attestation."""
    src=Path(src).expanduser().resolve()
    out=Path(output).expanduser().resolve()
    state=source_state(src)
    spec=lock()
    binary=out/"Chromium.app/Contents/MacOS/Chromium"
    args=out/"args.gn"
    if not binary.is_file() or not args.is_file():
        raise ValueError("Expected macOS Chromium app and args.gn in output directory")
    v8=src/"v8"
    v8_head=git(v8,"rev-parse","HEAD").strip()
    if v8_head!=spec["v8_revision"] or git(v8,"status","--porcelain","--untracked-files=no"):
        raise ValueError("V8 checkout not clean/pinned")
    r={"upstream":spec["upstream"],"v8_revision":v8_head,"source_state":state,
       "patch_sha256":spec["combined_sha256"] if state=="patched" else None,
       "binary_sha256":digest(binary),"gn_args_sha256":digest(args),
       "gn_args":args.read_text(),"note":"Local receipt, not proof of compiler/runtime feature activation"}
    with (out/"memorylab-build.json").open("x") as f:
        json.dump(r,f,indent=2)
    return r
