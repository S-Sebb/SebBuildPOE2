"""Master at Arms Sword Endgame Optimizer wired to centralized `core.tree_audit`, `core.progression`, and `core.tree_opt_helpers`."""

from __future__ import annotations

import concurrent.futures
import copy
import dataclasses
import functools
import hashlib
import itertools
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
from collections import Counter, deque
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

from sebbuild_poe2.core import fun_comfort as fc
from sebbuild_poe2.core import gem_meta as GM
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import mechanics as M
from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.core import progression as PR
from sebbuild_poe2.core import roll_policy as RP
from sebbuild_poe2.core import tree_audit as TA
from sebbuild_poe2.core import tree_opt_helpers as TOH
from sebbuild_poe2.core import tree_parser as TP
from sebbuild_poe2.core.parallel import available_cpu_count, default_max_workers, make_process_pool
from sebbuild_poe2.core.versions import get_build_manifest
from sebbuild_poe2.maa_sword import engine as v4
from sebbuild_poe2.maa_sword import items_v4 as v4s


def verify_connected(nodes: set[str], root: str, adj: dict[str, set[str]]) -> bool:
    """Delegate connectivity verification to `core.progression.verify_connected`."""
    return PR.verify_connected(nodes, root, adj)


@functools.lru_cache(maxsize=4)
def _maa_tree_parsed(has_blood_magic: bool) -> tuple[TP.BuildArchetypeProfile, dict[str, TP.ParsedNodeStats]]:
    prof = dataclasses.replace(TP.MAA_2H_SWORD_PROFILE, uses_blood_magic=has_blood_magic)
    parsed = TP.parse_tree_nodes(prof).copy()
    for nid, node in v4.duelist_passive_nodes(()).items():
        if node != v4.RAW_NODES[nid]:
            parsed[nid] = TP.parse_single_node(nid, node, prof)
    return prof, parsed


@functools.lru_cache(maxsize=8192)
def _score_maa_passive_node_breakdown(
    nid: str,
    *,
    has_blood_magic: bool = True,
    has_armour_break: bool = False,
    active_ailments: frozenset[str] | None = None,
) -> TA.NodeScoreBreakdown:
    """Whole-tree zero-value-audited Bossing vs. Clearing score via `core.tree_audit.score_node_boss_clear`."""
    prof, parsed_map = _maa_tree_parsed(has_blood_magic)
    pnode = parsed_map.get(str(nid))
    if pnode is None:
        return TA.NodeScoreBreakdown(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    return TA.score_node_boss_clear(
        pnode,
        prof,
        has_armour_break=has_armour_break,
        active_ailments=active_ailments,
    )


def _score_maa_passive_node(
    nid: str,
    eff_nodes: dict[str, dict],
    *,
    has_blood_magic: bool = True,
    has_armour_break: bool = False,
    active_ailments: frozenset[str] | None = None,
) -> float:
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
    base_sc = _score_maa_passive_node_breakdown(
        str(nid),
        has_blood_magic=has_blood_magic,
        has_armour_break=has_armour_break,
        active_ailments=active_ailments,
    ).total_score
    # Explicit bonus for Priority-1 notables whose PoE2 1.0 stats (`max_frenzy`, `armour_to_chaos`) sit outside core.tree_audit
    if str(nid) == "21537":  # Fervour: +1 Maximum Frenzy Charges
        base_sc += 4.5
    elif str(nid) == "51850":  # Path of the Renegade: +8% Chaos Res, +20% Armour applies to Chaos
        base_sc += 3.5
    return base_sc


_WS1_DEAD_LEAF_IDS: frozenset[str] = frozenset({"9046"})


@functools.lru_cache(maxsize=8)
def _dead_ws1_leaf_nodes(has_blood_magic: bool, has_armour_break: bool) -> frozenset[str]:
    """Precomputed set of passive node IDs that are zero-value or defensive-penalty leaves when at degree <= 1 in WS1."""
    _, parsed_map = _maa_tree_parsed(has_blood_magic)
    dead: set[str] = set(_WS1_DEAD_LEAF_IDS)
    ail = frozenset({"bleed"})
    for nid, pnode in parsed_map.items():
        if pnode.kind in ("empty", "jewel_socket", "keystone", "travel"):
            continue
        bd = _score_maa_passive_node_breakdown(
            nid,
            has_blood_magic=has_blood_magic,
            has_armour_break=has_armour_break,
            active_ailments=ail,
        )
        if bd.clear_score <= 0.0 and bd.defence_score <= 0.0 and bd.utility_score <= 0.0 and bd.sustain_score <= 0.0:
            dead.add(nid)
    return frozenset(dead)


def has_dead_ws1_leaf(
    shared: Iterable[str],
    ws1: Iterable[str],
    adj: dict[str, set[str]] | dict[str, list[str]],
    eff_nodes: dict[str, dict],
    *,
    root: str = "50986",
    has_armour_break: bool = False,
    has_blood_magic: bool = True,
) -> bool:
    """Return True if any degree-1 leaf of `ws1` is zero-value (e.g. `19802` with 0 Armour Break) or a
    defensive-penalty small leaf (`9046`: +20% Crit Dmg / -10% Armour, EV & ES)."""
    ws1_set = {str(n) for n in ws1}
    if not ws1_set:
        return False
    dead_set = _dead_ws1_leaf_nodes(has_blood_magic, has_armour_break)
    cand_dead = ws1_set & dead_set
    if not cand_dead:
        return False
    active = {str(n) for n in shared} | ws1_set | {root}
    for u in cand_dead:
        if sum(1 for nb in adj.get(u, ()) if nb in active) <= 1:
            return True
    return False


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
    _DEAD_WS1_TERMS = (
        "projectile",
        "bow",
        "crossbow",
        "chain",
        "spell",
        "minion",
        "totem",
        "wand",
        "trap",
        "mine",
        "staff",
    )

    def _is_dead_ws1_node(nid: str) -> bool:
        pn = parsed_map.get(nid)
        if (
            pn is not None
            and pn.kind == "notable"
            and TA.classify_node_relevance(pn, prof, node_id=str(nid)).status == "architectural_miss"
        ):
            return True
        raw_stats = tg.eff_nodes.get(nid, {}).get("stats") or ()
        if raw_stats and not _is_attr_node(nid, tg.eff_nodes):
            # Reject nodes whose lines are exclusively projectile/bow/spell/minion scoped!
            low_lines = [str(s).lower() for s in raw_stats]
            if all(any(t in ln for t in _DEAD_WS1_TERMS) for ln in low_lines):
                return True
        return False

    def _clear_node_value(nid: str) -> float:
        cached = _clear_val_cache.get(nid)
        if cached is not None:
            return cached
        if _is_dead_ws1_node(nid):
            _clear_val_cache[nid] = -20.0
            return -20.0
        st, _ = v4.parse_v3_passive_stats([nid], tg.eff_nodes)
        ms_v = st["inc_ms"] * 1.8 + st["killed_recently_ms"] * 1.1
        # Sustained Cyclone AoE reach is a primary Set I clear priority (0% Boss DPS cost!); keep temporary on-kill AoE low.
        aoe_v = st["inc_aoe"] * 1.45 + st["killed_recently_aoe"] * 0.25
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
                    if _is_dead_ws1_node(nb):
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
            # Never route WS1 through dead Projectile/Spell/Minion branches!
            if any(_is_dead_ws1_node(x) for x in path):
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

# Hard PoB2 v0.26.0 Pinnacle default (Average luck EHPUnluckyWorstOf=1) TotalEHP qualification thresholds:
# - Late (stage 9):  unrounded TotalEHP >= 12000.0 (inclusive)
# - Chase (stage 10): unrounded TotalEHP > 15000.0 (STRICT inequality)
# Search surrogate adds a conservative margin (`+150.0` / `+200.0`) to absorb <0.5% Python-vs-PoB2 rounding;
# live publish & finalist validation ALWAYS check exact unrounded raw headless PoB2 output!
MAA_POB_EHP_FLOORS: dict[str, float] = {
    "late": 12000.0,
    "chase": 15000.0,
}
MAA_EST_EHP_SEARCH_FLOORS: dict[str, float] = {
    "early": 9700.0,
    "late": 12150.0,
    "chase": 15200.0,
}


def meets_pob_ehp_threshold(tier: str, total_ehp: float) -> bool:
    """Exact PoB2 TotalEHP floor predicate (delegates to shared `core.pob_ehp.meets_ehp_floor` when available)."""
    try:
        from sebbuild_poe2.core import pob_ehp as _pob_ehp  # type: ignore[import-not-found]

        return bool(_pob_ehp.meets_ehp_floor(tier, float(total_ehp)))
    except ImportError:
        pass
    t = str(tier).strip().lower()
    val = float(total_ehp)
    if not math.isfinite(val):
        return False
    if t == "late":
        return val >= 12000.0
    if t == "chase":
        return val > 15000.0
    return True


def meets_ehp_qualification(res: dict, tier: str | None = None, *, use_search_margin: bool = False) -> bool:
    """True iff `res` clears the tier's PoB2 TotalEHP floor (using analytical surrogate during search)."""
    t = str(tier or res.get("tier") or "late").strip().lower()
    if t not in MAA_POB_EHP_FLOORS:
        return True
    ehp_val = float(res.get("defenses", {}).get("pob_total_ehp_est", 0.0))
    if use_search_margin:
        margin_fl = MAA_EST_EHP_SEARCH_FLOORS[t]
        return (ehp_val > margin_fl) if t == "chase" else (ehp_val >= margin_fl)
    return meets_pob_ehp_threshold(t, ehp_val)


def meets_all_tier_gates(res: dict, tier: str | None = None, *, use_search_margin: bool = False) -> bool:
    """True iff `res` clears EVERY original `MAA_SURVIVABILITY_FLOORS` gate AND tier PoB2 TotalEHP qualification."""
    return meets_survivability_floors(res, tier) and meets_ehp_qualification(
        res, tier, use_search_margin=use_search_margin
    )


def _tier_gate_failure_reason(res: dict, tier: str | None = None, *, use_search_margin: bool = False) -> str:
    """Return a concise deterministic description of every failed survivability/EHP tier gate."""
    tier_k = str(tier or res.get("tier") or "late").strip().lower()
    reasons = survivability_floor_violations(res, tier_k)
    if not meets_ehp_qualification(res, tier_k, use_search_margin=use_search_margin):
        fl = MAA_EST_EHP_SEARCH_FLOORS[tier_k] if use_search_margin else MAA_POB_EHP_FLOORS.get(tier_k, 0.0)
        reasons.append(f"{tier_k} pob_total_ehp_est {res['defenses'].get('pob_total_ehp_est', 0.0):.1f} < {fl:.0f}")
    return "; ".join(reasons) if reasons else "ok"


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


# Explicit documented Boss + Clear + Mobility objective weights (50% Std 50/30 + 50% Exp 75/50!).
# Excess tankiness above hard floors (`MAA_SURVIVABILITY_FLOORS` + `MAA_POB_EHP_FLOORS`) is NOT rewarded unboundedly:
# only tiny capped near-tie tiebreakers (<= 0.015 total across all defense axes combined) apply above floors so
# qualified candidates strictly prioritize Boss DPS, Clear DPS, and Mobility.
MAA_OBJECTIVE_WEIGHTS: dict[str, float] = {
    "std_ttk_dps": 0.425,
    "exp_ttk_dps": 0.425,
    "std_steady_dps": 0.075,
    "exp_steady_dps": 0.075,
    # Opening Worldcutter fully charged one-shot burst (gentle tie/comfort bonus; 50% Std + 50% Exp)
    "wc_opening_strike_log": 0.06,
    "pack_clear_dps": 0.16,
    # Search-judgment clear scenario weights (80% multi-pack + 10% sparse + 10% tough rare; sum = 1.0,
    # preserving overall `pack_clear_dps` = 0.16 clear weight with pack bonus applied ONCE; raw DPS labels stay separate!)
    "clear_scenario_multi_w": 0.80,
    "clear_scenario_sparse_w": 0.10,
    "clear_scenario_tough_w": 0.10,
    # Primary Cyclone sustained effective reach proxy (evaluated ONCE here; `engine.py` `map_scenarios`
    # uses the constant unsupported baseline radius proxy `2.2m` in `pack_contact_m` so coverage is
    # never double-counted while still honoring `docs/BUILD_PRINCIPLES.md:17-19`!).
    "clear_cyc_reach_log": 0.70,
    # Worldcutter moving-boss AoE coverage proxy (smooth [0.85, 1.0] factor scaled strictly to WC's
    # actual boss DPS share `1 - wc_share * (1 - wc_cov_proxy)`; evaluated ONCE at 1:1 boss-DPS scale).
    "wc_moving_boss_coverage_log": 1.0,
    # Sustained net spinning movement speed (rewards Mobility + Farrul's without shrinking Cyclone reach!)
    "clear_cyc_ms_pct_linear": 0.0065,
    # Soft comfort penalty when net spinning movement speed is sluggish (< 0% net spin MS)
    "clear_cyc_ms_neg_penalty": 0.004,
    "near_tie_life_cap": 0.003,
    "near_tie_phys_mh_cap": 0.005,
    "near_tie_ele_mh_cap": 0.003,
    "near_tie_chaos_mh_cap": 0.001,
    "near_tie_ehp_cap": 0.003,
}
MAA_MAX_WORKERS: int = 48


def _maa_loadout_objective(res: dict) -> float:
    """Balanced Standard-Boss (50/30) + Expedition-Boss (75/50) TTK + Hard Floors + Clear/MS objective.

    - Explicitly weights **50% Standard Boss (`Std 50/30`) + 50% Expedition Boss (`Exp 75/50`)**
      (85% TTK DPS / 15% steady-state DPS -> `0.425` each TTK, `0.075` each steady).
    - Preserves original unpenetrated `MAA_SURVIVABILITY_FLOORS` AND enforces Late (`>= 12000`) / Chase (`> 15000`)
      PoB2 `TotalEHP` qualification gates without rewarding excess tankiness beyond tiny capped near-tie tiebreakers.
    """
    b = res.get("bossing") or {}
    c = res.get("clearing") or {}
    o = res["offense"]
    d = res["defenses"]
    m = res["mobility"]
    tier_k = str(res.get("tier") or "late").strip().lower()

    std_ttk = max(1.0, float(b.get("std_eff_dps_32m", o["std"]["eff_dps_32m"])))
    std_st = max(1.0, float(b.get("std_steady_state_dps", o["std"]["steady_state_dps"])))
    exp_ttk = max(1.0, float(b.get("exp_eff_dps_32m", o["exp"]["eff_dps_32m"])))
    exp_st = max(1.0, float(b.get("exp_steady_state_dps", o["exp"]["steady_state_dps"])))
    std_wc1 = max(1.0, float((o["std"].get("worldcutter_release") or {}).get("first_expected_damage") or std_st))
    exp_wc1 = max(1.0, float((o["exp"].get("worldcutter_release") or {}).get("first_expected_damage") or exp_st))
    life = max(1.0, float(d["life"]))
    phys_mh = max(1.0, float(d["static_phys_mh"]))
    ele_mh = max(1.0, float(d["static_ele_mh"]))
    chaos_mh = max(1.0, float(d["static_chaos_mh"]))
    est_ehp = max(1.0, float(d.get("pob_total_ehp_est", d.get("ehp_norm", 1.0))))
    pack_clr = max(1.0, float(c.get("pack_clear_dps", o["clear_dps"])))
    sc_map = c.get("map_scenarios") or {}
    multi_clr = max(1.0, float((sc_map.get("multi_pack_chain") or {}).get("effective_dps", o["clear_dps"])))
    sparse_clr = max(1.0, float((sc_map.get("sparse_packs") or {}).get("effective_dps", multi_clr)))
    tough_clr = max(1.0, float((sc_map.get("tough_rare") or {}).get("effective_dps", multi_clr)))
    pack_mult = max(1.0, float(c.get("pack_clear_mult", pack_clr / max(1.0, float(o["clear_dps"])))))
    clear_cyc_ms = float(c.get("clear_cyc_ms_pct", m.get("cyclone_ms_pct", m["walk_ms_pct"])))
    # Sustained Cyclone relative radius multiplier (strictly excludes temporary on-kill AoE; evaluated ONCE!)
    sust_cyc_reach = max(0.5, float(c.get("clear_cyc_reach_proxy", c.get("sustained_cyc_radius_mult", 1.0))))
    # Worldcutter moving-boss AoE coverage proxy: smooth [0.85, 1.0] factor scaled strictly to WC's
    # actual boss DPS share (`docs/BUILD_PRINCIPLES.md:17-19`: apply a support's effect only to affected skills).
    wc_cov_proxy = max(0.2, min(1.0, float(b.get("wc_moving_boss_coverage_proxy", 1.0))))
    wc_share_raw = b.get("wc_dps_share", (o.get("exp") or {}).get("wc_dps_share", 0.0))
    wc_share = max(0.0, min(1.0, float(wc_share_raw or 0.0) / 100.0))
    wc_cov_eff = max(0.2, 1.0 - wc_share * (1.0 - wc_cov_proxy))

    f_life, f_pmh, f_emh, f_cmh = MAA_SURVIVABILITY_FLOORS.get(tier_k, (3000.0, 5400.0, 12500.0, 12000.0))
    f_ehp = MAA_EST_EHP_SEARCH_FLOORS.get(tier_k, 0.0)
    floor_pen = 0.0
    if life < f_life:
        floor_pen += 5.0 * ((f_life - life) / f_life)
    if phys_mh < f_pmh:
        floor_pen += 5.0 * ((f_pmh - phys_mh) / f_pmh)
    if ele_mh < f_emh:
        floor_pen += 3.0 * ((f_emh - ele_mh) / f_emh)
    if chaos_mh < f_cmh:
        floor_pen += 2.5 * ((f_cmh - chaos_mh) / f_cmh)
    if f_ehp > 0.0 and est_ehp < f_ehp:
        floor_pen += 8.0 * ((f_ehp - est_ehp) / f_ehp)

    # Tiny capped near-tie defensive tiebreaker ONLY above hard floors (total <= 0.015 -> <= ~1.5% DPS equivalent max!)
    def _capped_surplus(val: float, fl: float, cap_w: float) -> float:
        if fl <= 0.0 or val <= fl:
            return 0.0
        return cap_w * min(1.0, math.log(val / fl) / 0.15)

    w = MAA_OBJECTIVE_WEIGHTS
    near_tie_def = (
        _capped_surplus(life, f_life, w["near_tie_life_cap"])
        + _capped_surplus(phys_mh, f_pmh, w["near_tie_phys_mh_cap"])
        + _capped_surplus(ele_mh, f_emh, w["near_tie_ele_mh_cap"])
        + _capped_surplus(chaos_mh, f_cmh, w["near_tie_chaos_mh_cap"])
        + (_capped_surplus(est_ehp, f_ehp, w["near_tie_ehp_cap"]) if f_ehp > 0.0 else 0.0)
    )
    neg_ms_pen = w.get("clear_cyc_ms_neg_penalty", 0.0) * max(0.0, -clear_cyc_ms)
    # Search-judgment log-clear blend (80% multi-pack + 10% sparse + 10% tough rare, pack bonus applied once!)
    blended_clear_log = (
        w.get("clear_scenario_multi_w", 0.80) * math.log(multi_clr)
        + w.get("clear_scenario_sparse_w", 0.10) * math.log(sparse_clr)
        + w.get("clear_scenario_tough_w", 0.10) * math.log(tough_clr)
        + math.log(pack_mult)
    )
    return (
        w["std_ttk_dps"] * math.log(std_ttk)
        + w["exp_ttk_dps"] * math.log(exp_ttk)
        + w["std_steady_dps"] * math.log(std_st)
        + w["exp_steady_dps"] * math.log(exp_st)
        + w.get("wc_opening_strike_log", 0.0) * (0.5 * math.log(std_wc1) + 0.5 * math.log(exp_wc1))
        + w["pack_clear_dps"] * blended_clear_log
        + w["clear_cyc_reach_log"] * math.log(sust_cyc_reach)
        + w["wc_moving_boss_coverage_log"] * math.log(wc_cov_eff)
        + w["clear_cyc_ms_pct_linear"] * clear_cyc_ms
        - neg_ms_pen
        + near_tie_def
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
    allow_expensive_lineage: bool | None = None,
    max_lineage_price_div: float | None = None,
    pool: concurrent.futures.ProcessPoolExecutor | None = None,
) -> tuple[dict[str, tuple[str, ...]], dict]:
    """Search Priority-1-verified, PoE2 1.0 Lineage-unique support combinations across all 5 active boss skills.

    - Strictly excludes unobtainable legacy gems (`Bloodlust` has `legacy = true` / `Tier = 0` in PoE2 1.0 GGPK
      `sup_str.lua:1155` & `Gems.lua:1137`) and gems absent from `core.gem_meta`.
    - Strictly enforces PoE2 1.0 Lineage uniqueness (`<= 1` copy across all skills; `0` Lineage in Early & Mid)
      AND the unified whole-build budget ceiling (`MAA_LINEAGE_SUPPORT_BUDGET_DIV` / `max_lineage_price_div`).
    - Validates every candidate skill bar via `core.gem_meta.validate_skill_bar_legality`!
    """
    t = tier.strip().lower()
    char_lv = M.TIER_LEVELS[t.capitalize()]
    allow_lineage = t in ("late", "chase")
    eff_allow_exp_lin = (t == "chase") if allow_expensive_lineage is None else bool(allow_expensive_lineage)
    if not allow_lineage:
        lin_budget_cap: float | None = 0.0
    elif eff_allow_exp_lin:
        lin_budget_cap = None
    elif max_lineage_price_div is not None:
        lin_budget_cap = max(0.0, float(max_lineage_price_div))
    else:
        # Default Late Lineage cap to the known-subtotal ceiling (15.0 Div), NOT the raw 25.0 Div target.
        lin_budget_cap = MAA_WHOLE_BUILD_KNOWN_SUBTOTAL_CAPS_DIV.get(t, MAA_LINEAGE_SUPPORT_BUDGET_DIV.get(t))
    lin_prices = (_load_maa_economy_snapshot().get("categories") or {}).get("LineageSupportGems") or {}
    # Generate Lineage candidates whenever the tier allows Lineage AND either uncapped or positive Div headroom.
    # Individual tuples are filtered in O(1) against `lin_budget_cap` right after construction, and `_is_bar_legal`
    # enforces the total active-bar Lineage cost cap plus PoE2 1.0 `max_lineage_count=1`.
    allow_lineage_gen = allow_lineage and (eff_allow_exp_lin or (lin_budget_cap is not None and lin_budget_cap > 0.0))

    def _bar_tuple_lineage_affordable(tup: Sequence[str]) -> bool:
        if not any(GM.get_gem_meta(sn).is_lineage for sn in tup):
            return True
        if not allow_lineage:
            return False
        if lin_budget_cap is None:
            return True
        tot_lp = 0.0
        for sn in tup:
            if GM.get_gem_meta(sn).is_lineage:
                lp = lin_prices.get(sn)
                if lp is None:
                    return False
                tot_lp += float(lp["price_div"])
        return tot_lp <= lin_budget_cap + 1e-9

    # Detect real Blood Magic and Elemental Cyclone status from items / passive tree / blueprint
    has_bm = any(it.computed_global.get("blood_magic", 0.0) > 0.0 for it in (items_override or ())) or (
        "51749" in set(alloc_nodes)
    )
    has_ele_cyc = bool(bp.use_blade_conduit) or any(
        it.computed_global.get("wind_shocked_ground", 0.0) > 0.0 for it in (items_override or ())
    )
    wants_impale_sup = bool(bp.lucky_phys and (not bp.use_malice_impale))
    _ss_tree_bleed = float(v4.parse_v3_passive_stats(list(alloc_nodes), v4.RAW_NODES)[0].get("bleed_chance", 0.0))
    _ss_gear_bleed = sum(float(it.computed_global.get("bleed_chance", 0.0)) for it in (items_override or ()))
    has_ss_bleed_chance = (_ss_tree_bleed + _ss_gear_bleed + float(bp.bleed_chance_pct)) > 0.0

    # 1. Bloodied Blade, Sand Scour, Sniper's Mark, & Rending Dash support candidates
    #    (Bloodied Blade has innate Bleed so Open Wound +15% Phys taken works; Sand Scour `act_str.lua:26844`
    #     has NO innate Bleed, so only offer Open Wound on Sand Scour when the build actually has >0% bleed chance!)
    if not has_bm:
        bb_cands = [
            ("Rapid Attacks II", "Efficiency II"),
            ("Rapid Attacks II", "Perpetual Charge", "Efficiency II"),
            ("Rapid Attacks II", "Open Wound", "Efficiency II"),
            ("Rapid Attacks II", "Open Wound", "Brutality II", "Efficiency II"),
            ("Rapid Attacks II", "Open Wound", "Heft", "Efficiency II"),
            ("Rapid Attacks II", "Open Wound", "Perpetual Charge", "Efficiency II"),
            ("Rapid Attacks II", "Open Wound", "Fire Attunement"),
            ("Rapid Attacks II", "Open Wound", "Blazing Critical", "Efficiency II"),
        ]
        ss_cands = [
            ("Rapid Attacks II", "Efficiency II"),
            ("Rapid Attacks II", "Perpetual Charge", "Efficiency II"),
            ("Rapid Attacks II", "Heft", "Efficiency II"),
            ("Rapid Attacks II", "Brutality II", "Efficiency II"),
            ("Rapid Attacks II", "Fire Attunement", "Efficiency II"),
            ("Rapid Attacks II", "Perpetual Charge", "Blazing Critical", "Efficiency II"),
            ("Rapid Attacks II", "Brutality II", "Perpetual Charge", "Blazing Critical"),
        ]
        if has_ss_bleed_chance:
            ss_cands.extend(
                [
                    ("Rapid Attacks II", "Open Wound", "Efficiency II"),
                    ("Rapid Attacks II", "Open Wound", "Perpetual Charge", "Efficiency II"),
                ]
            )
        smark_cands: list[tuple[str, ...]] = (
            [
                ("Cooldown Recovery II", "Efficiency II"),
                ("Cooldown Recovery II", "Eternal Mark", "Efficiency II"),
                ("Cooldown Recovery II", "Eternal Mark"),
            ]
            if bp.use_smark
            else [()]
        )
        rd_cands: list[tuple[str, ...]] = [
            ("Efficiency II", "Rapid Attacks II"),
            ("Cooldown Recovery II", "Efficiency II", "Rapid Attacks II"),
            ("Cooldown Recovery II", "Efficiency II", "Rapid Attacks II", "Blazing Critical"),
        ]
    else:
        bb_cands = [
            ("Rapid Attacks II", "Open Wound", "Heft"),
            ("Rapid Attacks II", "Open Wound", "Perpetual Charge", "Heft"),
            ("Rapid Attacks II", "Perpetual Charge", "Heft"),
            ("Rapid Attacks II", "Open Wound", "Perpetual Charge"),
            ("Rapid Attacks II", "Open Wound", "Fire Attunement"),
            ("Rapid Attacks II", "Open Wound", "Blazing Critical", "Heft"),
            ("Rapid Attacks II", "Heft"),
            ("Rapid Attacks II", "Open Wound"),
        ]
        ss_cands = [
            ("Rapid Attacks II", "Heft"),
            ("Rapid Attacks II", "Perpetual Charge", "Heft"),
            ("Rapid Attacks II", "Brutality II", "Heft"),
            ("Rapid Attacks II", "Brutality II", "Perpetual Charge", "Heft"),
            ("Rapid Attacks II", "Efficiency II", "Perpetual Charge", "Heft"),
            ("Rapid Attacks II", "Fire Attunement", "Heft"),
            ("Rapid Attacks II", "Perpetual Charge", "Heft", "Blazing Critical"),
            ("Rapid Attacks II", "Brutality II", "Perpetual Charge", "Blazing Critical"),
        ]
        if has_ss_bleed_chance:
            ss_cands.extend(
                [
                    ("Rapid Attacks II", "Open Wound", "Heft"),
                    ("Rapid Attacks II", "Open Wound", "Perpetual Charge", "Heft"),
                ]
            )
        smark_cands = (
            [
                ("Cooldown Recovery II",),
                ("Cooldown Recovery II", "Eternal Mark"),
                ("Cooldown Recovery II", "Eternal Mark", "Efficiency II"),
            ]
            if bp.use_smark
            else [()]
        )
        rd_cands = [
            ("Rapid Attacks II", "Momentum"),
            ("Cooldown Recovery II", "Rapid Attacks II", "Momentum"),
            ("Rapid Attacks II", "Momentum", "Blazing Critical"),
        ]
    if allow_lineage_gen:
        bb_cands.extend(
            [
                ("Rapid Attacks II", "Open Wound", "Meginord's Pride"),
                ("Rapid Attacks II", "Open Wound", "Perpetual Charge", "Meginord's Pride"),
            ]
        )
        rd_cands.extend(
            [
                ("Rapid Attacks II", "Meginord's Pride"),
                ("Cooldown Recovery II", "Rapid Attacks II", "Meginord's Pride"),
                ("Rapid Attacks II", "Momentum", "Meginord's Pride"),
            ]
        )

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

    # 3. Cyclone (4-5 links), Infernal Cry (2-3 links), & Blade Conduit (Lv9 0Q optional Shocked Ground) candidates
    if not has_bm:
        if t in ("early", "mid"):
            # Early/Mid: cap Cyclone to 4 supports (Greater Jeweller 0.028d vs Perfect 0.816d) so Early never costs > Mid!
            cyc_cands: list[tuple[str, ...]] = [
                ("Magnified Area II", "Momentum", "Efficiency II", "Rage III"),
                ("Magnified Area II", "Burgeon II", "Efficiency II", "Rage III"),
                ("Magnified Area II", "Close Combat II", "Efficiency II", "Rage III"),
                ("Magnified Area II", "Momentum", "Burgeon II", "Efficiency II"),
                ("Magnified Area II", "Momentum", "Mobility", "Efficiency II"),
                ("Magnified Area II", "Momentum", "Mobility", "Rage III"),
                ("Magnified Area II", "Burgeon II", "Close Combat II", "Efficiency II"),
                ("Magnified Area II", "Burgeon II", "Rageforged II", "Efficiency II"),
                ("Magnified Area II", "Burgeon II", "Ancestral Call II", "Efficiency II"),
                ("Magnified Area I", "Momentum", "Efficiency II", "Rage III"),
                ("Momentum", "Burgeon II", "Efficiency II", "Rage III"),
                ("Momentum", "Burgeon II", "Close Combat II", "Efficiency II"),
                ("Momentum", "Burgeon II", "Close Combat II", "Rage III"),
            ]
            if has_ele_cyc:
                cyc_cands.extend(
                    [
                        ("Magnified Area II", "Momentum", "Lightning Attunement", "Efficiency II"),
                        ("Magnified Area II", "Momentum", "Mobility", "Lightning Attunement"),
                        ("Magnified Area II", "Elemental Armament II", "Mobility", "Efficiency II"),
                    ]
                )
        else:
            cyc_cands = [
                ("Magnified Area II", "Momentum", "Efficiency II", "Rage III"),
                ("Magnified Area II", "Momentum", "Mobility", "Efficiency II", "Rage III"),
                ("Magnified Area II", "Momentum", "Burgeon II", "Efficiency II", "Rage III"),
                ("Magnified Area II", "Momentum", "Close Combat II", "Efficiency II", "Rage III"),
                ("Magnified Area II", "Momentum", "Pure Brutality", "Efficiency II", "Rage III"),
                ("Magnified Area II", "Momentum", "Burgeon II", "Mobility", "Efficiency II"),
                ("Magnified Area II", "Momentum", "Burgeon II", "Rageforged II", "Efficiency II"),
                ("Magnified Area II", "Momentum", "Burgeon II", "Ancestral Call II", "Efficiency II"),
                ("Magnified Area I", "Momentum", "Burgeon II", "Efficiency II", "Rage III"),
                ("Momentum", "Burgeon II", "Close Combat II", "Efficiency II", "Rage III"),
            ]
            if has_ele_cyc:
                cyc_cands.extend(
                    [
                        ("Magnified Area II", "Momentum", "Lightning Attunement", "Mobility", "Efficiency II"),
                        ("Magnified Area II", "Momentum", "Burgeon II", "Lightning Attunement", "Efficiency II"),
                        ("Magnified Area II", "Momentum", "Elemental Armament II", "Mobility", "Efficiency II"),
                    ]
                )
        icry_cands: list[tuple[str, ...]] = [
            ("Cooldown Recovery II", "Efficiency II"),
            ("Cooldown Recovery II", "Raging Cry", "Efficiency II"),
            ("Cooldown Recovery II", "Tireless", "Raging Cry"),
            ("Cooldown Recovery II", "Tireless", "Efficiency II"),
            ("Cooldown Recovery II", "Echoing Cry", "Efficiency II"),
        ]
        bc_cands: list[tuple[str, ...]] = (
            [
                ("Cooldown Recovery II", "Rapid Attacks II", "Efficiency II"),
                ("Cooldown Recovery II", "Rapid Attacks II", "Prolonged Duration II", "Efficiency II"),
                ("Cooldown Recovery II", "Efficiency II"),
            ]
            if bp.use_blade_conduit
            else [()]
        )
    else:
        if t in ("early", "mid"):
            # Early/Mid: cap Cyclone to 4 supports (Greater Jeweller 0.028d vs Perfect 0.816d)!
            # Includes fresh Dec 16 offensive 4-link candidates (Burgeon II / Close Combat II / Momentum /
            # Rageforged II / Rapid Attacks II / Ancestral Call II / Brutality II) vs AoE & Mobility!
            cyc_cands = [
                ("Magnified Area II", "Momentum", "Burgeon II", "Rage III"),
                ("Magnified Area II", "Momentum", "Burgeon II", "Mobility"),
                ("Magnified Area II", "Momentum", "Burgeon II", "Close Combat II"),
                ("Magnified Area II", "Momentum", "Burgeon II", "Rageforged II"),
                ("Magnified Area II", "Momentum", "Burgeon II", "Ancestral Call II"),
                ("Magnified Area II", "Momentum", "Burgeon II", "Rapid Attacks II"),
                ("Magnified Area II", "Momentum", "Mobility", "Rage III"),
                ("Magnified Area II", "Momentum", "Close Combat II", "Rage III"),
                ("Magnified Area II", "Momentum", "Close Combat II", "Mobility"),
                ("Magnified Area II", "Momentum", "Pure Brutality", "Rage III"),
                ("Magnified Area II", "Momentum", "Heft", "Rage III"),
                ("Magnified Area II", "Momentum", "Efficiency II", "Rage III"),
                ("Magnified Area II", "Burgeon II", "Mobility", "Rage III"),
                ("Magnified Area II", "Burgeon II", "Close Combat II", "Mobility"),
                ("Magnified Area II", "Burgeon II", "Close Combat II", "Rageforged II"),
                ("Magnified Area II", "Burgeon II", "Close Combat II", "Ancestral Call II"),
                ("Magnified Area II", "Burgeon II", "Mobility", "Rageforged II"),
                ("Magnified Area II", "Burgeon II", "Mobility", "Ancestral Call II"),
                ("Magnified Area I", "Momentum", "Burgeon II", "Rage III"),
                ("Momentum", "Burgeon II", "Close Combat II", "Rage III"),
                ("Momentum", "Burgeon II", "Close Combat II", "Brutality II"),
                ("Momentum", "Burgeon II", "Close Combat II", "Rageforged II"),
                ("Momentum", "Burgeon II", "Close Combat II", "Rapid Attacks II"),
                ("Momentum", "Burgeon II", "Close Combat II", "Ancestral Call II"),
            ]
            if has_ele_cyc:
                cyc_cands.extend(
                    [
                        ("Magnified Area II", "Momentum", "Lightning Attunement", "Rage III"),
                        ("Magnified Area II", "Momentum", "Lightning Attunement", "Mobility"),
                        ("Magnified Area II", "Burgeon II", "Lightning Attunement", "Mobility"),
                        ("Magnified Area II", "Momentum", "Elemental Armament II", "Mobility"),
                        ("Magnified Area II", "Elemental Armament II", "Mobility", "Rage III"),
                    ]
                )
        else:
            # Late/Chase 5-link pool: includes exact Dec 16 top MaA profiles (#2 SpinSpinBzzBzzz, #3 _Orthrus_)
            # plus aggregate candidates (Burgeon II 83%, Close Combat II 66%, Momentum 59%, Rageforged II 36%,
            # Rapid Attacks II 31%, Ancestral Call II 24%) and mixed AoE/Mobility/offensive hybrids!
            cyc_cands = [
                ("Magnified Area II", "Momentum", "Burgeon II", "Close Combat II", "Rage III"),
                ("Magnified Area II", "Momentum", "Burgeon II", "Close Combat II", "Mobility"),
                ("Magnified Area II", "Momentum", "Burgeon II", "Close Combat II", "Rageforged II"),
                ("Magnified Area II", "Momentum", "Burgeon II", "Close Combat II", "Ancestral Call II"),
                ("Magnified Area II", "Momentum", "Burgeon II", "Close Combat II", "Rapid Attacks II"),
                ("Magnified Area II", "Momentum", "Burgeon II", "Close Combat II", "Brutality II"),
                ("Magnified Area II", "Momentum", "Burgeon II", "Pure Brutality", "Rage III"),
                ("Magnified Area II", "Momentum", "Burgeon II", "Rage III", "Heft"),
                ("Magnified Area II", "Momentum", "Burgeon II", "Rage III", "Mobility"),
                ("Magnified Area II", "Momentum", "Burgeon II", "Mobility", "Heft"),
                ("Magnified Area II", "Momentum", "Burgeon II", "Pure Brutality", "Mobility"),
                ("Magnified Area II", "Momentum", "Burgeon II", "Brutality II", "Mobility"),
                ("Magnified Area II", "Momentum", "Burgeon II", "Rageforged II", "Mobility"),
                ("Magnified Area II", "Momentum", "Burgeon II", "Ancestral Call II", "Mobility"),
                ("Magnified Area II", "Momentum", "Burgeon II", "Rageforged II", "Rage III"),
                ("Magnified Area II", "Momentum", "Burgeon II", "Ancestral Call II", "Rage III"),
                ("Magnified Area II", "Momentum", "Burgeon II", "Elemental Armament II", "Mobility"),
                ("Magnified Area II", "Momentum", "Burgeon II", "Elemental Armament II", "Rage III"),
                ("Magnified Area II", "Momentum", "Burgeon II", "Efficiency II", "Rage III"),
                ("Magnified Area II", "Momentum", "Burgeon II", "Rapid Attacks II", "Rage III"),
                ("Magnified Area II", "Momentum", "Rapid Attacks II", "Mobility", "Rage III"),
                ("Mobility", "Burgeon II", "Rage III", "Momentum", "Rapid Attacks II"),
                ("Magnified Area II", "Momentum", "Close Combat II", "Mobility", "Rage III"),
                ("Magnified Area II", "Momentum", "Pure Brutality", "Mobility", "Rage III"),
                ("Magnified Area II", "Momentum", "Heft", "Mobility", "Rage III"),
                ("Magnified Area II", "Burgeon II", "Close Combat II", "Mobility", "Rage III"),
                ("Magnified Area II", "Burgeon II", "Close Combat II", "Mobility", "Rageforged II"),
                ("Magnified Area II", "Burgeon II", "Close Combat II", "Mobility", "Ancestral Call II"),
                ("Magnified Area II", "Burgeon II", "Close Combat II", "Mobility", "Rapid Attacks II"),
                ("Magnified Area II", "Burgeon II", "Close Combat II", "Mobility", "Brutality II"),
                ("Magnified Area I", "Momentum", "Burgeon II", "Close Combat II", "Rage III"),
                ("Brutality II", "Burgeon II", "Close Combat II", "Momentum", "Rage III"),
                ("Brutality II", "Rapid Attacks II", "Burgeon II", "Ancestral Call II", "Close Combat II"),
                ("Burgeon II", "Close Combat II", "Momentum", "Rageforged II", "Rapid Attacks II"),
                ("Burgeon II", "Close Combat II", "Momentum", "Rageforged II", "Rage III"),
                ("Burgeon II", "Close Combat II", "Momentum", "Ancestral Call II", "Rage III"),
                ("Burgeon II", "Close Combat II", "Momentum", "Mobility", "Rage III"),
                ("Burgeon II", "Close Combat II", "Momentum", "Mobility", "Rageforged II"),
                ("Momentum", "Burgeon II", "Close Combat II", "Pure Brutality", "Rage III"),
            ]
            if has_ele_cyc:
                cyc_cands.extend(
                    [
                        ("Magnified Area II", "Momentum", "Burgeon II", "Lightning Attunement", "Mobility"),
                        ("Magnified Area II", "Momentum", "Burgeon II", "Lightning Attunement", "Rage III"),
                        ("Magnified Area II", "Momentum", "Burgeon II", "Lightning Attunement", "Close Combat II"),
                        ("Magnified Area II", "Momentum", "Lightning Attunement", "Mobility", "Rage III"),
                        ("Magnified Area II", "Momentum", "Elemental Armament II", "Mobility", "Rage III"),
                        ("Magnified Area II", "Burgeon II", "Lightning Attunement", "Mobility", "Rage III"),
                        ("Magnified Area II", "Burgeon II", "Elemental Armament II", "Close Combat II", "Mobility"),
                        ("Magnified Area II", "Burgeon II", "Elemental Armament II", "Mobility", "Rage III"),
                        (
                            "Magnified Area II",
                            "Burgeon II",
                            "Elemental Armament II",
                            "Close Combat II",
                            "Rageforged II",
                        ),
                        (
                            "Magnified Area II",
                            "Burgeon II",
                            "Elemental Armament II",
                            "Close Combat II",
                            "Ancestral Call II",
                        ),
                    ]
                )
        if allow_lineage_gen:
            cyc_cands.extend(
                [
                    ("Brutality II", "Burgeon II", "Close Combat II", "Momentum", "Vorana's Siege"),
                    ("Vorana's Siege", "Momentum", "Burgeon II", "Mobility", "Rage III"),
                    ("Vorana's Siege", "Momentum", "Burgeon II", "Close Combat II", "Rage III"),
                    ("Vorana's Siege", "Momentum", "Burgeon II", "Close Combat II", "Mobility"),
                    ("Magnified Area II", "Momentum", "Burgeon II", "Rage III", "Uruk's Smelting"),
                    ("Burgeon II", "Close Combat II", "Momentum", "Rage III", "Uruk's Smelting"),
                ]
            )
            if has_ele_cyc:
                cyc_cands.extend(
                    [
                        ("Vorana's Siege", "Momentum", "Burgeon II", "Lightning Attunement", "Mobility"),
                        ("Vorana's Siege", "Momentum", "Burgeon II", "Elemental Armament II", "Mobility"),
                    ]
                )
        icry_cands = [
            ("Cooldown Recovery II", "Tireless"),
            ("Cooldown Recovery II", "Tireless", "Raging Cry"),
            ("Cooldown Recovery II", "Raging Cry"),
            ("Cooldown Recovery II", "Efficiency II"),
            ("Cooldown Recovery II", "Echoing Cry"),
        ]
        bc_cands = (
            [
                ("Cooldown Recovery II", "Rapid Attacks II", "Prolonged Duration II"),
                ("Cooldown Recovery II", "Rapid Attacks II", "Prolonged Duration II", "Mobility"),
                ("Cooldown Recovery II", "Rapid Attacks II"),
                ("Cooldown Recovery II", "Prolonged Duration II"),
            ]
            if bp.use_blade_conduit
            else [()]
        )

    # 4. Worldcutter (5 links) dynamically generated from Priority-1 legal pools!
    wc_pool_core = [
        "Close Combat II",
        "Fire Attunement",
        "Supercritical",
        "Heft",
        "Rapid Attacks II",
        "Heavy Swing",
        "Rageforged II",
        "Pure Brutality",
        "Brutality II",
        "Execute II",
        "Stoicism II",
        "Concentrated Area",
    ]
    if wants_impale_sup:
        wc_pool_core.append("Impale")

    wc_cands_set: set[tuple[str, ...]] = set()
    # Anchor 1: Combo Finisher II + Burgeon II + 3 supports (most natural synergy for 2H Worldcutter)
    wc_seed_triples: list[tuple[str, str, str]] = [
        ("Close Combat II", "Fire Attunement", "Supercritical"),
        ("Close Combat II", "Fire Attunement", "Heft"),
        ("Close Combat II", "Fire Attunement", "Rapid Attacks II"),
        ("Close Combat II", "Fire Attunement", "Heavy Swing"),
        ("Close Combat II", "Fire Attunement", "Rageforged II"),
        ("Close Combat II", "Fire Attunement", "Stoicism II"),
        ("Close Combat II", "Supercritical", "Heavy Swing"),
        ("Close Combat II", "Supercritical", "Rageforged II"),
        ("Close Combat II", "Supercritical", "Heft"),
        ("Close Combat II", "Supercritical", "Rapid Attacks II"),
        ("Close Combat II", "Supercritical", "Pure Brutality"),
        ("Close Combat II", "Supercritical", "Stoicism II"),
        ("Close Combat II", "Heavy Swing", "Heft"),
        ("Close Combat II", "Heavy Swing", "Rageforged II"),
        ("Close Combat II", "Rageforged II", "Heft"),
        ("Close Combat II", "Rageforged II", "Rapid Attacks II"),
        ("Close Combat II", "Rageforged II", "Pure Brutality"),
        ("Close Combat II", "Rageforged II", "Stoicism II"),
        ("Close Combat II", "Heft", "Rapid Attacks II"),
        ("Close Combat II", "Heft", "Pure Brutality"),
        ("Close Combat II", "Brutality II", "Heft"),
        ("Close Combat II", "Brutality II", "Rapid Attacks II"),
        ("Close Combat II", "Heavy Swing", "Pure Brutality"),
        ("Close Combat II", "Heavy Swing", "Execute II"),
        ("Close Combat II", "Pure Brutality", "Stoicism II"),
        ("Close Combat II", "Brutality II", "Heavy Swing"),
        ("Close Combat II", "Efficiency II", "Heavy Swing"),
        ("Close Combat II", "Efficiency II", "Heft"),
        ("Close Combat II", "Efficiency II", "Rapid Attacks II"),
        ("Close Combat II", "Efficiency II", "Rageforged II"),
        ("Close Combat II", "Efficiency II", "Supercritical"),
        ("Fire Attunement", "Supercritical", "Rageforged II"),
        ("Fire Attunement", "Supercritical", "Heft"),
        ("Fire Attunement", "Supercritical", "Rapid Attacks II"),
        ("Fire Attunement", "Supercritical", "Stoicism II"),
        ("Fire Attunement", "Supercritical", "Heavy Swing"),
        ("Supercritical", "Heavy Swing", "Rageforged II"),
        ("Supercritical", "Heft", "Rageforged II"),
        ("Supercritical", "Rapid Attacks II", "Rageforged II"),
        ("Heavy Swing", "Rageforged II", "Heft"),
    ]
    if not has_bm:
        wc_seed_triples.extend(
            [
                ("Close Combat II", "Fire Attunement", "Efficiency II"),
                ("Close Combat II", "Supercritical", "Efficiency II"),
                ("Close Combat II", "Rageforged II", "Efficiency II"),
                ("Close Combat II", "Heft", "Efficiency II"),
                ("Close Combat II", "Heavy Swing", "Efficiency II"),
                ("Close Combat II", "Concentrated Area", "Efficiency II"),
                ("Fire Attunement", "Supercritical", "Efficiency II"),
                ("Fire Attunement", "Rageforged II", "Efficiency II"),
                ("Fire Attunement", "Stoicism II", "Efficiency II"),
                ("Heavy Swing", "Rageforged II", "Efficiency II"),
            ]
        )
    if wants_impale_sup:
        wc_seed_triples.extend(
            [
                ("Close Combat II", "Heft", "Impale"),
                ("Close Combat II", "Rageforged II", "Impale"),
                ("Close Combat II", "Supercritical", "Impale"),
                ("Close Combat II", "Pure Brutality", "Impale"),
                ("Supercritical", "Heavy Swing", "Impale"),
                ("Supercritical", "Rageforged II", "Impale"),
            ]
        )
    if allow_lineage_gen:
        wc_seed_triples.extend(
            [
                ("Rakiata's Flow", "Fire Attunement", "Close Combat II"),
                ("Rakiata's Flow", "Fire Attunement", "Rageforged II"),
                ("Rakiata's Flow", "Fire Attunement", "Supercritical"),
                ("Rakiata's Flow", "Fire Attunement", "Stoicism II"),
                ("Rakiata's Flow", "Fire Attunement", "Elemental Armament II"),
                ("Rakiata's Flow", "Close Combat II", "Rageforged II"),
                ("Rakiata's Flow", "Close Combat II", "Supercritical"),
                ("Rakiata's Flow", "Close Combat II", "Rigwald's Ferocity"),
                ("Rakiata's Flow", "Fire Attunement", "Rigwald's Ferocity"),
                ("Rakiata's Flow", "Fire Attunement", "Atalui's Bloodletting"),
                ("Rakiata's Flow", "Fire Attunement", "Vorana's Siege"),
                ("Rakiata's Flow", "Supercritical", "Rageforged II"),
                ("Rakiata's Flow", "Supercritical", "Vorana's Siege"),
                ("Rakiata's Flow", "Supercritical", "Rigwald's Ferocity"),
                ("Rakiata's Flow", "Rageforged II", "Rigwald's Ferocity"),
                ("Rakiata's Flow", "Rageforged II", "Atalui's Bloodletting"),
                ("Rakiata's Flow", "Close Combat II", "Efficiency II"),
                ("Rakiata's Flow", "Rageforged II", "Efficiency II"),
                ("Rakiata's Flow", "Vorana's Siege", "Efficiency II"),
                ("Close Combat II", "Rageforged II", "Atalui's Bloodletting"),
                ("Close Combat II", "Rageforged II", "Rigwald's Ferocity"),
                ("Close Combat II", "Rageforged II", "Vorana's Siege"),
                ("Close Combat II", "Vorana's Siege", "Atalui's Bloodletting"),
                ("Close Combat II", "Supercritical", "Atalui's Bloodletting"),
                ("Close Combat II", "Supercritical", "Rigwald's Ferocity"),
                ("Close Combat II", "Supercritical", "Vorana's Siege"),
                ("Close Combat II", "Pure Brutality", "Atalui's Bloodletting"),
                ("Close Combat II", "Heavy Swing", "Atalui's Bloodletting"),
                ("Close Combat II", "Fire Attunement", "Atalui's Bloodletting"),
                ("Close Combat II", "Silas' Hunger", "Supercritical"),
                ("Supercritical", "Rageforged II", "Atalui's Bloodletting"),
                ("Supercritical", "Rageforged II", "Rigwald's Ferocity"),
                ("Supercritical", "Pure Brutality", "Atalui's Bloodletting"),
                ("Supercritical", "Vorana's Siege", "Rigwald's Ferocity"),
                ("Fire Attunement", "Vorana's Siege", "Rigwald's Ferocity"),
                ("Fire Attunement", "Rageforged II", "Atalui's Bloodletting"),
                # Zerphi's Infamy (`sup_str.lua:8916-8959`: 50% more Dmg, +50% inc AoE, 50 Glory = 1,000 Life on OTHER skills!)
                ("Rakiata's Flow", "Close Combat II", "Zerphi's Infamy"),
                ("Rakiata's Flow", "Fire Attunement", "Zerphi's Infamy"),
                ("Rakiata's Flow", "Rageforged II", "Zerphi's Infamy"),
                ("Rakiata's Flow", "Supercritical", "Zerphi's Infamy"),
                ("Rakiata's Flow", "Heavy Swing", "Zerphi's Infamy"),
                ("Rakiata's Flow", "Rigwald's Ferocity", "Zerphi's Infamy"),
                ("Close Combat II", "Heavy Swing", "Zerphi's Infamy"),
                ("Close Combat II", "Rageforged II", "Zerphi's Infamy"),
                ("Close Combat II", "Supercritical", "Zerphi's Infamy"),
                ("Close Combat II", "Atalui's Bloodletting", "Zerphi's Infamy"),
                ("Close Combat II", "Rigwald's Ferocity", "Zerphi's Infamy"),
                ("Close Combat II", "Vorana's Siege", "Zerphi's Infamy"),
                ("Heavy Swing", "Rageforged II", "Zerphi's Infamy"),
                ("Supercritical", "Rageforged II", "Zerphi's Infamy"),
                ("Fire Attunement", "Rageforged II", "Zerphi's Infamy"),
                # Uruk's Smelting (`sup_str.lua:8418-8454`) + Exploit Weakness honest Endgame competition
                ("Close Combat II", "Rageforged II", "Uruk's Smelting"),
                ("Close Combat II", "Heavy Swing", "Uruk's Smelting"),
                ("Close Combat II", "Rageforged II", "Exploit Weakness"),
            ]
        )
        if wants_impale_sup:
            wc_seed_triples.extend(
                [
                    ("Rakiata's Flow", "Fire Attunement", "Impale"),
                    ("Close Combat II", "Atalui's Bloodletting", "Impale"),
                    ("Supercritical", "Rigwald's Ferocity", "Impale"),
                    ("Rageforged II", "Atalui's Bloodletting", "Impale"),
                ]
            )
    if t in ("early", "mid"):
        # Early/Mid: 4-support Worldcutter (0 Perfect Jeweller's Orbs, saving 1.63 Div total!)
        # keeps Early strictly cheaper than Mid AND leaves >= 1.9 Div headroom on Mid for unpriced rares!
        wc_mid_pairs: list[tuple[str, str]] = [
            ("Close Combat II", "Rageforged II"),
            ("Close Combat II", "Heavy Swing"),
            ("Close Combat II", "Heft"),
            ("Close Combat II", "Fire Attunement"),
            ("Close Combat II", "Supercritical"),
            ("Close Combat II", "Pure Brutality"),
            ("Close Combat II", "Brutality II"),
            ("Close Combat II", "Efficiency II"),
            ("Heavy Swing", "Rageforged II"),
            ("Heavy Swing", "Efficiency II"),
            ("Heft", "Rageforged II"),
            ("Heft", "Efficiency II"),
            ("Fire Attunement", "Rageforged II"),
            ("Fire Attunement", "Efficiency II"),
            ("Fire Attunement", "Supercritical"),
            ("Supercritical", "Rageforged II"),
        ]
        if wants_impale_sup:
            wc_mid_pairs.extend([("Close Combat II", "Impale"), ("Rageforged II", "Impale")])
        for a, b in wc_mid_pairs:
            wc_cands_set.add(("Combo Finisher II", "Burgeon II", a, b))
        wc_cands_set.add(("Burgeon II", "Hourglass", "Heft", "Rageforged II"))
        wc_cands_set.add(("Ancestral Call II", "Burgeon II", "Heavy Swing", "Rageforged II"))
        wc_cands_set.add(("Ancestral Call II", "Burgeon II", "Close Combat II", "Rageforged II"))
    else:
        for a, b, c in wc_seed_triples:
            wc_cands_set.add(("Combo Finisher II", "Burgeon II", a, b, c))
        # Also test Culmination II, legal non-Combo Hourglass, and Dec 16 #2 WC (`Thefatรำดาบ`) Ancestral Call II setup!
        wc_cands_set.add(("Culmination II", "Burgeon II", "Close Combat II", "Fire Attunement", "Supercritical"))
        wc_cands_set.add(("Culmination II", "Burgeon II", "Close Combat II", "Rageforged II", "Supercritical"))
        wc_cands_set.add(("Burgeon II", "Hourglass", "Heft", "Heavy Swing", "Rageforged II"))
        wc_cands_set.add(("Ancestral Call II", "Brutality II", "Burgeon II", "Heavy Swing", "Rageforged II"))
        wc_cands_set.add(("Ancestral Call II", "Burgeon II", "Close Combat II", "Heavy Swing", "Rageforged II"))
        wc_cands_set.add(("Combo Finisher II", "Burgeon II", "Close Combat II", "Vampirism", "Heavy Swing"))
        wc_cands_set.add(("Combo Finisher II", "Burgeon II", "Close Combat II", "Blazing Critical", "Heavy Swing"))
        if allow_lineage_gen:
            wc_cands_set.add(("Combo Finisher II", "Burgeon II", "Close Combat II", "Meginord's Pride", "Heavy Swing"))
            wc_cands_set.add(
                ("Combo Finisher II", "Burgeon II", "Rakiata's Flow", "Close Combat II", "Blazing Critical")
            )
            wc_cands_set.add(
                ("Culmination II", "Burgeon II", "Rakiata's Flow", "Fire Attunement", "Rigwald's Ferocity")
            )
            wc_cands_set.add(
                ("Combo Finisher II", "Rakiata's Flow", "Fire Attunement", "Supercritical", "Rigwald's Ferocity")
            )
            wc_cands_set.add(
                ("Combo Finisher II", "Close Combat II", "Supercritical", "Vorana's Siege", "Atalui's Bloodletting")
            )
    wc_cands = sorted(wc_cands_set)

    # 5. Sandblast (3-4 links) candidates — includes Hourglass (10s CD << ~30s Glory cadence) & Rageforged II!
    sb_cands_base: list[tuple[str, ...]] = [
        ("Close Combat II", "Heft", "Magnified Area II"),
        ("Close Combat II", "Hourglass", "Rageforged II", "Supercritical"),
        ("Close Combat II", "Hourglass", "Rageforged II", "Heavy Swing"),
        ("Close Combat II", "Hourglass", "Rageforged II", "Fire Attunement"),
        ("Close Combat II", "Hourglass", "Rageforged II", "Heft"),
        ("Close Combat II", "Hourglass", "Heavy Swing", "Supercritical"),
        ("Close Combat II", "Hourglass", "Fire Attunement", "Supercritical"),
        ("Close Combat II", "Rageforged II", "Heavy Swing", "Supercritical"),
        ("Close Combat II", "Rageforged II", "Fire Attunement", "Supercritical"),
        ("Close Combat II", "Rageforged II", "Heavy Swing", "Heft"),
        ("Close Combat II", "Supercritical", "Heavy Swing", "Heft"),
        ("Close Combat II", "Supercritical", "Pure Brutality", "Heavy Swing"),
        ("Close Combat II", "Supercritical", "Fire Attunement", "Stoicism II"),
        ("Close Combat II", "Fire Attunement", "Heavy Swing", "Stoicism II"),
        ("Close Combat II", "Pure Brutality", "Heavy Swing", "Execute II"),
        ("Close Combat II", "Brutality II", "Heavy Swing", "Supercritical"),
        ("Close Combat II", "Heavy Swing", "Heft", "Stoicism II"),
        ("Close Combat II", "Concentrated Area", "Heavy Swing", "Heft"),
        ("Close Combat II", "Concentrated Area", "Heavy Swing", "Execute II"),
    ]
    if not has_bm:
        sb_cands_base.extend(
            [
                ("Close Combat II", "Hourglass", "Rageforged II", "Efficiency II"),
                ("Close Combat II", "Supercritical", "Fire Attunement", "Efficiency II"),
                ("Close Combat II", "Heavy Swing", "Heft", "Efficiency II"),
            ]
        )
    if allow_lineage_gen:
        sb_cands_base.extend(
            [
                ("Close Combat II", "Hourglass", "Rageforged II", "Vorana's Siege"),
                ("Close Combat II", "Hourglass", "Rageforged II", "Atalui's Bloodletting"),
                ("Close Combat II", "Hourglass", "Rageforged II", "Rigwald's Ferocity"),
                ("Close Combat II", "Supercritical", "Heavy Swing", "Atalui's Bloodletting"),
                ("Close Combat II", "Supercritical", "Heavy Swing", "Rigwald's Ferocity"),
                ("Close Combat II", "Supercritical", "Heavy Swing", "Vorana's Siege"),
                ("Close Combat II", "Fire Attunement", "Stoicism II", "Vorana's Siege"),
                ("Close Combat II", "Pure Brutality", "Heavy Swing", "Atalui's Bloodletting"),
                ("Close Combat II", "Hourglass", "Rageforged II", "Zerphi's Infamy"),
                ("Close Combat II", "Supercritical", "Heavy Swing", "Zerphi's Infamy"),
                ("Close Combat II", "Hourglass", "Rageforged II", "Uruk's Smelting"),
            ]
        )

    if allow_lineage_gen and lin_budget_cap is not None:
        cyc_cands = [c for c in cyc_cands if _bar_tuple_lineage_affordable(c)]
        wc_cands = [c for c in wc_cands if _bar_tuple_lineage_affordable(c)]
        sb_cands_base = [c for c in sb_cands_base if _bar_tuple_lineage_affordable(c)]
        bb_cands = [c for c in bb_cands if _bar_tuple_lineage_affordable(c)]
        rd_cands = [c for c in rd_cands if _bar_tuple_lineage_affordable(c)]

    def _is_bar_legal(wc_s, sb_s, bb_s, ss_s, wb_s, cyc_s, icry_s, bc_s=(), smark_s=(), rd_s=()) -> bool:
        # Priority-1 SkillType exclusions:
        # - Hourglass adds Cooldown (sup_int.lua:5613), which Combo Finisher II excludes (sup_dex.lua:1409).
        # - Combo Finisher II adds HasUsageCondition (sup_dex.lua:1408), which Ancestral Call excludes (sup_str.lua:142).
        if "Hourglass" in wc_s and "Combo Finisher II" in wc_s:
            return False
        if ("Ancestral Call I" in wc_s or "Ancestral Call II" in wc_s) and "Combo Finisher II" in wc_s:
            return False
        bar = [
            ("Worldcutter", list(wc_s)),
            ("Sandblast", list(sb_s)),
            ("Bloodied Blade", list(bb_s)),
            ("Sand Scour", list(ss_s)),
            ("War Banner", list(wb_s)),
            ("Cyclone", list(cyc_s)),
            ("Infernal Cry", list(icry_s)),
        ]
        if bp.use_blade_conduit and bc_s:
            bar.append(("Blade Conduit", list(bc_s)))
        if bp.use_smark and smark_s:
            bar.append(("Sniper's Mark", list(smark_s)))
        if rd_s:
            bar.append(("Rending Dash", list(rd_s)))
        if not allow_lineage:
            for _, slist in bar:
                for sn in slist:
                    if GM.get_gem_meta(sn).is_lineage:
                        return False
        if lin_budget_cap is not None:
            # Enforce verified 2026-12-16 Lineage support cost cap across all active skills
            active_lin_cost = 0.0
            for sk_nm, slist in bar:
                if sk_nm == "Bloodied Blade" and not bp.use_bloodied_blade:
                    continue
                if sk_nm == "Sand Scour" and not bp.use_sand_scour:
                    continue
                if sk_nm == "Sandblast" and not bp.use_sandblast:
                    continue
                for sn in slist:
                    if GM.get_gem_meta(sn).is_lineage:
                        lp = lin_prices.get(sn)
                        if lp is None:
                            return False
                        active_lin_cost += float(lp["price_div"])
            if active_lin_cost > lin_budget_cap + 1e-9:
                return False
        errs = GM.validate_skill_bar_legality(bar, char_lv=char_lv, max_lineage_count=1)
        return len(errs) == 0

    def _eval_cfg(
        wc_s, sb_s, bb_s, ss_s, wb_s, cyc_s, icry_s, bc_s=(), smark_s=(), rd_s=()
    ) -> tuple[float, dict | None]:
        if not _is_bar_legal(wc_s, sb_s, bb_s, ss_s, wb_s, cyc_s, icry_s, bc_s, smark_s, rd_s):
            return -1e18, None
        bp_try = dataclasses.replace(
            bp,
            wc_supports=wc_s,
            sb_supports=sb_s,
            bb_supports=bb_s,
            ss_supports=ss_s,
            wb_supports=wb_s,
            cyc_supports=cyc_s,
            icry_supports=icry_s,
            bc_supports=(bc_s if bc_s else bp.bc_supports),
            smark_supports=(smark_s if smark_s else bp.smark_supports),
            rd_supports=(rd_s if rd_s else bp.rd_supports),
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

    def _eval_batch(cfgs: list[tuple]) -> list[tuple]:
        to_run: list[tuple[int, tuple]] = []
        for idx_c, cfg in enumerate(cfgs):
            if cfg in eval_cache:
                continue
            if not _is_bar_legal(*cfg):
                eval_cache[cfg] = (-1e18, None)
                continue
            to_run.append((idx_c, cfg))
        if to_run:
            if pool is not None and travel_allocs is None and len(to_run) >= 1:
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
                            cyc_supports=cfg[5],
                            icry_supports=cfg[6],
                            bc_supports=(cfg[7] if len(cfg) > 7 and cfg[7] else bp.bc_supports),
                            smark_supports=(cfg[8] if len(cfg) > 8 and cfg[8] else bp.smark_supports),
                            rd_supports=(cfg[9] if len(cfg) > 9 and cfg[9] else bp.rd_supports),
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
                        False,  # enforce_price_cap: match scalar _eval_cfg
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

    # Coordinate-ascent search over all active skills (including Blade Conduit when enabled):
    # Sweep 1 searches full candidate pools per skill; Sweep 2 re-checks top-ranked candidates jointly!
    best_bb = bb_cands[0]
    best_ss = ss_cands[0]
    best_wb = wb_cands[-1]
    best_wc = wc_cands[0]
    best_sb = sb_cands_base[0]
    best_cyc = cyc_cands[0]
    best_icry = icry_cands[0]
    best_bc = bc_cands[0]
    best_smark = smark_cands[0]
    best_rd = rd_cands[0]
    _init_cfg = (best_wc, best_sb, best_bb, best_ss, best_wb, best_cyc, best_icry, best_bc, best_smark, best_rd)
    if pool is not None and travel_allocs is None:
        _init_row = _eval_batch([_init_cfg])[0]
        best_sc, best_res = _init_row[-2], _init_row[-1]
    else:
        best_sc, best_res = _eval_cfg(*_init_cfg)
        eval_cache[_init_cfg] = (best_sc, best_res)

    if best_res is None:
        # When default 1.2x-cost supports are jointly unsustaining, try low-cost Efficiency/Mobility seeds (plus any
        # caller-supplied blueprint supports) so coordinate ascent begins from a legal sustaining state.
        def _low_cost_seed(cands: Sequence[tuple[str, ...]], bp_s: tuple[str, ...] | None) -> tuple[str, ...]:
            if bp_s and ("Efficiency II" in bp_s or "Efficiency I" in bp_s or "Mobility" in bp_s):
                return tuple(bp_s)
            for tag in ("Efficiency II", "Efficiency I", "Mobility"):
                for cand_t in cands:
                    if tag in cand_t:
                        return cand_t
            return cands[0]

        _lc_wc = _low_cost_seed(wc_cands, bp.wc_supports)
        _lc_cyc = _low_cost_seed(cyc_cands, bp.cyc_supports)
        _lc_icry = _low_cost_seed(icry_cands, bp.icry_supports)
        _lc_cfg = (_lc_wc, best_sb, best_bb, best_ss, best_wb, _lc_cyc, _lc_icry, best_bc, best_smark, best_rd)
        if _lc_cfg != _init_cfg:
            _lc_row = _eval_batch([_lc_cfg])[0]
            if _lc_row[-1] is not None:
                best_wc, best_cyc, best_icry = _lc_wc, _lc_cyc, _lc_icry
                best_sc, best_res = _lc_row[-2], _lc_row[-1]

    # 1. Sweep War Banner (only when War Banner is active in Spirit preset!)
    _want_wb_sp = ("wb" in str(bp.spirit_preset or "").lower()) if bp.spirit_preset else True
    if _want_wb_sp and len(wb_cands) > 1:
        wb_batch = [
            (best_wc, best_sb, best_bb, best_ss, wb_s, best_cyc, best_icry, best_bc, best_smark, best_rd)
            for wb_s in wb_cands
        ]
        for _, _, _, _, wb_s, _, _, _, _, _, sc, r in _eval_batch(wb_batch):
            if sc > best_sc and r is not None:
                best_sc, best_res, best_wb = sc, r, wb_s

    # 2. Sweep full Worldcutter candidate pool
    wc_batch = [
        (wc_s, best_sb, best_bb, best_ss, best_wb, best_cyc, best_icry, best_bc, best_smark, best_rd)
        for wc_s in wc_cands
    ]
    wc_ranked: list[tuple[float, tuple[str, ...]]] = []
    for wc_s, _, _, _, _, _, _, _, _, _, sc, r in _eval_batch(wc_batch):
        if r is not None:
            wc_ranked.append((sc, wc_s))
        if sc > best_sc and r is not None:
            best_sc, best_res, best_wc = sc, r, wc_s
    wc_ranked.sort(key=lambda kv: -kv[0])
    top_wc = [w for _, w in wc_ranked[:6]] or [best_wc]

    # 3. Sweep Cyclone, Infernal Cry, Blade Conduit, Sniper's Mark, & Rending Dash separately
    cyc_batch = [
        (best_wc, best_sb, best_bb, best_ss, best_wb, cyc_s, best_icry, best_bc, best_smark, best_rd)
        for cyc_s in cyc_cands
    ]
    for _, _, _, _, _, cyc_s, _, _, _, _, sc, r in _eval_batch(cyc_batch):
        if sc > best_sc and r is not None:
            best_sc, best_res, best_cyc = sc, r, cyc_s
    # 3a. Local 1-slot Mobility/DPS/Offensive polish around `best_cyc` (guarantees consistency with benchmark probes!)
    local_cyc: list[tuple[str, ...]] = []
    if "Mobility" not in best_cyc:
        for i_c, old_c in enumerate(best_cyc):
            if old_c == "Magnified Area II":
                continue
            local_cyc.append((*best_cyc[:i_c], "Mobility", *best_cyc[i_c + 1 :]))
    else:
        idx_mob = best_cyc.index("Mobility")
        for rep_c in (
            "Close Combat II",
            "Heft",
            "Elemental Armament II",
            "Pure Brutality",
            "Brutality II",
            "Rapid Attacks II",
            "Lightning Attunement",
            "Rageforged II",
            "Ancestral Call II",
        ):
            if rep_c not in best_cyc:
                local_cyc.append((*best_cyc[:idx_mob], rep_c, *best_cyc[idx_mob + 1 :]))
    if local_cyc:
        loc_batch = [
            (best_wc, best_sb, best_bb, best_ss, best_wb, cyc_s, best_icry, best_bc, best_smark, best_rd)
            for cyc_s in local_cyc
        ]
        for _, _, _, _, _, cyc_s, _, _, _, _, sc, r in _eval_batch(loc_batch):
            if sc > best_sc and r is not None:
                best_sc, best_res, best_cyc = sc, r, cyc_s

    if bp.use_icry and len(icry_cands) > 1:
        ic_batch = [
            (best_wc, best_sb, best_bb, best_ss, best_wb, best_cyc, ic_s, best_bc, best_smark, best_rd)
            for ic_s in icry_cands
        ]
        for _, _, _, _, _, _, ic_s, _, _, _, sc, r in _eval_batch(ic_batch):
            if sc > best_sc and r is not None:
                best_sc, best_res, best_icry = sc, r, ic_s
    if bp.use_blade_conduit and len(bc_cands) > 1:
        bc_batch = [
            (best_wc, best_sb, best_bb, best_ss, best_wb, best_cyc, best_icry, bc_s, best_smark, best_rd)
            for bc_s in bc_cands
        ]
        for _, _, _, _, _, _, _, bc_s, _, _, sc, r in _eval_batch(bc_batch):
            if sc > best_sc and r is not None:
                best_sc, best_res, best_bc = sc, r, bc_s
    if bp.use_smark and len(smark_cands) > 1:
        sm_batch = [
            (best_wc, best_sb, best_bb, best_ss, best_wb, best_cyc, best_icry, best_bc, sm_s, best_rd)
            for sm_s in smark_cands
        ]
        for _, _, _, _, _, _, _, _, sm_s, _, sc, r in _eval_batch(sm_batch):
            if sc > best_sc and r is not None:
                best_sc, best_res, best_smark = sc, r, sm_s
    if getattr(bp, "use_rending_dash", True) and len(rd_cands) > 1:
        rd_batch = [
            (best_wc, best_sb, best_bb, best_ss, best_wb, best_cyc, best_icry, best_bc, best_smark, rd_s)
            for rd_s in rd_cands
        ]
        for _, _, _, _, _, _, _, _, _, rd_s, sc, r in _eval_batch(rd_batch):
            if sc > best_sc and r is not None:
                best_sc, best_res, best_rd = sc, r, rd_s

    # 4. Sweep Bloodied Blade & Sand Scour ONLY when active (Open Wound / Perpetual Charge / Fire Attunement / Heft)
    if bp.use_bloodied_blade and len(bb_cands) > 1:
        bb_batch = [
            (best_wc, best_sb, bb_s, best_ss, best_wb, best_cyc, best_icry, best_bc, best_smark, best_rd)
            for bb_s in bb_cands
        ]
        for _, _, bb_s, _, _, _, _, _, _, _, sc, r in _eval_batch(bb_batch):
            if sc > best_sc and r is not None:
                best_sc, best_res, best_bb = sc, r, bb_s
    if bp.use_sand_scour and len(ss_cands) > 1:
        ss_batch = [
            (best_wc, best_sb, best_bb, ss_s, best_wb, best_cyc, best_icry, best_bc, best_smark, best_rd)
            for ss_s in ss_cands
        ]
        for _, _, _, ss_s, _, _, _, _, _, _, sc, r in _eval_batch(ss_batch):
            if sc > best_sc and r is not None:
                best_sc, best_res, best_ss = sc, r, ss_s

    # 5. Sweep Sandblast & Joint WC x SB ONLY when Sandblast is active!
    if bp.use_sandblast:
        sb_batch = [
            (best_wc, sb_s, best_bb, best_ss, best_wb, best_cyc, best_icry, best_bc, best_smark, best_rd)
            for sb_s in sb_cands_base
        ]
        sb_ranked: list[tuple[float, tuple[str, ...]]] = []
        for _, sb_s, _, _, _, _, _, _, _, _, sc, r in _eval_batch(sb_batch):
            if r is not None:
                sb_ranked.append((sc, sb_s))
            if sc > best_sc and r is not None:
                best_sc, best_res, best_sb = sc, r, sb_s
        sb_ranked.sort(key=lambda kv: -kv[0])
        top_sb = [s for _, s in sb_ranked[:4]] or [best_sb]
        # Ensure Lineage-swap Sandblast candidates (`Zerphi's Infamy`, `Uruk's Smelting`) always reach joint WC x SB
        # even when `best_wc` already held that Lineage gem during step 5 (enforcing `Limit: 1` fairly across both!).
        if allow_lineage_gen:
            for _sb_swap in (
                ("Close Combat II", "Hourglass", "Rageforged II", "Zerphi's Infamy"),
                ("Close Combat II", "Hourglass", "Rageforged II", "Uruk's Smelting"),
            ):
                if _sb_swap in sb_cands_base and _sb_swap not in top_sb:
                    top_sb.append(_sb_swap)

        # 6. Joint top-WC x top-SB cross-check (catches Lineage swap between WC & SB, e.g. Atalui/Rigwald/Vorana/Zerphi!)
        joint_batch = [
            (wc_s, sb_s, best_bb, best_ss, best_wb, best_cyc, best_icry, best_bc, best_smark, best_rd)
            for wc_s in top_wc
            for sb_s in top_sb
        ]
        for wc_s, sb_s, _, _, _, _, _, _, _, _, sc, r in _eval_batch(joint_batch):
            if sc > best_sc and r is not None:
                best_sc, best_res, best_wc, best_sb = sc, r, wc_s, sb_s

    if best_res is None:
        raise RuntimeError(f"search_maa_supports: no legal sustaining support combo found for tier={tier!r}")
    out_map = {
        "Worldcutter": best_wc,
        "Sandblast": best_sb,
        "Bloodied Blade": best_bb,
        "Sand Scour": best_ss,
        "War Banner": best_wb,
        "Cyclone": best_cyc,
        "Infernal Cry": best_icry,
        "Rending Dash": best_rd,
    }
    if bp.use_blade_conduit:
        out_map["Blade Conduit"] = best_bc
    if bp.use_smark:
        out_map["Sniper's Mark"] = best_smark
    if bp.use_slicing_winds:
        sw_cands: list[tuple[str, ...]] = [
            ("Brutality II", "Prolonged Duration II", "Heft", "Magnified Area II", "Perpetual Charge"),
            ("Brutality II", "Prolonged Duration II", "Heightened Charges", "Heft", "Perpetual Charge"),
            ("Brutality II", "Prolonged Duration II", "Heightened Charges", "Magnified Area II", "Perpetual Charge"),
            ("Brutality II", "Prolonged Duration II", "Heft", "Perpetual Charge"),
            ("Brutality II", "Prolonged Duration II", "Heft", "Magnified Area II"),
            ("Brutality II", "Prolonged Duration II", "Heft", "Execute II"),
            ("Brutality II", "Prolonged Duration II", "Heft", "Efficiency II"),
        ]
        best_sw = tuple(bp.slicing_winds_supports or v4.DEFAULT_SLICING_WINDS_SUPPORTS)
        best_sw_sc = -1e18
        for sw_s in sw_cands:
            sw_bar_try = [
                ("Worldcutter", list(best_wc)),
                ("Cyclone", list(best_cyc)),
                ("Slicing Winds", list(sw_s)),
            ]
            if GM.validate_skill_bar_legality(sw_bar_try, char_lv=char_lv, max_lineage_count=1):
                continue
            bp_sw = dataclasses.replace(
                bp,
                wc_supports=best_wc,
                sb_supports=best_sb,
                bb_supports=best_bb,
                ss_supports=best_ss,
                wb_supports=best_wb,
                cyc_supports=best_cyc,
                icry_supports=best_icry,
                bc_supports=(best_bc if bp.use_blade_conduit else bp.bc_supports),
                smark_supports=(best_smark if bp.use_smark else bp.smark_supports),
                rd_supports=best_rd,
                slicing_winds_supports=sw_s,
                chase_use_atalui=("Atalui's Bloodletting" in best_wc),
            )
            try:
                r_sw = v4.simulate_v3_build_tier(
                    bp_sw,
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
                continue
            if not r_sw["offense"]["sustain_detail"].get("sustain_ok", False):
                continue
            if r_sw["spirit"]["used"] > r_sw["spirit"]["total"]:
                continue
            sw_info_r = (r_sw.get("optional_skills") or {}).get("Slicing Winds") or {}
            sc_sw = (
                _maa_loadout_objective(r_sw)
                + 0.02 * float(sw_info_r.get("map_uptime", 0.0))
                + 0.005 * len(sw_s)
                + (0.01 if "Magnified Area II" in sw_s else 0.0)
            )
            if sc_sw > best_sw_sc:
                best_sw_sc = sc_sw
                best_sw = sw_s
                best_res = r_sw
        out_map["Slicing Winds"] = best_sw
    return out_map, best_res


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
        is_dw=(bp.weapon_mode in ("crit_dw", "crit_dw_2h")),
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


# Whole-build budget targets (user-specified: 6 Div Mid, 25 Div Late; expensive alternatives kept separately).
# Enforced using committed 2026-12-16 Conquerors of Wraeclast snapshots (`special_variant_market_2026-12-16.json`
# + `economy_snapshot_2026_12_16.json`), covering uniques/variants, runes/soul cores, anoints, exported uncut gems,
# quality prisms, Jeweller's orbs, Lineage supports, and modeled jewels — leaving honest headroom strictly for the
# unpriced rare gear slots + non-unique flasks/charms.
MAA_WHOLE_BUILD_TARGETS_DIV: dict[str, float | None] = {
    "early": 5.0,
    "mid": 6.0,
    "late": 25.0,
    "chase": None,
}
# Unified whole-build budget (docs/BUILD_PRINCIPLES.md:54-65): NO rigid per-slot sub-caps for jewels,
# anoints, or Late Lineage supports — unused Div from cheap gear flows freely into jewels, anoints,
# or (Late only) Lineage supports up to the single stage budget ceiling.
# Early & Mid strictly forbid Lineage supports (`0.0`, docs/BUILD_PRINCIPLES.md:62-63).
MAA_WHOLE_BUILD_KNOWN_SUBTOTAL_CAPS_DIV: dict[str, float | None] = {
    "early": 4.0,
    "mid": 4.5,
    "late": 15.0,
    "chase": None,
}
MAA_WHOLE_BUILD_JEWEL_SUBCAPS_DIV: dict[str, float | None] = dict(MAA_WHOLE_BUILD_TARGETS_DIV)
MAA_LINEAGE_SUPPORT_BUDGET_DIV: dict[str, float | None] = {
    "early": 0.0,
    "mid": 0.0,
    "late": MAA_WHOLE_BUILD_KNOWN_SUBTOTAL_CAPS_DIV["late"],
    "chase": None,
}
MAA_ANOINT_BUDGET_DIV: dict[str, float | None] = dict(MAA_WHOLE_BUILD_TARGETS_DIV)


def compute_maa_remaining_budget_div(
    tier: str,
    other_known_cost_div: float,
    *,
    reserve_margin_div: float = 0.0,
    use_known_subtotal_cap: bool = True,
) -> float | None:
    """Return remaining unified whole-build Div headroom for a slot/category after subtracting other known costs.

    Returns `None` for uncapped `chase`. Never applies rigid per-slot sub-caps so unused budget from
    cheap gear flows freely into higher-ROI jewels, anoints, or (Late only) Lineage supports.
    """
    t = str(tier).strip().lower()
    cap_table = MAA_WHOLE_BUILD_KNOWN_SUBTOTAL_CAPS_DIV if use_known_subtotal_cap else MAA_WHOLE_BUILD_TARGETS_DIV
    cap = cap_table.get(t)
    if cap is None:
        return None
    return max(0.0, round(float(cap) - float(other_known_cost_div) - float(reserve_margin_div), 2))


def _remaining_lineage_budget_div(
    tier: str,
    res_hint: Mapping[str, object] | None,
    bp: v4.V3Blueprint,
    items: Sequence[v4.v2_mod.LiteralItem],
    anoint_name: str = "",
    special_variants: Sequence[dict] = (),
    *,
    reserve_margin_div: float = 0.05,
) -> float | None:
    """Compute remaining unified known-subtotal headroom available for Lineage supports in `tier`.

    Returns `0.0` for Early/Mid (strictly forbidden), `None` for uncapped Chase, and
    `compute_maa_remaining_budget_div("late", non_lineage_known_div)` for Late.
    """
    t = str(tier).strip().lower()
    if t in ("early", "mid"):
        return 0.0
    if t == "chase" or res_hint is None:
        return None if t == "chase" else MAA_WHOLE_BUILD_KNOWN_SUBTOTAL_CAPS_DIV.get(t)
    rec = dict(res_hint)
    rec["searched_supports"] = _support_map(bp)
    rec["spirit_preset"] = str(bp.spirit_preset or "")
    rec["heralds"] = list(bp.heralds)
    led = build_maa_whole_build_cost_ledger(t, rec, list(items), list(special_variants), anoint_name=str(anoint_name))
    cur_lin = float((led.get("verified_snapshot_breakdown") or {}).get("lineage_supports_div", 0.0))
    non_lin = max(0.0, float(led.get("combined_known_subtotal_div", 0.0)) - cur_lin)
    return compute_maa_remaining_budget_div(t, non_lin, reserve_margin_div=reserve_margin_div)


def select_joint_maa_karui_lesson(rows_by_tier: Mapping[str, dict]) -> str:
    """Select one shared Act 4 Karui Lesson (`kaom` vs `rakiata`) jointly across endgame tiers.

    Act 4's Karui Lesson is a one-time blessing (`data/poe2db_1.0/Quest_us.txt:720-736, 1064-1068`)
    and `builder.py` exports a single shared lesson for the entire 10-stage pack. Ranks `kaom` vs
    `rakiata` by `(tiers_passing_all_gates, sum_of_objectives)` across available tiers so every stage
    from Act 4 through Chase uses the exact same simulated and exported blessing.
    """
    tiers = [t for t in ("early", "mid", "late", "chase") if t in rows_by_tier]
    if not tiers:
        return "kaom"
    best_key: tuple[int, float] | None = None
    best_kl = "kaom"
    for kl in ("kaom", "rakiata"):
        n_ok = 0
        tot_obj = 0.0
        for t in tiers:
            trial = dict(rows_by_tier[t], karui_lesson=kl)
            try:
                res, *_ = _replay_tier(t, trial, impale_max_states=64)
            except (ValueError, RuntimeError, AssertionError):
                tot_obj -= 100.0
                continue
            if meets_all_tier_gates(res, t, use_search_margin=False) and res["bossing"]["sustain_ok"]:
                n_ok += 1
            tot_obj += _maa_loadout_objective(res)
        key = (n_ok, round(tot_obj, 9))
        if best_key is None or key > best_key:
            best_key = key
            best_kl = kl
    return best_kl


@functools.lru_cache(maxsize=1)
def _load_committed_market_snapshot() -> dict:
    p = Path("data/poe2db_1.0/special_variant_market_2026-12-16.json")
    if not p.exists():
        p = Path(__file__).resolve().parents[3] / "data" / "poe2db_1.0" / "special_variant_market_2026-12-16.json"
    return json.loads(p.read_text(encoding="utf-8"))


@functools.lru_cache(maxsize=1)
def _load_maa_economy_snapshot() -> dict:
    p = Path(_P.REPO_ROOT) / "src" / "sebbuild_poe2" / "invoker" / "economy_snapshot_2026_12_18.json"
    return json.loads(p.read_text(encoding="utf-8"))


@functools.lru_cache(maxsize=1)
def _delirium_norm_prices() -> dict[str, tuple[str, float]]:
    delir = (_load_maa_economy_snapshot().get("categories") or {}).get("Delirium") or {}
    return {
        re.sub(r"[^a-z]", "", k.lower()): (k, float(v["price_div"]))
        for k, v in delir.items()
        if not k.startswith("Ancient ")
    }


def _verified_anoint_price_div(notable_nid: str | None) -> tuple[float | None, list[tuple[str, float]]]:
    """Return exact verified 2026-12-16 Delirium emotion recipe cost for an anointable notable node ID."""
    if not notable_nid:
        return 0.0, []
    nd = v4.RAW_NODES.get(str(notable_nid))
    rec = (nd or {}).get("recipe") or []
    if not rec:
        return None, []
    norm = _delirium_norm_prices()
    parts: list[tuple[str, float]] = []
    for em in rec:
        hit = norm.get(re.sub(r"[^a-z]", "", str(em).lower()))
        if hit is None:
            return None, []
        parts.append(hit)
    return round(sum(p for _, p in parts), 4), parts


def _normalize_augment_market_name(aug_name: str) -> str:
    return re.sub(r"\s*\((?:Weapon|Armour|Helmet|Gloves|Boots|Body|Martial Weapon)\)\s*$", "", str(aug_name)).strip()


def build_maa_whole_build_cost_ledger(
    tier: str,
    res: dict,
    items: Sequence[v4.v2_mod.LiteralItem],
    sv_adopted: Sequence[dict] = (),
    *,
    anoint_name: str = "",
) -> dict:
    """Build an auditable whole-build cost ledger using committed 2026-12-16 snapshots across ALL components.

    Verifiably prices:
      - Base uniques & adopted special variants (`special_variant_market_2026-12-16.json`, zero double-counting)
      - Socketed augments (`economy_snapshot_2026_12_16.json` Runes + SoulCores; missing augments stay unpriced)
      - Amulet anoint (`Delirium` x exact 3-emotion recipe from `tree-1.0.0.json`)
      - Actual exported gems (`UncutGems` at exact exported `builder._stage_level_caps` / `max_legal_gem_lv`),
        quality (`Gemcutter's Prism` x `quality // 5`), socket unlocks (`Lesser/Greater/Perfect Jeweller's Orb`),
        and Lineage support gems (`LineageSupportGems`)
    Separately tracks modeled jewels (`core.jewel_engine`) and explicitly enumerates ALL remaining unpriced
    components (rare gear slots, non-unique flasks/charms, unpriced augments) with provisional per-slot buyer
    shopping ceilings — NEVER treating missing prices as 0 Div and NEVER claiming verified total affordability.
    """
    from sebbuild_poe2.maa_sword import builder as B

    t = tier.strip().lower()
    snum = {"early": 7, "mid": 8, "late": 9, "chase": 10}.get(t, 9)
    mkt = _load_committed_market_snapshot()
    econ = _load_maa_economy_snapshot()
    mkt_date = str(mkt.get("snapshot_date") or "2026-12-16")
    econ_date = str(econ.get("snapshot_date") or mkt_date)
    econ_tag = econ_date.replace("-", "_")
    econ_price_source = f"verified_economy_snapshot_{econ_tag}"
    econ_rel_path = f"src/sebbuild_poe2/invoker/economy_snapshot_{econ_tag}.json"
    econ_cats = econ.get("categories") or {}
    base_uniques = mkt.get("base_uniques") or {}
    cur_map = econ_cats.get("Currency") or {}
    aug_map = {**(econ_cats.get("Runes") or {}), **(econ_cats.get("SoulCores") or {})}
    uncut_map = econ_cats.get("UncutGems") or {}
    lin_map = econ_cats.get("LineageSupportGems") or {}
    sv_by_slot = {str(x.get("slot") or ""): x for x in sv_adopted if x.get("slot")}

    verified_entries: list[dict] = []
    unknown_entries: list[dict] = []
    unobtainable_uniques: list[str] = []
    verified_breakdown: dict[str, float] = {
        "uniques_and_variants_div": 0.0,
        "augments_div": 0.0,
        "anoint_div": 0.0,
        "uncut_gems_div": 0.0,
        "gem_quality_div": 0.0,
        "socket_unlocks_div": 0.0,
        "lineage_supports_div": 0.0,
    }
    exact_roll_caveats: list[str] = []

    # 1. Equipped gear slots (Weapon, Armour, Jewellery, Belt) — single locked 2H sword, zero double-counting!
    all_augments: list[tuple[str, str]] = []
    for it in items:
        if it.slot.startswith("Jewel"):
            continue
        for aug in getattr(it, "augments", ()) or ():
            all_augments.append((it.slot, str(aug)))
        sv = sv_by_slot.get(it.slot)
        if sv is not None:
            p_eff = round(float(sv.get("effective_purchase_price_div", sv.get("price_div", 0.0))), 4)
            verified_breakdown["uniques_and_variants_div"] += p_eff
            verified_entries.append(
                {
                    "category": "gear_special_variant",
                    "slot": it.slot,
                    "name": str(sv.get("display_name") or it.name),
                    "variant_id": str(sv.get("variant_id") or ""),
                    "price_div": p_eff,
                    "price_source": "verified_snapshot_special_variant",
                    "base_unique_deduped": True,
                }
            )
            continue
        if it.rarity.upper() == "UNIQUE" and it.name in base_uniques:
            bu = base_uniques[it.name]
            p_bu = round(float(bu["price_div"]), 4)
            verified_breakdown["uniques_and_variants_div"] += p_bu
            entry = {
                "category": "gear_base_unique",
                "slot": it.slot,
                "name": it.name,
                "price_div": p_bu,
                "listing_count": int(bu.get("listing_count", 0)),
                "price_source": "verified_snapshot_base_unique",
            }
            if it.name == "Mageblood":
                entry["exact_roll_unpriced"] = True
                entry["roll_note"] = (
                    "Snapshot base Mageblood median is 250.0 Div (n=329); exact 40% duplicate-magic-flask roll is unpriced."
                )
                exact_roll_caveats.append(entry["roll_note"])
            elif it.name == "Temporalis":
                entry["exact_roll_unpriced"] = True
                entry["roll_note"] = (
                    "Snapshot base Temporalis median is pooled across (-2..-1s) cooldown rolls; exact -1.5s+ roll is unpriced."
                )
                exact_roll_caveats.append(entry["roll_note"])
            verified_entries.append(entry)
        elif it.rarity.upper() == "UNIQUE" and not v4.v2_mod.is_unique_obtainable(
            it.name,
            market_uniques={
                k
                for k, v in base_uniques.items()
                if isinstance(v, dict) and v.get("price_div") is not None and int(v.get("listing_count", 0)) > 0
            },
        ):
            unobtainable_uniques.append(it.name)
            unknown_entries.append(
                {
                    "category": "unobtainable_unique",
                    "slot": it.slot,
                    "name": f"{it.name} ({it.base_name}, Unique)",
                    "price_div": None,
                    "price_source": "unobtainable_default",
                    "unobtainable": True,
                    "reason": "no market price in committed snapshot and no verified drop source",
                }
            )
        else:
            _unpriced_reason = "no committed market snapshot for rare/crafted affix rolls"
            if it.base_name in ("Portent Amulet", "Lament Amulet", "Absent Amulet"):
                _unpriced_reason = f"Chase-only special amulet base ({it.base_name}) with 0-Spirit granted skill & affix cap; base & crafted rolls unpriced."
                exact_roll_caveats.append(_unpriced_reason)
            unknown_entries.append(
                {
                    "category": "gear_rare_or_unpriced",
                    "slot": it.slot,
                    "name": f"{it.name} ({it.base_name}, {it.rarity})",
                    "price_div": None,
                    "price_source": "unknown_unpriced",
                    "reason": _unpriced_reason,
                }
            )

    # 2. Modeled Jewels (`core.jewel_engine` — strictly separated from verified snapshot totals)
    from sebbuild_poe2.core import stage_export as _se

    js = res.get("jewel_summary") or {}
    modeled_jewels_div = round(float(js.get("total_price_div", 0.0)), 2)
    jewel_entries: list[dict] = []
    for j in js.get("jewels") or ():
        obt_errs: list[str] = []
        try:
            obt_errs = je.validate_jewel_obtainability(_se.deserialize_jewel(j))
        except (KeyError, TypeError, ValueError) as exc:
            # Fail closed: a jewel we cannot parse cannot be shown to be obtainable.
            obt_errs = [f"jewel at socket {j.get('socket_nid', '?')} could not be validated: {exc}"]
        if obt_errs:
            unobtainable_uniques.extend(obt_errs)
        jewel_entries.append(
            {
                "category": "jewel",
                "socket_nid": str(j.get("socket_nid", "")),
                "family": str(j.get("family", "")),
                "detail": (
                    j.get("base_type")
                    or j.get("skill_name")
                    or j.get("keystone_name")
                    or j.get("notables")
                    or j.get("family")
                ),
                "price_source": "unobtainable_no_market_evidence" if obt_errs else "modeled_jewel_engine",
                **({"unobtainable": True} if obt_errs else {}),
            }
        )

    # 3. Socketed Augments (Runes / Soul Cores priced from economy_snapshot_2026_12_16.json; missing stay unknown)
    for sl, aug_name in all_augments:
        norm_aug = _normalize_augment_market_name(aug_name)
        hit = aug_map.get(aug_name) or aug_map.get(norm_aug)
        if hit is not None:
            p_a = round(float(hit["price_div"]), 5)
            verified_breakdown["augments_div"] += p_a
            verified_entries.append(
                {
                    "category": "augment",
                    "slot": sl,
                    "name": norm_aug,
                    "price_div": p_a,
                    "price_source": econ_price_source,
                }
            )
        else:
            unknown_entries.append(
                {
                    "category": "augment",
                    "slot": sl,
                    "name": aug_name,
                    "price_div": None,
                    "price_source": "unknown_unpriced",
                    "reason": f"augment absent from committed {econ_date} exchange snapshot",
                }
            )

    # 4. Amulet Anoint (exact 3-emotion recipe from tree-1.0.0.json x Delirium snapshot prices)
    an_eff = str(anoint_name or res.get("anoint_name") or "").strip()
    an_nid = res.get("anoint_node")
    # A trial can override the anointment while carrying the incumbent ID.
    # Keep that ID only if it names the requested notable (including homonyms).
    if an_eff and str(v4.RAW_NODES.get(str(an_nid), {}).get("name") or "").strip() != an_eff:
        try:
            an_nid = v4.resolve_anointable_notable_nid_safe(je.get_default_geometry(), an_eff)
        except (ValueError, KeyError):
            an_nid = None
    if an_eff:
        an_price, an_parts = _verified_anoint_price_div(str(an_nid)) if an_nid else (None, [])
        if an_price is not None:
            verified_breakdown["anoint_div"] += an_price
            verified_entries.append(
                {
                    "category": "anoint",
                    "slot": "Amulet1",
                    "name": f"Anoint: {an_eff}",
                    "recipe": [{"emotion": em, "price_div": p_em} for em, p_em in an_parts],
                    "price_div": an_price,
                    "price_source": econ_price_source,
                }
            )
        else:
            unknown_entries.append(
                {
                    "category": "anoint",
                    "slot": "Amulet1",
                    "name": f"Anoint: {an_eff}",
                    "price_div": None,
                    "price_source": "unknown_unpriced",
                    "reason": "anoint recipe emotions missing from snapshot",
                }
            )

    # 5. Actual Exported Skill Bar: Uncut Skill/Spirit/Support Gems, 20Q Prisms, Jeweller's Orbs, & Lineage Supports!
    sbar = B.stage_skill_bar(snum, res)
    caps = B._stage_level_caps(snum)
    attrs = res.get("attributes") or {"str": 250, "dex": 120, "int": 60}
    clv = int(res.get("char_lv") or M.TIER_LEVELS[t.capitalize()])
    _SPIRIT_GEMS = frozenset(
        {
            "Herald of Blood",
            "Herald of Ash",
            "Herald of Ice",
            "Herald of Thunder",
            "War Banner",
            "Dread Banner",
            "Defiance Banner",
            "Wind Dancer",
            "Berserk",
            "Combat Frenzy",
            "Blink",
            "Blasphemy",
            "Cast on Critical",
            "Seething Metal",
        }
    )
    _ASC_GRANTED_SKILLS = frozenset(
        {
            "Summon Squire",
            "Liberator's Chariot",
            "Honourbound Blade",
            "Infernal Step",
            "Fangs of Agnar",
            "Herald of the Royal Queen",
            "Flamewalker",
            "Lightning Bolt",
            "Valako's Charge",
            "Forge of the Molten One",
            "Conduit of the Stormy Seas",
            "Tempest of the Snowy Peaks",
            "Sand of the Dunes",
        }
    )
    prism_p = float((cur_map.get("Gemcutter's Prism") or {}).get("price_div", 0.0))
    lesser_j_p = float((cur_map.get("Lesser Jeweller's Orb") or {}).get("price_div", 0.0))
    greater_j_p = float((cur_map.get("Greater Jeweller's Orb") or {}).get("price_div", 0.0))
    perfect_j_p = float((cur_map.get("Perfect Jeweller's Orb") or {}).get("price_div", 0.0))
    lineage_supports_used: list[dict] = []
    exported_skills_priced: list[dict] = []
    _granted_skill_lvs_ledger = B._granted_no_res_skill_levels(items)
    for sk_name, sups, _ in sbar:
        _is_item_granted_sk = (sk_name in _ASC_GRANTED_SKILLS) or (sk_name in _granted_skill_lvs_ledger)
        if sk_name in _granted_skill_lvs_ledger:
            glv = int(_granted_skill_lvs_ledger[sk_name])
            gq = 0
        else:
            glv = B.max_legal_gem_lv(
                sk_name,
                clv,
                int(attrs.get("str", 250)),
                int(attrs.get("dex", 120)),
                int(attrs.get("int", 60)),
                allow_corrupt_21=(snum == 10),
                cap_override=caps.get(sk_name),
            )
            gq = B._stage_gem_quality(snum, sk_name, item_granted_skills=_granted_skill_lvs_ledger.keys())
        eff_lv = min(20, glv)
        ukey = f"Uncut {'Spirit' if sk_name in _SPIRIT_GEMS else 'Skill'} Gem (Level {eff_lv})"
        g_cost = 0.0 if _is_item_granted_sk else float((uncut_map.get(ukey) or {}).get("price_div", 0.0))
        q_cost = 0.0 if _is_item_granted_sk else ((gq / 5.0) * prism_p)
        n_sup = len(sups)
        s_cost = (
            (lesser_j_p if n_sup >= 3 else 0.0)
            + (greater_j_p if n_sup >= 4 else 0.0)
            + (perfect_j_p if n_sup >= 5 else 0.0)
        )
        sup_uncut_cost = 0.0
        sk_lin_cost = 0.0
        for sn in sups:
            _is_lin = sn in lin_map
            if not _is_lin:
                try:
                    _is_lin = bool(GM.get_gem_meta(sn).is_lineage)
                except KeyError:
                    _is_lin = False
            if _is_lin:
                lp_entry = lin_map.get(sn)
                if lp_entry is not None and lp_entry.get("price_div") is not None:
                    lp = float(lp_entry["price_div"])
                    sk_lin_cost += lp
                    lineage_supports_used.append({"name": sn, "skill": sk_name, "price_div": round(lp, 5)})
                else:
                    # NEVER silently price an un-snapshotted Lineage support at 0.0 Div!
                    lineage_supports_used.append({"name": sn, "skill": sk_name, "price_div": None})
                    unknown_entries.append(
                        {
                            "category": "lineage_support_unpriced",
                            "slot": sk_name,
                            "name": sn,
                            "price_div": None,
                            "price_source": "unknown_unpriced",
                            "reason": f"Lineage support absent from committed {econ_date} exchange snapshot",
                        }
                    )
            elif sn == "Comet" or sn in v4.LEGAL_BLASPHEMY_CURSES:
                _act_lv = min(
                    20,
                    B.max_legal_gem_lv(
                        sn,
                        clv,
                        int(attrs.get("str", 250)),
                        int(attrs.get("dex", 120)),
                        int(attrs.get("int", 60)),
                        cap_override=caps.get(sn),
                    ),
                )
                sup_uncut_cost += float(
                    (uncut_map.get(f"Uncut Skill Gem (Level {_act_lv})") or {}).get("price_div", 0.0)
                )
                if snum >= 7:
                    q_cost += (20.0 / 5.0) * prism_p
            else:
                st = (B.GEM_INFO.get(sn) or {}).get("tier") or 1
                sup_uncut_cost += float((uncut_map.get(f"Uncut Support Gem (Level {st})") or {}).get("price_div", 0.0))
        verified_breakdown["uncut_gems_div"] += g_cost + sup_uncut_cost
        verified_breakdown["gem_quality_div"] += q_cost
        verified_breakdown["socket_unlocks_div"] += s_cost
        verified_breakdown["lineage_supports_div"] += sk_lin_cost
        if glv >= 21:
            exact_roll_caveats.append(
                f"{sk_name} Lv21 corrupted gem priced at base Lv20 Uncut ({g_cost:.2f} Div); Vaal Lv21 corruption premium unpriced."
            )
        exported_skills_priced.append(
            {
                "skill": sk_name,
                "level": glv,
                "quality": gq,
                "supports_count": n_sup,
                "uncut_div": round(g_cost + sup_uncut_cost, 4),
                "quality_div": round(q_cost, 4),
                "sockets_div": round(s_cost, 4),
                "lineage_div": round(sk_lin_cost, 4),
            }
        )
    verified_entries.append(
        {
            "category": "exported_gems_quality_sockets_lineage",
            "slot": "Skills",
            "skills": exported_skills_priced,
            "lineage_supports": lineage_supports_used,
            "price_div": round(
                verified_breakdown["uncut_gems_div"]
                + verified_breakdown["gem_quality_div"]
                + verified_breakdown["socket_unlocks_div"]
                + verified_breakdown["lineage_supports_div"],
                4,
            ),
            "price_source": econ_price_source,
        }
    )

    # 6. Flasks, WS1 Unique Swap & Charms (price Lavianga's Spirits, Cradle of Blood, & WS1 Oro's Sacrifice when enabled!)
    _use_lav = bool(res.get("use_laviangas") or (res.get("gear_spec") or {}).get("use_laviangas", False))
    _use_cradle = bool(res.get("use_cradle_of_blood") or (res.get("gear_spec") or {}).get("use_cradle_of_blood", False))
    _gs_ledger = res.get("gear_spec") or {}
    _use_ws3_gt = (
        bool(_gs_ledger["use_ws3_greentusk"])
        if "use_ws3_greentusk" in _gs_ledger
        else bool(((res.get("manual_actions") or {}).get("rotation_flags") or {}).get("use_ws3_greentusk", False))
    )
    if str(res.get("warband_choice") or "none").strip().lower() not in ("", "none"):
        _use_ws3_gt = False
    _ws1_sw_nm = str(res.get("ws1_sword_base") or (res.get("gear_spec") or {}).get("ws1_sword_base") or "")
    _sustain_m = str((res.get("gear_spec") or {}).get("sustain_mode") or "")
    _has_bp_helm = any(it.name == "Blood Price" for it in items)
    if _use_ws3_gt and "Greentusk" in base_uniques:
        _gt_bu = base_uniques["Greentusk"]
        _p_gt = round(2.0 * float(_gt_bu["price_div"]), 4)
        verified_breakdown["uniques_and_variants_div"] += _p_gt
        verified_entries.append(
            {
                "category": "gear_base_unique",
                "slot": "Weapon3_Dual",
                "name": "2x Greentusk",
                "price_div": _p_gt,
                "listing_count": int(_gt_bu.get("listing_count", 0)),
                "price_source": "verified_snapshot_base_unique",
            }
        )
    if _ws1_sw_nm and _ws1_sw_nm in base_uniques and not any(it.name == _ws1_sw_nm for it in items):
        _ws1_bu = base_uniques[_ws1_sw_nm]
        _p_ws1 = round(float(_ws1_bu["price_div"]), 4)
        verified_breakdown["uniques_and_variants_div"] += _p_ws1
        verified_entries.append(
            {
                "category": "gear_base_unique",
                "slot": "Weapon1",
                "name": _ws1_sw_nm,
                "price_div": _p_ws1,
                "listing_count": int(_ws1_bu.get("listing_count", 0)),
                "price_source": "verified_snapshot_base_unique",
            }
        )
    if _use_cradle and (_sustain_m in ("blood_magic", "passive_bm") or _has_bp_helm):
        _cb_bu = base_uniques.get("Cradle of Blood")
        if _cb_bu is not None:
            _p_cb = round(float(_cb_bu["price_div"]), 4)
            verified_breakdown["uniques_and_variants_div"] += _p_cb
            verified_entries.append(
                {
                    "category": "gear_base_unique",
                    "slot": "Flask2",
                    "name": "Cradle of Blood",
                    "price_div": _p_cb,
                    "listing_count": int(_cb_bu.get("listing_count", 0)),
                    "price_source": "verified_snapshot_base_unique",
                }
            )
    if _use_lav and _sustain_m not in ("blood_magic", "passive_bm") and not _has_bp_helm:
        _lav_bu = base_uniques.get("Lavianga's Spirits")
        if _lav_bu is not None:
            _p_lav = round(float(_lav_bu["price_div"]), 4)
            verified_breakdown["uniques_and_variants_div"] += _p_lav
            verified_entries.append(
                {
                    "category": "gear_base_unique",
                    "slot": "Flask2",
                    "name": "Lavianga's Spirits",
                    "price_div": _p_lav,
                    "listing_count": int(_lav_bu.get("listing_count", 0)),
                    "price_source": "verified_snapshot_base_unique",
                }
            )
    flask_desc = (
        "1x Life Flask + 4x Magic Utility Flasks (Mageblood) + 3x Charms"
        if any(it.name == "Mageblood" for it in items)
        else (
            "1x Life Flask + Cradle of Blood (priced above) + 3x Charms (Blood Magic)"
            if (_use_cradle and (_sustain_m in ("blood_magic", "passive_bm") or _has_bp_helm))
            else (
                "1x Life Flask + Lavianga's Spirits (priced above) + 3x Charms"
                if (_use_lav and _sustain_m not in ("blood_magic", "passive_bm") and not _has_bp_helm)
                else (
                    "1x Life Flask + 1x Mana Flask + 3x Charms"
                    if t == "early"
                    else "1x Life Flask + 3x Charms (Blood Magic)"
                )
            )
        )
    )
    unknown_entries.append(
        {
            "category": "flasks_and_charms",
            "slot": "Flasks/Charms",
            "name": flask_desc,
            "price_div": None,
            "price_source": "unknown_unpriced",
            "reason": "non-unique flasks and charms have no committed market snapshot",
        }
    )

    verified_breakdown = {k: round(v, 3) for k, v in verified_breakdown.items()}
    verified_total_div = round(sum(verified_breakdown.values()), 2)
    combined_known_div = round(verified_total_div + modeled_jewels_div, 2)
    target_div = MAA_WHOLE_BUILD_TARGETS_DIV.get(t)
    known_cap_div = MAA_WHOLE_BUILD_KNOWN_SUBTOTAL_CAPS_DIV.get(t)
    headroom_div = round(target_div - combined_known_div, 2) if target_div is not None else None
    lineage_forbidden_in_tier = (t in ("early", "mid")) and bool(lineage_supports_used)
    within_known_gate = (
        (not lineage_forbidden_in_tier)
        and (not unobtainable_uniques)
        and (True if known_cap_div is None else (combined_known_div <= known_cap_div + 1e-9))
    )

    # Explicit PROVISIONAL per-slot buyer shopping ceilings strictly for remaining unpriced slots (rare gear + flasks/charms + unpriced augments).
    provisional_ceilings: list[dict] = []
    provisional_ceilings_sum_div: float | None = None
    if headroom_div is not None and headroom_div > 0.0:
        slot_weights: list[tuple[str, str, float]] = []
        _oh2_item = next((it for it in items if it.slot == "Offhand2"), None)
        _oh2_base = v4.v2_mod.BASES.get(_oh2_item.base_name) if _oh2_item is not None else None
        _oh2_is_shield = _oh2_base is not None and _oh2_base.item_class == "Shields"
        for u in unknown_entries:
            if u["category"] == "gear_rare_or_unpriced":
                w_sl = {
                    "Weapon2": 0.34,
                    "Weapon1": 0.34,
                    "Weapon3": 0.25,
                    "Offhand2": 0.14 if _oh2_is_shield else 0.34,
                    "Offhand1": 0.34,
                    "Gloves1": 0.11,
                    "Boots1": 0.11,
                    "Ring1": 0.11,
                    "Ring2": 0.11,
                    "Belt1": 0.11,
                    "BodyArmour1": 0.15,
                    "Helm1": 0.12,
                    "Amulet1": 0.12,
                }.get(u["slot"], 0.10)
                slot_weights.append(("gear_rare_or_unpriced", u["slot"], w_sl))
            elif u["category"] == "augment":
                slot_weights.append(("augment", f"{u['slot']}:{u['name']}", 0.06))
            elif u["category"] == "anoint":
                slot_weights.append(("anoint", u["name"], 0.05))
            elif u["category"] == "flasks_and_charms":
                slot_weights.append(("flasks_and_charms", "Flasks & Charms", 0.06))

        tot_w = sum(w for _, _, w in slot_weights)
        running_sum = 0.0
        for cat_c, lbl_c, w_c in slot_weights:
            cap_c = math.floor((headroom_div * (w_c / max(1e-9, tot_w))) * 100.0) / 100.0
            running_sum = round(running_sum + cap_c, 2)
            provisional_ceilings.append(
                {
                    "category": cat_c,
                    "slot_or_group": lbl_c,
                    "provisional_shopping_ceiling_div": cap_c,
                    "pricing_status": "provisional_shopping_ceiling_unverified",
                }
            )
        provisional_ceilings_sum_div = round(running_sum, 2)

    return {
        "tier": t,
        "whole_build_affordability_status": "provisional_unverified_total",
        "whole_build_target_div": target_div,
        "known_subtotal_cap_div": known_cap_div,
        "verified_snapshot_div": verified_total_div,
        "verified_snapshot_breakdown": verified_breakdown,
        "modeled_jewels_div": modeled_jewels_div,
        "combined_known_subtotal_div": combined_known_div,
        "remaining_headroom_for_unpriced_div": headroom_div,
        "provisional_per_slot_shopping_ceilings_div": provisional_ceilings,
        "provisional_shopping_ceilings_total_div": provisional_ceilings_sum_div,
        "within_known_budget_gate": within_known_gate,
        "unobtainable_uniques": unobtainable_uniques,
        "unpriced_component_count": len(unknown_entries),
        "verified_snapshot_items": verified_entries,
        "modeled_jewels": jewel_entries,
        "unknown_unpriced_components": unknown_entries,
        "exact_roll_caveats": exact_roll_caveats,
        "anoint_info": {
            "anoint_name": an_eff or None,
            "is_unannotated_zero_cost": (not bool(an_eff)),
            "verified_anoint_div": verified_breakdown["anoint_div"],
        },
        "snapshot_metadata": {
            "league": econ.get("league") or mkt.get("league"),
            "snapshot_date": econ.get("snapshot_date") or mkt.get("snapshot_date"),
            "source_files": [
                f"data/poe2db_1.0/special_variant_market_{mkt_date}.json",
                econ_rel_path,
            ],
        },
        "honesty_note": (
            "PROVISIONAL / UNVERIFIED WHOLE-BUILD TOTAL: verified_snapshot_div prices ALL uniques/variants (deduped), "
            "runes/soul cores, anoints, exported uncut skill/spirit/support gems, 20Q Gemcutter's Prisms, "
            f"Lesser/Greater/Perfect Jeweller's Orbs, and Lineage supports from committed {econ_date} exchange and "
            f"{mkt_date} special-variant snapshots; "
            "modeled_jewels_div covers core.jewel_engine estimates; ONLY rare gear crafts, non-unique flasks/charms, "
            "and snapshot-absent augments remain unknown_unpriced (NEVER treated as 0 Div) with explicit provisional "
            "per-slot buyer shopping ceilings summing <= remaining_headroom_for_unpriced_div."
        ),
    }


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
    has_evasion_defense: bool = False,
    body_local_armour: float = 0.0,
    max_single_price_div: float | None = None,
) -> list[_JewelCandidate]:
    """Generate deterministic, PoE2DB-verified, roll-policy-compliant candidates across all 9 jewel families."""
    budget = je.TIER_JEWEL_BUDGETS[tier]
    dump_stats = frozenset({"less_mana"}) if has_blood_magic else frozenset()
    raw_cands: list[tuple[je.Jewel, tuple[str, ...]]] = []

    def _add_if_legal(jw: je.Jewel, disc: tuple[str, ...] = ()) -> None:
        if body_local_armour <= 0.0:
            if isinstance(jw, je.HeartOfTheWellJewel) and any(p.mod_key == "armour_body_armour" for p in jw.prefixes):
                return
            if isinstance(jw, je.StandardRareJewel) and any(
                m.stat_key in ("body_armour_pct", "armour_body_armour") for m in jw.mods
            ):
                return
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
        ("Emerald", (("inc_evasion", "prefix"), ("inc_attack", "prefix"), ("inc_crit_dmg", "suffix"))),
        ("Emerald", (("inc_evasion", "prefix"), ("inc_as", "suffix"), ("inc_crit_dmg", "suffix"))),
        ("Ruby", (("max_rage", "prefix"), ("inc_empowered", "prefix"), ("max_fire_res", "suffix"))),
        ("Ruby", (("inc_armour", "prefix"), ("max_rage", "prefix"), ("inc_crit_dmg", "suffix"))),
        ("Ruby", (("inc_aoe", "prefix"), ("max_rage", "prefix"), ("inc_crit_dmg", "suffix"))),
        ("Ruby", (("inc_aoe", "prefix"), ("inc_melee", "prefix"), ("inc_crit_dmg", "suffix"))),
        ("Ruby", (("inc_aoe", "prefix"), ("inc_empowered", "prefix"), ("inc_crit_dmg", "suffix"))),
        ("Ruby", (("inc_aoe", "prefix"), ("inc_melee", "prefix"), ("inc_life_leeched", "suffix"))),
    ]
    # Practical 2-mod budget rare templates (~0.28-0.40 Div each) for whole-build budget targets (6 Div Mid / 25 Div Late)
    if tier in ("early", "mid", "late"):
        rare_templates.extend(
            [
                ("Ruby", (("inc_aoe", "prefix"), ("max_rage", "prefix"))),
                ("Ruby", (("inc_aoe", "prefix"), ("inc_crit_dmg", "suffix"))),
                ("Ruby", (("inc_aoe", "prefix"), ("inc_life_leeched", "suffix"))),
                ("Ruby", (("inc_armour", "prefix"), ("inc_aoe", "prefix"))),
                ("Ruby", (("inc_armour", "prefix"), ("inc_crit_dmg", "suffix"))),
                ("Emerald", (("inc_evasion", "prefix"), ("inc_crit_dmg", "suffix"))),
                ("Emerald", (("inc_evasion", "prefix"), ("inc_as", "suffix"))),
                ("Emerald", (("inc_attack", "prefix"), ("inc_crit_dmg", "suffix"))),
                ("Emerald", (("inc_evasion", "prefix"), ("inc_attack", "prefix"))),
            ]
        )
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
    tl_aoe = TOH.realistic_roll_value(2.0, 3.0, tier, step=1.0)
    g_imp = je.TimeLostGrant(
        "impale_magnitude_pct", tl_imp, "prefix", "small", name="Shanking", mod_family="ImpaleEffect"
    )
    g_aoe = je.TimeLostGrant("inc_aoe", tl_aoe, "prefix", "notable", name="Blasting", mod_family="AreaOfEffect")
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
                "Ruby", socket_nid, radius_tier=rad, notable_effect_pct=tl_eff, notable_grants=(g_aoe, g_cdb)
            )
        )
        _add_if_legal(
            je.TimeLostJewel(
                "Ruby",
                socket_nid,
                radius_tier=rad,
                small_effect_pct=(tl_eff if rad == "medium" else 0.0),
                notable_effect_pct=tl_eff,
                notable_grants=(g_aoe,),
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
        (("aggravate_bleeding_chance", "extra_fire"), ("life_regen_rate", "bleed_chance")),
        (("attack_speed_presence", "aggravate_bleeding_chance"), ("life_regen_rate", "bleed_chance")),
        (("attack_speed_presence", "aggravate_bleeding_chance"), ("crit_damage_bonus", "life_regen_rate")),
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
    speed_rolls: set[tuple[str, ...]] = set()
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
        meta_nids = set()
        for nm in v4.MAA_META_NOTABLES:
            try:
                meta_nids.add(v4.resolve_anointable_notable_nid_safe(geom, nm))
            except (ValueError, KeyError):
                continue
        good_only_nids = [nid for _, nid, _ in anoint_pool if nid not in meta_nids][:8]
        mega_pool = list(dict.fromkeys(top_nids[:4] + good_only_nids[:4] + top_nids[4:8] + good_only_nids[4:6]))
        for pair in itertools.combinations(mega_pool[:10], 2):
            _add_if_legal(je.MegalomaniacJewel(pair, socket_nid))
        if max_useful_mega >= 3:
            for tri in itertools.combinations(mega_pool[:8], 3):
                _add_if_legal(je.MegalomaniacJewel(tri, socket_nid))
        if tier == "chase":
            # Pure Chaos + Grace of the Ancestors. Keep the pair as a
            # fallback and replay either third notable on the actual rotation.
            # Independent notable scores miss faster Combo breakpoints.
            available = {nid for _, nid, _ in anoint_pool}
            generated = {tuple(sorted(j.notables)) for j, _ in raw_cands if isinstance(j, je.MegalomaniacJewel)}
            for extra in ((), ("40166",), ("25619",)):  # Deep Trance or Sand in the Eyes
                roll = ("55149", "27704", *extra)
                if len(roll) <= max_useful_mega and available.issuperset(roll):
                    key = tuple(sorted(roll))
                    speed_rolls.add(key)
                    if key not in generated:
                        _add_if_legal(je.MegalomaniacJewel(roll, socket_nid))

    # 7. Flesh Crucible (penalty roll capped via `TOH.realistic_roll_value(..., higher_is_better=False)`)
    # Skip `Iron Reflexes` when the build relies on Evasion/Deflection (`ev_to_deflect > 0` or high gear Evasion)
    # because Iron Reflexes converts all Evasion to Armour -> 0% Evade & 0% Deflect, crashing PoB2 TotalEHP!
    fc_pen_types: tuple[str, ...] = ("less_mana", "less_defences") if has_blood_magic else ("less_defences", "less_ms")
    fc_keystones: tuple[str, ...] = ("Glancing Blows",) if has_evasion_defense else ("Iron Reflexes", "Glancing Blows")
    for ks_nm in fc_keystones:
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
        eff_single_cap = (
            min(float(budget.max_single_div), float(max_single_price_div))
            if max_single_price_div is not None
            else float(budget.max_single_div)
        )
        if price > eff_single_cap + 1e-9:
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
        if fam == "megalomaniac" and speed_rolls:
            for candidate in scored_by_fam[fam]:
                if tuple(sorted(candidate.jewel.notables)) in speed_rolls:
                    _keep(candidate)
        if len(scored_by_fam[fam]) > 1 and fam in (
            "heart_of_the_well",
            "time_lost",
            "standard_rare",
            "against_the_darkness",
        ):
            _keep(scored_by_fam[fam][1])
    # Preserve affordable AoE, EV/Armour defensive, and 2-mod budget rare diversity when whole-build caps are tight!
    if "standard_rare" in scored_by_fam:
        sr_list = scored_by_fam["standard_rare"]
        aoe_rares = [
            c
            for c in sr_list
            if isinstance(c.jewel, je.StandardRareJewel) and any(m.stat_key == "inc_aoe" for m in c.jewel.mods)
        ]
        def_rares = [
            c
            for c in sr_list
            if isinstance(c.jewel, je.StandardRareJewel)
            and any(m.stat_key in ("inc_evasion", "inc_armour") for m in c.jewel.mods)
        ]
        two_mod_rares = [c for c in sr_list if isinstance(c.jewel, je.StandardRareJewel) and len(c.jewel.mods) <= 2]
        for sub_r in (aoe_rares, def_rares, two_mod_rares):
            if sub_r:
                _keep(sub_r[0])
                _keep(min(sub_r, key=lambda c: (c.price_div, -c.proxy_score)))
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
    max_total_jewel_price_div: float | None = None,
    pool: concurrent.futures.ProcessPoolExecutor | None = None,
) -> MAAJewelOptimizationResult:
    """Deterministically optimize MAA jewel loadouts across all 9 families under exact PoE2 1.0 gates."""
    geom = je.get_default_geometry()
    budget = je.TIER_JEWEL_BUDGETS.get(tier)
    if budget is None:
        raise ValueError(f"Unknown MAA tier {tier!r}; expected one of {sorted(je.TIER_JEWEL_BUDGETS)}")
    eff_max_total_div = (
        min(float(budget.max_total_div), float(max_total_jewel_price_div))
        if max_total_jewel_price_div is not None
        else float(budget.max_total_div)
    )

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
        alloc_base, eff_nodes, anoint_node=bp.anoint_node, is_dw=(bp.weapon_mode in ("crit_dw", "crit_dw_2h"))
    )
    raw_ele_margin = min(
        base_st["fire_res"] + gg.get("fire_res", 0.0) - ele_res_pen - 75.0,
        base_st["cold_res"] + gg.get("cold_res", 0.0) - ele_res_pen - 75.0,
        base_st["light_res"] + gg.get("light_res", 0.0) - ele_res_pen - 75.0,
    )
    has_blood_magic = (gg.get("blood_magic", 0.0) > 0.0) or ("51749" in alloc_set)
    raw_chaos_margin = (
        base_st["chaos_res"] + gg.get("chaos_res", 0.0) - (86.0 if gg.get("blood_price_pct", 0.0) > 0.0 else 75.0)
        if tier != "early"
        else 999.0
    )
    if amulet_anoint is not None:
        eff_anoint_nid = (
            v4.resolve_anointable_notable_nid_safe(geom, amulet_anoint) if str(amulet_anoint).strip() else None
        )
    else:
        am_it = next((it for it in items if it.slot == "Amulet1"), None)
        lit_an = (am_it.anoint_name or "").strip() if am_it is not None else ""
        eff_anoint_nid = (
            v4.resolve_anointable_notable_nid_safe(geom, lit_an)
            if lit_an
            else (bp.anoint_node if am_it is None else None)
        )

    prior_disc_req: set[str] = {str(n) for n in (prior_disconnected_nodes or ())} - alloc_set
    ws2_list = list(ws2_nodes) if ws2_nodes is not None else None
    ws1_list = list(ws1_nodes) if ws1_nodes is not None else None
    ws1_attach = (
        {nb for u in (ws1_list or ()) for nb in tg.adj.get(u, ()) if nb in (alloc_set - set(ws2_list or ()))}
        if ws1_list
        else set()
    )
    protected = set(sockets) | set(ws2_list or ()) | ws1_attach | {str(n) for n in (prior_stage_nodes or ())}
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

    has_evasion_defense = (
        gg.get("ev_to_deflect", 0.0) > 0.0
        or gg.get("global_flat_ev", 0.0) >= 1000.0
        or float(agg.get("evasion", 0.0)) >= 1500.0
    )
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
            has_evasion_defense=has_evasion_defense,
            body_local_armour=float(agg.get("body_local_armour", 0.0)),
            max_single_price_div=(eff_max_total_div if max_total_jewel_price_div is not None else None),
        )
        for sid in sockets
    ]
    if prior_disc_req:
        covered = {n for cands in per_socket_cands for c in cands for n in c.disconnected_nodes}
        unreachable = sorted(prior_disc_req - covered, key=int)
        if unreachable:
            raise RuntimeError(f"Required prior_disconnected_nodes {unreachable} unreachable for tier={tier!r}")

    empty_sockets = [sid for sid, cands in zip(sockets, per_socket_cands, strict=True) if not cands]
    if empty_sockets:
        raise ValueError(
            f"No legal jewel candidates fit budget (max_total_div={eff_max_total_div:.3f}) "
            f"for socket(s) {empty_sockets} in tier={tier!r}"
        )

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
            if (
                isinstance(c.jewel, je.StandardRareJewel)
                and any(m.stat_key == "inc_aoe" for m in c.jewel.mods)
                and id(c) not in seen_b
            ):
                sub_b.append(c)
                seen_b.add(id(c))
                break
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
        if tot_p > eff_max_total_div + 1e-9:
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
    include_rare = (not prior_disc_req) and (
        round(sum(c.price_div for c in rare_baseline), 2) <= eff_max_total_div + 1e-9
    )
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
            round(sum(c.price_div for c in combo), 2) <= eff_max_total_div + 1e-9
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
        ehp_ok = 1 if meets_ehp_qualification(res, tier, use_search_margin=True) else 0
        tot_price = float(res["jewel_summary"]["total_price_div"])
        per_prices = tuple(float(p) for p in res["jewel_summary"]["per_jewel_prices"])
        for jw in jewels_t:
            prev_f = family_best.get(jw.family)
            if prev_f is None or sc > float(prev_f["objective_score"]):
                family_best[jw.family] = {
                    "objective_score": round(sc, 6),
                    "exp_steady_dps": res["offense"]["exp"]["steady_state_dps"],
                    "pob_total_ehp_est": res["defenses"].get("pob_total_ehp_est", 0.0),
                    "total_price_div": tot_price,
                    "jewels": [v4.serialize_jewel(j) for j in jewels_t],
                }
        cand_key = (ehp_ok, sc)
        best_ehp_ok = (
            1
            if (best_payload is not None and meets_ehp_qualification(best_payload[3], tier, use_search_margin=True))
            else 0
        )
        best_key = (best_ehp_ok, best_score)
        if (
            best_payload is None
            or cand_key > best_key
            or (ehp_ok == best_ehp_ok and math.isclose(sc, best_score, rel_tol=1e-12) and tot_price < best_payload[4])
        ):
            best_score = sc
            best_payload = (jewels_t, disc_t, tuple(trimmed), res, tot_price, per_prices)

    if best_payload is None:
        # Preserve any legal EHP-qualified Phase 2 finalist via EHP-preserving Rare jewels (or 0-jewel baseline)
        # so legal Phase 2 finalists like Chase `__2js` / `__3js` never drop out solely because aggressive DPS jewel combos
        # tripped a floor or EHP gate!
        fallback_loadouts: list[tuple[je.Jewel, ...]] = []
        pool_fb = je.load_standard_rare_jewel_pool()

        def _fb_mod(bt: str, sk: str, at: str) -> je.RareJewelMod:
            sp = pool_fb[bt][je.canonical_rare_jewel_stat_key(sk)]
            val = TOH.realistic_roll_value(sp.min_val, sp.max_val, tier, step=1.0)
            return je.RareJewelMod(sk, val, at, v4.compute_rare_mod_roll_quality(bt, sk, val))

        ev_fb = tuple(
            je.StandardRareJewel(
                "Emerald",
                sid_fb,
                (
                    _fb_mod("Emerald", "inc_evasion", "prefix"),
                    _fb_mod("Emerald", "inc_attack", "prefix"),
                    _fb_mod("Emerald", "inc_crit_dmg", "suffix"),
                ),
            )
            for sid_fb in sockets
        )
        aoe_ev_fb = tuple(
            je.StandardRareJewel(
                "Ruby" if idx_fb == 0 else "Emerald",
                sid_fb,
                (
                    _fb_mod("Ruby", "inc_aoe", "prefix"),
                    _fb_mod("Ruby", "max_rage", "prefix"),
                    _fb_mod("Ruby", "inc_crit_dmg", "suffix"),
                )
                if idx_fb == 0
                else (
                    _fb_mod("Emerald", "inc_evasion", "prefix"),
                    _fb_mod("Emerald", "inc_attack", "prefix"),
                    _fb_mod("Emerald", "inc_crit_dmg", "suffix"),
                ),
            )
            for idx_fb, sid_fb in enumerate(sockets)
        )
        fallback_loadouts.extend([aoe_ev_fb, ev_fb, ()])
        for fb_jwls in fallback_loadouts:
            try:
                r_fb = v4.simulate_v3_build_tier(
                    bp,
                    tier,
                    fixed_alloc_nodes=list(base_alloc_nodes),
                    ws2_nodes_override=list(ws2_nodes) if ws2_nodes is not None else None,
                    ws1_nodes_override=list(ws1_nodes) if ws1_nodes is not None else None,
                    items_override=items_override,
                    jewel_loadout=fb_jwls,
                    disconnected_nodes=(),
                    amulet_anoint=amulet_anoint,
                    enforce_price_cap=bool(fb_jwls),
                )
            except (ValueError, AssertionError):
                continue
            if not r_fb["offense"]["sustain_detail"].get("sustain_ok", False):
                continue
            if r_fb["spirit"]["used"] > r_fb["spirit"]["total"]:
                continue
            if enforce_survivability_floors and not meets_survivability_floors(r_fb, tier):
                continue
            sc_fb = _maa_loadout_objective(r_fb)
            ehp_fb = 1 if meets_ehp_qualification(r_fb, tier, use_search_margin=True) else 0
            tp_fb = float(r_fb["jewel_summary"]["total_price_div"])
            if max_total_jewel_price_div is not None and tp_fb > max_total_jewel_price_div + 1e-9:
                continue
            pp_fb = tuple(float(p) for p in r_fb["jewel_summary"]["per_jewel_prices"])
            if best_payload is None or (ehp_fb, sc_fb) > (
                1 if meets_ehp_qualification(best_payload[3], tier, use_search_margin=True) else 0,
                best_score,
            ):
                best_score = sc_fb
                best_payload = (fb_jwls, (), tuple(base_alloc_nodes), r_fb, tp_fb, pp_fb)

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
    "Fervour",
)


def _eval_rank_key(res: dict | None, tier: str) -> tuple[int, int, float]:
    """Strict feasibility-first ranking key: (sustain_spirit_and_9slots_ok, floors_and_ehp_ok, objective)."""
    if res is None:
        return (0, 0, -1e18)
    slots_ok = bool((res.get("skill_gem_slots") or {}).get("legal", True))
    sus_ok = (
        1
        if (
            slots_ok
            and res["offense"]["sustain_detail"].get("sustain_ok", False)
            and res["spirit"]["used"] <= res["spirit"]["total"]
        )
        else 0
    )
    fl_ok = 1 if (sus_ok and meets_all_tier_gates(res, tier, use_search_margin=True)) else 0
    return (sus_ok, fl_ok, _maa_loadout_objective(res))


def _phase2_rank_key(entry: dict) -> tuple[int, int, int, float, str]:
    """Match Phase-3 ordering: (sustain_ok, budget_ok, floors_ok, objective, arch_id)."""
    rk = entry["rk"]
    return (rk[0], int(entry.get("p2_budget_ok", 0)), rk[1], rk[2], entry["cand"].arch_id)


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
    if len(args) == 11:
        idx, bp, tier, alloc_nodes, ws2_nodes, ws1_nodes, items, jewels, disc_nodes, amulet_anoint, enforce_cap = args
        cap_flag = bool(enforce_cap)
    else:
        idx, bp, tier, alloc_nodes, ws2_nodes, ws1_nodes, items, jewels, disc_nodes, amulet_anoint = args
        cap_flag = bool(jewels)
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
            enforce_price_cap=cap_flag,
        )
        return idx, _eval_rank_key(r, tier), r
    except (ValueError, AssertionError):
        return idx, (0, 0, -1e18), None


def _heralds_for_spirit_preset(spirit_preset: str) -> tuple[str, ...]:
    """Derive exact active Herald gem tuple from a Spirit preset name (matches `_build_blueprint_for_arch`)."""
    toks = set(str(spirit_preset or "").strip().lower().split("_"))
    out: list[str] = []
    if "hob" in toks:
        out.append("Herald of Blood")
    if "hoa" in toks:
        out.append("Herald of Ash")
    if "hoi" in toks:
        out.append("Herald of Ice")
    if "hot" in toks:
        out.append("Herald of Thunder")
    return tuple(out)


def _estimated_spirit_gems_for_preset(spirit_preset: str, heralds: Sequence[str] = ()) -> list[str]:
    """Predict active socketed Spirit gem names from a preset string for fast O(1) <=9-slot pruning."""
    toks = set(str(spirit_preset or "").strip().lower().split("_"))
    out: list[str] = list(_heralds_for_spirit_preset(spirit_preset) if spirit_preset else heralds)
    if "wb" in toks:
        out.append("War Banner")
    if "db" in toks:
        out.append("Dread Banner")
    if "dfb" in toks or "defiance" in str(spirit_preset or "").lower():
        out.append("Defiance Banner")
    if "berserk" in toks:
        out.append("Berserk")
    if "attr" in toks:
        out.append("Attrition")
    if "cf" in toks:
        out.append("Combat Frenzy")
    if "wd" in toks:
        out.append("Wind Dancer")
    if "blink" in toks:
        out.append("Blink")
    if "blasphemy" in toks:
        out.append("Blasphemy")
    if "seething" in toks:
        out.append("Seething Metal")
    return list(dict.fromkeys(out))


def _prune_bp_to_skill_slot_cap(
    bp: v4.V3Blueprint,
    items: Sequence[v4.v2_mod.LiteralItem] = (),
    *,
    drop_order: Sequence[str] | None = None,
) -> v4.V3Blueprint:
    """Drop lowest-value auxiliary skills until `bp` fits PoE2 1.0's <= 9 (+ Unset Ring) Skill Gem Slots cap."""
    sp_gems = _estimated_spirit_gems_for_preset(bp.spirit_preset, bp.heralds)
    used, max_sl, _, _ = v4.count_blueprint_skill_gem_slots(bp, items, sp_gems)
    if used <= max_sl:
        return bp
    clr_m = str(bp.clear_skill_mode or "cyclone").strip().lower()
    order = drop_order or (
        (
            "use_slicing_winds",
            "use_echoing_strikes",
            "use_shock_and_awe",
            "use_ancestral_cry",
            "use_rain_of_steel",
            "use_bloodied_blade",
            "use_sandblast",
            "use_blade_conduit",
            "use_sand_scour",
            "use_blood_rage",
        )
        if clr_m == "eviscerate"
        else (
            "use_slicing_winds",
            "use_echoing_strikes",
            "use_shock_and_awe",
            "use_ancestral_cry",
            "use_rain_of_steel",
            "use_blood_rage",
            "use_bloodied_blade",
            "use_sandblast",
            "use_blade_conduit",
            "use_sand_scour",
        )
    )
    cur = bp
    for flag in order:
        if used <= max_sl:
            break
        if bool(getattr(cur, flag, False)):
            cur = dataclasses.replace(cur, **{flag: False})
            used, max_sl, _, _ = v4.count_blueprint_skill_gem_slots(cur, items, sp_gems)
    return cur


def _apply_spirit_preset_to_bp(bp: v4.V3Blueprint, spirit_preset: str, **rot_kw: object) -> v4.V3Blueprint:
    """Replace `spirit_preset` on `bp` while keeping `heralds`, `use_blink`, `use_defiance_banner`, and <=9 slots consistent."""
    toks = set(str(spirit_preset or "").strip().lower().split("_"))
    updated = dataclasses.replace(
        bp,
        spirit_preset=spirit_preset,
        heralds=_heralds_for_spirit_preset(spirit_preset),
        use_blink=("blink" in toks),
        use_defiance_banner=("dfb" in toks or "defiance" in str(spirit_preset or "").lower()),
        use_seething_metal=("seething" in toks),
        **rot_kw,
    )
    return _prune_bp_to_skill_slot_cap(updated)


def _worker_maa_sim_no_cap(args: tuple) -> tuple[tuple[int, int, float], dict | None]:
    """Top-level picklable worker for parallel ``simulate_v3_build_tier(..., enforce_price_cap=False)``."""
    bp, tier, alloc_nodes, ws2_nodes, ws1_nodes, items, jewels, disc_nodes, amulet_anoint = args
    try:
        r = v4.simulate_v3_build_tier(
            bp,
            tier,
            fixed_alloc_nodes=alloc_nodes,
            ws2_nodes_override=ws2_nodes,
            ws1_nodes_override=ws1_nodes,
            items_override=items,
            jewel_loadout=jewels,
            disconnected_nodes=disc_nodes,
            amulet_anoint=amulet_anoint,
            enforce_price_cap=False,
        )
        return _eval_rank_key(r, tier), r
    except (ValueError, RuntimeError, AssertionError):
        return (0, 0, -1e18), None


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
        if not dropped_any and rep.zero_notable_sub_attrs:
            # A 0-notable Attribute stub feeding only small non-notable nodes (e.g. Attr -> Attr -> Small) disconnects
            # its small tail if dropped one node at a time; drop the entire stub subtree and refill exact budget.
            for bn in sorted(rep.zero_notable_sub_attrs, key=int):
                if bn in protected or bn not in cur:
                    continue
                rem_set = cur - {bn}
                reach: set[str] = {root}
                stack = [root]
                while stack:
                    u = stack.pop()
                    for nb in tg.adj.get(u, ()):
                        if nb in rem_set and nb not in reach:
                            reach.add(nb)
                            stack.append(nb)
                stub = cur - reach
                if stub & protected:
                    continue
                if (
                    prior_complete is not None
                    and max_removals is not None
                    and len(prior_complete - (reach - {root})) > max_removals
                ):
                    continue
                trial = reach & cur
                need = len(stub)
                ok_fill = True
                for _k in range(need):
                    adj_cands = [
                        nb
                        for u in (trial | {root})
                        for nb in tg.adj.get(u, ())
                        if nb not in trial
                        and nb != root
                        and not _is_attr_node(nb, tg.eff_nodes)
                        and not tg.eff_nodes.get(nb, {}).get("ascendancyId")
                        and not tg.eff_nodes.get(nb, {}).get("isJewelSocket")
                        and not tg.eff_nodes.get(nb, {}).get("isKeystone")
                    ]
                    if not adj_cands:
                        ok_fill = False
                        break
                    best_add = max(
                        set(adj_cands),
                        key=lambda x: (
                            _score_maa_passive_node(x, tg.eff_nodes, has_blood_magic=has_blood_magic),
                            -int(x),
                        ),
                    )
                    trial.add(best_add)
                if ok_fill and len(trial) == budget:
                    cur = trial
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
    """Grow Mid from Early, connecting the current weapon branches and planned sockets."""
    cur = {str(n) for n in early_alloc}
    # Connect any required attachment or socket missing from the previous stage.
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
    has_bm = any(it.computed_global.get("blood_magic", 0.0) > 0.0 for it in items) or ("51749" in set(seed_alloc))
    cur_alloc = sorted({str(n) for n in seed_alloc}, key=int)
    budget = len(cur_alloc)
    sockets = {n for n in cur_alloc if tg.eff_nodes.get(n, {}).get("isJewelSocket")}
    extra_prot_set = {str(n) for n in extra_protected}
    protected = sockets | {n for n in cur_alloc if tg.eff_nodes.get(n, {}).get("isKeystone")} | extra_prot_set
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


def _has_blood_magic_for(
    bp: v4.V3Blueprint, items: Sequence[v4.v2_mod.LiteralItem], alloc_nodes: Sequence[str] = ()
) -> bool:
    """True iff the loadout actually uses Blood Magic via gear (`Blood Price`) or passive keystone (`51749`)."""
    return any(it.computed_global.get("blood_magic", 0.0) > 0.0 for it in items) or ("51749" in set(alloc_nodes))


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
    candidate_sizes: Sequence[int] = (6, 8, 10, 12, 16, 20, 24, 26, 28, 30),
    must_include_ws1: Iterable[str] = (),
    must_include_ws2: Iterable[str] = (),
    prior_complete: set[str] | None = None,
    max_removals: int | None = None,
) -> tuple[list[str], list[str], dict]:
    """Search legal Weapon Set I (Clear + Pinpoint 49122) vs Weapon Set II (Boss) splits up to 30 pts."""
    has_bm = _has_blood_magic_for(bp, items, alloc_nodes)
    js_set = {n for n in alloc_nodes if tg.eff_nodes.get(n, {}).get("isJewelSocket")}
    seed_ws1 = {str(n) for n in must_include_ws1}
    seed_ws2 = {str(n) for n in must_include_ws2} & {str(n) for n in alloc_nodes}
    prefer_ws2 = set(seed_ws2)
    splits: list[tuple[list[str], list[str]]] = []
    # Preserve exact prior (ws1, ws2) split when legal & Attribute-clean so Early->Mid incurs 0 WS reassignments!
    if seed_ws1 and seed_ws2 and len(seed_ws1) == len(seed_ws2):
        sh_exact = set(alloc_nodes) - seed_ws2
        s1_exact = sh_exact | seed_ws1
        if (
            audit_attribute_node_hygiene(sh_exact, tg.adj, tg.eff_nodes, root=root).is_clean
            and audit_attribute_node_hygiene(s1_exact, tg.adj, tg.eff_nodes, root=root).is_clean
        ):
            splits.append((sorted(seed_ws1, key=int), sorted(seed_ws2, key=int)))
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
                prefer_ws2,
                has_blood_magic=has_bm,
                must_include_ws1=seed_ws1,
            )
        except (AssertionError, ValueError):
            continue
        if prior_complete is not None and max_removals is not None:
            cur_complete = (set(alloc_nodes) | set(w1)) - {root}
            if len(prior_complete - cur_complete) > max_removals:
                continue
        if (w1, w2) not in splits:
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
    max_anoint_price_div: float | None = None,
) -> tuple[str, dict]:
    """Parallel amulet anoint search across top simulator-scored + curated PoE2 1.0 anointable notables."""
    geom = je.get_default_geometry()
    has_bm = _has_blood_magic_for(bp, items, alloc_nodes)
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
    # Unified whole-build budget: callers pass remaining headroom via `max_anoint_price_div`;
    # when omitted, fall back to the single tier known-subtotal/target cap (no rigid per-slot sub-cap).
    t_an = tier.strip().lower()
    anoint_cap_div = (
        max(0.0, float(max_anoint_price_div))
        if max_anoint_price_div is not None
        else MAA_WHOLE_BUILD_KNOWN_SUBTOTAL_CAPS_DIV.get(t_an, MAA_ANOINT_BUDGET_DIV.get(t_an))
    )
    if t_an == "early":
        # Always include 0-Div un-anointed baseline on Early so a Liquid Emotion anoint wins ONLY on merit + budget!
        cand_names.append("")
        seen.add("")
    # Scan curated + top scored notables, PLUS top affordable notables when cap is tight (e.g. Early <= 5D!)
    scan_pool = list(_MAA_CURATED_ANOINTS) + [nm for _, nm in scored_top[:18]]
    if anoint_cap_div is not None and anoint_cap_div <= 2.0:
        affordable_scored: list[str] = []
        for _, nm in scored_top:
            if len(affordable_scored) >= 24:
                break
            nm_c = str(nm).strip()
            if not nm_c or nm_c in seen:
                continue
            try:
                nid_c = v4.resolve_anointable_notable_nid_safe(geom, nm_c)
            except (ValueError, KeyError):
                continue
            if nid_c in alloc_set:
                continue
            p_c, _ = _verified_anoint_price_div(nid_c)
            if p_c is not None and p_c <= anoint_cap_div + 1e-9:
                affordable_scored.append(nm_c)
        scan_pool.extend(affordable_scored)
    for nm in scan_pool:
        nm_clean = str(nm).strip()
        if not nm_clean or nm_clean in seen:
            continue
        try:
            nid = v4.resolve_anointable_notable_nid_safe(geom, nm_clean)
        except (ValueError, KeyError):
            continue
        if nid in alloc_set:
            continue
        if anoint_cap_div is not None:
            an_p, _ = _verified_anoint_price_div(nid)
            if an_p is None or an_p > anoint_cap_div + 1e-9:
                continue
        seen.add(nm_clean)
        cand_names.append(str(geom.anointable_notables[nid]["name"]).strip())
    if not cand_names:
        raise ValueError(f"No anointable notable fits cap {anoint_cap_div} for tier={tier!r}")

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
        mid_mand = set(early_ws1_attach)
        seed_alloc = _grow_mid_from_early(
            early_anchor["alloc_nodes"],
            mid_budget,
            root,
            tg,
            mandatory_nodes=mid_mand,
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
        cyc_supports=win_sups.get("Cyclone", bp.cyc_supports),
        icry_supports=win_sups.get("Infernal Cry", bp.icry_supports),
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

    # 4. Search Amulet Anoint across ALL endgame tiers (including cheap verified Liquid Emotions on Early <= 5D!)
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
        max_lineage_price_div=_remaining_lineage_budget_div(tier, res_tier, bp, items, win_anoint),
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
            cyc_supports=win_sups2.get("Cyclone", bp.cyc_supports),
            icry_supports=win_sups2.get("Infernal Cry", bp.icry_supports),
            chase_use_atalui=("Atalui's Bloodletting" in win_sups2["Worldcutter"]),
        )
        res_tier = res_sup2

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


# ---------------------------------------------------------------------------
# Bounded Deterministic Diverse Joint Endgame Search (`_optimize_tier_diverse_joint`)
# ---------------------------------------------------------------------------

# Verified Priority-1 PoE2 1.0 Duelist1 (Master at Arms) 8-point ascendancy presets.
# Note: Only the TWO active Weapon Set Masteries (Set I + Set II) are exported in PoB2 XML;
# Set III Ruin (`32805`: +1 Glory on kill) is kept only in in-game note metadata unless chosen as Set I/II!
_MAA_ASC_PRESETS: dict[str, dict] = {
    "malice_pinpoint_karui_bs": {
        "nodes": ("34463", "50042", "8478", "49122", "45394", "30726", "1276", "57008", "27144", "34566", "49874"),
        "lucky_phys": False,
        "use_malice_impale": True,
        "vaal_fire_leech": False,
        "karui_phys_pct": 15.0,
        "asc_flat_life": 200.0,
        "defensive_style": "bait_and_switch",
        "formative_years": "pit_fighter",
    },
    "conviction_pinpoint_karui_bs": {
        "nodes": ("34463", "50042", "13437", "49122", "45394", "30726", "1276", "57008", "27144", "34566", "49874"),
        "lucky_phys": True,
        "use_malice_impale": False,
        "vaal_fire_leech": False,
        "karui_phys_pct": 15.0,
        "asc_flat_life": 200.0,
        "defensive_style": "bait_and_switch",
        "formative_years": "pit_fighter",
    },
    "determination_pinpoint_karui_bs": {
        "nodes": ("34463", "50042", "46444", "49122", "45394", "30726", "1276", "57008", "27144", "34566", "49874"),
        "lucky_phys": False,
        "use_malice_impale": False,
        "vaal_fire_leech": False,
        "karui_phys_pct": 15.0,
        "asc_flat_life": 200.0,
        "defensive_style": "bait_and_switch",
        "formative_years": "pit_fighter",
    },
    "consideration_pinpoint_karui_bs": {
        "nodes": ("34463", "50042", "18262", "49122", "45394", "30726", "1276", "57008", "27144", "34566", "49874"),
        "lucky_phys": False,
        "use_malice_impale": False,
        "vaal_fire_leech": False,
        "karui_phys_pct": 15.0,
        "asc_flat_life": 200.0,
        "defensive_style": "bait_and_switch",
        "formative_years": "pit_fighter",
    },
    "malice_pinpoint_vaal_bs": {
        "nodes": ("34463", "50042", "8478", "49122", "45394", "30726", "1276", "57008", "27144", "34566", "1718"),
        "lucky_phys": False,
        "use_malice_impale": True,
        "vaal_fire_leech": True,
        "karui_phys_pct": 0.0,
        "asc_flat_life": 0.0,
        "defensive_style": "bait_and_switch",
        "formative_years": "pit_fighter",
    },
    "conviction_pinpoint_vaal_bs": {
        "nodes": ("34463", "50042", "13437", "49122", "45394", "30726", "1276", "57008", "27144", "34566", "1718"),
        "lucky_phys": True,
        "use_malice_impale": False,
        "vaal_fire_leech": True,
        "karui_phys_pct": 0.0,
        "asc_flat_life": 0.0,
        "defensive_style": "bait_and_switch",
        "formative_years": "pit_fighter",
    },
    "malice_pinpoint_maraketh_bs": {
        "nodes": ("34463", "50042", "8478", "49122", "45394", "30726", "1276", "57008", "27144", "34566", "37"),
        "lucky_phys": False,
        "use_malice_impale": True,
        "vaal_fire_leech": False,
        "karui_phys_pct": 0.0,
        "asc_flat_life": 0.0,
        "defensive_style": "bait_and_switch",
        "formative_years": "pit_fighter",
    },
    "malice_pinpoint_karui_restraint": {
        "nodes": ("34463", "50042", "8478", "49122", "45394", "30726", "1276", "57008", "27144", "34566", "49874"),
        "lucky_phys": False,
        "use_malice_impale": True,
        "vaal_fire_leech": False,
        "karui_phys_pct": 15.0,
        "asc_flat_life": 200.0,
        "defensive_style": "restraint",
        "formative_years": "pit_fighter",
    },
    "malice_pinpoint_karui_abundance": {
        "nodes": ("34463", "50042", "8478", "49122", "45394", "30726", "1276", "57008", "27144", "34566", "49874"),
        "lucky_phys": False,
        "use_malice_impale": True,
        "vaal_fire_leech": False,
        "karui_phys_pct": 15.0,
        "asc_flat_life": 200.0,
        "defensive_style": "abundance",
        "formative_years": "pit_fighter",
    },
    "malice_ruin_karui_bs": {
        "nodes": ("34463", "50042", "8478", "32805", "45394", "30726", "1276", "57008", "27144", "34566", "49874"),
        "lucky_phys": False,
        "use_malice_impale": True,
        "vaal_fire_leech": False,
        "karui_phys_pct": 15.0,
        "asc_flat_life": 200.0,
        "defensive_style": "bait_and_switch",
        "formative_years": "pit_fighter",
    },
    "malice_ruin_vaal_bs": {
        "nodes": ("34463", "50042", "8478", "32805", "45394", "30726", "1276", "57008", "27144", "34566", "1718"),
        "lucky_phys": False,
        "use_malice_impale": True,
        "vaal_fire_leech": True,
        "karui_phys_pct": 0.0,
        "asc_flat_life": 0.0,
        "defensive_style": "bait_and_switch",
        "formative_years": "pit_fighter",
    },
    # Knight (`Duelist2`, start `39383`) presets (8 paid nodes).
    # Includes both full-auto Squire (`Infernal Cry` + `Sniper's Mark`) and Mark-only Squire (`Sniper's Mark` only,
    # keeping player-empowered `Infernal Cry` + Raging Cry Rage + warcry recency), `surrounded_dmg` Crusade variants,
    # and the optional `Honourbound` (`39210`) + `Oathsworn` (`14460`) Valour preset (zeroes Rage/Berserk per `Darkness.txt:108-111`).
    "knight_banner_chariot_crusade_squire_kalguuran": {
        "asc_id": "Duelist2",
        "asc_name": "Knight",
        "asc_start": "39383",
        "nodes": ("3731", "36189", "60949", "7040", "62406", "52121", "15395", "52006"),
        "squire_skills": ("Infernal Cry", "Sniper's Mark"),
        "knight_standard": "kalguuran",
        "knight_crusade_mode": "boss_dmg",
        "lucky_phys": False,
        "use_malice_impale": False,
        "vaal_fire_leech": False,
        "karui_phys_pct": 0.0,
        "asc_flat_life": 0.0,
        "weapon_attr_red_pct": 0.0,
        "defensive_style": "none",
        "formative_years": "none",
    },
    "knight_banner_chariot_crusade_squire_ezomyte": {
        "asc_id": "Duelist2",
        "asc_name": "Knight",
        "asc_start": "39383",
        "nodes": ("3731", "36189", "60949", "7040", "62406", "52121", "15395", "52006"),
        "squire_skills": ("Infernal Cry", "Sniper's Mark"),
        "knight_standard": "ezomyte",
        "knight_crusade_mode": "boss_dmg",
        "lucky_phys": False,
        "use_malice_impale": False,
        "vaal_fire_leech": False,
        "karui_phys_pct": 0.0,
        "asc_flat_life": 0.0,
        "weapon_attr_red_pct": 0.0,
        "defensive_style": "none",
        "formative_years": "none",
    },
    "knight_banner_chariot_crusade_squire_karui": {
        "asc_id": "Duelist2",
        "asc_name": "Knight",
        "asc_start": "39383",
        "nodes": ("3731", "36189", "60949", "7040", "62406", "52121", "15395", "52006"),
        "squire_skills": ("Infernal Cry", "Sniper's Mark"),
        "knight_standard": "karui",
        "knight_crusade_mode": "boss_dmg",
        "lucky_phys": False,
        "use_malice_impale": False,
        "vaal_fire_leech": False,
        "karui_phys_pct": 0.0,
        "asc_flat_life": 0.0,
        "weapon_attr_red_pct": 0.0,
        "defensive_style": "none",
        "formative_years": "none",
    },
    "knight_banner_chariot_crusade_squire_vaal": {
        "asc_id": "Duelist2",
        "asc_name": "Knight",
        "asc_start": "39383",
        "nodes": ("3731", "36189", "60949", "7040", "62406", "52121", "15395", "52006"),
        "squire_skills": ("Infernal Cry", "Sniper's Mark"),
        "knight_standard": "vaal",
        "knight_crusade_mode": "boss_dmg",
        "lucky_phys": False,
        "use_malice_impale": False,
        "vaal_fire_leech": False,
        "karui_phys_pct": 0.0,
        "asc_flat_life": 0.0,
        "weapon_attr_red_pct": 0.0,
        "defensive_style": "none",
        "formative_years": "none",
    },
    "knight_banner_chariot_crusade_bastion_kalguuran": {
        "asc_id": "Duelist2",
        "asc_name": "Knight",
        "asc_start": "39383",
        "nodes": ("3731", "36189", "60949", "7040", "62406", "52121", "19198", "60095"),
        "squire_skills": (),
        "knight_standard": "kalguuran",
        "knight_crusade_mode": "boss_dmg",
        "lucky_phys": False,
        "use_malice_impale": False,
        "vaal_fire_leech": False,
        "karui_phys_pct": 0.0,
        "asc_flat_life": 0.0,
        "weapon_attr_red_pct": 0.0,
        "defensive_style": "none",
        "formative_years": "none",
    },
    "knight_banner_chariot_crusade_squire_smark_kalguuran": {
        "asc_id": "Duelist2",
        "asc_name": "Knight",
        "asc_start": "39383",
        "nodes": ("3731", "36189", "60949", "7040", "62406", "52121", "15395", "52006"),
        "squire_skills": ("Sniper's Mark",),
        "knight_standard": "kalguuran",
        "knight_crusade_mode": "boss_dmg",
        "lucky_phys": False,
        "use_malice_impale": False,
        "vaal_fire_leech": False,
        "karui_phys_pct": 0.0,
        "asc_flat_life": 0.0,
        "weapon_attr_red_pct": 0.0,
        "defensive_style": "none",
        "formative_years": "none",
    },
    "knight_banner_chariot_crusade_squire_smark_ezomyte": {
        "asc_id": "Duelist2",
        "asc_name": "Knight",
        "asc_start": "39383",
        "nodes": ("3731", "36189", "60949", "7040", "62406", "52121", "15395", "52006"),
        "squire_skills": ("Sniper's Mark",),
        "knight_standard": "ezomyte",
        "knight_crusade_mode": "boss_dmg",
        "lucky_phys": False,
        "use_malice_impale": False,
        "vaal_fire_leech": False,
        "karui_phys_pct": 0.0,
        "asc_flat_life": 0.0,
        "weapon_attr_red_pct": 0.0,
        "defensive_style": "none",
        "formative_years": "none",
    },
    "knight_banner_chariot_crusade_squire_smark_karui": {
        "asc_id": "Duelist2",
        "asc_name": "Knight",
        "asc_start": "39383",
        "nodes": ("3731", "36189", "60949", "7040", "62406", "52121", "15395", "52006"),
        "squire_skills": ("Sniper's Mark",),
        "knight_standard": "karui",
        "knight_crusade_mode": "boss_dmg",
        "lucky_phys": False,
        "use_malice_impale": False,
        "vaal_fire_leech": False,
        "karui_phys_pct": 0.0,
        "asc_flat_life": 0.0,
        "weapon_attr_red_pct": 0.0,
        "defensive_style": "none",
        "formative_years": "none",
    },
    "knight_banner_chariot_crusade_squire_smark_vaal": {
        "asc_id": "Duelist2",
        "asc_name": "Knight",
        "asc_start": "39383",
        "nodes": ("3731", "36189", "60949", "7040", "62406", "52121", "15395", "52006"),
        "squire_skills": ("Sniper's Mark",),
        "knight_standard": "vaal",
        "knight_crusade_mode": "boss_dmg",
        "lucky_phys": False,
        "use_malice_impale": False,
        "vaal_fire_leech": False,
        "karui_phys_pct": 0.0,
        "asc_flat_life": 0.0,
        "weapon_attr_red_pct": 0.0,
        "defensive_style": "none",
        "formative_years": "none",
    },
    "knight_banner_chariot_crusade_surrounded_squire_smark_kalguuran": {
        "asc_id": "Duelist2",
        "asc_name": "Knight",
        "asc_start": "39383",
        "nodes": ("3731", "36189", "60949", "7040", "62406", "52121", "15395", "52006"),
        "squire_skills": ("Sniper's Mark",),
        "knight_standard": "kalguuran",
        "knight_crusade_mode": "surrounded_dmg",
        "lucky_phys": False,
        "use_malice_impale": False,
        "vaal_fire_leech": False,
        "karui_phys_pct": 0.0,
        "asc_flat_life": 0.0,
        "weapon_attr_red_pct": 0.0,
        "defensive_style": "none",
        "formative_years": "none",
    },
    "knight_banner_chariot_crusade_surrounded_squire_smark_ezomyte": {
        "asc_id": "Duelist2",
        "asc_name": "Knight",
        "asc_start": "39383",
        "nodes": ("3731", "36189", "60949", "7040", "62406", "52121", "15395", "52006"),
        "squire_skills": ("Sniper's Mark",),
        "knight_standard": "ezomyte",
        "knight_crusade_mode": "surrounded_dmg",
        "lucky_phys": False,
        "use_malice_impale": False,
        "vaal_fire_leech": False,
        "karui_phys_pct": 0.0,
        "asc_flat_life": 0.0,
        "weapon_attr_red_pct": 0.0,
        "defensive_style": "none",
        "formative_years": "none",
    },
    # Note: `Oathsworn` (`14460`) grants an unmodeled random non-damaging Shrine buff; also include a variant trading
    # `Oathsworn` for `Bannerlord` (`36189`) Ezomyte so `Honourbound` can compete with fully modeled stats.
    "knight_honourbound_oathsworn_chariot_squire_smark": {
        "asc_id": "Duelist2",
        "asc_name": "Knight",
        "asc_start": "39383",
        "nodes": ("55891", "39210", "60122", "14460", "60949", "7040", "15395", "52006"),
        "squire_skills": ("Sniper's Mark",),
        "knight_standard": "none",
        "knight_crusade_mode": "boss_dmg",
        "lucky_phys": False,
        "use_malice_impale": False,
        "vaal_fire_leech": False,
        "karui_phys_pct": 0.0,
        "asc_flat_life": 0.0,
        "weapon_attr_red_pct": 0.0,
        "defensive_style": "none",
        "formative_years": "none",
    },
    "knight_honourbound_banner_chariot_squire_smark_ezomyte": {
        "asc_id": "Duelist2",
        "asc_name": "Knight",
        "asc_start": "39383",
        "nodes": ("55891", "39210", "3731", "36189", "60949", "7040", "15395", "52006"),
        "squire_skills": ("Sniper's Mark",),
        "knight_standard": "ezomyte",
        "knight_crusade_mode": "boss_dmg",
        "lucky_phys": False,
        "use_malice_impale": False,
        "vaal_fire_leech": False,
        "karui_phys_pct": 0.0,
        "asc_flat_life": 0.0,
        "weapon_attr_red_pct": 0.0,
        "defensive_style": "none",
        "formative_years": "none",
    },
    "knight_banner_chariot_crusade_squire_smark_maraketh": {
        "asc_id": "Duelist2",
        "asc_name": "Knight",
        "asc_start": "39383",
        "nodes": ("3731", "36189", "60949", "7040", "62406", "52121", "15395", "52006"),
        "squire_skills": ("Sniper's Mark",),
        "knight_standard": "maraketh",
        "knight_crusade_mode": "boss_dmg",
        "lucky_phys": False,
        "use_malice_impale": False,
        "vaal_fire_leech": False,
        "karui_phys_pct": 0.0,
        "asc_flat_life": 0.0,
        "weapon_attr_red_pct": 0.0,
        "defensive_style": "none",
        "formative_years": "none",
    },
    # MAA `Lessons in War` (`635`) Warbands (exact 8-paid-node connected paths from `62386` using `Manifold Master` `50042`!)
    "maa_redblade_warband_malice": {
        "asc_id": "Duelist1",
        "asc_name": "Master at Arms",
        "asc_start": "62386",
        "nodes": ("34463", "50042", "8478", "49122", "42459", "635", "15479", "15234", "45394", "30726"),
        "warband_choice": "redblade",
        "lucky_phys": False,
        "use_malice_impale": True,
        "vaal_fire_leech": False,
        "karui_phys_pct": 0.0,
        "asc_flat_life": 0.0,
        "weapon_attr_red_pct": 20.0,
        "defensive_style": "none",
        "formative_years": "pit_fighter",
    },
    "maa_brinerot_warband_malice": {
        "asc_id": "Duelist1",
        "asc_name": "Master at Arms",
        "asc_start": "62386",
        "nodes": ("34463", "50042", "8478", "49122", "42459", "635", "5252", "2349", "45394", "30726"),
        "warband_choice": "brinerot",
        "lucky_phys": False,
        "use_malice_impale": True,
        "vaal_fire_leech": False,
        "karui_phys_pct": 0.0,
        "asc_flat_life": 0.0,
        "weapon_attr_red_pct": 20.0,
        "defensive_style": "none",
        "formative_years": "pit_fighter",
    },
    "maa_mutewind_warband_malice": {
        "asc_id": "Duelist1",
        "asc_name": "Master at Arms",
        "asc_start": "62386",
        "nodes": ("34463", "50042", "8478", "49122", "42459", "635", "40578", "26959", "45394", "30726"),
        "warband_choice": "mutewind",
        "lucky_phys": False,
        "use_malice_impale": True,
        "vaal_fire_leech": False,
        "karui_phys_pct": 0.0,
        "asc_flat_life": 0.0,
        "weapon_attr_red_pct": 20.0,
        "defensive_style": "none",
        "formative_years": "pit_fighter",
    },
    "maa_mutewind_warband_mountain": {
        "asc_id": "Duelist1",
        "asc_name": "Master at Arms",
        "asc_start": "62386",
        "nodes": ("34463", "50042", "8478", "49122", "42459", "635", "40578", "38214", "45394", "30726"),
        "warband_choice": "mutewind",
        "lucky_phys": False,
        "use_malice_impale": True,
        "vaal_fire_leech": False,
        "karui_phys_pct": 0.0,
        "asc_flat_life": 0.0,
        "weapon_attr_red_pct": 20.0,
        "defensive_style": "none",
        "formative_years": "pit_fighter",
    },
    "maa_slumborn_sand_disks_karui_bs": {
        "asc_id": "Duelist1",
        "asc_name": "Master at Arms",
        "asc_start": "62386",
        "nodes": ("34463", "50042", "8478", "49122", "45394", "30726", "1276", "57008", "27144", "34566", "49874"),
        "lucky_phys": False,
        "use_malice_impale": True,
        "vaal_fire_leech": False,
        "karui_phys_pct": 15.0,
        "asc_flat_life": 200.0,
        "weapon_attr_red_pct": 20.0,
        "defensive_style": "bait_and_switch",
        "formative_years": "slumborn",
    },
    "maa_restraint_malice_karui": {
        "asc_id": "Duelist1",
        "asc_name": "Master at Arms",
        "asc_start": "62386",
        "nodes": ("34463", "50042", "8478", "49122", "45394", "30726", "1276", "57008", "27144", "34566", "49874"),
        "lucky_phys": False,
        "use_malice_impale": True,
        "vaal_fire_leech": False,
        "karui_phys_pct": 15.0,
        "asc_flat_life": 200.0,
        "weapon_attr_red_pct": 20.0,
        "defensive_style": "restraint",
        "formative_years": "pit_fighter",
    },
}


def get_duelist_asc_presets() -> dict[str, dict]:
    """Return all Duelist ascendancy presets (`Master at Arms` + `Knight`, including optional `Honourbound`)."""
    return dict(_MAA_ASC_PRESETS)


_MAA_SWORD_BASE_POOL: tuple[str, ...] = (
    "Greatsword",
    "Flamberge",
    "Holy Longsword",
    "Balanced Longsword",
    "Khanda",
    "Hungering Longsword",
    "Lithe Blade",
    "Runemastered Vampiric Longsword",
)

_MAA_SPIRIT_PRESETS_BY_TIER: dict[str, tuple[str, ...]] = {
    "early": (
        "hob_wb_berserk_prec1",
        "hob_wb_clarity1",
        "hob_wb_vit1",
        "hob_berserk_prec1",
        "hob_berserk_vit2",
        "hob_attr_vit2",
        "hob_vit2",
        "hob_hoa_wb",
        "hob_wb_berserk_clarity1",
        "hob_hoa_wb_berserk",
        "wb_berserk_vit2",
        "wb_berserk_prec1",
        "hoi_wb_berserk_prec1",
        "hot_wb_berserk_prec1",
        "wd_wb_berserk_prec1",
    ),
    "mid": (
        "hob_wb_berserk_prec1",
        "hob_wb_vit1",
        "hob_berserk_vit2",
        "hob_berserk_prec1",
        "hob_vit2",
        "hob_hoa_wb",
        "hob_hoa_wb_berserk",
        "hob_wb_berserk_clarity1",
        "hob_wb_berserk_vit1",
        "wb_berserk_vit2",
        "wb_berserk_prec1",
        "db_wb_berserk",
        "hoi_wb_berserk_prec1",
        "hot_wb_berserk_prec1",
        "hot_berserk_vit2",
        "dfb_wb_berserk",
        "wd_wb_berserk_prec1",
        "seething_hob_berserk",
        "seething_hob_vit2",
    ),
    "late": (
        "hob_wb_berserk_prec1",
        "hob_wb_vit1",
        "hob_berserk_vit2",
        "hob_berserk_prec1",
        "hob_vit2",
        "hob_hoa_wb",
        "hob_hoa_wb_berserk",
        "hob_hoa_wb_berserk_prec1",
        "hob_wb_berserk_vit1",
        "hob_wb_berserk_vit2",
        "wb_berserk_vit2",
        "wb_berserk_prec1",
        "db_wb_berserk",
        "db_wb_berserk_vit2",
        "hoi_wb_berserk_prec1",
        "hot_wb_berserk_prec1",
        "hot_berserk_vit2",
        "dfb_wb_berserk",
        "dfb_berserk",
        "dfb_wb_berserk_vit2",
        "hot_dfb_berserk",
        "blink_berserk",
        "blink_wb",
        "blink_hob",
        "blink_hot",
        "blink_hob_berserk",
        "blink_hot_berserk",
        "wd_wb_berserk_prec1",
        "berserk_vit2",
    ),
    "chase": (
        "hob_wb_berserk_prec1",
        "hob_wb_vit1",
        "hob_berserk_vit2",
        "hob_berserk_prec1",
        "hob_vit2",
        "hob_hoa_wb",
        "hob_hoa_wb_berserk",
        "hob_hoa_wb_berserk_prec1",
        "hob_wb_berserk_vit1",
        "hob_wb_berserk_vit2",
        "wb_berserk_vit2",
        "wb_berserk_prec1",
        "db_wb_berserk",
        "db_wb_berserk_vit2",
        "hoi_wb_berserk_prec1",
        "hot_wb_berserk_prec1",
        "hot_berserk_vit2",
        "dfb_wb_berserk",
        "dfb_berserk",
        "dfb_wb_berserk_vit2",
        "hot_dfb_berserk",
        "blink_berserk",
        "blink_wb",
        "blink_hob",
        "blink_hot",
        "blink_hob_berserk",
        "blink_hot_berserk",
        "wd_wb_berserk_prec1",
        "berserk_vit2",
    ),
}


@dataclasses.dataclass(frozen=True)
class MaaArchCandidate:
    """One complete architecture candidate (gear chassis + ascendancy + lesson + spirit + socket plan)."""

    arch_id: str
    family_key: str
    gear_spec: v4s.MaaGearSpec
    asc_preset: str = "malice_pinpoint_karui_bs"
    karui_lesson: str = "kaom"
    spirit_preset: str = "hob_wb_berserk_prec1"
    socket_plan: tuple[str, ...] = ("11753", "42961")
    use_smark: bool = False
    use_bloodied_blade: bool = False
    use_sand_scour: bool = False
    use_sandblast: bool | None = None
    use_laviangas: bool | None = None
    use_blink: bool = False
    use_defiance_banner: bool = False
    use_echoing_strikes: bool = False
    use_shock_and_awe: bool = False
    use_slicing_winds: bool = False
    use_ancestral_cry: bool = False
    use_blasphemy: bool = False
    use_coc_comet: bool = False
    clear_skill_mode: str = "cyclone"
    warband_choice: str = "none"


def _discover_socket_plans(
    tg: v4.TreeGraph,
    *,
    tier: str,
    root: str = "50986",
    early_sockets: Sequence[str] = (),
) -> list[tuple[str, ...]]:
    """Discover variable jewel socket count (1..4) and location plans from `tree-1.0.0.json` BFS distance."""
    dist: dict[str, int] = {root: 0}
    q = [root]
    for u in q:
        du = dist[u]
        for nb in sorted(tg.adj.get(u, ()), key=int):
            if nb not in dist:
                dist[nb] = du + 1
                q.append(nb)
    near_js = [
        nid
        for _, nid in sorted(
            (dist[nid], nid)
            for nid, nd in tg.eff_nodes.items()
            if nd.get("isJewelSocket") and not nd.get("ascendancyId") and nid in dist
        )
    ][:6]

    t = tier.strip().lower()
    plans: list[tuple[str, ...]] = []
    if t == "mid" and early_sockets:
        base_e = tuple(sorted({str(s) for s in early_sockets}, key=int))
        plans.append(base_e)
        for s in near_js:
            if s not in base_e and len(base_e) < 3:
                plans.append(tuple(sorted((*base_e, s), key=int)))
            if len(plans) >= 4:
                break
        return plans

    if t == "early":
        # Test 1-socket, 2-socket, and 3-socket plans across distinct Duelist/Marauder/Mercenary sectors!
        for s in near_js[:3]:
            plans.append((s,))
        for a, b in itertools.combinations(near_js[:4], 2):
            plans.append(tuple(sorted((a, b), key=int)))
        if len(near_js) >= 4:
            plans.append(tuple(sorted((near_js[0], near_js[2], near_js[3]), key=int)))
            plans.append(tuple(sorted((near_js[0], near_js[1], near_js[3]), key=int)))
    else:
        # Late & Chase: variable 2-socket, 3-socket, and 4-socket plans across distinct locations!
        if len(near_js) >= 4:
            plans.append(tuple(sorted((near_js[0], near_js[3]), key=int)))
            plans.append(tuple(sorted((near_js[0], near_js[2]), key=int)))
            plans.append(tuple(sorted((near_js[0], near_js[1]), key=int)))
            plans.append(tuple(sorted((near_js[0], near_js[2], near_js[3]), key=int)))
            plans.append(tuple(sorted((near_js[0], near_js[1], near_js[3]), key=int)))
        if len(near_js) >= 6:
            plans.append(tuple(sorted((near_js[0], near_js[3], near_js[5]), key=int)))
            plans.append(tuple(sorted((near_js[0], near_js[3], near_js[4]), key=int)))
            plans.append(tuple(sorted((near_js[0], near_js[2], near_js[3], near_js[5]), key=int)))
            plans.append(tuple(sorted((near_js[0], near_js[1], near_js[2], near_js[3]), key=int)))
            plans.append(tuple(sorted((near_js[0], near_js[2], near_js[3], near_js[4]), key=int)))
    seen: set[tuple[str, ...]] = set()
    uniq: list[tuple[str, ...]] = []
    for p in plans:
        if p and p not in seen:
            seen.add(p)
            uniq.append(p)
    return uniq


def _build_blueprint_for_arch(tier: str, cand: MaaArchCandidate) -> v4.V3Blueprint:
    """Build a complete `V3Blueprint` faithfully reflecting `cand` (chassis, BM mode, ascendancy, spirit, supports)."""
    t = tier.strip().lower()
    is_v7 = t in ("late", "chase")
    base_bp = _build_maa_base_blueprint(cand.karui_lesson, is_v7=is_v7)
    ap = _MAA_ASC_PRESETS[cand.asc_preset]
    armor_mode = (
        "armour_bp_passive"
        if cand.gear_spec.sustain_mode == "passive_bm"
        else ("armour_bp" if cand.gear_spec.sustain_mode == "blood_magic" else "armour_mana")
    )
    has_bm = cand.gear_spec.sustain_mode in ("blood_magic", "passive_bm")
    # Adapted budget-compliant starter support defaults so Phase 1/2 NEVER screens with overbudget 29-33d Lineage supports!
    allow_exp_lin_init = t == "chase"
    if not has_bm:
        wc_init = (
            ("Combo Finisher II", "Burgeon II", "Close Combat II", "Fire Attunement", "Atalui's Bloodletting")
            if allow_exp_lin_init
            else (
                ("Combo Finisher II", "Burgeon II", "Close Combat II", "Efficiency II")
                if t in ("early", "mid")
                else ("Combo Finisher II", "Burgeon II", "Close Combat II", "Fire Attunement", "Efficiency II")
            )
        )
        sb_init = (
            ("Magnified Area II", "Close Combat II", "Fire Attunement", "Rakiata's Flow", "Efficiency II")
            if allow_exp_lin_init
            else ("Magnified Area II", "Close Combat II", "Fire Attunement", "Heavy Swing", "Efficiency II")
        )
        bb_init = ("Rapid Attacks II", "Open Wound", "Efficiency II")
        ss_init = ("Rapid Attacks II", "Efficiency II")
        cyc_init = (
            ("Magnified Area II", "Momentum", "Efficiency II", "Rage III")
            if t in ("early", "mid")
            else ("Magnified Area II", "Momentum", "Mobility", "Efficiency II", "Rage III")
        )
        icry_init = ("Cooldown Recovery II", "Raging Cry", "Efficiency II")
    else:
        imp_or_heft = "Impale" if ap["lucky_phys"] else "Heft"
        wc_init = (
            ("Combo Finisher II", "Burgeon II", "Close Combat II", "Rageforged II")
            if t in ("early", "mid")
            else (
                ("Combo Finisher II", "Burgeon II", "Close Combat II", "Fire Attunement", "Supercritical")
                if is_v7
                else ("Combo Finisher II", "Burgeon II", "Close Combat II", "Fire Attunement", imp_or_heft)
            )
        )
        sb_init = (
            ("Magnified Area II", "Close Combat II", "Fire Attunement", "Rakiata's Flow", imp_or_heft)
            if allow_exp_lin_init
            else ("Magnified Area II", "Close Combat II", "Fire Attunement", "Heavy Swing", imp_or_heft)
        )
        bb_init = ("Rapid Attacks II", "Open Wound", "Heft")
        ss_init = ("Rapid Attacks II", "Heft")
        cyc_init = (
            ("Magnified Area II", "Momentum", "Burgeon II", "Rage III")
            if t in ("early", "mid")
            else ("Magnified Area II", "Momentum", "Burgeon II", "Rage III", "Mobility")
        )
        icry_init = ("Cooldown Recovery II", "Tireless", "Raging Cry")

    # `bp.heralds` MUST contain ONLY Herald gems (War Banner, Dread Banner, Wind Dancer & Berserk are added by `engine.py`!).
    _sp_toks = set(cand.spirit_preset.strip().lower().split("_"))
    eff_heralds = _heralds_for_spirit_preset(cand.spirit_preset)
    eff_use_laviangas = (
        bool(cand.use_laviangas)
        if cand.use_laviangas is not None
        else ((not has_bm) and bool(cand.gear_spec.use_laviangas or t in ("mid", "late", "chase")))
    )
    _om = (cand.gear_spec.offhand_mode or "none").strip().lower()
    eff_gb = bool(cand.gear_spec.giants_blood)
    eff_wmode = "crit_dw_2h" if (eff_gb and _om in ("same_2h", "rare_2h", "agnar", "sable_edge", "oro")) else "crit_2h"
    # Glory is generated per skill (`Keywords.txt:4443`), so do not suppress Sandblast on banner presets.
    eff_use_sb = bool(cand.use_sandblast) if cand.use_sandblast is not None else True
    _arch_asc_nodes = list(ap["nodes"])
    _arch_asc_id, _arch_asc_name, _, _arch_asc_start = v4.resolve_duelist_asc_meta(_arch_asc_nodes, ap)
    bp_built = dataclasses.replace(
        base_bp,
        asc_id=_arch_asc_id,
        asc_name=_arch_asc_name,
        asc_start=_arch_asc_start,
        extra_passive_pts=v4.compute_asc_extra_passive_pts(_arch_asc_nodes, _arch_asc_id),
        weapon_mode=eff_wmode,
        giants_blood=eff_gb,
        armor_mode=armor_mode,
        asc_nodes=_arch_asc_nodes,
        use_bloodied_blade=bool(cand.use_bloodied_blade),
        use_sand_scour=bool(cand.use_sand_scour),
        use_smark=bool(cand.use_smark),
        use_sandblast=eff_use_sb,
        use_icry=True,
        use_laviangas=eff_use_laviangas,
        use_blink=bool(cand.use_blink or ("blink" in _sp_toks)),
        use_defiance_banner=bool(cand.use_defiance_banner or ("dfb" in _sp_toks)),
        use_echoing_strikes=bool(cand.use_echoing_strikes),
        use_shock_and_awe=bool(cand.use_shock_and_awe),
        use_slicing_winds=bool(cand.use_slicing_winds),
        use_ancestral_cry=bool(cand.use_ancestral_cry),
        use_blasphemy=bool(cand.use_blasphemy or ("blasphemy" in _sp_toks)),
        use_coc_comet=bool(cand.use_coc_comet or cand.gear_spec.amulet_mode == "absent_coc"),
        use_cradle_of_blood=bool(cand.gear_spec.use_cradle_of_blood),
        clear_skill_mode=str(cand.clear_skill_mode or "cyclone"),
        ws1_sword_base=str(cand.gear_spec.ws1_sword_base or ""),
        warband_choice=str(cand.warband_choice if cand.warband_choice != "none" else ap.get("warband_choice", "none")),
        lucky_phys=bool(ap["lucky_phys"]),
        use_malice_impale=bool(ap["use_malice_impale"]),
        vaal_fire_leech=bool(ap["vaal_fire_leech"]),
        karui_phys_pct=float(ap["karui_phys_pct"]),
        asc_flat_life=float(ap["asc_flat_life"]),
        weapon_attr_red_pct=float(ap.get("weapon_attr_red_pct", 20.0)),
        defensive_style=str(ap["defensive_style"]),
        formative_years=str(ap["formative_years"]),
        knight_standard=str(ap.get("knight_standard", "none")),
        knight_crusade_mode=str(ap.get("knight_crusade_mode", "boss_dmg")),
        squire_skills=tuple(ap.get("squire_skills") or ()),
        spirit_preset=cand.spirit_preset,
        heralds=eff_heralds,
        wc_supports=wc_init,
        sb_supports=sb_init,
        bb_supports=bb_init,
        ss_supports=ss_init,
        cyc_supports=cyc_init,
        icry_supports=icry_init,
        chase_use_atalui=("Atalui's Bloodletting" in wc_init),
        gear_profile=cand.arch_id,
    )
    return _prune_bp_to_skill_slot_cap(bp_built)


def _generate_diverse_arch_candidates(tier: str, default_sockets: tuple[str, ...]) -> list[MaaArchCandidate]:
    """Generate diverse architectural families questioning EVERY incumbent unique/chassis/sustain decision."""
    t = tier.strip().lower()
    cands: list[MaaArchCandidate] = []
    GS = v4s.MaaGearSpec
    if t == "early":
        specs = [
            (
                "early_cloak_rarehelm_mana",
                "cloak_mana",
                GS(
                    helm_mode="rare_crit",
                    body_mode="cloak_of_flame",
                    amulet_mode="rare_melee_crit",
                    belt_mode="rare_heavy",
                    sword_base="Greatsword",
                    sword_suffixes="infamy_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode="mana",
                ),
                "hob_wb_clarity1",
            ),
            (
                "early_rarebody_rarehelm_mana",
                "rarebody_mana",
                GS(
                    helm_mode="rare_crit",
                    body_mode="rare_armour",
                    amulet_mode="rare_melee_crit",
                    belt_mode="rare_heavy",
                    sword_base="Greatsword",
                    sword_suffixes="infamy_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode="mana",
                ),
                "hob_wb_clarity1",
            ),
            (
                "early_cloak_bloodprice_bm",
                "cloak_bp",
                GS(
                    helm_mode="blood_price",
                    body_mode="cloak_of_flame",
                    amulet_mode="rare_melee_crit",
                    belt_mode="rare_heavy",
                    sword_base="Greatsword",
                    sword_suffixes="infamy_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode="blood_magic",
                ),
                "hob_wb_berserk_prec1",
            ),
            (
                "early_cloak_hinekora_mana",
                "cloak_hinekora",
                GS(
                    helm_mode="rare_crit",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="rare_heavy",
                    sword_base="Greatsword",
                    sword_suffixes="infamy_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode="mana",
                ),
                "hob_wb_clarity1",
            ),
            (
                "early_cloak_ryslatha_mana",
                "cloak_ryslatha",
                GS(
                    helm_mode="rare_crit",
                    body_mode="cloak_of_flame",
                    amulet_mode="rare_melee_crit",
                    belt_mode="ryslatha",
                    sword_base="Greatsword",
                    sword_suffixes="infamy_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode="mana",
                ),
                "hob_wb_clarity1",
            ),
            (
                "early_cloak_passivebm",
                "cloak_pbm",
                GS(
                    helm_mode="rare_crit",
                    body_mode="cloak_of_flame",
                    amulet_mode="rare_melee_crit",
                    belt_mode="rare_heavy",
                    sword_base="Greatsword",
                    sword_suffixes="infamy_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode="passive_bm",
                ),
                "hob_wb_berserk_prec1",
            ),
            (
                "early_rarebody_solar_hoa",
                "rarebody_solar",
                GS(
                    helm_mode="rare_crit",
                    body_mode="rare_armour",
                    amulet_mode="rare_melee_spirit",
                    belt_mode="rare_heavy",
                    sword_base="Greatsword",
                    sword_suffixes="infamy_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode="mana",
                ),
                "hob_hoa_wb_berserk",
            ),
            (
                "early_cloak_bp_ryslatha",
                "cloak_bp_ryslatha",
                GS(
                    helm_mode="blood_price",
                    body_mode="cloak_of_flame",
                    amulet_mode="rare_melee_crit",
                    belt_mode="ryslatha",
                    sword_base="Greatsword",
                    sword_suffixes="infamy_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode="blood_magic",
                ),
                "hob_wb_berserk_prec1",
            ),
            (
                "early_cloak_bp_evdefl_bm",
                "cloak_bp_evdefl",
                GS(
                    helm_mode="blood_price",
                    body_mode="cloak_of_flame",
                    amulet_mode="rare_melee_crit",
                    belt_mode="rare_heavy",
                    boots_mode="evasion_deflect",
                    sword_base="Greatsword",
                    sword_suffixes="infamy_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode="blood_magic",
                ),
                "hob_wb_berserk_prec1",
            ),
            (
                "early_cloak_rarehelm_evdefl_mana",
                "cloak_mana_evdefl",
                GS(
                    helm_mode="rare_crit",
                    body_mode="cloak_of_flame",
                    amulet_mode="rare_melee_crit",
                    belt_mode="rare_heavy",
                    boots_mode="evasion_deflect",
                    sword_base="Greatsword",
                    sword_suffixes="infamy_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode="mana",
                ),
                "hob_wb_clarity1",
            ),
            (
                "early_cloak_bp_hinekora",
                "cloak_bp_hinekora",
                GS(
                    helm_mode="blood_price",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="rare_heavy",
                    sword_base="Greatsword",
                    sword_suffixes="infamy_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode="blood_magic",
                ),
                "hob_wb_berserk_prec1",
            ),
        ]
    elif t == "mid":
        specs = [
            (
                "mid_cloak_bp_hinekora_heavy",
                "cloak_bp_hinekora",
                GS(
                    helm_mode="blood_price",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="rare_heavy",
                    sword_base="Greatsword",
                    sword_suffixes="berserk_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode="blood_magic",
                ),
                "hob_wb_berserk_prec1",
            ),
            (
                "mid_cloak_bp_hinekora_ryslatha",
                "cloak_bp_ryslatha",
                GS(
                    helm_mode="blood_price",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="ryslatha",
                    sword_base="Greatsword",
                    sword_suffixes="berserk_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode="blood_magic",
                ),
                "hob_wb_berserk_prec1",
            ),
            (
                "mid_cloak_bp_solar_heavy",
                "cloak_bp_solar",
                GS(
                    helm_mode="blood_price",
                    body_mode="cloak_of_flame",
                    amulet_mode="rare_melee_spirit",
                    belt_mode="rare_heavy",
                    sword_base="Greatsword",
                    sword_suffixes="infamy_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode="blood_magic",
                ),
                "hob_hoa_wb_berserk_prec1",
            ),
            (
                "mid_cloak_bp_beacon_heavy",
                "cloak_bp_beacon",
                GS(
                    helm_mode="blood_price",
                    body_mode="cloak_of_flame",
                    amulet_mode="beacon_of_azis",
                    belt_mode="rare_heavy",
                    sword_base="Greatsword",
                    sword_suffixes="infamy_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode="blood_magic",
                ),
                "hob_hoa_wb_berserk",
            ),
            (
                "mid_rarebody_bp_hinekora_heavy",
                "rarebody_bp_hinekora",
                GS(
                    helm_mode="blood_price",
                    body_mode="rare_armour",
                    amulet_mode="hinekora",
                    belt_mode="rare_heavy",
                    sword_base="Greatsword",
                    sword_suffixes="berserk_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode="blood_magic",
                ),
                "hob_wb_berserk_prec1",
            ),
            (
                "mid_rarebody_bp_hinekora_ryslatha",
                "rarebody_bp_ryslatha",
                GS(
                    helm_mode="blood_price",
                    body_mode="rare_armour",
                    amulet_mode="hinekora",
                    belt_mode="ryslatha",
                    sword_base="Greatsword",
                    sword_suffixes="berserk_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode="blood_magic",
                ),
                "hob_wb_berserk_prec1",
            ),
            (
                "mid_cloak_rarehelm_hinekora_mana",
                "cloak_rarehelm_mana",
                GS(
                    helm_mode="rare_crit",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="rare_heavy",
                    sword_base="Greatsword",
                    sword_suffixes="berserk_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode="mana",
                ),
                "hob_wb_berserk_clarity1",
            ),
            (
                "mid_cloak_bp_hinekora_soultether",
                "cloak_bp_soultether",
                GS(
                    helm_mode="blood_price",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="soul_tether",
                    sword_base="Greatsword",
                    sword_suffixes="berserk_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode="blood_magic",
                ),
                "hob_wb_berserk_prec1",
            ),
            (
                "mid_rarebody_rarehelm_solar_mana",
                "rarebody_solar_mana",
                GS(
                    helm_mode="rare_crit",
                    body_mode="rare_armour",
                    amulet_mode="rare_melee_spirit",
                    belt_mode="rare_heavy",
                    sword_base="Greatsword",
                    sword_suffixes="infamy_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode="mana",
                ),
                "hob_hoa_wb_berserk_prec1",
            ),
            (
                "mid_cloak_bp_hinekora_heavy_farrul_ev",
                "cloak_bp_hinekora_farrul",
                GS(
                    helm_mode="blood_price",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="rare_heavy",
                    sword_base="Greatsword",
                    sword_suffixes="berserk_ruin",
                    weapon_runes="iron_iron",
                    boots_mode="evasion",
                    boots_rune="Farrul's Rune of the Chase",
                    sustain_mode="blood_magic",
                ),
                "hob_wb_vit1",
            ),
            (
                "mid_cloak_rarehelm_hinekora_pbm_heavy_farrul",
                "cloak_rarehelm_pbm_farrul",
                GS(
                    helm_mode="rare_crit",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="rare_heavy",
                    sword_base="Greatsword",
                    sword_suffixes="berserk_ruin",
                    weapon_runes="iron_iron",
                    boots_mode="evasion",
                    boots_rune="Farrul's Rune of the Chase",
                    sustain_mode="passive_bm",
                ),
                "hob_wb_vit1",
            ),
            (
                "mid_cloak_rarehelm_hinekora_pbm_bereks",
                "cloak_rarehelm_pbm_bereks",
                GS(
                    helm_mode="rare_crit",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="rare_heavy",
                    ring2_mode="bereks_grip",
                    sword_base="Greatsword",
                    sword_suffixes="berserk_ruin",
                    weapon_runes="iron_iron",
                    boots_mode="evasion",
                    boots_rune="Farrul's Rune of the Chase",
                    sustain_mode="passive_bm",
                ),
                "hob_wb_vit1",
            ),
        ]
    elif t == "late":
        specs = [
            (
                "late_cloak_bp_hinekora_heavy",
                "cloak_bp_hinekora",
                GS(
                    helm_mode="blood_price",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="rare_heavy",
                    sword_base="Greatsword",
                    sword_suffixes="berserk_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode="blood_magic",
                ),
                "hob_wb_berserk_prec1",
            ),
            (
                "late_cloak_bp_hinekora_ryslatha",
                "cloak_bp_ryslatha",
                GS(
                    helm_mode="blood_price",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="ryslatha",
                    sword_base="Greatsword",
                    sword_suffixes="berserk_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode="blood_magic",
                ),
                "hob_wb_berserk_prec1",
            ),
            (
                "late_cloak_bp_solar_ryslatha",
                "cloak_bp_solar",
                GS(
                    helm_mode="blood_price",
                    body_mode="cloak_of_flame",
                    amulet_mode="rare_melee_spirit",
                    belt_mode="ryslatha",
                    sword_base="Greatsword",
                    sword_suffixes="infamy_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode="blood_magic",
                ),
                "hob_hoa_wb_berserk_prec1",
            ),
            (
                "late_cloak_bp_beacon_ryslatha",
                "cloak_bp_beacon",
                GS(
                    helm_mode="blood_price",
                    body_mode="cloak_of_flame",
                    amulet_mode="beacon_of_azis",
                    belt_mode="ryslatha",
                    sword_base="Greatsword",
                    sword_suffixes="infamy_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode="blood_magic",
                ),
                "hob_hoa_wb_berserk",
            ),
            (
                "late_rarebody_bp_hinekora_ryslatha",
                "rarebody_bp_ryslatha",
                GS(
                    helm_mode="blood_price",
                    body_mode="rare_armour",
                    amulet_mode="hinekora",
                    belt_mode="ryslatha",
                    sword_base="Greatsword",
                    sword_suffixes="berserk_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode="blood_magic",
                ),
                "hob_wb_berserk_prec1",
            ),
            (
                "late_rarebody_bp_hinekora_heavy",
                "rarebody_bp_hinekora",
                GS(
                    helm_mode="blood_price",
                    body_mode="rare_armour",
                    amulet_mode="hinekora",
                    belt_mode="rare_heavy",
                    sword_base="Greatsword",
                    sword_suffixes="berserk_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode="blood_magic",
                ),
                "hob_wb_berserk_prec1",
            ),
            (
                "late_cloak_rarehelm_hinekora_pbm",
                "cloak_rarehelm_pbm",
                GS(
                    helm_mode="rare_crit",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="ryslatha",
                    sword_base="Greatsword",
                    sword_suffixes="berserk_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode="passive_bm",
                ),
                "hob_wb_berserk_prec1",
            ),
            (
                "late_rarebody_rarehelm_hinekora_pbm",
                "rarebody_rarehelm_pbm",
                GS(
                    helm_mode="rare_crit",
                    body_mode="rare_armour",
                    amulet_mode="hinekora",
                    belt_mode="ryslatha",
                    sword_base="Greatsword",
                    sword_suffixes="berserk_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode="passive_bm",
                ),
                "hob_wb_berserk_prec1",
            ),
            (
                "late_cloak_rarehelm_hinekora_mana",
                "cloak_rarehelm_mana",
                GS(
                    helm_mode="rare_crit",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="ryslatha",
                    sword_base="Greatsword",
                    sword_suffixes="berserk_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode="mana",
                ),
                "hob_wb_berserk_clarity1",
            ),
            (
                "late_cloak_bp_hinekora_soultether",
                "cloak_bp_soultether",
                GS(
                    helm_mode="blood_price",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="soul_tether",
                    sword_base="Greatsword",
                    sword_suffixes="berserk_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode="blood_magic",
                ),
                "hob_wb_berserk_prec1",
            ),
            (
                "late_cloak_bp_hinekora_heavy_evboots",
                "cloak_bp_hinekora_evboots",
                GS(
                    helm_mode="blood_price",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="rare_heavy",
                    sword_base="Greatsword",
                    sword_suffixes="berserk_ruin",
                    weapon_runes="iron_iron",
                    boots_mode="evasion",
                    boots_rune="Perfect Body Rune",
                    sustain_mode="blood_magic",
                ),
                "hob_wb_berserk_prec1",
            ),
            (
                "late_cloak_bp_hinekora_heavy_evdefl",
                "cloak_bp_hinekora_evdefl",
                GS(
                    helm_mode="blood_price",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="rare_heavy",
                    sword_base="Greatsword",
                    sword_suffixes="berserk_ruin",
                    weapon_runes="iron_iron",
                    boots_mode="evasion_deflect",
                    boots_rune="Perfect Body Rune",
                    sustain_mode="blood_magic",
                ),
                "hob_wb_berserk_prec1",
            ),
            (
                "late_cloak_bp_hinekora_ryslatha_evboots",
                "cloak_bp_ryslatha_evboots",
                GS(
                    helm_mode="blood_price",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="ryslatha",
                    sword_base="Greatsword",
                    sword_suffixes="berserk_ruin",
                    weapon_runes="iron_iron",
                    boots_mode="evasion",
                    boots_rune="Perfect Body Rune",
                    sustain_mode="blood_magic",
                ),
                "hob_wb_berserk_prec1",
            ),
            (
                "late_cloak_bp_hinekora_heavy_atziri",
                "cloak_bp_hinekora_atziri",
                GS(
                    helm_mode="blood_price",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="rare_heavy",
                    sword_base="Greatsword",
                    sword_suffixes="berserk_ruin",
                    weapon_runes="iron_iron",
                    boots_mode="atziris_step",
                    sustain_mode="blood_magic",
                ),
                "hob_wb_berserk_prec1",
            ),
            (
                "late_cloak_bp_hinekora_heavy_vit2_evboots",
                "cloak_bp_hinekora_vit2_ev",
                GS(
                    helm_mode="blood_price",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="rare_heavy",
                    sword_base="Greatsword",
                    sword_suffixes="berserk_ruin",
                    weapon_runes="iron_iron",
                    boots_mode="evasion",
                    boots_rune="Perfect Body Rune",
                    sustain_mode="blood_magic",
                ),
                "hob_wb_berserk_vit2",
            ),
            (
                "late_cloak_bp_hinekora_heavy_farrul_ev",
                "cloak_bp_hinekora_farrul_ev",
                GS(
                    helm_mode="blood_price",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="rare_heavy",
                    sword_base="Greatsword",
                    sword_suffixes="berserk_ruin",
                    weapon_runes="iron_iron",
                    boots_mode="evasion",
                    boots_rune="Farrul's Rune of the Chase",
                    sustain_mode="blood_magic",
                ),
                "hob_berserk_vit2",
            ),
            (
                "late_cloak_rarehelm_hinekora_pbm_heavy_farrul_ev",
                "cloak_rarehelm_pbm_farrul_ev",
                GS(
                    helm_mode="rare_crit",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="rare_heavy",
                    sword_base="Greatsword",
                    sword_suffixes="berserk_ruin",
                    weapon_runes="iron_iron",
                    boots_mode="evasion",
                    boots_rune="Farrul's Rune of the Chase",
                    sustain_mode="passive_bm",
                ),
                "hob_berserk_vit2",
            ),
            (
                "late_cloak_rarehelm_hinekora_pbm_heavy_bereks_ev",
                "cloak_rarehelm_pbm_bereks_ev",
                GS(
                    helm_mode="rare_crit",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="rare_heavy",
                    ring2_mode="bereks_grip",
                    sword_base="Greatsword",
                    sword_suffixes="berserk_ruin",
                    weapon_runes="iron_iron",
                    boots_mode="evasion",
                    boots_rune="Farrul's Rune of the Chase",
                    sustain_mode="passive_bm",
                ),
                "hob_berserk_vit2",
            ),
            (
                "late_cloak_rarehelm_hinekora_pbm_heavy_bereks_evdefl",
                "cloak_rarehelm_pbm_bereks_evdefl",
                GS(
                    helm_mode="rare_crit",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="rare_heavy",
                    ring2_mode="bereks_grip",
                    sword_base="Greatsword",
                    sword_suffixes="berserk_ruin",
                    weapon_runes="iron_iron",
                    boots_mode="evasion_deflect",
                    boots_rune="Farrul's Rune of the Chase",
                    sustain_mode="passive_bm",
                ),
                "hob_berserk_vit2",
            ),
            (
                "late_cloak_rarehelm_hinekora_pbm_ryslatha_bereks_ev",
                "cloak_rarehelm_pbm_rys_bereks",
                GS(
                    helm_mode="rare_crit",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="ryslatha",
                    ring2_mode="bereks_grip",
                    sword_base="Greatsword",
                    sword_suffixes="berserk_ruin",
                    weapon_runes="iron_iron",
                    boots_mode="evasion",
                    boots_rune="Farrul's Rune of the Chase",
                    sustain_mode="passive_bm",
                ),
                "hob_berserk_vit2",
            ),
            (
                "late_cloak_bp_hinekora_heavy_bereks_ev",
                "cloak_bp_heavy_bereks_ev",
                GS(
                    helm_mode="blood_price",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="rare_heavy",
                    ring2_mode="bereks_grip",
                    sword_base="Greatsword",
                    sword_suffixes="berserk_ruin",
                    weapon_runes="iron_iron",
                    boots_mode="evasion",
                    boots_rune="Farrul's Rune of the Chase",
                    sustain_mode="blood_magic",
                ),
                "hob_berserk_vit2",
            ),
            (
                "late_cloak_bp_hinekora_heavy_bereks_evdefl",
                "cloak_bp_heavy_bereks_evdefl",
                GS(
                    helm_mode="blood_price",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="rare_heavy",
                    ring2_mode="bereks_grip",
                    sword_base="Greatsword",
                    sword_suffixes="berserk_ruin",
                    weapon_runes="iron_iron",
                    boots_mode="evasion_deflect",
                    boots_rune="Farrul's Rune of the Chase",
                    sustain_mode="blood_magic",
                ),
                "hob_berserk_vit2",
            ),
            (
                "late_cloak_bp_hinekora_heavy_bereks_ar",
                "cloak_bp_heavy_bereks_ar",
                GS(
                    helm_mode="blood_price",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="rare_heavy",
                    ring2_mode="bereks_grip",
                    sword_base="Greatsword",
                    sword_suffixes="berserk_ruin",
                    weapon_runes="iron_iron",
                    boots_mode="armour",
                    boots_rune="Farrul's Rune of the Chase",
                    sustain_mode="blood_magic",
                ),
                "hob_berserk_vit2",
            ),
        ]
    else:  # chase
        specs = [
            (
                "chase_cloak_bp_hinekora_mb_sr",
                "cloak_bp_mb_sr",
                GS(
                    helm_mode="blood_price",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="mageblood_speed_res",
                    sword_base="Greatsword",
                    sword_suffixes="ruin_ferocity",
                    weapon_runes="jiquani_iron",
                    sustain_mode="blood_magic",
                ),
                "hob_wb_berserk_prec1",
            ),
            (
                "chase_cloak_bp_hinekora_mb_cr",
                "cloak_bp_mb_cr",
                GS(
                    helm_mode="blood_price",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="mageblood_crit_res",
                    sword_base="Greatsword",
                    sword_suffixes="ruin_ferocity",
                    weapon_runes="jiquani_iron",
                    sustain_mode="blood_magic",
                ),
                "hob_wb_berserk_prec1",
            ),
            (
                "chase_cloak_bp_hinekora_mb_cs",
                "cloak_bp_mb_cs",
                GS(
                    helm_mode="blood_price",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="mageblood_crit_speed",
                    sword_base="Greatsword",
                    sword_suffixes="ruin_ferocity",
                    weapon_runes="jiquani_iron",
                    sustain_mode="blood_magic",
                ),
                "hob_wb_berserk_prec1",
            ),
            (
                "chase_cloak_bp_hinekora_mb_ms",
                "cloak_bp_mb_ms",
                GS(
                    helm_mode="blood_price",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="mageblood_maxres_speed",
                    sword_base="Greatsword",
                    sword_suffixes="ruin_ferocity",
                    weapon_runes="jiquani_iron",
                    sustain_mode="blood_magic",
                ),
                "hob_wb_berserk_prec1",
            ),
            (
                "chase_cloak_bp_hinekora_ryslatha",
                "cloak_bp_ryslatha",
                GS(
                    helm_mode="blood_price",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="ryslatha",
                    sword_base="Greatsword",
                    sword_suffixes="berserk_ruin",
                    weapon_runes="jiquani_iron",
                    sustain_mode="blood_magic",
                ),
                "hob_wb_berserk_prec1",
            ),
            (
                "chase_cloak_bp_solar_mb_sr",
                "cloak_bp_solar_mb",
                GS(
                    helm_mode="blood_price",
                    body_mode="cloak_of_flame",
                    amulet_mode="rare_melee_spirit",
                    belt_mode="mageblood_speed_res",
                    sword_base="Greatsword",
                    sword_suffixes="infamy_ruin",
                    weapon_runes="jiquani_iron",
                    sustain_mode="blood_magic",
                ),
                "hob_hoa_wb_berserk_prec1",
            ),
            (
                "chase_cloak_bp_beacon_mb_cs",
                "cloak_bp_beacon_mb",
                GS(
                    helm_mode="blood_price",
                    body_mode="cloak_of_flame",
                    amulet_mode="beacon_of_azis",
                    belt_mode="mageblood_crit_speed",
                    sword_base="Greatsword",
                    sword_suffixes="infamy_ruin",
                    weapon_runes="jiquani_iron",
                    sustain_mode="blood_magic",
                ),
                "hob_hoa_wb_berserk",
            ),
            (
                "chase_rarebody_bp_hinekora_mb_sr",
                "rarebody_bp_mb",
                GS(
                    helm_mode="blood_price",
                    body_mode="rare_armour",
                    amulet_mode="hinekora",
                    belt_mode="mageblood_speed_res",
                    sword_base="Greatsword",
                    sword_suffixes="ruin_ferocity",
                    weapon_runes="jiquani_iron",
                    sustain_mode="blood_magic",
                ),
                "hob_wb_berserk_prec1",
            ),
            (
                "chase_rarebody_bp_hinekora_ryslatha",
                "rarebody_bp_ryslatha",
                GS(
                    helm_mode="blood_price",
                    body_mode="rare_armour",
                    amulet_mode="hinekora",
                    belt_mode="ryslatha",
                    sword_base="Greatsword",
                    sword_suffixes="berserk_ruin",
                    weapon_runes="jiquani_iron",
                    sustain_mode="blood_magic",
                ),
                "hob_wb_berserk_prec1",
            ),
            (
                "chase_cloak_rarehelm_hinekora_mb_pbm",
                "cloak_rarehelm_pbm",
                GS(
                    helm_mode="rare_crit",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="mageblood_speed_res",
                    sword_base="Greatsword",
                    sword_suffixes="ruin_ferocity",
                    weapon_runes="jiquani_iron",
                    sustain_mode="passive_bm",
                ),
                "hob_wb_berserk_prec1",
            ),
            (
                "chase_rarebody_rarehelm_hinekora_mb_pbm",
                "rarebody_rarehelm_pbm",
                GS(
                    helm_mode="rare_crit",
                    body_mode="rare_armour",
                    amulet_mode="hinekora",
                    belt_mode="mageblood_speed_res",
                    sword_base="Greatsword",
                    sword_suffixes="ruin_ferocity",
                    weapon_runes="jiquani_iron",
                    sustain_mode="passive_bm",
                ),
                "hob_wb_berserk_prec1",
            ),
            (
                "chase_cloak_rarehelm_hinekora_mb_mana",
                "cloak_rarehelm_mana",
                GS(
                    helm_mode="rare_crit",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="mageblood_speed_res",
                    sword_base="Greatsword",
                    sword_suffixes="ruin_ferocity",
                    weapon_runes="jiquani_iron",
                    sustain_mode="mana",
                ),
                "hob_wb_berserk_clarity1",
            ),
            (
                "chase_cloak_bp_hinekora_mb_cj_evdefl_gb",
                "cloak_bp_mb_cj_evdefl_gb",
                GS(
                    helm_mode="blood_price",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="mageblood_crit_jade_res",
                    sword_base="Greatsword",
                    sword_suffixes="ruin_ferocity",
                    weapon_runes="jiquani_iron",
                    gloves_rune="Perfect Body Rune",
                    boots_mode="evasion_deflect",
                    boots_rune="Perfect Body Rune",
                    sustain_mode="blood_magic",
                ),
                "hob_wb_berserk_prec1",
            ),
            (
                "chase_cloak_bp_hinekora_mb_cj_evdefl_sirrius",
                "cloak_bp_mb_cj_evdefl_sir",
                GS(
                    helm_mode="blood_price",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="mageblood_crit_jade_res",
                    sword_base="Greatsword",
                    sword_suffixes="ruin_ferocity",
                    weapon_runes="jiquani_iron",
                    gloves_rune="Idol of Sirrius",
                    boots_mode="evasion_deflect",
                    boots_rune="Perfect Body Rune",
                    sustain_mode="blood_magic",
                ),
                "hob_wb_berserk_prec1",
            ),
            (
                "chase_cloak_bp_hinekora_mb_cj_arboots_br",
                "cloak_bp_mb_cj_arboots",
                GS(
                    helm_mode="blood_price",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="mageblood_crit_jade_res",
                    sword_base="Greatsword",
                    sword_suffixes="ruin_ferocity",
                    weapon_runes="jiquani_iron",
                    gloves_rune="Idol of Sirrius",
                    boots_mode="armour",
                    boots_rune="Perfect Body Rune",
                    sustain_mode="blood_magic",
                ),
                "hob_wb_berserk_prec1",
            ),
            (
                "chase_cloak_bp_hinekora_mb_cj_atziri",
                "cloak_bp_mb_cj_atziri",
                GS(
                    helm_mode="blood_price",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="mageblood_crit_jade_res",
                    sword_base="Greatsword",
                    sword_suffixes="ruin_ferocity",
                    weapon_runes="jiquani_iron",
                    gloves_rune="Perfect Body Rune",
                    boots_mode="atziris_step",
                    sustain_mode="blood_magic",
                ),
                "hob_wb_berserk_prec1",
            ),
            (
                "chase_cloak_bp_hinekora_mb_sj_evdefl_gb",
                "cloak_bp_mb_sj_evdefl",
                GS(
                    helm_mode="blood_price",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="mageblood_speed_jade_res",
                    sword_base="Greatsword",
                    sword_suffixes="ruin_ferocity",
                    weapon_runes="jiquani_iron",
                    gloves_rune="Perfect Body Rune",
                    boots_mode="evasion_deflect",
                    boots_rune="Perfect Body Rune",
                    sustain_mode="blood_magic",
                ),
                "hob_wb_berserk_prec1",
            ),
            (
                "chase_cloak_bp_hinekora_mb_jstib_crit_res",
                "cloak_bp_mb_jstib_crit",
                GS(
                    helm_mode="blood_price",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="mageblood_jade_stib_crit_res",
                    sword_base="Greatsword",
                    sword_suffixes="ruin_ferocity",
                    weapon_runes="jiquani_iron",
                    gloves_rune="Perfect Body Rune",
                    boots_mode="armour",
                    boots_rune="Perfect Body Rune",
                    sustain_mode="blood_magic",
                ),
                "hob_wb_berserk_prec1",
            ),
            (
                "chase_cloak_bp_hinekora_mb_jstib_speed_res",
                "cloak_bp_mb_jstib_speed",
                GS(
                    helm_mode="blood_price",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="mageblood_jade_stib_speed_res",
                    sword_base="Greatsword",
                    sword_suffixes="ruin_ferocity",
                    weapon_runes="jiquani_iron",
                    gloves_rune="Perfect Body Rune",
                    boots_mode="armour",
                    boots_rune="Perfect Body Rune",
                    sustain_mode="blood_magic",
                ),
                "hob_wb_berserk_prec1",
            ),
            (
                "chase_cloak_bp_hinekora_mb_cgran_res",
                "cloak_bp_mb_cgran_res",
                GS(
                    helm_mode="blood_price",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="mageblood_crit_granite_res",
                    sword_base="Greatsword",
                    sword_suffixes="ruin_ferocity",
                    weapon_runes="jiquani_iron",
                    gloves_rune="Idol of Sirrius",
                    boots_mode="evasion_deflect",
                    boots_rune="Perfect Body Rune",
                    sustain_mode="blood_magic",
                ),
                "hob_wb_berserk_prec1",
            ),
            (
                "chase_cloak_bp_hinekora_mb_cruby_evdefl",
                "cloak_bp_mb_cruby_evdefl",
                GS(
                    helm_mode="blood_price",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="mageblood_crit_ruby_res",
                    sword_base="Greatsword",
                    sword_suffixes="ruin_ferocity",
                    weapon_runes="jiquani_iron",
                    gloves_rune="Idol of Sirrius",
                    boots_mode="evasion_deflect",
                    boots_rune="Perfect Body Rune",
                    sustain_mode="blood_magic",
                ),
                "hob_wb_berserk_prec1",
            ),
            (
                "chase_cloak_bp_hinekora_mb_gbas_speed",
                "cloak_bp_mb_gbas_speed",
                GS(
                    helm_mode="blood_price",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="mageblood_granite_basalt_speed_res",
                    sword_base="Greatsword",
                    sword_suffixes="ruin_ferocity",
                    weapon_runes="jiquani_iron",
                    gloves_rune="Perfect Body Rune",
                    boots_mode="armour",
                    boots_rune="Perfect Body Rune",
                    sustain_mode="blood_magic",
                ),
                "hob_wb_berserk_prec1",
            ),
            (
                "chase_cloak_bp_hinekora_soultether_evdefl",
                "cloak_bp_soultether_ev",
                GS(
                    helm_mode="blood_price",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="soul_tether",
                    sword_base="Greatsword",
                    sword_suffixes="ruin_ferocity",
                    weapon_runes="jiquani_iron",
                    boots_mode="evasion_deflect",
                    boots_rune="Perfect Body Rune",
                    sustain_mode="blood_magic",
                ),
                "hob_wb_berserk_prec1",
            ),
            (
                "chase_cloak_bp_hinekora_mb_cj_evdefl_bereks",
                "cloak_bp_mb_cj_evdefl_bereks",
                GS(
                    helm_mode="blood_price",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="mageblood_crit_jade_res",
                    ring2_mode="bereks_grip",
                    sword_base="Greatsword",
                    sword_suffixes="ruin_ferocity",
                    weapon_runes="jiquani_iron",
                    gloves_rune="Perfect Body Rune",
                    boots_mode="evasion_deflect",
                    boots_rune="Perfect Body Rune",
                    sustain_mode="blood_magic",
                ),
                "hob_berserk_vit2",
            ),
            (
                "chase_cloak_bp_hinekora_mb_cj_evdefl_farrul_bereks",
                "cloak_bp_mb_cj_farrul_bereks",
                GS(
                    helm_mode="blood_price",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="mageblood_crit_jade_res",
                    ring2_mode="bereks_grip",
                    sword_base="Greatsword",
                    sword_suffixes="ruin_ferocity",
                    weapon_runes="jiquani_iron",
                    gloves_rune="Idol of Sirrius",
                    boots_mode="evasion_deflect",
                    boots_rune="Farrul's Rune of the Chase",
                    sustain_mode="blood_magic",
                ),
                "hob_berserk_vit2",
            ),
            (
                "chase_cloak_bp_hinekora_mb_sj_evdefl_bereks",
                "cloak_bp_mb_sj_evdefl_bereks",
                GS(
                    helm_mode="blood_price",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="mageblood_speed_jade_res",
                    ring2_mode="bereks_grip",
                    sword_base="Greatsword",
                    sword_suffixes="ruin_ferocity",
                    weapon_runes="jiquani_iron",
                    gloves_rune="Perfect Body Rune",
                    boots_mode="evasion_deflect",
                    boots_rune="Perfect Body Rune",
                    sustain_mode="blood_magic",
                ),
                "hob_berserk_vit2",
            ),
            (
                "chase_cloak_bp_hinekora_mb_sr_evdefl_bereks",
                "cloak_bp_mb_sr_evdefl_bereks",
                GS(
                    helm_mode="blood_price",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="mageblood_speed_res",
                    ring2_mode="bereks_grip",
                    sword_base="Greatsword",
                    sword_suffixes="ruin_ferocity",
                    weapon_runes="jiquani_iron",
                    gloves_rune="Perfect Body Rune",
                    boots_mode="evasion_deflect",
                    boots_rune="Perfect Body Rune",
                    sustain_mode="blood_magic",
                ),
                "hob_berserk_vit2",
            ),
            (
                "chase_cloak_rarehelm_hinekora_mb_cj_evdefl_bereks_pbm",
                "cloak_rarehelm_mb_cj_bereks_pbm",
                GS(
                    helm_mode="rare_crit",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="mageblood_crit_jade_res",
                    ring2_mode="bereks_grip",
                    sword_base="Greatsword",
                    sword_suffixes="ruin_ferocity",
                    weapon_runes="jiquani_iron",
                    gloves_rune="Idol of Sirrius",
                    boots_mode="evasion_deflect",
                    boots_rune="Farrul's Rune of the Chase",
                    sustain_mode="passive_bm",
                ),
                "hob_berserk_vit2",
            ),
            (
                "chase_cloak_rarehelm_hinekora_mb_cj_evdefl_body_bereks_pbm",
                "cloak_rarehelm_mb_cj_body_bereks_pbm",
                GS(
                    helm_mode="rare_crit",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="mageblood_crit_jade_res",
                    ring2_mode="bereks_grip",
                    sword_base="Greatsword",
                    sword_suffixes="ruin_ferocity",
                    weapon_runes="jiquani_iron",
                    gloves_rune="Perfect Body Rune",
                    boots_mode="evasion_deflect",
                    boots_rune="Perfect Body Rune",
                    sustain_mode="passive_bm",
                ),
                "hob_berserk_vit2",
            ),
            (
                "chase_cloak_rarehelm_hinekora_mb_sr_evdefl_bereks_pbm",
                "cloak_rarehelm_mb_sr_bereks_pbm",
                GS(
                    helm_mode="rare_crit",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="mageblood_speed_res",
                    ring2_mode="bereks_grip",
                    sword_base="Greatsword",
                    sword_suffixes="ruin_ferocity",
                    weapon_runes="jiquani_iron",
                    gloves_rune="Idol of Sirrius",
                    boots_mode="evasion_deflect",
                    boots_rune="Farrul's Rune of the Chase",
                    sustain_mode="passive_bm",
                ),
                "hob_berserk_vit2",
            ),
        ]
    if t == "late":
        specs.extend(
            (
                arch_id + "_fast",
                fam + "_fast",
                dataclasses.replace(gs, belt_mode="rare_heavy_armour_str", sword_suffixes="infamy_ruin"),
                preset,
            )
            for arch_id, fam, gs, preset in tuple(specs)
            if arch_id == "late_cloak_rarehelm_hinekora_pbm_heavy_bereks_ev"
        )
    elif t == "chase":
        # The Lightning suffix keeps the glove Life rune on the faster Berek's Grip kit.
        specs.extend(
            (
                arch_id + "_fast" + suffix,
                fam + "_fast" + suffix,
                dataclasses.replace(
                    gs,
                    helm_mode="rare_crit_lightning",
                    sword_suffixes="infamy_ruin",
                    weapon_runes="fenumus_iron",
                    boots_rune=rune,
                ),
                preset,
            )
            for arch_id, fam, gs, preset in tuple(specs)
            if arch_id == "chase_cloak_rarehelm_hinekora_mb_cj_evdefl_body_bereks_pbm"
            for suffix, rune in (("", gs.boots_rune), ("_speed", "Farrul's Rune of the Chase"))
        )
    for arch_id, fam, gspec, sp_pre in specs:
        if (
            t in ("late", "chase")
            and sp_pre == "hob_wb_berserk_prec1"
            and gspec.sustain_mode in ("blood_magic", "passive_bm")
        ):
            sp_pre = "hob_berserk_vit2"
        # Enable Lavianga's Spirits on Mana candidates in Mid/Late/Chase (1.7 Div fits tier subtotal cap)
        if gspec.sustain_mode == "mana" and t in ("mid", "late", "chase") and not gspec.use_laviangas:
            gspec = dataclasses.replace(gspec, use_laviangas=True)
        cands.append(
            MaaArchCandidate(
                arch_id=arch_id,
                family_key=fam,
                gear_spec=gspec,
                asc_preset="malice_pinpoint_karui_bs",
                karui_lesson="kaom",
                spirit_preset=sp_pre,
                socket_plan=default_sockets,
            )
        )
        # Also screen Conviction (Lucky Phys) on Ryslatha / Greatsword / RareBody families so it isn't pruned!
        if fam in ("cloak_bp_ryslatha", "cloak_bp_mb_sr", "cloak_mana", "cloak_bp_hinekora"):
            cands.append(
                MaaArchCandidate(
                    arch_id=f"{arch_id}__conviction",
                    family_key=f"{fam}_conviction",
                    gear_spec=gspec,
                    asc_preset="conviction_pinpoint_karui_bs",
                    karui_lesson="kaom",
                    spirit_preset=sp_pre,
                    socket_plan=default_sockets,
                )
            )
    # Open-ascendancy & Giant's Blood (`32349`) Dual 2H Sword / 2H+Shield / Unique 2H / Knight candidates
    if t in ("late", "chase"):
        _gb_belt = "mageblood_crit_res" if t == "chase" else "rare_heavy"
        _gb_sustain = "passive_bm"
        _gb_sp = "wb_berserk_vit2"
        _gb_entries: list[tuple[str, str, v4s.MaaGearSpec, str, str]] = [
            (
                f"{t}_gb_dw2h_greatsword",
                "gb_dw2h_gs",
                GS(
                    helm_mode="rare_crit",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode=_gb_belt,
                    sword_base="Greatsword",
                    sword_suffixes="infamy_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode=_gb_sustain,
                    giants_blood=True,
                    offhand_mode="same_2h",
                ),
                "malice_pinpoint_karui_bs",
                _gb_sp,
            ),
            (
                f"{t}_gb_dw2h_flamberge_vaal",
                "gb_dw2h_flam_vaal",
                GS(
                    helm_mode="rare_crit",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode=_gb_belt,
                    sword_base="Flamberge",
                    sword_suffixes="infamy_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode=_gb_sustain,
                    giants_blood=True,
                    offhand_mode="same_2h",
                ),
                "malice_pinpoint_vaal_bs",
                _gb_sp,
            ),
            (
                f"{t}_gb_dw2h_sable_edge",
                "gb_dw2h_sable",
                GS(
                    helm_mode="rare_crit",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode=_gb_belt,
                    sword_base="Sable Edge",
                    sword_suffixes="infamy_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode=_gb_sustain,
                    giants_blood=True,
                    offhand_mode="rare_2h",
                ),
                "malice_pinpoint_karui_bs",
                _gb_sp,
            ),
            (
                f"{t}_gb_dw2h_agnar_mana_lav",
                "gb_dw2h_agnar",
                GS(
                    helm_mode="rare_crit",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode=_gb_belt,
                    sword_base="Agnar",
                    sword_suffixes="infamy_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode="mana",
                    use_laviangas=True,
                    giants_blood=True,
                    offhand_mode="same_2h",
                ),
                "malice_pinpoint_karui_bs",
                "hoi_wb_berserk_prec1",
            ),
            (
                f"{t}_gb_dw2h_oro_vaal",
                "gb_dw2h_oro",
                GS(
                    helm_mode="rare_crit",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode=_gb_belt,
                    sword_base="Oro's Sacrifice",
                    sword_suffixes="infamy_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode="mana",
                    use_laviangas=True,
                    giants_blood=True,
                    offhand_mode="same_2h",
                ),
                "malice_pinpoint_vaal_bs",
                "wb_berserk_prec1",
            ),
            (
                f"{t}_gb_2h_shield_redblade_knight",
                "gb_2h_redblade_knight",
                GS(
                    helm_mode="rare_crit",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode=_gb_belt,
                    sword_base="Greatsword",
                    sword_suffixes="infamy_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode=_gb_sustain,
                    giants_blood=True,
                    offhand_mode="redblade_banner",
                ),
                "knight_banner_chariot_crusade_bastion_kalguuran",
                "db_wb_berserk",
            ),
            (
                f"{t}_knight_2h_greatsword_kalguuran",
                "knight_2h_kalguuran",
                GS(
                    helm_mode="rare_crit",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode=_gb_belt,
                    sword_base="Greatsword",
                    sword_suffixes="infamy_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode=_gb_sustain,
                ),
                "knight_banner_chariot_crusade_squire_kalguuran",
                _gb_sp,
            ),
            (
                f"{t}_knight_2h_greatsword_ezomyte",
                "knight_2h_ezomyte",
                GS(
                    helm_mode="rare_crit",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode=_gb_belt,
                    sword_base="Greatsword",
                    sword_suffixes="infamy_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode=_gb_sustain,
                ),
                "knight_banner_chariot_crusade_squire_ezomyte",
                _gb_sp,
            ),
            (
                f"{t}_knight_gb_dw2h_greatsword_ezomyte",
                "knight_gb_dw2h_ezomyte",
                GS(
                    helm_mode="rare_crit",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode=_gb_belt,
                    sword_base="Greatsword",
                    sword_suffixes="infamy_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode=_gb_sustain,
                    giants_blood=True,
                    offhand_mode="same_2h",
                ),
                "knight_banner_chariot_crusade_squire_ezomyte",
                _gb_sp,
            ),
            # Gear-parity Knight & Giant's Blood templates matching winning MAA chase/late gear options
            (
                f"{t}_knight_2h_greatsword_ezomyte_smark_bereks",
                "knight_2h_ez_smark_bereks",
                GS(
                    helm_mode="rare_crit_lightning" if t == "late" else "rare_crit",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="mageblood_crit_jade_res" if t == "chase" else "rare_heavy",
                    ring2_mode="bereks_grip",
                    boots_mode="evasion_deflect",
                    boots_rune="Farrul's Rune of the Chase",
                    sword_base="Greatsword",
                    sword_suffixes="infamy_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode=_gb_sustain,
                ),
                "knight_banner_chariot_crusade_squire_smark_ezomyte",
                "hob_berserk_vit2",
            ),
            (
                f"{t}_knight_2h_greatsword_kalguuran_smark_bereks_hot",
                "knight_2h_ka_smark_bereks_hot",
                GS(
                    helm_mode="rare_crit_lightning",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="mageblood_crit_jade_res" if t == "chase" else "rare_heavy",
                    ring2_mode="bereks_grip",
                    boots_mode="evasion_deflect",
                    boots_rune="Farrul's Rune of the Chase",
                    sword_base="Greatsword",
                    sword_suffixes="infamy_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode=_gb_sustain,
                ),
                "knight_banner_chariot_crusade_squire_smark_kalguuran",
                "hot_berserk_vit2",
            ),
            (
                f"{t}_knight_honourbound_oathsworn_bereks",
                "knight_hb_os_bereks",
                GS(
                    helm_mode="rare_crit_lightning" if t == "late" else "rare_crit",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="mageblood_crit_jade_res" if t == "chase" else "rare_heavy",
                    ring2_mode="bereks_grip",
                    boots_mode="evasion_deflect",
                    boots_rune="Farrul's Rune of the Chase",
                    sword_base="Greatsword",
                    sword_suffixes="infamy_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode=_gb_sustain,
                ),
                "knight_honourbound_oathsworn_chariot_squire_smark",
                "dfb_wb_berserk",
            ),
            (
                f"{t}_gb_dw2h_greatsword_bereks_parity",
                "gb_dw2h_gs_bereks",
                GS(
                    helm_mode="rare_crit_lightning" if t == "late" else "rare_crit",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="mageblood_crit_jade_res" if t == "chase" else "rare_heavy",
                    ring2_mode="bereks_grip",
                    boots_mode="evasion_deflect",
                    boots_rune="Farrul's Rune of the Chase",
                    sword_base="Greatsword",
                    sword_suffixes="infamy_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode=_gb_sustain,
                    giants_blood=True,
                    offhand_mode="same_2h",
                ),
                "malice_pinpoint_karui_bs",
                "hob_berserk_vit2",
            ),
            (
                f"{t}_knight_gb_dw2h_ezomyte_smark_bereks",
                "knight_gb_dw2h_ez_smark_bereks",
                GS(
                    helm_mode="rare_crit_lightning" if t == "late" else "rare_crit",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="mageblood_crit_jade_res" if t == "chase" else "rare_heavy",
                    ring2_mode="bereks_grip",
                    boots_mode="evasion_deflect",
                    boots_rune="Farrul's Rune of the Chase",
                    sword_base="Greatsword",
                    sword_suffixes="infamy_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode=_gb_sustain,
                    giants_blood=True,
                    offhand_mode="same_2h",
                ),
                "knight_banner_chariot_crusade_squire_smark_ezomyte",
                "hot_berserk_vit2",
            ),
            # Life/EHP-compliant Knight & Giant's Blood chassis (Cloak + Armour/STR belt + Body Runes) so all 5 buckets clear floors!
            (
                f"{t}_knight_2h_life_ehp_ezomyte_bereks",
                "knight_2h_life_ehp_ez",
                GS(
                    helm_mode="rare_crit_lightning" if t == "late" else "rare_crit",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="mageblood_crit_jade_res" if t == "chase" else "rare_heavy_armour_str",
                    ring2_mode="bereks_grip",
                    gloves_rune="Greater Body Rune" if t == "late" else "Perfect Body Rune",
                    boots_mode="evasion_deflect",
                    boots_rune="Greater Body Rune" if t == "late" else "Perfect Body Rune",
                    sword_base="Greatsword",
                    sword_suffixes="infamy_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode=_gb_sustain,
                ),
                "knight_banner_chariot_crusade_squire_smark_ezomyte",
                "hob_berserk_vit2",
            ),
            (
                f"{t}_knight_honourbound_life_ehp_bereks",
                "knight_hb_life_ehp",
                GS(
                    helm_mode="rare_crit_lightning" if t == "late" else "rare_crit",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="mageblood_crit_jade_res" if t == "chase" else "rare_heavy_armour_str",
                    ring2_mode="bereks_grip",
                    gloves_rune="Greater Body Rune" if t == "late" else "Perfect Body Rune",
                    boots_mode="evasion_deflect",
                    boots_rune="Greater Body Rune" if t == "late" else "Perfect Body Rune",
                    sword_base="Greatsword",
                    sword_suffixes="infamy_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode=_gb_sustain,
                ),
                "knight_honourbound_oathsworn_chariot_squire_smark",
                "dfb_wb_berserk",
            ),
            (
                f"{t}_maa_gb_life_ehp_dw2h_bereks",
                "maa_gb_life_ehp",
                GS(
                    helm_mode="rare_crit_lightning" if t == "late" else "rare_crit",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="mageblood_crit_jade_res" if t == "chase" else "rare_heavy_armour_str",
                    ring2_mode="bereks_grip",
                    gloves_rune="Greater Body Rune" if t == "late" else "Perfect Body Rune",
                    boots_mode="evasion_deflect",
                    boots_rune="Greater Body Rune" if t == "late" else "Perfect Body Rune",
                    sword_base="Greatsword",
                    sword_suffixes="infamy_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode=_gb_sustain,
                    giants_blood=True,
                    offhand_mode="same_2h",
                ),
                "malice_pinpoint_karui_bs",
                "hob_berserk_vit2",
            ),
            (
                f"{t}_knight_gb_life_ehp_dw2h_ezomyte",
                "knight_gb_life_ehp",
                GS(
                    helm_mode="rare_crit_lightning" if t == "late" else "rare_crit",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="mageblood_crit_jade_res" if t == "chase" else "rare_heavy_armour_str",
                    ring2_mode="bereks_grip",
                    gloves_rune="Greater Body Rune" if t == "late" else "Perfect Body Rune",
                    boots_mode="evasion_deflect",
                    boots_rune="Greater Body Rune" if t == "late" else "Perfect Body Rune",
                    sword_base="Greatsword",
                    sword_suffixes="infamy_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode=_gb_sustain,
                    giants_blood=True,
                    offhand_mode="same_2h",
                ),
                "knight_banner_chariot_crusade_squire_smark_ezomyte",
                "hob_berserk_vit2",
            ),
            (
                f"{t}_knight_2h_maraketh_bereks",
                "knight_2h_maraketh",
                GS(
                    helm_mode="rare_crit_lightning" if t == "late" else "rare_crit",
                    body_mode="cloak_of_flame",
                    amulet_mode="hinekora",
                    belt_mode="mageblood_crit_jade_res" if t == "chase" else "rare_heavy_armour_str",
                    ring2_mode="bereks_grip",
                    gloves_rune="Greater Body Rune" if t == "late" else "Perfect Body Rune",
                    boots_mode="evasion_deflect",
                    boots_rune="Farrul's Rune of the Chase",
                    sword_base="Greatsword",
                    sword_suffixes="infamy_ruin",
                    weapon_runes="iron_iron",
                    sustain_mode=_gb_sustain,
                ),
                "knight_banner_chariot_crusade_squire_smark_maraketh",
                "hob_berserk_vit2",
            ),
        ]
        for _aid, _fam, _gs, _ap, _sp in _gb_entries:
            cands.append(
                MaaArchCandidate(
                    arch_id=_aid,
                    family_key=_fam,
                    gear_spec=_gs,
                    asc_preset=_ap,
                    karui_lesson="kaom",
                    spirit_preset=_sp,
                    socket_plan=default_sockets,
                )
            )
        # Bounded Late/Chase variants exercising optional flashy sword skills (`Shock and Awe`, `Slicing Winds`, `Echoing Strikes`)
        _opt_gs_bereks = GS(
            helm_mode="rare_crit_lightning" if t == "late" else "rare_crit",
            body_mode="cloak_of_flame",
            amulet_mode="hinekora",
            belt_mode="mageblood_crit_jade_res" if t == "chase" else "rare_heavy",
            ring2_mode="bereks_grip",
            boots_mode="evasion_deflect",
            boots_rune="Farrul's Rune of the Chase",
            sword_base="Greatsword",
            sword_suffixes="infamy_ruin",
            weapon_runes="iron_iron",
            sustain_mode=_gb_sustain,
        )
        cands.extend(
            [
                MaaArchCandidate(
                    arch_id=f"{t}_maa_shock_and_awe_bereks_hot",
                    family_key="maa_shock_and_awe_hot",
                    gear_spec=_opt_gs_bereks,
                    asc_preset="malice_pinpoint_karui_bs",
                    karui_lesson="kaom",
                    spirit_preset="hot_berserk_vit2",
                    socket_plan=default_sockets,
                    use_shock_and_awe=True,
                ),
                MaaArchCandidate(
                    arch_id=f"{t}_maa_slicing_winds_smark",
                    family_key="maa_slicing_winds",
                    gear_spec=_opt_gs_bereks,
                    asc_preset="malice_pinpoint_karui_bs",
                    karui_lesson="kaom",
                    spirit_preset="hob_berserk_vit2",
                    socket_plan=default_sockets,
                    use_smark=True,
                    use_slicing_winds=True,
                ),
                MaaArchCandidate(
                    arch_id=f"{t}_maa_echoing_strikes_smark",
                    family_key="maa_echoing_strikes",
                    gear_spec=_opt_gs_bereks,
                    asc_preset="malice_pinpoint_karui_bs",
                    karui_lesson="kaom",
                    spirit_preset="hob_berserk_vit2",
                    socket_plan=default_sockets,
                    use_smark=True,
                    use_echoing_strikes=True,
                ),
                # Bounded Blink mobility variants (Lv8+ 20Q 48 Int, 60 Spirit, both weapon sets)
                MaaArchCandidate(
                    arch_id=f"{t}_maa_blink_berserk_bereks",
                    family_key="maa_blink_berserk",
                    gear_spec=_opt_gs_bereks,
                    asc_preset="malice_pinpoint_karui_bs",
                    karui_lesson="kaom",
                    spirit_preset="blink_berserk",
                    socket_plan=default_sockets,
                    use_blink=True,
                ),
                MaaArchCandidate(
                    arch_id=f"{t}_maa_blink_hob_berserk_spirit_amu",
                    family_key="maa_blink_hob_spirit",
                    gear_spec=dataclasses.replace(_opt_gs_bereks, amulet_mode="rare_melee_spirit"),
                    asc_preset="malice_pinpoint_karui_bs",
                    karui_lesson="kaom",
                    spirit_preset="blink_hob_berserk",
                    socket_plan=default_sockets,
                    use_blink=True,
                ),
                MaaArchCandidate(
                    arch_id=f"{t}_knight_blink_berserk_ezomyte_smark",
                    family_key="knight_blink_berserk",
                    gear_spec=_opt_gs_bereks,
                    asc_preset="knight_banner_chariot_crusade_squire_smark_ezomyte",
                    karui_lesson="kaom",
                    spirit_preset="blink_berserk",
                    socket_plan=default_sockets,
                    use_blink=True,
                ),
                *(
                    [
                        MaaArchCandidate(
                            arch_id=f"{t}_maa_blink_berserk_mb_speed",
                            family_key="maa_blink_mb_speed",
                            gear_spec=dataclasses.replace(_opt_gs_bereks, belt_mode="mageblood_speed_jade_res"),
                            asc_preset="malice_pinpoint_karui_bs",
                            karui_lesson="kaom",
                            spirit_preset="blink_berserk",
                            socket_plan=default_sockets,
                            use_blink=True,
                        ),
                    ]
                    if t == "chase"
                    else []
                ),
            ]
        )
    return cands


def _screen_arch_worker(args: tuple) -> tuple[int, tuple[int, int, float], dict | None, str]:
    """Top-level picklable worker: build an architecture-adapted tree + evaluate candidate."""
    idx, tier, cand, early_alloc, early_ws1_attach, anoint_nm, tree_rounds = args
    try:
        items = v4s.build_maa_architecture_items(tier, cand.gear_spec, anoint_name=anoint_nm)
        bp = _build_blueprint_for_arch(tier, cand)
        if tier == "mid" and early_alloc is not None:
            tg_loc = v4.TreeGraph("Duelist", ascendancy_id="Duelist1", asc_nodes=list(bp.asc_nodes), roots=["50986"])
            mid_budget = M.stage_passive_budget("mid", bp.extra_passive_pts)
            mand = set(early_ws1_attach or ()) | set(cand.socket_plan)
            seed_alloc = _grow_mid_from_early(early_alloc, mid_budget, "50986", tg_loc, mandatory_nodes=mand)
            r = v4.simulate_v3_build_tier(
                bp,
                tier,
                fixed_alloc_nodes=seed_alloc,
                ws2_nodes_override=[],
                ws1_nodes_override=[],
                items_override=items,
                amulet_anoint=anoint_nm,
            )
        else:
            r = v4.simulate_v3_build_tier(
                bp,
                tier,
                fixed_jewel_sockets=list(cand.socket_plan),
                ws2_nodes_override=[],
                ws1_nodes_override=[],
                items_override=items,
                amulet_anoint=anoint_nm,
                tree_opt_rounds=tree_rounds,
            )
        return idx, _eval_rank_key(r, tier), r, ""
    except (ValueError, AssertionError) as exc:
        return idx, (0, 0, -1e18), None, str(exc)


def _sweep_axis_worker(args: tuple) -> tuple[int, tuple[int, int, float], dict | None, str]:
    """Top-level picklable worker: fast fixed-tree (or Mid-adapted) evaluation of axis variants."""
    idx, tier, cand, fixed_alloc, anoint_nm, rebuild_tree, tree_rounds = args
    try:
        items = v4s.build_maa_architecture_items(tier, cand.gear_spec, anoint_name=anoint_nm)
        bp = _build_blueprint_for_arch(tier, cand)
        if rebuild_tree:
            r = v4.simulate_v3_build_tier(
                bp,
                tier,
                fixed_jewel_sockets=list(cand.socket_plan),
                ws2_nodes_override=[],
                ws1_nodes_override=[],
                items_override=items,
                amulet_anoint=anoint_nm,
                tree_opt_rounds=tree_rounds,
            )
        else:
            r = v4.simulate_v3_build_tier(
                bp,
                tier,
                fixed_alloc_nodes=list(fixed_alloc),
                ws2_nodes_override=[],
                ws1_nodes_override=[],
                items_override=items,
                amulet_anoint=anoint_nm,
            )
        return idx, _eval_rank_key(r, tier), r, ""
    except (ValueError, AssertionError) as exc:
        return idx, (0, 0, -1e18), None, str(exc)


def _compact_eval_summary(res: dict | None, tier: str, *, label: str, err: str = "") -> dict:
    """Build a compact JSON-serializable summary row for `search_evidence`."""
    if res is None:
        return {"id": label, "legal": False, "rejected_reason": err or "failed_simulation"}
    d = res["defenses"]
    sus_ok = bool(res["offense"]["sustain_detail"].get("sustain_ok", False))
    sp_ok = res["spirit"]["used"] <= res["spirit"]["total"]
    sg = res.get("skill_gem_slots") or {}
    slots_ok = bool(sg.get("legal", True))
    fl_ok = meets_survivability_floors(res, tier)
    ehp_ok = meets_ehp_qualification(res, tier, use_search_margin=False)
    est_ehp = float(d.get("pob_total_ehp_est", 0.0))
    rej = ""
    if not slots_ok:
        rej = f"skill_gem_slots_overcap({sg.get('used', '?')}/{sg.get('max_slots', 9)})"
    elif not sp_ok:
        rej = f"spirit_overcap({res['spirit']['used']}/{res['spirit']['total']})"
    elif not sus_ok:
        sd = res["offense"]["sustain_detail"]
        if not sd.get("clear_sustain_ok", True):
            rej = f"clear_sustain_fail(cost={sd.get('clear_cost_s', 0):.1f},rec={sd.get('clear_rec_s', 0):.1f})"
        elif "min_life_pct" in sd:
            rec_l = float(sd.get("avg_regen_s", 0.0)) + float(sd.get("avg_eff_leech_s", 0.0))
            rej = (
                f"life_sustain_fail(min_life={float(sd.get('min_life_pct', 0.0)):.1f}%,"
                f"end_life={float(sd.get('end_life_pct', 0.0)):.1f}%,"
                f"cost={float(sd.get('realized_cost_s', 0.0)):.1f},rec={rec_l:.1f})"
            )
        else:
            rec_m = float(sd.get("avg_eff_m_regen_s", 0.0)) + float(sd.get("avg_eff_m_leech_s", 0.0))
            rej = (
                f"mana_sustain_fail(oom={int(sd.get('oom_events', 0))},"
                f"min_mana={float(sd.get('min_mana_pct', 0.0)):.1f}%,"
                f"cost={float(sd.get('realized_cost_s', 0.0)):.1f},rec={rec_m:.1f})"
            )
    elif not fl_ok:
        fl = MAA_SURVIVABILITY_FLOORS[tier]
        rej = (
            f"floor_fail(life={d['life']:.0f}/{fl[0]},pmh={d['static_phys_mh']:.0f}/{fl[1]},"
            f"emh={d['static_ele_mh']:.0f}/{fl[2]},cmh={d['static_chaos_mh']:.0f}/{fl[3]})"
        )
    elif not ehp_ok:
        rej = f"ehp_floor_fail(est_ehp={est_ehp:.1f}/{MAA_POB_EHP_FLOORS.get(tier, 0.0):.0f})"
    clr = res["clearing"]
    bos = res.get("bossing", {})
    return {
        "id": label,
        "legal": bool(slots_ok and sus_ok and sp_ok and fl_ok and ehp_ok),
        "obj": round(_maa_loadout_objective(res), 5),
        "std_ttk": round(res["offense"]["std"]["eff_dps_32m"], 0),
        "std_steady": round(res["offense"]["std"]["steady_state_dps"], 0),
        "exp_ttk": round(res["offense"]["exp"]["eff_dps_32m"], 0),
        "exp_steady": round(res["offense"]["exp"]["steady_state_dps"], 0),
        "clear_dps": round(clr["clear_dps"], 0),
        "pack_clear_dps": round(clr["pack_clear_dps"], 0),
        "multi_pack_dps": round(
            float((clr.get("map_scenarios") or {}).get("multi_pack_chain", {}).get("effective_dps", clr["clear_dps"])),
            0,
        ),
        "sparse_packs_dps": round(
            float((clr.get("map_scenarios") or {}).get("sparse_packs", {}).get("effective_dps", clr["clear_dps"])), 0
        ),
        "tough_rare_dps": round(
            float((clr.get("map_scenarios") or {}).get("tough_rare", {}).get("effective_dps", clr["clear_dps"])), 0
        ),
        "cold_start_dps": round(
            float((clr.get("map_scenarios") or {}).get("cold_start_pack1", {}).get("effective_dps", clr["clear_dps"])),
            0,
        ),
        "setup_presses_per_10s": round(
            float((clr.get("map_scenarios") or {}).get("multi_pack_chain", {}).get("setup_presses_per_10s", 0.0)), 2
        ),
        "elemental_cyclone_source": str(clr.get("elemental_cyclone_source", "none")),
        "map_cyclone_enhanced": bool(clr.get("map_cyclone_enhanced", False)),
        "boss_cyclone_enhanced": bool(bos.get("boss_cyclone_enhanced", False)),
        "qualifies_map_and_boss_enhancement": bool(clr.get("qualifies_map_and_boss_enhancement", False)),
        "map_cyclone_enhancement_mode": str(clr.get("map_cyclone_enhancement_mode", "none")),
        "clear_sustain_ok": bool(res["offense"]["sustain_detail"].get("clear_sustain_ok", True)),
        "sustained_cyc_radius_mult": round(float(clr.get("sustained_cyc_radius_mult", 1.0)), 4),
        "on_kill_cyc_radius_mult": round(float(clr.get("on_kill_cyc_radius_mult", 1.0)), 4),
        "clear_cyc_inc_aoe_sustained": round(float(clr.get("clear_cyc_inc_aoe_sustained", 0.0)), 1),
        "clear_cyc_radius_m_sustained_proxy": round(
            float(clr.get("clear_cyc_radius_m_sustained_proxy", clr.get("clear_cyc_radius_m", 0.0))),
            2,
        ),
        "wc_aoe_radius_mult": round(float(bos.get("wc_aoe_radius_mult", 1.0)), 3),
        "walk_ms": round(res["mobility"]["walk_ms_pct"], 1),
        "cyc_ms": round(clr.get("clear_cyc_ms_pct", res["mobility"]["cyclone_ms_pct"]), 1),
        "boss_combat_buttons": int(res.get("manual_actions", {}).get("bossing", {}).get("total_combat_buttons", 0)),
        "map_combat_buttons": int(res.get("manual_actions", {}).get("mapping", {}).get("combat_button_count", 0)),
        "life": round(d["life"], 0),
        "pmh": round(d["static_phys_mh"], 0),
        "emh": round(d["static_ele_mh"], 0),
        "cmh": round(d["static_chaos_mh"], 0),
        "pob_total_ehp_est": round(est_ehp, 2),
        "pinnacle_pen_ele_mh": round(d.get("pinnacle_pen_ele_mh", d["static_ele_mh"]), 0),
        "spirit": f"{res['spirit']['used']}/{res['spirit']['total']}",
        "sockets": list(res.get("alloc_jewel_sockets", ())),
        "rejected_reason": rej,
    }


# Exact set of PoE2 1.0 effect keys ACTUALLY consumed by `maa_sword/engine.py` + `items_base.py`.
# Audited directly via `core.special_variants.audit_variant_sim_support(...)` against finalized items
# so NO variant with unmodeled retained, removed, or gained mechanics is EVER ranked as simulated or promoted!
#
# Deliberately EXCLUDED (honestly classified into `unsupported_mechanics` even when `priced_verified`):
# - `random_charge_on_max_rage_cd`, `lose_all_rage_at_max`, `rage_on_hit` (Hateforge Glory/AS 46.5d)
# - `adorned_corrupted_magic_jewel_eff_pct`, `adorned_corrupted_rare_jewel_eff_pct` (The Adorned 100d)
# - `cannot_be_light_stunned_deflected`, `deflection_dmg_prevented_pct`, `inc_deflection_while_moving` (Atziri's Step 45d/80d)
# - `granted_skill_*`, `vaal_pact`, `phys_blood_loss_pct` (Atziri's Acuity, Agnar 6d)
# - `corrupted_gem_lv`, `corrupted_gem_mana_to_life_pct`, `soul_core_also_helmet`, `soul_core_effect_pct` (Atziri's Splendour)
# - `boss_soul_eater`, `soul_eater`, `life_regen_overflow`, `tailwind_on_stealth` (Zerphi's Serape)
# - `max_endurance_charges` (Mageblood Endurance), `sacrificed_explicit_affix`, `sanctified_scaled_affixes`
MAA_SUPPORTED_SIM_EFFECTS: frozenset[str] = frozenset(
    {
        "str",
        "dex",
        "int",
        "all_attr",
        "flat_life",
        "inc_life",
        "glob_phys_min",
        "glob_phys_max",
        "max_rage",
        "global_flat_es",
        "flat_es",
        "flat_mana",
        "flat_acc",
        "global_flat_ev",
        "global_flat_ar",
        "inc_ar",
        "inc_ev",
        "fire_res",
        "cold_res",
        "light_res",
        "chaos_res",
        "max_fire_res",
        "max_cold_res",
        "max_light_res",
        "max_chaos_res",
        "phys_taken_as_fire",
        "phys_dr_pct",
        "blood_magic",
        "blood_price_pct",
        "boss_life_reserved_pct",
        "phys_life_leech",
        "phys_mana_leech",
        "inc_life_leeched",
        "inc_mana_leeched",
        "life_regen_flat",
        "inc_life_recovery_rate",
        "inc_flask_life_recovery_rate",
        "inc_flask_mana_recovery_rate",
        "mana_regen_pct",
        "inc_mana_regen",
        "soul_tether",
        "es_degen_pct_per_sec",
        "es_degen_pct",
        "inc_es_recovery_rate",
        "life_regen_to_es",
        "spirit",
        "inc_as",
        "inc_skill_speed",
        "inc_crit",
        "inc_crit_dmg",
        "inc_ms",
        "all_gem_lv",
        "melee_gem_lv",
        "inevitable_attack_crits",
        "cannot_be_blinded",
        "wind_shocked_ground",
        "ev_to_deflection_pct",
        "local_pdps",
        "local_aps",
        "local_aps_pct",
        "local_phys_pct",
        "local_crit_chance",
        "local_armour",
        "local_evasion",
        "local_es",
        "local_armour_defences",
        "local_ev_flat",
        "instant_flask_recovery_pct",
    }
)

_MAA_UNSUPPORTED_CONTEXT_NOTES: dict[str, str] = {
    "hateforge_cult_glory_rage_no_rage_loss": (
        "Priced verified (46.5d) but unmodeled in MAA simulator: Hateforge retains `rage_on_hit` and "
        "`random_charge_on_max_rage_cd` (random Endurance/Frenzy/Power charge every 4s) and replaces "
        "`lose_all_rage_at_max`; dynamic charge-cycling & Rage-reset loop are not simulated."
    ),
    "hateforge_cult_25as_no_rage_loss": (
        "Unpriced what-if AND unmodeled in MAA simulator: `random_charge_on_max_rage_cd`, `rage_on_hit`, "
        "and `lose_all_rage_at_max` are not simulated."
    ),
    "the_adorned_cult_rare_jewels": (
        "Priced verified (100d) but unmodeled in `core.jewel_engine`: corrupted-rare/magic jewel socket "
        "multipliers are not simulated. Note: on 3-4 total sockets, sacrificing 1 socket for +21% on 2-3 "
        "remaining Corrupted Rare Jewels yields +0.42..+0.63 socket-equivalents (< 1.0 full socket)."
    ),
    "atziris_step_cult_defl_moving_no_pen": (
        "Cross-checked from #27 catalog (45d verified, invoker_dagger tagged): unmodeled in MAA simulator "
        "(`cannot_be_light_stunned_deflected`, removed `deflection_dmg_prevented_pct`, `inc_deflection_while_moving`); "
        "also loses Tasalian Greaves Armour + 3 rare suffixes on an Armour/Blood-Price chassis."
    ),
    "atziris_step_cult_flat_ev_no_pen": (
        "Cross-checked from #27 catalog (80d verified, invoker_dagger tagged): unmodeled in MAA simulator "
        "(`cannot_be_light_stunned_deflected`, removed `deflection_dmg_prevented_pct`); "
        "also loses Tasalian Greaves Armour + 3 rare suffixes."
    ),
    "agnar_vaal_as_7pct": (
        "Priced verified (6d) Level 9 Vampiric Longsword (15-25 base Phys): grants unmodeled Level 3 "
        "`Fangs of Agnar` skill and is strictly below endgame 2H sword base damage."
    ),
}

_SPIRIT_HERALD_MAP: dict[str, tuple[str, ...]] = {
    "hob_wb_berserk_prec1": ("Herald of Blood",),
    "hob_hoa_wb": ("Herald of Blood", "Herald of Ash"),
    "hob_hoa_wb_berserk": ("Herald of Blood", "Herald of Ash"),
    "hob_hoa_wb_berserk_prec1": ("Herald of Blood", "Herald of Ash"),
    "hob_wb_clarity1": ("Herald of Blood",),
    "hob_wb_berserk_clarity1": ("Herald of Blood",),
    "hob_wb_vit1": ("Herald of Blood",),
    "hob_wb_berserk_vit1": ("Herald of Blood",),
    "hob_wb_berserk_vit2": ("Herald of Blood",),
}


def _audit_maa_variant_support(
    variant,
    tier: str,
    *,
    baseline_item: v4.v2_mod.LiteralItem | None = None,
    anoint_name: str = "",
):
    """Audit a `#27` `SpecialVariantCandidate` directly via `core.special_variants.audit_variant_sim_support`."""
    from sebbuild_poe2.core import special_variants as SV
    from sebbuild_poe2.maa_sword import builder as _B

    # Agnar grants unmodeled unique skill `Fangs of Agnar` (not auto-built in SV); report explicitly!
    if variant.variant_id.startswith("agnar_"):
        return SV.VariantSupportAudit(
            variant_id=variant.variant_id,
            is_fully_supported=False,
            required_effects=("granted_skill_fangs_of_agnar", "local_aps_pct"),
            supported_effects=("local_aps_pct",),
            unsupported_effects=("granted_skill_fangs_of_agnar",),
            retained_effects=("granted_skill_fangs_of_agnar",),
            removed_effects=(),
            gained_effects=("local_aps_pct",),
            audited_from_finalized_item=False,
        )

    fin_it: v4.v2_mod.LiteralItem | None = None
    base_for_audit: v4.v2_mod.LiteralItem | None = None
    if variant.mechanism == "vaal_cultivation":
        # Let SV auto-build the unmodified unique baseline so retained/removed/gained compare unique->cultivated!
        fin_it = _B._apply_special_variant_item(None, variant, tier, anoint_name=anoint_name)
        base_for_audit = None
    elif baseline_item is not None and (
        (variant.rarity == "Unique" and baseline_item.name == variant.item_name)
        or (variant.rarity == "Rare" and baseline_item.rarity == "Rare")
    ):
        try:
            fin_it = _B._apply_special_variant_item(baseline_item, variant, tier, anoint_name=anoint_name)
            base_for_audit = baseline_item
        except (ValueError, KeyError):
            fin_it = None
            base_for_audit = None

    return SV.audit_variant_sim_support(
        variant,
        MAA_SUPPORTED_SIM_EFFECTS,
        finalized_item=fin_it,
        baseline_item=base_for_audit,
        tier=tier,
    )


def _evaluate_special_variants_hook(
    tier: str,
    bp: v4.V3Blueprint,
    alloc_nodes: Sequence[str],
    ws2_nodes: Sequence[str],
    ws1_nodes: Sequence[str],
    items: list[v4.v2_mod.LiteralItem],
    jewels: Sequence[je.Jewel],
    disc_nodes: Sequence[str],
    anoint_name: str,
    baseline_res: dict,
    *,
    stage_budget_div: float,
) -> tuple[list[v4.v2_mod.LiteralItem], v4.V3Blueprint, dict, list[dict], dict]:
    """Real `#27` `core.special_variants` integration with adapted search & finalized sim-support auditing.

    Uses committed market snapshot ONLY (zero live price calls) and `#27` `DEFAULT_STAGE_MAX_ITEM_PRICE_DIV[tier]`.
    Strictly separates:
      1. `verified_evaluated`: `aud.is_fully_supported` AND `pricing.status == "priced_verified"` AND affordable
         within `#27` per-item cap & stage budget — evaluated with ADAPTED reservations (Blood Price +26 Spirit),
         adapted Cold Res overcap (Blood Price +2% Max Cold Res), adapted freed suffixes & Blood Price rune unlock
         (Hinekora's Sight Life/Mana Leech on Gloves1/Ring1/Ring2), and adapted resists/attrs (Soul Tether Chase).
         Head-to-head per-slot competition (no price-order lock-in!) + joint multi-slot selection!
      2. `what_if_unpriced_or_overbudget`: `aud.is_fully_supported` AND (`unpriced_what_if` / `indicative_low_sample`
         / over budget) — simulated honestly with real adapted deltas, NEVER adopted into live gear!
      3. `unsupported_mechanics`: `not aud.is_fully_supported` — NEVER ranked as simulated, NEVER conflated with
         unpriced/overbudget, including explicit audit of Hateforge (46.5d), The Adorned (100d), Atziri's Step
         (45d/80d cross-checked), Agnar (6d), Atziri's Acuity, Atziri's Splendour, Zerphi's Serape, and Mageblood.
    """
    from sebbuild_poe2.core import special_variants as SV
    from sebbuild_poe2.maa_sword import builder as _B

    item_cap_div = float(SV.DEFAULT_STAGE_MAX_ITEM_PRICE_DIV.get(tier, stage_budget_div))
    verified_cands, what_if_cands = SV.get_candidates_for_build(
        "maa_sword", tier, max_price_div=item_cap_div, include_unpriced=True
    )
    # Cross-check Atziri's Step variants from #27 catalog (tagged `invoker_dagger`) so MAA explicitly audits them too!
    extra_cross_cands = []
    if tier in ("late", "chase"):
        inv_ver, inv_wi = SV.get_candidates_for_build("invoker_dagger", tier, max_price_div=1e9, include_unpriced=True)
        for ic in (*inv_ver, *inv_wi):
            if ic.variant_id.startswith("atziris_step_"):
                extra_cross_cands.append(ic)

    base_obj = _maa_loadout_objective(baseline_res)
    base_dps = float(baseline_res["offense"]["exp"]["steady_state_dps"])
    base_ehp = float(baseline_res["defenses"]["static_ele_mh"])
    base_by_slot = {it.slot: it for it in items}

    def _sim_candidate(
        test_its: list[v4.v2_mod.LiteralItem],
        test_bp: v4.V3Blueprint,
    ) -> dict | None:
        try:
            return v4.simulate_v3_build_tier(
                test_bp,
                tier,
                fixed_alloc_nodes=list(alloc_nodes),
                ws2_nodes_override=list(ws2_nodes),
                ws1_nodes_override=list(ws1_nodes),
                items_override=test_its,
                jewel_loadout=jewels,
                disconnected_nodes=disc_nodes,
                amulet_anoint=anoint_name,
                enforce_price_cap=bool(jewels),
            )
        except (ValueError, AssertionError):
            return None

    def _eval_adapted_variant(
        cand_items: list[v4.v2_mod.LiteralItem],
        cand_bp: v4.V3Blueprint,
        variant,
    ) -> dict:
        """Apply `variant` and run real adapted search (reservations, freed suffixes, Cold Res overcap, runes)."""
        by_slot = {it.slot: it for it in cand_items}
        vid = str(variant.variant_id)
        base_slot_it = by_slot.get(variant.slot)
        if variant.mechanism != "vaal_cultivation":
            if base_slot_it is None:
                return {"ok": False, "err": f"slot_absent:{variant.slot}"}
            if variant.rarity == "Unique" and base_slot_it.name != variant.item_name:
                return {"ok": False, "err": f"slot_item_mismatch:{base_slot_it.name}!={variant.item_name}"}
            if variant.rarity == "Rare" and base_slot_it.rarity != "Rare":
                return {"ok": False, "err": f"slot_rarity_mismatch:{base_slot_it.rarity}!=Rare"}
        try:
            new_it = _B._apply_special_variant_item(base_slot_it, variant, tier, anoint_name=anoint_name)
        except (ValueError, KeyError, AssertionError) as exc:
            return {"ok": False, "err": str(exc)}

        mod_items = [new_it if it.slot == new_it.slot else it for it in cand_items]
        if not any(it.slot == new_it.slot for it in cand_items):
            mod_items.append(new_it)

        best_its = mod_items
        best_bp = cand_bp
        best_res = _sim_candidate(mod_items, cand_bp)
        best_reps: list[dict] = []
        best_augs: dict[str, list[str]] = {}
        opp_notes: list[str] = []

        def _consider(
            alt_its: list[v4.v2_mod.LiteralItem],
            alt_bp: v4.V3Blueprint,
            reps: list[dict],
            augs: dict[str, list[str]],
            note: str,
        ) -> None:
            nonlocal best_its, best_bp, best_res, best_reps, best_augs
            r_alt = _sim_candidate(alt_its, alt_bp)
            if r_alt is None:
                return
            if best_res is None or _eval_rank_key(r_alt, tier) > _eval_rank_key(best_res, tier):
                best_its = alt_its
                best_bp = alt_bp
                best_res = r_alt
                best_reps = list(reps)
                best_augs = dict(augs)
                opp_notes.append(note)

        # A. Blood Price +26 Spirit -> ADAPTED Spirit/Herald reservations (100 -> 126 Spirit)!
        # Never add War Banner (`wb`) onto a rotation that already uses Sandblast (keeps boss setups <= 2!).
        if vid == "blood_price_vaal_spirit_26":
            sp_candidates = [
                "hob_hoa_wb_berserk",
                "hob_wb_berserk_vit2",
                "hob_wb_berserk_vit1",
                "hob_wb_berserk_prec1",
                "hob_hoa_wb_berserk_prec1",
                "hob_hoa_wb",
                "hob_berserk_vit2",
                "hob_berserk_prec1",
            ]
            cand_has_wb = "wb" in str(cand_bp.spirit_preset or "").lower()
            for sp_pre in sp_candidates:
                if sp_pre == cand_bp.spirit_preset:
                    continue
                if cand_bp.use_sandblast and (not cand_has_wb) and ("wb" in sp_pre):
                    continue
                alt_bp = dataclasses.replace(
                    cand_bp,
                    spirit_preset=sp_pre,
                    heralds=_SPIRIT_HERALD_MAP.get(sp_pre, cand_bp.heralds),
                )
                _consider(mod_items, alt_bp, [], {}, f"adapted_spirit:{cand_bp.spirit_preset}->{sp_pre}")

        # B. Blood Price +2% Max Cold Res -> adapt Cold Res overcap (>=122% raw) so 77% Cold Res is actually reached!
        if vid == "blood_price_vaal_max_cold_res_2" and best_res is not None:
            raw_cold_now = float(best_res["defenses"]["raw_res"]["cold"])
            if raw_cold_now < 122.0 and "Ring1" in by_slot and by_slot["Ring1"].rarity == "Rare":
                r1 = by_slot["Ring1"]
                if not any("ColdResistance" in a.families for a in r1.affixes):
                    # Try replacing lowest-impact non-Chaos suffix with T2 Cold Res (`of the Ice`, 40%)
                    for idx_a, aff in enumerate(r1.affixes):
                        if (
                            aff.gen == "S"
                            and "ChaosResistance" not in aff.families
                            and "AllResistances" not in aff.families
                        ):
                            try:
                                new_specs = [
                                    ("of the Ice", (40.0,)) if j == idx_a else (a.mod_name, a.values)
                                    for j, a in enumerate(r1.affixes)
                                ]
                                r1_new = v4.v2_mod.build_rare(
                                    "Ring1", r1.name, r1.base_name, "Rings", new_specs, quality=r1.quality, tier=tier
                                )
                                alt_its = [r1_new if it.slot == "Ring1" else it for it in mod_items]
                                rep = {
                                    "slot": "Ring1",
                                    "old_mod": aff.mod_name,
                                    "new_mod": "of the Ice",
                                    "new_vals": [40.0],
                                }
                                _consider(alt_its, cand_bp, [rep], {}, f"cold_overcap_ring1:{aff.mod_name}->of the Ice")
                            except (ValueError, KeyError):
                                pass

        # C. Hinekora's Sight Life Leech (3%) -> free LifeLeech suffix on Ring1 AND/OR Gloves1!
        #    Also tests unlocking Blood Price's `Soul Core of Tacati` -> `Perfect Body Rune` (+90 Life) when Chaos Res moves!
        if vid == "hinekora_life_leech_3pct":
            ring1_it = by_slot.get("Ring1")
            gloves_it = by_slot.get("Gloves1")
            # C1. Free Ring1 LifeLeech suffix (`of the Locust`, `of the Remora`, etc.)
            if ring1_it is not None and ring1_it.rarity == "Rare":
                ll_affs = [a for a in ring1_it.affixes if "LifeLeech" in a.families]
                if ll_affs:
                    old_m = ll_affs[0].mod_name
                    r1_opts = [
                        ("of the Leviathan", (29.0,)),
                        ("of the Comet", (12.0,)),
                        ("of Variegation", (14.0,)),
                        ("of Exile", (23.0,)),
                        ("of the Ice", (39.0,)),
                    ]
                    for rep_nm, rep_vs in r1_opts:
                        try:
                            new_specs = [
                                (rep_nm, rep_vs) if a.mod_name == old_m else (a.mod_name, a.values)
                                for a in ring1_it.affixes
                            ]
                            r1_new = v4.v2_mod.build_rare(
                                "Ring1",
                                ring1_it.name,
                                ring1_it.base_name,
                                "Rings",
                                new_specs,
                                quality=ring1_it.quality,
                                tier=tier,
                            )
                            alt_its = [r1_new if it.slot == "Ring1" else it for it in mod_items]
                            rep = {"slot": "Ring1", "old_mod": old_m, "new_mod": rep_nm, "new_vals": list(rep_vs)}
                            _consider(alt_its, cand_bp, [rep], {}, f"freed_ring1_leech:{old_m}->{rep_nm}")
                            # If Chaos Res added on Ring1 and Helm1 is Blood Price with Tacati, test freeing Tacati -> Perfect Body Rune!
                            if (
                                rep_nm == "of Exile"
                                and by_slot.get("Helm1")
                                and by_slot["Helm1"].name == "Blood Price"
                                and "Soul Core of Tacati" in by_slot["Helm1"].augments
                            ):
                                bp_body = v4.v2_mod.finalize_item(
                                    dataclasses.replace(by_slot["Helm1"], augments=["Perfect Body Rune"])
                                )
                                alt_its2 = [bp_body if it.slot == "Helm1" else it for it in alt_its]
                                _consider(
                                    alt_its2,
                                    cand_bp,
                                    [rep],
                                    {"Helm1": ["Perfect Body Rune"]},
                                    f"freed_ring1_leech+helm_rune:{old_m}->of Exile+Perfect Body Rune",
                                )
                        except (ValueError, KeyError):
                            pass

            # C2. Free Gloves1 LifeLeech suffix (`of the Lamprey`, `of the Vampire`) — check sustain still passes!
            if gloves_it is not None and gloves_it.rarity == "Rare":
                g_ll = [a for a in gloves_it.affixes if "LifeLeech" in a.families]
                if g_ll:
                    old_gm = g_ll[0].mod_name
                    g_opts = [
                        ("of the Leviathan", (29.0,)),
                        ("of Exile", (23.0,)),
                        ("of Calamity", (28.0,)),
                        ("of the Ice", (39.0,)),
                        ("of Magma", (39.0,)),
                    ]
                    for rep_nm, rep_vs in g_opts:
                        try:
                            new_specs = [
                                (rep_nm, rep_vs) if a.mod_name == old_gm else (a.mod_name, a.values)
                                for a in gloves_it.affixes
                            ]
                            g_new = v4.v2_mod.build_rare(
                                "Gloves1",
                                gloves_it.name,
                                gloves_it.base_name,
                                "Gloves_str",
                                new_specs,
                                augments=gloves_it.augments,
                                quality=gloves_it.quality,
                                tier=tier,
                            )
                            alt_its = [g_new if it.slot == "Gloves1" else it for it in mod_items]
                            rep = {"slot": "Gloves1", "old_mod": old_gm, "new_mod": rep_nm, "new_vals": list(rep_vs)}
                            _consider(alt_its, cand_bp, [rep], {}, f"freed_gloves1_leech:{old_gm}->{rep_nm}")
                            if (
                                rep_nm == "of Exile"
                                and by_slot.get("Helm1")
                                and by_slot["Helm1"].name == "Blood Price"
                                and "Soul Core of Tacati" in by_slot["Helm1"].augments
                            ):
                                bp_body = v4.v2_mod.finalize_item(
                                    dataclasses.replace(by_slot["Helm1"], augments=["Perfect Body Rune"])
                                )
                                alt_its2 = [bp_body if it.slot == "Helm1" else it for it in alt_its]
                                _consider(
                                    alt_its2,
                                    cand_bp,
                                    [rep],
                                    {"Helm1": ["Perfect Body Rune"]},
                                    f"freed_gloves1_leech+helm_rune:{old_gm}->of Exile+Perfect Body Rune",
                                )
                        except (ValueError, KeyError):
                            pass

        # D. Hinekora's Sight Mana Leech (2%) -> free Ring2 ManaLeech suffix (`of the Parched`) on non-BM builds!
        if vid == "hinekora_mana_leech_2pct" and "Ring2" in by_slot and by_slot["Ring2"].rarity == "Rare":
            r2 = by_slot["Ring2"]
            ml_affs = [a for a in r2.affixes if "ManaLeech" in a.families]
            if ml_affs:
                old_m = ml_affs[0].mod_name
                for rep_nm, rep_vs in (
                    ("of the Leviathan", (29.0,)),
                    ("of Variegation", (14.0,)),
                    ("of Exile", (23.0,)),
                ):
                    try:
                        new_specs = [
                            (rep_nm, rep_vs) if a.mod_name == old_m else (a.mod_name, a.values) for a in r2.affixes
                        ]
                        r2_new = v4.v2_mod.build_rare(
                            "Ring2", r2.name, r2.base_name, "Rings", new_specs, quality=r2.quality, tier=tier
                        )
                        alt_its = [r2_new if it.slot == "Ring2" else it for it in mod_items]
                        rep = {"slot": "Ring2", "old_mod": old_m, "new_mod": rep_nm, "new_vals": list(rep_vs)}
                        _consider(alt_its, cand_bp, [rep], {}, f"freed_ring2_mana_leech:{old_m}->{rep_nm}")
                    except (ValueError, KeyError):
                        pass

        # E. Cultivated Soul Tether replacing Heavy Belt / Mageblood -> adapt Ring1/Ring2 Resists if uncapped!
        if (
            vid.startswith("soul_tether_cult_")
            and best_res is None
            and "Ring1" in by_slot
            and by_slot["Ring1"].rarity == "Rare"
        ):
            r1 = by_slot["Ring1"]
            ll_affs = [a for a in r1.affixes if "LifeLeech" in a.families]
            if ll_affs:
                old_m = ll_affs[0].mod_name
                for rep_nm, rep_vs in (("of Tzteosh", (43.0,)), ("of Haast", (43.0,)), ("of Variegation", (14.0,))):
                    try:
                        new_specs = [
                            (rep_nm, rep_vs) if a.mod_name == old_m else (a.mod_name, a.values) for a in r1.affixes
                        ]
                        r1_new = v4.v2_mod.build_rare(
                            "Ring1", r1.name, r1.base_name, "Rings", new_specs, quality=r1.quality, tier=tier
                        )
                        alt_its = [r1_new if it.slot == "Ring1" else it for it in mod_items]
                        rep = {"slot": "Ring1", "old_mod": old_m, "new_mod": rep_nm, "new_vals": list(rep_vs)}
                        _consider(alt_its, cand_bp, [rep], {}, f"soul_tether_res_adapt:{old_m}->{rep_nm}")
                    except (ValueError, KeyError):
                        pass

        if best_res is None:
            return {"ok": False, "err": "failed_constraints_or_simulation"}
        return {
            "ok": True,
            "items": best_its,
            "bp": best_bp,
            "res": best_res,
            "slot_suffix_replacements": best_reps,
            "adapted_augments": best_augs,
            "adapted_spirit_preset": best_bp.spirit_preset if best_bp.spirit_preset != cand_bp.spirit_preset else None,
            "opportunity_cost_notes": opp_notes,
        }

    verified_rows: list[dict] = []
    what_if_rows: list[dict] = []
    unsupported_rows: list[dict] = []
    seen_unsup: set[str] = set()

    def _record_unsupported(cand, aud) -> None:
        if cand.variant_id in seen_unsup:
            return
        seen_unsup.add(cand.variant_id)
        unsupported_rows.append(
            {
                "id": cand.variant_id,
                "item_name": cand.item_name,
                "slot": cand.slot,
                "mechanism": cand.mechanism,
                "pricing_status": cand.pricing.status,
                "price_div": cand.pricing.price_div,
                "listing_count": cand.pricing.listing_count,
                "audited_from_finalized_item": aud.audited_from_finalized_item,
                "retained_effects": list(aud.retained_effects),
                "removed_effects": list(aud.removed_effects),
                "gained_effects": list(aud.gained_effects),
                "unsupported_effects": list(aud.unsupported_effects),
                "unsupported_reason": _MAA_UNSUPPORTED_CONTEXT_NOTES.get(
                    cand.variant_id,
                    f"Unmodeled simulator effect(s): {', '.join(aud.unsupported_effects)}",
                ),
            }
        )

    # Load committed market snapshot roll-matching metadata once (ZERO live market queries!)
    _mkt_path = _P.DATA_DIR / "poe2db_1.0" / "special_variant_market_2026-12-16.json"
    _mkt_variants: dict[str, dict] = {}
    if _mkt_path.exists():
        _mkt_raw = json.loads(_mkt_path.read_text(encoding="utf-8"))
        _mkt_variants = dict(_mkt_raw.get("variants") or _mkt_raw)

    def _market_roll_evidence(variant_id: str, min_spirit_needed: int | None = None) -> dict:
        mv = _mkt_variants.get(variant_id) or {}
        scope = str(mv.get("roll_matching_scope") or "exact_or_unspecified")
        out_ev: dict[str, object] = {
            "roll_matching_scope": scope,
            "is_pooled_roll_match": "pooled" in scope,
            "snapshot_median_purchase_div": mv.get("price_div"),
            "snapshot_min_purchase_div": mv.get("price_min_div"),
        }
        listings = mv.get("anonymized_listings") or []
        if variant_id == "blood_price_vaal_spirit_26" and listings:
            import re as _re

            sampled: list[tuple[int, float]] = []
            for lst in listings:
                for em in lst.get("enchant_mods") or ():
                    m_sp = _re.search(r"\+(\d+)\s+to\s+Spirit", str(em))
                    if m_sp:
                        sampled.append((int(m_sp.group(1)), float(lst.get("price_div", 0.0))))
            ge26 = [p for r, p in sampled if r >= 26]
            out_ev["sampled_spirit_rolls"] = [{"spirit": r, "purchase_div": p} for r, p in sampled]
            out_ev["exact_ge26_count"] = len(ge26)
            out_ev["exact_ge26_min_purchase_div"] = min(ge26) if ge26 else None
            if min_spirit_needed is not None:
                out_ev["min_spirit_needed"] = int(min_spirit_needed)
                qual = sorted(((p, r) for r, p in sampled if r >= min_spirit_needed))
                if qual:
                    out_ev["cheapest_sampled_meeting_need"] = {"spirit": qual[0][1], "purchase_div": qual[0][0]}
                else:
                    out_ev["cheapest_sampled_meeting_need"] = None
        return out_ev

    # 1. Audit ALL verified affordable candidates & evaluate supported ones head-to-head per slot!
    supported_verified_by_slot: dict[str, list[tuple[object, dict, dict]]] = {}
    base_spirit_total = int(baseline_res["spirit"]["total"])
    for vc in verified_cands:
        aud = _audit_maa_variant_support(vc, tier, baseline_item=base_by_slot.get(vc.slot), anoint_name=anoint_name)
        if not aud.is_fully_supported:
            _record_unsupported(vc, aud)
            continue
        purchase_price = float(vc.pricing.price_div or 0.0)
        inc_price = float(
            vc.pricing.incremental_price_div if vc.pricing.incremental_price_div is not None else purchase_price
        )
        ev = _eval_adapted_variant(items, bp, vc)
        r_try = ev.get("res") if ev["ok"] else None
        min_sp_need: int | None = None
        if vc.variant_id == "blood_price_vaal_spirit_26" and r_try is not None:
            min_sp_need = max(0, int(r_try["spirit"]["used"]) - base_spirit_total)
        roll_ev = _market_roll_evidence(vc.variant_id, min_spirit_needed=min_sp_need)
        # Prefer actual affordable sampled listing price when a lower roll meets `min_spirit_needed`
        # (and never price an unverified +26 roll at pooled 4.5 Div when only 1/10 listings is >=+26 at 8 Div!).
        eff_purchase_div = purchase_price
        eff_sampled_roll: int | None = None
        if vc.variant_id == "blood_price_vaal_spirit_26" and isinstance(
            roll_ev.get("cheapest_sampled_meeting_need"), dict
        ):
            eff_purchase_div = float(roll_ev["cheapest_sampled_meeting_need"]["purchase_div"])
            eff_sampled_roll = int(roll_ev["cheapest_sampled_meeting_need"]["spirit"])
        row = _compact_eval_summary(r_try, tier, label=vc.variant_id, err=ev.get("err", ""))
        row.update(
            {
                "item_name": vc.item_name,
                "slot": vc.slot,
                "mechanism": vc.mechanism,
                "pricing_status": vc.pricing.status,
                "purchase_price_div": round(purchase_price, 4),
                "incremental_price_div": round(inc_price, 4),
                "effective_purchase_price_div": round(eff_purchase_div, 4),
                "sampled_roll_used": eff_sampled_roll,
                "price_div": round(eff_purchase_div, 4),
                "listing_count": vc.pricing.listing_count,
                "roll_evidence": roll_ev,
                "audited_from_finalized_item": aud.audited_from_finalized_item,
                "retained_effects": list(aud.retained_effects),
                "removed_effects": list(aud.removed_effects),
                "gained_effects": list(aud.gained_effects),
                "adapted_spirit_preset": ev.get("adapted_spirit_preset"),
                "slot_suffix_replacements": ev.get("slot_suffix_replacements", []),
                "adapted_augments": ev.get("adapted_augments", {}),
                "opportunity_cost_notes": ev.get("opportunity_cost_notes", []),
            }
        )
        if r_try is not None:
            delta_obj = _maa_loadout_objective(r_try) - base_obj
            delta_boss_pct = 100.0 * (float(r_try["offense"]["exp"]["steady_state_dps"]) / max(1.0, base_dps) - 1.0)
            base_clr = float(baseline_res["clearing"]["pack_clear_dps"])
            delta_clr_pct = 100.0 * (float(r_try["clearing"]["pack_clear_dps"]) / max(1.0, base_clr) - 1.0)
            delta_off_comp_pct = 0.75 * delta_boss_pct + 0.25 * delta_clr_pct
            delta_ehp_pct = 100.0 * (float(r_try["defenses"]["static_ele_mh"]) / max(1.0, base_ehp) - 1.0)
            be = SV.compute_break_even_threshold(
                vc,
                delta_dps_pct=delta_off_comp_pct,
                delta_ehp_pct=delta_ehp_pct,
                baseline_div_per_1pct_upgrade=max(0.5, stage_budget_div / 40.0),
                stage_budget_div=item_cap_div,
            )
            row["delta_obj"] = round(delta_obj, 5)
            row["delta_dps_pct"] = round(delta_boss_pct, 3)
            row["delta_clear_pct"] = round(delta_clr_pct, 3)
            row["delta_ehp_pct"] = round(delta_ehp_pct, 3)
            row["cold_mh_delta"] = round(
                float(r_try["defenses"].get("static_cold_mh", 0.0))
                - float(baseline_res["defenses"].get("static_cold_mh", 0.0)),
                1,
            )
            row["break_even_verdict"] = be.verdict
            row["is_verified_affordable_win"] = bool(
                be.is_verified_affordable_win
                and delta_obj > 1e-6
                and eff_purchase_div <= item_cap_div
                and _eval_rank_key(r_try, tier) > _eval_rank_key(baseline_res, tier)
                and meets_all_tier_gates(r_try, tier, use_search_margin=True)
            )
            if row["is_verified_affordable_win"]:
                supported_verified_by_slot.setdefault(vc.slot, []).append((vc, ev, row))
        else:
            row["is_verified_affordable_win"] = False
        verified_rows.append(row)

    # 2. Pick BEST winning verified variant per slot (head-to-head — e.g. Blood Price Spirit vs Max Cold Res!)
    #    then jointly combine winning slots sequentially within remaining stage budget, re-verifying combined legality!
    cur_items = list(items)
    cur_bp = bp
    cur_res = baseline_res
    adopted: list[dict] = []
    remaining_budget = float(stage_budget_div)

    slot_winners: list[tuple[float, str, object, dict]] = []
    for sl, c_list in supported_verified_by_slot.items():
        c_list.sort(
            key=lambda x: (_eval_rank_key(x[1]["res"], tier), -float(x[2]["effective_purchase_price_div"])),
            reverse=True,
        )
        win_vc, _win_ev, win_row = c_list[0]
        slot_winners.append((float(win_row["delta_obj"]), sl, win_vc, win_row))
    slot_winners.sort(key=lambda x: x[0], reverse=True)

    for _, sl, win_vc, win_row in slot_winners:
        spend_p = float(win_row["effective_purchase_price_div"])
        if spend_p > remaining_budget:
            continue
        # Re-evaluate on top of already-adopted slots so combined multi-slot gear/spirit/resists are 100% verified!
        ev_comb = _eval_adapted_variant(cur_items, cur_bp, win_vc)
        if not ev_comb["ok"]:
            continue
        r_comb = ev_comb["res"]
        if (
            _maa_loadout_objective(r_comb) > _maa_loadout_objective(cur_res) + 1e-6
            and _eval_rank_key(r_comb, tier) > _eval_rank_key(cur_res, tier)
            and meets_all_tier_gates(r_comb, tier, use_search_margin=True)
        ):
            delta_comb = _maa_loadout_objective(r_comb) - _maa_loadout_objective(cur_res)
            cur_items = ev_comb["items"]
            cur_bp = ev_comb["bp"]
            cur_res = r_comb
            remaining_budget -= spend_p
            adopted.append(
                {
                    "variant_id": win_vc.variant_id,
                    "slot": sl,
                    "display_name": win_vc.display_name,
                    "mechanism": win_vc.mechanism,
                    "purchase_price_div": win_row["purchase_price_div"],
                    "incremental_price_div": win_row["incremental_price_div"],
                    "effective_purchase_price_div": spend_p,
                    "sampled_roll_used": win_row.get("sampled_roll_used"),
                    "price_div": spend_p,
                    "delta_obj": round(delta_comb, 5),
                    "adapted_spirit_preset": ev_comb.get("adapted_spirit_preset"),
                    "slot_suffix_replacements": ev_comb.get("slot_suffix_replacements", []),
                    "adapted_augments": ev_comb.get("adapted_augments", {}),
                    "opportunity_cost_notes": ev_comb.get("opportunity_cost_notes", []),
                    "roll_evidence": win_row.get("roll_evidence"),
                }
            )

    # 3. Separate supported what-if (unpriced / indicative_low_sample / overbudget) & unsupported mechanics!
    adopted_slots = {a["slot"] for a in adopted}
    for wc in (*what_if_cands, *extra_cross_cands):
        aud = _audit_maa_variant_support(wc, tier, baseline_item=base_by_slot.get(wc.slot), anoint_name=anoint_name)
        if not aud.is_fully_supported:
            _record_unsupported(wc, aud)
            continue
        # Compare same-slot what-ifs cleanly against uncorrupted `items`/`bp` so coupled suffix/spirit adaptations
        # from a different adopted variant in `wc.slot` never pollute the what-if comparison!
        if wc.slot in adopted_slots:
            ev_wi = _eval_adapted_variant(items, bp, wc)
        else:
            ev_wi = _eval_adapted_variant(cur_items, cur_bp, wc)
        r_wi = ev_wi.get("res") if ev_wi["ok"] else None
        row = _compact_eval_summary(r_wi, tier, label=wc.variant_id, err=ev_wi.get("err", ""))
        row.update(
            {
                "item_name": wc.item_name,
                "slot": wc.slot,
                "mechanism": wc.mechanism,
                "pricing_status": wc.pricing.status,
                "price_div": wc.pricing.price_div,
                "listing_count": wc.pricing.listing_count,
                "audited_from_finalized_item": aud.audited_from_finalized_item,
                "retained_effects": list(aud.retained_effects),
                "removed_effects": list(aud.removed_effects),
                "gained_effects": list(aud.gained_effects),
                "adapted_spirit_preset": ev_wi.get("adapted_spirit_preset"),
                "slot_suffix_replacements": ev_wi.get("slot_suffix_replacements", []),
                "opportunity_cost_notes": ev_wi.get("opportunity_cost_notes", []),
                "promoted": False,
            }
        )
        if r_wi is not None:
            row["delta_obj_vs_winner"] = round(_maa_loadout_objective(r_wi) - _maa_loadout_objective(cur_res), 5)
            row["delta_dps_pct_vs_winner"] = round(
                100.0
                * (
                    float(r_wi["offense"]["exp"]["steady_state_dps"])
                    / max(1.0, float(cur_res["offense"]["exp"]["steady_state_dps"]))
                    - 1.0
                ),
                3,
            )
            row["delta_ehp_pct_vs_winner"] = round(
                100.0
                * (
                    float(r_wi["defenses"]["static_ele_mh"]) / max(1.0, float(cur_res["defenses"]["static_ele_mh"]))
                    - 1.0
                ),
                3,
            )
        what_if_rows.append(row)

    return (
        cur_items,
        cur_bp,
        cur_res,
        adopted,
        {
            "status": "integrated_core_special_variants",
            "market_snapshot_date": SV.CURRENCY_MARKET_SNAPSHOT_DATE,
            "market_league": SV.CURRENCY_MARKET_LEAGUE,
            "per_item_price_cap_div": item_cap_div,
            "stage_budget_div": stage_budget_div,
            "verified_evaluated": verified_rows,
            "what_if_unpriced_or_overbudget": what_if_rows,
            "unsupported_mechanics": unsupported_rows,
            "adopted_variants": adopted,
        },
    )


def _optimize_tier_diverse_joint(
    tier: str,
    tg: v4.TreeGraph,
    pool: concurrent.futures.ProcessPoolExecutor,
    *,
    early_anchor: dict | None = None,
    phase2_beam: int = 6,
    phase3_beam: int = 4,
    tree_passes: int = 4,
    jewel_evals: int | None = None,
    incumbent_baseline: dict | None = None,
) -> dict:
    """Bounded deterministic 3-phase diverse joint optimizer for one MAA endgame stage.

    Phase 1: Parallel architecture-adapted screen across ALL chassis families (never pruning on a single template!)
             plus parallel axis sweeps (2H sword bases, suffixes, weapon runes, ascendancies, Karui lessons,
             Spirit/Herald presets, and variable 1..4 jewel socket locations/counts).
    Phase 2: Retain top `phase2_beam` DISTINCT architectural families; run full Attribute-clean tree polish,
             7-skill legality-generated support search, legal WS1/WS2 split, and Amulet Anoint on each.
    Phase 3: Retain top `phase3_beam` DISTINCT finalists; run full 9-family jewel optimization (enforcing
             unchanged `MAA_SURVIVABILITY_FLOORS` and complete-allocation respec caps), post-jewel polish,
             and special-variants evaluation hook. Persist compact `search_evidence` on the winner.
    """
    t0 = time.time()
    t = tier.strip().lower()
    root = "50986"
    anoint_init = "" if t == "early" else "Greatsword"
    stage_budget_div = {"early": 5.0, "mid": 30.0, "late": 150.0, "chase": 500.0}[t]

    if t == "mid" and early_anchor is not None:
        early_alloc = list(early_anchor["alloc_nodes"])
        early_complete: set[str] | None = (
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
        max_rem_mid: int | None = 6
        early_socks = tuple(early_anchor.get("alloc_jewel_sockets") or ("11753", "42961"))
    else:
        early_alloc = None
        early_complete = None
        early_ws1_attach = set()
        max_rem_mid = None
        early_socks = ()

    socket_plans = _discover_socket_plans(tg, tier=t, root=root, early_sockets=early_socks)
    default_sockets = (
        socket_plans[0] if t == "mid" else (("11753", "42961") if t == "early" else ("11753", "42961", "19598"))
    )
    if default_sockets not in socket_plans:
        socket_plans.insert(0, default_sockets)

    # ---------------- PHASE 1: Adapted Architecture Screen ----------------
    arch_cands = _generate_diverse_arch_candidates(t, default_sockets)
    p1_tasks = [(i, t, c, early_alloc, early_ws1_attach, anoint_init, (3, 1)) for i, c in enumerate(arch_cands)]
    p1_results: list[tuple[tuple[int, int, float], MaaArchCandidate, dict | None, str]] = []
    for idx, rk, r_out, err in pool.map(_screen_arch_worker, p1_tasks):
        p1_results.append((rk, arch_cands[idx], r_out, err))
    p1_results.sort(key=lambda x: (x[0], x[1].arch_id), reverse=True)

    p1_evidence = [_compact_eval_summary(r, t, label=c.arch_id, err=e) for _, c, r, e in p1_results]

    # Select top `phase2_beam` DISTINCT family_key architectures (never collapsing to 1 template!).
    # On Late/Chase, also guarantee up to 2 highest-DPS families that ALREADY clear ALL static + PoB2 EHP floors
    # (even if their un-polished Phase 1 seed had a marginal sustain dip that Phase 2 tree/support polish resolves!).
    diverse_top: list[tuple[MaaArchCandidate, dict]] = []
    seen_fams: set[str] = set()
    for _rk, cand, r_out, _err in p1_results:
        if r_out is None:
            continue
        if cand.family_key in seen_fams:
            continue
        seen_fams.add(cand.family_key)
        diverse_top.append((cand, r_out))
        if len(diverse_top) >= phase2_beam:
            break
    if t in MAA_POB_EHP_FLOORS:
        ehp_qual_p1 = sorted(
            (
                (
                    0.5 * (float(r["bossing"]["std_eff_dps_32m"]) + float(r["bossing"]["exp_eff_dps_32m"])),
                    c,
                    r,
                )
                for _rk, c, r, _e in p1_results
                if r is not None and meets_all_tier_gates(r, t, use_search_margin=True)
            ),
            key=lambda x: (x[0], x[1].arch_id),
            reverse=True,
        )
        added_ehp = 0
        for _dps, cand, r_out in ehp_qual_p1:
            if cand.family_key in seen_fams:
                continue
            seen_fams.add(cand.family_key)
            diverse_top.append((cand, r_out))
            added_ehp += 1
            if added_ehp >= 2:
                break
    # Ensure at least 2 rare-Ring2 families AND (on Late/Chase) at least 2 Berek's Grip families stay in Phase 2 beam!
    rare_r2_cnt = sum(1 for c, _ in diverse_top if c.gear_spec.ring2_mode != "bereks_grip")
    if rare_r2_cnt < 2:
        for _rk, cand, r_out, _err in p1_results:
            if r_out is None or cand.gear_spec.ring2_mode == "bereks_grip" or cand.family_key in seen_fams:
                continue
            seen_fams.add(cand.family_key)
            diverse_top.append((cand, r_out))
            rare_r2_cnt += 1
            if rare_r2_cnt >= 2:
                break
    if t in ("mid", "late", "chase"):
        bg_r2_cnt = sum(1 for c, _ in diverse_top if c.gear_spec.ring2_mode == "bereks_grip")
        if bg_r2_cnt < 2:
            for _rk, cand, r_out, _err in p1_results:
                if r_out is None or cand.gear_spec.ring2_mode != "bereks_grip" or cand.family_key in seen_fams:
                    continue
                seen_fams.add(cand.family_key)
                diverse_top.append((cand, r_out))
                bg_r2_cnt += 1
                if bg_r2_cnt >= 2:
                    break
    if t in ("late", "chase"):
        # Reserve >= 1 MAA (non-GB) Berek's Grip, >= 1 Knight, >= 1 Giant's Blood, and >= 1 Blink slot in `diverse_top`
        # so open-ascendancy & fun/comfort families are never starved before Phase 2.
        if not any(
            (_MAA_ASC_PRESETS.get(c.asc_preset) or {}).get("asc_id", "Duelist1") == "Duelist1"
            and not bool(c.gear_spec.giants_blood)
            and c.gear_spec.ring2_mode == "bereks_grip"
            for c, _ in diverse_top
        ):
            for _rk, cand, r_out, _err in p1_results:
                if (
                    r_out is not None
                    and (_MAA_ASC_PRESETS.get(cand.asc_preset) or {}).get("asc_id", "Duelist1") == "Duelist1"
                    and not bool(cand.gear_spec.giants_blood)
                    and cand.gear_spec.ring2_mode == "bereks_grip"
                    and cand.family_key not in seen_fams
                ):
                    seen_fams.add(cand.family_key)
                    diverse_top.append((cand, r_out))
                    break
        if not any((_MAA_ASC_PRESETS.get(c.asc_preset) or {}).get("asc_id") == "Duelist2" for c, _ in diverse_top):
            for _rk, cand, r_out, _err in p1_results:
                if (
                    r_out is not None
                    and (_MAA_ASC_PRESETS.get(cand.asc_preset) or {}).get("asc_id") == "Duelist2"
                    and cand.family_key not in seen_fams
                ):
                    seen_fams.add(cand.family_key)
                    diverse_top.append((cand, r_out))
                    break
        if not any(bool(c.gear_spec.giants_blood) for c, _ in diverse_top):
            for _rk, cand, r_out, _err in p1_results:
                if r_out is not None and bool(cand.gear_spec.giants_blood) and cand.family_key not in seen_fams:
                    seen_fams.add(cand.family_key)
                    diverse_top.append((cand, r_out))
                    break
        if not any(bool(c.use_blink or "blink" in c.spirit_preset) for c, _ in diverse_top):
            for _rk, cand, r_out, _err in p1_results:
                if (
                    r_out is not None
                    and bool(cand.use_blink or "blink" in cand.spirit_preset)
                    and cand.family_key not in seen_fams
                ):
                    seen_fams.add(cand.family_key)
                    diverse_top.append((cand, r_out))
                    break
    assert diverse_top, f"Phase 1 produced 0 legal MAA architectures for tier={t!r}!"

    # ---------------- PHASE 1B: Parallel Axis Sweeps on Top Diverse Anchor ----------------
    # Prefer an EHP-qualified Phase 1 anchor when available so an EHP-failing Mana build NEVER dictates
    # Chase weapon runes / suffixes / Karui lesson across Blood Magic Mageblood families!
    anchor_cand, anchor_res = next(
        ((c, r) for c, r in diverse_top if meets_all_tier_gates(r, t, use_search_margin=True)),
        diverse_top[0],
    )
    anchor_alloc = list(anchor_res["alloc_nodes"])
    axis_evidence: dict[str, list[dict]] = {}

    # 1B-1: 2H Sword Bases x Suffixes x Weapon Runes (fast fixed-tree eval!)
    sword_variants: list[tuple[str, MaaArchCandidate]] = []
    for sb in _MAA_SWORD_BASE_POOL:
        sword_variants.append(
            (
                f"base:{sb}",
                dataclasses.replace(anchor_cand, gear_spec=dataclasses.replace(anchor_cand.gear_spec, sword_base=sb)),
            )
        )
    suf_pool = (
        ("infamy_ruin", "disaster_mastery", "fame_calamity", "fame_fury", "calamity_fury")
        if t == "early"
        else ("berserk_ruin", "berserk_infamy", "berserk_ferocity", "infamy_ruin", "infamy_ferocity", "ruin_ferocity")
    )
    for sf in suf_pool:
        sword_variants.append(
            (
                f"suffix:{sf}",
                dataclasses.replace(
                    anchor_cand, gear_spec=dataclasses.replace(anchor_cand.gear_spec, sword_suffixes=sf)
                ),
            )
        )
    rune_pool = (
        ("iron_iron",)
        if t == "early"
        else (
            ("iron_iron", "saqawal_iron", "fenumus_iron")
            if t == "mid"
            else ("iron_iron", "saqawal_iron", "fenumus_iron", "jiquani_iron")
        )
    )
    for rn in rune_pool:
        sword_variants.append(
            (
                f"rune:{rn}",
                dataclasses.replace(anchor_cand, gear_spec=dataclasses.replace(anchor_cand.gear_spec, weapon_runes=rn)),
            )
        )
    sw_tasks = [(i, t, c, anchor_alloc, anoint_init, False, (3, 1)) for i, (_, c) in enumerate(sword_variants)]
    sw_out: list[tuple[tuple[int, int, float], str, MaaArchCandidate, dict | None, str]] = []
    for idx, rk, r_out, err in pool.map(_sweep_axis_worker, sw_tasks):
        lbl, c = sword_variants[idx]
        sw_out.append((rk, lbl, c, r_out, err))
    axis_evidence["sword_bases_suffixes_runes"] = [
        _compact_eval_summary(r, t, label=lbl, err=e)
        for _, lbl, _, r, e in sorted(sw_out, key=lambda x: x[0], reverse=True)[:12]
    ]
    best_base = max(
        ((rk, c.gear_spec.sword_base) for rk, lbl, c, r, _ in sw_out if lbl.startswith("base:") and r is not None),
        key=lambda x: x[0],
        default=((0, 0, -1e18), anchor_cand.gear_spec.sword_base),
    )[1]
    best_suf = max(
        (
            (rk, c.gear_spec.sword_suffixes)
            for rk, lbl, c, r, _ in sw_out
            if lbl.startswith("suffix:") and r is not None
        ),
        key=lambda x: x[0],
        default=((0, 0, -1e18), anchor_cand.gear_spec.sword_suffixes),
    )[1]
    best_rune = max(
        ((rk, c.gear_spec.weapon_runes) for rk, lbl, c, r, _ in sw_out if lbl.startswith("rune:") and r is not None),
        key=lambda x: x[0],
        default=((0, 0, -1e18), anchor_cand.gear_spec.weapon_runes),
    )[1]

    # 1B-2: Ascendancy Presets + Karui Lessons (`kaom` vs `rakiata` across top-K finalists!) + Spirit/Herald Presets
    asc_spirit_variants: list[tuple[str, MaaArchCandidate, list[str], bool]] = []
    _anchor_ap = _MAA_ASC_PRESETS.get(anchor_cand.asc_preset) or {}
    _FREE_ASC_SUBNODES = frozenset(
        {"62386", "39383", "8478", "49122", "13437", "32805", "46444", "18262", "18378", "49874", "1718", "37"}
    )
    _early_asc_set = (
        {str(n) for n in (early_anchor.get("asc_nodes") or ())} - _FREE_ASC_SUBNODES
        if (t == "mid" and early_anchor is not None)
        else set()
    )
    _mid_respec_lim = M.STAGE_RESPEC_LIMITS.get("Early → Mid")
    _anchor_keep_leaves = {
        str(n)
        for n in anchor_alloc
        if tg.eff_nodes.get(str(n), {}).get("isJewelSocket") or tg.eff_nodes.get(str(n), {}).get("isKeystone")
    }
    for ap_k, ap_d in _MAA_ASC_PRESETS.items():
        ap_nodes_k = ap_d.get("nodes") or ()
        ap_asc_id = str(ap_d.get("asc_id") or v4.resolve_duelist_asc_meta(ap_nodes_k, ap_d)[0])
        ap_extra = v4.compute_asc_extra_passive_pts(ap_nodes_k, ap_asc_id)
        ap_cap = int(M.stage_passive_budget(t, ap_extra))
        alloc_for_ap = anchor_alloc
        rebuild_ap = False
        if len(anchor_alloc) > ap_cap:
            try:
                alloc_for_ap = prune_tree_monotonically(list(anchor_alloc), ap_cap, root, tg, _anchor_keep_leaves)
            except (AssertionError, ValueError):
                rebuild_ap = True
        elif len(anchor_alloc) < ap_cap:
            rebuild_ap = True
        if t == "mid" and early_complete is not None and _mid_respec_lim is not None:
            ap_asc_set = {str(n) for n in ap_nodes_k} - _FREE_ASC_SUBNODES
            _next_complete = (
                set(alloc_for_ap)
                | set(anchor_res.get("weapon_set_1_nodes") or ())
                | set(anchor_res.get("disconnected_nodes") or ())
            ) - {root}
            _tree_rem = len(early_complete - _next_complete)
            _asc_rem = len(_early_asc_set - ap_asc_set)
            if (_tree_rem + _asc_rem) > _mid_respec_lim:
                continue
        asc_spirit_variants.append(
            (f"asc:{ap_k}", dataclasses.replace(anchor_cand, asc_preset=ap_k), alloc_for_ap, rebuild_ap)
        )
    for k_kl, (cand_kl, res_kl) in enumerate(diverse_top[:6]):
        alloc_kl = list(res_kl["alloc_nodes"])
        for kl in ("kaom", "rakiata"):
            lbl_kl = f"lesson:{kl}" if k_kl == 0 else f"lesson_k{k_kl}:{cand_kl.arch_id}:{kl}"
            asc_spirit_variants.append((lbl_kl, dataclasses.replace(cand_kl, karui_lesson=kl), alloc_kl, False))
    for sp_k in _MAA_SPIRIT_PRESETS_BY_TIER[t]:
        asc_spirit_variants.append(
            (f"spirit:{sp_k}", dataclasses.replace(anchor_cand, spirit_preset=sp_k), anchor_alloc, False)
        )
    as_tasks = [
        (i, t, c, al_c, anoint_init, rb_c, (2, 1) if rb_c else (3, 1))
        for i, (_, c, al_c, rb_c) in enumerate(asc_spirit_variants)
    ]
    as_out: list[tuple[tuple[int, int, float], str, MaaArchCandidate, dict | None, str]] = []
    for idx, rk, r_out, err in pool.map(_sweep_axis_worker, as_tasks):
        lbl, c, _, _ = asc_spirit_variants[idx]
        as_out.append((rk, lbl, c, r_out, err))
    axis_evidence["ascendancy_lesson_spirit"] = [
        _compact_eval_summary(r, t, label=lbl, err=e)
        for _, lbl, _, r, e in sorted(as_out, key=lambda x: x[0], reverse=True)
    ]
    best_asc = max(
        ((rk, c.asc_preset) for rk, lbl, c, r, _ in as_out if lbl.startswith("asc:") and r is not None),
        key=lambda x: x[0],
        default=((0, 0, -1e18), anchor_cand.asc_preset),
    )[1]
    best_kl = max(
        ((rk, c.karui_lesson) for rk, lbl, c, r, _ in as_out if lbl.startswith("lesson:") and r is not None),
        key=lambda x: x[0],
        default=((0, 0, -1e18), anchor_cand.karui_lesson),
    )[1]
    best_kl_by_arch: dict[str, tuple[tuple[int, int, float], str]] = {}
    for rk, lbl, c, r, _ in as_out:
        if r is not None and lbl.startswith(("lesson:", "lesson_k")):
            prev_kl = best_kl_by_arch.get(c.arch_id)
            if prev_kl is None or rk > prev_kl[0]:
                best_kl_by_arch[c.arch_id] = (rk, c.karui_lesson)
    best_sp = max(
        ((rk, c.spirit_preset) for rk, lbl, c, r, _ in as_out if lbl.startswith("spirit:") and r is not None),
        key=lambda x: x[0],
        default=((0, 0, -1e18), anchor_cand.spirit_preset),
    )[1]

    # 1B-3: Variable Jewel Socket Counts & Locations (adapted tree rebuild per socket plan!)
    sp_cands = [
        (
            f"sockets:{len(sp)}:{'-'.join(sp)}",
            dataclasses.replace(
                anchor_cand,
                gear_spec=dataclasses.replace(
                    anchor_cand.gear_spec, sword_base=best_base, sword_suffixes=best_suf, weapon_runes=best_rune
                ),
                karui_lesson=best_kl,
                socket_plan=sp,
            ),
        )
        for sp in socket_plans[:8]
    ]
    sp_tasks = [(i, t, c, early_alloc, early_ws1_attach, anoint_init, (3, 1)) for i, (_, c) in enumerate(sp_cands)]
    sp_out: list[tuple[tuple[int, int, float], str, MaaArchCandidate, dict | None, str]] = []
    for idx, rk, r_out, err in pool.map(_screen_arch_worker, sp_tasks):
        lbl, c = sp_cands[idx]
        sp_out.append((rk, lbl, c, r_out, err))
    sp_out.sort(key=lambda x: x[0], reverse=True)
    axis_evidence["variable_jewel_sockets"] = [
        _compact_eval_summary(r, t, label=lbl, err=e) for _, lbl, _, r, e in sp_out
    ]
    best_sock_plan = next((c.socket_plan for _, _, c, r, _ in sp_out if r is not None), default_sockets)
    # Also keep best alternative socket count (e.g., 3 vs 4 sockets on Late/Chase or 1 vs 2 on Early) for Phase 2!
    alt_sock_plan = next(
        (c.socket_plan for _, _, c, r, _ in sp_out if r is not None and len(c.socket_plan) != len(best_sock_plan)),
        None,
    )

    print(
        f"  [{t.upper():5s}] Phase 1 done ({time.time() - t0:.1f}s) | top={anchor_cand.arch_id} "
        f"sword={best_base}/{best_suf}/{best_rune} asc={best_asc} kl={best_kl} sp={best_sp} socks={list(best_sock_plan)}",
        flush=True,
    )

    # Guard against a defensive/sustain-quirk Phase 1B sword base (e.g. Hungering Longsword at -30% DPS)
    # overwriting Greatsword across ALL Phase 2 families: only propagate `best_base` cross-family when its
    # average boss DPS is >= 95% of `Greatsword`'s Phase 1B boss DPS.
    _gs_dps_p1b = next(
        (
            0.5 * (float(r["bossing"]["std_eff_dps_32m"]) + float(r["bossing"]["exp_eff_dps_32m"]))
            for _rk, lbl, _c, r, _e in sw_out
            if lbl == "base:Greatsword" and r is not None
        ),
        0.0,
    )
    _best_base_dps_p1b = next(
        (
            0.5 * (float(r["bossing"]["std_eff_dps_32m"]) + float(r["bossing"]["exp_eff_dps_32m"]))
            for _rk, lbl, _c, r, _e in sw_out
            if lbl == f"base:{best_base}" and r is not None
        ),
        0.0,
    )
    propagate_sword_base = best_base if (_gs_dps_p1b <= 0.0 or _best_base_dps_p1b >= 0.95 * _gs_dps_p1b) else None

    # ---------------- PHASE 2: Top-N Distinct Families Full Tree + 7-Skill Supports + WS Split + Anoint ----------------
    # Deduplicate Phase 2 beam candidates by canonical converged spec BEFORE running expensive Phase 2 polish!
    p2_beam_cands: list[tuple[MaaArchCandidate, list[str] | None]] = []
    seen_p2_sigs: set[str] = set()
    _PROTECTED_UNIQUE_SWORDS = frozenset({"Agnar", "Oro's Sacrifice", "Sable Edge"})
    _PROTECTED_SPIRIT_EXACT = frozenset(
        {
            "db_wb_berserk",
            "db_wb_berserk_vit2",
            "wb_berserk_vit2",
            "hoi_wb_berserk_prec1",
            "dfb_wb_berserk",
            "dfb_wb_berserk_vit2",
        }
    )
    _PROTECTED_SPIRIT_PREFIXES = ("hot_", "hoi_", "blink_", "dfb_", "db_")
    for k_i, (cand0, res0) in enumerate(diverse_top):
        # Adapt sword/lesson/spirit to winning axis choices while preserving each family's unique chassis, sword, & ascendancy!
        _keep_sp0 = (
            cand0.gear_spec.amulet_mode in ("rare_melee_spirit", "beacon_of_azis")
            or cand0.spirit_preset in _PROTECTED_SPIRIT_EXACT
            or cand0.spirit_preset.startswith(_PROTECTED_SPIRIT_PREFIXES)
            or (_MAA_ASC_PRESETS.get(cand0.asc_preset) or {}).get("asc_id") == "Duelist2"
        )
        eff_sp = cand0.spirit_preset if _keep_sp0 else best_sp
        eff_asc = best_asc if (k_i == 0 and "__conviction" not in cand0.arch_id) else cand0.asc_preset
        eff_sock = best_sock_plan if (k_i == 0 and best_sock_plan == cand0.socket_plan) else cand0.socket_plan
        eff_sword_base = (
            cand0.gear_spec.sword_base
            if cand0.gear_spec.sword_base in _PROTECTED_UNIQUE_SWORDS
            else (propagate_sword_base or cand0.gear_spec.sword_base)
        )
        eff_weapon_runes = best_rune
        if t in MAA_WHOLE_BUILD_KNOWN_SUBTOTAL_CAPS_DIV and best_rune != cand0.gear_spec.weapon_runes:
            # Do not overwrite a budget-tight family's runes (e.g. `iron_iron` on Late Berek's Grip) with an
            # expensive Phase 1B rune (e.g. `fenumus_iron`, +7.5 Div) if doing so pushes the build over cap.
            try:
                _gs_chk = dataclasses.replace(
                    cand0.gear_spec, sword_base=eff_sword_base, sword_suffixes=best_suf, weapon_runes=best_rune
                )
                _it_chk = v4s.build_maa_architecture_items(t, _gs_chk, anoint_name=anoint_init)
                _bp_chk = _build_blueprint_for_arch(
                    t, dataclasses.replace(cand0, gear_spec=_gs_chk, asc_preset=eff_asc, spirit_preset=eff_sp)
                )
                _rec_chk = dict(
                    res0,
                    searched_supports=_support_map(_bp_chk),
                    spirit_preset=str(_bp_chk.spirit_preset or ""),
                    heralds=list(_bp_chk.heralds),
                    jewel_summary={"total_price_div": 0.0, "jewels": []},
                )
                _led_chk = build_maa_whole_build_cost_ledger(t, _rec_chk, _it_chk, (), anoint_name=anoint_init)
                if not _led_chk["within_known_budget_gate"]:
                    eff_weapon_runes = cand0.gear_spec.weapon_runes
            except (ValueError, RuntimeError, AssertionError):
                eff_weapon_runes = cand0.gear_spec.weapon_runes
        c_upg = dataclasses.replace(
            cand0,
            gear_spec=dataclasses.replace(
                cand0.gear_spec,
                sword_base=eff_sword_base,
                sword_suffixes=best_suf,
                weapon_runes=eff_weapon_runes,
            ),
            asc_preset=eff_asc,
            karui_lesson=(best_kl_by_arch[cand0.arch_id][1] if cand0.arch_id in best_kl_by_arch else best_kl),
            spirit_preset=eff_sp,
            socket_plan=eff_sock,
        )
        p2_sig = json.dumps(
            {
                "gear_spec": c_upg.gear_spec.to_dict(),
                "asc_preset": c_upg.asc_preset,
                "karui_lesson": c_upg.karui_lesson,
                "spirit_preset": c_upg.spirit_preset,
                "socket_plan": list(c_upg.socket_plan),
                "use_blink": bool(c_upg.use_blink),
                "use_defiance_banner": bool(c_upg.use_defiance_banner),
                "use_echoing_strikes": bool(c_upg.use_echoing_strikes),
                "use_shock_and_awe": bool(c_upg.use_shock_and_awe),
                "use_slicing_winds": bool(c_upg.use_slicing_winds),
            },
            sort_keys=True,
        )
        if p2_sig in seen_p2_sigs:
            continue
        seen_p2_sigs.add(p2_sig)
        _res0_alloc: list[str] | None = list(res0["alloc_nodes"])
        _upg_ap = _MAA_ASC_PRESETS.get(eff_asc) or {}
        _upg_cap = int(
            M.stage_passive_budget(
                t,
                v4.compute_asc_extra_passive_pts(
                    _upg_ap.get("nodes") or (),
                    str(_upg_ap.get("asc_id") or "Duelist1"),
                ),
            )
        )
        if len(_res0_alloc) > _upg_cap:
            _keep_p2 = {
                str(n)
                for n in _res0_alloc
                if tg.eff_nodes.get(str(n), {}).get("isJewelSocket") or tg.eff_nodes.get(str(n), {}).get("isKeystone")
            }
            try:
                _res0_alloc = prune_tree_monotonically(_res0_alloc, _upg_cap, root, tg, _keep_p2)
            except (AssertionError, ValueError):
                _res0_alloc = None
        elif len(_res0_alloc) < _upg_cap:
            # Knight (118/121) -> MAA (119/122): rebuild so MAA isn't left 1 point short.
            _res0_alloc = None
        p2_beam_cands.append((c_upg, _res0_alloc))

    # If variable socket search found a winning different socket plan (or alt count), add it into Phase 2 beam too!
    for sp_cand_lbl, sp_cand_obj, sp_res in (
        (lbl, c, r) for _, lbl, c, r, _ in sp_out if r is not None and c.socket_plan in (best_sock_plan, alt_sock_plan)
    ):
        if all(
            c.socket_plan != sp_cand_obj.socket_plan or c.family_key != sp_cand_obj.family_key for c, _ in p2_beam_cands
        ):
            p2_beam_cands.append(
                (
                    dataclasses.replace(
                        sp_cand_obj,
                        arch_id=f"{sp_cand_obj.arch_id}__{len(sp_cand_obj.socket_plan)}js",
                        family_key=f"{sp_cand_obj.family_key}_{len(sp_cand_obj.socket_plan)}js",
                    ),
                    list(sp_res["alloc_nodes"]),
                )
            )
            if len(p2_beam_cands) >= phase2_beam + 2:
                break

    p2_finished: list[dict] = []
    for c_p2, seed_alloc in p2_beam_cands:
        try:
            items_p2 = v4s.build_maa_architecture_items(t, c_p2.gear_spec, anoint_name=anoint_init)
            bp_p2 = _build_blueprint_for_arch(t, c_p2)
            if seed_alloc is None:
                _r_rb = v4.simulate_v3_build_tier(
                    bp_p2,
                    t,
                    fixed_jewel_sockets=list(c_p2.socket_plan),
                    ws2_nodes_override=[],
                    ws1_nodes_override=[],
                    items_override=items_p2,
                    amulet_anoint=anoint_init,
                    tree_opt_rounds=(3, 1),
                )
                seed_alloc = list(_r_rb["alloc_nodes"])
            # 2a. Multi-pass Attribute-clean tree polish
            opt_alloc, _ = _optimize_maa_tier_tree(
                t,
                bp_p2,
                seed_alloc,
                items_p2,
                tg,
                pool,
                root=root,
                amulet_anoint=anoint_init,
                prior_complete=early_complete,
                max_removals=max_rem_mid,
                extra_protected=early_ws1_attach,
                max_passes=tree_passes,
            )
            # 2b. Full legality-verified support search (with sustaining Spirit preset fallback if Phase 1B
            #     Spirit preset lacks Vitality/Clarity for this family's sustain mode!)
            _p2_sp_fallbacks = (
                (
                    (bp_p2.spirit_preset, "hob_wb_vit1", "hob_berserk_vit2", "hob_attr_vit2", "hob_vit2", "vit2")
                    if t == "early"
                    else (bp_p2.spirit_preset, "hob_wb_vit1", "hob_berserk_vit2", "hob_vit2", "vit2")
                )
                if c_p2.gear_spec.sustain_mode in ("blood_magic", "passive_bm")
                else (bp_p2.spirit_preset, "hob_wb_clarity1", "hob_clarity1_vit1", "hob_wb_vit1", "clarity1_vit1")
            )
            win_sups = None
            _last_sup_exc: Exception | None = None
            _sb_try_order = (bp_p2.use_sandblast, False) if bp_p2.use_sandblast else (False,)
            for _sb_try in _sb_try_order:
                for _sp_try in dict.fromkeys(_p2_sp_fallbacks):
                    if not _sp_try:
                        continue
                    bp_sp_try = _apply_spirit_preset_to_bp(bp_p2, _sp_try, use_sandblast=_sb_try)
                    try:
                        win_sups, _ = search_maa_supports(
                            t,
                            bp_sp_try,
                            opt_alloc,
                            ws2_nodes=[],
                            ws1_nodes=[],
                            items_override=items_p2,
                            amulet_anoint=anoint_init,
                            max_lineage_price_div=_remaining_lineage_budget_div(
                                t, None, bp_sp_try, items_p2, anoint_init
                            ),
                            pool=pool,
                        )
                        bp_p2 = bp_sp_try
                        break
                    except (ValueError, RuntimeError, AssertionError) as _exc_s:
                        _last_sup_exc = _exc_s
                if win_sups is not None:
                    break
            if win_sups is None and c_p2.gear_spec.sustain_mode in ("blood_magic", "passive_bm"):
                # Coordinate descent can fail when initial 1.2x-cost supports are jointly unsustaining; retry once from
                # a low-cost Efficiency II seed so search_maa_supports starts feasible and optimizes upward.
                _eff_wc = ("Combo Finisher II", "Burgeon II", "Close Combat II", "Efficiency II")
                _eff_cyc = ("Magnified Area II", "Momentum", "Mobility", "Efficiency II")
                _eff_icry = ("Cooldown Recovery II", "Raging Cry", "Efficiency II")
                for _sp_try in dict.fromkeys(("hob_vit2", "vit2", "hob_berserk_vit2", bp_p2.spirit_preset)):
                    if not _sp_try:
                        continue
                    bp_eff_try = _apply_spirit_preset_to_bp(
                        bp_p2,
                        _sp_try,
                        use_sandblast=False,
                        wc_supports=_eff_wc,
                        cyc_supports=_eff_cyc,
                        icry_supports=_eff_icry,
                    )
                    try:
                        win_sups, _ = search_maa_supports(
                            t,
                            bp_eff_try,
                            opt_alloc,
                            ws2_nodes=[],
                            ws1_nodes=[],
                            items_override=items_p2,
                            amulet_anoint=anoint_init,
                            max_lineage_price_div=_remaining_lineage_budget_div(
                                t, None, bp_eff_try, items_p2, anoint_init
                            ),
                            pool=pool,
                        )
                        bp_p2 = bp_eff_try
                        break
                    except (ValueError, RuntimeError, AssertionError) as _exc_s:
                        _last_sup_exc = _exc_s
            if win_sups is None:
                raise (_last_sup_exc or RuntimeError(f"Phase 2 support search failed for {c_p2.arch_id}"))
            bp_p2 = dataclasses.replace(
                bp_p2,
                wc_supports=win_sups["Worldcutter"],
                sb_supports=win_sups["Sandblast"],
                bb_supports=win_sups["Bloodied Blade"],
                ss_supports=win_sups["Sand Scour"],
                wb_supports=win_sups["War Banner"],
                cyc_supports=win_sups.get("Cyclone", bp_p2.cyc_supports),
                icry_supports=win_sups.get("Infernal Cry", bp_p2.icry_supports),
                chase_use_atalui=("Atalui's Bloodletting" in win_sups["Worldcutter"]),
            )
            # 2c. Legal WS1/WS2 split search
            must_ws1: Iterable[str] = ()
            must_ws2: Iterable[str] = ()
            if t == "early":
                ws_sizes: tuple[int, ...] = (6, 8, 10)
            elif t == "mid" and early_anchor is not None:
                e_ws1 = list(early_anchor["weapon_set_1_nodes"])
                e_ws2 = list(early_anchor["weapon_set_2_nodes"])
                ws_sizes = tuple(sorted({len(e_ws1), min(12, len(e_ws1) + 2)}))
                must_ws1 = e_ws1
                must_ws2 = e_ws2
            else:
                ws_sizes = (8, 10, 12)
            ws1, ws2, res_ws = _optimize_ws_split(
                t,
                bp_p2,
                opt_alloc,
                items_p2,
                tg,
                pool,
                root=root,
                amulet_anoint=anoint_init,
                candidate_sizes=ws_sizes,
                must_include_ws1=must_ws1,
                must_include_ws2=must_ws2,
                prior_complete=early_complete,
                max_removals=max_rem_mid,
            )
            # 2d. Amulet Anoint search across ALL endgame tiers (including cheap verified Liquid Emotions on Early <= 5D!)
            _p2_an_cap: float | None = None
            _known_cap_p2_an = MAA_WHOLE_BUILD_KNOWN_SUBTOTAL_CAPS_DIV.get(t)
            if _known_cap_p2_an is not None:
                try:
                    _pre_an_p2_rec = dict(
                        res_ws,
                        searched_supports=_support_map(bp_p2),
                        spirit_preset=str(bp_p2.spirit_preset or ""),
                        heralds=list(bp_p2.heralds),
                        jewel_summary={"total_price_div": 0.0, "jewels": []},
                    )
                    _pre_an_p2_led = build_maa_whole_build_cost_ledger(
                        t, _pre_an_p2_rec, items_p2, (), anoint_name=anoint_init
                    )
                    _non_an_p2 = float(_pre_an_p2_led["combined_known_subtotal_div"]) - float(
                        _pre_an_p2_led["verified_snapshot_breakdown"]["anoint_div"]
                    )
                    # Reserve modest headroom for Phase 3 rare jewels so expensive anoints never bust the stage cap.
                    _p2_an_cap = max(0.05, round(_known_cap_p2_an - _non_an_p2 - (0.50 if t == "early" else 0.35), 2))
                except (ValueError, RuntimeError, KeyError):
                    _p2_an_cap = None
            try:
                win_anoint, res_p2 = _search_maa_anoint(
                    t, bp_p2, opt_alloc, ws2, ws1, items_p2, pool, max_anoint_price_div=_p2_an_cap
                )
            except (ValueError, RuntimeError, AssertionError):
                if t == "early":
                    win_anoint = ""
                    res_p2 = res_ws
                else:
                    win_anoint, res_p2 = _search_maa_anoint(t, bp_p2, opt_alloc, ws2, ws1, items_p2, pool)
            p2_finished.append(
                {
                    "cand": c_p2,
                    "bp": bp_p2,
                    "items": items_p2,
                    "alloc": opt_alloc,
                    "ws1": ws1,
                    "ws2": ws2,
                    "anoint": win_anoint,
                    "res": res_p2,
                    "rk": _eval_rank_key(res_p2, t),
                }
            )
        except (ValueError, AssertionError, RuntimeError) as exc:
            p2_finished.append({"cand": c_p2, "res": None, "rk": (0, 0, -1e18), "err": str(exc)})

    known_cap_p2 = MAA_WHOLE_BUILD_KNOWN_SUBTOTAL_CAPS_DIV.get(t)
    for x in p2_finished:
        if x.get("res") is None or known_cap_p2 is None:
            x["p2_budget_ok"] = 1 if x.get("res") is not None else 0
            continue
        _p2_rec = dict(
            x["res"],
            searched_supports=_support_map(x["bp"]),
            spirit_preset=str(x["bp"].spirit_preset or ""),
            heralds=list(x["bp"].heralds),
            jewel_summary={"total_price_div": 0.0, "jewels": []},
        )
        try:
            _p2_led = build_maa_whole_build_cost_ledger(t, _p2_rec, x["items"], (), anoint_name=x["anoint"])
            x["p2_budget_ok"] = 1 if _p2_led["within_known_budget_gate"] else 0
        except ValueError as exc:
            x["p2_budget_ok"] = 0
            x["p2_budget_err"] = str(exc)

    p2_finished.sort(key=_phase2_rank_key, reverse=True)
    p2_evidence = [
        {
            **_compact_eval_summary(x.get("res"), t, label=x["cand"].arch_id, err=x.get("err", "")),
            **({"budget_err": x["p2_budget_err"]} if x.get("p2_budget_err") else {}),
        }
        for x in p2_finished
    ]

    # Retain top `phase3_beam` GENUINELY DISTINCT finalists for full 9-family jewel optimization!
    # Deduplicate BOTH by family_key AND by canonical converged loadout signature (so identical
    # `evboots`/`vit2_evboots` loadouts never occupy two Phase 3 slots; backfill diverse finalists!).
    p3_finalists: list[dict] = []
    seen_p3_fams: set[str] = set()
    seen_p3_sigs: set[str] = set()
    for x in p2_finished:
        if x.get("res") is None:
            continue
        fk = x["cand"].family_key
        eff_sig = json.dumps(
            {
                "gear_spec": x["cand"].gear_spec.to_dict(),
                "asc_preset": x["cand"].asc_preset,
                "karui_lesson": x["cand"].karui_lesson,
                "spirit_preset": x["bp"].spirit_preset,
                "alloc": list(x["alloc"]),
                "anoint": x["anoint"],
                "use_blink": bool(x["bp"].use_blink),
                "use_defiance_banner": bool(x["bp"].use_defiance_banner),
                "use_echoing_strikes": bool(x["bp"].use_echoing_strikes),
                "use_shock_and_awe": bool(x["bp"].use_shock_and_awe),
                "use_slicing_winds": bool(x["bp"].use_slicing_winds),
            },
            sort_keys=True,
        )
        if fk in seen_p3_fams or eff_sig in seen_p3_sigs:
            continue
        seen_p3_fams.add(fk)
        seen_p3_sigs.add(eff_sig)
        p3_finalists.append(x)
        if len(p3_finalists) >= phase3_beam:
            break
    # Guarantee at least 1 rare-Ring2 AND (on Late/Chase) at least 1 Berek's Grip finalist enter Phase 3!
    if all(x["cand"].gear_spec.ring2_mode == "bereks_grip" for x in p3_finalists):
        for x in p2_finished:
            if x.get("res") is None or x["cand"].gear_spec.ring2_mode == "bereks_grip":
                continue
            fk = x["cand"].family_key
            if fk not in seen_p3_fams:
                seen_p3_fams.add(fk)
                p3_finalists.append(x)
                break
    if t in ("mid", "late", "chase") and all(x["cand"].gear_spec.ring2_mode != "bereks_grip" for x in p3_finalists):
        for x in p2_finished:
            if x.get("res") is None or x["cand"].gear_spec.ring2_mode != "bereks_grip":
                continue
            fk = x["cand"].family_key
            if fk not in seen_p3_fams:
                seen_p3_fams.add(fk)
                p3_finalists.append(x)
                break
    if t in ("late", "chase"):
        # Reserve >= 1 Knight, >= 1 Giant's Blood, and >= 1 Blink/flashy finalist in Phase 3 for fair fun_comfort comparison.
        _p3_quotas = (
            lambda x: (_MAA_ASC_PRESETS.get(x["cand"].asc_preset) or {}).get("asc_id") == "Duelist2",
            lambda x: bool(x["cand"].gear_spec.giants_blood),
            lambda x: bool(
                x["bp"].use_blink
                or "blink" in str(x["bp"].spirit_preset or "")
                or x["bp"].use_echoing_strikes
                or x["bp"].use_shock_and_awe
                or x["bp"].use_slicing_winds
                or x["bp"].use_defiance_banner
            ),
        )
        for _pred in _p3_quotas:
            if any(_pred(x) for x in p3_finalists):
                continue
            for x in p2_finished:
                if x.get("res") is None or not _pred(x):
                    continue
                fk = x["cand"].family_key
                if fk not in seen_p3_fams:
                    seen_p3_fams.add(fk)
                    p3_finalists.append(x)
                    break
    assert p3_finalists, f"Phase 2 produced 0 legal MAA finalists for tier={t!r}!"

    print(
        f"  [{t.upper():5s}] Phase 2 done ({time.time() - t0:.1f}s) | finalists={[x['cand'].arch_id for x in p3_finalists]}",
        flush=True,
    )

    # ---------------- PHASE 3: Top-N Diverse Finalists Full 9-Family Jewels + Polish + Special Variants ----------------
    p3_results: list[tuple[tuple[int, int, float], dict, dict]] = []
    p3_evidence: list[dict] = []
    j_evals = jewel_evals if jewel_evals is not None else (16 if t in ("early", "mid") else 22)

    for fin in p3_finalists:
        c_f: MaaArchCandidate = fin["cand"]
        bp_f: v4.V3Blueprint = fin["bp"]
        items_f: list[v4.v2_mod.LiteralItem] = fin["items"]
        alloc_f: list[str] = fin["alloc"]
        ws1_f: list[str] = fin["ws1"]
        ws2_f: list[str] = fin["ws2"]
        anoint_f: str = fin["anoint"]
        try:
            opt_j: MAAJewelOptimizationResult | None = None
            j_err_msg = ""
            # Unified whole-build budget: allocate all remaining known-subtotal headroom to jewels (no rigid sub-cap!).
            eff_j_subcap_p3: float | None = None
            known_cap_j_p3 = MAA_WHOLE_BUILD_KNOWN_SUBTOTAL_CAPS_DIV.get(t)
            if known_cap_j_p3 is not None and fin.get("res") is not None:
                _pre_j_rec = dict(
                    fin["res"],
                    searched_supports=_support_map(bp_f),
                    spirit_preset=str(bp_f.spirit_preset or ""),
                    heralds=list(bp_f.heralds),
                    jewel_summary={"total_price_div": 0.0, "jewels": []},
                )
                _pre_j_led = build_maa_whole_build_cost_ledger(t, _pre_j_rec, items_f, (), anoint_name=anoint_f)
                eff_j_subcap_p3 = compute_maa_remaining_budget_div(
                    t, float(_pre_j_led["verified_snapshot_div"]), reserve_margin_div=(0.55 if t == "late" else 0.12)
                )
            try:
                opt_j = optimize_maa_jewels(
                    t,
                    bp_f,
                    alloc_f,
                    items_override=items_f,
                    ws2_nodes=ws2_f,
                    ws1_nodes=ws1_f,
                    prior_stage_nodes=(
                        early_anchor["alloc_nodes"] if (t == "mid" and early_anchor is not None) else None
                    ),
                    prior_disconnected_nodes=(
                        early_anchor.get("disconnected_nodes") if (t == "mid" and early_anchor is not None) else None
                    ),
                    prior_ws1_nodes=(
                        early_anchor["weapon_set_1_nodes"] if (t == "mid" and early_anchor is not None) else None
                    ),
                    respec_transition=("Early → Mid" if (t == "mid" and early_anchor is not None) else None),
                    amulet_anoint=anoint_f,
                    allow_disconnected=False,
                    max_evals=j_evals,
                    enforce_survivability_floors=True,
                    max_total_jewel_price_div=eff_j_subcap_p3,
                    pool=pool,
                )
            except (ValueError, RuntimeError, AssertionError) as exc_j:
                j_err_msg = str(exc_j)
                opt_j = None

            # Preserve the ACTUAL eligible Phase 2 incumbent with its original loadout (NO synthesized substitute!)
            # through Phase 3 — including when Phase 3 jewel search throws or degrades rank!
            p2_inc_res = fin.get("res")
            p2_inc_eligible = False
            p2_inc_inelig_reason = ""
            if p2_inc_res is not None:
                try:
                    p2_rep = v4.simulate_v3_build_tier(
                        bp_f,
                        t,
                        fixed_alloc_nodes=alloc_f,
                        ws2_nodes_override=ws2_f,
                        ws1_nodes_override=ws1_f,
                        items_override=items_f,
                        jewel_loadout=None,
                        disconnected_nodes=(),
                        amulet_anoint=anoint_f,
                        enforce_price_cap=False,
                    )
                    if meets_all_tier_gates(p2_rep, t, use_search_margin=True):
                        p2_inc_res = p2_rep
                        p2_inc_eligible = True
                    else:
                        p2_inc_inelig_reason = _tier_gate_failure_reason(p2_rep, t, use_search_margin=True)
                except (ValueError, AssertionError) as exc_p2:
                    p2_inc_inelig_reason = str(exc_p2)

            if opt_j is not None:
                res_f = opt_j.sim_result
                win_jwls_f = opt_j.winning_jewels
                win_disc_f = opt_j.disconnected_nodes
                win_jprice_f = opt_j.total_price_div
                j_fam_best = dict(opt_j.family_best_scores)
                if (
                    p2_inc_eligible
                    and p2_inc_res is not None
                    and _eval_rank_key(p2_inc_res, t) > _eval_rank_key(res_f, t)
                ):
                    res_f = p2_inc_res
                    win_jwls_f = ()
                    win_disc_f = ()
                    win_jprice_f = float((p2_inc_res.get("jewel_summary") or {}).get("total_price_div", 0.0))
            elif p2_inc_eligible and p2_inc_res is not None:
                res_f = p2_inc_res
                win_jwls_f = ()
                win_disc_f = ()
                win_jprice_f = float((p2_inc_res.get("jewel_summary") or {}).get("total_price_div", 0.0))
                j_fam_best = {"p2_incumbent_preserved_note": j_err_msg}
            else:
                raise RuntimeError(
                    f"Phase 3 jewel search failed ({j_err_msg}) and original Phase 2 incumbent was ineligible ({p2_inc_inelig_reason})"
                )
            # Post-jewel 7-skill support polish (with Late Lineage headroom from unified whole-build budget)
            win_sups2, res_sup2 = search_maa_supports(
                t,
                bp_f,
                res_f["alloc_nodes"],
                ws2_nodes=ws2_f,
                ws1_nodes=ws1_f,
                items_override=items_f,
                jewel_loadout=win_jwls_f,
                disconnected_nodes=win_disc_f,
                amulet_anoint=anoint_f,
                max_lineage_price_div=_remaining_lineage_budget_div(t, res_f, bp_f, items_f, anoint_f),
                pool=pool,
            )
            if _eval_rank_key(res_sup2, t) > _eval_rank_key(res_f, t) and meets_all_tier_gates(
                res_sup2, t, use_search_margin=True
            ):
                bp_f = dataclasses.replace(
                    bp_f,
                    wc_supports=win_sups2["Worldcutter"],
                    sb_supports=win_sups2["Sandblast"],
                    bb_supports=win_sups2["Bloodied Blade"],
                    ss_supports=win_sups2["Sand Scour"],
                    wb_supports=win_sups2["War Banner"],
                    cyc_supports=win_sups2.get("Cyclone", bp_f.cyc_supports),
                    icry_supports=win_sups2.get("Infernal Cry", bp_f.icry_supports),
                    chase_use_atalui=("Atalui's Bloodletting" in win_sups2["Worldcutter"]),
                )
                res_f = res_sup2
            # Post-jewel anoint polish across ALL endgame tiers (budget-aware: never push a legal finalist over cap!)
            _p3_an_cap: float | None = None
            _known_cap_p3_an = MAA_WHOLE_BUILD_KNOWN_SUBTOTAL_CAPS_DIV.get(t)
            _pre_an_p3_rec = dict(
                res_f,
                searched_supports=_support_map(bp_f),
                bc_supports=list(bp_f.bc_supports or ()),
                rd_supports=list(bp_f.rd_supports or ()),
                spirit_preset=str(bp_f.spirit_preset or ""),
                heralds=list(bp_f.heralds),
            )
            _pre_an_p3_led = build_maa_whole_build_cost_ledger(t, _pre_an_p3_rec, items_f, (), anoint_name=anoint_f)
            if _known_cap_p3_an is not None:
                _non_an_p3 = float(_pre_an_p3_led["combined_known_subtotal_div"]) - float(
                    _pre_an_p3_led["verified_snapshot_breakdown"]["anoint_div"]
                )
                _p3_an_cap = max(0.05, round(_known_cap_p3_an - _non_an_p3 - 0.02, 2))
            try:
                win_an2, res_an2 = _search_maa_anoint(
                    t,
                    bp_f,
                    res_f["alloc_nodes"],
                    ws2_f,
                    ws1_f,
                    items_f,
                    pool,
                    jewel_loadout=win_jwls_f,
                    disconnected_nodes=win_disc_f,
                    max_anoint_price_div=_p3_an_cap,
                )
                if meets_all_tier_gates(res_an2, t, use_search_margin=True):
                    _post_an_p3_rec = dict(
                        res_an2,
                        searched_supports=_support_map(bp_f),
                        bc_supports=list(bp_f.bc_supports or ()),
                        rd_supports=list(bp_f.rd_supports or ()),
                        spirit_preset=str(bp_f.spirit_preset or ""),
                        heralds=list(bp_f.heralds),
                    )
                    _post_an_p3_led = build_maa_whole_build_cost_ledger(
                        t, _post_an_p3_rec, items_f, (), anoint_name=win_an2
                    )
                    if _post_an_p3_led["within_known_budget_gate"] and (
                        (not _pre_an_p3_led["within_known_budget_gate"])
                        or _eval_rank_key(res_an2, t) > _eval_rank_key(res_f, t)
                    ):
                        anoint_f = win_an2
                        res_f = res_an2
            except (ValueError, RuntimeError, AssertionError):
                pass

            # Special variants evaluation hook (adapted search, finalized #27 audit, strict separation + budget gate!)
            res_f["searched_supports"] = {
                "Worldcutter": list(bp_f.wc_supports or ()),
                "Cyclone": list(bp_f.cyc_supports or ()),
                "Infernal Cry": list(bp_f.icry_supports or ()),
                "War Banner": list(bp_f.wb_supports or ()),
                "Sandblast": list(bp_f.sb_supports or ()),
                "Bloodied Blade": list(bp_f.bb_supports or ()),
                "Sand Scour": list(bp_f.ss_supports or ()),
            }
            res_f["spirit_preset"] = str(bp_f.spirit_preset or "")
            res_f["heralds"] = list(bp_f.heralds)
            res_f["cyc_supports"] = list(bp_f.cyc_supports or ())
            res_f["icry_supports"] = list(bp_f.icry_supports or ())
            res_f["rd_supports"] = list(bp_f.rd_supports or ())
            known_cap_p3 = MAA_WHOLE_BUILD_KNOWN_SUBTOTAL_CAPS_DIV.get(t)
            pre_sv_p3 = build_maa_whole_build_cost_ledger(t, res_f, items_f, (), anoint_name=anoint_f)
            sv_budget_p3 = (
                max(0.0, round(known_cap_p3 - pre_sv_p3["combined_known_subtotal_div"] + 0.12, 2))
                if known_cap_p3 is not None
                else stage_budget_div
            )
            _items_sv, bp_sv, res_sv, adopted_sv, sv_report = _evaluate_special_variants_hook(
                t,
                bp_f,
                res_f["alloc_nodes"],
                ws2_f,
                ws1_f,
                items_f,
                win_jwls_f,
                win_disc_f,
                anoint_f,
                res_f,
                stage_budget_div=sv_budget_p3,
            )
            if adopted_sv and known_cap_p3 is not None:
                res_sv["searched_supports"] = dict(res_f["searched_supports"])
                res_sv["spirit_preset"] = str(bp_sv.spirit_preset or "")
                res_sv["heralds"] = list(bp_sv.heralds)
                post_sv_p3 = build_maa_whole_build_cost_ledger(t, res_sv, _items_sv, adopted_sv, anoint_name=anoint_f)
                if not post_sv_p3["within_known_budget_gate"]:
                    _items_sv, bp_sv, res_sv, adopted_sv = items_f, bp_f, res_f, []
                    sv_report["budget_gate_rejection"] = (
                        f"Phase 3 rejected special variant(s): combined_known_subtotal_div="
                        f"{post_sv_p3['combined_known_subtotal_div']} > cap={known_cap_p3}"
                    )
            # Independently verify opposite Karui Lesson (`kaom` <-> `rakiata`) on this polished Phase 3 finalist
            _alt_kl = "rakiata" if bp_sv.karui_lesson == "kaom" else "kaom"
            try:
                _bp_kl_alt = dataclasses.replace(bp_sv, karui_lesson=_alt_kl)
                _res_kl_alt = v4.simulate_v3_build_tier(
                    _bp_kl_alt,
                    t,
                    fixed_alloc_nodes=res_sv["alloc_nodes"],
                    travel_allocs_override=res_sv.get("travel_allocs"),
                    ws2_nodes_override=ws2_f,
                    ws1_nodes_override=ws1_f,
                    items_override=_items_sv,
                    jewel_loadout=win_jwls_f,
                    disconnected_nodes=win_disc_f,
                    amulet_anoint=anoint_f,
                    enforce_price_cap=True,
                )
                if _eval_rank_key(_res_kl_alt, t) > _eval_rank_key(res_sv, t):
                    bp_sv = _bp_kl_alt
                    res_sv = _res_kl_alt
            except (ValueError, RuntimeError, AssertionError):
                pass
            c_final = dataclasses.replace(
                c_f,
                karui_lesson=bp_sv.karui_lesson,
                spirit_preset=bp_sv.spirit_preset,
                gear_spec=dataclasses.replace(c_f.gear_spec, special_variants=tuple(adopted_sv)),
            )
            res_sv["gear_spec"] = c_final.gear_spec.to_dict()
            res_sv["arch_id"] = c_final.arch_id
            res_sv["asc_preset"] = c_final.asc_preset
            res_sv["karui_lesson"] = c_final.karui_lesson
            res_sv["spirit_preset"] = bp_sv.spirit_preset
            res_sv["heralds"] = list(bp_sv.heralds)
            res_sv["defensive_style"] = bp_sv.defensive_style
            res_sv["formative_years"] = bp_sv.formative_years
            res_sv["searched_supports"] = dict(res_f["searched_supports"])
            res_sv["cyc_supports"] = list(bp_sv.cyc_supports or ())
            res_sv["icry_supports"] = list(bp_sv.icry_supports or ())
            res_sv["rd_supports"] = list(bp_sv.rd_supports or ())
            res_sv["jewel_family_best_scores"] = dict(j_fam_best)

            p3_ledger = build_maa_whole_build_cost_ledger(t, res_sv, _items_sv, adopted_sv, anoint_name=anoint_f)
            row_p3 = _compact_eval_summary(res_sv, t, label=c_final.arch_id)
            row_p3["anoint"] = res_sv.get("anoint_name", "")
            row_p3["jewel_price_div"] = round(win_jprice_f, 2)
            row_p3["known_subtotal_div"] = p3_ledger["combined_known_subtotal_div"]
            row_p3["within_known_budget_gate"] = p3_ledger["within_known_budget_gate"]
            row_p3["special_variants_adopted"] = [a["variant_id"] for a in adopted_sv]
            p3_evidence.append(row_p3)
            rk_p3 = _eval_rank_key(res_sv, t)
            rk_p3_budget = (rk_p3[0], 1 if p3_ledger["within_known_budget_gate"] else 0, rk_p3[1], rk_p3[2])
            p3_results.append(
                (
                    rk_p3_budget,
                    res_sv,
                    sv_report,
                    bp_sv,
                    _items_sv,
                    list(win_jwls_f),
                    list(win_disc_f),
                    ws1_f,
                    ws2_f,
                    anoint_f,
                )
            )
        except (ValueError, AssertionError, RuntimeError) as exc:
            p3_evidence.append(_compact_eval_summary(None, t, label=c_f.arch_id, err=str(exc)))

    assert p3_results, (
        f"Phase 3 produced 0 legal MAA winners for tier={t!r}! "
        f"p3_evidence={p3_evidence} "
        f"p2_summary={[(x['cand'].arch_id, x.get('p2_budget_ok'), x.get('res') is not None, (x.get('err') or x.get('p2_budget_err', ''))[:120]) for x in p2_finished]}"
    )
    p3_results.sort(key=lambda x: (x[0], x[1].get("arch_id", "")), reverse=True)
    _, winner, winner_sv_report, *_ = p3_results[0]
    # Also retain the best budget-passing Phase 3 finalist with the OPPOSITE ring2_mode so simple refinement
    # can fairly compare Berek's Grip vs rare Ring2 (+ Blade Conduit / Sniper's Mark + Sand Scour)!
    win_r2_mode = str((winner.get("gear_spec") or {}).get("ring2_mode", "rare"))
    alt_finalist: dict | None = None
    for rk_alt, res_alt, sv_alt, *_ in p3_results[1:]:
        alt_r2_mode = str((res_alt.get("gear_spec") or {}).get("ring2_mode", "rare"))
        if (
            alt_r2_mode != win_r2_mode
            and rk_alt[0] == 1
            and rk_alt[1] == 1
            and meets_ehp_qualification(res_alt, t, use_search_margin=False)
        ):
            alt_finalist = dict(res_alt)
            alt_finalist["search_evidence"] = {
                "objective_weights": dict(MAA_OBJECTIVE_WEIGHTS),
                "pob_ehp_floors": dict(MAA_POB_EHP_FLOORS),
                "incumbent_on_corrected_engine": incumbent_baseline,
                "phase1_chassis_screen": p1_evidence,
                "phase1b_axis_sweeps": axis_evidence,
                "phase2_distinct_families": p2_evidence,
                "phase3_diverse_finalists": p3_evidence,
                "special_variants": sv_alt,
                "limitations": [],
            }
            break
    if alt_finalist is None and t == "late":
        # If the best opposite-ring2 finalist only failed Phase 3 budget due to pre-refinement jewels, still pass it to
        # `refine_tier_simple_playstyle_and_aoe` which re-runs a strict budget-capped jewel search & enforces the 15D gate!
        for rk_alt, res_alt, sv_alt, *_ in p3_results[1:]:
            alt_r2_mode = str((res_alt.get("gear_spec") or {}).get("ring2_mode", "rare"))
            if (
                alt_r2_mode != win_r2_mode
                and rk_alt[0] == 1
                and meets_ehp_qualification(res_alt, t, use_search_margin=False)
            ):
                alt_finalist = dict(res_alt)
                alt_finalist["search_evidence"] = {
                    "objective_weights": dict(MAA_OBJECTIVE_WEIGHTS),
                    "pob_ehp_floors": dict(MAA_POB_EHP_FLOORS),
                    "incumbent_on_corrected_engine": incumbent_baseline,
                    "phase1_chassis_screen": p1_evidence,
                    "phase1b_axis_sweeps": axis_evidence,
                    "phase2_distinct_families": p2_evidence,
                    "phase3_diverse_finalists": p3_evidence,
                    "special_variants": sv_alt,
                    "limitations": [],
                }
                break
    assert_survivability_floors_met(winner, t)
    if t in MAA_POB_EHP_FLOORS and not meets_ehp_qualification(winner, t, use_search_margin=False):
        raise ValueError(
            f"Finalist PoB2 TotalEHP qualification failed for tier={t!r}: "
            f"pob_total_ehp_est={winner['defenses'].get('pob_total_ehp_est', 0.0):.2f} vs floor {MAA_POB_EHP_FLOORS[t]:.0f}"
        )

    winner["search_evidence"] = {
        "objective_weights": dict(MAA_OBJECTIVE_WEIGHTS),
        "pob_ehp_floors": dict(MAA_POB_EHP_FLOORS),
        "incumbent_on_corrected_engine": incumbent_baseline,
        "phase1_chassis_screen": p1_evidence,
        "phase1b_axis_sweeps": axis_evidence,
        "phase2_distinct_families": p2_evidence,
        "phase3_diverse_finalists": p3_evidence,
        "special_variants": winner_sv_report,
        "limitations": [
            "Priority-1 local datamines (data/poe2db_1.0/) do not specify gold refund cost for moving an already-allocated passive between shared/ws1/ws2; ws_reassignments are reported separately and minimized (0 across Acts 1-6).",
            "Expedition & Standard Boss objectives are equally weighted (50% Std 50/30 + 50% Exp 75/50) with 0 Expedition Boons / 0 Seven Pillars.",
            "Clear DPS models Level 82 clear monster Armour=5375 and Evasion=941 (`core.mechanics.monster_stats(82, profile='clear')`). Herald of Ash explosion receives conservative 0% clear credit (`Herald_of_Ash.txt:51-64`); Herald of Blood uses trigger-based Blood Loss only.",
            "Total full-build market budget is unverified: base rare items and Chase Mageblood exact roll (`Diamond, Diamond, Jade, Bismuth` 4-flask belt) have no live or snapshot market price evidence in `data/poe2db_1.0/` and make no verified affordability claim; verified market prices apply strictly to audited special variants from `special_variant_market_2026-12-16.json` and jewel price caps.",
            "Berek's Grip (`ModItemExclusive.lua:2044`) permanently counts Wind Skills as if on Shocked Ground, making every Cyclone hit Lightning and eligible to apply Shock; PoB2 v0.26.0 does not parse this mod (raw PoB2 DPS omits it), and `bossing.no_shock_sensitivity` explicitly reports the Shock-disabled sensitivity.",
            "Map clear (`clear_dps`) models actual earned-charge stance Cyclone (`Bloodied Blade` / `Sand Scour` 6s stance via `Sniper's Mark` crit and/or `Rending Dash` living-target kills/culls at actual Rage, starting from 0 charges & 0 Rage across cold-start, multi-pack, sparse, and tough-rare scenarios) competing directly against the 0-setup 1-button baseline (`clear_dps_no_bc_1btn`) and Blade Conduit Lv9 (`Blade_Conduit.txt:41-61`, 3m Shocked Ground with stationary/moving overlap reported separately); boss Cyclone hits check elemental state per hit against `bc_ground_windows`.",
            "Mobility Support (`sup_dex.lua:3108-3137`) is verified in GGPK as having 0% cost multiplier (1.0x) and -25% final movement speed penalty while performing action.",
        ],
    }
    if alt_finalist is not None:
        alt_finalist["search_evidence"]["limitations"] = list(winner["search_evidence"]["limitations"])
        winner["_phase3_alt_finalist"] = alt_finalist
    if t in ("late", "chase"):
        _p3_pool_rows: list[dict] = []
        _p3_seen_buckets: set[str] = set()
        for _rk_p3, _res_p3, _sv_p3, *_ in p3_results:
            if _rk_p3[1] != 1:
                continue
            _row_copy = dict(_res_p3)
            _row_copy["search_evidence"] = {
                "objective_weights": dict(MAA_OBJECTIVE_WEIGHTS),
                "pob_ehp_floors": dict(MAA_POB_EHP_FLOORS),
                "special_variants": _sv_p3,
                "limitations": list(winner["search_evidence"]["limitations"]),
            }
            _p3_pool_rows.append(_row_copy)
            _p3_seen_buckets.add(_maa_archetype_bucket(_row_copy))
        # Direct Phase-2 fallback seeding into Pass-2 for any open-ascendancy bucket (`knight_2h`,
        # `knight_honourbound`, `knight_gb`, `maa_gb`) that failed Phase 3 jewel search so ALL 5 buckets compete!
        for _x_p2 in p2_finished:
            _r_p2_fb = _x_p2.get("res")
            if _r_p2_fb is None:
                continue
            _bkt_fb = _maa_archetype_bucket(_r_p2_fb)
            if _bkt_fb in _p3_seen_buckets:
                continue
            _fb_row = dict(_r_p2_fb)
            _fb_c: MaaArchCandidate = _x_p2["cand"]
            _fb_bp: v4.V3Blueprint = _x_p2["bp"]
            _fb_row["gear_spec"] = _fb_c.gear_spec.to_dict()
            _fb_row["arch_id"] = _fb_c.arch_id
            _fb_row["asc_preset"] = _fb_c.asc_preset
            _fb_row["karui_lesson"] = _fb_bp.karui_lesson
            _fb_row["spirit_preset"] = str(_fb_bp.spirit_preset or "")
            _fb_row["heralds"] = list(_fb_bp.heralds)
            _fb_row["defensive_style"] = _fb_bp.defensive_style
            _fb_row["formative_years"] = _fb_bp.formative_years
            _fb_row["anoint_name"] = _x_p2.get("anoint", "")
            _fb_row["searched_supports"] = _support_map(_fb_bp)
            _fb_row["search_evidence"] = {
                "objective_weights": dict(MAA_OBJECTIVE_WEIGHTS),
                "pob_ehp_floors": dict(MAA_POB_EHP_FLOORS),
                "limitations": list(winner["search_evidence"]["limitations"]),
            }
            _p3_pool_rows.append(_fb_row)
            _p3_seen_buckets.add(_bkt_fb)
        winner["_phase3_pool"] = _p3_pool_rows
        # Compact Pass-1 legal DPS records from Phase 1/1B/2/3 (strictly budget/gate verified!).
        _p1_ref_rows: list[dict[str, object]] = []
        _p1_max_std = 0.0
        _p1_max_exp = 0.0
        _p1_max_clr = 0.0
        for _x_p2 in p2_finished:
            _r_p2 = _x_p2.get("res")
            if _r_p2 is not None and _x_p2["rk"][0] == 1 and _x_p2.get("p2_budget_ok", 1) == 1:
                _row_d = _compact_pass1_dps_row(_r_p2, f"p2:{_x_p2['cand'].arch_id}")
                _p1_ref_rows.append(_row_d)
                _p1_max_std = max(_p1_max_std, float(_row_d["std_eff_dps_32m"]))
                _p1_max_exp = max(_p1_max_exp, float(_row_d["exp_eff_dps_32m"]))
                _p1_max_clr = max(_p1_max_clr, float(_row_d["clear_dps"]))
        for _rk_p3, _res_p3, *_ in p3_results:
            if _rk_p3[0] == 1 and _rk_p3[1] == 1:
                _row_d = _compact_pass1_dps_row(_res_p3, f"p3:{_res_p3.get('arch_id', '')}")
                _p1_ref_rows.append(_row_d)
                _p1_max_std = max(_p1_max_std, float(_row_d["std_eff_dps_32m"]))
                _p1_max_exp = max(_p1_max_exp, float(_row_d["exp_eff_dps_32m"]))
                _p1_max_clr = max(_p1_max_clr, float(_row_d["clear_dps"]))

        def _maybe_add_screen_row(_r_s: dict | None, _c_s: MaaArchCandidate, _lbl_s: str) -> None:
            nonlocal _p1_max_std, _p1_max_exp, _p1_max_clr
            if _r_s is None:
                return
            _row_s = _compact_pass1_dps_row(_r_s, _lbl_s)
            if (
                float(_row_s["std_eff_dps_32m"]) <= _p1_max_std
                and float(_row_s["exp_eff_dps_32m"]) <= _p1_max_exp
                and float(_row_s["clear_dps"]) <= _p1_max_clr
            ):
                return
            if t in MAA_WHOLE_BUILD_KNOWN_SUBTOTAL_CAPS_DIV:
                try:
                    _it_s = v4s.build_maa_architecture_items(t, _c_s.gear_spec, anoint_name=anoint_init)
                    _bp_s = _build_blueprint_for_arch(t, _c_s)
                    _rec_s = dict(
                        _r_s,
                        searched_supports=_support_map(_bp_s),
                        spirit_preset=str(_bp_s.spirit_preset or ""),
                        heralds=list(_bp_s.heralds),
                        jewel_summary={"total_price_div": 0.0, "jewels": []},
                    )
                    _led_s = build_maa_whole_build_cost_ledger(t, _rec_s, _it_s, (), anoint_name=anoint_init)
                    if not _led_s["within_known_budget_gate"]:
                        return
                except (ValueError, RuntimeError, AssertionError):
                    return
            _p1_ref_rows.append(_row_s)
            _p1_max_std = max(_p1_max_std, float(_row_s["std_eff_dps_32m"]))
            _p1_max_exp = max(_p1_max_exp, float(_row_s["exp_eff_dps_32m"]))
            _p1_max_clr = max(_p1_max_clr, float(_row_s["clear_dps"]))

        for _rk_p, _c_p, _r_p, _err_p in p1_results:
            if _r_p is not None and _rk_p[0] == 1:
                _maybe_add_screen_row(_r_p, _c_p, f"p1:{_c_p.arch_id}")
        for _rk_a, _lbl_a, _c_a, _r_a, _err_a in as_out:
            if _r_a is not None and _rk_a[0] == 1:
                _maybe_add_screen_row(_r_a, _c_a, f"p1b:{_lbl_a}")
        winner["_pass1_ref_rows"] = _p1_ref_rows

        # Record upstream Phase 1/2/3 archetype coverage (attempted/accepted/rejected/top reasons) for fairness auditing.
        def _cand_bkt(_c: MaaArchCandidate) -> str:
            _aid = str(_c.arch_id or "").lower()
            _is_gb = bool(getattr(_c.gear_spec, "giants_blood", False))
            if "knight" in _aid:
                if "honourbound" in _aid:
                    return "knight_honourbound"
                return "knight_gb" if _is_gb else "knight_2h"
            return "maa_gb" if _is_gb else "maa_2h"

        _up_cov: dict[str, dict[str, dict[str, object]]] = {}
        for _ph_nm in ("phase1", "phase2", "phase3"):
            _up_cov[_ph_nm] = {
                _bk: {"attempted": 0, "accepted": 0, "rejected": 0, "reasons": Counter()}
                for _bk in _MAA_ARCHETYPE_BUCKETS
            }
        for _rk_p, _c_p, _r_p, _err_p in p1_results:
            _be = _up_cov["phase1"][_cand_bkt(_c_p)]
            _be["attempted"] = int(_be["attempted"]) + 1  # type: ignore[arg-type]
            if _r_p is not None and _rk_p[0] == 1:
                _be["accepted"] = int(_be["accepted"]) + 1  # type: ignore[arg-type]
            else:
                _be["rejected"] = int(_be["rejected"]) + 1  # type: ignore[arg-type]
                _be["reasons"][str(_err_p or "screen_gate_fail")[:48]] += 1  # type: ignore[index]
        for _x_p2 in p2_finished:
            _be = _up_cov["phase2"][_cand_bkt(_x_p2["cand"])]
            _be["attempted"] = int(_be["attempted"]) + 1  # type: ignore[arg-type]
            if _x_p2.get("res") is not None and _x_p2["rk"][0] == 1 and _x_p2.get("p2_budget_ok", 1) == 1:
                _be["accepted"] = int(_be["accepted"]) + 1  # type: ignore[arg-type]
            else:
                _be["rejected"] = int(_be["rejected"]) + 1  # type: ignore[arg-type]
                _rr2 = "budget_exceeded" if _x_p2.get("p2_budget_ok", 1) != 1 else "p2_gate_fail"
                _be["reasons"][_rr2] += 1  # type: ignore[index]
        # Fix Phase-3 coverage reporting: iterate ALL `p3_finalists` (including failed finalists!) so failed
        # Knight / Giant's Blood finalists are logged as `attempted += 1, rejected += 1` instead of `attempted=0`!
        _p3_ok_by_aid = {str(_res_p3.get("arch_id") or ""): (_rk_p3, _res_p3) for _rk_p3, _res_p3, *_ in p3_results}
        _p3_err_by_aid = {
            str(_ev.get("label") or ""): str(_ev.get("error") or "p3_failed") for _ev in p3_evidence if _ev.get("error")
        }
        for _fin_p3 in p3_finalists:
            _c_fin = _fin_p3["cand"]
            _aid_fin = str(_c_fin.arch_id or "")
            _be = _up_cov["phase3"].setdefault(
                _cand_bkt(_c_fin),
                {"attempted": 0, "accepted": 0, "rejected": 0, "reasons": Counter()},
            )
            _be["attempted"] = int(_be["attempted"]) + 1  # type: ignore[arg-type]
            if _aid_fin in _p3_ok_by_aid:
                _rk_p3, _ = _p3_ok_by_aid[_aid_fin]
                if _rk_p3[0] == 1 and _rk_p3[1] == 1:
                    _be["accepted"] = int(_be["accepted"]) + 1  # type: ignore[arg-type]
                else:
                    _be["rejected"] = int(_be["rejected"]) + 1  # type: ignore[arg-type]
                    _rr3 = "budget_exceeded" if _rk_p3[1] != 1 else "p3_gate_fail"
                    _be["reasons"][_rr3] += 1  # type: ignore[index]
            else:
                _be["rejected"] = int(_be["rejected"]) + 1  # type: ignore[arg-type]
                _be["reasons"][_p3_err_by_aid.get(_aid_fin, "p3_jewel_or_gate_fail")[:48]] += 1  # type: ignore[index]
        winner["_upstream_archetype_coverage"] = {
            _ph_nm: {
                _bk: {
                    "attempted": int(_ent["attempted"]),  # type: ignore[arg-type]
                    "accepted": int(_ent["accepted"]),  # type: ignore[arg-type]
                    "rejected": int(_ent["rejected"]),  # type: ignore[arg-type]
                    "top_rejection_reasons": dict(_ent["reasons"].most_common(6)),  # type: ignore[union-attr]
                }
                for _bk, _ent in _ph_map.items()
            }
            for _ph_nm, _ph_map in _up_cov.items()
        }

    d_t = winner["defenses"]
    print(
        f"  [{t.upper():5s}] WINNER {winner.get('arch_id')} in {time.time() - t0:.1f}s | "
        f"std_ttk={winner['offense']['std']['eff_dps_32m']:,.0f} exp_ttk={winner['offense']['exp']['eff_dps_32m']:,.0f} "
        f"exp_st={winner['offense']['exp']['steady_state_dps']:,.0f} clr={winner['clearing']['pack_clear_dps']:,.0f} "
        f"life={d_t['life']:.0f} pmh={d_t['static_phys_mh']:.0f} emh={d_t['static_ele_mh']:.0f} "
        f"(pen3%={d_t.get('pinnacle_pen_ele_mh', d_t['static_ele_mh']):.0f}) cmh={d_t['static_chaos_mh']:.0f} "
        f"anoint={winner.get('anoint_name')!r} socks={winner['alloc_jewel_sockets']}",
        flush=True,
    )
    return winner


def _compare_defensive_alternatives_and_stress(
    tier: str,
    win_bp: v4.V3Blueprint,
    winner: dict,
    win_items: list[v4.v2_mod.LiteralItem],
    win_jwls: list[je.Jewel],
    win_disc: list[str],
    win_ws1: list[str],
    win_ws2: list[str],
    win_anoint: str,
) -> dict:
    """Compare concrete legal defensive alternatives vs the DPS winner under full combat stress diagnostics.

    Strictly diagnostic (preserves static `MAA_SURVIVABILITY_FLOORS`, never invents hard stress gates):
    evaluates observed Life trough, depleted ES (`es=0`), 3% Pinnacle Ele Pen, `2x3000` raw Phys landed hits
    (no recovery, disengaged regen-only, AND exact `LeechSustainLedger` chronological active combat replay at
    `dt=1.0s` & `dt=1.5s` with zero double-counting of leech and zero assumed flasks/full Rage), plus avoidance.
    """
    t = tier.strip().lower()
    base_std = float(winner["bossing"]["std_eff_dps_32m"])
    base_exp = float(winner["bossing"]["exp_eff_dps_32m"])
    base_clr = float(winner["clearing"]["pack_clear_dps"])
    base_sd = dict(winner["defenses"].get("stress_diagnostics") or {})
    base_spec = v4s.MaaGearSpec.from_dict(winner.get("gear_spec"))

    def _row(label: str, r: dict | None, err: str = "") -> dict:
        if r is None:
            return {"id": label, "legal": False, "rejected_reason": err or "failed"}
        d = r["defenses"]
        sd = d.get("stress_diagnostics") or {}
        rep = sd.get("active_combat_ledger_replay") or {}
        std_d = float(r["bossing"]["std_eff_dps_32m"])
        exp_d = float(r["bossing"]["exp_eff_dps_32m"])
        clr_d = float(r["clearing"]["pack_clear_dps"])
        d_std_pct = 100.0 * (std_d / max(1.0, base_std) - 1.0)
        d_exp_pct = 100.0 * (exp_d / max(1.0, base_exp) - 1.0)
        d_avg_pct = 0.5 * (d_std_pct + d_exp_pct)
        fl_ok = meets_survivability_floors(r, t)
        ehp_ok = meets_ehp_qualification(r, t, use_search_margin=False)
        sok = bool(r["offense"]["sustain_detail"].get("sustain_ok", False))
        sp_ok = int(r["spirit"]["used"]) <= int(r["spirit"]["total"])
        return {
            "id": label,
            "legal_static_floors": bool(fl_ok and sok and sp_ok),
            "meets_pob_ehp_floor": bool(ehp_ok),
            "std_ttk": round(std_d),
            "exp_ttk": round(exp_d),
            "clear_dps": round(clr_d),
            "delta_std_pct": round(d_std_pct, 2),
            "delta_exp_pct": round(d_exp_pct, 2),
            "delta_boss_avg_pct": round(d_avg_pct, 2),
            "delta_clear_pct": round(100.0 * (clr_d / max(1.0, base_clr) - 1.0), 2),
            "life": d["life"],
            "es": d["es"],
            "armour": d["armour"],
            "evasion": d["evasion"],
            "evade_chance_pct": d["evade_chance_pct"],
            "deflect_chance_pct": d["deflect_chance_pct"],
            "static_phys_mh": d["static_phys_mh"],
            "pob_total_ehp_est": d.get("pob_total_ehp_est", 0.0),
            "observed_min_life_pct": sd.get("observed_min_life_pct"),
            "trough_life": sd.get("trough_life"),
            "full_life_no_es_pen3_phys_mh": sd.get("full_life_no_es_pen3_phys_mh"),
            "trough_no_es_pen3_phys_mh": sd.get("trough_no_es_pen3_phys_mh"),
            "trough_no_es_pen3_ele_mh": sd.get("trough_no_es_pen3_ele_mh"),
            "taken_3k_raw_phys_pen3": sd.get("taken_3k_raw_phys_pen3"),
            "rem_life_2x3k_no_rec_full": sd.get("rem_life_2x3k_no_rec_full"),
            "survives_2x3k_no_rec_full": sd.get("survives_2x3k_no_rec_full"),
            "rem_life_2x3k_no_rec_trough": sd.get("rem_life_2x3k_no_rec_trough"),
            "survives_2x3k_no_rec_trough": sd.get("survives_2x3k_no_rec_trough"),
            "idle_life_regen_s": sd.get("idle_life_regen_s"),
            "idle_net_with_berserk_s": sd.get("idle_net_with_berserk_s"),
            "active_replay_dt1_0s_survives": rep.get("dt_1.0s", {}).get("survives"),
            "active_replay_dt1_0s_min_life": rep.get("dt_1.0s", {}).get("min_life_after_hits"),
            "active_replay_dt1_5s_survives": rep.get("dt_1.5s", {}).get("survives"),
            "active_replay_dt1_5s_min_life": rep.get("dt_1.5s", {}).get("min_life_after_hits"),
            "prob_both_2x3k_land_evadable_pct": sd.get("prob_both_2x3k_land_evadable_pct"),
            "missing_protections": sd.get("missing_protections", []),
        }

    def _run_alt(
        label: str,
        *,
        bp_ov: v4.V3Blueprint | None = None,
        spec_kw: dict | None = None,
        anoint_ov: str | None = None,
        items_mut: object = None,
    ) -> dict:
        bp_use = bp_ov if bp_ov is not None else win_bp
        an_use = win_anoint if anoint_ov is None else anoint_ov
        try:
            if spec_kw:
                new_spec = dataclasses.replace(base_spec, **spec_kw, special_variants=())
                its_use = v4s.build_maa_architecture_items(t, new_spec, anoint_name=an_use)
            else:
                its_use = list(win_items)
            if callable(items_mut):
                its_use = items_mut(its_use)
            r = v4.simulate_v3_build_tier(
                bp_use,
                t,
                fixed_alloc_nodes=winner["alloc_nodes"],
                ws2_nodes_override=win_ws2,
                ws1_nodes_override=win_ws1,
                items_override=its_use,
                jewel_loadout=win_jwls,
                disconnected_nodes=win_disc,
                amulet_anoint=an_use,
                enforce_price_cap=False,
                include_stress_replay=True,
            )
            return _row(label, r)
        except (ValueError, AssertionError, KeyError, RuntimeError) as exc:
            return _row(label, None, str(exc)[:140])

    alts: list[dict] = []
    # 1. Body Armour: Rare Abyssal Cuirass (high Armour + Life)
    alts.append(_run_alt("body_rare_armour", spec_kw={"body_mode": "rare_armour"}))

    # 2. Gloves / Boots Perfect Body Rune (+90 Life each)
    def _all_body_runes(its: list[v4.v2_mod.LiteralItem]) -> list[v4.v2_mod.LiteralItem]:
        out_i = []
        for it in its:
            if it.slot in ("Gloves1", "Boots1") and it.rarity == "Rare" and it.augments:
                out_i.append(
                    v4.v2_mod.finalize_item(dataclasses.replace(it, augments=["Perfect Body Rune"] * len(it.augments)))
                )
            else:
                out_i.append(it)
        return out_i

    alts.append(_run_alt("gloves_boots_perfect_body_runes", items_mut=_all_body_runes))
    # 3. Boots Evasion + Deflection (Cinched Boots) & Atziri's Step
    if t != "early":
        alts.append(
            _run_alt(
                "boots_cinched_evasion_deflect",
                spec_kw={"boots_mode": "evasion_deflect", "boots_rune": "Perfect Body Rune"},
            )
        )
        alts.append(_run_alt("boots_atziris_step", spec_kw={"boots_mode": "atziris_step"}))
    # 4. Karui Lesson swap (Rakiata +15% AR->Ele + 10% EV->Deflect vs Kaom)
    other_kl = "rakiata" if win_bp.karui_lesson == "kaom" else "kaom"
    alts.append(_run_alt(f"lesson_{other_kl}", bp_ov=dataclasses.replace(win_bp, karui_lesson=other_kl)))
    # 5. Spirit / Recovery swaps (Vitality II / Drop Berserk to remove idle drain / Mana Rare Crit Helm)
    if t in ("mid", "late", "chase"):
        alts.append(
            _run_alt(
                "spirit_vitality2_drop_hoa",
                bp_ov=dataclasses.replace(win_bp, heralds=["Herald of Blood"], spirit_preset="hob_wb_berserk_vit2"),
            )
        )
        alts.append(
            _run_alt(
                "spirit_drop_berserk_no_drain",
                bp_ov=dataclasses.replace(win_bp, spirit_preset="hob_wb_no_berserk"),
            )
        )
        alts.append(
            _run_alt(
                "helm_rare_crit_mana_100pct_life_trough",
                bp_ov=dataclasses.replace(win_bp, heralds=["Herald of Blood"], spirit_preset="hob_wb_berserk_clarity1"),
                spec_kw={"helm_mode": "rare_crit", "sustain_mode": "mana"},
            )
        )
        for an_nm in ("Unnatural Resilience", "Heavy Armour", "Juggernaut", "Hale Heart", "Chakra of Life"):
            if an_nm != win_anoint:
                alts.append(_run_alt(f"anoint_{an_nm.lower().replace(' ', '_')}", anoint_ov=an_nm))
    if t == "chase":
        for mb_k in (
            "mageblood_crit_granite_res",
            "mageblood_crit_ruby_res",
            "mageblood_jade_stib_crit_res",
            "mageblood_granite_basalt_speed_res",
        ):
            if mb_k != base_spec.belt_mode:
                alts.append(_run_alt(f"belt_{mb_k}", spec_kw={"belt_mode": mb_k}))

    winner_row = _row("winner", winner)
    w_tr_pmh = float(base_sd.get("trough_no_es_pen3_phys_mh") or 0.0)
    w_ehp = float(winner["defenses"].get("pob_total_ehp_est", 0.0))
    low_cost_wins = [
        a
        for a in alts
        if a.get("legal_static_floors")
        and a.get("meets_pob_ehp_floor")
        and float(a.get("delta_boss_avg_pct", -99.0)) >= -5.0
        and (
            float(a.get("trough_no_es_pen3_phys_mh") or 0.0) >= w_tr_pmh + 250.0
            or float(a.get("pob_total_ehp_est") or 0.0) >= w_ehp + 600.0
            or (a.get("survives_2x3k_no_rec_trough") and not base_sd.get("survives_2x3k_no_rec_trough"))
            or (a.get("active_replay_dt1_0s_survives") and not winner_row.get("active_replay_dt1_0s_survives"))
        )
    ]
    return {
        "diagnostic_note": "Strictly diagnostic (preserves original static MAA_SURVIVABILITY_FLOORS; stress checks are NOT invented game thresholds).",
        "winner": winner_row,
        "alternatives": alts,
        "low_dps_cost_defensive_wins": [a["id"] for a in low_cost_wins],
    }


def _support_map(win_bp: v4.V3Blueprint) -> dict:
    out = {
        "Worldcutter": list(win_bp.wc_supports or ()),
        "Cyclone": list(win_bp.cyc_supports or ()),
        "Infernal Cry": list(win_bp.icry_supports or ()),
        "Sandblast": list(win_bp.sb_supports or ()),
        "Bloodied Blade": list(win_bp.bb_supports or ()),
        "Sand Scour": list(win_bp.ss_supports or ()),
    }
    if (
        win_bp.wb_supports
        and bool(getattr(win_bp, "use_war_banner", True))
        and (not win_bp.spirit_preset or "wb" in str(win_bp.spirit_preset).lower().split("_"))
    ):
        out["War Banner"] = list(win_bp.wb_supports)
    if win_bp.maim_on_herald and "Herald of Blood" in (win_bp.heralds or ()):
        out["Herald of Blood"] = ["Maim"]
    if win_bp.berserk_supports and (not win_bp.spirit_preset or "berserk" in str(win_bp.spirit_preset).lower()):
        out["Berserk"] = list(win_bp.berserk_supports)
    if win_bp.use_blade_conduit:
        out["Blade Conduit"] = list(win_bp.bc_supports or ())
    if win_bp.use_smark and win_bp.smark_supports:
        out["Sniper's Mark"] = list(win_bp.smark_supports)
    if win_bp.rd_supports:
        out["Rending Dash"] = list(win_bp.rd_supports)
    if win_bp.use_blink and win_bp.blink_supports:
        out["Blink"] = list(win_bp.blink_supports)
    if win_bp.use_defiance_banner and win_bp.defiance_banner_supports:
        out["Defiance Banner"] = list(win_bp.defiance_banner_supports)
    if win_bp.use_echoing_strikes and win_bp.echoing_strikes_supports:
        out["Echoing Strikes"] = list(win_bp.echoing_strikes_supports)
    if win_bp.use_shock_and_awe and win_bp.shock_and_awe_supports:
        out["Shock and Awe"] = list(win_bp.shock_and_awe_supports)
    if win_bp.use_slicing_winds:
        out["Slicing Winds"] = list(win_bp.slicing_winds_supports or v4.DEFAULT_SLICING_WINDS_SUPPORTS)
    if win_bp.use_ancestral_cry and win_bp.ancestral_cry_supports:
        out["Ancestral Cry"] = list(win_bp.ancestral_cry_supports)
    if win_bp.use_ws3_greentusk:
        out["Engage"] = list(win_bp.engage_supports or ("Rapid Attacks II",))
    if win_bp.use_blood_rage and win_bp.blood_rage_supports is not None:
        out["Blood Rage"] = list(win_bp.blood_rage_supports)
    if win_bp.use_seething_metal and win_bp.seething_supports:
        out["Seething Metal"] = list(win_bp.seething_supports)
    if win_bp.use_rain_of_steel and win_bp.rain_of_steel_supports:
        out["Rain of Steel"] = list(win_bp.rain_of_steel_supports)
    if win_bp.blade_plunge_supports:
        out["Blade Plunge"] = list(win_bp.blade_plunge_supports)
    if win_bp.fangs_of_agnar_supports:
        out["Fangs of Agnar"] = list(win_bp.fangs_of_agnar_supports)
    if win_bp.chariot_supports:
        out["Liberator's Chariot"] = list(win_bp.chariot_supports)
    _clr_sm_bp = str(getattr(win_bp, "clear_skill_mode", "cyclone") or "cyclone").strip().lower()
    if _clr_sm_bp == "eviscerate" or win_bp.eviscerate_supports:
        out["Eviscerate"] = list(win_bp.eviscerate_supports or v4.DEFAULT_EVISCERATE_SUPPORTS)
    if _clr_sm_bp == "infernal_step" or win_bp.infernal_step_supports:
        out["Infernal Step"] = list(win_bp.infernal_step_supports or v4.DEFAULT_INFERNAL_STEP_SUPPORTS)
    return out


def _price_probe(row, result, bp, tier, items, winner, *, special_variants=None):
    """Price the candidate's own exported links and items, including socket unlocks."""
    record = dict(
        result,
        searched_supports=_support_map(bp),
        bc_supports=list(bp.bc_supports or ()),
        smark_supports=list(bp.smark_supports or ()),
        rd_supports=list(bp.rd_supports or ()),
        spirit_preset=bp.spirit_preset,
        heralds=list(bp.heralds),
        clear_cyclone_ws1=bp.clear_cyclone_ws1,
    )
    svs = winner["gear_spec"].get("special_variants", ()) if special_variants is None else special_variants
    ledger = build_maa_whole_build_cost_ledger(tier, record, items, svs, anoint_name=winner["anoint_name"])
    row["worldcutter_release"] = {k: result["offense"][k]["worldcutter_release"] for k in ("std", "exp")}
    row["known_subtotal_div"] = ledger["combined_known_subtotal_div"]
    row["known_subtotal_cap_div"] = ledger["known_subtotal_cap_div"]
    row["within_known_budget_gate"] = ledger["within_known_budget_gate"]
    row["simulation_passed"] = row["legal"]
    if not ledger["within_known_budget_gate"]:
        row["legal"] = False
        row["rejected_reason"] = row["rejected_reason"] or "known_subtotal_exceeds_reserved_budget"
    if tier == "early" and (len(bp.cyc_supports or ()) > 4 or len(bp.wc_supports or ()) > 4):
        row["progression_exclusion"] = "exceeds_early_4_support_cap"
        row["legal"] = False
        row["rejected_reason"] = row["rejected_reason"] or "exceeds_early_4_support_cap"
    elif tier == "early" and any(it.name == "Berek's Grip" for it in items):
        row["progression_exclusion"] = "exceeds_early_1div_unique_cap"
        row["legal"] = False
        row["rejected_reason"] = row["rejected_reason"] or "exceeds_early_1div_unique_cap(bereks_grip=2.08div)"
    else:
        row["progression_exclusion"] = None
    sups_out = {"Worldcutter": list(bp.wc_supports or ()), "Cyclone": list(bp.cyc_supports or ())}
    if bp.use_blade_conduit:
        sups_out["Blade Conduit"] = list(bp.bc_supports or ())
    if bp.use_smark and bp.smark_supports:
        sups_out["Sniper's Mark"] = list(bp.smark_supports)
    row["supports"] = sups_out


def refine_utility_links(tier: str, winner: dict) -> None:
    """Recheck unused sockets on the exact equipped kit, with actual unlock costs."""
    from sebbuild_poe2.maa_sword import builder as B

    stage = {"early": 7, "mid": 8, "late": 9, "chase": 10}[tier]
    current, bp, items, _, _ = _replay_tier(tier, winner)
    trials = []

    def rank(result):
        sustain = result["offense"]["sustain_detail"]
        return (
            _maa_loadout_objective(result),
            sustain.get("min_life_pct_exact", 0),
            -sustain["realized_cost_s"],
            -sustain["clear_cost_s"],
        )

    # Prioritize damage links ahead of utility on capped budgets. Only credit
    # Mobility and Maim as tie-breaks, without assigning bonus DPS.
    candidates = [
        ("Sand Scour", "Brutality II"),
        ("Bloodied Blade", "Brutality II"),
        ("Rending Dash", "Brutality II"),
        ("Rending Dash", "Heft"),
        ("Rending Dash", "Close Combat II"),
        ("Rending Dash", "Cooldown Recovery II"),
        ("Sand Scour", "Perpetual Charge"),
        ("Infernal Cry", "Tireless"),
        ("Sniper's Mark", "Efficiency II"),
        ("Infernal Cry", "Efficiency II"),
        ("Rending Dash", "Efficiency II"),
        ("Sand Scour", "Efficiency II"),
        ("Bloodied Blade", "Efficiency II"),
        ("Sandblast", "Efficiency II"),
        ("Sniper's Mark", "Mobility"),
        ("Infernal Cry", "Mobility"),
        ("Herald of Blood", "Maim"),
    ]
    if tier == "chase" and not current["spirit"]["use_precision1_on_berserk"]:
        candidates.insert(0, ("Berserk", "Uhtred's Exodus"))
    for host, support in candidates:
        bar = {name: links for name, links, _ in B.stage_skill_bar(stage, current)}
        if host not in bar or support in bar[host] or len(bar[host]) >= (4 if stage == 7 else 5):
            continue
        if host == "Berserk" and bar[host]:
            continue
        links = [*bar[host], support] if host != "Herald of Blood" else [support]
        rec = dict(winner, searched_supports={**_support_map(bp), host: links})
        row = {"skill": host, "links": links, "accepted": False}
        trials.append(row)
        try:
            result, trial_bp, *_ = _replay_tier(tier, rec)
            summary = _compact_eval_summary(result, tier, label=host)
            _price_probe(summary, result, trial_bp, tier, items, winner)
            attrs = result["attributes"]
            B.assert_stage_legal(
                stage,
                B.stage_skill_bar(stage, result),
                result["char_lv"],
                attrs["str"],
                attrs["dex"],
                attrs["int"],
                5,
                result["spirit"]["total"],
            )
        except (ValueError, AssertionError) as exc:
            row["reason"] = str(exc)
            continue
        row.update({k: summary[k] for k in ("obj", "std_ttk", "clear_dps", "known_subtotal_div")})
        row["min_life_pct"] = result["offense"]["sustain_detail"].get("min_life_pct")
        if not summary["legal"]:
            row["reason"] = summary["rejected_reason"]
        elif rank(result) > rank(current) or (support in ("Mobility", "Maim") and rank(result) == rank(current)):
            current, bp = result, trial_bp
            row["accepted"] = True
        else:
            row["reason"] = "no improvement"
    # Dash damage changes charge availability. Recheck the other stance when
    # both are already on the bar, with the same items, links and boss loop.
    winner["search_evidence"]["utility_link_trials_stance"] = bp.map_stance_mode
    if bp.use_bloodied_blade and bp.use_sand_scour and bp.map_stance_mode in ("blood", "sand"):
        other = "blood" if bp.map_stance_mode == "sand" else "sand"
        actions = current["manual_actions"]
        flags = dict(actions["rotation_flags"], map_stance_mode=other)
        rec = dict(winner, searched_supports=_support_map(bp), manual_actions=dict(actions, rotation_flags=flags))
        result, trial_bp, *_ = _replay_tier(tier, rec)
        summary = _compact_eval_summary(result, tier, label=other)
        if summary["legal"] and rank(result) > rank(current):
            current, bp = result, trial_bp
    winner.update(current)
    winner["map_stance_mode"] = bp.map_stance_mode
    winner["searched_supports"] = _support_map(bp)
    for key in ("icry_supports", "smark_supports", "rd_supports"):
        winner[key] = list(getattr(bp, key) or ())
    winner["search_evidence"]["utility_link_trials"] = trials
    # Include the preset Spirit links, which are applied separately from the
    # variable supports used to replay the search.
    winner["search_evidence"]["exported_utility_links"] = {
        name: links for name, links, _ in B.stage_skill_bar(stage, current) if name not in ("Cyclone", "Worldcutter")
    }


def _final_playstyle_comparison(winner: dict, tier: str) -> dict:
    """Separate historical search scores from the actions and benchmarks on the exported kit."""
    comparison = dict(winner["search_evidence"]["low_button_playstyle_comparison"])
    if "legacy_8btn_reference" in comparison:
        comparison["phase3_seed"] = dict(comparison.pop("legacy_8btn_reference"), id="phase3_seed")
    if "evaluated_simple_profiles" in comparison:
        comparison["historical_seed_profile"] = comparison["chosen_compliant_profile"]
        comparison = {
            ("historical_" + key if key in ("evaluated_simple_profiles", "phase3_seed") else key): value
            for key, value in comparison.items()
        }
    mapping = winner["manual_actions"]["mapping"]
    profile = f"{mapping['map_stance_mode']}_{mapping['map_charge_route']}"
    comparison["chosen_compliant_profile"] = profile
    comparison["chosen_manual_actions"] = winner["manual_actions"]
    comparison["chosen_summary"] = _compact_eval_summary(winner, tier, label=f"chosen:{profile}")
    return comparison


def _worker_maa_eval_diag(task: tuple) -> dict:
    """Top-level picklable worker for parallel ``refresh_final_benchmarks`` diagnostic probes."""
    (
        t,
        bp_d,
        lbl,
        win_alloc,
        travel_allocs,
        win_ws2,
        ws1_use,
        eff_items,
        jwls_use,
        win_disc,
        win_anoint,
        winner,
        svs_d,
    ) = task
    try:
        r_d = v4.simulate_v3_build_tier(
            bp_d,
            t,
            fixed_alloc_nodes=win_alloc,
            travel_allocs_override=travel_allocs,
            ws2_nodes_override=win_ws2,
            ws1_nodes_override=ws1_use,
            items_override=eff_items,
            jewel_loadout=jwls_use,
            disconnected_nodes=win_disc,
            amulet_anoint=win_anoint,
            enforce_price_cap=False,
        )
        row = _compact_eval_summary(r_d, t, label=lbl)
        clr_d = r_d.get("clearing", {})
        row["clear_bc_cast_t_s"] = clr_d.get("clear_bc_cast_t_s", 0.0)
        row["clear_dps_no_bc_1btn"] = clr_d.get("clear_dps_no_bc_1btn", clr_d.get("clear_dps", 0.0))
        row["clear_dps_bc_on_ground"] = clr_d.get("clear_dps_bc_on_ground", clr_d.get("clear_dps", 0.0))
        row["clear_dps_bc_moving"] = clr_d.get("clear_dps_bc_moving", clr_d.get("clear_dps", 0.0))
        row["clear_cyc_ms_with_bc_cast"] = clr_d.get("clear_cyc_ms_with_bc_cast", clr_d.get("clear_cyc_ms_pct", 0.0))
        row["bc_stationary_overlap_frac"] = clr_d.get("bc_stationary_overlap_frac", 0.0)
        row["bc_moving_overlap_frac"] = clr_d.get("bc_moving_overlap_frac", 0.0)
        row["map_stance_mode"] = clr_d.get("map_stance_mode", "none")
        row["map_charge_route"] = clr_d.get("map_charge_route", "none")
        row["map_scenarios"] = clr_d.get("map_scenarios")
        row["no_shock_sensitivity"] = r_d.get("bossing", {}).get("no_shock_sensitivity")
        if lbl in ("simple_2btn_0setup", "higher_upkeep_8btn_same_kit") or lbl.startswith("enhance_"):
            row["manual_actions"] = r_d.get("manual_actions")
        _price_probe(row, r_d, bp_d, t, eff_items, winner, special_variants=svs_d)
        return row
    except (ValueError, AssertionError) as exc:
        return {"id": lbl, "legal": False, "rejected_reason": str(exc)}


def _cyclone_mobility_slot_swaps(links: Sequence[str]) -> list[tuple[str, tuple[str, ...]]]:
    """Single-slot Cyclone swaps around Mobility, shared by the final benchmark and its refinement."""
    links = tuple(links)
    if "Mobility" not in links:
        return [
            (f"mobility_instead_of_{old}", (*links[:i], "Mobility", *links[i + 1 :]))
            for i, old in enumerate(links)
            if old != "Magnified Area II"
        ]
    idx_m = links.index("Mobility")
    return [
        (f"{rep.lower().replace(' ', '_')}_instead_of_mobility", (*links[:idx_m], rep, *links[idx_m + 1 :]))
        for rep in (
            "Close Combat II",
            "Heft",
            "Elemental Armament II",
            "Pure Brutality",
            "Brutality II",
            "Rapid Attacks II",
            "Lightning Attunement",
            "Rageforged II",
            "Ancestral Call II",
        )
        if rep not in links
    ]


def refine_cyclone_mobility_slot(tier: str, winner: dict, *, max_rounds: int = 3) -> dict:
    """Adopt a legal single-slot Cyclone swap that beats the winner before the final benchmark runs.

    A preserved incumbent was linked under an older mapping model. Changing the mapping route (for example
    endgame Set I clearing without Sniper's Mark) can leave it dominated by the same swaps the final benchmark
    probes, so retune that slot here instead of shipping a dominated winner.
    """
    from sebbuild_poe2.maa_sword import builder as B

    stage = {"early": 7, "mid": 8, "late": 9, "chase": 10}[tier]
    current, _bp, items, *_ = _replay_tier(tier, winner)
    best_obj = _compact_eval_summary(current, tier, label=tier)["obj"]
    trials: list[dict] = []
    for _round in range(max_rounds):
        links = list((winner.get("searched_supports") or {}).get("Cyclone") or winner.get("cyc_supports") or ())
        best: tuple[dict, dict, dict] | None = None
        for label, cand in _cyclone_mobility_slot_swaps(links):
            rec = dict(
                winner,
                searched_supports={**(winner.get("searched_supports") or {}), "Cyclone": list(cand)},
                cyc_supports=list(cand),
            )
            row = {"id": label, "links": list(cand), "accepted": False}
            trials.append(row)
            try:
                result, trial_bp, *_ = _replay_tier(tier, rec)
                summary = _compact_eval_summary(result, tier, label=label)
                _price_probe(summary, result, trial_bp, tier, items, winner)
                attrs = result["attributes"]
                B.assert_stage_legal(
                    stage,
                    B.stage_skill_bar(stage, result),
                    result["char_lv"],
                    attrs["str"],
                    attrs["dex"],
                    attrs["int"],
                    5,
                    result["spirit"]["total"],
                )
                assert_survivability_floors_met(result, tier)
            except (ValueError, AssertionError) as exc:
                row["reason"] = str(exc)
                continue
            row["obj"] = summary["obj"]
            if not (summary["legal"] and summary.get("within_known_budget_gate", True)):
                row["reason"] = summary.get("rejected_reason") or "over_budget"
            elif not (result["clearing"]["clear_sustain_ok"] and result["offense"]["sustain_detail"].get("sustain_ok")):
                row["reason"] = "sustain"
            elif summary["obj"] > best_obj + 1e-5:
                best_obj = summary["obj"]
                best = (rec, result, row)
        if best is None:
            break
        rec, result, best_row = best
        # Only the single trial actually adopted this round is marked accepted (not superseded improvements).
        best_row["accepted"] = True
        winner = dict(rec)
        winner.update(result)
    evidence = winner.setdefault("search_evidence", {})
    evidence["cyclone_mobility_slot_refinement"] = trials
    return winner


def refresh_final_benchmarks(
    t: str, winner: dict, *, pool: concurrent.futures.ProcessPoolExecutor | None = None
) -> None:
    """Regenerate comparisons on the frozen export without running the search."""
    replay, win_bp, win_items, win_jwls, win_disc = _replay_tier(t, winner, stress=True)
    if _compact_eval_summary(replay, t, label=t) != _compact_eval_summary(winner, t, label=t):
        raise ValueError(f"{t} winner has drifted. Reoptimize before benchmarking.")
    for profile in ("std", "exp"):
        winner["offense"][profile]["worldcutter_release"] = replay["offense"][profile]["worldcutter_release"]
    evidence = winner["search_evidence"]
    win_ws1, win_ws2 = winner["weapon_set_1_nodes"], winner["weapon_set_2_nodes"]
    win_anoint, win_alloc = winner["anoint_name"], winner["alloc_nodes"]
    ledger = build_maa_whole_build_cost_ledger(
        t,
        dict(winner, jewel_summary=replay["jewel_summary"], attributes=replay["attributes"]),
        win_items,
        winner["gear_spec"].get("special_variants", ()),
        anoint_name=win_anoint,
    )
    if not ledger["within_known_budget_gate"]:
        raise ValueError(f"{t} sword subtotal {ledger['combined_known_subtotal_div']} exceeds reserved budget")
    previous = evidence.get("whole_build_cost_ledger", {})
    for key in ("pragmatic_3mod_rare_jewels_only_alternative", "premium_overbudget_alternative"):
        if key in previous:
            ledger[key] = previous[key]
    evidence["whole_build_cost_ledger"] = ledger
    has_bm = winner["gear_spec"]["sustain_mode"] in ("blood_magic", "passive_bm")
    # Keep the persisted simulator result identical to a normal replay. Stress is diagnostic only.
    winner = dict(winner, defenses=replay["defenses"])
    args = t, win_bp, winner, win_items, win_jwls, win_disc, win_ws1, win_ws2, win_anoint
    if pool is not None:
        _fut_ladder = pool.submit(_benchmark_ladder_supports_and_stress, *args)
        _fut_def = pool.submit(_compare_defensive_alternatives_and_stress, *args)
    else:
        _fut_ladder = None
        _fut_def = None
        ladder_bench = _benchmark_ladder_supports_and_stress(*args)
        def_stress_cmp = _compare_defensive_alternatives_and_stress(*args)

    def _eval_diag(
        bp_d: v4.V3Blueprint,
        lbl: str,
        *,
        ws1_d: Sequence[str] | None = None,
        jwls_d: Sequence[je.Jewel] | None = None,
        items_d: list[v4.v2_mod.LiteralItem] | None = None,
        svs_d: Sequence[dict] | None = None,
        immediate: bool = False,
    ) -> dict:
        eff_items = items_d if items_d is not None else win_items
        ws1_use = list(ws1_d) if ws1_d is not None else win_ws1
        jwls_use = tuple(jwls_d) if jwls_d is not None else win_jwls
        task = (
            t,
            bp_d,
            lbl,
            win_alloc,
            winner.get("travel_allocs"),
            win_ws2,
            ws1_use,
            eff_items,
            jwls_use,
            win_disc,
            win_anoint,
            winner,
            svs_d,
        )
        if pool is not None and not immediate:
            return pool.submit(_worker_maa_eval_diag, task)  # type: ignore[return-value]
        return _worker_maa_eval_diag(task)

    playstyle_cmp = _final_playstyle_comparison(winner, t)
    playstyle_cmp.update(
        {
            "pure_2btn_baseline": _eval_diag(
                dataclasses.replace(
                    win_bp,
                    use_bloodied_blade=False,
                    use_sand_scour=False,
                    use_smark=False,
                    use_sandblast=False,
                    use_icry=False,
                    use_blade_conduit=False,
                    map_stance_mode="none",
                    map_charge_route="none",
                    spirit_preset=("hob_vit2" if has_bm else "hob_clarity1_vit1"),
                ),
                "simple_2btn_0setup",
            ),
            "higher_upkeep_8btn_on_winning_kit": _eval_diag(
                dataclasses.replace(
                    win_bp,
                    use_bloodied_blade=True,
                    use_sand_scour=True,
                    use_smark=True,
                    use_sandblast=True,
                    use_icry=True,
                    map_stance_mode="blood",
                    map_charge_route="smark_rd",
                ),
                "higher_upkeep_8btn_same_kit",
            ),
        }
    )

    # Cyclone AoE / DPS Frontier + Fresh Dec 16 Primary XML Leader Cyclone Support Probes (matched kit, all gates!)
    if t in ("early", "mid"):
        cyc_no_aoe_sups = (
            ("Momentum", "Burgeon II", "Efficiency II", "Rage III")
            if not has_bm
            else ("Momentum", "Burgeon II", "Close Combat II", "Rage III")
        )
        cyc_dec16_orthrus = ("Burgeon II", "Close Combat II", "Momentum", "Rage III")
        cyc_dec16_spinspin = ("Burgeon II", "Close Combat II", "Momentum", "Rageforged II")
        cyc_dec16_thefat = ("Burgeon II", "Close Combat II", "Momentum", "Ancestral Call II")
        cyc_dec16_aoe_ac2 = ("Magnified Area II", "Burgeon II", "Momentum", "Ancestral Call II")
        cyc_dec16_aoe_rf2 = ("Magnified Area II", "Burgeon II", "Momentum", "Rageforged II")
    else:
        cyc_no_aoe_sups = (
            ("Momentum", "Burgeon II", "Close Combat II", "Efficiency II", "Rage III")
            if not has_bm
            else ("Momentum", "Burgeon II", "Close Combat II", "Pure Brutality", "Rage III")
        )
        cyc_dec16_orthrus = ("Brutality II", "Burgeon II", "Close Combat II", "Momentum", "Rage III")
        cyc_dec16_spinspin = ("Burgeon II", "Close Combat II", "Momentum", "Rageforged II", "Rapid Attacks II")
        cyc_dec16_thefat = ("Brutality II", "Rapid Attacks II", "Burgeon II", "Ancestral Call II", "Close Combat II")
        cyc_dec16_aoe_ac2 = ("Magnified Area II", "Burgeon II", "Close Combat II", "Momentum", "Ancestral Call II")
        cyc_dec16_aoe_rf2 = ("Magnified Area II", "Burgeon II", "Close Combat II", "Momentum", "Rageforged II")
    cyc_dec16_analog = ("Brutality II", "Burgeon II", "Close Combat II", "Momentum", "Vorana's Siege")
    # Widest max-AoE diagnostic: swap all non-unique sockets to Ruby(Blasting +6% AoE) for upper AoE bound
    pool_rb = je.load_standard_rare_jewel_pool()

    def _rb_mod(sk: str, at: str) -> je.RareJewelMod:
        sp = pool_rb["Ruby"][je.canonical_rare_jewel_stat_key(sk)]
        val = TOH.realistic_roll_value(sp.min_val, sp.max_val, t, step=1.0)
        return je.RareJewelMod(sk, val, at, v4.compute_rare_mod_roll_quality("Ruby", sk, val))

    _rb_mods_spec = (
        (_rb_mod("inc_aoe", "prefix"), _rb_mod("inc_crit_dmg", "suffix"))
        if t == "early"
        else (_rb_mod("inc_aoe", "prefix"), _rb_mod("max_rage", "prefix"), _rb_mod("inc_crit_dmg", "suffix"))
    )
    widest_jwls = tuple(
        je.StandardRareJewel(
            "Ruby",
            jw.socket_nid,
            _rb_mods_spec,
        )
        if not isinstance(jw, (je.FromNothingJewel, je.ControlledMetamorphosisJewel))
        else jw
        for jw in win_jwls
    )
    cyc_frontier = {
        "chosen_widest_high_dmg": _compact_eval_summary(winner, t, label="chosen_winner"),
        "max_dps_lower_aoe_no_magnified": _eval_diag(
            dataclasses.replace(win_bp, cyc_supports=cyc_no_aoe_sups),
            "max_dps_no_magnified_area",
        ),
        "widest_max_aoe_ruby_blasting": _eval_diag(
            dataclasses.replace(
                win_bp,
                cyc_supports=(
                    ("Magnified Area II", "Momentum", "Efficiency II", "Rage III")
                    if not has_bm
                    else ("Magnified Area II", "Momentum", "Burgeon II", "Close Combat II", "Rage III")
                ),
            ),
            "widest_ruby_blasting",
            jwls_d=widest_jwls,
        ),
        "dec16_cyc_1_analog_vorana": _eval_diag(
            dataclasses.replace(win_bp, cyc_supports=cyc_dec16_analog),
            "dec16_cyc_1_analog_vorana",
        ),
        "dec16_cyc_2_orthrus_brut_rage3": _eval_diag(
            dataclasses.replace(win_bp, cyc_supports=cyc_dec16_orthrus),
            "dec16_cyc_2_orthrus_brut_rage3",
        ),
        "dec16_cyc_3_spinspin_rf2_rapid2": _eval_diag(
            dataclasses.replace(win_bp, cyc_supports=cyc_dec16_spinspin),
            "dec16_cyc_3_spinspin_rf2_rapid2",
        ),
        "dec16_cyc_6_thefat_ac2_brut_rapid2": _eval_diag(
            dataclasses.replace(win_bp, cyc_supports=cyc_dec16_thefat),
            "dec16_cyc_6_thefat_ac2_brut_rapid2",
        ),
        "dec16_cyc_agg_aoe_ac2_hybrid": _eval_diag(
            dataclasses.replace(win_bp, cyc_supports=cyc_dec16_aoe_ac2),
            "dec16_cyc_agg_aoe_ac2_hybrid",
        ),
        "dec16_cyc_agg_aoe_rf2_hybrid": _eval_diag(
            dataclasses.replace(win_bp, cyc_supports=cyc_dec16_aoe_rf2),
            "dec16_cyc_agg_aoe_rf2_hybrid",
        ),
        "previous_d29df5a_incumbent": evidence.get("incumbent_on_corrected_engine"),
        "dec16_leader_source_note": (
            "Fresh Dec 16 Conquerors of Wraeclast primary XML evidence (1.xml ANALOG, 2.xml _Orthrus_, 3.xml SpinSpinBzzBzzz, "
            "6.xml Thefat WC+Cyc): evaluated strictly for transferable 2H Cyclone links on our matched MAA kit with all gates. "
            "The five Cyclone references use Greentusk + Engage + Charge Profusion I/II on a secondary set. "
            "6.xml additionally uses Giant's Blood dual-2H + Blood Price + both stances."
        ),
        "helmet_bear_idol_note": (
            "GGPK ModRunes.lua:10213-10228: Bear Idol in Helmet grants +10% global AoE (trades +75/+90 Life Body Rune or +13% Chaos Tacati); "
            "not required when WS1 AoE clusters + Magnified Area II + Blasting jewels already reach high sustained AoE without risking Life/Chaos floors."
        ),
        "cyclone_radius_source_note": (
            "GGPK act_str.lua:23701-23775: Cyclone normal 20Q grants -20% MS penalty and 0% AoE (altQualityStats +20% more AoE is Gemling-only); "
            "statSet[1] (main spin) omits base radius (Sand Disk=0.9m, Blood Wave=2.5m). Sustained vs temporary on-kill relative radius multipliers are reported strictly separately."
        ),
    }

    for label, candidate in _cyclone_mobility_slot_swaps(win_bp.cyc_supports or ()):
        cyc_frontier[label] = _eval_diag(dataclasses.replace(win_bp, cyc_supports=candidate), label)
    if t in ("late", "chase"):
        for _pc_lbl, _pc_sups in (
            (
                "pure_clear_cc2_rf2_mom_b2_r3",
                ("Close Combat II", "Rageforged II", "Momentum", "Burgeon II", "Rage III"),
            ),
            (
                "pure_clear_cc2_rf2_hs_b2_r3",
                ("Close Combat II", "Rageforged II", "Heavy Swing", "Burgeon II", "Rage III"),
            ),
        ):
            cyc_frontier[_pc_lbl] = _eval_diag(dataclasses.replace(win_bp, cyc_supports=_pc_sups), _pc_lbl)

    # Explicit priced & causal 4-scenario comparison of ALL map/boss Cyclone enhancement routes on the matched winner kit:
    # - No-setup 1-button baseline (rare Ring2, no BC, no map stance)
    # - Blade Conduit Lv9 (unconditional 3m Shocked Ground with 2H sword)
    # - Berek's Grip (0 extra buttons, 2.08 Div unique Ring2; PoB2 unparsed mod caveat)
    # - Bloodied Blade -> Cyclone & Sand Scour -> Cyclone with ACTUAL EARNED charges (Sniper's Mark + Rending Dash,
    #   Sniper's Mark-only, Combat Frenzy + Pin 30 Spirit, and 0-charge control proving zero free charges!)
    # - Combined Stance + Elemental (`Stance + Berek's Grip` and `Stance + Blade Conduit Lv9`)
    gs_base_d = dict(winner.get("gear_spec") or {})
    sv_raw = list(gs_base_d.pop("special_variants", ()) or ())
    gs_base = v4s.MaaGearSpec(**gs_base_d) if gs_base_d else v4s.MaaGearSpec()
    sv_no_r2 = [sv for sv in sv_raw if str(sv.get("slot") or "") != "Ring2"]
    items_rare_r2 = (
        win_items
        if gs_base.ring2_mode == "rare"
        else v4s.build_maa_architecture_items(
            t, dataclasses.replace(gs_base, ring2_mode="rare"), anoint_name=win_anoint
        )
    )
    items_bereks_r2 = (
        win_items
        if gs_base.ring2_mode == "bereks_grip"
        else v4s.build_maa_architecture_items(
            t, dataclasses.replace(gs_base, ring2_mode="bereks_grip"), anoint_name=win_anoint
        )
    )
    sp_no_wb = (
        (
            "hob_attr_vit2"
            if (
                t == "early"
                and "vit2" in str(win_bp.spirit_preset or "")
                and "berserk" not in str(win_bp.spirit_preset or "")
            )
            else "hob_berserk_vit2"
        )
        if has_bm
        else ("hob_clarity1_vit1" if "clarity" in str(win_bp.spirit_preset or "") else "hob_berserk_prec1")
    )
    bc_def_sups = (
        ("Cooldown Recovery II", "Rapid Attacks II", "Prolonged Duration II")
        if has_bm
        else ("Cooldown Recovery II", "Rapid Attacks II", "Efficiency II")
    )
    sm_def_sups = win_bp.smark_supports or (
        ("Cooldown Recovery II",) if has_bm else ("Cooldown Recovery II", "Efficiency II")
    )
    sm_no_em_sups = tuple(s for s in sm_def_sups if s != "Eternal Mark") or ("Cooldown Recovery II",)
    sm_with_em_sups = sm_def_sups if "Eternal Mark" in sm_def_sups else (*sm_def_sups, "Eternal Mark")
    cyc_cf_pin = (
        (*win_bp.cyc_supports[:-1], "Pin")
        if (win_bp.cyc_supports and "Pin" not in win_bp.cyc_supports)
        else (win_bp.cyc_supports or ("Magnified Area II", "Momentum", "Burgeon II", "Pin"))
    )
    enh_cmp = {
        "chosen_enhancement_source": winner.get("clearing", {}).get("elemental_cyclone_source", "none"),
        "chosen_enhancement_mode": winner.get("clearing", {}).get("map_cyclone_enhancement_mode", "none"),
        "chosen_summary": _compact_eval_summary(winner, t, label="enhance_chosen_winner"),
        "no_setup_1btn_baseline": _eval_diag(
            dataclasses.replace(
                win_bp,
                use_blade_conduit=False,
                use_bloodied_blade=False,
                use_sand_scour=False,
                use_smark=False,
                map_stance_mode="none",
                map_charge_route="none",
            ),
            "enhance_no_setup_1btn",
            items_d=items_rare_r2,
            svs_d=(sv_raw if gs_base.ring2_mode == "rare" else sv_no_r2),
        ),
        "bereks_grip_1btn_0extra": _eval_diag(
            dataclasses.replace(
                win_bp,
                use_blade_conduit=False,
                map_stance_mode="none",
                map_charge_route="none",
            ),
            "enhance_bereks_grip_1btn",
            items_d=items_bereks_r2,
            svs_d=(sv_raw if gs_base.ring2_mode == "bereks_grip" else sv_no_r2),
        ),
        "blade_conduit_lv9_icry": _eval_diag(
            dataclasses.replace(
                win_bp,
                use_blade_conduit=True,
                bc_supports=win_bp.bc_supports or bc_def_sups,
                bc_level=9,
                bc_quality=0,
                use_icry=True,
                use_sandblast=False,
                use_bloodied_blade=False,
                use_sand_scour=False,
                use_smark=False,
                map_stance_mode="none",
                map_charge_route="none",
                spirit_preset=sp_no_wb,
            ),
            "enhance_blade_conduit_lv9_icry",
            items_d=items_rare_r2,
            svs_d=(sv_raw if gs_base.ring2_mode == "rare" else sv_no_r2),
        ),
        "blood_stance_smark_rd_rare": _eval_diag(
            dataclasses.replace(
                win_bp,
                use_blade_conduit=False,
                use_icry=True,
                use_sandblast=False,
                use_bloodied_blade=True,
                use_sand_scour=False,
                use_smark=True,
                smark_supports=sm_def_sups,
                map_stance_mode="blood",
                map_charge_route="smark_rd",
                spirit_preset=sp_no_wb,
            ),
            "enhance_blood_stance_smark_rd_rare",
            items_d=items_rare_r2,
            svs_d=(sv_raw if gs_base.ring2_mode == "rare" else sv_no_r2),
        ),
        "blood_stance_smark_only_rare": _eval_diag(
            dataclasses.replace(
                win_bp,
                use_blade_conduit=False,
                use_icry=True,
                use_sandblast=False,
                use_bloodied_blade=True,
                use_sand_scour=False,
                use_smark=True,
                smark_supports=sm_def_sups,
                map_stance_mode="blood",
                map_charge_route="smark",
                spirit_preset=sp_no_wb,
            ),
            "enhance_blood_stance_smark_only_rare",
            items_d=items_rare_r2,
            svs_d=(sv_raw if gs_base.ring2_mode == "rare" else sv_no_r2),
        ),
        "sand_stance_smark_rd_rare": _eval_diag(
            dataclasses.replace(
                win_bp,
                use_blade_conduit=False,
                use_icry=True,
                use_sandblast=False,
                use_bloodied_blade=False,
                use_sand_scour=True,
                use_smark=True,
                smark_supports=sm_def_sups,
                map_stance_mode="sand",
                map_charge_route="smark_rd",
                spirit_preset=sp_no_wb,
            ),
            "enhance_sand_stance_smark_rd_rare",
            items_d=items_rare_r2,
            svs_d=(sv_raw if gs_base.ring2_mode == "rare" else sv_no_r2),
        ),
        "blood_stance_plus_bereks": _eval_diag(
            dataclasses.replace(
                win_bp,
                use_blade_conduit=False,
                use_icry=True,
                use_bloodied_blade=True,
                use_smark=True,
                smark_supports=sm_def_sups,
                map_stance_mode="blood",
                map_charge_route="smark_rd",
                spirit_preset=sp_no_wb,
            ),
            "enhance_blood_stance_plus_bereks",
            items_d=items_bereks_r2,
            svs_d=(sv_raw if gs_base.ring2_mode == "bereks_grip" else sv_no_r2),
        ),
        "sand_stance_plus_bereks": _eval_diag(
            dataclasses.replace(
                win_bp,
                use_blade_conduit=False,
                use_icry=True,
                use_sand_scour=True,
                use_smark=True,
                smark_supports=sm_def_sups,
                map_stance_mode="sand",
                map_charge_route="smark_rd",
                spirit_preset=sp_no_wb,
            ),
            "enhance_sand_stance_plus_bereks",
            items_d=items_bereks_r2,
            svs_d=(sv_raw if gs_base.ring2_mode == "bereks_grip" else sv_no_r2),
        ),
        "chosen_mark_only_sensitivity": _eval_diag(
            dataclasses.replace(
                win_bp,
                use_smark=True,
                smark_supports=sm_def_sups,
                map_charge_route="smark",
            ),
            "enhance_chosen_mark_only_sensitivity",
        ),
        "chosen_without_eternal_mark": _eval_diag(
            dataclasses.replace(
                win_bp,
                use_smark=True,
                smark_supports=sm_no_em_sups,
            ),
            "enhance_chosen_without_eternal_mark",
        ),
        "chosen_with_eternal_mark": _eval_diag(
            dataclasses.replace(
                win_bp,
                use_smark=True,
                smark_supports=sm_with_em_sups,
            ),
            "enhance_chosen_with_eternal_mark",
        ),
        "blood_stance_plus_blade_conduit": _eval_diag(
            dataclasses.replace(
                win_bp,
                use_blade_conduit=True,
                bc_supports=win_bp.bc_supports or bc_def_sups,
                bc_level=9,
                bc_quality=0,
                use_icry=True,
                use_sandblast=False,
                use_bloodied_blade=True,
                use_sand_scour=False,
                use_smark=True,
                smark_supports=sm_def_sups,
                map_stance_mode="blood",
                map_charge_route="smark_rd",
                spirit_preset=sp_no_wb,
            ),
            "enhance_blood_stance_plus_bc",
            items_d=items_rare_r2,
            svs_d=(sv_raw if gs_base.ring2_mode == "rare" else sv_no_r2),
        ),
        "sand_stance_plus_blade_conduit": _eval_diag(
            dataclasses.replace(
                win_bp,
                use_blade_conduit=True,
                bc_supports=win_bp.bc_supports or bc_def_sups,
                bc_level=9,
                bc_quality=0,
                use_icry=True,
                use_sandblast=False,
                use_bloodied_blade=False,
                use_sand_scour=True,
                use_smark=True,
                smark_supports=sm_def_sups,
                map_stance_mode="sand",
                map_charge_route="smark_rd",
                spirit_preset=sp_no_wb,
            ),
            "enhance_sand_stance_plus_bc",
            items_d=items_rare_r2,
            svs_d=(sv_raw if gs_base.ring2_mode == "rare" else sv_no_r2),
        ),
        "combat_frenzy_pin_30sp_blood": _eval_diag(
            dataclasses.replace(
                win_bp,
                use_blade_conduit=False,
                use_icry=True,
                use_sandblast=False,
                use_bloodied_blade=True,
                use_sand_scour=False,
                use_smark=False,
                cyc_supports=cyc_cf_pin,
                map_stance_mode="blood",
                map_charge_route="combat_frenzy",
                spirit_preset=("hob_cf_berserk" if has_bm else "hob_cf_clarity1"),
            ),
            "enhance_combat_frenzy_pin_30sp",
            items_d=items_rare_r2,
            svs_d=(sv_raw if gs_base.ring2_mode == "rare" else sv_no_r2),
        ),
        "no_charge_blood_stance_control": _eval_diag(
            dataclasses.replace(
                win_bp,
                use_blade_conduit=False,
                use_icry=True,
                use_sandblast=False,
                use_bloodied_blade=True,
                use_sand_scour=False,
                use_smark=False,
                map_stance_mode="blood",
                map_charge_route="none",
                spirit_preset=sp_no_wb,
            ),
            "enhance_no_charge_control",
            items_d=items_rare_r2,
            svs_d=(sv_raw if gs_base.ring2_mode == "rare" else sv_no_r2),
        ),
        "source_note": (
            "Priority-1 datamines: Cyclone Blood-Enhanced (2.5m spiral Blood Waves every 0.62s AS-scaled, 6.0s dur) and "
            "Sand-Enhanced (0.9m->1.42m Sand Disks every 0.333s fixed, 1.2s dur, 0.15s hit, 6.0s dur) BOTH carry "
            "twister_gain_%_elemental_damage_of_corresponding_type=50 (act_str.lua:23750-23775), stacking with Berek's Grip / "
            "Blade Conduit Lv9 Shocked Ground. Strictly ZERO free charges: every map scenario starts at 0 Frenzy & 0 Rage; "
            "charges are earned via Sniper's Mark Consumption crit (1/2/3 by Normal/Rare/Unique; Eternal Mark "
            "deterministically prevents 1st Consumption so charges grant ONCE on 2nd crit if target survives, "
            "compared explicitly against removing Eternal Mark for simpler 1-crit charge acquisition), "
            "Rending Dash fresh-pack kills (1/2/3 on packs when Dash kills full-HP targets at current Rage, 0 on lone tough rare), "
            "or Combat Frenzy + Pin (30 Spirit + 1 Cyclone link, 6.1-6.4s ICD). "
            "Search-judgment clear objective blend: `_maa_loadout_objective` applies overall `pack_clear_dps=0.16` weight to "
            "`0.80*log(multi_pack_dps) + 0.10*log(sparse_packs_dps) + 0.10*log(tough_rare_dps) + log(pack_clear_mult)` "
            "(explicit search preference rather than a game fact; raw scenario DPS fields remain separate). "
            "Dec 16 leader scope limits: The Taming (3.20d, 1.0 gives 25-50% chance per element), Yoke of Suffering (7.00d, "
            "actual-ailment dependent, trades Hinekora Cannot be Evaded), Constricting Command (0.54d, reduces Surrounded threshold by 2-4 "
            "per Keywords.txt:2608-9), Greentusk (0.19d, Manifold Master allows a third set, but the swap is not part of this two-set loadout), Gladiator's Prowess "
            "(DualWieldOnly), and Blood Pool (item-triggered) are NEVER credited unconditionally."
        ),
    }

    if pool is not None:
        if win_bp.map_charge_route == "smark_rd":
            for _mn, _ml in (("without_eternal_mark", sm_no_em_sups), ("with_eternal_mark", sm_with_em_sups)):
                if _ml != sm_def_sups:
                    enh_cmp["_pre_mark_only_" + _mn] = _eval_diag(
                        dataclasses.replace(win_bp, use_smark=True, smark_supports=_ml, map_charge_route="smark"),
                        "enhance_mark_only_" + _mn,
                    )
        for _d_res in (playstyle_cmp, cyc_frontier, enh_cmp):
            for _k_res, _v_res in list(_d_res.items()):
                if isinstance(_v_res, concurrent.futures.Future):
                    _d_res[_k_res] = _v_res.result()
        assert _fut_ladder is not None and _fut_def is not None
        ladder_bench = _fut_ladder.result()
        def_stress_cmp = _fut_def.result()

    # Dash kills can bypass the Mark entirely. Compare both Mark links again
    # without Dash so the optional shortcut cannot mask a worse charge source.
    if win_bp.map_charge_route == "smark_rd":
        mark_rows = []
        for name, links in (("without_eternal_mark", sm_no_em_sups), ("with_eternal_mark", sm_with_em_sups)):
            row = enh_cmp["chosen_" + name]
            pre_cmp = enh_cmp.pop("_pre_mark_only_" + name, None)
            if not row.get("legal"):
                continue
            if links == sm_def_sups:
                comparison = enh_cmp["chosen_mark_only_sensitivity"]
            elif pre_cmp is not None:
                comparison = pre_cmp
            else:
                comparison = _eval_diag(
                    dataclasses.replace(win_bp, use_smark=True, smark_supports=links, map_charge_route="smark"),
                    "enhance_mark_only_" + name,
                    immediate=True,
                )
            if not comparison.get("legal"):
                row["rejected_reason"] = comparison.get("rejected_reason") or "mark_only_failed"
                continue
            row["mark_only_pack"] = comparison["map_scenarios"]["multi_pack_chain"]
            mark_rows.append(row)

        for row in mark_rows:
            pack = row["mark_only_pack"]
            if any(
                other["mark_only_pack"]["effective_dps"] > pack["effective_dps"]
                and other["mark_only_pack"]["enhanced_spin_uptime_frac"] > pack["enhanced_spin_uptime_frac"]
                for other in mark_rows
            ):
                row["rejected_reason"] = "lower_dps_and_stance_uptime_without_dash_kills"

    winner_qualifies_enh = bool(winner.get("clearing", {}).get("qualifies_map_and_boss_enhancement", False))
    for k_enh, row_enh in enh_cmp.items():
        if k_enh == "chosen_summary" or not isinstance(row_enh, dict):
            continue
        enh_ok = bool(row_enh.get("qualifies_map_and_boss_enhancement", False))
        row_enh["enhancement_eligible"] = enh_ok and not row_enh.get("rejected_reason")
        if winner_qualifies_enh and not row_enh["enhancement_eligible"]:
            row_enh["legal"] = False
            row_enh["rejected_reason"] = (
                row_enh.get("rejected_reason") or "no_reliable_map_and_boss_cyclone_enhancement"
            )

    enh_probe_rows = [v for k, v in enh_cmp.items() if k != "chosen_summary" and isinstance(v, dict)]
    _is_fun_comfort_winner = bool(t in ("late", "chase") and isinstance(evidence.get("fun_comfort_breakdown"), dict))
    _fc_bench_probes: list[dict[str, object]] = []
    for row in [*ladder_bench["alternatives"], *cyc_frontier.values(), *enh_probe_rows]:
        if not isinstance(row, dict) or not row.get("legal") or "within_known_budget_gate" not in row:
            continue
        if _is_fun_comfort_winner and row.get("within_known_budget_gate"):
            _b_std = float(row.get("std_eff_dps_32m") or 0.0)
            _b_exp = float(row.get("exp_eff_dps_32m") or 0.0)
            _b_clr = float(row.get("clear_dps") or 0.0)
            if _b_std > 0.0 or _b_exp > 0.0 or _b_clr > 0.0:
                _fc_bench_probes.append(
                    {
                        "label": f"bench:{row.get('id', 'probe')}",
                        "std_eff_dps_32m": _b_std,
                        "exp_eff_dps_32m": _b_exp,
                        "clear_dps": _b_clr,
                    }
                )
        if row["obj"] > ladder_bench["winner_summary"]["obj"] + 1e-5:
            if _is_fun_comfort_winner:
                row["note"] = "higher_raw_dps_obj_than_fun_comfort_winner"
            else:
                raise ValueError(f"{t} eligible benchmark {row['id']} beats the refined winner ({row['obj']})")
    if _fc_bench_probes:
        evidence["fun_comfort_benchmark_dps_probes"] = _fc_bench_probes
    evidence.update(
        {
            "ladder_support_benchmark": ladder_bench,
            "defense_stress_comparison": def_stress_cmp,
            "enhancement_route_comparison": enh_cmp,
            "pinnacle_pen_metrics": {
                "include_boss_ele_pen": True,
                "pinnacle_pen_phys_mh": round(
                    winner["defenses"].get("pinnacle_pen_phys_mh", winner["defenses"]["static_phys_mh"]), 1
                ),
                "pinnacle_pen_ele_mh": round(
                    winner["defenses"].get("pinnacle_pen_ele_mh", winner["defenses"]["static_ele_mh"]), 1
                ),
                "pinnacle_pen_chaos_mh": round(
                    winner["defenses"].get("pinnacle_pen_chaos_mh", winner["defenses"]["static_chaos_mh"]), 1
                ),
                "static_floor_ele_mh_unpenetrated": round(winner["defenses"]["static_ele_mh"], 1),
            },
            "low_button_playstyle_comparison": playstyle_cmp,
            "cyclone_aoe_dps_frontier": cyc_frontier,
        }
    )


def _benchmark_ladder_supports_and_stress(
    tier: str,
    win_bp: v4.V3Blueprint,
    winner: dict,
    win_items: list[v4.v2_mod.LiteralItem],
    win_jwls: list[je.Jewel],
    win_disc: list[str],
    win_ws1: list[str],
    win_ws2: list[str],
    win_anoint: str,
) -> dict:
    """Compare the stage winner against concrete ladder Worldcutter alternatives and conservative
    Rageforged II (0% skip, always spend 10 Rage) / Hourglass (post-expiry cooldown) stress modes."""
    alloc_n = winner["alloc_nodes"]
    t_map = winner.get("travel_allocs") or None
    out: dict[str, object] = {
        "winner_wc_supports": list(win_bp.wc_supports or ()),
        "winner_sb_supports": list(win_bp.sb_supports or ()),
        "winner_summary": _compact_eval_summary(winner, tier, label="winner"),
        "winner_rf2_hg_diag": dict(winner["offense"].get("rageforged_hourglass_diag", {})),
        "alternatives": [],
        "stress_checks": {},
    }

    def _run_probe(
        label: str,
        bp_probe: v4.V3Blueprint,
        *,
        rf2_no_skip: bool = False,
        hg_post_expiry: bool = False,
    ) -> dict:
        try:
            r = v4.simulate_v3_build_tier(
                bp_probe,
                tier,
                fixed_alloc_nodes=alloc_n,
                travel_allocs_override=t_map,
                ws2_nodes_override=win_ws2,
                ws1_nodes_override=win_ws1,
                items_override=win_items,
                jewel_loadout=win_jwls,
                disconnected_nodes=win_disc or None,
                amulet_anoint=win_anoint,
                enforce_price_cap=False,
                rageforged_no_skip=rf2_no_skip,
                hourglass_post_expiry_cd=hg_post_expiry,
            )
            row = _compact_eval_summary(r, tier, label=label)
            _price_probe(row, r, bp_probe, tier, win_items, winner)
            row["rf2_hg_diag"] = dict(r["offense"].get("rageforged_hourglass_diag", {}))
            return row
        except (ValueError, AssertionError, RuntimeError) as exc:
            return _compact_eval_summary(None, tier, label=label, err=str(exc))

    wc_thefat = (
        ("Ancestral Call II", "Burgeon II", "Heavy Swing", "Rageforged II")
        if tier in ("early", "mid")
        else ("Ancestral Call II", "Brutality II", "Burgeon II", "Heavy Swing", "Rageforged II")
    )
    wc_hg_legal = (
        ("Burgeon II", "Hourglass", "Heft", "Rageforged II")
        if tier in ("early", "mid")
        else ("Burgeon II", "Hourglass", "Heft", "Heavy Swing", "Rageforged II")
    )
    alts = [
        (
            "dec16_wc_6_thefat_ac2_brut_burg_hs_rf2",
            dataclasses.replace(win_bp, wc_supports=wc_thefat, chase_use_atalui=False),
        ),
        (
            "illegal_wc_ac2_plus_cf2_exclusion",
            dataclasses.replace(
                win_bp,
                wc_supports=(
                    "Ancestral Call II",
                    "Combo Finisher II",
                    "Burgeon II",
                    "Close Combat II",
                    "Rageforged II",
                ),
                chase_use_atalui=False,
            ),
        ),
        (
            "legal_wc_burg_hg_heft_hs_rf2",
            dataclasses.replace(
                win_bp,
                wc_supports=wc_hg_legal,
                chase_use_atalui=False,
            ),
        ),
    ]
    alt_rows: list[dict] = []
    for lbl, bp_a in alts:
        alt_rows.append(_run_probe(lbl, bp_a))
    out["alternatives"] = alt_rows

    wc_s = set(win_bp.wc_supports or ())
    sb_s = set(win_bp.sb_supports or ())
    stress: dict[str, dict] = {}
    if "Rageforged II" in wc_s or "Rageforged II" in sb_s:
        stress["rageforged_no_skip_always_spend_10"] = _run_probe("winner_rf2_no_skip_stress", win_bp, rf2_no_skip=True)
    if "Hourglass" in sb_s or "Hourglass" in wc_s:
        stress["hourglass_post_expiry_cooldown"] = _run_probe(
            "winner_hg_post_expiry_stress", win_bp, hg_post_expiry=True
        )
    out["stress_checks"] = stress
    return out


def _atomic_write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp.{os.getpid()}")
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    tmp.replace(path)


def _audit_ws_reassignments(
    prev_alloc: Sequence[str],
    prev_ws1: Sequence[str],
    prev_ws2: Sequence[str],
    next_alloc: Sequence[str],
    next_ws1: Sequence[str],
    next_ws2: Sequence[str],
    *,
    root: str = "50986",
) -> dict:
    """Separately audit `shared <-> ws1 <-> ws2` reassignments for retained nodes across a stage transition.

    Priority-1 local datamines (`data/poe2db_1.0/`) do not define whether moving an already-allocated node
    between `shared`, `ws1`, and `ws2` costs gold refund points; we track these reassignments transparently
    and separately from hard node removals and travel attribute flips.
    """
    p_ws1 = {str(n) for n in prev_ws1} - {root}
    p_ws2 = {str(n) for n in prev_ws2} - {root}
    p_shared = ({str(n) for n in prev_alloc} - p_ws2) - {root}

    n_ws1 = {str(n) for n in next_ws1} - {root}
    n_ws2 = {str(n) for n in next_ws2} - {root}
    n_shared = ({str(n) for n in next_alloc} - n_ws2) - {root}

    def _bucket(nid: str, sh: set[str], w1: set[str], w2: set[str]) -> str:
        if nid in w1:
            return "ws1"
        if nid in w2:
            return "ws2"
        if nid in sh:
            return "shared"
        return "none"

    retained = (p_shared | p_ws1 | p_ws2) & (n_shared | n_ws1 | n_ws2)
    moved: list[dict] = []
    for nid in sorted(retained, key=int):
        b0 = _bucket(nid, p_shared, p_ws1, p_ws2)
        b1 = _bucket(nid, n_shared, n_ws1, n_ws2)
        if b0 != b1:
            moved.append({"node": nid, "from": b0, "to": b1})
    return {
        "ws_reassignments_count": len(moved),
        "ws_reassignments": moved,
        "refund_rule_uncertainty": (
            "Priority-1 datamines (data/poe2db_1.0/) do not document gold refund costs for reassigning "
            "an already-allocated node between shared/ws1/ws2; reported separately from removals and travel flips."
        ),
    }


def _resolve_baseline_json_path(baseline_path: str | None = None) -> str:
    """Resolve the immutable baseline JSON path, defaulting to ``_P.MAA_RESULTS_JSON`` when ``MAA_BASELINE_JSON`` is unset."""
    if baseline_path is not None:
        return str(baseline_path).strip()
    env_raw = os.environ.get("MAA_BASELINE_JSON")
    if env_raw is not None:
        cleaned = env_raw.strip()
        return "" if cleaned.lower() in ("", "0", "none", "off", "false") else cleaned
    return str(_P.MAA_RESULTS_JSON) if _P.MAA_RESULTS_JSON.is_file() else ""


def _load_raw_incumbent_snapshot(baseline_path: str | None = None) -> dict | None:
    """Load an immutable JSON copy of the committed baseline before anything writes to disk."""
    eff_path = _resolve_baseline_json_path(baseline_path)
    if not eff_path:
        return None
    p_obj = Path(eff_path)
    if not p_obj.is_file():
        return None
    try:
        data = json.loads(p_obj.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _benchmark_incumbent_on_corrected_engine(baseline_path: str | None = None) -> dict[str, dict]:
    """Apples-to-apples evaluation of an immutable baseline JSON on the corrected engine.

    Defaults to the committed ``data/results/maa_sword_results.json`` when ``MAA_BASELINE_JSON`` is unset
    (pass ``MAA_BASELINE_JSON=none`` to disable). Evaluates BOTH:
      1. Exact baseline (`legacy_8btn`) on the corrected engine, with `economy_snapshot_2026_12_16` whole-build cost,
         button count, sustained Cyclone radius, Early->Mid respec, and explicit disqualification reasons.
      2. Simple-rotation adaptation (`simple_adapted_old_tree`) on the exact baseline tree/items/jewels.
    """
    from pathlib import Path

    from sebbuild_poe2.maa_sword import builder as _B

    eff_path = _resolve_baseline_json_path(baseline_path)
    if not eff_path:
        return {}
    p_obj = Path(eff_path)
    if not p_obj.exists():
        return {}
    try:
        old = json.loads(p_obj.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}

    def _collect_disqualifications(res_b: dict, ledger_b: dict, tier_b: str, respec_em: int | None) -> list[str]:
        reasons: list[str] = []
        if not res_b["offense"]["sustain_detail"].get("sustain_ok", False):
            reasons.append("sustain_fail")
        if res_b["spirit"]["used"] > res_b["spirit"]["total"]:
            reasons.append(f"spirit_overcap({res_b['spirit']['used']}/{res_b['spirit']['total']})")
        if not meets_survivability_floors(res_b, tier_b):
            reasons.append(_tier_gate_failure_reason(res_b, tier_b, use_search_margin=False))
        if tier_b in MAA_POB_EHP_FLOORS and not meets_ehp_qualification(res_b, tier_b, use_search_margin=False):
            reasons.append(
                f"pob_ehp_est_below_floor({res_b['defenses'].get('pob_total_ehp_est', 0.0):.1f}<{MAA_POB_EHP_FLOORS[tier_b]:.0f})"
            )
        ma_b = res_b.get("manual_actions") or {}
        boss_btns = int((ma_b.get("bossing") or {}).get("total_combat_buttons", 0))
        if boss_btns > 4:
            reasons.append(f"high_button_upkeep({boss_btns}_boss_buttons)")
        target_b = ledger_b.get("whole_build_target_div")
        if target_b is not None and float(ledger_b.get("combined_known_subtotal_div", 0.0)) > float(target_b):
            reasons.append(
                f"exceeds_whole_build_target({ledger_b['combined_known_subtotal_div']:.2f}d>{target_b:.1f}d_before_unpriced_rares)"
            )
        if respec_em is not None and respec_em > 10:
            reasons.append(f"early_to_mid_respec_exceeds_10({respec_em})")
        return reasons

    out: dict[str, dict] = {}
    early_old = old.get("early") if isinstance(old.get("early"), dict) else None
    for tier in ("early", "mid", "late", "chase"):
        d = old.get(tier)
        if not isinstance(d, dict) or not d.get("alloc_nodes"):
            continue
        respec_em_val: int | None = None
        if tier == "mid" and early_old and early_old.get("alloc_nodes"):
            try:
                rep_em_old = _B.measure_complete_stage_respec(
                    early_old["alloc_nodes"],
                    d["alloc_nodes"],
                    prev_ws1=early_old.get("weapon_set_1_nodes") or (),
                    next_ws1=d.get("weapon_set_1_nodes") or (),
                    prev_disc=early_old.get("disconnected_nodes") or (),
                    next_disc=d.get("disconnected_nodes") or (),
                    prev_asc=early_old.get("asc_nodes") or (),
                    next_asc=d.get("asc_nodes") or (),
                    prev_travel=early_old.get("travel_allocs"),
                    next_travel=d.get("travel_allocs"),
                )
                respec_em_val = int(rep_em_old.respec_points)
            except (ValueError, KeyError, AssertionError):
                respec_em_val = None
        try:
            if d.get("gear_spec"):
                r, bp, items, j_load, j_disc = _replay_tier(tier, d)
                sv_old = list((d.get("gear_spec") or {}).get("special_variants") or ())
            else:
                kl = str(d.get("karui_lesson", "kaom"))
                bp = _build_maa_base_blueprint(kl, is_v7=(tier in ("late", "chase")))
                ss = d.get("searched_supports") or {}
                bp = dataclasses.replace(
                    bp,
                    wc_supports=tuple(ss.get("Worldcutter") or d.get("wc_supports") or bp.wc_supports or ()) or None,
                    sb_supports=tuple(ss.get("Sandblast") or d.get("sb_supports") or bp.sb_supports or ()) or None,
                    bb_supports=tuple(ss.get("Bloodied Blade") or d.get("bb_supports") or bp.bb_supports or ()) or None,
                    ss_supports=tuple(ss.get("Sand Scour") or d.get("ss_supports") or bp.ss_supports or ()) or None,
                    wb_supports=tuple(ss.get("War Banner") or d.get("wb_supports") or bp.wb_supports or ()) or None,
                    chase_use_atalui=bool(d.get("chase_use_atalui", False)),
                )
                items = v4s.build_maa_tier_items(tier, use_cloak=True, use_soul_tether=False)
                j_load, j_disc = _B._deserialize_stage_jewels(d)
                sv_old = []
                r = v4.simulate_v3_build_tier(
                    bp,
                    tier,
                    fixed_alloc_nodes=d["alloc_nodes"],
                    travel_allocs_override=d.get("travel_allocs"),
                    ws2_nodes_override=d.get("weapon_set_2_nodes"),
                    ws1_nodes_override=d.get("weapon_set_1_nodes"),
                    items_override=items,
                    jewel_loadout=j_load,
                    disconnected_nodes=j_disc or (),
                    amulet_anoint=d.get("anoint_name", ""),
                    enforce_price_cap=False,
                )
            r["searched_supports"] = _support_map(bp)
            r["spirit_preset"] = str(bp.spirit_preset or "")
            r["heralds"] = list(bp.heralds)
            ledger_old = build_maa_whole_build_cost_ledger(tier, r, items, sv_old, anoint_name=d.get("anoint_name", ""))
            row = _compact_eval_summary(r, tier, label=f"incumbent_{tier}")
            row["pinnacle_pen_ele_mh"] = round(
                float(r["defenses"].get("pinnacle_pen_ele_mh", r["defenses"]["static_ele_mh"])), 1
            )
            row["pinnacle_pen_phys_mh"] = round(
                float(r["defenses"].get("pinnacle_pen_phys_mh", r["defenses"]["static_phys_mh"])), 1
            )
            row["manual_actions"] = r.get("manual_actions")
            row["known_subtotal_div"] = ledger_old["combined_known_subtotal_div"]
            row["verified_snapshot_div"] = ledger_old["verified_snapshot_div"]
            row["modeled_jewels_div"] = ledger_old["modeled_jewels_div"]
            row["whole_build_target_div"] = ledger_old["whole_build_target_div"]
            row["early_to_mid_respec"] = respec_em_val
            row["specific_disqualifications"] = _collect_disqualifications(r, ledger_old, tier, respec_em_val)

            # Also evaluate a simple-rotation adaptation on the EXACT old 71dc01d tree/items/jewels!
            try:
                bp_simple_old = dataclasses.replace(
                    bp,
                    use_bloodied_blade=False,
                    use_sand_scour=False,
                    use_smark=False,
                    use_sandblast=False,
                    use_icry=True,
                )
                r_so = v4.simulate_v3_build_tier(
                    bp_simple_old,
                    tier,
                    fixed_alloc_nodes=d["alloc_nodes"],
                    travel_allocs_override=d.get("travel_allocs"),
                    ws2_nodes_override=d.get("weapon_set_2_nodes"),
                    ws1_nodes_override=d.get("weapon_set_1_nodes"),
                    items_override=items,
                    jewel_loadout=j_load,
                    disconnected_nodes=j_disc or (),
                    amulet_anoint=d.get("anoint_name", ""),
                    enforce_price_cap=False,
                )
                r_so["searched_supports"] = dict(r["searched_supports"])
                r_so["spirit_preset"] = str(bp_simple_old.spirit_preset or "")
                r_so["heralds"] = list(bp_simple_old.heralds)
                led_so = build_maa_whole_build_cost_ledger(tier, r_so, items, (), anoint_name=d.get("anoint_name", ""))
                so_row = _compact_eval_summary(r_so, tier, label=f"simple_adapted_old_tree_{tier}")
                so_row["manual_actions"] = r_so.get("manual_actions")
                so_row["known_subtotal_div"] = led_so["combined_known_subtotal_div"]
                so_row["specific_disqualifications"] = _collect_disqualifications(r_so, led_so, tier, respec_em_val)
                row["simple_adapted_old_tree"] = so_row
            except (ValueError, AssertionError, KeyError) as exc_so:
                row["simple_adapted_old_tree"] = {
                    "id": f"simple_adapted_old_tree_{tier}",
                    "legal": False,
                    "rejected_reason": str(exc_so),
                }

            row["source_note"] = (
                f"Immutable baseline ({p_obj.name}) replayed on corrected engine (legacy tier items; "
                "reconstructed legacy item proxies labeled explicitly)."
            )
            out[tier] = row
        except (ValueError, AssertionError, KeyError) as exc:
            out[tier] = {"id": f"incumbent_{tier}", "legal": False, "rejected_reason": str(exc)}
    return out


def _tier_cache_input_files() -> tuple[Path, ...]:
    """Enumerate ALL relevant MAA modules, core modules, economy snapshots, and tree data for content-addressed caching."""
    maa_dir = Path(__file__).resolve().parent
    core_dir = Path(_P.REPO_ROOT) / "src" / "sebbuild_poe2" / "core"
    files: list[Path] = sorted(maa_dir.glob("*.py")) + sorted(core_dir.glob("*.py"))
    files.extend(
        [
            Path(_P.REPO_ROOT) / "src" / "sebbuild_poe2" / "invoker" / "economy_snapshot_2026_12_18.json",
            Path(_P.POE2DB_DIR) / "special_variant_market_2026-12-16.json",
            Path(_P.TREE_JSON),
        ]
    )
    return tuple(files)


def _early_anchor_digest(early_anchor: dict | None) -> str:
    """Deterministic SHA-256 over Early anchor progression & build fields that constrain Mid."""
    if not isinstance(early_anchor, dict):
        return "none"
    sig = {
        "alloc_nodes": sorted({str(n) for n in (early_anchor.get("alloc_nodes") or ())}, key=int),
        "ws1": sorted({str(n) for n in (early_anchor.get("weapon_set_1_nodes") or ())}, key=int),
        "ws2": sorted({str(n) for n in (early_anchor.get("weapon_set_2_nodes") or ())}, key=int),
        "disc": sorted({str(n) for n in (early_anchor.get("disconnected_nodes") or ())}, key=int),
        "asc_nodes": sorted({str(n) for n in (early_anchor.get("asc_nodes") or ())}, key=int),
        "gear_spec": early_anchor.get("gear_spec"),
        "spirit_preset": early_anchor.get("spirit_preset"),
        "rotation_flags": (early_anchor.get("manual_actions") or {}).get("rotation_flags"),
    }
    return hashlib.sha256(json.dumps(sig, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _json_digest(obj: object | None) -> str:
    if obj is None:
        return "none"
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()


def compute_tier_cache_fingerprint(
    tier: str,
    *,
    early_anchor: dict | None = None,
    incumbent_baseline: dict | None = None,
    seed_res: dict | None = None,
) -> str:
    """Compute a content-addressed SHA-256 key over ALL mechanics/core/item/pricing/search inputs."""
    t = tier.strip().lower()
    h = hashlib.sha256()
    h.update(f"maa_tier_cache_v3:{t}\n".encode())
    for fp in _tier_cache_input_files():
        h.update(str(fp.relative_to(_P.REPO_ROOT) if fp.is_relative_to(_P.REPO_ROOT) else fp.name).encode("utf-8"))
        h.update(b":")
        if fp.exists():
            h.update(hashlib.sha256(fp.read_bytes()).hexdigest().encode("ascii"))
        else:
            h.update(b"MISSING")
        h.update(b"\n")
    settings_sig = {
        "weights": MAA_OBJECTIVE_WEIGHTS,
        "targets": MAA_WHOLE_BUILD_TARGETS_DIV,
        "jewel_subcaps": MAA_WHOLE_BUILD_JEWEL_SUBCAPS_DIV,
        "known_caps": MAA_WHOLE_BUILD_KNOWN_SUBTOTAL_CAPS_DIV,
        "lineage_caps": MAA_LINEAGE_SUPPORT_BUDGET_DIV,
        "anoint_caps": MAA_ANOINT_BUDGET_DIV,
    }
    h.update(f"settings:{_json_digest(settings_sig)}\n".encode())
    h.update(f"incumbent:{_json_digest(incumbent_baseline)}\n".encode())
    h.update(f"seed:{_json_digest(seed_res)}\n".encode())
    if t == "mid":
        h.update(f"early_anchor:{_early_anchor_digest(early_anchor)}\n".encode())
    return h.hexdigest()


def _tier_cache_path(cache_dir: Path, tier: str, fingerprint: str) -> Path:
    return cache_dir / f"{tier.strip().lower()}_{fingerprint[:16]}.json"


_TIER_ITEMS_CACHE: dict[tuple, tuple] = {}


def resolve_replay_heralds(payload: Mapping[str, object]) -> tuple[str, ...]:
    """Normalize `heralds` using the exact replay default (`('Herald of Blood',)` when absent/`None`; preserves `[]`)."""
    if "heralds" in payload and payload["heralds"] is not None:
        return tuple(str(h) for h in payload["heralds"])
    return ("Herald of Blood",)


def _replay_tier(
    tier: str,
    payload: dict,
    *,
    stress: bool = False,
    impale_max_states: int = 160,
    marginal_probe: bool = False,
    ehp_only_probe: bool = False,
    ws1_clear_probe: bool = False,
):
    from sebbuild_poe2.maa_sword import builder as B

    anoint = str(payload.get("anoint_name") or "")
    gs_d_raw = payload.get("gear_spec") or {}
    items_key = (
        tier,
        anoint,
        str(payload.get("arch_id") or ""),
        bool(payload.get("chase_use_atalui", False)),
        str(payload.get("karui_lesson") or "kaom"),
        str(payload.get("defensive_style") or "bait_and_switch"),
        json.dumps(gs_d_raw, sort_keys=True),
        json.dumps(payload.get("literal_items_override") or None, sort_keys=True),
    )
    cached_items = _TIER_ITEMS_CACHE.get(items_key)
    if cached_items is None:
        items = B._rebuild_tier_items_from_raw(tier, payload, anoint_name=anoint)
        if len(_TIER_ITEMS_CACHE) < 1024:
            _TIER_ITEMS_CACHE[items_key] = tuple(items)
    else:
        items = list(cached_items)
    jwls, disc = B._deserialize_stage_jewels(payload)
    rot_f = (payload.get("manual_actions") or {}).get("rotation_flags") or {}
    ss = payload.get("searched_supports") or {}
    bp0 = next(b for b in v4.get_v3_blueprints() if b.key == "master_at_arms_blood_sand_sword")
    gs_d = payload.get("gear_spec") or {}
    sustain_m = str(gs_d.get("sustain_mode", ""))
    amode = (
        "armour_bp_passive" if sustain_m == "passive_bm" else ("armour_mana" if sustain_m == "mana" else "armour_bp")
    )
    asc_n = list(payload.get("asc_nodes") or _MAA_ASC_FULL_12)
    _rep_asc_id, _rep_asc_name, _, _rep_asc_start = v4.resolve_duelist_asc_meta(asc_n, payload)
    _is_knight_rep = _rep_asc_id == "Duelist2"
    _rep_gb = bool(payload.get("giants_blood", gs_d.get("giants_blood", False)))
    _rep_om = str(gs_d.get("offhand_mode") or "none").strip().lower()
    _rep_wmode = str(
        payload.get("weapon_mode")
        or (
            "crit_dw_2h" if (_rep_gb and _rep_om in ("same_2h", "rare_2h", "agnar", "sable_edge", "oro")) else "crit_2h"
        )
    )
    _rep_lav = bool(payload.get("use_laviangas", gs_d.get("use_laviangas", False)))
    _rep_heralds = resolve_replay_heralds(payload)
    _rep_ap_key = str(payload.get("asc_preset") or "")
    if "squire_skills" in payload and payload["squire_skills"] is not None:
        _rep_squire_skills = tuple(str(s) for s in payload["squire_skills"])
    elif _rep_ap_key in _MAA_ASC_PRESETS:
        _rep_squire_skills = tuple(_MAA_ASC_PRESETS[_rep_ap_key].get("squire_skills") or ())
    else:
        _rep_squire_skills = ()
    sp_pre = str(payload.get("spirit_preset") or "")
    bp_rep = dataclasses.replace(
        bp0,
        asc_id=_rep_asc_id,
        asc_name=_rep_asc_name,
        asc_start=_rep_asc_start,
        extra_passive_pts=v4.compute_asc_extra_passive_pts(asc_n, _rep_asc_id),
        weapon_mode=_rep_wmode,
        giants_blood=_rep_gb,
        armor_mode=amode,
        asc_nodes=asc_n,
        lucky_phys=("13437" in asc_n) and (not _is_knight_rep),
        use_malice_impale=("8478" in asc_n) and (not _is_knight_rep),
        vaal_fire_leech=("1718" in asc_n) and (not _is_knight_rep),
        karui_phys_pct=(15.0 if ("49874" in asc_n and not _is_knight_rep) else 0.0),
        asc_flat_life=(200.0 if ("49874" in asc_n and not _is_knight_rep) else 0.0),
        weapon_attr_red_pct=(0.0 if _is_knight_rep else 20.0),
        defensive_style=str(payload.get("defensive_style") or ("none" if _is_knight_rep else "bait_and_switch")),
        formative_years=str(payload.get("formative_years") or ("none" if _is_knight_rep else "pit_fighter")),
        knight_standard=str(payload.get("knight_standard") or "none"),
        knight_crusade_mode=str(payload.get("knight_crusade_mode") or "boss_dmg"),
        squire_skills=_rep_squire_skills,
        spirit_preset=sp_pre or None,
        heralds=_rep_heralds,
        use_laviangas=_rep_lav,
        use_her_decl=False,
        use_icry=bool(rot_f.get("use_icry", True)),
        use_blade_conduit=bool(rot_f.get("use_blade_conduit", False)),
        use_sandblast=bool(rot_f.get("use_sandblast", True)),
        use_bloodied_blade=bool(rot_f.get("use_bloodied_blade", True)),
        use_sand_scour=bool(rot_f.get("use_sand_scour", True)),
        use_smark=bool(rot_f.get("use_smark", True)),
        use_blink=bool(rot_f.get("use_blink", False)),
        use_defiance_banner=bool(rot_f.get("use_defiance_banner", False)),
        use_echoing_strikes=bool(rot_f.get("use_echoing_strikes", False)),
        use_shock_and_awe=bool(rot_f.get("use_shock_and_awe", False)),
        use_slicing_winds=bool(rot_f.get("use_slicing_winds", False)),
        use_blood_rage=bool(rot_f.get("use_blood_rage", False)),
        blood_rage_supports=tuple(ss.get("Blood Rage") or payload.get("blood_rage_supports") or ()) or None,
        use_ancestral_cry=bool(rot_f.get("use_ancestral_cry", False)),
        use_seething_metal=bool(
            rot_f.get("use_seething_metal", False)
            or ("Seething Metal" in (payload.get("active_spirit_gems") or ()))
            or ("seething" in str(payload.get("spirit_preset") or "").lower().split("_"))
        ),
        use_rain_of_steel=bool(rot_f.get("use_rain_of_steel", False)),
        use_gladiators_prowess=bool(rot_f.get("use_gladiators_prowess", False)),
        use_ws3_greentusk=bool(
            (
                bool(gs_d["use_ws3_greentusk"])
                if "use_ws3_greentusk" in gs_d
                else bool(rot_f.get("use_ws3_greentusk", False))
            )
            and str(
                payload.get("warband_choice")
                or (
                    _MAA_ASC_PRESETS[_rep_ap_key].get("warband_choice", "none")
                    if _rep_ap_key in _MAA_ASC_PRESETS
                    else "none"
                )
            )
            .strip()
            .lower()
            in ("", "none")
        ),
        engage_supports=tuple(ss.get("Engage") or payload.get("engage_supports") or ()) or None,
        use_rending_dash=bool(rot_f.get("use_rending_dash", True)),
        use_blasphemy=bool(rot_f.get("use_blasphemy", False)),
        blasphemy_curse=str(rot_f.get("blasphemy_curse") or payload.get("blasphemy_curse") or ""),
        use_coc_comet=bool(rot_f.get("use_coc_comet", False) or str(gs_d.get("amulet_mode", "")) == "absent_coc"),
        use_cradle_of_blood=bool(payload.get("use_cradle_of_blood", gs_d.get("use_cradle_of_blood", False))),
        clear_skill_mode=str(payload.get("clear_skill_mode") or "cyclone"),
        ws1_sword_base=str(payload.get("ws1_sword_base") or gs_d.get("ws1_sword_base") or ""),
        warband_choice=str(
            payload.get("warband_choice")
            or (
                _MAA_ASC_PRESETS[_rep_ap_key].get("warband_choice", "none")
                if _rep_ap_key in _MAA_ASC_PRESETS
                else "none"
            )
        ),
        eviscerate_supports=tuple(ss.get("Eviscerate") or payload.get("eviscerate_supports") or ()) or None,
        infernal_step_supports=tuple(ss.get("Infernal Step") or payload.get("infernal_step_supports") or ()) or None,
        seething_supports=tuple(ss.get("Seething Metal") or payload.get("seething_supports") or ()) or None,
        rain_of_steel_supports=tuple(ss.get("Rain of Steel") or payload.get("rain_of_steel_supports") or ()) or None,
        blade_plunge_supports=tuple(ss.get("Blade Plunge") or payload.get("blade_plunge_supports") or ()) or None,
        fangs_of_agnar_supports=tuple(ss.get("Fangs of Agnar") or payload.get("fangs_of_agnar_supports") or ()) or None,
        chariot_supports=tuple(ss.get("Liberator's Chariot") or payload.get("chariot_supports") or ()) or None,
        ancestral_cry_supports=tuple(ss.get("Ancestral Cry") or payload.get("ancestral_cry_supports") or ()) or None,
        v7_maa_supports=(tier in ("late", "chase")),
        boss_all_ws2=True,
        clear_cyclone_ws1=bool(payload.get("clear_cyclone_ws1", False)),
        cc2_dist_m=1.25,
        chase_use_atalui=bool(payload.get("chase_use_atalui", False)),
        karui_lesson=str(payload.get("karui_lesson") or "kaom"),
        wc_supports=tuple(ss["Worldcutter"]) if ss.get("Worldcutter") else None,
        sb_supports=tuple(ss["Sandblast"]) if ss.get("Sandblast") else None,
        bb_supports=tuple(ss["Bloodied Blade"]) if ss.get("Bloodied Blade") else None,
        ss_supports=tuple(ss["Sand Scour"]) if ss.get("Sand Scour") else None,
        wb_supports=tuple(ss["War Banner"]) if ss.get("War Banner") else None,
        cyc_supports=tuple(ss.get("Cyclone") or payload.get("cyc_supports") or ()) or None,
        icry_supports=tuple(ss.get("Infernal Cry") or payload.get("icry_supports") or ()) or None,
        bc_supports=tuple(ss.get("Blade Conduit") or payload.get("bc_supports") or ()) or None,
        smark_supports=tuple(ss.get("Sniper's Mark") or payload.get("smark_supports") or ()) or None,
        berserk_supports=tuple(ss.get("Berserk") or ()),
        blink_supports=tuple(ss.get("Blink") or ()) or None,
        defiance_banner_supports=tuple(ss.get("Defiance Banner") or ()) or None,
        echoing_strikes_supports=tuple(ss.get("Echoing Strikes") or ()) or None,
        shock_and_awe_supports=tuple(ss.get("Shock and Awe") or ()) or None,
        slicing_winds_supports=tuple(ss.get("Slicing Winds") or ()) or None,
        maim_on_herald="Maim" in (ss.get("Herald of Blood") or ()),
        rd_supports=tuple(ss.get("Rending Dash") or payload.get("rd_supports") or ()) or None,
        map_stance_mode=str(rot_f.get("map_stance_mode") or payload.get("map_stance_mode") or "none"),
        map_charge_route=str(rot_f.get("map_charge_route") or payload.get("map_charge_route") or "none"),
        gear_profile=str(payload.get("arch_id") or ""),
    )
    r_chk = v4.simulate_v3_build_tier(
        bp_rep,
        tier,
        fixed_alloc_nodes=list(payload["alloc_nodes"]),
        ws2_nodes_override=list(payload["weapon_set_2_nodes"]),
        ws1_nodes_override=list(payload["weapon_set_1_nodes"]),
        items_override=items,
        jewel_loadout=jwls,
        disconnected_nodes=disc,
        impale_max_states=impale_max_states,
        amulet_anoint=anoint,
        enforce_price_cap=bool(jwls),
        travel_allocs_override=payload.get("travel_allocs"),
        include_stress_replay=stress,
        _allow_disconnected_probe=marginal_probe,
        _ehp_only_probe=ehp_only_probe,
        _ws1_clear_probe=ws1_clear_probe,
    )
    return r_chk, bp_rep, items, jwls, disc


def _verify_cached_tier_winner(tier: str, payload: dict) -> tuple[bool, str]:
    """Replay the cached tier winner on the live simulator to guarantee zero unverified cached winners."""
    try:
        r_chk, *_ = _replay_tier(tier, payload)
        if not r_chk["offense"]["sustain_detail"].get("sustain_ok", False):
            return False, "replay_sustain_fail"
        if r_chk["spirit"]["used"] > r_chk["spirit"]["total"]:
            return False, "replay_spirit_overcap"
        if not meets_all_tier_gates(r_chk, tier, use_search_margin=False):
            return False, "replay_floor_or_ehp_fail"
        obj_saved = _maa_loadout_objective(payload)
        obj_live = _maa_loadout_objective(r_chk)
        if abs(obj_live - obj_saved) > 1e-3:
            return False, f"replay_objective_drift({obj_live:.5f}!={obj_saved:.5f})"
        return True, "ok"
    except (ValueError, KeyError, AssertionError, RuntimeError) as exc:
        return False, f"replay_exc:{exc}"


def load_verified_tier_cache(
    cache_dir: Path | None,
    tier: str,
    *,
    early_anchor: dict | None = None,
    incumbent_baseline: dict | None = None,
    seed_res: dict | None = None,
) -> dict | None:
    """Load an input-keyed tier cache ONLY when its SHA-256 fingerprint matches AND live winner replay passes."""
    if cache_dir is None:
        return None
    fp = compute_tier_cache_fingerprint(
        tier, early_anchor=early_anchor, incumbent_baseline=incumbent_baseline, seed_res=seed_res
    )
    t_path = _tier_cache_path(cache_dir, tier, fp)
    if not t_path.exists():
        return None
    try:
        payload = json.loads(t_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict) or payload.get("cache_fingerprint") != fp:
        return None
    if tier.strip().lower() == "mid" and payload.get("early_anchor_sha") != _early_anchor_digest(early_anchor):
        return None
    ok, reason = _verify_cached_tier_winner(tier, payload)
    if not ok:
        print(f"  [{tier.upper():5s}] Rejected cached tier {t_path.name}: {reason}", flush=True)
        return None
    return payload


def save_verified_tier_cache(
    cache_dir: Path | None,
    tier: str,
    res: dict,
    *,
    early_anchor: dict | None = None,
    incumbent_baseline: dict | None = None,
    seed_res: dict | None = None,
) -> Path | None:
    """Atomically persist an input-keyed tier result tagged with its exact SHA-256 fingerprint."""
    if cache_dir is None:
        return None
    cache_dir.mkdir(parents=True, exist_ok=True)
    fp = compute_tier_cache_fingerprint(
        tier, early_anchor=early_anchor, incumbent_baseline=incumbent_baseline, seed_res=seed_res
    )
    out = dict(res)
    out["cache_fingerprint"] = fp
    if tier.strip().lower() == "mid":
        out["early_anchor_sha"] = _early_anchor_digest(early_anchor)
    t_path = _tier_cache_path(cache_dir, tier, fp)
    _atomic_write_json(t_path, out)
    return t_path


def refine_tier_simple_playstyle_and_aoe(
    tier: str,
    seed_res: dict,
    tg: v4.TreeGraph,
    pool: concurrent.futures.ProcessPoolExecutor,
    *,
    early_anchor: dict | None = None,
    incumbent_baseline: dict | None = None,
) -> dict:
    """Focused finalist refinement enforcing simple low-button gameplay (2 core + <=2 light setups) & max-feasible Cyclone AoE.

    Reuses the cold-run tier winner's EHP-qualified architecture/tree/sockets while performing an exact,
    deterministic sweep over:
      1. Compliant simple low-button playstyles (`simple_icry_wb`, `simple_icry_sb`, `simple_icry_only`)
         across adapted Spirit presets and legality-verified 5-link Worldcutter & Cyclone supports.
      2. Weapon Set I Clear AoE + MS re-optimization (removing dead Projectile nodes and capturing adjacent
         sustained AoE clusters at 0% Boss DPS cost, respecting `Early -> Mid` <= 10 combined node changes!).
      3. Full 9-family Jewel search (including `Ruby Blasting` + `Time-Lost Ruby Blasting` + `Heart of the Well`),
         Amulet Anoint search, and verified `core.special_variants` evaluation.
      4. Transparent recording of low-button vs legacy-8-button comparison, Cyclone AoE/DPS frontier, and the
         public Lv95 Witchhunter `095a3f50f92c` Cyclone link diagnostic on our matched kit.
    """
    from sebbuild_poe2.maa_sword import builder as B

    t0 = time.time()
    t = tier.strip().lower()
    root = "50986"
    anoint0 = str(seed_res.get("anoint_name") or "")
    gs_raw = dict(seed_res.get("gear_spec") or {})
    # Strip any prior special_variants so `gs0` represents the clean base gear spec; final adopted variants are
    # written back into `out["gear_spec"]["special_variants"]` so `builder._rebuild_tier_items_from_raw` round-trips 100% identically!
    gs_raw.pop("special_variants", None)
    gs0 = v4s.MaaGearSpec(**gs_raw) if gs_raw else v4s.MaaGearSpec()
    has_bm = gs0.sustain_mode in ("blood_magic", "passive_bm")
    items0 = v4s.build_maa_architecture_items(t, gs0, anoint_name=anoint0)
    jwls0, disc0 = B._deserialize_stage_jewels(seed_res)
    jwls0 = tuple(jwls0 or ())
    alloc0 = sorted({str(n) for n in seed_res["alloc_nodes"]}, key=int)
    ws1_0 = sorted({str(n) for n in seed_res["weapon_set_1_nodes"]}, key=int)
    ws2_0 = sorted({str(n) for n in seed_res["weapon_set_2_nodes"]}, key=int)

    # Unified whole-build budget constraint (no rigid per-slot jewel sub-cap; uses single stage ceiling).
    known_subtotal_cap = MAA_WHOLE_BUILD_KNOWN_SUBTOTAL_CAPS_DIV.get(t)
    is_budget_capped = known_subtotal_cap is not None
    pool_rb_seed = je.load_standard_rare_jewel_pool()

    def _mk_rare_mod(bt_m: str, sk_m: str, at_m: str) -> je.RareJewelMod:
        sp_m = pool_rb_seed[bt_m][je.canonical_rare_jewel_stat_key(sk_m)]
        val_m = TOH.realistic_roll_value(sp_m.min_val, sp_m.max_val, t, step=1.0)
        return je.RareJewelMod(sk_m, val_m, at_m, v4.compute_rare_mod_roll_quality(bt_m, sk_m, val_m))

    js_sockets_seed = sorted({n for n in alloc0 if tg.eff_nodes.get(n, {}).get("isJewelSocket")}, key=int)
    if is_budget_capped and js_sockets_seed:
        # Honest budget seed (~0.9-1.1 Div for 3x 2-mod rares) so support & Spirit screening NEVER leans on overbudget
        # Heart of the Well / Megalomaniac stats before the budget-capped jewel search!
        screen_jwls: tuple[je.Jewel, ...] = tuple(
            je.StandardRareJewel(
                "Ruby" if i_s == 0 else "Emerald",
                sid_s,
                (_mk_rare_mod("Ruby", "inc_aoe", "prefix"), _mk_rare_mod("Ruby", "max_rage", "prefix"))
                if i_s == 0
                else (
                    _mk_rare_mod("Emerald", "inc_evasion", "prefix"),
                    _mk_rare_mod("Emerald", "inc_crit_dmg", "suffix"),
                ),
            )
            for i_s, sid_s in enumerate(js_sockets_seed)
        )
        screen_disc: tuple[str, ...] = ()
    else:
        screen_jwls = jwls0
        screen_disc = tuple(disc0)

    bp0 = next(b for b in v4.get_v3_blueprints() if b.key == "master_at_arms_blood_sand_sword")
    bp_seed = dataclasses.replace(
        B._build_endgame_blueprint_from_raw(
            seed_res,
            maa_v6=bp0,
            is_v7=(t in ("late", "chase")),
            eff_karui=str(seed_res.get("karui_lesson") or "kaom"),
            chase_atalui_flag=bool(seed_res.get("chase_use_atalui", False)),
        ),
        clear_cyclone_ws1=True,
        gear_profile=str(seed_res.get("arch_id") or ""),
    )

    # 1. Re-optimize WS1 Clear Passives with upgraded sustained AoE priority & dead Projectile node filter!
    #    Preserve exact Early WS1/WS2 when `t == "mid"` so `Early -> Mid` combined changed nodes stay <= 10!
    js_set = {n for n in alloc0 if tg.eff_nodes.get(n, {}).get("isJewelSocket")}
    if t == "mid" and early_anchor is not None:
        ws1_aoe = sorted({str(n) for n in early_anchor["weapon_set_1_nodes"]}, key=int)
        ws2_aoe = sorted({str(n) for n in early_anchor["weapon_set_2_nodes"]}, key=int)
        # Ensure Mid's alloc0 contains ws2_aoe, is disjoint from ws1_aoe, AND shared tree (alloc0 - ws2_aoe) stays connected!
        _mid_sh_cand = set(alloc0) - set(ws2_aoe)
        if not (
            set(ws2_aoe) <= set(alloc0)
            and not (set(ws1_aoe) & set(alloc0))
            and tg.is_connected(_mid_sh_cand)
            and tg.is_connected(_mid_sh_cand | set(ws1_aoe))
        ):
            ws1_aoe, ws2_aoe = ws1_0, ws2_0
    else:
        best_ws_pair = (ws1_0, ws2_0)
        best_ws_aoe = -1.0
        _ws_legal_cap = M.CAMPAIGN_QUEST_PASSIVES + sum(
            int(v4.RAW_NODES[str(n)].get("weaponPassivePointsGranted", 0))
            for n in bp_seed.asc_nodes
            if str(n) in v4.RAW_NODES
        )
        if t == "early":
            # Act 6 has 89 passives; cap Early's WS1/WS2 split so >= 89 shared nodes remain for 0-move Act 6 -> Early!
            _ws_legal_cap = min(_ws_legal_cap, max(8, len(alloc0) - 89))
        _ws_k_cands = sorted(
            {
                min(_ws_legal_cap, len(ws1_0)),
                min(_ws_legal_cap, len(ws1_0) + 4),
                min(_ws_legal_cap, len(ws1_0) + 8),
                _ws_legal_cap,
            }
        )
        for k_ws in _ws_k_cands:
            try:
                w1_c, w2_c = find_connected_ws1_clear_split(
                    alloc0,
                    k_ws,
                    root,
                    tg,
                    js_set,
                    set(ws2_0),
                    has_blood_magic=has_bm,
                )
            except (AssertionError, ValueError):
                continue
            sh_c = set(alloc0) - set(w2_c)
            st1_c, _ = v4.parse_v3_passive_stats(sorted(sh_c | set(w1_c), key=int), tg.eff_nodes)
            aoe_c = float(st1_c["inc_aoe"]) + 0.35 * float(st1_c["inc_ms"] + st1_c["killed_recently_ms"])
            if aoe_c > best_ws_aoe:
                best_ws_aoe = aoe_c
                best_ws_pair = (w1_c, w2_c)
        ws1_aoe, ws2_aoe = best_ws_pair

    # 2. Evaluate ALL legal usable mapping & bossing routes without arbitrary 1-button exclusion!
    #    Competes:
    #      - No-setup 1-button & Elemental (`Blade Conduit` Lv9 / `Berek's Grip`) baselines
    #      - `Bloodied Blade -> Cyclone` (Blood Stance, earned charges via `Sniper's Mark` + `Rending Dash` or `Sniper's Mark`-only)
    #      - `Sand Scour -> Cyclone` (Sand Stance, earned charges via `Sniper's Mark` + `Rending Dash`)
    #      - Combined Stance + Elemental (`Blood/Sand + Berek's Grip` and `Blood/Sand + Blade Conduit` Lv9)
    #      - Dual-stance bossing (`Bloodied Blade` map/boss Cyclone + `Sand Scour` Worldcutter + `Infernal Cry`)
    _seed_sp = str(bp_seed.spirit_preset or "").strip()
    _seed_sp_has_wb = "wb" in set(_seed_sp.lower().split("_"))
    _sp_no_wb_base = (
        (
            ("hob_berserk_prec1", "hob_attr_vit2", "hob_vit2", "hob_clarity1_vit1")
            if tier == "early"
            else ("hob_berserk_prec1", "hob_vit2", "hob_clarity1_vit1")
        )
        if not has_bm
        else (
            ("hob_berserk_vit2", "hob_attr_vit2", "hob_berserk_prec1", "hob_vit2")
            if tier == "early"
            else ("hob_berserk_vit2", "hob_berserk_prec1", "hob_vit2")
        )
    )
    _sp_wb_base = (
        ("hob_wb_berserk_prec1", "hob_wb_vit1", "hob_wb_clarity1")
        if not has_bm
        else ("hob_wb_berserk_prec1", "hob_wb_vit1", "hob_wb_berserk_vit2")
    )
    _sp_no_wb = tuple(dict.fromkeys(((_seed_sp,) if (_seed_sp and not _seed_sp_has_wb) else ()) + _sp_no_wb_base))
    _sp_wb = tuple(dict.fromkeys(((_seed_sp,) if (_seed_sp and _seed_sp_has_wb) else ()) + _sp_wb_base))
    simple_profiles: list[tuple[str, dict, tuple[str, ...], str]] = [
        # --- No-setup / 1-button baselines (any Ring2) ---
        (
            "simple_icry_wb",
            {
                "use_bloodied_blade": False,
                "use_sand_scour": False,
                "use_smark": False,
                "use_sandblast": False,
                "use_icry": True,
                "use_blade_conduit": False,
                "map_stance_mode": "none",
                "map_charge_route": "none",
            },
            _sp_wb,
            "any",
        ),
        (
            "simple_icry_sb",
            {
                "use_bloodied_blade": False,
                "use_sand_scour": False,
                "use_smark": False,
                "use_sandblast": True,
                "use_icry": True,
                "use_blade_conduit": False,
                "map_stance_mode": "none",
                "map_charge_route": "none",
            },
            _sp_no_wb,
            "any",
        ),
        (
            "simple_icry_only",
            {
                "use_bloodied_blade": False,
                "use_sand_scour": False,
                "use_smark": False,
                "use_sandblast": False,
                "use_icry": True,
                "use_blade_conduit": False,
                "map_stance_mode": "none",
                "map_charge_route": "none",
            },
            _sp_no_wb,
            "any",
        ),
        (
            "simple_smark_ss_1btn",
            {
                "use_bloodied_blade": False,
                "use_sand_scour": True,
                "use_smark": True,
                "use_sandblast": False,
                "use_icry": False,
                "use_blade_conduit": False,
                "map_stance_mode": "none",
                "map_charge_route": "none",
            },
            _sp_no_wb,
            "bereks",
        ),
        # --- Elemental Blade Conduit Lv9 (rare Ring2 only) ---
        (
            "simple_icry_bc",
            {
                "use_bloodied_blade": False,
                "use_sand_scour": False,
                "use_smark": False,
                "use_sandblast": False,
                "use_icry": True,
                "use_blade_conduit": True,
                "map_stance_mode": "none",
                "map_charge_route": "none",
            },
            _sp_no_wb,
            "rare",
        ),
        (
            "simple_bc_wb",
            {
                "use_bloodied_blade": False,
                "use_sand_scour": False,
                "use_smark": False,
                "use_sandblast": False,
                "use_icry": False,
                "use_blade_conduit": True,
                "map_stance_mode": "none",
                "map_charge_route": "none",
            },
            _sp_wb,
            "rare",
        ),
        # --- Bloodied Blade -> Cyclone (earned charges: Sniper's Mark + Rending Dash; standalone OR + Berek's!) ---
        (
            "stance_bb_smark_rd_icry",
            {
                "use_bloodied_blade": True,
                "use_sand_scour": False,
                "use_smark": True,
                "use_sandblast": False,
                "use_icry": True,
                "use_blade_conduit": False,
                "map_stance_mode": "blood",
                "map_charge_route": "smark_rd",
            },
            _sp_no_wb,
            "any",
        ),
        (
            "stance_bb_smark_only_icry",
            {
                "use_bloodied_blade": True,
                "use_sand_scour": False,
                "use_smark": True,
                "use_sandblast": False,
                "use_icry": True,
                "use_blade_conduit": False,
                "map_stance_mode": "blood",
                "map_charge_route": "smark",
            },
            _sp_no_wb,
            "any",
        ),
        (
            "stance_bb_ss_smark_rd_icry",
            {
                "use_bloodied_blade": True,
                "use_sand_scour": True,
                "use_smark": True,
                "use_sandblast": False,
                "use_icry": True,
                "use_blade_conduit": False,
                "map_stance_mode": "blood",
                "map_charge_route": "smark_rd",
            },
            _sp_no_wb,
            "any",
        ),
        (
            "stance_bb_smark_rd_bc",
            {
                "use_bloodied_blade": True,
                "use_sand_scour": False,
                "use_smark": True,
                "use_sandblast": False,
                "use_icry": True,
                "use_blade_conduit": True,
                "map_stance_mode": "blood",
                "map_charge_route": "smark_rd",
            },
            _sp_no_wb,
            "rare",
        ),
        # --- Sand Scour -> Cyclone (earned charges: Sniper's Mark + Rending Dash; standalone OR + Berek's!) ---
        (
            "stance_ss_smark_rd_icry",
            {
                "use_bloodied_blade": False,
                "use_sand_scour": True,
                "use_smark": True,
                "use_sandblast": False,
                "use_icry": True,
                "use_blade_conduit": False,
                "map_stance_mode": "sand",
                "map_charge_route": "smark_rd",
            },
            _sp_no_wb,
            "any",
        ),
        (
            "stance_ss_smark_rd_only",
            {
                "use_bloodied_blade": False,
                "use_sand_scour": True,
                "use_smark": True,
                "use_sandblast": False,
                "use_icry": False,
                "use_blade_conduit": False,
                "map_stance_mode": "sand",
                "map_charge_route": "smark_rd",
            },
            _sp_no_wb,
            "any",
        ),
        (
            "stance_ss_smark_rd_bc",
            {
                "use_bloodied_blade": False,
                "use_sand_scour": True,
                "use_smark": True,
                "use_sandblast": False,
                "use_icry": True,
                "use_blade_conduit": True,
                "map_stance_mode": "sand",
                "map_charge_route": "smark_rd",
            },
            _sp_no_wb,
            "rare",
        ),
    ]
    if t in ("late", "chase"):
        simple_profiles.extend(
            [
                (
                    "stance_ss_smark_rd_icry_sb",
                    {
                        "use_bloodied_blade": False,
                        "use_sand_scour": True,
                        "use_smark": True,
                        "use_sandblast": True,
                        "use_icry": True,
                        "use_blade_conduit": False,
                        "map_stance_mode": "sand",
                        "map_charge_route": "smark_rd",
                    },
                    _sp_no_wb,
                    "any",
                ),
                (
                    "stance_bb_ss_smark_rd_icry_sb",
                    {
                        "use_bloodied_blade": True,
                        "use_sand_scour": True,
                        "use_smark": True,
                        "use_sandblast": True,
                        "use_icry": True,
                        "use_blade_conduit": False,
                        "map_stance_mode": "blood",
                        "map_charge_route": "smark_rd",
                    },
                    _sp_no_wb,
                    "any",
                ),
            ]
        )

    # Ring2 candidates derived strictly from single-source gear_spec (100% export round-trip exact!)
    # Early caps base uniques at <= 1 Div (Berek's Grip is 2.08 Div); Mid/Late/Chase test BOTH rare & Berek's Grip!
    ring2_modes_to_try: tuple[str, ...] = (
        ("rare",) if t == "early" else tuple(dict.fromkeys([gs0.ring2_mode, "rare", "bereks_grip"]))
    )
    item_cands: list[tuple[str, v4s.MaaGearSpec, list[v4.v2_mod.LiteralItem]]] = []
    for r2m in ring2_modes_to_try:
        gs_r2 = dataclasses.replace(gs0, ring2_mode=r2m)
        it_r2 = items0 if gs_r2 == gs0 else v4s.build_maa_architecture_items(t, gs_r2, anoint_name=anoint0)
        item_cands.append((r2m, gs_r2, it_r2))

    profile_summaries: dict[str, dict] = {}
    candidate_hits: list[dict] = []

    prof_entries: list[tuple[str, dict, Sequence[str], str, v4s.MaaGearSpec, list[v4.v2_mod.LiteralItem]]] = []
    for prof_id, rot_kw, sp_list, ring2_filter in simple_profiles:
        for r2_lbl, gs_try, it_list in item_cands:
            if ring2_filter == "rare" and r2_lbl != "rare":
                continue
            if ring2_filter == "bereks" and r2_lbl != "bereks_grip":
                continue
            full_prof_id = f"{prof_id}_{r2_lbl}" if len(item_cands) > 1 else prof_id
            prof_entries.append((full_prof_id, rot_kw, sp_list, r2_lbl, gs_try, it_list))

    # Batch ALL 1-sim Spirit pre-screens across all profiles in one parallel pool.map!
    pre_meta: list[tuple[int, str]] = []
    pre_tasks: list[tuple] = []
    for p_idx, (_, rot_kw, sp_list, _, _, it_list) in enumerate(prof_entries):
        for sp_pre in sp_list:
            bp_sp0 = _apply_spirit_preset_to_bp(bp_seed, sp_pre, **rot_kw)
            pre_meta.append((p_idx, sp_pre))
            pre_tasks.append((bp_sp0, t, alloc0, ws2_aoe, ws1_aoe, it_list, screen_jwls, screen_disc, anoint0))
    pre_rks = (
        [rk for rk, _ in pool.map(_worker_maa_sim_no_cap, pre_tasks)]
        if len(pre_tasks) > 1
        else ([_worker_maa_sim_no_cap(pre_tasks[0])[0]] if pre_tasks else [])
    )
    sp_ranked_by_prof: list[list[tuple[tuple[int, int, float], str]]] = [[] for _ in prof_entries]
    for (p_idx, sp_pre), rk_sp in zip(pre_meta, pre_rks):
        sp_ranked_by_prof[p_idx].append((rk_sp, sp_pre))

    # Batch ALL selected route support searches in parallel across routes to avoid small-axis barrier stalls.
    sup_meta: list[tuple[int, str, v4.V3Blueprint]] = []
    sup_tasks: list[tuple] = []
    for p_idx, (_, rot_kw, _, _, _, it_list) in enumerate(prof_entries):
        sp_ranked = sp_ranked_by_prof[p_idx]
        sp_ranked.sort(key=lambda kv: kv[0], reverse=True)
        sp_to_search = (
            [sp_ranked[0][1]]
            if (sp_ranked and (sp_ranked[0][0][0] == 1 or len(prof_entries) > 16))
            else [sp_k for _, sp_k in sp_ranked[:2]]
        )
        for sp_pre in sp_to_search:
            bp_try = _apply_spirit_preset_to_bp(bp_seed, sp_pre, **rot_kw)
            sup_meta.append((p_idx, sp_pre, bp_try))
            sup_tasks.append(
                (
                    t,
                    bp_try,
                    alloc0,
                    ws2_aoe,
                    ws1_aoe,
                    it_list,
                    screen_jwls,
                    screen_disc,
                    anoint0,
                    _remaining_lineage_budget_div(t, seed_res, bp_try, it_list, anoint0),
                )
            )
    if len(sup_tasks) > 1:

        def _run_sup_thread(t_args: tuple) -> tuple[dict[str, tuple[str, ...]], dict] | None:
            try:
                return search_maa_supports(
                    t_args[0],
                    t_args[1],
                    t_args[2],
                    ws2_nodes=t_args[3],
                    ws1_nodes=t_args[4],
                    items_override=t_args[5],
                    jewel_loadout=t_args[6],
                    disconnected_nodes=t_args[7],
                    amulet_anoint=t_args[8],
                    max_lineage_price_div=t_args[9],
                    pool=pool,
                )
            except (ValueError, RuntimeError, AssertionError):
                return None

        with concurrent.futures.ThreadPoolExecutor(max_workers=len(sup_tasks)) as tex:
            sup_outs = list(tex.map(_run_sup_thread, sup_tasks))
    elif len(sup_tasks) == 1:
        t0_args = sup_tasks[0]
        try:
            sup_outs = [
                search_maa_supports(
                    t0_args[0],
                    t0_args[1],
                    t0_args[2],
                    ws2_nodes=t0_args[3],
                    ws1_nodes=t0_args[4],
                    items_override=t0_args[5],
                    jewel_loadout=t0_args[6],
                    disconnected_nodes=t0_args[7],
                    amulet_anoint=t0_args[8],
                    max_lineage_price_div=t0_args[9],
                    pool=pool,
                )
            ]
        except (ValueError, RuntimeError, AssertionError):
            sup_outs = [None]
    else:
        sup_outs = []

    sup_by_prof: list[list[tuple[str, v4.V3Blueprint, tuple[dict[str, tuple[str, ...]], dict] | None]]] = [
        [] for _ in prof_entries
    ]
    for (p_idx, sp_pre, bp_try), s_out in zip(sup_meta, sup_outs):
        sup_by_prof[p_idx].append((sp_pre, bp_try, s_out))

    for p_idx, (full_prof_id, _, _, r2_lbl, gs_try, it_list) in enumerate(prof_entries):
        best_prof_hit: dict | None = None
        best_prof_rk = (0, 0, -1e18)
        for sp_pre, bp_try, s_out in sup_by_prof[p_idx]:
            if s_out is None:
                continue
            win_sups_try, r_sup_try = s_out
            bp_sup = dataclasses.replace(
                bp_try,
                wc_supports=win_sups_try["Worldcutter"],
                sb_supports=win_sups_try["Sandblast"],
                bb_supports=win_sups_try["Bloodied Blade"],
                ss_supports=win_sups_try["Sand Scour"],
                wb_supports=win_sups_try["War Banner"],
                cyc_supports=win_sups_try.get("Cyclone", bp_try.cyc_supports),
                icry_supports=win_sups_try.get("Infernal Cry", bp_try.icry_supports),
                bc_supports=win_sups_try.get("Blade Conduit", bp_try.bc_supports),
                smark_supports=win_sups_try.get("Sniper's Mark", bp_try.smark_supports),
                rd_supports=win_sups_try.get("Rending Dash", bp_try.rd_supports),
                chase_use_atalui=("Atalui's Bloodletting" in win_sups_try["Worldcutter"]),
            )
            rk_try = _eval_rank_key(r_sup_try, t)
            if rk_try > best_prof_rk:
                best_prof_rk = rk_try
                best_prof_hit = {
                    "prof_id": full_prof_id,
                    "sp_pre": sp_pre,
                    "it_lbl": r2_lbl,
                    "gs": gs_try,
                    "items": it_list,
                    "bp": bp_sup,
                    "res": r_sup_try,
                    "jwls": screen_jwls,
                    "disc": screen_disc,
                    "anoint": anoint0,
                    "ws1": ws1_aoe,
                    "ws2": ws2_aoe,
                }
        if best_prof_hit is not None:
            _scr_rec = dict(
                best_prof_hit["res"],
                searched_supports=_support_map(best_prof_hit["bp"]),
                bc_supports=list(best_prof_hit["bp"].bc_supports or ()),
                smark_supports=list(best_prof_hit["bp"].smark_supports or ()),
                rd_supports=list(best_prof_hit["bp"].rd_supports or ()),
                spirit_preset=str(best_prof_hit["bp"].spirit_preset or ""),
                heralds=list(best_prof_hit["bp"].heralds),
                clear_cyclone_ws1=True,
            )
            _scr_led = build_maa_whole_build_cost_ledger(
                t, _scr_rec, best_prof_hit["items"], (), anoint_name=best_prof_hit["anoint"]
            )
            best_prof_hit["screen_rk"] = best_prof_rk
            best_prof_hit["screen_bud_ok"] = 1 if _scr_led["within_known_budget_gate"] else 0
            best_prof_hit["screen_enh_ok"] = (
                1 if best_prof_hit["res"]["clearing"].get("qualifies_map_and_boss_enhancement") else 0
            )
            candidate_hits.append(best_prof_hit)
            profile_summaries[full_prof_id] = _compact_eval_summary(
                best_prof_hit["res"], t, label=f"{full_prof_id}:{best_prof_hit['sp_pre']}"
            )
            profile_summaries[full_prof_id]["manual_actions"] = best_prof_hit["res"].get("manual_actions")
            profile_summaries[full_prof_id]["known_subtotal_div"] = _scr_led["combined_known_subtotal_div"]
            profile_summaries[full_prof_id]["within_known_budget_gate"] = _scr_led["within_known_budget_gate"]

    # Promote top-4 screened candidates (plus best per route family) into weapon-suffix sweep & budget-capped 9-family jewel search!
    candidate_hits.sort(
        key=lambda h: (h["screen_rk"][0], h["screen_bud_ok"], h["screen_enh_ok"], h["screen_rk"][1], h["screen_rk"][2]),
        reverse=True,
    )
    shortlist: list[dict] = []
    seen_pids: set[str] = set()
    for h in candidate_hits:
        if len(shortlist) < 2:
            shortlist.append(h)
            seen_pids.add(h["prof_id"])
    # Ensure at least one Blood-stance, Sand-stance, and 1-button baseline make the shortlist if legal
    for fam_kw in ("stance_bb", "stance_ss", "simple_"):
        for h in candidate_hits:
            if h["prof_id"] not in seen_pids and h["prof_id"].startswith(fam_kw) and h["screen_rk"][0] == 1:
                shortlist.append(h)
                seen_pids.add(h["prof_id"])
                break
    print(
        f"  [{t.upper():5s}] Screened {len(candidate_hits)} routes in {time.time() - t0:.1f}s -> "
        f"shortlist={[h['prof_id'] for h in shortlist]}",
        flush=True,
    )

    best_simple: dict | None = None
    best_simple_rk = (0, 0, -1e18)
    best_simple_sel_key = (0, 0, 0, 0, -1e18)

    # Batch ALL weapon-suffix direct sims across the entire shortlist in one parallel pool.map!
    sfx_meta: list[tuple[int, v4s.MaaGearSpec, list[v4.v2_mod.LiteralItem]]] = []
    sfx_tasks: list[tuple] = []
    for sl_idx, hit in enumerate(shortlist):
        gs_cur = hit["gs"]
        for sfx_m in dict.fromkeys([gs_cur.sword_suffixes, "berserk_ruin", "infamy_ruin", "berserk_infamy"]):
            if sfx_m == gs_cur.sword_suffixes:
                continue
            gs_sfx = dataclasses.replace(gs_cur, sword_suffixes=sfx_m)
            it_sfx = v4s.build_maa_architecture_items(t, gs_sfx, anoint_name=hit["anoint"])
            sfx_meta.append((sl_idx, gs_sfx, it_sfx))
            sfx_tasks.append((hit["bp"], t, alloc0, ws2_aoe, ws1_aoe, it_sfx, hit["jwls"], hit["disc"], hit["anoint"]))
    sfx_outs = (
        list(pool.map(_worker_maa_sim_no_cap, sfx_tasks))
        if len(sfx_tasks) > 1
        else ([_worker_maa_sim_no_cap(sfx_tasks[0])] if sfx_tasks else [])
    )
    sfx_by_sl: list[list[tuple[tuple[int, int, float], v4s.MaaGearSpec, list[v4.v2_mod.LiteralItem], dict | None]]] = [
        [] for _ in shortlist
    ]
    for (sl_idx, gs_sfx, it_sfx), (rk_sfx0, r_sfx0) in zip(sfx_meta, sfx_outs):
        sfx_by_sl[sl_idx].append((rk_sfx0, gs_sfx, it_sfx, r_sfx0))

    def _refine_shortlist_entry(sl_pair: tuple[int, dict]) -> tuple[dict, tuple[int, int, float], dict]:
        sl_idx, best_prof_hit = sl_pair
        best_prof_rk = best_prof_hit["screen_rk"]
        # 2a. Fast weapon suffix sweep (`berserk_ruin`, `infamy_ruin`, `berserk_infamy`): direct sim first,
        #     then re-run `search_maa_supports` only if an alternative suffix beats current!
        best_sfx_cand: tuple[tuple[int, int, float], v4s.MaaGearSpec, list[v4.v2_mod.LiteralItem], dict] | None = None
        for rk_sfx0, gs_sfx, it_sfx, r_sfx0 in sfx_by_sl[sl_idx]:
            if r_sfx0 is None:
                continue
            if rk_sfx0 > best_prof_rk and (best_sfx_cand is None or rk_sfx0 > best_sfx_cand[0]):
                best_sfx_cand = (rk_sfx0, gs_sfx, it_sfx, r_sfx0)
        if best_sfx_cand is not None:
            rk_sfx0, gs_sfx, it_sfx, r_sfx0 = best_sfx_cand
            best_prof_rk = rk_sfx0
            best_prof_hit["gs"] = gs_sfx
            best_prof_hit["items"] = it_sfx
            best_prof_hit["res"] = r_sfx0
            try:
                sups_sfx, r_sfx = search_maa_supports(
                    t,
                    best_prof_hit["bp"],
                    alloc0,
                    ws2_nodes=ws2_aoe,
                    ws1_nodes=ws1_aoe,
                    items_override=it_sfx,
                    jewel_loadout=best_prof_hit["jwls"],
                    disconnected_nodes=best_prof_hit["disc"],
                    amulet_anoint=best_prof_hit["anoint"],
                    max_lineage_price_div=_remaining_lineage_budget_div(
                        t, r_sfx0, best_prof_hit["bp"], it_sfx, str(best_prof_hit["anoint"] or "")
                    ),
                    pool=pool,
                )
                rk_sfx = _eval_rank_key(r_sfx, t)
                if rk_sfx > best_prof_rk:
                    best_prof_rk = rk_sfx
                    best_prof_hit["bp"] = dataclasses.replace(
                        best_prof_hit["bp"],
                        wc_supports=sups_sfx["Worldcutter"],
                        sb_supports=sups_sfx["Sandblast"],
                        bb_supports=sups_sfx["Bloodied Blade"],
                        ss_supports=sups_sfx["Sand Scour"],
                        wb_supports=sups_sfx["War Banner"],
                        cyc_supports=sups_sfx.get("Cyclone", best_prof_hit["bp"].cyc_supports),
                        icry_supports=sups_sfx.get("Infernal Cry", best_prof_hit["bp"].icry_supports),
                        bc_supports=sups_sfx.get("Blade Conduit", best_prof_hit["bp"].bc_supports),
                        smark_supports=sups_sfx.get("Sniper's Mark", best_prof_hit["bp"].smark_supports),
                        rd_supports=sups_sfx.get("Rending Dash", best_prof_hit["bp"].rd_supports),
                        chase_use_atalui=("Atalui's Bloodletting" in sups_sfx["Worldcutter"]),
                    )
                    best_prof_hit["res"] = r_sfx
            except (ValueError, RuntimeError, AssertionError):
                pass

        # 2b. Unified whole-build budget: allocate remaining known-subtotal headroom to jewels (no rigid sub-cap).
        eff_j_cap_ref: float | None = None
        if known_subtotal_cap is not None:
            _ref_j_rec = dict(
                best_prof_hit["res"],
                searched_supports=_support_map(best_prof_hit["bp"]),
                bc_supports=list(best_prof_hit["bp"].bc_supports or ()),
                smark_supports=list(best_prof_hit["bp"].smark_supports or ()),
                rd_supports=list(best_prof_hit["bp"].rd_supports or ()),
                spirit_preset=str(best_prof_hit["bp"].spirit_preset or ""),
                heralds=list(best_prof_hit["bp"].heralds),
                jewel_summary={"total_price_div": 0.0, "jewels": []},
            )
            _ref_j_led = build_maa_whole_build_cost_ledger(
                t, _ref_j_rec, best_prof_hit["items"], (), anoint_name=anoint0
            )
            eff_j_cap_ref = compute_maa_remaining_budget_div(
                t,
                float(_ref_j_led["verified_snapshot_div"]),
                reserve_margin_div=(0.55 if t == "late" else (0.0 if t == "early" else 0.12)),
            )
        # Run focused 9-family jewel search under the budget-aware jewel sub-cap
        try:
            opt_j_s = optimize_maa_jewels(
                t,
                best_prof_hit["bp"],
                alloc0,
                items_override=best_prof_hit["items"],
                ws2_nodes=ws2_aoe,
                ws1_nodes=ws1_aoe,
                prior_stage_nodes=(early_anchor["alloc_nodes"] if (t == "mid" and early_anchor is not None) else None),
                prior_disconnected_nodes=(
                    early_anchor.get("disconnected_nodes") if (t == "mid" and early_anchor is not None) else None
                ),
                prior_ws1_nodes=(
                    early_anchor["weapon_set_1_nodes"] if (t == "mid" and early_anchor is not None) else None
                ),
                respec_transition=("Early → Mid" if (t == "mid" and early_anchor is not None) else None),
                amulet_anoint=anoint0,
                allow_disconnected=False,
                max_evals=22 if is_budget_capped else 18,
                enforce_survivability_floors=True,
                max_total_jewel_price_div=eff_j_cap_ref,
                pool=pool,
            )
            rk_j_s = _eval_rank_key(opt_j_s.sim_result, t)
            _j_s_rec = dict(
                opt_j_s.sim_result,
                searched_supports=_support_map(best_prof_hit["bp"]),
                bc_supports=list(best_prof_hit["bp"].bc_supports or ()),
                smark_supports=list(best_prof_hit["bp"].smark_supports or ()),
                rd_supports=list(best_prof_hit["bp"].rd_supports or ()),
                spirit_preset=str(best_prof_hit["bp"].spirit_preset or ""),
                heralds=list(best_prof_hit["bp"].heralds),
                clear_cyclone_ws1=True,
            )
            _j_s_led = build_maa_whole_build_cost_ledger(
                t, _j_s_rec, best_prof_hit["items"], (), anoint_name=best_prof_hit["anoint"]
            )
            _cur_j_led = build_maa_whole_build_cost_ledger(
                t,
                dict(
                    best_prof_hit["res"],
                    searched_supports=_support_map(best_prof_hit["bp"]),
                    bc_supports=list(best_prof_hit["bp"].bc_supports or ()),
                    smark_supports=list(best_prof_hit["bp"].smark_supports or ()),
                    rd_supports=list(best_prof_hit["bp"].rd_supports or ()),
                    spirit_preset=str(best_prof_hit["bp"].spirit_preset or ""),
                    heralds=list(best_prof_hit["bp"].heralds),
                    clear_cyclone_ws1=True,
                ),
                best_prof_hit["items"],
                (),
                anoint_name=best_prof_hit["anoint"],
            )
            if _j_s_led["within_known_budget_gate"] and (
                (not _cur_j_led["within_known_budget_gate"]) or rk_j_s > best_prof_rk
            ):
                best_prof_rk = rk_j_s
                best_prof_hit["res"] = opt_j_s.sim_result
                best_prof_hit["jwls"] = opt_j_s.winning_jewels
                best_prof_hit["disc"] = opt_j_s.disconnected_nodes
                best_prof_hit["alloc"] = list(opt_j_s.trimmed_alloc_nodes)
        except (ValueError, RuntimeError, AssertionError):
            pass
        _prof_rec = dict(
            best_prof_hit["res"],
            searched_supports=_support_map(best_prof_hit["bp"]),
            bc_supports=list(best_prof_hit["bp"].bc_supports or ()),
            smark_supports=list(best_prof_hit["bp"].smark_supports or ()),
            rd_supports=list(best_prof_hit["bp"].rd_supports or ()),
            spirit_preset=str(best_prof_hit["bp"].spirit_preset or ""),
            heralds=list(best_prof_hit["bp"].heralds),
            clear_cyclone_ws1=True,
        )
        _prof_led = build_maa_whole_build_cost_ledger(
            t, _prof_rec, best_prof_hit["items"], (), anoint_name=best_prof_hit["anoint"]
        )
        return best_prof_hit, best_prof_rk, _prof_led

    if len(shortlist) > 1:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(shortlist))) as _sl_tex:
            sl_refined = list(_sl_tex.map(_refine_shortlist_entry, enumerate(shortlist)))
    elif len(shortlist) == 1:
        sl_refined = [_refine_shortlist_entry((0, shortlist[0]))]
    else:
        sl_refined = []

    for best_prof_hit, best_prof_rk, _prof_led in sl_refined:
        full_prof_id = best_prof_hit["prof_id"]
        _prof_bud_ok = 1 if _prof_led["within_known_budget_gate"] else 0
        _prof_enh_ok = 1 if best_prof_hit["res"]["clearing"].get("qualifies_map_and_boss_enhancement") else 0
        _prof_sel_key = (best_prof_rk[0], _prof_bud_ok, _prof_enh_ok, best_prof_rk[1], best_prof_rk[2])
        profile_summaries[full_prof_id] = _compact_eval_summary(
            best_prof_hit["res"],
            t,
            label=f"{full_prof_id}:{best_prof_hit['sp_pre']}:{best_prof_hit['gs'].sword_suffixes}",
        )
        profile_summaries[full_prof_id]["manual_actions"] = best_prof_hit["res"].get("manual_actions")
        profile_summaries[full_prof_id]["known_subtotal_div"] = _prof_led["combined_known_subtotal_div"]
        profile_summaries[full_prof_id]["within_known_budget_gate"] = _prof_led["within_known_budget_gate"]
        if _prof_sel_key > best_simple_sel_key:
            best_simple_sel_key = _prof_sel_key
            best_simple_rk = best_prof_rk
            best_simple = best_prof_hit

    assert best_simple is not None and best_simple_rk[0] == 1, (
        f"refine_tier_simple_playstyle_and_aoe({t}): no legal sustaining build found (summaries={profile_summaries})"
    )

    # 3. Final Passive-Point Refill (ensures 0 wasted free passive points if a jewel swap dropped disconnected nodes, e.g. Mid 109/109!)
    win_alloc = list(best_simple.get("alloc", alloc0))
    win_ws1 = list(best_simple["ws1"])
    win_ws2 = list(best_simple["ws2"])
    win_gs = best_simple["gs"]
    win_items = list(best_simple["items"])
    win_bp = best_simple["bp"]
    win_jwls = tuple(best_simple["jwls"])
    win_disc = tuple(best_simple["disc"])
    win_anoint = str(best_simple["anoint"])
    win_res = best_simple["res"]

    # Targeted final Late Heavy Belt survivability upgrade: replace redundant Cold Res suffix with T2 Str
    # (`of the Titan`, ilvl 74) and add T2 Armour prefix (`Abating`, ilvl 70) when resists stay 75% capped,
    # damage/radius/MS stay intact, budget qualifies, and EHP improves (raises Late WS1 Cyclone EHP >= 12k too!).
    if t == "late" and win_gs.belt_mode == "rare_heavy":
        gs_belt_up = dataclasses.replace(win_gs, belt_mode="rare_heavy_armour_str")
        it_belt_up = v4s.build_maa_architecture_items(t, gs_belt_up, anoint_name=win_anoint)
        try:
            r_belt_up = v4.simulate_v3_build_tier(
                win_bp,
                t,
                fixed_alloc_nodes=win_alloc,
                ws2_nodes_override=win_ws2,
                ws1_nodes_override=win_ws1,
                items_override=it_belt_up,
                jewel_loadout=win_jwls or None,
                disconnected_nodes=list(win_disc) if win_disc else None,
                amulet_anoint=win_anoint,
                enforce_price_cap=False,
            )
            rk_b0 = _eval_rank_key(win_res, t)
            rk_b1 = _eval_rank_key(r_belt_up, t)
            led_b1 = build_maa_whole_build_cost_ledger(
                t,
                dict(
                    r_belt_up,
                    searched_supports=_support_map(win_bp),
                    spirit_preset=str(win_bp.spirit_preset or ""),
                    heralds=list(win_bp.heralds),
                ),
                it_belt_up,
                win_gs.special_variants,
                anoint_name=win_anoint,
            )
            res_vals = [int(x) for x in str(r_belt_up["defenses"]["res"]).split("/")]
            _ws1_belt_fix = False
            if win_ws1:
                from sebbuild_poe2.maa_sword import builder as _B_b

                _ws1_full_b = sorted((set(win_alloc) - set(win_ws2)) | set(win_ws1), key=int)
                _tm_b = dict(win_res.get("travel_allocs") or {})
                for _tn_b in _ws1_full_b:
                    _tm_b.setdefault(_tn_b, "str")
                _agg_b0 = v4.v3items.aggregate_v3_loadout(
                    [it for it in win_items if not it.slot.startswith("Jewel")],
                    weapon_attr_red_pct=float(win_bp.weapon_attr_red_pct),
                    giants_blood=bool(win_bp.giants_blood),
                )
                _gg_b0 = _agg_b0["global"]
                _, _s1_b0, _d1_b0, _i1_b0 = _B_b.eval_stage_attrs(
                    _ws1_full_b,
                    _tm_b,
                    _gg_b0.get("str", 0.0),
                    _gg_b0.get("dex", 0.0),
                    _gg_b0.get("int", 0.0),
                    jewel_loadout=win_jwls or None,
                    disconnected_nodes=list(win_disc) if win_disc else None,
                    amulet_anoint=win_anoint,
                )
                _at_b0 = win_res.get("attributes") or {}
                _ws1_belt_fix = bool(
                    _s1_b0 < max(int(_at_b0.get("req_str", 0)), 157)
                    or _d1_b0 < int(_at_b0.get("req_dex", 0))
                    or _i1_b0 < int(_at_b0.get("req_int", 0))
                )
            if (
                rk_b1[0] == 1
                and led_b1["within_known_budget_gate"]
                and all(rv >= 75 for rv in res_vals)
                and (
                    _ws1_belt_fix
                    or (
                        rk_b1 >= rk_b0
                        and float(r_belt_up["defenses"]["ehp_norm"]) > float(win_res["defenses"]["ehp_norm"])
                    )
                )
            ):
                win_gs = gs_belt_up
                win_items = list(it_belt_up)
                win_res = r_belt_up
        except (ValueError, KeyError, AssertionError) as _exc_belt:
            profile_summaries["late_belt_armour_str_upgrade_err"] = {"error": str(_exc_belt)}

    tier_pts_cap = int(M.stage_passive_budget(t, win_bp.extra_passive_pts))
    free_pts = tier_pts_cap - (len(set(win_alloc)) + len(set(win_disc)))
    if free_pts > 0:
        cur_set = set(win_alloc)
        ws1_excl = set(win_ws1)
        disc_excl = set(win_disc)
        best_rk_refill = _eval_rank_key(win_res, t)
        for _step in range(free_pts):
            frontier = sorted(
                {
                    nb
                    for u in cur_set
                    for nb in tg.adj.get(u, ())
                    if nb not in cur_set
                    and nb not in ws1_excl
                    and nb not in disc_excl
                    and nb in tg.eff_nodes
                    and not tg.eff_nodes[nb].get("isJewelSocket")
                    and not tg.eff_nodes[nb].get("ascendancyName")
                    and not tg.eff_nodes[nb].get("isAscendancyStart")
                    and not tg.eff_nodes[nb].get("isMastery")
                    and not tg.eff_nodes[nb].get("classStartIndex")
                },
                key=int,
            )
            best_add: tuple[tuple[int, int, float], str, dict] | None = None
            refill_cands: list[tuple[str, list[str]]] = []
            for cand_n in frontier:
                trial_alloc = sorted(cur_set | {cand_n}, key=int)
                if not audit_attribute_node_hygiene(trial_alloc, tg.adj, tg.eff_nodes, root=root).is_clean:
                    continue
                s1_trial = (set(trial_alloc) - set(win_ws2)) | ws1_excl
                if not audit_attribute_node_hygiene(s1_trial, tg.adj, tg.eff_nodes, root=root).is_clean:
                    continue
                refill_cands.append((cand_n, trial_alloc))
            if refill_cands:
                refill_tasks = [
                    (win_bp, t, trial_alloc, win_ws2, win_ws1, win_items, win_jwls, win_disc, win_anoint)
                    for _, trial_alloc in refill_cands
                ]
                refill_outs = (
                    list(pool.map(_worker_maa_sim_no_cap, refill_tasks))
                    if len(refill_tasks) > 1
                    else [_worker_maa_sim_no_cap(refill_tasks[0])]
                )
                for (cand_n, _), (rk_add, r_add) in zip(refill_cands, refill_outs):
                    if r_add is None:
                        continue
                    if rk_add >= best_rk_refill and (best_add is None or rk_add > best_add[0]):
                        best_add = (rk_add, cand_n, r_add)
            if best_add is None:
                break
            best_rk_refill, add_nid, win_res = best_add
            cur_set.add(add_nid)
            win_alloc = sorted(cur_set, key=int)

    if True:
        try:
            _pre_an_rec = dict(
                win_res,
                searched_supports=_support_map(win_bp),
                bc_supports=list(win_bp.bc_supports or ()),
                rd_supports=list(win_bp.rd_supports or ()),
                spirit_preset=str(win_bp.spirit_preset or ""),
                heralds=list(win_bp.heralds),
                clear_cyclone_ws1=True,
            )
            _pre_an_led = build_maa_whole_build_cost_ledger(t, _pre_an_rec, win_items, (), anoint_name=win_anoint)
            _rem_an_cap: float | None = None
            if known_subtotal_cap is not None:
                _non_an_sub = float(_pre_an_led["combined_known_subtotal_div"]) - float(
                    _pre_an_led["verified_snapshot_breakdown"]["anoint_div"]
                )
                _rem_an_cap = max(0.05, round(known_subtotal_cap - _non_an_sub - 0.02, 2))
            an_pol, r_an = _search_maa_anoint(
                t,
                win_bp,
                win_alloc,
                win_ws2,
                win_ws1,
                win_items,
                pool,
                jewel_loadout=win_jwls,
                disconnected_nodes=win_disc,
                max_anoint_price_div=_rem_an_cap,
            )
            if meets_all_tier_gates(r_an, t, use_search_margin=True):
                _an_items_cand = v4s.build_maa_architecture_items(t, win_gs, anoint_name=an_pol)
                _post_an_rec = dict(
                    r_an,
                    searched_supports=_support_map(win_bp),
                    bc_supports=list(win_bp.bc_supports or ()),
                    smark_supports=list(win_bp.smark_supports or ()),
                    rd_supports=list(win_bp.rd_supports or ()),
                    spirit_preset=str(win_bp.spirit_preset or ""),
                    heralds=list(win_bp.heralds),
                    clear_cyclone_ws1=True,
                )
                _post_an_led = build_maa_whole_build_cost_ledger(
                    t, _post_an_rec, _an_items_cand, (), anoint_name=an_pol
                )
                if _post_an_led["within_known_budget_gate"] and (
                    (not _pre_an_led["within_known_budget_gate"])
                    or _eval_rank_key(r_an, t) > _eval_rank_key(win_res, t)
                ):
                    win_anoint = an_pol
                    win_res = r_an
                    win_items = _an_items_cand
        except (ValueError, RuntimeError, AssertionError):
            pass

    # Re-evaluate verified Special Variants on the winning simple low-button build, respecting whole-build known cap!
    pre_sv_ledger = build_maa_whole_build_cost_ledger(t, win_res, win_items, (), anoint_name=win_anoint)
    if known_subtotal_cap is not None:
        # Remaining room for special-variant INCREMENTAL cost above base unique (cap purchase price cleanly)
        sv_max_purchase_div = max(
            0.0, round(known_subtotal_cap - pre_sv_ledger["combined_known_subtotal_div"] + 0.12, 2)
        )
    else:
        sv_max_purchase_div = {"early": 1.0, "mid": 6.0, "late": 25.0, "chase": 500.0}.get(t, 25.0)
    sv_items, sv_bp, sv_res, sv_adopted, sv_evidence = _evaluate_special_variants_hook(
        t,
        win_bp,
        win_alloc,
        win_ws2,
        win_ws1,
        win_items,
        win_jwls,
        win_disc,
        win_anoint,
        win_res,
        stage_budget_div=sv_max_purchase_div,
    )
    if sv_adopted and sv_res is not None:
        post_sv_ledger = build_maa_whole_build_cost_ledger(t, sv_res, sv_items, sv_adopted, anoint_name=win_anoint)
        if post_sv_ledger["within_known_budget_gate"]:
            win_res = sv_res
            win_bp = sv_bp
            win_items = sv_items
        else:
            sv_adopted = []
            sv_evidence["budget_gate_rejection"] = (
                f"Rejected special variant(s) because combined_known_subtotal_div="
                f"{post_sv_ledger['combined_known_subtotal_div']} exceeded known_subtotal_cap_div={known_subtotal_cap}"
            )

    # Final post-jewel / post-anoint / post-variant support polish so the refined winner strictly dominates
    # every eligible support probe in `refresh_final_benchmarks` (respecting budget & survivability gates!).
    try:
        fin_sups, fin_sup_res = search_maa_supports(
            t,
            win_bp,
            win_alloc,
            ws2_nodes=win_ws2,
            ws1_nodes=win_ws1,
            items_override=win_items,
            jewel_loadout=win_jwls,
            disconnected_nodes=win_disc,
            amulet_anoint=win_anoint,
            max_lineage_price_div=_remaining_lineage_budget_div(t, win_res, win_bp, win_items, win_anoint, sv_adopted),
            pool=pool,
        )
        if _eval_rank_key(fin_sup_res, t) > _eval_rank_key(win_res, t) and meets_all_tier_gates(
            fin_sup_res, t, use_search_margin=True
        ):
            bp_fin_cand = dataclasses.replace(
                win_bp,
                wc_supports=fin_sups["Worldcutter"],
                sb_supports=fin_sups["Sandblast"],
                bb_supports=fin_sups["Bloodied Blade"],
                ss_supports=fin_sups["Sand Scour"],
                wb_supports=fin_sups["War Banner"],
                cyc_supports=fin_sups.get("Cyclone", win_bp.cyc_supports),
                icry_supports=fin_sups.get("Infernal Cry", win_bp.icry_supports),
                bc_supports=fin_sups.get("Blade Conduit", win_bp.bc_supports),
                smark_supports=fin_sups.get("Sniper's Mark", win_bp.smark_supports),
                rd_supports=fin_sups.get("Rending Dash", win_bp.rd_supports),
                chase_use_atalui=("Atalui's Bloodletting" in fin_sups["Worldcutter"]),
            )
            fin_rec = dict(
                fin_sup_res,
                searched_supports=_support_map(bp_fin_cand),
                bc_supports=list(bp_fin_cand.bc_supports or ()),
                smark_supports=list(bp_fin_cand.smark_supports or ()),
                rd_supports=list(bp_fin_cand.rd_supports or ()),
                spirit_preset=str(bp_fin_cand.spirit_preset or ""),
                heralds=list(bp_fin_cand.heralds),
                clear_cyclone_ws1=True,
            )
            fin_led = build_maa_whole_build_cost_ledger(t, fin_rec, win_items, sv_adopted, anoint_name=win_anoint)
            if fin_led["within_known_budget_gate"]:
                win_bp = bp_fin_cand
                win_res = fin_sup_res
    except (ValueError, RuntimeError, AssertionError):
        pass

    # Final post-anoint / post-support Blasting Ruby + Cyclone check so the refined winner always dominates
    # `widest_ruby_blasting` if the AoE Ruby + Cyclone combo fits budget and survivability gates.
    try:
        _has_bm_fin = win_gs.sustain_mode in ("blood_magic", "passive_bm")
        _pool_rb_fin = je.load_standard_rare_jewel_pool()

        def _rb_mod_fin(sk: str, at: str) -> je.RareJewelMod:
            sp = _pool_rb_fin["Ruby"][je.canonical_rare_jewel_stat_key(sk)]
            val = TOH.realistic_roll_value(sp.min_val, sp.max_val, t, step=1.0)
            return je.RareJewelMod(sk, val, at, v4.compute_rare_mod_roll_quality("Ruby", sk, val))

        _rb_mods_fin = (
            (_rb_mod_fin("inc_aoe", "prefix"), _rb_mod_fin("inc_crit_dmg", "suffix"))
            if t == "early"
            else (
                _rb_mod_fin("inc_aoe", "prefix"),
                _rb_mod_fin("max_rage", "prefix"),
                _rb_mod_fin("inc_crit_dmg", "suffix"),
            )
        )
        _widest_jwls_fin = tuple(
            je.StandardRareJewel(
                "Ruby",
                jw.socket_nid,
                _rb_mods_fin,
            )
            if not isinstance(jw, (je.FromNothingJewel, je.ControlledMetamorphosisJewel))
            else jw
            for jw in win_jwls
        )
        if any(RP.validate_jewel_roll_realism(jw, t) for jw in _widest_jwls_fin):
            raise ValueError("widest_jwls_fin_failed_roll_policy")
        _widest_cyc_fin = (
            ("Magnified Area II", "Momentum", "Efficiency II", "Rage III")
            if not _has_bm_fin
            else ("Magnified Area II", "Momentum", "Burgeon II", "Close Combat II", "Rage III")
        )
        for _cand_cyc_fin in dict.fromkeys((win_bp.cyc_supports, _widest_cyc_fin)):
            _bp_rb = dataclasses.replace(win_bp, cyc_supports=_cand_cyc_fin)
            _r_rb = v4.simulate_v3_build_tier(
                _bp_rb,
                t,
                fixed_alloc_nodes=win_alloc,
                ws2_nodes_override=win_ws2,
                ws1_nodes_override=win_ws1,
                items_override=win_items,
                jewel_loadout=_widest_jwls_fin,
                disconnected_nodes=win_disc,
                amulet_anoint=win_anoint,
                enforce_price_cap=False,
            )
            if _eval_rank_key(_r_rb, t) > _eval_rank_key(win_res, t) and meets_all_tier_gates(
                _r_rb, t, use_search_margin=False
            ):
                _rb_rec = dict(
                    _r_rb,
                    searched_supports=_support_map(_bp_rb),
                    bc_supports=list(_bp_rb.bc_supports or ()),
                    smark_supports=list(_bp_rb.smark_supports or ()),
                    rd_supports=list(_bp_rb.rd_supports or ()),
                    spirit_preset=str(_bp_rb.spirit_preset or ""),
                    heralds=list(_bp_rb.heralds),
                    clear_cyclone_ws1=True,
                )
                _rb_led = build_maa_whole_build_cost_ledger(t, _rb_rec, win_items, sv_adopted, anoint_name=win_anoint)
                if _rb_led["within_known_budget_gate"]:
                    win_bp = _bp_rb
                    win_jwls = _widest_jwls_fin
                    win_res = _r_rb
    except (ValueError, RuntimeError, AssertionError):
        pass

    # Separately evaluate & retain the uncapped expensive alternative (uncapped jewels + expensive Lineage supports on Late!)
    # NEVER promoted into budget-capped Mid/Late published winners!
    premium_alt_row: dict | None = None
    if is_budget_capped:
        try:
            bp_prem = win_bp
            if t == "late":
                try:
                    prem_sups, _ = search_maa_supports(
                        t,
                        win_bp,
                        alloc0,
                        ws2_nodes=win_ws2,
                        ws1_nodes=win_ws1,
                        items_override=win_items,
                        jewel_loadout=win_jwls,
                        disconnected_nodes=win_disc,
                        amulet_anoint=win_anoint,
                        allow_expensive_lineage=True,
                        pool=pool,
                    )
                    bp_prem = dataclasses.replace(
                        win_bp,
                        wc_supports=prem_sups["Worldcutter"],
                        sb_supports=prem_sups["Sandblast"],
                        wb_supports=prem_sups["War Banner"],
                        cyc_supports=prem_sups.get("Cyclone", win_bp.cyc_supports),
                        icry_supports=prem_sups.get("Infernal Cry", win_bp.icry_supports),
                        chase_use_atalui=("Atalui's Bloodletting" in prem_sups["Worldcutter"]),
                    )
                except (ValueError, RuntimeError, AssertionError):
                    bp_prem = win_bp
            opt_j_prem = optimize_maa_jewels(
                t,
                bp_prem,
                alloc0,
                items_override=win_items,
                ws2_nodes=win_ws2,
                ws1_nodes=win_ws1,
                prior_stage_nodes=(early_anchor["alloc_nodes"] if (t == "mid" and early_anchor is not None) else None),
                prior_disconnected_nodes=(
                    early_anchor.get("disconnected_nodes") if (t == "mid" and early_anchor is not None) else None
                ),
                prior_ws1_nodes=(
                    early_anchor["weapon_set_1_nodes"] if (t == "mid" and early_anchor is not None) else None
                ),
                respec_transition=("Early → Mid" if (t == "mid" and early_anchor is not None) else None),
                amulet_anoint=win_anoint,
                allow_disconnected=False,
                max_evals=16,
                enforce_survivability_floors=True,
                max_total_jewel_price_div=None,
                pool=pool,
            )
            r_prem = dict(opt_j_prem.sim_result)
            r_prem["searched_supports"] = {
                "Worldcutter": list(bp_prem.wc_supports or ()),
                "Cyclone": list(bp_prem.cyc_supports or ()),
                "Infernal Cry": list(bp_prem.icry_supports or ()),
                "War Banner": list(bp_prem.wb_supports or ()),
                "Sandblast": list(bp_prem.sb_supports or ()),
            }
            prem_ledger = build_maa_whole_build_cost_ledger(t, r_prem, win_items, sv_adopted, anoint_name=win_anoint)
            premium_alt_row = {
                **_compact_eval_summary(r_prem, t, label=f"premium_overbudget_{t}"),
                "wc_supports": list(bp_prem.wc_supports or ()),
                "jewels": r_prem["jewel_summary"]["jewels"],
                "whole_build_cost_ledger": {
                    "verified_snapshot_div": prem_ledger["verified_snapshot_div"],
                    "verified_snapshot_breakdown": prem_ledger["verified_snapshot_breakdown"],
                    "modeled_jewels_div": prem_ledger["modeled_jewels_div"],
                    "combined_known_subtotal_div": prem_ledger["combined_known_subtotal_div"],
                    "whole_build_target_div": prem_ledger["whole_build_target_div"],
                    "exceeds_whole_build_target": (
                        prem_ledger["whole_build_target_div"] is not None
                        and prem_ledger["combined_known_subtotal_div"] > prem_ledger["whole_build_target_div"]
                    ),
                },
            }
        except (ValueError, RuntimeError, AssertionError) as exc:
            premium_alt_row = {"id": f"premium_overbudget_{t}", "legal": False, "rejected_reason": str(exc)}

    # Preserve search history separately from the final loadout comparisons.
    playstyle_cmp = {
        "chosen_compliant_profile": best_simple["prof_id"],
        "chosen_summary": _compact_eval_summary(win_res, t, label=f"chosen:{best_simple['prof_id']}"),
        "chosen_manual_actions": win_res.get("manual_actions"),
        "evaluated_simple_profiles": profile_summaries,
        "phase3_seed": _compact_eval_summary(seed_res, t, label="phase3_seed"),
    }
    # Assemble final refined tier result preserving all prior Phase 1/2/3 search evidence + new evidence!
    out = dict(win_res)
    out["arch_id"] = str(seed_res.get("arch_id", ""))
    gs_final_dict = win_gs.to_dict()
    gs_final_dict["special_variants"] = list(sv_adopted)
    out["gear_spec"] = gs_final_dict
    out["asc_preset"] = str(seed_res.get("asc_preset", ""))
    out["karui_lesson"] = str(win_bp.karui_lesson)
    out["spirit_preset"] = str(win_bp.spirit_preset or "")
    out["heralds"] = list(win_bp.heralds)
    out["defensive_style"] = str(win_bp.defensive_style)
    out["formative_years"] = str(win_bp.formative_years)
    out["clear_cyclone_ws1"] = True
    out["anoint_name"] = win_anoint
    out["chase_use_atalui"] = bool(win_bp.chase_use_atalui)
    out["searched_supports"] = _support_map(win_bp)
    out["cyc_supports"] = list(win_bp.cyc_supports or ())
    out["icry_supports"] = list(win_bp.icry_supports or ())
    out["bc_supports"] = list(win_bp.bc_supports or ())
    out["smark_supports"] = list(win_bp.smark_supports or ())
    out["rd_supports"] = list(win_bp.rd_supports or ())
    out["map_stance_mode"] = str(win_bp.map_stance_mode)
    out["map_charge_route"] = str(win_bp.map_charge_route)
    out["special_variants_adopted"] = list(sv_adopted)
    out["pob_ehp_est"] = float(win_res["defenses"].get("pob_total_ehp_est", 0.0))
    # Pragmatic inexpensive Rare-Jewels-Only alternative + complete auditable whole-build cost ledger!
    rare_only_jwls = tuple(
        je.StandardRareJewel(
            "Ruby" if idx_rj == 0 else "Emerald",
            sid_rj,
            (
                _mk_rare_mod("Ruby", "inc_aoe", "prefix"),
                _mk_rare_mod("Ruby", "max_rage", "prefix"),
                _mk_rare_mod("Ruby", "inc_crit_dmg", "suffix"),
            )
            if idx_rj == 0
            else (
                _mk_rare_mod("Emerald", "inc_evasion", "prefix"),
                _mk_rare_mod("Emerald", "inc_attack", "prefix"),
                _mk_rare_mod("Emerald", "inc_crit_dmg", "suffix"),
            ),
        )
        for idx_rj, sid_rj in enumerate(sorted(js_set, key=int))
    )
    rare_only_row: dict = {"id": "pragmatic_rare_jewels_only", "legal": False, "rejected_reason": "not_evaluated"}
    try:
        r_ro = v4.simulate_v3_build_tier(
            win_bp,
            t,
            fixed_alloc_nodes=alloc0,
            ws2_nodes_override=win_ws2,
            ws1_nodes_override=win_ws1,
            items_override=win_items,
            jewel_loadout=rare_only_jwls,
            disconnected_nodes=(),
            amulet_anoint=win_anoint,
            enforce_price_cap=False,
        )
        rare_only_row = _compact_eval_summary(r_ro, t, label="pragmatic_rare_jewels_only")
        rare_only_row["jewel_price_div"] = round(float(r_ro["jewel_summary"]["total_price_div"]), 2)
    except (ValueError, AssertionError) as exc:
        rare_only_row = {"id": "pragmatic_rare_jewels_only", "legal": False, "rejected_reason": str(exc)}

    whole_build_ledger = build_maa_whole_build_cost_ledger(
        out["tier"], out, win_items, sv_adopted, anoint_name=win_anoint
    )
    whole_build_ledger["pragmatic_3mod_rare_jewels_only_alternative"] = rare_only_row
    if premium_alt_row is not None:
        whole_build_ledger["premium_overbudget_alternative"] = premium_alt_row
    se_new = dict(seed_res.get("search_evidence") or {})
    if incumbent_baseline is not None:
        se_new["incumbent_on_corrected_engine"] = incumbent_baseline
    se_new["objective_weights"] = dict(MAA_OBJECTIVE_WEIGHTS)
    se_new["special_variants"] = sv_evidence
    se_new["low_button_playstyle_comparison"] = playstyle_cmp

    se_new["whole_build_cost_ledger"] = whole_build_ledger
    se_new["focused_refinement_elapsed_s"] = round(time.time() - t0, 2)
    out["search_evidence"] = se_new
    refine_utility_links(t, out)
    from sebbuild_poe2.maa_sword import passive_search as _ps_mark

    _ps_mark.refine_mark(t, out)
    refresh_final_benchmarks(t, out, pool=pool)

    win_res = out
    print(
        f"  [{t.upper():5s}] REFINED ({best_simple['prof_id']}/{win_bp.spirit_preset}) in {time.time() - t0:.1f}s | "
        f"btns={win_res['manual_actions']['mapping']['combat_button_count']}/{win_res['manual_actions']['bossing']['total_combat_buttons']} "
        f"std={win_res['bossing']['std_eff_dps_32m']:,} exp={win_res['bossing']['exp_eff_dps_32m']:,} "
        f"clr={win_res['clearing']['clear_dps']:,} rad={win_res['clearing']['sustained_cyc_radius_mult']:.3f}x "
        f"({win_res['clearing']['clear_cyc_inc_aoe_sustained']:.0f}% sust) ms={win_res['clearing']['clear_cyc_ms_pct']:.1f}% "
        f"ehp_est={win_res['defenses']['pob_total_ehp_est']:.0f}",
        flush=True,
    )
    return out


def _tier_gate_deficit(res: dict, tier: str) -> float:
    """Return 0.0 when `res` passes all hard survivability/EHP/sustain/Spirit gates, else positive violation."""
    f_life, f_pmh, f_emh, f_cmh = MAA_SURVIVABILITY_FLOORS[tier]
    d = res["defenses"]
    deficit = (
        max(0.0, f_life - float(d["life"])) * 10.0
        + max(0.0, f_pmh - float(d["static_phys_mh"]))
        + max(0.0, f_emh - float(d["static_ele_mh"]))
        + max(0.0, f_cmh - float(d["static_chaos_mh"]))
    )
    ehp_fl = MAA_POB_EHP_FLOORS.get(tier, 0.0)
    if ehp_fl > 0.0:
        ehp = float(d.get("pob_total_ehp_est", 0.0))
        deficit += max(0.0, ehp_fl - ehp + (1.0 if tier == "chase" else 0.0))
    if not res["bossing"]["sustain_ok"] or not res["clearing"]["clear_sustain_ok"]:
        deficit += 1e6
    sp = res.get("spirit") or {}
    if float(sp.get("used", 0.0)) > float(sp.get("total", 0.0)):
        deficit += 1e6 + (float(sp.get("used", 0.0)) - float(sp.get("total", 0.0)))
    return deficit


def _eval_endgame_passive_candidate(
    payload: dict, *, tier: str, ehp_tie_weight: float = 0.0, impale_max_states: int = 160
) -> dict | None:
    """Module-level simulator worker for `optimize_endgame_passive_tree_recursive`."""
    try:
        e = _replay_tier(tier, payload, impale_max_states=impale_max_states)[0]
    except (AssertionError, ValueError, KeyError, RuntimeError):
        return None
    sp = e.get("spirit") or {}
    sg = e.get("skill_gem_slots") or {}
    legal = (
        meets_all_tier_gates(e, tier, use_search_margin=False)
        and e["bossing"]["sustain_ok"]
        and e["clearing"]["clear_sustain_ok"]
        and all(e["attributes"][k] >= e["attributes"]["req_" + k] for k in ("str", "dex", "int"))
        and float(sp.get("used", 0.0)) <= float(sp.get("total", 0.0))
        and bool(sg.get("legal", True))
    )
    ehp = float(e["defenses"].get("pob_total_ehp_est", 0.0))
    obj = float(_maa_loadout_objective(e))
    rank_score = obj + (ehp_tie_weight * math.log(max(ehp, 1.0) / 15000.0) if ehp_tie_weight else 0.0)
    cl = e["clearing"]
    return {
        "legal": legal,
        "deficit": 0.0 if legal else _tier_gate_deficit(e, tier),
        "rank_score": rank_score,
        "objective": obj,
        "boss_dps": int(e["bossing"]["std_eff_dps_32m"]),
        "clear_dps": int(cl["clear_dps"]),
        "life": float(e["defenses"]["life"]),
        "ehp": round(ehp, 2),
        # Search estimate only. Preserve the modeled mitigation while accounting
        # for Strength and life that can disappear on the mapping weapon set.
        # Both sets still require independent live measurements on export.
        "mapping_ehp_est": ehp * cl["clear_life"] / max(1.0, e["defenses"]["life"]),
        "spin_ms": round(float(cl.get("clear_cyc_ms_pct", 0.0)), 2),
        "clear_margin": round(float(cl.get("clear_rec_s", 0.0)) - float(cl.get("clear_cost_s", 0.0)), 2),
    }


def _is_life_or_defense_node(nid: str, eff_nodes: dict[str, dict]) -> bool:
    """True when `nid` contributes flat/percent Life, Strength/All Attributes, max res, or core mitigation."""
    nd = eff_nodes.get(nid, {})
    for st in nd.get("stats") or ():
        s = str(st).replace("[", "").replace("]", "").lower()
        if any(bad in s for bad in ("minion", "companion", "totem")):
            continue
        if "strength" in s or "all attributes" in s or "maximum elemental" in s or "maximum fire" in s:
            return True
        if "maximum cold" in s or "maximum lightning" in s or "maximum chaos" in s:
            return True
        if "maximum life" in s and not any(
            skip in s for skip in ("regenerate", "leech", "recoup", "cost", "flask", "gain", "low life", "full life")
        ):
            return True
    return False


def _rooted_parent_map_for_dp(
    root: str,
    domain: Iterable[str],
    adj: dict[str, set[str]] | dict[str, list[str]],
    *,
    prefix: Iterable[str] = (),
) -> dict[str, str]:
    """Deterministic BFS spanning tree over `domain`, spanning `prefix` first so it stays a valid rooted subtree."""
    dom = {str(n) for n in domain} - {root}
    pref = ({str(n) for n in prefix} - {root}) & dom
    parent: dict[str, str] = {}
    seen = {root}
    for allowed in (pref, dom):
        q = sorted(seen, key=int)
        for u in q:
            for nb in sorted(adj.get(u, ()), key=int):
                if nb in allowed and nb not in seen:
                    seen.add(nb)
                    parent[nb] = u
                    q.append(nb)
    return parent


def optimize_endgame_passive_tree_recursive(
    tier: str,
    seed_record: dict,
    tg: v4.TreeGraph,
    *,
    protected_shared: Iterable[str] = (),
    modes: tuple[str, ...] | None = None,
    max_iters: int = 8,
    max_hops: int = 3,
    width: int = 10,
    max_cuts_per_target: int = 2,
    dp_slack: int = 4,
    dp_limit: int = 24,
    dp_frontier_cap: int = 18,
    workers: int = 4,
    ehp_tie_weight: float = 0.0,
    impale_max_states: int = 160,
    root: str = "50986",
) -> tuple[dict, dict]:
    """Refine an endgame passive tree using `TOH.ranked_subtrees` DP and `TOH.branch_exchange_candidates`.

    Rejects every candidate failing connectivity, stage-local attribute hygiene on BOTH weapon sets,
    attribute/Spirit legality, sustain, or tier survivability/EHP gates before ranking. If the seed
    starts illegal (e.g. slightly short of a Life floor), searches defensive/life branches first to
    restore feasibility before switching to strict legal-only ranking.

    Returns `(updated_record, stats)` with truthful separate counts for DP combinations counted vs
    actual `_replay_tier` simulations executed.
    """
    import concurrent.futures
    import multiprocessing as mp

    has_bm = tier in ("late", "chase")
    active_modes = modes if modes is not None else ("shared", "ws1", "ws2")
    prot_extra = {str(n) for n in protected_shared}
    cur_rec = dict(seed_record)
    cur_rec.pop("search_evidence", None)
    cur_rec["search_evidence"] = {}
    effective_nodes = tg.eff_nodes

    from functools import partial

    evaluate = partial(
        _eval_endgame_passive_candidate, tier=tier, ehp_tie_weight=ehp_tie_weight, impale_max_states=impale_max_states
    )

    dp_combinations_counted = 0
    dp_candidates_retained = 0
    exchange_candidates_generated = 0
    simulated_count = 0
    legal_simulated_count = 0
    swaps: list[dict] = []
    recovery_steps: list[dict] = []

    def _make_payload(sh: set[str], s1: set[str], s2: set[str]) -> dict:
        alloc = sh | s2
        tmap = dict(cur_rec.get("travel_allocs") or {})
        tmap = {k: v for k, v in tmap.items() if k in alloc}
        return dict(
            cur_rec,
            alloc_nodes=sorted(alloc, key=int),
            weapon_set_1_nodes=sorted(s1, key=int),
            weapon_set_2_nodes=sorted(s2, key=int),
            travel_allocs=tmap,
        )

    def _ws_clean(sh: set[str], s1: set[str], s2: set[str]) -> bool:
        for w in (s1, s2):
            active = sh | w
            if not verify_connected(active, root, tg.adj):
                return False
            if not audit_attribute_node_hygiene(active, tg.adj, effective_nodes, root=root).is_clean:
                return False
        return not has_dead_ws1_leaf(sh, s1, tg.adj, effective_nodes, root=root, has_blood_magic=has_bm)

    def _run_batch(pool, jobs: list[tuple[str, str, list[str], list[str], dict]]) -> list[tuple[tuple, dict | None]]:
        if not jobs:
            return []
        payloads = [j[4] for j in jobs]
        if pool is None or len(payloads) == 1:
            results = [evaluate(p) for p in payloads]
        else:
            results = list(
                pool.map(
                    evaluate,
                    payloads,
                    chunksize=max(1, min(4, len(payloads) // (workers * 2) or 1)),
                )
            )
        return list(zip(jobs, results, strict=True))

    cur_eval = evaluate(cur_rec)
    simulated_count += 1
    if cur_eval and cur_eval["legal"]:
        legal_simulated_count += 1

    use_pool = workers > 1 and "fork" in mp.get_all_start_methods()
    pool_ctx = (
        concurrent.futures.ProcessPoolExecutor(max_workers=workers, mp_context=mp.get_context("fork"))
        if use_pool
        else None
    )
    try:
        pool = pool_ctx.__enter__() if pool_ctx is not None else None
        for _it in range(max_iters):
            alloc = {str(n) for n in cur_rec["alloc_nodes"]}
            ws1 = {str(n) for n in cur_rec["weapon_set_1_nodes"]}
            ws2 = {str(n) for n in cur_rec["weapon_set_2_nodes"]}
            shared = alloc - ws2
            recovering = not (cur_eval and cur_eval["legal"])
            jewel_summary = cur_rec.get("jewel_summary")
            if isinstance(jewel_summary, dict):
                filled_sockets = {
                    str(j["socket_nid"]) for j in (jewel_summary.get("jewels") or ()) if j.get("socket_nid")
                }
            else:
                filled_sockets = {str(n) for n in (cur_rec.get("alloc_jewel_sockets") or ())}
            hard_prot = filled_sockets | {str(n) for n in (cur_rec.get("travel_allocs") or ())} | prot_extra
            vals = {
                i: float(_score_maa_passive_node(i, tg.eff_nodes, has_blood_magic=has_bm)) for i in shared | ws1 | ws2
            }
            seen_sigs: set[tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]] = {
                (tuple(sorted(shared, key=int)), tuple(sorted(ws1, key=int)), tuple(sorted(ws2, key=int)))
            }
            jobs: list[tuple[str, str, list[str], list[str], dict]] = []
            anoint_name = str(cur_rec.get("anoint_name") or "")

            def _try_add_job(
                src: str,
                mode: str,
                sh: set[str],
                s1: set[str],
                s2: set[str],
                *,
                seen_sigs=seen_sigs,
                jobs=jobs,
                shared=shared,
                ws1=ws1,
                ws2=ws2,
            ) -> bool:
                sig = (tuple(sorted(sh, key=int)), tuple(sorted(s1, key=int)), tuple(sorted(s2, key=int)))
                if sig in seen_sigs:
                    return False
                if not _ws_clean(sh, s1, s2):
                    return False
                seen_sigs.add(sig)
                rem = sorted(
                    (shared if mode == "shared" else (ws1 if mode == "ws1" else ws2))
                    - (sh if mode == "shared" else (s1 if mode == "ws1" else s2)),
                    key=int,
                )
                add = sorted(
                    (sh if mode == "shared" else (s1 if mode == "ws1" else s2))
                    - (shared if mode == "shared" else (ws1 if mode == "ws1" else ws2)),
                    key=int,
                )
                jobs.append((src, mode, rem, add, _make_payload(sh, s1, s2)))
                return True

            iter_modes = ("shared",) if recovering else active_modes
            for mode in iter_modes:
                cur = shared | (ws1 if mode == "ws1" else ws2)
                prot = hard_prot | (ws2 if mode == "shared" else shared)
                forbid = alloc | ws1
                frontier = set(cur)
                for _ in range(max_hops):
                    nxt_f = set(frontier)
                    for u in frontier:
                        nxt_f.update(tg.adj.get(u, ()))
                    frontier = nxt_f
                extra = {
                    i
                    for i in frontier - forbid
                    if i in tg.eff_nodes
                    and not _is_attr_node(i, tg.eff_nodes)
                    and effective_nodes.get(i, {}).get("stats")
                    and not effective_nodes.get(i, {}).get("ascendancyName")
                    and not effective_nodes.get(i, {}).get("isKeystone")
                    and not effective_nodes.get(i, {}).get("isJewelSocket")
                    and not effective_nodes.get(i, {}).get("isMastery")
                    and effective_nodes.get(i, {}).get("name") != anoint_name
                }
                path_allowed = set(extra)
                if recovering:
                    extra = {i for i in extra if _is_life_or_defense_node(i, tg.eff_nodes)}
                else:
                    extra = {
                        i
                        for i in extra
                        if float(_score_maa_passive_node(i, tg.eff_nodes, has_blood_magic=has_bm)) > 0.0
                    }
                    path_allowed = set(extra)
                if not extra:
                    continue

                # 1. Exact rooted tree DP (`TOH.ranked_subtrees`) over local pruned-leaf slack + top frontier
                if dp_slack > 0 and dp_limit > 0 and not recovering:
                    occ = {u: (set(tg.adj.get(u, ())) & (cur | {root})) for u in cur | {root}}
                    peeled: set[str] = set()
                    for _ in range(dp_slack):
                        leaves = [u for u in sorted(cur - prot - peeled, key=int) if len(occ[u] - peeled) == 1]
                        if not leaves:
                            break
                        weakest = min(leaves, key=lambda u: (vals.get(u, 0.0), int(u)))
                        peeled.add(weakest)
                    if peeled:
                        core_req = cur - peeled
                        near_extra = sorted(
                            (i for i in extra if set(tg.adj.get(i, ())) & (core_req | {root})),
                            key=lambda i: (
                                -float(_score_maa_passive_node(i, tg.eff_nodes, has_blood_magic=has_bm)),
                                int(i),
                            ),
                        )[:dp_frontier_cap]
                        # Also pull 1-hop extensions of those near_extra nodes that are in `extra`
                        ext_pool = set(near_extra)
                        for u in list(near_extra):
                            for nb in tg.adj.get(u, ()):
                                if nb in extra and len(ext_pool) < dp_frontier_cap:
                                    ext_pool.add(nb)
                        dp_domain = cur | ext_pool
                        parent = _rooted_parent_map_for_dp(root, dp_domain, tg.adj, prefix=core_req)
                        dom_keys = set(parent)
                        if core_req <= dom_keys and len(dom_keys) > len(cur):
                            dp_attrs = {n for n in dom_keys if _is_attr_node(n, tg.eff_nodes)}
                            dp_targets = {
                                n
                                for n in dom_keys
                                if (
                                    effective_nodes.get(n, {}).get("isNotable")
                                    or effective_nodes.get(n, {}).get("isKeystone")
                                    or effective_nodes.get(n, {}).get("isJewelSocket")
                                )
                            }
                            dp_weights = {
                                n: float(_score_maa_passive_node(n, tg.eff_nodes, has_blood_magic=has_bm))
                                for n in dom_keys
                            }
                            search = TOH.ranked_subtrees(
                                root,
                                parent,
                                len(cur),
                                dp_weights,
                                attributes=dp_attrs,
                                targets=dp_targets,
                                required=core_req,
                                limit=dp_limit,
                            )
                            dp_combinations_counted += int(search.count)
                            dp_candidates_retained += len(search.candidates)
                            for cand_fs in search.candidates:
                                cand = set(cand_fs)
                                rem = cur - cand
                                add = cand - cur
                                if not rem or not add:
                                    continue
                                s1 = ((ws1 - rem) | add) if mode == "ws1" else ws1
                                s2 = ((ws2 - rem) | add) if mode == "ws2" else ws2
                                sh = ((shared - rem) | add) if mode == "shared" else shared
                                _try_add_job("dp", mode, sh, s1, s2)

                # 2. Multi-leaf-cut branch exchange (`TOH.branch_exchange_candidates`)
                counts: dict[str, int] = {}
                eff_width = min(width, 6) if recovering else width
                eff_cuts = max_cuts_per_target if not recovering else max(max_cuts_per_target, 3)
                for target, cand in TOH.branch_exchange_candidates(
                    cur,
                    root,
                    tg.adj,
                    extra,
                    vals,
                    protected=prot,
                    avoid=frontier - path_allowed - cur,
                    max_hops=max_hops,
                    width=eff_width,
                ):
                    if counts.get(target, 0) >= eff_cuts:
                        continue
                    rem = cur - cand
                    add = cand - cur
                    s1 = ((ws1 - rem) | add) if mode == "ws1" else ws1
                    s2 = ((ws2 - rem) | add) if mode == "ws2" else ws2
                    sh = ((shared - rem) | add) if mode == "shared" else shared
                    if _try_add_job("exchange", mode, sh, s1, s2):
                        counts[target] = counts.get(target, 0) + 1
                        exchange_candidates_generated += 1

            # In recovery mode, run in small chunks sorted by shortest swap size so we exit immediately on first legal fix!
            if recovering:
                jobs.sort(key=lambda j: (len(j[3]), j[3]))
            cur_has_dead_ws1 = has_dead_ws1_leaf(
                shared, ws1, tg.adj, effective_nodes, root=root, has_blood_magic=has_bm
            )
            best_job = None
            best_eval = cur_eval
            for job, ev in _run_batch(pool, jobs):
                simulated_count += 1
                if ev is None:
                    continue
                if ev["legal"]:
                    legal_simulated_count += 1
                    if (
                        not (best_eval and best_eval["legal"])
                        or (cur_has_dead_ws1 and best_job is None)
                        or ev["rank_score"] > best_eval["rank_score"] + 1e-6
                    ):
                        best_job = job
                        best_eval = ev
                elif recovering and (
                    best_eval is None or (not best_eval["legal"] and ev["deficit"] < best_eval["deficit"] - 1e-6)
                ):
                    best_job = job
                    best_eval = ev
            if best_job is None or best_eval is cur_eval:
                break
            src, mode, rem, add, new_payload = best_job
            cur_rec = new_payload
            cur_eval = best_eval
            entry = {"source": src, "mode": mode, "removed": rem, "added": add, "metrics": best_eval}
            if recovering and not best_eval["legal"]:
                recovery_steps.append(entry)
            else:
                swaps.append(entry)
    finally:
        if pool_ctx is not None:
            pool_ctx.__exit__(None, None, None)

    stats = {
        "tier": tier,
        "modes": list(active_modes),
        "max_hops": max_hops,
        "dp_slack": dp_slack,
        "dp_limit": dp_limit,
        "dp_combinations_counted": dp_combinations_counted,
        "dp_candidates_retained": dp_candidates_retained,
        "exchange_candidates_generated": exchange_candidates_generated,
        "simulated_count": simulated_count,
        "legal_simulated_count": legal_simulated_count,
        "rejected_simulated_count": simulated_count - legal_simulated_count,
        "recovery_steps": recovery_steps,
        "swaps": swaps,
        "final_legal": bool(cur_eval and cur_eval["legal"]),
        "final_metrics": cur_eval,
    }
    return cur_rec, stats


def apply_recursive_passive_search(
    tier: str,
    record: dict,
    tg: v4.TreeGraph,
    **kwargs,
) -> tuple[dict, dict]:
    """Run `optimize_endgame_passive_tree_recursive`, replay the winning tree, and attach truthful evidence."""
    saved_se = dict(record.get("search_evidence") or {})
    updated_payload, stats = optimize_endgame_passive_tree_recursive(tier, record, tg, **kwargs)
    if not stats["final_legal"]:
        raise ValueError(f"{tier} recursive passive search did not reach a legal tree: {stats}")
    replayed, *_ = _replay_tier(tier, updated_payload)
    merged = dict(record)
    merged.update(replayed)
    for key in ("alloc_nodes", "weapon_set_1_nodes", "weapon_set_2_nodes", "travel_allocs"):
        if key in updated_payload and key not in replayed:
            merged[key] = updated_payload[key]
    saved_se["recursive_tree_search"] = stats
    merged["search_evidence"] = saved_se
    if "low_button_playstyle_comparison" in saved_se:
        saved_se["low_button_playstyle_comparison"] = _final_playstyle_comparison(merged, tier)
    return merged, stats


def _refresh_after_passive_search(tier: str, row: dict) -> dict:
    refresh_final_benchmarks(tier, row)
    return row


def _resolve_maa_lane_workers(max_workers: int, cpu_cnt: int, parallel_lanes: bool) -> tuple[bool, int]:
    """Return ``(use_3lanes, lane_workers)`` without ever exceeding the requested total ``max_workers``."""
    total = max(1, int(max_workers))
    use_3lanes = bool(parallel_lanes and cpu_cnt >= 24 and total >= 3)
    lane_workers = (total // 3) if use_3lanes else total
    return use_3lanes, lane_workers


_FINAL_TIER_REQUIRED_TYPES: tuple[tuple[str, type], ...] = (
    ("alloc_nodes", list),
    ("weapon_set_1_nodes", list),
    ("weapon_set_2_nodes", list),
    ("asc_nodes", list),
    ("anoint_name", str),
    ("gear_spec", dict),
    ("offense", dict),
    ("defenses", dict),
    ("clearing", dict),
    ("spirit", dict),
    ("search_evidence", dict),
)


def _load_and_validate_final_tiers_dir(final_tiers_dir: Path) -> dict[str, dict]:
    """Load and structurally validate all 4 finalized MAA tier JSONs before starting replay/campaign work."""
    if not final_tiers_dir.exists():
        raise FileNotFoundError(f"MAA_FINAL_TIERS_DIR does not exist: {final_tiers_dir}")
    if not final_tiers_dir.is_dir():
        raise NotADirectoryError(f"MAA_FINAL_TIERS_DIR is not a directory: {final_tiers_dir}")
    loaded: dict[str, dict] = {}
    for tier_name in ("early", "mid", "late", "chase"):
        fp = final_tiers_dir / f"{tier_name}.json"
        if not fp.is_file():
            raise FileNotFoundError(f"MAA_FINAL_TIERS_DIR missing {fp}")
        try:
            rec = json.loads(fp.read_text(encoding="utf-8"))
        except ValueError as exc:
            raise ValueError(f"MAA_FINAL_TIERS_DIR invalid JSON in {fp}: {exc}") from exc
        if not isinstance(rec, dict):
            raise TypeError(f"MAA_FINAL_TIERS_DIR {fp} must contain a JSON object, got {type(rec).__name__}")
        for key, expected_type in _FINAL_TIER_REQUIRED_TYPES:
            if key not in rec or not isinstance(rec[key], expected_type):
                raise ValueError(
                    f"MAA_FINAL_TIERS_DIR {fp} missing/invalid required field {key!r} (expected {expected_type.__name__})"
                )
        if not rec["alloc_nodes"]:
            raise ValueError(f"MAA_FINAL_TIERS_DIR {fp} has empty 'alloc_nodes'")
        offense = rec["offense"]
        for prof in ("std", "exp", "sustain_detail"):
            if prof not in offense or not isinstance(offense.get(prof), dict):
                raise ValueError(f"MAA_FINAL_TIERS_DIR {fp} missing/invalid offense[{prof!r}] dict")
        for skey in ("used", "total"):
            if not isinstance(rec["spirit"].get(skey), (int, float)):
                raise TypeError(f"MAA_FINAL_TIERS_DIR {fp} missing/invalid spirit[{skey!r}]")
        if rec.get("tier") is not None and str(rec["tier"]).strip().lower() != tier_name:
            raise ValueError(f"MAA_FINAL_TIERS_DIR {fp} has mismatched tier {rec['tier']!r} (expected {tier_name!r})")
        loaded[tier_name] = rec
    return loaded


def _maa_campaign_checkpoint_digest(
    early_res: Mapping[str, object],
    *,
    joint_karui: str,
    prior_camp_acts: object,
    baseline_sha256: str | None = None,
) -> str:
    """Compute a code-versioned digest covering every input read by ``optimize_campaign_acts_1_to_6``."""
    from sebbuild_poe2.search.cache import canonical_signature

    canon_early = {k: v for k, v in early_res.items() if k != "cache_fingerprint"}
    # Node sets are canonicalized order-insensitively, but `asc_nodes` keeps its order (the campaign
    # optimizer allocates ascendancy points in list order). Element types are kept so int and str
    # IDs (which behave differently in membership tests) never collide.
    for nkey in ("alloc_nodes", "weapon_set_1_nodes", "weapon_set_2_nodes", "asc_nodes", "disconnected_nodes"):
        vals = canon_early.get(nkey)
        if not isinstance(vals, (list, tuple, set, frozenset)):
            continue
        typed = [(type(n).__name__, str(n)) for n in vals]
        if nkey != "asc_nodes" or isinstance(vals, (set, frozenset)):
            typed.sort(key=lambda t: (t[0], PR._nid_key(t[1])))
        canon_early[nkey] = [list(t) for t in typed]
    return canonical_signature(
        {
            "b": "maa_camp",
            "early": canon_early,
            "karui": str(joint_karui),
            "prior_camp_acts": prior_camp_acts,
            "baseline_sha256": baseline_sha256,
        }
    )


def _compact_pass1_dps_row(res: Mapping[str, object], label: str) -> dict[str, object]:
    """Extract exact verified DPS fields for a legal Pass-1 reference pool entry."""
    off = res.get("offense") or {}
    std_d = float(((off.get("std") or {}).get("eff_dps_32m")) or 0.0) if isinstance(off, Mapping) else 0.0
    exp_d = float(((off.get("exp") or {}).get("eff_dps_32m")) or 0.0) if isinstance(off, Mapping) else 0.0
    clr_m = res.get("clearing") or {}
    clr_d = float(clr_m.get("clear_dps") or 0.0) if isinstance(clr_m, Mapping) else 0.0
    if clr_d <= 0.0 and isinstance(off, Mapping):
        clr_d = float(off.get("clear_dps") or 0.0)
    return {
        "label": str(label),
        "std_eff_dps_32m": std_d,
        "exp_eff_dps_32m": exp_d,
        "min_boss_eff_dps_32m": min(std_d, exp_d),
        "clear_dps": clr_d,
    }


def _maa_archetype_bucket(res: Mapping[str, object]) -> str:
    """Classify a Duelist result into a compact open-ascendancy bucket for runner-up reporting."""
    asc_n = res.get("asc_nodes") or ()
    asc_id, _, _, _ = v4.resolve_duelist_asc_meta(asc_n, res)  # type: ignore[arg-type]
    is_gb = bool(res.get("giants_blood") or (res.get("gear_spec") or {}).get("giants_blood"))  # type: ignore[union-attr]
    if asc_id == "Duelist2":
        if "39210" in {str(n) for n in asc_n}:  # type: ignore[union-attr]
            return "knight_honourbound"
        return "knight_gb" if is_gb else "knight_2h"
    return "maa_gb" if is_gb else "maa_2h"


def extract_maa_fun_comfort_metrics(res: Mapping[str, object], tier: str) -> fc.FunComfortMetrics:
    """Map measured Duelist simulator outputs into strict 7-criterion ``FunComfortMetrics`` (ZERO invisible-buff credit)."""
    t = str(tier).strip().lower()
    off = res.get("offense") or {}
    boss = res.get("bossing") or {}
    clr = res.get("clearing") or {}
    defs = res.get("defenses") or {}
    mob = res.get("mobility") or {}
    ma = res.get("manual_actions") or {}
    ma_map = ma.get("mapping") or {}
    ma_boss = ma.get("bossing") or {}
    rot_f = ma.get("rotation_flags") or {}
    dm = res.get("duelist_mechanics") or {}
    ks = res.get("knight_summary") or {}
    opt_skills = res.get("optional_skills") or {}
    flash_d = res.get("flashiness") or {}
    clr_detail = res.get("clear_skill_detail") or {}
    clr_mode = str(res.get("clear_skill_mode") or clr_detail.get("mode") or "cyclone").strip().lower()
    act_sp = {str(g) for g in (res.get("active_spirit_gems") or ())}  # type: ignore[union-attr]

    std_dps = float(boss.get("std_eff_dps_32m", (off.get("std") or {}).get("eff_dps_32m", 0.0)))
    exp_dps = float(boss.get("exp_eff_dps_32m", (off.get("exp") or {}).get("eff_dps_32m", 0.0)))
    boss_dps = min(std_dps, exp_dps)
    clear_dps = float(clr.get("clear_dps", off.get("clear_dps", 0.0)))

    # Verified optional manual skills (0 credit when inactive or 0% uptime).
    es_info = opt_skills.get("Echoing Strikes") or {}
    es_active = bool(es_info.get("active"))
    es_boss_active = bool(es_active and es_info.get("can_echo_worldcutter"))
    sa_info = opt_skills.get("Shock and Awe") or {}
    sa_active = bool(float(sa_info.get("uptime", 0.0)) > 0.0)
    sa_flashy_ok = bool(sa_active and sa_info.get("net_positive", True))
    sw_info = opt_skills.get("Slicing Winds") or {}
    sw_active = bool(sw_info.get("map_active", float(sw_info.get("uptime", 0.0)) > 0.0))
    sw_boss_active = bool(
        sw_info.get("boss_active", float(sw_info.get("boss_uptime", sw_info.get("uptime", 0.0))) > 0.0)
    )
    ac_info = opt_skills.get("Ancestral Cry") or {}
    ac_active = bool(ac_info.get("active"))
    dfb_info = opt_skills.get("Defiance Banner") or {}
    dfb_active = bool(dfb_info.get("active") and float(dfb_info.get("uptime", 0.0)) > 0.0)
    cradle_active = bool((res.get("cradle_of_blood") or {}).get("active"))

    # Infrequent 10-20s periodic buffs go into `periodic_buff_buttons` instead of inflating every-pack `clear_active_buttons`!
    sw_in_map_rec = any("Slicing Winds" in str(x) for x in (ma_map.get("recurring_setup_inputs") or ()))
    clear_btns = int(ma_map.get("ordinary_clear_button_count", ma_map.get("combat_button_count", 1)))
    periodic_btns = (
        (1 if es_active else 0)
        + (1 if sa_active else 0)
        + (1 if (sw_active and not sw_in_map_rec) else 0)
        + (1 if ac_active else 0)
        + (1 if cradle_active else 0)
    )

    setup_actions = ma_boss.get("setup_actions") or ()
    setup_skill_names = {str(a.get("skill", "")) for a in setup_actions if isinstance(a, Mapping)}
    boss_btns = int(ma_boss.get("total_combat_buttons", 2 + len(setup_actions)))
    if es_boss_active and "Echoing Strikes" not in setup_skill_names:
        boss_btns += 1
    if sa_active and "Shock and Awe" not in setup_skill_names:
        boss_btns += 1
    if sw_boss_active and "Slicing Winds" not in setup_skill_names:
        boss_btns += 1
    if dfb_active and "Defiance Banner" not in setup_skill_names:
        boss_btns += 1

    # Verified active Herald (strictly measured clear bonus/procs > 0; zero fake credit for HoA/unshocked HoT!).
    hob_ok = bool("Herald of Blood" in act_sp and float(clr.get("herald_of_blood_clear_bonus_pct", 0.0)) > 0.0)
    hot_ok = bool("Herald of Thunder" in act_sp and float(clr.get("clear_shock_mult", 1.0)) > 1.0)
    hoi_ok = bool("Herald of Ice" in act_sp and float(clr.get("herald_of_ice_clear_bonus_pct", 0.0)) > 0.0)
    hoa_ok = bool("Herald of Ash" in act_sp and float(clr.get("herald_of_ash_clear_bonus_pct", 0.0)) > 0.0)
    hrq_ok = bool("herald_of_the_royal_queen" in (flash_d.get("verified_visual_sources") or ()))
    herald_verified = bool(hob_ok or hot_ok or hoi_ok or hoa_ok or hrq_ok)

    # Canonical verified visual / auto-trigger / other-fun tokens (ZERO invisible/stat-only buffs!).
    vis_set: set[str] = set(
        fc.sanitize_fun_sources(flash_d.get("verified_visual_sources") or (), allowlist=fc.ALLOWED_VISUAL_SOURCES)
    )
    auto_set: set[str] = set(
        fc.sanitize_fun_sources(
            flash_d.get("verified_auto_trigger_sources") or (),
            allowlist=fc.ALLOWED_AUTO_TRIGGER_SOURCES,
            exclude=fc.MANUAL_ONLY_SKILLS,
        )
    )
    other_set: set[str] = set(
        fc.sanitize_fun_sources(flash_d.get("verified_other_fun_sources") or (), allowlist=fc.ALLOWED_OTHER_FUN_SOURCES)
    )

    if hob_ok:
        vis_set.add("herald_blood")
        auto_set.add("herald_blood")
    if hot_ok:
        vis_set.add("herald_thunder")
        auto_set.add("herald_thunder")
    if hoi_ok:
        vis_set.add("herald_ice")
        auto_set.add("herald_ice")
    if hoa_ok:
        vis_set.add("herald_ash")
        auto_set.add("herald_ash")
    if es_active:
        vis_set.add("echoing_strikes")
    if sa_flashy_ok:
        vis_set.add("shock_and_awe")
        auto_set.add("shock_and_awe")
    if sw_active:
        vis_set.add("slicing_winds")
        auto_set.add("slicing_winds")
    if bool(ac_info.get("volcanic_steps")):
        vis_set.add("ancestral_cry_volcanic")
        auto_set.add("ancestral_cry_volcanic")
        other_set.add("ancestral_cry_volcanic")
    if float(ks.get("honourbound_uptime", 0.0)) > 0.0 or float(ks.get("honourbound_wave_conservative_dps", 0.0)) > 0.0:
        vis_set.add("honourbound_blade")
        auto_set.add("honourbound_blade")
    if bool(ks.get("has_oathsworn")) and float(ks.get("honourbound_uptime", 0.0)) > 0.0:
        other_set.add("honourbound_shrines")
    if clr_mode == "cyclone" and (
        bool(rot_f.get("use_bloodied_blade") and boss.get("boss_cyclone_enhanced"))
        or (str(clr.get("map_stance_mode", "")) == "blood" and bool(clr.get("map_cyclone_enhanced")))
    ):
        vis_set.add("blood_waves")
        auto_set.add("blood_waves")

    # Infernal Step & Eviscerate: require ACTUALLY ACTIVE (NEVER merely equipping Oro's Sacrifice!).
    eviscerate_active = bool(
        (clr_mode == "eviscerate" and clr_detail.get("active", False))
        or bool(flash_d.get("has_eviscerate"))
        or bool((opt_skills.get("Eviscerate") or {}).get("active"))
    )
    infernal_step_active = bool(
        (clr_mode == "infernal_step" and clr_detail.get("active", False))
        or bool(flash_d.get("has_infernal_step"))
        or bool((opt_skills.get("Infernal Step") or {}).get("active"))
    )
    if eviscerate_active:
        vis_set.add("eviscerate")
        other_set.add("eviscerate_flicker")
    if infernal_step_active:
        vis_set.add("infernal_step")
        other_set.add("infernal_step_flicker")

    # Effective clear radius & screen-clear chain check (Criterion A).
    eff_radius_m = float(
        clr_detail.get("effective_radius_m", clr.get("clear_cyc_radius_m", 0.0))
        if clr_mode in ("eviscerate", "infernal_step")
        else clr.get("clear_cyc_radius_m", 0.0)
    )
    clear_cov = min(1.5, max(0.0, eff_radius_m / 3.5))
    has_screen_clear_chain = bool(
        herald_verified
        or ("blood_waves" in vis_set)
        or ("slicing_winds" in vis_set)
        or ("honourbound_blade" in vis_set)
        or ("trampletoe" in vis_set)
        or ("legacy_of_trampletoe" in vis_set)
        or ("venopuncture_shatter" in vis_set)
        or ("herald_of_the_royal_queen" in vis_set)
        or ("warband_brinerot_arc" in vis_set)
        or (eviscerate_active and eff_radius_m >= 6.0)
        or infernal_step_active
    )

    blink_info = opt_skills.get("Blink") or {}
    has_blink = bool("Blink" in act_sp and blink_info.get("active", True))
    blink_cd_s = float(blink_info.get("cooldown_s", 4.0)) if has_blink else 4.0
    if has_blink and bool(blink_info.get("uhtred_constellation")):
        other_set.add("uhtred_3charge_blink")

    # Strict Criterion D: `has_teleport_attack` is ONLY True for active `eviscerate` or active `infernal_step`!
    has_teleport_attack = bool(eviscerate_active or infernal_step_active)

    # Separate Cyclone spin MS% (`attack_movement_speed_pct`) from walking/map MS% (`sustained_map_ms_pct`)!
    # When `clr_mode == "cyclone"`, the player spends ~70%+ of map time spinning in Cyclone, NOT walking;
    # teleporting skills (`eviscerate`, `infernal_step`) keep full walking `map_ms_pct`.
    atk_ms_pct = float(clr.get("clear_cyc_ms_pct", mob.get("clear_cyclone_ms_pct", mob.get("cyclone_ms_pct", 0.0))))
    map_ms_pct = float(mob.get("clear_walk_ms_pct", mob.get("walk_ms_pct", atk_ms_pct)))
    sustained_map_ms = (0.70 * atk_ms_pct + 0.30 * map_ms_pct) if clr_mode == "cyclone" else map_ms_pct
    move_inputs = {str(x) for x in (ma_map.get("movement_inputs") or ())}  # type: ignore[union-attr]
    has_rd_move = bool(rot_f.get("use_rending_dash", True) and ("Rending Dash" in move_inputs))
    ts = res.get("travel_skill") or {}
    rd_cd_s = float(ts.get("rd_cd_s", mob.get("rd_cd_s", 4.0)))
    rd_dist_m = float(ts.get("rd_distance_m", mob.get("rd_distance_m", 9.0)))
    if has_rd_move and rd_cd_s <= 4.2:
        other_set.add("rending_dash_cull_frenzy")
    atk_travel_m = (
        9.0 if has_rd_move else (6.5 if (eviscerate_active or infernal_step_active or atk_ms_pct >= 20.0) else 3.5)
    )
    # Non-Blink fast travel strictly from `Rending Dash` (NEVER double-count `Blink`, which is scored once via `has_blink`/`blink_cd_s`!).
    has_fast_travel = bool(has_rd_move and rd_cd_s <= 4.2 and rd_dist_m >= 8.0)
    travel_cd = rd_cd_s if has_rd_move else 99.0
    travel_dist = rd_dist_m if has_rd_move else 0.0

    ehp_floor = float(MAA_POB_EHP_FLOORS.get(t, 12000.0))
    est_ehp = float(defs.get("pob_total_ehp_est", 0.0))
    ehp_headroom = est_ehp / max(1.0, ehp_floor)

    phys_mh_floor = float(MAA_SURVIVABILITY_FLOORS.get(t, (3050.0, 5500.0, 12800.0, 12200.0))[1])
    phys_mh = float(defs.get("static_phys_mh", 0.0))
    phys_mh_headroom = phys_mh / max(1.0, phys_mh_floor)

    sus_ok = bool((off.get("sustain_detail") or {}).get("sustain_ok", False))
    clr_sus_ok = bool(clr.get("clear_sustain_ok", False))
    stress_d = defs.get("stress_diagnostics") or {}
    min_life_raw = stress_d.get("observed_min_life_pct")
    if sus_ok and clr_sus_ok and min_life_raw is not None and math.isfinite(float(min_life_raw)):
        sustain_margin = min(1.5, max(0.0, (float(min_life_raw) - 50.0) / 35.0))
    else:
        sustain_margin = 0.0

    squire_skills_auto = {str(s) for s in (dm.get("squire_automated_skills") or ())}  # type: ignore[union-attr]
    squire_casts_smark = bool("Sniper's Mark" in squire_skills_auto and int(dm.get("squire_smark_casts_48cyc", 0)) > 0)
    ezomyte_auto_curse = bool(ks.get("standard") == "ezomyte" and float(ks.get("banner_uptime", 0.0)) > 0.0)
    _blasp_opt = opt_skills.get("Blasphemy") if isinstance(opt_skills.get("Blasphemy"), dict) else {}
    blasphemy_auto = bool(
        "Blasphemy" in act_sp
        and bool(_blasp_opt.get("active"))
        and bool(_blasp_opt.get("auto_curse"))
        and str(_blasp_opt.get("curse") or "") in v4.LEGAL_BLASPHEMY_CURSES
    )

    vis_tuple = tuple(sorted(vis_set))
    auto_tuple = tuple(sorted(auto_set))
    other_tuple = tuple(sorted(other_set))
    # Backward-compatible non-herald visual list for `flashy_trigger_sources`
    non_herald_vis = tuple(s for s in vis_tuple if s not in fc.HERALD_TOKENS)

    return fc.FunComfortMetrics(
        boss_dps=boss_dps,
        clear_dps=clear_dps,
        clear_active_buttons=clear_btns,
        boss_active_buttons=boss_btns,
        clear_coverage_score=clear_cov,
        herald_active_and_verified=herald_verified,
        flashy_trigger_count=len(non_herald_vis),
        flashy_trigger_sources=non_herald_vis,
        has_blink=has_blink,
        blink_cd_s=blink_cd_s,
        has_teleport_attack=has_teleport_attack,
        net_move_speed_pct=atk_ms_pct,
        ehp_headroom_ratio=ehp_headroom,
        phys_mh_headroom_ratio=phys_mh_headroom,
        sustain_margin_norm=sustain_margin,
        auto_utility_comfort=bool(squire_casts_smark or ezomyte_auto_curse or blasphemy_auto),
        clear_effective_radius_m=eff_radius_m,
        has_screen_clear_chain=has_screen_clear_chain,
        verified_flashy_visual_sources=vis_tuple,
        verified_auto_trigger_sources=auto_tuple,
        verified_other_fun_sources=other_tuple,
        attack_movement_speed_pct=atk_ms_pct,
        attack_travel_distance_m=atk_travel_m,
        sustained_map_ms_pct=sustained_map_ms,
        has_fast_travel_skill=has_fast_travel,
        travel_skill_cd_s=travel_cd,
        travel_skill_distance_m=travel_dist,
        periodic_buff_buttons=periodic_btns,
    )


def build_maa_damage_optimum_ref(
    tier: str,
    records: Sequence[Mapping[str, object]],
    *,
    threshold_frac: float = fc.MIN_DAMAGE_FLOOR_FRAC,
) -> tuple[fc.DamageOptimumRef, dict[str, object]]:
    """Build a fair Pass-1 ``DamageOptimumRef`` plus separate ``opt_boss_std`` / ``opt_boss_exp`` / ``opt_clear`` metadata."""
    t = str(tier).strip().lower()
    if not records:
        raise ValueError(f"Cannot build DamageOptimumRef for tier={t!r} from empty legal record pool")
    best_std = (-1.0, "")
    best_exp = (-1.0, "")
    best_min = (-1.0, "")
    best_clr = (-1.0, "")
    for rec in records:
        lbl = str(rec.get("label") or "")
        s_val = float(rec.get("std_eff_dps_32m") or 0.0)
        e_val = float(rec.get("exp_eff_dps_32m") or 0.0)
        m_val = float(rec.get("min_boss_eff_dps_32m", min(s_val, e_val)))
        c_val = float(rec.get("clear_dps") or 0.0)
        best_std = max(best_std, (s_val, lbl))
        best_exp = max(best_exp, (e_val, lbl))
        best_min = max(best_min, (m_val, lbl))
        best_clr = max(best_clr, (c_val, lbl))
    ref = fc.DamageOptimumRef(
        stage=t,
        boss_dps=best_min[0],
        clear_dps=best_clr[0],
        boss_metric="min_std_exp_eff_dps_32m",
        clear_metric="clear_dps",
        threshold_frac=threshold_frac,
    )
    meta: dict[str, object] = {
        "stage": t,
        "boss_metric": ref.boss_metric,
        "clear_metric": ref.clear_metric,
        "threshold_frac": ref.threshold_frac,
        "opt_boss_std": round(best_std[0], 1),
        "opt_boss_std_label": best_std[1],
        "opt_boss_exp": round(best_exp[0], 1),
        "opt_boss_exp_label": best_exp[1],
        "opt_boss_min": round(best_min[0], 1),
        "opt_boss_min_label": best_min[1],
        "opt_clear": round(best_clr[0], 1),
        "opt_clear_label": best_clr[1],
        "pool_size": len(records),
    }
    return ref, meta


def _fc_candidate_summary(
    label: str,
    res: Mapping[str, object],
    metrics: fc.FunComfortMetrics,
    bd: Mapping[str, float],
    ref_meta: Mapping[str, object],
    *,
    hard_ok: bool,
    passes_all_floors: bool,
) -> dict[str, object]:
    off = res.get("offense") or {}
    std_d = float(((off.get("std") or {}).get("eff_dps_32m")) or 0.0)
    exp_d = float(((off.get("exp") or {}).get("eff_dps_32m")) or 0.0)
    opt_std = max(1.0, float(ref_meta["opt_boss_std"]))
    opt_exp = max(1.0, float(ref_meta["opt_boss_exp"]))
    opt_min = max(1.0, float(ref_meta["opt_boss_min"]))
    opt_clr = max(1.0, float(ref_meta["opt_clear"]))
    defs = res.get("defenses") or {}
    clr = res.get("clearing") or {}
    crit_map = fc.evaluate_fun_criteria(metrics)
    crit_cnt = int(sum(1 for ok in crit_map.values() if ok))
    passes_fun_gate = bool(crit_cnt >= fc.MIN_FUN_CRITERIA_MET)
    return {
        "label": label,
        "arch_id": str(res.get("arch_id") or ""),
        "bucket": _maa_archetype_bucket(res),
        "asc_name": str(res.get("asc_name") or ""),
        "giants_blood": bool(res.get("giants_blood", False)),
        "spirit_preset": str(res.get("spirit_preset") or ""),
        "clear_skill_mode": str(res.get("clear_skill_mode") or "cyclone"),
        "hard_ok": bool(hard_ok),
        "passes_all_floors": bool(passes_all_floors),
        "passes_fun_gate": passes_fun_gate,
        "criteria_met_count": crit_cnt,
        "criteria": crit_map,
        "fun_comfort_total": round(float(bd["total"]), 4),
        "std_eff_dps_32m": round(std_d, 1),
        "exp_eff_dps_32m": round(exp_d, 1),
        "clear_dps": round(metrics.clear_dps, 1),
        "std_ratio": round(std_d / opt_std, 4),
        "exp_ratio": round(exp_d / opt_exp, 4),
        "boss_min_ratio": round(metrics.boss_dps / opt_min, 4),
        "clear_ratio": round(metrics.clear_dps / opt_clr, 4),
        "has_blink": metrics.has_blink,
        "herald_verified": metrics.herald_active_and_verified,
        "flashy_triggers": list(metrics.flashy_trigger_sources),
        "verified_visual_sources": list(fc.resolve_visual_sources(metrics)),
        "verified_auto_trigger_sources": list(fc.resolve_auto_trigger_sources(metrics)),
        "verified_other_fun_sources": list(fc.resolve_other_fun_sources(metrics)),
        "clear_buttons": metrics.clear_active_buttons,
        "periodic_buff_buttons": metrics.periodic_buff_buttons,
        "boss_buttons": metrics.boss_active_buttons,
        "cyc_radius_m": round(float(clr.get("clear_cyc_radius_m", 0.0)), 2),
        "cyc_ms_pct": round(metrics.net_move_speed_pct, 1),
        "map_ms_pct": round(float(metrics.sustained_map_ms_pct or metrics.net_move_speed_pct), 1),
        "pob_ehp_est": round(float(defs.get("pob_total_ehp_est", 0.0)), 1),
        "life": round(float(defs.get("life", 0.0)), 1),
        "phys_mh": round(float(defs.get("static_phys_mh", 0.0)), 1),
    }


def select_maa_fun_comfort_winner(
    tier: str,
    candidates: Sequence[tuple[dict, bool, str]],
    ref: fc.DamageOptimumRef,
    ref_meta: Mapping[str, object],
) -> tuple[dict, dict[str, object], dict[str, object]]:
    """Select the deterministic Pass-2 winner enforcing >= 75% Std/Exp/Clear floors AND >= 5/7 fun criteria A-G."""
    opt_std = float(ref_meta["opt_boss_std"])
    opt_exp = float(ref_meta["opt_boss_exp"])
    thr = float(ref.threshold_frac)
    fc_entries: list[tuple[tuple[int, str, dict, fc.FunComfortMetrics], bool, fc.FunComfortMetrics]] = []
    summaries: list[dict[str, object]] = []
    hard_ok_cnt = 0
    pass_floor_cnt = 0
    pass_fun_cnt = 0
    pass_both_cnt = 0

    for idx, (res, base_hard_ok, label) in enumerate(candidates):
        metrics = extract_maa_fun_comfort_metrics(res, tier)
        bd = fc.compute_fun_comfort_score(metrics, ref)
        off = res.get("offense") or {}
        std_d = float(((off.get("std") or {}).get("eff_dps_32m")) or 0.0)
        exp_d = float(((off.get("exp") or {}).get("eff_dps_32m")) or 0.0)
        sep_ok = (std_d >= thr * opt_std) and (exp_d >= thr * opt_exp)
        passes_floor_all = bool(base_hard_ok and bd["passes_floor"] >= 0.5 and sep_ok)
        passes_fun = bool(base_hard_ok and bd["passes_fun_gate"] >= 0.5)
        if base_hard_ok:
            hard_ok_cnt += 1
        if passes_floor_all:
            pass_floor_cnt += 1
        if passes_fun:
            pass_fun_cnt += 1
        if passes_floor_all and passes_fun:
            pass_both_cnt += 1
        summaries.append(
            _fc_candidate_summary(
                label, res, metrics, bd, ref_meta, hard_ok=base_hard_ok, passes_all_floors=passes_floor_all
            )
        )
        fc_entries.append(((idx, label, res, metrics), bool(base_hard_ok and sep_ok), metrics))

    picked = fc.select_fun_comfort_winner(fc_entries, ref)
    if picked is None:
        fail_kind = "fun_gate(<5/7 criteria A-G)" if pass_floor_cnt > 0 else f"damage_floor(<{thr:.2f} Std/Exp/Clear)"
        raise RuntimeError(
            f"No {tier!r} Duelist candidate passed {fail_kind} "
            f"(pool={len(candidates)}, hard_ok={hard_ok_cnt}, passing_floor={pass_floor_cnt}, "
            f"passing_fun_gate={pass_fun_cnt}, passing_both={pass_both_cnt}, ref={ref_meta})"
        )
    (_win_idx, win_label, win_res, win_metrics), win_bd = picked
    win_bd_out: dict[str, object] = {k: round(float(v), 4) for k, v in win_bd.items()}
    off_w = win_res.get("offense") or {}
    w_std = float(((off_w.get("std") or {}).get("eff_dps_32m")) or 0.0)
    w_exp = float(((off_w.get("exp") or {}).get("eff_dps_32m")) or 0.0)
    assert w_std >= thr * opt_std, f"{tier} winner std_eff_dps_32m {w_std} < {thr} * {opt_std}"
    assert w_exp >= thr * opt_exp, f"{tier} winner exp_eff_dps_32m {w_exp} < {thr} * {opt_exp}"
    win_criteria = fc.evaluate_fun_criteria(win_metrics)
    win_bd_out["std_ratio"] = round(w_std / max(1.0, opt_std), 4)
    win_bd_out["exp_ratio"] = round(w_exp / max(1.0, opt_exp), 4)
    win_bd_out["criteria_met_count"] = sum(1 for ok in win_criteria.values() if ok)
    win_bd_out["criteria"] = win_criteria
    win_bd_out["verified_visual_sources"] = list(fc.resolve_visual_sources(win_metrics))
    win_bd_out["verified_auto_trigger_sources"] = list(fc.resolve_auto_trigger_sources(win_metrics))
    win_bd_out["verified_other_fun_sources"] = list(fc.resolve_other_fun_sources(win_metrics))

    legal_sums = [s for s in summaries if s["hard_ok"]]
    pass_sums = [s for s in summaries if s["passes_all_floors"] and s["passes_fun_gate"]]
    best_by_bucket: dict[str, dict[str, object]] = {}
    for s in sorted(
        legal_sums,
        key=lambda x: (
            1 if (x["passes_all_floors"] and x["passes_fun_gate"]) else 0,
            1 if x["passes_all_floors"] else 0,
            float(x["fun_comfort_total"]),
            float(x["boss_min_ratio"]),
        ),
        reverse=True,
    ):
        bkt = str(s["bucket"])
        if bkt not in best_by_bucket:
            best_by_bucket[bkt] = s
    best_dmg_first = (
        max(
            legal_sums,
            key=lambda x: (float(x["boss_min_ratio"]) + 0.5 * float(x["clear_ratio"]), float(x["std_eff_dps_32m"])),
        )
        if legal_sums
        else None
    )
    best_fc_overall = (
        max(
            pass_sums,
            key=lambda x: (float(x["fun_comfort_total"]), float(x["boss_min_ratio"]), float(x["clear_ratio"])),
        )
        if pass_sums
        else None
    )
    top_qualifying = sorted(
        pass_sums,
        key=lambda x: (float(x["fun_comfort_total"]), float(x["boss_min_ratio"]), float(x["clear_ratio"])),
        reverse=True,
    )[:8]

    metrics_dict = dataclasses.asdict(win_metrics)
    metrics_dict["flashy_trigger_sources"] = list(win_metrics.flashy_trigger_sources)
    metrics_dict["verified_flashy_visual_sources"] = list(fc.resolve_visual_sources(win_metrics))
    metrics_dict["verified_auto_trigger_sources"] = list(fc.resolve_auto_trigger_sources(win_metrics))
    metrics_dict["verified_other_fun_sources"] = list(fc.resolve_other_fun_sources(win_metrics))
    summary_out: dict[str, object] = {
        "pool_total": len(candidates),
        "pool_hard_ok": hard_ok_cnt,
        "pool_passing_floor": pass_floor_cnt,
        "pool_passing_fun_gate": pass_fun_cnt,
        "pool_passing_both": pass_both_cnt,
        "winner_label": win_label,
        "winner_metrics": metrics_dict,
        "runner_ups": {
            "best_damage_first": best_dmg_first,
            "best_fun_comfort": best_fc_overall,
            "best_by_archetype": best_by_bucket,
            "top_qualifying": top_qualifying,
        },
    }
    return win_res, win_bd_out, summary_out


def _passes_fc_polish_gate(tier: str, row_chk: dict) -> bool:
    """Enforce BOTH >=75% Std/Exp/Clear damage floors, WS1/WS2 EHP floors, AND strict >=5/7 fun_comfort gate after polish."""
    if tier in MAA_POB_EHP_FLOORS:
        if not meets_ehp_qualification(row_chk, tier, use_search_margin=True):
            return False
        if row_chk.get("alloc_nodes") and row_chk.get("weapon_set_2_nodes") is not None:
            ws1_sel_chk, _ = _ws1_ehp_search_est(tier, row_chk, row_chk)
            if not meets_pob_ehp_threshold(tier, float(ws1_sel_chk)):
                return False
    rm = (row_chk.get("search_evidence") or {}).get("damage_optimum_ref")
    if not isinstance(rm, dict):
        return True
    thr = float(rm.get("threshold_frac", fc.MIN_DAMAGE_FLOOR_FRAC))
    s_v = float(row_chk["offense"]["std"]["eff_dps_32m"])
    e_v = float(row_chk["offense"]["exp"]["eff_dps_32m"])
    c_v = float(row_chk["clearing"]["clear_dps"])
    if not (
        s_v >= thr * float(rm["opt_boss_std"])
        and e_v >= thr * float(rm["opt_boss_exp"])
        and min(s_v, e_v) >= thr * float(rm["opt_boss_min"])
        and c_v >= thr * float(rm["opt_clear"])
    ):
        return False
    m_chk = extract_maa_fun_comfort_metrics(row_chk, tier)
    ref_obj = fc.DamageOptimumRef(
        stage=tier,
        boss_dps=float(rm["opt_boss_min"]),
        clear_dps=float(rm["opt_clear"]),
        boss_metric=str(rm.get("boss_metric", "min_std_exp_eff_dps_32m")),
        clear_metric=str(rm.get("clear_metric", "clear_dps")),
        threshold_frac=thr,
    )
    bd = fc.compute_fun_comfort_score(m_chk, ref_obj)
    return bool(
        bd["passes_floor"] >= 0.5
        and bd["passes_fun_gate"] >= 0.5
        and int(bd["criteria_met_count"]) >= fc.MIN_FUN_CRITERIA_MET
    )


def validate_final_fun_comfort_gate(tier: str, fc_row: dict) -> dict[str, object] | None:
    """Re-verify final Late/Chase damage floors (>=75% Std/Exp/Clear) AND strict >=5/7 fun_comfort gate."""
    _fc_se = fc_row.setdefault("search_evidence", {})
    _ref_m = _fc_se.get("damage_optimum_ref")
    if not isinstance(_ref_m, dict):
        return None
    _fin_m = extract_maa_fun_comfort_metrics(fc_row, tier)
    _fin_std = float(fc_row["offense"]["std"]["eff_dps_32m"])
    _fin_exp = float(fc_row["offense"]["exp"]["eff_dps_32m"])
    _fin_min = min(_fin_std, _fin_exp)
    _fin_clr = float(fc_row["clearing"]["clear_dps"])
    _fin_lbl = f"final:{fc_row.get('arch_id', '')}|sp={fc_row.get('spirit_preset', '')}"
    if _fin_std > float(_ref_m["opt_boss_std"]):
        _ref_m["opt_boss_std"] = round(_fin_std, 1)
        _ref_m["opt_boss_std_label"] = _fin_lbl
    if _fin_exp > float(_ref_m["opt_boss_exp"]):
        _ref_m["opt_boss_exp"] = round(_fin_exp, 1)
        _ref_m["opt_boss_exp_label"] = _fin_lbl
    if _fin_min > float(_ref_m["opt_boss_min"]):
        _ref_m["opt_boss_min"] = round(_fin_min, 1)
        _ref_m["opt_boss_min_label"] = _fin_lbl
    if _fin_clr > float(_ref_m["opt_clear"]):
        _ref_m["opt_clear"] = round(_fin_clr, 1)
        _ref_m["opt_clear_label"] = _fin_lbl
    for _bp_row in _fc_se.get("fun_comfort_benchmark_dps_probes") or ():
        if not isinstance(_bp_row, dict):
            continue
        _bp_lbl = str(_bp_row.get("label") or "bench:probe")
        _bp_s = float(_bp_row.get("std_eff_dps_32m") or 0.0)
        _bp_e = float(_bp_row.get("exp_eff_dps_32m") or 0.0)
        _bp_m = min(_bp_s, _bp_e) if (_bp_s > 0.0 and _bp_e > 0.0) else 0.0
        _bp_c = float(_bp_row.get("clear_dps") or 0.0)
        if _bp_s > float(_ref_m["opt_boss_std"]):
            _ref_m["opt_boss_std"] = round(_bp_s, 1)
            _ref_m["opt_boss_std_label"] = _bp_lbl
        if _bp_e > float(_ref_m["opt_boss_exp"]):
            _ref_m["opt_boss_exp"] = round(_bp_e, 1)
            _ref_m["opt_boss_exp_label"] = _bp_lbl
        if _bp_m > float(_ref_m["opt_boss_min"]):
            _ref_m["opt_boss_min"] = round(_bp_m, 1)
            _ref_m["opt_boss_min_label"] = _bp_lbl
        if _bp_c > float(_ref_m["opt_clear"]):
            _ref_m["opt_clear"] = round(_bp_c, 1)
            _ref_m["opt_clear_label"] = _bp_lbl
    _thr = float(_ref_m.get("threshold_frac", fc.MIN_DAMAGE_FLOOR_FRAC))
    _ref_obj = fc.DamageOptimumRef(
        stage=tier,
        boss_dps=float(_ref_m["opt_boss_min"]),
        clear_dps=float(_ref_m["opt_clear"]),
        boss_metric=str(_ref_m.get("boss_metric", "min_std_exp_eff_dps_32m")),
        clear_metric=str(_ref_m.get("clear_metric", "clear_dps")),
        threshold_frac=_thr,
    )
    _fin_bd = fc.compute_fun_comfort_score(_fin_m, _ref_obj)
    _fin_criteria = fc.evaluate_fun_criteria(_fin_m)
    assert _fin_bd["passes_floor"] >= 0.5, f"Final {tier} failed fun_comfort damage floor: {_fin_bd}"
    assert _fin_bd["passes_fun_gate"] >= 0.5 and int(_fin_bd["criteria_met_count"]) >= fc.MIN_FUN_CRITERIA_MET, (
        f"Final {tier} failed strict >= {fc.MIN_FUN_CRITERIA_MET}/7 fun_comfort gate: "
        f"criteria_met_count={int(_fin_bd['criteria_met_count'])}, criteria={_fin_criteria}"
    )
    assert _fin_std >= _thr * float(_ref_m["opt_boss_std"]), (
        f"Final {tier} std_eff_dps_32m {_fin_std} < {_thr} * {_ref_m['opt_boss_std']}"
    )
    assert _fin_exp >= _thr * float(_ref_m["opt_boss_exp"]), (
        f"Final {tier} exp_eff_dps_32m {_fin_exp} < {_thr} * {_ref_m['opt_boss_exp']}"
    )
    assert _fin_clr >= _thr * float(_ref_m["opt_clear"]), (
        f"Final {tier} clear_dps {_fin_clr} < {_thr} * {_ref_m['opt_clear']}"
    )
    _fin_bd_out: dict[str, object] = {k: round(float(v), 4) for k, v in _fin_bd.items()}
    _fin_bd_out["std_ratio"] = round(_fin_std / float(_ref_m["opt_boss_std"]), 4)
    _fin_bd_out["exp_ratio"] = round(_fin_exp / float(_ref_m["opt_boss_exp"]), 4)
    _fin_bd_out["criteria_met_count"] = sum(1 for ok in _fin_criteria.values() if ok)
    _fin_bd_out["criteria"] = _fin_criteria
    _fin_bd_out["verified_visual_sources"] = list(fc.resolve_visual_sources(_fin_m))
    _fin_bd_out["verified_auto_trigger_sources"] = list(fc.resolve_auto_trigger_sources(_fin_m))
    _fin_bd_out["verified_other_fun_sources"] = list(fc.resolve_other_fun_sources(_fin_m))
    _fc_se["fun_comfort_breakdown"] = _fin_bd_out
    _fm_d = dataclasses.asdict(_fin_m)
    _fm_d["flashy_trigger_sources"] = list(_fin_m.flashy_trigger_sources)
    _fm_d["verified_flashy_visual_sources"] = list(fc.resolve_visual_sources(_fin_m))
    _fm_d["verified_auto_trigger_sources"] = list(fc.resolve_auto_trigger_sources(_fin_m))
    _fm_d["verified_other_fun_sources"] = list(fc.resolve_other_fun_sources(_fin_m))
    _fc_se["fun_comfort_metrics"] = _fm_d
    return _fin_bd_out


def _worker_maa_fun_comfort_eval(args: tuple) -> tuple[int, dict | None, dict | None, str]:
    """Top-level picklable worker evaluating one Pass-2 comfort/fun or Pass-1 pure-Boss/Clear candidate."""
    idx, tier, payload = args
    try:
        r_sim, bp_rep, items, _jwls, _disc = _replay_tier(tier, payload, stress=False)
        anoint = str(payload.get("anoint_name") or "")
        out_rec = dict(r_sim)
        for mk in (
            "asc_id",
            "asc_name",
            "asc_start",
            "giants_blood",
            "weapon_mode",
            "use_laviangas",
            "knight_standard",
            "knight_crusade_mode",
            "squire_skills",
            "gear_spec",
            "arch_id",
            "asc_preset",
            "karui_lesson",
            "spirit_preset",
            "heralds",
            "defensive_style",
            "formative_years",
            "anoint_name",
            "chase_use_atalui",
            "clear_cyclone_ws1",
            "map_stance_mode",
            "map_charge_route",
            "jewel_family_best_scores",
            "clear_skill_mode",
            "ws1_sword_base",
            "use_cradle_of_blood",
            "warband_choice",
        ):
            if mk in payload:
                out_rec[mk] = payload[mk]
        out_rec["searched_supports"] = _support_map(bp_rep)
        out_rec["cyc_supports"] = list(bp_rep.cyc_supports or ())
        out_rec["icry_supports"] = list(bp_rep.icry_supports or ())
        out_rec["bc_supports"] = list(bp_rep.bc_supports or ())
        out_rec["smark_supports"] = list(bp_rep.smark_supports or ())
        out_rec["rd_supports"] = list(bp_rep.rd_supports or ())
        if bp_rep.clear_skill_mode == "eviscerate" or bp_rep.eviscerate_supports:
            out_rec["eviscerate_supports"] = list(bp_rep.eviscerate_supports or v4.DEFAULT_EVISCERATE_SUPPORTS)
        if bp_rep.clear_skill_mode == "infernal_step" or bp_rep.infernal_step_supports:
            out_rec["infernal_step_supports"] = list(bp_rep.infernal_step_supports or v4.DEFAULT_INFERNAL_STEP_SUPPORTS)
        svs = (payload.get("gear_spec") or {}).get("special_variants") or ()
        out_rec["special_variants_adopted"] = list(svs)
        # Verify Set I (WS1) travel-attribute feasibility alongside Set II so Pass 2 never selects a variant
        # that passes Set II while failing `sync_endgame_with_monotonic_travel` on Set I (e.g. Blink + Spirit amulet).
        ws1_nodes = list(out_rec.get("weapon_set_1_nodes") or ())
        ws1_tm: dict[str, str] | None = None
        if ws1_nodes:
            from sebbuild_poe2.maa_sword import builder as _B

            snum = 9 if tier == "late" else 10
            clv = 95 if tier == "late" else 98
            sbar = _B.stage_skill_bar(snum, out_rec)
            gs_req, gd_req, gi_req = _B.calc_global_support_reqs(sbar)
            _w_granted = _B._granted_no_res_skill_levels(items).keys()
            ps_req, pd_req, pi_req = _B.calc_per_skill_support_reqs(sbar, clv, snum, item_granted_skills=_w_granted)
            asc_l = out_rec.get("asc_nodes") or ()
            _aid, _, _ = _B._resolve_duelist_asc_meta(asc_l, out_rec)
            w_red = 0.0 if _aid == "Duelist2" else (50.0 if ("1718" in asc_l) else 20.0)
            agg_w = v4.v3items.aggregate_v3_loadout(
                [it for it in items if not it.slot.startswith("Jewel")],
                weapon_attr_red_pct=w_red,
                giants_blood=bool(out_rec.get("giants_blood", False)),
            )
            ns = max(int(agg_w["req_str"]), gs_req, ps_req)
            nd = max(int(agg_w["req_dex"]), gd_req, pd_req)
            ni = max(int(agg_w["req_int"]), gi_req, pi_req)
            gg_w = agg_w["global"]
            alloc_n = list(out_rec["alloc_nodes"])
            w2_n = set(out_rec.get("weapon_set_2_nodes") or ())
            ws1_full = sorted((set(alloc_n) - w2_n) | set(ws1_nodes), key=int)
            tm = dict(out_rec.get("travel_allocs") or {})
            for tn in ws1_full:
                tm.setdefault(tn, "str")
            _, s1, d1, i1 = _B.eval_stage_attrs(
                ws1_full,
                tm,
                gg_w.get("str", 0.0),
                gg_w.get("dex", 0.0),
                gg_w.get("int", 0.0),
                jewel_loadout=_jwls,
                disconnected_nodes=_disc,
                amulet_anoint=anoint,
            )
            if s1 < ns or d1 < nd or i1 < ni:
                w1_set = set(ws1_nodes)
                for _ in range(24):
                    sb2, s2, d2, i2 = _B.eval_stage_attrs(
                        alloc_n,
                        tm,
                        gg_w.get("str", 0.0),
                        gg_w.get("dex", 0.0),
                        gg_w.get("int", 0.0),
                        jewel_loadout=_jwls,
                        disconnected_nodes=_disc,
                        amulet_anoint=anoint,
                    )
                    sb1, s1, d1, i1 = _B.eval_stage_attrs(
                        ws1_full,
                        tm,
                        gg_w.get("str", 0.0),
                        gg_w.get("dex", 0.0),
                        gg_w.get("int", 0.0),
                        jewel_loadout=_jwls,
                        disconnected_nodes=_disc,
                        amulet_anoint=anoint,
                    )
                    if min(s1, s2) >= ns and min(d1, d2) >= nd and min(i1, i2) >= ni:
                        break
                    cur_def = (
                        max(0, ns - s1)
                        + max(0, nd - d1)
                        + max(0, ni - i1)
                        + max(0, ns - s2)
                        + max(0, nd - d2)
                        + max(0, ni - i2)
                    )
                    best_mv = None
                    best_def = cur_def
                    for k in sorted(
                        set(sb1) | set(sb2), key=lambda x: (0 if (x in w1_set or x in w2_n) else 1, int(x))
                    ):
                        ca = tm.get(k, "str")
                        for da in ("str", "dex", "int"):
                            if da == ca:
                                continue
                            tr = dict(tm)
                            tr[k] = da
                            _, ts2, td2, ti2 = _B.eval_stage_attrs(
                                alloc_n,
                                tr,
                                gg_w.get("str", 0.0),
                                gg_w.get("dex", 0.0),
                                gg_w.get("int", 0.0),
                                jewel_loadout=_jwls,
                                disconnected_nodes=_disc,
                                amulet_anoint=anoint,
                            )
                            _, ts1, td1, ti1 = _B.eval_stage_attrs(
                                ws1_full,
                                tr,
                                gg_w.get("str", 0.0),
                                gg_w.get("dex", 0.0),
                                gg_w.get("int", 0.0),
                                jewel_loadout=_jwls,
                                disconnected_nodes=_disc,
                                amulet_anoint=anoint,
                            )
                            df = (
                                max(0, ns - ts1)
                                + max(0, nd - td1)
                                + max(0, ni - ti1)
                                + max(0, ns - ts2)
                                + max(0, nd - td2)
                                + max(0, ni - ti2)
                            )
                            if df < best_def:
                                best_def = df
                                best_mv = (k, da)
                                if df == 0:
                                    break
                        if best_def == 0:
                            break
                    if best_mv is None:
                        break
                    tm[best_mv[0]] = best_mv[1]
                _, s1, d1, i1 = _B.eval_stage_attrs(
                    ws1_full,
                    tm,
                    gg_w.get("str", 0.0),
                    gg_w.get("dex", 0.0),
                    gg_w.get("int", 0.0),
                    jewel_loadout=_jwls,
                    disconnected_nodes=_disc,
                    amulet_anoint=anoint,
                )
                _, s2, d2, i2 = _B.eval_stage_attrs(
                    alloc_n,
                    tm,
                    gg_w.get("str", 0.0),
                    gg_w.get("dex", 0.0),
                    gg_w.get("int", 0.0),
                    jewel_loadout=_jwls,
                    disconnected_nodes=_disc,
                    amulet_anoint=anoint,
                )
                if min(s1, s2) < ns or min(d1, d2) < nd or min(i1, i2) < ni:
                    return idx, None, None, f"ws1 attr shortfall {s1}/{d1}/{i1} vs {ns}/{nd}/{ni}"
            ws1_tm = tm
        ledger = build_maa_whole_build_cost_ledger(tier, out_rec, items, svs, anoint_name=anoint)
        # Private search field (popped by the Pass-2 absorber): conservative Set I PoB2 TotalEHP estimate.
        out_rec["_ws1_ehp_search_est"] = _ws1_ehp_search_est(tier, payload, out_rec, travel_allocs=ws1_tm)
        return idx, out_rec, ledger, ""
    except (ValueError, RuntimeError, AssertionError, KeyError) as exc:
        return idx, None, None, str(exc)


def _is_maa_fc_hard_ok(
    tier: str, res: Mapping[str, object], ledger: Mapping[str, object] | None, *, use_search_margin: bool
) -> bool:
    if ledger is not None:
        if not ledger.get("within_known_budget_gate", False):
            return False
        if ledger.get("unobtainable_uniques"):
            return False
    if not meets_all_tier_gates(res, tier, use_search_margin=use_search_margin):  # type: ignore[arg-type]
        return False
    off = res.get("offense") or {}
    if not (off.get("sustain_detail") or {}).get("sustain_ok", False):  # type: ignore[union-attr]
        return False
    if not (res.get("clearing") or {}).get("clear_sustain_ok", False):  # type: ignore[union-attr]
        return False
    slots_info = res.get("skill_gem_slots") or {}
    if isinstance(slots_info, Mapping) and slots_info and not bool(slots_info.get("legal", True)):
        return False
    attrs = res.get("attributes") or {}
    if (
        isinstance(attrs, Mapping)
        and attrs
        and any(int(attrs.get(k, 0)) < int(attrs.get("req_" + k, 0)) for k in ("str", "dex", "int"))
    ):
        return False
    # Reject dead Body Armour jewel prefixes on 0-Armour Cloak of Flame!
    gs_chk = res.get("gear_spec") or {}
    if isinstance(gs_chk, Mapping) and str(gs_chk.get("body_mode") or "") == "cloak_of_flame":
        for _jw_chk in (res.get("jewel_summary") or {}).get("jewels") or ():
            if not isinstance(_jw_chk, Mapping):
                continue
            for _jm_chk in list(_jw_chk.get("prefixes") or ()) + list(_jw_chk.get("mods") or ()):
                if isinstance(_jm_chk, Mapping) and (
                    _jm_chk.get("mod_key") == "armour_body_armour"
                    or _jm_chk.get("stat_key") in ("body_armour_pct", "armour_body_armour")
                ):
                    return False
    sp = res.get("spirit") or {}
    return float(sp.get("used", 1e9)) <= float(sp.get("total", 0.0))  # type: ignore[union-attr]


_MAA_ARCHETYPE_BUCKETS: tuple[str, ...] = ("maa_2h", "maa_gb", "knight_2h", "knight_gb", "knight_honourbound")


def _maa_fc_rejection_reason(
    tier: str,
    res: Mapping[str, object] | None,
    ledger: Mapping[str, object] | None,
    err: str,
    *,
    use_search_margin: bool,
) -> str:
    """Return a compact, normalized rejection reason for archetype-coverage auditing."""
    if res is None or ledger is None:
        e_low = (err or "").lower()
        if "attr shortfall" in e_low:
            return "attr_shortfall"
        if "uncapped res" in e_low or "chaos" in e_low:
            return "uncapped_res"
        if "spirit" in e_low:
            return "spirit_overcap"
        if "duplicate" in e_low and ("augment" in e_low or "rune" in e_low):
            return "duplicate_limited_augment"
        if "giant's blood" in e_low:
            return "giants_blood_missing"
        if "unobtainable" in e_low or "megalomaniac" in e_low:
            return "unobtainable_unique"
        return f"eval_error:{(err or 'unknown')[:48]}"
    if not ledger.get("within_known_budget_gate", False):
        return "budget_exceeded"
    if ledger.get("unobtainable_uniques"):
        return "unobtainable_unique"
    slots_info = res.get("skill_gem_slots") or {}
    if isinstance(slots_info, Mapping) and slots_info and not bool(slots_info.get("legal", True)):
        return f"skill_gem_slots_overcap:{slots_info.get('used')}/{slots_info.get('max')}"
    sp = res.get("spirit") or {}
    if float(sp.get("used", 1e9)) > float(sp.get("total", 0.0)):  # type: ignore[union-attr]
        return "spirit_overcap"
    off = res.get("offense") or {}
    if not (off.get("sustain_detail") or {}).get("sustain_ok", False):  # type: ignore[union-attr]
        return "sustain_fail"
    if not (res.get("clearing") or {}).get("clear_sustain_ok", False):  # type: ignore[union-attr]
        return "clear_sustain_fail"
    if not meets_all_tier_gates(res, tier, use_search_margin=use_search_margin):  # type: ignore[arg-type]
        if not meets_ehp_qualification(res, tier, use_search_margin=use_search_margin):  # type: ignore[arg-type]
            return "ehp_below_floor"
        return f"tier_gate:{_tier_gate_failure_reason(res, tier, use_search_margin=use_search_margin)[:48]}"  # type: ignore[arg-type]
    return ""


def _make_fc_variant_payload(
    base: dict,
    *,
    sp_pre: str | None = None,
    rot_override: Mapping[str, object] | None = None,
    opt_override: Mapping[str, bool] | None = None,
    gs_override: Mapping[str, object] | None = None,
    asc_preset_override: str | None = None,
    clear_skill_mode: str | None = None,
    ss_override: Mapping[str, Sequence[str]] | None = None,
    drop_travel: bool = False,
    preserve_exact: bool = False,
    fit_skill_slots: bool = False,
    clear_benchmark: bool = False,
    anoint_override: str | None = None,
    prism_cyclone: tuple[str, int] | None = None,
    jewel_override: Mapping[str, Mapping[str, object]] | None = None,
) -> dict:
    """Copy ``base`` with Pass-2 comfort/fun or pure-Boss/Clear probe overrides applied.

    ``prism_cyclone=(socket_nid, level)`` puts ``Prism of Belief (+level Cyclone)`` into that jewel socket, replacing
    the existing Prism there or a standard rare jewel (``_pure_clear_prism_sockets`` picks legal sockets).
    ``jewel_override`` maps socket ids to serialized jewels (e.g. `_offensive_emerald_jewel`) placed there.
    """
    p = copy.deepcopy(base)
    p.pop("search_evidence", None)
    if not preserve_exact:
        p["clear_cyclone_ws1"] = True
    if drop_travel:
        p.pop("travel_allocs", None)
    if clear_skill_mode is not None:
        p["clear_skill_mode"] = str(clear_skill_mode)
    if ss_override:
        ss_d = dict(p.get("searched_supports") or {})
        for sk_k, sup_v in ss_override.items():
            ss_d[sk_k] = list(sup_v)
        p["searched_supports"] = ss_d
    gs_d = dict(p.get("gear_spec") or {})
    if gs_override:
        gs_d.update(gs_override)
        # Strip incompatible unique-only special variants when swapping the amulet away from Hinekora's Sight.
        if "amulet_mode" in gs_override and str(gs_override["amulet_mode"]) != "hinekora":
            sv_list = list(gs_d.get("special_variants") or ())
            gs_d["special_variants"] = [
                sv
                for sv in sv_list
                if not (str(sv.get("variant_id", "")) if isinstance(sv, dict) else str(sv)).startswith("hinekora_")
            ]
        if "use_cradle_of_blood" in gs_override:
            p["use_cradle_of_blood"] = bool(gs_override["use_cradle_of_blood"])
        if "ws1_sword_base" in gs_override:
            p["ws1_sword_base"] = str(gs_override["ws1_sword_base"])
        p["gear_spec"] = gs_d
    if asc_preset_override and asc_preset_override in _MAA_ASC_PRESETS:
        ap = _MAA_ASC_PRESETS[asc_preset_override]
        asc_id, asc_name, _asc_cls_id, asc_start = v4.resolve_duelist_asc_meta(ap["nodes"], ap)
        p["asc_preset"] = asc_preset_override
        p["asc_nodes"] = list(ap["nodes"])
        p["asc_id"] = asc_id
        p["asc_name"] = asc_name
        p["asc_start"] = asc_start
        p["knight_standard"] = ap.get("knight_standard", "none")
        p["knight_crusade_mode"] = ap.get("knight_crusade_mode", "boss_dmg")
        p["squire_skills"] = list(ap.get("squire_skills") or ())
        p["defensive_style"] = ap.get("defensive_style", "none")
        p["formative_years"] = ap.get("formative_years", "none")
        p["warband_choice"] = ap.get("warband_choice", "none")
    if anoint_override is not None:
        p["anoint_name"] = str(anoint_override)
        p.pop("anoint_node", None)
    if prism_cyclone is not None:
        pr_sock, pr_lv = str(prism_cyclone[0]), int(prism_cyclone[1])
        js_d = copy.deepcopy(p.get("jewel_summary") or {})
        js_d["jewels"] = [
            (
                {
                    "family": "prism_of_belief",
                    "socket_nid": jd["socket_nid"],
                    "skill_name": "Cyclone",
                    "level_bonus": pr_lv,
                    "corrupt_implicit": None,
                }
                if str(jd.get("socket_nid")) == pr_sock
                else jd
            )
            for jd in js_d.get("jewels") or ()
        ]
        p["jewel_summary"] = js_d
    if jewel_override:
        js_d = copy.deepcopy(p.get("jewel_summary") or {})
        js_d["jewels"] = [
            copy.deepcopy(jewel_override[str(jd.get("socket_nid"))])
            if str(jd.get("socket_nid")) in jewel_override
            else jd
            for jd in js_d.get("jewels") or ()
        ]
        p["jewel_summary"] = js_d
    ma_d = dict(p.get("manual_actions") or {})
    rf = dict(ma_d.get("rotation_flags") or {})
    if sp_pre is not None:
        p["spirit_preset"] = sp_pre
        p["heralds"] = list(_heralds_for_spirit_preset(sp_pre))
        p.pop("active_spirit_gems", None)
        toks = set(sp_pre.lower().split("_"))
        rf["use_blink"] = "blink" in toks
        rf["use_defiance_banner"] = ("dfb" in toks) or ("defiance" in sp_pre.lower())
        rf["use_blasphemy"] = "blasphemy" in toks
        rf["use_seething_metal"] = "seething" in toks
    if gs_override and "use_ws3_greentusk" in gs_override:
        rf["use_ws3_greentusk"] = bool(gs_override["use_ws3_greentusk"])
    if rot_override:
        rf.update(rot_override)
        p["map_stance_mode"] = str(rf.get("map_stance_mode", p.get("map_stance_mode", "none")))
        p["map_charge_route"] = str(rf.get("map_charge_route", p.get("map_charge_route", "none")))
    if opt_override:
        rf.update(opt_override)
        if "use_seething_metal" in opt_override and not opt_override["use_seething_metal"]:
            p["active_spirit_gems"] = [g for g in (p.get("active_spirit_gems") or ()) if g != "Seething Metal"]
    # Enforce PoE2 1.0's <= 9 (+ Unset Ring) Skill Gem Slots cap cleanly on generated Phase-4 search variants
    # ONLY when `fit_skill_slots=True` (never mutates direct unit-test calls or `preserve_exact=True`!).
    if fit_skill_slots and not preserve_exact:
        _clr_p = str(p.get("clear_skill_mode") or "cyclone").strip().lower()
        _sp_p_list = _estimated_spirit_gems_for_preset(
            str(p.get("spirit_preset") or ""),
            list(p.get("heralds") or ()),
        )
        # Count socketed non-granted skills matching `engine.count_blueprint_skill_gem_slots`
        _opt_keys_keep = set(opt_override.keys()) if opt_override else set()
        _rot_keys_keep = set(rot_override.keys()) if rot_override else set()
        _explicit_keep = {k for k in (_opt_keys_keep | _rot_keys_keep) if bool(rf.get(k, False))}

        def _count_payload_slots() -> int:
            sks: set[str] = {"Worldcutter", "Cyclone"}
            if rf.get("use_rending_dash", True):
                sks.add("Rending Dash")
            if rf.get("use_bloodied_blade", True):
                sks.add("Bloodied Blade")
            if rf.get("use_sand_scour", True):
                sks.add("Sand Scour")
            if rf.get("use_icry", True):
                sks.add("Infernal Cry")
            if rf.get("use_blade_conduit", False):
                sks.add("Blade Conduit")
            if rf.get("use_sandblast", True):
                sks.add("Sandblast")
            if rf.get("use_smark", True):
                sks.add("Sniper's Mark")
            for _spn in _sp_p_list:
                sks.add(_spn)
            if _clr_p == "eviscerate":
                sks.add("Eviscerate")
            elif _clr_p == "blade_plunge":
                sks.add("Blade Plunge")
            elif _clr_p == "rain_of_steel":
                sks.add("Rain of Steel")
            if rf.get("use_rain_of_steel", False):
                sks.add("Rain of Steel")
            if rf.get("use_blood_rage", False):
                sks.add("Blood Rage")
            if rf.get("use_slicing_winds", False):
                sks.add("Slicing Winds")
            if rf.get("use_echoing_strikes", False):
                sks.add("Echoing Strikes")
            if rf.get("use_shock_and_awe", False):
                sks.add("Shock and Awe")
            if rf.get("use_ancestral_cry", False):
                sks.add("Ancestral Cry")
            if rf.get("use_seething_metal", False):
                sks.add("Seething Metal")
            if rf.get("use_ws3_greentusk", False):
                sks.add("Engage")
            if rf.get("use_gladiators_prowess", False) and bool(gs_d.get("giants_blood", False)):
                sks.add("Gladiator's Prowess")
            return len(sks)

        _max_slots = GM.BASE_SKILL_GEM_SLOTS + (1 if str(gs_d.get("ring2_mode") or "") == "unset_ring" else 0)
        if clear_benchmark:
            # Clear-benchmark candidates prune boss-only skills (Infernal Cry, Sniper's Mark, Sand Scour)
            # BEFORE clear skills (Rending Dash, Eviscerate, Blood Rage) so 9-slot Clear references keep Rending Dash!
            _prune_seq: tuple[str, ...] = (
                "use_seething_metal",
                "use_slicing_winds",
                "use_echoing_strikes",
                "use_shock_and_awe",
                "use_ancestral_cry",
                "use_rain_of_steel",
                "use_bloodied_blade",
                "use_sandblast",
                "use_blade_conduit",
                "use_icry",
                "use_smark",
                "use_sand_scour",
                "use_blood_rage",
                "use_rending_dash",
            )
        else:
            _prune_seq = (
                (
                    "use_seething_metal",
                    "use_slicing_winds",
                    "use_echoing_strikes",
                    "use_shock_and_awe",
                    "use_ancestral_cry",
                    "use_rain_of_steel",
                    "use_bloodied_blade",
                    "use_sandblast",
                    "use_blade_conduit",
                    *(("use_rending_dash",) if rf.get("use_ws3_greentusk", False) else ()),
                    "use_sand_scour",
                    "use_blood_rage",
                )
                if _clr_p == "eviscerate"
                else (
                    "use_seething_metal",
                    "use_slicing_winds",
                    "use_echoing_strikes",
                    "use_shock_and_awe",
                    "use_ancestral_cry",
                    "use_rain_of_steel",
                    "use_blood_rage",
                    "use_bloodied_blade",
                    "use_sandblast",
                    "use_blade_conduit",
                    "use_sand_scour",
                )
            )
        # First drop non-explicitly-requested optional skills, then any remaining auxiliary skills if still > cap
        for _pass_idx in (0, 1):
            for _pf in _prune_seq:
                if _count_payload_slots() <= _max_slots:
                    break
                if _pass_idx == 0 and _pf in _explicit_keep:
                    continue
                if _pf == "use_rending_dash":
                    if rf.get("use_rending_dash", True):
                        rf["use_rending_dash"] = False
                elif bool(rf.get(_pf, False)):
                    rf[_pf] = False
                    if _pf == "use_bloodied_blade" and rf.get("map_stance_mode") == "blood":
                        rf["map_stance_mode"] = "sand" if rf.get("use_sand_scour", True) else "none"
                    elif _pf == "use_sand_scour" and rf.get("map_stance_mode") == "sand":
                        rf["map_stance_mode"] = "blood" if rf.get("use_bloodied_blade", True) else "none"
        p["map_stance_mode"] = str(rf.get("map_stance_mode", p.get("map_stance_mode", "none")))
    ma_d["rotation_flags"] = rf
    p["manual_actions"] = ma_d
    return p


# Pure-DPS Cyclone bars for the honest pure-Clear `DamageOptimumRef.opt_clear` sweep.
_PURE_CLEAR_CYC_BARS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("cc2_rf2_mom_b2_r3", ("Close Combat II", "Rageforged II", "Momentum", "Burgeon II", "Rage III")),
    ("cc2_rf2_hs_b2_r3", ("Close Combat II", "Rageforged II", "Heavy Swing", "Burgeon II", "Rage III")),
    ("cc2_rf2_heft_b2_r3", ("Close Combat II", "Rageforged II", "Heft", "Burgeon II", "Rage III")),
    ("cc2_rf2_ra2_b2_r3", ("Close Combat II", "Rageforged II", "Rapid Attacks II", "Burgeon II", "Rage III")),
    ("cc2_rf2_ea2_b2_r3", ("Close Combat II", "Rageforged II", "Elemental Armament II", "Burgeon II", "Rage III")),
    ("cc2_rf2_br2_b2_r3", ("Close Combat II", "Rageforged II", "Brutality II", "Burgeon II", "Rage III")),
    ("cc2_rf2_pb_b2_r3", ("Close Combat II", "Rageforged II", "Pure Brutality", "Burgeon II", "Rage III")),
    ("cc2_rf2_mom_hs_r3", ("Close Combat II", "Rageforged II", "Momentum", "Heavy Swing", "Rage III")),
    ("cc2_rf2_mom_br2_r3", ("Close Combat II", "Rageforged II", "Momentum", "Brutality II", "Rage III")),
    ("cc2_rf2_mom_b2_ra2", ("Close Combat II", "Rageforged II", "Momentum", "Burgeon II", "Rapid Attacks II")),
)
# Clear anoints always probed next to the anchor's own anoint (the full priced sweep runs in Pass-2 round 2).
# Deep Trance (40166): tree-1.0.0 anointable notable already used by the Chase Megalomaniac speed rolls.
_PURE_CLEAR_PROBE_ANOINTS: tuple[str, ...] = ("Deep Trance",)
# Single-slot Cyclone polish pool for the top Pass-2 fun/comfort candidates.
_CYC_POLISH_SUPPORTS: tuple[str, ...] = (
    "Close Combat II",
    "Rageforged II",
    "Momentum",
    "Burgeon II",
    "Rage III",
    "Brutality II",
    "Pure Brutality",
    "Rapid Attacks II",
    "Heft",
    "Heavy Swing",
    "Elemental Armament II",
    "Lightning Attunement",
    "Ancestral Call II",
    "Magnified Area II",
    "Mobility",
)
_CYC_POLISH_SEEDS = 6


def _cyc_bar_categories_ok(bar: Sequence[str]) -> bool:
    """True when no two supports in ``bar`` share a support category (the `assert_stage_legal` rule)."""
    from sebbuild_poe2.maa_sword import builder as B

    seen: set[str] = set()
    for sn in bar:
        inf = B.GEM_INFO.get(sn)
        if inf is None:
            return False
        for c in inf["cats"]:
            if c in seen:
                return False
            seen.add(c)
    return True


def _pure_clear_prism_sockets(a_row: Mapping[str, object]) -> list[str]:
    """Sockets that can hold a tier-max ``Prism of Belief (+N Cyclone)``: the existing Prism, else each rare jewel."""
    jewels = list(((a_row.get("jewel_summary") or {}).get("jewels")) or ())  # type: ignore[union-attr]
    prisms = [str(j["socket_nid"]) for j in jewels if j.get("family") == "prism_of_belief"]
    if prisms:
        return prisms[:1]
    return [str(j["socket_nid"]) for j in jewels if j.get("family") == "standard_rare"]


def _pure_clear_probe_variants(tier: str, a_row: Mapping[str, object]) -> list[tuple[str, dict[str, object]]]:
    """Pure-Clear `DamageOptimumRef` probe overrides: DPS Cyclone bar x anoint x Prism (+max Cyclone).

    Returns ``(label_suffix, kwargs)`` pairs for ``_make_fc_variant_payload``. Every bar is category-legal.
    """
    cur_anoint = str(a_row.get("anoint_name") or "")
    anoints: list[str | None] = [None] + [a for a in _PURE_CLEAR_PROBE_ANOINTS if a != cur_anoint]
    pr_lv = int(RP.PRISM_OF_BELIEF_MAX_LEVEL[tier])
    prism_opts: list[str | None] = [None]
    if str(a_row.get("clear_skill_mode") or "cyclone") == "cyclone" and pr_lv > 0:
        prism_opts += _pure_clear_prism_sockets(a_row)
    out: list[tuple[str, dict[str, object]]] = []
    for cb_lbl, cb_sups in _PURE_CLEAR_CYC_BARS:
        if not _cyc_bar_categories_ok(cb_sups):
            continue
        for an in anoints:
            for pr in prism_opts:
                lbl = cb_lbl + (f"|anoint={an}" if an else "") + (f"|prism_cyc@{pr}" if pr else "")
                out.append(
                    (
                        lbl,
                        {
                            "ss_override": {"Cyclone": list(cb_sups)},
                            "anoint_override": an,
                            "prism_cyclone": (pr, pr_lv) if pr else None,
                        },
                    )
                )
    return out


def _clear_probe_anoint_names(row: Mapping[str, object]) -> list[str]:
    """All verified-priced anointable notables not already allocated/granted (`passive_search.refine_anoints` pool)."""
    geom = je.get_default_geometry()
    taken = (
        set(row.get("alloc_nodes") or ())  # type: ignore[arg-type]
        | set(row.get("weapon_set_1_nodes") or ())  # type: ignore[arg-type]
        | set(row.get("disconnected_nodes") or ())  # type: ignore[arg-type]
    )
    excluded = {str(row.get("anoint_name") or "")}
    js = row.get("jewel_summary")
    if isinstance(js, Mapping):
        excluded |= {str(n) for n in js.get("megalomaniac_granted") or ()}
    names: list[str] = []
    for nid, node in sorted(geom.anointable_notables.items(), key=lambda kv: int(kv[0])):
        nm = str(node["name"]).strip()
        try:
            v4.resolve_anointable_notable_nid_safe(geom, nm)
        except (ValueError, KeyError):
            continue
        if nid in taken or nm in excluded or str(node["name"]) in excluded or nm in names:
            continue
        if _verified_anoint_price_div(nid)[0] is None:
            continue
        names.append(nm)
    return names


def _cyc_single_slot_polish(bar: Sequence[str]) -> list[tuple[str, list[str]]]:
    """Every category-legal single-slot Cyclone swap from `_CYC_POLISH_SUPPORTS` (e.g. Mobility -> Rageforged II)."""
    bar = list(bar)
    out: list[tuple[str, list[str]]] = []
    for i, old in enumerate(bar):
        for rep in _CYC_POLISH_SUPPORTS:
            if rep in bar:
                continue
            cand = [*bar[:i], rep, *bar[i + 1 :]]
            if _cyc_bar_categories_ok(cand):
                out.append((f"{old}->{rep}", cand))
    return out


# Offensive Emerald rare-jewel templates (`data/poe2db_1.0/mods_json/Emerald.json`: inc_attack 8-12 prefix,
# inc_as 2-4 suffix, inc_crit_dmg 12-18 suffix) rolled with `TOH.realistic_roll_value` like every other rare template.
_OFFENSIVE_EMERALD_TEMPLATES: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = (
    ("em_as_cd", (("inc_as", "suffix"), ("inc_crit_dmg", "suffix"))),
    ("em_atk_as_cd", (("inc_attack", "prefix"), ("inc_as", "suffix"), ("inc_crit_dmg", "suffix"))),
)
# Set I (WS1) clear ascent: Set I nodes never touch Set II Worldcutter bossing, so they are free clear DPS.
_WS1_ASCENT_MAX_ROUNDS = 6
_WS1_ASCENT_EXACT_PER_ROUND = 64
_WS1_ASCENT_MAX_HOPS = 3
_WS1_COMFORT_SEEDS = 4
_WS1_PROTECT_WEIGHT = 1e12


def _offensive_emerald_jewel(tier: str, socket_nid: str, specs: Sequence[tuple[str, str]]) -> dict[str, object]:
    """Serialized standard rare Emerald (same schema as `jewel_summary.jewels`) at realistic tier rolls."""
    pool = je.load_standard_rare_jewel_pool()
    mods: list[dict[str, object]] = []
    for sk, at in specs:
        sp = pool["Emerald"][je.canonical_rare_jewel_stat_key(sk)]
        val = float(TOH.realistic_roll_value(sp.min_val, sp.max_val, tier, step=1.0))
        mods.append(
            {
                "stat_key": sk,
                "value": val,
                "affix_type": at,
                "roll_quality": v4.compute_rare_mod_roll_quality("Emerald", sk, val),
            }
        )
    return {
        "family": "standard_rare",
        "socket_nid": str(socket_nid),
        "base_type": "Emerald",
        "mods": mods,
        "has_liquid_contempt_fracture": False,
        "corrupt_implicit": None,
    }


def _clear_gear_variants(tier: str, row: Mapping[str, object]) -> list[tuple[str, dict[str, object]]]:
    """Clear-DPS gear overrides: {own, Saqawal} rune x {own, no Shock and Awe} x {own, offensive Emerald} rares."""
    rare_socks = [
        str(j["socket_nid"])
        for j in (((row.get("jewel_summary") or {}).get("jewels")) or ())  # type: ignore[union-attr]
        if j.get("family") == "standard_rare"
    ]
    jewel_opts: list[tuple[str, dict[str, dict[str, object]] | None]] = [("", None)]
    if rare_socks:
        for em_lbl, em_specs in _OFFENSIVE_EMERALD_TEMPLATES:
            jewel_opts.append((em_lbl, {s: _offensive_emerald_jewel(tier, s, em_specs) for s in rare_socks}))
    cur_rune = str((row.get("gear_spec") or {}).get("weapon_runes") or "")  # type: ignore[union-attr]
    rune_opts: list[str | None] = [None] + (["saqawal_iron"] if cur_rune != "saqawal_iron" else [])
    rf = ((row.get("manual_actions") or {}).get("rotation_flags")) or {}  # type: ignore[union-attr]
    sa_opts: list[bool] = [False] + ([True] if rf.get("use_shock_and_awe") else [])
    out: list[tuple[str, dict[str, object]]] = []
    for rn in rune_opts:
        for sa_off in sa_opts:
            for jl, jo in jewel_opts:
                lbl = "|".join(x for x in (f"rune={rn}" if rn else "", "no_sa" if sa_off else "", jl) if x)
                kw: dict[str, object] = {"preserve_exact": True}
                if rn:
                    kw["gs_override"] = {"weapon_runes": rn}
                if sa_off:
                    kw["opt_override"] = {"use_shock_and_awe": False}
                if jo:
                    kw["jewel_override"] = jo
                out.append((lbl or "own", kw))
    return out


def _ws1_mapping_ehp_proxy(res: Mapping[str, object]) -> float:
    """Set I (WS1) PoB2 TotalEHP life-ratio proxy (`_eval_endgame_passive_candidate.mapping_ehp_est`)."""
    d = res.get("defenses") or {}
    c = res.get("clearing") or {}
    life = float(d.get("life") or 0.0)  # type: ignore[union-attr]
    return float(d.get("pob_total_ehp_est") or 0.0) * float(c.get("clear_life") or life) / max(1.0, life)  # type: ignore[union-attr]


# The life-ratio proxy ignores Set I armour/evasion/resistance nodes (e.g. Late dropping `46475` 12% increased Armour
# and Evasion cost ~240 live WS1 EHP at an unchanged proxy). Near the floor, re-simulate Set I as the active tree.
# On Late that mirrored estimate overestimated live PoB2 v0.26.0 WS1 TotalEHP by ~100 (12,318 vs 12,217 and
# 12,072 vs 11,975), so it keeps the same 200 EHP margin as `passive_search._mapping_ehp_qualified`.
_WS1_EHP_PROXY_SAFE_MARGIN = 1500.0
_WS1_EHP_MIRROR_MARGIN = 200.0


def _ws1_mirror_ehp_est(
    tier: str,
    payload: Mapping[str, object],
    res: Mapping[str, object] | None = None,
    *,
    travel_allocs: Mapping[str, str] | None = None,
) -> float | None:
    """PoB2 TotalEHP search estimate with Set I (shared + Set I nodes) as the active passive tree."""
    from sebbuild_poe2.maa_sword import builder as B

    src = res if (res is not None and res.get("alloc_nodes")) else payload
    ws2 = {str(n) for n in src["weapon_set_2_nodes"]}  # type: ignore[union-attr]
    ws1 = {str(n) for n in src["weapon_set_1_nodes"]}  # type: ignore[union-attr]
    shared = {str(n) for n in src["alloc_nodes"]} - ws2  # type: ignore[union-attr]
    base_tm = travel_allocs or (res.get("travel_allocs") if res is not None else None) or payload.get("travel_allocs")
    tm: dict[str, str] | None = None
    if isinstance(base_tm, Mapping) and base_tm:
        tm = {str(k): str(v) for k, v in base_tm.items()}
        for k, v in ((res.get("ws1_travel_allocs") if res is not None else None) or {}).items():  # type: ignore[union-attr]
            tm.setdefault(str(k), str(v))
        for n in ws1:
            if _is_attr_node(n, B.RAW_NODES):
                tm.setdefault(n, "str")  # engine default for Set I travel attributes
    mirrored = dict(
        payload,
        alloc_nodes=sorted(shared | ws1, key=int),
        weapon_set_2_nodes=sorted(ws1, key=int),
        weapon_set_1_nodes=sorted(ws2, key=int),
        travel_allocs=tm,
    )
    try:
        r = _replay_tier(tier, mirrored, impale_max_states=16, marginal_probe=True, ehp_only_probe=True)[0]
    except AssertionError:
        if tm is None:
            return None
        try:
            r = _replay_tier(
                tier, dict(mirrored, travel_allocs=None), impale_max_states=16, marginal_probe=True, ehp_only_probe=True
            )[0]
        except (AssertionError, ValueError, KeyError, RuntimeError):
            return None
    except (ValueError, KeyError, RuntimeError):
        return None
    return float(r["defenses"].get("pob_total_ehp_est", 0.0))


def _ws1_ehp_search_est(
    tier: str,
    payload: Mapping[str, object],
    res: Mapping[str, object],
    *,
    travel_allocs: Mapping[str, str] | None = None,
) -> tuple[float, float]:
    """Set I PoB2 TotalEHP search estimates ``(selection, reference)``.

    Far above the floor both are the life-ratio proxy. Near it the mirrored estimate is used: ``selection`` keeps the
    200 EHP margin (a shipped pick must pass live PoB2), ``reference`` drops it so `DamageOptimumRef` never excludes a
    build that could still be legal.
    """
    proxy = _ws1_mapping_ehp_proxy(res)
    floor = float(MAA_POB_EHP_FLOORS.get(tier, 0.0))
    if floor <= 0.0 or proxy >= floor + _WS1_EHP_PROXY_SAFE_MARGIN:
        return proxy, proxy
    mirror = _ws1_mirror_ehp_est(tier, payload, res, travel_allocs=travel_allocs)
    if mirror is None:
        return 0.0, 0.0
    return min(proxy, mirror - _WS1_EHP_MIRROR_MARGIN), mirror


def _worker_ws1_marginal_clear(args: tuple) -> tuple[str, float | None, bool]:
    """Picklable worker: raw clear DPS of a (possibly oversized/disconnected) Set I probe for marginal node values.

    Probes only rank exchanges (every accepted Set I tree is replayed exactly), so they skip the legality checks and
    cap the Set II impale state space (clear DPS does not depend on it).
    """
    key, tier, payload = args
    try:
        r = _replay_tier(tier, payload, impale_max_states=16, marginal_probe=True, ws1_clear_probe=True)[0]
    except (AssertionError, ValueError, KeyError, RuntimeError):
        return key, None, False
    attrs = r.get("attributes") or {}
    legal = bool(
        (r["offense"].get("sustain_detail") or {}).get("sustain_ok", False)
        and r["clearing"].get("clear_sustain_ok", False)
        and all(attrs.get(k, 0) >= attrs.get("req_" + k, 0) for k in ("str", "dex", "int"))
        and float(r["spirit"]["used"]) <= float(r["spirit"]["total"])
    )
    if legal and key[0] == "-":
        # Only removals can lower Set I defences (an added node never removes life/armour/evasion).
        # Match `res_by_label` (`ok_ref`) using the reference WS1 EHP estimate so a pure-clear seed between
        # `floor` and `floor + _WS1_EHP_MIRROR_MARGIN` never stalls at 0 ascent rounds.
        legal = meets_pob_ehp_threshold(tier, _ws1_ehp_search_est(tier, payload, r)[1])
    return key, float(r["clearing"]["clear_dps"]), legal


def _ws1_ascent_domain(row: Mapping[str, object], tg: v4.TreeGraph, *, max_hops: int) -> set[str]:
    """Allowed non-shared, non-Set-II nodes within ``max_hops`` of the Set I tree (same filter as passive_search)."""
    from sebbuild_poe2.maa_sword import builder as B
    from sebbuild_poe2.maa_sword import passive_search as PS

    ws2 = {str(n) for n in row["weapon_set_2_nodes"]}  # type: ignore[union-attr]
    shared = {str(n) for n in row["alloc_nodes"]} - ws2  # type: ignore[union-attr]
    ws1 = {str(n) for n in row["weapon_set_1_nodes"]}  # type: ignore[union-attr]
    root = B.DUELIST_ROOT
    occupied = shared | ws1 | ws2 | {str(n) for n in row.get("disconnected_nodes") or ()}  # type: ignore[union-attr]
    excluded = PS._excluded_notable_names(dict(row))
    dist = {u: 0 for u in shared | ws1 | {root}}
    frontier = sorted(dist, key=int)
    out: set[str] = set()
    for d_i in range(max_hops):
        nxt: list[str] = []
        for u in frontier:
            for nb in sorted(tg.adj.get(u, ()), key=int):
                if nb in dist or nb in occupied:
                    continue
                if not PS._allowed_target_node(
                    nb,
                    root,
                    tg.eff_nodes,
                    B.RAW_NODES,
                    forbidden=occupied,
                    allow_keystones=True,
                    allow_empty_sockets=False,
                    excluded_names=excluded,
                ):
                    continue
                dist[nb] = d_i + 1
                nxt.append(nb)
                out.add(nb)
        frontier = nxt
    return out


def _ws1_ascent_proposals(
    row: Mapping[str, object], tg: v4.TreeGraph, weights: Mapping[str, float], *, max_hops: int, limit: int
) -> list[tuple[float, frozenset[str]]]:
    """Legal same-size Set I exchanges (1-node, branch, DP, cluster) ranked by additive simulated clear marginals."""
    from sebbuild_poe2.maa_sword import builder as B
    from sebbuild_poe2.maa_sword import passive_search as PS

    ws2 = {str(n) for n in row["weapon_set_2_nodes"]}  # type: ignore[union-attr]
    shared = {str(n) for n in row["alloc_nodes"]} - ws2  # type: ignore[union-attr]
    ws1 = {str(n) for n in row["weapon_set_1_nodes"]}  # type: ignore[union-attr]
    cur_m = shared | ws1
    root = B.DUELIST_ROOT
    # Shared (protected) nodes and unprobed nodes carry zero marginal; every tree node needs a weight entry.
    w_full = {n: float(weights.get(n, 0.0)) for n in tg.eff_nodes}
    props, _cnt = PS._multi_node_proposals(
        cur_m,
        root,
        tg,
        B.RAW_NODES,
        protected=shared,
        forbidden=ws2,
        weights=w_full,
        max_hops=max_hops,
        excluded_names=PS._excluded_notable_names(dict(row)),
        cluster_max_size=10,
        cluster_limit=200,
        dp_slack=8,
        dp_limit=64,
        dp_frontier_cap=40,
    )
    gains: dict[frozenset[str], float] = {}
    for cand in props:
        w1 = frozenset(cand - shared)
        if w1 in gains or len(w1) != len(ws1) or (w1 & ws2):
            continue
        gain = sum(float(weights.get(n, 0.0)) for n in w1 - ws1) - sum(float(weights.get(n, 0.0)) for n in ws1 - w1)
        if gain > 0.0:
            gains[w1] = gain
    # Shared + Set II are untouched, so only the Set I half of `_is_valid_endgame_split` needs re-checking
    # (lazily, best-ranked first: the connectivity/attribute-hygiene audit dominates proposal cost).
    out: list[tuple[float, frozenset[str]]] = []
    for g, w1 in sorted(((g, w1) for w1, g in gains.items()), key=lambda x: (-x[0], sorted(x[1], key=int))):
        active = shared | w1
        if (
            verify_connected(active, root, tg.adj)
            and audit_attribute_node_hygiene(active, tg.adj, tg.eff_nodes, root=root).is_clean
        ):
            out.append((g, w1))
            if len(out) >= limit:
                break
    return out


def _ws1_clear_round(
    t: str,
    tg: v4.TreeGraph,
    pool: concurrent.futures.ProcessPoolExecutor,
    *,
    res_by_label: Mapping[str, tuple[dict, bool]],
    payload_of: Mapping[str, dict],
    tmpl_by_label: Mapping[str, dict],
    all_records_for_ref: Sequence[Mapping[str, object]],
    fc_candidates_nomargin: Sequence[tuple[dict, bool, str]],
    enqueue,
    run_new_tasks,
    n_tasks,
    make_variant,
) -> dict[str, object]:
    """Pass-2 round 3: Set I (WS1) clear ascent + offensive Emerald / Saqawal / Shock-and-Awe clear gear.

    1. Pure Clear: the best legal clear candidate gets every `_clear_gear_variants` override, then a deterministic
       Set I local ascent (shared + Set II fixed). Each round simulates every single-node Set I marginal, ranks legal
       same-size exchanges (1-node, branch, DP, cluster) by those marginals, and replays the top ones exactly.
       Every replayed candidate joins the `DamageOptimumRef` pool, so `opt_clear` includes the Set I optimum.
    2. Comfort: the ascent trajectory (AoE -> damage Set I trees) is transplanted, with the clear gear, onto the top
       fun-gate candidates that clear both boss floors, so selection can trade clear DPS against AoE comfort.
    """

    def _run(items: Sequence[tuple[str, dict, dict]]) -> list[str]:
        start = n_tasks()
        lbls = [enqueue(lb, pl, tr) for lb, pl, tr in items]
        if n_tasks() > start:
            run_new_tasks(start)
        return lbls

    def _ok_clear(lbl: str) -> float | None:
        got = res_by_label.get(lbl)
        if got is None or not got[1]:
            return None
        return float((got[0].get("clearing") or {}).get("clear_dps") or 0.0)

    def _best(lbls: Iterable[str]) -> tuple[float, str] | None:
        return max(((c, lb) for lb in lbls if (c := _ok_clear(lb)) is not None), default=None)

    ev: dict[str, object] = {"probes": 0, "exact": 0, "rounds": 0, "trajectory": []}
    seed = _best(res_by_label)
    if seed is None:
        return ev
    # Provisional (pre-ascent) comfort winner: always a comfort seed so the incumbent pick gets the clear upgrades.
    pre_ref, pre_meta = build_maa_damage_optimum_ref(t, all_records_for_ref, threshold_frac=fc.MIN_DAMAGE_FLOOR_FRAC)
    try:
        pre_winner: str | None = str(
            select_maa_fun_comfort_winner(t, list(fc_candidates_nomargin), pre_ref, pre_meta)[2]["winner_label"]
        )
    except RuntimeError:
        pre_winner = None
    seed_lbl = seed[1]
    seed_p = payload_of[seed_lbl]
    gear_lbls = _run(
        [
            (f"{seed_lbl}|clr_gear={g_lbl}", make_variant(seed_p, **g_kw), tmpl_by_label[seed_lbl])
            for g_lbl, g_kw in _clear_gear_variants(t, seed_p)
        ]
    )
    best = _best([seed_lbl, *gear_lbls])
    assert best is not None
    asc_clear, asc_lbl = best
    asc_p = payload_of[asc_lbl]
    ev.update(seed_label=seed_lbl, seed_clear=seed[0], gear_label=asc_lbl, gear_clear=asc_clear)
    traj: list[tuple[frozenset[str], float, str]] = [(frozenset(asc_p["weapon_set_1_nodes"]), asc_clear, asc_lbl)]
    # Each round re-simulates every single-node clear marginal against the current tree (removal loss for Set I
    # nodes, addition gain for the frontier) so the additive exchange ranking never goes stale.
    t_probe = t_exact = 0.0
    for rnd in range(_WS1_ASCENT_MAX_ROUNDS):
        cur = {str(n) for n in asc_p["weapon_set_1_nodes"]}
        dom = _ws1_ascent_domain(asc_p, tg, max_hops=_WS1_ASCENT_MAX_HOPS)
        probe_base = dict(asc_p)
        if not probe_base.get("travel_allocs"):
            probe_base["travel_allocs"] = res_by_label[asc_lbl][0].get("travel_allocs")
        probes = [
            (f"-{n}", t, dict(probe_base, weapon_set_1_nodes=sorted(cur - {n}, key=int))) for n in sorted(cur, key=int)
        ]
        # Frontier nodes without any parsed clear/offence stat (pure bridges, defences) keep zero marginal unprobed.
        probes += [
            (f"+{n}", t, dict(probe_base, weapon_set_1_nodes=sorted(cur | {n}, key=int)))
            for n in sorted(dom, key=int)
            if _is_attr_node(n, v4.RAW_NODES) or _score_maa_passive_node_breakdown(n).clear_score > 0.0
        ]
        t_p0 = time.time()
        weights: dict[str, float] = {}
        for key, clr, legal in pool.map(_worker_ws1_marginal_clear, probes, chunksize=4):
            if key[0] == "-":
                # A node whose lone removal breaks sustain/attributes/Set I EHP is protected (never cut).
                weights[key[1:]] = (asc_clear - clr) if (clr is not None and legal) else _WS1_PROTECT_WEIGHT
            else:
                weights[key[1:]] = (clr - asc_clear) if (clr is not None and legal) else 0.0
        t_probe += time.time() - t_p0
        ev["probes"] = int(ev["probes"]) + len(probes)  # type: ignore[arg-type]
        props = _ws1_ascent_proposals(
            asc_p, tg, weights, max_hops=_WS1_ASCENT_MAX_HOPS, limit=_WS1_ASCENT_EXACT_PER_ROUND
        )
        if not props:
            break
        t_e0 = time.time()
        lbls = _run(
            [
                (
                    f"{traj[0][2]}|ws1_asc{rnd}#{i}",
                    dict(asc_p, weapon_set_1_nodes=sorted(w1, key=int)),
                    tmpl_by_label[asc_lbl],
                )
                for i, (_g, w1) in enumerate(props)
            ]
        )
        t_exact += time.time() - t_e0
        ev["exact"] = int(ev["exact"]) + len(props)  # type: ignore[arg-type]
        ev["rounds"] = rnd + 1
        best = _best(lbls)
        if best is None or best[0] <= asc_clear * (1.0 + 1e-6):
            break
        asc_clear, asc_lbl = best
        asc_p = payload_of[asc_lbl]
        traj.append((frozenset(asc_p["weapon_set_1_nodes"]), asc_clear, asc_lbl))
    print(
        f"  [{t.upper():5s}] WS1 clear ascent {ev['gear_clear']:,.0f} -> {asc_clear:,.0f} in {ev['rounds']} rounds "
        f"(probes={ev['probes']} {t_probe:.1f}s, exact={ev['exact']} {t_exact:.1f}s)",
        flush=True,
    )
    ev["trajectory"] = [
        {
            "label": lb,
            "clear_dps": round(c, 1),
            "removed": sorted(traj[0][0] - w1, key=int),
            "added": sorted(w1 - traj[0][0], key=int),
        }
        for w1, c, lb in traj
    ]

    # Comfort: transplant the Set I trajectory + clear gear onto the top boss-floor fun-gate candidates.
    prov_ref, prov_meta = build_maa_damage_optimum_ref(t, all_records_for_ref, threshold_frac=fc.MIN_DAMAGE_FLOOR_FRAC)
    thr = float(prov_ref.threshold_frac)
    seeds: list[tuple[float, str]] = []
    for r_c, ok_c, lbl_c in fc_candidates_nomargin:
        if not ok_c:
            continue
        off_c = r_c.get("offense") or {}
        if float(off_c["std"]["eff_dps_32m"]) < thr * float(prov_meta["opt_boss_std"]):
            continue
        if float(off_c["exp"]["eff_dps_32m"]) < thr * float(prov_meta["opt_boss_exp"]):
            continue
        bd_c = fc.compute_fun_comfort_score(extract_maa_fun_comfort_metrics(r_c, t), prov_ref)
        if bd_c["passes_fun_gate"] >= 0.5:
            seeds.append((float(bd_c["total"] - bd_c["dps_tiebreak"]), lbl_c))
    seeds.sort(key=lambda x: (-x[0], x[1]))
    if pre_winner is not None:
        seeds.insert(0, (math.inf, pre_winner))
    from sebbuild_poe2.maa_sword import builder as B
    from sebbuild_poe2.maa_sword import passive_search as PS

    items: list[tuple[str, dict, dict]] = []
    used_seeds: list[str] = []
    seen_families: set[str] = set()
    for _sc, lbl_c in seeds:
        if len(used_seeds) >= _WS1_COMFORT_SEEDS:
            break
        # One seed per family: single-slot Cyclone polishes of one candidate share everything else.
        family = re.sub(r"\|cyc_polish=[^|]*", "", lbl_c)
        if family in seen_families:
            continue
        seen_families.add(family)
        s_p = payload_of[lbl_c]
        ws2 = {str(n) for n in s_p["weapon_set_2_nodes"]}
        shared = {str(n) for n in s_p["alloc_nodes"]} - ws2
        own_ws1 = frozenset(str(n) for n in s_p["weapon_set_1_nodes"])
        tr_sets = [
            (i, w1)
            for i, (w1, _c, _lb) in enumerate(traj)
            if w1 != own_ws1
            and PS._is_valid_endgame_split(
                shared,
                set(w1),
                ws2,
                B.DUELIST_ROOT,
                tg.adj,
                tg.eff_nodes,
                has_blood_magic=((s_p.get("gear_spec") or {}).get("sustain_mode") != "mana"),
            )
        ]
        gear = [(g_lbl, g_kw) for g_lbl, g_kw in _clear_gear_variants(t, s_p) if "no_sa" not in g_lbl]
        if not tr_sets and len(gear) <= 1:
            continue
        used_seeds.append(lbl_c)
        for g_lbl, g_kw in gear:
            g_p = make_variant(s_p, **g_kw)
            if g_lbl != "own":
                items.append((f"{lbl_c}|clr_gear={g_lbl}", g_p, tmpl_by_label[lbl_c]))
            for i, w1 in tr_sets:
                items.append(
                    (
                        f"{lbl_c}|clr_gear={g_lbl}|ws1_traj{i}",
                        dict(g_p, weapon_set_1_nodes=sorted(w1, key=int)),
                        tmpl_by_label[lbl_c],
                    )
                )
    _run(items)
    # If the pure-clear ascent had a different shared tree (or 0 rounds on an already-ascended seed),
    # directly ascend Set I on the top boss-floor fun-gate seed so comfort picks always get a locally optimal WS1 tree!
    if seeds:
        _top_c_lbl = max((lb for _, lb in seeds), key=lambda lb: _ok_clear(lb) or 0.0)
        _top_c_clr = _ok_clear(_top_c_lbl) or 0.0
        _any_comfort_clears = any((_ok_clear(lb) or 0.0) >= thr * asc_clear for lb, _, _ in items) or (
            _top_c_clr >= thr * asc_clear
        )
        if not _any_comfort_clears:
            _c_asc_lbl = _top_c_lbl
            _c_asc_clr = _top_c_clr
            _c_asc_p = payload_of[_c_asc_lbl]
            for _crnd in range(_WS1_ASCENT_MAX_ROUNDS):
                _ccur = {str(n) for n in _c_asc_p["weapon_set_1_nodes"]}
                _cdom = _ws1_ascent_domain(_c_asc_p, tg, max_hops=_WS1_ASCENT_MAX_HOPS)
                _cpb = dict(_c_asc_p)
                if not _cpb.get("travel_allocs"):
                    _cpb["travel_allocs"] = res_by_label[_c_asc_lbl][0].get("travel_allocs")
                _cprobes = [
                    (f"-{n}", t, dict(_cpb, weapon_set_1_nodes=sorted(_ccur - {n}, key=int)))
                    for n in sorted(_ccur, key=int)
                ] + [
                    (f"+{n}", t, dict(_cpb, weapon_set_1_nodes=sorted(_ccur | {n}, key=int)))
                    for n in sorted(_cdom, key=int)
                    if _is_attr_node(n, v4.RAW_NODES) or _score_maa_passive_node_breakdown(n).clear_score > 0.0
                ]
                _cw: dict[str, float] = {}
                for _ck, _ccl, _clg in pool.map(_worker_ws1_marginal_clear, _cprobes, chunksize=4):
                    if _ck[0] == "-":
                        _cw[_ck[1:]] = (_c_asc_clr - _ccl) if (_ccl is not None and _clg) else _WS1_PROTECT_WEIGHT
                    else:
                        _cw[_ck[1:]] = (_ccl - _c_asc_clr) if (_ccl is not None and _clg) else 0.0
                _cprops = _ws1_ascent_proposals(
                    _c_asc_p, tg, _cw, max_hops=_WS1_ASCENT_MAX_HOPS, limit=_WS1_ASCENT_EXACT_PER_ROUND
                )
                if not _cprops:
                    break
                _clbls = _run(
                    [
                        (
                            f"{_top_c_lbl}|cws1_asc{_crnd}#{i}",
                            dict(_c_asc_p, weapon_set_1_nodes=sorted(w1, key=int)),
                            tmpl_by_label[_c_asc_lbl],
                        )
                        for i, (_g, w1) in enumerate(_cprops)
                    ]
                )
                _cbest = _best(_clbls)
                if _cbest is None or _cbest[0] <= _c_asc_clr * (1.0 + 1e-6):
                    break
                _c_asc_clr, _c_asc_lbl = _cbest
                _c_asc_p = payload_of[_c_asc_lbl]
            print(
                f"  [{t.upper():5s}] Comfort WS1 clear ascent {_top_c_clr:,.0f} -> {_c_asc_clr:,.0f}",
                flush=True,
            )
    ev["comfort_seeds"] = used_seeds
    ev["comfort_trials"] = len(items)
    return ev


def _expand_and_select_late_chase_fun_comfort(
    tier: str,
    seed_main: dict,
    tg: v4.TreeGraph,
    pool: concurrent.futures.ProcessPoolExecutor,
    *,
    incumbent_baseline: dict | None = None,
    incumbent_raw: dict | None = None,
) -> dict:
    """Two-phase Late/Chase selection using ``core.fun_comfort`` over a fair, open-ascendancy candidate pool."""
    t0 = time.time()
    t = tier.strip().lower()
    alt_seed = seed_main.pop("_phase3_alt_finalist", None)
    p3_pool_raw = seed_main.pop("_phase3_pool", None) or []
    pass1_ref_rows = list(seed_main.pop("_pass1_ref_rows", None) or [])
    upstream_arch_cov = seed_main.pop("_upstream_archetype_coverage", None)

    # Refine primary anchor (and alt ring2 anchor if distinct) to populate full search_evidence & best WS1 AoE/rotations.
    ref_main = refine_tier_simple_playstyle_and_aoe(t, seed_main, tg, pool, incumbent_baseline=incumbent_baseline)
    anchors: list[tuple[str, dict, dict]] = []
    if isinstance(incumbent_raw, dict) and incumbent_raw.get("alloc_nodes"):
        # Always include the replay-verified committed incumbent as a first-class refined anchor so both
        # its exact build (in `DamageOptimumRef` + candidate pool) and its full comfort/fun mutations
        # (Blink, HoT, Defiance Banner, Mageblood, optional skills, rotations) compete on equal footing!
        inc_tmpl = copy.deepcopy(ref_main)
        inc_se = dict(inc_tmpl.get("search_evidence") or {})
        for _sek, _sev in (incumbent_raw.get("search_evidence") or {}).items():
            if _sek in (
                "recursive_tree_search",
                "settled_jewel_search",
                "utility_link_trials",
                "exported_utility_links",
                "whole_build_cost_ledger",
                "special_variants",
            ):
                inc_se[_sek] = copy.deepcopy(_sev)
        inc_tmpl["search_evidence"] = inc_se
        inc_anchor_row = copy.deepcopy(incumbent_raw)
        # Never let a stale pre-fix bricked optional skill (e.g. Ancestral Cry without Fire Leech)
        # poison every Pass-2 mutation spawned from the incumbent anchor!
        _inc_rf = (inc_anchor_row.get("manual_actions") or {}).get("rotation_flags")
        for _opt_k in ("use_ancestral_cry", "use_shock_and_awe", "use_seething_metal", "use_slicing_winds"):
            if inc_anchor_row.get(_opt_k) or (isinstance(_inc_rf, dict) and _inc_rf.get(_opt_k)):
                inc_anchor_row[_opt_k] = False
                if isinstance(_inc_rf, dict):
                    _inc_rf[_opt_k] = False
        if "seething" in str(inc_anchor_row.get("spirit_preset") or "").lower():
            inc_anchor_row["spirit_preset"] = "hob_wb_vit2" if t == "late" else "hob_berserk_vit2"
            inc_anchor_row["active_spirit_gems"] = [
                g for g in (inc_anchor_row.get("active_spirit_gems") or ()) if g != "Seething Metal"
            ]
        _inc_ss = (inc_anchor_row.get("searched_supports") or {}).get("Sand Scour")
        if (
            isinstance(_inc_ss, list)
            and "Open Wound" in _inc_ss
            and float(inc_anchor_row.get("bleed_chance_pct", 0.0)) <= 0.0
        ):
            _clean_ss = [s for s in _inc_ss if s != "Open Wound"]
            for _rep_s in ("Perpetual Charge", "Efficiency II", "Brutality II", "Heft"):
                if len(_clean_ss) < len(_inc_ss) and _rep_s not in _clean_ss:
                    _clean_ss.append(_rep_s)
            inc_anchor_row["searched_supports"]["Sand Scour"] = _clean_ss
        # Never carry stale dead `armour_body_armour` Heart of the Well prefixes onto 0-Armour Cloak of Flame!
        if str((inc_anchor_row.get("gear_spec") or {}).get("body_mode") or "") == "cloak_of_flame":
            _inc_jwls_l = (inc_anchor_row.get("jewel_summary") or {}).get("jewels")
            if isinstance(_inc_jwls_l, list):
                _sp_asp = je.HEART_OF_THE_WELL_PREFIXES["attack_speed_presence"]
                _asp_val = TOH.realistic_roll_value(_sp_asp.min_val, _sp_asp.max_val, t, step=1.0)
                _sp_ef = je.HEART_OF_THE_WELL_PREFIXES["extra_fire"]
                _ef_val = TOH.realistic_roll_value(_sp_ef.min_val, _sp_ef.max_val, t, step=1.0)
                for _jw_inc in _inc_jwls_l:
                    if isinstance(_jw_inc, dict) and _jw_inc.get("family") == "heart_of_the_well":
                        _p_list = _jw_inc.get("prefixes") or []
                        _p_keys = {p.get("mod_key") for p in _p_list if isinstance(p, dict)}
                        for _p_it in _p_list:
                            if isinstance(_p_it, dict) and _p_it.get("mod_key") == "armour_body_armour":
                                if "attack_speed_presence" not in _p_keys:
                                    _p_it["mod_key"] = "attack_speed_presence"
                                    _p_it["value"] = _asp_val
                                    _p_keys.add("attack_speed_presence")
                                else:
                                    _p_it["mod_key"] = "extra_fire"
                                    _p_it["value"] = _ef_val
                                    _p_keys.add("extra_fire")
        # Migrate obsolete wasted `Charge Profusion I` on `Engage` (already grants 3 charges at cap!) -> `Rapid Attacks II`.
        _inc_ss = dict(inc_anchor_row.get("searched_supports") or {})
        if (
            bool((inc_anchor_row.get("gear_spec") or {}).get("use_ws3_greentusk"))
            or bool(((inc_anchor_row.get("manual_actions") or {}).get("rotation_flags") or {}).get("use_ws3_greentusk"))
        ) and "Charge Profusion I" in (_inc_ss.get("Engage") or ()):
            _inc_ss["Engage"] = ["Rapid Attacks II" if s == "Charge Profusion I" else s for s in _inc_ss["Engage"]]
            inc_anchor_row["searched_supports"] = _inc_ss
            inc_anchor_row.pop("travel_allocs", None)
        anchors.append((f"refined_incumbent:{inc_anchor_row.get('arch_id', '')}", inc_anchor_row, inc_tmpl))
    anchors.append((f"refined_main:{ref_main.get('arch_id', '')}", ref_main, ref_main))
    seen_anchor_ids = {str(ref_main.get("arch_id") or "")}

    if isinstance(alt_seed, dict) and str(alt_seed.get("arch_id") or "") not in seen_anchor_ids:
        try:
            ref_alt = refine_tier_simple_playstyle_and_aoe(t, alt_seed, tg, pool, incumbent_baseline=incumbent_baseline)
            anchors.append((f"refined_alt:{ref_alt.get('arch_id', '')}", ref_alt, ref_alt))
            seen_anchor_ids.add(str(ref_alt.get("arch_id") or ""))
        except (ValueError, RuntimeError, AssertionError) as exc_alt:
            print(
                f"  [{t.upper():5s}] Alt Phase 3 finalist ({alt_seed.get('arch_id')}) refinement skipped: {exc_alt}",
                flush=True,
            )

    # Also keep best distinct Phase 3 anchors per open-ascendancy bucket (MAA, Knight, Knight Honourbound, GB, Blink).
    for row_p3 in p3_pool_raw:
        if not isinstance(row_p3, dict):
            continue
        aid = str(row_p3.get("arch_id") or "")
        if aid in seen_anchor_ids:
            continue
        bkt = _maa_archetype_bucket(row_p3)
        is_blink_or_flashy = bool(
            "blink" in str(row_p3.get("spirit_preset") or "")
            or ((row_p3.get("manual_actions") or {}).get("rotation_flags") or {}).get("use_blink")
            or bool(row_p3.get("optional_skills"))
        )
        if bkt != _maa_archetype_bucket(ref_main) or is_blink_or_flashy or len(anchors) < 5:
            anchors.append((f"p3:{aid}", row_p3, ref_main))
            seen_anchor_ids.add(aid)

    # Build bounded, fair expansion payloads (Pass 1 pure-Boss/Clear checks + Pass 2 comfort/fun variations).
    _sp_pool_base = (
        "hob_berserk_vit2",
        "hob_berserk_prec1",
        "hot_berserk_vit2",
        "hoi_wb_berserk_prec1",
        "dfb_wb_berserk",
        "dfb_berserk",
        "blink_berserk",
        "blink_wb",
        "blink_hob",
        "blink_hot",
        "hob_wb_berserk_vit2",
        "hob_wb_berserk_prec1",
        "hob_attr_berserk_vit2",
        "hob_attr_berserk_prec1",
        "seething_hob_berserk_vit2",
        "seething_hob_berserk",
        "hob_attr_vit2",
        "hob_wb_vit2",
        "hob_wb_attr_vit2",
        "hob_vit2",
        "wb_berserk_vit2",
        "berserk_vit2",
    )
    _rot_variants: tuple[tuple[str, dict[str, object]], ...] = (
        (
            "1btn_icry_sb",
            {
                "use_bloodied_blade": False,
                "use_sand_scour": False,
                "use_smark": False,
                "use_sandblast": True,
                "use_icry": True,
                "use_blade_conduit": False,
                "map_stance_mode": "none",
                "map_charge_route": "none",
            },
        ),
        (
            "1btn_clr_dual_boss",
            {
                "use_bloodied_blade": True,
                "use_sand_scour": True,
                "use_smark": True,
                "use_sandblast": True,
                "use_icry": True,
                "use_blade_conduit": False,
                "map_stance_mode": "none",
                "map_charge_route": "none",
            },
        ),
        (
            "1btn_clr_smark_ss",
            {
                "use_bloodied_blade": False,
                "use_sand_scour": True,
                "use_smark": True,
                "use_sandblast": True,
                "use_icry": True,
                "use_blade_conduit": False,
                "map_stance_mode": "none",
                "map_charge_route": "none",
            },
        ),
        (
            "1btn_clr_bb_ss_nosb",
            {
                "use_bloodied_blade": True,
                "use_sand_scour": True,
                "use_smark": True,
                "use_sandblast": False,
                "use_icry": True,
                "use_blade_conduit": False,
                "map_stance_mode": "none",
                "map_charge_route": "none",
            },
        ),
        (
            "blood_stance_nosb",
            {
                "use_bloodied_blade": True,
                "use_sand_scour": True,
                "use_smark": True,
                "use_sandblast": False,
                "use_icry": True,
                "use_blade_conduit": False,
                "map_stance_mode": "blood",
                "map_charge_route": "smark_rd",
            },
        ),
        (
            "blood_stance_smark_rd",
            {
                "use_bloodied_blade": True,
                "use_sand_scour": True,
                "use_smark": True,
                "use_sandblast": True,
                "use_icry": True,
                "use_blade_conduit": False,
                "map_stance_mode": "blood",
                "map_charge_route": "smark_rd",
            },
        ),
        (
            "blood_stance_lite",
            {
                "use_bloodied_blade": True,
                "use_sand_scour": False,
                "use_smark": True,
                "use_sandblast": False,
                "use_icry": True,
                "use_blade_conduit": False,
                "map_stance_mode": "blood",
                "map_charge_route": "smark_rd",
            },
        ),
        (
            "sand_stance_smark_rd",
            {
                "use_bloodied_blade": False,
                "use_sand_scour": True,
                "use_smark": True,
                "use_sandblast": True,
                "use_icry": True,
                "use_blade_conduit": False,
                "map_stance_mode": "sand",
                "map_charge_route": "smark_rd",
            },
        ),
    )
    _opt_skill_combos: tuple[tuple[str, dict[str, bool]], ...] = (
        (
            "base",
            {
                "use_echoing_strikes": False,
                "use_shock_and_awe": False,
                "use_slicing_winds": False,
                "use_ancestral_cry": False,
            },
        ),
        (
            "sa",
            {
                "use_echoing_strikes": False,
                "use_shock_and_awe": True,
                "use_slicing_winds": False,
                "use_ancestral_cry": False,
            },
        ),
        (
            "sw",
            {
                "use_echoing_strikes": False,
                "use_shock_and_awe": False,
                "use_slicing_winds": True,
                "use_ancestral_cry": False,
            },
        ),
        (
            "es",
            {
                "use_echoing_strikes": True,
                "use_shock_and_awe": False,
                "use_slicing_winds": False,
                "use_ancestral_cry": False,
            },
        ),
        (
            "sa_sw",
            {
                "use_echoing_strikes": False,
                "use_shock_and_awe": True,
                "use_slicing_winds": True,
                "use_ancestral_cry": False,
            },
        ),
        (
            "es_sa",
            {
                "use_echoing_strikes": True,
                "use_shock_and_awe": True,
                "use_slicing_winds": False,
                "use_ancestral_cry": False,
            },
        ),
    )

    def _make_variant_payload(*args: object, **kwargs: object) -> dict:
        kwargs.setdefault("fit_skill_slots", True)
        return _make_fc_variant_payload(*args, **kwargs)  # type: ignore[arg-type]

    def _payload_sig(p: dict) -> str:
        rf = (p.get("manual_actions") or {}).get("rotation_flags") or {}
        gs_d = p.get("gear_spec") or {}
        ss_d = p.get("searched_supports") or {}
        return json.dumps(
            {
                "arch": p.get("arch_id"),
                "asc": p.get("asc_preset"),
                "sp": p.get("spirit_preset"),
                "h": list(p.get("heralds") or ()),
                "anoint": p.get("anoint_name"),
                "prism": [
                    [jd.get("socket_nid"), jd.get("skill_name"), jd.get("level_bonus")]
                    for jd in ((p.get("jewel_summary") or {}).get("jewels") or ())
                    if jd.get("family") == "prism_of_belief"
                ],
                "rare_jw": [
                    [
                        jd.get("socket_nid"),
                        jd.get("base_type"),
                        [[m.get("stat_key"), m.get("value")] for m in jd["mods"]],
                    ]
                    for jd in ((p.get("jewel_summary") or {}).get("jewels") or ())
                    if jd.get("family") == "standard_rare"
                ],
                "alloc": list(p.get("alloc_nodes") or ()),
                "ws1": list(p.get("weapon_set_1_nodes") or ()),
                "ws2": list(p.get("weapon_set_2_nodes") or ()),
                "sm": list(p.get("smark_supports") or ()),
                "clr_mode": p.get("clear_skill_mode", "cyclone"),
                "wb": p.get("warband_choice", "none"),
                "cb": bool(gs_d.get("use_cradle_of_blood", False)),
                "ws3gt": bool(gs_d.get("use_ws3_greentusk", False)),
                "ws3_wb": gs_d.get("ws3_warband_sword_base", ""),
                "ws1_sw": gs_d.get("ws1_sword_base", ""),
                "amu": gs_d.get("amulet_mode"),
                "body": gs_d.get("body_mode"),
                "belt": gs_d.get("belt_mode"),
                "glv": gs_d.get("gloves_mode"),
                "glv_r": gs_d.get("gloves_rune"),
                "boots": gs_d.get("boots_mode"),
                "boots_r": gs_d.get("boots_rune"),
                "helm": gs_d.get("helm_mode"),
                "helm_r": gs_d.get("helm_rune"),
                "r2": gs_d.get("ring2_mode"),
                "sw": gs_d.get("sword_base"),
                "wrunes": gs_d.get("weapon_runes"),
                "bl_s": list(ss_d.get("Blink") or ()),
                "cyc_s": list(ss_d.get("Cyclone") or ()),
                "ev_s": list(ss_d.get("Eviscerate") or ()),
                "is_s": list(ss_d.get("Infernal Step") or ()),
                "wc_s": list(ss_d.get("Worldcutter") or ()),
                "sb_s": list(ss_d.get("Sandblast") or ()),
                "ch_s": list(ss_d.get("Liberator's Chariot") or ()),
                "sm_s": list(ss_d.get("Seething Metal") or ()),
                "fa_s": list(ss_d.get("Fangs of Agnar") or ()),
                "rf": {k: rf.get(k) for k in sorted(rf)},
            },
            sort_keys=True,
        )

    tasks: list[tuple[int, str, dict]] = []
    task_meta: list[tuple[str, dict, str]] = []  # (label, template_refined_row, bucket)
    label_by_sig: dict[str, str] = {}
    payload_of: dict[str, dict] = {}

    def _enqueue(lbl: str, payload: dict, tmpl_row: dict) -> str:
        """Queue a unique payload; return the label it is evaluated under (an earlier duplicate's label if seen)."""
        sig = _payload_sig(payload)
        if sig in label_by_sig:
            return label_by_sig[sig]
        label_by_sig[sig] = lbl
        payload_of[lbl] = payload
        idx = len(tasks)
        tasks.append((idx, t, payload))
        task_meta.append((lbl, tmpl_row, _maa_archetype_bucket(payload)))
        return lbl

    for a_idx, (a_lbl, a_row, tmpl_row) in enumerate(anchors):
        cur_sp = str(a_row.get("spirit_preset") or "hob_berserk_vit2")
        _enqueue(f"{a_lbl}|orig", _make_variant_payload(a_row, preserve_exact=True), tmpl_row)

        # Spirit / Herald / Blink sweep on every anchor — replan travel attributes equally whenever
        # the Spirit preset changes (e.g. HoT 157 Dex, Defiance Banner, Blink 48 Int, Precision/Clarity).
        is_refined = a_lbl.startswith("refined_")
        sp_set = list(dict.fromkeys([cur_sp] + list(_sp_pool_base if is_refined else _sp_pool_base[:11])))
        for sp_k in sp_set:
            _enqueue(
                f"{a_lbl}|sp={sp_k}",
                _make_variant_payload(a_row, sp_pre=sp_k, drop_travel=True),
                tmpl_row,
            )
        if is_refined and str((a_row.get("gear_spec") or {}).get("weapon_runes") or "") != "iron_iron":
            _enqueue(
                f"{a_lbl}|sp=wb_berserk_vit2|rune=iron_iron",
                _make_variant_payload(
                    a_row,
                    sp_pre="wb_berserk_vit2",
                    gs_override={"weapon_runes": "iron_iron"},
                    drop_travel=True,
                ),
                tmpl_row,
            )

        # Rotation sweep (1-btn clear vs dual-stance boss vs blood/sand stance) on top anchors (and pure-Boss/Clear checks!).
        for r_lbl, r_kw in _rot_variants:
            _enqueue(f"{a_lbl}|rot={r_lbl}", _make_variant_payload(a_row, rot_override=r_kw), tmpl_row)
            if is_refined:
                # Pair best rotations with Blink & HoT & Defiance Banner on refined anchors.
                for sp_k in (
                    "blink_berserk",
                    "blink_wb",
                    "blink_hob",
                    "blink_hot",
                    "hot_berserk_vit2",
                    "dfb_wb_berserk",
                ):
                    _enqueue(
                        f"{a_lbl}|rot={r_lbl}|sp={sp_k}",
                        _make_variant_payload(a_row, sp_pre=sp_k, rot_override=r_kw, drop_travel=True),
                        tmpl_row,
                    )

        # Optional flashy skills sweep (on base + blink + hot + blood_stance + 1btn_clr_dual_boss).
        for o_lbl, o_kw in _opt_skill_combos[1:]:
            _enqueue(f"{a_lbl}|opt={o_lbl}", _make_variant_payload(a_row, opt_override=o_kw), tmpl_row)
            if a_idx < 3:
                _enqueue(
                    f"{a_lbl}|rot=1btn_clr_dual_boss|opt={o_lbl}",
                    _make_variant_payload(a_row, rot_override=_rot_variants[1][1], opt_override=o_kw),
                    tmpl_row,
                )
                _enqueue(
                    f"{a_lbl}|rot=blood_stance|opt={o_lbl}",
                    _make_variant_payload(a_row, rot_override=_rot_variants[3][1], opt_override=o_kw),
                    tmpl_row,
                )
                _enqueue(
                    f"{a_lbl}|sp=blink_berserk|opt={o_lbl}",
                    _make_variant_payload(a_row, sp_pre="blink_berserk", opt_override=o_kw, drop_travel=True),
                    tmpl_row,
                )

        # Targeted spirit-amulet (+All Attr!) + Blink + Herald + Uhtred's Constellation + Life/STR micro-repair on refined anchors!
        if is_refined:
            _body_rune_fix = "Greater Body Rune" if t == "late" else "Perfect Body Rune"
            for _amu_sp in ("rare_melee_spirit", "rare_melee_spirit_attr"):
                for sp_hi in (
                    "blink_hob_berserk",
                    "blink_hob_berserk_vit2",
                    "blink_hot_berserk",
                    "blink_hot_berserk_vit2",
                    "blink_hob_wb",
                    "blink_hot_wb",
                ):
                    for r_lbl, r_kw in (("orig", None), _rot_variants[1], _rot_variants[3]):
                        for _bl_lbl, _bl_sups in (
                            ("fast1c", ["Cooldown Recovery II"]),
                            ("uhtred3c", ["Uhtred's Constellation", "Cooldown Recovery II"]),
                        ):
                            _enqueue(
                                f"{a_lbl}|amu={_amu_sp}|sp={sp_hi}|rot={r_lbl}|bl={_bl_lbl}",
                                _make_variant_payload(
                                    a_row,
                                    sp_pre=sp_hi,
                                    rot_override=r_kw,
                                    gs_override={"amulet_mode": _amu_sp},
                                    ss_override={"Blink": _bl_sups},
                                    drop_travel=True,
                                ),
                                tmpl_row,
                            )
            # Blink + Life/STR micro-repair: test BOTH fast 1-charge Blink (2.733s CD) and 3-charge Uhtred Blink (5.467s CD)!
            for _bl_sp_k in ("blink_berserk", "blink_hob", "blink_hot"):
                for _bl_lbl, _bl_sups in (
                    ("fast1c", ["Cooldown Recovery II"]),
                    ("uhtred3c", ["Uhtred's Constellation", "Cooldown Recovery II"]),
                ):
                    _enqueue(
                        f"{a_lbl}|sp={_bl_sp_k}|life_fix|{_bl_lbl}",
                        _make_variant_payload(
                            a_row,
                            sp_pre=_bl_sp_k,
                            rot_override=_rot_variants[3][1],
                            gs_override={
                                "gloves_rune": _body_rune_fix,
                                "belt_mode": "rare_heavy_armour_str"
                                if t == "late"
                                else (a_row.get("gear_spec") or {}).get("belt_mode", "mageblood_crit_jade_res"),
                                "boots_rune": "Farrul's Rune of the Chase",
                            },
                            ss_override={"Blink": _bl_sups},
                            drop_travel=True,
                        ),
                        tmpl_row,
                    )
            # Open Late/Chase Clearing Skills: Eviscerate & WS1 Oro's Sacrifice Infernal Step competing 100% fairly
            # head-to-head with Cyclone on top of the refined tree, with FREE WS1 Weapon Mastery: Ruin (32805) or
            # Tribal Fury (750) Melee Splash, self-contained Rage III + Rageforged II 5L bars, and 4L Cyclone boss
            # combo-generator on Late (no wasted second Perfect Jeweller's Orb on Cyclone!).
            _is_maa_anchor_clr = _maa_archetype_bucket(a_row).startswith("maa")
            _cyc_4l_combo = ["Burgeon II", "Close Combat II", "Momentum", "Rage III"]
            _cyc_clr_ov = {"Cyclone": _cyc_4l_combo} if t == "late" else {}
            _ev_bars_5l: tuple[tuple[str, list[str]], ...] = (
                ("hs_cc2_rf2_sc_r3", ["Heavy Swing", "Close Combat II", "Rageforged II", "Supercritical", "Rage III"]),
                ("hs_cc2_rf2_br2_r3", ["Heavy Swing", "Close Combat II", "Rageforged II", "Brutality II", "Rage III"]),
                (
                    "hs_cc2_rf2_br2_pc",
                    ["Heavy Swing", "Close Combat II", "Rageforged II", "Brutality II", "Perpetual Charge"],
                ),
                (
                    "hs_cc2_br2_pc_r3",
                    ["Heavy Swing", "Close Combat II", "Brutality II", "Perpetual Charge", "Rage III"],
                ),
                (
                    "hs_cc2_sc_pc_r3",
                    ["Heavy Swing", "Close Combat II", "Supercritical", "Perpetual Charge", "Rage III"],
                ),
                (
                    "hs_cc2_rf2_sc_pc",
                    ["Heavy Swing", "Close Combat II", "Rageforged II", "Supercritical", "Perpetual Charge"],
                ),
            )
            if t == "chase":
                _ev_bars_5l = (
                    *_ev_bars_5l,
                    (
                        "hs_cc2_rf2_sc_ata",
                        ["Heavy Swing", "Close Combat II", "Rageforged II", "Supercritical", "Atalui's Bloodletting"],
                    ),
                )
            _ev_probe_bars = _ev_bars_5l if (is_refined and a_idx == 0) else _ev_bars_5l[:3]
            for _ev_blbl, _ev_bsups in _ev_probe_bars:
                # 1. FREE WS1 Weapon Mastery: Ruin (32805 Melee Splash) + fast comfortable Rending Dash (0 weapon swap!)
                _enqueue(
                    f"{a_lbl}|clr=eviscerate|ruin|{_ev_blbl}",
                    _make_variant_payload(
                        a_row,
                        clear_skill_mode="eviscerate",
                        asc_preset_override="malice_ruin_karui_bs" if _is_maa_anchor_clr else None,
                        rot_override={"map_charge_route": "rd_kill"},
                        gs_override={
                            **({"belt_mode": "rare_heavy_armour_str"} if t == "late" else {}),
                            "use_ws3_greentusk": False,
                        },
                        opt_override={"use_blood_rage": False},
                        ss_override={**_cyc_clr_ov, "Eviscerate": _ev_bsups},
                        drop_travel=True,
                    ),
                    tmpl_row,
                )
                # 1b. FREE WS1 Ruin (32805) + Blood Rage (`UsableWhileMoving`, 0 Spirit, 0 weapon swap, 0 melee stop!)
                _enqueue(
                    f"{a_lbl}|clr=eviscerate|ruin_br|{_ev_blbl}",
                    _make_variant_payload(
                        a_row,
                        clear_skill_mode="eviscerate",
                        asc_preset_override="malice_ruin_karui_bs" if _is_maa_anchor_clr else None,
                        rot_override={"map_charge_route": "rd_kill"},
                        gs_override={
                            **({"belt_mode": "rare_heavy_armour_str"} if t == "late" else {}),
                            "use_ws3_greentusk": False,
                        },
                        opt_override={"use_blood_rage": True},
                        ss_override={
                            **_cyc_clr_ov,
                            "Eviscerate": _ev_bsups,
                            "Blood Rage": [],
                        },
                        drop_travel=True,
                    ),
                    tmpl_row,
                )
                # 2. FREE WS1 Ruin (32805) + Set III Dual Greentusk + Engage (audited fairly on first bar only)
                if _is_maa_anchor_clr and _ev_blbl == _ev_probe_bars[0][0]:
                    _enqueue(
                        f"{a_lbl}|clr=eviscerate|ruin_ws3gt|{_ev_blbl}",
                        _make_variant_payload(
                            a_row,
                            clear_skill_mode="eviscerate",
                            asc_preset_override="malice_ruin_karui_bs",
                            rot_override={
                                "use_bloodied_blade": False,
                                "use_rending_dash": True,
                                "map_charge_route": "rd_kill",
                            },
                            gs_override={"use_ws3_greentusk": True},
                            opt_override={"use_blood_rage": False},
                            ss_override={**_cyc_clr_ov, "Eviscerate": _ev_bsups, "Engage": ["Rapid Attacks II"]},
                            drop_travel=True,
                        ),
                        tmpl_row,
                    )
                    if t == "late":
                        _enqueue(
                            f"{a_lbl}|clr=eviscerate|ruin_ws3gt_rare|{_ev_blbl}",
                            _make_variant_payload(
                                a_row,
                                clear_skill_mode="eviscerate",
                                asc_preset_override="malice_ruin_karui_bs",
                                gs_override={
                                    "amulet_mode": "rare_melee_spirit_attr",
                                    "ring2_mode": "rare",
                                    "belt_mode": "rare_heavy_armour_str",
                                    "gloves_rune": "Greater Body Rune",
                                    "boots_rune": "Greater Body Rune",
                                    "use_ws3_greentusk": True,
                                },
                                ss_override={**_cyc_clr_ov, "Eviscerate": _ev_bsups},
                                drop_travel=True,
                            ),
                            tmpl_row,
                        )
            # 3. Tribal Fury (750) anoint option (keeps Pinpoint 49122 on WS1) + Blink variants on top bar
            _enqueue(
                f"{a_lbl}|clr=eviscerate|tribal_fury|hs_cc2_rf2_sc_r3",
                _make_variant_payload(
                    a_row,
                    clear_skill_mode="eviscerate",
                    anoint_override="Tribal Fury",
                    ss_override={
                        **_cyc_clr_ov,
                        "Eviscerate": ["Heavy Swing", "Close Combat II", "Rageforged II", "Supercritical", "Rage III"],
                    },
                    drop_travel=True,
                ),
                tmpl_row,
            )
            _enqueue(
                f"{a_lbl}|clr=eviscerate|ruin_blink_hob|fast1c",
                _make_variant_payload(
                    a_row,
                    clear_skill_mode="eviscerate",
                    asc_preset_override="malice_ruin_karui_bs" if _is_maa_anchor_clr else None,
                    sp_pre="blink_hob",
                    ss_override={
                        **_cyc_clr_ov,
                        "Eviscerate": ["Heavy Swing", "Close Combat II", "Rageforged II", "Supercritical", "Rage III"],
                        "Blink": ["Cooldown Recovery II"],
                    },
                    drop_travel=True,
                ),
                tmpl_row,
            )
            if t == "chase" and _is_maa_anchor_clr:
                # Honest Chase Boss-Ref benchmark probes: Seething Metal + HoB + Berserk + Vitality II + pure-DPS
                # Cyclone 5L across top Boss anoints (`Honed Blade`, `Battle Trance`, `Deep Trance`) with ZERO WS3 swap!
                if is_refined:
                    for _bref_an in ("Honed Blade", "Battle Trance", "Deep Trance"):
                        _enqueue(
                            f"{a_lbl}|boss_ref_seething_cyc5l|an={_bref_an}",
                            _make_variant_payload(
                                a_row,
                                clear_skill_mode="cyclone",
                                sp_pre="seething_hob_berserk_vit2",
                                anoint_override=_bref_an,
                                gs_override={
                                    "amulet_mode": "rare_melee_spirit_attr",
                                    "use_ws3_greentusk": False,
                                },
                                opt_override={"use_blood_rage": False, "use_slicing_winds": False},
                                ss_override={
                                    "Cyclone": [
                                        "Close Combat II",
                                        "Rageforged II",
                                        "Momentum",
                                        "Burgeon II",
                                        "Rage III",
                                    ]
                                },
                                drop_travel=True,
                            ),
                            tmpl_row,
                        )
                for _ev_cb_lbl, _ev_cb_sups in (
                    (
                        "hs_cc2_rf2_br2_r3",
                        ["Heavy Swing", "Close Combat II", "Rageforged II", "Brutality II", "Rage III"],
                    ),
                    (
                        "hs_cc2_rf2_sc_r3",
                        ["Heavy Swing", "Close Combat II", "Rageforged II", "Supercritical", "Rage III"],
                    ),
                    (
                        "hs_cc2_rf2_br2_pc",
                        ["Heavy Swing", "Close Combat II", "Rageforged II", "Brutality II", "Perpetual Charge"],
                    ),
                ):
                    for _ev_bl_tag, _ev_bl_sups in (
                        ("fast1c", ["Cooldown Recovery II"]),
                        ("uhtred3c", ["Uhtred's Constellation", "Cooldown Recovery II"]),
                    ):
                        _enqueue(
                            f"{a_lbl}|clr=eviscerate|ruin_br_blink_vit2_{_ev_bl_tag}|{_ev_cb_lbl}",
                            _make_variant_payload(
                                a_row,
                                clear_skill_mode="eviscerate",
                                asc_preset_override="malice_ruin_karui_bs",
                                sp_pre="blink_hob_berserk_vit2",
                                rot_override={"map_charge_route": "rd_kill"},
                                gs_override={
                                    "amulet_mode": "rare_melee_spirit_attr",
                                    "boots_rune": "Legacy of Trampletoe",
                                    "use_cradle_of_blood": True,
                                    "use_ws3_greentusk": False,
                                },
                                opt_override={"use_blood_rage": True},
                                ss_override={
                                    "Eviscerate": _ev_cb_sups,
                                    "Blink": _ev_bl_sups,
                                    "Blood Rage": [],
                                },
                                drop_travel=True,
                            ),
                            tmpl_row,
                        )
                    # Non-Blink Chase Eviscerate head-to-head: full DPS Berserk + Seething Metal / War Banner /
                    # Attrition Spirit presets with fast comfortable Rending Dash + Blood Rage (ZERO WS3 weapon swap,
                    # ZERO -5.4% boss DPS penalty, ZERO forced 60-Spirit Blink!)
                    for _nb_tag, _nb_sp, _nb_amu in (
                        ("hinekora_hob_berserk_vit2", "hob_berserk_vit2", "hinekora"),
                        ("hinekora_seething_hob_berserk", "seething_hob_berserk", "hinekora"),
                        ("hinekora_hob_wb_berserk_prec1", "hob_wb_berserk_prec1", "hinekora"),
                        ("hinekora_hob_attr_berserk_prec1", "hob_attr_berserk_prec1", "hinekora"),
                        ("rare_seething_hob_berserk_vit2", "seething_hob_berserk_vit2", "rare_melee_spirit_attr"),
                        ("rare_hob_wb_berserk_vit2", "hob_wb_berserk_vit2", "rare_melee_spirit_attr"),
                        ("rare_hob_attr_berserk_vit2", "hob_attr_berserk_vit2", "rare_melee_spirit_attr"),
                    ):
                        _enqueue(
                            f"{a_lbl}|clr=eviscerate|ruin_br_{_nb_tag}|{_ev_cb_lbl}",
                            _make_variant_payload(
                                a_row,
                                clear_skill_mode="eviscerate",
                                asc_preset_override="malice_ruin_karui_bs",
                                sp_pre=_nb_sp,
                                rot_override={"map_charge_route": "rd_kill"},
                                gs_override={
                                    "amulet_mode": _nb_amu,
                                    "boots_rune": "Legacy of Trampletoe",
                                    "use_cradle_of_blood": True,
                                    "use_ws3_greentusk": False,
                                },
                                opt_override={"use_blood_rage": True},
                                ss_override={
                                    "Eviscerate": _ev_cb_sups,
                                    "Blood Rage": [],
                                },
                                drop_travel=True,
                            ),
                            tmpl_row,
                        )
            # 4. WS1 Oro's Sacrifice Infernal Step with FREE WS1 Ruin (32805) + Vaal Fire Leech (1718) + 5L Fire/Attack search + Herald of Ash!
            _is_bars_5l: tuple[tuple[str, list[str]], ...] = (
                (
                    "ea2_cc2_ve_rf2_r3",
                    ["Elemental Armament II", "Close Combat II", "Volcanic Eruption", "Rageforged II", "Rage III"],
                ),
                (
                    "fa_ea2_ve_rf2_ac2",
                    [
                        "Fire Attunement",
                        "Elemental Armament II",
                        "Volcanic Eruption",
                        "Rageforged II",
                        "Ancestral Call II",
                    ],
                ),
                (
                    "ea2_cc2_ve_sc_r3",
                    ["Elemental Armament II", "Close Combat II", "Volcanic Eruption", "Supercritical", "Rage III"],
                ),
            )
            _is_probe_bars = _is_bars_5l if (is_refined and a_idx == 0) else (_is_bars_5l[:1] if is_refined else ())
            for _is_blbl, _is_bsups in _is_probe_bars:
                _enqueue(
                    f"{a_lbl}|clr=infernal_step|ruin_vaal_hoa|{_is_blbl}",
                    _make_variant_payload(
                        a_row,
                        clear_skill_mode="infernal_step",
                        asc_preset_override="malice_ruin_vaal_bs" if _is_maa_anchor_clr else None,
                        sp_pre="hoa_berserk_vit2",
                        gs_override={"ws1_sword_base": "Oro's Sacrifice"},
                        ss_override={**_cyc_clr_ov, "Infernal Step": _is_bsups},
                        drop_travel=True,
                    ),
                    tmpl_row,
                )
                if _is_blbl in ("ea2_cc2_ve_rf2_r3", "fa_ea2_ve_rf2_ac2"):
                    _enqueue(
                        f"{a_lbl}|clr=infernal_step|ruin_vaal_hob|{_is_blbl}",
                        _make_variant_payload(
                            a_row,
                            clear_skill_mode="infernal_step",
                            asc_preset_override="malice_ruin_vaal_bs" if _is_maa_anchor_clr else None,
                            gs_override={"ws1_sword_base": "Oro's Sacrifice"},
                            ss_override={**_cyc_clr_ov, "Infernal Step": _is_bsups},
                            drop_travel=True,
                        ),
                        tmpl_row,
                    )
            # Honest pure-Clear DPS sweep (for fair `DamageOptimumRef.opt_clear`) + hybrid AoE/DPS Cyclone frontier!
            _hybrid_aoe_cyc_bars: tuple[tuple[str, list[str]], ...] = (
                (
                    "aoe_cc2_rf2_b2_r3",
                    ["Magnified Area II", "Close Combat II", "Rageforged II", "Burgeon II", "Rage III"],
                ),
                (
                    "aoe_rf2_mom_b2_r3",
                    ["Magnified Area II", "Rageforged II", "Momentum", "Burgeon II", "Rage III"],
                ),
                (
                    "aoe_cc2_mom_b2_r3",
                    ["Magnified Area II", "Close Combat II", "Momentum", "Burgeon II", "Rage III"],
                ),
                (
                    "aoe_rf2_b2_r3_mob",
                    ["Magnified Area II", "Rageforged II", "Burgeon II", "Rage III", "Mobility"],
                ),
                (
                    "aoe_cc2_b2_r3_mob",
                    ["Magnified Area II", "Close Combat II", "Burgeon II", "Rage III", "Mobility"],
                ),
            )
            _is_maa_bkt = _maa_archetype_bucket(a_row).startswith("maa")
            _slum_asc = "maa_slumborn_sand_disks_karui_bs" if _is_maa_bkt else None
            _pf_asc = "malice_pinpoint_karui_bs" if _is_maa_bkt else None
            _chase_clr_gs = (
                {"boots_rune": "Legacy of Trampletoe", "use_cradle_of_blood": True} if t == "chase" else None
            )
            # Pure-DPS Cyclone bars x {own anoint, Deep Trance} x {own jewels, Prism of Belief +max Cyclone}.
            _a_rf_pc = (a_row.get("manual_actions") or {}).get("rotation_flags") or {}
            _a_has_opt_skill = bool(
                _a_rf_pc.get("use_slicing_winds")
                or _a_rf_pc.get("use_echoing_strikes")
                or _a_rf_pc.get("use_shock_and_awe")
            )
            for _cb_lbl, _cb_kw in _pure_clear_probe_variants(t, a_row):
                _enqueue(f"{a_lbl}|pure_clr={_cb_lbl}", _make_variant_payload(a_row, **_cb_kw), tmpl_row)
                if _a_has_opt_skill:
                    _enqueue(
                        f"{a_lbl}|pure_clr_noopt={_cb_lbl}",
                        _make_variant_payload(
                            a_row,
                            opt_override={
                                "use_slicing_winds": False,
                                "use_echoing_strikes": False,
                                "use_shock_and_awe": False,
                            },
                            **_cb_kw,
                        ),
                        tmpl_row,
                    )
                if _slum_asc is not None or _chase_clr_gs is not None:
                    _enqueue(
                        f"{a_lbl}|pure_clr_max={_cb_lbl}",
                        _make_variant_payload(
                            a_row,
                            asc_preset_override=_slum_asc,
                            gs_override=_chase_clr_gs,
                            opt_override={
                                "use_slicing_winds": False,
                                "use_echoing_strikes": False,
                                "use_shock_and_awe": False,
                            },
                            drop_travel=True,
                            **_cb_kw,
                        ),
                        tmpl_row,
                    )
            # Combined pure-clear + Seething Metal + Rain of Steel + WS3 Greentusk probes for BOTH
            # `DamageOptimumRef` AND the fun-comfort candidate pool (guarantees >=75% of the true combined optimum!).
            if _is_maa_bkt and a_idx == 0:
                _pr_lv_c = int(RP.PRISM_OF_BELIEF_MAX_LEVEL[t])
                _pr_socks_c = _pure_clear_prism_sockets(a_row)
                _pr_cyc_arg = (_pr_socks_c[0], _pr_lv_c) if (_pr_socks_c and _pr_lv_c > 0) else None
                _top_clr_bars = [
                    (lbl_b, list(sups_b))
                    for lbl_b, sups_b in _PURE_CLEAR_CYC_BARS[:2]
                    if _cyc_bar_categories_ok(sups_b)
                ]
                for _cb_l, _cb_s in _top_clr_bars:
                    _base_gs_c = dict(_chase_clr_gs or {})
                    # 1. Combined Seething Metal + Rain of Steel + Deep Trance + Prism + Pure-Clear Cyclone
                    _enqueue(
                        f"{a_lbl}|comb_seething_ros={_cb_l}",
                        _make_variant_payload(
                            a_row,
                            asc_preset_override=_slum_asc,
                            sp_pre="seething_hob_berserk_vit2",
                            gs_override={**_base_gs_c, "amulet_mode": "rare_melee_spirit_attr"},
                            ss_override={"Cyclone": _cb_s},
                            anoint_override="Deep Trance",
                            prism_cyclone=_pr_cyc_arg,
                            opt_override={"use_rain_of_steel": True},
                            drop_travel=True,
                        ),
                        tmpl_row,
                    )
                    # 2. Combined Seething Metal + Rain of Steel + WS3 Greentusk + Deep Trance + Prism
                    _enqueue(
                        f"{a_lbl}|comb_seething_ros_ws3gt={_cb_l}",
                        _make_variant_payload(
                            a_row,
                            asc_preset_override=_slum_asc,
                            sp_pre="seething_hob_berserk_vit2",
                            gs_override={
                                **_base_gs_c,
                                "amulet_mode": "rare_melee_spirit_attr",
                                "use_ws3_greentusk": True,
                            },
                            ss_override={"Cyclone": _cb_s},
                            anoint_override="Deep Trance",
                            prism_cyclone=_pr_cyc_arg,
                            opt_override={"use_rain_of_steel": True},
                            drop_travel=True,
                        ),
                        tmpl_row,
                    )
                    # 3. Combined WS3 Greentusk + Deep Trance + Prism + Pure-Clear Cyclone (and with Blink in Chase!)
                    _enqueue(
                        f"{a_lbl}|comb_ws3gt={_cb_l}",
                        _make_variant_payload(
                            a_row,
                            asc_preset_override=_slum_asc,
                            gs_override={**_base_gs_c, "use_ws3_greentusk": True},
                            ss_override={"Cyclone": _cb_s},
                            anoint_override="Deep Trance",
                            prism_cyclone=_pr_cyc_arg,
                            drop_travel=True,
                        ),
                        tmpl_row,
                    )
                    if t == "chase":
                        # 4. Chase Blink + Trampletoe + Deep Trance + Prism + Pure-Clear Cyclone (+ optional WS3 / RoS)
                        for _bl_tag, _bl_extra_gs, _bl_extra_opt in (
                            ("blink_prism", {}, None),
                            ("blink_prism_ws3gt", {"use_ws3_greentusk": True}, None),
                            ("blink_prism_ros", {}, {"use_rain_of_steel": True}),
                            ("blink_prism_ws3gt_ros", {"use_ws3_greentusk": True}, {"use_rain_of_steel": True}),
                        ):
                            _enqueue(
                                f"{a_lbl}|comb_{_bl_tag}={_cb_l}",
                                _make_variant_payload(
                                    a_row,
                                    asc_preset_override=_slum_asc,
                                    sp_pre="blink_hob_berserk_vit2",
                                    gs_override={
                                        **_base_gs_c,
                                        "amulet_mode": "rare_melee_spirit_attr",
                                        **_bl_extra_gs,
                                    },
                                    ss_override={
                                        "Cyclone": _cb_s,
                                        "Blink": ["Uhtred's Constellation", "Cooldown Recovery II"],
                                    },
                                    anoint_override="Deep Trance",
                                    prism_cyclone=_pr_cyc_arg,
                                    opt_override=_bl_extra_opt,
                                    drop_travel=True,
                                ),
                                tmpl_row,
                            )
            for _hb_lbl, _hb_sups in _hybrid_aoe_cyc_bars:
                # Fair competition: evaluate BOTH Pit Fighter (`Blood of the Arena 49529`, asc_preset_override=None)
                # AND Slumborn Cunning (`Sand of the Dunes 52303`, _slum_asc) on hybrid clear & Chase Blink packages!
                _asc_arms = (("_pf", _pf_asc), ("_slum", _slum_asc)) if _is_maa_bkt else (("", None),)
                for _asc_tag, _asc_ov in _asc_arms:
                    _enqueue(
                        f"{a_lbl}|hyb_clr{_asc_tag}={_hb_lbl}",
                        _make_variant_payload(
                            a_row,
                            asc_preset_override=_asc_ov,
                            gs_override=_chase_clr_gs,
                            ss_override={"Cyclone": _hb_sups},
                            drop_travel=True,
                        ),
                        tmpl_row,
                    )
                    if _is_maa_bkt:
                        _enqueue(
                            f"{a_lbl}|hyb_clr_sa{_asc_tag}={_hb_lbl}",
                            _make_variant_payload(
                                a_row,
                                asc_preset_override=_asc_ov,
                                gs_override=_chase_clr_gs,
                                ss_override={"Cyclone": _hb_sups},
                                opt_override={"use_shock_and_awe": True},
                                drop_travel=True,
                            ),
                            tmpl_row,
                        )
                        _enqueue(
                            f"{a_lbl}|hyb_clr_sw{_asc_tag}={_hb_lbl}",
                            _make_variant_payload(
                                a_row,
                                asc_preset_override=_asc_ov,
                                gs_override=_chase_clr_gs,
                                ss_override={"Cyclone": _hb_sups},
                                opt_override={"use_slicing_winds": True},
                                drop_travel=True,
                            ),
                            tmpl_row,
                        )
                    if t == "chase" and is_refined:
                        # Non-Blink Chase Cyclone head-to-head (full DPS Hinekora Amulet + Seething/WB/Attrition presets)
                        for _nb_cy_tag, _nb_cy_sp, _nb_cy_amu in (
                            ("nb_hinekora_hob_berserk_vit2", "hob_berserk_vit2", "hinekora"),
                            (
                                "nb_rare_seething_hob_berserk_vit2",
                                "seething_hob_berserk_vit2",
                                "rare_melee_spirit_attr",
                            ),
                            ("nb_rare_hob_wb_berserk_vit2", "hob_wb_berserk_vit2", "rare_melee_spirit_attr"),
                            ("nb_rare_hob_attr_berserk_vit2", "hob_attr_berserk_vit2", "rare_melee_spirit_attr"),
                        ):
                            _enqueue(
                                f"{a_lbl}|chase_{_nb_cy_tag}{_asc_tag}|{_hb_lbl}",
                                _make_variant_payload(
                                    a_row,
                                    asc_preset_override=_asc_ov,
                                    sp_pre=_nb_cy_sp,
                                    gs_override={
                                        "amulet_mode": _nb_cy_amu,
                                        "boots_rune": "Legacy of Trampletoe",
                                        "use_cradle_of_blood": True,
                                    },
                                    ss_override={"Cyclone": _hb_sups},
                                    drop_travel=True,
                                ),
                                tmpl_row,
                            )
                        for _bl_lbl, _bl_sups in (
                            ("fast1c", ["Cooldown Recovery II"]),
                            ("uhtred3c", ["Uhtred's Constellation", "Cooldown Recovery II"]),
                        ):
                            _enqueue(
                                f"{a_lbl}|chase_blink_hob_vit2{_asc_tag}_{_bl_lbl}|{_hb_lbl}",
                                _make_variant_payload(
                                    a_row,
                                    asc_preset_override=_asc_ov,
                                    sp_pre="blink_hob_berserk_vit2",
                                    gs_override={
                                        "amulet_mode": "rare_melee_spirit_attr",
                                        "boots_rune": "Legacy of Trampletoe",
                                        "use_cradle_of_blood": True,
                                    },
                                    ss_override={"Cyclone": _hb_sups, "Blink": _bl_sups},
                                    drop_travel=True,
                                ),
                                tmpl_row,
                            )
                            _enqueue(
                                f"{a_lbl}|chase_blink_hob_vit2_ac{_asc_tag}_{_bl_lbl}|{_hb_lbl}",
                                _make_variant_payload(
                                    a_row,
                                    asc_preset_override=_asc_ov,
                                    sp_pre="blink_hob_berserk_vit2",
                                    gs_override={
                                        "amulet_mode": "rare_melee_spirit_attr",
                                        "boots_rune": "Legacy of Trampletoe",
                                        "use_cradle_of_blood": True,
                                    },
                                    ss_override={"Cyclone": _hb_sups, "Blink": _bl_sups},
                                    opt_override={"use_ancestral_cry": True},
                                    drop_travel=True,
                                ),
                                tmpl_row,
                            )
                            _enqueue(
                                f"{a_lbl}|chase_blink_hob_vit2_sa{_asc_tag}_{_bl_lbl}|{_hb_lbl}",
                                _make_variant_payload(
                                    a_row,
                                    asc_preset_override=_asc_ov,
                                    sp_pre="blink_hob_berserk_vit2",
                                    gs_override={
                                        "amulet_mode": "rare_melee_spirit_attr",
                                        "boots_rune": "Legacy of Trampletoe",
                                        "use_cradle_of_blood": True,
                                    },
                                    ss_override={"Cyclone": _hb_sups, "Blink": _bl_sups},
                                    opt_override={"use_shock_and_awe": True},
                                    drop_travel=True,
                                ),
                                tmpl_row,
                            )

            # Exhaustive Priority-1 Flashy & Speed Tech (Cradle of Blood, Trampletoe, Atziri's Acuity, Venopuncture,
            # Choir of the Storm, Master's Reach + Sable Edge, Birth of Fury, Berek's Respite, Edyrn's Tusks, Lightning Coil,
            # Ancestral Cry, Sevira's Devotion, Fan The Flames II, Haemocrystals, Tear, Warbands, Slumborn Sand Disks!)
            _base_cyc_s = list(
                (a_row.get("searched_supports") or {}).get("Cyclone")
                or ("Magnified Area II", "Momentum", "Burgeon II", "Rage III", "Mobility")
            )
            _tech_trials: list[tuple[str, dict]] = [
                ("cradle_of_blood", {"gs_override": {"use_cradle_of_blood": True}}),
                (
                    "cradle_blink_hob",
                    {
                        "sp_pre": "blink_hob",
                        "gs_override": {"use_cradle_of_blood": True, "gloves_rune": _body_rune_fix},
                        "ss_override": {"Blink": ["Uhtred's Constellation", "Cooldown Recovery II"]},
                        "drop_travel": True,
                    },
                ),
                (
                    "trampletoe",
                    {
                        "gs_override": {"boots_mode": "trampletoe", "boots_rune": "Farrul's Rune of the Chase"},
                        "drop_travel": True,
                    },
                ),
                (
                    "trampletoe_blink",
                    {
                        "sp_pre": "blink_berserk",
                        "gs_override": {
                            "boots_mode": "trampletoe",
                            "boots_rune": "Farrul's Rune of the Chase",
                            "gloves_rune": _body_rune_fix,
                        },
                        "drop_travel": True,
                    },
                ),
                ("atziris_acuity", {"gs_override": {"gloves_mode": "atziris_acuity"}, "drop_travel": True}),
                ("venopuncture", {"gs_override": {"ring2_mode": "venopuncture"}, "drop_travel": True}),
                (
                    "choir_of_the_storm",
                    {
                        "gs_override": {"amulet_mode": "choir_of_the_storm"},
                        "sp_pre": "hot_berserk_vit2",
                        "opt_override": {"use_shock_and_awe": True},
                        "drop_travel": True,
                    },
                ),
                (
                    "masters_reach_sable",
                    {"gs_override": {"gloves_mode": "masters_reach", "sword_base": "Sable Edge"}, "drop_travel": True},
                ),
                (
                    "birth_of_fury_ftf2",
                    {
                        "gs_override": {"boots_mode": "birth_of_fury"},
                        "ss_override": {"Cyclone": [*_base_cyc_s[:4], "Fan The Flames II"]},
                        "drop_travel": True,
                    },
                ),
                (
                    "bereks_respite_ftf2",
                    {
                        "gs_override": {"ring2_mode": "bereks_respite"},
                        "ss_override": {"Cyclone": [*_base_cyc_s[:4], "Fan The Flames II"]},
                        "drop_travel": True,
                    },
                ),
                ("haemocrystals_tear", {"ss_override": {"Cyclone": [*_base_cyc_s[:3], "Haemocrystals", "Tear"]}}),
                ("sevira_devotion", {"ss_override": {"Cyclone": [*_base_cyc_s[:4], "Sevira's Devotion"]}}),
                ("ancestral_cry", {"opt_override": {"use_ancestral_cry": True}}),
                ("edyrns_tusks", {"gs_override": {"body_mode": "edyrns_tusks"}, "drop_travel": True}),
                ("lightning_coil", {"gs_override": {"body_mode": "lightning_coil"}, "drop_travel": True}),
                ("meginords_girdle", {"gs_override": {"belt_mode": "meginords_girdle"}, "drop_travel": True}),
                (
                    "quipolatl_ancient",
                    {
                        "gs_override": {"helm_rune": "Quipolatl's Soul Core of Flow", "weapon_runes": "ancient_iron"},
                        "sp_pre": "blink_berserk",
                        "drop_travel": True,
                    },
                ),
            ]
            if _maa_archetype_bucket(a_row).startswith("maa"):
                _gbr_wb = "Greater Body Rune" if t == "late" else "Perfect Body Rune"
                _wb_chase_gs = {
                    "gloves_rune": _gbr_wb,
                    "boots_rune": _gbr_wb,
                    "helm_rune": _gbr_wb,
                    "belt_mode": "mageblood_crit_jade_res" if t == "chase" else "rare_heavy_armour_str",
                    "ws3_warband_sword_base": "Greatsword",
                }
                _tech_trials.extend(
                    [
                        (
                            "warband_redblade",
                            {
                                "asc_preset_override": "maa_redblade_warband_malice",
                                "gs_override": _wb_chase_gs,
                                "drop_travel": True,
                            },
                        ),
                        (
                            "warband_brinerot",
                            {
                                "asc_preset_override": "maa_brinerot_warband_malice",
                                "gs_override": _wb_chase_gs,
                                "drop_travel": True,
                            },
                        ),
                        (
                            "warband_mutewind",
                            {
                                "asc_preset_override": "maa_mutewind_warband_malice",
                                "gs_override": _wb_chase_gs,
                                "drop_travel": True,
                            },
                        ),
                        (
                            "warband_mutewind_mountain",
                            {
                                "asc_preset_override": "maa_mutewind_warband_mountain",
                                "gs_override": _wb_chase_gs,
                                "drop_travel": True,
                            },
                        ),
                        # Remaining Sword Skills & Public PoE2 1.0 Meta Tech (Seething Metal, Rain of Steel, Blade Plunge,
                        # Fangs of Agnar, Set III Dual Greentusk + Engage, The Taming, Wake of Destruction, Coming Calamity)
                        (
                            "seething_ros_spirit",
                            {
                                "sp_pre": "seething_hob_berserk_vit2",
                                "gs_override": {"amulet_mode": "rare_melee_spirit_attr"},
                                "opt_override": {"use_rain_of_steel": True},
                                "drop_travel": True,
                            },
                        ),
                        *(
                            [
                                (
                                    "blink_seething_ros_spirit",
                                    {
                                        "sp_pre": "blink_seething_hob_berserk",
                                        "gs_override": {"amulet_mode": "rare_melee_spirit_attr"},
                                        "opt_override": {"use_rain_of_steel": True},
                                        "drop_travel": True,
                                    },
                                ),
                                (
                                    "blink_seething_ros_vit2",
                                    {
                                        "sp_pre": "blink_seething_hob_vit2",
                                        "gs_override": {"amulet_mode": "rare_melee_spirit_attr"},
                                        "opt_override": {"use_rain_of_steel": True},
                                        "drop_travel": True,
                                    },
                                ),
                                (
                                    "blink_seething_be_spirit",
                                    {
                                        "sp_pre": "blink_seething_hob_berserk",
                                        "gs_override": {"amulet_mode": "rare_melee_spirit_attr"},
                                        "ss_override": {"Cyclone": [*_base_cyc_s[:4], "Blade Eruption"]},
                                        "drop_travel": True,
                                    },
                                ),
                            ]
                            if t == "chase"
                            else []
                        ),
                        (
                            "seething_blade_eruption_spirit",
                            {
                                "sp_pre": "seething_hob_berserk_vit2",
                                "gs_override": {"amulet_mode": "rare_melee_spirit_attr"},
                                "ss_override": {"Cyclone": [*_base_cyc_s[:4], "Blade Eruption"]},
                                "drop_travel": True,
                            },
                        ),
                        (
                            "seething_blade_plunge_spirit",
                            {
                                "clear_skill_mode": "blade_plunge",
                                "sp_pre": "seething_hob_berserk_vit2",
                                "gs_override": {"amulet_mode": "rare_melee_spirit_attr"},
                                "drop_travel": True,
                            },
                        ),
                        (
                            "rain_of_steel_supp",
                            {"opt_override": {"use_rain_of_steel": True}, "drop_travel": True},
                        ),
                        (
                            "rain_of_steel_clear",
                            {"clear_skill_mode": "rain_of_steel", "drop_travel": True},
                        ),
                        (
                            "blade_plunge_clear",
                            {"clear_skill_mode": "blade_plunge", "drop_travel": True},
                        ),
                        (
                            "fangs_of_agnar_ws1",
                            {
                                "clear_skill_mode": "fangs_of_agnar",
                                "gs_override": {"ws1_sword_base": "Agnar"},
                                "drop_travel": True,
                            },
                        ),
                        (
                            "fangs_of_agnar_full_mutewind",
                            {
                                "clear_skill_mode": "fangs_of_agnar",
                                "asc_preset_override": "maa_mutewind_warband_mountain",
                                "gs_override": {
                                    **_wb_chase_gs,
                                    "sword_base": "Agnar",
                                    "ws3_warband_sword_base": "Agnar",
                                },
                                "ss_override": {
                                    "Fangs of Agnar": [
                                        "Elemental Armament II",
                                        "Close Combat II",
                                        "Magnified Area II",
                                        "Heavy Swing",
                                        "Rakiata's Flow",
                                    ]
                                },
                                "drop_travel": True,
                            },
                        ),
                        (
                            "ws3_greentusk_cyclone",
                            {
                                "gs_override": {"use_ws3_greentusk": True},
                                "drop_travel": True,
                            },
                        ),
                        (
                            "ws3_greentusk_eviscerate",
                            {
                                "clear_skill_mode": "eviscerate",
                                "asc_preset_override": "malice_ruin_karui_bs",
                                "gs_override": {"use_ws3_greentusk": True, "ring2_mode": "unset_ring"},
                                "rot_override": {
                                    "use_bloodied_blade": False,
                                    "use_icry": True,
                                    "use_smark": True,
                                    "use_rending_dash": True,
                                    "map_charge_route": "rd_kill",
                                },
                                "opt_override": {"use_blood_rage": False},
                                "ss_override": {
                                    "Eviscerate": [
                                        "Heightened Charges",
                                        "Heavy Swing",
                                        "Close Combat II",
                                        "Rageforged II",
                                        "Brutality II",
                                    ],
                                    "Engage": ["Rapid Attacks II"],
                                },
                                "anoint_override": "Stylebender" if t == "chase" else None,
                                "drop_travel": True,
                            },
                        ),
                        (
                            "ws3_greentusk_eviscerate_honed",
                            {
                                "clear_skill_mode": "eviscerate",
                                "asc_preset_override": "malice_ruin_karui_bs",
                                "gs_override": {"use_ws3_greentusk": True, "ring2_mode": "unset_ring"},
                                "rot_override": {
                                    "use_bloodied_blade": False,
                                    "use_icry": True,
                                    "use_smark": True,
                                    "use_rending_dash": True,
                                    "map_charge_route": "rd_kill",
                                },
                                "opt_override": {"use_blood_rage": False},
                                "ss_override": {
                                    "Eviscerate": [
                                        "Heightened Charges",
                                        "Heavy Swing",
                                        "Close Combat II",
                                        "Rageforged II",
                                        "Brutality II",
                                    ],
                                    "Engage": ["Rapid Attacks II"],
                                },
                                "anoint_override": "Honed Blade",
                                "drop_travel": True,
                            },
                        ),
                        (
                            "ws3_greentusk_eviscerate_r3",
                            {
                                "clear_skill_mode": "eviscerate",
                                "asc_preset_override": "malice_ruin_karui_bs",
                                "gs_override": {"use_ws3_greentusk": True, "ring2_mode": "unset_ring"},
                                "rot_override": {
                                    "use_bloodied_blade": False,
                                    "use_icry": True,
                                    "use_smark": True,
                                    "use_rending_dash": True,
                                    "map_charge_route": "rd_kill",
                                },
                                "opt_override": {"use_blood_rage": False},
                                "ss_override": {
                                    "Eviscerate": [
                                        "Heavy Swing",
                                        "Close Combat II",
                                        "Rageforged II",
                                        "Brutality II",
                                        "Rage III",
                                    ],
                                    "Engage": ["Rapid Attacks II"],
                                },
                                "anoint_override": "Stylebender" if t == "chase" else "Autumn Forest",
                                "drop_travel": True,
                            },
                        ),
                        (
                            "ws3_greentusk_eviscerate_clear_ref",
                            {
                                "clear_skill_mode": "eviscerate",
                                "asc_preset_override": "malice_ruin_karui_bs",
                                "gs_override": {"use_ws3_greentusk": True, "ring2_mode": "rare"},
                                "rot_override": {
                                    "use_icry": False,
                                    "use_rending_dash": True,
                                    "map_charge_route": "rd_kill",
                                },
                                "opt_override": {"use_blood_rage": False},
                                "ss_override": {
                                    "Eviscerate": [
                                        "Heavy Swing",
                                        "Close Combat II",
                                        "Brutality II",
                                        "Perpetual Charge",
                                        "Rage III",
                                    ]
                                },
                                "clear_benchmark": True,
                                "drop_travel": True,
                            },
                        ),
                        *(
                            [
                                (
                                    "ws3_greentusk_unset_ring_eviscerate_clear_ref",
                                    {
                                        "clear_skill_mode": "eviscerate",
                                        "asc_preset_override": "malice_ruin_karui_bs",
                                        "sp_pre": "hob_berserk_vit2",
                                        "gs_override": {
                                            "ring2_mode": "unset_ring",
                                            "use_ws3_greentusk": True,
                                            "gloves_rune": "Perfect Body Rune",
                                        },
                                        "rot_override": {
                                            "use_icry": False,
                                            "use_rending_dash": True,
                                            "map_charge_route": "rd_kill",
                                        },
                                        "opt_override": {"use_blood_rage": True},
                                        "ss_override": {
                                            "Eviscerate": [
                                                "Heavy Swing",
                                                "Close Combat II",
                                                "Rageforged II",
                                                "Brutality II",
                                                "Rage III",
                                            ],
                                            "Blood Rage": [],
                                        },
                                        "anoint_override": "Stylebender",
                                        "clear_benchmark": True,
                                        "drop_travel": True,
                                    },
                                ),
                                (
                                    "ws3_greentusk_unset_ring_eviscerate_clear_ref_heft_r3",
                                    {
                                        "clear_skill_mode": "eviscerate",
                                        "asc_preset_override": "malice_ruin_karui_bs",
                                        "sp_pre": "hob_berserk_vit2",
                                        "gs_override": {
                                            "ring2_mode": "unset_ring",
                                            "use_ws3_greentusk": True,
                                            "gloves_rune": "Perfect Body Rune",
                                        },
                                        "rot_override": {
                                            "use_icry": False,
                                            "use_rending_dash": True,
                                            "map_charge_route": "rd_kill",
                                        },
                                        "opt_override": {"use_blood_rage": True},
                                        "ss_override": {
                                            "Eviscerate": [
                                                "Heavy Swing",
                                                "Close Combat II",
                                                "Rageforged II",
                                                "Brutality II",
                                                "Heft",
                                            ],
                                            "Rending Dash": [
                                                "Rapid Attacks II",
                                                "Momentum",
                                                "Rage III",
                                                "Heft",
                                                "Close Combat II",
                                            ],
                                            "Blood Rage": [],
                                        },
                                        "anoint_override": "Shatter Palm",
                                        "clear_benchmark": True,
                                        "drop_travel": True,
                                    },
                                ),
                                (
                                    "ws3_greentusk_unset_ring_ev_icry_heft_r3",
                                    {
                                        "clear_skill_mode": "eviscerate",
                                        "asc_preset_override": "malice_ruin_karui_bs",
                                        "sp_pre": "hob_berserk_vit2",
                                        "gs_override": {
                                            "ring2_mode": "unset_ring",
                                            "use_ws3_greentusk": True,
                                        },
                                        "rot_override": {
                                            "use_icry": True,
                                            "use_rending_dash": True,
                                            "map_charge_route": "rd_kill",
                                        },
                                        "opt_override": {"use_blood_rage": False},
                                        "ss_override": {
                                            "Eviscerate": [
                                                "Heavy Swing",
                                                "Close Combat II",
                                                "Rageforged II",
                                                "Brutality II",
                                                "Heft",
                                            ],
                                            "Rending Dash": [
                                                "Rapid Attacks II",
                                                "Momentum",
                                                "Rage III",
                                                "Heft",
                                                "Close Combat II",
                                            ],
                                        },
                                        "anoint_override": "Shatter Palm",
                                        "drop_travel": True,
                                    },
                                ),
                                (
                                    "unset_ring_ev_br_pc_heft_rd_r3",
                                    {
                                        "clear_skill_mode": "eviscerate",
                                        "asc_preset_override": "malice_ruin_karui_bs",
                                        "sp_pre": "hob_berserk_vit2",
                                        "gs_override": {
                                            "ring2_mode": "unset_ring",
                                            "use_ws3_greentusk": False,
                                        },
                                        "opt_override": {"use_blood_rage": True},
                                        "ss_override": {
                                            "Eviscerate": [
                                                "Heavy Swing",
                                                "Close Combat II",
                                                "Heft",
                                                "Brutality II",
                                                "Perpetual Charge",
                                            ],
                                            "Rending Dash": [
                                                "Rapid Attacks II",
                                                "Momentum",
                                                "Rage III",
                                                "Heft",
                                                "Close Combat II",
                                            ],
                                            "Blood Rage": [],
                                        },
                                        "anoint_override": "Shatter Palm",
                                        "drop_travel": True,
                                    },
                                ),
                                (
                                    "unset_ring_ev_br_pc_stylebender",
                                    {
                                        "clear_skill_mode": "eviscerate",
                                        "asc_preset_override": "malice_ruin_karui_bs",
                                        "gs_override": {
                                            "ring2_mode": "unset_ring",
                                            "use_ws3_greentusk": False,
                                            "gloves_rune": "Perfect Body Rune",
                                        },
                                        "opt_override": {"use_blood_rage": True},
                                        "ss_override": {
                                            "Eviscerate": [
                                                "Heavy Swing",
                                                "Close Combat II",
                                                "Brutality II",
                                                "Perpetual Charge",
                                                "Rage III",
                                            ],
                                            "Blood Rage": [],
                                        },
                                        "anoint_override": "Stylebender",
                                        "drop_travel": True,
                                    },
                                ),
                            ]
                            if t == "chase"
                            else []
                        ),
                        (
                            "unset_ring_ev_br_pc",
                            {
                                "clear_skill_mode": "eviscerate",
                                "asc_preset_override": "malice_ruin_karui_bs",
                                "gs_override": {
                                    "ring2_mode": "unset_ring",
                                    "use_ws3_greentusk": False,
                                    **({"gloves_rune": "Perfect Body Rune"} if t == "chase" else {}),
                                },
                                "opt_override": {"use_blood_rage": True},
                                "ss_override": {
                                    "Eviscerate": [
                                        "Heavy Swing",
                                        "Close Combat II",
                                        "Brutality II",
                                        "Perpetual Charge",
                                        "Rage III",
                                    ],
                                    "Blood Rage": [],
                                },
                                "drop_travel": True,
                            },
                        ),
                        (
                            "unset_ring_ev_br_rfbr",
                            {
                                "clear_skill_mode": "eviscerate",
                                "asc_preset_override": "malice_ruin_karui_bs",
                                "gs_override": {
                                    "ring2_mode": "unset_ring",
                                    "use_ws3_greentusk": False,
                                    **({"gloves_rune": "Perfect Body Rune"} if t == "chase" else {}),
                                },
                                "opt_override": {"use_blood_rage": True},
                                "ss_override": {
                                    "Eviscerate": [
                                        "Heavy Swing",
                                        "Close Combat II",
                                        "Rageforged II",
                                        "Brutality II",
                                        "Rage III",
                                    ],
                                    "Blood Rage": [],
                                },
                                "drop_travel": True,
                            },
                        ),
                        (
                            "the_taming_ring2",
                            {
                                "gs_override": {"ring2_mode": "the_taming", "use_ws3_greentusk": False},
                                "fit_skill_slots": True,
                                "drop_travel": True,
                            },
                        ),
                        (
                            "wake_of_destruction_boots",
                            {
                                "gs_override": {"boots_mode": "wake_of_destruction", "ring2_mode": "rare"},
                                "drop_travel": True,
                            },
                        ),
                        (
                            "coming_calamity_body",
                            {
                                "gs_override": {
                                    "body_mode": "coming_calamity",
                                    "gloves_rune": _gbr_wb,
                                    "boots_rune": _gbr_wb,
                                    "belt_mode": "rare_heavy_armour_str" if t == "late" else "mageblood_crit_jade_res",
                                },
                                "drop_travel": True,
                            },
                        ),
                        (
                            "pit_fighter_blood_arena",
                            {"asc_preset_override": "malice_pinpoint_karui_bs", "drop_travel": True},
                        ),
                        (
                            "pit_fighter_sw",
                            {
                                "asc_preset_override": "malice_pinpoint_karui_bs",
                                "opt_override": {"use_slicing_winds": True},
                                "drop_travel": True,
                            },
                        ),
                        (
                            "pit_fighter_sa_sw",
                            {
                                "asc_preset_override": "malice_pinpoint_karui_bs",
                                "opt_override": {"use_shock_and_awe": True, "use_slicing_winds": True},
                                "drop_travel": True,
                            },
                        ),
                        (
                            "slumborn_sand_disks",
                            {"asc_preset_override": "maa_slumborn_sand_disks_karui_bs", "drop_travel": True},
                        ),
                        (
                            "slumborn_sa",
                            {
                                "asc_preset_override": "maa_slumborn_sand_disks_karui_bs",
                                "opt_override": {"use_shock_and_awe": True},
                                "drop_travel": True,
                            },
                        ),
                        (
                            "slumborn_sw",
                            {
                                "asc_preset_override": "maa_slumborn_sand_disks_karui_bs",
                                "opt_override": {"use_slicing_winds": True},
                                "drop_travel": True,
                            },
                        ),
                        (
                            "slumborn_ancestral_cry",
                            {
                                "asc_preset_override": "maa_slumborn_sand_disks_karui_bs",
                                "opt_override": {"use_ancestral_cry": True},
                                "drop_travel": True,
                            },
                        ),
                    ]
                )
            if t == "chase":
                _tech_trials.extend(
                    [
                        (
                            "legacy_trampletoe_cradle",
                            {
                                "gs_override": {
                                    "boots_rune": "Legacy of Trampletoe",
                                    "use_cradle_of_blood": True,
                                },
                                "drop_travel": True,
                            },
                        ),
                        (
                            "cradle_legacy_blink_hob_vit2_fast1c",
                            {
                                "sp_pre": "blink_hob_berserk_vit2",
                                "gs_override": {
                                    "amulet_mode": "rare_melee_spirit_attr",
                                    "boots_rune": "Legacy of Trampletoe",
                                    "use_cradle_of_blood": True,
                                },
                                "ss_override": {"Blink": ["Cooldown Recovery II"]},
                                "drop_travel": True,
                            },
                        ),
                        (
                            "cradle_legacy_blink_hob_vit2_uhtred3c",
                            {
                                "sp_pre": "blink_hob_berserk_vit2",
                                "gs_override": {
                                    "amulet_mode": "rare_melee_spirit_attr",
                                    "boots_rune": "Legacy of Trampletoe",
                                    "use_cradle_of_blood": True,
                                },
                                "ss_override": {"Blink": ["Uhtred's Constellation", "Cooldown Recovery II"]},
                                "drop_travel": True,
                            },
                        ),
                        (
                            "cradle_legacy_sevira_blink_hob_vit2",
                            {
                                "sp_pre": "blink_hob_berserk_vit2",
                                "gs_override": {
                                    "amulet_mode": "rare_melee_spirit_attr",
                                    "boots_rune": "Legacy of Trampletoe",
                                    "use_cradle_of_blood": True,
                                },
                                "ss_override": {
                                    "Cyclone": [*_base_cyc_s[:4], "Sevira's Devotion"],
                                    "Blink": ["Cooldown Recovery II"],
                                },
                                "drop_travel": True,
                            },
                        ),
                        (
                            "cradle_legacy_sevira_slumborn",
                            {
                                "asc_preset_override": (
                                    "maa_slumborn_sand_disks_karui_bs"
                                    if _maa_archetype_bucket(a_row).startswith("maa")
                                    else None
                                ),
                                "gs_override": {
                                    "boots_rune": "Legacy of Trampletoe",
                                    "use_cradle_of_blood": True,
                                },
                                "ss_override": {"Cyclone": [*_base_cyc_s[:4], "Sevira's Devotion"]},
                                "drop_travel": True,
                            },
                        ),
                        (
                            "cradle_legacy_sevira_slumborn_ac",
                            {
                                "asc_preset_override": (
                                    "maa_slumborn_sand_disks_karui_bs"
                                    if _maa_archetype_bucket(a_row).startswith("maa")
                                    else None
                                ),
                                "gs_override": {
                                    "boots_rune": "Legacy of Trampletoe",
                                    "use_cradle_of_blood": True,
                                },
                                "ss_override": {"Cyclone": [*_base_cyc_s[:4], "Sevira's Devotion"]},
                                "opt_override": {"use_ancestral_cry": True},
                                "drop_travel": True,
                            },
                        ),
                        (
                            "cradle_legacy_slumborn_blink_hob_vit2_fast1c",
                            {
                                "asc_preset_override": (
                                    "maa_slumborn_sand_disks_karui_bs"
                                    if _maa_archetype_bucket(a_row).startswith("maa")
                                    else None
                                ),
                                "sp_pre": "blink_hob_berserk_vit2",
                                "gs_override": {
                                    "amulet_mode": "rare_melee_spirit_attr",
                                    "boots_rune": "Legacy of Trampletoe",
                                    "use_cradle_of_blood": True,
                                },
                                "ss_override": {"Blink": ["Cooldown Recovery II"]},
                                "drop_travel": True,
                            },
                        ),
                        (
                            "cradle_legacy_slumborn_blink_hob_vit2_uhtred3c",
                            {
                                "asc_preset_override": (
                                    "maa_slumborn_sand_disks_karui_bs"
                                    if _maa_archetype_bucket(a_row).startswith("maa")
                                    else None
                                ),
                                "sp_pre": "blink_hob_berserk_vit2",
                                "gs_override": {
                                    "amulet_mode": "rare_melee_spirit_attr",
                                    "boots_rune": "Legacy of Trampletoe",
                                    "use_cradle_of_blood": True,
                                },
                                "ss_override": {"Blink": ["Uhtred's Constellation", "Cooldown Recovery II"]},
                                "drop_travel": True,
                            },
                        ),
                        (
                            "cradle_legacy_sevira_slumborn_blink_hob_vit2",
                            {
                                "asc_preset_override": (
                                    "maa_slumborn_sand_disks_karui_bs"
                                    if _maa_archetype_bucket(a_row).startswith("maa")
                                    else None
                                ),
                                "sp_pre": "blink_hob_berserk_vit2",
                                "gs_override": {
                                    "amulet_mode": "rare_melee_spirit_attr",
                                    "boots_rune": "Legacy of Trampletoe",
                                    "use_cradle_of_blood": True,
                                },
                                "ss_override": {
                                    "Cyclone": [*_base_cyc_s[:4], "Sevira's Devotion"],
                                    "Blink": ["Cooldown Recovery II"],
                                },
                                "drop_travel": True,
                            },
                        ),
                        (
                            "cradle_legacy_sevira_slumborn_blink_hot_vit2",
                            {
                                "asc_preset_override": (
                                    "maa_slumborn_sand_disks_karui_bs"
                                    if _maa_archetype_bucket(a_row).startswith("maa")
                                    else None
                                ),
                                "sp_pre": "blink_hot_berserk_vit2",
                                "gs_override": {
                                    "amulet_mode": "rare_melee_spirit_attr",
                                    "boots_rune": "Legacy of Trampletoe",
                                    "use_cradle_of_blood": True,
                                },
                                "ss_override": {
                                    "Cyclone": [*_base_cyc_s[:4], "Sevira's Devotion"],
                                    "Blink": ["Uhtred's Constellation", "Cooldown Recovery II"],
                                },
                                "drop_travel": True,
                            },
                        ),
                        (
                            "cradle_legacy_sevira_slumborn_portent_blink_mb",
                            {
                                "asc_preset_override": (
                                    "maa_slumborn_sand_disks_karui_bs"
                                    if _maa_archetype_bucket(a_row).startswith("maa")
                                    else None
                                ),
                                "sp_pre": "hob_berserk_vit2",
                                "gs_override": {
                                    "amulet_mode": "portent_blink",
                                    "boots_rune": "Legacy of Trampletoe",
                                    "use_cradle_of_blood": True,
                                },
                                "ss_override": {
                                    "Cyclone": [*_base_cyc_s[:4], "Sevira's Devotion"],
                                    "Blink": ["Uhtred's Constellation", "Cooldown Recovery II"],
                                },
                                "drop_travel": True,
                            },
                        ),
                        (
                            "headhunter_cradle",
                            {
                                "gs_override": {
                                    "belt_mode": "headhunter",
                                    "use_cradle_of_blood": True,
                                    "boots_rune": "Legacy of Trampletoe",
                                },
                                "sp_pre": "blink_hob",
                                "ss_override": {"Blink": ["Uhtred's Constellation", "Cooldown Recovery II"]},
                                "drop_travel": True,
                            },
                        ),
                        (
                            "headhunter_trample_legacy",
                            {
                                "gs_override": {"belt_mode": "headhunter", "boots_rune": "Legacy of Trampletoe"},
                                "drop_travel": True,
                            },
                        ),
                        (
                            "legacy_trampletoe_blink",
                            {
                                "gs_override": {"boots_rune": "Legacy of Trampletoe", "use_cradle_of_blood": True},
                                "sp_pre": "blink_berserk",
                                "drop_travel": True,
                            },
                        ),
                        (
                            "temporalis_blink",
                            {
                                "gs_override": {"body_mode": "temporalis", "use_cradle_of_blood": True},
                                "sp_pre": "blink_hob",
                                "drop_travel": True,
                            },
                        ),
                        (
                            "portent_blink_cradle",
                            {
                                "gs_override": {
                                    "amulet_mode": "portent_blink",
                                    "use_cradle_of_blood": True,
                                    "belt_mode": "headhunter",
                                },
                                "sp_pre": "hob_berserk_vit2",
                                "drop_travel": True,
                            },
                        ),
                        (
                            "lament_hob_blink",
                            {
                                "gs_override": {"amulet_mode": "lament_hob", "use_cradle_of_blood": True},
                                "sp_pre": "blink_berserk",
                                "drop_travel": True,
                            },
                        ),
                        (
                            "absent_coc_comet",
                            {
                                "gs_override": {"amulet_mode": "absent_coc", "use_cradle_of_blood": True},
                                "sp_pre": "blink_berserk",
                                "opt_override": {"use_coc_comet": True},
                                "drop_travel": True,
                            },
                        ),
                        (
                            "warlord_cuirass_hh",
                            {
                                "gs_override": {
                                    "body_mode": "warlord_cuirass",
                                    "belt_mode": "headhunter",
                                    "use_cradle_of_blood": True,
                                },
                                "drop_travel": True,
                            },
                        ),
                    ]
                )
            for _tlbl, _tkw in _tech_trials:
                _enqueue(f"{a_lbl}|tech={_tlbl}", _make_variant_payload(a_row, **_tkw), tmpl_row)
            # In Chase, also test Mageblood Quicksilver/Jade/Diamond/Res variants on top anchor (and with Blink!).
            if t == "chase" and str((a_row.get("gear_spec") or {}).get("belt_mode", "")).startswith("mageblood_"):
                for mb_m in (
                    "mageblood_crit_jade_res",
                    "mageblood_speed_jade_res",
                    "mageblood_crit_speed",
                    "mageblood_speed_res",
                    "mageblood_jade_stib_speed_res",
                    "mageblood_maxres_speed",
                    "mageblood_crit_res",
                ):
                    _enqueue(
                        f"{a_lbl}|belt={mb_m}",
                        _make_variant_payload(a_row, gs_override={"belt_mode": mb_m}),
                        tmpl_row,
                    )
                    _enqueue(
                        f"{a_lbl}|belt={mb_m}|sp=blink_berserk",
                        _make_variant_payload(
                            a_row, sp_pre="blink_berserk", gs_override={"belt_mode": mb_m}, drop_travel=True
                        ),
                        tmpl_row,
                    )

        # Open Late/Chase Eviscerate probe on non-refined MAA Phase-3 anchors (e.g. 2-socket budget Late anchors!)
        if (not is_refined) and _maa_archetype_bucket(a_row).startswith("maa"):
            _p3_cyc_ov = {"Cyclone": ["Burgeon II", "Close Combat II", "Momentum", "Rage III"]} if t == "late" else {}
            for _p3_ev_lbl, _p3_ev_sups in (
                ("hs_cc2_rf2_br2_r3", ["Heavy Swing", "Close Combat II", "Rageforged II", "Brutality II", "Rage III"]),
                ("hs_cc2_rf2_sc_r3", ["Heavy Swing", "Close Combat II", "Rageforged II", "Supercritical", "Rage III"]),
            ):
                _enqueue(
                    f"{a_lbl}|clr=eviscerate|ruin|{_p3_ev_lbl}",
                    _make_variant_payload(
                        a_row,
                        clear_skill_mode="eviscerate",
                        asc_preset_override="malice_ruin_karui_bs",
                        rot_override=_rot_variants[3][1],
                        ss_override={**_p3_cyc_ov, "Eviscerate": _p3_ev_sups},
                        drop_travel=True,
                    ),
                    tmpl_row,
                )
                _enqueue(
                    f"{a_lbl}|clr=eviscerate|ruin_sa|{_p3_ev_lbl}",
                    _make_variant_payload(
                        a_row,
                        clear_skill_mode="eviscerate",
                        asc_preset_override="malice_ruin_karui_bs",
                        rot_override=_rot_variants[3][1],
                        opt_override={"use_shock_and_awe": True},
                        ss_override={**_p3_cyc_ov, "Eviscerate": _p3_ev_sups},
                        drop_travel=True,
                    ),
                    tmpl_row,
                )

        # Targeted pure-Boss / pure-Clear checks on Knight & GB anchors (including Maraketh Standard, Daresso's Passion
        # on Liberator's Chariot, and bespoke Life/EHP-repaired trees so Knight & ALL 3 Warbands compete on a level field!).
        if _maa_archetype_bucket(a_row).startswith("knight"):
            _gbr_k = "Greater Body Rune" if t == "late" else "Perfect Body Rune"
            _k_life_gs = {
                "amulet_mode": "rare_melee_spirit_attr",
                "gloves_rune": _gbr_k,
                "boots_rune": _gbr_k,
                "belt_mode": "rare_heavy_armour_str" if t == "late" else "mageblood_crit_jade_res",
            }
            for k_ap in (
                "knight_banner_chariot_crusade_squire_smark_ezomyte",
                "knight_banner_chariot_crusade_squire_smark_kalguuran",
                "knight_banner_chariot_crusade_squire_smark_karui",
                "knight_banner_chariot_crusade_squire_smark_maraketh",
                "knight_banner_chariot_crusade_squire_smark_vaal",
                "knight_banner_chariot_crusade_surrounded_squire_smark_ezomyte",
                "knight_honourbound_banner_chariot_squire_smark_ezomyte",
                "knight_honourbound_oathsworn_chariot_squire_smark",
            ):
                if k_ap != str(a_row.get("asc_preset") or ""):
                    _enqueue(
                        f"{a_lbl}|asc={k_ap}",
                        _make_variant_payload(a_row, asc_preset_override=k_ap, rot_override=_rot_variants[3][1]),
                        tmpl_row,
                    )
                _k_sp = "hob_dfb_vit2" if "honourbound" in k_ap else "hob_berserk_vit2"
                _k_ch_s = (
                    ["Daresso's Passion", "Brutality I"]
                    if (t == "chase" or "honourbound" not in k_ap)
                    else ["Brutality I"]
                )
                _enqueue(
                    f"{a_lbl}|knight_rep={k_ap}",
                    _make_variant_payload(
                        a_row,
                        asc_preset_override=k_ap,
                        sp_pre=_k_sp,
                        gs_override=_k_life_gs,
                        ss_override={"Liberator's Chariot": _k_ch_s},
                        rot_override=_rot_variants[3][1],
                        drop_travel=True,
                    ),
                    tmpl_row,
                )

        # Giant's Blood DW 2H: test Gladiator's Prowess (`DualWieldOnly`, 1 Frenzy -> Blood + Sand Stance simultaneously!)
        if _maa_archetype_bucket(a_row).endswith("_gb"):
            _enqueue(
                f"{a_lbl}|tech=gladiators_prowess_dw",
                _make_variant_payload(a_row, opt_override={"use_gladiators_prowess": True}),
                tmpl_row,
            )

    # Bespoke Life/EHP/Sustain Tree Repair for Knight (`Duelist2`) & ALL 3 MAA Warbands (`Redblade`, `Brinerot`, `Mutewind`)
    # built cleanly from the top refined anchor using `TreeGraph` so Knight & Warbands are NEVER starved by MAA's Karui +200 Life!
    if anchors:
        _top_lbl, _top_row, _top_tmpl = anchors[0]
        _tg_rep = v4.TreeGraph("Duelist", ascendancy_id="Duelist1", asc_nodes=(), roots=[str(_top_row["root_node"])])

        def _shortest_path_rep(start_set: set[str], target_nid: str) -> list[str] | None:
            if target_nid in start_set:
                return []
            if target_nid not in _tg_rep.adj:
                return None
            q_r: deque[str] = deque([target_nid])
            par_r: dict[str, str | None] = {target_nid: None}
            while q_r:
                u_r = q_r.popleft()
                if u_r in start_set:
                    path_r: list[str] = []
                    cur_r = par_r[u_r]
                    while cur_r is not None:
                        path_r.append(cur_r)
                        cur_r = par_r[cur_r]
                    return path_r
                for v_r in _tg_rep.adj.get(u_r, ()):
                    if v_r not in par_r:
                        par_r[v_r] = u_r
                        q_r.append(v_r)
            return None

        def _build_repaired_tree(
            base_r: dict, target_pts: int, want_notables: Sequence[str]
        ) -> tuple[list[str], list[str]]:
            alloc_r = [str(n) for n in base_r["alloc_nodes"]]
            disc_r = {str(n) for n in (base_r.get("disconnected_nodes") or ())}
            ws1_r = {str(n) for n in (base_r.get("weapon_set_1_nodes") or ())}
            ws2_r = [str(n) for n in (base_r.get("weapon_set_2_nodes") or ())]
            jewels_r = {str(n) for n in (base_r.get("alloc_jewel_sockets") or ())}
            root_r = str(base_r["root_node"])
            pool_r = list(
                dict.fromkeys(
                    [n for n in alloc_r if n not in ws1_r and n not in disc_r] + [n for n in ws2_r if n not in disc_r]
                )
            )
            s_pool_r = set(pool_r) | {root_r}
            seen_r = {root_r}
            q_bfs = [root_r]
            while q_bfs:
                u_b = q_bfs.pop()
                for v_b in _tg_rep.adj.get(u_b, ()):
                    if v_b in s_pool_r and v_b not in seen_r:
                        seen_r.add(v_b)
                        q_bfs.append(v_b)
            keep_r = [n for n in pool_r if n in seen_r and n != root_r]
            keep_disc_r = [n for n in alloc_r if n in disc_r and n not in ws1_r and n not in set(ws2_r)]
            keep_set_r = set(keep_r)
            added_r: set[str] = set()
            for tgt_n in want_notables:
                path_n = _shortest_path_rep(keep_set_r | {root_r}, tgt_n)
                if path_n and len(path_n) <= 7:
                    for pn_i in path_n:
                        if pn_i not in keep_set_r and pn_i != root_r:
                            keep_r.append(pn_i)
                            keep_set_r.add(pn_i)
                            added_r.add(pn_i)
            keystones_r = {nid for nid, nd in _tg_rep.eff_nodes.items() if nd.get("isKeystone")}
            prot_r = {root_r} | jewels_r | added_r | keystones_r | set(_tg_rep.adj.get(root_r, ()))
            need_len_r = target_pts - len(keep_disc_r)
            while len(keep_r) > need_len_r:
                ks_r = set(keep_r) | {root_r}
                rem_ok = False
                for nid_r in reversed(keep_r):
                    if nid_r in prot_r:
                        continue
                    if sum(1 for nb_r in _tg_rep.adj.get(nid_r, ()) if nb_r in ks_r) == 1:
                        keep_r.remove(nid_r)
                        rem_ok = True
                        break
                if not rem_ok:
                    break
            return keep_r + keep_disc_r, keep_disc_r

        _base_pts = int(_top_row.get("point_budget") or (119 if t == "late" else 122))
        _k_alloc_rep, _k_disc_rep = _build_repaired_tree(
            _top_row, _base_pts - 1, ("53853", "35743", "44836", "62237", "47316", "7721")
        )
        _k_alloc_pbm, _k_disc_pbm = _build_repaired_tree(
            _top_row, _base_pts - 1, ("51749", "53853", "35743", "44836", "62237", "47316", "7721")
        )
        _k_alloc_light, _k_disc_light = _build_repaired_tree(_top_row, _base_pts - 1, ("47316", "7721", "53853"))
        _wb_alloc_rep, _wb_disc_rep = _build_repaired_tree(
            _top_row, _base_pts, ("53853", "35743", "44836", "62237", "47316", "7721")
        )
        _wb_alloc_pbm, _wb_disc_pbm = _build_repaired_tree(
            _top_row, _base_pts, ("51749", "53853", "35743", "44836", "62237", "47316", "7721")
        )
        _gbr_r = "Greater Body Rune" if t == "late" else "Perfect Body Rune"
        _gs_k_rare = {
            "amulet_mode": "rare_melee_spirit_attr",
            "gloves_rune": _gbr_r,
            "boots_rune": _gbr_r,
            "belt_mode": "rare_heavy_armour_str" if t == "late" else "mageblood_crit_jade_res",
        }
        _gs_k_rare_pbm = {
            **_gs_k_rare,
            "helm_mode": "rare_crit",
            "sustain_mode": "passive_bm",
            "boots_mode": "evasion_deflect",
            "ring2_mode": "rare",
        }
        _gs_k_hin = {
            "gloves_rune": _gbr_r,
            "boots_rune": _gbr_r,
            "belt_mode": "rare_heavy_armour_str" if t == "late" else "mageblood_crit_jade_res",
        }
        _gs_k_hin_pbm = {
            **_gs_k_hin,
            "helm_mode": "rare_crit",
            "sustain_mode": "passive_bm",
            "amulet_mode": "hinekora",
            "ring2_mode": "rare",
        }
        _gs_k_rare_late = {**_gs_k_rare, **({"ring2_mode": "rare"} if t == "late" else {})}
        # Enqueue bespoke repaired Knight variants (all Standards + Honourbound + Daresso's Passion Chariot + Glory skills!)
        for _klbl, _kap, _ka, _kd, _kgs, _ksp, _kss, _kopt in (
            (
                "ez_daresso_rarehelm_pbm",
                "knight_banner_chariot_crusade_squire_smark_ezomyte",
                _k_alloc_pbm,
                _k_disc_pbm,
                _gs_k_rare_pbm,
                "hob_berserk_vit2",
                {"Liberator's Chariot": ["Daresso's Passion", "Brutality I"]},
                None,
            ),
            (
                "maraketh_daresso_rarehelm_pbm",
                "knight_banner_chariot_crusade_squire_smark_maraketh",
                _k_alloc_pbm,
                _k_disc_pbm,
                _gs_k_rare_pbm,
                "hob_berserk_vit2",
                {"Liberator's Chariot": ["Daresso's Passion", "Brutality I"]},
                None,
            ),
            (
                "ez_daresso_rareamu",
                "knight_banner_chariot_crusade_squire_smark_ezomyte",
                _k_alloc_rep,
                _k_disc_rep,
                _gs_k_rare,
                "hob_berserk_vit2",
                {"Liberator's Chariot": ["Daresso's Passion", "Brutality I"]},
                None,
            ),
            (
                "ka_daresso_rareamu",
                "knight_banner_chariot_crusade_squire_smark_kalguuran",
                _k_alloc_rep,
                _k_disc_rep,
                _gs_k_rare,
                "hob_berserk_vit2",
                {"Liberator's Chariot": ["Daresso's Passion", "Brutality I"]},
                None,
            ),
            (
                "karui_daresso_rareamu",
                "knight_banner_chariot_crusade_squire_smark_karui",
                _k_alloc_rep,
                _k_disc_rep,
                _gs_k_rare,
                "hob_berserk_vit2",
                {"Liberator's Chariot": ["Daresso's Passion", "Brutality I"]},
                None,
            ),
            (
                "maraketh_daresso_rareamu",
                "knight_banner_chariot_crusade_squire_smark_maraketh",
                _k_alloc_rep,
                _k_disc_rep,
                _gs_k_rare,
                "hob_berserk_vit2",
                {"Liberator's Chariot": ["Daresso's Passion", "Brutality I"]},
                None,
            ),
            (
                "vaal_daresso_rareamu",
                "knight_banner_chariot_crusade_squire_smark_vaal",
                _k_alloc_rep,
                _k_disc_rep,
                _gs_k_rare,
                "hob_berserk_vit2",
                {"Liberator's Chariot": ["Daresso's Passion", "Brutality I"]},
                None,
            ),
            (
                "ez_daresso_glory_sa",
                "knight_banner_chariot_crusade_squire_smark_ezomyte",
                _k_alloc_rep,
                _k_disc_rep,
                _gs_k_rare,
                "hob_berserk_vit2",
                {"Liberator's Chariot": ["Daresso's Passion", "Brutality I"]},
                {"use_shock_and_awe": True},
            ),
            (
                "ez_daresso_glory_ros",
                "knight_banner_chariot_crusade_squire_smark_ezomyte",
                _k_alloc_rep,
                _k_disc_rep,
                _gs_k_rare,
                "hob_berserk_vit2",
                {"Liberator's Chariot": ["Daresso's Passion", "Brutality I"]},
                {"use_rain_of_steel": True},
            ),
            (
                "ez_hinekora_pbm",
                "knight_banner_chariot_crusade_squire_smark_ezomyte",
                _k_alloc_pbm,
                _k_disc_pbm,
                _gs_k_hin_pbm,
                "hob_wb_vit2",
                {"Liberator's Chariot": ["Brutality I"] if t == "late" else ["Daresso's Passion", "Brutality I"]},
                None,
            ),
            (
                "hb_oathsworn_hinekora_pbm",
                "knight_honourbound_oathsworn_chariot_squire_smark",
                _k_alloc_pbm,
                _k_disc_pbm,
                _gs_k_hin_pbm,
                "hob_wb_vit2" if t == "late" else "hob_dfb_vit2",
                {"Liberator's Chariot": ["Brutality I"] if t == "late" else ["Daresso's Passion", "Brutality I"]},
                None,
            ),
            (
                "ez_daresso_hinekora",
                "knight_banner_chariot_crusade_squire_smark_ezomyte",
                _k_alloc_light,
                _k_disc_light,
                _gs_k_hin,
                "hob_berserk_vit2",
                {"Liberator's Chariot": ["Brutality I"] if t == "late" else ["Daresso's Passion", "Brutality I"]},
                None,
            ),
            (
                "maraketh_daresso_hinekora",
                "knight_banner_chariot_crusade_squire_smark_maraketh",
                _k_alloc_light,
                _k_disc_light,
                _gs_k_hin,
                "hob_berserk_vit2",
                {"Liberator's Chariot": ["Brutality I"] if t == "late" else ["Daresso's Passion", "Brutality I"]},
                None,
            ),
            (
                "hb_oathsworn_rep",
                "knight_honourbound_oathsworn_chariot_squire_smark",
                _k_alloc_rep,
                _k_disc_rep,
                _gs_k_rare_late,
                "hob_berserk_vit2" if t == "late" else "hob_dfb_vit2",
                {"Liberator's Chariot": ["Brutality I"] if t == "late" else ["Daresso's Passion", "Brutality I"]},
                None,
            ),
            (
                "hb_ezomyte_rep",
                "knight_honourbound_banner_chariot_squire_smark_ezomyte",
                _k_alloc_rep,
                _k_disc_rep,
                _gs_k_rare_late,
                "hob_berserk_vit2" if t == "late" else "hob_dfb_vit2",
                {"Liberator's Chariot": ["Brutality I"] if t == "late" else ["Daresso's Passion", "Brutality I"]},
                None,
            ),
            (
                "hb_oathsworn_rarehelm_pbm",
                "knight_honourbound_oathsworn_chariot_squire_smark",
                _k_alloc_pbm,
                _k_disc_pbm,
                _gs_k_rare_pbm,
                "hob_berserk_vit2" if t == "late" else "hob_dfb_vit2",
                {"Liberator's Chariot": ["Brutality I"] if t == "late" else ["Daresso's Passion", "Brutality I"]},
                None,
            ),
            (
                "hb_ezomyte_rarehelm_pbm",
                "knight_honourbound_banner_chariot_squire_smark_ezomyte",
                _k_alloc_pbm,
                _k_disc_pbm,
                _gs_k_rare_pbm,
                "hob_berserk_vit2" if t == "late" else "hob_dfb_vit2",
                {"Liberator's Chariot": ["Brutality I"] if t == "late" else ["Daresso's Passion", "Brutality I"]},
                None,
            ),
        ):
            _pk = _make_variant_payload(
                _top_row,
                asc_preset_override=_kap,
                sp_pre=_ksp,
                gs_override=({**_kgs, "weapon_runes": "iron_iron", "special_variants": ()} if t == "late" else _kgs),
                ss_override=(
                    {
                        **(_kss or {}),
                        "Worldcutter": [
                            "Combo Finisher II",
                            "Burgeon II",
                            "Close Combat II",
                            "Rageforged II",
                            "Heavy Swing",
                        ],
                    }
                    if t == "late"
                    else _kss
                ),
                opt_override=_kopt,
                rot_override=_rot_variants[3][1],
                anoint_override=("Hale Heart" if t == "late" else None),
                clear_skill_mode="cyclone",
                drop_travel=True,
            )
            _pk["alloc_nodes"] = list(_ka)
            _pk["disconnected_nodes"] = list(_kd)
            _pk["weapon_set_1_nodes"] = []
            _pk["weapon_set_2_nodes"] = []
            if t == "late":
                # Keep Late bespoke Knight probes cleanly inside the 15d known cap with affordable 2-mod Ruby jewels!
                _k_socks = sorted(
                    (n for n in _ka if tg.eff_nodes.get(str(n), {}).get("isJewelSocket")),
                    key=int,
                )
                if _k_socks:
                    _k_pool = je.load_standard_rare_jewel_pool()["Ruby"]
                    _k_aoe_sp = _k_pool[je.canonical_rare_jewel_stat_key("inc_aoe")]
                    _k_mr_sp = _k_pool[je.canonical_rare_jewel_stat_key("max_rage")]
                    _k_aoe_v = TOH.realistic_roll_value(_k_aoe_sp.min_val, _k_aoe_sp.max_val, t, step=1.0)
                    _k_mr_v = TOH.realistic_roll_value(_k_mr_sp.min_val, _k_mr_sp.max_val, t, step=1.0)
                    _k_aoe_m = je.RareJewelMod(
                        "inc_aoe", _k_aoe_v, "prefix", v4.compute_rare_mod_roll_quality("Ruby", "inc_aoe", _k_aoe_v)
                    )
                    _k_mr_m = je.RareJewelMod(
                        "max_rage", _k_mr_v, "prefix", v4.compute_rare_mod_roll_quality("Ruby", "max_rage", _k_mr_v)
                    )
                    _pk["jewel_summary"] = {
                        "jewels": [
                            v4.serialize_jewel(je.StandardRareJewel("Ruby", str(_ks), (_k_aoe_m, _k_mr_m)))
                            for _ks in _k_socks
                        ]
                    }
            _enqueue(f"{_top_lbl}|bespoke_knight={_klbl}", _pk, _top_tmpl)

        # Enqueue bespoke Life/EHP-repaired Warbands (Redblade, Brinerot, Mutewind) with dedicated Set III thrown sword!
        def _late_2mod_ruby_js(alloc_nodes_in: Sequence[str]) -> dict | None:
            if t != "late":
                return None
            _socks_r = sorted(
                (n for n in alloc_nodes_in if tg.eff_nodes.get(str(n), {}).get("isJewelSocket")),
                key=int,
            )
            if not _socks_r:
                return None
            _rpool = je.load_standard_rare_jewel_pool()["Ruby"]
            _aoe_sp = _rpool[je.canonical_rare_jewel_stat_key("inc_aoe")]
            _mr_sp = _rpool[je.canonical_rare_jewel_stat_key("max_rage")]
            _aoe_v = TOH.realistic_roll_value(_aoe_sp.min_val, _aoe_sp.max_val, t, step=1.0)
            _mr_v = TOH.realistic_roll_value(_mr_sp.min_val, _mr_sp.max_val, t, step=1.0)
            _aoe_m = je.RareJewelMod(
                "inc_aoe", _aoe_v, "prefix", v4.compute_rare_mod_roll_quality("Ruby", "inc_aoe", _aoe_v)
            )
            _mr_m = je.RareJewelMod(
                "max_rage", _mr_v, "prefix", v4.compute_rare_mod_roll_quality("Ruby", "max_rage", _mr_v)
            )
            return {
                "jewels": [
                    v4.serialize_jewel(je.StandardRareJewel("Ruby", str(_s), (_aoe_m, _mr_m))) for _s in _socks_r
                ]
            }

        _late_wc_5s = ["Combo Finisher II", "Burgeon II", "Close Combat II", "Rageforged II", "Heavy Swing"]
        for _wblbl, _wbap in (
            ("redblade_rep", "maa_redblade_warband_malice"),
            ("brinerot_rep", "maa_brinerot_warband_malice"),
            ("mutewind_rep", "maa_mutewind_warband_malice"),
            ("mutewind_mtn_rep", "maa_mutewind_warband_mountain"),
        ):
            _pwb = _make_variant_payload(
                _top_row,
                asc_preset_override=_wbap,
                sp_pre="hob_berserk_vit2",
                gs_override={**_gs_k_rare_late, "ws3_warband_sword_base": "Greatsword"},
                rot_override=_rot_variants[3][1],
                clear_skill_mode="cyclone",
                drop_travel=True,
            )
            _pwb["alloc_nodes"] = list(_wb_alloc_rep)
            _pwb["disconnected_nodes"] = list(_wb_disc_rep)
            _pwb["weapon_set_1_nodes"] = []
            _pwb["weapon_set_2_nodes"] = []
            _enqueue(f"{_top_lbl}|bespoke_warband={_wblbl}", _pwb, _top_tmpl)
            # Rare-Helm + passive Blood Magic + Hinekora Warband variant keeps Life >= 3050 & EHP >= 14k within 9 slots.
            _pwb_pbm = _make_variant_payload(
                _top_row,
                asc_preset_override=_wbap,
                sp_pre="hob_wb_vit2" if t == "late" else "hob_berserk_vit2",
                gs_override={
                    **_gs_k_hin_pbm,
                    "ws3_warband_sword_base": "Greatsword",
                    **({"weapon_runes": "iron_iron", "special_variants": ()} if t == "late" else {}),
                },
                ss_override=({"Worldcutter": _late_wc_5s} if t == "late" else None),
                rot_override=_rot_variants[3][1],
                anoint_override=("Hale Heart" if t == "late" else None),
                clear_skill_mode="cyclone",
                drop_travel=True,
            )
            _pwb_pbm["alloc_nodes"] = list(_wb_alloc_pbm)
            _pwb_pbm["disconnected_nodes"] = list(_wb_disc_pbm)
            _pwb_pbm["weapon_set_1_nodes"] = []
            _pwb_pbm["weapon_set_2_nodes"] = []
            _wb_js = _late_2mod_ruby_js(_wb_alloc_pbm)
            if _wb_js is not None:
                _pwb_pbm["jewel_summary"] = _wb_js
            _enqueue(f"{_top_lbl}|bespoke_warband={_wblbl}_pbm", _pwb_pbm, _top_tmpl)
        # Also enqueue Late budget-friendly Seething Metal + Rain of Steel / Blade Plunge / Fangs of Agnar / Greentusk
        # on the repaired Rare-Amulet tree (saves Hinekora's + rune cost so every skill passes Late's 15d known cap!).
        _late_4sup_sm = ["Multishot II", "Brutality II", "Cooldown Recovery II", "Heft"]
        _late_4sup_ros = ["Close Combat II", "Brutality II", "Magnified Area II", "Heavy Swing"]
        _late_4sup_bp = ["Close Combat II", "Brutality II", "Magnified Area II", "Heavy Swing"]
        _late_4sup_foa = ["Elemental Armament II", "Close Combat II", "Magnified Area II", "Heavy Swing"]
        for _sklbl, _skkw in (
            (
                "seething_ros_budget",
                {
                    "clear_skill_mode": "cyclone",
                    "sp_pre": "seething_hob_berserk_vit2",
                    "gs_override": _gs_k_rare_late,
                    "opt_override": {"use_rain_of_steel": True, "use_blood_rage": False, "use_slicing_winds": False},
                    "ss_override": {"Seething Metal": _late_4sup_sm, "Rain of Steel": _late_4sup_ros}
                    if t == "late"
                    else None,
                    "drop_travel": True,
                },
            ),
            (
                "seething_be_budget",
                {
                    "clear_skill_mode": "cyclone",
                    "sp_pre": "seething_hob_berserk_vit2",
                    "gs_override": _gs_k_rare_late,
                    "opt_override": {"use_blood_rage": False, "use_slicing_winds": False},
                    "ss_override": {
                        "Cyclone": ["Magnified Area II", "Momentum", "Burgeon II", "Rage III", "Blade Eruption"],
                        **({"Seething Metal": _late_4sup_sm} if t == "late" else {}),
                    },
                    "drop_travel": True,
                },
            ),
            (
                "rain_of_steel_supp_budget",
                {
                    "gs_override": _gs_k_rare_late,
                    "opt_override": {"use_rain_of_steel": True},
                    "ss_override": {"Rain of Steel": _late_4sup_ros} if t == "late" else None,
                    "drop_travel": True,
                },
            ),
            (
                "blade_plunge_budget",
                {
                    "clear_skill_mode": "blade_plunge",
                    "gs_override": _gs_k_rare_late,
                    "ss_override": {"Blade Plunge": _late_4sup_bp} if t == "late" else None,
                    "drop_travel": True,
                },
            ),
            (
                "rain_of_steel_clear_budget",
                {
                    "clear_skill_mode": "rain_of_steel",
                    "gs_override": _gs_k_rare_late,
                    "ss_override": {"Rain of Steel": _late_4sup_ros} if t == "late" else None,
                    "drop_travel": True,
                },
            ),
            (
                "fangs_agnar_ws1_budget",
                {
                    "clear_skill_mode": "fangs_of_agnar",
                    "gs_override": {
                        **_gs_k_rare_late,
                        "ws1_sword_base": "Agnar",
                        **({"weapon_runes": "iron_iron"} if t == "late" else {}),
                    },
                    "ss_override": {"Fangs of Agnar": _late_4sup_foa} if t == "late" else None,
                    "drop_travel": True,
                },
            ),
            (
                "infernal_step_budget",
                {
                    "clear_skill_mode": "infernal_step",
                    "asc_preset_override": "malice_ruin_vaal_bs",
                    "sp_pre": "hoa_berserk_vit2",
                    "gs_override": {**_gs_k_rare_late, "ws1_sword_base": "Oro's Sacrifice"},
                    "ss_override": {
                        **(
                            {"Cyclone": ["Burgeon II", "Close Combat II", "Momentum", "Rage III"]}
                            if t == "late"
                            else {}
                        ),
                        "Infernal Step": [
                            "Elemental Armament II",
                            "Close Combat II",
                            "Volcanic Eruption",
                            "Rageforged II",
                            "Rage III",
                        ],
                    },
                    "drop_travel": True,
                },
            ),
            (
                "ws3_greentusk_budget",
                {"gs_override": {**_gs_k_rare_late, "use_ws3_greentusk": True}, "drop_travel": True},
            ),
            (
                "ws3_greentusk_eviscerate_budget",
                {
                    "clear_skill_mode": "eviscerate",
                    "asc_preset_override": "malice_ruin_karui_bs",
                    "gs_override": {**_gs_k_rare_late, "use_ws3_greentusk": True},
                    "ss_override": {
                        **(
                            {"Cyclone": ["Burgeon II", "Close Combat II", "Momentum", "Rage III"]}
                            if t == "late"
                            else {}
                        ),
                        "Eviscerate": [
                            "Heavy Swing",
                            "Close Combat II",
                            "Rageforged II",
                            "Supercritical",
                            "Rage III",
                        ],
                    },
                    "drop_travel": True,
                },
            ),
            (
                "the_taming_budget",
                {
                    "sp_pre": "hob_berserk_vit2",
                    "gs_override": {**_gs_k_rare, "ring2_mode": "the_taming", "use_ws3_greentusk": False},
                    "fit_skill_slots": True,
                    "drop_travel": True,
                },
            ),
            (
                "wake_destruction_budget",
                {
                    "sp_pre": "hob_berserk_vit2",
                    "gs_override": {**_gs_k_rare_late, "boots_mode": "wake_of_destruction", "use_ws3_greentusk": False},
                    "fit_skill_slots": True,
                    "drop_travel": True,
                },
            ),
            (
                "coming_calamity_budget",
                {
                    "sp_pre": "hob_berserk_vit2",
                    "gs_override": {**_gs_k_rare_late, "body_mode": "coming_calamity", "use_ws3_greentusk": False},
                    "fit_skill_slots": True,
                    "drop_travel": True,
                },
            ),
        ):
            _psk = _make_variant_payload(_top_row, **_skkw)
            # Preserve `_top_row`'s refined Late/Chase tree and WS1/WS2 split (NEVER wipe down to an unoptimized seed!)
            _enqueue(f"{_top_lbl}|bespoke_skill={_sklbl}", _psk, _top_tmpl)
            if (t == "late" and _sklbl not in ("coming_calamity_budget", "wake_destruction_budget")) or (
                t == "chase" and _sklbl in ("the_taming_budget", "wake_destruction_budget", "infernal_step_budget")
            ):
                _sk_gs_base = dict(_skkw.get("gs_override") or {})
                _sk_pbm_kw = {
                    **_skkw,
                    **(
                        {
                            "clear_skill_mode": "cyclone",
                            "anoint_override": "Hale Heart",
                            "opt_override": {"use_slicing_winds": False},
                            "ss_override": {"Worldcutter": _late_wc_5s},
                        }
                        if (t == "late" and _sklbl == "the_taming_budget")
                        else {}
                    ),
                    "gs_override": {
                        **_gs_k_rare_pbm,
                        **_sk_gs_base,
                        **({"weapon_runes": "iron_iron", "special_variants": ()} if t == "late" else {}),
                        "helm_mode": "rare_crit",
                        "sustain_mode": "passive_bm",
                    },
                }
                _psk_pbm = _make_variant_payload(_top_row, **_sk_pbm_kw)
                _psk_pbm["alloc_nodes"] = list(_wb_alloc_pbm)
                _psk_pbm["disconnected_nodes"] = list(_wb_disc_pbm)
                _psk_pbm["weapon_set_1_nodes"] = []
                _psk_pbm["weapon_set_2_nodes"] = []
                if t == "late" and _sklbl == "the_taming_budget":
                    _tam_js = _late_2mod_ruby_js(_wb_alloc_pbm)
                    if _tam_js is not None:
                        _psk_pbm["jewel_summary"] = _tam_js
                        _psk_pbm["alloc_jewel_sockets"] = [
                            str(j["socket_nid"]) for j in _tam_js["jewels"] if j.get("socket_nid")
                        ]
                _enqueue(f"{_top_lbl}|bespoke_skill={_sklbl}_pbm", _psk_pbm, _top_tmpl)

    eval_outs = list(pool.map(_worker_maa_fun_comfort_eval, tasks, chunksize=4)) if tasks else []

    all_records_for_ref: list[dict[str, object]] = list(pass1_ref_rows)
    fc_candidates: list[tuple[dict, bool, str]] = []
    fc_candidates_nomargin: list[tuple[dict, bool, str]] = []
    tmpl_by_label: dict[str, dict] = {}
    ledger_by_label: dict[str, dict] = {}
    res_by_label: dict[str, tuple[dict, bool]] = {}
    bucket_cov: dict[str, dict[str, object]] = {
        bk: {"attempted": 0, "accepted": 0, "rejected": 0, "reasons": Counter()} for bk in _MAA_ARCHETYPE_BUCKETS
    }

    def _absorb(outs: Sequence[tuple[int, dict | None, dict | None, str]]) -> None:
        for idx, r_out, ledger, err_msg in outs:
            lbl, tmpl_row, bkt = task_meta[idx]
            if bkt not in bucket_cov:
                bucket_cov[bkt] = {"attempted": 0, "accepted": 0, "rejected": 0, "reasons": Counter()}
            b_entry = bucket_cov[bkt]
            b_entry["attempted"] = int(b_entry["attempted"]) + 1  # type: ignore[arg-type]
            if r_out is None or ledger is None:
                b_entry["rejected"] = int(b_entry["rejected"]) + 1  # type: ignore[arg-type]
                b_entry["reasons"][_maa_fc_rejection_reason(t, None, None, err_msg, use_search_margin=False)] += 1  # type: ignore[index]
                continue
            # Set I (WS1) must also clear the PoB2 TotalEHP floor (`_ws1_ehp_search_est`): with the search margin for
            # selection, without it for `DamageOptimumRef` eligibility.
            ws1_sel_est, ws1_ref_est = r_out.pop("_ws1_ehp_search_est", (0.0, 0.0))
            ok_ws1_sel = meets_pob_ehp_threshold(t, float(ws1_sel_est))
            ok_ref = meets_pob_ehp_threshold(t, float(ws1_ref_est)) and _is_maa_fc_hard_ok(
                t, r_out, ledger, use_search_margin=False
            )
            ok_sel = ok_ws1_sel and _is_maa_fc_hard_ok(t, r_out, ledger, use_search_margin=True)
            if ok_ref:
                b_entry["accepted"] = int(b_entry["accepted"]) + 1  # type: ignore[arg-type]
                all_records_for_ref.append(_compact_pass1_dps_row(r_out, lbl))
            else:
                b_entry["rejected"] = int(b_entry["rejected"]) + 1  # type: ignore[arg-type]
                b_entry["reasons"][_maa_fc_rejection_reason(t, r_out, ledger, "", use_search_margin=False)] += 1  # type: ignore[index]
            fc_candidates.append((r_out, ok_sel, lbl))
            fc_candidates_nomargin.append((r_out, ok_ref, lbl))
            tmpl_by_label[lbl] = tmpl_row
            ledger_by_label[lbl] = ledger
            res_by_label[lbl] = (r_out, ok_ref)

    _absorb(eval_outs)

    # Pass-2 round 2 (needs round-1 results):
    # (a) every verified-priced anoint on the best legal pure-Clear probes, so `opt_clear` is an honest optimum
    #     (e.g. Chase Deep Trance + Prism of Belief +3 Cyclone + Close Combat II/Rageforged II/Momentum/Burgeon II/Rage III);
    # (b) single-slot Cyclone polish (e.g. Mobility -> Rageforged II) on the top fun-gate candidates that clear the
    #     boss floors, so the comfort pick can also clear the strengthened clear floor.
    payload_by_label = {task_meta[i][0]: tasks[i][2] for i in range(len(tasks))}
    n_round1 = len(tasks)
    # Every legal candidate counts (a pure-Clear probe identical to its anchor is deduped into `|orig`).
    pure_ok = [
        (float((r_c.get("clearing") or {}).get("clear_dps") or 0.0), lbl_c)
        for r_c, ok_c, lbl_c in fc_candidates_nomargin
        if ok_c
    ]
    best_pc_by_anchor: dict[str, tuple[float, str]] = {}
    for clr_c, lbl_c in pure_ok:
        anc = lbl_c.split("|", 1)[0]
        best_pc_by_anchor[anc] = max(best_pc_by_anchor.get(anc, (-1.0, "")), (clr_c, lbl_c))
    # Best-Clear legal candidate of each of the top 2 anchors (clear ties between anchors are common).
    for _clr_c, best_pc_lbl in sorted(best_pc_by_anchor.values(), reverse=True)[:2]:
        pc_payload = payload_by_label[best_pc_lbl]
        for an_nm in _clear_probe_anoint_names(pc_payload):
            _enqueue(
                f"{best_pc_lbl}|anoint_sweep={an_nm}",
                _make_variant_payload(pc_payload, anoint_override=an_nm),
                tmpl_by_label[best_pc_lbl],
            )
    # Also sweep top Boss anoints (`Honed Blade`, `Battle Trance`, `Deep Trance`) on top EXP-boss legal candidate
    # so `opt_boss_std` and `opt_boss_exp` never miss a stronger legal anoint.
    boss_ok = [
        (float(((r_c.get("offense") or {}).get("exp") or {}).get("eff_dps_32m") or 0.0), lbl_c)
        for r_c, ok_c, lbl_c in fc_candidates_nomargin
        if ok_c
    ]
    if boss_ok:
        _, best_b_lbl = max(boss_ok)
        b_payload = payload_by_label[best_b_lbl]
        for an_nm in ("Honed Blade", "Battle Trance", "Deep Trance"):
            _enqueue(
                f"{best_b_lbl}|boss_anoint_sweep={an_nm}",
                _make_variant_payload(b_payload, anoint_override=an_nm),
                tmpl_by_label[best_b_lbl],
            )
    n_anoint_sweep = len(tasks) - n_round1
    if all_records_for_ref:
        _prov_ref, _prov_meta = build_maa_damage_optimum_ref(
            t, all_records_for_ref, threshold_frac=fc.MIN_DAMAGE_FLOOR_FRAC
        )
        _thr = float(_prov_ref.threshold_frac)
        polish_seeds: list[tuple[float, str, list[str]]] = []
        for r_c, ok_c, lbl_c in fc_candidates_nomargin:
            if not ok_c or str(r_c.get("clear_skill_mode") or "cyclone") != "cyclone":
                continue
            off_c = r_c.get("offense") or {}
            if float(off_c["std"]["eff_dps_32m"]) < _thr * float(_prov_meta["opt_boss_std"]):
                continue
            if float(off_c["exp"]["eff_dps_32m"]) < _thr * float(_prov_meta["opt_boss_exp"]):
                continue
            bd_c = fc.compute_fun_comfort_score(extract_maa_fun_comfort_metrics(r_c, t), _prov_ref)
            if bd_c["passes_fun_gate"] < 0.5:
                continue
            polish_seeds.append(
                (float(bd_c["total"] - bd_c["dps_tiebreak"]), lbl_c, list(r_c.get("cyc_supports") or ()))
            )
        polish_seeds.sort(key=lambda x: (-x[0], x[1]))
        for _sc, lbl_c, bar_c in polish_seeds[:_CYC_POLISH_SEEDS]:
            for sw_lbl, sw_bar in _cyc_single_slot_polish(bar_c):
                _enqueue(
                    f"{lbl_c}|cyc_polish={sw_lbl}",
                    _make_variant_payload(payload_by_label[lbl_c], ss_override={"Cyclone": sw_bar}),
                    tmpl_by_label[lbl_c],
                )
        # Also polish top Eviscerate candidates across all legal 5L Eviscerate bars (incl. Perpetual Charge / Brutality II)
        # so Eviscerate clear_ref and fun winners are strictly locally optimal across 5L supports!
        _ev_polish_bars: tuple[tuple[str, list[str]], ...] = (
            ("hs_cc2_rf2_sc_r3", ["Heavy Swing", "Close Combat II", "Rageforged II", "Supercritical", "Rage III"]),
            ("hs_cc2_rf2_br2_r3", ["Heavy Swing", "Close Combat II", "Rageforged II", "Brutality II", "Rage III"]),
            (
                "hs_cc2_rf2_br2_pc",
                ["Heavy Swing", "Close Combat II", "Rageforged II", "Brutality II", "Perpetual Charge"],
            ),
            ("hs_cc2_br2_pc_r3", ["Heavy Swing", "Close Combat II", "Brutality II", "Perpetual Charge", "Rage III"]),
            ("hs_cc2_sc_pc_r3", ["Heavy Swing", "Close Combat II", "Supercritical", "Perpetual Charge", "Rage III"]),
            (
                "hs_cc2_rf2_sc_pc",
                ["Heavy Swing", "Close Combat II", "Rageforged II", "Supercritical", "Perpetual Charge"],
            ),
            ("hs_cc2_heft_br2_pc", ["Heavy Swing", "Close Combat II", "Heft", "Brutality II", "Perpetual Charge"]),
            ("hs_cc2_rf2_br2_heft", ["Heavy Swing", "Close Combat II", "Rageforged II", "Brutality II", "Heft"]),
            ("hs_cc2_rf2_heft_pc", ["Heavy Swing", "Close Combat II", "Rageforged II", "Heft", "Perpetual Charge"]),
            (
                "hs_cc2_rf2_heft_hc",
                ["Heavy Swing", "Close Combat II", "Rageforged II", "Heft", "Heightened Charges"],
            ),
            (
                "hs_cc2_br2_hc_r3",
                ["Heavy Swing", "Close Combat II", "Brutality II", "Heightened Charges", "Rage III"],
            ),
            (
                "hs_cc2_pc_hc_r3",
                ["Heavy Swing", "Close Combat II", "Perpetual Charge", "Heightened Charges", "Rage III"],
            ),
            (
                "hs_cc2_rf2_br2_hc",
                ["Heightened Charges", "Heavy Swing", "Close Combat II", "Rageforged II", "Brutality II"],
            ),
            (
                "hs_cc2_br2_vamp_r3",
                ["Heavy Swing", "Close Combat II", "Brutality II", "Vampirism", "Rage III"],
            ),
            (
                "hs_cc2_pc_vamp_r3",
                ["Heavy Swing", "Close Combat II", "Perpetual Charge", "Vampirism", "Rage III"],
            ),
            (
                "hs_cc2_hc_vamp_r3",
                ["Heavy Swing", "Close Combat II", "Heightened Charges", "Vampirism", "Rage III"],
            ),
            (
                "hs_cc2_pc_bc_r3",
                ["Heavy Swing", "Close Combat II", "Perpetual Charge", "Blazing Critical", "Rage III"],
            ),
            (
                "hs_atalui_hc_vamp_rf2",
                ["Atalui's Bloodletting", "Heavy Swing", "Heightened Charges", "Vampirism", "Rageforged II"],
            ),
        )
        _ev_polish_seeds: list[tuple[float, str]] = []
        _ev_comfort_seeds: list[tuple[float, str]] = []
        for r_c, ok_c, lbl_c in fc_candidates_nomargin:
            if not ok_c or str(r_c.get("clear_skill_mode") or "cyclone") != "eviscerate":
                continue
            _clr_v = float((r_c.get("clearing") or {}).get("clear_dps", 0.0))
            _ev_polish_seeds.append((_clr_v, lbl_c))
            off_c = r_c.get("offense") or {}
            if float(off_c["std"]["eff_dps_32m"]) >= _thr * float(_prov_meta["opt_boss_std"]) and float(
                off_c["exp"]["eff_dps_32m"]
            ) >= _thr * float(_prov_meta["opt_boss_exp"]):
                bd_ev = fc.compute_fun_comfort_score(extract_maa_fun_comfort_metrics(r_c, t), _prov_ref)
                if bd_ev["passes_fun_gate"] >= 0.5:
                    _ev_comfort_seeds.append((_clr_v, lbl_c))
        _ev_polish_seeds.sort(key=lambda x: (-x[0], x[1]))
        _ev_comfort_seeds.sort(key=lambda x: (-x[0], x[1]))
        _ev_polish_chosen: list[str] = []
        for _, _lbl_ev in _ev_polish_seeds[:3] + _ev_comfort_seeds[:3]:
            if _lbl_ev not in _ev_polish_chosen:
                _ev_polish_chosen.append(_lbl_ev)
        _rd_rage3_bar = ["Rapid Attacks II", "Momentum", "Rage III", "Heft", "Close Combat II"]
        for lbl_ev in _ev_polish_chosen:
            for _ep_lbl, _ep_bar in _ev_polish_bars:
                _enqueue(
                    f"{lbl_ev}|ev_polish={_ep_lbl}",
                    _make_variant_payload(
                        payload_by_label[lbl_ev], ss_override={"Eviscerate": _ep_bar}, drop_travel=True
                    ),
                    tmpl_by_label[lbl_ev],
                )
                if "Rage III" not in _ep_bar:
                    _enqueue(
                        f"{lbl_ev}|ev_rd_r3_polish={_ep_lbl}",
                        _make_variant_payload(
                            payload_by_label[lbl_ev],
                            ss_override={"Eviscerate": _ep_bar, "Rending Dash": _rd_rage3_bar},
                            drop_travel=True,
                        ),
                        tmpl_by_label[lbl_ev],
                    )
        for _, lbl_ev_fc in _ev_comfort_seeds[:3]:
            for an_nm in (
                "Stylebender",
                "Shatter Palm",
                "Deep Trance",
                "Honed Blade",
                "Battle Trance",
                "Concussive Attack",
                "Temporal Mastery",
                "Fervour",
            ):
                _enqueue(
                    f"{lbl_ev_fc}|ev_anoint_polish={an_nm}",
                    _make_variant_payload(payload_by_label[lbl_ev_fc], anoint_override=an_nm),
                    tmpl_by_label[lbl_ev_fc],
                )
        # Also polish Worldcutter & Sandblast supports with Priority-1 Lineage candidates
        # (Zerphi's Infamy & Uruk's Smelting) on top fun_comfort and boss-DPS seeds so
        # refined_incumbent and top Eviscerate/Cyclone finalists compete honestly with the
        # full Lineage pool (respecting Limit: 1 Lineage uniqueness & Late budget caps!).
        _lin_fc_seeds: list[tuple[int, int, float, str]] = []
        _lin_boss_seeds: list[tuple[float, str]] = []
        for r_c, ok_c, lbl_c in fc_candidates_nomargin:
            if not ok_c:
                continue
            off_c = r_c.get("offense") or {}
            bd_c = fc.compute_fun_comfort_score(extract_maa_fun_comfort_metrics(r_c, t), _prov_ref)
            _lin_fc_seeds.append(
                (
                    1 if bd_c["passes_floor"] >= 0.5 else 0,
                    1 if bd_c["passes_fun_gate"] >= 0.5 else 0,
                    float(bd_c["total"]),
                    lbl_c,
                )
            )
            _lin_boss_seeds.append((float(off_c["std"]["eff_dps_32m"]) + float(off_c["exp"]["eff_dps_32m"]), lbl_c))
        _lin_fc_seeds.sort(key=lambda x: (-x[0], -x[1], -x[2], x[3]))
        _lin_boss_seeds.sort(key=lambda x: (-x[0], x[1]))
        _lin_seed_labels: list[str] = []
        for _lbl_cand in [x[3] for x in _lin_fc_seeds[:6]] + [x[1] for x in _lin_boss_seeds[:2]]:
            if _lbl_cand not in _lin_seed_labels:
                _lin_seed_labels.append(_lbl_cand)
        for lbl_lin in _lin_seed_labels:
            p_lin = payload_by_label[lbl_lin]
            ss_lin = p_lin.get("searched_supports") or {}
            used_lin_by_skill = {sk: set(sups) for sk, sups in ss_lin.items() if isinstance(sups, list)}
            rf_lin = (p_lin.get("manual_actions") or {}).get("rotation_flags") or {}
            use_sb_lin = bool(rf_lin.get("use_sandblast", True))
            has_ab_src = float(p_lin.get("armour_break_phys_pct", 0.0)) > 0.0
            lin_cands = (
                ("Zerphi's Infamy", "zerphi"),
                ("Meginord's Pride", "meginord"),
            ) + ((("Uruk's Smelting", "uruk"),) if has_ab_src else ())
            for lin_gem, lin_tag in lin_cands:
                # Respect Limit: 1 Lineage across the whole build — skip if already socketed on another skill.
                owners = [sk for sk, sups in used_lin_by_skill.items() if lin_gem in sups]
                if lin_gem == "Meginord's Pride":
                    target_skills = ["Worldcutter", "Rending Dash"] + (
                        ["Bloodied Blade"] if bool(rf_lin.get("use_bloodied_blade", True)) else []
                    )
                else:
                    target_skills = ["Worldcutter"] + (["Sandblast"] if use_sb_lin else [])
                for sk_lin in target_skills:
                    if owners and owners != [sk_lin]:
                        continue
                    cur_bar = list(ss_lin.get(sk_lin) or ())
                    if not cur_bar or lin_gem in cur_bar:
                        continue
                    if lin_gem == "Meginord's Pride" and "Zerphi's Infamy" in cur_bar:
                        continue
                    for idx_slot in range(len(cur_bar)):
                        # Test every slot fairly so local optimality is guaranteed!
                        new_bar = list(cur_bar)
                        new_bar[idx_slot] = lin_gem
                        _enqueue(
                            f"{lbl_lin}|lin_{lin_tag}_{sk_lin[:2].lower()}{idx_slot}",
                            _make_variant_payload(p_lin, ss_override={sk_lin: new_bar}, drop_travel=True),
                            tmpl_by_label[lbl_lin],
                        )
            # Also test non-Lineage Priority-1 public-tech supports (`Blazing Critical`, `Vampirism`, `Combo Finisher II`, `Rapid Attacks II` on Engage) on top finalists!
            for _pt_sk, _pt_gem, _pt_tag in (
                ("Sand Scour", "Blazing Critical", "bc_ss"),
                ("Cyclone", "Blazing Critical", "bc_cyc"),
                ("Worldcutter", "Blazing Critical", "bc_wc"),
                ("Worldcutter", "Vampirism", "vamp_wc"),
                ("Worldcutter", "Combo Finisher II", "cf2_wc"),
                ("Engage", "Rapid Attacks II", "ra2_eng"),
            ):
                cur_pt = list(ss_lin.get(_pt_sk) or ())
                if not cur_pt or _pt_gem in cur_pt:
                    continue
                for idx_pt in range(len(cur_pt)):
                    if _pt_gem == "Vampirism" and any(
                        x in ("Ancestral Call I", "Ancestral Call II", "Silas' Hunger")
                        for i_x, x in enumerate(cur_pt)
                        if i_x != idx_pt
                    ):
                        continue
                    new_pt = list(cur_pt)
                    new_pt[idx_pt] = _pt_gem
                    _enqueue(
                        f"{lbl_lin}|pub_{_pt_tag}{idx_pt}",
                        _make_variant_payload(p_lin, ss_override={_pt_sk: new_pt}, drop_travel=True),
                        tmpl_by_label[lbl_lin],
                    )
    n_cyc_polish = len(tasks) - n_round1 - n_anoint_sweep
    if len(tasks) > n_round1:
        _absorb(list(pool.map(_worker_maa_fun_comfort_eval, tasks[n_round1:])))
    n_round2 = len(tasks)
    ws1_ascent_ev = _ws1_clear_round(
        t,
        tg,
        pool,
        res_by_label=res_by_label,
        payload_of=payload_of,
        tmpl_by_label=tmpl_by_label,
        all_records_for_ref=all_records_for_ref,
        fc_candidates_nomargin=fc_candidates_nomargin,
        enqueue=_enqueue,
        run_new_tasks=lambda start: _absorb(list(pool.map(_worker_maa_fun_comfort_eval, tasks[start:]))),
        n_tasks=lambda: len(tasks),
        make_variant=_make_variant_payload,
    )
    n_round3 = len(tasks) - n_round2

    ref, ref_meta = build_maa_damage_optimum_ref(t, all_records_for_ref, threshold_frac=fc.MIN_DAMAGE_FLOOR_FRAC)
    try:
        win_res, win_bd, fc_summary = select_maa_fun_comfort_winner(t, fc_candidates, ref, ref_meta)
    except RuntimeError:
        # Fallback to exact floor (no search margin) if no candidate cleared the +150/+200 margin AND all 3 DPS floors.
        win_res, win_bd, fc_summary = select_maa_fun_comfort_winner(t, fc_candidates_nomargin, ref, ref_meta)

    archetype_coverage_out: dict[str, dict[str, object]] = {
        bk: {
            "attempted": int(ent["attempted"]),  # type: ignore[arg-type]
            "accepted": int(ent["accepted"]),  # type: ignore[arg-type]
            "rejected": int(ent["rejected"]),  # type: ignore[arg-type]
            "top_rejection_reasons": dict(ent["reasons"].most_common(8)),  # type: ignore[union-attr]
        }
        for bk, ent in bucket_cov.items()
    }

    win_label = str(fc_summary["winner_label"])
    win_tmpl = tmpl_by_label[win_label]
    win_ledger = ledger_by_label[win_label]

    out = dict(win_res)
    # Never leave a dead/uncastable optional skill (active=False) on the skill bar due to a tie-break!
    _out_rf = (out.get("manual_actions") or {}).get("rotation_flags") or {}
    _out_opt = out.get("optional_skills") or {}
    _dead_opt_flags: dict[str, bool] = {}
    for _ok_name, _ok_flag in (
        ("Echoing Strikes", "use_echoing_strikes"),
        ("Slicing Winds", "use_slicing_winds"),
        ("Shock and Awe", "use_shock_and_awe"),
        ("Ancestral Cry", "use_ancestral_cry"),
    ):
        if _out_rf.get(_ok_flag) and not bool((_out_opt.get(_ok_name) or {}).get("active", False)):
            _dead_opt_flags[_ok_flag] = False
    if _out_rf.get("use_blood_rage") and not bool(
        (out.get("clear_skill_detail") or {}).get("blood_rage_active", False)
    ):
        _dead_opt_flags["use_blood_rage"] = False
    if _dead_opt_flags:
        _clean_p = copy.deepcopy(out)
        _clean_p.setdefault("manual_actions", {}).setdefault("rotation_flags", {}).update(_dead_opt_flags)
        for _fk, _fv in _dead_opt_flags.items():
            _clean_p[_fk] = _fv
        for _ok_name, _ok_flag in (
            ("Echoing Strikes", "use_echoing_strikes"),
            ("Slicing Winds", "use_slicing_winds"),
        ):
            if _ok_flag in _dead_opt_flags and isinstance(_clean_p.get("searched_supports"), dict):
                _clean_p["searched_supports"].pop(_ok_name, None)
        _clean_p.pop("travel_allocs", None)
        _clean_res, *_ = _replay_tier(t, _clean_p, stress=False)
        out = {**out, **_clean_res}
    out["pob_ehp_est"] = float(out["defenses"].get("pob_total_ehp_est", 0.0))
    se_out = dict(win_tmpl.get("search_evidence") or {})
    se_out["whole_build_cost_ledger"] = win_ledger
    se_out["damage_optimum_ref"] = ref_meta
    se_out["fun_comfort_breakdown"] = win_bd
    se_out["ws1_clear_ascent"] = ws1_ascent_ev
    se_out["fun_comfort_metrics"] = fc_summary["winner_metrics"]
    se_out["fun_comfort_runner_ups"] = fc_summary["runner_ups"]
    se_out["fun_comfort_archetype_coverage"] = (
        {"pass2": archetype_coverage_out, **upstream_arch_cov}
        if isinstance(upstream_arch_cov, dict)
        else {"pass2": archetype_coverage_out}
    )

    # Build structured head-to-head comparison across ALL deep-audited ascendancies, Warbands, Sword skills & meta uniques!
    def _deep_cat_matches(r_c: dict, lbl_c: str) -> list[str]:
        cats: list[str] = []
        bkt_c = _maa_archetype_bucket(r_c)
        if bkt_c == "knight_2h":
            cats.append("knight_2h")
        elif bkt_c == "knight_honourbound":
            cats.append("knight_honourbound")
        wb_c = str((r_c.get("warband_summary") or {}).get("warband") or "none").lower()
        if wb_c in ("redblade", "brinerot", "mutewind"):
            cats.append(f"warband_{wb_c}")
        if (r_c.get("seething_metal") or {}).get("active") or "Seething Metal" in (r_c.get("active_spirit_gems") or ()):
            cats.append("seething_metal")
        if (r_c.get("rain_of_steel") or {}).get("active") or str(r_c.get("clear_skill_mode") or "") == "rain_of_steel":
            cats.append("rain_of_steel")
        clr_m = str(r_c.get("clear_skill_mode") or "cyclone").lower()
        if clr_m in ("cyclone", "blade_plunge", "fangs_of_agnar", "eviscerate", "infernal_step"):
            cats.append(clr_m)
        gs_c = r_c.get("gear_spec") or {}
        if gs_c.get("use_ws3_greentusk") or ((r_c.get("manual_actions") or {}).get("rotation_flags") or {}).get(
            "use_ws3_greentusk"
        ):
            cats.append("ws3_greentusk")
        if str(gs_c.get("ring2_mode") or "") == "the_taming":
            cats.append("the_taming")
        if str(gs_c.get("boots_mode") or "") == "wake_of_destruction":
            cats.append("wake_of_destruction")
        if str(gs_c.get("body_mode") or "") == "coming_calamity":
            cats.append("coming_calamity")
        return cats

    _h2h_best: dict[str, tuple[tuple[int, int, int, float, float], dict[str, object]]] = {}
    for r_c, ok_c, lbl_c in fc_candidates_nomargin:
        cats_c = _deep_cat_matches(r_c, lbl_c)
        if not cats_c:
            continue
        bd_c = fc.compute_fun_comfort_score(extract_maa_fun_comfort_metrics(r_c, t), ref)
        b_c = r_c.get("bossing") or {}
        c_c = r_c.get("clearing") or {}
        d_c = r_c.get("defenses") or {}
        led_c = ledger_by_label.get(lbl_c) or {}
        pf_c = bd_c.get("passes_floor", 0.0) >= 0.5
        fg_c = bd_c.get("passes_fun_gate", 0.0) >= 0.5
        rk_c = (
            1 if ok_c else 0,
            1 if (ok_c and pf_c and fg_c) else 0,
            1 if (ok_c and pf_c) else 0,
            float(bd_c.get("total", 0.0))
            if (ok_c and pf_c)
            else (float(b_c.get("std_eff_dps_32m", 0.0)) + float(c_c.get("clear_dps", 0.0))),
            float(b_c.get("std_eff_dps_32m", 0.0)) + float(c_c.get("clear_dps", 0.0)),
        )
        rec_c = {
            "label": lbl_c,
            "hard_ok": bool(ok_c),
            "passes_floor": bool(pf_c),
            "asc_name": str(r_c.get("asc_name") or ""),
            "asc_preset": str(r_c.get("asc_preset") or ""),
            "clear_skill_mode": str(r_c.get("clear_skill_mode") or "cyclone"),
            "boss_std_dps": round(float(b_c.get("std_eff_dps_32m", 0.0))),
            "boss_exp_dps": round(float(b_c.get("exp_eff_dps_32m", 0.0))),
            "clear_dps": round(float(c_c.get("clear_dps", 0.0))),
            "boss_ratio": round(float(bd_c.get("boss_ratio", 0.0)), 3),
            "clear_ratio": round(float(bd_c.get("clear_ratio", 0.0)), 3),
            "fun_criteria_met": int(bd_c.get("criteria_met_count", 0)),
            "fun_score": round(float(bd_c.get("total", 0.0)), 2),
            "life": round(float(d_c.get("life", 0.0))),
            "pob_ehp_est": round(float(d_c.get("pob_total_ehp_est", 0.0))),
            "wc_channel_s": round(float(b_c.get("wc_channel_s", 0.0)), 3),
            "wc_light_stun_chance_pct": round(float(b_c.get("wc_light_stun_chance_pct", 0.0)), 2),
            "wc_effective_landing_mult": round(float(b_c.get("wc_effective_landing_mult", 1.0)), 4),
            "verified_div": round(float(led_c.get("combined_known_subtotal_div", 0.0)), 2),
        }
        for cat_k in cats_c:
            prev = _h2h_best.get(cat_k)
            if prev is None or rk_c > prev[0]:
                _h2h_best[cat_k] = (rk_c, rec_c)

    se_out["unmodeled_sword_skills_audit"] = v4.UNMODELED_SWORD_SKILLS_AUDIT
    se_out["deep_audit_head_to_head"] = {k: v[1] for k, v in sorted(_h2h_best.items())}
    se_out["fun_comfort_selection_meta"] = {
        "winner_label": win_label,
        "pool_total": fc_summary["pool_total"],
        "pool_hard_ok": fc_summary["pool_hard_ok"],
        "pool_passing_floor": fc_summary["pool_passing_floor"],
        "pool_passing_fun_gate": fc_summary["pool_passing_fun_gate"],
        "pool_passing_both": fc_summary["pool_passing_both"],
        "round2_anoint_sweep": n_anoint_sweep,
        "round2_cyc_polish": n_cyc_polish,
        "round3_ws1_clear": n_round3,
        "elapsed_s": round(time.time() - t0, 2),
    }
    out["search_evidence"] = se_out
    if "utility_link_trials" not in se_out or "exported_utility_links" not in se_out:
        refine_utility_links(t, out)
    # Verify exact replay parity on the selected winner so downstream `refresh_final_benchmarks` never drifts.
    rep_chk, *_ = _replay_tier(t, out, stress=False)
    _s_rep = _compact_eval_summary(rep_chk, t, label=t)
    _s_out = _compact_eval_summary(out, t, label=t)
    if _s_rep != _s_out:
        _diffs = {
            k: (_s_out.get(k), _s_rep.get(k))
            for k in sorted(set(_s_out) | set(_s_rep))
            if _s_out.get(k) != _s_rep.get(k)
        }
        raise RuntimeError(f"{t} fun_comfort winner {win_label!r} drifted on _replay_tier: {_diffs}")
    print(
        f"  [{t.upper():5s}] FUN_COMFORT WINNER {win_label} in {time.time() - t0:.1f}s | "
        f"score={win_bd['total']:.2f} (std={win_bd['std_ratio']:.3f}x exp={win_bd['exp_ratio']:.3f}x "
        f"clr={win_bd['clear_ratio']:.3f}x) blink={fc_summary['winner_metrics']['has_blink']} "
        f"herald={fc_summary['winner_metrics']['herald_active_and_verified']} "
        f"btns={fc_summary['winner_metrics']['clear_active_buttons']}/{fc_summary['winner_metrics']['boss_active_buttons']} "
        f"ehp_est={out['defenses']['pob_total_ehp_est']:.0f} "
        f"(pool={fc_summary['pool_total']} ok={fc_summary['pool_hard_ok']} pass={fc_summary['pool_passing_floor']})",
        flush=True,
    )
    return out


def benchmark_carn_dec21_eviscerate_maa(refreshed_by_tier: Mapping[str, dict]) -> dict[str, object]:
    """Honest head-to-head benchmark of Carn's Dec 21 Lv96 `Eviscerate Master at Arms` (`Sand version`)
    against our shipped Late (Lv95 / 25D target) and Chase (Lv98 / Uncapped) winners under identical simulator rules.

    Methodology & transparency:
      - Grafts Carn's signature mechanics onto our tier-appropriate gear/jewel skeleton so weapon-set passives
        (`ws1_nodes` / `ws2_nodes`), Melee Splash (`Weapon Mastery: Ruin`), and proper Rage generation (`Rage III`
        on Cyclone + jewel melee Rage on hit) are preserved instead of artificially crippled.
      - Runs the production `build_maa_whole_build_cost_ledger` on Carn's loadout so Late explicitly reports its
        exact verified Div subtotal (exceeding Late's 25 Div whole-build target when `Fervour` 9.04D + `Zerphi's
        Infamy` 9.80D + `Meginord's Pride` 0.57D + `Uruk's Smelting` 0.17D are equipped) and exact EHP deficit.
      - Evaluates BOTH strict PoE2 1.0 solo-Sword `AB=0%` (`Version_1.0.0.txt:808 & 1130` removed Passive Tree AB
        and Armour Break I–III) AND an **external-AB=10% what-if** sensitivity (noting Carn's live Dec 21 Sand
        version uses `Eroding Sands` on Sandblast for Armour Break, whereas our 10-slot shipped bar has no Sandblast).
    """
    out_bench: dict[str, object] = {
        "source": "Carn Dec 21 Lv96 Eviscerate Master at Arms (Sand version) & Zizaran Dec 19 Eviscerate Knight",
        "priority1_notes": {
            "momentum_on_eviscerate": (
                "sup_dex.lua:SupportMomentumPlayer explicitly states 'Teleportation does not count towards the "
                "distance travelled'; Eviscerate teleports to enemies (Eviscerate.txt:48), so Momentum grants 0% "
                "more damage while paying 120% cost multiplier."
            ),
            "ancestral_advantage_on_eviscerate": (
                "Keywords.txt:1827-1834 & 7820-7828, CalcSetup.lua:1029-1031: Ancestrally Boosted Strikes summon "
                "2 spirits that Echo (+2 AdditionalStrikeTarget, 0% single-target boss overlap); Conditional Skills "
                "(Eviscerate, Worldcutter+Combo Finisher II) cannot be Echoed."
            ),
            "armour_break_gate": (
                "Version_1.0.0.txt:808 & 1130 removed Passive Tree Armour Break and Armour Break I/II/III; without "
                "an external/active Armour Break source (AB=0%), Uruk's Smelting and Meginord's Pride Sundered "
                "Armour honestly trigger 0 times. The AB=10% rows are explicitly labeled external-AB what-ifs "
                "(Carn's live build uses Sandblast + Eroding Sands for Armour Break; our shipped 10-slot bar has "
                "no Sandblast + Eroding Sands)."
            ),
            "skeleton_graft_scope": (
                "Carn's Giant's Blood Dual-2H Flamberge + Vaal Artefacts + Ruin Splash + Blood of the Arena + "
                "Abundance + Greentusk Engage (Ancestral Advantage) + Sandblast (Uruk's Smelting + Zerphi's Infamy) "
                "+ Rending Dash (Meginord's Pride) + Fervour anoint + Eviscerate bar are grafted onto our tier "
                "rare-gear/jewel/weapon-set skeleton with full production cost-ledger accounting (not a separate "
                "hand-crafted PoB import)."
            ),
            "lineage_limit_1_distinct": (
                "Keywords.txt:1924 & core.gem_meta: Limit: 1 applies per distinct Lineage Support name, so "
                "Atalui's Bloodletting (36.52D) + Zerphi's Infamy (9.80D) + Meginord's Pride (0.574D) + "
                "Uruk's Smelting (0.168D) are simultaneously legal in uncapped Chase (total 47.06D + Fervour 9.04D "
                "= 56.10D before gear/jewels, exceeding Late's 25D whole-build target)."
            ),
        },
        "tiers": {},
    }

    for t in ("late", "chase"):
        win = refreshed_by_tier.get(t)
        if not isinstance(win, dict):
            continue
        r_win, bp_win, it_win, jw_win, disc_win = _replay_tier(t, win, impale_max_states=16)
        win_alloc = list(win.get("alloc_nodes") or ())
        win_ws1 = list(win.get("weapon_set_1_nodes") or ())
        win_ws2 = list(win.get("weapon_set_2_nodes") or ())
        win_tm = dict(win.get("travel_allocs") or {})
        win_anoint = str(win.get("anoint_name") or "")

        # Build Carn's Giant's Blood Dual 2H Sword loadout on our tier skeleton (using MAA Vaal Artefacts `1718`
        # -50% weapon attr reqs + Weapon Mastery: Ruin `32805` for Melee Splash + Flamberge Dual 2H + Unset Ring!).
        gs_win = dict(win.get("gear_spec") or {})
        gs_carn = {
            **gs_win,
            "helm_mode": "rare_crit",
            "sword_base": "Flamberge",
            "sustain_mode": "passive_bm",
            "giants_blood": True,
            "offhand_mode": "same_2h",
            "use_ws3_greentusk": True,
            "ring2_mode": "unset_ring",
        }
        gs_carn_spec = v4s.MaaGearSpec.from_dict(gs_carn)
        it_carn = v4s.build_maa_architecture_items(t, gs_carn_spec, anoint_name="Fervour")

        # Preserve weapon-set passives cleanly (`ws1_carn` / `ws2_carn`) while connecting Giant's Blood (32349)
        # + Blood Magic (51749) into the shared skeleton so Carn is NEVER crippled by zeroed weapon-set points!
        win_root = str(win.get("root_node") or "50986")
        asc_carn = list(_MAA_ASC_PRESETS["malice_ruin_vaal_bs"]["nodes"])
        tg_carn = v4.TreeGraph("Duelist", ascendancy_id="Duelist1", asc_nodes=asc_carn, roots=[win_root])
        ws1_set_w = {str(n) for n in win_ws1}
        ws2_set_w = {str(n) for n in win_ws2}
        shared_carn = ({str(n) for n in win_alloc} - {str(n) for n in disc_win}) - ws2_set_w
        req_ks_carn = [v4.GIANTS_BLOOD_NODE, "51749"]
        for _target_ks in req_ks_carn:
            if _target_ks not in shared_carn and _target_ks in tg_carn.adj:
                q_gb: deque[str] = deque(sorted(shared_carn, key=int))
                parent_gb: dict[str, str | None] = {n: None for n in shared_carn}
                found_gb = False
                while q_gb:
                    u = q_gb.popleft()
                    if u == _target_ks:
                        found_gb = True
                        break
                    for v in tg_carn.adj.get(u, ()):
                        if v not in parent_gb and v not in ws1_set_w and v not in ws2_set_w:
                            parent_gb[v] = u
                            q_gb.append(v)
                if found_gb:
                    cur_n: str | None = _target_ks
                    while cur_n is not None and cur_n not in shared_carn:
                        shared_carn.add(cur_n)
                        cur_n = parent_gb[cur_n]
        protected_gb = {win_root, v4.GIANTS_BLOOD_NODE, "51749"} | {
            str(n) for n in shared_carn if tg_carn.eff_nodes.get(str(n), {}).get("isJewelSocket")
        }
        target_shared_n = len(({str(n) for n in win_alloc} - {str(n) for n in disc_win}) - ws2_set_w)
        while len(shared_carn) > target_shared_n:
            leaves = [
                n
                for n in sorted(shared_carn - protected_gb, key=int)
                if verify_connected((shared_carn - {n}) | ws1_set_w, win_root, tg_carn.adj)
                and verify_connected((shared_carn - {n}) | ws2_set_w, win_root, tg_carn.adj)
            ]
            if not leaves:
                break
            leaves.sort(key=lambda n: _score_maa_passive_node(n, tg_carn.eff_nodes, has_blood_magic=True))
            shared_carn.remove(leaves[0])
        ws1_carn = sorted(ws1_set_w - shared_carn, key=int)
        ws2_carn = sorted(ws2_set_w - shared_carn, key=int)
        alloc_carn = sorted(shared_carn | set(ws2_carn), key=int)

        # Give Carn proper Rage generation (`Rage III` on Cyclone + jewel `gain_x_rage_on_melee_hit` preserved in `jw_win`)
        # and honest Eviscerate bars: both Carn's exact Dec 21 bar (w/ Momentum) and an optimized Rage III variant!
        ev_carn_sups = (
            ("Heightened Charges", "Atalui's Bloodletting", "Vampirism", "Momentum", "Rageforged II")
            if t == "chase"
            else ("Heightened Charges", "Close Combat II", "Vampirism", "Momentum", "Rageforged II")
        )
        cyc_carn_sups = tuple(
            bp_win.cyc_supports
            if ("Rage III" in (bp_win.cyc_supports or ()))
            else ("Rage III", *[s for s in (bp_win.cyc_supports or ()) if s != "Rage III"][:4])
        )
        # Never violate Lineage `Limit: 1` (`Keywords.txt:1924-1926`): if `bp_win.wc_supports` already carries
        # `Meginord's Pride`, swap it out on Carn's `Worldcutter` so ONLY Carn's `Rending Dash` carries it!
        wc_carn_sups = tuple(
            ("Combo Finisher II" if s == "Meginord's Pride" else s) for s in (bp_win.wc_supports or ())
        )
        # Legal 10/10 Skill Gem Slots (Unset Ring): WS3 Greentusk Engage replaces Blood Rage & Sniper's Mark!
        bp_carn = dataclasses.replace(
            bp_win,
            asc_nodes=asc_carn,
            weapon_attr_red_pct=50.0,
            vaal_fire_leech=True,
            karui_phys_pct=0.0,
            asc_flat_life=0.0,
            weapon_mode="crit_dw_2h",
            giants_blood=True,
            defensive_style="abundance",
            formative_years="pit_fighter",
            use_ws3_greentusk=True,
            use_rending_dash=True,
            use_sandblast=True,
            use_smark=False,
            use_blood_rage=False,
            clear_skill_mode="eviscerate",
            wc_supports=wc_carn_sups,
            cyc_supports=cyc_carn_sups,
            eviscerate_supports=ev_carn_sups,
            engage_supports=("Charge Profusion I", "Ancestral Advantage"),
            sb_supports=("Uruk's Smelting", "Zerphi's Infamy", "Close Combat II", "Hourglass"),
            rd_supports=("Meginord's Pride", "Rapid Attacks II"),
            anoint_node="21537",
            anoint_name="Fervour",
        )

        def _eval_carn(
            ab_pct: float,
            *,
            ev_sups_override: tuple[str, ...] | None = None,
            _bp_carn: v4.V3Blueprint = bp_carn,
            _t: str = t,
            _alloc_carn: list[str] = alloc_carn,
            _ws1_carn: list[str] = ws1_carn,
            _ws2_carn: list[str] = ws2_carn,
            _it_carn: list = it_carn,
            _gs_carn: dict = gs_carn,
            _jw_win: list = jw_win,
            _disc_win: list = disc_win,
            _win_alloc: list[str] = win_alloc,
            _win_ws1: list[str] = win_ws1,
            _win_ws2: list[str] = win_ws2,
            _it_win: list = it_win,
        ) -> dict[str, object]:
            bp_try = dataclasses.replace(
                _bp_carn,
                armour_break_phys_pct=ab_pct,
                eviscerate_supports=ev_sups_override or _bp_carn.eviscerate_supports,
            )
            fallback_used = False
            attr_gate_note = ""
            try:
                r_c = v4.simulate_v3_build_tier(
                    bp_try,
                    _t,
                    fixed_alloc_nodes=_alloc_carn,
                    travel_allocs_override=None,
                    ws1_nodes_override=_ws1_carn,
                    ws2_nodes_override=_ws2_carn,
                    items_override=_it_carn,
                    jewel_loadout=_jw_win,
                    disconnected_nodes=_disc_win,
                    amulet_anoint="Fervour",
                    impale_max_states=16,
                    enforce_price_cap=False,
                )
            except (AssertionError, ValueError) as exc:
                fallback_used = True
                attr_gate_note = str(exc)
                bp_fallback = dataclasses.replace(bp_try, weapon_mode="crit_2h", giants_blood=False)
                r_c = v4.simulate_v3_build_tier(
                    bp_fallback,
                    _t,
                    fixed_alloc_nodes=_win_alloc,
                    travel_allocs_override=None,
                    ws1_nodes_override=_win_ws1,
                    ws2_nodes_override=_win_ws2,
                    items_override=_it_win,
                    jewel_loadout=_jw_win,
                    disconnected_nodes=_disc_win,
                    amulet_anoint="Fervour",
                    impale_max_states=16,
                    enforce_price_cap=False,
                )
            # Run production whole-build budget ledger so Late transparently reports exact verified Div subtotal & cap!
            led_c = build_maa_whole_build_cost_ledger(
                _t,
                {**r_c, "gear_spec": _gs_carn},
                _it_win if fallback_used else _it_carn,
                _gs_carn.get("special_variants", ()),
                anoint_name="Fervour",
            )
            ehp_fl = float(MAA_POB_EHP_FLOORS.get(_t, 0.0))
            ehp_est = round(float(r_c["defenses"].get("pob_total_ehp_est", 0.0)), 1)
            res_dict: dict[str, object] = {
                "evaluated_with_single_2h_fallback": fallback_used,
                "ws1_node_count": len(_win_ws1 if fallback_used else _ws1_carn),
                "ws2_node_count": len(_win_ws2 if fallback_used else _ws2_carn),
                "ruin_melee_splash": bool((r_c.get("clear_skill_detail") or {}).get("melee_splash", False)),
                "std_boss_dps": int(r_c["offense"]["std"]["eff_dps_32m"]),
                "exp_boss_dps": int(r_c["offense"]["exp"]["eff_dps_32m"]),
                "clear_dps": int(r_c["clearing"]["clear_dps"]),
                "pack_clear_dps": int(r_c["clearing"]["pack_clear_dps"]),
                "pob_ehp_est": ehp_est,
                "pob_ehp_floor": ehp_fl,
                "pob_ehp_deficit": round(max(0.0, ehp_fl - ehp_est), 1),
                "within_known_budget_gate": bool(led_c.get("within_known_budget_gate", False)),
                "known_subtotal_div": round(float(led_c.get("combined_known_subtotal_div", 0.0)), 2),
                "known_subtotal_cap_div": led_c.get("known_subtotal_cap_div"),
                "sustain_ok": bool(r_c["offense"]["sustain_detail"].get("sustain_ok", False)),
                "clear_sustain_ok": bool(r_c["clearing"].get("clear_sustain_ok", False)),
                "skill_gem_slots": r_c.get("skill_gem_slots"),
                "meginord_pride": r_c["offense"]["exp"].get("meginord_pride"),
                "uruk_smelting": r_c["offense"]["exp"].get("uruk_smelting"),
                "ws3_greentusk": r_c.get("ws3_greentusk"),
            }
            if attr_gate_note:
                res_dict["giants_blood_attr_gate_note"] = attr_gate_note
            return res_dict

        # External-AB=10% what-if on our shipped winner (explicitly labeled as external-AB what-if, reporting
        # the variant's true Clear DPS and strictly obeying Lineage `Limit: 1`: if Worldcutter already carries
        # `Meginord's Pride`, NEVER add a duplicate copy to Rending Dash!).
        _win_wc_has_meg = "Meginord's Pride" in (bp_win.wc_supports or ())
        _win_ab10_bp = (
            dataclasses.replace(bp_win, armour_break_phys_pct=10.0)
            if _win_wc_has_meg
            else dataclasses.replace(
                bp_win,
                armour_break_phys_pct=10.0,
                rd_supports=("Rapid Attacks II", "Meginord's Pride"),
            )
        )
        r_win_ab10 = v4.simulate_v3_build_tier(
            _win_ab10_bp,
            t,
            fixed_alloc_nodes=win_alloc,
            travel_allocs_override=win_tm,
            ws1_nodes_override=win_ws1,
            ws2_nodes_override=win_ws2,
            items_override=it_win,
            jewel_loadout=jw_win,
            disconnected_nodes=disc_win,
            amulet_anoint=win_anoint,
            impale_max_states=16,
            enforce_price_cap=False,
        )

        ev_carn_rage3 = (
            ("Heightened Charges", "Atalui's Bloodletting", "Vampirism", "Rage III", "Rageforged II")
            if t == "chase"
            else ("Heightened Charges", "Close Combat II", "Vampirism", "Rage III", "Rageforged II")
        )

        out_bench["tiers"][t] = {  # type: ignore[index]
            "shipped_winner": {
                "std_boss_dps": int(r_win["offense"]["std"]["eff_dps_32m"]),
                "exp_boss_dps": int(r_win["offense"]["exp"]["eff_dps_32m"]),
                "clear_dps": int(r_win["clearing"]["clear_dps"]),
                "pack_clear_dps": int(r_win["clearing"]["pack_clear_dps"]),
                "pob_ehp_est": round(float(r_win["defenses"].get("pob_total_ehp_est", 0.0)), 1),
                "anoint": win_anoint,
                "clear_skill_mode": str(r_win.get("clear_skill_mode") or "cyclone"),
                "skill_gem_slots": r_win.get("skill_gem_slots"),
            },
            "shipped_winner_external_ab10_what_if": {
                "what_if_note": (
                    "External-AB=10% sensitivity what-if only (PoE2 1.0 removed passive-tree Armour Break and "
                    "our shipped 10-slot bar has no Sandblast + Eroding Sands)."
                ),
                "std_boss_dps": int(r_win_ab10["offense"]["std"]["eff_dps_32m"]),
                "exp_boss_dps": int(r_win_ab10["offense"]["exp"]["eff_dps_32m"]),
                "clear_dps": int(r_win_ab10["clearing"]["clear_dps"]),
                "pack_clear_dps": int(r_win_ab10["clearing"]["pack_clear_dps"]),
                "sundered_armour_uptime_to_ttk": float(
                    (r_win_ab10["offense"]["exp"].get("meginord_pride") or {}).get("sundered_armour_uptime_to_ttk", 0.0)
                ),
            },
            "carn_dec21_ab0_solo_sword": _eval_carn(0.0),
            "carn_dec21_ab0_rage3_on_eviscerate": _eval_carn(0.0, ev_sups_override=ev_carn_rage3),
            "carn_dec21_external_ab10_what_if": _eval_carn(10.0),
            "carn_dec21_external_ab10_rage3_what_if": _eval_carn(10.0, ev_sups_override=ev_carn_rage3),
        }
    return out_bench


def main() -> None:
    """Full from-scratch production optimizer for ALL 10 MAA 2H Sword stages (`sebbuild optimize maa`).

    Zero dependency on preexisting winning JSON or scratch scripts:
    - Runs bounded deterministic 3-phase diverse joint optimization across Early -> Mid (<=10 complete respec)
      -> Late -> Chase, questioning every unique chassis, 2H sword base/suffix/rune, ascendancy, Karui lesson,
      Spirit/Herald preset, variable jewel socket count/location, 7-skill legality-verified support bars,
      WS1/WS2 split, Amulet anoint, 9-family jewels, and verified special variants (`core.special_variants`).
    - Individually optimizes Acts 1–6 under exact level/passive budgets with 0 campaign respec (`campaign_opt`).
    - Strictly enforces original unchanged `MAA_SURVIVABILITY_FLOORS`, sustain, Spirit, Attribute hygiene,
      and complete-allocation respec caps, and persists compact `search_evidence` + separate Pinnacle 3% Ele Pen
      metrics + separate `shared/ws1/ws2` reassignment audits for ALL 10 stages.
    """
    from sebbuild_poe2.maa_sword import builder as B
    from sebbuild_poe2.maa_sword import campaign_opt as CO

    t0 = time.time()
    build_ver = get_build_manifest("maa_sword_zh_tw").version
    cpu_cnt = available_cpu_count()
    workers_env = os.environ.get("MAA_WORKERS", "").strip()
    max_workers = default_max_workers(int(workers_env) if workers_env else None)
    only_tiers_raw = os.environ.get("MAA_ONLY_TIERS", "").strip().lower()
    only_tiers = [x.strip() for x in only_tiers_raw.split(",") if x.strip()] if only_tiers_raw else []
    cache_dir_raw = os.environ.get("MAA_TIER_CACHE_DIR", "").strip()
    cache_dir = Path(cache_dir_raw) if cache_dir_raw else None
    parallel_lanes = os.environ.get("MAA_PARALLEL_LANES", "1").strip().lower() not in ("0", "false", "no")
    final_tiers_dir_raw = os.environ.get("MAA_FINAL_TIERS_DIR", "").strip()
    final_tiers_dir = Path(final_tiers_dir_raw) if final_tiers_dir_raw else None
    loaded_final = (
        _load_and_validate_final_tiers_dir(final_tiers_dir)
        if (not only_tiers and final_tiers_dir is not None)
        else None
    )

    tg = v4.TreeGraph("Duelist", ascendancy_id="Duelist1", asc_nodes=list(_MAA_ASC_FULL_12), roots=["50986"])

    # Snapshot the committed baseline JSON once before anything writes to disk (defaults to `_P.MAA_RESULTS_JSON`).
    _baseline_resolved = _resolve_baseline_json_path()
    incumbent_snapshot_raw = _load_raw_incumbent_snapshot(_baseline_resolved) if _baseline_resolved else None
    incumbent_bench = _benchmark_incumbent_on_corrected_engine(_baseline_resolved) if _baseline_resolved else {}

    def _refine_with_alt(
        t_name: str,
        seed_main: dict,
        pool_loc: concurrent.futures.ProcessPoolExecutor,
        *,
        early_anchor: dict | None = None,
        incumbent_baseline: dict | None = None,
        incumbent_raw: dict | None = None,
    ) -> dict:
        alt_seed = seed_main.pop("_phase3_alt_finalist", None)
        if t_name in ("late", "chase"):
            if alt_seed is not None:
                seed_main["_phase3_alt_finalist"] = alt_seed
            return _expand_and_select_late_chase_fun_comfort(
                t_name,
                seed_main,
                tg,
                pool_loc,
                incumbent_baseline=incumbent_baseline,
                incumbent_raw=incumbent_raw,
            )
        ref_main = refine_tier_simple_playstyle_and_aoe(
            t_name,
            seed_main,
            tg,
            pool_loc,
            early_anchor=early_anchor,
            incumbent_baseline=incumbent_baseline,
        )
        if not isinstance(alt_seed, dict):
            return ref_main
        try:
            ref_alt = refine_tier_simple_playstyle_and_aoe(
                t_name,
                alt_seed,
                tg,
                pool_loc,
                early_anchor=early_anchor,
                incumbent_baseline=incumbent_baseline,
            )
        except (ValueError, RuntimeError, AssertionError) as exc_alt:
            print(
                f"  [{t_name.upper():5s}] Alt Phase 3 finalist ({alt_seed.get('arch_id')}) refinement skipped: {exc_alt}",
                flush=True,
            )
            return ref_main
        rk_main = _eval_rank_key(ref_main, t_name)
        rk_alt = _eval_rank_key(ref_alt, t_name)
        enh_main = 1 if ref_main.get("clearing", {}).get("qualifies_map_and_boss_enhancement") else 0
        enh_alt = 1 if ref_alt.get("clearing", {}).get("qualifies_map_and_boss_enhancement") else 0
        sel_main = (rk_main[0], enh_main, rk_main[1], rk_main[2])
        sel_alt = (rk_alt[0], enh_alt, rk_alt[1], rk_alt[2])
        if sel_alt > sel_main:
            print(
                f"  [{t_name.upper():5s}] Alt Phase 3 finalist ({ref_alt.get('arch_id')}, enh={enh_alt}, obj={rk_alt[2]:.5f}) "
                f"beat primary ({ref_main.get('arch_id')}, enh={enh_main}, obj={rk_main[2]:.5f}) after simple refinement!",
                flush=True,
            )
            return ref_alt
        return ref_main

    # Worker-lane mode: run only requested tier(s), persist input-keyed verified cache JSONs, and exit cleanly!
    if only_tiers:
        assert cache_dir is not None, "MAA_ONLY_TIERS requires MAA_TIER_CACHE_DIR!"
        cache_dir.mkdir(parents=True, exist_ok=True)
        lane_res: dict[str, dict] = {}
        with make_process_pool(max_workers) as pool:
            for t_name in only_tiers:
                e_anc = lane_res.get("early") if t_name == "mid" else None
                if t_name == "mid" and e_anc is None:
                    e_anc = load_verified_tier_cache(
                        cache_dir, "early", incumbent_baseline=incumbent_bench.get("early")
                    )
                cached_r = load_verified_tier_cache(
                    cache_dir,
                    t_name,
                    early_anchor=e_anc,
                    incumbent_baseline=incumbent_bench.get(t_name),
                )
                if cached_r is not None:
                    lane_res[t_name] = cached_r
                    print(f"  [{t_name.upper():5s}] Verified replay hit on input-keyed tier cache!", flush=True)
                    continue
                r_t = _optimize_tier_diverse_joint(
                    t_name,
                    tg,
                    pool,
                    early_anchor=e_anc,
                    incumbent_baseline=incumbent_bench.get(t_name),
                )
                r_t = _refine_with_alt(
                    t_name,
                    r_t,
                    pool,
                    early_anchor=e_anc,
                    incumbent_baseline=incumbent_bench.get(t_name),
                    incumbent_raw=(
                        incumbent_snapshot_raw.get(t_name) if isinstance(incumbent_snapshot_raw, dict) else None
                    ),
                )
                lane_res[t_name] = r_t
                save_verified_tier_cache(
                    cache_dir,
                    t_name,
                    r_t,
                    early_anchor=e_anc,
                    incumbent_baseline=incumbent_bench.get(t_name),
                )
        return

    # 1. Diverse Joint Optimization across Early -> Mid (<=10 complete respec!) || Late || Chase
    #    Portable explicit replay: ONLY reuse a persistent cache when `MAA_TIER_CACHE_DIR` is explicitly set;
    #    otherwise run in a fresh isolated temporary directory so no stale files are ever reused silently!
    seed_dir_raw = os.environ.get("MAA_REFINE_SEED_DIR", "").strip()
    seed_dir = Path(seed_dir_raw) if seed_dir_raw else None
    _tmp_cache_ctx = None
    if cache_dir is not None:
        lane_cache = cache_dir
        lane_cache.mkdir(parents=True, exist_ok=True)
    else:
        _tmp_cache_ctx = tempfile.TemporaryDirectory(prefix="sebbuild_maa_opt_")
        lane_cache = Path(_tmp_cache_ctx.name)

    if loaded_final is not None:
        # Assemble directly from already-validated finalized endgame winners without redoing endgame search!
        res_early = loaded_final["early"]
        res_mid = loaded_final["mid"]
        res_late = loaded_final["late"]
        res_chase = loaded_final["chase"]
        with make_process_pool(max_workers) as _fin_pool:
            for t_f, r_f in (("early", res_early), ("mid", res_mid), ("late", res_late), ("chase", res_chase)):
                if incumbent_bench.get(t_f) is not None:
                    r_f.setdefault("search_evidence", {})["incumbent_on_corrected_engine"] = incumbent_bench[t_f]
                refresh_final_benchmarks(t_f, r_f, pool=_fin_pool)
    elif seed_dir is not None and seed_dir.is_dir():
        # Focused finalist refinement directly from cold-run tier results (avoids needless full restart!)
        refine_only_raw = os.environ.get("MAA_REFINE_ONLY_TIERS", "").strip().lower()
        refine_only = {x.strip() for x in refine_only_raw.split(",") if x.strip()} if refine_only_raw else None
        with make_process_pool(max_workers) as pool:
            res_early = res_mid = res_late = res_chase = None
            if refine_only is None or "early" in refine_only or "mid" in refine_only:
                seed_e = json.loads((seed_dir / "early.json").read_text(encoding="utf-8"))
                res_early = load_verified_tier_cache(
                    lane_cache, "early", incumbent_baseline=incumbent_bench.get("early"), seed_res=seed_e
                )
                if res_early is None:
                    res_early = refine_tier_simple_playstyle_and_aoe(
                        "early", seed_e, tg, pool, incumbent_baseline=incumbent_bench.get("early")
                    )
                    save_verified_tier_cache(
                        lane_cache, "early", res_early, incumbent_baseline=incumbent_bench.get("early"), seed_res=seed_e
                    )
            if refine_only is None or "mid" in refine_only:
                seed_m = json.loads((seed_dir / "mid.json").read_text(encoding="utf-8"))
                res_mid = load_verified_tier_cache(
                    lane_cache,
                    "mid",
                    early_anchor=res_early,
                    incumbent_baseline=incumbent_bench.get("mid"),
                    seed_res=seed_m,
                )
                if res_mid is None:
                    res_mid = refine_tier_simple_playstyle_and_aoe(
                        "mid", seed_m, tg, pool, early_anchor=res_early, incumbent_baseline=incumbent_bench.get("mid")
                    )
                    save_verified_tier_cache(
                        lane_cache,
                        "mid",
                        res_mid,
                        early_anchor=res_early,
                        incumbent_baseline=incumbent_bench.get("mid"),
                        seed_res=seed_m,
                    )
            if refine_only is None or "late" in refine_only:
                seed_l = json.loads((seed_dir / "late.json").read_text(encoding="utf-8"))
                res_late = load_verified_tier_cache(
                    lane_cache, "late", incumbent_baseline=incumbent_bench.get("late"), seed_res=seed_l
                )
                if res_late is None:
                    res_late = _refine_with_alt(
                        "late",
                        seed_l,
                        pool,
                        incumbent_baseline=incumbent_bench.get("late"),
                        incumbent_raw=(
                            incumbent_snapshot_raw.get("late") if isinstance(incumbent_snapshot_raw, dict) else None
                        ),
                    )
                    save_verified_tier_cache(
                        lane_cache, "late", res_late, incumbent_baseline=incumbent_bench.get("late"), seed_res=seed_l
                    )
            if refine_only is None or "chase" in refine_only:
                seed_c = json.loads((seed_dir / "chase.json").read_text(encoding="utf-8"))
                res_chase = load_verified_tier_cache(
                    lane_cache, "chase", incumbent_baseline=incumbent_bench.get("chase"), seed_res=seed_c
                )
                if res_chase is None:
                    res_chase = _refine_with_alt(
                        "chase",
                        seed_c,
                        pool,
                        incumbent_baseline=incumbent_bench.get("chase"),
                        incumbent_raw=(
                            incumbent_snapshot_raw.get("chase") if isinstance(incumbent_snapshot_raw, dict) else None
                        ),
                    )
                    save_verified_tier_cache(
                        lane_cache, "chase", res_chase, incumbent_baseline=incumbent_bench.get("chase"), seed_res=seed_c
                    )
        if refine_only is not None:
            print(
                f"MAA refine-only lane {sorted(refine_only)} complete in {time.time() - t0:.1f}s -> {lane_cache}",
                flush=True,
            )
            return
    else:
        use_3lanes, lane_workers = _resolve_maa_lane_workers(max_workers, cpu_cnt, parallel_lanes)
        if use_3lanes:
            # Honor total worker budget across 3 independent subprocess lanes (zero shared state!).
            _lane_snap_path: str | None = None
            if _baseline_resolved and Path(_baseline_resolved).is_file():
                _snap_dir = lane_cache / "_baseline_snapshot"
                _snap_dir.mkdir(parents=True, exist_ok=True)
                _snap_file = _snap_dir / Path(_baseline_resolved).name
                _snap_file.write_bytes(Path(_baseline_resolved).read_bytes())
                _lane_snap_path = str(_snap_file)
            if max_workers >= 12:
                _w_chase = max(lane_workers, round(max_workers * 0.64))
                _w_late = max(1, round(max_workers * 0.24))
                _w_em = max(1, max_workers - _w_chase - _w_late)
                lane_worker_map = {"early,mid": _w_em, "late": _w_late, "chase": _w_chase}
            else:
                lane_worker_map = {"early,mid": lane_workers, "late": lane_workers, "chase": lane_workers}
            lanes = [("early,mid", ["early", "mid"]), ("late", ["late"]), ("chase", ["chase"])]
            procs: list[tuple[str, subprocess.Popen]] = []
            for lane_spec, lane_ts in lanes:
                all_verified = True
                e_chk = (
                    load_verified_tier_cache(lane_cache, "early", incumbent_baseline=incumbent_bench.get("early"))
                    if "early" in lane_ts
                    else None
                )
                for tn in lane_ts:
                    anc_chk = e_chk if tn == "mid" else None
                    if (
                        load_verified_tier_cache(
                            lane_cache, tn, early_anchor=anc_chk, incumbent_baseline=incumbent_bench.get(tn)
                        )
                        is None
                    ):
                        all_verified = False
                        break
                if all_verified:
                    print(f"  [LANE {lane_spec}] All input-keyed tier caches verified in {lane_cache}", flush=True)
                    continue
                env_l = dict(os.environ)
                env_l["MAA_ONLY_TIERS"] = lane_spec
                env_l["MAA_TIER_CACHE_DIR"] = str(lane_cache)
                env_l["MAA_WORKERS"] = str(lane_worker_map[lane_spec])
                env_l["MAA_PARALLEL_LANES"] = "0"
                if _lane_snap_path is not None:
                    env_l["MAA_BASELINE_JSON"] = _lane_snap_path
                p = subprocess.Popen(
                    [sys.executable, "-m", "sebbuild_poe2.maa_sword.optimizer"],
                    env=env_l,
                )
                procs.append((lane_spec, p))
            failed_lanes: list[tuple[str, int]] = []
            for lane_spec, p in procs:
                rc = p.wait()
                if rc != 0:
                    failed_lanes.append((lane_spec, rc))
            if failed_lanes:
                raise RuntimeError(f"Parallel MAA optimization lane(s) failed: {failed_lanes} (cache={lane_cache})")
            res_early = load_verified_tier_cache(lane_cache, "early", incumbent_baseline=incumbent_bench.get("early"))
            assert res_early is not None, "Missing verified Early tier cache after parallel lane!"
            res_mid = load_verified_tier_cache(
                lane_cache, "mid", early_anchor=res_early, incumbent_baseline=incumbent_bench.get("mid")
            )
            assert res_mid is not None, "Missing verified Mid tier cache after parallel lane!"
            res_late = load_verified_tier_cache(lane_cache, "late", incumbent_baseline=incumbent_bench.get("late"))
            assert res_late is not None, "Missing verified Late tier cache after parallel lane!"
            res_chase = load_verified_tier_cache(lane_cache, "chase", incumbent_baseline=incumbent_bench.get("chase"))
            assert res_chase is not None, "Missing verified Chase tier cache after parallel lane!"
        else:
            with make_process_pool(max_workers) as pool:
                res_early = load_verified_tier_cache(
                    lane_cache, "early", incumbent_baseline=incumbent_bench.get("early")
                )
                if res_early is None:
                    res_early = _optimize_tier_diverse_joint(
                        "early", tg, pool, incumbent_baseline=incumbent_bench.get("early")
                    )
                    res_early = _refine_with_alt(
                        "early", res_early, pool, incumbent_baseline=incumbent_bench.get("early")
                    )
                    save_verified_tier_cache(
                        lane_cache, "early", res_early, incumbent_baseline=incumbent_bench.get("early")
                    )
                res_mid = load_verified_tier_cache(
                    lane_cache, "mid", early_anchor=res_early, incumbent_baseline=incumbent_bench.get("mid")
                )
                if res_mid is None:
                    res_mid = _optimize_tier_diverse_joint(
                        "mid", tg, pool, early_anchor=res_early, incumbent_baseline=incumbent_bench.get("mid")
                    )
                    res_mid = _refine_with_alt(
                        "mid", res_mid, pool, early_anchor=res_early, incumbent_baseline=incumbent_bench.get("mid")
                    )
                    save_verified_tier_cache(
                        lane_cache,
                        "mid",
                        res_mid,
                        early_anchor=res_early,
                        incumbent_baseline=incumbent_bench.get("mid"),
                    )
                res_late = load_verified_tier_cache(lane_cache, "late", incumbent_baseline=incumbent_bench.get("late"))
                if res_late is None:
                    res_late = _optimize_tier_diverse_joint(
                        "late", tg, pool, incumbent_baseline=incumbent_bench.get("late")
                    )
                    res_late = _refine_with_alt(
                        "late",
                        res_late,
                        pool,
                        incumbent_baseline=incumbent_bench.get("late"),
                        incumbent_raw=(
                            incumbent_snapshot_raw.get("late") if isinstance(incumbent_snapshot_raw, dict) else None
                        ),
                    )
                    save_verified_tier_cache(
                        lane_cache, "late", res_late, incumbent_baseline=incumbent_bench.get("late")
                    )
                res_chase = load_verified_tier_cache(
                    lane_cache, "chase", incumbent_baseline=incumbent_bench.get("chase")
                )
                if res_chase is None:
                    res_chase = _optimize_tier_diverse_joint(
                        "chase", tg, pool, incumbent_baseline=incumbent_bench.get("chase")
                    )
                    res_chase = _refine_with_alt(
                        "chase",
                        res_chase,
                        pool,
                        incumbent_baseline=incumbent_bench.get("chase"),
                        incumbent_raw=(
                            incumbent_snapshot_raw.get("chase") if isinstance(incumbent_snapshot_raw, dict) else None
                        ),
                    )
                    save_verified_tier_cache(
                        lane_cache, "chase", res_chase, incumbent_baseline=incumbent_bench.get("chase")
                    )

    # 1b. Reproducible exact tree DP (`ranked_subtrees`) + branch-exchange polish across Early/Mid/Late/Chase
    # Run sequentially on the full worker budget (avoid spawning forked ProcessPools concurrently from threads!).
    print(f"  [TIMING] endgame 3-lane done at {time.time() - t0:.1f}s", flush=True)
    _rec_kw = {
        "modes": ("shared",),
        "max_iters": 2,
        "dp_limit": 12,
        "dp_frontier_cap": 12,
        "workers": max_workers,
        "impale_max_states": 32,
    }
    res_early, _ = apply_recursive_passive_search("early", res_early, tg, **_rec_kw)
    res_mid, _ = apply_recursive_passive_search(
        "mid", res_mid, tg, protected_shared=set(res_early["alloc_nodes"]), **_rec_kw
    )

    _res_late_pre = res_late
    _res_late_new, _ = apply_recursive_passive_search("late", res_late, tg, **_rec_kw)
    res_late = _res_late_new if _passes_fc_polish_gate("late", _res_late_new) else _res_late_pre
    _res_chase_pre = res_chase
    _res_chase_new, _ = apply_recursive_passive_search("chase", res_chase, tg, **_rec_kw)
    res_chase = _res_chase_new if _passes_fc_polish_gate("chase", _res_chase_new) else _res_chase_pre
    print(f"  [TIMING] recursive passive search done at {time.time() - t0:.1f}s", flush=True)

    # 2. Individual Acts 1-6 Optimization (Reverse-traced Early->Act 6->Act 1 competing vs Forward & Prior!)
    prior_camp_acts = None
    _base_raw_sha: str | None = None
    if _baseline_resolved and Path(_baseline_resolved).is_file():
        try:
            _base_bytes = Path(_baseline_resolved).read_bytes()
            _base_raw_sha = hashlib.sha256(_base_bytes).hexdigest()
            _base_obj = json.loads(_base_bytes.decode("utf-8"))
            prior_camp_acts = (
                (_base_obj.get("campaign_stages") or {}).get("acts") if isinstance(_base_obj, dict) else None
            )
        except (OSError, UnicodeDecodeError, ValueError):
            prior_camp_acts = None
            _base_raw_sha = None
    from sebbuild_poe2.search.metrics import load_checkpoint as _load_ckpt
    from sebbuild_poe2.search.metrics import save_checkpoint as _save_ckpt

    _camp_ckpt_path = (lane_cache / "campaign_stages_ckpt.json") if cache_dir is not None else None
    joint_karui = select_joint_maa_karui_lesson(
        {"early": res_early, "mid": res_mid, "late": res_late, "chase": res_chase}
    )
    _early_for_camp = (
        dict(res_early, karui_lesson=joint_karui)
        if str(res_early.get("karui_lesson", "kaom")) != joint_karui
        else res_early
    )
    _camp_digest = (
        _maa_campaign_checkpoint_digest(
            _early_for_camp,
            joint_karui=joint_karui,
            prior_camp_acts=prior_camp_acts,
            baseline_sha256=_base_raw_sha,
        )
        if _camp_ckpt_path is not None
        else None
    )
    _camp_ck = (
        _load_ckpt(_camp_ckpt_path, expected_run_config_digest=_camp_digest) if _camp_ckpt_path is not None else None
    )
    if _camp_ck is not None and isinstance(_camp_ck.get("camp_res"), dict):
        camp_res = _camp_ck["camp_res"]
        print(f"  [CAMP] Resumed MAA campaign checkpoint from {_camp_ckpt_path}", flush=True)
    else:
        camp_res = CO.optimize_campaign_acts_1_to_6(
            _early_for_camp,
            tg=tg,
            prior_campaign_acts=prior_camp_acts,
            all_endgame_results={"early": _early_for_camp, "mid": res_mid, "late": res_late, "chase": res_chase},
            max_workers=max_workers,
        )
        if _camp_ckpt_path is not None:
            _save_ckpt(_camp_ckpt_path, {"camp_res": camp_res}, run_config_digest=_camp_digest)
    print(f"  [TIMING] campaign_opt done at {time.time() - t0:.1f}s", flush=True)
    synced = B.sync_endgame_with_monotonic_travel(
        res_early,
        res_mid,
        res_late,
        res_chase,
        karui_lesson=joint_karui,
        chase_use_atalui=bool(res_chase.get("chase_use_atalui", False)),
        campaign_result=camp_res,
    )
    print(f"  [TIMING] sync_endgame done at {time.time() - t0:.1f}s", flush=True)
    from sebbuild_poe2.maa_sword import passive_search

    pack = {tier: synced[key] for tier, key in zip(passive_search.TIERS, "EMLC")}
    pack["campaign_stages"] = camp_res

    # If monotonic two-set travel synchronization nudged any unlimited-respec endgame tier (Late/Chase)
    # slightly below a survivability floor (e.g. -10 STR -> -20 Life) or fun_comfort clear floor,
    # try passive repair first (1-iter legality recovery on shared/ws2 so we never run an unguarded
    # greedy boss-only second iteration, followed by pure-clear_dps WS1 ascent if clear_ratio < 0.75).
    def _recover_ws1_clear_floor(
        _t_rec: str,
        _row_rec: dict,
        _tg_rec: v4.TreeGraph,
        *,
        _workers_rec: int = 4,
        _max_rounds_rec: int = 4,
    ) -> dict:
        import concurrent.futures as _cf
        import multiprocessing as _mp

        _cur_row = dict(_row_rec)
        _se_keep = copy.deepcopy(_row_rec.get("search_evidence") or {})
        _cur_clr = float((_cur_row.get("clearing") or {}).get("clear_dps", 0.0))
        if not _cur_row.get("weapon_set_1_nodes"):
            return _row_rec
        _use_pool = _workers_rec > 1 and "fork" in _mp.get_all_start_methods()
        _pool_ctx = (
            _cf.ProcessPoolExecutor(max_workers=_workers_rec, mp_context=_mp.get_context("fork")) if _use_pool else None
        )
        try:
            _pl = _pool_ctx.__enter__() if _pool_ctx is not None else None
            for _rnd in range(_max_rounds_rec):
                _ccur = {str(n) for n in _cur_row["weapon_set_1_nodes"]}
                _cdom = _ws1_ascent_domain(_cur_row, _tg_rec, max_hops=_WS1_ASCENT_MAX_HOPS)
                _probes = [
                    (f"-{n}", _t_rec, dict(_cur_row, weapon_set_1_nodes=sorted(_ccur - {n}, key=int)))
                    for n in sorted(_ccur, key=int)
                ] + [
                    (f"+{n}", _t_rec, dict(_cur_row, weapon_set_1_nodes=sorted(_ccur | {n}, key=int)))
                    for n in sorted(_cdom, key=int)
                    if _is_attr_node(n, v4.RAW_NODES) or _score_maa_passive_node_breakdown(n).clear_score > 0.0
                ]
                _it_res = (
                    _pl.map(_worker_ws1_marginal_clear, _probes, chunksize=4)
                    if _pl is not None
                    else map(_worker_ws1_marginal_clear, _probes)
                )
                _cw: dict[str, float] = {}
                for _ck, _ccl, _clg in _it_res:
                    if _ck[0] == "-":
                        _cw[_ck[1:]] = (_cur_clr - _ccl) if (_ccl is not None and _clg) else _WS1_PROTECT_WEIGHT
                    else:
                        _cw[_ck[1:]] = (_ccl - _cur_clr) if (_ccl is not None and _clg) else 0.0
                _props = _ws1_ascent_proposals(
                    _cur_row, _tg_rec, _cw, max_hops=_WS1_ASCENT_MAX_HOPS, limit=_WS1_ASCENT_EXACT_PER_ROUND
                )
                if not _props:
                    break
                _best_clr = _cur_clr
                _best_row = None
                for _g, _w1 in _props:
                    _cand_p = dict(_cur_row, weapon_set_1_nodes=sorted(_w1, key=int))
                    try:
                        _r_cand, *_ = _replay_tier(_t_rec, _cand_p, impale_max_states=32)
                    except (AssertionError, ValueError, KeyError, RuntimeError):
                        continue
                    _sp_c = _r_cand.get("spirit") or {}
                    _sg_c = _r_cand.get("skill_gem_slots") or {}
                    _leg_c = (
                        meets_all_tier_gates(_r_cand, _t_rec, use_search_margin=False)
                        and _r_cand["bossing"]["sustain_ok"]
                        and _r_cand["clearing"]["clear_sustain_ok"]
                        and all(
                            _r_cand["attributes"][k] >= _r_cand["attributes"]["req_" + k] for k in ("str", "dex", "int")
                        )
                        and float(_sp_c.get("used", 0.0)) <= float(_sp_c.get("total", 0.0))
                        and bool(_sg_c.get("legal", True))
                    )
                    if not _leg_c:
                        continue
                    _ws1_ehp_c, _ = _ws1_ehp_search_est(_t_rec, _r_cand, _cand_p)
                    if _t_rec in MAA_POB_EHP_FLOORS and not meets_pob_ehp_threshold(_t_rec, float(_ws1_ehp_c)):
                        continue
                    _clr_c = float(_r_cand["clearing"]["clear_dps"])
                    if _clr_c > _best_clr * (1.0 + 1e-6):
                        _best_clr = _clr_c
                        _best_row = {
                            **_cur_row,
                            **_r_cand,
                            "weapon_set_1_nodes": sorted(_w1, key=int),
                            "search_evidence": copy.deepcopy(_se_keep),
                        }
                if _best_row is None:
                    break
                _cur_clr = _best_clr
                _cur_row = _best_row

            # If pure WS1 ascent still sits slightly below the fun_comfort clear floor (e.g. 0.747x after
            # monotonic travel sync on a +5 Int support), try legal 1-for-1 shared-leaf swaps that boost
            # clear_dps while keeping full tier legality, attribute hygiene on both weapon sets, and boss_ratio >= 0.75.
            _root_rec = str(_cur_row.get("root_node") or "50986")
            _has_bm_rec = (_cur_row.get("gear_spec") or {}).get("sustain_mode") != "mana"
            for _sh_rnd in range(2):
                if _passes_fc_polish_gate(_t_rec, _cur_row):
                    break
                _alloc_s = {str(n) for n in _cur_row["alloc_nodes"]}
                _ws1_s = {str(n) for n in _cur_row["weapon_set_1_nodes"]}
                _ws2_s = {str(n) for n in _cur_row["weapon_set_2_nodes"]}
                _disc_s = {str(n) for n in (_cur_row.get("disconnected_nodes") or ())}
                _sh_s = _alloc_s - _ws2_s - _disc_s
                _prot_s = {_root_rec} | {
                    n
                    for n in _sh_s
                    if _tg_rec.eff_nodes.get(n, {}).get("isJewelSocket")
                    or _tg_rec.eff_nodes.get(n, {}).get("isKeystone")
                    or _is_attr_node(n, _tg_rec.eff_nodes)
                }
                _rem_cands = [
                    n
                    for n in sorted(_sh_s - _prot_s, key=int)
                    if verify_connected((_sh_s - {n}) | _ws1_s, _root_rec, _tg_rec.adj)
                    and verify_connected((_sh_s - {n}) | _ws2_s, _root_rec, _tg_rec.adj)
                ]
                _forbid_s = _alloc_s | _ws1_s | _disc_s
                _add_cands = sorted(
                    {
                        nb
                        for u in _sh_s
                        for nb in _tg_rec.adj.get(u, ())
                        if nb not in _forbid_s
                        and nb in _tg_rec.eff_nodes
                        and not _is_attr_node(nb, _tg_rec.eff_nodes)
                        and not _tg_rec.eff_nodes[nb].get("ascendancyName")
                        and not _tg_rec.eff_nodes[nb].get("isKeystone")
                        and not _tg_rec.eff_nodes[nb].get("isJewelSocket")
                        and not _tg_rec.eff_nodes[nb].get("isMastery")
                        and str(_tg_rec.eff_nodes[nb].get("name") or "").strip()
                        != str(_cur_row.get("anoint_name") or "").strip()
                        and _score_maa_passive_node_breakdown(nb).clear_score > 0.0
                    },
                    key=lambda n: -_score_maa_passive_node_breakdown(n).clear_score,
                )[:14]
                _rem_cands.sort(key=lambda n: _score_maa_passive_node_breakdown(n).clear_score)
                _rem_cands = _rem_cands[:12]
                _best_sh_clr = _cur_clr
                _best_sh_row = None
                _rm_ref = (_se_keep.get("damage_optimum_ref") or {}) if isinstance(_se_keep, dict) else {}
                _thr_ref = float(_rm_ref.get("threshold_frac", fc.MIN_DAMAGE_FLOOR_FRAC))
                for _rn in _rem_cands:
                    for _an in _add_cands:
                        _new_sh = (_sh_s - {_rn}) | {_an}
                        if not (
                            verify_connected(_new_sh | _ws1_s, _root_rec, _tg_rec.adj)
                            and verify_connected(_new_sh | _ws2_s, _root_rec, _tg_rec.adj)
                            and audit_attribute_node_hygiene(
                                _new_sh | _ws1_s, _tg_rec.adj, _tg_rec.eff_nodes, root=_root_rec
                            ).is_clean
                            and audit_attribute_node_hygiene(
                                _new_sh | _ws2_s, _tg_rec.adj, _tg_rec.eff_nodes, root=_root_rec
                            ).is_clean
                            and not has_dead_ws1_leaf(
                                _new_sh,
                                _ws1_s,
                                _tg_rec.adj,
                                _tg_rec.eff_nodes,
                                root=_root_rec,
                                has_blood_magic=_has_bm_rec,
                            )
                        ):
                            continue
                        _new_alloc = sorted(_new_sh | _ws2_s | _disc_s, key=int)
                        _cand_sh = {**_cur_row, "alloc_nodes": _new_alloc}
                        try:
                            _r_sh, *_ = _replay_tier(_t_rec, _cand_sh, impale_max_states=16)
                        except (AssertionError, ValueError, KeyError, RuntimeError):
                            continue
                        _sp_s = _r_sh.get("spirit") or {}
                        _sg_s = _r_sh.get("skill_gem_slots") or {}
                        _leg_s = (
                            meets_all_tier_gates(_r_sh, _t_rec, use_search_margin=False)
                            and _r_sh["bossing"]["sustain_ok"]
                            and _r_sh["clearing"]["clear_sustain_ok"]
                            and all(
                                _r_sh["attributes"][k] >= _r_sh["attributes"]["req_" + k] for k in ("str", "dex", "int")
                            )
                            and float(_sp_s.get("used", 0.0)) <= float(_sp_s.get("total", 0.0))
                            and bool(_sg_s.get("legal", True))
                        )
                        if not _leg_s:
                            continue
                        if _rm_ref:
                            _s_v = float(_r_sh["offense"]["std"]["eff_dps_32m"])
                            _e_v = float(_r_sh["offense"]["exp"]["eff_dps_32m"])
                            if (
                                _s_v < _thr_ref * float(_rm_ref["opt_boss_std"])
                                or _e_v < _thr_ref * float(_rm_ref["opt_boss_exp"])
                                or min(_s_v, _e_v) < _thr_ref * float(_rm_ref["opt_boss_min"])
                            ):
                                continue
                        _ws1_ehp_s, _ = _ws1_ehp_search_est(_t_rec, _r_sh, _cand_sh)
                        if _t_rec in MAA_POB_EHP_FLOORS and not meets_pob_ehp_threshold(_t_rec, float(_ws1_ehp_s)):
                            continue
                        _clr_s = float(_r_sh["clearing"]["clear_dps"])
                        if _clr_s > _best_sh_clr * (1.0 + 1e-6):
                            _best_sh_clr = _clr_s
                            _best_sh_row = {
                                **_cur_row,
                                **_r_sh,
                                "alloc_nodes": _new_alloc,
                                "search_evidence": copy.deepcopy(_se_keep),
                            }
                if _best_sh_row is None:
                    break
                _cur_clr = _best_sh_clr
                _cur_row = _best_sh_row
        finally:
            if _pool_ctx is not None:
                _pool_ctx.__exit__(None, None, None)
        return _cur_row

    _repaired_sync = False
    for _rep_t in ("late", "chase"):
        _ev_sync = _eval_endgame_passive_candidate(pack[_rep_t], tier=_rep_t)
        if not _ev_sync or not _ev_sync["legal"]:
            try:
                _rep_res, _ = apply_recursive_passive_search(
                    _rep_t,
                    pack[_rep_t],
                    tg,
                    modes=("shared", "ws2"),
                    max_iters=1,
                    max_hops=6,
                    dp_limit=12,
                    dp_frontier_cap=16,
                    workers=max_workers,
                    impale_max_states=32,
                )
                pack[_rep_t] = _rep_res
                _repaired_sync = True
            except ValueError:
                pass
        if not _passes_fc_polish_gate(_rep_t, pack[_rep_t]):
            _clr_before = float((pack[_rep_t].get("clearing") or {}).get("clear_dps", 0.0))
            _rep_ws1 = _recover_ws1_clear_floor(_rep_t, pack[_rep_t], tg, _workers_rec=max_workers)
            _clr_after = float((_rep_ws1.get("clearing") or {}).get("clear_dps", 0.0))
            if _clr_after > _clr_before * (1.0 + 1e-6):
                pack[_rep_t] = _rep_ws1
                _repaired_sync = True
                print(
                    f"  [{_rep_t.upper():5s}] Post-sync WS1 clear recovery {_clr_before:,.0f} -> {_clr_after:,.0f}",
                    flush=True,
                )
    if _repaired_sync:
        synced = B.sync_endgame_with_monotonic_travel(
            pack["early"],
            pack["mid"],
            pack["late"],
            pack["chase"],
            karui_lesson=joint_karui,
            chase_use_atalui=bool(pack["chase"].get("chase_use_atalui", False)),
            campaign_result=camp_res,
        )
        for _tier_s, _key_s in zip(passive_search.TIERS, "EMLC", strict=True):
            pack[_tier_s] = synced[_key_s]
        pack["campaign_stages"] = camp_res
        print(f"  [TIMING] post-sync repair done at {time.time() - t0:.1f}s", flush=True)
    deep_polish = os.environ.get("MAA_DEEP_PASSIVE_POLISH", "0").strip().lower() in ("1", "true", "yes")
    if deep_polish:
        joint = passive_search.polish_progression(pack, workers=max_workers, broad=False, max_polish_passes=1)
        print(f"  [TIMING] polish_progression done at {time.time() - t0:.1f}s", flush=True)
    else:
        joint = []
    _anoints_before = {tier: pack[tier].get("anoint_name") for tier in passive_search.TIERS}
    passive_search.refine_anoints(pack, workers=max_workers)
    print(f"  [TIMING] refine_anoints done at {time.time() - t0:.1f}s", flush=True)
    if any(pack[tier].get("anoint_name") != _anoints_before[tier] for tier in passive_search.TIERS):
        synced = B.sync_endgame_with_monotonic_travel(
            pack["early"],
            pack["mid"],
            pack["late"],
            pack["chase"],
            karui_lesson=joint_karui,
            chase_use_atalui=bool(pack["chase"].get("chase_use_atalui", False)),
            campaign_result=camp_res,
        )
        for _tier_a, _key_a in zip(passive_search.TIERS, "EMLC", strict=True):
            pack[_tier_a] = synced[_key_a]
        pack["campaign_stages"] = camp_res
        print(f"  [TIMING] post-anoint sync done at {time.time() - t0:.1f}s", flush=True)
    if deep_polish:
        timing = passive_search.retime_campaign(pack, workers=max_workers)
        print(f"  [TIMING] retime_campaign done at {time.time() - t0:.1f}s", flush=True)
        synced, loadout_history = passive_search.retune_campaign_progression(
            pack, workers=max_workers, max_outer=1, max_inner=1, recombinations=60
        )
        print(f"  [TIMING] retune_campaign_progression done at {time.time() - t0:.1f}s", flush=True)
        joint.extend(loadout_history)
        settled_timing = passive_search.retime_campaign(pack, workers=max_workers, both_sets=True)
        print(f"  [TIMING] retime_campaign(both_sets) done at {time.time() - t0:.1f}s", flush=True)
        if settled_timing[-1]["weapon_set_replay"]["accepted"]:
            synced, loadout_history = passive_search.retune_campaign_progression(
                pack, workers=max_workers, max_outer=1, max_inner=1, recombinations=0
            )
            joint.extend(loadout_history)
        for tier, key in zip(passive_search.TIERS, "EMLC", strict=True):
            pack[tier] = synced[key]
        print(f"  [TIMING] anoint/retime/retune done at {time.time() - t0:.1f}s", flush=True)
        passive_search.refine_jewels(pack, workers=max_workers)
        print(f"  [TIMING] refine_jewels done at {time.time() - t0:.1f}s", flush=True)
        sword_changed = passive_search.refine_physical_swords(pack, workers=max_workers)
        print(f"  [TIMING] refine_physical_swords done at {time.time() - t0:.1f}s", flush=True)
        settled_swaps = passive_search.refine_weapon_sets(pack, workers=max_workers)
        print(f"  [TIMING] refine_weapon_sets done at {time.time() - t0:.1f}s", flush=True)
        if (
            sword_changed
            or any(trial["added"] for trial in settled_swaps)
            or any(
                step["before"] != step["after"]
                for tier in passive_search.TIERS
                for step in pack[tier]["search_evidence"]["settled_jewel_search"]
            )
        ):
            synced = passive_search.replay_progression(pack)
            for tier, key in zip(passive_search.TIERS, "EMLC", strict=True):
                pack[tier] = synced[key]
            # New equipment or weapon branches can change which shared nodes are
            # valuable. A winning exchange can itself open another useful path.
            # Only Early and Mid have a capped transition between endgame tiers.
            active = (7, 8, 9, 10)
            for attempt in range(1):
                routes, evidence = passive_search.search_progression(
                    pack,
                    workers=max_workers,
                    active_stages=active,
                    reroute_start=True,
                    recombinations=120,
                    recombination_seed=20261217 + attempt,
                )
                changed = {
                    i
                    for i, tier in enumerate(passive_search.TIERS, 7)
                    if set(routes[i - 1]) != set(pack[tier]["alloc_nodes"])
                }
                if not changed or not passive_search.apply_shared_upgrade(pack, routes):
                    break
                synced = passive_search.replay_progression(pack)
                for tier, key in zip(passive_search.TIERS, "EMLC", strict=True):
                    pack[tier] = synced[key]
                joint.append(evidence)
                if changed & {7, 8}:
                    changed.update((7, 8))
                active = tuple(sorted(changed))
            joint.append(passive_search.search_progression(pack, workers=max_workers, max_changes=0)[1])
    else:
        sword_changed = passive_search.refine_physical_swords(pack, workers=max_workers, tiers=("late", "chase"))
        print(f"  [TIMING] refine_physical_swords(late,chase) done at {time.time() - t0:.1f}s", flush=True)
        settled_timing = []
        timing = []
        settled_swaps = []
        anoint_changed = any(pack[tier].get("anoint_name") != _anoints_before[tier] for tier in passive_search.TIERS)
        if sword_changed or anoint_changed:
            synced = passive_search.replay_progression(pack)
            for tier, key in zip(passive_search.TIERS, "EMLC", strict=True):
                pack[tier] = synced[key]
            print(f"  [TIMING] replay_progression done at {time.time() - t0:.1f}s", flush=True)

    # Never discard a superior, replay-verified, respec-legal incumbent Acts 1-6 / Early / Mid progression
    # (Mid -> Late is unlimited respec, so Early/Mid/Campaign can be preserved independently of Late/Chase!).
    if (
        isinstance(incumbent_snapshot_raw, dict)
        and isinstance(incumbent_snapshot_raw.get("early"), dict)
        and isinstance(incumbent_snapshot_raw.get("mid"), dict)
        and isinstance(incumbent_snapshot_raw.get("campaign_stages"), dict)
    ):
        try:
            inc_pack = {
                "early": copy.deepcopy(incumbent_snapshot_raw["early"]),
                "mid": copy.deepcopy(incumbent_snapshot_raw["mid"]),
                "late": copy.deepcopy(synced["L"]),
                "chase": copy.deepcopy(synced["C"]),
                "campaign_stages": copy.deepcopy(incumbent_snapshot_raw["campaign_stages"]),
            }
            # Strip dead Open Wound from 0%-bleed Sand Scour & prune any dead WS1 leaves (19802/9046) on incumbent Early/Mid!
            for _inc_t in ("early", "mid"):
                _inc_r = inc_pack[_inc_t]
                _inc_ss_l = (_inc_r.get("searched_supports") or {}).get("Sand Scour")
                if (
                    isinstance(_inc_ss_l, list)
                    and "Open Wound" in _inc_ss_l
                    and float(_inc_r.get("bleed_chance_pct", 0.0)) <= 0.0
                ):
                    _rep_ss = [s for s in _inc_ss_l if s != "Open Wound"]
                    for _cand_s in ("Efficiency II", "Brutality II", "Perpetual Charge", "Heft"):
                        if len(_rep_ss) < len(_inc_ss_l) and _cand_s not in _rep_ss:
                            _rep_ss.append(_cand_s)
                    _inc_r["searched_supports"]["Sand Scour"] = _rep_ss
                _inc_sh = set(_inc_r.get("alloc_nodes") or ()) - set(_inc_r.get("weapon_set_2_nodes") or ())
                _inc_w1 = set(_inc_r.get("weapon_set_1_nodes") or ())
                if has_dead_ws1_leaf(_inc_sh, _inc_w1, tg.adj, tg.eff_nodes, has_blood_magic=(_inc_t != "early")):
                    _inc_r_fixed, _ = apply_recursive_passive_search(
                        _inc_t,
                        _inc_r,
                        tg,
                        modes=("ws1",),
                        max_iters=3,
                        workers=max_workers,
                    )
                    inc_pack[_inc_t] = _inc_r_fixed
            # Re-optimize incumbent campaign_stages freshly if stale (disconnected asc, Act 4 != 4 pts, Spirit > quest cap, or A6->E travel flips)!
            _inc_camp_acts = (inc_pack.get("campaign_stages") or {}).get("acts") or {}
            _inc_a6e_flips = int(
                ((incumbent_snapshot_raw.get("progression_audit") or {}).get("Act 6 → Early") or {}).get(
                    "travel_flips", 0
                )
            )
            _inc_camp_stale = (
                len(_inc_camp_acts) != 6
                or _inc_a6e_flips > 0
                or any(
                    (
                        int(_inc_camp_acts.get(f"act_{_ai}", {}).get("asc_pts", -1))
                        != int(CO.CAMPAIGN_STAGE_SPECS[_ai]["asc_pts"])
                    )
                    or not CO.verify_ascendancy_connected(_inc_camp_acts.get(f"act_{_ai}", {}).get("asc_nodes") or ())
                    or int(
                        ((_inc_camp_acts.get(f"act_{_ai}", {}).get("metrics") or {}).get("spirit") or {}).get(
                            "used", 999
                        )
                    )
                    > int(CO.CAMPAIGN_STAGE_SPECS[_ai]["spirit_cap"])
                    or (
                        any(
                            b[0] == "Combat Frenzy"
                            for b in (
                                (_inc_camp_acts.get(f"act_{_ai}", {}).get("skill_setup") or {}).get("buffs") or ()
                            )
                        )
                        and not CO._has_campaign_frenzy_source(
                            _inc_camp_acts.get(f"act_{_ai}", {}).get("skill_setup") or {}, ()
                        )
                    )
                    or (
                        _ai >= 5
                        and (
                            "Concentrated Area"
                            in (
                                (
                                    (_inc_camp_acts.get(f"act_{_ai}", {}).get("skill_setup") or {}).get("main_boss")
                                    or ("", ())
                                )[1]
                            )
                            or not (
                                {
                                    b[0]
                                    for b in (
                                        (_inc_camp_acts.get(f"act_{_ai}", {}).get("skill_setup") or {}).get("buffs")
                                        or ()
                                    )
                                }
                                & {"Bloodied Blade", "Sand Scour"}
                            )
                            or not (
                                {
                                    b[0]
                                    for b in (
                                        (_inc_camp_acts.get(f"act_{_ai}", {}).get("skill_setup") or {}).get("buffs")
                                        or ()
                                    )
                                }
                                & {"Combat Frenzy", "Sniper's Mark"}
                            )
                        )
                    )
                    for _ai in range(1, 7)
                )
            )
            if _inc_camp_stale:
                inc_pack["campaign_stages"] = CO.optimize_campaign_acts_1_to_6(
                    inc_pack["early"],
                    tg=tg,
                    all_endgame_results={
                        "early": inc_pack["early"],
                        "mid": inc_pack["mid"],
                        "late": inc_pack["late"],
                        "chase": inc_pack["chase"],
                    },
                    max_workers=max_workers,
                )
            # Upgrade incumbent Early from 70/100 Spirit `hob_vit2` to 100/100 `hob_attr_vit2` (Attrition T4/Lv10, 30 Sp!)
            # whenever legal and strictly higher Early objective (zero downside, zero respec!).
            _inc_e0 = inc_pack["early"]
            if str(_inc_e0.get("spirit_preset") or "") == "hob_vit2":
                try:
                    _p_ea = _make_fc_variant_payload(_inc_e0, sp_pre="hob_attr_vit2", drop_travel=True)
                    _r_ea, _, _, _, _ = _replay_tier("early", _p_ea)
                    _p_e0 = _make_fc_variant_payload(_inc_e0, drop_travel=True)
                    _r_e0, _, _, _, _ = _replay_tier("early", _p_e0)
                    if (
                        meets_survivability_floors(_r_ea, "early")
                        and _r_ea["offense"]["sustain_detail"].get("sustain_ok", False)
                        and _r_ea["clearing"]["clear_sustain_ok"]
                        and float(_r_ea["spirit"]["used"]) <= float(_r_ea["spirit"]["total"])
                        and _eval_rank_key(_r_ea, "early")[2] > _eval_rank_key(_r_e0, "early")[2] + 1e-6
                    ):
                        _inc_e0["spirit_preset"] = "hob_attr_vit2"
                except (ValueError, RuntimeError, KeyError):
                    pass
            inc_synced = passive_search.replay_progression(inc_pack)
            inc_e, inc_m = inc_synced["E"], inc_synced["M"]
            inc_camp = inc_pack["campaign_stages"]
            inc_acts = inc_camp.get("acts") or {}
            inc_tmaps = inc_synced["travel_maps_by_stage"]
            # Verify all Early/Mid hard gates & campaign legality & respec caps (0 Acts 1-6, <=10 A6->E, <=10 E->M).
            inc_legal = True
            for _it, _ir in (("early", inc_e), ("mid", inc_m)):
                if not meets_survivability_floors(_ir, _it):
                    inc_legal = False
                if not (
                    _ir["offense"]["sustain_detail"].get("sustain_ok", False) and _ir["clearing"]["clear_sustain_ok"]
                ):
                    inc_legal = False
                if float(_ir["spirit"]["used"]) > float(_ir["spirit"]["total"]):
                    inc_legal = False
                if not bool((_ir.get("skill_gem_slots") or {}).get("legal", True)):
                    inc_legal = False
                # Reject stale incumbents carrying dead Body Armour jewel prefixes on 0-Armour Cloak of Flame!
                if str((_ir.get("gear_spec") or {}).get("body_mode") or "") == "cloak_of_flame":
                    for _jw_d in (_ir.get("jewel_summary") or {}).get("jewels") or ():
                        _jw_mods = list(_jw_d.get("prefixes") or ()) + list(_jw_d.get("mods") or ())
                        if any(
                            isinstance(_jm, dict)
                            and (
                                _jm.get("mod_key") == "armour_body_armour"
                                or _jm.get("stat_key") in ("body_armour_pct", "armour_body_armour")
                            )
                            for _jm in _jw_mods
                        ):
                            inc_legal = False
                if (
                    _it == "early"
                    and not str(_ir.get("anoint_name") or "").strip()
                    and str(pack["early"].get("anoint_name") or "").strip()
                ):
                    inc_legal = False
                # Reject stale incumbents carrying dead Open Wound on 0%-bleed Sand Scour!
                if (
                    "Open Wound" in ((_ir.get("searched_supports") or {}).get("Sand Scour") or ())
                    and float(_ir.get("bleed_chance_pct", 0.0)) <= 0.0
                ):
                    inc_legal = False
                _iled = (_ir.get("search_evidence") or {}).get("whole_build_cost_ledger") or {}
                if _iled and not _iled.get("within_known_budget_gate", False):
                    inc_legal = False
            if inc_legal and len(inc_acts) == 6:
                _inc_karui = str(inc_e.get("karui_lesson", "kaom"))
                for _ai in range(1, 7):
                    _ar = inc_acts[f"act_{_ai}"]
                    _clr_n = sorted(
                        (set(inc_synced["camp_trees"][_ai]) - set(inc_synced["ws2_by_stage"].get(_ai, ())))
                        | set(inc_synced["ws1_by_stage"].get(_ai, ())),
                        key=int,
                    )
                    _ev_a = CO.evaluate_campaign_act(
                        _ai,
                        inc_synced["camp_trees"][_ai],
                        _ar["weapon_base"],
                        _ar["gear_profile"],
                        _ar["skill_setup"],
                        _ar["asc_nodes"],
                        travel_map_override=inc_tmaps[_ai],
                        clear_nodes=_clr_n,
                        jewel_loadout=B.build_campaign_jewels(_ai, inc_synced["camp_trees"][_ai]),
                        karui_lesson=_inc_karui,
                    )
                    if not _ev_a.get("legal"):
                        inc_legal = False
                        break
                    if _ai >= 2:
                        _rep_aa = B.measure_complete_stage_respec(
                            inc_synced["camp_trees"][_ai - 1],
                            inc_synced["camp_trees"][_ai],
                            prev_ws1=inc_synced["ws1_by_stage"].get(_ai - 1, ()),
                            next_ws1=inc_synced["ws1_by_stage"].get(_ai, ()),
                            prev_travel=inc_tmaps[_ai - 1],
                            next_travel=inc_tmaps[_ai],
                        )
                        if _rep_aa.respec_points > 0:
                            inc_legal = False
                            break
                if inc_legal:
                    _inc_camp_asc = inc_synced.get("camp_asc_stages") or B.ASC_STAGES
                    _rep_a6e = B.measure_complete_stage_respec(
                        inc_synced["camp_trees"][6],
                        inc_e["alloc_nodes"],
                        prev_ws1=inc_synced["ws1_by_stage"].get(6, ()),
                        next_ws1=inc_e["weapon_set_1_nodes"],
                        next_disc=inc_e.get("disconnected_nodes") or (),
                        prev_asc=_inc_camp_asc[6],
                        next_asc=list(inc_e.get("asc_nodes") or ()),
                        prev_travel=inc_tmaps[6],
                        next_travel=inc_tmaps[7],
                    )
                    _rep_em = B.measure_complete_stage_respec(
                        inc_e["alloc_nodes"],
                        inc_m["alloc_nodes"],
                        prev_ws1=inc_e["weapon_set_1_nodes"],
                        next_ws1=inc_m["weapon_set_1_nodes"],
                        prev_disc=inc_e.get("disconnected_nodes") or (),
                        next_disc=inc_m.get("disconnected_nodes") or (),
                        prev_asc=list(inc_e.get("asc_nodes") or ()),
                        next_asc=list(inc_m.get("asc_nodes") or ()),
                        prev_travel=inc_tmaps[7],
                        next_travel=inc_tmaps[8],
                    )
                    if _rep_a6e.respec_points > 10 or _rep_em.respec_points > 10:
                        inc_legal = False
            else:
                inc_legal = False

            if inc_legal:

                def _camp_score(acts_map: Mapping[str, dict]) -> float:
                    """Authoritative sum of area-aware Acts 1-6 campaign objectives (`CO.evaluate_campaign_act`)."""
                    sc = 0.0
                    for _i in range(1, 7):
                        _m = (acts_map.get(f"act_{_i}") or {}).get("metrics") or {}
                        sc += float(_m.get("objective", -1e9))
                    return sc

                new_em_obj = _eval_rank_key(synced["E"], "early")[2] + _eval_rank_key(synced["M"], "mid")[2]
                inc_em_obj = _eval_rank_key(inc_e, "early")[2] + _eval_rank_key(inc_m, "mid")[2]
                new_c_sc = _camp_score((camp_res or {}).get("acts") or {})
                inc_c_sc = _camp_score(inc_acts)
                inc_strictly_better_both = (
                    inc_em_obj >= new_em_obj - 1e-6
                    and inc_c_sc >= new_c_sc - 1e-6
                    and (inc_em_obj > new_em_obj + 1e-6 or inc_c_sc > new_c_sc + 1e-6)
                )
                if inc_em_obj >= new_em_obj - 1e-6:
                    # Whenever incumbent Early/Mid ties or beats new Early/Mid, ALWAYS also test fresh
                    # area-aware campaign optimization anchored to incumbent Early so a stale pre-overhaul
                    # campaign pack never suppresses newer campaign skill/Spirit/support upgrades!
                    _same_early_anchor = (
                        inc_e.get("alloc_nodes") == synced["E"].get("alloc_nodes")
                        and inc_e.get("weapon_set_1_nodes") == synced["E"].get("weapon_set_1_nodes")
                        and inc_e.get("weapon_set_2_nodes") == synced["E"].get("weapon_set_2_nodes")
                        and inc_e.get("karui_lesson") == synced["E"].get("karui_lesson")
                        and inc_m.get("alloc_nodes") == synced["M"].get("alloc_nodes")
                    )
                    _inc_fresh_camp = (
                        camp_res
                        if _same_early_anchor
                        else CO.optimize_campaign_acts_1_to_6(
                            inc_e,
                            tg=tg,
                            prior_campaign_acts=prior_camp_acts,
                            all_endgame_results={
                                "early": inc_pack["early"],
                                "mid": inc_pack["mid"],
                                "late": synced["L"],
                                "chase": synced["C"],
                            },
                            max_workers=max_workers,
                        )
                    )

                    def _camp_acts_sig(cs_d: dict | None) -> tuple:
                        acts_d = (cs_d or {}).get("acts") or {}
                        return tuple(
                            (
                                tuple(acts_d.get(f"act_{i}", {}).get("alloc_nodes") or ()),
                                acts_d.get(f"act_{i}", {}).get("weapon_base"),
                                acts_d.get(f"act_{i}", {}).get("gear_profile"),
                                acts_d.get(f"act_{i}", {}).get("skill_setup"),
                                tuple(acts_d.get(f"act_{i}", {}).get("asc_nodes") or ()),
                            )
                            for i in range(1, 7)
                        )

                    if _camp_acts_sig(_inc_fresh_camp) == _camp_acts_sig(inc_pack.get("campaign_stages")):
                        _hyb_synced = inc_synced
                        _hyb_camp = inc_camp
                    else:
                        _hyb_pack = {
                            "early": copy.deepcopy(inc_pack["early"]),
                            "mid": copy.deepcopy(inc_pack["mid"]),
                            "late": copy.deepcopy(synced["L"]),
                            "chase": copy.deepcopy(synced["C"]),
                            "campaign_stages": _inc_fresh_camp,
                        }
                        _hyb_synced = passive_search.replay_progression(_hyb_pack)
                        _hyb_camp = _inc_fresh_camp
                    _hyb_tm = _hyb_synced["travel_maps_by_stage"]
                    _hyb_rep_a6e = B.measure_complete_stage_respec(
                        _hyb_synced["camp_trees"][6],
                        _hyb_synced["E"]["alloc_nodes"],
                        prev_ws1=_hyb_synced["ws1_by_stage"].get(6, ()),
                        next_ws1=_hyb_synced["E"]["weapon_set_1_nodes"],
                        next_disc=_hyb_synced["E"].get("disconnected_nodes") or (),
                        prev_asc=(_hyb_synced.get("camp_asc_stages") or B.ASC_STAGES)[6],
                        next_asc=list(_hyb_synced["E"].get("asc_nodes") or ()),
                        prev_travel=_hyb_tm[6],
                        next_travel=_hyb_tm[7],
                    )
                    _hyb_ws_a6e = _audit_ws_reassignments(
                        _hyb_synced["camp_trees"][6],
                        _hyb_synced["ws1_by_stage"].get(6, ()),
                        _hyb_synced["ws2_by_stage"].get(6, ()),
                        _hyb_synced["E"]["alloc_nodes"],
                        _hyb_synced["E"]["weapon_set_1_nodes"],
                        _hyb_synced["E"]["weapon_set_2_nodes"],
                    )
                    _hyb_comb_a6e = len(
                        set(_hyb_rep_a6e.removed_nodes)
                        | set(_hyb_rep_a6e.travel_flips)
                        | {m["node"] for m in _hyb_ws_a6e["ws_reassignments"]}
                    )
                    _hyb_rep_em = B.measure_complete_stage_respec(
                        _hyb_synced["E"]["alloc_nodes"],
                        _hyb_synced["M"]["alloc_nodes"],
                        prev_ws1=_hyb_synced["E"]["weapon_set_1_nodes"],
                        next_ws1=_hyb_synced["M"]["weapon_set_1_nodes"],
                        prev_disc=_hyb_synced["E"].get("disconnected_nodes") or (),
                        next_disc=_hyb_synced["M"].get("disconnected_nodes") or (),
                        prev_asc=list(_hyb_synced["E"].get("asc_nodes") or ()),
                        next_asc=list(_hyb_synced["M"].get("asc_nodes") or ()),
                        prev_travel=_hyb_tm[7],
                        next_travel=_hyb_tm[8],
                    )
                    _hyb_ws_em = _audit_ws_reassignments(
                        _hyb_synced["E"]["alloc_nodes"],
                        _hyb_synced["E"]["weapon_set_1_nodes"],
                        _hyb_synced["E"]["weapon_set_2_nodes"],
                        _hyb_synced["M"]["alloc_nodes"],
                        _hyb_synced["M"]["weapon_set_1_nodes"],
                        _hyb_synced["M"]["weapon_set_2_nodes"],
                    )
                    _hyb_comb_em = len(
                        set(_hyb_rep_em.removed_nodes)
                        | set(_hyb_rep_em.travel_flips)
                        | {m["node"] for m in _hyb_ws_em["ws_reassignments"]}
                    )
                    _hyb_em_obj = (
                        _eval_rank_key(_hyb_synced["E"], "early")[2] + _eval_rank_key(_hyb_synced["M"], "mid")[2]
                    )
                    _hyb_c_sc = _camp_score((_hyb_camp or {}).get("acts") or {})
                    if (
                        _hyb_comb_a6e <= 10
                        and _hyb_comb_em <= 10
                        and _hyb_em_obj >= new_em_obj - 1e-6
                        and _hyb_c_sc >= inc_c_sc - 1e-6
                        and (_hyb_em_obj + _hyb_c_sc) >= (new_em_obj + new_c_sc) - 1e-6
                    ):
                        synced = _hyb_synced
                        camp_res = _hyb_camp
                        joint_karui = str(_hyb_synced["E"].get("karui_lesson", joint_karui))
                        for tier, key in zip(passive_search.TIERS, "EMLC", strict=True):
                            pack[tier] = synced[key]
                        pack["campaign_stages"] = camp_res
                        print(
                            f"  [PROG] Preserved superior incumbent Early/Mid with fresh area-aware Acts 1-6 "
                            f"(EM obj hyb={_hyb_em_obj:.4f} vs new={new_em_obj:.4f}; area-aware camp hyb={_hyb_c_sc:.3f} vs inc={inc_c_sc:.3f}, new={new_c_sc:.3f})",
                            flush=True,
                        )
                    elif inc_strictly_better_both:
                        synced = inc_synced
                        camp_res = inc_camp
                        joint_karui = str(inc_e.get("karui_lesson", joint_karui))
                        for tier, key in zip(passive_search.TIERS, "EMLC", strict=True):
                            pack[tier] = synced[key]
                        pack["campaign_stages"] = camp_res
                        print(
                            f"  [PROG] Preserved superior incumbent Acts 1-6 / Early / Mid progression "
                            f"(EM obj inc={inc_em_obj:.4f} vs new={new_em_obj:.4f}; area-aware camp inc={inc_c_sc:.3f} vs new={new_c_sc:.3f})",
                            flush=True,
                        )
                    else:
                        print(
                            f"  [PROG] Kept new Early/Mid + area-aware Acts 1-6 over incumbent "
                            f"(EM obj new={new_em_obj:.4f} vs inc={inc_em_obj:.4f}; area-aware camp new={new_c_sc:.3f} vs inc={inc_c_sc:.3f}, hyb={_hyb_c_sc:.3f})",
                            flush=True,
                        )
        except (ValueError, RuntimeError, AssertionError, KeyError) as _exc_inc:
            print(f"  [PROG] Incumbent Acts 1-6 / Early / Mid preservation skipped: {_exc_inc}", flush=True)
    for tier, key in (("early", "E"), ("mid", "M")):
        synced[key] = refine_cyclone_mobility_slot(tier, synced[key])
        pack[tier] = synced[key]
    res_early, res_mid, res_late, res_chase = synced["E"], synced["M"], synced["L"], synced["C"]

    # 4. Hard final acceptance gates across ALL 4 endgame tiers (floors, sustain, Spirit, Attribute hygiene!)
    for t_lbl, r_fin in (("early", res_early), ("mid", res_mid), ("late", res_late), ("chase", res_chase)):
        assert_survivability_floors_met(r_fin, t_lbl)
        assert r_fin["offense"]["sustain_detail"].get("sustain_ok", False), f"{t_lbl} failed sustain gate!"
        assert r_fin["clearing"]["clear_sustain_ok"], f"{t_lbl} failed clear sustain gate!"
        assert r_fin["spirit"]["used"] <= r_fin["spirit"]["total"], f"{t_lbl} exceeded Spirit cap!"
        assert bool((r_fin.get("skill_gem_slots") or {}).get("legal", True)), (
            f"{t_lbl} exceeded Skill Gem Slots cap: {r_fin.get('skill_gem_slots')}"
        )
        if str((r_fin.get("gear_spec") or {}).get("body_mode") or "") == "cloak_of_flame":
            for _jw_f in (r_fin.get("jewel_summary") or {}).get("jewels") or ():
                _f_mods = list(_jw_f.get("prefixes") or ()) + list(_jw_f.get("mods") or ())
                assert not any(
                    isinstance(_fm, dict)
                    and (
                        _fm.get("mod_key") == "armour_body_armour"
                        or _fm.get("stat_key") in ("body_armour_pct", "armour_body_armour")
                    )
                    for _fm in _f_mods
                ), f"{t_lbl} carries dead Body Armour jewel prefix on Cloak of Flame: {_jw_f}"
        s2_rep = audit_attribute_node_hygiene(r_fin["alloc_nodes"], tg.adj, tg.eff_nodes, root="50986")
        assert s2_rep.is_clean, f"{t_lbl} Set II failed attribute hygiene: {s2_rep}"
        s1_nodes = (set(r_fin["alloc_nodes"]) - set(r_fin["weapon_set_2_nodes"])) | set(r_fin["weapon_set_1_nodes"])
        s1_rep = audit_attribute_node_hygiene(s1_nodes, tg.adj, tg.eff_nodes, root="50986")
        assert s1_rep.is_clean, f"{t_lbl} Set I failed attribute hygiene: {s1_rep}"

    # 5. Complete-allocation respec + separate shared/ws1/ws2 reassignment audit across ALL constrained transitions!
    tmaps = synced["travel_maps_by_stage"]
    prog_audit: dict[str, dict] = {}
    camp_asc_by_act = synced.get("camp_asc_stages") or B.ASC_STAGES
    _asc_pts_by_act = {1: 0, 2: 2, 3: 4, 4: 4, 5: 6, 6: 6}

    def _asc_diff(prev_a: Iterable[str], next_a: Iterable[str]) -> dict:
        pa = {str(n) for n in prev_a} - {"62386", "39383"}
        na = {str(n) for n in next_a} - {"62386", "39383"}
        rem_a = sorted(pa - na, key=int)
        add_a = sorted(na - pa, key=int)
        return {
            "asc_removed": rem_a,
            "asc_added": add_a,
            "asc_respec_points": len(rem_a),
        }

    for a_prev in range(1, 6):
        a_next = a_prev + 1
        ws1_p = synced["ws1_by_stage"].get(a_prev, ())
        ws2_p = synced["ws2_by_stage"].get(a_prev, ())
        ws1_n = synced["ws1_by_stage"].get(a_next, ())
        ws2_n = synced["ws2_by_stage"].get(a_next, ())
        asc_p = camp_asc_by_act[_asc_pts_by_act[a_prev]]
        asc_n = camp_asc_by_act[_asc_pts_by_act[a_next]]
        rep_c = B.measure_complete_stage_respec(
            synced["camp_trees"][a_prev],
            synced["camp_trees"][a_next],
            prev_ws1=ws1_p,
            next_ws1=ws1_n,
            prev_asc=asc_p,
            next_asc=asc_n,
            prev_travel=tmaps[a_prev],
            next_travel=tmaps[a_next],
        )
        M.assert_stage_respec_legal(f"Act {a_prev} → Act {a_next}", rep_c)
        ws_aud = _audit_ws_reassignments(
            synced["camp_trees"][a_prev],
            ws1_p,
            ws2_p,
            synced["camp_trees"][a_next],
            ws1_n,
            ws2_n,
        )
        assert ws_aud["ws_reassignments_count"] == 0, (
            f"Act {a_prev} -> Act {a_next} has non-zero WS reassignments: {ws_aud['ws_reassignments']}"
        )
        asc_d = _asc_diff(asc_p, asc_n)
        comb_changed = (
            set(rep_c.removed_nodes)
            | set(rep_c.travel_flips)
            | set(asc_d["asc_removed"])
            | {m["node"] for m in ws_aud["ws_reassignments"]}
        )
        prog_audit[f"Act {a_prev} → Act {a_next}"] = {
            "respec_points": rep_c.respec_points,
            "removed": len(rep_c.removed_nodes),
            "travel_flips": len(rep_c.travel_flips),
            "combined_changed_nodes_count": len(comb_changed),
            **asc_d,
            **ws_aud,
        }

    asc_a6 = camp_asc_by_act[_asc_pts_by_act[6]]
    asc_early = list(res_early.get("asc_nodes") or ())
    asc_mid = list(res_mid.get("asc_nodes") or ())
    rep_a6_e = B.measure_complete_stage_respec(
        synced["camp_trees"][6],
        res_early["alloc_nodes"],
        prev_ws1=synced["ws1_by_stage"].get(6, ()),
        next_ws1=res_early["weapon_set_1_nodes"],
        next_disc=res_early.get("disconnected_nodes") or (),
        prev_asc=asc_a6,
        next_asc=asc_early,
        prev_travel=tmaps[6],
        next_travel=tmaps[7],
    )
    M.assert_stage_respec_legal("Act 6 → Early", rep_a6_e)
    ws_a6_e = _audit_ws_reassignments(
        synced["camp_trees"][6],
        synced["ws1_by_stage"].get(6, ()),
        synced["ws2_by_stage"].get(6, ()),
        res_early["alloc_nodes"],
        res_early["weapon_set_1_nodes"],
        res_early["weapon_set_2_nodes"],
    )
    asc_a6_e = _asc_diff(asc_a6, asc_early)
    comb_a6_e = (
        set(rep_a6_e.removed_nodes)
        | set(rep_a6_e.travel_flips)
        | set(asc_a6_e["asc_removed"])
        | {m["node"] for m in ws_a6_e["ws_reassignments"]}
    )
    prog_audit["Act 6 → Early"] = {
        "respec_points": rep_a6_e.respec_points,
        "removed": len(rep_a6_e.removed_nodes),
        "travel_flips": len(rep_a6_e.travel_flips),
        "combined_changed_nodes_count": len(comb_a6_e),
        **asc_a6_e,
        **ws_a6_e,
    }

    rep_e_m = B.measure_complete_stage_respec(
        res_early["alloc_nodes"],
        res_mid["alloc_nodes"],
        prev_ws1=res_early["weapon_set_1_nodes"],
        next_ws1=res_mid["weapon_set_1_nodes"],
        prev_disc=res_early.get("disconnected_nodes") or (),
        next_disc=res_mid.get("disconnected_nodes") or (),
        prev_asc=asc_early,
        next_asc=asc_mid,
        prev_travel=tmaps[7],
        next_travel=tmaps[8],
    )
    M.assert_stage_respec_legal("Early → Mid", rep_e_m)
    ws_e_m = _audit_ws_reassignments(
        res_early["alloc_nodes"],
        res_early["weapon_set_1_nodes"],
        res_early["weapon_set_2_nodes"],
        res_mid["alloc_nodes"],
        res_mid["weapon_set_1_nodes"],
        res_mid["weapon_set_2_nodes"],
    )
    asc_e_m = _asc_diff(asc_early, asc_mid)
    comb_e_m = (
        set(rep_e_m.removed_nodes)
        | set(rep_e_m.travel_flips)
        | set(asc_e_m["asc_removed"])
        | {m["node"] for m in ws_e_m["ws_reassignments"]}
    )
    prog_audit["Early → Mid"] = {
        "respec_points": rep_e_m.respec_points,
        "removed": len(rep_e_m.removed_nodes),
        "travel_flips": len(rep_e_m.travel_flips),
        "combined_changed_nodes_count": len(comb_e_m),
        **asc_e_m,
        **ws_e_m,
    }

    for _tr_nm, _r_p, _r_n, _tm_p, _tm_n in (
        ("Mid → Late", res_mid, res_late, tmaps[8], tmaps[9]),
        ("Late → Chase", res_late, res_chase, tmaps[9], tmaps[10]),
    ):
        _asc_p_u = list(_r_p.get("asc_nodes") or ())
        _asc_n_u = list(_r_n.get("asc_nodes") or ())
        _rep_u = B.measure_complete_stage_respec(
            _r_p["alloc_nodes"],
            _r_n["alloc_nodes"],
            prev_ws1=_r_p["weapon_set_1_nodes"],
            next_ws1=_r_n["weapon_set_1_nodes"],
            prev_disc=_r_p.get("disconnected_nodes") or (),
            next_disc=_r_n.get("disconnected_nodes") or (),
            prev_asc=_asc_p_u,
            next_asc=_asc_n_u,
            prev_travel=_tm_p,
            next_travel=_tm_n,
        )
        _ws_u = _audit_ws_reassignments(
            _r_p["alloc_nodes"],
            _r_p["weapon_set_1_nodes"],
            _r_p["weapon_set_2_nodes"],
            _r_n["alloc_nodes"],
            _r_n["weapon_set_1_nodes"],
            _r_n["weapon_set_2_nodes"],
        )
        _asc_d_u = _asc_diff(_asc_p_u, _asc_n_u)
        _comb_u = (
            set(_rep_u.removed_nodes)
            | set(_rep_u.travel_flips)
            | set(_asc_d_u["asc_removed"])
            | {m["node"] for m in _ws_u["ws_reassignments"]}
        )
        prog_audit[_tr_nm] = {
            "respec_points": _rep_u.respec_points,
            "removed": len(_rep_u.removed_nodes),
            "travel_flips": len(_rep_u.travel_flips),
            "combined_changed_nodes_count": len(_comb_u),
            **_asc_d_u,
            **_ws_u,
        }

    if max(len(comb_a6_e), len(comb_e_m)) > 10:
        raise ValueError("Sword progression exceeded the refund cap including weapon transfers")

    # Reprice support alternatives and replay Mark-only mapping on the final trees using the full worker pool.
    finalists = (res_early, res_mid, res_late, res_chase)
    refreshed: dict[str, dict] = {}
    with (
        make_process_pool(max_workers) as _ref_pool,
        concurrent.futures.ThreadPoolExecutor(max_workers=len(finalists)) as _ref_tex,
    ):
        _ref_futs = [
            (_rt, _rf, _ref_tex.submit(refresh_final_benchmarks, _rt, _rf, pool=_ref_pool))
            for _rt, _rf in zip(passive_search.TIERS, finalists, strict=True)
        ]
        for _rt, _rf, _fut in _ref_futs:
            _fut.result()
            refreshed[_rt] = _rf

    # Re-verify Late/Chase final fun_comfort breakdown, separate >= 75% Std/Exp/Clear floors, AND strict >= 5/7 fun gate!
    for _fc_t in ("late", "chase"):
        validate_final_fun_comfort_gate(_fc_t, refreshed[_fc_t])
    # Persist the route the simulator actually ran (endgame Set I clearing drops Set II-only Sniper's Mark).
    for _row in refreshed.values():
        _row["map_charge_route"] = str(_row["clearing"].get("map_charge_route") or _row.get("map_charge_route"))

    out = {
        **refreshed,
        "campaign_stages": camp_res,
        "progression_audit": prog_audit,
        "search_meta": {
            "version": build_ver,
            "joint_progression": joint,
            "settled_weapon_swaps": settled_swaps,
            "campaign_timing": timing,
            "settled_branch_timing": settled_timing,
            "objective_weights": dict(MAA_OBJECTIVE_WEIGHTS),
            "public_build_benchmarks": {
                "carn_dec21_eviscerate_maa_sand": benchmark_carn_dec21_eviscerate_maa(refreshed),
            },
            "max_workers": max_workers,
            "elapsed_seconds": round(time.time() - t0, 1),
        },
    }
    _P.MAA_RESULTS_JSON.write_text(json.dumps(out, indent=2))
    os.chmod(_P.MAA_RESULTS_JSON, 0o644)
    print(
        f"MAA Sword v{build_ver} ALL 10 stages optimized from scratch in {time.time() - t0:.1f}s "
        f"(A6->E respec={rep_a6_e.respec_points}/10, E->M respec={rep_e_m.respec_points}/10) "
        f"-> {_P.MAA_RESULTS_JSON}"
    )


if __name__ == "__main__":
    main()
