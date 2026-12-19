"""Focused unit and contract tests for Monk Late/Chase two-phase fun & comfort selection."""

from __future__ import annotations

import json

import pytest

from sebbuild_poe2.core import fun_comfort as fc
from sebbuild_poe2.core import paths as P
from sebbuild_poe2.invoker import fun_comfort_select as fcs


def test_extract_dps_handles_detailed_and_compact_dicts() -> None:
    compact = {"sustained_boss_dps": 4_100_000, "clear_uncond_dps": 720_000}
    assert fcs.extract_boss_dps(compact) == 4_100_000.0
    assert fcs.extract_clear_dps(compact) == 720_000.0

    detailed = {
        "offense": {"sustained_boss_dps": 9_200_000, "clear_uncond_dps": 1_050_000},
        "bossing": {"sustained_dps": 9_200_000},
        "clearing": {"clear_dps": 1_100_000},
    }
    assert fcs.extract_boss_dps(detailed) == 9_200_000.0
    assert fcs.extract_clear_dps(detailed) == 1_100_000.0


def test_extract_fun_comfort_metrics_rejects_early_mid_and_avoids_herald_double_count() -> None:
    with pytest.raises(ValueError, match="late/chase"):
        fcs.extract_fun_comfort_metrics({}, "early")
    with pytest.raises(ValueError, match="late/chase"):
        fcs.extract_fun_comfort_metrics({}, "mid")

    fake_res = {
        "tier": "chase",
        "herald_mode": "ash",
        "clear_avg_swings_per_pack": 2.0,
        "clear_active_buttons": 2,
        "boss_active_buttons": 3,
        "clear_packs_with_herald_damage": 8,
        "clear_ash_explosions": 20,
        "clear_2x_sustained": True,
        "clear_2x_packs_with_herald_damage": 8,
        "alternate_clear_2x": {
            "mana_sustained": True,
            "packs_with_grasp_or_herald": 8,
            "packs_with_herald_damage": 8,
            "packs_cleared_frac": 1.0,
        },
        "flashiness_sources": [
            "herald_ash",
            "herald_of_chayula",
            "elemental_expression",
            "unbound_avatar",
            "unknown_fake_source",
        ],
        "use_blink": True,
        "blink_cd_s": 2.5,
        "use_blasphemy_curse": True,
        "blasphemy_curse": "elemental_weakness",
        "offense": {"sustained_boss_dps": 8_000_000, "move_speed_pct": 85.0, "shades_total": 5},
        "clearing": {"clear_dps": 1_000_000, "clear_earned_grasp_explosions_per_pack": 6.0},
        "defenses": {"pool": 7200, "phys_mh_static": 7700, "pob_default_total_ehp_est": 25200.0},
        "sustain": {"rec_ecl": 300.0, "mana_cost_ecl": 255.0, "rec_norm": 300.0, "mana_cost_norm": 240.0},
    }
    m = fcs.extract_fun_comfort_metrics(fake_res, "chase")
    assert m.herald_active_and_verified is True
    assert m.flashy_trigger_sources == ("elemental_expression", "grasp_of_darkness", "unbound_avatar")
    assert m.flashy_trigger_count == 3
    assert m.has_blink is True
    assert m.blink_cd_s == 2.5
    assert m.has_teleport_attack is True
    assert m.auto_utility_comfort is True
    assert m.net_move_speed_pct == 85.0
    assert m.clear_coverage_score == pytest.approx(0.5)
    assert m.sustain_margin_norm == pytest.approx(1.5)
    assert m.extra_shade_bonus == pytest.approx(2.0 / 3.0)
    assert m.phys_mh_headroom_ratio == pytest.approx(7700.0 / 7000.0)
    assert m.ehp_headroom_ratio == pytest.approx(25200.0 / 15750.0)


def test_extract_fun_comfort_metrics_unverified_herald_gets_zero_credit() -> None:
    fake_res = {
        "tier": "late",
        "herald_mode": "ice",
        "clear_packs_with_herald_damage": 2,
        "clear_freeze_margin_packs": 0,
        "flashiness_sources": ["herald_ice"],
        "offense": {"sustained_boss_dps": 3_000_000},
        "clearing": {"clear_dps": 500_000, "clear_earned_grasp_explosions_per_pack": 0.0},
        "defenses": {"pool": 6800, "pob_default_total_ehp_est": 13000.0},
        "sustain": {},
    }
    m = fcs.extract_fun_comfort_metrics(fake_res, "late")
    assert m.herald_active_and_verified is False
    assert m.flashy_trigger_sources == ()
    assert m.flashy_trigger_count == 0
    assert m.sustain_margin_norm == 0.0


def test_separate_75pct_boss_and_clear_floors_enforced() -> None:
    ref = fc.DamageOptimumRef(
        stage="late",
        boss_dps=4_000_000.0,
        clear_dps=800_000.0,
        boss_metric="sustained_boss_dps",
        clear_metric="clear_dps",
        threshold_frac=0.75,
    )
    bare_opt = fc.FunComfortMetrics(
        boss_dps=4_000_000.0,
        clear_dps=800_000.0,
        clear_active_buttons=2,
        boss_active_buttons=5,
        clear_coverage_score=0.5,
        herald_active_and_verified=False,
        flashy_trigger_count=0,
    )
    # Super flashy, 100% boss, but 70% clear -> MUST be rejected.
    bad_clear = fc.FunComfortMetrics(
        boss_dps=4_000_000.0,
        clear_dps=560_000.0,
        clear_active_buttons=1,
        boss_active_buttons=2,
        clear_coverage_score=1.5,
        herald_active_and_verified=True,
        flashy_trigger_count=4,
        has_blink=True,
        blink_cd_s=2.0,
        has_teleport_attack=True,
        net_move_speed_pct=120.0,
        auto_utility_comfort=True,
    )
    # 80% boss, 80% clear, Blink + Blasphemy + Herald + visuals + comfort (>= 5/7) -> MUST beat bare_opt.
    comfort_win = fc.FunComfortMetrics(
        boss_dps=3_200_000.0,
        clear_dps=640_000.0,
        clear_active_buttons=2,
        boss_active_buttons=3,
        clear_coverage_score=1.0,
        herald_active_and_verified=True,
        flashy_trigger_count=2,
        flashy_trigger_sources=("elemental_expression", "grasp_of_darkness"),
        has_blink=True,
        blink_cd_s=3.0,
        has_teleport_attack=True,
        net_move_speed_pct=25.0,
        ehp_headroom_ratio=1.10,
        phys_mh_headroom_ratio=1.05,
        sustain_margin_norm=0.60,
        auto_utility_comfort=True,
    )
    picked = fc.select_fun_comfort_winner(
        [("bare", True, bare_opt), ("bad_clear", True, bad_clear), ("comfort", True, comfort_win)],
        ref,
    )
    assert picked is not None
    assert picked[0] == "comfort"
    assert picked[1]["boss_ratio"] >= 0.75
    assert picked[1]["clear_ratio"] >= 0.75


def test_saved_invoker_results_have_fun_comfort_evidence_and_no_megalomaniac() -> None:
    doc = json.loads(P.INVOKER_RESULTS_JSON.read_text(encoding="utf-8"))
    nested = doc["v8_2_nested"]
    se = nested["search_evidence"]

    for tier in ("early", "mid", "late", "chase"):
        rec = nested[tier]
        assert rec.get("ascendancy") in fcs.MONK_ASCENDANCIES, (
            f"{tier} missing valid ascendancy: {rec.get('ascendancy')}"
        )
        for jw in rec.get("jewel_loadout") or ():
            assert "megalomaniac" not in json.dumps(jw).lower(), f"{tier} contains Megalomaniac jewel"

    for tier in ("late", "chase"):
        ev = se[tier]
        ref = ev["damage_optimum_ref"]
        bd = ev["fun_comfort_breakdown"]
        ru = ev["fun_comfort_runner_ups"]
        assert ref["stage"] == tier
        assert ref["boss_metric"] == "sustained_boss_dps"
        assert ref["clear_metric"] == "clear_dps"
        assert ref["threshold_frac"] == pytest.approx(0.75)
        assert ref["boss_dps"] > 0 and ref["clear_dps"] > 0
        assert "ascendancy_coverage" in ref
        for asc in fcs.MONK_ASCENDANCIES:
            cov = ref["ascendancy_coverage"][asc]
            assert cov["attempted"] == cov["accepted"] + cov["rejected"]
        assert bd["passes_floor"] is True
        assert bd["boss_ratio"] >= 0.75
        assert bd["clear_ratio"] >= 0.75
        assert "best_per_ascendancy" in ru and "best_damage_first" in ru and "top_fun_comfort" in ru


def test_pick_diverse_seeds_reserves_slot_per_ascendancy() -> None:
    def _row(sig: str, asc: str, score: float, boss: float, clr: float) -> dict:
        return {
            "sig": sig,
            "ascendancy": asc,
            "score": score,
            "metrics": fc.FunComfortMetrics(
                boss_dps=boss,
                clear_dps=clr,
                clear_active_buttons=2,
                boss_active_buttons=4,
                clear_coverage_score=0.5,
                herald_active_and_verified=False,
                flashy_trigger_count=0,
            ),
        }

    # 6 dominant Invokers + 2 Chayulas + 1 lower-ranked Martial Artist; cap=5 must still include Martial Artist!
    rows = [
        *(_row(f"inv_{i}", "invoker", 600 - i, 10_000_000 - i * 1000, 2_000_000 - i * 1000) for i in range(6)),
        _row("cha_0", "acolyte_of_chayula", 500, 6_000_000, 1_500_000),
        _row("cha_1", "acolyte_of_chayula", 490, 5_900_000, 1_400_000),
        _row("mar_0", "martial_artist", 400, 4_000_000, 900_000),
    ]
    picked = fcs._pick_diverse_seeds(rows, max_seeds=5)
    assert len(picked) == 5
    picked_ascs = {r["ascendancy"] for r in picked}
    assert picked_ascs == set(fcs.MONK_ASCENDANCIES)


def test_search_profile_fast_and_full_contract() -> None:
    from sebbuild_poe2.invoker import passive_search as ps

    name_f, sp_f = ps.resolve_search_profile("fast")
    name_u, sp_u = ps.resolve_search_profile("full")
    assert name_f == "fast" and name_u == "full"
    assert sp_f["ice_selection_trials"] == 100 and sp_u["ice_selection_trials"] == 300
    assert sp_f["refine_trees_limit"] == 8 and sp_u["refine_trees_limit"] == 24
    assert sp_f["phase_b_max_rounds"] == 2 and sp_u["phase_b_max_rounds"] == 4
    assert sp_f["freeze_prescreen_overall"] == 6 and sp_u["freeze_prescreen_overall"] == 0
    assert sp_f["asc_prescreen_overall"] == 12 and sp_u["asc_prescreen_overall"] == 0
    assert sp_u["polish_recombinations"] == 1400 and sp_u["polish_start_limit"] == 160
    with pytest.raises(ValueError, match="Unknown search_profile"):
        ps.resolve_search_profile("invalid_profile")
