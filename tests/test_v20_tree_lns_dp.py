"""Wave 20A regression tests for C++17 DP tuning, Tarjan BCC wheels, cycle collapse, LNS, Path Relinking, Trust-Region SLP, socket radius pricing, and SplitMix64 Zobrist caching."""

from __future__ import annotations

import concurrent.futures
import multiprocessing
import random
import time
from pathlib import Path
from typing import Any

import pytest

from sebbuild_poe2.core import exact_polish as ep
from sebbuild_poe2.core import exact_tree_solver as ets
from sebbuild_poe2.core.tree_graph import TreeGraph


def _make_tg(
    adj: dict[str, tuple[str, ...]],
    eff_nodes: dict[str, dict[str, Any]],
    *,
    unlock_prereqs: dict[str, frozenset[str]] | None = None,
) -> TreeGraph:
    tg = TreeGraph.__new__(TreeGraph)
    tg.adj = adj
    tg.eff_nodes = eff_nodes
    tg.unlock_prereqs = dict(unlock_prereqs or {})
    tg.attr_nodes = frozenset(n for n, nd in eff_nodes.items() if nd.get("isGenericAttribute"))
    tg.important_nodes = frozenset(
        n for n, nd in eff_nodes.items() if nd.get("isNotable") or nd.get("isKeystone") or nd.get("isJewelSocket")
    )
    tg.satisfies_unlock_constraints = (  # type: ignore[method-assign]
        lambda alloc: all(reqs.issubset(set(alloc)) for nid, reqs in tg.unlock_prereqs.items() if nid in alloc)
    )
    tg.unmet_unlock_constraints = (  # type: ignore[method-assign]
        lambda alloc: {
            nid: sorted(reqs - set(alloc))
            for nid, reqs in tg.unlock_prereqs.items()
            if nid in alloc and not reqs.issubset(set(alloc))
        }
    )
    tg.is_legal_allocation = (  # type: ignore[method-assign]
        lambda alloc: tg.satisfies_unlock_constraints(alloc)
    )
    return tg


def _fork_worker_batch28(
    args: tuple[list[int], list[int], list[list[float]], int],
) -> list[tuple[list[int], float] | None]:
    order, parent, weights, budget = args
    return ets.solve_tree_knapsack_batch(order, parent, weights, budget, use_cpp=True)


def test_cpp_dp_native_flags_batch28_bit_exact_parity_and_buffer_reuse() -> None:
    lib = ets._load_exact_tree_dp_lib()
    assert lib is not None
    assert "-march=native" in ets._DP_LOADED_FLAGS
    assert "-fopenmp" not in ets._DP_LOADED_FLAGS
    assert ets._DP_SO_PATH is not None and ets._DP_SO_PATH.is_file()

    # Build a realistic connected subtree of N=160 nodes from the real Monk tree
    tg = TreeGraph("Monk", roots=("50986",))
    graph = ets.IndexedTreeGraph.from_tree_graph(tg, "50986")
    order, parent = ets.build_spanning_tree(graph, mode="bfs")
    sub_n = 160
    sub_order = order[:sub_n]
    sub_map = {g: i for i, g in enumerate(sub_order)}
    rem_order = list(range(sub_n))
    rem_parent = [-1 if i == 0 else sub_map[parent[sub_order[i]]] for i in range(sub_n)]
    req = [0] * sub_n
    req[0] = 1
    req[3] = 1
    req[7] = 1

    rng = random.Random(2026)
    num_problems = 28  # >= 24 to exercise the raised 24-thread cap in C++17
    budget = 24
    weights = [[rng.uniform(-0.5, 2.5) for _ in range(sub_n)] for _ in range(num_problems)]

    # Call twice (once unpacked using thread-local reusable buffers, once pre-packed)
    batch_a = ets.solve_tree_knapsack_batch(rem_order, rem_parent, weights, budget, req=req, use_cpp=True)
    packed = ets._pack_weights_array(weights, sub_n)
    assert packed is not None
    batch_b = ets.solve_tree_knapsack_batch(
        rem_order, rem_parent, weights, budget, req=req, use_cpp=True, packed_weights=packed
    )
    assert len(batch_a) == num_problems
    assert batch_a == batch_b

    for p, w in enumerate(weights):
        single_cpp = ets.solve_tree_knapsack_exact(rem_order, rem_parent, w, budget, req=req, use_cpp=True)
        py_ref = ets.solve_tree_knapsack_exact_py(rem_order, rem_parent, w, budget, req=req)
        assert batch_a[p] is not None and single_cpp is not None and py_ref is not None
        assert batch_a[p][0] == single_cpp[0] == py_ref[0]
        assert abs(batch_a[p][1] - py_ref[1]) == 0.0
        assert abs(single_cpp[1] - py_ref[1]) == 0.0

    # Concurrent multi-threaded Python callers must never corrupt each other's thread-local buffers
    def _thread_job(offset: int) -> list[tuple[list[int], float] | None]:
        sub_w = weights[offset : offset + 6]
        return ets.solve_tree_knapsack_batch(rem_order, rem_parent, sub_w, budget, req=req, use_cpp=True)

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        futs = [ex.submit(_thread_job, off) for off in (0, 6, 12, 18)]
        for off, fut in zip((0, 6, 12, 18), futs, strict=True):
            assert fut.result() == batch_a[off : off + 6]


def test_cpp_dp_fork_safety_and_no_openmp_anywhere() -> None:
    cpp_path = Path(ets._DP_SRC)
    py_path = Path(ets.__file__)
    cpp_text = cpp_path.read_text(encoding="utf-8")
    py_text = py_path.read_text(encoding="utf-8")
    assert "omp.h" not in cpp_text
    assert "#pragma omp" not in cpp_text
    assert "-fopenmp" not in cpp_text
    assert "-fopenmp" not in py_text

    # Run >= 24-problem batch BEFORE fork, then inside forked workers, verifying zero deadlock and exact parity.
    n = 64
    order = list(range(n))
    parent = [-1] + [(i - 1) // 2 for i in range(1, n)]
    rng = random.Random(99)
    weights = [[rng.uniform(-0.2, 1.5) for _ in range(n)] for _ in range(28)]
    budget = 16
    parent_res = ets.solve_tree_knapsack_batch(order, parent, weights, budget, use_cpp=True)
    ctx = multiprocessing.get_context("fork")
    with ctx.Pool(processes=2) as pool:
        child_outs = pool.map(_fork_worker_batch28, [(order, parent, weights, budget)] * 2)
    for out in child_outs:
        assert out == parent_res


def test_tarjan_pendant_wheel_bccs_and_polish_wheel_eviction() -> None:
    # Root 0 -> hub 1 -> 6-node cyclic wheel (10-11-12-13-14-15 back to 1)
    # Plus 6 high-value connected frontier notables (20-21-22-23-24-25) attached to hub 1.
    adj = {
        "0": ("1",),
        "1": ("0", "10", "15", "20"),
        "10": ("1", "11"),
        "11": ("10", "12"),
        "12": ("11", "13"),
        "13": ("12", "14"),
        "14": ("13", "15"),
        "15": ("14", "1"),
        "20": ("1", "21"),
        "21": ("20", "22"),
        "22": ("21", "23"),
        "23": ("22", "24"),
        "24": ("23", "25"),
        "25": ("24",),
    }
    eff = {
        "0": {},
        "1": {"name": "Hub", "isNotable": True},
        **{str(i): {"name": f"DeadW{i}"} for i in range(10, 16)},
        **{str(i): {"name": f"GoodN{i}", "isNotable": True} for i in range(20, 26)},
    }
    tg = _make_tg(adj, eff)
    alloc = ["1", "10", "11", "12", "13", "14", "15"]
    wheels = ets.find_pendant_wheel_bccs(alloc, "0", adj, min_size=5, max_size=12)
    assert wheels == [("10", "11", "12", "13", "14", "15")]

    # Wheel with a hanging spur node (16 off 13) -> 7-node removable pendant wheel cluster!
    adj_spur = dict(adj)
    adj_spur["13"] = ("12", "14", "16")
    adj_spur["16"] = ("13",)
    wheels_spur = ets.find_pendant_wheel_bccs([*alloc, "16"], "0", adj_spur, min_size=5, max_size=12)
    assert ("10", "11", "12", "13", "14", "15", "16") in wheels_spur

    # Real-sim nonlinear local-optimum trap: keeping the intact 6-node wheel scores 100.0,
    # partially breaking it (any 1-for-1 or 2..4-node swap) drops to 80.0, and ONLY atomically
    # evicting the entire 6-node wheel for all 6 good nodes 20..25 jumps to 500.0!
    wheel_set = {"10", "11", "12", "13", "14", "15"}
    good = {"20", "21", "22", "23", "24", "25"}
    nw = {str(i): 0.0 for i in range(10, 16)}
    nw["1"] = 0.5
    for g in good:
        nw[g] = 0.25

    def _eval(nodes: list[str]) -> tuple[float, dict[str, Any]]:
        s = set(nodes)
        if good.issubset(s):
            return 500.0, {}
        if wheel_set.issubset(s):
            return 100.0, {}
        return 80.0, {}

    out_nodes, out_sc, _, st = ets.exhaustive_local_polish(
        alloc,
        tg,
        "0",
        _eval,
        node_weights=nw,
        required_nodes=["1"],
        max_branch_size=4,  # deliberately <= 4 so ONLY Tarjan wheel eviction can escape!
    )
    assert out_sc == pytest.approx(500.0)
    assert set(out_nodes) == {"1"} | good
    assert st["swaps_wheel"] >= 1
    assert st["swaps_branch"] >= 1


def test_redundant_cycle_arc_and_start_loop_collapse() -> None:
    # Start-node loop: root 0 -> good arm (1-2-10) AND dead arm (3-4-5-10) meeting at hub 10,
    # plus 3 high-value frontier notables (20-21-22) off hub 10.
    adj = {
        "0": ("1", "3"),
        "1": ("0", "2"),
        "2": ("1", "10"),
        "3": ("0", "4"),
        "4": ("3", "5"),
        "5": ("4", "10"),
        "10": ("2", "5", "20"),
        "20": ("10", "21"),
        "21": ("20", "22"),
        "22": ("21",),
    }
    eff = {
        "0": {},
        "1": {"name": "Good1", "isNotable": True},
        "2": {"name": "Good2", "isNotable": True},
        "3": {"name": "LoopDead1"},
        "4": {"name": "LoopDead2"},
        "5": {"name": "LoopDead3"},
        "10": {"name": "Hub", "isNotable": True},
        "20": {"name": "Target1", "isNotable": True},
        "21": {"name": "Target2", "isNotable": True},
        "22": {"name": "Target3", "isNotable": True},
    }
    tg = _make_tg(adj, eff)
    alloc = ["1", "2", "3", "4", "5", "10"]
    nw = {"1": 0.4, "2": 0.4, "10": 0.5, "3": 0.0, "4": 0.0, "5": 0.0, "20": 0.3, "21": 0.3, "22": 0.3}

    arcs = ets.find_redundant_cycle_arcs(alloc, "0", adj, min_len=2, max_len=6, node_weights=nw)
    assert arcs[0] == ("3", "4", "5")

    loop_dead = {"3", "4", "5"}
    targets = {"20", "21", "22"}

    def _eval(nodes: list[str]) -> tuple[float, dict[str, Any]]:
        s = set(nodes)
        # Local-optimum trap: intact loop scores 100.0, partial 1..2-node swap drops to 80.0,
        # ONLY atomic 3-node loop-arc collapse -> targets jumps to 400.0!
        if targets.issubset(s):
            return 400.0, {}
        if loop_dead.issubset(s):
            return 100.0, {}
        return 80.0, {}

    out_nodes, out_sc, _, st = ets.exhaustive_local_polish(
        alloc,
        tg,
        "0",
        _eval,
        node_weights=nw,
        required_nodes=["1", "2", "10"],
        max_branch_size=2,  # small branch cap <= 2 so ONLY cycle-arc collapse can drop all 3 loop nodes!
        enable_wheel_eviction=False,
    )
    assert out_sc == pytest.approx(400.0)
    assert set(out_nodes) == {"1", "2", "10", "20", "21", "22"}
    assert st["swaps_cycle"] >= 1


def test_lns_ruin_and_recreate_escapes_local_optimum_via_cpp_dp() -> None:
    # Local optimum: root 0 -> core (1, 2) -> 6-node dead wheel (10..15)
    # Distant better 6-node branch (30..35) off node 2, plus forbidden node 99.
    adj = {
        "0": ("1",),
        "1": ("0", "2", "10", "15", "99"),
        "2": ("1", "30"),
        "10": ("1", "11"),
        "11": ("10", "12"),
        "12": ("11", "13"),
        "13": ("12", "14"),
        "14": ("13", "15"),
        "15": ("14", "1"),
        "30": ("2", "31"),
        "31": ("30", "32"),
        "32": ("31", "33"),
        "33": ("32", "34"),
        "34": ("33", "35"),
        "35": ("34",),
        "99": ("1",),
    }
    eff = {
        "0": {},
        "1": {"name": "Core1", "isNotable": True},
        "2": {"name": "Core2", "isNotable": True},
        **{str(i): {"name": f"Wheel{i}"} for i in range(10, 16)},
        **{str(i): {"name": f"Best{i}", "isNotable": True} for i in range(30, 36)},
        "99": {"name": "Forbidden", "isNotable": True},
    }
    tg = _make_tg(adj, eff)
    init = ["1", "2", "10", "11", "12", "13", "14", "15"]
    best_branch = {"30", "31", "32", "33", "34", "35"}
    nw = {
        "1": 1.0,
        "2": 1.0,
        **{str(i): 0.01 for i in range(10, 16)},
        **{str(i): 0.6 for i in range(30, 36)},
        "99": 100.0,
    }

    def _eval(nodes: list[str]) -> tuple[float, dict[str, Any]]:
        s = set(nodes)
        if "99" in s:
            return 9999.0, {}
        return (600.0 if best_branch.issubset(s) else 100.0), {}

    out_nodes, out_sc, _, st = ets.lns_ruin_and_recreate(
        init,
        tg,
        "0",
        _eval,
        node_weights=nw,
        required_nodes=["1", "2"],
        forbidden_nodes=["99"],
        max_rounds=2,
        min_ruin_size=4,
        max_ruin_size=8,
        use_cpp=True,
    )
    assert out_sc == pytest.approx(600.0)
    assert set(out_nodes) == {"1", "2"} | best_branch
    assert "99" not in out_nodes
    assert st["dp_runs"] >= 1
    assert st["improvements"] >= 1


def test_path_relink_elite_trees_discovers_superior_hybrid() -> None:
    # Two diverse elite trees of budget=4 off root 0:
    #   T_a = {1, 2, 3, 4} (left arm + bad left tail {3, 4}), score = 120
    #   T_b = {5, 6, 7, 8} (right arm + bad right tail {7, 8}), score = 115
    #   Hybrid T_mid = {1, 2, 5, 6} (good halves of BOTH!) has nonlinear synergy score = 300!
    adj = {
        "0": ("1", "5"),
        "1": ("0", "2"),
        "2": ("1", "3"),
        "3": ("2", "4"),
        "4": ("3",),
        "5": ("0", "6"),
        "6": ("5", "7"),
        "7": ("6", "8"),
        "8": ("7",),
    }
    eff = {"0": {}, **{str(i): {"name": f"N{i}", "isNotable": True} for i in range(1, 9)}}
    tg = _make_tg(adj, eff)
    t_a = ["1", "2", "3", "4"]
    t_b = ["5", "6", "7", "8"]
    nw = {"1": 0.5, "2": 0.5, "3": 0.1, "4": 0.1, "5": 0.5, "6": 0.5, "7": 0.1, "8": 0.1}

    def _eval(nodes: list[str]) -> tuple[float, dict[str, Any]]:
        s = set(nodes)
        if s == {"1", "2", "5", "6"}:
            return 300.0, {"hybrid": True}
        if s == set(t_a):
            return 120.0, {}
        if s == set(t_b):
            return 115.0, {}
        return 100.0, {}

    best_n, best_sc, best_meta, st = ets.path_relink_elite_trees(
        [t_a, t_b],
        tg,
        "0",
        _eval,
        node_weights=nw,
        max_guides=2,
        max_evals=24,
    )
    assert best_sc == pytest.approx(300.0)
    assert set(best_n) == {"1", "2", "5", "6"}
    assert best_meta.get("hybrid") is True
    assert st["improvements"] >= 1
    assert st["trajectories"] == 2


def test_socket_radius_bonuses_and_trust_region_slp() -> None:
    # Star-like graph off root 0 with two jewel sockets ("2" dead corner, "3" dense radius socket) + smalls
    adj = {
        "0": ("1", "2", "3", "4", "5"),
        "1": ("0",),
        "2": ("0",),
        "3": ("0",),
        "4": ("0",),
        "5": ("0",),
    }
    eff = {
        "0": {},
        "1": {"name": "Attr1", "isGenericAttribute": True},
        "2": {"name": "DeadCornerSocket", "isJewelSocket": True},
        "3": {"name": "DenseCenterSocket", "isJewelSocket": True},
        "4": {"name": "Not4", "isNotable": True},
        "5": {"name": "Not5", "isNotable": True},
    }
    tg = _make_tg(adj, eff)
    graph = ets.IndexedTreeGraph.from_tree_graph(tg, "0")
    node_stats = {
        "1": {"dex": 5.0},
        "2": {},
        "3": {},
        "4": {"inc_attack": 15.0},
        "5": {"inc_attack": 12.0},
    }
    jac = {
        "inc_attack": {"boss": 0.004, "clear": 0.004, "exp_clear": 0.004, "pool": 0.0, "ehp": 0.0, "mana": 0.0},
        "dex": {"boss": 0.0, "clear": 0.0, "exp_clear": 0.0, "pool": 0.0, "ehp": 0.0, "mana": 0.0},
    }

    # 1. Default socket_radius_bonuses=None gives identical weight to both sockets
    w_base = ets.score_all_nodes_from_jacobian(graph, node_stats, jac, socket_value=0.05)
    assert w_base[graph.nid_to_idx["2"]] == pytest.approx(0.05)
    assert w_base[graph.nid_to_idx["3"]] == pytest.approx(0.05)

    # 2. Supplying socket_radius_bonuses differentiates sockets cleanly
    w_rad = ets.score_all_nodes_from_jacobian(
        graph, node_stats, jac, socket_value=0.05, socket_radius_bonuses={"3": 0.12, "2": -0.02}
    )
    assert w_rad[graph.nid_to_idx["3"]] == pytest.approx(0.17)
    assert w_rad[graph.nid_to_idx["2"]] == pytest.approx(0.03)
    # Non-socket nodes are completely unaffected
    assert w_rad[graph.nid_to_idx["4"]] == pytest.approx(w_base[graph.nid_to_idx["4"]])

    # 3. Proximal trust-region bonus: +lam on non-attr incumbent, +0.5*lam on attr incumbent, 0 on root
    inc = [graph.root_idx, graph.nid_to_idx["1"], graph.nid_to_idx["4"]]
    w_prox = ets.score_all_nodes_from_jacobian(
        graph, node_stats, jac, socket_value=0.05, incumbent_indices=inc, prox_lambda=0.10
    )
    assert w_prox[graph.root_idx] == pytest.approx(0.0)
    assert w_prox[graph.nid_to_idx["4"]] == pytest.approx(w_base[graph.nid_to_idx["4"]] + 0.10)
    assert w_prox[graph.nid_to_idx["1"]] == pytest.approx(w_base[graph.nid_to_idx["1"]] + 0.05)
    assert w_prox[graph.nid_to_idx["5"]] == pytest.approx(w_base[graph.nid_to_idx["5"]])

    # 4. solve_global_passive_tree wires trust-region + socket_radius_bonuses cleanly in standard profile,
    #    and skips TR/LNS/relinking in pareto_profile="fast"
    def _eval_tree(nodes: list[str]) -> tuple[float, dict[str, Any]]:
        sc = 10.0
        for n in nodes:
            if n == "3":
                sc += 50.0
            elif n == "4":
                sc += 20.0
            elif n == "5":
                sc += 15.0
            elif n == "2":
                sc += 5.0
        return sc, {"boss_dps": sc, "clear_dps": sc, "pool": 100.0, "ehp": 100.0}

    def _delta_factory(_center: list[str]):
        def _delta(d: dict[str, float]) -> dict[str, float]:
            v = 100.0 + float(d.get("inc_attack", 0.0))
            return {"boss": v, "clear": v, "pool": 100.0, "ehp": 100.0, "mana": 0.0}

        return _delta

    res_std = ets.solve_global_passive_tree(
        tg,
        "0",
        budget=2,
        node_stats=node_stats,
        eval_tree_fn=_eval_tree,
        make_stat_delta_eval_fn=_delta_factory,
        initial_nodes=["2", "5"],
        max_sockets=1,
        max_iters=2,
        pareto_profile="standard",
        socket_radius_bonuses={"3": 0.25},
        do_local_polish=False,
    )
    assert set(res_std.nodes) == {"3", "4"}
    assert res_std.stats["trust_region"]["enabled"] is True
    assert res_std.stats["trust_region"]["dp_runs"] > 0

    res_fast = ets.solve_global_passive_tree(
        tg,
        "0",
        budget=2,
        node_stats=node_stats,
        eval_tree_fn=_eval_tree,
        make_stat_delta_eval_fn=_delta_factory,
        initial_nodes=["2", "5"],
        max_sockets=1,
        max_iters=2,
        pareto_profile="fast",
        do_local_polish=False,
    )
    assert res_fast.stats["trust_region"]["enabled"] is False
    assert res_fast.stats["trust_region"]["dp_runs"] == 0
    assert res_fast.stats["lns"]["rounds"] == 0
    assert res_fast.stats["path_relinking"]["trajectories"] == 0


def test_zobrist_splitmix64_determinism_xor_swap_and_collision_safety() -> None:
    # 1. Deterministic SplitMix64 golden vector & 64-bit bounds
    assert ep.splitmix64(0) == 0xE220A8397B1DCDAF
    assert 0 <= ep.splitmix64(123456789) < (1 << 64)

    # 2. Order independence, domain separation, non-numeric IDs, and O(1) xor_swap parity
    h1 = ep.ZobristTreeHasher()
    h2 = ep.ZobristTreeHasher()
    base = ["50986", "102", "alpha", "77"]
    assert h1.hash_tree(base, ["10"], ["20"]) == h2.hash_tree(list(reversed(base)), ["10"], ["20"])
    assert h1.hash_tree(["10"], [], []) != h1.hash_tree([], ["10"], [])
    assert h1.hash_tree([], ["10"], []) != h1.hash_tree([], [], ["10"])

    base_z = h1.hash_tree(base, ["10"], ["20"])
    swapped_z = h1.xor_swap(base_z, "alpha", "beta", domain=0)
    assert swapped_z == h1.hash_tree(["50986", "102", "beta", "77"], ["10"], ["20"])

    # 3. Collision-safe exact canonical `_state_cache_key` confirmation:
    #    Deliberately force TWO DISTINCT states to share the exact same 64-bit tree_hash!
    backing: dict[Any, Any] = {}
    zcache = ep.ZobristStateCache(backing_cache=backing)
    key_a = ep._state_cache_key(["1", "2"], [], [], {"S": ("SupA",)}, {"anoint": "A"})
    key_b = ep._state_cache_key(["1", "3"], [], [], {"S": ("SupA",)}, {"anoint": "A"})
    forced_hash = 0xDEADBEEFCAFEBABE

    zcache.store(key_a, (100.0, {"state": "A"}), tree_hash=forced_hash)
    found_a, val_a = zcache.lookup(key_a, tree_hash=forced_hash)
    assert found_a is True and val_a == (100.0, {"state": "A"})

    # Looking up key_b with the EXACT SAME colliding 64-bit hash MUST NOT return key_a's value!
    found_b, val_b = zcache.lookup(key_b, tree_hash=forced_hash)
    assert found_b is False and val_b is None
    assert zcache.collisions == 1

    # Storing key_b under the same colliding bucket must preserve BOTH key_a and key_b accurately
    zcache.store(key_b, (250.0, {"state": "B"}), tree_hash=forced_hash)
    assert zcache.lookup(key_a, tree_hash=forced_hash) == (True, (100.0, {"state": "A"}))
    assert zcache.lookup(key_b, tree_hash=forced_hash) == (True, (250.0, {"state": "B"}))
    assert backing[key_a] == (100.0, {"state": "A"})
    assert backing[key_b] == (250.0, {"state": "B"})

    # 4. End-to-end cache reuse between polish_stage_to_fixed_point and audit_stage_optimality
    adj = {"0": ("1", "2"), "1": ("0",), "2": ("0",)}
    eff = {"0": {}, "1": {"name": "N1", "isNotable": True}, "2": {"name": "N2", "isNotable": True}}
    tg = _make_tg(adj, eff)
    shared_cache: dict[Any, Any] = {}
    eval_calls = 0

    def _counting_eval(nodes, _w1, _w2, _b, _d):
        nonlocal eval_calls
        eval_calls += 1
        return (20.0 if "2" in nodes else 10.0), {}

    pol = ep.polish_stage_to_fixed_point(["1"], {}, tg, "0", _counting_eval, eval_cache=shared_cache)
    assert pol.nodes == ["2"]
    assert pol.converged is True
    assert pol.stats["zobrist_collisions"] == 0
    calls_after_polish = eval_calls

    # Auditing with the same shared eval_cache hits the Zobrist-indexed cache with ZERO extra eval calls!
    aud = ep.audit_stage_optimality(
        "zobrist_reuse",
        pol.nodes,
        {},
        tg,
        "0",
        _counting_eval,
        eval_cache=shared_cache,
    )
    assert aud.is_provably_local_optimum is True
    assert eval_calls == calls_after_polish
    # Also verify tight deadline with cached baseline still behaves cleanly
    aud_dl = ep.audit_stage_optimality(
        "zobrist_dl",
        pol.nodes,
        {},
        tg,
        "0",
        _counting_eval,
        eval_cache=shared_cache,
        deadline=time.perf_counter() - 1.0,
    )
    assert aud_dl.baseline_score == pytest.approx(20.0)
