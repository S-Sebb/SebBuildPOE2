#!/usr/bin/env python3
"""Run full 48-cycle discrete-event Master at Arms Sword Endgame optimization, 9-family jewel search & sensitivity matrix."""

from __future__ import annotations

import dataclasses
import itertools
import json
import math
import time
from collections.abc import Iterable, Sequence

from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.core.versions import get_build_manifest
from sebbuild_poe2.maa_sword import engine as v4
from sebbuild_poe2.maa_sword import items_v4 as v4s


def verify_connected(nodes: set[str], root: str, adj: dict[str, set[str]]) -> bool:
    seen = {root}
    q = [root]
    while q:
        u = q.pop(0)
        for v in adj.get(u, ()):
            if v in nodes and v not in seen:
                seen.add(v)
                q.append(v)
    return seen == (nodes | {root})


def find_connected_ws1_clear_6(shared_nodes: set[str], alloc_nodes: set[str], root: str, tg: v4.TreeGraph) -> list[str]:
    """Find a 100% connected 6-node Set I Clear/Mobility/Regen branch disjoint from alloc_nodes and rooted near `root` (Act 2 compatible)."""
    # Prefer verified MAA_WS1_RUIN_6 if completely disjoint and connected to shared_nodes
    cand = set(v4.MAA_WS1_RUIN_6)
    if not (cand & alloc_nodes) and verify_connected(shared_nodes | cand, root, tg.adj):
        return sorted(cand, key=int)
    # Compute hop distances from root inside shared_nodes so Set I attaches near Duelist start
    # (guaranteeing Act 2's 36-point tree can reach Set I's attachment without exceeding its budget!).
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

    # Greedily grow 6 highest-clear-value (AoE / MS / Life Regen / Attack Speed / Armour-EV) non-Jewel, non-Keystone nodes
    # rooted on near_anchors (preferring contiguous expansion of picked so Set I forms 1 compact branch!).
    picked: set[str] = set()
    for _ in range(6):
        best_n = None
        best_sc = -1e9
        cur = near_anchors | picked
        cands: set[str] = set()
        for u in cur:
            for nb in tg.adj.get(u, ()):
                if nb not in alloc_nodes and nb not in picked and nb != root:
                    nobj = tg.eff_nodes.get(nb, {})
                    if nobj.get("isJewelSocket") or nobj.get("isKeystone") or nobj.get("ascendancyId"):
                        continue
                    cands.add(nb)
        if not cands:
            for u in shared_nodes | {root} | picked:
                for nb in tg.adj.get(u, ()):
                    if nb not in alloc_nodes and nb not in picked and nb != root:
                        nobj = tg.eff_nodes.get(nb, {})
                        if nobj.get("isJewelSocket") or nobj.get("isKeystone") or nobj.get("ascendancyId"):
                            continue
                        cands.add(nb)
        for nb in sorted(cands, key=int):
            nobj = tg.eff_nodes[nb]
            stxt = " ".join(nobj.get("stats", [])).lower()
            sc = 0.0
            if picked and any(adj_u in picked for adj_u in tg.adj.get(nb, ())):
                sc += 4.0  # Keep Set I as one compact near-root branch
            if "area of effect" in stxt:
                sc += 5.0
            if "movement speed" in stxt:
                sc += 6.0
            if "attack speed" in stxt or "skill speed" in stxt:
                sc += 4.0
            if "regenerate" in stxt and "life" in stxt:
                sc += 3.5
            if "flask" in stxt and "life" in stxt:
                sc += 2.5
            if "armour" in stxt or "evasion" in stxt or "stun threshold" in stxt:
                sc += 2.0
            if "sword" in stxt or "attack damage" in stxt or "melee" in stxt:
                sc += 2.0
            if nobj.get("isNotable"):
                sc += 2.5
            if "spell" in stxt or "minion" in stxt or "totem" in stxt or "wand" in stxt or "bow" in stxt:
                sc -= 10.0
            if sc > best_sc:
                best_sc = sc
                best_n = nb
        assert best_n is not None, "Could not find 6 connected Set I clear nodes!"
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
    """Deterministically prune lowest-priority leaf nodes from parent_nodes while preserving 100% connectivity and protected core."""
    cur = set(parent_nodes)
    must_drop = set(must_drop or ())

    def node_value(nid: str) -> float:
        n = tg.eff_nodes[nid]
        stxt = " ".join(n.get("stats", [])).lower()
        val = 0.0
        if n.get("isJewelSocket"):
            val += 50.0
        if n.get("isKeystone"):
            val += 40.0
        if n.get("isNotable"):
            val += 12.0
        if "life" in stxt:
            val += 6.0
        if "resistance" in stxt:
            val += 5.0
        if "critical" in stxt:
            val += 4.5
        if "attack speed" in stxt or "skill speed" in stxt:
            val += 4.0
        if "sword" in stxt or "two handed" in stxt or "melee" in stxt or "physical" in stxt or "attack damage" in stxt:
            val += 3.5
        if "attribute" in stxt:
            val += 1.0
        return val

    # First drop must_drop nodes (e.g. Blood Magic 39085 in Early!) via shortest removable leaf chain if needed
    for md in sorted(must_drop, key=int):
        if md not in cur:
            continue
        # Remove md and any disconnected branch that relied solely on md (re-checking protected!)
        test = cur - {md}
        seen = {root}
        q = [root]
        while q:
            u = q.pop(0)
            for v in tg.adj.get(u, ()):
                if v in test and v not in seen:
                    seen.add(v)
                    q.append(v)
        removed = (cur - seen) | {md}
        assert not (removed & protected), f"Dropping {md} disconnects protected nodes: {removed & protected}"
        cur = seen - {root}

    assert len(cur) >= target_count, f"After must_drop, {len(cur)} < target {target_count}"
    while len(cur) > target_count:
        leaves = [
            u
            for u in sorted(cur, key=int)
            if u not in protected and sum(1 for nb in tg.adj.get(u, ()) if nb in (cur | {root})) == 1
        ]
        assert leaves, f"No removable leaves left at count={len(cur)}!"
        pick = min(leaves, key=lambda u: (node_value(u), int(u)))
        cur.remove(pick)
    assert verify_connected(cur, root, tg.adj), "Pruned tree disconnected!"
    return sorted(cur, key=int)


def pick_leaf_ws2_6(
    alloc_nodes: list[str], root: str, tg: v4.TreeGraph, js_set: set[str], prefer_warcry: set[str]
) -> list[str]:
    """Peel 6 pure leaf nodes (preferring Warcry boss nodes first, never Jewel Sockets or Keystones) so shared_nodes stays 100% connected."""
    sh = set(alloc_nodes) | {root}
    ws2: list[str] = []
    for _ in range(6):
        leaves = [
            u
            for u in sorted(sh - {root}, key=int, reverse=True)
            if u not in js_set
            and not tg.eff_nodes[u].get("isKeystone")
            and sum(1 for nb in tg.adj.get(u, ()) if nb in sh) == 1
        ]
        assert leaves, "No peelable leaf nodes for WS2!"
        pref = [u for u in leaves if u in prefer_warcry]
        pick = pref[0] if pref else leaves[0]
        sh.remove(pick)
        ws2.append(pick)
    assert verify_connected(sh - {root}, root, tg.adj), "Shared tree disconnected after peeling WS2!"
    return sorted(ws2, key=int)


# ---------------------------------------------------------------------------
# Batch 3B: Deterministic 9-Family Price-Evaluated MAA Jewel Optimizer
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


def _score_maa_passive_node(nid: str, eff_nodes: dict[str, dict], *, has_blood_magic: bool) -> float:
    """Fast analytical MAA Sword utility score for a single passive node (used to rank disconnected / Megalomaniac picks)."""
    nobj = eff_nodes.get(nid)
    if not nobj:
        return -1e9
    stxt = " ".join(nobj.get("stats", []))
    if (
        nobj.get("isNotable")
        and "Spell" in stxt
        and not any(k in stxt for k in ("Attack", "Melee", "Energy Shield", "Evasion", "Armour", "Life"))
    ):
        return -1e9
    st, _ = v4.parse_v3_passive_stats([nid], eff_nodes, is_dw=False)
    sc = (
        st["inc_crit_dmg"] * 0.48
        + st["inc_crit"] * 0.25
        + (st["inc_as"] + st["inc_skill_speed"]) * 2.4
        + (
            st["inc_attack"]
            + st["inc_melee"]
            + st["inc_sword"]
            + st["inc_2h"]
            + st["inc_phys"]
            + st["inc_generic_dmg"]
            + st["inc_area_dmg"]
            + st["boss_only_dmg"]
        )
        * 0.36
        + st["inc_empowered"] * 0.32
        + st["extra_chaos"] * 2.2
        + st["extra_fire_from_phys"] * 1.1
        + st["extra_light_from_phys"] * 1.1
        + st["low_life_enemy_hit_dmg"] * 0.14
        + st["low_life_enemy_crit_dmg"] * 0.18
        + st["bleeding_enemy_attack_dmg"] * 0.30
        + st["bleeding_enemy_crit_dmg"] * 0.35
        + st["max_rage"] * (3.6 if has_blood_magic else 1.8)
        + st["rage_on_melee_hit"] * 4.5
        + st["pct_life"] * 2.2
        + st["flat_life"] * 0.08
        + st["inc_life_recovery_rate"] * 0.9
        + st["inc_life_leeched"] * 0.35
        + st["warcry_cdr"] * 0.55
        + st["inc_cdr"] * 0.55
        + st["inc_ms"] * 0.40
        + st["inc_aoe"] * 0.20
        + st["str"] * 0.12
        + st["fire_res"] * 0.25
        + st["cold_res"] * 0.25
        + st["light_res"] * 0.25
        + st["chaos_res"] * 0.35
        + st["max_fire_res"] * 3.0
        # Real downsides penalized honestly
        - (st["life_cost_inc"] + st["mana_cost_inc"]) * 0.55
        - max(0.0, -st["fire_res"]) * 2.5
        - max(0.0, -st["cold_res"]) * 2.5
        - max(0.0, -st["light_res"]) * 2.5
        - max(0.0, -st["chaos_res"]) * 3.5
        - max(0.0, -st["pct_life"]) * 3.0
        - max(0.0, -st["less_life_log"]) * 120.0
        - max(0.0, -st["inc_crit"]) * 0.35
        - max(0.0, -st["inc_armour"]) * 0.20
        - max(0.0, -st["inc_ms"]) * 1.2
    )
    return sc


def _trim_leaves_for_disconnected(
    base_alloc_nodes: Sequence[str],
    drop_count: int,
    root: str,
    tg: v4.TreeGraph,
    protected: set[str],
) -> list[str] | None:
    """Deterministically peel `drop_count` lowest-value leaf nodes while keeping connectivity and ALL protected nodes."""
    if drop_count <= 0:
        return sorted(base_alloc_nodes, key=int)
    cur = set(base_alloc_nodes)
    for _ in range(drop_count):
        leaves = [
            u
            for u in sorted(cur, key=int)
            if u not in protected
            and not tg.eff_nodes[u].get("isJewelSocket")
            and not tg.eff_nodes[u].get("isKeystone")
            and sum(1 for nb in tg.adj.get(u, ()) if nb in (cur | {root})) == 1
        ]
        if not leaves:
            return None
        pick = min(
            leaves,
            key=lambda u: (_score_maa_passive_node(u, tg.eff_nodes, has_blood_magic=True), int(u)),
        )
        cur.remove(pick)
    if not verify_connected(cur, root, tg.adj):
        return None
    return sorted(cur, key=int)


def _maa_loadout_objective(res: dict) -> float:
    """Balanced MAA objective matching MAA-OPT-01 (full 48-cycle Exp steady-state DPS + Max Hit + Clear + MS)."""
    o = res["offense"]
    d = res["defenses"]
    m = res["mobility"]
    exp_st = max(1.0, float(o["exp"]["steady_state_dps"]))
    phys_mh = max(1.0, float(d["static_phys_mh"]))
    ele_mh = max(1.0, float(d["static_ele_mh"]))
    clr_dps = max(1.0, float(o["clear_dps"]))
    walk_ms = float(m["walk_ms_pct"])
    return (
        math.log(exp_st)
        + 0.22 * math.log(phys_mh)
        + 0.08 * math.log(ele_mh)
        + 0.06 * math.log(clr_dps)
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


def _check_ws1_attrs_ok(
    res: dict,
    bp: v4.V3Blueprint,
    items: list[v4.v2_mod.LiteralItem],
    jewels: Sequence[je.Jewel],
    disc_nodes: Sequence[str],
    eff_nodes: dict[str, dict],
    geom: je.PassiveTreeGeometry,
) -> bool:
    """Verify Weapon Set I (shared + ws1_nodes + disconnected_nodes) satisfies Str/Dex/Int requirements."""
    return _ws1_attr_shortfalls(res, bp, items, jewels, disc_nodes, eff_nodes, geom) == (0, 0, 0)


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
    """Flip shared travel nodes (never WS2-only nodes) so BOTH Set I and Set II meet attribute reqs, then re-simulate."""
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
    if not _check_ws1_attrs_ok(repaired, bp, items, jewels, disc_nodes, eff_nodes, geom):
        return None
    return repaired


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
        per_lv = {"Worldcutter": 18.0, "Cyclone": 5.5, "Sandblast": 4.5, "Infernal Cry": 3.5}.get(sk, 2.0)
        return per_lv * jewel.level_bonus
    if isinstance(jewel, je.FromNothingJewel):
        if not disc_nodes:
            return -10.0
        # Opportunity cost ~5.0 per trimmed leaf node
        return sum(_score_maa_passive_node(n, eff_nodes, has_blood_magic=has_blood_magic) - 5.0 for n in disc_nodes)
    if isinstance(jewel, je.ControlledMetamorphosisJewel):
        if not disc_nodes:
            return -10.0
        res_tax = abs(jewel.all_ele_res_penalty) * 0.25
        return (
            sum(_score_maa_passive_node(n, eff_nodes, has_blood_magic=has_blood_magic) - 5.0 for n in disc_nodes)
            - res_tax
        )
    if isinstance(jewel, je.MegalomaniacJewel):
        meval = je.evaluate_megalomaniac(jewel, alloc_set, geom, amulet_anoint=amulet_anoint_nid)
        return sum(
            _score_maa_passive_node(nid, eff_nodes, has_blood_magic=has_blood_magic) for nid in meval.newly_granted_nids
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
    # Stat-bearing jewels (StandardRare, TimeLost, AgainstTheDarkness, HeartOfTheWell)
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
        ae = je.evaluate_against_the_darkness(jewel, alloc_set, geom)
        for k, v in ae.stat_totals.items():
            v4._apply_jewel_stat_delta(st_acc, ex_acc, k, v)
    elif isinstance(jewel, je.TimeLostJewel):

        def _ns(nid: str) -> dict[str, float]:
            s1, _ = v4.parse_v3_passive_stats([nid], eff_nodes, is_dw=False)
            return {k: v for k, v in s1.items() if abs(v) > 1e-9}

        te = je.evaluate_time_lost_effects(jewel, alloc_set, geom, _ns)
        for k, v in te.total_stat_deltas.items():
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
        + ex_acc.get("instant_leech_pct", 0.0) * (0.45 if has_blood_magic else 0.1)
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
    """Generate deterministic, PoE2DB-verified, tier-budget-compliant candidates across all 9 jewel families for `socket_nid`."""
    budget = je.TIER_JEWEL_BUDGETS[tier]
    dump_stats = frozenset({"less_mana"}) if has_blood_magic else frozenset()
    raw_cands: list[tuple[je.Jewel, tuple[str, ...]]] = []

    def _add_if_legal(jw: je.Jewel, disc: tuple[str, ...] = ()) -> None:
        if isinstance(jw, je.StandardRareJewel) and v4.validate_standard_rare_jewel_poe2db(jw):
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

    # 1. Standard Rare Jewels (Ruby & Emerald; exact PoE2DB ranges & PoE2DB-derived roll quality)
    def _rmod(base_t: str, skey: str, val: float, atype: str) -> je.RareJewelMod:
        return je.RareJewelMod(skey, val, atype, v4.compute_rare_mod_roll_quality(base_t, skey, val))

    if tier == "early":
        _add_if_legal(
            je.StandardRareJewel(
                "Ruby",
                socket_nid,
                (
                    _rmod("Ruby", "max_rage", 1.0, "prefix"),
                    _rmod("Ruby", "inc_empowered", 15.0, "prefix"),
                    _rmod("Ruby", "inc_crit_dmg", 15.0, "suffix"),
                ),
            )
        )
        _add_if_legal(
            je.StandardRareJewel(
                "Ruby",
                socket_nid,
                (
                    _rmod("Ruby", "max_rage", 2.0, "prefix"),
                    _rmod("Ruby", "inc_melee", 10.0, "prefix"),
                    _rmod("Ruby", "inc_crit_dmg", 14.0, "suffix"),
                ),
            )
        )
        _add_if_legal(
            je.StandardRareJewel(
                "Emerald",
                socket_nid,
                (
                    _rmod("Emerald", "inc_attack", 11.0, "prefix"),
                    _rmod("Emerald", "inc_as", 3.0, "suffix"),
                    _rmod("Emerald", "inc_crit_dmg", 15.0, "suffix"),
                ),
            )
        )
    else:
        mr_v = 1.0 if tier == "mid" else 2.0
        emp_v = 15.0 if tier == "mid" else (17.0 if tier == "late" else 18.0)
        cdb_v = 16.0 if tier == "mid" else (17.0 if tier == "late" else 18.0)
        as_v = 3.0 if tier == "mid" else 4.0
        sw_v = 11.0 if tier == "mid" else 12.0
        ll_v = 10.0 if tier == "mid" else 12.0
        wcdr_v = 10.0 if tier == "mid" else 12.0
        _add_if_legal(
            je.StandardRareJewel(
                "Ruby",
                socket_nid,
                (
                    _rmod("Ruby", "max_rage", mr_v, "prefix"),
                    _rmod("Ruby", "inc_empowered", emp_v, "prefix"),
                    _rmod("Ruby", "inc_crit_dmg", cdb_v, "suffix"),
                    _rmod("Ruby", "rage_on_melee_hit", 1.0, "suffix"),
                ),
            )
        )
        _add_if_legal(
            je.StandardRareJewel(
                "Ruby",
                socket_nid,
                (
                    _rmod("Ruby", "max_rage", 2.0, "prefix"),
                    _rmod("Ruby", "inc_sword", sw_v, "prefix"),
                    _rmod("Ruby", "inc_crit_dmg", cdb_v, "suffix"),
                    _rmod("Ruby", "warcry_cdr", wcdr_v, "suffix"),
                ),
            )
        )
        _add_if_legal(
            je.StandardRareJewel(
                "Ruby",
                socket_nid,
                (
                    _rmod("Ruby", "max_rage", mr_v, "prefix"),
                    _rmod("Ruby", "inc_empowered", emp_v, "prefix"),
                    _rmod("Ruby", "inc_life_leeched", ll_v, "suffix"),
                    _rmod("Ruby", "rage_on_melee_hit", 1.0, "suffix"),
                ),
            )
        )
        _add_if_legal(
            je.StandardRareJewel(
                "Emerald",
                socket_nid,
                (
                    _rmod("Emerald", "inc_attack", 11.0 if tier == "mid" else 12.0, "prefix"),
                    _rmod("Emerald", "inc_acc", 8.0 if tier == "mid" else 9.0, "prefix"),
                    _rmod("Emerald", "inc_as", as_v, "suffix"),
                    _rmod("Emerald", "inc_crit_dmg", cdb_v, "suffix"),
                ),
            )
        )

    # 2. Prism of Belief (Worldcutter +1/+2/+3, Cyclone +1/+2, Sandblast +1/+2)
    for sk_nm in ("Worldcutter", "Cyclone", "Sandblast"):
        for lv_b in (1, 2, 3):
            _add_if_legal(je.PrismOfBeliefJewel(sk_nm, lv_b, socket_nid))

    # 3. Time-Lost Jewels (Ruby, Emerald, Diamond; Small / Greater / Grand with honest -25% small penalty)
    tl_eff = 18.0 if tier == "early" else (20.0 if tier == "mid" else (22.0 if tier == "late" else 24.0))
    tl_cdb = 7.0 if tier == "early" else (8.0 if tier == "mid" else 9.0)
    tl_imp = 2.0 if tier == "early" else 3.0
    tl_emp = 2.0 if tier == "early" else 3.0
    tl_as = 1.0 if tier in ("early", "mid") else 2.0
    desc_life = je.TimeLostGrant(
        "pct_life",
        1.0,
        "prefix",
        "notable",
        name="Lightless",
        mod_family="AbyssRadiusJewelMod",
        description_match="1% increased maximum Life",
    )
    for rad in ("small", "medium", "large"):
        # Time-Lost Ruby & Emerald: include affordable <= 2 Div 2-mod Small candidates so Time-Lost competes in Early!
        if rad == "small":
            _add_if_legal(
                je.TimeLostJewel(
                    "Emerald",
                    socket_nid,
                    radius_tier="small",
                    small_grants=(
                        je.TimeLostGrant(
                            "impale_magnitude_pct",
                            tl_imp,
                            "prefix",
                            "small",
                            name="Shanking",
                            mod_family="ImpaleEffect",
                        ),
                        je.TimeLostGrant(
                            "inc_attack", 2.0, "prefix", "small", name="Combat", mod_family="AttackDamage"
                        ),
                    ),
                )
            )
            _add_if_legal(
                je.TimeLostJewel(
                    "Emerald",
                    socket_nid,
                    radius_tier="small",
                    small_grants=(
                        je.TimeLostGrant(
                            "impale_magnitude_pct",
                            tl_imp,
                            "prefix",
                            "small",
                            name="Shanking",
                            mod_family="ImpaleEffect",
                        ),
                    ),
                    notable_grants=(
                        je.TimeLostGrant(
                            "inc_crit_dmg",
                            tl_cdb,
                            "suffix",
                            "notable",
                            name="of Potency",
                            mod_family="CriticalStrikeMultiplier",
                        ),
                    ),
                )
            )
            _add_if_legal(
                je.TimeLostJewel(
                    "Ruby",
                    socket_nid,
                    radius_tier="small",
                    small_grants=(
                        je.TimeLostGrant(
                            "inc_melee", 2.0, "prefix", "small", name="Clashing", mod_family="MeleeDamage"
                        ),
                    ),
                    notable_grants=(
                        je.TimeLostGrant(
                            "inc_crit_dmg",
                            tl_cdb,
                            "suffix",
                            "notable",
                            name="of Potency",
                            mod_family="CriticalStrikeMultiplier",
                        ),
                    ),
                )
            )
            _add_if_legal(
                je.TimeLostJewel(
                    "Ruby",
                    socket_nid,
                    radius_tier="small",
                    notable_effect_pct=tl_eff,
                    notable_grants=(
                        je.TimeLostGrant("max_rage", 1.0, "prefix", "notable", name="Angry", mod_family="MaximumRage"),
                        je.TimeLostGrant(
                            "inc_crit_dmg",
                            tl_cdb,
                            "suffix",
                            "notable",
                            name="of Potency",
                            mod_family="CriticalStrikeMultiplier",
                        ),
                    ),
                    small_grants=(
                        je.TimeLostGrant(
                            "inc_empowered",
                            tl_emp,
                            "prefix",
                            "small",
                            name="Empowering",
                            mod_family="ExertedAttackDamage",
                        ),
                    ),
                )
            )
            _add_if_legal(
                je.TimeLostJewel(
                    "Emerald",
                    socket_nid,
                    radius_tier="small",
                    small_effect_pct=tl_eff,
                    small_grants=(
                        je.TimeLostGrant(
                            "impale_magnitude_pct",
                            tl_imp,
                            "prefix",
                            "small",
                            name="Shanking",
                            mod_family="ImpaleEffect",
                        ),
                        je.TimeLostGrant(
                            "inc_attack", 2.0, "prefix", "small", name="Combat", mod_family="AttackDamage"
                        ),
                    ),
                    notable_grants=(
                        je.TimeLostGrant(
                            "inc_crit_dmg",
                            tl_cdb,
                            "suffix",
                            "notable",
                            name="of Potency",
                            mod_family="CriticalStrikeMultiplier",
                        ),
                    ),
                )
            )
        else:
            # Medium (Greater) or Large (Grand): 1 prefix is radius upgrade, leaving 1P + 2S!
            _add_if_legal(
                je.TimeLostJewel(
                    "Ruby",
                    socket_nid,
                    radius_tier=rad,  # type: ignore[arg-type]
                    small_effect_pct=(tl_eff if rad == "medium" else 0.0),
                    notable_effect_pct=tl_eff,
                    notable_grants=(
                        je.TimeLostGrant("max_rage", 1.0, "prefix", "notable", name="Angry", mod_family="MaximumRage"),
                    ),
                )
            )
            _add_if_legal(
                je.TimeLostJewel(
                    "Ruby",
                    socket_nid,
                    radius_tier=rad,  # type: ignore[arg-type]
                    notable_effect_pct=tl_eff,
                    notable_grants=(
                        je.TimeLostGrant("max_rage", 1.0, "prefix", "notable", name="Angry", mod_family="MaximumRage"),
                        je.TimeLostGrant(
                            "inc_crit_dmg",
                            tl_cdb,
                            "suffix",
                            "notable",
                            name="of Potency",
                            mod_family="CriticalStrikeMultiplier",
                        ),
                    ),
                )
            )
            _add_if_legal(
                je.TimeLostJewel(
                    "Emerald",
                    socket_nid,
                    radius_tier=rad,  # type: ignore[arg-type]
                    small_effect_pct=(tl_eff if rad == "medium" else 0.0),
                    notable_effect_pct=tl_eff,
                    small_grants=(
                        je.TimeLostGrant(
                            "impale_magnitude_pct",
                            tl_imp,
                            "prefix",
                            "small",
                            name="Shanking",
                            mod_family="ImpaleEffect",
                        ),
                    ),
                )
            )
            _add_if_legal(
                je.TimeLostJewel(
                    "Emerald",
                    socket_nid,
                    radius_tier=rad,  # type: ignore[arg-type]
                    notable_effect_pct=tl_eff,
                    small_grants=(
                        je.TimeLostGrant(
                            "impale_magnitude_pct",
                            tl_imp,
                            "prefix",
                            "small",
                            name="Shanking",
                            mod_family="ImpaleEffect",
                        ),
                    ),
                    notable_grants=(
                        je.TimeLostGrant(
                            "attack_speed",
                            tl_as,
                            "suffix",
                            "notable",
                            name="of Alacrity",
                            mod_family="IncreasedAttackSpeed",
                        ),
                    ),
                )
            )
            if tier in ("late", "chase"):
                _add_if_legal(
                    je.TimeLostJewel(
                        "Diamond",
                        socket_nid,
                        radius_tier=rad,  # type: ignore[arg-type]
                        small_effect_pct=(tl_eff if rad == "medium" else 0.0),
                        notable_effect_pct=tl_eff,
                        desecrated_mod=desc_life,
                    )
                )

    # 4. Against the Darkness (Small 840.0 radius around socket_nid)
    atd_pairs = [
        (("small_flat_life", 8.0), ("small_chaos_res", 3.0)),
        (("notable_extra_fire", 3.0 if tier == "mid" else 4.0), ("small_flat_life", 8.0)),
        (("notable_extra_chaos", 3.0 if tier == "mid" else 4.0), ("small_flat_life", 8.0)),
        (("notable_extra_fire", 4.0), ("notable_pct_str", 3.0)),
        (("notable_extra_fire", 4.0), ("notable_max_fire_res", 1.0)),
        (("notable_extra_fire", 4.0), ("notable_extra_chaos", 4.0)),
        (("notable_extra_fire", 4.0), ("notable_extra_cold", 4.0)),
        (("notable_extra_fire", 4.0), ("notable_spirit", 8.0)),
    ]
    for (k1, v1), (k2, v2) in atd_pairs:
        _add_if_legal(
            je.AgainstTheDarknessJewel(
                socket_nid,
                (je.AgainstTheDarknessModRoll(k1, v1), je.AgainstTheDarknessModRoll(k2, v2)),
            )
        )

    # 5. Heart of the Well (2P + 2S Desecrated combinations across Early/Mid/Late/Chase budgets)
    hotw_templates = [
        # Budget (0-1 BiS): fits Early/Mid!
        (
            (("armour_body_armour", 55.0), ("aggravate_bleeding_chance", 8.0)),
            (("life_regen_rate", 10.0), ("bleed_chance", 8.0)),
        ),
        (
            (("attack_speed_presence", 7.0), ("armour_body_armour", 55.0)),
            (("life_regen_rate", 10.0), ("damaging_ailments_faster", 4.0)),
        ),
        # Mid-High (2 BiS): fits Mid/Late!
        (
            (("attack_speed_presence", 7.0), ("armour_body_armour", 55.0)),
            (("crit_damage_bonus", 10.0), ("life_regen_rate", 10.0)),
        ),
        (
            (("extra_fire", 13.0), ("armour_body_armour", 55.0)),
            (("crit_damage_bonus", 10.0), ("damaging_ailments_faster", 4.0)),
        ),
        # Late (3 BiS): fits Late!
        (
            (("attack_speed_presence", 8.0), ("extra_fire", 14.0)),
            (("crit_damage_bonus", 11.0), ("life_regen_rate", 11.0)),
        ),
        (
            (("attack_speed_presence", 8.0), ("instant_leech", 14.0)),
            (("crit_damage_bonus", 12.0), ("damaging_ailments_faster", 4.0)),
        ),
        # Chase (4 BiS T1): fits Chase!
        (
            (("attack_speed_presence", 8.0), ("extra_fire", 15.0)),
            (("crit_damage_bonus", 12.0), ("attack_speed", 3.0)),
        ),
        (
            (("attack_speed_presence", 8.0), ("skill_speed", 8.0)),
            (("crit_damage_bonus", 12.0), ("attack_speed", 3.0)),
        ),
        (
            (("extra_fire", 15.0), ("extra_chaos", 13.0)),
            (("crit_damage_bonus", 12.0), ("attack_speed", 3.0)),
        ),
        (
            (("attack_speed_presence", 8.0), ("extra_fire", 15.0)),
            (("crit_damage_bonus", 12.0), ("rage_on_melee_hit", 1.0)),
        ),
    ]
    for prefs, sufs in hotw_templates:
        _add_if_legal(
            je.HeartOfTheWellJewel(
                socket_nid,
                prefixes=tuple(je.HeartOfTheWellModRoll(k, v) for k, v in prefs),
                suffixes=tuple(je.HeartOfTheWellModRoll(k, v) for k, v in sufs),
            )
        )

    # 6. Megalomaniac (2- and 3-notable combinations ranked from unallocated anointable MAA notables!)
    anoint_pool: list[tuple[float, str, str]] = []
    for nid, nobj in geom.anointable_notables.items():
        if nid in alloc_set or (amulet_anoint_nid and nid == amulet_anoint_nid):
            continue
        nst, _ = v4.parse_v3_passive_stats([nid], eff_nodes)
        if has_blood_magic and nst.get("chaos_res", 0.0) < 0.0 and raw_chaos_margin + nst["chaos_res"] < 0.0:
            continue
        if min(nst.get("fire_res", 0.0), nst.get("cold_res", 0.0), nst.get("light_res", 0.0)) < 0.0 and (
            raw_ele_margin + min(nst.get("fire_res", 0.0), nst.get("cold_res", 0.0), nst.get("light_res", 0.0)) < 0.0
        ):
            continue
        sc = _score_maa_passive_node(nid, eff_nodes, has_blood_magic=has_blood_magic)
        if sc >= 8.0:
            anoint_pool.append((sc, nid, str(nobj["name"])))
    anoint_pool.sort(key=lambda x: (-x[0], int(x[1])))
    top_nids = [nid for _, nid, _ in anoint_pool[:12]]
    # Also include high-value budget/off-meta notables (not in MAA_META_NOTABLES) so Early/Mid find cheap legal Megalomaniacs!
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

    # 7. Flesh Crucible (ONLY genuinely modeled keystones; real Blood Magic less_mana dump-stat arbitrage!)
    fc_pen_types: tuple[str, ...] = ("less_mana", "less_defences") if has_blood_magic else ("less_defences", "less_ms")
    for ks_nm in ("Iron Reflexes", "Glancing Blows"):
        for pt in fc_pen_types:
            _add_if_legal(
                je.FleshCrucibleJewel(
                    ks_nm,
                    pt,  # type: ignore[arg-type]
                    15.0 if tier in ("early", "mid") else 10.0,
                    socket_nid,
                )
            )

    # 8 & 9. Disconnected passive jewels: From Nothing & Controlled Metamorphosis!
    eff_max_disc = min(max_disconnected_picks, max_droppable_leaves) if allow_disconnected else 0
    if eff_max_disc >= 1:
        # 8. From Nothing: rank ALL 38 keystones by best unallocated nodes in Small (840.0) radius
        fn_ranked: list[tuple[float, str, tuple[str, ...]]] = []
        for ks_nm in sorted(geom.keystone_name_to_nid):
            jw_fn = je.FromNothingJewel(ks_nm, socket_nid)
            if not je.is_jewel_legal_for_tier(
                jw_fn,
                tier,
                geom=geom,
                meta_keystones=v4.MAA_META_KEYSTONES,
            ):
                continue
            cand_nodes = [
                nid
                for nid in sorted(geom.from_nothing_allocatable(ks_nm), key=int)
                if nid not in alloc_set and (amulet_anoint_nid is None or nid != amulet_anoint_nid)
            ]
            scored_n = sorted(
                ((_score_maa_passive_node(nid, eff_nodes, has_blood_magic=has_blood_magic), nid) for nid in cand_nodes),
                key=lambda x: (-x[0], int(x[1])),
            )
            good_picks = [(sc, nid) for sc, nid in scored_n if sc > 7.5][:eff_max_disc]
            if good_picks:
                tot_sc = sum(sc - 5.0 for sc, _ in good_picks)
                fn_ranked.append((tot_sc, ks_nm, tuple(nid for _, nid in good_picks)))
            # Force-preserve any legal From Nothing jewel covering required prior_disconnected_nodes!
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

        # 9. Controlled Metamorphosis: scan all 8 annular rings around socket_nid with res-legal penalties!
        cm_pens = [p for p in (-18.0, -14.0, -10.0, -7.0, -5.0) if raw_ele_margin + p >= 0.0]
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
                        (_score_maa_passive_node(nid, eff_nodes, has_blood_magic=has_blood_magic), nid)
                        for nid in ring_nodes
                    ),
                    key=lambda x: (-x[0], int(x[1])),
                )
                good_picks = [(sc, nid) for sc, nid in scored_n if sc > 7.5][:eff_max_disc]
                req_in_ring = (
                    sorted(required_disconnected_nodes & set(ring_nodes), key=int)
                    if required_disconnected_nodes
                    else []
                )
                if not good_picks and not req_in_ring:
                    continue
                for pen in cm_pens:
                    jw_cm = je.ControlledMetamorphosisJewel(r_nm, socket_nid, all_ele_res_penalty=pen)
                    if je.is_jewel_legal_for_tier(jw_cm, tier, geom=geom):
                        if good_picks:
                            tot_sc = sum(sc - 5.0 for sc, _ in good_picks) - abs(pen) * 0.25
                            cm_ranked.append((tot_sc, r_nm, pen, tuple(nid for _, nid in good_picks)))
                        if req_in_ring and len(req_in_ring) <= eff_max_disc:
                            _add_if_legal(jw_cm, tuple(req_in_ring))
                            extra_good = [nid for _, nid in good_picks if nid not in req_in_ring]
                            for extra_k in range(1, min(len(extra_good), eff_max_disc - len(req_in_ring)) + 1):
                                _add_if_legal(jw_cm, tuple(sorted(req_in_ring + extra_good[:extra_k], key=int)))
                        break  # pick cheapest legal res penalty that still fits res margin!
            cm_ranked.sort(key=lambda x: (-x[0], x[1]))
            for _, r_nm, pen, picks in cm_ranked[:4]:
                for k_cnt in range(1, len(picks) + 1):
                    _add_if_legal(
                        je.ControlledMetamorphosisJewel(r_nm, socket_nid, all_ele_res_penalty=pen),
                        tuple(sorted(picks[:k_cnt], key=int)),
                    )

    # Deduplicate, price, proxy-score, and select diverse top `beam_width` (guaranteeing representation from EVERY family!)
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
            jw,
            disc,
            alloc_set,
            eff_nodes,
            geom,
            has_blood_magic=has_blood_magic,
            amulet_anoint_nid=amulet_anoint_nid,
        )
        scored_by_fam.setdefault(jw.family, []).append(_JewelCandidate(jw, disc, price, psc))

    out: list[_JewelCandidate] = []
    out_ids: set[int] = set()

    def _keep(c: _JewelCandidate) -> None:
        if id(c) not in out_ids:
            out_ids.add(id(c))
            out.append(c)

    # Guarantee top 1 per family, then fill remaining slots by proxy_score
    for fam in sorted(scored_by_fam):
        scored_by_fam[fam].sort(key=lambda c: (-c.proxy_score, c.price_div))
        _keep(scored_by_fam[fam][0])
    all_rem = [c for fam, lst in scored_by_fam.items() for c in lst[1:]]
    all_rem.sort(key=lambda c: (-c.proxy_score, c.price_div))
    for c in all_rem:
        if len(out) >= max(beam_width, len(scored_by_fam)):
            break
        _keep(c)
    # Never prune away legal candidates covering required prior_disconnected_nodes!
    if required_disconnected_nodes:
        by_req_cov: dict[tuple[str, frozenset[str]], list[_JewelCandidate]] = {}
        for fam, lst in scored_by_fam.items():
            for c in lst:
                cov = frozenset(c.disconnected_nodes) & required_disconnected_nodes
                if cov:
                    by_req_cov.setdefault((fam, cov), []).append(c)
        for grp in by_req_cov.values():
            best_by_proxy = min(grp, key=lambda c: (-c.proxy_score, c.price_div))
            cheapest = min(grp, key=lambda c: (c.price_div, -c.proxy_score))
            _keep(best_by_proxy)
            _keep(cheapest)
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
    """
    Deterministically optimize MAA Sword jewel loadouts across all 9 PoE2 1.0 jewel families under exact
    `(x, y)` geometry (`x0.84`), market-price tier caps, and ALL MAA hard acceptance gates.

    Preserves monotonic `prior_stage_nodes` (Stages 2-9) when trimming leaves for disconnected `From Nothing` /
    `Controlled Metamorphosis` allocations; pass `prior_stage_nodes=None` for Stage 10 Chase respec.
    NEVER bypasses hard acceptance gates — raises `RuntimeError` if no legal loadout exists!
    """
    geom = je.get_default_geometry()
    budget = je.TIER_JEWEL_BUDGETS.get(tier)
    if budget is None:
        raise ValueError(f"Unknown MAA tier {tier!r}; expected one of {sorted(je.TIER_JEWEL_BUDGETS)}")

    _START_MAP = {**v4.v2sim.CLASS_START_NODE, "Monk": "44683"}
    root_node = "47175" if bp.pathfinder_warrior_start else _START_MAP[bp.class_name]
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
    ele_res_pen = 45.0 if tier == "early" else 40.0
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
        if am_it is not None:
            lit_an = (am_it.anoint_name or "").strip()
            eff_anoint_nid = geom.resolve_anointable_notable_nid(lit_an) if lit_an else None
        else:
            eff_anoint_nid = bp.anoint_node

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
    # Count how many leaves can be safely trimmed without breaking monotonicity or protected nodes
    max_droppable = 0
    for k_try in range(1, max_disconnected_picks + 1):
        if _trim_leaves_for_disconnected(alloc_base, k_try, root_node, tg, protected) is not None:
            max_droppable = k_try
        else:
            break

    if prior_disc_req:
        req_sorted = sorted(prior_disc_req, key=int)
        if not allow_disconnected:
            raise RuntimeError(
                f"Required prior_disconnected_nodes {req_sorted} are unreachable for tier={tier!r} "
                f"because allow_disconnected=False"
            )
        if len(prior_disc_req) > min(max_disconnected_picks, max_droppable):
            raise RuntimeError(
                f"Required prior_disconnected_nodes {req_sorted} ({len(prior_disc_req)} nodes) exceed "
                f"available disconnected budget (max_disconnected_picks={max_disconnected_picks}, "
                f"max_droppable_leaves={max_droppable}) for tier={tier!r}"
            )

    per_socket_cands: list[list[_JewelCandidate]] = [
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
        covered_by_any = {n for cands in per_socket_cands for c in cands for n in c.disconnected_nodes}
        unreachable = sorted(prior_disc_req - covered_by_any, key=int)
        if unreachable:
            raise RuntimeError(
                f"Required prior_disconnected_nodes {unreachable} are unreachable by any tier-legal "
                f"jewel candidate for tier={tier!r} across sockets {sockets}"
            )

    cheapest_rares = [
        min(
            (c for c in cands if c.jewel.family == "standard_rare"),
            key=lambda c: (c.price_div, -c.proxy_score),
            default=cands[0],
        )
        for cands in per_socket_cands
    ]

    # Build top-ranked multi-socket combinations (respecting Limit: 1, total budget, & disjoint disconnected picks)
    combo_queue: list[tuple[float, float, tuple[_JewelCandidate, ...]]] = []
    # Keep top candidates per socket for cartesian beam search (bounded cleanly for 2 or 3 sockets),
    # while ALWAYS preserving candidates that cover required prior_disconnected_nodes!
    k_comb = 6 if len(sockets) <= 2 else 4
    beam_lists: list[list[_JewelCandidate]] = []
    for idx_s, cands in enumerate(per_socket_cands):
        sub_b = list(cands[:k_comb])
        if prior_disc_req:
            seen_b = {id(c) for c in sub_b}
            for c in cands[k_comb:]:
                if (set(c.disconnected_nodes) & prior_disc_req) and id(c) not in seen_b:
                    sub_b.append(c)
                    seen_b.add(id(c))
            if id(cheapest_rares[idx_s]) not in seen_b:
                sub_b.append(cheapest_rares[idx_s])
        beam_lists.append(sub_b)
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
        if len(disc_union) > max_droppable:
            continue
        if prior_disc_req and not prior_disc_req.issubset(set(disc_union)):
            continue
        tot_proxy = sum(c.proxy_score for c in combo)
        combo_queue.append((tot_proxy, -tot_p, combo))

    seen_combo_keys: set[tuple[str, ...]] = set()
    ordered_combos: list[tuple[_JewelCandidate, ...]] = []
    _SOCKET_SENSITIVE_FAMS = frozenset({"time_lost", "against_the_darkness", "controlled_metamorphosis"})

    def _canonical_combo_key(combo: tuple[_JewelCandidate, ...]) -> tuple[str, ...]:
        parts: list[str] = []
        for c in combo:
            d_ser = v4.serialize_jewel(c.jewel)
            if c.jewel.family not in _SOCKET_SENSITIVE_FAMS:
                d_ser = {k: v for k, v in d_ser.items() if k != "socket_nid"}
            parts.append(json.dumps(d_ser, sort_keys=True) + "|" + ",".join(c.disconnected_nodes))
        return tuple(sorted(parts))

    def _enqueue_combo(combo: tuple[_JewelCandidate, ...]) -> None:
        ck = _canonical_combo_key(combo)
        if ck not in seen_combo_keys:
            seen_combo_keys.add(ck)
            ordered_combos.append(combo)

    combo_queue.sort(key=lambda x: (-x[0], -x[1]))
    eff_max_evals = max_evals if max_evals is not None else (16 if len(sockets) <= 2 else 18)
    # Reserve 1 slot for the safe all-Rare baseline when no disconnected prior nodes are required!
    rare_baseline = tuple(cheapest_rares)
    include_rare_baseline = (not prior_disc_req) and (
        round(sum(c.price_div for c in rare_baseline), 2) <= budget.max_total_div
    )
    q_cap = max(1, eff_max_evals - 1) if include_rare_baseline else eff_max_evals
    for _, _, combo in combo_queue:
        if len(ordered_combos) >= q_cap:
            break
        _enqueue_combo(combo)
    if include_rare_baseline:
        _enqueue_combo(rare_baseline)
    for _, _, combo in combo_queue:
        if len(ordered_combos) >= eff_max_evals:
            break
        _enqueue_combo(combo)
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
            _enqueue_combo(combo)

    if prior_disc_req and not ordered_combos:
        raise RuntimeError(
            f"Required prior_disconnected_nodes {sorted(prior_disc_req, key=int)} could not be jointly covered "
            f"within tier={tier!r} budget ({budget.max_total_div} Div) and Limit: 1 across sockets {sockets}"
        )

    best_score = -1e18
    best_payload: (
        tuple[tuple[je.Jewel, ...], tuple[str, ...], tuple[str, ...], dict, float, tuple[float, ...]] | None
    ) = None
    family_best: dict[str, dict[str, object]] = {}
    evaluated = 0
    reject_counts: dict[str, int] = {"sim_exc": 0, "ws1_attr": 0, "sustain": 0, "spirit": 0}
    sample_exc: str = ""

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

        # Repair shared travel attributes if default Set II allocation left Set I short (e.g. Chase Untouchable -5 Dex)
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

        # Hard acceptance gates — NEVER bypassed!
        sd = res["offense"]["sustain_detail"]
        if not sd.get("sustain_ok", False):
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
        req_note = f", required prior_disconnected_nodes={sorted(prior_disc_req, key=int)}" if prior_disc_req else ""
        exc_note = f", sample_exc={sample_exc!r}" if sample_exc else ""
        raise RuntimeError(
            f"No legal MAA jewel loadout satisfied all hard acceptance gates for tier={tier!r} "
            f"(evaluated {evaluated} candidates across {len(sockets)} sockets, rejects={reject_counts}{exc_note}{req_note})"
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


def main():
    t0 = time.time()
    build_ver = get_build_manifest("maa_sword_zh_tw").version
    bps = v4.get_v3_blueprints()
    maa_v6 = next(b for b in bps if b.key == "master_at_arms_blood_sand_sword")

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
        karui_lesson="kaom",
    )

    early_items = v4s.build_maa_tier_items("early", use_cloak=True, use_soul_tether=False)
    mid_items = v4s.build_maa_tier_items("mid", use_cloak=True, use_soul_tether=False)
    late_items = v4s.build_maa_tier_items("late", use_cloak=True, use_soul_tether=False)
    chase_items = v4s.build_maa_tier_items("chase", use_cloak=True, use_soul_tether=False)

    def _clean_dead_proj_branches(
        alloc_list: list[str], root_n: str, tg_obj: v4.TreeGraph, tier_k: str, its_list, bp_obj
    ) -> list[str]:
        """Minor 2 fix: remove dead Projectile-only 1-2 node branches (e.g. 13081+44605 Remorseless) and replace with best Melee/Crit/AS/Life nodes."""
        cur = set(alloc_list)
        for bad_br in ({"13081", "44605"}, {"13081"}):
            if bad_br.issubset(cur):
                test = cur - bad_br
                if verify_connected(test, root_n, tg_obj.adj):
                    need = len(bad_br)
                    for _ in range(need):
                        front = sorted(
                            {
                                nb
                                for u in (test | {root_n})
                                for nb in tg_obj.adj.get(u, ())
                                if nb not in test
                                and nb != root_n
                                and nb not in bad_br
                                and not tg_obj.eff_nodes[nb].get("isJewelSocket")
                                and not tg_obj.eff_nodes[nb].get("isKeystone")
                                and not tg_obj.eff_nodes[nb].get("ascendancyId")
                                and "projectile" not in " ".join(tg_obj.eff_nodes[nb].get("stats", [])).lower()
                                and any(
                                    k in " ".join(tg_obj.eff_nodes[nb].get("stats", [])).lower()
                                    for k in (
                                        "critical",
                                        "attack speed",
                                        "skill speed",
                                        "physical",
                                        "melee",
                                        "two handed",
                                        "sword",
                                        "life",
                                        "armour",
                                    )
                                )
                            },
                            key=int,
                        )
                        best_add, best_dps = None, -1.0
                        for add in front[:15]:
                            cand_alloc = sorted(test | {add}, key=int)
                            rc = v4.simulate_v3_build_tier(
                                bp_obj, tier_k, fixed_alloc_nodes=cand_alloc, items_override=its_list
                            )
                            d_val = rc["offense"]["exp"]["steady_state_dps"]
                            if d_val > best_dps:
                                best_dps, best_add = d_val, add
                        if best_add is not None:
                            print(
                                f"   [{tier_k}] Replaced dead Projectile branch {sorted(bad_br)} -> +{best_add} ({tg_obj.eff_nodes[best_add].get('name')})",
                                flush=True,
                            )
                            test.add(best_add)
                    if len(test) == len(cur):
                        cur = test
        return sorted(cur, key=int)

    # 1. Optimize Late (Lv92) fresh with Cloak of Flame + Deafening Cries Set II (0 mid-boss swaps!)
    print(
        f"1. Optimizing MAA v{build_ver} Late (Lv92, Cloak + Malice + Atalui + Deafening Cries Set II)...", flush=True
    )
    res_late_tmp = v4.simulate_v3_build_tier(maa_v7_base, "late", items_override=late_items)
    tg = v4.TreeGraph(
        "Duelist", ascendancy_id="Duelist1", asc_nodes=maa_v7_base.asc_nodes, roots=[res_late_tmp["root_node"]]
    )
    late_alloc = _clean_dead_proj_branches(
        res_late_tmp["alloc_nodes"], res_late_tmp["root_node"], tg, "late", late_items, maa_v7_base
    )
    ws2_late = pick_leaf_ws2_6(
        late_alloc, res_late_tmp["root_node"], tg, set(res_late_tmp["alloc_jewel_sockets"]), set(v4.MAA_WS2_DEAFENING_6)
    )
    ws1_late = find_connected_ws1_clear_6(
        set(late_alloc) - set(ws2_late), set(late_alloc), res_late_tmp["root_node"], tg
    )
    res_late = v4.simulate_v3_build_tier(
        maa_v7_base,
        "late",
        fixed_alloc_nodes=late_alloc,
        ws2_nodes_override=ws2_late,
        ws1_nodes_override=ws1_late,
        items_override=late_items,
    )

    # 2. Optimize Chase (Lv96) fresh with same Jewel Sockets + Deafening Cries Set II!
    print(
        f"2. Optimizing MAA v{build_ver} Chase (Lv96, 87/100 Sp, Cloak + Malice + Rakiata + Deafening Cries Set II)...",
        flush=True,
    )
    res_chase_tmp = v4.simulate_v3_build_tier(
        maa_v7_base,
        "chase",
        fixed_jewel_sockets=res_late["alloc_jewel_sockets"],
        items_override=chase_items,
    )
    root_ch = res_chase_tmp["root_node"]
    chase_alloc = _clean_dead_proj_branches(
        res_chase_tmp["alloc_nodes"], root_ch, tg, "chase", chase_items, maa_v7_base
    )
    ws2_chase = pick_leaf_ws2_6(
        chase_alloc, root_ch, tg, set(res_chase_tmp["alloc_jewel_sockets"]), set(v4.MAA_WS2_DEAFENING_6)
    )
    ws1_chase = find_connected_ws1_clear_6(set(chase_alloc) - set(ws2_chase), set(chase_alloc), root_ch, tg)
    res_chase = v4.simulate_v3_build_tier(
        maa_v7_base,
        "chase",
        fixed_alloc_nodes=chase_alloc,
        ws2_nodes_override=ws2_chase,
        ws1_nodes_override=ws1_chase,
        items_override=chase_items,
    )

    # 3. Run honest sensitivity checks on Late & Chase:
    #    - Malice vs Conviction (Lucky Phys) on continuous steady_state_dps & Strike-only Impale floor
    #    - Kaom's Lesson (+30% global AR/EV/ES) vs Rakiata's Lesson (15% Armour -> Ele)
    #    - Chase CC2 (1.0m / 1.25m / 1.50m / 1.80m) vs Chase Atalui (distance-independent!)
    print(
        "3. Running sensitivity matrix (Malice vs Conviction, Kaom vs Rakiata Lesson, Chase CC2 vs Atalui)...",
        flush=True,
    )
    sens = {}
    for lbl, bp_mod, t_key, base_r, its in [
        ("late_kaom_malice", maa_v7_base, "late", res_late, late_items),
        ("late_rakiata_lesson", dataclasses.replace(maa_v7_base, karui_lesson="rakiata"), "late", res_late, late_items),
        (
            "late_conviction",
            dataclasses.replace(
                maa_v7_base,
                asc_nodes=[
                    "34463",
                    "50042",
                    "13437",
                    "32805",
                    "45394",
                    "30726",
                    "1276",
                    "57008",
                    "27144",
                    "34566",
                    "49874",
                ],
                lucky_phys=True,
                use_malice_impale=False,
            ),
            "late",
            res_late,
            late_items,
        ),
        ("chase_cc2_1.00m", dataclasses.replace(maa_v7_base, cc2_dist_m=1.00), "chase", res_chase, chase_items),
        ("chase_cc2_1.25m", maa_v7_base, "chase", res_chase, chase_items),
        ("chase_cc2_1.50m", dataclasses.replace(maa_v7_base, cc2_dist_m=1.50), "chase", res_chase, chase_items),
        ("chase_cc2_1.80m", dataclasses.replace(maa_v7_base, cc2_dist_m=1.80), "chase", res_chase, chase_items),
        (
            "chase_atalui_anydist",
            dataclasses.replace(maa_v7_base, chase_use_atalui=True),
            "chase",
            res_chase,
            chase_items,
        ),
        (
            "chase_conviction_cc2",
            dataclasses.replace(
                maa_v7_base,
                asc_nodes=[
                    "34463",
                    "50042",
                    "13437",
                    "32805",
                    "45394",
                    "30726",
                    "1276",
                    "57008",
                    "27144",
                    "34566",
                    "49874",
                ],
                lucky_phys=True,
                use_malice_impale=False,
            ),
            "chase",
            res_chase,
            chase_items,
        ),
        (
            "chase_rakiata_lesson",
            dataclasses.replace(maa_v7_base, karui_lesson="rakiata"),
            "chase",
            res_chase,
            chase_items,
        ),
    ]:
        r = v4.simulate_v3_build_tier(
            bp_mod,
            t_key,
            fixed_alloc_nodes=base_r["alloc_nodes"],
            ws2_nodes_override=base_r["weapon_set_2_nodes"],
            ws1_nodes_override=base_r["weapon_set_1_nodes"],
            travel_allocs_override=base_r["travel_allocs"],
            items_override=its,
        )
        sens[lbl] = {
            "std_steady": r["offense"]["std"]["steady_state_dps"],
            "exp_steady": r["offense"]["exp"]["steady_state_dps"],
            "exp_steady_strike_imp": r["offense"]["exp"]["steady_state_dps_strike_only_impale"],
            "exp_ttk": r["offense"]["exp"]["ttk_s"],
            "icry_cd": r["offense"]["exp"]["icry_cd_s"],
            "icry_casts": r["offense"]["sustain_detail"]["icry_casts_48cyc"],
            "impale_diag": r["offense"]["exp"]["impale_diag"],
            "life": r["defenses"]["life"],
            "es": r["defenses"]["es"],
            "phys_mh": r["defenses"]["static_phys_mh"],
            "ele_mh": r["defenses"]["static_ele_mh"],
            "chaos_mh": r["defenses"]["static_chaos_mh"],
        }

    # 4. Pick winning Karui Lesson & Chase 5th support automatically, then build monotonic Early < Mid < Late < Chase!
    win_lesson = (
        "rakiata"
        if (
            sens["late_rakiata_lesson"]["ele_mh"] + sens["late_rakiata_lesson"]["phys_mh"]
            > sens["late_kaom_malice"]["ele_mh"] + sens["late_kaom_malice"]["phys_mh"]
        )
        else "kaom"
    )
    # At realistic 1.25m melee boss hug, keep CC2 if it beats Atalui by >= 4% steady-state, else Atalui (distance-independent)
    use_atalui_chase = sens["chase_atalui_anydist"]["exp_steady"] >= sens["chase_cc2_1.25m"]["exp_steady"] * 0.96
    print(
        f"   Selected Karui Lesson: {win_lesson} | Chase Atalui vs CC2@1.25m: {'Atalui' if use_atalui_chase else 'Close Combat II'}",
        flush=True,
    )

    maa_final = dataclasses.replace(maa_v7_base, karui_lesson=win_lesson, chase_use_atalui=use_atalui_chase)
    maa_early_mid = dataclasses.replace(maa_final, v7_maa_supports=False)

    # Re-evaluate Late & Chase with final flags
    res_late = v4.simulate_v3_build_tier(
        maa_final,
        "late",
        fixed_alloc_nodes=res_late["alloc_nodes"],
        ws2_nodes_override=ws2_late,
        ws1_nodes_override=ws1_late,
        items_override=late_items,
    )
    res_chase = v4.simulate_v3_build_tier(
        maa_final,
        "chase",
        fixed_alloc_nodes=res_chase["alloc_nodes"],
        ws2_nodes_override=ws2_chase,
        ws1_nodes_override=ws1_chase,
        items_override=chase_items,
    )

    # Monotonic Mid (Lv85, 109 pts) & Early (Lv75, 99 pts) pruned from Late (Lv92, 116 pts),
    # protecting BOTH ws2_late AND ws1_late's attachment node so Early ⊂ Mid ⊂ Late shares the EXACT SAME Set I & Set II branches (0 respec!)
    ws1_late_attach = {
        nb for u in ws1_late for nb in tg.adj.get(u, ()) if nb in set(res_late["alloc_nodes"]) - set(ws2_late)
    }
    prot_mid = set(ws2_late) | ws1_late_attach | {"39085"} | set(res_late["alloc_jewel_sockets"])
    mid_nodes = prune_tree_monotonically(res_late["alloc_nodes"], 109, res_late["root_node"], tg, protected=prot_mid)
    ws2_mid = list(ws2_late)
    ws1_mid = list(ws1_late)
    res_mid = v4.simulate_v3_build_tier(
        maa_early_mid,
        "mid",
        fixed_alloc_nodes=mid_nodes,
        ws2_nodes_override=ws2_mid,
        ws1_nodes_override=ws1_mid,
        items_override=mid_items,
    )

    # Monotonic Early (Lv75, 99 pts) pruned from Mid (Lv85, 109 pts), dropping Blood Magic (39085) & keeping exact same ws1/ws2!
    prot_early = set(ws2_late) | ws1_late_attach | set(res_late["alloc_jewel_sockets"])
    early_nodes = prune_tree_monotonically(
        mid_nodes, 99, res_late["root_node"], tg, protected=prot_early, must_drop={"39085"}
    )
    ws2_early = list(ws2_late)
    ws1_early = list(ws1_late)
    res_early = v4.simulate_v3_build_tier(
        maa_early_mid,
        "early",
        fixed_alloc_nodes=early_nodes,
        ws2_nodes_override=ws2_early,
        ws1_nodes_override=ws1_early,
        items_override=early_items,
    )

    # Ensure BOTH Set I and Set II meet full attribute requirements (fixes Chase Set I Untouchable -5 Dex dip!)
    def _ensure_ws1_attrs(res_obj: dict, bp_obj, tier_k: str, its):
        import math

        sh_ws1 = sorted(
            (set(res_obj["alloc_nodes"]) - set(res_obj["weapon_set_2_nodes"])) | set(res_obj["weapon_set_1_nodes"]),
            key=int,
        )
        agg_g = v4.v3items.aggregate_v3_loadout(its, weapon_attr_red_pct=bp_obj.weapon_attr_red_pct)["global"]
        tmap = dict(res_obj["travel_allocs"])
        for tnid, ch in res_obj.get("ws1_travel_allocs", {}).items():
            tmap[tnid] = ch
        req_s, req_d, req_i = (
            res_obj["attributes"]["req_str"],
            res_obj["attributes"]["req_dex"],
            res_obj["attributes"]["req_int"],
        )
        for _ in range(10):
            tst1, tr1 = v4.parse_v3_passive_stats(
                sh_ws1, tg.eff_nodes, anoint_node=bp_obj.anoint_node, hulking_form=False, is_dw=False
            )
            pm1 = 1.0 + tst1["pct_attr"] / 100.0
            cs = (11.0 + tst1["str"] + agg_g.get("str", 0.0)) * pm1
            cd = (11.0 + tst1["dex"] + agg_g.get("dex", 0.0)) * pm1
            ci = (7.0 + tst1["int"] + agg_g.get("int", 0.0)) * pm1
            for tnid in tr1:
                ch = tmap.get(tnid, "str")
                if ch == "str":
                    cs += 5.0 * pm1
                elif ch == "dex":
                    cd += 5.0 * pm1
                elif ch == "int":
                    ci += 5.0 * pm1
            if math.floor(cs) >= req_s and math.floor(cd) >= req_d and math.floor(ci) >= req_i:
                break
            shared_str = [
                n
                for n in sorted(res_obj["travel_allocs"], key=int)
                if tmap.get(n) == "str" and n not in set(res_obj["weapon_set_2_nodes"])
            ]
            if math.floor(cd) < req_d and shared_str:
                tmap[shared_str[0]] = "dex"
            elif math.floor(ci) < req_i and shared_str:
                tmap[shared_str[0]] = "int"
            else:
                break
        if tmap != res_obj["travel_allocs"]:
            clean_tmap = {k: tmap[k] for k in res_obj["travel_allocs"]}
            res_obj = v4.simulate_v3_build_tier(
                bp_obj,
                tier_k,
                fixed_alloc_nodes=res_obj["alloc_nodes"],
                ws2_nodes_override=res_obj["weapon_set_2_nodes"],
                ws1_nodes_override=res_obj["weapon_set_1_nodes"],
                travel_allocs_override=clean_tmap,
                items_override=its,
            )
        return res_obj

    res_early = _ensure_ws1_attrs(res_early, maa_early_mid, "early", early_items)
    res_mid = _ensure_ws1_attrs(res_mid, maa_early_mid, "mid", mid_items)
    res_late = _ensure_ws1_attrs(res_late, maa_final, "late", late_items)
    res_chase = _ensure_ws1_attrs(res_chase, maa_final, "chase", chase_items)

    # 5. Optimize price-evaluated Unique, Time-Lost & Standard Rare Jewels across all 4 tiers
    #    (strictly preserving monotonic Early ⊂ Mid ⊂ Late connected trees; allowing respec only in Chase!)
    print("4. Optimizing 9-family PoE2 1.0 jewel loadouts across Early / Mid / Late / Chase...", flush=True)
    opt_j_early = optimize_maa_jewels(
        "early",
        maa_early_mid,
        res_early["alloc_nodes"],
        items_override=early_items,
        ws2_nodes=res_early["weapon_set_2_nodes"],
        ws1_nodes=res_early["weapon_set_1_nodes"],
        prior_stage_nodes=res_early["alloc_nodes"],  # keep Early connected tree untouched for Act 1-6 monotonicity
    )
    res_early = opt_j_early.sim_result

    opt_j_mid = optimize_maa_jewels(
        "mid",
        maa_early_mid,
        res_mid["alloc_nodes"],
        items_override=mid_items,
        ws2_nodes=res_mid["weapon_set_2_nodes"],
        ws1_nodes=res_mid["weapon_set_1_nodes"],
        prior_stage_nodes=res_early["alloc_nodes"],
        prior_disconnected_nodes=opt_j_early.disconnected_nodes,
    )
    res_mid = opt_j_mid.sim_result

    opt_j_late = optimize_maa_jewels(
        "late",
        maa_final,
        res_late["alloc_nodes"],
        items_override=late_items,
        ws2_nodes=res_late["weapon_set_2_nodes"],
        ws1_nodes=res_late["weapon_set_1_nodes"],
        prior_stage_nodes=res_mid["alloc_nodes"],
        prior_disconnected_nodes=opt_j_mid.disconnected_nodes,
    )
    res_late = opt_j_late.sim_result

    opt_j_chase = optimize_maa_jewels(
        "chase",
        maa_final,
        res_chase["alloc_nodes"],
        items_override=chase_items,
        ws2_nodes=res_chase["weapon_set_2_nodes"],
        ws1_nodes=res_chase["weapon_set_1_nodes"],
        prior_stage_nodes=None,  # Stage 10 Chase permits respec
        prior_disconnected_nodes=None,
    )
    res_chase = opt_j_chase.sim_result

    # 6. Sync all 4 post-jewel tiers with the exact exported monotonic Act 1 -> Late + Chase travel plan
    #    so data/results/maa_sword_results.json matches fresh simulate_v3_build_tier() on shipped .build stages 1-to-1!
    print("5. Syncing post-jewel Early / Mid / Late / Chase with exact exported monotonic travel plan...", flush=True)
    from sebbuild_poe2.maa_sword import builder as maa_builder

    synced = maa_builder.sync_endgame_with_monotonic_travel(
        res_early,
        res_mid,
        res_late,
        res_chase,
        karui_lesson=win_lesson,
        chase_use_atalui=use_atalui_chase,
    )
    res_early, res_mid, res_late, res_chase = synced["E"], synced["M"], synced["L"], synced["C"]

    # Hard monotonicity & connectivity assertions (Stages 7-9 preserve both connected & disconnected passives)!
    assert set(res_early["alloc_nodes"]).issubset(set(res_mid["alloc_nodes"])) and set(res_mid["alloc_nodes"]).issubset(
        set(res_late["alloc_nodes"])
    ), "Non-monotonic Early ⊂ Mid ⊂ Late!"
    assert set(opt_j_early.disconnected_nodes).issubset(
        set(res_mid["alloc_nodes"]) | set(opt_j_mid.disconnected_nodes)
    ) and set(opt_j_mid.disconnected_nodes).issubset(
        set(res_late["alloc_nodes"]) | set(opt_j_late.disconnected_nodes)
    ), "Non-monotonic Early ⊂ Mid ⊂ Late disconnected allocations!"
    for tk, r in [("early", res_early), ("mid", res_mid), ("late", res_late), ("chase", res_chase)]:
        a_set = set(r["alloc_nodes"])
        w1 = set(r["weapon_set_1_nodes"])
        w2 = set(r["weapon_set_2_nodes"])
        assert len(w1) == 6 and len(w2) == 6 and not (w1 & w2) and not (w1 & a_set) and w2.issubset(a_set), (
            f"{tk}: WS1/WS2 overlap error"
        )
        assert verify_connected(a_set, r["root_node"], tg.adj), f"{tk}: Set II disconnected"
        assert verify_connected((a_set - w2) | w1, r["root_node"], tg.adj), f"{tk}: Set I disconnected"

    out = {"early": res_early, "mid": res_mid, "late": res_late, "chase": res_chase, "sensitivity": sens}
    _P.MAA_RESULTS_JSON.write_text(json.dumps(out, indent=2))

    print(f"\n=== MASTER AT ARMS SWORD v{build_ver} AUDITED 48-CYCLE RESULTS ({time.time() - t0:.1f}s) ===")
    for k in ("early", "mid", "late", "chase"):
        r = out[k]
        o, d = r["offense"], r["defenses"]
        sd = o["sustain_detail"]
        std_st = o["std"]["steady_state_dps"] / 1e6
        exp_st = o["exp"]["steady_state_dps"] / 1e6
        exp_st_so = o["exp"]["steady_state_dps_strike_only_impale"] / 1e6
        ttk_s = o["exp"]["ttk_s"]
        clr_k = o["clear_dps"] / 1e3
        ic = sd.get("icry_casts_48cyc")
        icd = o["exp"]["icry_cd_s"]
        imp = o["exp"]["impale_diag"]
        min_r = sd.get("min_life_pct", sd.get("min_mana_pct"))
        ok = sd.get("sustain_ok")
        print(
            f"{k:<6} | StdSt={std_st:5.2f}M ExpSt={exp_st:5.2f}M (StrImp={exp_st_so:5.2f}M) TTK={ttk_s:5.1f}s Clr={clr_k:4.0f}k | "
            f"Pool={d['life']:4d}+{d['es']:3d} PhysMH={d['static_phys_mh']:4d} EleMH={d['static_ele_mh']:5d} ChMH={d['static_chaos_mh']:5d} Res={d['res']} | "
            f"iCry={ic}/48({icd:.2f}s) Imp={imp['extracted']}/{imp['stored']}(pk{imp['peak_stacks']}) Sp={r['spirit']['used']}/{r['spirit']['total']} Min={min_r}% OK={ok}"
        )
    print("\n=== SENSITIVITY MATRIX (CONTINUOUS STEADY-STATE DPS) ===")
    for k, v in sens.items():
        print(
            f"  {k:<22} | StdSt={v['std_steady'] / 1e6:5.2f}M ExpSt={v['exp_steady'] / 1e6:5.2f}M (StrImp={v['exp_steady_strike_imp'] / 1e6:5.2f}M) TTK={v['exp_ttk']:5.1f}s | "
            f"PhysMH={v['phys_mh']:4d} EleMH={v['ele_mh']:5d} ChMH={v['chaos_mh']:5d} | iCry={v['icry_casts']}/48({v['icry_cd']:.2f}s)"
        )


if __name__ == "__main__":
    main()
