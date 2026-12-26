"""Targeted regression tests for PR #68: deep audit & honest modeling of all remaining PoE2 1.0
Sword skills, public meta tech, bespoke Knight (`Duelist2`), and all 3 MAA Warbands (`Redblade`,
`Brinerot`, `Mutewind`).
"""

from __future__ import annotations

import copy
import dataclasses
import json
import xml.etree.ElementTree as ET

from sebbuild_poe2.core import paths as P
from sebbuild_poe2.core import stage_export as SE
from sebbuild_poe2.maa_sword import builder as B
from sebbuild_poe2.maa_sword import engine as v4
from sebbuild_poe2.maa_sword import items as v2_items
from sebbuild_poe2.maa_sword import items_base as v2_mod
from sebbuild_poe2.maa_sword import items_v4 as v4s
from sebbuild_poe2.maa_sword import optimizer as opt


def _load_results() -> dict:
    return json.loads((P.RESULTS_DIR / "maa_sword_results.json").read_text(encoding="utf-8"))


def test_priority1_sword_skill_and_warband_tables() -> None:
    """Verify Priority-1 datamine tables for Rain of Steel, Blade Plunge, Fangs of Agnar, and all 3 Warbands."""
    ros20 = v4.RAIN_OF_STEEL_FULL[20]
    assert ros20["mana"] == 73.0
    assert ros20["ad_pct"] == 362.0
    assert ros20["eruption_pct"] == 78.0

    bp20 = v4.BLADE_PLUNGE_FULL[20]
    assert bp20["mana_s"] == 53.0
    assert bp20["ad_pct"] == 94.0
    assert bp20["exp_pct"] == 120.0
    assert bp20["sand_pct"] == 43.0
    assert abs(bp20["blood_dps"] - 536.9) < 0.2

    foa15 = v4.FANGS_OF_AGNAR_FULL[15]
    assert foa15["slam_pct"] > 0.0
    foa18 = v4.FANGS_OF_AGNAR_FULL[18]
    assert foa18["slam_pct"] == 528.0
    assert foa18["crystal_pct"] == 88.0
    assert foa18["swing_pct"] == 212.0

    # Priority-1 `Unique_Two_Hand_Swords.txt:56`: fixed Level 15 Fangs of Agnar across all tiers
    agnar = v2_items.make_agnar("chase", 95)
    assert any("Grants Skill: Level 15 Fangs of Agnar" in ln for ln in agnar.unique_lines)

    assert v4.WARBAND_REDBLADE_TBL[20]["flare_pct"] == 163.0
    assert v4.WARBAND_REDBLADE_TBL[20]["eruption_pct"] == 326.0
    assert v4.WARBAND_BRINEROT_TBL[20]["bolt_pct"] == 40.0
    assert v4.WARBAND_BRINEROT_TBL[20]["arc_pct"] == 187.0
    assert v4.WARBAND_MUTEWIND_TBL[20] == 326.0


def test_meta_uniques_parse_cleanly_under_roll_policy() -> None:
    """Verify The Taming, Wake of Destruction, The Coming Calamity, and Constricting Command parse cleanly."""
    taming = v4s.make_the_taming("chase")
    wake = v4s.make_wake_of_destruction("chase")
    calamity = v4s.make_the_coming_calamity("chase")
    constrict = v4s.make_constricting_command("chase")

    wep = v2_items.make_agnar("chase", 95)
    s_taming = v2_mod.aggregate_gear([wep, taming])["global"]
    s_wake = v2_mod.aggregate_gear([wep, wake])["global"]
    s_cal = v2_mod.aggregate_gear([wep, calamity])["global"]
    s_con = v2_mod.aggregate_gear([wep, constrict])["global"]

    assert s_taming["wind_taming_ground_chance_pct"] > 0.0
    assert s_taming["inc_dmg_per_ele_ailment"] > 0.0
    assert s_wake["drop_shocked_ground_moving"] > 0.0
    assert s_cal["coming_calamity_triherald"] > 0.0
    assert s_cal["enemies_zero_ele_res"] > 0.0
    assert s_con["surrounded_fewer_enemies"] == 3.0


def test_seething_metal_strict_buried_blade_and_ready_stance_gates() -> None:
    """Seething Metal must grant 0 DPS and 0 flashy credit without BOTH Buried Blades AND Ready Stance."""
    d = _load_results()
    chase = d["chase"]

    # Case 1: 30 Spirit reserved for Seething Metal, NO Buried Blade generator -> strictly inactive & 0 credit!
    p_no_bb = opt._make_fc_variant_payload(
        chase,
        clear_skill_mode="cyclone",
        sp_pre="seething_hob_berserk_vit2",
        gs_override={"amulet_mode": "rare_melee_spirit_attr", "special_variants": ()},
        ss_override={"Cyclone": ["Magnified Area II", "Momentum", "Burgeon II", "Rage III", "Mobility"]},
        drop_travel=True,
    )
    res_no_bb, _, _, _, _ = opt._replay_tier("chase", p_no_bb)
    sm_no_bb = res_no_bb["seething_metal"]
    assert sm_no_bb["reserved"] is True
    assert sm_no_bb["active"] is False
    assert sm_no_bb["boss_dps"] == 0.0
    assert sm_no_bb["clear_dps"] == 0.0
    m_no_bb = opt.extract_maa_fun_comfort_metrics(res_no_bb, "chase")
    assert "seething_metal" not in m_no_bb.verified_flashy_visual_sources
    assert "seething_metal" not in m_no_bb.verified_auto_trigger_sources

    # Case 2: Buried Blades active (Blade Plunge + Rain of Steel) BUT Ready Stance disabled (map_stance_mode="none",
    # use_bloodied_blade=False, use_sand_scour=False) -> strictly 0 Seething Metal DPS & 0 flashy credit!
    p_no_stance = opt._make_fc_variant_payload(
        chase,
        clear_skill_mode="blade_plunge",
        sp_pre="seething_hob_berserk_vit2",
        gs_override={"amulet_mode": "rare_melee_spirit_attr", "special_variants": ()},
        rot_override={"use_bloodied_blade": False, "use_sand_scour": False, "map_stance_mode": "none"},
        opt_override={"use_rain_of_steel": True},
        drop_travel=True,
    )
    res_ns, _, _, _, _ = opt._replay_tier("chase", p_no_stance)
    sm_ns = res_ns["seething_metal"]
    assert sm_ns["reserved"] is True
    assert sm_ns["active"] is False
    assert sm_ns["boss_dps"] == 0.0
    assert sm_ns["clear_dps"] == 0.0
    m_ns = opt.extract_maa_fun_comfort_metrics(res_ns, "chase")
    assert "seething_metal" not in m_ns.verified_flashy_visual_sources
    assert "seething_metal" not in m_ns.verified_auto_trigger_sources

    # Case 3: 30 Spirit reserved + Rain of Steel Buried Blades + Ready Stance -> active + positive DPS + flashy credit!
    p_ros = opt._make_fc_variant_payload(
        chase,
        clear_skill_mode="cyclone",
        sp_pre="seething_hob_berserk_vit2",
        gs_override={"amulet_mode": "rare_melee_spirit_attr", "special_variants": ()},
        rot_override={"use_bloodied_blade": True, "map_stance_mode": "blood", "map_charge_route": "rd_kill"},
        opt_override={"use_rain_of_steel": True},
        drop_travel=True,
    )
    res_ros, _, _, _, _ = opt._replay_tier("chase", p_ros)
    sm_ros = res_ros["seething_metal"]
    assert sm_ros["active"] is True
    assert sm_ros["boss_dps"] > 0.0
    assert sm_ros["clear_dps"] > 0.0
    assert "rain_of_steel" in sm_ros["buried_blade_sources"]
    m_ros = opt.extract_maa_fun_comfort_metrics(res_ros, "chase")
    assert "seething_metal" in m_ros.verified_flashy_visual_sources
    assert "seething_metal" in m_ros.verified_auto_trigger_sources


def test_rain_of_steel_honest_cast_time_sustain_and_manual_actions() -> None:
    """Supplemental Rain of Steel must apply 0.50x AS cast-time displacement, displaced Cyclone clear cost/leech, and setup_presses_per_10s."""
    d = _load_results()
    chase = opt._make_fc_variant_payload(d["chase"], clear_skill_mode="cyclone")
    res_base, _, _, _, _ = opt._replay_tier("chase", chase)
    p_ros = opt._make_fc_variant_payload(chase, opt_override={"use_rain_of_steel": True}, drop_travel=True)
    res_ros, _, _, _, _ = opt._replay_tier("chase", p_ros)
    ros = res_ros["rain_of_steel"]
    assert ros["active"] is True
    assert ros["supplemental"] is True
    assert ros["boss_time_frac"] > 0.0
    assert ros["clear_time_frac"] > 0.0
    # Displaced Cyclone hit-based clear recovery must decrease consistently by (1 - clear_time_frac)!
    assert res_ros["offense"]["sustain_detail"]["clear_rec_s"] < res_base["offense"]["sustain_detail"]["clear_rec_s"]
    assert (
        res_ros["manual_actions"]["mapping"]["setup_presses_per_10s"]
        > res_base["manual_actions"]["mapping"]["setup_presses_per_10s"]
    )
    assert any(
        isinstance(a, dict) and a.get("skill") == "Rain of Steel"
        for a in res_ros["manual_actions"]["bossing"]["setup_actions"]
    )
    assert any(
        "Rain of Steel" in s
        for s in (
            list(res_ros["manual_actions"]["mapping"].get("optional_setup_inputs") or ())
            + list(res_ros["manual_actions"]["mapping"].get("recurring_setup_inputs") or ())
        )
    )


def test_ws3_greentusk_deterministic_swap_sensitivity_and_daresso_chariot() -> None:
    """Verify deterministic WS3 Greentusk math, swap-time sensitivity, DualWieldOnly Gladiator's Prowess, and Daresso Chariot."""
    d = _load_results()
    chase = d["chase"]

    res_base, _, _, _, _ = opt._replay_tier("chase", chase)
    p_gt = opt._make_fc_variant_payload(chase, gs_override={"use_ws3_greentusk": True}, drop_travel=True)
    res_gt, bp_gt, it_gt, jl_gt, jd_gt = opt._replay_tier("chase", p_gt)
    ws3_fast = res_gt["ws3_greentusk"]
    assert ws3_fast["active"] is True
    assert ws3_fast["chronological"] is True
    assert ws3_fast["frenzy_gain_on_boss"] == 3
    assert ws3_fast["engage_base_gem_lv"] == 20
    assert ws3_fast["engage_base_mana"] == v4.ENGAGE_MANA_BY_LV[ws3_fast["engage_lv"]]
    assert "Rapid Attacks II" in ws3_fast["engage_supports"]
    assert "Charge Profusion I" not in ws3_fast["engage_supports"]
    assert ws3_fast["engage_cost_mult"] == 1.0
    assert ws3_fast["engage_cost"] == round(ws3_fast["engage_base_mana"], 1)
    assert ws3_fast["boss_weapon_swaps_48cyc"] >= 2
    assert res_gt["manual_actions"]["bossing"]["weapon_swaps_per_boss_fight"] >= 2
    assert any(
        isinstance(a, dict) and a.get("skill") == "Engage" for a in res_gt["manual_actions"]["bossing"]["setup_actions"]
    )

    # Swap-time sensitivity: increasing Set III swap latency strictly reduces chronological boss DPS & Parried hit frac!
    bp_slow = dataclasses.replace(bp_gt, ws3_swap_overhead_s=2.5)
    res_gt_slow = v4.simulate_v3_build_tier(
        bp_slow,
        "chase",
        fixed_alloc_nodes=chase["alloc_nodes"],
        travel_allocs_override=chase.get("travel_allocs"),
        ws2_nodes_override=chase.get("weapon_set_2_nodes"),
        ws1_nodes_override=chase.get("weapon_set_1_nodes"),
        items_override=it_gt,
        jewel_loadout=jl_gt,
        disconnected_nodes=jd_gt or (),
        amulet_anoint=chase.get("anoint_name", ""),
        enforce_price_cap=False,
    )
    ws3_slow = res_gt_slow["ws3_greentusk"]
    assert res_gt["offense"]["std"]["steady_state_dps"] > res_gt_slow["offense"]["std"]["steady_state_dps"]
    assert ws3_fast["parried_hit_frac"] > ws3_slow["parried_hit_frac"]
    assert ws3_slow["wc_parry_covered"] is False

    # Priority-1 Dual Greentusk Parried duration (`Keywords.txt:4144-4152` 2.0s + 2x 1.0s global `parry_duration_ms_+`
    # from dual Sanctuary Swords per `Bases/sword.lua:44` & `ModRunes.lua:9323 localMod=false` -> 4.0s total, 3.75s usable):
    # - With 2.5s swap overhead (1.5s usable), Worldcutter NEVER catches Parried (`wc_parried_casts == 0`).
    # - Without Combo Finisher II at 0.25s swap, Worldcutter releases at ~2.8-3.4s <= 3.75s CAN catch Parried chronologically!
    assert abs(ws3_fast["parried_eff_s"] - 3.75) < 1e-6
    assert ws3_slow["wc_parried_casts"] == 0
    assert ws3_slow["wc_parry_covered"] is False
    wc_no_cf = tuple(s for s in (bp_gt.wc_supports or ()) if s != "Combo Finisher II")
    bp_nocf = dataclasses.replace(bp_gt, wc_supports=wc_no_cf)
    res_gt_nocf = v4.simulate_v3_build_tier(
        bp_nocf,
        "chase",
        fixed_alloc_nodes=chase["alloc_nodes"],
        travel_allocs_override=chase.get("travel_allocs"),
        ws2_nodes_override=chase.get("weapon_set_2_nodes"),
        ws1_nodes_override=chase.get("weapon_set_1_nodes"),
        items_override=it_gt,
        jewel_loadout=jl_gt,
        disconnected_nodes=jd_gt or (),
        amulet_anoint=chase.get("anoint_name", ""),
        enforce_price_cap=False,
    )
    assert res_gt_nocf["ws3_greentusk"]["min_wc_arrival_after_ws2_s"] < 3.75
    assert int(res_gt_nocf["ws3_greentusk"]["wc_parried_casts"]) > 0

    # Gladiator's Prowess is DualWieldOnly: 0 boss/clear delta on 2H Greatsword!
    p_gp = opt._make_fc_variant_payload(chase, opt_override={"use_gladiators_prowess": True})
    res_gp, _, _, _, _ = opt._replay_tier("chase", p_gp)
    assert res_gp["gladiators_prowess_active"] is False
    assert abs(res_gp["bossing"]["std_eff_dps_32m"] - res_base["bossing"]["std_eff_dps_32m"]) < 1.0

    # Knight Liberator's Chariot with Daresso's Passion (50 Glory) vs without (100 Glory)
    ws1_k = set(chase.get("weapon_set_1_nodes") or ())
    tg_k = v4.TreeGraph("Duelist", ascendancy_id="Duelist2", asc_nodes=(), roots=[str(chase["root_node"])])
    base_k_nodes = [n for n in chase["alloc_nodes"] if n not in ws1_k]
    while len(base_k_nodes) + len(chase.get("disconnected_nodes") or ()) > 121:
        ks = set(base_k_nodes) | {str(chase["root_node"])}
        leaf = next(
            n
            for n in reversed(base_k_nodes)
            if n not in set(chase.get("alloc_jewel_sockets") or ())
            and sum(1 for nb in tg_k.adj.get(n, ()) if nb in ks) == 1
        )
        base_k_nodes.remove(leaf)
    p_k_no = opt._make_fc_variant_payload(
        chase,
        asc_preset_override="knight_banner_chariot_crusade_squire_smark_maraketh",
        ss_override={"Liberator's Chariot": ["Brutality I"]},
        drop_travel=True,
    )
    p_k_no["alloc_nodes"] = list(base_k_nodes)
    p_k_no["weapon_set_1_nodes"] = []
    p_k_no["weapon_set_2_nodes"] = []
    p_k_dp = opt._make_fc_variant_payload(
        chase,
        asc_preset_override="knight_banner_chariot_crusade_squire_smark_maraketh",
        ss_override={"Liberator's Chariot": ["Daresso's Passion", "Brutality I"]},
        drop_travel=True,
    )
    p_k_dp["alloc_nodes"] = list(base_k_nodes)
    p_k_dp["weapon_set_1_nodes"] = []
    p_k_dp["weapon_set_2_nodes"] = []
    res_k_no, _, _, _, _ = opt._replay_tier("chase", p_k_no)
    res_k_dp, _, _, _, _ = opt._replay_tier("chase", p_k_dp)
    assert res_k_dp["bossing"]["std_eff_dps_32m"] > res_k_no["bossing"]["std_eff_dps_32m"]


def test_all_three_warbands_require_ws3_weapon_and_export_cleanly() -> None:
    """Verify Redblade, Brinerot, and Mutewind require a dedicated Set III thrown sword (equipped, priced, exported)."""
    d = _load_results()
    chase = copy.deepcopy(d["chase"])
    chase["clear_skill_mode"] = "cyclone"
    chase["gear_spec"] = {**chase["gear_spec"], "use_ws3_greentusk": False}
    chase.setdefault("manual_actions", {}).setdefault("rotation_flags", {}).update(
        {"use_slicing_winds": False, "map_stance_mode": "none", "map_charge_route": "none"}
    )
    chase["use_slicing_winds"] = False
    chase.pop("travel_allocs", None)
    expected = {
        "maa_redblade_warband_malice": ("redblade", "Forge of the Molten One"),
        "maa_brinerot_warband_malice": ("brinerot", "Conduit of the Stormy Seas"),
        "maa_mutewind_warband_malice": ("mutewind", "Tempest of the Snowy Peaks"),
    }
    # Without dedicated Weapon3 -> strictly inactive (zero thrown-weapon bonus!)
    res_base_wb, _, _, _, _ = opt._replay_tier("chase", chase)
    p_no_w3 = opt._make_fc_variant_payload(chase, asc_preset_override="maa_mutewind_warband_malice", drop_travel=True)
    res_no_w3, _, _, _, _ = opt._replay_tier("chase", p_no_w3)
    assert res_no_w3["warband_summary"]["active"] is False
    assert res_no_w3["warband_summary"].get("reason") == "no_ws3_thrown_weapon"

    # Defensive Set III isolation: Agnar equipped ONLY in Weapon3 must NOT unlock WS1 Fangs of Agnar!
    p_w3_agnar_only = opt._make_fc_variant_payload(
        chase,
        clear_skill_mode="fangs_of_agnar",
        asc_preset_override="maa_mutewind_warband_mountain",
        gs_override={"ws3_warband_sword_base": "Agnar"},
        drop_travel=True,
    )
    res_w3_ag, _, _, _, _ = opt._replay_tier("chase", p_w3_agnar_only)
    assert res_w3_ag["clear_skill_detail"]["has_agnar"] is False

    for preset, (wb_key, sk_name) in expected.items():
        p_wb = opt._make_fc_variant_payload(
            chase,
            asc_preset_override=preset,
            gs_override={"ws3_warband_sword_base": "Greatsword", "use_ws3_greentusk": False},
            drop_travel=True,
        )
        res_wb, _, it_wb, _, _ = opt._replay_tier("chase", p_wb)
        ws = res_wb["warband_summary"]
        assert ws["active"] is True
        assert ws["warband"] == wb_key
        assert ws["skill"] == sk_name
        assert res_wb["manual_actions"]["mapping"]["setup_presses_per_10s"] >= (
            res_base_wb["manual_actions"]["mapping"]["setup_presses_per_10s"] + 1.0 - 1e-6
        )
        assert any(it.slot == "Weapon3" for it in it_wb)
        led = opt.build_maa_whole_build_cost_ledger(
            "chase", res_wb, it_wb, (), anoint_name=chase.get("anoint_name", "")
        )
        assert any(u["slot"] == "Weapon3" for u in led["unknown_unpriced_components"])

        # Export Set III thrown sword + Set III-only Warband skill into PoB2 XML!
        bar_wb = B.stage_skill_bar(10, res_wb)
        a_wb = res_wb["attributes"]
        st_wb = B._make_pob_stage_spec(
            snum=10,
            sname="Chase",
            clv=int(res_wb["char_lv"]),
            pts=len(res_wb["alloc_nodes"]),
            alloc_nodes=list(res_wb["alloc_nodes"]),
            disc_list=list(res_wb.get("disconnected_nodes") or ()),
            ws1_nodes=list(res_wb.get("weapon_set_1_nodes") or ()),
            ws2_nodes=list(res_wb.get("weapon_set_2_nodes") or ()),
            asc_nodes=list(res_wb["asc_nodes"]),
            ws1_tmap=dict(res_wb.get("travel_allocs") or ()),
            sbar=bar_wb,
            attrs=(int(a_wb["str"]), int(a_wb["dex"]), int(a_wb["int"])),
            gear_list=list(res_wb.get("gear_summary") or ()),
            end_result=res_wb,
        )
        assert "Weapon 1 Set 3" in st_wb.items_by_slot
        xml_wb = SE.build_pob2_xml_with_weapon_sets(
            [st_wb],
            class_name="Duelist",
            ascend_class_name="Master at Arms",
            gem_meta_map=B._CORE_GEM_META,
            num_weapon_sets=3,
            validate=True,
        )
        root_wb = ET.fromstring(xml_wb)
        wb_el = next(
            sk for sk in root_wb.findall(".//Skill") if any(g.get("nameSpec") == sk_name for g in sk.findall("Gem"))
        )
        assert wb_el.get("set1") == "false"
        assert wb_el.get("set2") == "false"
        assert wb_el.get("set3") == "true"


def test_results_deep_audit_coverage_and_head_to_head() -> None:
    """Verify persisted Late & Chase results pass >=75% of combined optimum, have audit tables, and accepted Knight + Warbands."""
    d = _load_results()
    expected_audit_skills = {
        "Arctic Cyclone",
        "Blade Conduit",
        "Blade Plunge",
        "Charged Slash",
        "Earthrend",
        "Echoing Strikes",
        "Engage",
        "Eviscerate",
        "Fangs of Agnar",
        "Gladiator's Prowess",
        "Haemorrhage",
        "Infernal Step",
        "Perforate",
        "Rain of Steel",
        "Seething Metal",
        "Skewer",
    }
    for tier in ("late", "chase"):
        se = d[tier]["search_evidence"]
        audit = se.get("unmodeled_sword_skills_audit") or {}
        assert expected_audit_skills.issubset(audit.keys())

        # Shipped winner must clear >= 75% of combined optimum on Boss Std, Boss Exp, AND Clear!
        fc_bd = se["fun_comfort_breakdown"]
        assert fc_bd["std_ratio"] >= 0.75, f"{tier} std_ratio {fc_bd['std_ratio']} < 0.75"
        assert fc_bd["exp_ratio"] >= 0.75, f"{tier} exp_ratio {fc_bd['exp_ratio']} < 0.75"
        assert fc_bd["clear_ratio"] >= 0.75, f"{tier} clear_ratio {fc_bd['clear_ratio']} < 0.75"

        cov = (se.get("fun_comfort_archetype_coverage") or {}).get("pass2") or {}
        assert cov["knight_2h"]["accepted"] > 0, f"{tier} knight_2h must have accepted builds"
        assert cov["knight_honourbound"]["accepted"] > 0, f"{tier} knight_honourbound must have accepted builds"

        h2h = se.get("deep_audit_head_to_head") or {}
        req_ok_cats = [
            "knight_2h",
            "knight_honourbound",
            "warband_redblade",
            "warband_brinerot",
            "warband_mutewind",
            "seething_metal",
            "rain_of_steel",
            "blade_plunge",
            "eviscerate",
            "ws3_greentusk",
        ]
        if tier == "chase":
            req_ok_cats.extend(["the_taming", "infernal_step", "fangs_of_agnar", "wake_of_destruction"])
        for cat in req_ok_cats:
            assert cat in h2h, f"{tier} missing deep_audit_head_to_head[{cat}]"
            assert h2h[cat]["hard_ok"] is True, f"{tier} {cat} must have a hard_ok=True comparison build"
            assert h2h[cat]["verified_div"] > 0.0, f"{tier} {cat} verified_div must be populated"
        assert "the_taming" in h2h and h2h["the_taming"]["verified_div"] > 0.0
        assert "infernal_step" in h2h and h2h["infernal_step"]["verified_div"] > 0.0
        assert "fangs_of_agnar" in h2h, f"{tier} must record fangs_of_agnar head-to-head evidence"


def test_end_to_end_export_for_newly_modeled_skills_and_ws3_greentusk() -> None:
    """Verify builder.stage_skill_bar and Set III-only Engage + Dual Greentusk XML export."""
    d = _load_results()
    chase = d["chase"]

    # 1. Seething Metal + Rain of Steel
    p_sm = opt._make_fc_variant_payload(
        chase,
        sp_pre="seething_hob_berserk_vit2",
        gs_override={"amulet_mode": "rare_melee_spirit_attr"},
        opt_override={"use_rain_of_steel": True},
        drop_travel=True,
    )
    res_sm, _, _, _, _ = opt._replay_tier("chase", p_sm)
    bar_sm = {sk for sk, _, _ in B.stage_skill_bar(10, res_sm)}
    assert "Seething Metal" in bar_sm
    assert "Rain of Steel" in bar_sm

    # 2. Blade Plunge
    p_bp = opt._make_fc_variant_payload(chase, clear_skill_mode="blade_plunge", drop_travel=True)
    res_bp, _, _, _, _ = opt._replay_tier("chase", p_bp)
    bar_bp = {sk for sk, _, _ in B.stage_skill_bar(10, res_bp)}
    assert "Blade Plunge" in bar_bp

    # 3. Fangs of Agnar (WS1 Agnar)
    p_foa = opt._make_fc_variant_payload(
        chase,
        clear_skill_mode="fangs_of_agnar",
        gs_override={"ws1_sword_base": "Agnar"},
        drop_travel=True,
    )
    res_foa, _, _, _, _ = opt._replay_tier("chase", p_foa)
    bar_foa = {sk for sk, _, _ in B.stage_skill_bar(10, res_foa)}
    assert "Fangs of Agnar" in bar_foa

    # 4. WS3 Dual Greentusk + Engage (strictly Set III in exported PoB2 XML!)
    p_gt = opt._make_fc_variant_payload(chase, gs_override={"use_ws3_greentusk": True}, drop_travel=True)
    res_gt, _, _, _, _ = opt._replay_tier("chase", p_gt)
    bar_gt = B.stage_skill_bar(10, res_gt)
    assert "Engage" in {sk for sk, _, _ in bar_gt}
    attrs_gt = res_gt["attributes"]
    stage_spec = B._make_pob_stage_spec(
        snum=10,
        sname="Chase",
        clv=int(res_gt["char_lv"]),
        pts=len(res_gt["alloc_nodes"]),
        alloc_nodes=list(res_gt["alloc_nodes"]),
        disc_list=list(res_gt.get("disconnected_nodes") or ()),
        ws1_nodes=list(res_gt.get("weapon_set_1_nodes") or ()),
        ws2_nodes=list(res_gt.get("weapon_set_2_nodes") or ()),
        asc_nodes=list(res_gt["asc_nodes"]),
        ws1_tmap=dict(res_gt.get("travel_allocs") or ()),
        sbar=bar_gt,
        attrs=(int(attrs_gt["str"]), int(attrs_gt["dex"]), int(attrs_gt["int"])),
        gear_list=list(res_gt.get("gear_summary") or ()),
        end_result=res_gt,
    )
    assert "Weapon 1 Set 3" in stage_spec.items_by_slot
    assert "Weapon 2 Set 3" in stage_spec.items_by_slot
    assert "Greentusk" in stage_spec.items_by_slot["Weapon 1 Set 3"]
    xml_gt = SE.build_pob2_xml_with_weapon_sets(
        [stage_spec],
        class_name="Duelist",
        ascend_class_name="Master at Arms",
        gem_meta_map=B._CORE_GEM_META,
        num_weapon_sets=3,
        validate=True,
    )
    root_gt = ET.fromstring(xml_gt)
    eng_el = next(
        sk for sk in root_gt.findall(".//Skill") if any(g.get("nameSpec") == "Engage" for g in sk.findall("Gem"))
    )
    assert eng_el.get("set1") == "false"
    assert eng_el.get("set2") == "false"
    assert eng_el.get("set3") == "true"
