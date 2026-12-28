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


@pytest.mark.parametrize("seed", [1, 7, 42, 99])
@pytest.mark.parametrize("budget", [1, 4, 7, 10])
def test_cpp_and_python_dp_match_brute_force_unconstrained_and_required(seed: int, budget: int) -> None:
    """C++17 and Python exact O(N*B) rooted tree-knapsack DP match brute-force identically with and without req."""
    n = 14
    order, parent = _random_rooted_tree(n, seed)
    rng = random.Random(seed * 1000 + budget)
    weight = [round(rng.uniform(-4.0, 6.0), 3) for _ in range(n)]

    # 1. Unconstrained
    bf = _brute_force_rooted_subtree(order, parent, weight, budget)
    res_py = ets.solve_tree_knapsack_exact(order, parent, weight, budget, use_cpp=False)
    res_cpp = ets.solve_tree_knapsack_exact(order, parent, weight, budget, use_cpp=True)
    assert bf is not None and res_py is not None and res_cpp is not None
    assert abs(res_py[1] - bf[1]) < 1e-9
    assert abs(res_cpp[1] - bf[1]) < 1e-9
    assert len(res_cpp[0]) == budget and len(set(res_cpp[0])) == budget
    assert all(u == order[0] or parent[u] in set(res_cpp[0]) for u in res_cpp[0])

    # 2. With required deep leaf node(s)
    req = [0] * n
    req[n - 1] = 1
    if budget >= 6:
        req[n // 2] = 1
    bf_r = _brute_force_rooted_subtree(order, parent, weight, budget, req=req)
    py_r = ets.solve_tree_knapsack_exact(order, parent, weight, budget, req=req, use_cpp=False)
    cpp_r = ets.solve_tree_knapsack_exact(order, parent, weight, budget, req=req, use_cpp=True)
    if bf_r is None:
        assert py_r is None and cpp_r is None
    else:
        assert py_r is not None and cpp_r is not None
        assert abs(py_r[1] - bf_r[1]) < 1e-9
        assert abs(cpp_r[1] - bf_r[1]) < 1e-9
        assert (n - 1) in set(cpp_r[0])

    # 3. Batch API parity
    w2 = [round(rng.uniform(-3.0, 5.0), 3) for _ in range(n)]
    batch = ets.solve_tree_knapsack_batch(order, parent, [weight, w2], budget, req=None, use_cpp=True)
    assert len(batch) == 2 and batch[0] is not None and batch[1] is not None
    assert abs(batch[0][1] - res_cpp[1]) < 1e-9
    s2_py = ets.solve_tree_knapsack_exact_py(order, parent, w2, budget)
    assert s2_py is not None and abs(batch[1][1] - s2_py[1]) < 1e-9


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
