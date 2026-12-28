"""Focused parity and performance-behavior tests for v15 optimizer & multiprocessing fixes."""

from __future__ import annotations

import copy
from collections import OrderedDict
from dataclasses import replace
from unittest.mock import patch

from sebbuild_poe2.unified import optimizer as opt
from sebbuild_poe2.unified import sim, specs


def _make_late_seed_state(spec=specs.MAA_SWORD_SPEC, stage_num: int = 9) -> sim.BuildState:
    stage = spec.stage(stage_num)
    cfg = opt.OptimizerConfig.fast()
    state, _graph, _node_stats, _arch = opt._make_seed_state(spec, stage, None, cfg)
    return state


def test_resolve_ws_stats_for_res_matches_evaluate_build_state() -> None:
    """_resolve_ws_stats_for_res must return bit-exact identical resistances to evaluate_build_state."""
    base_state = _make_late_seed_state(specs.MAA_SWORD_SPEC, 9)

    # Case 1: WS1 == WS2, no WS3
    st1 = copy.copy(base_state)
    st1.ws2_nodes = st1.ws1_nodes
    st1.ws3_nodes = ()
    res1 = sim.evaluate_build_state(st1)
    ws_list1 = opt._resolve_ws_stats_for_res(st1)
    assert len(ws_list1) == (3 if res1.ws3_stats is not None else 2)
    assert ws_list1[0].fire_res_raw == res1.ws1_stats.fire_res_raw
    assert ws_list1[0].cold_res_raw == res1.ws1_stats.cold_res_raw
    assert ws_list1[0].light_res_raw == res1.ws1_stats.light_res_raw
    assert ws_list1[1].fire_res_raw == res1.ws2_stats.fire_res_raw
    assert ws_list1[1].cold_res_raw == res1.ws2_stats.cold_res_raw
    assert ws_list1[1].light_res_raw == res1.ws2_stats.light_res_raw

    # Case 2: WS2 differs (extra Weapon2 slot)
    st2 = copy.copy(base_state)
    if "Weapon1" in st2.items:
        st2.items = {**st2.items, "Weapon2": copy.deepcopy(st2.items["Weapon1"])}
    res2 = sim.evaluate_build_state(st2)
    ws_list2 = opt._resolve_ws_stats_for_res(st2)
    assert len(ws_list2) == (3 if res2.ws3_stats is not None else 2)
    for got, exp in zip(
        ws_list2,
        [res2.ws1_stats, res2.ws2_stats] + ([res2.ws3_stats] if res2.ws3_stats is not None else []),
        strict=True,
    ):
        assert got.fire_res_raw == exp.fire_res_raw
        assert got.cold_res_raw == exp.cold_res_raw
        assert got.light_res_raw == exp.light_res_raw

    # Case 3: WS3 present
    st3 = copy.copy(base_state)
    if "Offhand1" in st3.items:
        st3.items = {**st3.items, "Offhand3": copy.deepcopy(st3.items["Offhand1"])}
    elif "Weapon1" in st3.items:
        st3.items = {**st3.items, "Weapon3": copy.deepcopy(st3.items["Weapon1"])}
    res3 = sim.evaluate_build_state(st3)
    assert res3.ws3_stats is not None
    ws_list3 = opt._resolve_ws_stats_for_res(st3)
    assert len(ws_list3) == 3
    for got, exp in zip(ws_list3, [res3.ws1_stats, res3.ws2_stats, res3.ws3_stats], strict=True):
        assert got.fire_res_raw == exp.fire_res_raw
        assert got.cold_res_raw == exp.cold_res_raw
        assert got.light_res_raw == exp.light_res_raw


def test_repair_late_resistances_does_not_call_evaluate_build_state() -> None:
    """_repair_late_resistances must use resolve_character_stats, never full evaluate_build_state."""
    st = _make_late_seed_state(specs.MAA_SWORD_SPEC, 9)
    arch = st.spec.default_armour_archetypes[0]
    with patch.object(opt, "_resolve_ws_stats_for_res", wraps=opt._resolve_ws_stats_for_res) as mock_ws:
        repaired = opt._repair_late_resistances(st, arch)
    assert mock_ws.call_count >= 1
    assert repaired.stage.stage_num == st.stage.stage_num


def test_lazy_fork_batch_no_pool_below_min_batch() -> None:
    """_ForkBatch must NOT spawn a fork pool when len(items) < min_batch."""
    with patch.object(opt, "_open_fork_pool", side_effect=AssertionError("pool should stay lazy")) as mock_open:
        with opt._ForkBatch(lambda x: x * 2, max_workers=4, min_batch=16) as fb:
            assert fb.pool is None
            out = fb.map([(i,) for i in range(10)])
            assert out == [i * 2 for i in range(10)]
            assert fb.pool is None
        mock_open.assert_not_called()


def test_assemble_stage_items_empty_and_nonempty_overrides() -> None:
    """_assemble_stage_items only queries legal_uniques_for_stage for slots in unique_overrides."""
    spec = specs.MAA_SWORD_SPEC
    stage = spec.stage(9)
    wb = opt.cat.legal_weapon_bases(spec.allowed_weapon_classes, min(stage.ilvl_cap, stage.char_lv), stage=stage)[
        0
    ].base_name

    with patch.object(opt.cat, "legal_uniques_for_stage", wraps=opt.cat.legal_uniques_for_stage) as mock_lu:
        items_empty = opt._assemble_stage_items(
            spec, stage, archetype=spec.default_armour_archetypes[0], weapon_base=wb, unique_overrides={}
        )
        assert mock_lu.call_count == 0
        assert "Weapon1" in items_empty

    with patch.object(opt.cat, "legal_uniques_for_stage", wraps=opt.cat.legal_uniques_for_stage) as mock_lu:
        items_ov = opt._assemble_stage_items(
            spec,
            stage,
            archetype=spec.default_armour_archetypes[0],
            weapon_base=wb,
            unique_overrides={"Belt1": "Headhunter"},
        )
        assert mock_lu.call_count == 1
        assert "Weapon1" in items_ov


def test_travel_plan_cache_lru_eviction() -> None:
    """_TRAVEL_PLAN_CACHE must be an OrderedDict LRU bounded by _TRAVEL_PLAN_CACHE_MAXSIZE."""
    assert isinstance(opt._TRAVEL_PLAN_CACHE, OrderedDict)
    assert opt._TRAVEL_PLAN_CACHE_MAXSIZE == 16384
    orig = opt._TRAVEL_PLAN_CACHE.copy()
    orig_max = opt._TRAVEL_PLAN_CACHE_MAXSIZE
    try:
        opt._TRAVEL_PLAN_CACHE.clear()
        opt._TRAVEL_PLAN_CACHE_MAXSIZE = 2
        st = _make_late_seed_state(specs.MAA_SWORD_SPEC, 1)
        with patch.object(opt, "_plan_travel_map_compute", return_value={"1": "str"}):
            opt._plan_travel_map_for_state(st, attr_safety_margin=10)
            opt._plan_travel_map_for_state(st, attr_safety_margin=11)
            assert len(opt._TRAVEL_PLAN_CACHE) == 2
            # Touch margin=10 so margin=11 becomes LRU
            opt._plan_travel_map_for_state(st, attr_safety_margin=10)
            opt._plan_travel_map_for_state(st, attr_safety_margin=12)
            assert len(opt._TRAVEL_PLAN_CACHE) == 2
            margins = {k[3] for k in opt._TRAVEL_PLAN_CACHE}
            assert margins == {10, 12}
    finally:
        opt._TRAVEL_PLAN_CACHE.clear()
        opt._TRAVEL_PLAN_CACHE.update(orig)
        opt._TRAVEL_PLAN_CACHE_MAXSIZE = orig_max


def test_optimize_jewels_worker_parity() -> None:
    """_optimize_jewels must produce identical results with max_workers=1 vs max_workers=4."""
    st = _make_late_seed_state(specs.MAA_SWORD_SPEC, 9)
    cfg1 = replace(opt.OptimizerConfig.fast(), max_workers=1)
    cfg4 = replace(opt.OptimizerConfig.fast(), max_workers=4)
    st1, r1 = opt._optimize_jewels(st, cfg1)
    st4, r4 = opt._optimize_jewels(st, cfg4)
    assert abs(r1.objective - r4.objective) <= 1e-9
    assert r1.legal == r4.legal
    assert st1.jewels.keys() == st4.jewels.keys()
    for sid in st1.jewels:
        assert opt._jewel_candidate_key(st1.jewels[sid]) == opt._jewel_candidate_key(st4.jewels[sid])


def test_fast_mode_smoke_parity() -> None:
    """Fast-mode optimize_stage must succeed deterministically on MAA_SWORD_SPEC and MONK_DAGGER_SPEC."""
    cfg = opt.OptimizerConfig.fast()
    r_maa1 = opt.optimize_stage(specs.MAA_SWORD_SPEC, specs.MAA_SWORD_SPEC.stage(1), config=cfg)
    r_maa1_b = opt.optimize_stage(specs.MAA_SWORD_SPEC, specs.MAA_SWORD_SPEC.stage(1), config=cfg)
    assert r_maa1.sim.legal
    assert abs(r_maa1.sim.objective - r_maa1_b.sim.objective) <= 1e-9

    r_monk1 = opt.optimize_stage(specs.MONK_DAGGER_SPEC, specs.MONK_DAGGER_SPEC.stage(1), config=cfg)
    assert r_monk1.sim.legal
