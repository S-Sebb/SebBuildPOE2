"""Shared multiprocessing defaults and process-pool helpers."""

from __future__ import annotations

import multiprocessing as mp
import os
from concurrent.futures import ProcessPoolExecutor

# Default upper bound when callers omit --workers on large-core shared hosts (e.g. 96-core server).
# Keeps peak RSS comfortably under ~64 GB (~0.35-0.5 GB/worker under fork CoW) while still scaling well.
DEFAULT_WORKER_CAP: int = 48


def default_max_workers(
    requested: int | None = None,
    *,
    ram_per_worker_gb: float = 0.5,
    max_ram_gb: float = 48.0,
    default_cap: int = DEFAULT_WORKER_CAP,
) -> int:
    """Resolve worker count honoring an explicit user request while bounding auto-defaults for RAM safety."""
    cpu_cnt = max(1, os.cpu_count() or 1)
    if requested is not None:
        return max(1, min(int(requested), cpu_cnt))
    ram_cap = max(1, int(max_ram_gb / max(0.05, ram_per_worker_gb)))
    return max(1, min(cpu_cnt, default_cap, ram_cap))


def make_process_pool(max_workers: int) -> ProcessPoolExecutor:
    """Create a ``ProcessPoolExecutor`` using ``fork`` on POSIX when available to avoid re-import/pickle overhead."""
    workers = max(1, int(max_workers))
    if "fork" in mp.get_all_start_methods():
        return ProcessPoolExecutor(max_workers=workers, mp_context=mp.get_context("fork"))
    return ProcessPoolExecutor(max_workers=workers)
