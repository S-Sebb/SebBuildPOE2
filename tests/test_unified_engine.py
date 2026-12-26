"""Exact-value & audit-invariant tests for the unified PoE2 1.0+ build engine (`src/sebbuild_poe2/unified/`).

Zero heavy mocking — every test runs the real Priority-1 datamine catalog, real `core/` mechanics
and sustain ledgers, and the single unified `evaluate_build_state()` engine.
"""

from __future__ import annotations

import pytest

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.core import scoring
from sebbuild_poe2.unified import (
    KS_AVATAR_OF_FIRE,
    KS_BLOOD_MAGIC,
    KS_CHAOS_INOCULATION,
    KS_ELDRITCH_BATTERY,
    KS_IRON_REFLEXES,
    KS_MIND_OVER_MATTER,
    KS_RESOLUTE_TECHNIQUE,
    MAA_SWORD_SPEC,
    MONK_DAGGER_SPEC,
    BuildState,
    EquippedSkill,
    all_base_items,
    build_stage_rare_item,
    evaluate_build_state,
    evaluate_skill_hit,
    get_support_effect,
    legal_armour_bases,
    legal_skills_for_spec,
    legal_uniques_for_stage,
    legal_weapon_bases,
    load_skill_spec,
    make_belmunds_bane,
    make_custom_build_spec,
    make_original_sin,
    resolve_character_stats,
    simulate_timeline,
)
from sebbuild_poe2.unified.sim import (
    NODE_FRANTIC_FIGHTER,
    NODE_MASTERY_CONVICTION,
    NODE_MASTERY_MALICE,
    NODE_RAW_POWER,
)


def _monk_endgame_items(*, include_original_sin: bool = False, big_ele: bool = False) -> dict[str, im.LiteralItem]:
    stage = MONK_DAGGER_SPEC.stage("Late")
    weap_lines = (
        (
            "160% increased Physical Damage",
            "Adds 25 to 55 Physical Damage",
            "Adds 45000 to 65000 Cold Damage",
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
# 1. Exact Hand-Verified Math: +15% Increased Damage & 5% Fractional Leech
# ---------------------------------------------------------------------------


def test_hand_verified_15pct_increased_damage_and_fractional_5pct_leech():
    stage = MAA_SWORD_SPEC.stage("Late")
    monster = scoring.endgame_boss_profile()
    st = BuildState(
        spec=MAA_SWORD_SPEC,
        stage=stage,
        ascendancy_id="Duelist1",
        items=_maa_endgame_items(life_leech=5.0),
        skills=(EquippedSkill("Cyclone", gem_lv=20, role="boss"),),
    )
    ws_base = resolve_character_stats(st, 2)
    h_base = evaluate_skill_hit(ws_base, st.skills[0], monster)

    # Inject +15% increased Physical Damage -> pre_phys MUST scale by EXACTLY 1.15x (NOT 16x!)
    ws_plus15 = resolve_character_stats(st, 2)
    ws_plus15.tree_stats["inc_phys"] = ws_plus15.tree_stats.get("inc_phys", 0.0) + 15.0
    h_plus15 = evaluate_skill_hit(ws_plus15, st.skills[0], monster)
    assert h_plus15.pre_phys / h_base.pre_phys == pytest.approx(1.15, rel=1e-6)

    # Hand-calculated 5% leech check: LeechSustainLedger MUST receive 0.05 (NOT 5.0 = 500%!)
    rep, _ = simulate_timeline(st, ws_base, "boss")
    assert rep.life_report is not None
    expected_single_hit_leech = mech.leech_hit_amount(
        total_hit=h_base.total_post_mit,
        eligible_hit=h_base.post_phys,
        leech_pct=0.05,
        monster_level=82,
    )
    # Verify actual ledger leech_pct is fractional 0.05 via exact comparison on a fresh hit
    test_ledger = mech.leech_hit_amount(
        total_hit=10_000.0, eligible_hit=10_000.0, leech_pct=ws_base.life_leech_pct / 100.0, monster_level=82
    )
    assert test_ledger == pytest.approx(mech.leech_hit_amount(10_000.0, 10_000.0, 0.05, monster_level=82), rel=1e-9)
    assert expected_single_hit_leech < 0.01 * h_base.post_phys  # Lv82 93.16% leech res -> ~0.34% effective!


# ---------------------------------------------------------------------------
# 2. Positive Ailment Uptimes & Ignite DoT vs Original Sin Zero-Ele Suppression
# ---------------------------------------------------------------------------


def test_positive_ailment_uptimes_and_ignite_dps_vs_original_sin():
    stage = MONK_DAGGER_SPEC.stage("Chase")
    st_ele = BuildState(
        spec=MONK_DAGGER_SPEC,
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

    # With Original Sin (and no Threads of Chaos): ~0 Cold/Fire/Lightning ailments, 0 Ignite DPS, 0 Mana Remnants!
    for sname in ("Whirling Blades", "Blade of Night"):
        st_osin = BuildState(
            spec=MONK_DAGGER_SPEC,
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
# 3. Impale Self-Extraction Ban (`Whirling Blades`) & Secondary Extractor (`Blade Vortex`)
# ---------------------------------------------------------------------------


def test_whirling_blades_never_self_extracts_and_blade_vortex_extracts_impales():
    stage = MONK_DAGGER_SPEC.stage("Late")
    # Whirling Blades alone inherently Impales -> MUST NEVER extract its own Impales!
    st_wb_only = BuildState(
        spec=MONK_DAGGER_SPEC,
        stage=stage,
        ascendancy_id="Monk2",
        items=_monk_endgame_items(),
        skills=(
            EquippedSkill("Whirling Blades", gem_lv=20, role="boss"),
            EquippedSkill("Jagged Edge", gem_lv=20, role="spirit"),
        ),
    )
    rep_wb, _ = simulate_timeline(st_wb_only, resolve_character_stats(st_wb_only, 2), "boss")
    assert rep_wb.impales_inflicted > 0
    assert rep_wb.impales_extracted == 0
    assert rep_wb.avg_jagged_shards == pytest.approx(0.0, abs=1e-9)

    # Pairing Whirling Blades with Blade Vortex (Cannot Impale) extracts Impales and builds Jagged Edge shards!
    st_wb_bv = BuildState(
        spec=MONK_DAGGER_SPEC,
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
    assert rep_pair.impales_inflicted > 0
    assert rep_pair.impales_extracted > 0
    assert rep_pair.avg_jagged_shards > 0.0


# ---------------------------------------------------------------------------
# 4. Strict WS1/WS2/WS3 Isolation (Belmund's Bane on WS2 NEVER leaks to WS1!)
# ---------------------------------------------------------------------------


def test_ws2_belmunds_bane_never_leaks_to_ws1_and_per_ws_spirit():
    stage = MONK_DAGGER_SPEC.stage("Chase")
    items = _monk_endgame_items()
    items["Weapon2"] = make_belmunds_bane(slot="Weapon2")
    st = BuildState(
        spec=MONK_DAGGER_SPEC,
        stage=stage,
        ascendancy_id="Monk2",
        ws1_nodes=(NODE_RAW_POWER,),
        ws2_nodes=(NODE_MASTERY_CONVICTION,),
        items=items,
        skills=(
            EquippedSkill("Blade of Night", gem_lv=20, weapon_sets=frozenset({1, 2}), role="boss"),
            EquippedSkill("Wind Dancer", gem_lv=20, weapon_sets=frozenset({1}), role="spirit"),
            EquippedSkill("Ghost Dance", gem_lv=20, weapon_sets=frozenset({2}), role="spirit"),
        ),
    )
    res = evaluate_build_state(st)
    assert res.ws1_stats.belmunds_bane_impales == 0
    assert res.ws2_stats.belmunds_bane_impales == 5
    assert res.ws1_stats.intelligence == res.ws2_stats.intelligence + 10
    assert res.ws1_stats.phys_hits_lucky is False
    assert res.ws2_stats.phys_hits_lucky is True
    assert "Wind Dancer" in res.spirit_ledger.reservations
    assert "Ghost Dance" not in res.spirit_ledger.reservations
    assert "Ghost Dance" in res.spirit_ws2.reservations
    assert "Wind Dancer" not in res.spirit_ws2.reservations


# ---------------------------------------------------------------------------
# 5. Herald of Blood Zero DPS With Zero Bleed vs Real Bleed Explosion
# ---------------------------------------------------------------------------


def test_herald_of_blood_zero_dps_without_bleed_and_nonzero_with_bleed():
    stage = MAA_SWORD_SPEC.stage("Late")
    st_no_bleed = BuildState(
        spec=MAA_SWORD_SPEC,
        stage=stage,
        ascendancy_id="Duelist1",
        items=_maa_endgame_items(),
        skills=(
            EquippedSkill("Cyclone", gem_lv=20, role="clear"),
            EquippedSkill("Herald of Blood", gem_lv=20, role="herald"),
        ),
    )
    rep_no, _ = simulate_timeline(st_no_bleed, resolve_character_stats(st_no_bleed, 1), "clear")
    assert rep_no.bleed_dps == pytest.approx(0.0, abs=1e-9)
    assert rep_no.herald_dps == pytest.approx(0.0, abs=1e-9)

    st_bleed = BuildState(
        spec=MAA_SWORD_SPEC,
        stage=stage,
        ascendancy_id="Duelist1",
        items=_maa_endgame_items(),
        skills=(
            EquippedSkill("Bloodied Blade", supports=("Open Wound",), gem_lv=20, role="clear"),
            EquippedSkill("Herald of Blood", gem_lv=20, role="herald"),
        ),
    )
    rep_yes, _ = simulate_timeline(st_bleed, resolve_character_stats(st_bleed, 1), "clear")
    assert rep_yes.bleed_dps > 0.0
    assert rep_yes.herald_dps > 0.0


# ---------------------------------------------------------------------------
# 6. Keystones: Chaos Inoculation, Blood Magic, MoM, EB, RT, AoF, Iron Reflexes
# ---------------------------------------------------------------------------


def test_keystones_transform_stats_costs_and_damage():
    stage = MONK_DAGGER_SPEC.stage("Late")
    monster = scoring.endgame_boss_profile()
    base_items = _monk_endgame_items()

    # Chaos Inoculation: max_life == 1, chaos_res == 100%
    st_ci = BuildState(spec=MONK_DAGGER_SPEC, stage=stage, shared_nodes=(KS_CHAOS_INOCULATION,), items=base_items)
    ws_ci = resolve_character_stats(st_ci, 1)
    assert ws_ci.max_life == pytest.approx(1.0)
    assert ws_ci.chaos_res_raw == pytest.approx(100.0)
    assert ws_ci.chaos_inoculation is True

    # Blood Magic: max_mana == 0, skill mana costs converted to Life costs!
    st_bm = BuildState(
        spec=MONK_DAGGER_SPEC,
        stage=stage,
        shared_nodes=(KS_BLOOD_MAGIC,),
        items=base_items,
        skills=(EquippedSkill("Blade of Night", gem_lv=20, role="boss"),),
    )
    ws_bm = resolve_character_stats(st_bm, 2)
    h_bm = evaluate_skill_hit(ws_bm, st_bm.skills[0], monster)
    assert ws_bm.max_mana == pytest.approx(0.0)
    assert h_bm.mana_cost == pytest.approx(0.0)
    assert h_bm.life_cost > 0.0

    # Eldritch Battery: ES -> Mana (max_es == 0), mana cost doubled
    ws_plain = resolve_character_stats(BuildState(spec=MONK_DAGGER_SPEC, stage=stage, items=base_items), 1)
    ws_eb = resolve_character_stats(
        BuildState(spec=MONK_DAGGER_SPEC, stage=stage, shared_nodes=(KS_ELDRITCH_BATTERY,), items=base_items), 1
    )
    assert ws_eb.max_es == pytest.approx(0.0)
    assert ws_eb.max_mana == pytest.approx(ws_plain.max_mana + ws_plain.max_es, rel=1e-6)
    h_plain = evaluate_skill_hit(ws_plain, EquippedSkill("Blade of Night", gem_lv=20), monster)
    h_eb = evaluate_skill_hit(ws_eb, EquippedSkill("Blade of Night", gem_lv=20), monster)
    assert h_eb.mana_cost == pytest.approx(2.0 * h_plain.mana_cost, rel=1e-6)

    # Mind Over Matter: 50% less Mana Recovery Rate
    ws_mom = resolve_character_stats(
        BuildState(spec=MONK_DAGGER_SPEC, stage=stage, shared_nodes=(KS_MIND_OVER_MATTER,), items=base_items), 1
    )
    assert ws_mom.mana_regen_s == pytest.approx(0.5 * ws_plain.mana_regen_s, rel=1e-6)

    # Resolute Technique: Accuracy doubled, never crits
    ws_rt = resolve_character_stats(
        BuildState(spec=MONK_DAGGER_SPEC, stage=stage, shared_nodes=(KS_RESOLUTE_TECHNIQUE,), items=base_items), 1
    )
    assert ws_rt.accuracy == pytest.approx(2.0 * ws_plain.accuracy, rel=1e-6)
    assert evaluate_skill_hit(ws_rt, EquippedSkill("Blade of Night", gem_lv=20), monster).crit_chance == 0.0

    # Avatar of Fire: 0 non-Fire damage, Fire > 0
    ws_aof = resolve_character_stats(
        BuildState(spec=MONK_DAGGER_SPEC, stage=stage, shared_nodes=(KS_AVATAR_OF_FIRE,), items=base_items), 1
    )
    h_aof = evaluate_skill_hit(ws_aof, EquippedSkill("Blade of Night", gem_lv=20), monster)
    assert h_aof.pre_phys == 0.0 and h_aof.pre_cold == 0.0 and h_aof.pre_light == 0.0 and h_aof.pre_chaos == 0.0
    assert h_aof.pre_fire > 0.0

    # Iron Reflexes: all Evasion converted to Armour
    ws_ir = resolve_character_stats(
        BuildState(spec=MONK_DAGGER_SPEC, stage=stage, shared_nodes=(KS_IRON_REFLEXES,), items=base_items), 1
    )
    assert ws_ir.evasion_effective == 0.0
    assert ws_ir.armour == pytest.approx(ws_plain.armour + ws_plain.evasion_effective, rel=1e-6)


# ---------------------------------------------------------------------------
# 7. Exact Level Tables, Per-Second Channelling Costs, Worldcutter 2.666s,
#    War Banner 25% MORE, Meginord Zero Blocked Damage, & Support Fixes
# ---------------------------------------------------------------------------


def test_exact_level_tables_per_second_cost_worldcutter_war_banner_meginord_and_supports():
    # Exact Lv10 Cyclone from `Cyclone.txt` Level Effect table: 44% AD, 21 Mana/s
    cyc_sp = load_skill_spec("Cyclone")
    assert cyc_sp.is_cost_per_second is True
    assert cyc_sp.row_at(10).ad_pct == pytest.approx(44.0)
    assert cyc_sp.row_at(10).mana == pytest.approx(21.0)

    # Worldcutter uses Priority-1 2.666s base attack time (`mechanics.py:1758`), NOT weapon speed
    wc_sp = load_skill_spec("Worldcutter")
    assert wc_sp.attack_time_override_s == pytest.approx(2.666)

    # War Banner grants 25% MORE Attack Damage, 25% increased Attack Speed, 50% increased Accuracy!
    stage = MAA_SWORD_SPEC.stage("Late")
    monster = scoring.endgame_boss_profile()
    ws_maa = resolve_character_stats(BuildState(spec=MAA_SWORD_SPEC, stage=stage, items=_maa_endgame_items()), 2)
    eq_cyc = EquippedSkill("Cyclone", gem_lv=10, role="boss")
    h_no_wb = evaluate_skill_hit(ws_maa, eq_cyc, monster, war_banner_active=False)
    h_wb = evaluate_skill_hit(ws_maa, eq_cyc, monster, war_banner_active=True)
    assert h_wb.pre_phys == pytest.approx(1.25 * h_no_wb.pre_phys, rel=1e-6)
    assert h_wb.attack_time_s < h_no_wb.attack_time_s

    # Per-second mana cost on Cyclone: 1s of channelling spends ~21 Mana, NOT 21 * (hits/s)!
    st_cyc10 = BuildState(
        spec=MAA_SWORD_SPEC,
        stage=stage,
        ascendancy_id="Duelist1",
        items=_maa_endgame_items(),
        skills=(eq_cyc,),
    )
    rep_cyc, _ = simulate_timeline(st_cyc10, ws_maa, "boss")
    assert rep_cyc.mana_report is not None
    # Over 48s at 21 Mana/s -> ~1008 Mana total (NOT ~6000+ Mana if charged per hit!)
    assert 900.0 <= rep_cyc.mana_report.total_spent <= 1150.0

    # Meginord's Pride with NO secondary feeder attack on bar -> blocked cycles deal 0 damage & 0 Glory!
    st_meg_alone = BuildState(
        spec=MAA_SWORD_SPEC,
        stage=stage,
        ascendancy_id="Duelist1",
        items=_maa_endgame_items(),
        skills=(EquippedSkill("Cyclone", supports=("Meginord's Pride",), gem_lv=20, role="boss"),),
    )
    rep_meg, _ = simulate_timeline(st_meg_alone, resolve_character_stats(st_meg_alone, 2), "boss")
    assert rep_meg.cyc_meg_blocked_cycles >= 1
    assert rep_meg.dps == pytest.approx(0.0, abs=1e-9)

    # Support fixes: Atalui 2% per 20 (max 40%), Crescendo II 25% non-final, Rage III below-max, Cannibalism I Tier 3
    at = get_support_effect("Atalui's Bloodletting")
    assert at.atalui_extra_phys_per_20_life == pytest.approx(0.02) and at.atalui_max_extra_phys == pytest.approx(0.40)
    assert get_support_effect("Crescendo II").crescendo_non_final_inc_as == pytest.approx(0.25)
    assert get_support_effect("Rage III").rage_below_max_inc_as == pytest.approx(0.10)
    assert get_support_effect("Biting Frost II").biting_frost_consume_more == pytest.approx(1.40)
    assert get_support_effect("Cannibalism I").tier == 3
    with pytest.raises(ValueError, match="Unknown or unmodeled support gem"):
        get_support_effect("Nonexistent Support Gem")


# ---------------------------------------------------------------------------
# 8. Core Audit Invariants: Conviction, Malice, Ancestral Call, Wind/Ghost Dance,
#    Tag Scoping, Archon, Freezing Mark, Blade Plunge, Berserk, Frantic Fighter
# ---------------------------------------------------------------------------


def test_core_audit_invariants_conviction_malice_ancestral_wind_ghost_tags_archon_berserk():
    stage = MAA_SWORD_SPEC.stage("Late")
    monster = scoring.endgame_boss_profile()

    # Conviction Lucky Phys > normal; Malice 0 Impales without Warcry, >0 with Infernal Cry
    st_plain = BuildState(
        spec=MAA_SWORD_SPEC,
        stage=stage,
        ascendancy_id="Duelist1",
        items=_maa_endgame_items(),
        skills=(EquippedSkill("Cyclone", gem_lv=20, role="boss"),),
    )
    st_conv = BuildState(
        spec=MAA_SWORD_SPEC,
        stage=stage,
        ascendancy_id="Duelist1",
        items=_maa_endgame_items(),
        skills=(EquippedSkill("Cyclone", gem_lv=20, role="boss"),),
        asc_choices={"ws2_mastery": NODE_MASTERY_CONVICTION},
    )
    assert (
        evaluate_skill_hit(resolve_character_stats(st_conv, 2), st_conv.skills[0], monster).pre_phys
        > evaluate_skill_hit(resolve_character_stats(st_plain, 2), st_plain.skills[0], monster).pre_phys
    )
    st_mal_no = BuildState(
        spec=MAA_SWORD_SPEC,
        stage=stage,
        ascendancy_id="Duelist1",
        items=_maa_endgame_items(),
        skills=(EquippedSkill("Cyclone", gem_lv=20, role="boss"),),
        asc_choices={"ws2_mastery": NODE_MASTERY_MALICE},
    )
    assert simulate_timeline(st_mal_no, resolve_character_stats(st_mal_no, 2), "boss")[0].impales_inflicted == 0
    st_mal_wc = BuildState(
        spec=MAA_SWORD_SPEC,
        stage=stage,
        ascendancy_id="Duelist1",
        items=_maa_endgame_items(),
        skills=(
            EquippedSkill("Cyclone", gem_lv=20, role="boss"),
            EquippedSkill("Infernal Cry", gem_lv=20, role="warcry"),
        ),
        asc_choices={"ws2_mastery": NODE_MASTERY_MALICE},
    )
    assert simulate_timeline(st_mal_wc, resolve_character_stats(st_mal_wc, 2), "boss")[0].impales_inflicted > 0

    # Ancestral Call II = 1.0x solo-boss mult
    h_ac = evaluate_skill_hit(
        resolve_character_stats(st_plain, 2),
        EquippedSkill("Cyclone", supports=("Ancestral Call II",), gem_lv=20, role="boss"),
        monster,
        context="boss",
    )
    assert h_ac.total_post_mit == pytest.approx(
        evaluate_skill_hit(
            resolve_character_stats(st_plain, 2), st_plain.skills[0], monster, context="boss"
        ).total_post_mit,
        rel=1e-9,
    )

    # Wind Dancer & Ghost Dance use `core.mechanics` helpers; Close Combat II = 30% max
    st_monk = BuildState(
        spec=MONK_DAGGER_SPEC,
        stage=MONK_DAGGER_SPEC.stage("Late"),
        ascendancy_id="Monk2",
        items=_monk_endgame_items(),
        skills=(
            EquippedSkill("Blade of Night", supports=("Close Combat II",), gem_lv=20, role="boss", distance_m=0.8),
            EquippedSkill("Wind Dancer", supports=("Clarity I", "Cannibalism I"), gem_lv=20, role="spirit"),
            EquippedSkill("Ghost Dance", supports=("Clarity II",), gem_lv=20, role="spirit"),
        ),
    )
    ws_m = resolve_character_stats(st_monk, 1)
    assert ws_m.wind_dancer_ev_mult == pytest.approx(
        mech.wind_dancer_expected_evasion_mult(
            ws_m.evasion_base, monster.accuracy, gem_lv=20, incoming_attack_rate_s=1.0
        ),
        rel=1e-9,
    )
    assert ws_m.wind_dancer_ev_mult < 1.30
    assert ws_m.ghost_dance_es_regen_s == pytest.approx(
        mech.ghost_dance_es_regen_s(ws_m.evasion_effective, monster.accuracy, gem_lv=20, incoming_attack_rate_s=1.0),
        rel=1e-9,
    )
    assert ws_m.life_on_kill_pct == pytest.approx(2.0)

    # Strict tag scoping: inc_melee/inc_area NEVER leak into Whirling Blades; Raw Power +10 Int only
    eq_wb = EquippedSkill("Whirling Blades", gem_lv=20, role="clear")
    h_wb_0 = evaluate_skill_hit(ws_m, eq_wb, monster)
    ws_m.tree_stats["inc_melee"] = ws_m.tree_stats.get("inc_melee", 0.0) + 200.0
    ws_m.tree_stats["inc_area"] = ws_m.tree_stats.get("inc_area", 0.0) + 200.0
    assert evaluate_skill_hit(ws_m, eq_wb, monster).total_post_mit == pytest.approx(h_wb_0.total_post_mit, rel=1e-9)

    # Archon of Chayula pays boss cast time & NEVER leaks into clear
    st_arch = BuildState(
        spec=MONK_DAGGER_SPEC,
        stage=MONK_DAGGER_SPEC.stage("Chase"),
        ascendancy_id="Monk3",
        items=_monk_endgame_items(include_original_sin=True),
        skills=(
            EquippedSkill("Blade of Night", supports=("Rapid Attacks II",), gem_lv=20, role="boss"),
            EquippedSkill("Blade of Night", supports=("Rapid Attacks II",), gem_lv=20, role="clear"),
            EquippedSkill("Archon of Chayula", gem_lv=20, role="utility", is_ascendancy_granted=True),
        ),
    )
    res_a = evaluate_build_state(st_arch)
    assert res_a.boss.archon_cast_time_spent_s >= 1.0 and res_a.boss.archon_uptime > 0.0
    assert res_a.clear.archon_uptime == 0.0 and res_a.clear.archon_cast_time_spent_s == 0.0

    # Blade Plunge primed 2.0x time; zero-Life-Flask Berserk self_drain_ok; Frantic Fighter = 0 solo boss
    ws_maa = resolve_character_stats(st_plain, 2)
    h_bp0 = evaluate_skill_hit(ws_maa, EquippedSkill("Blade Plunge", gem_lv=20, primed=False), monster)
    h_bp1 = evaluate_skill_hit(ws_maa, EquippedSkill("Blade Plunge", gem_lv=20, primed=True), monster)
    assert h_bp1.attack_time_s == pytest.approx(2.0 * h_bp0.attack_time_s, rel=1e-6)

    st_bz_bad = BuildState(
        spec=MAA_SWORD_SPEC,
        stage=stage,
        items=_maa_endgame_items(life_regen_flat=0.0, life_leech=0.0),
        skills=(
            EquippedSkill("Cyclone", supports=("Rage II",), gem_lv=20, role="boss"),
            EquippedSkill("Berserk", gem_lv=20, role="spirit"),
        ),
    )
    assert simulate_timeline(st_bz_bad, resolve_character_stats(st_bz_bad, 2), "boss")[0].self_drain_ok is False
    st_bz_ok = BuildState(
        spec=MAA_SWORD_SPEC,
        stage=stage,
        items=_maa_endgame_items(life_regen_flat=200.0, life_leech=5.0),
        skills=(
            EquippedSkill("Cyclone", supports=("Rage II",), gem_lv=20, role="boss"),
            EquippedSkill("Berserk", gem_lv=20, role="spirit"),
        ),
    )
    assert simulate_timeline(st_bz_ok, resolve_character_stats(st_bz_ok, 2), "boss")[0].self_drain_ok is True

    st_ff = BuildState(
        spec=MAA_SWORD_SPEC, stage=stage, shared_nodes=(NODE_FRANTIC_FIGHTER,), items=_maa_endgame_items()
    )
    assert evaluate_skill_hit(
        resolve_character_stats(st_ff, 2), st_plain.skills[0], monster, context="boss", surrounded=True
    ).total_post_mit == pytest.approx(
        evaluate_skill_hit(ws_maa, st_plain.skills[0], monster, context="boss", surrounded=False).total_post_mit,
        rel=1e-9,
    )


# ---------------------------------------------------------------------------
# 9. Illegal BuildSpec Rejections (Budget, Ascendancy, Weapon, Skill Req, Tree)
# ---------------------------------------------------------------------------


def test_illegal_build_spec_constraints_are_rejected():
    early = MONK_DAGGER_SPEC.stage("Early")
    items_bad = _monk_endgame_items()
    # Wrong weapon (Greatsword on Monk Dagger) + over-budget Mageblood in Early (250 Div > 5 Div)
    items_bad["Weapon1"] = im.build_unique(
        "Weapon1", "Bad Sword", "Greatsword", 75, ("100% increased Physical Damage",)
    )
    items_bad["Belt1"] = im.make_mageblood("chase")

    # 150 fake/disconnected notables > Early passive budget 98, wrong ascendancy Duelist1, Blade of Night with Sword!
    too_many_nodes = tuple(str(i) for i in range(1000, 1150))
    st_bad = BuildState(
        spec=MONK_DAGGER_SPEC,
        stage=early,
        ascendancy_id="Duelist1",
        shared_nodes=too_many_nodes,
        items=items_bad,
        skills=(EquippedSkill("Blade of Night", gem_lv=18, role="boss"),),
    )
    res = evaluate_build_state(st_bad)
    assert res.legal is False
    joined = "\n".join(res.violations)
    assert "Ascendancy" in joined
    assert "allowed_weapon_classes" in joined
    assert "Passive points" in joined
    assert "disconnected" in joined
    assert "requires ('Daggers',)" in joined
    assert "budget cap" in joined


# ---------------------------------------------------------------------------
# 10. Campaign (Acts 1–6) & Chase Rare Generation (10/10) + Global BASES Unmutated
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("spec", [MONK_DAGGER_SPEC, MAA_SWORD_SPEC])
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

    # Chase rare generation passes strictly (<= 2 T1, <= 6 mods, 3P/3S) across ALL weapon & armour slots!
    st_chase = spec.stage("Chase")
    w_ch = legal_weapon_bases(spec.allowed_weapon_classes, st_chase.ilvl_cap)[0]
    build_stage_rare_item("Weapon1", w_ch.base_name, st_chase, arch)
    for slot in ("BodyArmour1", "Helm1", "Gloves1", "Boots1"):
        b_ch = legal_armour_bases(slot, arch, st_chase.ilvl_cap)[0]
        build_stage_rare_item(slot, b_ch.base_name, st_chase, arch)

    # Global `core.item_model.BASES` MUST remain completely unmutated!
    assert set(im.BASES.keys()) == bases_before
    # Custom build specs & legal_skills_for_spec work natively across all weapon classes
    bow_spec = make_custom_build_spec(
        build_id="ranger_bow_demo",
        display_name="Ranger Bow Demo",
        class_name="Ranger",
        allowed_ascendancies=("Ranger1", "Ranger3"),
        allowed_weapon_classes=("Bows",),
    )
    assert legal_weapon_bases(bow_spec.allowed_weapon_classes, 82)
    assert len(legal_skills_for_spec(spec, st_chase)) > 10
    assert any(u.name == "Soul Tether" for u in legal_uniques_for_stage("Belt1", spec.stage("Early"), spec))
    assert all(u.name != "Mageblood" for u in legal_uniques_for_stage("Belt1", spec.stage("Early"), spec))
