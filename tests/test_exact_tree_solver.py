"""Unit tests for the shared Sequential Exact Global Tree Solver and Chayula jewel preservation."""

from __future__ import annotations

import itertools
import random

import pytest

from sebbuild_poe2.core import exact_tree_solver as ets
from sebbuild_poe2.core.tree_audit import audit_attribute_node_hygiene
from sebbuild_poe2.core.tree_graph import TreeGraph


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


def test_solve_global_passive_tree_blank_slate_all_4282_nodes() -> None:
    """Blank-slate solve over ALL ~4,282 reachable Monk nodes produces a connected, unlock-legal, zero-bloat tree."""
    from sebbuild_poe2.invoker import sim as v7sim
    from sebbuild_poe2.invoker import sim_base as v10

    tg = TreeGraph("Monk", roots=[v10.START_ID])
    budget = 65

    def _agg_stats(nodes: list[str], extra: dict[str, float] | None = None) -> dict[str, float]:
        tot: dict[str, float] = {}
        for nid in nodes:
            for k, v in (v7sim.V7_NODE_STATS.get(nid) or {}).items():
                tot[k] = tot.get(k, 0.0) + float(v)
        if extra:
            for k, v in extra.items():
                tot[k] = tot.get(k, 0.0) + float(v)
        return tot

    def _metrics(tot: dict[str, float]) -> dict[str, float]:
        boss = (
            1000.0
            * (
                1.0
                + 0.01 * tot.get("inc_chaos", 0.0)
                + 0.01 * tot.get("inc_dagger", 0.0)
                + 0.01 * tot.get("inc_attack", 0.0)
            )
            * (1.0 + 0.015 * tot.get("crit_multi", 0.0) + 0.02 * tot.get("attack_speed", 0.0))
            * (1.0 + 0.15 * min(2.0, tot.get("shade_limit", 0.0)))
        )
        clear = boss * (1.0 + 0.01 * tot.get("aoe_inc", 0.0))
        pool = 2000.0 * (1.0 + 0.012 * tot.get("es_pct", 0.0) + 0.005 * tot.get("body_es_inc", 0.0))
        ehp = pool * (1.0 + 0.008 * tot.get("evasion_pct", 0.0) + 0.10 * min(1.0, tot.get("spectral_ward", 0.0)))
        mana = 0.4 + 0.005 * tot.get("mana_regen_pct", 0.0)
        return {"boss": boss, "clear": clear, "pool": pool, "ehp": ehp, "mana": mana}

    def _eval_tree(nodes: list[str]) -> tuple[float, dict[str, float]]:
        m = _metrics(_agg_stats(nodes))
        socks = sum(1 for n in nodes if tg.eff_nodes.get(n, {}).get("isJewelSocket"))
        sc = m["boss"] * (1.0 + 0.04 * socks) + 0.15 * m["pool"]
        return sc, m

    def _make_delta(center: list[str]):
        base = _agg_stats(center)

        def _dfn(deltas: dict[str, float]) -> dict[str, float]:
            tot = dict(base)
            for k, v in deltas.items():
                tot[k] = tot.get(k, 0.0) + float(v)
            return _metrics(tot)

        return _dfn

    sol = ets.solve_global_passive_tree(
        tg,
        v10.START_ID,
        budget,
        v7sim.V7_NODE_STATS,
        _eval_tree,
        _make_delta,
        initial_nodes=None,
        max_iters=2,
        pareto_profile="fast",
        do_local_polish=True,
        polish_max_rounds=4,
        seed=1337,
    )
    assert sol.stats["reachable_nodes"] >= 4000
    assert len(sol.nodes) == budget
    assert tg.is_legal_allocation(set(sol.nodes) | {v10.START_ID})
    hyg = audit_attribute_node_hygiene(sol.nodes, tg.adj, tg.eff_nodes, root=v10.START_ID)
    assert hyg.is_clean, f"Expected zero attribute bloat, got {hyg}"
    # Verify smooth Jacobian captured boolean/flag stat (`shade_limit`) cleanly without blowing up
    assert sol.jacobian["shade_limit"]["boss"] > 0.0
    assert sol.jacobian["shade_limit"]["boss"] < 1.0


def test_optimize_invoker_jewels_preserves_chayula_params_and_no_route_seed_sockets() -> None:
    """Regression test: optimize_invoker_jewels preserves ALL Chayula / Original Sin / WP / ITB / Archon params."""
    from sebbuild_poe2.core import jewel_engine as je
    from sebbuild_poe2.invoker import optimizer as opt

    assert not hasattr(opt, "_route_seed_sockets"), "_route_seed_sockets must be deleted!"

    # Verify Chaos jewel profile unlocks inc_chaos / notable_extra_chaos / extra_chaos / Dominion / Pure Chaos
    geom = je.get_default_geometry()
    ps_cha = opt._invoker_jewel_profile("chase", (), geom, ascendancy="acolyte_of_chayula", ring_original_sin=True)
    assert "inc_chaos" in ps_cha.rare_prefix_keys
    assert any("notable_extra_chaos" in pair for pair in ps_cha.against_the_darkness_mod_pairs)
    assert any("extra_chaos" in pair for pair in ps_cha.hotw_prefix_pairs)
    assert any("Dominion" in tup or "Pure Chaos" in tup for tup in ps_cha.megalomaniac_notable_tuples)

    # Solve a real blank-slate Chayula Chase tree with Withering Disintegration (59451) and optimize jewels
    all_monk = opt.get_monk_ascendancies(include_all_monk=True)
    cha_asc = next(
        a
        for a in all_monk
        if a.get("ascendancy") == "acolyte_of_chayula"
        and (a.get("asc_overrides") or {}).get("chayula_archon")
        and (a.get("asc_overrides") or {}).get("chayula_gift")
        and (a.get("asc_overrides") or {}).get("chayula_lucid_dreaming")
        and (a.get("asc_overrides") or {}).get("chayula_waking_dream")
    )
    cha_cfg = {
        "tier": "chase",
        "ascendancy": "acolyte_of_chayula",
        "asc_nodes": list(cha_asc["asc_nodes"]),
        "asc_overrides": dict(cha_asc["asc_overrides"]),
        "amulet_mode": "solar",
        "use_solar": True,
        "weapon_style": "triple_ele",
        "weapon_base": "Honed Dagger",
        "ring_original_sin": True,
        "use_withering_presence": True,
        "withering_presence_prolonged": True,
        "use_despair": False,
        "lucid_flame": "purple",
        "herald_mode": "none",
        "use_cloak": False,
        "use_her_decl": False,
        "use_wind_dancer": False,
        "use_ghost_dance": False,
        "clarity_tier": 0,
        "precision_tier": 0,
        "use_blasphemy_curse": False,
        "buff": "none",
        "itb_supports": ["Abundant Remnants II", "Harmonic Remnants II", "Remnant Potency"],
        "archon_supports": [
            "Prolonged Duration II",
            "Close Combat II",
            "Concentrated Area",
            "Chaos Attunement",
            "Execute II",
        ],
        "sa_supports_override": [
            "Efficiency II",
            "Close Combat II",
            "Vorana's Siege",
            "Rigwald's Ferocity",
            "Chaos Attunement",
        ],
        "use_lavianga": True,
        "shroud_gem_lv_cap": 1,
        "anoint": "Celestial Concoction",
        "karui": "kaom",
    }
    nodes, r_pre, _ = opt.solve_invoker_passive_tree_global(
        "chase",
        cha_cfg,
        initial_nodes=None,
        required_nodes=("59451",),
        max_iters=2,
        pareto_profile="fast",
        do_local_polish=False,
    )
    assert r_pre is not None and opt.passes_hard_acceptance(r_pre, "chase")
    pre_boss = float(r_pre["bossing"]["sustained_dps"])

    jw_out = opt.optimize_invoker_jewels(
        "chase",
        nodes,
        amulet_anoint="Celestial Concoction",
        karui_lesson="kaom",
        asc_overrides=cha_cfg["asc_overrides"],
        use_solar_amulet=True,
        amulet_mode="solar",
        weapon_base="Honed Dagger",
        weapon_style="triple_ele",
        extra_spirit_buff="none",
        herald_mode="none",
        use_wind_dancer=False,
        use_ghost_dance=False,
        clarity_tier=0,
        precision_tier=0,
        use_her_decl=False,
        use_cloak=False,
        sa_supports_override=cha_cfg["sa_supports_override"],
        use_lavianga=True,
        shroud_gem_lv_cap=1,
        top_per_socket=4,
        top_joint_full_verify=4,
        **opt._extra_jewel_opt_kwargs(cha_cfg),
    )
    r_post = jw_out["eval_result"]
    assert r_post["ascendancy"] == "acolyte_of_chayula"
    assert r_post["ring_original_sin"] is True
    assert r_post["use_withering_presence"] is True
    assert list(r_post["itb_supports"]) == cha_cfg["itb_supports"]
    assert list(r_post["archon_supports"]) == cha_cfg["archon_supports"]
    assert float(r_post["bossing"]["sustained_dps"]) >= pre_boss * 0.98
