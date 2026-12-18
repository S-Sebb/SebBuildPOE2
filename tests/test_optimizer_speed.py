"""Fast regression tests for optimizer parallelism, BFS parity, and fail-fast checks."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from sebbuild_poe2.core import progression as prog
from sebbuild_poe2.core.parallel import DEFAULT_WORKER_CAP, default_max_workers
from sebbuild_poe2.core.sustain_combat import FixedStepLeech


def test_default_max_workers_respects_request_and_caps(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "cpu_count", lambda: 96)
    assert default_max_workers(None) == DEFAULT_WORKER_CAP
    assert default_max_workers(64) == 64
    assert default_max_workers(200) == 96
    assert default_max_workers(0) == 1
    assert default_max_workers(None, ram_per_worker_gb=4.0, max_ram_gb=20.0) == 5


def test_multi_source_bfs_matches_path_within_allowed() -> None:
    adj = {
        "0": {"2", "10", "1"},
        "1": {"0", "3", "4"},
        "2": {"0", "4", "5"},
        "3": {"1", "6"},
        "4": {"1", "2", "6"},
        "5": {"2", "7"},
        "6": {"3", "4", "8"},
        "7": {"5", "8"},
        "8": {"6", "7"},
        "10": {"0", "11"},
        "11": {"10"},
    }
    s_adj = prog.as_sorted_adj(adj)
    allowed = set(adj.keys()) - {"5"}
    src = {"0", "10"}
    prev, dist = prog.multi_source_shortest_paths_within(src, allowed, s_adj, max_hops=3)
    for tgt in sorted(adj.keys(), key=int):
        if tgt in src:
            continue
        ref = prog.path_within_allowed(src, tgt, allowed, adj, include_src=False)
        if ref is not None and len(ref) > 3:
            ref = None
        got = prog.extract_bfs_path(prev, tgt) if tgt in prev else None
        assert got == ref, f"Mismatch for {tgt}: got={got}, ref={ref}"
        if ref is not None:
            assert dist[tgt] == len(ref)
        # Also verify SortedAdj fast path inside path_within_allowed
        assert prog.path_within_allowed(src, tgt, allowed, s_adj, include_src=False) == prog.path_within_allowed(
            src, tgt, allowed, adj, include_src=False
        )


def test_fixed_step_leech_deque_monotonic_expiry() -> None:
    fl = FixedStepLeech(ticks_per_second=10)
    assert fl.rate(0) == 0.0
    fl.hit(0, 50.0)
    fl.hit(2, 30.0)
    assert fl.rate(5) == 50.0
    assert fl.rate(10) == 30.0  # first instance expired at tick 10
    fl.hit(11, 80.0)  # stronger newer hit subsumes 30.0
    assert len(fl.active) == 1
    assert fl.rate(20) == 80.0
    assert fl.rate(21) == 0.0
    fl.hit(22, 40.0)
    fl.clear()
    assert fl.rate(22) == 0.0


def test_invoker_optimize_fails_fast_on_corrupt_incumbent(tmp_path: Path) -> None:
    from sebbuild_poe2.invoker import optimizer as inv_opt

    bad = tmp_path / "bad.json"
    bad.write_text("{not valid json")
    with pytest.raises(ValueError, match="Invalid JSON in retain_incumbent_path"):
        inv_opt.optimize_full_v10_pack(max_workers=1, retain_incumbent_path=bad)
