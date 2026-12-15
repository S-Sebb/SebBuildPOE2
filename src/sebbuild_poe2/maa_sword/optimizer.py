"""Master at Arms Sword Endgame Optimizer wired to centralized `core.tree_audit`, `core.progression`, and `core.tree_opt_helpers`."""

from __future__ import annotations

import dataclasses
import functools
import itertools
import json
import math
import time
from collections.abc import Iterable, Sequence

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
    """Delegate Weapon Set II 6-leaf peeling to `core.progression.pick_ws_leaves`."""
    prot = set(js_set) | {u for u in alloc_nodes if tg.eff_nodes.get(u, {}).get("isKeystone")}
    ws2 = PR.pick_ws_leaves(
        alloc_nodes,
        6,
        root,
        tg.adj,
        protected=prot,
        preferred=prefer_warcry,
    )
    assert verify_connected(set(alloc_nodes) - set(ws2), root, tg.adj), "Shared tree disconnected after peeling WS2!"
    return sorted(ws2, key=int)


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


def _maa_loadout_objective(res: dict) -> float:
    """Balanced Bossing + Clearing MAA objective using explicit `bossing` & `clearing` splits."""
    b = res.get("bossing") or {}
    c = res.get("clearing") or {}
    o = res["offense"]
    d = res["defenses"]
    m = res["mobility"]
    exp_st = max(1.0, float(b.get("exp_steady_state_dps", o["exp"]["steady_state_dps"])))
    phys_mh = max(1.0, float(d["static_phys_mh"]))
    ele_mh = max(1.0, float(d["static_ele_mh"]))
    pack_clr = max(1.0, float(c.get("pack_clear_dps", o["clear_dps"])))
    walk_ms = float(m["walk_ms_pct"])
    return (
        math.log(exp_st)
        + 0.22 * math.log(phys_mh)
        + 0.08 * math.log(ele_mh)
        + 0.08 * math.log(pack_clr)
        + 0.002 * walk_ms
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
    st, _ = v4.parse_v3_passive_stats([str(nid)], eff_nodes)
    return (
        st["inc_crit_dmg"] * 0.48
        + st["inc_crit"] * 0.25
        + (st["inc_as"] + st["inc_skill_speed"] + st["frenzy_speed_8s"] * 0.85) * 2.5
        + (
            st["inc_attack"]
            + st["inc_melee"]
            + st["inc_sword"]
            + st["inc_2h"]
            + st["inc_phys"]
            + st["inc_generic_dmg"]
            + st["inc_area_dmg"]
            + st["frenzy_dmg_8s"] * 0.70
            + st["dmg_per_recent_warcry"] * 0.90
        )
        * 0.36
        + st["inc_empowered"] * 0.32
        + st["boss_only_dmg"] * 0.36
        + st["boss_only_crit_dmg"] * 0.48
        + st["low_life_enemy_hit_dmg"] * 0.14
        + st["low_life_enemy_crit_dmg"] * 0.19
        + st["bleeding_enemy_attack_dmg"] * 0.25
        + st["bleeding_enemy_crit_dmg"] * 0.32
        + st["extra_chaos"] * 2.2
        + (
            st["extra_fire_all"]
            + st["extra_fire_from_phys"]
            + st["extra_cold_all"]
            + st["extra_light_all"]
            + st["extra_light_from_phys"]
        )
        * 1.4
        + st["max_rage"] * (2.8 if has_blood_magic else 1.8)
        + st["rage_on_melee_hit"] * 4.5
        + st["pct_life"] * 2.2
        + st["flat_life"] * 0.08
        + st["inc_life_recovery_rate"] * (1.8 if has_blood_magic else 0.3)
        + st["inc_life_leeched"] * (0.45 if has_blood_magic else 0.15)
        + st["life_regen_pct"] * (8.0 if has_blood_magic else 1.5)
        + (st["cost_efficiency"] + st["attack_cost_efficiency"] * 0.85) * (1.0 if has_blood_magic else 0.4)
        + st["inc_armour"] * 0.10
        + st["warcry_cdr"] * 0.55
        + st["inc_cdr"] * 0.55
        + st["inc_ms"] * 0.45
        + st["max_fire_res"] * 3.0
        + st["str"] * 0.12
        + st["pct_str"] * 1.1
        - (st["life_cost_inc"] + st["mana_cost_inc"]) * 0.55
    )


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

    # 6. Megalomaniac (ranked via simulator-grounded `_score_maa_sim_notable`)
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
    good_nids = {
        geom.resolve_anointable_notable_nid(nm)
        for nm in v4.MAA_GOOD_NOTABLES
        if nm in geom.anointable_notable_names and nm not in geom.ambiguous_anointable_notable_names
    }
    off_meta_nids = [nid for _, nid, _ in anoint_pool if nid not in meta_nids and nid not in good_nids][:6]
    good_only_nids = [nid for _, nid, _ in anoint_pool if nid in good_nids and nid not in meta_nids][:6]
    mega_pool = list(dict.fromkeys(top_nids[:6] + good_only_nids[:4] + off_meta_nids[:4]))
    for pair in itertools.combinations(mega_pool[:10], 2):
        _add_if_legal(je.MegalomaniacJewel(pair, socket_nid))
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
    amulet_anoint: str | None = None,
    allow_disconnected: bool = True,
    max_disconnected_picks: int = 3,
    beam_width_per_socket: int = 9,
    max_evals: int | None = None,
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
    reject_counts = {"sim_exc": 0, "ws1_attr": 0, "sustain": 0, "spirit": 0}
    sample_exc = ""

    for combo in ordered_combos:
        jewels_t = tuple(c.jewel for c in combo)
        disc_t = tuple(sorted({n for c in combo for n in c.disconnected_nodes}, key=int))
        if prior_disc_req and not prior_disc_req.issubset(set(disc_t)):
            continue
        trimmed = _trim_leaves_for_disconnected(alloc_base, len(disc_t), root_node, tg, protected)
        if trimmed is None:
            continue
        evaluated += 1
        try:
            res = v4.simulate_v3_build_tier(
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
        except (ValueError, AssertionError) as exc:
            reject_counts["sim_exc"] += 1
            if not sample_exc:
                sample_exc = str(exc)
            continue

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


def main() -> None:
    t0 = time.time()
    build_ver = get_build_manifest("maa_sword_zh_tw").version
    maa_v6 = next(b for b in v4.get_v3_blueprints() if b.key == "master_at_arms_blood_sand_sword")
    maa_v7_base = dataclasses.replace(
        maa_v6,
        asc_nodes=["34463", "50042", "8478", "32805", "45394", "30726", "1276", "57008", "27144", "34566", "49874"],
        lucky_phys=False,
        use_malice_impale=True,
        use_her_decl=False,
        v7_maa_supports=True,
        boss_all_ws2=True,
        cc2_dist_m=1.25,
        chase_use_atalui=False,
        karui_lesson="rakiata",
    )

    early_items = v4s.build_maa_tier_items("early", use_cloak=True, use_soul_tether=False)
    mid_items = v4s.build_maa_tier_items("mid", use_cloak=True, use_soul_tether=False)
    late_items = v4s.build_maa_tier_items("late", use_cloak=True, use_soul_tether=False)
    chase_items = v4s.build_maa_tier_items("chase", use_cloak=True, use_soul_tether=False)

    res_late_tmp = v4.simulate_v3_build_tier(maa_v7_base, "late", items_override=late_items)
    tg = v4.TreeGraph(
        "Duelist", ascendancy_id="Duelist1", asc_nodes=maa_v7_base.asc_nodes, roots=[res_late_tmp["root_node"]]
    )
    ws2_late = pick_leaf_ws2_6(
        res_late_tmp["alloc_nodes"],
        res_late_tmp["root_node"],
        tg,
        set(res_late_tmp["alloc_jewel_sockets"]),
        set(v4.MAA_WS2_DEAFENING_6),
    )
    ws1_late = find_connected_ws1_clear_6(
        set(res_late_tmp["alloc_nodes"]) - set(ws2_late),
        set(res_late_tmp["alloc_nodes"]),
        res_late_tmp["root_node"],
        tg,
    )
    res_late = v4.simulate_v3_build_tier(
        maa_v7_base,
        "late",
        fixed_alloc_nodes=res_late_tmp["alloc_nodes"],
        ws2_nodes_override=ws2_late,
        ws1_nodes_override=ws1_late,
        items_override=late_items,
    )

    res_chase_tmp = v4.simulate_v3_build_tier(
        maa_v7_base, "chase", fixed_jewel_sockets=res_late["alloc_jewel_sockets"], items_override=chase_items
    )
    root_ch = res_chase_tmp["root_node"]
    ws2_chase = pick_leaf_ws2_6(
        res_chase_tmp["alloc_nodes"],
        root_ch,
        tg,
        set(res_chase_tmp["alloc_jewel_sockets"]),
        set(v4.MAA_WS2_DEAFENING_6),
    )
    ws1_chase = find_connected_ws1_clear_6(
        set(res_chase_tmp["alloc_nodes"]) - set(ws2_chase), set(res_chase_tmp["alloc_nodes"]), root_ch, tg
    )
    res_chase = v4.simulate_v3_build_tier(
        maa_v7_base,
        "chase",
        fixed_alloc_nodes=res_chase_tmp["alloc_nodes"],
        ws2_nodes_override=ws2_chase,
        ws1_nodes_override=ws1_chase,
        items_override=chase_items,
    )

    maa_early_mid = dataclasses.replace(maa_v7_base, v7_maa_supports=False)
    ws1_late_attach = {
        nb for u in ws1_late for nb in tg.adj.get(u, ()) if nb in set(res_late["alloc_nodes"]) - set(ws2_late)
    }
    prot_mid = set(ws2_late) | ws1_late_attach | {"39085"} | set(res_late["alloc_jewel_sockets"])
    mid_budget = M.stage_passive_budget("mid", maa_v7_base.extra_passive_pts)
    early_budget = M.stage_passive_budget("early", maa_v7_base.extra_passive_pts)
    mid_nodes = prune_tree_monotonically(
        res_late["alloc_nodes"], mid_budget, res_late["root_node"], tg, protected=prot_mid
    )
    res_mid = v4.simulate_v3_build_tier(
        maa_early_mid,
        "mid",
        fixed_alloc_nodes=mid_nodes,
        ws2_nodes_override=ws2_late,
        ws1_nodes_override=ws1_late,
        items_override=mid_items,
    )
    prot_early = set(ws2_late) | ws1_late_attach | set(res_late["alloc_jewel_sockets"])
    early_nodes = prune_tree_monotonically(
        mid_nodes, early_budget, res_late["root_node"], tg, protected=prot_early, must_drop={"39085"}
    )
    res_early = v4.simulate_v3_build_tier(
        maa_early_mid,
        "early",
        fixed_alloc_nodes=early_nodes,
        ws2_nodes_override=ws2_late,
        ws1_nodes_override=ws1_late,
        items_override=early_items,
    )

    opt_j_early = optimize_maa_jewels(
        "early",
        maa_early_mid,
        res_early["alloc_nodes"],
        items_override=early_items,
        ws2_nodes=ws2_late,
        ws1_nodes=ws1_late,
        prior_stage_nodes=res_early["alloc_nodes"],
    )
    res_early = opt_j_early.sim_result
    opt_j_mid = optimize_maa_jewels(
        "mid",
        maa_early_mid,
        res_mid["alloc_nodes"],
        items_override=mid_items,
        ws2_nodes=ws2_late,
        ws1_nodes=ws1_late,
        prior_stage_nodes=res_early["alloc_nodes"],
        prior_disconnected_nodes=opt_j_early.disconnected_nodes,
    )
    res_mid = opt_j_mid.sim_result
    opt_j_late = optimize_maa_jewels(
        "late",
        maa_v7_base,
        res_late["alloc_nodes"],
        items_override=late_items,
        ws2_nodes=ws2_late,
        ws1_nodes=ws1_late,
        prior_stage_nodes=None,
        prior_disconnected_nodes=None,
    )
    res_late = opt_j_late.sim_result
    opt_j_chase = optimize_maa_jewels(
        "chase",
        maa_v7_base,
        res_chase["alloc_nodes"],
        items_override=chase_items,
        ws2_nodes=ws2_chase,
        ws1_nodes=ws1_chase,
        prior_stage_nodes=None,
        prior_disconnected_nodes=None,
    )
    res_chase = opt_j_chase.sim_result

    # Validate PoE2 1.0 stage respec limits (`Early -> Mid <= 10`, `Mid -> Late` unlimited, `Late -> Chase` unlimited)
    M.assert_stage_respec_legal(
        "Early → Mid",
        M.measure_stage_respec(res_early["alloc_nodes"], res_mid["alloc_nodes"]),
    )

    out = {"early": res_early, "mid": res_mid, "late": res_late, "chase": res_chase}
    _P.MAA_RESULTS_JSON.write_text(json.dumps(out, indent=2))
    print(f"MAA Sword v{build_ver} optimized in {time.time() - t0:.1f}s -> {_P.MAA_RESULTS_JSON}")


if __name__ == "__main__":
    main()
