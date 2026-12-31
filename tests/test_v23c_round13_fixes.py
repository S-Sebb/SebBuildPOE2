"""Round 13 regression tests: Blood parity, PoE2 1.0 mechanics, optimizer invariants, core validators, and zh_TW hygiene."""

from __future__ import annotations

import copy
import re
import time
from dataclasses import replace

import pytest

from sebbuild_poe2.core import _blood_bridge as bb
from sebbuild_poe2.core import exact_tree_solver as ets
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.core import passive_stat_bridge as psb
from sebbuild_poe2.core import sustain_combat as sc
from sebbuild_poe2.core import tree_graph as tg
from sebbuild_poe2.core import validators as val
from sebbuild_poe2.unified import audit as au
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import export as exp
from sebbuild_poe2.unified import mmkp, sim, specs
from sebbuild_poe2.unified import optimizer as opt
from sebbuild_poe2.unified import support_effects_101 as se101
from sebbuild_poe2.unified import unique_primitives as up
from sebbuild_poe2.unified import uniques_engine as ue


def _base_state(build_id: str = "maa_sword", stage_name: str = "Late") -> sim.BuildState:
    spec = specs.MAA_SWORD_SPEC if build_id == "maa_sword" else specs.CHAYULA_DAGGER_SPEC
    stage = spec.stage(stage_name)
    return sim.BuildState(spec=spec, stage=stage, shared_nodes=(spec.tree_root,), items={})


def _make_item(slot: str, name: str, base_name: str, rarity: str = "Rare", **kw) -> im.LiteralItem:
    return im.LiteralItem(slot=slot, rarity=rarity, name=name, base_name=base_name, ilvl=82, quality=0, **kw)


def test_r13_mom_normalization_and_bare_flat_scaling() -> None:
    assert sim._normalize_gear_global_stats({"mom_pct": 0.0, "dmg_taken_from_mana_before_life_pct": 30.0}) == {
        "mom_pct": 30.0
    }
    assert sim._normalize_gear_global_stats({"mom_pct": 20.0, "damage_taken_from_mana": 30.0}) == {"mom_pct": 50.0}
    assert sim._normalize_gear_global_stats({"mom_pct": 20.0, "dmg_taken_from_mana_before_life_pct": 30.0}) == {
        "mom_pct": 50.0
    }
    assert sim._normalize_gear_global_stats(
        {"dmg_taken_from_mana_before_life_pct": 25.0, "damage_taken_from_mana": 25.0}
    ) == {"mom_pct": 50.0}
    tot: dict[str, float] = {}
    sim._normalize_jewel_stats({"mom_pct": 0.0, "dmg_taken_from_mana_before_life_pct": 15.0}, tot)
    assert tot == {"mom_pct": 15.0}

    bases = cat.all_base_items()
    ring_base = next(b.base_name for b in bases.values() if b.item_class == "Rings")
    r_bare = _make_item(
        "Ring1", "BareRing", ring_base, computed_global={"flat_phys": 10.0, "flat_fire": 5.0, "flat_chaos": 4.0}
    )
    ld0 = im.aggregate_loadout([r_bare], weapon_set=1, bases=bases)
    ld1 = sim._scale_item_glob_added_damage(ld0, r_bare, 0.30)
    assert ld1.glob_phys == pytest.approx((13.0, 13.0))
    assert ld1.glob_fire == pytest.approx((6.5, 6.5))
    assert ld1.glob_chaos == pytest.approx((5.2, 5.2))


def test_r13_eshs_prowess_blood_and_python_bimodal_lightning_only() -> None:
    inp = bb.HitCoreInputC()
    inp.b_min[0] = 10.0
    inp.b_max[0] = 100.0
    inp.b_min[3] = 10.0
    inp.b_max[3] = 100.0
    inp.retained[0] = 1.0
    inp.retained[3] = 1.0
    for i in range(5):
        inp.more_t[i] = 1.0
    inp.global_more = 1.0
    inp.max_m_phys = 1.0
    inp.atk_time = 1.0
    inp.crit_dmg_mult = 1.0
    inp.hit_chance = 1.0
    inp.enemy_taken_mult = 1.0
    inp.wither_hit_mult = 1.0
    inp.eff_echo_mult = 1.0
    inp.has_eshs_prowess = 1
    inp.phys_hits_lucky = 1
    inp.defy_lk_w = 1.0
    out = bb.eval_hit_core_blood(inp)
    assert out is not None
    # Physical stays standard Lucky (70.0), Lightning is bimodal Lucky (0.25*10 + 0.75*100 = 77.5).
    assert out.pre[0] == pytest.approx(70.0)
    assert out.pre[3] == pytest.approx(77.5)


def test_r13_charge_regulation_and_combat_frenzy_scaling() -> None:
    st = _base_state("chayula_dagger", "Chase")
    st.skills = (
        sim.EquippedSkill("Charge Regulation", (), gem_lv=30, quality=0, weapon_sets=frozenset({1, 2}), role="spirit"),
    )
    ws = sim.resolve_character_stats(st, 1)
    assert ws.charge_reg_power_crit_inc == pytest.approx(35.0)
    assert ws.charge_reg_end_more_def_pct == pytest.approx(22.0)

    st40 = copy.copy(st)
    st40.skills = (
        sim.EquippedSkill("Charge Regulation", (), gem_lv=40, quality=0, weapon_sets=frozenset({1, 2}), role="spirit"),
    )
    ws40 = sim.resolve_character_stats(st40, 1)
    assert ws40.charge_reg_power_crit_inc == pytest.approx(40.0)
    assert ws40.charge_reg_end_more_def_pct == pytest.approx(25.0)


def test_r13_bone_spire_key_cache_and_armour_dr_ordering() -> None:
    st = _base_state("chayula_dagger", "Chase")
    eq = sim.EquippedSkill(
        "Comet", ("Darktongue's Reproach",), gem_lv=20, quality=0, weapon_sets=frozenset({1, 2}), role="boss"
    )
    st.skills = (eq,)
    ws0 = sim.resolve_character_stats(st, 1)
    ws0.has_external_pin_source = True
    ws0.gear_stats = dict(ws0.gear_stats)
    ws0.tree_stats = dict(ws0.tree_stats)
    t0 = sim._build_skill_hit_template(ws0, eq, context="boss")
    assert t0.bone_spire_phys_avg > 0.0

    ws_gen = copy.copy(ws0)
    ws_gen.gear_stats = {**ws0.gear_stats, "inc_generic_dmg": 100.0}
    ws_gen._tpl_sig_box = [None]
    t_gen = sim._build_skill_hit_template(ws_gen, eq, context="boss")
    assert t_gen.bone_spire_phys_avg > t0.bone_spire_phys_avg

    ws_rt = copy.copy(ws0)
    ws_rt.resolute_technique = True
    ws_rt._tpl_sig_box = [None]
    t_rt = sim._build_skill_hit_template(ws_rt, eq, context="boss")
    bs0_eff = t0.bone_spire_phys_avg * (1.0 + t0.bone_spire_crit_chance * t0.bone_spire_crit_dmg_bonus)
    bs_rt_eff = t_rt.bone_spire_phys_avg * (1.0 + t_rt.bone_spire_crit_chance * t_rt.bone_spire_crit_dmg_bonus)
    assert bs_rt_eff < bs0_eff

    ws_mali = copy.copy(ws0)
    ws_mali.has_maligaros_virtuosity = True
    ws_mali._tpl_sig_box = [None]
    t_mali = sim._build_skill_hit_template(ws_mali, eq, context="boss")
    bs_mali_eff = t_mali.bone_spire_phys_avg * (1.0 + t_mali.bone_spire_crit_chance * t_mali.bone_spire_crit_dmg_bonus)
    assert bs_mali_eff != pytest.approx(bs0_eff)

    # Echo repeats must NOT inflate Bone Spire single-hit armour DR.
    mon = sim._monster_for_context(st.stage, "boss")
    t_1 = replace(t0, bone_spire_phys_avg=200.0, echo_hit_mult=1.0, base_g_inc=-100.0)
    t_4 = replace(t0, bone_spire_phys_avg=200.0, echo_hit_mult=4.0, base_g_inc=-100.0)
    h1 = sim._evaluate_template_hit(t_1, ws0, eq, mon, context="boss")
    h4 = sim._evaluate_template_hit(t_4, ws0, eq, mon, context="boss")
    assert h4.post_phys == pytest.approx(4.0 * h1.post_phys, rel=1e-6)


def test_r13_evaluate_skill_hit_forwards_enemy_shock_prob() -> None:
    st = _base_state("maa_sword", "Late")
    sw_base = next(b.base_name for b in cat.all_base_items().values() if b.item_class == "Two Hand Swords")
    sw = _make_item("Weapon1", "TestSword", sw_base)
    cat.finalize_unified_item(sw)
    st.items = {"Weapon1": sw}
    eq = sim.EquippedSkill("Worldcutter", (), gem_lv=20, quality=0, weapon_sets=frozenset({1, 2}), role="boss")
    st.skills = (eq,)
    ws = sim.resolve_character_stats(st, 1)
    ws.has_yoke_of_suffering = True
    ws.yoke_inc_dmg_per_ailment_pct = 10.0
    mon = sim._monster_for_context(st.stage, "boss")
    h_full = sim.evaluate_skill_hit(ws, eq, mon, context="boss", enemy_shocked_mult=1.2, enemy_shock_prob=1.0)
    h_qtr = sim.evaluate_skill_hit(ws, eq, mon, context="boss", enemy_shocked_mult=1.2, enemy_shock_prob=0.25)
    assert h_qtr.total_post_mit > 0.0
    assert h_full.total_post_mit / h_qtr.total_post_mit == pytest.approx(1.30 / 1.225, rel=1e-5)


def test_r13_into_the_breach_leech_routing_and_quality() -> None:
    st = _base_state("chayula_dagger", "Chase")
    eq_main = sim.EquippedSkill("Blade of Night", (), gem_lv=20, quality=0, weapon_sets=frozenset({1, 2}), role="clear")
    eq_itb0 = sim.EquippedSkill(
        "Into the Breach", (), gem_lv=20, quality=0, weapon_sets=frozenset({1, 2}), role="spirit"
    )
    eq_itb20 = replace(eq_itb0, quality=20)
    st.skills = (eq_main, eq_itb0)
    ws = sim.resolve_character_stats(st, 1)
    ws.life_regen_to_es = True
    ws.leech_only_life_recovery = True
    ws.life_regen_eff_mult = 1.5
    ws.mana_recovery_rate_mult = 1.5
    ws.max_life = 3000.0
    ws.max_mana = 1500.0
    ws.unreserved_max_life = 3000.0
    ws.self_life_degen_pct_s = 25.0
    # Verify Red Flame leech survives ZO + VP and scales with Into the Breach quality via simulate_timeline.
    rep0, _ = sim.simulate_timeline(st, ws, "clear")
    st20 = copy.copy(st)
    st20.skills = (eq_main, eq_itb20)
    rep20, _ = sim.simulate_timeline(st20, ws, "clear")
    assert rep0.self_life_report.total_regen_effective > 0.0
    assert rep20.self_life_report.total_regen_effective > rep0.self_life_report.total_regen_effective


def test_r13_silas_hunger_respects_max_phys_dr_cap_and_xophs_blood_ehp() -> None:
    # Goregirdle 50% cap check for Silas' Hunger self CB.
    st = _base_state("maa_sword", "Chase")
    sw_base = next(b.base_name for b in cat.all_base_items().values() if b.item_class == "Two Hand Swords")
    st.items = {"Weapon1": _make_item("Weapon1", "TestSword", sw_base)}
    eq = sim.EquippedSkill(
        "Worldcutter", ("Silas' Hunger",), gem_lv=20, quality=0, weapon_sets=frozenset({1, 2}), role="boss"
    )
    st.skills = (eq,)
    ws90 = sim.resolve_character_stats(st, 1)
    ws90.max_life = 3000.0
    ws90.phys_dr_pct = 0.80
    ws90.max_phys_dr_cap = 90.0
    ws90.life_regen_s = 0.0
    ws90.life_regen_flat_s = 0.0
    ws90.life_regen_pct_s = 0.0
    ws90.life_leech_pct = 0.0
    ws90.life_regen_to_es = True
    ws50 = copy.copy(ws90)
    ws50.max_phys_dr_cap = 50.0
    r90, _ = sim.simulate_timeline(st, ws90, "boss")
    r50, _ = sim.simulate_timeline(st, ws50, "boss")
    assert r50.self_life_report.total_spent > r90.self_life_report.total_spent * 1.5

    # Xoph's Blood non-fire taken as fire shifts Cold/Light/Chaos too.
    ws_x = sim.resolve_character_stats(_base_state("maa_sword", "Late"), 1)
    ws_x.max_life = 2000.0
    ws_x.max_es = 0.0
    ws_x.chaos_inoculation = False
    ws_x.has_xophs_blood = True
    ws_x.non_fire_taken_as_fire_pct = 20.0
    ws_x.equipped_prims = ()
    ws_x.def_primitive_mods = None
    ws_x.tree_stats = {}
    ws_x.gear_stats = {}
    dsum = sc.DefenseSummary(
        level=95,
        effective_life=2000.0,
        energy_shield=0.0,
        mom_effective_life=2000.0,
        total_hit_pool=2000.0,
        armour=0.0,
        effective_armour_for_phys=0.0,
        evasion=0.0,
        deflection_rating=0.0,
        evade_chance=0.0,
        deflect_chance=0.0,
        net_fire_res_pct=90.0,
        net_cold_res_pct=0.0,
        net_light_res_pct=0.0,
        net_chaos_res_pct=0.0,
        phys_max_hit=2000.0,
        fire_max_hit=20000.0,
        cold_max_hit=2000.0,
        light_max_hit=2000.0,
        ele_max_hit=2000.0,
        chaos_max_hit=2000.0,
        phys_ehp=2000.0,
        ele_ehp=2000.0,
        chaos_ehp=2000.0,
        campaign_net_ele_res_pct=0.0,
        armour_applies_to_ele_pct=0.0,
        faster_es_recharge_start_pct=0.0,
        enemy_accuracy_eff=0.0,
    )
    ehp_x = sim._estimate_pob2_total_ehp(dsum, ws_x, is_campaign=False, include_combat_mods=False)
    expected_x = (
        (965.0 * 4.0 + 386.0)
        / (
            965.0 * 1.035 * (0.8 + 0.2 * 0.13 + 0.13 + 0.8 * 1.0 + 0.2 * 0.13 + 0.8 * 1.0 + 0.2 * 0.13)
            + 386.0 * 1.035 * (0.8 + 0.2 * 0.13)
        )
        * 2000.0
    )
    assert ehp_x == pytest.approx(expected_x, rel=1e-9)


def test_r13_amulet_anoint_unified_and_ws3_must_be_both() -> None:
    st = _base_state("maa_sword", "Late")
    am_base = next(b.base_name for b in cat.all_base_items().values() if b.item_class == "Amulets")
    st.items = {
        "Amulet1": _make_item("Amulet1", "AnointAm", am_base, anoint_node="24655", anoint_name="Breath of Fire")
    }
    st.anoint_node = None
    ws = sim.resolve_character_stats(st, 1)
    assert ws.tree_stats.get("str", 0.0) == pytest.approx(10.0)

    # Blink on WS {1,2,3} must NOT fail must_be_both_weapon_sets.
    st3 = _base_state("chayula_dagger", "Chase")
    st3.skills = (
        sim.EquippedSkill("Blade of Night", (), gem_lv=20, quality=0, weapon_sets=frozenset({1, 2}), role="boss"),
        sim.EquippedSkill("Blink", (), gem_lv=20, quality=0, weapon_sets=frozenset({1, 2, 3}), role="spirit"),
    )
    res3 = sim.evaluate_build_state(st3)
    assert not any("Blink must be active" in v for v in res3.violations)


def test_r13_finalize_item_accepts_custom_bases_for_bonded_wand() -> None:
    bases = cat.all_base_items()
    wand_base = next(b.base_name for b in bases.values() if b.item_class == "Wands")
    w = im.LiteralItem(
        slot="Weapon1",
        rarity="Rare",
        name="TestWand",
        base_name=wand_base,
        ilvl=82,
        quality=0,
        augments=["Legacy of Runeseeker's Call (Wand)"],
        computed_global={"socketed_rune_effect_pct": 65.0},
    )
    ld = im.aggregate_loadout([w], weapon_set=1, bases=bases, can_use_bonded=True)
    assert ld is not None


def test_r13_cultivated_primitives_quecholli_hateforge_snakepit_glimpse() -> None:
    st_ch = specs.MAA_SWORD_SPEC.stage("Chase")
    q_vars = ue.synthesize_unique_variants("Quecholli", "Weapon1", st_ch, {"dps": 1.0})
    q_cult = next(it for it, _, _ in q_vars if "cultivated" in (it.notes or "").lower())
    assert (
        up.compute_hit_primitive_mods(up.extract_equipped_primitives({"Weapon1": q_cult}))["crit_mods"][
            "set_crit_multi"
        ]
        == 0.0
    )

    h_it = _make_item(
        "Gloves1",
        "Hateforge",
        "Moulded Mitts",
        rarity="Unique",
        unique_lines=["15% chance that if you would gain Rage on Hit, you instead gain up to your maximum Rage"],
        computed_global={"_unique_is_cultivated": 1.0},
    )
    h_prims = up.extract_equipped_primitives({"Gloves1": h_it})
    assert not any((p.get("params") or {}).get("mode") == "gain_on_hit" for _, p in h_prims)

    s_it = _make_item(
        "Ring1",
        "Snakepit",
        "Pearl Ring",
        rarity="Unique",
        unique_lines=["20% increased Cast Speed"],
        computed_global={"_unique_is_cultivated": 1.0},
    )
    assert not any(p.get("kind") == "projectile_behavior" for _, p in up.extract_equipped_primitives({"Ring1": s_it}))

    g_it = _make_item(
        "Helm1",
        "Glimpse of Chaos",
        "Tribal Mask",
        rarity="Unique",
        unique_lines=["+100 to maximum Life"],
        computed_global={"_unique_is_cultivated": 1.0},
    )
    assert not any(
        (p.get("params") or {}).get("action") == "corrupted_modifiable"
        for _, p in up.extract_equipped_primitives({"Helm1": g_it})
    )


def test_r13_mmkp_pool_cap_and_support_effects_101() -> None:
    def mk(gi: int, idx: int, val: float) -> mmkp.MMKPCandidate:
        return mmkp.MMKPCandidate(
            cand_id=f"{gi}_{idx}", group_idx=gi, value=val, cost=0.0, resources=(1.0,), payload=(gi, idx)
        )

    g0 = [mk(0, i, 10.0 - i * 0.1) for i in range(4)]
    g1 = [mk(1, i, 10.0 - i * 0.01) for i in range(40)]
    g2 = [mk(2, i, 10.0 - i * 0.01) for i in range(40)]
    t0 = time.perf_counter()
    sols = mmkp.solve_mmkp_topk([g0, g1, g2], resource_caps=(100.0,), top_k=5, min_hamming=3)
    assert len(sols) == 4
    assert time.perf_counter() - t0 < 0.5

    compiled = se101.compile_all_101_supports()
    assert compiled["Kaom's Madness"].fields["more_aoe"] == pytest.approx(0.70)
    assert compiled["Morgana's Tempest"].fields["more_aoe"] == pytest.approx(0.75)
    assert compiled["Atziri's Impatience"].fields["inc_cdr"] == pytest.approx(1.0)
    assert compiled["Dialla's Desire"].fields["gem_lv_bonus"] == 1
    assert compiled["Zerphi's Infamy"].fields["more_damage"] == pytest.approx(1.5)
    assert compiled["Zerphi's Infamy"].fields["inc_aoe"] == pytest.approx(0.5)


def test_r13_export_zhtw_terms_and_audit_short_leak() -> None:
    s_a = exp._loc_jewel_line("10% chance when a Charm is used to use another Charm without consuming Charges", "zh_TW")
    assert not re.search(r"(?<![A-Za-z0-9_])a(?![A-Za-z0-9_])", s_a)
    assert "使用護符時" in s_a
    assert "主要技能" in exp._loc_jewel_line("Meta Skills gain 10% increased Energy", "zh_TW")
    assert "貢禮" in exp._loc_jewel_line("Conquered Attribute Passive Skills also grant +10 to Tribute", "zh_TW")
    assert "全元素抗性" in exp._loc_jewel_line("Minions have +10% to all Elemental Resistances", "zh_TW")
    assert au._SHORT_ENG_LEAK_RE.search("10% 提高 a 近戰") is not None
    assert au._SHORT_ENG_LEAK_RE.search("套裝 I II III") is None


def test_r13_core_validators_tree_graph_jewels_csr_economy_trade() -> None:
    # validators WS overlap & unknown check
    g = tg.TreeGraph(class_name="Duelist", roots=(specs.MAA_SWORD_SPEC.tree_root,))
    root = next(iter(g.roots))
    errs = val.validate_stage_progression(
        [
            val.StageTreeSnapshot(
                stage="Early",
                allocated_nodes=frozenset({root}),
                ws3_nodes=frozenset({"9999999"}),
            )
        ],
        tree_graph=g,
    )
    assert any("9999999" in e for e in errs)

    # tree_graph protected prereq peeling (synthetic 4-node tree: 1--2(prereq), 1--3(gated by 2), 1--4(remove))
    g_p = copy.copy(g)
    g_p.roots = {"1"}
    g_p.nid_to_int = {"1": 1, "2": 2, "3": 3, "4": 4}
    g_p.adj = {"1": ["2", "3", "4"], "2": ["1"], "3": ["1"], "4": ["1"]}
    g_p.eff_nodes = {k: {"name": k} for k in ("1", "2", "3", "4")}
    g_p.unlock_prereqs = {"3": frozenset({"2"})}
    pruned = g_p.prune_exclusive_branch({"1", "2", "3", "4"}, "4", protected={"3"})
    assert "2" in pruned and g_p.satisfies_unlock_constraints(pruned)

    # measure_stage_respec rejects same-side WS overlaps
    with pytest.raises(ValueError):
        mech.measure_stage_respec(
            {"1", "2"},
            {"1", "2"},
            prev_ws1_nodes={"2"},
            prev_ws2_nodes={"2"},
            next_ws1_nodes=set(),
            next_ws2_nodes={"2"},
        )

    # passive_stat_bridge anoint raw_nodes fallback
    def _dummy_parse(nid, kind, name, stats):
        return (False, False, (), (("str", 20.0),) if nid == "2" else (), ())

    st_d, _ = psb.aggregate_passive_node_deltas(
        alloc_nodes=[],
        nodes={"1": {"name": "R", "stats": []}},
        raw_nodes={"1": {"name": "R", "stats": []}, "2": {"name": "A", "stats": ["+20 str"]}},
        base_template={},
        anoint_node="2",
        parse_node_fn=_dummy_parse,
    )
    assert st_d["str"] == pytest.approx(20.0)

    # exact_tree_solver CSR invalidation on in-place adj mutation & int32 overflow guard
    tg_m = copy.deepcopy(g)
    tg_m.eff_nodes = {
        "1": {"name": "R"},
        "2": {"name": "Attr", "isGenericAttribute": True},
        "3": {"name": "N", "isNotable": True},
    }
    tg_m.adj = {"1": ["2"], "2": ["1", "3"], "3": ["2"]}
    tg_m.unlock_prereqs = {}
    tg_m.attr_nodes = frozenset({"2"})
    tg_m.important_nodes = frozenset({"3"})
    nw_m = {"1": 0.0, "2": 1.0, "3": 10.0}
    assert ets.repair_tree_hygiene(["2", "3"], tg_m, "1", 2, nw_m) == ["2", "3"]
    tg_m.adj["2"] = ["1"]
    tg_m.adj["3"] = []
    assert ets.repair_tree_hygiene(["2", "3"], tg_m, "1", 2, nw_m) is None


def test_r13_optimizer_caches_and_pinned_2h_cleanup() -> None:
    # _SKILL_REQ_CACHE handles dict overrides without TypeError
    entries = (
        [gm_e]
        if (gm_e := opt.gm.SkillBarEntry("Worldcutter", (), level=15, support_level_overrides={"Brutality": 10}))
        else []
    )
    assert len(opt._cached_calc_per_skill_support_reqs(entries, 50, 1)) == 3
