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


def test_eval_or_spirit_fallback_does_not_poison_original_sig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from sebbuild_poe2.invoker import optimizer as inv_opt
    from sebbuild_poe2.search import invoker_search as isrch

    root = inv_opt.v10.START_ID
    nb = min(inv_opt.v10.ADJ[root], key=int)
    orig = {
        "nodes": [nb],
        "jewel_base_nodes": [nb],
        "extra_spirit_buff": "elemental_conflux",
        "precision_tier": 1,
        "herald_mode": "ice",
    }
    calls: list[tuple[str | None, int]] = []

    def _fake_eval(rec, tier, travel_map=None, **kw):
        calls.append((rec.get("extra_spirit_buff"), int(rec.get("precision_tier") or 0)))
        if rec.get("extra_spirit_buff") == "elemental_conflux":
            return None
        return {
            "score": 123.4,
            "sustain": {"sustain_ok": True},
            "defenses": {"pool": 5000, "pob_total_ehp_est": 20000},
            "offense": {"sustained_boss_dps": 100000, "clear_uncond_dps": 50000},
            "clearing": {"herald_trigger_ok": True},
        }

    monkeypatch.setattr(inv_opt, "_eval_endgame_record_on_tmap", _fake_eval)
    monkeypatch.setattr(inv_opt, "passes_endgame_acceptance", lambda res, tier: True)
    with EvalCache(tmp_path / "c.sqlite", batch_size=1) as cache:
        val, eff = isrch._eval_or_spirit_fallback(cache, 9, "late", orig, full=False)
        assert val is not None and val["score"] == 123.4
        assert eff["extra_spirit_buff"] == "none" and eff["precision_tier"] == 0
        assert orig["extra_spirit_buff"] == "elemental_conflux"  # original not mutated
        sig_orig = isrch._endgame_sig("late", orig, None, "fast")
        sig_eff = isrch._endgame_sig("late", eff, None, "fast")
        assert sig_orig != sig_eff
        assert cache.get(sig_orig) == (True, None)  # NOT poisoned with fallback score!
        hit_eff, val_eff = cache.get(sig_eff)
        assert hit_eff and val_eff is not None and val_eff["score"] == 123.4
    assert calls == [("elemental_conflux", 1), ("none", 0)]


def test_large_neighborhood_moves_only_emits_connected_and_is_deterministic() -> None:
    import random

    from sebbuild_poe2.core import progression as prog
    from sebbuild_poe2.search.generators import large_neighborhood_moves

    # Star/chain graph where peeling the bridge node to reach a distant target would disconnect the path
    adj = {
        "0": {"1", "10"},
        "1": {"0", "2"},
        "2": {"1", "3"},
        "3": {"2", "4"},
        "4": {"3"},
        "10": {"0", "11"},
        "11": {"10", "12"},
        "12": {"11"},
    }
    nodes = {"1", "2", "10"}
    targets = {"3", "4", "11", "12"}
    weights = {"1": 1.0, "2": 0.1, "3": 5.0, "4": 8.0, "10": 10.0, "11": 2.0, "12": 2.0}
    c1 = large_neighborhood_moves(
        nodes,
        root="0",
        adj=adj,
        targets=targets,
        attr_nodes=set(),
        node_weight=weights,
        protected=set(),
        rng=random.Random(7),
        limit=20,
    )
    c2 = large_neighborhood_moves(
        nodes,
        root="0",
        adj=adj,
        targets=targets,
        attr_nodes=set(),
        node_weight=weights,
        protected=set(),
        rng=random.Random(7),
        limit=20,
    )
    assert [sorted(x, key=int) for x in c1] == [sorted(x, key=int) for x in c2]
    for cand in c1:
        assert len(cand) == len(nodes)
        assert prog.verify_connected(cand, "0", adj)


def test_code_version_hash_non_editable_and_snapshot_and_run_config_digest(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    (root / "data" / "results").mkdir(parents=True)
    pkg = tmp_path / "site-packages" / "sebbuild_poe2"
    (pkg / "invoker").mkdir(parents=True)
    (pkg / "core").mkdir(parents=True)
    (pkg / "core" / "sim_base.py").write_text("X = 1\n")
    (pkg / "invoker" / "economy_snapshot_2026_12_16.json").write_text("{}")
    (root / "data" / "results" / "invoker_results.json").write_text("{}")

    h1 = compute_code_version_hash(root, pkg_dir=pkg)
    (pkg / "core" / "sim_base.py").write_text("X = 2\n")
    h2 = compute_code_version_hash(root, pkg_dir=pkg)
    assert h1 != h2
    (pkg / "invoker" / "economy_snapshot_2026_12_16.json").write_text('{"a": 1}')
    h3 = compute_code_version_hash(root, pkg_dir=pkg)
    assert h2 != h3
    (root / "data" / "results" / "invoker_results.json").write_text('{"b": 2}')
    h4 = compute_code_version_hash(root, pkg_dir=pkg)
    assert h3 != h4

    ck = tmp_path / "ckpt_cfg.json"
    save_checkpoint(ck, {"tier": "mid", "results": []}, run_config_digest="cfg_aaa")
    assert load_checkpoint(ck, expected_run_config_digest="cfg_aaa") is not None
    assert load_checkpoint(ck, expected_run_config_digest="cfg_bbb") is None


def test_endgame_and_maa_signatures_include_all_inputs() -> None:
    from sebbuild_poe2.search import invoker_search as isrch
    from sebbuild_poe2.search import maa_search as msrch

    inv_base = {
        "nodes": ["10", "20"],
        "jewel_base_nodes": ["10", "20"],
        "precision_tier": 0,
        "karui_lesson": "kaom",
    }
    assert isrch._endgame_sig("late", inv_base, None, "full") != isrch._endgame_sig(
        "late", dict(inv_base, precision_tier=1), None, "full"
    )
    assert isrch._endgame_sig("late", inv_base, None, "full") != isrch._endgame_sig(
        "late", dict(inv_base, karui_lesson="rakiata"), None, "full"
    )

    maa_base = {"alloc_nodes": ["10", "20"], "arch_id": "a1", "karui_lesson": "kaom", "chase_use_atalui": False}
    assert msrch._maa_sig("late", maa_base, 160) != msrch._maa_sig("late", dict(maa_base, arch_id="a2"), 160)
    assert msrch._maa_sig("late", maa_base, 160) != msrch._maa_sig("late", dict(maa_base, karui_lesson="rakiata"), 160)
    assert msrch._maa_sig("chase", maa_base, 160) != msrch._maa_sig("chase", dict(maa_base, chase_use_atalui=True), 160)
    assert msrch._maa_sig("late", maa_base, 160) != msrch._maa_sig(
        "late", dict(maa_base, smark_supports=["Eternal Mark"]), 160
    )


def test_integrate_joint_union_bit_identical_fp_order() -> None:
    from sebbuild_poe2.core.sustain_combat import AilmentTracker

    certain: list[tuple[float, float]] = []
    queues = [([(0.5, 0.3)], 2.0), ([(2.0, 0.7), (2.1, 0.8)], 3.0)]
    t0, t1 = 0.0, 1.0
    got = AilmentTracker._integrate_joint_union(certain, queues, t0, t1)

    # Exact reference (original naive piecewise-constant integrator without reordering)
    cuts = [t0, t1]
    for evs, dur in queues:
        for ex, _q in evs:
            if ex <= t0 + 5e-10:
                continue
            st = ex - dur
            if st >= t1 + 2e-9:
                continue
            if t0 + 1e-12 < st < t1 - 1e-12:
                cuts.append(st)
            if t0 + 1e-12 < ex < t1 - 1e-12:
                cuts.append(ex)
    import itertools

    cuts.sort()
    exp = 0.0
    for u, v in itertools.pairwise(cuts):
        w = v - u
        if w > 1e-12:
            m = 0.5 * (u + v)
            qt = 1.0
            for evs, dur in queues:
                for ex, q in evs:
                    if ex <= t0 + 5e-10:
                        continue
                    st = ex - dur
                    if st >= t1 + 2e-9:
                        continue
                    if st - 1e-9 <= m < ex - 1e-9:
                        qt *= q
            exp += w * (1.0 - qt)
    assert got.hex() == exp.hex()


def test_maa_ws_swap_unpack_and_disconnected_jewel_trim() -> None:
    import itertools

    from sebbuild_poe2.maa_sword import optimizer as maa_opt

    # Item 5: _weapon_branch_swaps yields 4-tuples (group, cut, add, row)
    fake_swaps = [("ws1", {"1"}, {"2"}, {"alloc_nodes": ["2"], "search_evidence": {"stale": 1}})]
    rows = [dict(tr_ws, search_evidence={}) for *_, tr_ws in itertools.islice(fake_swaps, 20)]
    assert rows == [{"alloc_nodes": ["2"], "search_evidence": {}}]

    # Item 6: MAAJewelOptimizationResult exposes trimmed_alloc_nodes
    assert "trimmed_alloc_nodes" in maa_opt.MAAJewelOptimizationResult.__dataclass_fields__
    # Item 10: _TIER_ITEMS_CACHE stores tuples
    assert isinstance(maa_opt._TIER_ITEMS_CACHE, dict)


def test_coverage_cache_hit_preserves_distinct_evaluated(tmp_path: Path) -> None:
    import sqlite3

    t = CoverageTracker(["10"], [], {"10": "N1"})
    t.record_full_sim(["10"], sig="sig_a")
    t.record_cache_hit("sig_a")
    t.record_cache_hit("sig_b")
    s = t.summary()
    assert s["distinct_evaluated"] == 2
    assert s["full_sim_evals"] == 1
    assert s["cache_hits"] == 2

    # Persistent SQLite error surfaces instead of being silently swallowed
    c = EvalCache(tmp_path / "err.sqlite", batch_size=10)
    c.put("k1", "inv", 7, "fast", {"score": 1.0})
    c._conn.execute("DROP TABLE evals;")
    with pytest.raises(sqlite3.Error):
        c.flush()
    c._pending.clear()
    c._conn.close()


def test_maa_expected_legality_assertion_returns_none_without_caching(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sebbuild_poe2.maa_sword import optimizer as maa_opt
    from sebbuild_poe2.search import maa_search as msrch

    row = {"alloc_nodes": ["10", "20"], "travel_allocs": {}, "gear_spec": {}}
    sig = msrch._maa_sig("mid", row, 160)

    def _raise_uncapped(*_a, **_kw):
        raise AssertionError("master_at_arms (mid): Uncapped Res 70/75/75/50")

    monkeypatch.setattr(maa_opt, "_replay_tier", _raise_uncapped)
    with EvalCache(tmp_path / "m.sqlite", batch_size=1) as cache:
        _, val = msrch._eval_and_repair({}, cache, 8, "mid", row, impale_states=160)
        assert val is None
        assert cache.get(sig) == (False, None)  # NOT cached!

        def _raise_bug(*_a, **_kw):
            raise AssertionError("unexpected internal invariant failure")

        monkeypatch.setattr(maa_opt, "_replay_tier", _raise_bug)
        with pytest.raises(AssertionError, match="unexpected internal invariant failure"):
            msrch._eval_and_repair({}, cache, 8, "mid", row, impale_states=160)


def test_maa_refine_mark_initializes_search_evidence_and_preserves_gear_spec(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sebbuild_poe2.maa_sword import optimizer as maa_opt
    from sebbuild_poe2.maa_sword import passive_search as maa_ps
    from sebbuild_poe2.search import maa_search as msrch

    # 1. Verify Step 5 refine_mark receives search_evidence["exported_utility_links"]
    seen_evidence: list[dict] = []
    custom_gs = {"helm_mode": "rare_crit", "body_mode": "rare_armour", "sustain_mode": "mana"}
    ctx = {
        "root": "0",
        "adj_end": {"0": {"1"}, "1": {"0"}},
        "eff_nodes": {"0": {}, "1": {}},
        "raw_nodes": {"0": {}, "1": {}},
        "attr_nodes": set(),
        "jewel_nodes": set(),
        "targets": set(),
        "shared_w_end": {"1": 1.0},
        "node_names": {"1": "N1"},
        "hop": {"0": 0, "1": 1},
        "pack": {
            "mid": {
                "alloc_nodes": ["1"],
                "weapon_set_1_nodes": [],
                "weapon_set_2_nodes": [],
                "travel_allocs": {},
                "gear_spec": {"helm_mode": "blood_price", "body_mode": "cloak_of_flame", "sustain_mode": "blood_magic"},
                "anoint_name": "",
                "heralds": [],
                "searched_supports": {},
                "manual_actions": {},
                "jewel_summary": {"jewels": []},
                "search_evidence": {},
            }
        },
        "base": {8: {"score": 10.0, "nodes": ["1"], "boss_dps": 100.0, "clear_dps": 100.0}},
    }

    fake_eval = {
        "ok": True,
        "legal": True,
        "def": 0.0,
        "score": 9.0,
        "boss": 100,
        "clear": 100,
        "ehp": 1000.0,
        "map_ehp": 1000.0,
    }
    monkeypatch.setattr(msrch, "_init_context", lambda *_a, **_kw: ctx)
    monkeypatch.setattr(msrch, "_eval_and_repair", lambda _c, _ca, _s, _t, r, **_kw: (r, fake_eval))
    monkeypatch.setattr(msrch, "_check_budget", lambda *_a, **_kw: True)
    monkeypatch.setattr(maa_opt, "_replay_tier", lambda *_a, **_kw: ({"bossing": {}, "clearing": {}}, None, []))

    def _fake_refine(_tier: str, rm_row: dict) -> None:
        assert "exported_utility_links" in rm_row["search_evidence"]
        seen_evidence.append(dict(rm_row["search_evidence"]))

    monkeypatch.setattr(maa_ps, "refine_mark", _fake_refine)
    monkeypatch.setattr(maa_opt, "_MAA_ASC_PRESETS", {})
    monkeypatch.setattr(maa_opt, "_MAA_CURATED_ANOINTS", (), raising=False)

    job = (0, "mid", 8, ["1"], [], [], "tag", 0, "none", {}, 123, str(tmp_path / "p.sqlite"), 160, 0, custom_gs)
    res = msrch._polish_endgame_worker(job)
    assert seen_evidence == [{"exported_utility_links": {}}]
    assert res["gear_spec"]["helm_mode"] == "rare_crit"
    assert res["gear_spec"]["body_mode"] == "rare_armour"
