"""Wave v20h Worker 2 unit tests for catalog.py and sim.py mana & movement-speed physics."""

from __future__ import annotations

import math
from dataclasses import replace
from pathlib import Path

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.core import passive_stat_bridge as psb
from sebbuild_poe2.core import sustain_combat as sc
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import sim
from sebbuild_poe2.unified.specs import BuildSpec, StageSpec


def _make_stage(*, char_lv: int = 90, tier: str = "chase", max_links: int = 6) -> StageSpec:
    return StageSpec(
        stage_num=10,
        name="Chase",
        tier=tier,
        char_lv=char_lv,
        passive_budget=100,
        asc_pts=8,
        ilvl_cap=84,
        max_support_tier=5,
        allow_lineage=True,
        max_links=max_links,
        budget_cap_div=None,
        require_ele_res_cap=False,
        min_pob_ehp=0.0,
        max_respec_from_prev=None,
    )


def _make_weapon(
    item_class: str = "One Hand Swords",
    *,
    slot: str = "Weapon1",
    phys_min: float = 200.0,
    phys_max: float = 350.0,
    light_min: float = 0.0,
    light_max: float = 0.0,
    aps: float = 1.6,
    crit: float = 8.0,
    extra_global: dict[str, float] | None = None,
) -> im.LiteralItem:
    b = cat.legal_weapon_bases((item_class,), 84)[0]
    it = im.LiteralItem(
        slot=slot,
        rarity="Rare",
        name=f"Test {item_class}",
        base_name=b.base_name,
        ilvl=82,
        quality=20,
        computed_local={
            "phys_min": phys_min,
            "phys_max": phys_max,
            "light_min": light_min,
            "light_max": light_max,
            "aps": aps,
            "crit": crit,
        },
        computed_global={},
    )
    fin = cat.finalize_unified_item(it, base_def=b)
    if extra_global:
        merged_g = dict(fin.computed_global)
        merged_g.update(extra_global)
        fin = replace(fin, computed_global=merged_g)
    return fin


def _make_item(
    slot: str,
    base_name: str,
    name: str | None = None,
    *,
    rarity: str = "Magic",
    quality: int = 20,
    extra_global: dict[str, float] | None = None,
) -> im.LiteralItem:
    it = im.LiteralItem(
        slot=slot,
        rarity=rarity,
        name=name or base_name,
        base_name=base_name,
        ilvl=82,
        quality=quality,
        computed_local={},
        computed_global={},
    )
    if slot.endswith("Flask1"):
        return replace(it, computed_global=dict(extra_global or {}))
    fin = cat.finalize_unified_item(it, base_def=cat.get_base_def(base_name))
    if extra_global:
        merged_g = dict(fin.computed_global)
        merged_g.update(extra_global)
        fin = replace(fin, computed_global=merged_g)
    return fin


def _make_state(
    *,
    items: dict[str, im.LiteralItem],
    skills: tuple[sim.EquippedSkill, ...],
    stage: StageSpec | None = None,
    asc_nodes: tuple[str, ...] = (),
    asc_choices: dict[str, str] | None = None,
    shared_nodes: tuple[str, ...] = (),
    anoint_node: str | None = None,
    allowed_weapon_classes: tuple[str, ...] = ("Two Hand Swords", "One Hand Swords", "Daggers"),
) -> sim.BuildState:
    stg = stage or _make_stage()
    spec = BuildSpec(
        build_id="v20h-sim-catalog-test",
        display_name="V20h Sim Catalog Test",
        class_name="Duelist",
        tree_root=psb.CLASS_START_NODE["Duelist"],
        allowed_ascendancies=("Duelist1",),
        allowed_weapon_classes=allowed_weapon_classes,
        dual_wield_allowed=True,
        default_armour_archetypes=("str_dex",),
        locale="en",
        results_path=Path("/tmp/v20h_sim_catalog_results.json"),
        build_dir=Path("/tmp/v20h_sim_catalog_build"),
        stages=(stg,),
    )
    return sim.BuildState(
        spec=spec,
        stage=stg,
        ascendancy_id="Duelist1",
        items=items,
        skills=skills,
        shared_nodes=shared_nodes,
        asc_nodes=asc_nodes,
        asc_choices=dict(asc_choices or {}),
        anoint_node=anoint_node,
    )


def test_mana_remnants_ggpk_level_and_quality_table() -> None:
    assert cat.mana_remnants_per_globe(4, 0) == 47.0
    assert cat.mana_remnants_per_globe(20, 0) == 281.0
    assert cat.mana_remnants_per_globe(20, 20) == 321.0
    assert cat.mana_remnants_per_globe(20, 20, alt_quality=True) == 281.0
    assert cat.mana_remnants_per_globe(40, 0) == 738.0
    # Verify catalog constants also expose the real GGPK Lv20 base rather than legacy 75.0
    mrem_cfg = cat._SKILL_SPECIAL_FLAGS["Mana Remnants"]
    assert mrem_cfg["mana_per_remnant_lv20"] == 281.0
    assert mrem_cfg["on_kill_spawn_chance"] == 0.25
    assert mrem_cfg["alt_quality_mana_regen_pct_per_q"] == 2.0


def test_catalog_ring_suffix_guard_allows_oisins_oath() -> None:
    stg = _make_stage()
    ring_no_oath = cat.build_stage_rare_item(
        "Ring1",
        "Amethyst Ring",
        stg,
        weapon_style="ele_as_crit",
        suffix_tags=("mana_leech",),
        allow_chaos_mana_leech=False,
        has_oisins_oath=False,
    )
    ring_with_oath = cat.build_stage_rare_item(
        "Ring1",
        "Amethyst Ring",
        stg,
        weapon_style="ele_as_crit",
        suffix_tags=("mana_leech",),
        allow_chaos_mana_leech=False,
        has_oisins_oath=True,
    )
    assert ring_no_oath.computed_global.get("phys_mana_leech", 0.0) == 0.0
    assert ring_no_oath.computed_global.get("mana_leech", 0.0) == 0.0
    assert (
        ring_with_oath.computed_global.get("phys_mana_leech", 0.0)
        + ring_with_oath.computed_global.get("mana_leech", 0.0)
    ) > 0.0


def test_oisins_oath_enables_elemental_mana_leech_skill_locally() -> None:
    # Pure elemental hit (0 physical damage) + 6% mana leech on weapon.
    weap = _make_weapon(
        "Two Hand Swords",
        phys_min=0.0,
        phys_max=0.0,
        light_min=500.0,
        light_max=700.0,
        extra_global={"mana_leech": 6.0},
    )
    loc = dict(weap.computed_local)
    loc.update({"phys_min": 0.0, "phys_max": 0.0, "light_min": 500.0, "light_max": 700.0})
    weap = replace(weap, computed_local=loc)
    eq_plain = sim.EquippedSkill(
        name="Worldcutter", gem_lv=20, quality=20, supports=(), role="boss", weapon_sets=frozenset({1, 2})
    )
    eq_oath = sim.EquippedSkill(
        name="Worldcutter",
        gem_lv=20,
        quality=20,
        supports=("Oisín's Oath",),
        role="boss",
        weapon_sets=frozenset({1, 2}),
    )
    st_plain = _make_state(items={"Weapon1": weap}, skills=(eq_plain,))
    st_oath = _make_state(items={"Weapon1": weap}, skills=(eq_oath,))
    ws_plain = sim.resolve_character_stats(st_plain, 1)
    ws_oath = sim.resolve_character_stats(st_oath, 1)
    assert not ws_plain.has_oisins_oath
    assert ws_oath.has_oisins_oath
    # Skill-local template flag matches ASCII-folded "Oisín's Oath"
    tpl_plain = sim._build_skill_hit_template(ws_oath, eq_plain, context="boss")
    tpl_oath = sim._build_skill_hit_template(ws_oath, eq_oath, context="boss")
    assert not tpl_plain.has_oisins_oath
    assert tpl_oath.has_oisins_oath
    rep_plain, _ = sim.simulate_timeline(st_plain, ws_plain, "boss")
    rep_oath, _ = sim.simulate_timeline(st_oath, ws_oath, "boss")
    assert rep_plain.mana_report is not None and rep_oath.mana_report is not None
    assert rep_plain.mana_report.total_leech_effective == 0.0
    assert rep_oath.mana_report.total_leech_effective > 0.0


def test_mana_on_kill_pct_scales_with_max_mana_and_keeps_flat_separate() -> None:
    weap = _make_weapon("One Hand Swords", phys_min=500.0, phys_max=800.0)
    eq = sim.EquippedSkill(
        name="Eviscerate", gem_lv=20, quality=20, supports=(), role="clear", weapon_sets=frozenset({1, 2})
    )
    st = _make_state(items={"Weapon1": weap}, skills=(eq,))
    ws_base = sim.resolve_character_stats(st, 1)
    ws_pct = sim.resolve_character_stats(st, 1, extra_tree_stats={"mana_flat": 1000.0, "mana_on_kill_pct": 2.0})
    ws_flat = sim.resolve_character_stats(st, 1, extra_tree_stats={"mana_flat": 1000.0, "mana_on_kill": 2.0})
    assert ws_pct.max_mana > 1000.0

    # Call _step_herald_effects directly with a guaranteed kill to verify exact recovery math
    def _run_kill(ws: sim.ResolvedWeaponSetStats) -> float:
        ml = sc.LeechSustainLedger(pool_max=ws.max_mana, start_pool=100.0)
        m = mech.monster_stats(82, "standard_boss")
        tr = sc.AilmentTracker.for_monster(m)
        s = {
            "by_name": {},
            "stats": ws,
            "monster": m,
            "t": 0.0,
            "tracker": tr,
            "mob_bl": 0.0,
            "mob_decay": 0.0,
            "mob_hp": 1.0,
            "hot_bolts": 0,
            "ht_hit": None,
            "total_direct_dmg": 0.0,
            "total_herald_dmg": 0.0,
            "has_shade_sys": False,
            "mana_ledger": ml,
            "life_ledger": sc.LeechSustainLedger(pool_max=1000.0),
            "self_life_ledger": sc.LeechSustainLedger(pool_max=1000.0),
            "ctw_has_spear": False,
            "rd_has_sword": False,
            "shroud_eq": None,
            "context": "clear",
            "hi_hit": None,
            "no_dot": True,
            "pack_mob_hp": 100.0,
        }
        sim._step_herald_effects(s, 1000.0, 0.0, 0.1, 1)
        return ml.cur - 100.0

    rec_base = _run_kill(ws_base)
    rec_pct = _run_kill(ws_pct)
    rec_flat = _run_kill(ws_flat)
    assert rec_base == 0.0
    assert math.isclose(rec_flat, 2.0, rel_tol=1e-6)
    assert math.isclose(rec_pct, ws_pct.max_mana * 0.02, rel_tol=1e-6)
    assert rec_pct > 20.0  # >> 2.0 flat


def test_partial_mana_cost_to_life_split_has_life_drain_and_ci_fatal() -> None:
    weap = _make_weapon("One Hand Swords", phys_min=300.0, phys_max=500.0)
    eq = sim.EquippedSkill(
        name="Eviscerate", gem_lv=20, quality=20, supports=(), role="boss", weapon_sets=frozenset({1, 2})
    )
    st = _make_state(items={"Weapon1": weap}, skills=(eq,))
    ws_base = sim.resolve_character_stats(st, 1)
    ws_part = sim.resolve_character_stats(st, 1, extra_tree_stats={"mana_cost_to_life_pct": 40.0})
    ws_cap = sim.resolve_character_stats(
        st, 1, extra_tree_stats={"mana_cost_to_life_pct": 80.0, "mana_cost_converted_to_life": 50.0}
    )
    hb_base = sim._evaluate_template_hit(
        sim._build_skill_hit_template(ws_base, eq), ws_base, eq, mech.monster_stats(82, "pinnacle")
    )
    hb_part = sim._evaluate_template_hit(
        sim._build_skill_hit_template(ws_part, eq), ws_part, eq, mech.monster_stats(82, "pinnacle")
    )
    hb_cap = sim._evaluate_template_hit(
        sim._build_skill_hit_template(ws_cap, eq), ws_cap, eq, mech.monster_stats(82, "pinnacle")
    )
    assert math.isclose(hb_part.life_cost, hb_base.mana_cost * 0.40, rel_tol=1e-6)
    assert math.isclose(hb_part.mana_cost, hb_base.mana_cost * 0.60, rel_tol=1e-6)
    assert math.isclose(hb_cap.life_cost, hb_base.mana_cost, rel_tol=1e-6)
    assert hb_cap.mana_cost == 0.0
    # Triggers has_life_drain inside _select_timeline_skills
    sel = sim._select_timeline_skills(st, ws_part, mech.monster_stats(82, "pinnacle"), "boss", 10.0, None)
    assert sel is not None and sel["has_life_drain"] is True
    # CI with partial life conversion -> fatal life cost > 1 violation
    ci_weap = _make_weapon(
        "Two Hand Swords", phys_min=300.0, phys_max=500.0, extra_global={"mana_cost_to_life_pct": 50.0}
    )
    eq_wc = sim.EquippedSkill(
        name="Worldcutter", gem_lv=20, quality=20, supports=(), role="boss", weapon_sets=frozenset({1, 2})
    )
    st_ci = _make_state(items={"Weapon1": ci_weap}, skills=(eq_wc,), shared_nodes=(sim.KS_CHAOS_INOCULATION,))
    res_ci = sim.evaluate_build_state(st_ci, relax_attrs=True)
    assert any("Chaos Inoculation" in v and "life cost" in v for v in res_ci.violations)


def test_attack_cost_efficiency_gear_and_per_resource_cost_inc() -> None:
    weap_base = _make_weapon("One Hand Swords")
    weap_eff = _make_weapon("One Hand Swords", extra_global={"attack_cost_efficiency": 50.0})
    eq = sim.EquippedSkill(
        name="Eviscerate", gem_lv=20, quality=20, supports=(), role="boss", weapon_sets=frozenset({1, 2})
    )
    ws_base = sim.resolve_character_stats(_make_state(items={"Weapon1": weap_base}, skills=(eq,)), 1)
    ws_eff = sim.resolve_character_stats(_make_state(items={"Weapon1": weap_eff}, skills=(eq,)), 1)
    m = mech.monster_stats(82, "pinnacle")
    hb_base = sim._evaluate_template_hit(sim._build_skill_hit_template(ws_base, eq), ws_base, eq, m)
    hb_eff = sim._evaluate_template_hit(sim._build_skill_hit_template(ws_eff, eq), ws_eff, eq, m)
    assert math.isclose(hb_eff.mana_cost, hb_base.mana_cost / 1.5, rel_tol=1e-6)
    # Per-resource mana_cost_inc / life_cost_inc
    ws_hyb = sim.resolve_character_stats(
        _make_state(items={"Weapon1": weap_base}, skills=(eq,)),
        1,
        extra_tree_stats={"mana_cost_to_life_pct": 50.0, "mana_cost_inc": 20.0, "life_cost_inc": 50.0},
    )
    hb_hyb = sim._evaluate_template_hit(sim._build_skill_hit_template(ws_hyb, eq), ws_hyb, eq, m)
    assert math.isclose(hb_hyb.mana_cost, hb_base.mana_cost * 0.5 * 1.20, rel_tol=1e-6)
    assert math.isclose(hb_hyb.life_cost, hb_base.mana_cost * 0.5 * 1.50, rel_tol=1e-6)


def test_inc_spirit_pct_from_tree_scales_spirit_ledger() -> None:
    weap = _make_weapon("One Hand Swords", extra_global={"spirit": 50.0})
    eq = sim.EquippedSkill(
        name="Eviscerate", gem_lv=20, quality=20, supports=(), role="boss", weapon_sets=frozenset({1, 2})
    )
    st = _make_state(items={"Weapon1": weap}, skills=(eq,))
    ws_base = sim.resolve_character_stats(st, 1)
    ws_inc = sim.resolve_character_stats(st, 1, extra_tree_stats={"spirit_pct": 20.0})
    sp_base = sim._compute_spirit_for_ws(st, ws_base)
    sp_inc = sim._compute_spirit_for_ws(st, ws_inc)
    # Base capacity = 100 campaign + 50 gear = 150; +20% inc Spirit scales ALL of it -> 180
    assert sp_base.total_capacity == 150
    assert sp_inc.total_capacity == 180


def test_pob2_ms_formula_ignore_armour_and_smooth_cov() -> None:
    # Vaal Cuirass has -5% BASE armour penalty.
    body = _make_item("BodyArmour1", "Vaal Cuirass", extra_global={"move_speed": 0.0})
    boots = _make_item("Boots1", "Blacksteel Sabatons", extra_global={"move_speed": 40.0})
    eq = sim.EquippedSkill(
        name="Eviscerate", gem_lv=20, quality=20, supports=(), role="boss", weapon_sets=frozenset({1, 2})
    )
    weap = _make_weapon("One Hand Swords")
    st = _make_state(items={"Weapon1": weap, "BodyArmour1": body, "Boots1": boots}, skills=(eq,))
    ws_pen = sim.resolve_character_stats(st, 1)
    # Exact PoB2 formula: (1 - 0.05) * (1 + 0.40) - 1 = 0.95 * 1.40 - 1 = 0.33 -> +33.0% (NOT additive +35.0%)
    expected = ((1.0 + ws_pen.loadout.gear_ms_pen / 100.0) * 1.40 - 1.0) * 100.0
    assert ws_pen.loadout.gear_ms_pen < 0.0
    assert math.isclose(ws_pen.move_speed_pct, expected, abs_tol=1e-5)
    # ignore_armour_ms_pen completely zeroes BASE armour/shield penalty
    ws_ign = sim.resolve_character_stats(st, 1, extra_tree_stats={"ignore_armour_ms_penalty": 1.0})
    assert math.isclose(ws_ign.move_speed_pct, 40.0, abs_tol=1e-5)
    # Smooth ms_cov is continuous at +45% and strictly increasing above +45%
    assert math.isclose(sim._smooth_ms_cov(45.0), 1.30, rel_tol=1e-9)
    assert sim._smooth_ms_cov(60.0) > sim._smooth_ms_cov(45.0)
    assert sim._smooth_ms_cov(100.0) > sim._smooth_ms_cov(60.0)
    assert sim._smooth_ms_cov(100.0) < 1.55


def test_gear_stat_key_map_and_flask_bases() -> None:
    expected_aliases = {
        "mana_regeneration": "mana_regen_pct",
        "recover_mana_kill": "mana_on_kill_pct",
        "amount_mana_leeched": "inc_mana_leeched",
        "mana_costs_converted_life": "mana_cost_to_life_pct",
        "mana_recovery_flask": "flask_mana_rec_inc",
        "flask_mana_recovery": "flask_mana_rec_inc",
        "mana_flask_charge": "mana_flask_charges_gained",
        "flask_charge": "flask_charges_gained_inc",
        "damage_recoup_mana": "recoup_mana_pct",
        "mana_pct": "mana_pct",
        "mana_on_kill_pct": "mana_on_kill_pct",
        "mana_leech_speed_pct": "mana_leech_speed_pct",
    }
    for k, v in expected_aliases.items():
        assert sim.GEAR_STAT_KEY_MAP.get(k) == v, f"{k} -> {sim.GEAR_STAT_KEY_MAP.get(k)!r} != {v!r}"
    assert sim.GEAR_STAT_KEY_MAP.get("mana") == "mana_flat"
    assert sim._MANA_FLASK_BASES["Greater Mana Flask"][2] == 70.0
    assert sim._LIFE_FLASK_BASES["Greater Life Flask"][2] == 70.0
    assert "Grand Mana Flask" in sim._MANA_FLASK_BASES
    assert "Colossal Mana Flask" in sim._MANA_FLASK_BASES
    assert "Colossal Life Flask" in sim._LIFE_FLASK_BASES


def test_karui_artefacts_guard_and_fortified_flask_gating() -> None:
    weap = _make_weapon("One Hand Swords")
    mf = _make_item("ManaFlask1", "Ultimate Mana Flask", quality=20)
    eq = sim.EquippedSkill(
        name="Eviscerate", gem_lv=20, quality=20, supports=(), role="boss", weapon_sets=frozenset({1, 2})
    )
    st_with_mf = _make_state(
        items={"Weapon1": weap, "ManaFlask1": mf}, skills=(eq,), asc_nodes=(sim.NODE_KARUI_ARTEFACTS,)
    )
    st_no_mf = _make_state(items={"Weapon1": weap}, skills=(eq,), asc_nodes=(sim.NODE_KARUI_ARTEFACTS,))
    ws_with_mf = sim.resolve_character_stats(st_with_mf, 1)
    ws_no_mf = sim.resolve_character_stats(st_no_mf, 1)
    assert ws_with_mf.mana_flask_guard_amt > 300.0
    assert ws_no_mf.mana_flask_guard_amt == 0.0
    # Fortified Flask MoM gating requires usable Mana Flask (and not Blood Magic)
    ws_ff_ok = sim.resolve_character_stats(st_with_mf, 1, extra_tree_stats={"fortified_flask_mom_pct": 20.0})
    ws_ff_no_mf = sim.resolve_character_stats(st_no_mf, 1, extra_tree_stats={"fortified_flask_mom_pct": 20.0})
    def_ok = sim._compute_defense_for_ws(st_with_mf, ws_ff_ok)
    def_no_mf = sim._compute_defense_for_ws(st_no_mf, ws_ff_no_mf)
    assert def_ok.mom_effective_life > def_no_mf.mom_effective_life


def test_mana_mag_pen_monotonically_decreases_with_smaller_deficit() -> None:
    weap = _make_weapon("Two Hand Swords", phys_min=300.0, phys_max=500.0, aps=1.8)
    eq = sim.EquippedSkill(
        name="Worldcutter", gem_lv=20, quality=20, supports=(), role="boss", weapon_sets=frozenset({1, 2})
    )
    st = _make_state(items={"Weapon1": weap}, skills=(eq,))
    res_high = sim.evaluate_build_state(st, relax_attrs=True, extra_tree_stats={"mana_cost_inc": 500.0})
    res_mid = sim.evaluate_build_state(st, relax_attrs=True, extra_tree_stats={"mana_cost_inc": 200.0})
    res_low = sim.evaluate_build_state(st, relax_attrs=True, extra_tree_stats={"mana_cost_inc": 0.0})
    assert res_high.boss.mana_report is not None and res_mid.boss.mana_report is not None
    assert res_low.boss.mana_report is not None
    d_high = res_high.boss.mana_report.total_drain_deficit
    d_mid = res_mid.boss.mana_report.total_drain_deficit
    d_low = res_low.boss.mana_report.total_drain_deficit
    assert d_high > d_mid > d_low > 0.0
    assert res_low.objective > res_mid.objective > res_high.objective
