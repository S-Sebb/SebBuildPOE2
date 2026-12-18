"""Regression tests for the resumable search pipeline's cache, coverage tracker, and score metrics."""

from __future__ import annotations

from pathlib import Path

import pytest

from sebbuild_poe2.search.cache import (
    EvalCache,
    IncrementalStatCache,
    canonical_signature,
    code_version_hash,
    compute_code_version_hash,
    default_cache_path,
    default_scratch_dir,
)
from sebbuild_poe2.search.coverage import CoverageTracker
from sebbuild_poe2.search.generators import _ensure_knapsack_binary, _python_fallback_fresh
from sebbuild_poe2.search.metrics import (
    invoker_dmg_equiv_ratio,
    load_checkpoint,
    save_checkpoint,
    sword_dmg_equiv_ratio,
)


def test_eval_cache_persists_and_separates_code_versions(tmp_path: Path) -> None:
    db = tmp_path / "cache.sqlite"
    sig_v1 = canonical_signature({"stage": 7, "nodes": ["1", "2"]}, version="ver1")
    sig_v2 = canonical_signature({"stage": 7, "nodes": ["1", "2"]}, version="ver2")
    assert sig_v1 != sig_v2
    assert len(code_version_hash()) == 20

    with EvalCache(db, batch_size=1) as c1:
        assert c1.get(sig_v1) == (False, None)
        c1.put(sig_v1, "invoker", 7, "full", {"score": 277.0353})
        c1.put(sig_v2, "invoker", 7, "full", None)

    with EvalCache(db) as c2:
        assert c2.get(sig_v1) == (True, {"score": 277.0353})
        assert c2.get(sig_v2) == (True, None)
        assert c2.hits == 2 and c2.misses == 0


def test_incremental_stat_cache_matches_full_sum() -> None:
    stats = {
        "1": {"es_pct": 10.0, "crit_multi": 15.0},
        "2": {"es_pct": 5.0, "attack_speed": 4.0},
        "3": {"crit_multi": 20.0, "mana_pct": 8.0},
    }
    ic = IncrementalStatCache(stats)
    p = frozenset({"1", "2"})
    c = frozenset({"1", "3"})
    base = ic.aggregate(p)
    assert base == {"es_pct": 15.0, "crit_multi": 15.0, "attack_speed": 4.0}
    inc = ic.aggregate(c, parent=p)
    full = IncrementalStatCache(stats).aggregate(c)
    assert inc == full


def test_coverage_tracker_merge_and_summary() -> None:
    t1 = CoverageTracker(["10", "20", "30"], ["99"], {"10": "N1", "99": "KS1"})
    t1.record_full_sim(
        ["10", "99"], archetype="es_ev", dimensions={"defense_type": "es_ev"}, region_sig="r1", sig="aaa"
    )
    t1.record_full_sim(
        ["10", "99"], archetype="es_ev", dimensions={"defense_type": "es_ev"}, region_sig="r1", sig="aaa"
    )
    t2 = CoverageTracker(["10", "20", "30"], ["99"], {"10": "N1", "99": "KS1"})
    t2.record_full_sim(["20"], archetype="ci_es", dimensions={"defense_type": "ci"}, region_sig="r2", sig="bbb")
    t1.merge(t2.to_dict())
    s = t1.summary()
    assert s["full_sim_evals"] == 3
    assert s["distinct_evaluated"] == 2
    assert s["evaluated_notables"] == 2
    assert s["never_evaluated_notables"] == 1
    assert s["never_evaluated_notable_frac"] == pytest.approx(1 / 3, abs=1e-4)
    assert s["evaluated_keystones"] == 1
    assert s["distinct_archetypes"] == 2
    assert "defense_type" in s["varied_dimensions"]


def test_damage_equivalent_conversions() -> None:
    # Matches pr390.txt / comparison-2ef1c-2eefd.csv conventions
    assert sword_dmg_equiv_ratio(1, 5.8084, 5.80773) * 100.0 == pytest.approx(99.9256, abs=0.01)
    assert sword_dmg_equiv_ratio(7, 15.44233, 15.4397024) * 100.0 == pytest.approx(99.7849, abs=0.01)
    assert 100.0 / invoker_dmg_equiv_ratio(1, 184.9216, 1215.0, 195.0, 187.3901) == pytest.approx(97.92, abs=0.05)


def test_code_version_hash_invalidates_on_data_change(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "VERSION").write_text("0.1.0\n")
    ref = tmp_path / "data" / "reference"
    ref.mkdir(parents=True)
    tree_f = ref / "tree-1.0.0.json"
    tree_f.write_text('{"nodes": {}}')
    h1 = compute_code_version_hash(tmp_path)
    tree_f.write_text('{"nodes": {"1": {}}}')
    h2 = compute_code_version_hash(tmp_path)
    assert h1 != h2

    db_dir = tmp_path / "data" / "poe2db_1.0"
    db_dir.mkdir(parents=True)
    (db_dir / "gem.txt").write_text("v1")
    h3 = compute_code_version_hash(tmp_path)
    assert h3 != h2

    monkeypatch.setenv("SEBBUILD_SCRATCH_DIR", str(tmp_path / "my_scratch"))
    monkeypatch.delenv("SEBBUILD_SEARCH_CACHE", raising=False)
    assert default_scratch_dir() == tmp_path / "my_scratch"
    assert default_cache_path() == tmp_path / "my_scratch" / "cache" / "eval_cache.sqlite"


def test_checkpoint_validates_code_version(tmp_path: Path) -> None:
    ck = tmp_path / "ckpt.json"
    save_checkpoint(ck, {"tier": "early", "results": []})
    loaded = load_checkpoint(ck)
    assert loaded is not None and loaded["tier"] == "early"
    ck.write_text('{"tier": "early", "code_version": "stale_00000000000000"}')
    assert load_checkpoint(ck) is None
    assert load_checkpoint(ck, check_version=False) is not None


def test_knapsack_binary_and_python_fallback(tmp_path: Path) -> None:
    import shutil

    if shutil.which("g++"):
        bin_path = _ensure_knapsack_binary(tmp_path)
        assert bin_path is not None and bin_path.is_file() and bin_path.parent == tmp_path

    adj = {
        "0": {"1", "2"},
        "1": {"0", "3"},
        "2": {"0", "4"},
        "3": {"1"},
        "4": {"2"},
    }
    feats = {k: [1.0, 0.5] for k in adj}
    eff = {k: {"isNotable": k in ("3", "4")} for k in adj}
    res = _python_fallback_fresh(
        "0",
        adj,
        feats,
        eff,
        attr_nodes=set(),
        jewel_nodes=set(),
        budgets=(2,),
        seed=42,
        reps=4,
        forbid_jewel_first=False,
        locked=("1",),
    )
    assert res
    for _, _, stages in res:
        assert len(stages) == 1 and len(stages[0]) == 2 and "1" in stages[0]
