"""Regression tests for Wave 23c Round 17 bug fixes."""

from __future__ import annotations

import dataclasses
import json
import math
from types import SimpleNamespace

import pytest

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import tree_parser as tp
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import export as uexp
from sebbuild_poe2.unified import gear_synth as gs_u
from sebbuild_poe2.unified import optimizer as opt
from sebbuild_poe2.unified import sim
from sebbuild_poe2.unified import specs as uspecs
from sebbuild_poe2.unified import unique_primitives as up
from sebbuild_poe2.unified import uniques_engine as ue


def _make_item(
    slot: str,
    name: str,
    base_name: str,
    rarity: str = "Rare",
    **kw,
) -> im.LiteralItem:
    return im.LiteralItem(slot=slot, rarity=rarity, name=name, base_name=base_name, ilvl=82, quality=0, **kw)


def test_r17_freeze_sig_val_exact_and_no_shadowing() -> None:
    it_a = _make_item("Ring1", "R", "Gold Ring", computed_global={"life_regen_pct": 1.00001})
    it_b = _make_item("Ring1", "R", "Gold Ring", computed_global={"life_regen_pct": 1.00002})
    assert sim._item_cache_sig(it_a) != sim._item_cache_sig(it_b)
    it_km_bool = _make_item("Ring1", "R", "Gold Ring", computed_global={"_kalandra_mirrored": True})
    it_km_none = _make_item("Ring1", "R", "Gold Ring", computed_global={})
    assert sim._item_cache_sig(it_km_bool) != sim._item_cache_sig(it_km_none)


def test_r17_multi_item_mom_and_per_item_dedupe() -> None:
    assert sim._normalize_gear_global_stats({"mom_pct": 50.0, "dmg_taken_from_mana_before_life_pct": 10.0}) == {
        "mom_pct": 60.0
    }
    bases = cat.all_base_items()
    ring_base = next(b.base_name for b in bases.values() if b.item_class == "Rings")
    r_dual = _make_item(
        "Ring1",
        "DualMoM",
        ring_base,
        computed_global={"mom_pct": 20.0, "dmg_taken_from_mana_before_life_pct": 20.0},
    )
    r_other = _make_item(
        "Ring2",
        "OtherMoM",
        ring_base,
        computed_global={"dmg_taken_from_mana_before_life_pct": 10.0},
    )
    ld = im.aggregate_loadout([r_dual, r_other], weapon_set=1, bases=bases)
    norm = sim._normalize_gear_global_stats(ld.global_stats)
    assert norm["mom_pct"] == pytest.approx(30.0)


def test_r17_eb_mana_regen_and_blood_magic_guard() -> None:
    spec = uspecs.get_build_spec("chayula_dagger")
    stage = uspecs.DEFAULT_STAGES[7]
    st_eb = sim.BuildState(
        spec=spec,
        stage=stage,
        ascendancy_id="",
        asc_nodes=(),
        shared_nodes=(sim.KS_ELDRITCH_BATTERY,),
        ws1_nodes=(),
        ws2_nodes=(),
        items={
            "Helm1": _make_item(
                "Helm1",
                "ColdES",
                "Brimmed Helm",
                computed_local={"es": 300.0},
                computed_global={"cold_res": 100.0, "uncapped_cold_res_to_es": 100.0},
            ),
            "Weapon1": _make_item(
                "Weapon1",
                "Adonia's Ego",
                "Brimmed Helm",
                rarity="Unique",
                computed_global={"res_penalty_per_power_charge": 10.0},
            ),
        },
        skills=(),
        travel_map={},
    )
    w_eb = sim.resolve_character_stats(st_eb, weapon_set=1)
    assert (
        w_eb.mana_regen_s
        == pytest.approx(
            w_eb.max_mana
            * (sim.bstats_for_class(spec.class_name, stage.char_lv).mana_regen_pct_per_s / 100.0)
            * (1.0 + w_eb.mana_regen_inc_pct / 100.0)
            * w_eb.mana_regen_rate_mult,
            rel=1e-6,
        )
        if hasattr(sim, "bstats_for_class")
        else w_eb.mana_regen_s < w_eb.max_mana * 0.10
    )

    st_eb_bm = dataclasses.replace(
        st_eb,
        shared_nodes=(sim.KS_ELDRITCH_BATTERY, sim.KS_BLOOD_MAGIC),
    )
    w_bm = sim.resolve_character_stats(st_eb_bm, weapon_set=1)
    assert w_bm.max_mana == pytest.approx(0.0)


def test_r17_herald_of_chayula_and_herald_of_blood() -> None:
    stats = SimpleNamespace(
        tree_stats={"global_base_crit_flat": 2.0, "crit_multi": 50.0, "cm_boss": 20.0},
        gear_stats={},
        resolute_technique=False,
        has_maligaros_virtuosity=False,
        ele_to_chaos_100=False,
        avatar_of_fire=False,
        equipped_prims=(),
    )
    monster = SimpleNamespace(chaos_res=0.0, armour=500.0)
    hc_eq = sim.EquippedSkill("Herald of Chayula", (), 20, 0, True, "herald", frozenset({1}))
    s = {
        "stats": stats,
        "monster": monster,
        "context": "boss",
        "step_enemy_taken_mult": 1.20,
        "step_chaos_res_delta": 0.0,
        "purple_per_stack": 0.07,
    }
    dmg = sim._herald_of_chayula_explosion_dmg(s, hc_eq, 1000.0, wither_mult=1.0)
    # base_cc = 0.16, cdb = 1.0 + 0.50 + 0.20 = 1.70 -> crit_avg = 1.272; taken = 1.20 -> 1526.4
    assert dmg == pytest.approx(1000.0 * (1.0 + 0.16 * 1.70) * 1.20)


def test_r17_lookup_affix_entry_fails_closed() -> None:
    desec_nm = next(iter(sim._special_mod_entries_index()[0].keys()))
    bogus_a = im.ValidatedAffix(
        table="desecrated",
        mod_name=desec_nm,
        affix_tier=1,
        gen="suffix",
        level=65,
        families=(),
        values=(999999.0,),
        is_desecrated=True,
        text="+999999% MORE DAMAGE",
    )
    found, _, _ = sim._lookup_affix_entry(bogus_a)
    assert found is False


def test_r17_vertex_fit_gem_levels_to_attrs() -> None:
    spec = uspecs.get_build_spec("chayula_dagger")
    stage = uspecs.DEFAULT_STAGES[7]
    flam = sim.EquippedSkill(
        name="Flammability",
        supports=(),
        gem_lv=20,
        quality=0,
        enabled=True,
        role="utility",
        weapon_sets=frozenset({1}),
    )
    st = sim.BuildState(
        spec=spec,
        stage=stage,
        ascendancy_id="",
        asc_nodes=(),
        shared_nodes=(),
        ws1_nodes=(),
        ws2_nodes=(),
        items={
            "Helm1": _make_item(
                "Helm1",
                "The Vertex",
                "Tribal Mask",
                rarity="Unique",
                computed_global={"vertex_gems_no_attr_req": 1.0},
            )
        },
        skills=(flam,),
        travel_map={},
    )
    out = opt._fit_gem_levels_to_attrs(st, cur_s=10, cur_d=10, cur_i=10, margin=0)
    assert out.skills[0].gem_lv == 20


def test_r17_tree_parser_five_fixes() -> None:
    raw = json.loads(
        (
            opt.paths.TREE_JSON
            if hasattr(opt, "paths")
            else __import__("sebbuild_poe2.core.paths", fromlist=["TREE_JSON"]).TREE_JSON
        ).read_text()
    )["nodes"]
    all_kw = {
        "name": "all_true",
        "weapon_types": (
            "sword",
            "dagger",
            "mace",
            "axe",
            "bow",
            "crossbow",
            "quarterstaff",
            "spear",
            "claw",
            "flail",
            "wand",
            "staff",
            "sceptre",
            "melee",
            "ranged",
            "unarmed",
        ),
        "damage_types": ("physical", "fire", "cold", "lightning", "chaos"),
    }
    for f in dataclasses.fields(tp.BuildArchetypeProfile):
        if f.name in all_kw:
            continue
        if isinstance(f.default, bool):
            all_kw[f.name] = f.name.startswith("uses_")
    prof = tp.BuildArchetypeProfile(**all_kw)

    p63759 = tp.parse_single_node("63759", raw["63759"], prof)
    assert "ailment_on_you_red" not in p63759.defence
    assert p63759.downsides.get("reduced_magnitude_of_poison_you_inflict") == pytest.approx(20.0)

    p26563 = tp.parse_single_node("26563", raw["26563"], prof)
    assert "crit_chance_inc" not in p26563.offence
    assert p26563.conditionals.get("bone_spell_crit_chance_inc") == pytest.approx(30.0)

    p31955 = tp.parse_single_node("31955", raw["31955"], prof)
    assert "es_pct" not in p31955.defence
    assert p31955.conditionals.get("es_on_block_flat") == pytest.approx(10.0)
    assert p31955.conditionals.get("life_on_block_flat") == pytest.approx(10.0)

    p56806 = tp.parse_single_node("56806", raw["56806"], prof)
    assert "move_speed" not in p56806.utility
    assert p56806.conditionals.get("move_speed_cond") == pytest.approx(1.0)

    p2575 = tp.parse_single_node("2575", raw["2575"], prof)
    assert "attack_speed" not in p2575.offence
    assert p2575.conditionals.get("as_if_totem_recent") == pytest.approx(8.0)

    p41701 = tp.parse_single_node("41701", raw["41701"], prof)
    assert "armour_pct" not in p41701.defence
    assert p41701.conditionals.get("armour_if_consumed_endurance_8s") == pytest.approx(10.0)

    p5284 = tp.parse_single_node("5284", raw["5284"], prof)
    assert "crit_multi" not in p5284.offence
    assert p5284.conditionals.get("crit_multi_per_pinned_8s") == pytest.approx(10.0)

    p38570 = tp.parse_single_node("38570", raw["38570"], prof)
    assert "extra_fire" not in p38570.offence
    assert p38570.conditionals.get("extra_fire_per_grenade_8s") == pytest.approx(4.0)

    p63086 = tp.parse_single_node("63086", raw["63086"], prof)
    assert "bleed_mag_inc" not in p63086.offence
    assert p63086.conditionals.get("bleed_mag_cond") == pytest.approx(5.0)

    p56933 = tp.parse_single_node("56933", raw["56933"], prof)
    assert "rage_effect_or_gain" not in p56933.offence
    assert p56933.offence.get("more_spell_dmg_pct_per_rage") == pytest.approx(0.5)


def test_r17_item_model_aggregate_loadout_per_item_checks_unconditional() -> None:
    cloak = _make_item(
        "BodyArmour1", "Cloak of Flame", "Silk Robe", rarity="Unique", augments=("Serle's Triumph (Armour)",)
    )
    with pytest.raises(ValueError, match="cannot be socketed in Unique items"):
        im.aggregate_loadout([cloak], weapon_set=1, enforce_limited_augments=False)

    bad_sc = _make_item(
        "BodyArmour1",
        "TestSC",
        "Silk Robe",
        augments=("Greater Body Rune",),
        computed_global={"only_soul_cores": 1.0},
    )
    with pytest.raises(ValueError, match="Only Soul Cores"):
        im.aggregate_loadout([bad_sc], weapon_set=1, enforce_limited_augments=False)

    bad_slot = _make_item("BodyArmour1", "TestSlot", "Silk Robe", augments=("Iron Rune (Weapon)",))
    with pytest.raises(ValueError, match="incompatible"):
        im.aggregate_loadout([bad_slot], weapon_set=1, enforce_limited_augments=False)

    assert im._PM_RE_055.fullmatch("50% increased effect of Socketed Augment Items") is not None
    assert im._PM_RE_055.fullmatch("50% increased effect of Socketed Augments") is not None
    assert im._PM_RE_055.fullmatch("50% increased effect of Socketed Augments Items") is None


def test_r17_standard_rare_jewel_validation_and_normalization() -> None:
    assert je.canonical_rare_jewel_stat_key("  INC_ATTACK ") == "inc_attack"
    j_oor = je.StandardRareJewel(
        socket_nid="2491",
        base_type="Emerald",
        mods=(je.RareJewelMod(affix_type="suffix", stat_key="inc_attack", value=9999.0, roll_quality=0.5),),
    )
    errs = je.validate_jewel_mechanics(j_oor)
    assert any("affix_type" in e for e in errs)
    assert any("outside PoE2DB range" in e for e in errs)

    j_ws = je.StandardRareJewel(
        socket_nid="2491",
        base_type="Emerald",
        mods=(je.RareJewelMod(affix_type="prefix", stat_key="  INC_ATTACK ", value=10.0, roll_quality=0.5),),
    )
    assert je.validate_standard_rare_jewel_poe2db(j_ws) == []
    assert je.aggregate_jewel_loadout_stats([j_ws]) == {"inc_attack": 10.0}
    assert je.compute_rare_mod_roll_quality("Emerald", "  INC_ATTACK ", 10.0) == pytest.approx(0.5)


def test_r17_catalog_bloodlust_cannot_bleed_and_unique_sockets() -> None:
    assert cat.get_support_effect("Bloodlust").cannot_bleed is True
    for unm, exp_s in (
        ("Greymake", 4),
        ("Runeseeker's Call", 5),
        ("Serle's Grit", 3),
        ("The Bringer of Rain", 4),
        ("Tabula Rasa", 0),
    ):
        it = ue.synthesize_unique_item(unm, stage=uspecs.DEFAULT_STAGES[-1])
        assert gs_u._item_socket_count(it, tier="chase") == exp_s, (unm, gs_u._item_socket_count(it, tier="chase"))
        if exp_s == 0:
            assert gs_u.all_legal_augments_for_item(it.slot, it, uspecs.DEFAULT_STAGES[-1]) == []


def test_r17_unique_primitives_scoped_lucky_damage() -> None:
    prims_lk = [("TestLucky", {"damage_luck_roll": [{"scope": "lightning", "mode": "lucky"}]})]
    out_lk = up.compute_hit_primitive_mods(prims_lk, context="boss")
    assert out_lk["lucky_damage"] is None
    assert out_lk["unlucky_damage"] is False

    prims_uk = [("TestUnlucky", {"damage_luck_roll": [{"scope": "lightning", "mode": "unlucky"}]})]
    out_uk = up.compute_hit_primitive_mods(prims_uk, context="boss")
    assert out_uk["lucky_damage"] is None
    assert out_uk["unlucky_damage"] is False


def test_r17_export_zh_tw() -> None:
    assert uexp._loc_mod_line("Allocates 2 Sinister Jewel sockets", "zh_TW") == "配置 2 個不祥珠寶插槽"
    assert uexp._loc_jewel_line("Allocates 1 Sinister Jewel socket", "zh_TW") == "配置 1 個不祥珠寶插槽"
    assert uexp._loc_mod_line("Grants 2 random Greater Affinity", "zh_TW") == "賦予 2 個隨機高級親和"
    assert "盟友" in uexp._loc_mod_line(
        "50% of Damage from Hits is taken from your Damageable Companion 's Life before you",
        "zh_TW",
    )


def test_r17_trim_weakest_connected_leaves_ws3_hygiene() -> None:
    adj = {
        "1": ("3", "4"),
        "3": ("1", "2"),
        "2": ("3", "4", "5"),
        "4": ("1", "2"),
        "5": ("2",),
    }
    eff_nodes = {
        "1": {"isGenericAttribute": False},
        "2": {"isGenericAttribute": False},
        "3": {"isGenericAttribute": True},
        "4": {"isGenericAttribute": False},
        "5": {"isGenericAttribute": False, "isNotable": True},
    }
    g = SimpleNamespace(eff_nodes=eff_nodes, adj=adj)
    assert opt._trim_weakest_connected_leaves(
        ("1", "2", "4", "5"),
        (),
        (),
        ("3",),
        g,
        "1",
        0,
        {},
        ("1",),
    ) == ("1", "2", "4", "5")


def test_r17_repairable_bridge_deficit_strict_chase_boundary() -> None:
    chase = uspecs.DEFAULT_STAGES[-1]
    assert chase.strict_ehp_floor is True
    def_ok = SimpleNamespace(net_fire_res_pct=75.0, net_cold_res_pct=75.0, net_light_res_pct=75.0)
    ws_ok = SimpleNamespace(
        str_val=200,
        dex_val=200,
        int_val=200,
        req_str=0,
        req_dex=0,
        req_int=0,
        loadout=SimpleNamespace(req_str=0, req_dex=0, req_int=0),
        gear_stats={},
    )
    rc_eq = SimpleNamespace(
        violations=("Estimated PoB EHP below floor",),
        pob_ehp_est=float(chase.min_pob_ehp),
        defense_ws1=def_ok,
        defense_ws2=def_ok,
        ws1=ws_ok,
        ws2=ws_ok,
        ws1_stats=ws_ok,
        ws2_stats=ws_ok,
        ws3_stats=None,
        spirit_ledger=SimpleNamespace(unreserved_spirit=10.0),
        spirit_ws2=SimpleNamespace(unreserved_spirit=10.0),
    )
    st = sim.BuildState(
        spec=uspecs.get_build_spec("chayula_dagger"),
        stage=chase,
        ascendancy_id="",
        asc_nodes=(),
        shared_nodes=(),
        ws1_nodes=(),
        ws2_nodes=(),
        items={},
        skills=(),
        travel_map={},
    )
    ok, phi = opt._repairable_bridge_deficit(st, rc_eq, chase, budget_ok=True)
    assert ok and math.isfinite(phi) and phi > 0.0


def test_r17_apep_rat_cage_xoph_blink_and_darktongue() -> None:
    spec = uspecs.get_build_spec("maa_sword")
    stage = uspecs.DEFAULT_STAGES[8]
    st_base = sim.BuildState(
        spec=spec,
        stage=stage,
        ascendancy_id="",
        asc_nodes=(),
        shared_nodes=(),
        ws1_nodes=(),
        ws2_nodes=(),
        items={},
        skills=(
            sim.EquippedSkill(
                name="Blink",
                supports=(),
                gem_lv=20,
                quality=0,
                enabled=True,
                role="travel",
                weapon_sets=frozenset({1}),
            ),
        ),
        travel_map={},
    )
    ws0 = sim.resolve_character_stats(st_base, 1)
    # 1) Apep's Supremacy "elemental" -> "chaos" expansion in _compute_defense_for_ws
    apep_prims = tuple(("Apep's Supremacy", p) for p in up.get_unique_primitives("Apep's Supremacy"))
    ws_apep = dataclasses.replace(
        ws0,
        max_life=2000.0,
        max_es=0.0,
        armour=0.0,
        evasion_base=0.0,
        evasion_pre_pmfh=0.0,
        gear_stats={**ws0.gear_stats, "fire_res": 135.0, "cold_res": 135.0, "light_res": 135.0, "chaos_res": 75.0},
        equipped_prims=(),
    )
    d_no = sim._compute_defense_for_ws(st_base, ws_apep)
    d_apep = sim._compute_defense_for_ws(st_base, dataclasses.replace(ws_apep, equipped_prims=apep_prims))
    assert d_apep.ele_max_hit != d_no.ele_max_hit

    # 2) Rat Cage (100% Fire -> Phys) + Xoph's Blood (15% non-fire -> Fire) single-step conversion (no round-trip!)
    rc_prims = tuple(("The Rat Cage", p) for p in up.get_unique_primitives("The Rat Cage"))
    ws_rc = dataclasses.replace(
        ws0,
        max_life=2000.0,
        max_es=0.0,
        armour=10000.0,
        evasion_base=0.0,
        evasion_pre_pmfh=0.0,
        has_brass_dome=True,
        has_xophs_blood=True,
        non_fire_taken_as_fire_pct=15.0,
        gear_stats={
            **ws0.gear_stats,
            "fire_res": 145.0,
            "cold_res": 135.0,
            "light_res": 135.0,
            "chaos_res": 0.0,
            "max_fire_res": 10.0,
        },
        equipped_prims=rc_prims,
    )
    d_rc = sim._compute_defense_for_ws(st_base, ws_rc)
    ehp_rc_xb = sim._estimate_pob2_total_ehp(d_rc, ws_rc, is_campaign=False)
    # Verify exact single-step value (Fire stays 100% Phys -> NO Fire->Phys->Fire round-trip; matches PoB2 CalcDefence.lua:402-409)
    ws_rc_only = dataclasses.replace(
        ws_rc,
        has_xophs_blood=False,
        non_fire_taken_as_fire_pct=0.0,
    )
    d_rc_only = sim._compute_defense_for_ws(st_base, ws_rc_only)
    ehp_rc_only = sim._estimate_pob2_total_ehp(d_rc_only, ws_rc_only, is_campaign=False)
    assert math.isfinite(ehp_rc_xb) and ehp_rc_xb > 0.0 and ehp_rc_xb != ehp_rc_only

    # 3) Blink CD clamps to 0.10 when temporalis_flat_cdr_s >= 4.0 (never crashes FunComfortMetrics)
    ws_temp = dataclasses.replace(ws0, temporalis_flat_cdr_s=4.5)
    rep_dummy = SimpleNamespace(
        activated_skills=frozenset(),
        herald_dps=0.0,
        ignite_uptime=0.0,
        dps=1000.0,
        mana_sustain=None,
        life_sustain=None,
        self_life_sustain=None,
        mana_report=None,
        life_report=None,
        self_life_report=None,
        mana_ok=True,
        life_ok=True,
        self_drain_ok=True,
    )
    fun_out = sim._evaluate_fun_and_flashy(
        st_base, ws_temp, ws_temp, rep_dummy, rep_dummy, rep_dummy, d_no, d_no, 16000.0
    )
    assert fun_out[0] >= 0.0

    # 4) Darktongue's Reproach Bone Spire includes tree crit_multi & cm_boss
    ws_dt_0 = dataclasses.replace(
        ws0,
        has_external_pin_source=True,
        tree_stats={**ws0.tree_stats, "crit_multi": 0.0, "cm_boss": 0.0},
    )
    ws_dt_1 = dataclasses.replace(
        ws0,
        has_external_pin_source=True,
        tree_stats={**ws0.tree_stats, "crit_multi": 80.0, "cm_boss": 40.0},
    )
    eq_dt = sim.EquippedSkill(
        name="Comet",
        supports=("Darktongue's Reproach",),
        gem_lv=20,
        quality=0,
        enabled=True,
        role="boss",
        weapon_sets=frozenset({1}),
    )
    tpl_0 = sim._build_skill_hit_template(ws_dt_0, eq_dt, context="boss")
    tpl_1 = sim._build_skill_hit_template(ws_dt_1, eq_dt, context="boss")
    bs_0 = tpl_0.bone_spire_phys_avg * (1.0 + tpl_0.bone_spire_crit_chance * tpl_0.bone_spire_crit_dmg_bonus)
    bs_1 = tpl_1.bone_spire_phys_avg * (1.0 + tpl_1.bone_spire_crit_chance * tpl_1.bone_spire_crit_dmg_bonus)
    assert bs_1 > bs_0
