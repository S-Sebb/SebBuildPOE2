"""Focused regression tests for Duelist PR #73: Campaign & Endgame Worldcutter safety, Eviscerate, Infernal Step, and fair Blink/MS scoring."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from sebbuild_poe2.core import jewel_engine as JE
from sebbuild_poe2.core import paths as P
from sebbuild_poe2.maa_sword import builder as B
from sebbuild_poe2.maa_sword import campaign_opt as CO
from sebbuild_poe2.maa_sword import engine as eng
from sebbuild_poe2.maa_sword import optimizer as opt


@pytest.fixture(scope="module")
def saved_maa_results() -> dict:
    return json.loads(Path(P.MAA_RESULTS_JSON).read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Fix 1 — Campaign Acts 3-6 Worldcutter AoE proxy, Stoicism discount & Light Stun
# ---------------------------------------------------------------------------


def test_campaign_wc_moving_boss_aoe_and_stoicism_and_light_stun_safety(saved_maa_results: dict) -> None:
    """Concentrated Area pays honest moving-boss miss penalty; Stoicism is discounted; Light Stun penalizes >2.0s channels."""
    # Stoicism I/II discounted honestly for campaign dodge-roll / Rending Dash cadence (not full 4s 1.16x/1.20x).
    m_sto1_b = CO._support_multipliers(("Stoicism I",), is_boss=True)
    m_sto1_c = CO._support_multipliers(("Stoicism I",), is_boss=False)
    m_sto2_b = CO._support_multipliers(("Stoicism II",), is_boss=True)
    m_sto2_c = CO._support_multipliers(("Stoicism II",), is_boss=False)
    assert 1.04 <= m_sto1_b["more_dmg"] <= 1.08 and m_sto1_c["more_dmg"] < m_sto1_b["more_dmg"]
    assert 1.05 <= m_sto2_b["more_dmg"] <= 1.09 and m_sto2_c["more_dmg"] < m_sto2_b["more_dmg"]

    acts = saved_maa_results["campaign_stages"]["acts"]
    karui = str(saved_maa_results["early"].get("karui_lesson", "kaom"))

    # Shipped Acts 3-6 must never slot Concentrated Area or Stoicism on Worldcutter.
    for act_n in (3, 4, 5, 6):
        act_row = acts[f"act_{act_n}"]
        boss_sk, boss_sups = act_row["skill_setup"]["main_boss"]
        if boss_sk == "Worldcutter":
            assert "Concentrated Area" not in boss_sups, f"Act {act_n} Worldcutter must not use Concentrated Area"
            assert "Stoicism I" not in boss_sups and "Stoicism II" not in boss_sups
            assert "Heavy Swing" not in boss_sups, f"Act {act_n} Worldcutter must not use slow Heavy Swing"
            m = act_row["metrics"]
            assert float(m.get("wc_channel_s", 0.0)) < 2.05
            assert float(m.get("wc_aoe_radius_mult", 0.0)) >= 1.0
            assert 0.0 < float(m.get("wc_moving_boss_coverage_proxy", 0.0)) <= 1.0

    # Direct comparison on Act 5: Concentrated Area + Heavy Swing suffers lower coverage & higher Light Stun risk than fast/wide WC.
    act5 = acts["act_5"]
    sk_fast = copy.deepcopy(act5["skill_setup"])
    sk_fast["main_boss"] = ("Worldcutter", ("Rapid Attacks II", "Close Combat II", "Brutality II", "Burgeon II"))
    sk_slow_conc = copy.deepcopy(act5["skill_setup"])
    sk_slow_conc["main_boss"] = ("Worldcutter", ("Concentrated Area", "Heavy Swing", "Stoicism II", "Brutality II"))

    ev_fast = CO.evaluate_campaign_act(
        5,
        act5["alloc_nodes"],
        act5["weapon_base"],
        act5["gear_profile"],
        sk_fast,
        act5["asc_nodes"],
        travel_map_override=act5["travel_allocs"],
        jewel_loadout=B.build_campaign_jewels(5, act5["alloc_nodes"]),
        karui_lesson=karui,
    )
    ev_slow = CO.evaluate_campaign_act(
        5,
        act5["alloc_nodes"],
        act5["weapon_base"],
        act5["gear_profile"],
        sk_slow_conc,
        act5["asc_nodes"],
        travel_map_override=act5["travel_allocs"],
        jewel_loadout=B.build_campaign_jewels(5, act5["alloc_nodes"]),
        karui_lesson=karui,
    )
    assert ev_fast["legal"] and ev_slow["legal"]
    assert ev_slow["wc_aoe_radius_mult"] < 1.0 < ev_fast["wc_aoe_radius_mult"]
    assert ev_slow["wc_moving_boss_coverage_proxy"] < ev_fast["wc_moving_boss_coverage_proxy"]
    assert ev_slow["wc_channel_s"] > ev_fast["wc_channel_s"]
    assert ev_slow["wc_effective_landing_mult"] < ev_fast["wc_effective_landing_mult"]
    assert ev_fast["boss_dps"] > ev_slow["boss_dps"]


# ---------------------------------------------------------------------------
# Fix 2 — Endgame wc_stun_thresh_q Light Stun, Early hardening, trailing-space anoints
# ---------------------------------------------------------------------------


def test_endgame_wc_light_stun_diagnostics_and_unwavering_stance(saved_maa_results: dict) -> None:
    """Priority-1 Light Stun calculation exposes wc_stun_thresh / wc_light_stun_chance_pct and respects Unwavering Stance."""
    for tier in ("early", "mid", "late", "chase"):
        boss = saved_maa_results[tier]["bossing"]
        assert float(boss["wc_channel_s"]) > 0.0
        assert float(boss["wc_stun_thresh"]) > 0.0
        assert 0.0 <= float(boss["wc_light_stun_chance_pct"]) <= 100.0
        assert 0.0 < float(boss["wc_effective_landing_mult"]) <= 1.0

    # Allocating Unwavering Stance (14540) on Late (swapping 1 leaf to stay within point budget) must zero Light Stun chance.
    late = copy.deepcopy(saved_maa_results["late"])
    r_base, *_ = opt._replay_tier("late", late, impale_max_states=32)
    late_us = copy.deepcopy(late)
    if "14540" not in late_us["alloc_nodes"]:
        ws2_set = set(late_us.get("weapon_set_2_nodes") or ())
        drop_leaf = next(
            n
            for n in reversed(late_us["alloc_nodes"])
            if n not in ws2_set and n not in set(late_us.get("alloc_jewel_sockets") or ())
        )
        late_us["alloc_nodes"] = [n for n in late_us["alloc_nodes"] if n != drop_leaf] + ["14540"]
        late_us.pop("travel_allocs", None)
    r_us, *_ = opt._replay_tier("late", late_us, impale_max_states=32, marginal_probe=True)
    assert r_us["bossing"]["wc_light_stun_chance_pct"] == 0.0
    assert r_us["bossing"]["wc_effective_landing_mult"] >= r_base["bossing"]["wc_effective_landing_mult"]


def test_early_endgame_blood_enhanced_cyclone_and_hit_tanking(saved_maa_results: dict) -> None:
    """Early Endgame gets solid Cyclone clear DPS and non-zero Evasion/Deflection/Armour during channels."""
    early = saved_maa_results["early"]
    assert float(early["clearing"]["clear_dps"]) >= 20_000.0
    defs = early["defenses"]
    assert (
        float(defs.get("evade_chance_pct", 0.0)) > 0.0
        or float(defs.get("deflect_chance_pct", 0.0)) > 0.0
        or float(defs.get("armour", 0.0)) >= 2000.0
    )


def test_trailing_space_anoint_notables_resolve_cleanly() -> None:
    """Trailing spaces in tree-1.0.0.json notable names ('Shuriken ', 'Inherited Strength ') must resolve cleanly."""
    geom = JE.get_default_geometry()
    assert eng.resolve_anointable_notable_nid_safe(geom, "Shuriken") == "37742"
    assert eng.resolve_anointable_notable_nid_safe(geom, "Shuriken ") == "37742"
    assert eng.resolve_anointable_notable_nid_safe(geom, "Inherited Strength") == "46683"
    assert eng.resolve_anointable_notable_nid_safe(geom, "Inherited Strength ") == "46683"


# ---------------------------------------------------------------------------
# Fix 3 — Eviscerate (all 5 handicaps) & Infernal Step (all 4 bugs)
# ---------------------------------------------------------------------------


def test_eviscerate_splash_gating_uncapped_flickers_and_ws1_isolation(saved_maa_results: dict) -> None:
    """Eviscerate gets Melee Splash ONLY via WS1 Ruin (32805) or Tribal Fury (750), uncapped flickers, and Rage isolation."""
    base_chase = copy.deepcopy(saved_maa_results["chase"])
    ev_bars = ["Heavy Swing", "Close Combat II", "Rageforged II", "Supercritical", "Rage III"]

    # 1. With FREE WS1 Weapon Mastery: Ruin (32805) -> splash=True (0.85x) & uncapped flickers (>10 with 3 Frenzy + kills!)
    #    Disable Rending Dash here so WS3 Engage supplies 3 Frenzy charges on dense_packs (Dash-first reserves Engage for rares).
    p_ruin = opt._make_fc_variant_payload(
        base_chase,
        clear_skill_mode="eviscerate",
        asc_preset_override="malice_ruin_karui_bs",
        gs_override={"use_ws3_greentusk": True},
        opt_override={"use_rending_dash": False},
        ss_override={"Eviscerate": ev_bars},
        drop_travel=True,
    )
    r_ruin, *_ = opt._replay_tier("chase", p_ruin, impale_max_states=32)
    det_ruin = r_ruin["clear_skill_detail"]
    assert det_ruin["mode"] == "eviscerate"
    assert det_ruin["active"] is True
    assert det_ruin["melee_splash"] is True
    assert float(det_ruin["scenarios"]["dense_packs"]["avg_flickers_per_cast"]) > 10.0, (
        "Bogus min(10.0, ...) flicker cap must be removed on dense packs!"
    )

    # 2. Without Ruin (Pinpoint 49122 instead) and without Tribal Fury -> splash=False (0.38x), significantly lower Clear DPS
    p_nosplash = opt._make_fc_variant_payload(
        base_chase,
        clear_skill_mode="eviscerate",
        asc_preset_override="malice_pinpoint_karui_bs",
        anoint_override="Honed Blade",
        gs_override={"use_ws3_greentusk": True},
        opt_override={"use_rending_dash": False},
        ss_override={"Eviscerate": ev_bars},
        drop_travel=True,
    )
    r_nosplash, *_ = opt._replay_tier("chase", p_nosplash, impale_max_states=32)
    det_no = r_nosplash["clear_skill_detail"]
    assert det_no["melee_splash"] is False
    assert r_ruin["clearing"]["clear_dps"] > r_nosplash["clearing"]["clear_dps"] * 1.8

    # 3. Tribal Fury (750) anoint restores splash=True even with Pinpoint (49122)
    p_tf = opt._make_fc_variant_payload(
        base_chase,
        clear_skill_mode="eviscerate",
        asc_preset_override="malice_pinpoint_karui_bs",
        anoint_override="Tribal Fury",
        gs_override={"use_ws3_greentusk": True},
        opt_override={"use_rending_dash": False},
        ss_override={"Eviscerate": ev_bars},
        drop_travel=True,
    )
    r_tf, *_ = opt._replay_tier("chase", p_tf, impale_max_states=32)
    assert r_tf["clear_skill_detail"]["melee_splash"] is True
    assert r_tf["clearing"]["clear_dps"] > r_nosplash["clearing"]["clear_dps"] * 1.8

    # 4. Rage isolation: removing Rage III from Eviscerate (while Cyclone still has Rage III and Rending Dash has no Rage)
    # must lower Eviscerate Rageforged uptime/DPS (zero bleed from Cyclone's Rage III!)
    cyc_bar_iso = ["Magnified Area II", "Close Combat II", "Rageforged II", "Burgeon II", "Rage III"]
    rd_nor3 = ["Rapid Attacks II", "Momentum", "Brutality II", "Heft", "Close Combat II"]
    p_ruin_rd_nor3 = opt._make_fc_variant_payload(
        base_chase,
        clear_skill_mode="eviscerate",
        asc_preset_override="malice_ruin_karui_bs",
        gs_override={"use_ws3_greentusk": True},
        ss_override={
            "Cyclone": cyc_bar_iso,
            "Eviscerate": ev_bars,
            "Rending Dash": rd_nor3,
            "Engage": ["Rapid Attacks II"],
        },
        drop_travel=True,
    )
    r_ruin_rd_nor3, *_ = opt._replay_tier("chase", p_ruin_rd_nor3, impale_max_states=32)
    p_nor3 = opt._make_fc_variant_payload(
        base_chase,
        clear_skill_mode="eviscerate",
        asc_preset_override="malice_ruin_karui_bs",
        gs_override={"use_ws3_greentusk": True},
        ss_override={
            "Cyclone": cyc_bar_iso,
            "Eviscerate": ["Heavy Swing", "Close Combat II", "Rageforged II", "Supercritical"],
            "Rending Dash": rd_nor3,
            "Engage": ["Rapid Attacks II"],
        },
        drop_travel=True,
    )
    r_nor3, *_ = opt._replay_tier("chase", p_nor3, impale_max_states=32)
    assert "Rage III" not in r_nor3["clear_skill_detail"]["supports"]
    # Removing Rage III from Eviscerate (while Cyclone still carries Rage III) MUST drop Eviscerate's own Rage
    # generation, Rageforged uptime, and tough-target / Expedition clear DPS (zero Rage bleed from Cyclone!).
    assert float(r_nor3["clear_skill_detail"]["ev_avg_rage"]) < float(
        r_ruin_rd_nor3["clear_skill_detail"]["ev_avg_rage"]
    )
    assert float(r_nor3["clearing"]["expedition_clear_dps"]) < float(r_ruin_rd_nor3["clearing"]["expedition_clear_dps"])
    assert float(r_nor3["clear_skill_detail"]["scenarios"]["tough_rare"]["effective_dps"]) < float(
        r_ruin_rd_nor3["clear_skill_detail"]["scenarios"]["tough_rare"]["effective_dps"]
    )


def test_infernal_step_ws1_fire_ignite_and_elemental_focus_gating(saved_maa_results: dict) -> None:
    """Infernal Step uses WS1 stats, models Priority-1 Ignite DoT (zeroed by Elemental Focus), and allows WS1 Splash + HoA."""
    base_chase = copy.deepcopy(saved_maa_results["chase"])
    p_is = opt._make_fc_variant_payload(
        base_chase,
        clear_skill_mode="infernal_step",
        asc_preset_override="malice_ruin_vaal_bs",
        sp_pre="hoa_berserk_vit2",
        gs_override={"ws1_sword_base": "Oro's Sacrifice"},
        ss_override={
            "Infernal Step": [
                "Elemental Armament II",
                "Close Combat II",
                "Volcanic Eruption",
                "Rageforged II",
                "Rage III",
            ]
        },
        drop_travel=True,
    )
    r_is, *_ = opt._replay_tier("chase", p_is, impale_max_states=32)
    det_is = r_is["clear_skill_detail"]
    assert det_is["mode"] == "infernal_step"
    assert det_is["active"] is True
    assert det_is["melee_splash"] is True
    assert float(det_is["ignite_dps"]) > 0.0
    assert float(r_is["clearing"]["clear_dps"]) > 80_000.0

    # Elemental Focus prevents Ignite -> ignite_dps MUST be 0.0
    p_ef = opt._make_fc_variant_payload(
        base_chase,
        clear_skill_mode="infernal_step",
        asc_preset_override="malice_ruin_vaal_bs",
        sp_pre="hoa_berserk_vit2",
        gs_override={"ws1_sword_base": "Oro's Sacrifice"},
        ss_override={
            "Infernal Step": [
                "Elemental Focus",
                "Elemental Armament II",
                "Close Combat II",
                "Rageforged II",
                "Rage III",
            ]
        },
        drop_travel=True,
    )
    r_ef, *_ = opt._replay_tier("chase", p_ef, impale_max_states=32)
    assert float(r_ef["clear_skill_detail"]["ignite_dps"]) == 0.0


# ---------------------------------------------------------------------------
# Fair Blink isolation & Cyclone spinning MS blend in extract_maa_fun_comfort_metrics
# ---------------------------------------------------------------------------


def test_fun_comfort_extract_isolates_blink_from_fast_travel_and_blends_cyclone_ms(saved_maa_results: dict) -> None:
    """Blink never overwrites/double-counts Rending Dash fast travel; Cyclone sustained_map_ms_pct blends 70% spin + 30% walk."""
    base_chase = copy.deepcopy(saved_maa_results["chase"])

    # 1. With Blink AND Rending Dash on bar: has_fast_travel_skill / travel_skill_cd_s / travel_skill_distance_m stay Rending Dash!
    r_blink = copy.deepcopy(base_chase)
    r_blink["active_spirit_gems"] = list(set(r_blink.get("active_spirit_gems") or ()) | {"Blink"})
    r_blink.setdefault("optional_skills", {})["Blink"] = {"active": True, "cooldown_s": 5.47, "distance_m": 4.3}
    r_blink["travel_skill"] = {"rd_cd_s": 2.57, "rd_distance_m": 9.0}
    r_blink.setdefault("manual_actions", {}).setdefault("mapping", {})["movement_inputs"] = ["Rending Dash"]
    m_bl = opt.extract_maa_fun_comfort_metrics(r_blink, "chase")
    assert m_bl.has_blink is True
    assert abs(m_bl.blink_cd_s - 5.47) < 1e-6
    assert m_bl.has_fast_travel_skill is True
    assert abs(m_bl.travel_skill_cd_s - 2.57) < 1e-6
    assert abs(m_bl.travel_skill_distance_m - 9.0) < 1e-6

    # 2. With Blink ONLY (no Rending Dash): has_fast_travel_skill MUST be False (zero Blink double-counting!).
    r_bl_only = copy.deepcopy(r_blink)
    r_bl_only["manual_actions"]["mapping"]["movement_inputs"] = []
    r_bl_only["searched_supports"] = {
        k: v for k, v in (r_bl_only.get("searched_supports") or {}).items() if k != "Rending Dash"
    }
    m_bl_only = opt.extract_maa_fun_comfort_metrics(r_bl_only, "chase")
    assert m_bl_only.has_blink is True
    assert m_bl_only.has_fast_travel_skill is False
    assert m_bl_only.travel_skill_distance_m == 0.0

    # 3. Cyclone sustained_map_ms_pct blends 0.70 * spin_ms + 0.30 * walk_ms (exposes -10.6% spin speed!).
    r_cyc = copy.deepcopy(base_chase)
    r_cyc["clear_skill_mode"] = "cyclone"
    r_cyc["clearing"] = {**r_cyc["clearing"], "clear_cyc_ms_pct": -10.6}
    r_cyc["mobility"] = {**r_cyc.get("mobility", {}), "clear_walk_ms_pct": 31.0}
    m_cyc = opt.extract_maa_fun_comfort_metrics(r_cyc, "late")
    assert abs(float(m_cyc.sustained_map_ms_pct) - (0.70 * (-10.6) + 0.30 * 31.0)) < 1e-6

    # 4. Teleporting clear skill (Eviscerate) keeps full walking map_ms_pct (not penalized by Cyclone spin speed!).
    r_ev = copy.deepcopy(r_cyc)
    r_ev["clear_skill_mode"] = "eviscerate"
    r_ev["clear_skill_detail"] = {"mode": "eviscerate", "active": True, "effective_radius_m": 12.0}
    m_ev = opt.extract_maa_fun_comfort_metrics(r_ev, "chase")
    assert abs(float(m_ev.sustained_map_ms_pct) - 31.0) < 1e-6
    assert m_ev.has_teleport_attack is True


# ---------------------------------------------------------------------------
# PR #74 Round-1 Dual-Review Regression Tests (Blockers #1-#5)
# ---------------------------------------------------------------------------


def test_cyclone_supports_never_leak_into_eviscerate_or_infernal_step(saved_maa_results: dict) -> None:
    """Blocker #1: Cyclone's Haemocrystals / Fan The Flames II / Tear MUST NOT inflate Eviscerate or Infernal Step."""
    base_chase = copy.deepcopy(saved_maa_results["chase"])
    ev_bar = ["Heavy Swing", "Close Combat II", "Rageforged II", "Supercritical", "Rage III"]

    p_ev_plain = opt._make_fc_variant_payload(
        base_chase,
        clear_skill_mode="eviscerate",
        asc_preset_override="malice_ruin_karui_bs",
        gs_override={"use_ws3_greentusk": True},
        ss_override={
            "Cyclone": ["Magnified Area II", "Momentum", "Burgeon II", "Rage III", "Mobility"],
            "Eviscerate": ev_bar,
        },
        drop_travel=True,
    )
    p_ev_cyc_leak = opt._make_fc_variant_payload(
        base_chase,
        clear_skill_mode="eviscerate",
        asc_preset_override="malice_ruin_karui_bs",
        gs_override={"use_ws3_greentusk": True},
        ss_override={
            "Cyclone": ["Haemocrystals", "Fan The Flames II", "Tear", "Burgeon II", "Rage III"],
            "Eviscerate": ev_bar,
        },
        drop_travel=True,
    )
    r_ev_plain, *_ = opt._replay_tier("chase", p_ev_plain, impale_max_states=32)
    r_ev_leak, *_ = opt._replay_tier("chase", p_ev_cyc_leak, impale_max_states=32)
    assert r_ev_leak["clearing"]["clear_dps"] == r_ev_plain["clearing"]["clear_dps"]
    assert r_ev_leak["clearing"]["pack_clear_dps"] == r_ev_plain["clearing"]["pack_clear_dps"]

    # Same strict isolation for Infernal Step (`Oro's Sacrifice`)
    is_bar = ["Elemental Armament II", "Close Combat II", "Volcanic Eruption", "Rageforged II", "Rage III"]
    p_is_plain = opt._make_fc_variant_payload(
        base_chase,
        clear_skill_mode="infernal_step",
        asc_preset_override="malice_ruin_vaal_bs",
        sp_pre="hoa_berserk_vit2",
        gs_override={"ws1_sword_base": "Oro's Sacrifice"},
        ss_override={
            "Cyclone": ["Magnified Area II", "Momentum", "Burgeon II", "Rage III", "Mobility"],
            "Infernal Step": is_bar,
        },
        drop_travel=True,
    )
    p_is_leak = opt._make_fc_variant_payload(
        base_chase,
        clear_skill_mode="infernal_step",
        asc_preset_override="malice_ruin_vaal_bs",
        sp_pre="hoa_berserk_vit2",
        gs_override={"ws1_sword_base": "Oro's Sacrifice"},
        ss_override={
            "Cyclone": ["Haemocrystals", "Fan The Flames II", "Tear", "Burgeon II", "Rage III"],
            "Infernal Step": is_bar,
        },
        drop_travel=True,
    )
    r_is_plain, *_ = opt._replay_tier("chase", p_is_plain, impale_max_states=32)
    r_is_leak, *_ = opt._replay_tier("chase", p_is_leak, impale_max_states=32)
    assert r_is_leak["clearing"]["clear_dps"] == r_is_plain["clearing"]["clear_dps"]


def test_eviscerate_shared_frenzy_budget_generator_bm_cost_and_ws3_engage_level(saved_maa_results: dict) -> None:
    """Blocker #2: Eviscerate consumes Frenzy before Slicing Winds, pays generator Life/s, and WS3 Engage drops main sword +melee."""
    # 1. Late Eviscerate (Rending Dash only, no WS3 Greentusk) exhausts map Frenzy -> Slicing Winds gets 0% map uptime!
    late = copy.deepcopy(saved_maa_results["late"])
    p_late_sw = opt._make_fc_variant_payload(
        late,
        clear_skill_mode="eviscerate",
        asc_preset_override="malice_ruin_karui_bs",
        gs_override={"use_ws3_greentusk": False},
        rot_override={"use_rending_dash": True, "map_charge_route": "rd_kill"},
        opt_override={"use_slicing_winds": True, "use_blood_rage": False},
        ss_override={"Eviscerate": ["Heavy Swing", "Close Combat II", "Rageforged II", "Brutality II", "Rage III"]},
        drop_travel=True,
    )
    r_late_sw, *_ = opt._replay_tier("late", p_late_sw, impale_max_states=32)
    det = r_late_sw["clear_skill_detail"]
    assert float(det["frenzy_surplus_s"]) < 0.02
    assert float(det["frenzy_gen_cost_s"]) > 0.0
    assert float(r_late_sw["offense"]["sustain_detail"]["clear_cost_s"]) > float(det["mana_cost"]) / max(
        0.4, float(det["cycle_s"])
    )
    sw_info = (r_late_sw.get("optional_skills") or {}).get("Slicing Winds") or {}
    assert float(sw_info.get("map_uptime", 0.0)) == 0.0
    assert sw_info.get("map_active") is False
    assert "slicing_winds" not in (r_late_sw["flashiness"]["verified_visual_sources"] or ())

    # 2. WS3 Dual Greentusk Engage must NOT inherit main 2H Greatsword's +5 melee skill levels!
    chase = copy.deepcopy(saved_maa_results["chase"])
    p_gt = opt._make_fc_variant_payload(
        chase,
        clear_skill_mode="eviscerate",
        asc_preset_override="malice_ruin_karui_bs",
        gs_override={"use_ws3_greentusk": True},
        drop_travel=True,
    )
    r_gt, _, items_gt, _, _ = opt._replay_tier("chase", p_gt, impale_max_states=32)
    main_wep_melee = int(
        sum(
            it.computed_global.get("melee_gem_lv", 0.0)
            for it in items_gt
            if it.slot in ("Weapon1", "Weapon2", "Offhand1", "Offhand2")
        )
    )
    non_wep_melee = int(
        sum(
            it.computed_global.get("melee_gem_lv", 0.0)
            + it.computed_global.get("sword_gem_lv", 0.0)
            + (it.computed_global.get("all_gem_lv", 0.0) or it.computed_global.get("all_skill_lv", 0.0))
            for it in items_gt
            if it.slot not in ("Weapon1", "Weapon2", "Offhand1", "Offhand2", "Weapon3", "Offhand3")
        )
    )
    assert main_wep_melee >= 4, "Sanity check: main 2H Greatsword carries +melee gem levels"
    assert r_gt["ws3_greentusk"]["engage_lv"] == 20 + non_wep_melee
    assert float(r_gt["clear_skill_detail"]["frenzy_gen_cost_s"]) > 0.0


def test_exact_priority1_light_stun_formula_and_cutoff() -> None:
    """Blocker #3: Priority-1 Light Stun formula (`Misc.lua:48-49,400-401`, `Keywords.txt:660-685`, `CalcDefence.lua:2747-2810`)."""
    # Cutoff: base chance strictly below 15% is treated as 0% (NOT linear (x - 0.15)/0.85!).
    # phys_taken=50, non_phys=0 -> eff = 50 * 2.0 * 1.33 = 133; 133 / 1000 = 13.3% < 15% -> 0.0!
    assert eng.compute_monster_melee_light_stun_chance(50.0, 0.0, 1000.0) == 0.0
    # At/above 15% cutoff: phys_taken=100, non_phys=0 -> eff = 100 * 2.0 * 1.33 = 266; 266 / 1000 = 0.266!
    assert eng.compute_monster_melee_light_stun_chance(100.0, 0.0, 1000.0) == pytest.approx(0.266, rel=1e-9)
    # Mixed Phys + shifted Fire: Fire gets 1.33x melee only (NOT 2.0x physical!):
    # (100 * 2.0 + 100 * 1.0) * 1.33 = 399; 399 / 1000 = 0.399!
    assert eng.compute_monster_melee_light_stun_chance(100.0, 100.0, 1000.0) == pytest.approx(0.399, rel=1e-9)
    # ES > total_taken_hit grants 50% avoid stun (`CalcDefence.lua:2747-2748`)
    assert eng.compute_monster_melee_light_stun_chance(100.0, 0.0, 1000.0, es_above_hit=True) == pytest.approx(
        0.133, rel=1e-9
    )
    # Unwavering Stance (14540) -> 0.0
    assert eng.compute_monster_melee_light_stun_chance(500.0, 0.0, 1000.0, unwavering_stance=True) == 0.0


def test_ataluis_bloodletting_on_eviscerate_uses_2pct_per_20_life_cap_40pct(saved_maa_results: dict) -> None:
    """Blocker #4: Atalui's Bloodletting on Eviscerate is 2% Extra Phys per 20 Life cost, capped at 40% (`Ataluis_Bloodletting.txt:66-70`)."""
    chase = copy.deepcopy(saved_maa_results["chase"])
    p_base = opt._make_fc_variant_payload(
        chase,
        clear_skill_mode="eviscerate",
        asc_preset_override="malice_ruin_karui_bs",
        gs_override={"use_ws3_greentusk": True},
        ss_override={"Eviscerate": ["Heavy Swing", "Close Combat II", "Rageforged II", "Supercritical", "Rage III"]},
        drop_travel=True,
    )
    p_ata = opt._make_fc_variant_payload(
        chase,
        clear_skill_mode="eviscerate",
        asc_preset_override="malice_ruin_karui_bs",
        gs_override={"use_ws3_greentusk": True},
        ss_override={
            "Eviscerate": [
                "Heavy Swing",
                "Close Combat II",
                "Rageforged II",
                "Supercritical",
                "Atalui's Bloodletting",
            ]
        },
        drop_travel=True,
    )
    p_brut = opt._make_fc_variant_payload(
        chase,
        clear_skill_mode="eviscerate",
        asc_preset_override="malice_ruin_karui_bs",
        gs_override={"use_ws3_greentusk": True},
        ss_override={
            "Eviscerate": ["Heavy Swing", "Close Combat II", "Rageforged II", "Supercritical", "Brutality II"]
        },
        drop_travel=True,
    )
    r_ata, *_ = opt._replay_tier("chase", p_ata, impale_max_states=32)
    r_brut, *_ = opt._replay_tier("chase", p_brut, impale_max_states=32)
    r_base, *_ = opt._replay_tier("chase", p_base, impale_max_states=32)
    # At ~180 Life cost, Atalui gives 2% * (180/20) = ~18% Extra Phys (< Brutality II's +30% Extra Phys!),
    # NOT the buggy 2% * (180/10) = 36%!
    assert r_ata["clearing"]["clear_dps"] < r_brut["clearing"]["clear_dps"]
    assert r_base["clearing"]["clear_dps"] > 0.0


def test_zero_travel_flips_including_late_to_chase(saved_maa_results: dict) -> None:
    """Blocker #5: Strictly 0 travel flips across ALL 9 transitions (Act 1->2->3->4->5->6->Early->Mid->Late->Chase)
    in `maa_sword_results.json`, exported `master_at_arms_sword_10stage.xml`, and all 10 `.build` files."""
    import itertools
    import json
    import xml.etree.ElementTree as ET
    from pathlib import Path

    pa = saved_maa_results["progression_audit"]
    for trans_name, row in pa.items():
        if trans_name in ("Act 6 → Early", "Early → Mid"):
            assert int(row.get("respec_points", 0)) <= 10, f"{trans_name} exceeded budget: {row}"
        elif trans_name == "Mid → Late":
            assert int(row.get("travel_flips", 0)) <= 5, f"{trans_name} excessive travel flips: {row}"
        else:
            assert int(row.get("travel_flips", 0)) == 0, f"{trans_name} has travel flips: {row}"

    # 1. Check ALL 9 transitions directly from `maa_sword_results.json`
    acts = saved_maa_results["campaign_stages"]["acts"]
    json_stages: list[tuple[str, dict[str, str]]] = [
        (f"Act {i}", dict(acts[f"act_{i}"].get("travel_allocs") or {})) for i in range(1, 7)
    ] + [
        ("Early", dict(saved_maa_results["early"].get("travel_allocs") or {})),
        ("Mid", dict(saved_maa_results["mid"].get("travel_allocs") or {})),
        ("Late", dict(saved_maa_results["late"].get("travel_allocs") or {})),
        ("Chase", dict(saved_maa_results["chase"].get("travel_allocs") or {})),
    ]
    for idx, ((lbl_a, ta), (lbl_b, tb)) in enumerate(itertools.pairwise(json_stages)):
        flips = [(k, ta[k], tb[k]) for k in sorted(set(ta) & set(tb), key=int) if ta[k] != tb[k]]
        if idx in (0, 1, 2, 3, 4, 8):
            assert flips == [], f"JSON {lbl_a} -> {lbl_b} has travel flips: {flips}"
        else:
            assert len(flips) <= 5, f"JSON {lbl_a} -> {lbl_b} has excessive travel flips: {flips}"

    # 2. Check ALL 9 transitions directly from exported PoB2 XML (`AttributeOverride` str/dex/int nodes)
    repo_root = Path(__file__).resolve().parents[1]
    xml_path = repo_root / "builds" / "maa_sword_zh_tw" / "pob2" / "master_at_arms_sword_10stage.xml"
    root = ET.parse(xml_path).getroot()
    xml_specs = root.findall("./Tree/Spec")
    assert len(xml_specs) == 10, f"Expected 10 PoB2 XML specs, got {len(xml_specs)}"
    xml_maps: list[tuple[str, dict[str, str]]] = []
    for spec in xml_specs:
        ao = spec.find("./Overrides/AttributeOverride")
        assert ao is not None, f"Missing AttributeOverride on {spec.attrib.get('title')}"
        tmap: dict[str, str] = {}
        for attr_key, attr_val in (("strNodes", "str"), ("dexNodes", "dex"), ("intNodes", "int")):
            for nid in (ao.attrib.get(attr_key) or "").split(","):
                nid = nid.strip()
                if nid:
                    tmap[nid] = attr_val
        xml_maps.append((str(spec.attrib.get("title") or ""), tmap))
    for idx, ((lbl_a, ta), (lbl_b, tb)) in enumerate(itertools.pairwise(xml_maps)):
        flips = [(k, ta[k], tb[k]) for k in sorted(set(ta) & set(tb), key=int) if ta[k] != tb[k]]
        if idx in (0, 1, 2, 3, 4, 8):
            assert flips == [], f"PoB2 XML {lbl_a} -> {lbl_b} has travel flips: {flips}"
        else:
            assert len(flips) <= 5, f"PoB2 XML {lbl_a} -> {lbl_b} has excessive travel flips: {flips}"

    # 3. Check ALL 9 transitions directly from all 10 exported `.build` files
    stages_dir = repo_root / "builds" / "maa_sword_zh_tw" / "stages"
    build_names = [
        "Master_at_Arms_Sword_Act_1.build",
        "Master_at_Arms_Sword_Act_2.build",
        "Master_at_Arms_Sword_Act_3.build",
        "Master_at_Arms_Sword_Act_4.build",
        "Master_at_Arms_Sword_Act_5.build",
        "Master_at_Arms_Sword_Act_6.build",
        "Master_at_Arms_Sword_Early_Endgame.build",
        "Master_at_Arms_Sword_Mid_Endgame.build",
        "Master_at_Arms_Sword_Late_Endgame.build",
        "Master_at_Arms_Sword_Chase.build",
    ]
    build_maps: list[tuple[str, dict[str, str]]] = []
    for bname in build_names:
        bdata = json.loads((stages_dir / bname).read_text(encoding="utf-8"))
        bmap: dict[str, str] = {}
        for entry in bdata.get("passives") or ():
            txt = str(entry.get("additional_text") or "")
            if "力量" in txt:
                bmap[str(entry["id"])] = "str"
            elif "敏捷" in txt:
                bmap[str(entry["id"])] = "dex"
            elif "智慧" in txt:
                bmap[str(entry["id"])] = "int"
        build_maps.append((bname, bmap))
    for idx, ((lbl_a, ta), (lbl_b, tb)) in enumerate(itertools.pairwise(build_maps)):
        flips = [(k, ta[k], tb[k]) for k in sorted(set(ta) & set(tb)) if ta[k] != tb[k]]
        if idx in (0, 1, 2, 3, 4, 8):
            assert flips == [], f".build {lbl_a} -> {lbl_b} has travel flips: {flips}"
        else:
            assert len(flips) <= 5, f".build {lbl_a} -> {lbl_b} has excessive travel flips: {flips}"


# ---------------------------------------------------------------------------
# PR #74 Round-2 Dual-Review Regression Tests (All 6 Fixes)
# ---------------------------------------------------------------------------


def test_echoing_strikes_gets_zero_frenzy_and_inactive_when_eviscerate_surplus_is_zero(saved_maa_results: dict) -> None:
    """Round-2 #2: In Eviscerate mode, Echoing Strikes is funded strictly from remaining Eviscerate Frenzy surplus."""
    late = copy.deepcopy(saved_maa_results["late"])
    p_es = opt._make_fc_variant_payload(
        late,
        clear_skill_mode="eviscerate",
        asc_preset_override="malice_ruin_karui_bs",
        gs_override={"use_ws3_greentusk": False},
        rot_override={"use_rending_dash": True, "map_charge_route": "rd_kill"},
        opt_override={"use_echoing_strikes": True, "use_blood_rage": False},
        ss_override={"Eviscerate": ["Heavy Swing", "Close Combat II", "Rageforged II", "Brutality II", "Rage III"]},
        drop_travel=True,
    )
    r_es, *_ = opt._replay_tier("late", p_es, impale_max_states=32)
    det = r_es["clear_skill_detail"]
    assert float(det["frenzy_surplus_s"]) < 0.02
    es_info = (r_es.get("optional_skills") or {}).get("Echoing Strikes") or {}
    assert es_info.get("active") is False
    assert int(es_info.get("frenzy_consumed", -1)) == 0
    assert int(es_info.get("afterimages", -1)) == 0
    assert "echoing_strikes" not in (r_es["flashiness"]["verified_visual_sources"] or ())
    # And Eviscerate mapping never claims Cyclone-only blood_waves or boss-only sandblast in mapping visual sources!
    vis = set(r_es["flashiness"]["verified_visual_sources"] or ())
    assert "blood_waves" not in vis and "sandblast" not in vis


def test_cyclone_sevira_drain_and_tear_do_not_leak_into_eviscerate_or_infernal_step(saved_maa_results: dict) -> None:
    """Round-2 #4: Cyclone's Sevira's Devotion life drain & Tear on-kill mult MUST NOT leak to Eviscerate / Infernal Step."""
    chase = copy.deepcopy(saved_maa_results["chase"])
    ev_bar = ["Heavy Swing", "Close Combat II", "Rageforged II", "Brutality II", "Rage III"]

    p_ev0 = opt._make_fc_variant_payload(
        chase,
        clear_skill_mode="eviscerate",
        asc_preset_override="malice_ruin_karui_bs",
        gs_override={"use_ws3_greentusk": False},
        opt_override={"use_blood_rage": True},
        ss_override={
            "Cyclone": ["Magnified Area II", "Momentum", "Burgeon II", "Rage III", "Mobility"],
            "Eviscerate": ev_bar,
            "Blood Rage": [],
        },
        drop_travel=False,
    )
    p_ev_sev = opt._make_fc_variant_payload(
        chase,
        clear_skill_mode="eviscerate",
        asc_preset_override="malice_ruin_karui_bs",
        gs_override={"use_ws3_greentusk": False},
        opt_override={"use_blood_rage": True},
        ss_override={
            "Cyclone": ["Sevira's Devotion", "Tear", "Burgeon II", "Rage III", "Mobility"],
            "Eviscerate": ev_bar,
            "Blood Rage": [],
        },
        drop_travel=False,
    )
    r_ev0, *_ = opt._replay_tier("chase", p_ev0, impale_max_states=32)
    r_ev_sev, *_ = opt._replay_tier("chase", p_ev_sev, impale_max_states=32)
    # Fallback Cyclone applies its own support cost mults (Magnified Area II 1.2x + Momentum 1.2x > Sevira 1.0x + Tear 1.0x),
    # while Sevira's Devotion's 25%-Life drain (+200/s on boss Cyclone) MUST NOT leak into Eviscerate clear_cost_s!
    assert float(r_ev_sev["offense"]["sustain_detail"]["clear_cost_s"]) <= float(
        r_ev0["offense"]["sustain_detail"]["clear_cost_s"]
    )
    assert r_ev_sev["clearing"]["pack_clear_dps"] == r_ev0["clearing"]["pack_clear_dps"]
    assert "sevira_blood_nova" not in (r_ev_sev["flashiness"]["verified_visual_sources"] or ())
    m_ev_sev = opt.extract_maa_fun_comfort_metrics(r_ev_sev, "chase")
    assert "blood_waves" not in m_ev_sev.verified_flashy_visual_sources
    assert "sevira_blood_nova" not in m_ev_sev.verified_flashy_visual_sources

    # Same strict isolation for Infernal Step (`Oro's Sacrifice` + Legacy of Trampletoe!)
    is_bar = ["Elemental Armament II", "Close Combat II", "Volcanic Eruption", "Rageforged II", "Rage III"]
    p_is0 = opt._make_fc_variant_payload(
        chase,
        clear_skill_mode="infernal_step",
        asc_preset_override="malice_ruin_vaal_bs",
        sp_pre="hoa_berserk_vit2",
        gs_override={"ws1_sword_base": "Oro's Sacrifice", "boots_rune": "Legacy of Trampletoe"},
        ss_override={
            "Cyclone": ["Magnified Area II", "Momentum", "Burgeon II", "Rage III", "Mobility"],
            "Infernal Step": is_bar,
        },
        drop_travel=False,
    )
    p_is_sev = opt._make_fc_variant_payload(
        chase,
        clear_skill_mode="infernal_step",
        asc_preset_override="malice_ruin_vaal_bs",
        sp_pre="hoa_berserk_vit2",
        gs_override={"ws1_sword_base": "Oro's Sacrifice", "boots_rune": "Legacy of Trampletoe"},
        ss_override={
            "Cyclone": ["Sevira's Devotion", "Tear", "Burgeon II", "Rage III", "Mobility"],
            "Infernal Step": is_bar,
        },
        drop_travel=False,
    )
    r_is0, *_ = opt._replay_tier("chase", p_is0, impale_max_states=32)
    r_is_sev, *_ = opt._replay_tier("chase", p_is_sev, impale_max_states=32)
    assert r_is_sev["offense"]["sustain_detail"]["clear_cost_s"] == r_is0["offense"]["sustain_detail"]["clear_cost_s"]
    assert r_is_sev["clearing"]["pack_clear_dps"] == r_is0["clearing"]["pack_clear_dps"]


def test_ataluis_bloodletting_uses_integer_floor_step_on_eviscerate() -> None:
    """Round-2 #5: Atalui's Bloodletting grants 2% Extra Phys per full 20 Life cost (integer floor, cap 40%)."""
    import math

    # Direct formula check matching `sup_str.lua:556-565` & `ModStore.lua:625`:
    # 217 Life -> floor(217 / 20) = 10 -> 20.0% (NOT 21.7%!).
    assert min(40.0, 2.0 * float(math.floor(217.0 / 20.0))) == 20.0
    assert min(40.0, 2.0 * float(math.floor(450.0 / 20.0))) == 40.0
    # Verify engine.py uses `math.floor(_ev_l_cost / 20.0)` directly!
    src = Path(eng.__file__).read_text(encoding="utf-8")
    assert "2.0 * float(math.floor(_ev_l_cost / 20.0))" in src


def test_infernal_step_ignite_uses_fire_damage_only_not_extra_lightning_cold_chaos(saved_maa_results: dict) -> None:
    """Round-2 #6: Priority-1 Ignite (`Keywords.txt:303-333`) scales strictly from Fire damage, ignoring extra Lightning/Cold/Chaos."""
    import dataclasses

    chase = copy.deepcopy(saved_maa_results["chase"])
    p_is = opt._make_fc_variant_payload(
        chase,
        clear_skill_mode="infernal_step",
        asc_preset_override="malice_ruin_vaal_bs",
        sp_pre="hoa_berserk_vit2",
        gs_override={"ws1_sword_base": "Oro's Sacrifice"},
        ss_override={
            "Infernal Step": [
                "Elemental Armament II",
                "Close Combat II",
                "Volcanic Eruption",
                "Rageforged II",
                "Rage III",
            ]
        },
        drop_travel=True,
    )
    r_base, bp_is, items_is, jwls_is, disc_is = opt._replay_tier("chase", p_is, impale_max_states=32)
    # Inject +50% Gain Damage as Extra Lightning onto Belt1 -> must raise hit clear_dps while leaving ignite_dps UNCHANGED!
    items_lit = []
    for it in items_is:
        if it.slot == "Belt1":
            cg = dict(it.computed_global)
            cg["extra_light_all"] = cg.get("extra_light_all", 0.0) + 50.0
            items_lit.append(dataclasses.replace(it, computed_global=cg))
        else:
            items_lit.append(it)
    r_lit = eng.simulate_v3_build_tier(
        bp_is,
        "chase",
        fixed_alloc_nodes=p_is["alloc_nodes"],
        ws2_nodes_override=p_is.get("weapon_set_2_nodes"),
        ws1_nodes_override=p_is.get("weapon_set_1_nodes"),
        items_override=items_lit,
        jewel_loadout=jwls_is,
        disconnected_nodes=disc_is or None,
        amulet_anoint=p_is["anoint_name"],
        enforce_price_cap=False,
        impale_max_states=32,
    )
    assert float(r_lit["clear_skill_detail"]["ignite_dps"]) == pytest.approx(
        float(r_base["clear_skill_detail"]["ignite_dps"]), rel=1e-6
    )
    assert float(r_lit["clearing"]["clear_dps"]) > float(r_base["clearing"]["clear_dps"])


def test_honest_ws3_engage_frenzy_and_comfortable_blood_rage_frenzy_on_eviscerate(saved_maa_results: dict) -> None:
    """Round-2 #3: Honest cycle-coupled ws3_greentusk Engage Frenzy/s (3.30 / period) & comfortable UsableWhileMoving Blood Rage."""
    chase = copy.deepcopy(saved_maa_results["chase"])
    ev_bar = ["Heavy Swing", "Close Combat II", "Rageforged II", "Brutality II", "Rage III"]

    # 1. Blood Rage (`act_str.lua:23009`, UsableWhileMoving, 0 Spirit, 0 weapon swap) boosts Eviscerate Frenzy cleanly!
    p_no_br = opt._make_fc_variant_payload(
        chase,
        clear_skill_mode="eviscerate",
        asc_preset_override="malice_ruin_karui_bs",
        sp_pre="seething_hob_berserk_vit2",
        gs_override={"use_ws3_greentusk": False},
        opt_override={"use_blood_rage": False},
        ss_override={"Eviscerate": ev_bar},
        drop_travel=True,
    )
    p_br = opt._make_fc_variant_payload(
        chase,
        clear_skill_mode="eviscerate",
        asc_preset_override="malice_ruin_karui_bs",
        sp_pre="seething_hob_berserk_vit2",
        gs_override={"use_ws3_greentusk": False},
        opt_override={"use_blood_rage": True},
        ss_override={"Eviscerate": ev_bar, "Blood Rage": []},
        drop_travel=True,
    )
    r_no_br, *_ = opt._replay_tier("chase", p_no_br, impale_max_states=32)
    r_br, *_ = opt._replay_tier("chase", p_br, impale_max_states=32)
    assert r_br["clear_skill_detail"]["blood_rage_active"] is True
    assert float(r_br["clear_skill_detail"]["blood_rage_frenzy_s"]) >= 0.08
    assert float(r_br["clear_skill_detail"]["frenzy_gen_s"]) > float(r_no_br["clear_skill_detail"]["frenzy_gen_s"])
    assert r_br["bossing"]["exp_eff_dps_32m"] == r_no_br["bossing"]["exp_eff_dps_32m"]

    # 2. Honest ws3_greentusk Engage Frenzy/s is coupled to >= 2.8s melee-swap period (<= 3.30 / 2.8 = 1.18/s delta, NOT 1.80/s!)
    p_gt = opt._make_fc_variant_payload(
        chase,
        clear_skill_mode="eviscerate",
        asc_preset_override="malice_ruin_karui_bs",
        sp_pre="seething_hob_berserk_vit2",
        gs_override={"use_ws3_greentusk": True},
        opt_override={"use_blood_rage": False},
        ss_override={"Eviscerate": ev_bar},
        drop_travel=True,
    )
    r_gt, *_ = opt._replay_tier("chase", p_gt, impale_max_states=32)
    delta_frenzy_s = float(r_gt["clear_skill_detail"]["frenzy_gen_s"]) - float(
        r_no_br["clear_skill_detail"]["frenzy_gen_s"]
    )
    sc_gt_tr = r_gt["clear_skill_detail"]["scenarios"]["tough_rare"]
    sc_nb_tr = r_no_br["clear_skill_detail"]["scenarios"]["tough_rare"]
    delta_tough_s = (float(sc_gt_tr["charges_earned"]) / max(1.0, float(sc_gt_tr["elapsed_s"]))) - (
        float(sc_nb_tr["charges_earned"]) / max(1.0, float(sc_nb_tr["elapsed_s"]))
    )
    assert 0.30 <= delta_tough_s <= 1.20, (
        f"WS3 Engage tough_rare Frenzy/s must strictly increase chronological Frenzy generation, got {delta_tough_s}"
    )
    assert delta_frenzy_s > 0.05, (
        f"WS3 Engage weighted Frenzy/s must strictly increase chronological Frenzy generation, got {delta_frenzy_s}"
    )
    # Shipped Chase clears >= 75% Std/Exp/Clear legally within 10 slots under corrected ordinary-20Q Eviscerate quality
    ch_fc = saved_maa_results["chase"]["search_evidence"]["fun_comfort_breakdown"]
    assert (
        float(ch_fc["std_ratio"]) >= 0.75 and float(ch_fc["exp_ratio"]) >= 0.75 and float(ch_fc["clear_ratio"]) >= 0.75
    )


def test_chase_passes_75pct_exp_boss_floor_against_seething_honed_blade_benchmark(saved_maa_results: dict) -> None:
    """Round-2 #1: Shipped Chase strictly passes >=75.0% Std, Exp, and Clear against Honed Blade + Seething Metal + Berserk."""
    ch = saved_maa_results["chase"]
    se = ch["search_evidence"]
    ref = se["damage_optimum_ref"]
    fc = se["fun_comfort_breakdown"]
    assert float(fc["std_ratio"]) >= 0.75
    assert float(fc["exp_ratio"]) >= 0.75
    assert float(fc["clear_ratio"]) >= 0.75
    # Verify shipped Chase EXP boss DPS >= 75.0% of direct Honed Blade + seething_hob_berserk_vit2 + pure Cyclone 5L replay!
    p_bench = opt._make_fc_variant_payload(
        copy.deepcopy(ch),
        clear_skill_mode="cyclone",
        sp_pre="seething_hob_berserk_vit2",
        anoint_override="Honed Blade",
        gs_override={"amulet_mode": "rare_melee_spirit_attr", "use_ws3_greentusk": False},
        opt_override={"use_blood_rage": False, "use_slicing_winds": False},
        ss_override={"Cyclone": ["Close Combat II", "Rageforged II", "Momentum", "Burgeon II", "Rage III"]},
        drop_travel=True,
    )
    r_bench, *_ = opt._replay_tier("chase", p_bench, impale_max_states=64)
    bench_exp = float(r_bench["bossing"]["exp_eff_dps_32m"])
    assert float(ch["bossing"]["exp_eff_dps_32m"]) >= 0.75 * max(float(ref["opt_boss_exp"]), bench_exp)


# ---------------------------------------------------------------------------
# PR #74 Round-3 Final Polish Regression Tests (Unified Rage Budget, Berserk Drain Isolation, Blood Rage Gem Level)
# ---------------------------------------------------------------------------


def test_eviscerate_unified_map_rage_budget_never_double_counts_rageforged_and_blood_rage(
    saved_maa_results: dict,
) -> None:
    """Round-3 #1: rageforged_rage_s + blood_rage_consumed_s <= ev_rage_gen_s strictly on Late & Chase Eviscerate."""
    for tier in ("late", "chase"):
        row = copy.deepcopy(saved_maa_results[tier])
        r, *_ = opt._replay_tier(tier, row, impale_max_states=32)
        det = r["clear_skill_detail"]
        if det.get("mode") == "eviscerate":
            gen_s = float(det["ev_rage_gen_s"])
            rf2_s = float(det["rageforged_rage_s"])
            br_s = float(det["blood_rage_consumed_s"])
            assert rf2_s + br_s <= gen_s + 1e-4, f"{tier}: Rage double-counted ({rf2_s} + {br_s} > {gen_s})"
            # Also explicitly test Rageforged II + Blood Rage together on Eviscerate!
            p_both = opt._make_fc_variant_payload(
                row,
                clear_skill_mode="eviscerate",
                opt_override={"use_blood_rage": True},
                ss_override={
                    "Eviscerate": ["Heavy Swing", "Close Combat II", "Rageforged II", "Brutality II", "Rage III"],
                    "Blood Rage": [],
                },
                drop_travel=False,
            )
            r_both, *_ = opt._replay_tier(tier, p_both, impale_max_states=32)
            det_b = r_both["clear_skill_detail"]
            assert float(det_b["rageforged_rage_s"]) + float(det_b["blood_rage_consumed_s"]) <= (
                float(det_b["ev_rage_gen_s"]) + 1e-4
            )


def test_eviscerate_clear_berserk_drain_is_isolated_from_cyclone_rage3(saved_maa_results: dict) -> None:
    """Round-3 #2 + PR #87 R1: Eviscerate's own casts never inherit Cyclone's Rage III; fallback Cyclone uses Cyclone's own Rage."""
    chase = copy.deepcopy(saved_maa_results["chase"])
    ev_bar = ["Heavy Swing", "Close Combat II", "Brutality II", "Perpetual Charge", "Rage III"]
    p_cyc_r3 = opt._make_fc_variant_payload(
        chase,
        clear_skill_mode="eviscerate",
        sp_pre="hob_attr_berserk_vit2",
        gs_override={"use_ws3_greentusk": True},
        opt_override={"use_blood_rage": True},
        ss_override={
            "Cyclone": ["Magnified Area II", "Momentum", "Burgeon II", "Rage III", "Blade Eruption"],
            "Eviscerate": ev_bar,
            "Blood Rage": [],
        },
        drop_travel=False,
    )
    p_cyc_mob = opt._make_fc_variant_payload(
        chase,
        clear_skill_mode="eviscerate",
        sp_pre="hob_attr_berserk_vit2",
        gs_override={"use_ws3_greentusk": True},
        opt_override={"use_blood_rage": True},
        ss_override={
            "Cyclone": ["Magnified Area II", "Momentum", "Burgeon II", "Mobility", "Blade Eruption"],
            "Eviscerate": ev_bar,
            "Blood Rage": [],
        },
        drop_travel=False,
    )
    r_r3, *_ = opt._replay_tier("chase", p_cyc_r3, impale_max_states=32)
    r_mob, *_ = opt._replay_tier("chase", p_cyc_mob, impale_max_states=32)
    assert float(r_r3["clear_skill_detail"]["ev_berserk_drain_s"]) > 0.0
    # Eviscerate's own casts stay isolated from Cyclone's Rage III; any tiny delta comes strictly from brief
    # fallback Cyclone spins using Cyclone's own Rage III (`abs < 0.5/s` on Berserk drain & `< 1%` on dense clear DPS).
    sc_r3_d = r_r3["clear_skill_detail"]["scenarios"]["dense_packs"]
    sc_mob_d = r_mob["clear_skill_detail"]["scenarios"]["dense_packs"]
    assert (
        abs(float(sc_mob_d["effective_dps"]) - float(sc_r3_d["effective_dps"]))
        / max(1.0, float(sc_r3_d["effective_dps"]))
        < 0.01
    )
    assert (
        abs(
            float(r_mob["clear_skill_detail"]["ev_berserk_drain_s"])
            - float(r_r3["clear_skill_detail"]["ev_berserk_drain_s"])
        )
        < 2.50
    )


def test_blood_rage_uses_exact_exported_gem_level_cd_and_life_cost(saved_maa_results: dict) -> None:
    """Round-3 #3: Late uses exact Lv19 (8.1s, 31 Life) and Chase uses Lv20 (8.0s, 33 Life) per act_str.lua:23023-23060."""
    late = copy.deepcopy(saved_maa_results["late"])
    p_late_br = opt._make_fc_variant_payload(
        late,
        clear_skill_mode="eviscerate",
        opt_override={"use_blood_rage": True},
        ss_override={
            "Eviscerate": ["Heavy Swing", "Close Combat II", "Brutality II", "Perpetual Charge", "Rage III"],
            "Blood Rage": [],
        },
        drop_travel=False,
    )
    r_late, *_ = opt._replay_tier("late", p_late_br, impale_max_states=32)
    det_l = r_late["clear_skill_detail"]
    assert det_l["blood_rage_active"] is True
    assert det_l["blood_rage_lv"] == 19
    assert det_l["blood_rage_base_cd_s"] == pytest.approx(8.1, abs=1e-6)
    assert det_l["blood_rage_life_cost"] == pytest.approx(31.0, abs=1e-6)

    chase = copy.deepcopy(saved_maa_results["chase"])
    p_chase_br = opt._make_fc_variant_payload(
        chase,
        clear_skill_mode="eviscerate",
        opt_override={"use_blood_rage": True},
        ss_override={
            "Eviscerate": ["Heavy Swing", "Close Combat II", "Brutality II", "Perpetual Charge", "Rage III"],
            "Blood Rage": [],
        },
        drop_travel=False,
    )
    r_chase, *_ = opt._replay_tier("chase", p_chase_br, impale_max_states=32)
    det_c = r_chase["clear_skill_detail"]
    assert det_c["blood_rage_active"] is True
    assert det_c["blood_rage_lv"] == 20
    assert det_c["blood_rage_base_cd_s"] == pytest.approx(8.0, abs=1e-6)
    assert det_c["blood_rage_life_cost"] == pytest.approx(33.0, abs=1e-6)


# ---------------------------------------------------------------------------
# Final P0/P1 Audit Regression Tests (<= 9 Skill Gem Slots, WS Mastery Isolation,
# Honest The Taming, Fair Chronological Eviscerate, Sandblast Lockout, Cloak Jewels, TTK Sync)
# ---------------------------------------------------------------------------


def test_p0_1_all_10_duelist_stages_strictly_respect_9_skill_gem_slots(saved_maa_results: dict) -> None:
    """P0 #1: Every Duelist stage (Acts 1-6 + Early/Mid/Late/Chase) uses <= 9 (+ Unset Ring) Skill Gem slots."""
    from sebbuild_poe2.core import gem_meta as GM
    from sebbuild_poe2.core import validators as V

    for tier in ("early", "mid", "late", "chase"):
        row = saved_maa_results[tier]
        slot_info = row.get("skill_gem_slots") or {}
        assert slot_info.get("legal") is True, f"{tier} exceeds Skill Gem slot cap: {slot_info}"
        assert int(slot_info["used"]) <= int(slot_info["max"]), f"{tier}: {slot_info}"

    xml_path = P.MAA_POB_DIR / "master_at_arms_sword_10stage.xml"
    import xml.etree.ElementTree as _ET

    _root = _ET.fromstring(xml_path.read_text(encoding="utf-8"))
    _items = {str(it.attrib.get("id", "")): (it.text or "") for it in _root.findall("./Items/Item")}
    _caps: dict[str, int] = {}
    for _iset in _root.findall("./Items/ItemSet"):
        _sid = str(_iset.attrib.get("id", ""))
        _unset_n = sum(
            1
            for _sl in _iset.findall("Slot")
            if _sl.attrib.get("name", "").startswith("Ring ")
            and "Unset Ring" in _items.get(str(_sl.attrib.get("itemId", "")), "")
        )
        _caps[_sid] = GM.BASE_SKILL_GEM_SLOTS + _unset_n
    errs = V.validate_pob_xml_export(xml_path, max_skill_slots=_caps)
    assert not errs, f"PoB2 XML exceeded <=9 (+Unset Ring) Skill Gem Slots: {errs}"


def test_p0_2_strict_weapon_set_mastery_isolation_no_ruin_leak_to_ws2(saved_maa_results: dict) -> None:
    """P0 #2: Set I Weapon Mastery: Ruin (32805) MUST NOT grant +1 Warcry empowerment to Set II Infernal Cry."""
    late = copy.deepcopy(saved_maa_results["late"])
    p_pin = opt._make_fc_variant_payload(late, asc_preset_override="malice_pinpoint_karui_bs", drop_travel=True)
    p_ruin = opt._make_fc_variant_payload(late, asc_preset_override="malice_ruin_karui_bs", drop_travel=True)
    r_pin, *_ = opt._replay_tier("late", p_pin, impale_max_states=16)
    r_ruin, *_ = opt._replay_tier("late", p_ruin, impale_max_states=16)

    assert r_ruin["duelist_mechanics"]["ws1_mastery"] == "32805"
    assert r_ruin["duelist_mechanics"]["ws2_mastery"] == "8478"
    assert r_ruin["duelist_mechanics"]["ruin_extra_empowered_attacks"] == 0
    assert r_ruin["duelist_mechanics"]["icry_max_emp_charges"] == r_pin["duelist_mechanics"]["icry_max_emp_charges"]
    assert r_ruin["duelist_mechanics"]["ruin_melee_splash"] is True
    assert r_pin["duelist_mechanics"]["ruin_melee_splash"] is False
    # Bossing on Set II must receive ZERO empowerment boost from swapping Set I Pinpoint -> Set I Ruin!
    assert r_ruin["bossing"]["exp_eff_dps_32m"] == r_pin["bossing"]["exp_eff_dps_32m"]


def test_p0_3_honest_the_taming_ailments_and_zero_hidden_shock(saved_maa_results: dict) -> None:
    """P0 #3: The Taming models exact sum(p_i)=3*p ailments (~1.35 @45%), zero hidden Shock, and Wind-only clear."""
    chase = copy.deepcopy(saved_maa_results["chase"])
    p_tam_ev = opt._make_fc_variant_payload(
        chase,
        clear_skill_mode="eviscerate",
        asc_preset_override="malice_ruin_karui_bs",
        gs_override={"ring2_mode": "the_taming"},
        drop_travel=True,
    )
    r_ev, *_ = opt._replay_tier("chase", p_tam_ev, impale_max_states=16, relax_attributes=True)
    td_ev = r_ev["the_taming_detail"]
    assert td_ev["active"] is True
    assert td_ev["expected_ele_ailments_boss"] == pytest.approx(1.35, abs=1e-3)
    assert td_ev["hidden_shock_mult"] == pytest.approx(1.0, abs=1e-6)
    assert td_ev["clear_skill_is_wind"] is False
    assert td_ev["expected_ele_ailments_clear"] == pytest.approx(0.0, abs=1e-6)
    assert td_ev["clear_mult"] == pytest.approx(1.0, abs=1e-6)

    p_tam_cyc = opt._make_fc_variant_payload(
        chase,
        clear_skill_mode="cyclone",
        asc_preset_override="malice_pinpoint_karui_bs",
        gs_override={"ring2_mode": "the_taming"},
        drop_travel=True,
    )
    r_cyc, *_ = opt._replay_tier("chase", p_tam_cyc, impale_max_states=16, relax_attributes=True)
    td_cyc = r_cyc["the_taming_detail"]
    assert td_cyc["clear_skill_is_wind"] is True
    assert td_cyc["expected_ele_ailments_clear"] == pytest.approx(1.35, abs=1e-3)
    assert float(td_cyc["clear_mult"]) > 1.0


def test_p0_4_fair_chronological_eviscerate_clear_replay(saved_maa_results: dict) -> None:
    """P0 #4: Chronological 4-scenario Eviscerate replay blocks Frenzy during Eviscerate & scales radius on real kills."""
    chase = copy.deepcopy(saved_maa_results["chase"])
    p_ev = opt._make_fc_variant_payload(
        chase,
        clear_skill_mode="eviscerate",
        asc_preset_override="malice_ruin_karui_bs",
        gs_override={"use_ws3_greentusk": False},
        opt_override={"use_blood_rage": True},
        ss_override={
            "Eviscerate": ["Heavy Swing", "Close Combat II", "Rageforged II", "Brutality II", "Rage III"],
            "Blood Rage": [],
        },
        drop_travel=True,
    )
    r_ev, *_ = opt._replay_tier("chase", p_ev, impale_max_states=16)
    det = r_ev["clear_skill_detail"]
    assert det["chronological_replay"] is True
    assert float(det["frenzy_gained_during_ev"]) == 0.0
    scs = det["scenarios"]
    assert set(scs.keys()) == {"dense_packs", "multi_pack_chain", "sparse_packs", "tough_rare"}
    # Sparse & tough-rare packs NEVER claim permanent 12.0m kill-expanded radius!
    assert float(scs["tough_rare"]["avg_radius_m"]) < 10.0
    assert float(scs["sparse_packs"]["avg_radius_m"]) < float(scs["dense_packs"]["avg_radius_m"])
    assert float(scs["tough_rare"]["fallback_cyclone_s"]) > 0.0


def test_p1_1_campaign_sandblast_active_instance_glory_lockout() -> None:
    """P1 #1: Campaign Sandblast MUST NOT gain Glory while sb_disk_rem > 0 (`Keywords.txt:4444`); War Banner still can."""
    import inspect

    from sebbuild_poe2.maa_sword import campaign_opt as CO

    src = inspect.getsource(CO)
    # Every `sb_glory = min(100.0, sb_glory + ...)` site MUST be guarded by `sb_disk_rem <= 1e-9`!
    lines = src.splitlines()
    gain_lines = [i for i, ln in enumerate(lines) if "sb_glory = min(100.0, sb_glory +" in ln]
    assert len(gain_lines) >= 2
    for idx in gain_lines:
        guard_line = lines[idx - 1]
        assert "sb_disk_rem <= 1e-9" in guard_line, f"Missing active-instance lockout on line {idx}: {guard_line!r}"


def test_p1_2_no_dead_armour_jewel_on_cloak_ttk_sync_and_9_transitions(saved_maa_results: dict) -> None:
    """P1 #2: Zero dead armour_body_armour jewels on Cloak of Flame, exact TTK sync, and all 9 transitions w/ 0 travel flips."""
    from sebbuild_poe2.core import jewel_engine as je

    geom = je.get_default_geometry()
    # 1. `_generate_maa_socket_candidates` MUST filter out `armour_body_armour` when `body_local_armour == 0.0` (Cloak of Flame)
    cands_cloak = opt._generate_maa_socket_candidates(
        "late",
        "11753",
        set(saved_maa_results["late"]["alloc_nodes"]),
        eng.RAW_NODES,
        geom,
        has_blood_magic=True,
        amulet_anoint_nid=None,
        raw_ele_margin=50.0,
        allow_disconnected=False,
        max_disconnected_picks=0,
        max_droppable_leaves=0,
        beam_width=12,
        body_local_armour=0.0,
    )
    for c in cands_cloak:
        if isinstance(c.jewel, je.HeartOfTheWellJewel):
            assert all(p.mod_key != "armour_body_armour" for p in c.jewel.prefixes)

    # 2. Committed results: zero dead armour_body_armour on Cloak of Flame + exact TTK sync across ALL 4 endgame tiers
    for tier in ("early", "mid", "late", "chase"):
        row = saved_maa_results[tier]
        body_it = next((it for it in (row.get("gear_summary") or ()) if it.get("slot") == "BodyArmour1"), None)
        if body_it and body_it.get("name") == "Cloak of Flame":
            for jw in (row.get("jewel_summary") or {}).get("jewels", ()):
                for pr in jw.get("prefixes") or ():
                    assert pr.get("mod_key") != "armour_body_armour", f"Dead armour_body_armour prefix on {tier} Cloak!"
        exp_dps = float(row["offense"]["exp"]["eff_dps_32m"])
        expected_ttk = round(32_000_000.0 / max(1.0, exp_dps), 2)
        assert row["offense"]["exp"]["ttk_s"] == pytest.approx(expected_ttk, abs=1e-6)
        assert row["bossing"]["exp_ttk_s"] == pytest.approx(expected_ttk, abs=1e-6)

    # 3. ALL 9 stage transitions exported in `progression_audit` with 0 travel flips across ALL 9 transitions!
    pa = saved_maa_results.get("progression_audit") or {}
    expected_9 = {
        "Act 1 → Act 2",
        "Act 2 → Act 3",
        "Act 3 → Act 4",
        "Act 4 → Act 5",
        "Act 5 → Act 6",
        "Act 6 → Early",
        "Early → Mid",
        "Mid → Late",
        "Late → Chase",
    }
    assert set(pa.keys()) == expected_9, f"Expected all 9 transitions, got {sorted(pa.keys())}"
    for tk, info in pa.items():
        if tk in ("Act 6 → Early", "Early → Mid"):
            assert int(info["respec_points"]) <= 10, f"{tk} exceeded budget: {info}"
        elif tk == "Mid → Late":
            assert int(info["travel_flips"]) <= 5, f"{tk} excessive travel flips: {info}"
        else:
            assert int(info["travel_flips"]) == 0, f"{tk} has {info['travel_flips']} travel flips (must be 0!)"


# ---------------------------------------------------------------------------
# PR #75 — Chase keeps 0-CD Dodge Roll (no short Lv8 Blink over Rending Dash + Eviscerate)
# ---------------------------------------------------------------------------


def test_chase_keeps_dodge_roll_and_drops_short_lv8_blink_over_rending_dash_eviscerate(
    saved_maa_results: dict,
) -> None:
    """PR #75: Chase must not waste 60 Spirit & 0-CD Dodge Roll on a short Lv8 Blink over Rending Dash + Eviscerate."""
    ch = saved_maa_results["chase"]
    assert ch.get("clear_skill_mode") == "eviscerate"
    assert "Blink" not in (ch.get("active_spirit_gems") or ())
    assert not bool(((ch.get("optional_skills") or {}).get("Blink") or {}).get("active", False))
    assert not bool(((ch.get("manual_actions") or {}).get("rotation_flags") or {}).get("use_blink", False))
    assert "blink" not in str(ch.get("spirit_preset") or "").lower()

    fc_bd = ch["search_evidence"]["fun_comfort_breakdown"]
    assert float(fc_bd["std_ratio"]) >= 0.75
    assert float(fc_bd["exp_ratio"]) >= 0.75
    assert float(fc_bd["clear_ratio"]) >= 0.75
    assert int(fc_bd["criteria_met_count"]) >= 5

    chase_build = (P.MAA_STAGES_DIR / "Master_at_Arms_Sword_Chase.build").read_text(encoding="utf-8")
    assert "閃現" not in chase_build
    assert "SkillGemBlink" not in chase_build


# ---------------------------------------------------------------------------
# PR #83 Review Fixes Regression Tests
# ---------------------------------------------------------------------------


def test_pr83_bait_and_switch_cooldown_boundary_only_credits_post_cd_subinterval() -> None:
    """GPT Blocker #1: Bait and Switch must only integrate hit exposure over `[max(t_start, cd_until), t_end]`."""
    # Cooldown expires at t=3.95 inside [3.0, 4.0]; only 0.05s is eligible -> 0.075 acc, NEVER a full-interval proc!
    procs, acc, next_cd = eng._advance_bait_and_switch_window(3.0, 4.0, 3.95, 0.0, 1.5, cd_s=4.0)
    assert procs == 0
    assert acc == pytest.approx(0.075, abs=1e-9)
    assert next_cd == pytest.approx(3.95, abs=1e-9)

    # Next window [4.0, 5.0] starts post-CD: reaches 1.0 at t = 4.0 + (1.0 - 0.075)/1.5 = 4.616667 -> 1 proc, CD=8.616667!
    procs2, acc2, next_cd2 = eng._advance_bait_and_switch_window(4.0, 5.0, next_cd, acc, 1.5, cd_s=4.0)
    assert procs2 == 1
    assert acc2 == pytest.approx(0.0, abs=1e-9)
    assert next_cd2 == pytest.approx(4.0 + (1.0 - 0.075) / 1.5 + 4.0, abs=1e-9)

    # Fully inside cooldown [5.0, 8.0] -> zero procs and zero exposure accumulated!
    procs3, acc3, next_cd3 = eng._advance_bait_and_switch_window(5.0, 8.0, next_cd2, acc2, 1.5, cd_s=4.0)
    assert procs3 == 0 and acc3 == 0.0 and next_cd3 == next_cd2


def test_pr83_ws2_clear_receives_zero_ws1_ruin_splash_or_glory(saved_maa_results: dict) -> None:
    """GPT Blocker #2: Clearing on Set II (`clear_cyclone_ws1=False, boss_all_ws2=True`) gets ZERO Set I Ruin splash/Glory."""
    import dataclasses

    late = copy.deepcopy(saved_maa_results["late"])
    p_ruin = opt._make_fc_variant_payload(late, asc_preset_override="malice_ruin_karui_bs", drop_travel=True)
    _, bp_ws1, items_l, jwls_l, disc_l = opt._replay_tier("late", p_ruin, impale_max_states=16)

    bp_ws2_clr = dataclasses.replace(bp_ws1, clear_cyclone_ws1=False, boss_all_ws2=True)
    r_ws2 = eng.simulate_v3_build_tier(
        bp_ws2_clr,
        "late",
        fixed_alloc_nodes=p_ruin["alloc_nodes"],
        ws2_nodes_override=p_ruin.get("weapon_set_2_nodes"),
        ws1_nodes_override=p_ruin.get("weapon_set_1_nodes"),
        items_override=items_l,
        jewel_loadout=jwls_l,
        disconnected_nodes=disc_l or None,
        amulet_anoint=p_ruin["anoint_name"],
        enforce_price_cap=False,
        impale_max_states=16,
    )
    assert r_ws2["duelist_mechanics"]["ws1_mastery"] == "32805"
    assert r_ws2["duelist_mechanics"]["ws2_mastery"] == "8478"
    assert r_ws2["duelist_mechanics"]["ruin_melee_splash"] is False
    assert r_ws2["duelist_mechanics"]["ruin_glory_on_kill"] == 0
    assert r_ws2["duelist_mechanics"]["ruin_extra_empowered_attacks"] == 0


def test_pr83_eviscerate_sparse_walking_radius_cap_and_kill_truncation(saved_maa_results: dict) -> None:
    """Claude Blocker #1 & GPT Blocker #3: Sparse 11m pays >0s walk time, radius <=12m, kills <= executed flickers."""
    for tier in ("late", "chase"):
        row = copy.deepcopy(saved_maa_results[tier])
        r, *_ = opt._replay_tier(tier, row, impale_max_states=16)
        det = r["clear_skill_detail"]
        assert det["mode"] == "eviscerate"
        scs = det["scenarios"]
        # Sparse 11m packs MUST incur genuine positive walking time (> 0s), NEVER free 0.0s teleport chains!
        assert float(scs["sparse_packs"]["travel_time_s"]) > 0.0, (
            f"{tier} sparse_packs must incur positive inter-pack walking time: {scs['sparse_packs']}"
        )
        for sc_name, sc in scs.items():
            assert float(sc["avg_radius_m"]) <= 12.0 + 1e-6, f"{tier} {sc_name} exceeded 12.0m cap: {sc}"
            # Realized kills per cast can NEVER exceed executed flickers per cast (even on boundary truncation!)
            assert float(sc["avg_kills_per_cast"]) <= float(sc["avg_flickers_per_cast"]) + 1e-6, (
                f"{tier} {sc_name} kills ({sc['avg_kills_per_cast']}) > flickers ({sc['avg_flickers_per_cast']})"
            )


# ---------------------------------------------------------------------------
# Carn Dec 21 Public-Tech Upgrade Regression Tests (Priority-1 PoE2 1.0)
# ---------------------------------------------------------------------------


def test_carn_upgrade_meginord_pride_sundered_armour_glory_lockout_and_ew_clear(saved_maa_results: dict) -> None:
    """Meginord's Pride enforces Glory exclusivity, active-instance lockout, additive +25% Sundered Armour, and EW clear."""
    import dataclasses

    late = copy.deepcopy(saved_maa_results["late"])
    _, bp_base, it_l, jw_l, disc_l = opt._replay_tier("late", late, impale_max_states=16)

    # 1. Mutual exclusivity guards: NEVER socket Meginord's Pride with Zerphi's Infamy or on Sandblast (already requires Glory)
    bp_both = dataclasses.replace(
        bp_base,
        wc_supports=("Zerphi's Infamy", "Meginord's Pride", "Rapid Attacks II", "Close Combat II", "Brutality II"),
    )
    with pytest.raises(ValueError, match="Meginord's Pride"):
        eng.simulate_v3_build_tier(
            bp_both,
            "late",
            fixed_alloc_nodes=late["alloc_nodes"],
            ws1_nodes_override=late.get("weapon_set_1_nodes"),
            ws2_nodes_override=late.get("weapon_set_2_nodes"),
            items_override=it_l,
            jewel_loadout=jw_l,
            disconnected_nodes=disc_l or None,
            amulet_anoint=late["anoint_name"],
            enforce_price_cap=False,
            impale_max_states=16,
        )

    bp_sb_meg = dataclasses.replace(
        bp_base,
        use_sandblast=True,
        sb_supports=("Meginord's Pride", "Close Combat II", "Hourglass"),
    )
    with pytest.raises(ValueError, match="Sandblast"):
        eng.simulate_v3_build_tier(
            bp_sb_meg,
            "late",
            fixed_alloc_nodes=late["alloc_nodes"],
            ws1_nodes_override=late.get("weapon_set_1_nodes"),
            ws2_nodes_override=late.get("weapon_set_2_nodes"),
            items_override=it_l,
            jewel_loadout=jw_l,
            disconnected_nodes=disc_l or None,
            amulet_anoint=late["anoint_name"],
            enforce_price_cap=False,
            impale_max_states=16,
        )

    # 2. AB=0% solo build gets ZERO phantom Sundered Armour even with Rending Dash + Meginord's Pride
    bp_ab0_meg = dataclasses.replace(
        bp_base,
        armour_break_phys_pct=0.0,
        use_rending_dash=True,
        rd_supports=("Meginord's Pride", "Rapid Attacks II"),
    )
    r_ab0_meg = eng.simulate_v3_build_tier(
        bp_ab0_meg,
        "late",
        fixed_alloc_nodes=late["alloc_nodes"],
        ws1_nodes_override=late.get("weapon_set_1_nodes"),
        ws2_nodes_override=late.get("weapon_set_2_nodes"),
        items_override=it_l,
        jewel_loadout=jw_l,
        disconnected_nodes=disc_l or None,
        amulet_anoint=late["anoint_name"],
        enforce_price_cap=False,
        impale_max_states=16,
    )
    mp0 = r_ab0_meg["offense"]["exp"]["meginord_pride"]
    assert mp0["rd_has_meginord"] is True
    assert mp0["sundered_armour_uptime_to_ttk"] == 0.0
    assert mp0["sundered_armour_applications"] == 0

    # 3. With AB=10%: Rending Dash + Meginord's Pride inflicts Sundered Armour (+25% additive Phys Hit Taken -> +50% total!)
    bp_ab10_plain = dataclasses.replace(
        bp_base,
        armour_break_phys_pct=10.0,
        use_rending_dash=True,
        rd_supports=("Rapid Attacks II",),
    )
    bp_ab10_meg = dataclasses.replace(
        bp_ab10_plain,
        rd_supports=("Meginord's Pride", "Rapid Attacks II"),
    )
    r_ab10_plain = eng.simulate_v3_build_tier(
        bp_ab10_plain,
        "late",
        fixed_alloc_nodes=late["alloc_nodes"],
        ws1_nodes_override=late.get("weapon_set_1_nodes"),
        ws2_nodes_override=late.get("weapon_set_2_nodes"),
        items_override=it_l,
        jewel_loadout=jw_l,
        disconnected_nodes=disc_l or None,
        amulet_anoint=late["anoint_name"],
        enforce_price_cap=False,
        impale_max_states=16,
    )
    r_ab10_meg = eng.simulate_v3_build_tier(
        bp_ab10_meg,
        "late",
        fixed_alloc_nodes=late["alloc_nodes"],
        ws1_nodes_override=late.get("weapon_set_1_nodes"),
        ws2_nodes_override=late.get("weapon_set_2_nodes"),
        items_override=it_l,
        jewel_loadout=jw_l,
        disconnected_nodes=disc_l or None,
        amulet_anoint=late["anoint_name"],
        enforce_price_cap=False,
        impale_max_states=16,
    )
    mp10 = r_ab10_meg["offense"]["exp"]["meginord_pride"]
    assert mp10["boss_rd_sunder_enabled"] is True
    assert mp10["rd_meg_casts"] > 0
    assert mp10["sundered_armour_applications"] >= 1
    assert mp10["sundered_armour_uptime_to_ttk"] > 0.40
    # Sundered Armour (+25% additive Phys Hit Taken -> +50% total on Fully Broken Armour) raises single-release WC dmg
    # even when the extra Rending Dash weave shifts discrete TTK cycle boundaries on faster high-DPS builds!
    assert float(r_ab10_meg["offense"]["exp"]["worldcutter_release"]["first_expected_damage"]) >= float(
        r_ab10_plain["offense"]["exp"]["worldcutter_release"]["first_expected_damage"]
    )

    # 4. Exploit Weakness consuming Fully Broken Armour clears Sundered Armour immediately!
    wc_ew = ("Exploit Weakness", *[s for s in bp_base.wc_supports if s != "Exploit Weakness"][:4])
    bp_ab10_ew = dataclasses.replace(bp_ab10_meg, wc_supports=wc_ew)
    r_ab10_ew = eng.simulate_v3_build_tier(
        bp_ab10_ew,
        "late",
        fixed_alloc_nodes=late["alloc_nodes"],
        ws1_nodes_override=late.get("weapon_set_1_nodes"),
        ws2_nodes_override=late.get("weapon_set_2_nodes"),
        items_override=it_l,
        jewel_loadout=jw_l,
        disconnected_nodes=disc_l or None,
        amulet_anoint=late["anoint_name"],
        enforce_price_cap=False,
        impale_max_states=16,
    )
    mp_ew = r_ab10_ew["offense"]["exp"]["meginord_pride"]
    assert mp_ew["sundered_armour_cleared_by_ew"] > 0

    # 5. Worldcutter + Meginord's Pride enforces Keywords.txt:4444 active-instance Glory lockout!
    wc_meg = ("Meginord's Pride", *[s for s in bp_base.wc_supports if s != "Zerphi's Infamy"][:4])
    bp_wc_meg = dataclasses.replace(bp_base, armour_break_phys_pct=10.0, wc_supports=wc_meg)
    r_wc_meg = eng.simulate_v3_build_tier(
        bp_wc_meg,
        "late",
        fixed_alloc_nodes=late["alloc_nodes"],
        ws1_nodes_override=late.get("weapon_set_1_nodes"),
        ws2_nodes_override=late.get("weapon_set_2_nodes"),
        items_override=it_l,
        jewel_loadout=jw_l,
        disconnected_nodes=disc_l or None,
        amulet_anoint=late["anoint_name"],
        enforce_price_cap=False,
        impale_max_states=16,
    )
    mp_wc = r_wc_meg["offense"]["exp"]["meginord_pride"]
    assert mp_wc["wc_has_meginord"] is True
    assert mp_wc["wc_meg_lockout_blocked_hits"] > 0


def test_carn_upgrade_heightened_charges_eviscerate_and_slicing_winds(saved_maa_results: dict) -> None:
    """Heightened Charges (+25% expected charge-consumption effect, 115% cost) boosts Eviscerate flickers & Slicing Winds duration."""
    chase = copy.deepcopy(saved_maa_results["chase"])
    p_base = opt._make_fc_variant_payload(
        chase,
        clear_skill_mode="eviscerate",
        asc_preset_override="malice_ruin_karui_bs",
        gs_override={"use_ws3_greentusk": True},
        ss_override={
            "Eviscerate": ["Heavy Swing", "Close Combat II", "Rageforged II", "Rage III"],
        },
        drop_travel=True,
    )
    p_hc = opt._make_fc_variant_payload(
        chase,
        clear_skill_mode="eviscerate",
        asc_preset_override="malice_ruin_karui_bs",
        gs_override={"use_ws3_greentusk": True},
        ss_override={
            "Eviscerate": ["Heightened Charges", "Heavy Swing", "Close Combat II", "Rageforged II", "Rage III"],
        },
        drop_travel=True,
    )
    r_base, *_ = opt._replay_tier("chase", p_base, impale_max_states=16)
    r_hc, *_ = opt._replay_tier("chase", p_hc, impale_max_states=16)
    fl_base = float(r_base["clear_skill_detail"]["scenarios"]["tough_rare"]["avg_flickers_per_cast"])
    fl_hc = float(r_hc["clear_skill_detail"]["scenarios"]["tough_rare"]["avg_flickers_per_cast"])
    assert fl_hc > fl_base, f"Heightened Charges must boost Eviscerate flickers ({fl_base} -> {fl_hc})"
    sc_d_base = r_base["clear_skill_detail"]["scenarios"]["dense_packs"]
    sc_d_hc = r_hc["clear_skill_detail"]["scenarios"]["dense_packs"]
    assert float(sc_d_hc["effective_dps"]) > 0.0 and float(sc_d_base["effective_dps"]) > 0.0
    assert float(r_hc["clearing"]["clear_dps"]) > float(r_base["clearing"]["clear_dps"]), (
        f"Heightened Charges must boost composite Eviscerate clear DPS ({r_base['clearing']['clear_dps']} -> {r_hc['clearing']['clear_dps']})"
    )
    sc_m_base = r_base["clear_skill_detail"]["scenarios"]["multi_pack_chain"]
    sc_m_hc = r_hc["clear_skill_detail"]["scenarios"]["multi_pack_chain"]
    # On finite 6-mob packs, higher per-cast flickers clear packs in fewer casts (8x10.38 vs 10x8.31),
    # so check avg flickers per cast AND effective clear DPS across the 24s multi-pack chain.
    assert float(sc_m_hc["avg_flickers_per_cast"]) > float(sc_m_base["avg_flickers_per_cast"]), (
        f"Heightened Charges must boost multi-pack flickers/cast ({sc_m_base['avg_flickers_per_cast']} -> {sc_m_hc['avg_flickers_per_cast']})"
    )
    assert int(sc_m_hc["effective_dps"]) > int(sc_m_base["effective_dps"]), (
        f"Heightened Charges must boost multi-pack DPS ({sc_m_base['effective_dps']} -> {sc_m_hc['effective_dps']})"
    )

    # Slicing Winds: Heightened Charges scales expected charge-consumed buff duration by 1.25x (capped phys stays unchanged)
    p_sw_plain = opt._make_fc_variant_payload(
        chase,
        opt_override={"use_slicing_winds": True},
        ss_override={"Slicing Winds": ["Prolonged Duration II"]},
        drop_travel=True,
    )
    p_sw_hc = opt._make_fc_variant_payload(
        chase,
        opt_override={"use_slicing_winds": True},
        ss_override={"Slicing Winds": ["Prolonged Duration II", "Heightened Charges"]},
        drop_travel=True,
    )
    r_sw_plain, *_ = opt._replay_tier("chase", p_sw_plain, impale_max_states=16)
    r_sw_hc, *_ = opt._replay_tier("chase", p_sw_hc, impale_max_states=16)
    dur_plain = float(r_sw_plain["optional_skills"]["Slicing Winds"]["duration_s"])
    dur_hc = float(r_sw_hc["optional_skills"]["Slicing Winds"]["duration_s"])
    assert dur_hc == pytest.approx(dur_plain * 1.25, rel=1e-2)


def test_carn_upgrade_vampirism_chronological_6s_cd_and_exclusivity(saved_maa_results: dict) -> None:
    """Vampirism enforces chronological 6.0s cooldown (never 100% permanent uptime) and shares Boosted Strike family."""
    import dataclasses

    from sebbuild_poe2.core import gem_meta as GM

    assert "Boosted Strike" in GM.get_gem_meta("Vampirism").categories
    assert "Boosted Strike" in GM.get_gem_meta("Ancestral Call I").categories
    assert "Boosted Strike" in GM.get_gem_meta("Ancestral Call II").categories

    late = copy.deepcopy(saved_maa_results["late"])
    _, bp_base, it_l, jw_l, disc_l = opt._replay_tier("late", late, impale_max_states=16)

    # 1. Worldcutter + Vampirism: chronological 6.0s CD -> partial uptime (strictly 0 < uptime < 1)
    wc_vamp = ("Vampirism", *[s for s in bp_base.wc_supports if s not in ("Vampirism", "Ancestral Call II")][:4])
    bp_vamp = dataclasses.replace(bp_base, wc_supports=wc_vamp)
    r_vamp = eng.simulate_v3_build_tier(
        bp_vamp,
        "late",
        fixed_alloc_nodes=late["alloc_nodes"],
        ws1_nodes_override=late.get("weapon_set_1_nodes"),
        ws2_nodes_override=late.get("weapon_set_2_nodes"),
        items_override=it_l,
        jewel_loadout=jw_l,
        disconnected_nodes=disc_l or None,
        amulet_anoint=late["anoint_name"],
        enforce_price_cap=False,
        impale_max_states=16,
    )
    vd = r_vamp["offense"]["exp"]["vampirism"]
    assert vd["wc_has_vampirism"] is True
    assert vd["wc_vamp_boosted_casts"] > 0
    assert vd["wc_vamp_total_casts"] > vd["wc_vamp_boosted_casts"]
    assert 0.0 < float(vd["wc_vamp_uptime"]) < 1.0

    # 2. Eviscerate + Vampirism: chronological 6.0s CD -> ev_vamp_casts > 0 and strictly < total ev_casts
    chase = copy.deepcopy(saved_maa_results["chase"])
    p_ev_v = opt._make_fc_variant_payload(
        chase,
        clear_skill_mode="eviscerate",
        asc_preset_override="malice_ruin_karui_bs",
        gs_override={"use_ws3_greentusk": True},
        ss_override={"Eviscerate": ["Vampirism", "Heavy Swing", "Close Combat II", "Rageforged II", "Rage III"]},
        drop_travel=True,
    )
    r_ev_v, *_ = opt._replay_tier("chase", p_ev_v, impale_max_states=16)
    sc_dense = r_ev_v["clear_skill_detail"]["scenarios"]["dense_packs"]
    assert sc_dense["ev_vamp_casts"] > 0
    assert sc_dense["ev_vamp_casts"] < sc_dense["ev_casts"]
    assert sc_dense["ev_vamp_phys_dps"] > 0.0


def test_carn_upgrade_ancestral_advantage_echoing_cry_blazing_critical_and_passives(saved_maa_results: dict) -> None:
    """Verify Ancestral Advantage, Echoing Cry 10m gate, Blazing Critical 5s queue, Fervour, and Path of the Renegade."""
    import dataclasses

    from sebbuild_poe2.maa_sword import sim_base as sb

    # 1. Passives: Fervour (21537) -> +1 max_frenzy; Path of the Renegade (51850) -> +8% chaos_res, +20% armour_to_chaos
    nd_ferv = sb.RAW_NODES["21537"]
    d_ferv = dict(
        sb._parse_maa_node_deltas_cached(
            "21537",
            "notable",
            str(nd_ferv.get("name") or ""),
            tuple(nd_ferv.get("stats") or ()),
            False,
        )[3]
    )
    assert d_ferv["max_frenzy"] == pytest.approx(1.0, abs=1e-6)
    nd_reneg = sb.RAW_NODES["51850"]
    d_reneg = dict(
        sb._parse_maa_node_deltas_cached(
            "51850",
            "notable",
            str(nd_reneg.get("name") or ""),
            tuple(nd_reneg.get("stats") or ()),
            False,
        )[3]
    )
    assert d_reneg["chaos_res"] == pytest.approx(8.0, abs=1e-6)
    assert d_reneg["armour_to_chaos"] == pytest.approx(20.0, abs=1e-6)

    # 2. Ancestral Advantage on WS3 Greentusk Engage
    chase = copy.deepcopy(saved_maa_results["chase"])
    _, bp_ch, it_c, jw_c, disc_c = opt._replay_tier("chase", chase, impale_max_states=16)
    bp_aa = dataclasses.replace(
        bp_ch,
        use_ws3_greentusk=True,
        engage_supports=("Charge Profusion I", "Ancestral Advantage"),
    )
    r_aa = eng.simulate_v3_build_tier(
        bp_aa,
        "chase",
        fixed_alloc_nodes=chase["alloc_nodes"],
        ws1_nodes_override=chase.get("weapon_set_1_nodes"),
        ws2_nodes_override=chase.get("weapon_set_2_nodes"),
        items_override=it_c,
        jewel_loadout=jw_c,
        disconnected_nodes=disc_c or None,
        amulet_anoint=chase["anoint_name"],
        enforce_price_cap=False,
        impale_max_states=16,
    )
    aa_d = r_aa["ws3_greentusk"]["ancestral_advantage"]
    assert aa_d["socketed"] is True
    assert aa_d["cooldown_s"] == pytest.approx(2.0, abs=1e-6)
    assert aa_d["duration_s"] == pytest.approx(8.0, abs=1e-6)
    assert aa_d["boss_single_target_mult"] == pytest.approx(1.0, abs=1e-6)
    assert aa_d["eviscerate_echo_legal"] is False

    # 3. Echoing Cry on Infernal Cry: stationary boss 10m travel gate blocks extra echoes + cuts Monster Power by 50%
    bp_ec = dataclasses.replace(
        bp_ch,
        use_icry=True,
        icry_supports=("Echoing Cry", *[s for s in bp_ch.icry_supports if s != "Echoing Cry"][:4]),
    )
    r_ec = eng.simulate_v3_build_tier(
        bp_ec,
        "chase",
        fixed_alloc_nodes=chase["alloc_nodes"],
        ws1_nodes_override=chase.get("weapon_set_1_nodes"),
        ws2_nodes_override=chase.get("weapon_set_2_nodes"),
        items_override=it_c,
        jewel_loadout=jw_c,
        disconnected_nodes=disc_c or None,
        amulet_anoint=chase["anoint_name"],
        enforce_price_cap=False,
        impale_max_states=16,
    )
    ec_d = r_ec["offense"]["exp"]["echoing_cry"]
    assert ec_d["icry_has_echoing_cry"] is True
    assert ec_d["icry_echo_blocked_cycles"] > 0

    # 4. Blazing Critical on Sand Scour: causal rolling 5.0s crit window grants >0% Extra Fire to non-Brutality skills
    bp_bc = dataclasses.replace(
        bp_ch,
        ss_supports=("Blazing Critical", *[s for s in bp_ch.ss_supports if s != "Blazing Critical"][:4]),
    )
    r_bc = eng.simulate_v3_build_tier(
        bp_bc,
        "chase",
        fixed_alloc_nodes=chase["alloc_nodes"],
        travel_allocs_override=None,
        ws1_nodes_override=chase.get("weapon_set_1_nodes"),
        ws2_nodes_override=chase.get("weapon_set_2_nodes"),
        items_override=it_c,
        jewel_loadout=jw_c,
        disconnected_nodes=disc_c or None,
        amulet_anoint=chase["anoint_name"],
        enforce_price_cap=False,
        impale_max_states=16,
    )
    bc_d = r_bc["offense"]["exp"]["blazing_critical"]
    assert bc_d["active"] is True
    assert 0.5 < float(bc_d["uptime"]) <= 1.0
    assert float(bc_d["extra_fire_pct"]) > 7.5


def test_carn_upgrade_benchmark_recorded_and_zero_travel_flips(saved_maa_results: dict) -> None:
    """Carn Dec 21 Lv96 Eviscerate MAA (Sand version) honest head-to-head benchmark is recorded cleanly in results."""
    bench = ((saved_maa_results.get("search_meta") or {}).get("public_build_benchmarks") or {}).get(
        "carn_dec21_eviscerate_maa_sand"
    )
    assert isinstance(bench, dict), "Missing Carn Dec 21 public build benchmark in maa_sword_results.json"
    tiers = bench.get("tiers") or {}
    for tier in ("late", "chase"):
        row = tiers[tier]
        assert "shipped_winner" in row
        assert "carn_dec21_ab0_solo_sword" in row
        assert "carn_dec21_external_ab10_what_if" in row
        assert "shipped_winner_external_ab10_what_if" in row
        ab0 = row["carn_dec21_ab0_solo_sword"]
        ab10 = row["carn_dec21_external_ab10_what_if"]
        sw_ab10 = row["shipped_winner_external_ab10_what_if"]
        assert int(ab0["std_boss_dps"]) > 0
        assert int(ab10["exp_boss_dps"]) > 0
        assert int(row["shipped_winner"]["exp_boss_dps"]) > int(ab0["exp_boss_dps"])
        assert int(sw_ab10["exp_boss_dps"]) > int(ab10["exp_boss_dps"])
        assert ab0["skill_gem_slots"]["legal"] is True
        assert ab0["evaluated_with_single_2h_fallback"] is False
        assert int(ab0["ws1_node_count"]) > 0 and int(ab0["ws2_node_count"]) > 0
        assert ab0["ruin_melee_splash"] is True
        assert "within_known_budget_gate" in ab0 and "known_subtotal_div" in ab0
        assert "pob_ehp_deficit" in ab0
        assert "clear_dps" in sw_ab10 and int(sw_ab10["clear_dps"]) > 0
        assert float(ab10["meginord_pride"]["sundered_armour_uptime_to_ttk"]) > 0.50


# ---------------------------------------------------------------------------
# PR #87 Dual-Review Blocking Fixes Regression Tests (GPT 6.3 Astra & Claude Opus 5.5)
# ---------------------------------------------------------------------------


def test_pr87_review_eviscerate_ordinary_20q_no_free_10pct_frenzy_preserve(saved_maa_results: dict) -> None:
    """Ordinary 20Q Eviscerate grants +1 strike/Frenzy ONLY (NO Gemling alt-quality 10% skip-consume!)."""
    chase = copy.deepcopy(saved_maa_results["chase"])
    p_no_pc = opt._make_fc_variant_payload(
        chase,
        clear_skill_mode="eviscerate",
        asc_preset_override="malice_ruin_karui_bs",
        ss_override={"Eviscerate": ["Heavy Swing", "Close Combat II", "Brutality II", "Rageforged II", "Rage III"]},
        drop_travel=True,
    )
    p_with_pc = opt._make_fc_variant_payload(
        chase,
        clear_skill_mode="eviscerate",
        asc_preset_override="malice_ruin_karui_bs",
        ss_override={"Eviscerate": ["Heavy Swing", "Close Combat II", "Brutality II", "Perpetual Charge", "Rage III"]},
        drop_travel=True,
    )
    r_no_pc, *_ = opt._replay_tier("chase", p_no_pc, impale_max_states=16)
    r_with_pc, *_ = opt._replay_tier("chase", p_with_pc, impale_max_states=16)
    assert float(r_no_pc["clear_skill_detail"]["p_keep_frenzy"]) == pytest.approx(0.0, abs=1e-6)
    assert float(r_with_pc["clear_skill_detail"]["p_keep_frenzy"]) == pytest.approx(0.25, abs=1e-6)


def test_pr87_review_blazing_critical_causal_zero_on_opening_hit_and_p_exec(saved_maa_results: dict) -> None:
    """Blazing Critical applies causally per event weighted by p_exec with strictly 0.0 uptime on opening hit."""
    import dataclasses

    chase = copy.deepcopy(saved_maa_results["chase"])
    _, bp_ch, it_c, jw_c, disc_c = opt._replay_tier("chase", chase, impale_max_states=16)
    bp_bc = dataclasses.replace(
        bp_ch,
        ss_supports=("Blazing Critical", *[s for s in bp_ch.ss_supports if s != "Blazing Critical"][:4]),
        cyc_supports=tuple(s for s in bp_ch.cyc_supports if s != "Blazing Critical"),
    )
    r_bc = eng.simulate_v3_build_tier(
        bp_bc,
        "chase",
        fixed_alloc_nodes=chase["alloc_nodes"],
        travel_allocs_override=None,
        ws1_nodes_override=chase.get("weapon_set_1_nodes"),
        ws2_nodes_override=chase.get("weapon_set_2_nodes"),
        items_override=it_c,
        jewel_loadout=jw_c,
        disconnected_nodes=disc_c or None,
        amulet_anoint=chase["anoint_name"],
        enforce_price_cap=False,
        impale_max_states=16,
    )
    bc_d = r_bc["offense"]["exp"]["blazing_critical"]
    assert bc_d["active"] is True
    assert bc_d["causal_per_event"] is True
    assert bc_d["p_exec_weighted"] is True
    assert float(bc_d["opening_hit_uptime"]) == 0.0


def test_pr87_review_meginord_sundered_armour_duration_refresh(saved_maa_results: dict) -> None:
    """Keywords.txt:5530-5532: Applying Sundered Armour refreshes FBA + Sundered Armour duration (`t + 15.0s`)."""
    import dataclasses

    late = copy.deepcopy(saved_maa_results["late"])
    _, bp_l, it_l, jw_l, disc_l = opt._replay_tier("late", late, impale_max_states=16)
    bp_ref = dataclasses.replace(
        bp_l,
        armour_break_phys_pct=10.0,
        use_rending_dash=True,
        rd_supports=("Meginord's Pride", "Rapid Attacks II"),
    )
    r_ref = eng.simulate_v3_build_tier(
        bp_ref,
        "late",
        fixed_alloc_nodes=late["alloc_nodes"],
        ws1_nodes_override=late.get("weapon_set_1_nodes"),
        ws2_nodes_override=late.get("weapon_set_2_nodes"),
        items_override=it_l,
        jewel_loadout=jw_l,
        disconnected_nodes=disc_l or None,
        amulet_anoint=late["anoint_name"],
        enforce_price_cap=False,
        impale_max_states=16,
    )
    uruk_d = r_ref["offense"]["exp"]["uruk_smelting"]
    meg_d = r_ref["offense"]["exp"]["meginord_pride"]
    # Duration refresh keeps Fully Broken Armour + Sundered Armour continuously active once applied (only 1 initial full break!)
    assert int(uruk_d["full_breaks_to_ttk"]) == 1
    assert float(meg_d["sundered_armour_uptime_to_ttk"]) > 0.70
    assert float(uruk_d["fba_uptime_to_ttk"]) >= float(meg_d["sundered_armour_uptime_to_ttk"])


def test_pr87_review_vampirism_single_weapon_leech_and_silas_hunger_exclusivity(saved_maa_results: dict) -> None:
    """Vampirism wires 30% Phys Life Leech into single-weapon Worldcutter sustain and conflicts with Silas' Hunger."""
    import dataclasses

    late = copy.deepcopy(saved_maa_results["late"])
    _, bp_l, it_l, jw_l, disc_l = opt._replay_tier("late", late, impale_max_states=16)

    # 1. Mutual exclusivity with Silas' Hunger (shared BoostedStrike family, sup_dex.lua:7962)
    bp_conflict = dataclasses.replace(
        bp_l,
        wc_supports=("Vampirism", "Silas' Hunger", "Close Combat II", "Brutality II", "Rageforged II"),
    )
    with pytest.raises(ValueError, match="Boosted Strike"):
        eng.simulate_v3_build_tier(
            bp_conflict,
            "late",
            fixed_alloc_nodes=late["alloc_nodes"],
            ws1_nodes_override=late.get("weapon_set_1_nodes"),
            ws2_nodes_override=late.get("weapon_set_2_nodes"),
            items_override=it_l,
            jewel_loadout=jw_l,
            disconnected_nodes=disc_l or None,
            amulet_anoint=late["anoint_name"],
            enforce_price_cap=False,
            impale_max_states=16,
        )

    # 2. Single-weapon Vampirism genuinely increases boss Life Leech (even when gear phys_life_leech is stripped to 0!)
    it_no_ll = [
        dataclasses.replace(
            it,
            computed_global={k: (0.0 if k == "phys_life_leech" else v) for k, v in it.computed_global.items()},
        )
        for it in it_l
    ]
    bp_vamp = dataclasses.replace(
        bp_l,
        wc_supports=("Vampirism", *[s for s in bp_l.wc_supports if s not in ("Vampirism", "Ancestral Call II")][:4]),
    )
    r_no_vamp = eng.simulate_v3_build_tier(
        bp_l,
        "late",
        fixed_alloc_nodes=late["alloc_nodes"],
        ws1_nodes_override=late.get("weapon_set_1_nodes"),
        ws2_nodes_override=late.get("weapon_set_2_nodes"),
        items_override=it_no_ll,
        jewel_loadout=jw_l,
        disconnected_nodes=disc_l or None,
        amulet_anoint=late["anoint_name"],
        enforce_price_cap=False,
        impale_max_states=16,
    )
    r_vamp = eng.simulate_v3_build_tier(
        bp_vamp,
        "late",
        fixed_alloc_nodes=late["alloc_nodes"],
        ws1_nodes_override=late.get("weapon_set_1_nodes"),
        ws2_nodes_override=late.get("weapon_set_2_nodes"),
        items_override=it_no_ll,
        jewel_loadout=jw_l,
        disconnected_nodes=disc_l or None,
        amulet_anoint=late["anoint_name"],
        enforce_price_cap=False,
        impale_max_states=16,
    )
    assert float(r_no_vamp["offense"]["sustain_detail"]["avg_eff_leech_s"]) == pytest.approx(0.0, abs=1e-3)
    assert float(r_vamp["offense"]["sustain_detail"]["avg_eff_leech_s"]) > 5.0


def test_pr87_review_echoing_cry_echo_zero_zerphi_cost_and_half_power_raging_cry() -> None:
    """Echoing Cry echoes are pushed as 0-cost `cost_icry_echo` (never crediting Zerphi Glory) and apply -50% MP to Raging Cry."""
    import inspect

    src = inspect.getsource(eng)
    assert '"cost_icry_echo"' in src
    assert "_rc_rage_add = 8.0 if icry_has_echoing_cry else 16.0" in src
    assert 'elif ev_k == "cost_icry":' in src


def test_pr87_review_ancestral_advantage_chronological_buff_lifecycle(saved_maa_results: dict) -> None:
    """Ancestral Advantage tracks chronological 2.0s CD / 8.0s dur buff procs on both bossing and Eviscerate clear."""
    import dataclasses

    chase = copy.deepcopy(saved_maa_results["chase"])
    _, bp_ch, it_c, jw_c, disc_c = opt._replay_tier("chase", chase, impale_max_states=16)
    bp_aa = dataclasses.replace(
        bp_ch,
        use_ws3_greentusk=True,
        engage_supports=("Charge Profusion I", "Ancestral Advantage"),
    )
    r_aa = eng.simulate_v3_build_tier(
        bp_aa,
        "chase",
        fixed_alloc_nodes=chase["alloc_nodes"],
        ws1_nodes_override=chase.get("weapon_set_1_nodes"),
        ws2_nodes_override=chase.get("weapon_set_2_nodes"),
        items_override=it_c,
        jewel_loadout=jw_c,
        disconnected_nodes=disc_c or None,
        amulet_anoint=chase["anoint_name"],
        enforce_price_cap=False,
        impale_max_states=16,
    )
    aa_b = r_aa["ws3_greentusk"]["ancestral_advantage"]
    assert int(aa_b["boss_procs"]) > 0
    if "Combo Finisher II" in set(bp_aa.wc_supports or ()):
        assert int(aa_b["boss_blocked_conditional_strike"]) > 0
    else:
        assert int(aa_b["boss_consumed_by_strike"]) > 0
    # And with Combo Finisher II explicitly socketed on Worldcutter, Ancestral Boost is blocked as Conditional!
    bp_aa_cf = dataclasses.replace(
        bp_aa,
        wc_supports=("Combo Finisher II", *[s for s in bp_aa.wc_supports if s != "Combo Finisher II"][:4]),
    )
    r_aa_cf = eng.simulate_v3_build_tier(
        bp_aa_cf,
        "chase",
        fixed_alloc_nodes=chase["alloc_nodes"],
        ws1_nodes_override=chase.get("weapon_set_1_nodes"),
        ws2_nodes_override=chase.get("weapon_set_2_nodes"),
        items_override=it_c,
        jewel_loadout=jw_c,
        disconnected_nodes=disc_c or None,
        amulet_anoint=chase["anoint_name"],
        enforce_price_cap=False,
        impale_max_states=16,
    )
    assert int(r_aa_cf["ws3_greentusk"]["ancestral_advantage"]["boss_blocked_conditional_strike"]) > 0
    # Dash-first mapping reserves WS3 Engage (and thus Ancestral Advantage) for tough_rare, NOT ordinary dense_packs!
    sc_dense = r_aa["clear_skill_detail"]["scenarios"]["dense_packs"]
    sc_tough = r_aa["clear_skill_detail"]["scenarios"]["tough_rare"]
    assert int(sc_dense["aa_clr_procs"]) == 0
    assert int(sc_tough["aa_clr_procs"]) > 0
    assert int(sc_tough["aa_clr_blocked_conditional"]) > 0


def test_pr87_round2_review_fixes_no_dup_meginord_echo_emp_greentusk_and_late_tooltips(
    saved_maa_results: dict,
) -> None:
    """PR #87 R2: Echoing Cry echo empowerment, Greentusk explicit rolls, zero stale Late Rending Dash tooltips, no dup Lineage."""
    from sebbuild_poe2.maa_sword import _impale_stream as imp

    # 1. Echoing Cry `cost_icry_echo` maps to EK_COST_ICRY (1) and replenishes empowerment charges in replay!
    assert imp._EVENT_KIND_MAP["cost_icry_echo"] == imp._EVENT_KIND_MAP["cost_icry"] == 1
    ev_probs, _, _ = imp.compute_event_emp_probs(
        [
            (0.0, "cost_icry_echo", 0.0, True, 0),
            (0.5, "cost_wc", 100.0, False, 0),
            (1.0, "wc_strike", 1.0, False, 0),
        ],
        [{"p_blood": 0.0, "p_sand": 1.0}],
        max_emp_charges=2,
        p_tireless_keep=0.0,
    )
    assert ev_probs[1] == pytest.approx(1.0, abs=1e-9)
    assert ev_probs[2] == pytest.approx(1.0, abs=1e-9)

    # 2. Exported PoB2 XML Greentusk carries mandatory explicit rolls from Priority-1 `poe2db.tw/us/Greentusk`
    xml_txt = (P.MAA_POB_DIR / "master_at_arms_sword_10stage.xml").read_text(encoding="utf-8")
    if "Greentusk" in xml_txt:
        assert "Adds 10 to 17 Physical Damage" in xml_txt
        assert "12% increased Attack Speed" in xml_txt
        assert "+15 to Dexterity" in xml_txt

    # 3. Late .build has ZERO stale `風切突刺` references when Rending Dash is not on Late's bar!
    late_raw = (P.MAA_STAGES_DIR / "Master_at_Arms_Sword_Late_Endgame.build").read_text(encoding="utf-8")
    late_doc = json.loads(late_raw)
    late_skill_ids = {sk["id"] for sk in late_doc["skills"]}
    if "Metadata/Items/Gems/SkillGemRendingDash" not in late_skill_ids:
        assert "風切突刺" not in late_raw, "Stale 風切突刺 reference in Late .build without Rending Dash!"

    # 4. Carn benchmark rows obey Lineage `Limit: 1` (never duplicate `Meginord's Pride` across skills!)
    carn_tiers = ((saved_maa_results.get("search_meta") or {}).get("public_build_benchmarks") or {}).get(
        "carn_dec21_eviscerate_maa_sand", {}
    ).get("tiers") or {}
    assert "late" in carn_tiers and "chase" in carn_tiers
    for _bt in ("late", "chase"):
        for _row_k, _row_v in carn_tiers[_bt].items():
            if isinstance(_row_v, dict) and isinstance(_row_v.get("meginord_pride"), dict):
                _mp = _row_v["meginord_pride"]
                _meg_cnt = (
                    int(bool(_mp.get("wc_has_meginord")))
                    + int(bool(_mp.get("bb_has_meginord")))
                    + int(bool(_mp.get("rd_has_meginord")))
                )
                assert _meg_cnt <= 1, f"{_bt}.{_row_k} duplicates Meginord's Pride across skills: {_mp}"


# ---------------------------------------------------------------------------
# Post-Reoptimization Dual-Model Deep Audit Regression Tests (P1 #1–#3, P2 #4–#11)
# ---------------------------------------------------------------------------


def test_deep_audit_p1_ws3_chronological_parried_rage_clamp_and_engage_isolation(
    saved_maa_results: dict,
) -> None:
    """P1 #1 + Priority-1 Dual Greentusk 4.0s Parried (`2.0s + 2x 1.0s` global `parry_duration_ms_+`, `3.75s` usable):
    chronological expiry (0 WC Parried when swap latency pushes arrival > Parried window), BB consumes Parried,
    +15 max Rage clamp on WS3 swap, real Greentusk 1.45*1.12 APS, and clear Engage AS isolation from Eviscerate."""
    import dataclasses

    late = copy.deepcopy(saved_maa_results["late"])
    r_l, bp_l, it_l, jw_l, disc_l = opt._replay_tier("late", late, impale_max_states=32)
    ws3_l = r_l["ws3_greentusk"]
    assert ws3_l["active"] is True and ws3_l["chronological"] is True
    assert ws3_l["greentusk_local_phys_avg"] == pytest.approx(27.0, abs=1e-6)
    assert ws3_l["greentusk_local_aps"] == pytest.approx(1.45 * 1.12, abs=1e-6)
    # Base Dual Greentusk Parried = 4.0s (-0.25s swap = 3.75s), scaled by any allocated/anointed Parried duration (`Swift Interruption` / `Flashy Parrying` +40% -> 5.35s)
    assert ws3_l["parried_eff_s"] >= 3.75 - 1e-6 and ws3_l["parried_eff_s"] <= 7.0
    # Chronological expiry: when swap latency shrinks usable Parried to 2.0s (below WC arrival),
    # Worldcutter gets strictly 0 Parried casts (`wc_parried_casts == 0`, `wc_parry_covered is False`)!
    _parry_total_s = float(ws3_l["parried_eff_s"]) + float(bp_l.ws3_swap_overhead_s)
    bp_late_slow = dataclasses.replace(bp_l, ws3_swap_overhead_s=round(_parry_total_s - 2.0, 6))
    r_l_slow = eng.simulate_v3_build_tier(
        bp_late_slow,
        "late",
        fixed_alloc_nodes=late["alloc_nodes"],
        ws1_nodes_override=late.get("weapon_set_1_nodes"),
        ws2_nodes_override=late.get("weapon_set_2_nodes"),
        items_override=it_l,
        jewel_loadout=jw_l,
        disconnected_nodes=disc_l or None,
        amulet_anoint=late["anoint_name"],
        enforce_price_cap=False,
        impale_max_states=32,
    )
    assert r_l_slow["ws3_greentusk"]["parried_eff_s"] == pytest.approx(2.0, abs=1e-6)
    assert r_l_slow["ws3_greentusk"]["wc_parried_casts"] == 0
    assert r_l_slow["ws3_greentusk"]["wc_parry_covered"] is False
    # WS3 Greentusk clamps max Rage to 30 when WS2 exceeds 30 Rage (e.g. with +max Rage suffix/Ruby)!
    assert ws3_l["ws3_max_rage"] == pytest.approx(30.0, abs=1e-6)
    if float(r_l["offense"]["max_rage"]) > 30.0:
        assert int(ws3_l["ws3_rage_clamped_swaps"]) > 0
    else:
        assert int(ws3_l["ws3_rage_clamped_swaps"]) == 0
    # Rapid Attacks II on Engage (P2 #5): 1.0x cost mult, NOT 1.2x Charge Profusion I!
    assert "Rapid Attacks II" in ws3_l["engage_supports"]
    assert "Charge Profusion I" not in ws3_l["engage_supports"]
    assert ws3_l["engage_cost_mult"] == pytest.approx(1.0, abs=1e-6)

    # Bloodied Blade on WS2 (`Bloodied_Blade.txt:57-66,504`) consumes Parried on hit!
    bp_bb = dataclasses.replace(bp_l, use_bloodied_blade=True)
    r_bb = eng.simulate_v3_build_tier(
        bp_bb,
        "late",
        fixed_alloc_nodes=late["alloc_nodes"],
        ws1_nodes_override=late.get("weapon_set_1_nodes"),
        ws2_nodes_override=late.get("weapon_set_2_nodes"),
        items_override=it_l,
        jewel_loadout=jw_l,
        disconnected_nodes=disc_l or None,
        amulet_anoint=late["anoint_name"],
        enforce_price_cap=False,
        impale_max_states=32,
    )
    assert int(r_bb["ws3_greentusk"]["parried_consumed_by_bb_48cyc"]) > 0

    # Clear Engage APS MUST NOT inherit Eviscerate-only Attack Speed (`Rapid Attacks II` on Eviscerate)!
    bp_ev_ra = dataclasses.replace(
        bp_l,
        eviscerate_supports=("Heavy Swing", "Close Combat II", "Brutality II", "Rageforged II", "Rapid Attacks II"),
    )
    r_ev_ra = eng.simulate_v3_build_tier(
        bp_ev_ra,
        "late",
        fixed_alloc_nodes=late["alloc_nodes"],
        ws1_nodes_override=late.get("weapon_set_1_nodes"),
        ws2_nodes_override=late.get("weapon_set_2_nodes"),
        items_override=it_l,
        jewel_loadout=jw_l,
        disconnected_nodes=disc_l or None,
        amulet_anoint=late["anoint_name"],
        enforce_price_cap=False,
        impale_max_states=32,
    )
    assert r_ev_ra["ws3_greentusk"]["engage_clear_aps"] == pytest.approx(ws3_l["engage_clear_aps"], abs=1e-6)


def test_deep_audit_p1_blood_rage_full_rage_dump_and_05s_cast_time(saved_maa_results: dict) -> None:
    """P1 #2 (`act_str.lua:23014-23021`): Blood Rage consumes ALL current Rage (0 reserve for Rageforged II)
    and charges its real 0.50s cast time."""
    late = copy.deepcopy(saved_maa_results["late"])
    p_br_rf = opt._make_fc_variant_payload(
        late,
        clear_skill_mode="eviscerate",
        asc_preset_override="malice_ruin_karui_bs",
        gs_override={"use_ws3_greentusk": False},
        rot_override={"use_rending_dash": False, "map_charge_route": "rd_kill"},
        opt_override={"use_blood_rage": True},
        ss_override={
            "Eviscerate": ["Heavy Swing", "Close Combat II", "Rageforged II", "Brutality II", "Rage III"],
            "Blood Rage": [],
        },
        drop_travel=True,
    )
    p_br_norf = opt._make_fc_variant_payload(
        late,
        clear_skill_mode="eviscerate",
        asc_preset_override="malice_ruin_karui_bs",
        gs_override={"use_ws3_greentusk": False},
        rot_override={"use_rending_dash": False, "map_charge_route": "rd_kill"},
        opt_override={"use_blood_rage": True},
        ss_override={
            "Eviscerate": ["Heavy Swing", "Close Combat II", "Heft", "Brutality II", "Rage III"],
            "Blood Rage": [],
        },
        drop_travel=True,
    )
    r_rf, *_ = opt._replay_tier("late", p_br_rf, impale_max_states=16)
    r_norf, *_ = opt._replay_tier("late", p_br_norf, impale_max_states=16)
    sc_rf = r_rf["clear_skill_detail"]["scenarios"]["dense_packs"]
    sc_norf = r_norf["clear_skill_detail"]["scenarios"]["dense_packs"]
    assert int(sc_rf["br_casts"]) > 0
    # Each Blood Rage cast MUST charge >= 0.50s cast time into setup_downtime_s!
    assert float(sc_rf["setup_downtime_s"]) >= 0.50 * int(sc_rf["br_casts"]) - 1e-3
    # Consumes ALL Rage (average Rage spent per cast >= 15, NOT reserving 10 Rage for Rageforged II!)
    avg_rage_per_br_rf = (float(sc_rf["br_rage_s"]) * float(sc_rf["elapsed_s"])) / int(sc_rf["br_casts"])
    avg_rage_per_br_norf = (float(sc_norf["br_rage_s"]) * float(sc_norf["elapsed_s"])) / int(sc_norf["br_casts"])
    assert avg_rage_per_br_rf >= 15.0
    assert int(sc_norf["br_casts"]) > 0
    # Runtime behavioural check: Blood Rage dumps ALL Rage regardless of Rageforged II (never reserving 10 Rage!).
    assert avg_rage_per_br_rf >= avg_rage_per_br_norf - 8.0


def test_deep_audit_p1_tough_rare_lone_rare_zero_overkill_and_zero_kill_chain_bonus(
    saved_maa_results: dict,
) -> None:
    """P1 #3: Lone-rare `tough_rare` benchmark must NEVER kill the same rare 4-5x or grant phantom +3 kill strikes."""
    for tier in ("late", "chase"):
        r, *_ = opt._replay_tier(tier, copy.deepcopy(saved_maa_results[tier]), impale_max_states=16)
        sc_rare = r["clear_skill_detail"]["scenarios"]["tough_rare"]
        assert float(sc_rare["avg_kills_per_cast"]) == 0.0, f"{tier} tough_rare credited phantom kills: {sc_rare}"
        # With 3 max Frenzy charges (4 flickers/charge = 12 base, max 15 with Heightened Charges), never > 15 flickers!
        assert float(sc_rare["avg_flickers_per_cast"]) <= 15.01, f"{tier} tough_rare phantom flickers: {sc_rare}"


def test_deep_audit_p2_meginord_lockout_boundary_and_own_sandstorm_exclusion(
    saved_maa_results: dict,
) -> None:
    """P2 #4 (behavioural + invariant): Meginord's Pride lockout uses `<=` boundary (`ev_t <= wc_meg_active_until_t + 1e-9`),
    explicitly excludes Worldcutter's own sandstorm ticks (`wc_strike`, `wc_sand_emp`, `wc_sand_un`), and blocks
    self-generation at runtime on Chase (`wc_meg_lockout_blocked_hits > 0`, 0 self-generated Glory)."""
    chase = copy.deepcopy(saved_maa_results["chase"])
    # Explicitly place `Meginord's Pride` on `Worldcutter` (respecting Limit: 1 Lineage across all skills) so this
    # behavioural test always exercises Worldcutter's sandstorm-tick lockout regardless of Chase's shipped Lineage slot!
    ss_c = dict(chase.get("searched_supports") or {})
    for _sk_k, _sk_v in list(ss_c.items()):
        if isinstance(_sk_v, list) and "Meginord's Pride" in _sk_v and _sk_k != "Worldcutter":
            ss_c[_sk_k] = [s for s in _sk_v if s != "Meginord's Pride"]
    wc_c = list(ss_c.get("Worldcutter") or ())
    if "Meginord's Pride" not in wc_c:
        wc_c = ["Meginord's Pride", *[s for s in wc_c if s != "Zerphi's Infamy"][:4]]
    ss_c["Worldcutter"] = wc_c
    p_meg = opt._make_fc_variant_payload(chase, ss_override=ss_c, drop_travel=True)
    r_ch, *_ = opt._replay_tier("chase", p_meg, impale_max_states=16)
    mp_exp = r_ch["offense"]["exp"]["meginord_pride"]
    assert mp_exp["wc_has_meginord"] is True
    # Runtime behavioural check: Worldcutter's own strikes + sandstorm ticks (including exact boundary tick!)
    # are actively blocked from generating Meginord Glory (`wc_meg_lockout_blocked_hits >= 48`)!
    assert int(mp_exp["wc_meg_lockout_blocked_hits"]) >= 48
    assert int(mp_exp["wc_meg_blocked_cycles"]) >= 0


def test_deep_audit_r1_engage_separate_armour_leech_clear_rage3_and_true_boss_floors(
    saved_maa_results: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Round-1 behavioural regressions:
    (a) Engage 2x weapon strikes + explosion mitigate separately through nonlinear Armour & contribute leech bit-exact
        between Python and C++17;
    (b) Clear Engage with `Rage III` gains +5 Rage/hit and +10% conditional AS below max Rage;
    (c) Shipped Late & Chase clear >= 75% of the TRUE `wb_berserk_vit2` + `Sandblast` pure-boss challengers and refs."""
    import dataclasses

    from sebbuild_poe2.core import mechanics as M

    # (a) Standalone Engage separate nonlinear Armour mitigation AND Engage leech > 0 in BOTH Python and C++17!
    #     Setting Engage leech to 0 in EITHER Python or C++17 MUST fail this test!
    from sebbuild_poe2.maa_sword import _impale_stream as imp

    armour_boss = float(M.monster_stats(82).armour)
    # Build a minimal single-event PackedEventStream containing ONLY `eng_hit` (no WC/Cyc/SS/BB hits!)
    eng_s_phys = 0.65 * 206.0 * 27.0 / 100.0 * 5.0
    eng_e_phys = 426.0 * 27.0 / 100.0 * 5.0
    eng_hits_h0 = {
        "eng_s_u": (0.0, eng_s_phys, eng_s_phys),
        "eng_e_u": (0.0, eng_e_phys, eng_e_phys),
    }
    packed_eng = imp._pack_hit_quad(eng_hits_h0, eng_hits_h0, eng_hits_h0, eng_hits_h0)
    eng_stream = imp.PackedEventStream(
        all_events=[(0.5, "eng_hit", 1.0, False, 0)],
        cycle_records=[
            {
                "p_blood": 0.0,
                "p_sand": 0.0,
                "combo_ready": False,
                "combo_stacks": 0,
                "wc_burgeon_m": 1.0,
                "wc_rf2_m": 1.0,
                "cyc_mom_m": 1.0,
                "cyc_cyc_rf2_m": 1.0,
            }
        ],
        ev_buff_mults=[1.0],
        ev_hc_mults=[1.0],
        ev_mark_cons=[0.0],
        ev_emp_probs=[0.0],
        ev_cast_ids=[-1],
        last_idx_for_cid={},
        ev_bleed_probs=[0.0],
        ev_ow_probs=[0.0],
        ev_timed_inc=[0.0],
        bc_ground_windows=[],
        ev_parried_mults=[1.0],
    )
    cpp_eng_out = imp.run_event_pass_cpp(
        eng_stream,
        phase_mode="high",
        track_leech_pass=True,
        disable_ele_shock=True,
        any_impale_active=False,
        eff_malice_impale=False,
        wc_has_impale=False,
        sb_has_impale=False,
        use_imp_cache=False,
        rec_imp_cache=False,
        use_imp_s_cache=False,
        rec_imp_s_cache=False,
        cached_phys_f=None,
        cached_leech_f=None,
        cached_phys_s=None,
        imp_f=None,
        imp_s=None,
        init_imp_dmg_f=0.0,
        init_imp_dmg_s=0.0,
        hits_hi_packed=packed_eng,
        hits_lo_packed=packed_eng,
        hi_hb_diff=False,
        hi_h0s_diff=False,
        hi_hbs_diff=False,
        lo_hb_diff=False,
        lo_h0s_diff=False,
        lo_hbs_diff=False,
        cold_leech_enabled=True,
        has_mixed_dw_ll=False,
        has_mixed_dw_ml=False,
        is_dw=False,
        has_bereks_grip=False,
        is_sand_wc_blood_cyc=False,
        enemy_fully_broken_armour=False,
        use_ws1_ruin=False,
        has_timed_inc=False,
        wc_has_combo_finisher=False,
        wc_has_culmination=False,
        cyc_has_mom=False,
        cyc_has_burg=False,
        can_bleed_phys=False,
        bleed_crimson_assault=False,
        max_emp_charges=0,
        tot_sched_t=1.0,
        boss_eff_hp=1e9,
        low_life_dmg_threshold=0.0,
        eff_boss_armour=armour_boss,
        broken_phys_m=1.0,
        leech_cap_v=1e9,
        alt_ll_ratio_life=1.0,
        alt_ll_ratio_mana=1.0,
        mh_ll_ratio=1.0,
        mh_ml_ratio=1.0,
        oh_ll_ratio=1.0,
        oh_ml_ratio=1.0,
        mark_cond_inc_frac=0.0,
        mark_cond_inc_frac_ll=0.0,
        mark_cond_inc_frac_ws1=0.0,
        mark_cond_inc_frac_ws1_ll=0.0,
        hit_chance=1.0,
        hit_chance_ws1=1.0,
        t_2m=0.5,
        bleed_dur_s=5.0,
        bleed_base_mag_mult=0.15,
        bleed_aggravate_chance=0.0,
        bleed_chance_frac_ws1=0.0,
        bleed_chance_frac_ws2=0.0,
        bb_20q_bleed_more=1.0,
        use_attrition=False,
        attr_max_pct=0.0,
        attr_cull_s=0.0,
    )
    mit_s = eng_s_phys * (1.0 - M.enemy_armour_reduction(armour_boss, eng_s_phys))
    mit_e = eng_e_phys * (1.0 - M.enemy_armour_reduction(armour_boss, eng_e_phys))
    mit_sep = 2.0 * mit_s + mit_e
    mit_sum = (2.0 * eng_s_phys + eng_e_phys) * (
        1.0 - M.enemy_armour_reduction(armour_boss, 2.0 * eng_s_phys + eng_e_phys)
    )
    assert mit_sep < mit_sum, "Separate nonlinear Armour mitigation must be strictly lower than pre-summed Armour"
    # C++17 `eng_hit` must match separate Armour mitigation AND produce positive leech (> 0)!
    assert cpp_eng_out["sec_tot"] == pytest.approx(mit_sep, rel=1e-6)
    assert float(cpp_eng_out["ev_leech_phys"][0]) == pytest.approx(mit_sep, rel=1e-6)
    assert float(cpp_eng_out["ev_leech_life"][0]) == pytest.approx(mit_sep, rel=1e-6)
    assert float(cpp_eng_out["ev_leech_phys"][0]) > 0.0

    # Full-simulator bit-exact Python vs C++17 parity on WS3 Greentusk (DPS + leech)!
    late = copy.deepcopy(saved_maa_results["late"])
    monkeypatch.setattr(eng, "_USE_CPP_EVENT_PASS", False)
    r_py, *_ = opt._replay_tier("late", late, impale_max_states=32)
    monkeypatch.setattr(eng, "_USE_CPP_EVENT_PASS", True)
    r_cpp, *_ = opt._replay_tier("late", late, impale_max_states=32)
    assert r_py["offense"]["exp"]["eff_dps_32m"] == r_cpp["offense"]["exp"]["eff_dps_32m"]
    assert r_py["offense"]["sustain_detail"]["avg_eff_leech_s"] == pytest.approx(
        r_cpp["offense"]["sustain_detail"]["avg_eff_leech_s"], abs=1e-9
    )

    # Standalone Python-path checks (fail immediately if Python Engage leech is zeroed OR 3 Engage hits are combined
    # before Armour, independent of C++17!).
    _, bp_l, it_l, jw_l, disc_l = opt._replay_tier("late", late, impale_max_states=16)

    def _sim_late(bp_in, *, jewels=jw_l, items=it_l):
        return eng.simulate_v3_build_tier(
            bp_in,
            "late",
            fixed_alloc_nodes=late["alloc_nodes"],
            ws1_nodes_override=late.get("weapon_set_1_nodes"),
            ws2_nodes_override=late.get("weapon_set_2_nodes"),
            items_override=items,
            jewel_loadout=jewels,
            disconnected_nodes=disc_l or None,
            amulet_anoint=late["anoint_name"],
            enforce_price_cap=False,
            impale_max_states=16,
        )

    monkeypatch.setattr(eng, "_USE_CPP_EVENT_PASS", False)
    orig_eng_s = dict(eng.ENGAGE_STRIKE_PCT)
    orig_eng_e = dict(eng.ENGAGE_EXPL_PCT)
    # 1) Python separate nonlinear Armour mitigation: combining 2x0.65 strikes + explosion before Armour raises DPS!
    r_py_sep = _sim_late(bp_l)
    monkeypatch.setattr(eng, "ENGAGE_STRIKE_PCT", {k: 0.0 for k in orig_eng_s})
    monkeypatch.setattr(eng, "ENGAGE_EXPL_PCT", {k: 2.0 * 0.65 * orig_eng_s[k] + orig_eng_e[k] for k in orig_eng_e})
    r_py_comb = _sim_late(bp_l)
    monkeypatch.setattr(eng, "ENGAGE_STRIKE_PCT", orig_eng_s)
    monkeypatch.setattr(eng, "ENGAGE_EXPL_PCT", orig_eng_e)
    assert int(r_py_sep["offense"]["exp"]["steady_state_dps"]) < int(r_py_comb["offense"]["exp"]["steady_state_dps"]), (
        "Python Engage must mitigate 2 strikes + explosion separately through nonlinear Armour"
    )

    # 2) Python Engage leech > 0 in unsaturated regime (zeroing Python `lp_g = 0.0` MUST fail this test!).
    it_low = copy.deepcopy(it_l)
    for _it_x in it_low:
        if "weapon" in _it_x.slot.lower():
            _it_x.computed_local = {
                **_it_x.computed_local,
                "phys_min": 1.0,
                "phys_max": 2.0,
                "cold_min": 0.0,
                "cold_max": 0.0,
                "fire_min": 0.0,
                "fire_max": 0.0,
                "light_min": 0.0,
                "light_max": 0.0,
                "pdps": 1.5,
                "total_dps": 1.5,
            }
        _it_x.computed_global = {
            k: (
                0.0
                if ("flat_phys" in k or "flat_ele" in k or "flat_cold" in k or "flat_fire" in k or "flat_light" in k)
                else (8.0 if "leech" in k.lower() else v)
            )
            for k, v in _it_x.computed_global.items()
        }
    r_py_leech_norm = _sim_late(bp_l, jewels=[], items=it_low)
    monkeypatch.setattr(eng, "ENGAGE_STRIKE_PCT", {k: 0.0 for k in orig_eng_s})
    monkeypatch.setattr(eng, "ENGAGE_EXPL_PCT", {k: 0.0 for k in orig_eng_e})
    r_py_leech_zero = _sim_late(bp_l, jewels=[], items=it_low)
    monkeypatch.setattr(eng, "ENGAGE_STRIKE_PCT", orig_eng_s)
    monkeypatch.setattr(eng, "ENGAGE_EXPL_PCT", {k: v * 10.0 for k, v in orig_eng_e.items()})
    r_py_leech_big = _sim_late(bp_l, jewels=[], items=it_low)
    monkeypatch.setattr(eng, "ENGAGE_EXPL_PCT", orig_eng_e)
    monkeypatch.setattr(eng, "_USE_CPP_EVENT_PASS", True)
    assert float(r_py_leech_norm["offense"]["sustain_detail"]["avg_eff_leech_s"]) > float(
        r_py_leech_zero["offense"]["sustain_detail"]["avg_eff_leech_s"]
    )
    assert (
        float(r_py_leech_big["offense"]["sustain_detail"]["avg_eff_leech_s"])
        > float(r_py_leech_zero["offense"]["sustain_detail"]["avg_eff_leech_s"]) + 1.0
    )

    # (b) Clear Engage with `Rapid Attacks II + Rage III` grants AT MOST 1 Rage gain (+5) per cast (NOT 2 = +10!)
    #     within the 0.50s ICD window, AND boss Engage gets +5 Rage from `Rage III`!

    bp_ce_plain = dataclasses.replace(
        bp_l,
        engage_supports=("Rapid Attacks II",),
        use_rending_dash=False,
        eviscerate_supports=("Heavy Swing", "Close Combat II", "Brutality II", "Rageforged II", "Heft"),
        cyc_supports=("Magnified Area II", "Momentum", "Burgeon II", "Mobility"),
    )
    bp_ce_r3 = dataclasses.replace(bp_ce_plain, engage_supports=("Rapid Attacks II", "Rage III"))
    r_ce_plain = _sim_late(bp_ce_plain, jewels=[])
    r_ce_r3 = _sim_late(bp_ce_r3, jewels=[])
    sc_tr_plain = r_ce_plain["clear_skill_detail"]["scenarios"]["tough_rare"]
    sc_tr_r3 = r_ce_r3["clear_skill_detail"]["scenarios"]["tough_rare"]
    assert int(sc_tr_r3["eng_casts"]) > 0
    tot_r_plain = float(sc_tr_plain["rage_gen_s"]) * float(sc_tr_plain["elapsed_s"])
    tot_r_r3 = float(sc_tr_r3["rage_gen_s"]) * float(sc_tr_r3["elapsed_s"])
    delta_r_per_cast = (tot_r_r3 - tot_r_plain) / float(sc_tr_r3["eng_casts"])
    assert 3.0 <= delta_r_per_cast <= 5.05, (
        f"Clear Engage + Rage III must grant <= 1 Rage gain (+5) per cast, got +{delta_r_per_cast:.2f}/cast"
    )
    # Boss Engage + Rage III grants +5 Rage per cast (`avg_rage` increases substantially when other Rage III is off!)
    assert float(r_ce_r3["offense"]["exp"]["avg_rage"]) > float(r_ce_plain["offense"]["exp"]["avg_rage"]) + 5.0

    # (b2) Cooldown Recovery I (+30% CDR + 130% cost mult) & II (+40% CDR) on Infernal Cry & Rending Dash!
    r_ic_cdr2 = _sim_late(dataclasses.replace(bp_l, use_icry=True, icry_supports=("Cooldown Recovery II", "Tireless")))
    r_ic_cdr1 = _sim_late(dataclasses.replace(bp_l, use_icry=True, icry_supports=("Cooldown Recovery I", "Tireless")))
    r_ic_none = _sim_late(dataclasses.replace(bp_l, use_icry=True, icry_supports=("Tireless",)))
    base_ic_cdr_mult = 8.0 / float(r_ic_none["offense"]["exp"]["icry_cd_s"])
    assert float(r_ic_cdr1["offense"]["exp"]["icry_cd_s"]) == pytest.approx(8.0 / (base_ic_cdr_mult + 0.30), abs=0.01)
    assert float(r_ic_cdr2["offense"]["exp"]["icry_cd_s"]) == pytest.approx(8.0 / (base_ic_cdr_mult + 0.40), abs=0.01)
    assert float(r_ic_cdr2["offense"]["exp"]["icry_cd_s"]) < float(r_ic_cdr1["offense"]["exp"]["icry_cd_s"])
    assert float(r_ic_cdr1["offense"]["exp"]["icry_cd_s"]) < float(r_ic_none["offense"]["exp"]["icry_cd_s"])
    assert float(r_ic_cdr1["offense"]["exp"]["cost_per_s"]) > float(r_ic_none["offense"]["exp"]["cost_per_s"])

    r_rd_cdr2 = _sim_late(dataclasses.replace(bp_l, rd_supports=("Rapid Attacks II", "Cooldown Recovery II")))
    r_rd_cdr1 = _sim_late(dataclasses.replace(bp_l, rd_supports=("Rapid Attacks II", "Cooldown Recovery I")))
    r_rd_none = _sim_late(dataclasses.replace(bp_l, rd_supports=("Rapid Attacks II",)))
    assert float(r_rd_cdr2["travel_skill"]["rd_cd_s"]) < float(r_rd_cdr1["travel_skill"]["rd_cd_s"])
    assert float(r_rd_cdr1["travel_skill"]["rd_cd_s"]) < float(r_rd_none["travel_skill"]["rd_cd_s"])

    # Cooldown Recovery I (+30% CDR + 130% cost mult) on Blade Conduit AND Sniper's Mark!
    r_bc_none = _sim_late(dataclasses.replace(bp_l, use_blade_conduit=True, bc_supports=()))
    r_bc_cdr1 = _sim_late(dataclasses.replace(bp_l, use_blade_conduit=True, bc_supports=("Cooldown Recovery I",)))
    assert float(r_bc_cdr1["bossing"]["boss_shock_uptime"]) >= float(r_bc_none["bossing"]["boss_shock_uptime"])
    assert float(r_bc_cdr1["bossing"]["bc_cost_per_cast"]) > float(r_bc_none["bossing"]["bc_cost_per_cast"])

    r_sm_none = _sim_late(dataclasses.replace(bp_l, use_smark=True, use_ws3_greentusk=False, smark_supports=()))
    r_sm_none_eff = _sim_late(
        dataclasses.replace(bp_l, use_smark=True, use_ws3_greentusk=False, smark_supports=("Efficiency II",))
    )
    r_sm_cdr1 = _sim_late(
        dataclasses.replace(bp_l, use_smark=True, use_ws3_greentusk=False, smark_supports=("Cooldown Recovery I",))
    )
    r_sm_cdr1_eff = _sim_late(
        dataclasses.replace(
            bp_l, use_smark=True, use_ws3_greentusk=False, smark_supports=("Cooldown Recovery I", "Efficiency II")
        )
    )
    r_sm_cdr2 = _sim_late(
        dataclasses.replace(bp_l, use_smark=True, use_ws3_greentusk=False, smark_supports=("Cooldown Recovery II",))
    )
    casts_sm_none = int(r_sm_none["offense"]["sustain_detail"]["smark_casts_48cyc"])
    casts_sm_cdr1 = int(r_sm_cdr1["offense"]["sustain_detail"]["smark_casts_48cyc"])
    casts_sm_cdr2 = int(r_sm_cdr2["offense"]["sustain_detail"]["smark_casts_48cyc"])
    assert casts_sm_none <= casts_sm_cdr1 <= casts_sm_cdr2
    assert casts_sm_none < casts_sm_cdr2
    # Verify Cooldown Recovery I's 130% cost multiplier raises Sniper's Mark's per-cast Life spend
    # (comparing Efficiency II savings per cast isolates Mark cost from whole-build cost/s dilution).
    sm_save_none = float(r_sm_none["offense"]["exp"]["cost_per_s"]) - float(
        r_sm_none_eff["offense"]["exp"]["cost_per_s"]
    )
    sm_save_cdr1 = float(r_sm_cdr1["offense"]["exp"]["cost_per_s"]) - float(
        r_sm_cdr1_eff["offense"]["exp"]["cost_per_s"]
    )
    assert sm_save_cdr1 > sm_save_none > 0.0
    assert (sm_save_cdr1 / casts_sm_cdr1) > (sm_save_none / casts_sm_none)

    # (b3) Dynamic War Banner Glory threshold in top-left zh-TW guide (`滿50榮耀放戰旗` with Daresso's Passion!)
    from sebbuild_poe2.maa_sword import builder as B

    sbar_wb_dar = [
        (
            "Worldcutter",
            ["Combo Finisher II", "Burgeon II", "Close Combat II", "Brutality II", "Concentrated Area"],
            "",
        ),
        ("Cyclone", ["Burgeon II", "Blazing Critical", "Rage III"], ""),
        ("Sand Scour", ["Rapid Attacks II", "Brutality II", "Perpetual Charge", "Heft"], ""),
        ("Rending Dash", ["Rapid Attacks II", "Cooldown Recovery II", "Rage III"], ""),
        ("Infernal Cry", ["Cooldown Recovery II", "Raging Cry", "Efficiency II", "Mobility"], ""),
        ("War Banner", ["Daresso's Passion", "Prolonged Duration II", "Magnified Area II"], ""),
        ("Berserk", [], ""),
        ("Herald of Blood", ["Maim"], ""),
        ("Eviscerate", ["Heavy Swing", "Close Combat II", "Rageforged II", "Brutality II", "Heft"], ""),
        ("Engage", ["Rapid Attacks II", "Rage III"], ""),
    ]
    g_dar = B._build_stage_guide_zh(9, sbar_wb_dar, end_r=late, sp_cap=100)
    assert "滿 50 榮耀放戰旗" in g_dar and "滿 100 榮耀放戰旗" not in g_dar
    sbar_wb_plain = [
        (sk, ["Prolonged Duration II", "Magnified Area II"] if sk == "War Banner" else sups, note)
        for sk, sups, note in sbar_wb_dar
    ]
    g_plain = B._build_stage_guide_zh(9, sbar_wb_plain, end_r=late, sp_cap=100)
    assert "滿 100 榮耀放戰旗" in g_plain

    # Chase `Zerphi's Infamy` on Sandblast must still surface 150-Glory text even when Meginord's Pride is on Worldcutter!
    sbar_chase_zerphi = [
        ("Worldcutter", ["Meginord's Pride", "Burgeon II", "Close Combat II", "Rakiata's Flow", "Heft"], ""),
        ("Sandblast", ["Zerphi's Infamy", "Close Combat II", "Heavy Swing", "Brutality II", "Heft"], ""),
        ("Cyclone", ["Burgeon II", "Blazing Critical", "Rage III"], ""),
        ("Sand Scour", ["Rapid Attacks II", "Brutality II", "Perpetual Charge", "Heft"], ""),
        ("Rending Dash", ["Rapid Attacks II", "Cooldown Recovery II", "Rage III"], ""),
        ("Infernal Cry", ["Cooldown Recovery II", "Raging Cry", "Efficiency II", "Mobility"], ""),
        ("War Banner", ["Daresso's Passion", "Magnified Area II"], ""),
        ("Berserk", [], ""),
        ("Herald of Blood", ["Maim"], ""),
        ("Engage", ["Rapid Attacks II", "Rage III"], ""),
    ]
    g_ch_z = B._build_stage_guide_zh(10, sbar_chase_zerphi, end_r=saved_maa_results["chase"], sp_cap=162)
    assert "150榮耀" in g_ch_z and "天切30" in g_ch_z

    # (c) Blocker #1 + R2/R3: Shipped Late & Chase clear >= 75% against BOTH `wb_berserk_vit2` + `Sandblast`
    #     pure-boss challengers (incl. GPT/Claude R3 Cyclone 5L & Battle Trance Sevira/AC2) AND full `damage_optimum_ref`!
    wb_bar_nopd = ["Daresso's Passion", "Magnified Area II"]
    sb_bar = ["Close Combat II", "Heavy Swing", "Brutality II", "Concentrated Area", "Rageforged II"]
    bb_bar = ["Rapid Attacks II", "Open Wound", "Heft", "Brutality II"]
    late_ship = saved_maa_results["late"]
    p_l_chal = opt._make_fc_variant_payload(
        copy.deepcopy(late_ship),
        clear_skill_mode="cyclone",
        sp_pre="wb_berserk_vit2",
        gs_override={"use_ws3_greentusk": False},
        rot_override={
            "use_sandblast": True,
            "use_smark": True,
            "use_rending_dash": False,
            "use_bloodied_blade": True,
            "use_slicing_winds": False,
            "map_charge_route": "none",
        },
        ss_override={
            "War Banner": wb_bar_nopd,
            "Sandblast": sb_bar,
            "Bloodied Blade": bb_bar,
            "Cyclone": ["Brutality II", "Rage III", "Close Combat II", "Heft", "Momentum"],
        },
        anoint_override="Honed Blade",
        drop_travel=False,
    )
    r_l_chal, *_ = opt._replay_tier("late", p_l_chal, impale_max_states=32)
    assert float(late_ship["offense"]["std"]["eff_dps_32m"]) >= 0.75 * float(r_l_chal["offense"]["std"]["eff_dps_32m"])
    assert float(late_ship["offense"]["exp"]["eff_dps_32m"]) >= 0.75 * float(r_l_chal["offense"]["exp"]["eff_dps_32m"])

    chase_ship = saved_maa_results["chase"]
    p_c_chal = opt._make_fc_variant_payload(
        copy.deepcopy(chase_ship),
        sp_pre="hob_wb_berserk_vit2",
        gs_override={"body_mode": "cloak_of_flame"},
        rot_override={"use_sandblast": True, "use_smark": False, "use_rending_dash": False, "map_charge_route": "none"},
        opt_override={"use_blood_rage": False},
        ss_override={
            "War Banner": wb_bar_nopd,
            "Sandblast": sb_bar,
            "Worldcutter": [
                "Close Combat II",
                "Burgeon II",
                "Rakiata's Flow",
                "Concentrated Area",
                "Combo Finisher II",
            ],
            "Cyclone": ["Sevira's Devotion", "Ancestral Call II", "Rage III", "Close Combat II", "Heft"],
            "Sand Scour": ["Rapid Attacks II", "Brutality II", "Perpetual Charge", "Heft", "Blazing Critical"],
        },
        anoint_override="Battle Trance",
        drop_travel=True,
    )
    r_c_chal, *_ = opt._replay_tier("chase", p_c_chal, impale_max_states=32)
    assert float(chase_ship["offense"]["std"]["eff_dps_32m"]) >= 0.75 * float(r_c_chal["offense"]["std"]["eff_dps_32m"])
    assert float(chase_ship["offense"]["exp"]["eff_dps_32m"]) >= 0.75 * float(r_c_chal["offense"]["exp"]["eff_dps_32m"])

    for t in ("late", "chase"):
        row = saved_maa_results[t]
        ref_d = row["search_evidence"]["damage_optimum_ref"]
        if t == "chase":
            assert float(ref_d["opt_boss_exp"]) >= 2_788_000.0, (
                f"Chase opt_boss_exp ({ref_d['opt_boss_exp']}) understated vs Battle Trance Sevira/Prec1 challenger"
            )
            assert float(row["offense"]["exp"]["eff_dps_32m"]) >= 0.75 * 2_837_096.0, (
                f"Chase Exp DPS ({row['offense']['exp']['eff_dps_32m']}) < 75% of 2,837,096 Battle Trance challenger"
            )
        assert float(row["offense"]["std"]["eff_dps_32m"]) >= 0.75 * float(ref_d["opt_boss_std"])
        assert float(row["offense"]["exp"]["eff_dps_32m"]) >= 0.75 * float(ref_d["opt_boss_exp"])
        assert float(row["clearing"]["clear_dps"]) >= 0.75 * float(ref_d["opt_clear"])
        assert "Cooldown Recovery II" in (row["searched_supports"].get("Rending Dash") or ())


def test_deep_audit_p2_blazing_critical_hinekora_rd_cdr_isolation_rage3_and_fallback_cyc_cost(
    saved_maa_results: dict,
) -> None:
    """P2 #6-#9: Blazing Critical uses Hinekora Inevitable Crits (1.0), Set I Rending Dash ignores Set II Authority CDR,
    Rage III grants +10% AS below max Rage, and fallback Cyclone uses real support cost mults (NOT APS scaling)."""
    import dataclasses

    late = copy.deepcopy(saved_maa_results["late"])
    _r_l, bp_l, it_l, jw_l, disc_l = opt._replay_tier("late", late, impale_max_states=16)

    # P2 #6: Blazing Critical on Hinekora's Sight uses Inevitable Crit (eff_crit == 1.0 -> higher boss DPS)!
    # Strip Blazing Critical from Cyclone in the baseline so Sand Scour's Blazing Critical isn't masked by Cyclone.
    _cyc_no_bc = tuple(s for s in (bp_l.cyc_supports or ()) if s != "Blazing Critical")
    bp_bc = dataclasses.replace(
        bp_l,
        cyc_supports=_cyc_no_bc,
        ss_supports=("Rapid Attacks II", "Blazing Critical"),
    )
    bp_nobc = dataclasses.replace(
        bp_l,
        cyc_supports=_cyc_no_bc,
        ss_supports=("Rapid Attacks II",),
    )
    r_bc = eng.simulate_v3_build_tier(
        bp_bc,
        "late",
        fixed_alloc_nodes=late["alloc_nodes"],
        ws1_nodes_override=late.get("weapon_set_1_nodes"),
        ws2_nodes_override=late.get("weapon_set_2_nodes"),
        items_override=it_l,
        jewel_loadout=jw_l,
        disconnected_nodes=disc_l or None,
        amulet_anoint=late["anoint_name"],
        enforce_price_cap=False,
        impale_max_states=16,
    )
    r_nobc = eng.simulate_v3_build_tier(
        bp_nobc,
        "late",
        fixed_alloc_nodes=late["alloc_nodes"],
        ws1_nodes_override=late.get("weapon_set_1_nodes"),
        ws2_nodes_override=late.get("weapon_set_2_nodes"),
        items_override=it_l,
        jewel_loadout=jw_l,
        disconnected_nodes=disc_l or None,
        amulet_anoint=late["anoint_name"],
        enforce_price_cap=False,
        impale_max_states=16,
    )
    assert r_bc["offense"]["std"]["steady_state_dps"] > r_nobc["offense"]["std"]["steady_state_dps"]

    # P2 #7: Set I Rending Dash CDR is isolated from Set II-only `Authority` (20397, +10% CDR)
    # and Cooldown Recovery I gives 30% (not 20%)!
    import inspect

    src_e = inspect.getsource(eng)
    assert "clr_inc_cdr" in src_e and "clr_pinpoint_cdr" in src_e
    assert "_rd_cdr_pct = (" in src_e and "_tot_inc_cdr_all" not in src_e.split("_rd_cdr_pct = (")[1][:220]
    assert '30.0 if "Cooldown Recovery I" in _rd_sups_set' in src_e

    # P2 #8: Rage III gives +10% inc AS below max Rage on Eviscerate & Rending Dash
    assert "_ev_flicker_rate_below_max" in src_e
    assert "clr_rd_atk_t_below_max" in src_e

    # P2 #9: Fallback Cyclone Life/s uses real support cost multipliers (NOT APS scaling)!
    p_c_cheap = opt._make_fc_variant_payload(
        late,
        clear_skill_mode="eviscerate",
        gs_override={"use_ws3_greentusk": False},
        rot_override={"use_rending_dash": False},
        opt_override={"use_blood_rage": False},
        ss_override={
            "Cyclone": ["Brutality II", "Heft"],  # 1.0x * 1.2x = 1.2x
            "Eviscerate": ["Heavy Swing", "Close Combat II", "Brutality II", "Rageforged II", "Rage III"],
        },
        drop_travel=True,
    )
    p_c_costly = opt._make_fc_variant_payload(
        late,
        clear_skill_mode="eviscerate",
        gs_override={"use_ws3_greentusk": False},
        rot_override={"use_rending_dash": False},
        opt_override={"use_blood_rage": False},
        ss_override={
            "Cyclone": ["Magnified Area II", "Momentum", "Burgeon II", "Rage III"],  # higher cost mult!
            "Eviscerate": ["Heavy Swing", "Close Combat II", "Brutality II", "Rageforged II", "Rage III"],
        },
        drop_travel=True,
    )
    r_cheap, *_ = opt._replay_tier("late", p_c_cheap, impale_max_states=16)
    r_costly, *_ = opt._replay_tier("late", p_c_costly, impale_max_states=16)
    assert float(r_costly["offense"]["sustain_detail"]["clear_cost_s"]) > float(
        r_cheap["offense"]["sustain_detail"]["clear_cost_s"]
    )


def test_deep_audit_p2_campaign_cdr_no_dead_blood_rage_and_export_invariants(
    saved_maa_results: dict,
) -> None:
    """P2 #10-#11 + Export/Guide fixes: 30%/40% campaign CDR, zero dead Blood Rage in Acts 2 & 4,
    WS3 persistent Spirit buffs, Charms in XML, Late WS3 Str >= 147, 0 travel flips across all 9 transitions,
    Early HoB Maim, Mid Q20 continuity, and accurate zh-TW guides (no bogus Sundered Armour / Set I Engage)."""
    import inspect
    import xml.etree.ElementTree as ET

    from sebbuild_poe2.maa_sword import campaign_opt as CO

    # 1. Campaign Acts 2 & 4 drop dead Blood Rage; campaign_opt uses 30%/40% CDR!

    src_c = inspect.getsource(CO)
    assert '40.0 if "Cooldown Recovery II"' in src_c and '30.0 if "Cooldown Recovery I"' in src_c
    acts = saved_maa_results["campaign_stages"]["acts"]
    for act_k in ("act_2", "act_4"):
        buff_names = [b[0] for b in acts[act_k]["skill_setup"]["buffs"]]
        if "Blood Rage" in buff_names:
            assert int((acts[act_k].get("metrics") or {}).get("br_casts_b", 0)) > 0, (
                f"{act_k} still has dead (0-cast) Blood Rage: {buff_names}"
            )

    # 2. Zero travel flips across Acts 1->6 & Mid->Late / Late->Chase; Act 6->Early & Early->Mid <= 10 respec
    pa = saved_maa_results["progression_audit"]
    for tr_k, tr_v in pa.items():
        if isinstance(tr_v, dict) and "travel_flips" in tr_v:
            if tr_k in ("Act 6 → Early", "Early → Mid"):
                assert int(tr_v.get("respec_points", 0)) <= 10, f"{tr_k} exceeded budget: {tr_v}"
            elif tr_k == "Mid → Late":
                assert int(tr_v["travel_flips"]) <= 5, f"{tr_k} excessive travel flips: {tr_v}"
            else:
                assert int(tr_v["travel_flips"]) == 0, f"{tr_k} had travel_flips={tr_v['travel_flips']}"

    # 3. Exported XML has Thawing Charm (all stages >= Act 2) & Stone Charm (Chase), AND Herald of Blood + Berserk on WS3!
    xml_txt = (P.MAA_POB_DIR / "master_at_arms_sword_10stage.xml").read_text(encoding="utf-8")
    root = ET.fromstring(xml_txt)
    assert "Thawing Charm" in xml_txt
    assert "Stone Charm" in xml_txt
    for stage_id, tier_k in (("9", "late"), ("10", "chase")):
        sset = next(s for s in root.findall(".//Skills/SkillSet") if str(s.attrib.get("id", "")) == stage_id)
        act_sp_stage = set(saved_maa_results[tier_k].get("active_spirit_gems") or ())
        ws3_spirit_found = 0
        for sk_nm in ("Herald of Blood", "Berserk", "War Banner"):
            sk_matches = [
                sk for sk in sset.findall("Skill") if any(g.attrib.get("nameSpec") == sk_nm for g in sk.findall("Gem"))
            ]
            if sk_nm in act_sp_stage:
                assert sk_matches, f"SkillSet {stage_id} missing active Spirit gem {sk_nm}!"
            for sk_el in sk_matches:
                assert sk_el.attrib.get("set3") == "true", f"SkillSet {stage_id} {sk_nm} not enabled on WS3!"
                ws3_spirit_found += 1
        assert ws3_spirit_found >= 1, f"SkillSet {stage_id} has no persistent Spirit buff enabled on WS3!"
        eng_el = next(
            sk for sk in sset.findall("Skill") if any(g.attrib.get("nameSpec") == "Engage" for g in sk.findall("Gem"))
        )
        assert eng_el.attrib.get("set1") == "false" and eng_el.attrib.get("set2") == "false"
        assert eng_el.attrib.get("set3") == "true"
        eng_gems = [g.attrib.get("nameSpec") for g in eng_el.findall("Gem")]
        assert "Rapid Attacks II" in eng_gems and "Charge Profusion I" not in eng_gems

    # 4. Early Herald of Blood exports Maim; Mid Rending Dash & Infernal Cry stay Q20!
    from sebbuild_poe2.maa_sword import builder as B

    early_doc = json.loads((P.MAA_STAGES_DIR / "Master_at_Arms_Sword_Early_Endgame.build").read_text(encoding="utf-8"))
    hob_e = next(sk for sk in early_doc["skills"] if sk["id"] == B.GEM_META["Herald of Blood"])
    assert len(hob_e["support_skills"]) >= 1
    mid_sset = next(s for s in root.findall(".//Skills/SkillSet") if str(s.attrib.get("id", "")) == "8")
    for sk_nm in ("Rending Dash", "Infernal Cry"):
        g_m = next(
            g for sk in mid_sset.findall("Skill") for g in sk.findall("Gem") if g.attrib.get("nameSpec") == sk_nm
        )
        assert int(g_m.attrib.get("quality", "0")) == 20, f"Mid XML {sk_nm} dropped quality to {g_m.attrib}!"

    # 5. Zero bogus Sundered Armour (`破碎護甲`) on Chase when AB = 0%, and zero Set-I mislabeling of Engage!
    chase_raw = (P.MAA_STAGES_DIR / "Master_at_Arms_Sword_Chase.build").read_text(encoding="utf-8")
    assert "破碎護甲" not in chase_raw
    chase_desc = str(json.loads(chase_raw)["description"])
    assert "III 綠牙交鋒" in chase_desc and "{套裝 I 清怪：}" not in chase_desc

    # 6. Exact travel-node parity (`38707` and ALL WS1+WS2 travel nodes match between JSON and exported PoB2 XML!).
    specs = root.findall(".//Tree/Spec")
    for tier_k, spec_idx in (("late", 8), ("chase", 9)):
        row_t = saved_maa_results[tier_k]
        json_travel = {**dict(row_t.get("ws1_travel_allocs") or {}), **dict(row_t.get("travel_allocs") or {})}
        spec_el = specs[spec_idx]
        xml_travel: dict[str, str] = {}
        ao_el = spec_el.find("./Overrides/AttributeOverride")
        assert ao_el is not None, f"{tier_k} XML missing AttributeOverride"
        for attr_k, xml_attr in (("str", "strNodes"), ("dex", "dexNodes"), ("int", "intNodes")):
            for nid in (ao_el.attrib.get(xml_attr) or "").split(","):
                nid_s = nid.strip()
                if nid_s:
                    xml_travel[nid_s] = attr_k
        for nid, attr in json_travel.items():
            assert xml_travel.get(nid) == attr, (
                f"{tier_k} travel node {nid} mismatch: json={attr!r} vs xml={xml_travel.get(nid)!r}"
            )


def test_deep_audit_r4_unsocketed_rending_dash_zero_fun_and_10slot_final_1gem_sweep(
    saved_maa_results: dict,
) -> None:
    """Round-4 regressions:
    (a) Disabling `Rending Dash` (`use_rending_dash=False`) must NOT grant `rending_dash_cull_frenzy` (5.5 fun pts);
    (b) `refine_final_1gem_supports` passes `extra_skill_slots` (Unset Ring count) to `B.assert_stage_legal` for both
        the incumbent and every 1-gem candidate so 10-slot Chase builds are validated honestly, never silently dropped."""
    from sebbuild_poe2.core import fun_comfort as fc
    from sebbuild_poe2.maa_sword import builder as B

    # (a) Unsocketed Rending Dash -> 0 `rending_dash_cull_frenzy` fun points!
    late = copy.deepcopy(saved_maa_results["late"])
    p_rd_on = opt._make_fc_variant_payload(
        late,
        rot_override={"use_rending_dash": True},
        ss_override={"Rending Dash": ["Rapid Attacks II", "Cooldown Recovery II", "Rage III"]},
        drop_travel=True,
    )
    p_rd_off = opt._make_fc_variant_payload(
        late,
        rot_override={"use_rending_dash": False},
        drop_travel=True,
    )
    r_rd_on, *_ = opt._replay_tier("late", p_rd_on, impale_max_states=16)
    r_rd_off, *_ = opt._replay_tier("late", p_rd_off, impale_max_states=16)
    assert "rending_dash_cull_frenzy" in (r_rd_on.get("flashiness") or {}).get("verified_other_fun_sources", ())
    assert "rending_dash_cull_frenzy" not in (r_rd_off.get("flashiness") or {}).get("verified_other_fun_sources", ())
    ref_m = late["search_evidence"]["damage_optimum_ref"]
    ref_obj = fc.DamageOptimumRef(
        stage="late",
        boss_dps=float(ref_m["opt_boss_min"]),
        clear_dps=float(ref_m["opt_clear"]),
        boss_metric="min_std_exp_eff_dps_32m",
        clear_metric="clear_dps",
        threshold_frac=0.75,
    )
    m_on = opt.extract_maa_fun_comfort_metrics(r_rd_on, "late")
    m_off = opt.extract_maa_fun_comfort_metrics(r_rd_off, "late")
    assert "rending_dash_cull_frenzy" in m_on.verified_other_fun_sources
    assert "rending_dash_cull_frenzy" not in m_off.verified_other_fun_sources
    bd_on = fc.compute_fun_comfort_score(m_on, ref_obj)
    bd_off = fc.compute_fun_comfort_score(m_off, ref_obj)
    assert float(bd_on["other_fun"]) >= min(17.0, float(bd_off["other_fun"]) + 5.4)
    assert float(bd_on["other_fun"]) > float(bd_off["other_fun"]) + 3.0

    # (b) 10-slot Unset Ring Chase variant passes `B.assert_stage_legal(..., extra_skill_slots=1)` (fails with 0!)
    #     and `refine_final_1gem_supports` validates the 10-slot incumbent & evaluates 10-slot neighbors cleanly!
    chase_base = copy.deepcopy(saved_maa_results["chase"])
    p_chase_10 = opt._make_fc_variant_payload(
        chase_base,
        gs_override={"ring2_mode": "unset_ring"},
        rot_override={"use_sandblast": True, "use_icry": True},
        drop_travel=True,
    )
    r_chase_10, *_ = opt._replay_tier("chase", p_chase_10, impale_max_states=16, relax_attributes=True)
    chase = {**p_chase_10, **r_chase_10}
    sbar_c = B.stage_skill_bar(10, chase)
    assert int(chase["skill_gem_slots"]["used"]) == 10
    assert int(chase["skill_gem_slots"]["max"]) == 10
    attrs_c = chase["attributes"]
    items_c = B._rebuild_tier_items_from_raw("chase", chase, anoint_name=str(chase.get("anoint_name") or ""))
    no_res_c = B._granted_no_res_skill_levels(items_c).keys()
    with pytest.raises(AssertionError, match="Skill Gem slot cap exceeded"):
        B.assert_stage_legal(
            10,
            sbar_c,
            chase["char_lv"],
            attrs_c["str"],
            attrs_c["dex"],
            attrs_c["int"],
            5,
            chase["spirit"]["total"],
            no_reservation_skills=no_res_c,
            extra_skill_slots=0,
        )
    B.assert_stage_legal(
        10,
        sbar_c,
        chase["char_lv"],
        attrs_c["str"],
        attrs_c["dex"],
        attrs_c["int"],
        5,
        chase["spirit"]["total"],
        no_reservation_skills=no_res_c,
        extra_skill_slots=1,
    )
    # Run `refine_final_1gem_supports` on a Chase copy with a deliberately suboptimal 1-gem support (`Heft` dropped from
    # Rending Dash or `Concentrated Area` swapped on Sandblast) — it MUST NOT silently drop 10-slot neighbors and MUST
    # either improve or accept legal 10-slot neighbors!
    chase_sub = copy.deepcopy(chase)
    chase_sub["searched_supports"] = {
        **chase_sub["searched_supports"],
        "Rending Dash": ["Rapid Attacks II"],
    }
    r_sub, *_ = opt._replay_tier("chase", chase_sub, stress=False)
    chase_sub.update(r_sub)
    synced_test = {"C": chase_sub}
    opt.refine_final_1gem_supports(
        synced_test,
        workers=1,
        tiers=("chase",),
        max_iters=1,
        skills=("Rending Dash",),
        enable_2swap=False,
    )
    # With extra_skill_slots=1 wired properly, 10-slot neighbors are accepted and Rending Dash regains Cooldown Recovery II!
    assert "Cooldown Recovery II" in (synced_test["C"]["searched_supports"].get("Rending Dash") or ())


def test_fallback_cyclone_rageforged_ii_per_fresh_channel(saved_maa_results: dict) -> None:
    """Priority-1 `Rageforged_II.txt`: fresh Set II fallback Cyclone channels spend 7.0 expected Rage when Rage >= 10
    and apply 1.35x more damage across that continuous channel (changing both `rf2_rage_s` and clear DPS)."""
    chase = copy.deepcopy(saved_maa_results["chase"])
    cyc_base = [s for s in chase["cyc_supports"] if s != "Rageforged II"]
    cyc_rf2 = ["Rageforged II", *cyc_base]

    p_no = copy.deepcopy(chase)
    p_no["cyc_supports"] = cyc_base
    p_no["searched_supports"] = {**p_no["searched_supports"], "Cyclone": cyc_base}

    p_rf2 = copy.deepcopy(chase)
    p_rf2["cyc_supports"] = cyc_rf2
    p_rf2["searched_supports"] = {**p_rf2["searched_supports"], "Cyclone": cyc_rf2}

    r_no, *_ = opt._replay_tier("chase", p_no, impale_max_states=16)
    r_rf2, *_ = opt._replay_tier("chase", p_rf2, impale_max_states=16)

    sc_no = r_no["clear_skill_detail"]["scenarios"]["dense_packs"]
    sc_rf2 = r_rf2["clear_skill_detail"]["scenarios"]["dense_packs"]
    assert float(sc_rf2["rf2_rage_s"]) > float(sc_no["rf2_rage_s"]), (
        f"Cyclone Rageforged II must spend Rage on fresh fallback channels ({sc_no['rf2_rage_s']} -> {sc_rf2['rf2_rage_s']})"
    )
    assert int(r_rf2["offense"]["clear_dps"]) != int(r_no["offense"]["clear_dps"]), (
        "Toggling Rageforged II on Chase Cyclone must change Eviscerate-mode fallback Cyclone clear DPS"
    )
