"""Candidate generation strategies for broad, unseeded passive-tree search.

Provides:
  1. Fresh unseeded starts from class start (C++ randomized-spanning-tree exact knapsack
     with automatic compilation into the cache directory and pure-Python fallback).
  2. Large-neighborhood moves replacing a whole branch or cluster (up to 16 hops).
  3. Crossover between distinct candidate trees via union-subgraph recombination.
  4. Attribute-bloat repair and diversity-preserving start selection.
"""

from __future__ import annotations

import hashlib
import os
import random
import shutil
import subprocess
import tempfile
from collections import deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from sebbuild_poe2.core import progression as prog
from sebbuild_poe2.core import tree_opt_helpers as toh
from sebbuild_poe2.search.cache import default_scratch_dir

_CPP_SRC = Path(__file__).resolve().with_name("_tree_knapsack.cpp")
_LAST_GENERATOR_META: dict[str, Any] = {}


def get_last_generator_meta() -> dict[str, Any]:
    """Return metadata about the most recent ``generate_fresh_trees`` call (backend, caps)."""
    return dict(_LAST_GENERATOR_META)


def _ensure_knapsack_binary(cache_dir: Path | None = None) -> Path | None:
    """Compile ``_tree_knapsack.cpp`` into ``cache_dir`` if ``g++`` is available."""
    gxx = shutil.which("g++")
    if not gxx or not _CPP_SRC.is_file():
        return None
    target_dir = cache_dir if cache_dir is not None else default_scratch_dir() / "cache" / "bin"
    target_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(_CPP_SRC.read_bytes()).hexdigest()[:12]
    bin_path = target_dir / f"tree_knapsack_{digest}"
    if bin_path.is_file():
        return bin_path
    tmp_bin = target_dir / f".tmp_tk_{digest}_{os.getpid()}_{random.randint(0, 1_000_000)}"
    env = dict(os.environ, TMPDIR=str(target_dir))
    try:
        subprocess.run(
            [gxx, "-O3", "-std=c++17", "-o", str(tmp_bin), str(_CPP_SRC)],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
        )
        tmp_bin.replace(bin_path)
        return bin_path
    except (subprocess.SubprocessError, OSError):
        tmp_bin.unlink(missing_ok=True)
        return None


def _bfs_spanning_parent(
    root: str, adj: Mapping[str, Iterable[str]], allowed: set[str], rng: random.Random | None
) -> dict[str, str | None]:
    parent: dict[str, str | None] = {root: None}
    q: deque[str] = deque([root])
    while q:
        u = q.popleft()
        nbs = sorted((nb for nb in adj.get(u, ()) if nb in allowed and nb not in parent), key=int)
        if rng is not None:
            rng.shuffle(nbs)
        for nb in nbs:
            parent[nb] = u
            q.append(nb)
    del parent[root]
    return parent


def _python_fallback_fresh(
    root: str,
    adj: Mapping[str, set[str]],
    feats: Mapping[str, Sequence[float]],
    eff_nodes: Mapping[str, Mapping[str, Any]],
    attr_nodes: set[str],
    jewel_nodes: set[str],
    budgets: Sequence[int],
    *,
    seed: int,
    reps: int,
    forbid_jewel_first: bool,
    locked: Iterable[str] = (),
) -> list[tuple[int, str, list[list[str]]]]:
    """Pure-Python fallback using ``toh.ranked_subtrees`` when ``g++`` is unavailable."""
    rng = random.Random(seed)
    all_allowed = set(adj.keys())
    goals = {
        n
        for n in all_allowed
        if n != root
        and (eff_nodes.get(n, {}).get("isNotable") or eff_nodes.get(n, {}).get("isKeystone") or n in jewel_nodes)
    }
    n_feats = len(next(iter(feats.values())))
    out: list[tuple[int, str, list[list[str]]]] = []
    # Restrict radius around root so ranked_subtrees stays fast in Python
    max_hop = max(10, int(max(budgets) * 0.55))
    dist = {root: 0}
    q: deque[str] = deque([root])
    while q:
        u = q.popleft()
        if dist[u] >= max_hop:
            continue
        for nb in adj.get(u, ()):
            if nb not in dist:
                dist[nb] = dist[u] + 1
                q.append(nb)
    local_allowed = set(dist.keys())
    req_set = {str(n) for n in locked if str(n) != root and str(n) in all_allowed}
    if req_set and not req_set.issubset(local_allowed):
        local_allowed = all_allowed
    for rep in range(reps):
        fw = [rng.uniform(0.0, 2.5) for _ in range(n_feats)]
        par = _bfs_spanning_parent(root, adj, local_allowed, rng)
        vals = {
            n: sum(fw[f] * feats[n][f] for f in range(n_feats))
            + rng.gauss(0.0, 8.0)
            + (-120.0 if (eff_nodes.get(n, {}).get("isKeystone") and rep % 6 != 0) else 0.0)
            + (60.0 if n in jewel_nodes else 0.0)
            - (8.0 if n in attr_nodes else 0.0)
            for n in sorted(par, key=int)
        }
        if len(budgets) == 1:
            p_use = {k: v for k, v in par.items() if not (forbid_jewel_first and k in jewel_nodes)}
            cands = toh.ranked_subtrees(
                root, p_use, budgets[0], vals, attributes=attr_nodes, targets=goals, required=req_set, limit=1
            )
            if cands.candidates:
                out.append((rep, f"py_mode_{rep % 6}", [sorted(cands.candidates[0], key=int)]))
        else:
            stages: list[list[str]] = []
            cur_dom = set(par.keys())
            ok = True
            for k in range(len(budgets) - 1, -1, -1):
                dom_k = cur_dom - jewel_nodes if (k == 0 and forbid_jewel_first) else cur_dom
                p_k = {n: par[n] for n in dom_k if n in par and (par[n] == root or par[n] in dom_k)}
                req_k = req_set & dom_k
                cands = toh.ranked_subtrees(
                    root, p_k, budgets[k], vals, attributes=attr_nodes, targets=goals, required=req_k, limit=1
                )
                if not cands.candidates:
                    ok = False
                    break
                chosen = set(cands.candidates[0])
                stages.append(sorted(chosen, key=int))
                cur_dom = chosen
            if ok:
                stages.reverse()
                out.append((rep, f"py_mode_{rep % 6}", stages))
    return out


def generate_fresh_trees(
    root: str,
    adj: Mapping[str, set[str]],
    feats: Mapping[str, Sequence[float]],
    eff_nodes: Mapping[str, Mapping[str, Any]],
    attr_nodes: set[str],
    jewel_nodes: set[str],
    budgets: Sequence[int],
    *,
    seed: int,
    reps: int,
    cache_dir: Path | None = None,
    forbid_jewel_first: bool = False,
    locked: Iterable[str] = (),
) -> list[tuple[int, str, list[list[str]]]]:
    """Generate strictly unseeded connected trees from ``root`` with zero shipped-tree bias."""
    work_dir = cache_dir if cache_dir is not None else default_scratch_dir() / "cache" / "bin"
    bin_path = _ensure_knapsack_binary(work_dir)
    if bin_path is None:
        eff_reps = min(reps, 64)
        _LAST_GENERATOR_META.clear()
        _LAST_GENERATOR_META.update(
            {
                "backend": "python_fallback",
                "used_python_fallback": True,
                "requested_reps": int(reps),
                "effective_reps": int(eff_reps),
                "reps_capped": eff_reps < reps,
            }
        )
        return _python_fallback_fresh(
            root,
            adj,
            feats,
            eff_nodes,
            attr_nodes,
            jewel_nodes,
            budgets,
            seed=seed,
            reps=eff_reps,
            forbid_jewel_first=forbid_jewel_first,
            locked=locked,
        )
    _LAST_GENERATOR_META.clear()
    _LAST_GENERATOR_META.update(
        {
            "backend": "cpp",
            "used_python_fallback": False,
            "requested_reps": int(reps),
            "effective_reps": int(reps),
            "reps_capped": False,
        }
    )

    ids = sorted(adj.keys(), key=int)
    idx_of = {nid: i for i, nid in enumerate(ids)}
    locked_set = set(locked)
    num_feats = len(next(iter(feats.values())))
    lines = [
        f"{len(ids)} {idx_of[root]} {len(budgets)} {' '.join(map(str, budgets))} {seed} {reps} {int(forbid_jewel_first)}"
    ]
    for nid in ids:
        d = eff_nodes.get(nid, {})
        is_attr = int(nid in attr_nodes)
        is_not = int(bool(d.get("isNotable")))
        is_ks = int(bool(d.get("isKeystone")))
        is_jw = int(nid in jewel_nodes)
        is_goal = int(is_not or is_ks or is_jw)
        is_lock = int(nid in locked_set)
        nbs = [idx_of[x] for x in sorted(adj[nid], key=int)]
        lines.append(
            f"{nid} {is_attr} {is_goal} {is_not} {is_ks} {is_jw} {is_lock} {len(nbs)} {' '.join(map(str, nbs))}"
        )
    lines.append(str(num_feats))
    for nid in ids:
        lines.append(" ".join(f"{x:.4f}" for x in feats[nid]))

    payload = ("\n".join(lines) + "\n").encode("ascii")
    with tempfile.NamedTemporaryFile(dir=str(work_dir), prefix="tk_", suffix=".in", delete=True) as tf:
        tf.write(payload)
        tf.flush()
        tf.seek(0)
        proc = subprocess.run([str(bin_path)], stdin=tf, capture_output=True, check=True)

    results: list[tuple[int, str, list[list[str]]]] = []
    for raw in proc.stdout.decode("ascii").splitlines():
        if not raw.strip():
            continue
        if len(budgets) == 1:
            parts = raw.split()
            results.append((int(parts[0]), parts[1], [sorted(parts[2:], key=int)]))
        else:
            segs = raw.split("|")
            hdr = segs[0].split()
            stages = [sorted(seg.split(), key=int) for seg in segs[1:]]
            results.append((int(hdr[0]), hdr[1], stages))
    return results


def repair_clean_tree(
    nodes: Iterable[str],
    budget: int,
    *,
    root: str,
    adj: Mapping[str, set[str]],
    attr_nodes: set[str],
    jewel_nodes: set[str],
    bloat_fn: Callable[[Iterable[str]], tuple[list[str], list[str], list[str]]],
    node_weight: Mapping[str, float],
    forbid_jewels: bool = False,
) -> set[str] | None:
    """Repair dead/cycle/zero-target attribute bloat by dropping bad attr nodes and refilling with best non-attr leaves."""
    ns = set(nodes)
    for _ in range(18):
        dead, cyc, zero = bloat_fn(ns)
        bad = cyc + dead + zero
        if not bad:
            break
        removed = False
        for b in bad:
            if b in ns:
                sub = ns - {b}
                if prog.verify_connected(sub, root, adj):
                    ns = sub
                    removed = True
                    break
        if not removed:
            return None
        while len(ns) < budget:
            active = ns | {root}
            cands = {
                nb
                for u in active
                for nb in adj.get(u, ())
                if nb not in active and nb not in attr_nodes and (not forbid_jewels or nb not in jewel_nodes)
            }
            if not cands:
                return None
            ns.add(max(cands, key=lambda x: (node_weight.get(x, 0.0), -int(x))))
    if len(ns) != budget or any(bloat_fn(ns)):
        return None
    if forbid_jewels and (ns & jewel_nodes):
        return None
    return ns


def ranked_branch_exchanges(
    nodes: set[str],
    *,
    root: str,
    adj: Mapping[str, Iterable[str]],
    targets: set[str],
    node_weight: Mapping[str, float],
    protected: set[str],
    max_hops: int = 12,
    width: int = 10,
    limit: int = 55,
    rng: random.Random | None = None,
    clean_fn: Callable[[set[str]], bool] | None = None,
) -> list[set[str]]:
    """Return top ``limit`` budget-neutral branch exchanges ranked by heuristic net gain."""
    budget = len(nodes)
    scored: list[tuple[float, set[str]]] = []
    seen: set[frozenset[str]] = {frozenset(nodes)}
    # Keep only the top ~120 nearest reachable targets by weight so branch_exchange_candidates stays fast
    ext_targets = sorted(
        (t for t in targets if t not in nodes),
        key=lambda t: (-node_weight.get(t, 0.0), int(t)),
    )[:140]
    t_set = set(ext_targets)
    for _, cand in toh.branch_exchange_candidates(
        nodes, root, adj, t_set, node_weight, protected=protected, max_hops=max_hops, width=width
    ):
        if len(cand) != budget:
            continue
        fs = frozenset(cand)
        if fs in seen:
            continue
        seen.add(fs)
        delta = sum(node_weight.get(n, 0.0) for n in (cand - nodes)) - sum(
            node_weight.get(n, 0.0) for n in (nodes - cand)
        )
        scored.append((delta, cand))
    scored.sort(key=lambda x: -x[0])
    out: list[set[str]] = []
    rest: list[set[str]] = []
    top_take = max(1, limit - (10 if rng is not None else 0))
    for _, cs in scored:
        if clean_fn is not None and not clean_fn(cs):
            continue
        if len(out) < top_take:
            out.append(cs)
        else:
            rest.append(cs)
    if rng is not None and rest and len(out) < limit:
        rng.shuffle(rest)
        out.extend(rest[: limit - len(out)])
    return out


def large_neighborhood_moves(
    nodes: set[str],
    *,
    root: str,
    adj: Mapping[str, set[str]],
    targets: set[str],
    attr_nodes: set[str],
    node_weight: Mapping[str, float],
    protected: set[str],
    rng: random.Random,
    max_hops: int = 14,
    width: int = 14,
    limit: int = 40,
    unseen_targets: set[str] | None = None,
) -> list[set[str]]:
    """Generate whole-branch and cluster replacement candidates (plus exploration of unseen notables)."""
    budget = len(nodes)
    out: list[set[str]] = []
    seen: set[frozenset[str]] = {frozenset(nodes)}

    # 1. Wide delta-ranked branch exchanges
    jitter_w = {
        n: node_weight.get(n, 0.0) * rng.uniform(0.55, 1.45) + rng.gauss(0.0, 4.0)
        for n in sorted(adj, key=int)
        if n != root
    }
    if unseen_targets:
        for ut in unseen_targets:
            jitter_w[ut] = jitter_w.get(ut, 0.0) + 25.0
    for cs in ranked_branch_exchanges(
        nodes,
        root=root,
        adj=adj,
        targets=targets,
        node_weight=jitter_w,
        protected=protected,
        max_hops=max_hops,
        width=width,
        limit=max(1, limit * 2 // 3),
        rng=rng,
    ):
        fs = frozenset(cs)
        if fs not in seen:
            seen.add(fs)
            out.append(cs)

    # 2. Subtree excision + re-growth toward a distinct random/unseen target node
    pool_targets = (
        sorted(unseen_targets, key=int) if unseen_targets else sorted((t for t in targets if t not in nodes), key=int)
    )
    rng.shuffle(pool_targets)
    for tgt in pool_targets[: max(12, limit - len(out))]:
        path = prog.path_within_allowed(nodes | {root}, tgt, set(adj.keys()), adj, include_src=False)
        if not path or len(path) < 2 or len(path) > 12:
            continue
        need = len(path)
        # Peel `need` lowest-weight removable leaves not in `protected`
        cur = set(nodes)
        ok = True
        for _ in range(need):
            leaves = [
                n for n in sorted(cur, key=int) if n not in protected and prog.verify_connected(cur - {n}, root, adj)
            ]
            if not leaves:
                ok = False
                break
            drop = min(leaves, key=lambda x: (jitter_w.get(x, 0.0), int(x)))
            cur.remove(drop)
        if not ok:
            continue
        cand = cur | set(path)
        if len(cand) == budget and prog.verify_connected(cand, root, adj):
            fs = frozenset(cand)
            if fs not in seen:
                seen.add(fs)
                out.append(cand)
                if len(out) >= limit:
                    break
    return out


def crossover_trees(
    parent_a: set[str],
    parent_b: set[str],
    *,
    root: str,
    adj: Mapping[str, set[str]],
    attr_nodes: set[str],
    targets: set[str],
    budget: int,
    node_weight: Mapping[str, float],
    rng: random.Random,
    n_children: int = 8,
) -> list[set[str]]:
    """Recombine two distinct trees by solving randomized ranked subtrees on their union."""
    union = (parent_a | parent_b) | {root}
    only_a = parent_a - parent_b
    only_b = parent_b - parent_a
    if len(only_a) < 4 or len(only_b) < 4:
        return []
    children: list[set[str]] = []
    seen: set[frozenset[str]] = {frozenset(parent_a), frozenset(parent_b)}
    for _ in range(n_children):
        par = _bfs_spanning_parent(root, adj, union, rng)
        bias_a = rng.uniform(0.2, 1.8)
        bias_b = 2.0 - bias_a
        vals = {}
        for n in sorted(par, key=int):
            base = node_weight.get(n, 0.0) + rng.gauss(0.0, 6.0)
            if n in parent_a and n in parent_b:
                base += 12.0
            elif n in only_a:
                base *= bias_a
            else:
                base *= bias_b
            vals[n] = base
        cands = toh.ranked_subtrees(
            root, par, budget, vals, attributes=attr_nodes, targets=targets & set(par.keys()), limit=3
        )
        for c in cands.candidates:
            cs = set(c)
            fs = frozenset(cs)
            if len(cs) == budget and fs not in seen:
                seen.add(fs)
                children.append(cs)
                break
    return children


def select_diverse_starts(
    candidates: Sequence[tuple[float, str, frozenset[str], Any]],
    *,
    k: int = 24,
    min_sym_diff: int = 18,
    per_tag_quota: int = 1,
) -> list[tuple[float, str, frozenset[str], Any]]:
    """Select ``k`` distinct high-scoring starts guaranteeing ``per_tag_quota`` from every prior tag."""
    ordered = sorted(candidates, key=lambda x: -x[0])
    chosen: list[tuple[float, str, frozenset[str], Any]] = []
    seen_sets: set[frozenset[str]] = set()
    by_tag: dict[str, list[tuple[float, str, frozenset[str], Any]]] = {}
    for item in ordered:
        by_tag.setdefault(item[1], []).append(item)
    # Order tags by their best candidate score so small `k` still includes the strongest archetypes.
    for tag in sorted(by_tag, key=lambda t: -by_tag[t][0][0]):
        added = 0
        for item in by_tag[tag]:
            if item[2] in seen_sets:
                continue
            if all(len(item[2] ^ c[2]) >= min_sym_diff for c in chosen):
                chosen.append(item)
                seen_sets.add(item[2])
                added += 1
                if added >= per_tag_quota or len(chosen) >= k:
                    break
        if len(chosen) >= k:
            break
    thresh = min_sym_diff
    while len(chosen) < k and thresh >= 4:
        for item in ordered:
            if item[2] in seen_sets:
                continue
            if all(len(item[2] ^ c[2]) >= thresh for c in chosen):
                chosen.append(item)
                seen_sets.add(item[2])
                if len(chosen) >= k:
                    break
        thresh -= 4
    return chosen[:k]
