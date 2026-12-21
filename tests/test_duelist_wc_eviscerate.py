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
    """Early Endgame gets real Blood-Enhanced Cyclone clear DPS and non-zero Evasion/Deflection during channels."""
    early = saved_maa_results["early"]
    assert early["clearing"]["map_cyclone_enhanced"] is True
    assert float(early["clearing"]["clear_dps"]) >= 50_000.0
    defs = early["defenses"]
    assert float(defs.get("evade_chance_pct", 0.0)) > 0.0 or float(defs.get("deflect_chance_pct", 0.0)) > 0.0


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
    p_ruin = opt._make_fc_variant_payload(
        base_chase,
        clear_skill_mode="eviscerate",
        asc_preset_override="malice_ruin_karui_bs",
        gs_override={"use_ws3_greentusk": True},
        ss_override={"Eviscerate": ev_bars},
        drop_travel=True,
    )
    r_ruin, *_ = opt._replay_tier("chase", p_ruin, impale_max_states=32)
    det_ruin = r_ruin["clear_skill_detail"]
    assert det_ruin["mode"] == "eviscerate"
    assert det_ruin["active"] is True
    assert det_ruin["melee_splash"] is True
    assert float(det_ruin["flickers_per_cast"]) > 10.0, "Bogus min(10.0, ...) flicker cap must be removed!"

    # 2. Without Ruin (Pinpoint 49122 instead) and without Tribal Fury -> splash=False (0.38x), significantly lower Clear DPS
    p_nosplash = opt._make_fc_variant_payload(
        base_chase,
        clear_skill_mode="eviscerate",
        asc_preset_override="malice_pinpoint_karui_bs",
        anoint_override="Honed Blade",
        gs_override={"use_ws3_greentusk": True},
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
        ss_override={"Eviscerate": ev_bars},
        drop_travel=True,
    )
    r_tf, *_ = opt._replay_tier("chase", p_tf, impale_max_states=32)
    assert r_tf["clear_skill_detail"]["melee_splash"] is True
    assert r_tf["clearing"]["clear_dps"] > r_nosplash["clearing"]["clear_dps"] * 1.8

    # 4. Rage isolation: removing Rage III from Eviscerate (while Cyclone still has Rage III) must lower Eviscerate Rageforged uptime/DPS
    p_nor3 = opt._make_fc_variant_payload(
        base_chase,
        clear_skill_mode="eviscerate",
        asc_preset_override="malice_ruin_karui_bs",
        gs_override={"use_ws3_greentusk": True},
        ss_override={
            "Cyclone": ["Magnified Area II", "Close Combat II", "Rageforged II", "Burgeon II", "Rage III"],
            "Eviscerate": ["Heavy Swing", "Close Combat II", "Rageforged II", "Supercritical", "Perpetual Charge"],
        },
        drop_travel=True,
    )
    r_nor3, *_ = opt._replay_tier("chase", p_nor3, impale_max_states=32)
    assert "Rage III" not in r_nor3["clear_skill_detail"]["supports"]
    assert float(r_nor3["clearing"]["clear_dps"]) < float(r_ruin["clearing"]["clear_dps"])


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
    assert float(r_is["clearing"]["clear_dps"]) > 100_000.0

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
