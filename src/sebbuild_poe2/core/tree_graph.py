"""
PoE2 1.0.0 Combinatorial Passive Skill Tree Optimizer.

Replaces hand-picked notable lists and linear-weight greedy Steiner heuristics with a
fast, deterministic, nonlinear combinatorial search over the full PoE2 passive graph:

1. Exact graph construction from `tree-1.0.0.json` respecting class `overridePairs`
   (via `skillOverrides`), excluding `isMastery`/`isOnlyImage`/`ascendancyId`, and
   enforcing `unlockConstraint` (e.g., Oracle Unseen Path).
2. Value-aware shortest-path routing: when multiple minimum-hop paths exist to a target
   node, breaks ties by maximizing the real marginal stat value of intermediate nodes
   (preferring damage/speed/defense smalls over bare +5 attribute travel nodes).
3. Multi-corridor diverse seed generation:
   - Real nonlinear marginal-value greedy at multiple distance exponents (0.7, 1.0, 1.35)
   - Geographic compass-sector seeds (exploring every reachable wing of the tree)
   - Optional caller-supplied seed trees (e.g., existing hand-built baseline so the
     optimizer is mathematically guaranteed >= baseline!).
4. Convergent branch-level local search (fixed-point):
   - Exhaustive 1-Add (every reachable notable / keystone / jewel socket)
   - Exhaustive 1-for-1 Cluster Swap (prune exclusive branch of leaf u, add target w + fill)
   - Targeted 2-for-1 and 1-for-2 Cluster Swaps (break budget barriers for expensive wheels)
   - Exact Backbone Re-Steiner Compression (remove stale travel loops left by swaps)
   - Exact Small-Node Polish (fill remaining points & 1-for-1 small-leaf swaps)
5. Deterministic Iterated Local Search (ILS / Ruin-and-Recreate) escaping multi-branch
   local optima.

100% deterministic across PYTHONHASHSEED values.
"""

from __future__ import annotations

import json
import math
import pathlib
import random
from collections import deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass

from sebbuild_poe2.core import paths as _P

REF_TREE_PATH = _P.TREE_JSON

_TREE_CACHE: dict[pathlib.Path, dict] = {}
_REF_TREE_CACHE: dict | None = None
_RAW_PATH_TREE_CACHE: dict[str, dict] = {}


def unmet_regular_unlock_constraints(
    allocated: Iterable[str],
    raw_nodes: Mapping[str, Mapping[str, object]],
) -> dict[str, frozenset[str]]:
    """Return `{nid: missing_prereqs}` for allocated nodes with an unmet regular (non-ascendancy) `unlockConstraint`."""
    alloc_set = {str(x) for x in allocated}
    unmet: dict[str, frozenset[str]] = {}
    for nid in sorted(alloc_set, key=lambda s: int(s) if s.isdigit() else 10**9):
        uc = (raw_nodes.get(nid) or {}).get("unlockConstraint")
        if isinstance(uc, Mapping) and not uc.get("ascendancy"):
            reqs = frozenset(str(r) for r in (uc.get("nodes") or ()))
            if reqs:
                missing = reqs - alloc_set
                if missing:
                    unmet[nid] = missing
    return unmet


def satisfies_regular_unlock_constraints(
    allocated: Iterable[str],
    raw_nodes: Mapping[str, Mapping[str, object]],
) -> bool:
    """Return True iff every allocated node's regular (non-ascendancy) `unlockConstraint` prerequisites are allocated."""
    return not unmet_regular_unlock_constraints(allocated, raw_nodes)


def load_raw_tree(tree_path: pathlib.Path = REF_TREE_PATH) -> dict:
    global _REF_TREE_CACHE
    if tree_path is REF_TREE_PATH and _REF_TREE_CACHE is not None:
        return _REF_TREE_CACHE
    raw_key = tree_path if isinstance(tree_path, str) else str(tree_path)
    cached = _RAW_PATH_TREE_CACHE.get(raw_key)
    if cached is not None:
        if tree_path is REF_TREE_PATH:
            _REF_TREE_CACHE = cached
        return cached
    key = pathlib.Path(tree_path).resolve()
    cached = _TREE_CACHE.get(key)
    if cached is None:
        cached = json.loads(key.read_text())
        _TREE_CACHE[key] = cached
    _RAW_PATH_TREE_CACHE[raw_key] = cached
    if tree_path is REF_TREE_PATH:
        _REF_TREE_CACHE = cached
    return cached


class TreeGraph:
    """Deterministic PoE2 1.0 regular passive tree graph for a given class + ascendancy."""

    def __init__(
        self,
        class_name: str,
        ascendancy_id: str = "",
        asc_nodes: Iterable[str] = (),
        roots: Sequence[str] = (),
        tree_path: pathlib.Path = REF_TREE_PATH,
        extra_roots: Iterable[str] = (),
    ):
        raw = load_raw_tree(tree_path)
        self.raw_nodes: dict[str, dict] = raw["nodes"]
        sk_ov: dict[str, dict] = raw.get("skillOverrides", {})

        c_obj = next(c for c in raw["classes"] if c["name"] == class_name)
        overrides: dict[str, dict] = {}
        op = c_obj.get("overridePairs", {})
        if isinstance(op, dict):
            for s, d in op.items():
                ds = str(d)
                if ds in sk_ov:
                    overrides[str(s)] = sk_ov[ds]
                elif ds in self.raw_nodes:
                    overrides[str(s)] = self.raw_nodes[ds]
        elif isinstance(op, list):
            for p in op:
                if isinstance(p, dict):
                    s = str(p.get("from", p.get("node", "")))
                    d = str(p.get("to", p.get("override", "")))
                    if s and d:
                        if d in sk_ov:
                            overrides[s] = sk_ov[d]
                        elif d in self.raw_nodes:
                            overrides[s] = self.raw_nodes[d]

        asc_set = {str(x) for x in asc_nodes}
        self.eff_nodes: dict[str, dict] = {}
        self.unlock_prereqs: dict[str, frozenset[str]] = {}
        for nid, n in self.raw_nodes.items():
            if nid == "root" or not nid.isdigit():
                continue
            if n.get("isMastery") or n.get("isOnlyImage"):
                continue
            if n.get("ascendancyId"):
                continue
            uc = n.get("unlockConstraint")
            if uc:
                req_asc = uc.get("ascendancy")
                req_nodes = [str(x) for x in uc.get("nodes", [])]
                if req_asc and req_asc != ascendancy_id:
                    continue
                asc_reqs = [rn for rn in req_nodes if self.raw_nodes.get(rn, {}).get("ascendancyId")]
                reg_reqs = [rn for rn in req_nodes if not self.raw_nodes.get(rn, {}).get("ascendancyId")]
                if asc_reqs and not all(rn in asc_set for rn in asc_reqs):
                    continue
                if reg_reqs:
                    self.unlock_prereqs[nid] = frozenset(reg_reqs)
            self.eff_nodes[nid] = overrides.get(nid, n)

        adj_sets: dict[str, set[str]] = {nid: set() for nid in self.eff_nodes}
        for nid in self.eff_nodes:
            orig = self.raw_nodes[nid]
            for nb in list(orig.get("out", [])) + list(orig.get("in", [])):
                nb_s = str(nb)
                if nb_s in self.eff_nodes:
                    adj_sets[nid].add(nb_s)
                    adj_sets[nb_s].add(nid)

        self.nid_to_int: dict[str, int] = {nid: int(nid) for nid in self.eff_nodes}
        self.attr_nodes: frozenset[str] = frozenset(
            nid
            for nid, n in self.eff_nodes.items()
            if n.get("name") == "Attribute" or bool(n.get("isGenericAttribute"))
        )
        self.important_nodes: frozenset[str] = frozenset(
            nid
            for nid, n in self.eff_nodes.items()
            if n.get("isNotable") or n.get("isKeystone") or n.get("isJewelSocket")
        )

        self.adj: dict[str, list[str]] = {
            nid: sorted(nbs, key=self.nid_to_int.__getitem__)
            for nid, nbs in sorted(adj_sets.items(), key=lambda kv: self.nid_to_int[kv[0]])
        }
        self.roots: set[str] = {str(r) for r in roots}
        assert self.roots and all(r in self.eff_nodes for r in self.roots), (
            f"Invalid roots {self.roots} for {class_name}"
        )
        self.extra_roots: set[str] = {str(r) for r in extra_roots if str(r) in self.eff_nodes} - self.roots

        # Precompute hop distance from roots (including any extra starting hubs, e.g., Split Personality)
        all_start_roots = self.roots | self.extra_roots
        self.root_dist: dict[str, int] = {r: 0 for r in all_start_roots}
        q = deque(sorted(all_start_roots, key=self.nid_to_int.__getitem__))
        while q:
            u = q.popleft()
            du = self.root_dist[u]
            for v in self.adj[u]:
                if v not in self.root_dist:
                    self.root_dist[v] = du + 1
                    q.append(v)

        # Coordinates for directional sector seeding
        r0 = min(self.roots, key=self.nid_to_int.__getitem__)
        self.rx = float(self.raw_nodes[r0].get("x", 0.0))
        self.ry = float(self.raw_nodes[r0].get("y", 0.0))

    def angle_from_root(self, nid: str) -> float:
        n = self.raw_nodes[nid]
        dx = float(n.get("x", 0.0)) - self.rx
        dy = -(float(n.get("y", 0.0)) - self.ry)
        ang = math.degrees(math.atan2(dy, dx))
        return ang if ang >= 0.0 else ang + 360.0

    def is_connected(self, allocated: set[str], *, extra_roots: Iterable[str] = ()) -> bool:
        roots_set = set(self.roots)
        base_extra = set(getattr(self, "extra_roots", ()))
        extra = (base_extra | {str(r) for r in extra_roots if str(r) in self.adj}) - roots_set
        if not extra:
            seen = set(roots_set)
            q = deque(sorted(roots_set, key=int))
            while q:
                u = q.popleft()
                for v in self.adj[u]:
                    if v in allocated and v not in seen:
                        seen.add(v)
                        q.append(v)
            return seen == allocated
        if not roots_set.issubset(allocated):
            return False
        starts = roots_set | extra
        seen = set(starts)
        q = deque(sorted(starts, key=int))
        while q:
            u = q.popleft()
            for v in self.adj[u]:
                if v in allocated and v not in seen:
                    seen.add(v)
                    q.append(v)
        return allocated.issubset(seen)

    def unmet_unlock_constraints(self, allocated: Iterable[str]) -> dict[str, frozenset[str]]:
        """Return `{nid: missing_prereq_ids}` for allocated nodes whose regular `unlockConstraint` is unmet."""
        alloc_set = {str(x) for x in allocated}
        unmet: dict[str, frozenset[str]] = {}
        for nid in sorted(alloc_set, key=lambda s: int(s) if s.isdigit() else 10**9):
            reqs = self.unlock_prereqs.get(nid)
            if reqs:
                missing = reqs - alloc_set
                if missing:
                    unmet[nid] = missing
        return unmet

    def satisfies_unlock_constraints(self, allocated: Iterable[str]) -> bool:
        """Return True iff every allocated node's regular-tree `unlockConstraint` prerequisites are allocated."""
        if not self.unlock_prereqs:
            return True
        alloc_set = allocated if isinstance(allocated, (set, frozenset)) else {str(x) for x in allocated}
        for nid, reqs in self.unlock_prereqs.items():
            if nid in alloc_set and not reqs.issubset(alloc_set):
                return False
        return True

    def is_legal_allocation(self, allocated: set[str], *, extra_roots: Iterable[str] = ()) -> bool:
        """Return True iff `allocated` is connected to `self.roots` (or `extra_roots`) and satisfies all regular `unlockConstraint`s."""
        return self.is_connected(allocated, extra_roots=extra_roots) and self.satisfies_unlock_constraints(allocated)

    def all_shortest_paths_from(
        self,
        sources: set[str],
        max_hops: int,
        node_tie_bonus: dict[str, float] | None = None,
        stop_when_any_in: set[str] | None = None,
    ) -> tuple[dict[str, int], dict[str, str | None]]:
        """
        Single multi-source value-aware shortest-path tree from `sources` up to `max_hops`.
        Gives exact minimum-hop, max-bonus paths to EVERY reachable node simultaneously
        (80x faster than running one Dijkstra per candidate target!).
        When `stop_when_any_in` is provided, finishes the first hop layer that hits any
        target in `stop_when_any_in` (preserving exact equal-hop bonus tie-breaking).
        """
        nid_to_int = getattr(self, "nid_to_int", None)
        id_key = nid_to_int.__getitem__ if nid_to_int is not None else int
        dist_h: dict[str, int] = {s: 0 for s in sources}
        parent: dict[str, str | None] = {s: None for s in sources}
        if max_hops <= 0:
            return dist_h, parent
        if stop_when_any_in and any(s in stop_when_any_in for s in sources):
            return dist_h, parent

        if not node_tie_bonus:
            q = deque(sorted(sources, key=id_key))
            hit_h: int | None = None
            while q:
                u = q.popleft()
                nh = dist_h[u] + 1
                if nh > max_hops or (hit_h is not None and nh > hit_h):
                    continue
                for v in self.adj[u]:
                    if v not in dist_h:
                        dist_h[v] = nh
                        parent[v] = u
                        if stop_when_any_in is not None and v in stop_when_any_in:
                            hit_h = nh
                        elif hit_h is None:
                            q.append(v)
            return dist_h, parent

        best_b: dict[str, float] = {s: 0.0 for s in sources}
        # Layer-by-layer BFS (exact minimum hop order, breaking equal-hop ties by max bonus!)
        layer: list[str] = sorted(sources, key=id_key)
        for nh in range(1, max_hops + 1):
            next_layer: set[str] = set()
            stop_hit = False
            for u in layer:
                cb = best_b[u]
                u_int = id_key(u)
                for v in self.adj[u]:
                    old_h = dist_h.get(v)
                    if old_h is not None and old_h < nh:
                        continue
                    nb = cb + node_tie_bonus.get(v, 0.0)
                    if (
                        old_h is None
                        or nb > best_b[v] + 1e-12
                        or (abs(nb - best_b[v]) <= 1e-12 and u_int < id_key(parent[v]))  # type: ignore[arg-type]
                    ):
                        dist_h[v] = nh
                        best_b[v] = nb
                        parent[v] = u
                        next_layer.add(v)
                        if stop_when_any_in is not None and v in stop_when_any_in:
                            stop_hit = True
            if stop_hit or not next_layer:
                break
            layer = sorted(next_layer, key=id_key)
        return dist_h, parent

    @staticmethod
    def extract_new_nodes(parent: dict[str, str | None], sources: set[str], target: str) -> list[str]:
        out: list[str] = []
        cur: str | None = target
        while cur is not None and cur not in sources:
            out.append(cur)
            cur = parent.get(cur)
        return out

    def shortest_path(
        self,
        sources: set[str],
        target: str,
        node_tie_bonus: dict[str, float] | None = None,
        *,
        extra_roots: Iterable[str] = (),
    ) -> list[str] | None:
        """
        Value-aware minimum-hop shortest path from `sources` (plus optional `extra_roots`) to `target`.
        Minimizes hop count strictly; among equal-length shortest paths, maximizes sum of
        `node_tie_bonus[nid]` (deterministic tie-break by integer node ID).
        """
        base_extra = set(getattr(self, "extra_roots", ()))
        eff_extra = base_extra | {str(r) for r in extra_roots if str(r) in self.adj}
        eff_sources = set(sources) | eff_extra if eff_extra else sources
        if target in eff_sources:
            return [target]
        if target not in self.adj:
            return None

        nid_to_int = getattr(self, "nid_to_int", None)
        id_key = nid_to_int.__getitem__ if nid_to_int is not None else int
        if not node_tie_bonus:
            q = deque(sorted(eff_sources, key=id_key))
            parent: dict[str, str | None] = {s: None for s in eff_sources}
            while q:
                u = q.popleft()
                for v in self.adj[u]:
                    if v not in parent:
                        parent[v] = u
                        if v == target:
                            path = [v]
                            cur = u
                            while cur is not None:
                                path.append(cur)
                                cur = parent[cur]
                            return list(reversed(path))
                        q.append(v)
            return None

        # O(E) layered BFS (cost = (hops, -bonus_sum, node_id_int))
        dist_h: dict[str, int] = {s: 0 for s in eff_sources}
        best_b: dict[str, float] = {s: 0.0 for s in eff_sources}
        parent = {s: None for s in eff_sources}
        layer: list[str] = sorted(eff_sources, key=id_key)
        nh = 0
        while layer:
            nh += 1
            next_layer: set[str] = set()
            found_target = False
            for u in layer:
                cb = best_b[u]
                u_int = id_key(u)
                for v in self.adj[u]:
                    old_h = dist_h.get(v)
                    if old_h is not None and old_h < nh:
                        continue
                    nb = cb + node_tie_bonus.get(v, 0.0)
                    if (
                        old_h is None
                        or nb > best_b[v] + 1e-12
                        or (abs(nb - best_b[v]) <= 1e-12 and u_int < id_key(parent[v]))  # type: ignore[arg-type]
                    ):
                        dist_h[v] = nh
                        best_b[v] = nb
                        parent[v] = u
                        next_layer.add(v)
                        if v == target:
                            found_target = True
            if found_target:
                break
            if not next_layer:
                return None
            layer = sorted(next_layer, key=id_key)

        if target not in parent:
            return None
        path = [target]
        cur = parent[target]
        while cur is not None:
            path.append(cur)
            cur = parent[cur]
        return list(reversed(path))

    def prune_exclusive_branch(
        self,
        allocated: set[str],
        remove_node: str,
        protected: set[str],
    ) -> set[str]:
        """
        Remove `remove_node` and iteratively strip any non-root, non-protected leaf nodes
        that only existed to support `remove_node`, keeping only the component connected
        to `self.roots`.
        """
        if remove_node not in allocated or remove_node in self.roots or remove_node in protected:
            return set(allocated)
        return self.prune_exclusive_branches(allocated, (remove_node,), protected)

    def prune_exclusive_branches(
        self,
        allocated: set[str],
        remove_nodes: Iterable[str],
        protected: set[str],
    ) -> set[str]:
        """
        Remove all removable `remove_nodes` and peel dangling non-root, non-protected leaf
        nodes and unmet unlock-gated nodes in `O(|V| + |E|)` using a deque.
        """
        rem = set(allocated)
        removed_any = False
        for rn in remove_nodes:
            if rn in rem and rn not in self.roots and rn not in protected:
                rem.remove(rn)
                removed_any = True
        if not removed_any:
            return rem

        # Keep only component still reachable from roots
        nid_to_int = getattr(self, "nid_to_int", None)
        id_key = nid_to_int.__getitem__ if nid_to_int is not None else int
        seen = set(self.roots)
        q = deque(sorted(self.roots, key=id_key))
        adj = self.adj
        while q:
            u = q.popleft()
            for v in adj[u]:
                if v in rem and v not in seen:
                    seen.add(v)
                    q.append(v)
        rem = seen

        # O(|V| + |E|) deque peeling of degree <= 1 non-root, non-protected nodes and unmet unlock-gated nodes
        deg: dict[str, int] = {u: sum(1 for v in adj[u] if v in rem) for u in rem}
        unlock_prereqs = self.unlock_prereqs
        rev_unlock: dict[str, list[str]] = {}
        q_peel: deque[str] = deque()
        if unlock_prereqs:
            for u, reqs in unlock_prereqs.items():
                if u not in rem or u in self.roots or u in protected:
                    continue
                if not reqs.issubset(rem):
                    q_peel.append(u)
                else:
                    for req in reqs:
                        rev_unlock.setdefault(req, []).append(u)
        for u, du in deg.items():
            if du <= 1 and u not in self.roots and u not in protected:
                q_peel.append(u)

        while q_peel:
            u = q_peel.popleft()
            if u not in rem or u in self.roots or u in protected:
                continue
            rem.remove(u)
            for v in adj[u]:
                if v in rem:
                    dv = deg[v] - 1
                    deg[v] = dv
                    if dv <= 1 and v not in self.roots and v not in protected:
                        q_peel.append(v)
            if rev_unlock:
                for w in rev_unlock.get(u, ()):
                    if w in rem and w not in self.roots and w not in protected:
                        q_peel.append(w)
        return rem

    def re_steiner(
        self,
        targets: Iterable[str],
        node_tie_bonus: dict[str, float] | None = None,
    ) -> set[str]:
        """
        Build a tight connected tree over `targets` using closest-first Steiner insertion
        with value-aware path tie-breaking (single multi-source BFS per insertion).
        """
        nid_to_int = getattr(self, "nid_to_int", None)
        id_key = nid_to_int.__getitem__ if nid_to_int is not None else int
        allocated = set(self.roots)
        remaining = sorted(set(targets) - allocated, key=id_key)
        max_hops = max(max(self.root_dist.values(), default=45) * 2, 1)
        while remaining:
            rem_set = set(remaining)
            dist_h, parent = self.all_shortest_paths_from(
                allocated,
                max_hops=max_hops,
                node_tie_bonus=node_tie_bonus,
                stop_when_any_in=rem_set,
            )
            best_t = None
            best_new: list[str] | None = None
            best_key = (10**9, 1e18, 10**9)
            for t in remaining:
                if t not in dist_h:
                    continue
                new_nodes = self.extract_new_nodes(parent, allocated, t)
                bonus_sum = sum(node_tie_bonus.get(x, 0.0) for x in new_nodes) if node_tie_bonus else 0.0
                key = (len(new_nodes), -round(bonus_sum, 9), id_key(t))
                if key < best_key:
                    best_key = key
                    best_t = t
                    best_new = new_nodes
            if best_t is None or best_new is None:
                break
            allocated.update(best_new)
            remaining.remove(best_t)
        return allocated


@dataclass
class OptResult:
    alloc_nodes: list[str]  # Sorted regular passive node IDs (excluding roots)
    score: float
    eval_count: int
    seed_scores: dict[str, float]


class PassiveTreeOptimizer:
    """
    Nonlinear combinatorial passive tree optimizer.

    Caller provides:
      - `graph`: TreeGraph for the class/ascendancy
      - `point_budget`: exact max regular passive points (excluding root nodes)
      - `eval_fn`: Callable[[Set[str]], float] taking `allocated` (INCLUDING roots!)
        and returning scalar objective (higher is better; infeasible trees should
        return strongly penalized negative/low scores or smooth barrier penalties).
      - `mandatory_targets`: target node IDs that MUST remain allocated (e.g., keystones)
      - `min_jewel_sockets`: minimum number of `isJewelSocket` nodes required
      - `max_target_dist`: max hop distance from roots to consider candidates (default None ->
        full reachable tree diameter `max(graph.root_dist.values())`)
      - `candidate_pool`: optional explicit list of candidate target IDs; if None,
        automatically discovers ALL positive-value notables/keystones/jewel sockets
        within `max_target_dist` by real finite-difference evaluation against `eval_fn`!
    """

    def __init__(
        self,
        graph: TreeGraph,
        point_budget: int,
        eval_fn: Callable[[set[str]], float],
        mandatory_targets: Sequence[str] = (),
        min_jewel_sockets: int = 0,
        max_target_dist: int | None = None,
        candidate_pool: Sequence[str] | None = None,
        max_candidates: int = 95,
        seed: int = 1337,
    ):
        self.g = graph
        self.budget = point_budget
        self.eval_fn = eval_fn
        self.mandatory = self._expand_unlock_prereqs(mandatory_targets)
        self.min_js = min_jewel_sockets
        resolved_max_dist = (
            max(graph.root_dist.values(), default=0) if max_target_dist is None else int(max_target_dist)
        )
        self.max_dist = resolved_max_dist
        self.seed = seed
        self.eval_count = 0
        self._cache: dict[frozenset, float] = {}

        # Jewel sockets within reachable radius
        self.jewel_sockets: list[str] = sorted(
            [
                nid
                for nid, n in graph.eff_nodes.items()
                if n.get("isJewelSocket") and graph.root_dist.get(nid, resolved_max_dist + 1) <= resolved_max_dist
            ],
            key=int,
        )

        # Single-node marginal value table (used for value-aware path tie-breaking & candidate discovery)
        roots_set = set(graph.roots)
        base_score = self._eval_raw(roots_set)
        self.node_bonus: dict[str, float] = {}
        for nid, n in graph.eff_nodes.items():
            if nid in graph.roots or graph.root_dist.get(nid, resolved_max_dist + 1) > resolved_max_dist:
                continue
            if n.get("isGenericAttribute"):
                self.node_bonus[nid] = 0.0
                continue
            # Evaluate single-node marginal gain above empty tree
            s1 = self._eval_raw(roots_set | {nid})
            self.node_bonus[nid] = max(0.0, s1 - base_score)

        # Discover full candidate pool of notables + keystones + jewel sockets
        if candidate_pool is not None:
            self.candidates = sorted(
                {str(x) for x in candidate_pool if str(x) in graph.eff_nodes},
                key=int,
            )
        else:
            scored: list[tuple[float, str]] = []
            for nid, n in graph.eff_nodes.items():
                d = graph.root_dist.get(nid, resolved_max_dist + 1)
                if d > resolved_max_dist or nid in graph.roots:
                    continue
                if not (n.get("isNotable") or n.get("isKeystone") or n.get("isJewelSocket")):
                    continue
                if n.get("isJewelSocket"):
                    continue  # handled explicitly
                # Measure WHOLE-CLUSTER value: notable + its same-group smalls!
                grp = graph.raw_nodes[nid].get("group")
                cluster_smalls = [
                    x
                    for x in graph.adj[nid]
                    if graph.raw_nodes[x].get("group") == grp
                    and not graph.eff_nodes[x].get("isNotable")
                    and not graph.eff_nodes[x].get("isGenericAttribute")
                ]
                test_set = roots_set | {nid} | set(cluster_smalls[:3])
                gain = self._eval_raw(test_set) - base_score
                if gain > 1e-6 or nid in self.mandatory:
                    scored.append((gain / (1.0 + 0.03 * d), nid))
            scored.sort(key=lambda kv: (-round(kv[0], 9), int(kv[1])))
            chosen = [nid for _, nid in scored[:max_candidates]]
            for m in self.mandatory:
                if m not in chosen:
                    chosen.append(m)
            # Include closest 10 jewel sockets as explicit candidates too
            js_by_d = sorted(self.jewel_sockets, key=lambda j: (graph.root_dist.get(j, 999), int(j)))
            for j in js_by_d[:10]:
                if j not in chosen:
                    chosen.append(j)
            self.candidates = sorted(set(chosen), key=int)

        self.candidate_set = set(self.candidates)
        self.js_set = set(self.jewel_sockets)

    def _eval_raw(self, allocated: set[str]) -> float:
        key = frozenset(allocated)
        v = self._cache.get(key)
        if v is None:
            self.eval_count += 1
            v = float(self.eval_fn(allocated))
            self._cache[key] = v
        return v

    def spent(self, allocated: set[str]) -> int:
        return len(allocated - self.g.roots)

    def _is_legal(self, allocated: set[str]) -> bool:
        if self.spent(allocated) > self.budget:
            return False
        if self.min_js > 0 and sum(1 for x in allocated if x in self.js_set) < self.min_js:
            return False
        for m in self.mandatory:
            if m not in allocated:
                return False
        return self.g.satisfies_unlock_constraints(allocated)

    def _expand_unlock_prereqs(self, targets: Iterable[str]) -> list[str]:
        """Recursively expand `targets` with all regular-tree `unlockConstraint` prerequisites (prereqs first)."""
        ordered: list[str] = []
        visited: set[str] = set()

        def _visit(nid: str) -> None:
            if nid in visited or nid not in self.g.eff_nodes:
                return
            visited.add(nid)
            for req in sorted(self.g.unlock_prereqs.get(nid, ()), key=lambda x: int(x) if x.isdigit() else 10**9):
                _visit(req)
            ordered.append(nid)

        for t in targets:
            _visit(str(t))
        return ordered

    def _ensure_mandatory_and_js(self, allocated: set[str]) -> set[str]:
        cur = set(allocated) | set(self.g.roots)
        while True:
            missing_prereqs = [
                req
                for reqs in self.g.unmet_unlock_constraints(cur).values()
                for req in sorted(reqs, key=lambda x: int(x) if x.isdigit() else 10**9)
            ]
            required = self._expand_unlock_prereqs([*self.mandatory, *missing_prereqs])
            added_any = False
            for m in required:
                if m not in cur:
                    p = self.g.shortest_path(cur, m, self.node_bonus)
                    if p:
                        cur.update(p)
                        added_any = True
            if not added_any:
                break
        while self.min_js > 0 and sum(1 for x in cur if x in self.js_set) < self.min_js:
            best_p = None
            best_k = (10**9, 10**9)
            for j in self.jewel_sockets:
                if j in cur:
                    continue
                p = self.g.shortest_path(cur, j, self.node_bonus)
                if p:
                    new = [x for x in p if x not in cur]
                    if not self.g.satisfies_unlock_constraints(cur | set(new)):
                        continue
                    k = (len(new), int(j))
                    if k < best_k:
                        best_k = k
                        best_p = new
            if not best_p:
                break
            cur.update(best_p)
        return cur

    def greedy_fill(
        self,
        start_alloc: set[str],
        cost_exp: float = 1.0,
        sector_range: tuple[float, float] | None = None,
        sector_budget: int = 0,
        allowed_candidates: Sequence[str] | None = None,
    ) -> set[str]:
        """Exact nonlinear greedy fill maximizing Δeval / (Δpts ** cost_exp)."""
        cur = self._ensure_mandatory_and_js(start_alloc)
        if self.spent(cur) > self.budget:
            return cur
        cur_score = self._eval_raw(cur)
        pool = list(allowed_candidates) if allowed_candidates is not None else self.candidates

        while True:
            rem_pts = self.budget - self.spent(cur)
            if rem_pts <= 0:
                break
            use_sector = sector_range is not None and self.spent(cur) < sector_budget
            dist_h, parent = self.g.all_shortest_paths_from(cur, rem_pts, self.node_bonus)
            best_ratio = 0.0
            best_new: list[str] | None = None
            best_next_score = cur_score
            best_tid = 10**9

            for t in pool:
                if t in cur or t not in dist_h:
                    continue
                if use_sector:
                    ang = self.g.angle_from_root(t)
                    lo, hi = sector_range
                    if not (lo <= ang < hi):
                        continue
                cost = dist_h[t]
                if cost <= 0 or cost > rem_pts:
                    continue
                new = self.g.extract_new_nodes(parent, cur, t)
                nxt = cur | set(new)
                if not self.g.satisfies_unlock_constraints(nxt):
                    continue
                sc = self._eval_raw(nxt)
                gain = sc - cur_score
                if gain <= 1e-9:
                    continue
                ratio = gain / (cost**cost_exp)
                if ratio > best_ratio + 1e-12 or (abs(ratio - best_ratio) <= 1e-12 and int(t) < best_tid):
                    best_ratio = ratio
                    best_new = new
                    best_next_score = sc
                    best_tid = int(t)

            if best_new is None:
                if use_sector:
                    sector_range = None  # unlock rest of tree
                    continue
                break
            cur.update(best_new)
            cur_score = best_next_score

        return cur

    def _useful_frontier(self, cur: set[str]) -> list[str]:
        frontier: set[str] = set()
        for u in cur:
            for v in self.g.adj[u]:
                if v not in cur:
                    frontier.add(v)
        useful: list[str] = []
        kept_attr = False
        for v in sorted(frontier, key=int):
            n = self.g.eff_nodes[v]
            if (
                self.node_bonus.get(v, 0.0) > 1e-9
                or n.get("isNotable")
                or n.get("isKeystone")
                or n.get("isJewelSocket")
            ):
                useful.append(v)
            elif n.get("isGenericAttribute") and not kept_attr:
                useful.append(v)
                kept_attr = True
        return useful if useful else sorted(frontier, key=int)[:16]

    def polish_small_nodes(self, allocated: set[str]) -> tuple[set[str], float]:
        """Fill leftover points with best adjacent small nodes & perform 1-for-1 small-leaf swaps."""
        cur = set(allocated)
        cur_sc = self._eval_raw(cur)

        # 1. Greedy fill remaining points with best adjacent nodes
        while self.spent(cur) < self.budget:
            cand_front = self._useful_frontier(cur)
            best_v = None
            best_sc = cur_sc
            for v in cand_front:
                cand_next = cur | {v}
                if not self.g.satisfies_unlock_constraints(cand_next):
                    continue
                sc = self._eval_raw(cand_next)
                if sc > best_sc + 1e-9:
                    best_sc = sc
                    best_v = v
            if best_v is None:
                break
            cur.add(best_v)
            cur_sc = best_sc

        # 2. 1-for-1 small-leaf swap (drop a degree-1 non-mandatory leaf, add a better frontier node)
        for _ in range(8):
            improved = False
            js_cnt = sum(1 for x in cur if x in self.js_set)
            leaves = [
                u
                for u in sorted(cur, key=int)
                if u not in self.g.roots
                and u not in self.mandatory
                and not (u in self.js_set and js_cnt <= self.min_js)
                and sum(1 for v in self.g.adj[u] if v in cur) == 1
            ]
            cand_front = self._useful_frontier(cur)
            best_move = None
            best_sc = cur_sc
            for u in leaves:
                base = cur - {u}
                for v in cand_front:
                    if not any(nb in base for nb in self.g.adj[v]):
                        continue
                    cand_next = base | {v}
                    if not self.g.satisfies_unlock_constraints(cand_next):
                        continue
                    sc = self._eval_raw(cand_next)
                    if sc > best_sc + 1e-9:
                        best_sc = sc
                        best_move = (u, v)
            if best_move is not None:
                u, v = best_move
                cur.remove(u)
                cur.add(v)
                cur_sc = best_sc
                improved = True
            if not improved:
                break

        return cur, cur_sc

    def _removable_targets(self, allocated: set[str]) -> list[str]:
        """Targets currently in `allocated` that can be pruned without violating mandatory/JS rules."""
        js_count = sum(1 for x in allocated if x in self.js_set)
        out = []
        for x in sorted(allocated, key=int):
            if x in self.g.roots or x in self.mandatory:
                continue
            n = self.g.eff_nodes[x]
            if not (n.get("isNotable") or n.get("isKeystone") or n.get("isJewelSocket")):
                continue
            if x in self.js_set and js_count <= self.min_js:
                continue
            out.append(x)
        return out

    def _protected_targets(self, allocated: set[str], exclude: set[str]) -> set[str]:
        prot = set(self.mandatory)
        for x in allocated:
            if x in exclude or x in self.g.roots:
                continue
            n = self.g.eff_nodes[x]
            if n.get("isNotable") or n.get("isKeystone") or n.get("isJewelSocket"):
                prot.add(x)
        return prot

    def local_search(self, start_alloc: set[str], max_rounds: int = 10) -> tuple[set[str], float]:
        """Full fixed-point branch-level local search (Add, 1-for-1 Swap, 2-for-1, Re-Steiner, Small Polish)."""
        cur = self.greedy_fill(start_alloc, cost_exp=1.0)
        cur, cur_sc = self.polish_small_nodes(cur)

        def try_re_steiner(tree: set[str], sc: float) -> tuple[set[str], float, bool]:
            alloc_targets = [
                x
                for x in sorted(tree, key=int)
                if x not in self.g.roots
                and (
                    self.g.eff_nodes[x].get("isNotable")
                    or self.g.eff_nodes[x].get("isKeystone")
                    or self.g.eff_nodes[x].get("isJewelSocket")
                )
            ]
            compressed = self.g.re_steiner(alloc_targets, self.node_bonus)
            if self.spent(compressed) < self.spent(tree) and self._is_legal(compressed):
                refilled = self.greedy_fill(compressed, cost_exp=1.0)
                refilled, ref_sc = self.polish_small_nodes(refilled)
                if ref_sc > sc + 1e-6:
                    return refilled, ref_sc, True
            return tree, sc, False

        cur, cur_sc, _ = try_re_steiner(cur, cur_sc)

        for _ in range(max_rounds):
            improved = False

            # Move B: Exhaustive 1-for-1 Cluster Swap (prune leaf target u, add best unallocated target w)
            rem_targets = self._removable_targets(cur)
            unalloc_cands = [c for c in self.candidates if c not in cur]
            best_swap_tree: set[str] | None = None
            best_swap_sc = cur_sc

            # Precompute pruned tree & freed-point count for each removable target
            pruned_map: list[tuple[str, set[str], int, float]] = []
            for u in rem_targets:
                prot = self._protected_targets(cur, {u})
                pr = self.g.prune_exclusive_branch(cur, u, prot)
                freed = self.spent(cur) - self.spent(pr)
                if freed <= 0:
                    continue
                pr_sc = self._eval_raw(pr)
                pruned_map.append((u, pr, freed, (cur_sc - pr_sc) / freed))

            # Sort weakest value-per-point branches first for fast discovery
            pruned_map.sort(key=lambda kv: (kv[3], int(kv[0])))

            near_misses: list[tuple[float, set[str]]] = []
            for u, pr, freed, _ in pruned_map:
                rem_pts = self.budget - self.spent(pr)
                if rem_pts <= 0:
                    continue
                dist_h, parent = self.g.all_shortest_paths_from(pr, min(rem_pts, 14), self.node_bonus)
                # Try adding EVERY unallocated candidate w
                for w in unalloc_cands:
                    if w not in dist_h or dist_h[w] <= 0 or dist_h[w] > rem_pts:
                        continue
                    new = self.g.extract_new_nodes(parent, pr, w)
                    cand_tree = pr | set(new)
                    if not self._is_legal(cand_tree):
                        continue
                    sc = self._eval_raw(cand_tree)
                    if sc > best_swap_sc + 1e-6:
                        best_swap_sc = sc
                        best_swap_tree = cand_tree
                    elif self.budget - self.spent(cand_tree) >= 2 and sc > cur_sc - 0.03:
                        near_misses.append((sc, cand_tree))

            # Only run greedy_fill on top-5 near-misses (catches 1-for-2 swaps in O(1) time!)
            if best_swap_tree is None and near_misses:
                near_misses.sort(key=lambda kv: -kv[0])
                for _, cand_tree in near_misses[:5]:
                    filled = self.greedy_fill(cand_tree, cost_exp=1.0)
                    fsc = self._eval_raw(filled)
                    if fsc > best_swap_sc + 1e-6:
                        best_swap_sc = fsc
                        best_swap_tree = filled

            if best_swap_tree is not None:
                cur = self.greedy_fill(best_swap_tree, cost_exp=1.0)
                cur, cur_sc = self.polish_small_nodes(cur)
                improved = True
                continue

            # Move C: 2-for-1 Swap (drop 2 of the 4 weakest value-per-point branches to afford an expensive wheel!)
            weak4 = pruned_map[:4]
            best_21_tree: set[str] | None = None
            best_21_sc = cur_sc
            near_21: list[tuple[float, set[str]]] = []
            for i in range(len(weak4)):
                u1 = weak4[i][0]
                for j in range(i + 1, len(weak4)):
                    u2 = weak4[j][0]
                    prot2 = self._protected_targets(cur, {u1, u2})
                    pr2 = self.g.prune_exclusive_branches(cur, (u1, u2), prot2)
                    rem_pts = self.budget - self.spent(pr2)
                    if rem_pts <= 0:
                        continue
                    dist_h2, parent2 = self.g.all_shortest_paths_from(pr2, min(rem_pts, 14), self.node_bonus)
                    for w in unalloc_cands:
                        if w not in dist_h2 or dist_h2[w] <= 0 or dist_h2[w] > rem_pts:
                            continue
                        new = self.g.extract_new_nodes(parent2, pr2, w)
                        cand = pr2 | set(new)
                        if not self._is_legal(cand):
                            continue
                        sc = self._eval_raw(cand)
                        if sc > best_21_sc + 1e-6:
                            best_21_sc = sc
                            best_21_tree = cand
                        elif self.budget - self.spent(cand) >= 2 and sc > cur_sc - 0.025:
                            near_21.append((sc, cand))

            if best_21_tree is None and near_21:
                near_21.sort(key=lambda kv: -kv[0])
                for _, cand in near_21[:5]:
                    filled = self.greedy_fill(cand, cost_exp=1.0)
                    fsc = self._eval_raw(filled)
                    if fsc > best_21_sc + 1e-6:
                        best_21_sc = fsc
                        best_21_tree = filled

            if best_21_tree is not None:
                cur = self.greedy_fill(best_21_tree, cost_exp=1.0)
                cur, cur_sc = self.polish_small_nodes(cur)
                improved = True
                continue

            # Move A on convergence: Backbone Re-Steiner Compression
            cur, cur_sc, did_rs = try_re_steiner(cur, cur_sc)
            if did_rs:
                improved = True
                continue

            if not improved:
                break

        return cur, cur_sc

    def optimize(
        self,
        extra_seeds: Sequence[tuple[str, set[str]]] = (),
        n_sectors: int = 6,
        ils_rounds: int = 8,
    ) -> OptResult:
        """Run multi-corridor seeding + full local search + deterministic ILS ruin-and-recreate."""
        rng = random.Random(self.seed)
        seed_trees: list[tuple[str, set[str]]] = []

        # 1. Caller-supplied seeds (e.g., existing baseline tree — guarantees we NEVER regress!)
        for label, s_alloc in extra_seeds:
            clean = (set(s_alloc) & set(self.g.eff_nodes)) | set(self.g.roots)
            if self.g.is_legal_allocation(clean) and self.spent(clean) <= self.budget:
                seed_trees.append((label, clean))

        # 2. Nonlinear greedy seeds across cost exponents
        for exp in (0.75, 1.0, 1.30):
            t = self.greedy_fill(set(self.g.roots), cost_exp=exp)
            seed_trees.append((f"greedy_e{exp:.2f}", t))

        # 3. Geographic compass-sector seeds (explore every reachable wing of the tree!)
        step = 360.0 / n_sectors
        sec_budget = max(18, int(self.budget * 0.45))
        for k in range(n_sectors):
            lo, hi = k * step, (k + 1) * step
            # Only seed sectors that actually have >= 3 candidates
            sec_cands = [c for c in self.candidates if lo <= self.g.angle_from_root(c) < hi]
            if len(sec_cands) < 3:
                continue
            t = self.greedy_fill(set(self.g.roots), cost_exp=1.0, sector_range=(lo, hi), sector_budget=sec_budget)
            seed_trees.append((f"sector_{int(lo)}_{int(hi)}", t))

        # Deduplicate seeds before running full local search (always keep caller extra_seeds!)
        dedup_seeds: list[tuple[str, set[str]]] = []
        seen_init: set[frozenset] = set()
        for label, st in seed_trees:
            fz = frozenset(st)
            if fz not in seen_init:
                seen_init.add(fz)
                dedup_seeds.append((label, st))

        # Prescreen generated seeds by raw polished score; keep all extra_seeds + top-5 generated seeds
        extra_labels = {lbl for lbl, _ in extra_seeds}
        kept_seeds: list[tuple[str, set[str]]] = []
        gen_scored: list[tuple[float, str, set[str]]] = []
        for label, st in dedup_seeds:
            if label in extra_labels:
                kept_seeds.append((label, st))
            else:
                gen_scored.append((self._eval_raw(st), label, st))
        gen_scored.sort(key=lambda kv: (-round(kv[0], 9), kv[1]))
        for _, label, st in gen_scored[:5]:
            kept_seeds.append((label, st))

        converged: list[tuple[float, str, set[str]]] = []
        seen_trees: set[frozenset] = set()
        seed_scores: dict[str, float] = {}

        for label, st in kept_seeds:
            tr, sc = self.local_search(st, max_rounds=8)
            seed_scores[label] = round(sc, 6)
            fz = frozenset(tr)
            if fz not in seen_trees:
                seen_trees.add(fz)
                converged.append((sc, label, tr))

        converged.sort(key=lambda kv: (-round(kv[0], 9), kv[1]))
        best_sc, _, best_tree = converged[0]

        # 4. Deterministic Iterated Local Search (Ruin-and-Recreate on top-2 distinct local optima)
        top_bases = [tr for _, _, tr in converged[:2]]
        for r_idx in range(ils_rounds):
            base = set(top_bases[r_idx % len(top_bases)])
            rems = self._removable_targets(base)
            if len(rems) < 4:
                continue
            k_drop = rng.randint(2, min(5, len(rems) - 1))
            dropped = rng.sample(rems, k_drop)
            prot = self._protected_targets(base, set(dropped))
            ruined = set(base)
            for u in dropped:
                ruined = self.g.prune_exclusive_branch(ruined, u, prot)
            # Rebuild with slight randomized candidate tie-jitter via subset exclusion of dropped nodes first
            rebuilt = self.greedy_fill(
                ruined,
                cost_exp=rng.choice([0.85, 1.0, 1.2]),
                allowed_candidates=[c for c in self.candidates if c not in dropped],
            )
            tr, sc = self.local_search(rebuilt, max_rounds=8)
            if sc > best_sc + 1e-6:
                best_sc = sc
                best_tree = tr
                top_bases[0] = tr
                seed_scores[f"ils_{r_idx}"] = round(sc, 6)

        assert self.g.is_connected(best_tree), "Final optimized tree is disconnected!"
        assert self._is_legal(best_tree), "Final optimized tree violates budget/mandatory/JS constraints!"
        return OptResult(
            alloc_nodes=sorted(best_tree - self.g.roots, key=int),
            score=best_sc,
            eval_count=self.eval_count,
            seed_scores=seed_scores,
        )
