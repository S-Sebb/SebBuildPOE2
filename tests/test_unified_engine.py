"""Exact-value & audit-invariant tests for the unified PoE2 1.0+ build engine (`src/sebbuild_poe2/unified/`).

Zero heavy mocking — every test runs the real Priority-1 datamine catalog, real `core/` mechanics
and sustain ledgers, and the single unified `evaluate_build_state()` engine.
"""

from __future__ import annotations

import inspect
import re

import pytest

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.core import scoring
from sebbuild_poe2.unified import (
    CHAYULA_DAGGER_SPEC,
    GEAR_STAT_KEY_MAP,
    KS_AVATAR_OF_FIRE,
    KS_BLOOD_MAGIC,
    KS_CHAOS_INOCULATION,
    KS_ELDRITCH_BATTERY,
    KS_IRON_REFLEXES,
    KS_MIND_OVER_MATTER,
    KS_RESOLUTE_TECHNIQUE,
    MAA_SWORD_SPEC,
    BuildState,
    EquippedSkill,
    all_base_items,
    build_stage_rare_item,
    evaluate_build_state,
    evaluate_skill_hit,
    finalize_unified_item,
    get_support_effect,
    legal_armour_bases,
    legal_skills_for_spec,
    legal_uniques_for_stage,
    legal_weapon_bases,
    load_skill_spec,
    make_belmunds_bane,
    make_custom_build_spec,
    make_greentusk,
    make_original_sin,
    resolve_character_stats,
    simulate_timeline,
)
from sebbuild_poe2.unified.sim import (
    NODE_FRANTIC_FIGHTER,
    NODE_LUCID_DREAMING,
    NODE_MANIFOLD_MASTER,
    NODE_MASTERY_CONVICTION,
    NODE_MASTERY_MALICE,
    NODE_PROTECT_ME_FROM_HARM,
    NODE_RAW_POWER,
)

NODE_BRUTE_STRENGTH = "50392"
NODE_CRUSHING_VERDICT = "18505"
NODE_CRIT_DMG = "59039"


def _monk_endgame_items(*, include_original_sin: bool = False, big_ele: bool = False) -> dict[str, im.LiteralItem]:
    stage = CHAYULA_DAGGER_SPEC.stage("Late")
    weap_lines = (
        (
            "160% increased Physical Damage",
            "Adds 25 to 55 Physical Damage",
            "Adds 75000 to 105000 Cold Damage",
            "Adds 12000 to 18000 Fire Damage",
            "Adds 12000 to 18000 Lightning Damage",
            "18% increased Attack Speed",
        )
        if big_ele
        else (
            "160% increased Physical Damage",
            "Adds 25 to 55 Physical Damage",
            "Adds 40 to 85 Cold Damage",
            "Adds 30 to 70 Lightning Damage",
            "18% increased Attack Speed",
        )
    )
    return {
        "Weapon1": im.build_unique("Weapon1", "Test Honed Dagger", "Honed Dagger", 82, weap_lines),
        "BodyArmour1": build_stage_rare_item("BodyArmour1", "Assassin Garb", stage, "ev_es"),
        "Helm1": build_stage_rare_item("Helm1", "Kamasan Tiara", stage, "es"),
        "Gloves1": build_stage_rare_item("Gloves1", "War Wraps", stage, "ev_es"),
        "Boots1": build_stage_rare_item("Boots1", "Velour Shoes", stage, "ev_es"),
        "Amulet1": im.build_unique(
            "Amulet1",
            "Attr Amulet",
            "Stellar Amulet",
            82,
            (
                "+45 to Strength",
                "+60 to Dexterity",
                "+60 to Intelligence",
                "+80 to maximum Life",
                "40% increased Mana Regeneration Rate",
            ),
        ),
        "Ring1": make_original_sin(slot="Ring1")
        if include_original_sin
        else im.build_unique(
            "Ring1",
            "Test Ring 1",
            "Prismatic Ring",
            82,
            ("+70 to maximum Life", "+50 to maximum Mana", "+35% to Fire Resistance", "+35% to Cold Resistance"),
        ),
        "Ring2": im.build_unique(
            "Ring2",
            "Test Ring 2",
            "Amethyst Ring",
            82,
            ("+70 to maximum Life", "Leeches 5% of Physical Damage as Mana", "+35% to Lightning Resistance"),
        ),
        "Belt1": build_stage_rare_item("Belt1", "Heavy Belt", stage, "ev_es"),
    }


def _maa_endgame_items(*, life_regen_flat: float = 0.0, life_leech: float = 0.0) -> dict[str, im.LiteralItem]:
    stage = MAA_SWORD_SPEC.stage("Late")
    ring_lines = ["+80 to maximum Life", "+50 to maximum Mana", "Leeches 5% of Physical Damage as Mana"]
    if life_regen_flat > 0:
        ring_lines.append(f"{life_regen_flat:.0f} Life Regeneration per second")
    if life_leech > 0:
        ring_lines.append(f"Leeches {life_leech:.0f}% of Physical Damage as Life")
    return {
        "Weapon1": im.build_unique(
            "Weapon1",
            "Test Greatsword",
            "Greatsword",
            82,
            ("180% increased Physical Damage", "Adds 35 to 75 Physical Damage", "16% increased Attack Speed"),
        ),
        "BodyArmour1": build_stage_rare_item("BodyArmour1", "Abyssal Cuirass", stage, "ar"),
        "Helm1": build_stage_rare_item("Helm1", "Fierce Greathelm", stage, "ar"),
        "Gloves1": build_stage_rare_item("Gloves1", "Massive Mitts", stage, "ar"),
        "Boots1": build_stage_rare_item("Boots1", "Tasalian Greaves", stage, "ar"),
        "Amulet1": im.build_unique(
            "Amulet1",
            "MAA Amulet",
            "Amber Amulet",
            82,
            ("+80 to Strength", "+75 to Dexterity", "+45 to Intelligence", "+90 to maximum Life"),
        ),
        "Ring1": im.build_unique("Ring1", "MAA Ring 1", "Prismatic Ring", 82, tuple(ring_lines)),
        "Belt1": build_stage_rare_item("Belt1", "Heavy Belt", stage, "ar"),
    }


# ---------------------------------------------------------------------------
# 1. Complete Gear Key Coverage, Tree Crit Multi, Single Downsides, Protect Me From Harm
# ---------------------------------------------------------------------------


def test_gear_stat_map_covers_all_parse_mod_line_keys_and_applies_exact_stats():
    # Every `glob[...]` key emitted by `im.parse_mod_line` MUST be mapped in `GEAR_STAT_KEY_MAP`!
    src_pm = inspect.getsource(im.parse_mod_line)
    emitted = {a or b for a, b in re.findall(r'glob\["([^"]+)"\]|glob\.get\("([^"]+)"', src_pm)}
    unmapped = sorted(emitted - set(GEAR_STAT_KEY_MAP.keys()))
    assert unmapped == [], f"Unmapped parse_mod_line glob keys: {unmapped}"

    stage = CHAYULA_DAGGER_SPEC.stage("Late")
    monster = scoring.endgame_boss_profile()
    base_items = _monk_endgame_items()
    st_base = BuildState(
        spec=CHAYULA_DAGGER_SPEC,
        stage=stage,
        items=base_items,
        skills=(EquippedSkill("Blade of Night", gem_lv=20, role="boss"),),
    )
    ws0 = resolve_character_stats(st_base, 2)
    h0 = evaluate_skill_hit(ws0, st_base.skills[0], monster)

    boost_items = dict(base_items)
    boost_items["Ring1"] = im.build_unique(
        "Ring1",
        "Stat Probe Ring",
        "Prismatic Ring",
        82,
        (
            "+170 to maximum Life",  # +100 more than Test Ring 1 (+70)
            "15% increased Attack Speed",
            "+30% to Critical Damage Bonus",
            "10% increased Movement Speed",
        ),
    )
    st_boost = BuildState(spec=CHAYULA_DAGGER_SPEC, stage=stage, items=boost_items, skills=st_base.skills)
    ws1 = resolve_character_stats(st_boost, 2)
    h1 = evaluate_skill_hit(ws1, st_boost.skills[0], monster)
    assert ws1.max_life == pytest.approx(ws0.max_life + 105.0, abs=0.5)  # +100 flat * 1.05 campaign inc_life
    assert ws1.move_speed_pct == pytest.approx(
        ws0.move_speed_pct + (1.0 + ws0.loadout.gear_ms_pen / 100.0) * 10.0, rel=1e-6
    )
    assert h1.attack_time_s < h0.attack_time_s
    assert h1.crit_mult > h0.crit_mult

    # Tree `crit_multi` node (59039: +20% Critical Damage Bonus) strictly increases crit_mult!
    st_cm = BuildState(
        spec=CHAYULA_DAGGER_SPEC, stage=stage, shared_nodes=(NODE_CRIT_DMG,), items=base_items, skills=st_base.skills
    )
    h_cm = evaluate_skill_hit(resolve_character_stats(st_cm, 2), st_cm.skills[0], monster)
    assert h_cm.crit_mult > h0.crit_mult

    # Zero doubled downsides: Crushing Verdict = -5% AS (NOT -10%), Brute Strength = -10% Mana (NOT -20%)!
    ws_cv = resolve_character_stats(
        BuildState(spec=MAA_SWORD_SPEC, stage=stage, shared_nodes=(NODE_CRUSHING_VERDICT,), items=_maa_endgame_items()),
        1,
    )
    assert ws_cv.tree_stats["attack_speed"] == pytest.approx(-5.0)
    ws_bs = resolve_character_stats(
        BuildState(spec=MAA_SWORD_SPEC, stage=stage, shared_nodes=(NODE_BRUTE_STRENGTH,), items=_maa_endgame_items()), 1
    )
    assert ws_bs.tree_stats["mana_pct"] == pytest.approx(-10.0)

    # `...and Protect me from Harm (65173)`: 0.75x EV ONCE (not 0.5625x!) AND adds eff_ev to effective_armour_for_phys!
    st_no_pm = BuildState(
        spec=CHAYULA_DAGGER_SPEC,
        stage=stage,
        items=base_items,
        skills=(EquippedSkill("Blade of Night", gem_lv=20, role="boss"),),
    )
    st_pm = BuildState(
        spec=CHAYULA_DAGGER_SPEC,
        stage=stage,
        ascendancy_id="Monk2",
        asc_nodes=(NODE_PROTECT_ME_FROM_HARM,),
        items=base_items,
        skills=st_no_pm.skills,
    )
    res_no = evaluate_build_state(st_no_pm)
    res_pm = evaluate_build_state(st_pm)
    assert res_pm.defense_ws1.evasion == pytest.approx(0.75 * res_no.defense_ws1.evasion, rel=1e-6)
    assert res_pm.defense_ws1.effective_armour_for_phys == pytest.approx(
        res_pm.defense_ws1.armour + res_pm.defense_ws1.evasion, rel=1e-6
    )


# ---------------------------------------------------------------------------
# 2. Hand-Verified +15% Increased Damage & Real Simulated 5% Fractional Leech
# ---------------------------------------------------------------------------


def test_hand_verified_15pct_increased_damage_and_real_simulated_5pct_leech():
    stage = MAA_SWORD_SPEC.stage("Late")
    monster = scoring.endgame_boss_profile()
    st = BuildState(
        spec=MAA_SWORD_SPEC,
        stage=stage,
        ascendancy_id="Duelist1",
        items=_maa_endgame_items(life_leech=5.0),
        skills=(EquippedSkill("Cyclone", supports=("Lifetap",), gem_lv=20, role="boss"),),
    )
    ws_base = resolve_character_stats(st, 2)
    h_base = evaluate_skill_hit(ws_base, st.skills[0], monster)

    ws_plus15 = resolve_character_stats(st, 2)
    ws_plus15.tree_stats["inc_phys"] = ws_plus15.tree_stats.get("inc_phys", 0.0) + 15.0
    h_plus15 = evaluate_skill_hit(ws_plus15, st.skills[0], monster)
    assert h_plus15.pre_phys / h_base.pre_phys == pytest.approx(1.15, rel=1e-6)

    # Verify REAL simulated leech through `evaluate_build_state()` matches fractional 5% (NOT 100x!)
    res = evaluate_build_state(st)
    assert res.boss.life_report is not None
    # With Lifetap draining Life, leech actually recovers a small fraction (~0.34% of phys hit at Lv82), NOT 34%!
    per_hit_leech = mech.leech_hit_amount(h_base.total_post_mit, h_base.post_phys, 0.05, monster_level=82)
    max_possible_leech = per_hit_leech * (48.0 / h_base.attack_time_s) * 1.15
    assert 0.0 < res.boss.life_report.total_leech_effective <= max_possible_leech


# ---------------------------------------------------------------------------
# 3. Positive Ailment Uptimes & Ignite DoT vs Original Sin Zero-Ele Suppression
# ---------------------------------------------------------------------------


def test_positive_ailment_uptimes_and_ignite_dps_vs_original_sin():
    stage = CHAYULA_DAGGER_SPEC.stage("Chase")
    st_ele = BuildState(
        spec=CHAYULA_DAGGER_SPEC,
        stage=stage,
        ascendancy_id="Monk2",
        items=_monk_endgame_items(include_original_sin=False, big_ele=True),
        skills=(
            EquippedSkill("Blade of Night", supports=("Rapid Attacks II",), gem_lv=20, role="boss"),
            EquippedSkill("Mana Remnants", gem_lv=20, role="spirit"),
        ),
    )
    rep_ele, hit_ele = simulate_timeline(st_ele, resolve_character_stats(st_ele, 2), "boss")
    assert hit_ele is not None and hit_ele.post_cold > 0 and hit_ele.post_fire > 0 and hit_ele.post_light > 0
    assert rep_ele.freeze_uptime > 0.0
    assert rep_ele.chill_uptime > 0.0
    assert rep_ele.shock_uptime > 0.0
    assert rep_ele.ignite_uptime > 0.0
    assert rep_ele.ignite_dps > 0.0
    assert rep_ele.mana_remnants_spawned > 0

    for sname in ("Whirling Blades", "Blade of Night"):
        st_osin = BuildState(
            spec=CHAYULA_DAGGER_SPEC,
            stage=stage,
            ascendancy_id="Monk3",
            items=_monk_endgame_items(include_original_sin=True, big_ele=True),
            skills=(
                EquippedSkill(sname, supports=("Cold Attunement", "Embitter"), gem_lv=20, role="boss"),
                EquippedSkill(sname, supports=("Rapid Attacks II",), gem_lv=20, role="clear"),
                EquippedSkill("Mana Remnants", gem_lv=20, role="spirit"),
            ),
        )
        res_o = evaluate_build_state(st_osin)
        assert res_o.boss_hit_sample is not None
        assert res_o.boss_hit_sample.ele_to_chaos_converted is True
        assert res_o.boss_hit_sample.post_cold == pytest.approx(0.0, abs=1e-9)
        assert res_o.boss_hit_sample.post_fire == pytest.approx(0.0, abs=1e-9)
        assert res_o.boss_hit_sample.post_light == pytest.approx(0.0, abs=1e-9)
        assert res_o.boss_hit_sample.post_chaos > 0.0
        assert res_o.boss.freeze_uptime == pytest.approx(0.0, abs=1e-9)
        assert res_o.boss.chill_uptime == pytest.approx(0.0, abs=1e-9)
        assert res_o.boss.shock_uptime == pytest.approx(0.0, abs=1e-9)
        assert res_o.boss.ignite_uptime == pytest.approx(0.0, abs=1e-9)
        assert res_o.boss.ignite_dps == pytest.approx(0.0, abs=1e-9)
        assert res_o.boss.mana_remnants_spawned == 0


# ---------------------------------------------------------------------------
# 4. Zero Free Rage, Sandblast Exact AD & Glory Pause, AS-Scaled Channel Cost,
#    Blade of Night DW/Q, Combo Finisher II Gate, Sniper's Mark Accumulator,
#    Impale Pre-Mitigation Extraction, Impaling Blade III (3 Impales), Herald Isolation
# ---------------------------------------------------------------------------


def test_round2_combat_mechanics_exact_invariants():
    stage = MAA_SWORD_SPEC.stage("Late")
    monster = scoring.endgame_boss_profile()

    # 1) Zero free Rage: Cyclone with NO Rage source stays at 0 Rage!
    st_no_rage = BuildState(
        spec=MAA_SWORD_SPEC,
        stage=stage,
        ascendancy_id="Duelist1",
        items=_maa_endgame_items(),
        skills=(EquippedSkill("Cyclone", gem_lv=10, role="boss"),),
    )
    ws_maa = resolve_character_stats(st_no_rage, 2)
    rep_nr, _ = simulate_timeline(st_no_rage, ws_maa, "boss")
    assert rep_nr.max_rage_reached == pytest.approx(0.0)

    # 2) AS-scaled Channelling cost (`Cyclone.txt:55`): Rapid Attacks II (+20% AS) scales per-second mana spend!
    st_fast_cyc = BuildState(
        spec=MAA_SWORD_SPEC,
        stage=stage,
        ascendancy_id="Duelist1",
        items=_maa_endgame_items(),
        skills=(EquippedSkill("Cyclone", supports=("Rapid Attacks II",), gem_lv=10, role="boss"),),
    )
    rep_fast, _ = simulate_timeline(st_fast_cyc, ws_maa, "boss")
    assert rep_nr.mana_report is not None and rep_fast.mana_report is not None
    assert rep_fast.mana_report.total_spent == pytest.approx(1.20 * rep_nr.mana_report.total_spent, rel=0.02)

    # 3) Sandblast parsed Level Effect AD (23% Lv13 -> 36% Lv20, NO 80% override!) + Glory pauses during Sand Disk!
    sb_sp = load_skill_spec("Sandblast")
    assert sb_sp.row_at(13).ad_pct == pytest.approx(23.0)
    assert sb_sp.row_at(20).ad_pct == pytest.approx(36.0)
    st_no_sb = BuildState(
        spec=MAA_SWORD_SPEC,
        stage=stage,
        ascendancy_id="Duelist1",
        items=_maa_endgame_items(),
        skills=(EquippedSkill("Cyclone", gem_lv=20, role="boss"),),
    )
    st_sb = BuildState(
        spec=MAA_SWORD_SPEC,
        stage=stage,
        ascendancy_id="Duelist1",
        items=_maa_endgame_items(),
        skills=(
            EquippedSkill("Cyclone", gem_lv=20, role="boss"),
            EquippedSkill("Sandblast", gem_lv=20, role="utility"),
        ),
    )
    rep_no_sb, _ = simulate_timeline(st_no_sb, ws_maa, "boss")
    rep_sb, _ = simulate_timeline(st_sb, ws_maa, "boss")
    sb_added_dps = rep_sb.direct_dps - rep_no_sb.direct_dps
    assert sb_added_dps > 0.0
    # 10s Sand Disk pauses Glory gain; 100 Glory takes >=5s to refill (10 Glory / 0.5s ICD) -> at most 3 casts in 48s!
    sb_hit = evaluate_skill_hit(ws_maa, st_sb.skills[1], monster)
    max_3_casts_dps = (3.0 * (10.0 / 0.15) * sb_hit.total_post_mit) / 48.0
    assert sb_added_dps <= max_3_casts_dps * 1.05

    # 3b) DW Cyclone full single-hand damage per hit & dual-hit leech!
    items_1h_cyc = _monk_endgame_items()
    items_1h_cyc["Ring1"] = im.build_unique(
        "Ring1",
        "Leech Ring",
        "Prismatic Ring",
        82,
        ("+70 to maximum Life", "Leeches 5% of Physical Damage as Life"),
    )
    items_dw_cyc = dict(items_1h_cyc)
    items_dw_cyc["Offhand1"] = im.build_unique(
        "Offhand1", "Off Dagger", "Honed Dagger", 82, items_1h_cyc["Weapon1"].unique_lines
    )
    st_cyc_1h = BuildState(
        spec=CHAYULA_DAGGER_SPEC,
        stage=stage,
        items=items_1h_cyc,
        skills=(EquippedSkill("Cyclone", supports=("Lifetap",), gem_lv=20, role="boss"),),
    )
    st_cyc_dw = BuildState(
        spec=CHAYULA_DAGGER_SPEC,
        stage=stage,
        items=items_dw_cyc,
        skills=(EquippedSkill("Cyclone", supports=("Lifetap",), gem_lv=20, role="boss"),),
    )
    rep_c1, _ = simulate_timeline(st_cyc_1h, resolve_character_stats(st_cyc_1h, 2), "boss")
    rep_cdw, _ = simulate_timeline(st_cyc_dw, resolve_character_stats(st_cyc_dw, 2), "boss")
    # Cyclone.txt:54: "While Dual Wielding, 35% less attack speed and both weapons Hit separately" -> 2 * 0.65 = 1.30x!
    assert rep_cdw.direct_dps == pytest.approx(1.30 * rep_c1.direct_dps, rel=0.03)
    assert rep_c1.life_report is not None and rep_cdw.life_report is not None
    assert rep_cdw.life_report.total_leech_effective > rep_c1.life_report.total_leech_effective

    # 4) Impale pre-mitigation extraction (`Impale.txt:526-527`): exact delta unscaled by player %inc/%more!
    eq_cyc = EquippedSkill("Cyclone", gem_lv=20, role="boss")
    h_no_imp = evaluate_skill_hit(ws_maa, eq_cyc, monster, extracted_impale_phys=0.0)
    h_imp = evaluate_skill_hit(ws_maa, eq_cyc, monster, extracted_impale_phys=1000.0)
    pre_total = h_no_imp.pre_phys * h_no_imp.crit_mult + 1000.0
    expected_post_phys = (
        pre_total * (1.0 - mech.enemy_armour_reduction(monster.armour, pre_total)) * h_no_imp.hit_chance
    )
    assert h_imp.post_phys == pytest.approx(expected_post_phys, rel=1e-6)
    assert h_imp.post_phys > h_no_imp.post_phys

    # 5) Impaling Blade III stores 3 Impales per trigger!
    assert get_support_effect("Impaling Blade III").impaling_blade_impales == 3
    st_ib3 = BuildState(
        spec=MAA_SWORD_SPEC,
        stage=stage,
        ascendancy_id="Duelist1",
        items=_maa_endgame_items(),
        skills=(EquippedSkill("Worldcutter", supports=("Impaling Blade III",), gem_lv=20, role="boss"),),
    )
    rep_ib3, _ = simulate_timeline(st_ib3, ws_maa, "boss")
    assert rep_ib3.impales_inflicted >= 3

    # 6) Herald-only build -> 0 DPS and illegal!
    st_herald_only = BuildState(
        spec=MAA_SWORD_SPEC,
        stage=stage,
        ascendancy_id="Duelist1",
        items=_maa_endgame_items(),
        skills=(EquippedSkill("Herald of Blood", gem_lv=20, role="boss"),),
    )
    res_ho = evaluate_build_state(st_herald_only)
    assert res_ho.boss.dps == pytest.approx(0.0)
    assert res_ho.legal is False

    # 7) Blade of Night DW 30% more AS + 20Q 20% extra Chaos vs 0Q!
    items_dw = _monk_endgame_items()
    items_dw["Offhand1"] = im.build_unique(
        "Offhand1", "Off Dagger", "Honed Dagger", 82, ("160% increased Physical Damage",)
    )
    ws_1h = resolve_character_stats(BuildState(spec=CHAYULA_DAGGER_SPEC, stage=stage, items=_monk_endgame_items()), 1)
    ws_dw = resolve_character_stats(BuildState(spec=CHAYULA_DAGGER_SPEC, stage=stage, items=items_dw), 1)
    h_bn_0q = evaluate_skill_hit(ws_1h, EquippedSkill("Blade of Night", gem_lv=20, quality=0), monster)
    h_bn_20q = evaluate_skill_hit(ws_1h, EquippedSkill("Blade of Night", gem_lv=20, quality=20), monster)
    h_bn_dw = evaluate_skill_hit(ws_dw, EquippedSkill("Blade of Night", gem_lv=20, quality=20), monster)
    assert h_bn_20q.pre_chaos > h_bn_0q.pre_chaos
    assert h_bn_dw.attack_time_s < h_bn_20q.attack_time_s

    # 8) Combo Finisher II blocks when combo < 8!
    st_cf_alone = BuildState(
        spec=MAA_SWORD_SPEC,
        stage=stage,
        ascendancy_id="Duelist1",
        items=_maa_endgame_items(),
        skills=(EquippedSkill("Worldcutter", supports=("Combo Finisher II",), gem_lv=20, role="boss"),),
    )
    rep_cf, _ = simulate_timeline(st_cf_alone, ws_maa, "boss")
    assert rep_cf.combo_blocked_cycles >= 1
    assert rep_cf.dps == pytest.approx(0.0)

    # 9) Sniper's Mark crit accumulator earns Frenzy even at low ~7.5% crit!
    st_sm = BuildState(
        spec=MAA_SWORD_SPEC,
        stage=stage,
        ascendancy_id="Duelist1",
        items=_maa_endgame_items(),
        skills=(
            EquippedSkill("Cyclone", gem_lv=20, role="boss"),
            EquippedSkill("Sniper's Mark", gem_lv=20, role="mark"),
            EquippedSkill("Charge Regulation", gem_lv=14, role="spirit"),
        ),
    )
    rep_sm, _ = simulate_timeline(st_sm, ws_maa, "boss")
    assert rep_sm.charge_reg_frenzy_uptime > 0.0
    assert load_skill_spec("Charge Regulation").row_at(14).extra_fields["frenzy_skill_speed_pct"] == pytest.approx(18.0)
    assert load_skill_spec("Charge Regulation").row_at(20).extra_fields["frenzy_skill_speed_pct"] == pytest.approx(19.0)

    # 10) Lucid Dreaming amplifies Into the Breach Purple Flame bonus!
    st_itb_0 = BuildState(
        spec=CHAYULA_DAGGER_SPEC,
        stage=CHAYULA_DAGGER_SPEC.stage("Late"),
        ascendancy_id="Monk3",
        items=_monk_endgame_items(),
        skills=(
            EquippedSkill("Blade of Night", gem_lv=20, role="boss"),
            EquippedSkill("Into the Breach", gem_lv=20, role="spirit", is_ascendancy_granted=True),
        ),
    )
    st_itb_ld = BuildState(
        spec=CHAYULA_DAGGER_SPEC,
        stage=CHAYULA_DAGGER_SPEC.stage("Late"),
        ascendancy_id="Monk3",
        asc_nodes=(NODE_LUCID_DREAMING,),
        items=_monk_endgame_items(),
        skills=st_itb_0.skills,
    )
    rep_itb0, _ = simulate_timeline(st_itb_0, resolve_character_stats(st_itb_0, 2), "boss")
    rep_itbld, _ = simulate_timeline(st_itb_ld, resolve_character_stats(st_itb_ld, 2), "boss")
    assert rep_itbld.purple_flame_stacks > rep_itb0.purple_flame_stacks
    assert rep_itbld.dps > rep_itb0.dps


# ---------------------------------------------------------------------------
# 5. Impale Self-Extraction Ban (`Whirling Blades`), WS2 `Belmund's Bane` Isolation,
#    Herald of Blood Bleed Gate, Keystones, Core Audit Invariants, & WS3 Engage
# ---------------------------------------------------------------------------


def test_impale_isolation_heralds_keystones_ws3_and_core_audit_invariants():
    stage = CHAYULA_DAGGER_SPEC.stage("Late")
    monster = scoring.endgame_boss_profile()

    # Whirling Blades never self-extracts; pairing with Blade Vortex extracts & generates Jagged Edge shards
    st_wb = BuildState(
        spec=CHAYULA_DAGGER_SPEC,
        stage=stage,
        ascendancy_id="Monk2",
        items=_monk_endgame_items(),
        skills=(
            EquippedSkill("Whirling Blades", gem_lv=20, role="boss"),
            EquippedSkill("Jagged Edge", gem_lv=20, role="spirit"),
        ),
    )
    rep_wb, _ = simulate_timeline(st_wb, resolve_character_stats(st_wb, 2), "boss")
    assert rep_wb.impales_inflicted > 0 and rep_wb.impales_extracted == 0 and rep_wb.avg_jagged_shards == 0.0

    st_wb_bv = BuildState(
        spec=CHAYULA_DAGGER_SPEC,
        stage=stage,
        ascendancy_id="Monk2",
        items=_monk_endgame_items(),
        skills=(
            EquippedSkill("Whirling Blades", gem_lv=20, role="boss"),
            EquippedSkill("Blade Vortex", gem_lv=20, role="clear"),
            EquippedSkill("Jagged Edge", gem_lv=20, role="spirit"),
        ),
    )
    rep_pair, _ = simulate_timeline(st_wb_bv, resolve_character_stats(st_wb_bv, 2), "boss")
    assert rep_pair.impales_extracted > 0 and rep_pair.avg_jagged_shards > 0.0

    # WS2 Belmund's Bane never leaks to WS1; per-WS Spirit ledgers
    items_bb = _monk_endgame_items()
    items_bb["Weapon2"] = make_belmunds_bane(slot="Weapon2")
    st_ws = BuildState(
        spec=CHAYULA_DAGGER_SPEC,
        stage=CHAYULA_DAGGER_SPEC.stage("Chase"),
        ascendancy_id="Monk2",
        ws1_nodes=(NODE_RAW_POWER,),
        ws2_nodes=(NODE_MASTERY_CONVICTION,),
        items=items_bb,
        skills=(
            EquippedSkill("Blade of Night", gem_lv=20, weapon_sets=frozenset({1, 2}), role="boss"),
            EquippedSkill("Wind Dancer", gem_lv=20, weapon_sets=frozenset({1}), role="spirit"),
            EquippedSkill("Ghost Dance", gem_lv=20, weapon_sets=frozenset({2}), role="spirit"),
        ),
    )
    res_ws = evaluate_build_state(st_ws)
    assert res_ws.ws1_stats.belmunds_bane_impales == 0 and res_ws.ws2_stats.belmunds_bane_impales == 5
    assert "Wind Dancer" in res_ws.spirit_ledger.reservations and "Ghost Dance" not in res_ws.spirit_ledger.reservations
    assert "Ghost Dance" in res_ws.spirit_ws2.reservations and "Wind Dancer" not in res_ws.spirit_ws2.reservations

    # Herald of Blood: 0 DPS with 0 bleed, >0 DPS with bleed + OWN supports scale Herald DPS!
    st_hob0 = BuildState(
        spec=MAA_SWORD_SPEC,
        stage=MAA_SWORD_SPEC.stage("Late"),
        ascendancy_id="Duelist1",
        items=_maa_endgame_items(),
        skills=(
            EquippedSkill("Cyclone", gem_lv=20, role="clear"),
            EquippedSkill("Herald of Blood", gem_lv=20, role="herald"),
        ),
    )
    assert simulate_timeline(st_hob0, resolve_character_stats(st_hob0, 1), "clear")[0].herald_dps == 0.0

    st_hob1 = BuildState(
        spec=MAA_SWORD_SPEC,
        stage=MAA_SWORD_SPEC.stage("Late"),
        ascendancy_id="Duelist1",
        items=_maa_endgame_items(),
        skills=(
            EquippedSkill("Bloodied Blade", supports=("Open Wound",), gem_lv=20, role="clear"),
            EquippedSkill("Herald of Blood", gem_lv=20, role="herald"),
        ),
    )
    st_hob_sup = BuildState(
        spec=MAA_SWORD_SPEC,
        stage=MAA_SWORD_SPEC.stage("Late"),
        ascendancy_id="Duelist1",
        items=_maa_endgame_items(),
        skills=(
            EquippedSkill("Bloodied Blade", supports=("Open Wound",), gem_lv=20, role="clear"),
            EquippedSkill("Herald of Blood", supports=("Concentrated Area",), gem_lv=20, role="herald"),
        ),
    )
    rep_h1 = simulate_timeline(st_hob1, resolve_character_stats(st_hob1, 1), "clear")[0]
    rep_hs = simulate_timeline(st_hob_sup, resolve_character_stats(st_hob_sup, 1), "clear")[0]
    assert rep_hs.herald_dps > rep_h1.herald_dps > 0.0

    # WS3 Engage with dual Greentusk applies Parried!
    items_ws3 = _maa_endgame_items()
    items_ws3["Weapon3"] = make_greentusk(slot="Weapon3")
    items_ws3["Offhand3"] = make_greentusk(slot="Offhand3")
    st_ws3 = BuildState(
        spec=MAA_SWORD_SPEC,
        stage=MAA_SWORD_SPEC.stage("Late"),
        ascendancy_id="Duelist1",
        asc_nodes=(NODE_MANIFOLD_MASTER,),
        items=items_ws3,
        skills=(
            EquippedSkill("Cyclone", gem_lv=20, weapon_sets=frozenset({1, 2}), role="boss"),
            EquippedSkill("Engage", gem_lv=20, weapon_sets=frozenset({3}), role="utility"),
        ),
    )
    res_ws3 = evaluate_build_state(st_ws3)
    assert res_ws3.ws3_stats is not None
    assert res_ws3.boss.ws3_engage_parried is True

    # Keystones: CI, Blood Magic, EB, MoM, RT, AoF, Iron Reflexes
    base_items = _monk_endgame_items()
    ws_p = resolve_character_stats(BuildState(spec=CHAYULA_DAGGER_SPEC, stage=stage, items=base_items), 1)
    assert (
        resolve_character_stats(
            BuildState(spec=CHAYULA_DAGGER_SPEC, stage=stage, shared_nodes=(KS_CHAOS_INOCULATION,), items=base_items), 1
        ).max_life
        == 1.0
    )
    ws_bm = resolve_character_stats(
        BuildState(spec=CHAYULA_DAGGER_SPEC, stage=stage, shared_nodes=(KS_BLOOD_MAGIC,), items=base_items), 2
    )
    assert (
        ws_bm.max_mana == 0.0
        and evaluate_skill_hit(ws_bm, EquippedSkill("Blade of Night", gem_lv=20), monster).life_cost > 0.0
    )
    ws_eb = resolve_character_stats(
        BuildState(spec=CHAYULA_DAGGER_SPEC, stage=stage, shared_nodes=(KS_ELDRITCH_BATTERY,), items=base_items), 1
    )
    assert ws_eb.max_es == 0.0 and ws_eb.max_mana == pytest.approx(ws_p.max_mana + ws_p.max_es, rel=1e-6)
    assert resolve_character_stats(
        BuildState(spec=CHAYULA_DAGGER_SPEC, stage=stage, shared_nodes=(KS_MIND_OVER_MATTER,), items=base_items), 1
    ).mana_regen_s == pytest.approx(0.5 * ws_p.mana_regen_s, rel=1e-6)
    ws_rt = resolve_character_stats(
        BuildState(spec=CHAYULA_DAGGER_SPEC, stage=stage, shared_nodes=(KS_RESOLUTE_TECHNIQUE,), items=base_items), 1
    )
    assert evaluate_skill_hit(ws_rt, EquippedSkill("Blade of Night", gem_lv=20), monster).crit_chance == 0.0
    h_aof = evaluate_skill_hit(
        resolve_character_stats(
            BuildState(spec=CHAYULA_DAGGER_SPEC, stage=stage, shared_nodes=(KS_AVATAR_OF_FIRE,), items=base_items), 1
        ),
        EquippedSkill("Blade of Night", gem_lv=20),
        monster,
    )
    assert h_aof.pre_phys == 0.0 and h_aof.pre_fire > 0.0
    ws_ir = resolve_character_stats(
        BuildState(spec=CHAYULA_DAGGER_SPEC, stage=stage, shared_nodes=(KS_IRON_REFLEXES,), items=base_items), 1
    )
    assert ws_ir.evasion_effective == 0.0 and ws_ir.armour == pytest.approx(
        ws_p.armour + ws_p.evasion_effective, rel=1e-6
    )

    # Conviction, Malice, Ancestral Call II, Blade Plunge 2.0x, Berserk self_drain_ok, Frantic Fighter, Archon
    st_bz_bad = BuildState(
        spec=MAA_SWORD_SPEC,
        stage=MAA_SWORD_SPEC.stage("Late"),
        items=_maa_endgame_items(life_regen_flat=0.0, life_leech=0.0),
        skills=(
            EquippedSkill("Cyclone", supports=("Rage II",), gem_lv=20, role="boss"),
            EquippedSkill("Berserk", gem_lv=20, role="spirit"),
        ),
    )
    assert simulate_timeline(st_bz_bad, resolve_character_stats(st_bz_bad, 2), "boss")[0].self_drain_ok is False
    st_bz_ok = BuildState(
        spec=MAA_SWORD_SPEC,
        stage=MAA_SWORD_SPEC.stage("Late"),
        items=_maa_endgame_items(life_regen_flat=200.0, life_leech=5.0),
        skills=(
            EquippedSkill("Cyclone", supports=("Rage II",), gem_lv=20, role="boss"),
            EquippedSkill("Berserk", gem_lv=20, role="spirit"),
        ),
    )
    assert simulate_timeline(st_bz_ok, resolve_character_stats(st_bz_ok, 2), "boss")[0].self_drain_ok is True
    ws_maa = resolve_character_stats(st_hob0, 2)
    assert evaluate_skill_hit(
        ws_maa, EquippedSkill("Blade Plunge", gem_lv=20, primed=True), monster
    ).attack_time_s == pytest.approx(
        2.0 * evaluate_skill_hit(ws_maa, EquippedSkill("Blade Plunge", gem_lv=20, primed=False), monster).attack_time_s,
        rel=1e-6,
    )
    st_ff = BuildState(
        spec=MAA_SWORD_SPEC,
        stage=MAA_SWORD_SPEC.stage("Late"),
        shared_nodes=(NODE_FRANTIC_FIGHTER,),
        items=_maa_endgame_items(),
    )
    ws_ff = resolve_character_stats(st_ff, 2)
    assert ws_ff.surrounded_boss_active is False
    # Without Constricting Command (-4), boss combat passes surrounded=False so Frantic Fighter does not apply.
    assert evaluate_skill_hit(
        ws_ff, EquippedSkill("Cyclone", gem_lv=20), monster, context="boss", surrounded=False
    ).total_post_mit == pytest.approx(
        evaluate_skill_hit(
            ws_maa, EquippedSkill("Cyclone", gem_lv=20), monster, context="boss", surrounded=False
        ).total_post_mit,
        rel=1e-9,
    )
    # When surrounded=True (e.g. Constricting Command -4 in boss or clear), Frantic Fighter applies cleanly.
    assert (
        evaluate_skill_hit(
            ws_ff, EquippedSkill("Cyclone", gem_lv=20), monster, context="boss", surrounded=True
        ).total_post_mit
        > evaluate_skill_hit(
            ws_ff, EquippedSkill("Cyclone", gem_lv=20), monster, context="boss", surrounded=False
        ).total_post_mit
    )


# ---------------------------------------------------------------------------
# 6. Complete Illegal Build Rejections (NEVER uncaught ValueError!) & Custom Bow End-to-End
# ---------------------------------------------------------------------------


def test_all_illegal_build_cases_return_legal_false_cleanly_and_custom_bow_evaluates():
    # 1) Invalid gem levels (Lv1 Blade of Night, Lv3 Whirling Blades) -> legal=False, NO ValueError!
    st_bad_lv = BuildState(
        spec=CHAYULA_DAGGER_SPEC,
        stage=CHAYULA_DAGGER_SPEC.stage("Late"),
        ascendancy_id="Monk2",
        items=_monk_endgame_items(),
        skills=(
            EquippedSkill("Blade of Night", gem_lv=1, role="boss"),
            EquippedSkill("Whirling Blades", gem_lv=3, role="clear"),
        ),
    )
    res_lv = evaluate_build_state(st_bad_lv)
    assert res_lv.legal is False
    assert any("invalid gem level" in v for v in res_lv.violations)

    # 2) Wrong asc_nodes, Weapon Mastery without Manifold Master, un-unlocked disconnected_nodes,
    #    unpriced unique under budget cap, wrong ascendancy skill (Archon of Chayula on Duelist)
    items_maa = _maa_endgame_items()
    items_maa["Ring2"] = im.build_unique(
        "Ring2", "Unpriced Mystery Ring", "Prismatic Ring", 75, ("+50 to maximum Life",)
    )
    items_maa["Offhand1"] = im.build_unique(
        "Offhand1", "Second 2H", "Greatsword", 75, ("100% increased Physical Damage",)
    )
    st_bad_maa = BuildState(
        spec=MAA_SWORD_SPEC,
        stage=MAA_SWORD_SPEC.stage("Early"),
        ascendancy_id="Duelist1",
        asc_nodes=(NODE_PROTECT_ME_FROM_HARM,),  # Monk Invoker node on Duelist!
        disconnected_nodes=(NODE_RAW_POWER,),  # No unlocking jewel!
        asc_choices={"ws2_mastery": NODE_MASTERY_MALICE},  # No Manifold Master!
        items=items_maa,
        skills=(
            EquippedSkill("Cyclone", gem_lv=18, role="boss"),
            EquippedSkill("Archon of Chayula", gem_lv=18, role="utility", is_ascendancy_granted=True),
        ),
    )
    res_maa = evaluate_build_state(st_bad_maa)
    assert res_maa.legal is False
    joined = "\n".join(res_maa.violations)
    assert "belongs to" in joined
    assert "Manifold Master" in joined
    assert "disconnected_nodes" in joined
    assert "Giant's Blood" in joined
    assert "Archon of Chayula" in joined
    assert "unpriced Unique" in joined

    # 3) Empty weapon slot with weapon-required skill + Lv73 Greatsword & Mageblood in Act 1
    st_act1_bad = BuildState(
        spec=MAA_SWORD_SPEC,
        stage=MAA_SWORD_SPEC.stage(1),
        items={
            "Belt1": im.make_mageblood("chase"),
        },
        skills=(EquippedSkill("Cyclone", gem_lv=7, role="boss"),),
    )
    res_a1 = evaluate_build_state(st_act1_bad)
    assert res_a1.legal is False
    j_a1 = "\n".join(res_a1.violations)
    assert "no weapon is equipped" in j_a1
    assert "req_lv" in j_a1 and "ilvl" in j_a1 and "traded Unique" in j_a1

    # 4) dual_wield_allowed=False rejects dual wielding; custom Ranger Bow evaluates end-to-end!
    bow_spec = make_custom_build_spec(
        build_id="ranger_bow_demo",
        display_name="Ranger Bow Demo",
        class_name="Ranger",
        allowed_ascendancies=("Ranger1", "Ranger3"),
        allowed_weapon_classes=("Bows",),
        dual_wield_allowed=False,
    )
    bow_item = im.LiteralItem(
        slot="Weapon1",
        rarity="Unique",
        name="Test Gemini Bow",
        base_name="Gemini Bow",
        ilvl=82,
        quality=20,
        unique_lines=["150% increased Physical Damage", "15% increased Attack Speed"],
    )
    finalize_unified_item(bow_item)
    st_bow = BuildState(
        spec=bow_spec,
        stage=bow_spec.stage("Late"),
        ascendancy_id="Ranger1",
        items={"Weapon1": bow_item},
        skills=(EquippedSkill("Whirling Blades", gem_lv=20, role="boss"),),
    )
    res_bow = evaluate_build_state(st_bow)
    assert res_bow.ws1_stats.weapon_classes == ("Bows",)
    assert res_bow.boss.dps > 0.0
    assert any("requires ('Daggers',)" in v for v in res_bow.violations)

    # Explicit dual_wield_allowed=False rejection (two 1H weapons on no-DW spec)
    no_dw_spec = make_custom_build_spec(
        build_id="monk_1h_only_demo",
        display_name="Monk 1H Only",
        class_name="Monk",
        allowed_ascendancies=("Monk2",),
        allowed_weapon_classes=("Daggers",),
        dual_wield_allowed=False,
    )
    items_dw_bad = _monk_endgame_items()
    items_dw_bad["Offhand1"] = im.build_unique(
        "Offhand1", "Off Dagger", "Honed Dagger", 82, ("120% increased Physical Damage",)
    )
    res_nodw = evaluate_build_state(
        BuildState(
            spec=no_dw_spec,
            stage=no_dw_spec.stage("Late"),
            ascendancy_id="Monk2",
            items=items_dw_bad,
            skills=(EquippedSkill("Blade of Night", gem_lv=20, role="boss"),),
        )
    )
    assert res_nodw.legal is False
    assert any("dual wielding disallowed" in v for v in res_nodw.violations)


# ---------------------------------------------------------------------------
# 7. Campaign (Acts 1–6) & Chase Rare Generation (10/10) + Global BASES Unmutated
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("spec", [CHAYULA_DAGGER_SPEC, MAA_SWORD_SPEC])
def test_campaign_and_chase_rares_pass_roll_policy_and_never_mutate_global_bases(spec):
    bases_before = set(im.BASES.keys())
    all_base_items()
    assert set(im.BASES.keys()) == bases_before

    arch = spec.default_armour_archetypes[0]
    for act in range(1, 7):
        st = spec.stage(act)
        assert st.ilvl_cap == rp.CAMPAIGN_ACT_MAX_AREA_LEVEL[act]
        weap_bases = legal_weapon_bases(spec.allowed_weapon_classes, st.ilvl_cap)
        assert weap_bases
        w_item = build_stage_rare_item("Weapon1", weap_bases[0].base_name, st, arch)
        assert w_item.ilvl <= st.ilvl_cap
        for slot in ("BodyArmour1", "Helm1", "Gloves1", "Boots1"):
            arm_bases = legal_armour_bases(slot, arch, st.ilvl_cap)
            assert arm_bases
            a_item = build_stage_rare_item(slot, arm_bases[0].base_name, st, arch)
            assert a_item.ilvl <= st.ilvl_cap

    st_chase = spec.stage("Chase")
    w_ch = legal_weapon_bases(spec.allowed_weapon_classes, st_chase.ilvl_cap)[0]
    build_stage_rare_item("Weapon1", w_ch.base_name, st_chase, arch)
    for slot in ("BodyArmour1", "Helm1", "Gloves1", "Boots1"):
        b_ch = legal_armour_bases(slot, arch, st_chase.ilvl_cap)[0]
        build_stage_rare_item(slot, b_ch.base_name, st_chase, arch)

    assert set(im.BASES.keys()) == bases_before
    assert len(legal_skills_for_spec(spec, st_chase)) > 10
    assert any(u.name == "Soul Tether" for u in legal_uniques_for_stage("Belt1", spec.stage("Early"), spec))
    assert all(u.name != "Mageblood" for u in legal_uniques_for_stage("Belt1", spec.stage("Early"), spec))


# ---------------------------------------------------------------------------
# 8. Wave 3 Post-Audit Priority-1 Parser & Simulator Mechanics Regressions
# ---------------------------------------------------------------------------


def test_wave3_post_audit_parsers_and_mechanics():
    from sebbuild_poe2.core import jewel_engine as je
    from sebbuild_poe2.unified import catalog as cat
    from sebbuild_poe2.unified import optimizer as uopt

    # 1) Charged Slash 75% Phys -> Lightning conversion
    cs = load_skill_spec("Charged Slash")
    assert cs.skill_conversions.get("physical", {}).get("lightning") == pytest.approx(0.75)

    # 2) Runeforged Grasping Mail (Lv65, 61 STR, 61 DEX), Heavy Belt (Lv50), Laced Boots (pure EV, 17 DEX)
    rgm = cat.get_base_def("Runeforged Grasping Mail")
    assert (rgm.req_lv, rgm.req_str, rgm.req_dex) == (65, 61, 61)
    assert im.BASES["Heavy Belt"].req_lv == 50
    assert cat.get_base_def("Heavy Belt").req_lv == 50
    lb = cat.get_base_def("Laced Boots")
    assert (lb.req_lv, lb.req_dex, lb.base_es) == (11, 17, 0.0)
    assert lb.base_evasion > 0.0

    # 3) Scalar Movement Speed boots roll real MS on Act 1 -> Chase
    for st_key, exp_ms in (("Act 1", 10.0), ("Act 4", 25.0), ("Late", 30.0), ("Chase", 35.0)):
        st = CHAYULA_DAGGER_SPEC.stage(st_key)
        b_base = legal_armour_bases("Boots1", "ev", min(st.ilvl_cap, st.char_lv))[0].base_name
        b_item = build_stage_rare_item("Boots1", b_base, st, "ev")
        assert b_item.computed_global.get("inc_ms", 0.0) >= exp_ms

    # 4) PoB2 base compatibility: Enriched Bloodstone Amulet excluded; Bloodstone Amulet legal
    ams_82 = uopt._legal_jewellery_bases("Amulets", 82)
    assert "Enriched Bloodstone Amulet" not in ams_82
    assert "Bloodstone Amulet" in ams_82

    # 5) Original Sin explicit Presence line & Shadow Assault exact Shade Dash table (199% Lv13, 281% Lv20)
    osin = cat.make_original_sin()
    assert any("Chaos Resistance" in ln and "0" in ln for ln in osin.all_explicit_lines())
    sa = load_skill_spec("Shadow Assault")
    assert sa.row_at(13).extra_fields.get("shade_dash_ad_pct") == pytest.approx(199.0)
    assert sa.row_at(20).extra_fields.get("shade_dash_ad_pct") == pytest.approx(281.0)

    # 6) Blade Vortex Impale-gated: 0 Impale sources => 0 DPS!
    st_late = CHAYULA_DAGGER_SPEC.stage("Late")
    st_bv0 = BuildState(
        spec=CHAYULA_DAGGER_SPEC,
        stage=st_late,
        items=_monk_endgame_items(),
        skills=(EquippedSkill("Blade Vortex", gem_lv=20, role="boss"),),
    )
    rep_bv0, _ = simulate_timeline(st_bv0, resolve_character_stats(st_bv0, 2), "boss")
    assert rep_bv0.dps == 0.0

    # 7) Attrition: 0% on normal clear mobs; 1% per 2s on Rare/Unique bosses (NOT 1%/1s)
    st_att0 = BuildState(
        spec=MAA_SWORD_SPEC,
        stage=MAA_SWORD_SPEC.stage("Late"),
        items=_maa_endgame_items(),
        skills=(EquippedSkill("Cyclone", gem_lv=20, role="clear"),),
    )
    st_att1 = BuildState(
        spec=MAA_SWORD_SPEC,
        stage=MAA_SWORD_SPEC.stage("Late"),
        items=_maa_endgame_items(),
        skills=(
            EquippedSkill("Cyclone", gem_lv=20, role="clear"),
            EquippedSkill("Attrition", gem_lv=20, role="spirit"),
        ),
    )
    clr0 = simulate_timeline(st_att0, resolve_character_stats(st_att0, 1), "clear")[0].dps
    clr1 = simulate_timeline(st_att1, resolve_character_stats(st_att1, 1), "clear")[0].dps
    boss0 = simulate_timeline(st_att0, resolve_character_stats(st_att0, 2), "boss")[0].dps
    boss1 = simulate_timeline(st_att1, resolve_character_stats(st_att1, 2), "boss")[0].dps
    assert clr1 == pytest.approx(clr0, rel=1e-6)
    assert boss1 > boss0 * 1.05

    # 8) Concentrated Area (50% less AoE) penalizes Clear DPS!
    st_clr_base = BuildState(
        spec=MAA_SWORD_SPEC,
        stage=MAA_SWORD_SPEC.stage("Late"),
        items=_maa_endgame_items(),
        skills=(EquippedSkill("Cyclone", gem_lv=20, role="clear"),),
    )
    st_clr_conc = BuildState(
        spec=MAA_SWORD_SPEC,
        stage=MAA_SWORD_SPEC.stage("Late"),
        items=_maa_endgame_items(),
        skills=(EquippedSkill("Cyclone", supports=("Concentrated Area",), gem_lv=20, role="clear"),),
    )
    d_base = simulate_timeline(st_clr_base, resolve_character_stats(st_clr_base, 1), "clear")[0].dps
    d_conc = simulate_timeline(st_clr_conc, resolve_character_stats(st_clr_conc, 1), "clear")[0].dps
    assert d_conc < d_base

    # 9) AgainstTheDarknessJewel & PrismOfBeliefJewel strictly increase hit DPS in sim.py
    geom = je.get_default_geometry()
    sock = min(
        (sid for sid in geom.regular_jewel_sockets if sid not in je.ALL_SINISTER_JEWEL_SOCKET_IDS),
        key=int,
    )
    notable_in_rad = next(nid for nid in geom.nodes_in_circle(sock, "small") if geom.is_notable_passive(nid))
    m_boss = scoring.endgame_boss_profile()
    base_st = BuildState(
        spec=CHAYULA_DAGGER_SPEC,
        stage=st_late,
        shared_nodes=(sock, notable_in_rad),
        items=_monk_endgame_items(),
        skills=(EquippedSkill("Blade of Night", gem_lv=20, role="boss"),),
    )
    h_base = evaluate_skill_hit(resolve_character_stats(base_st, 2), base_st.skills[0], m_boss)
    atd_st = BuildState(
        spec=CHAYULA_DAGGER_SPEC,
        stage=st_late,
        shared_nodes=(sock, notable_in_rad),
        jewels={
            sock: je.AgainstTheDarknessJewel(
                socket_nid=sock,
                mods=(je.AgainstTheDarknessModRoll(mod_key="notable_extra_cold", value=4.0),),
            )
        },
        items=_monk_endgame_items(),
        skills=(EquippedSkill("Blade of Night", gem_lv=20, role="boss"),),
    )
    h_atd = evaluate_skill_hit(resolve_character_stats(atd_st, 2), atd_st.skills[0], m_boss)
    assert h_atd.total_post_mit > h_base.total_post_mit
    pob_st = BuildState(
        spec=CHAYULA_DAGGER_SPEC,
        stage=st_late,
        shared_nodes=(sock, notable_in_rad),
        jewels={sock: je.PrismOfBeliefJewel(skill_name="Blade of Night", level_bonus=3, socket_nid=sock)},
        items=_monk_endgame_items(),
        skills=(EquippedSkill("Blade of Night", gem_lv=20, role="boss"),),
    )
    h_pob = evaluate_skill_hit(resolve_character_stats(pob_st, 2), pob_st.skills[0], m_boss)
    assert h_pob.total_post_mit > h_base.total_post_mit

    # 10) Duelist class-overridden start node 59915 yields real non-zero stats via class eff_nodes
    ws_duel0 = resolve_character_stats(
        BuildState(spec=MAA_SWORD_SPEC, stage=MAA_SWORD_SPEC.stage("Late"), items=_maa_endgame_items()), 1
    )
    ws_duel1 = resolve_character_stats(
        BuildState(
            spec=MAA_SWORD_SPEC,
            stage=MAA_SWORD_SPEC.stage("Late"),
            shared_nodes=("59915",),
            items=_maa_endgame_items(),
        ),
        1,
    )
    assert ws_duel1.tree_stats != ws_duel0.tree_stats

    # 11) Soul Tether 5% ES/s drain fails self_drain_ok when ES > 0 and recovery == 0
    items_st = _monk_endgame_items()
    items_st["Belt1"] = im.make_soul_tether()
    st_tether = BuildState(
        spec=CHAYULA_DAGGER_SPEC,
        stage=st_late,
        items=items_st,
        skills=(EquippedSkill("Blade of Night", gem_lv=20, role="boss"),),
    )
    res_tether = evaluate_build_state(st_tether)
    assert res_tether.ws2_stats.gear_stats.get("es_degen_pct_per_sec", 0.0) == pytest.approx(5.0)
    assert res_tether.boss.self_drain_ok is False


def test_wave3_round2_audit_mechanics_and_fail_closed_regressions():
    """Focused regressions for Round 2 audit fixes: Eviscerate Frenzy, Withered DoT-only, self_drain 50%, fail-closed affixes, 7 bases."""
    import copy

    from sebbuild_poe2.unified import catalog as cat
    from sebbuild_poe2.unified.sim import rare_item_affix_ranges_and_values, validate_rare_affix_integrity

    # 1) Eviscerate Priority-1 Frenzy Charge requirement (`Eviscerate.txt:47-63`)
    ev_sp = load_skill_spec("Eviscerate")
    assert ev_sp.requires_frenzy_charges == 1
    assert ev_sp.consumes_frenzy_charges is True
    assert ev_sp.cannot_gain_frenzy_during_use is True
    assert ev_sp.strikes_per_frenzy_charge == 3
    assert ev_sp.charge_more_as == pytest.approx(5.80)

    st_ev0 = BuildState(
        spec=MAA_SWORD_SPEC,
        stage=MAA_SWORD_SPEC.stage("Late"),
        items=_maa_endgame_items(),
        skills=(EquippedSkill("Eviscerate", gem_lv=20, role="boss"),),
    )
    res_ev0 = evaluate_build_state(st_ev0)
    assert res_ev0.legal is False
    assert any("Frenzy Charge" in v for v in res_ev0.violations)
    assert res_ev0.boss.dps == 0.0

    # 2) Withered is DoT-only (5% increased DoT taken/stack; does NOT boost Chaos Hit damage!)
    m_boss = scoring.endgame_boss_profile()
    st_ch = BuildState(
        spec=CHAYULA_DAGGER_SPEC,
        stage=CHAYULA_DAGGER_SPEC.stage("Late"),
        items={**_monk_endgame_items(), "Ring1": cat.make_original_sin()},
        skills=(EquippedSkill("Blade of Night", gem_lv=20, role="boss"),),
    )
    ws_ch = resolve_character_stats(st_ch, 2)
    h_w0 = evaluate_skill_hit(ws_ch, st_ch.skills[0], m_boss, wither_stacks=0)
    h_w10 = evaluate_skill_hit(ws_ch, st_ch.skills[0], m_boss, wither_stacks=10)
    assert h_w0.post_chaos > 0.0
    assert h_w10.post_chaos == pytest.approx(h_w0.post_chaos, rel=1e-9)

    # Withering Presence DOES amplify Bleed DoT in timeline!
    st_bl0 = BuildState(
        spec=MAA_SWORD_SPEC,
        stage=MAA_SWORD_SPEC.stage("Late"),
        items=_maa_endgame_items(),
        skills=(EquippedSkill("Bloodied Blade", gem_lv=20, role="boss"),),
    )
    st_bl_w = BuildState(
        spec=MAA_SWORD_SPEC,
        stage=MAA_SWORD_SPEC.stage("Late"),
        items=_maa_endgame_items(),
        skills=(
            EquippedSkill("Bloodied Blade", gem_lv=20, role="boss"),
            EquippedSkill("Withering Presence", gem_lv=20, role="spirit"),
        ),
    )
    rep_bl0, _ = simulate_timeline(st_bl0, resolve_character_stats(st_bl0, 2), "boss")
    rep_bl_w, _ = simulate_timeline(st_bl_w, resolve_character_stats(st_bl_w, 2), "boss")
    assert rep_bl0.bleed_dps > 0.0
    assert rep_bl_w.bleed_dps > rep_bl0.bleed_dps * 1.15

    # 3) 100x self_drain_ok unit fix: draining down to ~8% HP (well below 50% gate) MUST fail self_drain_ok!
    st_drain_low = BuildState(
        spec=MAA_SWORD_SPEC,
        stage=MAA_SWORD_SPEC.stage("Late"),
        items=_maa_endgame_items(life_regen_flat=30.0, life_leech=0.0),
        skills=(
            EquippedSkill("Cyclone", supports=("Rage II",), gem_lv=20, role="boss"),
            EquippedSkill("Berserk", gem_lv=20, role="spirit"),
        ),
    )
    rep_dl, _ = simulate_timeline(st_drain_low, resolve_character_stats(st_drain_low, 2), "boss")
    assert rep_dl.min_self_life_pct < 50.0
    assert rep_dl.self_drain_ok is False

    # 4) All 7 Priority-1 corrected base definitions
    vl = cat.get_base_def("Vampiric Longsword")
    assert (vl.req_lv, vl.phys_min, vl.phys_max, vl.req_str, vl.req_dex) == (9, 15.0, 25.0, 14, 11)
    rbs = cat.get_base_def("Runeforged Bastard Sword")
    assert rbs.base_crit == pytest.approx(5.0)
    ss = cat.get_base_def("Sanctuary Sword")
    assert (ss.phys_min, ss.phys_max) == (10.0, 17.0)
    wt = cat.get_base_def("Wicker Tiara")
    assert (wt.req_lv, wt.req_int, wt.base_es) == (10, 17, 29.0)
    gw = cat.get_base_def("Gauze Wraps")
    assert (gw.req_lv, gw.req_dex, gw.req_int, gw.base_evasion, gw.base_es) == (4, 6, 6, 9.0, 6.0)
    assert cat.get_base_def("Amethyst Ring").req_lv == 20
    assert cat.get_base_def("Prismatic Ring").req_lv == 35

    # 5) Fail-closed rare affix validation: v < lo (-99%), affix.level > ilvl, and missing mod table ALL emit violations!
    st_late = MAA_SWORD_SPEC.stage("Late")
    w_base = legal_weapon_bases(MAA_SWORD_SPEC.allowed_weapon_classes, st_late.ilvl_cap)[0].base_name
    rare_ok = build_stage_rare_item("Weapon1", w_base, st_late, "ar")
    assert rare_ok.affixes
    from dataclasses import replace

    bad_low = copy.deepcopy(rare_ok)
    ranged_idx = next(
        i for i, a in enumerate(bad_low.affixes) if rare_item_affix_ranges_and_values(replace(bad_low, affixes=[a]))
    )
    bad_low.affixes[ranged_idx] = replace(
        bad_low.affixes[ranged_idx],
        values=(-99.0,) * len(bad_low.affixes[ranged_idx].values),
    )
    errs_low = rp.validate_rare_item_policy(
        "late",
        slot="Weapon1",
        item_name=bad_low.name,
        explicit_lines=bad_low.all_explicit_lines(),
        affix_tiers=[a.affix_tier for a in bad_low.affixes],
        affix_mod_count=len(bad_low.affixes),
        affix_ranges_and_values=rare_item_affix_ranges_and_values(bad_low),
    )
    assert any("out of legal tier range" in e for e in errs_low)

    bad_tbl = copy.deepcopy(rare_ok)
    bad_tbl.affixes[0] = replace(
        bad_tbl.affixes[0],
        table="nonexistent_mod_table",
        mod_name="BogusMod",
        values=(10.0,),
        affix_tier=1,
        level=99,
    )
    errs_int = validate_rare_affix_integrity(bad_tbl, "Weapon1")
    assert any("unknown/missing mod table" in e for e in errs_int)

    bad_ilvl = copy.deepcopy(rare_ok)
    bad_ilvl.ilvl = 1
    errs_ilvl = validate_rare_affix_integrity(bad_ilvl, "Weapon1")
    assert any("requires ilvl" in e for e in errs_ilvl)


def test_wave3_endgame_power_parity_lv40_mageblood_and_rare_profiles():
    """Verify Lv40 gem scaling, clean PoB2 Mageblood export, endgame offensive rare profiles, and Remnant/Overabundance II."""
    from sebbuild_poe2.unified import catalog as cat
    from sebbuild_poe2.unified import export as uexp
    from sebbuild_poe2.unified.sim import _effective_gem_lv

    # 1) Lv40 Level Effect table + +Level of all Melee Skills stacking up to Lv34+ (Weapons + Gloves + Amulet + Lv21)
    sa_sp = load_skill_spec("Shadow Assault")
    wc_sp = load_skill_spec("Worldcutter")
    assert 34 in sa_sp.levels and 40 in sa_sp.levels
    assert sa_sp.row_at(34).ad_pct > sa_sp.row_at(20).ad_pct * 1.8
    assert 34 in wc_sp.levels and wc_sp.row_at(34).ad_pct > wc_sp.row_at(20).ad_pct * 1.5

    st_ch_m = CHAYULA_DAGGER_SPEC.stage("Chase")
    d_base = legal_weapon_bases(("Daggers",), st_ch_m.ilvl_cap)[0].base_name
    w1_tri = build_stage_rare_item("Weapon1", d_base, st_ch_m, "ev_es", weapon_style="tri_ele_crit")
    w2_tri = build_stage_rare_item("Offhand1", d_base, st_ch_m, "ev_es", weapon_style="tri_ele_crit")
    gl_tri = build_stage_rare_item(
        "Gloves1",
        legal_armour_bases("Gloves1", "ev_es", 82)[0].base_name,
        st_ch_m,
        "ev_es",
        weapon_style="tri_ele_crit",
    )
    am_tri = build_stage_rare_item("Amulet1", "Lapis Amulet", st_ch_m, "ev_es", weapon_style="tri_ele_crit")
    hl_tri = build_stage_rare_item(
        "Helm1",
        legal_armour_bases("Helm1", "es", 82)[0].base_name,
        st_ch_m,
        "es",
        weapon_style="tri_ele_crit",
        ci_es_mode=True,
    )
    rg_tri = build_stage_rare_item("Ring1", "Prismatic Ring", st_ch_m, "ev_es", weapon_style="tri_ele_crit")
    assert w1_tri.computed_global.get("melee_gem_lv", 0.0) >= 3.0
    assert gl_tri.computed_global.get("melee_gem_lv", 0.0) >= 2.0
    assert am_tri.computed_global.get("melee_gem_lv", 0.0) >= 3.0
    assert am_tri.computed_global.get("spirit", 0.0) >= 40.0
    assert am_tri.computed_global.get("inc_crit", 0.0) > 0.0
    assert hl_tri.computed_global.get("inc_crit", 0.0) > 0.0
    assert rg_tri.computed_global.get("glob_light_max", 0.0) > 0.0
    assert w1_tri.computed_local.get("edps", 0.0) > 200.0
    assert w1_tri.computed_local.get("crit_chance", 0.0) > cat.get_base_def(d_base).base_crit

    st_lv34 = BuildState(
        spec=CHAYULA_DAGGER_SPEC,
        stage=st_ch_m,
        items={
            "Weapon1": w1_tri,
            "Offhand1": w2_tri,
            "Gloves1": gl_tri,
            "Amulet1": am_tri,
            "Helm1": hl_tri,
            "Ring1": rg_tri,
        },
        skills=(EquippedSkill("Shadow Assault", gem_lv=21, role="boss"),),
    )
    ws_34 = resolve_character_stats(st_lv34, 2)
    eff_lv = _effective_gem_lv(st_lv34.skills[0], sa_sp, ws_34)
    assert eff_lv >= 32

    # 2) Phys-crit 2H Sword + Gloves + Amulet + Rings + Helm pass roll_policy in Late & Chase, while Early stays generic
    st_ch_a = MAA_SWORD_SPEC.stage("Chase")
    sw_base = legal_weapon_bases(("Two Hand Swords",), 82)[0].base_name
    sw_ch = build_stage_rare_item("Weapon1", sw_base, st_ch_a, "ar", weapon_style="phys_crit")
    assert sw_ch.computed_global.get("melee_gem_lv", 0.0) >= 4.0
    assert sw_ch.computed_local.get("pdps", 0.0) > 350.0
    sw_early = build_stage_rare_item(
        "Weapon1",
        legal_weapon_bases(("Two Hand Swords",), 75)[0].base_name,
        MAA_SWORD_SPEC.stage("Early"),
        "ar",
        weapon_style="phys_crit",
    )
    assert sw_early.computed_global.get("melee_gem_lv", 0.0) == 0.0

    # 3) Clean PoB2-parseable Mageblood (ZERO 'Mageblood Legacy (...):' prefix!)
    mb = cat.make_unified_mageblood("chase")
    mb_txt = uexp.format_unified_pob_item(mb)
    assert "Mageblood Legacy (" not in mb_txt
    assert "105% increased Critical Hit Chance" in mb_txt
    assert "42% increased Movement Speed" in mb_txt
    assert "+63% to all Elemental Resistances" in mb_txt
    assert mb.computed_global.get("inc_crit", 0.0) == pytest.approx(105.0)
    assert mb.computed_global.get("inc_ms", 0.0) == pytest.approx(42.0)

    # 4) Overabundance II +1 Limit scales Shadow Assault & Remnant supports boost Into the Breach
    assert get_support_effect("Overabundance II").extra_limit == 1
    assert get_support_effect("Abundant Remnants II").remnant_extra_chance == pytest.approx(0.35)
    assert get_support_effect("Harmonic Remnants II").remnant_pickup_inc == pytest.approx(0.60)
    assert get_support_effect("Remnant Potency").remnant_effect_inc == pytest.approx(0.25)
    st_sa0 = BuildState(
        spec=CHAYULA_DAGGER_SPEC,
        stage=st_ch_m,
        items=_monk_endgame_items(),
        skills=(EquippedSkill("Shadow Assault", gem_lv=20, role="boss"),),
    )
    st_sa1 = BuildState(
        spec=CHAYULA_DAGGER_SPEC,
        stage=st_ch_m,
        items=_monk_endgame_items(),
        skills=(EquippedSkill("Shadow Assault", supports=("Overabundance II",), gem_lv=20, role="boss"),),
    )
    d0 = simulate_timeline(st_sa0, resolve_character_stats(st_sa0, 2), "boss")[0].dps
    d1 = simulate_timeline(st_sa1, resolve_character_stats(st_sa1, 2), "boss")[0].dps
    # PoE2 1.0 (Keywords.txt:7408): base Shade Limit = 3 -> 4 shades (+ Overabundance II's 40% less duration)
    assert d1 > d0 * 1.15
