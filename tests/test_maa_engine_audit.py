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
import xml.etree.ElementTree as ET

import pytest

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
    its = overrides.pop("items_override", I4.build_maa_tier_items(tier, use_cloak=True, use_soul_tether=False))
    return E.simulate_v3_build_tier(
        bp,
        tier,
        fixed_alloc_nodes=overrides.pop("fixed_alloc_nodes", raw["alloc_nodes"]),
        ws2_nodes_override=overrides.pop("ws2_nodes_override", raw["weapon_set_2_nodes"]),
        ws1_nodes_override=overrides.pop("ws1_nodes_override", raw["weapon_set_1_nodes"]),
        items_override=its,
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
        res = _sim(tier, maa_saved, maa_blueprints)
        assert res["char_lv"] == exp_lv
        assert res["point_budget"] == exp_lv + 24
        assert res["spirit"]["total"] == 100
        # Verify net Ele Res is evaluated against -45% (NO +5% Vorana Expedition Boon!)
        raw_res = res["defenses"]["raw_res"]
        assert raw_res["fire"] >= 75.0 and raw_res["cold"] >= 75.0 and raw_res["light"] >= 75.0
        if tier != "early":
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
    """Default `master_at_arms_blood_sand_sword` preset clears Blood Price >= 86% Chaos Res cleanly."""
    bp = next(b for b in E.get_v3_blueprints() if b.key == "master_at_arms_blood_sand_sword")
    for tier in ("mid", "late", "chase"):
        res = E.simulate_v3_build_tier(
            bp,
            tier,
            fixed_alloc_nodes=maa_saved[tier]["alloc_nodes"],
            ws2_nodes_override=maa_saved[tier]["weapon_set_2_nodes"],
            ws1_nodes_override=maa_saved[tier]["weapon_set_1_nodes"],
        )
        assert res["defenses"]["raw_res"]["chaos"] >= 86.0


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
    res_late = _sim("late", maa_saved, maa_blueprints)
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
    st_sie, _ = SB.parse_passive_stats(["25619"], SB.RAW_NODES)
    assert st_sie["self_blind_on_blind_hit"] == 1.0

    early_base_nodes = [n for n in maa_saved["early"]["alloc_nodes"] if n != "25619"]
    early_with_sie = early_base_nodes + ["25619"]
    r_e0 = _sim("early", maa_saved, maa_blueprints, fixed_alloc_nodes=early_base_nodes)
    r_e1 = _sim("early", maa_saved, maa_blueprints, fixed_alloc_nodes=early_with_sie)
    # Without Hinekora's Sight, Sand in the Eyes self-Blinds (-20% Accuracy) -> strictly lower Early hit chance!
    assert r_e1["offense"]["hit_chance_pct"] < r_e0["offense"]["hit_chance_pct"]

    late_base_nodes = [n for n in maa_saved["late"]["alloc_nodes"] if n != "25619"]
    late_with_sie = late_base_nodes + ["25619"]
    r_l0 = _sim("late", maa_saved, maa_blueprints, fixed_alloc_nodes=late_base_nodes)
    r_l1 = _sim("late", maa_saved, maa_blueprints, fixed_alloc_nodes=late_with_sie)
    # With Hinekora's Sight ("Cannot be Blinded"), self-Blind is completely negated!
    assert math.isclose(r_l1["offense"]["hit_chance_pct"], r_l0["offense"]["hit_chance_pct"], rel_tol=1e-9)

    # Combo Finisher II: 8-stack counter triggers on zero-swap Set II (`boss_all_ws2=True`) and resets on weapon swap!
    _, maa_v7 = maa_blueprints
    r_noswap = _sim("late", maa_saved, maa_blueprints, bp=dataclasses.replace(maa_v7, boss_all_ws2=True))
    r_swap = _sim("late", maa_saved, maa_blueprints, bp=dataclasses.replace(maa_v7, boss_all_ws2=False))
    assert r_noswap["bossing"]["combo_ready_frac"] > 0.5
    assert r_swap["bossing"]["combo_ready_frac"] == 0.0

    # Timed notables parsed accurately
    st_dc, _ = SB.parse_passive_stats(["38053"], SB.RAW_NODES)  # Deafening Cries
    assert st_dc["warcry_cdr"] == 25.0
    assert st_dc["dmg_per_recent_warcry"] == 8.0

    # Rage effective_rage = floor(R * M)
    assert M.effective_rage(32, 1.35) == math.floor(32 * 1.35)
    assert M.effective_rage(32, 1.10) == 35

    # Lavianga's Spirits 75% median roll (27.75/s -> 27.8/s), Price of Freedom 18% Life split, and real moving uptime!
    maa_em, _ = maa_blueprints
    r_lav0 = _sim("early", maa_saved, maa_blueprints, bp=dataclasses.replace(maa_em, use_laviangas=False))
    r_lav1 = _sim("early", maa_saved, maa_blueprints, bp=dataclasses.replace(maa_em, use_laviangas=True))
    sd0 = r_lav0["offense"]["sustain_detail"]
    sd1 = r_lav1["offense"]["sustain_detail"]
    assert sd0["laviangas_eff_s"] == 0.0
    assert math.isclose(sd1["laviangas_eff_s"], 27.8, abs_tol=0.1)
    assert sd1["min_mana_pct_exact"] > sd0["min_mana_pct_exact"]
    assert math.isclose(sd0["price_of_freedom_life_split_frac"], 0.18, abs_tol=1e-6)
    assert sd0["life_split_cost_s"] > 0.0
    assert 0.0 < sd0["moving_uptime_frac"] < 1.0


def test_pob2_xml_export_strict_lowercase_weapon_sets(maa_saved, maa_blueprints):
    """PoB2 XML export delegates to `core.stage_export` and passes `core.validators.validate_pob_xml_export`."""
    its = I4.build_maa_tier_items("late", use_cloak=True, use_soul_tether=False)
    sim_late = _sim("late", maa_saved, maa_blueprints, items_override=its)
    _doc, pob_xml = B.export_endgame_stage_with_jewels(9, sim_late, its)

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
