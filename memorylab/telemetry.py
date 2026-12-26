"""Process-level telemetry. macOS physical footprint is not virtual size or RSS."""
import ctypes
import os
import platform
import re
import subprocess
from collections import defaultdict
from pathlib import Path

MIB = 1024 * 1024


class RusageV0(ctypes.Structure):
    _fields_ = [("uuid", ctypes.c_uint8 * 16)] + [
        (name, ctypes.c_uint64) for name in (
            "user_time", "system_time", "pkg_idle_wkups", "interrupt_wkups",
            "pageins", "wired_size", "resident_size", "phys_footprint",
            "proc_start_abstime", "proc_exit_abstime",
        )
    ]


def _mac_rusage(pid, fn):
    usage = RusageV0()
    if fn(pid, 0, ctypes.byref(usage)) != 0:
        return None
    return {"bytes": int(usage.phys_footprint),
            "rss_bytes": int(usage.resident_size),
            "start_id": str(usage.proc_start_abstime),
            "idle_wakeups": int(usage.pkg_idle_wkups),
            "cpu_s": (usage.user_time + usage.system_time) / 1e9}


class ProcessReader:
    def __init__(self):
        self.os = platform.system()
        if self.os == "Darwin":
            self.lib = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
            self.fn = self.lib.proc_pid_rusage
            self.fn.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
            self.fn.restype = ctypes.c_int
            self.metric = "macos_sum_phys_footprint_bytes"
        elif self.os == "Linux":
            self.metric = "linux_sum_pss_bytes"
        else:
            raise RuntimeError("Supported collectors: macOS (physical footprint), Linux (PSS; diagnostic only).")

    def read(self, pid):
        if self.os == "Darwin":
            return _mac_rusage(pid, self.fn)
        try:
            fields = {}
            for line in Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines():
                if line.startswith(("Pss:", "Rss:")):
                    k, v = line.split(":", 1)
                    fields[k] = int(v.split()[0]) * 1024
            # stat field 22 is the start time; comm may contain spaces and parentheses.
            stat = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
            cpu = (int(stat[11]) + int(stat[12])) / os.sysconf("SC_CLK_TCK")
            return {"bytes": fields["Pss"], "rss_bytes": fields["Rss"],
                    "start_id": stat[19], "cpu_s": cpu}
        except (OSError, KeyError, ValueError, IndexError):
            return None


def aggregate(processes, reader):
    """Deduplicate PIDs; never replace unavailable memory with zero."""
    rows, seen, by_type = [], set(), defaultdict(int)
    for p in processes:
        pid = int(p["id"])
        if pid <= 0 or pid in seen:
            continue
        seen.add(pid)
        data = reader.read(pid)
        if data is not None:
            row = {"pid": pid, "type": p["type"], **data}
            if "cpuTime" in p:
                row["cpu_s"] = p["cpuTime"]
            rows.append(row)
            by_type[p["type"]] += data["bytes"]
    complete = bool(seen) and len(rows) == len(seen)
    return {"metric": reader.metric,
            "footprint_bytes": sum(x["bytes"] for x in rows) if complete else None,
            "observed_footprint_bytes": sum(x["bytes"] for x in rows),
            "expected_processes": len(seen), "measured_processes": len(rows),
            "complete": complete, "by_type_bytes": dict(by_type), "processes": rows}


def command(*args):
    try:
        return subprocess.check_output(args, text=True, timeout=5).strip()
    except (OSError, subprocess.SubprocessError):
        return None


def system_sample():
    """System-wide diagnostics; not attributed to Chrome."""
    if platform.system() == "Darwin":
        raw = command("vm_stat") or ""
        m = re.search(r"page size of (\d+) bytes", raw)
        page = int(m.group(1)) if m else None
        values = {k: int(v) for k, v in re.findall(r"^([^:\n]+):\s*(\d+)\.", raw, re.M)}
        swap = command("sysctl", "-n", "vm.swapusage")
        return {"page_size": page,
                "compressed_bytes": values.get("Pages occupied by compressor") * page
                if page and "Pages occupied by compressor" in values else None,
                "swapouts_pages": values.get("Swapouts"), "swapins_pages": values.get("Swapins"),
                "swapusage": swap}
    if platform.system() == "Linux":
        try:
            raw = Path("/proc/meminfo").read_text()
            vals = {k: int(v) * 1024 for k, v in re.findall(r"^(\w+):\s+(\d+) kB", raw, re.M)}
            return {"available_bytes": vals.get("MemAvailable"),
                    "swap_used_bytes": vals["SwapTotal"] - vals["SwapFree"]}
        except (OSError, KeyError):
            return {}
    return {}


def live_chrome_processes():
    """Read-only macOS monitor; do not expose process command lines or tab URLs."""
    if platform.system() != "Darwin":
        raise RuntimeError("Live installed-browser monitor is macOS-only.")
    output = command("ps", "-axo", "pid=,command=")
    if output is None:
        raise RuntimeError("Could not enumerate Chrome processes")
    rows = []
    for line in output.splitlines():
        bits = line.strip().split(None, 1)
        if len(bits) != 2:
            continue
        pid, cmd = bits
        if not re.search(r"/(?:Google Chrome(?: Canary| Beta| Dev| for Testing)?|Chromium)\.app/Contents/", cmd):
            continue
        t = re.search(r"(?:^|\s)--type=([^\s]+)", cmd)
        rows.append({"id": int(pid), "type": t.group(1) if t else
                     ("helper" if "Helper" in cmd else "browser")})
    return rows
