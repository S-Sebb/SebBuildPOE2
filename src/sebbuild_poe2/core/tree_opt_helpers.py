"""Class-agnostic passive-tree & jewel optimization primitives shared across SebBuildPOE2 optimizers.

Provides fast, 100% deterministic building blocks so build-specific optimizers (Invoker, Master at Arms,
and future classes) share one canonical implementation of:
  1. ``route_steiner_tree`` — value-aware multi-source BFS Steiner routing with shortest-path caching.
  2. ``prune_tree_to_budget`` — connectivity-preserving greedy leaf/branch pruning down to a target budget.
  3. ``local_branch_swap_search`` — convergent 1-for-1 branch-swap & leaf-swap local search.
  4. ``trim_leaves_for_disconnected`` — clean budget freeing for ``From Nothing`` / ``Controlled Metamorphosis``.
  5. ``generate_jewel_candidates`` & ``optimize_jewel_loadout`` — roll-policy-compliant candidate generation
     and unique-limit-aware combinatorial loadout search wired to ``core.jewel_engine``, ``core.roll_policy``,
     and ``core.validators``.
"""

from __future__ import annotations

import heapq
import itertools
import math
import random
from collections import deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import progression as prog
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.core import validators as _V
from sebbuild_poe2.core.progression import _neighbors, _norm_roots, _sort_nids


def _nid_sort_key(nid: str) -> tuple[int, int, str]:
    """Deterministic sort key handling both numeric and non-numeric passive node IDs."""
    s = str(nid)
    return (0, int(s), "") if s.isdigit() else (1, 0, s)


# ===========================================================================
# 1. Multi-source value-aware shortest paths & Steiner tree routing
# ===========================================================================


def _multi_source_shortest_paths(
    sources: set[str],
    adj: Mapping[str, Iterable[str]],
    *,
    max_hops: int = 40,
    node_weights: Mapping[str, float] | None = None,
    attribute_nodes: set[str] | frozenset[str] | None = None,
) -> tuple[dict[str, int], dict[str, str | None]]:
    """Layer-by-layer BFS (or value-aware Dijkstra when ``attribute_nodes`` is given) from ``sources``."""
    dist_h: dict[str, int] = {s: 0 for s in sources}
    parent: dict[str, str | None] = {s: None for s in sources}
    if max_hops <= 0:
        return dist_h, parent

    if not node_weights:
        dq: deque[str] = deque(_sort_nids(sources))
        while dq:
            u = dq.popleft()
            nh = dist_h[u] + 1
            if nh > max_hops:
                continue
            for v in _neighbors(adj, u):
                if v not in dist_h:
                    dist_h[v] = nh
                    parent[v] = u
                    dq.append(v)
        return dist_h, parent

    if attribute_nodes:
        # Value-aware effective hop cost: pure Attribute nodes cost 1.0, while positive-weight real stat nodes
        # receive a modest bounded discount down to 0.75 so seed routing naturally prefers real stat arms when
        # point counts are equal or nearly equal without blindly sacrificing combat value.
        pos_ws = [float(w) for k, w in node_weights.items() if k not in attribute_nodes and float(w) > 0.0]
        w_scale = max(pos_ws) if pos_ws else 1.0
        best_cost: dict[str, tuple[float, int, float]] = {s: (0.0, 0, 0.0) for s in sources}
        pq: list[tuple[float, int, float, str]] = [(0.0, 0, 0.0, s) for s in _sort_nids(sources)]
        heapq.heapify(pq)
        while pq:
            c, h, neg_w, u = heapq.heappop(pq)
            if (c, h, neg_w) > best_cost[u]:
                continue
            if h >= max_hops:
                continue
            nh = h + 1
            for v in _neighbors(adj, u):
                wv = float(node_weights.get(v, 0.0))
                if v in attribute_nodes:
                    step = 1.0
                else:
                    norm_w = max(0.0, min(1.0, wv / w_scale)) if wv > 0.0 else 0.0
                    step = max(0.75, 1.0 - 0.25 * norm_w)
                cand = (round(c + step, 9), nh, round(neg_w - wv, 9))
                prev = best_cost.get(v)
                if prev is None or cand < prev:
                    best_cost[v] = cand
                    dist_h[v] = nh
                    parent[v] = u
                    heapq.heappush(pq, (cand[0], cand[1], cand[2], v))
        return dist_h, parent

    best_w: dict[str, float] = {s: 0.0 for s in sources}
    layer = _sort_nids(sources)
    for nh in range(1, max_hops + 1):
        next_layer: set[str] = set()
        for u in layer:
            cw = best_w[u]
            for v in _neighbors(adj, u):
                old_h = dist_h.get(v)
                if old_h is not None and old_h < nh:
                    continue
                nw = cw + float(node_weights.get(v, 0.0))
                prev_p = parent.get(v)
                u_key = (0, int(u), "") if u.isdigit() else (1, 0, u)
                p_key = (0, int(prev_p), "") if (prev_p is not None and prev_p.isdigit()) else (1, 0, prev_p or "")
                if old_h is None or nw > best_w[v] + 1e-12 or (abs(nw - best_w[v]) <= 1e-12 and u_key < p_key):
                    dist_h[v] = nh
                    best_w[v] = nw
                    parent[v] = u
                    next_layer.add(v)
        if not next_layer:
            break
        layer = _sort_nids(next_layer)
    return dist_h, parent


def _extract_new_nodes(parent: Mapping[str, str | None], sources: set[str], target: str) -> list[str]:
    out: list[str] = []
    cur: str | None = target
    while cur is not None and cur not in sources:
        out.append(cur)
        cur = parent.get(cur)
    out.reverse()
    return out


def route_steiner_tree(
    start_nid: str | int | Iterable[str | int],
    target_nids: Sequence[str | int],
    adj: Mapping[str, Iterable[str]],
    node_weights: Mapping[str, float] | None = None,
    *,
    point_budget: int | None = None,
    opt_targets: Sequence[str | int] = (),
    min_jewel_sockets: int = 0,
    jewel_socket_ids: Sequence[str | int] = (),
    max_hops: int = 44,
    attribute_nodes: Iterable[str | int] | None = None,
) -> list[str]:
    """Build a compact, 100% connected Steiner tree from ``start_nid`` covering ``target_nids``.

    Uses closest-first Steiner insertion with value-aware tie-breaking (``node_weights``, higher = preferred)
    and per-tree-state multi-source BFS/Dijkstra caching. Optionally routes up to ``min_jewel_sockets`` nearest
    jewel sockets and optional secondary targets within ``point_budget``.

    Returns sorted regular node IDs (excluding ``start_nid`` root(s)).
    """
    roots = _norm_roots(start_nid)
    attr_set = frozenset(str(a) for a in attribute_nodes) if attribute_nodes is not None else None
    allocated: set[str] = set(roots)
    bfs_cache: dict[frozenset[str], tuple[dict[str, int], dict[str, str | None]]] = {}

    # Reject unknown mandatory targets up front rather than silently dropping them
    req_targets = [str(t) for t in target_nids]
    unknown_req = _sort_nids(t for t in req_targets if t not in adj and t not in roots)
    if unknown_req:
        raise ValueError(f"Unknown mandatory Steiner target(s) not in graph: {unknown_req}")

    def _get_bfs(cur_set: set[str]) -> tuple[dict[str, int], dict[str, str | None]]:
        key = frozenset(cur_set)
        cached = bfs_cache.get(key)
        if cached is None:
            cached = _multi_source_shortest_paths(
                cur_set, adj, max_hops=max_hops, node_weights=node_weights, attribute_nodes=attr_set
            )
            bfs_cache[key] = cached
        return cached

    def _route_phase(
        targets: Sequence[str | int],
        *,
        required: bool = False,
        stop_after: int | None = None,
    ) -> list[str]:
        remaining = _sort_nids(t for t in targets if str(t) not in allocated and str(t) in adj)
        skipped_budget: list[str] = []
        added = 0
        while remaining:
            if stop_after is not None and added >= stop_after:
                break
            dist_h, parent = _get_bfs(allocated)
            best_t: str | None = None
            best_new: list[str] | None = None
            best_key: tuple[int, float, int, str] | None = None
            for t in remaining:
                if t not in dist_h:
                    continue
                new_nodes = _extract_new_nodes(parent, allocated, t)
                cost = len(new_nodes)
                w_sum = sum(float(node_weights.get(x, 0.0)) for x in new_nodes) if node_weights else 0.0
                t_ord = int(t) if t.isdigit() else 10**9
                key = (cost, -round(w_sum, 9), t_ord, t)
                if best_key is None or key < best_key:
                    best_key = key
                    best_t = t
                    best_new = new_nodes
            if best_t is None or best_new is None:
                break
            if point_budget is not None and len(allocated - roots) + len(best_new) > point_budget:
                skipped_budget.append(best_t)
                remaining.remove(best_t)
                continue
            allocated.update(best_new)
            remaining.remove(best_t)
            added += 1

        unsatisfied = _sort_nids(set(remaining) | set(skipped_budget))
        if required and unsatisfied:
            raise ValueError(
                f"Unable to route mandatory Steiner target(s) within budget={point_budget} / max_hops={max_hops}: "
                f"{unsatisfied}"
            )
        return unsatisfied

    _route_phase(req_targets, required=True)
    if min_jewel_sockets > 0:
        js_set = {str(j) for j in jewel_socket_ids}
        have_js = sum(1 for n in allocated if n in js_set)
        if have_js < min_jewel_sockets:
            if jewel_socket_ids:
                _route_phase(jewel_socket_ids, required=False, stop_after=min_jewel_sockets - have_js)
            have_js_after = sum(1 for n in allocated if n in js_set)
            if have_js_after < min_jewel_sockets:
                raise ValueError(
                    f"Unable to route required min_jewel_sockets={min_jewel_sockets} (only reached {have_js_after})"
                )
    if opt_targets:
        _route_phase(opt_targets, required=False)

    result = _sort_nids(allocated - roots)
    prog.verify_connected(result, roots, adj, strict=True)
    return result


# ===========================================================================
# 2. Connectivity-preserving pruning to budget
# ===========================================================================


def prune_tree_to_budget(
    nodes: Iterable[str | int],
    budget: int,
    start_nid: str | int | Iterable[str | int],
    adj: Mapping[str, Iterable[str]],
    eval_fn: Callable[[set[str]], float],
    *,
    protected: Iterable[str | int] = (),
    disconnected_allowed: Iterable[str | int] = (),
    must_drop: Iterable[str | int] = (),
) -> list[str]:
    """Greedily prune leaves (and any ``must_drop`` branches) until ``len(nodes) <= budget``.

    Preserves 100% connectivity of the backbone to ``start_nid``, keeps every ``protected`` node,
    and preserves all ``disconnected_allowed`` nodes untouched unless explicitly listed in ``must_drop``.
    """
    if budget < 0:
        raise ValueError(f"budget must be >= 0, got {budget}")

    roots = _norm_roots(start_nid)
    prot = {str(p) for p in protected} | roots
    disc = {str(d) for d in disconnected_allowed}
    cur = {str(n) for n in nodes} - roots
    backbone = cur - disc
    kept_disc = cur & disc

    # Drop explicit must_drop nodes first (re-checking connectivity & protected set)
    for md in _sort_nids(must_drop):
        if md in kept_disc:
            if md in prot:
                raise ValueError(f"Cannot drop protected disconnected node {md!r}")
            kept_disc.remove(md)
        elif md in backbone:
            if md in prot:
                raise ValueError(f"Cannot drop protected node {md!r}")
            rem = backbone - {md}
            comp = prog.connected_component(rem, roots, adj) - roots
            dropped = backbone - comp
            if dropped & prot:
                raise ValueError(f"Dropping {md!r} disconnects protected node(s): {sorted(dropped & prot)}")
            backbone = comp

    memo: dict[frozenset[str], float] = {}

    def _eval(nset: set[str]) -> float:
        k = frozenset(nset)
        val = memo.get(k)
        if val is None:
            val = float(eval_fn(set(nset)))
            memo[k] = val
        return val

    while len(backbone | kept_disc) > budget:
        full_bb = backbone | roots
        # Allow removing ANY unprotected non-articulation node (both degree-1 leaves and cycle nodes!)
        removable: list[str] = []
        for u in _sort_nids(backbone):
            if u in prot:
                continue
            deg = sum(1 for nb in _neighbors(adj, u) if nb in full_bb)
            if deg <= 1 or prog.verify_connected(backbone - {u}, roots, adj):
                removable.append(u)
        if not removable:
            raise ValueError(
                f"Cannot prune further: {len(backbone | kept_disc)} > budget {budget} with 0 removable non-articulation nodes"
            )
        best_node: str | None = None
        best_score = -1e18
        for u in removable:
            cand = (backbone - {u}) | kept_disc
            sc = _eval(cand)
            if best_node is None or sc > best_score + 1e-12:
                best_score = sc
                best_node = u
        assert best_node is not None
        backbone.remove(best_node)

    prog.verify_connected(backbone, roots, adj, strict=True)
    return _sort_nids(backbone | kept_disc)


# ===========================================================================
# 3. Local branch-swap & leaf-swap search
# ===========================================================================


@dataclass(frozen=True)
class LocalSearchResult:
    """Result returned by ``local_branch_swap_search``."""

    alloc_nodes: list[str]
    score: float
    rounds: int
    eval_count: int


def local_branch_swap_search(
    nodes: Iterable[str | int],
    budget: int,
    candidate_pool: Sequence[str | int],
    start_nid: str | int | Iterable[str | int],
    adj: Mapping[str, Iterable[str]],
    eval_fn: Callable[[set[str]], float],
    *,
    protected: Iterable[str | int] = (),
    disconnected_allowed: Iterable[str | int] = (),
    node_weights: Mapping[str, float] | None = None,
    max_rounds: int = 8,
    max_path_hops: int = 16,
    allow_small_fill: bool = True,
) -> LocalSearchResult:
    """Convergent local search: greedy fill + 1-for-1 branch-for-branch swaps + 1-for-1 leaf-for-frontier swaps."""
    roots = _norm_roots(start_nid)
    prot = {str(p) for p in protected} | roots
    disc = {str(d) for d in disconnected_allowed}
    pool = _sort_nids(c for c in candidate_pool if str(c) in adj and str(c) not in roots)
    pool_set = set(pool)

    cur_all = {str(n) for n in nodes} - roots
    kept_disc = cur_all & disc
    backbone = cur_all - kept_disc
    prog.verify_connected(backbone, roots, adj, strict=True)

    memo: dict[frozenset[str], float] = {}
    eval_count = 0

    def _eval(bb: set[str]) -> float:
        nonlocal eval_count
        full = bb | kept_disc
        k = frozenset(full)
        val = memo.get(k)
        if val is None:
            eval_count += 1
            val = float(eval_fn(set(full)))
            memo[k] = val
        return val

    def _spent(bb: set[str]) -> int:
        # Union prevents double-counting when a connected path passes through an already-paid disconnected node!
        return len(bb | kept_disc)

    def _greedy_fill(bb: set[str]) -> tuple[set[str], float]:
        cur = set(bb)
        sc = _eval(cur)
        while _spent(cur) < budget:
            rem = budget - _spent(cur)
            dist_h, parent = _multi_source_shortest_paths(
                cur | roots,
                adj,
                max_hops=min(rem + len(kept_disc), max_path_hops),
                node_weights=node_weights,
            )
            best_ratio = 0.0
            best_new: list[str] | None = None
            best_sc = sc
            for t in pool:
                if t in cur or t in kept_disc or t not in dist_h:
                    continue
                if dist_h[t] <= 0:
                    continue
                new_nodes = _extract_new_nodes(parent, cur | roots, t)
                cand = cur | set(new_nodes)
                inc_cost = _spent(cand) - _spent(cur)
                if inc_cost <= 0 or inc_cost > rem:
                    continue
                csc = _eval(cand)
                gain = csc - sc
                if gain <= 1e-9:
                    continue
                ratio = gain / inc_cost
                if ratio > best_ratio + 1e-12:
                    best_ratio = ratio
                    best_new = new_nodes
                    best_sc = csc
            if best_new is not None:
                cur.update(best_new)
                sc = best_sc
                continue

            if not allow_small_fill:
                break
            frontier: set[str] = set()
            for u in cur | roots:
                for nb in _neighbors(adj, u):
                    if nb not in cur and nb not in roots and nb not in kept_disc:
                        frontier.add(nb)
            best_v: str | None = None
            best_vsc = sc
            for v in _sort_nids(frontier):
                csc = _eval(cur | {v})
                if csc > best_vsc + 1e-9:
                    best_vsc = csc
                    best_v = v
            if best_v is None:
                break
            cur.add(best_v)
            sc = best_vsc
        return cur, sc

    if _spent(backbone) > budget:
        pruned = prune_tree_to_budget(
            backbone | kept_disc,
            budget,
            roots,
            adj,
            eval_fn,
            protected=prot,
            disconnected_allowed=kept_disc,
        )
        backbone = set(pruned) - kept_disc

    backbone, cur_sc = _greedy_fill(backbone)
    rounds_run = 0

    for _ in range(max_rounds):
        rounds_run += 1
        improved = False

        # 1. Branch-for-branch 1-for-1 swap over candidate_pool targets currently in backbone
        removable_targets = [
            u
            for u in _sort_nids(backbone)
            if u not in prot and (u in pool_set or sum(1 for nb in _neighbors(adj, u) if nb in (backbone | roots)) == 1)
        ]
        unalloc_cands = [w for w in pool if w not in backbone and w not in kept_disc]

        best_bb: set[str] | None = None
        best_sc = cur_sc

        for u in removable_targets:
            # Protect all OTHER pool targets currently allocated so we only prune u's exclusive branch
            prot_u = prot | (backbone & pool_set - {u})
            branch = prog.exclusive_branch(backbone, u, roots, adj, protected=prot_u)
            if not branch:
                continue
            pr = backbone - branch
            rem = budget - _spent(pr)
            if rem <= 0:
                continue
            dist_h, parent = _multi_source_shortest_paths(
                pr | roots,
                adj,
                max_hops=min(rem + len(kept_disc), max_path_hops),
                node_weights=node_weights,
            )
            for w in unalloc_cands:
                if w not in dist_h or dist_h[w] <= 0:
                    continue
                new_nodes = _extract_new_nodes(parent, pr | roots, w)
                cand = pr | set(new_nodes)
                if _spent(cand) > budget:
                    continue
                csc = _eval(cand)
                if csc > best_sc + 1e-9:
                    best_sc = csc
                    best_bb = cand

        if best_bb is not None:
            backbone, cur_sc = _greedy_fill(best_bb)
            improved = True
            continue

        # 2. 1-for-1 leaf-for-frontier swap
        full_bb = backbone | roots
        leaves = [
            u
            for u in _sort_nids(backbone)
            if u not in prot and sum(1 for nb in _neighbors(adj, u) if nb in full_bb) == 1
        ]
        frontier_nodes: set[str] = set()
        for u in full_bb:
            for nb in _neighbors(adj, u):
                if nb not in backbone and nb not in roots and nb not in kept_disc:
                    frontier_nodes.add(nb)
        sorted_frontier = _sort_nids(frontier_nodes)
        best_swap: tuple[str, str] | None = None
        best_swap_sc = cur_sc
        for u in leaves:
            base = backbone - {u}
            base_with_roots = base | roots
            for v in sorted_frontier:
                if not any(nb in base_with_roots for nb in _neighbors(adj, v)):
                    continue
                csc = _eval(base | {v})
                if csc > best_swap_sc + 1e-9:
                    best_swap_sc = csc
                    best_swap = (u, v)
        if best_swap is not None:
            u, v = best_swap
            backbone.remove(u)
            backbone.add(v)
            cur_sc = best_swap_sc
            improved = True

        if not improved:
            break

    prog.verify_connected(backbone, roots, adj, strict=True)
    final_all = backbone | kept_disc
    orig_prot = {str(p) for p in protected} & cur_all
    assert orig_prot.issubset(final_all), f"local_branch_swap_search dropped protected node(s): {orig_prot - final_all}"
    return LocalSearchResult(
        alloc_nodes=_sort_nids(final_all),
        score=cur_sc,
        rounds=rounds_run,
        eval_count=eval_count,
    )


# ===========================================================================
# 4. Disconnected-node budget trimming (From Nothing / Controlled Metamorphosis)
# ===========================================================================


def trim_leaves_for_disconnected(
    base_nodes: Sequence[str | int],
    add_disconnected: int | Iterable[str | int],
    start_nid: str | int | Iterable[str | int],
    adj: Mapping[str, Iterable[str]],
    score_fn: Callable[[str], float],
    *,
    protected: Iterable[str | int] = (),
    avoid_dead_end_nodes: Iterable[str | int] = (),
    protect_sockets_and_keystones: bool = True,
    geom: je.PassiveTreeGeometry | None = None,
) -> list[str] | None:
    """Peel lowest-``score_fn`` leaf nodes from ``base_nodes`` to free passive points for disconnected picks.

    ``add_disconnected`` may be either an integer count of leaves to peel, or an iterable of disconnected node IDs
    to be added (bare ``str``/``bytes`` raises ``TypeError``). Automatically protects ``protected``, ``start_nid``,
    any intersection ``base_nodes & add_disconnected`` (preventing post-union budget overflow), and (when
    ``protect_sockets_and_keystones=True``) PoE2 jewel sockets & keystones. Enforces dead-end avoidance on
    ``avoid_dead_end_nodes`` at every step.
    """
    if isinstance(add_disconnected, (str, bytes)):
        raise TypeError("add_disconnected must be an int or iterable of node IDs, not a bare str/bytes")

    roots = _norm_roots(start_nid)
    base_set = {str(n) for n in base_nodes} - roots
    disc_overlap: set[str] = set()
    if isinstance(add_disconnected, bool):
        raise TypeError("add_disconnected must be an int or iterable of node IDs, not bool")
    if isinstance(add_disconnected, int):
        n_trim = add_disconnected
    else:
        disc_req = {str(n) for n in add_disconnected} - roots
        disc_overlap = base_set & disc_req
        n_trim = len(disc_req - base_set)

    if n_trim <= 0:
        return _sort_nids(base_set)

    prot = {str(p) for p in protected} | roots | disc_overlap
    if protect_sockets_and_keystones:
        g = geom if geom is not None else je.get_default_geometry()
        for nid in base_set:
            node = g.nodes.get(nid)
            if node and (node.get("isJewelSocket") or node.get("isKeystone")):
                prot.add(nid)

    avoid_dead = {str(x) for x in avoid_dead_end_nodes}
    cur = set(base_set) | roots

    for step in range(n_trim):
        rem = n_trim - step
        leaves = [
            u
            for u in _sort_nids(cur - roots)
            if u not in prot and sum(1 for nb in _neighbors(adj, u) if nb in cur) == 1
        ]
        if not leaves:
            return None

        if avoid_dead:
            # If any avoid_dead node is ALREADY a dangling leaf (not protected), peel it immediately!
            dangling_avoid = [u for u in leaves if u in avoid_dead]
            if dangling_avoid:
                leaves = dangling_avoid
            else:
                # Enforce dead-end avoidance at EVERY step: prefer leaves whose removal does NOT expose
                # an avoid_dead parent as a new degree-1 leaf (or only allow exposing an unprotected avoid_dead
                # parent if rem >= 2 so the next step can peel it cleanly).
                strictly_safe: list[str] = []
                peelable_chain: list[str] = []
                for u in leaves:
                    parent = next(nb for nb in _neighbors(adj, u) if nb in cur)
                    exposes_dead = parent in avoid_dead and sum(1 for nb in _neighbors(adj, parent) if nb in cur) == 2
                    if not exposes_dead:
                        strictly_safe.append(u)
                    elif rem >= 2 and parent not in prot:
                        peelable_chain.append(u)
                leaves = strictly_safe if strictly_safe else peelable_chain
                if not leaves:
                    return None

        pick = min(
            leaves,
            key=lambda u: (round(float(score_fn(u)), 9), int(u) if u.isdigit() else 0),
        )
        cur.remove(pick)

    trimmed = cur - roots
    if not prog.verify_connected(trimmed, roots, adj):
        return None
    if avoid_dead and any(n in avoid_dead and sum(1 for nb in _neighbors(adj, n) if nb in cur) <= 1 for n in trimmed):
        return None
    return _sort_nids(trimmed)


# ===========================================================================
# 5. Roll-policy-compliant jewel candidate generation & combinatorial optimizer
# ===========================================================================


def realistic_roll_value(
    min_val: float,
    max_val: float,
    tier: str,
    *,
    higher_is_better: bool = True,
    abs_cap: float | None = None,
    step: float | None = None,
) -> float:
    """Return the highest grid-aligned roll compliant with ``core.roll_policy.UNIQUE_ROLL_POSITION_CAP[tier]``.

    Preserves fractional step precision (e.g. ``0.1`` for ``1.0..1.5`` or ``0.01`` for ``0.05..0.15``) using
    ``core.roll_policy._infer_roll_step`` so fractional mods are never truncated to integers.
    """
    t = tier.strip().lower()
    pos_cap = rp.UNIQUE_ROLL_POSITION_CAP[t]
    lo, hi = min(min_val, max_val), max(min_val, max_val)
    if hi - lo <= 1e-9:
        return lo
    eff_step = float(step) if step is not None else rp._infer_roll_step(lo, hi, lo)
    if eff_step <= 0.0:
        eff_step = 1.0
    span = hi - lo
    if higher_is_better:
        steps = math.floor((span * pos_cap + 1e-9) / eff_step)
        val = round(lo + steps * eff_step, 6)
        if abs_cap is not None:
            val = min(val, float(abs_cap))
        return max(lo, min(hi, val))
    # Lower value is better (e.g. Flesh Crucible penalty): position = (hi - val) / (hi - lo) <= pos_cap
    steps = math.floor((span * pos_cap + 1e-9) / eff_step)
    val = round(hi - steps * eff_step, 6)
    if abs_cap is not None:
        val = max(val, float(abs_cap))
    return max(lo, min(hi, val))


@dataclass(frozen=True)
class JewelProfileSpec:
    """Declarative per-build jewel candidate blueprint consumed by ``generate_jewel_candidates``."""

    rare_base_types: tuple[Literal["Emerald", "Ruby", "Sapphire"], ...] = ("Emerald",)
    rare_prefix_keys: tuple[str, ...] = ()
    rare_suffix_keys: tuple[str, ...] = ()
    prism_skills: tuple[str, ...] = ()
    time_lost_bases: tuple[Literal["Emerald", "Ruby", "Sapphire", "Diamond"], ...] = ()
    time_lost_radius_tiers: tuple[Literal["small", "medium", "large"], ...] = ("small", "medium")
    time_lost_grants: tuple[je.TimeLostGrant, ...] = ()
    against_the_darkness_mod_pairs: tuple[tuple[str, str], ...] = ()
    hotw_prefix_pairs: tuple[tuple[str, str], ...] = ()
    hotw_suffix_pairs: tuple[tuple[str, str], ...] = ()
    from_nothing_keystones: tuple[str, ...] = ()
    controlled_metamorphosis_rings: tuple[str, ...] = ()
    megalomaniac_notable_tuples: tuple[tuple[str, ...], ...] = ()
    flesh_crucible_specs: tuple[
        tuple[str, Literal["less_damage", "less_defences", "less_life", "less_mana", "less_ms", "less_spirit"]], ...
    ] = ()
    meta_skills: frozenset[str] = je.DEFAULT_META_SKILLS
    meta_keystones: frozenset[str] = je.DEFAULT_META_KEYSTONES
    build_dump_stats: frozenset[str] = frozenset()
    meta_notables: frozenset[str] = je.DEFAULT_META_NOTABLES
    good_notables: frozenset[str] = frozenset()


def _build_realistic_standard_rare(
    base_type: Literal["Emerald", "Ruby", "Sapphire"],
    socket_nid: str,
    prefix_keys: Sequence[str],
    suffix_keys: Sequence[str],
    tier: str,
) -> je.StandardRareJewel | None:
    """Construct a PoE2DB-legal Standard Rare jewel with tier-capped ideal mods, legal affix split, and roll caps."""
    pool = je.load_standard_rare_jewel_pool().get(base_type, {})
    tier_l = tier.strip().lower()
    # Publishing policy: <= 2 ideal mods in Early, <= 3 in Mid/Late/Chase (max 2P/2S)
    max_mods = rp.EARLY_JEWEL_MAX_MODS if tier_l == "early" else 3
    if tier_l == "early":
        p_lim, s_lim = 1, 1
    else:
        p_lim = 2 if tier_l in ("late", "chase") else 1
        s_lim = 1 if p_lim == 2 else 2

    def _resolve_valid(keys: Sequence[str], expected_affix: Literal["prefix", "suffix"]) -> list[je.RareJewelMod]:
        resolved: list[je.RareJewelMod] = []
        seen_fams: set[str] = set()
        for key in keys:
            spec = pool.get(je.canonical_rare_jewel_stat_key(key))
            if spec is None or spec.affix_type != expected_affix or spec.mod_family in seen_fams:
                continue
            seen_fams.add(spec.mod_family)
            val = realistic_roll_value(spec.min_val, spec.max_val, tier)
            rq = je.compute_rare_mod_roll_quality(base_type, key, val)
            resolved.append(je.RareJewelMod(key, val, expected_affix, roll_quality=rq))
        return resolved

    valid_p = _resolve_valid(prefix_keys, "prefix")
    valid_s = _resolve_valid(suffix_keys, "suffix")

    chosen_p = valid_p[: min(2, p_lim)]
    chosen_s = valid_s[: min(2, s_lim)]
    # Backfill asymmetric prefix/suffix pools up to max_mods while preserving the strict 2P/2S PoE2 cap.
    rem_p = valid_p[len(chosen_p) :]
    rem_s = valid_s[len(chosen_s) :]
    while len(chosen_p) + len(chosen_s) < max_mods:
        if len(chosen_p) < 2 and rem_p:
            chosen_p.append(rem_p.pop(0))
        elif len(chosen_s) < 2 and rem_s:
            chosen_s.append(rem_s.pop(0))
        else:
            break

    mods = [*chosen_p, *chosen_s]
    if not mods:
        return None
    jw = je.StandardRareJewel(base_type=base_type, socket_nid=socket_nid, mods=tuple(mods))
    return je.recompute_standard_rare_jewel(jw)


def generate_jewel_candidates(
    tier: str,
    sockets: Sequence[str | int],
    profile_specs: JewelProfileSpec,
    *,
    enforce_roll_policy: bool = True,
    geom: je.PassiveTreeGeometry | None = None,
    base_nodes: Sequence[str | int] = (),
    amulet_anoint: str | None = None,
    market_evidence: je.JewelMarketEvidence | None = None,
) -> dict[str, list[je.Jewel]]:
    """Generate realistic, PoE2DB-legal, tier-compliant jewel candidates per socket across configured families.

    When ``enforce_roll_policy=True`` (default), every emitted candidate is filtered through BOTH
    ``core.jewel_engine.is_jewel_legal_for_tier`` AND ``core.roll_policy.validate_jewel_roll_realism``:
      * ``PrismOfBeliefJewel``: <= +2 in Early/Mid/Late, +3 only in Chase.
      * ``TimeLostJewel``: ``of Potency`` / ``of Supremacy`` <= 20% Early–Late, <= 22% Chase.
      * ``HeartOfTheWellJewel``: tier-capped continuous rolls (e.g. Extra Ele <= 13%, Extra Chaos <= 11%/10%).
      * ``StandardRareJewel``: <= 3 ideal mods, legal prefix/suffix split, tier roll caps, recomputed roll_quality.
    """
    t = tier.strip().lower()
    if t not in rp.TIERS:
        raise KeyError(f"Unknown tier {tier!r}; expected one of {rp.TIERS}")
    g = geom if geom is not None else je.get_default_geometry()
    base_set = {str(n) for n in base_nodes}
    anoint_nid: str | None = None
    if amulet_anoint:
        try:
            anoint_nid = g.resolve_anointable_notable_nid(amulet_anoint)
        except (KeyError, ValueError):
            anoint_nid = None

    out: dict[str, list[je.Jewel]] = {}

    for raw_sid in sockets:
        sid = str(raw_sid)
        cands: list[je.Jewel] = []

        def _maybe_add(jw: je.Jewel, dest: list[je.Jewel] = cands) -> None:
            if not je.is_jewel_legal_for_tier(
                jw,
                t,
                geom=g,
                meta_skills=profile_specs.meta_skills,
                meta_keystones=profile_specs.meta_keystones,
                build_dump_stats=profile_specs.build_dump_stats,
                meta_notables=profile_specs.meta_notables,
                good_notables=profile_specs.good_notables,
                market_evidence=market_evidence,
            ):
                return
            if enforce_roll_policy and rp.validate_jewel_roll_realism(jw, t):
                return
            dest.append(jw)

        # 1. Standard Rare Jewels (<=3 ideal mods, legal affix split, tier roll caps)
        for bt in profile_specs.rare_base_types:
            jw_rare = _build_realistic_standard_rare(
                bt, sid, profile_specs.rare_prefix_keys, profile_specs.rare_suffix_keys, t
            )
            if jw_rare is not None:
                _maybe_add(jw_rare)

        # 2. Prism of Belief (+1..+2 Early–Late, +3 Chase-only)
        max_prism_lv = rp.PRISM_OF_BELIEF_MAX_LEVEL[t] if enforce_roll_policy else 3
        for sk in profile_specs.prism_skills:
            for lv in range(1, max_prism_lv + 1):
                _maybe_add(je.PrismOfBeliefJewel(skill_name=sk, level_bonus=lv, socket_nid=sid))

        # 3. Time-Lost Jewels (<=20% Early–Late, <=22% Chase)
        tl_lo, tl_hi = je.TIME_LOST_EFFECT_ROLL_RANGE
        tl_eff = realistic_roll_value(
            tl_lo,
            tl_hi,
            t,
            abs_cap=rp.TIME_LOST_EFFECT_CAP[t] if enforce_roll_policy else None,
        )
        for tl_base in profile_specs.time_lost_bases:
            for r_tier in profile_specs.time_lost_radius_tiers:
                _maybe_add(
                    je.TimeLostJewel(
                        base_type=tl_base,
                        socket_nid=sid,
                        radius_tier=r_tier,
                        small_effect_pct=tl_eff,
                        notable_effect_pct=tl_eff,
                    )
                )
                for gr in profile_specs.time_lost_grants:
                    spec = je.resolve_time_lost_grant_spec(gr, base_type=tl_base, is_desecrated=False)
                    if spec is None:
                        continue
                    capped_val = realistic_roll_value(spec.min_val, spec.max_val, t)
                    capped_gr = je.TimeLostGrant(
                        stat_key=gr.stat_key,
                        value=capped_val,
                        affix_type=gr.affix_type,
                        target=gr.target,
                        name=gr.name,
                        mod_family=gr.mod_family,
                        description_match=gr.description_match,
                    )
                    s_grants = (capped_gr,) if capped_gr.target == "small" else ()
                    n_grants = (capped_gr,) if capped_gr.target == "notable" else ()
                    _maybe_add(
                        je.TimeLostJewel(
                            base_type=tl_base,
                            socket_nid=sid,
                            radius_tier=r_tier,
                            small_effect_pct=tl_eff if capped_gr.affix_type == "prefix" else 0.0,
                            notable_effect_pct=tl_eff,
                            small_grants=s_grants,
                            notable_grants=n_grants,
                        )
                    )

        # 4. Against the Darkness (Small radius, 2 active mods)
        for m1, m2 in profile_specs.against_the_darkness_mod_pairs:
            sp1 = je.AGAINST_THE_DARKNESS_MODS.get(m1)
            sp2 = je.AGAINST_THE_DARKNESS_MODS.get(m2)
            if sp1 is None or sp2 is None:
                continue
            v1 = realistic_roll_value(sp1.min_val, sp1.max_val, t)
            v2 = realistic_roll_value(sp2.min_val, sp2.max_val, t)
            # Avoid all-max on two-value discrete rolls (roll_policy rejects all-max multi-roll items)
            if v1 >= sp1.max_val - 1e-9 and v2 >= sp2.max_val - 1e-9 and sp2.max_val > sp2.min_val:
                v2 = max(sp2.min_val, sp2.max_val - 1.0)
            _maybe_add(
                je.AgainstTheDarknessJewel(
                    socket_nid=sid,
                    mods=(je.AgainstTheDarknessModRoll(m1, v1), je.AgainstTheDarknessModRoll(m2, v2)),
                )
            )

        # 5. Heart of the Well (2P + 2S with tier-capped continuous rolls)
        for p1, p2 in profile_specs.hotw_prefix_pairs:
            sp_p1 = je.HEART_OF_THE_WELL_PREFIXES.get(p1)
            sp_p2 = je.HEART_OF_THE_WELL_PREFIXES.get(p2)
            if sp_p1 is None or sp_p2 is None:
                continue
            vp1 = realistic_roll_value(sp_p1.min_val, sp_p1.max_val, t)
            vp2 = realistic_roll_value(sp_p2.min_val, sp_p2.max_val, t)
            for s1, s2 in profile_specs.hotw_suffix_pairs:
                sp_s1 = je.HEART_OF_THE_WELL_SUFFIXES.get(s1)
                sp_s2 = je.HEART_OF_THE_WELL_SUFFIXES.get(s2)
                if sp_s1 is None or sp_s2 is None:
                    continue
                vs1 = realistic_roll_value(sp_s1.min_val, sp_s1.max_val, t)
                vs2 = realistic_roll_value(sp_s2.min_val, sp_s2.max_val, t)
                _maybe_add(
                    je.HeartOfTheWellJewel(
                        socket_nid=sid,
                        prefixes=(je.HeartOfTheWellModRoll(p1, vp1), je.HeartOfTheWellModRoll(p2, vp2)),
                        suffixes=(je.HeartOfTheWellModRoll(s1, vs1), je.HeartOfTheWellModRoll(s2, vs2)),
                    )
                )

        # 6. From Nothing
        for ks in profile_specs.from_nothing_keystones:
            _maybe_add(je.FromNothingJewel(keystone_name=ks, socket_nid=sid))

        # 7. Controlled Metamorphosis (tier-capped ele res penalty)
        cm_lo, cm_hi = je.CONTROLLED_METAMORPHOSIS_ELE_RES_RANGE
        cm_pen = realistic_roll_value(cm_lo, cm_hi, t, higher_is_better=True)
        for rname in profile_specs.controlled_metamorphosis_rings:
            _maybe_add(je.ControlledMetamorphosisJewel(ring_name=rname, socket_nid=sid, all_ele_res_penalty=cm_pen))

        # 8. Megalomaniac (skip duplicates against tree or anoint)
        for not_tuple in profile_specs.megalomaniac_notable_tuples:
            skip = False
            for nm in not_tuple:
                try:
                    nnid = g.resolve_anointable_notable_nid(nm)
                except (KeyError, ValueError):
                    skip = True
                    break
                if nnid in base_set or (anoint_nid is not None and nnid == anoint_nid):
                    skip = True
                    break
            if not skip:
                _maybe_add(je.MegalomaniacJewel(notables=tuple(not_tuple), socket_nid=sid))

        # 9. Flesh Crucible (tier-capped penalty)
        for ks, ptype in profile_specs.flesh_crucible_specs:
            fc_lo, fc_hi = je.FLESH_CRUCIBLE_PENALTIES[ptype]
            pen_val = realistic_roll_value(fc_lo, fc_hi, t, higher_is_better=False)
            _maybe_add(je.FleshCrucibleJewel(keystone_name=ks, penalty_type=ptype, penalty_pct=pen_val, socket_nid=sid))

        out[sid] = cands

    return out


@dataclass(frozen=True)
class JewelLoadoutOptResult:
    """Winning deterministic jewel loadout from ``optimize_jewel_loadout``."""

    jewels: tuple[je.Jewel, ...]
    score: float
    total_price_div: float
    evaluated_count: int


def optimize_jewel_loadout(
    candidates_by_socket: Mapping[str | int, Sequence[je.Jewel]],
    tier: str,
    allocated_nodes: Sequence[str | int],
    eval_fn: Callable[[tuple[je.Jewel, ...]], float],
    *,
    geom: je.PassiveTreeGeometry | None = None,
    disconnected_nodes: Sequence[str | int] = (),
    amulet_anoint: str | None = None,
    profile_specs: JewelProfileSpec | None = None,
    proxy_score_fn: Callable[[je.Jewel], float] | None = None,
    top_k_per_socket: int | None = None,
    enforce_roll_policy: bool = True,
    allow_empty_sockets: bool = False,
    market_evidence: je.JewelMarketEvidence | None = None,
) -> JewelLoadoutOptResult:
    """Deterministic combinatorial search over per-socket jewel candidates with full legality & roll-policy gating.

    Enforces ``unique_limit == 1`` across sockets, PoE2DB tier total price caps, disconnected-node legality (even
    when zero jewels are equipped), Anoint/Megalomaniac/tree notable deduplication (regardless of
    ``enforce_roll_policy``), and (when ``enforce_roll_policy=True``) ``core.roll_policy``.
    """
    t = tier.strip().lower()
    g = geom if geom is not None else je.get_default_geometry()
    norm_cands: dict[str, list[je.Jewel]] = {str(k): list(v) for k, v in candidates_by_socket.items()}
    sockets = _sort_nids(norm_cands.keys())

    ps = profile_specs or JewelProfileSpec()
    alloc_list = [str(n) for n in allocated_nodes]
    disc_list = [str(n) for n in disconnected_nodes]

    # Build per-socket candidate lists, handling empty sockets & top_k_per_socket (with or without proxy_score_fn)
    per_socket_lists: list[list[je.Jewel]] = []
    for sid in sockets:
        cands = norm_cands[sid]
        if not cands:
            if allow_empty_sockets:
                continue
            raise ValueError(f"Socket {sid!r} has an empty jewel candidate list (set allow_empty_sockets=True to skip)")
        if proxy_score_fn is not None:
            cands = sorted(cands, key=lambda jw: (-round(float(proxy_score_fn(jw)), 9), jw.family))
        if top_k_per_socket is not None and len(cands) > top_k_per_socket:
            cands = cands[:top_k_per_socket]
        per_socket_lists.append(cands)

    def _check_anoint_and_mega_dedup(combo: Sequence[je.Jewel]) -> bool:
        """Preserve Anoint / Megalomaniac / tree notable dedup even when enforce_roll_policy=False."""
        tree_nots = _V._allocated_notables(alloc_list, g)
        anoint_res = _V._resolve_notable(amulet_anoint, g) if amulet_anoint else None
        if anoint_res is not None and any(_V._notables_conflict(anoint_res, tn) for tn in tree_nots):
            return False
        mega_nots: list[_V._ResolvedNotable] = []
        for jw in combo:
            if isinstance(jw, je.MegalomaniacJewel):
                for entry in jw.notables:
                    res = _V._resolve_notable(entry, g)
                    if any(_V._notables_conflict(res, prev) for prev in mega_nots):
                        return False
                    if any(_V._notables_conflict(res, tn) for tn in tree_nots):
                        return False
                    if anoint_res is not None and _V._notables_conflict(res, anoint_res):
                        return False
                    mega_nots.append(res)
        return True

    def _is_combo_legal(combo: tuple[je.Jewel, ...]) -> bool:
        if enforce_roll_policy:
            pub_errs = _V.validate_jewel_loadout_publication(
                combo,
                t,
                alloc_list,
                geom=g,
                disconnected_nodes=disc_list,
                anoint_notable=amulet_anoint,
                meta_skills=ps.meta_skills,
                meta_keystones=ps.meta_keystones,
                build_dump_stats=ps.build_dump_stats,
                meta_notables=ps.meta_notables,
                good_notables=ps.good_notables,
                market_evidence=market_evidence,
            )
            return not pub_errs
        val_rep = je.validate_jewel_loadout(
            combo,
            t,
            alloc_list,
            g,
            disconnected_nodes=disc_list,
            meta_skills=ps.meta_skills,
            meta_keystones=ps.meta_keystones,
            build_dump_stats=ps.build_dump_stats,
            meta_notables=ps.meta_notables,
            good_notables=ps.good_notables,
            market_evidence=market_evidence,
        )
        return val_rep.valid and _check_anoint_and_mega_dedup(combo)

    # Never bypass legality validation for empty loadouts (e.g. illegal disconnected_nodes or duplicate Anoint)
    combos_iter: Iterable[tuple[je.Jewel, ...]] = itertools.product(*per_socket_lists) if per_socket_lists else [()]

    best_jewels: tuple[je.Jewel, ...] | None = None
    best_score = -1e18
    best_price = 0.0
    evaluated = 0

    for combo in combos_iter:
        # Fast Limit: 1 unique family filter before running full validator
        seen_uniques: set[str] = set()
        dup_unique = False
        for jw in combo:
            if jw.unique_limit == 1:
                if jw.family in seen_uniques:
                    dup_unique = True
                    break
                seen_uniques.add(jw.family)
        if dup_unique:
            continue

        if not _is_combo_legal(combo):
            continue

        evaluated += 1
        sc = float(eval_fn(combo))
        if best_jewels is None or sc > best_score + 1e-12:
            best_score = sc
            best_jewels = combo
            best_price = sum(
                je.estimate_jewel_price_div(
                    jw,
                    geom=g,
                    meta_skills=ps.meta_skills,
                    meta_keystones=ps.meta_keystones,
                    build_dump_stats=ps.build_dump_stats,
                    meta_notables=ps.meta_notables,
                    good_notables=ps.good_notables,
                )
                for jw in combo
            )

    if best_jewels is None:
        raise ValueError(f"No legal jewel loadout found for tier {tier!r} across sockets {sockets}")

    return JewelLoadoutOptResult(
        jewels=best_jewels,
        score=best_score,
        total_price_div=best_price,
        evaluated_count=evaluated,
    )


def branch_paths(
    sources: set[str],
    adj: Mapping[str, Iterable[str]],
    targets: Iterable[str],
    *,
    avoid: Iterable[str] = (),
    max_hops: int = 6,
) -> dict[str, set[str]]:
    """Return deterministic shortest extensions before choosing how to pay for them."""
    blocked = set(avoid)
    _, parent = _multi_source_shortest_paths(sources, adj, max_hops=max_hops)
    paths = {}
    for target in _sort_nids(set(targets) - sources):
        if target not in parent:
            continue
        path = _extract_new_nodes(parent, sources, target)
        if path and blocked.isdisjoint(path):
            paths[target] = set(path)
    return paths


def branch_exchange_candidates(
    nodes: Iterable[str],
    root: str,
    adj: Mapping[str, Iterable[str]],
    targets: Iterable[str],
    marginal_value: Mapping[str, float],
    *,
    protected: Iterable[str] = (),
    avoid: Iterable[str] = (),
    max_hops: int = 6,
    width: int = 12,
) -> Iterable[tuple[str, set[str]]]:
    """Pay for a whole new route with several independent leaf cuts.

    A single twig of the required size need not exist. Rank the cuts by
    measured loss on the current loadout, then let the caller simulate each
    budget-neutral exchange with its own gear, sockets and weapon sets.
    """
    current = set(nodes)
    sources = current | {root}
    locked = set(protected) | {root}
    occupied = {i: set(adj.get(i, ())) & sources for i in sources}
    paths = branch_paths(sources, adj, targets, avoid=avoid, max_hops=max_hops)
    # Temporary stubs are allowed only within the search, never in a published stage.
    cuts = [frozenset()]
    for size in range(1, max(map(len, paths.values()), default=0) + 1):
        options = {cut | {i} for cut in cuts for i in current - locked - cut if len(occupied[i] - cut) == 1}
        if not options:
            break
        cuts = sorted(options, key=lambda c: (sum(marginal_value[i] for i in sorted(c)), sorted(c)))[:width]
        for target, path in paths.items():
            if len(path) != size:
                continue
            for cut in cuts:
                candidate = (current - cut) | path
                if prog.verify_connected(candidate, root, adj):
                    yield target, candidate


@dataclass(frozen=True)
class SubtreeSearch:
    """Count all admissible subtrees and retain the best additive proposals."""

    count: int
    candidates: tuple[frozenset[str], ...]


def ranked_subtrees(
    root: str,
    parent: Mapping[str, str],
    budget: int,
    weights: Mapping[str, float],
    *,
    attributes: Iterable[str],
    targets: Iterable[str],
    required: Iterable[str] = (),
    limit: int | None = 32,
) -> SubtreeSearch:
    """Solve a rooted tree knapsack, excluding the free start from the budget.

    Every chosen node needs its parent. Each attribute needs a target below
    it. Keep separate states for subtrees with and without targets, since a
    cheaper unfinished branch cannot replace a finished one. Counts cover
    every valid combination in this routing, including discarded low scores.
    With limit=None enumerate all combinations for full simulation.
    """
    import heapq

    if budget < 0 or (limit is not None and limit < 1):
        raise ValueError("Invalid point budget or result limit")
    if root in parent or set(parent.values()) - set(parent) - {root}:
        raise ValueError("Expected one rooted tree")
    required = set(required) - {root}
    if required - set(parent):
        return SubtreeSearch(0, ())
    attrs, goals = set(attributes), set(targets)
    children = {i: [] for i in [root, *parent]}
    order = [root]
    for i in sorted(parent):
        children[parent[i]].append(i)
    for i in order:
        order.extend(children[i])
    if len(order) != len(parent) + 1:
        raise ValueError("Cycle in parent map")
    bits = {i: 1 << j for j, i in enumerate(order[1:])}
    # Integer masks avoid copying large node sets during convolutions.
    tables = {}
    compulsory = set(required)
    for i in reversed(order):
        rows = {(int(i != root), i in goals): (1, [(weights.get(i, 0.0), bits.get(i, 0))])}
        for child in children[i]:
            if child in compulsory:
                compulsory.add(i)
            merged = {}
            child_rows = tables.pop(child)
            for (a, left_goal), (n, left) in rows.items():
                for (b, right_goal), (m, right) in child_rows.items():
                    if a + b > budget:
                        continue
                    key = (a + b, left_goal or right_goal)
                    cnt, best = merged.get(key, (0, []))
                    pairs = ((x + y, u | v) for x, u in left for y, v in right)
                    ranked = itertools.chain(best, pairs)
                    best = sorted(ranked, reverse=True) if limit is None else heapq.nlargest(limit, ranked)
                    merged[key] = (cnt + n * m, best)
            rows = merged
        if i in attrs:
            rows = {k: v for k, v in rows.items() if k[1]}
        if i != root and i not in compulsory:
            rows[0, False] = (1, [(0.0, 0)])
        tables[i] = rows
    matches = [row for (size, _), row in tables[root].items() if size == budget]
    top = sorted((item for _, entries in matches for item in entries), reverse=True)[:limit]
    return SubtreeSearch(
        sum(cnt for cnt, _ in matches),
        tuple(frozenset(i for i, bit in bits.items() if mask & bit) for _, mask in top),
    )


def connected_allocations(
    root: str,
    adj: Mapping[str, Iterable[str]],
    current: Iterable[str],
    domain: Iterable[str],
    *,
    required: Iterable[str] = (),
    max_changes: int | None = None,
) -> Iterable[frozenset[str]]:
    """Enumerate connected allocations without picking a preferred parent.

    Include/exclude each frontier vertex once. Exclusions persist even if
    another edge reaches the vertex. The optional radius counts replacements,
    not edges. Without it, every connected allocation in the domain is visited.
    """
    base = frozenset(current) - {root}
    allowed = frozenset(domain) - {root}
    locked = frozenset(required) - {root}
    budget = len(base)
    limit = budget if max_changes is None else max_changes
    if limit < 0:
        raise ValueError("Negative exchange radius")
    if not locked <= allowed or budget > len(allowed):
        return
    neighbors = {i: allowed.intersection(adj.get(i, ())) for i in allowed | {root}}
    # Prioritize incumbent points. Once the maximum number of exclusions
    # has been reached, every remaining incumbent point becomes compulsory.
    stack = [(frozenset(), neighbors[root], allowed, 0, len(base - allowed))]
    while stack:
        taken, frontier, remaining, added, removed = stack.pop()
        if removed > limit or added > limit or len(taken) + len(remaining) < budget:
            continue
        if len(taken) == budget:
            if locked <= taken:
                yield taken
            continue
        if added == limit:
            frontier &= base
        if not frontier:
            continue
        i = min(frontier & base or frontier)
        rest = remaining - {i}
        new_front = frontier - {i}
        if i not in locked and (i not in base or removed < limit):
            stack.append((taken, new_front, rest, added, removed + int(i in base)))
        if i in base or added < limit:
            stack.append((taken | {i}, new_front | (neighbors[i] & rest), rest, added + int(i not in base), removed))


def region_exchanges(
    root: str,
    adj: Mapping[str, Iterable[str]],
    current: Iterable[str],
    region: Iterable[str],
) -> Iterable[frozenset[str]]:
    """Rebuild a whole region while keeping its point count and the rest of the tree.

    Collapse each connected piece outside the region to its boundary vertices.
    Paths can enter the region more than once, including via a different exit
    from the one used in the incumbent. The caller checks travel and weapon sets.
    """
    base = frozenset(current) - {root}
    pool = frozenset(region) - {root}
    fixed = base - pool
    boundary = {root}
    for node in pool:
        boundary.update(fixed.intersection(adj[node]))
    small = {n: set(adj[n]).intersection(pool | boundary) for n in pool | boundary}
    unseen = set(fixed) | {root}
    while unseen:
        queue = [unseen.pop()]
        for n in queue:
            for nb in adj[n]:
                if nb in unseen:
                    unseen.remove(nb)
                    queue.append(nb)
        ends = boundary.intersection(queue)
        if not ends:
            return
        for n in ends:
            small[n].update(ends - {n})
    for nodes in connected_allocations(root, small, (base & pool) | boundary, pool | boundary, required=boundary):
        yield nodes | fixed


def recombine_exchanges(
    layers: Sequence[Sequence[frozenset[str]]],
    scores: Sequence[Sequence[float]],
    masks: dict[tuple[int, frozenset[str]], int],
    valid: Callable[[int, frozenset[str]], bool],
    *,
    per_stage: int,
    seed: int = 415630,
) -> list[tuple[int, frozenset[str]]]:
    """Sample 2–7 disjoint one-point exchanges. Always re-simulate the result.

    Each layer must start with its incumbent. Masks encode a passive together
    with its attribute and weapon set. Disjoint swaps on a fixed loadout can
    therefore be composed by XOR, but combat scores cannot be added.
    """
    rng = random.Random(seed)
    proposals = []
    for stage, (layer, values) in enumerate(zip(layers, scores, strict=True), 1):
        base = layer[0]
        prev = layers[stage - 2][0] if stage > 1 else frozenset()
        following = layers[stage][0] if stage < len(layers) else frozenset()
        ranked = sorted(zip(values, layer, strict=True), key=lambda pair: -pair[0])
        swaps = [
            (nodes - base, base - nodes, masks[stage, nodes] ^ masks[stage, base])
            for _, nodes in ranked
            if len(nodes - base) == len(base - nodes) == 1
        ]
        # Mix proposals compatible with adjacent campaign incumbents with
        # ones that only work if several stages change simultaneously.
        nested = [x for x in swaps if (stage > 6 or x[1].isdisjoint(prev)) and (stage >= 6 or x[0] <= following)]
        seen = set(layer)
        start = len(proposals)
        for attempt in range(9000):
            if len(proposals) - start >= per_stage:
                break
            pool = nested if attempt % 3 == 1 else swaps
            if len(pool) < 2:
                continue
            width = min(len(pool), (30, 60, 120, 5000)[attempt % 4])
            count = 2 + attempt % 6
            removed, added = set(), set()
            mask = masks[stage, base]
            for add, drop, delta in rng.sample(pool[:width], min(width, 20)):
                if drop.isdisjoint(removed) and add.isdisjoint(added):
                    removed.update(drop)
                    added.update(add)
                    mask ^= delta
                    if len(removed) == count:
                        break
            if len(removed) != count:
                continue
            nodes = (base - removed) | added
            if nodes in seen:
                continue
            seen.add(nodes)
            if valid(stage, nodes):
                masks[stage, nodes] = mask
                proposals.append((stage, nodes))
    return proposals


@dataclass(frozen=True)
class RankedPath:
    indices: tuple[int, ...]
    score: float
    feasible_paths: int


def best_progression(
    scores: Sequence[Sequence[float]],
    compatible: Callable[[int, int, int], bool],
) -> RankedPath:
    """Maximize total score over all feasible stage combinations.

    Input layers contain only qualified candidates. Compatibility receives
    the destination layer (zero based) and the two adjacent candidate indices.
    This is exact when transition rules depend only on those two candidates.
    Ties prefer the earliest candidates, allowing callers to prefer incumbents.
    """
    if not scores or any(not layer for layer in scores):
        raise ValueError("Each stage needs a qualified candidate")
    paths = {i: RankedPath((i,), score, 1) for i, score in enumerate(scores[0])}
    for layer, values in enumerate(scores[1:], 1):
        nxt = {}
        for j, value in enumerate(values):
            prev = [path for i, path in paths.items() if compatible(layer, i, j)]
            if prev:
                best = min(prev, key=lambda path: (-path.score, path.indices))
                nxt[j] = RankedPath(best.indices + (j,), best.score + value, sum(path.feasible_paths for path in prev))
        if not nxt:
            raise ValueError(f"No feasible progression through stage {layer + 1}")
        paths = nxt
    best = min(paths.values(), key=lambda path: (-path.score, path.indices))
    return RankedPath(best.indices, best.score, sum(path.feasible_paths for path in paths.values()))


def retime_campaign(
    root: str,
    adj: Mapping[str, Iterable[str]],
    stages: Sequence[Iterable[str]],
    sockets: Iterable[str],
    clean: Callable[[frozenset[str]], bool],
    evaluate: Callable[[int, list[list[str]]], Iterable[float | None]],
    *,
    structural_limit: int = 60000,
    simulation_limit: int = 9000,
) -> tuple[list[list[str]], list[dict]]:
    """Retake whole branches earlier or later without changing the final tree.

    Enumerate each act between the adjacent incumbent allocations, preserving
    socket timing. Solve compatible subsets jointly, then recenter on strict
    improvements. Callers must replay the resulting travel and weapon plans.
    """
    current = list(map(frozenset, stages))
    if len(current) < 2 or any(not a <= b for a, b in itertools.pairwise(current)):
        raise ValueError("Expected a nested campaign")
    fixed = set(sockets)
    history = []
    cache = {}
    while True:
        layers, scores, stats = [], [], []
        for i, base in enumerate(current[:-1]):
            prev = current[i - 1] if i else frozenset()
            domain = current[i + 1] - (fixed - base)
            options = []
            count = 0
            complete = True
            for nodes in connected_allocations(root, adj, base, domain, required=prev | (fixed & base)):
                if count >= structural_limit or len(options) >= simulation_limit:
                    complete = False
                    break
                count += 1
                if clean(nodes):
                    options.append(nodes)
            pending = [n for n in options if (i, n) not in cache]
            if pending:
                results = evaluate(i + 1, [_sort_nids(n) for n in pending])
                cache.update(((i, n), score) for n, score in zip(pending, results, strict=True))
            passed = [n for n in options if cache[i, n] is not None]
            if not passed or passed[0] != base:
                raise ValueError(f"Incumbent Act {i + 1} failed campaign replay")
            layers.append(passed)
            scores.append([cache[i, n] for n in passed])
            stats.append({"structural": count, "complete": complete, "simulated": len(pending), "passed": len(passed)})
        path = best_progression(scores, lambda k, a, b, layers=layers: layers[k - 1][a] <= layers[k][b])
        chosen = [layer[j] for layer, j in zip(layers, path.indices, strict=True)] + [current[-1]]
        for i, j in enumerate(path.indices):
            stats[i].update(
                selected=scores[i][j],
                best=max(scores[i]),
                before=scores[i][0],
                removed=sorted(current[i] - chosen[i]),
                added=sorted(chosen[i] - current[i]),
            )
        history.append({"stages": stats, "feasible_paths": path.feasible_paths, "score": path.score})
        if chosen == current:
            return [_sort_nids(n) for n in current], history
        current = chosen


def rare_jewel_options(
    tier: str, socket: str, *, max_price: float, allowed: Iterable[str] | None = None
) -> Iterable[je.StandardRareJewel]:
    """Enumerate distinct publishable stat combinations at the stage's normal rolls."""
    seen = set()
    for base, pool in je.load_standard_rare_jewel_pool().items():
        mods = []
        for key, spec in pool.items():
            if allowed is not None and key not in allowed:
                continue
            value = realistic_roll_value(spec.min_val, spec.max_val, "early" if tier.startswith("act") else tier)
            quality = je.compute_rare_mod_roll_quality(base, key, value)
            mods.append(je.RareJewelMod(key, value, spec.affix_type, quality))
        limit = 1 if tier.startswith("act") else 2 if tier == "early" else 3
        for count in range(1, limit + 1):
            for choice in itertools.combinations(mods, count):
                signature = tuple(sorted((mod.stat_key, mod.value) for mod in choice))
                if signature in seen:
                    continue
                jewel = je.StandardRareJewel(base, socket, choice)
                if rp.validate_jewel_roll_realism(jewel, tier) or je.estimate_jewel_price_div(jewel) > max_price + 1e-8:
                    continue
                seen.add(signature)
                yield jewel


def compete_megalomaniac(
    current: je.MegalomaniacJewel,
    blocked: Iterable[str],
    evaluate: Callable[[list[je.MegalomaniacJewel]], Iterable[float | None]],
    price: Callable[[je.MegalomaniacJewel], float],
    max_price: float,
    *,
    market_evidence: je.JewelMarketEvidence | None = None,
) -> tuple[list[je.MegalomaniacJewel], int]:
    """Rank individual substitutions, then compete affordable combinations from that shortlist.

    Exact-notable-combination Megalomaniacs are unobtainable without verified market evidence
    (``core.jewel_engine.validate_jewel_obtainability``). Only combinations with verified
    market evidence that fit the budget can be returned; when no evidence exists, returns ``([], 0)``.
    """
    evidence = je.VERIFIED_JEWEL_MARKET_EVIDENCE if market_evidence is None else market_evidence
    if not evidence:
        return [], 0
    geom = je.get_default_geometry()
    base = tuple(geom.resolve_anointable_notable_nid(n) for n in current.notables)
    names = {n: node["name"] for n, node in geom.anointable_notables.items()}
    excluded = {names[n] for n in blocked if n in names}
    allowed = []
    for nid in sorted(names, key=_nid_sort_key):
        if names[nid] in excluded:
            continue
        try:
            if geom.resolve_anointable_notable_nid(names[nid]) == nid:
                allowed.append(nid)
        except ValueError:
            continue

    seen = set()
    ranked = []

    def probe(groups, *, screen):
        candidates = []
        for group in groups:
            ids = tuple(sorted(group, key=_nid_sort_key))
            if len(ids) != len(base) or ids in seen:
                continue
            seen.add(ids)
            jewel = je.MegalomaniacJewel(tuple(names[n] for n in ids), current.socket_nid, current.corrupt_implicit)
            if not je.is_jewel_obtainable(jewel, geom=geom, market_evidence=evidence):
                continue
            if screen or price(jewel) <= max_price + 1e-8:
                candidates.append(jewel)
        for jewel, score in zip(candidates, evaluate(candidates), strict=True):
            if score is not None:
                ranked.append((score, jewel))
        ranked.sort(key=lambda pair: -pair[0])
        return len(candidates)

    checked = probe(((set(base) - {old}) | {n} for n in allowed for old in base), screen=True)
    shortlist = list(dict.fromkeys(geom.resolve_anointable_notable_nid(name) for _, j in ranked for name in j.notables))
    width = 80 if len(base) == 2 else 24
    checked += probe(itertools.combinations(shortlist[:width], len(base)), screen=False)
    return [j for _, j in ranked if price(j) <= max_price + 1e-8], checked


# ===========================================================================
# 7. Multi-node Attribute-bridge compression & open-bridge bloat audit
# ===========================================================================


@dataclass(frozen=True)
class AttributeBridgeCandidate:
    """Candidate multi-node internal Attribute bridge replacement."""

    drop_nodes: tuple[str, ...]
    add_nodes: tuple[str, ...]
    points_saved: int
    attr_saved: int


def find_attribute_bridge_replacements(
    nodes: Iterable[str | int],
    start_nid: str | int | Iterable[str | int],
    adj: Mapping[str, Iterable[str]],
    attribute_nodes: Iterable[str | int],
    *,
    max_k: int = 4,
    protected: Iterable[str | int] = (),
    forbidden: Iterable[str | int] = (),
    dual_sets: tuple[Iterable[str | int], Iterable[str | int]] | None = None,
    strictly_shorter_only: bool = False,
) -> list[AttributeBridgeCandidate]:
    """Enumerate connected ``1..max_k``-node Attribute bridge cuts with strictly shorter or higher-stat bridges.

    For every connected cluster ``C`` of ``1..max_k`` allocated Attribute nodes (not in ``protected``):
      * If removing ``C`` keeps the graph connected (1 component), ``C`` is a redundant cycle cluster (``add_nodes=()``).
      * If removing ``C`` splits the graph into 2 components ``(C0, C1)``, finds the minimum-cost reconnecting bridge
        ``B`` (disjoint from ``C`` and ``forbidden``) minimizing ``(len(B), attr_count(B))`` with ``len(B) <= len(C)``.
      * Accepts ``B`` when ``len(B) < len(C)`` (strictly saves passive points) or—unless ``strictly_shorter_only``—
        when ``len(B) == len(C)`` and ``attr_count(B) < len(C)`` (replaces pure Attribute travel with real stats).
      * When ``dual_sets=(ws1, ws2)`` is given, verifies that replacing ``C`` with ``B`` keeps BOTH weapon-set trees
        100% connected to ``start_nid``.
    """
    roots = _norm_roots(start_nid)
    attr_set = {str(a) for a in attribute_nodes}
    prot = {str(p) for p in protected} | roots
    forb = {str(f) for f in forbidden}
    alloc = {str(n) for n in nodes} - roots
    # Restrict to the connected component reachable from roots (ignores disconnected jewel-radius picks).
    conn = prog.connected_component(alloc, roots, adj) - roots
    V = conn | roots
    attr_in = _sort_nids(n for n in conn if n in attr_set and n not in prot)
    if not attr_in:
        return []

    attr_in_set = set(attr_in)
    clusters: set[frozenset[str]] = {frozenset((a,)) for a in attr_in}
    frontier: list[frozenset[str]] = list(clusters)
    for _ in range(2, max(1, int(max_k)) + 1):
        nxt: set[frozenset[str]] = set()
        for cl in frontier:
            for u in cl:
                for nb in _neighbors(adj, u):
                    if nb in attr_in_set and nb not in cl:
                        c2 = cl | {nb}
                        if c2 not in clusters:
                            clusters.add(c2)
                            nxt.add(c2)
        if not nxt:
            break
        frontier = list(nxt)

    dual_pair: tuple[set[str], set[str]] | None = None
    if dual_sets is not None:
        w1 = {str(x) for x in dual_sets[0]} - roots
        w2 = {str(x) for x in dual_sets[1]} - roots
        dual_pair = (w1, w2)

    out: list[AttributeBridgeCandidate] = []
    seen_moves: set[tuple[tuple[str, ...], tuple[str, ...]]] = set()

    for cl in sorted(clusters, key=lambda c: (len(c), _sort_nids(c))):
        V_no = V - cl
        vis: set[str] = set()
        comps: list[set[str]] = []
        for u in _sort_nids(V_no):
            if u in vis:
                continue
            comp = {u}
            vis.add(u)
            q: deque[str] = deque([u])
            while q:
                x = q.popleft()
                for y in _neighbors(adj, x):
                    if y in V_no and y not in vis:
                        vis.add(y)
                        comp.add(y)
                        q.append(y)
            comps.append(comp)

        drop_t = tuple(_sort_nids(cl))
        if len(comps) == 1:
            if dual_pair is not None:
                w1, w2 = dual_pair
                if not (prog.verify_connected(w1 - cl, roots, adj) and prog.verify_connected(w2 - cl, roots, adj)):
                    continue
            mv = (drop_t, ())
            if mv not in seen_moves:
                seen_moves.add(mv)
                out.append(AttributeBridgeCandidate(drop_t, (), len(cl), len(cl)))
            continue
        if len(comps) != 2:
            continue

        c0, c1 = comps[0], comps[1]
        max_cost = len(cl) - 1 if strictly_shorter_only else len(cl)
        if max_cost < 0:
            continue
        pq: list[tuple[int, int, str]] = [(0, 0, u) for u in _sort_nids(c0)]
        heapq.heapify(pq)
        best_d: dict[str, tuple[int, int]] = {u: (0, 0) for u in c0}
        par: dict[str, str | None] = {u: None for u in c0}
        hit: tuple[int, int, str] | None = None
        while pq:
            cost, ac, u = heapq.heappop(pq)
            if cost > max_cost:
                break
            if (cost, ac) > best_d[u]:
                continue
            if u in c1:
                hit = (cost, ac, u)
                break
            for v in _neighbors(adj, u):
                if v in cl or v in c0:
                    continue
                if v not in c1 and v in forb:
                    continue
                nc = cost + (0 if v in c1 else 1)
                na = ac + (1 if (v not in c1 and v in attr_set) else 0)
                if nc <= max_cost:
                    prev = best_d.get(v)
                    if prev is None or (nc, na) < prev:
                        best_d[v] = (nc, na)
                        par[v] = u
                        heapq.heappush(pq, (nc, na, v))
        if hit is None:
            continue
        nc, na, u_end = hit
        if not (nc < len(cl) or (not strictly_shorter_only and nc == len(cl) and na < len(cl))):
            continue
        alt_nodes: list[str] = []
        cur_p = par[u_end]
        while cur_p is not None and cur_p not in c0:
            alt_nodes.append(cur_p)
            cur_p = par[cur_p]
        alt_t = tuple(_sort_nids(alt_nodes))
        if dual_pair is not None:
            w1, w2 = dual_pair
            add_s = set(alt_t)
            if not (
                prog.verify_connected((w1 - cl) | add_s, roots, adj)
                and prog.verify_connected((w2 - cl) | add_s, roots, adj)
            ):
                continue
        mv = (drop_t, alt_t)
        if mv not in seen_moves:
            seen_moves.add(mv)
            out.append(AttributeBridgeCandidate(drop_t, alt_t, len(cl) - nc, len(cl) - na))

    out.sort(key=lambda c: (-c.points_saved, -c.attr_saved, len(c.drop_nodes), c.drop_nodes, c.add_nodes))
    return out


def audit_open_attribute_bridges(
    nodes: Iterable[str | int],
    start_nid: str | int | Iterable[str | int],
    adj: Mapping[str, Iterable[str]],
    attribute_nodes: Iterable[str | int],
    *,
    max_k: int = 4,
    protected: Iterable[str | int] = (),
    forbidden: Iterable[str | int] = (),
    dual_sets: tuple[Iterable[str | int], Iterable[str | int]] | None = None,
) -> list[AttributeBridgeCandidate]:
    """Return every strictly-shorter open Attribute bridge (``points_saved > 0``) on ``nodes``."""
    return find_attribute_bridge_replacements(
        nodes,
        start_nid,
        adj,
        attribute_nodes,
        max_k=max_k,
        protected=protected,
        forbidden=forbidden,
        dual_sets=dual_sets,
        strictly_shorter_only=True,
    )


def compress_attribute_bridges(
    nodes: Iterable[str | int],
    budget: int,
    start_nid: str | int | Iterable[str | int],
    adj: Mapping[str, Iterable[str]],
    attribute_nodes: Iterable[str | int],
    eval_fn: Callable[[set[str]], tuple[bool, float]],
    *,
    protected: Iterable[str | int] = (),
    disconnected_allowed: Iterable[str | int] = (),
    forbidden: Iterable[str | int] = (),
    dual_sets: tuple[Iterable[str | int], Iterable[str | int]] | None = None,
    max_k: int = 4,
    max_rounds: int = 12,
) -> tuple[list[str], list[AttributeBridgeCandidate]]:
    """Iteratively compress multi-node Attribute bridges and refill freed points strictly monotonically.

    ``eval_fn(candidate_nodes)`` returns ``(is_legal, score)``. A move is accepted only when ``is_legal`` is True
    and either it strictly frees passive points (which are then greedily refilled on legal non-Attribute frontier
    nodes up to ``budget``) with ``refilled_score >= base_score``, or it swaps equal points for fewer Attribute nodes
    with ``new_score >= base_score``.
    """
    roots = _norm_roots(start_nid)
    attr_set = {str(a) for a in attribute_nodes}
    disc = {str(d) for d in disconnected_allowed}
    forb = {str(f) for f in forbidden}
    cur_all = {str(n) for n in nodes} - roots
    kept_disc = cur_all & disc
    bb = cur_all - kept_disc

    base_ok, base_sc = eval_fn(set(bb | kept_disc))
    if not base_ok:
        return _sort_nids(cur_all), []

    w1_cur = ({str(x) for x in dual_sets[0]} - roots) if dual_sets is not None else None
    w2_cur = ({str(x) for x in dual_sets[1]} - roots) if dual_sets is not None else None
    applied: list[AttributeBridgeCandidate] = []

    def _refill_to_budget(cand_bb: set[str], cur_score: float) -> tuple[set[str], float]:
        filled = set(cand_bb)
        sc_now = cur_score
        while len(filled | kept_disc) < budget:
            V_f = filled | roots
            frontier = _sort_nids(
                {
                    nb
                    for u in V_f
                    for nb in _neighbors(adj, u)
                    if nb not in V_f and nb not in kept_disc and nb not in attr_set and nb not in forb
                }
            )
            best_f: tuple[float, str] | None = None
            for v in frontier:
                ok_v, sc_v = eval_fn(filled | kept_disc | {v})
                if ok_v and (best_f is None or sc_v > best_f[0] + 1e-12):
                    best_f = (sc_v, v)
            if best_f is None:
                break
            filled.add(best_f[1])
            sc_now = best_f[0]
        return filled, sc_now

    for _ in range(max_rounds):
        ds_now = (w1_cur, w2_cur) if (w1_cur is not None and w2_cur is not None) else None
        cands = find_attribute_bridge_replacements(
            bb,
            roots,
            adj,
            attr_set,
            max_k=max_k,
            protected=protected,
            forbidden=forb | kept_disc,
            dual_sets=ds_now,
        )
        if not cands:
            break
        best_pick: tuple[tuple[float, int, int], AttributeBridgeCandidate, set[str], float] | None = None
        for cand in cands:
            drop_s = set(cand.drop_nodes)
            add_s = set(cand.add_nodes)
            nxt_bb = (bb - drop_s) | add_s
            ok_raw, sc_raw = eval_fn(nxt_bb | kept_disc)
            if cand.points_saved > 0 and dual_sets is None:
                # Even if unrefilled `nxt_bb` temporarily dips slightly, try refilling freed points first!
                ref_bb, _ref_sc = _refill_to_budget(nxt_bb, sc_raw if ok_raw else -1e18)
                ok_fin, sc_fin = eval_fn(ref_bb | kept_disc)
                if not ok_fin:
                    continue
                if sc_fin < base_sc - 1e-9:
                    continue
                rank = (round(sc_fin, 9), cand.points_saved, cand.attr_saved)
                if best_pick is None or rank > best_pick[0]:
                    best_pick = (rank, cand, ref_bb, sc_fin)
            else:
                if not ok_raw or sc_raw < base_sc - 1e-9:
                    continue
                rank = (round(sc_raw, 9), cand.points_saved, cand.attr_saved)
                if best_pick is None or rank > best_pick[0]:
                    best_pick = (rank, cand, nxt_bb, sc_raw)
        if best_pick is None:
            break
        _, chosen, new_bb, new_sc = best_pick
        bb = new_bb
        base_sc = new_sc
        if w1_cur is not None and w2_cur is not None:
            drop_s = set(chosen.drop_nodes)
            add_s = set(chosen.add_nodes)
            w1_cur = (w1_cur - drop_s) | add_s
            w2_cur = (w2_cur - drop_s) | add_s
        applied.append(chosen)

    return _sort_nids(bb | kept_disc), applied


def optimize_tree_clusters_and_stubs(
    nodes: Iterable[str | int],
    budget: int,
    start_nid: str | int | Iterable[str | int],
    adj: Mapping[str, Iterable[str]],
    raw_nodes: Mapping[str, Mapping[str, object]],
    attribute_nodes: Iterable[str | int],
    jewel_nodes: Iterable[str | int],
    eval_fn: Callable[[set[str]], tuple[bool, float]],
    *,
    node_heuristic_fn: Callable[[str], float] | None = None,
    protected: Iterable[str | int] = (),
    disconnected_allowed: Iterable[str | int] = (),
    forbidden: Iterable[str | int] = (),
    max_k: int = 3,
    max_rounds: int = 8,
) -> tuple[list[str], list[tuple[tuple[str, ...], tuple[str, ...]]]]:
    """Replace 1..max_k stray non-notable leaves with complete 1..max_k-node Notable clusters.

    1-node coordinate ascent gets stuck whenever converting 2-3 stray small-node leaves into a
    multi-node Notable cluster (e.g. ``small -> Notable``) requires stepping through a weaker
    bridge node first. This deterministic, strictly monotonic pass enumerates every unallocated
    Notable within ``max_k`` hops and tests exchanging ``k`` removable stray leaves for that
    cluster under the real simulator ``eval_fn``.
    """
    from itertools import combinations as _combs

    roots = _norm_roots(start_nid)
    attr_set = {str(a) for a in attribute_nodes}
    jwl_set = {str(j) for j in jewel_nodes}
    prot = {str(p) for p in protected} | roots | jwl_set
    disc = {str(d) for d in disconnected_allowed}
    forb = {str(f) for f in forbidden}
    cur_all = {str(n) for n in nodes} - roots
    kept_disc = cur_all & disc
    bb = cur_all - kept_disc

    base_ok, base_sc = eval_fn(set(bb | kept_disc))
    if not base_ok:
        return _sort_nids(cur_all), []

    moves: list[tuple[tuple[str, ...], tuple[str, ...]]] = []

    def _notable_paths(cur_bb: set[str]) -> list[tuple[str, ...]]:
        full = cur_bb | roots
        seen = set(full) | kept_disc | forb | jwl_set
        q: deque[list[str]] = deque()
        for u in _sort_nids(full):
            for nb in _neighbors(adj, u):
                if nb in seen:
                    continue
                nd = raw_nodes.get(nb) or {}
                if nd.get("ascendancyId") or nd.get("ascendancyName") or nd.get("isMastery") or nd.get("isKeystone"):
                    continue
                seen.add(nb)
                q.append([nb])
        out: list[tuple[str, ...]] = []
        while q:
            p = q.popleft()
            last = p[-1]
            if (raw_nodes.get(last) or {}).get("isNotable"):
                out.append(tuple(p))
            if len(p) >= max_k:
                continue
            for nb in _neighbors(adj, last):
                if nb in seen:
                    continue
                nd2 = raw_nodes.get(nb) or {}
                if (
                    nd2.get("ascendancyId")
                    or nd2.get("ascendancyName")
                    or nd2.get("isMastery")
                    or nd2.get("isKeystone")
                ):
                    continue
                seen.add(nb)
                q.append([*p, nb])
        return out

    for _ in range(max_rounds):
        full = bb | roots
        strays = [
            n
            for n in _sort_nids(bb)
            if n not in prot
            and sum(1 for nb in _neighbors(adj, n) if nb in full) <= 1
            and not (raw_nodes.get(n) or {}).get("isNotable")
            and not (raw_nodes.get(n) or {}).get("isKeystone")
        ]
        if not strays:
            break
        if node_heuristic_fn is not None:
            strays.sort(key=lambda n: (0 if n in attr_set else 1, float(node_heuristic_fn(n)), _nid_sort_key(n)))
        else:
            strays.sort(key=lambda n: (0 if n in attr_set else 1, _nid_sort_key(n)))

        n_paths = _notable_paths(bb)
        if not n_paths:
            break
        if node_heuristic_fn is not None and len(n_paths) > 24:
            n_paths.sort(key=lambda p: (-(sum(float(node_heuristic_fn(x)) for x in p) / len(p)), len(p), p))
            n_paths = n_paths[:24]

        best_move: tuple[float, tuple[str, ...], tuple[str, ...], set[str]] | None = None
        for p in n_paths:
            k = len(p)
            if k > len(strays):
                continue
            # All k-combinations for k<=2 (bounded to weakest 10 strays); weakest 6 strays for k==3
            pool_s = strays[: (10 if k <= 2 else 6)]
            for drop_t in _combs(pool_s, k):
                drop_s = set(drop_t)
                rem = bb - drop_s
                # Ensure p[0] still attaches to `rem | roots` after dropping `drop_s`
                if not any(nb in (rem | roots) for nb in _neighbors(adj, p[0])):
                    continue
                nxt = rem | set(p)
                if len(nxt | kept_disc) != budget:
                    continue
                ok_n, sc_n = eval_fn(nxt | kept_disc)
                if ok_n and sc_n > base_sc + 1e-6 and (best_move is None or sc_n > best_move[0] + 1e-9):
                    best_move = (sc_n, tuple(_sort_nids(drop_s)), p, nxt)
        if best_move is None:
            break
        new_sc, drop_k, add_k, new_bb = best_move
        bb = new_bb
        base_sc = new_sc
        moves.append((drop_k, add_k))

    return _sort_nids(bb | kept_disc), moves


def propagate_nested_stage_swap(
    cur_stages: Mapping[int, set[str]],
    start_stage: int,
    drop_nodes: set[str],
    add_nodes: set[str],
    *,
    root: str | int,
    adj: Mapping[str, Iterable[str]],
    nodes_meta: Mapping[str, Mapping[str, object]] | None = None,
    is_bloat_fn: Callable[[set[str]], bool] | None = None,
    stage_range: Sequence[int] = (1, 2, 3, 4, 5, 6),
) -> dict[int, set[str]] | None:
    """Propagate a nested 0-respec ``(drop_nodes -> add_nodes)`` swap from ``start_stage`` forward.

    If some nodes in ``add_nodes`` are already allocated in a later stage ``k``, only the newly
    pulled-in count ``n_new`` is deferred from ``drop_nodes``, preserving exact per-stage budgets,
    strict subset monotonicity ``stage[k-1] <= stage[k]``, connectivity from ``root``, and
    Attribute-node hygiene across every stage in ``stage_range``.
    """
    from sebbuild_poe2.core.progression import verify_connected
    from sebbuild_poe2.core.tree_audit import audit_attribute_node_hygiene

    ordered_stages = list(stage_range)
    tc: dict[int, set[str]] = {k: set(cur_stages[k]) for k in ordered_stages}
    drop_ord = sorted(drop_nodes, key=_nid_sort_key)
    add_ord = sorted(add_nodes, key=_nid_sort_key)
    for k in ordered_stages:
        if k < start_stage:
            continue
        already_in_k = [x for x in add_ord if x in cur_stages[k]]
        n_new = len(add_ord) - len(already_in_k)
        if n_new == 0:
            continue
        tc[k] = (tc[k] - set(drop_ord[:n_new])) | set(add_ord)

    prev_k: int | None = None
    for k in ordered_stages:
        if len(tc[k]) != len(cur_stages[k]):
            return None
        if not verify_connected(tc[k], root, adj):
            return None
        if is_bloat_fn is not None:
            if is_bloat_fn(tc[k]):
                return None
        elif (
            nodes_meta is not None and not audit_attribute_node_hygiene(tc[k], adj, nodes_meta, root=str(root)).is_clean
        ):
            return None
        if prev_k is not None and not (tc[prev_k] <= tc[k]):
            return None
        prev_k = k
    return tc


# ===========================================================================
# 9. Shared Jewel-Socket Relocation & Attribute-Snake Branch-Exchange Primitives
# ===========================================================================


def remap_jewel_loadout_sockets(
    jewel_loadout: Sequence[Mapping[str, object]] | None,
    old_base: set[str],
    new_base: set[str],
    *,
    jewel_nodes: set[str] | frozenset[str],
    has_disconnected: bool = False,
    radius_validator: Callable[[Mapping[str, object], str, str], bool] | None = None,
) -> list[dict] | None:
    """Remap occupied jewel sockets when a branch/socket exchange relocates sockets cleanly.

    Returns ``None`` if socket counts differ, a ``controlled_metamorphosis`` socket required by
    ``disconnected_nodes`` would be dropped, or ``radius_validator(jewel, old_sock, new_sock)`` rejects
    a moved radius jewel.
    """
    import copy

    jws = [copy.deepcopy(dict(jw)) if isinstance(jw, Mapping) else copy.deepcopy(jw) for jw in (jewel_loadout or ())]
    old_socks = old_base & set(jewel_nodes)
    new_socks = new_base & set(jewel_nodes)
    dropped = sorted(old_socks - new_socks, key=_nid_sort_key)
    added = sorted(new_socks - old_socks, key=_nid_sort_key)
    if not dropped and not added:
        return jws
    if len(dropped) != len(added):
        return None
    if has_disconnected:
        for jw in jws:
            if (
                isinstance(jw, dict)
                and str(jw.get("family") or "") == "controlled_metamorphosis"
                and str(jw.get("socket_nid") or "") in dropped
            ):
                return None
    mapping = dict(zip(dropped, added, strict=True))
    for jw in jws:
        if isinstance(jw, dict):
            old_sid = str(jw.get("socket_nid") or "")
            if old_sid in mapping:
                new_sid = mapping[old_sid]
                if radius_validator is not None and not radius_validator(jw, old_sid, new_sid):
                    return None
                jw["socket_nid"] = new_sid
    return jws


def peel_socket_tail(
    base: set[str],
    old_sock: str,
    *,
    root: str,
    adj: Mapping[str, Iterable[str]],
    jewel_nodes: set[str] | frozenset[str],
    attr_nodes: set[str] | frozenset[str],
    raw_nodes: Mapping[str, Mapping[str, object]],
    is_empty_node_fn: Callable[[str], bool] | None = None,
    peel_mode: Literal["travel", "branch"] = "travel",
) -> set[str]:
    """Remove ``old_sock`` and ONLY its dedicated upstream branch from ``base`` (never unrelated leaves).

    - ``peel_mode="travel"``: walk upstream from ``old_sock``, peeling newly-orphaned Attribute/empty nodes.
    - ``peel_mode="branch"``: walk upstream from ``old_sock``, peeling the entire dedicated degree-1 spur up
      to the first junction.
    """
    rest = set(base) - {old_sock}
    frontier = [nb for nb in adj.get(old_sock, ()) if nb in rest]
    while frontier:
        nxt_f: list[str] = []
        full_r = rest | {root}
        for u in frontier:
            if u not in rest or u in jewel_nodes or u == root:
                continue
            nd = raw_nodes.get(u) or {}
            if nd.get("isKeystone") or nd.get("ascendancyName") or nd.get("ascendancyId"):
                continue
            deg = sum(1 for w in adj.get(u, ()) if w in full_r)
            if deg > 1:
                continue
            is_empty = is_empty_node_fn(u) if is_empty_node_fn is not None else (not nd.get("stats"))
            if peel_mode == "branch" or u in attr_nodes or is_empty:
                rest.remove(u)
                nxt_f.extend(w for w in adj.get(u, ()) if w in rest)
        frontier = nxt_f
    return rest


def find_attr_snake_cuts(
    base: set[str],
    *,
    root: str,
    adj: Mapping[str, Iterable[str]],
    attr_nodes: set[str] | frozenset[str],
    jewel_nodes: set[str] | frozenset[str],
    raw_nodes: Mapping[str, Mapping[str, object]],
    locked_sockets: set[str] | frozenset[str] = frozenset(),
    min_tail: int = 5,
    max_tail: int = 18,
    min_attr: int = 4,
    limit: int = 6,
) -> list[tuple[set[str], list[str]]]:
    """Find heavy Attribute travel snakes (cut-bridges) containing <= 1 unlocked jewel socket.

    Returns ``[(rest_set, dropped_sockets), ...]`` sorted by ``(n_attr_dropped, len_dropped)`` descending
    so multi-node Attribute travel snakes are cut atomically.
    """
    out: list[tuple[int, int, set[str], list[str]]] = []
    seen_tails: set[frozenset[str]] = set()
    for a in sorted(base & set(attr_nodes), key=_nid_sort_key):
        rest_try = base - {a}
        seen = {root}
        stack = [root]
        while stack:
            u = stack.pop()
            for w in adj.get(u, ()):
                if w in rest_try and w not in seen:
                    seen.add(w)
                    stack.append(w)
        tail = base - seen
        if not (min_tail <= len(tail) <= max_tail):
            continue
        t_socks = sorted(tail & set(jewel_nodes), key=_nid_sort_key)
        if len(t_socks) > 1 or (set(t_socks) & set(locked_sockets)):
            continue
        if any((raw_nodes.get(x) or {}).get("isKeystone") for x in tail):
            continue
        n_attr_t = sum(1 for x in tail if x in attr_nodes)
        if n_attr_t < min_attr:
            continue
        fk = frozenset(tail)
        if fk in seen_tails:
            continue
        seen_tails.add(fk)
        out.append((n_attr_t, len(tail), base - tail, t_socks))
    out.sort(key=lambda x: (-x[0], -x[1]))
    return [(r, s) for _, _, r, s in out[:limit]]


def find_removable_branch_subtrees(
    cur_set: set[str],
    *,
    root: str,
    adj: Mapping[str, Iterable[str]],
    nodes_meta: Mapping[str, Mapping[str, object]],
    attr_nodes: set[str] | frozenset[str],
    jewel_nodes: set[str] | frozenset[str],
    protected_non_sockets: set[str] | frozenset[str] = frozenset(),
    removable_sockets: set[str] | frozenset[str] = frozenset(),
    min_size: int = 2,
    max_size: int = 12,
    require_clean_hygiene: bool = True,
) -> list[tuple[str, set[str], set[str], int]]:
    """Enumerate clean removable subtrees cut at any non-protected node ``u`` with <= 1 movable socket.

    Returns ``[(cut_node, subtree_nodes, sockets_in_subtree, n_attr_in_subtree), ...]``.
    """
    from sebbuild_poe2.core.tree_audit import audit_attribute_node_hygiene

    s_root = cur_set | {root}
    all_socks_in_cur = cur_set & set(jewel_nodes)
    keystones_in_cur = {n for n in cur_set if (nodes_meta.get(n) or {}).get("isKeystone")}
    hard_prot = set(protected_non_sockets) | keystones_in_cur
    attr_set = set(attr_nodes)
    rem_socks = set(removable_sockets)

    subtrees_by_cut: list[tuple[str, set[str], set[str], int]] = []
    seen_sub: set[frozenset[str]] = set()
    for u in sorted(cur_set - hard_prot, key=_nid_sort_key):
        rem_g = s_root - {u}
        vis = {root}
        q = [root]
        for x in q:
            for nb in adj.get(x, ()):
                if nb in rem_g and nb not in vis:
                    vis.add(nb)
                    q.append(nb)
        sub = (rem_g - vis) | {u}
        if not (min_size <= len(sub) <= max_size) or (sub & hard_prot):
            continue
        fsub = frozenset(sub)
        if fsub in seen_sub:
            continue
        seen_sub.add(fsub)
        socks_in_sub = sub & all_socks_in_cur
        if socks_in_sub and not socks_in_sub.issubset(rem_socks):
            continue
        if len(socks_in_sub) > 1:
            continue
        base_rem = cur_set - sub
        if require_clean_hygiene and not audit_attribute_node_hygiene(base_rem, adj, nodes_meta, root=root).is_clean:
            continue
        n_attr_sub = len(sub & attr_set)
        subtrees_by_cut.append((u, sub, socks_in_sub, n_attr_sub))
    return subtrees_by_cut


def find_leaf_spurs(
    base: set[str],
    *,
    root: str,
    adj: Mapping[str, Iterable[str]],
    jewel_nodes: set[str] | frozenset[str],
    raw_nodes: Mapping[str, Mapping[str, object]],
    min_len: int = 3,
    max_len: int = 7,
) -> list[set[str]]:
    """Extract linear non-jewel, non-keystone degree-1 spurs of length ``min_len..max_len`` from ``base``."""
    full = base | {root}
    deg = {n: sum(1 for w in adj.get(n, ()) if w in full) for n in base}
    spur_roots = [
        n
        for n in sorted(base, key=_nid_sort_key)
        if deg[n] == 1 and n not in jewel_nodes and n != root and not (raw_nodes.get(n) or {}).get("isKeystone")
    ]
    spurs: list[set[str]] = []
    seen_spurs: set[frozenset[str]] = set()
    for leaf in spur_roots:
        chain: set[str] = {leaf}
        cur = leaf
        while len(chain) < max_len:
            nbs = [w for w in adj.get(cur, ()) if w in base and w not in chain]
            if len(nbs) != 1:
                break
            nxt = nbs[0]
            if (
                nxt in jewel_nodes
                or nxt == root
                or (raw_nodes.get(nxt) or {}).get("isKeystone")
                or deg.get(nxt, 0) != 2
            ):
                break
            chain.add(nxt)
            cur = nxt
        if len(chain) >= min_len:
            fk = frozenset(chain)
            if fk not in seen_spurs:
                seen_spurs.add(fk)
                spurs.append(chain)
    return spurs


def bfs_shortest_paths_to_targets(
    base_nodes: set[str],
    target_ids: set[str],
    *,
    root: str,
    adj: Mapping[str, Iterable[str]],
    nodes_meta: Mapping[str, Mapping[str, object]],
    jewel_nodes: set[str] | frozenset[str] = frozenset(),
    forbidden: set[str] | frozenset[str] = frozenset(),
    max_hops: int = 8,
    include_root: bool = True,
    allow_target_jewel: bool = False,
    allow_node_fn: Callable[[str], bool] | None = None,
) -> dict[str, list[str]]:
    """Multi-source BFS shortest paths from ``base_nodes`` (optionally ``| {root}``) to ``target_ids``.

    Never traverses ascendancy, keystone, mastery, forbidden, or intermediate jewel-socket nodes.
    """
    if not target_ids or max_hops <= 0:
        return {}
    sources = (base_nodes | {root}) if include_root else set(base_nodes)
    parent: dict[str, str | None] = {u: None for u in sources}
    depth: dict[str, int] = {u: 0 for u in sources}
    q: deque[str] = deque(sorted(sources, key=_nid_sort_key))
    found: dict[str, list[str]] = {}
    while q and len(found) < len(target_ids):
        u = q.popleft()
        du = depth[u]
        if du >= max_hops:
            continue
        for nb in sorted(adj.get(u, ()), key=_nid_sort_key):
            if nb in parent or nb in forbidden or nb == root:
                continue
            nd = nodes_meta.get(nb) or {}
            if nd.get("ascendancyName") or nd.get("ascendancyId") or nd.get("isKeystone") or nd.get("isMastery"):
                continue
            is_tgt = nb in target_ids
            if not is_tgt:
                if nb in jewel_nodes:
                    continue
                if allow_node_fn is not None and not allow_node_fn(nb):
                    continue
            elif not allow_target_jewel and nb in jewel_nodes:
                continue
            parent[nb] = u
            depth[nb] = du + 1
            if is_tgt:
                path: list[str] = []
                cur_p: str | None = nb
                while cur_p is not None and cur_p not in sources:
                    path.append(cur_p)
                    cur_p = parent[cur_p]
                path.reverse()
                found[nb] = path
            if nb not in jewel_nodes:
                q.append(nb)
    return found


def generate_socket_relocation_and_branch_swaps(
    cur_set: set[str],
    budget: int,
    *,
    root: str,
    adj: Mapping[str, Iterable[str]],
    nodes_meta: Mapping[str, Mapping[str, object]],
    attr_nodes: set[str] | frozenset[str],
    jewel_nodes: set[str] | frozenset[str],
    pack_fn: Callable[[set[str], int, frozenset[str]], Sequence[set[str]]],
    protected_non_sockets: set[str] | frozenset[str] = frozenset(),
    removable_sockets: set[str] | frozenset[str] = frozenset(),
    forbidden: frozenset[str] = frozenset(),
    max_branch_size: int = 12,
    max_socket_hops: int = 4,
    limit: int = 24,
    radius_validator: Callable[[str, str], bool] | None = None,
    unlock_constraint_fn: Callable[[set[str]], bool] | None = None,
) -> list[tuple[set[str], dict[str, str], str]]:
    """Shared jewel-socket relocation + multi-node Attribute-branch exchange generator.

    Combines:
      A) Cutting a clean branch containing 1 movable socket, finding closer unallocated sockets via BFS
         (with optional ``radius_validator(s_old, s_new)``), enforcing Attribute-node hygiene and optional
         ``unlockConstraint`` legality, and packing freed points via ``pack_fn(after_sock, rem_pts, blocked)``.
      B) Cutting a 3..``max_branch_size`` non-socket branch containing >=2 Attribute travel nodes and
         repacking strictly fewer Attribute nodes via ``pack_fn``.
    """
    from sebbuild_poe2.core.tree_audit import audit_attribute_node_hygiene

    attr_set = set(attr_nodes)
    jewel_set = set(jewel_nodes)
    out: list[tuple[set[str], dict[str, str], str]] = []
    seen_out: set[tuple[frozenset[str], tuple[tuple[str, str], ...]]] = set()

    subtrees_by_cut = find_removable_branch_subtrees(
        cur_set,
        root=root,
        adj=adj,
        nodes_meta=nodes_meta,
        attr_nodes=attr_set,
        jewel_nodes=jewel_set,
        protected_non_sockets=protected_non_sockets,
        removable_sockets=removable_sockets,
        min_size=2,
        max_size=max_branch_size,
        require_clean_hygiene=True,
    )

    # A) Jewel-socket relocation
    sock_cuts = [row for row in subtrees_by_cut if len(row[2]) == 1]
    sock_cuts.sort(key=lambda r: (-r[3], -len(r[1]), _nid_sort_key(r[0])))
    for _u, drop_sub, socks_in_sub, n_attr_drop in sock_cuts:
        s_old = next(iter(socks_in_sub))
        base_rem = cur_set - drop_sub
        open_socks = {s for s in jewel_set if s not in base_rem and s != s_old and s not in forbidden}
        sock_paths_map = bfs_shortest_paths_to_targets(
            base_rem,
            open_socks,
            root=root,
            adj=adj,
            nodes_meta=nodes_meta,
            jewel_nodes=jewel_set,
            forbidden=forbidden | {s_old},
            max_hops=max_socket_hops,
            include_root=False,
            allow_target_jewel=True,
        )
        near_socks: list[tuple[int, str, list[str]]] = [
            (len(path), s_new, path)
            for s_new, path in sock_paths_map.items()
            if len(path) < len(drop_sub) and (radius_validator is None or radius_validator(s_old, s_new))
        ]
        near_socks.sort(key=lambda item: (item[0], _nid_sort_key(item[1])))
        for plen, s_new, spath in near_socks[:3]:
            after_sock = base_rem | set(spath)
            if not audit_attribute_node_hygiene(after_sock, adj, nodes_meta, root=root).is_clean:
                continue
            rem_pts = budget - len(after_sock)
            packed = pack_fn(after_sock, rem_pts, forbidden | frozenset(drop_sub))
            for nxt in packed:
                if len(nxt) != budget:
                    continue
                if unlock_constraint_fn is not None and not unlock_constraint_fn(nxt):
                    continue
                remap = {s_old: s_new}
                k_sig = (frozenset(nxt), tuple(sorted(remap.items())))
                if k_sig not in seen_out:
                    seen_out.add(k_sig)
                    out.append(
                        (
                            nxt,
                            remap,
                            f"relocate_socket:{s_old}->{s_new}(drop={len(drop_sub)}/attr={n_attr_drop},sock_hops={plen})",
                        )
                    )
                    if len(out) >= limit:
                        return out

    # B) Multi-node non-socket Attribute-branch exchange
    branch_cuts = [row for row in subtrees_by_cut if len(row[2]) == 0 and len(row[1]) >= 3 and row[3] >= 2]
    branch_cuts.sort(key=lambda r: (-r[3], -len(r[1]), _nid_sort_key(r[0])))
    for _u, drop_sub, _, n_attr_drop in branch_cuts[:6]:
        base_rem = cur_set - drop_sub
        packed = pack_fn(base_rem, len(drop_sub), forbidden | frozenset(drop_sub))
        for nxt in packed:
            if len(nxt) != budget:
                continue
            if unlock_constraint_fn is not None and not unlock_constraint_fn(nxt):
                continue
            n_attr_new = len((nxt - base_rem) & attr_set)
            if n_attr_new >= n_attr_drop:
                continue
            k_sig = (frozenset(nxt), ())
            if k_sig not in seen_out:
                seen_out.add(k_sig)
                out.append(
                    (
                        nxt,
                        {},
                        f"branch_exchange:drop={len(drop_sub)}(attr={n_attr_drop}->{n_attr_new})",
                    )
                )
                if len(out) >= limit:
                    return out
    return out
