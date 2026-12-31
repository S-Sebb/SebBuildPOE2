"""Regression tests for Wave 23b root-cause fixes (WS3 Greentusk/Engage, WS split interleaving, Frenzy Charge bugs)."""

from __future__ import annotations

import copy
from dataclasses import replace
from functools import lru_cache
from pathlib import Path

import pytest

from sebbuild_poe2.core import exact_tree_solver as ets
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import tree_parser as tp
from sebbuild_poe2.unified import audit, sim, specs
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import optimizer as opt
from sebbuild_poe2.unified import uniques_engine as ue


@lru_cache(maxsize=1)
def _load_maa_results() -> opt.UnifiedBuildResults:
    return opt.UnifiedBuildResults.load_json(Path("builds/maa_sword_zh_tw/maa_sword_unified_results.json"))


def _load_maa_stage(name: str) -> sim.BuildState:
    return copy.deepcopy(_load_maa_results().stage(name).state)


def _dual_greentusk_state(base: sim.BuildState, engage_supports: tuple[str, ...] = ()) -> sim.BuildState:
    st = copy.deepcopy(base)
    st.items = {
        **{k: v for k, v in st.items.items() if k not in ("Weapon3", "Offhand3")},
        "Weapon3": cat.make_greentusk(slot="Weapon3"),
        "Offhand3": cat.make_greentusk(slot="Offhand3"),
    }
    skills = [eq for eq in st.skills if eq.name != "Engage"]
    skills.append(sim.EquippedSkill("Engage", engage_supports, 20, 20, frozenset({3}), "utility", True))
    st.skills = tuple(skills)
    return st


def test_engage_respects_hourglass_cooldown() -> None:
    st_no_hg = _dual_greentusk_state(_load_maa_stage("Chase"), engage_supports=("Rapid Attacks II",))
    st_hg = _dual_greentusk_state(_load_maa_stage("Chase"), engage_supports=("Rapid Attacks II", "Hourglass"))
    # Strip Rending Dash so Engage is the sole Frenzy Charge generator in Clear.
    st_no_hg.skills = tuple(eq for eq in st_no_hg.skills if eq.name != "Rending Dash")
    st_hg.skills = tuple(eq for eq in st_hg.skills if eq.name != "Rending Dash")
    r_no_hg = sim.evaluate_build_state(st_no_hg)
    r_hg = sim.evaluate_build_state(st_hg)
    # With Hourglass (10s CD), Engage can only refill Frenzy at t=0 and t>=10s instead of every ~0.35s.
    assert r_hg.clear.dps < r_no_hg.clear.dps * 0.50


def test_offhand3_without_weapon3_rejected_by_audit_and_sim() -> None:
    st_lone = _dual_greentusk_state(_load_maa_stage("Chase"), engage_supports=("Rapid Attacks II",))
    # Strip Weapon3 (illegal lone Offhand3 Greentusk) and other Frenzy generators (incl. Valako's Roar, Blood Rage & asc choices).
    st_lone.items = {k: v for k, v in st_lone.items.items() if k != "Weapon3" and v.name != "Valako's Roar"}
    st_lone.skills = tuple(eq for eq in st_lone.skills if eq.name not in ("Rending Dash", "Blood Rage"))
    st_lone.asc_choices = {}
    assert sim.has_frenzy_charge_generator(st_lone) is False

    ev = sim.evaluate_build_state(st_lone)
    assert ev.boss.ws3_engage_parried is False
    assert ev.clear.ws3_engage_parried is False

    # Audit Pillar 1 must emit CRITICAL OFFHAND_WITHOUT_MAINHAND.
    ubr = opt.UnifiedBuildResults(
        spec=st_lone.spec,
        stages={
            st_lone.stage.stage_num: opt.UnifiedStageResult(
                stage_num=st_lone.stage.stage_num,
                stage_name=st_lone.stage.name,
                state=st_lone,
                sim=ev,
            )
        },
    )
    rep = audit.audit_unified_results(ubr, recheck_optimality=False)
    assert any(f.severity == "CRITICAL" and f.code == "OFFHAND_WITHOUT_MAINHAND" for f in rep.findings)


def test_parried_duration_no_double_count_and_multistrike_single_hit() -> None:
    base = _load_maa_stage("Chase")
    st_dual = _dual_greentusk_state(base, engage_supports=("Rapid Attacks II",))
    ws3 = sim.resolve_character_stats(st_dual, weapon_set=3)
    # 2x Greentusk -> +1s each = +2s -> base 2.0s + 2.0s = 4.0s (NOT 5.0s!).
    assert ws3.parried_debuff_extra_s == pytest.approx(2.0)
    assert ws3.greentusk_keeps_parried is True
    assert ws3.greentusk_parry_engage is True
    assert ws3.loadout.is_dual_wield is True

    # Single-hit Worldcutter gets full +50% on Parried hit, whereas multi-strike Eviscerate (12+ strikes)
    # gets +50% on ONLY 1 strike when swapped to a 2H sword (no MH Greentusk).
    # Isolate Worldcutter: Seething Metal (`data/poe2db_1.0/Seething_Metal.txt`: "base deal no damage [1]")
    # does not consume `parried_until` in sim.py:15691, whereas Blade Conduit (`Blade_Conduit.txt`: Attack,
    # `base_deals_no_damage=False`) fires before Worldcutter and consumes the 1-hit Parried debuff.
    st_wc_no = copy.deepcopy(base)
    st_wc_no.items = {k: v for k, v in st_wc_no.items.items() if k not in ("Weapon3", "Offhand3")}
    st_wc_no.skills = tuple(eq for eq in st_wc_no.skills if eq.name == "Worldcutter")
    st_wc_p = _dual_greentusk_state(st_wc_no, engage_supports=("Rapid Attacks II",))

    rep_wc_no, _ = sim.simulate_timeline(
        st_wc_no,
        sim.resolve_character_stats(st_wc_no, 2),
        "boss",
        ws3_stats=None,
    )
    rep_wc_p, _ = sim.simulate_timeline(
        st_wc_p,
        sim.resolve_character_stats(st_wc_p, 2),
        "boss",
        ws3_stats=sim.resolve_character_stats(st_wc_p, 3),
    )
    assert rep_wc_p.ws3_engage_parried is True
    # Over 48s (~35.4 hits at 1.357s/hit), +50% on 1 hit minus Engage's ~0.20s cast is ~+0.71% direct / ~+0.46% DoT.
    assert rep_wc_p.direct_dps > rep_wc_no.direct_dps
    if rep_wc_no.dot_dps > 0.0:
        assert rep_wc_p.dot_dps > rep_wc_no.dot_dps

    # Exact uncapped ratio check on Boss Eviscerate (12+ strikes): 2H sword (only 1st strike gets Parried +50%)
    # vs greentusk_keeps_parried=True (all strikes Parried -> ~1.47x higher direct DPS).
    st_e = copy.deepcopy(base)
    st_e.skills = (
        sim.EquippedSkill("Eviscerate", ("Close Combat II",), 20, 20, frozenset({1}), "boss", True),
        sim.EquippedSkill("Engage", ("Rapid Attacks II",), 20, 20, frozenset({3}), "utility", True),
    )
    ws1_2h = sim.resolve_character_stats(st_e, 1)
    ws3_gt = sim.resolve_character_stats(st_e, 3)
    r_normal, _ = sim.simulate_timeline(st_e, ws1_2h, "boss", ws3_stats=ws3_gt)
    ws1_all_parry = replace(ws1_2h, greentusk_keeps_parried=True)
    r_all_parry, _ = sim.simulate_timeline(st_e, ws1_all_parry, "boss", ws3_stats=ws3_gt)
    assert r_normal.ws3_engage_parried is True
    assert 1.35 < (r_all_parry.direct_dps / r_normal.direct_dps) < 1.55


def test_seed_ws_split_interleaves_sizes_and_keeps_max_first() -> None:
    res = opt.UnifiedBuildResults.load_json("builds/chayula_dagger_en/chayula_dagger_unified_results.json")
    st = res.stage("Chase").state
    graph, ns = opt._preparsed_tree_node_stats(
        st.spec.class_name, st.ascendancy_id, st.spec.tree_root, st.spec.build_id, st.spec.allowed_weapon_classes
    )[:2]
    ws_cap = opt.ws_point_cap_for_stage(st.stage, st.asc_nodes)
    eff_budget = sim.effective_passive_budget(st.stage, st.asc_nodes, graph)
    clr_w, bos_w = opt._compute_ws_context_node_weights(st, graph, ns, frozenset())
    cands = ets.seed_ws_split_from_peel_and_dp(
        st.shared_nodes,
        st.ws1_nodes,
        st.ws2_nodes,
        graph,
        st.spec.tree_root,
        clr_w,
        bos_w,
        eff_budget,
        max_ws_points=ws_cap,
        required_shared=set(st.jewels.keys()),
    )
    assert cands
    sizes = [max(len(w1), len(w2)) for _, w1, w2 in cands]
    distinct = sorted(set(sizes), reverse=True)
    assert sizes[0] == distinct[0]
    if len(distinct) >= 3:
        # Round-robin interleaving visits every distinct split size in the very first pass.
        assert sizes[: len(distinct)] == distinct


def test_fervour_endurance_overflowing_power_raise_max_charges() -> None:
    st = _load_maa_stage("Late")
    st_no = copy.deepcopy(st)
    st_no.shared_nodes = tuple(n for n in st_no.shared_nodes if n not in ("21537", "5663", "65204"))
    ws_no = sim.resolve_character_stats(st_no, weapon_set=1)

    st_yes = copy.deepcopy(st_no)
    st_yes.shared_nodes = (*st_no.shared_nodes, "21537", "5663", "65204")
    ws_yes = sim.resolve_character_stats(st_yes, weapon_set=1)
    assert ws_yes.max_frenzy_charges == ws_no.max_frenzy_charges + 1
    assert ws_yes.max_endurance_charges == ws_no.max_endurance_charges + 1
    assert ws_yes.tree_stats.get("max_power_charges", 0.0) == ws_no.tree_stats.get("max_power_charges", 0.0) + 1.0

    # Also verify tree_parser itself emits the exact canonical keys.
    import json

    raw = json.loads(Path("data/reference/tree-1.0.0.json").read_text(encoding="utf-8"))
    prof = tp.BuildArchetypeProfile(uses_frenzy_charges=True, uses_power_charges=True, uses_endurance_charges=True)
    assert tp.parse_single_node("21537", raw["nodes"]["21537"], prof).utility["max_frenzy_charges"] == 1.0
    assert tp.parse_single_node("5663", raw["nodes"]["5663"], prof).utility["max_endurance_charges"] == 1.0
    assert tp.parse_single_node("65204", raw["nodes"]["65204"], prof).utility["max_power_charges"] == 1.0


def test_serpents_egg_base_and_cultivated_wired_into_sim() -> None:
    # 1. Base variant via uniques_engine.
    sp = specs.MAA_SWORD_SPEC
    vs = ue.synthesize_unique_variants("Serpent's Egg", "Amulet1", sp.stage(7), {})
    assert vs
    base_it = vs[0][0] if isinstance(vs[0], tuple) else vs[0]
    assert base_it.computed_global["extra_frenzy_charge_chance_pct"] == pytest.approx(100.0)

    # 2. Cultivated lines via strict item_model.parse_mod_line.
    loc: dict[str, float] = {}
    glob: dict[str, float] = {}
    im.parse_mod_line("50% chance to gain an additional random Charge when you gain a Charge", False, False, loc, glob)
    im.parse_mod_line("-36% reduced Endurance, Frenzy and Power Charge Duration", False, False, loc, glob)
    im.parse_mod_line(
        "Skills have 14% chance to not remove Charges but still count as consuming them", False, False, loc, glob
    )
    assert glob["extra_frenzy_charge_chance_pct"] == pytest.approx(50.0 / 3.0)
    assert glob["charge_duration_inc"] == pytest.approx(36.0)
    assert glob["charge_retain_chance_pct"] == pytest.approx(14.0)

    # 3. Verify gear_stats["charge_retain_chance_pct"] is consumed in sim.py (not ignored).
    st0 = _load_maa_stage("Chase")
    st0.skills = (
        sim.EquippedSkill("Eviscerate", ("Close Combat II",), 20, 20, frozenset({1}), "clear", True),
        sim.EquippedSkill("Engage", ("Rapid Attacks II",), 20, 20, frozenset({3}), "utility", True),
    )
    st0 = _dual_greentusk_state(st0, engage_supports=("Rapid Attacks II",))
    st_ret = copy.deepcopy(st0)
    am = copy.copy(st_ret.items["Amulet1"])
    am.computed_global = {**am.computed_global, "charge_retain_chance_pct": 90.0}
    st_ret.items = {**st_ret.items, "Amulet1": am}
    r0 = sim.evaluate_build_state(st0)
    r_ret = sim.evaluate_build_state(st_ret)
    assert r_ret.clear.dps > r0.clear.dps


def test_rending_dash_charge_profusion_ii_wired() -> None:
    st_base = _load_maa_stage("Chase")
    st_base.items = {k: v for k, v in st_base.items.items() if k not in ("Weapon3", "Offhand3")}
    st_base.skills = (
        sim.EquippedSkill("Eviscerate", ("Close Combat II",), 20, 20, frozenset({1}), "clear", True),
        sim.EquippedSkill("Rending Dash", (), 20, 20, frozenset({1, 2}), "utility", True),
    )
    st_cp = copy.deepcopy(st_base)
    st_cp.skills = (
        sim.EquippedSkill("Eviscerate", ("Close Combat II",), 20, 20, frozenset({1}), "clear", True),
        sim.EquippedSkill("Rending Dash", ("Charge Profusion II",), 20, 20, frozenset({1, 2}), "utility", True),
    )
    r_base = sim.evaluate_build_state(st_base)
    r_cp = sim.evaluate_build_state(st_cp)
    assert r_cp.clear.dps > r_base.clear.dps


def test_seed_ws_split_tight_deadline_covers_mid_and_max_sizes() -> None:
    import time

    res = opt.UnifiedBuildResults.load_json("builds/chayula_dagger_en/chayula_dagger_unified_results.json")
    st = res.stage("Late").state
    graph, ns = opt._preparsed_tree_node_stats(
        st.spec.class_name, st.ascendancy_id, st.spec.tree_root, st.spec.build_id, st.spec.allowed_weapon_classes
    )[:2]
    ws_cap = opt.ws_point_cap_for_stage(st.stage, st.asc_nodes)
    eff_budget = sim.effective_passive_budget(st.stage, st.asc_nodes, graph)
    clr_w, bos_w = opt._compute_ws_context_node_weights(st, graph, ns, frozenset())
    t0 = time.perf_counter()
    cands = ets.seed_ws_split_from_peel_and_dp(
        st.shared_nodes,
        st.ws1_nodes,
        st.ws2_nodes,
        graph,
        st.spec.tree_root,
        clr_w,
        bos_w,
        eff_budget,
        max_ws_points=ws_cap,
        required_shared=set(st.jewels.keys()),
        hygiene_fn=None,
        deadline=t0 + 2.0,
    )
    assert cands
    distinct = sorted({max(len(w1), len(w2)) for _, w1, w2 in cands})
    assert len(distinct) >= 4, f"Expected >=4 distinct split sizes under 2s deadline, got {distinct}"
    assert any(sz <= 16 for sz in distinct), f"Expected mid-sized split <=16 under 2s deadline, got {distinct}"
    assert max(len(cands[0][1]), len(cands[0][2])) == distinct[-1]
