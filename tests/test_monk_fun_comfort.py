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
    assert m.flashy_trigger_sources == ("elemental_expression", "grasp_of_darkness")
    assert m.flashy_trigger_count == 2
    assert "unbound_avatar" not in m.verified_flashy_visual_sources
    assert "unbound_avatar" not in m.verified_auto_trigger_sources
    assert "unbound_avatar" not in m.verified_other_fun_sources
    assert m.has_blink is True
    assert m.blink_cd_s == 2.5
    assert m.has_teleport_attack is False  # Not hardcoded True when has_active_teleport_attack is absent/False!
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
            assert cov["attempted"] == cov["accepted"] + cov["rejected"] > 0
        metrics = fcs.extract_fun_comfort_metrics(nested[tier], tier)
        assert metrics.boss_dps >= 0.75 * ref["boss_dps"]
        assert metrics.clear_dps >= 0.75 * ref["clear_dps"]
        assert bd["criteria"] == fc.evaluate_fun_criteria(metrics)
        assert bd["criteria_met_count"] == sum(bd["criteria"].values()) >= 5
        assert bd["verified_flashy_visual_sources"] == list(fc.resolve_visual_sources(metrics))
        assert bd["verified_auto_trigger_sources"] == list(fc.resolve_auto_trigger_sources(metrics))
        assert bd["verified_other_fun_sources"] == list(fc.resolve_other_fun_sources(metrics))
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


def test_invisible_buffs_get_zero_bce_credit_and_teleport_not_hardcoded() -> None:
    """Unbound Avatar, Into the Breach, Archon of Chayula, Hollow Focus, and Mageblood MUST get ZERO B/C/E credit."""
    for invisible in ("unbound_avatar", "into_the_breach", "archon_of_chayula", "hollow_focus", "mageblood"):
        assert invisible not in fcs.NON_HERALD_FLASHY_SOURCES

    fake_invisible = {
        "tier": "chase",
        "herald_mode": "none",
        "clear_avg_swings_per_pack": 2.0,
        "clear_active_buttons": 2,
        "boss_active_buttons": 3,
        "mageblood_preset": "chase_2charm",
        "belt_mode": "default",
        "flashiness_sources": [
            "unbound_avatar",
            "into_the_breach",
            "archon_of_chayula",
            "hollow_focus",
            "mageblood",
        ],
        "has_active_teleport_attack": False,
        "offense": {"sustained_boss_dps": 8_000_000, "move_speed_pct": 35.0, "shades_total": 4},
        "clearing": {"clear_dps": 1_000_000, "clear_earned_grasp_explosions_per_pack": 0.0},
        "defenses": {"pool": 7200, "phys_mh_static": 7700, "pob_default_total_ehp_est": 25200.0},
        "sustain": {"rec_ecl": 300.0, "mana_cost_ecl": 255.0, "rec_norm": 300.0, "mana_cost_norm": 240.0},
    }
    m = fcs.extract_fun_comfort_metrics(fake_invisible, "chase")
    assert m.verified_flashy_visual_sources == ()
    assert m.verified_auto_trigger_sources == ()
    assert m.verified_other_fun_sources == ()
    assert m.has_teleport_attack is False
    ev = fc.evaluate_fun_criteria(m)
    assert ev["B"] is False
    assert ev["C"] is False
    assert ev["E"] is False


def test_late_blink_and_herald_variant_generation_fixes() -> None:
    """Late Blink variants must also try dropping Blasphemy, and Herald swaps must restore Magnified Area II."""
    seed = {
        "ascendancy": "invoker",
        "asc_nodes": ["23587", "52448", "8143", "63713"],
        "herald_mode": "none",
        "use_blink": False,
        "use_blasphemy_curse": True,
        "blasphemy_curse": "elemental_weakness",
        "utility_supports": {"herald_supports": []},
        "supports_list": ["Efficiency II", "Close Combat II", "Elemental Armament II", "Crescendo II", "Ice Bite II"],
    }
    variants = dict(fcs._generate_comfort_variants("late", seed, "seed0"))

    # 1. Blink variant exists with use_blasphemy_curse=False so Blink doesn't silently force dropping Conflux/Herald
    blink_no_blas = [
        v for v in variants.values() if v.get("use_blink") is True and v.get("use_blasphemy_curse") is False
    ]
    assert len(blink_no_blas) >= 1

    # 2. Switching herald_mode from "none" -> "ice"/"ash"/"thunder"/"blood" restores ["Magnified Area II"]
    for hm in ("ice", "ash", "thunder", "blood"):
        patched = fcs._apply_patch(seed, {"herald_mode": hm})
        assert patched["utility_supports"]["herald_supports"] == ["Magnified Area II"]


def test_7criterion_canonical_tokens_and_breakdown_persistence() -> None:
    """Verify canonical B/C/E token extraction, Temporalis fast-CD guard, and persisted criteria breakdown."""
    fake_chase = {
        "tier": "chase",
        "herald_mode": "ice",
        "clear_avg_swings_per_pack": 1.6,
        "clear_active_buttons": 2,
        "boss_active_buttons": 3,
        "clear_packs_with_herald_damage": 8,
        "clear_damaging_ice_explosions": 20,
        "clear_freeze_margin_packs": 8,
        "clear_2x_sustained": True,
        "clear_2x_packs_with_herald_damage": 8,
        "freeze_profile": {
            "ambush": {
                "buildup_at_lethal_damage": 1.3,
                "hp3_threshold3": 1.2,
                "weak_crit_buildup_at_double_threshold": 1.2,
            }
        },
        "freeze_stress": {
            "hp1_threshold1": {"sustained": True, "packs_with_non_rare_shatter": 8},
            "hp1_threshold2": {"sustained": True, "packs_with_non_rare_shatter": 8},
            "hp2_threshold2": {
                "sustained": True,
                "packs_with_non_rare_shatter": 8,
                "packs_with_herald_damage": 8,
                "damaging_ice_explosions": 20,
            },
        },
        "flashiness_sources": [
            "herald_ice",
            "elemental_expression",
            "grasp_of_darkness",
            "coea_comet",
            "batwing_brume",
            "legacy_of_trampletoe",
            "volatile_shades",
            "nightwalker_8shades",
        ],
        "has_active_teleport_attack": True,
        "attack_travel_distance_m": 7.8,
        "use_belmunds_bane": True,
        "belt_mode": "headhunter",
        "body_mode": "temporalis",
        "boots_mode": "nightwalker",
        "use_blink": True,
        "blink_cd_s": 1.0,
        "blink_dist_m": 4.9,
        "sustained_map_ms_pct": 65.0,
        "periodic_buff_buttons": 0,
        "clear_effective_radius_m": 3.4,
        "monk_open_diag": {
            "meta_trigger_mode": "coea_comet",
            "meta_comet_triggers_s": 0.9,
            "meta_comet_boss_dps": 800_000.0,
            "meta_comet_boss_share_pct": 6.67,
            "meta_comet_clear_procs": 6.0,
            "meta_comet_clear_share_pct": 8.0,
            "batwing_brume_active": True,
            "batwing_brume_cd_s": 2.5,
            "temporalis_active": True,
            "temporalis_cd_reduction_s": 1.5,
            "headhunter_active": True,
            "trampletoe_procs": 4,
            "volatile_shades_procs": 3,
            "frozen_spite_procs": 5,
            "choir_lightning_dps": 120_000.0,
            "everlasting_gaze_moonbeams_dps": 80_000.0,
        },
        "offense": {"sustained_boss_dps": 12_000_000, "move_speed_pct": 40.0, "shades_total": 8},
        "clearing": {"clear_dps": 1_500_000, "clear_earned_grasp_explosions_per_pack": 6.0},
        "defenses": {"pool": 7500, "phys_mh_static": 8000, "pob_default_total_ehp_est": 25000.0},
        "sustain": {"rec_ecl": 320.0, "mana_cost_ecl": 240.0, "rec_norm": 320.0, "mana_cost_norm": 220.0},
    }
    m = fcs.extract_fun_comfort_metrics(fake_chase, "chase")
    assert set(m.verified_flashy_visual_sources) <= fc.ALLOWED_VISUAL_SOURCES
    assert set(m.verified_auto_trigger_sources) <= fc.ALLOWED_AUTO_TRIGGER_SOURCES
    assert set(m.verified_other_fun_sources) <= fc.ALLOWED_OTHER_FUN_SOURCES
    assert "headhunter" in m.verified_other_fun_sources
    assert "temporalis_fast_cd" in m.verified_other_fun_sources
    assert "batwing_brume" in m.verified_other_fun_sources
    assert "nightwalker_8shades" in m.verified_other_fun_sources
    assert "coea_comet" in m.verified_auto_trigger_sources
    assert m.has_teleport_attack is True
    assert m.has_fast_travel_skill is True
    assert m.travel_skill_distance_m == pytest.approx(12.0)

    ref = fc.DamageOptimumRef(
        stage="chase",
        boss_dps=12_000_000.0,
        clear_dps=1_500_000.0,
        boss_metric="sustained_boss_dps",
        clear_metric="clear_dps",
        threshold_frac=0.75,
    )
    fmt = fcs.format_breakdown_for_json(m, ref)
    assert fmt["criteria_met_count"] >= 5
    assert set(fmt["criteria"].keys()) == {"A", "B", "C", "D", "E", "F", "G"}
    assert fmt["verified_flashy_visual_sources"] == list(m.verified_flashy_visual_sources)
    assert fmt["verified_auto_trigger_sources"] == list(m.verified_auto_trigger_sources)
    assert fmt["verified_other_fun_sources"] == list(m.verified_other_fun_sources)


def test_ranked_recs_filters_out_sub5_candidates_and_everlasting_gaze_gets_zero_auto_credit() -> None:
    """PR #62 review fixes #1 & #5: _ranked_recs excludes <5/7 builds and manual Blessing of Lunaris gets 0 Criterion C credit."""
    # 1. Manual Blessing of Lunaris (The Everlasting Gaze) gets ZERO Criterion C auto-trigger credit
    eg_res = {
        "tier": "late",
        "herald_mode": "none",
        "clear_avg_swings_per_pack": 2.0,
        "clear_active_buttons": 2,
        "boss_active_buttons": 4,
        "periodic_buff_buttons": 1,
        "everlasting_moonbeams_active": True,
        "flashiness_sources": ["everlasting_gaze_moonbeams"],
        "offense": {"sustained_boss_dps": 4_000_000, "move_speed_pct": 35.0, "shades_total": 4},
        "clearing": {"clear_dps": 600_000, "clear_earned_grasp_explosions_per_pack": 0.0},
        "defenses": {"pool": 6800, "phys_mh_static": 7000, "pob_default_total_ehp_est": 18000.0},
        "sustain": {"rec_ecl": 250.0, "mana_cost_ecl": 200.0, "rec_norm": 250.0, "mana_cost_norm": 200.0},
    }
    m_eg = fcs.extract_fun_comfort_metrics(eg_res, "late")
    assert "everlasting_gaze_moonbeams" not in m_eg.verified_auto_trigger_sources
    assert fc.evaluate_fun_criteria(m_eg)["C"] is False

    # 2. _ranked_recs in select_tier_fun_comfort MUST exclude any candidate with < 5/7 criteria (even if legal!)
    from unittest import mock

    from sebbuild_poe2.invoker import optimizer as inv_opt
    from sebbuild_poe2.invoker import sim as v7sim

    doc = json.loads(P.INVOKER_RESULTS_JSON.read_text(encoding="utf-8"))["v8_2_nested"]
    seed = doc["chase"]
    # Build a real legal <5/7 Chase candidate (drop Herald of the Dreamer, Belmund's Bane, and Legacy of Trampletoe)
    # so the filter is exercised on genuine simulator outputs without running a 6-CPU-minute full Chase sweep.
    cha_no_hoc = next(
        a
        for a in v7sim.enumerate_chayula_ascendancies()
        if not a["asc_overrides"].get("chayula_herald_of_dreamer")
        and a["asc_overrides"].get("chayula_archon")
        and a["asc_overrides"].get("chayula_lucid_dreaming")
        and a["asc_overrides"].get("chayula_waking_dream")
    )
    sub5_cand = fcs._apply_patch(
        seed,
        {
            "asc_nodes": list(cha_no_hoc["asc_nodes"]),
            "asc_overrides": dict(cha_no_hoc["asc_overrides"]),
            "ascendancy_key": cha_no_hoc["key"],
            "use_belmunds_bane": False,
            "boots_mode": "rare",
        },
    )
    sub5_sig = inv_opt._endgame_loadout_dedup_key(sub5_cand, "chase")
    # Stub only the heavy outer sweep/ascent candidate generators; keep _eval_batch, _build_ref,
    # extract_fun_comfort_metrics, select_fun_comfort_winner, and _ranked_recs 100% real (workers=1, ~1.4s).
    with (
        mock.patch.object(fcs, "_ensure_all_three_ascendancy_bases", return_value=[]),
        mock.patch.object(fcs, "_generate_damage_sweep_variants", return_value=[]),
        mock.patch.object(fcs, "_generate_comfort_variants", return_value=[]),
        mock.patch.object(fcs, "_generate_unique_gear_repair_tasks", return_value=[]),
        mock.patch.object(fcs, "_joint_coordinate_ascent", return_value=[]),
    ):
        _w, ev = fcs.select_tier_fun_comfort(
            "chase", seed, pool_recs=(sub5_cand,), incumbent_rec=seed, workers=1, run_global_tree_opt=False
        )
    ref_d = ev["damage_optimum_ref"]
    assert ref_d["total_legal_candidates_evaluated"] > ref_d["qualifying_candidates_count"]
    assert ev["fun_comfort_breakdown"]["passes_floor"] is True
    assert ev["fun_comfort_breakdown"]["passes_fun_gate"] is True
    assert ev["fun_comfort_breakdown"]["criteria_met_count"] >= fc.MIN_FUN_CRITERIA_MET
    for ru in ev["fun_comfort_runner_ups"]["top_fun_comfort"]:
        assert ru["passes_floor"] is True
        assert ru["passes_fun_gate"] is True
        assert ru["criteria_met_count"] >= fc.MIN_FUN_CRITERIA_MET
    assert len(ev["_ranked_recs"]) <= ref_d["qualifying_candidates_count"]
    ranked_sigs = {inv_opt._endgame_loadout_dedup_key(r, "chase") for r in ev["_ranked_recs"]}
    assert sub5_sig not in ranked_sigs


def test_lineage_oisin_breachlord_blackflame_rules_and_honest_pricing() -> None:
    """Lineage Limit: 1, support family exclusivity, Blackflame/Withering Disintegration exclusion, and never-0D Late pricing."""
    import copy

    from sebbuild_poe2.invoker import budget as inv_bud
    from sebbuild_poe2.invoker import items as inv_items
    from sebbuild_poe2.invoker import optimizer as inv_opt
    from sebbuild_poe2.invoker import sim as v7sim

    doc = json.loads(P.INVOKER_RESULTS_JSON.read_text(encoding="utf-8"))["v8_2_nested"]
    base_chase = copy.deepcopy(doc["chase"])

    # 1. Honest market pricing:
    # - Breachlord's Rift IS in economy_snapshot_2026_12_18.json (3.82 Div) -> legal on Late & Chase, NEVER 0D.
    # - Blackflame IS in special_variant_market_2026-12-16.json (~0.1132 Div) -> legal on Late & Chase, NEVER 0D.
    # - Oisin's Oath is ABSENT from economy_snapshot_2026_12_18.json -> Chase-only, NEVER 0D on Late!
    lineage_prices = inv_bud._lineage_support_prices()
    assert "Breachlord's Rift" in lineage_prices
    assert lineage_prices["Breachlord's Rift"][0] > 1.0
    assert "Oisin's Oath" not in lineage_prices
    assert "Blackflame" in inv_bud._flat_verified_prices()
    assert inv_bud._flat_verified_prices()["Blackflame"][0] > 0.05

    # Oisin's Oath MUST be rejected on Late by build_sa_support_profile & build_bon_support_profile.
    with pytest.raises(ValueError, match="not legal in tier 'late'"):
        v7sim.build_sa_support_profile(
            ("Oisin's Oath", "Elemental Armament II", "Close Combat II", "Concentrated Area", "Overabundance II"),
            tier="late",
        )
    with pytest.raises(ValueError, match="not legal in tier 'late'"):
        v7sim.build_bon_support_profile(
            ("Magnified Area II", "Elemental Armament II", "Oisin's Oath", "Close Combat II", "Rapid Attacks II"),
            tier="late",
        )

    # Even if forced directly into budget.audit_stage_whole_build_budget on Late, an un-snapshotted Lineage support
    # MUST be marked unpriced (fails Late <= 25D gate) and NEVER priced at 0.0D or 0.001D!
    late_items_base = inv_items.build_v7_dagger_loadout("late")
    sa_oisin_late = [
        "Oisin's Oath",
        "Elemental Armament II",
        "Close Combat II",
        "Concentrated Area",
        "Overabundance II",
    ]
    aud_oisin = inv_bud.audit_stage_whole_build_budget(
        "late",
        items=late_items_base,
        jewels=(),
        sbar=[("Shadow Assault", sa_oisin_late, "")],
        skill_levels={"Shadow Assault": 20},
        skill_qualities={"Shadow Assault": 20},
        amulet_anoint=None,
        use_lavianga=False,
    )
    assert aud_oisin["passes_whole_build_budget_gate"] is False
    assert any(
        u["category"] == "gem_lineage_support" and "Oisin's Oath" in u["name"] and u["shopping_ceiling_div"] is None
        for u in aud_oisin["unknown_items"]
    )
    assert not any("Oisin's Oath" in v["name"] for v in aud_oisin["verified_items"])

    # Breachlord's Rift and Blackflame on Late ARE priced at their verified snapshot prices (never 0D).
    late_items_bf = inv_items.build_v7_dagger_loadout("late", ring_blackflame=True)
    sa_br_late = ["Efficiency II", "Breachlord's Rift", "Ice Bite II", "Concentrated Area", "Overabundance II"]
    aud_br_bf = inv_bud.audit_stage_whole_build_budget(
        "late",
        items=late_items_bf,
        jewels=(),
        sbar=[("Shadow Assault", sa_br_late, "")],
        skill_levels={"Shadow Assault": 20},
        skill_qualities={"Shadow Assault": 20},
        amulet_anoint=None,
        use_lavianga=False,
    )
    br_rows = [v for v in aud_br_bf["verified_items"] if "Breachlord's Rift" in v["name"]]
    assert len(br_rows) == 1
    assert br_rows[0]["total_div"] == pytest.approx(lineage_prices["Breachlord's Rift"][0])
    bf_rows = [v for v in aud_br_bf["verified_items"] if "Blackflame" in v["name"]]
    assert len(bf_rows) == 1
    assert bf_rows[0]["total_div"] == pytest.approx(inv_bud._flat_verified_prices()["Blackflame"][0])

    # 2. Cross-skill Lineage Limit: 1 enforcement:
    # Socketing Oisin's Oath (or Breachlord's Rift) on BOTH Shadow Assault and Blade of Night MUST return None!
    sa_dup_o = ["Oisin's Oath", "Elemental Armament II", "Close Combat II", "Concentrated Area", "Overabundance II"]
    bon_dup_o = ["Magnified Area II", "Elemental Armament II", "Oisin's Oath", "Close Combat II", "Rapid Attacks II"]
    dup_oisin = {
        **base_chase,
        "clear_skill_mode": "blade_of_night",
        "supports_list": list(sa_dup_o),
        "sa_supports_override": list(sa_dup_o),
        "bon_supports": list(bon_dup_o),
        "bon_supports_override": list(bon_dup_o),
    }
    assert inv_opt._eval_endgame_record_on_tmap(dup_oisin, "chase", None, detailed=True, skip_diagnostics=True) is None

    sa_dup_br = ["Efficiency II", "Breachlord's Rift", "Ice Bite II", "Concentrated Area", "Overabundance II"]
    bon_dup_br = [
        "Magnified Area II",
        "Breachlord's Rift",
        "Elemental Armament II",
        "Close Combat II",
        "Rapid Attacks II",
    ]
    dup_br = {
        **base_chase,
        "clear_skill_mode": "blade_of_night",
        "supports_list": list(sa_dup_br),
        "sa_supports_override": list(sa_dup_br),
        "bon_supports": list(bon_dup_br),
        "bon_supports_override": list(bon_dup_br),
    }
    assert inv_opt._eval_endgame_record_on_tmap(dup_br, "chase", None, detailed=True, skip_diagnostics=True) is None

    # 3. Strict mutual exclusion: Blackflame + Withering Disintegration (59451) MUST return None!
    wd_nodes = list(dict.fromkeys([*base_chase["nodes"], "59451"]))
    bf_with_wd = {
        **base_chase,
        "nodes": wd_nodes,
        "jewel_base_nodes": list(wd_nodes),
        "ring_blackflame": True,
        "ring_original_sin": False,
        "ring_polcirkeln": False,
    }
    assert inv_opt._eval_endgame_record_on_tmap(bf_with_wd, "chase", None, detailed=True, skip_diagnostics=True) is None

    # 4. Ring2 mutual exclusion & real Ring2 opportunity cost in sim._get_v7_gear:
    with pytest.raises(ValueError, match="Cannot equip multiple unique Ring2"):
        inv_items.build_v7_dagger_loadout("chase", ring_blackflame=True, ring_original_sin=True)
    with pytest.raises(ValueError, match="Cannot equip multiple unique Ring2"):
        inv_items.build_v7_dagger_loadout("chase", ring_blackflame=True, ring_polcirkeln=True)
    g_rare = v7sim._get_v7_gear("late", "sorrowshroud", "rare_tiara", "triple_ele", include_jewels=False)
    g_bf = v7sim._get_v7_gear(
        "late", "sorrowshroud", "rare_tiara", "triple_ele", include_jewels=False, ring_blackflame=True
    )
    assert g_bf["g"]["flat_life"] < g_rare["g"]["flat_life"]
    assert g_bf["g"]["mreg"] < g_rare["g"]["mreg"]
    assert g_bf["g"]["cold_res"] < g_rare["g"]["cold_res"]
    assert g_bf["g"]["chaos_res"] < g_rare["g"]["chaos_res"]
    assert g_bf["g"]["glob_phys"][0] < g_rare["g"]["glob_phys"][0]
    assert g_bf["g"]["blackflame"] == 1.0
    assert g_bf["g"]["ignite_mag_inc"] == 90.0
    assert g_bf["g"]["reduced_ignite_dur"] == 68.0


def test_canonical_3layout_swings_no_dead_campaign_skills_full_respec_audit_and_9slot_cap() -> None:
    """Verify P0 #1 canonical 3-layout swings, P1 #1/#2 zero dead campaign skills, P1 #4 9-slot & full respec audit."""
    from sebbuild_poe2.invoker import optimizer as inv_opt

    doc = json.loads(P.INVOKER_RESULTS_JSON.read_text(encoding="utf-8"))
    v8 = doc["v8_2_nested"]

    # 1. Canonical 3-layout (45/25/30) swings_per_pack unified across top-level & clearing dict + no stale 70/30 text
    for tk in ("late", "chase"):
        r = inv_opt._eval_endgame_record_on_tmap(
            v8[tk], tk, travel_map=v8["settled_endgame_travel_maps"][tk], detailed=True
        )
        assert r is not None
        assert r["clear_avg_swings_per_pack"] == r["clearing"]["clear_swings_per_pack"]
        assump = r["clearing"]["mapping_score_assumptions"]
        assert "0.45 * standard" in assump["clear_dps_layout_weights"]
        assert "0.25 * spread" in assump["clear_dps_layout_weights"]
        assert "0.30 * scattered" in assump["clear_dps_layout_weights"]
        assert "0.70" not in assump["clear_dps_layout_weights"]
        assert "0.70" not in assump["score_formula"]
        assert int(r["skill_gem_slots_used"]) <= 9
        # Hard acceptance rejects >9 Skill Gem Slots!
        fake_10 = dict(r, skill_gem_slots_used=10)
        assert inv_opt.passes_hard_acceptance(fake_10, tk) is False

    # 2. Zero dead campaign optional skills (no 0-cast Act 4 Blade Vortex or dead campaign Eclipse)
    for act_i in range(1, 7):
        sm = v8["campaign_stage_meta"][str(act_i)]
        paid = sm.get("paid_casts") or {}
        if sm.get("use_blade_vortex"):
            assert int(paid.get("blade_vortex", 0)) + int(paid.get("blade_vortex_clear", 0)) > 0, (
                f"Act {act_i} has dead 0-cast Blade Vortex"
            )
        if sm.get("has_eclipse"):
            assert int(paid.get("eclipse", 0)) > 0 and sm.get("use_grim_bargain"), (
                f"Act {act_i} has dead campaign Eclipse without Grim Bargain"
            )

    # 3. Full _transition_respec_audit records all 4 endgame transitions through Late & Chase
    audit = v8.get("_transition_respec_audit") or {}
    for key in ("act6_to_early", "early_to_mid", "mid_to_late", "late_to_chase"):
        assert key in audit and isinstance(audit[key].get("total"), int), f"Missing transition audit key {key!r}"
        assert int(audit[key]["reg_removed"]) >= 0 and int(audit[key]["travel_flips"]) >= 0


def test_mana_remnants_public_tech_efficiency_elimination_and_public_benchmark() -> None:
    """Verify Efficiency II elimination on SA/utilities, Mana Remnants 3-support export, Blazing Critical, and public comparison."""
    from sebbuild_poe2.invoker import builder as inv_b

    doc = json.loads(P.INVOKER_RESULTS_JSON.read_text(encoding="utf-8"))
    v8 = doc["v8_2_nested"]

    # 1. Zero Efficiency I/II on Shadow Assault across ALL 4 endgame tiers (Early, Mid, Late, Chase)
    for tk, st_num in (("early", 7), ("mid", 8), ("late", 9), ("chase", 10)):
        rec = v8[tk]
        sbar = inv_b.stage_skill_bar(st_num, rec)
        sa_sups = next(list(sups) for sk, sups, _ in sbar if sk == "Shadow Assault")
        assert "Efficiency I" not in sa_sups and "Efficiency II" not in sa_sups, (
            f"{tk}: Shadow Assault still carries Efficiency support ({sa_sups})"
        )
        # Shroud should carry Blazing Critical (0% cost mult, +15% Attack damage as Extra Fire)
        shroud_sups = next(list(sups) for sk, sups, _ in sbar if sk == "Shroud")
        assert "Blazing Critical" in shroud_sups, f"{tk}: Shroud missing Blazing Critical ({shroud_sups})"
        assert "Efficiency II" not in shroud_sups, f"{tk}: Shroud still carries Efficiency II ({shroud_sups})"
        # Whenever Mana Remnants is enabled, it exports with its 3 legal 0-Spirit supports & <=9 Skill Gem Slots
        if rec.get("use_mana_remnants"):
            mr_sups = next((list(sups) for sk, sups, _ in sbar if sk == "Mana Remnants"), None)
            assert mr_sups == ["Remnant Potency", "Abundant Remnants II", "Harmonic Remnants II"]
        assert int(rec.get("skill_gem_slots_used", 0)) <= 9

    # 2. Fair public-build comparison persisted for Late & Chase
    for tk in ("late", "chase"):
        lb = (v8.get("search_evidence") or {}).get(tk, {}).get("ladder_support_benchmark") or {}
        pbc = lb.get("public_build_comparison") or {}
        assert pbc.get("our_setup", {}).get("tier") == tk
        refs = pbc.get("references") or []
        sources = " ".join(str(r.get("source") or "") for r in refs)
        assert "Eclipse Blade of Night" in sources
        assert "Cyclone Invoker" in sources
        assert "ZiggyD" in sources
        assert "poe.ninja" in sources


def test_invoker_10stage_playfeel_and_ergonomics_invariants() -> None:
    """Verify monotonic Shroud Lv1->Lv3, Lv68/75/79/82 0-OOM >=50% clear mana, Whispers off-bar, Late no-Blink, Act 4 no-Eclipse, and <=48-col guides."""
    import copy

    from sebbuild_poe2.core import mechanics as mech
    from sebbuild_poe2.invoker import optimizer as inv_opt

    doc = json.loads(P.INVOKER_RESULTS_JSON.read_text(encoding="utf-8"))
    v8 = doc["v8_2_nested"]
    tmaps = v8["settled_endgame_travel_maps"]

    # 1. Act 4 removes 2-level Lv52-54 Eclipse detour
    assert v8["campaign_stage_meta"]["4"].get("has_eclipse") is False

    # 2. Monotonic non-decreasing Shroud levels across all 10 stages (Lv1 Act 1..Late, <=Lv3 Chase)
    shroud_lvs = [1] * 6
    for tk in ("early", "mid", "late", "chase"):
        rec = v8[tk]
        raw_lv = int(rec.get("shroud_raw_lv") or rec.get("shroud_gem_lv_cap") or 20)
        assert raw_lv <= 3, f"{tk} Shroud raw level {raw_lv} exceeds monotonic playfeel cap <=3"
        shroud_lvs.append(raw_lv)
        # Whispers omitted on all 4 endgame stages for higher boss DPS & fewer buttons
        assert (rec.get("utility_supports") or {}).get("whispers_cast_mode") == "never"
        assert int(rec.get("skill_gem_slots_used", 0)) <= 9
    assert shroud_lvs == sorted(shroud_lvs), f"Non-monotonic Shroud progression: {shroud_lvs}"

    # 3. Late restores instant dodge roll (no slow dodge-roll-replacing Blink)
    assert v8["late"].get("use_blink") is False

    # 4. Mid sustains comfortable clear mana (>=55%, 0 OOM across all 4 monster levels)
    assert float(v8["mid"]["sustain"]["clear_min_mana_pct"]) >= 55.0

    # 5. Lv68/Lv75/Lv79/Lv82 0-OOM & >=50% clear mana across all 4 endgame stages
    orig_tbl = mech.MONSTER_LIFE_TABLE
    try:
        for tk in ("early", "mid", "late", "chase"):
            for mlv in (68, 75, 79, 82):
                tmp = list(orig_tbl)
                tmp[81] = orig_tbl[mlv - 1]
                mech.MONSTER_LIFE_TABLE = tuple(tmp)
                r = inv_opt._eval_endgame_record_on_tmap(
                    copy.deepcopy(v8[tk]), tk, travel_map=tmaps[tk], detailed=True, skip_diagnostics=True
                )
                assert r is not None
                assert r["sustain"]["clear_oom_events"] == 0, f"{tk} Lv{mlv} had clear OOM"
                assert float(r["sustain"]["clear_min_mana_pct"]) >= 50.0, (
                    f"{tk} Lv{mlv} clear_min_mana_pct={r['sustain']['clear_min_mana_pct']} < 50%"
                )
    finally:
        mech.MONSTER_LIFE_TABLE = orig_tbl

    # 6. All 10 stage .build descriptions follow the Build Principles top-left guide standard
    for p in sorted(P.INVOKER_STAGES_DIR.glob("Invoker_Dagger_*.build")):
        b = json.loads(p.read_text(encoding="utf-8"))
        lines = b["description"].splitlines()
        assert 3 <= len(lines) <= 8, f"{p.name} has {len(lines)} lines"
        assert "Keep Shroud at Lv" in b["description"], f"{p.name} missing Keep Shroud at Lv warning"
        assert "Shadow Assault" in next(ln for ln in lines if "{Clear:}" in ln), (
            f"{p.name} missing rare-finishing Shadow Assault cue"
        )

    # 7. Compact mode enforces the >=50% clear_min_mana_pct floor AND matches detailed mode identically!
    for bad_lv in (18, 20):
        bad_rec = copy.deepcopy(v8["late"])
        bad_rec["shroud_gem_lv_cap"] = bad_lv
        bad_rec["use_lavianga"] = False
        bad_rec["use_mana_remnants"] = False
        r_cmp = inv_opt._eval_endgame_record_on_tmap(bad_rec, "late", travel_map=tmaps["late"], detailed=False)
        r_det = inv_opt._eval_endgame_record_on_tmap(
            bad_rec, "late", travel_map=tmaps["late"], detailed=True, skip_diagnostics=True
        )
        assert r_cmp is not None and r_det is not None
        assert "clear_min_mana_pct" in r_cmp["sustain"]
        assert r_cmp["sustain"]["clear_min_mana_pct"] == r_det["sustain"]["clear_min_mana_pct"]
        assert not inv_opt.passes_hard_acceptance(r_cmp, "late"), f"Compact mode accepted Late Shroud Lv{bad_lv}"
        assert not inv_opt.passes_hard_acceptance(r_det, "late"), f"Detailed mode accepted Late Shroud Lv{bad_lv}"
    # Also verify Chase compact vs detailed parity on high Shroud & ordinary-map OOM detection without Lavianga/MR
    bad_ch = copy.deepcopy(v8["chase"])
    bad_ch["shroud_gem_lv_cap"] = 20
    bad_ch["use_lavianga"] = False
    bad_ch["use_mana_remnants"] = False
    r_ch_cmp = inv_opt._eval_endgame_record_on_tmap(bad_ch, "chase", travel_map=tmaps["chase"], detailed=False)
    r_ch_det = inv_opt._eval_endgame_record_on_tmap(
        bad_ch, "chase", travel_map=tmaps["chase"], detailed=True, skip_diagnostics=True
    )
    assert r_ch_cmp is not None and r_ch_det is not None
    assert r_ch_cmp["sustain"]["clear_min_mana_pct"] == r_ch_det["sustain"]["clear_min_mana_pct"]
    assert not inv_opt.passes_hard_acceptance(r_ch_cmp, "chase")
    assert not inv_opt.passes_hard_acceptance(r_ch_det, "chase")
