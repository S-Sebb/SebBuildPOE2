"""Wave 20A tests for pure-stdlib MMKP solver and incremental passive-swap delta evaluator."""

from __future__ import annotations

import copy
import itertools
import random
import time
from dataclasses import replace
from pathlib import Path

import pytest

from sebbuild_poe2.core import tree_graph as tg
from sebbuild_poe2.unified import mmkp, sim
from sebbuild_poe2.unified import optimizer as opt


def _brute_force_mmkp(
    groups: list[list[mmkp.MMKPCandidate]],
    resource_caps: tuple[float, ...],
    cost_cap: float | None = None,
) -> list[mmkp.MMKPSolution]:
    num_res = len(resource_caps)
    feas: list[mmkp.MMKPSolution] = []
    for idxs in itertools.product(*(range(len(g)) for g in groups)):
        val = 0.0
        cost = 0.0
        res = [0.0] * num_res
        used = 0
        ok = True
        for g, j in enumerate(idxs):
            c = groups[g][j]
            if c.limit_mask and (used & c.limit_mask):
                ok = False
                break
            used |= c.limit_mask
            val += c.value
            cost += c.cost
            for m in range(num_res):
                res[m] += c.resources[m]
        if not ok:
            continue
        if cost_cap is not None and cost > cost_cap + 1e-9:
            continue
        if any(res[m] > resource_caps[m] + 1e-9 for m in range(num_res)):
            continue
        feas.append(
            mmkp.MMKPSolution(
                indices=tuple(idxs),
                value=val,
                cost=cost,
                resources=tuple(res),
                feasible=True,
            )
        )
    feas.sort(key=lambda s: (-s.value, s.cost, s.indices))
    return feas


def _hamming(a: tuple[int, ...], b: tuple[int, ...]) -> int:
    return sum(1 for x, y in zip(a, b, strict=True) if x != y)


# ===========================================================================
# 1. MMKP solver tests
# ===========================================================================


def test_mmkp_edge_cases() -> None:
    empty_sol = mmkp.solve_mmkp_mheu([], resource_caps=(10.0, 5.0), cost_cap=20.0)
    assert empty_sol is not None and empty_sol.feasible and empty_sol.indices == ()
    assert mmkp.solve_mmkp_topk([], resource_caps=(10.0,), top_k=3) == [
        mmkp.MMKPSolution(indices=(), value=0.0, cost=0.0, resources=(0.0,), feasible=True)
    ]
    assert mmkp.solve_mmkp_mheu([[]], resource_caps=(1.0,)) is None
    assert mmkp.solve_mmkp_topk([[]], resource_caps=(1.0,)) == []
    assert (
        mmkp.solve_mmkp_topk(
            [[mmkp.MMKPCandidate("a", 0, 1.0, 1.0, (0.0,))]],
            resource_caps=(1.0,),
            top_k=0,
        )
        == []
    )

    # Impossible limit_mask conflict across 2 groups (both only offer bit 0b1).
    conflict_groups = [
        [mmkp.MMKPCandidate("a", 0, 5.0, 1.0, (0.0,), limit_mask=0b1)],
        [mmkp.MMKPCandidate("b", 1, 5.0, 1.0, (0.0,), limit_mask=0b1)],
    ]
    assert mmkp.solve_mmkp_mheu(conflict_groups, resource_caps=(10.0,)) is None
    assert mmkp.solve_mmkp_topk(conflict_groups, resource_caps=(10.0,)) == []

    # Mismatched resources vector length raises ValueError.
    with pytest.raises(ValueError, match="resources"):
        mmkp.solve_mmkp_mheu(
            [[mmkp.MMKPCandidate("a", 0, 1.0, 1.0, (0.0,))]],
            resource_caps=(1.0, 2.0),
        )


def test_mmkp_topk_and_mheu_match_bruteforce_random() -> None:
    rng = random.Random(20261228)
    mheu_exact_hits = 0
    feasible_cases = 0

    for trial in range(40):
        n_groups = rng.randint(3, 5)
        n_res = rng.randint(2, 4)
        groups: list[list[mmkp.MMKPCandidate]] = []
        for g in range(n_groups):
            k = rng.randint(2, 4)
            grp: list[mmkp.MMKPCandidate] = []
            for j in range(k):
                val = round(rng.uniform(-2.0, 20.0), 2)
                cost = round(rng.uniform(0.5, 10.0), 2)
                res = tuple(round(rng.uniform(-6.0, 8.0), 2) for _ in range(n_res))
                # Inject sparse Limit: 1 bits.
                mask = 0
                if rng.random() < 0.25:
                    mask |= 1 << rng.randint(0, 2)
                grp.append(mmkp.MMKPCandidate(f"g{g}_c{j}", g, val, cost, res, limit_mask=mask))
            groups.append(grp)

        # Caps include negative values to test negated min-floor constraints.
        caps = tuple(round(rng.uniform(-5.0, 14.0), 2) for _ in range(n_res))
        cost_cap = round(rng.uniform(8.0, 30.0), 2) if (trial % 3 != 0) else None

        bf = _brute_force_mmkp(groups, caps, cost_cap)
        mheu_sol = mmkp.solve_mmkp_mheu(groups, resource_caps=caps, cost_cap=cost_cap)
        topk = mmkp.solve_mmkp_topk(groups, resource_caps=caps, cost_cap=cost_cap, top_k=6)

        if not bf:
            assert topk == []
            assert mheu_sol is None or not mheu_sol.feasible
            continue

        feasible_cases += 1
        assert len(topk) >= 1
        # Exact global optimum value & feasibility parity.
        assert abs(topk[0].value - bf[0].value) < 1e-9
        assert topk[0].feasible is True
        if cost_cap is not None:
            assert topk[0].cost <= cost_cap + 1e-9
        for m in range(n_res):
            assert topk[0].resources[m] <= caps[m] + 1e-9
        # Check limit_mask disjointness on every returned solution.
        for s in topk:
            used = 0
            for g, j in enumerate(s.indices):
                cm = groups[g][j].limit_mask
                assert (used & cm) == 0
                used |= cm
            assert s.feasible is True
        # Check non-increasing value order.
        for a, b in itertools.pairwise(topk):
            assert a.value >= b.value - 1e-9

        assert mheu_sol is not None
        if mheu_sol.feasible:
            assert mheu_sol.value <= bf[0].value + 1e-9
            if abs(mheu_sol.value - bf[0].value) < 1e-9:
                mheu_exact_hits += 1

    assert feasible_cases >= 15
    assert mheu_exact_hits / feasible_cases >= 0.70


def test_mmkp_mheu_finds_1up_2down_escape() -> None:
    # Current greedy baseline picks j=0 in all 3 groups (cost 10+10+10=30, val 10+10+10=30).
    # Best move upgrades group 0 to j=1 (cost +10, val +20) funded by downgrading groups 1 and 2
    # (each cost -5, val -4), net cost 20+5+5=30, net val 30+6+6=42.
    # No single 1-up-1-down pair is feasible!
    g0 = [
        mmkp.MMKPCandidate("g0_mid", 0, 10.0, 10.0, (0.0,)),
        mmkp.MMKPCandidate("g0_big", 0, 30.0, 20.0, (0.0,)),
    ]
    g1 = [
        mmkp.MMKPCandidate("g1_low", 1, 6.0, 5.0, (0.0,)),
        mmkp.MMKPCandidate("g1_mid", 1, 10.0, 10.0, (0.0,)),
    ]
    g2 = [
        mmkp.MMKPCandidate("g2_low", 2, 6.0, 5.0, (0.0,)),
        mmkp.MMKPCandidate("g2_mid", 2, 10.0, 10.0, (0.0,)),
    ]
    sol = mmkp.solve_mmkp_mheu([g0, g1, g2], resource_caps=(10.0,), cost_cap=30.0)
    assert sol is not None and sol.feasible
    assert abs(sol.value - 42.0) < 1e-9
    assert sol.indices == (1, 0, 0)


def test_mmkp_topk_min_hamming_diversity_and_dominance() -> None:
    groups = [
        [
            mmkp.MMKPCandidate("g0_dom", 0, 2.0, 8.0, (5.0, 5.0), limit_mask=0b11),  # strictly dominated by g0_a
            mmkp.MMKPCandidate("g0_a", 0, 10.0, 5.0, (2.0, 1.0), limit_mask=0b01),
            mmkp.MMKPCandidate("g0_b", 0, 9.0, 4.0, (1.0, 2.0), limit_mask=0b00),
            mmkp.MMKPCandidate("g0_c", 0, 7.0, 2.0, (0.0, 0.0), limit_mask=0b00),
        ],
        [
            mmkp.MMKPCandidate("g1_a", 1, 10.0, 5.0, (2.0, 1.0), limit_mask=0b01),  # collides with g0_a
            mmkp.MMKPCandidate("g1_b", 1, 8.5, 4.0, (1.0, 1.0), limit_mask=0b00),
            mmkp.MMKPCandidate("g1_c", 1, 6.0, 2.0, (0.0, 0.0), limit_mask=0b00),
        ],
        [
            mmkp.MMKPCandidate("g2_a", 2, 10.0, 5.0, (1.0, 2.0), limit_mask=0b00),
            mmkp.MMKPCandidate("g2_b", 2, 8.0, 3.0, (1.0, 1.0), limit_mask=0b00),
            mmkp.MMKPCandidate("g2_c", 2, 5.0, 1.0, (0.0, 0.0), limit_mask=0b00),
        ],
    ]
    caps = (5.0, 5.0)
    cost_cap = 14.0
    bf = _brute_force_mmkp(groups, caps, cost_cap)

    # Exact top-K with min_hamming=0 matches brute force.
    exact_topk = mmkp.solve_mmkp_topk(groups, resource_caps=caps, cost_cap=cost_cap, top_k=5, min_hamming=0)
    assert [s.indices for s in exact_topk] == [s.indices for s in bf[:5]]
    # Dominated candidate g0_dom (idx 0) must never be selected.
    assert all(s.indices[0] != 0 for s in exact_topk)

    # Diverse top-K with min_hamming=2 enforces pairwise Hamming distance >= 2 and preserves optimum.
    div_topk = mmkp.solve_mmkp_topk(groups, resource_caps=caps, cost_cap=cost_cap, top_k=5, min_hamming=2)
    assert len(div_topk) >= 2
    assert abs(div_topk[0].value - bf[0].value) < 1e-9
    for i in range(len(div_topk)):
        for j in range(i + 1, len(div_topk)):
            assert _hamming(div_topk[i].indices, div_topk[j].indices) >= 2


def test_mmkp_topk_respects_node_and_time_limits() -> None:
    rng = random.Random(99)
    groups = [
        [
            mmkp.MMKPCandidate(
                f"g{g}_{j}",
                g,
                round(rng.uniform(1.0, 10.0), 2),
                round(rng.uniform(1.0, 10.0), 2),
                (round(rng.uniform(0.0, 5.0), 2),),
            )
            for j in range(6)
        ]
        for g in range(10)
    ]
    sols_n = mmkp.solve_mmkp_topk(groups, resource_caps=(100.0,), cost_cap=100.0, top_k=4, node_limit=50)
    assert len(sols_n) >= 1 and all(s.feasible for s in sols_n)
    sols_t = mmkp.solve_mmkp_topk(groups, resource_caps=(100.0,), cost_cap=100.0, top_k=4, time_limit_s=0.01)
    assert len(sols_t) >= 1 and all(s.feasible for s in sols_t)


def test_build_ring_pair_group_kalandra_and_limits() -> None:
    k_bit = 1 << 0
    lim_bit = 1 << 1
    r1_cands = [
        mmkp.MMKPCandidate("kalandra", 3, 0.0, 80.0, (0.0, 0.0), limit_mask=k_bit, payload="Kalandra's Touch"),
        mmkp.MMKPCandidate("ming", 3, 15.0, 10.0, (-30.0, 5.0), limit_mask=lim_bit, payload="Ming's Heart"),
        mmkp.MMKPCandidate("rare_a", 3, 12.0, 20.0, (-25.0, -10.0), limit_mask=0, payload="RareA"),
    ]
    r2_cands = [
        mmkp.MMKPCandidate("kalandra", 4, 0.0, 80.0, (0.0, 0.0), limit_mask=k_bit, payload="Kalandra's Touch"),
        mmkp.MMKPCandidate("ming", 4, 15.0, 10.0, (-30.0, 5.0), limit_mask=lim_bit, payload="Ming's Heart"),
        mmkp.MMKPCandidate("rare_b", 4, 8.0, 5.0, (-10.0, -5.0), limit_mask=0, payload="RareB"),
    ]
    is_k = lambda c: c.payload == "Kalandra's Touch"
    paired = mmkp.build_ring_pair_group(r1_cands, r2_cands, is_kalandra_fn=is_k)
    by_id = {c.cand_id: c for c in paired}

    # Double Kalandra and duplicate Limit: 1 Ming excluded.
    assert "kalandra+kalandra" not in by_id
    assert "ming+ming" not in by_id

    # Kalandra mirroring Ring2 rare_b doubles value & resources, sums costs, ORs limit_mask.
    k_rb = by_id["kalandra+rare_b"]
    assert k_rb.group_idx == 3
    assert k_rb.value == pytest.approx(16.0)
    assert k_rb.cost == pytest.approx(85.0)
    assert k_rb.resources == (-20.0, -10.0)
    assert k_rb.limit_mask == k_bit
    assert k_rb.payload == ("Kalandra's Touch", "RareB")

    # Symmetric: Ring1 rare_a mirrored by Ring2 Kalandra.
    ra_k = by_id["rare_a+kalandra"]
    assert ra_k.value == pytest.approx(24.0)
    assert ra_k.cost == pytest.approx(100.0)
    assert ra_k.resources == (-50.0, -20.0)
    assert ra_k.limit_mask == k_bit

    # Normal pair sums value, cost, resources.
    ra_rb = by_id["rare_a+rare_b"]
    assert ra_rb.value == pytest.approx(20.0)
    assert ra_rb.cost == pytest.approx(25.0)
    assert ra_rb.resources == (-35.0, -15.0)
    assert ra_rb.limit_mask == 0

    # End-to-end solve choosing Kalandra+RareA under budget=105 and res cap (-40, -15).
    sols = mmkp.solve_mmkp_topk([paired], resource_caps=(-40.0, -15.0), cost_cap=105.0, top_k=3)
    assert len(sols) == 1
    assert paired[sols[0].indices[0]].cand_id == "rare_a+kalandra"

    # make_pair_fn can filter/customize pairs.
    custom = mmkp.build_ring_pair_group(
        r1_cands,
        r2_cands,
        is_kalandra_fn=is_k,
        make_pair_fn=lambda a, b: (
            None
            if a.cand_id == "rare_a" and b.cand_id == "rare_b"
            else mmkp.MMKPCandidate(f"custom:{a.cand_id}+{b.cand_id}", 9, 1.0, 2.0, (0.0, 0.0))
        ),
    )
    assert all(c.cand_id.startswith("custom:") for c in custom)
    assert "custom:rare_a+rare_b" not in {c.cand_id for c in custom}

    with pytest.raises(ValueError, match="mismatch"):
        mmkp.build_ring_pair_group(
            [mmkp.MMKPCandidate("r1", 0, 1.0, 1.0, (0.0,))],
            [mmkp.MMKPCandidate("r2", 1, 1.0, 1.0, (0.0, 0.0))],
            is_kalandra_fn=lambda _: False,
        )


# ===========================================================================
# 2. Incremental passive-swap delta evaluator tests
# ===========================================================================


def _load_real_state(build_dir: str, results_file: str, stage_key: str) -> sim.BuildState:
    repo_root = Path(__file__).resolve().parents[1]
    res_path = repo_root / "builds" / build_dir / results_file
    ubr = opt.UnifiedBuildResults.load_json(res_path)
    return copy.deepcopy(ubr.stage(stage_key).state)


def _assert_sim_parity(delta_res: sim.SimResult, full_res: sim.SimResult, label: str) -> None:
    assert abs(delta_res.objective - full_res.objective) < 1e-9, (
        f"{label}: objective mismatch delta={delta_res.objective} full={full_res.objective}"
    )
    assert delta_res.legal == full_res.legal, f"{label}: legal mismatch"
    assert delta_res.violations == full_res.violations, (
        f"{label}: violations mismatch delta={delta_res.violations} full={full_res.violations}"
    )
    assert abs(delta_res.boss.dps - full_res.boss.dps) < 1e-9, f"{label}: boss.dps mismatch"
    assert abs(delta_res.clear.dps - full_res.clear.dps) < 1e-9, f"{label}: clear.dps mismatch"
    assert abs(delta_res.pob_ehp_est - full_res.pob_ehp_est) < 1e-9, f"{label}: pob_ehp_est mismatch"
    assert abs(delta_res.fun_score - full_res.fun_score) < 1e-9, f"{label}: fun_score mismatch"
    assert abs(delta_res.flashy_score - full_res.flashy_score) < 1e-9, f"{label}: flashy_score mismatch"


def _build_swap_cases(
    state: sim.BuildState, ctx: sim.EvalBaseContext
) -> list[tuple[str, tuple[str, ...], tuple[str, ...]]]:
    raw_nodes = tg.load_raw_tree()["nodes"]
    adj = ctx.graph.adj
    root_s = str(state.spec.tree_root)
    shared = list(state.shared_nodes)
    shared_set = set(shared)
    non_shared = ctx.non_shared_nodes

    cases: list[tuple[str, tuple[str, ...], tuple[str, ...]]] = []

    # 1. No-op & same-node overlap swap.
    if shared:
        cases.append(("noop_empty", (), ()))
        cases.append(("noop_same_node", (shared[0],), (shared[0],)))

    # 2. Find leaf nodes in shared_nodes and valid frontier neighbors.
    leaves = [
        n
        for n in shared
        if n not in non_shared
        and n not in ctx.sensitive_nodes
        and sum(1 for nb in adj.get(n, ()) if nb in shared_set or nb == root_s) <= 1
    ]
    frontier: list[str] = []
    seen_f: set[str] = set()
    for n in shared:
        for nb in adj.get(n, ()):
            if (
                nb not in shared_set
                and nb not in non_shared
                and nb not in seen_f
                and nb in raw_nodes
                and not raw_nodes[nb].get("ascendancyId")
                and not raw_nodes[nb].get("isAscendancyStart")
            ):
                seen_f.add(nb)
                frontier.append(nb)

    # 3. Unaccessed-key / cancelling leaf swaps (find identical-stat pairs first).
    node_tbl = ctx.node_table
    unaccessed_leaves: list[tuple[str, str]] = []
    for u in leaves:
        e_u = node_tbl.get(u) or sim._cached_node_delta(u, ctx.profile, state.spec.class_name, root_s)
        is_tr_u, pairs_u = e_u
        if not is_tr_u:
            non_acc = [(k, v) for k, v in pairs_u if v != 0.0 and k not in ctx.accessed_tree_keys]
            acc = [(k, v) for k, v in pairs_u if v != 0.0 and k in ctx.accessed_tree_keys]
            if non_acc and not acc:
                unaccessed_leaves.append((u, "unacc"))
    # Pair with unaccessed frontier candidates or cancelling travel/stat pairs.
    unacc_frontier = []
    for v in frontier:
        if v in ctx.sensitive_nodes:
            continue
        e_v = node_tbl.get(v) or sim._cached_node_delta(v, ctx.profile, state.spec.class_name, root_s)
        is_tr_v, pairs_v = e_v
        if not is_tr_v and all(k not in ctx.accessed_tree_keys for k, val in pairs_v if val != 0.0):
            unacc_frontier.append(v)
    for idx, (u, _) in enumerate(unaccessed_leaves[:3]):
        if idx < len(unacc_frontier):
            cases.append((f"unaccessed_leaf_{idx}", (unacc_frontier[idx],), (u,)))

    # Add cancelling travel-node swaps (same attr key, exact net delta == 0).
    tr_leaves = [
        u
        for u in leaves
        if (node_tbl.get(u) or sim._cached_node_delta(u, ctx.profile, state.spec.class_name, root_s))[0]
    ]
    tr_frontier = [
        v
        for v in frontier
        if v not in ctx.sensitive_nodes
        and (node_tbl.get(v) or sim._cached_node_delta(v, ctx.profile, state.spec.class_name, root_s))[0]
    ]
    for u in tr_leaves:
        ap_u = ctx.travel_map.get(u, "dex")
        match_v = next((v for v in tr_frontier if ctx.travel_map.get(v, "dex") == ap_u), None)
        if match_v is not None:
            cases.append((f"cancelling_travel_{u}_{match_v}", (match_v,), (u,)))
            if sum(1 for c in cases if c[0].startswith("cancelling_travel_")) >= 3:
                break

    # 4. General stat-changing leaf-to-frontier swaps (up to 10).
    swap_pool = leaves if leaves else [n for n in shared if n not in non_shared and n not in ctx.sensitive_nodes]
    if swap_pool:
        for i in range(min(10, len(frontier))):
            cases.append((f"stat_swap_{i}", (frontier[i],), (swap_pool[i % len(swap_pool)],)))

    # 5. Attribute-threshold / travel-node drop-and-replace (3 swaps changing str/dex/int).
    for u in tr_leaves[:3]:
        non_tr_v = next(
            (
                v
                for v in frontier
                if not (node_tbl.get(v) or sim._cached_node_delta(v, ctx.profile, state.spec.class_name, root_s))[0]
            ),
            None,
        )
        if non_tr_v is not None:
            cases.append((f"attr_cross_{u}", (non_tr_v,), (u,)))

    # 6. Keystone swaps (add/remove real keystones).
    base_u = leaves[0] if leaves else shared[0]
    for ks_name, ks_id in (
        ("ir", sim.KS_IRON_REFLEXES),
        ("rt", sim.KS_RESOLUTE_TECHNIQUE),
        ("gb", sim.KS_GIANTS_BLOOD),
    ):
        if ks_id in shared_set:
            cases.append((f"ks_rm_{ks_name}", (frontier[0],), (ks_id,)))
        else:
            cases.append((f"ks_add_{ks_name}", (ks_id,), (base_u,)))

    # 7. Jewel socket swaps (add/remove a socket node).
    sock_nid = next(
        (
            nid
            for nid, nd in raw_nodes.items()
            if nd.get("isJewelSocket") and nid not in shared_set and nid not in non_shared
        ),
        None,
    )
    if sock_nid is not None:
        cases.append(("jewel_socket_add", (sock_nid,), (base_u,)))
    in_sock = next((nid for nid in shared if raw_nodes.get(nid, {}).get("isJewelSocket")), None)
    if in_sock is not None and frontier:
        cases.append(("jewel_socket_rm", (frontier[0],), (in_sock,)))

    # 8. Root-adjacent bridge / non-leaf disconnecting swap & node count change.
    non_leaves = [
        n
        for n in shared
        if sum(1 for nb in adj.get(n, ()) if nb in shared_set or nb == root_s) >= 2 and n not in non_shared
    ]
    if non_leaves and frontier:
        cases.append(("bridge_swap", (frontier[0],), (non_leaves[0],)))
    root_adj = next((n for n in shared if root_s in adj.get(n, ())), None)
    if root_adj is not None and frontier:
        cases.append(("root_adj_swap", (frontier[-1],), (root_adj,)))
    if frontier:
        cases.append(("add_only_count_change", (frontier[0],), ()))
    if leaves:
        cases.append(("remove_only_count_change", (), (leaves[0],)))

    return cases


@pytest.mark.parametrize(
    ("build_dir", "results_file", "stage_key"),
    [
        ("maa_sword_zh_tw", "maa_sword_unified_results.json", "late"),
        ("maa_sword_zh_tw", "maa_sword_unified_results.json", "chase"),
        ("chayula_dagger_en", "chayula_dagger_unified_results.json", "late"),
        ("chayula_dagger_en", "chayula_dagger_unified_results.json", "chase"),
    ],
)
def test_evaluate_passive_swap_delta_exact_parity_real_builds(
    build_dir: str,
    results_file: str,
    stage_key: str,
) -> None:
    state = _load_real_state(build_dir, results_file, stage_key)
    ctx = sim.prepare_passive_eval_context(state)
    cases = _build_swap_cases(state, ctx)
    assert len(cases) >= 20, f"Expected >=20 swaps, got {len(cases)}"

    max_diff = 0.0
    for label, added, removed in cases:
        rem_set = set(removed)
        add_set = set(added)
        overlap = rem_set & add_set
        rem_set -= overlap
        add_set -= overlap
        actual_rem = rem_set & ctx.base_shared
        actual_add = add_set - ctx.base_shared
        new_shared = tuple(n for n in ctx.base_state.shared_nodes if n not in actual_rem) + tuple(sorted(actual_add))
        new_state = replace(ctx.base_state, shared_nodes=new_shared)

        full_res = sim.evaluate_build_state(new_state)
        delta_res = sim.evaluate_passive_swap_delta(ctx, added, removed)
        max_diff = max(max_diff, abs(delta_res.objective - full_res.objective))
        _assert_sim_parity(delta_res, full_res, f"{build_dir}/{stage_key}/{label}")

    assert max_diff < 1e-9


def test_evaluate_passive_swap_delta_relax_attrs_and_speedup() -> None:
    state = _load_real_state("maa_sword_zh_tw", "maa_sword_unified_results.json", "chase")
    ctx_relax = sim.prepare_passive_eval_context(state, relax_attrs=True)

    # Verify relax_attrs parity on an attribute-removing swap.
    node_tbl = ctx_relax.node_table
    root_s = str(state.spec.tree_root)
    tr_node = next(
        n
        for n in state.shared_nodes
        if (node_tbl.get(n) or sim._cached_node_delta(n, ctx_relax.profile, state.spec.class_name, root_s))[0]
    )
    new_state = replace(ctx_relax.base_state, shared_nodes=tuple(n for n in state.shared_nodes if n != tr_node))
    full_relax = sim.evaluate_build_state(new_state, relax_attrs=True)
    delta_relax = sim.evaluate_passive_swap_delta(ctx_relax, (), (tr_node,))
    _assert_sim_parity(delta_relax, full_relax, "relax_attrs_drop_travel")

    # Measure speedup on cancelling leaf travel-node swaps (guaranteed short-circuit hits).
    ctx = sim.prepare_passive_eval_context(state)
    adj = ctx.graph.adj
    shared_set = set(state.shared_nodes)
    leaves = [
        n
        for n in state.shared_nodes
        if n not in ctx.non_shared_nodes
        and n not in ctx.sensitive_nodes
        and sum(1 for nb in adj.get(n, ()) if nb in shared_set or nb == root_s) <= 1
        and (ctx.node_table.get(n) or sim._cached_node_delta(n, ctx.profile, state.spec.class_name, root_s))[0]
    ]
    frontier_tr = [
        nb
        for n in state.shared_nodes
        for nb in adj.get(n, ())
        if nb not in shared_set
        and nb not in ctx.non_shared_nodes
        and nb not in ctx.sensitive_nodes
        and (ctx.node_table.get(nb) or sim._cached_node_delta(nb, ctx.profile, state.spec.class_name, root_s))[0]
    ]
    pair: tuple[str, str] | None = None
    for u in leaves:
        ap_u = ctx.travel_map.get(u, "dex")
        v = next((c for c in frontier_tr if ctx.travel_map.get(c, "dex") == ap_u), None)
        if v is not None:
            pair = (u, v)
            break
    if pair is None:
        # Always have a guaranteed short-circuit no-op pair even if a future build has no matching travel leaf.
        pair = (state.shared_nodes[0], state.shared_nodes[0])

    u, v = pair
    swapped_state = replace(
        ctx.base_state,
        shared_nodes=tuple(n for n in ctx.base_state.shared_nodes if n != u) + ((v,) if v != u else (u,)),
    )
    # Warm up caches.
    _ = sim.evaluate_build_state(swapped_state)
    _ = sim.evaluate_passive_swap_delta(ctx, (v,), (u,))

    n_iters = 100
    t0 = time.perf_counter()
    for _ in range(n_iters):
        res_full = sim.evaluate_build_state(swapped_state)
    t_full = (time.perf_counter() - t0) / n_iters

    t1 = time.perf_counter()
    for _ in range(n_iters):
        res_delta = sim.evaluate_passive_swap_delta(ctx, (v,), (u,))
    t_delta = (time.perf_counter() - t1) / n_iters

    assert res_delta is ctx.base_result
    _assert_sim_parity(res_delta, res_full, "short_circuit_timing")
    assert t_delta < t_full
