"""Focused regression tests for core fairness fixes and the fun & comfort selection contract."""

from __future__ import annotations

import itertools
import math

import pytest

from sebbuild_poe2 import cli
from sebbuild_poe2.core import fun_comfort as fc
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import mechanics as m
from sebbuild_poe2.core import progression as prog
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.core import tree_opt_helpers as toh
from sebbuild_poe2.core import validators as v


def test_plan_stage_travel_attributes_per_stage_bonus_asc_passives() -> None:
    """Mid (+1 asc passive, e.g. Duelist1) -> Late (0 asc passives, e.g. Duelist2) budgets are distinct."""
    mid_budget_base = m.stage_passive_budget("Mid", 0)
    late_budget_base = m.stage_passive_budget("Late", 0)

    mid_nodes = [str(i) for i in range(1, mid_budget_base + 2)]  # base + 1 (legal only with bonus=1)
    late_nodes_ok = [str(i) for i in range(1, late_budget_base + 1)]  # base + 0
    late_nodes_over = [str(i) for i in range(1, late_budget_base + 2)]  # base + 1 (illegal with bonus=0)

    # Scalar bonus=0 rejects Mid
    res_scalar = prog.plan_stage_travel_attributes(
        stage_nodes={"Mid": mid_nodes, "Late": late_nodes_ok},
        stage_reqs={"Mid": (0, 0, 0), "Late": (0, 0, 0)},
        travel_node_ids=[],
        bonus_asc_passives=0,
    )
    assert any("Mid:" in e and "exceeds budget" in e for e in res_scalar.errors)
    assert not any("Late:" in e and "exceeds budget" in e for e in res_scalar.errors)

    # Per-stage override: Mid gets +1, Late falls back to default 0 -> both pass
    res_ok = prog.plan_stage_travel_attributes(
        stage_nodes={"Mid": mid_nodes, "Late": late_nodes_ok},
        stage_reqs={"Mid": (0, 0, 0), "Late": (0, 0, 0)},
        travel_node_ids=[],
        bonus_asc_passives=0,
        bonus_asc_passives_by_stage={"Mid": 1},
    )
    assert not any("exceeds budget" in e for e in res_ok.errors)

    # Explicit Late=0 rejects base+1 even when scalar default is 1
    res_late_over = prog.plan_stage_travel_attributes(
        stage_nodes={"Mid": mid_nodes, "Late": late_nodes_over},
        stage_reqs={"Mid": (0, 0, 0), "Late": (0, 0, 0)},
        travel_node_ids=[],
        bonus_asc_passives=1,
        bonus_asc_passives_by_stage={"Late": 0},
    )
    assert not any("Mid:" in e and "exceeds budget" in e for e in res_late_over.errors)
    assert any("Late:" in e and "exceeds budget" in e for e in res_late_over.errors)


def test_measure_stage_respec_one_sided_ws_nodes_not_dropped() -> None:
    """When only one side supplies ws1/ws2, its WS-only nodes still participate in prev_all/nxt_all."""
    # Next-only WS1 node is reported as added (not silently dropped)
    rep_add = m.measure_stage_respec(
        prev_nodes=["1"],
        next_nodes=["1"],
        prev_ws1_nodes=None,
        next_ws1_nodes=["w1_new"],
    )
    assert rep_add.added_nodes == frozenset({"w1_new"})
    assert rep_add.removed_nodes == frozenset()
    assert rep_add.ws_transfer_nodes == frozenset()

    # Prev-only WS2 node is reported as removed and counted in respec_points
    rep_rem = m.measure_stage_respec(
        prev_nodes=["1"],
        next_nodes=["1"],
        prev_ws2_nodes=["w2_old"],
        next_ws2_nodes=None,
    )
    assert rep_rem.removed_nodes == frozenset({"w2_old"})
    assert rep_rem.added_nodes == frozenset()
    assert rep_rem.respec_points == 1

    # Prev-only WS1 travel node retained in next regular nodes still records travel flips
    rep_flip = m.measure_stage_respec(
        prev_nodes=["1"],
        next_nodes=["1", "w1_tr"],
        prev_travel={"w1_tr": "str"},
        next_travel={"w1_tr": "dex"},
        prev_ws1_nodes=["w1_tr"],
        next_ws1_nodes=None,
    )
    assert rep_flip.removed_nodes == frozenset()
    assert rep_flip.travel_flips == frozenset({"w1_tr"})

    # Node leaving regular tree and appearing WS-only on the other side MUST cost 1 respec point
    rep_cross = m.measure_stage_respec(
        prev_nodes=["1", "5"],
        next_nodes=["1"],
        next_ws1_nodes=["5"],
        next_ws2_nodes=[],
    )
    assert rep_cross.ws_transfer_nodes == frozenset({"5"})
    assert rep_cross.respec_points == 1

    # Reverse direction: WS-only -> regular-only also charges 1 respec point
    rep_cross_rev = m.measure_stage_respec(
        prev_nodes=["1"],
        next_nodes=["1", "5"],
        prev_ws1_nodes=["5"],
        prev_ws2_nodes=[],
    )
    assert rep_cross_rev.ws_transfer_nodes == frozenset({"5"})
    assert rep_cross_rev.respec_points == 1

    # Shared node already present on both sides does NOT fabricate a WS transfer when one side is None
    rep_no_fab = m.measure_stage_respec(
        prev_nodes=["1", "2"],
        next_nodes=["1", "2"],
        prev_ws1_nodes=None,
        next_ws1_nodes=["1"],
    )
    assert rep_no_fab.ws_transfer_nodes == frozenset()
    assert rep_no_fab.ws_swap_nodes == frozenset()
    assert rep_no_fab.respec_points == 0


def test_scale_attrs_ieee754_boundary_matches_planner() -> None:
    """100 * 1.15 = 114.99999999999999 must floor to 115, matching progression._eval_stage_pool."""
    assert 100 * (1.0 + 15.0 / 100.0) < 115.0
    scaled = v._scale_attrs(v.AttributeTriple(100, 100, 100), inc_str_pct=15.0, inc_dex_pct=14.0, inc_int_pct=29.0)
    assert scaled == v.AttributeTriple(115, 114, 129)

    # True fractional value strictly below integer still floors down
    below = v._scale_attrs(v.AttributeTriple(99, 101, 3), inc_str_pct=15.0, inc_dex_pct=10.0, inc_int_pct=33.0)
    assert below == v.AttributeTriple(113, 111, 3)


def test_early_standard_rare_jewel_max_two_mods() -> None:
    """Early tier enforces <= 2 desired mods on StandardRareJewel (Mid/Late/Chase keep <= 3)."""
    assert rp.EARLY_JEWEL_MAX_MODS == 2
    built_early = toh._build_realistic_standard_rare(
        "Sapphire", "1", ["inc_es"], ["inc_crit_dmg", "mana_regen_pct"], "early"
    )
    assert built_early is not None and len(built_early.mods) == 2
    two_mod = je.recompute_standard_rare_jewel(
        je.StandardRareJewel(
            base_type="Sapphire",
            socket_nid="1",
            mods=(
                je.RareJewelMod("inc_es", 13.0, "prefix"),
                je.RareJewelMod("inc_crit_dmg", 13.0, "suffix"),
            ),
        )
    )
    three_mod = je.recompute_standard_rare_jewel(
        je.StandardRareJewel(
            base_type="Sapphire",
            socket_nid="1",
            mods=(
                je.RareJewelMod("inc_es", 13.0, "prefix"),
                je.RareJewelMod("inc_ele", 8.0, "prefix"),
                je.RareJewelMod("inc_crit_dmg", 13.0, "suffix"),
            ),
        )
    )
    assert rp.validate_jewel_roll_realism(two_mod, "early") == []
    errs_early = rp.validate_jewel_roll_realism(three_mod, "early")
    assert any("3 desired mods exceeds early max 2" in e for e in errs_early)
    assert rp.validate_jewel_roll_realism(three_mod, "mid") == []


def test_cli_optimize_maa_write_notes_always_writes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """sebbuild optimize maa --write invokes maa_opt.main() and prints a clear note instead of silently ignoring --write."""
    from sebbuild_poe2.maa_sword import optimizer as maa_opt

    calls: list[str] = []
    monkeypatch.setattr(maa_opt, "main", lambda: calls.append("maa"))
    assert cli.main(["optimize", "maa", "--write"]) == 0
    assert calls == ["maa"]
    err = capsys.readouterr().err
    assert "always writes" in err and "maa_sword_results.json" in err


def _base_metrics(boss_dps: float = 100.0, clear_dps: float = 100.0, **kwargs: object) -> fc.FunComfortMetrics:
    defaults: dict[str, object] = {
        "boss_dps": boss_dps,
        "clear_dps": clear_dps,
        "clear_active_buttons": 1,
        "boss_active_buttons": 2,
        "clear_coverage_score": 1.0,
        "herald_active_and_verified": False,
        "flashy_trigger_count": 0,
    }
    defaults.update(kwargs)
    return fc.FunComfortMetrics(**defaults)  # type: ignore[arg-type]


def test_damage_optimum_ref_validation() -> None:
    with pytest.raises(ValueError, match="threshold_frac"):
        fc.DamageOptimumRef("late", 100.0, 100.0, "boss", "clear", threshold_frac=0.0)
    with pytest.raises(ValueError, match="threshold_frac"):
        fc.DamageOptimumRef("late", 100.0, 100.0, "boss", "clear", threshold_frac=0.5)
    with pytest.raises(ValueError, match="threshold_frac"):
        fc.DamageOptimumRef("late", 100.0, 100.0, "boss", "clear", threshold_frac=1.01)
    with pytest.raises(ValueError, match="threshold_frac"):
        fc.DamageOptimumRef("late", 100.0, 100.0, "boss", "clear", threshold_frac=math.nan)
    with pytest.raises(ValueError, match="boss_dps"):
        fc.DamageOptimumRef("late", 0.0, 100.0, "boss", "clear")
    with pytest.raises(ValueError, match="boss_dps"):
        fc.DamageOptimumRef("late", math.inf, 100.0, "boss", "clear")
    with pytest.raises(ValueError, match="clear_dps"):
        fc.DamageOptimumRef("late", 100.0, -5.0, "boss", "clear")

    ref_one = fc.DamageOptimumRef("chase", 200.0, 150.0, "boss", "clear", threshold_frac=1.0)
    assert ref_one.threshold_frac == 1.0


def test_fun_comfort_floor_and_ratios() -> None:
    ref = fc.DamageOptimumRef("late", 1000.0, 800.0, "worldcutter", "cyclone")
    assert fc.passes_damage_floor(750.0, 600.0, ref) is True
    assert fc.passes_damage_floor(749.99, 800.0, ref) is False  # boss fails
    assert fc.passes_damage_floor(1000.0, 599.99, ref) is False  # clear fails
    assert fc.passes_damage_floor(math.nan, 800.0, ref) is False
    assert fc.passes_damage_floor(1000.0, math.inf, ref) is False
    assert fc.damage_ratios(750.0, 400.0, ref) == pytest.approx((0.75, 0.5))


def _qualifying_metrics(boss_dps: float = 800.0, clear_dps: float = 800.0, **kwargs: object) -> fc.FunComfortMetrics:
    """Return a clean baseline candidate passing >= 5/7 fun criteria (A, B, C, D, F, G)."""
    defaults: dict[str, object] = {
        "boss_dps": boss_dps,
        "clear_dps": clear_dps,
        "clear_active_buttons": 1,
        "boss_active_buttons": 3,
        "clear_coverage_score": 1.0,
        "herald_active_and_verified": True,
        "flashy_trigger_count": 2,
        "verified_flashy_visual_sources": ("herald_ice", "coc_comet"),
        "verified_auto_trigger_sources": ("herald_ice", "coc_comet"),
        "has_blink": True,
        "blink_cd_s": 2.8,
        "has_teleport_attack": True,
        "net_move_speed_pct": 30.0,
        "ehp_headroom_ratio": 1.15,
        "phys_mh_headroom_ratio": 1.08,
        "sustain_margin_norm": 0.70,
        "auto_utility_comfort": True,
    }
    defaults.update(kwargs)
    return fc.FunComfortMetrics(**defaults)  # type: ignore[arg-type]


def test_fun_comfort_score_components_and_bounds() -> None:
    ref = fc.DamageOptimumRef("late", 1000.0, 1000.0, "boss", "clear", threshold_frac=0.75)

    # At exact floor, zero bonuses, 1 clear button, 2 boss buttons, coverage 1.0, no reach -> 0/7 criteria
    bd = fc.compute_fun_comfort_score(_base_metrics(750.0, 750.0), ref)
    assert bd["passes_floor"] == 1.0
    assert bd["passes_fun_gate"] == 0.0
    assert bd["criteria_met_count"] == 0.0
    assert bd["dps_tiebreak"] == pytest.approx(0.0)
    assert bd["mobility_blink"] == pytest.approx(0.0)
    assert bd["clear_feel"] == pytest.approx(14.0 + 12.0)
    assert bd["flashy_triggers"] == pytest.approx(0.0)
    assert bd["other_fun"] == pytest.approx(0.0)
    assert bd["comfort_buttons"] == pytest.approx(10.0)
    assert bd["comfort_defense"] == pytest.approx(0.0)
    assert bd["comfort_sustain"] == pytest.approx(0.0)
    assert bd["criteria_bonus"] == pytest.approx(0.0)
    assert bd["total"] == pytest.approx(36.0)

    # Zero-coverage 1-button build cannot farm clear_btn_pts
    zero_cov = fc.compute_fun_comfort_score(_base_metrics(800.0, 800.0, clear_coverage_score=0.0), ref)
    assert zero_cov["clear_feel"] == pytest.approx(0.0)
    tiny_cov = fc.compute_fun_comfort_score(_base_metrics(800.0, 800.0, clear_coverage_score=0.10), ref)
    assert tiny_cov["clear_feel"] == pytest.approx(14.0 * (0.10 / 0.25) + 12.0 * 0.10)

    # Clamping & diminishing returns with verified visuals, auto triggers, and allowlisted other-fun
    stacked = fc.compute_fun_comfort_score(
        _base_metrics(
            1000.0,
            1000.0,
            clear_active_buttons=5,
            boss_active_buttons=10,
            clear_coverage_score=9.0,  # clamped to 1.5 -> 18.0 (+4 reach with verified herald)
            herald_active_and_verified=True,  # +8
            flashy_trigger_count=99,  # ignored; relies on sanitized source tuples
            verified_flashy_visual_sources=(
                "herald_ice",
                "coc_comet",
                "elemental_expression",
                "grasp_of_darkness",
                "volatile_shades",
                "trampletoe",
                "blood_waves",
            ),  # capped at 5 -> 17.0
            verified_auto_trigger_sources=(
                "herald_ice",
                "coc_comet",
                "elemental_expression",
                "grasp_of_darkness",
                "volatile_shades",
                "trampletoe",
            ),  # capped at 5 -> 20.0
            verified_other_fun_sources=(
                "headhunter",
                "trampletoe",
                "coc_comet",
                "volatile_shades",
                "temporalis_fast_cd",
            ),  # capped at 4 -> 19.0
            extra_shade_bonus=5.0,  # clamped to 1.0 -> +4
            has_blink=True,
            blink_cd_s=0.1,  # clamped to 1.0s -> capped at 12.0
            has_teleport_attack=True,  # +6
            net_move_speed_pct=-30.0,  # -20
            ehp_headroom_ratio=2.0,  # 18 * ln(2)
            phys_mh_headroom_ratio=2.0,  # 10 * ln(2)
            sustain_margin_norm=4.0,  # clamped to 1.5 -> 18.0
            auto_utility_comfort=True,  # +5
        ),
        ref,
    )
    assert stacked["mobility_blink"] == pytest.approx(12.0 + 6.0 - 20.0)
    assert stacked["clear_feel"] == pytest.approx(0.0 + 18.0 + 4.0)
    # Canonical family deduplication: Other Fun claims {coc_comet, headhunter, temporalis_fast_cd, trampletoe, volatile_shades}
    # (first 4 score 19.0); remaining non-claimed Auto-Triggers = {elemental_expression, grasp_of_darkness, herald_ice} (3 -> 15.0);
    # remaining non-claimed Visuals = {blood_waves} (1 -> 5.0); plus verified herald (+8.0) and extra_shade_bonus (+4.0).
    assert stacked["flashy_triggers"] == pytest.approx(8.0 + 5.0 + 15.0 + 4.0)
    assert stacked["other_fun"] == pytest.approx(19.0)
    assert stacked["comfort_buttons"] == pytest.approx(0.0 + 5.0)
    assert stacked["comfort_defense"] == pytest.approx(1.0 - math.exp(-2.0))
    assert stacked["comfort_defense"] <= 1.0
    assert stacked["comfort_sustain"] == pytest.approx(18.0)
    assert stacked["criteria_met_count"] == 5.0  # B, C, D, E, G (A & F fail due to 5 clear buttons)
    assert stacked["passes_fun_gate"] == 1.0
    assert stacked["criteria_bonus"] == pytest.approx(30.0)
    assert stacked["dps_tiebreak"] == pytest.approx(25.0 * math.log(1.0 / 0.75))
    assert stacked["total"] == pytest.approx(
        sum(
            stacked[k]
            for k in (
                "mobility_blink",
                "clear_feel",
                "flashy_triggers",
                "other_fun",
                "comfort_buttons",
                "comfort_defense",
                "comfort_sustain",
                "criteria_bonus",
                "dps_tiebreak",
            )
        )
    )
    assert all(math.isfinite(val) for val in stacked.values())

    # Below floor zeroes dps_tiebreak
    low = fc.compute_fun_comfort_score(_base_metrics(500.0, 1000.0), ref)
    assert low["passes_floor"] == 0.0
    assert low["dps_tiebreak"] == 0.0

    # Non-finite auxiliary fields stay finite in score components and total
    weird = fc.compute_fun_comfort_score(
        _base_metrics(
            math.nan,
            1000.0,
            net_move_speed_pct=math.nan,
            ehp_headroom_ratio=math.inf,
            sustain_margin_norm=math.nan,
            blink_cd_s=math.nan,
            travel_skill_cd_s=math.inf,
        ),
        ref,
    )
    assert weird["passes_floor"] == 0.0
    assert all(math.isfinite(val) for val in weird.values())


def test_invisible_stat_only_buffs_receive_zero_fun_credit() -> None:
    """Invisible/stat-only buffs MUST NEVER earn Criterion B, C, E, or flashy/other-fun score."""
    ref = fc.DamageOptimumRef("chase", 1000.0, 1000.0, "boss", "clear")
    blocked_variants = (
        "Unbound Avatar",
        "unbound_avatar",
        "Mageblood",
        "Archon of Chayula",
        "Hollow Focus",
        "Into the Breach",
        "Berserk",
        "War Banner",
        "Dread Banner",
        "Defiance Banner",
        "Bannerlord",
        "Charge Regulation",
        "Attrition",
        "Elemental Conflux",
        "Wind Dancer",
        "Ghost Dance",
        "Giant's Blood",
        "Cloak of Darkness",
        "Berek's Grip",
        "Hinekora's Sight",
        "Blood Price",
        "Cloak of Flame",
        "Eternal Rage",
    )
    assert fc.sanitize_fun_sources(blocked_variants) == ()
    assert fc.sanitize_fun_sources(blocked_variants, allowlist=fc.ALLOWED_OTHER_FUN_SOURCES) == ()

    stat_stick = _base_metrics(
        1000.0,
        1000.0,
        herald_active_and_verified=False,
        flashy_trigger_count=len(blocked_variants),
        flashy_trigger_sources=blocked_variants,
        verified_flashy_visual_sources=blocked_variants,
        verified_auto_trigger_sources=blocked_variants,
        verified_other_fun_sources=blocked_variants,
    )
    crit = fc.evaluate_fun_criteria(stat_stick)
    assert crit["B"] is False
    assert crit["C"] is False
    assert crit["E"] is False
    bd = fc.compute_fun_comfort_score(stat_stick, ref)
    assert bd["flashy_triggers"] == 0.0
    assert bd["other_fun"] == 0.0

    # Explicitly passing only blocked visual sources does NOT fall back to flashy_trigger_sources
    no_fallback = _base_metrics(
        1000.0,
        1000.0,
        herald_active_and_verified=True,
        flashy_trigger_sources=("elemental_expression", "grasp_of_darkness"),
        verified_flashy_visual_sources=("Unbound Avatar", "Mageblood"),
    )
    assert fc.resolve_visual_sources(no_fallback) == ()
    assert fc.evaluate_fun_criteria(no_fallback)["B"] is False


def test_every_fun_criterion_a_through_g_boundaries_and_anti_loopholes() -> None:
    # A: 1-2 button whole-screen clear
    assert (
        fc.evaluate_fun_criteria(
            _base_metrics(clear_active_buttons=1, clear_coverage_score=0.84, has_screen_clear_chain=True)
        )["A"]
        is False
    )
    assert (
        fc.evaluate_fun_criteria(
            _base_metrics(clear_active_buttons=1, clear_coverage_score=1.0, clear_effective_radius_m=3.9)
        )["A"]
        is False
    )
    assert (
        fc.evaluate_fun_criteria(
            _base_metrics(clear_active_buttons=3, clear_coverage_score=1.0, has_screen_clear_chain=True)
        )["A"]
        is False
    )
    assert (
        fc.evaluate_fun_criteria(
            _base_metrics(clear_active_buttons=2, clear_coverage_score=0.85, clear_effective_radius_m=4.0)
        )["A"]
        is True
    )
    assert (
        fc.evaluate_fun_criteria(
            _base_metrics(clear_active_buttons=1, clear_coverage_score=0.85, has_screen_clear_chain=True)
        )["A"]
        is True
    )
    assert (
        fc.evaluate_fun_criteria(
            _base_metrics(clear_active_buttons=1, clear_coverage_score=0.85, herald_active_and_verified=True)
        )["A"]
        is True
    )

    # B: >= 2 observable visual effects
    assert (
        fc.evaluate_fun_criteria(_base_metrics(verified_flashy_visual_sources=("coc_comet", "Unbound Avatar")))["B"]
        is False
    )
    assert (
        fc.evaluate_fun_criteria(_base_metrics(verified_flashy_visual_sources=("coc_comet", "shade_swarm_5plus")))["B"]
        is True
    )

    # C: >= 1 automatic (non-manual, non-stat-buff) trigger
    manual_only = (
        "Echoing Strikes",
        "Infernal Step",
        "Rending Dash",
        "Blink",
        "Sandblast",
        "Worldcutter",
        "Shadow Assault",
        "Blade of Night",
        "Batwing Brume",
        "Berserk",
    )
    assert fc.evaluate_fun_criteria(_base_metrics(verified_auto_trigger_sources=manual_only))["C"] is False
    assert fc.evaluate_fun_criteria(_base_metrics(flashy_trigger_sources=manual_only))["C"] is False
    assert fc.evaluate_fun_criteria(_base_metrics(verified_auto_trigger_sources=("coc_comet",)))["C"] is True
    assert fc.evaluate_fun_criteria(_base_metrics(herald_active_and_verified=True))["C"] is True

    # D: teleport attack OR (>= 25% attack MS AND >= 5.0m attack travel)
    assert (
        fc.evaluate_fun_criteria(
            _base_metrics(has_teleport_attack=False, attack_movement_speed_pct=24.9, attack_travel_distance_m=8.0)
        )["D"]
        is False
    )
    assert (
        fc.evaluate_fun_criteria(
            _base_metrics(has_teleport_attack=False, attack_movement_speed_pct=40.0, attack_travel_distance_m=4.9)
        )["D"]
        is False
    )
    assert (
        fc.evaluate_fun_criteria(
            _base_metrics(has_teleport_attack=False, attack_movement_speed_pct=25.0, attack_travel_distance_m=5.0)
        )["D"]
        is True
    )
    assert fc.evaluate_fun_criteria(_base_metrics(has_teleport_attack=True))["D"] is True

    # E: strictly allowlisted tactile fun mechanics (zero stat-sticks or unverified labels)
    assert (
        fc.evaluate_fun_criteria(_base_metrics(verified_other_fun_sources=("mageblood", "random_stat_stick")))["E"]
        is False
    )
    for allowed in (
        "headhunter",
        "trampletoe",
        "choir_of_the_storm",
        "volatile_shades",
        "coc_comet",
        "temporalis_fast_cd",
    ):
        assert fc.evaluate_fun_criteria(_base_metrics(verified_other_fun_sources=(allowed,)))["E"] is True

    # F: gameplay comfort
    comfy_f = {
        "ehp_headroom_ratio": 1.05,
        "phys_mh_headroom_ratio": 1.00,
        "sustain_margin_norm": 0.40,
        "clear_active_buttons": 2,
        "boss_active_buttons": 4,
        "sustained_map_ms_pct": 15.0,
    }
    assert fc.evaluate_fun_criteria(_base_metrics(**comfy_f))["F"] is True
    assert fc.evaluate_fun_criteria(_base_metrics(**{**comfy_f, "ehp_headroom_ratio": 1.049}))["F"] is False
    assert fc.evaluate_fun_criteria(_base_metrics(**{**comfy_f, "phys_mh_headroom_ratio": 0.99}))["F"] is False
    assert fc.evaluate_fun_criteria(_base_metrics(**{**comfy_f, "sustain_margin_norm": 0.39}))["F"] is False
    assert fc.evaluate_fun_criteria(_base_metrics(**{**comfy_f, "clear_active_buttons": 3}))["F"] is False
    assert (
        fc.evaluate_fun_criteria(_base_metrics(**{**comfy_f, "boss_active_buttons": 5, "auto_utility_comfort": False}))[
            "F"
        ]
        is False
    )
    assert (
        fc.evaluate_fun_criteria(_base_metrics(**{**comfy_f, "boss_active_buttons": 5, "auto_utility_comfort": True}))[
            "F"
        ]
        is True
    )
    assert (
        fc.evaluate_fun_criteria(_base_metrics(**{**comfy_f, "boss_active_buttons": 6, "auto_utility_comfort": True}))[
            "F"
        ]
        is False
    )
    assert fc.evaluate_fun_criteria(_base_metrics(**{**comfy_f, "sustained_map_ms_pct": 14.9}))["F"] is False

    # G: very fast map traversal
    assert (
        fc.evaluate_fun_criteria(_base_metrics(has_blink=True, blink_cd_s=4.1, sustained_map_ms_pct=10.0))["G"] is False
    )
    assert (
        fc.evaluate_fun_criteria(_base_metrics(has_blink=True, blink_cd_s=3.00, sustained_map_ms_pct=0.0))["G"] is True
    )
    assert (
        fc.evaluate_fun_criteria(_base_metrics(has_blink=True, blink_cd_s=3.01, sustained_map_ms_pct=0.0))["G"] is False
    )
    assert (
        fc.evaluate_fun_criteria(_base_metrics(has_blink=True, blink_cd_s=3.60, sustained_map_ms_pct=25.0))["G"] is True
    )
    assert (
        fc.evaluate_fun_criteria(_base_metrics(has_blink=True, blink_cd_s=3.61, sustained_map_ms_pct=25.0))["G"]
        is False
    )
    assert fc.evaluate_fun_criteria(_base_metrics(has_teleport_attack=True, sustained_map_ms_pct=25.0))["G"] is True
    assert fc.evaluate_fun_criteria(_base_metrics(has_teleport_attack=True, sustained_map_ms_pct=24.9))["G"] is False
    assert (
        fc.evaluate_fun_criteria(
            _base_metrics(
                has_fast_travel_skill=True,
                travel_skill_cd_s=4.2,
                travel_skill_distance_m=8.0,
                sustained_map_ms_pct=20.0,
            )
        )["G"]
        is True
    )
    assert (
        fc.evaluate_fun_criteria(
            _base_metrics(
                has_fast_travel_skill=True,
                travel_skill_cd_s=4.3,
                travel_skill_distance_m=12.0,
                sustained_map_ms_pct=30.0,
            )
        )["G"]
        is False
    )
    assert (
        fc.evaluate_fun_criteria(
            _base_metrics(
                has_fast_travel_skill=True,
                travel_skill_cd_s=3.5,
                travel_skill_distance_m=7.9,
                sustained_map_ms_pct=30.0,
            )
        )["G"]
        is False
    )
    assert fc.evaluate_fun_criteria(_base_metrics(sustained_map_ms_pct=45.0))["G"] is True
    assert fc.evaluate_fun_criteria(_base_metrics(sustained_map_ms_pct=44.9))["G"] is False


def test_select_fun_comfort_winner_hard_5_of_7_gate_and_tiebreak() -> None:
    ref = fc.DamageOptimumRef("late", 1000.0, 1000.0, "boss", "clear", threshold_frac=0.75)

    # min_criteria cannot be bypassed below 5 or set above 7
    for bad in (0, 4, 8):
        with pytest.raises(ValueError, match="min_criteria"):
            fc.compute_fun_comfort_score(_qualifying_metrics(), ref, min_criteria=bad)
        with pytest.raises(ValueError, match="min_criteria"):
            fc.rank_fun_comfort_key(True, _qualifying_metrics(), ref, min_criteria=bad)
        with pytest.raises(ValueError, match="min_criteria"):
            fc.select_fun_comfort_winner([("x", True, _qualifying_metrics())], ref, min_criteria=bad)
    with pytest.raises(TypeError, match="min_criteria"):
        fc.select_fun_comfort_winner([("x", True, _qualifying_metrics())], ref, min_criteria=True)  # type: ignore[arg-type]

    # 4/7 candidate with huge DPS & score MUST be rejected even when alone
    four_of_seven = _qualifying_metrics(
        1000.0,
        1000.0,
        clear_coverage_score=0.5,  # fails A
        ehp_headroom_ratio=1.0,  # fails F
        verified_other_fun_sources=(),  # fails E -> B, C, D, G = 4/7
    )
    assert fc.compute_fun_comfort_score(four_of_seven, ref)["criteria_met_count"] == 4.0
    assert fc.compute_fun_comfort_score(four_of_seven, ref)["passes_fun_gate"] == 0.0
    assert fc.select_fun_comfort_winner([("four", True, four_of_seven)], ref) is None

    # 5/7 candidate at 80% DPS beats 4/7 at 100% DPS, illegal, and below-floor candidates
    five_of_seven = _qualifying_metrics(
        800.0,
        800.0,
        ehp_headroom_ratio=1.0,  # fails F -> A, B, C, D, G = 5/7
    )
    assert fc.compute_fun_comfort_score(five_of_seven, ref)["criteria_met_count"] == 5.0
    illegal = _qualifying_metrics(1200.0, 1200.0, verified_other_fun_sources=("headhunter",))
    too_weak = _qualifying_metrics(740.0, 1200.0, verified_other_fun_sources=("headhunter",))

    assert fc.select_fun_comfort_winner([("illegal", False, illegal), ("weak", True, too_weak)], ref) is None

    winner = fc.select_fun_comfort_winner(
        [
            ("illegal", False, illegal),
            ("weak", True, too_weak),
            ("four", True, four_of_seven),
            ("five", True, five_of_seven),
        ],
        ref,
    )
    assert winner is not None
    assert winner[0] == "five"
    assert winner[1]["passes_floor"] == 1.0
    assert winner[1]["passes_fun_gate"] == 1.0
    assert winner[1]["criteria_met_count"] == 5.0
    assert fc.rank_fun_comfort_key(True, five_of_seven, ref) > fc.rank_fun_comfort_key(True, four_of_seven, ref)

    # Raising min_criteria to 6 rejects 5/7 and accepts 6/7
    six_of_seven = _qualifying_metrics(800.0, 800.0)
    assert fc.select_fun_comfort_winner([("five", True, five_of_seven)], ref, min_criteria=6) is None
    w6 = fc.select_fun_comfort_winner([("five", True, five_of_seven), ("six", True, six_of_seven)], ref, min_criteria=6)
    assert w6 is not None and w6[0] == "six"

    # Exact tie keeps earliest candidate deterministically
    tie_a = _qualifying_metrics(800.0, 800.0)
    tie_b = _qualifying_metrics(800.0, 800.0)
    tied = fc.select_fun_comfort_winner([("first", True, tie_a), ("second", True, tie_b)], ref)
    assert tied is not None and tied[0] == "first"


def test_gem_meta_flashy_gems_and_trigger_meta_host_validation() -> None:
    """Verify Priority-1 PoE2 1.0 CoC/CoEA + Comet + Frozen Spite metadata and Meta-host validation."""
    from sebbuild_poe2.core import gem_meta as gm

    coc = gm.get_gem_meta("Cast on Critical")
    coea = gm.get_gem_meta("Cast on Elemental Ailment")
    comet = gm.get_gem_meta("Comet")
    fspite = gm.get_gem_meta("Frozen Spite")
    lbolt = gm.get_gem_meta("Lightning Bolt")
    batwing = gm.get_gem_meta("Batwing Brume")
    vshades = gm.get_gem_meta("Volatile Shades")
    rdash = gm.get_gem_meta("Rending Dash")

    assert coc.tier == 14 and coc.min_level == 14 and coc.reservation_spirit == 100 and "Meta" in coc.tags
    assert coea.tier == 14 and coea.min_level == 14 and coea.reservation_spirit == 100 and "Meta" in coea.tags
    assert comet.tier == 11 and comet.min_level == 11 and comet.reservation_spirit == 0 and "Spell" in comet.tags
    assert comet.req_at_level(11) == gm.GemLevelReq(11, 41, 0, 0, 74)
    assert comet.req_at_level(20) == gm.GemLevelReq(20, 90, 0, 0, 157)
    assert (
        fspite.is_support
        and fspite.tier == 2
        and fspite.support_req_dex == 5
        and fspite.categories == ("Frozen Spite",)
    )
    assert not lbolt.is_support and lbolt.tier is None
    assert not batwing.is_support and "Attack" in batwing.tags
    assert vshades.is_support and vshades.support_req_int == 5
    assert not rdash.is_support and rdash.tier == 5 and rdash.min_level == 5

    # Legal CoC + Comet + Meta & Spell supports at 100 Spirit and 170 Int
    coc_legal = [
        gm.SkillBarEntry(
            "Cast on Critical",
            ("Comet", "Concentrated Area", "Elemental Focus", "Cold Attunement"),
            level=20,
        )
    ]
    assert gm.validate_skill_bar_legality(coc_legal, char_lv=95, attrs=(50, 120, 170), total_spirit=100) == []

    # Legal CoEA + Comet + Cold Mastery + Clarity I (+10 Spirit -> needs 110 Spirit total)
    coea_legal = [
        gm.SkillBarEntry(
            "Cast on Elemental Ailment",
            ("Comet", "Cold Mastery", "Clarity I"),
            level=14,
            support_level_overrides={"Comet": 14},
        )
    ]
    assert gm.validate_skill_bar_legality(coea_legal, char_lv=80, attrs=(50, 80, 115), total_spirit=110) == []
    errs_sp = gm.validate_skill_bar_legality(coea_legal, char_lv=80, attrs=(50, 80, 115), total_spirit=100)
    assert any("Spirit" in e for e in errs_sp)

    # 100 Spirit host reservation enforced on CoC
    errs_coc_sp = gm.validate_skill_bar_legality(coc_legal, char_lv=95, attrs=(50, 120, 170), total_spirit=90)
    assert any("Spirit" in e for e in errs_coc_sp)

    # Incompatible support (Close Combat II is Melee-Attack-only, supporting neither CoC nor Comet) rejected
    errs_incompat = gm.validate_skill_bar_legality(
        [gm.SkillBarEntry("Cast on Critical", ("Comet", "Close Combat II"), level=14)],
        char_lv=95,
        attrs=(80, 80, 120),
        total_spirit=100,
    )
    assert any("Close Combat II" in e and "not compatible" in e for e in errs_incompat)

    # Socket budget counts socketed Spell + Supports (1 spell + 5 supports = 6 > 5 rejected)
    too_many = [
        gm.SkillBarEntry(
            "Cast on Critical",
            ("Comet", "Concentrated Area", "Elemental Focus", "Cold Attunement", "Biting Frost II", "Cold Exposure"),
            level=20,
        )
    ]
    errs_sock = gm.validate_skill_bar_legality(too_many, char_lv=95, attrs=(50, 120, 200), total_spirit=100)
    assert any("6 socketed gems" in e and "exceeds max 5" in e for e in errs_sock)

    # Socketed Comet INT and min-level validation
    low_int = [
        gm.SkillBarEntry(
            "Cast on Critical",
            ("Comet",),
            level=14,
            support_level_overrides={"Comet": 20},  # requires 157 Int > 110 Int
        )
    ]
    errs_int = gm.validate_skill_bar_legality(low_int, char_lv=95, attrs=(50, 80, 110), total_spirit=100)
    assert any("Comet" in e and "157" in e for e in errs_int)

    below_min_lv = [
        gm.SkillBarEntry(
            "Cast on Critical",
            ("Comet",),
            level=14,
            support_level_overrides={"Comet": 10},  # below Comet min Lv11
        )
    ]
    errs_lv = gm.validate_skill_bar_legality(below_min_lv, char_lv=95, attrs=(50, 80, 160), total_spirit=100)
    assert any("Comet" in e and "below minimum gem level" in e for e in errs_lv)

    # Non-triggerable active skills (Attack, Conditional buff-spell, innate item-granted Lightning Bolt) rejected
    for bad_skill in ("Shadow Assault", "Echoing Strikes", "Lightning Bolt"):
        errs_bad = gm.validate_skill_bar_legality(
            [gm.SkillBarEntry("Cast on Critical", (bad_skill,), level=14)],
            char_lv=95,
            attrs=(150, 150, 160),
            total_spirit=100,
        )
        assert any("is not a Support Gem" in e for e in errs_bad), f"Expected rejection for {bad_skill}"


def test_fun_comfort_review_hardening_allowlists_sentinels_and_validation() -> None:
    """Regression tests for PR #60 review findings (strict allowlists, bare str, Herald dedupe, sentinels, validation)."""
    ref = fc.DamageOptimumRef("chase", 1000.0, 1000.0, "boss", "clear")

    # 1. Non-allowlisted variants, stat buffs, and bare str/bytes rejected
    with pytest.raises(TypeError, match="bare"):
        fc.sanitize_fun_sources("Mageblood")  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="bare"):
        _base_metrics(flashy_trigger_sources="Mageblood")  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="bare"):
        _base_metrics(verified_flashy_visual_sources="coc_comet")  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="bare"):
        _base_metrics(verified_auto_trigger_sources="coc_comet")  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="bare"):
        _base_metrics(verified_other_fun_sources="headhunter")  # type: ignore[arg-type]

    untrusted = (
        "Unbound Avatar (active)",
        "Mageblood Flask",
        "onslaught",
        "tailwind",
        "rage",
        "archon of chayula stacks",
        "sand_scour",
        "blood_stance",
        "made_up_flashy_token",
    )
    m_untrusted = _base_metrics(
        1000.0,
        1000.0,
        herald_active_and_verified=False,
        flashy_trigger_sources=untrusted,
        verified_flashy_visual_sources=untrusted,
        verified_auto_trigger_sources=untrusted,
        verified_other_fun_sources=untrusted,
    )
    assert fc.resolve_visual_sources(m_untrusted) == ()
    assert fc.resolve_auto_trigger_sources(m_untrusted) == ()
    assert fc.resolve_other_fun_sources(m_untrusted) == ()
    crit_u = fc.evaluate_fun_criteria(m_untrusted)
    assert crit_u["B"] is False and crit_u["C"] is False and crit_u["E"] is False

    # 2. Herald double-counting prevented: ("herald_ice",) + herald_active_and_verified=True == 1 visual (NOT 2!)
    m_herald_legacy = _base_metrics(herald_active_and_verified=True, flashy_trigger_sources=("herald_ice",))
    assert fc.resolve_visual_sources(m_herald_legacy) == ("herald_ice",)
    assert fc.resolve_auto_trigger_sources(m_herald_legacy) == ("herald_ice",)
    assert fc.evaluate_fun_criteria(m_herald_legacy)["B"] is False

    m_herald_explicit = _base_metrics(
        herald_active_and_verified=True,
        verified_flashy_visual_sources=("herald_ice", "verified_herald"),
    )
    assert fc.resolve_visual_sources(m_herald_explicit) == ("herald_ice",)
    assert fc.evaluate_fun_criteria(m_herald_explicit)["B"] is False

    # 3. Explicit empty tuple sentinel () means ZERO auto-triggers (never falls back to flashy_trigger_sources or herald)
    m_explicit_empty = _base_metrics(
        herald_active_and_verified=True,
        flashy_trigger_sources=("blood_waves", "coc_comet"),
        verified_auto_trigger_sources=(),
    )
    assert fc.resolve_auto_trigger_sources(m_explicit_empty) == ()
    assert fc.evaluate_fun_criteria(m_explicit_empty)["C"] is False

    # Legacy fallback (verified_auto_trigger_sources=None) rejects sand_scour / blood_stance / manual skills
    m_manual_fallback = _base_metrics(
        herald_active_and_verified=False,
        flashy_trigger_sources=("sand_scour", "blood_stance", "echoing_strikes", "eviscerate", "batwing_brume"),
    )
    assert fc.resolve_auto_trigger_sources(m_manual_fallback) == ()
    assert fc.evaluate_fun_criteria(m_manual_fallback)["C"] is False

    # 4. Button count & cooldown validation
    for bad_btn_field in ("clear_active_buttons", "boss_active_buttons", "periodic_buff_buttons"):
        with pytest.raises(ValueError, match=bad_btn_field):
            _base_metrics(**{bad_btn_field: -1})
        for bad_type in (True, 1.5, math.nan, math.inf):
            with pytest.raises(TypeError, match=bad_btn_field):
                _base_metrics(**{bad_btn_field: bad_type})
    for bad_cd in (0.0, -1.0, math.nan, math.inf):
        with pytest.raises(ValueError, match="blink_cd_s"):
            _base_metrics(has_blink=True, blink_cd_s=bad_cd)
        with pytest.raises(ValueError, match="travel_skill_cd_s"):
            _base_metrics(has_fast_travel_skill=True, travel_skill_cd_s=bad_cd)

    # 5. Stale/forged breakdown in rank_fun_comfort_key CANNOT bypass passes_floor or passes_fun_gate
    weak_4_of_7 = _qualifying_metrics(
        500.0,
        500.0,
        clear_coverage_score=0.5,
        ehp_headroom_ratio=1.0,
        verified_other_fun_sources=(),
    )
    forged_bd = {"passes_floor": 1.0, "passes_fun_gate": 1.0, "criteria_met_count": 7.0, "total": 9999.0}
    forged_key = fc.rank_fun_comfort_key(True, weak_4_of_7, ref, breakdown=forged_bd)
    real_ok_key = fc.rank_fun_comfort_key(True, _qualifying_metrics(800.0, 800.0), ref)
    assert forged_key[1] is False and forged_key[2] is False
    assert real_ok_key > forged_key


def test_gem_meta_review_hardening_and_14_audited_gems() -> None:
    """Regression tests for Codex/Claude gem_meta findings + all 14 newly audited Priority-1 PoE2 1.0 gems."""
    from sebbuild_poe2.core import gem_meta as gm

    # 1. All 14 newly audited Priority-1 PoE2 1.0 gems load cleanly
    expected_14 = (
        ("Reaper's Invocation", False, False, 30),
        ("Spell Cascade", True, False, 0),
        ("Boundless Energy II", True, False, 0),
        ("Sevira's Devotion", True, True, 0),
        ("Dominus' Grasp", True, True, 0),
        ("Eonyr's Thunder", True, True, 0),
        ("Fan The Flames II", True, False, 0),
        ("Haemocrystals", True, False, 0),
        ("Tear", True, False, 0),
        ("Nova Projectiles", True, False, 0),
        ("Chain II", True, False, 0),
        ("Fork", True, False, 0),
        ("Atziri's Communion", True, True, 0),
        ("Morrigan's Insight", True, True, 0),
    )
    for name, is_sup, is_lin, res_sp in expected_14:
        m = gm.get_gem_meta(name)
        assert m.is_support is is_sup, f"{name}: is_support mismatch"
        assert m.is_lineage is is_lin, f"{name}: is_lineage mismatch"
        assert m.reservation_spirit == res_sp, f"{name}: reservation_spirit mismatch"

    # 2. Triggered-excluded supports REJECTED under Cast on Critical / CoEA / Reaper's Invocation + Comet
    for forbidden_sup in ("Hourglass", "Reprieve", "Momentum", "Spell Echo", "Unleash"):
        errs = gm.validate_skill_bar_legality(
            [gm.SkillBarEntry("Cast on Critical", ("Comet", forbidden_sup), level=20)],
            char_lv=95,
            attrs=(100, 120, 200),
            total_spirit=100,
        )
        assert any(forbidden_sup in e and "cannot support Triggered skills" in e for e in errs), (
            f"Expected Triggered exclusion error for {forbidden_sup}, got {errs}"
        )

    # Legal CoC + Comet + Spell Cascade + Boundless Energy II ACCEPTED
    assert (
        gm.validate_skill_bar_legality(
            [gm.SkillBarEntry("Cast on Critical", ("Comet", "Spell Cascade", "Boundless Energy II"), level=20)],
            char_lv=95,
            attrs=(50, 100, 170),
            total_spirit=100,
        )
        == []
    )
    # Legal Reaper's Invocation (30 Spirit) + Comet + Spell Cascade + Boundless Energy II ACCEPTED
    assert (
        gm.validate_skill_bar_legality(
            [gm.SkillBarEntry("Reaper's Invocation", ("Comet", "Spell Cascade", "Boundless Energy II"), level=14)],
            char_lv=80,
            attrs=(50, 80, 120),
            total_spirit=30,
        )
        == []
    )
    errs_ri_sp = gm.validate_skill_bar_legality(
        [gm.SkillBarEntry("Reaper's Invocation", ("Comet",), level=14)],
        char_lv=80,
        attrs=(50, 80, 120),
        total_spirit=20,
    )
    assert any("Spirit" in e for e in errs_ri_sp)

    # 3. Order-independent calc_per_skill_support_reqs for Meta hosts
    req_ab = gm.calc_per_skill_support_reqs(
        [gm.SkillBarEntry("Cast on Critical", ("Comet", "Cold Mastery"), level=20)],
        char_lv=95,
    )
    req_ba = gm.calc_per_skill_support_reqs(
        [gm.SkillBarEntry("Cast on Critical", ("Cold Mastery", "Comet"), level=20)],
        char_lv=95,
    )
    assert req_ab == req_ba == (0, 0, 162)  # 157 Int (max(CoC20, Comet20)) + 5 Int (Cold Mastery)

    # 4. Case-insensitive support_level_overrides caught for lowercase ("comet",) with {"Comet": 20}
    errs_case_lv = gm.validate_skill_bar_legality(
        [gm.SkillBarEntry("Cast on Critical", ("comet",), level=14, support_level_overrides={"Comet": 20})],
        char_lv=58,
        attrs=(50, 80, 110),
        total_spirit=100,
    )
    assert any("Comet" in e and "Lv90" in e for e in errs_case_lv)
    assert any("Comet" in e and "157" in e for e in errs_case_lv)

    # 5. Zero-Spirit bypass blocked unless no_reservation_grant=True
    errs_zero_ov = gm.validate_skill_bar_legality(
        [gm.SkillBarEntry("Cast on Critical", ("Comet",), level=14, spirit_reservation_override=0)],
        char_lv=95,
        attrs=(50, 80, 120),
        total_spirit=0,
    )
    assert any("no_reservation_grant=True" in e for e in errs_zero_ov)

    errs_zero_mult = gm.validate_skill_bar_legality(
        [gm.SkillBarEntry("Cast on Critical", ("Comet",), level=14, spirit_res_mult=0.0)],
        char_lv=95,
        attrs=(50, 80, 120),
        total_spirit=0,
    )
    assert any("no_reservation_grant=True" in e for e in errs_zero_mult)

    # Verified item grant (e.g. Absent Amulet / Portent / Atziri's Communion) with no_reservation_grant=True passes
    assert (
        gm.validate_skill_bar_legality(
            [gm.SkillBarEntry("Cast on Critical", ("Comet",), level=14, no_reservation_grant=True)],
            char_lv=95,
            attrs=(50, 80, 120),
            total_spirit=0,
        )
        == []
    )

    # 6. Round-2 hardening: spirit_more_res <= 0 bypass, support_quality_overrides validation, full multi-line tags, and forged total
    errs_more_res = gm.validate_skill_bar_legality(
        [gm.SkillBarEntry("Cast on Critical", ("Comet",), level=14, spirit_more_res=0.0)],
        char_lv=95,
        attrs=(50, 80, 120),
        total_spirit=0,
    )
    assert any("spirit_more_res" in e and "no_reservation_grant=True" in e for e in errs_more_res)

    errs_bad_qual = gm.validate_skill_bar_legality(
        [gm.SkillBarEntry("Cast on Critical", ("comet",), level=14, support_quality_overrides={"CoMeT": -1})],
        char_lv=95,
        attrs=(50, 80, 120),
        total_spirit=100,
    )
    assert any("support_quality_overrides" in e for e in errs_bad_qual)

    assert "Lightning" in gm.get_gem_meta("Eonyr's Thunder").tags
    assert "Fire" in gm.get_gem_meta("Fan The Flames II").tags
    assert "Fragment" in gm.get_gem_meta("Haemocrystals").tags
    assert "Duration" in gm.get_gem_meta("Sevira's Devotion").tags
    assert len(gm.get_gem_meta("Morrigan's Insight").tags) >= 2

    ref = fc.DamageOptimumRef("late", boss_dps=1000.0, clear_dps=1000.0, boss_metric="b", clear_metric="c")
    m_lo = _base_metrics(
        boss_dps=800.0,
        clear_dps=800.0,
        clear_active_buttons=1,
        clear_coverage_score=1.0,
        herald_active_and_verified=True,
        verified_flashy_visual_sources=("herald_ice", "coc_comet"),
        verified_auto_trigger_sources=("herald_ice", "coc_comet"),
        has_teleport_attack=True,
        verified_other_fun_sources=("coc_comet",),
    )
    m_hi = _base_metrics(
        boss_dps=1000.0,
        clear_dps=1000.0,
        clear_active_buttons=1,
        clear_coverage_score=1.0,
        herald_active_and_verified=True,
        verified_flashy_visual_sources=("herald_ice", "coc_comet"),
        verified_auto_trigger_sources=("herald_ice", "coc_comet"),
        has_teleport_attack=True,
        verified_other_fun_sources=("coc_comet",),
    )
    assert fc.rank_fun_comfort_key(True, m_hi, ref) > fc.rank_fun_comfort_key(
        True, m_lo, ref, breakdown={"total": 99999.0, "passes_floor": 1.0, "passes_fun_gate": 1.0}
    )


def test_fair_blink_scoring_no_forcing() -> None:
    """PR #74: CD-proportional Blink scoring, travel diminishing returns, Uhtred CD gate, and fair Criterion G."""
    ref = fc.DamageOptimumRef("chase", boss_dps=1000.0, clear_dps=1000.0, boss_metric="b", clear_metric="c")

    # 1. Slow 7.3s Uhtred Blink scores far below fast 1.5s Blink, does NOT earn uhtred_3charge_blink, and fails G.
    slow_uhtred = _base_metrics(
        900.0,
        900.0,
        has_blink=True,
        blink_cd_s=7.3,
        sustained_map_ms_pct=35.0,
        verified_other_fun_sources=("uhtred_3charge_blink",),
    )
    fast_blink = _base_metrics(
        900.0,
        900.0,
        has_blink=True,
        blink_cd_s=1.5,
        sustained_map_ms_pct=35.0,
        verified_other_fun_sources=("uhtred_3charge_blink",),
    )
    bd_slow = fc.compute_fun_comfort_score(slow_uhtred, ref)
    bd_fast = fc.compute_fun_comfort_score(fast_blink, ref)

    expected_ms = 12.0 * math.log1p(35.0 / 35.0)
    expected_slow_blink = 12.0 * (1.6 / 7.3) ** 0.70
    assert bd_slow["mobility_blink"] == pytest.approx(expected_slow_blink + expected_ms)
    assert bd_fast["mobility_blink"] == pytest.approx(12.0 + expected_ms)
    assert bd_fast["mobility_blink"] - bd_slow["mobility_blink"] > 7.5
    assert fc.resolve_other_fun_sources(slow_uhtred) == ()
    assert bd_slow["other_fun"] == pytest.approx(0.0)
    assert fc.evaluate_fun_criteria(slow_uhtred)["E"] is False
    assert fc.evaluate_fun_criteria(slow_uhtred)["G"] is False
    assert fc.resolve_other_fun_sources(fast_blink) == ("uhtred_3charge_blink",)
    assert fc.evaluate_fun_criteria(fast_blink)["E"] is True
    assert fc.evaluate_fun_criteria(fast_blink)["G"] is True

    # Monotonicity across Blink cooldowns (1.5s <= 1.6s cap -> 2.5s -> 3.5s -> 5.5s -> 7.3s)
    blink_scores = [
        fc.compute_fun_comfort_score(_base_metrics(900.0, 900.0, has_blink=True, blink_cd_s=cd), ref)["mobility_blink"]
        for cd in (1.5, 2.5, 3.5, 5.5, 7.3)
    ]
    assert blink_scores[0] == pytest.approx(12.0)
    assert all(a > b for a, b in itertools.pairwise(blink_scores))

    # Uhtred 3-charge gate exact boundary: <= 4.0s with Blink passes; > 4.0s or no Blink stripped
    assert fc.resolve_other_fun_sources(
        _base_metrics(has_blink=True, blink_cd_s=4.0, verified_other_fun_sources=("uhtred_3charge_blink",))
    ) == ("uhtred_3charge_blink",)
    assert (
        fc.resolve_other_fun_sources(
            _base_metrics(has_blink=True, blink_cd_s=4.01, verified_other_fun_sources=("uhtred_3charge_blink",))
        )
        == ()
    )
    assert (
        fc.resolve_other_fun_sources(
            _base_metrics(has_blink=False, blink_cd_s=2.0, verified_other_fun_sources=("uhtred_3charge_blink",))
        )
        == ()
    )

    # 2. Fast 3.2s Temporalis + Uhtred Blink DOES earn uhtred_3charge_blink and passes Criterion G.
    temporalis_uhtred = _base_metrics(
        900.0,
        900.0,
        has_blink=True,
        blink_cd_s=3.2,
        sustained_map_ms_pct=25.0,
        verified_other_fun_sources=("temporalis_fast_cd", "uhtred_3charge_blink"),
    )
    assert fc.resolve_other_fun_sources(temporalis_uhtred) == ("temporalis_fast_cd", "uhtred_3charge_blink")
    crit_tmp = fc.evaluate_fun_criteria(temporalis_uhtred)
    assert crit_tmp["E"] is True
    assert crit_tmp["G"] is True

    # 3. Stacking Blink on top of an existing fast travel skill (Rending Dash / Batwing Brume):
    # Ordinary Blink (> 1.80s CD, e.g. 2.56s Lv8 Blink or 5.5s Blink) gets strictly max(blink_pts, fast_travel_pts)
    # with ZERO free stacking bonus for giving up 0-CD Dodge Roll; only snappy <= 1.80s Blink earns +0.25*min.
    rd_only = _base_metrics(
        900.0,
        900.0,
        has_fast_travel_skill=True,
        travel_skill_cd_s=2.57,
        travel_skill_distance_m=9.0,
    )
    pts_rd = fc.compute_fun_comfort_score(rd_only, ref)["mobility_blink"]

    for ordinary_cd in (1.81, 2.56, 5.5):
        blk_only = _base_metrics(900.0, 900.0, has_blink=True, blink_cd_s=ordinary_cd)
        rd_plus_blk = _base_metrics(
            900.0,
            900.0,
            has_blink=True,
            blink_cd_s=ordinary_cd,
            has_fast_travel_skill=True,
            travel_skill_cd_s=2.57,
            travel_skill_distance_m=9.0,
        )
        pts_blk = fc.compute_fun_comfort_score(blk_only, ref)["mobility_blink"]
        pts_combo = fc.compute_fun_comfort_score(rd_plus_blk, ref)["mobility_blink"]
        assert pts_combo == pytest.approx(max(pts_rd, pts_blk))

    # Exact <= 1.80s snappy Blink boundary + fast travel skill earns max + 0.25 * min
    snappy_180_only = _base_metrics(900.0, 900.0, has_blink=True, blink_cd_s=1.80)
    rd_plus_snappy_180 = _base_metrics(
        900.0,
        900.0,
        has_blink=True,
        blink_cd_s=1.80,
        has_fast_travel_skill=True,
        travel_skill_cd_s=2.57,
        travel_skill_distance_m=9.0,
    )
    pts_s180 = fc.compute_fun_comfort_score(snappy_180_only, ref)["mobility_blink"]
    pts_s180_combo = fc.compute_fun_comfort_score(rd_plus_snappy_180, ref)["mobility_blink"]
    assert pts_s180_combo == pytest.approx(max(pts_rd, pts_s180) + 0.25 * min(pts_rd, pts_s180))
    assert pts_s180_combo < pts_rd + pts_s180

    # Also verify reverse dominance: fast 1.5s Blink + slower 3.8s/8.0m travel skill
    slow_dash = _base_metrics(
        900.0,
        900.0,
        has_fast_travel_skill=True,
        travel_skill_cd_s=3.8,
        travel_skill_distance_m=8.0,
    )
    fast_blink_only = _base_metrics(900.0, 900.0, has_blink=True, blink_cd_s=1.5)
    fast_blink_plus_dash = _base_metrics(
        900.0,
        900.0,
        has_blink=True,
        blink_cd_s=1.5,
        has_fast_travel_skill=True,
        travel_skill_cd_s=3.8,
        travel_skill_distance_m=8.0,
    )
    pts_sd = fc.compute_fun_comfort_score(slow_dash, ref)["mobility_blink"]
    pts_fb = fc.compute_fun_comfort_score(fast_blink_only, ref)["mobility_blink"]
    pts_fb_combo = fc.compute_fun_comfort_score(fast_blink_plus_dash, ref)["mobility_blink"]
    assert pts_fb > pts_sd
    assert pts_fb_combo == pytest.approx(max(pts_fb, pts_sd) + 0.25 * min(pts_fb, pts_sd))

    # 4. Teleport attack (Eviscerate / Blade of Night) + >= 25% MS passes Criterion G without forcing Blink.
    tp_no_blink = _base_metrics(
        900.0,
        900.0,
        has_blink=False,
        has_teleport_attack=True,
        sustained_map_ms_pct=25.0,
    )
    tp_too_slow = _base_metrics(
        900.0,
        900.0,
        has_blink=False,
        has_teleport_attack=True,
        sustained_map_ms_pct=24.9,
    )
    assert fc.evaluate_fun_criteria(tp_no_blink)["G"] is True
    assert fc.evaluate_fun_criteria(tp_too_slow)["G"] is False


def test_oisin_zerphi_uruk_breachlord_lineage_gem_meta_and_legality() -> None:
    """Priority-1 GGPK verification for Oisin's Oath, Zerphi's Infamy, Uruk's Smelting, and Breachlord's Rift."""
    from sebbuild_poe2.core import gem_meta as gm
    from sebbuild_poe2.core import validators as v

    # 1. Exact GGPK metadata, diacritic lookup, cost_multiplier_pct == 100, support_req_*, and Gems.lua IDs
    oisin = gm.get_gem_meta("Oisin's Oath")
    assert gm.get_gem_meta("Oisín's Oath") == oisin
    assert oisin.is_support is True
    assert oisin.is_lineage is True
    assert oisin.req_level == 65
    assert oisin.cost_multiplier_pct == 100
    assert (oisin.support_req_str, oisin.support_req_dex, oisin.support_req_int) == (0, 0, 5)
    assert oisin.support_colors == ("int",)
    assert oisin.metadata_id == "Metadata/Items/Gems/SupportGemOisinsOath"
    assert oisin.all_metadata_ids == (
        "Metadata/Items/Gems/SupportGemOisinsOath",
        "Metadata/Items/Gems/SkillGemOisinsOathSupport",
    )
    assert v.support_families("Oisin's Oath") == ("manaleech",)
    assert v.support_families("Oisín's Oath") == ("manaleech",)

    zerphi = gm.get_gem_meta("Zerphi's Infamy")
    assert zerphi.is_support is True
    assert zerphi.is_lineage is True
    assert zerphi.req_level == 65
    assert zerphi.cost_multiplier_pct == 100
    assert (zerphi.support_req_str, zerphi.support_req_dex, zerphi.support_req_int) == (5, 0, 0)
    assert zerphi.support_colors == ("str",)
    assert zerphi.metadata_id == "Metadata/Items/Gem/SupportGemZerphisLegacy"
    assert zerphi.all_metadata_ids == (
        "Metadata/Items/Gem/SupportGemZerphisLegacy",
        "Metadata/Items/Gems/SkillGemZerphisLegacySupport",
    )
    assert v.support_families("Zerphi's Infamy") == ("zerphi",)

    uruk = gm.get_gem_meta("Uruk's Smelting")
    assert uruk.is_support is True
    assert uruk.is_lineage is True
    assert uruk.req_level == 65
    assert uruk.cost_multiplier_pct == 100
    assert (uruk.support_req_str, uruk.support_req_dex, uruk.support_req_int) == (5, 0, 0)
    assert uruk.support_colors == ("str",)
    assert uruk.metadata_id == "Metadata/Items/Gems/SupportGemUruksSmelting"
    assert uruk.all_metadata_ids == (
        "Metadata/Items/Gems/SupportGemUruksSmelting",
        "Metadata/Items/Gems/SkillGemUruksSmeltingSupport",
    )
    assert v.support_families("Uruk's Smelting") == ("armourdemolisher",)

    breach = gm.get_gem_meta("Breachlord's Rift")
    assert breach.is_support is True
    assert breach.is_lineage is True
    assert breach.req_level == 65
    assert breach.cost_multiplier_pct == 100
    assert (breach.support_req_str, breach.support_req_dex, breach.support_req_int) == (0, 0, 0)
    assert breach.support_colors == ()
    assert breach.metadata_id == "Metadata/Items/Gem/SupportGemBreachlordsRift"
    assert breach.all_metadata_ids == (
        "Metadata/Items/Gem/SupportGemBreachlordsRift",
        "Metadata/Items/Gems/SkillGemBreachlordsRiftSupport",
    )
    assert v.support_families("Breachlord's Rift") == ("armourbreak",)

    # 2. Oisin's Oath: legal on Hit skills (Shadow Assault, Blade of Night), conflicts with Mana Leech, Limit: 1
    for hit_sk in ("Shadow Assault", "Blade of Night"):
        assert (
            gm.validate_skill_bar_legality(
                [gm.SkillBarEntry(hit_sk, ("Oisin's Oath",), level=20)],
                char_lv=95,
                attrs=(100, 180, 180),
            )
            == []
        )
    errs_oisin_nonhit = gm.validate_skill_bar_legality(
        [gm.SkillBarEntry("Ghost Dance", ("Oisin's Oath",), level=20)],
        char_lv=95,
        attrs=(100, 180, 180),
        total_spirit=30,
    )
    assert any("Oisin's Oath" in e and "not compatible" in e for e in errs_oisin_nonhit)

    errs_oisin_fam = v.validate_gem_and_support_legality(
        [v.SkillHostSpec("Shadow Assault", supports=("Oisin's Oath", "Mana Leech"))]
    )
    assert any("manaleech" in e and "Oisin's Oath" in e and "Mana Leech" in e for e in errs_oisin_fam)
    errs_oisin_fam_bar = gm.validate_skill_bar_legality(
        [gm.SkillBarEntry("Shadow Assault", ("Oisin's Oath", "Mana Leech"), level=20)],
        char_lv=95,
        attrs=(100, 180, 180),
    )
    assert any("manaleech" in e for e in errs_oisin_fam_bar)

    errs_oisin_dup = gm.validate_skill_bar_legality(
        [
            gm.SkillBarEntry("Shadow Assault", ("Oisin's Oath",), level=20),
            gm.SkillBarEntry("Blade of Night", ("Oisín's Oath",), level=20),
        ],
        char_lv=95,
        attrs=(100, 180, 180),
    )
    assert any("Lineage support" in e and "Oisin's Oath" in e for e in errs_oisin_dup)

    # 3. Zerphi's Infamy: legal on self-used Attacks & Warcries, REJECTED on Persistent/Triggered, Limit: 1
    for attack_or_warcry in ("Worldcutter", "Eviscerate", "Infernal Cry"):
        assert (
            gm.validate_skill_bar_legality(
                [gm.SkillBarEntry(attack_or_warcry, ("Zerphi's Infamy",), level=20)],
                char_lv=95,
                attrs=(200, 180, 100),
            )
            == []
        )
    errs_zerphi_persistent = gm.validate_skill_bar_legality(
        [gm.SkillBarEntry("Herald of Blood", ("Zerphi's Infamy",), level=20)],
        char_lv=95,
        attrs=(200, 180, 100),
        total_spirit=30,
    )
    assert any("Zerphi's Infamy" in e and "not compatible" in e for e in errs_zerphi_persistent)

    errs_zerphi_triggered = gm.validate_skill_bar_legality(
        [gm.SkillBarEntry("Cast on Critical", ("Comet", "Zerphi's Infamy"), level=20)],
        char_lv=95,
        attrs=(200, 180, 200),
        total_spirit=100,
    )
    assert any("Zerphi's Infamy" in e and "cannot support Triggered skills" in e for e in errs_zerphi_triggered)

    errs_zerphi_dup = gm.validate_skill_bar_legality(
        [
            gm.SkillBarEntry("Worldcutter", ("Zerphi's Infamy",), level=20),
            gm.SkillBarEntry("Infernal Cry", ("Zerphi's Infamy",), level=20),
        ],
        char_lv=95,
        attrs=(200, 180, 100),
    )
    assert any("Lineage support" in e and "Zerphi's Infamy" in e for e in errs_zerphi_dup)

    # 4. Uruk's Smelting: legal on active skills, conflicts with Armour Demolisher I/II, Limit: 1
    assert (
        gm.validate_skill_bar_legality(
            [gm.SkillBarEntry("Worldcutter", ("Uruk's Smelting",), level=20)],
            char_lv=95,
            attrs=(200, 180, 100),
        )
        == []
    )
    for partner in ("Armour Demolisher I", "Armour Demolisher II"):
        errs_uruk_fam = v.validate_gem_and_support_legality(
            [v.SkillHostSpec("Worldcutter", supports=("Uruk's Smelting", partner))]
        )
        assert any("armourdemolisher" in e and "Uruk's Smelting" in e and partner in e for e in errs_uruk_fam)
    errs_uruk_dup = gm.validate_skill_bar_legality(
        [
            gm.SkillBarEntry("Worldcutter", ("Uruk's Smelting",), level=20),
            gm.SkillBarEntry("Cyclone", ("Uruk's Smelting",), level=20),
        ],
        char_lv=95,
        attrs=(200, 180, 100),
    )
    assert any("Lineage support" in e and "Uruk's Smelting" in e for e in errs_uruk_dup)

    # 5. Breachlord's Rift: requires Hit (accepted on Hit skills, rejected on non-Hit skills),
    # conflicts with ArmourBreak family, Limit: 1
    assert breach.support_require_skill_types == ("Hit",)
    for sk in ("Shadow Assault", "Blade of Night", "Worldcutter", "Comet", "Cyclone"):
        assert (
            gm.validate_skill_bar_legality(
                [gm.SkillBarEntry(sk, ("Breachlord's Rift",), level=20)],
                char_lv=95,
                attrs=(200, 180, 180),
            )
            == []
        )
    for nonhit_sk, sp_budget in (
        ("Ghost Dance", 30),
        ("Elemental Conflux", 60),
        ("Elemental Weakness", 0),
        ("Attrition", 30),
        ("Blood Rage", 0),
        ("Withering Presence", 30),
    ):
        errs_breach_nonhit = gm.validate_skill_bar_legality(
            [gm.SkillBarEntry(nonhit_sk, ("Breachlord's Rift",), level=20)],
            char_lv=95,
            attrs=(200, 180, 180),
            total_spirit=sp_budget,
        )
        assert any("Breachlord's Rift" in e and "not compatible" in e for e in errs_breach_nonhit), (
            f"Expected Breachlord's Rift rejection on non-Hit skill {nonhit_sk}, got {errs_breach_nonhit}"
        )
    for partner in ("Brittle Armour", "Styrn's Ferocity"):
        errs_breach_fam = v.validate_gem_and_support_legality(
            [v.SkillHostSpec("Shadow Assault", supports=("Breachlord's Rift", partner))]
        )
        assert any("armourbreak" in e and "Breachlord's Rift" in e and partner in e for e in errs_breach_fam)
    errs_breach_dup = gm.validate_skill_bar_legality(
        [
            gm.SkillBarEntry("Shadow Assault", ("Breachlord's Rift",), level=20),
            gm.SkillBarEntry("Blade of Night", ("Breachlord's Rift",), level=20),
        ],
        char_lv=95,
        attrs=(200, 180, 180),
    )
    assert any("Lineage support" in e and "Breachlord's Rift" in e for e in errs_breach_dup)

    # 6. Supplemental active skills lacking PoE2DB reverse supported_by (Attrition, Blood Rage, Withering Presence)
    # still enforce GGPK skill type rules for Oisin's Oath and Zerphi's Infamy!
    for sup_name in ("Oisin's Oath", "Zerphi's Infamy"):
        for supp_sk, sp_budget in (("Attrition", 30), ("Blood Rage", 0), ("Withering Presence", 30)):
            errs_supp = gm.validate_skill_bar_legality(
                [gm.SkillBarEntry(supp_sk, (sup_name,), level=20)],
                char_lv=95,
                attrs=(200, 180, 180),
                total_spirit=sp_budget,
            )
            assert any(sup_name in e and "not compatible per GGPK skill type rules" in e for e in errs_supp), (
                f"Expected GGPK type-rule rejection for {sup_name} on {supp_sk}, got {errs_supp}"
            )


def test_poe2_9_skill_gem_slot_budget_and_granted_free_skills() -> None:
    """Priority-1 PoE2 1.0 base 9 Skill Gem Slots limit (CalcSetup.lua:1026, CalcPerform.lua:3946)."""
    from sebbuild_poe2.core import gem_meta as gm

    assert gm.BASE_SKILL_GEM_SLOTS == 9
    assert gm.count_socketed_skill_gem_slots is gm.count_skill_gem_slots

    # 1. Granted free skills (Ascendancy, weapon/item-granted, default attacks, explicit PoB source)
    ascendancy_free = (
        "Unbound Avatar",
        "Elemental Expression",
        "Meditate",
        "Into the Breach",
        "Herald of Chayula",
        "Void Illusion",
        "Archon of Chayula",
        "Keeper of the Flame",
        "Dreamer's Path",
        "Forge of the Molten One",
        "Tempest of the Snowy Peaks",
        "Conduit of the Stormy Seas",
        "Blades of the Blackguard",
        "Blood of the Arena",
        "Sand of the Dunes",
    )
    for sk in ascendancy_free:
        assert gm.is_granted_free_skill(sk) is True, f"Expected Ascendancy skill {sk!r} to be free"

    for item_sk in ("Batwing Brume", "Dagger Stab", "Sword Slash", "Lightning Bolt", "Parry"):
        assert gm.is_granted_free_skill(item_sk) is True, f"Expected item/weapon skill {item_sk!r} to be free"

    # Regular Skill / Spirit / Meta gems consume 1 slot unless explicitly granted via source="Item:..."/"Tree:..."
    regular_9 = [
        "Shadow Assault",
        "Blade of Night",
        "Eclipse",
        "Shroud",
        "Whispers of the Damned",
        "Grim Bargain",
        "Ghost Dance",
        "Wind Dancer",
        "Elemental Conflux",
    ]
    for sk in (*regular_9, "Blasphemy", "Cast on Critical", "Worldcutter", "Cyclone", "Spark"):
        assert gm.is_granted_free_skill(sk) is False, f"Expected regular gem {sk!r} to consume a slot"

    assert gm.is_granted_free_skill("Spark", source="Item:1:Weapon 1") is True
    assert gm.is_granted_free_skill("Ghost Dance", source="Item:5:Amulet") is True
    assert gm.is_granted_free_skill("Worldcutter", source="Tree:12345") is True
    assert gm.is_granted_free_skill("Heft") is False  # Support gem is never a granted free active skill

    # 2. 9 regular gems -> valid; 10 regular gems -> rejected (used=10 > allowed=9); +1 Unset Ring -> valid
    assert gm.validate_skill_gem_slot_budget(regular_9) == []
    used9, sock9, free9 = gm.count_skill_gem_slots(regular_9)
    assert used9 == 9 and len(sock9) == 9 and free9 == []

    regular_10 = [*regular_9, "Attrition"]
    errs_10 = gm.validate_skill_gem_slot_budget(regular_10)
    assert len(errs_10) == 1
    assert "used=10" in errs_10[0] and "allowed=9" in errs_10[0]

    # 10 regular gems with 1 Unset Ring (extra_skill_slots=1) -> valid; 11 -> rejected
    assert gm.validate_skill_gem_slot_budget(regular_10, extra_skill_slots=1) == []
    regular_11 = [*regular_10, "Combat Frenzy"]
    errs_11_ring = gm.validate_skill_gem_slot_budget(regular_11, extra_skill_slots=1)
    assert any("used=11" in e and "allowed=10" in e for e in errs_11_ring)
    # Gemling Legionnaire Augmented Flesh (+2 Skill Slots) allows 11 regular gems
    assert gm.validate_skill_gem_slot_budget(regular_11, extra_skill_slots=2) == []

    # 3. 8 regular gems + Unbound Avatar + Elemental Expression + Batwing Brume (11 total, 8 gem-bar) -> valid!
    invoker_11_total = [
        gm.SkillBarEntry("Shadow Assault", level=20),
        gm.SkillBarEntry("Blade of Night", level=20),
        gm.SkillBarEntry("Eclipse", level=20),
        gm.SkillBarEntry("Shroud", level=20),
        gm.SkillBarEntry("Whispers of the Damned", level=20),
        gm.SkillBarEntry("Grim Bargain", level=20),
        gm.SkillBarEntry("Ghost Dance", level=20),
        gm.SkillBarEntry("Blasphemy", ("Elemental Weakness",), level=19),  # Meta host + child curse = 1 slot!
        gm.SkillBarEntry("Unbound Avatar", level=20, quality=0, is_ascendancy_granted=True),
        gm.SkillBarEntry("Elemental Expression", level=20, quality=0),
        gm.SkillBarEntry("Batwing Brume", level=20),
    ]
    used_inv, sock_inv, free_inv = gm.count_skill_gem_slots(invoker_11_total)
    assert used_inv == 8
    assert len(sock_inv) == 8
    assert free_inv == ["Unbound Avatar", "Elemental Expression", "Batwing Brume"]
    assert gm.validate_skill_gem_slot_budget(invoker_11_total) == []
    assert (
        gm.validate_skill_bar_legality(
            invoker_11_total,
            char_lv=95,
            attrs=(120, 180, 180),
            total_spirit=200,
            max_skill_slots=gm.BASE_SKILL_GEM_SLOTS,
        )
        == []
    )

    # 4. 12 Duelist regular gems (Worldcutter .. Blood Rage) -> rejected (used=12 > allowed=9)!
    duelist_12_gems = [
        gm.SkillBarEntry("Worldcutter", level=20),
        gm.SkillBarEntry("Cyclone", level=20),
        gm.SkillBarEntry("Bloodied Blade", level=20),
        gm.SkillBarEntry("Sand Scour", level=20),
        gm.SkillBarEntry("Rending Dash", level=20),
        gm.SkillBarEntry("Infernal Cry", level=20),
        gm.SkillBarEntry("Sandblast", level=20),
        gm.SkillBarEntry("Sniper's Mark", level=20),
        gm.SkillBarEntry("Herald of Blood", level=20),
        gm.SkillBarEntry("War Banner", level=20),
        gm.SkillBarEntry("Eviscerate", level=20),
        gm.SkillBarEntry("Blood Rage", level=20),
    ]
    used_d12, sock_d12, free_d12 = gm.count_skill_gem_slots(duelist_12_gems)
    assert used_d12 == 12 and len(sock_d12) == 12 and free_d12 == []
    errs_d12 = gm.validate_skill_gem_slot_budget(duelist_12_gems)
    assert any("used=12" in e and "allowed=9" in e for e in errs_d12)

    # validate_skill_bar_legality enforces when max_skill_slots is passed, and stays opt-in when omitted
    errs_d12_bar = gm.validate_skill_bar_legality(
        duelist_12_gems,
        char_lv=95,
        attrs=(200, 200, 100),
        total_spirit=100,
        max_skill_slots=gm.BASE_SKILL_GEM_SLOTS,
    )
    assert any("used=12" in e and "allowed=9" in e for e in errs_d12_bar)
    assert (
        gm.validate_skill_bar_legality(
            duelist_12_gems,
            char_lv=95,
            attrs=(200, 200, 100),
            total_spirit=100,
        )
        == []
    )

    # 5. Disabled skills do not consume slots; weapon-set-split skills STILL share the 9 global slots
    ws_split_10 = [
        gm.SkillBarEntry(name, level=20, weapon_sets=frozenset({1 if i < 5 else 2}))
        for i, name in enumerate(regular_10)
    ]
    assert gm.count_skill_gem_slots(ws_split_10)[0] == 10
    assert gm.validate_skill_gem_slot_budget(ws_split_10) != []

    disabled_extra = [*regular_9, gm.SkillBarEntry("Attrition", level=20, enabled=False)]
    assert gm.count_skill_gem_slots(disabled_extra)[0] == 9
    assert gm.validate_skill_gem_slot_budget(disabled_extra) == []

    # 6. Defensive argument validation
    with pytest.raises(TypeError, match="bare"):
        gm.count_skill_gem_slots("Worldcutter")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="extra_skill_slots"):
        gm.validate_skill_gem_slot_budget(regular_9, extra_skill_slots=-1)
    with pytest.raises(ValueError, match="extra_skill_slots"):
        gm.validate_skill_gem_slot_budget(regular_9, extra_skill_slots=True)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="not both"):
        gm.validate_skill_gem_slot_budget(regular_9, max_skill_slots=9, extra_skill_slots=1)

    # 7. PoB2 XML export opt-in max_skill_slots check (Blasphemy+Curse=1, granted=0, source="Item:..."=0)
    xml_ok = """<PathOfBuilding2><Skills><SkillSet id="1" title="Late">
        <Skill enabled="true"><Gem nameSpec="Shadow Assault" enabled="true" /></Skill>
        <Skill enabled="true"><Gem nameSpec="Blade of Night" enabled="true" /></Skill>
        <Skill enabled="true"><Gem nameSpec="Eclipse" enabled="true" /></Skill>
        <Skill enabled="true"><Gem nameSpec="Shroud" enabled="true" /></Skill>
        <Skill enabled="true"><Gem nameSpec="Whispers of the Damned" enabled="true" /></Skill>
        <Skill enabled="true"><Gem nameSpec="Grim Bargain" enabled="true" /></Skill>
        <Skill enabled="true"><Gem nameSpec="Ghost Dance" enabled="true" /></Skill>
        <Skill enabled="true"><Gem nameSpec="Wind Dancer" enabled="true" /></Skill>
        <Skill enabled="true">
            <Gem nameSpec="Blasphemy" enabled="true" />
            <Gem nameSpec="Elemental Weakness" enabled="true" />
        </Skill>
        <Skill enabled="true"><Gem nameSpec="Unbound Avatar" enabled="true" /></Skill>
        <Skill enabled="true"><Gem nameSpec="Elemental Expression" enabled="true" /></Skill>
        <Skill enabled="true"><Gem nameSpec="Batwing Brume" enabled="true" /></Skill>
        <Skill enabled="true" source="Item:5:Amulet"><Gem nameSpec="Elemental Conflux" enabled="true" /></Skill>
        <Skill enabled="false"><Gem nameSpec="Attrition" enabled="true" /></Skill>
    </SkillSet></Skills></PathOfBuilding2>"""
    assert v.validate_pob_xml_export(xml_ok, max_skill_slots=gm.BASE_SKILL_GEM_SLOTS) == []

    xml_over = xml_ok.replace(
        '<Skill enabled="false"><Gem nameSpec="Attrition" enabled="true" /></Skill>',
        '<Skill enabled="true"><Gem nameSpec="Attrition" enabled="true" /></Skill>',
    )
    errs_xml = v.validate_pob_xml_export(xml_over, max_skill_slots=gm.BASE_SKILL_GEM_SLOTS)
    assert any("SkillSet 'Late'" in e and "used=10" in e and "allowed=9" in e for e in errs_xml)
    assert v.validate_pob_xml_export(xml_over, max_skill_slots={"Late": 10}) == []
    assert v.validate_pob_xml_export(xml_over) == []  # opt-in when omitted

    # 8. Review regression checks: empty/label-only, removed, support-only, ID-only <Gem>, and dict bool strings
    # 8a. Empty label-only <Skill>, removed <Skill>, and support-only <Skill> (disabled Spark + enabled support) -> 0 slots
    xml_zero_slot_groups = xml_ok.replace(
        "</SkillSet>",
        """
        <Skill enabled="true" label="Notes" />
        <Skill enabled="true" removed="true"><Gem nameSpec="Attrition" enabled="true" /></Skill>
        <Skill enabled="true">
            <Gem nameSpec="Spark" enabled="false" />
            <Gem nameSpec="Heightened Accuracy I" enabled="true" />
        </Skill>
        <Skill enabled="true">
            <Gem skillId="SupportHeightenedAccuracyPlayer" enabled="true" />
        </Skill>
        </SkillSet>""",
    )
    assert v.validate_pob_xml_export(xml_zero_slot_groups, max_skill_slots=gm.BASE_SKILL_GEM_SLOTS) == []

    # 8b. ID-only enabled non-support <Gem skillId="SparkPlayer"/> consumes 1 slot (pushes 9 -> 10 -> rejected!)
    xml_id_only_over = xml_ok.replace(
        "</SkillSet>",
        """<Skill enabled="true"><Gem skillId="SparkPlayer" enabled="true" /></Skill></SkillSet>""",
    )
    errs_id_only = v.validate_pob_xml_export(xml_id_only_over, max_skill_slots=gm.BASE_SKILL_GEM_SLOTS)
    assert any("SkillSet 'Late'" in e and "used=10" in e and "allowed=9" in e for e in errs_id_only)

    # ID-only granted-free skill (UnboundAvatarPlayer) still consumes 0 slots
    xml_id_only_free = xml_ok.replace(
        "</SkillSet>",
        """<Skill enabled="true"><Gem skillId="UnboundAvatarPlayer" enabled="true" /></Skill></SkillSet>""",
    )
    assert v.validate_pob_xml_export(xml_id_only_free, max_skill_slots=gm.BASE_SKILL_GEM_SLOTS) == []

    # 8c. Dict string boolean parsing in _unpack_slot_entry ("false"/"0"/"no" -> False, never bool("false") == True)
    dict_with_str_false = [
        *regular_9,
        {"name": "Attrition", "enabled": "false"},
        {"name": "Combat Frenzy", "enabled": "0"},
        {"name": "War Banner", "enabled": "no"},
    ]
    assert gm.count_skill_gem_slots(dict_with_str_false)[0] == 9
    assert gm.validate_skill_gem_slot_budget(dict_with_str_false) == []

    dict_asc_str_false = [*regular_9, {"name": "Attrition", "enabled": "true", "is_ascendancy_granted": "false"}]
    assert gm.count_skill_gem_slots(dict_asc_str_false)[0] == 10
    assert gm.validate_skill_gem_slot_budget(dict_asc_str_false) != []


def test_public_tech_gem_meta_and_ggpk_skill_type_legality() -> None:
    """Priority-1 GGPK metadata, postfix skill-type rules, and legality for public-build PoE2 1.0 gems."""
    from sebbuild_poe2.core import gem_meta as gm

    # 1. Exact Priority-1 GGPK metadata & IDs for newly added and enriched gems
    mr = gm.get_gem_meta("Mana Remnants")
    assert mr.is_support is False
    assert mr.tier == 4 and mr.min_level == 4 and mr.req_level == 10 and mr.reservation_spirit == 30
    assert mr.metadata_id == "Metadata/Items/Gem/SkillGemManaRemnants"
    assert "Metadata/Items/Gems/SkillGemManaRemnants" in mr.all_metadata_ids
    assert {"Buff", "HasReservation", "OngoingSkill", "Persistent", "GeneratesRemnants"} <= set(mr.skill_types)
    assert mr.req_at_level(4) == gm.GemLevelReq(4, 10, 0, 0, 21)
    assert mr.req_at_level(20) == gm.GemLevelReq(20, 90, 0, 0, 157)
    # Mana Remnants is a regular Spirit Gem (consumes 1 of the 9 skill gem slots, never granted free)
    assert gm.is_granted_free_skill("Mana Remnants") is False
    assert gm.count_skill_gem_slots(["Mana Remnants"])[0] == 1
    assert gm.resolve_xml_gem_for_slot_count(gem_id="Metadata/Items/Gem/SkillGemManaRemnants") == (
        "Mana Remnants",
        False,
    )
    errs_mr_slots = gm.validate_skill_bar_legality(
        [
            *(
                gm.SkillBarEntry(sk, level=20)
                for sk in (
                    "Shadow Assault",
                    "Blade of Night",
                    "Eclipse",
                    "Shroud",
                    "Whispers of the Damned",
                    "Grim Bargain",
                    "Ghost Dance",
                    "Wind Dancer",
                    "Elemental Conflux",
                )
            ),
            gm.SkillBarEntry("Mana Remnants", level=20),
        ],
        char_lv=95,
        attrs=(120, 180, 180),
        total_spirit=200,
        max_skill_slots=gm.BASE_SKILL_GEM_SLOTS,
    )
    assert any("used=10" in e and "allowed=9" in e for e in errs_mr_slots)

    mag = gm.get_gem_meta("Magnetic Remnants")
    assert mag.is_support is True and mag.is_lineage is False and mag.cost_multiplier_pct == 110
    assert (mag.support_req_str, mag.support_req_dex, mag.support_req_int) == (0, 0, 5)
    assert mag.metadata_id == "Metadata/Items/Gem/SupportGemMagnetism"
    assert mag.support_require_skill_types == ("GeneratesRemnants",)
    assert v.support_families("Magnetic Remnants") == ("magnetism",)
    assert gm.resolve_xml_gem_for_slot_count(gem_id="Metadata/Items/Gem/SupportGemMagnetism") == (
        "Magnetic Remnants",
        True,
    )

    bc = gm.get_gem_meta("Blazing Critical")
    assert bc.is_support is True and bc.tier == 4 and bc.cost_multiplier_pct == 100
    assert (bc.support_req_str, bc.support_req_dex, bc.support_req_int) == (0, 0, 5)
    assert bc.metadata_id == "Metadata/Items/Gems/SupportGemBlazingCritical"
    assert bc.support_require_skill_types == ("Hit",)
    assert bc.support_exclude_skill_types == ("UsedByProxy", "Triggered", "Persistent")
    assert v.support_families("Blazing Critical") == ("blazingcritical",)

    vamp = gm.get_gem_meta("Vampirism")
    assert vamp.is_support is True and vamp.tier == 1 and vamp.cost_multiplier_pct == 120
    assert (vamp.support_req_str, vamp.support_req_dex, vamp.support_req_int) == (0, 5, 0)
    assert vamp.metadata_id == "Metadata/Items/Gems/SupportGemVampirism"
    assert vamp.support_require_skill_types == ("Strike",)
    assert vamp.support_exclude_skill_types == ("UsedByProxy", "Triggered", "Persistent")
    assert v.support_families("Vampirism") == ("boostedstrike",)

    aa = gm.get_gem_meta("Ancestral Advantage")
    assert aa.is_support is True and aa.tier == 3 and aa.cost_multiplier_pct == 100
    assert (aa.support_req_str, aa.support_req_dex, aa.support_req_int) == (5, 0, 0)
    assert aa.metadata_id == "Metadata/Items/Gems/SupportGemAncestralAdvantage"
    assert aa.support_require_skill_types == ("SkillConsumesParried",)
    assert v.support_families("Ancestral Advantage") == ("ancestraladvantage",)

    ec = gm.get_gem_meta("Echoing Cry")
    assert ec.is_support is True and ec.tier == 4 and ec.cost_multiplier_pct == 150
    assert (ec.support_req_str, ec.support_req_dex, ec.support_req_int) == (5, 0, 0)
    assert ec.metadata_id == "Metadata/Items/Gems/SupportGemEchoingCry"
    assert ec.support_require_skill_types == ("Warcry",)
    assert "HasUsageCondition" in ec.support_exclude_skill_types
    assert v.support_families("Echoing Cry") == ("echoingcry",)

    mp = gm.get_gem_meta("Meginord's Pride")
    assert mp.is_support is True and mp.is_lineage is True and mp.req_level == 65 and mp.cost_multiplier_pct == 100
    assert mp.support_require_skill_types == ("Melee", "Attack", "AND")
    assert "CanGainGlory" in mp.support_exclude_skill_types
    assert v.support_families("Meginord's Pride") == ("meginordspride",)

    hc = gm.get_gem_meta("Heightened Charges")
    assert hc.is_support is True and hc.tier == 2 and hc.cost_multiplier_pct == 115
    assert hc.support_require_skill_types == ("ConsumesCharges",)
    assert v.support_families("Heightened Charges") == ("twofold",)

    ac2 = gm.get_gem_meta("Ancestral Call II")
    assert ac2.is_support is True and ac2.tier == 5 and ac2.cost_multiplier_pct == 120
    assert ac2.support_require_skill_types == ("Strike", "SpecialAncestralBoost")
    assert "HasUsageCondition" in ac2.support_exclude_skill_types
    assert v.support_families("Ancestral Call II") == ("boostedstrike",)

    # Cyclone.txt parses genuine GGPK skill_types (not the prose line)
    cyc = gm.get_gem_meta("Cyclone")
    assert {"Attack", "Hit", "Melee", "Strike", "Channel"} <= set(cyc.skill_types)

    # 2. Mana Remnants + Remnant supports accepted; non-Remnant skills rejected by Remnant supports
    assert (
        gm.validate_skill_bar_legality(
            [
                gm.SkillBarEntry(
                    "Mana Remnants",
                    ("Remnant Potency", "Abundant Remnants II", "Harmonic Remnants II", "Magnetic Remnants"),
                    level=20,
                )
            ],
            char_lv=95,
            attrs=(60, 60, 180),
            total_spirit=30,
        )
        == []
    )
    # Spirit budget enforced (30 Spirit required)
    errs_mr_sp = gm.validate_skill_bar_legality(
        [gm.SkillBarEntry("Mana Remnants", ("Magnetic Remnants",), level=20)],
        char_lv=95,
        attrs=(60, 60, 180),
        total_spirit=20,
    )
    assert any("Spirit" in e for e in errs_mr_sp)
    # Non-Remnant skills (both PoE2DB-dumped and supplemental) rejected by Remnant supports
    for rem_sup in ("Remnant Potency", "Abundant Remnants II", "Harmonic Remnants II", "Magnetic Remnants"):
        for non_rem_sk, sp_budget in (("Ghost Dance", 30), ("Shroud", 0), ("Attrition", 30)):
            errs_rem = gm.validate_skill_bar_legality(
                [gm.SkillBarEntry(non_rem_sk, (rem_sup,), level=20)],
                char_lv=95,
                attrs=(120, 120, 180),
                total_spirit=sp_budget,
            )
            assert any(rem_sup in e and "not compatible" in e for e in errs_rem), (
                f"Expected {rem_sup} rejection on {non_rem_sk}, got {errs_rem}"
            )

    # 3. Blazing Critical: accepted on self-used Hit skills; rejected on Triggered & Persistent skills
    for hit_sk in ("Shroud", "Blade of Night", "Shadow Assault", "Rending Dash", "Bloodied Blade", "Sand Scour"):
        assert (
            gm.validate_skill_bar_legality(
                [gm.SkillBarEntry(hit_sk, ("Blazing Critical",), level=20)],
                char_lv=95,
                attrs=(180, 180, 180),
            )
            == []
        )
    for bad_bc_sk, sp_budget in (("Elemental Expression", 0), ("Mana Remnants", 30), ("Ghost Dance", 30)):
        errs_bc = gm.validate_skill_bar_legality(
            [gm.SkillBarEntry(bad_bc_sk, ("Blazing Critical",), level=20)],
            char_lv=95,
            attrs=(180, 180, 180),
            total_spirit=sp_budget,
        )
        assert any("Blazing Critical" in e and "not compatible" in e for e in errs_bc), (
            f"Expected Blazing Critical rejection on {bad_bc_sk}, got {errs_bc}"
        )
    errs_bc_coc = gm.validate_skill_bar_legality(
        [gm.SkillBarEntry("Cast on Critical", ("Comet", "Blazing Critical"), level=20)],
        char_lv=95,
        attrs=(180, 180, 200),
        total_spirit=100,
    )
    assert any("Blazing Critical" in e and "cannot support Triggered skills" in e for e in errs_bc_coc)

    # 4. Meginord's Pride: Melee AND Attack; excludes CanGainGlory, Triggered, Persistent; Lineage Limit: 1
    # Note: Per Priority-1 GGPK (act_str.lua:28240 & Meginords_Pride.txt), Worldcutter is Staged/Channelling
    # (NOT CanGainGlory) so it accepts Meginord's Pride, whereas Sandblast, Eclipse, and Ancestral Cry have CanGainGlory.
    for ok_mp_sk in ("Rending Dash", "Bloodied Blade", "Worldcutter"):
        assert (
            gm.validate_skill_bar_legality(
                [gm.SkillBarEntry(ok_mp_sk, ("Meginord's Pride",), level=20)],
                char_lv=95,
                attrs=(200, 180, 120),
            )
            == []
        )
    assert gm._support_matches_host_skill_types(gm.get_gem_meta("Rending Dash"), mp) is True
    assert gm._support_matches_host_skill_types(gm.get_gem_meta("Bloodied Blade"), mp) is True
    for bad_mp_sk, sp_budget in (
        ("Sandblast", 0),
        ("Eclipse", 0),
        ("Ancestral Cry", 0),
        ("Elemental Expression", 0),
        ("Ghost Dance", 30),
        ("Mana Remnants", 30),
    ):
        assert gm._support_matches_host_skill_types(gm.get_gem_meta(bad_mp_sk), mp) is False
        errs_mp = gm.validate_skill_bar_legality(
            [gm.SkillBarEntry(bad_mp_sk, ("Meginord's Pride",), level=20)],
            char_lv=95,
            attrs=(200, 180, 180),
            total_spirit=sp_budget,
        )
        assert any("Meginord's Pride" in e and "not compatible" in e for e in errs_mp), (
            f"Expected Meginord's Pride rejection on {bad_mp_sk}, got {errs_mp}"
        )
    errs_mp_dup = gm.validate_skill_bar_legality(
        [
            gm.SkillBarEntry("Rending Dash", ("Meginord's Pride",), level=20),
            gm.SkillBarEntry("Bloodied Blade", ("Meginord's Pride",), level=20),
        ],
        char_lv=95,
        attrs=(200, 180, 120),
    )
    assert any("Lineage support" in e and "Meginord's Pride" in e for e in errs_mp_dup)
    errs_mp_coc = gm.validate_skill_bar_legality(
        [gm.SkillBarEntry("Cast on Critical", ("Comet", "Meginord's Pride"), level=20)],
        char_lv=95,
        attrs=(200, 180, 200),
        total_spirit=100,
    )
    assert any("Meginord's Pride" in e and "cannot support Triggered skills" in e for e in errs_mp_coc)

    # 5. Heightened Charges: requires ConsumesCharges
    for ok_hc_sk in ("Eviscerate", "Slicing Winds"):
        assert gm._support_matches_host_skill_types(gm.get_gem_meta(ok_hc_sk), hc) is True
        assert (
            gm.validate_skill_bar_legality(
                [gm.SkillBarEntry(ok_hc_sk, ("Heightened Charges",), level=20)],
                char_lv=95,
                attrs=(200, 180, 120),
            )
            == []
        )
    for bad_hc_sk in ("Cyclone", "Shadow Assault"):
        assert gm._support_matches_host_skill_types(gm.get_gem_meta(bad_hc_sk), hc) is False
        errs_hc = gm.validate_skill_bar_legality(
            [gm.SkillBarEntry(bad_hc_sk, ("Heightened Charges",), level=20)],
            char_lv=95,
            attrs=(200, 180, 180),
        )
        assert any("Heightened Charges" in e and "not compatible" in e for e in errs_hc)

    # 6. Vampirism & Ancestral Call II: Strike / BoostedStrike family exclusivity / HasUsageCondition
    for ok_vamp_sk in ("Eviscerate", "Worldcutter"):
        assert gm._support_matches_host_skill_types(gm.get_gem_meta(ok_vamp_sk), vamp) is True
        assert (
            gm.validate_skill_bar_legality(
                [gm.SkillBarEntry(ok_vamp_sk, ("Vampirism",), level=20)],
                char_lv=95,
                attrs=(200, 180, 120),
            )
            == []
        )
    # Ancestral Call II accepted on Blade of Night & Shadow Assault, rejected on Eviscerate (HasUsageCondition)
    for ok_ac2_sk in ("Blade of Night", "Shadow Assault"):
        assert gm._support_matches_host_skill_types(gm.get_gem_meta(ok_ac2_sk), ac2) is True
        assert (
            gm.validate_skill_bar_legality(
                [gm.SkillBarEntry(ok_ac2_sk, ("Ancestral Call II",), level=20)],
                char_lv=95,
                attrs=(200, 180, 180),
            )
            == []
        )
    assert gm._support_matches_host_skill_types(gm.get_gem_meta("Eviscerate"), ac2) is False
    errs_ac2_evisc = gm.validate_skill_bar_legality(
        [gm.SkillBarEntry("Eviscerate", ("Ancestral Call II",), level=20)],
        char_lv=95,
        attrs=(200, 180, 120),
    )
    assert any("Ancestral Call II" in e and "not compatible" in e for e in errs_ac2_evisc)
    # Vampirism + Ancestral Call II share BoostedStrike family -> rejected on the same skill!
    errs_boosted_conflict = gm.validate_skill_bar_legality(
        [gm.SkillBarEntry("Blade of Night", ("Vampirism", "Ancestral Call II"), level=20)],
        char_lv=95,
        attrs=(200, 180, 180),
    )
    assert any("boostedstrike" in e and "Vampirism" in e and "Ancestral Call II" in e for e in errs_boosted_conflict)

    # 7. Ancestral Advantage (SkillConsumesParried) & Echoing Cry (Warcry, !HasUsageCondition)
    assert gm._support_matches_host_skill_types(gm.get_gem_meta("Engage"), aa) is True
    assert (
        gm.validate_skill_bar_legality(
            [gm.SkillBarEntry("Engage", ("Ancestral Advantage",), level=20)],
            char_lv=95,
            attrs=(200, 180, 120),
        )
        == []
    )
    for bad_aa_sk in ("Eviscerate", "Worldcutter", "Shroud"):
        assert gm._support_matches_host_skill_types(gm.get_gem_meta(bad_aa_sk), aa) is False
        errs_aa = gm.validate_skill_bar_legality(
            [gm.SkillBarEntry(bad_aa_sk, ("Ancestral Advantage",), level=20)],
            char_lv=95,
            attrs=(200, 180, 180),
        )
        assert any("Ancestral Advantage" in e and "not compatible" in e for e in errs_aa)

    assert gm._support_matches_host_skill_types(gm.get_gem_meta("Infernal Cry"), ec) is True
    assert (
        gm.validate_skill_bar_legality(
            [gm.SkillBarEntry("Infernal Cry", ("Echoing Cry",), level=20)],
            char_lv=95,
            attrs=(200, 180, 120),
        )
        == []
    )
    for bad_ec_sk in ("Engage", "Worldcutter", "Ancestral Cry"):
        assert gm._support_matches_host_skill_types(gm.get_gem_meta(bad_ec_sk), ec) is False
        errs_ec = gm.validate_skill_bar_legality(
            [gm.SkillBarEntry(bad_ec_sk, ("Echoing Cry",), level=20)],
            char_lv=95,
            attrs=(200, 180, 120),
        )
        assert any("Echoing Cry" in e and "not compatible" in e for e in errs_ec)

    # 8. Round-1 review regressions:
    # 8a. Mana Remnants has exact GGPK supported_by: 100% of entries resolve cleanly via get_gem_meta,
    # carry exact GGPK skill-type rules, and pass validate_skill_bar_legality, while incompatible supports are rejected.
    assert len(mr.supported_by) == 42
    _uhtred_no_req = frozenset({"uhtred's augury", "uhtred's exodus", "uhtred's omen"})
    for sup_key in sorted(mr.supported_by):
        sup_meta = gm.get_gem_meta(sup_key)
        assert sup_meta.is_support is True, f"Expected Support Gem for Mana Remnants supported_by {sup_key!r}"
        if sup_key in _uhtred_no_req:
            assert sup_meta.support_exclude_skill_types == ("SingleLevelSkill",)
        else:
            assert sup_meta.support_require_skill_types, (
                f"Expected non-empty GGPK support_require_skill_types on {sup_meta.name!r}"
            )
        assert gm._support_matches_host_skill_types(mr, sup_meta) is True, (
            f"Expected GGPK skill-type match for Mana Remnants + {sup_meta.name!r}"
        )
        errs_mr_ok = gm.validate_skill_bar_legality(
            [gm.SkillBarEntry("Mana Remnants", (sup_meta.name,), level=20)],
            char_lv=95,
            attrs=(120, 120, 180),
            total_spirit=30 + sup_meta.additional_reservation_spirit,
        )
        assert errs_mr_ok == [], f"Expected Mana Remnants + {sup_meta.name!r} legal, got {errs_mr_ok}"
    assert gm.get_gem_meta("Atziri's Communion").support_require_skill_types == ("Persistent",)
    assert gm.get_gem_meta("Atziri's Communion").support_exclude_skill_types == ("CreatesMinion",)
    assert gm.get_gem_meta("Arbiter's Reach").support_add_skill_types == ("Duration",)
    for p_buff_sup in ("Clarity I", "Vitality II", "Cannibalism I", "Herbalism II", "Precision I", "Her Declaration"):
        assert gm.get_gem_meta(p_buff_sup).support_require_skill_types == ("Persistent", "Buff", "AND")
    for bad_mr_sup in ("Rapid Attacks II", "Close Combat II", "Blazing Critical", "Breachlord's Rift"):
        errs_mr_bad = gm.validate_skill_bar_legality(
            [gm.SkillBarEntry("Mana Remnants", (bad_mr_sup,), level=20)],
            char_lv=95,
            attrs=(120, 120, 180),
            total_spirit=30,
        )
        assert any(bad_mr_sup in e and "not compatible" in e for e in errs_mr_bad), (
            f"Expected Mana Remnants to reject {bad_mr_sup}, got {errs_mr_bad}"
        )

    # 8b. Support-added skill_types propagation (CalcActiveSkill.lua:198-229):
    # Zerphi's Infamy adds CanGainGlory -> subsequent Meginord's Pride on Worldcutter is REJECTED!
    assert gm.get_gem_meta("Zerphi's Infamy").support_add_skill_types == ("CanGainGlory",)
    assert mp.support_add_skill_types == ("CanGainGlory", "SupportedByMeginordLineage")
    assert bc.support_add_skill_types == ("Duration",)
    assert ec.support_add_skill_types == ("HasUsageCondition", "SupportedByEchoingCry")
    errs_zerphi_meginord = gm.validate_skill_bar_legality(
        [gm.SkillBarEntry("Worldcutter", ("Zerphi's Infamy", "Meginord's Pride"), level=20)],
        char_lv=95,
        attrs=(200, 180, 120),
    )
    assert any("Meginord's Pride" in e and "not compatible" in e for e in errs_zerphi_meginord), (
        f"Expected Worldcutter + [Zerphi's Infamy, Meginord's Pride] rejection, got {errs_zerphi_meginord}"
    )

    # 8c. Primary Supported By section selected on multi-variant dumps (Lightning Bolt primary self-cast accepts Blazing Critical)
    lb = gm.get_gem_meta("Lightning Bolt")
    assert "blazing critical" in lb.supported_by
    assert (
        gm.validate_skill_bar_legality(
            [gm.SkillBarEntry("Lightning Bolt", ("Blazing Critical",), level=20)],
            char_lv=95,
            attrs=(60, 60, 180),
        )
        == []
    )


def test_seething_life_flask_export_uses_exact_ggpk_lines() -> None:
    """Seething prefix (`Data/ModFlask.lua:66`) grants unconditional `50% reduced Amount Recovered` + `Instant Recovery`."""
    from sebbuild_poe2.core import export_helpers as eh

    stage = {
        "class_name": "Duelist",
        "asc_name": "Master at Arms",
        "asc_id": "Duelist1",
        "archetype": "worldcutter",
        "armor_mode": "armour_bp",
        "char_lv": 95,
        "points_spent": 100,
        "point_budget": 100,
        "gear_summary": [],
        "alloc_jewel_sockets": [],
        "alloc_nodes": [],
        "asc_nodes": [],
        "travel_allocs": {},
        "weapon_set_2_nodes": [],
        "active_spirit_gems": ["Herald of Blood"],
        "heralds": ["Herald of Blood"],
        "flashy_score": 8,
        "flashy_effects": ["Blood Waves"],
        "boss_lockdown": "Heavy Stun",
        "spirit": {"used": 30, "total": 100},
        "mobility": {"walk_ms_pct": 30.0, "cyclone_ms_pct": 25.0},
        "defenses": {
            "life": 3500,
            "es": 0,
            "armour": 15000,
            "evasion": 5000,
            "static_phys_mh": 12000,
            "static_ele_mh": 18000,
            "ehp_norm": 45000,
            "res": "75/75/75/75",
        },
        "offense": {
            "std": {"eff_dps_32m": 5_000_000.0},
            "exp": {"eff_dps_32m": 3_000_000.0, "ttk_s": 10.0},
            "clear_dps": 1_500_000.0,
            "cyc_radius_m": 4.2,
            "cyc_inc_aoe": 80.0,
            "sustain_type": "Blood Magic",
            "cost_per_s": 50.0,
            "recovery_s": 300.0,
        },
    }

    xml = eh.build_pob2_xml(stage, stage, "Seething Flask Regression")
    assert "Instant Recovery on Low Life" not in xml
    assert "Seething Ultimate Life Flask" in xml
    assert "50% reduced Amount Recovered\nInstant Recovery" in xml

    guide = eh.build_solved_exile_json(stage, stage, "Seething Flask Regression", "https://poe.ninja/example")
    flask_texts = [s["additional_text"] for s in guide["inventory_slots"] if s["inventory_id"] == "Flask1"]
    assert flask_texts
    assert all("Instant Recovery on Low Life" not in t for t in flask_texts)
    assert any(
        "Seething Ultimate Life Flask" in t and "50% reduced Amount Recovered" in t and "Instant Recovery" in t
        for t in flask_texts
    )


def test_lineage_supports_bhatair_and_zarokh_limit_one() -> None:
    """All GGPK `isLineage = true` supports present in `gem_meta` (including Bhatair's Vengeance & Zarokh's Revolt) set `is_lineage=True` and enforce Limit: 1."""
    from sebbuild_poe2.core import gem_meta as gm

    bv = gm.get_gem_meta("Bhatair's Vengeance")
    zr = gm.get_gem_meta("Zarokh's Revolt")
    assert bv.is_support is True and bv.is_lineage is True
    assert zr.is_support is True and zr.is_lineage is True

    # Every GGPK isLineage=true support present in gem_meta must report is_lineage=True
    all_meta_by_norm = {gm._norm_key(k): v for k, v in gm.load_all_gem_meta().items()}
    present_ggpk_lineage = [all_meta_by_norm[nk] for nk in gm._GGPK_LINEAGE_SUPPORTS if nk in all_meta_by_norm]
    assert len(present_ggpk_lineage) >= 58
    assert all(entry.is_lineage is True for entry in present_ggpk_lineage)

    # Limit: 1 enforcement for Bhatair's Vengeance across two skills
    errs_bv = gm.validate_skill_bar_legality(
        [
            gm.SkillBarEntry("Cyclone", ("Bhatair's Vengeance",), level=20),
            gm.SkillBarEntry("Worldcutter", ("Bhatair's Vengeance",), level=20),
        ],
        char_lv=95,
        attrs=(200, 180, 120),
    )
    assert any("Lineage support" in e and "Bhatair's Vengeance" in e for e in errs_bv), (
        f"Expected Limit: 1 Lineage error for Bhatair's Vengeance, got {errs_bv}"
    )

    # Limit: 1 enforcement for Zarokh's Revolt across two skills
    errs_zr = gm.validate_skill_bar_legality(
        [
            gm.SkillBarEntry("Comet", ("Zarokh's Revolt",), level=20),
            gm.SkillBarEntry("Lightning Bolt", ("Zarokh's Revolt",), level=20),
        ],
        char_lv=95,
        attrs=(80, 80, 200),
    )
    assert any("Lineage support" in e and "Zarokh's Revolt" in e for e in errs_zr), (
        f"Expected Limit: 1 Lineage error for Zarokh's Revolt, got {errs_zr}"
    )
