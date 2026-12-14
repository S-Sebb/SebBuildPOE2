#!/usr/bin/env python3
"""Run full 48-cycle discrete-event Master at Arms Sword v7.1 Endgame optimization & sensitivity matrix."""

from __future__ import annotations

import dataclasses
import json
import time

from sebbuild_poe2.core import paths as _P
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
    """Find a 100% connected 6-node Set I Clear/Mobility/Regen branch disjoint from alloc_nodes and rooted on shared_nodes."""
    # Prefer verified MAA_WS1_RUIN_6 if completely disjoint and connected to shared_nodes
    cand = set(v4.MAA_WS1_RUIN_6)
    if not (cand & alloc_nodes) and verify_connected(shared_nodes | cand, root, tg.adj):
        return sorted(cand, key=int)
    # Otherwise greedily grow 6 highest-clear-value (AoE / MS / Life Regen / Attack Speed / Armour-EV) non-Jewel, non-Keystone nodes adjacent to shared_nodes!
    picked: set[str] = set()
    frontier_base = shared_nodes | {root}
    for _ in range(6):
        best_n = None
        best_sc = -1e9
        cur = frontier_base | picked
        cands: set[str] = set()
        for u in cur:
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


def main():
    t0 = time.time()
    bps = v4.get_v3_blueprints()
    maa_v6 = next(b for b in bps if b.key == "master_at_arms_blood_sand_sword")
    v3_old = json.loads(_P.MAA_V3_BASELINE_JSON.read_text())["master_at_arms_blood_sand_sword"]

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
    print("1. Optimizing MAA v7.3 Late (Lv92, Cloak + Malice + Atalui + Deafening Cries Set II)...", flush=True)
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
        "2. Optimizing MAA v7.3 Chase (Lv96, 87/100 Sp, Cloak + Malice + Rakiata + Deafening Cries Set II)...",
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

    # Hard monotonicity & connectivity assertions!
    assert set(early_nodes).issubset(set(mid_nodes)) and set(mid_nodes).issubset(set(res_late["alloc_nodes"])), (
        "Non-monotonic Early ⊂ Mid ⊂ Late!"
    )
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

    print(f"\n=== MASTER AT ARMS SWORD v7.1 AUDITED 48-CYCLE RESULTS ({time.time() - t0:.1f}s) ===")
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
