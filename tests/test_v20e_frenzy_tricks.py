"""Wave v20e tests for Priority-1 Frenzy Charge fixes and Sword/Dagger combat mechanics."""

from __future__ import annotations

import json
import math
from dataclasses import replace
from pathlib import Path

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import passive_stat_bridge as psb
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import sim
from sebbuild_poe2.unified.specs import BuildSpec, StageSpec

REPO_ROOT = Path(__file__).resolve().parent.parent


def _make_stage(*, char_lv: int = 90, tier: str = "chase") -> StageSpec:
    return StageSpec(
        stage_num=10,
        name="Endgame",
        tier=tier,
        char_lv=char_lv,
        passive_budget=100,
        asc_pts=8,
        ilvl_cap=84,
        max_support_tier=5,
        allow_lineage=True,
        max_links=6,
        budget_cap_div=None,
        require_ele_res_cap=False,
        min_pob_ehp=0.0,
        max_respec_from_prev=None,
    )


def _make_state(
    *,
    items: dict[str, im.LiteralItem],
    skills: tuple[sim.EquippedSkill, ...],
    stage: StageSpec | None = None,
    asc_nodes: tuple[str, ...] = (),
    asc_choices: dict[str, str] | None = None,
    allowed_weapon_classes: tuple[str, ...] = ("Two Hand Swords", "One Hand Swords", "Daggers", "Spears"),
) -> sim.BuildState:
    stg = stage or _make_stage()
    spec = BuildSpec(
        build_id="v20e-frenzy-tricks-test",
        display_name="V20e Frenzy Tricks Test",
        class_name="Warrior",
        tree_root=psb.CLASS_START_NODE["Warrior"],
        allowed_ascendancies=("Warrior1",),
        allowed_weapon_classes=allowed_weapon_classes,
        dual_wield_allowed=True,
        default_armour_archetypes=("str",),
        locale="en",
        results_path=Path("/tmp/v20e_frenzy_tricks_results.json"),
        build_dir=Path("/tmp/v20e_frenzy_tricks_build"),
        stages=(stg,),
    )
    return sim.BuildState(
        spec=spec,
        stage=stg,
        ascendancy_id="Warrior1",
        items=items,
        skills=skills,
        asc_nodes=asc_nodes,
        asc_choices=dict(asc_choices or {}),
    )


def _make_weapon(
    item_class: str,
    *,
    slot: str = "Weapon1",
    name: str = "Test Weapon",
    phys_min: float = 200.0,
    phys_max: float = 350.0,
    aps: float = 1.5,
    crit: float = 8.0,
) -> im.LiteralItem:
    b = cat.legal_weapon_bases((item_class,), 84)[0]
    it = im.LiteralItem(
        slot=slot,
        rarity="Rare",
        name=name,
        base_name=b.base_name,
        ilvl=82,
        quality=20,
        computed_local={"phys_min": phys_min, "phys_max": phys_max, "aps": aps, "crit": crit},
    )
    return cat.finalize_unified_item(it, base_def=b)


def _make_gear_item(
    slot: str, base_name: str, name: str, *, extra_global: dict[str, float] | None = None
) -> im.LiteralItem:
    return im.LiteralItem(
        slot=slot,
        rarity="Rare",
        name=name,
        base_name=base_name,
        ilvl=82,
        quality=0,
        computed_local={},
        computed_global=dict(extra_global or {}),
    )


def test_valakos_roar_req_lv_5_and_new_supports_catalog() -> None:
    vr = cat.make_valakos_roar()
    assert vr.req_lv == 5
    stg_lv5 = _make_stage(char_lv=5, tier="early")
    spec = _make_state(items={}, skills=(), stage=stg_lv5).spec
    entries = cat.legal_uniques_for_stage("Charm1", stg_lv5, spec)
    vr_entry = next(e for e in entries if e.name == "Valako's Roar")
    assert vr_entry.req_lv == 5

    pc = cat.get_support_effect("Perpetual Charge")
    assert pc.tier == 1 and math.isclose(pc.cost_mult, 1.30) and math.isclose(pc.keep_charge_chance, 0.25)

    hc = cat.get_support_effect("Heightened Charges")
    assert hc.tier == 2 and math.isclose(hc.cost_mult, 1.15) and math.isclose(hc.double_charge_benefit_chance, 0.25)

    cp = cat.get_support_effect("Charge Profusion I")
    assert cp.tier == 1 and math.isclose(cp.cost_mult, 1.20) and math.isclose(cp.extra_charge_chance, 0.30)

    em = cat.get_support_effect("Eternal Mark")
    assert em.tier == 3 and math.isclose(em.cost_mult, 1.10) and em.mark_extra_activations == 1

    pb = cat.get_support_effect("Pure Brutality")
    assert pb.tier == 5 and math.isclose(pb.cost_mult, 1.20) and math.isclose(pb.more_phys, 1.30)
    assert pb.no_ele_dmg and pb.no_chaos_dmg

    fz = cat.get_support_effect("Freeze")
    assert fz.tier == 2 and math.isclose(fz.cost_mult, 1.20) and math.isclose(fz.more_freeze_buildup, 1.50)

    vs = cat.get_support_effect("Volatile Shades")
    assert math.isclose(vs.cost_mult, 1.20) and vs.shade_explosion_on_death

    sh = cat.get_support_effect("Silas' Hunger")
    assert sh.is_lineage and sh.limit_global and sh.min_tier == "chase" and sh.req_lv == 65
    assert math.isclose(sh.cost_mult, 1.20) and math.isclose(sh.more_phys, 1.30)
    assert math.isclose(sh.phys_life_leech_pct, 30.0) and sh.is_empowered_source
    assert math.isclose(sh.self_cb_life_pct_on_hit, 10.0)

    ls_doc = json.loads((REPO_ROOT / "data" / "poe2db_1.0" / "lineage_supports_1.0.json").read_text(encoding="utf-8"))
    sh_json = ls_doc["lineage_supports"]["Silas' Hunger"]
    assert sh_json["classification"] == "bespoke_primitive"
    assert sh_json["lineage_mechanic"] == "silas_hunger"
    assert sh_json["fail_closed_reasons"] == []


def test_gain_frenzy_max_fc_and_fractional_carry() -> None:
    s: dict[str, object] = {"frenzy": 0, "frenzy_extra_acc": 0.0}
    # Cap respects max_fc > 5 (no hardcoded min(5, ...))
    for _ in range(8):
        sim._gain_frenzy(s, 1, max_fc=7, extra_pct=0.0)
    assert s["frenzy"] == 7

    # Fractional carry: 30% extra on 1 -> after 4 gains accumulator reaches 1.2 (+1 bonus, 0.2 carry)
    s2: dict[str, object] = {"frenzy": 0, "frenzy_extra_acc": 0.0}
    for _ in range(4):
        sim._gain_frenzy(s2, 1, max_fc=10, extra_pct=30.0)
    assert s2["frenzy"] == 5
    assert math.isclose(float(s2["frenzy_extra_acc"]), 0.2, abs_tol=1e-9)


def test_move_speed_per_frenzy_and_charge_regulation_end_gen() -> None:
    sword = _make_weapon("Two Hand Swords")
    boots = _make_gear_item(
        "Boots1",
        "Braced Sabatons",
        "Test Darkray",
        extra_global={"move_speed_per_frenzy": 5.0, "max_frenzy_charges": 1.0},
    )
    evis = sim.EquippedSkill(name="Eviscerate", gem_lv=18, role="clear", weapon_sets=frozenset({1}))
    cr = sim.EquippedSkill(name="Charge Regulation", gem_lv=18, role="spirit", weapon_sets=frozenset({1}))

    st_no_gen = _make_state(items={"Weapon1": sword, "Boots1": boots}, skills=(evis, cr))
    st_with_gen = _make_state(
        items={"Weapon1": sword, "Boots1": boots, "Charm1": cat.make_valakos_roar()}, skills=(evis, cr)
    )

    ws_no = sim.resolve_character_stats(st_no_gen, 1)
    ws_yes = sim.resolve_character_stats(st_with_gen, 1)
    assert ws_yes.max_frenzy_charges == 4
    # 4 * 5% = +20% MS when generator is active (not artificially capped at 3)
    assert math.isclose(ws_yes.move_speed_pct - ws_no.move_speed_pct, 20.0, abs_tol=1e-6)
    # Priority-1: Charge Regulation consumes charges instead of generating Endurance Charges
    assert not ws_yes.has_endurance_charge_gen


def test_eviscerate_perpetual_and_heightened_charges() -> None:
    sword = _make_weapon("Two Hand Swords")
    evis_base = sim.EquippedSkill(name="Eviscerate", gem_lv=18, quality=20, role="clear", weapon_sets=frozenset({1}))
    evis_sup = sim.EquippedSkill(
        name="Eviscerate",
        gem_lv=18,
        quality=20,
        role="clear",
        supports=("Perpetual Charge", "Heightened Charges"),
        weapon_sets=frozenset({1}),
    )
    st_base = _make_state(items={"Weapon1": sword, "Charm1": cat.make_valakos_roar()}, skills=(evis_base,))
    st_sup = _make_state(items={"Weapon1": sword, "Charm1": cat.make_valakos_roar()}, skills=(evis_sup,))
    res_base = sim.evaluate_build_state(st_base, relax_attrs=True)
    res_sup = sim.evaluate_build_state(st_sup, relax_attrs=True)
    assert res_sup.clear.dps > res_base.clear.dps


def test_valako_and_defensive_styles_separate_timers_and_no_frenzy_during_eviscerate() -> None:
    sword = _make_weapon("Two Hand Swords")
    evis = sim.EquippedSkill(name="Eviscerate", gem_lv=18, quality=20, role="clear", weapon_sets=frozenset({1}))
    evis_b = sim.EquippedSkill(name="Eviscerate", gem_lv=18, quality=20, role="boss", weapon_sets=frozenset({2}))
    mana_ring = _make_gear_item(
        "Ring2", "Gold Ring", "Mana Ring", extra_global={"mana_regen_pct": 1000.0, "mana_flat": 500.0}
    )
    lc_ring = _make_gear_item("Ring1", "Gold Ring", "Shift Ring", extra_global={"phys_taken_as_light": 30.0})
    st_vr_noshift = _make_state(
        items={"Weapon1": sword, "Ring2": mana_ring, "Charm1": cat.make_valakos_roar()}, skills=(evis, evis_b)
    )
    st_vr = _make_state(
        items={"Weapon1": sword, "Ring1": lc_ring, "Ring2": mana_ring, "Charm1": cat.make_valakos_roar()},
        skills=(evis, evis_b),
    )
    st_ds = _make_state(
        items={"Weapon1": sword, "Ring2": mana_ring},
        skills=(evis, evis_b),
        asc_nodes=(sim.NODE_DEFENSIVE_STYLES,),
        asc_choices={sim.NODE_DEFENSIVE_STYLES: "25284"},
    )
    st_both = _make_state(
        items={"Weapon1": sword, "Ring1": lc_ring, "Ring2": mana_ring, "Charm1": cat.make_valakos_roar()},
        skills=(evis, evis_b),
        asc_nodes=(sim.NODE_DEFENSIVE_STYLES,),
        asc_choices={sim.NODE_DEFENSIVE_STYLES: "25284"},
    )
    assert sim.has_frenzy_charge_generator(st_vr_noshift)
    assert sim.has_frenzy_charge_generator(st_vr)
    assert sim.has_frenzy_charge_generator(st_ds)
    # Priority-1 Valako's Roar only triggers on Lightning hits -> NO reliable Boss frenzy without phys->light shift.
    r_vr_ns = sim.evaluate_build_state(st_vr_noshift, relax_attrs=True)
    assert r_vr_ns.boss.charge_reg_frenzy_uptime == 0.0
    assert r_vr_ns.boss.dps == 0.0
    assert r_vr_ns.clear.dps > 0.0
    # With phys->light shift, 4.0s Defensive Styles cadence beats 10.0s Valako's Roar, and both together stack!
    r_vr = sim.evaluate_build_state(st_vr, relax_attrs=True)
    r_ds = sim.evaluate_build_state(st_ds, relax_attrs=True)
    r_both = sim.evaluate_build_state(st_both, relax_attrs=True)
    assert r_vr.boss.dps > 0.0
    assert r_ds.boss.dps > r_vr.boss.dps
    assert r_both.boss.dps > r_ds.boss.dps


def test_combat_frenzy_cd_pin_electrocute_and_snipers_mark_eternal_mark() -> None:
    sword = _make_weapon("Two Hand Swords")
    atk_pin = sim.EquippedSkill(
        name="Cyclone", gem_lv=18, role="boss", supports=("Pin",), weapon_sets=frozenset({1, 2})
    )
    cf_lv8 = sim.EquippedSkill(name="Combat Frenzy", gem_lv=8, quality=0, role="spirit", weapon_sets=frozenset({1, 2}))
    cf_lv20_q20_norm = sim.EquippedSkill(
        name="Combat Frenzy",
        gem_lv=20,
        quality=20,
        alt_quality=False,
        role="spirit",
        supports=("Charge Profusion I",),
        weapon_sets=frozenset({1, 2}),
    )
    cf_lv20_q20_alt = sim.EquippedSkill(
        name="Combat Frenzy",
        gem_lv=20,
        quality=20,
        alt_quality=True,
        role="spirit",
        supports=("Charge Profusion I",),
        weapon_sets=frozenset({1, 2}),
    )
    s_lv8 = sim._select_timeline_skills(
        _make_state(items={"Weapon1": sword}, skills=(atk_pin, cf_lv8)),
        sim.resolve_character_stats(_make_state(items={"Weapon1": sword}, skills=(atk_pin, cf_lv8)), 1),
        sim._monster_for_context(_make_stage(), "boss"),
        "boss",
        24.0,
        None,
    )
    s_lv20_norm = sim._select_timeline_skills(
        _make_state(items={"Weapon1": sword}, skills=(atk_pin, cf_lv20_q20_norm)),
        sim.resolve_character_stats(_make_state(items={"Weapon1": sword}, skills=(atk_pin, cf_lv20_q20_norm)), 1),
        sim._monster_for_context(_make_stage(), "boss"),
        "boss",
        24.0,
        None,
    )
    s_lv20_alt = sim._select_timeline_skills(
        _make_state(items={"Weapon1": sword}, skills=(atk_pin, cf_lv20_q20_alt)),
        sim.resolve_character_stats(_make_state(items={"Weapon1": sword}, skills=(atk_pin, cf_lv20_q20_alt)), 1),
        sim._monster_for_context(_make_stage(), "boss"),
        "boss",
        24.0,
        None,
    )
    assert s_lv8 is not None and math.isclose(s_lv8["cf_cd_s"], 7.3, abs_tol=1e-6)
    # Normal Q20: base 6.1s CD, +10% extra charge (+30% Charge Profusion I = 40%)
    assert s_lv20_norm is not None and math.isclose(s_lv20_norm["cf_cd_s"], 6.1, abs_tol=1e-6)
    assert math.isclose(s_lv20_norm["cf_extra_pct"], 40.0, abs_tol=1e-6)
    # Gemling Alternate Q20: -1.0s CD (5.1s), additive extra-charge quality (10% base Q20 + 30% Charge Profusion I = 40%)
    assert s_lv20_alt is not None and math.isclose(s_lv20_alt["cf_cd_s"], 5.1, abs_tol=1e-6)
    assert math.isclose(s_lv20_alt["cf_extra_pct"], 40.0, abs_tol=1e-6)

    # Pin triggers Combat Frenzy even without Freeze!
    st_pin = _make_state(items={"Weapon1": sword}, skills=(atk_pin, cf_lv20_q20_norm))
    res_pin = sim.evaluate_build_state(st_pin, relax_attrs=True)
    assert res_pin.boss.charge_reg_frenzy_uptime > 0.0

    # Kitoko's Current marks external electrocute source
    gloves = _make_gear_item("Gloves1", "Jewelled Gloves", "Kitoko's Current")
    ws_elec = sim.resolve_character_stats(
        _make_state(items={"Weapon1": sword, "Gloves1": gloves}, skills=(atk_pin,)), 1
    )
    assert ws_elec.has_external_electrocute_source

    # Eternal Mark grants 2 activations per Sniper's Mark cast
    sm_em = sim.EquippedSkill(
        name="Sniper's Mark",
        gem_lv=18,
        role="mark",
        supports=("Eternal Mark", "Charge Profusion I"),
        weapon_sets=frozenset({1}),
    )
    st_sm = _make_state(items={"Weapon1": sword}, skills=(atk_pin, sm_em))
    s_sm = sim._select_timeline_skills(
        st_sm,
        sim.resolve_character_stats(st_sm, 1),
        sim._monster_for_context(_make_stage(), "boss"),
        "boss",
        24.0,
        None,
    )
    assert s_sm is not None
    assert s_sm["sm_extra_acts"] == 1
    assert math.isclose(s_sm["sm_extra_pct"], 30.0, abs_tol=1e-6)


def test_weapon_gates_rending_dash_cull_the_weak_and_greentusk_engage() -> None:
    sword = _make_weapon("Two Hand Swords")
    dagger = _make_weapon("Daggers")
    spear = _make_weapon("Spears")
    rd = sim.EquippedSkill(name="Rending Dash", gem_lv=18, role="utility", weapon_sets=frozenset({1}))
    ctw = sim.EquippedSkill(name="Cull The Weak", gem_lv=18, role="utility", weapon_sets=frozenset({1}))
    eng = sim.EquippedSkill(name="Engage", gem_lv=18, role="utility", weapon_sets=frozenset({3}))

    # Rending Dash requires Sword
    assert sim.has_frenzy_charge_generator(_make_state(items={"Weapon1": sword}, skills=(rd,)))
    assert not sim.has_frenzy_charge_generator(_make_state(items={"Weapon1": dagger}, skills=(rd,)))

    # Cull The Weak requires Spear
    assert sim.has_frenzy_charge_generator(_make_state(items={"Weapon1": spear}, skills=(ctw,)))
    assert not sim.has_frenzy_charge_generator(_make_state(items={"Weapon1": sword}, skills=(ctw,)))

    # Engage + Off-hand Greentusk paired with a legal main-hand 1H weapon counts as generator
    sword_1h = _make_weapon("One Hand Swords", slot="Weapon3")
    assert sim.has_frenzy_charge_generator(
        _make_state(
            items={"Weapon1": sword, "Weapon3": sword_1h, "Offhand3": cat.make_greentusk(slot="Offhand3")},
            skills=(eng,),
        )
    )
    assert not sim.has_frenzy_charge_generator(_make_state(items={"Weapon1": sword}, skills=(eng,)))

    # Rending Dash MUST NOT grant Frenzy on non-kill boss hits!
    cyc = sim.EquippedSkill(name="Cyclone", gem_lv=18, role="boss", weapon_sets=frozenset({1}))
    res_rd_boss = sim.evaluate_build_state(_make_state(items={"Weapon1": sword}, skills=(cyc, rd)), relax_attrs=True)
    assert res_rd_boss.boss.charge_reg_frenzy_uptime == 0.0


def test_original_sin_nullifies_despair_chaos_res_reduction() -> None:
    sword = _make_weapon("Two Hand Swords")
    os_ring = cat.make_original_sin(slot="Ring1")
    skill = sim.EquippedSkill(name="Cyclone", gem_lv=18, role="boss", weapon_sets=frozenset({1}))
    monster = sim._monster_for_context(_make_stage(), "boss")

    st_os = _make_state(items={"Weapon1": sword, "Ring1": os_ring}, skills=(skill,))
    ws_os = sim.resolve_character_stats(st_os, 1)
    assert ws_os.ele_to_chaos_100
    h_no_desp = sim.evaluate_skill_hit(ws_os, skill, monster, context="boss")

    # Inject Despair-like negative chaos res delta via extra_global on Ring2
    desp_ring = _make_gear_item("Ring2", "Gold Ring", "Despair Test")
    st_desp = _make_state(items={"Weapon1": sword, "Ring1": os_ring, "Ring2": desp_ring}, skills=(skill,))
    ws_desp = sim.resolve_character_stats(st_desp, 1)
    tpl = replace(sim._build_skill_hit_template(ws_desp, skill, context="boss"), enemy_res_delta=(("chaos", -45.0),))
    h_with_desp = sim._evaluate_template_hit(tpl, ws_desp, skill, monster, context="boss")
    assert math.isclose(h_with_desp.post_chaos, h_no_desp.post_chaos, rel_tol=1e-9)


def test_pure_brutality_silas_hunger_and_empowered_determination() -> None:
    sword = _make_weapon("Two Hand Swords")
    added_ele_ring = _make_gear_item(
        "Ring1", "Gold Ring", "Ele Ring", extra_global={"extra_fire": 50.0, "extra_chaos": 25.0}
    )

    sk_plain = sim.EquippedSkill(name="Blade of Night", gem_lv=18, role="boss", weapon_sets=frozenset({1}))
    sk_pb = sim.EquippedSkill(
        name="Blade of Night", gem_lv=18, role="boss", supports=("Pure Brutality",), weapon_sets=frozenset({1})
    )
    dagger = _make_weapon("Daggers")
    st_pb = _make_state(items={"Weapon1": dagger, "Ring1": added_ele_ring}, skills=(sk_pb,))
    ws_pb = sim.resolve_character_stats(st_pb, 1)
    monster = sim._monster_for_context(_make_stage(), "boss")
    h_pb = sim.evaluate_skill_hit(ws_pb, sk_pb, monster, context="boss")
    assert h_pb.pre_fire == 0.0 and h_pb.pre_cold == 0.0 and h_pb.pre_light == 0.0 and h_pb.pre_chaos == 0.0
    assert h_pb.pre_phys > 0.0

    # Silas' Hunger grants 30% more Phys, is_empowered_source (activating inc_empowered & Rakiata's Flow), and CB self-dmg
    sk_silas = sim.EquippedSkill(
        name="Eviscerate",
        gem_lv=18,
        role="boss",
        supports=("Silas' Hunger", "Rakiata's Flow"),
        weapon_sets=frozenset({1, 2}),
    )
    emp_ring = _make_gear_item(
        "Ring1",
        "Gold Ring",
        "Emp Ring",
        extra_global={"inc_empowered": 100.0, "extra_fire": 50.0, "phys_taken_as_light": 30.0},
    )
    st_silas = _make_state(
        items={"Weapon1": sword, "Ring1": emp_ring, "Charm1": cat.make_valakos_roar()}, skills=(sk_silas,)
    )
    ws_silas = sim.resolve_character_stats(st_silas, 1)
    tpl_silas = sim._build_skill_hit_template(ws_silas, sk_silas, context="boss")
    assert tpl_silas.has_empowered_source
    assert math.isclose(tpl_silas.phys_life_leech_pct, 30.0)
    assert math.isclose(tpl_silas.self_cb_life_pct_on_hit, 10.0)
    res_silas = sim.evaluate_build_state(st_silas, relax_attrs=True)
    assert res_silas.boss.self_life_report is not None and res_silas.boss.self_life_report.total_spent > 0.0

    # Weapon Mastery: Determination sets vampiric_strikes_cd_s and parried_debuff_extra_s
    st_det = _make_state(items={"Weapon1": dagger}, skills=(sk_plain,), asc_nodes=(sim.NODE_MASTERY_DETERMINATION,))
    ws_det = sim.resolve_character_stats(st_det, 1)
    assert ws_det.vampiric_strikes_cd_s == 6.0
    assert ws_det.parried_debuff_extra_s >= 1.0
    assert not sim._build_skill_hit_template(ws_det, sk_plain, context="boss").has_empowered_source


def test_infernal_cry_ruin_worldcutter_dual_stance_and_infernal_step_mitigation() -> None:
    sword = _make_weapon("Two Hand Swords")
    ic = sim.EquippedSkill(name="Infernal Cry", gem_lv=18, role="warcry", weapon_sets=frozenset({1}))
    wc = sim.EquippedSkill(name="Worldcutter", gem_lv=18, role="boss", weapon_sets=frozenset({1}))
    gp = sim.EquippedSkill(name="Gladiator's Prowess", gem_lv=18, role="clear", weapon_sets=frozenset({1}))

    # Weapon Mastery: Ruin adds +1 empowered attack
    st_ruin = _make_state(items={"Weapon1": sword}, skills=(wc, ic, gp), asc_nodes=(sim.NODE_MASTERY_RUIN,))
    ws_ruin = sim.resolve_character_stats(st_ruin, 1)
    assert ws_ruin.ruin_extra_empowered == 1

    # Gladiator's Prowess unlocks BOTH Sandstorm and Blood Ground on Worldcutter simultaneously
    s_wc = sim._select_timeline_skills(
        st_ruin, ws_ruin, sim._monster_for_context(_make_stage(), "boss"), "boss", 24.0, None
    )
    assert s_wc is not None
    assert s_wc["wc_sand_hit"] is not None
    assert s_wc["wc_blood_dps"] > 0.0

    # Infernal Step self fire hit reduced by armour_to_ele and recoup_life_pct
    oro = cat.make_oros_sacrifice(slot="Weapon1")
    istep = sim.EquippedSkill(name="Infernal Step", gem_lv=13, role="boss", weapon_sets=frozenset({1, 2}))
    r_raw = sim.evaluate_build_state(
        _make_state(items={"Weapon1": oro}, skills=(istep,)),
        extra_tree_stats={"fire_res": 75.0, "armour": 1000.0},
        relax_attrs=True,
    )
    r_mit = sim.evaluate_build_state(
        _make_state(items={"Weapon1": oro}, skills=(istep,)),
        extra_tree_stats={"fire_res": 75.0, "armour": 1000.0, "armour_to_ele": 100.0, "recoup_life_pct": 50.0},
        relax_attrs=True,
    )
    assert r_raw.boss.self_life_report is not None and r_mit.boss.self_life_report is not None
    assert r_mit.boss.self_life_report.total_spent < r_raw.boss.self_life_report.total_spent


def test_volatile_shades_explosion_on_expiry_and_ws3_engage_parried() -> None:
    dagger = _make_weapon("Daggers")
    sa_plain = sim.EquippedSkill(name="Shadow Assault", gem_lv=20, role="boss", weapon_sets=frozenset({1, 2}))
    sa_vs = sim.EquippedSkill(
        name="Shadow Assault", gem_lv=20, role="boss", supports=("Volatile Shades",), weapon_sets=frozenset({1, 2})
    )
    st_plain = _make_state(items={"Weapon1": dagger}, skills=(sa_plain,))
    st_vs = _make_state(items={"Weapon1": dagger}, skills=(sa_vs,))
    s_vs = sim._select_timeline_skills(
        st_vs,
        sim.resolve_character_stats(st_vs, 1),
        sim._monster_for_context(_make_stage(), "boss"),
        "boss",
        24.0,
        None,
    )
    assert s_vs is not None and s_vs["shade_exp_hit_dmg"] > 0.0
    assert (
        sim.evaluate_build_state(st_vs, relax_attrs=True).boss.dps
        > sim.evaluate_build_state(st_plain, relax_attrs=True).boss.dps
    )

    # WS3 Engage + dual Greentusk triggers parried_until and grants >= 1 Frenzy Charge
    sword_1h = _make_weapon("One Hand Swords", slot="Weapon1")
    gt_mh = cat.make_greentusk(slot="Weapon3")
    gt = cat.make_greentusk(slot="Offhand3")
    eng = sim.EquippedSkill(name="Engage", gem_lv=18, role="utility", weapon_sets=frozenset({3}))
    cyc = sim.EquippedSkill(name="Cyclone", gem_lv=18, role="boss", weapon_sets=frozenset({1}))
    st_eng = _make_state(items={"Weapon1": sword_1h, "Weapon3": gt_mh, "Offhand3": gt}, skills=(cyc, eng))
    ws1 = sim.resolve_character_stats(st_eng, 1)
    ws3 = sim.resolve_character_stats(st_eng, 3)
    s_eng = sim._select_timeline_skills(st_eng, ws1, sim._monster_for_context(_make_stage(), "boss"), "boss", 24.0, ws3)
    assert s_eng is not None
    assert sim._step_utility_casts(s_eng, 3)
    assert s_eng["ws3_engage_parried"]
    assert s_eng["parried_until"] > 0.0
    assert s_eng["frenzy"] >= 1
