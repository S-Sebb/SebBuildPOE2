"""Unit tests for the shared Sequential Exact Global Tree Solver."""

from __future__ import annotations

import itertools
import random

import pytest

from sebbuild_poe2.core import exact_tree_solver as ets


def _brute_force_rooted_subtree(
    order: list[int],
    parent_idx: list[int],
    weight: list[float],
    budget: int,
    req: list[int] | None = None,
) -> tuple[set[int], float] | None:
    """Exact exponential brute-force oracle for small trees (N <= 16)."""
    n = len(order)
    root = order[0]
    req_set = {root} | ({i for i, v in enumerate(req) if v} if req is not None else set())
    best_val = -1e300
    best_set: set[int] | None = None
    for comb in itertools.combinations(range(n), budget):
        s = set(comb)
        if not req_set.issubset(s):
            continue
        # Connected rooted subtree iff every non-root node in s has its parent in s.
        if all(u == root or parent_idx[u] in s for u in s):
            tot = sum(weight[u] for u in s)
            if best_set is None or tot > best_val + 1e-12:
                best_val = tot
                best_set = s
    if best_set is None:
        return None
    return best_set, best_val


def _random_rooted_tree(n: int, seed: int) -> tuple[list[int], list[int]]:
    rng = random.Random(seed)
    order = list(range(n))
    parent = [-1] * n
    for i in range(1, n):
        parent[i] = rng.randrange(0, i)
    return order, parent


def test_exhaustive_local_polish_wheel_closing_redundant_attr_tuple() -> None:
    """Wheel-closing branch handles tuple ``redundant_attrs`` without TypeError."""
    from types import SimpleNamespace

    adj = {
        "1": ["2", "4"],
        "2": ["1", "3"],
        "3": ["2", "5", "7"],
        "4": ["1", "5", "6"],
        "5": ["3", "4"],
        "6": ["4"],
        "7": ["3"],
    }
    eff_nodes = {
        "1": {"name": "Start", "classStartIndex": 0},
        "2": {"name": "Strength", "stats": ["+5 to Strength"], "isAttribute": True},
        "3": {"name": "Core Notable", "isNotable": True},
        "4": {"name": "Small 4", "stats": ["+5% Damage"]},
        "5": {"name": "Small 5", "stats": ["+5% Damage"]},
        "6": {"name": "Small 6", "stats": ["+1% Damage"]},
        "7": {"name": "Bonus Notable", "isNotable": True},
    }
    fake_tg = SimpleNamespace(
        adj=adj,
        eff_nodes=eff_nodes,
        attr_nodes=frozenset({"2"}),
        important_nodes=frozenset({"1", "3", "7"}),
        unlock_prereqs={},
        satisfies_unlock_constraints=lambda _nodes: True,
        all_shortest_paths_from=lambda *_a, **_k: ({}, {}),
    )
    # 1-for-1: (2 -> 5) loses -0.1, (6 -> 7) is 0.0, (6 -> 5) leaves attr node 2 redundant.
    # Wheel-closing 2-for-2 (6, 2) -> (5, 7) wins via nonlinear synergy (+5.0) at line 1820.
    scores = {"1": 0.0, "2": 1.3, "3": 10.0, "4": 1.0, "5": 1.2, "6": 1.2, "7": 1.2}

    def _eval(nodes: list[str]) -> tuple[float, dict[str, object]]:
        ns = set(nodes)
        syn = 5.0 if ("5" in ns and "7" in ns) else 0.0
        return sum(scores[n] for n in ns) + syn, {}

    best_nodes, best_sc, _meta, _stats = ets.exhaustive_local_polish(
        ["1", "2", "3", "4", "6"],
        fake_tg,  # type: ignore[arg-type]
        "1",
        _eval,
        node_weights=scores,
        max_rounds=3,
        enable_branch_swaps=True,
        exhaustive_uncapped=True,
    )
    assert set(best_nodes) == {"3", "4", "5", "7"}
    assert best_sc == pytest.approx(18.4)
