"""Shared multiprocessing defaults and process-pool helpers."""

from __future__ import annotations

import multiprocessing as mp
import os
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

# Default upper bound when callers omit --workers on large-core shared hosts (e.g. 96-core server).
# Keeps peak RSS bounded (~0.5 GB/worker conservative under fork CoW) while still scaling well.
DEFAULT_WORKER_CAP: int = 48
DEFAULT_RAM_PER_WORKER_GB: float = 0.5
DEFAULT_MAX_RAM_GB: float = 24.0
_AVAIL_RAM_FRACTION: float = 0.8


def available_cpu_count() -> int:
    """Return usable CPU count respecting process CPU affinity when available."""
    if hasattr(os, "sched_getaffinity"):
        try:
            return max(1, len(os.sched_getaffinity(0)))
        except (OSError, PermissionError):
            pass
    return max(1, os.cpu_count() or 1)


def available_memory_gb() -> float | None:
    """Return currently available memory in GiB, respecting cgroup v2/v1 limits when present."""
    candidates: list[float] = []
    try:
        with open("/proc/meminfo", encoding="utf-8") as fh:
            info: dict[str, int] = {}
            for line in fh:
                if line.startswith(("MemAvailable:", "MemFree:")):
                    parts = line.split()
                    if len(parts) >= 2:
                        info[parts[0].rstrip(":")] = int(parts[1]) * 1024
            avail = info.get("MemAvailable", info.get("MemFree"))
            if avail is not None and avail >= 0:
                candidates.append(avail / (1024.0**3))
    except (FileNotFoundError, PermissionError):
        pass
    if not candidates and hasattr(os, "sysconf"):
        try:
            pages = os.sysconf("SC_AVPHYS_PAGES")
            page_sz = os.sysconf("SC_PAGE_SIZE")
            if pages >= 0 and page_sz > 0:
                candidates.append((pages * page_sz) / (1024.0**3))
        except (OSError, ValueError):
            pass
    # Cgroup v2 limits: the process's own cgroup and every ancestor (e.g. systemd user slices
    # and `systemd-run --scope -p MemoryMax=...`), not just the mount root.
    candidates.extend(_cgroup_v2_headroom_gb())
    # Cgroup v1 limit (if configured and < 1 PiB sentinel)
    try:
        lim_raw = Path("/sys/fs/cgroup/memory/memory.limit_in_bytes").read_text(encoding="utf-8").strip()
        if lim_raw.isdigit():
            lim = int(lim_raw)
            if 0 < lim < (1 << 50):
                cur = int(Path("/sys/fs/cgroup/memory/memory.usage_in_bytes").read_text(encoding="utf-8").strip())
                candidates.append(max(0.0, (lim - cur) / (1024.0**3)))
    except (FileNotFoundError, PermissionError):
        pass
    return min(candidates) if candidates else None


def _cgroup_v2_headroom_gb() -> list[float]:
    """Remaining memory (GiB) under each finite cgroup v2 ``memory.max`` on this process's cgroup path."""
    out: list[float] = []
    root = Path("/sys/fs/cgroup")
    try:
        rel = ""
        for line in Path("/proc/self/cgroup").read_text(encoding="utf-8").splitlines():
            if line.startswith("0::"):
                rel = line[3:].strip()
                break
    except (FileNotFoundError, PermissionError):
        rel = ""
    parts = [p for p in rel.split("/") if p and p != ".."]
    dirs = [root.joinpath(*parts[:i]) for i in range(len(parts), -1, -1)]
    for d in dirs:
        try:
            lim_raw = (d / "memory.max").read_text(encoding="utf-8").strip()
            if not lim_raw.isdigit():
                continue
            lim = int(lim_raw)
            cur = int((d / "memory.current").read_text(encoding="utf-8").strip())
            if lim > 0:
                out.append(max(0.0, (lim - cur) / (1024.0**3)))
        except (FileNotFoundError, PermissionError):
            continue
    return out


def default_max_workers(
    requested: int | None = None,
    *,
    ram_per_worker_gb: float = DEFAULT_RAM_PER_WORKER_GB,
    max_ram_gb: float = DEFAULT_MAX_RAM_GB,
    default_cap: int = DEFAULT_WORKER_CAP,
) -> int:
    """Resolve worker count honoring an explicit user request while bounding auto-defaults for affinity and RAM."""
    cpu_cnt = available_cpu_count()
    if requested is not None:
        return max(1, min(int(requested), cpu_cnt))
    ram_budget_gb = max(0.0, float(max_ram_gb))
    avail_gb = available_memory_gb()
    if avail_gb is not None:
        ram_budget_gb = min(ram_budget_gb, max(0.0, avail_gb * _AVAIL_RAM_FRACTION))
    ram_cap = max(1, int(ram_budget_gb / max(0.05, ram_per_worker_gb)))
    return max(1, min(cpu_cnt, default_cap, ram_cap))


def make_process_pool(max_workers: int) -> ProcessPoolExecutor:
    """Create a ``ProcessPoolExecutor`` using ``fork`` on POSIX when available to avoid re-import/pickle overhead."""
    workers = max(1, int(max_workers))
    if "fork" in mp.get_all_start_methods():
        return ProcessPoolExecutor(max_workers=workers, mp_context=mp.get_context("fork"))
    return ProcessPoolExecutor(max_workers=workers)
