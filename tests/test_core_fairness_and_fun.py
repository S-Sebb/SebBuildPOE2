"""Focused regression tests for core fairness fixes and the fun & comfort selection contract."""

from __future__ import annotations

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


def test_fun_comfort_score_components_and_bounds() -> None:
    ref = fc.DamageOptimumRef("late", 1000.0, 1000.0, "boss", "clear", threshold_frac=0.75)

    # At exact floor, zero bonuses, 1 clear button, 2 boss buttons, coverage 1.0
    bd = fc.compute_fun_comfort_score(_base_metrics(750.0, 750.0), ref)
    assert bd["passes_floor"] == 1.0
    assert bd["dps_tiebreak"] == pytest.approx(0.0)
    assert bd["mobility_blink"] == pytest.approx(0.0)
    assert bd["clear_feel"] == pytest.approx(14.0 + 12.0)
    assert bd["flashy_triggers"] == pytest.approx(0.0)
    assert bd["comfort_buttons"] == pytest.approx(10.0)
    assert bd["comfort_defense"] == pytest.approx(0.0)
    assert bd["comfort_sustain"] == pytest.approx(0.0)
    assert bd["total"] == pytest.approx(36.0)

    # Clamping & diminishing returns
    stacked = fc.compute_fun_comfort_score(
        _base_metrics(
            1000.0,
            1000.0,
            clear_active_buttons=5,
            boss_active_buttons=10,
            clear_coverage_score=9.0,  # clamped to 1.5 -> 18.0
            herald_active_and_verified=True,  # +10
            flashy_trigger_count=99,  # capped at 5 -> 7+6+5+4+3 = 25
            extra_shade_bonus=5.0,  # clamped to 1.0 -> +4
            has_blink=True,
            blink_cd_s=0.1,  # clamped to 1.0s -> 3.5/1 - 1 = 2.5 -> min(2.0, 2.5) = 2.0 -> 18 * 1.3 = 23.4
            has_teleport_attack=True,  # +6
            net_move_speed_pct=-30.0,  # -20
            ehp_headroom_ratio=2.0,  # 18 * ln(2)
            phys_mh_headroom_ratio=2.0,  # 10 * ln(2)
            sustain_margin_norm=4.0,  # clamped to 1.5 -> 18.0
            auto_utility_comfort=True,  # +5
        ),
        ref,
    )
    assert stacked["mobility_blink"] == pytest.approx(23.4 + 6.0 - 20.0)
    assert stacked["clear_feel"] == pytest.approx(0.0 + 18.0)
    assert stacked["flashy_triggers"] == pytest.approx(10.0 + 25.0 + 4.0)
    assert stacked["comfort_buttons"] == pytest.approx(0.0 + 5.0)
    assert stacked["comfort_defense"] == pytest.approx(28.0 * math.log(2.0))
    assert stacked["comfort_sustain"] == pytest.approx(18.0)
    assert stacked["dps_tiebreak"] == pytest.approx(12.0 * math.log(1.0 / 0.75))
    assert stacked["total"] == pytest.approx(
        sum(
            stacked[k]
            for k in (
                "mobility_blink",
                "clear_feel",
                "flashy_triggers",
                "comfort_buttons",
                "comfort_defense",
                "comfort_sustain",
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
        ),
        ref,
    )
    assert weird["passes_floor"] == 0.0
    assert all(math.isfinite(val) for val in weird.values())


def test_select_fun_comfort_winner_and_tiebreak() -> None:
    ref = fc.DamageOptimumRef("late", 1000.0, 1000.0, "boss", "clear", threshold_frac=0.75)

    # Glass cannon (100% DPS, no comfort) vs comfy (80% DPS, Blink + Herald + auto utility)
    glass = _base_metrics(1000.0, 1000.0, clear_active_buttons=4, boss_active_buttons=6)
    comfy = _base_metrics(800.0, 800.0, has_blink=True, herald_active_and_verified=True, auto_utility_comfort=True)
    illegal = _base_metrics(1200.0, 1200.0, has_blink=True, herald_active_and_verified=True, flashy_trigger_count=5)
    too_weak = _base_metrics(740.0, 1200.0, has_blink=True, herald_active_and_verified=True, flashy_trigger_count=5)

    assert fc.select_fun_comfort_winner([("illegal", False, illegal), ("weak", True, too_weak)], ref) is None

    winner = fc.select_fun_comfort_winner(
        [
            ("illegal", False, illegal),
            ("weak", True, too_weak),
            ("glass", True, glass),
            ("comfy", True, comfy),
        ],
        ref,
    )
    assert winner is not None
    assert winner[0] == "comfy"
    assert winner[1]["passes_floor"] == 1.0
    assert fc.rank_fun_comfort_key(True, comfy, ref) > fc.rank_fun_comfort_key(True, glass, ref)

    # Exact tie keeps earliest candidate deterministically
    tie_a = _base_metrics(800.0, 800.0)
    tie_b = _base_metrics(800.0, 800.0)
    tied = fc.select_fun_comfort_winner([("first", True, tie_a), ("second", True, tie_b)], ref)
    assert tied is not None and tied[0] == "first"
