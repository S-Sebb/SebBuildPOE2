"""Unified 10-stage fixed-point polisher & independent exhaustive optimality auditor.

Single shared engine for BOTH Monk Dagger and Master at Arms Sword (Campaign Acts 1-6 + Early/Mid/Late/Chase):
  1. ``polish_stage_to_fixed_point`` — alternates exact 1+2-swap support optimization on EVERY skill
     (``core.skill_search``), exhaustive 1-for-1 (including articulation-reconnecting bridge swaps!)
     + branch passive polish (``core.exact_tree_solver``), optional WS1/WS2 split optimization, and
     discrete slot sweeps (anoints, runes, jewels, Spirit presets) until a full cycle makes 0 improvements.
  2. ``audit_stage_optimality`` — independently tests 100% of legal 1-for-1 passive swaps (including
     every bridge/articulation reconnect), 100% of legal 1-swap & 2-swap supports on EVERY active skill,
     and 100% of legal discrete slot options, returning exact proof that 0 improving moves exist.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from itertools import combinations
from typing import Any

from sebbuild_poe2.core import exact_tree_solver as ets
from sebbuild_poe2.core import skill_search as sks
from sebbuild_poe2.core import support_search as ss
from sebbuild_poe2.core.scoring import BANNED_PLAYFEEL_KEYSTONES
from sebbuild_poe2.core.tree_audit import audit_attribute_node_hygiene, is_attribute_node
from sebbuild_poe2.core.tree_graph import TreeGraph

__all__ = [
    "StageOptimalityAudit",
    "StagePolishResult",
    "audit_stage_optimality",
    "polish_stage_to_fixed_point",
]


@dataclass
class StagePolishResult:
    """Result of ``polish_stage_to_fixed_point``."""

    nodes: list[str]
    ws1_nodes: list[str]
    ws2_nodes: list[str]
    skill_bars: dict[str, tuple[str, ...]]
    discrete_choices: dict[str, Any]
    score: float
    meta: dict[str, Any] = field(default_factory=dict)
    cycles: int = 0
    converged: bool = False
    stats: dict[str, Any] = field(default_factory=dict)


@dataclass
class StageOptimalityAudit:
    """Independent exhaustive local-optimality proof for a single stage."""

    stage_name: str
    baseline_score: float
    checked_passive_1for1: int
    checked_support_1swap: int
    checked_support_2swap: int
    checked_discrete: int
    improving_passive_swaps: list[tuple[str, str, float]] = field(default_factory=list)
    improving_support_swaps: list[tuple[str, tuple[str, ...], float]] = field(default_factory=list)
    improving_discrete_swaps: list[tuple[str, Any, float]] = field(default_factory=list)
    passive_audit_complete: bool = True
    support_audit_complete: bool = True
    locked_node_count: int = 0
    discrete_audit_complete: bool = True

    @property
    def is_provably_local_optimum(self) -> bool:
        return (
            bool(self.passive_audit_complete)
            and bool(self.support_audit_complete)
            and bool(self.discrete_audit_complete)
            and not (self.improving_passive_swaps or self.improving_support_swaps or self.improving_discrete_swaps)
        )


def _state_cache_key(
    nodes: Sequence[str],
    ws1: Sequence[str],
    ws2: Sequence[str],
    bars: Mapping[str, Sequence[str]],
    disc: Mapping[str, Any],
) -> tuple[Any, ...]:
    """Deterministic hashable memoization key for a full build-evaluation state."""

    def _atom(v: Any) -> Any:
        try:
            hash(v)
        except TypeError:
            return ("__repr__", type(v).__name__, repr(v))
        return (type(v).__name__, v)

    return (
        tuple(str(n) for n in nodes),
        tuple(str(n) for n in ws1),
        tuple(str(n) for n in ws2),
        tuple(sorted((str(k), tuple(str(x) for x in v)) for k, v in bars.items())),
        tuple(sorted((str(k), _atom(v)) for k, v in disc.items())),
    )


def _label_connected_components(nodes_with_root: set[str], tg: TreeGraph) -> tuple[dict[str, int], int]:
    """Label connected components of ``nodes_with_root`` in ``tg.adj``."""
    comp_id: dict[str, int] = {}
    n_comps = 0
    for start_n in nodes_with_root:
        if start_n in comp_id:
            continue
        cid = n_comps
        n_comps += 1
        comp_id[start_n] = cid
        dq: deque[str] = deque([start_n])
        while dq:
            cur_n = dq.popleft()
            for nb in tg.adj.get(cur_n, ()):
                if nb in nodes_with_root and nb not in comp_id:
                    comp_id[nb] = cid
                    dq.append(nb)
    return comp_id, n_comps


def _enumerate_legal_shared_ws_1for1_swaps(
    shared_nodes: Iterable[str],
    ws1_nodes: Iterable[str],
    ws2_nodes: Iterable[str],
    root: str,
    tg: TreeGraph,
    *,
    required_nodes: Iterable[str] = (),
    forbidden_nodes: Iterable[str] = (),
    max_sockets: int | None = None,
    min_sockets: int | None = None,
) -> list[tuple[str, str]]:
    """Enumerate 100% of legal shared 1-for-1 swaps ``(drop_u, add_v)`` on a split WS1/WS2 tree.

    Enforces:
      - ``shared``, ``ws1``, and ``ws2`` remain pairwise disjoint (and disjoint from ``root``).
      - BOTH ``new_shared | ws1`` and ``new_shared | ws2`` stay connected to ``root`` (including
        articulation-reconnecting bridge swaps across both weapon-set trees!).
      - Both effective weapon-set trees satisfy ``unlockConstraint`` and attribute-node hygiene,
        and ``new_shared`` obeys ``min_sockets`` / ``max_sockets``.
    """
    root_s = str(root)
    w1_set = {str(x) for x in ws1_nodes} - {root_s}
    w2_set = {str(x) for x in ws2_nodes} - {root_s}
    shared_set = ({str(x) for x in shared_nodes} - {root_s}) - w1_set - w2_set
    req_set = {str(x) for x in required_nodes} - {root_s}
    forb_set = (({str(x) for x in forbidden_nodes} | set(BANNED_PLAYFEEL_KEYSTONES)) - {root_s}) - req_set

    full1 = shared_set | w1_set | {root_s}
    full2 = shared_set | w2_set | {root_s}
    occupied = shared_set | w1_set | w2_set | {root_s}
    cur_socks = sum(1 for n in shared_set if tg.eff_nodes.get(n, {}).get("isJewelSocket"))

    adj_full1 = {v for u in full1 for v in tg.adj.get(u, ())}
    adj_full2 = {v for u in full2 for v in tg.adj.get(u, ())}
    frontier_all = sorted(
        (v for v in (adj_full1 & adj_full2) if v not in occupied and v not in forb_set),
        key=lambda s: int(s) if s.isdigit() else 10**9,
    )
    frontier_non_attr = [v for v in frontier_all if not is_attribute_node(v, tg.eff_nodes)]
    removable = sorted(
        (u for u in shared_set if u not in req_set),
        key=lambda s: int(s) if s.isdigit() else 10**9,
    )

    out: list[tuple[str, str]] = []
    for u in removable:
        u_is_sock = bool(tg.eff_nodes.get(u, {}).get("isJewelSocket"))
        sh_minus_u = shared_set - {u}
        comp1, n_comps1 = _label_connected_components(full1 - {u}, tg)
        comp2, n_comps2 = _label_connected_components(full2 - {u}, tg)
        cand_frontier = frontier_all if (n_comps1 > 1 or n_comps2 > 1) else frontier_non_attr
        for v in cand_frontier:
            v_is_sock = bool(tg.eff_nodes.get(v, {}).get("isJewelSocket"))
            new_socks = cur_socks - int(u_is_sock) + int(v_is_sock)
            if max_sockets is not None and new_socks > max_sockets:
                continue
            if min_sockets is not None and new_socks < min_sockets:
                continue
            nbs = tg.adj.get(v, ())
            if len({comp1[nb] for nb in nbs if nb in comp1}) != n_comps1:
                continue
            if len({comp2[nb] for nb in nbs if nb in comp2}) != n_comps2:
                continue
            new_shared = sh_minus_u | {v}
            eff1 = new_shared | w1_set
            eff2 = new_shared | w2_set
            if not tg.satisfies_unlock_constraints(eff1) or not tg.satisfies_unlock_constraints(eff2):
                continue
            if not audit_attribute_node_hygiene(eff1, tg.adj, tg.eff_nodes, root=root_s).is_clean:
                continue
            if not audit_attribute_node_hygiene(eff2, tg.adj, tg.eff_nodes, root=root_s).is_clean:
                continue
            out.append((u, v))
    return out


def _polish_shared_split_tree(
    shared_nodes: list[str],
    ws1_nodes: list[str],
    ws2_nodes: list[str],
    root: str,
    tg: TreeGraph,
    eval_batch_shared_fn: Callable[[list[list[str]]], list[tuple[float, dict[str, Any]] | None]],
    cur_score: float,
    cur_meta: dict[str, Any],
    *,
    node_weights: Mapping[str, float] | None = None,
    required_nodes: Iterable[str] = (),
    forbidden_nodes: Iterable[str] = (),
    max_sockets: int | None = None,
    min_sockets: int | None = None,
    max_rounds: int = 12,
    max_branch_size: int = 4,
    tol: float = 1e-7,
    deadline: float | None = None,
) -> tuple[list[str], float, dict[str, Any], int]:
    """Exhaustive shared-tree 1-for-1 + leaf-branch (up to ``max_branch_size``) polish on a split WS1/WS2 tree.

    Includes 2-node ``(attr_parent + dead_leaf) -> 2 positive frontier nodes`` and wheel-closing
    redundant-attribute collapse swaps while keeping ``shared``, ``ws1``, ``ws2`` pairwise disjoint and
    BOTH ``shared | ws1`` and ``shared | ws2`` connected, unlock-legal, and hygiene-clean.
    """
    root_s = str(root)
    w1_set = {str(x) for x in ws1_nodes} - {root_s}
    w2_set = {str(x) for x in ws2_nodes} - {root_s}
    req_set = {str(x) for x in required_nodes} - {root_s}
    forb_set = (({str(x) for x in forbidden_nodes} | set(BANNED_PLAYFEEL_KEYSTONES)) - {root_s}) - req_set
    nw = dict(node_weights or {})
    sort_n = lambda xs: sorted(xs, key=lambda s: int(s) if s.isdigit() else 10**9)

    cur_sh = sort_n(({str(x) for x in shared_nodes} - {root_s}) - w1_set - w2_set)
    best_sc = float(cur_score)
    best_meta = dict(cur_meta)
    total_evals = 0

    def _split_legal(cand_sh: set[str]) -> bool:
        if len(cand_sh) != len(cur_sh):
            return False
        if (cand_sh & w1_set) or (cand_sh & w2_set) or (cand_sh & forb_set):
            return False
        if not req_set.issubset(cand_sh | w1_set | w2_set):
            return False
        scnt = sum(1 for x in cand_sh if tg.eff_nodes.get(x, {}).get("isJewelSocket"))
        if max_sockets is not None and scnt > max_sockets:
            return False
        if min_sockets is not None and scnt < min_sockets:
            return False
        eff1 = cand_sh | w1_set
        eff2 = cand_sh | w2_set
        if _label_connected_components(eff1 | {root_s}, tg)[1] != 1:
            return False
        if _label_connected_components(eff2 | {root_s}, tg)[1] != 1:
            return False
        if not tg.satisfies_unlock_constraints(eff1) or not tg.satisfies_unlock_constraints(eff2):
            return False
        if not audit_attribute_node_hygiene(eff1, tg.adj, tg.eff_nodes, root=root_s).is_clean:
            return False
        return audit_attribute_node_hygiene(eff2, tg.adj, tg.eff_nodes, root=root_s).is_clean

    for _ in range(max_rounds):
        if deadline is not None and time.perf_counter() >= deadline:
            break
        sh_set = set(cur_sh)

        # Phase A: Exhaustive shared 1-for-1 swaps (including articulation-reconnecting bridges)
        swaps_1 = _enumerate_legal_shared_ws_1for1_swaps(
            cur_sh,
            ws1_nodes,
            ws2_nodes,
            root_s,
            tg,
            required_nodes=req_set,
            forbidden_nodes=forb_set,
            max_sockets=max_sockets,
            min_sockets=min_sockets,
        )
        if swaps_1:
            cands_1 = [sort_n((sh_set - {u}) | {v}) for u, v in swaps_1]
            outs_1 = eval_batch_shared_fn(cands_1)
            total_evals += len(cands_1)
            best_1: tuple[float, list[str], dict[str, Any]] | None = None
            for cand_nl, ev in zip(cands_1, outs_1, strict=True):
                if ev is not None and float(ev[0]) > best_sc + tol and (best_1 is None or float(ev[0]) > best_1[0]):
                    best_1 = (float(ev[0]), cand_nl, dict(ev[1]))
            if best_1 is not None:
                best_sc, cur_sh, best_meta = best_1
                continue

        if deadline is not None and time.perf_counter() >= deadline:
            break

        # Phase B: Shared leaf-branch swaps (size 2..max_branch_size, incl. (attr_parent + dead_leaf) -> 2 frontier
        # nodes and wheel-closing redundant-attribute collapses)
        forb_split = forb_set | w1_set | w2_set
        rem_branches = ets._find_removable_small_branches(
            sh_set,
            root_s,
            tg,
            required_nodes=req_set,
            max_size=max_branch_size,
            min_sockets=min_sockets,
            node_weights=nw,
        )
        # Keep only shared branches whose removal leaves BOTH eff1 and eff2 connected & hygiene-clean
        valid_rem: list[tuple[str, ...]] = []
        for rem_t in rem_branches:
            rem_s = set(rem_t)
            base_sh = sh_set - rem_s
            e1 = base_sh | w1_set
            e2 = base_sh | w2_set
            if (
                _label_connected_components(e1 | {root_s}, tg)[1] == 1
                and _label_connected_components(e2 | {root_s}, tg)[1] == 1
                and tg.satisfies_unlock_constraints(e1)
                and tg.satisfies_unlock_constraints(e2)
                and audit_attribute_node_hygiene(e1, tg.adj, tg.eff_nodes, root=root_s).is_clean
                and audit_attribute_node_hygiene(e2, tg.adj, tg.eff_nodes, root=root_s).is_clean
            ):
                valid_rem.append(rem_t)

        add_clusters = ets._find_connected_frontier_additions(
            sh_set,
            root_s,
            tg,
            nw,
            forbidden_nodes=forb_split,
            max_size=max_branch_size,
            max_per_size=20,
        )
        scored_b: list[tuple[float, set[str]]] = []
        seen_b: set[tuple[str, ...]] = set()
        for rem_t in valid_rem:
            k = len(rem_t)
            adds_k = add_clusters.get(k)
            if not adds_k:
                continue
            rem_s = set(rem_t)
            base_sh = sh_set - rem_s
            rem_w = sum(float(nw.get(x, 0.0)) for x in rem_t)
            for add_t in adds_k:
                add_s = set(add_t)
                if add_s & (base_sh | w1_set | w2_set):
                    continue
                cand_sh = base_sh | add_s
                ckey = tuple(sort_n(cand_sh))
                if ckey in seen_b:
                    continue
                if not _split_legal(cand_sh):
                    continue
                seen_b.add(ckey)
                est_d = sum(float(nw.get(x, 0.0)) for x in add_t) - rem_w
                scored_b.append((est_d, cand_sh))

        # Wheel-closing 2-for-2 moves on split shared tree: collapse a newly redundant shared attribute node
        full1 = sh_set | w1_set | {root_s}
        full2 = sh_set | w2_set | {root_s}
        occupied = sh_set | w1_set | w2_set | {root_s}
        adj1 = {v for u in full1 for v in tg.adj.get(u, ())}
        adj2 = {v for u in full2 for v in tg.adj.get(u, ())}
        fr_shared = sorted(
            (
                v
                for v in (adj1 & adj2)
                if v not in occupied and v not in forb_set and not is_attribute_node(v, tg.eff_nodes)
            ),
            key=lambda x: (-float(nw.get(x, 0.0)), int(x) if x.isdigit() else 10**9),
        )
        wheel_vs = [
            v
            for v in fr_shared
            if sum(1 for nb in tg.adj.get(v, ()) if nb in full1) >= 2
            or sum(1 for nb in tg.adj.get(v, ()) if nb in full2) >= 2
        ][:10]
        wheel_us = sorted(
            (u for u in sh_set if u not in req_set),
            key=lambda x: (float(nw.get(x, 0.0)), int(x) if x.isdigit() else 10**9),
        )[:10]
        for v in wheel_vs:
            for u in wheel_us:
                cand1 = (sh_set - {u}) | {v}
                e1 = cand1 | w1_set
                e2 = cand1 | w2_set
                if (
                    _label_connected_components(e1 | {root_s}, tg)[1] != 1
                    or _label_connected_components(e2 | {root_s}, tg)[1] != 1
                ):
                    continue
                h1 = audit_attribute_node_hygiene(e1, tg.adj, tg.eff_nodes, root=root_s)
                h2 = audit_attribute_node_hygiene(e2, tg.adj, tg.eff_nodes, root=root_s)
                if h1.is_clean and h2.is_clean:
                    continue
                # Collapse any newly redundant/dead-end/zero-notable shared attr node and validate
                # `audit_attribute_node_hygiene` AFTER collapse via `_split_legal(cand_sh)`.
                bad_attrs = (
                    set(h1.redundant_attrs)
                    | set(h2.redundant_attrs)
                    | set(h1.dead_end_attrs)
                    | set(h2.dead_end_attrs)
                    | set(h1.zero_notable_sub_attrs)
                    | set(h2.zero_notable_sub_attrs)
                )
                red_attrs = (bad_attrs & sh_set) - req_set - {u}
                for r_attr in sorted(red_attrs):
                    for v2 in fr_shared[:8]:
                        if v2 == v:
                            continue
                        cand_sh = (sh_set - {u, r_attr}) | {v, v2}
                        ckey = tuple(sort_n(cand_sh))
                        if ckey in seen_b or not _split_legal(cand_sh):
                            continue
                        seen_b.add(ckey)
                        est_d = (
                            float(nw.get(v, 0.0))
                            + float(nw.get(v2, 0.0))
                            - float(nw.get(u, 0.0))
                            - float(nw.get(r_attr, 0.0))
                        )
                        scored_b.append((est_d, cand_sh))

        if not scored_b:
            break
        scored_b.sort(key=lambda x: (-x[0], tuple(sort_n(x[1]))))
        cands_b = [sort_n(cs) for _, cs in scored_b[:80]]
        outs_b = eval_batch_shared_fn(cands_b)
        total_evals += len(cands_b)
        best_b: tuple[float, list[str], dict[str, Any]] | None = None
        for cand_nl, ev in zip(cands_b, outs_b, strict=True):
            if ev is not None and float(ev[0]) > best_sc + tol and (best_b is None or float(ev[0]) > best_b[0]):
                best_b = (float(ev[0]), cand_nl, dict(ev[1]))
        if best_b is not None:
            best_sc, cur_sh, best_meta = best_b
            continue
        break

    return cur_sh, best_sc, best_meta, total_evals


def polish_stage_to_fixed_point(
    initial_nodes: Sequence[str],
    initial_skill_bars: Mapping[str, Sequence[str]],
    tg: TreeGraph,
    root: str,
    eval_fn: Callable[
        [list[str], list[str], list[str], dict[str, tuple[str, ...]], dict[str, Any]],
        tuple[float, dict[str, Any]] | None,
    ],
    *,
    initial_ws1: Sequence[str] = (),
    initial_ws2: Sequence[str] = (),
    initial_discrete: Mapping[str, Any] | None = None,
    discrete_domains: Mapping[str, Sequence[Any]] | None = None,
    eval_batch_fn: Callable[
        [list[tuple[list[str], list[str], list[str], dict[str, tuple[str, ...]], dict[str, Any]]]],
        list[tuple[float, dict[str, Any]] | None],
    ]
    | None = None,
    node_weights: Mapping[str, float] | None = None,
    clear_node_weights: Mapping[str, float] | None = None,
    boss_node_weights: Mapping[str, float] | None = None,
    required_nodes: Iterable[str] = (),
    forbidden_nodes: Iterable[str] = (),
    max_sockets: int | None = None,
    min_sockets: int | None = None,
    char_lv: int = 98,
    max_support_tier: int = 5,
    allow_lineage: bool = True,
    max_links_by_skill: Mapping[str, int] | None = None,
    min_links_by_skill: Mapping[str, int] | None = None,
    candidate_pools_by_skill: Mapping[str, Iterable[str]] | None = None,
    forbidden_supports_by_skill: Mapping[str, Iterable[str]] | None = None,
    enable_2swap_supports: bool = True,
    enable_ws_split: bool = False,
    max_ws_points: int = 24,
    max_cycles: int = 4,
    tol: float = 1e-7,
    deadline: float | None = None,
    eval_cache: dict[Any, Any] | None = None,
) -> StagePolishResult:
    """Joint fixed-point polisher across supports (1+2-swap), passives (1-for-1 + bridges + branches), WS split & discrete slots."""
    nodes = sorted({str(n) for n in initial_nodes} - {str(root)}, key=lambda s: int(s) if s.isdigit() else 10**9)
    ws1 = sorted({str(n) for n in initial_ws1} - {str(root)}, key=lambda s: int(s) if s.isdigit() else 10**9)
    ws2 = sorted({str(n) for n in initial_ws2} - {str(root)}, key=lambda s: int(s) if s.isdigit() else 10**9)
    bars = {str(k): tuple(str(x) for x in v) for k, v in initial_skill_bars.items()}
    disc = dict(initial_discrete or {})
    disc_doms = {str(k): list(v) for k, v in (discrete_domains or {}).items() if v}
    cache: dict[Any, tuple[float, dict[str, Any]] | None] = eval_cache if eval_cache is not None else {}

    def _eval_cached(
        sh: list[str],
        w1: list[str],
        w2: list[str],
        b: dict[str, tuple[str, ...]],
        d: dict[str, Any],
    ) -> tuple[float, dict[str, Any]] | None:
        key = _state_cache_key(sh, w1, w2, b, d)
        if key not in cache:
            cache[key] = eval_fn(sh, w1, w2, b, d)
        return cache[key]

    def _eval_batch_cached(
        items: list[tuple[list[str], list[str], list[str], dict[str, tuple[str, ...]], dict[str, Any]]],
    ) -> list[tuple[float, dict[str, Any]] | None]:
        """Deduplicate candidate state keys and reuse memoized evaluations before calling eval_batch_fn."""
        if not items:
            return []
        keys = [_state_cache_key(*it) for it in items]
        to_run: list[tuple[list[str], list[str], list[str], dict[str, tuple[str, ...]], dict[str, Any]]] = []
        to_run_keys: list[Any] = []
        seen_keys: set[Any] = set()
        for key, it in zip(keys, items, strict=True):
            if key in cache or key in seen_keys:
                continue
            seen_keys.add(key)
            to_run_keys.append(key)
            to_run.append(it)
        if to_run:
            if eval_batch_fn is not None and len(to_run) > 1:
                outs = eval_batch_fn(to_run)
            else:
                outs = [eval_fn(*it) for it in to_run]
            for key, out in zip(to_run_keys, outs, strict=True):
                cache[key] = out
        return [cache[key] for key in keys]

    init_ev = _eval_cached(nodes, ws1, ws2, bars, disc)
    if init_ev is None:
        raise RuntimeError("polish_stage_to_fixed_point: initial state failed eval_fn!")
    score, meta = float(init_ev[0]), dict(init_ev[1])

    cycles = 0
    converged = False
    stats: dict[str, Any] = {"support_evals": 0, "passive_evals": 0, "ws_evals": 0, "discrete_evals": 0}

    for _ in range(max_cycles):
        if deadline is not None and time.perf_counter() >= deadline:
            break
        cycles += 1
        start_score = score

        # 1. Exact 1-swap + 2-swap supports across ALL active skills
        if bars and (deadline is None or time.perf_counter() < deadline):
            _n_s, _w1_s, _w2_s, _d_s = list(nodes), list(ws1), list(ws2), dict(disc)
            s_batch = None
            if eval_batch_fn is not None:

                def _sup_batch(
                    bar_list: list[dict[str, tuple[str, ...]]],
                    _n: list[str] = _n_s,
                    _w1: list[str] = _w1_s,
                    _w2: list[str] = _w2_s,
                    _d: dict[str, Any] = _d_s,
                ) -> list[tuple[float, dict[str, Any]] | None]:
                    return _eval_batch_cached([(_n, _w1, _w2, b, _d) for b in bar_list])

                s_batch = _sup_batch

            sres = sks.optimize_all_skill_supports_fixed_point(
                bars,
                lambda b, _n=_n_s, _w1=_w1_s, _w2=_w2_s, _d=_d_s: _eval_cached(_n, _w1, _w2, b, _d),
                eval_bars_batch_fn=s_batch,
                char_lv=char_lv,
                max_support_tier=max_support_tier,
                allow_lineage=allow_lineage,
                max_links_by_skill=max_links_by_skill,
                min_links_by_skill=min_links_by_skill,
                candidate_pools_by_skill=candidate_pools_by_skill,
                forbidden_by_skill=forbidden_supports_by_skill,
                enable_2swap=enable_2swap_supports,
                tol=tol,
            )
            stats["support_evals"] += sres.total_evals
            if sres.score > score + tol:
                bars = sres.skill_bars
                score = sres.score
                meta = sres.meta

        # 2. Exhaustive 1-for-1 (incl. bridge swaps!) + branch swaps on base/shared tree (BOTH unsplit & split!)
        if deadline is None or time.perf_counter() < deadline:
            _w1_p, _w2_p, _b_p, _d_p = list(ws1), list(ws2), dict(bars), dict(disc)
            p_batch = None
            if eval_batch_fn is not None:

                def _pas_batch(
                    n_lists: list[list[str]],
                    _w1: list[str] = _w1_p,
                    _w2: list[str] = _w2_p,
                    _b: dict[str, tuple[str, ...]] = _b_p,
                    _d: dict[str, Any] = _d_p,
                ) -> list[tuple[float, dict[str, Any]] | None]:
                    return _eval_batch_cached([(nl, _w1, _w2, _b, _d) for nl in n_lists])

                p_batch = _pas_batch

            if not ws1 and not ws2:
                p_nodes, p_sc, p_meta, p_st = ets.exhaustive_local_polish(
                    nodes,
                    tg,
                    root,
                    lambda nl, _w1=_w1_p, _w2=_w2_p, _b=_b_p, _d=_d_p: _eval_cached(nl, _w1, _w2, _b, _d),
                    eval_batch_fn=p_batch,
                    node_weights=node_weights,
                    required_nodes=required_nodes,
                    forbidden_nodes=forbidden_nodes,
                    max_sockets=max_sockets,
                    min_sockets=min_sockets,
                    exhaustive_uncapped=True,
                    enable_branch_swaps=True,
                    tol=tol,
                    deadline=deadline,
                )
                stats["passive_evals"] += int(p_st.get("evals", 0))
            else:

                def _split_eval_batch(
                    n_lists: list[list[str]],
                    _w1: list[str] = _w1_p,
                    _w2: list[str] = _w2_p,
                    _b: dict[str, tuple[str, ...]] = _b_p,
                    _d: dict[str, Any] = _d_p,
                ) -> list[tuple[float, dict[str, Any]] | None]:
                    return _eval_batch_cached([(nl, _w1, _w2, _b, _d) for nl in n_lists])

                p_nodes, p_sc, p_meta, split_evals = _polish_shared_split_tree(
                    nodes,
                    ws1,
                    ws2,
                    root,
                    tg,
                    _split_eval_batch,
                    score,
                    meta,
                    node_weights=node_weights,
                    required_nodes=required_nodes,
                    forbidden_nodes=forbidden_nodes,
                    max_sockets=max_sockets,
                    min_sockets=min_sockets,
                    max_branch_size=4,
                    tol=tol,
                    deadline=deadline,
                )
                stats["passive_evals"] += split_evals
            if p_sc > score + tol:
                nodes = p_nodes
                score = p_sc
                meta = p_meta

        # 3. Optional Weapon Set I / II split polish
        if enable_ws_split and (deadline is None or time.perf_counter() < deadline):
            _b_w, _d_w = dict(bars), dict(disc)
            w_batch = None
            if eval_batch_fn is not None:

                def _ws_batch(
                    triples: list[tuple[list[str], list[str], list[str]]],
                    _b: dict[str, tuple[str, ...]] = _b_w,
                    _d: dict[str, Any] = _d_w,
                ) -> list[tuple[float, dict[str, Any]] | None]:
                    return _eval_batch_cached([(sh, w1, w2, _b, _d) for sh, w1, w2 in triples])

                w_batch = _ws_batch

            wres = ets.solve_ws_split_exact(
                nodes,
                tg,
                root,
                lambda sh, w1, w2, _b=_b_w, _d=_d_w: _eval_cached(sh, w1, w2, _b, _d),
                initial_ws1=ws1,
                initial_ws2=ws2,
                eval_batch_fn=w_batch,
                clear_node_weights=clear_node_weights or node_weights,
                boss_node_weights=boss_node_weights or node_weights,
                max_ws_points=max_ws_points,
                required_nodes=required_nodes,
                forbidden_nodes=forbidden_nodes,
                deadline=deadline,
                tol=tol,
            )
            stats["ws_evals"] += wres.evals
            if wres.score > score + tol:
                nodes = wres.shared_nodes
                ws1 = wres.ws1_nodes
                ws2 = wres.ws2_nodes
                score = wres.score
                meta = wres.meta

        # 4. Discrete single-slot polish (anoints, runes, jewels, Spirit presets)
        for key, vals in disc_doms.items():
            if deadline is not None and time.perf_counter() >= deadline:
                break
            cur_v = disc.get(key)
            cands = [v for v in vals if v != cur_v]
            if not cands:
                continue
            outs = _eval_batch_cached([(nodes, ws1, ws2, bars, {**disc, key: v}) for v in cands])
            stats["discrete_evals"] += len(cands)
            for v, ev in zip(cands, outs, strict=True):
                if ev is not None and float(ev[0]) > score + tol:
                    disc[key] = v
                    score = float(ev[0])
                    meta = dict(ev[1])

        if score <= start_score + tol:
            converged = True
            break

    return StagePolishResult(
        nodes=nodes,
        ws1_nodes=ws1,
        ws2_nodes=ws2,
        skill_bars=bars,
        discrete_choices=disc,
        score=score,
        meta=meta,
        cycles=cycles,
        converged=converged,
        stats=stats,
    )


def _enumerate_legal_ws_branch_1for1_swaps(
    shared_nodes: Iterable[str],
    own_ws: Iterable[str],
    other_ws: Iterable[str],
    root: str,
    tg: TreeGraph,
    *,
    required_nodes: Iterable[str] = (),
    forbidden_nodes: Iterable[str] = (),
) -> list[tuple[str, str]]:
    """Enumerate 100% of legal 1-for-1 swaps ``(drop_u, add_v)`` within one weapon-set branch.

    Enforces PoE2 weapon-set rules: no keystones or jewel sockets in a weapon-set branch,
    disjointness from ``shared_nodes | other_ws | {root}``, connectivity of ``shared | new_own_ws``
    from ``root``, ``unlockConstraint`` satisfaction, and clean attribute-node hygiene.
    """
    root_s = str(root)
    sh_set = {str(x) for x in shared_nodes} - {root_s}
    own_set = {str(x) for x in own_ws} - {root_s} - sh_set
    oth_set = {str(x) for x in other_ws} - {root_s} - sh_set - own_set
    if not own_set:
        return []
    req_set = {str(x) for x in required_nodes} - {root_s}
    forb_set = (({str(x) for x in forbidden_nodes} | set(BANNED_PLAYFEEL_KEYSTONES)) - {root_s}) - req_set
    blocked = sh_set | own_set | oth_set | forb_set | {root_s}
    swaps: list[tuple[str, str]] = []
    for u in sorted(own_set, key=lambda s: int(s) if s.isdigit() else 10**9):
        if u in req_set:
            continue
        rem_tree = (sh_set | (own_set - {u})) | {root_s}
        comp_id, n_comps = _label_connected_components(rem_tree, tg)
        # Candidate replacement `v` must connect all components of `rem_tree` and be legal in a WS branch
        cands: set[str] = set()
        for n in rem_tree:
            for nb in tg.adj.get(n, ()):
                if nb in blocked or nb not in tg.eff_nodes:
                    continue
                nd = tg.eff_nodes[nb]
                if nd.get("isKeystone") or nd.get("isJewelSocket") or nd.get("ascendancyName"):
                    continue
                cands.add(nb)
        for v in sorted(cands, key=lambda s: int(s) if s.isdigit() else 10**9):
            if n_comps > 1:
                touched = {comp_id[nb] for nb in tg.adj.get(v, ()) if nb in comp_id}
                if len(touched) != n_comps:
                    continue
            new_tree = sh_set | (own_set - {u}) | {v}
            if not tg.satisfies_unlock_constraints(new_tree):
                continue
            if not audit_attribute_node_hygiene(new_tree, tg.adj, tg.eff_nodes, root=root_s).is_clean:
                continue
            swaps.append((u, v))
    return swaps


def _enumerate_legal_ws_cross_swaps(
    shared_nodes: Iterable[str],
    ws1_nodes: Iterable[str],
    ws2_nodes: Iterable[str],
    root: str,
    tg: TreeGraph,
    *,
    required_nodes: Iterable[str] = (),
) -> list[tuple[str, str]]:
    """Enumerate 100% of legal single-node swaps ``(u_from_ws1, v_from_ws2)`` exchanging one WS1 node and one WS2 node."""
    root_s = str(root)
    sh_set = {str(x) for x in shared_nodes} - {root_s}
    w1_set = {str(x) for x in ws1_nodes} - {root_s} - sh_set
    w2_set = {str(x) for x in ws2_nodes} - {root_s} - sh_set - w1_set
    if not w1_set or not w2_set:
        return []
    req_set = {str(x) for x in required_nodes} - {root_s}
    swaps: list[tuple[str, str]] = []
    for u in sorted(w1_set, key=lambda s: int(s) if s.isdigit() else 10**9):
        if u in req_set:
            continue
        for v in sorted(w2_set, key=lambda s: int(s) if s.isdigit() else 10**9):
            if v in req_set:
                continue
            t1 = sh_set | (w1_set - {u}) | {v}
            t2 = sh_set | (w2_set - {v}) | {u}
            if _label_connected_components(t1 | {root_s}, tg)[1] != 1:
                continue
            if _label_connected_components(t2 | {root_s}, tg)[1] != 1:
                continue
            if not (tg.satisfies_unlock_constraints(t1) and tg.satisfies_unlock_constraints(t2)):
                continue
            if not (
                audit_attribute_node_hygiene(t1, tg.adj, tg.eff_nodes, root=root_s).is_clean
                and audit_attribute_node_hygiene(t2, tg.adj, tg.eff_nodes, root=root_s).is_clean
            ):
                continue
            swaps.append((u, v))
    return swaps


def audit_stage_optimality(
    stage_name: str,
    nodes: Sequence[str],
    skill_bars: Mapping[str, Sequence[str]],
    tg: TreeGraph,
    root: str,
    eval_fn: Callable[
        [list[str], list[str], list[str], dict[str, tuple[str, ...]], dict[str, Any]],
        tuple[float, dict[str, Any]] | None,
    ],
    *,
    ws1_nodes: Sequence[str] = (),
    ws2_nodes: Sequence[str] = (),
    discrete_choices: Mapping[str, Any] | None = None,
    discrete_domains: Mapping[str, Sequence[Any]] | None = None,
    eval_batch_fn: Callable[
        [list[tuple[list[str], list[str], list[str], dict[str, tuple[str, ...]], dict[str, Any]]]],
        list[tuple[float, dict[str, Any]] | None],
    ]
    | None = None,
    required_nodes: Iterable[str] = (),
    forbidden_nodes: Iterable[str] = (),
    max_sockets: int | None = None,
    min_sockets: int | None = None,
    char_lv: int = 98,
    max_support_tier: int = 5,
    allow_lineage: bool = True,
    candidate_pools_by_skill: Mapping[str, Iterable[str]] | None = None,
    forbidden_supports_by_skill: Mapping[str, Iterable[str]] | None = None,
    max_links_by_skill: Mapping[str, int] | None = None,
    audit_passives: bool = True,
    audit_2swap_supports: bool = True,
    top_m_2swap: int | None = None,
    tol: float = 1e-6,
    deadline: float | None = None,
    eval_cache: dict[Any, Any] | None = None,
) -> StageOptimalityAudit:
    """Independently verify 0 improving legal moves across passives (shared, bridge, WS1, WS2 & cross-set), 1+2-swap supports, and discrete slots."""
    w1 = sorted({str(n) for n in ws1_nodes} - {str(root)}, key=lambda s: int(s) if s.isdigit() else 10**9)
    w2 = sorted({str(n) for n in ws2_nodes} - {str(root)}, key=lambda s: int(s) if s.isdigit() else 10**9)
    ws_union = set(w1) | set(w2)
    base_nodes = sorted(
        ({str(n) for n in nodes} - {str(root)}) - ws_union,
        key=lambda s: int(s) if s.isdigit() else 10**9,
    )
    bars = {str(k): tuple(str(x) for x in v) for k, v in skill_bars.items()}
    disc = dict(discrete_choices or {})
    pools_map = {str(k): list(v) for k, v in (candidate_pools_by_skill or {}).items()}
    forb_map = {str(k): list(v) for k, v in (forbidden_supports_by_skill or {}).items()}
    max_links_map = {str(k): int(v) for k, v in (max_links_by_skill or {}).items()}

    cache: dict[Any, tuple[float, dict[str, Any]] | None] = eval_cache if eval_cache is not None else {}

    locked_cnt = len(({str(x) for x in required_nodes} - {str(root)}) & (set(base_nodes) | set(w1) | set(w2)))

    def _incomplete_audit(base_score: float = 0.0) -> StageOptimalityAudit:
        return StageOptimalityAudit(
            stage_name=stage_name,
            baseline_score=base_score,
            checked_passive_1for1=0,
            checked_support_1swap=0,
            checked_support_2swap=0,
            checked_discrete=0,
            passive_audit_complete=False,
            support_audit_complete=False,
            discrete_audit_complete=False,
            locked_node_count=locked_cnt,
        )

    base_key = _state_cache_key(base_nodes, w1, w2, bars, disc)
    if deadline is not None and time.perf_counter() >= deadline and base_key not in cache:
        # Never spend past-deadline time (or raise) on a baseline evaluation when no cached baseline exists.
        return _incomplete_audit()
    try:
        if base_key in cache:
            base_ev = cache[base_key]
        else:
            base_ev = eval_fn(base_nodes, w1, w2, bars, disc)
            cache[base_key] = base_ev
    except Exception:
        if deadline is not None and time.perf_counter() >= deadline - 0.25:
            return _incomplete_audit()
        raise
    if base_ev is None:
        if deadline is not None and time.perf_counter() >= deadline - 0.25:
            return _incomplete_audit()
        raise RuntimeError(f"audit_stage_optimality({stage_name}): baseline build failed eval_fn!")
    base_sc = float(base_ev[0])

    def _run_batch(
        items: list[tuple[list[str], list[str], list[str], dict[str, tuple[str, ...]], dict[str, Any]]],
    ) -> tuple[list[tuple[float, dict[str, Any]] | None], bool]:
        if not items:
            return [], False

        def _run_chunk(
            chunk: list[tuple[list[str], list[str], list[str], dict[str, tuple[str, ...]], dict[str, Any]]],
        ) -> list[tuple[float, dict[str, Any]] | None]:
            keys = [_state_cache_key(*it) for it in chunk]
            to_run: list[tuple[list[str], list[str], list[str], dict[str, tuple[str, ...]], dict[str, Any]]] = []
            to_run_keys: list[Any] = []
            seen_chunk: set[Any] = set()
            for key, it in zip(keys, chunk, strict=True):
                if key in cache or key in seen_chunk:
                    continue
                seen_chunk.add(key)
                to_run_keys.append(key)
                to_run.append(it)
            if to_run:
                if eval_batch_fn is not None and len(to_run) > 1:
                    outs = eval_batch_fn(to_run)
                else:
                    outs = [eval_fn(*it) for it in to_run]
                for key, out in zip(to_run_keys, outs, strict=True):
                    cache[key] = out
            return [cache[key] for key in keys]

        if deadline is None:
            # Single batch map when uncapped; duplicate states are evaluated at most once via cache.
            return _run_chunk(items), False

        # With an active deadline, process in large adaptive chunks (never a hardcoded 192) so parallel
        # pools are saturated with minimal map-call overhead while deadline checks remain frequent enough.
        out_all: list[tuple[float, dict[str, Any]] | None] = []
        chunk_sz = max(1024, min(len(items) // 4, 8192)) if (eval_batch_fn is not None and len(items) > 1) else 1
        for i in range(0, len(items), chunk_sz):
            if time.perf_counter() >= deadline:
                return out_all, True
            out_all.extend(_run_chunk(items[i : i + chunk_sz]))
        return out_all, False

    # 1. 100% Exhaustive 1-for-1 passive swaps INCLUDING articulation-reconnecting bridge swaps,
    #    plus WS1-branch, WS2-branch, and WS1<->WS2 swaps when split!
    imp_pas: list[tuple[str, str, float]] = []
    checked_pas = 0
    passive_audit_complete = False
    _sort_n = lambda xs: sorted(xs, key=lambda s: int(s) if s.isdigit() else 10**9)
    if audit_passives and (deadline is None or time.perf_counter() < deadline):
        cur_set = set(base_nodes)
        w1_set = set(w1)
        w2_set = set(w2)
        if not w1 and not w2:
            swaps_1 = ets.enumerate_all_legal_1for1_swaps(
                base_nodes,
                root,
                tg,
                required_nodes=required_nodes,
                forbidden_nodes=forbidden_nodes,
                max_sockets=max_sockets,
                min_sockets=min_sockets,
            )
            batch_p = [(_sort_n((cur_set - {u}) | {v}), w1, w2, bars, disc) for u, v in swaps_1]
            outs_p, hit_dl = _run_batch(batch_p)
            checked_pas = len(outs_p)
            for (u, v), ev in zip(swaps_1[: len(outs_p)], outs_p, strict=True):
                if ev is not None and float(ev[0]) > base_sc + tol:
                    imp_pas.append((u, v, float(ev[0]) - base_sc))
            passive_audit_complete = not hit_dl
        else:
            swaps_sh = _enumerate_legal_shared_ws_1for1_swaps(
                base_nodes,
                w1,
                w2,
                root,
                tg,
                required_nodes=required_nodes,
                forbidden_nodes=forbidden_nodes,
                max_sockets=max_sockets,
                min_sockets=min_sockets,
            )
            swaps_w1 = _enumerate_legal_ws_branch_1for1_swaps(
                base_nodes,
                w1,
                w2,
                root,
                tg,
                required_nodes=required_nodes,
                forbidden_nodes=forbidden_nodes,
            )
            swaps_w2 = _enumerate_legal_ws_branch_1for1_swaps(
                base_nodes,
                w2,
                w1,
                root,
                tg,
                required_nodes=required_nodes,
                forbidden_nodes=forbidden_nodes,
            )
            swaps_cross = _enumerate_legal_ws_cross_swaps(
                base_nodes,
                w1,
                w2,
                root,
                tg,
                required_nodes=required_nodes,
            )
            tags_and_batch: list[
                tuple[str, str, tuple[list[str], list[str], list[str], dict[str, tuple[str, ...]], dict[str, Any]]]
            ] = []
            for u, v in swaps_sh:
                tags_and_batch.append((u, v, (_sort_n((cur_set - {u}) | {v}), w1, w2, bars, disc)))
            for u, v in swaps_w1:
                tags_and_batch.append(
                    (f"ws1:{u}", f"ws1:{v}", (base_nodes, _sort_n((w1_set - {u}) | {v}), w2, bars, disc))
                )
            for u, v in swaps_w2:
                tags_and_batch.append(
                    (f"ws2:{u}", f"ws2:{v}", (base_nodes, w1, _sort_n((w2_set - {u}) | {v}), bars, disc))
                )
            for u, v in swaps_cross:
                tags_and_batch.append(
                    (
                        f"ws1:{u}",
                        f"ws2:{v}",
                        (base_nodes, _sort_n((w1_set - {u}) | {v}), _sort_n((w2_set - {v}) | {u}), bars, disc),
                    )
                )
            outs_p, hit_dl = _run_batch([item for _, _, item in tags_and_batch])
            checked_pas = len(outs_p)
            for (u_lbl, v_lbl, _), ev in zip(tags_and_batch[: len(outs_p)], outs_p, strict=True):
                if ev is not None and float(ev[0]) > base_sc + tol:
                    imp_pas.append((u_lbl, v_lbl, float(ev[0]) - base_sc))
            passive_audit_complete = not hit_dl

    # 2. 100% Exhaustive 1-swap + support additions + 2-swap supports on EVERY skill on the bar
    imp_sup: list[tuple[str, tuple[str, ...], float]] = []
    checked_s1 = 0
    checked_s2 = 0
    support_audit_complete = True
    for sk, cur_sups in bars.items():
        if deadline is not None and time.perf_counter() >= deadline:
            support_audit_complete = False
            break
        max_sups_sk = max_links_map.get(sk, len(cur_sups))
        if not cur_sups and max_sups_sk <= 0:
            continue
        other_sups = [sups for osk, sups in bars.items() if osk != sk]
        pool_sk = sks.datamined_legal_supports(
            sk,
            char_lv=char_lv,
            max_support_tier=max_support_tier,
            allow_lineage=allow_lineage,
            candidate_pool=pools_map.get(sk),
            other_skills_supports=other_sups,
            forbidden_supports=forb_map.get(sk, ()),
        )
        cur_set_s = set(cur_sups)
        used_lin = frozenset(lk for osk_s in other_sups for s in osk_s if (lk := ss._lineage_key(s)) is not None)
        s1_cands: list[tuple[str, ...]] = []
        seen_s: set[frozenset[str]] = {frozenset(cur_sups)}
        # 2a. Support additions whenever `len(cur_sups) < max_sups_sk` (including empty bars!)
        if len(cur_sups) < max_sups_sk:
            for cand_g in pool_sk:
                if cand_g in cur_set_s:
                    continue
                trial = [*cur_sups, cand_g]
                fs = frozenset(trial)
                if fs in seen_s:
                    continue
                if not ss._is_combo_legal(sk, trial, used_lineage_elsewhere=used_lin):
                    continue
                seen_s.add(fs)
                s1_cands.append(tuple(trial))
        # 2b. 1-for-1 support replacements
        for idx in range(len(cur_sups)):
            for cand_g in pool_sk:
                if cand_g in cur_set_s:
                    continue
                trial = list(cur_sups)
                trial[idx] = cand_g
                fs = frozenset(trial)
                if fs in seen_s:
                    continue
                if not ss._is_combo_legal(sk, trial, used_lineage_elsewhere=used_lin):
                    continue
                seen_s.add(fs)
                s1_cands.append(tuple(trial))
        s1_outs, hit_s1 = _run_batch([(base_nodes, w1, w2, {**bars, sk: c}, disc) for c in s1_cands])
        checked_s1 += len(s1_outs)
        if hit_s1:
            support_audit_complete = False
        # Rank candidates by their best 1-swap score for 2-swap audit
        cand_best_sc: dict[str, float] = {}
        for c, ev in zip(s1_cands[: len(s1_outs)], s1_outs, strict=True):
            if ev is None:
                continue
            sc_v = float(ev[0])
            if sc_v > base_sc + tol:
                imp_sup.append((sk, c, sc_v - base_sc))
            added = [g for g in c if g not in cur_set_s]
            if added:
                g_add = added[0]
                if sc_v > cand_best_sc.get(g_add, -1e300):
                    cand_best_sc[g_add] = sc_v

        all_2swap_pool = list(dict.fromkeys(g for g in pool_sk if g not in cur_set_s))
        if audit_2swap_supports and len(cur_sups) >= 2 and len(all_2swap_pool) >= 2:
            if deadline is not None and time.perf_counter() >= deadline:
                support_audit_complete = False
                continue
            scored_cands = [g for g, _ in sorted(cand_best_sc.items(), key=lambda kv: (-kv[1], kv[0]))]
            scored_set = set(scored_cands)
            unscored_cands = [g for g in all_2swap_pool if g not in scored_set]
            ranked_cands = [*scored_cands, *unscored_cands]
            if top_m_2swap is not None and len(ranked_cands) > int(top_m_2swap):
                support_audit_complete = False
                top_m = ranked_cands[: int(top_m_2swap)]
            else:
                top_m = ranked_cands
            s2_cands: list[tuple[str, ...]] = []
            for i, j in combinations(range(len(cur_sups)), 2):
                for g1, g2 in combinations(top_m, 2):
                    trial = list(cur_sups)
                    trial[i] = g1
                    trial[j] = g2
                    fs = frozenset(trial)
                    if fs in seen_s:
                        continue
                    if not ss._is_combo_legal(sk, trial, used_lineage_elsewhere=used_lin):
                        continue
                    seen_s.add(fs)
                    s2_cands.append(tuple(trial))
            s2_outs, hit_s2 = _run_batch([(base_nodes, w1, w2, {**bars, sk: c}, disc) for c in s2_cands])
            checked_s2 += len(s2_outs)
            if hit_s2:
                support_audit_complete = False
            for c, ev in zip(s2_cands[: len(s2_outs)], s2_outs, strict=True):
                if ev is not None and float(ev[0]) > base_sc + tol:
                    imp_sup.append((sk, c, float(ev[0]) - base_sc))

    # 3. 100% Exhaustive discrete slot checks
    imp_disc: list[tuple[str, Any, float]] = []
    checked_disc = 0
    discrete_audit_complete = True
    for key, vals in (discrete_domains or {}).items():
        if deadline is not None and time.perf_counter() >= deadline:
            discrete_audit_complete = False
            break
        cur_v = disc.get(key)
        cands_d = [v for v in vals if v != cur_v]
        if not cands_d:
            continue
        outs_d, hit_d = _run_batch([(base_nodes, w1, w2, bars, {**disc, key: v}) for v in cands_d])
        checked_disc += len(outs_d)
        if hit_d:
            discrete_audit_complete = False
        for v, ev in zip(cands_d[: len(outs_d)], outs_d, strict=True):
            if ev is not None and float(ev[0]) > base_sc + tol:
                imp_disc.append((str(key), v, float(ev[0]) - base_sc))

    imp_pas.sort(key=lambda x: -x[2])
    imp_sup.sort(key=lambda x: -x[2])
    imp_disc.sort(key=lambda x: -x[2])

    return StageOptimalityAudit(
        stage_name=stage_name,
        baseline_score=base_sc,
        checked_passive_1for1=checked_pas,
        checked_support_1swap=checked_s1,
        checked_support_2swap=checked_s2,
        checked_discrete=checked_disc,
        improving_passive_swaps=imp_pas,
        improving_support_swaps=imp_sup,
        improving_discrete_swaps=imp_disc,
        passive_audit_complete=passive_audit_complete,
        support_audit_complete=support_audit_complete,
        discrete_audit_complete=discrete_audit_complete,
        locked_node_count=locked_cnt,
    )
