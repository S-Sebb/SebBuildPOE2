"""Focused regression tests for v12 core tree solver, graph, polish, parser, bridge, and audit fixes."""

from __future__ import annotations

import ctypes
import dataclasses
import json
from pathlib import Path

import pytest

from sebbuild_poe2.core import exact_polish as ep
from sebbuild_poe2.core import exact_tree_solver as ets
from sebbuild_poe2.core import passive_stat_bridge as psb
from sebbuild_poe2.core import tree_audit as ta
from sebbuild_poe2.core import tree_graph as tg_mod
from sebbuild_poe2.core import tree_parser as tp
from sebbuild_poe2.core.tree_graph import TreeGraph


def _make_graph(
    adj: dict[str, tuple[str, ...]],
    eff_nodes: dict[str, dict],
    *,
    root: str = "0",
    unlock_prereqs: dict[str, frozenset[str]] | None = None,
) -> TreeGraph:
    tg = TreeGraph.__new__(TreeGraph)
    tg.adj = {k: list(v) for k, v in adj.items()}
    tg.eff_nodes = eff_nodes
    tg.raw_nodes = eff_nodes
    tg.roots = {root}
    tg.unlock_prereqs = dict(unlock_prereqs or {})
    # Compute exact root_dist by BFS
    dist: dict[str, int] = {root: 0}
    queue = [root]
    for u in queue:
        for v in tg.adj.get(u, ()):
            if v not in dist:
                dist[v] = dist[u] + 1
                queue.append(v)
    tg.root_dist = dist
    return tg


def _broad_profile() -> tp.BuildArchetypeProfile:
    base = tp.INVOKER_DAGGER_PROFILE
    kw: dict[str, object] = {"name": "v12_all_broad"}
    for f in dataclasses.fields(tp.BuildArchetypeProfile):
        if isinstance(getattr(base, f.name), bool):
            kw[f.name] = True
    return dataclasses.replace(base, **kw)  # type: ignore[arg-type]


# ===========================================================================
# 1. _exact_tree_dp.cpp: reject budget > int16_t::max()
# ===========================================================================


def test_exact_tree_dp_cpp_rejects_budget_above_int16_max() -> None:
    lib = ets._load_exact_tree_dp_lib()
    if lib is None:
        pytest.skip("g++ native _exact_tree_dp.cpp library unavailable")

    n = 32768
    order = (ctypes.c_int32 * n)(*range(n))
    parent = (ctypes.c_int32 * n)(-1, *range(n - 1))
    weights = (ctypes.c_double * n)(*([1.0] * n))
    req = (ctypes.c_uint8 * n)(1, *([0] * (n - 1)))
    out_nodes = (ctypes.c_int32 * n)()
    out_count = ctypes.c_int32(-99)
    out_best = ctypes.c_double(123.0)

    rc = lib.solve_tree_knapsack_exact(
        n,
        order,
        parent,
        weights,
        req,
        32768,
        out_nodes,
        ctypes.byref(out_count),
        ctypes.byref(out_best),
    )
    assert rc == -1
    assert out_count.value == 0
    assert out_best.value <= -1e299

    out_counts = (ctypes.c_int32 * 1)(-99)
    out_bests = (ctypes.c_double * 1)(123.0)
    rc_batch = lib.solve_tree_knapsack_batch(
        n,
        order,
        parent,
        1,
        weights,
        req,
        32768,
        out_nodes,
        out_counts,
        out_bests,
    )
    assert rc_batch == -1
    assert out_counts[0] == 0
    assert out_bests[0] <= -1e299


# ===========================================================================
# 2. exact_tree_solver.py fixes
# ===========================================================================


def test_repair_tree_hygiene_max_sockets_uses_iterative_cleanup_and_preserves_req() -> None:
    # Root 0 -> 1 (attr) -> 2 (notable, req)
    # Also cycle 0 -> 3 (attr) -> 4 (attr) -> 2, and 2 -> 5 (socket1), 2 -> 6 (socket2, unlock-prereq for 7) -> 7 (req!)
    # Wait: test two cases cleanly:
    # Case A: removing excess socket 5 leaves redundant attrs 3 and 4 in a 2-attr parallel cycle to 2;
    # iterative one-at-a-time removal removes redundant attrs while keeping 2 connected and clean!
    adj = {
        "0": ("1", "3", "8"),
        "1": ("0", "2"),
        "2": ("1", "4", "5", "6"),
        "3": ("0", "4"),
        "4": ("3", "2"),
        "5": ("2",),
        "6": ("2",),
        "8": ("0",),
    }
    eff = {
        "0": {},
        "1": {"name": "SmallBridge"},
        "2": {"name": "ReqNotable", "isNotable": True},
        "3": {"name": "Attribute", "isGenericAttribute": True},
        "4": {"name": "Attribute", "isGenericAttribute": True},
        "5": {"name": "SockA", "isJewelSocket": True},
        "6": {"name": "SockB", "isJewelSocket": True},
        "8": {"name": "FillLeaf"},
    }
    tg = _make_graph(adj, eff, unlock_prereqs={"2": frozenset({"5"})})
    weights = {"1": 1.0, "2": 10.0, "3": 0.1, "4": 0.1, "5": 0.2, "6": 5.0, "8": 0.5}
    # Requiring "2" whose unlock prereq is "5" (the cheaper socket): peeling "5" makes "2" unmet -> must return None!
    res_fail = ets.repair_tree_hygiene(
        ["1", "2", "3", "4", "5", "6"],
        tg,
        "0",
        budget=3,
        node_weights=weights,
        required_nodes=["2"],
        max_sockets=1,
    )
    assert res_fail is None

    # Without unlock conflict, peeling excess socket "5" cleans redundant attr cycle (3, 4) safely and keeps req "2"
    tg_ok = _make_graph(adj, eff)
    res_ok = ets.repair_tree_hygiene(
        ["1", "2", "3", "4", "5", "6"],
        tg_ok,
        "0",
        budget=4,
        node_weights=weights,
        required_nodes=["2"],
        max_sockets=1,
    )
    assert res_ok is not None
    assert set(res_ok) == {"1", "2", "6", "8"}
    assert ta.audit_attribute_node_hygiene(res_ok, tg_ok.adj, tg_ok.eff_nodes, root="0").is_clean


def test_repair_tree_hygiene_trim_peels_attr_leaf_pair_when_no_single_leaf() -> None:
    # Root "0" has two arms, each an Attribute node leading to a single Notable:
    #   0 -> 1 (Attr) -> 2 (Notable, weight 10)
    #   0 -> 3 (Attr) -> 4 (Notable, weight 1)
    # Starting with all 4 nodes and budget=2: neither "2" nor "4" can be removed alone without leaving a
    # dead-end Attribute node, so single-leaf `leaves` is empty; fallback must peel pair (3, 4)!
    adj = {
        "0": ("1", "3"),
        "1": ("0", "2"),
        "2": ("1",),
        "3": ("0", "4"),
        "4": ("3",),
    }
    eff = {
        "0": {},
        "1": {"name": "Attribute", "isGenericAttribute": True},
        "2": {"name": "GoodNotable", "isNotable": True},
        "3": {"name": "Attribute", "isGenericAttribute": True},
        "4": {"name": "WeakNotable", "isNotable": True},
    }
    tg = _make_graph(adj, eff)
    res = ets.repair_tree_hygiene(
        ["1", "2", "3", "4"],
        tg,
        "0",
        budget=2,
        node_weights={"1": 0.0, "2": 10.0, "3": 0.0, "4": 1.0},
    )
    assert res == ["1", "2"]


def test_repair_tree_hygiene_refill_never_picks_negative_multihop_over_better_fallback_leaf() -> None:
    # Root "0" connects to:
    #   - "1": 1-hop fallback leaf with weight 0.0 (fallback_v="1", fallback_v_w=0.0)
    #   - "2": bridge small with weight -5.0 -> "3": notable with weight +1.0 (2-hop avg = -2.0 < 0.0)
    #   - "4": second 1-hop fallback leaf with weight 0.0
    adj = {
        "0": ("1", "2", "4"),
        "1": ("0",),
        "2": ("0", "3"),
        "3": ("2",),
        "4": ("0",),
    }
    eff = {
        "0": {},
        "1": {"name": "ZeroLeafA"},
        "2": {"name": "BadBridge"},
        "3": {"name": "WeakNotable", "isNotable": True},
        "4": {"name": "ZeroLeafB"},
    }
    tg = _make_graph(adj, eff)
    res_neg = ets.repair_tree_hygiene([], tg, "0", budget=2, node_weights={"1": 0.0, "2": -5.0, "3": 1.0, "4": 0.0})
    assert res_neg == ["1", "4"]

    # When 2-hop average is strictly better than fallback_v_w (e.g. (-0.5 + 2.0)/2 = +0.75 > 0.0), pick path (2, 3)!
    res_pos = ets.repair_tree_hygiene([], tg, "0", budget=2, node_weights={"1": 0.0, "2": -0.5, "3": 2.0, "4": 0.0})
    assert res_pos == ["2", "3"]


def test_phase_b_deduplicates_candidates_before_branch_eval_cap() -> None:
    # Wheel where closing node 5 makes attribute node 2 redundant, so both standard 2-for-2 branch swap
    # AND wheel-closing 2-for-2 emit the exact same candidate tree. With max_branch_evals_per_round equal
    # to the unique candidate count, deduplication prevents false truncation.
    # Tree: 0 - 1(Small) - 2(Attr) - 3(Notable), 1 - 5(Small) - 3, 0 - 4(Small), 0 - 6(Small)
    # Current alloc: {1, 2, 3, 4} (budget 4). Adding 5 closes loop 1-2-3-5 making 2 redundant -> (2, 4) -> (5, 6)
    adj = {
        "0": ("1", "4", "6"),
        "1": ("0", "2", "5"),
        "2": ("1", "3"),
        "3": ("2", "5"),
        "4": ("0",),
        "5": ("1", "3"),
        "6": ("0",),
    }
    eff = {
        "0": {},
        "1": {"name": "S1"},
        "2": {"name": "Attribute", "isGenericAttribute": True},
        "3": {"name": "N3", "isNotable": True},
        "4": {"name": "S4"},
        "5": {"name": "S5"},
        "6": {"name": "S6"},
    }
    tg = _make_graph(adj, eff)
    seen_evals: list[tuple[str, ...]] = []

    def _eval(nodes: list[str]) -> tuple[float, dict]:
        seen_evals.append(tuple(nodes))
        # Constant score so polish reaches Phase B and finishes without improving
        return (10.0, {})

    _, _, _, stats = ets.exhaustive_local_polish(
        ["1", "2", "3", "4"],
        tg,
        "0",
        _eval,
        node_weights={"1": 1.0, "2": 0.0, "3": 5.0, "4": 0.1, "5": 2.0, "6": 2.0},
        enable_branch_swaps=True,
        max_branch_size=2,
        max_branch_evals_per_round=100,
    )
    assert stats["converged"] == 1
    assert stats["truncated"] == 0
    # Every evaluated candidate tree must be unique
    assert len(seen_evals) == len(set(seen_evals))


def test_solve_global_passive_tree_rejects_illegal_initial_nodes_and_caps_to_eval() -> None:
    # Star graph off root 0 with forbidden node "1", required node "2", sockets "3","4", and smalls "5","6","7","8"
    kids = ("1", "2", "3", "4", "5", "6", "7", "8")
    adj = {"0": kids, **{k: ("0",) for k in kids}}
    eff = {
        "0": {},
        "1": {"name": "ForbNode"},
        "2": {"name": "ReqNode", "isNotable": True},
        "3": {"name": "Sock1", "isJewelSocket": True},
        "4": {"name": "Sock2", "isJewelSocket": True},
        "5": {"name": "S5"},
        "6": {"name": "S6"},
        "7": {"name": "S7"},
        "8": {"name": "S8"},
    }
    tg = _make_graph(adj, eff)
    node_stats = {k: {"inc_attack": 10.0} for k in kids}

    def _eval_tree(nodes: list[str]) -> tuple[float, dict]:
        # Deliberately give forbidden node "1" a huge score to ensure it would win if not rejected!
        bonus = 1000.0 if "1" in nodes else 0.0
        return (bonus + float(len(nodes)), {"boss_dps": 100.0, "clear_dps": 100.0, "pool": 100.0, "ehp": 100.0})

    def _delta_factory(_center: list[str]):
        def _delta(d: dict[str, float]) -> dict[str, float]:
            v = 100.0 + sum(d.values())
            return {"boss": v, "clear": v, "pool": 100.0, "ehp": 100.0, "mana": 0.0}

        return _delta

    # 1. initial_nodes containing forbidden node "1" must NEVER be installed as best_nodes
    res_forb = ets.solve_global_passive_tree(
        tg,
        "0",
        budget=2,
        node_stats=node_stats,
        eval_tree_fn=_eval_tree,
        make_stat_delta_eval_fn=_delta_factory,
        initial_nodes=["1", "2"],
        required_nodes=["2"],
        forbidden_nodes=["1"],
        max_sockets=1,
        min_sockets=1,
        max_iters=1,
        max_real_evals_per_iter=2,
        do_local_polish=False,
        pareto_profile="fast",
    )
    assert "1" not in res_forb.nodes
    assert "2" in res_forb.nodes
    assert sum(1 for n in res_forb.nodes if eff[n].get("isJewelSocket")) == 1

    # 2. initial_nodes violating max_sockets (has 2 sockets when max_sockets=1) must NEVER be installed
    res_sock = ets.solve_global_passive_tree(
        tg,
        "0",
        budget=2,
        node_stats=node_stats,
        eval_tree_fn=_eval_tree,
        make_stat_delta_eval_fn=_delta_factory,
        initial_nodes=["3", "4"],
        required_nodes=["2"],
        max_sockets=1,
        max_iters=1,
        max_real_evals_per_iter=2,
        do_local_polish=False,
        pareto_profile="fast",
    )
    assert "2" in res_sock.nodes
    assert sum(1 for n in res_sock.nodes if eff[n].get("isJewelSocket")) <= 1

    # 3. `max_real_evals_per_iter=1` strictly caps real evals even with multiple socket counts in DP candidates
    eval_calls = 0

    def _counting_eval(nodes: list[str]) -> tuple[float, dict]:
        nonlocal eval_calls
        eval_calls += 1
        return (float(len(nodes)), {"boss_dps": 100.0, "clear_dps": 100.0, "pool": 100.0, "ehp": 100.0})

    ets.solve_global_passive_tree(
        tg,
        "0",
        budget=2,
        node_stats=node_stats,
        eval_tree_fn=_counting_eval,
        make_stat_delta_eval_fn=_delta_factory,
        max_iters=1,
        max_real_evals_per_iter=1,
        do_local_polish=False,
        pareto_profile="fast",
    )
    assert eval_calls <= 1


def test_solve_ws_split_exact_required_nodes_and_truncated_convergence() -> None:
    # Star graph off root 0: shared={1, 2, 3}, frontier={4, 5, 6}
    kids = ("1", "2", "3", "4", "5", "6")
    adj = {"0": kids, **{k: ("0",) for k in kids}}
    eff = {"0": {}, **{k: {"name": f"N{k}"} for k in kids}}
    tg = _make_graph(adj, eff)

    # Peeling "1" out of shared would yield huge score, but required_nodes=["1"] must protect it!
    def _eval_prefer_peel_1(sh: list[str], w1: list[str], w2: list[str]) -> tuple[float, dict]:
        return (1000.0 if "1" not in sh else 10.0, {})

    res_req = ets.solve_ws_split_exact(
        ["1", "2", "3"],
        tg,
        "0",
        _eval_prefer_peel_1,
        clear_node_weights={"1": -50.0, "2": 1.0, "3": 1.0, "4": 10.0, "5": 10.0, "6": 10.0},
        boss_node_weights={"1": -50.0, "2": 1.0, "3": 1.0, "4": 10.0, "5": 10.0, "6": 10.0},
        max_ws_points=2,
        required_nodes=["1"],
        seed_split_budget=True,
    )
    assert "1" in res_req.shared_nodes

    # Capped max_cands_per_round (0 or 1 when >1 legal moves exist) must report converged=False
    res_zero = ets.solve_ws_split_exact(
        ["1", "2", "3"],
        tg,
        "0",
        lambda sh, w1, w2: (10.0, {}),
        max_ws_points=1,
        max_cands_per_round=0,
    )
    assert res_zero.converged is False

    res_cap1 = ets.solve_ws_split_exact(
        ["1", "2", "3"],
        tg,
        "0",
        lambda sh, w1, w2: (10.0, {}),
        max_ws_points=1,
        max_cands_per_round=1,
    )
    assert res_cap1.converged is False

    res_full = ets.solve_ws_split_exact(
        ["1", "2", "3"],
        tg,
        "0",
        lambda sh, w1, w2: (10.0, {}),
        max_ws_points=1,
        max_cands_per_round=500,
    )
    assert res_full.converged is True


def test_solve_nested_progression_dp_rejects_empty_stage_budgets() -> None:
    tg = _make_graph({"0": ("1",), "1": ("0",)}, {"0": {}, "1": {"name": "N1"}})
    with pytest.raises(ValueError, match="stage_budgets must be non-empty"):
        ets.solve_nested_progression_dp(tg, "0", [], {}, lambda _s, _n: (1.0, {}))


# ===========================================================================
# 3. tree_graph.py fixes
# ===========================================================================


def test_tree_graph_cache_keyed_by_resolved_path_and_long_re_steiner_and_default_max_dist(tmp_path: Path) -> None:
    # 1. load_raw_tree caches independently per resolved path
    p1 = tmp_path / "tree_a.json"
    p2 = tmp_path / "tree_b.json"
    p1.write_text(json.dumps({"marker": "A"}))
    p2.write_text(json.dumps({"marker": "B"}))
    assert tg_mod.load_raw_tree(p1)["marker"] == "A"
    assert tg_mod.load_raw_tree(p2)["marker"] == "B"

    # 2. Chain of 40 hops (> old hardcoded 36) from root "0" to notable "40"
    adj: dict[str, tuple[str, ...]] = {}
    eff: dict[str, dict] = {"0": {"x": 0.0, "y": 0.0}}
    for i in range(41):
        nbs = []
        if i > 0:
            nbs.append(str(i - 1))
        if i < 40:
            nbs.append(str(i + 1))
        adj[str(i)] = tuple(nbs)
        if i > 0:
            eff[str(i)] = {"name": f"N{i}", "isNotable": (i == 40), "x": float(i), "y": 0.0}
    g = _make_graph(adj, eff)

    steiner = g.re_steiner(["40"])
    assert "40" in steiner
    assert len(steiner) == 41

    # 3. PassiveTreeOptimizer default max_target_dist=None derives full tree diameter (40)
    opt_unbounded = tg_mod.PassiveTreeOptimizer(
        g,
        point_budget=40,
        eval_fn=lambda alloc: 100.0 if "40" in alloc else float(len(alloc)),
    )
    assert opt_unbounded.max_dist == 40
    assert "40" in opt_unbounded.candidates

    # Explicit integer cap is preserved
    opt_capped = tg_mod.PassiveTreeOptimizer(
        g,
        point_budget=40,
        eval_fn=lambda alloc: 100.0 if "40" in alloc else float(len(alloc)),
        max_target_dist=10,
    )
    assert opt_capped.max_dist == 10
    assert "40" not in opt_capped.candidates


# ===========================================================================
# 4. exact_polish.py fixes
# ===========================================================================


def test_audit_stage_optimality_2swap_includes_unscored_pool_and_fast_mode_complete() -> None:
    tg = _make_graph({"0": ("1",), "1": ("0",)}, {"0": {}, "1": {"name": "N1"}})
    cur_bars = {"Shadow Assault": ("Close Combat II", "Rapid Attacks II")}
    # Coupled legal pair ("Armour Break III", "Bloodlust") fails 1-swap individually (returns None)
    # but wins strongly as a 2-swap!
    pool = {
        "Shadow Assault": [
            "Close Combat II",
            "Rapid Attacks II",
            "Armour Break III",
            "Bloodlust",
            "Behead II",
        ]
    }

    def _eval(nodes, w1, w2, bars, disc):
        sups = set(bars["Shadow Assault"])
        if sups == {"Close Combat II", "Rapid Attacks II"}:
            return (100.0, {})
        if sups == {"Armour Break III", "Bloodlust"}:
            return (250.0, {})
        if "Armour Break III" in sups or "Bloodlust" in sups:
            return None  # Individually infeasible on 1-swap!
        return (90.0, {})

    aud_2swap = ep.audit_stage_optimality(
        "coupled_2swap",
        ["1"],
        cur_bars,
        tg,
        "0",
        _eval,
        candidate_pools_by_skill=pool,
        audit_passives=False,
        audit_2swap_supports=True,
        top_m_2swap=None,
    )
    assert aud_2swap.support_audit_complete is True
    assert any(set(c) == {"Armour Break III", "Bloodlust"} for _, c, _ in aud_2swap.improving_support_swaps)

    # Fast mode (`audit_2swap_supports=False`) must NOT mark `support_audit_complete=False`
    aud_1swap = ep.audit_stage_optimality(
        "fast_1swap",
        ["1"],
        cur_bars,
        tg,
        "0",
        _eval,
        candidate_pools_by_skill=pool,
        audit_passives=False,
        audit_2swap_supports=False,
    )
    assert aud_1swap.support_audit_complete is True


def test_polish_stage_forwards_required_nodes_to_ws_split_and_shared_1for1_allows_attr_bridge() -> None:
    # 1. Shared 1-for-1 swap reconnects split components through an Attribute bridge node
    # Root 0 -> 1 (Attr bridge A) -> 3 (Notable) -> 4 (WS1 leaf) / 5 (WS2 leaf)
    # Also alternative bridge 0 -> 2 (Attr bridge B) -> 3
    adj_b = {
        "0": ("1", "2"),
        "1": ("0", "3"),
        "2": ("0", "3"),
        "3": ("1", "2", "4", "5"),
        "4": ("3",),
        "5": ("3",),
    }
    eff_b = {
        "0": {},
        "1": {"name": "Attribute", "isGenericAttribute": True},
        "2": {"name": "Attribute", "isGenericAttribute": True},
        "3": {"name": "NotableHub", "isNotable": True},
        "4": {"name": "WS1Leaf"},
        "5": {"name": "WS2Leaf"},
    }
    tg_b = _make_graph(adj_b, eff_b)
    swaps = ep._enumerate_legal_shared_ws_1for1_swaps(
        shared_nodes=["1", "3"],
        ws1_nodes=["4"],
        ws2_nodes=["5"],
        root="0",
        tg=tg_b,
    )
    assert ("1", "2") in swaps

    # 2. polish_stage_to_fixed_point forwards required_nodes into solve_ws_split_exact
    kids = ("1", "2", "3", "4")
    adj_s = {"0": kids, **{k: ("0",) for k in kids}}
    eff_s = {"0": {}, **{k: {"name": f"N{k}"} for k in kids}}
    tg_s = _make_graph(adj_s, eff_s)
    res = ep.polish_stage_to_fixed_point(
        ["1", "2"],
        {},
        tg_s,
        "0",
        lambda sh, w1, w2, bars, disc: (500.0 if "1" not in sh else 10.0, {}),
        required_nodes=["1"],
        enable_ws_split=True,
        max_ws_points=1,
    )
    assert "1" in res.nodes


# ===========================================================================
# 5. tree_parser.py fixes (verified against tree-1.0.0.json)
# ===========================================================================


def test_tree_parser_v12_fixes_against_tree_1_0_0() -> None:
    raw = tp.load_tree_data()["nodes"]
    broad = _broad_profile()

    # 49874 Karui Artefacts -> defence.mana_flask_guard_pct (not sustain.flask_mana_rec_inc)
    p49874 = tp.parse_single_node("49874", raw["49874"], broad)
    assert p49874.defence.get("mana_flask_guard_pct") == 100.0
    assert "flask_mana_rec_inc" not in p49874.sustain

    # 36728 Thaumaturgical Infusion -> conditionals.max_*_res_per_supports (not unconditional defence.max_*_res)
    p36728 = tp.parse_single_node("36728", raw["36728"], broad)
    assert p36728.conditionals.get("max_fire_res_per_supports") == 1.0
    assert p36728.conditionals.get("max_cold_res_per_supports") == 1.0
    assert p36728.conditionals.get("max_light_res_per_supports") == 1.0
    for k in ("max_fire_res", "max_cold_res", "max_light_res"):
        assert k not in p36728.defence

    # 11376 Necrotic Touch & 25344 Reduced Enemy Detection Range
    p11376 = tp.parse_single_node("11376", raw["11376"], broad)
    assert "reduced_crit_dmg_taken" not in p11376.defence
    assert "enemy_offence_debuff" not in p11376.defence
    assert "inc_life_regen_rate" not in p11376.sustain

    p25344 = tp.parse_single_node("25344", raw["25344"], broad)
    assert p25344.defence.get("enemy_offence_debuff") == 15.0  # 15%, NOT 10 metres!

    # 25823 Rongokurai's Grace ("while you have a Totem") keeps player reduced_crit_dmg_taken=50.0
    p25823 = tp.parse_single_node("25823", raw["25823"], broad)
    assert p25823.defence.get("reduced_crit_dmg_taken") == 50.0

    # 46365 Gigantic Following & 45202 Ancestral Bond polarity fixes
    p46365 = tp.parse_single_node("46365", raw["46365"], broad)
    assert p46365.downsides.get("reduced_minion_res_eff") == 25.0
    assert "spirit_res_eff" not in p46365.sustain

    p45202 = tp.parse_single_node("45202", raw["45202"], broad)
    assert p45202.downsides.get("totem_spirit_reservation_cost") == 75.0
    assert "spirit_flat" not in p45202.sustain

    # Non-player recoup / damage-taken / resistance / regen scoping (53910, 20388, 18245, 15672, 50118, 36507, 6681)
    p53910 = tp.parse_single_node("53910", raw["53910"], broad)
    assert "damage_taken_shift_pct" not in p53910.defence
    assert "life_recoup_pct" not in p53910.sustain
    # 20388 Regenerative Flesh has BOTH player 8% life recoup AND minion 15% recoup; only player 8% may emit!
    p20388 = tp.parse_single_node("20388", raw["20388"], broad)
    assert "damage_taken_shift_pct" not in p20388.defence
    assert p20388.sustain.get("life_recoup_pct") == 8.0
    assert "phys_dr_pct" not in tp.parse_single_node("18245", raw["18245"], broad).defence
    assert "max_fire_res" not in tp.parse_single_node("15672", raw["15672"], broad).defence
    assert "fire_res" not in tp.parse_single_node("50118", raw["50118"], broad).defence
    assert "life_regen_pct" not in tp.parse_single_node("36507", raw["36507"], broad).sustain
    assert "life_regen_pct" not in tp.parse_single_node("6681", raw["6681"], broad).sustain
    # Player damage shift (18348 Altered Flesh) still works
    assert tp.parse_single_node("18348", raw["18348"], broad).defence.get("damage_taken_shift_pct") == 40.0

    # 5728 Ancient Aegis: never falls through to global armour_pct or es_pct when defence type is unused
    prof_es_only = tp.BuildArchetypeProfile(name="es_only", uses_armour=False, uses_evasion=False, uses_es=True)
    p5728_es = tp.parse_single_node("5728", raw["5728"], prof_es_only)
    assert p5728_es.defence.get("body_es_pct") == 60.0
    assert "armour_pct" not in p5728_es.defence
    prof_ar_only = tp.BuildArchetypeProfile(name="ar_only", uses_armour=True, uses_evasion=False, uses_es=False)
    p5728_ar = tp.parse_single_node("5728", raw["5728"], prof_ar_only)
    assert p5728_ar.defence.get("body_armour_pct") == 60.0
    assert "es_pct" not in p5728_ar.defence
    assert any(r == "unused_defence_type" for _, r in p5728_ar.missed_lines)

    # 23764 Alternating Current: mreg_shocked_recently in conditionals, NOT sustain
    p23764 = tp.parse_single_node("23764", raw["23764"], broad)
    assert p23764.conditionals.get("mreg_shocked_recently") == 25.0
    assert "mreg_shocked_recently" not in p23764.sustain

    # Reduced/less & non-player exclusions: 50485, 59541, 60269, 49363, 42614, 40345, 15986, 29074
    p50485 = tp.parse_single_node("50485", raw["50485"], broad)
    assert "move_speed" not in p50485.utility
    assert "inc_aoe" not in p50485.utility

    p59541 = tp.parse_single_node("59541", raw["59541"], broad)
    assert "inc_life_recovery_rate" not in p59541.sustain

    p60269 = tp.parse_single_node("60269", raw["60269"], broad)
    assert "inc_area" not in p60269.offence
    assert "inc_aoe" not in p60269.utility

    for nid in ("49363", "42614", "40345", "15986", "29074"):
        pn = tp.parse_single_node(nid, raw[nid], broad)
        assert "skill_dur_inc" not in pn.utility

    # 1169 Urgent Call: triggered warcry recovery emits both Life & Mana in conditionals, NOT *_recovery_inc
    p1169 = tp.parse_single_node("1169", raw["1169"], broad)
    assert p1169.conditionals.get("life_recover_pct_on_warcry") == 2.0
    assert p1169.conditionals.get("mana_recover_pct_on_warcry") == 2.0
    assert "mana_recovery_inc" not in p1169.sustain
    assert "inc_life_recovery_rate" not in p1169.sustain

    # 54425 Celestial Concoction: single canonical bucket `conditionals` (matches passive_stat_bridge)
    p54425 = tp.parse_single_node("54425", raw["54425"], tp.INVOKER_DAGGER_PROFILE)
    assert p54425.conditionals.get("celestial_concoction") == 1.0
    assert "celestial_concoction" not in p54425.sustain
    assert ta.score_node_boss_clear(p54425, tp.INVOKER_DAGGER_PROFILE).sustain_score > 0.0


# ===========================================================================
# 6. passive_stat_bridge.py fixes
# ===========================================================================


def test_passive_stat_bridge_druid_start_and_dedup_and_anoint_normalization() -> None:
    raw_tree = tp.load_tree_data()
    assert psb.CLASS_START_NODE["Druid"] == "61525"
    druid_idx = next(i for i, c in enumerate(raw_tree["classes"]) if c["name"] == "Druid")
    assert druid_idx in raw_tree["nodes"]["61525"]["classStartIndex"]

    nodes = {
        "10": {"name": "Small10", "stats": ["+10% Damage"]},
        "20": {"name": "Small20", "stats": ["+5% Damage"]},
    }

    def _parse(nid: str, _kind: tp.NodeKind, _name: str, _stats: tuple[str, ...]):
        return (False, True, (), (("dmg", 10.0 if nid == "10" else 5.0),), ())

    # Duplicate "10" in alloc_nodes must NOT double-count; non-str anoint_node=20 must match "20" and not scale!
    totals, travel = psb.aggregate_passive_node_deltas(
        ["10", "10", "20"],
        nodes,
        raw_nodes=nodes,
        parse_node_fn=_parse,
        base_template={"dmg": 0.0},
        anoint_node=20,  # type: ignore[arg-type]
        small_node_mult=1.5,
    )
    assert travel == []
    # 10 scaled by 1.5 -> 15.0; 20 is anointed so NOT scaled -> 5.0; total = 20.0 (not 35.0 or 22.5!)
    assert totals["dmg"] == pytest.approx(20.0)


# ===========================================================================
# 7. tree_audit.py fixes
# ===========================================================================


def test_tree_audit_disconnected_hygiene_non_numeric_ids_ailments_and_weights() -> None:
    # 1. Disconnected graph: root component has a redundant attr cycle (root-a1-n1, root-a2-n1) AND an
    # unreachable component {u_notable}. Removing a1 or a2 disconnects nothing -> BOTH must be flagged redundant!
    adj = {
        "root": ("a1", "a2"),
        "a1": ("root", "n1"),
        "a2": ("root", "n1"),
        "n1": ("a1", "a2"),
        "u_notable": (),
    }
    raw_nodes = {
        "root": {},
        "a1": {"name": "Attribute", "isGenericAttribute": True},
        "a2": {"name": "Attribute", "isGenericAttribute": True},
        "n1": {"name": "Notable1", "isNotable": True},
        "u_notable": {"name": "UnreachNotable", "isNotable": True},
    }
    rep = ta.audit_attribute_node_hygiene(["a1", "a2", "n1", "u_notable"], adj, raw_nodes, root="root")
    assert rep.is_clean is False
    assert set(rep.redundant_attrs) == {"a1", "a2"}
    assert rep.attr_nodes == ("a1", "a2")

    # 2. _ailment_cond_line_active collects all matched ailments (no premature short-circuit)
    prof_shock_only = tp.BuildArchetypeProfile(name="shock_only", uses_ignite=False, uses_shock=True)
    prof_none = tp.BuildArchetypeProfile(name="no_ail", uses_ignite=False, uses_shock=False)
    line = "25% increased Damage against Ignited or Shocked Enemies"
    assert ta._ailment_cond_line_active(line, prof_shock_only, None) is True
    assert ta._ailment_cond_line_active(line, prof_none, None) is False

    # 3. Explicit weights registered for previously unweighted emitted keys
    assert "gain_ele_as_chaos" in ta._OFFENCE_KEY_WEIGHT
    for dk in (
        "body_armour_pct",
        "body_ev_pct",
        "body_es_pct",
        "helm_armour_pct",
        "helm_ev_pct",
        "helm_es_pct",
        "shield_armour_pct",
        "shield_ev_pct",
        "shield_es_pct",
        "focus_es_pct",
        "armour_pct_per_rage",
        "evasion_pct_per_rage",
        "life_to_es_conv_pct",
        "deflect_prevent_pct",
        "mana_flask_guard_pct",
    ):
        assert dk in ta._DEFENCE_KEY_WEIGHT, f"Missing explicit weight for defence.{dk}"
    assert "spirit_pct" in ta._SUSTAIN_KEY_WEIGHT
    assert "mreg_shocked_recently" in ta._CONDITIONAL_SUSTAIN_KEY_WEIGHT
    assert "celestial_concoction" in ta._CONDITIONAL_SUSTAIN_KEY_WEIGHT
