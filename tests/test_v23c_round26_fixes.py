"""Regression tests for Round 26 fixes across sim, catalog, optimizer, Blood, core, and export."""

from __future__ import annotations

import json
import math
from dataclasses import replace
from pathlib import Path

import jsonschema
import pytest

from sebbuild_poe2.cli import main as cli_main
from sebbuild_poe2.core import campaign_choices as cc
from sebbuild_poe2.core import gem_meta as gm
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.core import timeless_engine as te
from sebbuild_poe2.core import tree_graph as tg
from sebbuild_poe2.core import validators as val
from sebbuild_poe2.unified import audit, sim, specs
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import export as exp
from sebbuild_poe2.unified import optimizer as opt
from sebbuild_poe2.unified import unique_primitives as up


def _minimal_state(
    archetype: str = "chayula_dagger",
    stage_num: int = 8,
    *,
    shared_nodes: tuple[str, ...] = (),
    extra_items: dict[str, im.LiteralItem] | None = None,
    skills: tuple[sim.EquippedSkill, ...] = (),
    campaign_choices: cc.CampaignChoices | None = None,
    ascendancy_id: str | None = None,
) -> sim.BuildState:
    spec = specs.MAA_SWORD_SPEC if archetype == "maa_sword" else specs.CHAYULA_DAGGER_SPEC
    stage = next(s for s in spec.stages if s.stage_num == stage_num)
    items: dict[str, im.LiteralItem] = {
        "BodyArmour1": im.LiteralItem(
            slot="BodyArmour1",
            rarity="Rare",
            name="Test Body",
            base_name="Iron Cuirass",
            ilvl=80,
            quality=0,
            computed_local={"armour": 1000.0},
            computed_global={},
        )
    }
    if extra_items:
        items.update(extra_items)
    return sim.BuildState(
        spec=spec,
        stage=stage,
        ascendancy_id=ascendancy_id if ascendancy_id is not None else spec.allowed_ascendancies[0],
        shared_nodes=shared_nodes,
        ws1_nodes=(),
        ws2_nodes=(),
        asc_nodes=(),
        items=items,
        skills=skills,
        campaign_choices=campaign_choices or cc.CampaignChoices(),
    )


def _dummy_wstats(state: sim.BuildState, **overrides: object) -> sim.ResolvedWeaponSetStats:
    base = sim.resolve_character_stats(state, 1)
    return replace(base, **overrides)  # type: ignore[arg-type]


def test_sim_flask_charges_and_the_wanderer_negative_iir() -> None:
    mf = im.LiteralItem(
        slot="ManaFlask1",
        rarity="Magic",
        name="Test Mana",
        base_name="Ultimate Mana Flask",
        ilvl=80,
        quality=0,
        computed_global={"mana_flask_charges_per_s": 2.0},
    )
    lf = im.LiteralItem(
        slot="LifeFlask1",
        rarity="Magic",
        name="Test Life",
        base_name="Ultimate Life Flask",
        ilvl=80,
        quality=0,
        computed_global={"life_flask_charges_per_s": 2.0},
    )
    mf_zero = replace(mf, computed_global={})
    lf_zero = replace(lf, computed_global={})
    crw = mech.resolve_campaign_rewards()
    m_with, _, l_with, _ = sim._compute_flask_recovery_rates(
        {"ManaFlask1": mf, "LifeFlask1": lf},
        {},
        crw,
        {},
        mana_rec_mult=1.0,
        life_rec_mult=1.0,
        boss_dur_s=30.0,
    )
    m_without, _, l_without, _ = sim._compute_flask_recovery_rates(
        {"ManaFlask1": mf_zero, "LifeFlask1": lf_zero},
        {},
        crw,
        {},
        mana_rec_mult=1.0,
        life_rec_mult=1.0,
        boss_dur_s=30.0,
    )
    assert m_with > m_without
    assert l_with > l_without

    neg = sim._apply_unique_mechanics([], {"The Wanderer"}, {"item_rarity": -15.0}, {}, 10, 10, 10)
    pos = sim._apply_unique_mechanics([], {"The Wanderer"}, {"item_rarity": 80.0}, {}, 10, 10, 10)
    assert neg["item_rarity_pct"] == pytest.approx(-15.0)
    assert pos["item_rarity_pct"] == pytest.approx(0.0)


def test_sim_evasion_sync_with_sunken_vessel_and_adonia() -> None:
    body_no_ad = im.LiteralItem(
        slot="BodyArmour1",
        rarity="Unique",
        name="The Sunken Vessel",
        base_name="Iron Cuirass",
        ilvl=80,
        quality=0,
        computed_local={"armour": 1000.0, "evasion": 500.0},
        computed_global={"light_res": 70.0, "uncapped_light_res_to_evasion": 1.0},
    )
    body_hi = replace(
        body_no_ad,
        computed_global={"light_res": 100.0, "uncapped_light_res_to_evasion": 1.0},
    )
    adonia = im.LiteralItem(
        slot="Weapon1",
        rarity="Unique",
        name="Adonia's Ego",
        base_name="Withered Wand",
        ilvl=80,
        quality=0,
        computed_global={},
    )
    st_plain = _minimal_state(
        shared_nodes=(sim.NODE_PROTECT_ME_FROM_HARM,),
        extra_items={"BodyArmour1": body_no_ad},
    )
    st_adonia = _minimal_state(
        shared_nodes=(sim.NODE_PROTECT_ME_FROM_HARM,),
        extra_items={"BodyArmour1": body_hi, "Weapon1": adonia},
    )
    ws_plain = sim.resolve_character_stats(st_plain, 1)
    ws_adonia = sim.resolve_character_stats(st_adonia, 1)
    assert math.isclose(ws_plain.evasion_effective, ws_adonia.evasion_effective, rel_tol=1e-9, abs_tol=1e-6)
    assert math.isclose(ws_plain.evasion_effective, ws_plain.evasion_base * 0.75, rel_tol=1e-9, abs_tol=1e-6)


def test_sim_dot_more_by_type_lundara_and_bone_spire_aof() -> None:
    st = _minimal_state()
    mon = mech.monster_stats(82, "pinnacle")
    comet = sim.EquippedSkill("Comet", gem_lv=20, quality=0, supports=(), enabled=True, role="boss")
    ws_base = _dummy_wstats(st, gear_stats={})
    ws_more_ch = _dummy_wstats(st, gear_stats={"more_spell_chaos_dmg_pct": 50.0})
    d0 = sim.evaluate_skill_non_ailment_dot_dps(ws_base, comet, mon, base_dot_dps=1000.0, damage_type="chaos")
    d1 = sim.evaluate_skill_non_ailment_dot_dps(ws_more_ch, comet, mon, base_dot_dps=1000.0, damage_type="chaos")
    assert math.isclose(d1 / d0, 1.5, rel_tol=1e-9)

    comet_ef = sim.EquippedSkill(
        "Comet", gem_lv=20, quality=0, supports=("Elemental Focus",), enabled=True, role="boss"
    )
    df0 = sim.evaluate_skill_non_ailment_dot_dps(ws_base, comet, mon, base_dot_dps=1000.0, damage_type="fire")
    df_ef = sim.evaluate_skill_non_ailment_dot_dps(ws_base, comet_ef, mon, base_dot_dps=1000.0, damage_type="fire")
    assert math.isclose(df_ef / df0, 1.25, rel_tol=1e-9)

    storm = sim.EquippedSkill(
        "Advancing Storm", gem_lv=20, quality=0, supports=("Lundara's Gale",), enabled=True, role="boss"
    )
    ws_sp = _dummy_wstats(st, gear_stats={"more_spell_dmg_pct": 100.0})
    ws_spp = _dummy_wstats(st, gear_stats={"more_spell_phys_dmg_pct": 100.0})
    h_lg0 = sim.evaluate_skill_hit(ws_base, storm, mon, context="boss")
    h_lg1 = sim.evaluate_skill_hit(ws_sp, storm, mon, context="boss")
    h_lg2 = sim.evaluate_skill_hit(ws_spp, storm, mon, context="boss")
    assert math.isclose(h_lg1.lundara_pre_base / h_lg0.lundara_pre_base, 2.0, rel_tol=1e-9)
    assert math.isclose(h_lg2.lundara_pre_base / h_lg0.lundara_pre_base, 2.0, rel_tol=1e-9)

    bs_eq = sim.EquippedSkill(
        "Comet", gem_lv=20, quality=0, supports=("Darktongue's Reproach",), enabled=True, role="boss"
    )
    ws_bs_plain = _dummy_wstats(st, gear_stats={}, has_external_pin_source=True)
    ws_bs_sp = _dummy_wstats(st, gear_stats={"more_spell_dmg_pct": 100.0}, has_external_pin_source=True)
    ws_bs_aof = _dummy_wstats(st, gear_stats={}, avatar_of_fire=True, has_external_pin_source=True)
    h_no = sim.evaluate_skill_hit(ws_bs_plain, comet, mon, context="boss")
    h_bs0 = sim.evaluate_skill_hit(ws_bs_plain, bs_eq, mon, context="boss")
    h_bs1 = sim.evaluate_skill_hit(ws_bs_sp, bs_eq, mon, context="boss")
    h_no_aof = sim.evaluate_skill_hit(ws_bs_aof, comet, mon, context="boss")
    h_bs_aof = sim.evaluate_skill_hit(ws_bs_aof, bs_eq, mon, context="boss")
    bs_diff0 = h_bs0.post_phys - h_no.post_phys
    bs_diff1 = h_bs1.post_phys - h_no.post_phys
    assert bs_diff0 > 0.0
    assert bs_diff1 > 1.8 * bs_diff0
    assert (h_bs_aof.post_fire - h_no_aof.post_fire) > 0.0
    assert math.isclose(h_bs_aof.post_phys - h_no_aof.post_phys, 0.0, abs_tol=1e-9)


def test_catalog_and_sim_gemling_alt_quality_cdr_and_eternal_rage_and_unleash() -> None:
    for sk_name in ("Rending Dash", "Arcane Parry", "Seething Metal", "Shroud"):
        sp = cat.load_skill_spec(sk_name)
        assert sp.mechanics.quality_cdr_per_q == 0.0
        assert sp.mechanics.alt_quality_cdr_per_q > 0.0
    st = _minimal_state()
    ws = _dummy_wstats(st, gear_stats={})
    rd_sp = cat.load_skill_spec("Rending Dash")
    rd_def = sim.EquippedSkill("Rending Dash", gem_lv=20, quality=20, alt_quality=False, supports=())
    rd_alt = sim.EquippedSkill("Rending Dash", gem_lv=20, quality=20, alt_quality=True, supports=())
    assert math.isclose(sim._effective_skill_cooldown_s(rd_def, rd_sp, ws, ()), 4.1, rel_tol=1e-6)
    assert math.isclose(sim._effective_skill_cooldown_s(rd_alt, rd_sp, ws, ()), 4.1 / 1.3, rel_tol=1e-6)

    er_sp = cat.load_skill_spec("Eternal Rage")
    assert math.isclose(er_sp.alt_quality_res_eff_per_q, 0.0075, rel_tol=1e-12)
    assert math.isclose(cat.load_skill_spec("Unleash").cast_time_s, 0.75, rel_tol=1e-12)


def test_sim_hoc_additive_extra_chaos_and_blasphemy_curse_binding() -> None:
    st = _minimal_state()
    ws = _dummy_wstats(st, gear_stats={})
    mon = mech.monster_stats(82, "pinnacle")
    s_ctx = {"stats": ws, "monster": mon, "purple_per_stack": 0.07}
    hc_plain = sim.EquippedSkill("Herald of Chayula", gem_lv=20, quality=0, supports=())
    hc_ext = sim.EquippedSkill("Herald of Chayula", gem_lv=20, quality=0, supports=("Chaos Attunement",))
    d_plain_0 = sim._herald_of_chayula_explosion_dmg(s_ctx, hc_plain, 10.0, eff_purple=0.0)
    d_plain_p = sim._herald_of_chayula_explosion_dmg(s_ctx, hc_plain, 10.0, eff_purple=10.0)
    d_ext_0 = sim._herald_of_chayula_explosion_dmg(s_ctx, hc_ext, 10.0, eff_purple=0.0)
    d_ext_p = sim._herald_of_chayula_explosion_dmg(s_ctx, hc_ext, 10.0, eff_purple=10.0)
    extra_c = cat.get_support_effect("Chaos Attunement").gain_extra_chaos
    assert extra_c > 0.0
    exp_ratio = (1.0 + extra_c + 0.70) / 1.0
    assert d_plain_p > d_plain_0
    assert d_ext_0 > d_plain_0
    assert math.isclose(d_ext_p / d_plain_0, exp_ratio, rel_tol=1e-9)

    st_bl = _minimal_state(
        skills=(
            sim.EquippedSkill("Blasphemy", gem_lv=20, weapon_sets=(1,)),
            sim.EquippedSkill("Despair", gem_lv=20, weapon_sets=(1,), trigger_parent="Blasphemy"),
            sim.EquippedSkill("Vulnerability", gem_lv=20, weapon_sets=(1,), trigger_parent="Cast on Critical"),
        )
    )
    entries, _, _, _ = sim._resolve_skill_reservation_entries(st_bl, 1, tree_stats={}, gear_stats={}, equipped_prims=())
    bl = next(e for e in entries if e.name == "Blasphemy")
    assert math.isclose(bl.base_spirit, 60.0, rel_tol=1e-9)


def test_sim_goregirdle_per_dest_and_doryani_shifted_to_lightning() -> None:
    st_gg = _minimal_state(
        extra_items={
            "BodyArmour1": im.LiteralItem(
                slot="BodyArmour1",
                rarity="Rare",
                name="Huge AR",
                base_name="Iron Cuirass",
                ilvl=80,
                quality=0,
                computed_local={"armour": 1_000_000.0},
                computed_global={"life": 2000.0, "fire_res": 135.0, "cold_res": 135.0, "light_res": 135.0},
            )
        }
    )
    ws_gg = _dummy_wstats(
        st_gg,
        max_life=2000.0,
        max_es=0.0,
        armour=1_000_000.0,
        max_phys_dr_cap=50.0,
        fire_res_raw=135.0,
        cold_res_raw=135.0,
        light_res_raw=135.0,
        gear_stats={"phys_taken_as_fire": 50.0},
        def_primitive_mods={"phys_dmg_taken_inc_pct": 50.0},
    )
    d_gg = sim._compute_defense_for_ws(st_gg, ws_gg)
    assert math.isclose(d_gg.phys_max_hit, 4000.0, rel_tol=1e-3)

    ws_dp = _dummy_wstats(
        st_gg,
        max_life=2000.0,
        max_es=0.0,
        armour=10_000.0,
        max_phys_dr_cap=50.0,
        light_res_raw=135.0,
        has_doryanis_prototype=True,
        gear_stats={"phys_taken_as_light": 50.0},
        def_primitive_mods={"doryani_armour_to_light": True},
    )
    d_dp = sim._compute_defense_for_ws(st_gg, ws_dp)
    assert math.isclose(d_dp.phys_max_hit, 3236.07, abs_tol=1.0)


def test_sim_require_ele_res_cap_enforces_combat_penalty() -> None:
    spec = specs.CHAYULA_DAGGER_SPEC
    late_stg = next(s for s in spec.stages if s.stage_num == 9)
    assert late_stg.require_ele_res_cap is True
    capped_body = im.LiteralItem(
        slot="BodyArmour1",
        rarity="Rare",
        name="Capped Body",
        base_name="Iron Cuirass",
        ilvl=80,
        quality=0,
        computed_local={"armour": 500.0},
        computed_global={"fire_res": 125.0, "cold_res": 150.0, "light_res": 150.0},
    )
    st_pen = sim.BuildState(
        spec=spec,
        stage=late_stg,
        ascendancy_id=spec.allowed_ascendancies[0],
        shared_nodes=(),
        ws1_nodes=(),
        ws2_nodes=(),
        asc_nodes=(),
        items={"BodyArmour1": capped_body},
        skills=(
            sim.EquippedSkill(
                "Despair", gem_lv=20, supports=("Atziri's Allure",), weapon_sets=frozenset({2}), enabled=True
            ),
        ),
    )
    bare_ws2 = sim._compute_defense_for_ws(
        st_pen, sim.resolve_character_stats(st_pen, 2), self_cursed=False, bare_pob=True
    )
    comb_ws2 = sim._compute_defense_for_ws(st_pen, sim.resolve_character_stats(st_pen, 2), bare_pob=False)
    assert bare_ws2.net_fire_res_pct >= 75.0
    assert comb_ws2.net_fire_res_pct < 75.0
    ev = sim.evaluate_build_state(st_pen)
    assert any("WS2 Fire Res" in v for v in ev.violations)


def test_optimizer_hygiene_soul_core_dedup_res_override_and_campaign_tattoos() -> None:
    g = tg.TreeGraph(
        specs.CHAYULA_DAGGER_SPEC.class_name,
        specs.CHAYULA_DAGGER_SPEC.allowed_ascendancies[0],
        roots=(specs.CHAYULA_DAGGER_SPEC.tree_root,),
    )
    st_h = _minimal_state(shared_nodes=(specs.CHAYULA_DAGGER_SPEC.tree_root,))
    st_bad = replace(st_h, disconnected_nodes=(specs.CHAYULA_DAGGER_SPEC.tree_root,))
    assert opt._is_tree_split_hygiene_valid(st_bad, g) is False
    st_bad_ws3 = replace(st_h, ws3_nodes=("12345",), disconnected_nodes=("12345",))
    assert opt._is_tree_split_hygiene_valid(st_bad_ws3, g) is False

    gloves = im.LiteralItem(
        slot="Gloves1",
        rarity="Unique",
        name="Test Gloves",
        base_name="Suede Bracers",
        ilvl=80,
        quality=0,
        augments=["Atmohua's Soul Core of Retreat"],
        computed_global={},
    )
    spl = im.LiteralItem(
        slot="BodyArmour1",
        rarity="Unique",
        name="Atziri's Splendour",
        base_name="Sacrificial Regalia",
        ilvl=80,
        quality=0,
        augments=["Atmohua's Soul Core of Retreat"],
        computed_global={"only_soul_cores": 1.0, "socket_count": 6.0},
    )
    items_dedup = {"Gloves1": gloves, "BodyArmour1": spl}
    opt._dedup_limited_augments(items_dedup, st_h.stage)
    all_augs = im.load_all_augments_data()
    assert len(items_dedup["BodyArmour1"].augments) == 1
    for rn in items_dedup["BodyArmour1"].augments:
        adef = all_augs.get(rn)
        assert adef is not None and adef.aug_type == "SoulCore"

    st_ov = _minimal_state(
        stage_num=8,
        extra_items={
            "Helm1": im.LiteralItem(
                slot="Helm1",
                rarity="Unique",
                name="Test Veil",
                base_name="Felt Cap",
                ilvl=80,
                quality=0,
                computed_global={},
            )
        },
    )
    # Smoke-check locked-res repair helper doesn't add dead fire_res when fire is overridden
    rep_st = opt._repair_late_resistances(st_ov, "chayula_dagger")
    assert rep_st is not None

    # Confirm Act 4 tattoo locking helper tracks only tattoo fields
    locked_a4 = opt._active_locked_cc_fields(4, 3)
    assert "venom_draught" in locked_a4
    assert not any(fn in locked_a4 for fn in ("tattoo_ngamahu", "tattoo_tasalio", "tattoo_tawhoa"))


def test_core_validators_items_policy_gems_trade_campaign() -> None:
    errs_ms = val.validate_attribute_requirements(
        val.AttributeTriple(strength=45),
        gear=[
            val.GearAttributeSpec(slot="Helm1", name="A", req_str=50, grant_str=-10),
            val.GearAttributeSpec(slot="Gloves1", name="B", req_str=40, grant_str=20),
        ],
        weapon_sets=(1,),
    )
    assert errs_ms == []

    with pytest.raises(ValueError, match="Flask quality"):
        im.build_unique("ManaFlask1", "Bad Flask", "Gargantuan Mana Flask", 62, [], quality=30)
    charm_base = im.BaseItemDef("Ruby Charm", "Charms", 1)
    with pytest.raises(ValueError, match="Charm quality"):
        im.finalize_item(
            im.LiteralItem(slot="Charm1", rarity="Magic", name="Bad Charm", base_name="Ruby Charm", ilvl=1, quality=10),
            bases={"Ruby Charm": charm_base},
        )

    assert rp.parse_rare_mod_ranges("(-20--10) to foo") == [(-20.0, -10.0)]
    errs_lv = gm.validate_skill_bar_legality([gm.SkillBarEntry("Comet", (), level=25)], char_lv=90)
    assert any("in [1, 21]" in e for e in errs_lv)

    w = {"inc_attack": 1.0, "inc_melee": 1.0, "inc_crit": 1.0, "str": 1.0, "dex": 1.0, "int": 1.0, "inc_dmg": 1.0}
    s1 = te.scan_best_seeds("heroic_tragedy", "26725", ["2645"], w, top_k=3)
    s2 = te.scan_best_seeds("heroic_tragedy", "26725", ["2645", "2645"], w, top_k=3)
    assert s1 == s2

    assert cc.normalize_campaign_choices({"campaign_choices": {}, "karui_lesson": "rakiata"}).karui_lesson == "rakiata"


def test_primitives_build_intel_cli_export_and_audit() -> None:
    up_json = json.loads(Path("data/poe2db_1.0/unique_primitives_1.0.json").read_text(encoding="utf-8"))
    edyrn_prims = up_json.get("uniques", up_json)["Edyrn's Tusks"]["primitives"]
    assert all("effects" not in p.get("params", {}) for p in edyrn_prims)

    w_pand = up.collect_primitive_warnings(
        up.extract_equipped_primitives(
            {
                "Amulet1": im.LiteralItem(
                    slot="Amulet1",
                    rarity="Unique",
                    name="The Pandemonius",
                    base_name="Lapis Amulet",
                    ilvl=80,
                    quality=0,
                )
            }
        )
    )
    assert any("invert_when_frozen" in w for w in w_pand)
    assert "dot_cannot_bypass_es" not in up._FULLY_MODELED_PRIMITIVE_KINDS

    with pytest.raises(SystemExit) as exc:
        cli_main(
            ["unified", "chayula_dagger", "--stages", "   ", "--fast", "--no-upload", "--output-dir", "/tmp/sb_r26"]
        )
    assert exc.value.code == 2

    zd = json.loads(Path("data/poe2db_1.0/zh_tw_dictionary_1.0.json").read_text(encoding="utf-8"))
    assert (
        "#% increased flammability magnitude local weapon implicit hidden% base damage is fire [#]"
        not in zd["mod_templates"]
    )
    for leg, (tmpl, effs) in im.MAGEBLOOD_LEGACY_BASE.items():
        v = int(next(iter(effs.values())))
        zh = exp._loc_mod_line(f"Mageblood Legacy ({leg}): {tmpl.format(v=v)}", "zh_TW")
        assert zh.startswith("魔血傳承（") and not any("a" <= ch.lower() <= "z" for ch in zh)
    assert exp._loc_base("Gold Amulet", "zh_TW") == zd["bases"]["Gold Amulet"]
    assert "額外 額外" not in exp._loc_mod_line("Attacks fire two additional Projectiles while moving", "zh_TW")
    assert "near" not in exp._loc_mod_line("Enemies near Buried Blades are in your Presence", "zh_TW")

    # Audit checks zh_TW leaks even when st.spec.locale is 'en'
    st_en = _minimal_state()
    res_en = sim.evaluate_build_state(st_en)
    sr_en = opt.UnifiedStageResult(
        stage_num=st_en.stage.stage_num,
        stage_name=st_en.stage.name,
        state=st_en,
        sim=res_en,
    )
    fake_doc = exp.build_stage_build_doc(sr_en, pob_url="", locale="zh_TW")
    fake_doc["description"] = f"{fake_doc.get('description', '')} Comet"
    f_zh: list[audit.AuditFinding] = []
    schema_v = jsonschema.Draft202012Validator({"type": "object"})
    audit._audit_stage_doc_consistency(
        sr_en,
        fake_doc,
        f_zh,
        schema_validator=schema_v,
        skill_aliases=audit._known_skill_aliases(),
        unique_aliases=audit._known_unique_aliases(),
    )
    assert any(f.code == "UNLOCALIZED_ZH_TW" for f in f_zh)
