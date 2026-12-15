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
import time
from collections.abc import Iterable, Sequence

from sebbuild_poe2.core import jewel_engine as je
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
    "early": "v8_eff2_cc2_ea2_rapid2_ib2",
    "mid": "v8_eff2_cc2_ea2_rapid2_ib2",
    "late": "v8_late_eff2_cc2_vorana_ea2_rapid2",
    "chase": "v8_chase_eff2_cc2_vorana_ea2_rig2",
}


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
      * Strictly 0 respec (``Act 1 ⊂ Act 2 ⊂ ... ⊂ Act 6``), 0 cycles, 0 dead-end attr leaves.
      * Act 1: strictly excludes all jewel sockets (``0`` sockets, ``0`` jewels).
      * Acts 2–6: jewel sockets compete fairly at realistic 1-desired-mod standard jewel value.
      * Reserves up to 2 deep non-bridge leaf notables strictly for Act 6 so EVERY act (Act 1..6)
        delivers real notable power spikes rather than dead travel filler, while keeping 0 node
        removals on ``Act 6 -> Early`` (leaving full headroom for travel flips within ``<= 10``).
    """
    anchor = sorted([str(n) for n in early_nodes if str(n) != v10.START_ID], key=int)
    anchor_full = set(anchor) | {v10.START_ID}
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

    # Reserve 2 deep non-bridge leaf notables (whose single neighbor is non-attribute so excluding
    # them never leaves a dead-end attr leaf in Act 5) as Act 6 milestone unlocks!
    anchor_notables = [n for n in anchor if v10.EFF_NODES.get(n, {}).get("isNotable")]
    leaf_notables = [
        n
        for n in anchor_notables
        if len(nbs := [nb for nb in v10.ADJ.get(n, ()) if nb in anchor_full]) == 1
        and nbs[0] not in v10.ATTR_NODES
        and v10.MONK_GRAPH.root_dist.get(n, 0) >= 12
    ]
    leaf_notables.sort(key=lambda n: (-v10.MONK_GRAPH.root_dist.get(n, 0), int(n)))
    act6_reserved: set[str] = set(leaf_notables[:2])

    # Prioritize close, high-ROI leveling notables first (distance-weighted!) so Act 1-4 grab nearby
    # Monk power spikes cleanly instead of burning all of Act 1 rushing a distant wheel!
    def _prio_key(nid: str) -> tuple[float, int]:
        dist = max(1, v10.MONK_GRAPH.root_dist.get(nid, 20))
        val_n = camp_1mod_socket_val if nid in v10.JEWEL_NODES else _camp_score(nid, "1")
        return (-round(val_n / (1.0 + 0.08 * dist), 9), int(nid))

    prio = sorted(
        [n for n in anchor if v10.EFF_NODES.get(n, {}).get("isNotable") or n in v10.JEWEL_NODES],
        key=_prio_key,
    )
    anchor_set = set(anchor)
    non_attr_all = [n for n in anchor if n not in v10.ATTR_NODES]

    def _greedy_non_attr_fill(start_cur: set[str], budget: int, allowed: set[str], stage: str) -> set[str]:
        c = set(start_cur)
        while len(c) < budget:
            rem = budget - len(c)
            best_p: list[str] | None = None
            best_key: tuple[float, int, int] | None = None
            for target in non_attr_all:
                if target in c or target not in allowed:
                    continue
                p = prog.path_within_allowed(c | {v10.START_ID}, target, allowed, v10.ADJ, include_src=False)
                if p is None or len(p) > rem:
                    continue
                tot_val = sum(max(0.0, _camp_score(x, stage)) for x in p)
                key = (round(tot_val / len(p), 9), -len(p), -int(target))
                if best_key is None or key > best_key:
                    best_key = key
                    best_p = p
            if best_p is None:
                break
            c.update(best_p)
        return c

    cur: set[str] = set()
    out: dict[str, list[str]] = {}
    for stage, budget in CAMPAIGN_BUDGETS:
        excl: set[str] = set()
        if stage == "1":
            excl |= v10.JEWEL_NODES
        if stage in ("1", "2", "3", "4", "5"):
            excl |= act6_reserved
        allowed = (anchor_set - excl) | {v10.START_ID}

        # Phase 1: route priority targets (notables & sockets) that fit remaining budget
        for target in prio:
            if target in cur or target not in allowed:
                continue
            rem = budget - len(cur)
            if rem <= 0:
                break
            p = prog.path_within_allowed(cur | {v10.START_ID}, target, allowed, v10.ADJ, include_src=False)
            if p is not None and len(p) <= rem:
                cur.update(p)

        # Phase 2: greedy non-attr path fill (provably zero dead-end attr leaves!)
        filled = _greedy_non_attr_fill(cur, budget, allowed, stage)
        if len(filled) < budget:
            best_alt = filled
            best_alt_score = -1e18
            rem0 = budget - len(cur)
            for target in non_attr_all:
                if target in cur or target not in allowed:
                    continue
                p = prog.path_within_allowed(cur | {v10.START_ID}, target, allowed, v10.ADJ, include_src=False)
                if p is None or len(p) <= 1 or len(p) > rem0:
                    continue
                cand = _greedy_non_attr_fill(cur | set(p), budget, allowed, stage)
                cand_score = sum(_camp_score(x, stage) for x in cand)
                if len(cand) > len(best_alt) or (len(cand) == len(best_alt) and cand_score > best_alt_score):
                    best_alt = cand
                    best_alt_score = cand_score
            filled = best_alt
        cur = filled
        if not prog.verify_connected(cur, v10.START_ID, v10.ADJ):
            raise RuntimeError(f"Campaign Act {stage} tree failed connectivity verification")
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
        for asc_spec in cand_ascs:
            ee_list = cand_ee if asc_spec["use_ee"] else (None,)
            if not asc_spec["use_grace"]:
                solar_opts: tuple[bool, ...] = (True,)
            elif t == "early":
                solar_opts = (False,)
            else:
                solar_opts = (False, True) if compete_amulet else (False,)
            for spk in cand_sups:
                if t not in v7sim.V7_SUPPORT_PROFILES[spk]["tiers"]:
                    continue
                for use_sol in solar_opts:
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
                            weapon_base=weapon_base,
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


def main(tiers: Sequence[str] = ("early", "mid", "late", "chase")) -> None:
    """Open fair competition across all 31 connected 4-notable Invoker Ascendancies, EE profiles & endgame tiers."""
    t0 = time.time()
    audit_rep = ta.audit_tree_zero_value(tp.INVOKER_DAGGER_PROFILE)
    if not audit_rep.passed:
        raise RuntimeError(f"Whole-tree zero-value audit failed: {audit_rep.unexplained_zero_nodes[:5]}")

    results: dict[str, dict] = {}
    for tier in tiers:
        spk = DEFAULT_SUP_BY_TIER[tier]
        base_vk = "v8_ele_early" if tier == "early" else "v8_ele_honed"
        tier_rows: list[dict] = []
        for asc_spec in ENUMERATED_ASCENDANCIES:
            ee_list: tuple[str | None, ...] = tuple(v7sim.EE_SUPPORT_PROFILES.keys()) if asc_spec["use_ee"] else (None,)
            use_sol = not asc_spec["use_grace"] and tier != "early"
            for ee_pk in ee_list:
                res = optimize_chase_profile(
                    base_vk,
                    tier,
                    spk,
                    max_rounds=2,
                    ee_support_profile=ee_pk,
                    asc_overrides=asc_spec["asc_overrides"],
                    use_solar_amulet=use_sol,
                )
                if res is not None:
                    row = {
                        "tier": tier,
                        "ascendancy_key": asc_spec["key"],
                        "ee_profile": res["offense"].get("ee_profile"),
                        "score": res["score"],
                        "boss_dps": res["bossing"]["sustained_dps"],
                        "clear_dps": res["clearing"]["clear_dps"],
                        "pool": res["defenses"]["pool"],
                        "sustain_ok": res["sustain"]["sustain_ok"],
                    }
                    tier_rows.append(row)
                    tag = f"{asc_spec['key']} ({row['ee_profile']})" if row["ee_profile"] else asc_spec["key"]
                    print(
                        f"[{tier:5s}] {tag:48s} | Boss={row['boss_dps']:9,d} Clear={row['clear_dps']:9,d} "
                        f"Pool={row['pool']:5d} Sust={row['sustain_ok']!s:5s} Score={row['score']:.1f}"
                    )
        tier_rows.sort(key=lambda r: r["score"], reverse=True)
        if tier_rows:
            results[tier] = tier_rows[0]
    print(f"Completed exhaustive 31-ascendancy competition across {len(results)} tiers in {time.time() - t0:.1f}s")
