"""Thin PoE2 1.0 Invoker Dagger Tree & Jewel Optimizer wired directly to ``sebbuild_poe2.core``.

Replaces legacy ad-hoc node heuristics and duplicated graph/pruning/jewel search loops with:
  * ``core.tree_parser.parse_tree_nodes(INVOKER_DAGGER_PROFILE)`` + ``core.tree_audit.score_node_boss_clear``
  * ``core.progression`` (``connected_component``, ``exclusive_branch``, ``grow_campaign_progression``)
  * ``core.tree_opt_helpers`` (``route_steiner_tree``, ``prune_tree_to_budget``, ``local_branch_swap_search``,
    ``trim_leaves_for_disconnected``, ``generate_jewel_candidates``, ``optimize_jewel_loadout``)
  * Open fair competition across ALL legal 4-notable Invoker Ascendancy combos (including Elemental Expression
    and ``...and Protect me from Harm``) using the explicit Bossing + Clearing split in ``invoker.sim``.
"""

from __future__ import annotations

import itertools
import json
import math
import os
import time
from collections import deque
from collections.abc import Iterable, Sequence
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import paths as P
from sebbuild_poe2.core import progression as prog
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.core import tree_audit as ta
from sebbuild_poe2.core import tree_opt_helpers as toh
from sebbuild_poe2.core import tree_parser as tp
from sebbuild_poe2.core import validators as val
from sebbuild_poe2.invoker import sim as v7sim
from sebbuild_poe2.invoker import sim_base as v10

# Whole-tree parsed & Bossing/Clearing-scored Invoker profile (0 unexplained zero-value nodes!)
_PARSED_TREE = tp.parse_tree_nodes(tp.INVOKER_DAGGER_PROFILE)
_NODE_SCORES: dict[str, ta.NodeScoreBreakdown] = {
    nid: ta.score_node_boss_clear(pn, tp.INVOKER_DAGGER_PROFILE) for nid, pn in _PARSED_TREE.items()
}
_NODE_TOTAL_WEIGHTS: dict[str, float] = {nid: sc.total_score for nid, sc in _NODE_SCORES.items()}

CAMPAIGN_BUDGETS: tuple[tuple[str, int], ...] = (
    ("1", 19),
    ("2", 35),
    ("3", 55),
    ("4", 69),
    ("5", 79),
    ("6", 88),
)

# Named Invoker presets retained for compatibility + exhaustive dynamic enumeration of ALL 31 connected
# 4-notable (8-pt) Invoker Ascendancy allocations directly from `data/reference/tree-1.0.0.json`!
OPEN_COMPETITION_VARIANTS: tuple[str, ...] = (
    "v8_ele_honed",
    "v8_ele_early",
    "v10_ee_sunder",
    "v10_ee_protect",
    "v10_thunder_ee",
    "v10_ee_unbound",
    "v10_ee_meditate",
    "v10_protect_unbound",
    "v10_blizz_protect_sunder",
    "v10_thunder_unbound_grace",
)


def enumerate_invoker_ascendancies(
    *,
    num_notables: int = 4,
    max_points: int = 8,
    include_meta_spell_branch: bool = False,
) -> list[dict]:
    """Dynamically enumerate all legal connected Invoker Ascendancy allocations from ``tree-1.0.0.json``."""
    return v7sim.enumerate_invoker_ascendancies(
        num_notables=num_notables,
        max_points=max_points,
        include_meta_spell_branch=include_meta_spell_branch,
    )


ENUMERATED_ASCENDANCIES: tuple[dict, ...] = tuple(enumerate_invoker_ascendancies())

DEFAULT_SUP_BY_TIER: dict[str, str] = {
    "early": "v10_early_eff2_cc2_ea2_over2_ib2",
    "mid": "v10_early_eff2_cc2_ea2_over2_ib2",
    "late": "v10_late_eff2_cc2_vorana_ea2_over2",
    "chase": "v10_late_eff2_cc2_vorana_ea2_over2",
}

CANDIDATE_WEAPON_BASES: tuple[str, ...] = (
    "Hexed Blade",
    "Honed Dagger",
    "Spectral Kris",
    "Ornate Knife",
    "Crescent Dagger",
)
CANDIDATE_SPIRIT_BUFFS: tuple[str, ...] = ("none", "attrition", "elemental_conflux")
CANDIDATE_KARUI_LESSONS: tuple[str, ...] = ("kaom", "rakiata")
CANDIDATE_GEAR_SUFFIX_PROFILES: tuple[str, ...] = ("balanced", "helm_crit", "helm_ruin")
CANDIDATE_AMULET_ANOINTS: tuple[str, ...] = (
    "Celestial Concoction",
    "Patient Barrier",
    "Spectral Ward",
    "Subterfuge Mask",
    "Silent Steps",
    "Honed Blade",
    "Deep Trance",
    "The Soul Meridian",
    "Dissimulation",
    "Deceptive Coin",
    "A Debt to Darkness",
    "Heartstopping",
    "Throatseeker",
    "Essence of the Mountain",
    "Dynamism",
    "Harness the Elements",
    "Enhanced Barrier",
)


def audit_attribute_node_bloat(nodes: Iterable[str]) -> tuple[list[str], list[str], list[str]]:
    """Audit an allocated passive tree for non-travel Attribute bloat.

    Returns ``(dead_attr_nodes, cycle_attr_nodes, zero_target_attr_nodes)``:
      * ``dead_attr_nodes``: Attribute nodes with degree ``<= 1`` after iterative Attribute leaf peeling.
      * ``cycle_attr_nodes``: Attribute nodes removable without disconnecting any non-Attribute allocated node
        (or participating in a cycle).
      * ``zero_target_attr_nodes``: Attribute nodes whose rooted BFS subtree (away from Monk Start) contains
        ``0`` allocated notables, keystones, or jewel sockets.
    """
    nset = {str(n) for n in nodes if str(n) != v10.START_ID}
    full = nset | {v10.START_ID}
    if not nset:
        return [], [], []

    # 1. Iterative dead-end Attribute leaf peeling
    peeled = set(nset)
    dead_attr: list[str] = []
    while True:
        cur_full = peeled | {v10.START_ID}
        leaves = sorted(
            (n for n in peeled if n in v10.ATTR_NODES and sum(1 for nb in v10.ADJ.get(n, ()) if nb in cur_full) <= 1),
            key=int,
        )
        if not leaves:
            break
        dead_attr.extend(leaves)
        peeled.difference_update(leaves)

    # 2. Cycle / redundant Attribute nodes (removable while keeping every non-Attribute allocated node connected)
    non_attr = {n for n in nset if n not in v10.ATTR_NODES}
    cycle_attr: list[str] = []
    for cand in sorted((n for n in nset if n in v10.ATTR_NODES and n not in dead_attr), key=int):
        rem_nodes = full - {cand}
        seen = {v10.START_ID}
        q = deque([v10.START_ID])
        while q:
            u = q.popleft()
            for nb in v10.ADJ.get(u, ()):
                if nb in rem_nodes and nb not in seen:
                    seen.add(nb)
                    q.append(nb)
        if non_attr.issubset(seen):
            cycle_attr.append(cand)

    # 3. Attribute nodes whose rooted subtree contains ZERO notables, keystones, or jewel sockets
    parent: dict[str, str | None] = {v10.START_ID: None}
    children: dict[str, list[str]] = {u: [] for u in full}
    q2 = deque([v10.START_ID])
    while q2:
        u = q2.popleft()
        for nb in v10.ADJ.get(u, ()):
            if nb in full and nb not in parent:
                parent[nb] = u
                children[u].append(nb)
                q2.append(nb)

    target_cache: dict[str, bool] = {}

    def _has_target(u: str) -> bool:
        if u in target_cache:
            return target_cache[u]
        nd = v10.RAW_NODES.get(u, {})
        res = bool(nd.get("isNotable") or nd.get("isKeystone") or nd.get("isJewelSocket"))
        if not res:
            res = any(_has_target(c) for c in children.get(u, ()))
        target_cache[u] = res
        return res

    zero_target_attr = sorted(
        (n for n in nset if n in v10.ATTR_NODES and n in parent and not _has_target(n)),
        key=int,
    )
    return sorted(dead_attr, key=int), sorted(cycle_attr, key=int), zero_target_attr


def audit_campaign_attribute_bloat(
    stage_nodes: Iterable[str],
    completion_nodes: Iterable[str],
) -> tuple[list[str], list[str], list[str]]:
    """Audit a campaign stage (Acts 1–6) allowing valid ongoing travel demonstrably completed by Early.

    Returns ``(permanent_dead_attr, cycle_attr, permanent_zero_target_attr)``:
      * ``cycle_attr``: Any Attribute node participating in a cycle in ``stage_nodes``.
      * ``permanent_dead_attr``: Any Attribute node in ``stage_nodes`` that is a dead-end in ``stage_nodes``
        AND is NOT demonstrably continued onto a non-dead-end travel path in ``completion_nodes`` (Early).
      * ``permanent_zero_target_attr``: Any Attribute node in ``stage_nodes`` whose subtree contains 0
        notables/keystones/sockets in ``stage_nodes`` AND ALSO 0 notables/keystones/sockets in ``completion_nodes``.
    """
    nset = {str(n) for n in stage_nodes if str(n) != v10.START_ID}
    cset = {str(n) for n in completion_nodes if str(n) != v10.START_ID}
    if not nset:
        return [], [], []

    # 1. Cycle check directly on stage_nodes (an Attribute node on any cycle is redundant)
    full = nset | {v10.START_ID}
    cycle_attr: list[str] = []
    for cand in sorted((n for n in nset if n in v10.ATTR_NODES), key=int):
        rem_nodes = full - {cand}
        # Only a cycle node if removing cand keeps ALL remaining nodes connected (not just non-attr nodes!)
        seen = {v10.START_ID}
        q = deque([v10.START_ID])
        while q:
            u = q.popleft()
            for nb in v10.ADJ.get(u, ()):
                if nb in rem_nodes and nb not in seen:
                    seen.add(nb)
                    q.append(nb)
        if rem_nodes.issubset(seen) and sum(1 for nb in v10.ADJ.get(cand, ()) if nb in full) >= 2:
            cycle_attr.append(cand)

    # 2 & 3. Compare stage dead-end / zero-target Attribute nodes against completion_nodes (Early)
    stage_dead, _, stage_zero = audit_attribute_node_bloat(nset)
    comp_dead, _, comp_zero = audit_attribute_node_bloat(cset)
    comp_dead_set = set(comp_dead)
    comp_zero_set = set(comp_zero)

    permanent_dead = sorted(
        (n for n in stage_dead if (n not in cset) or (n in comp_dead_set)),
        key=int,
    )
    permanent_zero = sorted(
        (n for n in stage_zero if (n not in cset) or (n in comp_zero_set)),
        key=int,
    )
    return permanent_dead, sorted(cycle_attr, key=int), permanent_zero


def passes_hard_acceptance(res: dict | None, tier: str) -> bool:
    """Single source of truth for hard Invoker build acceptance: 0 OOM + sustain_ok + defense pool floor."""
    if res is None:
        return False
    sust = res.get("sustain", {})
    if not sust.get("sustain_ok", False) or int(sust.get("oom_events", 1)) != 0:
        return False
    return v7sim.meets_defense_pool_floor(res, tier)


def _invoker_node_heuristic(nid: str) -> float:
    """Deterministic Bossing + Clearing + Defence/Sustain node valuation via ``core.tree_audit.score_node_boss_clear``."""
    sid = str(nid)
    bd = _NODE_SCORES.get(sid)
    if bd is not None:
        base = bd.total_score
    else:
        raw = v10.EFF_NODES.get(sid) or v10.RAW_NODES.get(sid)
        if raw is None:
            return 0.0
        pn = tp.parse_single_node(sid, raw, tp.INVOKER_DAGGER_PROFILE)
        base = ta.score_node_boss_clear(pn, tp.INVOKER_DAGGER_PROFILE).total_score
    st = v7sim.V7_NODE_STATS.get(sid)
    if st:
        base += 80.0 * float(st.get("shade_limit", 0.0)) + 6.0 * float(st.get("max_darkness", 0.0))
    return base


def score_node_breakdown(nid: str) -> ta.NodeScoreBreakdown:
    """Expose full Bossing vs. Clearing breakdown for a passive node via ``core.tree_audit``."""
    sid = str(nid)
    bd = _NODE_SCORES.get(sid)
    if bd is not None:
        return bd
    raw = v10.EFF_NODES.get(sid) or v10.RAW_NODES.get(sid) or {}
    return ta.score_node_boss_clear(
        tp.parse_single_node(sid, raw, tp.INVOKER_DAGGER_PROFILE), tp.INVOKER_DAGGER_PROFILE
    )


def connected_from_start(nodes_set: Iterable[str]) -> set[str]:
    """Thin wrapper over ``core.progression.connected_component`` anchored at Monk Start."""
    return prog.connected_component(nodes_set, v10.START_ID, v10.ADJ)


def exclusive_branch(alloc_with_start: Iterable[str], target: str, protected: Iterable[str] = ()) -> set[str]:
    """Thin wrapper over ``core.progression.exclusive_branch``."""
    return prog.exclusive_branch(alloc_with_start, target, v10.START_ID, v10.ADJ, protected=protected)


# Strategic keystones & high-synergy notables guaranteed inclusion in `build_candidate_pool()`
# (never locked out by linear heuristic top-N truncation!)
GUARANTEED_CANDIDATE_NODES: tuple[str, ...] = (
    "56349",  # Chaos Inoculation (100% Chaos & Bleed immunity; pure ES pool)
    "52971",  # The Soul Meridian (+10% Spirit Res Eff, +10% Mana Cost Eff, 8% EV->Deflect, 8% ES Recharge)
    "55193",  # Subterfuge Mask (+1 EV per 1 Helm ES)
    "40166",  # Deep Trance (+15% Cost Efficiency, +10% Skill Speed)
    "3688",  # Dynamism (+40% Damage if Triggered Recently -> EE synergy)
    "5207",  # Dissimulation (+1 Shade Limit!)
    "19206",  # Deceptive Coin (+1 Shade Limit + 25% Unlucky enemy hit damage!)
    "47569",  # A Debt to Darkness (+5 Max Darkness, +20% Shade duration)
    "36479",  # Essence of the Storm (+5% Extra Lightning, 30% Shock Chance)
    "40480",  # Harmonic Generator (+40% Shock Mag)
    "17372",  # Reaching Strike (+25% Melee Damage, +0.2m Range)
    "62230",  # Patient Barrier (+60% ES)
    "34324",  # Spectral Ward (+1 ES per 12 Body EV)
    "19156",  # Immaterial (+30% EV while has ES)
    "44299",  # Enhanced Barrier (+25% ES, 5% Life->ES)
)


def build_candidate_pool(*, max_hops: int = 24, top_n: int = 180) -> list[str]:
    """Rank reachable Invoker passive notables/keystones/sockets using ``core.tree_audit.score_node_boss_clear``."""
    cands: list[tuple[float, int, str]] = []
    for nid, dist in v10.MONK_GRAPH.root_dist.items():
        if nid == v10.START_ID or dist > max_hops:
            continue
        node = v10.EFF_NODES.get(nid, {})
        if node.get("isJewelSocket"):
            cands.append((120.0 / max(1, dist), int(nid), nid))
            continue
        if node.get("isNotable") or node.get("isKeystone"):
            sc = _invoker_node_heuristic(nid)
            if sc > 0.0 or nid in GUARANTEED_CANDIDATE_NODES:
                cands.append((max(sc, 15.0) / (1.0 + 0.12 * dist), int(nid), nid))
    cands.sort(key=lambda x: (-round(x[0], 9), x[1]))
    pool = [nid for _, _, nid in cands[:top_n]]
    pool_set = set(pool)
    for gn in GUARANTEED_CANDIDATE_NODES:
        if gn in v10.MONK_GRAPH.root_dist and gn not in pool_set:
            pool.insert(0, gn)
            pool_set.add(gn)
    return pool


def campaign_1mod_jewel_for_socket(
    socket_nid: str,
    *,
    base_type: str = "Sapphire",
    stat_key: str = "inc_es",
    affix_type: str = "prefix",
) -> je.StandardRareJewel:
    """Build a realistic PoE2 1.0 Act 2-6 1-desired-mod StandardRareJewel (``early`` roll caps, validated)."""
    pool = je.load_standard_rare_jewel_pool()[base_type]
    canon = je.canonical_rare_jewel_stat_key(stat_key)
    spec = pool[canon]
    val = toh.realistic_roll_value(spec.min_val, spec.max_val, "early")
    rq = je.compute_rare_mod_roll_quality(base_type, stat_key, val)
    jw = je.recompute_standard_rare_jewel(
        je.StandardRareJewel(
            base_type=base_type,
            socket_nid=str(socket_nid),
            mods=(je.RareJewelMod(stat_key, val, affix_type, roll_quality=rq),),
        )
    )
    errs = rp.validate_jewel_roll_realism(jw, "act2")
    if errs:
        raise ValueError(f"Campaign 1-mod jewel failed roll policy: {errs}")
    return jw


def build_nested_campaign(early_nodes: Sequence[str]) -> dict[str, list[str]]:
    """Build stage-paced, strictly 0-respec Act 1 -> Act 6 campaign progression via ``core.progression``.

    Enforces PoE2 1.0 campaign progression & jewel rules:
      * Strictly 0 respec (``Act 1 ⊂ Act 2 ⊂ ... ⊂ Act 6 ⊂ Early``), 0 cycles, 0 permanent dead-end/wasted attrs.
      * Act 1: strictly excludes all jewel sockets (``0`` sockets, ``0`` jewels).
      * Acts 2–6: jewel sockets compete fairly at realistic 1-desired-mod standard jewel value.
      * Pure minmaxing with NO arbitrary per-act notable quotas or forced side branches: remaining points at
        the end of Act ``k`` may pre-path along the shortest path in ``Early`` toward the next highest-ROI
        unallocated notable/socket so every ongoing Attribute step is demonstrably completed by ``Early``.
    """
    anchor = sorted([str(n) for n in early_nodes if str(n) != v10.START_ID], key=int)
    anchor_set = set(anchor)
    anchor_full = anchor_set | {v10.START_ID}
    camp_1mod_socket_val = 48.0

    def _camp_score(nid: str, stage: str) -> float:
        if nid in v10.JEWEL_NODES:
            return 0.0 if stage == "1" else camp_1mod_socket_val
        if nid in v10.ATTR_NODES:
            return -100.0
        base = _invoker_node_heuristic(nid)
        if stage in ("1", "2", "3") and v10.EFF_NODES.get(nid, {}).get("isNotable"):
            st = v7sim.get_invoker_node_stats(nid)
            return (
                base
                + 1.5 * st.get("attack_speed", 0.0)
                + 0.35 * (st.get("inc_attack", 0.0) + st.get("inc_melee", 0.0) + st.get("inc_ele", 0.0))
                + 0.60 * st.get("es_pct", 0.0)
                + 0.50 * st.get("life_pct", 0.0)
                + 1.2 * (st.get("str", 0.0) + st.get("dex", 0.0) + st.get("int", 0.0))
            )
        return base

    target_pool = [
        n
        for n in anchor
        if v10.EFF_NODES.get(n, {}).get("isNotable")
        or v10.EFF_NODES.get(n, {}).get("isKeystone")
        or n in v10.JEWEL_NODES
    ]

    # Derive Act 1-6 travel deficits dynamically from real campaign gear + gem/support/dagger requirements
    # (no hardcoded `_act_min_travel` table; campaign equipment covers realistic deficits cleanly!).
    from sebbuild_poe2.invoker import builder as _inv_b

    camp_reqs, camp_gear = _inv_b.compute_campaign_stage_reqs_and_gear()

    def _dynamic_attr_deficit(stage_str: str, cur_nodes: set[str]) -> int:
        s_i = int(stage_str)
        rs, rd, ri = camp_reqs[s_i]
        gs, gd, gi = camp_gear[s_i]
        fs = (
            v10.BASE_STR
            + gs
            + sum(int(v10.NODE_STATS.get(n, {}).get("str", 0)) for n in cur_nodes if n not in v10.ATTR_NODES)
        )
        fd = (
            v10.BASE_DEX
            + gd
            + sum(int(v10.NODE_STATS.get(n, {}).get("dex", 0)) for n in cur_nodes if n not in v10.ATTR_NODES)
        )
        fi = (
            v10.BASE_INT
            + gi
            + sum(int(v10.NODE_STATS.get(n, {}).get("int", 0)) for n in cur_nodes if n not in v10.ATTR_NODES)
        )
        need_tot = (
            max(0, math.ceil((rs - fs) / 5.0)) + max(0, math.ceil((rd - fd) / 5.0)) + max(0, math.ceil((ri - fi) / 5.0))
        )
        cur_attr = sum(1 for x in cur_nodes if x in v10.ATTR_NODES)
        return max(0, need_tot - cur_attr)

    def _can_reach_attr_deficit(cur_nodes: set[str], rem_pts: int, need_attrs: int, allow_set: set[str]) -> bool:
        """Return True iff at least ``need_attrs`` unallocated Attribute nodes can be reached within ``rem_pts``."""
        if need_attrs <= 0:
            return True
        if rem_pts < need_attrs:
            return False
        trial = set(cur_nodes)
        pts_left = rem_pts
        got = 0
        while got < need_attrs:
            best_ap: list[str] | None = None
            for an in anchor:
                if an not in v10.ATTR_NODES or an in trial or an not in allow_set:
                    continue
                ap = prog.path_within_allowed(trial | {v10.START_ID}, an, allow_set, v10.ADJ, include_src=False)
                if ap is not None and len(ap) <= pts_left and (best_ap is None or len(ap) < len(best_ap)):
                    best_ap = ap
            if best_ap is None:
                return False
            trial.update(best_ap)
            pts_left -= len(best_ap)
            got += sum(1 for x in best_ap if x in v10.ATTR_NODES)
        return True

    cur: set[str] = set()
    out: dict[str, list[str]] = {}
    for stage, budget in CAMPAIGN_BUDGETS:
        excl: set[str] = v10.JEWEL_NODES if stage == "1" else set()
        allowed = (anchor_set - excl) | {v10.START_ID}

        # Phase 1: dynamically pick highest-ROI complete notable/keystone/socket branch within remaining budget
        while len(cur) < budget:
            rem = budget - len(cur)
            best_p: list[str] | None = None
            best_key: tuple[int, float, int, int] | None = None
            for target in target_pool:
                if target in cur or target not in allowed:
                    continue
                p = prog.path_within_allowed(cur | {v10.START_ID}, target, allowed, v10.ADJ, include_src=False)
                if p is None or len(p) > rem:
                    continue
                trial_cur = cur | set(p)
                rem_def = _dynamic_attr_deficit(stage, trial_cur)
                if rem_def > 0 and not _can_reach_attr_deficit(trial_cur, rem - len(p), rem_def, allowed):
                    continue
                val_p = sum(
                    (camp_1mod_socket_val if x in v10.JEWEL_NODES else max(0.0, _camp_score(x, stage))) for x in p
                )
                key = (1, round(val_p / max(1.0, float(len(p))), 9), -len(p), -int(target))
                if best_key is None or key > best_key:
                    best_key = key
                    best_p = p
            if best_p is None:
                break
            cur.update(best_p)

        # Phase 2: valid ongoing pre-pathing along highest-ROI next notable/socket in Early (no forced junk leaves!)
        while len(cur) < budget:
            rem = budget - len(cur)
            need_travel = _dynamic_attr_deficit(stage, cur) > 0
            best_prefix: list[str] | None = None
            best_key2: tuple[int, float, int, int] | None = None
            for target in target_pool:
                if target in cur or target not in allowed:
                    continue
                p = prog.path_within_allowed(cur | {v10.START_ID}, target, anchor_full, v10.ADJ, include_src=False)
                if not p:
                    continue
                prefix = p[:rem]
                if stage == "1" and any(x in v10.JEWEL_NODES for x in prefix):
                    continue
                val_p = sum(
                    (camp_1mod_socket_val if x in v10.JEWEL_NODES else max(0.0, _camp_score(x, stage))) for x in p
                )
                trial_cur = cur | set(prefix)
                n_attr_gain = sum(1 for x in prefix if x in v10.ATTR_NODES)
                rem_def_after = _dynamic_attr_deficit(stage, trial_cur)
                if rem_def_after > 0 and not _can_reach_attr_deficit(
                    trial_cur, rem - len(prefix), rem_def_after, allowed
                ):
                    continue
                travel_prio = 1 if (need_travel and n_attr_gain > 0) else 0
                key2 = (travel_prio, round(val_p / max(1.0, float(len(p))), 9), -len(p), -int(target))
                if best_key2 is None or key2 > best_key2:
                    best_key2 = key2
                    best_prefix = prefix
            if best_prefix is None:
                adj_cands = [
                    n
                    for n in anchor
                    if n not in cur and n in allowed and any(nb in (cur | {v10.START_ID}) for nb in v10.ADJ.get(n, ()))
                ]
                if not adj_cands:
                    break
                cur.add(adj_cands[0])
            else:
                cur.update(best_prefix)

        if not prog.verify_connected(cur, v10.START_ID, v10.ADJ):
            raise RuntimeError(f"Campaign Act {stage} tree failed connectivity verification")
        perm_dead, cyc_a, perm_zero = audit_campaign_attribute_bloat(cur, anchor)
        if perm_dead or cyc_a or perm_zero:
            raise RuntimeError(
                f"Campaign Act {stage} Attribute bloat violation: perm_dead={perm_dead}, cycle={cyc_a}, perm_zero={perm_zero}"
            )
        out[stage] = sorted(cur, key=int)
    return out


def nested_prune_endgame(
    superset_nodes: Sequence[str],
    target_budget: int,
    vk: str,
    tier: str,
    spk: str,
    req_jewels: int = 2,
) -> list[str]:
    """Prune an endgame tree cleanly to ``target_budget`` via ``core.tree_opt_helpers.prune_tree_to_budget``."""
    sup = [str(n) for n in superset_nodes if str(n) != v10.START_ID]
    sockets = sorted([n for n in sup if n in v10.JEWEL_NODES], key=lambda n: v10.MONK_GRAPH.root_dist.get(n, 999))
    protected = set(sockets[:req_jewels])

    def _eval(nset: set[str]) -> float:
        r = v7sim.eval_v7_build(sorted(nset, key=int), vk, tier, spk, detailed=False)
        if r is None:
            return -1e9
        pen = 0.0 if passes_hard_acceptance(r, tier) else -2000.0
        return float(r["score"]) + pen

    return toh.prune_tree_to_budget(
        sup,
        target_budget,
        v10.START_ID,
        v10.ADJ,
        _eval,
        protected=protected,
    )


def optimize_chase_profile(
    vk: str,
    tier: str,
    spk: str,
    *,
    budget: int | None = None,
    seed_nodes: Sequence[str] | None = None,
    max_rounds: int = 4,
    ee_support_profile: str | None = None,
    asc_overrides: dict[str, bool] | None = None,
    use_solar_amulet: bool | None = None,
    weapon_base: str | None = None,
    extra_spirit_buff: str = "none",
    amulet_anoint: str | None = "Celestial Concoction",
    karui_lesson: str = "kaom",
) -> dict | None:
    """Optimize a single Invoker variant/ascendancy using ``core.tree_opt_helpers`` Steiner + local branch-swap search."""
    bud = budget if budget is not None else v7sim.STAGE_BUDGETS[tier]
    pool = build_candidate_pool()
    sockets = sorted(v10.JEWEL_NODES, key=lambda n: (v10.MONK_GRAPH.root_dist.get(n, 999), int(n)))
    if seed_nodes is not None:
        start_nodes = [str(n) for n in seed_nodes if str(n) != v10.START_ID]
    else:
        start_nodes = toh.route_steiner_tree(
            v10.START_ID,
            pool[:8],
            v10.ADJ,
            node_weights=_NODE_TOTAL_WEIGHTS,
            point_budget=bud,
            opt_targets=pool[8:40],
            min_jewel_sockets=2 if tier != "chase" else 3,
            jewel_socket_ids=sockets[:8],
        )

    def _eval(nset: set[str]) -> float:
        dead_a, cyc_a, zero_a = audit_attribute_node_bloat(nset)
        if dead_a or cyc_a or zero_a:
            return -1e8
        r = v7sim.eval_v7_build(
            sorted(nset, key=int),
            vk,
            tier,
            spk,
            detailed=False,
            ee_support_profile=ee_support_profile,
            asc_overrides=asc_overrides,
            use_solar_amulet=use_solar_amulet,
            weapon_base=weapon_base,
            extra_spirit_buff=extra_spirit_buff,  # type: ignore[arg-type]
            amulet_anoint=amulet_anoint,
            karui_lesson=karui_lesson,  # type: ignore[arg-type]
        )
        if r is None:
            return -1e9
        pen = 0.0 if passes_hard_acceptance(r, tier) else -2000.0
        return float(r["score"]) + pen

    ls = toh.local_branch_swap_search(
        start_nodes,
        bud,
        pool[:120],
        v10.START_ID,
        v10.ADJ,
        _eval,
        node_weights=_NODE_TOTAL_WEIGHTS,
        max_rounds=max_rounds,
    )
    return v7sim.eval_v7_build(
        ls.alloc_nodes,
        vk,
        tier,
        spk,
        detailed=True,
        ee_support_profile=ee_support_profile,
        asc_overrides=asc_overrides,
        use_solar_amulet=use_solar_amulet,
        weapon_base=weapon_base,
        extra_spirit_buff=extra_spirit_buff,  # type: ignore[arg-type]
        amulet_anoint=amulet_anoint,
        karui_lesson=karui_lesson,  # type: ignore[arg-type]
    )


def compete_ascendancy_and_ee_profiles(
    nodes: Sequence[str],
    tier: str,
    *,
    variants: Sequence[str] | None = None,
    ascendancies: Sequence[dict] | None = None,
    sup_keys: Sequence[str] | None = None,
    ee_profiles: Sequence[str] | None = None,
    detailed: bool = True,
    enforce_pool_floor: bool = False,
    jewel_loadout: Sequence[je.Jewel] | None = None,
    disconnected_nodes: Sequence[str] = (),
    travel_map: dict[str, str] | None = None,
    compete_amulet: bool = False,
    weapon_base: str | None = None,
    weapon_bases: Sequence[str | None] | None = None,
    spirit_buffs: Sequence[str] | None = None,
    anoints: Sequence[str] | None = None,
    karui_lessons: Sequence[str] | None = None,
) -> list[dict]:
    """Exhaustively compete ALL legal connected Invoker Ascendancies, SA supports & EE support profiles for ``tier``.

    When ``variants`` is ``None`` (the default), iterates over all dynamically enumerated connected 4-notable
    (8-pt) Invoker Ascendancy allocations from ``tree-1.0.0.json`` (all 31 combinations, including
    ``Thunder + Sunder + Grace + Protect``), pairing each with ``Hinekora's Sight`` (when Grace is allocated)
    or ``Solar Amulet`` (when Grace is omitted), and testing all ``EE_SUPPORT_PROFILES`` whenever
    ``Elemental Expression (52448)`` is allocated.
    """
    t = tier.strip().lower()
    cand_sups = (
        tuple(sup_keys)
        if sup_keys is not None
        else tuple(k for k, sp in v7sim.V7_SUPPORT_PROFILES.items() if t in sp["tiers"])
    )
    cand_ee = tuple(ee_profiles) if ee_profiles is not None else tuple(v7sim.EE_SUPPORT_PROFILES.keys())
    ranked: list[dict] = []

    if variants is not None:
        for vk in variants:
            vc = v7sim.V7_VARIANTS[vk]
            ee_list: tuple[str | None, ...] = cand_ee if vc.get("use_ee", False) else (None,)
            for spk in cand_sups:
                if t not in v7sim.V7_SUPPORT_PROFILES[spk]["tiers"]:
                    continue
                for ee_pk in ee_list:
                    res = v7sim.eval_v7_build(
                        nodes,
                        vk,
                        t,
                        spk,
                        detailed=detailed,
                        enforce_pool_floor=enforce_pool_floor,
                        jewel_loadout=jewel_loadout,
                        disconnected_nodes=disconnected_nodes,
                        travel_map=travel_map,
                        ee_support_profile=ee_pk,
                    )
                    if res is None:
                        continue
                    ranked.append(
                        {
                            "tier": t,
                            "variant": vk,
                            "ascendancy_key": vk,
                            "asc_nodes": res.get("asc_nodes") if detailed else None,
                            "supports": spk,
                            "ee_support_profile": (res.get("offense") or {}).get("ee_profile") if detailed else ee_pk,
                            "use_solar_amulet": bool(vc.get("use_solar_amulet", False)),
                            "passes_hard_acceptance": passes_hard_acceptance(res, t),
                            "score": float(res["score"]),
                            "result": res,
                        }
                    )
    else:
        cand_ascs = tuple(ascendancies) if ascendancies is not None else ENUMERATED_ASCENDANCIES
        base_variant = "v8_ele_early" if t == "early" else "v8_ele_honed"
        wb_opts: tuple[str | None, ...] = tuple(weapon_bases) if weapon_bases is not None else (weapon_base,)
        buff_opts_all: tuple[str, ...] = tuple(spirit_buffs) if spirit_buffs is not None else ("none",)
        an_opts: tuple[str, ...] = (
            tuple(anoints)
            if anoints is not None
            else (("Patient Barrier",) if t == "early" else ("Celestial Concoction",))
        )
        kar_opts: tuple[str, ...] = tuple(karui_lessons) if karui_lessons is not None else ("kaom",)
        for asc_spec in cand_ascs:
            ee_list = cand_ee if asc_spec["use_ee"] else (None,)
            if not asc_spec["use_grace"]:
                solar_opts: tuple[bool, ...] = (True,)
                buff_opts: tuple[str, ...] = tuple(b for b in buff_opts_all if b == "none") or ("none",)
            elif t == "early":
                solar_opts = (False,)
                buff_opts = buff_opts_all
            else:
                solar_opts = (False, True) if compete_amulet else (False,)
                buff_opts = buff_opts_all
            for spk in cand_sups:
                if t not in v7sim.V7_SUPPORT_PROFILES[spk]["tiers"]:
                    continue
                for use_sol in solar_opts:
                    for wb in wb_opts:
                        for buff in buff_opts:
                            for an in an_opts:
                                for kar in kar_opts:
                                    for ee_pk in ee_list:
                                        res = v7sim.eval_v7_build(
                                            nodes,
                                            base_variant,
                                            t,
                                            spk,
                                            detailed=detailed,
                                            enforce_pool_floor=enforce_pool_floor,
                                            jewel_loadout=jewel_loadout,
                                            disconnected_nodes=disconnected_nodes,
                                            travel_map=travel_map,
                                            ee_support_profile=ee_pk,
                                            asc_overrides=asc_spec["asc_overrides"],
                                            use_solar_amulet=use_sol,
                                            weapon_base=wb,
                                            extra_spirit_buff=buff,  # type: ignore[arg-type]
                                            amulet_anoint=an,
                                            karui_lesson=kar,  # type: ignore[arg-type]
                                        )
                                        if res is None:
                                            continue
                                        ranked.append(
                                            {
                                                "tier": t,
                                                "variant": base_variant,
                                                "ascendancy_key": asc_spec["key"],
                                                "asc_nodes": list(asc_spec["asc_nodes"]),
                                                "notable_names": asc_spec["notable_names"],
                                                "supports": spk,
                                                "ee_support_profile": (res.get("offense") or {}).get("ee_profile")
                                                if detailed
                                                else ee_pk,
                                                "use_solar_amulet": use_sol,
                                                "weapon_base": wb or res.get("weapon_base"),
                                                "extra_spirit_buff": buff,
                                                "amulet_anoint": an,
                                                "karui_lesson": kar,
                                                "passes_hard_acceptance": passes_hard_acceptance(res, t),
                                                "score": float(res["score"]),
                                                "result": res,
                                            }
                                        )
    ranked.sort(key=lambda row: (1 if row["passes_hard_acceptance"] else 0, row["score"]), reverse=True)
    return ranked


def _trim_base_leaves_for_disconnected(
    base_nodes: Sequence[str],
    n_trim: int,
    protected_sockets: set[str] | Iterable[str] = (),
    geom: je.PassiveTreeGeometry | None = None,
) -> list[str] | None:
    """Peel lowest-value leaves from ``base_nodes`` to fund disconnected jewel picks via ``core.tree_opt_helpers``."""
    return toh.trim_leaves_for_disconnected(
        base_nodes,
        n_trim,
        v10.START_ID,
        v10.ADJ,
        _invoker_node_heuristic,
        protected=protected_sockets,
        avoid_dead_end_nodes=v10.ATTR_NODES,
        protect_sockets_and_keystones=True,
        geom=geom,
    )


def _invoker_jewel_profile(tier: str, base_nodes: Sequence[str], geom: je.PassiveTreeGeometry) -> toh.JewelProfileSpec:
    """Build roll-policy-compliant ``JewelProfileSpec`` for Invoker Dagger across all 9 jewel families."""
    g_es = je.TimeLostGrant(
        "energy_shield", 3.0, "prefix", "small", name="Shimmering", mod_family="EnergyShieldPercent"
    )
    g_ev = je.TimeLostGrant("evasion", 3.0, "prefix", "small", name="Evasive", mod_family="EvasionRatingPercent")
    g_crit = je.TimeLostGrant(
        "critical_damage", 6.0, "suffix", "notable", name="of Ruin", mod_family="CriticalStrikeMultiplier"
    )
    return toh.JewelProfileSpec(
        rare_base_types=("Sapphire", "Emerald"),
        rare_prefix_keys=("inc_es", "inc_evasion", "inc_ele", "inc_cold", "inc_dagger", "inc_attack"),
        rare_suffix_keys=("inc_crit_dmg", "inc_as", "mana_regen_pct", "mom_pct", "cdr"),
        prism_skills=("Shadow Assault", "Whispers of Darkness", "Grim Bargain", "Shroud", "Eclipse"),
        time_lost_bases=("Sapphire", "Emerald"),
        time_lost_radius_tiers=("small", "medium") if tier in ("early", "mid") else ("small", "medium", "large"),
        time_lost_grants=(g_es, g_ev, g_crit),
        against_the_darkness_mod_pairs=(
            ("notable_extra_cold", "notable_extra_lightning"),
            ("notable_extra_cold", "notable_spirit"),
            ("notable_extra_lightning", "notable_spirit"),
            ("notable_pct_int", "notable_extra_cold"),
        ),
        hotw_prefix_pairs=(
            ("extra_cold", "extra_lightning"),
            ("extra_cold", "es_body_armour"),
            ("extra_lightning", "es_body_armour"),
            ("extra_cold", "extra_fire"),
        ),
        hotw_suffix_pairs=(
            ("crit_damage_bonus", "attack_speed"),
            ("crit_damage_bonus", "crit_chance"),
            ("attack_speed", "mana_regen_rate"),
        ),
        from_nothing_keystones=(
            "Withering Disintegration",
            "Resonance",
            "Chaos Inoculation",
            "Mind Over Matter",
            "Ghost Reaver",
            "Acrobatics",
        ),
        controlled_metamorphosis_rings=("very_small", "small", "medium", "large", "massive"),
        megalomaniac_notable_tuples=(
            ("Patient Barrier", "Silent Steps"),
            ("Echoing Frost", "Throatseeker"),
            ("Chakra of Thought", "Vile Wounds"),
            ("Honed Blade", "Aspiring Genius"),
        ),
        flesh_crucible_specs=(
            ("Mind Over Matter", "less_ms"),
            ("Chaos Inoculation", "less_life"),
        ),
        meta_skills=v7sim.INVOKER_META_SKILLS,
        meta_keystones=je.DEFAULT_META_KEYSTONES,
        build_dump_stats=v7sim.INVOKER_BUILD_DUMP_STATS,
        meta_notables=je.DEFAULT_META_NOTABLES,
        good_notables=v7sim.INVOKER_GOOD_NOTABLES,
    )


def _baseline_rare_jewel(tier: str, socket_nid: str) -> je.StandardRareJewel:
    """Realistic tier-capped 3-mod Standard Rare Sapphire baseline complying with ``core.roll_policy``."""
    t = tier.strip().lower()
    pool = je.load_standard_rare_jewel_pool()["Sapphire"]
    mods: list[je.RareJewelMod] = []
    picks = (
        [("inc_es", "prefix"), ("inc_crit_dmg", "suffix")]
        if t == "early"
        else [("inc_es", "prefix"), ("inc_ele", "prefix"), ("inc_crit_dmg", "suffix")]
    )
    for key, atype in picks:
        spec = pool[je.canonical_rare_jewel_stat_key(key)]
        val = toh.realistic_roll_value(spec.min_val, spec.max_val, t)
        rq = je.compute_rare_mod_roll_quality("Sapphire", key, val)
        mods.append(je.RareJewelMod(key, val, atype, roll_quality=rq))
    return je.recompute_standard_rare_jewel(
        je.StandardRareJewel(base_type="Sapphire", socket_nid=str(socket_nid), mods=tuple(mods))
    )


def _best_disconnected_picks_for_jewel(
    jw: je.Jewel,
    base_nodes: Sequence[str],
    geom: je.PassiveTreeGeometry,
    *,
    max_picks: int = 2,
) -> tuple[str, ...]:
    base_set = {str(n) for n in base_nodes}
    if isinstance(jw, je.FromNothingJewel):
        avail = geom.from_nothing_allocatable(jw.keystone_name) - base_set
    elif isinstance(jw, je.ControlledMetamorphosisJewel):
        avail = geom.controlled_metamorphosis_allocatable(jw.socket_nid, jw.ring_name) - base_set
    else:
        return ()
    scored = sorted(
        (
            n
            for n in avail
            if v10.EFF_NODES.get(n, {}).get("isNotable")
            and _invoker_node_heuristic(n) > 5.0
            and v7sim.get_invoker_node_stats(n)
            and any(
                k not in ("chaos_skill_level_bonus", "shade_life_pct", "loot_or_light_utility")
                for k in v7sim.get_invoker_node_stats(n)
            )
        ),
        key=lambda n: (-round(_invoker_node_heuristic(n), 9), int(n)),
    )
    return tuple(scored[:max_picks])


def _generate_socket_jewel_candidates(
    tier: str,
    socket_nid: str,
    base_nodes: Sequence[str],
    geom: je.PassiveTreeGeometry | None = None,
    *,
    amulet_anoint: str | None = "Celestial Concoction",
) -> list[tuple[je.Jewel, tuple[str, ...]]]:
    """Generate roll-policy-legal jewel candidates + optimal disconnected notable picks for one socket."""
    g = geom if geom is not None else je.get_default_geometry()
    ps = _invoker_jewel_profile(tier, base_nodes, g)
    raw_map = toh.generate_jewel_candidates(
        tier,
        [str(socket_nid)],
        ps,
        enforce_roll_policy=True,
        geom=g,
        base_nodes=base_nodes,
        amulet_anoint=amulet_anoint,
    )
    out: list[tuple[je.Jewel, tuple[str, ...]]] = [(_baseline_rare_jewel(tier, str(socket_nid)), ())]
    seen_keys: set[str] = {json.dumps(v7sim.serialize_jewel(out[0][0]), sort_keys=True)}
    if tier.strip().lower() != "early":
        sap_pool = je.load_standard_rare_jewel_pool()["Sapphire"]
        sustain_mods = []
        for mk, atype in (("inc_es", "prefix"), ("inc_crit_dmg", "suffix"), ("mana_regen_pct", "suffix")):
            sp_m = sap_pool[je.canonical_rare_jewel_stat_key(mk)]
            mv = toh.realistic_roll_value(sp_m.min_val, sp_m.max_val, tier.strip().lower())
            sustain_mods.append(
                je.RareJewelMod(mk, mv, atype, roll_quality=je.compute_rare_mod_roll_quality("Sapphire", mk, mv))
            )
        sustain_sap = je.recompute_standard_rare_jewel(
            je.StandardRareJewel("Sapphire", str(socket_nid), tuple(sustain_mods))
        )
        skey = json.dumps(v7sim.serialize_jewel(sustain_sap), sort_keys=True)
        if skey not in seen_keys:
            seen_keys.add(skey)
            out.append((sustain_sap, ()))
    for jw in raw_map.get(str(socket_nid), []):
        key = json.dumps(v7sim.serialize_jewel(jw), sort_keys=True)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        disc = _best_disconnected_picks_for_jewel(jw, base_nodes, g)
        if isinstance(jw, (je.FromNothingJewel, je.ControlledMetamorphosisJewel)) and not disc:
            continue
        out.append((jw, disc))
    return out


def optimize_invoker_jewels(
    tier: str,
    base_nodes: Sequence[str],
    *,
    variant_key: str | None = None,
    sup_key: str | None = None,
    amulet_anoint: str | None = "Celestial Concoction",
    protected_nodes: Iterable[str] | None = None,
    required_disconnected_nodes: Iterable[str] | None = None,
    top_per_socket: int = 6,
    top_joint_full_verify: int = 8,
    geom: je.PassiveTreeGeometry | None = None,
    asc_overrides: dict[str, bool] | None = None,
    use_solar_amulet: bool | None = None,
    karui_lesson: str = "rakiata",
    ee_support_profile: str | None = None,
    ee_quality: int = 20,
    travel_map: dict[str, str] | None = None,
    weapon_base: str | None = None,
    extra_spirit_buff: str = "none",
    gear_suffix_profile: str = "balanced",
) -> dict:
    """Optimize Invoker jewel loadout across all allocated sockets obeying tier budgets, Limit: 1, and roll_policy."""
    t = tier.strip().lower()
    g = geom if geom is not None else je.get_default_geometry()
    vk = variant_key or ("v8_ele_early" if t == "early" else "v8_ele_honed")
    spk = (
        sup_key
        or {
            "early": "v8_eff2_cc2_ea2_rapid2_ib2",
            "mid": "v8_eff2_cc2_ea2_rapid2_ib2",
            "late": "v8_late_eff2_cc2_vorana_ea2_rapid2",
            "chase": "v8_chase_eff2_cc2_vorana_ea2_rig2",
        }[t]
    )
    base_list = sorted([str(n) for n in base_nodes if str(n) != v10.START_ID], key=int)
    sockets = sorted([n for n in base_list if g.is_regular_jewel_socket(n)], key=int)
    if not sockets:
        raise ValueError(f"No allocated regular jewel sockets in {tier} tree")

    eval_extra_kw: dict = {
        "amulet_anoint": amulet_anoint,
        "geom": g,
        "asc_overrides": asc_overrides,
        "use_solar_amulet": use_solar_amulet,
        "karui_lesson": karui_lesson,
        "ee_support_profile": ee_support_profile,
        "ee_quality": ee_quality,
        "weapon_base": weapon_base,
        "extra_spirit_buff": extra_spirit_buff,
        "gear_suffix_profile": gear_suffix_profile,
    }
    if travel_map is not None:
        eval_extra_kw["travel_map"] = travel_map

    # Baseline all-rare evaluation
    base_rares = tuple(_baseline_rare_jewel(t, sid) for sid in sockets)
    base_res = v7sim.eval_v7_build(base_list, vk, t, spk, detailed=True, jewel_loadout=base_rares, **eval_extra_kw)
    if base_res is None:
        raise ValueError(f"Baseline rare jewel evaluation failed for {tier} {vk} {spk}")
    baseline_score = float(base_res["score"])

    # Per-socket candidate generation + single-socket preview scoring
    family_best_preview: dict[str, dict] = {}
    per_socket_ranked: list[list[tuple[je.Jewel, tuple[str, ...]]]] = []
    ps = _invoker_jewel_profile(t, base_list, g)
    prot_sockets = set(sockets) | ({str(n) for n in protected_nodes} if protected_nodes else set())

    for s_idx, sid in enumerate(sockets):
        cands = _generate_socket_jewel_candidates(t, sid, base_list, geom=g, amulet_anoint=amulet_anoint)
        scored_cands: list[tuple[float, float, int, je.Jewel, tuple[str, ...]]] = []
        for jw, disc in cands:
            trial_base = base_list
            if disc:
                trimmed = _trim_base_leaves_for_disconnected(base_list, len(disc), prot_sockets, geom=g)
                if trimmed is None:
                    continue
                trial_base = trimmed
            trial_loadout = list(base_rares)
            trial_loadout[s_idx] = jw
            r = v7sim.eval_v7_build(
                trial_base,
                vk,
                t,
                spk,
                detailed=False,
                jewel_loadout=trial_loadout,
                disconnected_nodes=disc,
                **eval_extra_kw,
            )
            if r is None:
                continue
            raw_sc = float(r["score"])
            pool_val = int(r["defenses"]["pool"])
            sc_val = raw_sc + (0.0 if passes_hard_acceptance(r, t) else -5000.0)
            scored_cands.append((sc_val, raw_sc, pool_val, jw, disc))
            price_d = je.estimate_jewel_price_div(
                jw,
                geom=g,
                meta_skills=ps.meta_skills,
                meta_keystones=ps.meta_keystones,
                build_dump_stats=ps.build_dump_stats,
                meta_notables=ps.meta_notables,
                good_notables=ps.good_notables,
            )
            prev = family_best_preview.get(jw.family)
            if prev is None or sc_val > prev["score"]:
                family_best_preview[jw.family] = {
                    "score": round(sc_val, 4),
                    "raw_score": round(raw_sc, 4),
                    "est_price_div": round(price_d, 2),
                    "socket_nid": sid,
                }
        # Keep top passing candidates, top raw-score per family, highest-Pool anchor, AND sustain rares
        # so high-DPS uniques (Prism +3, Against the Darkness, Megalomaniac) can pair with defensive &
        # sustain jewels (Heart of the Well, Sustain Sapphire) in the joint combinatorial search!
        scored_cands.sort(key=lambda x: (-round(x[0], 9), x[3].family))
        top_list: list[tuple[je.Jewel, tuple[str, ...]]] = []
        seen_jw: set[tuple] = set()
        for _, _, _, jw, disc in scored_cands[: max(3, top_per_socket // 2)]:
            key = (jw, disc)
            if key not in seen_jw:
                seen_jw.add(key)
                top_list.append(key)
        # Always include highest-Pool candidate on this socket (e.g. Heart of the Well +ES Body Armour)
        if scored_cands:
            _, _, _, best_pool_jw, best_pool_disc = max(scored_cands, key=lambda x: (x[2], round(x[1], 9)))
            if (best_pool_jw, best_pool_disc) not in seen_jw:
                seen_jw.add((best_pool_jw, best_pool_disc))
                top_list.append((best_pool_jw, best_pool_disc))
        # Always include sustain rare Sapphire (mana_regen_pct) so multi-socket sustain synergies survive Stage 1
        for _, _, _, jw, disc in scored_cands:
            if (
                isinstance(jw, je.StandardRareJewel)
                and any(m.stat_key == "mana_regen_pct" for m in jw.mods)
                and (jw, disc) not in seen_jw
            ):
                seen_jw.add((jw, disc))
                top_list.append((jw, disc))
                break
        best_by_fam_raw: dict[str, tuple[float, je.Jewel, tuple[str, ...]]] = {}
        for _, raw_sc, _, jw, disc in scored_cands:
            prev_f = best_by_fam_raw.get(jw.family)
            if prev_f is None or raw_sc > prev_f[0]:
                best_by_fam_raw[jw.family] = (raw_sc, jw, disc)
        for _, jw, disc in sorted(best_by_fam_raw.values(), key=lambda x: -round(x[0], 9)):
            if len(top_list) >= top_per_socket + 4:
                break
            key = (jw, disc)
            if key not in seen_jw:
                seen_jw.add(key)
                top_list.append(key)
        # Always retain baseline rare as safe fallback
        if all(j != base_rares[s_idx] for j, _ in top_list):
            top_list.append((base_rares[s_idx], ()))
        per_socket_ranked.append(top_list)

    # Joint combinatorial search respecting Limit: 1, tier total price cap, roll_policy, and hard acceptance!
    joint_cands: list[tuple[float, tuple[je.Jewel, ...], list[str], list[str]]] = []
    req_disc = {str(n) for n in (required_disconnected_nodes or ())}
    for combo in itertools.product(*per_socket_ranked):
        jws = tuple(j for j, _ in combo)
        seen_u: set[str] = set()
        if any(j.unique_limit == 1 and (j.family in seen_u or seen_u.add(j.family)) for j in jws):  # type: ignore[func-returns-value]
            continue
        disc_all = sorted({d for _, ds in combo for d in ds} | req_disc, key=int)
        if req_disc and not req_disc.issubset(set(disc_all)):
            continue
        trial_base = base_list
        if disc_all:
            trimmed = _trim_base_leaves_for_disconnected(base_list, len(disc_all), prot_sockets, geom=g)
            if trimmed is None:
                continue
            trial_base = trimmed
        vrep = je.validate_jewel_loadout(
            jws,
            t,
            trial_base,
            g,
            disconnected_nodes=disc_all,
            meta_skills=ps.meta_skills,
            meta_keystones=ps.meta_keystones,
            build_dump_stats=ps.build_dump_stats,
            meta_notables=ps.meta_notables,
            good_notables=ps.good_notables,
        )
        if not vrep.valid:
            continue
        if any(rp.validate_jewel_roll_realism(j, t) for j in jws):
            continue
        pub_errs = val.validate_jewel_loadout_publication(
            jws,
            t,
            trial_base,
            g,
            disconnected_nodes=disc_all,
            anoint_notable=amulet_anoint,
            meta_skills=ps.meta_skills,
            meta_keystones=ps.meta_keystones,
            build_dump_stats=ps.build_dump_stats,
            meta_notables=ps.meta_notables,
            good_notables=ps.good_notables,
        )
        if pub_errs:
            continue
        r_fast = v7sim.eval_v7_build(
            trial_base,
            vk,
            t,
            spk,
            detailed=False,
            jewel_loadout=jws,
            disconnected_nodes=disc_all,
            **eval_extra_kw,
        )
        if r_fast is None:
            continue
        sc_f = float(r_fast["score"]) + (0.0 if passes_hard_acceptance(r_fast, t) else -5000.0)
        joint_cands.append((sc_f, jws, trial_base, disc_all))

    joint_cands.sort(key=lambda x: -round(x[0], 9))

    best_out: dict | None = None
    for _, jws, trial_base, disc_all in joint_cands[: max(1, top_joint_full_verify)]:
        r_full = v7sim.eval_v7_build(
            trial_base,
            vk,
            t,
            spk,
            detailed=True,
            jewel_loadout=jws,
            disconnected_nodes=disc_all,
            **eval_extra_kw,
        )
        if r_full is None:
            continue
        ok = passes_hard_acceptance(r_full, t)
        cand_rank = (1 if ok else 0, float(r_full["score"]))
        if best_out is None or cand_rank > best_out["_rank"]:
            je_info = r_full["jewel_eval"]
            best_out = {
                "_rank": cand_rank,
                "tier": t,
                "winning_loadout": list(jws),
                "serialized_loadout": [v7sim.serialize_jewel(j) for j in jws],
                "disconnected_nodes": disc_all,
                "base_nodes": trial_base,
                "eval_result": r_full,
                "winning_score": float(r_full["score"]),
                "baseline_rare_score": baseline_score,
                "total_price_div": float(je_info["total_price_div"]),
                "per_jewel_prices": list(je_info["per_jewel_prices"]),
                "family_best_preview": family_best_preview,
            }

    if best_out is None:
        if passes_hard_acceptance(base_res, t) and not req_disc:
            je_b = base_res["jewel_eval"]
            return {
                "tier": t,
                "winning_loadout": list(base_rares),
                "serialized_loadout": [v7sim.serialize_jewel(j) for j in base_rares],
                "disconnected_nodes": [],
                "base_nodes": base_list,
                "eval_result": base_res,
                "winning_score": baseline_score,
                "baseline_rare_score": baseline_score,
                "total_price_div": float(je_b["total_price_div"]),
                "per_jewel_prices": list(je_b["per_jewel_prices"]),
                "family_best_preview": family_best_preview,
            }
        raise RuntimeError(f"No legal jewel loadout passed hard acceptance for {tier} ({vk}/{spk})")
    if best_out["_rank"][0] == 0:
        raise RuntimeError(f"No legal jewel loadout passed hard acceptance for {tier} ({vk}/{spk})")
    best_out.pop("_rank", None)
    return best_out


def _worker_phase_a_pack(task: dict) -> list[dict]:
    """Parallel worker for Phase A global 31-ascendancy x support x Spirit-buff competition."""
    tier = task["tier"]
    nodes = task["nodes"]
    jws = [v7sim.deserialize_jewel(x) for x in task["jewels"]] if task["jewels"] is not None else None
    asc_spec = task["asc_spec"]
    vk = "v8_ele_early" if tier == "early" else "v8_ele_honed"
    anoint = "Patient Barrier" if tier == "early" else "Celestial Concoction"
    sups = [k for k, sp in v7sim.V7_SUPPORT_PROFILES.items() if tier in sp["tiers"] and not sp.get("cold_att")]
    ee_list: list[str | None] = list(v7sim.EE_SUPPORT_PROFILES.keys()) if asc_spec["use_ee"] else [None]
    solar_opts = [False] if (tier == "early" or asc_spec["use_grace"]) else [True]
    buff_opts = list(CANDIDATE_SPIRIT_BUFFS) if asc_spec["use_grace"] else ["none"]
    rows: list[dict] = []
    for use_sol in solar_opts:
        for buff in buff_opts:
            for spk in sups:
                for ee_pk in ee_list:
                    r = v7sim.eval_v7_build(
                        nodes,
                        vk,
                        tier,
                        spk,
                        detailed=False,
                        enforce_pool_floor=False,
                        jewel_loadout=jws,
                        amulet_anoint=anoint,
                        karui_lesson="kaom",
                        ee_support_profile=ee_pk,
                        asc_overrides=asc_spec["asc_overrides"],
                        use_solar_amulet=use_sol,
                        weapon_base="Hexed Blade",
                        extra_spirit_buff=buff,  # type: ignore[arg-type]
                    )
                    if r is None:
                        continue
                    rows.append(
                        {
                            "tier": tier,
                            "asc_key": asc_spec["key"],
                            "asc_overrides": dict(asc_spec["asc_overrides"]),
                            "use_grace": bool(asc_spec["use_grace"]),
                            "use_ee": bool(asc_spec["use_ee"]),
                            "use_solar": bool(use_sol),
                            "buff": buff,
                            "sup": spk,
                            "ee_prof": ee_pk,
                            "weapon_base": "Hexed Blade",
                            "gear_suffix_profile": "balanced",
                            "anoint": anoint,
                            "karui": "kaom",
                            "ok": passes_hard_acceptance(r, tier),
                            "score": float(r["score"]),
                            "pool": int(r["defenses"]["pool"]),
                        }
                    )
    return rows


def _worker_refine_config_pack(task: dict) -> dict:
    """Parallel worker for 5-dagger x 3-gear-suffix x 17-anoint x 2-Karui x Spirit-buff refinement."""
    tier = task["tier"]
    cfg = dict(task["cfg"])
    nodes = task["nodes"]
    jws = [v7sim.deserialize_jewel(x) for x in task["jewels"]] if task["jewels"] is not None else None
    vk = "v8_ele_early" if tier == "early" else "v8_ele_honed"
    buff_opts = list(CANDIDATE_SPIRIT_BUFFS) if cfg["use_grace"] else ["none"]
    best_row: dict | None = None
    for wb in CANDIDATE_WEAPON_BASES:
        for gprof in CANDIDATE_GEAR_SUFFIX_PROFILES:
            for buff in buff_opts:
                for kar in CANDIDATE_KARUI_LESSONS:
                    for an in CANDIDATE_AMULET_ANOINTS:
                        r = v7sim.eval_v7_build(
                            nodes,
                            vk,
                            tier,
                            cfg["sup"],
                            detailed=False,
                            enforce_pool_floor=False,
                            jewel_loadout=jws,
                            amulet_anoint=an,
                            karui_lesson=kar,  # type: ignore[arg-type]
                            ee_support_profile=cfg["ee_prof"],
                            asc_overrides=cfg["asc_overrides"],
                            use_solar_amulet=cfg["use_solar"],
                            weapon_base=wb,
                            extra_spirit_buff=buff,  # type: ignore[arg-type]
                            gear_suffix_profile=gprof,
                        )
                        if r is None:
                            continue
                        ok = passes_hard_acceptance(r, tier)
                        sc = float(r["score"])
                        rk = (1 if ok else 0, sc)
                        if best_row is None or rk > best_row["_rk"]:
                            best_row = {
                                "_rk": rk,
                                "tag": task["tag"],
                                "cfg": {
                                    **cfg,
                                    "weapon_base": wb,
                                    "gear_suffix_profile": gprof,
                                    "buff": buff,
                                    "karui": kar,
                                    "anoint": an,
                                },
                                "ok": ok,
                                "score": sc,
                            }
    assert best_row is not None
    best_row.pop("_rk", None)
    return best_row


def _worker_opt_tree_pack(task: dict) -> dict | None:
    """Parallel worker for co-adapted zero-Attribute-bloat passive tree optimization (Hybrid or CI)."""
    tier = task["tier"]
    cfg = dict(task["cfg"])
    seed = list(task["seed_nodes"])
    is_ci = bool(task.get("is_ci", False))
    jws = [v7sim.deserialize_jewel(x) for x in task["jewels"]] if task["jewels"] is not None else None
    vk = "v8_ele_early" if tier == "early" else "v8_ele_honed"
    bud = v7sim.STAGE_BUDGETS[tier]
    pool = build_candidate_pool(max_hops=24, top_n=180)
    if is_ci:
        p_ci = prog.path_within_allowed(
            set(seed) | {v10.START_ID}, "56349", set(v10.EFF_NODES.keys()), v10.ADJ, include_src=False
        )
        if p_ci is None:
            return None
        ci_set = set(seed) | set(p_ci)
        prot_ci = {"56349"} | {n for n in ci_set if n in v10.JEWEL_NODES}
        if len(ci_set) > bud:
            trimmed = toh.trim_leaves_for_disconnected(
                sorted(ci_set, key=int),
                len(ci_set) - bud,
                v10.START_ID,
                v10.ADJ,
                _invoker_node_heuristic,
                protected=prot_ci,
                avoid_dead_end_nodes=v10.ATTR_NODES,
            )
            if trimmed is None:
                return None
            seed = trimmed
        es_nots = [
            n
            for n, st in v7sim.V7_NODE_STATS.items()
            if (
                st.get("es_pct", 0) >= 20
                or st.get("body_es_inc", 0) >= 40
                or st.get("helm_es_inc", 0) >= 40
                or st.get("spectral_ward", 0) > 0
            )
            and v10.MONK_GRAPH.root_dist.get(n, 999) <= 24
        ]
        pool_use = list(dict.fromkeys(es_nots + pool))[:140]
        prot = {"56349"} | {n for n in seed if n in v10.JEWEL_NODES}
    else:
        es_nots_h = [
            n
            for n, st in v7sim.V7_NODE_STATS.items()
            if (
                st.get("es_pct", 0) >= 20
                or st.get("body_es_inc", 0) >= 40
                or st.get("helm_es_inc", 0) >= 40
                or st.get("spectral_ward", 0) > 0
            )
            and v10.MONK_GRAPH.root_dist.get(n, 999) <= 24
        ]
        pool_use = list(dict.fromkeys(pool[:125] + es_nots_h))[:155]
        prot = {n for n in seed if n in v10.JEWEL_NODES}

    def _eval(nset: set[str]) -> float:
        if is_ci and "56349" not in nset:
            return -1e9
        dead_a, cyc_a, zero_a = audit_attribute_node_bloat(nset)
        if dead_a or cyc_a or zero_a:
            return -1e8
        full = nset | {v10.START_ID}
        edges = sum(1 for u in full for v in v10.ADJ.get(u, ()) if v in full and int(u) < int(v))
        if edges != len(full) - 1:
            return -1e8
        r = v7sim.eval_v7_build(
            sorted(nset, key=int),
            vk,
            tier,
            cfg["sup"],
            detailed=False,
            enforce_pool_floor=False,
            jewel_loadout=jws,
            amulet_anoint=cfg["anoint"],
            karui_lesson=cfg["karui"],  # type: ignore[arg-type]
            ee_support_profile=cfg["ee_prof"],
            asc_overrides=cfg["asc_overrides"],
            use_solar_amulet=cfg["use_solar"],
            weapon_base=cfg["weapon_base"],
            extra_spirit_buff=cfg["buff"],  # type: ignore[arg-type]
            gear_suffix_profile=cfg.get("gear_suffix_profile", "balanced"),
        )
        if r is None:
            return -1e9
        pool_v = float(r["defenses"]["pool"])
        floor_v = float(v7sim.POOL_FLOORS[tier])
        pen = (
            0.0
            if passes_hard_acceptance(r, tier)
            else ((-2000.0 - 2.0 * max(0.0, floor_v - pool_v)) + (0.0 if r["sustain"]["sustain_ok"] else -1500.0))
        )
        return float(r["score"]) + pen

    ls = toh.local_branch_swap_search(
        seed,
        bud,
        pool_use,
        v10.START_ID,
        v10.ADJ,
        _eval,
        node_weights=_NODE_TOTAL_WEIGHTS,
        protected=prot,
        max_rounds=int(task.get("max_rounds", 4)),
    )
    alloc = sorted(ls.alloc_nodes, key=int)
    r_full = v7sim.eval_v7_build(
        alloc,
        vk,
        tier,
        cfg["sup"],
        detailed=True,
        enforce_pool_floor=False,
        jewel_loadout=jws,
        amulet_anoint=cfg["anoint"],
        karui_lesson=cfg["karui"],  # type: ignore[arg-type]
        ee_support_profile=cfg["ee_prof"],
        asc_overrides=cfg["asc_overrides"],
        use_solar_amulet=cfg["use_solar"],
        weapon_base=cfg["weapon_base"],
        extra_spirit_buff=cfg["buff"],  # type: ignore[arg-type]
        gear_suffix_profile=cfg.get("gear_suffix_profile", "balanced"),
    )
    if r_full is None:
        return None
    return {
        "tier": tier,
        "tag": task["tag"],
        "is_ci": is_ci,
        "cfg": cfg,
        "nodes": alloc,
        "ok": passes_hard_acceptance(r_full, tier),
        "score": float(r_full["score"]),
        "res": r_full,
    }


def _worker_jewels_pack(task: dict) -> dict | None:
    """Parallel worker for 9-family jewel optimization on one finalist."""
    tier = task["tier"]
    cfg = dict(task["cfg"])
    nodes = list(task["nodes"])
    vk = "v8_ele_early" if tier == "early" else "v8_ele_honed"
    try:
        out = optimize_invoker_jewels(
            tier,
            nodes,
            variant_key=vk,
            sup_key=cfg["sup"],
            amulet_anoint=cfg["anoint"],
            karui_lesson=cfg["karui"],
            ee_support_profile=cfg["ee_prof"],
            asc_overrides=cfg["asc_overrides"],
            use_solar_amulet=cfg["use_solar"],
            weapon_base=cfg["weapon_base"],
            extra_spirit_buff=cfg["buff"],
            gear_suffix_profile=cfg.get("gear_suffix_profile", "balanced"),
        )
    except (RuntimeError, ValueError) as exc:
        return {"tier": tier, "tag": task["tag"], "is_ci": task["is_ci"], "error": str(exc)}
    return {
        "tier": tier,
        "tag": task["tag"],
        "is_ci": task["is_ci"],
        "cfg": cfg,
        "nodes": sorted(out["base_nodes"], key=int),
        "disconnected_nodes": sorted(out["disconnected_nodes"], key=int),
        "jewel_loadout": list(out["serialized_loadout"]),
        "total_price_div": float(out["total_price_div"]),
        "score": float(out["winning_score"]),
        "res": out["eval_result"],
    }


# Fixed deterministic Monk/Shadow jewel sockets used strictly as immutable starting seeds
# (never read from the changing ``v8_2_nested`` output section of ``invoker_results.json``).
SEED_CORE_SOCKETS: tuple[str, ...] = ("25809", "31683", "53779")


def _grow_sim_guided_seed_tree(tier: str) -> tuple[str, list[str], list[dict]]:
    """Build a deterministic, cycle-free, zero-Attribute-bloat starting tree straight from Monk Start (`START_ID`).

    Uses pure simulator-guided greedy Steiner growth (highest marginal ``(score - pool_deficit_pen) / path_len``)
    over the static PoE2 1.0 passive graph with ZERO reads from any mutable output JSON.
    """
    budget = v7sim.STAGE_BUDGETS[tier]
    vk = "v8_ele_early" if tier == "early" else "v8_ele_honed"
    sup = DEFAULT_SUP_BY_TIER[tier]
    pool = build_candidate_pool(max_hops=22, top_n=120)
    es_nots = [
        n
        for n, st in v7sim.V7_NODE_STATS.items()
        if (
            st.get("es_pct", 0) >= 20
            or st.get("body_es_inc", 0) >= 40
            or st.get("helm_es_inc", 0) >= 40
            or st.get("spectral_ward", 0) > 0
        )
        and v10.MONK_GRAPH.root_dist.get(n, 999) <= 22
    ]
    es_nots.sort(key=lambda n: (-_NODE_TOTAL_WEIGHTS.get(n, 0.0), int(n)))
    cands = list(dict.fromkeys([*es_nots, *pool]))

    alloc: set[str] = set()
    for sock in SEED_CORE_SOCKETS:
        path = prog.path_within_allowed(
            alloc | {v10.START_ID}, sock, set(v10.EFF_NODES.keys()), v10.ADJ, include_src=False
        )
        if path:
            alloc.update(path)

    jws = [_baseline_rare_jewel(tier, sid) for sid in SEED_CORE_SOCKETS]
    floor_v = float(v7sim.POOL_FLOORS[tier])

    def _obj(nset: set[str]) -> float:
        r = v7sim.eval_v7_build(
            sorted(nset, key=int),
            vk,
            tier,
            sup,
            detailed=False,
            jewel_loadout=jws,
            enforce_pool_floor=False,
        )
        if r is None:
            return -1e9
        p_def = max(0.0, floor_v - float(r["defenses"]["pool"]))
        return float(r["score"]) - 0.15 * p_def

    cur_v = _obj(alloc)
    while len(alloc) < budget:
        best_pick: tuple[list[str], float] | None = None
        best_gain = -1e18
        rem = budget - len(alloc)
        for tgt in cands:
            if tgt in alloc or tgt == v10.START_ID:
                continue
            p = prog.path_within_allowed(
                alloc | {v10.START_ID}, tgt, set(v10.EFF_NODES.keys()), v10.ADJ, include_src=False
            )
            if not p or len(p) > rem or len(p) > 8:
                continue
            cand = alloc | set(p)
            full = cand | {v10.START_ID}
            if sum(1 for u in full for v in v10.ADJ.get(u, ()) if v in full and int(u) < int(v)) != len(full) - 1:
                continue
            val = _obj(cand)
            gain = (val - cur_v) / len(p)
            if gain > best_gain:
                best_gain = gain
                best_pick = (p, val)
        if best_pick is None:
            break
        alloc.update(best_pick[0])
        cur_v = best_pick[1]

    # Fill any remaining 1-2 points with adjacent non-Attribute non-cycle small/notable nodes
    while len(alloc) < budget:
        best_n: str | None = None
        best_key: tuple[float, int] | None = None
        for u in sorted(alloc | {v10.START_ID}, key=int):
            for v in sorted(v10.ADJ.get(u, ()), key=int):
                if v in alloc or v == v10.START_ID or v not in v10.VALID or v in v10.ATTR_NODES:
                    continue
                if sum(1 for w in v10.ADJ.get(v, ()) if w in alloc or w == v10.START_ID) != 1:
                    continue
                k = (_NODE_TOTAL_WEIGHTS.get(v, 0.0), -int(v))
                if best_key is None or k > best_key:
                    best_key = k
                    best_n = v
        if best_n is None:
            break
        alloc.add(best_n)

    dead_a, cyc_a, zero_a = audit_attribute_node_bloat(alloc)
    assert not dead_a and not cyc_a and not zero_a, (
        f"Deterministic seed tree ({tier}, budget={budget}) has Attribute bloat: dead={dead_a}, cyc={cyc_a}, zero={zero_a}"
    )
    assert len(alloc) == budget, f"Deterministic seed tree ({tier}) size {len(alloc)} != budget {budget}"
    nodes = sorted(alloc, key=int)
    return tier, nodes, [v7sim.serialize_jewel(j) for j in jws]


def build_deterministic_seed_inputs(*, max_workers: int = 4) -> dict[str, dict]:
    """Return fixed, immutable deterministic seed inputs for all 4 tiers (zero dependency on mutable output JSON)."""
    tiers = ("early", "mid", "late", "chase")
    workers = max(1, min(int(max_workers), len(tiers)))
    if workers > 1:
        with ProcessPoolExecutor(max_workers=workers) as ex:
            rows = list(ex.map(_grow_sim_guided_seed_tree, tiers))
    else:
        rows = [_grow_sim_guided_seed_tree(tk) for tk in tiers]
    return {tk: {"nodes": nodes, "jewels": jewels} for tk, nodes, jewels in rows}


def optimize_full_v10_pack(
    *,
    max_workers: int | None = None,
    write_results: bool = False,
    results_path: Path | None = None,
) -> dict:
    """Reproducible 24-worker end-to-end Invoker Dagger v10.0.0 optimizer across all 4 tiers + Acts 1-6.

    Runs strictly from immutable, code-derived deterministic seed inputs (``build_deterministic_seed_inputs()``)
    so repeated runs never feed back from or depend on prior mutable ``v8_2_nested`` outputs:
      1. Phase A: Exhaustive 31-ascendancy x support x Spirit-buff competition + 5-dagger x 3-suffix x 17-anoint x 2-Karui refinement.
      2. Phase B: Co-adapted passive tree optimization (Hybrid Life+ES vs Chaos Inoculation vs EE vs Conflux)
         strictly enforcing ``audit_attribute_node_bloat(nodes) == ([], [], [])``.
      3. Phase C: Full 9-family jewel optimization, Early->Mid <=10 respec enforcement, zero-bloat Act 1-6 campaign
         with Act 2-6 1-desired-mod standard jewels validated via ``core.validators.validate_campaign_jewel_socket_legality``,
         and full final travel-map replay persisting ALL ``eval_v7_build`` fields.
    """
    t0 = time.time()
    sup_errs = v7sim.validate_support_profile_gems()
    if sup_errs:
        raise RuntimeError(f"Support profile validation failed: {sup_errs}")
    audit_rep = ta.audit_tree_zero_value(tp.INVOKER_DAGGER_PROFILE)
    if not audit_rep.passed:
        raise RuntimeError(f"Whole-tree zero-value audit failed: {audit_rep.unexplained_zero_nodes[:5]}")

    seed_inputs = build_deterministic_seed_inputs()
    workers = max_workers or min(24, os.cpu_count() or 8)

    # Phase A: Global Ascendancy x Support x Spirit-Buff Sweep
    pa_tasks = [
        {
            "tier": tk,
            "nodes": list(seed_inputs[tk]["nodes"]),
            "jewels": list(seed_inputs[tk]["jewels"]),
            "asc_spec": asc,
        }
        for tk in ("early", "mid", "late", "chase")
        for asc in ENUMERATED_ASCENDANCIES
    ]
    pa_by_tier: dict[str, list[dict]] = {tk: [] for tk in ("early", "mid", "late", "chase")}
    with ProcessPoolExecutor(max_workers=workers) as ex:
        for chunk in ex.map(_worker_phase_a_pack, pa_tasks):
            for row in chunk:
                pa_by_tier[row["tier"]].append(row)

    # Select top diverse archetypes per tier (best overall, best Grace+Conflux, best EE, best alt support)
    ref_tasks: list[dict] = []
    for tk in ("early", "mid", "late", "chase"):
        rows = sorted(pa_by_tier[tk], key=lambda r: (1 if r["ok"] else 0, r["score"]), reverse=True)
        picks: list[tuple[str, dict]] = []
        if rows:
            picks.append(("best_overall", rows[0]))
        gc_rows = [r for r in rows if r["use_grace"] and r["buff"] == "elemental_conflux"]
        if gc_rows and gc_rows[0]["asc_key"] != rows[0]["asc_key"]:
            picks.append(("best_grace_conflux", gc_rows[0]))
        ee_rows = [r for r in rows if r["use_ee"]]
        if ee_rows:
            picks.append(("best_ee", ee_rows[0]))
        alt_rows = [r for r in rows if r["sup"] != rows[0]["sup"]]
        if alt_rows:
            picks.append(("alt_sup", alt_rows[0]))
        for tag, cfg in picks:
            ref_tasks.append(
                {
                    "tier": tk,
                    "tag": tag,
                    "cfg": cfg,
                    "nodes": list(seed_inputs[tk]["nodes"]),
                    "jewels": list(seed_inputs[tk]["jewels"]),
                }
            )

    with ProcessPoolExecutor(max_workers=workers) as ex:
        refined = list(ex.map(_worker_refine_config_pack, ref_tasks))

    # Phase B: Co-adapted tree optimization (Hybrid + Chaos Inoculation)
    pb_tasks: list[dict] = []
    for item in refined:
        tk = item["cfg"]["tier"]
        pb_tasks.append(
            {
                "tier": tk,
                "tag": item["tag"],
                "is_ci": False,
                "cfg": item["cfg"],
                "seed_nodes": list(seed_inputs[tk]["nodes"]),
                "jewels": list(seed_inputs[tk]["jewels"]),
                "max_rounds": 5,
            }
        )
        if item["tag"] in ("best_overall", "best_grace_conflux"):
            pb_tasks.append(
                {
                    "tier": tk,
                    "tag": f"CI_{item['tag']}",
                    "is_ci": True,
                    "cfg": item["cfg"],
                    "seed_nodes": list(seed_inputs[tk]["nodes"]),
                    "jewels": list(seed_inputs[tk]["jewels"]),
                    "max_rounds": 5,
                }
            )
    with ProcessPoolExecutor(max_workers=workers) as ex:
        pb_out = [r for r in ex.map(_worker_opt_tree_pack, pb_tasks) if r is not None]

    # Phase C: 9-family jewel optimization across all finalists
    pc_tasks = [
        {"tier": r["tier"], "tag": r["tag"], "is_ci": r["is_ci"], "cfg": r["cfg"], "nodes": r["nodes"]} for r in pb_out
    ]
    with ProcessPoolExecutor(max_workers=workers) as ex:
        pc_out = [r for r in ex.map(_worker_jewels_pack, pc_tasks) if r is not None]

    winners: dict[str, dict] = {}
    leaderboard: dict[str, list[dict]] = {tk: [] for tk in ("early", "mid", "late", "chase")}
    for r in pc_out:
        leaderboard[r["tier"]].append(r)
    for tk in ("early", "mid", "late", "chase"):
        ok_rows = sorted((r for r in leaderboard[tk] if "error" not in r), key=lambda x: x["score"], reverse=True)
        if not ok_rows:
            raise RuntimeError(f"No passing finalist for tier {tk}: {leaderboard[tk]}")
        winners[tk] = ok_rows[0]

    # Enforce Early -> Mid <= 10 respec points cleanly if needed
    early_set = set(winners["early"]["nodes"]) | set(winners["early"].get("disconnected_nodes", ()))
    mid_set = set(winners["mid"]["nodes"]) | set(winners["mid"].get("disconnected_nodes", ()))
    if len(early_set - mid_set) > 10:
        mw = winners["mid"]
        mc = mw["cfg"]
        seed_m = list(winners["early"]["nodes"])
        pool_m = build_candidate_pool(max_hops=24, top_n=180)[:140]
        jws_m = [v7sim.deserialize_jewel(j) for j in mw["jewel_loadout"]]
        prot_m = {n for n in seed_m if n in v10.JEWEL_NODES}

        def _eval_mid_respec(nset: set[str]) -> float:
            if len(early_set - nset) > 8:
                return -1e8
            dead_a, cyc_a, zero_a = audit_attribute_node_bloat(nset)
            if dead_a or cyc_a or zero_a:
                return -1e8
            r = v7sim.eval_v7_build(
                sorted(nset, key=int),
                "v8_ele_honed",
                "mid",
                mc["sup"],
                detailed=False,
                enforce_pool_floor=False,
                jewel_loadout=jws_m,
                amulet_anoint=mc["anoint"],
                karui_lesson=mc["karui"],  # type: ignore[arg-type]
                ee_support_profile=mc["ee_prof"],
                asc_overrides=mc["asc_overrides"],
                use_solar_amulet=mc["use_solar"],
                weapon_base=mc["weapon_base"],
                extra_spirit_buff=mc["buff"],  # type: ignore[arg-type]
                gear_suffix_profile=mc.get("gear_suffix_profile", "balanced"),
            )
            if r is None:
                return -1e9
            return float(r["score"]) + (0.0 if passes_hard_acceptance(r, "mid") else -2000.0)

        ls_m = toh.local_branch_swap_search(
            seed_m,
            v7sim.STAGE_BUDGETS["mid"],
            pool_m,
            v10.START_ID,
            v10.ADJ,
            _eval_mid_respec,
            node_weights=_NODE_TOTAL_WEIGHTS,
            protected=prot_m,
            max_rounds=4,
        )
        jopt_m = optimize_invoker_jewels(
            "mid",
            sorted(ls_m.alloc_nodes, key=int),
            variant_key="v8_ele_honed",
            sup_key=mc["sup"],
            amulet_anoint=mc["anoint"],
            karui_lesson=mc["karui"],
            ee_support_profile=mc["ee_prof"],
            asc_overrides=mc["asc_overrides"],
            use_solar_amulet=mc["use_solar"],
            weapon_base=mc["weapon_base"],
            extra_spirit_buff=mc["buff"],
            gear_suffix_profile=mc.get("gear_suffix_profile", "balanced"),
            protected_nodes=early_set & set(ls_m.alloc_nodes),
        )
        winners["mid"] = {
            "tier": "mid",
            "tag": "mid_respec_legal",
            "is_ci": False,
            "cfg": mc,
            "nodes": sorted(jopt_m["base_nodes"], key=int),
            "disconnected_nodes": sorted(jopt_m["disconnected_nodes"], key=int),
            "jewel_loadout": list(jopt_m["serialized_loadout"]),
            "total_price_div": float(jopt_m["total_price_div"]),
            "score": float(jopt_m["winning_score"]),
            "res": jopt_m["eval_result"],
        }

    geom = je.get_default_geometry()

    def _build_nested_for_winners(cur_winners: dict[str, dict]) -> tuple[dict, dict, dict]:
        cn = build_nested_campaign(cur_winners["early"]["nodes"])
        cj: dict[str, list[dict]] = {}
        for s in ("1", "2", "3", "4", "5", "6"):
            socks_s = sorted((n for n in cn[s] if n in v10.JEWEL_NODES), key=int)
            cj[s] = [] if s == "1" else [v7sim.serialize_jewel(campaign_1mod_jewel_for_socket(sn)) for sn in socks_s]
        for s in ("1", "2", "3", "4", "5", "6"):
            jws_s = [v7sim.deserialize_jewel(j) for j in cj[s]]
            errs = val.validate_campaign_jewel_socket_legality(f"Act {s}", cn[s], jws_s, geom=geom)
            if errs:
                raise RuntimeError(f"Campaign Act {s} jewel legality failed: {errs}")
        nested_d: dict = {
            "campaign_nodes": {str(k): [str(x) for x in v] for k, v in cn.items()},
            "campaign_jewels": {str(k): list(v) for k, v in cj.items()},
        }
        for tk_i in ("early", "mid", "late", "chase"):
            w = cur_winners[tk_i]
            c = dict(w["cfg"])
            r = dict(w["res"])
            base_n = sorted(w["nodes"], key=int)
            disc_n = sorted(w.get("disconnected_nodes", ()), key=int)
            if c["sup"] == "chase_v6_eff2_cc2_vorana_ea2_rigwald2":
                c["sup"] = "v8_chase_eff2_cc2_vorana_ea2_rig2"
                r["supports"] = "v8_chase_eff2_cc2_vorana_ea2_rig2"
            w["cfg"] = c
            r["nodes"] = base_n
            r["jewel_base_nodes"] = base_n
            r["disconnected_nodes"] = disc_n
            r["jewel_loadout"] = list(w["jewel_loadout"])
            r["jewel_eval_score"] = r["score"]
            r["ascendancy_key"] = c["asc_key"]
            r["asc_overrides"] = dict(c["asc_overrides"])
            r["use_solar_amulet"] = bool(c["use_solar"])
            r["amulet_anoint"] = c["anoint"]
            r["karui_lesson"] = c["karui"]
            r["weapon_base"] = c["weapon_base"]
            r["extra_spirit_buff"] = c["buff"]
            r["gear_suffix_profile"] = c.get("gear_suffix_profile", "balanced")
            r["ee_support_profile"] = c.get("ee_prof")
            r["ee_quality"] = 20 if c["asc_overrides"].get("use_ee") else 0
            nested_d[tk_i] = r
        return cn, cj, nested_d

    def _eval_on_final_tmap(rec: dict, tk_i: str, tmap_i: dict[str, str]) -> dict | None:
        jws_f = [v7sim.deserialize_jewel(j) for j in rec["jewel_loadout"]]
        return v7sim.eval_v7_build(
            rec["jewel_base_nodes"],
            rec["variant"],
            tk_i,
            rec["supports"],
            detailed=True,
            lavianga_roll_pct=75.0,
            enforce_pool_floor=False,
            travel_map=tmap_i,
            jewel_loadout=jws_f,
            disconnected_nodes=rec.get("disconnected_nodes", ()),
            amulet_anoint=rec.get("amulet_anoint"),
            karui_lesson=rec.get("karui_lesson", "kaom"),
            asc_overrides=rec.get("asc_overrides"),
            use_solar_amulet=rec.get("use_solar_amulet"),
            ee_support_profile=rec.get("ee_support_profile"),
            ee_quality=int(rec.get("ee_quality", 0)),
            weapon_base=rec.get("weapon_base"),
            extra_spirit_buff=rec.get("extra_spirit_buff", "none"),
            gear_suffix_profile=rec.get("gear_suffix_profile", "balanced"),
        )

    from sebbuild_poe2.invoker import builder as _inv_b

    # Assemble nested payload and unconditionally replay ALL 4 endgame tiers on the exact final 10-stage
    # travel allocation (`builder.plan_10stage_travel_maps_for_results`), falling back to the next highest
    # passing finalist if a razor-edge winner drops below hard acceptance under the constrained travel split.
    camp_nodes, camp_jewels, new_nested = _build_nested_for_winners(winners)
    final_tmaps = _inv_b.plan_10stage_travel_maps_for_results(new_nested)

    endgame = ((7, "early"), (8, "mid"), (9, "late"), (10, "chase"))
    for st_i, tk in endgame:
        r_final = _eval_on_final_tmap(new_nested[tk], tk, final_tmaps[st_i])
        if r_final is None or not passes_hard_acceptance(r_final, tk):
            # Try remaining passing finalists in leaderboard[tk] (sorted by score) under the exact final travel map
            alt_rows = sorted(
                (row for row in leaderboard[tk] if "error" not in row and row is not winners[tk]),
                key=lambda x: x["score"],
                reverse=True,
            )
            recovered = False
            for alt in alt_rows:
                cand_winners = dict(winners)
                cand_winners[tk] = alt
                # Preserve Early -> Mid <= 10 respec constraint if swapping early or mid
                e_s = set(cand_winners["early"]["nodes"]) | set(cand_winners["early"].get("disconnected_nodes", ()))
                m_s = set(cand_winners["mid"]["nodes"]) | set(cand_winners["mid"].get("disconnected_nodes", ()))
                if len(e_s - m_s) > 10:
                    continue
                cn_alt, cj_alt, nested_alt = _build_nested_for_winners(cand_winners)
                tmaps_alt = _inv_b.plan_10stage_travel_maps_for_results(nested_alt)
                r_alt = _eval_on_final_tmap(nested_alt[tk], tk, tmaps_alt[st_i])
                if r_alt is not None and passes_hard_acceptance(r_alt, tk):
                    winners[tk] = alt
                    camp_nodes, camp_jewels, new_nested, final_tmaps = cn_alt, cj_alt, nested_alt, tmaps_alt
                    recovered = True
                    break
            if not recovered:
                # Re-try replacing any non-ES jewel in `new_nested[tk]` with a tier-legal ES Sapphire on `final_tmaps[st_i]`
                rec_cur = new_nested[tk]
                cur_jws = list(rec_cur["jewel_loadout"])
                for j_idx, j_dict in enumerate(cur_jws):
                    has_es = j_dict.get("family") == "standard_rare" and any(
                        m.get("stat_key") == "inc_es" for m in j_dict.get("mods", ())
                    )
                    if has_es:
                        continue
                    trial_jws = list(cur_jws)
                    trial_jws[j_idx] = v7sim.serialize_jewel(_baseline_rare_jewel(tk, j_dict["socket_nid"]))
                    rec_try = dict(rec_cur)
                    rec_try["jewel_loadout"] = trial_jws
                    rec_try["disconnected_nodes"] = []
                    r_try = _eval_on_final_tmap(rec_try, tk, final_tmaps[st_i])
                    if r_try is not None and passes_hard_acceptance(r_try, tk):
                        rec_cur["jewel_loadout"] = trial_jws
                        rec_cur["disconnected_nodes"] = []
                        winners[tk]["jewel_loadout"] = trial_jws
                        winners[tk]["disconnected_nodes"] = []
                        recovered = True
                        break
            if not recovered:
                diag = (
                    "None (attrs/legality)"
                    if r_final is None
                    else f"pool={r_final['defenses']['pool']}/{v7sim.POOL_FLOORS[tk]}, sustain={r_final['sustain']}"
                )
                raise RuntimeError(f"Final travel-map replay failed hard acceptance for {tk}: {diag}")

    # A replacement can change earlier travel choices. Only persist evaluations
    # made against the complete, settled progression, including jewel changes.
    final_tmaps = _inv_b.plan_10stage_travel_maps_for_results(new_nested)
    for st_i, tk in endgame:
        rec = new_nested[tk]
        r_final = _eval_on_final_tmap(rec, tk, final_tmaps[st_i])
        if r_final is None or not passes_hard_acceptance(r_final, tk):
            raise RuntimeError(f"Final progression failed hard acceptance for {tk} after fallback selection")
        # Apply ALL computed `r_final` fields (including `bossing`, `conditional_uptimes`, `notables`, etc.)
        # and overlay preserved structural metadata so zero stale pre-replay fields survive.
        merged_rec = dict(r_final)
        merged_rec.update(
            {
                "nodes": list(rec["nodes"]),
                "jewel_base_nodes": list(rec["jewel_base_nodes"]),
                "disconnected_nodes": list(rec["disconnected_nodes"]),
                "jewel_loadout": list(rec["jewel_loadout"]),
                "jewel_eval_score": float(r_final["score"]),
                "ascendancy_key": rec["ascendancy_key"],
                "asc_overrides": dict(rec["asc_overrides"]),
                "use_solar_amulet": bool(rec["use_solar_amulet"]),
                "amulet_anoint": rec["amulet_anoint"],
                "karui_lesson": rec["karui_lesson"],
                "weapon_base": rec["weapon_base"],
                "extra_spirit_buff": rec["extra_spirit_buff"],
                "gear_suffix_profile": rec.get("gear_suffix_profile", "balanced"),
                "ee_support_profile": rec.get("ee_support_profile"),
                "ee_quality": int(rec.get("ee_quality", 0)),
                "travel_map": dict(final_tmaps[st_i]),
            }
        )
        new_nested[tk] = merged_rec
        winners[tk]["res"] = merged_rec
        winners[tk]["score"] = float(r_final["score"])

    if write_results:
        res_file = results_path or P.INVOKER_RESULTS_JSON
        saved_all = json.loads(res_file.read_text()) if res_file.exists() else {}
        saved_all["v8_2_nested"] = new_nested
        res_file.write_text(json.dumps(saved_all, indent=2) + "\n")

    print(f"Completed full reproducible Invoker v10.0.0 optimization in {time.time() - t0:.1f}s")
    return {
        "winners": winners,
        "leaderboard": leaderboard,
        "campaign_nodes": camp_nodes,
        "campaign_jewels": camp_jewels,
        "nested": new_nested,
    }


def main(
    tiers: Sequence[str] = ("early", "mid", "late", "chase"),
    *,
    max_workers: int | None = None,
    write_results: bool = False,
) -> None:
    """Run the full reproducible Invoker Dagger v10.0.0 optimization and print tier summaries."""
    _ = tiers
    out = optimize_full_v10_pack(max_workers=max_workers, write_results=write_results)
    for tk in ("early", "mid", "late", "chase"):
        w = out["winners"][tk]
        r = w["res"]
        c = w["cfg"]
        n_attr = sum(1 for n in w["nodes"] if n in v10.ATTR_NODES)
        print(
            f"[{tk:5s}] {c['asc_key']} | {c['weapon_base']} | gp={c.get('gear_suffix_profile', 'balanced')} "
            f"| buff={c['buff']} | an={c['anoint']} | sup={c['sup']} | "
            f"Boss={r['offense']['sustained_boss_dps']:,} Clear={r['clearing']['clear_dps']:,} "
            f"Pool={r['defenses']['pool']} (L={r['defenses']['life']}/ES={r['defenses']['es']}) "
            f"Attr={n_attr}/{len(w['nodes'])} Score={w['score']:.2f}"
        )


if __name__ == "__main__":
    import argparse

    _ap = argparse.ArgumentParser(description="Run full reproducible Invoker Dagger v10.0.0 optimization.")
    _ap.add_argument("--workers", type=int, default=None, help="Max worker processes (default: min(24, cpu_count)).")
    _ap.add_argument(
        "--write", action="store_true", help="Persist winning results to data/results/invoker_results.json."
    )
    _args = _ap.parse_args()
    main(max_workers=_args.workers, write_results=_args.write)
