from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any

import pytest

from sebbuild_poe2.core import _blood_bridge as bb
from sebbuild_poe2.core import economy as econ
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import sustain_combat as sc
from sebbuild_poe2.unified import build_intel as bi
from sebbuild_poe2.unified import export as exp
from sebbuild_poe2.unified import optimizer as opt
from sebbuild_poe2.unified import sim, specs
from sebbuild_poe2.unified import uniques_engine as ue


def _stage(name: str) -> specs.StageSpec:
    return next(s for s in specs.DEFAULT_STAGES if s.name == name)


def _minimal_sword_state(
    stage_name: str = "Late",
    *,
    skills: tuple[sim.EquippedSkill, ...] | None = None,
    shared_nodes: tuple[str, ...] = (),
    extra_items: dict[str, im.LiteralItem] | None = None,
) -> sim.BuildState:
    stg = _stage(stage_name)
    spec = specs.get_build_spec("maa_sword")
    items = opt._assemble_stage_items(spec, stg, archetype="ar", weapon_base="Flamberge", dual_wield=False)
    if extra_items:
        items.update(extra_items)
    sk = (
        skills
        if skills is not None
        else (sim.EquippedSkill("Worldcutter", (), min(20, stg.max_links + 14), 20, frozenset({1, 2}), "boss", True),)
    )
    return sim.BuildState(
        spec=spec,
        stage=stg,
        ascendancy_id="MasterAtArms" if not stg.is_campaign else "",
        asc_nodes=(),
        shared_nodes=shared_nodes,
        ws1_nodes=(),
        ws2_nodes=(),
        items=items,
        skills=sk,
        travel_map={},
        jewels={},
    )


def test_rigwalds_ferocity_no_global_template_cache_collision() -> None:
    st = _minimal_sword_state(
        "Chase",
        skills=(sim.EquippedSkill("Worldcutter", ("Rigwald's Ferocity",), 20, 20, frozenset({1, 2}), "boss", True),),
    )
    ws1 = sim.resolve_character_stats(st, 1)
    ws2 = dataclasses.replace(ws1, weapon_set=2)
    ws2._tpl_sig_box = ws1._tpl_sig_box
    eq = st.skills[0]
    t1 = sim._build_skill_hit_template(ws1, eq, context="boss")
    t2 = sim._build_skill_hit_template(ws2, eq, context="boss")
    assert t1.base_inc_as_sup != pytest.approx(t2.base_inc_as_sup)
    assert t1.base_global_more != pytest.approx(t2.base_global_more)


def test_giants_blood_two_hand_mace_pairing_legal() -> None:
    st_base = _minimal_sword_state("Late", shared_nodes=(sim.KS_GIANTS_BLOOD,))
    mace = im.LiteralItem(
        slot="Weapon1",
        rarity="Rare",
        name="Test Maul",
        base_name="Felled Greatclub",
        ilvl=80,
        quality=20,
        affixes=[],
        unique_lines=[],
        augments=[],
        computed_local={"phys_min": 50.0, "phys_max": 100.0, "aps": 1.1, "crit": 5.0},
        computed_global={},
        req_lv=65,
        req_str=120,
        req_dex=0,
        req_int=0,
    )
    shield = im.LiteralItem(
        slot="Offhand1",
        rarity="Rare",
        name="Test Shield",
        base_name="Blacksteel Tower Shield",
        ilvl=80,
        quality=20,
        affixes=[],
        unique_lines=[],
        augments=[],
        computed_local={"armour": 400.0, "block": 26.0},
        computed_global={},
        req_lv=65,
        req_str=120,
        req_dex=0,
        req_int=0,
    )
    mace2 = dataclasses.replace(mace, slot="Offhand2")
    w2_mace = dataclasses.replace(mace, slot="Weapon2")
    st = dataclasses.replace(
        st_base,
        items={**st_base.items, "Weapon1": mace, "Offhand1": shield, "Weapon2": w2_mace, "Offhand2": mace2},
    )
    res = sim.evaluate_build_state(st)
    assert not any("Two-handed weapon" in v for v in res.violations), res.violations


def test_exact_pob2_curse_scaling_and_quality() -> None:
    prim = sim.EquippedSkill("Worldcutter", (), 20, 0, frozenset({1, 2}), "boss", True)
    mon = sim._monster_for_context(_stage("Late"), "boss")

    def _ce(curse_name: str, lv: int, q: int = 0) -> dict[str, Any]:
        st_c = _minimal_sword_state(
            "Late",
            skills=(prim, sim.EquippedSkill(curse_name, (), lv, q, frozenset({1, 2}), "utility", True)),
        )
        s_c = sim._select_timeline_skills(st_c, sim.resolve_character_stats(st_c, 1), mon, "boss", 25.0, None)
        assert s_c is not None
        return s_c["curse_entries"][0]

    # Boss monster rarity has 0.50x curse effect multiplier.
    assert _ce("Vulnerability", 7, 0)["armour_red"] == pytest.approx(382.0 * 0.50)
    assert _ce("Vulnerability", 10, 0)["armour_red"] == pytest.approx(1136.0 * 0.50)
    assert _ce("Vulnerability", 20, 0)["armour_red"] == pytest.approx(19210.0 * 0.50)
    assert _ce("Vulnerability", 20, 20)["armour_red"] == pytest.approx(19210.0 * 1.10 * 0.50)
    assert _ce("Elemental Weakness", 7, 0)["ele_res_delta"] == pytest.approx(-46.0 * 0.50)
    assert _ce("Despair", 30, 0)["chaos_res_delta"] == pytest.approx(-56.0 * 0.50)


def test_effective_block_frac_cap_50_and_magma_barrier() -> None:
    st = _minimal_sword_state("Late")
    ws = sim.resolve_character_stats(st, 1)
    ld_hi = dataclasses.replace(ws.loadout, shield_block=80.0)
    assert sim._effective_block_frac(ws, ld_hi) == pytest.approx(0.50)

    ld_40 = dataclasses.replace(ws.loadout, shield_block=30.0)
    ws_mb = dataclasses.replace(ws, magma_barrier_block_inc=25.0)
    assert sim._effective_block_frac(ws_mb, ld_40) == pytest.approx(0.375)


def test_elemental_focus_non_ailment_dot_and_lucky_unlucky_cancel() -> None:
    st_plain = _minimal_sword_state(
        "Late",
        skills=(sim.EquippedSkill("Worldcutter", (), 20, 0, frozenset({1, 2}), "boss", True),),
    )
    st_ef = dataclasses.replace(
        st_plain,
        skills=(sim.EquippedSkill("Worldcutter", ("Elemental Focus",), 20, 0, frozenset({1, 2}), "boss", True),),
    )
    ws = sim.resolve_character_stats(st_plain, 1)
    mon = sim._monster_for_context(st_plain.stage, "boss")
    d_plain = sim.evaluate_skill_non_ailment_dot_dps(
        ws, st_plain.skills[0], mon, base_dot_dps=1000.0, damage_type="fire"
    )
    d_ef = sim.evaluate_skill_non_ailment_dot_dps(ws, st_ef.skills[0], mon, base_dot_dps=1000.0, damage_type="fire")
    assert d_ef == pytest.approx(d_plain * 1.25)

    eq = sim.EquippedSkill("Worldcutter", (), 20, 0, frozenset({1, 2}), "boss", True)
    ws_norm = sim.resolve_character_stats(st_plain, 1)
    tpl_norm = sim._build_skill_hit_template(ws_norm, eq, context="boss")
    tpl_lk = dataclasses.replace(tpl_norm, prim_hit_mods={"crit_mods": None, "lucky_damage_scopes": ("all",)})
    tpl_uk = dataclasses.replace(tpl_norm, prim_hit_mods={"crit_mods": None, "unlucky_damage_scopes": ("physical",)})
    tpl_both = dataclasses.replace(
        tpl_norm,
        prim_hit_mods={
            "crit_mods": None,
            "lucky_damage_scopes": ("all",),
            "unlucky_damage_scopes": ("physical",),
        },
    )
    h_norm = sim._evaluate_template_hit(tpl_norm, ws_norm, eq, mon, context="boss")
    h_lk = sim._evaluate_template_hit(tpl_lk, ws_norm, eq, mon, context="boss")
    h_uk = sim._evaluate_template_hit(tpl_uk, ws_norm, eq, mon, context="boss")
    h_both = sim._evaluate_template_hit(tpl_both, ws_norm, eq, mon, context="boss")
    assert h_lk.pre_phys > h_norm.pre_phys > h_uk.pre_phys
    assert h_both.pre_phys == pytest.approx(h_norm.pre_phys)


def test_tacatis_ire_scales_poison_faster() -> None:
    st = _minimal_sword_state(
        "Chase",
        skills=(sim.EquippedSkill("Worldcutter", ("Tacati's Ire",), 20, 20, frozenset({1, 2}), "boss", True),),
    )
    st_no_tacati = _minimal_sword_state(
        "Chase",
        skills=(sim.EquippedSkill("Worldcutter", (), 20, 20, frozenset({1, 2}), "boss", True),),
    )
    ws = sim.resolve_character_stats(st, 1)
    ws_p = dataclasses.replace(ws, poison_chance_pct=100.0, rage_on_melee_hit=10.0, max_rage=30)
    ws_no_rage = dataclasses.replace(ws, poison_chance_pct=100.0, rage_on_melee_hit=0.0, max_rage=0)
    rep_b, _ = sim.simulate_timeline(st, ws_p, "boss")
    rep_no_rage, _ = sim.simulate_timeline(st, ws_no_rage, "boss")
    rep_no_tacati, _ = sim.simulate_timeline(st_no_tacati, ws_p, "boss")
    assert rep_b.dps > 0.0
    assert rep_b.poison_dps > 0.0
    assert rep_b.poison_dps > rep_no_rage.poison_dps
    assert rep_b.poison_dps > rep_no_tacati.poison_dps


def test_optimizer_round_trip_and_guards(monkeypatch: pytest.MonkeyPatch) -> None:
    stg = specs.StageSpec(
        10,
        "Chase",
        "chase",
        95,
        122,
        8,
        82,
        5,
        True,
        6,
        200.0,
        True,
        20000.0,
        None,
        strict_ehp_floor=True,
        min_boots_ms=30.0,
        comfort_boots_ms=35.0,
        allow_corrupt_gem_21=True,
        min_chaos_res_pct=75.0,
        require_boss_recovery=True,
        stage_budget_floor_s=45.0,
    )
    rt = opt._deserialize_stage_spec(dataclasses.asdict(stg))
    for f in (
        "strict_ehp_floor",
        "min_boots_ms",
        "comfort_boots_ms",
        "allow_corrupt_gem_21",
        "min_chaos_res_pct",
        "require_boss_recovery",
        "stage_budget_floor_s",
    ):
        assert getattr(rt, f) == getattr(stg, f)

    st = _minimal_sword_state("Late")
    it = dataclasses.replace(st.items["BodyArmour1"], bonded_applied=True)
    it_rt = opt.deserialize_literal_item(opt.serialize_literal_item(it))
    assert it_rt.bonded_applied is True

    rare_gloves = dataclasses.replace(st.items["Gloves1"], rarity="Rare", augments=["Idol of Sirrius"])
    uniq_boots = dataclasses.replace(st.items["Boots1"], rarity="Unique", augments=["Idol of Sirrius"])
    items_dedup = {"Gloves1": rare_gloves, "Boots1": uniq_boots}
    opt._dedup_limited_augments(items_dedup, _stage("Chase"), priority_slot="Gloves1")
    assert "Idol of Sirrius" not in items_dedup["Gloves1"].augments
    assert "Idol of Sirrius" in items_dedup["Boots1"].augments

    gs_sapphire = je.GrandSpectrumJewel("sapphire", "123")
    assert opt._jewel_res_delta(gs_sapphire) == (6.0, 6.0, 6.0)

    # Confirm _live_respec_ok is bound before _fix_res runs (no NameError when live PoB res < 75).
    def _fake_dual(*_a: Any, **_kw: Any) -> dict[str, Any]:
        return {
            "ws1": {"late": 25000.0},
            "ws2": {"late": 25000.0},
            "defences": {
                1: {
                    "fire_res": 60.0,
                    "cold_res": 75.0,
                    "light_res": 75.0,
                    "str": 200,
                    "dex": 200,
                    "int": 200,
                    "req_str": 1,
                    "req_dex": 1,
                    "req_int": 1,
                    "spirit": 100,
                    "spirit_reserved": 0,
                },
                2: {
                    "fire_res": 60.0,
                    "cold_res": 75.0,
                    "light_res": 75.0,
                    "str": 200,
                    "dex": 200,
                    "int": 200,
                    "req_str": 1,
                    "req_dex": 1,
                    "req_int": 1,
                    "spirit": 100,
                    "spirit_reserved": 0,
                },
            },
        }

    from sebbuild_poe2.unified import export as _ux

    monkeypatch.setattr(_ux, "verify_dual_weapon_set_pob_ehp", _fake_dual)
    res = sim.evaluate_build_state(st)
    opt._apply_live_pob_ehp_feedback(
        st,
        res,
        "ar",
        [],
        dataclasses.replace(opt.OptimizerConfig.fast(), use_live_pob_feedback=True),
        None,
    )


def test_blood_combat_session_query_after_push_ignite_and_ledger_sign() -> None:
    eng = bb.load_blood_engine()
    assert eng is not None
    tr = sc.AilmentTracker(ailment_threshold=100.0)
    m_l = sc.LeechSustainLedger(pool_max=500.0, flat_regen_s=50.0)
    l_l = sc.LeechSustainLedger(pool_max=2000.0, flat_regen_s=20.0)
    cs = bb.BloodCombatSession.from_timeline_setup(
        tr,
        m_l,
        l_l,
        l_l,
        dur_s=10.0,
        base_life_flat_regen_s=20.0,
        caustic_mana_life_pct=0.0,
        reg_mf_rate=0.0,
        self_life_degen_s=0.0,
        max_life=2000.0,
        same_life=True,
        blood_magic=False,
        has_life_drain=True,
        has_sac_blood=False,
        has_berserk=False,
    )
    assert cs is not None
    try:
        cs.push_ignite(0.0, 4.0, 123.0)
        cs.query_at(1.0)
        assert cs.active_ignite_dps == pytest.approx(123.0)
        cs.query_at(5.0)
        assert cs.active_ignite_dps == pytest.approx(0.0)
        cs.step_sustain_raw(0.0, 1.0, 0.0, 0.0, 100.0, 0.0, 0, 1, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0, 0, 0.0, 0.0, 0.0)
        rep_b = cs.finish(1.0)
    finally:
        cs.close()

    m_py = sc.LeechSustainLedger(pool_max=500.0, flat_regen_s=50.0)
    m_py.spend(0.0, 100.0)
    m_py.advance_to(1.0)
    rep_py = m_py.report()
    assert rep_b.mana.energy_residual == pytest.approx(rep_py.energy_residual, abs=1e-9)


def test_core_and_unified_round9_fixes() -> None:
    st_belt = im.make_soul_tether("late")
    assert st_belt.computed_global["charm_duration_inc"] == pytest.approx(18.0)
    assert st_belt.computed_global["charm_slots"] == pytest.approx(2.0)

    loc: dict[str, float] = {}
    glob: dict[str, float] = {}
    im.parse_mod_line("50% increased maximum Energy Shield", False, True, loc, glob)
    assert glob.get("inc_es") == pytest.approx(50.0)
    assert "es_pct" not in loc

    _abyss_cost, abyss_hi = econ._essence_tier_cost("Essence of the Abyss", 80, "late")
    _abr_cost, abr_hi = econ._essence_tier_cost("Essence of Abrasion", 80, "late")
    assert abyss_hi is True
    assert abr_hi is False

    tbl_names = {nm for nm, _ in bi.RUNE_COMPENSATION_TABLE}
    assert "Soul Core of Tacati" in tbl_names
    assert "Soul Core of Citaqualotl" in tbl_names

    assert exp._loc_jewel_line("Allocates Blood Magic", "zh_TW") == "配置 祭血術"

    txt_vg, _ = ue.resolve_roll_ranges("+(-40—40)% to Fire Resistance", 0.0)
    assert "+-" not in txt_vg
    assert Path("data/poe2db_1.0/augments_1.0.json").is_file()
    txt_neg, vals_neg = ue.resolve_roll_ranges("(-15—-5)% reduced Attribute Requirements", 1.0)
    assert "+-" not in txt_neg
    assert vals_neg
