"""Focused unit tests for Wave 3 (v20c) optimizer fixes."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest

from sebbuild_poe2.core import exact_tree_solver as ets
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import progression as prog
from sebbuild_poe2.unified import optimizer as opt
from sebbuild_poe2.unified import sim

_REPO_ROOT = Path(__file__).resolve().parents[1]
_MAA_JSON = _REPO_ROOT / "builds" / "maa_sword_zh_tw" / "maa_sword_unified_results.json"


def _load_chase_state() -> sim.BuildState:
    ubr = opt.UnifiedBuildResults.load_json(_MAA_JSON)
    return copy.deepcopy(ubr.stage("chase").state)


def test_melee_gem_lv_probe_stays_positive_on_mana_headroom_objective_drop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When +1 gem level boosts DPS by +5% but mana headroom drops objective slightly, melee_gem_lv stays > 0."""
    st = _load_chase_state()
    base_res = sim.evaluate_build_state(st)
    real_eval = sim.evaluate_build_state

    def _fake_eval(
        state: sim.BuildState,
        extra_tree_stats: dict[str, float] | None = None,
        relax_attrs: bool = False,
        **kwargs: Any,
    ) -> sim.SimResult:
        r = real_eval(state, extra_tree_stats=extra_tree_stats, relax_attrs=relax_attrs, **kwargs)
        if extra_tree_stats and any(str(k).startswith("prism_lv:") for k in extra_tree_stats):
            # Simulate a +5% DPS gain paired with a tiny mana-headroom objective dip and same violation count.
            r = copy.copy(r)
            r.boss = copy.copy(r.boss)
            r.clear = copy.copy(r.clear)
            r.expedition = copy.copy(r.expedition)
            r.boss.dps = float(r.boss.dps) * 1.05
            r.clear.dps = float(r.clear.dps) * 1.05
            r.expedition.dps = float(r.expedition.dps) * 1.05
            r.objective = float(base_res.objective) - 0.02
            r.violations = tuple(base_res.violations)
        return r

    monkeypatch.setattr(sim, "evaluate_build_state", _fake_eval)
    sw, _sh = opt._compute_gear_stat_weights_and_shadows(st, base_res, st.stage)

    assert sw["melee_gem_lv"] > 0.04
    assert sw["all_gem_lv"] > 0.04
    assert sw["all_skill_lv"] == pytest.approx(sw["all_gem_lv"])


def test_w_edps_pure_phys_vs_original_sin(monkeypatch: pytest.MonkeyPatch) -> None:
    """w_edps and inc_ele_attack_dmg are 0.0 on pure-Phys without Original Sin and max(w_ele, w_chaos) with it."""
    st = _load_chase_state()
    # Remove Original Sin if present for the pure-phys check.
    st.items = {
        k: (
            im.LiteralItem(
                slot=k,
                name="Test Rare Ring",
                base_name="Sapphire Ring",
                rarity="Rare",
                ilvl=80,
                quality=0,
            )
            if v.name == "Original Sin"
            else v
        )
        for k, v in st.items.items()
    }
    base_res = sim.evaluate_build_state(st)
    real_eval = sim.evaluate_build_state

    def _fake_eval_pure_phys(
        state: sim.BuildState,
        extra_tree_stats: dict[str, float] | None = None,
        relax_attrs: bool = False,
        **kwargs: Any,
    ) -> sim.SimResult:
        r = real_eval(state, extra_tree_stats=extra_tree_stats, relax_attrs=relax_attrs, **kwargs)
        if extra_tree_stats:
            r = copy.copy(r)
            if "inc_phys" in extra_tree_stats:
                r.objective = float(base_res.objective) + 0.05 * float(extra_tree_stats["inc_phys"])
            elif "inc_attack" in extra_tree_stats:
                r.objective = float(base_res.objective) + 0.04 * float(extra_tree_stats["inc_attack"])
            elif "inc_ele" in extra_tree_stats:
                r.objective = float(base_res.objective)
            elif "inc_chaos" in extra_tree_stats:
                r.objective = float(base_res.objective) + 0.03 * float(extra_tree_stats["inc_chaos"])
        return r

    monkeypatch.setattr(sim, "evaluate_build_state", _fake_eval_pure_phys)
    sw_phys, _sh = opt._compute_gear_stat_weights_and_shadows(st, base_res, st.stage)
    assert sw_phys["pdps"] > 0.0
    assert sw_phys["edps"] == 0.0
    assert sw_phys["inc_ele_attack_dmg"] == 0.0

    # Now equip Original Sin and verify w_edps == max(w_ele, w_chaos).
    st_osin = copy.deepcopy(st)
    st_osin.items["Ring2"] = im.LiteralItem(
        slot="Ring2",
        name="Original Sin",
        base_name="Amethyst Ring",
        rarity="Unique",
        ilvl=80,
        quality=0,
    )
    res_osin = real_eval(st_osin)
    sw_osin, _sh_osin = opt._compute_gear_stat_weights_and_shadows(st_osin, res_osin, st_osin.stage)
    expected_edps = max(float(sw_osin.get("inc_ele", 0.0)), float(sw_osin.get("inc_chaos", 0.0)))
    assert sw_osin["edps"] == pytest.approx(expected_edps)
    assert sw_osin["edps"] > 0.0
    assert sw_osin["inc_ele_attack_dmg"] == pytest.approx(expected_edps)


def test_optimize_passive_tree_monotonic_guard_and_connected_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_optimize_passive_tree never regresses a legal state, and _fallback_nodes connects required CI node to root."""
    st = _load_chase_state()
    inc_res = sim.evaluate_build_state(st)
    assert inc_res.legal
    cfg = opt.OptimizerConfig.fast()

    # 1. Force solver to return a degraded/empty tree -> monotonic guard keeps legal incoming state.
    def _bad_solver(graph: Any, root: str, budget: int, *_args: Any, **_kwargs: Any) -> Any:
        class _FakeSol:
            def __init__(self) -> None:
                self.nodes = [root]
                self.node_weights = {root: 1.0}
                self.meta: dict[str, Any] = {}

        return _FakeSol()

    monkeypatch.setattr(ets, "solve_global_passive_tree", _bad_solver)
    out_st, out_res, _g, _ns = opt._optimize_passive_tree(st, cfg, do_local_polish=False)
    assert out_res.legal
    assert out_res.objective >= inc_res.objective - 1e-7
    assert tuple(out_st.shared_nodes) == tuple(st.shared_nodes)

    # 2. Force solver exception -> _fallback_nodes with required=(KS_CHAOS_INOCULATION,) returns connected tree with 56349.
    def _boom_solver(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("forced fallback")

    monkeypatch.setattr(ets, "solve_global_passive_tree", _boom_solver)
    fb_st, _fb_res, fb_graph, _fb_ns = opt._optimize_passive_tree(
        st,
        cfg,
        extra_required_nodes=(sim.KS_CHAOS_INOCULATION,),
        do_local_polish=False,
    )
    assert sim.KS_CHAOS_INOCULATION == "56349"
    assert sim.KS_CHAOS_INOCULATION in set(fb_st.shared_nodes)
    assert prog.verify_connected(set(fb_st.shared_nodes), fb_st.spec.tree_root, fb_graph.adj)


def test_build_carry_forward_state_recovers_spirit_overreservation() -> None:
    """_build_carry_forward_state repairs Spirit over-reservation instead of returning None."""
    ubr = opt.UnifiedBuildResults.load_json(_MAA_JSON)
    prev_res = ubr.stage("early")
    next_stage = ubr.stage("mid").state.stage

    # Add an extra persistent Spirit reservation skill so prev_res overflows Spirit capacity on carry-forward.
    over_st = copy.deepcopy(prev_res.state)
    extra_name = next(
        nm
        for nm in (
            "Ghost Dance",
            "Wind Dancer",
            "Herald of Ash",
            "Herald of Ice",
            "Herald of Thunder",
            "Scavenged Plating",
            "Attrition",
        )
        if all(eq.name != nm for eq in over_st.skills)
    )
    over_st.skills = (
        *over_st.skills,
        sim.EquippedSkill(extra_name, (), 14, 0, frozenset({1, 2}), "spirit", True),
    )
    over_eval = sim.evaluate_build_state(over_st)
    assert not (over_eval.spirit_ledger.is_legal and over_eval.spirit_ws2.is_legal)

    prev_over = opt.UnifiedStageResult(prev_res.stage_num, prev_res.stage_name, over_st, over_eval)
    cf = opt._build_carry_forward_state(prev_over, next_stage, opt.OptimizerConfig.fast())
    assert cf is not None
    cf_st, cf_res = cf
    assert cf_res.spirit_ledger.is_legal
    assert cf_res.spirit_ws2.is_legal
    assert cf_res.legal
    assert cf_st.stage.stage_num == next_stage.stage_num
