"""Targeted regression tests for PR #68: deep audit & honest modeling of all remaining PoE2 1.0
Sword skills, public meta tech, bespoke Knight (`Duelist2`), and all 3 MAA Warbands (`Redblade`,
`Brinerot`, `Mutewind`).
"""

from __future__ import annotations

import json

from sebbuild_poe2.core import paths as P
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

    foa18 = v4.FANGS_OF_AGNAR_FULL[18]
    assert foa18["slam_pct"] == 528.0
    assert foa18["crystal_pct"] == 88.0
    assert foa18["swing_pct"] == 212.0

    agnar = v2_items.make_agnar("chase", 95)
    assert any("Grants Skill: Level 18 Fangs of Agnar" in ln for ln in agnar.unique_lines)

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
    """Seething Metal must grant 0 DPS and 0 flashy credit without an active Buried Blade generator."""
    d = _load_results()
    chase = d["chase"]

    # Case 1: 30 Spirit reserved for Seething Metal, NO Buried Blade generator -> strictly inactive & 0 credit!
    p_no_bb = opt._make_fc_variant_payload(
        chase,
        sp_pre="seething_hob_berserk_vit2",
        gs_override={"amulet_mode": "rare_melee_spirit_attr"},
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

    # Case 2: 30 Spirit reserved + Rain of Steel Buried Blades + Ready Stance -> active + positive DPS + flashy credit!
    p_ros = opt._make_fc_variant_payload(
        chase,
        sp_pre="seething_hob_berserk_vit2",
        gs_override={"amulet_mode": "rare_melee_spirit_attr"},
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


def test_ws3_greentusk_gladiators_prowess_and_daresso_chariot_gates() -> None:
    """Verify Manifold Master gate on WS3 Greentusk, DualWieldOnly on Gladiator's Prowess, and Daresso's Passion on Chariot."""
    d = _load_results()
    chase = d["chase"]

    # WS3 Dual Greentusk + Engage active on MAA (has Manifold Master 50042)
    res_base, _, _, _, _ = opt._replay_tier("chase", chase)
    p_gt = opt._make_fc_variant_payload(chase, gs_override={"use_ws3_greentusk": True}, drop_travel=True)
    res_gt, _, _, _, _ = opt._replay_tier("chase", p_gt)
    assert res_gt["bossing"]["std_eff_dps_32m"] > res_base["bossing"]["std_eff_dps_32m"] * 1.05
    assert res_gt["manual_actions"]["bossing"]["weapon_swaps_per_boss_fight"] >= 2
    assert any(
        isinstance(a, dict) and a.get("skill") == "Engage" for a in res_gt["manual_actions"]["bossing"]["setup_actions"]
    )

    # Gladiator's Prowess is DualWieldOnly: 0 boss/clear delta on 2H Greatsword!
    p_gp = opt._make_fc_variant_payload(chase, opt_override={"use_gladiators_prowess": True})
    res_gp, _, _, _, _ = opt._replay_tier("chase", p_gp)
    assert abs(res_gp["bossing"]["std_eff_dps_32m"] - res_base["bossing"]["std_eff_dps_32m"]) < 1.0

    # Knight Liberator's Chariot with Daresso's Passion (50 Glory) vs without (100 Glory)
    # Trim 1 leaf node from MAA's 122-pt tree (MAA node 34463 grants +2 Passive Points; Knight has 121-pt budget)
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


def test_all_three_warbands_modeled_honestly() -> None:
    """Verify Redblade, Brinerot, and Mutewind each activate their exact Priority-1 Warband skill."""
    d = _load_results()
    chase = d["chase"]
    expected = {
        "maa_redblade_warband_malice": ("redblade", "Forge of the Molten One"),
        "maa_brinerot_warband_malice": ("brinerot", "Conduit of the Stormy Seas"),
        "maa_mutewind_warband_malice": ("mutewind", "Tempest of the Snowy Peaks"),
    }
    for preset, (wb_key, sk_name) in expected.items():
        p_wb = opt._make_fc_variant_payload(chase, asc_preset_override=preset, drop_travel=True)
        res_wb, _, _, _, _ = opt._replay_tier("chase", p_wb)
        ws = res_wb["warband_summary"]
        assert ws["active"] is True
        assert ws["warband"] == wb_key
        assert ws["skill"] == sk_name
        assert res_wb["bossing"]["std_eff_dps_32m"] > 1_500_000


def test_results_deep_audit_coverage_and_head_to_head() -> None:
    """Verify persisted Late & Chase results have complete audit tables and accepted Knight + all 3 Warbands."""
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
            "infernal_step",
            "ws3_greentusk",
            "the_taming",
        ]
        if tier == "chase":
            req_ok_cats.extend(["fangs_of_agnar", "wake_of_destruction"])
        for cat in req_ok_cats:
            assert cat in h2h, f"{tier} missing deep_audit_head_to_head[{cat}]"
            assert h2h[cat]["hard_ok"] is True, f"{tier} {cat} must have a hard_ok=True comparison build"
            assert h2h[cat]["verified_div"] > 0.0, f"{tier} {cat} verified_div must be populated"
        assert "fangs_of_agnar" in h2h, f"{tier} must record fangs_of_agnar head-to-head evidence"


def test_end_to_end_export_for_newly_modeled_skills_and_ws3_greentusk() -> None:
    """Verify builder.stage_skill_bar and PoB2 item slots export Seething Metal, Rain of Steel, Blade Plunge, Fangs of Agnar, and WS3 Greentusk."""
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

    # 4. WS3 Dual Greentusk + Engage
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
        ws1_tmap=dict(res_gt.get("travel_allocs") or {}),
        sbar=bar_gt,
        attrs=(int(attrs_gt["str"]), int(attrs_gt["dex"]), int(attrs_gt["int"])),
        gear_list=list(res_gt.get("gear") or ()),
        end_result=res_gt,
    )
    assert "Weapon 1 Set 3" in stage_spec.items_by_slot
    assert "Weapon 2 Set 3" in stage_spec.items_by_slot
    assert "Greentusk" in stage_spec.items_by_slot["Weapon 1 Set 3"]
