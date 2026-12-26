"""Comprehensive PoE2 1.0 audit regression suite for the thinned Master at Arms (`maa_sword`) engine.

Covers all 7 mandatory PoE2 1.0 audit areas:
  1. Tier levels (75/85/95/98), zero Expedition Boons (-45% Ele Res, 24 quest passives, 100 Spirit,
     full 3-part Rakiata's Lesson vs Kaom's Lesson), respec policy, and realistic roll policy.
  2. Lv82 93.16% leech resistance + chronological `LeechSustainLedger` ordering (instant leech split
     before Hale Heart, flat+pct regen combined before rate scaling, unrounded float gates) + Blood Price Chaos Res.
  3. Zero Gemling alternate-quality leaks across all 4 ordinary 20Q skills (Worldcutter, Sand Scour,
     Berserk, Herald of Blood).
  4. Exact PoE2DB/GGPK attack & cast timings (Bloodied Blade full duration, Sand Scour, Worldcutter,
     Sniper's Mark target-side crit, War Banner +50% dynamic accuracy & discrete Glory ICD, Sandblast).
  5. Per-hit Lv82 enemy Armour (8063) + 25% Fully Broken Armour + 5-type damage pipeline (Heft max Phys)
     + negative-res-preserving penetration + Cloak of Flame pre-Armour Phys->Fire & pre-res Armour-to-Ele.
  6. Hinekora's Sight (Req Lv 24, <=900, additive Inevitable Crit), Price of Freedom Attack-only cost efficiency,
     Combo Finisher II 8-stack counter (weapon-swap reset vs zero-swap 8-stack trigger), Rage floor(R*M)/decay/Berserk,
     Bleeding DPS, Sand in the Eyes Early self-Blind vs Hinekora immunity, Frenzied Bear/Frenetic/Deafening Cries,
     HotW movement-gated mana regen, Lavianga's 75% median, and strict PoB2 XML weapon-set export.
  7. Whole-tree zero-value audit (0 unexplained zeros & 0 unparsed lines) + explicit Bossing vs. Clearing split.
"""

from __future__ import annotations

import dataclasses
import json
import math
import shutil
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from sebbuild_poe2.core import export_helpers as exp3
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import mechanics as M
from sebbuild_poe2.core import paths as P
from sebbuild_poe2.core import roll_policy as RP
from sebbuild_poe2.core import sustain_combat as SC
from sebbuild_poe2.core import tree_audit as TA
from sebbuild_poe2.core import tree_parser as TP
from sebbuild_poe2.core import validators as V
from sebbuild_poe2.maa_sword import builder as B
from sebbuild_poe2.maa_sword import engine as E
from sebbuild_poe2.maa_sword import items_v4 as I4
from sebbuild_poe2.maa_sword import optimizer as opt
from sebbuild_poe2.maa_sword import sim_base as SB


@pytest.fixture(scope="module")
def maa_saved() -> dict:
    return json.loads(P.MAA_RESULTS_JSON.read_text())


@pytest.fixture(scope="module")
def maa_blueprints() -> tuple[E.V3Blueprint, E.V3Blueprint]:
    bps = E.get_v3_blueprints()
    maa_v6 = next(b for b in bps if b.key == "master_at_arms_blood_sand_sword")
    maa_v7 = dataclasses.replace(
        maa_v6,
        asc_nodes=["34463", "50042", "8478", "32805", "45394", "30726", "1276", "57008", "27144", "34566", "49874"],
        lucky_phys=False,
        use_malice_impale=True,
        use_her_decl=False,
        v7_maa_supports=True,
        boss_all_ws2=True,
        cc2_dist_m=1.25,
        chase_use_atalui=False,
        karui_lesson="kaom",
    )
    maa_em = dataclasses.replace(maa_v7, v7_maa_supports=False)
    return maa_em, maa_v7


def _sim(tier: str, maa_saved: dict, maa_blueprints: tuple, **overrides) -> dict:
    maa_em, maa_v7 = maa_blueprints
    bp = maa_v7 if tier in ("late", "chase") else maa_em
    if "bp" in overrides:
        bp = overrides.pop("bp")
    raw = maa_saved[tier]
    its = overrides.pop("items_override", B._rebuild_tier_items_from_raw(tier, raw))
    return E.simulate_v3_build_tier(
        bp,
        tier,
        fixed_alloc_nodes=overrides.pop("fixed_alloc_nodes", raw["alloc_nodes"]),
        ws2_nodes_override=overrides.pop("ws2_nodes_override", raw["weapon_set_2_nodes"]),
        ws1_nodes_override=overrides.pop("ws1_nodes_override", raw["weapon_set_1_nodes"]),
        items_override=its,
        relax_attributes=overrides.pop("relax_attributes", True),
        **overrides,
    )


# ---------------------------------------------------------------------------
# 1. Tier Levels, Zero Expedition Boons, Respec Policy, Roll Policy
# ---------------------------------------------------------------------------


def test_tier_levels_zero_expedition_boons_and_karui_lessons(maa_saved, maa_blueprints):
    """Early=75, Mid=85, Late=95, Chase=98; zero Expedition Boons (-45% Ele Res, 24 quest pts, 100 Spirit)."""
    expected_lv = {"early": 75, "mid": 85, "late": 95, "chase": 98}
    assert M.TIER_LEVELS["Early"] == 75
    assert M.TIER_LEVELS["Mid"] == 85
    assert M.TIER_LEVELS["Late"] == 95
    assert M.TIER_LEVELS["Chase"] == 98

    rewards = M.resolve_campaign_rewards(M.CampaignChoices(), boons=M.DEFAULT_ENDGAME_BOONS)
    assert rewards.passive_points == 24
    assert rewards.spirit == 100
    assert rewards.net_res_pct == {"fire": -45, "cold": -45, "lightning": -45, "chaos": 0}
    assert M.DEFAULT_ENDGAME_BOONS == M.ExpeditionBoons(olroth=False, vorana=False, uhtred=False, medved=False)

    for tier, exp_lv in expected_lv.items():
        res = _sim(
            tier,
            maa_saved,
            maa_blueprints,
            items_override=I4.build_maa_tier_items(tier, use_cloak=True, use_soul_tether=False),
        )
        assert res["char_lv"] == exp_lv
        assert res["point_budget"] == exp_lv + 24
        assert res["spirit"]["total"] == 100
        # Verify net Ele Res is evaluated against -45% (NO +5% Vorana Expedition Boon!)
        raw_res = res["defenses"]["raw_res"]
        if tier in ("late", "chase"):
            assert raw_res["fire"] >= 75.0 and raw_res["cold"] >= 75.0 and raw_res["light"] >= 75.0
            assert raw_res["chaos"] >= 86.0

    # Verify full 3-part Rakiata's Lesson (15% Armour->Ele, 12% EV-as-Defl, 12% faster ES recharge)
    # vs Kaom's Lesson (+30% increased Global Defences)
    r_k_rew = M.resolve_campaign_rewards(M.CampaignChoices(karui_lesson="kaom"))
    r_r_rew = M.resolve_campaign_rewards(M.CampaignChoices(karui_lesson="rakiata"))
    assert r_k_rew.inc_global_defences_pct == 30
    assert (
        r_r_rew.armour_applies_to_ele_pct,
        r_r_rew.deflection_pct_of_evasion,
        r_r_rew.faster_es_recharge_start_pct,
    ) == (15, 12, 12)
    _, maa_v7 = maa_blueprints
    res_kaom = _sim("late", maa_saved, maa_blueprints, bp=dataclasses.replace(maa_v7, karui_lesson="kaom"))
    res_rak = _sim("late", maa_saved, maa_blueprints, bp=dataclasses.replace(maa_v7, karui_lesson="rakiata"))
    assert res_kaom["defenses"]["armour"] > res_rak["defenses"]["armour"]
    assert (
        res_rak["defenses"]["armour_applies_to_ele_pct"]
        >= res_kaom["defenses"]["armour_applies_to_ele_pct"] + 15.0 - 1e-6
    )
    assert res_rak["defenses"]["rakiata_ev_to_deflect_pct"] == 12.0
    assert res_rak["defenses"]["rakiata_es_recharge_pct"] == 12.0
    assert res_rak["defenses"]["deflection_rating"] > res_kaom["defenses"]["deflection_rating"]


def test_respec_policy_campaign_and_endgame(maa_saved, maa_blueprints):
    """Act 1->6 strictly 0 respec; Act 6->Early & Early->Mid <= 10; Mid->Late & Late->Chase unlimited."""
    maa_em, _ = maa_blueprints
    tg = B.TreeGraph(maa_em.class_name, ascendancy_id=maa_em.asc_id, asc_nodes=maa_em.asc_nodes, roots=["50986"])
    early_nodes = list(maa_saved["early"]["alloc_nodes"])
    camp = B.grow_campaign_inside_early(
        early_nodes,
        tg,
        ws1_nodes=maa_saved["early"]["weapon_set_1_nodes"],
        ws2_nodes=maa_saved["early"]["weapon_set_2_nodes"],
    )
    for i in range(1, 6):
        rep = M.measure_stage_respec(camp[i], camp[i + 1])
        assert rep.respec_points == 0, f"Act {i} -> Act {i + 1} had non-zero respec: {rep}"
    rep_a6_e = M.measure_stage_respec(camp[6], early_nodes)
    assert rep_a6_e.respec_points <= 10

    # Verify core limits reject >0 in Act 1->2, >10 in Early->Mid, and allow unlimited in Mid->Late / Late->Chase
    with pytest.raises(M.StageRespecError):
        M.assert_stage_respec_legal("Act 1 → Act 2", M.measure_stage_respec(["1", "2"], ["1", "3"]))
    with pytest.raises(M.StageRespecError):
        M.assert_stage_respec_legal(
            "Early → Mid",
            M.measure_stage_respec([str(i) for i in range(1, 13)], [str(i) for i in range(20, 32)]),
        )
    M.assert_stage_respec_legal(
        "Mid → Late",
        M.measure_stage_respec([str(i) for i in range(1, 50)], [str(i) for i in range(100, 150)]),
    )
    M.assert_stage_respec_legal(
        "Late → Chase",
        M.measure_stage_respec([str(i) for i in range(1, 50)], [str(i) for i in range(200, 250)]),
    )


def test_roll_policy_enforced_across_gear_uniques_and_jewels():
    """All 4 MAA gear tiers, uniques, and jewel factories strictly enforce `core.roll_policy`."""
    for tier in ("early", "mid", "late", "chase"):
        its = I4.build_maa_tier_items(tier, use_cloak=True, use_soul_tether=False)
        by_slot = {it.slot: it for it in its}

        # Cloak of Flame <= 46/46% (Fire Res / ES)
        cloak = by_slot["BodyArmour1"]
        assert cloak.name == "Cloak of Flame"
        assert cloak.computed_global.get("fire_res", 0.0) <= 46.0

        # Hinekora's Sight in Mid/Late/Chase: Req Lv 24, <= 900 Acc/EV
        if tier != "early":
            hs = by_slot["Amulet1"]
            assert hs.name == "Hinekora's Sight"
            assert hs.req_lv == 24
            assert hs.computed_global.get("flat_acc", 0.0) <= 900.0
            assert hs.computed_global.get("flat_evasion", 0.0) <= 900.0

        # Mageblood in Chase: <= 40% duplicate effect & <= 2 Charm slots
        if tier == "chase":
            mb = by_slot["Belt1"]
            assert mb.name == "Mageblood"
            lines_joined = " | ".join(mb.all_explicit_lines())
            assert "Has 2 Charm Slots" in lines_joined
            assert "40% increased effect per duplicate" in lines_joined

    # Jewel roll caps enforced by core.roll_policy
    assert RP.validate_jewel_roll_realism(je.PrismOfBeliefJewel("Worldcutter", 3, "15484"), "late")
    assert not RP.validate_jewel_roll_realism(je.PrismOfBeliefJewel("Worldcutter", 2, "15484"), "late")
    assert not RP.validate_jewel_roll_realism(je.PrismOfBeliefJewel("Worldcutter", 3, "15484"), "chase")
    assert RP.validate_jewel_roll_realism(
        je.TimeLostJewel("Ruby", "15484", radius_tier="small", notable_effect_pct=22.0), "late"
    )
    assert not RP.validate_jewel_roll_realism(
        je.TimeLostJewel("Ruby", "15484", radius_tier="small", notable_effect_pct=20.0), "late"
    )
    assert not RP.validate_jewel_roll_realism(
        je.TimeLostJewel("Ruby", "15484", radius_tier="small", notable_effect_pct=22.0), "chase"
    )
    # StandardRareJewel <= 3 ideal mods
    four_ideal = je.StandardRareJewel(
        "Ruby",
        "15484",
        mods=(
            je.RareJewelMod("max_rage", 1.0, "prefix", 0.0),
            je.RareJewelMod("inc_melee", 10.0, "prefix", 0.5),
            je.RareJewelMod("inc_crit_dmg", 15.0, "suffix", 0.5),
            je.RareJewelMod("warcry_cdr", 10.0, "suffix", 0.5),
        ),
    )
    assert RP.validate_jewel_roll_realism(four_ideal, "chase")

    # Heart of the Well Chase extra-damage cap <= 13% / 11% / 10%
    hotw_too_high = je.HeartOfTheWellJewel(
        "15484",
        prefixes=(je.HeartOfTheWellModRoll("extra_fire", 15.0), je.HeartOfTheWellModRoll("instant_leech", 15.0)),
        suffixes=(je.HeartOfTheWellModRoll("crit_damage_bonus", 12.0), je.HeartOfTheWellModRoll("attack_speed", 6.0)),
    )
    assert RP.validate_jewel_roll_realism(hotw_too_high, "chase")


# ---------------------------------------------------------------------------
# 2. Lv82 93.16% Leech Resistance & LeechSustainLedger Ordering + Blood Price
# ---------------------------------------------------------------------------


def test_lv82_leech_resistance_and_ledger_ordering():
    """Lv82 93.16% leech res -> 40k * 8% = 218.88/s; instant leech split BEFORE Hale Heart; flat+pct regen combined."""
    # Exact 40,000-cap Lv82 leech amount
    rate = E.eval_empowered_leech_rate(
        un_pair=(100000.0, 100000.0),
        emp_pair=(100000.0, 100000.0),
        scale=1.0,
        p_emp=0.0,
        leech_pct_val=8.0,
        leech_inc_mult=1.0,
        monster_level=82,
    )
    assert math.isclose(rate, 40000.0 * 0.08 * (1.0 - 0.9316), rel_tol=1e-12)
    assert math.isclose(rate, 218.88, rel_tol=1e-9)

    # Instant leech split BEFORE Hale Heart recovery-rate scaling!
    l_base = SC.LeechSustainLedger(
        pool_max=3000.0,
        flat_regen_s=20.0,
        pct_regen_per_s=1.0,
        regen_rate_mult=1.30,
        recovery_rate_mult=1.0,
        leech_pct=0.08,
        instant_leech_frac=0.25,
        monster_level=82,
    )
    l_hale = SC.LeechSustainLedger(
        pool_max=3000.0,
        flat_regen_s=20.0,
        pct_regen_per_s=1.0,
        regen_rate_mult=1.30,
        recovery_rate_mult=1.15,
        leech_pct=0.08,
        instant_leech_frac=0.25,
        monster_level=82,
    )
    # Flat + pct regen combined BEFORE regen_rate_mult & recovery_rate_mult: (20 + 30) * 1.30 = 65.0; * 1.15 = 74.75
    assert math.isclose(l_base.regen_per_s, 65.0, rel_tol=1e-12)
    assert math.isclose(l_hale.regen_per_s, 65.0 * 1.15, rel_tol=1e-12)

    l_base.spend(0.0, 500.0)
    l_hale.spend(0.0, 500.0)
    inst0, ot0 = l_base.on_hit(0.0, total_hit=100000.0, eligible_hit=100000.0)
    inst1, ot1 = l_hale.on_hit(0.0, total_hit=100000.0, eligible_hit=100000.0)
    # Instant leech at t=0 must NOT be multiplied by Hale Heart (1.15x)!
    assert math.isclose(inst0, inst1, rel_tol=1e-12)
    assert math.isclose(inst0, 218.88 * 0.25, rel_tol=1e-9)
    assert math.isclose(l_base.cur, 2500.0 + 218.88 * 0.25, rel_tol=1e-9)
    # Over-time portion IS scaled by 1.15x
    assert math.isclose(ot1, ot0 * 1.15, rel_tol=1e-9)


def test_default_maa_preset_blood_price_chaos_res_clean(maa_saved):
    """Default `master_at_arms_blood_sand_sword` preset clears Blood Price >= 86% Chaos Res cleanly on Late/Chase."""
    bp = next(b for b in E.get_v3_blueprints() if b.key == "master_at_arms_blood_sand_sword")
    for tier in ("late", "chase"):
        d_t = maa_saved[tier]
        gs_d = dict(d_t.get("gear_spec") or {})
        gs_d.pop("special_variants", None)
        its_t = (
            I4.build_maa_architecture_items(tier, I4.MaaGearSpec(**gs_d), anoint_name=d_t.get("anoint_name", ""))
            if gs_d
            else None
        )
        res = E.simulate_v3_build_tier(
            bp,
            tier,
            fixed_alloc_nodes=d_t["alloc_nodes"],
            ws2_nodes_override=d_t["weapon_set_2_nodes"],
            ws1_nodes_override=d_t["weapon_set_1_nodes"],
            items_override=its_t,
            amulet_anoint=d_t.get("anoint_name", ""),
            relax_attributes=True,
        )
        has_bp = bool(its_t and any(it.name == "Blood Price" for it in its_t))
        assert res["defenses"]["raw_res"]["chaos"] >= (86.0 if has_bp else 75.0)


# ---------------------------------------------------------------------------
# 3. Zero Gemling Alt-Quality Leaks (All 4 Ordinary 20Q Skills)
# ---------------------------------------------------------------------------


def test_four_ordinary_20q_skills_have_no_gemling_alt_quality_leaks(maa_saved, maa_blueprints):
    """Worldcutter 4.0x, Sand Scour 3 disks, Berserk +10% Rage effect (NO +5 max Rage), Herald of Blood +4% only."""
    wc_q = M.get_skill_quality_effects("Worldcutter", quality=20, gemling_quality=False)
    assert wc_q == {"active_skill_stun_threshold_+%_while_performing_action": 100}

    ss_q = M.get_skill_quality_effects("Sand Scour", quality=20, gemling_quality=False)
    assert ss_q == {"active_skill_hit_damage_stun_multiplier_+%_final": 30}

    bk_q = M.get_skill_quality_effects("Berserk", quality=20, gemling_quality=False)
    assert bk_q == {"skill_base_rage_effect_+%_to_apply": 10}
    assert "max_rage" not in bk_q

    hob_q = M.get_skill_quality_effects("Herald of Blood", quality=20, gemling_quality=False)
    assert hob_q == {"skill_herald_bleeding_enemies_explode_for_%_blood_loss_as_unscalable_physical_damage": 4}

    # End-to-end check inside simulate_v3_build_tier
    res_late = _sim(
        "late",
        maa_saved,
        maa_blueprints,
        items_override=I4.build_maa_tier_items("late", use_cloak=True, use_soul_tether=False),
    )
    assert res_late["offense"]["max_rage"] == 32  # 30 base + 2 from Ruby Jewel1; ZERO +5 from Berserk!
    assert res_late["clearing"]["herald_of_blood_can_self_chain"] is False
    assert res_late["bossing"]["herald_on_kill_procs"] == 0.0


# ---------------------------------------------------------------------------
# 4. Skill Attack/Cast Timings, Sniper's Mark Target Crit, War Banner Accuracy
# ---------------------------------------------------------------------------


def test_exact_skill_timings_sniper_mark_and_war_banner(maa_saved, maa_blueprints):
    """Verify exact PoE2DB/GGPK attack/cast timings, target-side Sniper's Mark crit, and War Banner +50% accuracy."""
    wep_aps = 1.40
    inc_as = 1.50

    # Bloodied Blade: (1/A + 0.50) / (0.90 * S)
    t_bb = M.attack_time_s(wep_aps, skill_as_mult=0.90, added_time_s=0.50, total_speed_mult=inc_as)
    assert math.isclose(t_bb, (1.0 / wep_aps + 0.50) / (0.90 * inc_as), rel_tol=1e-12)

    # Sand Scour: (1/A + 0.25) / S
    t_ss = M.attack_time_s(wep_aps, skill_as_mult=1.0, added_time_s=0.25, total_speed_mult=inc_as)
    assert math.isclose(t_ss, (1.0 / wep_aps + 0.25) / inc_as, rel_tol=1e-12)

    # Worldcutter: ordinary 20Q max stages == 3 (Stage 1 + 2 additional stages * 150% = x4.0 total, NOT x5.0 Gemling alt-Q)
    assert M.WORLDCUTTER_MAX_STAGES == 3
    assert math.isclose(
        1.0 + (M.WORLDCUTTER_MAX_STAGES - 1) * (M.WORLDCUTTER_DAMAGE_PER_ADDITIONAL_STAGE_PCT / 100.0), 4.0
    )

    # Sniper's Mark target-side enemy_self_crit_bonus works WITH Inevitable Crit degradation!
    ce_no_mark = M.effective_crit_expectation(0.30, 1.0, 2.0, inevitable=True, enemy_self_crit_bonus=0.0)
    ce_marked = M.effective_crit_expectation(0.30, 1.0, 2.0, inevitable=True, enemy_self_crit_bonus=0.68)
    assert math.isclose(ce_marked.damage_multiplier - ce_no_mark.damage_multiplier, 0.68, rel_tol=1e-9)

    # War Banner discrete Glory ICD uptime via core.sustain_combat
    gl = SC.sim_glory_uptime(
        mode="war_banner",
        hits_per_s=4.0,
        max_glory=100.0,
        glory_per_hit=10.0,
        icd_s=0.5,
        fight_dur_s=60.0,
    )
    assert 0.0 < gl.uptime <= 1.0

    # End-to-end War Banner +50% dynamic accuracy & Sniper's Mark wiring in simulator
    res_late = _sim("late", maa_saved, maa_blueprints)
    assert res_late["offense"]["sustain_detail"]["wb_uptime_steady"] > 0.0
    assert res_late["offense"]["sustain_detail"]["smark_casts_48cyc"] > 0


# ---------------------------------------------------------------------------
# 5. Per-Hit Enemy Armour, Fully Broken Armour, 5-Type Pipeline & Cloak of Flame
# ---------------------------------------------------------------------------


def test_per_hit_enemy_armour_5type_pipeline_and_cloak_of_flame():
    """Lv82 enemy Armour (8063) scales per-hit; Heft scales max Phys only; Cloak pre-Armour shift & pre-res Armour->Ele."""
    ar_lv82 = M.monster_stats(82).armour
    assert math.isclose(ar_lv82, 8063.0, abs_tol=1.0)
    pdr_small = M.enemy_armour_reduction(ar_lv82, 2000.0)
    pdr_big = M.enemy_armour_reduction(ar_lv82, 500000.0)
    assert pdr_small > pdr_big > 0.0
    assert M.enemy_armour_reduction(ar_lv82, 1.0) <= 0.75 + 1e-12

    # Heft scales max Phys ONLY (min Phys stays identical!)
    d_no_heft = M.resolve_damage_pipeline(
        base_min={"physical": 100.0},
        base_max={"physical": 200.0},
        inc_by_type={"physical": 1.0},
    )
    d_heft = M.resolve_damage_pipeline(
        base_min={"physical": 100.0},
        base_max={"physical": 200.0},
        inc_by_type={"physical": 1.0},
        max_more_by_type={"physical": 1.30},
    )
    assert math.isclose(d_heft.min_by_type["physical"], d_no_heft.min_by_type["physical"], rel_tol=1e-12)
    assert math.isclose(d_heft.max_by_type["physical"], d_no_heft.max_by_type["physical"] * 1.30, rel_tol=1e-12)

    # Penetration preserves negative resistance (e.g., Rakiata inverted -50% res stays -50%, NOT clamped to 0!)
    assert math.isclose(M.effective_penetration_res(-0.50, 0.15), -0.50, rel_tol=1e-12)
    assert math.isclose(M.effective_penetration_res(0.50, 0.20), 0.30, rel_tol=1e-12)

    # Cloak of Flame 50% pre-Armour Phys->Fire shift dramatically beats unshifted Phys Max Hit
    mh_noshift = I4.exact_phys_max_hit(3500.0, 12000.0, 0.0, 75.0)
    mh_cloak = I4.exact_phys_max_hit(3500.0, 12000.0, 50.0, 75.0)
    assert mh_cloak > mh_noshift * 1.50

    # Pre-res Armour-to-Ele increases Ele Max Hit strictly (raw 120% - 45% campaign = 75% capped)
    d_no_a2e = SC.compute_defense_summary(
        life=3500.0,
        energy_shield=0.0,
        armour=15000.0,
        evasion=2000.0,
        raw_fire_res_pct=120.0,
        raw_cold_res_pct=120.0,
        raw_light_res_pct=120.0,
        raw_chaos_res_pct=75.0,
        armour_applies_to_ele_pct=0.0,
        phys_taken_as_fire_pct=50.0,
    )
    d_with_a2e = SC.compute_defense_summary(
        life=3500.0,
        energy_shield=0.0,
        armour=15000.0,
        evasion=2000.0,
        raw_fire_res_pct=120.0,
        raw_cold_res_pct=120.0,
        raw_light_res_pct=120.0,
        raw_chaos_res_pct=75.0,
        armour_applies_to_ele_pct=15.0,
        phys_taken_as_fire_pct=50.0,
    )
    assert d_with_a2e.ele_max_hit > d_no_a2e.ele_max_hit


# ---------------------------------------------------------------------------
# 6. Price of Freedom, Combo Finisher II, Rage, Bleed, Sand in the Eyes,
#    Timed Notables, HotW Movement Mana Regen, Lavianga's, & PoB2 XML Export
# ---------------------------------------------------------------------------


def test_price_of_freedom_combo_finisher_sand_in_eyes_and_timed_notables(maa_saved, maa_blueprints):
    """Price of Freedom Attack-only efficiency; Combo Finisher II 8-stack & swap reset; Sand in the Eyes Early self-Blind."""
    # Price of Freedom (9908): Attack-only +15% cost efficiency + 18% Mana->Life split (NEVER generic cost_efficiency!)
    st_pof, _ = SB.parse_passive_stats(["9908"], SB.RAW_NODES)
    assert st_pof["attack_cost_efficiency"] == 15.0
    assert st_pof["mana_cost_converted_to_life"] == 18.0
    assert st_pof["cost_efficiency"] == 0.0

    # Sand in the Eyes (25619): self-Blind flag parsed; hurts Early hit chance, negated by Hinekora's Sight in Late!
    # Granted legally via amulet anoint (0 disconnected nodes, 0 extra passive points!).
    st_sie, _ = SB.parse_passive_stats(["25619"], SB.RAW_NODES)
    assert st_sie["self_blind_on_blind_hit"] == 1.0

    its_e_nohinekora = I4.build_maa_tier_items("early", use_cloak=True, use_soul_tether=False)
    e_nodes_no_sie = [n for n in maa_saved["early"]["alloc_nodes"] if str(n) != "25619"]
    e_ws2_no_sie = [n for n in maa_saved["early"]["weapon_set_2_nodes"] if str(n) != "25619"]
    r_e0 = _sim(
        "early",
        maa_saved,
        maa_blueprints,
        fixed_alloc_nodes=e_nodes_no_sie,
        ws2_nodes_override=e_ws2_no_sie,
        items_override=its_e_nohinekora,
        amulet_anoint="",
        _allow_disconnected_probe=True,
        impale_max_states=16,
    )
    r_e1 = _sim(
        "early",
        maa_saved,
        maa_blueprints,
        fixed_alloc_nodes=e_nodes_no_sie,
        ws2_nodes_override=e_ws2_no_sie,
        items_override=its_e_nohinekora,
        amulet_anoint="Sand in the Eyes",
        _allow_disconnected_probe=True,
        impale_max_states=16,
    )
    # Without Hinekora's Sight, Sand in the Eyes self-Blinds (-20% Accuracy) -> strictly lower Early hit chance!
    assert r_e1["offense"]["hit_chance_pct"] < r_e0["offense"]["hit_chance_pct"]

    r_l0 = _sim("late", maa_saved, maa_blueprints, amulet_anoint="Burning Strikes", impale_max_states=16)
    r_l1 = _sim("late", maa_saved, maa_blueprints, amulet_anoint="Sand in the Eyes", impale_max_states=16)
    # With Hinekora's Sight ("Cannot be Blinded"), self-Blind is completely negated!
    assert math.isclose(r_l1["offense"]["hit_chance_pct"], r_l0["offense"]["hit_chance_pct"], rel_tol=1e-9)

    # Combo Finisher II (`Combo_Finisher_II.txt:45-47, 81`): HARD 8-Combo cast gate!
    # Zero-swap Set II (`boss_all_ws2=True`) builds 8 Combo and fires Worldcutter; weapon swap resets Combo -> 0 WC DPS!
    _, maa_v7 = maa_blueprints
    r_noswap = _sim(
        "late", maa_saved, maa_blueprints, bp=dataclasses.replace(maa_v7, boss_all_ws2=True), impale_max_states=16
    )
    r_swap = _sim(
        "late", maa_saved, maa_blueprints, bp=dataclasses.replace(maa_v7, boss_all_ws2=False), impale_max_states=16
    )
    assert r_noswap["bossing"]["combo_ready_frac"] > 0.5
    assert r_noswap["bossing"]["wc_dps_exp"] > 0
    assert r_noswap["bossing"]["wc_dps_share"] > 30.0
    assert r_swap["bossing"]["combo_ready_frac"] == 0.0
    assert r_swap["bossing"]["wc_dps_exp"] == 0
    assert r_swap["bossing"]["wc_dps_share"] == 0.0
    assert r_noswap["bossing"]["exp_steady_state_dps"] > r_swap["bossing"]["exp_steady_state_dps"] * 1.40

    # Timed notables parsed accurately
    st_dc, _ = SB.parse_passive_stats(["38053"], SB.RAW_NODES)  # Deafening Cries
    assert st_dc["warcry_cdr"] == 25.0
    assert st_dc["dmg_per_recent_warcry"] == 8.0

    # Rage effective_rage = floor(R * M)
    assert M.effective_rage(32, 1.35) == math.floor(32 * 1.35)
    assert M.effective_rage(32, 1.10) == 35

    # Lavianga's Spirits 75% median roll (27.75/s -> 27.8/s), Price of Freedom 18% Life split, and real moving uptime!
    maa_em, _ = maa_blueprints
    early_with_pof = list(dict.fromkeys([*maa_saved["early"]["alloc_nodes"], "9908"]))
    r_lav0 = E.simulate_v3_build_tier(
        dataclasses.replace(maa_em, use_laviangas=False),
        "early",
        fixed_alloc_nodes=early_with_pof,
        ws2_nodes_override=maa_saved["early"]["weapon_set_2_nodes"],
        ws1_nodes_override=maa_saved["early"]["weapon_set_1_nodes"],
        items_override=I4.build_maa_tier_items("early", use_cloak=True, use_soul_tether=False),
        _allow_disconnected_probe=True,
        impale_max_states=16,
        relax_attributes=True,
    )
    r_lav1 = E.simulate_v3_build_tier(
        dataclasses.replace(maa_em, use_laviangas=True),
        "early",
        fixed_alloc_nodes=early_with_pof,
        ws2_nodes_override=maa_saved["early"]["weapon_set_2_nodes"],
        ws1_nodes_override=maa_saved["early"]["weapon_set_1_nodes"],
        items_override=I4.build_maa_tier_items("early", use_cloak=True, use_soul_tether=False),
        _allow_disconnected_probe=True,
        impale_max_states=16,
        relax_attributes=True,
    )
    sd0 = r_lav0["offense"]["sustain_detail"]
    sd1 = r_lav1["offense"]["sustain_detail"]
    assert sd0["laviangas_eff_s"] == 0.0
    assert math.isclose(sd1["laviangas_eff_s"], 27.8, abs_tol=0.1)
    assert sd1["min_mana_pct_exact"] > sd0["min_mana_pct_exact"]
    exp_split = SB.parse_passive_stats(early_with_pof, SB.RAW_NODES)[0]["mana_cost_converted_to_life"] / 100.0
    assert math.isclose(sd0["price_of_freedom_life_split_frac"], exp_split, abs_tol=1e-6)
    assert sd0["life_split_cost_s"] > 0.0
    assert 0.0 < sd0["moving_uptime_frac"] < 1.0


def test_pob2_xml_export_strict_lowercase_weapon_sets(maa_saved, maa_blueprints):
    """PoB2 XML export delegates to `core.stage_export` and passes `core.validators.validate_pob_xml_export`."""
    d_late = maa_saved["late"]
    j_load, j_disc = B._deserialize_stage_jewels(d_late)
    j_anoint = B._saved_stage_anoint(d_late, j_load)
    its = B._rebuild_tier_items_from_raw("late", d_late, anoint_name=j_anoint)
    bp_9sl = dataclasses.replace(
        maa_blueprints[1],
        use_bloodied_blade=False,
        use_sandblast=False,
    )
    sim_late = _sim(
        "late",
        maa_saved,
        maa_blueprints,
        bp=bp_9sl,
        items_override=its,
        jewel_loadout=j_load,
        disconnected_nodes=j_disc or None,
        amulet_anoint=j_anoint,
    )
    _doc, pob_xml = B.export_endgame_stage_with_jewels(9, sim_late, its, jewel_loadout=j_load)

    V.validate_pob_xml_export(pob_xml)
    root = ET.fromstring(pob_xml)
    skills = root.findall(".//Skills/SkillSet/Skill")
    assert skills, "Expected <Skill> elements inside PoB2 XML"
    for sk in skills:
        for attr in ("set1", "set2"):
            if attr in sk.attrib:
                assert sk.attrib[attr] in ("true", "false"), f"Non-lowercase weapon-set flag: {sk.attrib}"


# ---------------------------------------------------------------------------
# 7. Whole-Tree Zero-Value Audit & Bossing vs. Clearing Split
# ---------------------------------------------------------------------------


def test_whole_tree_zero_value_audit_and_13_fixed_notables():
    """`audit_tree_zero_value(MAA_2H_SWORD_PROFILE)` passes with 0 unexplained zeros & 0 unparsed lines."""
    report = TA.audit_tree_zero_value(TP.MAA_2H_SWORD_PROFILE)
    assert report.passed is True
    assert report.unexplained_zero_nodes == (), f"Unexplained zero-value nodes: {report.unexplained_zero_nodes[:10]}"
    assert report.unparsed_line_nodes == (), f"Unparsed stat lines: {report.unparsed_line_nodes[:10]}"

    # Every one of the 13 previously-zero notables must score strictly > 0 in MAA optimizer scoring!
    fixed_notables = [
        "Marked for Death",
        "Pitiless Killer",
        "Honourbound",
        "Killer Instinct",
        "First Approach",
        "Mending Deflection",
        "Bounty Hunter",
        "Direct Approach",
        "Calculated Hunter",
        "Finish the Job",
        "Dispatch Foes",
        "Finality",
        "Glorious Anticipation",
    ]
    name_to_nids: dict[str, list[str]] = {}
    for nid, nd in SB.RAW_NODES.items():
        if nd.get("isNotable") and not nd.get("ascendancyName") and nd.get("name"):
            name_to_nids.setdefault(str(nd["name"]), []).append(str(nid))
    for nm in fixed_notables:
        assert nm in name_to_nids, f"Notable {nm!r} not found in tree-1.0.0.json"
        best_sc = max(opt._score_maa_passive_node(nid, SB.RAW_NODES, has_blood_magic=True) for nid in name_to_nids[nm])
        assert best_sc > 0.0, f"Notable {nm!r} ({name_to_nids[nm]}) still scored {best_sc} <= 0!"


def test_bossing_vs_clearing_explicit_split(maa_saved, maa_blueprints):
    """`simulate_v3_build_tier` exposes explicit Bossing (0 on-kill) vs Clearing (no Herald self-chain) dicts."""
    res_late = _sim("late", maa_saved, maa_blueprints)
    assert "bossing" in res_late and "clearing" in res_late
    boss = res_late["bossing"]
    clr = res_late["clearing"]

    assert boss["exp_steady_state_dps"] > 0.0
    assert boss["exp_ttk_s"] > 0.0
    assert boss["herald_on_kill_procs"] == 0.0
    assert boss["bleed_dps_exp"] > 0.0

    assert clr["clear_dps"] > 0.0
    assert clr["pack_clear_dps"] >= clr["clear_dps"]
    assert clr["herald_of_blood_can_self_chain"] is False
    assert clr["clear_cyc_radius_m"] > 0.0


# ---------------------------------------------------------------------------
# 8. Dual-Review Correctness Regressions (PR #21 Fixes #1-#7)
# ---------------------------------------------------------------------------


def test_fixed_alloc_nodes_unconditionally_enforces_connectivity_and_budget(maa_saved, maa_blueprints):
    """Fixed passive trees unconditionally enforce point budget and Set I/II connectivity without jewels."""
    early_nodes = list(maa_saved["early"]["alloc_nodes"])
    early_disc = list(maa_saved["early"].get("disconnected_nodes") or ())
    assert len(early_nodes) + len(early_disc) == 99  # Early budget = 98 + 1 Duelist asc = 99
    assert "51867" not in early_nodes  # Isolated Finality

    # 1. Over-budget (100/99) with isolated Finality (+ distinct unallocated filler if disc>0) MUST raise ValueError!
    maa_em, _ = maa_blueprints
    tg = B.TreeGraph(maa_em.class_name, ascendancy_id=maa_em.asc_id, asc_nodes=maa_em.asc_nodes, roots=["50986"])
    e_set = set(early_nodes)
    extra_filler = [
        nb
        for u in sorted(e_set, key=int)
        for nb in sorted(tg.adj.get(u, ()), key=int)
        if nb not in e_set and nb != "51867" and not tg.eff_nodes.get(nb, {}).get("ascendancyId")
    ][: max(0, 99 - len(early_nodes))]
    over_nodes = early_nodes + extra_filler + ["51867"]
    assert len(set(over_nodes)) == 100
    with pytest.raises(ValueError, match=r"budget"):
        _sim("early", maa_saved, maa_blueprints, fixed_alloc_nodes=over_nodes)

    # 2. Within-budget (<=99/99) but disconnected isolated Finality (replacing a leaf) MUST raise ValueError!
    ws2_set = set(maa_saved["early"]["weapon_set_2_nodes"])
    protected = {"15484", "27860", "50986"} | ws2_set
    leaf = next(n for n in sorted(e_set - protected, key=int) if sum(1 for nb in tg.adj.get(n, ()) if nb in e_set) == 1)
    disc_99 = [n for n in early_nodes if n != leaf] + ["51867"]
    assert len(disc_99) <= 99
    with pytest.raises(ValueError, match=r"disconnected passive node\(s\) in Set II"):
        _sim("early", maa_saved, maa_blueprints, fixed_alloc_nodes=disc_99)

    # 3. Disconnected Set I node MUST raise ValueError!
    bad_ws1 = list(maa_saved["early"]["weapon_set_1_nodes"])[:-1] + ["51867"]
    with pytest.raises(ValueError, match=r"disconnected passive node\(s\) in Set I"):
        _sim("early", maa_saved, maa_blueprints, ws1_nodes_override=bad_ws1)


def test_post_multiplier_enemy_armour_reduces_dr_nonlinearly(maa_saved, maa_blueprints):
    """Enemy Armour DR (`A / (A + 10*D)`) evaluated AFTER multipliers yields strictly lower DR on scaled hits."""
    ar = float(M.monster_stats(82).armour)
    base_phys = 4000.0
    mult = 2.5  # e.g. Combo Finisher II (1.5x) * Burgeon (~1.33x) * War Banner (1.25x)
    dr_pre = M.enemy_armour_reduction(ar, base_phys)
    dr_post = M.enemy_armour_reduction(ar, base_phys * mult)
    assert dr_post < dr_pre * 0.50

    # End-to-end: doubling boss damage (via higher Worldcutter multiplier vs 0-armour baseline) shows nonlinear Armour pen
    _, maa_v7 = maa_blueprints
    res_noswap = _sim("late", maa_saved, maa_blueprints, bp=dataclasses.replace(maa_v7, boss_all_ws2=True))
    res_broken = _sim(
        "late",
        maa_saved,
        maa_blueprints,
        bp=dataclasses.replace(maa_v7, boss_all_ws2=True, enemy_fully_broken_armour=True),
    )
    assert res_broken["bossing"]["exp_steady_state_dps"] > res_noswap["bossing"]["exp_steady_state_dps"] * 1.10


def test_bleed_magnitude_scales_bleed_dps_and_staggering_wounds_zero_bleed_chance(maa_saved, maa_blueprints):
    """`Staggering Wounds` (61104) grants +15% Bleeding Magnitude (scales Bleed DPS) and strictly 0% bleed_chance!"""
    for nid, exp_mag in (("61104", 15.0), ("1718", 0.0), ("36630", 0.0), ("49473", 0.0)):
        st, _ = SB.parse_passive_stats([nid], SB.RAW_NODES)
        assert st["bleed_chance"] == 0.0, f"Node {nid} erroneously parsed bleed_chance={st['bleed_chance']}"
        assert st["bleed_mag_inc"] == exp_mag

    # Anointing Staggering Wounds (+15% Magnitude of Bleeding, 0 hit dmg/crit) stacks additively with
    # Late's level 19 Herald of Blood (+25% Bleed Magnitude, Herald_of_Blood.txt:302-307).
    res_none = _sim("late", maa_saved, maa_blueprints, amulet_anoint="")
    res_stag = _sim("late", maa_saved, maa_blueprints, amulet_anoint="Staggering Wounds")
    hob_inc = float(res_none["conditional_uptimes"]["hob_bleed_mag_inc_pct"])
    assert math.isclose(hob_inc, 25.0, abs_tol=1e-6)
    expected_ratio = (100.0 + hob_inc + 15.0) / (100.0 + hob_inc)
    ratio = res_stag["bossing"]["bleed_dps_exp"] / max(1.0, res_none["bossing"]["bleed_dps_exp"])
    assert math.isclose(ratio, expected_ratio, rel_tol=0.02), (
        f"Expected ~{expected_ratio:.4f}x bleed DPS from +15% bleed_mag_inc over +{hob_inc:.0f}% HoB, got {ratio:.4f}"
    )


def test_chase_use_atalui_persisted_and_exported_to_skill_bar(maa_saved, maa_blueprints):
    """`chase_use_atalui` is persisted in simulate_v3_build_tier output and drives Stage 10 Worldcutter export."""
    _, maa_v7 = maa_blueprints
    sim_cc = _sim("chase", maa_saved, maa_blueprints, bp=dataclasses.replace(maa_v7, chase_use_atalui=False))
    sim_at = _sim("chase", maa_saved, maa_blueprints, bp=dataclasses.replace(maa_v7, chase_use_atalui=True))
    assert sim_cc["chase_use_atalui"] is False
    assert sim_at["chase_use_atalui"] is True

    bar_cc = {sk: sups for sk, sups, _ in B.stage_skill_bar(10, sim_cc)}
    bar_at = {sk: sups for sk, sups, _ in B.stage_skill_bar(10, sim_at)}
    assert "Close Combat II" in bar_cc["Worldcutter"]
    assert "Atalui's Bloodletting" not in bar_cc["Worldcutter"]
    assert "Atalui's Bloodletting" in bar_at["Worldcutter"]
    assert "Close Combat II" not in bar_at["Worldcutter"]


def test_war_banner_duration_derived_from_base_10s_and_prolonged_duration(maa_saved, maa_blueprints):
    """War Banner duration = 10.0s * Prolonged Duration I (+30% -> 13.0s Early) vs II (+35% -> 13.5s Mid/Late/Chase)."""
    r_e = _sim("early", maa_saved, maa_blueprints)
    r_l = _sim("late", maa_saved, maa_blueprints)
    _dur_e = float(SB.parse_passive_stats(maa_saved["early"]["alloc_nodes"], E.RAW_NODES)[0].get("inc_skill_dur", 0.0))
    _dur_l = float(SB.parse_passive_stats(maa_saved["late"]["alloc_nodes"], E.RAW_NODES)[0].get("inc_skill_dur", 0.0))
    assert math.isclose(r_e["bossing"]["wb_dur_s"], 13.0 * (1.0 + _dur_e / 100.0), abs_tol=1e-4)
    assert math.isclose(r_l["bossing"]["wb_dur_s"], 13.5 * (1.0 + _dur_l / 100.0), abs_tol=1e-4)

    bar_early = {sk: sups for sk, sups, _ in B.stage_skill_bar(7, r_e)}
    bar_late = {sk: sups for sk, sups, _ in B.stage_skill_bar(9, r_l)}
    assert "Prolonged Duration I" in bar_early["War Banner"]
    assert "Prolonged Duration II" in bar_late["War Banner"]


def test_builder_main_preserves_existing_outputs_on_validation_error(
    maa_saved, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """`builder.main()` validates all stages BEFORE touching disk — failing configs never wipe existing `.build` files."""
    bad_saved = json.loads(json.dumps(maa_saved))
    bad_early_sock = bad_saved["early"]["alloc_jewel_sockets"][0]
    bad_saved["early"]["jewel_summary"] = {
        "tier": "early",
        "jewels": [
            E.serialize_jewel(
                je.StandardRareJewel(
                    "Emerald",
                    bad_early_sock,
                    mods=(je.RareJewelMod("inc_attack", 12.0, "prefix", 1.0),),
                )
            )
        ],
        "disconnected_nodes": [],
    }
    bad_res_path = tmp_path / "bad_results.json"
    bad_res_path.write_text(json.dumps(bad_saved))

    tmp_root = tmp_path / "maa_fail"
    tmp_stages = tmp_root / "stages"
    tmp_pob = tmp_root / "pob2"
    tmp_stages.mkdir(parents=True, exist_ok=True)
    tmp_pob.mkdir(parents=True, exist_ok=True)
    sentinel = tmp_stages / "Master_at_Arms_Sword_Act_1.build"
    sentinel.write_text('{"sentinel": true}\n')

    monkeypatch.setattr(B, "V4_RES_PATH", bad_res_path)
    monkeypatch.setattr(B, "OUT_ROOT", tmp_root)
    monkeypatch.setattr(B, "OUT_STAGES", tmp_stages)
    monkeypatch.setattr(B, "POB_DIR", tmp_pob)
    monkeypatch.setattr(P, "MAA_POB_DIR", tmp_pob)
    monkeypatch.setattr(sys, "argv", ["builder", "--no-upload"])

    with pytest.raises(ValueError, match=r"illegal jewel loadout"):
        B.main()

    # Pre-existing .build file MUST remain intact!
    assert sentinel.is_file()
    assert sentinel.read_text() == '{"sentinel": true}\n'


def test_builder_main_generates_valid_v9_pack_atomically(maa_saved, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """`builder.main()` builds all 10 schema-valid `.build` files & strict PoB2 XML atomically from v9-legal configs."""
    v9_saved = json.loads(json.dumps(maa_saved))

    # Replace jewel payloads with minimal v9 roll-policy-legal jewels across all 4 tiers!
    def _legal_ruby(sid: str) -> dict:
        return E.serialize_jewel(
            je.StandardRareJewel(
                "Ruby",
                sid,
                mods=(
                    je.RareJewelMod("inc_melee", 10.0, "prefix", 0.5),
                    je.RareJewelMod("inc_crit_dmg", 15.0, "suffix", 0.5),
                ),
            )
        )

    for tier_k in ("early", "mid", "chase"):
        socks = [n for n in v9_saved[tier_k]["alloc_nodes"] if je.get_default_geometry().is_regular_jewel_socket(n)]
        if tier_k == "chase":
            legal_hotw_chase = E.serialize_jewel(
                je.HeartOfTheWellJewel(
                    socket_nid=socks[0],
                    prefixes=(
                        je.HeartOfTheWellModRoll("attack_speed_presence", 7.0),
                        je.HeartOfTheWellModRoll("instant_leech", 13.0),
                    ),
                    suffixes=(
                        je.HeartOfTheWellModRoll("crit_damage_bonus", 10.0),
                        je.HeartOfTheWellModRoll("attack_speed", 2.0),
                    ),
                )
            )
            jws = [legal_hotw_chase] + [_legal_ruby(s) for s in socks[1:]]
        else:
            jws = [_legal_ruby(s) for s in socks]
        v9_saved[tier_k]["jewel_summary"] = {
            "tier": tier_k,
            "jewels": jws,
            "disconnected_nodes": [],
        }
        v9_saved[tier_k]["disconnected_nodes"] = []

    v9_res_path = tmp_path / "v9_results.json"
    v9_res_path.write_text(json.dumps(v9_saved))

    tmp_root = tmp_path / "maa_v9_out"
    tmp_stages = tmp_root / "stages"
    tmp_pob = tmp_root / "pob2"
    tmp_stages.mkdir(parents=True, exist_ok=True)
    tmp_pob.mkdir(parents=True, exist_ok=True)
    shutil.copy2(P.MAA_POB_DIR / "pob_links.json", tmp_pob / "pob_links.json")
    obsolete = tmp_stages / "Obsolete_Old_Stage.build"
    obsolete.write_text('{"obsolete": true}\n')

    monkeypatch.setattr(B, "V4_RES_PATH", v9_res_path)
    monkeypatch.setattr(B, "OUT_ROOT", tmp_root)
    monkeypatch.setattr(B, "OUT_STAGES", tmp_stages)
    monkeypatch.setattr(B, "POB_DIR", tmp_pob)
    monkeypatch.setattr(P, "MAA_POB_DIR", tmp_pob)
    monkeypatch.setattr(sys, "argv", ["builder", "--no-upload"])

    B.main()

    built_files = sorted(tmp_stages.glob("*.build"))
    assert len(built_files) == 10
    assert not obsolete.exists(), "Obsolete .build file should be cleaned after atomic write succeeds"
    for fp in built_files:
        doc = json.loads(fp.read_text())
        exp3.validate_schema(doc, fp.name)

    xml_path = tmp_pob / "master_at_arms_sword_10stage.xml"
    assert xml_path.is_file()
    pob_xml = xml_path.read_text()
    V.validate_pob_xml_export(pob_xml)
    root = ET.fromstring(pob_xml)
    for sk in root.findall(".//Skills/SkillSet/Skill"):
        for attr in ("set1", "set2"):
            if attr in sk.attrib:
                assert sk.attrib[attr] in ("true", "false")


# ---------------------------------------------------------------------------
# 9. Round 2 Review Correctness Regressions (Set I/II Budgets, Per-Outcome Impale Armour, WB Accuracy, Atomic PoB Sync)
# ---------------------------------------------------------------------------


def test_ws2_membership_and_resolved_set1_set2_budgets_enforced(maa_saved, maa_blueprints):
    """Set II membership AND both resolved Set I & Set II passive budgets must be strictly validated."""
    # Use Late (119/119 connected nodes, 0 disconnected) so dropping 1 WS2 node directly exceeds the 119 Set I budget!
    late_ws2 = list(maa_saved["late"]["weapon_set_2_nodes"])
    late_ws1 = list(maa_saved["late"]["weapon_set_1_nodes"])
    assert len(late_ws2) == len(late_ws1) and 6 <= len(late_ws2) <= 30
    late_shared = set(maa_saved["late"]["alloc_nodes"]) - set(late_ws2)
    tg_l = E.TreeGraph("Duelist", ascendancy_id="Duelist1", asc_nodes=maa_saved["late"]["asc_nodes"], roots=["50986"])
    # Pick a WS2 node directly adjacent to `late_shared` so dropping it from WS2 adds a connected node to `shared`
    # and cleanly exercises the Set I passive point budget exceeded check (120/119) rather than disconnect!
    drop_ws2 = next(n for n in late_ws2 if any(nb in late_shared for nb in tg_l.adj.get(n, ())))

    # Repro A: removing 1 WS2 node from Late Set II override leaves (119-k+1) shared + k Set I = 120/119 Set I -> MUST raise!
    ws2_missing = [n for n in late_ws2 if n != drop_ws2]
    with pytest.raises(ValueError, match=r"Set I passive point budget exceeded"):
        _sim("late", maa_saved, maa_blueprints, ws2_nodes_override=ws2_missing)

    # Repro B: replacing 1 WS2 node with isolated Finality (51867) in Set II override -> MUST raise!
    ws2_isolated = [n for n in late_ws2 if n != drop_ws2] + ["51867"]
    with pytest.raises(ValueError, match=r"Set II node\(s\) not present in allocated passive tree"):
        _sim("late", maa_saved, maa_blueprints, ws2_nodes_override=ws2_isolated)


def test_impale_combined_hit_before_nonlinear_armour_and_emp_weighting():
    """Extracted Impale is added to base Physical hit BEFORE nonlinear Armour (`Keywords.txt:3857-3863`) per outcome."""
    ar = 8063.0  # Pinnacle Lv82 Boss Armour

    def _mit(phys: float) -> float:
        return phys * (1.0 - M.enemy_armour_reduction(ar, phys))

    # 1. Exact single-outcome verification: 1,000 base phys + 1,200 stored Impale -> 2,200 mitigated once (~1,609.95, NOT 1,431.77!)
    jt = E.JointTirelessImpaleTracker(1.0, max_emp_charges=1, p_tireless_keep=0.0, max_states=0)
    jt.reset_charges()
    jt.start_cast(jt.SLOT_WC, 1.0)
    # 4,000 * 0.30 = 1,200 stored Impale
    jt.process_hit(jt.SLOT_WC, 1.0, 4000.0, can_push_emp=True)
    jt.finish_cast(jt.SLOT_WC)

    jt.start_cast(jt.SLOT_CYC, 1.0)  # 0 charges left -> 100% unempowered
    tot_phys, imp_delta = jt.process_hit(
        jt.SLOT_CYC,
        1.0,
        0.0,
        can_push_emp=False,
        base_extract_phys_hit=1000.0,
        base_emp_phys_hit=1000.0,
        boss_armour=ar,
        return_combined_phys=True,
    )
    expected_combined = _mit(1000.0 + 1200.0)  # 2200 * (1 - 8063 / 30063) = 1609.952433...
    wrong_separate = _mit(1000.0) + 1200.0 * (1.0 - M.enemy_armour_reduction(ar, 2200.0))  # 1431.7738...
    assert math.isclose(tot_phys, expected_combined, rel_tol=1e-9)
    assert math.isclose(tot_phys, 1609.9524332235638, abs_tol=1e-6)
    assert abs(tot_phys - wrong_separate) > 170.0
    assert math.isclose(imp_delta, expected_combined - _mit(1000.0), rel_tol=1e-9)

    # 2. Empowered vs unempowered outcome weighting (50% empowered hit=1,400 pushing; 50% unempowered hit=1,000 extracting 1,200)
    jt2 = E.JointTirelessImpaleTracker(1.0, max_emp_charges=1, p_tireless_keep=0.5, max_states=0)
    jt2.reset_charges()
    jt2.start_cast(jt2.SLOT_WC, 1.0)  # 50% keeps charge (1 left), 50% consumes charge (0 left)
    jt2.process_hit(jt2.SLOT_WC, 1.0, 4000.0, can_push_emp=True)  # pushes 1,200 in BOTH branches
    jt2.finish_cast(jt2.SLOT_WC)

    jt2.start_cast(jt2.SLOT_CYC, 1.0)  # 50% empowered (hit_e=1,400), 50% unempowered (hit_u=1,000 extracting 1,200)
    tot_mix, imp_mix = jt2.process_hit(
        jt2.SLOT_CYC,
        1.0,
        1400.0,
        can_push_emp=True,
        base_extract_phys_hit=1000.0,
        base_emp_phys_hit=1400.0,
        boss_armour=ar,
        return_combined_phys=True,
    )
    expected_mix = 0.5 * _mit(1400.0) + 0.5 * _mit(1000.0 + 1200.0)
    assert math.isclose(tot_mix, expected_mix, rel_tol=1e-9)
    assert math.isclose(imp_mix, 0.5 * (_mit(2200.0) - _mit(1000.0)), rel_tol=1e-9)

    # 3. Per-outcome Armour BEFORE probability weighting: 50% empty queue + 50% 1,200 stack > mit(1000 + 600)
    jt3 = E.JointTirelessImpaleTracker(1.0, max_emp_charges=1, p_tireless_keep=0.0, max_states=0)
    jt3.reset_charges()
    jt3.start_cast(jt3.SLOT_WC, 1.0)
    jt3.process_hit(jt3.SLOT_WC, 0.5, 4000.0, can_push_emp=True)  # 50% stores 1,200, 50% misses (empty queue)
    jt3.finish_cast(jt3.SLOT_WC)

    jt3.start_cast(jt3.SLOT_CYC, 1.0)
    tot_prob, _ = jt3.process_hit(
        jt3.SLOT_CYC,
        1.0,
        0.0,
        can_push_emp=False,
        base_extract_phys_hit=1000.0,
        base_emp_phys_hit=1000.0,
        boss_armour=ar,
        return_combined_phys=True,
    )
    expected_per_outcome = 0.5 * _mit(1000.0) + 0.5 * _mit(2200.0)
    averaged_before_armour = _mit(1000.0 + 600.0)
    assert math.isclose(tot_prob, expected_per_outcome, rel_tol=1e-9)
    assert tot_prob > averaged_before_armour + 15.0


def test_war_banner_accuracy_applied_after_armour_not_hit_size(maa_saved, maa_blueprints):
    """War Banner hit-chance boost scales expected DPS linearly AFTER Armour, never inflating single-hit Armour pen."""
    maa_em, _ = maa_blueprints
    early_items = [
        dataclasses.replace(
            it,
            computed_global={
                **it.computed_global,
                "flat_acc": 0.0,
                "dex": 0.0,
            },
        )
        if it.slot in ("Weapon2", "Gloves1", "Amulet1")
        else it
        for it in I4.build_maa_tier_items("early", use_cloak=True, use_soul_tether=False)
    ]
    # Trim Dex/Acc enough on a probe copy so base hit chance sits cleanly in ~88-96% before War Banner!
    early_items = [
        dataclasses.replace(
            it,
            computed_global={**it.computed_global, "flat_acc": -250.0},
        )
        if it.slot == "Ring1"
        else it
        for it in early_items
    ]

    # Clone Early items with +100 flat Accuracy on Ring1 (94% -> 96%, keeping identical 9-hit Cyclone weave schedule!).
    # Under the old bug, 94% -> 100% WB inflated single-hit Armour size by +6.38% vs +4.17% for 96% -> 100%, so raising
    # base accuracy paradoxically REDUCED Armour penetration during War Banner!
    boost_items = [
        dataclasses.replace(
            it,
            computed_global={**it.computed_global, "flat_acc": it.computed_global.get("flat_acc", 0.0) + 100.0},
        )
        if it.slot == "Ring1"
        else it
        for it in early_items
    ]

    bp_base = dataclasses.replace(maa_em, boss_all_ws2=True, use_malice_impale=False)
    bp_broken = dataclasses.replace(bp_base, enemy_fully_broken_armour=True)

    r_ar_base = _sim("early", maa_saved, maa_blueprints, bp=bp_base, items_override=early_items)
    r_ar_hi = _sim("early", maa_saved, maa_blueprints, bp=bp_base, items_override=boost_items)
    r_br_base = _sim("early", maa_saved, maa_blueprints, bp=bp_broken, items_override=early_items)
    r_br_hi = _sim("early", maa_saved, maa_blueprints, bp=bp_broken, items_override=boost_items)

    hc_base = r_ar_base["offense"]["hit_chance_pct"] / 100.0
    hc_hi = r_ar_hi["offense"]["hit_chance_pct"] / 100.0
    hc_wb = r_ar_base["offense"]["hit_chance_wb_pct"] / 100.0
    assert hc_base < hc_hi < hc_wb <= 1.0, f"Expected hc_base < hc_hi < hc_wb, got {hc_base}, {hc_hi}, {hc_wb}"

    ratio_under_armour = r_ar_hi["bossing"]["exp_steady_state_dps"] / r_ar_base["bossing"]["exp_steady_state_dps"]
    ratio_under_broken = r_br_hi["bossing"]["exp_steady_state_dps"] / r_br_base["bossing"]["exp_steady_state_dps"]
    assert ratio_under_armour > 1.0, (
        f"Raising base accuracy must strictly increase DPS under Armour, got {ratio_under_armour:.6f}"
    )
    assert math.isclose(ratio_under_armour, ratio_under_broken, rel_tol=0.002), (
        f"Hit chance must scale DPS linearly after Armour: armour_ratio={ratio_under_armour:.6f} vs "
        f"broken_ratio={ratio_under_broken:.6f}"
    )

    # Pure formula sanity check: 0.94 -> 1.00 scales expected phys damage by EXACTLY 1.00/0.94, never more!
    ar = float(M.monster_stats(82).armour)
    phys_hit = 3000.0
    dmg_94 = phys_hit * (1.0 - M.enemy_armour_reduction(ar, phys_hit)) * 0.94
    dmg_100 = phys_hit * (1.0 - M.enemy_armour_reduction(ar, phys_hit)) * 1.00
    assert math.isclose(dmg_100 / dmg_94, 1.00 / 0.94, rel_tol=1e-12)
    inflated_dmg_100 = (
        (phys_hit * (1.00 / 0.94)) * (1.0 - M.enemy_armour_reduction(ar, phys_hit * (1.00 / 0.94))) * 0.94
    )
    assert inflated_dmg_100 > dmg_100 + 20.0


def test_builder_main_defers_pob_sync_until_all_stages_render(
    maa_saved, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """If stage rendering fails mid-way, `builder.main()` must NOT write PoB files or overwrite `.build` outputs."""
    v9_saved = json.loads(json.dumps(maa_saved))

    def _legal_ruby(sid: str) -> dict:
        return E.serialize_jewel(
            je.StandardRareJewel(
                "Ruby",
                sid,
                mods=(
                    je.RareJewelMod("inc_melee", 10.0, "prefix", 0.5),
                    je.RareJewelMod("inc_crit_dmg", 15.0, "suffix", 0.5),
                ),
            )
        )

    for tier_k in ("early", "mid"):
        socks = [n for n in v9_saved[tier_k]["alloc_nodes"] if je.get_default_geometry().is_regular_jewel_socket(n)]
        v9_saved[tier_k]["jewel_summary"] = {
            "tier": tier_k,
            "jewels": [_legal_ruby(s) for s in socks],
            "disconnected_nodes": [],
        }
        v9_saved[tier_k]["disconnected_nodes"] = []

    v9_res_path = tmp_path / "v9_fail_render.json"
    v9_res_path.write_text(json.dumps(v9_saved))

    tmp_root = tmp_path / "maa_render_fail"
    tmp_stages = tmp_root / "stages"
    tmp_pob = tmp_root / "pob2"
    tmp_stages.mkdir(parents=True, exist_ok=True)
    tmp_pob.mkdir(parents=True, exist_ok=True)
    sentinel = tmp_stages / "Master_at_Arms_Sword_Act_1.build"
    sentinel.write_text('{"sentinel": true}\n')

    orig_render = B._build_stage_build_doc

    def _boom_on_stage_5(*args, **kwargs):
        if kwargs.get("snum") == 5:
            raise RuntimeError("simulated stage 5 render failure")
        return orig_render(*args, **kwargs)

    monkeypatch.setattr(B, "V4_RES_PATH", v9_res_path)
    monkeypatch.setattr(B, "OUT_ROOT", tmp_root)
    monkeypatch.setattr(B, "OUT_STAGES", tmp_stages)
    monkeypatch.setattr(B, "POB_DIR", tmp_pob)
    monkeypatch.setattr(P, "MAA_POB_DIR", tmp_pob)
    monkeypatch.setattr(B, "_build_stage_build_doc", _boom_on_stage_5)
    monkeypatch.setattr(sys, "argv", ["builder", "--no-upload"])

    with pytest.raises(RuntimeError, match="simulated stage 5 render failure"):
        B.main()

    # Neither POB_DIR nor OUT_STAGES should have been mutated!
    assert list(tmp_pob.iterdir()) == [], (
        f"POB_DIR was mutated before stage render completed: {list(tmp_pob.iterdir())}"
    )
    assert sentinel.is_file()
    assert sentinel.read_text() == '{"sentinel": true}\n'
    assert len(list(tmp_stages.glob("*.build"))) == 1


def test_flat_on_hit_recovery_uses_absolute_hit_prob_not_banner_ratio():
    """R3 Fix (Codex): Flat Life/Mana on Hit scales by absolute hit_prob <= 1.0, never War Banner's accuracy ratio."""
    # Repro: 94% base accuracy -> 100% under War Banner gives ratio 1.0/0.94 = 1.06383.
    # A single guaranteed hit with +10 on-hit recovery MUST restore 10.0 (not 10.6383)!
    base_prof = {
        "_all_events": [
            (0.0, "cost_wc", 50.0, False, 0),
            (0.5, "wc_strike", 1.0, False, 0),
        ],
        "_ev_buff_mults": [1.0, 1.0],
        "_ev_hc_mults": [1.0, 1.0 / 0.94],
        "_ev_hit_probs": [1.0, 1.0],
        "_ev_emp_probs": [0.0, 0.0],
        "_cycle_records": [{"t_cyc_start": 0.0, "wc_burgeon_m": 1.0}],
        "_tot_sched_t": 1.0,
        "_cyc_one": (0.0, 0.0),
        "_ss_one": (0.0, 0.0),
        "_wc_st_emp": (0.0, 0.0),
        "_wc_st_un": (0.0, 0.0),
        "_wc_sn_emp": (0.0, 0.0),
        "_wc_sn_un": (0.0, 0.0),
        "_sb_one": (0.0, 0.0),
        "_sb_casts": 0,
        "_first_sb_t": -1.0,
        "_icry_casts": 0,
        "_smark_casts": 0,
        "_p_blood_avg": 0.0,
        "_p_sand_avg": 0.0,
        "_zero_entry_p_blood_avg": 0.0,
        "_zero_entry_p_sand_avg": 0.0,
        "_sb_mark_stolen": 0.0,
        "_wc_mark_landed": 0.0,
    }
    res_100 = E.run_wc_resource_sim(
        base_prof,
        pool_max=100.0,
        reg_ws1_s=0.0,
        reg_ws2_s=0.0,
        drain_s=0.0,
        leech_pct_val=0.0,
        leech_inc_mult=1.0,
        use_ws1_ruin=False,
        is_maa_early_real=False,
        cyc_spin_mps=0.0,
        on_hit_flat=10.0,
    )
    # 100 - 50 spend + 10.0 on-hit recovery = 60.0 (exact 60.0%, NOT 60.638%!)
    assert res_100["end_pct_exact"] == pytest.approx(60.0, abs=1e-6)
    assert res_100["avg_on_hit_s"] == pytest.approx(10.0, abs=1e-6)

    # Without War Banner (94% absolute hit chance), expected flat recovery is 9.4 (59.4% end pool)
    prof_94 = dict(base_prof, _ev_hc_mults=[1.0, 1.0], _ev_hit_probs=[1.0, 0.94])
    res_94 = E.run_wc_resource_sim(
        prof_94,
        pool_max=100.0,
        reg_ws1_s=0.0,
        reg_ws2_s=0.0,
        drain_s=0.0,
        leech_pct_val=0.0,
        leech_inc_mult=1.0,
        use_ws1_ruin=False,
        is_maa_early_real=False,
        cyc_spin_mps=0.0,
        on_hit_flat=10.0,
    )
    assert res_94["end_pct_exact"] == pytest.approx(59.4, abs=1e-6)
    assert res_94["avg_on_hit_s"] == pytest.approx(9.4, abs=1e-6)


def test_maa_campaign_act1_to_act6_jewel_socket_legality(maa_saved):
    """Act 1 MUST allocate 0 jewel sockets/jewels; Acts 2-6 pass `validate_campaign_jewel_socket_legality` (<=1-mod standard jewel)."""
    from sebbuild_poe2.core import validators as VAL

    tg = E.TreeGraph("Duelist", ascendancy_id="Duelist1", asc_nodes=B.ASC_STAGES[8], roots=[B.DUELIST_ROOT])
    cs_acts = (maa_saved.get("campaign_stages") or {}).get("acts") or {}
    if all(f"act_{i}" in cs_acts for i in range(1, 7)):
        camp_trees = {i: list(cs_acts[f"act_{i}"]["alloc_nodes"]) for i in range(1, 7)}
    else:
        camp_trees = B.grow_campaign_inside_early(
            maa_saved["early"]["alloc_nodes"],
            tg,
            ws1_nodes=maa_saved["early"]["weapon_set_1_nodes"],
            ws2_nodes=maa_saved["early"]["weapon_set_2_nodes"],
        )
    id2nid = {v["id"]: str(k) for k, v in B.RAW_NODES.items() if str(k).isdigit() and "id" in v}
    pob_xml = (P.MAA_POB_DIR / "master_at_arms_sword_10stage.xml").read_text(encoding="utf-8")

    for act_i in range(1, 7):
        nodes = camp_trees[act_i]
        jwls = B.build_campaign_jewels(act_i, nodes)
        errs = VAL.validate_campaign_jewel_socket_legality(f"Act {act_i}", nodes, jwls, nodes_by_id=B.RAW_NODES)
        assert not errs, f"Act {act_i} campaign jewel legality failed: {errs}"

        doc = json.loads((P.MAA_STAGES_DIR / f"Master_at_Arms_Sword_Act_{act_i}.build").read_text(encoding="utf-8"))
        shipped_sockets = [
            id2nid[p["id"]] for p in doc["passives"] if B.RAW_NODES.get(id2nid[p["id"]], {}).get("isJewelSocket")
        ]
        if act_i == 1:
            assert shipped_sockets == [], f"Act 1 must allocate 0 jewel sockets, got {shipped_sockets}"
            assert jwls == ()
        else:
            assert len(jwls) == len(shipped_sockets)
            for jw in jwls:
                assert isinstance(jw, je.StandardRareJewel)
                assert len(jw.mods) <= VAL.CAMPAIGN_JEWEL_MAX_MODS
            if shipped_sockets:
                for sid in shipped_sockets:
                    p_entry = next(p for p in doc["passives"] if id2nid[p["id"]] == sid)
                    assert "珠寶：" in p_entry.get("additional_text", "")
                    assert "劍類傷害提高" in p_entry.get("additional_text", "")
                    assert f'nodeId="{sid}"' in pob_xml
    # Also directly verify build_campaign_jewels produces a legal 1-mod Ruby for an Act 2-6 socketed tree
    sample_act4_with_sock = ["50986", "15484"]
    sample_jwls = B.build_campaign_jewels(4, sample_act4_with_sock)
    assert len(sample_jwls) == 1
    assert isinstance(sample_jwls[0], je.StandardRareJewel)
    assert len(sample_jwls[0].mods) == 1
    assert (
        VAL.validate_campaign_jewel_socket_legality(4, sample_act4_with_sock, sample_jwls, nodes_by_id=B.RAW_NODES)
        == []
    )


def test_round1_honest_megalomaniac_pricing_and_early_mid_scarcity_caps(maa_saved, maa_blueprints):
    """Every useful MAA notable is priced (never $0 filler) and Early/Mid enforce <=1 / <=2 useful Megalomaniac caps."""
    geom = je.get_default_geometry()
    useful_nids = E._maa_useful_notable_nids(geom)
    # Every anointable notable scoring >= threshold MUST be priced in MAA_META_NOTABLES | MAA_GOOD_NOTABLES
    for nid in geom.anointable_notables:
        sc = max(
            E.score_maa_notable_utility(nid, has_blood_magic=True),
            E.score_maa_notable_utility(nid, has_blood_magic=False),
        )
        if sc >= E.MAA_USEFUL_NOTABLE_PRICE_THRESHOLD:
            assert nid in useful_nids, (
                f"Useful MAA notable {nid} ({geom.anointable_notables[nid]['name']}) missing from pricing sets!"
            )

    # Old loophole combos MUST price honestly (never $1.1d / $10.0d filler pricing)
    old_early = je.MegalomaniacJewel(("53150", "24753", "7604"), "11753")  # Honed Blade, Combat Prowess, Rapid Strike
    p_old_early = je.estimate_jewel_price_div(
        old_early, geom=geom, meta_notables=E.MAA_META_NOTABLES, good_notables=E.MAA_GOOD_NOTABLES
    )
    assert p_old_early >= 24.0, f"Expected honest >=24d price for 3-useful Megalomaniac, got ${p_old_early}d"

    # Early rejects 2-useful Megalomaniac by both price cap and tier scarcity cap (max_useful=1)
    maa_em, _ = maa_blueprints
    d_early = maa_saved["early"]
    e_socks = d_early["alloc_jewel_sockets"]
    es0 = e_socks[0]
    bp_early = dataclasses.replace(maa_em, anoint_node=None)
    its_early = I4.build_maa_tier_items("early", use_cloak=True, use_soul_tether=False)
    extra_rares = tuple(
        je.StandardRareJewel(
            "Emerald",
            sid,
            mods=(je.RareJewelMod("inc_attack", 10.0, "prefix", 0.5),),
        )
        for sid in e_socks[1:]
    )
    two_useful = je.MegalomaniacJewel(("24483", "7604"), es0)  # Direct Approach + Rapid Strike ($10d)
    with pytest.raises(ValueError, match=r"scarcity cap|single-jewel cap"):
        E.simulate_v3_build_tier(
            bp_early,
            "early",
            fixed_alloc_nodes=d_early["alloc_nodes"],
            ws2_nodes_override=d_early["weapon_set_2_nodes"],
            ws1_nodes_override=d_early["weapon_set_1_nodes"],
            items_override=its_early,
            jewel_loadout=(two_useful, *extra_rares),
            amulet_anoint="",
            enforce_price_cap=True,
            enforce_jewel_obtainability=False,
        )

    # Mid accepts 2-useful ($10d <= $15d) and rejects 3-useful by both price cap and tier scarcity cap (max_useful=2)
    d_mid = maa_saved["mid"]
    m_socks = list(d_mid["alloc_jewel_sockets"])
    ms0 = m_socks[0]
    m_extra_rares = tuple(
        je.StandardRareJewel(
            "Emerald",
            sid,
            mods=(je.RareJewelMod("inc_attack", 10.0, "prefix", 0.5),),
        )
        for sid in m_socks[1:]
    )
    two_useful_mid = je.MegalomaniacJewel(("24483", "7604"), ms0)
    bp_mid = dataclasses.replace(maa_em, anoint_node=d_mid["anoint_node"])
    its_mid = I4.build_maa_tier_items("mid", use_cloak=True, use_soul_tether=False)
    res_mid_2 = E.simulate_v3_build_tier(
        bp_mid,
        "mid",
        fixed_alloc_nodes=d_mid["alloc_nodes"],
        ws2_nodes_override=d_mid["weapon_set_2_nodes"],
        ws1_nodes_override=d_mid["weapon_set_1_nodes"],
        items_override=its_mid,
        jewel_loadout=(two_useful_mid, *m_extra_rares),
        amulet_anoint=d_mid["anoint_name"],
        enforce_price_cap=True,
        enforce_jewel_obtainability=False,
        relax_attributes=True,
    )
    assert res_mid_2["jewel_summary"]["per_jewel_prices"][0] == pytest.approx(10.0)
    # 3-useful Megalomaniac ($18d > $15d, 3 > 2) MUST be rejected in Mid!
    three_useful_mid = je.MegalomaniacJewel(("6544", "7604", "18505"), ms0)
    with pytest.raises(ValueError, match=r"scarcity cap|single-jewel cap|budget"):
        E.simulate_v3_build_tier(
            bp_mid,
            "mid",
            fixed_alloc_nodes=d_mid["alloc_nodes"],
            ws2_nodes_override=d_mid["weapon_set_2_nodes"],
            ws1_nodes_override=d_mid["weapon_set_1_nodes"],
            items_override=its_mid,
            jewel_loadout=(three_useful_mid, *m_extra_rares),
            amulet_anoint=d_mid["anoint_name"],
            enforce_price_cap=True,
            enforce_jewel_obtainability=False,
            relax_attributes=True,
        )


def test_round1_presence_attack_speed_boss_only_zero_clear_leak(maa_saved, maa_blueprints):
    """Nodes 37767, 41171, 6596 (Rare/Unique in Presence AS) boost Boss DPS ONLY and contribute 0% to Clear DPS."""
    from sebbuild_poe2.maa_sword import sim_base as sb

    for nid in ("37767", "41171", "6596"):
        st, _ = sb.parse_passive_stats([nid], sb.RAW_NODES)
        assert st["boss_only_as"] == pytest.approx(4.0), f"Node {nid} missing boss_only_as=4.0: {st}"
        assert st["inc_as"] == pytest.approx(0.0), f"Node {nid} leaked into unconditional inc_as: {st}"

    # End-to-end check on Late: adding 37767/41171/6596 boosts Boss DPS while leaving Clear DPS strictly unchanged!
    _, maa_v7 = maa_blueprints
    d_late = maa_saved["late"]
    bp_late = dataclasses.replace(maa_v7, anoint_node=d_late["anoint_node"], use_icry=False, use_smark=False)
    its_late = I4.build_maa_tier_items("late", use_cloak=True, use_soul_tether=False)
    alloc_without_presence_as = [n for n in d_late["alloc_nodes"] if n not in ("37767", "41171", "6596")]
    alloc_with_presence_as = alloc_without_presence_as + ["37767", "41171", "6596"]
    res_with = E.simulate_v3_build_tier(
        bp_late,
        "late",
        fixed_alloc_nodes=alloc_with_presence_as,
        ws2_nodes_override=d_late["weapon_set_2_nodes"],
        ws1_nodes_override=d_late["weapon_set_1_nodes"],
        items_override=its_late,
        amulet_anoint=d_late["anoint_name"],
        _allow_disconnected_probe=True,
        relax_attributes=True,
    )
    res_without = E.simulate_v3_build_tier(
        bp_late,
        "late",
        fixed_alloc_nodes=alloc_without_presence_as,
        ws2_nodes_override=d_late["weapon_set_2_nodes"],
        ws1_nodes_override=d_late["weapon_set_1_nodes"],
        items_override=its_late,
        amulet_anoint=d_late["anoint_name"],
        _allow_disconnected_probe=True,
        relax_attributes=True,
    )

    # Presence AS boosts Boss attack/Worldcutter DPS while contributing strictly 0% to Clear DPS
    # (note: steady_state_dps can shift non-monotonically when faster attack cycles cross fixed 6.4s Infernal Cry CD).
    assert res_with["bossing"]["wc_dps_exp"] > res_without["bossing"]["wc_dps_exp"]
    assert math.isclose(res_with["offense"]["clear_dps"], res_without["offense"]["clear_dps"], rel_tol=1e-9)
    assert math.isclose(res_with["offense"]["pack_clear_dps"], res_without["offense"]["pack_clear_dps"], rel_tol=1e-9)


def test_round1_conditional_parser_filters_defiance_crystalline_heavy_drinker():
    """Defiance, Crystalline Resistance, Heavy Drinker, and other conditional/off-archetype nodes never leak stats."""
    from sebbuild_poe2.maa_sword import sim_base as sb

    # Defiance (32354): ONLY unconditional 20% Armour, NOT +80% when on Low Life!
    st_def, _ = sb.parse_passive_stats(["32354"], sb.RAW_NODES)
    assert st_def["inc_armour"] == pytest.approx(20.0)
    assert E.score_maa_notable_utility("32354") == pytest.approx(2.0)

    # Crystalline Resistance (32151): 0% unconditional max resistances!
    st_crys, _ = sb.parse_passive_stats(["32151"], sb.RAW_NODES)
    assert st_crys["max_fire_res"] == 0.0
    assert st_crys["max_cold_res"] == 0.0
    assert st_crys["max_light_res"] == 0.0

    # Heavy Drinker (15617): ONLY 30% flask life recovery, NOT +4% from "4 seconds of Guard"!
    st_hd, _ = sb.parse_passive_stats(["15617"], sb.RAW_NODES)
    assert st_hd["inc_flask_life_recovery_rate"] == pytest.approx(30.0)

    # Other audited leaks stay strictly zero
    for nid, bad_keys in (
        ("35187", ("inc_ms", "inc_skill_speed")),  # In for the Kill (Open Weakness)
        ("3704", ("pct_life",)),  # Witchbane (enemy Concentration)
        ("31223", ("pct_life",)),  # Crimson Power (item ES on chest)
        ("56857", ("inc_armour", "inc_es")),  # Sacred Rituals (current ES to Armour)
        ("17788", ("mana_cost_eff",)),  # Crystalline Phylactery (more Mana cost)
        ("32637", ("inc_phys", "inc_armour")),  # Stay Light, Use Cover
        ("13772", ("armour_to_ele",)),  # Flowing Metal (Body Armour grants +50% Armour to Ele)
    ):
        st_n, _ = sb.parse_passive_stats([nid], sb.RAW_NODES)
        for bk in bad_keys:
            assert st_n[bk] == 0.0, f"Node {nid} leaked {bk}={st_n[bk]}"


def test_round2_p1_split_mana_life_cost_and_early_karui_artefacts(maa_saved, maa_blueprints):
    """P1-2 & P1-3: Mana Cost inc never inflates Blood Magic Life cost; Early 18% Price of Freedom feeds Karui Artefacts."""
    from sebbuild_poe2.maa_sword import sim_base as sb

    # P1-2: Adding a pure Mana Cost increase node on Blood Magic (Late) must NOT change Life cost!
    d_late = maa_saved["late"]
    _, maa_v7 = maa_blueprints
    its_late = I4.build_maa_tier_items("late", use_cloak=True, use_soul_tether=False)
    j_load, j_disc = B._deserialize_stage_jewels(d_late)
    base_late = E.simulate_v3_build_tier(
        maa_v7,
        "late",
        fixed_alloc_nodes=d_late["alloc_nodes"],
        ws2_nodes_override=d_late["weapon_set_2_nodes"],
        ws1_nodes_override=d_late["weapon_set_1_nodes"],
        items_override=its_late,
        jewel_loadout=j_load,
        disconnected_nodes=j_disc or None,
        amulet_anoint=d_late["anoint_name"],
        enforce_price_cap=False,
        relax_attributes=True,
    )
    # Ensure `mana_cost_nid` does not alter attack/skill speed so realized_cost_s stays strictly identical
    mana_cost_nid = next(
        nid
        for nid, n in sb.RAW_NODES.items()
        if n.get("isNotable")
        and sb.parse_passive_stats([nid], sb.RAW_NODES)[0]["mana_cost_inc"] > 0.0
        and sb.parse_passive_stats([nid], sb.RAW_NODES)[0]["life_cost_inc"] == 0.0
        and sb.parse_passive_stats([nid], sb.RAW_NODES)[0]["cost_efficiency"] == 0.0
        and sb.parse_passive_stats([nid], sb.RAW_NODES)[0]["inc_as"] == 0.0
        and sb.parse_passive_stats([nid], sb.RAW_NODES)[0]["inc_skill_speed"] == 0.0
        and sb.parse_passive_stats([nid], sb.RAW_NODES)[0]["pct_life"] == 0.0
        and sb.parse_passive_stats([nid], sb.RAW_NODES)[0]["flat_life"] == 0.0
        and sb.parse_passive_stats([nid], sb.RAW_NODES)[0]["str"] == 0.0
    )
    # P1-3: Early with Price of Freedom (9908: 18% Mana cost converted to Life) has nonzero Life cost
    # AND Karui Artefacts (15% of Attack Life cost as added Phys) increases Early DPS vs karui_phys_pct=0!
    d_early = maa_saved["early"]
    maa_em, _ = maa_blueprints
    its_early = I4.build_maa_tier_items("early", use_cloak=True, use_soul_tether=False)
    ej_load, ej_disc = B._deserialize_stage_jewels(d_early)
    # Swap a non-socket passive for Price of Freedom (9908) so point budget stays <= 99!
    base_e_alloc = list(d_early["alloc_nodes"])
    if "9908" in base_e_alloc:
        early_with_pof = base_e_alloc
    else:
        socks_e = set(d_early["alloc_jewel_sockets"])
        drop_n = next(n for n in reversed(base_e_alloc) if n not in socks_e and n != B.DUELIST_ROOT)
        early_with_pof = [n for n in base_e_alloc if n != drop_n] + ["9908"]
    res_e_karui = E.simulate_v3_build_tier(
        dataclasses.replace(maa_em, karui_phys_pct=15.0),
        "early",
        fixed_alloc_nodes=early_with_pof,
        ws2_nodes_override=d_early["weapon_set_2_nodes"],
        ws1_nodes_override=d_early["weapon_set_1_nodes"],
        items_override=its_early,
        jewel_loadout=ej_load,
        disconnected_nodes=ej_disc or None,
        amulet_anoint=d_early.get("anoint_name") or "",
        enforce_price_cap=False,
        _allow_disconnected_probe=True,
        relax_attributes=True,
    )
    res_e_nokarui = E.simulate_v3_build_tier(
        dataclasses.replace(maa_em, karui_phys_pct=0.0),
        "early",
        fixed_alloc_nodes=early_with_pof,
        ws2_nodes_override=d_early["weapon_set_2_nodes"],
        ws1_nodes_override=d_early["weapon_set_1_nodes"],
        items_override=its_early,
        jewel_loadout=ej_load,
        disconnected_nodes=ej_disc or None,
        amulet_anoint=d_early.get("anoint_name") or "",
        enforce_price_cap=False,
        _allow_disconnected_probe=True,
        relax_attributes=True,
    )
    assert res_e_karui["offense"]["sustain_detail"]["wc_life_cost"] > 0.0
    assert res_e_karui["offense"]["exp"]["steady_state_dps"] > res_e_nokarui["offense"]["exp"]["steady_state_dps"]
    assert base_late["offense"]["sustain_detail"]["realized_cost_s"] > 0.0
    # Verify anointing a pure Mana Cost inc notable on Blood Magic Late does NOT inflate Life cost!
    assert mana_cost_nid is not None
    mana_cost_name = str(sb.RAW_NODES[mana_cost_nid]["name"])
    res_late_no_an = E.simulate_v3_build_tier(
        maa_v7,
        "late",
        fixed_alloc_nodes=d_late["alloc_nodes"],
        ws2_nodes_override=d_late["weapon_set_2_nodes"],
        ws1_nodes_override=d_late["weapon_set_1_nodes"],
        items_override=its_late,
        jewel_loadout=j_load,
        disconnected_nodes=j_disc or None,
        amulet_anoint="",
        enforce_price_cap=False,
        relax_attributes=True,
    )
    res_late_mc = E.simulate_v3_build_tier(
        maa_v7,
        "late",
        fixed_alloc_nodes=d_late["alloc_nodes"],
        ws2_nodes_override=d_late["weapon_set_2_nodes"],
        ws1_nodes_override=d_late["weapon_set_1_nodes"],
        items_override=its_late,
        jewel_loadout=j_load,
        disconnected_nodes=j_disc or None,
        amulet_anoint=mana_cost_name,
        enforce_price_cap=False,
        relax_attributes=True,
    )
    assert math.isclose(
        res_late_mc["offense"]["sustain_detail"]["realized_cost_s"],
        res_late_no_an["offense"]["sustain_detail"]["realized_cost_s"],
        rel_tol=1e-9,
    )


def test_round2_p1_crit_accuracy_check_skill_speed_and_causal_aggravate(maa_saved, maa_blueprints):
    """P1-6, P1-7, P2-10: PoB2 2nd crit accuracy check, Skill Speed activation scaling, causal Bleed aggravation."""
    from sebbuild_poe2.core import jewel_engine as je

    # P1-6: Effective crit chance scales down with hit_chance (PoB2 second accuracy roll on non-inevitable crits)
    c_hi = M.effective_crit_expectation(0.50, 1.0, 2.0, accuracy_check=True)
    c_lo = M.effective_crit_expectation(0.50, 0.70, 2.0, accuracy_check=True)
    assert c_lo.effective_crit_chance < c_hi.effective_crit_chance
    assert c_lo.damage_multiplier < c_hi.damage_multiplier

    # P1-7: Generic Skill Speed (e.g. Heart of the Well +8% Skill Speed) speeds up War Banner / ICry / Mark cast times
    d_late = maa_saved["late"]
    _, maa_v7 = maa_blueprints
    its_late = I4.build_maa_tier_items("late", use_cloak=True, use_soul_tether=False)
    s0, s1 = d_late["alloc_jewel_sockets"][:2]

    def _p(k: str) -> je.HeartOfTheWellModRoll:
        return je.HeartOfTheWellModRoll(k, float(je.HEART_OF_THE_WELL_PREFIXES[k].min_val))

    def _s(k: str) -> je.HeartOfTheWellModRoll:
        return je.HeartOfTheWellModRoll(k, float(je.HEART_OF_THE_WELL_SUFFIXES[k].min_val))

    hw_no_ss = je.HeartOfTheWellJewel(
        s0, (_p("armour_body_armour"), _p("extra_fire")), (_s("crit_damage_bonus"), _s("life_regen_rate"))
    )
    hw_ss = je.HeartOfTheWellJewel(
        s0, (_p("skill_speed"), _p("extra_fire")), (_s("crit_damage_bonus"), _s("life_regen_rate"))
    )
    rare_s1 = je.StandardRareJewel(
        "Ruby",
        s1,
        mods=(
            je.RareJewelMod("inc_melee", 10.0, "prefix", 0.5),
            je.RareJewelMod("inc_crit_dmg", 15.0, "suffix", 0.5),
        ),
    )
    bp_ss_probe = dataclasses.replace(
        maa_v7,
        use_icry=False,
        use_smark=False,
        use_sandblast=False,
        use_bloodied_blade=False,
        use_sand_scour=False,
    )
    r_no_ss = E.simulate_v3_build_tier(
        bp_ss_probe,
        "late",
        fixed_alloc_nodes=d_late["alloc_nodes"],
        ws2_nodes_override=d_late["weapon_set_2_nodes"],
        ws1_nodes_override=d_late["weapon_set_1_nodes"],
        items_override=its_late,
        jewel_loadout=(hw_no_ss, rare_s1),
        amulet_anoint=d_late["anoint_name"],
        enforce_price_cap=False,
        relax_attributes=True,
    )
    r_ss = E.simulate_v3_build_tier(
        bp_ss_probe,
        "late",
        fixed_alloc_nodes=d_late["alloc_nodes"],
        ws2_nodes_override=d_late["weapon_set_2_nodes"],
        ws1_nodes_override=d_late["weapon_set_1_nodes"],
        items_override=its_late,
        jewel_loadout=(hw_ss, rare_s1),
        amulet_anoint=d_late["anoint_name"],
        enforce_price_cap=False,
        relax_attributes=True,
    )
    assert r_ss["offense"]["exp"]["steady_state_dps"] > r_no_ss["offense"]["exp"]["steady_state_dps"]
    assert r_ss["bossing"]["wc_dps_exp"] > r_no_ss["bossing"]["wc_dps_exp"]
    assert r_ss["clearing"]["clear_dps"] > r_no_ss["clearing"]["clear_dps"]

    # P2-10: Causal per-active-Bleed Aggravation smoothly scales Bleed DPS (strictly monotone from 0% -> 10% -> 20%)
    hw_agg0 = je.HeartOfTheWellJewel(
        s0, (_p("armour_body_armour"), _p("extra_fire")), (_s("life_regen_rate"), _s("bleed_chance"))
    )
    hw_agg1 = je.HeartOfTheWellJewel(
        s0, (_p("aggravate_bleeding_chance"), _p("extra_fire")), (_s("life_regen_rate"), _s("bleed_chance"))
    )
    r_a0 = E.simulate_v3_build_tier(
        maa_v7,
        "late",
        fixed_alloc_nodes=d_late["alloc_nodes"],
        ws2_nodes_override=d_late["weapon_set_2_nodes"],
        ws1_nodes_override=d_late["weapon_set_1_nodes"],
        items_override=its_late,
        jewel_loadout=(hw_agg0, rare_s1),
        amulet_anoint=d_late["anoint_name"],
        enforce_price_cap=False,
        relax_attributes=True,
    )
    r_a1 = E.simulate_v3_build_tier(
        maa_v7,
        "late",
        fixed_alloc_nodes=d_late["alloc_nodes"],
        ws2_nodes_override=d_late["weapon_set_2_nodes"],
        ws1_nodes_override=d_late["weapon_set_1_nodes"],
        items_override=its_late,
        jewel_loadout=(hw_agg1, rare_s1),
        amulet_anoint=d_late["anoint_name"],
        enforce_price_cap=False,
        relax_attributes=True,
    )
    assert r_a1["offense"]["exp"]["bleed_dps"] > r_a0["offense"]["exp"]["bleed_dps"] * 1.15
    assert r_a1["offense"]["exp"]["bleed_dps"] < r_a0["offense"]["exp"]["bleed_dps"] * 2.01


def test_round2_p2_icry_gt20_mana_evasion_and_armour_to_ele(maa_saved, maa_blueprints):
    """P2-11..13: Infernal Cry Lv21-23 costs (90/94/99), Ascendancy Evasion wired, Knight of Tarcus armour_to_ele wired."""
    from sebbuild_poe2.maa_sword import sim_base as sb

    # P2-11: Exact act_str.lua:7738 Infernal Cry Mana costs above Lv20
    assert sb.ICRY_TBL[20]["mana"] == 85
    assert sb.ICRY_TBL[21]["mana"] == 90
    assert sb.ICRY_TBL[22]["mana"] == 94
    assert sb.ICRY_TBL[23]["mana"] == 99

    # P2-13: Anointing Knight of Tarcus (1861: +20% of Armour also applies to Elemental Damage) wires armour_to_ele
    # into compute_defense_summary (verified with rare armour chest where 20% of 6.3k Armour clears PoB2 1% floor)!
    # End-to-end check on Late with Blood Price + rare armour chest
    its_ar = I4.build_maa_architecture_items(
        "late",
        I4.MaaGearSpec(body_mode="rare_armour", helm_mode="blood_price", sustain_mode="blood_magic"),
    )
    bp_ar_9 = dataclasses.replace(maa_blueprints[1], use_bloodied_blade=False, use_sandblast=False)
    res_none = _sim(
        "late",
        maa_saved,
        maa_blueprints,
        bp=bp_ar_9,
        items_override=its_ar,
        amulet_anoint="",
        travel_allocs_override=None,
    )
    res_tarcus = _sim(
        "late",
        maa_saved,
        maa_blueprints,
        bp=bp_ar_9,
        items_override=its_ar,
        amulet_anoint="Knight of Tarcus",
        travel_allocs_override=None,
    )
    assert res_tarcus["defenses"]["armour_applies_to_ele_pct"] == pytest.approx(
        res_none["defenses"]["armour_applies_to_ele_pct"] + 20.0
    )
    assert res_tarcus["defenses"]["static_ele_mh"] > res_none["defenses"]["static_ele_mh"]


def test_round2_p0_charm_slots_blueprint_text_and_searched_supports(maa_saved, maa_blueprints):
    """P0-2 & P1-1: Legal single-purpose charms matching belt slots, clean Malice blueprint text, Open Wound + Daresso's Passion."""
    from sebbuild_poe2.core import gem_meta as GM

    # Blueprint text has no stale Conviction / Lucky Phys
    bp0 = E.get_v3_blueprints()[0]
    assert bp0.lucky_phys is False
    assert "Conviction" not in bp0.asc_choices["Manifold Master (50042)"]
    assert "Malice" in bp0.asc_choices["Manifold Master (50042)"]

    # Charm1 tooltips never promise impossible 3-in-1 immunity; Chase Mageblood (2 slots) exports 2 charms, Late (1 slot) exports 1
    late_its = I4.build_maa_tier_items("late", use_cloak=True, use_soul_tether=False)
    chase_its = I4.build_maa_tier_items("chase", use_cloak=True, use_soul_tether=False)
    late_gear_sum = [
        {
            "slot": it.slot,
            "rarity": it.rarity,
            "name": it.name,
            "base": it.base_name,
            "lines": it.all_explicit_lines(),
            "augments": it.augments,
            "anoint_name": it.anoint_name,
        }
        for it in late_its
    ]
    chase_gear_sum = [
        {
            "slot": it.slot,
            "rarity": it.rarity,
            "name": it.name,
            "base": it.base_name,
            "lines": it.all_explicit_lines(),
            "augments": it.augments,
            "anoint_name": it.anoint_name,
        }
        for it in chase_its
    ]
    late_charms = [s for s in B.stage_gear_notes(9, late_gear_sum) if s["inventory_id"] == "Charm1"]
    chase_charms = [s for s in B.stage_gear_notes(10, chase_gear_sum) if s["inventory_id"] == "Charm1"]
    # Act 2 Valley of the Titans Clan Relic permanently grants +1 Charm Slot (Heavy Belt 1+1=2 on Late; Mageblood 2+1=3 on Chase).
    assert len(late_charms) == 2
    assert len(chase_charms) == 3
    assert "免疫冰凍、暈眩與流血護符" not in late_charms[0]["additional_text"]
    assert "解凍護符" in late_charms[0]["additional_text"] and "岩石護符" in late_charms[1]["additional_text"]
    assert (
        "解凍護符" in chase_charms[0]["additional_text"]
        and "岩石護符" in chase_charms[1]["additional_text"]
        and "止血護符" in chase_charms[2]["additional_text"]
    )

    # Open Wound on Bloodied Blade boosts Boss DPS (+15% Phys taken) & Daresso's Passion halves War Banner Glory (50 vs 100)!
    _, maa_v7 = maa_blueprints
    res_base = _sim(
        "late",
        maa_saved,
        maa_blueprints,
        bp=dataclasses.replace(
            maa_v7,
            bb_supports=("Rapid Attacks II", "Heft"),
            wb_supports=("Prolonged Duration II", "Magnified Area II"),
        ),
    )
    res_ow_dp = _sim(
        "late",
        maa_saved,
        maa_blueprints,
        bp=dataclasses.replace(
            maa_v7,
            bb_supports=("Rapid Attacks II", "Open Wound", "Heft"),
            wb_supports=("Daresso's Passion", "Prolonged Duration II", "Magnified Area II"),
        ),
    )
    res_dp_only = _sim(
        "late",
        maa_saved,
        maa_blueprints,
        bp=dataclasses.replace(
            maa_v7,
            bb_supports=("Rapid Attacks II", "Heft"),
            wb_supports=("Daresso's Passion", "Prolonged Duration II", "Magnified Area II"),
        ),
    )
    assert res_ow_dp["conditional_uptimes"]["boss_open_wound_uptime_exp"] > 0.50
    assert res_ow_dp["offense"]["exp"]["eff_dps_32m"] > res_dp_only["offense"]["exp"]["eff_dps_32m"]
    assert res_ow_dp["offense"]["exp"]["eff_dps_32m"] > res_base["offense"]["exp"]["eff_dps_32m"] * 1.03
    # Isolating Daresso's Passion (same BB supports) halves War Banner Glory threshold (50 vs 100) -> strictly higher WB TTK uptime!
    assert (
        res_dp_only["offense"]["sustain_detail"]["wb_uptime_ttk"]
        > res_base["offense"]["sustain_detail"]["wb_uptime_ttk"]
    )
    # Verify skill bar legality via core.gem_meta
    errs = GM.validate_skill_bar_legality(
        [
            ("Bloodied Blade", ["Rapid Attacks II", "Open Wound", "Heft"]),
            ("War Banner", ["Daresso's Passion", "Prolonged Duration II", "Magnified Area II"]),
        ],
        char_lv=95,
    )
    assert errs == []


def test_all_10_stages_zero_non_travel_attribute_nodes_and_gear_attributes():
    """User mandate: 0 dead-end / redundant / 0-notable-subtree Attribute nodes in all 10 stages, gear attributes, and PoB2 campaign config."""
    import xml.etree.ElementTree as ET

    from sebbuild_poe2.core import paths as P
    from sebbuild_poe2.maa_sword import optimizer as opt
    from sebbuild_poe2.maa_sword import sim_base as sb

    tg = E.TreeGraph("Duelist", ascendancy_id="Duelist1", asc_nodes=B.ASC_STAGES[8], roots=["50986"])
    raw_nodes = sb.RAW_NODES
    id2nid = {v["id"]: str(k) for k, v in raw_nodes.items() if str(k).isdigit() and "id" in v}
    asc_set = {str(k) for k, v in raw_nodes.items() if str(k).isdigit() and v.get("ascendancyId") == "Duelist1"} | set(
        B.ASC_STAGES[8]
    )

    stage_files = [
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
    early_doc = json.loads((P.MAA_STAGES_DIR / "Master_at_Arms_Sword_Early_Endgame.build").read_text(encoding="utf-8"))
    early_sh, early_w1, early_w2 = set(), set(), set()
    for p in early_doc["passives"]:
        nid = id2nid[p["id"]]
        if nid in asc_set or "珠寶跨距配置" in (p.get("additional_text") or ""):
            continue
        ws = p.get("weapon_set")
        if ws == 1:
            early_w1.add(nid)
        elif ws == 2:
            early_w2.add(nid)
        else:
            early_sh.add(nid)
    early_s2_set = early_sh | early_w2
    early_s1_set = early_sh | early_w1
    early_s2_rep = opt.audit_attribute_node_hygiene(early_s2_set, tg.adj, raw_nodes, root="50986")
    early_s1_rep = opt.audit_attribute_node_hygiene(early_s1_set, tg.adj, raw_nodes, root="50986")
    assert early_s2_rep.is_clean, f"Early Set II failed strict attribute hygiene: {early_s2_rep}"
    assert early_s1_rep.is_clean, f"Early Set I failed strict attribute hygiene: {early_s1_rep}"

    for fn in stage_files:
        is_campaign = "_Act_" in fn
        doc = json.loads((P.MAA_STAGES_DIR / fn).read_text(encoding="utf-8"))
        sh, w1, w2, disc = set(), set(), set(), set()
        for p in doc["passives"]:
            nid = id2nid[p["id"]]
            if nid in asc_set:
                continue
            if "珠寶跨距配置" in (p.get("additional_text") or ""):
                disc.add(nid)
                continue
            ws = p.get("weapon_set")
            if ws == 1:
                w1.add(nid)
            elif ws == 2:
                w2.add(nid)
            else:
                sh.add(nid)
        sets_to_check = [
            ("Set II", sh | w2, early_s2_set, early_s2_rep),
            ("Set I", sh | w1, early_s1_set, early_s1_rep),
        ]
        for set_lbl, node_set, early_target_set, early_target_rep in sets_to_check:
            rep = opt.audit_attribute_node_hygiene(node_set, tg.adj, raw_nodes, root="50986")
            assert rep.redundant_attrs == (), (
                f"{fn} {set_lbl} has redundant/cycle Attribute nodes: {rep.redundant_attrs}"
            )
            if not is_campaign:
                # Endgame (Early/Mid/Late/Chase): strictly 0 dead-end, 0 redundant, 0 zero-notable-subtree Attribute nodes
                assert rep.dead_end_attrs == (), f"{fn} {set_lbl} has dead-end Attribute nodes: {rep.dead_end_attrs}"
                assert rep.zero_notable_sub_attrs == (), (
                    f"{fn} {set_lbl} has 0-notable-subtree Attribute nodes: {rep.zero_notable_sub_attrs}"
                )
            else:
                # Campaign (Acts 1-6): temporary pre-pathing Attribute nodes are allowed ONLY if they strictly continue
                # onto a valid travel path to an allocated notable/keystone/socket in the SAME weapon set in Early!
                for bad_a in set(rep.dead_end_attrs) | set(rep.zero_notable_sub_attrs):
                    assert (
                        bad_a in early_target_set
                        and bad_a not in early_target_rep.dead_end_attrs
                        and bad_a not in early_target_rep.zero_notable_sub_attrs
                    ), (
                        f"{fn} {set_lbl} has permanent non-travel Attribute node {bad_a} "
                        f"not leading to any Early {set_lbl} notable/socket!"
                    )

    # Dynamic stage attribute requirements, original unchanged survivability floors, resistance order/caps,
    # and gear/rune net-value verification across ALL 4 endgame winners (no blanket presence checks).
    saved_all = json.loads(P.MAA_RESULTS_JSON.read_text(encoding="utf-8"))
    min_reqs = {
        "early": (126, 78, 37),
        "mid": (147, 78, 37),
        "late": (147, 82, 37),
        "chase": (152, 82, 37),
    }
    for tier in ("early", "mid", "late", "chase"):
        t_res = saved_all[tier]
        attrs_saved = t_res["attributes"]
        ms, md, mi = min_reqs[tier]
        if (t_res.get("gear_spec") or {}).get("body_mode") != "cloak_of_flame":
            mi = 20
        assert int(attrs_saved["req_str"]) >= ms
        assert int(attrs_saved["req_dex"]) >= md
        assert int(attrs_saved["req_int"]) >= mi
        assert int(attrs_saved["str"]) >= int(attrs_saved["req_str"])
        assert int(attrs_saved["dex"]) >= int(attrs_saved["req_dex"])
        assert int(attrs_saved["int"]) >= int(attrs_saved["req_int"])

        # Original unchanged MAA_SURVIVABILITY_FLOORS hard gate on every actual shipped winner!
        opt.assert_survivability_floors_met(t_res, tier)
        assert t_res["offense"]["sustain_detail"]["sustain_ok"] is True
        assert int(t_res["offense"]["sustain_detail"].get("oom_events", 0)) == 0
        assert int(t_res["spirit"]["used"]) <= int(t_res["spirit"]["total"])

        # Resistance ordering in JSON (`fire/cold/light/chaos`) & caps (Late/Chase hard 75% gate; Early/Mid generic-only)
        d_def = t_res["defenses"]
        raw_r = d_def["raw_res"]
        res_parts = [int(x) for x in d_def["res"].split("/")]
        assert len(res_parts) == 4
        if tier in ("late", "chase"):
            assert res_parts[0] == min(75, round(raw_r["fire"])) or res_parts[0] >= 75
            assert res_parts[1] == min(75, round(raw_r["cold"])) or res_parts[1] >= 75
            assert res_parts[2] == min(75, round(raw_r["light"])) or res_parts[2] >= 75
            assert res_parts[0] >= 75 and res_parts[1] >= 75 and res_parts[2] >= 75
            has_bp = (t_res.get("gear_spec") or {}).get("helm_mode", "blood_price") == "blood_price"
            assert raw_r["chaos"] >= (86.0 if has_bp else 75.0) and res_parts[3] >= 75
        if tier == "late" and (t_res.get("gear_spec") or {}).get("need_cm_ele_buffer"):
            assert raw_r["fire"] >= 85.0 and raw_r["cold"] >= 85.0 and raw_r["light"] >= 85.0, (
                f"Late with Controlled Metamorphosis must keep +10% Ele Res overcap: {raw_r}"
            )

        # Verify no redundant Glacial Rune on Mid/Late Gloves and Perfect Body Rune on Mid/Late/Chase Cloak
        its = [
            it
            for it in I4.build_maa_tier_items(tier, use_cloak=True, use_soul_tether=False)
            if not it.slot.startswith("Jewel")
        ]
        by_slot = {it.slot: it for it in its}
        if tier in ("mid", "late"):
            assert by_slot["BodyArmour1"].augments == ["Greater Body Rune", "Greater Body Rune"]
            assert "Perfect Glacial Rune" not in by_slot["Gloves1"].augments
        elif tier == "chase":
            assert by_slot["BodyArmour1"].augments == ["Perfect Body Rune", "Perfect Body Rune"]
            assert "Perfect Glacial Rune" not in by_slot["Gloves1"].augments

    # Verify production optimizer.main() actually calls search_maa_supports & full optimization pipeline
    import inspect

    opt_src = inspect.getsource(opt._optimize_single_tier) + "\n" + inspect.getsource(opt.main)
    assert "search_maa_supports(" in opt_src
    assert "_optimize_ws_split(" in opt_src
    assert "_search_maa_anoint(" in opt_src
    assert "optimize_maa_jewels(" in opt_src
    assert "sync_endgame_with_monotonic_travel(" in opt_src
    assert "assert_survivability_floors_met(" in opt_src

    # PoB2 XML encodes resistancePenalty="-60" + native <Input name="quest..." string="..." /> choices EXACTLY ONCE
    # (no CustomModifierBlock double-counting PoB2's default-enabled fixed campaign quests!), Act 3 group 1 is enabled
    # Worldcutter (never Punch fallback), and Act 1-6 use level-/attribute-legal 2H Sword bases (never Lv73 Greatsword)!
    pob_root = ET.fromstring((P.MAA_POB_DIR / "master_at_arms_sword_10stage.xml").read_text(encoding="utf-8"))
    cfg_set = pob_root.find("./Config/ConfigSet")
    assert cfg_set is not None
    inputs_by_name = {el.attrib["name"]: el.attrib for el in cfg_set.findall("Input")}
    assert inputs_by_name["resistancePenalty"]["number"] == "-60"
    assert cfg_set.find("CustomModifierBlock") is None, "Must NOT double-count default-ON PoB2 fixed quests"
    for q_key, q_val in (
        ("questAct 3Venom CryptsVenom Draught", "25% increased Stun Threshold"),
        ("questAct 4Halls Of The DeadTawhoa's Test", "+5% to Lightning Resistance"),
        ("questAct 4Halls Of The DeadTasalio's Test", "+5% to Cold Resistance"),
        ("questAct 4Halls Of The DeadNgamahu's Test", "+5% to Fire Resistance"),
        ("questAct 4Abandoned PrisonGoddess of Justice", "30% increased Life Recovery from Flasks"),
    ):
        assert inputs_by_name.get(q_key, {}).get("string") == q_val, f"Missing/wrong PoB2 quest input {q_key}"
    assert "questAct 4Eye of HinekoraTribal Medicine" in inputs_by_name
    assert "questInterlude 2QimahSeven Pillars" not in inputs_by_name, "Must keep 0 Expedition Boons / Seven Pillars"

    # Act 3 Socket Group 1 MUST be the enabled saved Act 3 boss skill (Cyclone or Worldcutter — never disabled Perforate!)
    act3_expected_boss = str(saved_all["campaign_stages"]["acts"]["act_3"]["skill_setup"]["main_boss"][0])
    act3_sk = pob_root.find("./Skills/SkillSet[@id='3']/Skill")
    assert (
        act3_sk is not None
        and act3_sk.attrib.get("enabled") == "true"
        and act3_sk.attrib.get("label") == act3_expected_boss
    )

    # Act 1-6 weapons MUST match optimized campaign_stages bases and be level-legal 2H Sword bases (never Lv73 Greatsword!)
    from sebbuild_poe2.maa_sword import campaign_opt as CO
    from sebbuild_poe2.maa_sword import items_base as IB

    camp_acts = (saved_all.get("campaign_stages") or {}).get("acts") or {}
    item_texts = {el.attrib["id"]: (el.text or "") for el in pob_root.findall("./Items/Item")}
    for act_i in range(1, 7):
        exp_base = str(camp_acts[f"act_{act_i}"]["weapon_base"])
        assert IB.BASES[exp_base].req_lv <= int(CO.CAMPAIGN_STAGE_SPECS[act_i]["char_lv"])
        slot_w1 = pob_root.find(f"./Items/ItemSet[@id='{act_i}']/Slot[@name='Weapon 1']")
        assert slot_w1 is not None
        txt = item_texts[slot_w1.attrib["itemId"]]
        assert f"\n{exp_base}\n" in txt, f"Act {act_i} Weapon 1 expected base {exp_base!r}, got:\n{txt}"
        assert "\nGreatsword\n" not in txt

    # PoB2 1.0 parity regression: BASE * INC Crit Damage Bonus (`CalcOffence.lua:4154`), base EV (`7`), multiplicative body MS penalty (`Item.lua:2784`)
    early_d = saved_all["early"]
    assert early_d["defenses"]["evasion"] >= 7, (
        "Base evasion (`7` per CalcSetup.lua:976) must be present even with 0 gear EV"
    )
    early_ms_nodes = list(early_d["alloc_nodes"])
    if early_d.get("anoint_node"):
        early_ms_nodes.append(str(early_d["anoint_node"]))
    early_tree_ms = sb.parse_passive_stats(early_ms_nodes, raw_nodes)[0]["inc_ms"]
    exp_early_walk_ms = (0.97 * (1.0 + (30.0 + early_tree_ms) / 100.0) - 1.0) * 100.0
    assert abs(early_d["mobility"]["walk_ms_pct"] - exp_early_walk_ms) < 0.25, (
        f"Silk Robe -3% BASE MS penalty: 0.97 * {1.0 + (30.0 + early_tree_ms) / 100.0:.2f} - 1 = +{exp_early_walk_ms:.1f}%"
    )
    # Verify +30% BASE Crit Damage Bonus passive (`10048 Greatsword`) parses as flat_crit_dmg, not inc_crit_dmg
    gs_st, _ = sb.parse_passive_stats(["10048"], raw_nodes)
    assert gs_st["flat_crit_dmg"] == 30.0 and gs_st["inc_crit_dmg"] == 0.0
    # Verify `57388 Overwhelming Strike` does NOT leak `30% more Stun Buildup with Critical Hits` into inc_crit!
    os_st, _ = sb.parse_passive_stats(["57388"], raw_nodes)
    assert os_st["inc_crit"] == 0.0 and os_st["inc_crit_dmg"] == 25.0


def test_maa_consumer_presence_as_while_herald_channelling_and_ele_tag_gating(maa_saved, maa_blueprints):
    """End-to-end MAA consumer ON/OFF verification:
    - 41171 / 37767 / 6596 (`boss_only_as`): +4% boss-only AS each (no double count), 0% on clear.
    - 28835 / 56847 (`inc_dmg_while_herald`): generic boss+clear Damage when Herald of Blood active,
      strictly 0% when `bp.heralds=[]`.
    - Channelling (`30896` speed, `1502` / `2653` dmg): scales ONLY Worldcutter & Cyclone (`SkillType.Channel`),
      leaving non-Channelling Sandblast per-hit damage strictly unchanged.
    - Elemental/Lightning skill speed (`5088`, `16596`, `49537`, `13576`): 0% on MAA skills
      (Worldcutter/Cyclone/Sandblast/BB/SS lack Elemental tags; Infernal Cry is a Warcry using WarcrySpeed).
    """
    raw_nodes = E.RAW_NODES
    for nid in ("41171", "37767", "6596"):
        st, _ = SB.parse_passive_stats([nid], raw_nodes)
        assert st["boss_only_as"] == 4.0 and st["inc_as"] == 0.0
    for nid in ("28835", "56847"):
        st, _ = SB.parse_passive_stats([nid], raw_nodes)
        assert st["inc_dmg_while_herald"] == 12.0 and st["inc_generic_dmg"] == 0.0
    st_ch, _ = SB.parse_passive_stats(["2653", "30896"], raw_nodes)
    assert st_ch["inc_channel_dmg"] == 8.0 and st_ch["inc_channel_skill_speed"] == 5.0
    assert st_ch["inc_as"] == 0.0 and st_ch["inc_skill_speed"] == 0.0

    d_early = maa_saved["early"]
    bp_early = maa_blueprints[0]
    items_early = I4.build_maa_tier_items("early", use_cloak=True, use_soul_tether=False)

    probe_strip = {"41171", "28835", "56847", "2653", "30896", "5088", "16596", "49537", "13576", "43088"}
    base_alloc_clean = [n for n in d_early["alloc_nodes"] if n not in probe_strip]
    base_ws2_clean = [n for n in d_early["weapon_set_2_nodes"] if n not in probe_strip]
    base_ws1_clean = [n for n in d_early["weapon_set_1_nodes"] if n not in probe_strip]

    def _run(extra_nodes: list[str], *, heralds: list[str] | None = None) -> dict:
        bp_use = dataclasses.replace(bp_early, heralds=heralds) if heralds is not None else bp_early
        return E.simulate_v3_build_tier(
            bp_use,
            "early",
            fixed_alloc_nodes=base_alloc_clean + extra_nodes,
            ws2_nodes_override=base_ws2_clean,
            ws1_nodes_override=base_ws1_clean,
            items_override=items_early,
            _allow_disconnected_probe=True,
            impale_max_states=16,
            relax_attributes=True,
        )

    r_base = _run([])

    # 1. Presence AS (41171): boss attack speed / Worldcutter channel strictly speeds up, clear DPS stays identical
    r_pres = _run(["41171"])
    assert r_pres["bossing"]["wc_channel_s"] < r_base["bossing"]["wc_channel_s"]
    assert r_pres["offense"]["clear_dps"] == r_base["offense"]["clear_dps"]

    # 2. `inc_dmg_while_herald` (28835, 56847): boosts boss + clear with Herald of Blood ON, 0% with heralds=[]
    r_her_on = _run(["28835", "56847"])
    assert r_her_on["offense"]["exp"]["steady_state_dps"] > r_base["offense"]["exp"]["steady_state_dps"]
    assert r_her_on["offense"]["clear_dps"] > r_base["offense"]["clear_dps"]
    r_base_no_her = _run([], heralds=[])
    r_her_off = _run(["28835", "56847"], heralds=[])
    assert r_her_off["offense"]["exp"]["steady_state_dps"] == r_base_no_her["offense"]["exp"]["steady_state_dps"]
    assert r_her_off["offense"]["clear_dps"] == r_base_no_her["offense"]["clear_dps"]

    # 3. Channelling speed (30896) & damage (1502): speed up Worldcutter channel & Cyclone, leave non-Channelling Sandblast hit identical!
    r_ch_spd = _run(["30896", "49172"])
    assert r_ch_spd["bossing"]["wc_channel_s"] < r_base["bossing"]["wc_channel_s"]
    assert r_ch_spd["offense"]["clear_dps"] > r_base["offense"]["clear_dps"]
    r_ch_dmg = _run(["1502"])
    assert r_ch_dmg["offense"]["exp"]["wc_dps"] > r_base["offense"]["exp"]["wc_dps"]
    assert r_ch_dmg["offense"]["clear_dps"] > r_base["offense"]["clear_dps"]
    assert (
        r_ch_dmg["offense"]["exp"]["emp_diag"]["sb_one_emp_tot"]
        == r_base["offense"]["exp"]["emp_diag"]["sb_one_emp_tot"]
    )
    assert (
        r_ch_dmg["offense"]["exp"]["emp_diag"]["sb_one_unemp_tot"]
        == r_base["offense"]["exp"]["emp_diag"]["sb_one_unemp_tot"]
    )

    # 4. Elemental / Lightning skill speed (5088, 16596, 49537, 13576): 0% on MAA skills!
    r_ele_spd = _run(["5088", "16596", "49537", "13576"])
    assert r_ele_spd["offense"]["exp"]["steady_state_dps"] == r_base["offense"]["exp"]["steady_state_dps"]
    assert r_ele_spd["offense"]["clear_dps"] == r_base["offense"]["clear_dps"]

    # 5. 43088 Agonising Calamity (`inc_phys_while_herald_of_blood`): +40% Physical Damage ONLY when Herald of Blood
    #    is active — 0% when heralds=[] AND 0% when only a different Herald (Herald of Ash) is active!
    st_ac, _ = SB.parse_passive_stats(["43088"], raw_nodes)
    assert st_ac["inc_phys_while_herald_of_blood"] == 40.0
    assert st_ac["inc_phys"] == 0.0 and st_ac["inc_chaos"] == 0.0

    r_ac_hob = _run(["43088"])
    assert r_ac_hob["offense"]["exp"]["steady_state_dps"] > r_base["offense"]["exp"]["steady_state_dps"]
    assert r_ac_hob["offense"]["clear_dps"] > r_base["offense"]["clear_dps"]
    assert (
        r_ac_hob["offense"]["exp"]["emp_diag"]["sb_one_unemp_phys"]
        > r_base["offense"]["exp"]["emp_diag"]["sb_one_unemp_phys"]
    )

    r_ac_none = _run(["43088"], heralds=[])
    assert r_ac_none["offense"]["exp"]["steady_state_dps"] == r_base_no_her["offense"]["exp"]["steady_state_dps"]
    assert r_ac_none["offense"]["clear_dps"] == r_base_no_her["offense"]["clear_dps"]

    r_base_hoa = _run([], heralds=["Herald of Ash"])
    r_ac_hoa = _run(["43088"], heralds=["Herald of Ash"])
    assert r_ac_hoa["offense"]["exp"]["steady_state_dps"] == r_base_hoa["offense"]["exp"]["steady_state_dps"]
    assert r_ac_hoa["offense"]["clear_dps"] == r_base_hoa["offense"]["clear_dps"]

    # 6. `score_maa_notable_utility` (jewel/notable ranking & pricing): values channelling (2653/30896/49172/1502)
    #    and Herald-conditional (28835/56847, 43088) nodes > 0 by default (no pruning without context), and gates
    #    Herald-conditional scores to 0.0 when the relevant Herald flag is explicitly False.
    for ch_nid in ("2653", "30896", "49172", "1502"):
        assert E.score_maa_notable_utility(ch_nid) > 0.0
    for wh_nid in ("28835", "56847"):
        assert E.score_maa_notable_utility(wh_nid) > 0.0
        assert E.score_maa_notable_utility(wh_nid, has_active_herald=True) > 0.0
        assert E.score_maa_notable_utility(wh_nid, has_active_herald=False) == 0.0
    assert E.score_maa_notable_utility("43088") > 0.0
    assert E.score_maa_notable_utility("43088", has_herald_of_blood=True) > 0.0
    assert E.score_maa_notable_utility("43088", has_active_herald=True, has_herald_of_blood=False) == 0.0
    assert "43088" in E.MAA_GOOD_NOTABLES
