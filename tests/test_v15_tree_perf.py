"""Strict lossless parity & fork-safety tests for Wave 15 tree/DP optimizations."""

from __future__ import annotations

import multiprocessing
import random
from collections import deque

from sebbuild_poe2.core.exact_tree_solver import (
    IndexedTreeGraph,
    _pack_weights_array,
    build_spanning_tree,
    enumerate_all_legal_1for1_swaps,
    repair_tree_hygiene,
    solve_tree_knapsack_batch,
    solve_tree_knapsack_exact,
    solve_tree_knapsack_exact_py,
    solve_ws_split_exact,
)
from sebbuild_poe2.core.tree_audit import (
    audit_attribute_node_hygiene,
    is_attribute_node_hygiene_clean,
)
from sebbuild_poe2.core.tree_graph import REF_TREE_PATH, TreeGraph, load_raw_tree


def _fork_worker_batch(
    args: tuple[list[int], list[int], list[list[float]], int],
) -> list[tuple[list[int], float] | None]:
    order, parent, weights, budget = args
    return solve_tree_knapsack_batch(order, parent, weights, budget, use_cpp=True)


def test_load_raw_tree_identity_cache_hit() -> None:
    first = load_raw_tree()
    second = load_raw_tree(REF_TREE_PATH)
    third = load_raw_tree(str(REF_TREE_PATH))  # type: ignore[arg-type]
    assert first is second
    assert first is third


def test_tree_graph_precomputed_sets_and_unlock_short_circuit() -> None:
    tg = TreeGraph("Monk", roots=("50986",))
    assert len(tg.nid_to_int) == len(tg.eff_nodes)
    assert isinstance(tg.attr_nodes, frozenset)
    assert isinstance(tg.important_nodes, frozenset)
    assert tg.satisfies_unlock_constraints({"50986"})
    assert tg.satisfies_unlock_constraints(frozenset({"50986"}))
    # Verify exact agreement with node dict flags
    for nid in list(tg.eff_nodes.keys())[:200]:
        nd = tg.eff_nodes[nid]
        assert (nid in tg.attr_nodes) == (nd.get("name") == "Attribute" or bool(nd.get("isGenericAttribute")))
        assert (nid in tg.important_nodes) == bool(
            nd.get("isNotable") or nd.get("isKeystone") or nd.get("isJewelSocket")
        )


def test_hygiene_clean_matches_audit_connected_and_disconnected() -> None:
    # Synthetic graph covering: clean bridge to notable, dead-end attr, redundant attr cycle,
    # zero-notable-sub attr bridge, and disconnected components.
    raw_nodes = {
        "1": {"name": "Start"},
        "2": {"name": "Attribute", "isGenericAttribute": True},
        "3": {"name": "Notable A", "isNotable": True},
        "4": {"name": "Attribute", "isGenericAttribute": True},
        "5": {"name": "Small B"},
        "6": {"name": "Attribute", "isGenericAttribute": True},
        "7": {"name": "Small C"},
        "8": {"name": "Notable D", "isNotable": True},
        "9": {"name": "Attribute", "isGenericAttribute": True},
    }
    adj = {
        "1": ["2", "5", "6", "7"],
        "2": ["1", "3", "4"],
        "3": ["2", "8"],
        "4": ["2"],
        "5": ["1", "3"],
        "6": ["1", "7"],
        "7": ["1", "6"],
        "8": ["3"],
        "9": [],
    }
    attr_nodes = frozenset(n for n, d in raw_nodes.items() if d.get("isGenericAttribute"))
    imp_nodes = frozenset(n for n, d in raw_nodes.items() if d.get("isNotable"))

    cases = [
        [],  # empty
        ["2", "3"],  # clean attr bridge to notable
        ["2", "3", "4"],  # dead-end attr 4
        ["2", "3", "5"],  # redundant attr 2 (cycle via 5)
        ["6", "7"],  # zero-notable-sub attr 6
        ["2", "3", "9"],  # disconnected attr 9
        ["9", "8"],  # disconnected component with notable
        ["2", "3", "8"],  # clean chain with notable
    ]
    for alloc in cases:
        rep_default = audit_attribute_node_hygiene(alloc, adj, raw_nodes, root="1")
        rep_fast = audit_attribute_node_hygiene(
            alloc, adj, raw_nodes, root="1", attr_nodes=attr_nodes, important_nodes=imp_nodes
        )
        assert rep_fast == rep_default
        assert is_attribute_node_hygiene_clean(alloc, adj, raw_nodes, root="1") == rep_default.is_clean
        assert (
            is_attribute_node_hygiene_clean(
                alloc, adj, raw_nodes, root="1", attr_nodes=attr_nodes, important_nodes=imp_nodes
            )
            == rep_default.is_clean
        )


def test_hygiene_clean_parity_on_real_tree() -> None:
    tg = TreeGraph("Monk", roots=("50986",))
    graph = IndexedTreeGraph.from_tree_graph(tg, "50986")
    rng = random.Random(7)
    order, parent = build_spanning_tree(graph, mode="bfs")
    weights = [[rng.uniform(-0.2, 1.0) for _ in range(graph.n)] for _ in range(12)]
    res = solve_tree_knapsack_batch(order, parent, weights, 80, use_cpp=True)
    for item in res:
        assert item is not None
        nids = [graph.idx_to_nid[i] for i in item[0] if i != graph.root_idx]
        rep = audit_attribute_node_hygiene(
            nids, tg.adj, tg.eff_nodes, root="50986", attr_nodes=tg.attr_nodes, important_nodes=tg.important_nodes
        )
        assert (
            is_attribute_node_hygiene_clean(
                nids, tg.adj, tg.eff_nodes, root="50986", attr_nodes=tg.attr_nodes, important_nodes=tg.important_nodes
            )
            == rep.is_clean
        )
        # Also verify repair_tree_hygiene produces strictly clean exact-budget connected output
        w_map = {graph.idx_to_nid[i]: weights[0][i] for i in range(graph.n)}
        repaired = repair_tree_hygiene(nids, tg, "50986", 79, w_map)
        assert repaired is not None
        assert len(repaired) == 79
        assert tg.is_legal_allocation(set(repaired) | {"50986"})
        assert audit_attribute_node_hygiene(repaired, tg.adj, tg.eff_nodes, root="50986").is_clean


def test_dp_batch_exact_parity_and_fork_safety() -> None:
    tg = TreeGraph("Monk", roots=("50986",))
    graph = IndexedTreeGraph.from_tree_graph(tg, "50986")
    order, parent = build_spanning_tree(graph, mode="bfs")
    rng = random.Random(123)
    budget = 25
    # Test on a compact connected subtree for fast Python reference parity
    sub_n = 180
    sub_order = order[:sub_n]
    sub_map = {g: i for i, g in enumerate(sub_order)}
    rem_order = list(range(sub_n))
    rem_parent = [-1 if i == 0 else sub_map[parent[sub_order[i]]] for i in range(sub_n)]
    weights = [[rng.uniform(-0.5, 2.0) for _ in range(sub_n)] for _ in range(10)]
    packed = _pack_weights_array(weights, sub_n)
    assert packed is not None

    batch_cpp = solve_tree_knapsack_batch(rem_order, rem_parent, weights, budget, use_cpp=True, packed_weights=packed)
    for p, w in enumerate(weights):
        single_cpp = solve_tree_knapsack_exact(rem_order, rem_parent, w, budget, use_cpp=True)
        py_ref = solve_tree_knapsack_exact_py(rem_order, rem_parent, w, budget)
        assert batch_cpp[p] is not None and single_cpp is not None and py_ref is not None
        assert batch_cpp[p][0] == single_cpp[0] == py_ref[0]
        assert abs(batch_cpp[p][1] - py_ref[1]) == 0.0
        assert abs(batch_cpp[p][1] - single_cpp[1]) == 0.0

    # Fork-safety: calling C++ multi-threaded batch BEFORE and INSIDE a forked Pool must not deadlock.
    ctx = multiprocessing.get_context("fork")
    with ctx.Pool(processes=2) as pool:
        fork_res = pool.map(_fork_worker_batch, [(rem_order, rem_parent, weights[:6], budget)] * 2)
    for worker_out in fork_res:
        for p in range(6):
            assert worker_out[p] is not None and batch_cpp[p] is not None
            assert worker_out[p][0] == batch_cpp[p][0]
            assert worker_out[p][1] == batch_cpp[p][1]


def test_shortest_path_stop_layer_and_prune_exclusive_branch() -> None:
    tg = TreeGraph("Monk", roots=("50986",))
    roots = set(tg.roots)
    # Pick targets at hops 3..6
    targets = {nid for nid, d in tg.root_dist.items() if 3 <= d <= 6}
    bonus = {nid: float((int(nid) % 7) * 0.1) for nid in tg.eff_nodes}

    full_h, full_p = tg.all_shortest_paths_from(roots, max_hops=10, node_tie_bonus=bonus)
    stop_h, stop_p = tg.all_shortest_paths_from(roots, max_hops=10, node_tie_bonus=bonus, stop_when_any_in=targets)
    min_d = min(full_h[t] for t in targets)
    for t in targets:
        if full_h[t] == min_d:
            assert stop_h[t] == full_h[t]
            assert tg.extract_new_nodes(stop_p, roots, t) == tg.extract_new_nodes(full_p, roots, t)
    assert max(stop_h.values()) == min_d

    # shortest_path matches all_shortest_paths_from hop length and bonus sum
    sample_t = next(iter(sorted(targets, key=int)))
    sp = tg.shortest_path(roots, sample_t, node_tie_bonus=bonus)
    assert sp is not None
    new_nodes = tg.extract_new_nodes(full_p, roots, sample_t)
    assert len(sp) - 1 == len(new_nodes)
    assert abs(sum(bonus[x] for x in sp[1:]) - sum(bonus[x] for x in new_nodes)) <= 1e-12

    # prune_exclusive_branch / prune_exclusive_branches match connectivity & fixed-point leaf peeling
    q = deque(["50986"])
    alloc = {"50986"}
    while q and len(alloc) < 25:
        u = q.popleft()
        for v in tg.adj[u]:
            if v not in alloc:
                alloc.add(v)
                q.append(v)
                if len(alloc) >= 25:
                    break
    leaf = next(u for u in sorted(alloc, key=int) if u != "50986" and sum(1 for v in tg.adj[u] if v in alloc) == 1)
    pr1 = tg.prune_exclusive_branch(alloc, leaf, set())
    pr2 = tg.prune_exclusive_branches(alloc, (leaf,), set())
    assert pr1 == pr2
    assert leaf not in pr1
    assert tg.is_connected(pr1)


def test_enumerate_1for1_swaps_and_ws_split_exact() -> None:
    tg = TreeGraph("Monk", roots=("50986",))
    # Build a small connected clean tree
    q = deque(["50986"])
    alloc = {"50986"}
    while q and len(alloc) < 18:
        u = q.popleft()
        for v in tg.adj[u]:
            if v not in alloc and v not in tg.attr_nodes:
                alloc.add(v)
                q.append(v)
                if len(alloc) >= 18:
                    break
    base = sorted(alloc - {"50986"}, key=int)
    swaps = enumerate_all_legal_1for1_swaps(base, "50986", tg)
    assert len(swaps) > 0
    for u, v in swaps[:40]:
        cand = (set(base) - {u}) | {v}
        assert tg.is_legal_allocation(cand | {"50986"})
        assert is_attribute_node_hygiene_clean(
            cand, tg.adj, tg.eff_nodes, root="50986", attr_nodes=tg.attr_nodes, important_nodes=tg.important_nodes
        )

    cw = {nid: 1.0 for nid in tg.eff_nodes}
    bw = {nid: 1.0 for nid in tg.eff_nodes}

    def eval_split(sh: list[str], w1: list[str], w2: list[str]) -> tuple[float, dict]:
        return float(len(sh)) + 1.05 * len(w1) + 1.05 * len(w2), {}

    res = solve_ws_split_exact(
        base,
        tg,
        "50986",
        eval_split,
        clear_node_weights=cw,
        boss_node_weights=bw,
        max_ws_points=4,
        max_rounds=4,
        max_cands_per_round=24,
    )
    assert res.score >= float(len(base))
    assert not (set(res.shared_nodes) & set(res.ws1_nodes))
    assert not (set(res.shared_nodes) & set(res.ws2_nodes))
    assert not (set(res.ws1_nodes) & set(res.ws2_nodes))
    assert tg.is_legal_allocation(set(res.shared_nodes) | set(res.ws1_nodes) | {"50986"})
    assert tg.is_legal_allocation(set(res.shared_nodes) | set(res.ws2_nodes) | {"50986"})
