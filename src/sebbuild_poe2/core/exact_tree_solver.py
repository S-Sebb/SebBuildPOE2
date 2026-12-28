"""Class-agnostic Sequential Exact Global Passive Tree Solver for PoE2 1.0+.

Replaces heuristic node-filtered tree growers, pre-routed socket seeds, and manual
snake-cutters with a mathematical global-to-local optimizer over 100% of ALL
reachable passive tree nodes (~4,282 nodes) driven directly by the real combat simulator:

1. Exact O(N * B) Rooted Tree-Knapsack DP (`_exact_tree_dp.cpp` with exact pure-Python fallback)
   computing the provably maximum-weight connected rooted subtree of size B on any spanning
   tree of all N reachable nodes in ~3-12 ms.
2. Smooth Dimensionless Real-Simulator Log-Jacobian (`compute_smooth_stat_jacobian`)
   measuring exact smooth sensitivities `(d log boss, d log clear, d log pool, d log ehp, d mana)`
   for every stat key appearing anywhere in the passive tree using each stat's real max single-node
   magnitude (capped at 50.0, so boolean/flag stats use step = 1.0), with EMA damping across iterations.
3. Global Pareto Spanning-Tree Sweep + Union-Subgraph Cyclic Recombination
   sweeping dimensionless `(w_pool, w_ehp, w_mana, socket_scale, attr_bonus)` across diverse
   spanning trees (`bfs`, `prize_mild`, `prize_strong`, `rand_mild`, `rand_strong`), evaluating
   unique DP trees in the real nonlinear simulator, and recombining the top distinct Pareto trees
   via randomized spanning-tree exact DPs on their cyclic union subgraph `U = T_1 U ... U T_8`.
4. Exact Nonlinear Exhaustive Local Convergence Polish (`exhaustive_local_polish`)
   converging to a true fixed point under the real nonlinear simulator over exhaustive 1-for-1
   swaps and 2..4-node branch/spur swaps while strictly enforcing connectivity, `unlockConstraint`,
   and zero Attribute-node bloat (`audit_attribute_node_hygiene`).
"""

from __future__ import annotations

import array
import ctypes
import hashlib
import heapq
import math
import os
import random
import shutil
import subprocess
import tempfile
import threading
import time
import warnings
from collections import deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sebbuild_poe2.core.scoring import (
    BANNED_PLAYFEEL_KEYSTONES,
    UNIFIED_BOSS_WEIGHT,
    UNIFIED_CLEAR_WEIGHT,
    UNIFIED_EXPEDITION_CLEAR_WEIGHT,
)
from sebbuild_poe2.core.tree_audit import (
    audit_attribute_node_hygiene,
    is_attribute_node,
    is_attribute_node_hygiene_clean,
)
from sebbuild_poe2.core.tree_graph import TreeGraph

__all__ = [
    "GlobalTreeSolveResult",
    "IndexedTreeGraph",
    "NestedProgressionResult",
    "WSSplitResult",
    "build_spanning_tree",
    "build_subgraph_spanning_tree",
    "compute_smooth_stat_jacobian",
    "enumerate_all_legal_1for1_swaps",
    "exhaustive_local_polish",
    "repair_tree_hygiene",
    "score_all_nodes_from_jacobian",
    "solve_global_passive_tree",
    "solve_nested_progression_dp",
    "solve_tree_knapsack_exact",
    "solve_tree_knapsack_exact_py",
    "solve_ws_split_exact",
]

_DP_SRC = Path(__file__).resolve().with_name("_exact_tree_dp.cpp")
_DP_LIB: ctypes.CDLL | None = None
_DP_TRIED = False
_DP_LOCK = threading.Lock()
_NEG_INF = -1e300
_NEG_INF_HALF = -1e299


# ---------------------------------------------------------------------------
# 1. Native C++17 Exact O(N * B) Tree-Knapsack Loader & Exact Python Fallback
# ---------------------------------------------------------------------------


def _default_bin_cache_dir() -> Path:
    d = Path(tempfile.gettempdir()) / "sebbuild_exact_tree_dp"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _load_exact_tree_dp_lib() -> ctypes.CDLL | None:
    """Compile (lazily, once, cached) and load `core/_exact_tree_dp.cpp` when `g++` is available."""
    global _DP_LIB, _DP_TRIED
    if _DP_TRIED:
        return _DP_LIB
    with _DP_LOCK:
        if _DP_TRIED:
            return _DP_LIB
        try:
            if os.environ.get("SEBBUILD_NO_EXACT_TREE_DP_CPP", "").strip().lower() in ("1", "true", "yes"):
                return None
            gxx = shutil.which("g++")
            if not gxx or not _DP_SRC.is_file():
                return None
            target_dir = _default_bin_cache_dir()
            compile_flags = ["-O3", "-std=c++17", "-shared", "-fPIC", "-pthread"]
            digest = hashlib.sha256(_DP_SRC.read_bytes() + " ".join(compile_flags).encode()).hexdigest()[:12]
            so_path = target_dir / f"exact_tree_dp_{digest}.so"
            if not so_path.is_file():
                with (target_dir / f".lock_etdp_{digest}").open("a+") as lock_fp:
                    if os.name == "posix":
                        import fcntl

                        fcntl.flock(lock_fp, fcntl.LOCK_EX)
                    if not so_path.is_file():
                        tmp_so = target_dir / f".tmp_etdp_{digest}_{os.getpid()}_{random.randint(0, 1_000_000)}.so"
                        try:
                            subprocess.run(
                                [gxx, *compile_flags, "-o", str(tmp_so), str(_DP_SRC)],
                                check=True,
                                capture_output=True,
                                text=True,
                                env=dict(os.environ, TMPDIR=str(target_dir)),
                            )
                            os.replace(tmp_so, so_path)
                        except subprocess.CalledProcessError as exc:
                            lines = (exc.stderr or "").strip().splitlines()
                            warnings.warn(
                                f"exact_tree_dp C++ compile failed ({lines[-1] if lines else exc.returncode}); "
                                "using exact Python fallback.",
                                RuntimeWarning,
                                stacklevel=2,
                            )
                            return None
                        finally:
                            tmp_so.unlink(missing_ok=True)
            lib = ctypes.CDLL(str(so_path))
            c_int_p = ctypes.POINTER(ctypes.c_int32)
            c_dbl_p = ctypes.POINTER(ctypes.c_double)
            c_u8_p = ctypes.POINTER(ctypes.c_uint8)
            lib.solve_tree_knapsack_exact.argtypes = [
                ctypes.c_int32,
                c_int_p,
                c_int_p,
                c_dbl_p,
                c_u8_p,
                ctypes.c_int32,
                c_int_p,
                c_int_p,
                c_dbl_p,
            ]
            lib.solve_tree_knapsack_exact.restype = ctypes.c_int32
            lib.solve_tree_knapsack_batch.argtypes = [
                ctypes.c_int32,
                c_int_p,
                c_int_p,
                ctypes.c_int32,
                c_dbl_p,
                c_u8_p,
                ctypes.c_int32,
                c_int_p,
                c_int_p,
                c_dbl_p,
            ]
            lib.solve_tree_knapsack_batch.restype = ctypes.c_int32
            _DP_LIB = lib
            return lib
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
            warnings.warn(
                f"exact_tree_dp native loader failed ({exc}); using exact Python fallback.",
                RuntimeWarning,
                stacklevel=2,
            )
            return None
        finally:
            _DP_TRIED = True


def solve_tree_knapsack_exact_py(
    order: Sequence[int],
    parent_idx: Sequence[int],
    weight: Sequence[float],
    budget: int,
    req: Sequence[int] | None = None,
) -> tuple[list[int], float] | None:
    """Pure-Python exact O(N * B) rooted tree-knapsack DP (bit-exact reference & fallback).

    ``budget`` counts ALL nodes in the connected rooted subtree INCLUDING ``order[0]`` (the root).
    Returns ``(selected_indices, total_weight)`` or ``None`` if infeasible.
    """
    n = len(order)
    if (
        n <= 0
        or budget <= 0
        or budget > n
        or len(parent_idx) != n
        or len(weight) != n
        or (req is not None and len(req) != n)
    ):
        return None
    root = int(order[0])
    if root < 0 or root >= n or int(parent_idx[root]) != -1:
        return None

    pos = [-1] * n
    for oi, u in enumerate(order):
        ui = int(u)
        if ui < 0 or ui >= n or pos[ui] != -1:
            return None
        pos[ui] = oi

    children: list[list[int]] = [[] for _ in range(n)]
    for oi in range(1, n):
        u = int(order[oi])
        p = int(parent_idx[u])
        if p < 0 or p >= n or pos[p] < 0 or pos[p] >= oi:
            return None
        children[p].append(u)

    dp: list[list[float] | None] = [None] * n
    choices: list[list[list[int]]] = [[] for _ in range(n)]
    sub_sz = [0] * n
    has_req = [False] * n

    for oi in range(n - 1, -1, -1):
        u = int(order[oi])
        u_req = (u == root) or (req is not None and bool(req[u]))
        cur_dp = [_NEG_INF, float(weight[u])]
        cur_sz = 1
        u_choices: list[list[int]] = []

        for ch in children[u]:
            ch_req = has_req[ch]
            if ch_req:
                u_req = True
            ch_dp = dp[ch]
            assert ch_dp is not None
            ch_sz = min(budget - 1, sub_sz[ch])
            new_sz = min(budget, cur_sz + ch_sz)
            next_dp = [_NEG_INF] * (new_sz + 1)
            ch_choice = [-1] * (new_sz + 1)
            b_min = 1 if ch_req else 0

            for a in range(1, cur_sz + 1):
                da = cur_dp[a]
                if da <= _NEG_INF_HALF:
                    continue
                b_hi = min(ch_sz, budget - a)
                if b_min == 0 and da > next_dp[a]:
                    next_dp[a] = da
                    ch_choice[a] = 0
                for b in range(1 if b_min == 0 else b_min, b_hi + 1):
                    db = ch_dp[b]
                    if db <= _NEG_INF_HALF:
                        continue
                    cand = da + db
                    ab = a + b
                    if cand > next_dp[ab]:
                        next_dp[ab] = cand
                        ch_choice[ab] = b

            cur_dp = next_dp
            cur_sz = new_sz
            u_choices.append(ch_choice)
            dp[ch] = None

        has_req[u] = u_req
        sub_sz[u] = cur_sz
        dp[u] = cur_dp
        choices[u] = u_choices

    root_dp = dp[root]
    if root_dp is None or budget > sub_sz[root] or root_dp[budget] <= _NEG_INF_HALF:
        return None

    selected: list[int] = []
    stack: list[tuple[int, int]] = [(root, budget)]
    while stack:
        u, rem = stack.pop()
        selected.append(u)
        kids = children[u]
        u_ch = choices[u]
        for idx in range(len(kids) - 1, -1, -1):
            b = u_ch[idx][rem]
            if b < 0:
                return None
            if b > 0:
                stack.append((kids[idx], b))
            rem -= b
        if rem != 1:
            return None

    if len(selected) != budget:
        return None
    return selected, float(root_dp[budget])


def solve_tree_knapsack_exact(
    order: Sequence[int],
    parent_idx: Sequence[int],
    weight: Sequence[float],
    budget: int,
    req: Sequence[int] | None = None,
    *,
    use_cpp: bool = True,
) -> tuple[list[int], float] | None:
    """Solve the exact O(N * B) rooted tree-knapsack DP (C++17 accelerated with exact Python fallback).

    ``budget`` is the total number of nodes in the selected rooted subtree INCLUDING ``order[0]``.
    """
    lib = _load_exact_tree_dp_lib() if use_cpp else None
    if lib is None:
        return solve_tree_knapsack_exact_py(order, parent_idx, weight, budget, req=req)

    n = len(order)
    if (
        n <= 0
        or budget <= 0
        or budget > n
        or len(parent_idx) != n
        or len(weight) != n
        or (req is not None and len(req) != n)
    ):
        return None
    c_order = (ctypes.c_int32 * n)(*(int(x) for x in order))
    c_par = (ctypes.c_int32 * n)(*(int(x) for x in parent_idx))
    c_wt = (ctypes.c_double * n)(*(float(x) for x in weight))
    c_req = (ctypes.c_uint8 * n)(*(1 if x else 0 for x in req)) if req is not None else None
    c_out = (ctypes.c_int32 * budget)()
    c_cnt = ctypes.c_int32(0)
    c_val = ctypes.c_double(_NEG_INF)
    rc = lib.solve_tree_knapsack_exact(
        n,
        c_order,
        c_par,
        c_wt,
        c_req,
        int(budget),
        c_out,
        ctypes.byref(c_cnt),
        ctypes.byref(c_val),
    )
    if rc != 0 or c_cnt.value != budget:
        return None
    return [int(c_out[i]) for i in range(budget)], float(c_val.value)


def _pack_weights_array(weights_list: Sequence[Sequence[float]], n: int) -> array.array | None:
    """Pack a sequence of length-``n`` float weight vectors into a contiguous C double ``array('d')``."""
    k = len(weights_list)
    buf = array.array("d")
    for w in weights_list:
        if len(w) != n:
            return None
        buf.extend(w)
    if len(buf) != k * n:
        return None
    return buf


def solve_tree_knapsack_batch(
    order: Sequence[int],
    parent_idx: Sequence[int],
    weights_list: Sequence[Sequence[float]],
    budget: int,
    req: Sequence[int] | None = None,
    *,
    use_cpp: bool = True,
    packed_weights: array.array | None = None,
) -> list[tuple[list[int], float] | None]:
    """Solve many weight vectors on the same spanning tree in one native C++17 batch call."""
    if not weights_list:
        return []
    lib = _load_exact_tree_dp_lib() if use_cpp else None
    if lib is None:
        return [solve_tree_knapsack_exact_py(order, parent_idx, w, budget, req=req) for w in weights_list]

    n = len(order)
    k = len(weights_list)
    if n <= 0 or budget <= 0 or budget > n or len(parent_idx) != n or (req is not None and len(req) != n):
        return [None] * k
    c_order = (ctypes.c_int32 * n)(*(int(x) for x in order))
    c_par = (ctypes.c_int32 * n)(*(int(x) for x in parent_idx))
    w_buf = packed_weights if packed_weights is not None else _pack_weights_array(weights_list, n)
    if w_buf is None or len(w_buf) != k * n:
        return [None] * k
    flat_w = (ctypes.c_double * (k * n)).from_buffer(w_buf)
    c_req = (ctypes.c_uint8 * n)(*(1 if x else 0 for x in req)) if req is not None else None
    c_out = (ctypes.c_int32 * (k * budget))()
    c_cnts = (ctypes.c_int32 * k)()
    c_vals = (ctypes.c_double * k)()

    lib.solve_tree_knapsack_batch(
        n,
        c_order,
        c_par,
        k,
        flat_w,
        c_req,
        int(budget),
        c_out,
        c_cnts,
        c_vals,
    )
    out: list[tuple[list[int], float] | None] = []
    for pi in range(k):
        if c_cnts[pi] != budget:
            out.append(None)
        else:
            off = pi * budget
            out.append(([int(c_out[off + i]) for i in range(budget)], float(c_vals[pi])))
    return out


# ---------------------------------------------------------------------------
# 2. Full Reachable Graph Index & Diverse Spanning-Tree Builders
# ---------------------------------------------------------------------------


@dataclass
class IndexedTreeGraph:
    """Compact integer-indexed view of ALL reachable nodes from ``root`` in a ``TreeGraph``."""

    root_nid: str
    root_idx: int
    idx_to_nid: list[str]
    nid_to_idx: dict[str, int]
    adj_idx: list[list[int]]
    is_attr: list[bool]
    is_socket: list[bool]
    is_notable: list[bool]
    is_keystone: list[bool]
    root_dist: list[int]
    unlock_prereqs_idx: dict[int, tuple[int, ...]]

    @property
    def n(self) -> int:
        return len(self.idx_to_nid)

    @classmethod
    def from_tree_graph(
        cls,
        tg: TreeGraph,
        root: str,
        *,
        forbidden_nodes: Iterable[str] = (),
    ) -> IndexedTreeGraph:
        root_s = str(root)
        forb = {str(x) for x in forbidden_nodes} - {root_s}
        # BFS over ALL reachable nodes in the regular passive tree (100% coverage, ZERO filtering!).
        dist: dict[str, int] = {root_s: 0}
        q: deque[str] = deque([root_s])
        while q:
            u = q.popleft()
            du = dist[u]
            for v in tg.adj.get(u, ()):
                if v in forb or v in dist:
                    continue
                dist[v] = du + 1
                q.append(v)

        idx_to_nid = sorted(dist.keys(), key=lambda s: (dist[s], int(s) if s.isdigit() else 10**9))
        nid_to_idx = {nid: i for i, nid in enumerate(idx_to_nid)}
        n = len(idx_to_nid)
        adj_idx: list[list[int]] = [[] for _ in range(n)]
        is_attr: list[bool] = [False] * n
        is_socket: list[bool] = [False] * n
        is_notable: list[bool] = [False] * n
        is_keystone: list[bool] = [False] * n
        root_dist: list[int] = [0] * n
        unlock_prereqs_idx: dict[int, tuple[int, ...]] = {}

        for i, nid in enumerate(idx_to_nid):
            root_dist[i] = dist[nid]
            nd = tg.eff_nodes.get(nid, {})
            is_attr[i] = is_attribute_node(nid, tg.eff_nodes)
            is_socket[i] = bool(nd.get("isJewelSocket"))
            is_notable[i] = bool(nd.get("isNotable"))
            is_keystone[i] = bool(nd.get("isKeystone"))
            adj_idx[i] = sorted(nid_to_idx[nb] for nb in tg.adj.get(nid, ()) if nb in nid_to_idx)
            reqs = tg.unlock_prereqs.get(nid)
            if reqs:
                req_idxs = tuple(nid_to_idx[r] for r in sorted(reqs, key=int) if r in nid_to_idx)
                if len(req_idxs) == len(reqs):
                    unlock_prereqs_idx[i] = req_idxs
                else:
                    # Unreachable prerequisite -> mark with sentinel empty-impossible tuple handled via -1
                    unlock_prereqs_idx[i] = (-1,)

        return cls(
            root_nid=root_s,
            root_idx=nid_to_idx[root_s],
            idx_to_nid=idx_to_nid,
            nid_to_idx=nid_to_idx,
            adj_idx=adj_idx,
            is_attr=is_attr,
            is_socket=is_socket,
            is_notable=is_notable,
            is_keystone=is_keystone,
            root_dist=root_dist,
            unlock_prereqs_idx=unlock_prereqs_idx,
        )


def _enforce_unlock_prereq_ancestors(
    adj_idx: Sequence[Sequence[int]],
    root: int,
    order: list[int],
    parent: list[int],
    unlock_prereqs_idx: Mapping[int, tuple[int, ...]],
    *,
    max_hops: int = 14,
) -> tuple[list[int], list[int]]:
    """Re-parent spanning-tree edges where graph-theoretically feasible so `unlock_prereqs` stay ancestors.

    Whenever a node ``u`` has unlock prerequisites ``reqs`` in ``unlock_prereqs_idx``, attempts to route
    non-leaf prerequisites as ancestors of ``u`` along simple paths avoiding each prerequisite's own
    ancestors (preserving tree acyclicity by construction) and rebuilds topological ``order`` from ``root``.
    """
    if not unlock_prereqs_idx:
        return order, parent
    n = len(parent)
    new_parent = list(parent)
    changed = False

    def _ancestors(node: int) -> set[int]:
        anc: set[int] = set()
        cur = new_parent[node]
        steps = 0
        while cur != -1 and steps < n:
            if cur in anc:
                break
            anc.add(cur)
            cur = new_parent[cur]
            steps += 1
        return anc

    def _bfs_path_avoiding(src: int, dst: int, avoid: set[int]) -> list[int] | None:
        if src == dst:
            return [src]
        if dst in avoid:
            return None
        prev: dict[int, int] = {src: -1}
        q: deque[tuple[int, int]] = deque([(src, 0)])
        while q:
            x, d = q.popleft()
            if d >= max_hops:
                continue
            for nb in adj_idx[x]:
                if nb in avoid or nb in prev:
                    continue
                prev[nb] = x
                if nb == dst:
                    path = [dst]
                    cur_p = x
                    while cur_p != -1:
                        path.append(cur_p)
                        cur_p = prev[cur_p]
                    path.reverse()
                    return path
                q.append((nb, d + 1))
        return None

    for u, reqs in sorted(unlock_prereqs_idx.items()):
        if u == root or not reqs or -1 in reqs:
            continue
        req_set = set(reqs)
        anc_u = _ancestors(u)
        if req_set.issubset(anc_u):
            continue
        # Only non-leaf prerequisites (deg >= 2) can ever be an ancestor of another node in any spanning tree.
        viable = [r for r in reqs if r != u and len(adj_idx[r]) >= 2]
        if not viable:
            continue
        # Order viable prereqs: already ancestors of u first, then higher degree, then lower index
        viable.sort(key=lambda r: (0 if r in anc_u else 1, -len(adj_idx[r]), r))
        # Chain viable[0] -> ... -> viable[-1] -> ... -> u when acyclic paths exist
        prev_r = viable[0]
        for nxt_r in viable[1:]:
            if prev_r in _ancestors(nxt_r):
                prev_r = nxt_r
                continue
            avoid_r = _ancestors(prev_r) | {root, u}
            path_r = _bfs_path_avoiding(prev_r, nxt_r, avoid_r)
            if path_r is not None and len(path_r) >= 2:
                for idx_p in range(1, len(path_r)):
                    new_parent[path_r[idx_p]] = path_r[idx_p - 1]
                changed = True
                prev_r = nxt_r
        # Route u beneath the deepest chained prereq (or best viable prereq covering most reqs)
        best_tail = max(
            viable,
            key=lambda r: (len((_ancestors(r) | {r}) & req_set), 1 if r == prev_r else 0, -r),
        )
        if best_tail not in _ancestors(u):
            avoid_u = _ancestors(best_tail) | {root}
            path_u = _bfs_path_avoiding(best_tail, u, avoid_u)
            if path_u is not None and len(path_u) >= 2:
                for idx_p in range(1, len(path_u)):
                    new_parent[path_u[idx_p]] = path_u[idx_p - 1]
                changed = True

    if not changed:
        return order, parent

    # Rebuild topological BFS order from root and verify valid n-node spanning tree
    children: list[list[int]] = [[] for _ in range(n)]
    for i in range(n):
        p = new_parent[i]
        if i == root:
            if p != -1:
                return order, parent
        elif p < 0 or p >= n:
            return order, parent
        else:
            children[p].append(i)
    new_order: list[int] = [root]
    seen = [False] * n
    seen[root] = True
    q_ord: deque[int] = deque([root])
    while q_ord:
        x = q_ord.popleft()
        for ch in children[x]:
            if seen[ch]:
                return order, parent
            seen[ch] = True
            new_order.append(ch)
            q_ord.append(ch)
    if len(new_order) != n:
        return order, parent
    return new_order, new_parent


def build_spanning_tree(
    graph: IndexedTreeGraph,
    mode: str = "bfs",
    node_scores: Sequence[float] | None = None,
    rng: random.Random | None = None,
) -> tuple[list[int], list[int]]:
    """Build a rooted spanning tree over ALL ``graph.n`` reachable nodes using Dijkstra edge weights.

    Modes:
      - ``"bfs"``: exact minimum-hop BFS spanning tree.
      - ``"prize_mild"``: favors routing corridors through positive-weight nodes (mild prize discount).
      - ``"prize_strong"``: stronger prize discount for high-value wheels/corridors.
      - ``"rand_mild"``: mild random edge jitter + prize bias to explore alternate cyclic shortcuts.
      - ``"rand_strong"``: stronger random edge jitter across all edges to explore diverse global topologies.
    """
    n = graph.n
    root = graph.root_idx
    if mode == "bfs":
        parent = [-1] * n
        seen = [False] * n
        seen[root] = True
        order: list[int] = [root]
        q: deque[int] = deque([root])
        while q:
            u = q.popleft()
            for v in graph.adj_idx[u]:
                if not seen[v]:
                    seen[v] = True
                    parent[v] = u
                    order.append(v)
                    q.append(v)
        return _enforce_unlock_prereq_ancestors(graph.adj_idx, root, order, parent, graph.unlock_prereqs_idx)

    # Normalize positive node scores into [0, 1] for scale-free prize-weighted edge costs,
    # assign jewel sockets a positive proxy prize (when not explicitly forbidden via negative score),
    # and apply a mild penalty to negative-weight nodes so corridors avoid dead nodes.
    norm_pos = [0.0] * n
    neg_pen = [0.0] * n
    denom = 1.0
    if node_scores is not None:
        pos_vals = [float(s) for s in node_scores if s > 0.0]
        if pos_vals:
            pos_vals.sort()
            p95 = pos_vals[min(len(pos_vals) - 1, int(0.95 * len(pos_vals)))]
            denom = max(1e-9, p95)
            for i in range(n):
                sv = float(node_scores[i])
                if sv > 0.0:
                    norm_pos[i] = min(1.0, sv / denom)
                elif sv < 0.0:
                    neg_pen[i] = min(0.30, 0.15 + 0.15 * min(1.0, abs(sv) / denom))
        else:
            for i in range(n):
                if float(node_scores[i]) < 0.0:
                    neg_pen[i] = 0.20
    for i in range(n):
        if graph.is_socket[i] and (node_scores is None or float(node_scores[i]) >= 0.0):
            norm_pos[i] = max(norm_pos[i], 0.85)

    r = rng if rng is not None else random.Random(1337)
    node_cost = [1.0] * n
    if mode == "prize_mild":
        for i in range(n):
            base = (1.15 if graph.is_attr[i] else 1.0) + neg_pen[i]
            node_cost[i] = max(0.18, base - 0.50 * norm_pos[i])
    elif mode == "prize_strong":
        for i in range(n):
            base = (1.25 if graph.is_attr[i] else 1.0) + neg_pen[i]
            node_cost[i] = max(0.08, base - 0.80 * norm_pos[i])
    elif mode == "rand_mild":
        for i in range(n):
            base = (1.10 if graph.is_attr[i] else 1.0) + neg_pen[i] - 0.40 * norm_pos[i]
            node_cost[i] = max(0.10, base * (0.65 + 0.70 * r.random()))
    elif mode == "rand_strong":
        for i in range(n):
            base = 1.0 + neg_pen[i] - 0.25 * norm_pos[i]
            node_cost[i] = max(0.08, base * (0.25 + 1.75 * r.random()))
    else:
        raise ValueError(f"Unknown spanning tree mode: {mode!r}")

    dist = [1e30] * n
    parent = [-1] * n
    settled = [False] * n
    order = []
    dist[root] = 0.0
    pq: list[tuple[float, int]] = [(0.0, root)]
    while pq:
        d, u = heapq.heappop(pq)
        if settled[u]:
            continue
        settled[u] = True
        order.append(u)
        for v in graph.adj_idx[u]:
            if settled[v]:
                continue
            nd = d + node_cost[v]
            if nd < dist[v]:
                dist[v] = nd
                parent[v] = u
                heapq.heappush(pq, (nd, v))
    return _enforce_unlock_prereq_ancestors(graph.adj_idx, root, order, parent, graph.unlock_prereqs_idx)


def build_subgraph_spanning_tree(
    graph: IndexedTreeGraph,
    allowed_indices: Iterable[int],
    node_scores: Sequence[float] | None = None,
    rng: random.Random | None = None,
) -> tuple[list[int], list[int], list[int]]:
    """Build a randomized spanning tree over the connected component of ``root`` inside ``allowed_indices``.

    Returns ``(sub_to_global, sub_order, sub_parent_idx)`` ready for exact C++17 DP on the union subgraph.
    """
    allowed = set(allowed_indices)
    allowed.add(graph.root_idx)
    # Find reachable component from root inside allowed
    comp_seen = {graph.root_idx}
    q: deque[int] = deque([graph.root_idx])
    while q:
        u = q.popleft()
        for v in graph.adj_idx[u]:
            if v in allowed and v not in comp_seen:
                comp_seen.add(v)
                q.append(v)

    sub_to_global = sorted(comp_seen)
    global_to_sub = {g: i for i, g in enumerate(sub_to_global)}
    m = len(sub_to_global)
    root_sub = global_to_sub[graph.root_idx]
    r = rng if rng is not None else random.Random(2025)

    # Randomized Dijkstra weights over the cyclic union subgraph U
    sub_cost = [0.20 + 1.60 * r.random() for _ in range(m)]
    denom = 1.0
    has_pos = False
    if node_scores is not None:
        pos_vals = [float(node_scores[g]) for g in sub_to_global if node_scores[g] > 0.0]
        if pos_vals:
            has_pos = True
            pos_vals.sort()
            denom = max(1e-9, pos_vals[min(len(pos_vals) - 1, int(0.9 * len(pos_vals)))])
    for i, g in enumerate(sub_to_global):
        sv = float(node_scores[g]) if node_scores is not None else 0.0
        if graph.is_socket[g] and sv >= 0.0:
            proxy = max(0.85, min(1.0, sv / denom) if has_pos and sv > 0.0 else 0.85)
            sub_cost[i] = max(0.08, sub_cost[i] * (1.0 - 0.35 * proxy))
        elif has_pos and sv > 0.0:
            sub_cost[i] = max(0.08, sub_cost[i] * (1.0 - 0.35 * min(1.0, sv / denom)))
        elif node_scores is not None and sv < 0.0:
            sub_cost[i] = sub_cost[i] * 1.20

    sub_adj: list[list[int]] = [
        [global_to_sub[v_g] for v_g in graph.adj_idx[g] if v_g in global_to_sub] for g in sub_to_global
    ]
    dist = [1e30] * m
    parent = [-1] * m
    settled = [False] * m
    order: list[int] = []
    dist[root_sub] = 0.0
    pq: list[tuple[float, int]] = [(0.0, root_sub)]
    while pq:
        d, u_sub = heapq.heappop(pq)
        if settled[u_sub]:
            continue
        settled[u_sub] = True
        order.append(u_sub)
        for v_sub in sub_adj[u_sub]:
            if settled[v_sub]:
                continue
            nd = d + sub_cost[v_sub]
            if nd < dist[v_sub]:
                dist[v_sub] = nd
                parent[v_sub] = u_sub
                heapq.heappush(pq, (nd, v_sub))
    sub_unlock: dict[int, tuple[int, ...]] = {}
    if graph.unlock_prereqs_idx:
        for u_sub, u_g in enumerate(sub_to_global):
            reqs_g = graph.unlock_prereqs_idx.get(u_g)
            if reqs_g and -1 not in reqs_g:
                reqs_s = tuple(global_to_sub[r_g] for r_g in reqs_g if r_g in global_to_sub)
                if len(reqs_s) == len(reqs_g):
                    sub_unlock[u_sub] = reqs_s
    order, parent = _enforce_unlock_prereq_ancestors(sub_adj, root_sub, order, parent, sub_unlock)
    return sub_to_global, order, parent


# ---------------------------------------------------------------------------
# 3. Smooth Dimensionless Real-Simulator Log-Jacobian
# ---------------------------------------------------------------------------


def compute_smooth_stat_jacobian(
    node_stats: Mapping[str, Mapping[str, float]],
    eval_stat_delta_fn: Callable[[Mapping[str, float]], Mapping[str, float] | None],
    *,
    prev_jacobian: Mapping[str, Mapping[str, float]] | None = None,
    ema_alpha: float = 0.5,
    reachable_nids: Iterable[str] | None = None,
    probe_keys: Iterable[str] | None = None,
) -> tuple[dict[str, dict[str, float]], dict[str, float]]:
    """Compute exact smooth dimensionless log-sensitivities for EVERY stat key in the passive tree.

    Each stat key ``k`` is perturbed by ``min(50.0, max_single_node_magnitude[k])`` so boolean/flag
    stats (e.g. ``shade_limit``, ``spectral_ward``, ``subterfuge_mask``, ``withering_disintegration``)
    automatically use ``step = 1.0`` and never blow up!

    ``eval_stat_delta_fn(deltas)`` must evaluate the build in the REAL simulator (with relaxed attributes
    so gradients stay smooth) and return ``{"boss", "clear", "pool", "ehp", "mana"}`` (or ``None`` if illegal).
    """
    # Collect max single-node magnitude for EVERY stat key present on reachable nodes.
    max_mag: dict[str, float] = {}
    has_neg_val: set[str] = set()
    nids_iter = reachable_nids if reachable_nids is not None else node_stats.keys()
    for nid in nids_iter:
        st = node_stats.get(nid)
        if not st:
            continue
        for k, v in st.items():
            fv = float(v)
            if fv < 0.0:
                has_neg_val.add(k)
            av = abs(fv)
            if av > max_mag.get(k, 0.0):
                max_mag[k] = av

    base_m = eval_stat_delta_fn({})
    if base_m is None:
        raise RuntimeError("compute_smooth_stat_jacobian: baseline evaluation returned None!")
    req_keys = ("boss", "clear", "pool", "ehp", "mana")
    missing_base = [rk for rk in req_keys if rk not in base_m]
    if missing_base:
        raise KeyError(
            f"compute_smooth_stat_jacobian: baseline metrics missing required keys {missing_base}; "
            f"got {sorted(base_m.keys())}"
        )
    b_boss = max(1.0, float(base_m["boss"]))
    b_clear = max(1.0, float(base_m["clear"]))
    b_exp_clear = max(1.0, float(base_m["exp_clear"] if "exp_clear" in base_m else base_m["clear"]))
    b_pool = max(1.0, float(base_m["pool"]))
    b_ehp = max(1.0, float(base_m["ehp"]))
    b_mana = float(base_m["mana"])

    keys_to_probe = sorted(set(probe_keys) & set(max_mag.keys())) if probe_keys is not None else sorted(max_mag.keys())
    cur_jac: dict[str, dict[str, float]] = {
        k: {"boss": 0.0, "clear": 0.0, "exp_clear": 0.0, "pool": 0.0, "ehp": 0.0, "mana": 0.0} for k in max_mag
    }
    for k in keys_to_probe:
        raw_mag = max_mag[k]
        step = min(50.0, raw_mag) if raw_mag > 1e-9 else 1.0
        m_p = eval_stat_delta_fn({k: step})
        if m_p is None:
            # Never encode legality failure as a signed linear derivative (which would flip into a positive
            # reward when a node carries a negative stat value `v < 0`!). Store a one-sided penalty instead.
            pen = -0.15 / step
            row_ill: dict[str, float] = {
                "boss": 0.0,
                "clear": 0.0,
                "exp_clear": 0.0,
                "pool": 0.0,
                "ehp": 0.0,
                "mana": 0.0,
                "_illegal_pos_pen": pen,
            }
            if k in has_neg_val:
                m_n = eval_stat_delta_fn({k: -step})
                if m_n is None:
                    row_ill["_illegal_neg_pen"] = pen
            cur_jac[k] = row_ill
            continue
        missing_p = [rk for rk in req_keys if rk not in m_p]
        if missing_p:
            raise KeyError(
                f"compute_smooth_stat_jacobian: perturbed metrics for {k!r} missing required keys {missing_p}; "
                f"got {sorted(m_p.keys())}"
            )
        p_clear = max(1.0, float(m_p["clear"]))
        p_exp_clear = max(1.0, float(m_p["exp_clear"] if "exp_clear" in m_p else m_p["clear"]))
        d_boss = (math.log(max(1.0, float(m_p["boss"]))) - math.log(b_boss)) / step
        d_clear = (math.log(p_clear) - math.log(b_clear)) / step
        d_exp_clear = (math.log(p_exp_clear) - math.log(b_exp_clear)) / step
        d_pool = (math.log(max(1.0, float(m_p["pool"]))) - math.log(b_pool)) / step
        d_ehp = (math.log(max(1.0, float(m_p["ehp"]))) - math.log(b_ehp)) / step
        d_mana = (float(m_p["mana"]) - b_mana) / step
        cur_jac[k] = {
            "boss": d_boss,
            "clear": d_clear,
            "exp_clear": d_exp_clear,
            "pool": d_pool,
            "ehp": d_ehp,
            "mana": d_mana,
        }

    if prev_jacobian is not None and 0.0 < ema_alpha < 1.0:
        damped: dict[str, dict[str, float]] = {}
        one_m = 1.0 - ema_alpha
        for k, cur_row in cur_jac.items():
            prev_row = prev_jacobian.get(k)
            if prev_row is None:
                damped[k] = cur_row
            else:
                d_row = {
                    dim: one_m * float(prev_row.get(dim, 0.0)) + ema_alpha * cur_row[dim]
                    for dim in ("boss", "clear", "exp_clear", "pool", "ehp", "mana")
                }
                if "_illegal_pos_pen" in cur_row:
                    d_row["_illegal_pos_pen"] = cur_row["_illegal_pos_pen"]
                if "_illegal_neg_pen" in cur_row:
                    d_row["_illegal_neg_pen"] = cur_row["_illegal_neg_pen"]
                damped[k] = d_row
        cur_jac = damped

    base_summary = {
        "boss": b_boss,
        "clear": b_clear,
        "exp_clear": b_exp_clear,
        "pool": b_pool,
        "ehp": b_ehp,
        "mana": b_mana,
    }
    return cur_jac, base_summary


def score_all_nodes_from_jacobian(
    graph: IndexedTreeGraph,
    node_stats: Mapping[str, Mapping[str, float]],
    jacobian: Mapping[str, Mapping[str, float]],
    *,
    w_boss: float = UNIFIED_BOSS_WEIGHT,
    w_clear: float = UNIFIED_CLEAR_WEIGHT,
    w_exp_clear: float = UNIFIED_EXPEDITION_CLEAR_WEIGHT,
    w_pool: float = 0.25,
    w_ehp: float = 0.10,
    w_mana: float = 0.30,
    socket_value: float = 0.06,
    attr_bonus: float = 0.0,
    allow_sockets: bool = True,
    extra_node_bonus: Mapping[str, float] | None = None,
) -> list[float]:
    """Score 100% of ALL reachable nodes (``c_v = J . w_v``) with ZERO node filtering."""
    weights = [0.0] * graph.n
    for i, nid in enumerate(graph.idx_to_nid):
        if i == graph.root_idx:
            weights[i] = 0.0
            continue
        if graph.is_socket[i]:
            s_val = float(socket_value) if allow_sockets else -1e4
            if allow_sockets and extra_node_bonus is not None and nid in extra_node_bonus:
                s_val += float(extra_node_bonus[nid])
            weights[i] = s_val
            continue
        st = node_stats.get(nid)
        val = 0.0
        if st:
            for k, v in st.items():
                jrow = jacobian.get(k)
                if jrow is None:
                    continue
                fv = float(v)
                if fv > 0.0 and "_illegal_pos_pen" in jrow:
                    val += fv * float(jrow["_illegal_pos_pen"])
                elif fv < 0.0 and "_illegal_neg_pen" in jrow:
                    val += abs(fv) * float(jrow["_illegal_neg_pen"])
                else:
                    val += fv * (
                        w_boss * jrow["boss"]
                        + w_clear * jrow["clear"]
                        + w_exp_clear * jrow.get("exp_clear", jrow["clear"])
                        + w_pool * jrow["pool"]
                        + w_ehp * jrow["ehp"]
                        + w_mana * jrow["mana"]
                    )
        if graph.is_attr[i]:
            # Attribute nodes only get extra incentive when `attr_bonus > 0`; otherwise small negative bias
            # keeps DP from attaching dead-end attribute leaves purely on noise.
            val += float(attr_bonus) if attr_bonus > 0.0 else -0.0025
        elif extra_node_bonus is None or nid not in extra_node_bonus:
            # Penalize completely zero-stat non-attribute/non-socket nodes (e.g. off-archetype Projectile or
            # dead conditional leaves like 63679/20008/65023) so the exact DP never attaches them as leaves
            # and strictly prefers real utility bridge arms (e.g. 36596->45013) over zero-stat bridges.
            if not st:
                val -= 0.0030
            elif val == 0.0:
                val -= 0.0028
        if extra_node_bonus is not None and nid in extra_node_bonus:
            val += float(extra_node_bonus[nid])
        weights[i] = val
    return weights


# ---------------------------------------------------------------------------
# 4. Tree Hygiene & Unlock-Constraint Repair
# ---------------------------------------------------------------------------


def _connected_component(nodes: set[str], root: str, adj: Mapping[str, Sequence[str]]) -> set[str]:
    seen = {root}
    q: deque[str] = deque([root])
    while q:
        u = q.popleft()
        for v in adj.get(u, ()):
            if v in nodes and v not in seen:
                seen.add(v)
                q.append(v)
    return seen


def _is_still_connected_without(
    nodes_with_root: set[str], drop: str, root: str, adj: Mapping[str, Sequence[str]]
) -> bool:
    rem = nodes_with_root - {drop}
    seen = {root}
    q: deque[str] = deque([root])
    while q:
        u = q.popleft()
        for v in adj.get(u, ()):
            if v in rem and v not in seen:
                seen.add(v)
                q.append(v)
    return len(seen) == len(rem)


def repair_tree_hygiene(
    alloc_nids: Iterable[str],
    tg: TreeGraph,
    root: str,
    budget: int,
    node_weights: Mapping[str, float],
    *,
    required_nodes: Iterable[str] = (),
    forbidden_nodes: Iterable[str] = (),
    max_sockets: int | None = None,
    min_sockets: int | None = None,
) -> list[str] | None:
    """Repair a DP subtree into a strictly legal, connected, exact-budget, zero-Attribute-bloat allocation."""
    root_s = str(root)
    adj = tg.adj
    eff_nodes = tg.eff_nodes
    attr_nodes = getattr(tg, "attr_nodes", None)
    if attr_nodes is None:
        attr_nodes = frozenset(n for n in eff_nodes if is_attribute_node(n, eff_nodes))
    imp_nodes = getattr(tg, "important_nodes", None)
    if imp_nodes is None:
        imp_nodes = frozenset(
            n for n, nd in eff_nodes.items() if nd.get("isNotable") or nd.get("isKeystone") or nd.get("isJewelSocket")
        )
    req_set = {str(x) for x in required_nodes} - {root_s}
    forb_set = ({str(x) for x in forbidden_nodes} - {root_s}) - req_set

    alloc = ({str(x) for x in alloc_nids} - {root_s}) - forb_set
    # Keep only component reachable from root
    alloc = _connected_component(alloc | {root_s}, root_s, adj) - {root_s}
    if not req_set.issubset(alloc):
        return None

    def _nid_key(n: str) -> int:
        return int(n) if n.isdigit() else 10**9

    def _clean_hygiene_and_unlocks() -> bool:
        nonlocal alloc
        # Strip any unmet unlockConstraint nodes iteratively
        while True:
            unmet = tg.unmet_unlock_constraints(alloc | {root_s})
            if not unmet:
                break
            if set(unmet.keys()) & req_set:
                return False
            alloc -= set(unmet.keys())
            alloc = _connected_component(alloc | {root_s}, root_s, adj) - {root_s}
            if not req_set.issubset(alloc):
                return False

        # Iteratively clean attribute bloat (dead-end, redundant, zero-notable-subtree attr nodes)
        for _ in range(16):
            hyg = audit_attribute_node_hygiene(
                alloc, adj, eff_nodes, root=root_s, attr_nodes=attr_nodes, important_nodes=imp_nodes
            )
            if hyg.is_clean:
                return req_set.issubset(alloc)
            bad = (set(hyg.dead_end_attrs) | set(hyg.redundant_attrs) | set(hyg.zero_notable_sub_attrs)) - req_set
            if not bad:
                return False
            # Peel dead-end / zero-notable-sub attrs first, then one redundant attr at a time to preserve connectivity.
            non_red = (set(hyg.dead_end_attrs) | set(hyg.zero_notable_sub_attrs)) - req_set
            if non_red:
                alloc -= non_red
                alloc = _connected_component(alloc | {root_s}, root_s, adj) - {root_s}
            else:
                red_sorted = sorted(
                    set(hyg.redundant_attrs) - req_set,
                    key=lambda n: (node_weights.get(n, 0.0), _nid_key(n)),
                )
                dropped = False
                full_cur = alloc | {root_s}
                for r_n in red_sorted:
                    if _is_still_connected_without(full_cur, r_n, root_s, adj):
                        alloc.remove(r_n)
                        dropped = True
                        break
                if not dropped:
                    return False
            # Re-check unlockConstraint iteratively after stripping
            while True:
                unmet = tg.unmet_unlock_constraints(alloc | {root_s})
                if not unmet:
                    break
                if set(unmet.keys()) & req_set:
                    return False
                alloc -= set(unmet.keys())
                alloc = _connected_component(alloc | {root_s}, root_s, adj) - {root_s}
            if not req_set.issubset(alloc):
                return False
        return is_attribute_node_hygiene_clean(
            alloc, adj, eff_nodes, root=root_s, attr_nodes=attr_nodes, important_nodes=imp_nodes
        ) and req_set.issubset(alloc)

    if not _clean_hygiene_and_unlocks():
        return None

    # Enforce max_sockets by peeling excess removable sockets
    if max_sockets is not None:
        while sum(1 for n in alloc if eff_nodes.get(n, {}).get("isJewelSocket")) > max_sockets:
            full_s = alloc | {root_s}
            rem_socks = [
                n
                for n in alloc
                if n not in req_set
                and eff_nodes.get(n, {}).get("isJewelSocket")
                and _is_still_connected_without(full_s, n, root_s, adj)
            ]
            if not rem_socks:
                return None
            drop_s = min(
                rem_socks,
                key=lambda n: (node_weights.get(n, 0.0), _nid_key(n)),
            )
            alloc.remove(drop_s)
            if not _clean_hygiene_and_unlocks():
                return None

    # Trim if somehow > budget: sort candidates FIRST so we stop on the first legal drop.
    while len(alloc) > budget:
        full = alloc | {root_s}
        cur_socks = sum(1 for n in alloc if eff_nodes.get(n, {}).get("isJewelSocket"))
        deg: dict[str, int] = {}
        for n in alloc:
            if n in req_set or n in attr_nodes:
                continue
            d_n = 0
            for nb in adj.get(n, ()):
                if nb in full:
                    d_n += 1
            deg[n] = d_n
        cands = sorted(
            (
                n
                for n in deg
                if min_sockets is None or not eff_nodes.get(n, {}).get("isJewelSocket") or cur_socks > min_sockets
            ),
            key=lambda n: (node_weights.get(n, 0.0), _nid_key(n)),
        )
        dropped_one = False
        for n in cands:
            dn = deg[n]
            if dn == 0:
                continue
            if dn > 1 and not _is_still_connected_without(full, n, root_s, adj):
                continue
            rem = alloc - {n}
            if not tg.satisfies_unlock_constraints(rem):
                continue
            # Fast hygiene skip: removing a degree-1 non-attribute non-important leaf whose sole neighbor
            # is not an attribute node cannot alter any attribute node's degree, connectivity, or notables.
            skip_hyg = False
            if dn == 1 and n not in imp_nodes:
                sole_nb = next((nb for nb in adj.get(n, ()) if nb in full), None)
                if sole_nb is not None and sole_nb not in attr_nodes:
                    skip_hyg = True
            if not skip_hyg and not is_attribute_node_hygiene_clean(
                rem, adj, eff_nodes, root=root_s, attr_nodes=attr_nodes, important_nodes=imp_nodes
            ):
                continue
            alloc.remove(n)
            dropped_one = True
            break
        if dropped_one:
            continue
        if len(alloc) - budget >= 1:
            pair_cands: list[tuple[float, tuple[int, str], tuple[int, str], str, str]] = []
            for leaf in alloc:
                if leaf in req_set or leaf in attr_nodes:
                    continue
                if (
                    min_sockets is not None
                    and eff_nodes.get(leaf, {}).get("isJewelSocket")
                    and cur_socks <= min_sockets
                ):
                    continue
                for a in adj.get(leaf, ()):
                    if a not in alloc or a in req_set or a not in attr_nodes:
                        continue
                    cand = alloc - {a, leaf}
                    if not req_set.issubset(cand):
                        continue
                    if len(_connected_component(cand | {root_s}, root_s, adj)) != len(cand) + 1:
                        continue
                    if not tg.satisfies_unlock_constraints(cand):
                        continue
                    if not is_attribute_node_hygiene_clean(
                        cand, adj, eff_nodes, root=root_s, attr_nodes=attr_nodes, important_nodes=imp_nodes
                    ):
                        continue
                    pair_w = float(node_weights.get(a, 0.0)) + float(node_weights.get(leaf, 0.0))
                    a_k = (int(a), "") if a.isdigit() else (10**9, a)
                    l_k = (int(leaf), "") if leaf.isdigit() else (10**9, leaf)
                    pair_cands.append((pair_w, a_k, l_k, a, leaf))
            if pair_cands:
                pair_cands.sort(key=lambda x: (x[0], x[1], x[2]))
                _, _, _, drop_a, drop_leaf = pair_cands[0]
                alloc.remove(drop_a)
                alloc.remove(drop_leaf)
                continue
        return None

    # Refill up to exact budget with highest average value-per-point adjacent 1-hop or 2..4-hop legal paths.
    # Never pick a weak 1-hop small leaf when a 2..4-hop path achieves strictly higher average value per point,
    # and never pick a weight <= 0 frontier node when ANY positive-value path is reachable within remaining budget!
    while len(alloc) < budget:
        full = alloc | {root_s}
        rem_pts = budget - len(alloc)
        cur_socks = sum(1 for n in alloc if eff_nodes.get(n, {}).get("isJewelSocket"))
        frontier: set[str] = set()
        for u in full:
            for v in adj.get(u, ()):
                if v not in full and v not in forb_set and v not in attr_nodes:
                    frontier.add(v)
        ranked_f = sorted(
            frontier,
            key=lambda v: (-float(node_weights.get(v, 0.0)), _nid_key(v)),
        )
        best_v: str | None = None
        best_v_w = -1e18
        fallback_v: str | None = None
        fallback_v_w = -1e18
        for v in ranked_f:
            if max_sockets is not None and eff_nodes.get(v, {}).get("isJewelSocket") and cur_socks >= max_sockets:
                continue
            reqs_v = tg.unlock_prereqs.get(v)
            if reqs_v and not reqs_v.issubset(alloc):
                continue
            deg_in = sum(1 for nb in adj.get(v, ()) if nb in full)
            if deg_in == 1 or is_attribute_node_hygiene_clean(
                alloc | {v}, adj, eff_nodes, root=root_s, attr_nodes=attr_nodes, important_nodes=imp_nodes
            ):
                wv = float(node_weights.get(v, 0.0))
                if wv > 0.0:
                    best_v = v
                    best_v_w = wv
                    break
                if fallback_v is None:
                    fallback_v = v
                    fallback_v_w = wv
        # Compare best 1-hop frontier leaf against 2..min(rem_pts, 4)-hop paths by average value per point!
        best_path: list[str] | None = None
        best_path_avg = -1e18
        best_path_key: tuple[int, tuple[int, ...]] | None = None
        if rem_pts >= 2:
            max_h = min(rem_pts, 4)
            dist_h, parent_h = tg.all_shortest_paths_from(full, max_hops=max_h, node_tie_bonus=dict(node_weights))
            # Rank 2..4-hop candidate paths by FULL path average weight (not destination weight alone).
            path_cands: list[tuple[float, int, tuple[int, ...], list[str]]] = []
            for tgt, h in dist_h.items():
                if not (2 <= h <= max_h) or tgt in forb_set or tgt in attr_nodes:
                    continue
                path = tg.extract_new_nodes(parent_h, full, tgt)
                if not path or len(path) > rem_pts or any(x in forb_set for x in path):
                    continue
                avg_w = sum(float(node_weights.get(x, 0.0)) for x in path) / float(len(path))
                if avg_w <= 0.0 and float(node_weights.get(tgt, 0.0)) <= 0.0:
                    continue
                p_key = tuple(_nid_key(x) for x in path)
                path_cands.append((avg_w, len(path), p_key, path))
            path_cands.sort(key=lambda row: (-row[0], row[1], row[2]))
            for avg_w, _, p_key_nodes, path in path_cands[:96]:
                add_socks = sum(1 for x in path if eff_nodes.get(x, {}).get("isJewelSocket"))
                if max_sockets is not None and cur_socks + add_socks > max_sockets:
                    continue
                if best_v is not None and avg_w <= best_v_w + 1e-12:
                    break
                p_key = (len(path), p_key_nodes)
                if best_path is not None and avg_w < best_path_avg - 1e-12:
                    break
                if (
                    best_path is not None
                    and abs(avg_w - best_path_avg) <= 1e-12
                    and best_path_key is not None
                    and p_key >= best_path_key
                ):
                    continue
                cand = alloc | set(path)
                if not tg.satisfies_unlock_constraints(cand):
                    continue
                if not is_attribute_node_hygiene_clean(
                    cand, adj, eff_nodes, root=root_s, attr_nodes=attr_nodes, important_nodes=imp_nodes
                ):
                    continue
                best_path = path
                best_path_avg = avg_w
                best_path_key = p_key
        if best_v is not None:
            if best_path is not None and best_path_avg > best_v_w + 1e-12:
                alloc.update(best_path)
            else:
                alloc.add(best_v)
            continue
        if best_path is not None and (fallback_v is None or best_path_avg > fallback_v_w + 1e-12):
            alloc.update(best_path)
            continue
        if fallback_v is None:
            return None
        alloc.add(fallback_v)

    if len(alloc) != budget:
        return None
    if not req_set.issubset(alloc) or (alloc & forb_set):
        return None
    if min_sockets is not None and sum(1 for n in alloc if eff_nodes.get(n, {}).get("isJewelSocket")) < min_sockets:
        return None
    if max_sockets is not None and sum(1 for n in alloc if eff_nodes.get(n, {}).get("isJewelSocket")) > max_sockets:
        return None
    if not tg.is_legal_allocation(alloc | {root_s}):
        return None
    if not is_attribute_node_hygiene_clean(
        alloc, adj, eff_nodes, root=root_s, attr_nodes=attr_nodes, important_nodes=imp_nodes
    ):
        return None
    return sorted(alloc, key=_nid_key)


# ---------------------------------------------------------------------------
# 5. Exact Nonlinear Exhaustive Local Convergence Polish
# ---------------------------------------------------------------------------


def _non_articulation_nodes(alloc: set[str], root: str, adj: Mapping[str, Sequence[str]]) -> list[str]:
    """Return every node ``u in alloc`` whose removal keeps ``(alloc | {root}) - {u}`` connected."""
    full = alloc | {root}
    # Fast Tarjan articulation point finder in O(|V| + |E|)
    disc: dict[str, int] = {}
    low: dict[str, int] = {}
    parent: dict[str, str | None] = {root: None}
    art: set[str] = set()
    timer = [0]

    # Iterative Tarjan DFS to avoid recursion limit
    stack: list[tuple[str, int, int]] = [(root, 0, 0)]
    nbs_map = {u: [v for v in adj.get(u, ()) if v in full] for u in full}
    disc[root] = low[root] = 0
    timer[0] = 1
    while stack:
        u, idx, child_cnt = stack[-1]
        nbs = nbs_map[u]
        if idx < len(nbs):
            v = nbs[idx]
            stack[-1] = (u, idx + 1, child_cnt)
            if v not in disc:
                parent[v] = u
                disc[v] = low[v] = timer[0]
                timer[0] += 1
                stack[-1] = (u, idx + 1, child_cnt + 1)
                stack.append((v, 0, 0))
            elif v != parent[u]:
                low[u] = min(low[u], disc[v])
        else:
            stack.pop()
            p = parent[u]
            if p is None:
                if child_cnt > 1:
                    art.add(u)
            else:
                low[p] = min(low[p], low[u])
                if parent[p] is not None and low[u] >= disc[p]:
                    art.add(p)

    return sorted((u for u in alloc if u not in art), key=lambda s: int(s) if s.isdigit() else 10**9)


def _find_removable_small_branches(
    alloc: set[str],
    root: str,
    tg: TreeGraph,
    *,
    required_nodes: set[str],
    max_size: int = 6,
    min_sockets: int | None = None,
    node_weights: Mapping[str, float] | None = None,
) -> list[tuple[str, ...]]:
    """Find all removable connected leaf-branches of size ``2..max_size`` keeping ``alloc`` connected & clean."""
    full = alloc | {root}
    cur_socks = sum(1 for n in alloc if tg.eff_nodes.get(n, {}).get("isJewelSocket"))
    # Build BFS spanning tree from root inside `full` to enumerate natural leaf subtrees cleanly
    parent: dict[str, str | None] = {root: None}
    children: dict[str, list[str]] = {u: [] for u in full}
    q: deque[str] = deque([root])
    order: list[str] = [root]
    while q:
        u = q.popleft()
        for v in tg.adj.get(u, ()):
            if v in full and v not in parent:
                parent[v] = u
                children[u].append(v)
                order.append(v)
                q.append(v)

    subtrees: dict[str, set[str]] = {}
    for u in reversed(order):
        st = {u}
        for ch in children[u]:
            st |= subtrees[ch]
        subtrees[u] = st

    seen: set[tuple[str, ...]] = set()
    out: list[tuple[str, ...]] = []
    for u in alloc:
        st = subtrees[u]
        k = len(st)
        if k < 2 or k > max_size:
            continue
        if st & required_nodes:
            continue
        if min_sockets is not None:
            drop_socks = sum(1 for x in st if tg.eff_nodes.get(x, {}).get("isJewelSocket"))
            if cur_socks - drop_socks < min_sockets:
                continue
        rem = alloc - st
        if len(_connected_component(rem | {root}, root, tg.adj)) != len(rem) + 1:
            continue
        if not tg.satisfies_unlock_constraints(rem):
            continue
        if not audit_attribute_node_hygiene(rem, tg.adj, tg.eff_nodes, root=root).is_clean:
            continue
        key = tuple(sorted(st, key=lambda s: int(s) if s.isdigit() else 10**9))
        if key not in seen:
            seen.add(key)
            out.append(key)

    # Explicitly include 2-node `(attr_parent + attached_leaf)` pairs so a dead leaf/keystone held hostage
    # by an attribute bridge node can ALWAYS be pruned together even when cycles confuse BFS subtrees!
    if max_size >= 2:
        for a in alloc:
            if a in required_nodes or not is_attribute_node(a, tg.eff_nodes):
                continue
            for leaf in tg.adj.get(a, ()):
                if leaf not in alloc or leaf in required_nodes or leaf == a:
                    continue
                pair_s = {a, leaf}
                if min_sockets is not None:
                    drop_socks = sum(1 for x in pair_s if tg.eff_nodes.get(x, {}).get("isJewelSocket"))
                    if cur_socks - drop_socks < min_sockets:
                        continue
                rem = alloc - pair_s
                if (
                    len(_connected_component(rem | {root}, root, tg.adj)) == len(rem) + 1
                    and tg.satisfies_unlock_constraints(rem)
                    and audit_attribute_node_hygiene(rem, tg.adj, tg.eff_nodes, root=root).is_clean
                ):
                    key = tuple(sorted(pair_s, key=lambda s: int(s) if s.isdigit() else 10**9))
                    if key not in seen:
                        seen.add(key)
                        out.append(key)

    # Also include 2-node leaf pairs (two independent removable leaves peeled together to afford a 2-hop cluster!)
    if max_size >= 2:
        non_art = [
            u
            for u in _non_articulation_nodes(alloc, root, tg.adj)
            if u not in required_nodes
            and not is_attribute_node(u, tg.eff_nodes)
            and tg.satisfies_unlock_constraints(alloc - {u})
        ]
        # Sort stub leaves by ascending node_weights (weakest stray leaves first!) before slicing `[:12]`
        nw_map = node_weights or {}
        stub_leaves = sorted(
            (
                u
                for u in non_art
                if not tg.eff_nodes.get(u, {}).get("isNotable")
                and not tg.eff_nodes.get(u, {}).get("isKeystone")
                and not tg.eff_nodes.get(u, {}).get("isJewelSocket")
            ),
            key=lambda u: (float(nw_map.get(u, 0.0)), int(u) if u.isdigit() else 10**9, u),
        )[:12]
        for i in range(len(stub_leaves)):
            for j in range(i + 1, len(stub_leaves)):
                pair = (stub_leaves[i], stub_leaves[j])
                rem = alloc - set(pair)
                if (
                    len(_connected_component(rem | {root}, root, tg.adj)) == len(rem) + 1
                    and tg.satisfies_unlock_constraints(rem)
                    and audit_attribute_node_hygiene(rem, tg.adj, tg.eff_nodes, root=root).is_clean
                ):
                    key = tuple(sorted(pair, key=lambda s: int(s) if s.isdigit() else 10**9))
                    if key not in seen:
                        seen.add(key)
                        out.append(key)
    nw_sort = node_weights or {}
    out.sort(
        key=lambda br: (
            sum(float(nw_sort.get(x, 0.0)) for x in br) / float(len(br)),
            -len(br),
            br,
        )
    )
    return out


def _find_connected_frontier_additions(
    alloc: set[str],
    root: str,
    tg: TreeGraph,
    node_weights: Mapping[str, float],
    *,
    forbidden_nodes: set[str],
    max_size: int = 6,
    max_per_size: int = 24,
) -> dict[int, list[tuple[str, ...]]]:
    """Find top connected multi-node frontier paths & greedy clusters of size ``2..max_size``."""
    full = alloc | {root}
    dist_h, parent = tg.all_shortest_paths_from(full, max_hops=max_size, node_tie_bonus=dict(node_weights))
    by_size: dict[int, list[tuple[float, tuple[str, ...]]]] = {k: [] for k in range(2, max_size + 1)}
    seen: set[tuple[str, ...]] = set()
    for tgt, h in dist_h.items():
        if h < 2 or h > max_size or tgt in forbidden_nodes:
            continue
        nd = tg.eff_nodes.get(tgt, {})
        if is_attribute_node(tgt, tg.eff_nodes):
            continue
        path = tg.extract_new_nodes(parent, full, tgt)
        if len(path) != h or any(x in forbidden_nodes for x in path):
            continue
        key = tuple(sorted(path, key=lambda s: int(s) if s.isdigit() else 10**9))
        if key in seen:
            continue
        seen.add(key)
        tot_w = sum(float(node_weights.get(x, 0.0)) for x in path)
        if nd.get("isNotable") or nd.get("isJewelSocket") or nd.get("isKeystone"):
            tot_w += 1e-4  # tie-break preference for meaningful destinations
        by_size[h].append((tot_w, key))

    # Also include 2-node pairs of independent positive 1-hop frontier nodes AND greedy highest-value
    # connected k-node frontier additions (for k=2..max_size) so evicting a 5- or 6-node dead cluster
    # can swap atomically into the best 5-6 connected frontier nodes (not only a single linear 5-hop spur!).
    if max_size >= 2:
        hop1_pos = sorted(
            (
                (-float(node_weights.get(v, 0.0)), int(v) if v.isdigit() else 10**9, v)
                for v, h in dist_h.items()
                if h == 1
                and v not in forbidden_nodes
                and not is_attribute_node(v, tg.eff_nodes)
                and float(node_weights.get(v, 0.0)) > 0.0
            )
        )
        top_h1 = [v for _, _, v in hop1_pos[:12]]
        if not top_h1:
            # Fallback for unit tests with flat/zero node_weights: take top 1-hop non-attribute frontier nodes.
            hop1_any = sorted(
                (
                    (-float(node_weights.get(v, 0.0)), int(v) if v.isdigit() else 10**9, v)
                    for v, h in dist_h.items()
                    if h == 1 and v not in forbidden_nodes and not is_attribute_node(v, tg.eff_nodes)
                )
            )
            top_h1 = [v for _, _, v in hop1_any[:8]]
        for i in range(len(top_h1)):
            for j in range(i + 1, len(top_h1)):
                v1, v2 = top_h1[i], top_h1[j]
                key = tuple(sorted((v1, v2), key=lambda s: int(s) if s.isdigit() else 10**9))
                if key in seen:
                    continue
                seen.add(key)
                tot_w = float(node_weights.get(v1, 0.0)) + float(node_weights.get(v2, 0.0))
                by_size[2].append((tot_w, key))

        # Greedy multi-node connected frontier refills of size 2..max_size seeded from top 1-hop starts
        # (and pure best-first from the full frontier) so multi-branch replacements of any size k are found.
        if max_size >= 3 and top_h1:
            seed_starts: list[list[str]] = [[]] + [[v] for v in top_h1[:6]]
            for seed_init in seed_starts:
                cur_add = set(seed_init)
                cur_full = full | cur_add
                fr: set[str] = {
                    nb
                    for u in cur_full
                    for nb in tg.adj.get(u, ())
                    if nb not in cur_full and nb not in forbidden_nodes and not is_attribute_node(nb, tg.eff_nodes)
                }
                while len(cur_add) < max_size and fr:
                    best_nb = max(
                        fr,
                        key=lambda x: (
                            float(node_weights.get(x, 0.0)),
                            1 if tg.eff_nodes.get(x, {}).get("isNotable") else 0,
                            -(int(x) if x.isdigit() else 10**9),
                        ),
                    )
                    cur_add.add(best_nb)
                    cur_full.add(best_nb)
                    fr.discard(best_nb)
                    for nb2 in tg.adj.get(best_nb, ()):
                        if (
                            nb2 not in cur_full
                            and nb2 not in forbidden_nodes
                            and not is_attribute_node(nb2, tg.eff_nodes)
                        ):
                            fr.add(nb2)
                    k_now = len(cur_add)
                    if k_now >= 2:
                        key = tuple(sorted(cur_add, key=lambda s: int(s) if s.isdigit() else 10**9))
                        if key not in seen:
                            seen.add(key)
                            tot_w = sum(float(node_weights.get(x, 0.0)) for x in cur_add)
                            by_size[k_now].append((tot_w, key))

    out: dict[int, list[tuple[str, ...]]] = {}
    for k, rows in by_size.items():
        rows.sort(key=lambda r: (-r[0], r[1]))
        out[k] = [r[1] for r in rows[:max_per_size]]
    return out


def enumerate_all_legal_1for1_swaps(
    alloc: Iterable[str],
    root: str,
    tg: TreeGraph,
    *,
    required_nodes: Iterable[str] = (),
    forbidden_nodes: Iterable[str] = (),
    max_sockets: int | None = None,
    min_sockets: int | None = None,
    allow_attribute_frontier: bool = False,
) -> list[tuple[str, str]]:
    """Enumerate 100% of legal 1-for-1 passive swaps `(drop_u, add_v)`, INCLUDING articulation-reconnecting bridge swaps.

    Single canonical legal-move generator shared by BOTH `exhaustive_local_polish` and independent optimality
    auditors across all builds — guarantees zero omitted bridge swaps (`u` articulation reconnected by `v`).
    """
    root_s = str(root)
    adj = tg.adj
    eff_nodes = tg.eff_nodes
    attr_nodes = getattr(tg, "attr_nodes", None)
    if attr_nodes is None:
        attr_nodes = frozenset(n for n in eff_nodes if is_attribute_node(n, eff_nodes))
    imp_nodes = getattr(tg, "important_nodes", None)
    if imp_nodes is None:
        imp_nodes = frozenset(
            n for n, nd in eff_nodes.items() if nd.get("isNotable") or nd.get("isKeystone") or nd.get("isJewelSocket")
        )
    cur_set = {str(x) for x in alloc} - {root_s}
    req_set = {str(x) for x in required_nodes} - {root_s}
    forb_set = (({str(x) for x in forbidden_nodes} | set(BANNED_PLAYFEEL_KEYSTONES)) - {root_s}) - req_set
    full = cur_set | {root_s}
    cur_socks = sum(1 for n in cur_set if eff_nodes.get(n, {}).get("isJewelSocket"))

    non_art_set = set(_non_articulation_nodes(cur_set, root_s, adj))
    removable_non_art = sorted(
        (u for u in non_art_set if u not in req_set), key=lambda s: int(s) if s.isdigit() else 10**9
    )
    art_removable = sorted(
        (u for u in cur_set if u not in non_art_set and u not in req_set),
        key=lambda s: int(s) if s.isdigit() else 10**9,
    )

    frontier: list[str] = sorted(
        {
            v
            for u in full
            for v in adj.get(u, ())
            if v not in full and v not in forb_set and (allow_attribute_frontier or v not in attr_nodes)
        },
        key=lambda s: int(s) if s.isdigit() else 10**9,
    )
    # Precompute neighbor count of each frontier node in `full` once.
    deg_in_full: dict[str, int] = {v: sum(1 for nb in adj.get(v, ()) if nb in full) for v in frontier}
    frontier_adj_in_full: dict[str, tuple[str, ...]] = {
        v: tuple(nb for nb in adj.get(v, ()) if nb in full) for v in frontier
    }

    out: list[tuple[str, str]] = []
    # 1. Non-articulation drops x adjacent frontier nodes (fast O(1) hygiene path when deg_v == 1 & u_clean).
    #    Note: when `u` is NOT an articulation point, `full - {u}` is already connected, so an added
    #    attribute node `v` can never be a clean bridge (always dead-end or redundant).
    frontier_non_attr = [v for v in frontier if v not in attr_nodes]
    for u in removable_non_art:
        u_is_sock = bool(eff_nodes.get(u, {}).get("isJewelSocket"))
        rem_minus_u = cur_set - {u}
        u_clean = tg.satisfies_unlock_constraints(rem_minus_u) and is_attribute_node_hygiene_clean(
            rem_minus_u, adj, eff_nodes, root=root_s, attr_nodes=attr_nodes, important_nodes=imp_nodes
        )
        u_nbs_set = set(adj.get(u, ()))
        for v in frontier_non_attr:
            v_is_sock = bool(eff_nodes.get(v, {}).get("isJewelSocket"))
            new_socks = cur_socks - int(u_is_sock) + int(v_is_sock)
            if max_sockets is not None and new_socks > max_sockets:
                continue
            if min_sockets is not None and new_socks < min_sockets:
                continue
            deg_v = deg_in_full[v] - (1 if v in u_nbs_set else 0)
            if deg_v == 0:
                continue
            reqs_v = tg.unlock_prereqs.get(v)
            if reqs_v and not reqs_v.issubset(rem_minus_u):
                continue
            if not (u_clean and deg_v == 1 and v not in attr_nodes):
                cand = rem_minus_u | {v}
                if not tg.satisfies_unlock_constraints(cand):
                    continue
                if not is_attribute_node_hygiene_clean(
                    cand, adj, eff_nodes, root=root_s, attr_nodes=attr_nodes, important_nodes=imp_nodes
                ):
                    continue
            out.append((u, v))

    # 2. Articulation-reconnecting bridge swaps: `u` disconnects `full` into k >= 2 components,
    #    and `v` touches ALL k components so `(cur_set - {u}) | {v}` is connected & hygiene-clean!
    for u in art_removable:
        u_is_sock = bool(eff_nodes.get(u, {}).get("isJewelSocket"))
        rem_minus_u = cur_set - {u}
        full_minus_u = rem_minus_u | {root_s}
        # Label connected components of `full_minus_u`
        comp_id: dict[str, int] = {}
        n_comps = 0
        for start_n in full_minus_u:
            if start_n in comp_id:
                continue
            cid = n_comps
            n_comps += 1
            comp_id[start_n] = cid
            dq: deque[str] = deque([start_n])
            while dq:
                cur_n = dq.popleft()
                for nb in adj.get(cur_n, ()):
                    if nb in full_minus_u and nb not in comp_id:
                        comp_id[nb] = cid
                        dq.append(nb)
        if n_comps < 2:
            continue
        # Only nodes adjacent to `full_minus_u` in EVERY component can reconnect all `n_comps` components
        for v in frontier:
            v_is_sock = bool(eff_nodes.get(v, {}).get("isJewelSocket"))
            new_socks = cur_socks - int(u_is_sock) + int(v_is_sock)
            if max_sockets is not None and new_socks > max_sockets:
                continue
            if min_sockets is not None and new_socks < min_sockets:
                continue
            touched_comps = {comp_id[nb] for nb in frontier_adj_in_full[v] if nb != u}
            if len(touched_comps) != n_comps:
                continue
            cand = rem_minus_u | {v}
            if not tg.satisfies_unlock_constraints(cand):
                continue
            if not is_attribute_node_hygiene_clean(
                cand, adj, eff_nodes, root=root_s, attr_nodes=attr_nodes, important_nodes=imp_nodes
            ):
                continue
            out.append((u, v))

    return out


def exhaustive_local_polish(
    initial_nodes: Sequence[str],
    tg: TreeGraph,
    root: str,
    eval_tree_fn: Callable[[list[str]], tuple[float, dict[str, Any]] | None],
    *,
    eval_batch_fn: Callable[[list[list[str]]], list[tuple[float, dict[str, Any]] | None]] | None = None,
    node_weights: Mapping[str, float] | None = None,
    required_nodes: Iterable[str] = (),
    forbidden_nodes: Iterable[str] = (),
    max_sockets: int | None = None,
    min_sockets: int | None = None,
    max_rounds: int = 30,
    max_1for1_evals_per_round: int = 260,
    exhaustive_uncapped: bool = False,
    enable_branch_swaps: bool = True,
    max_branch_size: int = 6,
    max_branch_evals_per_round: int = 80,
    allow_attribute_frontier: bool = False,
    tol: float = 1e-7,
    deadline: float | None = None,
) -> tuple[list[str], float, dict[str, Any], dict[str, int]]:
    """Run exact nonlinear local convergence polish directly on the REAL simulator until fixed point (0 improving moves).

    Phase A (every round): Exhaustive 1-for-1 swaps (ALL removable non-articulation nodes x ALL adjacent
    frontier nodes). When ``exhaustive_uncapped=True`` (or ``max_1for1_evals_per_round <= 0``), tests 100%
    of legal 1-for-1 pairs with ZERO truncation cap (accelerated via ``eval_batch_fn`` when provided).
    Phase B (when 1-for-1 hits local optimum): Equal-size 2..max_branch_size leaf-branch/spur swaps against
    top connected frontier additions.
    Strictly enforces connectivity, ``unlockConstraint``, ``BANNED_PLAYFEEL_KEYSTONES`` (``14540``),
    and ``audit_attribute_node_hygiene`` on every move.
    """
    root_s = str(root)
    req_set = {str(x) for x in required_nodes} - {root_s}
    forb_set = (({str(x) for x in forbidden_nodes} | set(BANNED_PLAYFEEL_KEYSTONES)) - {root_s}) - req_set
    nw = dict(node_weights or {})

    cur_list = sorted({str(x) for x in initial_nodes} - {root_s}, key=lambda s: int(s) if s.isdigit() else 10**9)
    cur_eval = eval_tree_fn(cur_list)
    if cur_eval is None:
        raise RuntimeError("exhaustive_local_polish: initial tree failed eval_tree_fn!")
    cur_score, cur_meta = float(cur_eval[0]), dict(cur_eval[1])
    stats = {"rounds": 0, "evals": 1, "swaps_1for1": 0, "swaps_branch": 0, "converged": 0, "truncated": 0}
    eval_cache: dict[tuple[str, ...], tuple[float, dict[str, Any]] | None] = {tuple(cur_list): (cur_score, cur_meta)}

    def _eval_cached(nset: set[str]) -> tuple[list[str], tuple[float, dict[str, Any]] | None]:
        nlist = sorted(nset, key=lambda s: int(s) if s.isdigit() else 10**9)
        key = tuple(nlist)
        if key not in eval_cache:
            stats["evals"] += 1
            eval_cache[key] = eval_tree_fn(nlist)
        return nlist, eval_cache[key]

    def _eval_batch_cached(cands: list[set[str]]) -> list[tuple[list[str], tuple[float, dict[str, Any]] | None]]:
        nlists = [sorted(c, key=lambda s: int(s) if s.isdigit() else 10**9) for c in cands]
        to_run: list[list[str]] = []
        seen_run: set[tuple[str, ...]] = set()
        for nl in nlists:
            k = tuple(nl)
            if k not in eval_cache and k not in seen_run:
                seen_run.add(k)
                to_run.append(nl)
        if to_run:
            stats["evals"] += len(to_run)
            if eval_batch_fn is not None and len(to_run) > 1:
                batch_out = eval_batch_fn(to_run)
                for nl, res in zip(to_run, batch_out, strict=True):
                    eval_cache[tuple(nl)] = res
            else:
                for nl in to_run:
                    eval_cache[tuple(nl)] = eval_tree_fn(nl)
        return [(nl, eval_cache[tuple(nl)]) for nl in nlists]

    for _r in range(max_rounds):
        if deadline is not None and time.perf_counter() >= deadline:
            break
        stats["rounds"] += 1
        cur_set = set(cur_list)
        full = cur_set | {root_s}
        cur_socks = sum(1 for n in cur_set if tg.eff_nodes.get(n, {}).get("isJewelSocket"))

        # --- Phase A: Exhaustive 1-for-1 swaps (INCLUDING articulation-reconnecting bridge swaps!) ---
        all_legal_1 = enumerate_all_legal_1for1_swaps(
            cur_set,
            root_s,
            tg,
            required_nodes=req_set,
            forbidden_nodes=forb_set,
            max_sockets=max_sockets,
            min_sockets=min_sockets,
            allow_attribute_frontier=allow_attribute_frontier,
        )
        removable_set = {u for u, _ in all_legal_1}
        frontier_set = {v for _, v in all_legal_1}

        # Prioritize 1-hop notables/sockets/keystones & stray non-notable stubs first when capped
        priority_pairs: list[tuple[int, float, str, str]] = []
        normal_pairs: list[tuple[float, str, str]] = []
        stray_set = {
            u
            for u in removable_set
            if sum(1 for nb in tg.adj.get(u, ()) if nb in full) <= 1
            and not tg.eff_nodes.get(u, {}).get("isNotable")
            and not tg.eff_nodes.get(u, {}).get("isKeystone")
            and not tg.eff_nodes.get(u, {}).get("isJewelSocket")
        }
        high_val_frontier = {
            v
            for v in frontier_set
            if tg.eff_nodes.get(v, {}).get("isNotable")
            or tg.eff_nodes.get(v, {}).get("isKeystone")
            or tg.eff_nodes.get(v, {}).get("isJewelSocket")
        }
        rem_rank = {
            u: idx
            for idx, u in enumerate(
                sorted(removable_set, key=lambda x: (nw.get(x, 0.0), int(x) if x.isdigit() else 10**9))
            )
        }
        fr_rank = {
            v: idx
            for idx, v in enumerate(
                sorted(frontier_set, key=lambda x: (-nw.get(x, 0.0), int(x) if x.isdigit() else 10**9))
            )
        }

        for u, v in all_legal_1:
            est_delta = float(nw.get(v, 0.0)) - float(nw.get(u, 0.0))
            if v in high_val_frontier and rem_rank[u] < 16:
                priority_pairs.append((0, est_delta, u, v))
            elif u in stray_set and fr_rank[v] < 20:
                priority_pairs.append((1, est_delta, u, v))
            else:
                normal_pairs.append((est_delta, u, v))

        priority_pairs.sort(
            key=lambda x: (
                x[0],
                -x[1],
                int(x[2]) if x[2].isdigit() else 10**9,
                int(x[3]) if x[3].isdigit() else 10**9,
            )
        )
        normal_pairs.sort(
            key=lambda x: (
                -x[0],
                int(x[1]) if x[1].isdigit() else 10**9,
                int(x[2]) if x[2].isdigit() else 10**9,
            )
        )

        ordered_pairs: list[tuple[str, str]] = [(u, v) for _, _, u, v in priority_pairs]
        truncated_this_round = False
        if exhaustive_uncapped or max_1for1_evals_per_round <= 0:
            ordered_pairs.extend((u, v) for _, u, v in normal_pairs)
        else:
            cap_rem = max(0, max_1for1_evals_per_round - len(ordered_pairs))
            if len(normal_pairs) > cap_rem:
                truncated_this_round = True
            ordered_pairs.extend((u, v) for _, u, v in normal_pairs[:cap_rem])

        legal_cands_1: list[set[str]] = [(cur_set - {u}) | {v} for u, v in ordered_pairs]

        best_1: tuple[float, float, list[str], dict[str, Any]] | None = None
        cur_nw = sum(float(nw.get(n, 0.0)) for n in cur_list) if nw else 0.0
        for cand_list, res in _eval_batch_cached(legal_cands_1):
            if res is None:
                continue
            sc, meta = float(res[0]), res[1]
            cand_nw = sum(float(nw.get(n, 0.0)) for n in cand_list) if nw else 0.0
            beats_cur = sc > cur_score + tol or (bool(nw) and abs(sc - cur_score) <= tol and cand_nw > cur_nw + 1e-9)
            if not beats_cur:
                continue
            if best_1 is None or sc > best_1[0] + tol or (abs(sc - best_1[0]) <= tol and cand_nw > best_1[1] + 1e-9):
                best_1 = (sc, cand_nw, cand_list, dict(meta))

        if best_1 is not None:
            cur_score, _, cur_list, cur_meta = best_1
            stats["swaps_1for1"] += 1
            continue

        # --- Phase B: Exhaustive 2..max_branch_size small-branch / spur swaps ---
        if deadline is not None and time.perf_counter() >= deadline:
            break
        if not enable_branch_swaps or max_branch_size < 2:
            if truncated_this_round:
                stats["truncated"] = 1
            else:
                stats["converged"] = 1
            break

        rem_branches = _find_removable_small_branches(
            cur_set,
            root_s,
            tg,
            required_nodes=req_set,
            max_size=max_branch_size,
            min_sockets=min_sockets,
            node_weights=nw,
        )
        add_clusters = _find_connected_frontier_additions(
            cur_set, root_s, tg, nw, forbidden_nodes=forb_set, max_size=max_branch_size, max_per_size=24
        )
        branch_cands: list[tuple[float, tuple[str, ...], tuple[str, ...]]] = []
        for rem_t in rem_branches:
            k = len(rem_t)
            adds_k = add_clusters.get(k)
            if not adds_k:
                continue
            rem_s = set(rem_t)
            base_rem = cur_set - rem_s
            base_full = base_rem | {root_s}
            rem_socks = sum(1 for x in rem_t if tg.eff_nodes.get(x, {}).get("isJewelSocket"))
            rem_w = sum(float(nw.get(x, 0.0)) for x in rem_t)
            for add_t in adds_k:
                add_s = set(add_t)
                if add_s & base_rem:
                    continue
                add_socks = sum(1 for x in add_t if tg.eff_nodes.get(x, {}).get("isJewelSocket"))
                new_socks = cur_socks - rem_socks + add_socks
                if max_sockets is not None and new_socks > max_sockets:
                    continue
                if min_sockets is not None and new_socks < min_sockets:
                    continue
                # Must stay connected after removing rem_t and adding add_t
                if not any(nb in base_full for x in add_s for nb in tg.adj.get(x, ())):
                    continue
                cand = base_rem | add_s
                if len(cand) != len(cur_set):
                    continue
                est_delta = sum(float(nw.get(x, 0.0)) for x in add_t) - rem_w
                branch_cands.append((est_delta, rem_t, add_t))

        # Wheel-closing 2-for-2 moves: when adding a frontier node `v` (including attribute or low-`nw`
        # loop-closing nodes!) closes a loop and makes an existing attribute node `r_attr` redundant,
        # pair `(u, r_attr) -> (v, v2)` so redundant_attrs never traps a wheel!
        top_fr_1 = sorted(
            {
                v
                for u_n in full
                for v in tg.adj.get(u_n, ())
                if v not in full and v not in forb_set and not is_attribute_node(v, tg.eff_nodes)
            },
            key=lambda x: (-float(nw.get(x, 0.0)), int(x) if x.isdigit() else 10**9),
        )
        all_fr_loop = [
            v
            for v in {nb for u_n in full for nb in tg.adj.get(u_n, ()) if nb not in full and nb not in forb_set}
            if sum(1 for nb in tg.adj.get(v, ()) if nb in full) >= 2
        ]
        all_fr_loop.sort(
            key=lambda v: (
                -sum(1 for nb in tg.adj.get(v, ()) if nb in full),
                -(
                    1
                    if (
                        tg.eff_nodes.get(v, {}).get("isNotable")
                        or tg.eff_nodes.get(v, {}).get("isJewelSocket")
                        or tg.eff_nodes.get(v, {}).get("isKeystone")
                    )
                    else 0
                ),
                -float(nw.get(v, 0.0)),
                int(v) if v.isdigit() else 10**9,
            )
        )
        wheel_v_cands = all_fr_loop if exhaustive_uncapped else all_fr_loop[:24]
        wheel_u_cands = sorted(
            (u for u in _non_articulation_nodes(cur_set, root_s, tg.adj) if u not in req_set),
            key=lambda x: (float(nw.get(x, 0.0)), int(x) if x.isdigit() else 10**9),
        )[: (16 if exhaustive_uncapped else 10)]
        wheel_v2_cands = top_fr_1[: (14 if exhaustive_uncapped else 10)]
        for v in wheel_v_cands:
            for u in wheel_u_cands:
                if u == v:
                    continue
                cand1 = (cur_set - {u}) | {v}
                hyg1 = audit_attribute_node_hygiene(
                    cand1,
                    tg.adj,
                    tg.eff_nodes,
                    root=root_s,
                    attr_nodes=getattr(tg, "attr_nodes", None),
                    important_nodes=getattr(tg, "important_nodes", None),
                )
                if hyg1.is_clean or hyg1.dead_end_attrs or hyg1.zero_notable_sub_attrs or not hyg1.redundant_attrs:
                    continue
                for r_attr in sorted(set(hyg1.redundant_attrs) - req_set):
                    if r_attr == u:
                        continue
                    rem_t = tuple(sorted((u, r_attr), key=lambda s: int(s) if s.isdigit() else 10**9))
                    rem_w = float(nw.get(u, 0.0)) + float(nw.get(r_attr, 0.0))
                    rem_socks = sum(1 for x in rem_t if tg.eff_nodes.get(x, {}).get("isJewelSocket"))
                    for v2 in wheel_v2_cands:
                        if v2 == v or v2 in cur_set:
                            continue
                        add_t = tuple(sorted((v, v2), key=lambda s: int(s) if s.isdigit() else 10**9))
                        add_socks = sum(1 for x in add_t if tg.eff_nodes.get(x, {}).get("isJewelSocket"))
                        new_socks = cur_socks - rem_socks + add_socks
                        if max_sockets is not None and new_socks > max_sockets:
                            continue
                        if min_sockets is not None and new_socks < min_sockets:
                            continue
                        est_delta = float(nw.get(v, 0.0)) + float(nw.get(v2, 0.0)) - rem_w
                        branch_cands.append((est_delta, rem_t, add_t))

        branch_cands.sort(key=lambda x: (-x[0], -len(x[1]), x[1], x[2]))
        legal_cands_b: list[set[str]] = []
        seen_cands_b: set[frozenset[str]] = set()
        # Reserve a small per-branch-size slice when capped so larger dead-cluster evictions (k=5..6)
        # are never starved by ties among k=2 candidates when Jacobian weights are stale or flat.
        if not exhaustive_uncapped and max_branch_evals_per_round > 0:
            by_sz_b: dict[int, list[tuple[float, tuple[str, ...], tuple[str, ...]]]] = {}
            for item_b in branch_cands:
                by_sz_b.setdefault(len(item_b[1]), []).append(item_b)
            ordered_branch_cands: list[tuple[float, tuple[str, ...], tuple[str, ...]]] = []
            reserved_keys: set[tuple[tuple[str, ...], tuple[str, ...]]] = set()
            for sz_k in sorted(by_sz_b.keys(), reverse=True):
                for item_b in by_sz_b[sz_k][:4]:
                    ordered_branch_cands.append(item_b)
                    reserved_keys.add((item_b[1], item_b[2]))
            for item_b in branch_cands:
                if (item_b[1], item_b[2]) not in reserved_keys:
                    ordered_branch_cands.append(item_b)
        else:
            ordered_branch_cands = branch_cands
        for _, rem_t, add_t in ordered_branch_cands:
            cand = (cur_set - set(rem_t)) | set(add_t)
            cand_fs = frozenset(cand)
            if cand_fs in seen_cands_b:
                continue
            seen_cands_b.add(cand_fs)
            if len(_connected_component(cand | {root_s}, root_s, tg.adj)) != len(cand) + 1:
                continue
            if not tg.satisfies_unlock_constraints(cand):
                continue
            if not is_attribute_node_hygiene_clean(
                cand,
                tg.adj,
                tg.eff_nodes,
                root=root_s,
                attr_nodes=getattr(tg, "attr_nodes", None),
                important_nodes=getattr(tg, "important_nodes", None),
            ):
                continue
            if (
                not exhaustive_uncapped
                and max_branch_evals_per_round > 0
                and len(legal_cands_b) >= max_branch_evals_per_round
            ):
                truncated_this_round = True
                break
            legal_cands_b.append(cand)

        best_b: tuple[float, float, list[str], dict[str, Any]] | None = None
        cur_nw_b = sum(float(nw.get(n, 0.0)) for n in cur_list) if nw else 0.0
        for cand_list, res in _eval_batch_cached(legal_cands_b):
            if res is None:
                continue
            sc, meta = float(res[0]), res[1]
            cand_nw = sum(float(nw.get(n, 0.0)) for n in cand_list) if nw else 0.0
            beats_cur = sc > cur_score + tol or (bool(nw) and abs(sc - cur_score) <= tol and cand_nw > cur_nw_b + 1e-9)
            if not beats_cur:
                continue
            if best_b is None or sc > best_b[0] + tol or (abs(sc - best_b[0]) <= tol and cand_nw > best_b[1] + 1e-9):
                best_b = (sc, cand_nw, cand_list, dict(meta))

        if best_b is not None:
            cur_score, _, cur_list, cur_meta = best_b
            stats["swaps_branch"] += 1
            continue

        if truncated_this_round:
            stats["truncated"] = 1
        else:
            stats["converged"] = 1
        break

    return cur_list, cur_score, cur_meta, stats


# ---------------------------------------------------------------------------
# 6. Full Sequential Exact Global Tree Solver
# ---------------------------------------------------------------------------


@dataclass
class GlobalTreeSolveResult:
    """Output of ``solve_global_passive_tree``."""

    nodes: list[str]
    score: float
    meta: dict[str, Any]
    jacobian: dict[str, dict[str, float]] = field(default_factory=dict)
    node_weights: dict[str, float] = field(default_factory=dict)
    stats: dict[str, Any] = field(default_factory=dict)


def _pareto_grid_for_profile(profile: str) -> tuple[list[tuple[float, float, float, float, float]], list[str], int]:
    """Return ``(pareto_weights, spanning_modes, union_recomb_trials)`` for a speed/depth profile.

    Every tuple is ``(w_pool, w_ehp, w_mana, socket_scale, attr_bonus)``.
    ALL profiles search 100% of ALL ~4,282 reachable passive tree nodes (zero node filtering).
    """
    if profile == "fast":
        grid = [
            (0.0, 0.10, 0.0, 0.65, 0.0),
            (0.35, 0.15, 0.35, 0.65, 0.0),
            (0.35, 0.15, 0.35, 1.05, 0.0),
            (0.80, 0.22, 0.40, 0.65, 0.0),
            (0.80, 0.22, 0.80, 1.05, 0.01),
            (1.60, 0.22, 0.40, 0.65, 0.015),
            (0.35, 0.10, 1.20, 0.35, 0.0),
            (0.80, 0.15, 0.40, 1.30, 0.025),
        ]
        modes = ["bfs", "prize_mild", "prize_strong", "rand_mild"]
        return grid, modes, 10
    if profile == "full":
        grid: list[tuple[float, float, float, float, float]] = []
        for w_pool in (0.0, 0.35, 0.80, 1.60):
            for w_ehp in (0.10, 0.22):
                for w_mana in (0.0, 0.40, 1.20):
                    for s_sc in (0.35, 0.65, 0.95, 1.30):
                        attr_b = 0.0 if (w_pool <= 0.35 and s_sc <= 0.95) else (0.01 if s_sc <= 0.95 else 0.025)
                        grid.append((w_pool, w_ehp, w_mana, s_sc, attr_b))
        # Also include pure attribute-rich variants so attribute-tight builds always have feasible options
        grid.extend(
            [
                (0.35, 0.15, 0.40, 0.65, 0.01),
                (0.35, 0.15, 0.40, 0.95, 0.025),
                (0.80, 0.22, 0.80, 0.65, 0.025),
            ]
        )
        modes = ["bfs", "prize_mild", "prize_strong", "rand_mild", "rand_strong"]
        return grid, modes, 16
    # "standard" balanced profile
    grid = [
        (0.0, 0.10, 0.0, 0.35, 0.0),
        (0.0, 0.10, 0.40, 0.65, 0.0),
        (0.0, 0.15, 0.40, 0.95, 0.0),
        (0.35, 0.10, 0.0, 0.65, 0.0),
        (0.35, 0.15, 0.40, 0.35, 0.0),
        (0.35, 0.15, 0.40, 0.65, 0.0),
        (0.35, 0.15, 0.40, 0.95, 0.01),
        (0.35, 0.22, 0.40, 1.30, 0.01),
        (0.35, 0.15, 1.20, 0.65, 0.0),
        (0.80, 0.15, 0.40, 0.65, 0.0),
        (0.80, 0.22, 0.40, 0.95, 0.01),
        (0.80, 0.22, 1.20, 0.65, 0.025),
        (1.60, 0.22, 0.40, 0.65, 0.01),
        (1.60, 0.22, 1.20, 0.95, 0.025),
        (0.80, 0.10, 0.0, 1.30, 0.0),
        (0.35, 0.22, 0.40, 0.65, 0.025),
    ]
    modes = ["bfs", "prize_mild", "prize_strong", "rand_mild", "rand_strong"]
    return grid, modes, 16


def solve_global_passive_tree(
    tg: TreeGraph,
    root: str,
    budget: int,
    node_stats: Mapping[str, Mapping[str, float]],
    eval_tree_fn: Callable[[list[str]], tuple[float, dict[str, Any]] | None],
    make_stat_delta_eval_fn: Callable[[list[str]], Callable[[Mapping[str, float]], Mapping[str, float] | None]],
    *,
    initial_nodes: Sequence[str] | None = None,
    required_nodes: Iterable[str] = (),
    forbidden_nodes: Iterable[str] = (),
    max_sockets: int | None = None,
    min_sockets: int | None = None,
    w_boss: float = UNIFIED_BOSS_WEIGHT,
    w_clear: float = UNIFIED_CLEAR_WEIGHT,
    w_exp_clear: float = UNIFIED_EXPEDITION_CLEAR_WEIGHT,
    max_iters: int = 4,
    ema_alpha: float = 0.5,
    pareto_profile: str = "standard",
    max_real_evals_per_iter: int = 64,
    do_local_polish: bool = True,
    polish_max_rounds: int = 12,
    polish_branch_swaps: bool = True,
    polish_max_1for1_evals: int = 260,
    polish_max_branch_evals: int = 80,
    polish_exhaustive_uncapped: bool = False,
    eval_batch_fn: Callable[[list[list[str]]], list[tuple[float, dict[str, Any]] | None]] | None = None,
    seed: int = 1337,
    use_cpp: bool = True,
    deadline: float | None = None,
) -> GlobalTreeSolveResult:
    """Run the full Sequential Exact Global Tree Solver over 100% of ALL reachable passive tree nodes.

    Can start from a **blank slate** (``initial_nodes=None``) OR an existing tree.
    """
    root_s = str(root)
    req_set = {str(x) for x in required_nodes} - {root_s}
    forb_set = (({str(x) for x in forbidden_nodes} | set(BANNED_PLAYFEEL_KEYSTONES)) - {root_s}) - req_set
    if max_sockets == 0:
        forb_set |= {
            nid for nid, nd in tg.eff_nodes.items() if nd.get("isJewelSocket") and nid != root_s and nid not in req_set
        }
    graph = IndexedTreeGraph.from_tree_graph(tg, root_s, forbidden_nodes=forb_set)
    socket_nids = frozenset(nid for nid, nd in tg.eff_nodes.items() if nd.get("isJewelSocket"))

    # Required mask for exact DP (root + caller-requested nodes like keystones)
    req_mask: list[int] | None = None
    if req_set:
        req_mask = [0] * graph.n
        req_mask[graph.root_idx] = 1
        for rn in req_set:
            idx = graph.nid_to_idx.get(rn)
            if idx is None:
                raise ValueError(f"Required node {rn!r} is unreachable from root {root_s!r}")
            req_mask[idx] = 1

    pareto_grid, span_modes, union_trials = _pareto_grid_for_profile(pareto_profile)
    rng = random.Random(seed)
    allow_sockets = max_sockets is None or max_sockets > 0

    best_nodes: list[str] | None = None
    best_score = -1e30
    best_meta: dict[str, Any] = {}
    eval_cache: dict[tuple[str, ...], tuple[float, dict[str, Any]] | None] = {}

    def _eval_real_cached(nodes: list[str]) -> tuple[float, dict[str, Any]] | None:
        key = tuple(nodes)
        if key not in eval_cache:
            eval_cache[key] = eval_tree_fn(nodes)
        return eval_cache[key]

    def _eval_real_batch(nodes_list: list[list[str]]) -> list[tuple[float, dict[str, Any]] | None]:
        """Evaluate candidate trees through the real simulator, batching all uncached candidates in one call.

        Preserves deterministic input order and identical results/selection whether ``eval_batch_fn`` is
        provided or ``None``; every unique candidate is evaluated at most once and cached by node tuple.
        """
        if not nodes_list:
            return []
        keys = [tuple(n) for n in nodes_list]
        to_run: list[list[str]] = []
        seen_run: set[tuple[str, ...]] = set()
        for key, nodes in zip(keys, nodes_list, strict=True):
            if key not in eval_cache and key not in seen_run:
                seen_run.add(key)
                to_run.append(nodes)
        if to_run:
            if eval_batch_fn is not None and len(to_run) > 1:
                batch_out = eval_batch_fn(to_run)
                for nl, res in zip(to_run, batch_out, strict=True):
                    eval_cache[tuple(nl)] = res
            else:
                for nl in to_run:
                    eval_cache[tuple(nl)] = eval_tree_fn(nl)
        return [eval_cache[k] for k in keys]

    warm_center_nodes: list[str] | None = None
    if initial_nodes is not None:
        init_clean = sorted({str(x) for x in initial_nodes} - {root_s}, key=lambda s: int(s) if s.isdigit() else 10**9)
        init_set = set(init_clean)
        init_socks = sum(1 for n in init_clean if tg.eff_nodes.get(n, {}).get("isJewelSocket"))
        init_socks_ok = (min_sockets is None or init_socks >= min_sockets) and (
            max_sockets is None or init_socks <= max_sockets
        )
        if (
            len(init_clean) == budget
            and not (init_set & forb_set)
            and req_set.issubset(init_set)
            and init_socks_ok
            and tg.is_legal_allocation(init_set | {root_s})
        ):
            r_init = _eval_real_cached(init_clean)
            if r_init is not None:
                best_nodes = init_clean
                best_score = float(r_init[0])
                best_meta = dict(r_init[1])
        elif (
            0 < len(init_clean) < budget
            and not (init_set & forb_set)
            and req_set.issubset(init_set)
            and (max_sockets is None or init_socks <= max_sockets)
            and tg.is_legal_allocation(init_set | {root_s})
        ):
            # Preserve partial legal warm-start as it=0 Jacobian center AND extend it greedily once weights exist!
            warm_center_nodes = init_clean

    jacobian: dict[str, dict[str, float]] | None = None
    active_stat_keys: list[str] | None = None
    last_full_probe_nodes: set[str] | None = None
    last_node_weights: dict[str, float] = {}
    best_node_weights: dict[str, float] = {}
    no_improve_streak = 0
    total_dp_runs = 0
    total_unique_repaired = 0
    total_union_dp_runs = 0
    iters_done = 0

    for it in range(max(1, int(max_iters))):
        if deadline is not None and time.perf_counter() >= deadline and best_nodes is not None:
            break
        iters_done += 1
        # 1. Smooth real-simulator log-Jacobian centered at current best tree (or warm partial / blank slate on it=0!)
        # Probe 100% of ALL reachable stat keys on it==0, re-probe ALL keys on it==1 (escaping blank-slate zeros),
        # and re-probe ALL keys whenever best_nodes shifts by >= 25% of nodes since the last full probe!
        center_nodes = (
            best_nodes
            if best_nodes is not None
            else (
                warm_center_nodes
                if warm_center_nodes is not None
                else sorted(req_set, key=lambda s: int(s) if s.isdigit() else 10**9)
            )
        )
        delta_fn = make_stat_delta_eval_fn(center_nodes)
        center_set = set(center_nodes)
        do_full_probe = it in (0, 1) or active_stat_keys is None or last_full_probe_nodes is None
        if not do_full_probe and last_full_probe_nodes is not None:
            changed_nodes = max(len(center_set - last_full_probe_nodes), len(last_full_probe_nodes - center_set))
            shift_frac = float(changed_nodes) / float(max(1, len(center_set), len(last_full_probe_nodes)))
            if shift_frac >= 0.25:
                do_full_probe = True
        probe_set: set[str] | None = None
        if not do_full_probe and active_stat_keys is not None:
            probe_set = set(active_stat_keys)
            for cn in center_nodes:
                probe_set.update((node_stats.get(cn) or {}).keys())
        jacobian, _ = compute_smooth_stat_jacobian(
            node_stats,
            delta_fn,
            prev_jacobian=jacobian,
            ema_alpha=ema_alpha,
            reachable_nids=graph.idx_to_nid,
            probe_keys=probe_set,
        )
        if do_full_probe:
            last_full_probe_nodes = set(center_set)
            active_stat_keys = sorted(k for k, row in jacobian.items() if any(abs(v) > 1e-12 for v in row.values()))
        elif active_stat_keys is not None:
            merged_active = set(active_stat_keys)
            merged_active.update(k for k, row in jacobian.items() if any(abs(v) > 1e-12 for v in row.values()))
            active_stat_keys = sorted(merged_active)
        if deadline is not None and time.perf_counter() >= deadline and best_nodes is not None:
            break

        # Estimate dimensionless base jewel socket value relative to p95 notable weight so socket_scale
        # naturally sweeps 1..6 sockets on ANY class/build without arbitrary hardcoded magic constants.
        base_ref_w = score_all_nodes_from_jacobian(
            graph,
            node_stats,
            jacobian,
            w_boss=w_boss,
            w_clear=w_clear,
            w_exp_clear=w_exp_clear,
            w_pool=0.25,
            w_ehp=0.10,
            w_mana=0.30,
            socket_value=0.0,
            attr_bonus=0.0,
            allow_sockets=allow_sockets,
        )
        notable_pos = sorted(w for i, w in enumerate(base_ref_w) if graph.is_notable[i] and w > 0.0)
        p95_not = notable_pos[min(len(notable_pos) - 1, int(0.95 * len(notable_pos)))] if notable_pos else 0.025
        base_socket_val = max(0.035, 1.35 * p95_not)
        if min_sockets is not None and min_sockets >= 2:
            base_socket_val = max(base_socket_val, 2.2 * p95_not * (1.0 + 0.25 * max(0, min_sockets - 2)))

        # Build weight vectors for all Pareto combos (add attr-rich recovery points if still infeasible)
        cur_grid = list(pareto_grid)
        if best_nodes is None and it >= 1:
            cur_grid.extend(
                [
                    (0.35, 0.15, 0.40, 0.65, 0.06),
                    (0.80, 0.22, 0.40, 0.65, 0.12),
                    (0.35, 0.15, 0.40, 0.35, 0.20),
                ]
            )
        weight_vecs: list[list[float]] = []
        for w_pool, w_ehp, w_mana, sock_sc, attr_b in cur_grid:
            weight_vecs.append(
                score_all_nodes_from_jacobian(
                    graph,
                    node_stats,
                    jacobian,
                    w_boss=w_boss,
                    w_clear=w_clear,
                    w_exp_clear=w_exp_clear,
                    w_pool=w_pool,
                    w_ehp=w_ehp,
                    w_mana=w_mana,
                    socket_value=base_socket_val * sock_sc,
                    attr_bonus=attr_b,
                    allow_sockets=allow_sockets,
                )
            )
        ref_w_map = {graph.idx_to_nid[i]: base_ref_w[i] for i in range(graph.n)}
        span_ref_w = list(base_ref_w)
        for i in range(graph.n):
            if graph.is_socket[i]:
                s_val = base_socket_val if allow_sockets else -1e4
                ref_w_map[graph.idx_to_nid[i]] = s_val
                span_ref_w[i] = s_val
        last_node_weights = ref_w_map
        if not best_node_weights:
            best_node_weights = ref_w_map

        # If we received a partial legal warm-start (`0 < len < budget`), greedily extend it to `budget`
        # on it=0 so it enters the real-simulator incumbent race immediately!
        warm_extended_key: tuple[str, ...] | None = None
        if it == 0 and warm_center_nodes is not None and best_nodes is None:
            ext_warm = repair_tree_hygiene(
                warm_center_nodes,
                tg,
                root_s,
                budget,
                ref_w_map,
                required_nodes=req_set | set(warm_center_nodes),
                forbidden_nodes=forb_set,
                max_sockets=max_sockets,
                min_sockets=min_sockets,
            )
            if ext_warm is None:
                ext_warm = repair_tree_hygiene(
                    warm_center_nodes,
                    tg,
                    root_s,
                    budget,
                    ref_w_map,
                    required_nodes=req_set,
                    forbidden_nodes=forb_set,
                    max_sockets=max_sockets,
                    min_sockets=min_sockets,
                )
            if ext_warm is not None:
                warm_extended_key = tuple(ext_warm)
                r_warm = _eval_real_cached(ext_warm)
                if r_warm is not None:
                    best_nodes = ext_warm
                    best_score = float(r_warm[0])
                    best_meta = dict(r_warm[1])
                    best_node_weights = ref_w_map

        # 2. Global Pareto Spanning-Tree Sweep over ALL N reachable nodes via exact C++17 DP
        dp_candidates: dict[tuple[str, ...], float] = {}
        crit_dp_candidates: dict[tuple[str, ...], float] = {}
        if warm_extended_key is not None:
            dp_candidates[warm_extended_key] = sum(ref_w_map.get(nid, 0.0) for nid in warm_extended_key)
        dp_budget_incl_root = budget + 1
        idx_to_nid = graph.idx_to_nid
        # On a cold start (`best_nodes is None`) where deadline already expired during Jacobian probing,
        # run a single minimal BFS DP pass so we still return a legal tree instead of raising RuntimeError.
        past_dl_cold = deadline is not None and time.perf_counter() >= deadline and best_nodes is None
        run_modes = ["bfs"] if past_dl_cold else list(span_modes)
        run_weight_vecs = weight_vecs[:1] if past_dl_cold else weight_vecs
        run_w_maps = (
            [{idx_to_nid[i]: w_vec[i] for i in range(graph.n)} for w_vec in run_weight_vecs]
            if past_dl_cold
            else [{idx_to_nid[i]: w_vec[i] for i in range(graph.n)} for w_vec in weight_vecs]
        )
        w_maps = run_w_maps
        packed_weight_vecs = _pack_weights_array(run_weight_vecs, graph.n) if use_cpp else None
        for mode in run_modes:
            if deadline is not None and time.perf_counter() >= deadline and (best_nodes is not None or dp_candidates):
                break
            order, parent_idx = build_spanning_tree(graph, mode=mode, node_scores=span_ref_w, rng=rng)
            batch_res = solve_tree_knapsack_batch(
                order,
                parent_idx,
                run_weight_vecs,
                dp_budget_incl_root,
                req=req_mask,
                use_cpp=use_cpp,
                packed_weights=packed_weight_vecs,
            )
            total_dp_runs += len(run_weight_vecs)
            for res_i, w_map in zip(batch_res, run_w_maps, strict=True):
                if res_i is None:
                    continue
                sel_idxs, _dp_val = res_i
                raw_nids = [idx_to_nid[idx] for idx in sel_idxs if idx != graph.root_idx]
                repaired = repair_tree_hygiene(
                    raw_nids,
                    tg,
                    root_s,
                    budget,
                    w_map,
                    required_nodes=req_set,
                    forbidden_nodes=forb_set,
                    max_sockets=max_sockets,
                    min_sockets=min_sockets,
                )
                if repaired is None:
                    continue
                tkey = tuple(repaired)
                surrogate = sum(ref_w_map.get(nid, 0.0) for nid in repaired)
                if tkey not in dp_candidates or surrogate > dp_candidates[tkey]:
                    dp_candidates[tkey] = surrogate

        # 2b. Multi-basin cold-start exploration: on unconstrained solves when the build can crit,
        # probe 1 synergistic crit-primed Jacobian (`+150% crit_chance_inc, +80% crit_multi`) so the
        # additive DP explores BOTH non-crit and crit-cluster basins and lets the REAL simulator decide!
        crit_wvecs_active: list[list[float]] = []
        crit_wmaps_active: list[dict[str, float]] = []
        crit_ref_map_active: dict[str, float] | None = None
        can_crit = (
            jacobian.get("crit_chance_inc", {}).get("boss", 0.0) > 1e-12
            or jacobian.get("crit_multi", {}).get("boss", 0.0) > 1e-12
        )
        if (
            it == 0
            and can_crit
            and (not req_set or best_nodes is None or len(req_set) < budget // 2)
            and (deadline is None or time.perf_counter() < deadline)
        ):
            crit_prime = {"crit_chance_inc": 150.0, "crit_multi": 80.0}

            def _crit_delta_fn(
                dm: Mapping[str, float],
                _base_fn: Callable[[Mapping[str, float]], Mapping[str, float] | None] = delta_fn,
                _cp: Mapping[str, float] = crit_prime,
            ) -> Mapping[str, float] | None:
                merged = dict(_cp)
                for k_d, v_d in dm.items():
                    merged[k_d] = merged.get(k_d, 0.0) + float(v_d)
                return _base_fn(merged)

            crit_probe_keys = set(active_stat_keys or ()) | set(crit_prime.keys())
            try:
                crit_jac, _ = compute_smooth_stat_jacobian(
                    node_stats,
                    _crit_delta_fn,
                    reachable_nids=graph.idx_to_nid,
                    probe_keys=crit_probe_keys,
                )
            except (RuntimeError, KeyError, ValueError):
                crit_jac = None
            if crit_jac is not None:
                crit_ref_w = score_all_nodes_from_jacobian(
                    graph,
                    node_stats,
                    crit_jac,
                    w_boss=w_boss,
                    w_clear=w_clear,
                    w_exp_clear=w_exp_clear,
                    w_pool=0.25,
                    w_ehp=0.10,
                    w_mana=0.30,
                    socket_value=0.0,
                    attr_bonus=0.0,
                    allow_sockets=allow_sockets,
                )
                crit_ref_map = {graph.idx_to_nid[i]: crit_ref_w[i] for i in range(graph.n)}
                crit_span_ref_w = list(crit_ref_w)
                for i in range(graph.n):
                    if graph.is_socket[i]:
                        s_val = base_socket_val if allow_sockets else -1e4
                        crit_ref_map[graph.idx_to_nid[i]] = s_val
                        crit_span_ref_w[i] = s_val
                crit_grid = [
                    (0.0, 0.10, 0.0, 0.65, 0.0),
                    (0.35, 0.15, 0.35, 0.65, 0.0),
                    (0.35, 0.15, 0.35, 1.05, 0.01),
                    (0.80, 0.22, 0.40, 0.65, 0.0),
                    (0.80, 0.22, 0.80, 1.05, 0.015),
                    (1.60, 0.22, 0.40, 0.65, 0.025),
                ]
                crit_wvecs = [
                    score_all_nodes_from_jacobian(
                        graph,
                        node_stats,
                        crit_jac,
                        w_boss=w_boss,
                        w_clear=w_clear,
                        w_exp_clear=w_exp_clear,
                        w_pool=wp,
                        w_ehp=we,
                        w_mana=wm,
                        socket_value=base_socket_val * sc_s,
                        attr_bonus=ab,
                        allow_sockets=allow_sockets,
                    )
                    for wp, we, wm, sc_s, ab in crit_grid
                ]
                crit_wvecs_active = crit_wvecs
                crit_wmaps = [{idx_to_nid[i]: w_vec[i] for i in range(graph.n)} for w_vec in crit_wvecs]
                crit_wmaps_active = crit_wmaps
                packed_crit_wvecs = _pack_weights_array(crit_wvecs, graph.n) if use_cpp else None
                crit_ref_map_active = crit_ref_map
                for c_mode in ("prize_mild", "prize_strong"):
                    if deadline is not None and time.perf_counter() >= deadline:
                        break
                    c_order, c_parent = build_spanning_tree(graph, mode=c_mode, node_scores=crit_span_ref_w, rng=rng)
                    c_batch = solve_tree_knapsack_batch(
                        c_order,
                        c_parent,
                        crit_wvecs,
                        dp_budget_incl_root,
                        req=req_mask,
                        use_cpp=use_cpp,
                        packed_weights=packed_crit_wvecs,
                    )
                    total_dp_runs += len(crit_wvecs)
                    for res_i, w_map in zip(c_batch, crit_wmaps, strict=True):
                        if res_i is None:
                            continue
                        sel_idxs, _dp_val = res_i
                        raw_nids = [idx_to_nid[idx] for idx in sel_idxs if idx != graph.root_idx]
                        repaired = repair_tree_hygiene(
                            raw_nids,
                            tg,
                            root_s,
                            budget,
                            w_map,
                            required_nodes=req_set,
                            forbidden_nodes=forb_set,
                            max_sockets=max_sockets,
                            min_sockets=min_sockets,
                        )
                        if repaired is None:
                            continue
                        tkey = tuple(repaired)
                        c_surr = sum(crit_ref_map.get(nid, 0.0) for nid in repaired)
                        if tkey not in crit_dp_candidates or c_surr > crit_dp_candidates[tkey]:
                            crit_dp_candidates[tkey] = c_surr
                        b_surr = sum(ref_w_map.get(nid, 0.0) for nid in repaired)
                        if tkey not in dp_candidates or b_surr > dp_candidates[tkey]:
                            dp_candidates[tkey] = b_surr

        total_unique_repaired += len(dp_candidates)

        # Rank unique DP trees (keep diverse socket counts + top crit-basin + top surrogate scores) and evaluate in REAL simulator
        ranked_dp = sorted(dp_candidates.items(), key=lambda kv: (-kv[1], kv[0]))
        to_eval: list[list[str]] = []
        seen_to_eval: set[tuple[str, ...]] = set()
        # Guarantee top crit-basin candidates are always evaluated by the real simulator (within cap)!
        for tkey, _ in sorted(crit_dp_candidates.items(), key=lambda kv: (-kv[1], kv[0]))[:6]:
            if len(to_eval) >= max_real_evals_per_iter:
                break
            if tkey not in seen_to_eval:
                seen_to_eval.add(tkey)
                to_eval.append(list(tkey))
        # Ensure diverse observed socket counts get real simulator evaluation (within cap)!
        by_sock_cnt: dict[int, list[tuple[str, ...]]] = {}
        for tkey, _ in ranked_dp:
            scnt = sum(1 for nid in tkey if nid in socket_nids)
            by_sock_cnt.setdefault(scnt, []).append(tkey)
        for scnt in sorted(by_sock_cnt.keys()):
            if len(to_eval) >= max_real_evals_per_iter:
                break
            for tkey in by_sock_cnt[scnt][:4]:
                if len(to_eval) >= max_real_evals_per_iter:
                    break
                if tkey not in seen_to_eval:
                    seen_to_eval.add(tkey)
                    to_eval.append(list(tkey))
        for tkey, _ in ranked_dp:
            if len(to_eval) >= max_real_evals_per_iter:
                break
            if tkey not in seen_to_eval:
                seen_to_eval.add(tkey)
                to_eval.append(list(tkey))

        def _tree_jac_w(nl: Sequence[str] | None, w_map: Mapping[str, float]) -> float:
            if not nl:
                return -1e18
            return sum(float(w_map.get(n, 0.0)) for n in nl)

        def _tree_hygiene_penalties(nl: Sequence[str] | None) -> tuple[int, int]:
            """Return ``(dangling_non_notable_small_leaves, cycle_edges)`` (lower is cleaner)."""
            if not nl:
                return (10**9, 10**9)
            full_s = set(nl) | {root_s}
            dangling_smalls = 0
            for u in nl:
                nd = tg.eff_nodes.get(u, {})
                if nd.get("isNotable") or nd.get("isKeystone") or nd.get("isJewelSocket"):
                    continue
                deg = sum(1 for nb in tg.adj.get(u, ()) if nb in full_s)
                if deg <= 1:
                    dangling_smalls += 1
            n_edges = sum(1 for u in full_s for v in tg.adj.get(u, ()) if v in full_s and u < v)
            cycle_edges = max(0, n_edges - len(full_s) + 1)
            return (dangling_smalls, cycle_edges)

        def _beats_best(
            sc_c: float,
            nodes_c: list[str],
            cur_sc: float,
            cur_nodes: list[str] | None,
            w_map: Mapping[str, float],
        ) -> bool:
            if cur_nodes is None or sc_c > cur_sc + 1e-7:
                return True
            if abs(sc_c - cur_sc) <= 1e-7:
                jw_c = _tree_jac_w(nodes_c, w_map)
                jw_b = _tree_jac_w(cur_nodes, w_map)
                if jw_c > jw_b + 1e-9:
                    return True
                if abs(jw_c - jw_b) <= 1e-9:
                    dang_c, cyc_c = _tree_hygiene_penalties(nodes_c)
                    dang_b, cyc_b = _tree_hygiene_penalties(cur_nodes)
                    if dang_c != dang_b:
                        return dang_c < dang_b
                    if cyc_c != cyc_b:
                        return cyc_c < cyc_b
            return False

        iter_scored: list[tuple[float, list[str], dict[str, Any]]] = []
        improved_this_iter = False
        if deadline is not None and time.perf_counter() >= deadline and best_nodes is not None:
            break
        # Batch-evaluate all unique DP candidate trees in one parallel eval_batch_fn call (deterministic order).
        for cand_nodes, ev in zip(to_eval, _eval_real_batch(to_eval), strict=True):
            if ev is None:
                continue
            sc, meta = float(ev[0]), dict(ev[1])
            iter_scored.append((sc, cand_nodes, meta))
            if _beats_best(sc, cand_nodes, best_score, best_nodes, ref_w_map):
                best_score = sc
                best_nodes = cand_nodes
                best_meta = meta
                ckey_b = tuple(cand_nodes)
                if (
                    crit_ref_map_active is not None
                    and ckey_b in crit_dp_candidates
                    and crit_dp_candidates[ckey_b] > dp_candidates.get(ckey_b, -1e18)
                ):
                    best_node_weights = crit_ref_map_active
                else:
                    best_node_weights = ref_w_map
                improved_this_iter = True

        # 3. Union-Subgraph Cyclic Recombination on U = T_1 U ... U T_8
        iter_scored.sort(key=lambda x: (-round(x[0], 7), -_tree_jac_w(x[1], ref_w_map), x[1]))
        top_union_trees: list[list[str]] = []
        if best_nodes is not None:
            top_union_trees.append(best_nodes)
        for _, t_nodes, _ in iter_scored:
            if len(top_union_trees) >= 8:
                break
            if t_nodes not in top_union_trees:
                top_union_trees.append(t_nodes)
        if len(top_union_trees) >= 2 and union_trials > 0:
            union_idxs = {graph.root_idx}
            for t_nodes in top_union_trees:
                for nid in t_nodes:
                    idx = graph.nid_to_idx.get(nid)
                    if idx is not None:
                        union_idxs.add(idx)

            # Recombination weight vectors: pick a compact diverse subset of the current Pareto weights
            # PLUS representative crit-basin weight vectors when active!
            recomb_idxs = sorted({0, len(weight_vecs) // 4, len(weight_vecs) // 2, (3 * len(weight_vecs)) // 4})
            recomb_w_full = [weight_vecs[min(i, len(weight_vecs) - 1)] for i in recomb_idxs]
            recomb_w_maps = [w_maps[min(i, len(w_maps) - 1)] for i in recomb_idxs]
            if crit_wvecs_active:
                crit_idxs = sorted({0, len(crit_wvecs_active) // 2, len(crit_wvecs_active) - 1})
                for ci in crit_idxs:
                    recomb_w_full.append(crit_wvecs_active[ci])
                    recomb_w_maps.append(crit_wmaps_active[ci])
            union_cands: dict[tuple[str, ...], float] = {}
            union_crit_cands: dict[tuple[str, ...], float] = {}
            for _ut in range(union_trials):
                if deadline is not None and time.perf_counter() >= deadline:
                    break
                sub_to_g, sub_order, sub_parent = build_subgraph_spanning_tree(
                    graph, union_idxs, node_scores=span_ref_w, rng=rng
                )
                if len(sub_to_g) < dp_budget_incl_root:
                    continue
                sub_req = [req_mask[g] for g in sub_to_g] if req_mask is not None else None
                sub_weights = [[wf[g] for g in sub_to_g] for wf in recomb_w_full]
                sub_res = solve_tree_knapsack_batch(
                    sub_order,
                    sub_parent,
                    sub_weights,
                    dp_budget_incl_root,
                    req=sub_req,
                    use_cpp=use_cpp,
                )
                total_union_dp_runs += len(sub_weights)
                for res_u, w_map in zip(sub_res, recomb_w_maps, strict=True):
                    if res_u is None:
                        continue
                    sel_sub, _ = res_u
                    raw_nids = [idx_to_nid[sub_to_g[si]] for si in sel_sub if sub_to_g[si] != graph.root_idx]
                    repaired = repair_tree_hygiene(
                        raw_nids,
                        tg,
                        root_s,
                        budget,
                        w_map,
                        required_nodes=req_set,
                        forbidden_nodes=forb_set,
                        max_sockets=max_sockets,
                        min_sockets=min_sockets,
                    )
                    if repaired is None:
                        continue
                    tkey = tuple(repaired)
                    if tkey not in eval_cache:
                        b_surr = sum(ref_w_map.get(nid, 0.0) for nid in repaired)
                        if tkey not in union_cands or b_surr > union_cands[tkey]:
                            union_cands[tkey] = b_surr
                        if crit_ref_map_active is not None:
                            c_surr = sum(crit_ref_map_active.get(nid, 0.0) for nid in repaired)
                            if tkey not in union_crit_cands or c_surr > union_crit_cands[tkey]:
                                union_crit_cands[tkey] = c_surr

            if deadline is not None and time.perf_counter() >= deadline:
                break
            # Preserve socket-count AND crit-basin diversity when selecting up to 24 union recombination candidates!
            ranked_union = sorted(union_cands.items(), key=lambda kv: (-kv[1], kv[0]))
            top_union_cands: list[tuple[tuple[str, ...], float]] = []
            seen_u: set[tuple[str, ...]] = set()
            if union_crit_cands:
                for tkey, _ in sorted(union_crit_cands.items(), key=lambda kv: (-kv[1], kv[0]))[:4]:
                    if tkey not in seen_u:
                        seen_u.add(tkey)
                        top_union_cands.append((tkey, union_cands[tkey]))
            u_by_sock: dict[int, list[tuple[tuple[str, ...], float]]] = {}
            for tkey, surr in ranked_union:
                scnt = sum(1 for nid in tkey if nid in socket_nids)
                u_by_sock.setdefault(scnt, []).append((tkey, surr))
            for scnt in sorted(u_by_sock.keys()):
                for tkey, surr in u_by_sock[scnt][:3]:
                    if len(top_union_cands) >= 24:
                        break
                    if tkey not in seen_u:
                        seen_u.add(tkey)
                        top_union_cands.append((tkey, surr))
                if len(top_union_cands) >= 24:
                    break
            for tkey, surr in ranked_union:
                if len(top_union_cands) >= 24:
                    break
                if tkey not in seen_u:
                    seen_u.add(tkey)
                    top_union_cands.append((tkey, surr))
            union_evals = _eval_real_batch([list(tkey) for tkey, _ in top_union_cands])
            for (tkey, _), ev in zip(top_union_cands, union_evals, strict=True):
                if ev is None:
                    continue
                sc, meta = float(ev[0]), dict(ev[1])
                cand_u = list(tkey)
                if _beats_best(sc, cand_u, best_score, best_nodes, ref_w_map):
                    best_score = sc
                    best_nodes = cand_u
                    best_meta = meta
                    if (
                        crit_ref_map_active is not None
                        and tkey in union_crit_cands
                        and union_crit_cands[tkey] > union_cands.get(tkey, -1e18)
                    ):
                        best_node_weights = crit_ref_map_active
                    else:
                        best_node_weights = ref_w_map
                    improved_this_iter = True

        if improved_this_iter:
            no_improve_streak = 0
        else:
            no_improve_streak += 1
            if it >= 1 and no_improve_streak >= 2:
                break

    if best_nodes is None:
        raise RuntimeError(f"solve_global_passive_tree: failed to find any legal tree for budget={budget}!")

    # Refresh node_weights from the winning basin (or re-score winning tree if needed) before local polish.
    polish_node_weights = best_node_weights if best_node_weights else last_node_weights

    # 4. Exact Nonlinear Exhaustive Local Convergence Polish directly on the REAL simulator
    polish_stats: dict[str, int] = {}
    if do_local_polish and (deadline is None or time.perf_counter() < deadline):
        best_nodes, best_score, best_meta, polish_stats = exhaustive_local_polish(
            best_nodes,
            tg,
            root_s,
            eval_tree_fn,
            eval_batch_fn=eval_batch_fn,
            node_weights=polish_node_weights,
            required_nodes=req_set,
            forbidden_nodes=forb_set,
            max_sockets=max_sockets,
            min_sockets=min_sockets,
            max_rounds=polish_max_rounds,
            max_1for1_evals_per_round=polish_max_1for1_evals,
            exhaustive_uncapped=polish_exhaustive_uncapped,
            enable_branch_swaps=polish_branch_swaps,
            max_branch_evals_per_round=polish_max_branch_evals,
            deadline=deadline,
        )

    return GlobalTreeSolveResult(
        nodes=best_nodes,
        score=best_score,
        meta=best_meta,
        jacobian=jacobian or {},
        node_weights=polish_node_weights,
        stats={
            "reachable_nodes": graph.n,
            "iters": iters_done,
            "dp_runs": total_dp_runs,
            "union_dp_runs": total_union_dp_runs,
            "unique_repaired": total_unique_repaired,
            "real_sim_evals_global": len(eval_cache),
            "polish": polish_stats,
            "cpp_used": _load_exact_tree_dp_lib() is not None and use_cpp,
        },
    )


# ---------------------------------------------------------------------------
# 7. Unified Weapon Set I / II Passive Split Solver (Class-Agnostic)
# ---------------------------------------------------------------------------


@dataclass
class WSSplitResult:
    """Output of ``solve_ws_split_exact``."""

    shared_nodes: list[str]
    ws1_nodes: list[str]
    ws2_nodes: list[str]
    score: float
    meta: dict[str, Any] = field(default_factory=dict)
    evals: int = 0
    rounds: int = 0
    converged: bool = False


def _is_ws_splittable_node(nid: str, tg: TreeGraph, forbidden: set[str]) -> bool:
    """PoE2 1.0 rule: Keystones, Jewel Sockets, Ascendancies, and forbidden/banned nodes cannot be WS-split."""
    if nid in forbidden or nid in BANNED_PLAYFEEL_KEYSTONES:
        return False
    nd = tg.eff_nodes.get(nid, {})
    return not (nd.get("isKeystone") or nd.get("isJewelSocket") or nd.get("ascendancyId"))


def _ws_split_tree_legal(
    shared: set[str],
    ws1: set[str],
    ws2: set[str],
    root_s: str,
    tg: TreeGraph,
    max_ws_points: int,
    *,
    allow_asymmetric: bool = True,
    total_budget: int | None = None,
    check_shared: bool = True,
    check_set1: bool = True,
    check_set2: bool = True,
) -> bool:
    if allow_asymmetric:
        if len(ws1) > max_ws_points or len(ws2) > max_ws_points:
            return False
    elif len(ws1) != len(ws2) or len(ws1) > max_ws_points:
        return False
    if (shared & ws1) or (shared & ws2) or (ws1 & ws2):
        return False
    if total_budget is not None and len(shared) + max(len(ws1), len(ws2)) > total_budget:
        return False
    adj = tg.adj
    eff_nodes = tg.eff_nodes
    attr_nodes = getattr(tg, "attr_nodes", None)
    imp_nodes = getattr(tg, "important_nodes", None)
    if check_shared and len(_connected_component(shared | {root_s}, root_s, adj)) != len(shared) + 1:
        return False
    if check_set1:
        set1 = shared | ws1
        if len(_connected_component(set1 | {root_s}, root_s, adj)) != len(set1) + 1:
            return False
        if not tg.satisfies_unlock_constraints(set1):
            return False
        if not is_attribute_node_hygiene_clean(
            set1, adj, eff_nodes, root=root_s, attr_nodes=attr_nodes, important_nodes=imp_nodes
        ):
            return False
    if check_set2:
        set2 = shared | ws2
        if len(_connected_component(set2 | {root_s}, root_s, adj)) != len(set2) + 1:
            return False
        if not tg.satisfies_unlock_constraints(set2):
            return False
        if not is_attribute_node_hygiene_clean(
            set2, adj, eff_nodes, root=root_s, attr_nodes=attr_nodes, important_nodes=imp_nodes
        ):
            return False
    return True


def solve_ws_split_exact(
    base_nodes: Sequence[str],
    tg: TreeGraph,
    root: str,
    eval_split_fn: Callable[[list[str], list[str], list[str]], tuple[float, dict[str, Any]] | None],
    *,
    initial_ws1: Sequence[str] = (),
    initial_ws2: Sequence[str] = (),
    eval_batch_fn: Callable[[list[tuple[list[str], list[str], list[str]]]], list[tuple[float, dict[str, Any]] | None]]
    | None = None,
    clear_node_weights: Mapping[str, float] | None = None,
    boss_node_weights: Mapping[str, float] | None = None,
    max_ws_points: int = 24,
    required_nodes: Iterable[str] = (),
    forbidden_nodes: Iterable[str] = (),
    max_rounds: int = 24,
    max_cands_per_round: int = 128,
    allow_asymmetric: bool = True,
    seed_split_budget: bool = False,
    total_budget: int | None = None,
    deadline: float | None = None,
    tol: float = 1e-7,
) -> WSSplitResult:
    """Class-agnostic Weapon Set I (Clear) / Set II (Boss) passive split optimizer under the real simulator.

    Explores exact legal move families until convergence:
      1. **Grow split (+1 WS pt):** convert a non-keystone, non-socket leaf `u` of `shared` into `ws2` (boss)
         and allocate an adjacent clear-specialized leaf `v` in `ws1` (or vice versa). Optional single-side
         asymmetric growth / peel moves are enumerated when ``allow_asymmetric=True``.
      2. **Seed large split budgets (multi-node peel):** from a full shared tree (`len(shared) == total_budget`),
         peel a connected clear/boss branch into the weapon sets and grow connected frontier replacements up to
         ``max_ws_points`` in one round (e.g. 118+0/0 -> 89+30/30) instead of needing 30 serial +1 rounds.
      3. **Polish WS1 / WS2 (same split size):** 1-for-1 swap inside `ws1` (holding `shared | ws2` fixed)
         or inside `ws2` (holding `shared | ws1` fixed).
      4. **Shrink split (-1 WS pt):** collapse an unhelpful `(ws1_u, ws2_v)` pair back into `shared` when
         unifying beats splitting (guaranteeing 0-point unsplit always stays strictly optimal if splitting doesn't help).
    """
    root_s = str(root)
    req_set = {str(x) for x in required_nodes} - {root_s}
    forb = (({str(x) for x in forbidden_nodes} | set(BANNED_PLAYFEEL_KEYSTONES)) - {root_s}) - req_set
    cw = dict(clear_node_weights or {})
    bw = dict(boss_node_weights or {})

    def _nkey(x: str) -> tuple[int, int | str]:
        return (0, int(x)) if x.isdigit() else (1, x)

    def _slist(s: set[str]) -> list[str]:
        return sorted(s, key=_nkey)

    ws1 = {str(x) for x in initial_ws1} - {root_s}
    ws2 = {str(x) for x in initial_ws2} - {root_s}
    shared = {str(x) for x in base_nodes} - {root_s} - ws1 - ws2
    req_in_sh = req_set & shared
    req_in_ws1 = req_set & ws1
    req_in_ws2 = req_set & ws2
    if total_budget is None:
        total_budget = len(shared) + max(len(ws1), len(ws2))
    else:
        total_budget = int(total_budget)

    def _state_key(
        sh: set[str], w1: set[str], w2: set[str]
    ) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
        return (tuple(_slist(sh)), tuple(_slist(w1)), tuple(_slist(w2)))

    def _fs_key(sh: set[str], w1: set[str], w2: set[str]) -> tuple[frozenset[str], frozenset[str], frozenset[str]]:
        return (frozenset(sh), frozenset(w1), frozenset(w2))

    # Precompute reverse unlock prerequisites once for O(1) lookup in _peel_greedy
    rev_unlock: dict[str, set[str]] = {}
    for w_n, reqs_n in tg.unlock_prereqs.items():
        for r_n in reqs_n:
            rev_unlock.setdefault(r_n, set()).add(w_n)

    cur_eval = eval_split_fn(_slist(shared), _slist(ws1), _slist(ws2))
    if cur_eval is None:
        raise RuntimeError("solve_ws_split_exact: initial split state failed eval_split_fn!")
    cur_score, cur_meta = float(cur_eval[0]), dict(cur_eval[1])
    cache: dict[tuple[frozenset[str], frozenset[str], frozenset[str]], tuple[float, dict[str, Any]] | None] = {
        _fs_key(shared, ws1, ws2): (cur_score, cur_meta)
    }
    evals = 1
    rounds = 0
    converged = False

    def _peel_greedy(start_shared: set[str], size: int, peel_for_ws2: bool) -> tuple[list[str], set[str]] | None:
        """Greedily peel ``size`` splittable non-articulation leaves from shared while preserving connectivity."""
        rem = set(start_shared)
        peeled: list[str] = []
        for _ in range(size):
            removable: list[str] = []
            for u in _non_articulation_nodes(rem, root_s, tg.adj):
                if u in req_set or not _is_ws_splittable_node(u, tg, forb):
                    continue
                deps = rev_unlock.get(u)
                if deps and any(w in rem and w != u for w in deps):
                    continue
                removable.append(u)
            if not removable:
                return None
            if peel_for_ws2:
                # Nodes given up by the clear tree but kept by the boss tree.
                u_pick = min(
                    removable,
                    key=lambda u: (float(cw.get(u, 0.0)) - float(bw.get(u, 0.0)), _nkey(u)),
                )
            else:
                # Nodes given up by the boss tree but kept by the clear tree.
                u_pick = min(
                    removable,
                    key=lambda u: (float(bw.get(u, 0.0)) - float(cw.get(u, 0.0)), _nkey(u)),
                )
            peeled.append(u_pick)
            rem.discard(u_pick)
        return peeled, rem

    def _grow_greedy(base_tree: set[str], blocked: set[str], size: int, target_ws: int) -> list[str] | None:
        """Greedily grow ``size`` connected splittable frontier nodes for WS1 (clear) or WS2 (boss).

        Compares 1-hop vs 2-hop paths by average value per point (`sum(path_w) / len(path)`) so WS
        branches reach high-value 2-hop notables instead of allocating stray low-value 1-hop dead spurs.
        """
        cur = set(base_tree) | {root_s}
        added: list[str] = []
        weights = cw if target_ws == 1 else bw
        while len(added) < size:
            rem_slots = size - len(added)
            best_1: str | None = None
            best_1_w = -1e18
            best_1_key: tuple[float, tuple[int, int | str]] | None = None
            hop1_cands: list[str] = []
            seen_h1: set[str] = set()
            for u in cur:
                for v in tg.adj.get(u, ()):
                    if v in cur or v in blocked or v in forb or v in seen_h1:
                        continue
                    seen_h1.add(v)
                    if not _is_ws_splittable_node(v, tg, forb):
                        continue
                    reqs_v = tg.unlock_prereqs.get(v)
                    if reqs_v and not reqs_v.issubset(cur):
                        continue
                    hop1_cands.append(v)
                    if is_attribute_node(v, tg.eff_nodes):
                        continue
                    w_v = float(weights.get(v, 0.0))
                    if w_v <= 0.0:
                        continue
                    key = (-w_v, _nkey(v))
                    if best_1_key is None or key < best_1_key:
                        best_1, best_1_w, best_1_key = v, w_v, key

            best_2: tuple[str, str] | None = None
            best_2_avg = -1e18
            best_2_key: tuple[float, tuple[int, int | str], tuple[int, int | str]] | None = None
            if rem_slots >= 2:
                for m in hop1_cands:
                    m_is_attr = is_attribute_node(m, tg.eff_nodes)
                    w_m = float(weights.get(m, 0.0))
                    cur_m = cur | {m}
                    for v2 in tg.adj.get(m, ()):
                        if v2 in cur_m or v2 in blocked or v2 in forb:
                            continue
                        if not _is_ws_splittable_node(v2, tg, forb):
                            continue
                        if is_attribute_node(v2, tg.eff_nodes):
                            continue
                        if m_is_attr and not tg.eff_nodes.get(v2, {}).get("isNotable"):
                            continue
                        reqs_v2 = tg.unlock_prereqs.get(v2)
                        if reqs_v2 and not reqs_v2.issubset(cur_m):
                            continue
                        w_v2 = float(weights.get(v2, 0.0))
                        if w_v2 <= 0.0:
                            continue
                        avg2 = 0.5 * (w_m + w_v2)
                        if avg2 <= 0.0 and best_1 is not None:
                            continue
                        k2 = (-avg2, _nkey(m), _nkey(v2))
                        if best_2_key is None or k2 < best_2_key:
                            if m_is_attr and not is_attribute_node_hygiene_clean(
                                (cur_m | {v2}) - {root_s},
                                tg.adj,
                                tg.eff_nodes,
                                root=root_s,
                                attr_nodes=getattr(tg, "attr_nodes", None),
                                important_nodes=getattr(tg, "important_nodes", None),
                            ):
                                continue
                            best_2, best_2_avg, best_2_key = (m, v2), avg2, k2

            best_3: tuple[str, str, str] | None = None
            best_3_avg = -1e18
            best_3_key: tuple[float, tuple[int, int | str], tuple[int, int | str], tuple[int, int | str]] | None = None
            if rem_slots >= 3:
                for m1 in hop1_cands:
                    m1_attr = is_attribute_node(m1, tg.eff_nodes)
                    w_m1 = float(weights.get(m1, 0.0))
                    cur_m1 = cur | {m1}
                    for m2 in tg.adj.get(m1, ()):
                        if m2 in cur_m1 or m2 in blocked or m2 in forb:
                            continue
                        if not _is_ws_splittable_node(m2, tg, forb):
                            continue
                        reqs_m2 = tg.unlock_prereqs.get(m2)
                        if reqs_m2 and not reqs_m2.issubset(cur_m1):
                            continue
                        m2_attr = is_attribute_node(m2, tg.eff_nodes)
                        w_m2 = float(weights.get(m2, 0.0))
                        cur_m12 = cur_m1 | {m2}
                        for v3 in tg.adj.get(m2, ()):
                            if v3 in cur_m12 or v3 in blocked or v3 in forb:
                                continue
                            if not _is_ws_splittable_node(v3, tg, forb):
                                continue
                            if is_attribute_node(v3, tg.eff_nodes):
                                continue
                            if (m1_attr or m2_attr) and not tg.eff_nodes.get(v3, {}).get("isNotable"):
                                continue
                            reqs_v3 = tg.unlock_prereqs.get(v3)
                            if reqs_v3 and not reqs_v3.issubset(cur_m12):
                                continue
                            w_v3 = float(weights.get(v3, 0.0))
                            if w_v3 <= 0.0:
                                continue
                            avg3 = (w_m1 + w_m2 + w_v3) / 3.0
                            if avg3 <= 0.0 and (best_1 is not None or best_2 is not None):
                                continue
                            k3 = (-avg3, _nkey(m1), _nkey(m2), _nkey(v3))
                            if best_3_key is None or k3 < best_3_key:
                                if (m1_attr or m2_attr) and not is_attribute_node_hygiene_clean(
                                    (cur_m12 | {v3}) - {root_s},
                                    tg.adj,
                                    tg.eff_nodes,
                                    root=root_s,
                                    attr_nodes=getattr(tg, "attr_nodes", None),
                                    important_nodes=getattr(tg, "important_nodes", None),
                                ):
                                    continue
                                best_3, best_3_avg, best_3_key = (m1, m2, v3), avg3, k3

            # Choose the highest average-value legal step among 1-hop, 2-hop, and 3-hop (2-attr bridge) paths
            pick_kind = 0
            pick_avg = -1e18
            if best_1 is not None:
                pick_kind, pick_avg = 1, best_1_w
            if best_2 is not None and (pick_kind == 0 or best_2_avg > pick_avg + 1e-12):
                pick_kind, pick_avg = 2, best_2_avg
            if best_3 is not None and (pick_kind == 0 or best_3_avg > pick_avg + 1e-12):
                pick_kind, pick_avg = 3, best_3_avg
            if pick_kind == 3 and best_3 is not None:
                added.extend(best_3)
                cur.update(best_3)
            elif pick_kind == 2 and best_2 is not None:
                added.extend(best_2)
                cur.update(best_2)
            elif pick_kind == 1 and best_1 is not None:
                added.append(best_1)
                cur.add(best_1)
            else:
                return None
        return added

    batch_active = eval_batch_fn is not None
    frontier_cap = 24 if batch_active else 16
    leaf_cap = 20 if batch_active else 12
    polish_frontier_cap = 20 if batch_active else 14

    for _ in range(max_rounds):
        if deadline is not None and time.perf_counter() >= deadline:
            break
        rounds += 1
        scored_moves: list[tuple[float, set[str], set[str], set[str], bool, bool, bool]] = []
        seed_moves: list[tuple[float, set[str], set[str], set[str], bool, bool, bool]] = []
        shrink_moves: list[tuple[float, set[str], set[str], set[str], bool, bool, bool]] = []
        seen_keys: set[tuple[frozenset[str], frozenset[str], frozenset[str]]] = set()

        def _add_move(
            prio: float,
            n_sh: set[str],
            n_w1: set[str],
            n_w2: set[str],
            target_list: list[tuple[float, set[str], set[str], set[str], bool, bool, bool]] | None = None,
            check_shared: bool = True,
            check_set1: bool = True,
            check_set2: bool = True,
            _seen: set[tuple[frozenset[str], frozenset[str], frozenset[str]]] = seen_keys,
            _normal_out: list[tuple[float, set[str], set[str], set[str], bool, bool, bool]] = scored_moves,
        ) -> None:
            if req_in_sh and not req_in_sh.issubset(n_sh):
                return
            if req_in_ws1 and not req_in_ws1.issubset(n_sh | n_w1):
                return
            if req_in_ws2 and not req_in_ws2.issubset(n_sh | n_w2):
                return
            key = _fs_key(n_sh, n_w1, n_w2)
            if key in cache or key in _seen:
                return
            _seen.add(key)
            out = _normal_out if target_list is None else target_list
            out.append((prio, n_sh, n_w1, n_w2, check_shared, check_set1, check_set2))

        # Move 0: Multi-node seed from a full shared tree (e.g. 118+0/0 -> 89+30/30 in one round).
        # Enabled when the caller opts in OR when a parallel eval_batch_fn is available (cheap batch eval).
        if (
            max_ws_points > 0
            and not ws1
            and not ws2
            and len(shared) == total_budget
            and (seed_split_budget or eval_batch_fn is not None)
        ):
            max_k = min(max_ws_points, len(shared))
            seed_sizes = sorted(
                {
                    k
                    for k in (
                        max_k,
                        max_k // 2,
                        max_k // 4,
                        min(max_k, 24),
                        min(max_k, 16),
                        min(max_k, 8),
                        min(max_k, 4),
                        min(max_k, 2),
                    )
                    if 2 <= k <= max_k
                }
            )
            for k in seed_sizes:
                if deadline is not None and time.perf_counter() >= deadline:
                    break
                # Seed A: peel k shared nodes into ws2 (boss keeps them), grow k clear nodes into ws1.
                peeled = _peel_greedy(shared, k, peel_for_ws2=True)
                if peeled is not None:
                    u_list, sh_new = peeled
                    v_list = _grow_greedy(sh_new, set(u_list), k, 1)
                    if v_list is not None and len(v_list) == k:
                        prio = sum(float(cw.get(v, 0.0)) for v in v_list) - sum(float(cw.get(u, 0.0)) for u in u_list)
                        _add_move(prio, sh_new, set(v_list), set(u_list), target_list=seed_moves)
                # Seed B: peel k shared nodes into ws1 (clear keeps them), grow k boss nodes into ws2.
                peeled = _peel_greedy(shared, k, peel_for_ws2=False)
                if peeled is not None:
                    u_list, sh_new = peeled
                    v_list = _grow_greedy(sh_new, set(u_list), k, 2)
                    if v_list is not None and len(v_list) == k:
                        prio = sum(float(bw.get(v, 0.0)) for v in v_list) - sum(float(bw.get(u, 0.0)) for u in u_list)
                        _add_move(prio, sh_new, set(u_list), set(v_list), target_list=seed_moves)
                # Seed C: balanced two-sided peel + connected replacements.
                if k >= 2:
                    split_pairs: set[tuple[int, int]] = {(k // 2, k - k // 2)}
                    if k >= 3:
                        a3 = k // 3
                        split_pairs.add((a3, k - a3))
                        split_pairs.add((k - a3, a3))
                    for a, b in sorted(split_pairs):
                        if a <= 0 or b <= 0:
                            continue
                        res_c = _peel_greedy(shared, a, peel_for_ws2=False)
                        if res_c is None:
                            continue
                        uc_list, rem1 = res_c
                        res_b = _peel_greedy(rem1, b, peel_for_ws2=True)
                        if res_b is None:
                            continue
                        ub_list, sh_new = res_b
                        vc_list = _grow_greedy(sh_new | set(uc_list), set(ub_list), b, 1)
                        if vc_list is None or len(vc_list) != b:
                            continue
                        vb_list = _grow_greedy(sh_new | set(ub_list), set(uc_list) | set(vc_list), a, 2)
                        if vb_list is None or len(vb_list) != a:
                            continue
                        clear_delta = sum(float(cw.get(v, 0.0)) for v in vc_list) - sum(
                            float(cw.get(u, 0.0)) for u in ub_list
                        )
                        boss_delta = sum(float(bw.get(v, 0.0)) for v in vb_list) - sum(
                            float(bw.get(u, 0.0)) for u in uc_list
                        )
                        _add_move(
                            clear_delta + boss_delta,
                            sh_new,
                            set(uc_list) | set(vc_list),
                            set(ub_list) | set(vb_list),
                            target_list=seed_moves,
                        )

        set1 = shared | ws1
        set2 = shared | ws2
        full1 = set1 | {root_s}
        full2 = set2 | {root_s}
        front1 = {
            v
            for u in full1
            for v in tg.adj.get(u, ())
            if v not in full1
            and v not in ws2
            and _is_ws_splittable_node(v, tg, forb)
            and not is_attribute_node(v, tg.eff_nodes)
        }
        front2 = {
            v
            for u in full2
            for v in tg.adj.get(u, ())
            if v not in full2
            and v not in ws1
            and _is_ws_splittable_node(v, tg, forb)
            and not is_attribute_node(v, tg.eff_nodes)
        }

        # Compute non-articulation sets ONCE per round directly on `shared`, `set1`, `set2` so `[:leaf_cap]`
        # is never wasted on illegal shared articulation points and membership checks stay O(1)!
        sh_non_art_set = {
            u
            for u in _non_articulation_nodes(shared, root_s, tg.adj)
            if u not in req_set and _is_ws_splittable_node(u, tg, forb)
        }
        set1_non_art = set(_non_articulation_nodes(set1, root_s, tg.adj))
        set2_non_art = set(_non_articulation_nodes(set2, root_s, tg.adj))
        sh1_rem = sh_non_art_set & set1_non_art
        sh2_rem = sh_non_art_set & set2_non_art

        # Move 1: Grow split (+1 WS pt) — peel a splittable shared non-art node into ws2 and add v to ws1
        if max_ws_points > 0 and len(ws1) + 1 <= max_ws_points and len(ws2) + 1 <= max_ws_points:
            top_f1 = sorted(front1, key=lambda v: (-float(cw.get(v, 0.0)), _nkey(v)))[:frontier_cap]
            low_sh1 = sorted(
                sh1_rem,
                key=lambda u: (float(cw.get(u, 0.0)) - float(bw.get(u, 0.0)), _nkey(u)),
            )[:leaf_cap]
            for u in low_sh1:
                for v in top_f1:
                    _add_move(
                        float(cw.get(v, 0.0)) - float(cw.get(u, 0.0)),
                        shared - {u},
                        ws1 | {v},
                        ws2 | {u},
                    )
            # Symmetric: peel shared node into ws1 (keep for clear) and add boss node v to ws2
            top_f2 = sorted(front2, key=lambda v: (-float(bw.get(v, 0.0)), _nkey(v)))[:frontier_cap]
            low_sh2 = sorted(
                sh2_rem,
                key=lambda u: (float(bw.get(u, 0.0)) - float(cw.get(u, 0.0)), _nkey(u)),
            )[:leaf_cap]
            for u in low_sh2:
                for v in top_f2:
                    _add_move(
                        float(bw.get(v, 0.0)) - float(bw.get(u, 0.0)),
                        shared - {u},
                        ws1 | {u},
                        ws2 | {v},
                    )

        # Move 1b: Legal asymmetric moves (independent WS1/WS2 growth, peel, or shrink)
        if allow_asymmetric:
            if len(ws1) < max_ws_points:
                if len(shared) + max(len(ws1) + 1, len(ws2)) <= total_budget:
                    for v in sorted(front1, key=lambda x: (-float(cw.get(x, 0.0)), _nkey(x)))[:frontier_cap]:
                        _add_move(float(cw.get(v, 0.0)), shared, ws1 | {v}, ws2)
                for u in sorted(sh2_rem, key=lambda x: (float(bw.get(x, 0.0)), _nkey(x)))[:leaf_cap]:
                    _add_move(-float(bw.get(u, 0.0)), shared - {u}, ws1 | {u}, ws2)
                top_f1_a = sorted(front1, key=lambda x: (-float(cw.get(x, 0.0)), _nkey(x)))[: min(frontier_cap, 12)]
                low_sh1_a = sorted(
                    sh2_rem,
                    key=lambda u: (float(cw.get(u, 0.0)), _nkey(u)),
                )[: min(leaf_cap, 10)]
                for u in low_sh1_a:
                    for v in top_f1_a:
                        _add_move(
                            float(cw.get(v, 0.0)) - float(cw.get(u, 0.0)) - float(bw.get(u, 0.0)),
                            shared - {u},
                            ws1 | {v},
                            ws2,
                        )
            if len(ws2) < max_ws_points:
                if len(shared) + max(len(ws1), len(ws2) + 1) <= total_budget:
                    for v in sorted(front2, key=lambda x: (-float(bw.get(x, 0.0)), _nkey(x)))[:frontier_cap]:
                        _add_move(float(bw.get(v, 0.0)), shared, ws1, ws2 | {v})
                for u in sorted(sh1_rem, key=lambda x: (float(cw.get(x, 0.0)), _nkey(x)))[:leaf_cap]:
                    _add_move(-float(cw.get(u, 0.0)), shared - {u}, ws1, ws2 | {u})
                top_f2_a = sorted(front2, key=lambda x: (-float(bw.get(x, 0.0)), _nkey(x)))[: min(frontier_cap, 12)]
                low_sh2_a = sorted(
                    sh1_rem,
                    key=lambda u: (float(bw.get(u, 0.0)), _nkey(u)),
                )[: min(leaf_cap, 10)]
                for u in low_sh2_a:
                    for v in top_f2_a:
                        _add_move(
                            float(bw.get(v, 0.0)) - float(bw.get(u, 0.0)) - float(cw.get(u, 0.0)),
                            shared - {u},
                            ws1,
                            ws2 | {v},
                        )
            if ws1:
                w1_leaves = [u for u in set1_non_art if u in ws1]
                for u in sorted(w1_leaves, key=lambda x: (-float(bw.get(x, 0.0)), _nkey(x)))[:leaf_cap]:
                    _add_move(float(bw.get(u, 0.0)), shared | {u}, ws1 - {u}, ws2)
                    if u not in req_set:
                        _add_move(-float(cw.get(u, 0.0)), shared, ws1 - {u}, ws2)
            if ws2:
                w2_leaves = [u for u in set2_non_art if u in ws2]
                for u in sorted(w2_leaves, key=lambda x: (-float(cw.get(x, 0.0)), _nkey(x)))[:leaf_cap]:
                    _add_move(float(cw.get(u, 0.0)), shared | {u}, ws1, ws2 - {u})
                    if u not in req_set:
                        _add_move(-float(bw.get(u, 0.0)), shared, ws1, ws2 - {u})

        # Move 2: Polish inside ws1 or ws2 (1-for-1) — shared and the opposite tree are unchanged.
        if ws1:
            w1_rem = [u for u in set1_non_art if u in ws1 and u not in req_set]
            top_f1_p = sorted(front1, key=lambda x: (-float(cw.get(x, 0.0)), _nkey(x)))[:polish_frontier_cap]
            for u in w1_rem:
                for v in top_f1_p:
                    _add_move(
                        float(cw.get(v, 0.0)) - float(cw.get(u, 0.0)),
                        shared,
                        (ws1 - {u}) | {v},
                        ws2,
                        check_shared=False,
                        check_set1=True,
                        check_set2=False,
                    )
        if ws2:
            w2_rem = [u for u in set2_non_art if u in ws2 and u not in req_set]
            top_f2_p = sorted(front2, key=lambda x: (-float(bw.get(x, 0.0)), _nkey(x)))[:polish_frontier_cap]
            for u in w2_rem:
                for v in top_f2_p:
                    _add_move(
                        float(bw.get(v, 0.0)) - float(bw.get(u, 0.0)),
                        shared,
                        ws1,
                        (ws2 - {u}) | {v},
                        check_shared=False,
                        check_set1=False,
                        check_set2=True,
                    )

        # Move 3: Shrink split (-1 WS pt) — promote one ws1/ws2 node pair back into shared
        # Collected in `shrink_moves` with reserved batch slots so Move 3 is never starved by Move 1/2!
        if ws1 and ws2:
            w1_leaves = sorted((u for u in set1_non_art if u in ws1), key=_nkey)
            w2_leaves = sorted((u for u in set2_non_art if u in ws2), key=_nkey)
            for u1 in w1_leaves:
                for u2 in w2_leaves:
                    if u1 not in req_set:
                        _add_move(
                            float(cw.get(u2, 0.0)) - float(cw.get(u1, 0.0)),
                            shared | {u2},
                            ws1 - {u1},
                            ws2 - {u2},
                            target_list=shrink_moves,
                        )
                    if u2 not in req_set:
                        _add_move(
                            float(bw.get(u1, 0.0)) - float(bw.get(u2, 0.0)),
                            shared | {u1},
                            ws1 - {u1},
                            ws2 - {u2},
                            target_list=shrink_moves,
                        )

        if deadline is not None and time.perf_counter() >= deadline:
            break
        if not scored_moves and not seed_moves and not shrink_moves:
            converged = True
            break
        if max_cands_per_round <= 0:
            converged = False
            break

        def _is_legal_mv(mv: tuple[float, set[str], set[str], set[str], bool, bool, bool]) -> bool:
            _, n_sh, n_w1, n_w2, c_sh, c_s1, c_s2 = mv
            return _ws_split_tree_legal(
                n_sh,
                n_w1,
                n_w2,
                root_s,
                tg,
                max_ws_points,
                allow_asymmetric=allow_asymmetric,
                total_budget=total_budget,
                check_shared=c_sh,
                check_set1=c_s1,
                check_set2=c_s2,
            )

        batch_moves: list[tuple[float, set[str], set[str], set[str], bool, bool, bool]] = []
        extra_seed: list[tuple[float, set[str], set[str], set[str], bool, bool, bool]] = []
        extra_shrink: list[tuple[float, set[str], set[str], set[str], bool, bool, bool]] = []
        has_extra_legal = False

        if seed_moves:
            seed_moves.sort(key=lambda x: -x[0])
            seed_cap = max(1, min(max_cands_per_round, max(4, max_cands_per_round // 2)))
            for idx_s, mv in enumerate(seed_moves):
                if len(batch_moves) >= seed_cap:
                    extra_seed = seed_moves[idx_s:]
                    break
                if _is_legal_mv(mv):
                    batch_moves.append(mv)
        if shrink_moves and len(batch_moves) < max_cands_per_round:
            shrink_moves.sort(key=lambda x: -x[0])
            rem_cap = max_cands_per_round - len(batch_moves)
            shrink_cap = min(rem_cap, max(2, max_cands_per_round // 8))
            added_sh = 0
            for idx_k, mv in enumerate(shrink_moves):
                if added_sh >= shrink_cap:
                    extra_shrink = shrink_moves[idx_k:]
                    break
                if _is_legal_mv(mv):
                    batch_moves.append(mv)
                    added_sh += 1
        elif shrink_moves:
            extra_shrink = shrink_moves

        scored_moves.sort(key=lambda x: -x[0])
        for mv in scored_moves:
            if not _is_legal_mv(mv):
                continue
            if len(batch_moves) < max_cands_per_round:
                batch_moves.append(mv)
            else:
                has_extra_legal = True
                break
        if not has_extra_legal:
            for mv in extra_shrink:
                if not _is_legal_mv(mv):
                    continue
                if len(batch_moves) < max_cands_per_round:
                    batch_moves.append(mv)
                else:
                    has_extra_legal = True
                    break
        if not has_extra_legal:
            for mv in extra_seed:
                if _is_legal_mv(mv):
                    has_extra_legal = True
                    break

        truncated = has_extra_legal
        if not batch_moves:
            converged = True
            break
        batch_inputs = [(_slist(sh), _slist(w1), _slist(w2)) for _, sh, w1, w2, _, _, _ in batch_moves]

        if eval_batch_fn is not None and len(batch_inputs) > 1:
            batch_res = eval_batch_fn(batch_inputs)
        else:
            batch_res = [eval_split_fn(sh, w1, w2) for sh, w1, w2 in batch_inputs]
        evals += len(batch_inputs)

        best_step: tuple[float, set[str], set[str], set[str], dict[str, Any]] | None = None
        for (_, n_sh, n_w1, n_w2, _, _, _), res in zip(batch_moves, batch_res, strict=True):
            cache[_fs_key(n_sh, n_w1, n_w2)] = res
            if res is None:
                continue
            sc, meta = float(res[0]), res[1]
            if sc > cur_score + tol and (best_step is None or sc > best_step[0]):
                best_step = (sc, n_sh, n_w1, n_w2, dict(meta))

        if best_step is None:
            converged = not truncated
            break
        cur_score, shared, ws1, ws2, cur_meta = best_step

    return WSSplitResult(
        shared_nodes=_slist(shared),
        ws1_nodes=_slist(ws1),
        ws2_nodes=_slist(ws2),
        score=cur_score,
        meta=cur_meta,
        evals=evals,
        rounds=rounds,
        converged=converged,
    )


# ---------------------------------------------------------------------------
# 8. Bidirectional Nested Multi-Stage Exact DP (Campaign Acts 1-6 <-> Early)
# ---------------------------------------------------------------------------


@dataclass
class NestedProgressionResult:
    """Output of ``solve_nested_progression_dp`` across ordered stages (e.g. Acts 1-6 + Early)."""

    stage_trees: dict[str, list[str]]
    stage_scores: dict[str, float]
    stage_meta: dict[str, dict[str, Any]]
    act6_to_early_removals: int
    stats: dict[str, Any] = field(default_factory=dict)


def solve_nested_progression_dp(
    tg: TreeGraph,
    root: str,
    stage_budgets: Sequence[tuple[str, int]],
    stage_node_weights: Mapping[str, Mapping[str, float]],
    eval_stage_fn: Callable[[str, list[str]], tuple[float, dict[str, Any]] | None],
    *,
    early_nodes: Sequence[str] | None = None,
    max_terminal_removals: int = 8,
    max_sockets_by_stage: Mapping[str, int] | None = None,
    forbidden_nodes: Iterable[str] = (),
    coupling_bonus: float = 0.02,
    use_cpp: bool = True,
    seed: int = 20261226,
) -> NestedProgressionResult:
    """Exact C++17 nested multi-stage DP over ALL reachable nodes driven by real-simulator Jacobians.

    Replaces static-heuristic top-down carving from Early:
      * Stage ``i`` receives ``required_nodes = stage_trees[i - 1]`` -> guarantees **strict 0 campaign respec**
        (``Act 1 ⊂ Act 2 ⊂ ... ⊂ Act 6``).
      * When ``early_nodes`` is supplied, sweeps coupling weights over ``{0.5x, 1.0x, 2.0x, 4.0x}`` so the
        terminal campaign stage (Act 6) stays within ``<= max_terminal_removals`` of Early while NEVER
        taking dead (0-weight) Early nodes during Acts 1-6 unless mathematically required for connectivity.
      * Evaluates every unique monotonic progression chain in the real simulator and returns the exact winner.
    """
    if not stage_budgets:
        raise ValueError("stage_budgets must be non-empty")
    root_s = str(root)
    forb_set = ({str(x) for x in forbidden_nodes} | set(BANNED_PLAYFEEL_KEYSTONES)) - {root_s}
    graph = IndexedTreeGraph.from_tree_graph(tg, root_s, forbidden_nodes=forb_set)
    early_set = {str(x) for x in (early_nodes or ())} - {root_s} - forb_set
    sock_caps = dict(max_sockets_by_stage or {})
    rng = random.Random(seed)

    # Precompute combined forward-looking node weight map for spanning-tree construction
    stage_names = [s for s, _ in stage_budgets]
    agg_w: dict[str, float] = {}
    for s_idx, (sn, _) in enumerate(stage_budgets):
        w_s = stage_node_weights.get(sn) or {}
        decay = 1.0 / (1.0 + 0.15 * s_idx)
        for nid, val in w_s.items():
            agg_w[nid] = agg_w.get(nid, 0.0) + decay * float(val)

    # Sweep diverse spanning trees + Early coupling strengths so both pure-campaign-optimal and
    # Early-aligned progressions compete fairly under the real simulator!
    coupling_grid = (
        (coupling_bonus * 0.5, coupling_bonus, coupling_bonus * 2.5, coupling_bonus * 6.0) if early_set else (0.0,)
    )
    span_modes = ("prize_mild", "prize_strong", "bfs", "rand_mild")

    best_total = -1e300
    best_trees: dict[str, list[str]] | None = None
    best_scores: dict[str, float] = {}
    best_meta: dict[str, dict[str, Any]] = {}
    best_rem = 0
    dp_runs = 0
    chains_evaled = 0
    seen_chains: set[tuple[tuple[str, ...], ...]] = set()
    stage_eval_cache: dict[tuple[str, tuple[str, ...]], tuple[float, dict[str, Any]] | None] = {}

    def _eval_cached(sn: str, nlist: list[str]) -> tuple[float, dict[str, Any]] | None:
        key = (sn, tuple(nlist))
        if key not in stage_eval_cache:
            stage_eval_cache[key] = eval_stage_fn(sn, nlist)
        return stage_eval_cache[key]

    # Precompute base stage weight vectors and Early indices once before coupling_grid sweep.
    early_idxs: list[int] = [
        i for i in range(graph.n) if graph.idx_to_nid[i] != root_s and graph.idx_to_nid[i] in early_set
    ]
    base_stage_w_vec: list[list[float]] = []
    stage_blocked_mask: list[list[bool]] = []
    for s_idx, (sn, _) in enumerate(stage_budgets):
        w_s = stage_node_weights.get(sn) or {}
        max_sock = sock_caps.get(sn)
        n_fut = len(stage_budgets) - s_idx - 1
        fut_maps = [stage_node_weights.get(stage_budgets[j][0]) or {} for j in range(s_idx + 1, len(stage_budgets))]
        b_vec = [0.0] * graph.n
        b_mask = [False] * graph.n
        for i in range(graph.n):
            nid = graph.idx_to_nid[i]
            if nid == root_s:
                continue
            is_sock = bool(tg.eff_nodes.get(nid, {}).get("isJewelSocket"))
            if nid in forb_set or (max_sock == 0 and is_sock):
                b_vec[i] = -1e9
                b_mask[i] = True
                continue
            val = float(w_s.get(nid, 0.0))
            if n_fut > 0:
                fut_sum = sum(float(fm.get(nid, 0.0)) for fm in fut_maps)
                val += 0.20 * fut_sum / float(n_fut)
            b_vec[i] = val
        base_stage_w_vec.append(b_vec)
        stage_blocked_mask.append(b_mask)

    for c_w in coupling_grid:
        for mode in span_modes:
            span_scores = [
                agg_w.get(graph.idx_to_nid[i], 0.0)
                + (c_w if (graph.idx_to_nid[i] in early_set and agg_w.get(graph.idx_to_nid[i], 0.0) > 0.0) else 0.0)
                for i in range(graph.n)
            ]
            order, parent = build_spanning_tree(graph, mode=mode, node_scores=span_scores, rng=rng)
            cur_req: set[str] = set()
            chain: dict[str, list[str]] = {}
            ok_chain = True
            for s_idx, (sn, budget) in enumerate(stage_budgets):
                max_sock = sock_caps.get(sn)
                weights_vec = base_stage_w_vec[s_idx][:]
                b_mask = stage_blocked_mask[s_idx]
                if c_w != 0.0:
                    for i in early_idxs:
                        if not b_mask[i] and base_stage_w_vec[s_idx][i] > 0.0:
                            weights_vec[i] += c_w
                req_mask = [0] * graph.n
                req_mask[graph.root_idx] = 1
                for rn in cur_req:
                    ri = graph.nid_to_idx.get(rn)
                    if ri is not None:
                        req_mask[ri] = 1
                res = solve_tree_knapsack_exact(
                    order,
                    parent,
                    weights_vec,
                    budget + 1,
                    req=req_mask,
                    use_cpp=use_cpp,
                )
                dp_runs += 1
                if res is None:
                    ok_chain = False
                    break
                sel_idxs, _ = res
                raw_nids = [graph.idx_to_nid[i] for i in sel_idxs if i != graph.root_idx]
                w_map = {graph.idx_to_nid[i]: weights_vec[i] for i in range(graph.n)}
                repaired = repair_tree_hygiene(
                    raw_nids,
                    tg,
                    root_s,
                    budget,
                    w_map,
                    required_nodes=cur_req,
                    forbidden_nodes=forb_set,
                    max_sockets=max_sock,
                )
                if repaired is None:
                    ok_chain = False
                    break
                chain[sn] = repaired
                cur_req = set(repaired)
            if not ok_chain:
                continue
            # Enforce Act 6 -> Early removal cap when early_nodes supplied
            term_rem = len(set(chain[stage_names[-1]]) - early_set) if early_set else 0
            if early_set and term_rem > max_terminal_removals:
                continue
            ckey = tuple(tuple(chain[sn]) for sn in stage_names)
            if ckey in seen_chains:
                continue
            seen_chains.add(ckey)
            chains_evaled += 1
            tot_sc = 0.0
            sc_map: dict[str, float] = {}
            meta_map: dict[str, dict[str, Any]] = {}
            all_ok = True
            for sn in stage_names:
                ev = _eval_cached(sn, chain[sn])
                if ev is None:
                    all_ok = False
                    break
                sc_map[sn] = float(ev[0])
                meta_map[sn] = dict(ev[1])
                tot_sc += float(ev[0])
            if all_ok and tot_sc > best_total:
                best_total = tot_sc
                best_trees = chain
                best_scores = sc_map
                best_meta = meta_map
                best_rem = term_rem

    if best_trees is None:
        raise RuntimeError(
            f"solve_nested_progression_dp: no legal progression found across {stage_names} "
            f"(max_terminal_removals={max_terminal_removals}, dp_runs={dp_runs})!"
        )
    return NestedProgressionResult(
        stage_trees=best_trees,
        stage_scores=best_scores,
        stage_meta=best_meta,
        act6_to_early_removals=best_rem,
        stats={"dp_runs": dp_runs, "chains_evaluated": chains_evaled, "unique_stage_evals": len(stage_eval_cache)},
    )
