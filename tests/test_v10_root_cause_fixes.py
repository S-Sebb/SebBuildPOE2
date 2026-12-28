"""Focused regression tests for v10 root-cause unified engine fixes.

Covers:
  1. `_repair_stage_attributes` never wipes Spirit/Herald/Banner skills or CI `Ghost Dance`
     for a soft `< 12` attribute margin (or zero-margin legal state / non-attr illegality),
     and NEVER drops CI `Ghost Dance` when `max_es > 0`.
  2. Step 0 Spirit over-reservation repair in `_optimize_spirit_and_persistent_supports` unpacks
     `(drops, state, res)` as a 3-tuple cleanly without `ValueError`.
  3. `Kalandra's Touch` (`base_name="Ring"`, `req_lv=1`) is exempted from `BASE_ITEM_CORRUPTION`
     in `audit.py`, while non-Kalandra stub `"Ring"` bases in endgame still trigger it.
  4. Bounded-respec transition (`Early`, `max_respec_from_prev=10`) preserves `prev_ws1`/`prev_ws2`
     within `ws_cap` so `_optimize_passive_tree` stays within `<= 10` respec points.
  5. Flat-objective tie-break in `solve_global_passive_tree` strictly prefers positive-Jacobian
     nodes over `-0.0028` zero-impact nodes, and `_make_seed_state` keeps `sh` at `prev_sh`
     without pre-filling new stage points via `_node_weights_fallback`.
  6. Rare ring suffix assembly skips dead `phys_mana_leech` on elemental-dominant (`tri_ele_crit`)
     weapons unless Chaos-leech (`Original Sin` / `Sap of Nightmares 25781`) is active.
"""

from __future__ import annotations

import copy
from dataclasses import replace

from sebbuild_poe2.core import exact_tree_solver as ets
from sebbuild_poe2.core import tree_graph as tg
from sebbuild_poe2.unified import audit, sim, specs
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import optimizer as opt


def _monk_late_base_state() -> sim.BuildState:
    spec = specs.MONK_DAGGER_SPEC
    stage = spec.stage("Late")
    st, graph, _, _ = opt._make_seed_state(spec, stage, None, opt.OptimizerConfig.fast())
    # Allocate a small valid connected shared tree + CI keystone for testing
    root = spec.tree_root
    nbs = list(graph.adj[root])
    sh = [nbs[0]]
    st = copy.copy(st)
    st.shared_nodes = tuple(sh)
    st.items = opt._assemble_stage_items(
        spec,
        stage,
        archetype="ev_es",
        weapon_base="Hexed Blade",
        dual_wield=True,
        weapon_style="tri_ele_crit",
        ci_es_mode=True,
    )
    st.skills = (
        sim.EquippedSkill(
            "Shadow Assault", ("Close Combat II", "Rapid Attacks II"), 16, 20, frozenset({1, 2}), "boss", True
        ),
        sim.EquippedSkill("Blade of Night", ("Elemental Armament II",), 16, 20, frozenset({1, 2}), "clear", True),
        sim.EquippedSkill("Herald of Ice", (), 16, 20, frozenset({1, 2}), "herald", True),
        sim.EquippedSkill("Wind Dancer", (), 16, 20, frozenset({1, 2}), "spirit", True),
        sim.EquippedSkill("Ghost Dance", (), 16, 20, frozenset({1, 2}), "spirit", True),
    )
    return st


def test_repair_stage_attributes_preserves_spirit_and_ci_ghost_dance() -> None:
    cfg = opt.OptimizerConfig.fast()
    st = _monk_late_base_state()
    # Add CI node into shared_nodes (via synthetic graph check in _repair_stage_attributes)
    # and verify on a real state with soft attribute margin (< 10 buffer) or zero margin.
    # Give enough stats via a ring/amulet so state is legal with tight margin, or even illegal.
    st_ci = copy.copy(st)
    st_ci.shared_nodes = (*st.shared_nodes, sim.KS_CHAOS_INOCULATION)
    # Set gem levels to fit attributes closely so _attr_margin_deficit > 0 (soft < 10 buffer)
    r0 = sim.evaluate_build_state(st_ci)
    cs, cd, ci = opt._min_ws_attrs(r0)
    # Fit gem levels so attributes are legal (margin >= 0) with small soft margin (< 10)
    st_fit = opt._fit_gem_levels_to_attrs(st_ci, cur_s=cs, cur_d=cd, cur_i=ci, margin=0)
    st_fit.travel_map = opt._plan_travel_map_for_state(st_fit, attr_safety_margin=0)
    r_fit = sim.evaluate_build_state(st_fit)
    assert r_fit.ws1_stats.max_es > 0.0

    # Even if margin is 0 or < 10 (or even if another non-attr violation exists),
    # _repair_stage_attributes MUST NOT drop Ghost Dance or wipe Spirit/Herald skills!
    repaired_st, _ = opt._repair_stage_attributes(st_fit, "ev_es", cfg, None)
    kept_names = {eq.name for eq in repaired_st.skills}
    assert "Ghost Dance" in kept_names
    assert "Herald of Ice" in kept_names
    assert "Wind Dancer" in kept_names

    # Even under a hard attribute shortfall (high-level primary gem exceeding current attrs),
    # CI Ghost Dance (max_es > 0) MUST NEVER be dropped by _repair_stage_attributes!
    st_hard = copy.copy(st_fit)
    st_hard.skills = tuple(
        replace(eq, gem_lv=20) if eq.name in ("Shadow Assault", "Ghost Dance") else eq for eq in st_fit.skills
    )
    rep_hard_st, _ = opt._repair_stage_attributes(st_hard, "ev_es", cfg, None)
    assert "Ghost Dance" in {eq.name for eq in rep_hard_st.skills}


def test_step0_spirit_overreservation_drop_unpacks_3_tuple_cleanly() -> None:
    cfg = opt.OptimizerConfig.fast()
    st = _monk_late_base_state()
    # Overload Spirit > 100 using bare persistent Spirit skills (no persistent supports to strip)
    # so Step 0 hits the `else:` skill-drop branch (`vals = [(d_, s_, r_) ...]`).
    st_over = copy.copy(st)
    # Remove any +Spirit amulet by using a plain Rare Lapis Amulet? No, Rare Amulet has +Spirit,
    # so equip 6 x 30+ Spirit skills (> 180 Spirit > max possible ~150 Spirit).
    st_over.skills = (
        sim.EquippedSkill("Shadow Assault", ("Close Combat II",), 10, 20, frozenset({1, 2}), "boss", True),
        sim.EquippedSkill("Blade of Night", ("Elemental Armament II",), 10, 20, frozenset({1, 2}), "clear", True),
        sim.EquippedSkill("Herald of Ice", (), 10, 20, frozenset({1, 2}), "herald", True),
        sim.EquippedSkill("Herald of Thunder", (), 10, 20, frozenset({1, 2}), "herald", True),
        sim.EquippedSkill("Wind Dancer", (), 10, 20, frozenset({1, 2}), "spirit", True),
        sim.EquippedSkill("Ghost Dance", (), 10, 20, frozenset({1, 2}), "spirit", True),
        sim.EquippedSkill("Combat Frenzy", (), 10, 20, frozenset({1, 2}), "spirit", True),
        sim.EquippedSkill("Attrition", (), 10, 20, frozenset({1, 2}), "spirit", True),
    )
    r_pre = sim.evaluate_build_state(st_over)
    assert not r_pre.spirit_ledger.is_legal, "Expected initial Spirit over-reservation for Step 0 test"

    # Must NOT raise ValueError: not enough values to unpack (expected 3, got 2)
    st_fixed, r_fixed = opt._optimize_spirit_and_persistent_supports(st_over, cfg)
    assert r_fixed.spirit_ledger.is_legal
    assert r_fixed.spirit_ws2.is_legal
    assert any(eq.role in ("spirit", "herald", "banner") for eq in st_fixed.skills)


def test_audit_exempts_kalandras_touch_ring_base() -> None:
    spec = specs.MONK_DAGGER_SPEC
    stage = spec.stage("Chase")
    st, _, _, _ = opt._make_seed_state(spec, stage, None, opt.OptimizerConfig.fast())
    kt = next(u for u in cat.legal_uniques_for_stage("Ring2", stage, spec) if u.name == "Kalandra's Touch").builder(
        stage.tier
    )
    assert kt.base_name == "Ring"
    assert kt.req_lv == 1

    st_kt = copy.copy(st)
    st_kt.items = {**st.items, "Ring2": kt}
    res_kt = sim.evaluate_build_state(st_kt)
    sr_kt = opt.UnifiedStageResult(stage.stage_num, stage.name, st_kt, res_kt)
    findings_kt: list[audit.AuditFinding] = []
    audit._audit_pillar_1_legality(sr_kt, res_kt, findings_kt)
    assert not any(f.code == "BASE_ITEM_CORRUPTION" and "Kalandra's Touch" in f.message for f in findings_kt), (
        f"Kalandra's Touch should be exempted from BASE_ITEM_CORRUPTION: {findings_kt}"
    )

    # Verify a non-Kalandra stub "Ring" base in endgame STILL triggers BASE_ITEM_CORRUPTION
    stub_ring = copy.deepcopy(kt)
    stub_ring.name = "Corrupt Stub Ring"
    st_stub = copy.copy(st)
    st_stub.items = {**st.items, "Ring2": stub_ring}
    res_stub = sim.evaluate_build_state(st_stub)
    sr_stub = opt.UnifiedStageResult(stage.stage_num, stage.name, st_stub, res_stub)
    findings_stub: list[audit.AuditFinding] = []
    audit._audit_pillar_1_legality(sr_stub, res_stub, findings_stub)
    assert any(f.code == "BASE_ITEM_CORRUPTION" and "Corrupt Stub Ring" in f.message for f in findings_stub)


def test_bounded_respec_early_preserves_prev_ws_split_within_cap() -> None:
    spec = specs.MONK_DAGGER_SPEC
    act6 = spec.stage("Act 6")
    early = spec.stage("Early")
    assert early.max_respec_from_prev == 10

    cfg = opt.OptimizerConfig.fast()
    st_a6, graph, _, _ = opt._make_seed_state(spec, act6, None, cfg)
    # Construct a legal Act 6 tree with 6+6 WS split (12 WS nodes total -> wiping them would burn 12 > 10 respec!)
    eff_a6 = opt._eff_passive_budget(act6, st_a6.asc_nodes, graph)
    ws_cap_a6 = opt.ws_point_cap_for_stage(act6, st_a6.asc_nodes)
    assert ws_cap_a6 >= 6

    root = spec.tree_root
    # BFS grow a clean shared backbone of size (eff_a6 - 6), then 2 disjoint 6-node branches off it
    # Using exact_tree_solver hygiene helper to guarantee valid tree + 6/6 WS split
    ns_zero = {nid: 1.0 for nid in graph.eff_nodes}
    sh_a6 = opt._enforce_clean_hygiene(
        [],
        graph,
        root,
        eff_a6 - 6,
        ns_zero,
        forbidden_nodes=set(opt.scoring.BANNED_PLAYFEEL_KEYSTONES),
    )
    sh_set = set(sh_a6)
    # Grow 6-node ws1 branch and 6-node ws2 branch cleanly from sh_set
    w1_full = opt._enforce_clean_hygiene(
        list(sh_a6),
        graph,
        root,
        len(sh_a6) + 6,
        ns_zero,
        required_nodes=sh_a6,
        forbidden_nodes=set(opt.scoring.BANNED_PLAYFEEL_KEYSTONES),
    )
    ws1_a6 = tuple(n for n in w1_full if n not in sh_set)
    w2_full = opt._enforce_clean_hygiene(
        list(sh_a6),
        graph,
        root,
        len(sh_a6) + 6,
        ns_zero,
        required_nodes=sh_a6,
        forbidden_nodes=set(opt.scoring.BANNED_PLAYFEEL_KEYSTONES) | set(ws1_a6),
    )
    ws2_a6 = tuple(n for n in w2_full if n not in sh_set)
    assert len(ws1_a6) == 6 and len(ws2_a6) == 6

    st_a6 = copy.copy(st_a6)
    st_a6.shared_nodes = tuple(sh_a6)
    st_a6.ws1_nodes = ws1_a6
    st_a6.ws2_nodes = ws2_a6
    st_a6.skills = (
        sim.EquippedSkill("Shadow Assault", (), 10, 0, frozenset({1, 2}), "boss", True),
        sim.EquippedSkill("Blade of Night", (), 10, 0, frozenset({1, 2}), "clear", True),
    )
    st_a6.travel_map = opt._plan_travel_map_for_state(st_a6)
    res_a6 = sim.evaluate_build_state(st_a6)
    prev_res = opt.UnifiedStageResult(act6.stage_num, act6.name, st_a6, res_a6)

    # 1) _make_seed_state on Early must NOT pre-fill sh with _node_weights_fallback(ns)!
    seed_e, _, _, _ = opt._make_seed_state(spec, early, prev_res, cfg)
    assert seed_e.shared_nodes == tuple(sh_a6)
    assert seed_e.ws1_nodes == ws1_a6
    assert seed_e.ws2_nodes == ws2_a6

    # 2) _optimize_passive_tree on Early (bounded max_respec=10) must preserve prev WS split and keep respec <= 10!
    seed_e.skills = st_a6.skills
    opt_st, _, _, _ = opt._optimize_passive_tree(
        seed_e,
        replace(cfg, dp_iters=1, dp_max_real_evals=4),
        prev_result=prev_res,
        do_local_polish=False,
    )
    respec_used = opt._total_stage_respec(prev_res.state, opt_st)
    assert respec_used <= int(early.max_respec_from_prev), (
        f"Early bounded transition exceeded respec cap: {respec_used} > {early.max_respec_from_prev} "
        f"(ws1={len(opt_st.ws1_nodes)}, ws2={len(opt_st.ws2_nodes)})"
    )
    assert len(opt_st.ws1_nodes) > 0 and len(opt_st.ws2_nodes) > 0


def test_solve_global_passive_tree_breaks_flat_ties_by_jacobian_weight() -> None:
    # Build a small synthetic graph where root "0" connects to:
    #   "1" (core node), "2" (dead zero-impact node with -0.0028 Jacobian weight),
    #   "3" (positive-Jacobian node with inc_phys +20 -> positive Jacobian weight).
    # Real objective is flat (constant 10.0) across {"1", "2"} and {"1", "3"},
    # while delta_fn reports positive boss DPS sensitivity to `inc_phys` and 0 to `dead_stat`.
    g = tg.TreeGraph.__new__(tg.TreeGraph)
    g.adj = {
        "0": ("1",),
        "1": ("0", "2", "3"),
        "2": ("1",),
        "3": ("1",),
    }
    g.eff_nodes = {
        "0": {"name": "Root"},
        "1": {"name": "Core", "isNotable": True},
        "2": {"name": "DeadZeroImpact", "isNotable": True},
        "3": {"name": "LivePositive", "isNotable": True},
    }
    g.unlock_prereqs = {}
    g.roots = ("0",)
    node_stats = {
        "1": {"inc_phys": 10.0},
        "2": {"dead_unreferenced_stat": 40.0},
        "3": {"inc_phys": 20.0},
    }

    def _eval_tree(nodes: list[str]) -> tuple[float, dict[str, object]]:
        # Flat objective tie (dObj = 0.0) between ["1", "2"] and ["1", "3"]!
        return (10.0, {"nodes": list(nodes)})

    def _make_delta(_base_nodes: list[str]):
        def _delta(dm):
            mult = 1.0 + 0.01 * float(dm.get("inc_phys", 0.0))
            return {
                "boss": 100.0 * mult,
                "clear": 100.0 * mult,
                "exp_clear": 100.0 * mult,
                "pool": 1000.0,
                "ehp": 5000.0,
                "mana": 1.0,
            }

        return _delta

    # Warm-start with the poisoned dead node ["1", "2"]: solver MUST replace "2" (-0.0028) with "3" (>0) on flat tie!
    res = ets.solve_global_passive_tree(
        g,
        "0",
        budget=2,
        node_stats=node_stats,
        eval_tree_fn=_eval_tree,
        make_stat_delta_eval_fn=_make_delta,
        initial_nodes=["1", "2"],
        max_iters=1,
        pareto_profile="fast",
        do_local_polish=True,
    )
    assert res.node_weights["2"] < 0.0
    assert res.node_weights["3"] > 0.0
    assert set(res.nodes) == {"1", "3"}, f"Expected dead node '2' replaced by positive '3', got {res.nodes}"


def test_rare_ring_skips_dead_phys_mana_leech_on_ele_dominant_weapons() -> None:
    spec = specs.MONK_DAGGER_SPEC
    chase = spec.stage("Chase")

    # Elemental-dominant tri_ele_crit WITHOUT Original Sin / Sap of Nightmares -> NO dead phys_mana_leech!
    items_ele = opt._assemble_stage_items(
        spec,
        chase,
        archetype="ev_es",
        weapon_base="Hexed Blade",
        dual_wield=True,
        need_mana_leech=True,
        weapon_style="tri_ele_crit",
        ci_es_mode=True,
        chaos_mana_leech_active=False,
    )
    assert float(items_ele["Ring1"].computed_global.get("phys_mana_leech", 0.0) or 0.0) == 0.0
    assert float(items_ele["Ring2"].computed_global.get("phys_mana_leech", 0.0) or 0.0) == 0.0
    assert float(items_ele["Ring1"].computed_global.get("mana_regen_pct", 0.0) or 0.0) > 0.0

    # Direct catalog call also skips dead phys_mana_leech on tri_ele_crit unless allow_chaos_mana_leech=True
    ring_ele_direct = cat.build_stage_rare_item(
        "Ring1",
        "Biostatic Ring",
        chase,
        "ev_es",
        suffix_tags=("all_ele_res", "mana_leech", "fire_res"),
        weapon_style="tri_ele_crit",
        ci_es_mode=True,
    )
    assert float(ring_ele_direct.computed_global.get("phys_mana_leech", 0.0) or 0.0) == 0.0

    # With Original Sin (Chaos-leech active) -> Ring1 DOES get phys_mana_leech for Sap of Nightmares (25781)!
    items_osin = opt._assemble_stage_items(
        spec,
        chase,
        archetype="ev_es",
        weapon_base="Hexed Blade",
        dual_wield=True,
        unique_overrides={"Ring2": "Original Sin"},
        need_mana_leech=True,
        weapon_style="tri_ele_crit",
        ci_es_mode=True,
        chaos_mana_leech_active=True,
    )
    assert float(items_osin["Ring1"].computed_global.get("phys_mana_leech", 0.0) or 0.0) > 0.0
