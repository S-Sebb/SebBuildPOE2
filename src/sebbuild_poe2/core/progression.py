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

import math
from collections import deque
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import mechanics as m
from sebbuild_poe2.core import validators as v
from sebbuild_poe2.core.tree_graph import TreeGraph

AttrName = Literal["str", "dex", "int"]
_ATTR_ORDER: tuple[AttrName, ...] = ("str", "dex", "int")


def _nid_key(x: str) -> tuple[int, int, str]:
    return (0, int(x), "") if x.isdigit() else (1, 0, x)


def _sort_nids(nids: Iterable[str | int]) -> list[str]:
    return sorted({str(n) for n in nids}, key=_nid_key)


class SortedAdj(dict[str, tuple[str, ...]]):
    """Pre-sorted adjacency mapping whose values are canonical ``tuple[str, ...]`` sorted by ``_nid_key``."""


def _norm_roots(start_nid: str | int | Iterable[str | int]) -> set[str]:
    if isinstance(start_nid, (str, int)):
        return {str(start_nid)}
    roots = {str(r) for r in start_nid}
    if not roots:
        raise ValueError("start_nid must contain at least one root node ID")
    return roots


def _neighbors(adj: Mapping[str, Iterable[str]], u: str) -> Sequence[str]:
    if isinstance(adj, SortedAdj):
        return adj.get(u, ())
    raw = adj.get(u, ())
    return sorted((str(x) for x in raw), key=_nid_key)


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
    dq: deque[str] = deque(roots)
    get_nb = adj.get
    while dq:
        u = dq.popleft()
        for nb in get_nb(u, ()):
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


def exclusive_branch(
    nodes: Iterable[str | int],
    root: str | int,
    start_nid: str | int | Iterable[str | int],
    adj: Mapping[str, Iterable[str]],
    *,
    protected: Iterable[str | int] = (),
) -> set[str]:
    """Return the exclusive branch removed when pruning ``root`` from ``nodes``.

    1. Finds ``root`` plus any nodes disconnected from ``start_nid`` when ``root`` is removed.
    2. If any ``protected`` node would be disconnected, returns ``set()`` (refuses to prune).
    3. Walks back ONLY along attachment neighbors of the removed subgraph, peeling dangling
       degree-<=1 non-protected stem nodes that exclusively fed ``root`` (never touches
       unrelated leaves elsewhere in the tree).
    """
    starts = _norm_roots(start_nid)
    target = str(root)
    prot = {str(p) for p in protected} | starts
    cur = {str(n) for n in nodes} | starts
    if target not in cur or target in prot:
        return set()

    rem = cur - {target}
    kept = connected_component(rem, starts, adj)
    cut = cur - kept

    # Never remove a branch that disconnects any protected descendant
    if cut & prot:
        return set()

    # Walk strictly backward from the attachment points of `cut` into `kept` (order-independent peeling)
    get_nb = adj.get
    frontier: set[str] = {nb for u in cut for nb in get_nb(u, ()) if nb in kept and nb not in prot}
    while frontier:
        next_frontier: set[str] = set()
        for u in frontier:
            if u not in kept or u in prot:
                continue
            nbs_in_kept = [nb for nb in get_nb(u, ()) if nb in kept]
            if len(nbs_in_kept) <= 1:
                kept.remove(u)
                cut.add(u)
                for nb in nbs_in_kept:
                    if nb in kept and nb not in prot:
                        next_frontier.add(nb)
        frontier = next_frontier

    # Invariant: every originally allocated protected node remains in `kept`
    assert (prot & cur).issubset(kept), "exclusive_branch violated protected node invariant"
    return cut


# ===========================================================================
# 2. Strictly nested campaign progression (0-respec Act 1 -> Act 6)
# ===========================================================================


# ===========================================================================
# 3. Time-Lost travel attribute deltas & joint travel-attribute planner
# ===========================================================================


def _validate_stage_jewel_sockets(
    alloc_set: set[str],
    jewel_loadout: Sequence[je.Jewel],
    geom: je.PassiveTreeGeometry,
) -> list[str]:
    """Validate that every jewel occupies a distinct, allocated, regular PoE2 1.0 jewel socket."""
    errors: list[str] = []
    seen_sockets: set[str] = set()
    for idx, jw in enumerate(jewel_loadout):
        sid = str(jw.socket_nid)
        if sid not in geom.regular_jewel_sockets:
            errors.append(f"Jewel #{idx} ({jw.family}): socket {sid!r} is not a regular PoE2 1.0 jewel socket")
            continue
        if sid not in alloc_set:
            errors.append(f"Jewel #{idx} ({jw.family}): socket {sid!r} is not allocated in stage passive tree")
            continue
        if sid in seen_sockets:
            errors.append(f"Jewel #{idx} ({jw.family}): duplicate occupancy of jewel socket {sid!r}")
            continue
        seen_sockets.add(sid)
    return errors


def compute_time_lost_travel_ratios(
    alloc_nodes: Iterable[str | int],
    jewel_loadout: Sequence[je.Jewel] | None,
    geom: je.PassiveTreeGeometry | None = None,
    *,
    strict_sockets: bool = True,
) -> dict[str, float]:
    """Return additive fractional effect modifier per allocated small node from ``TimeLostJewel`` loadouts.

    Validates socket eligibility (must be a regular PoE2 1.0 jewel socket), allocation (must be present in
    ``alloc_nodes``), and distinctness (no duplicate sockets). When ``strict_sockets=True`` (default), raises
    ``ValueError`` on invalid sockets; when ``False``, skips invalid jewels without applying their deltas.
    """
    if not jewel_loadout:
        return {}
    g = geom if geom is not None else je.get_default_geometry()
    alloc_set = {str(n) for n in alloc_nodes}
    sock_errors = _validate_stage_jewel_sockets(alloc_set, jewel_loadout, g)
    if sock_errors and strict_sockets:
        raise ValueError("; ".join(sock_errors))

    seen_sockets: set[str] = set()
    ratios: dict[str, float] = {}
    for jw in jewel_loadout:
        sid = str(jw.socket_nid)
        if sid not in g.regular_jewel_sockets or sid not in alloc_set or sid in seen_sockets:
            continue
        seen_sockets.add(sid)
        if not isinstance(jw, je.TimeLostJewel):
            continue
        net_pct = float(jw.net_small_effect_pct)
        if abs(net_pct) <= 1e-12:
            continue
        delta_ratio = net_pct / 100.0
        for nid in g.nodes_in_circle(
            sid,
            jw.radius_tier,
            include_small=True,
            include_attribute=False,
            include_notable=False,
        ):
            if nid not in alloc_set or not g.is_small_passive(nid):
                continue
            ratios[nid] = ratios.get(nid, 0.0) + delta_ratio
    return ratios


@dataclass(frozen=True)
class TravelPlanResult:
    """Result of ``plan_stage_travel_attributes`` across all ordered stages."""

    travel_by_stage: dict[str, dict[str, AttrName]]
    attrs_by_stage: dict[str, tuple[int, int, int]]
    respec_reports: dict[str, m.RespecReport]
    errors: list[str] = field(default_factory=list)


def _resolve_stage_respec_limit(
    prev_stage: str,
    next_stage: str,
    respec_limits: Mapping[str, int | None] | None,
) -> tuple[int | None, bool]:
    """Return ``(effective_limit, is_known_transition)`` respecting global ``STAGE_RESPEC_LIMITS``.

    An override in ``respec_limits`` may tighten a known global transition or specify a custom transition,
    but can NEVER loosen a known global cap from ``core.mechanics.STAGE_RESPEC_LIMITS``.
    """
    trans = m.stage_transition_name(prev_stage, next_stage)
    try:
        canon_global = m._canon_transition(trans)
        global_known = True
        global_lim: int | None = m.STAGE_RESPEC_LIMITS[canon_global]
    except KeyError:
        global_known = False
        global_lim = None

    override_known = False
    override_lim: int | None = None
    if respec_limits is not None:
        norm_trans = " ".join(trans.replace("->", "→").replace("=>", "→").split())
        norm_trans = norm_trans.replace(" →", "→").replace("→ ", "→").replace("→", " → ").lower()
        for k, lim in respec_limits.items():
            kn = " ".join(str(k).replace("->", "→").replace("=>", "→").split())
            kn = kn.replace(" →", "→").replace("→ ", "→").replace("→", " → ").lower()
            if kn == norm_trans:
                override_known = True
                override_lim = lim
                break

    if not global_known and not override_known:
        return (None, False)
    if global_known and not override_known:
        return (global_lim, True)
    if override_known and not global_known:
        return (override_lim, True)
    # Both known: take the stricter cap (never loosen global policy!)
    if global_lim is None:
        return (override_lim, True)
    if override_lim is None:
        return (global_lim, True)
    return (min(global_lim, override_lim), True)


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
    stage_asc_nodes: Mapping[str, Iterable[str | int]] | None = None,
    stage_ws1_nodes: Mapping[str, Iterable[str | int]] | None = None,
    stage_ws2_nodes: Mapping[str, Iterable[str | int]] | None = None,
    stage_ws3_nodes: Mapping[str, Iterable[str | int]] | None = None,
    stage_gear_specs: Mapping[str, Sequence[v.GearAttributeSpec]] | None = None,
    gear_grants_included_in_fixed: bool = False,
    stage_active_gems: Mapping[str, Sequence[v.ActiveGemRequirement]] | None = None,
    stage_support_gems: Mapping[str, Sequence[v.SupportGemRequirement]] | None = None,
    weapon_sets: Sequence[int] | None = None,
    default_attr: AttrName = "int",
    attr_safety_buffer: tuple[int, int, int] = (0, 0, 0),
    surplus_attr_weights: tuple[float, float, float] | None = None,
    respec_limits: Mapping[str, int | None] | None = None,
    tree_graph: TreeGraph | None = None,
    geom: je.PassiveTreeGeometry | None = None,
    bonus_asc_passives: int = 0,
    bonus_asc_passives_by_stage: Mapping[str, int] | None = None,
    strict: bool = False,
) -> TravelPlanResult:
    """Optimize travel Str/Dex/Int assignments jointly across ordered stages while obeying PoE2 respec caps.

    Policy enforced automatically via ``core.mechanics.STAGE_RESPEC_LIMITS`` + ``core.validators.validate_stage_progression``:
      * Early = Lv75 (98 base) / Mid = Lv85 (108) / Late = Lv95 (118) / Chase = Lv98 (121), 0 Expedition Boons.
      * ``Act 1 → Act 6``: 0 respec (removals + travel flips; includes disconnected nodes).
      * ``Act 6 → Early`` & ``Early → Mid``: <= 10 total respec points (removals + travel flips combined).
      * ``Mid → Late`` & ``Late → Chase``: unlimited respec.

    Always runs ``core.validators.validate_stage_progression`` (even when ``tree_graph=None``), validates
    ``Time-Lost`` jewel socket allocation & distinctness, and checks attribute fixpoint independently across
    all active weapon sets (default ``(1, 2)``) when gear or gems are supplied.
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
    # Materialize optional iterables once up front so one-shot generators are not exhausted across passes.
    asc_map: dict[str, frozenset[str]] = (
        {st: frozenset(str(x) for x in vals) for st, vals in stage_asc_nodes.items()}
        if stage_asc_nodes is not None
        else {}
    )
    ws1_map: dict[str, frozenset[str]] = (
        {st: frozenset(str(x) for x in vals) for st, vals in stage_ws1_nodes.items()}
        if stage_ws1_nodes is not None
        else {}
    )
    ws2_map: dict[str, frozenset[str]] = (
        {st: frozenset(str(x) for x in vals) for st, vals in stage_ws2_nodes.items()}
        if stage_ws2_nodes is not None
        else {}
    )
    ws3_map: dict[str, frozenset[str]] = (
        {st: frozenset(str(x) for x in vals) for st, vals in stage_ws3_nodes.items()}
        if stage_ws3_nodes is not None
        else {}
    )

    stage_reg: dict[str, list[str]] = {}
    stage_all: dict[str, list[str]] = {}
    stage_tr: dict[str, list[str]] = {}
    stage_tr_sets: dict[str, set[str]] = {}
    stage_tl: dict[str, dict[str, float]] = {}
    stage_base: dict[str, tuple[float, float, float]] = {}
    stage_fix_raw: dict[str, tuple[float, float, float]] = {}
    stage_fix_plan: dict[str, tuple[float, float, float]] = {}
    stage_mul: dict[str, tuple[float, float, float]] = {}
    stage_active_ws: dict[str, tuple[int, ...]] = {}
    transition_limits: list[tuple[int | None, bool]] = [(None, True)]
    for i_t in range(1, len(stage_names)):
        transition_limits.append(_resolve_stage_respec_limit(stage_names[i_t - 1], stage_names[i_t], respec_limits))

    travel_by_stage: dict[str, dict[str, AttrName]] = {}
    attrs_by_stage: dict[str, tuple[int, int, int]] = {}
    respec_reports: dict[str, m.RespecReport] = {}
    errors: list[str] = []

    for s in stage_names:
        reg = _sort_nids(stage_nodes[s])
        disc = _sort_nids(disc_map.get(s, ()))
        all_s = _sort_nids(set(reg) | set(disc))
        stage_reg[s] = reg
        stage_all[s] = all_s
        tr_list = [n for n in all_s if n in travel_pool]
        stage_tr[s] = tr_list
        stage_tr_sets[s] = set(tr_list)

        jws = jewel_map.get(s)
        if jws:
            assert g is not None
            sock_errs = _validate_stage_jewel_sockets(set(all_s), jws, g)
            for se_msg in sock_errs:
                errors.append(f"{s}: {se_msg}")
            stage_tl[s] = compute_time_lost_travel_ratios(all_s, jws, geom=g, strict_sockets=False)
        else:
            stage_tl[s] = {}

        if isinstance(base_attrs, Mapping):
            b = base_attrs.get(s, (0, 0, 0))
        else:
            b = base_attrs
        stage_base[s] = (float(b[0]), float(b[1]), float(b[2]))

        gear_s_pre = list(stage_gear_specs.get(s, ())) if stage_gear_specs else []
        gems_s_pre = list(stage_active_gems.get(s, ())) if stage_active_gems else []
        sups_s_pre = list(stage_support_gems.get(s, ())) if stage_support_gems else []
        if weapon_sets is not None:
            active_ws = tuple(int(w) for w in weapon_sets)
        else:
            ws_seen: set[int] = {1, 2}
            for it in gear_s_pre:
                ws_seen.update(it.weapon_sets)
            for gspec in gems_s_pre:
                ws_seen.update(gspec.weapon_sets)
            for sspec in sups_s_pre:
                ws_seen.update(sspec.weapon_sets)
            if ws3_map.get(s):
                ws_seen.add(3)
            active_ws = tuple(sorted(ws_seen))
        stage_active_ws[s] = active_ws

        fx = fixed_map.get(s, (0, 0, 0))
        if gear_s_pre and gear_grants_included_in_fixed:
            # Subtract per-WS maximum gear grants only when they were summed into fixed; here take tightest WS
            # without double-subtracting distinct weapons on WS1 and WS2.
            max_ws_g_s = max(sum(it.grant_str for it in gear_s_pre if ws in it.weapon_sets) for ws in active_ws)
            max_ws_g_d = max(sum(it.grant_dex for it in gear_s_pre if ws in it.weapon_sets) for ws in active_ws)
            max_ws_g_i = max(sum(it.grant_int for it in gear_s_pre if ws in it.weapon_sets) for ws in active_ws)
            non_gear_fx = (float(fx[0] - max_ws_g_s), float(fx[1] - max_ws_g_d), float(fx[2] - max_ws_g_i))
        else:
            non_gear_fx = (float(fx[0]), float(fx[1]), float(fx[2]))
        stage_fix_raw[s] = non_gear_fx
        if gear_s_pre:
            # Use the tightest (minimum) weapon-set gear grant when planning travel nodes so EVERY weapon set passes
            min_gs = min(sum(it.grant_str for it in gear_s_pre if ws in it.weapon_sets) for ws in active_ws)
            min_gd = min(sum(it.grant_dex for it in gear_s_pre if ws in it.weapon_sets) for ws in active_ws)
            min_gi = min(sum(it.grant_int for it in gear_s_pre if ws in it.weapon_sets) for ws in active_ws)
            stage_fix_plan[s] = (non_gear_fx[0] + min_gs, non_gear_fx[1] + min_gd, non_gear_fx[2] + min_gi)
        else:
            stage_fix_plan[s] = non_gear_fx

        ml = mult_map.get(s, (1.0, 1.0, 1.0))
        stage_mul[s] = (max(0.1, float(ml[0])), max(0.1, float(ml[1])), max(0.1, float(ml[2])))

    def _raw_to_pool(
        rs: float,
        rd: float,
        ri: float,
        mults: tuple[float, float, float],
        s_name: str,
        cur_tmap: Mapping[str, AttrName],
    ) -> tuple[int, int, int]:
        vs = rs * mults[0]
        vd = rd * mults[1]
        vi = ri * mults[2]
        if abs(vs - round(vs)) < 1e-7 or abs(vd - round(vd)) < 1e-7 or abs(vi - round(vi)) < 1e-7:
            return _eval_stage_pool(
                stage_base[s_name],
                stage_fix_plan[s_name],
                mults,
                stage_tr[s_name],
                cur_tmap,
                stage_tl[s_name],
            )
        return (math.floor(vs + 1e-9), math.floor(vd + 1e-9), math.floor(vi + 1e-9))

    def _surplus_attr_choice(
        stage_name: str,
        cur_tmap: Mapping[str, AttrName],
        cur_raw: tuple[float, float, float] | None = None,
    ) -> AttrName:
        """Choose the best attribute for a surplus travel node once hard requirements are met.

        1. First fills any configured `attr_safety_buffer` `(buf_str, buf_dex, buf_int)` above
           the stage's hard requirements so in-game leveling doesn't starve Str/Dex/Int.
        2. Then picks the attribute with the highest real-simulator weight (`surplus_attr_weights`),
           falling back to `default_attr` only when no simulator weights are provided.
        """
        buf_s, buf_d, buf_i = attr_safety_buffer
        if buf_s > 0 or buf_d > 0 or buf_i > 0:
            req_s_b, req_d_b, req_i_b = stage_reqs.get(stage_name, (0, 0, 0))
            if cur_raw is not None:
                cs_b, cd_b, ci_b = _raw_to_pool(
                    cur_raw[0], cur_raw[1], cur_raw[2], stage_mul[stage_name], stage_name, cur_tmap
                )
            else:
                cs_b, cd_b, ci_b = _eval_stage_pool(
                    stage_base[stage_name],
                    stage_fix_plan[stage_name],
                    stage_mul[stage_name],
                    stage_tr[stage_name],
                    cur_tmap,
                    stage_tl[stage_name],
                )
            gaps = {
                "str": (req_s_b + buf_s) - cs_b,
                "dex": (req_d_b + buf_d) - cd_b,
                "int": (req_i_b + buf_i) - ci_b,
            }
            best_buf_attr = max(_ATTR_ORDER, key=lambda a: (gaps[a], a == default_attr))
            if gaps[best_buf_attr] > 0:
                return best_buf_attr
        if surplus_attr_weights is not None:
            w_map = {
                "str": float(surplus_attr_weights[0]),
                "dex": float(surplus_attr_weights[1]),
                "int": float(surplus_attr_weights[2]),
            }
            return max(_ATTR_ORDER, key=lambda a: (w_map[a], a == default_attr))
        return default_attr

    def _future_lookahead_choice(
        idx_cur: int,
        cur_tnid: str,
        cur_tmap: Mapping[str, AttrName],
        cur_raw: tuple[float, float, float] | None = None,
    ) -> AttrName:
        """Earliest-deadline / minimum-slack selector across future constrained stages."""
        horizon: list[int] = []
        for j in range(idx_cur + 1, len(stage_names)):
            lim, known = transition_limits[j]
            if not known or lim is None:
                break
            horizon.append(j)

        if not horizon:
            return _surplus_attr_choice(stage_names[idx_cur], cur_tmap, cur_raw=cur_raw)

        critical: list[tuple[int, int, int, int, int]] = []
        earliest_need: tuple[int, int, int, int] | None = None

        for j in horizon:
            sj = stage_names[j]
            if cur_tnid not in stage_tr_sets[sj]:
                continue
            tr_j = stage_tr[sj]
            tl_j = stage_tl[sj]
            req_s, req_d, req_i = stage_reqs.get(sj, (0, 0, 0))
            cs, cd, ci = _eval_stage_pool(stage_base[sj], stage_fix_plan[sj], stage_mul[sj], tr_j, cur_tmap, tl_j)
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
            order: list[tuple[AttrName, int]] = [("str", ns), ("dex", nd), ("int", ni)]
            order.sort(key=lambda kv: (-kv[1], kv[0] != default_attr))
            for attr, need in order:
                if need > 0:
                    return attr
        return _surplus_attr_choice(stage_names[idx_cur], cur_tmap, cur_raw=cur_raw)

    for idx_s, s in enumerate(stage_names):
        tr_s = stage_tr[s]
        tl_s = stage_tl[s]
        base_s = stage_base[s]
        fix_s = stage_fix_plan[s]
        mul_s = stage_mul[s]
        req_s, req_d, req_i = stage_reqs.get(s, (0, 0, 0))
        req_tuple = (req_s, req_d, req_i)

        if idx_s == 0:
            limit: int | None = None
            known_trans = True
            prev_tmap: dict[str, AttrName] = {}
            reserved_changed_nodes: frozenset[str] = frozenset()
        else:
            prev_s = stage_names[idx_s - 1]
            limit, known_trans = transition_limits[idx_s]
            prev_tmap = travel_by_stage[prev_s]
            # Reserve ALL non-flip changes (regular removals, ascendancy removals, WS transfers) without double-counting!
            try:
                pre_rep = m.measure_stage_respec(
                    stage_all[prev_s],
                    stage_all[s],
                    prev_asc_nodes=asc_map.get(prev_s) if stage_asc_nodes is not None else None,
                    next_asc_nodes=asc_map.get(s) if stage_asc_nodes is not None else None,
                    prev_ws1_nodes=ws1_map.get(prev_s) if stage_ws1_nodes is not None else None,
                    prev_ws2_nodes=ws2_map.get(prev_s) if stage_ws2_nodes is not None else None,
                    prev_ws3_nodes=ws3_map.get(prev_s) if stage_ws3_nodes is not None else None,
                    next_ws1_nodes=ws1_map.get(s) if stage_ws1_nodes is not None else None,
                    next_ws2_nodes=ws2_map.get(s) if stage_ws2_nodes is not None else None,
                    next_ws3_nodes=ws3_map.get(s) if stage_ws3_nodes is not None else None,
                )
                reserved_changed_nodes = pre_rep.combined_changed_nodes
            except ValueError as exc:
                if strict:
                    raise
                errors.append(f"{s}: {exc}")
                reserved_changed_nodes = frozenset()

        cur_tmap: dict[str, AttrName] = {}
        new_tr: list[str] = []
        rs = base_s[0] + fix_s[0]
        rd = base_s[1] + fix_s[1]
        ri = base_s[2] + fix_s[2]

        if known_trans and limit is None and idx_s > 0:
            # Unlimited respec transition (e.g., Mid -> Late, Late -> Chase): optimize all travel nodes freely.
            ordered_tr = sorted(
                tr_s,
                key=lambda n: (-round(5.0 * max(0.0, 1.0 + tl_s.get(n, 0.0)), 6), int(n) if n.isdigit() else 0),
            )
            for nid in ordered_tr:
                cs, cd, ci = _raw_to_pool(rs, rd, ri, mul_s, s, cur_tmap)
                shortfalls = {"str": req_s - cs, "dex": req_d - cd, "int": req_i - ci}
                worst_attr = max(_ATTR_ORDER, key=lambda a: (shortfalls[a], a != default_attr))
                if shortfalls[worst_attr] > 0:
                    chosen = worst_attr
                else:
                    chosen = _future_lookahead_choice(idx_s, nid, cur_tmap, cur_raw=(rs, rd, ri))
                cur_tmap[nid] = chosen
                step = 5.0 * max(0.0, 1.0 + tl_s.get(nid, 0.0))
                if chosen == "str":
                    rs += step
                elif chosen == "dex":
                    rd += step
                else:
                    ri += step
        else:
            # Constrained respec transition (0 for Act 1->6, <=10 for Act 6->Early / Early->Mid)
            for nid in tr_s:
                if nid in prev_tmap:
                    ch = prev_tmap[nid]
                    cur_tmap[nid] = ch
                    step = 5.0 * max(0.0, 1.0 + tl_s.get(nid, 0.0))
                    if ch == "str":
                        rs += step
                    elif ch == "dex":
                        rd += step
                    else:
                        ri += step
                else:
                    new_tr.append(nid)

            for nid in new_tr:
                cs, cd, ci = _raw_to_pool(rs, rd, ri, mul_s, s, cur_tmap)
                shortfalls = {"str": req_s - cs, "dex": req_d - cd, "int": req_i - ci}
                worst_attr = max(_ATTR_ORDER, key=lambda a: (shortfalls[a], a != default_attr))
                if shortfalls[worst_attr] > 0:
                    chosen = worst_attr
                else:
                    chosen = _future_lookahead_choice(idx_s, nid, cur_tmap, cur_raw=(rs, rd, ri))
                cur_tmap[nid] = chosen
                step = 5.0 * max(0.0, 1.0 + tl_s.get(nid, 0.0))
                if chosen == "str":
                    rs += step
                elif chosen == "dex":
                    rd += step
                else:
                    ri += step

            max_flips = 0 if (not known_trans or limit is None) else max(0, limit - len(reserved_changed_nodes))
            flips_used = 0
            while known_trans and limit is not None:
                cs, cd, ci = _raw_to_pool(rs, rd, ri, mul_s, s, cur_tmap)
                cur_vals = {"str": cs, "dex": cd, "int": ci}
                reqs_d = {"str": req_s, "dex": req_d, "int": req_i}
                shortfalls = {a: reqs_d[a] - cur_vals[a] for a in _ATTR_ORDER}
                need_attr = max(_ATTR_ORDER, key=lambda a: shortfalls[a])
                if shortfalls[need_attr] <= 0:
                    break

                best_nid: str | None = None
                best_key: tuple[int, float, float, int] | None = None
                for nid in tr_s:
                    if nid not in prev_tmap:
                        continue
                    old_a = cur_tmap[nid]
                    if old_a == need_attr or old_a != prev_tmap[nid]:
                        continue
                    is_free = nid in reserved_changed_nodes
                    if not is_free and flips_used >= max_flips:
                        continue
                    step = 5.0 * max(0.0, 1.0 + tl_s.get(nid, 0.0))
                    nrs, nrd, nri = rs, rd, ri
                    if old_a == "str":
                        nrs -= step
                    elif old_a == "dex":
                        nrd -= step
                    else:
                        nri -= step
                    if need_attr == "str":
                        nrs += step
                    elif need_attr == "dex":
                        nrd += step
                    else:
                        nri += step
                    vs_t = nrs * mul_s[0]
                    vd_t = nrd * mul_s[1]
                    vi_t = nri * mul_s[2]
                    if (
                        abs(vs_t - round(vs_t)) < 1e-7
                        or abs(vd_t - round(vd_t)) < 1e-7
                        or abs(vi_t - round(vi_t)) < 1e-7
                    ):
                        test_map = dict(cur_tmap)
                        test_map[nid] = need_attr
                        ts2, td2, ti2 = _eval_stage_pool(base_s, fix_s, mul_s, tr_s, test_map, tl_s)
                    else:
                        ts2 = math.floor(vs_t + 1e-9)
                        td2 = math.floor(vd_t + 1e-9)
                        ti2 = math.floor(vi_t + 1e-9)
                    after = {"str": ts2, "dex": td2, "int": ti2}
                    if after[old_a] < reqs_d[old_a]:
                        continue
                    surplus_after = float(after[old_a] - reqs_d[old_a])
                    key = (1 if is_free else 0, round(step, 6), surplus_after, -(int(nid) if nid.isdigit() else 0))
                    if best_key is None or key > best_key:
                        best_key = key
                        best_nid = nid
                if best_nid is None:
                    break
                old_b = cur_tmap[best_nid]
                step_b = 5.0 * max(0.0, 1.0 + tl_s.get(best_nid, 0.0))
                if old_b == "str":
                    rs -= step_b
                elif old_b == "dex":
                    rd -= step_b
                else:
                    ri -= step_b
                if need_attr == "str":
                    rs += step_b
                elif need_attr == "dex":
                    rd += step_b
                else:
                    ri += step_b
                cur_tmap[best_nid] = need_attr
                if best_nid not in reserved_changed_nodes:
                    flips_used += 1

        travel_by_stage[s] = {nid: cur_tmap[nid] for nid in tr_s}
        final_attrs = _eval_stage_pool(stage_base[s], stage_fix_plan[s], stage_mul[s], tr_s, travel_by_stage[s], tl_s)
        attrs_by_stage[s] = final_attrs

        for idx_a, aname in enumerate(("Str", "Dex", "Int")):
            if final_attrs[idx_a] < req_tuple[idx_a]:
                errors.append(
                    f"{s}: travel plan shortfall on {aname} ({final_attrs[idx_a]} < required {req_tuple[idx_a]})"
                )

        if idx_s > 0:
            prev_s = stage_names[idx_s - 1]
            trans = m.stage_transition_name(prev_s, s)
            # Measure respec across complete allocation union (backbone + disconnected)
            try:
                rep = m.measure_stage_respec(
                    stage_all[prev_s],
                    stage_all[s],
                    travel_by_stage[prev_s],
                    travel_by_stage[s],
                    prev_asc_nodes=asc_map.get(prev_s) if stage_asc_nodes is not None else None,
                    next_asc_nodes=asc_map.get(s) if stage_asc_nodes is not None else None,
                    prev_ws1_nodes=ws1_map.get(prev_s) if stage_ws1_nodes is not None else None,
                    prev_ws2_nodes=ws2_map.get(prev_s) if stage_ws2_nodes is not None else None,
                    prev_ws3_nodes=ws3_map.get(prev_s) if stage_ws3_nodes is not None else None,
                    next_ws1_nodes=ws1_map.get(s) if stage_ws1_nodes is not None else None,
                    next_ws2_nodes=ws2_map.get(s) if stage_ws2_nodes is not None else None,
                    next_ws3_nodes=ws3_map.get(s) if stage_ws3_nodes is not None else None,
                )
                respec_reports[trans] = rep
            except ValueError as exc:
                if strict:
                    raise
                msg = f"{s}: {exc}"
                if msg not in errors:
                    errors.append(msg)

        # Per-weapon-set attribute fixpoint validation (zero cross-set grant leakage, zero self-equip loops)
        if stage_gear_specs is not None or stage_active_gems is not None or stage_support_gems is not None:
            gear_s = list(stage_gear_specs.get(s, ())) if stage_gear_specs else []
            gems_s = list(stage_active_gems.get(s, ())) if stage_active_gems else []
            sups_s = list(stage_support_gems.get(s, ())) if stage_support_gems else []
            active_ws = stage_active_ws[s]

            tr_s_sum = tr_d_sum = tr_i_sum = 0.0
            for nid in tr_s:
                step = 5.0 * max(0.0, 1.0 + tl_s.get(nid, 0.0))
                ch = travel_by_stage[s][nid]
                if ch == "str":
                    tr_s_sum += step
                elif ch == "dex":
                    tr_d_sum += step
                else:
                    tr_i_sum += step

            # stage_fix_raw[s] is already pure non-gear fixed attributes (any included gear grants were
            # stripped across all sets above), so validate_attribute_requirements adds each set's gear grants
            # independently via equip fixpoint with zero cross-set leakage!
            # Preserve exact unfloored raw sums before `% increased attributes` scaling so
            # `validators._scale_attrs` matches `_eval_stage_pool` (`floor(raw * mult + 1e-9)`) on every
            # integer boundary.
            raw_s = stage_base[s][0] + stage_fix_raw[s][0] + tr_s_sum
            raw_d = stage_base[s][1] + stage_fix_raw[s][1] + tr_d_sum
            raw_i = stage_base[s][2] + stage_fix_raw[s][2] + tr_i_sum
            base_triple = v.AttributeTriple(
                strength=round(raw_s) if abs(raw_s - round(raw_s)) < 1e-9 else raw_s,  # type: ignore[arg-type]
                dexterity=round(raw_d) if abs(raw_d - round(raw_d)) < 1e-9 else raw_d,  # type: ignore[arg-type]
                intelligence=round(raw_i) if abs(raw_i - round(raw_i)) < 1e-9 else raw_i,  # type: ignore[arg-type]
            )
            base_by_ws: dict[int, v.AttributeTriple] = {ws: base_triple for ws in active_ws}

            inc_s = (stage_mul[s][0] - 1.0) * 100.0
            inc_d = (stage_mul[s][1] - 1.0) * 100.0
            inc_i = (stage_mul[s][2] - 1.0) * 100.0
            attr_errs = v.validate_attribute_requirements(
                base_by_ws,
                gear=gear_s,
                active_gems=gems_s,
                support_gems=sups_s,
                weapon_sets=active_ws,
                inc_str_pct=inc_s,
                inc_dex_pct=inc_d,
                inc_int_pct=inc_i,
            )
            for ae in attr_errs:
                errors.append(f"{s}: {ae}")

    # ALWAYS invoke core.validators.validate_stage_progression (enforces tier budgets with 0 Expedition Boons,
    # canonical global respec limits, unknown-transition rejection, and optional TreeGraph connectivity!)
    bonus_asc_map = bonus_asc_passives_by_stage or {}
    snaps = [
        v.StageTreeSnapshot(
            stage=s,
            allocated_nodes=frozenset(stage_all[s]),
            travel_attrs=travel_by_stage[s],
            disconnected_nodes=frozenset(str(x) for x in disc_map.get(s, ())),
            asc_nodes=asc_map.get(s),
            ws1_nodes=ws1_map.get(s),
            ws2_nodes=ws2_map.get(s),
            ws3_nodes=ws3_map.get(s),
            bonus_asc_passives=bonus_asc_map.get(s, bonus_asc_passives),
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


def validate_weapon_set_split(
    shared_nodes: Iterable[str | int],
    ws1_nodes: Iterable[str | int],
    ws2_nodes: Iterable[str | int],
    start_nid: str | int | Iterable[str | int],
    adj: Mapping[str, Iterable[str]],
    *,
    ws3_nodes: Iterable[str | int] | None = (),
    max_ws_points: int | None = None,
    disconnected_allowed: Iterable[str | int] = (),
) -> list[str]:
    """Validate disjointness, point caps, and 100% connectivity of ``shared`` and active weapon sets."""
    roots = _norm_roots(start_nid)
    sh = {str(n) for n in shared_nodes} - roots
    w1 = {str(n) for n in ws1_nodes} - roots
    w2 = {str(n) for n in ws2_nodes} - roots
    w3 = {str(n) for n in (ws3_nodes or ())} - roots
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
    if w3:
        overlap_13 = _sort_nids(w1 & w3)
        if overlap_13:
            errors.append(f"Weapon Set 1 and Weapon Set 3 overlap on node(s): {overlap_13}")
        overlap_23 = _sort_nids(w2 & w3)
        if overlap_23:
            errors.append(f"Weapon Set 2 and Weapon Set 3 overlap on node(s): {overlap_23}")
        overlap_s3 = _sort_nids(sh & w3)
        if overlap_s3:
            errors.append(f"Shared nodes and Weapon Set 3 overlap on node(s): {overlap_s3}")

    if max_ws_points is not None:
        if len(w1) > max_ws_points:
            errors.append(f"Weapon Set 1 uses {len(w1)} points, exceeding max {max_ws_points}")
        if len(w2) > max_ws_points:
            errors.append(f"Weapon Set 2 uses {len(w2)} points, exceeding max {max_ws_points}")
        if w3 and len(w3) > max_ws_points:
            errors.append(f"Weapon Set 3 uses {len(w3)} points, exceeding max {max_ws_points}")

    if not verify_connected(sh, roots, adj, disconnected_allowed=disc):
        errors.append("Shared passive backbone is disconnected from start node")
    if not verify_connected(sh | w1, roots, adj, disconnected_allowed=disc):
        errors.append("Weapon Set 1 passive tree (shared + WS1) is disconnected from start node")
    if not verify_connected(sh | w2, roots, adj, disconnected_allowed=disc):
        errors.append("Weapon Set 2 passive tree (shared + WS2) is disconnected from start node")
    if w3 and not verify_connected(sh | w3, roots, adj, disconnected_allowed=disc):
        errors.append("Weapon Set 3 passive tree (shared + WS3) is disconnected from start node")

    return errors
