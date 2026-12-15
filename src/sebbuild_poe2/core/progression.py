"""Unified PoE2 1.0 monotonic progression, respec-policy enforcement, travel-attribute planner, and weapon-set checks.

Wires ``core.mechanics`` (``stage_passive_budget``, ``measure_stage_respec``, ``assert_stage_respec_legal``),
``core.validators`` (``validate_stage_progression``, ``validate_attribute_requirements``), and
``core.jewel_engine`` (``TimeLostJewel`` radius scaling on travel attribute nodes).

Enforces the exact tier & respec policy across all builds:
  * Endgame budgets (zero Expedition Boons, 24 campaign quest passives, +``extra_asc_pts``):
      Early = Lv75 (98 base), Mid = Lv85 (108 base), Late = Lv95 (118 base), Chase = Lv98 (121 base).
  * ``Act 1 → Act 6``: strictly ``0`` respec (0 node removals, 0 travel-attribute flips).
  * ``Act 6 → Early`` and ``Early → Mid``: ``<= 10`` respec points per transition (removals + travel flips).
  * ``Mid → Late`` and ``Late → Chase``: unlimited respec.
"""

from __future__ import annotations

import itertools
import math
from collections import deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import mechanics as m
from sebbuild_poe2.core import validators as v
from sebbuild_poe2.core.tree_graph import TreeGraph

AttrName = Literal["str", "dex", "int"]
_ATTR_ORDER: tuple[AttrName, ...] = ("str", "dex", "int")


def _sort_nids(nids: Iterable[str | int]) -> list[str]:
    return sorted({str(n) for n in nids}, key=lambda x: (0, int(x), "") if x.isdigit() else (1, 0, x))


def _norm_roots(start_nid: str | int | Iterable[str | int]) -> set[str]:
    if isinstance(start_nid, (str, int)):
        return {str(start_nid)}
    roots = {str(r) for r in start_nid}
    if not roots:
        raise ValueError("start_nid must contain at least one root node ID")
    return roots


def _neighbors(adj: Mapping[str, Iterable[str]], u: str) -> list[str]:
    raw = adj.get(u, ())
    return sorted((str(x) for x in raw), key=lambda x: (0, int(x), "") if x.isdigit() else (1, 0, x))


# ===========================================================================
# 1. Canonical graph connectivity, constrained routing & branch extraction
# ===========================================================================


def connected_component(
    nodes: Iterable[str | int],
    start_nid: str | int | Iterable[str | int],
    adj: Mapping[str, Iterable[str]],
) -> set[str]:
    """Return the subset of ``nodes | roots`` reachable from ``start_nid`` via ``adj``."""
    roots = _norm_roots(start_nid)
    nset = {str(n) for n in nodes} | roots
    vis: set[str] = set(roots)
    dq: deque[str] = deque(_sort_nids(roots))
    while dq:
        u = dq.popleft()
        for nb in _neighbors(adj, u):
            if nb in nset and nb not in vis:
                vis.add(nb)
                dq.append(nb)
    return vis


def verify_connected(
    nodes: Iterable[str | int],
    start_nid: str | int | Iterable[str | int],
    adj: Mapping[str, Iterable[str]],
    *,
    disconnected_allowed: Iterable[str | int] = (),
    strict: bool = False,
) -> bool:
    """Return ``True`` iff all non-disconnected ``nodes`` are connected to ``start_nid``.

    When ``strict=True``, raises ``ValueError`` naming any unreachable nodes instead of returning ``False``.
    """
    roots = _norm_roots(start_nid)
    disc = {str(n) for n in disconnected_allowed}
    backbone = ({str(n) for n in nodes} - disc) | roots
    vis = connected_component(backbone, roots, adj)
    ok = vis == backbone
    if not ok and strict:
        missing = _sort_nids(backbone - vis)
        raise ValueError(f"Disconnected passive tree! Unreachable node(s): {missing}")
    return ok


def path_within_allowed(
    src: str | int | Iterable[str | int],
    dst: str | int,
    allowed: Iterable[str | int],
    adj: Mapping[str, Iterable[str]],
    *,
    include_src: bool = False,
) -> list[str] | None:
    """Shortest deterministic path from ``src`` (node or set) to ``dst`` staying strictly inside ``allowed | src``.

    By default (``include_src=False``), returns only the newly visited nodes ``[..., dst]`` (``[]`` if ``dst`` is
    already in ``src``). Set ``include_src=True`` to prepend the starting node from ``src``. Returns ``None`` if
    ``dst`` is unreachable within ``allowed``.
    """
    src_set = _norm_roots(src)
    target = str(dst)
    allowed_set = {str(n) for n in allowed} | src_set

    if target in src_set:
        return [target] if include_src else []
    if target not in allowed_set:
        return None

    prev: dict[str, str | None] = {s: None for s in src_set}
    dq: deque[str] = deque(_sort_nids(src_set))
    while dq:
        u = dq.popleft()
        for nb in _neighbors(adj, u):
            if nb in allowed_set and nb not in prev:
                prev[nb] = u
                if nb == target:
                    path: list[str] = []
                    cur: str | None = nb
                    while cur is not None and (include_src or cur not in src_set):
                        path.append(cur)
                        if cur in src_set:
                            break
                        cur = prev[cur]
                    path.reverse()
                    return path
                dq.append(nb)
    return None


def exclusive_branch(
    nodes: Iterable[str | int],
    root: str | int,
    start_nid: str | int | Iterable[str | int],
    adj: Mapping[str, Iterable[str]],
    *,
    protected: Iterable[str | int] = (),
) -> set[str]:
    """Return the exclusive branch removed when pruning ``root`` from ``nodes``.

    Includes ``root``, any non-root nodes disconnected from ``start_nid`` once ``root`` is removed, and any
    dangling degree-<=1 non-protected stem nodes that only existed to reach ``root``.
    """
    starts = _norm_roots(start_nid)
    target = str(root)
    prot = {str(p) for p in protected} | starts
    cur = {str(n) for n in nodes} | starts
    if target not in cur or target in prot:
        return set()

    rem = cur - {target}
    kept = connected_component(rem, starts, adj)

    changed = True
    while changed:
        changed = False
        to_drop: list[str] = []
        for u in _sort_nids(kept):
            if u in prot:
                continue
            deg = sum(1 for nb in _neighbors(adj, u) if nb in kept)
            if deg <= 1:
                to_drop.append(u)
        if to_drop:
            for u in to_drop:
                kept.remove(u)
            changed = True

    return cur - kept


# ===========================================================================
# 2. Strictly nested campaign progression (0-respec Act 1 -> Act 6)
# ===========================================================================


def grow_campaign_progression(
    anchor_nodes: Iterable[str | int],
    stage_budgets: Mapping[str, int] | Sequence[tuple[str, int]],
    start_nid: str | int | Iterable[str | int],
    adj: Mapping[str, Iterable[str]],
    *,
    priority_order: Sequence[str | int] | None = None,
    score_fn: Callable[[str, str], float] | None = None,
    excluded_nodes_by_stage: Mapping[str, Iterable[str | int]] | None = None,
    disconnected_allowed: Iterable[str | int] = (),
) -> dict[str, list[str]]:
    """Build strictly nested 0-respec campaign stages inside ``anchor_nodes``.

    Guarantees ``stage[i] ⊆ stage[i+1] ⊆ anchor_nodes`` (0 respec across every transition), exact connectivity
    to ``start_nid``, and ``len(stage[i]) <= budget[i]``.

    Routing priority within each stage:
      1. Remaining nodes from ``priority_order`` (shortest path inside ``anchor_nodes`` that fits remaining budget).
      2. Greedy frontier expansion inside ``anchor_nodes`` ranked by ``score_fn(nid, stage_name)`` (or deterministic
         shortest-ID tie-break when ``score_fn`` is omitted).
    """
    roots = _norm_roots(start_nid)
    disc = {str(n) for n in disconnected_allowed}
    anchor_set = ({str(n) for n in anchor_nodes} - roots) - disc
    if not verify_connected(anchor_set, roots, adj):
        raise ValueError("anchor_nodes is not connected to start_nid")

    items = list(stage_budgets.items()) if isinstance(stage_budgets, Mapping) else list(stage_budgets)
    if not items:
        return {}

    prev_budget = -1
    for sname, bud in items:
        if bud < 0:
            raise ValueError(f"Stage {sname!r} has negative passive budget {bud}")
        if bud < prev_budget:
            raise ValueError(
                f"Stage budgets must be non-decreasing for 0-respec campaign growth ({sname}: {bud} < {prev_budget})"
            )
        if bud > len(anchor_set):
            raise ValueError(f"Stage {sname!r} budget {bud} exceeds connected anchor size {len(anchor_set)}")
        prev_budget = bud

    prio = [str(x) for x in (priority_order or ()) if str(x) in anchor_set]
    excl_map = {k: {str(x) for x in vals} for k, vals in (excluded_nodes_by_stage or {}).items()}

    cur: set[str] = set()
    out: dict[str, list[str]] = {}

    for sname, budget in items:
        excluded = excl_map.get(sname, set())
        if cur & excluded:
            raise ValueError(
                f"Stage {sname!r} excludes nodes already allocated in a prior stage: {sorted(cur & excluded)}"
            )
        allowed = (anchor_set - excluded) | roots

        # Phase 1: route priority targets that fit remaining budget
        for target in prio:
            if target in cur or target not in allowed:
                continue
            rem = budget - len(cur)
            if rem <= 0:
                break
            path = path_within_allowed(cur | roots, target, allowed, adj, include_src=False)
            if path is not None and len(path) <= rem:
                cur.update(path)

        # Phase 2: greedy frontier fill up to budget
        while len(cur) < budget:
            frontier: set[str] = set()
            for u in cur | roots:
                for nb in _neighbors(adj, u):
                    if nb in allowed and nb not in cur and nb not in roots:
                        frontier.add(nb)
            if not frontier:
                break
            if score_fn is not None:
                best = max(
                    _sort_nids(frontier),
                    key=lambda nid: (round(float(score_fn(nid, sname)), 9), -(int(nid) if nid.isdigit() else 0)),
                )
            else:
                best = _sort_nids(frontier)[0]
            cur.add(best)

        if not verify_connected(cur, roots, adj):
            raise RuntimeError(f"Stage {sname!r} failed connectivity verification")
        out[sname] = _sort_nids(cur)

    # Final strict nesting assertion
    stage_names = [sname for sname, _ in items]
    for a, b in itertools.pairwise(stage_names):
        rep = m.measure_stage_respec(out[a], out[b])
        if rep.removed_count != 0:
            raise RuntimeError(f"Campaign nesting broken between {a} and {b}: {rep.removed_count} removed")

    return out


# ===========================================================================
# 3. Time-Lost travel attribute deltas & joint travel-attribute planner
# ===========================================================================


def compute_time_lost_travel_ratios(
    alloc_nodes: Iterable[str | int],
    jewel_loadout: Sequence[je.Jewel] | None,
    geom: je.PassiveTreeGeometry | None = None,
) -> dict[str, float]:
    """Return additive fractional effect modifier per allocated small node from ``TimeLostJewel`` loadouts.

    Example: a ``Time-Lost`` jewel with ``+20%`` ``of Potency`` gives ``+0.20`` on small passives in radius; a
    ``Grand`` jewel (``-25%`` small penalty) with ``+20%`` ``of Potency`` gives ``-0.05`` (net ``net_small_effect_pct``).
    """
    if not jewel_loadout:
        return {}
    g = geom if geom is not None else je.get_default_geometry()
    alloc_set = {str(n) for n in alloc_nodes}
    ratios: dict[str, float] = {}
    for jw in jewel_loadout:
        if not isinstance(jw, je.TimeLostJewel):
            continue
        net_pct = float(jw.net_small_effect_pct)
        if abs(net_pct) <= 1e-12:
            continue
        delta_ratio = net_pct / 100.0
        for nid in g.nodes_in_circle(jw.socket_nid, jw.radius_tier):
            if nid not in alloc_set:
                continue
            node = g.nodes.get(nid)
            if node is None:
                continue
            if node.get("isNotable") or node.get("isKeystone") or node.get("isJewelSocket") or node.get("isMastery"):
                continue
            ratios[nid] = ratios.get(nid, 0.0) + delta_ratio
    return ratios


def compute_time_lost_travel_attr_deltas(
    alloc_nodes: Iterable[str | int],
    travel_map: Mapping[str, str],
    jewel_loadout: Sequence[je.Jewel] | None,
    geom: je.PassiveTreeGeometry | None = None,
) -> tuple[int, int, int]:
    """Compute exact ``(delta_str, delta_dex, delta_int)`` from ``TimeLostJewel`` small-passive scaling on travel nodes."""
    ratios = compute_time_lost_travel_ratios(alloc_nodes, jewel_loadout, geom=geom)
    if not ratios:
        return (0, 0, 0)
    ds = dd = di = 0.0
    for nid, ratio in ratios.items():
        ch = travel_map.get(nid)
        if ch is None:
            continue
        ch_l = ch.lower()
        step_delta = 5.0 * max(-1.0, ratio)
        if ch_l == "str":
            ds += step_delta
        elif ch_l == "dex":
            dd += step_delta
        elif ch_l == "int":
            di += step_delta
    return (math.floor(ds + 1e-9), math.floor(dd + 1e-9), math.floor(di + 1e-9))


@dataclass(frozen=True)
class TravelPlanResult:
    """Result of ``plan_stage_travel_attributes`` across all ordered stages."""

    travel_by_stage: dict[str, dict[str, AttrName]]
    attrs_by_stage: dict[str, tuple[int, int, int]]
    respec_reports: dict[str, m.RespecReport]
    errors: list[str] = field(default_factory=list)


def _stage_respec_limit(
    prev_stage: str,
    next_stage: str,
    respec_limits: Mapping[str, int | None] | None,
) -> int | None:
    trans = m.stage_transition_name(prev_stage, next_stage)
    norm_trans = " ".join(trans.replace("->", "→").replace("=>", "→").split())
    norm_trans = norm_trans.replace(" →", "→").replace("→ ", "→").replace("→", " → ").lower()
    if respec_limits is not None:
        for k, lim in respec_limits.items():
            kn = " ".join(str(k).replace("->", "→").replace("=>", "→").split())
            kn = kn.replace(" →", "→").replace("→ ", "→").replace("→", " → ").lower()
            if kn == norm_trans:
                return lim
    for k, lim in m.STAGE_RESPEC_LIMITS.items():
        if k.lower() == norm_trans:
            return lim
    return 0


def _eval_stage_pool(
    base: tuple[float, float, float],
    fixed: tuple[float, float, float],
    mults: tuple[float, float, float],
    travel_nodes: Sequence[str],
    tmap: Mapping[str, str],
    tl_ratios: Mapping[str, float],
) -> tuple[int, int, int]:
    rs, rd, ri = base[0] + fixed[0], base[1] + fixed[1], base[2] + fixed[2]
    for nid in travel_nodes:
        ch = tmap.get(nid)
        if ch is None:
            continue
        step = 5.0 * max(0.0, 1.0 + tl_ratios.get(nid, 0.0))
        if ch == "str":
            rs += step
        elif ch == "dex":
            rd += step
        elif ch == "int":
            ri += step
    return (
        math.floor(rs * mults[0] + 1e-9),
        math.floor(rd * mults[1] + 1e-9),
        math.floor(ri * mults[2] + 1e-9),
    )


def plan_stage_travel_attributes(
    stage_nodes: Mapping[str, Sequence[str | int]],
    stage_reqs: Mapping[str, tuple[int, int, int]],
    *,
    travel_node_ids: Iterable[str | int] | None = None,
    base_attrs: tuple[int, int, int] | Mapping[str, tuple[int, int, int]] = (0, 0, 0),
    stage_fixed_attrs: Mapping[str, tuple[int, int, int]] | None = None,
    stage_attr_mults: Mapping[str, tuple[float, float, float]] | None = None,
    stage_jewels: Mapping[str, Sequence[je.Jewel]] | None = None,
    stage_disconnected_nodes: Mapping[str, Iterable[str | int]] | None = None,
    stage_gear_specs: Mapping[str, Sequence[v.GearAttributeSpec]] | None = None,
    gear_grants_included_in_fixed: bool = False,
    stage_active_gems: Mapping[str, Sequence[v.ActiveGemRequirement]] | None = None,
    stage_support_gems: Mapping[str, Sequence[v.SupportGemRequirement]] | None = None,
    default_attr: AttrName = "int",
    respec_limits: Mapping[str, int | None] | None = None,
    tree_graph: TreeGraph | None = None,
    geom: je.PassiveTreeGeometry | None = None,
    bonus_asc_passives: int = 0,
    strict: bool = False,
) -> TravelPlanResult:
    """Optimize travel Str/Dex/Int assignments jointly across ordered stages while obeying PoE2 respec caps.

    Policy enforced automatically via ``core.mechanics.STAGE_RESPEC_LIMITS`` (unless overridden via ``respec_limits``):
      * ``Act 1 → Act 6``: 0 flips (earliest-deadline lookahead across future zero-respec stages).
      * ``Act 6 → Early`` & ``Early → Mid``: <= 10 total respec points (node removals + travel flips combined).
      * ``Mid → Late`` & ``Late → Chase``: unlimited flips (freely re-optimizes travel nodes).

    When ``stage_gear_specs`` / ``stage_active_gems`` / ``stage_support_gems`` are supplied, every stage is also
    verified for attribute fixpoint (zero self-equip loops) via ``core.validators.validate_attribute_requirements``.
    When ``tree_graph`` is supplied, full stage budgets, connectivity, and respec limits are checked via
    ``core.validators.validate_stage_progression``.
    """
    stage_names = list(stage_nodes.keys())
    if not stage_names:
        return TravelPlanResult({}, {}, {}, [])

    g = geom if geom is not None else (je.get_default_geometry() if (travel_node_ids is None or stage_jewels) else None)
    if travel_node_ids is not None:
        travel_pool = {str(n) for n in travel_node_ids}
    else:
        assert g is not None
        travel_pool = {nid for nid, node in g.nodes.items() if node.get("isGenericAttribute")}

    fixed_map = stage_fixed_attrs or {}
    mult_map = stage_attr_mults or {}
    jewel_map = stage_jewels or {}
    disc_map = stage_disconnected_nodes or {}

    # Precompute per-stage normalized nodes, travel nodes, Time-Lost ratios, base/fixed/mults
    stage_reg: dict[str, list[str]] = {}
    stage_tr: dict[str, list[str]] = {}
    stage_tl: dict[str, dict[str, float]] = {}
    stage_base: dict[str, tuple[float, float, float]] = {}
    stage_fix: dict[str, tuple[float, float, float]] = {}
    stage_mul: dict[str, tuple[float, float, float]] = {}

    for s in stage_names:
        reg = _sort_nids(stage_nodes[s])
        disc = _sort_nids(disc_map.get(s, ()))
        all_s = _sort_nids(set(reg) | set(disc))
        stage_reg[s] = reg
        stage_tr[s] = [n for n in all_s if n in travel_pool]
        jws = jewel_map.get(s)
        stage_tl[s] = compute_time_lost_travel_ratios(all_s, jws, geom=g) if jws else {}
        if isinstance(base_attrs, Mapping):
            b = base_attrs.get(s, (0, 0, 0))
        else:
            b = base_attrs
        stage_base[s] = (float(b[0]), float(b[1]), float(b[2]))
        fx = fixed_map.get(s, (0, 0, 0))
        gear_s_pre = stage_gear_specs.get(s, ()) if stage_gear_specs else ()
        if gear_s_pre and not gear_grants_included_in_fixed:
            g_add_s = sum(it.grant_str for it in gear_s_pre)
            g_add_d = sum(it.grant_dex for it in gear_s_pre)
            g_add_i = sum(it.grant_int for it in gear_s_pre)
            stage_fix[s] = (float(fx[0] + g_add_s), float(fx[1] + g_add_d), float(fx[2] + g_add_i))
        else:
            stage_fix[s] = (float(fx[0]), float(fx[1]), float(fx[2]))
        ml = mult_map.get(s, (1.0, 1.0, 1.0))
        stage_mul[s] = (max(0.1, float(ml[0])), max(0.1, float(ml[1])), max(0.1, float(ml[2])))

    travel_by_stage: dict[str, dict[str, AttrName]] = {}
    attrs_by_stage: dict[str, tuple[int, int, int]] = {}
    respec_reports: dict[str, m.RespecReport] = {}
    errors: list[str] = []

    def _future_lookahead_choice(
        idx_cur: int,
        cur_tnid: str,
        cur_tmap: Mapping[str, AttrName],
    ) -> AttrName:
        """Earliest-deadline / minimum-slack selector across future constrained stages."""
        # Look ahead through all future stages until an unlimited-respec transition (e.g. Mid -> Late)
        horizon: list[int] = []
        for j in range(idx_cur + 1, len(stage_names)):
            lim = _stage_respec_limit(stage_names[j - 1], stage_names[j], respec_limits)
            if lim is None:
                break
            horizon.append(j)

        if not horizon:
            return default_attr

        critical: list[tuple[int, int, int, int, int]] = []
        earliest_need: tuple[int, int, int, int] | None = None

        for j in horizon:
            sj = stage_names[j]
            tr_j = stage_tr[sj]
            if cur_tnid not in tr_j:
                continue
            tl_j = stage_tl[sj]
            req_s, req_d, req_i = stage_reqs.get(sj, (0, 0, 0))
            cs, cd, ci = _eval_stage_pool(stage_base[sj], stage_fix[sj], stage_mul[sj], tr_j, cur_tmap, tl_j)
            sh_s = max(0, req_s - cs)
            sh_d = max(0, req_d - cd)
            sh_i = max(0, req_i - ci)
            if sh_s + sh_d + sh_i <= 0:
                continue
            rem_after = [n for n in tr_j if n not in cur_tmap and n != cur_tnid]
            step_base = min((5.0 * max(0.0, 1.0 + tl_j.get(n, 0.0)) for n in rem_after), default=5.0)
            if step_base <= 1e-9:
                step_base = 5.0
            ns = math.ceil(sh_s / (step_base * stage_mul[sj][0])) if sh_s > 0 else 0
            nd = math.ceil(sh_d / (step_base * stage_mul[sj][1])) if sh_d > 0 else 0
            ni = math.ceil(sh_i / (step_base * stage_mul[sj][2])) if sh_i > 0 else 0
            if ns + nd + ni <= 0:
                continue
            if earliest_need is None:
                earliest_need = (j, ns, nd, ni)
            slack = len(rem_after) - (ns + nd + ni)
            if slack < 0:
                critical.append((slack, j, ns, nd, ni))

        if critical:
            critical.sort(key=lambda x: (x[0], x[1]))
            _, _, ns, nd, ni = critical[0]
            for attr, need in (("str", ns), ("dex", nd), ("int", ni)):
                if need > 0:
                    return attr
        if earliest_need is not None:
            _, ns, nd, ni = earliest_need
            # Prefer non-default attributes first when needed so surplus naturally flows to default_attr
            order: list[tuple[AttrName, int]] = [("str", ns), ("dex", nd), ("int", ni)]
            order.sort(key=lambda kv: (kv[0] == default_attr, -kv[1]))
            for attr, need in order:
                if need > 0:
                    return attr
        return default_attr

    for idx_s, s in enumerate(stage_names):
        tr_s = stage_tr[s]
        tl_s = stage_tl[s]
        req_s, req_d, req_i = stage_reqs.get(s, (0, 0, 0))
        req_tuple = (req_s, req_d, req_i)

        if idx_s == 0:
            limit: int | None = None
            prev_tmap: dict[str, AttrName] = {}
            removed_nodes_count = 0
        else:
            prev_s = stage_names[idx_s - 1]
            limit = _stage_respec_limit(prev_s, s, respec_limits)
            prev_tmap = travel_by_stage[prev_s]
            removed_nodes_count = len(set(stage_reg[prev_s]) - set(stage_reg[s]))

        cur_tmap: dict[str, AttrName] = {}
        new_tr: list[str] = []

        if limit is None and idx_s > 0:
            # Unlimited respec transition (e.g., Mid -> Late, Late -> Chase): optimize all travel nodes freely.
            # Sort descending by effective Time-Lost step so highest-value nodes fill shortfalls first.
            ordered_tr = sorted(
                tr_s,
                key=lambda n: (-round(5.0 * max(0.0, 1.0 + tl_s.get(n, 0.0)), 6), int(n) if n.isdigit() else 0),
            )
            for nid in ordered_tr:
                cs, cd, ci = _eval_stage_pool(stage_base[s], stage_fix[s], stage_mul[s], tr_s, cur_tmap, tl_s)
                shortfalls = {"str": req_s - cs, "dex": req_d - cd, "int": req_i - ci}
                worst_attr = max(_ATTR_ORDER, key=lambda a: (shortfalls[a], a != default_attr))
                if shortfalls[worst_attr] > 0:
                    cur_tmap[nid] = worst_attr
                else:
                    cur_tmap[nid] = _future_lookahead_choice(idx_s, nid, cur_tmap)
        else:
            # Constrained respec transition (0 for Act 1->6, <=10 for Act 6->Early / Early->Mid)
            for nid in tr_s:
                if nid in prev_tmap:
                    cur_tmap[nid] = prev_tmap[nid]
                else:
                    new_tr.append(nid)

            # 1. Assign newly allocated travel nodes first (zero respec cost!)
            for nid in new_tr:
                cs, cd, ci = _eval_stage_pool(stage_base[s], stage_fix[s], stage_mul[s], tr_s, cur_tmap, tl_s)
                shortfalls = {"str": req_s - cs, "dex": req_d - cd, "int": req_i - ci}
                # Pick largest shortfall first
                worst_attr = max(_ATTR_ORDER, key=lambda a: (shortfalls[a], a != default_attr))
                if shortfalls[worst_attr] > 0:
                    cur_tmap[nid] = worst_attr
                else:
                    cur_tmap[nid] = _future_lookahead_choice(idx_s, nid, cur_tmap)

            # 2. If shortfalls remain and flips are permitted, flip retained travel nodes from surplus attributes
            max_flips = 0 if limit is None else max(0, limit - removed_nodes_count)
            flips_used = 0
            while flips_used < max_flips:
                cs, cd, ci = _eval_stage_pool(stage_base[s], stage_fix[s], stage_mul[s], tr_s, cur_tmap, tl_s)
                cur_vals = {"str": cs, "dex": cd, "int": ci}
                reqs_d = {"str": req_s, "dex": req_d, "int": req_i}
                shortfalls = {a: reqs_d[a] - cur_vals[a] for a in _ATTR_ORDER}
                need_attr = max(_ATTR_ORDER, key=lambda a: shortfalls[a])
                if shortfalls[need_attr] <= 0:
                    break

                # Candidate retained travel nodes whose current attribute has enough surplus to spare a flip
                best_nid: str | None = None
                best_key: tuple[float, float, int] | None = None
                for nid in tr_s:
                    if nid not in prev_tmap:
                        continue
                    old_a = cur_tmap[nid]
                    if old_a == need_attr or old_a != prev_tmap[nid]:
                        continue
                    step = 5.0 * max(0.0, 1.0 + tl_s.get(nid, 0.0))
                    # Check if removing this node from old_a keeps old_a >= reqs_d[old_a]
                    test_map = dict(cur_tmap)
                    test_map[nid] = need_attr
                    ts2, td2, ti2 = _eval_stage_pool(stage_base[s], stage_fix[s], stage_mul[s], tr_s, test_map, tl_s)
                    after = {"str": ts2, "dex": td2, "int": ti2}
                    if after[old_a] < reqs_d[old_a]:
                        continue
                    surplus_after = float(after[old_a] - reqs_d[old_a])
                    key = (round(step, 6), surplus_after, -(int(nid) if nid.isdigit() else 0))
                    if best_key is None or key > best_key:
                        best_key = key
                        best_nid = nid
                if best_nid is None:
                    break
                cur_tmap[best_nid] = need_attr
                flips_used += 1

        # Record final stage travel map & computed attributes
        travel_by_stage[s] = {nid: cur_tmap[nid] for nid in tr_s}
        final_attrs = _eval_stage_pool(stage_base[s], stage_fix[s], stage_mul[s], tr_s, travel_by_stage[s], tl_s)
        attrs_by_stage[s] = final_attrs

        # Check stage requirement satisfaction
        for idx_a, aname in enumerate(("Str", "Dex", "Int")):
            if final_attrs[idx_a] < req_tuple[idx_a]:
                errors.append(
                    f"{s}: travel plan shortfall on {aname} ({final_attrs[idx_a]} < required {req_tuple[idx_a]})"
                )

        # Measure and verify respec against previous stage
        if idx_s > 0:
            prev_s = stage_names[idx_s - 1]
            trans = m.stage_transition_name(prev_s, s)
            rep = m.measure_stage_respec(
                stage_reg[prev_s],
                stage_reg[s],
                travel_by_stage[prev_s],
                travel_by_stage[s],
            )
            respec_reports[trans] = rep
            lim = _stage_respec_limit(prev_s, s, respec_limits)
            if lim is not None and rep.respec_points > lim:
                errors.append(
                    f"{trans}: {rep.respec_points} respec points ({rep.removed_count} removed nodes + "
                    f"{rep.travel_flip_count} travel flips) exceeds limit {lim}"
                )

        # Optional per-stage attribute fixpoint validation (zero self-equip loops + gems + supports)
        if stage_gear_specs is not None or stage_active_gems is not None or stage_support_gems is not None:
            gear_s = list(stage_gear_specs.get(s, ())) if stage_gear_specs else []
            gems_s = list(stage_active_gems.get(s, ())) if stage_active_gems else []
            sups_s = list(stage_support_gems.get(s, ())) if stage_support_gems else []
            # Base attributes before gear grants: subtract gear grants from final_attrs if gear was included in fixed_attrs
            gear_grant_s = sum(it.grant_str for it in gear_s)
            gear_grant_d = sum(it.grant_dex for it in gear_s)
            gear_grant_i = sum(it.grant_int for it in gear_s)
            # Compute raw tree+base+travel without gear grants so validate_attribute_requirements checks true equip order
            raw_no_gear_s = stage_base[s][0] + stage_fix[s][0] - gear_grant_s
            raw_no_gear_d = stage_base[s][1] + stage_fix[s][1] - gear_grant_d
            raw_no_gear_i = stage_base[s][2] + stage_fix[s][2] - gear_grant_i
            for nid in tr_s:
                step = 5.0 * max(0.0, 1.0 + tl_s.get(nid, 0.0))
                ch = travel_by_stage[s][nid]
                if ch == "str":
                    raw_no_gear_s += step
                elif ch == "dex":
                    raw_no_gear_d += step
                else:
                    raw_no_gear_i += step
            base_triple = v.AttributeTriple(
                strength=math.floor(raw_no_gear_s),
                dexterity=math.floor(raw_no_gear_d),
                intelligence=math.floor(raw_no_gear_i),
            )
            inc_s = (stage_mul[s][0] - 1.0) * 100.0
            inc_d = (stage_mul[s][1] - 1.0) * 100.0
            inc_i = (stage_mul[s][2] - 1.0) * 100.0
            attr_errs = v.validate_attribute_requirements(
                base_triple,
                gear=gear_s,
                active_gems=gems_s,
                support_gems=sups_s,
                weapon_sets=(1,),
                inc_str_pct=inc_s,
                inc_dex_pct=inc_d,
                inc_int_pct=inc_i,
            )
            for ae in attr_errs:
                errors.append(f"{s}: {ae}")

    # Optional full tree progression validation via core.validators.validate_stage_progression
    if tree_graph is not None:
        snaps = [
            v.StageTreeSnapshot(
                stage=s,
                allocated_nodes=frozenset(stage_reg[s]) | frozenset(str(x) for x in disc_map.get(s, ())),
                travel_attrs=travel_by_stage[s],
                disconnected_nodes=frozenset(str(x) for x in disc_map.get(s, ())),
            )
            for s in stage_names
        ]
        prog_errs = v.validate_stage_progression(
            snaps,
            tree_graph=tree_graph,
            bonus_asc_passives=bonus_asc_passives,
            respec_cap_overrides=respec_limits,
        )
        for pe in prog_errs:
            if pe not in errors:
                errors.append(pe)

    if strict and errors:
        # Raise StageRespecError if any respec cap was violated, otherwise ValueError
        if any("exceeds limit" in e or "exceeds build override cap" in e for e in errors):
            raise m.StageRespecError("; ".join(errors))
        raise ValueError("; ".join(errors))

    return TravelPlanResult(
        travel_by_stage=travel_by_stage,
        attrs_by_stage=attrs_by_stage,
        respec_reports=respec_reports,
        errors=errors,
    )


# ===========================================================================
# 4. Weapon-set (WS1 / WS2) leaf selection & connectivity validator
# ===========================================================================


def pick_ws_leaves(
    alloc_nodes: Iterable[str | int],
    count: int,
    start_nid: str | int | Iterable[str | int],
    adj: Mapping[str, Iterable[str]],
    *,
    protected: Iterable[str | int] = (),
    preferred: Iterable[str | int] = (),
    score_fn: Callable[[str], float] | None = None,
) -> list[str]:
    """Peel ``count`` leaf nodes off ``alloc_nodes`` while keeping the remaining shared tree 100% connected.

    Preferred leaves are peeled first; ties are broken by ``score_fn`` (higher = peel earlier for the target
    weapon set) and deterministic descending node ID.
    """
    if count < 0:
        raise ValueError(f"count must be >= 0, got {count}")
    if count == 0:
        return []
    roots = _norm_roots(start_nid)
    prot = {str(p) for p in protected} | roots
    pref = {str(p) for p in preferred}
    sh = {str(n) for n in alloc_nodes} | roots
    picked: list[str] = []

    for _ in range(count):
        leaves = [
            u for u in _sort_nids(sh - roots) if u not in prot and sum(1 for nb in _neighbors(adj, u) if nb in sh) == 1
        ]
        if not leaves:
            raise ValueError(f"Only {len(picked)}/{count} peelable leaf nodes available without breaking connectivity")
        pick = max(
            leaves,
            key=lambda u: (
                1 if u in pref else 0,
                round(float(score_fn(u)), 9) if score_fn is not None else 0.0,
                int(u) if u.isdigit() else 0,
            ),
        )
        sh.remove(pick)
        picked.append(pick)

    if not verify_connected(sh - roots, roots, adj):
        raise RuntimeError("Shared tree became disconnected after peeling weapon-set leaves")
    return _sort_nids(picked)


def validate_weapon_set_split(
    shared_nodes: Iterable[str | int],
    ws1_nodes: Iterable[str | int],
    ws2_nodes: Iterable[str | int],
    start_nid: str | int | Iterable[str | int],
    adj: Mapping[str, Iterable[str]],
    *,
    max_ws_points: int | None = None,
    disconnected_allowed: Iterable[str | int] = (),
) -> list[str]:
    """Validate disjointness, point caps, and 100% connectivity of ``shared``, ``shared | ws1``, and ``shared | ws2``."""
    roots = _norm_roots(start_nid)
    sh = {str(n) for n in shared_nodes} - roots
    w1 = {str(n) for n in ws1_nodes} - roots
    w2 = {str(n) for n in ws2_nodes} - roots
    disc = {str(n) for n in disconnected_allowed}
    errors: list[str] = []

    overlap_12 = _sort_nids(w1 & w2)
    if overlap_12:
        errors.append(f"Weapon Set 1 and Weapon Set 2 overlap on node(s): {overlap_12}")
    overlap_s1 = _sort_nids(sh & w1)
    if overlap_s1:
        errors.append(f"Shared nodes and Weapon Set 1 overlap on node(s): {overlap_s1}")
    overlap_s2 = _sort_nids(sh & w2)
    if overlap_s2:
        errors.append(f"Shared nodes and Weapon Set 2 overlap on node(s): {overlap_s2}")

    if max_ws_points is not None:
        if len(w1) > max_ws_points:
            errors.append(f"Weapon Set 1 uses {len(w1)} points, exceeding max {max_ws_points}")
        if len(w2) > max_ws_points:
            errors.append(f"Weapon Set 2 uses {len(w2)} points, exceeding max {max_ws_points}")

    if not verify_connected(sh, roots, adj, disconnected_allowed=disc):
        errors.append("Shared passive backbone is disconnected from start node")
    if not verify_connected(sh | w1, roots, adj, disconnected_allowed=disc):
        errors.append("Weapon Set 1 passive tree (shared + WS1) is disconnected from start node")
    if not verify_connected(sh | w2, roots, adj, disconnected_allowed=disc):
        errors.append("Weapon Set 2 passive tree (shared + WS2) is disconnected from start node")

    return errors
