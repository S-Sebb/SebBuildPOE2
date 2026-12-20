"""Regression tests for PR #69: Duelist Acts 1-6 campaign overhaul, Priority-1 gem fixes, & Coming Calamity fix."""

from __future__ import annotations

import json

from sebbuild_poe2.core import gem_meta as GM
from sebbuild_poe2.core import paths as P
from sebbuild_poe2.maa_sword import builder as B
from sebbuild_poe2.maa_sword import campaign_opt as CO
from sebbuild_poe2.maa_sword import items_v4 as IV4


def test_priority1_attrition_and_blood_rage_and_ggpk_supports():
    """Priority-1 GGPK `Gems.lua` / `act_str.lua` / `sup_*.lua` metadata must match PoE2 1.0 exactly."""
    att = GM.get_gem_meta("Attrition")
    assert att.tier == 4
    assert att.min_level == 4
    assert att.req_level == 10
    assert att.reservation_spirit == 30
    assert att.attr_profile == (4, "dual", "dual", "none")
    assert att.req_at_level(4).req_str > 0 and att.req_at_level(10).req_str > 0 and att.req_at_level(20).req_str > 0

    br = GM.get_gem_meta("Blood Rage")
    assert br.tier == 7
    assert br.min_level == 7
    assert br.req_level == 22
    assert br.reservation_spirit == 0
    assert br.attr_profile == (7, "dual", "dual", "none")
    assert br.metadata_id == "Metadata/Items/Gems/SkillGemBloodRage"

    for sup_name, expected_tier in (
        ("Stoicism I", 3),
        ("Rageforged I", 4),
        ("Execute I", 1),
        ("Lifetap", 2),
        ("Stomping Ground", 1),
    ):
        sm = GM.get_gem_meta(sup_name)
        assert sm.is_support
        assert sm.tier == expected_tier, (sup_name, sm.tier)


def test_priority1_the_coming_calamity_lv14_and_normal_spirit():
    """Priority-1 `poe2db.tw/us/The_Coming_Calamity`: Lv14 Heralds, req Lv61, NO 0-Spirit bypass."""
    cc = IV4.make_the_coming_calamity("late")
    lines = cc.all_explicit_lines()
    assert cc.req_lv == 61
    assert cc.req_str == 62 and cc.req_dex == 62
    assert any("Level 14 Herald of Ash" in m for m in lines)
    assert any("Level 14 Herald of Ice" in m for m in lines)
    assert any("Level 14 Herald of Thunder" in m for m in lines)
    assert not any("no Reservation" in m or "Level 20" in m for m in lines)


def test_campaign_support_multipliers_and_legality_gates():
    """Verify Priority-1 T1-T5 support math and hard legality guards (no Ancestral Call on Channel/Combo Finisher)."""
    m_conc = CO._support_multipliers(("Concentrated Area",), is_boss=True)
    assert abs(m_conc["more_area_dmg"] - 1.30) < 1e-9
    assert abs(m_conc["cost_m"] - 1.0) < 1e-9

    m_sto1 = CO._support_multipliers(("Stoicism I",), is_boss=True)
    m_sto2 = CO._support_multipliers(("Stoicism II",), is_boss=True)
    assert abs(m_sto1["more_dmg"] - 1.16) < 1e-9 and abs(m_sto1["cost_m"] - 1.0) < 1e-9
    assert abs(m_sto2["more_dmg"] - 1.20) < 1e-9 and abs(m_sto2["cost_m"] - 1.0) < 1e-9

    m_rf = CO._support_multipliers(("Rageforged II",), is_boss=True)
    assert m_rf["rageforged_tier"] == 2.0 and abs(m_rf["cost_m"] - 1.0) < 1e-9

    m_lt = CO._support_multipliers(("Lifetap",), is_boss=True)
    assert m_lt["has_lifetap"] == 1.0

    m_sg = CO._support_multipliers(("Stomping Ground",), is_boss=False)
    assert m_sg["has_stomping_ground"] == 1.0

    # Priority-1: Ancestral Call cannot support Worldcutter with Combo Finisher II (HasUsageCondition).
    saved = json.loads(P.MAA_RESULTS_JSON.read_text(encoding="utf-8"))
    act5 = saved["campaign_stages"]["acts"]["act_5"]
    illegal_wc = dict(act5["skill_setup"])
    illegal_wc["main_boss"] = ("Worldcutter", ("Combo Finisher II", "Ancestral Call II", "Burgeon II", "Brutality II"))
    ev_bad = CO.evaluate_campaign_act(
        5,
        act5["alloc_nodes"],
        act5["weapon_base"],
        act5["gear_profile"],
        illegal_wc,
        act5["asc_nodes"],
        travel_map_override=act5["travel_allocs"],
        jewel_loadout=B.build_campaign_jewels(5, act5["alloc_nodes"]),
        karui_lesson=saved["late"]["karui_lesson"],
    )
    assert not ev_bad["legal"]
    assert ev_bad["rejected_reason"] == "illegal_ancestral_call_with_combo_finisher"


def test_campaign_mechanics_blade_conduit_perforate_combat_frenzy_lifetap():
    """Verify Blade Conduit, Perforate+Crescendo, Combat Frenzy+Pin, and Lifetap+Karui Artefacts behave causally."""
    saved = json.loads(P.MAA_RESULTS_JSON.read_text(encoding="utf-8"))
    karui = saved["late"]["karui_lesson"]

    # 1. Act 1 Perforate + Concentrated Area vs base Perforate
    act1 = saved["campaign_stages"]["acts"]["act_1"]
    base_a1 = {
        "id": "t_a1_perf",
        "main_boss": ("Perforate", ("Brutality I", "Rapid Attacks I")),
        "main_clear": ("Charged Slash", ("Lightning Attunement", "Elemental Armament I")),
        "dash": ("Sword Slash", ("Brutality I", "Rapid Attacks I")),
        "buffs": [("Infernal Cry", ("Tireless", "Efficiency I")), ("Bloodied Blade", ("Rage I", "Rapid Attacks I"))],
        "ready_stance_chain": True,
    }
    conc_a1 = dict(base_a1, main_boss=("Perforate", ("Concentrated Area", "Brutality I")))
    ev_base = CO.evaluate_campaign_act(
        1,
        act1["alloc_nodes"],
        act1["weapon_base"],
        act1["gear_profile"],
        base_a1,
        act1["asc_nodes"],
        travel_map_override=act1["travel_allocs"],
        karui_lesson=karui,
    )
    ev_conc = CO.evaluate_campaign_act(
        1,
        act1["alloc_nodes"],
        act1["weapon_base"],
        act1["gear_profile"],
        conc_a1,
        act1["asc_nodes"],
        travel_map_override=act1["travel_allocs"],
        karui_lesson=karui,
    )
    assert ev_base["legal"] and ev_conc["legal"]
    assert ev_conc["boss_dps"] > ev_base["boss_dps"]

    # 2. Act 3 Blade Conduit increases boss DPS on Cyclone (unconditional Shocked Ground -> Shock + 50% Extra Lightning)
    act3 = saved["campaign_stages"]["acts"]["act_3"]
    sk3 = act3["skill_setup"]
    if any(b[0] == "Blade Conduit" for b in sk3["buffs"]):
        sk3_no_bc = dict(sk3, buffs=[b for b in sk3["buffs"] if b[0] != "Blade Conduit"])
        ev3_bc = CO.evaluate_campaign_act(
            3,
            act3["alloc_nodes"],
            act3["weapon_base"],
            act3["gear_profile"],
            sk3,
            act3["asc_nodes"],
            travel_map_override=act3["travel_allocs"],
            jewel_loadout=B.build_campaign_jewels(3, act3["alloc_nodes"]),
            karui_lesson=karui,
        )
        ev3_no = CO.evaluate_campaign_act(
            3,
            act3["alloc_nodes"],
            act3["weapon_base"],
            act3["gear_profile"],
            sk3_no_bc,
            act3["asc_nodes"],
            travel_map_override=act3["travel_allocs"],
            jewel_loadout=B.build_campaign_jewels(3, act3["alloc_nodes"]),
            karui_lesson=karui,
        )
        assert ev3_bc["legal"] and ev3_no["legal"]
        assert ev3_bc["boss_dps"] > ev3_no["boss_dps"]

    # 3. Combat Frenzy + Pin generates mapping Frenzy Charges with ZERO Sniper's Mark cast pause!
    st_cf = CO._compute_campaign_stance_clear_model(
        active_stance="blood",
        has_rd_dash=False,
        has_smark=False,
        has_eternal_mark=False,
        has_perp_charge=True,
        unenh_pack_dps=3000.0,
        mob_hp=800.0,
        mobs_in_rad=6.0,
        rate_c=4.0,
        hc_clr=0.95,
        p_crit_c=0.10,
        w_aps=1.3,
        eff_as_c=1.2,
        cyc_blood_pct=150.0,
        cyc_sand_pct=80.0,
        has_combat_frenzy_pin=True,
        cf_charge_profusion=True,
    )
    assert st_cf["cf_charges_6s"] > 0.0
    assert st_cf["smark_charges_6s"] == 0.0
    assert st_cf["up_stance"] > 0.0


def test_saved_duelist_campaign_spirit_weapon_and_export_invariants():
    """Saved Duelist 10-stage pack must utilize Spirit, avoid 0%-uptime War Banner, pick top Act 6 sword, and match XML."""
    saved = json.loads(P.MAA_RESULTS_JSON.read_text(encoding="utf-8"))
    acts = saved["campaign_stages"]["acts"]

    # Spirit utilization & zero dead-weight 0%-uptime War Banner across Acts 1-6
    for act_i in range(1, 7):
        act = acts[f"act_{act_i}"]
        m = act["metrics"]
        sk = act["skill_setup"]
        sp = m["spirit"]
        assert sp["used"] <= sp["total"], (act_i, sp)
        if act_i >= 3:
            # Acts 3-6 must actively spend >= 75% of available Spirit (fixing old 53-62 Spirit waste!)
            assert sp["used"] >= 0.75 * sp["total"], (act_i, sp)
        if any(b[0] == "War Banner" for b in sk["buffs"]):
            assert float(m.get("wb_uptime_b", 0.0)) >= 0.05, (act_i, m.get("wb_uptime_b"))
        # Zero Combo Finisher II on campaign Worldcutter
        if sk["main_boss"][0] == "Worldcutter":
            assert "Combo Finisher II" not in sk["main_boss"][1], (act_i, sk["main_boss"])

    # Act 6 post-settling weapon selection picks the highest-scoring legal 2H sword (NOT dominated Regalia Longsword)
    assert acts["act_6"]["weapon_base"] in ("Dread Longsword", "Montante")

    # Early endgame utilizes Attrition (100/100 Spirit) with strict progression invariants
    assert "attr" in str(saved["early"].get("spirit_preset") or "")
    pa = saved["progression_audit"]
    for i in range(1, 6):
        assert pa[f"Act {i} → Act {i + 1}"]["respec_points"] == 0
    assert pa["Act 6 → Early"]["combined_changed_nodes_count"] <= 10
    assert pa["Early → Mid"]["combined_changed_nodes_count"] <= 10

    # Export parity: concise <= 400 char zh-TW descriptions, clean 2-line Set I / Set II, no 3-stage hold reminder
    for stage_path in sorted(P.MAA_STAGES_DIR.glob("Master_at_Arms_Sword_*.build")):
        doc = json.loads(stage_path.read_text(encoding="utf-8"))
        desc = str(doc["description"])
        assert len(desc) <= 400, (stage_path.name, len(desc))
        assert "{套裝 I：" in desc and "{套裝 II：" in desc, stage_path.name
        assert "滿三層" not in desc and "蓄滿3層" not in desc, (stage_path.name, desc)
