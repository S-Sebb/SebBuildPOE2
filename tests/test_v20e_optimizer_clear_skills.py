"""Focused tests for Wave v20e declarative clear/boss skill limits in the unified optimizer."""

from __future__ import annotations

import copy

import pytest

from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import optimizer as opt
from sebbuild_poe2.unified import sim, specs
from sebbuild_poe2.unified import uniques_engine as ue


@pytest.mark.parametrize("stage_name", ["Act 2", "Mid"])
def test_maa_cyclone_clear_skill(stage_name: str) -> None:
    spec = specs.MAA_SWORD_SPEC
    stage = spec.stage(stage_name)
    res = opt.optimize_stage(spec, stage, config=opt.OptimizerConfig.fast())
    assert res.sim.legal, f"{stage_name} illegal: {res.sim.violations}"
    clr = sim._select_primary_skill(res.state, "clear", 1)
    assert clr is not None
    assert clr.name == "Cyclone"


def test_maa_late_clear_and_boss_skill_limits() -> None:
    spec = specs.MAA_SWORD_SPEC
    cfg = opt.OptimizerConfig.fast()
    mid = opt.optimize_stage(spec, spec.stage("Mid"), config=cfg)
    assert mid.sim.legal, f"Mid illegal: {mid.sim.violations}"
    mid_clr = sim._select_primary_skill(mid.state, "clear", 1)
    assert mid_clr is not None and mid_clr.name == "Cyclone"

    stage = spec.stage("Late")
    res = opt.optimize_stage(spec, stage, prev_result=mid, config=cfg)
    assert res.sim.legal, f"Late illegal: {res.sim.violations}"
    clr = sim._select_primary_skill(res.state, "clear", 1)
    boss = sim._select_primary_skill(res.state, "boss", 2)
    assert clr is not None and clr.name in ("Eviscerate", "Infernal Step")
    assert boss is not None and boss.name == "Worldcutter"
    if clr.name == "Eviscerate":
        assert sim.has_frenzy_charge_generator(res.state)


def test_monk_late_bans_shadow_assault_clear_only() -> None:
    spec = specs.MONK_DAGGER_SPEC
    stage = spec.stage("Late")
    res = opt.optimize_stage(spec, stage, config=opt.OptimizerConfig.fast())
    assert res.sim.legal, f"Monk Late illegal: {res.sim.violations}"
    clr = sim._select_primary_skill(res.state, "clear", 1)
    assert clr is not None
    assert clr.name != "Shadow Assault"
    # Shadow Assault remains legal as a dedicated WS2 boss skill.
    boss_ok_st = copy.copy(res.state)
    other_skills = tuple(eq for eq in boss_ok_st.skills if eq.name != "Shadow Assault" and eq.role != "boss")
    sa_lv = opt._max_gem_lv_for_stage("Shadow Assault", stage.char_lv)
    boss_ok_st.skills = (
        *other_skills,
        sim.EquippedSkill("Shadow Assault", (), sa_lv, 0, frozenset({2}), "boss", True),
    )
    boss_res = sim.evaluate_build_state(boss_ok_st)
    assert not any("banned for clear" in v for v in boss_res.violations)
    assert not any("banned for boss" in v for v in boss_res.violations)


def test_atziris_splendour_early_fills_all_six_soul_cores() -> None:
    spec = specs.MAA_SWORD_SPEC
    stage = spec.stage("Early")
    variants = ue.synthesize_unique_variants("Atziri's Splendour", "BodyArmour1", stage, {})
    assert variants
    az_item = variants[0][0]
    az_item.augments = []
    items = {"BodyArmour1": az_item}
    opt._apply_stage_runes(
        items,
        stage,
        spec,
        archetype="ar",
        rune_profile="balanced",
        weapon_style="phys_crit",
        ci_es_mode=False,
    )
    filled = items["BodyArmour1"].augments
    assert len(filled) == 6
    assert all("Soul Core" in name for name in filled)


def test_optimize_active_skills_with_oros_sacrifice_includes_infernal_step_lv13() -> None:
    spec = specs.MAA_SWORD_SPEC
    stage = spec.stage("Late")
    cfg = opt.OptimizerConfig.fast()
    st, _g, _ns, arch = opt._make_seed_state(spec, stage, None, cfg)
    oro = cat.make_oros_sacrifice(stage.tier, slot="Weapon1")
    weaps = cat.legal_weapon_bases(spec.allowed_weapon_classes, min(stage.ilvl_cap, stage.char_lv), stage=stage)
    w2_base = next(w.base_name for w in weaps if w.item_class == "Two Hand Swords")
    st = copy.copy(st)
    st.items = dict(st.items)
    st.items["Weapon1"] = oro
    st.items.pop("Offhand1", None)
    st.items["Weapon2"] = opt._build_stage_rare_item("Weapon2", w2_base, stage, arch, weapon_style="phys_crit")
    st.items.pop("Offhand2", None)
    # Give realistic endgame Fire Res and a non-life-cost amulet so Infernal Step's self-fire damage is sustainable on the bare seed.
    st = opt._repair_late_resistances(st, arch)
    st.items["Amulet1"] = opt._build_stage_rare_item("Amulet1", "Gold Amulet", stage, arch)

    elig = opt._eligible_stage_skills(spec, stage, st.ascendancy_id, st.asc_nodes, items=st.items)
    assert any(sk.name == "Infernal Step" for sk in elig)

    out_st, out_res = opt._optimize_active_skills(st, cfg)
    inf_eqs = [eq for eq in out_st.skills if eq.name == "Infernal Step"]
    assert inf_eqs
    assert inf_eqs[0].gem_lv == 13
    assert inf_eqs[0].weapon_sets == frozenset({1})
    boss_eq = sim._select_primary_skill(out_st, "boss", 2)
    assert boss_eq is not None and boss_eq.name == "Worldcutter"
    assert not any("Infernal Step" in v for v in out_res.violations)
