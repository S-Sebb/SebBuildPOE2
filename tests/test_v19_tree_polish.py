"""Wave v19 regression tests for core tree solver, exact polish, progression & skill search."""

from __future__ import annotations

import time
from typing import Any

import pytest

from sebbuild_poe2.core import exact_polish as ep
from sebbuild_poe2.core import exact_tree_solver as ets
from sebbuild_poe2.core import progression as prog
from sebbuild_poe2.core import skill_search as sks
from sebbuild_poe2.core import validators as val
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


def test_lineage_tier_gating_blocks_chase_gems_in_mid_polish_and_audit() -> None:
    chase_gem = "Amanamu's Tithe"
    reg_a = "Armour Break III"
    reg_b = "Behead II"
    pool = {"Shadow Assault": [reg_a, reg_b, chase_gem]}
    init_bars = {"Shadow Assault": (reg_a,)}

    def _eval_bars(bars: dict[str, tuple[str, ...]]) -> tuple[float, dict[str, Any]]:
        sups = set(bars["Shadow Assault"])
        sc = 10.0
        if reg_a in sups:
            sc += 5.0
        if reg_b in sups:
            sc += 4.0
        if chase_gem in sups:
            sc += 500.0
        return sc, {}

    # skill_search with tier="mid" MUST NOT select chase-only Lineage gem
    s_mid = sks.optimize_all_skill_supports_fixed_point(
        init_bars,
        _eval_bars,
        char_lv=85,
        max_support_tier=5,
        allow_lineage=True,
        tier="mid",
        candidate_pools_by_skill=pool,
        max_links_by_skill={"Shadow Assault": 2},
    )
    assert chase_gem not in s_mid.skill_bars["Shadow Assault"]
    assert set(s_mid.skill_bars["Shadow Assault"]) == {reg_a, reg_b}

    # With tier="chase", the same optimizer DOES pick the chase Lineage gem
    s_chase = sks.optimize_all_skill_supports_fixed_point(
        init_bars,
        _eval_bars,
        char_lv=95,
        max_support_tier=5,
        allow_lineage=True,
        tier="chase",
        candidate_pools_by_skill=pool,
        max_links_by_skill={"Shadow Assault": 2},
    )
    assert chase_gem in s_chase.skill_bars["Shadow Assault"]

    # exact_polish + audit_stage_optimality also thread `tier=` cleanly
    tg = _make_tg({"0": ("1",), "1": ("0",)}, {"0": {}, "1": {"name": "N1", "isNotable": True}})
    eval_stage = lambda _n, _w1, _w2, b, _d: _eval_bars(b)

    p_mid = ep.polish_stage_to_fixed_point(
        ["1"],
        init_bars,
        tg,
        "0",
        eval_stage,
        char_lv=85,
        max_support_tier=5,
        allow_lineage=True,
        tier="mid",
        candidate_pools_by_skill=pool,
        max_links_by_skill={"Shadow Assault": 2},
    )
    assert chase_gem not in p_mid.skill_bars["Shadow Assault"]

    aud_mid = ep.audit_stage_optimality(
        "mid_tier_gate",
        ["1"],
        p_mid.skill_bars,
        tg,
        "0",
        eval_stage,
        char_lv=85,
        max_support_tier=5,
        allow_lineage=True,
        tier="mid",
        candidate_pools_by_skill=pool,
        max_links_by_skill={"Shadow Assault": 2},
        audit_passives=False,
    )
    assert aud_mid.improving_support_swaps == []
    assert aud_mid.support_audit_complete is True


def test_lineage_cross_skill_transfer_in_skill_search_polish_and_audit() -> None:
    lin = "Amanamu's Tithe"
    reg_a = "Armour Break III"
    reg_b = "Behead II"
    pool = {
        "Shadow Assault": [lin, reg_a, reg_b],
        "Cyclone": [lin, reg_a, reg_b],
    }
    # Shadow Assault holds `lin` (+5) and `reg_a` (+4); Cyclone holds `reg_b` (+4).
    # Single-skill replacing `lin` on Shadow Assault with `reg_b` gives +2 < +5 (strict single-skill loss!),
    # while transferring `lin` from Shadow Assault -> Cyclone gives Cyclone +100!
    init_bars = {
        "Shadow Assault": (lin, reg_a),
        "Cyclone": (reg_b,),
    }

    def _eval_bars(bars: dict[str, tuple[str, ...]]) -> tuple[float, dict[str, Any]]:
        sa = set(bars["Shadow Assault"])
        cyc = set(bars["Cyclone"])
        sc = 0.0
        if lin in sa:
            sc += 5.0
        if reg_a in sa:
            sc += 4.0
        if reg_b in sa:
            sc += 2.0
        if lin in cyc:
            sc += 100.0
        if reg_b in cyc:
            sc += 4.0
        if reg_a in cyc:
            sc += 1.0
        return sc, {}

    # 1. skill_search transfers `lin` from Shadow Assault to Cyclone and refills Shadow Assault
    res = sks.optimize_all_skill_supports_fixed_point(
        init_bars,
        _eval_bars,
        char_lv=95,
        max_support_tier=5,
        allow_lineage=True,
        tier="chase",
        candidate_pools_by_skill=pool,
        max_links_by_skill={"Shadow Assault": 2, "Cyclone": 2},
        min_links_by_skill={"Shadow Assault": 2, "Cyclone": 1},
    )
    assert lin in res.skill_bars["Cyclone"]
    assert lin not in res.skill_bars["Shadow Assault"]
    assert res.score >= 109.0

    # 2. audit_stage_optimality detects the missing transfer before polish, and certifies after polish
    tg = _make_tg({"0": ("1",), "1": ("0",)}, {"0": {}, "1": {"name": "N1", "isNotable": True}})
    eval_stage = lambda _n, _w1, _w2, b, _d: _eval_bars(b)

    aud_before = ep.audit_stage_optimality(
        "pre_transfer",
        ["1"],
        init_bars,
        tg,
        "0",
        eval_stage,
        char_lv=95,
        max_support_tier=5,
        allow_lineage=True,
        tier="chase",
        candidate_pools_by_skill=pool,
        max_links_by_skill={"Shadow Assault": 2, "Cyclone": 2},
        audit_passives=False,
    )
    assert any("->" in sk and lin in sups for sk, sups, _ in aud_before.improving_support_swaps)

    pol = ep.polish_stage_to_fixed_point(
        ["1"],
        init_bars,
        tg,
        "0",
        eval_stage,
        char_lv=95,
        max_support_tier=5,
        allow_lineage=True,
        tier="chase",
        candidate_pools_by_skill=pool,
        max_links_by_skill={"Shadow Assault": 2, "Cyclone": 2},
        min_links_by_skill={"Shadow Assault": 2, "Cyclone": 1},
    )
    assert lin in pol.skill_bars["Cyclone"]
    assert lin not in pol.skill_bars["Shadow Assault"]
    assert pol.converged is True


def test_exact_polish_attr_bridge_deadline_2swap_and_ws3() -> None:
    # 1. Unsplit attribute-bridge swap (Slice 09 #3): root 0, alloc {1, 2, 3}, attr node 4 bridges 0-4-2 & 0-4-3
    adj = {
        "0": ("1", "4"),
        "1": ("0", "2", "3"),
        "2": ("1", "4"),
        "3": ("1", "4"),
        "4": ("0", "2", "3"),
    }
    eff = {
        "0": {},
        "1": {"name": "Small1"},
        "2": {"name": "Notable2", "isNotable": True},
        "3": {"name": "Notable3", "isNotable": True},
        "4": {"name": "AttrBridge", "isGenericAttribute": True},
    }
    tg = _make_tg(adj, eff)
    scores = {"1": 1.0, "2": 5.0, "3": 5.0, "4": 3.0}
    eval_fn = lambda nodes, _w1, _w2, _b, _d: (sum(scores[n] for n in nodes), {})

    aud = ep.audit_stage_optimality("attr_bridge", ["1", "2", "3"], {}, tg, "0", eval_fn)
    assert any(u == "1" and v == "4" for u, v, _ in aud.improving_passive_swaps)

    pol = ep.polish_stage_to_fixed_point(["1", "2", "3"], {}, tg, "0", eval_fn)
    assert set(pol.nodes) == {"2", "3", "4"}
    assert pol.converged is True

    # 2. Expired deadline during support phase must NEVER report converged=True
    def _slow_eval(nodes, _w1, _w2, _b, _d):
        time.sleep(0.02)
        return (sum(scores.get(n, 0.0) for n in nodes), {})

    pol_dl = ep.polish_stage_to_fixed_point(
        ["1", "2", "3"],
        {"Shadow Assault": ("Armour Break III",)},
        tg,
        "0",
        _slow_eval,
        candidate_pools_by_skill={"Shadow Assault": ["Armour Break III", "Behead II", "Close Combat II"]},
        deadline=time.perf_counter() + 0.005,
    )
    assert pol_dl.converged is False

    # 3. audit_2swap_supports=False keeps support_audit_complete=True (fast-mode compat)
    #    while honestly setting support_2swap_audit_complete=False when 2-swaps were skipped
    aud_no2 = ep.audit_stage_optimality(
        "fast_2swap_flag",
        ["2", "3", "4"],
        {"Shadow Assault": ("Close Combat II", "Rapid Attacks II")},
        tg,
        "0",
        lambda _n, _w1, _w2, _b, _d: (10.0, {}),
        candidate_pools_by_skill={
            "Shadow Assault": ["Close Combat II", "Rapid Attacks II", "Armour Break III", "Behead II"]
        },
        max_links_by_skill={"Shadow Assault": 2},
        audit_passives=False,
        audit_2swap_supports=False,
    )
    assert aud_no2.support_audit_complete is True
    assert aud_no2.support_2swap_audit_complete is False

    # 4. ws3_nodes parameter is accepted, disjointness-protected, and counted
    adj3 = {
        "0": ("1", "2"),
        "1": ("0", "3", "5"),
        "2": ("0", "3"),
        "3": ("1", "2", "4"),
        "4": ("3",),
        "5": ("1",),
    }
    eff3 = {k: {"name": f"N{k}", "isNotable": True} for k in adj3}
    tg3 = _make_tg(adj3, eff3)
    aud_ws3 = ep.audit_stage_optimality(
        "ws3_audit",
        ["1", "3"],
        {},
        tg3,
        "0",
        lambda n, w1, w2, _b, _d: (float(len(n) + len(w1) + len(w2)), {}),
        ws1_nodes=["4"],
        ws2_nodes=[],
        ws3_nodes=["5"],
    )
    assert aud_ws3.ws3_node_count == 1
    # Dropping "1" disconnects ws3 node "5", so "1" must not be swapped out for "2"
    assert all(u != "1" for u, _, _ in aud_ws3.improving_passive_swaps)


def test_ws_split_exact_protects_required_nodes_in_ws1_and_ws2() -> None:
    # Slice 08 H2 repro: root 0 -> 2 -> 1 (WS1, REQUIRED!), 2 -> 3 (WS2), 2 -> 4 (higher-value candidate)
    adj = {
        "0": ("2",),
        "2": ("0", "1", "3", "4"),
        "1": ("2",),
        "3": ("2",),
        "4": ("2",),
    }
    eff = {
        "0": {},
        "1": {"name": "ReqWS1", "isNotable": True},
        "2": {"name": "Hub", "isNotable": True},
        "3": {"name": "BossLeaf", "isNotable": True},
        "4": {"name": "BetterClear", "isNotable": True},
    }
    tg = _make_tg(adj, eff)

    def _eval_split(sh: list[str], w1: list[str], w2: list[str]) -> tuple[float, dict[str, Any]]:
        s1 = set(sh) | set(w1)
        s2 = set(sh) | set(w2)
        val_map = {"2": 10.0, "1": 1.0, "3": 10.0, "4": 100.0}
        return sum(val_map[n] for n in s1) + sum(val_map[n] for n in s2), {}

    res = ets.solve_ws_split_exact(
        ["2"],
        tg,
        "0",
        _eval_split,
        initial_ws1=["1"],
        initial_ws2=["3"],
        clear_node_weights={"1": 1.0, "2": 10.0, "3": 1.0, "4": 100.0},
        boss_node_weights={"1": 1.0, "2": 10.0, "3": 10.0, "4": 1.0},
        max_ws_points=1,
        required_nodes=["1"],
        allow_asymmetric=False,
    )
    # Required node "1" starting in WS1 MUST remain in set 1 (`shared | ws1`)!
    assert "1" in (set(res.shared_nodes) | set(res.ws1_nodes))


def test_exhaustive_local_polish_evicts_5_node_dead_cluster_atomically() -> None:
    # Slice 13 HIGH repro: root 0 -> hub 1 -> 5-node dead cluster (10-11-12-13-14)
    # and 5 high-value connected frontier nodes (20..24) where 1-for-1 moves give 0 gain because
    # 10 is an attribute stem gating a notable 14 (removing any single node 11..13 breaks connectivity or
    # leaves 10 with no notable, and 20..24 carry a synergistic 5-node cluster bonus!).
    adj = {
        "0": ("1",),
        "1": ("0", "10", "20", "21", "22", "23", "24"),
        "10": ("1", "11"),
        "11": ("10", "12"),
        "12": ("11", "13"),
        "13": ("12", "14"),
        "14": ("13",),
        "20": ("1",),
        "21": ("1",),
        "22": ("1",),
        "23": ("1",),
        "24": ("1",),
    }
    eff = {
        "0": {},
        "1": {"name": "Hub", "isNotable": True},
        "10": {"name": "AttrStem", "isGenericAttribute": True},
        "11": {"name": "Dead1"},
        "12": {"name": "Dead2"},
        "13": {"name": "Dead3"},
        "14": {"name": "DeadNotable", "isNotable": True},
        "20": {"name": "Good1", "isNotable": True},
        "21": {"name": "Good2", "isNotable": True},
        "22": {"name": "Good3", "isNotable": True},
        "23": {"name": "Good4", "isNotable": True},
        "24": {"name": "Good5", "isNotable": True},
    }
    tg = _make_tg(adj, eff)
    dead_cluster = {"10", "11", "12", "13", "14"}
    good_cluster = {"20", "21", "22", "23", "24"}
    nw = {n: (0.0 if n in dead_cluster else 0.05) for n in adj if n != "0"}

    def _eval(nodes: list[str]) -> tuple[float, dict[str, Any]]:
        s = set(nodes)
        # Only strictly improves when all 5 dead nodes are evicted together for the 5 good nodes
        if good_cluster.issubset(s):
            return 250.0, {}
        return 100.0, {}

    out_nodes, out_sc, _, st = ets.exhaustive_local_polish(
        ["1", "10", "11", "12", "13", "14"],
        tg,
        "0",
        _eval,
        node_weights=nw,
        required_nodes=["1"],
    )
    assert out_sc == pytest.approx(250.0)
    assert set(out_nodes) == {"1", "20", "21", "22", "23", "24"}
    assert st["swaps_branch"] >= 1


def test_jacobian_illegal_stat_never_rewards_negative_values() -> None:
    # Slice 08 M1 repro: stat "bad_flag" fails legality when perturbed positively or negatively.
    adj = {"0": ("1", "2"), "1": ("0",), "2": ("0",)}
    eff = {"0": {}, "1": {"name": "NegBad"}, "2": {"name": "PosBad"}}
    tg = _make_tg(adj, eff)
    graph = ets.IndexedTreeGraph.from_tree_graph(tg, "0")
    node_stats = {
        "1": {"bad_flag": -1.0},
        "2": {"bad_flag": 1.0},
    }

    def _eval_delta(deltas: dict[str, float]) -> dict[str, float] | None:
        if "bad_flag" in deltas and deltas["bad_flag"] != 0.0:
            return None
        return {"boss": 1000.0, "clear": 1000.0, "pool": 1000.0, "ehp": 1000.0, "mana": 100.0}

    jac, _ = ets.compute_smooth_stat_jacobian(node_stats, _eval_delta, reachable_nids=graph.idx_to_nid)
    weights = ets.score_all_nodes_from_jacobian(graph, node_stats, jac)
    w1 = weights[graph.nid_to_idx["1"]]
    w2 = weights[graph.nid_to_idx["2"]]
    assert w1 <= 0.0, f"Negative illegal stat got positive reward {w1}!"
    assert w2 < 0.0, f"Positive illegal stat must remain penalized, got {w2}"


def test_spanning_tree_unlock_prereqs_and_repair_hygiene_and_nested_dp() -> None:
    # 1. H1: unlock_prereqs ancestor ordering in build_spanning_tree (synthetic cycle where BFS violates prereq)
    # Root 0 -> 2 (dist 1, requires prereq 1), Root 0 -> 1 (dist 1), 1 - 2
    adj_u = {"0": ("1", "2"), "1": ("0", "2"), "2": ("0", "1")}
    eff_u = {"0": {}, "1": {"name": "Prereq"}, "2": {"name": "Locked"}}
    tg_u = _make_tg(adj_u, eff_u, unlock_prereqs={"2": frozenset({"1"})})
    gu = ets.IndexedTreeGraph.from_tree_graph(tg_u, "0")
    for mode in ("bfs", "prize_mild", "prize_strong"):
        order, parent = ets.build_spanning_tree(gu, mode=mode, node_scores=[0.0, 0.1, 0.5])
        assert len(order) == gu.n
        u_idx = gu.nid_to_idx["2"]
        r_idx = gu.nid_to_idx["1"]
        # Walk ancestors of u_idx
        anc = set()
        cur = parent[u_idx]
        while cur != -1:
            anc.add(cur)
            cur = parent[cur]
        assert r_idx in anc, f"mode={mode} violated unlock_prereqs ancestor invariant"

    # 2. M3: repair_tree_hygiene handles len(alloc) == budget + 1 via 2-drop (attr, leaf) + 1-refill
    adj_r = {
        "0": ("1", "3", "4"),
        "1": ("0", "2"),
        "2": ("1",),
        "3": ("0",),
        "4": ("0",),
    }
    eff_r = {
        "0": {},
        "1": {"name": "Attr", "isGenericAttribute": True},
        "2": {"name": "Notable", "isNotable": True},
        "3": {"name": "Req", "isNotable": True},
        "4": {"name": "Free", "isNotable": True},
    }
    tg_r = _make_tg(adj_r, eff_r)
    repaired = ets.repair_tree_hygiene(
        ["1", "2", "3"],
        tg_r,
        "0",
        budget=2,
        node_weights={"1": 0.0, "2": 0.1, "3": 1.0, "4": 0.5},
        required_nodes=["3"],
    )
    assert repaired == ["3", "4"]

    # 3. M2: solve_nested_progression_dp does not add coupling_bonus to 0-weight Early nodes & excludes forbidden
    adj_n = {"0": ("1", "2", "3"), "1": ("0",), "2": ("0",), "3": ("0",)}
    eff_n = {
        "0": {},
        "1": {"name": "Act1Good", "isNotable": True},
        "2": {"name": "EarlyDead", "isNotable": True},
        "3": {"name": "Forbidden", "isNotable": True},
    }
    tg_n = _make_tg(adj_n, eff_n)
    nres = ets.solve_nested_progression_dp(
        tg_n,
        "0",
        [("Act 1", 1)],
        {"Act 1": {"1": 0.005, "2": 0.0, "3": 10.0}},
        lambda _sn, nl: (sum({"1": 5.0, "2": 0.0, "3": 99.0}[x] for x in nl), {}),
        early_nodes=["2"],
        max_terminal_removals=1,
        forbidden_nodes=["3"],
        coupling_bonus=0.05,
        use_cpp=False,
    )
    assert nres.stage_trees["Act 1"] == ["1"]


def test_progression_travel_rounding_parity_and_excluded_articulation() -> None:
    # 1. Slice 09 #11: fractional raw attribute before % scaling matches between planner and validator
    plan = prog.plan_stage_travel_attributes(
        stage_nodes={"Early": ["1"]},
        stage_reqs={"Early": (16, 0, 0)},
        travel_node_ids=[],
        base_attrs=(10.9, 0, 0),  # type: ignore[arg-type]
        stage_attr_mults={"Early": (1.5, 1.0, 1.0)},
        stage_active_gems={
            "Early": [val.ActiveGemRequirement(name="TestGem", level=15, req_str=16, req_dex=0, req_int=0)]
        },
    )
    assert plan.attrs_by_stage["Early"][0] == 16
    assert not any("TestGem" in e or "Str" in e for e in plan.errors), f"Unexpected rounding errors: {plan.errors}"

    # 2. Slice 09 #10a: line tree with excluded articulation raises loudly instead of silently returning []
    line_adj = {"1": ["2"], "2": ["1", "3"], "3": ["2", "4"], "4": ["3"]}
    with pytest.raises(ValueError, match="cannot reach budget=2"):
        prog.grow_campaign_progression(
            ["2", "3", "4"],
            {"Act 1": 2},
            "1",
            line_adj,
            excluded_nodes_by_stage={"Act 1": {"2"}},
        )

    # 3. Slice 09 #10b: future exclusion lookahead routes cleanly through alternate branch without crashing
    fork_adj = {
        "1": ["2", "5"],
        "2": ["1", "3"],
        "3": ["2"],
        "5": ["1", "6"],
        "6": ["5"],
    }
    grown = prog.grow_campaign_progression(
        ["2", "3", "5", "6"],
        {"Act 1": 1, "Act 2": 2},
        "1",
        fork_adj,
        excluded_nodes_by_stage={"Act 2": {"2"}},
    )
    assert grown["Act 1"] == ["5"]
    assert grown["Act 2"] == ["5", "6"]
