"""Master at Arms Sword Endgame Optimizer wired to centralized `core.tree_audit`, `core.progression`, and `core.tree_opt_helpers`."""

from __future__ import annotations

import concurrent.futures
import dataclasses
import functools
import itertools
import json
import math
import os
import time
from collections.abc import Iterable, Sequence

from sebbuild_poe2.core import gem_meta as GM
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import mechanics as M
from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.core import progression as PR
from sebbuild_poe2.core import roll_policy as RP
from sebbuild_poe2.core import tree_audit as TA
from sebbuild_poe2.core import tree_opt_helpers as TOH
from sebbuild_poe2.core import tree_parser as TP
from sebbuild_poe2.core.versions import get_build_manifest
from sebbuild_poe2.maa_sword import engine as v4
from sebbuild_poe2.maa_sword import items_v4 as v4s


def verify_connected(nodes: set[str], root: str, adj: dict[str, set[str]]) -> bool:
    """Delegate connectivity verification to `core.progression.verify_connected`."""
    return PR.verify_connected(nodes, root, adj)


@functools.lru_cache(maxsize=4)
def _maa_tree_parsed(has_blood_magic: bool) -> tuple[TP.BuildArchetypeProfile, dict[str, TP.ParsedNodeStats]]:
    prof = dataclasses.replace(TP.MAA_2H_SWORD_PROFILE, uses_blood_magic=has_blood_magic)
    return prof, TP.parse_tree_nodes(prof)


def _score_maa_passive_node_breakdown(nid: str, *, has_blood_magic: bool = True) -> TA.NodeScoreBreakdown:
    """Whole-tree zero-value-audited Bossing vs. Clearing score via `core.tree_audit.score_node_boss_clear`."""
    prof, parsed_map = _maa_tree_parsed(has_blood_magic)
    pnode = parsed_map.get(str(nid))
    if pnode is None:
        return TA.NodeScoreBreakdown(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    return TA.score_node_boss_clear(pnode, prof)


def _score_maa_passive_node(nid: str, eff_nodes: dict[str, dict], *, has_blood_magic: bool = True) -> float:
    """Boss+Clear analytical MAA Sword passive utility score backed by `core.tree_audit` (0 unexplained zeros!)."""
    if str(nid) not in eff_nodes:
        return -1e9
    prof, parsed_map = _maa_tree_parsed(has_blood_magic)
    pnode = parsed_map.get(str(nid))
    if pnode is None:
        return 0.0
    if pnode.kind == "notable":
        rel = TA.classify_node_relevance(pnode, prof, node_id=str(nid))
        if rel.status == "architectural_miss":
            return -1e6
    return TA.score_node_boss_clear(pnode, prof).total_score


@dataclasses.dataclass(frozen=True)
class AttributeHygieneReport:
    """Strict non-travel Attribute node hygiene report for one allocated passive set."""

    attr_nodes: tuple[str, ...]
    dead_end_attrs: tuple[str, ...]
    redundant_attrs: tuple[str, ...]
    zero_notable_sub_attrs: tuple[str, ...]

    @property
    def is_clean(self) -> bool:
        return not (self.dead_end_attrs or self.redundant_attrs or self.zero_notable_sub_attrs)


def _is_attr_node(nid: str, raw_nodes: dict[str, dict]) -> bool:
    nd = raw_nodes.get(str(nid), {})
    return nd.get("name") == "Attribute" or bool(nd.get("isGenericAttribute"))


def audit_attribute_node_hygiene(
    alloc_nodes: Iterable[str],
    adj: dict[str, set[str]] | dict[str, list[str]],
    raw_nodes: dict[str, dict],
    *,
    root: str = "50986",
) -> AttributeHygieneReport:
    """Audit an allocated passive set for non-travel Attribute nodes.

    Checks all three strict user build-craft invariants:
    1. `dead_end_attrs`: 0 Attribute leaves (`deg <= 1`) after iterative leaf peeling.
    2. `redundant_attrs`: 0 cycle/redundant Attribute nodes (removable without disconnecting any non-Attribute node).
    3. `zero_notable_sub_attrs`: 0 Attribute nodes whose subtree away from `root` has 0 notables/keystones/jewel sockets.
    """
    alloc_set = {str(n) for n in alloc_nodes} - {root}
    s = alloc_set | {root}
    attrs = tuple(sorted((n for n in alloc_set if _is_attr_node(n, raw_nodes)), key=int))

    # 1. Iterative leaf peeling of dead-end Attribute nodes
    cur = set(s)
    dead_ends: list[str] = []
    while True:
        leaves = sorted(
            (
                n
                for n in cur
                if n != root and _is_attr_node(n, raw_nodes) and sum(1 for nb in adj.get(n, ()) if nb in cur) <= 1
            ),
            key=int,
        )
        if not leaves:
            break
        for lf in leaves:
            dead_ends.append(lf)
            cur.remove(lf)

    dead_set = set(dead_ends)
    non_attrs = {n for n in alloc_set if not _is_attr_node(n, raw_nodes)}
    redundant: list[str] = []
    zero_notable_sub: list[str] = []
    for a in attrs:
        if a in dead_set:
            continue
        rem = s - {a}
        vis = {root}
        q = [root]
        for u in q:
            for nb in adj.get(u, ()):
                if nb in rem and nb not in vis:
                    vis.add(nb)
                    q.append(nb)
        disc = rem - vis
        if not (disc & non_attrs):
            redundant.append(a)
        elif not any(
            raw_nodes.get(x, {}).get("isNotable")
            or raw_nodes.get(x, {}).get("isKeystone")
            or raw_nodes.get(x, {}).get("isJewelSocket")
            for x in disc
        ):
            zero_notable_sub.append(a)

    return AttributeHygieneReport(
        attr_nodes=attrs,
        dead_end_attrs=tuple(sorted(dead_ends, key=int)),
        redundant_attrs=tuple(sorted(redundant, key=int)),
        zero_notable_sub_attrs=tuple(sorted(zero_notable_sub, key=int)),
    )


def _pick_attr_clean_ws2_leaves(
    alloc_list: list[str],
    count: int,
    root: str,
    tg: v4.TreeGraph,
    protected: set[str],
    preferred: set[str],
) -> list[str]:
    """Peel `count` Set II leaves while keeping the remaining `shared` tree 100% Attribute-hygiene-clean."""
    # First try PR.pick_ws_leaves directly — if the resulting `shared` passes hygiene cleanly, keep it!
    cand = PR.pick_ws_leaves(alloc_list, count, root, tg.adj, protected=protected, preferred=preferred)
    shared0 = set(alloc_list) - set(cand)
    if (
        verify_connected(shared0, root, tg.adj)
        and audit_attribute_node_hygiene(shared0, tg.adj, tg.eff_nodes, root=root).is_clean
    ):
        return sorted(cand, key=int)

    # Otherwise search clean sub-branch peels (peeling whole notable+small+travel twigs first so removing `ws2`
    # NEVER leaves a 0-notable-subtree Attribute highway stranded in `shared`!).
    cur = set(alloc_list)
    peeled: list[str] = []
    while len(peeled) < count:
        rem = count - len(peeled)
        s_root = cur | {root}
        # Collect all removable connected subtrees of size 1..rem not touching `protected`
        best_sub: list[str] | None = None
        best_key: tuple[int, int, int, int, int] = (-10, -100, -10, -10, 0)
        for u in sorted(cur - protected, key=int):
            rem_g = s_root - {u}
            vis = {root}
            q = [root]
            for x in q:
                for nb in tg.adj.get(x, ()):
                    if nb in rem_g and nb not in vis:
                        vis.add(nb)
                        q.append(nb)
            sub = (rem_g - vis) | {u}
            if len(sub) < 1 or len(sub) > rem or (sub & protected):
                continue
            nxt = cur - sub
            rep = audit_attribute_node_hygiene(nxt, tg.adj, tg.eff_nodes, root=root)
            is_clean = 1 if rep.is_clean else 0
            bad_cnt = len(rep.dead_end_attrs) + len(rep.zero_notable_sub_attrs)
            pref_cnt = sum(1 for x in sub if x in preferred)
            key = (is_clean, -bad_cnt, pref_cnt, len(sub), -int(u))
            if key > best_key:
                best_key = key
                best_sub = sorted(sub, key=int)
        if best_sub is None:
            break
        cur -= set(best_sub)
        peeled.extend(best_sub)
    assert len(peeled) == count, f"Could only peel {len(peeled)}/{count} clean WS2 leaves"
    assert verify_connected(cur, root, tg.adj), "Shared tree disconnected after peeling WS2!"
    return sorted(peeled, key=int)


def find_connected_ws1_clear_split(
    alloc_nodes: Sequence[str],
    ws_pts: int,
    root: str,
    tg: v4.TreeGraph,
    js_set: set[str],
    prefer_warcry: set[str],
    *,
    has_blood_magic: bool = True,
    must_include_ws1: Iterable[str] = (),
) -> tuple[list[str], list[str]]:
    """Build a legal `(ws1_clear_nodes, ws2_boss_nodes)` split of size `ws_pts <= 30` (24 campaign + 6 Manifold Master).

    - Peels `ws_pts` non-socket, non-keystone Set II bossing leaves (preferring Warcry/Boss/Crit/Empower nodes),
      preserving 0 dead-end/redundant/zero-notable-subtree Attribute nodes in `shared`.
    - Grows `ws_pts` connected Set I Clear nodes attached to the shared tree (optionally seeding from
      `must_include_ws1` so constrained transitions like Early -> Mid drop 0 Set I nodes!), prioritizing
      Movement Speed, Onslaught/Killed-Recently, AoE, and Clear Attack Speed while keeping Set I 100% Attribute-hygiene-clean.
    """
    if ws_pts < 1 or ws_pts > 30:
        raise ValueError(f"ws_pts must be in 1..30 (24 campaign + 6 Manifold Master), got {ws_pts}")
    alloc_list = sorted({str(n) for n in alloc_nodes}, key=int)
    alloc_set = set(alloc_list)
    seed_ws1 = {str(n) for n in must_include_ws1} - alloc_set
    if len(seed_ws1) > ws_pts:
        raise ValueError(f"must_include_ws1 ({len(seed_ws1)} nodes) exceeds ws_pts={ws_pts}")
    ws1_seed_attach = {nb for u in seed_ws1 for nb in tg.adj.get(u, ()) if nb in alloc_set}
    prot = set(js_set) | {u for u in alloc_list if tg.eff_nodes.get(u, {}).get("isKeystone")} | ws1_seed_attach
    prof, parsed_map = _maa_tree_parsed(has_blood_magic)
    boss_pref: set[str] = set(prefer_warcry)
    for nid in alloc_list:
        if nid in prot:
            continue
        pn = parsed_map.get(nid)
        if pn is None:
            continue
        bd = TA.score_node_boss_clear(pn, prof)
        if bd.boss_score > bd.clear_score + 0.5 and bd.defence_score <= 1.0:
            boss_pref.add(nid)
    ws2 = _pick_attr_clean_ws2_leaves(alloc_list, ws_pts, root, tg, prot, boss_pref)
    shared = alloc_set - set(ws2)
    assert verify_connected(shared, root, tg.adj), "Shared tree disconnected after peeling WS2!"

    # Grow `ws_pts` connected Set I Clear nodes from the shared tree targeting MS / AoE / Clear AS / Killed-Recently
    picked: set[str] = set()
    if seed_ws1 and verify_connected(shared | seed_ws1, root, tg.adj):
        picked.update(seed_ws1)
    # Pre-find high-value clear notables within 6 hops of shared tree to guide multi-node branches!
    dist_sh: dict[str, int] = {u: 0 for u in shared}
    parent_sh: dict[str, str | None] = {u: None for u in shared}
    dq = sorted(shared, key=int)
    while dq:
        u = dq.pop(0)
        du = dist_sh[u]
        if du >= 7:
            continue
        for nb in sorted(tg.adj.get(u, ()), key=int):
            if nb not in dist_sh and nb not in alloc_set and nb != root:
                en = tg.eff_nodes.get(nb, {})
                if en.get("isJewelSocket") or en.get("isKeystone") or en.get("ascendancyId"):
                    continue
                dist_sh[nb] = du + 1
                parent_sh[nb] = u
                dq.append(nb)

    _clear_val_cache: dict[str, float] = {}

    def _clear_node_value(nid: str) -> float:
        cached = _clear_val_cache.get(nid)
        if cached is not None:
            return cached
        st, _ = v4.parse_v3_passive_stats([nid], tg.eff_nodes)
        ms_v = st["inc_ms"] * 1.8 + st["killed_recently_ms"] * 1.1
        aoe_v = st["inc_aoe"] * 0.35 + st["killed_recently_aoe"] * 0.25
        as_v = st["inc_as"] * 0.9 + st["inc_skill_speed"] * 1.0 + st["killed_recently_as"] * 0.55
        dmg_v = (
            st["inc_attack"]
            + st["inc_melee"]
            + st["inc_sword"]
            + st["inc_2h"]
            + st["inc_phys"]
            + st["inc_area_dmg"]
            + st["inc_generic_dmg"]
            + st["killed_recently_dmg"] * 0.6
        ) * 0.14
        crit_v = st["inc_crit"] * 0.08 + st["inc_crit_dmg"] * 0.12
        extra_v = (st["extra_fire_from_phys"] + st["extra_fire_all"] + st["extra_light_from_phys"]) * 0.55
        life_v = st["pct_life"] * 0.8 + st["flat_life"] * 0.02
        bd = _score_maa_passive_node_breakdown(nid, has_blood_magic=has_blood_magic)
        val_out = ms_v + aoe_v + as_v + dmg_v + crit_v + extra_v + life_v - bd.penalty_score
        _clear_val_cache[nid] = val_out
        return val_out

    # Rank candidate clear branches (path to each reachable clear notable) by value/cost
    while len(picked) < ws_pts:
        rem = ws_pts - len(picked)
        cur_base = shared | picked
        # Recompute shortest paths from cur_base for remaining budget
        d_cur: dict[str, int] = {u: 0 for u in cur_base}
        p_cur: dict[str, str | None] = {u: None for u in cur_base}
        q = sorted(cur_base, key=int)
        max_h = min(6, rem)
        while q:
            u = q.pop(0)
            du = d_cur[u]
            if du >= max_h:
                continue
            for nb in sorted(tg.adj.get(u, ()), key=int):
                if nb not in d_cur and nb not in alloc_set and nb not in picked and nb != root:
                    en = tg.eff_nodes.get(nb, {})
                    if en.get("isJewelSocket") or en.get("isKeystone") or en.get("ascendancyId"):
                        continue
                    d_cur[nb] = du + 1
                    p_cur[nb] = u
                    q.append(nb)

        best_path: list[str] | None = None
        best_ratio = -1e18
        for target, dist in d_cur.items():
            if dist <= 0 or dist > rem:
                continue
            if _is_attr_node(target, tg.eff_nodes) or _clear_node_value(target) <= 0.0:
                continue
            path: list[str] = []
            cur_n: str | None = target
            while cur_n is not None and cur_n not in cur_base:
                path.append(cur_n)
                cur_n = p_cur[cur_n]
            if not path or len(path) > rem:
                continue
            val = sum(_clear_node_value(x) for x in path)
            ratio = val / len(path)
            if ratio < best_ratio - 1e-12:
                continue
            if (
                math.isclose(ratio, best_ratio, rel_tol=1e-12)
                and best_path is not None
                and int(target) >= int(best_path[0])
            ):
                continue
            # Never add a branch that creates a dead-end, redundant, or zero-notable-subtree Attribute node in Set I!
            if any(_is_attr_node(x, tg.eff_nodes) for x in path):
                if not tg.eff_nodes.get(target, {}).get("isNotable"):
                    continue
                if not audit_attribute_node_hygiene(cur_base | set(path), tg.adj, tg.eff_nodes, root=root).is_clean:
                    continue
            best_ratio = ratio
            best_path = path
        if not best_path:
            break
        picked.update(best_path)

    assert len(picked) == ws_pts, f"Expected {ws_pts} Set I nodes, got {len(picked)}"
    assert not (picked & alloc_set), "Set I nodes overlap Set II alloc_nodes!"
    assert verify_connected(shared | picked, root, tg.adj), "Set I tree disconnected!"
    rep1 = audit_attribute_node_hygiene(shared | picked, tg.adj, tg.eff_nodes, root=root)
    assert rep1.is_clean, f"Set I failed attribute hygiene: {rep1}"
    return sorted(picked, key=int), sorted(ws2, key=int)


def find_connected_ws1_clear_6(shared_nodes: set[str], alloc_nodes: set[str], root: str, tg: v4.TreeGraph) -> list[str]:
    """Find a 100% connected 6-node Set I Clear branch disjoint from `alloc_nodes` using `core.tree_audit` clear scores."""
    cand = set(v4.MAA_WS1_RUIN_6)
    if not (cand & alloc_nodes) and verify_connected(shared_nodes | cand, root, tg.adj):
        return sorted(cand, key=int)
    dist_sh: dict[str, int] = {root: 0}
    dq = [root]
    while dq:
        u = dq.pop(0)
        for nb in tg.adj.get(u, ()):
            if nb in shared_nodes and nb not in dist_sh:
                dist_sh[nb] = dist_sh[u] + 1
                dq.append(nb)
    near_anchors = {u for u, d in dist_sh.items() if d <= 10}
    if len(near_anchors) < 4:
        near_anchors = {u for u, d in dist_sh.items() if d <= 16}

    picked: set[str] = set()
    for _ in range(6):
        cur = near_anchors | picked
        cands = {
            nb
            for u in cur
            for nb in tg.adj.get(u, ())
            if nb not in alloc_nodes
            and nb not in picked
            and nb != root
            and not tg.eff_nodes.get(nb, {}).get("isJewelSocket")
            and not tg.eff_nodes.get(nb, {}).get("isKeystone")
            and not tg.eff_nodes.get(nb, {}).get("ascendancyId")
        }
        if not cands:
            cands = {
                nb
                for u in shared_nodes | {root} | picked
                for nb in tg.adj.get(u, ())
                if nb not in alloc_nodes
                and nb not in picked
                and nb != root
                and not tg.eff_nodes.get(nb, {}).get("isJewelSocket")
                and not tg.eff_nodes.get(nb, {}).get("isKeystone")
                and not tg.eff_nodes.get(nb, {}).get("ascendancyId")
            }
        assert cands, "Could not find 6 connected Set I clear nodes!"

        def _clear_rank(nb: str) -> tuple[float, int]:
            bd = _score_maa_passive_node_breakdown(nb, has_blood_magic=True)
            compact = 4.0 if (picked and any(adj_u in picked for adj_u in tg.adj.get(nb, ()))) else 0.0
            sc = compact + bd.clear_score + 0.5 * bd.utility_score + 0.35 * bd.defence_score - bd.penalty_score
            return (sc, -int(nb))

        best_n = max(cands, key=_clear_rank)
        picked.add(best_n)
    assert verify_connected(shared_nodes | picked, root, tg.adj)
    return sorted(picked, key=int)


def prune_tree_monotonically(
    parent_nodes: list[str],
    target_count: int,
    root: str,
    tg: v4.TreeGraph,
    protected: set[str],
    must_drop: set[str] | None = None,
) -> list[str]:
    """Delegate monotonic pruning to `core.tree_opt_helpers.prune_tree_to_budget` scored by `core.tree_audit`."""
    score_cache = {nid: _score_maa_passive_node(nid, tg.eff_nodes, has_blood_magic=True) for nid in parent_nodes}

    def _eval(allocated: set[str]) -> float:
        return sum(score_cache.get(n, 0.0) for n in allocated)

    pruned = TOH.prune_tree_to_budget(
        parent_nodes,
        target_count,
        root,
        tg.adj,
        _eval,
        protected=protected,
        must_drop=must_drop or (),
    )
    assert verify_connected(set(pruned), root, tg.adj), "Pruned tree disconnected!"
    return pruned


def pick_leaf_ws2_6(
    alloc_nodes: list[str], root: str, tg: v4.TreeGraph, js_set: set[str], prefer_warcry: set[str]
) -> list[str]:
    """Peel 6 Set II leaves while keeping `shared` connected and 100% Attribute-hygiene-clean."""
    prot = set(js_set) | {u for u in alloc_nodes if tg.eff_nodes.get(u, {}).get("isKeystone")}
    return _pick_attr_clean_ws2_leaves(list(alloc_nodes), 6, root, tg, prot, set(prefer_warcry))


# ---------------------------------------------------------------------------
# Deterministic 9-Family Price- & Roll-Policy-Evaluated MAA Jewel Optimizer
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class MAAJewelOptimizationResult:
    """Winning deterministic jewel loadout & full 48-cycle verification result for one MAA tier."""

    tier: str
    winning_jewels: tuple[je.Jewel, ...]
    disconnected_nodes: tuple[str, ...]
    trimmed_alloc_nodes: tuple[str, ...]
    sim_result: dict
    objective_score: float
    total_price_div: float
    per_jewel_prices: tuple[float, ...]
    evaluated_loadouts: int
    family_best_scores: dict[str, dict[str, object]]


@dataclasses.dataclass(frozen=True)
class _JewelCandidate:
    jewel: je.Jewel
    disconnected_nodes: tuple[str, ...] = ()
    price_div: float = 0.0
    proxy_score: float = 0.0


def _trim_leaves_for_disconnected(
    base_alloc_nodes: Sequence[str],
    drop_count: int,
    root: str,
    tg: v4.TreeGraph,
    protected: set[str],
) -> list[str] | None:
    """Delegate disconnected-passive leaf trimming to `core.tree_opt_helpers.trim_leaves_for_disconnected`."""
    if drop_count <= 0:
        return sorted(base_alloc_nodes, key=int)
    return TOH.trim_leaves_for_disconnected(
        base_alloc_nodes,
        drop_count,
        root,
        tg.adj,
        score_fn=lambda u: _score_maa_passive_node(u, tg.eff_nodes, has_blood_magic=True),
        protected=protected,
        protect_sockets_and_keystones=True,
    )


# Tier survivability floors (Life, Static Phys Max Hit, Static Ele Max Hit, Static Chaos Max Hit)
MAA_SURVIVABILITY_FLOORS: dict[str, tuple[float, float, float, float]] = {
    "early": (2850.0, 5100.0, 11800.0, 7200.0),
    "mid": (2900.0, 5250.0, 12100.0, 11600.0),
    "late": (3050.0, 5500.0, 12800.0, 12200.0),
    "chase": (3050.0, 5500.0, 12800.0, 12200.0),
}


def survivability_floor_violations(res: dict, tier: str | None = None) -> list[str]:
    """Return every violated original `MAA_SURVIVABILITY_FLOORS` gate (empty list == 100% feasible)."""
    tier_k = str(tier or res.get("tier") or "late").strip().lower()
    f_life, f_pmh, f_emh, f_cmh = MAA_SURVIVABILITY_FLOORS[tier_k]
    d = res["defenses"]
    errs: list[str] = []
    if float(d["life"]) < f_life:
        errs.append(f"{tier_k} Life {d['life']} < floor {f_life:.0f}")
    if float(d["static_phys_mh"]) < f_pmh:
        errs.append(f"{tier_k} Phys MH {d['static_phys_mh']} < floor {f_pmh:.0f}")
    if float(d["static_ele_mh"]) < f_emh:
        errs.append(f"{tier_k} Ele MH {d['static_ele_mh']} < floor {f_emh:.0f}")
    if float(d["static_chaos_mh"]) < f_cmh:
        errs.append(f"{tier_k} Chaos MH {d['static_chaos_mh']} < floor {f_cmh:.0f}")
    return errs


def meets_survivability_floors(res: dict, tier: str | None = None) -> bool:
    """True iff `res` clears EVERY original `MAA_SURVIVABILITY_FLOORS` gate with zero relaxation."""
    return len(survivability_floor_violations(res, tier)) == 0


def assert_survivability_floors_met(res: dict, tier: str | None = None) -> None:
    """Hard-reject any final candidate that misses ANY survivability floor."""
    errs = survivability_floor_violations(res, tier)
    if errs:
        raise ValueError("Survivability floor violation: " + "; ".join(errs))


def _maa_loadout_objective(res: dict) -> float:
    """Honest TTK + Hard Survivability Floors + Clear DPS & Cyclone MS objective (Deep Audit 4 P0-1/P1-2).

    - Optimizes **effective boss TTK DPS (`eff_dps_32m`)** (85% weight) + steady-state DPS (15% weight)
      instead of post-ramp `steady_state_dps`, eliminating slow-ramp gimmick inflation.
    - Enforces strong concave defence weights (Life, Phys/Ele/Chaos Max Hit) AND steep floor penalties
      below tier survivability floors so Late/Chase are never fragile 2.8k-Life glass cannons.
    - Gives real weight to map-clear DPS (`pack_clear_dps`) AND Cyclone spinning movement speed (`clear_cyc_ms_pct`).
    """
    b = res.get("bossing") or {}
    c = res.get("clearing") or {}
    o = res["offense"]
    d = res["defenses"]
    m = res["mobility"]
    tier_k = str(res.get("tier") or "late").strip().lower()

    exp_ttk = max(1.0, float(b.get("exp_eff_dps_32m", o["exp"]["eff_dps_32m"])))
    exp_st = max(1.0, float(b.get("exp_steady_state_dps", o["exp"]["steady_state_dps"])))
    life = max(1.0, float(d["life"]))
    phys_mh = max(1.0, float(d["static_phys_mh"]))
    ele_mh = max(1.0, float(d["static_ele_mh"]))
    chaos_mh = max(1.0, float(d["static_chaos_mh"]))
    pack_clr = max(1.0, float(c.get("pack_clear_dps", o["clear_dps"])))
    clear_cyc_ms = float(c.get("clear_cyc_ms_pct", m.get("cyclone_ms_pct", m["walk_ms_pct"])))

    f_life, f_pmh, f_emh, f_cmh = MAA_SURVIVABILITY_FLOORS.get(tier_k, (3000.0, 5400.0, 12500.0, 12000.0))
    floor_pen = 0.0
    if life < f_life:
        floor_pen += 5.0 * ((f_life - life) / f_life)
    if phys_mh < f_pmh:
        floor_pen += 5.0 * ((f_pmh - phys_mh) / f_pmh)
    if ele_mh < f_emh:
        floor_pen += 3.0 * ((f_emh - ele_mh) / f_emh)
    if chaos_mh < f_cmh:
        floor_pen += 2.5 * ((f_cmh - chaos_mh) / f_cmh)

    return (
        0.85 * math.log(exp_ttk)
        + 0.15 * math.log(exp_st)
        + 0.22 * math.log(life)
        + 0.42 * math.log(phys_mh)
        + 0.22 * math.log(ele_mh)
        + 0.14 * math.log(chaos_mh)
        + 0.16 * math.log(pack_clr)
        + 0.005 * clear_cyc_ms
        - floor_pen
    )


def search_maa_supports(
    tier: str,
    bp: v4.V3Blueprint,
    alloc_nodes: Sequence[str],
    *,
    ws2_nodes: Sequence[str] | None = None,
    ws1_nodes: Sequence[str] | None = None,
    items_override: list[v4.v2_mod.LiteralItem] | None = None,
    jewel_loadout: Sequence[je.Jewel] | None = None,
    disconnected_nodes: Sequence[str] | None = None,
    amulet_anoint: str | None = None,
    travel_allocs: dict[str, str] | None = None,
    pool: concurrent.futures.ProcessPoolExecutor | None = None,
) -> tuple[dict[str, tuple[str, ...]], dict]:
    """Search Priority-1-verified, PoE2 1.0 Lineage-unique support combinations across all 5 active boss skills.

    - Strictly excludes unobtainable legacy gems (`Bloodlust` has `legacy = true` / `Tier = 0` in PoE2 1.0 GGPK
      `sup_str.lua:1155` & `Gems.lua:1137`) and gems absent from `core.gem_meta`.
    - Strictly enforces PoE2 1.0 Lineage uniqueness (`<= 1` copy across all skills; `0` Lineage in Early & Mid).
    - Validates every candidate skill bar via `core.gem_meta.validate_skill_bar_legality`!
    """
    t = tier.strip().lower()
    char_lv = M.TIER_LEVELS[t.capitalize()]
    allow_lineage = t in ("late", "chase")

    # 1. Bloodied Blade & Sand Scour support candidates (Open Wound +15% Phys taken from ALL sources!)
    if t == "early":
        bb_cands = [
            ("Rapid Attacks II", "Efficiency II"),
            ("Rapid Attacks II", "Open Wound", "Efficiency II"),
        ]
        ss_cands = [
            ("Rapid Attacks II", "Efficiency II"),
            ("Rapid Attacks II", "Open Wound", "Efficiency II"),
        ]
    else:
        bb_cands = [
            ("Rapid Attacks II", "Heft"),
            ("Rapid Attacks II", "Open Wound", "Heft"),
            ("Rapid Attacks II", "Open Wound"),
        ]
        ss_cands = [
            ("Rapid Attacks II", "Heft"),
            ("Rapid Attacks II", "Open Wound", "Heft"),
        ]

    # 2. War Banner support candidates (Daresso's Passion 50% less Glory on Late/Chase!)
    if t == "early":
        wb_cands = [("Prolonged Duration I", "Magnified Area II")]
    elif t == "mid":
        wb_cands = [("Prolonged Duration II", "Magnified Area II")]
    else:
        wb_cands = [
            ("Prolonged Duration II", "Magnified Area II"),
            ("Daresso's Passion", "Prolonged Duration II", "Magnified Area II"),
        ]

    # 3. Worldcutter (5 supports) candidates
    if t == "early":
        wc_cands = [
            ("Combo Finisher II", "Burgeon II", "Close Combat II", "Heft", "Efficiency II"),
            ("Combo Finisher II", "Burgeon II", "Close Combat II", "Concentrated Area", "Efficiency II"),
            ("Combo Finisher II", "Burgeon II", "Concentrated Area", "Heavy Swing", "Efficiency II"),
            ("Combo Finisher II", "Burgeon II", "Close Combat II", "Execute II", "Efficiency II"),
            ("Combo Finisher II", "Close Combat II", "Concentrated Area", "Execute II", "Efficiency II"),
            ("Combo Finisher II", "Burgeon II", "Concentrated Area", "Heft", "Efficiency II"),
            ("Culmination II", "Burgeon II", "Close Combat II", "Concentrated Area", "Efficiency II"),
        ]
    elif t == "mid":
        wc_cands = [
            ("Combo Finisher II", "Burgeon II", "Close Combat II", "Heavy Swing", "Heft"),
            ("Combo Finisher II", "Burgeon II", "Close Combat II", "Concentrated Area", "Heavy Swing"),
            ("Combo Finisher II", "Burgeon II", "Close Combat II", "Concentrated Area", "Heft"),
            ("Combo Finisher II", "Burgeon II", "Concentrated Area", "Heavy Swing", "Execute II"),
            ("Combo Finisher II", "Burgeon II", "Close Combat II", "Concentrated Area", "Execute II"),
            ("Combo Finisher II", "Close Combat II", "Concentrated Area", "Heavy Swing", "Execute II"),
            ("Combo Finisher II", "Burgeon II", "Concentrated Area", "Brutality II", "Heavy Swing"),
            ("Culmination II", "Burgeon II", "Close Combat II", "Concentrated Area", "Heavy Swing"),
        ]
    else:
        wc_cands = [
            ("Combo Finisher II", "Burgeon II", "Close Combat II", "Vorana's Siege", "Atalui's Bloodletting"),
            ("Combo Finisher II", "Burgeon II", "Close Combat II", "Concentrated Area", "Atalui's Bloodletting"),
            ("Combo Finisher II", "Burgeon II", "Close Combat II", "Concentrated Area", "Rigwald's Ferocity"),
            ("Combo Finisher II", "Burgeon II", "Close Combat II", "Concentrated Area", "Rakiata's Flow"),
            ("Combo Finisher II", "Burgeon II", "Concentrated Area", "Rakiata's Flow", "Rigwald's Ferocity"),
            ("Combo Finisher II", "Burgeon II", "Close Combat II", "Rakiata's Flow", "Rigwald's Ferocity"),
            ("Combo Finisher II", "Burgeon II", "Concentrated Area", "Rigwald's Ferocity", "Atalui's Bloodletting"),
            ("Combo Finisher II", "Burgeon II", "Concentrated Area", "Heavy Swing", "Atalui's Bloodletting"),
            ("Combo Finisher II", "Burgeon II", "Concentrated Area", "Execute II", "Rigwald's Ferocity"),
            ("Combo Finisher II", "Burgeon II", "Concentrated Area", "Execute II", "Rakiata's Flow"),
            ("Combo Finisher II", "Close Combat II", "Concentrated Area", "Rakiata's Flow", "Rigwald's Ferocity"),
            ("Combo Finisher II", "Burgeon II", "Concentrated Area", "Heavy Swing", "Rakiata's Flow"),
            ("Combo Finisher II", "Burgeon II", "Close Combat II", "Concentrated Area", "Heavy Swing"),
            ("Combo Finisher II", "Burgeon II", "Close Combat II", "Concentrated Area", "Execute II"),
            ("Combo Finisher II", "Concentrated Area", "Heavy Swing", "Rakiata's Flow", "Atalui's Bloodletting"),
            ("Culmination II", "Burgeon II", "Concentrated Area", "Rakiata's Flow", "Rigwald's Ferocity"),
        ]

    # 4. Sandblast (3-4 supports) candidates
    sb_cands_base = [
        ("Close Combat II", "Heft", "Magnified Area II"),
        ("Close Combat II", "Concentrated Area", "Heavy Swing", "Heft"),
        ("Close Combat II", "Concentrated Area", "Heavy Swing", "Execute II"),
        ("Close Combat II", "Concentrated Area", "Brutality II", "Heavy Swing"),
        ("Concentrated Area", "Heavy Swing", "Brutality II", "Execute II"),
        ("Close Combat II", "Concentrated Area", "Heft", "Execute II"),
    ]
    if allow_lineage:
        sb_cands_base.extend(
            [
                ("Close Combat II", "Concentrated Area", "Heavy Swing", "Atalui's Bloodletting"),
                ("Close Combat II", "Concentrated Area", "Heavy Swing", "Rigwald's Ferocity"),
                ("Close Combat II", "Concentrated Area", "Heavy Swing", "Rakiata's Flow"),
            ]
        )

    def _is_bar_legal(wc_s, sb_s, bb_s, ss_s, wb_s) -> bool:
        bar = [
            ("Worldcutter", list(wc_s)),
            ("Sandblast", list(sb_s)),
            ("Bloodied Blade", list(bb_s)),
            ("Sand Scour", list(ss_s)),
            ("War Banner", list(wb_s)),
        ]
        if not allow_lineage:
            for _, slist in bar:
                for sn in slist:
                    if GM.get_gem_meta(sn).is_lineage:
                        return False
        errs = GM.validate_skill_bar_legality(bar, char_lv=char_lv, max_lineage_count=1)
        return len(errs) == 0

    def _eval_cfg(wc_s, sb_s, bb_s, ss_s, wb_s) -> tuple[float, dict | None]:
        if not _is_bar_legal(wc_s, sb_s, bb_s, ss_s, wb_s):
            return -1e18, None
        bp_try = dataclasses.replace(
            bp,
            wc_supports=wc_s,
            sb_supports=sb_s,
            bb_supports=bb_s,
            ss_supports=ss_s,
            wb_supports=wb_s,
            chase_use_atalui=("Atalui's Bloodletting" in wc_s),
        )
        try:
            r = v4.simulate_v3_build_tier(
                bp_try,
                t,
                fixed_alloc_nodes=alloc_nodes,
                travel_allocs_override=travel_allocs,
                ws2_nodes_override=ws2_nodes,
                ws1_nodes_override=ws1_nodes,
                items_override=items_override,
                jewel_loadout=jewel_loadout,
                disconnected_nodes=disconnected_nodes,
                amulet_anoint=amulet_anoint,
                enforce_price_cap=False,
            )
        except (ValueError, AssertionError):
            return -1e18, None
        if not r["offense"]["sustain_detail"].get("sustain_ok", False):
            return -1e18, None
        if r["spirit"]["used"] > r["spirit"]["total"]:
            return -1e18, None
        return _maa_loadout_objective(r), r

    eval_cache: dict[tuple, tuple[float, dict | None]] = {}

    def _eval_batch(
        cfgs: list[tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...], tuple[str, ...], tuple[str, ...]]],
    ) -> list[
        tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...], tuple[str, ...], tuple[str, ...], float, dict | None]
    ]:
        to_run: list[tuple[int, tuple]] = []
        for idx_c, cfg in enumerate(cfgs):
            if cfg in eval_cache:
                continue
            if not _is_bar_legal(*cfg):
                eval_cache[cfg] = (-1e18, None)
                continue
            to_run.append((idx_c, cfg))
        if to_run:
            if pool is not None and travel_allocs is None and len(to_run) > 1:
                tasks = [
                    (
                        i,
                        dataclasses.replace(
                            bp,
                            wc_supports=cfg[0],
                            sb_supports=cfg[1],
                            bb_supports=cfg[2],
                            ss_supports=cfg[3],
                            wb_supports=cfg[4],
                            chase_use_atalui=("Atalui's Bloodletting" in cfg[0]),
                        ),
                        t,
                        alloc_nodes,
                        ws2_nodes,
                        ws1_nodes,
                        items_override,
                        jewel_loadout,
                        disconnected_nodes,
                        amulet_anoint,
                    )
                    for i, (_, cfg) in enumerate(to_run)
                ]
                for i, rk, r_out in pool.map(_eval_sim_worker, tasks):
                    cfg = to_run[i][1]
                    if r_out is not None and rk[0] == 1:
                        eval_cache[cfg] = (_maa_loadout_objective(r_out), r_out)
                    else:
                        eval_cache[cfg] = (-1e18, None)
            else:
                for _, cfg in to_run:
                    eval_cache[cfg] = _eval_cfg(*cfg)
        return [(*cfg, eval_cache[cfg][0], eval_cache[cfg][1]) for cfg in cfgs]

    # Coordinate-ascent search over (bb/ss, wb, wc, sb) with 2 full sweeps -> fast & thorough!
    best_bb = bb_cands[0]
    best_ss = ss_cands[0]
    best_wb = wb_cands[-1]
    best_wc = wc_cands[0]
    best_sb = sb_cands_base[0]
    best_sc, best_res = _eval_cfg(best_wc, best_sb, best_bb, best_ss, best_wb)
    eval_cache[(best_wc, best_sb, best_bb, best_ss, best_wb)] = (best_sc, best_res)

    for _sweep in range(2):
        # Sweep Worldcutter + War Banner jointly
        wb_wc_batch = [(wc_s, best_sb, best_bb, best_ss, wb_s) for wb_s in wb_cands for wc_s in wc_cands]
        for wc_s, _, _, _, wb_s, sc, r in _eval_batch(wb_wc_batch):
            if sc > best_sc and r is not None:
                best_sc, best_res, best_wc, best_wb = sc, r, wc_s, wb_s
        # Sweep Bloodied Blade + Sand Scour (Open Wound)
        bb_ss_batch = [(best_wc, best_sb, bb_s, ss_s, best_wb) for bb_s in bb_cands for ss_s in ss_cands]
        for _, _, bb_s, ss_s, _, sc, r in _eval_batch(bb_ss_batch):
            if sc > best_sc and r is not None:
                best_sc, best_res, best_bb, best_ss = sc, r, bb_s, ss_s
        # Sweep Sandblast (respecting Lineage uniqueness against winning WC/WB!)
        sb_batch = [(best_wc, sb_s, best_bb, best_ss, best_wb) for sb_s in sb_cands_base]
        for _, sb_s, _, _, _, sc, r in _eval_batch(sb_batch):
            if sc > best_sc and r is not None:
                best_sc, best_res, best_sb = sc, r, sb_s

    if best_res is None:
        raise RuntimeError(f"search_maa_supports: no legal sustaining support combo found for tier={tier!r}")
    return (
        {
            "Worldcutter": best_wc,
            "Sandblast": best_sb,
            "Bloodied Blade": best_bb,
            "Sand Scour": best_ss,
            "War Banner": best_wb,
        },
        best_res,
    )


def _ws1_attr_shortfalls(
    res: dict,
    bp: v4.V3Blueprint,
    items: list[v4.v2_mod.LiteralItem],
    jewels: Sequence[je.Jewel],
    disc_nodes: Sequence[str],
    eff_nodes: dict[str, dict],
    geom: je.PassiveTreeGeometry,
    *,
    tmap_override: dict[str, str] | None = None,
) -> tuple[int, int, int]:
    """Return (short_str, short_dex, short_int) for Weapon Set I (shared + ws1_nodes + disconnected_nodes)."""
    ws1_nodes = res.get("weapon_set_1_nodes") or []
    ws2_nodes = res.get("weapon_set_2_nodes") or []
    if not ws1_nodes:
        return (0, 0, 0)
    ws1_full = sorted((set(res["alloc_nodes"]) - set(ws2_nodes)) | set(ws1_nodes), key=int)
    non_jwl = [it for it in items if not it.slot.startswith("Jewel")]
    agg_g = v4.v3items.aggregate_v3_loadout(non_jwl, weapon_attr_red_pct=bp.weapon_attr_red_pct)["global"]
    tst1, tr1, tr_scale1 = v4.compute_jewel_attr_contributions(
        ws1_full,
        eff_nodes,
        jewel_loadout=jewels,
        disconnected_nodes=disc_nodes,
        amulet_anoint=res.get("anoint_node"),
        geom=geom,
        hulking_form=bp.hulking_form,
        is_dw=(bp.weapon_mode == "crit_dw"),
    )
    cb_s, cb_d, cb_i = v4.v2sim.CLASS_BASE_ATTRS[bp.class_name]
    less_attr_m = math.exp(tst1.get("less_attr_log", 0.0))
    pm_s = max(0.1, (1.0 + (tst1["pct_attr"] + tst1.get("pct_str", 0.0)) / 100.0) * less_attr_m)
    pm_d = max(0.1, (1.0 + (tst1["pct_attr"] + tst1.get("pct_dex", 0.0)) / 100.0) * less_attr_m)
    pm_i = max(0.1, (1.0 + (tst1["pct_attr"] + tst1.get("pct_int", 0.0)) / 100.0) * less_attr_m)
    cs = (cb_s + tst1["str"] + agg_g.get("str", 0.0)) * pm_s
    cd = (cb_d + tst1["dex"] + agg_g.get("dex", 0.0)) * pm_d
    ci = (cb_i + tst1["int"] + agg_g.get("int", 0.0)) * pm_i
    tmap = dict(tmap_override if tmap_override is not None else res["travel_allocs"])
    for tnid, ch in res.get("ws1_travel_allocs", {}).items():
        tmap[tnid] = ch
    for tnid in tr1:
        ch = tmap.get(tnid, "str")
        step = 5.0 * max(0.0, 1.0 + tr_scale1.get(tnid, 0.0))
        if ch == "str":
            cs += step * pm_s
        elif ch == "dex":
            cd += step * pm_d
        elif ch == "int":
            ci += step * pm_i
    attrs = res["attributes"]
    return (
        max(0, int(attrs["req_str"]) - math.floor(cs)),
        max(0, int(attrs["req_dex"]) - math.floor(cd)),
        max(0, int(attrs["req_int"]) - math.floor(ci)),
    )


def _repair_ws1_travel_allocs(
    res: dict,
    bp: v4.V3Blueprint,
    tier: str,
    items: list[v4.v2_mod.LiteralItem],
    jewels: Sequence[je.Jewel],
    disc_nodes: Sequence[str],
    eff_nodes: dict[str, dict],
    geom: je.PassiveTreeGeometry,
    *,
    ws2_list: list[str] | None,
    ws1_list: list[str] | None,
    amulet_anoint: str | None,
) -> dict | None:
    if _ws1_attr_shortfalls(res, bp, items, jewels, disc_nodes, eff_nodes, geom) == (0, 0, 0):
        return res
    ws2_set = set(res.get("weapon_set_2_nodes") or ())
    tmap = dict(res["travel_allocs"])
    for _ in range(12):
        short_s, short_d, short_i = _ws1_attr_shortfalls(
            res, bp, items, jewels, disc_nodes, eff_nodes, geom, tmap_override=tmap
        )
        if short_s == 0 and short_d == 0 and short_i == 0:
            break
        shared_str = [n for n in sorted(tmap, key=int) if tmap[n] == "str" and n not in ws2_set]
        if short_d > 0 and shared_str:
            tmap[shared_str[0]] = "dex"
        elif short_i > 0 and shared_str:
            tmap[shared_str[0]] = "int"
        else:
            break
    if tmap == res["travel_allocs"]:
        return None
    if _ws1_attr_shortfalls(res, bp, items, jewels, disc_nodes, eff_nodes, geom, tmap_override=tmap) != (0, 0, 0):
        return None
    try:
        repaired = v4.simulate_v3_build_tier(
            bp,
            tier,
            fixed_alloc_nodes=res["alloc_nodes"],
            travel_allocs_override=tmap,
            ws2_nodes_override=ws2_list,
            ws1_nodes_override=ws1_list,
            items_override=items,
            jewel_loadout=jewels,
            disconnected_nodes=disc_nodes,
            amulet_anoint=amulet_anoint,
            enforce_price_cap=True,
        )
    except (ValueError, AssertionError):
        return None
    if _ws1_attr_shortfalls(repaired, bp, items, jewels, disc_nodes, eff_nodes, geom) != (0, 0, 0):
        return None
    return repaired


def _score_maa_sim_notable(nid: str, eff_nodes: dict[str, dict], *, has_blood_magic: bool = True) -> float:
    """Simulator-grounded notable score on the exact same scale as `_proxy_score_jewel`."""
    if str(nid) not in eff_nodes:
        return -1e9
    prof, parsed_map = _maa_tree_parsed(has_blood_magic)
    pnode = parsed_map.get(str(nid))
    if (
        pnode is not None
        and pnode.kind == "notable"
        and TA.classify_node_relevance(pnode, prof, node_id=str(nid)).status == "architectural_miss"
    ):
        return -1e6
    return v4.score_maa_notable_utility(str(nid), eff_nodes, has_blood_magic=has_blood_magic)


def _proxy_score_jewel(
    jewel: je.Jewel,
    disc_nodes: Sequence[str],
    alloc_set: set[str],
    eff_nodes: dict[str, dict],
    geom: je.PassiveTreeGeometry,
    *,
    has_blood_magic: bool,
    amulet_anoint_nid: str | None,
) -> float:
    """Fast analytical proxy score to pre-rank candidates per socket across all 9 jewel families."""
    if isinstance(jewel, je.PrismOfBeliefJewel):
        sk = je.canonicalize_poe2_skill_name(jewel.skill_name)
        return {"Worldcutter": 18.0, "Cyclone": 5.5, "Sandblast": 4.5, "Infernal Cry": 3.5}.get(
            sk, 2.0
        ) * jewel.level_bonus
    if isinstance(jewel, je.FromNothingJewel):
        return (
            -10.0
            if not disc_nodes
            else sum(_score_maa_sim_notable(n, eff_nodes, has_blood_magic=has_blood_magic) - 5.0 for n in disc_nodes)
        )
    if isinstance(jewel, je.ControlledMetamorphosisJewel):
        if not disc_nodes:
            return -10.0
        return (
            sum(_score_maa_sim_notable(n, eff_nodes, has_blood_magic=has_blood_magic) - 5.0 for n in disc_nodes)
            - abs(jewel.all_ele_res_penalty) * 0.25
        )
    if isinstance(jewel, je.MegalomaniacJewel):
        meval = je.evaluate_megalomaniac(jewel, alloc_set, geom, amulet_anoint=amulet_anoint_nid)
        return sum(
            _score_maa_sim_notable(nid, eff_nodes, has_blood_magic=has_blood_magic) for nid in meval.newly_granted_nids
        )
    if isinstance(jewel, je.FleshCrucibleJewel):
        ks = geom.canonical_keystone_name(jewel.keystone_name)
        ks_val = {
            "Iron Reflexes": 3.5,
            "Glancing Blows": 3.0,
            "Blood Magic": (0.0 if has_blood_magic else 8.0),
            "Crimson Assault": -2.0,
        }.get(ks, -15.0)
        pen_cost = {
            "less_mana": (0.0 if has_blood_magic else 20.0),
            "less_defences": 12.0,
            "less_life": 25.0,
            "less_damage": 40.0,
            "less_ms": 15.0,
            "less_spirit": 30.0,
        }.get(jewel.penalty_type, 20.0) * (jewel.penalty_pct / 15.0)
        return ks_val - pen_cost

    st_acc: dict[str, float] = {k: 0.0 for k in v4.parse_v3_passive_stats([], eff_nodes)[0]}
    ex_acc: dict[str, float] = {}
    if jewel.corrupt_implicit is not None:
        v4._apply_jewel_stat_delta(st_acc, ex_acc, jewel.corrupt_implicit.key, jewel.corrupt_implicit.value)
    if isinstance(jewel, je.StandardRareJewel):
        for m in jewel.mods:
            v4._apply_jewel_stat_delta(st_acc, ex_acc, m.stat_key, m.value)
    elif isinstance(jewel, je.HeartOfTheWellJewel):
        for k, v in je.evaluate_heart_of_the_well(jewel).items():
            v4._apply_jewel_stat_delta(st_acc, ex_acc, k, v)
    elif isinstance(jewel, je.AgainstTheDarknessJewel):
        for k, v in je.evaluate_against_the_darkness(jewel, alloc_set, geom).stat_totals.items():
            v4._apply_jewel_stat_delta(st_acc, ex_acc, k, v)
    elif isinstance(jewel, je.TimeLostJewel):

        def _ns(nid: str) -> dict[str, float]:
            s1, _ = v4.parse_v3_passive_stats([nid], eff_nodes, is_dw=False)
            return {k: v for k, v in s1.items() if abs(v) > 1e-9}

        for k, v in je.evaluate_time_lost_effects(jewel, alloc_set, geom, _ns).total_stat_deltas.items():
            v4._apply_jewel_stat_delta(st_acc, ex_acc, k, v)
    return (
        st_acc["inc_crit_dmg"] * 0.48
        + st_acc["inc_crit"] * 0.25
        + (st_acc["inc_as"] + st_acc["inc_skill_speed"] + ex_acc.get("boss_only_as", 0.0)) * 2.5
        + (
            st_acc["inc_attack"]
            + st_acc["inc_melee"]
            + st_acc["inc_sword"]
            + st_acc["inc_phys"]
            + st_acc["inc_generic_dmg"]
        )
        * 0.36
        + st_acc["inc_empowered"] * 0.32
        + st_acc["extra_chaos"] * 2.2
        + (st_acc["extra_fire_all"] + st_acc["extra_cold_all"] + st_acc["extra_light_all"]) * 1.4
        + st_acc["max_rage"] * (3.8 if has_blood_magic else 1.8)
        + st_acc["rage_on_melee_hit"] * 4.5
        + ex_acc.get("impale_magnitude_pct", 0.0) * 0.75
        + ex_acc.get("instant_leech_pct", 0.0) * (2.2 if has_blood_magic else 0.1)
        + ex_acc.get("flat_spirit", 0.0) * 0.45
        + st_acc["pct_life"] * 2.2
        + st_acc["flat_life"] * 0.08
        + st_acc["inc_life_leeched"] * 0.35
        + st_acc["warcry_cdr"] * 0.55
        + st_acc["inc_cdr"] * 0.55
        + st_acc["inc_ms"] * 0.45
        + st_acc["max_fire_res"] * 3.0
        + st_acc["str"] * 0.12
        + st_acc["pct_str"] * 1.1
        - (st_acc["life_cost_inc"] + st_acc["mana_cost_inc"]) * 0.55
    )


def _generate_maa_socket_candidates(
    tier: str,
    socket_nid: str,
    alloc_set: set[str],
    eff_nodes: dict[str, dict],
    geom: je.PassiveTreeGeometry,
    *,
    has_blood_magic: bool,
    amulet_anoint_nid: str | None,
    raw_ele_margin: float,
    raw_chaos_margin: float = 999.0,
    allow_disconnected: bool,
    max_disconnected_picks: int,
    max_droppable_leaves: int,
    beam_width: int,
    required_disconnected_nodes: frozenset[str] = frozenset(),
) -> list[_JewelCandidate]:
    """Generate deterministic, PoE2DB-verified, roll-policy-compliant candidates across all 9 jewel families."""
    budget = je.TIER_JEWEL_BUDGETS[tier]
    dump_stats = frozenset({"less_mana"}) if has_blood_magic else frozenset()
    raw_cands: list[tuple[je.Jewel, tuple[str, ...]]] = []

    def _add_if_legal(jw: je.Jewel, disc: tuple[str, ...] = ()) -> None:
        if isinstance(jw, je.StandardRareJewel) and v4.validate_standard_rare_jewel_poe2db(jw):
            return
        if RP.validate_jewel_roll_realism(jw, tier):
            return
        if not je.is_jewel_legal_for_tier(
            jw,
            tier,
            geom=geom,
            meta_skills=v4.MAA_META_SKILLS,
            meta_keystones=v4.MAA_META_KEYSTONES,
            build_dump_stats=dump_stats,
            meta_notables=v4.MAA_META_NOTABLES,
            good_notables=v4.MAA_GOOD_NOTABLES,
        ):
            return
        raw_cands.append((jw, disc))

    # 1. Standard Rare Jewels (STRICTLY <= 3 ideal mods + realistic roll caps via `TOH.realistic_roll_value`!)
    pool = je.load_standard_rare_jewel_pool()

    def _rmod(base_t: str, skey: str, atype: str) -> je.RareJewelMod:
        spec = pool[base_t][je.canonical_rare_jewel_stat_key(skey)]
        val = TOH.realistic_roll_value(spec.min_val, spec.max_val, tier, step=1.0)
        return je.RareJewelMod(skey, val, atype, v4.compute_rare_mod_roll_quality(base_t, skey, val))

    rare_templates: list[tuple[str, tuple[tuple[str, str], ...]]] = [
        ("Ruby", (("max_rage", "prefix"), ("inc_empowered", "prefix"), ("inc_crit_dmg", "suffix"))),
        ("Ruby", (("max_rage", "prefix"), ("inc_melee", "prefix"), ("inc_crit_dmg", "suffix"))),
        ("Ruby", (("max_rage", "prefix"), ("inc_empowered", "prefix"), ("inc_life_leeched", "suffix"))),
        ("Ruby", (("inc_melee", "prefix"), ("inc_empowered", "prefix"), ("inc_life_leeched", "suffix"))),
        ("Ruby", (("inc_empowered", "prefix"), ("inc_crit_dmg", "suffix"), ("inc_life_leeched", "suffix"))),
        ("Ruby", (("inc_sword", "prefix"), ("inc_crit_dmg", "suffix"), ("warcry_cdr", "suffix"))),
        ("Ruby", (("max_rage", "prefix"), ("inc_empowered", "prefix"), ("rage_on_melee_hit", "suffix"))),
        ("Emerald", (("inc_attack", "prefix"), ("inc_as", "suffix"), ("inc_crit_dmg", "suffix"))),
        ("Emerald", (("inc_attack", "prefix"), ("inc_acc", "prefix"), ("inc_crit_dmg", "suffix"))),
    ]
    for bt, specs in rare_templates:
        _add_if_legal(je.StandardRareJewel(bt, socket_nid, tuple(_rmod(bt, sk, at) for sk, at in specs)))

    # 2. Prism of Belief (strictly <= +2 Early-Late, +3 Chase-only via roll_policy!)
    max_prism = RP.PRISM_OF_BELIEF_MAX_LEVEL[tier]
    for sk_nm in ("Worldcutter", "Cyclone", "Sandblast"):
        for lv_b in range(1, max_prism + 1):
            _add_if_legal(je.PrismOfBeliefJewel(sk_nm, lv_b, socket_nid))

    # 3. Time-Lost Jewels (effect strictly <= 20% Early-Late / <= 22% Chase!)
    tl_eff = RP.TIME_LOST_EFFECT_CAP[tier]
    tl_cdb = TOH.realistic_roll_value(5.0, 9.0, tier, step=1.0)
    tl_imp = TOH.realistic_roll_value(1.0, 3.0, tier, step=1.0)
    tl_emp = TOH.realistic_roll_value(1.0, 3.0, tier, step=1.0)
    tl_as = TOH.realistic_roll_value(1.0, 2.0, tier, step=1.0)
    g_imp = je.TimeLostGrant(
        "impale_magnitude_pct", tl_imp, "prefix", "small", name="Shanking", mod_family="ImpaleEffect"
    )
    g_atk = je.TimeLostGrant("inc_attack", 2.0, "prefix", "small", name="Combat", mod_family="AttackDamage")
    g_mel = je.TimeLostGrant("inc_melee", 2.0, "prefix", "small", name="Clashing", mod_family="MeleeDamage")
    g_emp = je.TimeLostGrant(
        "inc_empowered", tl_emp, "prefix", "small", name="Empowering", mod_family="ExertedAttackDamage"
    )
    g_cdb = je.TimeLostGrant(
        "inc_crit_dmg", tl_cdb, "suffix", "notable", name="of Potency", mod_family="CriticalStrikeMultiplier"
    )
    g_mr = je.TimeLostGrant("max_rage", 1.0, "prefix", "notable", name="Angry", mod_family="MaximumRage")
    g_as = je.TimeLostGrant(
        "attack_speed", tl_as, "suffix", "notable", name="of Alacrity", mod_family="IncreasedAttackSpeed"
    )
    desc_life = je.TimeLostGrant(
        "pct_life",
        1.0,
        "prefix",
        "notable",
        name="Lightless",
        mod_family="AbyssRadiusJewelMod",
        description_match="1% increased maximum Life",
    )

    _add_if_legal(je.TimeLostJewel("Emerald", socket_nid, radius_tier="small", small_grants=(g_imp, g_atk)))
    _add_if_legal(
        je.TimeLostJewel("Emerald", socket_nid, radius_tier="small", small_grants=(g_imp,), notable_grants=(g_cdb,))
    )
    _add_if_legal(
        je.TimeLostJewel("Ruby", socket_nid, radius_tier="small", small_grants=(g_mel,), notable_grants=(g_cdb,))
    )
    _add_if_legal(
        je.TimeLostJewel(
            "Ruby",
            socket_nid,
            radius_tier="small",
            notable_effect_pct=tl_eff,
            notable_grants=(g_mr, g_cdb),
            small_grants=(g_emp,),
        )
    )
    _add_if_legal(
        je.TimeLostJewel(
            "Emerald",
            socket_nid,
            radius_tier="small",
            small_effect_pct=tl_eff,
            small_grants=(g_imp, g_atk),
            notable_grants=(g_cdb,),
        )
    )
    for rad in ("medium", "large"):
        _add_if_legal(
            je.TimeLostJewel(
                "Ruby",
                socket_nid,
                radius_tier=rad,
                small_effect_pct=(tl_eff if rad == "medium" else 0.0),
                notable_effect_pct=tl_eff,
                notable_grants=(g_mr,),
            )
        )
        _add_if_legal(
            je.TimeLostJewel(
                "Ruby", socket_nid, radius_tier=rad, notable_effect_pct=tl_eff, notable_grants=(g_mr, g_cdb)
            )
        )
        _add_if_legal(
            je.TimeLostJewel(
                "Emerald",
                socket_nid,
                radius_tier=rad,
                small_effect_pct=(tl_eff if rad == "medium" else 0.0),
                notable_effect_pct=tl_eff,
                small_grants=(g_imp,),
            )
        )
        _add_if_legal(
            je.TimeLostJewel(
                "Emerald",
                socket_nid,
                radius_tier=rad,
                notable_effect_pct=tl_eff,
                small_grants=(g_imp,),
                notable_grants=(g_as,),
            )
        )
        if tier in ("late", "chase"):
            _add_if_legal(
                je.TimeLostJewel(
                    "Diamond",
                    socket_nid,
                    radius_tier=rad,
                    small_effect_pct=(tl_eff if rad == "medium" else 0.0),
                    notable_effect_pct=tl_eff,
                    desecrated_mod=desc_life,
                )
            )

    # 4. Against the Darkness (roll values capped via `TOH.realistic_roll_value`)
    def _atd_roll(k: str) -> je.AgainstTheDarknessModRoll:
        sp = je.AGAINST_THE_DARKNESS_MODS[k]
        return je.AgainstTheDarknessModRoll(k, TOH.realistic_roll_value(sp.min_val, sp.max_val, tier, step=1.0))

    for k1, k2 in (
        ("small_flat_life", "small_chaos_res"),
        ("small_flat_life", "notable_spirit"),
        ("notable_extra_fire", "small_flat_life"),
        ("notable_extra_chaos", "small_flat_life"),
        ("notable_extra_fire", "notable_pct_str"),
        ("notable_extra_fire", "notable_max_fire_res"),
        ("notable_extra_fire", "notable_extra_chaos"),
        ("notable_extra_fire", "notable_extra_cold"),
        ("notable_extra_fire", "notable_spirit"),
        ("notable_extra_chaos", "notable_spirit"),
    ):
        _add_if_legal(je.AgainstTheDarknessJewel(socket_nid, (_atd_roll(k1), _atd_roll(k2))))

    # 5. Heart of the Well (strictly capped via `TOH.realistic_roll_value` -> <= 13%/11%/10%!)
    def _hw_p(k: str) -> je.HeartOfTheWellModRoll:
        sp = je.HEART_OF_THE_WELL_PREFIXES[k]
        return je.HeartOfTheWellModRoll(k, TOH.realistic_roll_value(sp.min_val, sp.max_val, tier, step=1.0))

    def _hw_s(k: str) -> je.HeartOfTheWellModRoll:
        sp = je.HEART_OF_THE_WELL_SUFFIXES[k]
        return je.HeartOfTheWellModRoll(k, TOH.realistic_roll_value(sp.min_val, sp.max_val, tier, step=1.0))

    for p_pair, s_pair in (
        (("armour_body_armour", "aggravate_bleeding_chance"), ("life_regen_rate", "bleed_chance")),
        (("attack_speed_presence", "armour_body_armour"), ("life_regen_rate", "damaging_ailments_faster")),
        (("attack_speed_presence", "armour_body_armour"), ("crit_damage_bonus", "life_regen_rate")),
        (("extra_fire", "armour_body_armour"), ("crit_damage_bonus", "damaging_ailments_faster")),
        (("attack_speed_presence", "extra_fire"), ("crit_damage_bonus", "life_regen_rate")),
        (("attack_speed_presence", "instant_leech"), ("crit_damage_bonus", "damaging_ailments_faster")),
        (("attack_speed_presence", "instant_leech"), ("crit_damage_bonus", "life_regen_rate")),
        (("attack_speed_presence", "instant_leech"), ("crit_damage_bonus", "attack_speed")),
        (("extra_fire", "instant_leech"), ("crit_damage_bonus", "life_regen_rate")),
        (("extra_fire", "instant_leech"), ("crit_damage_bonus", "attack_speed")),
        (("attack_speed_presence", "extra_fire"), ("crit_damage_bonus", "attack_speed")),
        (("attack_speed_presence", "skill_speed"), ("crit_damage_bonus", "attack_speed")),
        (("extra_fire", "extra_chaos"), ("crit_damage_bonus", "attack_speed")),
        (("extra_fire", "extra_chaos"), ("crit_damage_bonus", "life_regen_rate")),
        (("attack_speed_presence", "extra_fire"), ("crit_damage_bonus", "rage_on_melee_hit")),
    ):
        _add_if_legal(
            je.HeartOfTheWellJewel(
                socket_nid,
                prefixes=(_hw_p(p_pair[0]), _hw_p(p_pair[1])),
                suffixes=(_hw_s(s_pair[0]), _hw_s(s_pair[1])),
            )
        )

    # 6. Megalomaniac (honestly priced + tier-scarcity gated: Early <= 1 useful, Mid <= 2, Late/Chase <= 3)
    max_useful_mega = v4.MAA_MEGALOMANIAC_MAX_USEFUL_BY_TIER.get(tier, 3)
    if max_useful_mega >= 2:
        anoint_pool: list[tuple[float, str, str]] = []
        for nid, nobj in geom.anointable_notables.items():
            if nid in alloc_set or (amulet_anoint_nid and nid == amulet_anoint_nid):
                continue
            nst, _ = v4.parse_v3_passive_stats([nid], eff_nodes)
            if has_blood_magic and nst.get("chaos_res", 0.0) < 0.0 and raw_chaos_margin + nst["chaos_res"] < 0.0:
                continue
            min_e_res = min(nst.get("fire_res", 0.0), nst.get("cold_res", 0.0), nst.get("light_res", 0.0))
            if min_e_res < 0.0 and raw_ele_margin + min_e_res < 0.0:
                continue
            sc = _score_maa_sim_notable(nid, eff_nodes, has_blood_magic=has_blood_magic)
            if sc >= 8.0:
                anoint_pool.append((sc, nid, str(nobj["name"])))
        anoint_pool.sort(key=lambda x: (-x[0], int(x[1])))
        top_nids = [nid for _, nid, _ in anoint_pool[:12]]
        meta_nids = {
            geom.resolve_anointable_notable_nid(nm)
            for nm in v4.MAA_META_NOTABLES
            if nm in geom.anointable_notable_names and nm not in geom.ambiguous_anointable_notable_names
        }
        good_only_nids = [nid for _, nid, _ in anoint_pool if nid not in meta_nids][:8]
        mega_pool = list(dict.fromkeys(top_nids[:4] + good_only_nids[:4] + top_nids[4:8] + good_only_nids[4:6]))
        for pair in itertools.combinations(mega_pool[:10], 2):
            _add_if_legal(je.MegalomaniacJewel(pair, socket_nid))
        if max_useful_mega >= 3:
            for tri in itertools.combinations(mega_pool[:8], 3):
                _add_if_legal(je.MegalomaniacJewel(tri, socket_nid))

    # 7. Flesh Crucible (penalty roll capped via `TOH.realistic_roll_value(..., higher_is_better=False)`)
    fc_pen_types: tuple[str, ...] = ("less_mana", "less_defences") if has_blood_magic else ("less_defences", "less_ms")
    for ks_nm in ("Iron Reflexes", "Glancing Blows"):
        for pt in fc_pen_types:
            lo, hi = je.FLESH_CRUCIBLE_PENALTIES[pt]
            pen_v = TOH.realistic_roll_value(lo, hi, tier, higher_is_better=False, step=1.0)
            _add_if_legal(je.FleshCrucibleJewel(ks_nm, pt, pen_v, socket_nid))  # type: ignore[arg-type]

    # 8 & 9. From Nothing & Controlled Metamorphosis
    eff_max_disc = min(max_disconnected_picks, max_droppable_leaves) if allow_disconnected else 0
    if eff_max_disc >= 1:
        fn_ranked: list[tuple[float, str, tuple[str, ...]]] = []
        for ks_nm in sorted(geom.keystone_name_to_nid):
            jw_fn = je.FromNothingJewel(ks_nm, socket_nid)
            if not je.is_jewel_legal_for_tier(jw_fn, tier, geom=geom, meta_keystones=v4.MAA_META_KEYSTONES):
                continue
            cand_nodes = [
                nid
                for nid in sorted(geom.from_nothing_allocatable(ks_nm), key=int)
                if nid not in alloc_set and (amulet_anoint_nid is None or nid != amulet_anoint_nid)
            ]
            scored_n = sorted(
                ((_score_maa_sim_notable(nid, eff_nodes, has_blood_magic=has_blood_magic), nid) for nid in cand_nodes),
                key=lambda x: (-x[0], int(x[1])),
            )
            good_picks = [(sc, nid) for sc, nid in scored_n if sc > 6.0][:eff_max_disc]
            if good_picks:
                fn_ranked.append((sum(sc - 5.0 for sc, _ in good_picks), ks_nm, tuple(nid for _, nid in good_picks)))
            if required_disconnected_nodes:
                req_in_ks = sorted(required_disconnected_nodes & set(cand_nodes), key=int)
                if req_in_ks and len(req_in_ks) <= eff_max_disc:
                    _add_if_legal(jw_fn, tuple(req_in_ks))
                    extra_good = [nid for _, nid in good_picks if nid not in req_in_ks]
                    for extra_k in range(1, min(len(extra_good), eff_max_disc - len(req_in_ks)) + 1):
                        _add_if_legal(jw_fn, tuple(sorted(req_in_ks + extra_good[:extra_k], key=int)))
        fn_ranked.sort(key=lambda x: (-x[0], x[1]))
        for _, ks_nm, picks in fn_ranked[:6]:
            for k_cnt in range(1, len(picks) + 1):
                _add_if_legal(je.FromNothingJewel(ks_nm, socket_nid), tuple(sorted(picks[:k_cnt], key=int)))

        cm_lo, cm_hi = je.CONTROLLED_METAMORPHOSIS_ELE_RES_RANGE
        cm_best_pen = TOH.realistic_roll_value(cm_lo, cm_hi, tier, step=1.0)
        cm_pens = [
            p for p in (-18.0, -15.0, -12.0, cm_best_pen) if p <= cm_best_pen + 1e-9 and raw_ele_margin + p >= 0.0
        ]
        if cm_pens:
            cm_ranked: list[tuple[float, str, float, tuple[str, ...]]] = []
            for r_nm in je.CONTROLLED_METAMORPHOSIS_BASE_RINGS:
                ring_nodes = [
                    nid
                    for nid in sorted(geom.controlled_metamorphosis_allocatable(socket_nid, r_nm), key=int)
                    if nid not in alloc_set and (amulet_anoint_nid is None or nid != amulet_anoint_nid)
                ]
                scored_n = sorted(
                    (
                        (_score_maa_sim_notable(nid, eff_nodes, has_blood_magic=has_blood_magic), nid)
                        for nid in ring_nodes
                    ),
                    key=lambda x: (-x[0], int(x[1])),
                )
                good_picks = [(sc, nid) for sc, nid in scored_n if sc > 6.0][:eff_max_disc]
                req_in_ring = (
                    sorted(required_disconnected_nodes & set(ring_nodes), key=int)
                    if required_disconnected_nodes
                    else []
                )
                if not good_picks and not req_in_ring:
                    continue
                for pen in cm_pens:
                    jw_cm = je.ControlledMetamorphosisJewel(r_nm, socket_nid, all_ele_res_penalty=pen)
                    if not RP.validate_jewel_roll_realism(jw_cm, tier) and je.is_jewel_legal_for_tier(
                        jw_cm, tier, geom=geom
                    ):
                        if good_picks:
                            cm_ranked.append(
                                (
                                    sum(sc - 5.0 for sc, _ in good_picks) - abs(pen) * 0.25,
                                    r_nm,
                                    pen,
                                    tuple(nid for _, nid in good_picks),
                                )
                            )
                        if req_in_ring and len(req_in_ring) <= eff_max_disc:
                            _add_if_legal(jw_cm, tuple(req_in_ring))
                            extra_good = [nid for _, nid in good_picks if nid not in req_in_ring]
                            for extra_k in range(1, min(len(extra_good), eff_max_disc - len(req_in_ring)) + 1):
                                _add_if_legal(jw_cm, tuple(sorted(req_in_ring + extra_good[:extra_k], key=int)))
                        break
            cm_ranked.sort(key=lambda x: (-x[0], x[1]))
            for _, r_nm, pen, picks in cm_ranked[:4]:
                for k_cnt in range(1, len(picks) + 1):
                    _add_if_legal(
                        je.ControlledMetamorphosisJewel(r_nm, socket_nid, all_ele_res_penalty=pen),
                        tuple(sorted(picks[:k_cnt], key=int)),
                    )

    scored_by_fam: dict[str, list[_JewelCandidate]] = {}
    seen_keys: set[tuple[str, tuple[str, ...]]] = set()
    for jw, disc in raw_cands:
        key = (json.dumps(v4.serialize_jewel(jw), sort_keys=True), disc)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        price = je.estimate_jewel_price_div(
            jw,
            geom=geom,
            meta_skills=v4.MAA_META_SKILLS,
            meta_keystones=v4.MAA_META_KEYSTONES,
            build_dump_stats=dump_stats,
            meta_notables=v4.MAA_META_NOTABLES,
            good_notables=v4.MAA_GOOD_NOTABLES,
        )
        if price > budget.max_single_div:
            continue
        psc = _proxy_score_jewel(
            jw, disc, alloc_set, eff_nodes, geom, has_blood_magic=has_blood_magic, amulet_anoint_nid=amulet_anoint_nid
        )
        scored_by_fam.setdefault(jw.family, []).append(_JewelCandidate(jw, disc, price, psc))

    out: list[_JewelCandidate] = []
    out_ids: set[int] = set()

    def _keep(c: _JewelCandidate) -> None:
        if id(c) not in out_ids:
            out_ids.add(id(c))
            out.append(c)

    for fam in sorted(scored_by_fam):
        scored_by_fam[fam].sort(key=lambda c: (-c.proxy_score, c.price_div))
        _keep(scored_by_fam[fam][0])
        if len(scored_by_fam[fam]) > 1 and fam in (
            "heart_of_the_well",
            "time_lost",
            "standard_rare",
            "against_the_darkness",
        ):
            _keep(scored_by_fam[fam][1])
    all_rem = [c for fam, lst in scored_by_fam.items() for c in lst[1:]]
    all_rem.sort(key=lambda c: (-c.proxy_score, c.price_div))
    for c in all_rem:
        if len(out) >= max(beam_width, len(scored_by_fam)):
            break
        _keep(c)
    if required_disconnected_nodes:
        by_req_cov: dict[tuple[str, frozenset[str]], list[_JewelCandidate]] = {}
        for fam, lst in scored_by_fam.items():
            for c in lst:
                cov = frozenset(c.disconnected_nodes) & required_disconnected_nodes
                if cov:
                    by_req_cov.setdefault((fam, cov), []).append(c)
        for grp in by_req_cov.values():
            _keep(min(grp, key=lambda c: (-c.proxy_score, c.price_div)))
            _keep(min(grp, key=lambda c: (c.price_div, -c.proxy_score)))
    out.sort(key=lambda c: (-c.proxy_score, c.price_div))
    return out


def optimize_maa_jewels(
    tier: str,
    bp: v4.V3Blueprint,
    base_alloc_nodes: Sequence[str],
    *,
    items_override: list[v4.v2_mod.LiteralItem] | None = None,
    ws2_nodes: Sequence[str] | None = None,
    ws1_nodes: Sequence[str] | None = None,
    prior_stage_nodes: Iterable[str] | None = None,
    prior_disconnected_nodes: Iterable[str] | None = None,
    prior_ws1_nodes: Iterable[str] | None = None,
    prior_travel_allocs: dict[str, str] | None = None,
    respec_transition: str | None = None,
    amulet_anoint: str | None = None,
    allow_disconnected: bool = True,
    max_disconnected_picks: int = 3,
    beam_width_per_socket: int = 9,
    max_evals: int | None = None,
    enforce_survivability_floors: bool = True,
    pool: concurrent.futures.ProcessPoolExecutor | None = None,
) -> MAAJewelOptimizationResult:
    """Deterministically optimize MAA jewel loadouts across all 9 families under exact PoE2 1.0 gates."""
    geom = je.get_default_geometry()
    budget = je.TIER_JEWEL_BUDGETS.get(tier)
    if budget is None:
        raise ValueError(f"Unknown MAA tier {tier!r}; expected one of {sorted(je.TIER_JEWEL_BUDGETS)}")

    root_node = v4.v2sim.CLASS_START_NODE[bp.class_name]
    tg = v4.TreeGraph(bp.class_name, ascendancy_id=bp.asc_id, asc_nodes=bp.asc_nodes, roots=[root_node])
    eff_nodes = tg.eff_nodes
    alloc_base = sorted({str(n) for n in base_alloc_nodes}, key=int)
    alloc_set = set(alloc_base)
    sockets = [n for n in alloc_base if geom.is_regular_jewel_socket(n)]
    if not sockets:
        raise ValueError(f"No allocated regular jewel sockets in base_alloc_nodes for tier={tier!r}")

    items = (
        list(items_override)
        if items_override is not None
        else v4s.build_maa_tier_items(tier, use_cloak=True, use_soul_tether=False)
    )
    non_jwl_items = [it for it in items if not it.slot.startswith("Jewel")]
    agg = v4.v3items.aggregate_v3_loadout(non_jwl_items, weapon_attr_red_pct=bp.weapon_attr_red_pct)
    gg = agg["global"]
    ele_res_pen = 45.0  # Strictly -45% Ele Res across ALL 4 tiers (0 Expedition Boons!)
    base_st, _ = v4.parse_v3_passive_stats(
        alloc_base, eff_nodes, anoint_node=bp.anoint_node, is_dw=(bp.weapon_mode == "crit_dw")
    )
    raw_ele_margin = min(
        base_st["fire_res"] + gg.get("fire_res", 0.0) - ele_res_pen - 75.0,
        base_st["cold_res"] + gg.get("cold_res", 0.0) - ele_res_pen - 75.0,
        base_st["light_res"] + gg.get("light_res", 0.0) - ele_res_pen - 75.0,
    )
    has_blood_magic = (bp.armor_mode == "armour_bp") and (tier != "early")
    raw_chaos_margin = base_st["chaos_res"] + gg.get("chaos_res", 0.0) - 86.0 if has_blood_magic else 999.0
    if amulet_anoint is not None:
        eff_anoint_nid = geom.resolve_anointable_notable_nid(amulet_anoint) if str(amulet_anoint).strip() else None
    else:
        am_it = next((it for it in items if it.slot == "Amulet1"), None)
        lit_an = (am_it.anoint_name or "").strip() if am_it is not None else ""
        eff_anoint_nid = (
            geom.resolve_anointable_notable_nid(lit_an) if lit_an else (bp.anoint_node if am_it is None else None)
        )

    prior_disc_req: set[str] = {str(n) for n in (prior_disconnected_nodes or ())} - alloc_set
    ws2_list = list(ws2_nodes) if ws2_nodes is not None else None
    ws1_list = list(ws1_nodes) if ws1_nodes is not None else None
    ws1_attach = (
        {nb for u in (ws1_list or ()) for nb in tg.adj.get(u, ()) if nb in (alloc_set - set(ws2_list or ()))}
        if ws1_list
        else set()
    )
    protected = (
        set(sockets)
        | set(ws2_list or ())
        | ws1_attach
        | ({"39085"} if has_blood_magic else set())
        | {str(n) for n in (prior_stage_nodes or ())}
    )
    max_droppable = 0
    for k_try in range(1, max_disconnected_picks + 1):
        if _trim_leaves_for_disconnected(alloc_base, k_try, root_node, tg, protected) is not None:
            max_droppable = k_try
        else:
            break

    if prior_disc_req:
        req_sorted = sorted(prior_disc_req, key=int)
        if not allow_disconnected:
            raise RuntimeError(f"Required prior_disconnected_nodes {req_sorted} unreachable (allow_disconnected=False)")
        if len(prior_disc_req) > min(max_disconnected_picks, max_droppable):
            raise RuntimeError(f"Required prior_disconnected_nodes {req_sorted} exceed available disconnected budget")

    per_socket_cands = [
        _generate_maa_socket_candidates(
            tier,
            sid,
            alloc_set,
            eff_nodes,
            geom,
            has_blood_magic=has_blood_magic,
            amulet_anoint_nid=eff_anoint_nid,
            raw_ele_margin=raw_ele_margin,
            raw_chaos_margin=raw_chaos_margin,
            allow_disconnected=allow_disconnected,
            max_disconnected_picks=max_disconnected_picks,
            max_droppable_leaves=max_droppable,
            beam_width=beam_width_per_socket,
            required_disconnected_nodes=frozenset(prior_disc_req),
        )
        for sid in sockets
    ]
    if prior_disc_req:
        covered = {n for cands in per_socket_cands for c in cands for n in c.disconnected_nodes}
        unreachable = sorted(prior_disc_req - covered, key=int)
        if unreachable:
            raise RuntimeError(f"Required prior_disconnected_nodes {unreachable} unreachable for tier={tier!r}")

    cheapest_rares = [
        min(
            (c for c in cands if c.jewel.family == "standard_rare"),
            key=lambda c: (c.price_div, -c.proxy_score),
            default=cands[0],
        )
        for cands in per_socket_cands
    ]

    k_comb = 8 if len(sockets) <= 2 else 7
    beam_lists: list[list[_JewelCandidate]] = []
    for idx_s, cands in enumerate(per_socket_cands):
        # Guarantee family diversity in `beam_lists` so multi-family combinations (e.g. Prism + HotW + Time-Lost)
        # are ALWAYS explored rather than crowded out by a single family.
        sub_b: list[_JewelCandidate] = []
        seen_b: set[int] = set()
        seen_fams: set[str] = set()
        for c in cands:
            if c.jewel.family not in seen_fams:
                seen_fams.add(c.jewel.family)
                sub_b.append(c)
                seen_b.add(id(c))
        for c in cands:
            if len(sub_b) >= max(k_comb, len(seen_fams)):
                break
            if id(c) not in seen_b:
                sub_b.append(c)
                seen_b.add(id(c))
        if prior_disc_req:
            for c in cands:
                if (set(c.disconnected_nodes) & prior_disc_req) and id(c) not in seen_b:
                    sub_b.append(c)
                    seen_b.add(id(c))
            if id(cheapest_rares[idx_s]) not in seen_b:
                sub_b.append(cheapest_rares[idx_s])
        beam_lists.append(sub_b)

    combo_queue: list[tuple[float, float, tuple[_JewelCandidate, ...]]] = []
    for combo in itertools.product(*beam_lists):
        tot_p = round(sum(c.price_div for c in combo), 2)
        if tot_p > budget.max_total_div:
            continue
        fam_cnt: dict[str, int] = {}
        ok_lim = True
        for c in combo:
            if c.jewel.unique_limit is not None:
                fam_cnt[c.jewel.family] = fam_cnt.get(c.jewel.family, 0) + 1
                if fam_cnt[c.jewel.family] > c.jewel.unique_limit:
                    ok_lim = False
                    break
        if not ok_lim:
            continue
        disc_union = sorted({n for c in combo for n in c.disconnected_nodes}, key=int)
        if len(disc_union) > max_droppable or (prior_disc_req and not prior_disc_req.issubset(set(disc_union))):
            continue
        combo_queue.append((sum(c.proxy_score for c in combo), -tot_p, combo))

    seen_combo_keys: set[tuple[str, ...]] = set()
    ordered_combos: list[tuple[_JewelCandidate, ...]] = []
    _SOCKET_SENSITIVE_FAMS = frozenset({"time_lost", "against_the_darkness", "controlled_metamorphosis"})

    def _enqueue(combo: tuple[_JewelCandidate, ...]) -> None:
        parts = []
        for c in combo:
            d_ser = v4.serialize_jewel(c.jewel)
            if c.jewel.family not in _SOCKET_SENSITIVE_FAMS:
                d_ser = {k: v for k, v in d_ser.items() if k != "socket_nid"}
            parts.append(json.dumps(d_ser, sort_keys=True) + "|" + ",".join(c.disconnected_nodes))
        ck = tuple(sorted(parts))
        if ck not in seen_combo_keys:
            seen_combo_keys.add(ck)
            ordered_combos.append(combo)

    combo_queue.sort(key=lambda x: (-x[0], -x[1]))
    eff_max_evals = max_evals if max_evals is not None else (16 if len(sockets) <= 2 else 18)
    rare_baseline = tuple(cheapest_rares)
    include_rare = (not prior_disc_req) and (round(sum(c.price_div for c in rare_baseline), 2) <= budget.max_total_div)
    q_cap = max(1, eff_max_evals - 1) if include_rare else eff_max_evals
    for _, _, combo in combo_queue:
        if len(ordered_combos) >= q_cap:
            break
        _enqueue(combo)
    if include_rare:
        _enqueue(rare_baseline)
    for _, _, combo in combo_queue:
        if len(ordered_combos) >= eff_max_evals:
            break
        _enqueue(combo)
    for fam_c in per_socket_cands[0]:
        if max_evals is not None and len(ordered_combos) >= max_evals:
            break
        if prior_disc_req and not prior_disc_req.issubset(set(fam_c.disconnected_nodes)):
            continue
        combo = (fam_c, *cheapest_rares[1:])
        if (
            round(sum(c.price_div for c in combo), 2) <= budget.max_total_div
            and len(fam_c.disconnected_nodes) <= max_droppable
        ):
            _enqueue(combo)

    if prior_disc_req and not ordered_combos:
        raise RuntimeError(f"Required prior_disconnected_nodes {sorted(prior_disc_req, key=int)} could not be covered")

    best_score = -1e18
    best_payload = None
    family_best: dict[str, dict[str, object]] = {}
    evaluated = 0
    reject_counts = {"sim_exc": 0, "ws1_attr": 0, "sustain": 0, "spirit": 0, "respec": 0, "floor": 0}
    sample_exc = ""
    prior_complete: set[str] | None = None
    if respec_transition is not None and prior_stage_nodes is not None:
        prior_complete = (
            {str(n) for n in prior_stage_nodes}
            | {str(n) for n in (prior_disconnected_nodes or ())}
            | {str(n) for n in (prior_ws1_nodes or ())}
        ) - {root_node}

    prepared: list[tuple[tuple[je.Jewel, ...], tuple[str, ...], list[str]]] = []
    for combo in ordered_combos:
        jewels_t = tuple(c.jewel for c in combo)
        disc_t = tuple(sorted({n for c in combo for n in c.disconnected_nodes}, key=int))
        if prior_disc_req and not prior_disc_req.issubset(set(disc_t)):
            continue
        trimmed = _trim_leaves_for_disconnected(alloc_base, len(disc_t), root_node, tg, protected)
        if trimmed is None:
            continue
        if prior_complete is not None and respec_transition is not None:
            cur_complete = (set(trimmed) | set(disc_t) | set(ws1_list or ())) - {root_node}
            lim_t = M.STAGE_RESPEC_LIMITS[M._canon_transition(respec_transition)]
            if lim_t is not None and len(prior_complete - cur_complete) > lim_t:
                reject_counts["respec"] += 1
                continue
        prepared.append((jewels_t, disc_t, trimmed))

    evaluated = len(prepared)
    if pool is not None and len(prepared) > 1:
        j_tasks = [
            (i, bp, tier, trimmed, ws2_list, ws1_list, items, jewels_t, disc_t, amulet_anoint)
            for i, (jewels_t, disc_t, trimmed) in enumerate(prepared)
        ]
        sim_results_par: list[tuple[dict | None, str]] = [(None, "")] * len(prepared)
        for i, _rk, r_out in pool.map(_eval_sim_worker, j_tasks):
            sim_results_par[i] = (r_out, "" if r_out is not None else "sim_exc")
    else:
        sim_results_par = []
        for jewels_t, disc_t, trimmed in prepared:
            try:
                r_seq = v4.simulate_v3_build_tier(
                    bp,
                    tier,
                    fixed_alloc_nodes=trimmed,
                    ws2_nodes_override=ws2_list,
                    ws1_nodes_override=ws1_list,
                    items_override=items,
                    jewel_loadout=jewels_t,
                    disconnected_nodes=disc_t,
                    amulet_anoint=amulet_anoint,
                    enforce_price_cap=True,
                )
                sim_results_par.append((r_seq, ""))
            except (ValueError, AssertionError) as exc:
                sim_results_par.append((None, str(exc)))

    for (jewels_t, disc_t, trimmed), (res_opt, exc_msg) in zip(prepared, sim_results_par, strict=True):
        if res_opt is None:
            reject_counts["sim_exc"] += 1
            if not sample_exc:
                sample_exc = exc_msg
            continue
        res = res_opt

        repaired = _repair_ws1_travel_allocs(
            res,
            bp,
            tier,
            items,
            jewels_t,
            disc_t,
            eff_nodes,
            geom,
            ws2_list=ws2_list,
            ws1_list=ws1_list,
            amulet_anoint=amulet_anoint,
        )
        if repaired is None:
            reject_counts["ws1_attr"] += 1
            continue
        res = repaired

        if not res["offense"]["sustain_detail"].get("sustain_ok", False):
            reject_counts["sustain"] += 1
            continue
        if res["spirit"]["used"] > res["spirit"]["total"]:
            reject_counts["spirit"] += 1
            continue
        if prior_complete is not None and respec_transition is not None:
            cur_complete = (set(res["alloc_nodes"]) | set(disc_t) | set(ws1_list or ())) - {root_node}
            cur_tmap = dict(res["travel_allocs"])
            for k_w1, v_w1 in (res.get("ws1_travel_allocs") or {}).items():
                cur_tmap[k_w1] = v_w1
            rep_c = M.measure_stage_respec(
                prior_complete,
                cur_complete,
                prior_travel_allocs if prior_travel_allocs is not None else None,
                cur_tmap if prior_travel_allocs is not None else None,
            )
            try:
                M.assert_stage_respec_legal(respec_transition, rep_c)
            except M.StageRespecError:
                reject_counts["respec"] += 1
                continue
        if enforce_survivability_floors and not meets_survivability_floors(res, tier):
            reject_counts["floor"] += 1
            continue

        sc = _maa_loadout_objective(res)
        tot_price = float(res["jewel_summary"]["total_price_div"])
        per_prices = tuple(float(p) for p in res["jewel_summary"]["per_jewel_prices"])
        for jw in jewels_t:
            prev_f = family_best.get(jw.family)
            if prev_f is None or sc > float(prev_f["objective_score"]):
                family_best[jw.family] = {
                    "objective_score": round(sc, 6),
                    "exp_steady_dps": res["offense"]["exp"]["steady_state_dps"],
                    "total_price_div": tot_price,
                    "jewels": [v4.serialize_jewel(j) for j in jewels_t],
                }
        if sc > best_score or (
            math.isclose(sc, best_score, rel_tol=1e-12) and best_payload is not None and tot_price < best_payload[4]
        ):
            best_score = sc
            best_payload = (jewels_t, disc_t, tuple(trimmed), res, tot_price, per_prices)

    if best_payload is None:
        raise RuntimeError(
            f"No legal MAA jewel loadout satisfied all hard acceptance gates for tier={tier!r} "
            f"(evaluated {evaluated} candidates across {len(sockets)} sockets, rejects={reject_counts}, sample_exc={sample_exc!r})"
        )

    w_jwl, w_disc, w_trim, w_res, w_price, w_pprices = best_payload
    return MAAJewelOptimizationResult(
        tier=tier,
        winning_jewels=w_jwl,
        disconnected_nodes=w_disc,
        trimmed_alloc_nodes=w_trim,
        sim_result=w_res,
        objective_score=round(best_score, 6),
        total_price_div=w_price,
        per_jewel_prices=w_pprices,
        evaluated_loadouts=evaluated,
        family_best_scores=family_best,
    )


# ---------------------------------------------------------------------------
# Full Production End-to-End MAA Optimizer (`sebbuild optimize maa`)
# ---------------------------------------------------------------------------

_MAA_ASC_FULL_12: tuple[str, ...] = (
    "34463",
    "50042",
    "8478",
    "32805",
    "49122",
    "45394",
    "30726",
    "1276",
    "57008",
    "27144",
    "34566",
    "49874",
)

_MAA_CURATED_ANOINTS: tuple[str, ...] = (
    "Greatsword",
    "Burning Strikes",
    "Honed Blade",
    "Direct Approach",
    "Deep Breathing",
    "Overwhelming Strike",
    "Hale Heart",
    "Relentless",
    "Brutal",
    "Heavy Blade",
    "Cruel Methods",
    "Beef",
    "Savagery",
    "Barbaric Strength",
    "Lust for Carnage",
    "Fast Metabolism",
    "Juggernaut",
    "Combat Prowess",
)


def _eval_rank_key(res: dict | None, tier: str) -> tuple[int, int, float]:
    """Strict feasibility-first ranking key: (sustain_and_spirit_ok, floors_ok, objective)."""
    if res is None:
        return (0, 0, -1e18)
    sus_ok = (
        1
        if (
            res["offense"]["sustain_detail"].get("sustain_ok", False)
            and res["spirit"]["used"] <= res["spirit"]["total"]
        )
        else 0
    )
    fl_ok = 1 if (sus_ok and meets_survivability_floors(res, tier)) else 0
    return (sus_ok, fl_ok, _maa_loadout_objective(res))


def _seed_sim_worker(args: tuple) -> tuple[str, str, tuple[int, int, float], list[str]]:
    """Top-level picklable worker for parallel Karui lesson + initial tree seed generation."""
    kl, tier, items, anoint_nm = args
    bp = _build_maa_base_blueprint(kl, is_v7=(tier in ("late", "chase")))
    r = v4.simulate_v3_build_tier(
        bp,
        tier,
        ws2_nodes_override=[],
        ws1_nodes_override=[],
        items_override=items,
        amulet_anoint=anoint_nm,
    )
    return kl, tier, _eval_rank_key(r, tier), list(r["alloc_nodes"])


def _eval_sim_worker(args: tuple) -> tuple[int, tuple[int, int, float], dict | None]:
    """Top-level picklable worker for parallel `ProcessPoolExecutor` candidate evaluation."""
    idx, bp, tier, alloc_nodes, ws2_nodes, ws1_nodes, items, jewels, disc_nodes, amulet_anoint = args
    try:
        r = v4.simulate_v3_build_tier(
            bp,
            tier,
            fixed_alloc_nodes=list(alloc_nodes),
            ws2_nodes_override=list(ws2_nodes) if ws2_nodes is not None else None,
            ws1_nodes_override=list(ws1_nodes) if ws1_nodes is not None else None,
            items_override=items,
            jewel_loadout=jewels,
            disconnected_nodes=disc_nodes,
            amulet_anoint=amulet_anoint,
            enforce_price_cap=bool(jewels),
        )
        return idx, _eval_rank_key(r, tier), r
    except (ValueError, AssertionError):
        return idx, (0, 0, -1e18), None


def _cleanup_non_travel_attrs(
    alloc_nodes: Sequence[str],
    budget: int,
    root: str,
    tg: v4.TreeGraph,
    *,
    has_blood_magic: bool,
    protected: set[str],
    prior_complete: set[str] | None = None,
    max_removals: int | None = None,
) -> list[str]:
    """Eliminate all dead-end, redundant-cycle, and 0-notable-subtree Attribute nodes while preserving budget."""
    cur = {str(n) for n in alloc_nodes}
    for _ in range(40):
        rep = audit_attribute_node_hygiene(cur, tg.adj, tg.eff_nodes, root=root)
        bad = [
            n
            for n in (list(rep.dead_end_attrs) + list(rep.redundant_attrs) + list(rep.zero_notable_sub_attrs))
            if n not in protected and n in cur
        ]
        if not bad:
            break
        dropped_any = False
        for bn in bad:
            trial = cur - {bn}
            if not verify_connected(trial, root, tg.adj):
                continue
            if (
                prior_complete is not None
                and max_removals is not None
                and len(prior_complete - (trial - {root})) > max_removals
            ):
                continue
            # Add highest-value adjacent non-Attribute node to keep exact passive budget
            adj_cands = [
                nb
                for u in trial
                for nb in tg.adj.get(u, ())
                if nb not in trial
                and nb != root
                and not _is_attr_node(nb, tg.eff_nodes)
                and not tg.eff_nodes.get(nb, {}).get("ascendancyId")
                and not tg.eff_nodes.get(nb, {}).get("isJewelSocket")
                and not tg.eff_nodes.get(nb, {}).get("isKeystone")
            ]
            if not adj_cands:
                continue
            best_add = max(
                set(adj_cands),
                key=lambda x: (_score_maa_passive_node(x, tg.eff_nodes, has_blood_magic=has_blood_magic), -int(x)),
            )
            cur = trial | {best_add}
            dropped_any = True
            break
        if not dropped_any:
            break
    assert len(cur) == budget, f"Cleanup changed passive budget: {len(cur)} != {budget}"
    assert verify_connected(cur, root, tg.adj), "Cleanup disconnected tree!"
    return sorted(cur, key=int)


def _grow_mid_from_early(
    early_alloc: Sequence[str],
    mid_budget: int,
    root: str,
    tg: v4.TreeGraph,
    *,
    mandatory_nodes: set[str],
) -> list[str]:
    """Deterministically grow Mid (`mid_budget` pts) from Early (`early_alloc`) adding `39085 Blood Magic` + top branches."""
    cur = {str(n) for n in early_alloc}
    # Shortest paths to any mandatory node not yet allocated (e.g. 39085 Blood Magic)
    for target in sorted(mandatory_nodes - cur, key=int):
        dist: dict[str, int] = {u: 0 for u in cur}
        parent: dict[str, str | None] = {u: None for u in cur}
        q = sorted(cur, key=int)
        for u in q:
            for nb in sorted(tg.adj.get(u, ()), key=int):
                if nb not in dist and nb != root and not tg.eff_nodes.get(nb, {}).get("ascendancyId"):
                    dist[nb] = dist[u] + 1
                    parent[nb] = u
                    q.append(nb)
        if target in dist:
            path: list[str] = []
            x: str | None = target
            while x is not None and x not in cur:
                path.append(x)
                x = parent[x]
            cur.update(path)

    # Fill remaining points up to `mid_budget` via highest-value Attribute-clean branches
    while len(cur) < mid_budget:
        rem = mid_budget - len(cur)
        dist = {u: 0 for u in cur}
        parent = {u: None for u in cur}
        q = sorted(cur, key=int)
        for u in q:
            if dist[u] >= min(5, rem):
                continue
            for nb in sorted(tg.adj.get(u, ()), key=int):
                if nb not in dist and nb != root and not tg.eff_nodes.get(nb, {}).get("ascendancyId"):
                    en = tg.eff_nodes.get(nb, {})
                    if en.get("isJewelSocket") or en.get("isKeystone"):
                        continue
                    dist[nb] = dist[u] + 1
                    parent[nb] = u
                    q.append(nb)
        best_path: list[str] | None = None
        best_ratio = -1e18
        for tgt, d_t in dist.items():
            if d_t <= 0 or d_t > rem:
                continue
            if _is_attr_node(tgt, tg.eff_nodes):
                continue
            path = []
            x = tgt
            while x is not None and x not in cur:
                path.append(x)
                x = parent[x]
            if not path or len(path) > rem:
                continue
            if any(_is_attr_node(p, tg.eff_nodes) for p in path) and not tg.eff_nodes.get(tgt, {}).get("isNotable"):
                continue
            if not audit_attribute_node_hygiene(cur | set(path), tg.adj, tg.eff_nodes, root=root).is_clean:
                continue
            val = sum(_score_maa_passive_node(p, tg.eff_nodes, has_blood_magic=True) for p in path)
            ratio = val / len(path)
            if ratio > best_ratio:
                best_ratio = ratio
                best_path = path
        if not best_path:
            break
        cur.update(best_path)

    if len(cur) > mid_budget:
        cur_list = prune_tree_monotonically(
            sorted(cur, key=int),
            mid_budget,
            root,
            tg,
            protected=set(mandatory_nodes) | {n for n in cur if tg.eff_nodes.get(n, {}).get("isJewelSocket")},
        )
        cur = set(cur_list)
    return _cleanup_non_travel_attrs(
        sorted(cur, key=int),
        mid_budget,
        root,
        tg,
        has_blood_magic=True,
        protected=set(mandatory_nodes) | {n for n in cur if tg.eff_nodes.get(n, {}).get("isJewelSocket")},
    )


def _collect_removable_twigs(
    alloc_set: set[str],
    root: str,
    tg: v4.TreeGraph,
    protected: set[str],
    *,
    has_blood_magic: bool,
    max_size: int = 4,
    limit: int = 16,
) -> list[tuple[float, tuple[str, ...]]]:
    """Collect lowest-value connected removable twigs of size 1..`max_size` keeping `alloc - twig` Attr-clean."""
    s_root = alloc_set | {root}
    seen: set[tuple[str, ...]] = set()
    twigs: list[tuple[float, tuple[str, ...]]] = []
    for u in sorted(alloc_set - protected, key=int):
        rem_g = s_root - {u}
        vis = {root}
        q = [root]
        for x in q:
            for nb in tg.adj.get(x, ()):
                if nb in rem_g and nb not in vis:
                    vis.add(nb)
                    q.append(nb)
        sub = (rem_g - vis) | {u}
        if not (1 <= len(sub) <= max_size) or (sub & protected):
            continue
        key_t = tuple(sorted(sub, key=int))
        if key_t in seen:
            continue
        seen.add(key_t)
        nxt = alloc_set - sub
        if not audit_attribute_node_hygiene(nxt, tg.adj, tg.eff_nodes, root=root).is_clean:
            continue
        avg_sc = sum(_score_maa_passive_node(x, tg.eff_nodes, has_blood_magic=has_blood_magic) for x in sub) / len(sub)
        twigs.append((avg_sc, key_t))
    twigs.sort(key=lambda kv: (kv[0], len(kv[1]), kv[1]))
    # Keep top lowest-value twigs per size bucket so sizes 1..max_size are all represented
    out: list[tuple[float, tuple[str, ...]]] = []
    per_sz: dict[int, int] = {}
    for avg_sc, tw in twigs:
        sz = len(tw)
        if per_sz.get(sz, 0) < max(3, limit // max_size):
            out.append((avg_sc, tw))
            per_sz[sz] = per_sz.get(sz, 0) + 1
        if len(out) >= limit:
            break
    return out


def _collect_add_paths(
    base_set: set[str],
    root: str,
    tg: v4.TreeGraph,
    *,
    has_blood_magic: bool,
    max_size: int = 4,
    limit: int = 24,
) -> list[tuple[float, tuple[str, ...]]]:
    """Collect highest-value Attribute-clean connected additions of size 1..`max_size`."""
    dist: dict[str, int] = {u: 0 for u in base_set}
    parent: dict[str, str | None] = {u: None for u in base_set}
    q = sorted(base_set, key=int)
    for u in q:
        du = dist[u]
        if du >= max_size:
            continue
        for nb in sorted(tg.adj.get(u, ()), key=int):
            if nb not in dist and nb != root:
                en = tg.eff_nodes.get(nb, {})
                if en.get("ascendancyId") or en.get("isJewelSocket") or en.get("isKeystone"):
                    continue
                dist[nb] = du + 1
                parent[nb] = u
                q.append(nb)

    cands: list[tuple[float, tuple[str, ...]]] = []
    seen: set[tuple[str, ...]] = set()
    for tgt, d_t in dist.items():
        if not (1 <= d_t <= max_size) or _is_attr_node(tgt, tg.eff_nodes):
            continue
        path: list[str] = []
        x: str | None = tgt
        while x is not None and x not in base_set:
            path.append(x)
            x = parent[x]
        if not path or len(path) > max_size:
            continue
        if any(_is_attr_node(p, tg.eff_nodes) for p in path) and not tg.eff_nodes.get(tgt, {}).get("isNotable"):
            continue
        pt = tuple(sorted(path, key=int))
        if pt in seen:
            continue
        seen.add(pt)
        if not audit_attribute_node_hygiene(base_set | set(pt), tg.adj, tg.eff_nodes, root=root).is_clean:
            continue
        avg_sc = sum(_score_maa_passive_node(p, tg.eff_nodes, has_blood_magic=has_blood_magic) for p in pt) / len(pt)
        if avg_sc > 0.0:
            cands.append((avg_sc, pt))
    cands.sort(key=lambda kv: (-kv[0], len(kv[1]), kv[1]))
    out: list[tuple[float, tuple[str, ...]]] = []
    per_sz: dict[int, int] = {}
    for avg_sc, pt in cands:
        sz = len(pt)
        if per_sz.get(sz, 0) < max(4, limit // max_size):
            out.append((avg_sc, pt))
            per_sz[sz] = per_sz.get(sz, 0) + 1
        if len(out) >= limit:
            break
    return out


def _optimize_maa_tier_tree(
    tier: str,
    bp: v4.V3Blueprint,
    seed_alloc: Sequence[str],
    items: list[v4.v2_mod.LiteralItem],
    tg: v4.TreeGraph,
    pool: concurrent.futures.ProcessPoolExecutor,
    *,
    root: str = "50986",
    amulet_anoint: str | None = None,
    prior_complete: set[str] | None = None,
    max_removals: int | None = None,
    extra_protected: Iterable[str] = (),
    max_passes: int = 4,
) -> tuple[list[str], dict]:
    """Parallel Attribute-hygiene-clean multi-pass branch/leaf swap optimizer under `_maa_loadout_objective`."""
    has_bm = (bp.armor_mode == "armour_bp") and (tier != "early")
    cur_alloc = sorted({str(n) for n in seed_alloc}, key=int)
    budget = len(cur_alloc)
    sockets = {n for n in cur_alloc if tg.eff_nodes.get(n, {}).get("isJewelSocket")}
    extra_prot_set = {str(n) for n in extra_protected}
    protected = (
        sockets
        | {n for n in cur_alloc if tg.eff_nodes.get(n, {}).get("isKeystone")}
        | ({"39085"} if has_bm else set())
        | (set(v4.MAA_WS2_DEAFENING_6) if bp.boss_all_ws2 else set())
        | extra_prot_set
    )
    cur_alloc = _cleanup_non_travel_attrs(
        cur_alloc,
        budget,
        root,
        tg,
        has_blood_magic=has_bm,
        protected=protected,
        prior_complete=prior_complete,
        max_removals=max_removals,
    )
    best_res = v4.simulate_v3_build_tier(
        bp,
        tier,
        fixed_alloc_nodes=cur_alloc,
        ws2_nodes_override=[],
        ws1_nodes_override=[],
        items_override=items,
        amulet_anoint=amulet_anoint,
    )
    best_key = _eval_rank_key(best_res, tier)

    for _pass in range(max_passes):
        cur_set = set(cur_alloc)
        prot_now = (
            {n for n in cur_set if tg.eff_nodes.get(n, {}).get("isJewelSocket")}
            | {n for n in cur_set if tg.eff_nodes.get(n, {}).get("isKeystone")}
            | ({"39085"} if has_bm else set())
            | (set(v4.MAA_WS2_DEAFENING_6) if bp.boss_all_ws2 else set())
            | extra_prot_set
        )
        twigs = _collect_removable_twigs(cur_set, root, tg, prot_now, has_blood_magic=has_bm, max_size=4, limit=16)
        adds = _collect_add_paths(cur_set, root, tg, has_blood_magic=has_bm, max_size=4, limit=24)

        cand_trees: list[list[str]] = []
        seen_t: set[tuple[str, ...]] = {tuple(cur_alloc)}
        for drop_sc, drop_tw in twigs:
            rem_set = cur_set - set(drop_tw)
            sz = len(drop_tw)
            for add_sc, add_pt in adds:
                if len(add_pt) != sz:
                    continue
                if set(add_pt) & rem_set:
                    continue
                nxt = rem_set | set(add_pt)
                if len(nxt) != budget:
                    continue
                if (
                    prior_complete is not None
                    and max_removals is not None
                    and len(prior_complete - (nxt - {root})) > max_removals
                ):
                    continue
                if not verify_connected(nxt, root, tg.adj):
                    continue
                if not audit_attribute_node_hygiene(nxt, tg.adj, tg.eff_nodes, root=root).is_clean:
                    continue
                kt = tuple(sorted(nxt, key=int))
                if kt not in seen_t:
                    seen_t.add(kt)
                    cand_trees.append(list(kt))
                if len(cand_trees) >= 48:
                    break
            if len(cand_trees) >= 48:
                break

        if not cand_trees:
            break
        tasks = [(i, bp, tier, ct, [], [], items, None, None, amulet_anoint) for i, ct in enumerate(cand_trees)]
        improved = False
        for idx, rk, r_out in pool.map(_eval_sim_worker, tasks):
            if r_out is not None and rk > best_key:
                best_key = rk
                best_res = r_out
                cur_alloc = cand_trees[idx]
                improved = True
        if not improved:
            break
    return cur_alloc, best_res


def _optimize_ws_split(
    tier: str,
    bp: v4.V3Blueprint,
    alloc_nodes: Sequence[str],
    items: list[v4.v2_mod.LiteralItem],
    tg: v4.TreeGraph,
    pool: concurrent.futures.ProcessPoolExecutor,
    *,
    root: str = "50986",
    amulet_anoint: str | None = None,
    candidate_sizes: Sequence[int] = (6, 8, 10, 12),
    must_include_ws1: Iterable[str] = (),
    prior_complete: set[str] | None = None,
    max_removals: int | None = None,
) -> tuple[list[str], list[str], dict]:
    """Search legal Weapon Set I (Clear + Pinpoint 49122) vs Weapon Set II (Boss) splits up to 30 pts."""
    has_bm = (bp.armor_mode == "armour_bp") and (tier != "early")
    js_set = {n for n in alloc_nodes if tg.eff_nodes.get(n, {}).get("isJewelSocket")}
    seed_ws1 = {str(n) for n in must_include_ws1}
    splits: list[tuple[list[str], list[str]]] = []
    for k_ws in candidate_sizes:
        if k_ws < len(seed_ws1 - set(alloc_nodes)):
            continue
        try:
            w1, w2 = find_connected_ws1_clear_split(
                alloc_nodes,
                k_ws,
                root,
                tg,
                js_set,
                set(v4.MAA_WS2_DEAFENING_6),
                has_blood_magic=has_bm,
                must_include_ws1=seed_ws1,
            )
        except (AssertionError, ValueError):
            continue
        if prior_complete is not None and max_removals is not None:
            cur_complete = (set(alloc_nodes) | set(w1)) - {root}
            if len(prior_complete - cur_complete) > max_removals:
                continue
        splits.append((w1, w2))
    assert splits, f"No legal Attribute-clean WS split found for tier={tier!r} (sizes={candidate_sizes})"

    bp_clr = dataclasses.replace(bp, clear_cyclone_ws1=True)
    tasks = [
        (i, bp_clr, tier, alloc_nodes, w2, w1, items, None, None, amulet_anoint) for i, (w1, w2) in enumerate(splits)
    ]
    best_idx = 0
    best_key = (0, 0, -1e18)
    best_res: dict | None = None
    for idx, rk, r_out in pool.map(_eval_sim_worker, tasks):
        if r_out is not None and rk > best_key:
            best_key = rk
            best_idx = idx
            best_res = r_out
    assert best_res is not None, f"All WS split candidates failed simulation for tier={tier!r}"
    return splits[best_idx][0], splits[best_idx][1], best_res


def _search_maa_anoint(
    tier: str,
    bp: v4.V3Blueprint,
    alloc_nodes: Sequence[str],
    ws2_nodes: Sequence[str],
    ws1_nodes: Sequence[str],
    items: list[v4.v2_mod.LiteralItem],
    pool: concurrent.futures.ProcessPoolExecutor,
    *,
    jewel_loadout: Sequence[je.Jewel] | None = None,
    disconnected_nodes: Sequence[str] | None = None,
) -> tuple[str, dict]:
    """Parallel amulet anoint search across top simulator-scored + curated PoE2 1.0 anointable notables."""
    geom = je.get_default_geometry()
    has_bm = (bp.armor_mode == "armour_bp") and (tier != "early")
    alloc_set = set(alloc_nodes) | set(disconnected_nodes or ())
    scored_top = sorted(
        (
            (_score_maa_sim_notable(nid, v4.RAW_NODES, has_blood_magic=has_bm), str(nd["name"]))
            for nid, nd in geom.anointable_notables.items()
            if nid not in alloc_set
        ),
        key=lambda kv: (-kv[0], kv[1]),
    )
    cand_names: list[str] = []
    seen: set[str] = set()
    for nm in list(_MAA_CURATED_ANOINTS) + [nm for _, nm in scored_top[:14]]:
        if nm in seen:
            continue
        try:
            nid = geom.resolve_anointable_notable_nid(nm)
        except (ValueError, KeyError):
            continue
        if nid in alloc_set:
            continue
        seen.add(nm)
        cand_names.append(str(geom.anointable_notables[nid]["name"]))

    tasks = [
        (i, bp, tier, alloc_nodes, ws2_nodes, ws1_nodes, items, jewel_loadout, disconnected_nodes, nm)
        for i, nm in enumerate(cand_names)
    ]
    best_nm = cand_names[0]
    best_key = (0, 0, -1e18)
    best_res: dict | None = None
    for idx, rk, r_out in pool.map(_eval_sim_worker, tasks):
        if r_out is not None and rk > best_key:
            best_key = rk
            best_nm = cand_names[idx]
            best_res = r_out
    assert best_res is not None, f"No legal amulet anoint found for tier={tier!r}"
    return best_nm, best_res


def _build_maa_base_blueprint(karui_lesson: str, *, is_v7: bool) -> v4.V3Blueprint:
    maa_v6 = next(b for b in v4.get_v3_blueprints() if b.key == "master_at_arms_blood_sand_sword")
    return dataclasses.replace(
        maa_v6,
        asc_nodes=list(_MAA_ASC_FULL_12),
        lucky_phys=False,
        use_malice_impale=True,
        use_her_decl=False,
        v7_maa_supports=is_v7,
        boss_all_ws2=True,
        cc2_dist_m=1.25,
        chase_use_atalui=False,
        karui_lesson=karui_lesson,
        clear_cyclone_ws1=True,
    )


def _optimize_single_tier(
    tier: str,
    karui_lesson: str,
    items: list[v4.v2_mod.LiteralItem],
    tg: v4.TreeGraph,
    pool: concurrent.futures.ProcessPoolExecutor,
    *,
    seed_alloc_override: Sequence[str] | None = None,
    early_anchor: dict | None = None,
    fixed_jewel_sockets: Sequence[str] | None = None,
) -> dict:
    """Full from-scratch optimization for one MAA tier (tree, supports, WS split, anoint, 9-family jewels, polish)."""
    t_start = time.time()
    is_v7 = tier in ("late", "chase")
    bp = _build_maa_base_blueprint(karui_lesson, is_v7=is_v7)
    root = "50986"
    anoint_init = "" if tier == "early" else "Greatsword"

    if tier == "mid" and early_anchor is not None:
        early_complete = (
            set(early_anchor["alloc_nodes"])
            | set(early_anchor.get("weapon_set_1_nodes") or ())
            | set(early_anchor.get("disconnected_nodes") or ())
        ) - {root}
        early_ws1_attach = {
            nb
            for u in (early_anchor.get("weapon_set_1_nodes") or ())
            for nb in tg.adj.get(u, ())
            if nb in set(early_anchor["alloc_nodes"])
        }
        mid_budget = M.stage_passive_budget("mid", bp.extra_passive_pts)
        seed_alloc = _grow_mid_from_early(
            early_anchor["alloc_nodes"],
            mid_budget,
            root,
            tg,
            mandatory_nodes={"39085"} | set(v4.MAA_WS2_DEAFENING_6) | early_ws1_attach,
        )
        max_rem_mid = 6  # Reserve >=4 of the 10-pt Early->Mid respec budget for travel flips & disconnected trims
    else:
        early_complete = None
        early_ws1_attach = set()
        max_rem_mid = None
        if seed_alloc_override is not None:
            seed_alloc = list(seed_alloc_override)
        else:
            seed_res = v4.simulate_v3_build_tier(
                bp,
                tier,
                fixed_jewel_sockets=fixed_jewel_sockets,
                ws2_nodes_override=[],
                ws1_nodes_override=[],
                items_override=items,
                amulet_anoint=anoint_init,
            )
            seed_alloc = list(seed_res["alloc_nodes"])

    # 1. Optimize connected Attribute-hygiene-clean tree (respecting Early->Mid respec cap on Mid!)
    opt_alloc, _ = _optimize_maa_tier_tree(
        tier,
        bp,
        seed_alloc,
        items,
        tg,
        pool,
        root=root,
        amulet_anoint=anoint_init,
        prior_complete=early_complete,
        max_removals=max_rem_mid,
        extra_protected=early_ws1_attach,
    )
    print(f"    [{tier}] 1/6 tree ({time.time() - t_start:.1f}s)", flush=True)

    # 2. Search Priority-1-verified supports (`search_maa_supports`, Lineage-unique!)
    win_sups, _ = search_maa_supports(
        tier,
        bp,
        opt_alloc,
        ws2_nodes=[],
        ws1_nodes=[],
        items_override=items,
        amulet_anoint=anoint_init,
        pool=pool,
    )
    print(f"    [{tier}] 2/6 supports ({time.time() - t_start:.1f}s)", flush=True)
    bp = dataclasses.replace(
        bp,
        wc_supports=win_sups["Worldcutter"],
        sb_supports=win_sups["Sandblast"],
        bb_supports=win_sups["Bloodied Blade"],
        ss_supports=win_sups["Sand Scour"],
        wb_supports=win_sups["War Banner"],
        chase_use_atalui=("Atalui's Bloodletting" in win_sups["Worldcutter"]),
    )

    # 3. Search Weapon Set I (Clear + Pinpoint 49122) vs Weapon Set II (Boss) split
    if tier == "early":
        ws_sizes = (6, 8, 10)
        must_ws1: Iterable[str] = ()
    elif tier == "mid" and early_anchor is not None:
        e_ws1 = list(early_anchor["weapon_set_1_nodes"])
        ws_sizes = tuple(sorted({len(e_ws1), min(12, len(e_ws1) + 2)}))
        must_ws1 = e_ws1
    else:
        ws_sizes = (8, 10, 12)
        must_ws1 = ()
    ws1, ws2, _ = _optimize_ws_split(
        tier,
        bp,
        opt_alloc,
        items,
        tg,
        pool,
        root=root,
        amulet_anoint=anoint_init,
        candidate_sizes=ws_sizes,
        must_include_ws1=must_ws1,
        prior_complete=early_complete,
        max_removals=max_rem_mid,
    )
    print(f"    [{tier}] 3/6 ws_split={len(ws1)} ({time.time() - t_start:.1f}s)", flush=True)

    # 4. Search Amulet Anoint (Mid/Late/Chase on Hinekora's Sight; Early stays un-anointed starter rare)
    if tier == "early":
        win_anoint = ""
    else:
        win_anoint, _ = _search_maa_anoint(tier, bp, opt_alloc, ws2, ws1, items, pool)
    print(f"    [{tier}] 4/6 anoint={win_anoint!r} ({time.time() - t_start:.1f}s)", flush=True)

    # 5. Full 9-family Jewel Optimization with hard survivability floor & complete-allocation respec gates
    opt_j = optimize_maa_jewels(
        tier,
        bp,
        opt_alloc,
        items_override=items,
        ws2_nodes=ws2,
        ws1_nodes=ws1,
        prior_stage_nodes=(early_anchor["alloc_nodes"] if (tier == "mid" and early_anchor is not None) else None),
        prior_disconnected_nodes=(
            early_anchor.get("disconnected_nodes") if (tier == "mid" and early_anchor is not None) else None
        ),
        prior_ws1_nodes=(early_anchor["weapon_set_1_nodes"] if (tier == "mid" and early_anchor is not None) else None),
        respec_transition=("Early → Mid" if (tier == "mid" and early_anchor is not None) else None),
        amulet_anoint=win_anoint,
        allow_disconnected=(tier != "early"),
        max_evals=(16 if tier in ("early", "mid") else 22),
        enforce_survivability_floors=True,
        pool=pool,
    )
    res_tier = opt_j.sim_result
    print(f"    [{tier}] 5/6 jewels ({time.time() - t_start:.1f}s)", flush=True)

    # 6. Post-jewel coordinate-ascent polish on supports & anoint (respecting hard survivability floors!)
    win_sups2, res_sup2 = search_maa_supports(
        tier,
        bp,
        res_tier["alloc_nodes"],
        ws2_nodes=ws2,
        ws1_nodes=ws1,
        items_override=items,
        jewel_loadout=opt_j.winning_jewels,
        disconnected_nodes=opt_j.disconnected_nodes,
        amulet_anoint=win_anoint,
        pool=pool,
    )
    if _eval_rank_key(res_sup2, tier) > _eval_rank_key(res_tier, tier) and meets_survivability_floors(res_sup2, tier):
        bp = dataclasses.replace(
            bp,
            wc_supports=win_sups2["Worldcutter"],
            sb_supports=win_sups2["Sandblast"],
            bb_supports=win_sups2["Bloodied Blade"],
            ss_supports=win_sups2["Sand Scour"],
            wb_supports=win_sups2["War Banner"],
            chase_use_atalui=("Atalui's Bloodletting" in win_sups2["Worldcutter"]),
        )
        res_tier = res_sup2

    if tier != "early":
        _win_an2, res_an2 = _search_maa_anoint(
            tier,
            bp,
            res_tier["alloc_nodes"],
            ws2,
            ws1,
            items,
            pool,
            jewel_loadout=opt_j.winning_jewels,
            disconnected_nodes=opt_j.disconnected_nodes,
        )
        if _eval_rank_key(res_an2, tier) > _eval_rank_key(res_tier, tier) and meets_survivability_floors(res_an2, tier):
            res_tier = res_an2

    assert_survivability_floors_met(res_tier, tier)
    d_t = res_tier["defenses"]
    print(
        f"  [{tier.upper():5s}] done in {time.time() - t_start:.1f}s | ttk={res_tier['offense']['exp']['eff_dps_32m']:,.0f} "
        f"st={res_tier['offense']['exp']['steady_state_dps']:,.0f} clr={res_tier['clearing']['pack_clear_dps']:,.0f} "
        f"life={d_t['life']:.0f} pmh={d_t['static_phys_mh']:.0f} emh={d_t['static_ele_mh']:.0f} "
        f"cmh={d_t['static_chaos_mh']:.0f} anoint={res_tier.get('anoint_name')!r} ws1={len(ws1)}",
        flush=True,
    )
    return res_tier


def main() -> None:
    """Full from-scratch production optimizer for MAA 2H Sword (`sebbuild optimize maa`).

    Zero dependency on preexisting winning JSON or scratch scripts: searches Karui lesson (`kaom` vs `rakiata`),
    Attribute-hygiene-clean trees, Priority-1 supports (`search_maa_supports`), Weapon Set I/II clear splits
    with `Weapon Mastery: Pinpoint (49122)`, Amulet anoints, 9-family jewels, and exact per-stage travel plans
    strictly obeying `core.mechanics.STAGE_RESPEC_LIMITS` and original unchanged `MAA_SURVIVABILITY_FLOORS`.
    """
    from sebbuild_poe2.maa_sword import builder as B

    t0 = time.time()
    build_ver = get_build_manifest("maa_sword_zh_tw").version
    max_workers = min(24, max(1, os.cpu_count() or 1))
    tg = v4.TreeGraph("Duelist", ascendancy_id="Duelist1", asc_nodes=list(_MAA_ASC_FULL_12), roots=["50986"])

    items_by_tier = {
        t: v4s.build_maa_tier_items(t, use_cloak=True, use_soul_tether=False) for t in ("early", "mid", "late", "chase")
    }

    # 1. Parallel Karui Lesson (`kaom` vs `rakiata`) comparison + initial tree seeding across all 4 tiers
    seed_tasks = [
        (kl, t, items_by_tier[t], "" if t == "early" else "Greatsword")
        for kl in ("kaom", "rakiata")
        for t in ("early", "mid", "late", "chase")
    ]
    karui_scores: dict[str, float] = {"kaom": 0.0, "rakiata": 0.0}
    seeds_by_kl: dict[tuple[str, str], list[str]] = {}
    with concurrent.futures.ProcessPoolExecutor(max_workers=max_workers) as pool:
        for kl, t, rk, s_alloc in pool.map(_seed_sim_worker, seed_tasks):
            karui_scores[kl] += rk[2]
            seeds_by_kl[(kl, t)] = s_alloc
        best_karui = max(("kaom", "rakiata"), key=lambda k: karui_scores[k])
        print(
            f"[MAA optimize] Karui search ({time.time() - t0:.1f}s): kaom={karui_scores['kaom']:.4f} "
            f"vs rakiata={karui_scores['rakiata']:.4f} -> winner={best_karui!r}",
            flush=True,
        )

        # 2. Full optimization across Early -> Mid (strict Early->Mid respec <= 10!) -> Late -> Chase
        res_early = _optimize_single_tier(
            "early",
            best_karui,
            items_by_tier["early"],
            tg,
            pool,
            seed_alloc_override=seeds_by_kl[(best_karui, "early")],
        )
        res_mid = _optimize_single_tier("mid", best_karui, items_by_tier["mid"], tg, pool, early_anchor=res_early)
        res_late = _optimize_single_tier(
            "late", best_karui, items_by_tier["late"], tg, pool, seed_alloc_override=seeds_by_kl[(best_karui, "late")]
        )
        res_chase = _optimize_single_tier(
            "chase",
            best_karui,
            items_by_tier["chase"],
            tg,
            pool,
            seed_alloc_override=seeds_by_kl[(best_karui, "chase")],
        )

    # 3. Sync Acts 1-6 campaign progression + exact per-stage travel plans + replay exact final travel maps!
    synced = B.sync_endgame_with_monotonic_travel(
        res_early,
        res_mid,
        res_late,
        res_chase,
        karui_lesson=best_karui,
        chase_use_atalui=bool(res_chase.get("chase_use_atalui", False)),
    )
    res_early, res_mid, res_late, res_chase = synced["E"], synced["M"], synced["L"], synced["C"]

    # 4. Hard final acceptance gates across ALL 4 tiers (survivability floors, sustain, attr hygiene, complete respec!)
    for t_lbl, r_fin in (("early", res_early), ("mid", res_mid), ("late", res_late), ("chase", res_chase)):
        assert_survivability_floors_met(r_fin, t_lbl)
        assert r_fin["offense"]["sustain_detail"].get("sustain_ok", False), f"{t_lbl} failed sustain gate!"
        assert r_fin["spirit"]["used"] <= r_fin["spirit"]["total"], f"{t_lbl} exceeded Spirit cap!"
        s2_rep = audit_attribute_node_hygiene(r_fin["alloc_nodes"], tg.adj, tg.eff_nodes, root="50986")
        assert s2_rep.is_clean, f"{t_lbl} Set II failed attribute hygiene: {s2_rep}"
        s1_nodes = (set(r_fin["alloc_nodes"]) - set(r_fin["weapon_set_2_nodes"])) | set(r_fin["weapon_set_1_nodes"])
        s1_rep = audit_attribute_node_hygiene(s1_nodes, tg.adj, tg.eff_nodes, root="50986")
        assert s1_rep.is_clean, f"{t_lbl} Set I failed attribute hygiene: {s1_rep}"

    # Verify complete-allocation respec (`shared | ws1 | ws2 | disc` + retained travel flips) on Act 6->Early & Early->Mid
    tmaps = synced["travel_maps_by_stage"]
    rep_a6_e = B.measure_complete_stage_respec(
        synced["camp_trees"][6],
        res_early["alloc_nodes"],
        prev_ws1=synced["ws1_by_stage"][6],
        next_ws1=res_early["weapon_set_1_nodes"],
        next_disc=res_early.get("disconnected_nodes") or (),
        prev_travel=tmaps[6],
        next_travel=tmaps[7],
    )
    M.assert_stage_respec_legal("Act 6 → Early", rep_a6_e)
    rep_e_m = B.measure_complete_stage_respec(
        res_early["alloc_nodes"],
        res_mid["alloc_nodes"],
        prev_ws1=res_early["weapon_set_1_nodes"],
        next_ws1=res_mid["weapon_set_1_nodes"],
        prev_disc=res_early.get("disconnected_nodes") or (),
        next_disc=res_mid.get("disconnected_nodes") or (),
        prev_travel=tmaps[7],
        next_travel=tmaps[8],
    )
    M.assert_stage_respec_legal("Early → Mid", rep_e_m)

    out = {"early": res_early, "mid": res_mid, "late": res_late, "chase": res_chase}
    _P.MAA_RESULTS_JSON.write_text(json.dumps(out, indent=2))
    print(
        f"MAA Sword v{build_ver} optimized from scratch in {time.time() - t0:.1f}s "
        f"(karui={best_karui}, A6->E respec={rep_a6_e.respec_points}/10, E->M respec={rep_e_m.respec_points}/10) "
        f"-> {_P.MAA_RESULTS_JSON}"
    )


if __name__ == "__main__":
    main()
