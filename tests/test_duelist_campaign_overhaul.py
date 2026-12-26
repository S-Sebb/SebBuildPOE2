"""Regression tests for PR #69: Duelist Acts 1-6 campaign overhaul, Priority-1 gem fixes, & Coming Calamity fix."""

from __future__ import annotations

import copy
import json

from sebbuild_poe2.core import gem_meta as GM
from sebbuild_poe2.core import paths as P
from sebbuild_poe2.maa_sword import builder as B
from sebbuild_poe2.maa_sword import campaign_opt as CO
from sebbuild_poe2.maa_sword import items_v4 as IV4
from sebbuild_poe2.maa_sword import optimizer as O


def test_priority1_attrition_and_blood_rage_and_ggpk_supports():
    """Priority-1 GGPK `Gems.lua` / `act_str.lua` / `sup_*.lua` metadata, exact gameIds, aliases, & tags."""
    att = GM.get_gem_meta("Attrition")
    assert att.tier == 4
    assert att.min_level == 4
    assert att.req_level == 10
    assert att.reservation_spirit == 30
    assert att.attr_profile == (4, "dual", "dual", "none")
    assert att.metadata_id == "Metadata/Items/Gem/SkillGemAttrition"
    assert "Metadata/Items/Gems/SkillGemAttrition" in att.all_metadata_ids
    assert att.req_at_level(4).req_str > 0 and att.req_at_level(10).req_str > 0 and att.req_at_level(20).req_str > 0

    br = GM.get_gem_meta("Blood Rage")
    assert br.tier == 7
    assert br.min_level == 7
    assert br.req_level == 22
    assert br.reservation_spirit == 0
    assert br.attr_profile == (7, "dual", "dual", "none")
    assert br.metadata_id == "Metadata/Items/Gems/SkillGemBloodRage"

    expected_ggpk_sups = (
        ("Stoicism I", 3, "Metadata/Items/Gem/SupportGemStoicism", "Metadata/Items/Gems/SkillGemStoicismSupport"),
        ("Rageforged I", 4, "Metadata/Items/Gem/SupportGemRageforged", "Metadata/Items/Gems/SkillGemRageforgedSupport"),
        ("Execute I", 1, "Metadata/Items/Gems/SupportGemExecute", "Metadata/Items/Gems/SkillGemExecuteSupport"),
        ("Lifetap", 2, "Metadata/Items/Gems/SupportGemLifetap", "Metadata/Items/Gems/SkillGemBloodMagicSupport"),
        (
            "Stomping Ground",
            1,
            "Metadata/Items/Gem/SupportGemStompingGround",
            "Metadata/Items/Gems/SkillGemStompingGroundSupport",
        ),
    )
    for sup_name, expected_tier, expected_game_id, expected_pob_alias in expected_ggpk_sups:
        sm = GM.get_gem_meta(sup_name)
        assert sm.is_support
        assert sm.tier == expected_tier, (sup_name, sm.tier)
        assert sm.metadata_id == expected_game_id, (sup_name, sm.metadata_id)
        assert expected_pob_alias in sm.all_metadata_ids, (sup_name, sm.all_metadata_ids)
    assert GM.get_gem_meta("Stomping Ground").tags == ("Attack", "Trigger", "AoE")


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
    """Verify Priority-1 T1-T5 support math, Stoicism temporal discount, & shared-skill / Ancestral Call gates."""
    m_conc = CO._support_multipliers(("Concentrated Area",), is_boss=True)
    assert abs(m_conc["more_area_dmg"] - 1.30) < 1e-9
    assert abs(m_conc["cost_m"] - 1.0) < 1e-9

    # Stoicism I/II (`sup_str.lua:7505-7568`): ramps 4%/5% per s up to 30%, reset on Dodge/Travel;
    # discounted honestly for campaign dodge-roll / Rending Dash cadence (clear discounted further vs boss).
    m_sto1_b = CO._support_multipliers(("Stoicism I",), is_boss=True)
    m_sto1_c = CO._support_multipliers(("Stoicism I",), is_boss=False)
    m_sto2_b = CO._support_multipliers(("Stoicism II",), is_boss=True)
    m_sto2_c = CO._support_multipliers(("Stoicism II",), is_boss=False)
    assert abs(m_sto1_b["more_dmg"] - 1.06) < 1e-9 and m_sto1_c["more_dmg"] < m_sto1_b["more_dmg"]
    assert abs(m_sto2_b["more_dmg"] - 1.075) < 1e-9 and m_sto2_c["more_dmg"] < m_sto2_b["more_dmg"]
    assert abs(m_sto1_b["cost_m"] - 1.0) < 1e-9 and abs(m_sto2_b["cost_m"] - 1.0) < 1e-9

    m_rf = CO._support_multipliers(("Rageforged II",), is_boss=True)
    assert m_rf["rageforged_tier"] == 2.0 and abs(m_rf["cost_m"] - 1.0) < 1e-9

    m_lt = CO._support_multipliers(("Lifetap",), is_boss=True)
    assert m_lt["has_lifetap"] == 1.0

    m_sg = CO._support_multipliers(("Stomping Ground",), is_boss=False)
    assert m_sg["has_stomping_ground"] == 1.0

    saved = json.loads(P.MAA_RESULTS_JSON.read_text(encoding="utf-8"))
    karui = saved["late"]["karui_lesson"]

    # Priority-1: Ancestral Call cannot support Worldcutter with Combo Finisher II (HasUsageCondition).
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
        karui_lesson=karui,
    )
    assert not ev_bad["legal"]
    assert ev_bad["rejected_reason"] == "illegal_ancestral_call_with_combo_finisher"

    # R1 Blocker #1: Shared active skill (boss == clear == Cyclone) with divergent supports MUST be rejected!
    act3 = saved["campaign_stages"]["acts"]["act_3"]
    div_cyc = dict(
        act3["skill_setup"],
        main_boss=("Cyclone", ("Concentrated Area", "Close Combat I", "Rage I")),
        main_clear=("Cyclone", ("Mobility", "Momentum", "Brutality II")),
    )
    ev_div = CO.evaluate_campaign_act(
        3,
        act3["alloc_nodes"],
        act3["weapon_base"],
        act3["gear_profile"],
        div_cyc,
        act3["asc_nodes"],
        travel_map_override=act3["travel_allocs"],
        jewel_loadout=B.build_campaign_jewels(3, act3["alloc_nodes"]),
        karui_lesson=karui,
    )
    assert not ev_div["legal"]
    assert ev_div["rejected_reason"] == "duplicate_active_skill_divergent_supports"


def test_r1_blockers_rageforged_clear_spend_attrition_hit_only_and_skill_isolation():
    """Regression tests for R1 Blockers #2 (Rageforged clear spend), #3 (Attrition hit-only & ttk_s), #4 (skill isolation)."""
    saved = json.loads(P.MAA_RESULTS_JSON.read_text(encoding="utf-8"))
    karui = saved["late"]["karui_lesson"]

    # R1 Blocker #2: Rageforged I/II on clear MUST spend Rage causally (reducing avg_rage_clr) and give 0% bonus at 0 Rage!
    act5 = saved["campaign_stages"]["acts"]["act_5"]
    sk5_base = copy.deepcopy(act5["skill_setup"])
    sk5_base_rf = dict(sk5_base, buffs=[b for b in sk5_base["buffs"] if b[0] != "Combat Frenzy"])
    sk5_no_rf = dict(sk5_base_rf, main_clear=("Cyclone", ("Rage III", "Mobility", "Momentum", "Burgeon II")))
    sk5_rf1 = dict(sk5_base_rf, main_clear=("Cyclone", ("Rage III", "Mobility", "Momentum", "Rageforged I")))
    sk5_rf1_no_rage = dict(
        sk5_base_rf, main_clear=("Cyclone", ("Brutality II", "Mobility", "Momentum", "Rageforged I"))
    )
    sk5_no_rf_no_rage = dict(
        sk5_base_rf, main_clear=("Cyclone", ("Brutality II", "Mobility", "Momentum", "Efficiency II"))
    )
    jwls5 = B.build_campaign_jewels(5, act5["alloc_nodes"])
    ev_no_rf = CO.evaluate_campaign_act(
        5,
        act5["alloc_nodes"],
        act5["weapon_base"],
        act5["gear_profile"],
        sk5_no_rf,
        act5["asc_nodes"],
        travel_map_override=act5["travel_allocs"],
        jewel_loadout=jwls5,
        karui_lesson=karui,
    )
    ev_rf1 = CO.evaluate_campaign_act(
        5,
        act5["alloc_nodes"],
        act5["weapon_base"],
        act5["gear_profile"],
        sk5_rf1,
        act5["asc_nodes"],
        travel_map_override=act5["travel_allocs"],
        jewel_loadout=jwls5,
        karui_lesson=karui,
    )
    ev_rf1_0r = CO.evaluate_campaign_act(
        5,
        act5["alloc_nodes"],
        act5["weapon_base"],
        act5["gear_profile"],
        sk5_rf1_no_rage,
        act5["asc_nodes"],
        travel_map_override=act5["travel_allocs"],
        jewel_loadout=jwls5,
        karui_lesson=karui,
    )
    ev_0r_base = CO.evaluate_campaign_act(
        5,
        act5["alloc_nodes"],
        act5["weapon_base"],
        act5["gear_profile"],
        sk5_no_rf_no_rage,
        act5["asc_nodes"],
        travel_map_override=act5["travel_allocs"],
        jewel_loadout=jwls5,
        karui_lesson=karui,
    )
    assert ev_no_rf["legal"] and ev_rf1["legal"] and ev_rf1_0r["legal"] and ev_0r_base["legal"]
    assert ev_rf1["avg_rage_clear"] < ev_no_rf["avg_rage_clear"], "Rageforged I clear must causally spend Rage!"
    assert ev_rf1_0r["avg_rage_clear"] == 0.0
    assert abs(ev_rf1_0r["clear_dps"] - ev_0r_base["clear_dps"]) < 1e-6, "0-Rage clear must get 0% Rageforged credit!"

    # R2 Codex #2: Channel-start events (t=3.000s) MUST NOT award premature Rage before a scheduled hit (t=3.015s)!
    avg_r_sep, _, rf_m_sep = CO._simulate_clear_rage_timeline(
        clr_is_chan=True,
        rageforged_tier=1.0,
        clr_rage_hit=5.0,
        hc_clr=1.0,
        rage_max=30.0,
        hit_iv_base=1.5075,
        hit_iv_r3=1.5075,
        t_sim=6.0,
        chan_restart_s=3.0,
    )
    # Hits land strictly at 1.5075s (5 Rage), 3.015s (10 Rage), 4.5225s (15 Rage); at t=3.000s Rage is still 5 < 10!
    assert abs(rf_m_sep - 1.0) < 1e-9, (
        f"Channel restart at 3.000s must not trigger Rageforged before 3.015s hit: {rf_m_sep}"
    )
    expected_avg_r = (5.0 * 1.5075 + 10.0 * 1.5075 + 15.0 * (6.0 - 4.5225)) / 6.0
    assert abs(avg_r_sep - expected_avg_r) < 1e-6, (avg_r_sep, expected_avg_r)

    # R1 Blocker #3 (Endgame): Attrition is Hit-only (Bleed DoT untouched!) & `32M / eff_dps_32m == ttk_s`!
    e_attr = copy.deepcopy(saved["early"])
    e_attr["spirit_preset"] = "hob_attr_vit2"
    e_no_attr = copy.deepcopy(saved["early"])
    e_no_attr["spirit_preset"] = "hob_vit2"
    r_attr, *_ = O._replay_tier("early", e_attr)
    r_no_attr, *_ = O._replay_tier("early", e_no_attr)
    for prof in ("std", "exp"):
        ba = r_attr["offense"][prof]
        bn = r_no_attr["offense"][prof]
        assert abs(32_000_000.0 / float(ba["eff_dps_32m"]) - float(ba["ttk_s"])) < 0.15, (
            prof,
            ba["eff_dps_32m"],
            ba["ttk_s"],
        )
        assert ba["eff_dps_32m"] > bn["eff_dps_32m"] * 1.15
        # Attrition scales Hits only (never Bleed DoT); small <=1% bleed delta is solely from hitting low-life earlier.
        if float(bn["bleed_dps"]) > 0.0:
            assert abs(float(ba["bleed_dps"]) / float(bn["bleed_dps"]) - 1.0) < 0.01, (
                prof,
                ba["bleed_dps"],
                bn["bleed_dps"],
            )
        else:
            assert float(ba["bleed_dps"]) == 0.0

    # R1 Blocker #4: Sandblast & Blade Conduit compute crit/base damage from their OWN linked supports
    # (never inheriting boss skill supports or boss Channelling scaling).
    if any(b[0] == "Sandblast" for b in sk5_base["buffs"]):
        sk5_sb_crit = dict(
            sk5_base,
            buffs=[
                ("Sandblast", ("Concentrated Area", "Close Combat II", "Supercritical")) if b[0] == "Sandblast" else b
                for b in sk5_base["buffs"]
            ],
        )
        sk5_sb_eff = dict(
            sk5_base,
            buffs=[
                ("Sandblast", ("Concentrated Area", "Close Combat II", "Efficiency II")) if b[0] == "Sandblast" else b
                for b in sk5_base["buffs"]
            ],
        )
        ev_sb_crit = CO.evaluate_campaign_act(
            5,
            act5["alloc_nodes"],
            act5["weapon_base"],
            act5["gear_profile"],
            sk5_sb_crit,
            act5["asc_nodes"],
            travel_map_override=act5["travel_allocs"],
            jewel_loadout=jwls5,
            karui_lesson=karui,
        )
        ev_sb_eff = CO.evaluate_campaign_act(
            5,
            act5["alloc_nodes"],
            act5["weapon_base"],
            act5["gear_profile"],
            sk5_sb_eff,
            act5["asc_nodes"],
            travel_map_override=act5["travel_allocs"],
            jewel_loadout=jwls5,
            karui_lesson=karui,
        )
        assert ev_sb_crit["legal"] and ev_sb_eff["legal"]
        assert ev_sb_crit["boss_dps"] != ev_sb_eff["boss_dps"], "Sandblast must use its own linked crit supports!"

    if any(b[0] == "Blade Conduit" for b in sk5_base["buffs"]):
        sk5_bc_heft = dict(
            sk5_base,
            buffs=[
                ("Blade Conduit", ("Cooldown Recovery II", "Efficiency II", "Heft")) if b[0] == "Blade Conduit" else b
                for b in sk5_base["buffs"]
            ],
        )
        sk5_bc_plain = dict(
            sk5_base,
            buffs=[
                ("Blade Conduit", ("Cooldown Recovery II", "Efficiency II")) if b[0] == "Blade Conduit" else b
                for b in sk5_base["buffs"]
            ],
        )
        ev_bc_heft = CO.evaluate_campaign_act(
            5,
            act5["alloc_nodes"],
            act5["weapon_base"],
            act5["gear_profile"],
            sk5_bc_heft,
            act5["asc_nodes"],
            travel_map_override=act5["travel_allocs"],
            jewel_loadout=jwls5,
            karui_lesson=karui,
        )
        ev_bc_plain = CO.evaluate_campaign_act(
            5,
            act5["alloc_nodes"],
            act5["weapon_base"],
            act5["gear_profile"],
            sk5_bc_plain,
            act5["asc_nodes"],
            travel_map_override=act5["travel_allocs"],
            jewel_loadout=jwls5,
            karui_lesson=karui,
        )
        assert ev_bc_heft["legal"] and ev_bc_plain["legal"]
        assert ev_bc_heft["boss_dps"] > ev_bc_plain["boss_dps"], "Blade Conduit must use its own linked Heft support!"

    # R2 Codex #1: Slicing Winds clear wave MUST use its own linked supports (e.g. Heft) & non-channel scaling!
    sk5_sw_base_buffs = [b for b in sk5_base["buffs"] if b[0] != "Slicing Winds"]
    _sw_base_clean = [b for b in sk5_sw_base_buffs if b[0] != "Attrition"]
    _sw_extra = (
        [("Sniper's Mark", ())] if not any(b[0] in ("Combat Frenzy", "Sniper's Mark") for b in _sw_base_clean) else []
    )
    sk5_sw_heft = dict(
        sk5_base,
        buffs=[*_sw_base_clean, *_sw_extra, ("Slicing Winds", ("Heft", "Perpetual Charge"))],
    )
    sk5_sw_plain = dict(
        sk5_base,
        buffs=[*_sw_base_clean, *_sw_extra, ("Slicing Winds", ("Perpetual Charge",))],
    )
    ev_sw_heft = CO.evaluate_campaign_act(
        5,
        act5["alloc_nodes"],
        act5["weapon_base"],
        act5["gear_profile"],
        sk5_sw_heft,
        act5["asc_nodes"],
        jewel_loadout=jwls5,
        karui_lesson=karui,
    )
    ev_sw_plain = CO.evaluate_campaign_act(
        5,
        act5["alloc_nodes"],
        act5["weapon_base"],
        act5["gear_profile"],
        sk5_sw_plain,
        act5["asc_nodes"],
        jewel_loadout=jwls5,
        karui_lesson=karui,
    )
    assert ev_sw_heft["legal"] and ev_sw_plain["legal"]
    assert ev_sw_heft["clear_dps"] > ev_sw_plain["clear_dps"], (
        "Heft on Slicing Winds must increase Slicing Winds clear wave DPS!"
    )

    # Claude nit: Zero campaign skill candidates across Acts 1-6 may have divergent supports on the same boss/clear skill.
    for act_i in range(1, 7):
        for cand in CO._campaign_skill_candidates(act_i):
            if cand["main_boss"][0] == cand["main_clear"][0]:
                assert tuple(cand["main_boss"][1]) == tuple(cand["main_clear"][1]), (act_i, cand["id"])


def test_campaign_mechanics_blade_conduit_perforate_combat_frenzy_lifetap():
    """Verify Blade Conduit, Perforate+Conc Area, and Combat Frenzy+Pin cooldown mechanics behave causally."""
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

    # 2. Combat Frenzy + Pin generates mapping Frenzy Charges with ZERO Sniper's Mark pause & scales with CD!
    st_cf_fast = CO._compute_campaign_stance_clear_model(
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
        combat_frenzy_cd_s=5.5,
        cf_charge_profusion=True,
    )
    st_cf_slow = CO._compute_campaign_stance_clear_model(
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
        combat_frenzy_cd_s=7.5,
        cf_charge_profusion=False,
    )
    assert st_cf_fast["cf_charges_6s"] > st_cf_slow["cf_charges_6s"] > 0.0
    assert st_cf_fast["smark_charges_6s"] == 0.0
    assert st_cf_fast["up_stance"] > 0.0


def test_saved_duelist_campaign_spirit_weapon_and_export_invariants():
    """Saved Duelist 10-stage pack must utilize Spirit, avoid 0%-uptime War Banner, pick top Act 6 sword, and match XML."""
    saved = json.loads(P.MAA_RESULTS_JSON.read_text(encoding="utf-8"))
    acts = saved["campaign_stages"]["acts"]

    for act_i in range(1, 7):
        act = acts[f"act_{act_i}"]
        m = act["metrics"]
        sk = act["skill_setup"]
        sp = m["spirit"]
        assert sp["used"] <= sp["total"], (act_i, sp)
        if act_i >= 3:
            assert sp["used"] >= 0.75 * sp["total"], (act_i, sp)
        if any(b[0] == "War Banner" for b in sk["buffs"]):
            assert float(m.get("wb_uptime_b", 0.0)) >= 0.05, (act_i, m.get("wb_uptime_b"))
        if sk["main_boss"][0] == sk["main_clear"][0]:
            assert tuple(sk["main_boss"][1]) == tuple(sk["main_clear"][1]), (act_i, sk["main_boss"], sk["main_clear"])
        if sk["main_boss"][0] == "Worldcutter":
            assert "Combo Finisher II" not in sk["main_boss"][1], (act_i, sk["main_boss"])

    assert acts["act_6"]["weapon_base"] in ("Dread Longsword", "Montante")
    assert int(saved["early"]["spirit"]["used"]) <= int(saved["early"]["spirit"]["total"])
    assert bool((saved["early"].get("skill_gem_slots") or {}).get("legal", False))
    pa = saved["progression_audit"]
    for i in range(1, 6):
        assert pa[f"Act {i} → Act {i + 1}"]["respec_points"] == 0
    assert pa["Act 6 → Early"]["combined_changed_nodes_count"] <= 10
    assert pa["Early → Mid"]["combined_changed_nodes_count"] <= 10

    for stage_path in sorted(P.MAA_STAGES_DIR.glob("Master_at_Arms_Sword_*.build")):
        doc = json.loads(stage_path.read_text(encoding="utf-8"))
        desc = str(doc["description"])
        assert len(desc) <= 650, (stage_path.name, len(desc))
        assert "{清怪：}" in desc and "{打王：}" in desc, stage_path.name
        if "Act_1" in stage_path.name:
            assert "{套裝 I" not in desc and "{套裝 II" not in desc, stage_path.name
        else:
            assert "{套裝 I" in desc and "{套裝 II" in desc, stage_path.name
        assert "滿三層" not in desc and "蓄滿3層" not in desc, (stage_path.name, desc)
