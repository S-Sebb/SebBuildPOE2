"""Comprehensive PoE2 1.0 Invoker engine audit regression suite (PR #20).

Verifies all 7 mandatory PoE2 1.0 Invoker engine fixes, centralized ``core/`` wiring,
open Ascendancy competition, Bossing vs. Clearing split, and whole-tree zero-value audit.
"""

from __future__ import annotations

import ast
import copy
import json
import math
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from sebbuild_poe2.core import gem_meta as gm
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.core import stage_export as se
from sebbuild_poe2.core import sustain_combat as sc
from sebbuild_poe2.core import tree_audit as ta
from sebbuild_poe2.core import tree_parser as tp
from sebbuild_poe2.core import validators as val
from sebbuild_poe2.invoker import builder as inv_builder
from sebbuild_poe2.invoker import items as v7it
from sebbuild_poe2.invoker import optimizer as opt
from sebbuild_poe2.invoker import sim as v7sim
from sebbuild_poe2.invoker import sim_base as v10


def _v8_nested() -> dict:
    return json.loads(_P.INVOKER_RESULTS_JSON.read_text())["v8_2_nested"]


# ===========================================================================
# 1. Tier Levels, Zero Expedition Boons, Respec Policy & Roll Policy
# ===========================================================================


def test_tier_levels_budgets_zero_expedition_boons_and_karui_lessons():
    assert v7sim.TIER_LEVELS == {"early": 75, "mid": 85, "late": 95, "chase": 98}
    assert v7sim.STAGE_BUDGETS == {"early": 98, "mid": 108, "late": 118, "chase": 121}
    assert inv_builder.STAGE_META[7][2] == 75
    assert inv_builder.STAGE_META[8][2] == 85
    assert inv_builder.STAGE_META[9][2] == 95
    assert inv_builder.STAGE_META[10][2] == 98

    # Zero Expedition Boons via core.sustain_combat.campaign_ledger
    _, rew_rak = sc.campaign_ledger(98, choices=mech.CampaignChoices(karui_lesson="rakiata"))
    assert rew_rak.passive_points == 24
    assert rew_rak.spirit == 100
    assert rew_rak.net_res_pct == {"fire": -45, "cold": -45, "lightning": -45, "chaos": 0}
    assert rew_rak.armour_applies_to_ele_pct == 15.0
    assert rew_rak.deflection_pct_of_evasion == 12.0
    assert rew_rak.faster_es_recharge_start_pct == 12.0
    assert rew_rak.boons == mech.ExpeditionBoons(olroth=False, vorana=False, uhtred=False, medved=False)

    # Full 3-part Rakiata's Lesson vs Kaom's Lesson wired in eval_v7_build
    cn = list(_v8_nested()["chase"]["nodes"])
    r_rak = v7sim.eval_v7_build(
        cn, "v8_ele_honed", "chase", "v8_chase_eff2_cc2_vorana_ea2_rig2", detailed=True, karui_lesson="rakiata"
    )
    r_kaom = v7sim.eval_v7_build(
        cn, "v8_ele_honed", "chase", "v8_chase_eff2_cc2_vorana_ea2_rig2", detailed=True, karui_lesson="kaom"
    )
    assert r_rak is not None and r_kaom is not None
    assert r_rak["defenses"]["armour_to_ele_pct"] == pytest.approx(15.0)
    assert r_rak["defenses"]["faster_es_recharge_start_pct"] - r_kaom["defenses"][
        "faster_es_recharge_start_pct"
    ] == pytest.approx(12.0)
    assert r_rak["defenses"]["deflect_chance"] > r_kaom["defenses"]["deflect_chance"]
    assert r_kaom["defenses"]["armour_to_ele_pct"] == 0.0


def test_respec_policy_and_roll_realism_across_all_tiers():
    # Respec caps: Act 1->6 == 0, Act 6->Early <= 10, Early->Mid <= 10, Mid->Late & Late->Chase unlimited
    assert mech.STAGE_RESPEC_LIMITS["Act 1 → Act 2"] == 0
    assert mech.STAGE_RESPEC_LIMITS["Act 5 → Act 6"] == 0
    assert mech.STAGE_RESPEC_LIMITS["Act 6 → Early"] == 10
    assert mech.STAGE_RESPEC_LIMITS["Early → Mid"] == 10
    assert mech.STAGE_RESPEC_LIMITS["Mid → Late"] is None
    assert mech.STAGE_RESPEC_LIMITS["Late → Chase"] is None

    # Campaign progression built by optimizer is strictly 0-respec nested
    cn = list(_v8_nested()["chase"]["nodes"])
    camp = opt.build_nested_campaign(cn)
    for s in range(1, 6):
        rep = mech.measure_stage_respec(camp[str(s)], camp[str(s + 1)])
        assert rep.removed_count == 0
        assert rep.respec_points == 0

    # Every Invoker rare & unique item across all 4 tiers complies with core.roll_policy
    for tier in ("early", "mid", "late", "chase"):
        for body in ("rare_garb",) if tier == "early" else ("rare_garb", "sorrowshroud"):
            for helm in ("rare_tiara",) if tier == "early" else ("rare_tiara", "fidelio"):
                its = v7it.build_v7_dagger_loadout(tier, body_mode=body, helm_mode=helm, weapon_style="triple_ele")
                for it in its:
                    if it.rarity == "Rare" and it.affixes and not it.slot.startswith("Jewel"):
                        errs = rp.validate_rare_tier_density([a.affix_tier for a in it.affixes], tier)
                        assert not errs, f"{tier} {body}/{helm} {it.name} failed roll_policy: {errs}"
                    if it.name == "Hinekora's Sight":
                        assert it.req_lv == 24
                        assert it.computed_global.get("flat_acc", 0.0) <= 900.0
                        assert it.computed_global.get("global_flat_ev", 0.0) <= 900.0

    # Jewel roll realism: Prism <= +2 Early-Late / +3 Chase-only; StandardRare <= 3 ideal mods
    assert rp.validate_jewel_roll_realism(je.PrismOfBeliefJewel("Shadow Assault", 3, "31683"), "late")
    assert not rp.validate_jewel_roll_realism(je.PrismOfBeliefJewel("Shadow Assault", 2, "31683"), "late")
    assert not rp.validate_jewel_roll_realism(je.PrismOfBeliefJewel("Shadow Assault", 3, "31683"), "chase")


# ===========================================================================
# 2. Hinekora's Sight & Additive Inevitable Attack Critical Hits
# ===========================================================================


def test_hinekoras_sight_and_additive_inevitable_crit_formula():
    hs = im.make_hinekoras_sight("chase")
    assert hs.req_lv == 24
    assert hs.computed_global["inevitable_attack_crits"] == 1.0
    assert hs.computed_global["cannot_be_blinded"] == 1.0
    assert hs.computed_global["flat_acc"] <= 900.0
    assert hs.computed_global["global_flat_ev"] <= 900.0

    # Verify additive p * (1.5 - 0.5 * p) via core.mechanics, NOT old geometric 2p / (1 + p)!
    p = 0.40
    ce = mech.effective_crit_expectation(p, 1.0, 2.0, inevitable=True, accuracy_check=True)
    expected_additive = p * (1.5 - 0.5 * p)  # 0.40 * 1.30 = 0.52
    old_geometric = 2.0 * p / (1.0 + p)  # 0.80 / 1.40 = 0.5714...
    assert ce.effective_crit_chance == pytest.approx(1.0)
    assert ce.crit_bonus_multiplier == pytest.approx(expected_additive, abs=1e-4)
    assert abs(ce.crit_bonus_multiplier - old_geometric) > 0.04

    # 2nd accuracy check scales Inevitable Crit bonus multiplier when hit_chance < 1.0
    ce_miss = mech.effective_crit_expectation(p, 0.90, 2.0, inevitable=True, accuracy_check=True)
    assert ce_miss.crit_bonus_multiplier < ce.crit_bonus_multiplier
    assert ce_miss.damage_multiplier < ce.damage_multiplier

    # End-to-end eval uses Hinekora's Sight Inevitable Crits on Mid/Late/Chase
    mid_nodes = [n for n in _v8_nested()["mid"]["nodes"] if n != "34473"]
    r_mid = v7sim.eval_v7_build(mid_nodes, "v8_ele_honed", "mid", "v8_eff2_cc2_ea2_rapid2_ib2", detailed=True)
    assert r_mid is not None and r_mid["offense"]["inev_crit"] is True


# ===========================================================================
# 3. Elemental Expression 4-Bug Fix & Open Ascendancy Competition
# ===========================================================================


def test_elemental_expression_5type_damage_supports_competition_and_ailments(monkeypatch: pytest.MonkeyPatch):
    cn = [n for n in _v8_nested()["chase"]["nodes"] if n not in {"56349", "34473"}]

    # 3a. Open Ascendancy competition: all v10_* presets evaluate cleanly without hardcoded use_ee=False lock!
    for preset in ("v10_ee_unbound", "v10_ee_sunder", "v10_ee_protect", "v10_protect_unbound", "v10_thunder_ee"):
        r = v7sim.eval_v7_build(cn, preset, "chase", "v8_chase_eff2_cc2_vorana_ea2_rig2", detailed=True)
        assert r is not None, f"Open competition preset {preset} returned None"
        if v7sim.V7_VARIANTS[preset]["use_ee"]:
            assert r["offense"]["ee_enabled"] is True
            assert r["offense"]["ee_boss_dps"] > 0
            assert r["offense"]["ee_clear_dps"] > 0
            assert len(r["offense"]["ee_supports"]) == 5

    # 3b. Exact server-tick cooldown for 0.25s base CD + 0Q (Tree:52448 forced quality=0 per PoB2 CalcSetup.lua:2032-2039) + Cooldown Recovery II (+40% CDR)
    r_ee = v7sim.eval_v7_build(
        cn, "v10_ee_unbound", "chase", "v8_chase_eff2_cc2_vorana_ea2_rig2", detailed=True, ee_quality=20
    )
    assert r_ee is not None
    expected_cd = mech.server_tick_cooldown(0.25 / (1.0 + 0.0 + 0.40))
    assert r_ee["offense"]["ee_cd_s"] == pytest.approx(expected_cd, abs=1e-3)

    # 3c. Real 5-support link legality via core.gem_meta.validate_skill_bar_legality
    for prof_key, prof in v7sim.EE_SUPPORT_PROFILES.items():
        errs = gm.validate_skill_bar_legality(
            [
                gm.SkillBarEntry(
                    name="Elemental Expression",
                    supports=tuple(prof["supports"]),
                    level=20,
                    quality=0,
                    is_ascendancy_granted=True,
                )
            ],
            char_lv=98,
            attrs=(120, 200, 200),
            total_spirit=200,
        )
        assert not errs, f"EE support profile {prof_key} illegal: {errs}"

    # 3d. Full 5-type weapon + global flat damage (varying mh["fire"], mh["light"], and g["glob_cold/fire/light"])!
    r_ee_sunder = v7sim.eval_v7_build(
        cn, "v10_ee_sunder", "chase", "v8_chase_eff2_cc2_vorana_ea2_rig2", detailed=True, ee_quality=20
    )
    assert r_ee_sunder is not None
    gear_key = ("chase", "rare_garb", "rare_tiara", "triple_ele")
    base_gear = copy.deepcopy(v7sim.V7_GEAR_CACHE[gear_key])
    boosted_gear = copy.deepcopy(base_gear)
    boosted_gear["mh"]["fire"] = (base_gear["mh"]["fire"][0] + 120.0, base_gear["mh"]["fire"][1] + 200.0)
    boosted_gear["mh"]["light"] = (base_gear["mh"]["light"][0] + 50.0, base_gear["mh"]["light"][1] + 250.0)
    boosted_gear["g"]["glob_cold"] = (40.0, 80.0)
    boosted_gear["g"]["glob_fire"] = (40.0, 80.0)
    boosted_gear["g"]["glob_light"] = (20.0, 120.0)

    monkeypatch.setitem(v7sim.V7_GEAR_CACHE, gear_key, boosted_gear)
    r_ee_boost = v7sim.eval_v7_build(
        cn, "v10_ee_sunder", "chase", "v8_chase_eff2_cc2_vorana_ea2_rig2", detailed=True, ee_quality=20
    )
    assert r_ee_boost is not None
    assert r_ee_boost["offense"]["ee_boss_dps"] > r_ee_sunder["offense"]["ee_boss_dps"] * 1.25
    assert r_ee_boost["offense"]["ee_clear_dps"] > r_ee["offense"]["ee_clear_dps"] * 1.25

    # 3e. EE elemental hits feed AilmentTracker (Chill/Freeze/Shock/Ignite/Unbound Fury/Echoing*)
    tr = v7sim.AilmentTracker(boss_ail_thresh=5_000_000.0, use_unbound=True, has_harness=True)
    tr.on_elemental_expression_hit(
        1.0, cold_dmg=2_000_000.0, fire_dmg=2_000_000.0, light_dmg=2_000_000.0, unb_on=False, p_hit_crit=1.0
    )
    assert tr.chill_until_t > 1.0
    assert tr.freeze_buildup > 0.0
    p_sh, p_ig = tr.ailment_probs(1.5)
    assert p_sh > 0.0 and p_ig > 0.0
    assert tr.unb_fury > 0.0
    p_ech_c, p_ech_s, p_ech_f = tr.echoing_probs(1.5)
    assert p_ech_c == 1.0 and p_ech_s > 0.0 and p_ech_f > 0.0


# ===========================================================================
# 4. PoE2 1.0 Invoker Buffs & Lead me through Grace Jewel-Spirit Stripping
# ===========================================================================


def test_unbound_50pct_protect_25pct_and_grace_strips_jewel_spirit():
    assert sc.UNBOUND_AVATAR_MORE_ELE == pytest.approx(1.50)
    assert sc.PROTECT_ME_FROM_HARM_EV_MULT == pytest.approx(0.75)

    cn = list(_v8_nested()["chase"]["nodes"])
    r_base = v7sim.eval_v7_build(cn, "v8_ele_honed", "chase", "v8_chase_eff2_cc2_vorana_ea2_rig2", detailed=True)
    r_prot = v7sim.eval_v7_build(
        cn,
        "v8_ele_honed",
        "chase",
        "v8_chase_eff2_cc2_vorana_ea2_rig2",
        detailed=True,
        asc_overrides={"use_protect": True, "use_sunder": False},
    )
    assert r_base is not None and r_prot is not None
    assert r_base["offense"]["unb_more_ele"] == pytest.approx(1.50)
    # Protect me from Harm: 25% less Evasion (0.75x) + combined armour on phys hits -> strictly higher phys max hit!
    # (Travel node 16100 adds +15% inc EV before the 0.75x multiplier, so ratio is ~0.75..0.85, strictly > old 0.65x!)
    assert 0.74 <= (r_prot["defenses"]["ev_static"] / r_base["defenses"]["ev_static"]) <= 0.85
    assert r_prot["defenses"]["phys_mh_static"] > r_base["defenses"]["phys_mh_static"]

    # Lead me through Grace: strips flat Spirit from BOTH equipment AND jewel items, keeps passive-area Spirit!
    ledger = sc.compute_spirit_ledger(
        [sc.PersistentSpiritSkill("Grim Bargain", 60.0)],
        campaign_spirit=100,
        equipment_flat_spirit=50.0,
        jewel_item_flat_spirit=20.0,
        passive_area_spirit=16.0,
        lead_me_through_grace=True,
        body_local_evasion=1000.0,
        body_local_es=400.0,
    )
    assert ledger.stripped_item_spirit == pytest.approx(70.0)
    assert ledger.passive_area_spirit == pytest.approx(16.0)
    assert ledger.total_capacity == 100 + 50 + 50 + 16  # campaign + body EV//20 + body ES//8 + passive_area

    # End-to-end eval: Against the Darkness notable_spirit IS kept under Lead me through Grace!
    atd_sock = next(n for n in cn if n in v10.JEWEL_NODES)
    atd = je.AgainstTheDarknessJewel(
        atd_sock,
        (
            je.AgainstTheDarknessModRoll("notable_spirit", 7.0),
            je.AgainstTheDarknessModRoll("notable_extra_cold", 3.0),
        ),
    )
    r_no_atd = v7sim.eval_v7_build(
        cn, "v8_ele_honed", "chase", "v8_chase_eff2_cc2_vorana_ea2_rig2", detailed=True, jewel_loadout=[]
    )
    r_atd = v7sim.eval_v7_build(
        cn, "v8_ele_honed", "chase", "v8_chase_eff2_cc2_vorana_ea2_rig2", detailed=True, jewel_loadout=[atd]
    )
    assert r_no_atd is not None and r_atd is not None
    assert r_atd["spirit"]["passive_area_spirit"] >= 7
    assert r_atd["spirit"]["avail"] == r_no_atd["spirit"]["avail"] + r_atd["spirit"]["passive_area_spirit"]


# ===========================================================================
# 5. All 4 Ordinary 20Q Fixes (Zero Gemling Alt-Quality Leaks)
# ===========================================================================


def test_four_ordinary_20q_skills_no_gemling_alt_quality_leaks():
    # 5a. Grim Bargain ordinary 20Q: +5% counted Darkness ONLY, NO +20% crit below max Darkness
    gb_q = mech.get_skill_quality_effects("Grim Bargain", quality=20, gemling_quality=False)
    assert gb_q.get("skill_buff_grants_skills_count_as_consuming_darkness_amount_+%", 0) == 5
    assert not any("crit" in k.lower() for k in gb_q)

    # 5b. Eclipse ordinary 20Q: 25% retain 40% Glory, 3.0s grace, stepped 1000ms drain
    ecl_q = mech.get_skill_quality_effects("Eclipse", quality=20, gemling_quality=False)
    assert ecl_q.get("chance_to_retain_40%_of_glory_on_use_%", 0) == 25
    assert sc.eclipse_duration_stepped(100.0, 0.0, skill_level=20) == pytest.approx(
        sc.sim_glory_uptime(
            mode="eclipse", start_darkness=100.0, max_darkness=100.0, darkness_regen_per_s=0.0, eclipse_level=20
        ).active_duration_s,
        abs=0.05,
    )
    assert v10.eclipse_duration(100.0, 0.0, skill_level=20) >= 3.0

    # 5c. Shroud ordinary 20Q: +20% Shade Life ONLY, NO +20% CDR (base 9.0s CD!)
    sh_q = mech.get_skill_quality_effects("Shroud", quality=20, gemling_quality=False)
    assert not any("cooldown" in k.lower() for k in sh_q)
    cn = list(_v8_nested()["chase"]["nodes"])
    r_ch = v7sim.eval_v7_build(cn, "v8_ele_honed", "chase", "v8_chase_eff2_cc2_vorana_ea2_rig2", detailed=True)
    assert r_ch is not None
    assert r_ch["offense"]["shroud_cd_s"] == pytest.approx(mech.server_tick_cooldown(9.0), abs=1e-3)

    # 5d. Shade Dash ordinary 20Q: ZERO Critical Weakness stacks (cw_stacks == 0)
    assert r_ch["offense"]["cw_stacks"] == 0


# ===========================================================================
# 6. Celestial Concoction, Leech Res, Extra Chaos, Rakiata+Sunder, No Herald Chain, CI & XML
# ===========================================================================


def test_celestial_concoction_gating_rakiata_sunder_no_herald_chain_ci_and_pob_xml():
    cn = list(_v8_nested()["chase"]["nodes"])

    # 6a. Celestial Concoction (54425) strictly gates Lavianga's Spirits tot_mreg_pct scaling!
    r_with_cc = v7sim.eval_v7_build(
        cn,
        "v8_ele_honed",
        "chase",
        "v8_chase_eff2_cc2_vorana_ea2_rig2",
        detailed=True,
        amulet_anoint="Celestial Concoction",
    )
    r_no_cc = v7sim.eval_v7_build(
        cn,
        "v8_ele_honed",
        "chase",
        "v8_chase_eff2_cc2_vorana_ea2_rig2",
        detailed=True,
        amulet_anoint=None,
    )
    assert r_with_cc is not None and r_no_cc is not None
    assert r_with_cc["sustain"]["has_celestial_concoction"] is True
    assert r_no_cc["sustain"]["has_celestial_concoction"] is False
    assert r_with_cc["sustain"]["lav_norm"] > r_no_cc["sustain"]["lav_norm"] * 2.0

    # 6b. Lv82 93.16% leech resistance via LeechSustainLedger
    assert mech.monster_stats(82, "pinnacle").leech_resistance == pytest.approx(0.9316, abs=1e-4)

    # 6c. Rakiata's Flow does NOT block Sunder my Enemies or penetration!
    r_rak_sunder = v7sim.eval_v7_build(
        cn,
        "v8_ele_honed",
        "chase",
        "chase_rakiata_eff2_cc2_vorana_rigwald2",
        detailed=True,
        asc_overrides={"use_sunder": True},
    )
    assert r_rak_sunder is not None
    assert "63713" in r_rak_sunder["asc_nodes"]  # Sunder my Enemies kept!

    # 6d. ZERO Herald self-chaining!
    assert sc.HERALD_OF_ICE_FLAGS.can_freeze is False
    assert sc.HERALD_OF_THUNDER_FLAGS.can_shock is False
    assert r_with_cc["clearing"]["herald_self_chain_credited"] is False

    # 6e. Chaos Inoculation: life == 1, chaos_mh == inf, chaos res == 100
    ci_sock = next(n for n in cn if n in v10.JEWEL_NODES)
    fc_ci = je.FleshCrucibleJewel("Chaos Inoculation", "less_life", 15.0, ci_sock)
    r_ci = v7sim.eval_v7_build(
        cn, "v8_ele_honed", "chase", "v8_chase_eff2_cc2_vorana_ea2_rig2", detailed=True, jewel_loadout=[fc_ci]
    )
    assert r_ci is not None
    assert r_ci["defenses"]["life"] == 1
    assert r_ci["defenses"]["chaos_inoculation"] is True
    assert math.isinf(r_ci["defenses"]["chaos_mh"])
    assert r_ci["res"]["chaos"] == 100

    # 6f. PoB2 XML export passes core.validators.validate_pob_xml_export with strict lowercase set1/set2!
    chase_items = v7it.build_v7_dagger_loadout("chase", weapon_style="triple_ele")
    tmap = v7sim.default_travel_map(cn, r_with_cc["attrs"]["split"])
    stages_data = [
        {
            "stage": 10,
            "name": "Invoker Dagger Chase",
            "fname": "Invoker_Dagger_Chase.build",
            "char_lv": 98,
            "asc_nodes": inv_builder.ASC_STAGES[8],
            "reg_nodes": cn,
            "disconnected_nodes": [],
            "custom_jewels": [],
            "travel_map": tmap,
            "sbar": inv_builder.stage_skill_bar(10, res_stage=r_with_cc),
            "attrs": (r_with_cc["attrs"]["str"], r_with_cc["attrs"]["dex"], r_with_cc["attrs"]["int"]),
        }
    ]
    xml_text = inv_builder.generate_pob2_xml(stages_data, chase_items, chase_items, chase_items, chase_items, r_with_cc)
    errs = val.validate_pob_xml_export(xml_text, pob2_code_path_or_text=se.encode_pob_code(xml_text))
    assert not errs, f"PoB2 XML failed validate_pob_xml_export: {errs}"
    root = ET.fromstring(xml_text)
    for sk in root.findall("./Skills/SkillSet/Skill"):
        assert sk.attrib.get("set1") in ("true", "false")
        assert sk.attrib.get("set2") in ("true", "false")


# ===========================================================================
# 7. Whole-Tree Zero-Value Audit, Bossing vs. Clearing Split & Clean Imports
# ===========================================================================


def test_whole_tree_zero_value_audit_boss_clear_split_and_zero_forbidden_imports():
    # 7a. Whole-tree zero-value audit passes with 0 unexplained zeros & 0 unparsed lines!
    rep = ta.audit_tree_zero_value(tp.INVOKER_DAGGER_PROFILE)
    assert rep.passed, f"Zero-value audit failed: {rep.unexplained_zero_nodes[:10]}"
    assert len(rep.unexplained_zero_nodes) == 0
    assert len(rep.unparsed_line_nodes) == 0

    # 7b. Previously-zeroed Invoker notables now score non-zero via centralized score_node_boss_clear!
    target_names = {
        "Direct Approach",
        "Marked for Death",
        "Exploit the Elements",
        "Finality",
        "Dispatch Foes",
        "Finish the Job",
        "Glorious Anticipation",
        "High Alert",
        "Chakra of Breathing",
        "First Approach",
        "Mending Deflection",
        "Bounty Hunter",
    }
    name_to_nid = {n.get("name"): nid for nid, n in v10.EFF_NODES.items() if n.get("isNotable")}
    for nm in target_names:
        assert nm in name_to_nid, f"Expected notable {nm!r} in Monk tree"
        nid = name_to_nid[nm]
        bd = opt.score_node_breakdown(nid)
        assert bd.total_score > 0.0, f"Audited notable {nm} ({nid}) scored 0!"

    # 7c. Explicit Bossing vs Clearing metrics exposed in eval_v7_build
    cn = list(_v8_nested()["chase"]["nodes"])
    r = v7sim.eval_v7_build(cn, "v8_ele_honed", "chase", "v8_chase_eff2_cc2_vorana_ea2_rig2", detailed=True)
    assert r is not None
    assert r["bossing"]["sustained_dps"] == r["offense"]["sustained_boss_dps"]
    assert r["clearing"]["clear_dps"] == r["offense"]["clear_uncond_dps"]
    assert r["bossing"]["boss_score"] > 0.0 and r["clearing"]["clear_score"] > 0.0
    assert r["clearing"]["herald_self_chain_credited"] is False

    # 7d. Zero runtime imports from maa_sword or scratch/ anywhere in src/sebbuild_poe2/invoker/
    inv_dir = Path(_P.REPO_ROOT) / "src" / "sebbuild_poe2" / "invoker"
    for py_file in sorted(inv_dir.glob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert "maa_sword" not in alias.name, f"Forbidden maa_sword import in {py_file.name}"
                    assert "scratch" not in alias.name, f"Forbidden scratch import in {py_file.name}"
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                assert "maa_sword" not in mod, f"Forbidden maa_sword import in {py_file.name}"
                assert "scratch" not in mod, f"Forbidden scratch import in {py_file.name}"


# ===========================================================================
# 8. Dual-Review Regression Suite (All 10 PR #20 Findings)
# ===========================================================================


def test_review1_blizzard_and_thunder_single_counted_15pct(monkeypatch: pytest.MonkeyPatch):
    """Fix #1: Blizzard (+15% extra Cold) & Thunder (+15% extra Lightning) MUST be single-counted, never doubled to 30%."""
    assert v7sim._agg_asc(v7sim.ASC_NODES_V7_NONCHASE)["extra_cold"] == pytest.approx(15.0)
    assert v7sim._agg_asc(v7sim.ASC_NODES_V7_THUNDER)["extra_cold"] == pytest.approx(15.0)
    assert v7sim._agg_asc(v7sim.ASC_NODES_V7_THUNDER)["extra_light"] == pytest.approx(15.0)

    cn = list(_v8_nested()["chase"]["nodes"])
    tree_ec = sum(v7sim.get_invoker_node_stats(n).get("extra_cold", 0.0) for n in cn) / 100.0
    tree_el = sum(v7sim.get_invoker_node_stats(n).get("extra_light", 0.0) for n in cn) / 100.0
    captured: list[dict[str, float]] = []
    orig_pipe = mech.resolve_damage_pipeline

    def _spy(*args, **kwargs):
        gfa = kwargs.get("gain_from_all") or {}
        # Filter to Shadow Assault calls (skill_conv is None; Herald of Ice passes skill_conv={"physical": {"cold": 1.0}} + Cold Attunement)
        if gfa and not kwargs.get("skill_conv"):
            captured.append(dict(gfa))
        return orig_pipe(*args, **kwargs)

    monkeypatch.setattr(mech, "resolve_damage_pipeline", _spy)
    r_blizz = v7sim.eval_v7_build(
        cn, "v8_ele_honed", "chase", "v8_chase_eff2_cc2_vorana_ea2_rig2", detailed=False, jewel_loadout=[]
    )
    assert r_blizz is not None and captured
    # P1-6: Chase restores Saqawal's Rune (+5% Extra Fire/Cold/Light on gloves) alongside Blizzard/Thunder +15%!
    gear_ec = 0.05
    gear_el = 0.05
    # Exact tree_ec + gear_ec + 0.15 for Blizzard (NOT +0.30!) and exact tree_el + gear_el for no Thunder!
    assert all(pytest.approx(tree_ec + gear_ec + 0.15, abs=1e-6) == c["cold"] for c in captured)
    assert all(pytest.approx(tree_el + gear_el, abs=1e-6) == c["lightning"] for c in captured)

    captured.clear()
    r_thund = v7sim.eval_v7_build(
        cn, "v10_thunder_unbound_grace", "chase", "v8_chase_eff2_cc2_vorana_ea2_rig2", detailed=False, jewel_loadout=[]
    )
    assert r_thund is not None and captured
    # Exact tree_ec + gear_ec for no Blizzard and exact tree_el + gear_el + 0.15 for Thunder (NOT +0.30!)
    assert all(pytest.approx(tree_ec + gear_ec, abs=1e-6) == c["cold"] for c in captured)
    assert all(pytest.approx(tree_el + gear_el + 0.15, abs=1e-6) == c["lightning"] for c in captured)


def test_review2_ascendancy_connectivity_and_budget_enforced():
    """Fix #2: Every Invoker preset MUST be connected & <=8 pts; disconnected EE without Sunder MUST be rejected."""
    for vk, vc in v7sim.V7_VARIANTS.items():
        for is_chase in (False, True):
            use_med = bool(vc.get("use_meditate", False) or (vc.get("use_meditate_chase", False) and is_chase))
            use_sun = False if (vc.get("use_meditate_chase", False) and is_chase) else bool(vc.get("use_sunder", True))
            nodes = v7sim._asc_nodes_for_flags(
                use_blizzard=bool(vc.get("use_blizzard", True)),
                use_thunder=bool(vc.get("use_thunder", False)),
                use_unbound=bool(vc.get("use_unbound", False)),
                use_sunder=use_sun,
                use_ee=bool(vc.get("use_ee", False)),
                use_grace=bool(vc.get("use_grace", True)),
                use_protect=bool(vc.get("use_protect", False)),
                use_meditate=use_med,
            )
            ok, err = v7sim.validate_ascendancy_tree(nodes, max_points=8)
            assert ok, f"Preset {vk} (chase={is_chase}) has illegal ascendancy {nodes}: {err}"
            if "52448" in nodes:
                assert "63713" in nodes, f"Preset {vk} allocates EE (52448) without prerequisite Sunder (63713)!"

    # Explicit negative checks on validate_ascendancy_tree & eval_v7_build
    ok_bad_ee, _ = v7sim.validate_ascendancy_tree(["9994", "25434", "23587", "57181", "52448", "23415", "8143"])
    assert not ok_bad_ee
    ok_over_8, _ = v7sim.validate_ascendancy_tree(
        ["9994", "25434", "23587", "29133", "64031", "44357", "63713", "23415", "8143", "27686", "12876"]
    )
    assert not ok_over_8

    cn = list(_v8_nested()["chase"]["nodes"])
    # Disconnected EE without Sunder MUST return None
    assert (
        v7sim.eval_v7_build(
            cn,
            "v8_ele_honed",
            "chase",
            "v8_chase_eff2_cc2_vorana_ea2_rig2",
            asc_overrides={"use_ee": True, "use_sunder": False},
        )
        is None
    )
    # Over-budget 10-pt ascendancy MUST return None
    assert (
        v7sim.eval_v7_build(
            cn,
            "v8_ele_honed",
            "chase",
            "v8_chase_eff2_cc2_vorana_ea2_rig2",
            asc_overrides={
                "use_ee": True,
                "use_sunder": True,
                "use_unbound": True,
                "use_blizzard": True,
                "use_grace": True,
            },
        )
        is None
    )


def test_review3_builder_propagates_ee_variant_supports_20q_and_asc_nodes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Fix #3: builder.py propagates winning EE variant, supports, forced 0Q, matching asc_nodes, and Hinekora req_lv."""
    cn = list(_v8_nested()["chase"]["nodes"])
    r_ee = v7sim.eval_v7_build(
        cn,
        "v10_ee_sunder",
        "chase",
        "v8_chase_eff2_cc2_vorana_ea2_rig2",
        detailed=True,
        ee_support_profile="ee_execute_5link",
        ee_quality=20,
    )
    assert r_ee is not None
    assert r_ee["offense"]["ee_enabled"] is True
    assert r_ee["offense"]["ee_quality"] == 0
    assert "Execute II" in r_ee["offense"]["ee_supports"]
    assert "52448" in r_ee["asc_nodes"] and "63713" in r_ee["asc_nodes"] and "64031" not in r_ee["asc_nodes"]

    # 3a. stage_skill_bar reads res["offense"], includes EE + Execute II, omits Unbound Avatar
    sbar = inv_builder.stage_skill_bar(10, res_stage=r_ee)
    bar_map = {sk: sups for sk, sups, _ in sbar}
    assert "Elemental Expression" in bar_map
    assert bar_map["Elemental Expression"] == list(r_ee["offense"]["ee_supports"])
    assert "Unbound Avatar" not in bar_map

    # 3b. assert_stage_legal & generate_pob2_xml export EE at 0Q even for stale 20Q inputs.
    chase_items = v7it.build_v7_dagger_loadout("chase", weapon_style="triple_ele")
    tmap = v7sim.default_travel_map(cn, r_ee["attrs"]["split"])
    stage_meta = dict(inv_builder.STAGE_META)
    t_sp = list(stage_meta[10])
    t_sp[5] = r_ee["spirit"]["avail"]
    stage_meta[10] = tuple(t_sp)
    inv_builder.assert_stage_legal(
        10, sbar, r_ee["attrs"]["str"], r_ee["attrs"]["dex"], r_ee["attrs"]["int"], stage_meta=stage_meta, ee_quality=0
    )
    stages_data = [
        {
            "stage": 10,
            "name": "Invoker Dagger Chase",
            "fname": "Invoker_Dagger_Chase.build",
            "char_lv": 98,
            "asc_nodes": r_ee["asc_nodes"],
            "reg_nodes": cn,
            "disconnected_nodes": [],
            "custom_jewels": [],
            "travel_map": tmap,
            "sbar": sbar,
            "ee_quality": 20,
            "attrs": (r_ee["attrs"]["str"], r_ee["attrs"]["dex"], r_ee["attrs"]["int"]),
        }
    ]
    xml_text = inv_builder.generate_pob2_xml(stages_data, chase_items, chase_items, chase_items, chase_items, r_ee)
    assert not val.validate_pob_xml_export(xml_text)
    root = ET.fromstring(xml_text)
    ee_gems = [
        gem
        for gem in root.findall("./Skills/SkillSet/Skill/Gem")
        if gem.attrib.get("nameSpec") == "Elemental Expression"
    ]
    assert len(ee_gems) == 1
    assert ee_gems[0].attrib.get("quality") == "0"
    assert ee_gems[0].attrib.get("level") == "20"

    # 3c. End-to-end builder.main() honors v10_ee_sunder from invoker_results.json (variant, asc_nodes, EE at 0Q)
    hin = next(it for it in chase_items if it.name == "Hinekora's Sight")
    assert hin.req_lv == 24
    gslots = inv_builder.stage_gear_slots(10, chase_items, chase_items, chase_items, chase_items)
    am_slot = next(s["additional_text"] for s in gslots if s["inventory_id"] == "Amulet1")
    assert f"Req Lv{hin.req_lv}" in am_slot

    raw_res = json.loads(_P.INVOKER_RESULTS_JSON.read_text())
    patched = json.loads(json.dumps(raw_res))
    ch_opt = patched["v8_2_nested"]["chase"]
    ch_opt["variant"] = "v10_ee_sunder"
    ch_opt["ee_quality"] = 20
    ch_opt.pop("asc_overrides", None)
    ch_opt.pop("ascendancy_key", None)
    ch_opt.pop("asc_nodes", None)
    # Keep the validated clear gear and change the EE profile independently.
    # The old synthetic Ash loadout no longer damages all eight mixed packs.
    ch_opt["ee_support_profile"] = "ee_ultra_lowcost_5link"
    ch_opt["use_blink"] = False
    ch_opt["use_blasphemy_curse"] = False
    ch_opt["blasphemy_curse"] = None
    ch_opt["ascendancy"] = "invoker"
    ch_opt["herald_mode"] = "none"
    ch_opt["use_whirling_blades"] = False
    ch_opt["use_wb_glory_battery"] = False
    ch_opt["clear_skill_mode"] = "blade_of_night"
    ch_opt["use_blade_vortex"] = False
    ch_opt["use_withering_presence"] = False
    ch_opt["ring_original_sin"] = False
    ch_opt["belt_cowards_legacy"] = False
    ch_opt["weapon_style"] = "triple_ele"
    ch_opt["itb_supports"] = []
    ch_opt["archon_supports"] = []
    ch_opt["use_despair"] = False
    ch_opt["use_belmunds_bane"] = False  # Belmund's Bane locks Weapon Set II, which the Rigwald links below need
    ch_opt["use_shadow_extraction"] = False
    ch_opt["gear_suffix_profile"] = "dual_leech_regen+int_amulet"
    ch_opt["amulet_anoint"] = "Celestial Concoction"
    ch_opt["clarity_tier"] = 2
    ch_opt["use_lavianga"] = True
    ch_opt["sa_supports_override"] = [
        "Efficiency II",
        "Close Combat II",
        "Elemental Armament II",
        "Vorana's Siege",
        "Rigwald's Ferocity",
    ]
    ch_opt["supports_list"] = list(ch_opt["sa_supports_override"])
    ch_opt["supports"] = "v8_chase_eff2_cc2_vorana_ea2_rig2"

    res_json_tmp = tmp_path / "invoker_results.json"
    res_json_tmp.write_text(json.dumps(patched))
    tmp_root = tmp_path / "invoker_ee_out"
    tmp_stages = tmp_root / "stages"
    tmp_pob = tmp_root / "pob2"
    tmp_pob.mkdir(parents=True, exist_ok=True)
    (tmp_pob / "pob_links.json").write_text((_P.INVOKER_POB_DIR / "pob_links.json").read_text())

    from sebbuild_poe2.cli import main as cli_main

    monkeypatch.setattr(inv_builder, "RES_JSON", res_json_tmp)
    monkeypatch.setattr(inv_builder, "OUT_ROOT", tmp_root)
    monkeypatch.setattr(inv_builder, "STAGES_DIR", tmp_stages)
    monkeypatch.setattr(inv_builder, "POB_DIR", tmp_pob)
    monkeypatch.setattr(_P, "INVOKER_POB_DIR", tmp_pob)
    monkeypatch.setattr(
        inv_builder.ehp_gate,
        "verify_export_pob_ehp_gate",
        lambda *_a, **_kw: {"late": 20000.0, "chase": 22000.0},
    )
    assert cli_main(["build", "invoker", "--no-upload"]) == 0

    chase_doc = json.loads((tmp_stages / "Invoker_Dagger_Chase.build").read_text())
    skill_ids = [s["id"] for s in chase_doc["skills"]]
    assert any("ElementalExpression" in sid for sid in skill_ids)
    assert not any("UnboundAvatar" in sid for sid in skill_ids)
    ee_entry = next(s for s in chase_doc["skills"] if "ElementalExpression" in s["id"])
    assert len(ee_entry["support_skills"]) == 5
    assert any("Execute" in support["id"] for support in ee_entry["support_skills"])
    # Verify Chase passives include EE (52448) & Sunder (63713) and NOT Unbound (64031)
    passive_id_set = {p["id"] for p in chase_doc["passives"]}
    assert v10.RAW_NODES["52448"]["id"] in passive_id_set
    assert v10.RAW_NODES["63713"]["id"] in passive_id_set
    assert v10.RAW_NODES["64031"]["id"] not in passive_id_set

    out_xml = (tmp_pob / "invoker.xml").read_text()
    assert not val.validate_pob_xml_export(out_xml)
    out_root = ET.fromstring(out_xml)
    chase_skillset = out_root.findall("./Skills/SkillSet")[-1]
    ee_xml = [g for g in chase_skillset.findall("./Skill/Gem") if g.attrib.get("nameSpec") == "Elemental Expression"]
    assert len(ee_xml) == 1
    assert ee_xml[0].attrib.get("quality") == "0"
    assert ee_xml[0].attrib.get("level") == "20"


def test_review4_whispers_all_damage_power_cap_and_mana_cost(monkeypatch: pytest.MonkeyPatch):
    """Fix #4: Whispers grants extra Chaos from ALL damage (not phys-only), caps at min(5, power//10), & spends Mana."""
    cn = [n for n in _v8_nested()["chase"]["nodes"] if n not in {"55149", "34473"}]

    # 4a. Power scaling & cap at 5 (`Whispers_of_the_Damned.txt:22`, `Keywords.txt:952`)
    r_p0 = v7sim.eval_v7_build(
        cn, "v8_ele_honed", "chase", "v8_chase_eff2_cc2_vorana_ea2_rig2", detailed=True, boss_enemy_power=0
    )
    r_p20 = v7sim.eval_v7_build(
        cn, "v8_ele_honed", "chase", "v8_chase_eff2_cc2_vorana_ea2_rig2", detailed=True, boss_enemy_power=20
    )
    r_p50 = v7sim.eval_v7_build(
        cn, "v8_ele_honed", "chase", "v8_chase_eff2_cc2_vorana_ea2_rig2", detailed=True, boss_enemy_power=50
    )
    r_p100 = v7sim.eval_v7_build(
        cn, "v8_ele_honed", "chase", "v8_chase_eff2_cc2_vorana_ea2_rig2", detailed=True, boss_enemy_power=100
    )
    assert r_p0 and r_p20 and r_p50 and r_p100
    assert r_p0["offense"]["whisp_emp_per_cast"] == 0
    assert r_p20["offense"]["whisp_emp_per_cast"] == 2
    assert r_p50["offense"]["whisp_emp_per_cast"] == 5
    assert r_p100["offense"]["whisp_emp_per_cast"] == 5  # Hard-capped at 50 Power (5 attacks)!
    assert r_p50["offense"]["sustained_boss_dps"] == r_p100["offense"]["sustained_boss_dps"]
    assert r_p50["offense"]["sustained_boss_dps"] > r_p20["offense"]["sustained_boss_dps"]
    assert r_p20["offense"]["whisp_ss_casts"] > 0
    assert abs(r_p20["offense"]["whisp_ss_emp_attacks"] - 2 * r_p20["offense"]["whisp_ss_casts"]) <= 2
    assert abs(r_p50["offense"]["whisp_ss_emp_attacks"] - 5 * r_p50["offense"]["whisp_ss_casts"]) <= 5
    assert r_p20["sustain"]["whisp_cost"] > 0.0
    assert r_p20["offense"]["whisp_extra_chaos_pct"] == pytest.approx(
        61.0
    )  # Chase Lv21 + Chaos Mastery (+1 Lv -> Lv22 = 51%) + 20Q (+10%)

    # 4b. Applies to ALL damage (NOT phys-only!): zero-physical pure-elemental weapon MUST still gain Chaos on empowered hits!
    seen_emp_chaos: list[float] = []
    seen_unemp_chaos: list[float] = []
    seen_phys_chaos: list[float] = []
    orig_pipe = mech.resolve_damage_pipeline

    def _spy(base_min, base_max, *args, **kwargs):
        gft = kwargs.get("gain_from_type") or {}
        if "physical" in gft and "chaos" in gft["physical"]:
            seen_phys_chaos.append(gft["physical"]["chaos"])
        gfa = kwargs.get("gain_from_all") or {}
        ch = gfa.get("chaos", 0.0)
        if ch > 0.1:
            seen_emp_chaos.append(ch)
        else:
            seen_unemp_chaos.append(ch)
        return orig_pipe(base_min, base_max, *args, **kwargs)

    monkeypatch.setattr(mech, "resolve_damage_pipeline", _spy)
    r_spy = v7sim.eval_v7_build(
        cn, "v8_ele_honed", "chase", "v8_chase_eff2_cc2_vorana_ea2_rig2", detailed=False, boss_enemy_power=20
    )
    assert r_spy is not None
    assert not seen_phys_chaos or all(v < 0.30 for v in seen_phys_chaos)  # Whispers is NOT in phys-only extra chaos!
    assert seen_emp_chaos and any(pytest.approx(0.61, abs=1e-6) == v for v in seen_emp_chaos)
    assert seen_unemp_chaos and all(pytest.approx(0.0, abs=1e-6) == v for v in seen_unemp_chaos)


def test_review5_ee_gem_level_matches_poe2db_per_tier():
    """Fix #5: Elemental Expression gem level respects PoE2DB req_lv (Early Lv75->17, Mid Lv85->19, Late/Chase->20)."""
    v8 = _v8_nested()
    expected = [
        ("early", [n for n in v8["early"]["nodes"] if n != "34473"], "v8_eff2_cc2_ea2_rapid2_ib2", 17),
        ("mid", [n for n in v8["mid"]["nodes"] if n != "34473"], "v8_eff2_cc2_ea2_rapid2_ib2", 19),
        ("late", v8["late"]["nodes"], "v8_late_eff2_cc2_vorana_ea2_rapid2", 20),
        ("chase", [n for n in v8["chase"]["nodes"] if n != "34473"], "v8_chase_eff2_cc2_vorana_ea2_rig2", 20),
    ]
    for tier, nodes, spk, exp_lv in expected:
        r = v7sim.eval_v7_build(list(nodes), "v10_ee_sunder", tier, spk, detailed=True)
        assert r is not None, f"v10_ee_sunder failed on {tier}"
        assert r["offense"]["ee_lv"] == exp_lv, f"{tier}: expected EE Lv{exp_lv}, got {r['offense']['ee_lv']}"


def test_review6_cold_attunement_does_not_leak_from_sa_to_ee(monkeypatch: pytest.MonkeyPatch):
    """Fix #6: Shadow Assault's Cold Attunement (+25% Extra Cold) MUST NOT leak into Elemental Expression."""
    en = [n for n in _v8_nested()["early"]["nodes"] if n != "34473"]
    tree_ec = sum(v7sim.get_invoker_node_stats(n).get("extra_cold", 0.0) for n in en) / 100.0
    ee_cold_gains: list[float] = []
    sa_cold_gains: list[float] = []
    orig_pipe = mech.resolve_damage_pipeline

    def _spy(base_min, base_max, *args, **kwargs):
        sconv = kwargs.get("skill_conv") or {}
        gfa = kwargs.get("gain_from_all") or {}
        # EE passes skill_conv={"physical": {target_el: 1.0}} for Fire/Light/Cold (first 3 calls);
        # Herald of Ice also passes skill_conv={"physical": {"cold": 1.0}} with its own Cold Attunement (+0.25) in Clear.
        if sconv:
            ee_cold_gains.append(float(gfa.get("cold", 0.0)))
        else:
            sa_cold_gains.append(float(gfa.get("cold", 0.0)))
        return orig_pipe(base_min, base_max, *args, **kwargs)

    monkeypatch.setattr(mech, "resolve_damage_pipeline", _spy)
    r = v7sim.eval_v7_build(
        en, "v10_ee_sunder", "early", "early_eff2_cc2_coldatt_rapid2", detailed=False, jewel_loadout=[]
    )
    assert r is not None
    # First 3 skill_conv calls are EE's 3 elements (tree_ec + 0.15 Blizzard, NO Cold Attunement leak from SA!)
    assert len(ee_cold_gains) >= 3 and all(pytest.approx(tree_ec + 0.15, abs=1e-6) == v for v in ee_cold_gains[:3])
    assert sa_cold_gains and all(pytest.approx(tree_ec + 0.40, abs=1e-6) == v for v in sa_cold_gains)


def test_review7_ee_probabilistic_cooldown_tracking():
    """Fix #7: Probabilistic EE cooldown tracking consumes cooldown proportional to trigger probability."""
    # Exact 2-swing example inside one 0.25s cooldown: 0.20 + 0.80 * 0.20 = 0.36 (NOT 0.20!)
    cd_events: list[tuple[float, float]] = []
    p1 = v7sim.step_ee_cooldown_prob(cd_events, now_t=0.00, cd_s=0.25, p_swing_crit=0.20)
    p2 = v7sim.step_ee_cooldown_prob(cd_events, now_t=0.10, cd_s=0.25, p_swing_crit=0.20)
    assert p1 == pytest.approx(0.20, abs=1e-9)
    assert p2 == pytest.approx(0.16, abs=1e-9)
    assert p1 + p2 == pytest.approx(0.36, abs=1e-9)
    # At t=0.25, first event expires -> p_ready = 1.0 - 0.16 = 0.84 -> p3 = 0.84 * 0.20 = 0.168
    p3 = v7sim.step_ee_cooldown_prob(cd_events, now_t=0.25, cd_s=0.25, p_swing_crit=0.20)
    assert p3 == pytest.approx(0.168, abs=1e-9)

    # Deterministic p=1.0 locks out completely during cooldown and triggers again on expiry
    det_events: list[tuple[float, float]] = []
    assert v7sim.step_ee_cooldown_prob(det_events, 0.00, 0.25, 1.0) == pytest.approx(1.0)
    assert v7sim.step_ee_cooldown_prob(det_events, 0.10, 0.25, 1.0) == pytest.approx(0.0)
    assert v7sim.step_ee_cooldown_prob(det_events, 0.25, 0.25, 1.0) == pytest.approx(1.0)

    # Non-Hinekora Early build (<100% hit/crit) produces non-zero EE Boss DPS cleanly
    en = [n for n in _v8_nested()["early"]["nodes"] if n != "34473"]
    r_e = v7sim.eval_v7_build(en, "v10_ee_sunder", "early", "v8_eff2_cc2_ea2_rapid2_ib2", detailed=True)
    assert r_e is not None and r_e["offense"]["ee_boss_dps"] > 0


def test_review8_cm_boss_never_leaks_into_clear_dps():
    """Fix #8: Adding Unique-boss-only cm_boss increases Bossing DPS while leaving Clearing DPS strictly unchanged."""
    cn = list(_v8_nested()["chase"]["nodes"])
    da_nid = next(nid for nid, n in v10.EFF_NODES.items() if n.get("name") == "Direct Approach")
    assert v7sim.get_invoker_node_stats(da_nid).get("cm_boss", 0.0) > 0.0

    nodes_no_da = [n for n in cn if n != da_nid]
    nodes_with_da = nodes_no_da + [da_nid]
    for vk in ("v8_ele_honed", "v10_ee_sunder"):
        r0 = v7sim.eval_v7_build(nodes_no_da, vk, "chase", "v8_chase_eff2_cc2_vorana_ea2_rig2", detailed=True)
        r1 = v7sim.eval_v7_build(nodes_with_da, vk, "chase", "v8_chase_eff2_cc2_vorana_ea2_rig2", detailed=True)
        assert r0 is not None and r1 is not None
        assert r1["bossing"]["sustained_dps"] > r0["bossing"]["sustained_dps"]
        assert r1["clearing"]["clear_dps"] == r0["clearing"]["clear_dps"]
        assert r1["clearing"]["ee_clear_dps"] == r0["clearing"]["ee_clear_dps"]


def test_review9_optimizer_competes_all_ascendancies_tiers_and_ee_profiles():
    """Fix #9: Optimizer open competition covers ALL legal connected 8-pt Invoker combos, tiers, & EE support profiles."""
    for req_vk in (
        "v8_ele_honed",
        "v10_ee_sunder",
        "v10_ee_protect",
        "v10_thunder_ee",
        "v10_ee_unbound",
        "v10_ee_meditate",
        "v10_protect_unbound",
        "v10_blizz_protect_sunder",
        "v10_thunder_unbound_grace",
    ):
        assert req_vk in opt.OPEN_COMPETITION_VARIANTS

    v8 = _v8_nested()
    # Compete across Mid & Chase with multiple variants and all 3 EE support profiles
    mid_ranked = opt.compete_ascendancy_and_ee_profiles(
        [n for n in v8["mid"]["nodes"] if n != "34473"],
        "mid",
        variants=("v8_ele_honed", "v10_ee_sunder", "v10_thunder_ee"),
        sup_keys=("v8_eff2_cc2_ea2_rapid2_ib2",),
        detailed=False,
    )
    assert len(mid_ranked) >= 7  # 1 non-EE + 2 EE * 3 EE profiles
    ee_profs_seen = {r["ee_support_profile"] for r in mid_ranked if r["variant"] == "v10_ee_sunder"}
    assert ee_profs_seen == set(v7sim.EE_SUPPORT_PROFILES.keys())


def test_review10_shroud_20q_shade_life_mult_wired():
    """Fix #10: Shroud ordinary 20Q (+20% Shade Life) is wired into offense['shroud_shade_life_mult'] == 1.20."""
    cn = list(_v8_nested()["chase"]["nodes"])
    r = v7sim.eval_v7_build(cn, "v8_ele_honed", "chase", "v8_chase_eff2_cc2_vorana_ea2_rig2", detailed=True)
    assert r is not None
    assert r["offense"]["shroud_shade_life_mult"] == pytest.approx(1.20)


# ===========================================================================
# 9. Round 2 Dual-Review Regression Suite (Claude R2 + Codex R2)
# ===========================================================================


def test_r2_ee_hit_chance_not_double_counted_for_non_inevitable(monkeypatch: pytest.MonkeyPatch):
    """Priority 2 CalcOffence.lua:4059-4061: P(hit AND crit) = hit_chance * effective_crit_chance on BOTH paths!

    In PoE2, non-Inevitable attacks roll accuracy to hit (`hit_chance`), roll crit (`crit`), and roll a second
    accuracy confirmation (`hit_chance`), so `effective_crit_expectation(..., accuracy_check=True)` returns
    `effective_crit_chance = crit * hit_chance`, and the probability a single swing both hits AND critically strikes
    to trigger Elemental Expression is `P(hit AND crit) = hit_chance * effective_crit_chance = raw_crit * hit^2`.
    Inevitable crits skip the crit/confirmation roll (`effective_crit_chance = 1.0`), giving `P(hit AND crit) = hit`.
    """
    en = [n for n in _v8_nested()["early"]["nodes"] if n != "34473"]
    cn = [n for n in _v8_nested()["chase"]["nodes"] if n != "34473"]
    forced_hit = 0.80
    monkeypatch.setattr(mech, "player_hit_chance", lambda *a, **k: forced_hit)

    seen_p_swings: list[float] = []
    orig_step = v7sim.step_ee_cooldown_prob

    def _spy_step(cd_events, now_t, cd_s, p_swing_crit):
        seen_p_swings.append(float(p_swing_crit))
        return orig_step(cd_events, now_t, cd_s, p_swing_crit)

    monkeypatch.setattr(v7sim, "step_ee_cooldown_prob", _spy_step)

    # 1a. Non-Inevitable Early (inev=False, hit_chance=0.80):
    # CalcOffence.lua:4059-4061: P(hit AND crit) = hit_chance * (raw_crit * hit_chance) = raw_crit * 0.80^2.
    # On 2-hit Ambush swings, p_swing_crit MUST equal 1 - (1 - raw_amb * 0.80^2)^2!
    r_early = v7sim.eval_v7_build(en, "v10_ee_sunder", "early", "v8_eff2_cc2_ea2_rapid2_ib2", detailed=True)
    assert r_early is not None
    assert r_early["offense"]["inev_crit"] is False
    assert r_early["offense"]["hit_pct"] == pytest.approx(80.0, abs=0.1)
    raw_amb = r_early["offense"]["crit_10cw_amb_pct"] / 100.0
    p_single_hit_and_crit = raw_amb * forced_hit * forced_hit
    exp_2hit_hit_and_crit = 1.0 - (1.0 - p_single_hit_and_crit) ** 2
    assert seen_p_swings
    # First swing in Eclipse is a 2-hit Ambush strike
    assert seen_p_swings[0] == pytest.approx(exp_2hit_hit_and_crit, rel=0.02)

    # 1b. Inevitable Chase (Hinekora's Sight, inev=True, hit_chance=0.80):
    # effective_crit_expectation returns effective_crit_chance=1.0, so P(hit AND crit) = hit_chance (0.80)!
    seen_p_swings.clear()
    r_chase = v7sim.eval_v7_build(cn, "v10_ee_sunder", "chase", "v8_chase_eff2_cc2_vorana_ea2_rig2", detailed=True)
    assert r_chase is not None
    assert r_chase["offense"]["inev_crit"] is True
    assert seen_p_swings
    # First Eclipse swing is 2 hits -> 1 - (1 - 0.80)^2 = 0.96 (strictly < 1.0!)
    assert seen_p_swings[0] == pytest.approx(1.0 - (1.0 - forced_hit) ** 2, abs=1e-6)
    # 1-hit non-final strike during Recharge -> 0.80
    assert any(abs(p - forced_hit) < 1e-6 for p in seen_p_swings)


def test_r2_dynamic_enumeration_of_all_31_invoker_ascendancies():
    """R2 Fix #2: Exhaustive graph enumeration finds ALL 31 connected 4-notable Invoker Ascendancies & competes them."""
    ascs = opt.enumerate_invoker_ascendancies()
    assert len(ascs) == 31
    assert len(opt.ENUMERATED_ASCENDANCIES) == 31
    assert len(opt.enumerate_invoker_ascendancies(include_meta_spell_branch=True)) == 56

    seen_notable_sets: set[frozenset[str]] = set()
    for spec in ascs:
        ok, err = v7sim.validate_ascendancy_tree(spec["asc_nodes"], max_points=8)
        assert ok, f"Enumerated allocation {spec['key']} failed validation: {err}"
        assert len(spec["asc_nodes"]) == 9  # root 9994 + 8 spent points
        assert len(spec["notable_ids"]) == 4
        seen_notable_sets.add(frozenset(spec["notable_ids"]))
    assert len(seen_notable_sets) == 31

    # Thunder (7621) + Sunder (63713) + Grace (8143) + Protect (65173) MUST be included and evaluate cleanly across ALL 4 tiers!
    tsgp = next(spec for spec in ascs if set(spec["notable_ids"]) == {"7621", "63713", "8143", "65173"})
    v8 = _v8_nested()
    for tier, spk in (
        ("early", "v8_eff2_cc2_ea2_rapid2_ib2"),
        ("mid", "v8_eff2_cc2_ea2_rapid2_ib2"),
        ("late", "v8_late_eff2_cc2_vorana_ea2_rapid2"),
        ("chase", "v8_chase_eff2_cc2_vorana_ea2_rig2"),
    ):
        r = v7sim.eval_v7_build(
            [n for n in v8[tier]["nodes"] if n != "34473"],
            "v8_ele_early" if tier == "early" else "v8_ele_honed",
            tier,
            spk,
            detailed=False,
            asc_overrides=tsgp["asc_overrides"],
        )
        assert r is not None, f"Thunder+Sunder+Grace+Protect returned None on {tier}"

    # Default compete_ascendancy_and_ee_profiles (variants=None) now competes ALL connected Monk allocations (83 total, incl. 31 Invoker)!
    ranked = opt.compete_ascendancy_and_ee_profiles(
        list(v8["chase"]["nodes"]),
        "chase",
        sup_keys=("v8_chase_eff2_cc2_vorana_ea2_rig2",),
        detailed=False,
    )
    ranked_keys = {row["ascendancy_key"] for row in ranked}
    assert len(ranked_keys) == len(opt.get_monk_ascendancies(include_all_monk=True))
    assert len({k for k in ranked_keys if k.startswith("asc_")}) == 31
    assert tsgp["key"] in ranked_keys
    # EE allocations compete across all 3 EE_SUPPORT_PROFILES
    ee_profs = {row["ee_support_profile"] for row in ranked if row["ascendancy_key"] == "asc_blizzard_ee_grace_sunder"}
    assert ee_profs == set(v7sim.EE_SUPPORT_PROFILES.keys())


def test_r2_builder_descriptions_and_pob_notes_match_selected_ascendancy():
    """R2 Fix #3: Stage descriptions, skill notes & PoB2 XML <Notes> MUST derive dynamically from selected asc_nodes."""
    v8 = _v8_nested()
    stage_tiers = [
        (8, "mid", [n for n in v8["mid"]["nodes"] if n != "34473"], "v8_eff2_cc2_ea2_rapid2_ib2"),
        (9, "late", list(v8["late"]["nodes"]), "v8_late_eff2_cc2_vorana_ea2_rapid2"),
        (10, "chase", [n for n in v8["chase"]["nodes"] if n != "34473"], "v8_chase_eff2_cc2_vorana_ea2_rig2"),
    ]
    respec_dummy = {7: 0, 8: 0, 9: 0, 10: 0}

    r_ee_chase = None
    r_unb_chase = None
    for st, tier, nodes, spk in stage_tiers:
        r_ee = v7sim.eval_v7_build(nodes, "v10_ee_sunder", tier, spk, detailed=True)
        r_unb = v7sim.eval_v7_build(nodes, "v8_ele_honed", tier, spk, detailed=True)
        assert r_ee is not None and r_unb is not None
        assert "64031" not in r_ee["asc_nodes"]
        assert "64031" in r_unb["asc_nodes"]

        desc_ee = inv_builder.stage_description(st, respec_dummy, res_stage=r_ee)
        desc_unb = inv_builder.stage_description(st, respec_dummy, res_stage=r_unb)
        assert desc_ee.count("{") == desc_ee.count("}")
        assert desc_unb.count("{") == desc_unb.count("}")

        # v10_ee_sunder (no 64031): MUST NOT prescribe Unbound Avatar anywhere in description or skill bar!
        assert "Unbound" not in desc_ee and "+Unb" not in desc_ee, (
            f"Stage {st} EE description leaked Unbound Avatar: {desc_ee}"
        )
        assert "63713" in r_ee["asc_nodes"]
        sbar_ee = inv_builder.stage_skill_bar(st, res_stage=r_ee)
        assert any(sk_name == "Elemental Expression" for sk_name, _, _ in sbar_ee)
        for sk_name, _sups, note in sbar_ee:
            assert sk_name != "Unbound Avatar"
            assert "Unbound Avatar" not in note, f"Stage {st} skill note for {sk_name} leaked 'Unbound Avatar'"

        # v8_ele_honed (with 64031): MUST include Unbound Avatar in description & skill bar!
        assert "Unb" in desc_unb
        sbar_unb = inv_builder.stage_skill_bar(st, res_stage=r_unb)
        assert any(sk_name == "Unbound Avatar" for sk_name, _, _ in sbar_unb)

        if st == 10:
            r_ee_chase = r_ee
            r_unb_chase = r_unb

    assert r_ee_chase is not None and r_unb_chase is not None
    cn = list(v8["chase"]["nodes"])
    chase_items = v7it.build_v7_dagger_loadout("chase", weapon_style="triple_ele")

    for res_c, expect_unbound in ((r_ee_chase, False), (r_unb_chase, True)):
        tmap = v7sim.default_travel_map(cn, res_c["attrs"]["split"])
        stages_data = [
            {
                "stage": 10,
                "name": "Invoker Dagger Chase",
                "fname": "Invoker_Dagger_Chase.build",
                "char_lv": 98,
                "asc_nodes": res_c["asc_nodes"],
                "reg_nodes": cn,
                "disconnected_nodes": [],
                "custom_jewels": [],
                "travel_map": tmap,
                "sbar": inv_builder.stage_skill_bar(10, res_stage=res_c),
                "ee_quality": int(res_c["offense"].get("ee_quality", 20)),
                "attrs": (res_c["attrs"]["str"], res_c["attrs"]["dex"], res_c["attrs"]["int"]),
            }
        ]
        xml_txt = inv_builder.generate_pob2_xml(stages_data, chase_items, chase_items, chase_items, chase_items, res_c)
        assert not val.validate_pob_xml_export(xml_txt)
        root = ET.fromstring(xml_txt)
        notes_el = root.find("./Notes")
        assert notes_el is not None and notes_el.text
        if expect_unbound:
            assert "Unbound Avatar" in notes_el.text
        else:
            assert "Unbound Avatar" not in notes_el.text
            assert "Elemental Expression" in notes_el.text
            assert "Sunder my Enemies" in notes_el.text


def test_r3_all_31_ascendancies_compete_across_all_four_tiers():
    """R3 Fix (Codex #1 & Claude nit): All 31 connected allocations compete cleanly across Early/Mid/Late/Chase,
    and Mid/Late/Chase non-Grace Solar Amulet builds preserve Clarity II when Spirit allows (162 <= 163)."""
    v8 = _v8_nested()
    tier_specs = [
        ("early", [n for n in v8["early"]["nodes"] if n != "34473"], "v8_eff2_cc2_ea2_rapid2_ib2"),
        ("mid", [n for n in v8["mid"]["nodes"] if n != "34473"], "v8_eff2_cc2_ea2_rapid2_ib2"),
        ("late", list(v8["late"]["nodes"]), "v8_late_eff2_cc2_vorana_ea2_rapid2"),
        ("chase", [n for n in v8["chase"]["nodes"] if n != "34473"], "v8_chase_eff2_cc2_vorana_ea2_rig2"),
    ]
    for tier, nodes, spk in tier_specs:
        ranked = opt.compete_ascendancy_and_ee_profiles(
            nodes,
            tier,
            sup_keys=(spk,),
            ee_profiles=("ee_default_5link",),
            compete_amulet=False,
            detailed=False,
            weapon_base=v8[tier].get("weapon_base"),
        )
        ranked_keys = {row["ascendancy_key"] for row in ranked}
        # Mid's tight 29-travel-node non-EE tree cannot satisfy simultaneous EE+Unbound+Daggerfoot Shoes (30 travel pts)
        # without adding 1 travel node; Early/Late/Chase (33-34 travel nodes) evaluate all 31/31 directly.
        min_expected = 29 if tier == "mid" else 31
        assert len(ranked_keys) >= min_expected, (
            f"{tier}: expected >= {min_expected} ascendancies to compete, got {len(ranked_keys)}"
        )
        assert "asc_grace_protect_sunder_thunder" in ranked_keys
    # Verify all 31/31 ascendancies ALSO compete at tier='mid' on a tree with >=30 travel nodes
    ranked_mid_full = opt.compete_ascendancy_and_ee_profiles(
        list(v8["late"]["nodes"]),
        "mid",
        sup_keys=("v8_eff2_cc2_ea2_rapid2_ib2",),
        ee_profiles=("ee_default_5link",),
        compete_amulet=False,
        detailed=False,
        weapon_base=v8["mid"].get("weapon_base"),
    )
    mid_keys = {row["ascendancy_key"] for row in ranked_mid_full}
    assert len(mid_keys) == len(opt.get_monk_ascendancies(include_all_monk=True))
    assert len({k for k in mid_keys if k.startswith("asc_")}) == 31

    # Verify non-Grace Solar Amulet keeps Clarity II when affordable (Chase 156 <= 162) and steps down cleanly
    # when equipment+campaign Spirit cannot fund Clarity II (Early 145 <= 153, Mid 145 <= 161 < 162)
    no_grace = next(a for a in v7sim.enumerate_invoker_ascendancies() if not a["use_grace"] and not a["use_ee"])
    r_early = v7sim.eval_v7_build(
        [n for n in v8["early"]["nodes"] if n not in {"52971", "34473"}],
        "v8_ele_early",
        "early",
        "v8_eff2_cc2_ea2_rapid2_ib2",
        detailed=True,
        asc_overrides=no_grace["asc_overrides"],
        use_solar_amulet=True,
        weapon_base=v8["early"].get("weapon_base"),
    )
    r_mid = v7sim.eval_v7_build(
        # Isolate the zero-reservation-efficiency boundary from The Soul Meridian.
        [n for n in v8["mid"]["nodes"] if n not in {"52971", "34473"}],
        "v8_ele_honed",
        "mid",
        "v8_eff2_cc2_ea2_rapid2_ib2",
        detailed=True,
        asc_overrides=no_grace["asc_overrides"],
        use_solar_amulet=True,
        weapon_base=v8["mid"].get("weapon_base"),
    )
    r_chase = v7sim.eval_v7_build(
        [n for n in v8["chase"]["nodes"] if n != "34473"],
        "v8_ele_honed",
        "chase",
        "v8_chase_eff2_cc2_vorana_ea2_rig2",
        detailed=True,
        asc_overrides=no_grace["asc_overrides"],
        use_solar_amulet=True,
        weapon_base=v8["chase"].get("weapon_base"),
    )
    assert r_early is not None and r_mid is not None and r_chase is not None
    assert r_early["spirit"]["avail"] == 153 and r_early["spirit"]["used"] == 145
    assert r_early["spirit"]["clarity2"] is False and r_early["spirit"]["her_decl"] is False
    assert r_mid["spirit"]["avail"] == 161 and r_mid["spirit"]["used"] == 145
    assert r_mid["spirit"]["clarity2"] is False and r_mid["spirit"]["her_decl"] is False
    assert r_chase["spirit"]["avail"] == 162 and r_chase["spirit"]["used"] <= r_chase["spirit"]["avail"]
    assert r_chase["spirit"]["clarity2"] is True and r_chase["spirit"]["her_decl"] is False


def test_r3_builder_exports_gate_clarity2_and_her_decl_on_spirit_flags():
    """R3 Fix (Codex #2): Ghost Dance Clarity II, Wind Dancer Her Declaration, and stage/flask notes track spirit flags."""
    v8 = _v8_nested()
    no_grace = next(a for a in v7sim.enumerate_invoker_ascendancies() if not a["use_grace"])
    r_early = v7sim.eval_v7_build(
        [n for n in v8["early"]["nodes"] if n not in {"52971", "34473"}],
        "v8_ele_early",
        "early",
        "v8_eff2_cc2_ea2_rapid2_ib2",
        detailed=True,
        asc_overrides=no_grace["asc_overrides"],
        use_solar_amulet=True,
    )
    r_late = v7sim.eval_v7_build(
        list(v8["late"]["nodes"]),
        "v8_ele_honed",
        "late",
        "v8_late_eff2_cc2_vorana_ea2_rapid2",
        detailed=True,
        asc_overrides=no_grace["asc_overrides"],
        use_solar_amulet=True,
    )
    assert r_early is not None and r_late is not None
    assert r_early["spirit"]["clarity2"] is False
    assert r_late["spirit"]["her_decl"] is False

    # Stage 7 with clarity2=False: Ghost Dance replaces Clarity II with 0-Spirit Cooldown Recovery II, and Mana Flask omits Clarity II
    sbar_7 = inv_builder.stage_skill_bar(7, res_stage=r_early)
    gd_7 = next(row for row in sbar_7 if row[0] == "Ghost Dance")
    assert "Clarity II" not in gd_7[1]
    assert gd_7[1] == ["Cooldown Recovery II"]
    assert "Clarity II" not in gd_7[2]
    assert "25 SPIRIT" in gd_7[2]

    early_items = v7it.build_v7_dagger_loadout("early", weapon_style="triple_ele", use_solar_amulet=True)
    slots_7 = inv_builder.stage_gear_slots(7, early_items, early_items, early_items, early_items, res_stage=r_early)
    flask_texts_7 = [sl["additional_text"] for sl in slots_7 if sl["inventory_id"] == "Flask1"]
    assert flask_texts_7 and all("Clarity II" not in txt for txt in flask_texts_7)

    # Stage 9 with her_decl=False: Wind Dancer has no Her Declaration and stage_description does not promise it
    sbar_9 = inv_builder.stage_skill_bar(9, res_stage=r_late)
    wd_9 = next(row for row in sbar_9 if row[0] == "Wind Dancer")
    assert "Her Declaration" not in wd_9[1]
    assert "Her Declaration" not in wd_9[2]
    desc_9 = inv_builder.stage_description(9, {7: 0, 8: 0, 9: 0, 10: 0}, res_stage=r_late)
    assert "Her Declaration" not in desc_9


def test_r3_builder_main_preserves_enumerated_ascendancy_and_solar_amulet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """R3 Fix (Claude R3): builder.main forwards r_opt['asc_nodes'] and r_opt['use_solar_amulet'] to eval and items."""
    raw = json.loads(inv_builder.RES_JSON.read_text())
    tsgp = next(a for a in v7sim.enumerate_invoker_ascendancies() if a["key"] == "asc_blizzard_ee_grace_sunder")
    non_grace = next(
        a
        for a in v7sim.enumerate_invoker_ascendancies()
        if "23587" in a["asc_nodes"]
        and "63713" in a["asc_nodes"]
        and "52448" in a["asc_nodes"]
        and "8143" not in a["asc_nodes"]
        and "64031" not in a["asc_nodes"]
    )
    # Keep Act 6 -> Early -> Mid coherent Invoker (<=10 total respec) with non-Grace Solar Early and Grace Amber Mid.
    a6_meta = raw["v8_2_nested"]["campaign_stage_meta"]["6"]
    a6_meta["asc_nodes"] = opt.build_campaign_asc_list(["blizzard", "sunder", "ee"])
    a6_meta["herald_mode"] = "none"
    a6_meta["use_wind_dancer"] = False
    a6_meta["use_ghost_dance"] = False
    a6_meta["clarity_tier"] = 1
    a6_meta["weapon_style"] = "ele"
    a6_meta["accessory_profile"] = "flat_ele_dmg+double_leech"
    a6_meta["clear_skill_mode"] = "blade_of_night"
    a6_meta["bon_supports"] = ["Magnified Area II", "Cold Attunement", "Rapid Attacks II", "Efficiency II"]
    a6_meta["sa_supports"] = ["Efficiency II", "Rapid Attacks II", "Crescendo II", "Elemental Armament II"]
    early_opt = raw["v8_2_nested"]["early"]
    early_opt["ascendancy"] = "invoker"
    early_opt["ascendancy_key"] = non_grace["key"]
    early_opt["asc_nodes"] = list(non_grace["asc_nodes"])
    early_opt["asc_overrides"] = non_grace["asc_overrides"]
    early_opt["weapon_style"] = "triple_ele"
    early_opt["itb_supports"] = []
    early_opt["archon_supports"] = []
    early_opt["use_despair"] = False
    early_opt["use_solar_amulet"] = True
    early_opt["amulet_mode"] = "solar"
    early_opt["extra_spirit_buff"] = "none"
    early_opt["use_wind_dancer"] = False
    early_opt["use_ghost_dance"] = False
    early_opt["utility_supports"] = {}
    early_opt["precision_tier"] = 0
    early_opt["gear_suffix_profile"] = "dual_leech_regen"
    early_opt["clarity_tier"] = 2
    early_opt["amulet_anoint"] = "Ancient Aegis"
    # Swapping Amber -> Solar Amulet drops +27 Str (-54 Life); swap one non-socket offensive leaf for adjacent +12% ES
    # node (keeping Act 6 -> Early -> Mid respec <= 10 and jewel roll realism untouched).
    _e_nodes = list(early_opt.get("jewel_base_nodes") or early_opt["nodes"])
    _e_set = set(_e_nodes)
    _adj_es = next(
        nb
        for n in _e_nodes
        for nb in (*v10.RAW_NODES[n].get("out", ()), *v10.RAW_NODES[n].get("in", ()))
        if nb not in _e_set and v7sim.V7_NODE_STATS.get(nb, {}).get("es_pct", 0) >= 12
    )
    _a6_set = set(raw["v8_2_nested"]["campaign_nodes"]["6"])
    _e_leaf = next(
        n
        for n in reversed(_e_nodes)
        if n not in v10.JEWEL_NODES
        and n not in _a6_set
        and v7sim.V7_NODE_STATS.get(n, {}).get("es_pct", 0) == 0
        and sum(1 for nb in (*v10.RAW_NODES[n].get("out", ()), *v10.RAW_NODES[n].get("in", ())) if nb in _e_set) == 1
    )
    _e_new = sorted((_e_set - {_e_leaf, "34473"}) | {_adj_es}, key=int)
    early_opt["nodes"] = _e_new
    early_opt["jewel_base_nodes"] = _e_new
    early_opt["weapon_set_1_nodes"] = []
    early_opt["weapon_set_2_nodes"] = []
    early_opt.pop("travel_map", None)
    raw["v8_2_nested"].pop("settled_endgame_travel_maps", None)
    # Keep Early -> Mid connected with <=10 respec when mutating Early/Mid from Chayula to Invoker.
    mid_opt = raw["v8_2_nested"]["mid"]
    mid_opt["nodes"] = list(_e_new)
    mid_opt["jewel_base_nodes"] = list(_e_new)
    mid_opt["weapon_set_1_nodes"] = []
    mid_opt["weapon_set_2_nodes"] = []
    mid_opt["disconnected_nodes"] = []
    mid_opt.pop("travel_map", None)
    early_opt["use_lavianga"] = False
    early_opt["clear_skill_mode"] = "shadow_assault"
    early_opt["bon_supports"] = []
    early_opt["bon_quality"] = 0
    early_opt["utility_gem_lv_cap"] = 14
    early_opt["supports_list"] = ["Efficiency II", "Heavy Swing", "Rapid Attacks II", "Crescendo II"]
    early_opt["sa_supports_override"] = ["Efficiency II", "Heavy Swing", "Rapid Attacks II", "Crescendo II"]

    # Mutate Mid stage in tmp RES_JSON to an enumerated Grace+EE winner under base variant v8_ele_honed + Amber Amulet
    mid_opt = raw["v8_2_nested"]["mid"]
    mid_opt["variant"] = "v8_ele_honed"
    mid_opt["ascendancy"] = "invoker"
    mid_opt["ascendancy_key"] = tsgp["key"]
    mid_opt["asc_nodes"] = list(tsgp["asc_nodes"])
    mid_opt["weapon_style"] = "triple_ele"
    mid_opt["itb_supports"] = []
    mid_opt["archon_supports"] = []
    mid_opt["use_despair"] = False
    mid_opt["use_solar_amulet"] = False
    mid_opt["amulet_mode"] = "amber"
    mid_opt["gear_suffix_profile"] = "dual_leech_regen"
    mid_opt["clarity_tier"] = 2
    mid_opt["amulet_anoint"] = "Direct Approach"
    mid_opt["use_lavianga"] = False
    mid_opt["use_rune_of_renown"] = False
    mid_opt["extra_spirit_buff"] = "none"
    mid_opt["utility_supports"] = {}
    mid_opt["jewel_loadout"] = []
    mid_opt["clear_skill_mode"] = "shadow_assault"
    mid_opt["bon_supports"] = []
    mid_opt["bon_quality"] = 0
    mid_opt["utility_gem_lv_cap"] = 14
    mid_opt["rune_profile"] = "budget_ele"
    mid_opt["ee_support_profile"] = "ee_ultra_lowcost_5link"
    mid_opt["supports_list"] = ["Efficiency II", "Heavy Swing", "Rapid Attacks II", "Crescendo II"]
    mid_opt["sa_supports_override"] = ["Efficiency II", "Heavy Swing", "Rapid Attacks II", "Crescendo II"]
    mid_opt["asc_overrides"] = tsgp["asc_overrides"]

    tmp_res = tmp_path / "res.json"
    tmp_res.write_text(json.dumps(raw))
    tmp_out = tmp_path / "out"
    tmp_stages = tmp_out / "stages"
    tmp_pob = tmp_out / "pob"
    tmp_pob.mkdir(parents=True, exist_ok=True)
    (tmp_pob / "pob_links.json").write_text((_P.INVOKER_POB_DIR / "pob_links.json").read_text())

    monkeypatch.setattr(inv_builder, "RES_JSON", tmp_res)
    monkeypatch.setattr(inv_builder, "OUT_ROOT", tmp_out)
    monkeypatch.setattr(inv_builder, "STAGES_DIR", tmp_stages)
    monkeypatch.setattr(inv_builder, "POB_DIR", tmp_pob)
    monkeypatch.setattr(
        inv_builder.ehp_gate,
        "verify_export_pob_ehp_gate",
        lambda *_a, **_kw: {"late": 20000.0, "chase": 22000.0},
    )
    monkeypatch.setattr(sys, "argv", ["builder.py", "--no-upload"])

    inv_builder.main()

    mid_doc = json.loads((tmp_stages / "Invoker_Dagger_Mid_Endgame.build").read_text())
    mid_passive_ids = {p["id"] for p in mid_doc["passives"]}
    # Selected ascendancy EE + Sunder + Grace + Blizzard (all nodes in tsgp["asc_nodes"]), NO Unbound Avatar (64031)
    for nid in tsgp["asc_nodes"]:
        assert v10.RAW_NODES[nid]["id"] in mid_passive_ids
    assert v10.RAW_NODES["64031"]["id"] not in mid_passive_ids
    assert "Unbound Avatar" not in mid_doc["description"]
    assert "Solar Amulet" not in mid_doc["description"]
    # Skill bar has no Unbound Avatar
    skill_ids = {s["id"] for s in mid_doc["skills"]}
    assert inv_builder.GEM_META["Unbound Avatar"]["id"] not in skill_ids
    # The guide gives shopping priorities: Grace (8143) omits Spirit on Mid, while non-Grace Solar Early includes Spirit.
    amulet_slots = [sl for sl in mid_doc["inventory_slots"] if sl["inventory_id"] == "Amulet1"]
    assert len(amulet_slots) == 1
    assert "Spirit" not in amulet_slots[0]["additional_text"]
    early_doc = json.loads((tmp_stages / "Invoker_Dagger_Early_Endgame.build").read_text())
    early_am = [sl for sl in early_doc["inventory_slots"] if sl["inventory_id"] == "Amulet1"]
    assert len(early_am) == 1 and "Spirit" in early_am[0]["additional_text"]
    root = ET.parse(tmp_pob / "invoker.xml")
    amulet_mid = root.find("./Items/ItemSet[@id='8']/Slot[@name='Amulet']")
    assert "Amber Amulet" in root.find(f"./Items/Item[@id='{amulet_mid.attrib['itemId']}']").text
    amulet_early = root.find("./Items/ItemSet[@id='7']/Slot[@name='Amulet']")
    assert "Solar Amulet" in root.find(f"./Items/Item[@id='{amulet_early.attrib['itemId']}']").text
    assert "Hinekora's Sight" not in amulet_slots[0]["additional_text"]


def test_v10_diff_audit_priority1_fixes():
    """Priority-1 datamine fixes caught during v10.0.0 diff audit:
    1. Kaom's Lesson (+30% Global Defences) scales ES & EV (Quest_us.txt:2383).
    2. Rakiata's Flow inverts monster res ONLY on Empowered attacks (Rakiatas_Flow.txt:15,39-40).
    3. Embrace the Night (14793: 'You have no Spirit') is rejected on Spirit-using builds.
    4. Dissimulation / Shade Life never inflates Player Max Life (life_pct).
    """
    v8 = _v8_nested()
    ch = v8["chase"]
    cn = list(ch["nodes"])

    # 1. Kaom's Lesson (+30% Global Defences) strictly raises ES and EV over Rakiata
    r_kaom = v7sim.eval_v7_build(
        cn, ch["variant"], "chase", ch["supports"], detailed=True, karui_lesson="kaom", jewel_loadout=[]
    )
    r_rak = v7sim.eval_v7_build(
        cn, ch["variant"], "chase", ch["supports"], detailed=True, karui_lesson="rakiata", jewel_loadout=[]
    )
    assert r_kaom is not None and r_rak is not None
    assert r_kaom["defenses"]["es"] > r_rak["defenses"]["es"]
    assert r_kaom["defenses"]["ev_static"] > r_rak["defenses"]["ev_static"]

    # 2. Rakiata's Flow does NOT invert enemy res on unempowered Clearing hits: adding it to otherwise identical links
    #    leaves pack throughput and the Ambush hit unchanged (its inversion is gated on empowered hits).
    rak_base_links = ["Efficiency II", "Close Combat II", "Vorana's Siege", "Rigwald's Ferocity"]
    r_no_rak = v7sim.eval_v7_build(
        cn,
        ch["variant"],
        "chase",
        "chase_rakiata_eff2_cc2_vorana_rigwald2",
        detailed=True,
        jewel_loadout=[],
        sa_supports_override=rak_base_links,
    )
    r_with_rak = v7sim.eval_v7_build(
        cn,
        ch["variant"],
        "chase",
        "chase_rakiata_eff2_cc2_vorana_rigwald2",
        detailed=True,
        jewel_loadout=[],
        sa_supports_override=["Rakiata's Flow", *rak_base_links],
    )
    assert r_no_rak is not None and r_with_rak is not None
    assert r_with_rak["clearing"]["clear_dps"] <= r_no_rak["clearing"]["clear_dps"]
    assert r_with_rak["clearing"]["clear_ambush_dmg"] <= r_no_rak["clearing"]["clear_ambush_dmg"]

    # 3. Embrace the Night (14793) zeroes Spirit -> rejected on Spirit-using builds
    assert v7sim.eval_v7_build(cn + ["14793"], ch["variant"], "chase", ch["supports"], detailed=True) is None

    # 4. Dissimulation (59685) & Shade Life smalls route to shade_life_pct, NEVER player life_pct
    for nid, node in v10.EFF_NODES.items():
        stats_txt = " ".join(node.get("stats") or []).lower()
        if "shades have" in stats_txt and "maximum life" in stats_txt:
            parsed = v7sim.get_invoker_node_stats(nid)
            assert "life_pct" not in parsed, f"Shade Life node {nid} leaked into player life_pct: {parsed}"
            assert parsed.get("shade_life_pct", 0.0) > 0.0


def test_pr23_darkness_30_grim_bargain_dialla_25q_and_tree_valuation_fixes():
    """PR #23 dual-review regression suite:
    1. Base Maximum Darkness == 30 (Ambushing.txt:15); Grim Bargain eff_dark & Chase Dialla's 25Q / Lv22 parity.
    2. Subterfuge Mask (55193), Dynamism (3688), Deep Trance (40166) cost_efficiency, gain_from_type notables,
       and zero unconditional leaks on Escape Strategy / Careful Consideration / Agile Sprinter / Overload / Warm the Heart.
    3. Act 1-6 campaign progression: >=1 notable added in every act, 0 sockets in Act 1, 0 dead-end attr leaves,
       and validate_campaign_jewel_socket_legality passes on Acts 1-6.
    """
    from sebbuild_poe2.core import jewel_engine as je
    from sebbuild_poe2.core import validators as val

    v8 = _v8_nested()
    ch = v8["chase"]
    cn = list(ch["nodes"])

    # 1. Darkness = 30 base + tree max_darkness + weapon implicit max_darkness (e.g. Spectral Kris +7);
    #    Chase Grim Bargain Lv22 / 25Q (Dialla's +1 Lv, +5% Q)
    assert ch["offense"]["grim_lv"] == 22
    assert ch["offense"]["grim_quality"] == 25
    ch_gear_dark = int(
        sum(
            it.computed_global.get("max_darkness", 0.0)
            for it in v7it.build_v7_dagger_loadout(
                "chase", weapon_base=ch.get("weapon_base"), oh_weapon_base=ch.get("oh_weapon_base")
            )
        )
    )
    assert ch["offense"]["max_dark"] == 30 + ch_gear_dark + int(
        sum(v7sim.get_invoker_node_stats(n).get("max_darkness", 0.0) for n in cn)
    )
    assert 30 <= ch["offense"]["max_dark"] <= 55
    # Adding A Debt to Darkness (47569, +5 Max Darkness) raises max_dark by +5
    cn_no_debt = [n for n in cn if n != "47569"]
    r_no_debt = v7sim.eval_v7_build(
        cn_no_debt,
        ch["variant"],
        "chase",
        ch["supports"],
        detailed=True,
        jewel_loadout=[],
        weapon_base=ch.get("weapon_base"),
    )
    r_with_debt = v7sim.eval_v7_build(
        cn_no_debt + ["47569"],
        ch["variant"],
        "chase",
        ch["supports"],
        detailed=True,
        jewel_loadout=[],
        weapon_base=ch.get("weapon_base"),
    )
    assert r_no_debt is not None and r_with_debt is not None
    assert r_with_debt["offense"]["max_dark"] == r_no_debt["offense"]["max_dark"] + 5

    # 2. Tree-node valuation fixes
    # Subterfuge Mask (55193) -> adds helm_es to base EV
    assert v7sim.get_invoker_node_stats("55193").get("subterfuge_mask") == 1.0
    cn_no_sm = [n for n in cn if n != "55193"]
    r_no_sm = v7sim.eval_v7_build(
        cn_no_sm, ch["variant"], "chase", ch["supports"], detailed=True, jewel_loadout=[], karui_lesson="kaom"
    )
    r_with_sm = v7sim.eval_v7_build(
        cn_no_sm + ["55193"],
        ch["variant"],
        "chase",
        ch["supports"],
        detailed=True,
        jewel_loadout=[],
        karui_lesson="kaom",
    )
    assert r_no_sm is not None and r_with_sm is not None
    assert r_with_sm["defenses"]["ev_static"] > r_no_sm["defenses"]["ev_static"] + 800

    # Dynamism (3688) -> +40% inc damage ONLY when EE is active
    assert v7sim.get_invoker_node_stats("3688").get("inc_dmg_triggered_rec") == 40.0
    cn_no_dyn = [n for n in cn if n != "3688"]
    r_unb_0 = v7sim.eval_v7_build(
        cn_no_dyn, ch["variant"], "chase", ch["supports"], detailed=True, jewel_loadout=[], karui_lesson="kaom"
    )
    r_unb_1 = v7sim.eval_v7_build(
        cn_no_dyn + ["3688"],
        ch["variant"],
        "chase",
        ch["supports"],
        detailed=True,
        jewel_loadout=[],
        karui_lesson="kaom",
    )
    assert r_unb_0 is not None and r_unb_1 is not None
    assert r_unb_1["bossing"]["sustained_dps"] == r_unb_0["bossing"]["sustained_dps"]

    r_ee_0 = v7sim.eval_v7_build(
        cn_no_dyn,
        "v10_ee_sunder",
        "chase",
        ch["supports"],
        detailed=True,
        jewel_loadout=[],
        ee_support_profile="ee_focus_eff_5link",
    )
    r_ee_1 = v7sim.eval_v7_build(
        cn_no_dyn + ["3688"],
        "v10_ee_sunder",
        "chase",
        ch["supports"],
        detailed=True,
        jewel_loadout=[],
        ee_support_profile="ee_focus_eff_5link",
    )
    assert r_ee_0 is not None and r_ee_1 is not None
    assert r_ee_1["bossing"]["sustained_dps"] > r_ee_0["bossing"]["sustained_dps"]

    # Deep Trance (40166) -> cost_efficiency lowers skill mana cost
    assert v7sim.get_invoker_node_stats("40166").get("cost_efficiency", 0.0) > 0.0
    cn_no_dt = [n for n in cn if n != "40166"]
    r_no_dt = v7sim.eval_v7_build(
        cn_no_dt, ch["variant"], "chase", ch["supports"], detailed=True, jewel_loadout=[], karui_lesson="kaom"
    )
    r_dt = v7sim.eval_v7_build(
        cn_no_dt + ["40166"],
        ch["variant"],
        "chase",
        ch["supports"],
        detailed=True,
        jewel_loadout=[],
        karui_lesson="kaom",
    )
    assert r_no_dt is not None and r_dt is not None
    assert r_dt["sustain"]["sa_cost"] < r_no_dt["sustain"]["sa_cost"]

    # Element-to-element extra damage & zero conditional penalty/bonus leaks
    assert v7sim.get_invoker_node_stats("40073").get("gain_lightning_as_cold") == 5.0  # Drenched
    assert v7sim.get_invoker_node_stats("23907").get("gain_cold_as_lightning") == 6.0  # Ice Storm
    assert v7sim.get_invoker_node_stats("60878").get("gain_lightning_as_cold") == 6.0  # Lightning Storm
    assert v7sim.get_invoker_node_stats("4627").get("gain_cold_as_fire_frozen") == 25.0  # Climate Change
    assert "evasion_pct" not in v7sim.get_invoker_node_stats("5227")  # Escape Strategy
    assert "evasion_pct" not in v7sim.get_invoker_node_stats("17955")  # Careful Consideration
    assert "evasion_pct" not in v7sim.get_invoker_node_stats("8896")  # Agile Sprinter
    assert "acc_pct" not in v7sim.get_invoker_node_stats("23736")  # Spray and Pray
    assert v7sim.get_invoker_node_stats("47635").get("pen_light") == 15.0  # Overload (not 25%!)
    assert v7sim.get_invoker_node_stats("47635").get("pen_light_low_mana") == 10.0
    assert "freeze_dur_inc" not in v7sim.get_invoker_node_stats("12998")  # Warm the Heart

    # 3. Act 1-6 campaign progression & jewel legality
    camp = v8["campaign_nodes"]
    camp_jws = v8["campaign_jewels"]
    geom = je.get_default_geometry()
    prev_set: set[str] = set()
    early_nodes = v8["early"].get("jewel_base_nodes", v8["early"]["nodes"])
    for s in ("1", "2", "3", "4", "5", "6"):
        nodes_s = camp[s]
        nset = set(nodes_s)
        assert prev_set.issubset(nset), f"Act {s} broke 0-respec campaign nesting!"
        perm_dead, cyc_a, perm_zero = opt.audit_campaign_attribute_bloat(nodes_s, early_nodes)
        assert not perm_dead, f"Act {s} has permanent dead-end attr leaves not completed by Early: {perm_dead}"
        assert not cyc_a, f"Act {s} has redundant cycle attr nodes: {cyc_a}"
        assert not perm_zero, f"Act {s} has permanent 0-notable-subtree attr nodes: {perm_zero}"
        jws_s = [v7sim.deserialize_jewel(j) for j in camp_jws.get(s, [])]
        if s == "1":
            assert not [n for n in nodes_s if n in v10.JEWEL_NODES]
            assert not jws_s
        errs = val.validate_campaign_jewel_socket_legality(f"Act {s}", nodes_s, jws_s, geom=geom)
        assert not errs, f"Act {s} failed campaign jewel legality: {errs}"
        prev_set = nset


def test_deep_audit_p0_p1_p2_mechanics_and_search_space():
    """Permanent regression gate for PR #25 + Invoker Deep Audit P0/P1/P2 fixes & expanded search space."""
    v8 = _v8_nested()
    ch = v8["chase"]
    cn = list(ch["nodes"])

    # P0-1: Zero phantom player Life on Shade Life nodes & Witchbane, and 0 unexpected negative stats across all 5,593 nodes
    for nid in ("5207", "52533", "46442", "3704"):
        assert v7sim.get_invoker_node_stats(nid).get("life_pct", 0.0) == 0.0
    assert "all_ele_res" not in v7sim.get_invoker_node_stats("43250")  # Adaptive Skin conditional
    assert "armour_pct" not in v7sim.get_invoker_node_stats("33229")  # Bone Armour conditional
    assert "move_speed" not in v7sim.get_invoker_node_stats("13724")  # Silent Steps Stealth-only MS
    assert "es_pct" not in v7sim.get_invoker_node_stats("18081")  # Call Upon the Deep

    # P0-1: Chaos Inoculation (56349) models life=1, chaos_mh=inf cleanly
    r_ci = v7sim.eval_v7_build(
        cn + ["56349"],
        ch["variant"],
        "chase",
        ch["supports"],
        detailed=True,
        enforce_pool_floor=False,
        jewel_loadout=[],
        weapon_base=ch.get("weapon_base"),
    )
    assert r_ci is not None
    assert r_ci["defenses"]["life"] == 1
    assert r_ci["defenses"]["chaos_inoculation"] is True
    assert r_ci["defenses"]["chaos_mh"] == float("inf")

    # P0-2: Base Shade Limit = 3 (Sorrowshroud adds 0 Shade Limit); Deceptive Coin + Dissimulation + Overabundance II = 6 Shades
    cn_no_shade_lim = [n for n in cn if n not in ("5207", "19206")]
    r_base_sh = v7sim.eval_v7_build(
        cn_no_shade_lim,
        "v8_ele_honed",
        "chase",
        "v8_chase_eff2_cc2_vorana_ea2_rig2",
        detailed=True,
        jewel_loadout=[],
        weapon_base="Hexed Blade",
    )
    assert r_base_sh is not None and r_base_sh["offense"]["shades_total"] == 3
    for tk_sh in ("late", "chase"):
        rec_sh = v8[tk_sh]
        exp_sh = (
            3
            + int("19206" in rec_sh["nodes"] or rec_sh.get("amulet_anoint") == "Deceptive Coin")
            + int("5207" in rec_sh["nodes"] or rec_sh.get("amulet_anoint") == "Dissimulation")
            + int("Overabundance II" in rec_sh.get("supports_list", ()))
        )
        assert rec_sh["offense"]["shades_total"] == exp_sh

    # P0-3 & P1-14: Eldritch Battery doubles Mana cost; non-destructive OOM zeroes unaffordable casts cleanly
    r_no_eb = v7sim.eval_v7_build(
        cn, ch["variant"], "chase", ch["supports"], detailed=True, jewel_loadout=[], weapon_base=ch.get("weapon_base")
    )
    eb_nid = next(nid for nid, raw in v10.RAW_NODES.items() if raw.get("name") == "Eldritch Battery")
    r_eb = v7sim.eval_v7_build(
        cn + [eb_nid],
        ch["variant"],
        "chase",
        ch["supports"],
        detailed=True,
        enforce_pool_floor=False,
        jewel_loadout=[],
        weapon_base=ch.get("weapon_base"),
    )
    assert r_no_eb is not None and r_eb is not None
    assert r_eb["sustain"]["sa_cost"] >= r_no_eb["sustain"]["sa_cost"] * 1.95

    # P0-5: Real Lv82 Pinnacle thresholds (71,303 ailment / 236,905 base poise -> 13,333,013 pinnacle poise)
    tr_def = v7sim.AilmentTracker()
    assert tr_def.ailment_threshold == pytest.approx(71303.0)
    assert tr_def.poise_threshold == pytest.approx(236905.0)

    # P2: The Soul Meridian (52971) applies +10% global Spirit Reservation Efficiency; Elemental Conflux & Hexed Blade wired
    assert (v8["chase"]["clearing"]["herald_thunder_hit"] > 0.0) == (
        v8["chase"].get("herald_mode") in ("thunder", "ice_thunder")
    )
    assert v8["chase"]["weapon_base"] in opt.CANDIDATE_WEAPON_BASES


def test_all_10_stages_zero_non_travel_attribute_bloat():
    """Part A User Mandate: Zero permanent non-travel Attribute bloat across all 10 stages (strict 0 on Endgame; Acts 1–6 allow valid ongoing travel demonstrably completed by Early)."""
    v8 = _v8_nested()
    camp = v8["campaign_nodes"]
    early_nodes = v8["early"].get("jewel_base_nodes", v8["early"]["nodes"])
    for s in ("1", "2", "3", "4", "5", "6"):
        perm_dead, cyc_a, perm_zero = opt.audit_campaign_attribute_bloat(camp[s], early_nodes)
        assert not perm_dead, f"Act {s} has permanent dead-end Attribute nodes not completed by Early: {perm_dead}"
        assert not cyc_a, f"Act {s} has redundant/cycle Attribute nodes: {cyc_a}"
        assert not perm_zero, f"Act {s} has permanent 0-notable-subtree Attribute nodes: {perm_zero}"
    for tk in ("early", "mid", "late", "chase"):
        nodes = v8[tk].get("jewel_base_nodes", v8[tk]["nodes"])
        dead_a, cyc_a, zero_a = opt.audit_attribute_node_bloat(nodes)
        assert not dead_a, f"{tk} has dead-end Attribute nodes: {dead_a}"
        assert not cyc_a, f"{tk} has redundant/cycle Attribute nodes: {cyc_a}"
        assert not zero_a, f"{tk} has 0-notable-subtree Attribute nodes: {zero_a}"


def test_sim_base_5593_nodes_zero_conditional_leaks():
    """Part B #5: Fix all 6 Codex whole-tree parser leaks and enforce 0 unexpected negatives across all 5,593 nodes."""
    # Exact 6 Codex-reproduced conditional leaks
    assert v10.parse_node_stats(v10.RAW_NODES["18280"], nid="18280").get("mana_pct", 0.0) == 0.0  # Mind Phylacteries
    assert v10.parse_node_stats(v10.RAW_NODES["2877"], nid="2877").get("mana_pct", 0.0) == 0.0  # Blackened Heart
    st_fw = v10.parse_node_stats(v10.RAW_NODES["8723"], nid="8723")  # Flesh Withstands
    assert st_fw.get("mana_regen_pct", 0.0) == 0.0 and st_fw.get("inc_life_regen_rate", 0.0) == 0.0
    st_ge = v10.parse_node_stats(v10.RAW_NODES["32976"], nid="32976")  # Gem Enthusiast
    assert st_ge.get("mana_pct", 0.0) == 0.0 and st_ge.get("move_speed", 0.0) == 0.0
    st_ac = v10.parse_node_stats(v10.RAW_NODES["43088"], nid="43088")  # Agonising Calamity
    assert st_ac.get("inc_chaos", 0.0) == 0.0 and st_ac.get("inc_phys", 0.0) == 0.0
    assert v10.parse_node_stats(v10.RAW_NODES["17825"], nid="17825").get("move_speed", 0.0) == 0.0  # Tactical Retreat

    # Full 5,593-node check: zero unexpected negative stats on positive-worded nodes
    for nid, node in v10.RAW_NODES.items():
        st = v10.parse_node_stats(node, nid=nid)
        raw_low = " | ".join(node.get("stats", ())).lower()
        for k, v in st.items():
            if v < 0:
                assert any(w in raw_low for w in ("reduced", "less", "minus", "-")), (
                    f"Unexpected negative stat {k}={v} on {nid} {node.get('name')}: {node.get('stats')}"
                )


def test_round2_mechanics_support_validation_and_pob2_xml_config():
    """Part B #1-#9: Support gem validation, Hexed Blade Lv67, PoB2 XML customMods, pob_links alias parity, and HoI."""
    # #6: Every support profile gem is a real Support gem; Elemental Confluence (NOT Elemental Conflux!)
    assert v7sim.validate_support_profile_gems() == []
    assert "Elemental Confluence" in v7sim.V7_SUPPORT_PROFILES["v10_late_eff2_cc2_vorana_confl_cresc2"]["supports"]
    assert "Elemental Conflux" not in v7sim.V7_SUPPORT_PROFILES["v10_late_eff2_cc2_vorana_confl_cresc2"]["supports"]

    # #8: Hexed Blade req_lv == 67 (matching Bases/dagger.lua)
    hb_items = v7it.build_v7_dagger_loadout("chase", weapon_base="Hexed Blade")
    hb_mh = next(it for it in hb_items if it.slot in ("Weapon1", "Weapon2"))
    assert hb_mh.base_name == "Hexed Blade" and hb_mh.req_lv == 67

    # #8: PoB2 XML <ConfigSet> encodes native choice quests ONCE (zero duplicate customMods over PoB2 default-on quests!)
    xml_root = ET.fromstring((_P.INVOKER_POB_DIR / "invoker.xml").read_text())
    cfg_inputs = {el.attrib["name"]: el.attrib for el in xml_root.findall("./Config/ConfigSet/Input")}
    assert "customMods" not in cfg_inputs, "PoB2 XML must NOT emit duplicate customMods over default-on QuestRewards!"
    assert cfg_inputs["resistancePenalty"]["number"] == "-60"
    v8_cfg = json.loads(_P.INVOKER_RESULTS_JSON.read_text())["v8_2_nested"]
    expected_quests = dict(
        inv_builder.format_campaign_choices_pob2_inputs(inv_builder.resolve_pack_campaign_choices(v8_cfg))
    )
    for q_name, q_str in expected_quests.items():
        assert " ".join(cfg_inputs[q_name]["string"].split()) == " ".join(q_str.split())

    # #8: pob_links.json has no stale v10 key
    links = json.loads((_P.INVOKER_POB_DIR / "pob_links.json").read_text())
    assert links["invoker_dagger_v10_10stage"] == links["invoker_dagger_v71_10stage"] == links["invoker"]

    # #3: Real datamined Herald of Ice explosion is positive and excludes inc_melee (`attack is not melee override [1]`)
    # Evaluated on the shipped Late build with Herald of Ice equipped (clearing WB/BV/Original Sin so HoI fits cleanly).
    v8 = _v8_nested()
    r_hoi = opt._eval_endgame_record_on_tmap(
        dict(
            v8["late"],
            herald_mode="ice",
            extra_spirit_buff="none",
            use_whirling_blades=False,
            use_wb_glory_battery=False,
            use_blade_vortex=False,
            use_withering_presence=False,
            use_mana_remnants=False,
            ring_original_sin=False,
            belt_cowards_legacy=False,
            gear_suffix_profile="balanced+dex_gloves",
            clear_skill_mode="blade_of_night",
        ),
        "late",
        None,
        skip_diagnostics=True,
    )
    assert r_hoi is not None
    assert r_hoi["clearing"]["herald_ice_hit"] > 10_000.0
    assert r_hoi["clearing"]["herald_thunder_hit"] == 0.0

    # #7: Reproducible optimizer exposes full search space constants
    assert "Hexed Blade" in opt.CANDIDATE_WEAPON_BASES
    assert "elemental_conflux" in opt.CANDIDATE_SPIRIT_BUFFS
    assert "The Soul Meridian" in opt.CANDIDATE_AMULET_ANOINTS

    # #1, #2, #4, #9 behavioral checks on Chase:
    ch = v8["chase"]
    cn = list(ch["nodes"])
    # Event-driven Darkness/Glory Eclipse uptime (~20-45% standard, up to ~85% with Perma-Eclipse WB Glory battery)
    _ecl_hi = 85.0 if ch.get("use_wb_glory_battery") else 45.0
    assert 15.0 <= ch["offense"]["ecl_uptime_pct"] <= _ecl_hi
    # Close Combat II 1.15x midpoint on Shade/Clear vs 1.30x player melee: removing CC2 lowers boss & clear cleanly
    r_cc2 = v7sim.eval_v7_build(
        cn,
        ch["variant"],
        "chase",
        "v10_late_eff2_cc2_vorana_ea2_over2",
        detailed=True,
        jewel_loadout=[],
        weapon_base="Hexed Blade",
        enforce_pool_floor=False,
    )
    assert r_cc2 is not None
    assert r_cc2["offense"]["sustained_boss_dps"] > 0 and r_cc2["clearing"]["clear_dps"] > 0
    # Shroud own AS independent of Shadow Assault support AS (Rapid Attacks II +20% AS vs Rigwald -10% AS)
    r_rapid = v7sim.eval_v7_build(
        cn,
        ch["variant"],
        "chase",
        "v8_late_eff2_cc2_vorana_ea2_rapid2",
        detailed=True,
        jewel_loadout=[],
        weapon_base="Hexed Blade",
        enforce_pool_floor=False,
    )
    r_rig = v7sim.eval_v7_build(
        cn,
        ch["variant"],
        "chase",
        "v8_chase_eff2_cc2_vorana_ea2_rig2",
        detailed=True,
        jewel_loadout=[],
        weapon_base="Hexed Blade",
        enforce_pool_floor=False,
    )
    assert r_rapid is not None and r_rig is not None
    assert r_rapid["offense"]["aps"] > r_rig["offense"]["aps"]


def test_round3_pob2_parity_eclipse_clear_confluence_and_gear_fixes():
    """Permanent regression gate for PR #23 Round 3 PoB2 validation & mechanics audit fixes."""
    from sebbuild_poe2.core import gem_meta as gm
    from sebbuild_poe2.core import sustain_combat as sc
    from sebbuild_poe2.invoker import builder as inv_b

    # 1. Eclipse normal 20Q (`gemling_quality=False` -> 3.0s grace, 7.3/s base drain) + shared stepped 1000ms drain
    q_norm = mech.get_skill_quality_effects("Eclipse", quality=20, gemling_quality=False)
    assert q_norm.get("eclipse_duration_until_darkness_drain_starts_ms", 0) == 0
    assert q_norm.get("eclipse_base_darkness_drain_per_minute", 0) == 0
    assert q_norm.get("chance_to_retain_40%_of_glory_on_use_%", 0) == 25
    exp_dur = sc.eclipse_duration_stepped(
        30.0, 3.0, skill_level=20, quality=20, gemling_quality=False, max_darkness=30.0
    )
    dk, et, alive = 30.0, 0.0, True
    t_sim = 0.0
    while alive and t_sim < 20.0:
        dk, et, alive = v7sim.advance_eclipse_stepped_darkness(
            dk, et, 0.001, max_dark=30.0, dark_regen_in_ecl_s=0.6, grace_s=3.0, base_drain_s=7.3
        )
        t_sim += 0.001
    assert t_sim == pytest.approx(exp_dur, abs=0.005)
    assert 5.0 <= exp_dur <= 6.0  # Normal 20Q (~5.44s), NOT Gemling alt-quality (~7.4s)!

    # 2. Shared Shadow Assault combo progression (`sa_combo_step`) restarts at Strike 1 after Ambush
    assert v7sim.sa_combo_step(0, is_ambush=True, has_crescendo2=False) == (True, 2, 0)
    assert v7sim.sa_combo_step(0, is_ambush=False, has_crescendo2=False) == (False, 2, 1)
    assert v7sim.sa_combo_step(1, is_ambush=False, has_crescendo2=False) == (False, 1, 2)
    assert v7sim.sa_combo_step(2, is_ambush=False, has_crescendo2=False) == (True, 2, 0)
    assert v7sim.sa_combo_step(2, is_ambush=False, has_crescendo2=True) == (True, 2, 3)
    assert v7sim.sa_combo_step(3, is_ambush=False, has_crescendo2=True) == (True, 2, 0)

    # 3. Elemental Confluence registered directly in core.gem_meta (no validation bypass!) & evaluates cleanly
    assert not hasattr(v7sim, "GGPK_EXTRA_SUPPORT_GEMS")
    ec_meta = gm.get_gem_meta("Elemental Confluence")
    assert ec_meta.is_support is True
    assert ec_meta.metadata_id == "Metadata/Items/Gems/SupportGemPrimalArmamentThree"
    assert ec_meta.cost_multiplier_pct == 120 and ec_meta.support_req_str == 5
    assert v7sim.validate_support_profile_gems() == []

    v8 = _v8_nested()
    late = v8["late"]
    ln = list(late["nodes"])
    r_confl = v7sim.eval_v7_build(
        ln,
        "v8_ele_honed",
        "late",
        "v10_late_eff2_cc2_vorana_confl_cresc2",
        detailed=True,
        jewel_loadout=[],
        weapon_base="Hexed Blade",
        enforce_pool_floor=False,
    )
    assert r_confl is not None and r_confl["offense"]["sustained_boss_dps"] > 0

    # 4. PoB2 additive per-slot ES formula (`CalcDefence.lua:1243-1265, 1443-1453`): NO multiplicative double-dip!
    ch = v8["chase"]
    cn = list(ch["nodes"])
    r_no_hotw = v7sim.eval_v7_build(
        cn,
        ch["variant"],
        "chase",
        ch["supports"],
        detailed=True,
        jewel_loadout=[],
        weapon_base=ch.get("weapon_base"),
        gear_suffix_profile=ch.get("gear_suffix_profile", "balanced"),
        amulet_anoint=ch.get("amulet_anoint"),
        karui_lesson=ch.get("karui_lesson", "kaom"),
        ascendancy=ch.get("ascendancy"),
        asc_nodes_override=ch.get("asc_nodes"),
        asc_overrides=ch.get("asc_overrides"),
        sa_supports_override=ch.get("supports_list"),
        amulet_mode="solar",
        use_solar_amulet=True,
        herald_mode="none",
        use_wind_dancer=False,
        use_ghost_dance=False,
        clarity_tier=0,
        precision_tier=0,
        enforce_pool_floor=False,
    )
    hotw_sock = next(n for n in cn if n in v10.JEWEL_NODES)
    hotw_es = je.HeartOfTheWellJewel(
        socket_nid=hotw_sock,
        prefixes=(
            je.HeartOfTheWellModRoll("es_body_armour", 60.0),
            je.HeartOfTheWellModRoll("extra_cold", 12.0),
        ),
        suffixes=(
            je.HeartOfTheWellModRoll("crit_damage_bonus", 10.0),
            je.HeartOfTheWellModRoll("attack_speed", 3.0),
        ),
    )
    r_with_hotw = v7sim.eval_v7_build(
        cn,
        ch["variant"],
        "chase",
        ch["supports"],
        detailed=True,
        jewel_loadout=[hotw_es],
        weapon_base=ch.get("weapon_base"),
        gear_suffix_profile=ch.get("gear_suffix_profile", "balanced"),
        amulet_anoint=ch.get("amulet_anoint"),
        karui_lesson=ch.get("karui_lesson", "kaom"),
        ascendancy=ch.get("ascendancy"),
        asc_overrides=ch.get("asc_overrides"),
        asc_nodes_override=ch.get("asc_nodes"),
        sa_supports_override=ch.get("supports_list"),
        amulet_mode="solar",
        use_solar_amulet=True,
        herald_mode="none",
        use_wind_dancer=False,
        use_ghost_dance=False,
        clarity_tier=0,
        precision_tier=0,
        enforce_pool_floor=False,
    )
    assert r_no_hotw is not None and r_with_hotw is not None
    # Additive: +60% Body ES adds ~0.60 * body_es (~330 ES), NOT ~900+ ES from double-dipping global %ES!
    delta_es = r_with_hotw["defenses"]["es"] - r_no_hotw["defenses"]["es"]
    assert 200 <= delta_es <= 420, f"Expected additive Body ES delta ~330, got {delta_es} (double-dip regression!)"

    # 5. Multiplicative BASE movement penalty (`Item.lua:2783-2784`, `CalcDefence.lua:1893`): (1 - 0.03) * (1 + inc_ms) - 1
    mid_tree_ms = sum(v7sim.V7_NODE_STATS.get(n, {}).get("move_speed", 0.0) for n in v8["mid"]["nodes"]) + 0.50 * sum(
        v7sim.V7_NODE_STATS.get(n, {}).get("move_speed_stealth", 0.0) for n in v8["mid"]["nodes"]
    )
    early_tree_ms = sum(
        v7sim.V7_NODE_STATS.get(n, {}).get("move_speed", 0.0) for n in v8["early"]["nodes"]
    ) + 0.50 * sum(v7sim.V7_NODE_STATS.get(n, {}).get("move_speed_stealth", 0.0) for n in v8["early"]["nodes"])
    exp_mid_ms = round(((1.0 - 0.03) * (1.0 + (35.0 + mid_tree_ms) / 100.0) - 1.0) * 100.0, 1)
    exp_early_ms = round(((1.0 - 0.03) * (1.0 + (30.0 + early_tree_ms) / 100.0) - 1.0) * 100.0, 1)
    assert v8["mid"]["offense"]["move_speed_pct"] == pytest.approx(exp_mid_ms, abs=0.2)
    assert v8["early"]["offense"]["move_speed_pct"] == pytest.approx(exp_early_ms, abs=0.2)

    # 6. Exact Str/Dex requirements (incl. Wind Dancer Lv12=82 Dex & Elemental Conflux Prolonged Duration II +5 Str)
    for tk, st_n in (("early", 7), ("mid", 8), ("late", 9)):
        if v8[tk].get("extra_spirit_buff") == "elemental_conflux":
            sbar_tk = inv_b.stage_skill_bar(st_n, v8[tk])
            all_meta = gm.load_all_gem_meta()
            expected_red_str = sum(
                int(all_meta[s].support_req_str) for _sk, sups, _ in sbar_tk for s in sups if s in all_meta
            )
            assert any(sk == "Elemental Conflux" and "Prolonged Duration II" in sups for sk, sups, _ in sbar_tk)
            assert v8[tk]["attrs"]["req_s"] >= expected_red_str
        if v8[tk].get("use_wind_dancer", True):
            assert v8[tk]["attrs"]["req_d"] >= 82

    # 7. Clear Mana enforcement: unaffordable high-cost supports strictly stall Clear rotation & lower Clear DPS
    # Compare apples-to-apples SA-only clear (identical Vorana's Siege AoE, differing ONLY in Efficiency II vs Ice Bite II)
    r_cl_ok = v7sim.eval_v7_build(
        cn,
        ch["variant"],
        "chase",
        "v8_chase_eff2_cc2_vorana_ea2_rig2",
        detailed=True,
        jewel_loadout=[],
        weapon_base=ch.get("weapon_base"),
        gear_suffix_profile=ch.get("gear_suffix_profile", "balanced"),
        amulet_anoint=ch.get("amulet_anoint"),
        karui_lesson=ch.get("karui_lesson", "kaom"),
        campaign_choices=ch.get("campaign_choices"),
        asc_overrides=ch.get("asc_overrides"),
        amulet_mode="solar",
        use_solar_amulet=True,
        herald_mode="none",
        use_wind_dancer=False,
        use_ghost_dance=False,
        precision_tier=0,
        travel_map_override=None,
        enforce_pool_floor=False,
    )
    r_cl_no_eff = v7sim.eval_v7_build(
        cn,
        ch["variant"],
        "chase",
        "v8_chase_cc2_vorana_ea2_rig2_ib2",
        detailed=True,
        jewel_loadout=[],
        weapon_base=ch.get("weapon_base"),
        gear_suffix_profile=ch.get("gear_suffix_profile", "balanced"),
        amulet_anoint=ch.get("amulet_anoint"),
        karui_lesson=ch.get("karui_lesson", "kaom"),
        campaign_choices=ch.get("campaign_choices"),
        asc_overrides=ch.get("asc_overrides"),
        amulet_mode="solar",
        use_solar_amulet=True,
        herald_mode="none",
        use_wind_dancer=False,
        use_ghost_dance=False,
        precision_tier=0,
        travel_map_override=None,
        enforce_pool_floor=False,
        clarity_tier=0,
        use_lavianga=False,
    )
    assert r_cl_ok is not None and r_cl_no_eff is not None
    assert r_cl_no_eff["sustain"]["sa_cost"] > r_cl_ok["sustain"]["sa_cost"]
    assert r_cl_no_eff["clearing"]["clear_dps"] <= r_cl_ok["clearing"]["clear_dps"]

    # 8. Legal `helm_crit` / `helm_ruin` suffix swap beats `balanced` on Mid/Late without losing ES or Res caps
    suf_tier = "mid" if v8["mid"].get("gear_suffix_profile", "balanced") != "balanced" else "late"
    mid = v8[suf_tier]
    mid_vcfg = v7sim.V7_VARIANTS.get(mid["variant"], v7sim.V7_VARIANTS["v8_ele_honed"])
    mid_ext = inv_b._extract_endgame_stage_kwargs(mid, suf_tier, mid_vcfg)
    mid_jws = [v7sim.deserialize_jewel(j) for j in mid.get("jewel_loadout", ())]
    mid_kw = {
        "weapon_base": mid_ext["weapon_base"],
        "weapon_style": mid_ext["weapon_style"],
        "amulet_anoint": mid.get("amulet_anoint"),
        "karui_lesson": mid.get("karui_lesson", "kaom"),
        "asc_overrides": mid.get("asc_overrides"),
        "use_solar_amulet": mid_ext["use_solar_amulet"],
        "amulet_mode": mid_ext["amulet_mode"],
        "extra_spirit_buff": mid_ext["extra_spirit_buff"],
        "herald_mode": mid_ext["herald_mode"],
        "use_wind_dancer": mid_ext["use_wind_dancer"],
        "use_ghost_dance": mid_ext["use_ghost_dance"],
        "clarity_tier": mid_ext["clarity_tier"],
        "precision_tier": mid_ext["precision_tier"],
        "use_her_decl": mid_ext["use_her_decl"],
        "use_cloak": mid_ext["use_cloak"],
        "utility_supports": mid_ext["utility_supports"],
        "sa_supports_override": mid_ext["sa_supports_override"],
        "rune_profile": mid_ext["rune_profile"],
        "utility_gem_lv_cap": mid_ext["utility_gem_lv_cap"],
        "ee_support_profile": mid.get("ee_support_profile"),
        "ee_quality": mid.get("ee_quality"),
        "use_lavianga": mid_ext["use_lavianga"],
        "use_mana_remnants": bool(mid_ext.get("use_mana_remnants", False)),
        "mana_remnants_supports": mid_ext.get("mana_remnants_supports"),
        "ascendancy": mid.get("ascendancy"),
        "asc_nodes_override": mid.get("asc_nodes"),
        "campaign_choices": mid.get("campaign_choices"),
        "use_despair": bool(mid.get("use_despair", False)),
        "itb_supports": mid.get("itb_supports"),
        "archon_supports": mid.get("archon_supports"),
        "travel_map": mid.get("travel_map"),
        "jewel_loadout": mid_jws,
        "enforce_pool_floor": False,
    }
    r_mid_bal = v7sim.eval_v7_build(
        mid["nodes"], mid["variant"], suf_tier, mid["supports"], detailed=True, gear_suffix_profile="balanced", **mid_kw
    )
    r_mid_hc = v7sim.eval_v7_build(
        mid["nodes"],
        mid["variant"],
        suf_tier,
        mid["supports"],
        detailed=True,
        gear_suffix_profile=mid_ext["gear_suffix_profile"],
        **mid_kw,
    )
    assert r_mid_bal is not None and r_mid_hc is not None
    assert r_mid_hc["defenses"]["pool"] >= v7sim.POOL_FLOORS[suf_tier]
    assert r_mid_hc["score"] > r_mid_bal["score"]
    assert r_mid_hc["offense"]["sustained_boss_dps"] > r_mid_bal["offense"]["sustained_boss_dps"] * 1.05

    # 9. Campaign usable gear matches STAGE_META[1..6][6] & dynamic campaign requirements
    c_reqs, c_gear = inv_b.compute_campaign_stage_reqs_and_gear()
    assert len(c_reqs) == 6 and c_gear[5][1] > 0 and c_gear[5][2] > 0
    assert inv_b.CAMPAIGN_XML_ACCESSORIES[5] and inv_b.CAMPAIGN_XML_ACCESSORIES[6]


def test_reproducibility_cli_replay_and_stage_prose_parity(monkeypatch):
    """Verify immutable deterministic seeds, full final-replay parity, CLI dispatch, and Wind Dancer / stage prose parity."""
    import inspect
    import xml.etree.ElementTree as ET

    from sebbuild_poe2 import cli as root_cli
    from sebbuild_poe2.core import paths as P
    from sebbuild_poe2.invoker import builder as inv_b
    from sebbuild_poe2.maa_sword import optimizer as maa_opt

    # 1. Immutable deterministic seed inputs: zero dependency on mutable `v8_2_nested` & exact budgets/zero bloat

    seed_src = inspect.getsource(opt._grow_sim_guided_seed_tree) + inspect.getsource(
        opt.build_deterministic_seed_inputs
    )
    assert "v8_2_nested" not in seed_src and "INVOKER_RESULTS_JSON" not in seed_src
    orig_pool = opt.build_candidate_pool
    with monkeypatch.context() as mc:
        mc.setattr(
            opt,
            "build_candidate_pool",
            lambda *a, **kw: orig_pool(*a, **{**kw, "max_hops": 16, "top_n": 25}),
        )
        mc.setattr(
            v7sim,
            "eval_v7_build",
            lambda nodes_arg, *_a, **_kw: {
                "score": float(sum(opt._NODE_TOTAL_WEIGHTS.get(n, 0.0) for n in nodes_arg)),
                "defenses": {"pool": 10000.0, "pob_default_total_ehp_est": 50000.0},
            },
        )
        tk_s, nodes_s, jws_s = opt._grow_sim_guided_seed_tree("early")
    assert tk_s == "early"
    assert len(nodes_s) == v7sim.STAGE_BUDGETS["early"]
    assert opt.audit_attribute_node_bloat(nodes_s) == ([], [], [])
    assert len(jws_s) == 3
    assert {j["socket_nid"] for j in jws_s} <= set(nodes_s)

    # 2. Unrelated sections in invoker_results.json preserved + FULL final travel-map replay parity (incl. bossing!)
    raw_all = json.loads(P.INVOKER_RESULTS_JSON.read_text())
    for preserved_key in ("v6_baseline", "v7_unbound_garb", "v8_1_shipped"):
        assert preserved_key in raw_all
    v8 = raw_all["v8_2_nested"]
    final_tmaps = inv_b.plan_10stage_travel_maps_for_results(v8)
    for st_i, tk in ((7, "early"), (8, "mid"), (9, "late"), (10, "chase")):
        rec = v8[tk]
        jws = [v7sim.deserialize_jewel(j) for j in rec["jewel_loadout"]]
        vcfg = v7sim.V7_VARIANTS.get(rec["variant"], v7sim.V7_VARIANTS["v8_ele_honed"])
        kw = inv_b._extract_endgame_stage_kwargs(rec, tk, vcfg)
        r_rep = v7sim.eval_v7_build(
            rec["jewel_base_nodes"],
            rec["variant"],
            tk,
            rec["supports"],
            detailed=True,
            lavianga_roll_pct=75.0,
            enforce_pool_floor=True,
            travel_map=final_tmaps[st_i],
            jewel_loadout=jws,
            disconnected_nodes=rec.get("disconnected_nodes", ()),
            amulet_anoint=rec.get("amulet_anoint"),
            karui_lesson=rec.get("karui_lesson", "kaom"),
            campaign_choices=kw.get("campaign_choices"),
            asc_overrides=rec.get("asc_overrides"),
            use_solar_amulet=kw["use_solar_amulet"],
            amulet_mode=kw["amulet_mode"],
            ee_support_profile=rec.get("ee_support_profile"),
            ee_quality=int(rec.get("ee_quality", 0)),
            weapon_base=kw["weapon_base"],
            oh_weapon_base=kw.get("oh_weapon_base"),
            weapon_style=kw["weapon_style"],
            extra_spirit_buff=kw["extra_spirit_buff"],
            gear_suffix_profile=kw["gear_suffix_profile"],
            rune_profile=kw["rune_profile"],
            mageblood_preset=kw["mageblood_preset"],
            herald_mode=kw["herald_mode"],
            use_wind_dancer=kw["use_wind_dancer"],
            use_ghost_dance=kw["use_ghost_dance"],
            clarity_tier=kw["clarity_tier"],
            precision_tier=kw["precision_tier"],
            use_her_decl=kw["use_her_decl"],
            use_cloak=kw["use_cloak"],
            sa_supports_override=kw["sa_supports_override"],
            utility_supports=kw["utility_supports"],
            special_variant=kw["special_variant"],
            special_variant_removed_affix_index=kw["special_variant_removed_affix_index"],
            use_lavianga=kw["use_lavianga"],
            utility_gem_lv_cap=kw["utility_gem_lv_cap"],
            clear_skill_mode=kw["clear_skill_mode"],
            bon_supports_override=kw["bon_supports_override"],
            bon_quality=kw["bon_quality"],
            wb_supports_override=kw.get("wb_supports_override"),
            hoc_supports_override=kw.get("hoc_supports_override"),
            use_volatile_shades=kw["use_volatile_shades"],
            use_frozen_spite=bool(kw.get("use_frozen_spite", False)),
            blink_support_mode=kw["blink_support_mode"],
            use_blink=bool(kw.get("use_blink", False)),
            blink_level=kw.get("blink_level"),
            blink_quality=int(kw.get("blink_quality", 20)),
            use_blasphemy_curse=bool(kw.get("use_blasphemy_curse", False)),
            blasphemy_curse=kw.get("blasphemy_curse"),
            blasphemy_quality=int(kw.get("blasphemy_quality", 20)),
            body_mode_override=kw.get("body_mode_override"),
            helm_mode_override=kw.get("helm_mode_override"),
            boots_mode=kw.get("boots_mode", "rare"),
            belt_mode=str(kw.get("belt_mode") or "default"),
            use_belmunds_bane=bool(kw.get("use_belmunds_bane", False)),
            meta_trigger_mode=kw.get("meta_trigger_mode", "none"),
            meta_comet_supports=kw.get("meta_comet_supports"),
            boss_skill_mode=str(kw.get("boss_skill_mode") or "shadow_assault"),
            use_wb_glory_battery=bool(kw.get("use_wb_glory_battery", False)),
            use_blade_vortex=bool(kw.get("use_blade_vortex", False)),
            use_hoc_decay_support=bool(kw.get("use_hoc_decay_support", True)),
            use_ethereal_knives=bool(kw.get("use_ethereal_knives", False)),
            use_shadow_extraction=bool(kw.get("use_shadow_extraction", False)),
            use_hollow_form=bool(kw.get("use_hollow_form", False)),
            use_rune_of_renown=kw.get("use_rune_of_renown"),
            use_despair=bool(kw.get("use_despair", False)),
            ring_original_sin=bool(kw.get("ring_original_sin", False)),
            belt_cowards_legacy=bool(kw.get("belt_cowards_legacy", False)),
            lucid_flame=str(kw.get("lucid_flame") or "purple"),
            threads_of_chaos=str(kw.get("threads_of_chaos") or "none"),
            itb_supports=kw.get("itb_supports"),
            archon_supports=kw.get("archon_supports"),
            use_withering_presence=bool(kw.get("use_withering_presence", False)),
            withering_presence_prolonged=bool(kw.get("withering_presence_prolonged", False)),
            use_mana_remnants=bool(kw.get("use_mana_remnants", False)),
            mana_remnants_supports=kw.get("mana_remnants_supports"),
            shroud_gem_lv_cap=kw.get("shroud_gem_lv_cap"),
            ws1_nodes=kw.get("ws1_nodes", ()),
            ws2_nodes=kw.get("ws2_nodes", ()),
        )
        assert r_rep is not None
        for fld in ("score", "offense", "defenses", "sustain", "bossing", "clearing", "conditional_uptimes", "attrs"):
            assert rec[fld] == json.loads(json.dumps(r_rep[fld])), f"Stale persisted field {fld!r} on {tk}!"

    # 3. CLI `sebbuild optimize` supports `invoker`, `maa`, and `all` with explicit `--write` and preserved defaults
    calls: list[tuple] = []
    monkeypatch.setattr(
        opt,
        "main",
        lambda *, max_workers=None, write_results=False: calls.append(("invoker", max_workers, write_results)),
    )
    monkeypatch.setattr(maa_opt, "main", lambda: calls.append(("maa",)))
    assert root_cli.main(["optimize", "invoker"]) == 0
    assert root_cli.main(["optimize", "invoker", "--write", "--workers", "4"]) == 0
    assert root_cli.main(["optimize", "all", "--write"]) == 0
    assert calls == [
        ("invoker", None, False),
        ("invoker", 4, True),
        ("invoker", None, True),
        ("maa",),
    ]

    # 4. Shared Wind Dancer Lv12 (82 Dex) cap across sim, validation, XML export, and all 10 .build files
    assert inv_b.WIND_DANCER_LEVEL_CAP == v7sim.WIND_DANCER_LEVEL_CAP == 12
    assert inv_b.WIND_DANCER_REQ_DEX == 82
    for st_cap in range(1, 11):
        assert inv_b.skill_level_cap(st_cap, "Wind Dancer") == inv_b.WIND_DANCER_LEVEL_CAP
    xml_root = ET.fromstring((P.INVOKER_POB_DIR / "invoker.xml").read_text())
    for gem in xml_root.findall(".//Gem[@nameSpec='Wind Dancer']"):
        assert int(gem.attrib["level"]) <= inv_b.WIND_DANCER_LEVEL_CAP

    for st in range(1, 11):
        fn = inv_b.STAGE_META[st][1]
        doc = json.loads((P.INVOKER_STAGES_DIR / fn).read_text())
        all_txt = doc["description"] + "\n" + "\n".join(sk["additional_text"] for sk in doc["skills"])
        assert "Wind Dancer Lv14" not in all_txt and "103 Dex" not in all_txt and "LV10-14" not in all_txt, (
            f"Stale Wind Dancer Lv14/103 text in {fn}"
        )
        if st == 7:
            assert "0 node removals" not in doc["description"]
        if st >= 8:
            tk = {8: "mid", 9: "late", 10: "chase"}[st]
            alloc_names = {v10.RAW_NODES[n].get("name", "") for n in v8[tk]["nodes"] if n in v10.RAW_NODES}
            has_cc = v8[tk].get("amulet_anoint") == "Celestial Concoction" or "Celestial Concoction" in alloc_names
            mana_flask = next(
                (
                    sl["additional_text"]
                    for sl in doc["inventory_slots"]
                    if "Lavianga's Spirits" in sl.get("additional_text", "")
                ),
                "",
            )
            if not has_cc:
                assert "Celestial Concoction" not in mana_flask, (
                    f"Stage {st} Mana Flask wrongly cites Celestial Concoction"
                )
            if st == 9 and "Chakra of Thought" not in alloc_names:
                assert "Chakra of Thought" not in all_txt, "Stage 9 prose wrongly cites unallocated Chakra of Thought"

    # 5. Attrition registered from GGPK (`Gems.lua:12542-12561`, `act_str.lua:1185-1230`: dual Str/Dex, 30 Spirit)
    from sebbuild_poe2.core import gem_meta as gm

    att_meta = gm.get_gem_meta("Attrition")
    assert att_meta.metadata_id == "Metadata/Items/Gem/SkillGemAttrition"
    assert att_meta.reservation_spirit == 30
    assert att_meta.attr_profile == (4, "dual", "dual", "none")
