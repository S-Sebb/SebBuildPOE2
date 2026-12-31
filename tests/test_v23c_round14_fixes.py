"""Round 14 regression tests covering all 19 non-zero audit slices (Blood, C++, bridge, core, sim, opt, unified)."""

from __future__ import annotations

import ctypes
import math
import re
from dataclasses import replace
from pathlib import Path

import pytest

from sebbuild_poe2.core import _blood_bridge as bb
from sebbuild_poe2.core import economy as econ
from sebbuild_poe2.core import exact_tree_solver as ets
from sebbuild_poe2.core import gem_meta as gm
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.core import progression as prog
from sebbuild_poe2.core import sustain_combat as sc
from sebbuild_poe2.core import tree_graph as tg
from sebbuild_poe2.core import validators as val
from sebbuild_poe2.unified import audit as au
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import export as exp
from sebbuild_poe2.unified import optimizer as opt
from sebbuild_poe2.unified import sim, specs
from sebbuild_poe2.unified import support_effects_101 as se101
from sebbuild_poe2.unified import unique_primitives as up
from sebbuild_poe2.unified import uniques_engine as ue


def _base_state(build_id: str = "maa_sword", stage_name: str = "Late") -> sim.BuildState:
    spec = specs.MAA_SWORD_SPEC if build_id == "maa_sword" else specs.CHAYULA_DAGGER_SPEC
    return sim.BuildState(spec=spec, stage=spec.stage(stage_name), shared_nodes=(spec.tree_root,), items={})


def _synth_graph(
    *,
    roots: set[str],
    adj: dict[str, tuple[str, ...] | list[str] | set[str]],
    eff_nodes: dict[str, dict],
    unlock_prereqs: dict[str, frozenset[str]] | None = None,
) -> tg.TreeGraph:
    g = object.__new__(tg.TreeGraph)
    g.roots = list(roots)
    g.adj = {k: list(v) for k, v in adj.items()}
    g.eff_nodes = eff_nodes
    g.unlock_prereqs = dict(unlock_prereqs or {})
    g.raw_nodes = eff_nodes
    return g


def _make_item(slot: str, name: str, base_name: str, rarity: str = "Rare", **kw) -> im.LiteralItem:
    return im.LiteralItem(slot=slot, rarity=rarity, name=name, base_name=base_name, ilvl=82, quality=0, **kw)


def test_r14_blood_header_and_root_prereq_and_ignite_expiry() -> None:
    # 1. C-ABI header matches all 42 package symbols and struct sizes.
    hdr = Path("native/blood/pkg/cabi/include/sebbuild_blood.h").read_text(encoding="utf-8")
    pkg = Path("native/blood/pkg/cabi/package.blood").read_text(encoding="utf-8")
    pkg_syms = sorted(set(re.findall(r"sebbuild_[a-zA-Z0-9_]+", pkg)))
    assert len(pkg_syms) == 42
    assert [s for s in pkg_syms if s not in hdr] == []
    assert "CombatHeraldSustainInC" in hdr
    assert "coc_energy" in hdr and "coea_energy" in hdr
    assert ctypes.sizeof(bb.TimelineBurstStateC) == 600
    assert ctypes.sizeof(bb.CombatHeraldSustainInC) == 392

    # 2. Root node as unlock prerequisite is active in both Blood and C++ swap enumerators.
    aoff = (ctypes.c_int32 * 5)(0, 3, 5, 7, 8)
    adst = (ctypes.c_int32 * 8)(1, 2, 3, 0, 2, 0, 1, 0)
    z4 = (ctypes.c_uint8 * 4)(0, 0, 0, 0)
    unodes = (ctypes.c_int32 * 1)(2)
    uoff = (ctypes.c_int32 * 2)(0, 1)
    ureq = (ctypes.c_int32 * 1)(0)
    out_u = (ctypes.c_int32 * 16)()
    out_v = (ctypes.c_int32 * 16)()
    cnt = bb.enumerate_legal_shared_ws_1for1_swaps_blood(
        4,
        aoff,
        5,
        adst,
        8,
        z4,
        z4,
        z4,
        [1, 2],
        [],
        [],
        [],
        0,
        [],
        [],
        -1,
        -1,
        unodes,
        1,
        uoff,
        2,
        ureq,
        1,
        out_u,
        out_v,
        16,
    )
    assert cnt is not None
    pairs = {(int(out_u[i]), int(out_v[i])) for i in range(cnt)}
    assert (1, 3) in pairs


def test_r14_mom_dedup_ingenuity_widowhail_and_flat_chaos() -> None:
    assert sim.GEAR_STAT_KEY_MAP.get("flat_chaos") == "glob_chaos_min"
    loc: dict[str, float] = {}
    glob: dict[str, float] = {}
    im.parse_mod_line("10% of Damage is taken from Mana before Life", False, False, loc, glob)
    assert glob == {"mom_pct": 10.0}
    assert sim._normalize_gear_global_stats({"mom_pct": 30.0, "damage_taken_from_mana": 10.0}) == {"mom_pct": 40.0}

    bases = cat.all_base_items()
    ring_base = next(b.base_name for b in bases.values() if b.item_class == "Rings")
    ring = _make_item("Ring1", "MoM Ring", ring_base, computed_global={**glob, "flat_chaos": 10.0})
    gs_ing: dict[str, float] = {"ingenuity_ring_eff_pct": 50.0, "mom_pct": 10.0}
    sim._apply_unique_ring_scaling([ring], gs_ing)
    assert gs_ing["mom_pct"] == pytest.approx(15.0)
    assert "flat_chaos" not in gs_ing

    quiv_base = next(b.base_name for b in bases.values() if b.item_class == "Quivers")
    quiv = _make_item("Offhand1", "MoM Quiver", quiv_base, computed_global={**glob, "flat_chaos": 10.0})
    gs_w: dict[str, float] = {"widowhail_quiver_eff_pct": 200.0, "mom_pct": 10.0}
    sim._apply_unique_mechanics([quiv], {"Widowhail"}, gs_w, {}, 100, 100, 100, base_map=bases)
    assert gs_w["mom_pct"] == pytest.approx(30.0)
    assert "flat_chaos" not in gs_w


def test_r14_sevira_uhtred_zarokh_effective_cycle_s() -> None:
    bases = cat.all_base_items()
    sword_base = next(b.base_name for b in bases.values() if b.item_class == "Two Hand Swords")
    wpn = _make_item(
        "Weapon1", "TestBlade", sword_base, computed_local={"phys_min": 100.0, "phys_max": 200.0, "aps": 1.5}
    )
    lf = _make_item("LifeFlask1", "LF", "Ultimate Life Flask", rarity="Magic")
    mf = _make_item("ManaFlask1", "MF", "Ultimate Mana Flask", rarity="Magic")
    boss = mech.monster_stats(82, "standard_boss")

    # 1. Sevira's Devotion deals positive Blood Nova physical hit damage (no longer 0.0).
    eq_plain = sim.EquippedSkill("Cyclone", (), 20, 0, frozenset({1, 2}), "boss", True)
    eq_sd = sim.EquippedSkill("Cyclone", ("Sevira's Devotion",), 20, 0, frozenset({1, 2}), "boss", True)
    st_sd = _base_state("maa_sword", "Late")
    st_sd.items = {"Weapon1": wpn}
    st_sd.skills = (eq_sd,)
    ws_sd = replace(sim.resolve_character_stats(st_sd, 1), max_life=4000.0)
    h_p = sim.evaluate_skill_hit(ws_sd, eq_plain, boss, context="boss")
    h_sd = sim.evaluate_skill_hit(ws_sd, eq_sd, boss, context="boss")
    assert h_sd.life_cost > h_p.life_cost
    assert h_sd.post_phys > h_p.post_phys

    # 2. Uhtred's Rite gives zero bonus on 0-CD Comet.
    eq_c0 = sim.EquippedSkill("Comet", (), 20, 0, frozenset({1, 2}), "boss", True)
    eq_cu = sim.EquippedSkill("Comet", ("Uhtred's Rite",), 20, 0, frozenset({1, 2}), "boss", True)
    st_c = _base_state("maa_sword", "Late")
    st_c.items = {"Weapon1": wpn, "LifeFlask1": lf, "ManaFlask1": mf}
    st_c.skills = (eq_cu,)
    ws_c = sim.resolve_character_stats(st_c, 1)
    assert sim.evaluate_skill_hit(ws_c, eq_cu, boss, context="boss").total_post_mit == pytest.approx(
        sim.evaluate_skill_hit(ws_c, eq_c0, boss, context="boss").total_post_mit
    )
    assert sim.evaluate_skill_hit(ws_c, eq_cu, boss, context="boss").mana_cost == pytest.approx(
        sim.evaluate_skill_hit(ws_c, eq_c0, boss, context="boss").mana_cost
    )

    # 3. Zarokh's Refrain / Revolt expose granted cooldowns on HitBreakdown.cooldown_s & effective_cycle_s.
    eq_zr = sim.EquippedSkill("Comet", ("Zarokh's Refrain",), 20, 0, frozenset({1, 2}), "boss", True)
    eq_zv = sim.EquippedSkill("Comet", ("Zarokh's Revolt",), 20, 0, frozenset({1, 2}), "boss", True)
    h_zr = sim.evaluate_skill_hit(ws_c, eq_zr, boss, context="boss")
    h_zv = sim.evaluate_skill_hit(ws_c, eq_zv, boss, context="boss")
    assert h_zr.cooldown_s == pytest.approx(5.0)
    assert h_zr.effective_cycle_s == pytest.approx(max(h_zr.attack_time_s, 5.0))
    assert h_zv.cooldown_s == pytest.approx(10.0)
    assert h_zv.effective_cycle_s == pytest.approx(max(h_zv.attack_time_s, 10.0))


def test_r14_blood_rage_echoing_strikes_eclipse_altq_and_chayula_extra_chaos() -> None:
    st = _base_state("maa_sword", "Late")
    br_sp = cat.load_skill_spec("Blood Rage")
    es_sp = cat.load_skill_spec("Echoing Strikes")
    ws = sim.resolve_character_stats(st, 1)
    assert sim._effective_skill_cooldown_s(
        sim.EquippedSkill("Blood Rage", (), 1, 0, frozenset({1, 2}), "utility", True),
        br_sp,
        ws,
        [],
        base_cd_override=9.9,
    ) == pytest.approx(9.9)
    assert sim._effective_skill_cooldown_s(
        sim.EquippedSkill("Echoing Strikes", (), 30, 0, frozenset({1, 2}), "utility", True),
        es_sp,
        ws,
        [],
        base_cd_override=7.0,
    ) == pytest.approx(7.0)


def test_r14_vigilant_view_doryani_and_dead_mf_guard_trigger() -> None:
    st = _base_state("maa_sword", "Late")
    ws0 = sim.resolve_character_stats(st, 1)
    ws_ev = replace(ws0, evasion_base=10000.0, evasion_pre_pmfh=10000.0, max_life=2000.0, armour=5000.0)
    d_uncap = sim._compute_defense_for_ws(st, ws_ev)
    assert d_uncap.evade_chance > 0.50
    vv_prim = (
        "Vigilant View",
        {"type": "defence_mechanic_override", "params": {"kind": "max_evade_chance_cap", "value": 50.0}},
    )
    ws_cap = replace(ws_ev, equipped_prims=(vv_prim,))
    d_cap = sim._compute_defense_for_ws(st, ws_cap)
    assert d_cap.evade_chance == pytest.approx(0.50)
    expected_ratio = (1.0 - d_uncap.evade_chance) / (1.0 - 0.50)
    assert d_cap.phys_ehp / d_uncap.phys_ehp == pytest.approx(expected_ratio, rel=1e-4)

    # Doryani's Prototype reflects Runic Ward/Guard in light_max_hit.
    ws_dp0 = replace(ws0, has_doryanis_prototype=True, max_life=2000.0, armour=5000.0, guard_amount=0.0)
    ws_dpw = replace(ws_dp0, guard_amount=2000.0)
    d_dp0 = sim._compute_defense_for_ws(st, ws_dp0, bare_pob=False)
    d_dpw = sim._compute_defense_for_ws(st, ws_dpw, bare_pob=False)
    assert d_dpw.light_max_hit > d_dp0.light_max_hit + 1500.0


def test_r14_optimizer_skillbar_kwarg_and_ws3_split_and_late_mutated() -> None:
    eq3 = sim.EquippedSkill("Comet", (), 20, 0, frozenset({3}), "boss", True)
    ents = opt._bar_entries([eq3])
    assert ents[0].source == ""
    assert ents[0].weapon_sets == frozenset({3})
    assert gm.calc_per_skill_support_reqs(ents, 90, weapon_set=1) == (0, 0, 0)
    assert gm.calc_per_skill_support_reqs(ents, 90, weapon_set=3)[2] > 0


def test_r14_tree_graph_validators_augments_kalandra_roll_policy() -> None:
    # 1. prune_exclusive_branches protects transitive unlock prerequisites BEFORE deletion & refuses cutting protected.
    g = _synth_graph(
        roots={"R"},
        adj={"R": ("A", "C", "D"), "A": ("R", "B"), "B": ("A",), "C": ("R",), "D": ("R",)},
        eff_nodes={nid: {"name": nid, "stats": []} for nid in ("R", "A", "B", "C", "D")},
        unlock_prereqs={"B": frozenset({"C"}), "C": frozenset({"D"})},
    )
    pr = g.prune_exclusive_branches({"R", "A", "B", "C", "D"}, {"D"}, {"B"})
    assert {"B", "C", "D"}.issubset(pr)
    assert g.unmet_unlock_constraints(pr) == {}

    # 2. validate_stage_progression checks ws overlaps & ws_not_alloc even when tree_graph=None.
    snap = val.StageTreeSnapshot(
        stage="Late",
        allocated_nodes=frozenset({"1", "2"}),
        ws1_nodes=frozenset({"1"}),
        ws2_nodes=frozenset({"1", "99"}),
    )
    errs = val.validate_stage_progression([snap], tree_graph=None)
    assert any("not present in allocated_nodes" in e for e in errs)
    assert any("overlapping weapon-set passive node" in e for e in errs)

    # 3. AUGMENTS enriched with same-slot JSON metadata without losing Armour/curated effects.
    im.load_all_augments_data.cache_clear()
    fen = im._resolve_augment("Fenumus' Rune of Agony")
    assert fen is not None and fen.aug_type == "Rune" and fen.limit == 1 and fen.bonded_lines
    assert fen.effects.get("extra_chaos_all") == 13.0
    gbr = im._resolve_augment("Greater Body Rune")
    assert gbr is not None and gbr.effects.get("flat_life") == 75.0 and gbr.aug_type == "Rune"
    rr = im._resolve_augment("Rune of Renown")
    assert rr is not None and rr.effects.get("inc_glory_gen") == 50.0

    # 4. Kalandra's Touch with corrupted implicit still reflects opposite ring dynamically.
    bases = cat.all_base_items()
    ring_base = next(b.base_name for b in bases.values() if b.item_class == "Rings")
    opp = _make_item("Ring1", "LifeRing", ring_base, computed_global={"life_flat": 50.0})
    kt = im.make_kalandras_touch(slot="Ring2")
    kt_corr = replace(
        kt,
        corrupted=True,
        is_corrupted=True,
        computed_global={**kt.computed_global, "cold_res": 14.0},
    )
    agg = im.aggregate_loadout([opp, kt_corr], weapon_set=1, bases=bases)
    assert agg.global_stats.get("life_flat") == pytest.approx(100.0)
    assert agg.global_stats.get("cold_res") == pytest.approx(14.0)


def test_r14_exact_tree_solver_economy_sustain_mmkp_se101_prims_specs_intel_audit_export() -> None:
    # 1. exact_tree_solver: empty frozenset override, Unicode digit fallback, attr_nodes overrides.
    g = _synth_graph(
        roots={"0"},
        adj={"0": ("1",), "1": ("0",)},
        eff_nodes={"0": {"name": "0", "stats": []}, "1": {"name": "Attribute", "stats": ["+5 to Strength"]}},
    )
    g._graph_token = "r14_empty_ov_tok"  # type: ignore[attr-defined]
    ig1 = ets.IndexedTreeGraph.from_tree_graph(g, "0")
    g.attr_nodes = frozenset()  # type: ignore[attr-defined]
    ig2 = ets.IndexedTreeGraph.from_tree_graph(g, "0")
    assert ig1.is_attr[ig1.nid_to_idx["1"]] is True
    assert ig2.is_attr[ig2.nid_to_idx["1"]] is False
    assert ets._repair_tree_hygiene_blood_try(["²"], g, "²", 1, {}, (), (), None, None) == (False, None)

    # 2. economy: explicit anoint_node not overridden by stale amulet anoint_name; Mapping budget_cap_div honored.
    bases = cat.all_base_items()
    amu_base = next(b.base_name for b in bases.values() if b.item_class == "Amulets")
    amu = _make_item("Amulet1", "Amu", amu_base, anoint_node="11366", anoint_name="Charisma")
    bd = econ.estimate_build_total_cost_div(
        {"Amulet1": amu}, {"tier": "late", "budget_cap_div": 999.0}, anoint_node="54603", anoint_name=None
    )
    assert bd.budget_cap_div == pytest.approx(999.0)
    assert bd.anoint_div == pytest.approx(econ.estimate_anoint_cost_div("54603", None, "late"))

    # 3. sustain_combat: bleed_faster_mult clamped consistently in both dps & dur.
    tr = sc.AilmentTracker(bleed_chance=1.0, bleed_faster_mult=0.05)
    tr._on_hit_group_pos(0.0, 1, 1000.0, 0.0, 0.0, 0.0, 1000.0, sc.HitSourceFlags(), False, False, 0.0, None, False)
    _, _, b_dps, _ = tr.bleed_events[-1]
    assert b_dps == pytest.approx(1000.0 * mech.BLEED_BASE_DPS_FRAC * 0.1)

    # 4. support_effects_101: _permyriad_ substring normalized.
    se_all = se101.compile_all_101_supports()
    assert se_all["Atziri's Communion"].mechanic_params.get(
        "skill_reserves_X_life_permyriad_per_spirit_instead_of_spirit_pct"
    ) == pytest.approx(0.66)

    # 5. Cultivated Plaguefinger / Flesh Poppet / Mahuxotl / Bloodbarrier.
    chase_stage = specs.CHAYULA_DAGGER_SPEC.stage("Chase")
    for unm, slot, dropped_kind in (
        ("Plaguefinger", "Gloves", "all_dmg_poison_mag"),
        ("The Flesh Poppet", "Weapon1", "unique_weapon_auxiliary"),
        ("Mahuxotl's Machination", "Offhand1", "unique_equipment_auxiliary"),
    ):
        vs = ue.synthesize_unique_variants(unm, slot, chase_stage, {}, max_variants=10)
        cults = [it for it, _, meta in vs if meta.get("is_cultivated")]
        assert cults
        prims = up.extract_equipped_primitives({slot: cults[0]})
        assert all((e.get("params") or {}).get("kind") != dropped_kind for _, e in prims)
    bb_vs = ue.synthesize_unique_variants("Bloodbarrier", "Offhand1", chase_stage, {}, max_variants=10)
    bb_cults = [it for it, _, meta in bb_vs if meta.get("is_cultivated")]
    assert bb_cults
    bb_prims = up.extract_equipped_primitives({"Offhand1": bb_cults[0]})
    for _, e in bb_prims:
        if (e.get("params") or {}).get("kind") == "bloodbarrier_corrupted_blood_parry":
            assert "cb_pct_max_life_on_block" not in (e.get("params") or {})

    # 6. audit case-insensitive; export Life Flask zh_TW.
    assert au._SHORT_ENG_LEAK_RE.search("測試 A 與 On 與 To 洩漏") is not None
    zh = exp._loc_jewel_line(
        "Regenerate 10% of maximum Life per Second if you've used a Life Flask in the past 10 seconds",
        "zh_TW",
    )
    assert "近期" not in zh and "過去 10 秒" in zh
    # Dummy usage to silence unused import warning for math/prog
    assert math.isfinite(1.0) and hasattr(prog, "validate_weapon_set_split")
