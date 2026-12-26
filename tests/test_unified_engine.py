"""Audit-invariant tests for the unified PoE2 1.0+ build engine (`src/sebbuild_poe2/unified/`).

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
    MAA_SWORD_SPEC,
    MONK_DAGGER_SPEC,
    BuildState,
    EquippedSkill,
    build_stage_rare_item,
    evaluate_build_state,
    evaluate_skill_hit,
    get_support_effect,
    legal_armour_bases,
    legal_skills_for_spec,
    legal_uniques_for_stage,
    legal_weapon_bases,
    load_skill_spec,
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


def _monk_endgame_items(*, include_original_sin: bool = False) -> dict[str, im.LiteralItem]:
    stage = MONK_DAGGER_SPEC.stage("Late")
    items: dict[str, im.LiteralItem] = {
        "Weapon1": im.build_unique(
            "Weapon1",
            "Test Honed Dagger",
            "Honed Dagger",
            82,
            (
                "160% increased Physical Damage",
                "Adds 25 to 55 Physical Damage",
                "Adds 40 to 85 Cold Damage",
                "Adds 30 to 70 Lightning Damage",
                "18% increased Attack Speed",
            ),
        ),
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
    return items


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
            (
                "180% increased Physical Damage",
                "Adds 35 to 75 Physical Damage",
                "16% increased Attack Speed",
            ),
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
# 1. Both MONK_DAGGER_SPEC and MAA_SWORD_SPEC run through ONE evaluate_build_state()
# ---------------------------------------------------------------------------


def test_monk_and_maa_both_evaluate_through_single_unified_engine():
    # Monk Dagger — Campaign (Act 3) & Endgame (Late)
    act3 = MONK_DAGGER_SPEC.stage(3)
    monk_camp_weap = legal_weapon_bases(MONK_DAGGER_SPEC.allowed_weapon_classes, act3.ilvl_cap)[0]
    monk_camp = BuildState(
        spec=MONK_DAGGER_SPEC,
        stage=act3,
        ascendancy_id="Monk2",
        items={
            "Weapon1": build_stage_rare_item("Weapon1", monk_camp_weap.base_name, act3, "ev_es"),
            "BodyArmour1": build_stage_rare_item(
                "BodyArmour1", legal_armour_bases("BodyArmour1", "ev_es", act3.ilvl_cap)[0].base_name, act3, "ev_es"
            ),
        },
        skills=(
            EquippedSkill("Blade of Night", supports=("Rapid Attacks I", "Brutality I"), gem_lv=10, role="boss"),
            EquippedSkill("Shadow Assault", supports=("Rapid Attacks I",), gem_lv=10, role="clear"),
        ),
    )
    res_mc = evaluate_build_state(monk_camp)
    assert res_mc.boss.dps > 0.0 and res_mc.clear.dps > 0.0
    assert res_mc.boss.duration_s == 25.0

    monk_end = BuildState(
        spec=MONK_DAGGER_SPEC,
        stage=MONK_DAGGER_SPEC.stage("Late"),
        ascendancy_id="Monk2",
        items=_monk_endgame_items(),
        skills=(
            EquippedSkill("Blade of Night", supports=("Rapid Attacks II", "Close Combat II"), gem_lv=20, role="boss"),
            EquippedSkill("Whirling Blades", supports=("Rapid Attacks II",), gem_lv=20, role="clear"),
        ),
    )
    res_me = evaluate_build_state(monk_end)
    assert res_me.boss.dps > 0.0 and res_me.clear.dps > 0.0 and res_me.expedition.dps > 0.0
    assert res_me.boss.duration_s == 48.0

    # MAA Two-Handed Sword — Campaign (Act 3) & Endgame (Late)
    maa_act3 = MAA_SWORD_SPEC.stage(3)
    maa_camp_weap = legal_weapon_bases(MAA_SWORD_SPEC.allowed_weapon_classes, maa_act3.ilvl_cap)[0]
    maa_camp = BuildState(
        spec=MAA_SWORD_SPEC,
        stage=maa_act3,
        ascendancy_id="Duelist1",
        items={
            "Weapon1": build_stage_rare_item("Weapon1", maa_camp_weap.base_name, maa_act3, "ar"),
            "BodyArmour1": build_stage_rare_item(
                "BodyArmour1", legal_armour_bases("BodyArmour1", "ar", maa_act3.ilvl_cap)[0].base_name, maa_act3, "ar"
            ),
        },
        skills=(
            EquippedSkill("Cyclone", supports=("Rapid Attacks I", "Brutality I"), gem_lv=10, role="boss"),
            EquippedSkill("Cyclone", supports=("Magnified Area I",), gem_lv=10, role="clear"),
        ),
    )
    res_dc = evaluate_build_state(maa_camp)
    assert res_dc.boss.dps > 0.0 and res_dc.clear.dps > 0.0

    maa_end = BuildState(
        spec=MAA_SWORD_SPEC,
        stage=MAA_SWORD_SPEC.stage("Late"),
        ascendancy_id="Duelist1",
        items=_maa_endgame_items(),
        skills=(
            EquippedSkill("Worldcutter", supports=("Brutality II", "Heavy Swing"), gem_lv=20, role="boss"),
            EquippedSkill("Cyclone", supports=("Rapid Attacks II", "Magnified Area II"), gem_lv=20, role="clear"),
        ),
    )
    res_de = evaluate_build_state(maa_end)
    assert res_de.boss.dps > 0.0 and res_de.clear.dps > 0.0 and res_de.expedition.dps > 0.0

    # Custom build spec works declaratively with zero engine changes
    custom = make_custom_build_spec(
        build_id="ranger_bow_demo",
        display_name="Ranger Bow Demo",
        class_name="Ranger",
        allowed_ascendancies=("Ranger1", "Ranger3"),
        allowed_weapon_classes=("Bows",),
    )
    assert custom.tree_root == "50459"
    assert len(legal_skills_for_spec(MONK_DAGGER_SPEC, MONK_DAGGER_SPEC.stage("Late"))) > 10
    assert len(legal_skills_for_spec(MAA_SWORD_SPEC, MAA_SWORD_SPEC.stage("Late"))) > 10


# ---------------------------------------------------------------------------
# 2. Original Sin (without Threads of Chaos) -> ~0 Ele ailment buildup & 0 Mana Remnants
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("skill_name", ["Whirling Blades", "Blade of Night"])
def test_original_sin_without_threads_of_chaos_eliminates_ele_ailments_and_mana_remnants(skill_name: str):
    state = BuildState(
        spec=MONK_DAGGER_SPEC,
        stage=MONK_DAGGER_SPEC.stage("Chase"),
        ascendancy_id="Monk3",
        items=_monk_endgame_items(include_original_sin=True),
        skills=(
            EquippedSkill(skill_name, supports=("Cold Attunement", "Embitter"), gem_lv=20, role="boss"),
            EquippedSkill(skill_name, supports=("Rapid Attacks II",), gem_lv=20, role="clear"),
            EquippedSkill("Mana Remnants", gem_lv=20, role="spirit"),
        ),
    )
    res = evaluate_build_state(state)
    assert res.boss_hit_sample is not None
    assert res.boss_hit_sample.ele_to_chaos_converted is True
    assert res.boss_hit_sample.post_cold == pytest.approx(0.0, abs=1e-9)
    assert res.boss_hit_sample.post_fire == pytest.approx(0.0, abs=1e-9)
    assert res.boss_hit_sample.post_light == pytest.approx(0.0, abs=1e-9)
    assert res.boss_hit_sample.post_chaos > 0.0
    assert res.boss.freeze_uptime == pytest.approx(0.0, abs=1e-9)
    assert res.boss.chill_uptime == pytest.approx(0.0, abs=1e-9)
    assert res.boss.shock_uptime == pytest.approx(0.0, abs=1e-9)
    assert res.boss.ignite_uptime == pytest.approx(0.0, abs=1e-9)
    assert res.boss.mana_remnants_spawned == 0


# ---------------------------------------------------------------------------
# 3. Conviction (13437) Lucky Phys & Malice (8478) zero-Warcry 0 Impales
# ---------------------------------------------------------------------------


def test_conviction_lucky_phys_and_malice_zero_impales_without_warcry():
    stage = MAA_SWORD_SPEC.stage("Late")
    base_state = BuildState(
        spec=MAA_SWORD_SPEC,
        stage=stage,
        ascendancy_id="Duelist1",
        items=_maa_endgame_items(),
        skills=(EquippedSkill("Cyclone", gem_lv=20, role="boss"),),
    )
    conv_state = BuildState(
        spec=MAA_SWORD_SPEC,
        stage=stage,
        ascendancy_id="Duelist1",
        items=_maa_endgame_items(),
        skills=(EquippedSkill("Cyclone", gem_lv=20, role="boss"),),
        asc_choices={"ws2_mastery": NODE_MASTERY_CONVICTION},
    )
    monster = scoring.endgame_boss_profile()
    hit_base = evaluate_skill_hit(resolve_character_stats(base_state, 2), base_state.skills[0], monster)
    hit_conv = evaluate_skill_hit(resolve_character_stats(conv_state, 2), conv_state.skills[0], monster)
    assert hit_conv.lucky_phys_applied is True
    assert hit_conv.pre_phys > hit_base.pre_phys
    # Strict WS isolation: ws2_mastery MUST NOT leak into ws1!
    assert resolve_character_stats(conv_state, 1).phys_hits_lucky is False

    # Malice (8478) with NO Warcry/Empower -> 0 Impales and zero Fire/Bleed multiplication!
    malice_no_wc = BuildState(
        spec=MAA_SWORD_SPEC,
        stage=stage,
        ascendancy_id="Duelist1",
        items=_maa_endgame_items(),
        skills=(EquippedSkill("Cyclone", gem_lv=20, role="boss"),),
        asc_choices={"ws2_mastery": NODE_MASTERY_MALICE},
    )
    rep_no_wc, _ = simulate_timeline(malice_no_wc, resolve_character_stats(malice_no_wc, 2), "boss")
    assert rep_no_wc.impales_inflicted == 0
    assert rep_no_wc.impales_extracted == 0

    # Malice (8478) WITH Infernal Cry -> Empowered Attacks DO inflict Impales!
    malice_with_wc = BuildState(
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
    rep_with_wc, _ = simulate_timeline(malice_with_wc, resolve_character_stats(malice_with_wc, 2), "boss")
    assert rep_with_wc.impales_inflicted > 0


# ---------------------------------------------------------------------------
# 4. Ancestral Call II = 1.0x solo-boss mult & Meginord's Pride Cycle-0 0-Glory lockout
# ---------------------------------------------------------------------------


def test_ancestral_call_solo_boss_1x_and_meginord_cycle0_lockout():
    stage = MAA_SWORD_SPEC.stage("Late")
    monster = scoring.endgame_boss_profile()
    st_plain = BuildState(
        spec=MAA_SWORD_SPEC,
        stage=stage,
        items=_maa_endgame_items(),
        skills=(EquippedSkill("Cyclone", gem_lv=20, role="boss"),),
    )
    st_ac = BuildState(
        spec=MAA_SWORD_SPEC,
        stage=stage,
        items=_maa_endgame_items(),
        skills=(EquippedSkill("Cyclone", supports=("Ancestral Call II",), gem_lv=20, role="boss"),),
    )
    h_plain = evaluate_skill_hit(resolve_character_stats(st_plain, 2), st_plain.skills[0], monster, context="boss")
    h_ac = evaluate_skill_hit(resolve_character_stats(st_ac, 2), st_ac.skills[0], monster, context="boss")
    assert get_support_effect("Ancestral Call II").solo_boss_mult == 1.0
    assert h_ac.total_post_mit == pytest.approx(h_plain.total_post_mit, rel=1e-9)

    # Meginord's Pride starts at 0 Glory -> detects Cycle-0 lockout (`cyc_meg_blocked_cycles >= 1`)!
    st_meg = BuildState(
        spec=MAA_SWORD_SPEC,
        stage=stage,
        items=_maa_endgame_items(),
        skills=(EquippedSkill("Cyclone", supports=("Meginord's Pride",), gem_lv=20, role="boss"),),
    )
    rep_meg, _ = simulate_timeline(st_meg, resolve_character_stats(st_meg, 2), "boss")
    assert rep_meg.cyc_meg_blocked_cycles >= 1


# ---------------------------------------------------------------------------
# 5. Wind Dancer, Ghost Dance, Cannibalism I (2%), Clarity I/II (30/50%), Close Combat II (30%)
# ---------------------------------------------------------------------------


def test_wind_dancer_ghost_dance_persistent_supports_and_close_combat():
    stage = MONK_DAGGER_SPEC.stage("Late")
    state = BuildState(
        spec=MONK_DAGGER_SPEC,
        stage=stage,
        items=_monk_endgame_items(),
        skills=(
            EquippedSkill("Blade of Night", supports=("Close Combat II",), gem_lv=20, role="boss", distance_m=0.8),
            EquippedSkill("Wind Dancer", supports=("Clarity I", "Cannibalism I"), gem_lv=20, role="spirit"),
            EquippedSkill("Ghost Dance", supports=("Clarity II",), gem_lv=20, role="spirit"),
        ),
    )
    ws1 = resolve_character_stats(state, 1)
    boss = scoring.endgame_boss_profile()
    expected_wd = mech.wind_dancer_expected_evasion_mult(
        ws1.evasion_base, boss.accuracy, gem_lv=20, incoming_attack_rate_s=1.0
    )
    expected_gd = mech.ghost_dance_es_regen_s(
        ws1.evasion_effective, boss.accuracy, gem_lv=20, incoming_attack_rate_s=1.0
    )
    assert ws1.wind_dancer_ev_mult == pytest.approx(expected_wd, rel=1e-9)
    assert ws1.wind_dancer_ev_mult < 1.30
    assert ws1.ghost_dance_es_regen_s == pytest.approx(expected_gd, rel=1e-9)
    assert ws1.ghost_dance_es_regen_s > 0.0
    assert ws1.life_on_kill_pct == pytest.approx(2.0)  # Cannibalism I = 2%
    assert get_support_effect("Clarity I").persistent_spirit_effects["mana_regen_inc_pct"] == 30.0
    assert get_support_effect("Clarity II").persistent_spirit_effects["mana_regen_inc_pct"] == 50.0
    assert get_support_effect("Close Combat II").close_combat_max_more == 0.30
    assert mech.close_combat_more(0.8, 0.30) == pytest.approx(1.30)


# ---------------------------------------------------------------------------
# 6. Strict Tag Scoping: inc_melee / inc_area NEVER leak into non-Melee / non-Area skills
# ---------------------------------------------------------------------------


def test_inc_melee_and_inc_area_never_leak_into_non_melee_or_non_area_skills():
    stage = MONK_DAGGER_SPEC.stage("Late")
    monster = scoring.endgame_boss_profile()
    st = BuildState(spec=MONK_DAGGER_SPEC, stage=stage, items=_monk_endgame_items())
    ws = resolve_character_stats(st, 1)

    # Whirling Blades is Projectile ONLY (not Melee, not Area)
    wb_spec = load_skill_spec("Whirling Blades")
    assert wb_spec.is_melee is False and wb_spec.is_area is False and wb_spec.is_projectile is True
    eq_wb = EquippedSkill("Whirling Blades", gem_lv=20, role="clear")
    h_wb_0 = evaluate_skill_hit(ws, eq_wb, monster)

    # Blade Vortex is AoE Attack, NOT Melee
    bv_spec = load_skill_spec("Blade Vortex")
    assert bv_spec.is_melee is False and bv_spec.is_area is True
    eq_bv = EquippedSkill("Blade Vortex", gem_lv=20, role="clear")
    h_bv_0 = evaluate_skill_hit(ws, eq_bv, monster)
    assert h_bv_0.total_post_mit > 0.0

    # Inject huge inc_melee + inc_area into tree_stats
    ws.tree_stats["inc_melee"] = ws.tree_stats.get("inc_melee", 0.0) + 200.0
    ws.tree_stats["inc_area"] = ws.tree_stats.get("inc_area", 0.0) + 200.0

    h_wb_1 = evaluate_skill_hit(ws, eq_wb, monster)
    h_bv_1 = evaluate_skill_hit(ws, eq_bv, monster)
    assert h_wb_1.total_post_mit == pytest.approx(h_wb_0.total_post_mit, rel=1e-9)
    # Blade Vortex ignores inc_melee, gains ONLY inc_area
    ws_only_area = resolve_character_stats(st, 1)
    ws_only_area.tree_stats["inc_area"] = ws_only_area.tree_stats.get("inc_area", 0.0) + 200.0
    h_bv_area_only = evaluate_skill_hit(ws_only_area, eq_bv, monster)
    assert h_bv_1.total_post_mit == pytest.approx(h_bv_area_only.total_post_mit, rel=1e-9)

    # Raw Power (51184) keeps +10 Int without Spell Damage affecting Attack skills
    st_rp = BuildState(
        spec=MONK_DAGGER_SPEC,
        stage=stage,
        shared_nodes=(NODE_RAW_POWER,),
        items=_monk_endgame_items(),
    )
    ws_base = resolve_character_stats(st, 1)
    ws_rp = resolve_character_stats(st_rp, 1)
    assert ws_rp.intelligence == ws_base.intelligence + 10
    assert evaluate_skill_hit(ws_rp, eq_wb, monster).total_post_mit == pytest.approx(h_wb_0.total_post_mit, rel=1e-9)


# ---------------------------------------------------------------------------
# 7. Archon of Chayula pays boss cast time and NEVER leaks into clear
# ---------------------------------------------------------------------------


def test_archon_of_chayula_pays_boss_cast_time_and_never_leaks_into_clear():
    state = BuildState(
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
    res = evaluate_build_state(state)
    assert res.boss.archon_cast_time_spent_s >= 1.0
    assert res.boss.archon_uptime > 0.0
    assert res.clear.archon_uptime == pytest.approx(0.0, abs=1e-9)
    assert res.clear.archon_cast_time_spent_s == pytest.approx(0.0, abs=1e-9)


# ---------------------------------------------------------------------------
# 8. Freezing Mark adds 0 extra Cold when boss never frozen; Jagged Edge 0 shards without Impale
# ---------------------------------------------------------------------------


def test_freezing_mark_zero_when_unfrozen_and_jagged_edge_zero_without_impale():
    stage = MONK_DAGGER_SPEC.stage("Late")
    # Original Sin strips Cold -> boss is NEVER frozen -> Freezing Mark adds 0 extra Cold!
    st_no_fm = BuildState(
        spec=MONK_DAGGER_SPEC,
        stage=stage,
        items=_monk_endgame_items(include_original_sin=True),
        skills=(EquippedSkill("Blade of Night", gem_lv=20, role="boss"),),
    )
    st_with_fm = BuildState(
        spec=MONK_DAGGER_SPEC,
        stage=stage,
        items=_monk_endgame_items(include_original_sin=True),
        skills=(
            EquippedSkill("Blade of Night", gem_lv=20, role="boss"),
            EquippedSkill("Freezing Mark", gem_lv=20, role="mark"),
        ),
    )
    rep_no_fm, _ = simulate_timeline(st_no_fm, resolve_character_stats(st_no_fm, 2), "boss")
    rep_fm, _ = simulate_timeline(st_with_fm, resolve_character_stats(st_with_fm, 2), "boss")
    assert rep_fm.freeze_uptime == pytest.approx(0.0, abs=1e-9)
    assert rep_fm.freezing_mark_uptime == pytest.approx(0.0, abs=1e-9)
    assert rep_fm.dps == pytest.approx(rep_no_fm.dps, rel=1e-9)

    # Jagged Edge on clear with NO Impale source -> strictly 0 shards!
    st_je = BuildState(
        spec=MONK_DAGGER_SPEC,
        stage=stage,
        items=_monk_endgame_items(),
        skills=(
            EquippedSkill("Blade of Night", gem_lv=20, role="clear"),
            EquippedSkill("Jagged Edge", gem_lv=20, role="spirit"),
        ),
    )
    rep_je, _ = simulate_timeline(st_je, resolve_character_stats(st_je, 1), "clear")
    assert rep_je.impales_extracted == 0
    assert rep_je.avg_jagged_shards == pytest.approx(0.0, abs=1e-9)


# ---------------------------------------------------------------------------
# 9. Blade Plunge primed 2.0x time; zero-Life-Flask self_drain_ok for Berserk; Frantic Fighter = 0 solo boss
# ---------------------------------------------------------------------------


def test_blade_plunge_primed_2x_time_berserk_self_drain_and_frantic_fighter_solo_boss():
    stage = MAA_SWORD_SPEC.stage("Late")
    monster = scoring.endgame_boss_profile()
    st_bp = BuildState(spec=MAA_SWORD_SPEC, stage=stage, items=_maa_endgame_items())
    ws = resolve_character_stats(st_bp, 2)
    h_unprimed = evaluate_skill_hit(ws, EquippedSkill("Blade Plunge", gem_lv=20, primed=False), monster)
    h_primed = evaluate_skill_hit(ws, EquippedSkill("Blade Plunge", gem_lv=20, primed=True), monster)
    assert h_primed.attack_time_s == pytest.approx(2.0 * h_unprimed.attack_time_s, rel=1e-6)

    # Unsustainable Berserk (0 Life Regen, 0 Life Leech, zero-Life-Flask check) -> self_drain_ok is False!
    st_unsust = BuildState(
        spec=MAA_SWORD_SPEC,
        stage=stage,
        items=_maa_endgame_items(life_regen_flat=0.0, life_leech=0.0),
        skills=(
            EquippedSkill("Cyclone", supports=("Rage II",), gem_lv=20, role="boss"),
            EquippedSkill("Berserk", gem_lv=20, role="spirit"),
        ),
    )
    rep_unsust, _ = simulate_timeline(st_unsust, resolve_character_stats(st_unsust, 2), "boss")
    assert rep_unsust.self_drain_ok is False

    # Sustained Berserk (sufficient flat Life Regen) -> self_drain_ok is True!
    st_sust = BuildState(
        spec=MAA_SWORD_SPEC,
        stage=stage,
        items=_maa_endgame_items(life_regen_flat=200.0, life_leech=5.0),
        skills=(
            EquippedSkill("Cyclone", supports=("Rage II",), gem_lv=20, role="boss"),
            EquippedSkill("Berserk", gem_lv=20, role="spirit"),
        ),
    )
    rep_sust, _ = simulate_timeline(st_sust, resolve_character_stats(st_sust, 2), "boss")
    assert rep_sust.self_drain_ok is True

    # Frantic Fighter (59208): strictly 0 solo-boss bonus!
    st_no_ff = BuildState(spec=MAA_SWORD_SPEC, stage=stage, items=_maa_endgame_items())
    st_ff = BuildState(
        spec=MAA_SWORD_SPEC, stage=stage, shared_nodes=(NODE_FRANTIC_FIGHTER,), items=_maa_endgame_items()
    )
    eq_cyc = EquippedSkill("Cyclone", gem_lv=20, role="boss")
    h_no_ff = evaluate_skill_hit(
        resolve_character_stats(st_no_ff, 2), eq_cyc, monster, context="boss", surrounded=False
    )
    h_ff_boss = evaluate_skill_hit(resolve_character_stats(st_ff, 2), eq_cyc, monster, context="boss", surrounded=True)
    assert h_ff_boss.total_post_mit == pytest.approx(h_no_ff.total_post_mit, rel=1e-9)
    # In surrounded clear, Frantic Fighter DOES apply
    h_ff_clear = evaluate_skill_hit(
        resolve_character_stats(st_ff, 1), eq_cyc, monster, context="clear", surrounded=True
    )
    h_no_ff_clear = evaluate_skill_hit(
        resolve_character_stats(st_no_ff, 1), eq_cyc, monster, context="clear", surrounded=True
    )
    assert h_ff_clear.total_post_mit > h_no_ff_clear.total_post_mit


# ---------------------------------------------------------------------------
# 10. Campaign rare generator obeys CAMPAIGN_ACT_MAX_AREA_LEVEL & roll_policy across Acts 1–6
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("spec", [MONK_DAGGER_SPEC, MAA_SWORD_SPEC])
def test_campaign_rare_generator_obeys_act_ilvl_and_roll_policy_acts_1_to_6(spec):
    arch = spec.default_armour_archetypes[0]
    for act in range(1, 7):
        st = spec.stage(act)
        assert st.ilvl_cap == rp.CAMPAIGN_ACT_MAX_AREA_LEVEL[act]
        weap_bases = legal_weapon_bases(spec.allowed_weapon_classes, st.ilvl_cap)
        assert weap_bases, f"No legal weapons for {spec.build_id} Act {act}"
        w_item = build_stage_rare_item("Weapon1", weap_bases[0].base_name, st, arch)
        assert w_item.ilvl <= st.ilvl_cap
        assert len(w_item.affixes) <= rp.RARE_WEAPON_MAX_MODS["campaign"]
        assert (
            rp.validate_rare_item_policy(
                "campaign",
                slot="Weapon1",
                item_name=w_item.name,
                explicit_lines=w_item.all_explicit_lines(),
                affix_tiers=[a.affix_tier for a in w_item.affixes],
                affix_mod_count=len(w_item.affixes),
            )
            == []
        )

        for slot in ("BodyArmour1", "Helm1", "Gloves1", "Boots1"):
            arm_bases = legal_armour_bases(slot, arch, st.ilvl_cap)
            assert arm_bases, f"No legal {slot} for {spec.build_id} Act {act}"
            a_item = build_stage_rare_item(slot, arm_bases[0].base_name, st, arch)
            assert a_item.ilvl <= st.ilvl_cap
            assert len(a_item.affixes) <= rp.RARE_MAX_MODS["campaign"]
            assert (
                rp.validate_rare_item_policy(
                    "campaign",
                    slot=slot,
                    item_name=a_item.name,
                    explicit_lines=a_item.all_explicit_lines(),
                    affix_tiers=[a.affix_tier for a in a_item.affixes],
                    affix_mod_count=len(a_item.affixes),
                )
                == []
            )

    # Uniques catalog respects stage budget and weapon classes
    early_uniques = legal_uniques_for_stage("Belt1", spec.stage("Early"), spec)
    assert any(u.name == "Soul Tether" for u in early_uniques)
    assert all(u.name != "Mageblood" for u in early_uniques)  # 250 Div > 5 Div Early cap
    chase_uniques = legal_uniques_for_stage("Belt1", spec.stage("Chase"), spec)
    assert any(u.name == "Mageblood" for u in chase_uniques)


# ---------------------------------------------------------------------------
# 11. Extra Priority-1 mechanics: Overabundance Limit gate, Stomping Ground,
#     Charge Regulation, Into the Breach, Heralds, & strict WS1/WS2/WS3 isolation
# ---------------------------------------------------------------------------


def test_overabundance_limit_gate_stomping_ground_charge_reg_breach_heralds_and_ws_isolation():
    stage = MAA_SWORD_SPEC.stage("Late")
    monster = scoring.endgame_boss_profile()

    # Overabundance II is rejected on non-Limit skills (Cyclone)
    st_bad_oa = BuildState(
        spec=MAA_SWORD_SPEC,
        stage=stage,
        items=_maa_endgame_items(),
        skills=(EquippedSkill("Cyclone", supports=("Overabundance II",), gem_lv=20, role="boss"),),
    )
    res_oa = evaluate_build_state(st_bad_oa)
    assert any("Limit" in v or "Overabundance" in v for v in res_oa.violations)

    # Stomping Ground never inflates flat clear hit damage
    ws_maa = resolve_character_stats(st_bad_oa, 1)
    h_cyc_plain = evaluate_skill_hit(
        ws_maa, EquippedSkill("Cyclone", gem_lv=20, role="clear"), monster, context="clear"
    )
    h_cyc_sg = evaluate_skill_hit(
        ws_maa,
        EquippedSkill("Cyclone", supports=("Stomping Ground",), gem_lv=20, role="clear"),
        monster,
        context="clear",
    )
    assert h_cyc_sg.total_post_mit == pytest.approx(h_cyc_plain.total_post_mit, rel=1e-9)

    # Charge Regulation grants additive +19% Skill Speed ONLY when frenzy_charges >= 1
    h_cr_0 = evaluate_skill_hit(
        ws_maa, EquippedSkill("Cyclone", gem_lv=20), monster, charge_reg_active=True, frenzy_charges=0
    )
    h_cr_1 = evaluate_skill_hit(
        ws_maa, EquippedSkill("Cyclone", gem_lv=20), monster, charge_reg_active=True, frenzy_charges=1
    )
    assert h_cr_1.attack_time_s < h_cr_0.attack_time_s

    # Herald of Blood + Herald of Chayula add real clear damage; Into the Breach ramps purple flames with pickup discount
    st_monk_clear = BuildState(
        spec=MONK_DAGGER_SPEC,
        stage=MONK_DAGGER_SPEC.stage("Late"),
        ascendancy_id="Monk3",
        items=_monk_endgame_items(),
        skills=(
            EquippedSkill("Blade of Night", gem_lv=20, role="clear"),
            EquippedSkill("Herald of Blood", gem_lv=20, role="herald"),
            EquippedSkill("Herald of Chayula", gem_lv=20, role="herald", is_ascendancy_granted=True),
            EquippedSkill("Into the Breach", gem_lv=20, role="spirit", is_ascendancy_granted=True),
        ),
    )
    rep_cl, _ = simulate_timeline(st_monk_clear, resolve_character_stats(st_monk_clear, 1), "clear")
    assert rep_cl.herald_dps > 0.0
    assert 0.0 < rep_cl.purple_flame_stacks < 8.0  # Presence radius pickup discount vs 8.5m spawn radius
    assert load_skill_spec("Herald of Chayula").base_crit_pct == pytest.approx(14.0)

    # Strict WS1/WS2/WS3 isolation: ws1_nodes never leak into ws2 and ws2_nodes never leak into ws1
    st_ws = BuildState(
        spec=MONK_DAGGER_SPEC,
        stage=MONK_DAGGER_SPEC.stage("Late"),
        ws1_nodes=(NODE_RAW_POWER,),
        ws2_nodes=(NODE_MASTERY_CONVICTION,),
        items=_monk_endgame_items(),
    )
    r_ws1 = resolve_character_stats(st_ws, 1)
    r_ws2 = resolve_character_stats(st_ws, 2)
    assert r_ws1.intelligence == r_ws2.intelligence + 10
    assert r_ws1.phys_hits_lucky is False
    assert r_ws2.phys_hits_lucky is True
