"""Focused parity and performance-behavior tests for v15 optimizer & multiprocessing fixes."""

from __future__ import annotations

import copy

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
