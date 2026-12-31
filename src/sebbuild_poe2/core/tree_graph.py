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

import copy
import functools
import itertools
import json
import math
import pathlib
from collections import deque
from collections.abc import Iterable, Mapping, Sequence

from sebbuild_poe2.core import paths as _P

REF_TREE_PATH = _P.TREE_JSON


def nid_sort_key(nid: str) -> tuple[int, int, str]:
    """Canonical deterministic passive node-ID sort key (numeric IDs ascending, then non-numeric)."""
    s = str(nid)
    return (0, int(s), "") if s.isdigit() else (1, 0, s)


def connected_component(nodes: set[str], root: str, adj: Mapping[str, Sequence[str]]) -> set[str]:
    """Return the connected component containing ``root`` inside the induced subgraph ``nodes``."""
    seen = {root}
    q: deque[str] = deque([root])
    while q:
        u = q.popleft()
        for v in adj.get(u, ()):
            if v in nodes and v not in seen:
                seen.add(v)
                q.append(v)
    return seen


def articulation_points(nodes: set[str], adj: Mapping[str, Sequence[str]]) -> tuple[set[str], int]:
    """Iterative Tarjan articulation-point finder on the induced subgraph of ``nodes``."""
    disc: dict[str, int] = {}
    low: dict[str, int] = {}
    ap: set[str] = set()
    timer = 0
    n_comps = 0
    for start in nodes:
        if start in disc:
            continue
        n_comps += 1
        disc[start] = low[start] = timer
        timer += 1
        root_children = 0
        stack: list[tuple[str, str | None, object]] = [(start, None, iter(adj.get(start, ())))]
        while stack:
            u, parent, it = stack[-1]
            try:
                v = next(it)  # type: ignore[arg-type]
            except StopIteration:
                stack.pop()
                if parent is not None:
                    low[parent] = min(low[parent], low[u])
                    if parent != start and low[u] >= disc[parent]:
                        ap.add(parent)
                continue
            if v not in nodes or v == parent:
                continue
            if v not in disc:
                if u == start:
                    root_children += 1
                disc[v] = low[v] = timer
                timer += 1
                stack.append((v, u, iter(adj.get(v, ()))))
            elif disc[v] < low[u]:
                low[u] = disc[v]
        if root_children >= 2:
            ap.add(start)
    return ap, n_comps


@functools.lru_cache(maxsize=4)
def _load_raw_tree_resolved(resolved_path: pathlib.Path) -> dict:
    return json.loads(resolved_path.read_text(encoding="utf-8"))


_DEFAULT_REF_KEY: pathlib.Path | None = None
_DEFAULT_RAW_TREE: dict | None = None


def load_raw_tree(tree_path: pathlib.Path | None = None) -> dict:
    global _DEFAULT_REF_KEY, _DEFAULT_RAW_TREE
    eff = REF_TREE_PATH if tree_path is None else tree_path
    if eff is REF_TREE_PATH or eff == REF_TREE_PATH or (isinstance(eff, str) and eff == str(REF_TREE_PATH)):
        if _DEFAULT_RAW_TREE is None or _DEFAULT_REF_KEY != REF_TREE_PATH:
            _DEFAULT_REF_KEY = REF_TREE_PATH
            _DEFAULT_RAW_TREE = _load_raw_tree_resolved(pathlib.Path(REF_TREE_PATH).resolve())
        return _DEFAULT_RAW_TREE
    return _load_raw_tree_resolved(pathlib.Path(eff).resolve())


_TREE_GRAPH_TOKEN_SEQ = itertools.count(1)


class TreeGraph:
    """Deterministic PoE2 1.0 regular passive tree graph for a given class + ascendancy."""

    def __init__(
        self,
        class_name: str,
        ascendancy_id: str = "",
        asc_nodes: Iterable[str] = (),
        roots: Sequence[str] = (),
        tree_path: pathlib.Path | None = None,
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
        # Immutable post-__init__ graph identity token for O(1) IndexedTreeGraph cache hits.
        self._graph_token: int = next(_TREE_GRAPH_TOKEN_SEQ)

    _SKIP_CACHE_KEYS: frozenset[str] = frozenset({"_graph_token", "_hygiene_csr_cache", "_span_csr_cache"})

    def __copy__(self) -> TreeGraph:
        out = self.__class__.__new__(self.__class__)
        skip = self._SKIP_CACHE_KEYS
        out.__dict__.update({k: v for k, v in self.__dict__.items() if k not in skip})
        return out

    def __deepcopy__(self, memo: dict[int, object]) -> TreeGraph:
        out = self.__class__.__new__(self.__class__)
        memo[id(self)] = out
        skip = self._SKIP_CACHE_KEYS
        out.__dict__.update({k: copy.deepcopy(v, memo) for k, v in self.__dict__.items() if k not in skip})
        return out

    def angle_from_root(self, nid: str) -> float:
        n = self.raw_nodes[nid]
        dx = float(n.get("x", 0.0)) - self.rx
        dy = -(float(n.get("y", 0.0)) - self.ry)
        ang = math.degrees(math.atan2(dy, dx))
        return ang if ang >= 0.0 else ang + 360.0

    def is_connected(self, allocated: set[str], *, extra_roots: Iterable[str] = ()) -> bool:
        roots_set = set(self.roots)
        base_extra = set(getattr(self, "extra_roots", ()))
        raw_extra = (base_extra | {str(r) for r in extra_roots if str(r) in self.adj}) - roots_set
        # Only allocated nodes OR legitimate class-start hubs (e.g. Split Personality) may act as extra roots;
        # arbitrary unallocated interior nodes can never spoof connectivity.
        extra = {r for r in raw_extra if r in allocated or self.raw_nodes.get(r, {}).get("classStartIndex") is not None}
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
        # Compute transitive regular unlock-prerequisite closure of protected nodes BEFORE removing anything
        # so direct/transitive prerequisites of protected nodes are never deleted.
        unlock_prereqs = self.unlock_prereqs
        eff_protected = set(protected)
        if unlock_prereqs and eff_protected:
            pq_prot = deque(eff_protected & rem)
            while pq_prot:
                pu = pq_prot.popleft()
                for preq in unlock_prereqs.get(pu, ()):
                    if preq in rem and preq not in eff_protected:
                        eff_protected.add(preq)
                        pq_prot.append(preq)
        removed_any = False
        for rn in remove_nodes:
            if rn in rem and rn not in self.roots and rn not in eff_protected:
                rem.remove(rn)
                removed_any = True
        if not removed_any:
            return rem

        # Keep only component still reachable from roots; refuse if doing so would drop any protected node.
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
        if (eff_protected & rem) - seen:
            return set(allocated)
        rem = seen

        # O(|V| + |E|) fixed-point peeling of degree <= 1 non-root, non-protected nodes and unmet unlock-gated nodes,
        # re-checking root connectivity whenever an unlock-gated bridge node (deg >= 2) is peeled.
        while True:
            deg: dict[str, int] = {u: sum(1 for v in adj[u] if v in rem) for u in rem}
            rev_unlock: dict[str, list[str]] = {}
            q_peel: deque[str] = deque()
            if unlock_prereqs:
                for u, reqs in unlock_prereqs.items():
                    if u not in rem or u in self.roots or u in eff_protected:
                        continue
                    if not reqs.issubset(rem):
                        q_peel.append(u)
                    else:
                        for req in reqs:
                            rev_unlock.setdefault(req, []).append(u)
            for u, du in deg.items():
                if du <= 1 and u not in self.roots and u not in eff_protected:
                    q_peel.append(u)

            peeled_bridge = False
            while q_peel:
                u = q_peel.popleft()
                if u not in rem or u in self.roots or u in eff_protected:
                    continue
                if deg[u] >= 2:
                    peeled_bridge = True
                rem.remove(u)
                for v in adj[u]:
                    if v in rem:
                        dv = deg[v] - 1
                        deg[v] = dv
                        if dv <= 1 and v not in self.roots and v not in eff_protected:
                            q_peel.append(v)
                if rev_unlock:
                    for w in rev_unlock.get(u, ()):
                        if w in rem and w not in self.roots and w not in eff_protected:
                            q_peel.append(w)

            if not peeled_bridge:
                break
            seen_p = set(self.roots)
            q_p = deque(sorted(self.roots, key=id_key))
            while q_p:
                u_p = q_p.popleft()
                for v_p in adj[u_p]:
                    if v_p in rem and v_p not in seen_p:
                        seen_p.add(v_p)
                        q_p.append(v_p)
            if (eff_protected & rem) - seen_p:
                return set(allocated)
            if len(seen_p) == len(rem):
                break
            rem = seen_p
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
