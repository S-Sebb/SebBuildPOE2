"""Regression tests for v20b optimizer, gear_synth, and tree solver fixes."""

from __future__ import annotations

import copy
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from sebbuild_poe2.core import exact_tree_solver as ets
from sebbuild_poe2.core import gem_meta as gm
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import gear_synth as gs
from sebbuild_poe2.unified import optimizer as opt
from sebbuild_poe2.unified import sim
from sebbuild_poe2.unified.specs import get_build_spec


def test_gem_level_probes_shadow_isolation_and_chase_amulet_synthesis() -> None:
    """Real gem-level probing returns non-zero melee/all weights, zero spell weight, isolates shadows, and rolls DPS Amulet."""
    repo_root = Path(__file__).resolve().parents[1]
    res_path = repo_root / "builds" / "unified_maa_sword_zh_tw" / "maa_sword_unified_results.json"
    ubr = opt.UnifiedBuildResults.load_json(res_path)
    st = copy.deepcopy(ubr.stage("chase").state)
    # Keep pure melee/attack skills (ensure no spell skills) so spell_gem_lv is strictly 0.0.
    st.skills = tuple(eq for eq in st.skills if eq.enabled and not cat.load_skill_spec(eq.name).is_spell)
    res = sim.evaluate_build_state(st)

    sw, _sh = opt._compute_gear_stat_weights_and_shadows(st, res, st.stage)

    assert sw["melee_gem_lv"] > 0.01
    assert sw["all_gem_lv"] > 0.01
    assert sw["all_skill_lv"] == pytest.approx(sw["all_gem_lv"])
    assert sw["spell_gem_lv"] == 0.0

    # Verify constraint_shadows["all_attrs"] never leaks into stat_weights["all_attrs"] even with a strong attr deficit.
    res_low_attr = copy.copy(res)
    res_low_attr.ws1_stats = copy.copy(res.ws1_stats)
    res_low_attr.ws2_stats = copy.copy(res.ws2_stats)
    res_low_attr.ws1_stats.strength = 10
    res_low_attr.ws2_stats.strength = 10
    sw_d, sh_d = opt._compute_gear_stat_weights_and_shadows(st, res_low_attr, st.stage)
    assert sh_d["all_attrs"] > 0.0
    pure_attr_sum = float(sw_d.get("str", 0.0)) + float(sw_d.get("dex", 0.0)) + float(sw_d.get("int", 0.0))
    assert sw_d["all_attrs"] == pytest.approx(pure_attr_sum)
    assert sw_d["all_attributes"] == pytest.approx(pure_attr_sum)
    assert sw_d["all_attrs"] == pytest.approx(sw["all_attrs"])
    assert sw_d["all_attrs"] < sh_d["all_attrs"]

    # Synthesizing a Chase Solar Amulet in DPS focus mode rolls +Melee Skills and/or Crit Multi (not 3 attr suffixes).
    amu = gs.synthesize_optimal_rare(
        "Amulet1",
        cat.get_base_def("Solar Amulet"),
        st.stage,
        sw,
        constraint_shadows=_sh,
        focus_mode="dps",
    )
    texts = [a.text for a in amu.affixes]
    has_melee_lv = any("to Level of all Melee Skills" in t for t in texts)
    has_crit_multi = any("Critical Damage Bonus" in t for t in texts)
    attr_suffix_cnt = sum(
        1
        for t in texts
        if any(tok in t for tok in ("to Strength", "to Dexterity", "to Intelligence", "to all Attributes"))
    )
    assert has_melee_lv, f"Expected +to Level of all Melee Skills on Chase DPS Amulet, got: {texts}"
    assert has_crit_multi, f"Expected Critical Damage Bonus on Chase DPS Amulet, got: {texts}"
    assert attr_suffix_cnt < 3, f"Chase DPS Amulet must not roll 3 attribute suffixes, got: {texts}"


def test_restore_gem_levels_equips_laviangas_spirits_on_mana_unsustainable() -> None:
    """_restore_gem_levels b4 swaps ManaFlask1 to Lavianga's Spirits when mana blocks a primary Chase skill upgrade."""
    repo_root = Path(__file__).resolve().parents[1]
    res_path = repo_root / "builds" / "unified_maa_sword_zh_tw" / "maa_sword_unified_results.json"
    ubr = opt.UnifiedBuildResults.load_json(res_path)
    st = copy.deepcopy(ubr.stage("chase").state)

    lesser_mf = im.LiteralItem(
        slot="ManaFlask1",
        rarity="Magic",
        name="Lesser Mana Flask",
        base_name="Lesser Mana Flask",
        ilvl=80,
        quality=0,
    )
    cat.finalize_unified_item(lesser_mf)

    items = {**st.items, "ManaFlask1": lesser_mf}
    for sl, it in list(items.items()):
        if it.computed_global.get("phys_mana_leech", 0.0) > 0.0:
            it2 = copy.copy(it)
            it2.computed_global = {k: v for k, v in it.computed_global.items() if "leech" not in k}
            items[sl] = it2
    # Bump Amulet1 life slightly so swapping ManaFlask1 to Lavianga's Spirits stays above Chase EHP floor,
    # isolating boss mana as the sole constraint.
    am_base = copy.copy(items["Amulet1"])
    am_base.computed_global = {
        **am_base.computed_global,
        "life_flat": am_base.computed_global.get("life_flat", 0.0) + 150.0,
    }
    items["Amulet1"] = am_base
    st_base = copy.copy(st)
    st_base.items = items
    # Keep clear skill at its legal min level so boss mana is the sole constraint; strip mana-bypass supports from boss.
    st_base.skills = tuple(
        replace(e, supports=tuple(s for s in e.supports if s not in ("Atalui's Bloodletting", "Lifetap", "Defy II")))
        if e.role == "boss"
        else (replace(e, gem_lv=gm.get_gem_meta(e.name).min_level) if e.role == "clear" else e)
        for e in st_base.skills
    )
    st_base.campaign_choices = replace(
        st_base.campaign_choices, goddess_of_justice="mana_flask", venom_draught="clarity"
    )
    lav_u = next(
        u
        for u in cat.legal_uniques_for_stage("ManaFlask1", st_base.stage, st_base.spec)
        if u.name == "Lavianga's Spirits"
    )

    # Locate the exact mana_flat operating point where Magic flask fails lv21 boss mana while Lavianga's Spirits passes.
    lo_fm, hi_fm = 0.0, 4000.0
    st_hi_magic: sim.BuildState | None = None
    for _ in range(18):
        mid = 0.5 * (lo_fm + hi_fm)
        am = copy.copy(st_base.items["Amulet1"])
        am.computed_global = {**am.computed_global, "mana_flat": mid}
        cand_m = copy.copy(st_base)
        cand_m.items = {**st_base.items, "Amulet1": am}
        r_m = sim.evaluate_build_state(cand_m)
        cand_l = copy.copy(cand_m)
        cand_l.items = {**cand_m.items, "ManaFlask1": lav_u.builder(st_base.stage.tier)}
        r_l = sim.evaluate_build_state(cand_l)
        if (not r_m.legal) and any("mana unsustainable" in v for v in r_m.violations) and r_l.legal:
            st_hi_magic = cand_m
            break
        if not r_l.legal:
            lo_fm = mid
        else:
            hi_fm = mid

    assert st_hi_magic is not None, "Failed to find Magic-fails / Lavianga-passes mana threshold"
    boss_name = next(e.name for e in st_hi_magic.skills if e.enabled and e.role == "boss")
    st_lo = copy.copy(st_hi_magic)
    st_lo.skills = tuple(replace(e, gem_lv=16) if e.name == boss_name else e for e in st_hi_magic.skills)
    r_lo = sim.evaluate_build_state(st_lo)
    assert r_lo.legal is True

    out_st, out_res = opt._restore_gem_levels(st_lo, r_lo)
    assert out_res.legal is True
    assert out_st.items["ManaFlask1"].name == "Lavianga's Spirits"
    out_boss_lv = next(e.gem_lv for e in out_st.skills if e.name == boss_name)
    assert out_boss_lv == 21


def test_repair_item_rarity_preserves_original_sin_ring2() -> None:
    """_repair_item_rarity upgrades Rare armour/ring slots first and preserves Unique Original Sin in Ring2."""
    repo_root = Path(__file__).resolve().parents[1]
    res_path = repo_root / "builds" / "unified_maa_sword_zh_tw" / "maa_sword_unified_results.json"
    ubr = opt.UnifiedBuildResults.load_json(res_path)
    st = copy.deepcopy(ubr.stage("chase").state)

    osin_u = next(u for u in cat.legal_uniques_for_stage("Ring2", st.stage, st.spec) if u.name == "Original Sin")
    st.items["Ring2"] = osin_u.builder(st.stage.tier)
    # Strip rarity from Rare slots so we sit strictly below the 100% Chase floor, and re-cap resistances cleanly.
    for slot in ("Amulet1", "Ring1", "Helm1", "Gloves1", "Boots1"):
        it = st.items.get(slot)
        if it is None or it.rarity != "Rare":
            continue
        c_it = copy.copy(it)
        c_it.affixes = [a for a in it.affixes if "rarity" not in a.text.lower()]
        cat.finalize_unified_item(c_it)
        st.items[slot] = c_it
    st = opt._repair_late_resistances(st, "ev_es")
    r0 = sim.evaluate_build_state(st)
    assert r0.equip_item_rarity_pct < 100.0
    assert st.items["Ring2"].name == "Original Sin"

    cfg = opt.OptimizerConfig.full(max_workers=2, use_live_pob_feedback=False)
    rep_st, rep_res = opt._repair_item_rarity(st, r0, cfg)
    assert rep_res.equip_item_rarity_pct >= 100.0
    assert rep_st.items["Ring2"].name == "Original Sin"
    assert rep_st.items["Ring2"].rarity == "Unique"


def test_solve_global_passive_tree_socket_value_mult_boosts_socket_weights() -> None:
    """solve_global_passive_tree(..., socket_value_mult=3.0) runs cleanly and scales jewel socket weights above 1.0."""
    spec = get_build_spec("monk_dagger")
    stage = spec.stage("chase")
    cfg = opt.OptimizerConfig.fast()
    _st, graph, node_stats, _arch = opt._make_seed_state(spec, stage, None, cfg)
    root = str(spec.tree_root)
    budget = 25

    def _eval_tree(nodes: list[str]) -> tuple[float, dict[str, Any]]:
        score = sum(
            float(node_stats.get(n, {}).get("inc_phys", 0.0)) * 0.01
            + (0.5 if graph.eff_nodes.get(n, {}).get("isJewelSocket") else 0.0)
            for n in nodes
        )
        return score, {}

    def _make_delta(_base_nodes: list[str]):
        base = {"boss": 1000.0, "clear": 1000.0, "exp_clear": 1000.0, "pool": 2000.0, "ehp": 5000.0, "mana": 1.0}

        def _delta(dm: dict[str, float]) -> dict[str, float]:
            if not dm:
                return base
            bump = 1.0 + 0.01 * sum(float(v) for v in dm.values())
            return {**base, "boss": base["boss"] * bump, "clear": base["clear"] * bump}

        return _delta

    res_lo = ets.solve_global_passive_tree(
        graph,
        root,
        budget,
        node_stats,
        _eval_tree,
        _make_delta,
        max_iters=1,
        pareto_profile="fast",
        max_real_evals_per_iter=8,
        do_local_polish=False,
        socket_value_mult=1.0,
    )
    res_hi = ets.solve_global_passive_tree(
        graph,
        root,
        budget,
        node_stats,
        _eval_tree,
        _make_delta,
        max_iters=1,
        pareto_profile="fast",
        max_real_evals_per_iter=8,
        do_local_polish=False,
        socket_value_mult=3.0,
    )

    assert len(res_lo.nodes) == budget
    assert len(res_hi.nodes) == budget
    sock_nids = [nid for nid, nd in graph.eff_nodes.items() if nd.get("isJewelSocket") and nid in res_lo.node_weights]
    assert sock_nids
    sample_sock = sock_nids[0]
    assert res_hi.node_weights[sample_sock] > res_lo.node_weights[sample_sock] * 2.5


def test_optimize_passive_tree_reserves_ws_split_time_on_tight_deadline(monkeypatch: Any) -> None:
    """_optimize_passive_tree in full mode reserves ~6s for WS split when deadline > 14s and passes socket_value_mult."""
    spec = get_build_spec("monk_dagger")
    chase = spec.stage("chase")
    cfg = replace(opt.OptimizerConfig.full(), max_workers=1, enable_ws_split=True, dp_iters=1)
    st, _g, _ns, _arch = opt._make_seed_state(spec, chase, None, cfg)

    captured_kw: list[dict[str, Any]] = []

    def _stub_solve(g, rt, budget, node_stats, eval_tree_fn, make_delta, **kw):
        captured_kw.append(dict(kw))
        init = list(kw.get("initial_nodes") or [])
        return ets.GlobalTreeSolveResult(
            nodes=init,
            score=0.0,
            meta={},
            jacobian={},
            node_weights={str(n): 1.0 for n in g.eff_nodes},
            stats={},
        )

    def _stub_ws(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(ets, "solve_global_passive_tree", _stub_solve)
    monkeypatch.setattr(ets, "solve_ws_split_exact", _stub_ws)

    dl = time.perf_counter() + 20.0
    opt._optimize_passive_tree(st, cfg, do_local_polish=False, deadline=dl)

    assert len(captured_kw) == 1
    assert captured_kw[0]["socket_value_mult"] == pytest.approx(3.0)
    assert captured_kw[0]["deadline"] is not None
    assert captured_kw[0]["deadline"] <= dl - 5.5
    assert captured_kw[0]["deadline"] >= dl - 6.5
