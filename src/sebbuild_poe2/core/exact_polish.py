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

from sebbuild_poe2.core import _blood_bridge as _bb
from sebbuild_poe2.core import exact_tree_solver as ets
from sebbuild_poe2.core import skill_search as sks
from sebbuild_poe2.core import support_search as ss
from sebbuild_poe2.core.scoring import BANNED_PLAYFEEL_KEYSTONES
from sebbuild_poe2.core.tree_audit import (
    _get_or_build_hygiene_csr,
    audit_attribute_node_hygiene,
    is_attribute_node,
    is_attribute_node_hygiene_clean_with_tg,
)
from sebbuild_poe2.core.tree_graph import (
    TreeGraph,
    articulation_points,
    nid_sort_key,
)

__all__ = [
    "StageOptimalityAudit",
    "StagePolishResult",
    "ZobristStateCache",
    "ZobristTreeHasher",
    "audit_stage_optimality",
    "polish_stage_to_fixed_point",
    "splitmix64",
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
    support_2swap_audit_complete: bool = True
    ws3_node_count: int = 0

    @property
    def is_provably_local_optimum(self) -> bool:
        return (
            bool(self.passive_audit_complete)
            and bool(self.support_audit_complete)
            and bool(self.support_2swap_audit_complete)
            and bool(self.discrete_audit_complete)
            and not (self.improving_passive_swaps or self.improving_support_swaps or self.improving_discrete_swaps)
        )


def _nid_key(s: str) -> tuple[int, int, str]:
    return nid_sort_key(s)


def _replace_discrete_in_key(
    base_key: tuple[Any, Any, Any, Any, tuple[tuple[str, Any], ...]],
    key_s: str,
    new_val: Any,
) -> tuple[Any, Any, Any, Any, tuple[tuple[str, Any], ...]]:
    """Replace one discrete entry inside a ``_state_cache_key`` 5-tuple without brittle inline index splicing."""
    n_k, w1_k, w2_k, b_k, base_dk = base_key
    atom_v = _atom(new_val)
    for i, (dk, _) in enumerate(base_dk):
        if dk == key_s:
            return (n_k, w1_k, w2_k, b_k, base_dk[:i] + ((key_s, atom_v),) + base_dk[i + 1 :])
    return (n_k, w1_k, w2_k, b_k, tuple(sorted((*base_dk, (key_s, atom_v)))))


def _atom(v: Any) -> Any:
    try:
        hash(v)
    except TypeError:
        return ("__repr__", type(v).__name__, repr(v))
    return (type(v).__name__, v)


def _bars_key(bars: Mapping[str, Sequence[str]]) -> tuple[tuple[str, tuple[str, ...]], ...]:
    return tuple(sorted((str(k), tuple(str(x) for x in v)) for k, v in bars.items()))


def _disc_key(disc: Mapping[str, Any]) -> tuple[tuple[str, Any], ...]:
    return tuple(sorted((str(k), _atom(v)) for k, v in disc.items()))


def _state_cache_key(
    nodes: Sequence[str],
    ws1: Sequence[str],
    ws2: Sequence[str],
    bars: Mapping[str, Sequence[str]],
    disc: Mapping[str, Any],
) -> tuple[Any, ...]:
    """Deterministic hashable memoization key for a full build-evaluation state."""
    return (
        tuple(sorted((str(n) for n in nodes), key=_nid_key)),
        tuple(sorted((str(n) for n in ws1), key=_nid_key)),
        tuple(sorted((str(n) for n in ws2), key=_nid_key)),
        _bars_key(bars),
        _disc_key(disc),
    )


_MASK64 = (1 << 64) - 1
_ZOBRIST_DOMAIN_SALTS: tuple[int, int, int] = (
    0x9E3779B97F4A7C15,  # shared / unsplit passive nodes
    0xBF58476D1CE4E5B9,  # weapon-set 1 passive nodes
    0x94D049BB133111EB,  # weapon-set 2 passive nodes
)


def splitmix64(x: int) -> int:
    """Deterministic 64-bit SplitMix64 bit-mixer (process-independent, pure Python stdlib)."""
    z = (int(x) + 0x9E3779B97F4A7C15) & _MASK64
    z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & _MASK64
    z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & _MASK64
    return (z ^ (z >> 31)) & _MASK64


class ZobristTreeHasher:
    """Deterministic 64-bit SplitMix64 Zobrist hasher for passive trees (shared + WS1 + WS2).

    Process-independent (never uses Python's salted ``hash()``) and supports O(1) incremental
    swap updates via ``xor_swap(base_hash, drop_nid, add_nid, domain=...)``.
    """

    __slots__ = ("_tables",)

    def __init__(self) -> None:
        self._tables: tuple[dict[str, int], dict[str, int], dict[str, int]] = ({}, {}, {})

    def node_token(self, nid: str, domain: int = 0) -> int:
        """Return the deterministic 64-bit Zobrist token for ``(domain, nid)``."""
        s = str(nid)
        tbl = self._tables[domain]
        tok = tbl.get(s)
        if tok is not None:
            return tok
        salt = _ZOBRIST_DOMAIN_SALTS[domain]
        if s.isdigit():
            seed_v = (int(s) ^ salt) & _MASK64
        else:
            # Deterministic 64-bit FNV-1a fold over UTF-8 bytes so non-numeric IDs are process-independent
            acc = (0xCBF29CE484222325 ^ salt) & _MASK64
            for b in s.encode("utf-8"):
                acc = ((acc ^ b) * 0x100000001B3) & _MASK64
            seed_v = acc
        tok = splitmix64(seed_v)
        tbl[s] = tok
        return tok

    def hash_nodes(self, nodes: Iterable[str], domain: int = 0) -> int:
        """Order-independent 64-bit Zobrist XOR hash of unique node IDs in ``nodes``."""
        h = 0
        seen: set[str] = set()
        for n in nodes:
            s = str(n)
            if s not in seen:
                seen.add(s)
                h ^= self.node_token(s, domain)
        return h

    def hash_tree(
        self,
        nodes: Iterable[str],
        ws1: Iterable[str] = (),
        ws2: Iterable[str] = (),
    ) -> int:
        """Compute combined 64-bit SplitMix64 Zobrist hash for ``(shared, ws1, ws2)``."""
        return self.hash_nodes(nodes, 0) ^ self.hash_nodes(ws1, 1) ^ self.hash_nodes(ws2, 2)

    def xor_swap(self, base_hash: int, drop_nid: str, add_nid: str, domain: int = 0) -> int:
        """O(1) incremental Zobrist update for swapping ``drop_nid -> add_nid`` in ``domain``."""
        return base_hash ^ self.node_token(drop_nid, domain) ^ self.node_token(add_nid, domain)


class ZobristStateCache:
    """Collision-safe 64-bit SplitMix64 Zobrist transposition cache with mandatory exact-key confirmation.

    Indexes entries by ``(tree_zobrist_64, bars_key, disc_key)`` for fast O(1) passive-swap
    rejection/lookup, and ALWAYS confirms exact canonical ``_state_cache_key(...)`` equality on
    every hash match so zero collision false positives are mathematically possible.
    """

    def __init__(
        self,
        backing_cache: dict[Any, Any] | None = None,
        *,
        hasher: ZobristTreeHasher | None = None,
    ) -> None:
        self.hasher: ZobristTreeHasher = hasher if hasher is not None else ZobristTreeHasher()
        self._backing: dict[Any, Any] | None = backing_cache
        self._buckets: dict[tuple[int, Any, Any], list[tuple[tuple[Any, ...], Any]]] = {}
        self.hits = 0
        self.misses = 0
        self.collisions = 0
        if backing_cache:
            for k, v in backing_cache.items():
                if isinstance(k, tuple) and len(k) == 5:
                    z_t = self.hasher.hash_tree(k[0], k[1], k[2])
                    bkey = (z_t, k[3], k[4])
                    self._buckets.setdefault(bkey, []).append((k, v))

    def lookup(
        self,
        exact_key: tuple[Any, ...],
        *,
        tree_hash: int | None = None,
    ) -> tuple[bool, Any]:
        """Look up ``exact_key`` via Zobrist bucket, ALWAYS confirming ``stored_key == exact_key``."""
        z_t = tree_hash if tree_hash is not None else self.hasher.hash_tree(exact_key[0], exact_key[1], exact_key[2])
        bucket = self._buckets.get((z_t, exact_key[3], exact_key[4]))
        if bucket is None:
            self.misses += 1
            return False, None
        for stored_key, stored_val in bucket:
            if stored_key == exact_key:
                self.hits += 1
                return True, stored_val
        self.collisions += 1
        self.misses += 1
        return False, None

    def lookup_with_lazy_key(
        self,
        tree_hash: int,
        bars_k: Any,
        disc_k: Any,
        exact_key_fn: Callable[[], tuple[Any, ...]],
    ) -> tuple[bool, Any, tuple[Any, ...] | None]:
        """O(1) Zobrist probe that only constructs ``exact_key`` when a hash bucket matches."""
        bucket = self._buckets.get((tree_hash, bars_k, disc_k))
        if bucket is None:
            self.misses += 1
            return False, None, None
        exact_key = exact_key_fn()
        for stored_key, stored_val in bucket:
            if stored_key == exact_key:
                self.hits += 1
                return True, stored_val, exact_key
        self.collisions += 1
        self.misses += 1
        return False, None, exact_key

    def store(
        self,
        exact_key: tuple[Any, ...],
        value: Any,
        *,
        tree_hash: int | None = None,
    ) -> None:
        """Store ``(exact_key, value)`` in its Zobrist bucket (preserving colliding distinct keys)."""
        z_t = tree_hash if tree_hash is not None else self.hasher.hash_tree(exact_key[0], exact_key[1], exact_key[2])
        bkey = (z_t, exact_key[3], exact_key[4])
        bucket = self._buckets.get(bkey)
        if bucket is None:
            self._buckets[bkey] = [(exact_key, value)]
        else:
            for i, (stored_key, _) in enumerate(bucket):
                if stored_key == exact_key:
                    bucket[i] = (exact_key, value)
                    break
            else:
                bucket.append((exact_key, value))
        if self._backing is not None:
            self._backing[exact_key] = value


def _build_reverse_unlock_index(
    unlock_prereqs: Mapping[str, frozenset[str]],
) -> dict[str, list[str]]:
    """Map each prerequisite node ID to all nodes whose unlockConstraint requires it."""
    rev: dict[str, list[str]] = {}
    for nid, reqs in unlock_prereqs.items():
        for r in reqs:
            rev.setdefault(r, []).append(nid)
    return rev


def _articulation_points(nodes: set[str], adj: Mapping[str, Sequence[str]]) -> tuple[set[str], int]:
    """Delegate Tarjan articulation-point DFS to canonical ``core.tree_graph.articulation_points``."""
    return articulation_points(nodes, adj)


def _unlock_ok_after_swap(
    u: str,
    v: str,
    new_tree: set[str],
    base_ok: bool,
    unlock_prereqs: Mapping[str, frozenset[str]],
    rev_unlock: Mapping[str, list[str]],
    tg: TreeGraph,
) -> bool:
    """O(1) unlock-constraint check when swapping ``u -> v`` from a tree with known ``base_ok``."""
    if not base_ok:
        return tg.satisfies_unlock_constraints(new_tree)
    reqs_v = unlock_prereqs.get(v)
    if reqs_v and not reqs_v.issubset(new_tree):
        return False
    deps_u = rev_unlock.get(u)
    if deps_u:
        for dep in deps_u:
            if dep in new_tree:
                return False
    return True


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


def _is_connected_to_root(nodes_with_root: set[str], root: str, tg: TreeGraph) -> bool:
    """Return True iff ``nodes_with_root`` forms a single connected component containing ``root``."""
    if not nodes_with_root or root not in nodes_with_root:
        return False
    target = len(nodes_with_root)
    if target == 1:
        return True
    seen: set[str] = {root}
    dq: deque[str] = deque([root])
    adj = tg.adj
    while dq:
        cur_n = dq.popleft()
        for nb in adj.get(cur_n, ()):
            if nb in nodes_with_root and nb not in seen:
                seen.add(nb)
                if len(seen) == target:
                    return True
                dq.append(nb)
    return len(seen) == target


def _enumerate_legal_shared_ws_1for1_swaps(
    shared_nodes: Iterable[str],
    ws1_nodes: Iterable[str],
    ws2_nodes: Iterable[str],
    root: str,
    tg: TreeGraph,
    *,
    ws3_nodes: Iterable[str] = (),
    required_nodes: Iterable[str] = (),
    forbidden_nodes: Iterable[str] = (),
    max_sockets: int | None = None,
    min_sockets: int | None = None,
) -> list[tuple[str, str]]:
    """Enumerate 100% of legal shared 1-for-1 swaps ``(drop_u, add_v)`` on a split WS1/WS2(/WS3) tree.

    Enforces:
      - ``shared``, ``ws1``, ``ws2`` (and ``ws3`` if present) remain pairwise disjoint (and disjoint from ``root``).
      - ``new_shared | ws1``, ``new_shared | ws2`` (and ``new_shared | ws3`` when non-empty) stay connected
        to ``root`` (including articulation-reconnecting bridge swaps across all weapon-set trees!).
      - Every effective weapon-set tree satisfies ``unlockConstraint`` and attribute-node hygiene,
        and ``new_shared`` obeys ``min_sockets`` / ``max_sockets``.
    """
    root_s = str(root)
    w1_set = {str(x) for x in ws1_nodes} - {root_s}
    w2_set = {str(x) for x in ws2_nodes} - {root_s}
    w3_set = {str(x) for x in ws3_nodes} - {root_s}
    shared_set = ({str(x) for x in shared_nodes} - {root_s}) - w1_set - w2_set - w3_set
    req_set = {str(x) for x in required_nodes} - {root_s}
    forb_set = (({str(x) for x in forbidden_nodes} | set(BANNED_PLAYFEEL_KEYSTONES)) - {root_s}) - req_set

    eff_nodes = tg.eff_nodes

    # Native Blood dense CSR enumeration for connectivity + Tarjan AP + unlock prereqs +
    # socket bounds + exact attribute-node hygiene (grows buffer if truncated).
    if root_s not in eff_nodes:
        return []
    csr = _get_or_build_hygiene_csr(tg, allow_build=True)
    if csr is None:
        raise RuntimeError("Failed to build CSR cache for exact_polish._enumerate_legal_shared_ws_1for1_swaps")
    import ctypes

    (
        n,
        nids,
        nid_to_idx,
        c_aoff,
        c_adst,
        _c_nid_key,
        c_sock,
        c_attr,
        c_imp,
        c_unodes,
        c_uoff,
        c_ureq,
        n_unl,
        *_rest,
    ) = csr
    root_i = nid_to_idx.get(root_s)
    if root_i is None or not all(x in nid_to_idx for x in (shared_set | w1_set | w2_set | w3_set)):
        raise RuntimeError("Unmapped node ID in exact_polish._enumerate_legal_shared_ws_1for1_swaps")
    sh_i = [nid_to_idx[x] for x in shared_set]
    w1_i = [nid_to_idx[x] for x in w1_set]
    w2_i = [nid_to_idx[x] for x in w2_set]
    w3_i = [nid_to_idx[x] for x in w3_set]
    rq_i = [nid_to_idx[x] for x in req_set if x in nid_to_idx]
    fb_i = [nid_to_idx[x] for x in forb_set if x in nid_to_idx]
    max_out = max(4096, len(shared_set) * 256)
    while True:
        out_u = (ctypes.c_int32 * max_out)()
        out_v = (ctypes.c_int32 * max_out)()
        cnt_b = _bb.enumerate_legal_shared_ws_1for1_swaps_blood(
            n,
            c_aoff,
            len(c_aoff),
            c_adst,
            len(c_adst),
            c_sock,
            c_attr,
            c_imp,
            sh_i,
            w1_i,
            w2_i,
            w3_i,
            root_i,
            rq_i,
            fb_i,
            -1 if min_sockets is None else int(min_sockets),
            -1 if max_sockets is None else int(max_sockets),
            c_unodes,
            n_unl,
            c_uoff,
            len(c_uoff),
            c_ureq,
            len(c_ureq),
            out_u,
            out_v,
            max_out,
        )
        if cnt_b is None:
            raise RuntimeError("Blood enumerate_legal_shared_ws_1for1_swaps returned None")
        if cnt_b < max_out:
            b_out = [(nids[int(out_u[k])], nids[int(out_v[k])]) for k in range(max(0, cnt_b))]
            b_out.sort(key=lambda p: (_nid_key(p[0]), _nid_key(p[1])))
            return b_out
        max_out *= 4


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
    ws3_nodes: Iterable[str] = (),
    node_weights: Mapping[str, float] | None = None,
    required_nodes: Iterable[str] = (),
    forbidden_nodes: Iterable[str] = (),
    max_sockets: int | None = None,
    min_sockets: int | None = None,
    max_rounds: int = 12,
    max_branch_size: int = 6,
    tol: float = 1e-7,
    deadline: float | None = None,
) -> tuple[list[str], float, dict[str, Any], int, bool]:
    """Exhaustive shared-tree 1-for-1 + leaf-branch (up to ``max_branch_size``) polish on a split WS1/WS2/WS3 tree.

    Includes 2-node ``(attr_parent + dead_leaf) -> 2 positive frontier nodes`` and wheel-closing
    redundant-attribute collapse swaps while keeping ``shared``, ``ws1``, ``ws2``, ``ws3`` pairwise disjoint and
    ALL active weapon-set unions connected, unlock-legal, and hygiene-clean.
    """
    root_s = str(root)
    w1_set = {str(x) for x in ws1_nodes} - {root_s}
    w2_set = {str(x) for x in ws2_nodes} - {root_s}
    w3_set = {str(x) for x in ws3_nodes} - {root_s}
    req_set = {str(x) for x in required_nodes} - {root_s}
    forb_set = (({str(x) for x in forbidden_nodes} | w3_set | set(BANNED_PLAYFEEL_KEYSTONES)) - {root_s}) - req_set
    nw = dict(node_weights or {})
    sort_n = lambda xs: sorted(xs, key=_nid_key)
    unlock_prereqs = getattr(tg, "unlock_prereqs", {})
    rev_unlock = _build_reverse_unlock_index(unlock_prereqs)

    cur_sh = sort_n(({str(x) for x in shared_nodes} - {root_s}) - w1_set - w2_set - w3_set)
    best_sc = float(cur_score)
    best_meta = dict(cur_meta)
    total_evals = 0
    converged = False

    def _make_split_legal(
        sh_set: set[str],
    ) -> tuple[Callable[[set[str]], bool], set[str], int, set[str], int, set[str], int]:
        full1 = sh_set | w1_set | {root_s}
        full2 = sh_set | w2_set | {root_s}
        full3 = (sh_set | w3_set | {root_s}) if w3_set else set()
        base1_u_ok = tg.satisfies_unlock_constraints(sh_set | w1_set)
        base2_u_ok = tg.satisfies_unlock_constraints(sh_set | w2_set)
        base3_u_ok = tg.satisfies_unlock_constraints(sh_set | w3_set) if w3_set else True
        ap1, base_c1 = _articulation_points(full1, tg.adj)
        ap2, base_c2 = _articulation_points(full2, tg.adj)
        ap3, base_c3 = _articulation_points(full3, tg.adj) if w3_set else (set(), 1)
        tg_attr = getattr(tg, "attr_nodes", None)
        tg_imp = getattr(tg, "important_nodes", None)
        check_sockets = max_sockets is not None or min_sockets is not None

        def _split_legal(cand_sh: set[str]) -> bool:
            if len(cand_sh) != len(sh_set):
                return False
            if (cand_sh & w1_set) or (cand_sh & w2_set) or (cand_sh & w3_set) or (cand_sh & forb_set):
                return False
            if not req_set.issubset(cand_sh | w1_set | w2_set | w3_set):
                return False
            if check_sockets:
                scnt = sum(1 for x in cand_sh if tg.eff_nodes.get(x, {}).get("isJewelSocket"))
                if max_sockets is not None and scnt > max_sockets:
                    return False
                if min_sockets is not None and scnt < min_sockets:
                    return False
            dropped = sh_set - cand_sh
            added = cand_sh - sh_set
            eff1 = cand_sh | w1_set
            eff2 = cand_sh | w2_set
            eff3 = (cand_sh | w3_set) if w3_set else set()
            if len(dropped) == 1 and len(added) == 1:
                u = next(iter(dropped))
                v = next(iter(added))
                nbs = tg.adj.get(v, ())
                if base_c1 == 1 and u not in ap1:
                    if not any(nb != u and nb in full1 for nb in nbs):
                        return False
                elif not _is_connected_to_root(eff1 | {root_s}, root_s, tg):
                    return False
                if base_c2 == 1 and u not in ap2:
                    if not any(nb != u and nb in full2 for nb in nbs):
                        return False
                elif not _is_connected_to_root(eff2 | {root_s}, root_s, tg):
                    return False
                if w3_set:
                    if base_c3 == 1 and u not in ap3:
                        if not any(nb != u and nb in full3 for nb in nbs):
                            return False
                    elif not _is_connected_to_root(eff3 | {root_s}, root_s, tg):
                        return False
                if not _unlock_ok_after_swap(u, v, eff1, base1_u_ok, unlock_prereqs, rev_unlock, tg):
                    return False
                if not _unlock_ok_after_swap(u, v, eff2, base2_u_ok, unlock_prereqs, rev_unlock, tg):
                    return False
                if w3_set and not _unlock_ok_after_swap(u, v, eff3, base3_u_ok, unlock_prereqs, rev_unlock, tg):
                    return False
            else:
                if not _is_connected_to_root(eff1 | {root_s}, root_s, tg):
                    return False
                if not _is_connected_to_root(eff2 | {root_s}, root_s, tg):
                    return False
                if w3_set and not _is_connected_to_root(eff3 | {root_s}, root_s, tg):
                    return False
                if base1_u_ok:
                    for a in added:
                        reqs_a = unlock_prereqs.get(a)
                        if reqs_a and not reqs_a.issubset(eff1):
                            return False
                    for d in dropped:
                        deps_d = rev_unlock.get(d)
                        if deps_d:
                            for dep in deps_d:
                                if dep in eff1:
                                    return False
                elif not tg.satisfies_unlock_constraints(eff1):
                    return False
                if base2_u_ok:
                    for a in added:
                        reqs_a = unlock_prereqs.get(a)
                        if reqs_a and not reqs_a.issubset(eff2):
                            return False
                    for d in dropped:
                        deps_d = rev_unlock.get(d)
                        if deps_d:
                            for dep in deps_d:
                                if dep in eff2:
                                    return False
                elif not tg.satisfies_unlock_constraints(eff2):
                    return False
                if w3_set:
                    if base3_u_ok:
                        for a in added:
                            reqs_a = unlock_prereqs.get(a)
                            if reqs_a and not reqs_a.issubset(eff3):
                                return False
                        for d in dropped:
                            deps_d = rev_unlock.get(d)
                            if deps_d:
                                for dep in deps_d:
                                    if dep in eff3:
                                        return False
                    elif not tg.satisfies_unlock_constraints(eff3):
                        return False
            if not is_attribute_node_hygiene_clean_with_tg(
                eff1, tg, root=root_s, attr_nodes=tg_attr, important_nodes=tg_imp
            ):
                return False
            if not is_attribute_node_hygiene_clean_with_tg(
                eff2, tg, root=root_s, attr_nodes=tg_attr, important_nodes=tg_imp
            ):
                return False
            return (not w3_set) or is_attribute_node_hygiene_clean_with_tg(
                eff3, tg, root=root_s, attr_nodes=tg_attr, important_nodes=tg_imp
            )

        return _split_legal, ap1, base_c1, ap2, base_c2, ap3, base_c3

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
            ws3_nodes=w3_set,
        )
        if swaps_1:
            cands_1 = [sort_n((sh_set - {u}) | {v}) for u, v in swaps_1]
            outs_1 = eval_batch_shared_fn(cands_1)
            total_evals += len(cands_1)
            imp_1: list[tuple[float, str, str, list[str], dict[str, Any]]] = []
            for (u, v), cand_nl, ev in zip(swaps_1, cands_1, outs_1, strict=True):
                if ev is not None and float(ev[0]) > best_sc + tol:
                    imp_1.append((float(ev[0]), u, v, cand_nl, dict(ev[1])))
            if imp_1:
                imp_1.sort(key=lambda x: (-x[0], _nid_key(x[1]), _nid_key(x[2])))
                best_sc, u0, v0, cur_sh, best_meta = imp_1[0]
                if len(imp_1) >= 2 and (deadline is None or time.perf_counter() < deadline):
                    cur_sh_set = set(cur_sh)
                    used_nodes = {u0, v0}
                    cur_split_legal = _make_split_legal(cur_sh_set)[0]
                    extra_accepted = 0
                    trial_attempts = 0
                    for _sc_k, u_k, v_k, _cand_k, _meta_k in imp_1[1:]:
                        if extra_accepted >= 3 or trial_attempts >= 6:
                            break
                        if deadline is not None and time.perf_counter() >= deadline:
                            break
                        if u_k in used_nodes or v_k in used_nodes or u_k not in cur_sh_set or v_k in cur_sh_set:
                            continue
                        trial_set = (cur_sh_set - {u_k}) | {v_k}
                        if not cur_split_legal(trial_set):
                            continue
                        trial_sh = sort_n(trial_set)
                        ev_list = eval_batch_shared_fn([trial_sh])
                        total_evals += 1
                        trial_attempts += 1
                        ev_k = ev_list[0] if ev_list else None
                        if ev_k is not None and float(ev_k[0]) > best_sc + tol:
                            best_sc, cur_sh, best_meta = float(ev_k[0]), trial_sh, dict(ev_k[1])
                            cur_sh_set = trial_set
                            used_nodes.update((u_k, v_k))
                            extra_accepted += 1
                            if extra_accepted < 3:
                                cur_split_legal = _make_split_legal(cur_sh_set)[0]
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
        # Keep only shared branches whose removal leaves eff1, eff2, and eff3 connected & hygiene-clean
        valid_rem: list[tuple[str, ...]] = []
        tg_attr_b = getattr(tg, "attr_nodes", None)
        tg_imp_b = getattr(tg, "important_nodes", None)
        for rem_t in rem_branches:
            rem_s = set(rem_t)
            base_sh = sh_set - rem_s
            e1 = base_sh | w1_set
            e2 = base_sh | w2_set
            e3 = base_sh | w3_set
            if (
                _is_connected_to_root(e1 | {root_s}, root_s, tg)
                and _is_connected_to_root(e2 | {root_s}, root_s, tg)
                and (not w3_set or _is_connected_to_root(e3 | {root_s}, root_s, tg))
                and tg.satisfies_unlock_constraints(e1)
                and tg.satisfies_unlock_constraints(e2)
                and (not w3_set or tg.satisfies_unlock_constraints(e3))
                and is_attribute_node_hygiene_clean_with_tg(
                    e1, tg, root=root_s, attr_nodes=tg_attr_b, important_nodes=tg_imp_b
                )
                and is_attribute_node_hygiene_clean_with_tg(
                    e2, tg, root=root_s, attr_nodes=tg_attr_b, important_nodes=tg_imp_b
                )
                and (
                    not w3_set
                    or is_attribute_node_hygiene_clean_with_tg(
                        e3, tg, root=root_s, attr_nodes=tg_attr_b, important_nodes=tg_imp_b
                    )
                )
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
        _split_legal, ap1_w, base_c1_w, ap2_w, base_c2_w, ap3_w, base_c3_w = _make_split_legal(sh_set)
        cand_pool_b: list[tuple[float, tuple[str, ...], set[str]]] = []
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
                seen_b.add(ckey)
                est_d = sum(float(nw.get(x, 0.0)) for x in add_t) - rem_w
                cand_pool_b.append((est_d, ckey, cand_sh))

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
            key=lambda x: (-float(nw.get(x, 0.0)), _nid_key(x)),
        )
        wheel_vs = [
            v
            for v in fr_shared
            if sum(1 for nb in tg.adj.get(v, ()) if nb in full1) >= 2
            or sum(1 for nb in tg.adj.get(v, ()) if nb in full2) >= 2
        ][:10]
        wheel_us = sorted(
            (u for u in sh_set if u not in req_set),
            key=lambda x: (float(nw.get(x, 0.0)), _nid_key(x)),
        )[:10]
        # Reuse induced articulation points + component counts from `_make_split_legal` and
        # precompute 2-hop neighborhoods so we skip pairs (v, u) that cannot disconnect/repair or
        # close a cycle before running Blood CSR hygiene checks (only falling back to full Python
        # `audit_attribute_node_hygiene` on trees that actually fail the CSR clean check).
        full3_w = (sh_set | w3_set | {root_s}) if w3_set else set()
        v_nbs1 = {v: frozenset(nb for nb in tg.adj.get(v, ()) if nb in full1) for v in wheel_vs}
        v_nbs2 = {v: frozenset(nb for nb in tg.adj.get(v, ()) if nb in full2) for v in wheel_vs}
        for v in wheel_vs:
            vn1 = v_nbs1[v]
            vn2 = v_nbs2[v]
            v_touch = vn1 | vn2 | {nb2 for nb in (vn1 | vn2) for nb2 in tg.adj.get(nb, ()) if nb2 in occupied}
            for u in wheel_us:
                if u not in v_touch and u not in ap1_w and u not in ap2_w:
                    continue
                cand1 = (sh_set - {u}) | {v}
                e1 = cand1 | w1_set
                e2 = cand1 | w2_set
                e3 = cand1 | w3_set
                if base_c1_w == 1 and u not in ap1_w:
                    if len(vn1) < 2 and u in vn1:
                        continue
                elif not _is_connected_to_root(e1 | {root_s}, root_s, tg):
                    continue
                if base_c2_w == 1 and u not in ap2_w:
                    if len(vn2) < 2 and u in vn2:
                        continue
                elif not _is_connected_to_root(e2 | {root_s}, root_s, tg):
                    continue
                if w3_set:
                    if base_c3_w == 1 and u not in ap3_w:
                        if not any(nb != u and nb in full3_w for nb in tg.adj.get(v, ())):
                            continue
                    elif not _is_connected_to_root(e3 | {root_s}, root_s, tg):
                        continue
                clean1 = is_attribute_node_hygiene_clean_with_tg(
                    e1, tg, root=root_s, attr_nodes=tg_attr_b, important_nodes=tg_imp_b
                )
                clean2 = is_attribute_node_hygiene_clean_with_tg(
                    e2, tg, root=root_s, attr_nodes=tg_attr_b, important_nodes=tg_imp_b
                )
                clean3 = (not w3_set) or is_attribute_node_hygiene_clean_with_tg(
                    e3, tg, root=root_s, attr_nodes=tg_attr_b, important_nodes=tg_imp_b
                )
                if clean1 and clean2 and clean3:
                    continue
                # Collapse any newly redundant/dead-end/zero-notable shared attr node and validate
                # `audit_attribute_node_hygiene` AFTER collapse via `_split_legal(cand_sh)`.
                bad_attrs: set[str] = set()
                if not clean1:
                    h1 = audit_attribute_node_hygiene(
                        e1, tg.adj, tg.eff_nodes, root=root_s, attr_nodes=tg_attr_b, important_nodes=tg_imp_b
                    )
                    bad_attrs |= set(h1.redundant_attrs) | set(h1.dead_end_attrs) | set(h1.zero_notable_sub_attrs)
                if not clean2:
                    h2 = audit_attribute_node_hygiene(
                        e2, tg.adj, tg.eff_nodes, root=root_s, attr_nodes=tg_attr_b, important_nodes=tg_imp_b
                    )
                    bad_attrs |= set(h2.redundant_attrs) | set(h2.dead_end_attrs) | set(h2.zero_notable_sub_attrs)
                if not clean3:
                    h3 = audit_attribute_node_hygiene(
                        e3, tg.adj, tg.eff_nodes, root=root_s, attr_nodes=tg_attr_b, important_nodes=tg_imp_b
                    )
                    bad_attrs |= set(h3.redundant_attrs) | set(h3.dead_end_attrs) | set(h3.zero_notable_sub_attrs)
                red_attrs = (bad_attrs & sh_set) - req_set - {u}
                for r_attr in sorted(red_attrs):
                    for v2 in fr_shared[:8]:
                        if v2 == v:
                            continue
                        cand_sh = (sh_set - {u, r_attr}) | {v, v2}
                        ckey = tuple(sort_n(cand_sh))
                        if ckey in seen_b:
                            continue
                        seen_b.add(ckey)
                        est_d = (
                            float(nw.get(v, 0.0))
                            + float(nw.get(v2, 0.0))
                            - float(nw.get(u, 0.0))
                            - float(nw.get(r_attr, 0.0))
                        )
                        cand_pool_b.append((est_d, ckey, cand_sh))

        if not cand_pool_b:
            converged = True
            break
        cand_pool_b.sort(key=lambda x: (-x[0], x[1]))
        cands_b: list[list[str]] = []
        for _, ckey, cand_sh in cand_pool_b:
            if not _split_legal(cand_sh):
                continue
            cands_b.append(list(ckey))
            if len(cands_b) >= 80:
                break
        if not cands_b:
            converged = True
            break
        outs_b = eval_batch_shared_fn(cands_b)
        total_evals += len(cands_b)
        best_b: tuple[float, list[str], dict[str, Any]] | None = None
        for cand_nl, ev in zip(cands_b, outs_b, strict=True):
            if ev is not None and float(ev[0]) > best_sc + tol and (best_b is None or float(ev[0]) > best_b[0]):
                best_b = (float(ev[0]), cand_nl, dict(ev[1]))
        if best_b is not None:
            best_sc, cur_sh, best_meta = best_b
            continue
        converged = True
        break

    return cur_sh, best_sc, best_meta, total_evals, converged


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
    tier: str | None = None,
    max_links_by_skill: Mapping[str, int] | None = None,
    min_links_by_skill: Mapping[str, int] | None = None,
    candidate_pools_by_skill: Mapping[str, Iterable[str]] | None = None,
    forbidden_supports_by_skill: Mapping[str, Iterable[str]] | None = None,
    enable_2swap_supports: bool = True,
    enable_ws_split: bool = False,
    ws3_nodes: Sequence[str] = (),
    max_ws_points: int = 24,
    max_cycles: int = 4,
    tol: float = 1e-7,
    deadline: float | None = None,
    eval_cache: dict[Any, Any] | None = None,
) -> StagePolishResult:
    """Joint fixed-point polisher across supports (1+2-swap), passives (1-for-1 + bridges + branches), WS split & discrete slots."""
    nodes = sorted({str(n) for n in initial_nodes} - {str(root)}, key=_nid_key)
    ws1 = sorted({str(n) for n in initial_ws1} - {str(root)}, key=_nid_key)
    ws2 = sorted({str(n) for n in initial_ws2} - {str(root)}, key=_nid_key)
    bars = {str(k): tuple(str(x) for x in v) for k, v in initial_skill_bars.items()}
    disc = dict(initial_discrete or {})
    disc_doms = {str(k): list(v) for k, v in (discrete_domains or {}).items() if v}
    zcache = ZobristStateCache(backing_cache=eval_cache)
    _tree_memo: list[Any] = [None, None, None, None, None, None, 0]

    def _tree_key_and_hash(
        sh: list[str], w1: list[str], w2: list[str]
    ) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...], int]:
        if sh == _tree_memo[0] and w1 == _tree_memo[1] and w2 == _tree_memo[2]:
            return _tree_memo[3], _tree_memo[4], _tree_memo[5], _tree_memo[6]
        sh_k = tuple(sorted(sh, key=_nid_key))
        w1_k = tuple(sorted(w1, key=_nid_key))
        w2_k = tuple(sorted(w2, key=_nid_key))
        z_t = zcache.hasher.hash_tree(sh_k, w1_k, w2_k)
        _tree_memo[0] = list(sh)
        _tree_memo[1] = list(w1)
        _tree_memo[2] = list(w2)
        _tree_memo[3] = sh_k
        _tree_memo[4] = w1_k
        _tree_memo[5] = w2_k
        _tree_memo[6] = z_t
        return sh_k, w1_k, w2_k, z_t

    def _eval_cached(
        sh: list[str],
        w1: list[str],
        w2: list[str],
        b: dict[str, tuple[str, ...]],
        d: dict[str, Any],
    ) -> tuple[float, dict[str, Any]] | None:
        sh_k, w1_k, w2_k, z_t = _tree_key_and_hash(sh, w1, w2)
        bk = tuple((k, tuple(v)) for k, v in sorted(b.items()))
        dk = _disc_key(d)
        key = (sh_k, w1_k, w2_k, bk, dk)
        found, val = zcache.lookup(key, tree_hash=z_t)
        if not found:
            val = eval_fn(sh, w1, w2, b, d)
            zcache.store(key, val, tree_hash=z_t)
        return val

    def _eval_batch_cached(
        items: list[tuple[list[str], list[str], list[str], dict[str, tuple[str, ...]], dict[str, Any]]],
    ) -> list[tuple[float, dict[str, Any]] | None]:
        """Deduplicate candidate states via 64-bit SplitMix64 Zobrist index + exact canonical key equality."""
        if not items:
            return []
        keys: list[tuple[Any, ...]] = []
        z_hashes: list[int] = []
        for sh, w1, w2, b, d in items:
            sh_k, w1_k, w2_k, z_t = _tree_key_and_hash(sh, w1, w2)
            keys.append((sh_k, w1_k, w2_k, tuple((k, tuple(v)) for k, v in sorted(b.items())), _disc_key(d)))
            z_hashes.append(z_t)
        results: list[tuple[float, dict[str, Any]] | None] = [None] * len(items)
        miss_indices: list[int] = []
        to_run: list[tuple[list[str], list[str], list[str], dict[str, tuple[str, ...]], dict[str, Any]]] = []
        to_run_keys: list[tuple[Any, ...]] = []
        to_run_z: list[int] = []
        seen_keys: set[tuple[Any, ...]] = set()
        for idx, (key, z_t, it) in enumerate(zip(keys, z_hashes, items, strict=True)):
            found, val = zcache.lookup(key, tree_hash=z_t)
            if found:
                results[idx] = val
                continue
            miss_indices.append(idx)
            if key in seen_keys:
                continue
            seen_keys.add(key)
            to_run_keys.append(key)
            to_run_z.append(z_t)
            to_run.append(it)
        if to_run:
            if eval_batch_fn is not None and len(to_run) > 1:
                outs = eval_batch_fn(to_run)
            else:
                outs = [eval_fn(*it) for it in to_run]
            for key, z_t, out in zip(to_run_keys, to_run_z, outs, strict=True):
                zcache.store(key, out, tree_hash=z_t)
            for idx in miss_indices:
                _, results[idx] = zcache.lookup(keys[idx], tree_hash=z_hashes[idx])
        return results

    init_ev = _eval_cached(nodes, ws1, ws2, bars, disc)
    if init_ev is None:
        raise RuntimeError("polish_stage_to_fixed_point: initial state failed eval_fn!")
    score, meta = float(init_ev[0]), dict(init_ev[1])

    cycles = 0
    converged = False
    stats: dict[str, Any] = {
        "support_evals": 0,
        "passive_evals": 0,
        "ws_evals": 0,
        "discrete_evals": 0,
        "supports_complete": False,
        "passives_complete": False,
        "ws_complete": False,
        "discrete_complete": False,
    }

    for _ in range(max_cycles):
        if deadline is not None and time.perf_counter() >= deadline:
            break
        cycles += 1
        start_score = score
        cycle_complete = True
        has_ws_round = bool(enable_ws_split)
        has_disc_round = any(any(v != disc.get(k) for v in vals) for k, vals in disc_doms.items())
        cyc_sup_ok = not bars
        cyc_pas_ok = False
        cyc_ws_ok = not has_ws_round
        cyc_disc_ok = not has_disc_round

        # 1. Exact 1-swap + 2-swap + cross-skill Lineage transfer supports across ALL active skills
        if bars:
            now_s = time.perf_counter()
            if deadline is not None and now_s >= deadline:
                cyc_sup_ok = False
                cycle_complete = False
            else:
                if deadline is not None and cycles == 1:
                    # Cap round-1 supports to <=35% of remaining time (min 0.5s when remaining >= 1.5s)
                    # so passive 1-for-1, WS split, and discrete polish are never starved.
                    rem_s = deadline - now_s
                    sup_budget = max(0.5, 0.35 * rem_s) if rem_s >= 1.5 else 0.35 * rem_s
                    sup_dl: float | None = min(deadline, now_s + sup_budget)
                else:
                    sup_dl = deadline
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
                    tier=tier,
                    max_links_by_skill=max_links_by_skill,
                    min_links_by_skill=min_links_by_skill,
                    candidate_pools_by_skill=candidate_pools_by_skill,
                    forbidden_by_skill=forbidden_supports_by_skill,
                    enable_2swap=enable_2swap_supports,
                    tol=tol,
                    deadline=sup_dl,
                )
                stats["support_evals"] += sres.total_evals
                cyc_sup_ok = bool(sres.converged)
                if not cyc_sup_ok:
                    cycle_complete = False
                if sres.score > score + tol:
                    bars = sres.skill_bars
                    score = sres.score
                    meta = sres.meta

        # 2. Exhaustive 1-for-1 (incl. bridge swaps!) + branch swaps on base/shared tree (BOTH unsplit & split!)
        now_p = time.perf_counter()
        if deadline is not None and now_p >= deadline:
            cyc_pas_ok = False
            cycle_complete = False
        else:
            if deadline is not None and cycles == 1 and (has_ws_round or has_disc_round):
                rem_p = deadline - now_p
                pas_w = 2.0
                rem_w = pas_w + (1.5 if has_ws_round else 0.0) + (1.0 if has_disc_round else 0.0)
                pas_dl: float | None = min(deadline, now_p + rem_p * (pas_w / rem_w))
            else:
                pas_dl = deadline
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

            if not ws1 and not ws2 and not ws3_nodes:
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
                    max_branch_size=6,
                    allow_attribute_frontier=True,
                    tol=tol,
                    deadline=pas_dl,
                )
                stats["passive_evals"] += int(p_st.get("evals", 0))
                cyc_pas_ok = bool(p_st.get("converged", 0) != 0)
                if not cyc_pas_ok:
                    cycle_complete = False
            else:

                def _split_eval_batch(
                    n_lists: list[list[str]],
                    _w1: list[str] = _w1_p,
                    _w2: list[str] = _w2_p,
                    _b: dict[str, tuple[str, ...]] = _b_p,
                    _d: dict[str, Any] = _d_p,
                ) -> list[tuple[float, dict[str, Any]] | None]:
                    return _eval_batch_cached([(nl, _w1, _w2, _b, _d) for nl in n_lists])

                p_nodes, p_sc, p_meta, split_evals, split_converged = _polish_shared_split_tree(
                    nodes,
                    ws1,
                    ws2,
                    root,
                    tg,
                    _split_eval_batch,
                    score,
                    meta,
                    ws3_nodes=ws3_nodes,
                    node_weights=node_weights,
                    required_nodes=required_nodes,
                    forbidden_nodes=forbidden_nodes,
                    max_sockets=max_sockets,
                    min_sockets=min_sockets,
                    max_branch_size=6,
                    tol=tol,
                    deadline=pas_dl,
                )
                stats["passive_evals"] += split_evals
                cyc_pas_ok = bool(split_converged)
                if not cyc_pas_ok:
                    cycle_complete = False
            if p_sc > score + tol:
                nodes = p_nodes
                score = p_sc
                meta = p_meta

        # 3. Optional Weapon Set I / II split polish
        if has_ws_round:
            now_w = time.perf_counter()
            if deadline is not None and now_w >= deadline:
                cyc_ws_ok = False
                cycle_complete = False
            else:
                if deadline is not None and cycles == 1 and has_disc_round:
                    rem_w_s = deadline - now_w
                    ws_dl: float | None = min(deadline, now_w + rem_w_s * (1.5 / 2.5))
                else:
                    ws_dl = deadline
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
                    ws3_nodes=ws3_nodes,
                    allow_ws3=bool(ws3_nodes),
                    eval_batch_fn=w_batch,
                    clear_node_weights=clear_node_weights or node_weights,
                    boss_node_weights=boss_node_weights or node_weights,
                    max_ws_points=max_ws_points,
                    required_nodes=required_nodes,
                    forbidden_nodes=forbidden_nodes,
                    deadline=ws_dl,
                    tol=tol,
                )
                stats["ws_evals"] += wres.evals
                cyc_ws_ok = bool(wres.converged)
                if not cyc_ws_ok:
                    cycle_complete = False
                if wres.score > score + tol:
                    nodes = wres.shared_nodes
                    ws1 = wres.ws1_nodes
                    ws2 = wres.ws2_nodes
                    score = wres.score
                    meta = wres.meta

        # 4. Discrete single-slot polish (anoints, runes, jewels, Spirit presets)
        if has_disc_round:
            cyc_disc_ok = True
            for key, vals in disc_doms.items():
                if deadline is not None and time.perf_counter() >= deadline:
                    cyc_disc_ok = False
                    cycle_complete = False
                    break
                cur_v = disc.get(key)
                cands = [v for v in vals if v != cur_v]
                if not cands:
                    continue
                n_k, w1_k, w2_k, z_cur_tree = _tree_key_and_hash(nodes, ws1, ws2)
                b_k = _bars_key(bars)
                key_s = str(key)
                base_key = (n_k, w1_k, w2_k, b_k, _disc_key(disc))
                c_keys = [_replace_discrete_in_key(base_key, key_s, v) for v in cands]
                to_run: list[tuple[list[str], list[str], list[str], dict[str, tuple[str, ...]], dict[str, Any]]] = []
                to_run_keys: list[tuple[Any, ...]] = []
                seen_keys: set[tuple[Any, ...]] = set()
                outs: list[tuple[float, dict[str, Any]] | None] = [None] * len(c_keys)
                miss_idxs: list[int] = []
                for idx_c, (ck, v) in enumerate(zip(c_keys, cands, strict=True)):
                    found_c, val_c = zcache.lookup(ck, tree_hash=z_cur_tree)
                    if found_c:
                        outs[idx_c] = val_c
                        continue
                    miss_idxs.append(idx_c)
                    if ck in seen_keys:
                        continue
                    seen_keys.add(ck)
                    to_run_keys.append(ck)
                    to_run.append((nodes, ws1, ws2, bars, {**disc, key: v}))
                if to_run:
                    if eval_batch_fn is not None and len(to_run) > 1:
                        r_outs = eval_batch_fn(to_run)
                    else:
                        r_outs = [eval_fn(*it) for it in to_run]
                    for ck, out in zip(to_run_keys, r_outs, strict=True):
                        zcache.store(ck, out, tree_hash=z_cur_tree)
                    for idx_c in miss_idxs:
                        _, outs[idx_c] = zcache.lookup(c_keys[idx_c], tree_hash=z_cur_tree)
                stats["discrete_evals"] += len(cands)
                for v, ev in zip(cands, outs, strict=True):
                    if ev is not None and float(ev[0]) > score + tol:
                        disc[key] = v
                        score = float(ev[0])
                        meta = dict(ev[1])

        if deadline is not None and time.perf_counter() >= deadline:
            cycle_complete = False
        stats["supports_complete"] = cyc_sup_ok
        stats["passives_complete"] = cyc_pas_ok
        stats["ws_complete"] = cyc_ws_ok
        stats["discrete_complete"] = cyc_disc_ok
        if score <= start_score + tol:
            if cycle_complete:
                converged = True
            break

    stats["zobrist_hits"] = zcache.hits
    stats["zobrist_misses"] = zcache.misses
    stats["zobrist_collisions"] = zcache.collisions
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
    extra_blocked: Iterable[str] = (),
    required_nodes: Iterable[str] = (),
    forbidden_nodes: Iterable[str] = (),
) -> list[tuple[str, str]]:
    """Enumerate 100% of legal 1-for-1 swaps ``(drop_u, add_v)`` within one weapon-set branch.

    Enforces PoE2 weapon-set rules: no keystones or jewel sockets in a weapon-set branch,
    disjointness from ``shared_nodes | other_ws | extra_blocked | {root}``, connectivity of
    ``shared | new_own_ws`` from ``root``, ``unlockConstraint`` satisfaction, and clean attribute-node hygiene.
    """
    root_s = str(root)
    sh_set = {str(x) for x in shared_nodes} - {root_s}
    own_set = {str(x) for x in own_ws} - {root_s} - sh_set
    oth_set = {str(x) for x in other_ws} - {root_s} - sh_set - own_set
    ext_set = {str(x) for x in extra_blocked} - {root_s}
    if not own_set:
        return []
    req_set = {str(x) for x in required_nodes} - {root_s}
    forb_set = (({str(x) for x in forbidden_nodes} | set(BANNED_PLAYFEEL_KEYSTONES)) - {root_s}) - req_set
    eff_nodes = tg.eff_nodes

    # Native Blood CSR enumeration (grows output buffer if truncated).
    if root_s not in eff_nodes:
        return []
    csr = _get_or_build_hygiene_csr(tg, allow_build=True)
    if csr is None:
        raise RuntimeError("Failed to build CSR cache for exact_polish._enumerate_legal_ws_branch_1for1_swaps")
    import ctypes

    (
        n,
        nids,
        nid_to_idx,
        c_aoff,
        c_adst,
        _c_nid_key,
        c_sock,
        c_attr,
        c_imp,
        c_unodes,
        c_uoff,
        c_ureq,
        n_unl,
        *_mid,
        branch_forb_idx,
    ) = csr
    root_i = nid_to_idx.get(root_s)
    if root_i is None or not all(x in nid_to_idx for x in (sh_set | own_set | oth_set | ext_set)):
        raise RuntimeError("Unmapped node ID in exact_polish._enumerate_legal_ws_branch_1for1_swaps")
    sh_i = [nid_to_idx[x] for x in sh_set]
    own_i = [nid_to_idx[x] for x in own_set]
    oth_i = [nid_to_idx[x] for x in oth_set]
    ext_i = [nid_to_idx[x] for x in ext_set]
    # Only pass allocated required nodes so unallocated keystones/ascendancy nodes stay forbidden.
    rq_i = [nid_to_idx[x] for x in req_set if x in nid_to_idx and x in (sh_set | own_set)]
    fb_set_i = set(branch_forb_idx)
    for x in forb_set:
        xi = nid_to_idx.get(x)
        if xi is not None:
            fb_set_i.add(xi)
    fb_i = sorted(fb_set_i)
    max_out = max(4096, len(own_set) * 256)
    while True:
        out_u = (ctypes.c_int32 * max_out)()
        out_v = (ctypes.c_int32 * max_out)()
        cnt_b = _bb.enumerate_legal_ws_branch_1for1_swaps_blood(
            n,
            c_aoff,
            len(c_aoff),
            c_adst,
            len(c_adst),
            c_sock,
            c_attr,
            c_imp,
            sh_i,
            own_i,
            oth_i,
            ext_i,
            1,
            root_i,
            rq_i,
            fb_i,
            c_unodes,
            n_unl,
            c_uoff,
            len(c_uoff),
            c_ureq,
            len(c_ureq),
            out_u,
            out_v,
            max_out,
        )
        if cnt_b is None:
            raise RuntimeError("Blood enumerate_legal_ws_branch_1for1_swaps returned None")
        if cnt_b < max_out:
            b_out = [(nids[int(out_u[k])], nids[int(out_v[k])]) for k in range(max(0, cnt_b))]
            b_out.sort(key=lambda p: (_nid_key(p[0]), _nid_key(p[1])))
            return b_out
        max_out *= 4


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
    eff_nodes = tg.eff_nodes

    # Native Blood CSR enumeration (grows output buffer if truncated).
    if root_s not in eff_nodes:
        return []
    csr = _get_or_build_hygiene_csr(tg, allow_build=True)
    if csr is None:
        raise RuntimeError("Failed to build CSR cache for exact_polish._enumerate_legal_ws_cross_swaps")
    import ctypes

    (
        n,
        nids,
        nid_to_idx,
        c_aoff,
        c_adst,
        _c_nid_key,
        c_sock,
        c_attr,
        c_imp,
        c_unodes,
        c_uoff,
        c_ureq,
        n_unl,
        *_rest,
    ) = csr
    root_i = nid_to_idx.get(root_s)
    if root_i is None or not all(x in nid_to_idx for x in (sh_set | w1_set | w2_set)):
        raise RuntimeError("Unmapped node ID in exact_polish._enumerate_legal_ws_cross_swaps")
    sh_i = [nid_to_idx[x] for x in sh_set]
    w1_i = [nid_to_idx[x] for x in w1_set]
    w2_i = [nid_to_idx[x] for x in w2_set]
    rq_i = [nid_to_idx[x] for x in req_set if x in nid_to_idx]
    max_out = max(4096, len(w1_set) * len(w2_set) + 1)
    while True:
        out_u = (ctypes.c_int32 * max_out)()
        out_v = (ctypes.c_int32 * max_out)()
        cnt_b = _bb.enumerate_legal_ws_cross_swaps_blood(
            n,
            c_aoff,
            len(c_aoff),
            c_adst,
            len(c_adst),
            c_sock,
            c_attr,
            c_imp,
            sh_i,
            w1_i,
            w2_i,
            (),
            root_i,
            rq_i,
            (),
            c_unodes,
            n_unl,
            c_uoff,
            len(c_uoff),
            c_ureq,
            len(c_ureq),
            out_u,
            out_v,
            max_out,
        )
        if cnt_b is None:
            raise RuntimeError("Blood enumerate_legal_ws_cross_swaps returned None")
        if cnt_b < max_out:
            b_out = [(nids[int(out_u[k])], nids[int(out_v[k])]) for k in range(max(0, cnt_b))]
            b_out.sort(key=lambda p: (_nid_key(p[0]), _nid_key(p[1])))
            return b_out
        max_out *= 4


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
    ws3_nodes: Sequence[str] | None = None,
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
    tier: str | None = None,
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
    """Independently verify 0 improving legal moves across passives (shared, bridge, WS1, WS2, WS3 & cross-set), 1+2-swap supports, and discrete slots."""
    w1 = sorted({str(n) for n in ws1_nodes} - {str(root)}, key=_nid_key)
    w2 = sorted({str(n) for n in ws2_nodes} - {str(root)}, key=_nid_key)
    w3 = sorted({str(n) for n in (ws3_nodes or ())} - {str(root)}, key=_nid_key)
    ws_union = set(w1) | set(w2) | set(w3)
    base_nodes = sorted(({str(n) for n in nodes} - {str(root)}) - ws_union, key=_nid_key)
    bars = {str(k): tuple(str(x) for x in v) for k, v in skill_bars.items()}
    disc = dict(discrete_choices or {})
    pools_map = {str(k): list(v) for k, v in (candidate_pools_by_skill or {}).items()}
    forb_map = {str(k): list(v) for k, v in (forbidden_supports_by_skill or {}).items()}
    max_links_map = {str(k): int(v) for k, v in (max_links_by_skill or {}).items()}

    zcache = ZobristStateCache(backing_cache=eval_cache)

    locked_cnt = len(({str(x) for x in required_nodes} - {str(root)}) & (set(base_nodes) | ws_union))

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
            support_2swap_audit_complete=False,
            ws3_node_count=len(w3),
        )

    base_key = _state_cache_key(base_nodes, w1, w2, bars, disc)
    base_tree_z = zcache.hasher.hash_tree(base_key[0], base_key[1], base_key[2])
    base_found, base_cached_ev = zcache.lookup(base_key, tree_hash=base_tree_z)
    if deadline is not None and time.perf_counter() >= deadline and not base_found:
        # Never spend past-deadline time (or raise) on a baseline evaluation when no cached baseline exists.
        return _incomplete_audit()
    try:
        if base_found:
            base_ev = base_cached_ev
        else:
            base_ev = eval_fn(base_nodes, w1, w2, bars, disc)
            zcache.store(base_key, base_ev, tree_hash=base_tree_z)
    except Exception:
        if deadline is not None and time.perf_counter() >= deadline - 0.25:
            return _incomplete_audit()
        raise
    if base_ev is None:
        if deadline is not None and time.perf_counter() >= deadline - 0.25:
            return _incomplete_audit()
        raise RuntimeError(f"audit_stage_optimality({stage_name}): baseline build failed eval_fn!")
    base_sc = float(base_ev[0])

    def _run_batch_keyed(
        keys: list[Any],
        item_factory: Callable[
            [int], tuple[list[str], list[str], list[str], dict[str, tuple[str, ...]], dict[str, Any]]
        ],
        *,
        tree_hashes: Sequence[int] | None = None,
        shared_tree_hash: int | None = None,
    ) -> tuple[list[tuple[float, dict[str, Any]] | None], bool]:
        if not keys:
            return [], False

        def _z_for(idx: int) -> int:
            if tree_hashes is not None:
                return tree_hashes[idx]
            if shared_tree_hash is not None:
                return shared_tree_hash
            k_i = keys[idx]
            return zcache.hasher.hash_tree(k_i[0], k_i[1], k_i[2])

        def _run_chunk(idxs: range) -> list[tuple[float, dict[str, Any]] | None]:
            chunk_res: list[tuple[float, dict[str, Any]] | None] = [None] * len(idxs)
            chunk_z: list[int] = [0] * len(idxs)
            miss_pos: list[int] = []
            to_run: list[tuple[list[str], list[str], list[str], dict[str, tuple[str, ...]], dict[str, Any]]] = []
            to_run_keys: list[tuple[Any, ...]] = []
            to_run_z: list[int] = []
            seen_chunk: set[tuple[Any, ...]] = set()
            for pos, idx in enumerate(idxs):
                key = keys[idx]
                z_t = _z_for(idx)
                chunk_z[pos] = z_t
                found, val = zcache.lookup(key, tree_hash=z_t)
                if found:
                    chunk_res[pos] = val
                    continue
                miss_pos.append(pos)
                if key in seen_chunk:
                    continue
                seen_chunk.add(key)
                to_run_keys.append(key)
                to_run_z.append(z_t)
                to_run.append(item_factory(idx))
            if to_run:
                if eval_batch_fn is not None and len(to_run) > 1:
                    outs = eval_batch_fn(to_run)
                else:
                    outs = [eval_fn(*it) for it in to_run]
                for key, z_t, out in zip(to_run_keys, to_run_z, outs, strict=True):
                    if out is None and deadline is not None and time.perf_counter() >= deadline:
                        continue
                    zcache.store(key, out, tree_hash=z_t)
                for pos in miss_pos:
                    idx = idxs[pos]
                    found_p, chunk_res[pos] = zcache.lookup(keys[idx], tree_hash=chunk_z[pos])
                    if not found_p:
                        chunk_res[pos] = None
            return chunk_res

        if deadline is None:
            return _run_chunk(range(len(keys))), False

        out_all: list[tuple[float, dict[str, Any]] | None] = []
        chunk_sz = max(1, min(256, max(1, len(keys) // 4))) if (eval_batch_fn is not None and len(keys) > 1) else 1
        for i in range(0, len(keys), chunk_sz):
            if time.perf_counter() >= deadline:
                return out_all, True
            chunk_out = _run_chunk(range(i, min(i + chunk_sz, len(keys))))
            if time.perf_counter() >= deadline and any(x is None for x in chunk_out):
                out_all.extend(chunk_out)
                return out_all, True
            out_all.extend(chunk_out)
        return out_all, False

    def _run_batch(
        items: list[tuple[list[str], list[str], list[str], dict[str, tuple[str, ...]], dict[str, Any]]],
        *,
        tree_hashes: Sequence[int] | None = None,
    ) -> tuple[list[tuple[float, dict[str, Any]] | None], bool]:
        if not items:
            return [], False
        keys = [_state_cache_key(*it) for it in items]
        return _run_batch_keyed(keys, lambda idx: items[idx], tree_hashes=tree_hashes)

    # 1. 100% Exhaustive 1-for-1 passive swaps INCLUDING articulation-reconnecting bridge swaps,
    #    plus WS1-branch, WS2-branch, and WS1<->WS2 swaps when split!
    imp_pas: list[tuple[str, str, float]] = []
    checked_pas = 0
    passive_audit_complete = False
    _sort_n = lambda xs: sorted(xs, key=_nid_key)
    if audit_passives and (deadline is None or time.perf_counter() < deadline):
        cur_set = set(base_nodes)
        w1_set = set(w1)
        w2_set = set(w2)
        if not w1 and not w2 and not w3:
            swaps_1 = ets.enumerate_all_legal_1for1_swaps(
                base_nodes,
                root,
                tg,
                required_nodes=required_nodes,
                forbidden_nodes=forbidden_nodes,
                max_sockets=max_sockets,
                min_sockets=min_sockets,
                allow_attribute_frontier=True,
            )
            batch_p = [(_sort_n((cur_set - {u}) | {v}), w1, w2, bars, disc) for u, v in swaps_1]
            z_p = [zcache.hasher.xor_swap(base_tree_z, u, v, domain=0) for u, v in swaps_1]
            outs_p, hit_dl = _run_batch(batch_p, tree_hashes=z_p)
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
                ws3_nodes=w3,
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
                extra_blocked=w3,
                required_nodes=required_nodes,
                forbidden_nodes=forbidden_nodes,
            )
            swaps_w2 = _enumerate_legal_ws_branch_1for1_swaps(
                base_nodes,
                w2,
                w1,
                root,
                tg,
                extra_blocked=w3,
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
                tuple[str, str, int, tuple[list[str], list[str], list[str], dict[str, tuple[str, ...]], dict[str, Any]]]
            ] = []
            for u, v in swaps_sh:
                tags_and_batch.append(
                    (
                        u,
                        v,
                        zcache.hasher.xor_swap(base_tree_z, u, v, domain=0),
                        (_sort_n((cur_set - {u}) | {v}), w1, w2, bars, disc),
                    )
                )
            for u, v in swaps_w1:
                tags_and_batch.append(
                    (
                        f"ws1:{u}",
                        f"ws1:{v}",
                        zcache.hasher.xor_swap(base_tree_z, u, v, domain=1),
                        (base_nodes, _sort_n((w1_set - {u}) | {v}), w2, bars, disc),
                    )
                )
            for u, v in swaps_w2:
                tags_and_batch.append(
                    (
                        f"ws2:{u}",
                        f"ws2:{v}",
                        zcache.hasher.xor_swap(base_tree_z, u, v, domain=2),
                        (base_nodes, w1, _sort_n((w2_set - {u}) | {v}), bars, disc),
                    )
                )
            for u, v in swaps_cross:
                z_cross = zcache.hasher.xor_swap(
                    zcache.hasher.xor_swap(base_tree_z, u, v, domain=1),
                    v,
                    u,
                    domain=2,
                )
                tags_and_batch.append(
                    (
                        f"ws1:{u}",
                        f"ws2:{v}",
                        z_cross,
                        (base_nodes, _sort_n((w1_set - {u}) | {v}), _sort_n((w2_set - {v}) | {u}), bars, disc),
                    )
                )
            outs_p, hit_dl = _run_batch(
                [item for _, _, _, item in tags_and_batch],
                tree_hashes=[z_t for _, _, z_t, _ in tags_and_batch],
            )
            checked_pas = len(outs_p)
            for (u_lbl, v_lbl, _, _), ev in zip(tags_and_batch[: len(outs_p)], outs_p, strict=True):
                if ev is not None and float(ev[0]) > base_sc + tol:
                    imp_pas.append((u_lbl, v_lbl, float(ev[0]) - base_sc))
            passive_audit_complete = not hit_dl

    # 2. 100% Exhaustive 1-swap + support additions + 2-swap supports on EVERY skill on the bar
    # 3. 100% Exhaustive discrete slot checks
    imp_sup: list[tuple[str, tuple[str, ...], float]] = []
    checked_s1 = 0
    checked_s2 = 0
    support_audit_complete = True
    support_2swap_audit_complete = True
    imp_disc: list[tuple[str, Any, float]] = []
    checked_disc = 0
    discrete_audit_complete = True

    base_n_k = tuple(str(n) for n in base_nodes)
    base_w1_k = tuple(str(n) for n in w1)
    base_w2_k = tuple(str(n) for n in w2)
    base_bk = _bars_key(bars)
    base_dk = _disc_key(disc)
    bk_idx_map = {k: idx for idx, (k, _) in enumerate(base_bk)}
    dk_idx_map = {k: idx for idx, (k, _) in enumerate(base_dk)}

    def _bar_state_key(sk_s: str, c: tuple[str, ...]) -> tuple[Any, ...]:
        b_idx = bk_idx_map[sk_s]
        return (base_n_k, base_w1_k, base_w2_k, (*base_bk[:b_idx], (sk_s, c), *base_bk[b_idx + 1 :]), base_dk)

    def _pair_bar_state_key(sk_a: str, c_a: tuple[str, ...], sk_b: str, c_b: tuple[str, ...]) -> tuple[Any, ...]:
        nb = list(base_bk)
        nb[bk_idx_map[sk_a]] = (sk_a, c_a)
        nb[bk_idx_map[sk_b]] = (sk_b, c_b)
        return (base_n_k, base_w1_k, base_w2_k, tuple(nb), base_dk)

    def _disc_state_key(key: Any, v: Any) -> tuple[Any, ...]:
        key_s = str(key)
        d_idx = dk_idx_map.get(key_s)
        if d_idx is not None:
            return (
                base_n_k,
                base_w1_k,
                base_w2_k,
                base_bk,
                (*base_dk[:d_idx], (key_s, _atom(v)), *base_dk[d_idx + 1 :]),
            )
        return (base_n_k, base_w1_k, base_w2_k, base_bk, _disc_key({**disc, key: v}))

    _lin_cache: dict[str, str | None] = {}
    _fam_cache: dict[str, tuple[str, ...]] = {}

    def _get_lin(g: str) -> str | None:
        if g not in _lin_cache:
            _lin_cache[g] = ss._lineage_key(g)
        return _lin_cache[g]

    def _get_fams(g: str) -> tuple[str, ...]:
        if g not in _fam_cache:
            _fam_cache[g] = ss._support_families(g)
        return _fam_cache[g]

    def _build_lineage_transfer_cands() -> list[tuple[str, tuple[str, ...], str, tuple[str, ...]]]:
        """Build coordinated Limit-1 Lineage cross-skill transfer candidates ``(sk_src, src_bar, sk_dst, dst_bar)``."""
        if not allow_lineage or len(bars) < 2:
            return []
        transfers: list[tuple[str, tuple[str, ...], str, tuple[str, ...]]] = []
        seen_t: set[tuple[str, tuple[str, ...], str, tuple[str, ...]]] = set()
        for sk_src, src_sups in bars.items():
            src_lin_idxs = [(i, g) for i, g in enumerate(src_sups) if _get_lin(g) is not None]
            if not src_lin_idxs:
                continue
            src_other = [sups for osk, sups in bars.items() if osk != sk_src]
            src_set = set(src_sups)
            for idx_src, lin_gem in src_lin_idxs:
                src_without = (*src_sups[:idx_src], *src_sups[idx_src + 1 :])
                src_pool = sks.datamined_legal_supports(
                    sk_src,
                    char_lv=char_lv,
                    max_support_tier=max_support_tier,
                    allow_lineage=allow_lineage,
                    tier=tier,
                    candidate_pool=pools_map.get(sk_src),
                    other_skills_supports=[*src_other, (lin_gem,)],
                    forbidden_supports=forb_map.get(sk_src, ()),
                )
                used_lin_src = frozenset(
                    lk for osk_s in (*src_other, (lin_gem,)) for s in osk_s if (lk := _get_lin(s)) is not None
                )
                src_cands: list[tuple[str, ...]] = []
                seen_src: set[frozenset[str]] = set()
                if ss._is_combo_legal(sk_src, src_without, used_lineage_elsewhere=used_lin_src):
                    seen_src.add(frozenset(src_without))
                    src_cands.append(src_without)
                for rep_g in src_pool:
                    if rep_g in src_set or _get_lin(rep_g) is not None:
                        continue
                    cand_s = (*src_sups[:idx_src], rep_g, *src_sups[idx_src + 1 :])
                    fs_s = frozenset(cand_s)
                    if fs_s not in seen_src and ss._is_combo_legal(sk_src, cand_s, used_lineage_elsewhere=used_lin_src):
                        seen_src.add(fs_s)
                        src_cands.append(cand_s)
                if not src_cands:
                    continue
                for sk_dst, dst_sups in bars.items():
                    if sk_dst == sk_src or lin_gem in dst_sups:
                        continue
                    other_dst = [src_without if osk == sk_src else sups for osk, sups in bars.items() if osk != sk_dst]
                    dst_pool = sks.datamined_legal_supports(
                        sk_dst,
                        char_lv=char_lv,
                        max_support_tier=max_support_tier,
                        allow_lineage=allow_lineage,
                        tier=tier,
                        candidate_pool=pools_map.get(sk_dst),
                        other_skills_supports=other_dst,
                        forbidden_supports=forb_map.get(sk_dst, ()),
                    )
                    if lin_gem not in dst_pool:
                        continue
                    used_lin_dst = frozenset(
                        lk for osk_s in other_dst for s in osk_s if (lk := _get_lin(s)) is not None
                    )
                    max_sups_dst = max_links_map.get(sk_dst, max(len(dst_sups), 5))
                    dst_cands: list[tuple[str, ...]] = []
                    seen_dst: set[frozenset[str]] = set()
                    if len(dst_sups) < max_sups_dst:
                        c_add = (*dst_sups, lin_gem)
                        fs_d = frozenset(c_add)
                        if fs_d not in seen_dst and ss._is_combo_legal(
                            sk_dst, c_add, used_lineage_elsewhere=used_lin_dst
                        ):
                            seen_dst.add(fs_d)
                            dst_cands.append(c_add)
                    for j_d in range(len(dst_sups)):
                        c_rep = (*dst_sups[:j_d], lin_gem, *dst_sups[j_d + 1 :])
                        fs_d = frozenset(c_rep)
                        if fs_d not in seen_dst and ss._is_combo_legal(
                            sk_dst, c_rep, used_lineage_elsewhere=used_lin_dst
                        ):
                            seen_dst.add(fs_d)
                            dst_cands.append(c_rep)
                    for sc in src_cands:
                        for dc in dst_cands:
                            tk = (sk_src, sc, sk_dst, dc)
                            if tk not in seen_t:
                                seen_t.add(tk)
                                transfers.append(tk)
        return transfers

    def _build_skill_2swap_cands(
        sk: str,
        cur_sups: tuple[str, ...],
        ranked_cands: list[str],
        seen_s: set[frozenset[str]],
        used_lin: frozenset[str],
    ) -> list[tuple[str, ...]]:
        s2_cands: list[tuple[str, ...]] = []
        cand_lin = {g: _get_lin(g) for g in ranked_cands}
        cand_fams = {g: _get_fams(g) for g in ranked_cands}
        cur_lin = [_get_lin(g) for g in cur_sups]
        cur_fams = [_get_fams(g) for g in cur_sups]
        valid_cands = [g for g in ranked_cands if cand_lin[g] is None or cand_lin[g] not in used_lin]
        n_sups = len(cur_sups)
        for i, j in combinations(range(n_sups), 2):
            rem_fams: set[str] = set()
            for idx_r in range(n_sups):
                if idx_r != i and idx_r != j:
                    rem_fams.update(cur_fams[idx_r])
            # Also check if any retained support has an incompatible lineage (normally only used_lin matters)
            rem_lin_ok = True
            for idx_r in range(n_sups):
                if idx_r != i and idx_r != j:
                    lk_r = cur_lin[idx_r]
                    if lk_r is not None and lk_r in used_lin:
                        rem_lin_ok = False
                        break
            if not rem_lin_ok:
                continue
            rem_cands = [g for g in valid_cands if not rem_fams.intersection(cand_fams[g])]
            for g1, g2 in combinations(rem_cands, 2):
                f1 = cand_fams[g1]
                f2 = cand_fams[g2]
                if f1 and f2 and any(fx in f2 for fx in f1):
                    continue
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
        return s2_cands

    pool_independent = top_m_2swap is None and eval_batch_fn is not None
    if pool_independent:
        # Pool all independent uncached states across skills (1-swap + 2-swap + Lineage transfers) and discrete slots into one batch.
        # Ordered s1 -> d -> lt -> s2 so deadline exhaustion in 2-swaps leaves 1-swap and discrete audits complete.
        s1_entries: list[tuple[Any, tuple[str, Any, Any]]] = []
        d_entries: list[tuple[Any, tuple[str, Any, Any]]] = []
        lt_entries: list[tuple[Any, tuple[str, Any, Any]]] = []
        s2_entries: list[tuple[Any, tuple[str, Any, Any]]] = []
        for sk, cur_sups in bars.items():
            if deadline is not None and time.perf_counter() >= deadline:
                support_audit_complete = False
                support_2swap_audit_complete = False
                break
            max_sups_sk = max_links_map.get(sk, max(len(cur_sups), 5))
            if not cur_sups and max_sups_sk <= 0:
                continue
            other_sups = [sups for osk, sups in bars.items() if osk != sk]
            pool_sk = sks.datamined_legal_supports(
                sk,
                char_lv=char_lv,
                max_support_tier=max_support_tier,
                allow_lineage=allow_lineage,
                tier=tier,
                candidate_pool=pools_map.get(sk),
                other_skills_supports=other_sups,
                forbidden_supports=forb_map.get(sk, ()),
            )
            cur_set_s = set(cur_sups)
            used_lin = frozenset(lk for osk_s in other_sups for s in osk_s if (lk := _get_lin(s)) is not None)
            s1_cands: list[tuple[str, ...]] = []
            seen_s: set[frozenset[str]] = {frozenset(cur_sups)}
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
            for c in s1_cands:
                s1_entries.append((_bar_state_key(sk, c), ("s1", sk, c)))

            all_2swap_pool = list(dict.fromkeys(g for g in pool_sk if g not in cur_set_s))
            if len(cur_sups) >= 2 and len(all_2swap_pool) >= 2:
                if not audit_2swap_supports:
                    support_2swap_audit_complete = False
                elif deadline is not None and time.perf_counter() >= deadline:
                    support_audit_complete = False
                    support_2swap_audit_complete = False
                else:
                    s2_cands = _build_skill_2swap_cands(sk, cur_sups, all_2swap_pool, seen_s, used_lin)
                    for c in s2_cands:
                        s2_entries.append((_bar_state_key(sk, c), ("s2", sk, c)))

        if support_audit_complete and (deadline is None or time.perf_counter() < deadline):
            for sk_src, sc, sk_dst, dc in _build_lineage_transfer_cands():
                lt_entries.append((_pair_bar_state_key(sk_src, sc, sk_dst, dc), ("lt", (sk_src, sk_dst), (sc, dc))))

        for key, vals in (discrete_domains or {}).items():
            if deadline is not None and time.perf_counter() >= deadline:
                discrete_audit_complete = False
                break
            cur_v = disc.get(key)
            for v in vals:
                if v != cur_v:
                    d_entries.append((_disc_state_key(key, v), ("d", key, v)))

        ordered = s1_entries + d_entries + lt_entries + s2_entries
        pooled_keys: list[Any] = [k for k, _ in ordered]
        pooled_specs: list[tuple[str, Any, Any]] = [sp for _, sp in ordered]

        def _make_pooled_item(
            idx: int,
        ) -> tuple[list[str], list[str], list[str], dict[str, tuple[str, ...]], dict[str, Any]]:
            kind, target_k, val = pooled_specs[idx]
            if kind == "d":
                return (base_nodes, w1, w2, bars, {**disc, target_k: val})
            if kind == "lt":
                s_from, s_to = target_k
                s_bar, d_bar = val
                return (base_nodes, w1, w2, {**bars, s_from: s_bar, s_to: d_bar}, disc)
            return (base_nodes, w1, w2, {**bars, target_k: val}, disc)

        pooled_outs, hit_pooled = _run_batch_keyed(pooled_keys, _make_pooled_item, shared_tree_hash=base_tree_z)
        if hit_pooled:
            for _ip, _sp_p in enumerate(pooled_specs):
                if _ip >= len(pooled_outs) or pooled_outs[_ip] is None:
                    if _sp_p[0] in ("s1", "s2", "lt"):
                        support_audit_complete = False
                    if _sp_p[0] in ("s2", "lt"):
                        support_2swap_audit_complete = False
                    if _sp_p[0] == "d":
                        discrete_audit_complete = False
        for (kind, target_k, val), ev in zip(pooled_specs[: len(pooled_outs)], pooled_outs, strict=True):
            if kind == "s1":
                checked_s1 += 1
                if ev is not None and float(ev[0]) > base_sc + tol:
                    imp_sup.append((target_k, val, float(ev[0]) - base_sc))
            elif kind == "s2":
                checked_s2 += 1
                if ev is not None and float(ev[0]) > base_sc + tol:
                    imp_sup.append((target_k, val, float(ev[0]) - base_sc))
            elif kind == "lt":
                checked_s2 += 1
                if ev is not None and float(ev[0]) > base_sc + tol:
                    s_from, s_to = target_k
                    _, d_bar = val
                    imp_sup.append((f"{s_from}->{s_to}", d_bar, float(ev[0]) - base_sc))
            else:
                checked_disc += 1
                if ev is not None and float(ev[0]) > base_sc + tol:
                    imp_disc.append((str(target_k), val, float(ev[0]) - base_sc))
    else:
        for sk, cur_sups in bars.items():
            if deadline is not None and time.perf_counter() >= deadline:
                support_audit_complete = False
                support_2swap_audit_complete = False
                break
            max_sups_sk = max_links_map.get(sk, max(len(cur_sups), 5))
            if not cur_sups and max_sups_sk <= 0:
                continue
            other_sups = [sups for osk, sups in bars.items() if osk != sk]
            pool_sk = sks.datamined_legal_supports(
                sk,
                char_lv=char_lv,
                max_support_tier=max_support_tier,
                allow_lineage=allow_lineage,
                tier=tier,
                candidate_pool=pools_map.get(sk),
                other_skills_supports=other_sups,
                forbidden_supports=forb_map.get(sk, ()),
            )
            cur_set_s = set(cur_sups)
            used_lin = frozenset(lk for osk_s in other_sups for s in osk_s if (lk := _get_lin(s)) is not None)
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
            s1_keys = [_bar_state_key(sk, c) for c in s1_cands]
            s1_outs, hit_s1 = _run_batch_keyed(
                s1_keys,
                lambda idx, _sk=sk, _c=s1_cands: (base_nodes, w1, w2, {**bars, _sk: _c[idx]}, disc),
                shared_tree_hash=base_tree_z,
            )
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
            if len(cur_sups) >= 2 and len(all_2swap_pool) >= 2:
                if not audit_2swap_supports:
                    support_2swap_audit_complete = False
                elif deadline is not None and time.perf_counter() >= deadline:
                    support_audit_complete = False
                    support_2swap_audit_complete = False
                    continue
                else:
                    scored_cands = [g for g, _ in sorted(cand_best_sc.items(), key=lambda kv: (-kv[1], kv[0]))]
                    scored_set = set(scored_cands)
                    unscored_cands = [g for g in all_2swap_pool if g not in scored_set]
                    ranked_cands = [*scored_cands, *unscored_cands]
                    if top_m_2swap is not None and len(ranked_cands) > int(top_m_2swap):
                        support_audit_complete = False
                        support_2swap_audit_complete = False
                        top_m = ranked_cands[: int(top_m_2swap)]
                    else:
                        top_m = ranked_cands
                    s2_cands = _build_skill_2swap_cands(sk, cur_sups, top_m, seen_s, used_lin)
                    s2_keys = [_bar_state_key(sk, c) for c in s2_cands]
                    s2_outs, hit_s2 = _run_batch_keyed(
                        s2_keys,
                        lambda idx, _sk=sk, _c=s2_cands: (base_nodes, w1, w2, {**bars, _sk: _c[idx]}, disc),
                        shared_tree_hash=base_tree_z,
                    )
                    checked_s2 += len(s2_outs)
                    if hit_s2:
                        support_audit_complete = False
                        support_2swap_audit_complete = False
                    for c, ev in zip(s2_cands[: len(s2_outs)], s2_outs, strict=True):
                        if ev is not None and float(ev[0]) > base_sc + tol:
                            imp_sup.append((sk, c, float(ev[0]) - base_sc))

        if support_audit_complete and (deadline is None or time.perf_counter() < deadline):
            lt_cands = _build_lineage_transfer_cands()
            if lt_cands:
                lt_keys = [_pair_bar_state_key(sf, sc, st, dc) for sf, sc, st, dc in lt_cands]
                lt_outs, hit_lt = _run_batch_keyed(
                    lt_keys,
                    lambda idx, _lt=lt_cands: (
                        base_nodes,
                        w1,
                        w2,
                        {**bars, _lt[idx][0]: _lt[idx][1], _lt[idx][2]: _lt[idx][3]},
                        disc,
                    ),
                    shared_tree_hash=base_tree_z,
                )
                checked_s2 += len(lt_outs)
                if hit_lt:
                    support_audit_complete = False
                    support_2swap_audit_complete = False
                for (sf, _, st, dc), ev in zip(lt_cands[: len(lt_outs)], lt_outs, strict=True):
                    if ev is not None and float(ev[0]) > base_sc + tol:
                        imp_sup.append((f"{sf}->{st}", dc, float(ev[0]) - base_sc))

        for key, vals in (discrete_domains or {}).items():
            if deadline is not None and time.perf_counter() >= deadline:
                discrete_audit_complete = False
                break
            cur_v = disc.get(key)
            cands_d = [v for v in vals if v != cur_v]
            if not cands_d:
                continue
            d_keys = [_disc_state_key(key, v) for v in cands_d]
            outs_d, hit_d = _run_batch_keyed(
                d_keys,
                lambda idx, _k=key, _c=cands_d: (base_nodes, w1, w2, bars, {**disc, _k: _c[idx]}),
                shared_tree_hash=base_tree_z,
            )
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
        support_2swap_audit_complete=support_2swap_audit_complete,
        ws3_node_count=len(w3),
    )
