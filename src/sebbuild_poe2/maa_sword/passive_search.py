"""Combine qualified Sword trees across the campaign and both weapon sets."""

from __future__ import annotations

import heapq
import math
import multiprocessing as mp
import time
from collections import deque
from collections.abc import Iterable
from concurrent.futures import ProcessPoolExecutor
from contextlib import nullcontext
from itertools import chain, combinations, islice, product

from sebbuild_poe2.core import mechanics as M
from sebbuild_poe2.core import scoring as core_scoring
from sebbuild_poe2.core import tree_graph as tg_core
from sebbuild_poe2.core import tree_opt_helpers as trees
from sebbuild_poe2.maa_sword import builder, campaign_opt, optimizer

TIERS = ("early", "mid", "late", "chase")
MAX_WS_POINTS = M.CAMPAIGN_QUEST_PASSIVES + int(builder.RAW_NODES["50042"]["weaponPassivePointsGranted"])
DEFAULT_WS_SIZES = (6, 8, 10, 12, 14, 15, 16, 18, 20, 22, 23, 24, 26, 28, 30)


def _filled_sockets(row: dict) -> set[str]:
    """Return only jewel sockets that currently hold a jewel; empty sockets stay movable."""
    js = row.get("jewel_summary")
    if isinstance(js, dict):
        return {str(j["socket_nid"]) for j in (js.get("jewels") or ()) if j.get("socket_nid")}
    return {str(n) for n in (row.get("alloc_jewel_sockets") or ())}


def _excluded_notable_names(row: dict) -> set[str]:
    names = set()
    anoint = str(row.get("anoint_name") or "").strip()
    if anoint:
        names.add(anoint)
    js = row.get("jewel_summary")
    if isinstance(js, dict):
        for nm in js.get("megalomaniac_granted") or ():
            s = str(nm).strip()
            if s:
                names.add(s)
    return names


def _complete_travel_map(
    alloc: Iterable[str],
    base_tmap: dict[str, str] | None,
    eff_nodes: dict[str, dict],
    *,
    default_attr: str = "str",
) -> dict[str, str]:
    base = base_tmap or {}
    out: dict[str, str] = {}
    for nid in alloc:
        if nid in base:
            out[nid] = str(base[nid])
        elif optimizer._is_attr_node(nid, eff_nodes):
            out[nid] = default_attr
    return out


def _is_valid_endgame_split(
    shared: set[str],
    ws1: set[str],
    ws2: set[str],
    root: str,
    adj: dict[str, set[str]] | dict[str, list[str]],
    raw_nodes: dict[str, dict],
    *,
    max_ws: int = MAX_WS_POINTS,
    has_blood_magic: bool = True,
) -> bool:
    if len(ws1) != len(ws2) or len(ws1) > max_ws:
        return False
    if core_scoring.find_banned_playfeel_keystones(shared | ws1 | ws2):
        return False
    if (ws1 & shared) or (ws1 & ws2) or (ws2 & shared):
        return False
    if not optimizer.verify_connected(shared, root, adj):
        return False
    for w in (ws1, ws2):
        active = shared | w
        if not optimizer.verify_connected(active, root, adj):
            return False
        if not tg_core.satisfies_regular_unlock_constraints(active, raw_nodes):
            return False
        if not optimizer.audit_attribute_node_hygiene(active, adj, raw_nodes, root=root).is_clean:
            return False
    return not optimizer.has_dead_ws1_leaf(shared, ws1, adj, raw_nodes, root=root, has_blood_magic=has_blood_magic)


def _combined_transition_cost(
    prev_alloc: set[str],
    prev_ws1: set[str],
    prev_ws2: set[str],
    prev_tmap: dict[str, str],
    prev_asc: set[str],
    next_alloc: set[str],
    next_ws1: set[str],
    next_ws2: set[str],
    next_tmap: dict[str, str],
    next_asc: set[str],
) -> int:
    prev_all = prev_alloc | prev_ws1
    next_all = next_alloc | next_ws1
    removed = prev_all - next_all
    travel_flips = {
        n for n in (prev_alloc & next_alloc) if prev_tmap.get(n) and next_tmap.get(n) and prev_tmap[n] != next_tmap[n]
    }
    asc_removed = (prev_asc - {"62386", "39383"}) - (next_asc - {"62386", "39383"})
    ws_re = {
        n
        for n in (prev_all & next_all)
        if (1 if n in prev_ws1 else (2 if n in prev_ws2 else 0))
        != (1 if n in next_ws1 else (2 if n in next_ws2 else 0))
    }
    return len(removed | travel_flips | asc_removed | ws_re)


def _node_weights_for_mode(
    nodes: Iterable[str],
    eff_nodes: dict[str, dict],
    *,
    mode: str,
    has_bm: bool,
) -> dict[str, float]:
    prof, parsed_map = optimizer._maa_tree_parsed(has_bm)
    out: dict[str, float] = {}
    for nid in nodes:
        pn = parsed_map.get(nid)
        if pn is None:
            out[nid] = float(optimizer._score_maa_passive_node(nid, eff_nodes, has_blood_magic=has_bm))
            continue
        bd = optimizer.TA.score_node_boss_clear(
            pn,
            prof,
            has_armour_break=False,
            active_ailments=(frozenset({"bleed"}) if mode == "ws1" else None),
        )
        if mode == "ws1":
            out[nid] = float(bd.clear_score * 2.0 + bd.defence_score * 0.25 - bd.penalty_score * 1.0)
        elif mode == "ws2":
            out[nid] = float(bd.boss_score * 2.0 + bd.defence_score * 0.25 - bd.penalty_score * 0.45)
        else:
            out[nid] = float(bd.total_score)
    return out


def _removable_subtrees(
    cur: set[str],
    root: str,
    adj: dict[str, set[str]] | dict[str, list[str]],
    protected: set[str],
    *,
    max_size: int = 8,
) -> list[frozenset[str]]:
    """Find connected removable subtrees of size 2..max_size whose removal leaves `cur` connected."""
    sources = cur | {root}
    parent: dict[str, str] = {}
    order = [root]
    q = deque([root])
    while q:
        u = q.popleft()
        for nb in sorted(adj.get(u, ()), key=int):
            if nb in cur and nb not in parent and nb != root:
                parent[nb] = u
                order.append(nb)
                q.append(nb)
    children: dict[str, list[str]] = {u: [] for u in sources}
    for u, p in parent.items():
        children[p].append(u)
    sub_of: dict[str, set[str]] = {}
    out: set[frozenset[str]] = set()
    for u in reversed(order):
        if u == root:
            continue
        s = {u}
        for ch in children[u]:
            s |= sub_of[ch]
        sub_of[u] = s
        if 2 <= len(s) <= max_size and not (s & protected) and optimizer.verify_connected(cur - s, root, adj):
            out.add(frozenset(s))
    return sorted(out, key=lambda x: (len(x), sorted(x, key=int)))


def _allowed_target_node(
    nid: str,
    root: str,
    eff_nodes: dict[str, dict],
    raw_nodes: dict[str, dict],
    *,
    forbidden: set[str],
    allow_keystones: bool,
    allow_empty_sockets: bool,
    excluded_names: set[str],
) -> bool:
    if nid == root or nid in forbidden or nid in core_scoring.BANNED_PLAYFEEL_KEYSTONES or nid not in eff_nodes:
        return False
    raw = raw_nodes.get(nid) or {}
    if raw.get("ascendancyName") or raw.get("isMastery"):
        return False
    if raw.get("isKeystone") and not allow_keystones:
        return False
    if raw.get("isJewelSocket") and not allow_empty_sockets:
        return False
    if not raw.get("isJewelSocket") and not raw.get("stats"):
        return False
    return raw.get("name") not in excluded_names


def _multi_node_proposals(
    cur: set[str],
    root: str,
    tg: builder.TreeGraph,
    raw_nodes: dict[str, dict],
    *,
    protected: set[str],
    forbidden: set[str],
    weights: dict[str, float],
    max_hops: int = 6,
    width: int = 12,
    max_cuts: int = 3,
    dp_slack: int = 4,
    dp_limit: int = 32,
    dp_frontier_cap: int = 24,
    allow_attr_bridge: bool = True,
    allow_keystones: bool = True,
    allow_empty_sockets: bool = False,
    excluded_names: set[str] = frozenset(),
    cluster_max_size: int = 8,
    cluster_limit: int = 120,
    include_1node: bool = True,
) -> tuple[list[frozenset[str]], dict[str, int]]:
    """Generate exact-budget connected multi-node replacement proposals beyond 1-node swaps."""
    adj = tg.adj
    eff = tg.eff_nodes
    counts = {"one_node": 0, "branch_exchange": 0, "dp": 0, "cluster_swap": 0}
    seen: set[frozenset[str]] = {frozenset(cur)}
    proposals: list[frozenset[str]] = []

    def _add(cand: frozenset[str], bucket: str) -> None:
        if len(cand) != len(cur) or cand in seen:
            return
        if not (protected <= cand) or (cand & forbidden):
            return
        if not tg.satisfies_unlock_constraints(cand):
            return
        seen.add(cand)
        proposals.append(cand)
        counts[bucket] += 1

    # 1. Exhaustive 1-node replacements (optionally crossing into keystones/empty sockets).
    if include_1node:
        dom1 = set(cur)
        for u in cur | {root}:
            for nb in adj.get(u, ()):
                if _allowed_target_node(
                    nb,
                    root,
                    eff,
                    raw_nodes,
                    forbidden=forbidden | cur,
                    allow_keystones=allow_keystones,
                    allow_empty_sockets=allow_empty_sockets,
                    excluded_names=excluded_names,
                ) and (not optimizer._is_attr_node(nb, eff)):
                    dom1.add(nb)
        for cand in trees.connected_allocations(root, adj, cur, dom1, required=protected, max_changes=1):
            _add(cand, "one_node")

    # Build BFS frontier up to max_hops (preserving shortest paths through non-forbidden nodes).
    dist: dict[str, int] = {u: 0 for u in cur | {root}}
    parent: dict[str, str | None] = {u: None for u in cur | {root}}
    q = deque(sorted(cur | {root}, key=int))
    while q:
        u = q.popleft()
        du = dist[u]
        if du >= max_hops:
            continue
        for nb in sorted(adj.get(u, ()), key=int):
            if nb in dist or nb in forbidden or nb == root:
                continue
            if not _allowed_target_node(
                nb,
                root,
                eff,
                raw_nodes,
                forbidden=forbidden | cur,
                allow_keystones=allow_keystones,
                allow_empty_sockets=allow_empty_sockets,
                excluded_names=excluded_names,
            ):
                continue
            if not allow_attr_bridge and optimizer._is_attr_node(nb, eff):
                continue
            dist[nb] = du + 1
            parent[nb] = u
            q.append(nb)

    frontier_new = set(dist) - cur - {root}
    if not frontier_new:
        return proposals, counts

    # Fill missing weights for frontier nodes.
    w = dict(weights)
    for nid in frontier_new:
        if nid not in w:
            w[nid] = float(optimizer._score_maa_passive_node(nid, eff, has_blood_magic=True))

    # 2. Target-guided multi-leaf-cut branch exchanges (allows crossing attribute bridges to notables/keystones).
    targets = {
        nid
        for nid in frontier_new
        if not optimizer._is_attr_node(nid, eff)
        and (
            (raw_nodes.get(nid) or {}).get("isNotable")
            or (raw_nodes.get(nid) or {}).get("isKeystone")
            or (dist[nid] <= 2 and w.get(nid, 0.0) > 0.0)
        )
    }
    if targets:
        avoid_set = {
            nb
            for u in frontier_new | cur
            for nb in adj.get(u, ())
            if nb not in cur and nb != root and nb not in frontier_new
        }
        per_target: dict[str, int] = {}
        for target, cand in trees.branch_exchange_candidates(
            cur,
            root,
            adj,
            targets,
            w,
            protected=protected,
            avoid=avoid_set,
            max_hops=max_hops,
            width=width,
        ):
            if per_target.get(target, 0) >= max_cuts:
                continue
            fs = frozenset(cand)
            if fs not in seen and len(fs) == len(cur):
                per_target[target] = per_target.get(target, 0) + 1
                _add(fs, "branch_exchange")

    # 3. Exact rooted subtree DP (`ranked_subtrees`) over pruned-leaf slack + best frontier paths.
    if dp_slack > 0 and dp_limit > 0:
        occ = {u: (set(adj.get(u, ())) & (cur | {root})) for u in cur | {root}}
        peeled: set[str] = set()
        for _ in range(dp_slack):
            leaves = [u for u in sorted(cur - protected - peeled, key=int) if len(occ[u] - peeled) == 1]
            if not leaves:
                break
            peeled.add(min(leaves, key=lambda u: (w.get(u, 0.0), int(u))))
        if peeled:
            core_req = cur - peeled
            # Pull paths to top-scoring targets (by average weight per hop) up to dp_frontier_cap.
            ranked_targets = sorted(
                targets,
                key=lambda t: (-w.get(t, 0.0) / max(1, dist[t]), dist[t], int(t)),
            )
            ext_pool: set[str] = set()
            for t in ranked_targets:
                path: list[str] = []
                x: str | None = t
                while x is not None and x not in cur and x != root:
                    path.append(x)
                    x = parent.get(x)
                if len(ext_pool | set(path)) <= dp_frontier_cap:
                    ext_pool.update(path)
                if len(ext_pool) >= dp_frontier_cap:
                    break
            dp_domain = cur | ext_pool
            dp_parent = optimizer._rooted_parent_map_for_dp(root, dp_domain, adj, prefix=core_req)
            dom_keys = set(dp_parent)
            if core_req <= dom_keys and len(dom_keys) > len(cur):
                dp_attrs = {n for n in dom_keys if optimizer._is_attr_node(n, eff)}
                dp_goals = {
                    n
                    for n in dom_keys
                    if (raw_nodes.get(n) or {}).get("isNotable")
                    or (raw_nodes.get(n) or {}).get("isKeystone")
                    or (raw_nodes.get(n) or {}).get("isJewelSocket")
                }
                res_dp = trees.ranked_subtrees(
                    root,
                    dp_parent,
                    len(cur),
                    w,
                    attributes=dp_attrs,
                    targets=dp_goals,
                    required=core_req,
                    limit=dp_limit,
                )
                for cand_fs in res_dp.candidates:
                    _add(cand_fs, "dp")

    # 4. Whole-cluster subtree swaps (swap a removable 2..cluster_max_size subtree for a new notable/keystone path).
    if cluster_max_size >= 2 and cluster_limit > 0 and targets:
        subs = _removable_subtrees(cur, root, adj, protected, max_size=cluster_max_size)
        subs_by_len: dict[int, list[tuple[float, frozenset[str]]]] = {}
        for s in subs:
            subs_by_len.setdefault(len(s), []).append((sum(w.get(n, 0.0) for n in s), s))
        for lst in subs_by_len.values():
            lst.sort(key=lambda kv: (kv[0], sorted(kv[1], key=int)))
        scored_swaps: list[tuple[float, frozenset[str]]] = []
        for t in targets:
            path_nodes: list[str] = []
            x = t
            attach: str | None = None
            while x is not None and x not in cur and x != root:
                path_nodes.append(x)
                x = parent.get(x)
                attach = x
            plen = len(path_nodes)
            if plen < 2 or plen > cluster_max_size or plen not in subs_by_len:
                continue
            add_set = frozenset(path_nodes)
            add_val = sum(w.get(n, 0.0) for n in add_set)
            for rem_val, rem_set in subs_by_len[plen][:6]:
                if attach is not None and attach in rem_set:
                    continue
                cand = frozenset((cur - rem_set) | add_set)
                scored_swaps.append((add_val - rem_val, cand))
        scored_swaps.sort(key=lambda kv: (-kv[0], sorted(kv[1], key=int)))
        added_c = 0
        for _, cand in scored_swaps:
            if added_c >= cluster_limit:
                break
            if cand not in seen and len(cand) == len(cur) and optimizer.verify_connected(cand, root, adj):
                _add(cand, "cluster_swap")
                added_c += 1

    return proposals, counts


def _share_defensive_paths(shared, ws1, ws2, tg, root, *, has_bm, width=15):
    """Move defensive branches to both sets and trim an equal number of mapping points.

    A defensive notable can be behind several weapon-specific travel points.
    Compete the whole connecting path and pairs of paths. Keep the highest
    scoring connected prunings at each depth for full combat replay.
    """
    paths = {}
    queue = deque((node, frozenset()) for node in sorted(shared | {root}, key=int))
    while queue:
        node, path = queue.popleft()
        for nxt in sorted(tg.adj[node], key=int):
            if nxt in ws2 and nxt not in paths:
                paths[nxt] = path | {nxt}
                queue.append((nxt, paths[nxt]))
    targets = {path for n, path in paths.items() if optimizer._is_life_or_defense_node(n, tg.eff_nodes)}
    if not targets:
        return
    candidates = targets | {x | y for x, y in combinations(targets, 2)}
    weights = _node_weights_for_mode(ws1, tg.eff_nodes, mode="ws1", has_bm=has_bm)
    # The shared component is connected. Collapse it to the set of mapping
    # nodes touching it, so pruning never traverses the full passive tree.
    neighbors = {n: set(tg.adj[n]) & ws1 for n in ws1}

    def connected(branch, anchors):
        seen = set(branch & anchors)
        queue = list(seen)
        for node in queue:
            for nxt in (neighbors[node] & branch) - seen:
                queue.append(nxt)
                seen.add(nxt)
        return len(seen) == len(branch)

    by_anchors = {}
    for path in sorted(candidates, key=lambda p: (len(p), sorted(p))):
        both = shared | path
        if not optimizer.audit_attribute_node_hygiene(both, tg.adj, builder.RAW_NODES, root=root).is_clean:
            continue
        anchors = frozenset(n for n in ws1 if (both | {root}).intersection(tg.adj[n]))
        levels = by_anchors.setdefault(anchors, [[frozenset(ws1)]])
        while len(levels) <= len(path):
            pruned = {branch - {n} for branch in levels[-1] for n in branch}
            valid = [branch for branch in pruned if connected(branch, anchors)]
            levels.append(sorted(valid, key=lambda b: (-math.fsum(weights[n] for n in b), sorted(b)))[:width])
        for branch in levels[len(path)]:
            yield branch, ws2 - path


def _generate_ws_resize_candidates(
    alloc: set[str],
    cur_ws1: set[str],
    cur_ws2: set[str],
    root: str,
    tg: builder.TreeGraph,
    raw_nodes: dict[str, dict],
    *,
    filled_sockets: set[str],
    has_bm: bool,
    max_ws: int = MAX_WS_POINTS,
    sizes: Iterable[int] = DEFAULT_WS_SIZES,
    ws2_protected: Iterable[str] = (),
    seed_ws_pairs: Iterable[tuple[set[str], set[str]]] = (),
    excluded_names: set[str] = frozenset(),
) -> list[tuple[frozenset[str], frozenset[str], frozenset[str]]]:
    """Generate legal `(shared, ws1, ws2)` splits across sizes 1..max_ws without hardcoded node biases."""
    adj = tg.adj
    out: list[tuple[frozenset[str], frozenset[str], frozenset[str]]] = []
    seen: set[tuple[frozenset[str], frozenset[str], frozenset[str]]] = set()
    alloc_list = sorted(alloc, key=int)

    def _push(w1_it: Iterable[str], w2_it: Iterable[str]) -> None:
        w1 = {str(n) for n in w1_it}
        w2 = {str(n) for n in w2_it}
        if not (w2 <= alloc) or (w1 & alloc):
            return
        if any((raw_nodes.get(n) or {}).get("name") in excluded_names for n in w1):
            return
        sh = alloc - w2
        if not _is_valid_endgame_split(sh, w1, w2, root, adj, raw_nodes, max_ws=max_ws, has_blood_magic=has_bm):
            return
        sig = (frozenset(sh), frozenset(w1), frozenset(w2))
        if sig not in seen:
            seen.add(sig)
            out.append(sig)

    _push(cur_ws1, cur_ws2)
    for sw1, sw2 in seed_ws_pairs:
        if len(sw1) == len(sw2) <= max_ws:
            _push(sw1, sw2)

    valid_sizes = sorted({k for k in sizes if 1 <= k <= max_ws})
    ws2_prot_all = set(filled_sockets) | {str(n) for n in ws2_protected}
    # A boss-only Dexterity/Intelligence passive can force extra travel
    # changes and drop life below the floor after replanning. Compete a
    # split keeping those and defensive stats shared alongside free splits.
    shared_stats = filled_sockets | {
        n
        for n in alloc
        if optimizer._is_life_or_defense_node(n, tg.eff_nodes)
        or any("Dexterity" in st or "Intelligence" in st for st in tg.eff_nodes[n].get("stats", ()))
    }
    for k in valid_sizes:
        if shared_stats != filled_sockets:
            try:
                _push(
                    *optimizer.find_connected_ws1_clear_split(
                        alloc_list, k, root, tg, shared_stats, set(), has_blood_magic=has_bm
                    )
                )
            except (AssertionError, ValueError):
                pass
        # 1. Fresh unbiased heuristic split (zero hardcoded Deafening Cries bias).
        try:
            w1, w2 = optimizer.find_connected_ws1_clear_split(
                alloc_list, k, root, tg, filled_sockets, set(), has_blood_magic=has_bm
            )
            _push(w1, w2)
        except (AssertionError, ValueError):
            pass
        # 1b. Transition-safe WS split protecting nodes shared in the prior stage.
        if ws2_prot_all != filled_sockets:
            try:
                w1, w2 = optimizer.find_connected_ws1_clear_split(
                    alloc_list,
                    k,
                    root,
                    tg,
                    ws2_prot_all,
                    set(cur_ws2),
                    has_blood_magic=has_bm,
                    must_include_ws1=cur_ws1 if len(cur_ws1) <= k else (),
                )
                _push(w1, w2)
            except (AssertionError, ValueError):
                pass
        # 2. Seeded extension keeping existing WS1/WS2 (preserves already-polished branches when growing!).
        if cur_ws1 and len(cur_ws1) < k and not (cur_ws1 & alloc) and cur_ws2 <= alloc:
            try:
                w1, w2 = optimizer.find_connected_ws1_clear_split(
                    alloc_list,
                    k,
                    root,
                    tg,
                    filled_sockets,
                    set(cur_ws2),
                    has_blood_magic=has_bm,
                    must_include_ws1=cur_ws1,
                )
                _push(w1, w2)
            except (AssertionError, ValueError):
                pass
        # 3. Seeded from reference (e.g., Early -> Mid) to minimize WS reassignments.
        for sw1, sw2 in seed_ws_pairs:
            if sw1 and len(sw1) <= k and not (sw1 & alloc):
                try:
                    w1, w2 = optimizer.find_connected_ws1_clear_split(
                        alloc_list,
                        k,
                        root,
                        tg,
                        filled_sockets,
                        set(sw2) & alloc,
                        has_blood_magic=has_bm,
                        must_include_ws1=sw1,
                    )
                    _push(w1, w2)
                except (AssertionError, ValueError):
                    pass
    return out


def _score(job):
    stage, rec, ids, lesson = job
    if stage <= 6:
        result = campaign_opt.evaluate_campaign_act(
            stage,
            ids,
            rec["weapon_base"],
            rec["gear_profile"],
            rec["skill_setup"],
            rec["asc_nodes"],
            travel_map_override=rec["travel_allocs"],
            clear_nodes=sorted((set(ids) - set(rec["_ws2"])) | set(rec["_ws1"]), key=int),
            jewel_loadout=builder.build_campaign_jewels(stage, ids),
            karui_lesson=lesson,
        )
        return result["objective"] if result["legal"] else None
    result = optimizer._eval_endgame_passive_candidate(
        dict(rec, alloc_nodes=ids), tier=TIERS[stage - 7], ehp_tie_weight=0.0
    )
    if result and result["legal"] and optimizer.meets_pob_ehp_threshold(TIERS[stage - 7], result["mapping_ehp_est"]):
        return result["objective"]
    return None


def _score_endgame_job(job):
    tier, payload = job
    result = optimizer._eval_endgame_passive_candidate(payload, tier=tier, ehp_tie_weight=0.0)
    if result and result["legal"] and optimizer.meets_pob_ehp_threshold(tier, result["mapping_ehp_est"]):
        return float(result["objective"])
    return None


def _score_endgame_job_screen(job):
    tier, payload = job
    result = optimizer._eval_endgame_passive_candidate(payload, tier=tier, ehp_tie_weight=0.0, impale_max_states=24)
    if result and result["legal"] and optimizer.meets_pob_ehp_threshold(tier, result["mapping_ehp_est"]):
        return float(result["objective"])
    return None


def _score_campaign_job(job):
    stage, rec, ids, tmap, lesson = job
    result = campaign_opt.evaluate_campaign_act(
        stage,
        ids,
        rec["weapon_base"],
        rec["gear_profile"],
        rec["skill_setup"],
        rec["asc_nodes"],
        travel_map_override=tmap,
        jewel_loadout=builder.build_campaign_jewels(stage, ids),
        karui_lesson=lesson,
    )
    return float(result["objective"]) if result and result.get("legal") else None


def _make_executor(workers: int):
    if workers <= 1:
        return None
    if "fork" in mp.get_all_start_methods():
        return ProcessPoolExecutor(max_workers=workers, mp_context=mp.get_context("fork"))
    return ProcessPoolExecutor(max_workers=workers)


def _eval_batch(
    fn, keyed_jobs: list[tuple[tuple, tuple]], cache: dict, executor, *, slow_hint: bool = False
) -> tuple[list[float | None], int]:
    pending: dict[tuple, tuple] = {}
    for key, job in keyed_jobs:
        if key not in cache and key not in pending:
            pending[key] = job
    if pending:
        vals = list(pending.values())
        if executor is not None and len(vals) > 1:
            chunk = 1 if slow_hint else max(1, min(4, len(vals) // max(1, executor._max_workers * 2) or 1))
            out_vals = list(executor.map(fn, vals, chunksize=chunk))
        else:
            out_vals = [fn(v) for v in vals]
        cache.update(zip(pending.keys(), out_vals, strict=True))
    return [cache[k] for k, _ in keyed_jobs], len(pending)


def search_endgame_stage_broad(
    tier: str,
    row: dict,
    tg: builder.TreeGraph,
    *,
    workers: int = 4,
    cache: dict | None = None,
    max_rounds: int = 4,
    max_hops: int = 6,
    width: int = 12,
    max_cuts: int = 3,
    dp_slack: int = 4,
    dp_limit: int = 32,
    dp_frontier_cap: int = 24,
    allow_ws_resize: bool = True,
    max_ws: int = MAX_WS_POINTS,
    ws_sizes: Iterable[int] = DEFAULT_WS_SIZES,
    seed_ws_pairs: Iterable[tuple[set[str], set[str]]] = (),
    ws2_protected: Iterable[str] = (),
    extra_protected: Iterable[str] = (),
    keep_top: int = 24,
    max_batch: int = 1200,
    round_budget_s: float = 35.0,
    verbose: bool = False,
) -> tuple[dict, list[tuple[float, frozenset[str], frozenset[str], frozenset[str], dict[str, str]]], dict]:
    """Run broader automatic search on one endgame Sword stage (shared + WS1 + WS2 + WS resize + multi-node)."""
    root = builder.DUELIST_ROOT
    raw_nodes = builder.RAW_NODES
    eff = tg.eff_nodes
    has_bm = "Blood Magic" in (row.get("jewel_summary") or {}).get("active_keystones", ())
    filled_js = _filled_sockets(row)
    excluded_names = _excluded_notable_names(row)
    base_clean = dict(row, search_evidence={})
    base_tmap = dict(row.get("travel_allocs") or {})
    prot_extra = {str(n) for n in extra_protected}

    sim_cache = {} if cache is None else cache
    new_sims = 0
    gen_counts = {
        "ws_resize": 0,
        "shared_1node": 0,
        "shared_multinode": 0,
        "ws1_1node": 0,
        "ws1_multinode": 0,
        "ws2_1node": 0,
        "ws2_multinode": 0,
        "cross_ws_shift": 0,
    }
    rounds_run = 0
    top_legal: dict[tuple[frozenset[str], frozenset[str], frozenset[str]], tuple[float, dict[str, str]]] = {}

    cur_alloc = {str(n) for n in row["alloc_nodes"]}
    cur_ws1 = {str(n) for n in row["weapon_set_1_nodes"]}
    cur_ws2 = {str(n) for n in row["weapon_set_2_nodes"]}
    cur_sh = cur_alloc - cur_ws2
    cur_tmap = _complete_travel_map(cur_alloc, base_tmap, eff)

    def _sig_key(sh: frozenset[str], w1: frozenset[str], w2: frozenset[str], tm: dict[str, str]) -> tuple:
        return (
            tier,
            tuple(sorted(sh | w2, key=int)),
            tuple(sorted(w1, key=int)),
            tuple(sorted(w2, key=int)),
            tuple(sorted(tm.items())),
        )

    def _payload(sh: frozenset[str], w1: frozenset[str], w2: frozenset[str], tm: dict[str, str]) -> dict:
        return dict(
            base_clean,
            alloc_nodes=sorted(sh | w2, key=int),
            weapon_set_1_nodes=sorted(w1, key=int),
            weapon_set_2_nodes=sorted(w2, key=int),
            travel_allocs=tm,
        )

    # Warm up simulator before fork and measure single-eval latency for adaptive batch sizing.
    init_key = _sig_key(frozenset(cur_sh), frozenset(cur_ws1), frozenset(cur_ws2), cur_tmap)
    t_warm0 = time.perf_counter()
    if init_key not in sim_cache:
        sim_cache[init_key] = _score_endgame_job(
            (tier, _payload(frozenset(cur_sh), frozenset(cur_ws1), frozenset(cur_ws2), cur_tmap))
        )
        new_sims += 1
        eval_dt = time.perf_counter() - t_warm0
    else:
        eval_dt = 0.25
    slow_tier = eval_dt >= 0.5
    eff_batch = max(96, min(max_batch, round(round_budget_s * max(1, workers) / max(0.08, eval_dt))))
    best_score = sim_cache[init_key]
    # Older records can fail even the first replay (for example, assuming a
    # life-cost conversion absent from the tree). Compete adjacent modeled
    # keystones and re-split both sets. No keystone is a mandatory target.
    if best_score is None and allow_ws_resize:
        frontier = set().union(*(tg.adj.get(n, ()) for n in cur_alloc)) - cur_alloc
        repairs = {}
        for add in sorted(frontier, key=int):
            node = eff[add]
            if not node.get("isKeystone") or node["name"] not in optimizer.v4.MAA_SUPPORTED_FLESH_CRUCIBLE_KEYSTONES:
                continue
            for drop in sorted(cur_alloc - filled_js - prot_extra, key=int):
                alloc = (cur_alloc - {drop}) | {add}
                if not optimizer.verify_connected(alloc, root, tg.adj):
                    continue
                if not tg.satisfies_unlock_constraints(alloc):
                    continue
                if not optimizer.audit_attribute_node_hygiene(alloc, tg.adj, raw_nodes, root=root).is_clean:
                    continue
                tm = _complete_travel_map(alloc, base_tmap, eff)
                # Probe the ordinary shared tree as well as specialized branches.
                splits = _generate_ws_resize_candidates(
                    alloc,
                    set(),
                    set(),
                    root,
                    tg,
                    raw_nodes,
                    filled_sockets=filled_js,
                    has_bm=has_bm or node["name"] == "Blood Magic",
                    max_ws=max_ws,
                    sizes=ws_sizes,
                    excluded_names=excluded_names,
                )
                for sh, w1, w2 in splits:
                    repairs[_sig_key(sh, w1, w2, tm)] = (sh, w1, w2, tm)
        if repairs:
            jobs = [(key, (tier, _payload(*sig))) for key, sig in repairs.items()]
            with _make_executor(workers) if workers > 1 else nullcontext() as executor:
                values, count = _eval_batch(_score_endgame_job, jobs, sim_cache, executor, slow_hint=True)
            new_sims += count
            gen_counts["keystone_recovery"] = len(jobs)
            for (sh, w1, w2, tm), score in zip(repairs.values(), values, strict=True):
                if score is None:
                    continue
                top_legal[sh, w1, w2] = (score, tm)
                if best_score is None or score > best_score:
                    cur_sh, cur_ws1, cur_ws2, cur_tmap = set(sh), set(w1), set(w2), tm
                    best_score = score
    if best_score is None:
        raise ValueError(f"{tier}: no legal seed tree found in canonical simulator")
    start_score = best_score
    top_legal[(frozenset(cur_sh), frozenset(cur_ws1), frozenset(cur_ws2))] = (best_score, cur_tmap)

    exec_ctx = _make_executor(workers)
    try:
        executor = exec_ctx.__enter__() if exec_ctx is not None else None

        # Phase 0b: Inject exact global C++17 DP tree topologies over ALL ~4,282 Duelist nodes via `core.exact_tree_solver`!
        if allow_ws_resize and max_rounds >= 2 and not slow_tier:
            from sebbuild_poe2.core import exact_tree_solver as _ets_m

            try:
                _cur_sh_set = set(cur_sh)
                _req_m = set(filled_js) | set(prot_extra) | {n for n in _cur_sh_set if eff.get(n, {}).get("isKeystone")}
                for _wset_m in (cur_ws1, cur_ws2):
                    if _wset_m:
                        _ancs = [
                            n for n in sorted(_cur_sh_set, key=int) if any(nb in _wset_m for nb in tg.adj.get(n, ()))
                        ]
                        if _ancs:
                            _req_m.add(_ancs[0])
                _forb_m = set(cur_ws1) | set(cur_ws2) | {str(n) for n in (row.get("disconnected_nodes") or ())}
                _ig_m = _ets_m.IndexedTreeGraph.from_tree_graph(tg, root, forbidden_nodes=_forb_m)
                _w_m = [
                    float(optimizer._score_maa_passive_node(nid, eff, has_blood_magic=has_bm))
                    for nid in _ig_m.idx_to_nid
                ]
                _req_mask_m = [
                    1 if (_ig_m.idx_to_nid[i] in _req_m or i == _ig_m.root_idx) else 0 for i in range(_ig_m.n)
                ]
                _dp_cands_m: list[tuple[frozenset[str], frozenset[str], frozenset[str], dict[str, str]]] = []
                _seen_dp_m: set[frozenset[str]] = {frozenset(_cur_sh_set)}
                _w_map_m = {_ig_m.idx_to_nid[i]: _w_m[i] for i in range(_ig_m.n)}
                for _mode_m in ("bfs", "prize_mild", "prize_strong"):
                    _ord_m, _par_m = _ets_m.build_spanning_tree(_ig_m, mode=_mode_m, node_scores=_w_m)
                    _res_m = _ets_m.solve_tree_knapsack_exact(
                        _ord_m, _par_m, _w_m, len(_cur_sh_set) + 1, req=_req_mask_m
                    )
                    if _res_m is None:
                        continue
                    _raw_m = [_ig_m.idx_to_nid[i] for i in _res_m[0] if i != _ig_m.root_idx]
                    _rep_m = _ets_m.repair_tree_hygiene(
                        _raw_m, tg, root, len(_cur_sh_set), _w_map_m, required_nodes=_req_m, forbidden_nodes=_forb_m
                    )
                    if _rep_m is None:
                        continue
                    _sh_fs = frozenset(_rep_m)
                    if _sh_fs in _seen_dp_m:
                        continue
                    _seen_dp_m.add(_sh_fs)
                    if _is_valid_endgame_split(
                        set(_sh_fs),
                        set(cur_ws1),
                        set(cur_ws2),
                        root,
                        tg.adj,
                        raw_nodes,
                        max_ws=max_ws,
                        has_blood_magic=has_bm,
                    ):
                        _tm_m = _complete_travel_map(set(_sh_fs) | set(cur_ws2), cur_tmap, eff)
                        _dp_cands_m.append((_sh_fs, frozenset(cur_ws1), frozenset(cur_ws2), _tm_m))
                if _dp_cands_m:
                    _kjobs_dp = [
                        (_sig_key(sh, w1, w2, tm), (tier, _payload(sh, w1, w2, tm))) for sh, w1, w2, tm in _dp_cands_m
                    ]
                    _sc_dp, _ns_dp = _eval_batch(
                        _score_endgame_job, _kjobs_dp, sim_cache, executor, slow_hint=slow_tier
                    )
                    new_sims += _ns_dp
                    for (sh, w1, w2, tm), sc in zip(_dp_cands_m, _sc_dp, strict=True):
                        if sc is None:
                            continue
                        prev = top_legal.get((sh, w1, w2))
                        if prev is None or sc > prev[0]:
                            top_legal[(sh, w1, w2)] = (sc, tm)
                        if sc > best_score + 1e-7:
                            best_score = sc
                            cur_sh, cur_ws1, cur_ws2, cur_tmap = set(sh), set(w1), set(w2), tm
            except (ValueError, RuntimeError, KeyError, AssertionError):
                pass

        # Phase 0: WS resize & split exploration on current alloc.
        if allow_ws_resize:
            splits = _generate_ws_resize_candidates(
                cur_sh | cur_ws2,
                cur_ws1,
                cur_ws2,
                root,
                tg,
                raw_nodes,
                filled_sockets=filled_js,
                has_bm=has_bm,
                max_ws=max_ws,
                sizes=ws_sizes,
                ws2_protected=ws2_protected,
                seed_ws_pairs=seed_ws_pairs,
                excluded_names=excluded_names,
            )
            # Include intermediate allocations between a fully protected split
            # and a damage-oriented split with its defences only on set II.
            if tier in optimizer.MAA_POB_EHP_FLOORS:
                seen = set(splits)
                for sh, w1, w2 in tuple(splits):
                    if not any(optimizer._is_life_or_defense_node(n, eff) for n in w2):
                        continue
                    for a, b in _share_defensive_paths(sh, w1, w2, tg, root, has_bm=has_bm, width=4):
                        alt = (sh | (w2 - b), a, b)
                        if alt not in seen and _is_valid_endgame_split(
                            *alt, root, tg.adj, raw_nodes, max_ws=max_ws, has_blood_magic=has_bm
                        ):
                            seen.add(alt)
                            splits.append(alt)
            gen_counts["ws_resize"] += len(splits)
            kjobs = []
            for sh, w1, w2 in splits:
                tm = _complete_travel_map(sh | w2, cur_tmap, eff)
                kjobs.append((_sig_key(sh, w1, w2, tm), (tier, _payload(sh, w1, w2, tm))))
            scores, ns = _eval_batch(_score_endgame_job, kjobs, sim_cache, executor, slow_hint=slow_tier)
            new_sims += ns
            for (sh, w1, w2), sc in zip(splits, scores, strict=True):
                if sc is None:
                    continue
                tm = _complete_travel_map(sh | w2, cur_tmap, eff)
                prev = top_legal.get((sh, w1, w2))
                if prev is None or sc > prev[0]:
                    top_legal[(sh, w1, w2)] = (sc, tm)
                if sc > best_score + 1e-7:
                    best_score = sc
                    cur_sh, cur_ws1, cur_ws2, cur_tmap = set(sh), set(w1), set(w2), tm
            if verbose:
                print(
                    f"  [{tier}] ws-resize: tested={len(splits)} new={ns} best={best_score:.5f} "
                    f"ws={len(cur_ws1)} (eval_dt={eval_dt:.2f}s eff_batch={eff_batch})",
                    flush=True,
                )

        # Iterative coordinate + multi-node search across shared, ws1, ws2, and cross-set shifts.
        w_cache: dict[str, dict[str, float]] = {}
        for r_idx in range(max_rounds):
            rounds_run = r_idx + 1
            batch_cands: list[tuple[float, frozenset[str], frozenset[str], frozenset[str], dict[str, str]]] = []
            seen_batch: set[tuple[frozenset[str], frozenset[str], frozenset[str]]] = {
                (frozenset(cur_sh), frozenset(cur_ws1), frozenset(cur_ws2))
            }

            def _try_push(
                sh_s: set[str],
                w1_s: set[str],
                w2_s: set[str],
                *,
                priority: float = 0.0,
                seen_batch=seen_batch,
                cur_tmap=cur_tmap,
                batch_cands=batch_cands,
            ) -> bool:
                fs = (frozenset(sh_s), frozenset(w1_s), frozenset(w2_s))
                if fs in seen_batch:
                    return False
                if not _is_valid_endgame_split(
                    sh_s, w1_s, w2_s, root, tg.adj, raw_nodes, max_ws=max_ws, has_blood_magic=has_bm
                ):
                    return False
                seen_batch.add(fs)
                tm = _complete_travel_map(sh_s | w2_s, cur_tmap, eff)
                batch_cands.append((priority, fs[0], fs[1], fs[2], tm))
                return True

            for mode in ("shared", "ws1", "ws2"):
                if mode == "ws1" and not cur_ws1:
                    continue
                if mode == "ws2" and not cur_ws2:
                    continue
                if mode == "shared":
                    cur_m = cur_sh | cur_ws2
                    prot_m = filled_js | cur_ws2 | prot_extra
                    forbid_m = set(cur_ws1)
                elif mode == "ws1":
                    cur_m = cur_sh | cur_ws1
                    prot_m = set(cur_sh)
                    forbid_m = set(cur_ws2)
                else:
                    cur_m = cur_sh | cur_ws2
                    prot_m = filled_js | set(cur_sh)
                    forbid_m = set(cur_ws1)

                if mode not in w_cache:
                    w_cache[mode] = _node_weights_for_mode(cur_m, eff, mode=mode, has_bm=has_bm)
                else:
                    for n in cur_m - set(w_cache[mode]):
                        w_cache[mode][n] = float(optimizer._score_maa_passive_node(n, eff, has_blood_magic=has_bm))

                props, pcounts = _multi_node_proposals(
                    cur_m,
                    root,
                    tg,
                    raw_nodes,
                    protected=prot_m,
                    forbidden=forbid_m,
                    weights=w_cache[mode],
                    max_hops=max_hops,
                    width=width,
                    max_cuts=max_cuts,
                    dp_slack=dp_slack,
                    dp_limit=dp_limit,
                    dp_frontier_cap=dp_frontier_cap,
                    allow_attr_bridge=True,
                    allow_keystones=True,
                    allow_empty_sockets=False,
                    excluded_names=excluded_names,
                    cluster_max_size=8,
                    cluster_limit=100,
                    include_1node=True,
                )
                gen_counts[f"{mode}_1node"] += pcounts["one_node"]
                gen_counts[f"{mode}_multinode"] += pcounts["branch_exchange"] + pcounts["dp"] + pcounts["cluster_swap"]
                for cand in props:
                    cs = set(cand)
                    add_n = cs - cur_m
                    rem_n = cur_m - cs
                    wm = w_cache[mode]
                    prio = sum(
                        wm.get(n, float(optimizer._score_maa_passive_node(n, eff, has_blood_magic=has_bm)))
                        for n in add_n
                    ) - sum(wm.get(n, 0.0) for n in rem_n)
                    # Slight boost for keystones and multi-node escapes so they aren't drowned out by tiny 1-node tweaks.
                    if any((raw_nodes.get(n) or {}).get("isKeystone") for n in add_n):
                        prio += 50.0
                    if mode == "shared":
                        _try_push(cs - cur_ws2, cur_ws1, cur_ws2, priority=prio)
                    elif mode == "ws1":
                        _try_push(cur_sh, cs - cur_sh, cur_ws2, priority=prio + 5.0)
                    else:
                        _try_push(cur_sh, cur_ws1, cs - cur_sh, priority=prio)

            # Cross-set shift: move 1..2 shared leaves to WS2 and grow 1..2 WS1 nodes (or swap WS1/WS2 size).
            if allow_ws_resize and len(cur_ws1) < max_ws:
                grow_sizes = [len(cur_ws1) + d for d in (1, 2, 4, 6) if len(cur_ws1) + d <= max_ws]
                for sh, w1, w2 in _generate_ws_resize_candidates(
                    cur_sh | cur_ws2,
                    cur_ws1,
                    cur_ws2,
                    root,
                    tg,
                    raw_nodes,
                    filled_sockets=filled_js,
                    has_bm=has_bm,
                    max_ws=max_ws,
                    sizes=grow_sizes,
                    excluded_names=excluded_names,
                ):
                    if _try_push(set(sh), set(w1), set(w2), priority=100.0):
                        gen_counts["cross_ws_shift"] += 1

            # Rank uncached candidates by heuristic priority and apply latency-adaptive batch cap.
            uncached = [c for c in batch_cands if _sig_key(c[1], c[2], c[3], c[4]) not in sim_cache]
            uncached.sort(key=lambda c: (-c[0], len(c[2]), sorted(c[1] | c[3], key=int)))
            if len(uncached) > eff_batch:
                uncached = uncached[:eff_batch]

            if not uncached:
                break
            kjobs = [(_sig_key(sh, w1, w2, tm), (tier, _payload(sh, w1, w2, tm))) for _, sh, w1, w2, tm in uncached]
            t_rb = time.perf_counter()
            scores, ns = _eval_batch(_score_endgame_job, kjobs, sim_cache, executor, slow_hint=slow_tier)
            new_sims += ns
            if ns > 0 and r_idx == 0:
                # Refine latency estimate from actual parallel throughput (keeps slow tiers bounded).
                wall = time.perf_counter() - t_rb
                per_eval = wall * max(1, workers) / max(1, ns)
                eff_batch = max(96, min(max_batch, round(round_budget_s * max(1, workers) / max(0.08, per_eval))))

            improved = False
            for (_, sh, w1, w2, tm), sc in zip(uncached, scores, strict=True):
                if sc is None:
                    continue
                prev = top_legal.get((sh, w1, w2))
                if prev is None or sc > prev[0]:
                    top_legal[(sh, w1, w2)] = (sc, tm)
                if sc > best_score + 1e-7:
                    best_score = sc
                    cur_sh, cur_ws1, cur_ws2, cur_tmap = set(sh), set(w1), set(w2), tm
                    improved = True
            if verbose:
                print(
                    f"  [{tier}] r{rounds_run}: gen={len(batch_cands)} sim={ns} "
                    f"wall={time.perf_counter() - t_rb:.1f}s best={best_score:.5f} ws={len(cur_ws1)} impr={improved}",
                    flush=True,
                )
            if not improved:
                break
    finally:
        if exec_ctx is not None:
            exec_ctx.__exit__(None, None, None)

    all_ranked = sorted(
        [(sc, sh, w1, w2, tm) for (sh, w1, w2), (sc, tm) in top_legal.items()],
        key=lambda x: (-x[0], len(x[2]), sorted(x[1] | x[3], key=int)),
    )
    # Keep top overall PLUS the best 2 per distinct WS size so constrained DP transitions (A6->E->M)
    # can select smaller WS splits when a 24-pt split exceeds the 10-point reassignment cap.
    ranked_top = list(all_ranked[:keep_top])
    seen_top = {(x[1], x[2], x[3]) for x in ranked_top}
    per_k: dict[int, int] = {}
    for item in all_ranked:
        k = len(item[2])
        if per_k.get(k, 0) < 2 and (item[1], item[2], item[3]) not in seen_top:
            ranked_top.append(item)
            seen_top.add((item[1], item[2], item[3]))
            per_k[k] = per_k.get(k, 0) + 1
    best_row = dict(
        row,
        alloc_nodes=sorted(cur_sh | cur_ws2, key=int),
        weapon_set_1_nodes=sorted(cur_ws1, key=int),
        weapon_set_2_nodes=sorted(cur_ws2, key=int),
        travel_allocs=cur_tmap,
    )
    stats = {
        "tier": tier,
        "start_objective": start_score,
        "final_objective": best_score,
        "delta_objective": best_score - start_score,
        "rounds": rounds_run,
        "new_simulations": new_sims,
        "legal_states_found": len(top_legal),
        "generated": gen_counts,
        "start_ws_size": len(row["weapon_set_1_nodes"]),
        "final_ws_size": len(cur_ws1),
        "max_ws_cap": max_ws,
    }
    return best_row, ranked_top, stats


def search_campaign_stage_broad(
    stage: int,
    row: dict,
    tg: builder.TreeGraph,
    lesson: str,
    *,
    required: set[str] = frozenset(),
    superset_pool: set[str] | None = None,
    workers: int = 4,
    cache: dict | None = None,
    max_rounds: int = 3,
    max_hops: int = 6,
    width: int = 12,
    max_cuts: int = 3,
    dp_slack: int = 4,
    dp_limit: int = 32,
    dp_frontier_cap: int = 24,
    keep_top: int = 32,
    max_batch: int = 1200,
    extra_seeds: Iterable[Iterable[str]] = (),
) -> tuple[list[tuple[float, frozenset[str], dict[str, str]]], dict]:
    """Run broader automatic multi-node + 1-node search on one campaign stage (Acts 1-6)."""
    root = builder.DUELIST_ROOT
    raw_nodes = builder.RAW_NODES
    eff = tg.eff_nodes
    base_tmap = dict(row.get("travel_allocs") or {})
    cur = {str(n) for n in row["alloc_nodes"]}
    budget = len(cur)
    sim_cache = {} if cache is None else cache
    new_sims = 0
    gen_counts = {"one_node": 0, "multinode": 0, "seeds": 0}
    top_legal: dict[frozenset[str], tuple[float, dict[str, str]]] = {}

    def _key(nodes: frozenset[str], tm: dict[str, str]) -> tuple:
        return (stage, tuple(sorted(nodes, key=int)), tuple(sorted(tm.items())))

    init_fs = frozenset(cur)
    init_tm = _complete_travel_map(cur, base_tmap, eff)
    ik = _key(init_fs, init_tm)
    if ik not in sim_cache:
        sim_cache[ik] = _score_campaign_job((stage, row, sorted(cur, key=int), init_tm, lesson))
        new_sims += 1
    best_score = sim_cache[ik]
    if best_score is None:
        raise ValueError(f"Act {stage}: seed tree is not legal")
    top_legal[init_fs] = (best_score, init_tm)
    start_score = best_score
    cur_tm = init_tm

    weights = _node_weights_for_mode(cur, eff, mode="shared", has_bm=False)
    forbid_base = set()
    if superset_pool is not None:
        forbid_base = set(eff) - superset_pool - {root}

    exec_ctx = _make_executor(workers)
    try:
        executor = exec_ctx.__enter__() if exec_ctx is not None else None
        # Evaluate any extra seed trees first (e.g., reverse-peeled from Act+1 or Early).
        seed_cands: list[tuple[frozenset[str], dict[str, str]]] = []
        for s_it in extra_seeds:
            ss = frozenset(str(n) for n in s_it)
            if (
                len(ss) == budget
                and ss not in top_legal
                and required <= ss
                and optimizer.verify_connected(ss, root, tg.adj)
                and tg.satisfies_unlock_constraints(ss)
                and optimizer.audit_attribute_node_hygiene(ss, tg.adj, raw_nodes, root=root).is_clean
            ):
                seed_cands.append((ss, _complete_travel_map(ss, base_tmap, eff)))
        if seed_cands:
            gen_counts["seeds"] += len(seed_cands)
            kjobs = [(_key(ss, tm), (stage, row, sorted(ss, key=int), tm, lesson)) for ss, tm in seed_cands]
            scores, ns = _eval_batch(_score_campaign_job, kjobs, sim_cache, executor)
            new_sims += ns
            for (ss, tm), sc in zip(seed_cands, scores, strict=True):
                if sc is not None:
                    top_legal[ss] = (sc, tm)
                    if sc > best_score + 1e-7:
                        best_score = sc
                        cur, cur_tm = set(ss), tm

        rounds_run = 0
        for r_idx in range(max_rounds):
            rounds_run = r_idx + 1
            for n in cur - set(weights):
                weights[n] = float(optimizer._score_maa_passive_node(n, eff, has_blood_magic=False))
            props, pcounts = _multi_node_proposals(
                cur,
                root,
                tg,
                raw_nodes,
                protected=set(required),
                forbidden=forbid_base,
                weights=weights,
                max_hops=max_hops,
                width=width,
                max_cuts=max_cuts,
                dp_slack=dp_slack,
                dp_limit=dp_limit,
                dp_frontier_cap=dp_frontier_cap,
                allow_attr_bridge=True,
                allow_keystones=True,
                allow_empty_sockets=(stage >= 2),
                cluster_max_size=min(8, max(2, budget // 6)),
                cluster_limit=100,
                include_1node=True,
            )
            gen_counts["one_node"] += pcounts["one_node"]
            gen_counts["multinode"] += pcounts["branch_exchange"] + pcounts["dp"] + pcounts["cluster_swap"]
            valid: list[tuple[frozenset[str], dict[str, str]]] = []
            for cand in props:
                if cand in top_legal:
                    continue
                if not optimizer.verify_connected(cand, root, tg.adj):
                    continue
                if not tg.satisfies_unlock_constraints(cand):
                    continue
                if not optimizer.audit_attribute_node_hygiene(cand, tg.adj, raw_nodes, root=root).is_clean:
                    continue
                tm = _complete_travel_map(cand, cur_tm, eff)
                valid.append((cand, tm))
            if len(valid) > max_batch:
                valid = [v for v in valid if _key(v[0], v[1]) not in sim_cache][:max_batch]
            if not valid:
                break
            kjobs = [(_key(ss, tm), (stage, row, sorted(ss, key=int), tm, lesson)) for ss, tm in valid]
            scores, ns = _eval_batch(_score_campaign_job, kjobs, sim_cache, executor)
            new_sims += ns
            improved = False
            for (ss, tm), sc in zip(valid, scores, strict=True):
                if sc is None:
                    continue
                prev = top_legal.get(ss)
                if prev is None or sc > prev[0]:
                    top_legal[ss] = (sc, tm)
                if sc > best_score + 1e-7:
                    best_score = sc
                    cur, cur_tm = set(ss), tm
                    improved = True
            if not improved:
                break
    finally:
        if exec_ctx is not None:
            exec_ctx.__exit__(None, None, None)

    ranked = sorted(
        [(sc, ss, tm) for ss, (sc, tm) in top_legal.items()],
        key=lambda x: (-x[0], sorted(x[1], key=int)),
    )[:keep_top]
    return ranked, {
        "stage": f"act_{stage}",
        "start_objective": start_score,
        "final_objective": best_score,
        "delta_objective": best_score - start_score,
        "rounds": rounds_run,
        "new_simulations": new_sims,
        "legal_states_found": len(top_legal),
        "generated": gen_counts,
    }


def _starting_routes(stage, base, tg, protected, forbidden, excluded):
    """Reroute from the class start, including through another exit.

    Campaign proposals can also fund a longer route by deferring one leaf
    or a two-point branch. Weapon sets and progression are checked below.
    """
    root = builder.DUELIST_ROOT
    pool = {
        n
        for n, data in tg.eff_nodes.items()
        if data != tg.raw_nodes[n]
        and n not in protected
        and n not in forbidden
        and data.get("name") not in excluded
        and not optimizer._is_attr_node(n, tg.eff_nodes)
    }
    weights = {n: optimizer._score_maa_passive_node(n, tg.eff_nodes, has_blood_magic=stage >= 9) for n in pool}

    def shortlist(region, drop, limit):
        candidates = trees.region_exchanges(root, tg.adj, base, region)
        eligible = (nodes for nodes in islice(candidates, 12000) if not nodes & drop)
        # Ranking is only for proposal generation. Each route must still
        # pass exact combat and respec checks on both weapon sets.
        return heapq.nlargest(limit, eligible, key=lambda ns: sum(weights[n] for n in sorted(ns & pool)))

    yield from shortlist(pool, set(), 512)
    if stage <= 6:
        fixed = protected | pool | {n for n in base if tg.eff_nodes[n].get("isJewelSocket")}
        branches = _removable_subtrees(base, root, tg.adj, fixed, max_size=2)
        branches.extend(
            frozenset([n]) for n in sorted(base - fixed, key=int) if len(set(tg.adj[n]) & (base | {root})) == 1
        )
        for branch in branches:
            yield from shortlist(pool | branch, branch, 48)


def search_progression(
    pack: dict,
    *,
    workers: int = 4,
    max_changes: int = 1,
    recombinations: int = 0,
    recombination_seed: int = 415630,
    reroute_start: bool = False,
    active_stages: tuple[int, ...] = tuple(range(1, 11)),
    _cache: dict | None = None,
) -> tuple[list[list[str]], dict]:
    """Exhaust shared passive exchanges inside the stated radius, with fixed WS assignments."""
    root = builder.DUELIST_ROOT
    tg = builder.TreeGraph("Duelist", ascendancy_id="Duelist1", asc_nodes=builder.ASC_STAGES[8], roots=[root])
    acts = pack["campaign_stages"]["acts"]
    early = pack["early"]
    w1, w2 = builder._plan_campaign_weapon_sets(
        {i: acts[f"act_{i}"]["alloc_nodes"] for i in range(1, 7)},
        early["alloc_nodes"],
        early["weapon_set_1_nodes"],
        early["weapon_set_2_nodes"],
        tg,
    )
    lesson = builder.v4.resolve_campaign_choices(pack.get("early") or pack["chase"])
    campaign = {i: dict(acts[f"act_{i}"]) for i in range(1, 7)}
    builder.optimize_campaign_mapping(
        {i: r["alloc_nodes"] for i, r in campaign.items()},
        campaign,
        early,
        tg,
        w1,
        w2,
        {i: r["travel_allocs"] for i, r in campaign.items()},
        lesson,
    )
    jobs = []
    masks = {}
    tokens = {}
    sizes = []
    start_counts = []
    for stage in range(1, 11):
        if stage <= 6:
            row = dict(campaign[stage], _ws1=w1.get(stage, ()), _ws2=w2.get(stage, ()))
            s1, s2 = set(w1.get(stage, ())), set(w2.get(stage, ()))
            filled_js: set[str] = set()
        else:
            row = dict(pack[TIERS[stage - 7]], search_evidence={})
            s1, s2 = set(row["weapon_set_1_nodes"]), set(row["weapon_set_2_nodes"])
            filled_js = _filled_sockets(row)
        base = set(row["alloc_nodes"])
        fixed = s2 | set(row["travel_allocs"]) | (filled_js & base)
        locked = s1 | set(row.get("disconnected_nodes", ()))
        excluded_names = _excluded_notable_names(row)
        domain = set(base)
        frontier = base | {root}
        for _ in range(max_changes if stage in active_stages else 0):
            extra = set()
            for u in frontier:
                for i in tg.adj[u]:
                    node = tg.eff_nodes.get(i, {})
                    if (
                        i != root
                        and i not in domain
                        and i not in locked
                        and node.get("stats")
                        and not any(node.get(k) for k in ("isMastery", "isJewelSocket", "ascendancyName"))
                        and not optimizer._is_attr_node(i, tg.eff_nodes)
                        and node.get("name") not in excluded_names
                    ):
                        extra.add(i)
            frontier = extra
            domain.update(extra)
        n_before = len(jobs)
        local = trees.connected_allocations(root, tg.adj, base, domain, required=fixed, max_changes=max_changes)
        routes = (
            _starting_routes(stage, base, tg, fixed, locked, excluded_names)
            if reroute_start and stage in active_stages
            else ()
        )
        start_counts.append(0)
        for nodes in chain(local, routes):
            if (stage, nodes) in masks:
                continue
            shared = nodes - s2
            if not optimizer.verify_connected(shared, root, tg.adj) or not optimizer.verify_connected(
                shared | s1, root, tg.adj
            ):
                continue
            disc_s = set(row.get("disconnected_nodes", ()))
            if not tg.satisfies_unlock_constraints(shared | s1 | disc_s) or not tg.satisfies_unlock_constraints(
                shared | s2 | disc_s
            ):
                continue
            if any(
                not optimizer.audit_attribute_node_hygiene(shared | w, tg.adj, builder.RAW_NODES, root=root).is_clean
                for w in (s1, s2)
            ):
                continue
            mask = 0
            for group, bucket in enumerate(
                (shared, s1, s2, set(row["asc_nodes"]) - {"62386", "39383"}, row.get("disconnected_nodes", ()))
            ):
                for nid in bucket:
                    key = (nid, group, row["travel_allocs"].get(nid))
                    mask |= 1 << tokens.setdefault(key, len(tokens))
            masks[stage, nodes] = mask
            if len(nodes - base) > max_changes:
                start_counts[-1] += 1
            jobs.append((stage, row, sorted(nodes, key=int), lesson))
        sizes.append(len(jobs) - n_before - start_counts[-1])
    # Reuse combat results only for the same loadout during this optimization.
    cache = {} if _cache is None else _cache
    keys = [
        (
            stage,
            tuple(nodes),
            tuple(sorted(row["travel_allocs"].items())),
            tuple(row.get("_ws1", ())),
            tuple(row.get("_ws2", ())),
        )
        for stage, row, nodes, _ in jobs
    ]
    pending = {key: job for key, job in zip(keys, jobs) if key not in cache}
    if workers > 1 and pending:
        exec_ctx = _make_executor(workers)
        assert exec_ctx is not None
        with exec_ctx as executor:
            cache.update(zip(pending, executor.map(_score, pending.values(), chunksize=1)))
    else:
        cache.update(zip(pending, map(_score, pending.values())))
    results = [cache[k] for k in keys]
    layers = [[] for _ in sizes]
    scores = [[] for _ in sizes]
    for (stage, _, nodes, _), score in zip(jobs, results):
        if score is not None:
            layers[stage - 1].append(frozenset(nodes))
            scores[stage - 1].append(score)

    extras = []
    rows = {stage: row for stage, row, _, _ in jobs}
    if (
        recombinations
        and max_changes == 1
        and all(layer and layer[0] == set(rows[i]["alloc_nodes"]) for i, layer in enumerate(layers, 1))
    ):

        def valid(stage, nodes):
            row = rows[stage]
            s1 = set(w1.get(stage, ())) if stage <= 6 else set(row["weapon_set_1_nodes"])
            s2 = set(w2.get(stage, ())) if stage <= 6 else set(row["weapon_set_2_nodes"])
            has_bm_s = stage >= 8 and (row.get("gear_spec") or {}).get("sustain_mode") != "mana"
            return _is_valid_endgame_split(
                set(nodes) - s2, s1, s2, root, tg.adj, builder.RAW_NODES, has_blood_magic=has_bm_s
            )

        for stage, nodes in trees.recombine_exchanges(
            layers, scores, masks, valid, per_stage=recombinations, seed=recombination_seed
        ):
            extras.append((stage, rows[stage], sorted(nodes, key=int), lesson))
        with _make_executor(workers) if workers > 1 else nullcontext() as executor:
            results = list(executor.map(_score, extras, chunksize=1)) if executor else list(map(_score, extras))
        for (stage, _, nodes, _), score in zip(extras, results, strict=True):
            if score is not None:
                layers[stage - 1].append(frozenset(nodes))
                scores[stage - 1].append(score)

    def fits(stage, i, j):
        if stage >= 8:
            return True
        a = masks[stage, layers[stage - 1][i]]
        b = masks[stage + 1, layers[stage][j]]
        return (a & ~b).bit_count() <= (0 if stage < 6 else 10)

    path = trees.best_progression(scores, fits)
    chosen = [sorted(layer[i], key=int) for layer, i in zip(layers, path.indices)]
    selected = [layer[i] for layer, i in zip(scores, path.indices, strict=True)]
    best_sampled = [max(layer) for layer in scores]
    return chosen, {
        "max_shared_replacements": max_changes,
        "active_stages": list(active_stages),
        "fixed": "equipment, skills, ascendancy, weapon branches, travel, anoint and filled jewel sockets",
        "single_exchange_replayed": sizes,
        "extra_starting_routes": start_counts,
        "new_simulations": len(pending) + len(extras),
        "sampled_recombinations": len(extras),
        "recombination_limit_per_stage": recombinations,
        "recombination_seed": recombination_seed,
        "best_sampled": best_sampled,
        "selected_by_stage": selected,
        # Compare the composite on its original scale. A log-score ratio
        # would disguise losses. Sample maxima give no global upper bound.
        "fraction_of_best_sampled": [math.exp(a - b) for a, b in zip(selected, best_sampled, strict=True)],
        "endgame_objective": "canonical _maa_loadout_objective (hard life, max-hit, EHP and sustain gates)",
        "passed": list(map(len, layers)),
        "feasible_paths": path.feasible_paths,
        "score": path.score,
    }


def _peel_nested_candidates(
    target_tree: set[str],
    budget: int,
    root: str,
    adj: dict[str, set[str]] | dict[str, list[str]],
    raw_nodes: dict[str, dict],
    weights: dict[str, float],
    *,
    required: set[str] = frozenset(),
    count: int = 8,
) -> list[frozenset[str]]:
    """Generate clean nested subsets of `target_tree` of size `budget` by peeling lowest-value leaves."""
    if len(target_tree) <= budget or not (required <= target_tree):
        return []
    out: set[frozenset[str]] = set()
    for mode in range(max(1, count)):
        cur = set(target_tree)
        ok = True
        while len(cur) > budget:
            occ = {u: (set(adj.get(u, ())) & (cur | {root})) for u in cur | {root}}
            leaves = [u for u in sorted(cur - required, key=int) if len(occ[u]) == 1]
            if not leaves:
                ok = False
                break
            leaves.sort(key=lambda u: (weights.get(u, 0.0), int(u)))
            pick = leaves[
                min(mode if len(cur) == len(target_tree) else (mode % max(1, min(3, len(leaves)))), len(leaves) - 1)
            ]
            cur.remove(pick)
        if (
            ok
            and len(cur) == budget
            and optimizer.verify_connected(cur, root, adj)
            and tg_core.satisfies_regular_unlock_constraints(cur, raw_nodes)
            and optimizer.audit_attribute_node_hygiene(cur, adj, raw_nodes, root=root).is_clean
        ):
            out.add(frozenset(cur))
    return sorted(out, key=lambda x: sorted(x, key=int))


def polish_progression(
    pack: dict,
    *,
    workers: int = 4,
    broad: bool = True,
    max_ws: int = MAX_WS_POINTS,
    max_rounds: int = 3,
    max_hops: int = 6,
    round_budget_s: float = 35.0,
    max_polish_passes: int | None = None,
    verbose: bool = False,
) -> list[dict]:
    """Run broader automatic search (WS1/WS2 + multi-node + joint 0/10/10 DP) then 1-node shared polish."""
    history: list[dict] = []
    if broad:
        t0 = time.perf_counter()
        root = builder.DUELIST_ROOT
        tg = builder.TreeGraph("Duelist", ascendancy_id="Duelist1", asc_nodes=builder.ASC_STAGES[8], roots=[root])
        acts = pack["campaign_stages"]["acts"]
        lesson = builder.v4.resolve_campaign_choices(pack.get("early") or pack["chase"])
        eg_cache: dict = {}
        camp_cache: dict = {}
        stage_stats: list[dict] = []

        # 1. Broad endgame search on Late and Chase (unconstrained transitions).
        endgame_pools: dict[
            str, list[tuple[float, frozenset[str], frozenset[str], frozenset[str], dict[str, str]]]
        ] = {}
        for tier in ("late", "chase"):
            def_prot = {
                str(n) for n in pack[tier]["alloc_nodes"] if optimizer._is_life_or_defense_node(str(n), tg.eff_nodes)
            }
            _, top_list, st = search_endgame_stage_broad(
                tier,
                pack[tier],
                tg,
                workers=workers,
                cache=eg_cache,
                max_rounds=max_rounds,
                max_hops=max_hops,
                max_ws=max_ws,
                ws2_protected=def_prot,
                keep_top=12,
                round_budget_s=round_budget_s,
                verbose=verbose,
            )
            endgame_pools[tier] = top_list
            stage_stats.append(st)

        # 2. Broad endgame search on Early and Mid (keep top pools for exact <=10 transition DP).
        _cw1_init, cw2_init = builder._plan_campaign_weapon_sets(
            {i: acts[f"act_{i}"]["alloc_nodes"] for i in range(1, 7)},
            pack["early"]["alloc_nodes"],
            pack["early"]["weapon_set_1_nodes"],
            pack["early"]["weapon_set_2_nodes"],
            tg,
        )
        a6_shared_init = set(acts["act_6"]["alloc_nodes"]) - set(cw2_init.get(6, ()))
        _, early_top, st_e = search_endgame_stage_broad(
            "early",
            pack["early"],
            tg,
            workers=workers,
            cache=eg_cache,
            max_rounds=max_rounds,
            max_hops=max_hops,
            max_ws=max_ws,
            ws2_protected=a6_shared_init,
            keep_top=24,
            round_budget_s=round_budget_s,
            verbose=verbose,
        )
        stage_stats.append(st_e)
        # Ensure incumbent Early is always in pool.
        inc_e_sh = frozenset(set(pack["early"]["alloc_nodes"]) - set(pack["early"]["weapon_set_2_nodes"]))
        inc_e_w1 = frozenset(pack["early"]["weapon_set_1_nodes"])
        inc_e_w2 = frozenset(pack["early"]["weapon_set_2_nodes"])
        inc_e_tm = _complete_travel_map(pack["early"]["alloc_nodes"], pack["early"].get("travel_allocs"), tg.eff_nodes)
        if not any((x[1], x[2], x[3]) == (inc_e_sh, inc_e_w1, inc_e_w2) for x in early_top):
            early_top.append((st_e["start_objective"], inc_e_sh, inc_e_w1, inc_e_w2, inc_e_tm))
        endgame_pools["early"] = early_top

        seed_ws_for_mid = [(set(x[2]), set(x[3])) for x in early_top[:4]]
        _, mid_top, st_m = search_endgame_stage_broad(
            "mid",
            pack["mid"],
            tg,
            workers=workers,
            cache=eg_cache,
            max_rounds=max_rounds,
            max_hops=max_hops,
            max_ws=max_ws,
            seed_ws_pairs=seed_ws_for_mid,
            keep_top=32,
            round_budget_s=round_budget_s,
            verbose=verbose,
        )
        stage_stats.append(st_m)
        inc_m_sh = frozenset(set(pack["mid"]["alloc_nodes"]) - set(pack["mid"]["weapon_set_2_nodes"]))
        inc_m_w1 = frozenset(pack["mid"]["weapon_set_1_nodes"])
        inc_m_w2 = frozenset(pack["mid"]["weapon_set_2_nodes"])
        inc_m_tm = _complete_travel_map(pack["mid"]["alloc_nodes"], pack["mid"].get("travel_allocs"), tg.eff_nodes)
        if not any((x[1], x[2], x[3]) == (inc_m_sh, inc_m_w1, inc_m_w2) for x in mid_top):
            mid_top.append((st_m["start_objective"], inc_m_sh, inc_m_w1, inc_m_w2, inc_m_tm))
        endgame_pools["mid"] = mid_top

        # Also run a Mid search seeded directly from the top Early winning alloc+WS to ensure feasible <=10 pair.
        best_e = early_top[0]
        if (best_e[1], best_e[2], best_e[3]) != (inc_e_sh, inc_e_w1, inc_e_w2):
            e_alloc = set(best_e[1] | best_e[3])
            m_budget = len(pack["mid"]["alloc_nodes"])
            if len(e_alloc) <= m_budget and not (set(best_e[2]) & e_alloc):
                w_m = _node_weights_for_mode(tg.eff_nodes.keys(), tg.eff_nodes, mode="shared", has_bm=False)
                # Grow m_budget - len(e_alloc) best connected non-WS1 shared nodes on top of Early's alloc.
                grown_sh = set(best_e[1])
                grown_w1 = set(best_e[2])
                grown_w2 = set(best_e[3])
                # Also drop empty socket 11753? Keep simple: grow onto shared.
                while len(grown_sh | grown_w2) < m_budget:
                    front = [
                        nb
                        for u in grown_sh | {root}
                        for nb in tg.adj.get(u, ())
                        if nb not in grown_sh
                        and nb not in grown_w1
                        and nb not in grown_w2
                        and nb != root
                        and _allowed_target_node(
                            nb,
                            root,
                            tg.eff_nodes,
                            builder.RAW_NODES,
                            forbidden=grown_sh | grown_w1 | grown_w2,
                            allow_keystones=False,
                            allow_empty_sockets=False,
                            excluded_names=_excluded_notable_names(pack["mid"]),
                        )
                    ]
                    if not front:
                        break
                    # Prefer nodes already in incumbent Mid, then highest weight.
                    front.sort(
                        key=lambda n: (
                            0 if n in set(pack["mid"]["alloc_nodes"]) else 1,
                            -w_m.get(n, 0.0),
                            int(n),
                        )
                    )
                    grown_sh.add(front[0])
                if len(grown_sh | grown_w2) == m_budget and _is_valid_endgame_split(
                    grown_sh,
                    grown_w1,
                    grown_w2,
                    root,
                    tg.adj,
                    builder.RAW_NODES,
                    max_ws=max_ws,
                    has_blood_magic=(pack["mid"].get("gear_spec") or {}).get("sustain_mode") != "mana",
                ):
                    mid_seed = dict(
                        pack["mid"],
                        alloc_nodes=sorted(grown_sh | grown_w2, key=int),
                        weapon_set_1_nodes=sorted(grown_w1, key=int),
                        weapon_set_2_nodes=sorted(grown_w2, key=int),
                        travel_allocs=_complete_travel_map(grown_sh | grown_w2, best_e[4], tg.eff_nodes),
                    )
                    try:
                        _, mid_seeded_top, st_ms = search_endgame_stage_broad(
                            "mid",
                            mid_seed,
                            tg,
                            workers=workers,
                            cache=eg_cache,
                            max_rounds=max(1, max_rounds - 1),
                            max_hops=max_hops,
                            allow_ws_resize=False,
                            max_ws=max_ws,
                            keep_top=24,
                            round_budget_s=round_budget_s,
                            verbose=verbose,
                        )
                        stage_stats.append(dict(st_ms, note="mid_seeded_from_best_early"))
                        seen_m = {(x[1], x[2], x[3]) for x in endgame_pools["mid"]}
                        for item in mid_seeded_top:
                            if (item[1], item[2], item[3]) not in seen_m:
                                endgame_pools["mid"].append(item)
                                seen_m.add((item[1], item[2], item[3]))
                    except ValueError:
                        pass

        # 3. Broad campaign search (Acts 1-6) with reverse-peeled seeds from Early + incumbent chain.
        w_camp = _node_weights_for_mode(
            set(pack["early"]["alloc_nodes"]) | set(best_e[1] | best_e[3]),
            tg.eff_nodes,
            mode="shared",
            has_bm=False,
        )
        camp_pools: dict[int, list[tuple[float, frozenset[str], dict[str, str]]]] = {}
        for stage in range(6, 0, -1):
            row = acts[f"act_{stage}"]
            budget = len(row["alloc_nodes"])
            seeds: list[frozenset[str]] = []
            if stage == 6:
                for _, sh, _, w2, _ in endgame_pools["early"][:4]:
                    seeds.extend(
                        _peel_nested_candidates(set(sh | w2), budget, root, tg.adj, builder.RAW_NODES, w_camp, count=6)
                    )
            else:
                for _, nxt_ss, _ in camp_pools[stage + 1][:4]:
                    seeds.extend(
                        _peel_nested_candidates(set(nxt_ss), budget, root, tg.adj, builder.RAW_NODES, w_camp, count=4)
                    )
            ranked, st_c = search_campaign_stage_broad(
                stage,
                row,
                tg,
                lesson,
                workers=workers,
                cache=camp_cache,
                max_rounds=max(1, max_rounds - 1),
                max_hops=max_hops,
                keep_top=32,
                extra_seeds=seeds,
            )
            inc_fs = frozenset(row["alloc_nodes"])
            inc_tm = _complete_travel_map(row["alloc_nodes"], row.get("travel_allocs"), tg.eff_nodes)
            if not any(x[1] == inc_fs for x in ranked):
                ranked.append((st_c["start_objective"], inc_fs, inc_tm))
            camp_pools[stage] = ranked
            stage_stats.append(st_c)
            if verbose:
                print(
                    f"  [act_{stage}] {st_c['start_objective']:.5f} -> {st_c['final_objective']:.5f} "
                    f"({st_c['delta_objective']:+.5f}) sims={st_c['new_simulations']} legal={st_c['legal_states_found']}",
                    flush=True,
                )

        # 4. Joint 10-stage DP enforcing 0/10/10 progression (including exact WS reassignments).
        # Build layers: acts 1..6 (index 0..5), early (6), mid (7), late (8), chase (9).
        layers_camp = [camp_pools[s] for s in range(1, 7)]
        layers_eg = [endgame_pools[t] for t in TIERS]
        scores_all = [[x[0] for x in lyr] for lyr in layers_camp] + [[x[0] for x in lyr] for lyr in layers_eg]
        a6_asc = {str(n) for n in acts["act_6"]["asc_nodes"]}
        e_asc = {str(n) for n in pack["early"]["asc_nodes"]}
        m_asc = {str(n) for n in pack["mid"]["asc_nodes"]}

        # Cache campaign-to-early compatibility checks.
        a6_e_cache: dict[tuple[int, int], bool] = {}

        def _fits_broad(dest_layer: int, i: int, j: int) -> bool:
            if 1 <= dest_layer <= 5:
                _, prev_ss, _ = layers_camp[dest_layer - 1][i]
                _, next_ss, _ = layers_camp[dest_layer][j]
                return prev_ss <= next_ss
            if dest_layer == 6:
                key = (i, j)
                if key not in a6_e_cache:
                    _, a6_ss, _a6_tm = layers_camp[5][i]
                    _, e_sh, e_w1, e_w2, e_tm = layers_eg[0][j]
                    e_alloc = set(e_sh | e_w2)
                    # Conservative check matching optimizer.py:11338 (assuming A6 has no WS split mismatch beyond plan).
                    # Verify using exact _plan_campaign_weapon_sets on an approximate monotone chain if possible.
                    removed = set(a6_ss) - (e_alloc | set(e_w1))
                    if len(removed) > 10:
                        a6_e_cache[key] = False
                    else:
                        # Count A6 nodes in Early's WS1 as reassigned; A6 nodes in Early's WS2 might be placed in WS2.
                        # Full exact WS plan is verified after DP on the chosen 6-act chain.
                        ws_re_min = len(set(a6_ss) & set(e_w1))
                        a6_e_cache[key] = len(removed) + ws_re_min <= 10
                return a6_e_cache[key]
            if dest_layer == 7:
                _, e_sh, e_w1, e_w2, e_tm = layers_eg[0][i]
                _, m_sh, m_w1, m_w2, m_tm = layers_eg[1][j]
                return (
                    _combined_transition_cost(
                        set(e_sh | e_w2),
                        set(e_w1),
                        set(e_w2),
                        e_tm,
                        e_asc,
                        set(m_sh | m_w2),
                        set(m_w1),
                        set(m_w2),
                        m_tm,
                        m_asc,
                    )
                    <= 10
                )
            return True

        path = trees.best_progression(scores_all, _fits_broad)
        # Apply chosen candidates to a copy and verify exact `_plan_campaign_weapon_sets` Act 6->Early <= 10.
        chosen_camp = [layers_camp[s][path.indices[s]] for s in range(6)]
        chosen_eg = [layers_eg[t][path.indices[6 + t]] for t in range(4)]

        def _verify_exact_a6_e(c_chain, e_item) -> bool:
            _, e_sh, e_w1, e_w2, e_tm = e_item
            e_alloc = sorted(e_sh | e_w2, key=int)
            ct = {s + 1: sorted(c_chain[s][1], key=int) for s in range(6)}
            try:
                cw1, cw2 = builder._plan_campaign_weapon_sets(
                    ct, e_alloc, sorted(e_w1, key=int), sorted(e_w2, key=int), tg
                )
            except (AssertionError, ValueError):
                return False
            cost = _combined_transition_cost(
                set(c_chain[5][1]),
                set(cw1.get(6, ())),
                set(cw2.get(6, ())),
                c_chain[5][2],
                a6_asc,
                set(e_alloc),
                set(e_w1),
                set(e_w2),
                e_tm,
                e_asc,
            )
            return cost <= 10

        if not _verify_exact_a6_e(chosen_camp, chosen_eg[0]):
            # Fallback: try top feasible (a6, early, mid) combinations that satisfy exact `_plan_campaign_weapon_sets`.
            best_valid = None
            for ei, e_item in enumerate(layers_eg[0]):
                if not _verify_exact_a6_e(chosen_camp, e_item):
                    continue
                for mi, m_item in enumerate(layers_eg[1]):
                    if not _fits_broad(7, ei, mi):
                        continue
                    sc_em = e_item[0] + m_item[0]
                    if best_valid is None or sc_em > best_valid[0]:
                        best_valid = (sc_em, ei, mi)
            if best_valid is not None:
                chosen_eg[0] = layers_eg[0][best_valid[1]]
                chosen_eg[1] = layers_eg[1][best_valid[2]]
            else:
                # Keep incumbent campaign + early + mid; still apply Late and Chase!
                chosen_camp = [
                    (0.0, frozenset(acts[f"act_{s}"]["alloc_nodes"]), dict(acts[f"act_{s}"]["travel_allocs"]))
                    for s in range(1, 7)
                ]
                chosen_eg[0] = (st_e["start_objective"], inc_e_sh, inc_e_w1, inc_e_w2, inc_e_tm)
                chosen_eg[1] = (st_m["start_objective"], inc_m_sh, inc_m_w1, inc_m_w2, inc_m_tm)

        broad_changes: list[dict] = []
        for s in range(1, 7):
            ak = f"act_{s}"
            old = set(acts[ak]["alloc_nodes"])
            new_set = set(chosen_camp[s - 1][1])
            if old != new_set:
                broad_changes.append({"stage": ak, "added": sorted(new_set - old), "removed": sorted(old - new_set)})
                acts[ak]["alloc_nodes"] = sorted(new_set, key=int)
                acts[ak]["travel_allocs"] = _complete_travel_map(new_set, acts[ak].get("travel_allocs"), tg.eff_nodes)
                _socks_ak = sorted(
                    (str(n) for n in new_set if tg.eff_nodes.get(str(n), {}).get("isJewelSocket")),
                    key=int,
                )
                acts[ak]["jewel_decision"] = {
                    "allocated_sockets": _socks_ak,
                    "jewel_count": len(_socks_ak),
                    "note": (
                        "Act 1 strictly 0 jewel sockets (roll_policy)."
                        if s == 1
                        else f"Evaluated real 1-mod StandardRareJewel (`build_campaign_jewels`) vs passives; allocated {len(_socks_ak)} socket(s)."
                    ),
                }
        for ti, tier in enumerate(TIERS):
            row = pack[tier]
            _, sh, w1, w2, tm = chosen_eg[ti]
            old_a = set(row["alloc_nodes"])
            old_w1 = set(row["weapon_set_1_nodes"])
            old_w2 = set(row["weapon_set_2_nodes"])
            new_a = set(sh | w2)
            if old_a != new_a or old_w1 != set(w1) or old_w2 != set(w2):
                broad_changes.append(
                    {
                        "stage": tier,
                        "added": sorted(new_a - old_a),
                        "removed": sorted(old_a - new_a),
                        "ws1_delta": len(w1) - len(old_w1),
                        "ws2_delta": len(w2) - len(old_w2),
                        "ws_size": len(w1),
                    }
                )
                row["alloc_nodes"] = sorted(new_a, key=int)
                row["weapon_set_1_nodes"] = sorted(w1, key=int)
                row["weapon_set_2_nodes"] = sorted(w2, key=int)
                row["travel_allocs"] = _complete_travel_map(new_a, tm, tg.eff_nodes)

        history.append(
            {
                "phase": "broad_automatic_search",
                "elapsed_seconds": round(time.perf_counter() - t0, 2),
                "max_ws_cap": max_ws,
                "max_hops": max_hops,
                "max_rounds": max_rounds,
                "total_new_endgame_simulations": sum(s["new_simulations"] for s in stage_stats if "tier" in s),
                "total_new_campaign_simulations": sum(s["new_simulations"] for s in stage_stats if "stage" in s),
                "stage_stats": stage_stats,
                "feasible_paths_dp": path.feasible_paths,
                "dp_score": path.score,
                "ws_sizes_final": {t: len(pack[t]["weapon_set_1_nodes"]) for t in TIERS},
                "changes": broad_changes,
                "fixed": (
                    "equipment, skills, ascendancy, anoint, Karui lesson, filled jewel sockets, "
                    f"and engine.py {max_ws}-pt WS cap"
                ),
                "limits": (
                    "Broad multi-node/WS/DP search over actual discrete-event simulator; "
                    "not a formal global optimality proof (no claims from raw log-ratio gaps)."
                ),
            }
        )

    # Final exhaustive 1-node shared progression recentering to a fixed point.
    cache: dict = {}
    if broad:
        for (st_i, nodes_t, tm_t), val in camp_cache.items():
            cache[(st_i, nodes_t, tm_t)] = val
        for ti, tier in enumerate(TIERS):
            tw1 = tuple(sorted(pack[tier]["weapon_set_1_nodes"], key=int))
            tw2 = tuple(sorted(pack[tier]["weapon_set_2_nodes"], key=int))
            for (t_k, nodes_t, w1_t, w2_t, tm_t), val in eg_cache.items():
                if t_k == tier and w1_t == tw1 and w2_t == tw2:
                    cache[(ti + 7, nodes_t, tm_t)] = val
    acts = pack["campaign_stages"]["acts"]
    labels = [*(f"act_{i}" for i in range(1, 7)), *TIERS]
    if verbose:
        print("  [1-node] starting exhaustive 1-node shared polish...", flush=True)
    polish_pass = 0
    while max_polish_passes is None or polish_pass < max_polish_passes:
        polish_pass += 1
        chosen, evidence = search_progression(
            pack,
            workers=workers,
            _cache=cache,
            recombinations=450 if broad and polish_pass == 1 else 0,
            reroute_start=broad and polish_pass == 1,
        )
        changes = []
        for key, nodes in zip(labels, chosen, strict=True):
            row = pack[key] if key in TIERS else acts[key]
            old = set(row["alloc_nodes"])
            if old != set(nodes):
                changes.append({"stage": key, "added": sorted(set(nodes) - old), "removed": sorted(old - set(nodes))})
                row["alloc_nodes"] = nodes
        history.append(dict(evidence, changes=changes))
        if verbose:
            print(
                f"  [1-node] score={evidence['score']:.5f} new_sims={evidence['new_simulations']} "
                f"changes={len(changes)}",
                flush=True,
            )
        if not changes:
            break
    return history


def _campaign_loadout_job(job):
    stage, row, weapon, profile, lesson = job
    ids = row["alloc_nodes"]
    mapping = row.get("mapping_search", {})
    clear = sorted((set(ids) - set(mapping.get("ws2", ()))) | set(mapping.get("ws1", ())), key=int)
    seed = campaign_opt._strip_campaign_combo_finisher(
        stage, row["skill_setup"], int(campaign_opt.CAMPAIGN_STAGE_SPECS[stage]["max_support_tier"])
    )
    skill, ev, links = campaign_opt._optimize_act_skill_links(
        stage,
        seed,
        ids,
        weapon,
        profile,
        row["asc_nodes"],
        travel_map_override=row["travel_allocs"],
        clear_nodes=clear,
        jewel_loadout=builder.build_campaign_jewels(stage, ids),
        karui_lesson=lesson,
    )
    if not ev["legal"]:
        return None
    return weapon, profile, skill, ev, links


def refine_campaign_loadouts(pack: dict, *, workers: int = 4) -> None:
    """Retune links for every weapon and jewellery pair on both settled weapon sets."""
    acts = pack["campaign_stages"]["acts"]
    camp_lesson = builder.v4.resolve_campaign_choices(pack.get("early") or pack["chase"])
    jobs = [
        (i, acts[f"act_{i}"], weapon, profile, camp_lesson)
        for i, spec in campaign_opt.CAMPAIGN_STAGE_SPECS.items()
        for weapon in spec["weapon_candidates"]
        for profile in campaign_opt.campaign_gear_variants(i)
    ]
    with _make_executor(workers) if workers > 1 else nullcontext() as executor:
        results = list(executor.map(_campaign_loadout_job, jobs) if executor else map(_campaign_loadout_job, jobs))

    def rank(candidate):
        ev = candidate[3]
        stress = ev["boss_timeline_120s_stress"]
        return ev["objective"], stress["min_life"], -stress["life_flask_uses_spent"], stress["min_mana"]

    for stage in range(1, 7):
        row = acts[f"act_{stage}"]
        trials = [res for job, res in zip(jobs, results) if job[0] == stage]
        passed = [res for res in trials if res]
        weapon, profile, skill, ev, links = max(passed, key=rank)
        if ev["objective"] + 1e-8 < row["metrics"]["objective"]:
            raise ValueError(f"Act {stage} failed to reproduce the incumbent loadout")
        items = campaign_opt.build_campaign_gear_set(stage, weapon, profile)
        row.update(
            weapon_base=weapon,
            gear_profile=profile,
            skill_setup=skill,
            gear_summary=campaign_opt.campaign_items_to_summary(items),
            metrics={k: v for k, v in ev.items() if k != "travel_map"},
            evaluated_independent_link_upgrades=links,
            loadout_search={
                "pairs": len(trials),
                "qualified": len(passed),
                "link_search": "single-slot substitutions and free sockets on both weapon sets",
                "objective": ev["objective"],
                "weapon": weapon,
                "gear": profile,
            },
        )


def _preserves_fc_gate(tier: str, base_row: dict, cand_result: dict) -> bool:
    """Prevent post-selection polish (anoints, swords, weapon sets, jewels) from breaking Late/Chase fun_comfort floors."""
    if tier not in ("late", "chase"):
        return True
    se = base_row.get("search_evidence") or {}
    rm = se.get("damage_optimum_ref")
    if not isinstance(rm, dict):
        return True
    cand_with_se = dict(cand_result, search_evidence=se)
    if not optimizer._passes_fc_polish_gate(tier, cand_with_se):
        return False
    thr = float(rm.get("threshold_frac", optimizer.fc.MIN_DAMAGE_FLOOR_FRAC))
    opt_clr = float(rm["opt_clear"])
    opt_exp_clr = float(rm.get("opt_expedition_clear") or opt_clr)
    ref_obj = optimizer.fc.DamageOptimumRef(
        stage=tier,
        boss_dps=float(rm["opt_boss_min"]),
        clear_dps=opt_clr,
        expedition_clear_dps=opt_exp_clr,
        boss_metric=str(rm.get("boss_metric", "min_std_exp_eff_dps_32m")),
        clear_metric=str(rm.get("clear_metric", "clear_dps")),
        expedition_clear_metric=str(rm.get("expedition_clear_metric", "expedition_clear_dps")),
        threshold_frac=thr,
    )
    base_bd = optimizer.fc.compute_fun_comfort_score(optimizer.extract_maa_fun_comfort_metrics(base_row, tier), ref_obj)
    cand_bd = optimizer.fc.compute_fun_comfort_score(
        optimizer.extract_maa_fun_comfort_metrics(cand_result, tier), ref_obj
    )
    # Keep >= 0.755 floor margin when base already had it (or never slip below base ratio) and never lose fun score.
    clr_floor = min(0.755, float(base_bd["clear_ratio"]))
    exp_clr_floor = min(0.755, float(base_bd["expedition_clear_ratio"]))
    boss_floor = min(0.755, float(base_bd["boss_ratio"]))
    return bool(
        cand_bd["passes_floor"] >= 0.5
        and cand_bd["passes_fun_gate"] >= 0.5
        and float(cand_bd["clear_ratio"]) >= clr_floor - 1e-6
        and float(cand_bd["expedition_clear_ratio"]) >= exp_clr_floor - 1e-6
        and float(cand_bd["boss_ratio"]) >= boss_floor - 1e-6
        and float(cand_bd["total"]) >= float(base_bd["total"]) - 1e-6
    )


def refine_anoints(pack: dict, *, workers: int = 4) -> None:
    """Compete affordable anoints on the final gear, including both weapon branches."""
    geom = optimizer.je.get_default_geometry()
    _strip_keys = {
        "search_evidence",
        "offense",
        "bossing",
        "clearing",
        "defenses",
        "combat_defenses",
        "duelist_mechanics",
        "conditional_uptimes",
        "gear_summary",
        "jewel_family_best_scores",
    }
    tier_names: dict[str, list[str]] = {}
    all_jobs: list[tuple[str, dict]] = []
    tier_slices: dict[str, tuple[int, int]] = {}
    for tier in TIERS:
        row = pack[tier]
        cap = optimizer.MAA_ANOINT_BUDGET_DIV[tier]
        if cap == 0 or (
            tier == "early"
            and not row.get("alloc_nodes")
            and "whole_build_cost_ledger" not in (row.get("search_evidence") or {})
        ):
            row.setdefault("search_evidence", {})["final_anoints"] = {
                "checked": 0,
                "passed_simulation": 0,
                "selected": row.get("anoint_name") or "",
                "skipped": True,
                "reason": "anoint budget is 0",
            }
            continue
        taken = set(row["alloc_nodes"]) | set(row["weapon_set_1_nodes"]) | set(row.get("disconnected_nodes", ()))
        excluded = _excluded_notable_names(row)
        ledger = row["search_evidence"]["whole_build_cost_ledger"]
        if ledger["known_subtotal_cap_div"] is not None:
            headroom = ledger["known_subtotal_cap_div"] - ledger["combined_known_subtotal_div"]
            cap = min(
                cap if cap is not None else math.inf, headroom + ledger["verified_snapshot_breakdown"]["anoint_div"]
            )
        names = [row["anoint_name"]]
        for nid, node in geom.anointable_notables.items():
            # The exported amulet identifies the notable by name.
            try:
                optimizer.v4.resolve_anointable_notable_nid_safe(geom, node["name"])
            except (ValueError, KeyError):
                continue
            nm_clean = str(node["name"]).strip()
            if nid in taken or nm_clean in excluded or node["name"] in excluded:
                continue
            price = optimizer._verified_anoint_price_div(nid)[0]
            if cap is None or (price is not None and price <= cap + 1e-9):
                names.append(nm_clean)
        slim_row = {k: v for k, v in row.items() if k not in _strip_keys}
        slim_row["search_evidence"] = {}
        start = len(all_jobs)
        all_jobs.extend((tier, {**slim_row, "anoint_name": name}) for name in names)
        tier_names[tier] = names
        tier_slices[tier] = (start, len(all_jobs))

    with _make_executor(workers) if workers > 1 and all_jobs else nullcontext() as executor:
        screen_scores = (
            list(executor.map(_score_endgame_job_screen, all_jobs, chunksize=8))
            if executor
            else list(map(_score_endgame_job_screen, all_jobs))
        )
        # Re-evaluate top 24 screened anoints per tier (+ baseline) with full exact impale states
        # so screening never alters the exact final anoint ordering.
        exact_jobs: list[tuple[str, dict]] = []
        exact_meta: dict[str, tuple[list[str], int, int, int]] = {}
        for tier, names in tier_names.items():
            lo, hi = tier_slices[tier]
            t_scores = screen_scores[lo:hi]
            valid_idx = [i for i, sc in enumerate(t_scores) if sc is not None]
            keep_idx = sorted({0, *sorted(valid_idx, key=lambda i: (-float(t_scores[i]), names[i]))[:24]})
            e_lo = len(exact_jobs)
            for i in keep_idx:
                exact_jobs.append(all_jobs[lo + i])
            exact_meta[tier] = ([names[i] for i in keep_idx], e_lo, len(exact_jobs), len(valid_idx))
        exact_scores = (
            list(executor.map(_score_endgame_job, exact_jobs, chunksize=2))
            if executor and exact_jobs
            else list(map(_score_endgame_job, exact_jobs))
        )

    for tier, names in tier_names.items():
        row = pack[tier]
        short_names, e_lo, e_hi, n_valid_screen = exact_meta[tier]
        scores = exact_scores[e_lo:e_hi]
        base_legal = bool(scores and short_names and short_names[0] == names[0] and scores[0] is not None)
        valid = [(score, name) for score, name in zip(scores, short_names, strict=True) if score is not None]
        for score, name in sorted(valid, key=lambda pair: (-pair[0], pair[1])):
            if base_legal and name == names[0]:
                break
            trial = dict(row, anoint_name=name)
            result, _, items, jwls, disc = optimizer._replay_tier(tier, trial)
            ws1_ok = True
            if row.get("weapon_set_1_nodes"):
                asc_l = row.get("asc_nodes") or ()
                _aid_a, _, _ = builder._resolve_duelist_asc_meta(asc_l, row)
                w_red_a = 0.0 if _aid_a == "Duelist2" else (50.0 if ("1718" in asc_l) else 20.0)
                agg_a = builder.v3items.aggregate_v3_loadout(
                    [it for it in items if not it.slot.startswith("Jewel")] if jwls is not None else items,
                    weapon_attr_red_pct=w_red_a,
                    giants_blood=bool(row.get("giants_blood", False)),
                )
                gg_a = agg_a["global"]
                ws1_full_a = sorted(
                    (set(row["alloc_nodes"]) - set(row["weapon_set_2_nodes"])) | set(row["weapon_set_1_nodes"]),
                    key=int,
                )
                tmap_a = builder.complete_stage_travel_map(
                    set(row["alloc_nodes"]) | set(row["weapon_set_1_nodes"]),
                    dict(result.get("travel_allocs") or {}),
                    ws1_nodes=set(row["weapon_set_1_nodes"]),
                )
                _, s1_a, d1_a, i1_a = builder.eval_stage_attrs(
                    ws1_full_a,
                    tmap_a,
                    float(gg_a.get("str", 0.0)),
                    float(gg_a.get("dex", 0.0)),
                    float(gg_a.get("int", 0.0)),
                    jewel_loadout=jwls,
                    disconnected_nodes=disc or None,
                    amulet_anoint=name,
                )
                at_a = result["attributes"]
                ws1_ok = (
                    s1_a >= max(int(agg_a["req_str"]), int(at_a["req_str"]))
                    and d1_a >= max(int(agg_a["req_dex"]), int(at_a["req_dex"]))
                    and i1_a >= max(int(agg_a["req_int"]), int(at_a["req_int"]))
                )
            if not ws1_ok:
                continue
            audit = optimizer.build_maa_whole_build_cost_ledger(
                tier,
                dict(trial, jewel_summary=result["jewel_summary"], attributes=result["attributes"]),
                items,
                row["gear_spec"].get("special_variants", ()),
                anoint_name=name,
            )
            fc_ok = (
                _preserves_fc_gate(tier, row, result)
                if base_legal
                else optimizer._passes_fc_polish_gate(
                    tier, dict(result, search_evidence=row.get("search_evidence") or {})
                )
            )
            if audit["within_known_budget_gate"] and fc_ok:
                row["anoint_name"] = name
                break
        row["search_evidence"]["final_anoints"] = {
            "checked": len(names),
            "passed_simulation": n_valid_screen,
            "selected": row["anoint_name"],
        }


def _weapon_swaps(row, tg):
    """Check each single weapon-specific replacement with shared nodes and travel fixed."""
    root = builder.DUELIST_ROOT
    w1, w2 = (set(row[f"weapon_set_{k}_nodes"]) for k in (1, 2))
    shared = set(row["alloc_nodes"]) - w2
    locked = shared | w1 | w2 | set(row.get("disconnected_nodes", ()))
    excluded = _excluded_notable_names(row)
    has_bm = (row.get("gear_spec") or {}).get("sustain_mode") != "mana"
    for group, current in enumerate((w1, w2), 1):
        frontier = set().union(*(tg.adj[i] for i in shared | current | {root})) - locked
        for add in sorted(frontier, key=int):
            if optimizer._is_attr_node(add, tg.eff_nodes) or not _allowed_target_node(
                add,
                root,
                tg.eff_nodes,
                builder.RAW_NODES,
                forbidden=locked,
                allow_keystones=True,
                allow_empty_sockets=False,
                excluded_names=excluded,
            ):
                continue
            for drop in sorted(current - _filled_sockets(row), key=int):
                if optimizer._is_attr_node(drop, tg.eff_nodes):
                    continue
                replacement = current - {drop} | {add}
                x, y = (replacement, w2) if group == 1 else (w1, replacement)
                if not _is_valid_endgame_split(shared, x, y, root, tg.adj, builder.RAW_NODES, has_blood_magic=has_bm):
                    continue
                yield (
                    group,
                    drop,
                    add,
                    dict(
                        row,
                        alloc_nodes=sorted(shared | y, key=int),
                        weapon_set_1_nodes=sorted(x, key=int),
                        weapon_set_2_nodes=sorted(y, key=int),
                    ),
                )


def _weapon_branch_swaps(row, tg, *, width=32, depth=6):
    """Exchange several weapon branches at once, preserving the shared tree and travel map."""
    root = builder.DUELIST_ROOT
    w1, w2 = (set(row[f"weapon_set_{k}_nodes"]) for k in (1, 2))
    shared = set(row["alloc_nodes"]) - w2
    occupied = shared | w1 | w2 | set(row.get("disconnected_nodes", ()))
    blocked = _excluded_notable_names(row)
    has_bm = (row.get("gear_spec") or {}).get("sustain_mode") != "mana"
    adj = tg.adj
    for group, current in enumerate((w1, w2), 1):
        source = shared | current | {root}
        movable = current - _filled_sockets(row)
        movable = {i for i in movable if not optimizer._is_attr_node(i, tg.eff_nodes)}
        pool = set()
        for _ in range(2):
            layer = set().union(*(adj[i] for i in source | pool)) - occupied - pool
            pool.update(
                i
                for i in layer
                if not optimizer._is_attr_node(i, tg.eff_nodes)
                and _allowed_target_node(
                    i,
                    root,
                    tg.eff_nodes,
                    builder.RAW_NODES,
                    forbidden=occupied,
                    allow_keystones=True,
                    allow_empty_sockets=False,
                    excluded_names=blocked,
                )
            )
        weights = _node_weights_for_mode(pool | movable, tg.eff_nodes, mode=f"ws{group}", has_bm=has_bm)

        def rank(ids, weights=weights):
            order = sorted(ids, key=int)
            return sum(weights[i] for i in order), order

        cuts = adds = [frozenset()]
        for size in range(1, min(depth, len(movable)) + 1):
            # Allow several separate cuts and additions. The best individual
            # exchange can lose damage when speed changes the rotation timing.
            cuts = heapq.nsmallest(
                width,
                {cut | {i} for cut in cuts for i in movable - cut if len(set(adj[i]) & (source - cut)) == 1},
                key=rank,
            )
            adds = heapq.nlargest(
                width * 2, {add | {i} for add in adds for i in pool - add if set(adj[i]) & (source | add)}, key=rank
            )
            if not cuts or not adds:
                break
            if size == 1:
                continue
            # Cross the cheapest cut and the strongest addition with the
            # opposite shortlist so neither side crowds out the other.
            for cut, add in chain(product(cuts[:1], adds), product(cuts[1:], adds[:1])):
                swap = current - cut | add
                x, y = (swap, w2) if group == 1 else (w1, swap)
                if not _is_valid_endgame_split(shared, x, y, root, adj, builder.RAW_NODES, has_blood_magic=has_bm):
                    continue
                yield (
                    group,
                    sorted(cut, key=int),
                    sorted(add, key=int),
                    dict(
                        row,
                        alloc_nodes=sorted(shared | y, key=int),
                        weapon_set_1_nodes=sorted(x, key=int),
                        weapon_set_2_nodes=sorted(y, key=int),
                    ),
                )


def _weapon_metrics(job):
    tier, row = job
    return optimizer._eval_endgame_passive_candidate(row, tier=tier)


def _weapon_metrics_screen(job):
    tier, row = job
    return optimizer._eval_endgame_passive_candidate(row, tier=tier, impale_max_states=24)


def _mapping_ehp_qualified(tier: str, estimate: float) -> bool:
    # WS1 is inferred by a life ratio from WS2. On the Late finalists it
    # overestimated live PoB by 165–168 EHP. Keep a 200 EHP search margin.
    floor = optimizer.MAA_POB_EHP_FLOORS.get(tier)
    return floor is None or estimate >= floor + 200.0


def _physical_swords(tier: str, spec: dict):
    """Cross all modeled physical crafts with bases and allowed rune pairs."""
    yield spec
    runes = ["iron_iron"]
    if tier != "early":
        runes.extend(("fenumus_iron", "saqawal_iron"))
    if tier in ("late", "chase"):
        runes.append("jiquani_iron")
    crafts = optimizer.v4s.physical_sword_crafts(tier)
    for base, craft, pair in product(optimizer._MAA_SWORD_BASE_POOL, crafts, runes):
        trial = dict(spec, sword_base=base, sword_suffixes=craft, weapon_runes=pair)
        if trial != spec:
            yield trial


def _choose_sword(row: dict, tier: str, options: list[dict], scores: list) -> bool:
    ref = scores[0]
    if not ref or not ref["legal"]:
        try:
            _dbg_res = optimizer._replay_tier(tier, dict(row, gear_spec=options[0]))[0]
            _dbg_msg = (
                f"gates={optimizer._tier_gate_failure_reason(_dbg_res, tier)} "
                f"sustain=({_dbg_res['bossing']['sustain_ok']},{_dbg_res['clearing']['clear_sustain_ok']}) "
                f"attrs={_dbg_res.get('attributes')} spirit={_dbg_res.get('spirit')} "
                f"slots={_dbg_res.get('skill_gem_slots')}"
            )
        except (AssertionError, ValueError, KeyError, RuntimeError) as _dbg_exc:
            _dbg_msg = f"replay_exc={_dbg_exc!r}"
        raise ValueError(f"{tier} failed physical sword baseline replay (ref={ref}, {_dbg_msg})")
    eligible = [
        i for i, m in enumerate(scores) if m and m["legal"] and _mapping_ehp_qualified(tier, m["mapping_ehp_est"])
    ]
    selected = 0
    for i in sorted(eligible, key=lambda i: -scores[i]["objective"]):
        if scores[i]["objective"] <= ref["objective"] + 1e-9:
            break
        trial = dict(row, gear_spec=options[i])
        result, _, items, *_ = optimizer._replay_tier(tier, trial)
        ledger = optimizer.build_maa_whole_build_cost_ledger(
            tier,
            dict(trial, jewel_summary=result["jewel_summary"], attributes=result["attributes"]),
            items,
            options[i].get("special_variants", ()),
            anoint_name=row["anoint_name"],
        )
        if ledger["within_known_budget_gate"] and _preserves_fc_gate(tier, row, result):
            row["gear_spec"] = options[i]
            row["search_evidence"]["whole_build_cost_ledger"] = ledger
            selected = i
            break
    row["search_evidence"]["physical_sword_search"] = {
        "checked": len(options),
        "passed_simulation": len(eligible),
        "before": ref,
        "after": scores[selected],
        "selected": {key: options[selected][key] for key in ("sword_base", "sword_suffixes", "weapon_runes")},
        "fixed": "Tree, weapon sets, other equipment, skills, ascendancy and travel attributes.",
    }
    return bool(selected)


def refine_physical_swords(pack: dict, *, workers: int = 4, tiers: Iterable[str] = TIERS) -> bool:
    """Use the final links, sustain model and weapon sets to choose the weapon."""
    changed = False
    with _make_executor(workers) if workers > 1 else nullcontext() as executor:
        for tier in tiers:
            row = pack[tier]
            all_options = list(_physical_swords(tier, row["gear_spec"]))
            if len(all_options) > 256:
                # Stage A: screen every (sword_base, weapon_runes) pair on the incumbent craft to prune dominated bases.
                cur_spec = row["gear_spec"]
                cur_craft = cur_spec["sword_suffixes"]
                base_rune_opts = [opt_s for opt_s in all_options if opt_s["sword_suffixes"] == cur_craft]
                br_jobs = [(tier, dict(row, gear_spec=spec, search_evidence={})) for spec in base_rune_opts]
                br_scores = list(
                    executor.map(_weapon_metrics_screen, br_jobs, chunksize=1)
                    if executor
                    else map(_weapon_metrics_screen, br_jobs)
                )
                base_best: dict[str, float] = {}
                rune_best: dict[str, float] = {}
                for opt_s, m in zip(base_rune_opts, br_scores, strict=True):
                    if m and m["legal"] and _mapping_ehp_qualified(tier, m["mapping_ehp_est"]):
                        sc = max(float(m["objective"]), float(m["clear_dps"]) * 1e-6)
                        b_k, r_k = opt_s["sword_base"], opt_s["weapon_runes"]
                        if sc > base_best.get(b_k, -math.inf):
                            base_best[b_k] = sc
                        if sc > rune_best.get(r_k, -math.inf):
                            rune_best[r_k] = sc
                top_bases = {cur_spec["sword_base"]} | set(sorted(base_best, key=lambda k: -base_best[k])[:4])
                top_runes = {cur_spec["weapon_runes"]} | set(sorted(rune_best, key=lambda k: -rune_best[k])[:3])
                options = [
                    all_options[0],
                    *(
                        opt_s
                        for opt_s in all_options[1:]
                        if opt_s["sword_base"] in top_bases and opt_s["weapon_runes"] in top_runes
                    ),
                ]
            else:
                options = all_options
            jobs = [(tier, dict(row, gear_spec=spec, search_evidence={})) for spec in options]
            if len(jobs) > 96:
                chunk = max(1, len(jobs) // max(1, workers * 4))
                screen_scores = list(
                    executor.map(_weapon_metrics_screen, jobs, chunksize=chunk)
                    if executor
                    else map(_weapon_metrics_screen, jobs)
                )
                elig = [
                    i
                    for i, m in enumerate(screen_scores)
                    if m and m["legal"] and _mapping_ehp_qualified(tier, m["mapping_ehp_est"])
                ]
                keep_idx = {0}
                keep_idx.update(sorted(elig, key=lambda i: -screen_scores[i]["objective"])[:32])
                if tier in ("late", "chase"):
                    keep_idx.update(sorted(elig, key=lambda i: -screen_scores[i]["clear_dps"])[:16])
                short_idx = sorted(keep_idx)
                short_opts = [options[i] for i in short_idx]
                short_jobs = [jobs[i] for i in short_idx]
                exact_scores = list(
                    executor.map(_weapon_metrics, short_jobs, chunksize=1)
                    if executor
                    else map(_weapon_metrics, short_jobs)
                )
                changed |= _choose_sword(row, tier, short_opts, exact_scores)
                row["search_evidence"]["physical_sword_search"]["checked"] = len(all_options)
                row["search_evidence"]["physical_sword_search"]["passed_simulation"] = len(elig)
            else:
                scores = list(executor.map(_weapon_metrics, jobs) if executor else map(_weapon_metrics, jobs))
                changed |= _choose_sword(row, tier, options, scores)
    return changed


def refine_weapon_sets(pack: dict, *, workers: int = 4) -> list[dict]:
    """Reopen both weapon branches after campaign, anointment and link changes."""
    root = builder.DUELIST_ROOT
    tg = builder.TreeGraph("Duelist", ascendancy_id="Duelist1", asc_nodes=builder.ASC_STAGES[8], roots=[root])

    def state(row):
        mapping = row.get("mapping_search", {})
        return (
            set(row["alloc_nodes"]),
            set(row.get("weapon_set_1_nodes", mapping.get("ws1", ()))),
            set(row.get("weapon_set_2_nodes", mapping.get("ws2", ()))),
            row["travel_allocs"],
            set(row["asc_nodes"]),
        )

    prev = state(pack["campaign_stages"]["acts"]["act_6"])
    evidence = []
    with _make_executor(workers) if workers > 1 else nullcontext() as executor:
        for tier in TIERS:
            # Every pass compares transition costs to the actual preceding
            # tier. A swap can unlock a different profitable exchange.
            for _ in range(6):
                row = pack[tier]
                trials = [(0, None, None, row)]
                for option in chain(_weapon_swaps(row, tg), _weapon_branch_swaps(row, tg)):
                    nodes = state(option[-1])
                    if tier in ("early", "mid") and _combined_transition_cost(*prev, *nodes) > 10:
                        continue
                    if tier == "early" and _combined_transition_cost(*nodes, *state(pack["mid"])) > 10:
                        continue
                    trials.append(option)
                jobs = [(tier, dict(candidate, search_evidence={})) for *_, candidate in trials]
                results = list(
                    executor.map(_weapon_metrics, jobs, chunksize=1) if executor else map(_weapon_metrics, jobs)
                )
                ref = results[0]
                if not ref or not ref["legal"]:
                    raise ValueError(f"{tier} failed weapon-set baseline replay")
                # Avoid trading away attack damage for a small increase in the movement proxy.
                valid = [
                    i
                    for i, ev in enumerate(results)
                    if ev
                    and ev["legal"]
                    and _mapping_ehp_qualified(tier, ev["mapping_ehp_est"])
                    and ev["boss_dps"] >= ref["boss_dps"]
                    and ev["clear_dps"] >= ref["clear_dps"]
                ]
                best = max([0, *valid], key=lambda i: results[i]["objective"])
                group, drop, add, winner = trials[best]
                pack[tier] = winner
                evidence.append(
                    {
                        "tier": tier,
                        "checked": len(jobs),
                        "eligible": len(valid),
                        "weapon_set": group,
                        "removed": drop,
                        "added": add,
                        "before": ref,
                        "after": results[best],
                    }
                )
                if not best:
                    break
            prev = state(pack[tier])
    return evidence


def apply_shared_upgrade(pack: dict, routes: list[list[str]]) -> bool:
    """Only accept the complete endgame path if the mapping safety margin survives."""
    if any(set(routes[i - 1]) != set(pack["campaign_stages"]["acts"][f"act_{i}"]["alloc_nodes"]) for i in range(1, 7)):
        raise ValueError("Expected a fixed campaign for the endgame weapon check")
    changes = {}
    for tier, nodes in zip(TIERS, routes[6:], strict=True):
        row = pack[tier]
        if set(nodes) == set(row["alloc_nodes"]):
            continue
        result = _weapon_metrics((tier, dict(row, alloc_nodes=nodes)))
        if not result or not result["legal"] or not _mapping_ehp_qualified(tier, result["mapping_ehp_est"]):
            return False
        changes[tier] = nodes
    for tier, nodes in changes.items():
        pack[tier]["alloc_nodes"] = nodes
    return bool(changes)


def retune_campaign_progression(
    pack: dict,
    *,
    workers: int = 4,
    max_outer: int = 5,
    max_inner: int = 5,
    recombinations: int = 950,
) -> tuple[dict, list[dict]]:
    """Alternate equipment and route searches, preserving the endgame and transition limits."""
    acts = pack["campaign_stages"]["acts"]
    history = []
    synced = replay_progression(pack)
    for _ in range(max_outer):
        refine_campaign_loadouts(pack, workers=workers)
        cache = {}
        for _ in range(max_inner):
            chosen, ev = search_progression(
                pack,
                workers=workers,
                active_stages=tuple(range(1, 7)),
                reroute_start=not history,
                recombinations=recombinations if not history else 0,
                _cache=cache,
            )
            changes = []
            for stage, ids in enumerate(chosen[:6], 1):
                row = acts[f"act_{stage}"]
                before, after = set(row["alloc_nodes"]), set(ids)
                if before != after:
                    changes.append({"stage": stage, "removed": sorted(before - after), "added": sorted(after - before)})
                    row["alloc_nodes"] = ids
            history.append(dict(ev, changes=changes))
            if not changes:
                break
        synced = replay_progression(pack)
        if all(row["metrics"]["objective"] == row["loadout_search"]["objective"] for row in acts.values()):
            break
    return synced, history


def replay_progression(pack: dict) -> dict:
    """Replan travel after exchanges and record the actual exported winners."""
    eff_cc = builder.v4.resolve_campaign_choices(pack.get("early") or pack["chase"])
    synced = builder.sync_endgame_with_monotonic_travel(
        *(pack[t] for t in TIERS),
        campaign_result=pack["campaign_stages"],
        karui_lesson=eff_cc.karui_lesson,
        campaign_choices=eff_cc,
        chase_use_atalui=bool(pack["chase"].get("chase_use_atalui")),
    )
    for tier, key in zip(TIERS, "EMLC"):
        row = synced[key]
        refine_mark(tier, row)
        result = optimizer._eval_endgame_passive_candidate(row, tier=tier)
        if not result or not result["legal"]:
            raise ValueError(f"{tier} failed final Sword replay after travel planning")
        evidence = row["search_evidence"]
        stats = evidence.get("recursive_tree_search")
        if isinstance(stats, dict):
            stats.setdefault("before_progression", stats["final_metrics"])
            stats["final_metrics"] = result
        if "low_button_playstyle_comparison" in evidence:
            evidence["low_button_playstyle_comparison"] = optimizer._final_playstyle_comparison(row, tier)
    return synced


def refine_mark(tier: str, row: dict) -> None:
    """Recheck Mark consumption after the tree changes crit chance and attack speed."""
    skill = "Sniper's Mark"
    links = row["searched_supports"].get(skill, ())
    if not links or (
        row.get("map_charge_route") != "smark_rd" and row["manual_actions"]["mapping"]["map_charge_route"] != "smark_rd"
    ):
        return
    # Eternal_Mark.txt:48-67 and Snipers_Mark.txt:321-327. Test both charge
    # routes, since a successful Dash can hide the delayed Mark consumption.
    alternate = [s for s in links if s != "Eternal Mark"] if "Eternal Mark" in links else [*links, "Eternal Mark"]
    stage = TIERS.index(tier) + 7
    if not alternate or len(alternate) > (4 if stage == 7 else 5):
        return
    trial = dict(row, searched_supports={**row["searched_supports"], skill: alternate}, smark_supports=alternate)
    try:
        candidate, bp, items, *_ = optimizer._replay_tier(tier, trial)
        if optimizer._maa_loadout_objective(candidate) <= optimizer._maa_loadout_objective(row):
            return
        summary = optimizer._compact_eval_summary(candidate, tier, label="mark")
        optimizer._price_probe(summary, candidate, bp, tier, items, row)
        if not summary["legal"] or not candidate["clearing"]["clear_sustain_ok"]:
            return
        attrs = candidate["attributes"]
        builder.assert_stage_legal(
            stage,
            builder.stage_skill_bar(stage, candidate),
            candidate["char_lv"],
            attrs["str"],
            attrs["dex"],
            attrs["int"],
            5,
            candidate["spirit"]["total"],
        )
        packs = []
        for rec in (row, trial):
            actions = rec["manual_actions"]
            flags = dict(actions["rotation_flags"], map_charge_route="smark")
            control = dict(rec, manual_actions=dict(actions, rotation_flags=flags))
            result = optimizer._replay_tier(tier, control)[0]
            if not result["clearing"]["clear_sustain_ok"] or not result["bossing"]["sustain_ok"]:
                return
            packs.append(result["clearing"]["map_scenarios"]["multi_pack_chain"])
    except (ValueError, AssertionError):
        return
    if all(packs[1][k] < packs[0][k] for k in ("effective_dps", "enhanced_spin_uptime_frac")):
        return
    row.update(candidate)
    row["smark_supports"] = alternate
    row["search_evidence"]["exported_utility_links"][skill] = alternate


def retime_campaign(pack: dict, *, workers: int = 4, both_sets: bool = False) -> list[dict]:
    """Reorder entire branches before the final weapon and travel replanning pass."""
    acts = pack["campaign_stages"]["acts"]
    root = builder.DUELIST_ROOT
    tg = builder.TreeGraph("Duelist", ascendancy_id="Duelist1", asc_nodes=builder.ASC_STAGES[8], roots=[root])
    travel = acts["act_6"]["travel_allocs"]
    lesson = builder.v4.resolve_campaign_choices(pack.get("early") or pack["chase"])

    original = [acts[f"act_{i}"]["alloc_nodes"] for i in range(1, 7)]

    def plan(route):
        rows = {i: dict(acts[f"act_{i}"], alloc_nodes=ids) for i, ids in enumerate(route, 1)}
        early = pack["early"]
        by_act = dict(enumerate(route, 1))
        w1, w2 = builder._plan_campaign_weapon_sets(
            by_act, early["alloc_nodes"], early["weapon_set_1_nodes"], early["weapon_set_2_nodes"], tg
        )
        maps = {i: {n: travel[n] for n in ids if n in travel} for i, ids in by_act.items()}
        builder.optimize_campaign_mapping(by_act, rows, early, tg, w1, w2, maps, lesson)
        return rows, by_act, w1, w2, maps

    fixed = {n for n in original[-1] if tg.eff_nodes[n].get("isJewelSocket")}
    if both_sets:
        # Lock only the timing of the existing weapon branches during this
        # pass. Rank shared allocations with the actual mapping tree as well
        # as the boss tree. Replan both branches before accepting a change.
        _, _, mapping, boss, _ = plan(original)
        fixed.update(n for ids in boss.values() for n in ids)

    with _make_executor(workers) if workers > 1 else nullcontext() as executor:

        def evaluate(stage, choices):
            row = acts[f"act_{stage}"]
            if both_sets:
                ws1, ws2 = set(mapping.get(stage, ())), set(boss.get(stage, ()))
                eligible = [
                    _is_valid_endgame_split(
                        set(ids) - ws2, ws1, ws2, root, tg.adj, builder.RAW_NODES, has_blood_magic=False
                    )
                    for ids in choices
                ]
                jobs = [
                    (
                        stage,
                        dict(row, _ws1=ws1, _ws2=ws2, travel_allocs={n: travel[n] for n in ids if n in travel}),
                        ids,
                        lesson,
                    )
                    for ids, valid in zip(choices, eligible, strict=True)
                    if valid
                ]
                values = executor.map(_score, jobs, chunksize=4) if executor else map(_score, jobs)
                return [next(values) if valid else None for valid in eligible]
            jobs = [(stage, row, ids, {n: travel[n] for n in ids if n in travel}, lesson) for ids in choices]
            return executor.map(_score_campaign_job, jobs, chunksize=4) if executor else map(_score_campaign_job, jobs)

        chosen, history = trees.retime_campaign(
            root,
            tg.adj,
            original,
            fixed,
            lambda nodes: (
                optimizer.audit_attribute_node_hygiene(nodes, tg.adj, builder.RAW_NODES, root=root).is_clean
                and tg.satisfies_unlock_constraints(nodes)
            ),
            evaluate,
        )

    def replay(route):
        rows, by_act, w1, w2, maps = plan(route)
        scores = []
        for i, row in rows.items():
            row.update(_ws1=w1.get(i, []), _ws2=w2.get(i, []), travel_allocs=maps[i])
            result = _score((i, row, by_act[i], lesson))
            if result is None:
                return None
            scores.append(result)
        return scores

    before = replay(original)
    trial = replay(chosen)
    use_trial = trial is not None and (before is None or sum(trial) > sum(before))
    history[-1]["weapon_set_replay"] = {"before": before, "trial": trial, "accepted": use_trial}
    if use_trial:
        for i, ids in enumerate(chosen, 1):
            acts[f"act_{i}"]["alloc_nodes"] = ids
            acts[f"act_{i}"]["travel_allocs"] = {n: travel[n] for n in ids if n in travel}
    return history


def refine_jewels(pack: dict, *, workers: int = 4) -> None:
    """Reopen rare affix combinations and notable sets on the final weapon branches."""
    from sebbuild_poe2.core import stage_export

    je = optimizer.je
    geom = je.get_default_geometry()
    with _make_executor(workers) if workers > 1 else nullcontext() as executor:
        for tier in TIERS:
            row = pack[tier]
            evidence = row["search_evidence"]
            history = []
            for index, raw in enumerate(row["jewel_summary"]["jewels"]):
                old = stage_export.deserialize_jewel(raw)
                if not isinstance(old, (je.StandardRareJewel, je.MegalomaniacJewel)):
                    continue
                ledger = evidence["whole_build_cost_ledger"]
                cap = ledger["known_subtotal_cap_div"]
                room = math.inf if cap is None else cap - ledger["combined_known_subtotal_div"]
                ceiling = room + row["jewel_summary"]["per_jewel_prices"][index]

                def replace_jewel(jewel, row=row, index=index):
                    summary = row["jewel_summary"]
                    jewels = list(summary["jewels"])
                    jewels[index] = stage_export.serialize_jewel(jewel)
                    return dict(row, jewel_summary=dict(summary, jewels=jewels), search_evidence={})

                def evaluate(options, tier=tier, replace_jewel=replace_jewel):
                    jobs = [(tier, replace_jewel(jewel)) for jewel in options]
                    scores = (
                        executor.map(_weapon_metrics, jobs, chunksize=1) if executor else map(_weapon_metrics, jobs)
                    )
                    return [
                        m["objective"]
                        if m and m["legal"] and _mapping_ehp_qualified(tier, m["mapping_ehp_est"])
                        else None
                        for m in scores
                    ]

                before = evaluate([old])[0]
                if isinstance(old, je.MegalomaniacJewel):
                    blocked = (
                        set(row["alloc_nodes"])
                        | set(row["weapon_set_1_nodes"])
                        | set(row.get("disconnected_nodes", ()))
                    )
                    if row.get("anoint_name"):
                        blocked.add(optimizer.v4.resolve_anointable_notable_nid_safe(geom, row["anoint_name"]))

                    def price(j):
                        return je.estimate_jewel_price_div(
                            j,
                            meta_notables=optimizer.v4.MAA_META_NOTABLES,
                            good_notables=optimizer.v4.MAA_GOOD_NOTABLES,
                        )

                    ranked, count = trees.compete_megalomaniac(old, blocked, evaluate, price, ceiling)
                else:
                    options = list(trees.rare_jewel_options(tier, old.socket_nid, max_price=ceiling))
                    count = len(options)
                    pairs = [(s, j) for s, j in zip(evaluate(options), options, strict=True) if s is not None]
                    ranked = [j for _, j in sorted(pairs, key=lambda pair: -pair[0])]
                after = before
                for jewel in ranked:
                    trial = replace_jewel(jewel)
                    result, _, items, *_ = optimizer._replay_tier(tier, trial)
                    score = optimizer._maa_loadout_objective(result)
                    if before is not None and score <= before + 1e-9:
                        break
                    summary = result["jewel_summary"]
                    audit = optimizer.build_maa_whole_build_cost_ledger(
                        tier,
                        dict(trial, jewel_summary=summary, attributes=result["attributes"]),
                        items,
                        row["gear_spec"].get("special_variants", ()),
                        anoint_name=row["anoint_name"],
                    )
                    if audit["within_known_budget_gate"] and _preserves_fc_gate(tier, row, result):
                        row.update(jewel_summary=summary, jewel_price_div=summary["total_price_div"])
                        evidence["whole_build_cost_ledger"] = audit
                        after = score
                        break
                history.append({"socket": old.socket_nid, "checked": count, "before": before, "after": after})
            evidence["settled_jewel_search"] = history
