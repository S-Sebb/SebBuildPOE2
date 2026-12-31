"""Strict lossless parity & fork-safety tests for Wave 15 tree/DP optimizations."""

from __future__ import annotations

import random

from sebbuild_poe2.core.exact_tree_solver import (
    IndexedTreeGraph,
    build_spanning_tree,
    repair_tree_hygiene,
    solve_tree_knapsack_batch,
)
from sebbuild_poe2.core.tree_audit import (
    audit_attribute_node_hygiene,
    is_attribute_node_hygiene_clean,
    is_attribute_node_hygiene_clean_with_tg,
)
from sebbuild_poe2.core.tree_graph import TreeGraph


def _fork_worker_batch(
    args: tuple[list[int], list[int], list[list[float]], int],
) -> list[tuple[list[int], float] | None]:
    order, parent, weights, budget = args
    return solve_tree_knapsack_batch(order, parent, weights, budget)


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
    res = solve_tree_knapsack_batch(order, parent, weights, 80)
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
        assert (
            is_attribute_node_hygiene_clean_with_tg(
                nids, tg, root="50986", attr_nodes=tg.attr_nodes, important_nodes=tg.important_nodes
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
