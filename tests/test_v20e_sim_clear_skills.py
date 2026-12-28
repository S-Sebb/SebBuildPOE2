"""Wave 20e tests for sim.py clear-skill legality, Infernal Step + Oro's Sacrifice, Eviscerate + Rending Dash."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import passive_stat_bridge as psb
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import sim
from sebbuild_poe2.unified.specs import BuildSpec, StageSpec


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


def _make_sword_state(
    *,
    items: dict[str, im.LiteralItem],
    skills: tuple[sim.EquippedSkill, ...],
    stage: StageSpec | None = None,
    extra_shared_nodes: tuple[str, ...] = (),
) -> sim.BuildState:
    stg = stage or _make_stage()
    spec = BuildSpec(
        build_id="v20e-sword-test",
        display_name="V20e Sword Test",
        class_name="Warrior",
        tree_root=psb.CLASS_START_NODE["Warrior"],
        allowed_ascendancies=("Warrior1",),
        allowed_weapon_classes=("Two Hand Swords", "One Hand Swords"),
        dual_wield_allowed=True,
        default_armour_archetypes=("str",),
        locale="en",
        results_path=Path("/tmp/v20e_sword_results.json"),
        build_dir=Path("/tmp/v20e_sword_build"),
        stages=(stg,),
    )
    return sim.BuildState(
        spec=spec,
        stage=stg,
        ascendancy_id="Warrior1",
        items=items,
        skills=skills,
        shared_nodes=extra_shared_nodes,
    )


def _make_monk_state(
    *,
    items: dict[str, im.LiteralItem],
    skills: tuple[sim.EquippedSkill, ...],
    stage: StageSpec | None = None,
) -> sim.BuildState:
    stg = stage or _make_stage()
    spec = BuildSpec(
        build_id="v20e-monk-test",
        display_name="V20e Monk Test",
        class_name="Monk",
        tree_root=psb.CLASS_START_NODE["Monk"],
        allowed_ascendancies=("Monk1",),
        allowed_weapon_classes=("Daggers",),
        dual_wield_allowed=True,
        default_armour_archetypes=("ev_es",),
        locale="en",
        results_path=Path("/tmp/v20e_monk_results.json"),
        build_dir=Path("/tmp/v20e_monk_build"),
        stages=(stg,),
    )
    return sim.BuildState(
        spec=spec,
        stage=stg,
        ascendancy_id="Monk1",
        items=items,
        skills=skills,
    )


def _make_weapon(
    base_cls: str = "Two Hand Swords",
    *,
    slot: str = "Weapon1",
    name: str = "Test Weapon",
    ilvl: int = 82,
) -> im.LiteralItem:
    b = cat.legal_weapon_bases((base_cls,), 84)[0]
    it = im.LiteralItem(
        slot=slot,
        rarity="Rare",
        name=name,
        base_name=b.base_name,
        ilvl=ilvl,
        quality=20,
    )
    return cat.finalize_unified_item(it, base_def=b)


def test_allowed_and_banned_clear_skills_legality() -> None:
    sword = _make_weapon("Two Hand Swords", slot="Weapon1", name="Test 2H Sword")
    rd = sim.EquippedSkill(name="Rending Dash", gem_lv=18, role="utility", weapon_sets=frozenset({1}))
    evis = sim.EquippedSkill(name="Eviscerate", gem_lv=18, role="clear", weapon_sets=frozenset({1}))
    cyc = sim.EquippedSkill(name="Cyclone", gem_lv=18, role="clear", weapon_sets=frozenset({1}))

    stg_allow_evis = replace(_make_stage(), allowed_clear_skills=("Eviscerate", "Infernal Step"))
    res_ok = sim.evaluate_build_state(
        _make_sword_state(items={"Weapon1": sword}, skills=(evis, rd), stage=stg_allow_evis),
        relax_attrs=True,
    )
    assert not any("allowed_clear_skills" in v for v in res_ok.violations), res_ok.violations

    res_bad = sim.evaluate_build_state(
        _make_sword_state(items={"Weapon1": sword}, skills=(cyc, rd), stage=stg_allow_evis),
        relax_attrs=True,
    )
    assert any("allowed_clear_skills" in v and "Cyclone" in v for v in res_bad.violations), res_bad.violations

    res_none = sim.evaluate_build_state(
        _make_sword_state(items={"Weapon1": sword}, skills=(), stage=stg_allow_evis),
        relax_attrs=True,
    )
    assert any("allowed_clear_skills" in v and "None" in v for v in res_none.violations), res_none.violations

    stg_ban_cyc = replace(_make_stage(), banned_clear_skills=("Cyclone",))
    res_banned = sim.evaluate_build_state(
        _make_sword_state(items={"Weapon1": sword}, skills=(cyc,), stage=stg_ban_cyc),
        relax_attrs=True,
    )
    assert any("is banned for clear" in v and "Cyclone" in v for v in res_banned.violations), res_banned.violations


def test_monk_whirling_blades_ws1_and_shadow_assault_ws2_passes_banned_clear() -> None:
    d1 = _make_weapon("Daggers", slot="Weapon1", name="Test Dagger 1")
    d2 = _make_weapon("Daggers", slot="Offhand1", name="Test Dagger 2")
    wb = sim.EquippedSkill(name="Whirling Blades", gem_lv=18, role="clear", weapon_sets=frozenset({1}))
    sa = sim.EquippedSkill(name="Shadow Assault", gem_lv=18, role="boss", weapon_sets=frozenset({2}))
    stg = replace(_make_stage(), banned_clear_skills=("Shadow Assault",))

    res = sim.evaluate_build_state(
        _make_monk_state(items={"Weapon1": d1, "Offhand1": d2}, skills=(wb, sa), stage=stg),
        relax_attrs=True,
    )
    assert not any("banned for clear" in v for v in res.violations), res.violations

    sa_clear = sim.EquippedSkill(name="Shadow Assault", gem_lv=18, role="clear", weapon_sets=frozenset({1, 2}))
    res_fail = sim.evaluate_build_state(
        _make_monk_state(items={"Weapon1": d1, "Offhand1": d2}, skills=(sa_clear,), stage=stg),
        relax_attrs=True,
    )
    assert any("Shadow Assault" in v and "banned for clear" in v for v in res_fail.violations), res_fail.violations


def test_infernal_step_legality_and_oros_sacrifice_mechanics() -> None:
    sword = _make_weapon("Two Hand Swords", slot="Weapon1", name="Plain 2H Sword")
    oro = cat.make_oros_sacrifice("chase", slot="Weapon1")
    istep = sim.EquippedSkill(name="Infernal Step", gem_lv=13, role="clear", weapon_sets=frozenset({1}))
    istep_both = sim.EquippedSkill(name="Infernal Step", gem_lv=13, role="clear", weapon_sets=frozenset({1, 2}))

    # Missing Oro's Sacrifice -> violation.
    res_no_oro = sim.evaluate_build_state(
        _make_sword_state(items={"Weapon1": sword}, skills=(istep,)),
        relax_attrs=True,
    )
    assert any("Oro's Sacrifice" in v for v in res_no_oro.violations), res_no_oro.violations

    # Weapon2 overrides Weapon1 with non-Oro -> violation on WS2.
    sword_ws2 = _make_weapon("Two Hand Swords", slot="Weapon2", name="Other 2H Sword")
    res_ws2_bad = sim.evaluate_build_state(
        _make_sword_state(items={"Weapon1": oro, "Weapon2": sword_ws2}, skills=(istep_both,)),
        relax_attrs=True,
    )
    assert any("Oro's Sacrifice" in v for v in res_ws2_bad.violations), res_ws2_bad.violations

    # Level < 54 -> violation.
    res_low_lv = sim.evaluate_build_state(
        _make_sword_state(items={"Weapon1": oro}, skills=(istep,), stage=_make_stage(char_lv=53)),
        relax_attrs=True,
    )
    assert any("char_lv >= 54" in v for v in res_low_lv.violations), res_low_lv.violations

    # Wrong granted gem level -> violation.
    istep_14 = sim.EquippedSkill(name="Infernal Step", gem_lv=14, role="clear", weapon_sets=frozenset({1}))
    res_bad_lv = sim.evaluate_build_state(
        _make_sword_state(items={"Weapon1": oro}, skills=(istep_14,)),
        relax_attrs=True,
    )
    assert any("granted at level 13" in v for v in res_bad_lv.violations), res_bad_lv.violations

    # Valid with Oro's Sacrifice on Weapon1 (and WS2 fallback when Weapon2 is absent).
    res_ok = sim.evaluate_build_state(
        _make_sword_state(items={"Weapon1": oro}, skills=(istep_both,), stage=_make_stage(char_lv=54)),
        relax_attrs=True,
    )
    assert not any("Oro's Sacrifice" in v or "Infernal Step" in v for v in res_ok.violations), res_ok.violations

    # Weapon-granted Infernal Step does not consume one of the 9 base Skill Gem slots.
    filler_names = (
        "Cyclone",
        "Eviscerate",
        "Rending Dash",
        "Worldcutter",
        "Infernal Cry",
        "War Banner",
        "Sniper's Mark",
        "Freezing Mark",
        "Skewer",
    )
    full_bar = (
        istep,
        *(sim.EquippedSkill(name=nm, gem_lv=15, role="utility", weapon_sets=frozenset({1})) for nm in filler_names),
    )
    res_slots = sim.evaluate_build_state(
        _make_sword_state(items={"Weapon1": oro}, skills=full_bar),
        relax_attrs=True,
    )
    assert not any("Skill gem slots" in v for v in res_slots.violations), res_slots.violations

    # Oro's Sacrifice counts as a Frenzy Charge generator.
    st_oro = _make_sword_state(items={"Weapon1": oro}, skills=(istep_both,))
    assert sim.has_frenzy_charge_generator(st_oro)

    # Timeline mechanics: positive clear DPS, self fire damage scaled by fire res, frenzy gen at 3 flames in boss.
    res_low_fres = sim.evaluate_build_state(
        st_oro,
        extra_tree_stats={"inc_attack_speed": 60.0},
        relax_attrs=True,
    )
    res_high_fres = sim.evaluate_build_state(
        st_oro,
        extra_tree_stats={"inc_attack_speed": 60.0, "fire_res": 120.0},
        relax_attrs=True,
    )
    assert res_high_fres.clear.dps > 0.0
    assert res_high_fres.boss.self_life_report is not None
    assert res_low_fres.boss.self_life_report is not None
    assert res_high_fres.boss.self_life_report.total_spent > 0.0
    assert res_high_fres.boss.self_life_report.total_spent < res_low_fres.boss.self_life_report.total_spent
    assert res_high_fres.boss.charge_reg_frenzy_uptime > 0.0


def test_eviscerate_plus_rending_dash_legal_and_strong_clear() -> None:
    sword = _make_weapon("Two Hand Swords", slot="Weapon1", name="Test 2H Sword")
    evis = sim.EquippedSkill(name="Eviscerate", gem_lv=18, role="clear", weapon_sets=frozenset({1}))
    rd = sim.EquippedSkill(name="Rending Dash", gem_lv=18, role="utility", weapon_sets=frozenset({1}))

    st_no_gen = _make_sword_state(items={"Weapon1": sword}, skills=(evis,))
    assert not sim.has_frenzy_charge_generator(st_no_gen)
    res_no_gen = sim.evaluate_build_state(st_no_gen, relax_attrs=True)
    assert any("Frenzy Charge generator" in v for v in res_no_gen.violations), res_no_gen.violations

    st_with_rd = _make_sword_state(items={"Weapon1": sword}, skills=(evis, rd))
    assert sim.has_frenzy_charge_generator(st_with_rd)
    res_rd = sim.evaluate_build_state(
        st_with_rd,
        extra_tree_stats={"inc_phys": 3500.0, "inc_attack_speed": 100.0},
        relax_attrs=True,
    )
    assert not any("Frenzy Charge generator" in v for v in res_rd.violations), res_rd.violations
    assert res_rd.clear.dps > 0.0
    assert res_rd.clear.charge_reg_frenzy_uptime > 0.0


def test_allowed_and_banned_boss_skills_legality() -> None:
    sword = _make_weapon("Two Hand Swords", slot="Weapon1", name="Test 2H Sword")
    wc = sim.EquippedSkill(name="Worldcutter", gem_lv=18, role="boss", weapon_sets=frozenset({2}))
    perf = sim.EquippedSkill(name="Perforate", gem_lv=18, role="boss", weapon_sets=frozenset({2}))

    stg_allow_wc = replace(_make_stage(), allowed_boss_skills=("Worldcutter",))
    res_ok = sim.evaluate_build_state(
        _make_sword_state(items={"Weapon1": sword}, skills=(wc,), stage=stg_allow_wc),
        relax_attrs=True,
    )
    assert not any("allowed_boss_skills" in v for v in res_ok.violations), res_ok.violations

    res_bad = sim.evaluate_build_state(
        _make_sword_state(items={"Weapon1": sword}, skills=(perf,), stage=stg_allow_wc),
        relax_attrs=True,
    )
    assert any("Boss skill" in v and "allowed_boss_skills" in v and "Perforate" in v for v in res_bad.violations), (
        res_bad.violations
    )

    res_none = sim.evaluate_build_state(
        _make_sword_state(items={"Weapon1": sword}, skills=(), stage=stg_allow_wc),
        relax_attrs=True,
    )
    assert any("Boss skill" in v and "allowed_boss_skills" in v and "None" in v for v in res_none.violations), (
        res_none.violations
    )

    stg_ban_perf = replace(_make_stage(), banned_boss_skills=("Perforate",))
    res_banned = sim.evaluate_build_state(
        _make_sword_state(items={"Weapon1": sword}, skills=(perf,), stage=stg_ban_perf),
        relax_attrs=True,
    )
    assert any("Boss skill" in v and "is banned for boss" in v and "Perforate" in v for v in res_banned.violations), (
        res_banned.violations
    )
