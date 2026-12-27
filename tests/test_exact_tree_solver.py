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
