"""Runtime metrics and memory-pressure policy for Apple Silicon."""

import os
import re
import subprocess
import time

from . import config


def _run(cmd, timeout=5):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except Exception:
        return ""


def _sysctl(name):
    return _run(["/usr/sbin/sysctl", "-n", name]).strip()


def memory():
    total = int(_sysctl("hw.memsize") or 0)
    vm = _run(["/usr/bin/vm_stat"])
    page = int((re.search(r"page size of (\d+)", vm) or [0, 16384])[1])
    pages = {k.strip().lower(): int(v.strip().rstrip(".")) for k, v in re.findall(r"^(Pages [^:]+):\s+(\d+)\.?$", vm, re.M)}
    free = (pages.get("pages free", 0) + pages.get("pages inactive", 0) + pages.get("pages speculative", 0)) * page
    wired = pages.get("pages wired down", 0) * page
    compressed = pages.get("pages occupied by compressor", 0) * page
    swap = _sysctl("vm.swapusage")
    used_swap = re.search(r"used = ([\d.]+)M", swap)
    level = _sysctl("kern.memorystatus_vm_pressure_level")
    pressure = {"1": "normal", "2": "warning", "4": "critical"}.get(level, "unknown")
    return {"total_gb": round(total / 1e9, 1), "available_gb": round(free / 1e9, 1),
            "wired_gb": round(wired / 1e9, 1), "compressed_gb": round(compressed / 1e9, 1),
            "swap_used_mb": float(used_swap.group(1)) if used_swap else None, "pressure": pressure}


def thermal():
    out = _run(["/usr/bin/pmset", "-g", "therm"])
    limit = re.search(r"CPU_Speed_Limit\s*=\s*(\d+)", out)
    warn = "thermal warning level" in out.lower() and "no thermal warning" not in out.lower()
    return {"cpu_speed_limit_pct": int(limit.group(1)) if limit else 100, "warning": warn}


def gpu():
    out = _run(["/usr/sbin/ioreg", "-r", "-c", "AGXAccelerator", "-d", "1"])
    util = re.search(r'"Device Utilization %"=(\d+)', out)
    mem = re.search(r'"In use system memory"=(\d+)', out)
    return {"utilization_pct": int(util.group(1)) if util else None,
            "in_use_memory_gb": round(int(mem.group(1)) / 1e9, 2) if mem else None}


def snapshot():
    load1, load5, _ = os.getloadavg()
    return {"ts": time.time(), "cpu": {"load1": round(load1, 2), "load5": round(load5, 2),
                                       "cores": os.cpu_count()},
            "memory": memory(), "gpu": gpu(), "thermal": thermal()}


def budget(mem=None):
    """Context/image budget that keeps headroom for macOS, browsers and Ghost under memory pressure."""
    mem = mem or memory()
    pressure, avail = mem.get("pressure"), mem.get("available_gb") or 0
    swap = mem.get("swap_used_mb") or 0
    if pressure == "critical" or avail < 3:
        return {"context": 8192, "max_images": 1, "allow_large_models": False, "reason": "critical memory pressure"}
    if pressure == "warning" or avail < 6 or swap > 2048:
        return {"context": 16384, "max_images": 1, "allow_large_models": False, "reason": "memory pressure"}
    return {"context": config.CONTEXT, "max_images": config.MAX_IMAGES, "allow_large_models": True,
            "reason": "normal"}
