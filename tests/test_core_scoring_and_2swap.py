"""Regression tests for unified 3-axis scoring, fun_comfort fixes, 2-swap support search, and banned keystones."""

from __future__ import annotations

import math

import pytest

from sebbuild_poe2.core import exact_tree_solver as ets
from sebbuild_poe2.core import fun_comfort as fc
from sebbuild_poe2.core import scoring as core_scoring
from sebbuild_poe2.core import support_search as ss
from sebbuild_poe2.core import tree_graph as tg_mod
from sebbuild_poe2.core import validators as val


def test_unified_3axis_scoring_weights_and_capped_defense_tiebreak() -> None:
    assert core_scoring.UNIFIED_BOSS_WEIGHT == pytest.approx(0.35)
    assert core_scoring.UNIFIED_CLEAR_WEIGHT == pytest.approx(0.30)
    assert core_scoring.UNIFIED_EXPEDITION_CLEAR_WEIGHT == pytest.approx(0.35)

    # Even 100x excess headroom above floors cannot exceed MAX_DEFENSE_TIEBREAK_LOG (0.010 = 1% DPS equiv).
    huge_tb = core_scoring.capped_defense_tiebreak((100.0, 100.0, 100.0))
    assert 0.0 < huge_tb <= core_scoring.MAX_DEFENSE_TIEBREAK_LOG + 1e-12
    assert core_scoring.capped_defense_tiebreak((1.0, 0.8, 1.0)) == 0.0

    # A +2% uniform DPS gain MUST beat infinite excess defense above hard floors!
    tankier = core_scoring.compute_unified_endgame_objective(
        1_000_000, 1_000_000, 1_000_000, def_headroom_ratios=(50.0, 50.0)
    )
    stronger = core_scoring.compute_unified_endgame_objective(
        1_020_000, 1_020_000, 1_020_000, def_headroom_ratios=(1.0, 1.0)
    )
    assert stronger > tankier


def test_fun_comfort_no_triple_dip_and_capped_defense() -> None:
    ref = fc.DamageOptimumRef(
        "chase",
        1_000_000.0,
        1_000_000.0,
        "boss",
        "clear",
        threshold_frac=0.75,
        expedition_clear_dps=1_000_000.0,
    )
    # Single source 'valako_charge_bolts' is banned from other_fun and cannot triple-dip B+C+E.
    base_m = fc.FunComfortMetrics(
        boss_dps=1_000_000.0,
        clear_dps=1_000_000.0,
        expedition_clear_dps=1_000_000.0,
        clear_active_buttons=1,
        boss_active_buttons=3,
        clear_coverage_score=1.2,
        herald_active_and_verified=True,
        flashy_trigger_count=2,
        has_teleport_attack=True,
        net_move_speed_pct=35.0,
        ehp_headroom_ratio=1.2,
        phys_mh_headroom_ratio=1.1,
        sustain_margin_norm=1.0,
        verified_flashy_visual_sources=("eviscerate", "herald_blood", "legacy_of_trampletoe"),
        verified_auto_trigger_sources=("herald_blood", "legacy_of_trampletoe"),
        verified_other_fun_sources=("eviscerate_flicker", "legacy_of_trampletoe"),
    )
    with_valako = fc.FunComfortMetrics(
        boss_dps=920_000.0,
        clear_dps=1_000_000.0,
        expedition_clear_dps=1_000_000.0,
        clear_active_buttons=1,
        boss_active_buttons=3,
        clear_coverage_score=1.2,
        herald_active_and_verified=True,
        flashy_trigger_count=3,
        has_teleport_attack=True,
        net_move_speed_pct=35.0,
        ehp_headroom_ratio=1.2,
        phys_mh_headroom_ratio=1.1,
        sustain_margin_norm=1.0,
        verified_flashy_visual_sources=("eviscerate", "herald_blood", "legacy_of_trampletoe", "valako_charge_bolts"),
        verified_auto_trigger_sources=("herald_blood", "legacy_of_trampletoe", "valako_charge_bolts"),
        verified_other_fun_sources=("eviscerate_flicker", "legacy_of_trampletoe", "valako_charge_bolts"),
    )
    assert "valako_charge_bolts" not in fc.resolve_other_fun_sources(with_valako)
    bd_base = fc.compute_fun_comfort_score(base_m, ref)
    bd_val = fc.compute_fun_comfort_score(with_valako, ref)
    # Adding Valako's Charge only gets a single non-duplicated auto-trigger slot (+5.0), NEVER triple-counted +8.5!
    assert (bd_val["flashy_triggers"] + bd_val["other_fun"]) - (
        bd_base["flashy_triggers"] + bd_base["other_fun"]
    ) <= 5.5

    # Excess defense above floor is strictly capped <= 1.0 pt even at 10x EHP headroom!
    tank_m = fc.FunComfortMetrics(
        boss_dps=900_000.0,
        clear_dps=900_000.0,
        expedition_clear_dps=900_000.0,
        clear_active_buttons=1,
        boss_active_buttons=3,
        clear_coverage_score=1.2,
        herald_active_and_verified=True,
        flashy_trigger_count=2,
        has_teleport_attack=True,
        net_move_speed_pct=35.0,
        ehp_headroom_ratio=10.0,
        phys_mh_headroom_ratio=10.0,
        sustain_margin_norm=1.0,
        verified_flashy_visual_sources=("eviscerate", "herald_blood"),
        verified_auto_trigger_sources=("herald_blood",),
        verified_other_fun_sources=("eviscerate_flicker",),
    )
    bd_tank = fc.compute_fun_comfort_score(tank_m, ref)
    assert bd_tank["comfort_defense"] <= 1.0
    assert bd_base["dps_tiebreak"] == pytest.approx(25.0 * math.log(1.0 / 0.75))


def test_2swap_support_search_finds_synergistic_pair_missed_by_1swap() -> None:
    """Synthetic nonlinear synergy where swapping only A or only B loses score, but swapping (A, B) together wins."""
    pool = ("A", "B", "C", "D", "E", "F")
    init = ("C", "D", "E")

    def eval_fn(sups: tuple[str, ...]) -> tuple[float, dict]:
        s = set(sups)
        base = 10.0
        # Taking A or B alone gives a penalty (-1.0), so 1-swap greedy NEVER picks A or B!
        # Taking BOTH A and B together triggers a +5.0 synergy!
        if "A" in s and "B" in s:
            return base + 5.0, {"synergy": True}
        if "A" in s or "B" in s:
            return base - 1.0, {"synergy": False}
        return base, {"synergy": False}

    res_1 = ss.optimize_skill_supports_2swap("SyntheticSkill", init, pool, eval_fn, max_sockets=3, enable_2swap=False)
    assert set(res_1.supports) == {"C", "D", "E"}
    assert res_1.score == pytest.approx(10.0)

    res_2 = ss.optimize_skill_supports_2swap("SyntheticSkill", init, pool, eval_fn, max_sockets=3, enable_2swap=True)
    assert {"A", "B"}.issubset(res_2.supports)
    assert res_2.score == pytest.approx(15.0)
    assert res_2.swaps_2 >= 1
    assert res_2.converged

    # Real PoE2 1.0+ case-insensitive `supported_by` pool filtering
    legal_sa = ss.legal_support_pool_for_skill("Shadow Assault", ["Close Combat II", "Rapid Attacks II"])
    assert legal_sa == ["Close Combat II", "Rapid Attacks II"]


def test_unwavering_stance_14540_banned_in_validators_and_solver() -> None:
    assert "14540" in core_scoring.BANNED_PLAYFEEL_KEYSTONES
    tg = tg_mod.TreeGraph("Duelist", ascendancy_id="Duelist1", asc_nodes=(), roots=["50986"])
    # Shortest connected path from 50986 to 14540 must be flagged as banned by validate_stage_progression.
    _, parent = tg.all_shortest_paths_from({"50986"}, max_hops=40)
    path = tg.extract_new_nodes(parent, {"50986"}, "14540")
    snap = val.StageTreeSnapshot(
        stage="Late",
        allocated_nodes=sorted(set(path), key=int),
        max_passives_override=119,
    )
    errs = val.validate_stage_progression([snap], tree_graph=tg)
    assert any("14540" in e or "Unwavering Stance" in e for e in errs)

    # Exact tree solver must never allocate 14540 even if given huge positive weight.
    res = ets.solve_global_passive_tree(
        tg,
        "50986",
        len(path),
        {"14540": {"inc_phys": 9999.0}},
        lambda nodes: (1.0 if "14540" not in nodes else 9999.0, {}),
        lambda _nodes: (
            lambda _d: {"boss": 100.0, "clear": 100.0, "exp_clear": 100.0, "pool": 100.0, "ehp": 100.0, "mana": 1.0}
        ),
        max_iters=1,
        pareto_profile="fast",
        do_local_polish=True,
        polish_exhaustive_uncapped=False,
        polish_max_rounds=2,
        polish_branch_swaps=False,
    )
    assert "14540" not in res.nodes
