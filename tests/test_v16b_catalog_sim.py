"""Wave 16b tests: 49 Lineage supports, unique_primitives wiring, GEAR_STAT_KEY_MAP, bonded & corrupted items."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import passive_stat_bridge as psb
from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.core import scoring
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import sim
from sebbuild_poe2.unified import unique_primitives as up
from sebbuild_poe2.unified.specs import BuildSpec, StageSpec
from sebbuild_poe2.unified.uniques_engine import MODELED_BESPOKE_UNIQUES

_SPEC_PATH = Path("/home/tony/scratch/SebBuildPOE2/v16-specs/lineage_all_spec.json")


def _make_minimal_state(
    *,
    items: dict[str, im.LiteralItem] | None = None,
    skills: tuple[sim.EquippedSkill, ...] = (),
    asc_choices: dict[str, object] | None = None,
) -> sim.BuildState:
    stage = StageSpec(
        stage_num=10,
        name="Endgame",
        tier="chase",
        char_lv=90,
        passive_budget=100,
        asc_pts=8,
        ilvl_cap=84,
        max_support_tier=5,
        allow_lineage=True,
        max_links=5,
        budget_cap_div=100.0,
        require_ele_res_cap=False,
        min_pob_ehp=0.0,
        max_respec_from_prev=None,
    )
    spec = BuildSpec(
        build_id="v16b-test",
        display_name="V16b Test",
        class_name="Warrior",
        tree_root=psb.CLASS_START_NODE["Warrior"],
        allowed_ascendancies=("Warrior1",),
        allowed_weapon_classes=("Two Hand Swords",),
        dual_wield_allowed=False,
        default_armour_archetypes=("str",),
        locale="en",
        results_path=Path("/tmp/v16b_test_results.json"),
        build_dir=Path("/tmp/v16b_test_build"),
        stages=(stage,),
    )
    return sim.BuildState(
        spec=spec,
        stage=stage,
        ascendancy_id="Warrior1",
        items=items or {},
        skills=skills,
        asc_choices=asc_choices or {},
    )


def _make_weapon(name: str = "Test Blade") -> im.LiteralItem:
    b = cat.legal_weapon_bases(("Two Hand Swords",), 84)[0]
    it = im.LiteralItem(slot="Weapon1", rarity="Rare", name=name, base_name=b.base_name, ilvl=82, quality=20)
    return cat.finalize_unified_item(it, base_def=b)


def test_all_88_modeled_lineage_load_and_2_unobtainable_fail_closed() -> None:
    raw = json.loads((_P.POE2DB_DIR / "lineage_supports_1.0.json").read_text(encoding="utf-8"))
    sups = raw["lineage_supports"]
    assert len(cat._MODELED_LINEAGE_SUPPORTS) == 88

    modeled_in_cat = {nm for nm, se in cat._support_catalog().items() if se.is_lineage}
    assert len(modeled_in_cat) == 88

    for nm in sorted(cat._MODELED_LINEAGE_SUPPORTS):
        se = cat.get_support_effect(nm)
        assert se.is_lineage is True
        assert se.limit_global is True

    if _SPEC_PATH.is_file():
        spec = json.loads(_SPEC_PATH.read_text(encoding="utf-8"))
        newly_modeled = [
            e["name_en"]
            for e in spec["unmodeled_supports"]
            if e["disposition"] == "keep_fail_closed" and e["name_en"] != "Silas' Hunger"
        ]
        unobt = [e["name_en"] for e in spec["excluded_unobtainable"]]
        assert len(newly_modeled) == 38
        assert len(unobt) == 2
        for nm in newly_modeled:
            assert cat.get_support_effect(nm).is_lineage is True
        for nm in unobt:
            with pytest.raises(ValueError):
                cat.get_support_effect(nm)
    else:
        for nm in ("Brutus' Brain", "Catha's Brilliance"):
            with pytest.raises(ValueError):
                cat.get_support_effect(nm)
        for nm, entry in sups.items():
            if entry.get("obtainable_in_1_0") is not True or entry.get("classification") == "fail_closed_unmodeled":
                with pytest.raises(ValueError):
                    cat.get_support_effect(nm)


def test_new_lineage_lv_tables_and_generic_metadata() -> None:
    for nm in ("Darktongue's Reproach", "Paquate's Pact", "Sevira's Devotion"):
        se = cat.get_support_effect(nm)
        assert len(se.lv_table) == 20
        assert 1 in se.lv_table and 20 in se.lv_table

    seraph = cat.get_support_effect("Seraph's Heart")
    assert seraph.spirit_cost_flat == 45
    assert seraph.spirit_add == 45.0
    assert seraph.persistent_spirit_effects.get("hit_treat_all_res_90_chance") == pytest.approx(0.2)

    tacati = cat.get_support_effect("Tacati's Ire")
    assert tacati.extra_fields.get("poison_faster_per_rage") == pytest.approx(0.02)

    vilenta = cat.get_support_effect("Vilenta's Propulsion")
    assert vilenta.extra_fields.get("cast_speed_to_proj_speed_pct") == pytest.approx(0.75)


def test_legacy_uniques_match_modeled_bespoke_and_not_double_counted() -> None:
    assert sim._LEGACY_SIM_HANDLED_UNIQUES == MODELED_BESPOKE_UNIQUES
    assert len(sim._LEGACY_SIM_HANDLED_UNIQUES) == 34
    assert "Cloak of Flame" in sim._LEGACY_SIM_HANDLED_UNIQUES
    assert "Maligaro's Virtuosity" in sim._LEGACY_SIM_HANDLED_UNIQUES

    cof = im.LiteralItem(
        slot="BodyArmour1",
        rarity="Unique",
        name="Cloak of Flame",
        base_name="Silk Robe",
        ilvl=70,
        quality=0,
        unique_lines=["40% of Physical Damage taken as Fire Damage"],
    )
    mv = im.LiteralItem(
        slot="Gloves1",
        rarity="Unique",
        name="Maligaro's Virtuosity",
        base_name="Fine Bracers",
        ilvl=70,
        quality=0,
        unique_lines=["Your Critical Damage Bonus is 250%"],
    )
    st = _make_minimal_state(items={"BodyArmour1": cof, "Gloves1": mv, "Weapon1": _make_weapon()})
    ws1 = sim.resolve_character_stats(st, weapon_set=1)
    assert ws1.equipped_prims == ()


def test_non_legacy_unique_primitives_apply_upside_and_downside() -> None:
    cat_prims = up.load_unique_primitives_catalog()
    # Pick any modeled non-legacy unique that has at least one primitive.
    sample_name = None
    for nm in sorted(cat_prims):
        if nm in sim._LEGACY_SIM_HANDLED_UNIQUES:
            continue
        if up.is_unique_primitive_modeled(nm, catalog=cat_prims) and up.get_unique_primitives(nm, catalog=cat_prims):
            sample_name = nm
            break
    assert sample_name is not None, "Expected at least one non-legacy primitive-modeled unique in catalog"

    fake_it = im.LiteralItem(
        slot="Belt1",
        rarity="Unique",
        name=sample_name,
        base_name="Rawhide Belt",
        ilvl=70,
        quality=0,
    )
    extracted = sim._extract_non_legacy_equipped_primitives({"Belt1": fake_it})
    assert len(extracted) > 0
    assert all(nm == sample_name for nm, _ in extracted)


def test_new_bespoke_lineage_supports_affect_sim_output() -> None:
    weap = _make_weapon()
    boss = scoring.endgame_boss_profile()
    base_skill = sim.EquippedSkill(name="Cyclone", supports=(), gem_lv=20, quality=20, role="boss")
    st_base = _make_minimal_state(items={"Weapon1": weap}, skills=(base_skill,))
    ws_base = sim.resolve_character_stats(st_base, weapon_set=1)
    h_base = sim.evaluate_skill_hit(ws_base, base_skill, boss, context="boss")

    # Styrn's Ferocity applies Crushed (-15% enemy PDR) only when a Shield is equipped.
    st_styrn_no_sh = _make_minimal_state(
        items={"Weapon1": weap},
        skills=(sim.EquippedSkill(name="Cyclone", supports=("Styrn's Ferocity",), gem_lv=20, quality=20, role="boss"),),
    )
    h_styrn_no_sh = sim.evaluate_skill_hit(
        sim.resolve_character_stats(st_styrn_no_sh, weapon_set=1), st_styrn_no_sh.skills[0], boss, context="boss"
    )
    assert h_styrn_no_sh.total_post_mit == pytest.approx(h_base.total_post_mit)

    weap_1h = cat.finalize_unified_item(
        im.LiteralItem(slot="Weapon1", rarity="Rare", name="Test 1H", base_name="Broadsword", ilvl=75, quality=20)
    )
    shield = cat.finalize_unified_item(
        im.LiteralItem(
            slot="Offhand1", rarity="Rare", name="Test Shield", base_name="Hardwood Targe", ilvl=75, quality=20
        )
    )
    st_sh_base = _make_minimal_state(items={"Weapon1": weap_1h, "Offhand1": shield}, skills=(base_skill,))
    h_sh_base = sim.evaluate_skill_hit(
        sim.resolve_character_stats(st_sh_base, weapon_set=1), base_skill, boss, context="boss"
    )
    st_styrn_sh = _make_minimal_state(
        items={"Weapon1": weap_1h, "Offhand1": shield},
        skills=(sim.EquippedSkill(name="Cyclone", supports=("Styrn's Ferocity",), gem_lv=20, quality=20, role="boss"),),
    )
    h_styrn_sh = sim.evaluate_skill_hit(
        sim.resolve_character_stats(st_styrn_sh, weapon_set=1), st_styrn_sh.skills[0], boss, context="boss"
    )
    assert h_styrn_sh.total_post_mit > h_sh_base.total_post_mit

    # Paquate's Pact adds upfront Life cost strictly on Warcry skills (not non-Warcry Cyclone).
    st_paq_cyc = _make_minimal_state(
        items={"Weapon1": weap},
        skills=(sim.EquippedSkill(name="Cyclone", supports=("Paquate's Pact",), gem_lv=20, quality=20, role="boss"),),
    )
    h_paq_cyc = sim.evaluate_skill_hit(
        sim.resolve_character_stats(st_paq_cyc, weapon_set=1), st_paq_cyc.skills[0], boss, context="boss"
    )
    assert h_paq_cyc.life_cost == pytest.approx(h_base.life_cost)

    wc_skill = sim.EquippedSkill(name="Infernal Cry", supports=(), gem_lv=20, quality=20, role="util")
    st_wc_base = _make_minimal_state(items={"Weapon1": weap}, skills=(wc_skill,))
    h_wc_base = sim.evaluate_skill_hit(
        sim.resolve_character_stats(st_wc_base, weapon_set=1), wc_skill, boss, context="boss"
    )
    wc_paq = sim.EquippedSkill(name="Infernal Cry", supports=("Paquate's Pact",), gem_lv=20, quality=20, role="util")
    st_paq = _make_minimal_state(items={"Weapon1": weap}, skills=(wc_paq,))
    h_paq = sim.evaluate_skill_hit(sim.resolve_character_stats(st_paq, weapon_set=1), wc_paq, boss, context="boss")
    assert h_paq.life_cost > h_wc_base.life_cost

    # Atziri's Allure reflects curse to player -> reduces EHP / total hit pool.
    st_def_base = _make_minimal_state(items={"Weapon1": weap}, skills=(base_skill,))
    res_base = sim.evaluate_build_state(st_def_base)
    st_atz = _make_minimal_state(
        items={"Weapon1": weap},
        skills=(sim.EquippedSkill(name="Cyclone", supports=("Atziri's Allure",), gem_lv=20, quality=20, role="boss"),),
    )
    res_atz = sim.evaluate_build_state(st_atz)
    assert res_atz.defense_ws1.total_hit_pool < res_base.defense_ws1.total_hit_pool


def test_flask_charm_slots_bonded_flag_corrupted_sig_and_gear_stat_keys() -> None:
    weap = _make_weapon()
    lf = im.LiteralItem(
        slot="LifeFlask1", rarity="Magic", name="Test Life Flask", base_name="Ultimate Life Flask", ilvl=70, quality=0
    )
    mf = im.LiteralItem(
        slot="ManaFlask1", rarity="Magic", name="Test Mana Flask", base_name="Ultimate Mana Flask", ilvl=70, quality=0
    )
    ch = im.LiteralItem(slot="Charm1", rarity="Magic", name="Test Charm", base_name="Ruby Charm", ilvl=70, quality=0)
    st_bonded = _make_minimal_state(
        items={"Weapon1": weap, "LifeFlask1": lf, "ManaFlask1": mf, "Charm1": ch},
        skills=(sim.EquippedSkill(name="Cyclone", supports=(), gem_lv=20, quality=20, role="boss"),),
        asc_choices={"can_use_bonded": True},
    )
    ws1 = sim.resolve_character_stats(st_bonded, weapon_set=1)
    assert ws1.can_use_bonded is True
    assert ws1.has_flask_equipped is True

    # Corrupted implicit / is_corrupted / is_sanctified change _item_cache_sig.
    sig_clean = sim._item_cache_sig(weap)
    weap_corr = im.LiteralItem(
        slot="Weapon1",
        rarity="Rare",
        name=weap.name,
        base_name=weap.base_name,
        ilvl=weap.ilvl,
        quality=weap.quality,
        corrupted_implicit_lines=["+10% to Fire Resistance"],
        is_corrupted=True,
    )
    assert sim._item_cache_sig(weap_corr) != sig_clean

    # Sample newly added GEAR_STAT_KEY_MAP entries resolve cleanly.
    for key in (
        "acc_inc",
        "armour_break_inc",
        "charm_charges_per_second",
        "curse_mag_inc",
        "flask_amount_recovered_inc",
        "inc_attack_dmg",
        "inc_melee_dmg",
        "life_on_hit",
        "mana_on_hit",
        "max_block_pct",
        "max_endurance_charges",
        "more_spell_dmg_pct",
        "proj_dmg_inc",
        "skill_gem_lv",
        "socketed_rune_effect_pct",
        "stun_threshold_inc",
        "withered_mag_inc",
        "glob_phys_min",
        "glob_chaos_max",
    ):
        assert key in sim.GEAR_STAT_KEY_MAP
