"""
PoE2 1.0 Invoker Dagger v8.2 — Full-Sim, Defense-Protected, Zero-Respec Nested Tree Optimizer.
"""

import itertools
import json
import multiprocessing
import time
from collections import deque
from collections.abc import Iterable, Sequence
from concurrent.futures import ProcessPoolExecutor

from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.invoker import sim as v7sim
from sebbuild_poe2.invoker import sim_base as v10

ADJ = {u: sorted(vs, key=int) for u, vs in v10.ADJ.items()}
START = v10.START_ID


def passes_hard_acceptance(res: dict | None, tier: str) -> bool:
    """Hard acceptance gate: 0-OOM sustain_ok + defense Pool >= tier floor."""
    if res is None:
        return False
    return bool(
        res["sustain"]["sustain_ok"] and res["sustain"]["oom_events"] == 0 and v7sim.meets_defense_pool_floor(res, tier)
    )


def quick_static_pool(alloc_no_start: Iterable[str], vk: str, tier: str) -> int:
    """Exact static Life + ES pool on a tier's gear without running the combat timeline."""
    vc = v7sim.V7_VARIANTS[vk]
    use_meditate = bool(vc.get("use_meditate") and tier == "chase")
    asc_key = (
        "v7_thunder"
        if vc.get("use_thunder")
        else ("v6" if not vc["use_unbound"] else ("v7_chase" if use_meditate else "v7_nonchase"))
    )
    asc = v7sim.ASC_STATS_BY_SET[asc_key]
    g = v7sim.V7_GEAR_CACHE[(tier, vk)]
    lv = {"early": 75, "mid": 85, "late": 92, "chase": 96}[tier]
    agg_life_flat = asc.get("life_flat", 0.0)
    agg_life_pct = asc.get("life_pct", 0.0)
    agg_es_pct = asc.get("es_pct", 0.0)
    agg_body_es = asc.get("body_es_inc", 0.0)
    agg_helm_es = asc.get("helm_es_inc", 0.0)
    agg_str = asc.get("str", 0.0)
    spec_ward = asc.get("spectral_ward", 0.0)
    for nid in alloc_no_start:
        st = v7sim.V7_NODE_STATS[nid]
        agg_life_flat += st.get("life_flat", 0.0)
        agg_life_pct += st.get("life_pct", 0.0)
        agg_es_pct += st.get("es_pct", 0.0)
        agg_body_es += st.get("body_es_inc", 0.0)
        agg_helm_es += st.get("helm_es_inc", 0.0)
        agg_str += st.get("str", 0.0)
        spec_ward += st.get("spectral_ward", 0.0)
    tot_str = v10.BASE_STR + g["flat_str"] + int(agg_str)
    base_life = 28 + 12 * lv + 2 * tot_str + g["flat_life"] + agg_life_flat + 20.0
    life = int(v10.lua_round(base_life * (1.0 + (agg_life_pct + 5.0) / 100.0)))
    sw_es = float(g["body_ev"] // 12) if spec_ward > 0 else 0.0
    es_glob = agg_es_pct + g["gear_es_pct"] + 30.0
    body_es = g["body_es"] * (1.0 + (es_glob + agg_body_es) / 100.0)
    helm_es = g["helm_es"] * (1.0 + (es_glob + agg_helm_es) / 100.0)
    other_es = (g["flat_es"] - g["body_es"] - g["helm_es"] + sw_es) * (1.0 + es_glob / 100.0)
    es = int(v10.lua_round(body_es + helm_es + other_es))
    return life + es


def connected_from_start(nodes_set):
    vis = {START}
    dq = deque([START])
    while dq:
        u = dq.popleft()
        for v in ADJ[u]:
            if v in nodes_set and v not in vis:
                vis.add(v)
                dq.append(v)
    return vis


def tree_metrics(alloc_no_start):
    nset = set(alloc_no_start) | {START}
    edges = sum(1 for u in nset for v in ADJ[u] if v in nset and int(u) < int(v))
    cycles = edges - (len(nset) - 1)
    dead_attr = [n for n in alloc_no_start if n in v10.ATTR_NODES and sum(1 for v in ADJ[n] if v in nset) == 1]
    n_attr = sum(1 for n in alloc_no_start if n in v10.ATTR_NODES)
    n_not = sum(1 for n in alloc_no_start if v10.EFF_NODES[n].get("isNotable"))
    return n_not, n_attr, cycles, dead_attr


def exclusive_branch(alloc_with_start, target):
    cur = set(alloc_with_start)
    if target not in cur or target == START:
        return set()
    if sum(1 for v in ADJ[target] if v in cur) != 1:
        return set()
    removed = set()
    u = target
    while u != START:
        removed.add(u)
        cur.remove(u)
        nbs = [v for v in ADJ[u] if v in cur]
        if len(nbs) != 1:
            break
        nxt = nbs[0]
        if nxt == START:
            break
        if sum(1 for v in ADJ[nxt] if v in cur) >= 2:
            break
        if v10.EFF_NODES[nxt].get("isNotable") or nxt in v10.JEWEL_NODES:
            break
        u = nxt
    return removed


def build_candidate_pool():
    dist = {START: 0}
    q = deque([START])
    while q:
        u = q.popleft()
        if dist[u] >= 24:
            continue
        for v in ADJ[u]:
            if v not in dist:
                dist[v] = dist[u] + 1
                q.append(v)
    candidates = []
    for nid, d in sorted(dist.items(), key=lambda kv: int(kv[0])):
        if nid == START:
            continue
        n = v10.EFF_NODES[nid]
        nm = n.get("name", "")
        if nm in v10.SPELL_ONLY_BANNED or n.get("isKeystone"):
            continue
        if n.get("isJewelSocket"):
            candidates.append((nid, 40.0 / max(1, d)))
            continue
        if n.get("isNotable"):
            st = v7sim.V7_NODE_STATS[nid]
            val = (
                st.get("crit_chance_inc", 0) * 0.45
                + st.get("crit_multi", 0) * 0.85
                + st.get("attack_speed", 0) * 1.6
                + st.get("skill_speed", 0) * 1.8
                + (
                    st.get("inc_attack", 0)
                    + st.get("inc_melee", 0)
                    + st.get("inc_dagger", 0)
                    + st.get("inc_area", 0)
                    + st.get("inc_ele", 0)
                    + st.get("inc_cold", 0)
                    + st.get("inc_fire", 0)
                    + st.get("inc_light", 0)
                )
                * 0.40
                + st.get("inc_hit_boss", 0) * 0.25
                + st.get("inc_ambush", 0) * 0.25
                + st.get("cm_ambush", 0) * 0.45
                + st.get("as_not_low_mana", 0) * 1.3
                + st.get("mom_pct", 0) * 1.4
                + st.get("inc_dmg_crit_8s", 0) * 0.35
                + st.get("inc_hit_vs_ailment", 0) * 0.30
                + (
                    st.get("inc_ele_chilled_rec", 0)
                    + st.get("inc_ele_shocked_rec", 0)
                    + st.get("inc_ele_ignited_rec", 0)
                )
                * 0.24
                + st.get("flask_mana_rec_inc", 0) * 0.75
                + st.get("falcon_technique", 0) * 12.0
                + st.get("inc_atk_full_life", 0) * 0.28
                + st.get("ev_hit_recently", 0) * 0.25
                + st.get("inc_hit_vs_blinded", 0) * 0.12
                + st.get("frozen_cold_taken", 0) * 0.25
                + st.get("freeze_buildup_inc", 0) * 0.25
                + (
                    st.get("extra_cold", 0)
                    + st.get("extra_light", 0)
                    + st.get("extra_fire", 0)
                    + st.get("extra_chaos", 0)
                )
                * 2.8
                + st.get("harness_elements", 0) * 18.0
                + st.get("max_darkness", 0) * 3.5
                + st.get("shade_limit", 0) * 28.0
                + st.get("evasion_pct", 0) * 0.55
                + st.get("es_pct", 0) * 0.70
                + st.get("spectral_ward", 0) * 40.0
                + st.get("body_ev_inc", 0) * 0.55
                + st.get("body_es_inc", 0) * 0.65
                + st.get("helm_es_inc", 0) * 0.50
                + st.get("life_pct", 0) * 1.8
                + st.get("life_flat", 0) * 0.20
                + st.get("mana_regen_pct", 0) * 1.5
                + st.get("mana_cost_eff", 0) * 3.8
                + st.get("stealth_mana_regen", 0) * 0.9
                + st.get("move_speed", 0) * 1.0
                + st.get("inc_aoe", 0) * 0.4
            )
            if val >= 7.5:
                candidates.append((nid, val / (d**0.58)))
    candidates.sort(key=lambda x: (-x[1], int(x[0])))
    return [nid for nid, _ in candidates[:95]], dist


def optimize_chase_profile(args):
    spk, budget = args
    t0 = time.time()
    vk, tier = "v8_ele_honed", "chase"
    req_jewels = 3
    pool_ids, dist = build_candidate_pool()

    def eval_sc(alloc_no_start, full=False, penalize_junk=True, enforce_pool=False):
        if enforce_pool and (
            quick_static_pool(alloc_no_start, vk, "late") < v7sim.POOL_FLOORS["late"] + 50
            or quick_static_pool(alloc_no_start, vk, "mid") < v7sim.POOL_FLOORS["mid"] + 50
            or quick_static_pool(alloc_no_start, "v8_ele_early", "early") < v7sim.POOL_FLOORS["early"] + 50
        ):
            return -1.0
        s = v7sim.eval_v7_build(
            alloc_no_start,
            vk,
            tier,
            sup_key=spk,
            detailed=False,
            lavianga_roll_pct=75.0,
            full_cycles=full,
            enforce_pool_floor=enforce_pool,
        )
        if s is None:
            return -1.0
        if not penalize_junk:
            return s
        _, _, cycles, dead_attr = tree_metrics(alloc_no_start)
        return s * (0.985 ** len(dead_attr)) * (0.992 ** max(0, cycles))

    def shortest_path(alloc, target):
        if target in alloc:
            return []
        prev, vis = {}, set(alloc)
        dq = deque(sorted(alloc, key=int))
        while dq:
            u = dq.popleft()
            for v in ADJ[u]:
                if (
                    v not in vis
                    and not v10.EFF_NODES[v].get("isKeystone")
                    and v10.EFF_NODES[v].get("name", "") not in v10.SPELL_ONLY_BANNED
                ):
                    vis.add(v)
                    prev[v] = u
                    if v == target:
                        p, x = [], v
                        while x not in alloc:
                            p.append(x)
                            x = prev[x]
                        p.reverse()
                        return p
                    dq.append(v)
        return None

    def grow_to_budget(cur_set, full=False):
        cur = set(cur_set)
        while len(cur) - 1 < budget:
            rem = budget - (len(cur) - 1)
            cur_j = sum(1 for x in cur if x in v10.JEWEL_NODES)
            best_gain, best_path = -1e18, None
            base_sc = eval_sc(cur - {START}, full=False, penalize_junk=False)
            # Short-list up to 24 shortest/highest-value reachable candidates in pool_ids for fast growth
            cand_paths = []
            for tid in pool_ids:
                if tid in cur:
                    continue
                if tid in v10.JEWEL_NODES and cur_j >= req_jewels:
                    continue
                p = shortest_path(cur, tid)
                if not p or len(p) > rem:
                    continue
                if tid not in v10.JEWEL_NODES and cur_j < req_jewels and (rem - len(p)) < 8 * (req_jewels - cur_j):
                    continue
                cand_paths.append((len(p), tid, p))
            cand_paths.sort(key=lambda x: (x[0], int(x[1])))
            for _, tid, p in cand_paths[:28]:
                sc = eval_sc((cur | set(p)) - {START}, full=False, penalize_junk=True)
                if sc < 0:
                    continue
                gpp = (sc - max(0.0, base_sc)) / len(p)
                if gpp > best_gain:
                    best_gain, best_path = gpp, p
            if best_path is not None and best_gain > 0:
                cur |= set(best_path)
                continue
            front = sorted(
                {
                    v
                    for u in cur
                    for v in ADJ[u]
                    if v not in cur
                    and not v10.EFF_NODES[v].get("isKeystone")
                    and v10.EFF_NODES[v].get("name", "") not in v10.SPELL_ONLY_BANNED
                    and not (v in v10.JEWEL_NODES and cur_j >= req_jewels)
                },
                key=int,
            )
            best_v, best_s = None, -1e9
            for v in front:
                sc = eval_sc((cur | {v}) - {START}, full=False, penalize_junk=True)
                if sc > best_s:
                    best_s, best_v = sc, v
            if best_v is None:
                break
            cur.add(best_v)
        return cur

    res_prev = json.loads(_P.INVOKER_RESULTS_JSON.read_text())
    seed_clean = set(res_prev["v8_ele_honed_clean"]["chase"]["nodes"]) | {START}
    seed_es = set(res_prev["v8_ele_honed"]["chase"]["nodes"]) | {START}
    # Also seed with Conservative Casting (34300) + Spectral Ward (34324) + 3 nearest jewels!
    s_core = {START}
    for anchor in ["34300", "34324", "2254", "9642"]:
        p = shortest_path(s_core, anchor)
        if p:
            s_core |= set(p)
    jewels_near = sorted([nid for nid in v10.JEWEL_NODES if nid in dist], key=lambda x: (dist[x], int(x)))
    for jid in jewels_near[:req_jewels]:
        p = shortest_path(s_core, jid)
        if p:
            s_core |= set(p)
    seeds = [seed_clean, seed_es, grow_to_budget({START}), grow_to_budget(s_core)]
    if "v8_2_nested" in res_prev and "chase" in res_prev["v8_2_nested"]:
        seed_nested = set(res_prev["v8_2_nested"]["chase"]["nodes"]) | {START}
        if len(seed_nested) - 1 == budget:
            seeds.insert(0, seed_nested)

    def branch_polish(init_set, full=False, max_rounds=8):
        cur = set(init_set)
        cur_sc = eval_sc(cur - {START}, full=full, penalize_junk=True, enforce_pool=True)
        for _ in range(max_rounds):
            improved = False
            _, _, cyc, _ = tree_metrics(cur - {START})
            if cyc > 0:
                for u in sorted(cur - {START}, key=int):
                    if v10.EFF_NODES[u].get("isNotable") or u in v10.JEWEL_NODES:
                        continue
                    base = cur - {u}
                    if connected_from_start(base) == base:
                        cand = grow_to_budget(base, full=False)
                        if len(cand) - 1 == budget:
                            sc = eval_sc(cand - {START}, full=full, penalize_junk=True, enforce_pool=True)
                            if sc > cur_sc + 1e-6:
                                cur, cur_sc, improved = cand, sc, True
                                break
                if improved:
                    continue
            leaves = sorted([u for u in cur if u != START and sum(1 for v in ADJ[u] if v in cur) == 1], key=int)
            best_cand, best_sc = None, cur_sc
            for lf in leaves:
                br = exclusive_branch(cur, lf)
                if not br or len(br) > 14:
                    continue
                base = cur - br
                cand = grow_to_budget(base, full=False)
                if len(cand) - 1 == budget:
                    sc = eval_sc(cand - {START}, full=full, penalize_junk=True, enforce_pool=True)
                    if sc > best_sc + 1e-5:
                        best_sc, best_cand = sc, cand
            if best_cand is not None:
                cur, cur_sc, improved = best_cand, best_sc, True
                continue
            front = sorted(
                {
                    v
                    for u in cur
                    for v in ADJ[u]
                    if v not in cur
                    and not v10.EFF_NODES[v].get("isKeystone")
                    and v10.EFF_NODES[v].get("name", "") not in v10.SPELL_ONLY_BANNED
                    and v not in v10.JEWEL_NODES
                },
                key=int,
            )
            for lf in leaves:
                if lf in v10.JEWEL_NODES:
                    continue
                base = cur - {lf}
                for add in front:
                    if not any(v in base for v in ADJ[add]):
                        continue
                    cand = base | {add}
                    sc = eval_sc(cand - {START}, full=full, penalize_junk=True, enforce_pool=True)
                    if sc > cur_sc + 1e-5:
                        cur, cur_sc, improved = cand, sc, True
                        break
                if improved:
                    break
            if not improved:
                break
        return cur, cur_sc

    # Stage A: fast polish on all 4 seeds, Stage B: full 30-cycle polish on top 2!
    polished = []
    for sd in seeds:
        pol, _ = branch_polish(sd, full=False, max_rounds=5)
        sc_full = eval_sc(pol - {START}, full=True, penalize_junk=True, enforce_pool=True)
        if sc_full > 0:
            polished.append((sc_full, pol))
    assert polished, f"No Chase candidate satisfied hard defense pool floor >= {v7sim.POOL_FLOORS[tier]}!"
    polished.sort(key=lambda x: -x[0])

    best_tree, best_sc = None, -1.0
    for _, pol in polished[:2]:
        pol2, sc2 = branch_polish(pol, full=True, max_rounds=2)
        if sc2 > best_sc:
            best_sc, best_tree = sc2, pol2

    alloc = sorted(best_tree - {START}, key=int)
    res = v7sim.eval_v7_build(alloc, vk, tier, spk, detailed=True, lavianga_roll_pct=75.0)
    return spk, res, tree_metrics(alloc), round(time.time() - t0, 1)


def nested_prune_endgame(superset_nodes, target_budget, vk, tier, spk, req_jewels=2):
    """Prune superset_nodes cleanly down to target_budget (ZERO respecs: subset ⊂ superset),
    enforcing Cycles=0, DeadAttr=0, connected, >= req_jewels, scored with FULL 30-cycle sim!"""
    cur = set(superset_nodes) | {START}

    def score_subset(s_with_start, full=False):
        ns = s_with_start - {START}
        if sum(1 for x in ns if x in v10.JEWEL_NODES) < req_jewels:
            return -1.0
        sc = v7sim.eval_v7_build(
            ns,
            vk,
            tier,
            spk,
            detailed=False,
            lavianga_roll_pct=75.0,
            full_cycles=full,
            enforce_pool_floor=True,
        )
        if sc is None:
            return -1.0
        _, _, cyc, dead = tree_metrics(ns)
        return sc * (0.985 ** len(dead)) * (0.992 ** max(0, cyc))

    # First try branch-level prunes while len > target_budget, then leaf-level prunes, then exact subset-swap polish!
    while len(cur) - 1 > target_budget:
        excess = (len(cur) - 1) - target_budget
        leaves = sorted([u for u in cur if u != START and sum(1 for v in ADJ[u] if v in cur) == 1], key=int)
        # Prefer pruning dead-end attr leaves immediately if any exist
        dead_l = [lf for lf in leaves if lf in v10.ATTR_NODES]
        if dead_l:
            best_lf = max(dead_l, key=lambda lf: score_subset(cur - {lf}))
            cur.remove(best_lf)
            continue
        best_next, best_sc = None, -1e18
        # Consider pruning whole exclusive branches (size <= excess) OR single leaves
        cands = []
        for lf in leaves:
            if lf in v10.JEWEL_NODES and sum(1 for x in cur if x in v10.JEWEL_NODES) <= req_jewels:
                continue
            br = exclusive_branch(cur, lf)
            if 1 < len(br) <= excess:
                cands.append(cur - br)
            cands.append(cur - {lf})
        for c in cands:
            sc = score_subset(c)
            if sc > best_sc:
                best_sc, best_next = sc, c
        assert best_next is not None, f"Failed to prune {tier} to {target_budget}"
        cur = best_next

    # Polish within superset with FULL 30-cycle scoring!
    sup = set(superset_nodes) | {START}
    cur_sc = score_subset(cur, full=True)
    for _ in range(10):
        improved = False
        leaves = sorted([u for u in cur if u != START and sum(1 for v in ADJ[u] if v in cur) == 1], key=int)
        front = sorted([v for v in sup - cur if any(nb in cur for nb in ADJ[v])], key=int)
        for lf in leaves:
            if lf in v10.JEWEL_NODES and sum(1 for x in cur if x in v10.JEWEL_NODES) <= req_jewels:
                continue
            base = cur - {lf}
            for add in front:
                if not any(nb in base for nb in ADJ[add]):
                    continue
                cand = base | {add}
                sc = score_subset(cand, full=True)
                if sc > cur_sc + 1e-5:
                    cur, cur_sc, improved = cand, sc, True
                    break
            if improved:
                break
        if not improved:
            break

    alloc = sorted(cur - {START}, key=int)
    res = v7sim.eval_v7_build(alloc, vk, tier, spk, detailed=True, lavianga_roll_pct=75.0, enforce_pool_floor=True)
    assert v7sim.meets_defense_pool_floor(res, tier), (
        f"Pruned {tier} ({spk}) failed hard defense pool floor >= {v7sim.POOL_FLOORS[tier]}"
    )
    return alloc, res, tree_metrics(alloc)


def build_nested_campaign(early_nodes):
    """Derive Acts 1-6 (19/35/55/69/79/88) as strictly monotonic Cycles=0, DeadAttr=0 connected subsets of Early (98p)!
    Act 1 rushes nearest Monk speed/damage/mana notables (Flow Like Water, Flow State, Concussive Attack, Crashing Wave)."""
    allowed = set(early_nodes) | {START}
    by_name = {v10.EFF_NODES[n].get("name", ""): n for n in early_nodes if v10.EFF_NODES[n].get("isNotable")}

    def path_in_allowed(cur, target):
        if target in cur:
            return []
        prev, vis = {}, set(cur)
        dq = deque(sorted(cur, key=int))
        while dq:
            u = dq.popleft()
            for v in ADJ[u]:
                if v in allowed and v not in vis:
                    vis.add(v)
                    prev[v] = u
                    if v == target:
                        p, x = [], v
                        while x not in cur:
                            p.append(x)
                            x = prev[x]
                        p.reverse()
                        return p
                    dq.append(v)
        return None

    # Exact PoE2 1.0 campaign budgets: Act 1=19, Act 2=35, Act 3=55, Act 4=69, Act 5=79, Act 6=88
    budgets = {1: 19, 2: 35, 3: 55, 4: 69, 5: 79, 6: 88}
    # Priority milestones for smooth leveling (Mana + Speed + Damage first, then Ele/Crit, then ES/Shades!)
    milestones = {
        1: ["Flow Like Water", "Flow State", "Concussive Attack", "Crashing Wave"],
        2: [
            "Essence of the Mountain",
            "Essence of the Storm",
            "Mindful Awareness",
            "Harness the Elements",
            "Honed Blade",
            "Blinding Strike",
        ],
        3: ["Reaching Strike", "Agile Succession", "Shatter Palm", "Throatseeker"],
        4: ["Dissimulation", "A Debt to Darkness", "Spectral Ward"],
        5: ["Pure Energy", "Dampening Shield", "Silent Steps"],
        6: ["Cooked", "Melding", "First Principle of the Hollow"],
    }

    def node_camp_val(nid, stage):
        n = v10.EFF_NODES[nid]
        st = v7sim.V7_NODE_STATS[nid]
        if nid in v10.ATTR_NODES:
            return -5.0  # Never leave a bare dangling +5 Attr leaf when a real stat node is available!
        if n.get("isNotable"):
            v = (
                50.0
                + st.get("mana_cost_eff", 0) * 4.0
                + st.get("mana_regen_pct", 0) * 2.0
                + (st.get("attack_speed", 0) + st.get("skill_speed", 0)) * 5.0
                + (st.get("inc_attack", 0) + st.get("inc_melee", 0) + st.get("inc_ele", 0) + st.get("inc_cold", 0))
                * 1.2
                + (st.get("extra_cold", 0) + st.get("extra_light", 0)) * 6.0
                + st.get("crit_multi", 0) * (0.4 if stage <= 2 else 1.2)
                + (st.get("es_pct", 0) + st.get("evasion_pct", 0)) * (0.5 if stage <= 3 else 1.2)
            )
            return v
        return (
            (st.get("attack_speed", 0) + st.get("skill_speed", 0)) * 4.0
            + (st.get("inc_attack", 0) + st.get("inc_melee", 0) + st.get("inc_ele", 0) + st.get("inc_cold", 0)) * 1.2
            + st.get("mana_cost_eff", 0) * 3.0
            + st.get("mana_regen_pct", 0) * 1.5
            + st.get("crit_multi", 0) * (0.3 if stage <= 2 else 1.2)
            + (st.get("es_pct", 0) + st.get("evasion_pct", 0)) * (0.6 if stage <= 3 else 1.1)
            + 1.0
        )

    def _find_clean_completion(base_set: set[str], target_b: int, stage: int) -> set[str] | None:
        """DFS over complete paths to non-ATTR_NODES targets to reach exact budget with zero dead-end attr leaves."""
        memo: set[frozenset[str]] = set()
        best_res: tuple[float, set[str]] | None = None

        def dfs(state: set[str]) -> None:
            nonlocal best_res
            rem = target_b - (len(state) - 1)
            if rem == 0:
                _, _, cyc, dead = tree_metrics(state - {START})
                if cyc == 0 and not dead:
                    sc = sum(node_camp_val(n, stage) for n in state - base_set)
                    if best_res is None or sc > best_res[0]:
                        best_res = (sc, set(state))
                return
            key = frozenset(state)
            if key in memo or len(memo) > 2000:
                return
            memo.add(key)
            cands: list[tuple[float, list[str]]] = []
            for nid in sorted(allowed - state, key=int):
                if nid in v10.ATTR_NODES:
                    continue
                p = path_in_allowed(state, nid)
                if p and len(p) <= rem:
                    cands.append((node_camp_val(nid, stage) / len(p), p))
            cands.sort(key=lambda x: (-x[0], len(x[1]), int(x[1][-1])))
            for _, p in cands[:12]:
                dfs(state | set(p))

        dfs(base_set)
        return best_res[1] if best_res is not None else None

    cur = {START}
    out = {}
    for s in range(1, 7):
        b = budgets[s]
        prev_cur = set(cur)
        # 1. Grab milestone notables in order if path fits
        for nm in milestones[s]:
            if nm in by_name and by_name[nm] not in cur:
                p = path_in_allowed(cur, by_name[nm])
                if p and len(cur) - 1 + len(p) <= b:
                    cur |= set(p)
        # 2. Greedily add highest value-per-point remaining Notable or non-attr stat/jewel node (ZERO dead attr leaves!)
        while len(cur) - 1 < b:
            rem = b - (len(cur) - 1)
            best_score, best_p = -1e9, None
            for nid in sorted(allowed - cur, key=int):
                if v10.EFF_NODES[nid].get("isNotable"):
                    p = path_in_allowed(cur, nid)
                    if p and len(p) <= rem:
                        sc = node_camp_val(nid, s) / len(p)
                        if sc > best_score:
                            best_score, best_p = sc, p
            if best_p is not None:
                cur |= set(best_p)
                continue
            for nid in sorted(allowed - cur, key=int):
                if nid not in v10.ATTR_NODES:
                    p = path_in_allowed(cur, nid)
                    if p and len(p) <= rem:
                        sc = node_camp_val(nid, s) / len(p)
                        if sc > best_score:
                            best_score, best_p = sc, p
            if best_p is not None:
                cur |= set(best_p)
                continue
            # 3. Fallback: add best frontier node, then repair below if any dead-end attr leaf resulted
            front = sorted([v for v in allowed - cur if any(nb in cur for nb in ADJ[v])], key=int)
            front.sort(key=lambda nid: (-node_camp_val(nid, s), int(nid)))
            cur.add(front[0])

        _, _, cyc, dead = tree_metrics(cur - {START})
        if dead:
            repaired = _find_clean_completion(prev_cur, b, s)
            assert repaired is not None, f"Act {s} ({b}p) could not find zero-dead-attr completion from Act {s - 1}!"
            cur = repaired
            _, _, cyc, dead = tree_metrics(cur - {START})
        alloc = sorted(cur - {START}, key=int)
        assert len(alloc) == b and cyc == 0 and not dead, (
            f"Act {s} invalid topology: len={len(alloc)}/{b} cyc={cyc} dead={dead}"
        )
        out[s] = alloc
    return out


# ---------------------------------------------------------------------------
# Batch 3B: Price-Evaluated Unique & Time-Lost Jewel Loadout Optimizer
# ---------------------------------------------------------------------------

DEFAULT_TIER_VARIANT_SUP: dict[str, tuple[str, str]] = {
    "early": ("v8_ele_early", "v8_eff2_cc2_ea2_rapid2_ib2"),
    "mid": ("v8_ele_honed", "v8_eff2_cc2_ea2_rapid2_ib2"),
    "late": ("v8_ele_honed", "v8_late_cc2_vorana_ea2_rapid2_ib2"),
    "chase": ("v8_ele_honed", "v8_chase_cc2_vorana_ea2_rig2_ib2"),
}


def _invoker_node_heuristic(nid: str) -> float:
    """Fast heuristic score for ranking disconnected notable / Megalomaniac / leaf-trim candidates."""
    st = v7sim.get_invoker_node_stats(nid)
    if not st:
        return 0.0
    return (
        st.get("crit_chance_inc", 0.0) * 0.45
        + st.get("crit_multi", 0.0) * 0.85
        + st.get("attack_speed", 0.0) * 1.6
        + st.get("skill_speed", 0.0) * 1.8
        + (
            st.get("inc_attack", 0.0)
            + st.get("inc_melee", 0.0)
            + st.get("inc_dagger", 0.0)
            + st.get("inc_area", 0.0)
            + st.get("inc_ele", 0.0)
            + st.get("inc_cold", 0.0)
            + st.get("inc_fire", 0.0)
            + st.get("inc_light", 0.0)
        )
        * 0.40
        + st.get("inc_hit_boss", 0.0) * 0.25
        + st.get("inc_ambush", 0.0) * 0.25
        + st.get("cm_ambush", 0.0) * 0.45
        + st.get("as_not_low_mana", 0.0) * 1.3
        + st.get("mom_pct", 0.0) * 1.4
        + st.get("inc_dmg_crit_8s", 0.0) * 0.35
        + st.get("inc_hit_vs_ailment", 0.0) * 0.30
        + (st.get("inc_ele_chilled_rec", 0.0) + st.get("inc_ele_shocked_rec", 0.0) + st.get("inc_ele_ignited_rec", 0.0))
        * 0.24
        + st.get("flask_mana_rec_inc", 0.0) * 0.75
        + st.get("falcon_technique", 0.0) * 12.0
        + st.get("inc_atk_full_life", 0.0) * 0.28
        + st.get("ev_hit_recently", 0.0) * 0.25
        + st.get("inc_hit_vs_blinded", 0.0) * 0.12
        + st.get("frozen_cold_taken", 0.0) * 0.25
        + st.get("freeze_buildup_inc", 0.0) * 0.25
        + (
            st.get("extra_cold", 0.0)
            + st.get("extra_light", 0.0)
            + st.get("extra_fire", 0.0)
            + st.get("extra_chaos", 0.0)
        )
        * 2.8
        + st.get("harness_elements", 0.0) * 18.0
        + st.get("max_darkness", 0.0) * 3.5
        + st.get("shade_limit", 0.0) * 28.0
        + st.get("evasion_pct", 0.0) * 0.55
        + st.get("es_pct", 0.0) * 0.70
        + st.get("spectral_ward", 0.0) * 40.0
        + st.get("body_ev_inc", 0.0) * 0.55
        + st.get("body_es_inc", 0.0) * 0.65
        + st.get("helm_es_inc", 0.0) * 0.50
        + st.get("life_pct", 0.0) * 1.8
        + st.get("life_flat", 0.0) * 0.20
        + st.get("mana_regen_pct", 0.0) * 1.5
        + st.get("mana_cost_eff", 0.0) * 3.8
        - st.get("mana_cost_inc", 0.0) * 3.8
        + st.get("stealth_mana_regen", 0.0) * 0.9
        + st.get("move_speed", 0.0) * 1.0
        + st.get("inc_aoe", 0.0) * 0.4
    )


def _trim_base_leaves_for_disconnected(
    base_nodes: Sequence[str],
    n_trim: int,
    protected_nodes: set[str],
) -> list[str] | None:
    """Trim `n_trim` lowest-value leaf nodes from `base_nodes` without breaking connectivity or leaving dead-end attr leaves."""
    if n_trim <= 0:
        return sorted((str(n) for n in base_nodes), key=int)
    cur = {str(n) for n in base_nodes} | {START}
    prot = set(protected_nodes) | {
        START,
        "34300",
    }  # Never prune protected prior-stage nodes, jewel sockets, or Conservative Casting
    for step in range(n_trim):
        rem = n_trim - step
        leaves = [u for u in cur if u not in prot and sum(1 for nb in ADJ.get(u, ()) if nb in cur) == 1]
        if rem == 1:
            # Avoid leaving a dead-end ATTR_NODES leaf on the final trim step!
            safe_leaves = []
            for u in leaves:
                parent = next(nb for nb in ADJ.get(u, ()) if nb in cur)
                if parent in v10.ATTR_NODES and sum(1 for nb in ADJ.get(parent, ()) if nb in cur) == 2:
                    continue
                safe_leaves.append(u)
            leaves = safe_leaves
        if not leaves:
            return None
        leaves.sort(key=lambda u: (_invoker_node_heuristic(u), 1 if v10.EFF_NODES[u].get("isNotable") else 0, int(u)))
        cur.remove(leaves[0])
    if connected_from_start(cur) != cur:
        return None
    if any(n in v10.ATTR_NODES and sum(1 for nb in ADJ.get(n, ()) if nb in cur) <= 1 for n in cur - {START}):
        return None
    return sorted(cur - {START}, key=int)


def _baseline_rare_jewel(tier: str, socket_nid: str) -> je.StandardRareJewel:
    """Tier-appropriate standard rare Sapphire baseline jewel matching PoE2DB Sapphire.json bounds."""
    if tier == "early":
        return je.StandardRareJewel(
            base_type="Sapphire",
            socket_nid=socket_nid,
            mods=(
                je.RareJewelMod("es_pct", 13.0, "prefix", roll_quality=0.25),
                je.RareJewelMod("crit_multi", 13.0, "suffix", roll_quality=0.25),
            ),
        )
    if tier == "mid":
        return je.StandardRareJewel(
            base_type="Sapphire",
            socket_nid=socket_nid,
            mods=(
                je.RareJewelMod("es_pct", 15.0, "prefix", roll_quality=0.50),
                je.RareJewelMod("inc_ele", 10.0, "prefix", roll_quality=0.50),
                je.RareJewelMod("crit_multi", 15.0, "suffix", roll_quality=0.50),
            ),
        )
    if tier == "late":
        return je.StandardRareJewel(
            base_type="Sapphire",
            socket_nid=socket_nid,
            mods=(
                je.RareJewelMod("es_pct", 16.0, "prefix", roll_quality=0.67),
                je.RareJewelMod("inc_ele", 11.0, "prefix", roll_quality=0.75),
                je.RareJewelMod("crit_multi", 16.0, "suffix", roll_quality=0.67),
                je.RareJewelMod("mana_regen_pct", 10.0, "suffix", roll_quality=0.50),
            ),
        )
    return je.StandardRareJewel(
        base_type="Sapphire",
        socket_nid=socket_nid,
        mods=(
            je.RareJewelMod("es_pct", 18.0, "prefix", roll_quality=1.0),
            je.RareJewelMod("inc_dagger", 12.0, "prefix", roll_quality=1.0),
            je.RareJewelMod("crit_multi", 18.0, "suffix", roll_quality=1.0),
            je.RareJewelMod("mom_pct", 6.0, "suffix", roll_quality=1.0),
        ),
    )


def _generate_socket_jewel_candidates(
    tier: str,
    socket_nid: str,
    base_nodes: Sequence[str],
    geom: je.PassiveTreeGeometry,
    *,
    amulet_anoint: str | int | None = "Celestial Concoction",
    required_disc: set[str] | None = None,
) -> list[tuple[je.Jewel, tuple[str, ...]]]:
    """Generate realistic, PoE2DB-legal, tier-budget-compliant candidates across ALL 9 jewel families for `socket_nid`."""
    base_set = {str(n) for n in base_nodes}
    req_missing = ({str(n) for n in required_disc} - base_set) if required_disc else set()
    anoint_nid: str | None = None
    if amulet_anoint is not None and str(amulet_anoint):
        try:
            anoint_nid = geom.resolve_anointable_notable_nid(amulet_anoint)
        except (KeyError, ValueError):
            anoint_nid = None

    raw_cands: list[tuple[je.Jewel, tuple[str, ...]]] = []

    def _add(jw: je.Jewel, disc: tuple[str, ...] = ()) -> None:
        if je.is_jewel_legal_for_tier(
            jw,
            tier,
            geom=geom,
            meta_skills=v7sim.INVOKER_META_SKILLS,
            meta_keystones=je.DEFAULT_META_KEYSTONES,
            build_dump_stats=v7sim.INVOKER_BUILD_DUMP_STATS,
            meta_notables=je.DEFAULT_META_NOTABLES,
            good_notables=v7sim.INVOKER_GOOD_NOTABLES,
        ):
            raw_cands.append((jw, disc))

    # 1. Standard Rare Jewels (Sapphire & Emerald, tier-scaled 2/3/4 mods)
    _add(_baseline_rare_jewel(tier, socket_nid))
    if tier == "early":
        _add(
            je.StandardRareJewel(
                "Sapphire",
                socket_nid,
                mods=(
                    je.RareJewelMod("es_pct", 14.0, "prefix", 0.35),
                    je.RareJewelMod("inc_dagger", 10.0, "prefix", 0.35),
                    je.RareJewelMod("crit_multi", 14.0, "suffix", 0.35),
                ),
            )
        )
        _add(
            je.StandardRareJewel(
                "Emerald",
                socket_nid,
                mods=(
                    je.RareJewelMod("evasion_pct", 14.0, "prefix", 0.35),
                    je.RareJewelMod("attack_speed", 4.0, "suffix", 0.50),
                    je.RareJewelMod("crit_multi", 14.0, "suffix", 0.35),
                ),
            )
        )
    elif tier == "mid":
        _add(
            je.StandardRareJewel(
                "Sapphire",
                socket_nid,
                mods=(
                    je.RareJewelMod("es_pct", 16.0, "prefix", 0.65),
                    je.RareJewelMod("inc_dagger", 11.0, "prefix", 0.65),
                    je.RareJewelMod("crit_multi", 16.0, "suffix", 0.65),
                    je.RareJewelMod("mana_regen_pct", 10.0, "suffix", 0.50),
                ),
            )
        )
        _add(
            je.StandardRareJewel(
                "Emerald",
                socket_nid,
                mods=(
                    je.RareJewelMod("inc_ambush", 13.0, "prefix", 0.60),
                    je.RareJewelMod("inc_ele", 10.0, "prefix", 0.50),
                    je.RareJewelMod("attack_speed", 4.0, "suffix", 0.50),
                    je.RareJewelMod("crit_multi", 16.0, "suffix", 0.65),
                ),
            )
        )
    elif tier == "late":
        _add(
            je.StandardRareJewel(
                "Sapphire",
                socket_nid,
                mods=(
                    je.RareJewelMod("es_pct", 18.0, "prefix", 0.90),
                    je.RareJewelMod("inc_dagger", 12.0, "prefix", 0.90),
                    je.RareJewelMod("crit_multi", 18.0, "suffix", 0.90),
                    je.RareJewelMod("mom_pct", 6.0, "suffix", 0.85),
                ),
            )
        )
        _add(
            je.StandardRareJewel(
                "Emerald",
                socket_nid,
                mods=(
                    je.RareJewelMod("inc_ambush", 15.0, "prefix", 0.90),
                    je.RareJewelMod("evasion_pct", 17.0, "prefix", 0.85),
                    je.RareJewelMod("attack_speed", 4.0, "suffix", 0.90),
                    je.RareJewelMod("crit_multi", 18.0, "suffix", 0.90),
                ),
            )
        )
    else:
        _add(
            je.StandardRareJewel(
                "Emerald",
                socket_nid,
                mods=(
                    je.RareJewelMod("inc_ambush", 15.0, "prefix", 1.0),
                    je.RareJewelMod("inc_ele", 12.0, "prefix", 1.0),
                    je.RareJewelMod("attack_speed", 4.0, "suffix", 1.0),
                    je.RareJewelMod("crit_multi", 18.0, "suffix", 1.0),
                ),
            )
        )

    # 2. From Nothing (scans all 38 keystones; cheap off-meta 1 Div keystones compete in Early/Mid!)
    fn_ranked: list[tuple[float, str, list[str]]] = []
    fn_required_ks: set[str] = set()
    for ks_nid, ks_node in sorted(geom.keystones.items(), key=lambda kv: int(kv[0])):
        ks_name = str(ks_node.get("name", ""))
        cand_jw = je.FromNothingJewel(keystone_name=ks_name, socket_nid=socket_nid)
        if not je.is_jewel_legal_for_tier(
            cand_jw,
            tier,
            geom=geom,
            meta_skills=v7sim.INVOKER_META_SKILLS,
            meta_keystones=je.DEFAULT_META_KEYSTONES,
            build_dump_stats=v7sim.INVOKER_BUILD_DUMP_STATS,
            meta_notables=je.DEFAULT_META_NOTABLES,
            good_notables=v7sim.INVOKER_GOOD_NOTABLES,
        ):
            continue
        allocatable = geom.from_nothing_allocatable(ks_nid)
        req_in_rad = sorted(allocatable & req_missing, key=int)
        unalloc_nots = [
            (nid, _invoker_node_heuristic(nid))
            for nid in allocatable
            if geom.is_notable_passive(nid)
            and nid not in base_set
            and nid not in req_in_rad
            and _invoker_node_heuristic(nid) >= 12.0
        ]
        unalloc_nots.sort(key=lambda x: (-x[1], int(x[0])))
        if req_in_rad:
            fn_required_ks.add(ks_name)
            _add(cand_jw, tuple(req_in_rad))
            extra_nids = [nid for nid, _ in unalloc_nots[: max(0, 3 - len(req_in_rad))]]
            for k in range(1, len(extra_nids) + 1):
                _add(cand_jw, tuple(sorted(req_in_rad + extra_nids[:k], key=int)))
        if not unalloc_nots:
            continue
        top_nids = [nid for nid, _ in unalloc_nots[:3]]
        fn_ranked.append((sum(v for _, v in unalloc_nots[:2]), ks_name, top_nids))
    fn_ranked.sort(key=lambda x: (-x[0], x[1]))
    for _, ks_name, top_nids in fn_ranked[:4]:
        if ks_name in fn_required_ks:
            continue
        cand_jw = je.FromNothingJewel(keystone_name=ks_name, socket_nid=socket_nid)
        for k in range(1, min(len(top_nids), 3) + 1):
            _add(cand_jw, tuple(sorted(top_nids[:k], key=int)))

    # 3. Controlled Metamorphosis (all 8 annular rings around socket_nid with honest res penalties)
    cm_pens = (-18.0, -14.0, -10.0, -6.0)
    for ring_name in je.CONTROLLED_METAMORPHOSIS_BASE_RINGS:
        allocatable = geom.controlled_metamorphosis_allocatable(socket_nid, ring_name)
        req_in_rad = sorted(allocatable & req_missing, key=int)
        unalloc_nots = [
            (nid, _invoker_node_heuristic(nid))
            for nid in allocatable
            if geom.is_notable_passive(nid)
            and nid not in base_set
            and nid not in req_in_rad
            and _invoker_node_heuristic(nid) >= 12.0
        ]
        if not unalloc_nots and not req_in_rad:
            continue
        unalloc_nots.sort(key=lambda x: (-x[1], int(x[0])))
        top_nids = tuple(sorted([nid for nid, _ in unalloc_nots[:2]], key=int))
        # Pick the mildest resistance penalty that still fits the tier's single-jewel price cap
        best_cm: je.ControlledMetamorphosisJewel | None = None
        for pen in sorted(cm_pens, reverse=True):
            cand_cm = je.ControlledMetamorphosisJewel(
                ring_name=ring_name, socket_nid=socket_nid, all_ele_res_penalty=pen
            )
            if je.is_jewel_legal_for_tier(
                cand_cm,
                tier,
                geom=geom,
                meta_skills=v7sim.INVOKER_META_SKILLS,
                meta_keystones=je.DEFAULT_META_KEYSTONES,
                build_dump_stats=v7sim.INVOKER_BUILD_DUMP_STATS,
                meta_notables=je.DEFAULT_META_NOTABLES,
                good_notables=v7sim.INVOKER_GOOD_NOTABLES,
            ):
                best_cm = cand_cm
                break
        if best_cm is not None:
            if req_in_rad:
                _add(best_cm, tuple(req_in_rad))
                if top_nids:
                    _add(best_cm, tuple(sorted(set(req_in_rad) | {top_nids[0]}, key=int)))
            elif top_nids:
                _add(best_cm, (top_nids[0],))
                if len(top_nids) >= 2:
                    _add(best_cm, top_nids)

    # 4. Time-Lost Jewels (verbatim PoE2DB grants, Small/Greater/Grand, of Potency/Supremacy, Desecrated)
    g_sap_es = je.TimeLostGrant(
        "energy_shield", 3.0, "prefix", "small", name="Shimmering", mod_family="EnergyShieldPercent"
    )
    g_sap_ele = je.TimeLostGrant(
        "elemental_damage", 2.0, "prefix", "small", name="Prismatic", mod_family="ElementalDamagePercent"
    )
    g_sap_dag = je.TimeLostGrant(
        "damage_dagger", 2.0, "prefix", "small", name="Lethal", mod_family="SpecificWeaponDamage"
    )
    g_sap_cm = je.TimeLostGrant(
        "critical_damage", 9.0, "suffix", "notable", name="of Potency", mod_family="CriticalStrikeMultiplier"
    )
    g_em_atk = je.TimeLostGrant("attack_damage", 2.0, "prefix", "small", name="Combat", mod_family="AttackDamage")
    g_em_as = je.TimeLostGrant(
        "attack_speed", 2.0, "suffix", "notable", name="of Alacrity", mod_family="IncreasedAttackSpeed"
    )
    g_em_cm = je.TimeLostGrant(
        "critical_damage", 9.0, "suffix", "notable", name="of Potency", mod_family="CriticalStrikeMultiplier"
    )
    g_desc_def = je.TimeLostGrant(
        "armour_evasion_energy_shield",
        3.0,
        "prefix",
        "notable",
        name="Lightless",
        mod_family="AbyssRadiusJewelMod",
        description_match="Global Armour, Evasion and Energy Shield",
    )
    g_desc_mce = je.TimeLostGrant(
        "mana_cost_efficiency",
        3.0,
        "suffix",
        "notable",
        name="of the Lightless",
        mod_family="AbyssRadiusJewelMod",
        description_match="Mana Cost Efficiency",
    )
    tl_specs = [
        # Budget Small Time-Lost (<= 2 Div — Early legal!)
        je.TimeLostJewel("Sapphire", socket_nid, "small", small_effect_pct=18.0, small_grants=(g_sap_es,)),
        je.TimeLostJewel("Sapphire", socket_nid, "small", notable_effect_pct=18.0, small_grants=(g_sap_es,)),
        je.TimeLostJewel("Emerald", socket_nid, "small", small_grants=(g_em_atk,), notable_grants=(g_em_as,)),
        je.TimeLostJewel("Sapphire", socket_nid, "small", small_grants=(g_sap_es,), notable_grants=(g_sap_cm,)),
        # Greater (Medium radius) Time-Lost (Mid/Late/Chase)
        je.TimeLostJewel(
            "Sapphire",
            socket_nid,
            "medium",
            small_effect_pct=20.0,
            small_grants=(g_sap_es,),
            notable_grants=(g_sap_cm,),
        ),
        je.TimeLostJewel(
            "Sapphire",
            socket_nid,
            "medium",
            notable_effect_pct=22.0,
            small_grants=(g_sap_es,),
            notable_grants=(g_sap_cm,),
        ),
        je.TimeLostJewel(
            "Emerald",
            socket_nid,
            "medium",
            notable_effect_pct=22.0,
            small_grants=(g_em_atk,),
            notable_grants=(g_em_as,),
        ),
        je.TimeLostJewel(
            "Sapphire", socket_nid, "medium", small_effect_pct=24.0, notable_effect_pct=24.0, small_grants=(g_sap_es,)
        ),
        je.TimeLostJewel(
            "Sapphire", socket_nid, "medium", small_effect_pct=24.0, notable_effect_pct=24.0, small_grants=(g_sap_dag,)
        ),
        je.TimeLostJewel(
            "Emerald", socket_nid, "medium", small_effect_pct=24.0, notable_effect_pct=24.0, small_grants=(g_em_atk,)
        ),
        # Grand (Large radius, -25% small effect penalty!) Time-Lost (Late/Chase)
        je.TimeLostJewel(
            "Sapphire",
            socket_nid,
            "large",
            notable_effect_pct=24.0,
            small_grants=(g_sap_es,),
            notable_grants=(g_sap_cm,),
        ),
        je.TimeLostJewel(
            "Sapphire",
            socket_nid,
            "large",
            notable_effect_pct=24.0,
            small_grants=(g_sap_ele,),
            desecrated_mod=g_desc_mce,
        ),
        je.TimeLostJewel(
            "Emerald", socket_nid, "large", notable_effect_pct=24.0, small_grants=(g_em_atk,), notable_grants=(g_em_as,)
        ),
        je.TimeLostJewel(
            "Emerald",
            socket_nid,
            "large",
            notable_effect_pct=24.0,
            notable_grants=(g_em_cm,),
            desecrated_mod=g_desc_def,
        ),
        je.TimeLostJewel(
            "Diamond", socket_nid, "medium", small_effect_pct=24.0, notable_effect_pct=24.0, small_grants=(g_sap_es,)
        ),
    ]
    for tl in tl_specs:
        _add(tl)

    # 5. Prism of Belief (+1/+2/+3 Shadow Assault & budget +1/+2 Whispers — tier-gated via INVOKER_META_SKILLS!)
    for sk_nm, lvs in (("Shadow Assault", (1, 2, 3)), ("Whispers of the Damned", (1, 2))):
        for lv_bonus in lvs:
            _add(je.PrismOfBeliefJewel(skill_name=sk_nm, level_bonus=lv_bonus, socket_nid=socket_nid))

    # 6. Flesh Crucible (ONLY keystones in SUPPORTED_FLESH_CRUCIBLE_KEYSTONES with complete upside+downside modeling!)
    for ks_name, pen_type, pen_pct in (
        ("Chaos Inoculation", "less_life", 15.0),
        ("Mind Over Matter", "less_ms", 12.0),
        ("Resolute Technique", "less_ms", 12.0),
    ):
        assert ks_name in v7sim.SUPPORTED_FLESH_CRUCIBLE_KEYSTONES
        _add(
            je.FleshCrucibleJewel(
                keystone_name=ks_name, penalty_type=pen_type, penalty_pct=pen_pct, socket_nid=socket_nid
            )
        )

    # 7. Megalomaniac (2 or 3 distinct anointable notables NOT already allocated on tree or amulet!)
    meta_not_nids = {
        geom.resolve_anointable_notable_nid(nm)
        for nm in je.DEFAULT_META_NOTABLES
        if nm in geom.anointable_notable_names
    }
    good_not_nids = {
        geom.resolve_anointable_notable_nid(nm)
        for nm in v7sim.INVOKER_GOOD_NOTABLES
        if nm in geom.anointable_notable_names
    }
    unalloc_anoint: list[tuple[float, str, str]] = []
    for nid, n_obj in geom.anointable_notables.items():
        if nid in base_set or nid == anoint_nid:
            continue
        nm = str(n_obj.get("name", ""))
        if not nm or nm in geom.ambiguous_anointable_notable_names:
            continue
        hv = _invoker_node_heuristic(nid)
        if hv >= 12.0:
            unalloc_anoint.append((hv, nm, nid))
    unalloc_anoint.sort(key=lambda x: (-x[0], x[1]))

    off_meta_nots = [nm for _, nm, nid in unalloc_anoint if nid not in meta_not_nids and nid not in good_not_nids][:5]
    good_only_nots = [nm for _, nm, nid in unalloc_anoint if nid in good_not_nids and nid not in meta_not_nids][:6]
    meta_only_nots = [nm for _, nm, nid in unalloc_anoint if nid in meta_not_nids][:5]

    mega_tuples: list[tuple[str, ...]] = []
    if len(off_meta_nots) >= 2:
        mega_tuples.append((off_meta_nots[0], off_meta_nots[1]))
    if len(off_meta_nots) >= 3:
        mega_tuples.append((off_meta_nots[0], off_meta_nots[1], off_meta_nots[2]))
    if good_only_nots and off_meta_nots:
        mega_tuples.append((good_only_nots[0], off_meta_nots[0]))
    if len(good_only_nots) >= 2:
        mega_tuples.append((good_only_nots[0], good_only_nots[1]))
    if len(good_only_nots) >= 3:
        mega_tuples.append((good_only_nots[0], good_only_nots[1], good_only_nots[2]))
    if meta_only_nots and off_meta_nots:
        mega_tuples.append((meta_only_nots[0], off_meta_nots[0]))
    if meta_only_nots and good_only_nots:
        mega_tuples.append((meta_only_nots[0], good_only_nots[0]))
    if meta_only_nots and len(good_only_nots) >= 2:
        mega_tuples.append((meta_only_nots[0], good_only_nots[0], good_only_nots[1]))
    if len(meta_only_nots) >= 2:
        mega_tuples.append((meta_only_nots[0], meta_only_nots[1]))
    if len(meta_only_nots) >= 2 and good_only_nots:
        mega_tuples.append((meta_only_nots[0], meta_only_nots[1], good_only_nots[0]))
    if len(meta_only_nots) >= 3:
        mega_tuples.append((meta_only_nots[0], meta_only_nots[1], meta_only_nots[2]))
    for mt in mega_tuples:
        _add(je.MegalomaniacJewel(notables=mt, socket_nid=socket_nid))

    # 8. Against the Darkness (Small 840.0 radius, 2 active 1.0 mods)
    atd_pairs = [
        (("small_flat_life", 8.0), ("small_reduced_freeze_dur", 6.0)),
        (("small_flat_life", 8.0), ("small_chaos_res", 3.0)),
        (("notable_extra_cold", 3.0), ("small_reduced_freeze_dur", 5.0)),
        (("notable_extra_cold", 4.0), ("small_flat_life", 8.0)),
        (("notable_extra_cold", 4.0), ("notable_pct_int", 3.0)),
        (("notable_extra_cold", 4.0), ("notable_max_cold_res", 1.0)),
        (("notable_extra_cold", 4.0), ("notable_extra_lightning", 4.0)),
        (("notable_extra_cold", 4.0), ("notable_extra_chaos", 4.0)),
    ]
    for (k1, v1), (k2, v2) in atd_pairs:
        _add(
            je.AgainstTheDarknessJewel(
                socket_nid=socket_nid,
                mods=(je.AgainstTheDarknessModRoll(k1, v1), je.AgainstTheDarknessModRoll(k2, v2)),
            )
        )

    # 9. Heart of the Well (exact 2 Desecrated prefixes + 2 Desecrated suffixes)
    hotw_specs = [
        # Budget Early/Mid rolls
        (
            (("mana_regen_moving", 25.0), ("mana_cost_efficiency", 12.0)),
            (("mana_regen_rate", 6.0), ("stun_threshold", 8.0)),
        ),
        (
            (("extra_cold", 11.0), ("mana_cost_efficiency", 12.0)),
            (("mana_regen_rate", 7.0), ("stun_threshold", 8.0)),
        ),
        (
            (("es_body_armour", 52.0), ("mana_cost_efficiency", 14.0)),
            (("crit_damage_bonus", 10.0), ("stun_threshold", 8.0)),
        ),
        (
            (("extra_cold", 12.0), ("es_body_armour", 52.0)),
            (("mana_regen_rate", 7.0), ("ele_ailment_threshold", 10.0)),
        ),
        # Late rolls (<= 75 Div)
        (
            (("extra_cold", 14.0), ("es_body_armour", 58.0)),
            (("crit_damage_bonus", 11.0), ("mana_regen_rate", 8.0)),
        ),
        (
            (("extra_cold", 14.0), ("skill_speed", 7.0)),
            (("crit_damage_bonus", 11.0), ("damage_taken_from_mana", 3.0)),
        ),
        # Chase rolls (<= 400 Div)
        (
            (("extra_cold", 15.0), ("es_body_armour", 60.0)),
            (("crit_damage_bonus", 12.0), ("attack_speed", 3.0)),
        ),
        (
            (("extra_cold", 15.0), ("extra_lightning", 15.0)),
            (("crit_damage_bonus", 12.0), ("attack_speed", 3.0)),
        ),
        (
            (("extra_cold", 15.0), ("lightning_lucky", 25.0)),
            (("crit_damage_bonus", 12.0), ("attack_speed", 3.0)),
        ),
        (
            (("es_body_armour", 60.0), ("all_max_ele_res", 1.0)),
            (("crit_damage_bonus", 12.0), ("attack_speed", 3.0)),
        ),
    ]
    for prefs, sufs in hotw_specs:
        _add(
            je.HeartOfTheWellJewel(
                socket_nid=socket_nid,
                prefixes=tuple(je.HeartOfTheWellModRoll(k, v) for k, v in prefs),
                suffixes=tuple(je.HeartOfTheWellModRoll(k, v) for k, v in sufs),
            )
        )

    return raw_cands


def optimize_invoker_jewels(
    tier: str,
    base_tree_nodes: Sequence[str],
    *,
    variant_key: str | None = None,
    sup_key: str | None = None,
    amulet_anoint: str | int | None = "Celestial Concoction",
    lavianga_roll_pct: float = 75.0,
    top_per_socket: int = 7,
    top_joint_full_verify: int = 8,
    protected_nodes: Iterable[str | int] | None = None,
    required_disconnected_nodes: Iterable[str | int] | None = None,
) -> dict:
    """
    Deterministic, tier-budget-compliant jewel loadout optimizer across all 8 unique & Time-Lost
    families plus Standard Rare Jewels for Invoker Dagger.

    Enforces `Limit: 1`, distinct allocated sockets, resistance caps, hard static Life+ES pool floors,
    0-OOM sustain, exact passive point budget (trimming lowest-value unprotected base leaves for disconnected
    `From Nothing` / `Controlled Metamorphosis` picks while preserving `protected_nodes` and
    `required_disconnected_nodes` for strict 0-respec `Stage s ⊂ Stage s+1` nesting), and per-jewel + total
    tier Divine caps.
    """
    if tier not in je.TIER_JEWEL_BUDGETS:
        raise ValueError(f"Unknown tier {tier!r}; expected one of {sorted(je.TIER_JEWEL_BUDGETS)}")
    default_vk, default_spk = DEFAULT_TIER_VARIANT_SUP[tier]
    vk = variant_key or default_vk
    spk = sup_key or default_spk
    geom = je.get_default_geometry()
    budget_cap = je.TIER_JEWEL_BUDGETS[tier]

    base_nodes = sorted((str(n) for n in base_tree_nodes), key=int)
    base_set = set(base_nodes)
    sockets = sorted([n for n in base_nodes if geom.is_regular_jewel_socket(n)], key=int)
    if not sockets:
        raise ValueError(f"No allocated regular jewel sockets in base_tree_nodes for tier {tier!r}")
    required_disc_set = {str(n) for n in (required_disconnected_nodes or ())}
    req_missing = required_disc_set - base_set
    protected_base = set(sockets) | {str(n) for n in (protected_nodes or ())} | (required_disc_set & base_set)

    # Baseline: all sockets filled with standard rare jewels
    baseline_jewels = [_baseline_rare_jewel(tier, sid) for sid in sockets]
    baseline_res = v7sim.eval_v7_build(
        base_nodes,
        vk,
        tier,
        spk,
        detailed=True,
        lavianga_roll_pct=lavianga_roll_pct,
        full_cycles=True,
        enforce_pool_floor=True,
        jewel_loadout=baseline_jewels,
        amulet_anoint=amulet_anoint,
    )
    baseline_score = baseline_res["score"] if baseline_res is not None else -1.0

    # Cache trimmed base trees by count of disconnected nodes
    trim_cache: dict[int, list[str] | None] = {0: base_nodes}

    def _get_trimmed(n_disc: int) -> list[str] | None:
        if n_disc not in trim_cache:
            trim_cache[n_disc] = _trim_base_leaves_for_disconnected(base_nodes, n_disc, protected_base)
        return trim_cache[n_disc]

    def _price_of(jw: je.Jewel) -> float:
        return je.estimate_jewel_price_div(
            jw,
            geom=geom,
            meta_skills=v7sim.INVOKER_META_SKILLS,
            meta_keystones=je.DEFAULT_META_KEYSTONES,
            build_dump_stats=v7sim.INVOKER_BUILD_DUMP_STATS,
            meta_notables=je.DEFAULT_META_NOTABLES,
            good_notables=v7sim.INVOKER_GOOD_NOTABLES,
        )

    # Stage 1: Per-socket screening across all 9 families (always scored against rare baseline in other sockets!)
    shortlist_per_socket: list[list[tuple[float, float, je.Jewel, tuple[str, ...]]]] = []
    family_best_preview: dict[str, dict[str, object]] = {}

    for s_idx, sid in enumerate(sockets):
        cands = _generate_socket_jewel_candidates(
            tier, sid, base_nodes, geom, amulet_anoint=amulet_anoint, required_disc=required_disc_set
        )
        scored_here: list[tuple[float, float, je.Jewel, tuple[str, ...]]] = []
        best_by_fam: dict[str, tuple[float, float, je.Jewel, tuple[str, ...]]] = {}
        best_synergy_by_fam: dict[str, tuple[float, float, je.Jewel, tuple[str, ...]]] = {}
        req_preserving: list[tuple[float, float, je.Jewel, tuple[str, ...]]] = []

        for jw, disc in cands:
            trimmed = _get_trimmed(len(disc))
            if trimmed is None:
                continue
            trial = list(baseline_jewels)
            trial[s_idx] = jw
            price = _price_of(jw)
            # Every `jw` already passed single-jewel `is_jewel_legal_for_tier`; screen against the full rare
            # baseline (never empty other sockets!) with only the total-loadout price cap deferred to Stage 2/3.
            sc = v7sim.eval_v7_build(
                trimmed,
                vk,
                tier,
                spk,
                detailed=False,
                lavianga_roll_pct=lavianga_roll_pct,
                full_cycles=False,
                enforce_pool_floor=True,
                jewel_loadout=trial,
                disconnected_nodes=disc,
                amulet_anoint=amulet_anoint,
                enforce_jewel_tier_budget=False,
            )
            if sc is None:
                # Still allow pure-offense jewels (e.g., Prism of Belief +3 SA) into Stage 2 joint search
                # so they can pair with a defensive jewel (Heart of the Well / Megalomaniac) to pass POOL_FLOORS!
                sc_syn = v7sim.eval_v7_build(
                    trimmed,
                    vk,
                    tier,
                    spk,
                    detailed=False,
                    lavianga_roll_pct=lavianga_roll_pct,
                    full_cycles=False,
                    enforce_pool_floor=False,
                    jewel_loadout=trial,
                    disconnected_nodes=disc,
                    amulet_anoint=amulet_anoint,
                    enforce_jewel_tier_budget=False,
                )
                if sc_syn is not None:
                    syn_entry = (float(sc_syn), price, jw, disc)
                    prev_syn = best_synergy_by_fam.get(jw.family)
                    if prev_syn is None or sc_syn > prev_syn[0]:
                        best_synergy_by_fam[jw.family] = syn_entry
                    if req_missing and (set(disc) & req_missing):
                        req_preserving.append(syn_entry)
                continue
            entry = (float(sc), price, jw, disc)
            scored_here.append(entry)
            if req_missing and (set(disc) & req_missing):
                req_preserving.append(entry)
            prev = best_by_fam.get(jw.family)
            if prev is None or sc > prev[0]:
                best_by_fam[jw.family] = entry
            prev_global = family_best_preview.get(jw.family)
            if prev_global is None or sc > float(prev_global["fast_score"]):
                family_best_preview[jw.family] = {
                    "fast_score": round(float(sc), 4),
                    "est_price_div": price,
                    "socket_nid": sid,
                    "disconnected_nodes": list(disc),
                    "jewel": v7sim.serialize_jewel(jw),
                }

        scored_here.sort(key=lambda x: (-x[0], x[1], x[2].family))
        req_preserving.sort(key=lambda x: (-x[0], x[1], x[2].family))
        # Retain top overall + best candidate from every family + any candidate covering prior-stage disconnected nodes
        kept: list[tuple[float, float, je.Jewel, tuple[str, ...]]] = []
        seen_sig: set[str] = set()
        synergy_additions = [v for k, v in best_synergy_by_fam.items() if k not in best_by_fam]
        for item in (
            list(scored_here[:top_per_socket])
            + list(best_by_fam.values())
            + synergy_additions
            + list(req_preserving[:4])
        ):
            sig = json.dumps([v7sim.serialize_jewel(item[2]), list(item[3])], sort_keys=True)
            if sig not in seen_sig:
                seen_sig.add(sig)
                kept.append(item)
        if not kept:
            kept.append((baseline_score, _price_of(baseline_jewels[s_idx]), baseline_jewels[s_idx], ()))
        shortlist_per_socket.append(kept)

    # Stage 2: Joint combination search across all allocated sockets enforcing Limit: 1, 0-respec nesting & total Divine cap
    joint_scored: list[tuple[float, float, list[je.Jewel], list[str], list[str]]] = []
    for combo in itertools.product(*shortlist_per_socket):
        total_p = round(sum(item[1] for item in combo), 2)
        if total_p > budget_cap.max_total_div:
            continue
        # Enforce Limit: 1 per unique family
        fams_seen: set[str] = set()
        dup_unique = False
        for item in combo:
            jw = item[2]
            if jw.unique_limit == 1:
                if jw.family in fams_seen:
                    dup_unique = True
                    break
                fams_seen.add(jw.family)
        if dup_unique:
            continue
        disc_union = sorted({nid for item in combo for nid in item[3]}, key=int)
        trimmed = _get_trimmed(len(disc_union))
        if trimmed is None:
            continue
        if required_disc_set and not required_disc_set.issubset(set(disc_union) | set(trimmed)):
            continue
        loadout = [item[2] for item in combo]
        sc = v7sim.eval_v7_build(
            trimmed,
            vk,
            tier,
            spk,
            detailed=False,
            lavianga_roll_pct=lavianga_roll_pct,
            full_cycles=False,
            enforce_pool_floor=True,
            jewel_loadout=loadout,
            disconnected_nodes=disc_union,
            amulet_anoint=amulet_anoint,
        )
        if sc is None:
            continue
        joint_scored.append((float(sc), total_p, loadout, trimmed, disc_union))

    joint_scored.sort(key=lambda x: (-x[0], x[1]))

    # Stage 3: Full 30-cycle verification of top joint loadouts against hard acceptance gate
    best_res: dict | None = None
    best_loadout: list[je.Jewel] = baseline_jewels
    best_base: list[str] = base_nodes
    best_disc: list[str] = []
    best_price: float = round(sum(_price_of(j) for j in baseline_jewels), 2)

    for _, total_p, loadout, trimmed, disc_union in joint_scored[:top_joint_full_verify]:
        res = v7sim.eval_v7_build(
            trimmed,
            vk,
            tier,
            spk,
            detailed=True,
            lavianga_roll_pct=lavianga_roll_pct,
            full_cycles=True,
            enforce_pool_floor=True,
            jewel_loadout=loadout,
            disconnected_nodes=disc_union,
            amulet_anoint=amulet_anoint,
        )
        if not passes_hard_acceptance(res, tier):
            continue
        assert res is not None
        if best_res is None or res["score"] > best_res["score"]:
            best_res = res
            best_loadout = loadout
            best_base = trimmed
            best_disc = disc_union
            best_price = total_p

    if best_res is None:
        baseline_price = round(sum(_price_of(j) for j in baseline_jewels), 2)
        if (
            passes_hard_acceptance(baseline_res, tier)
            and baseline_price <= budget_cap.max_total_div
            and required_disc_set.issubset(base_set)
        ):
            best_res = baseline_res
            best_loadout = baseline_jewels
            best_base = base_nodes
            best_disc = []
            best_price = baseline_price
        else:
            raise RuntimeError(
                f"No legal jewel loadout passed hard acceptance (sustain_ok + oom==0 + pool>={v7sim.POOL_FLOORS[tier]}) "
                f"for tier {tier!r} (baseline_ok={passes_hard_acceptance(baseline_res, tier)}, "
                f"required_disc_missing={sorted(req_missing, key=int)})"
            )

    assert best_res is not None
    return {
        "tier": tier,
        "variant": vk,
        "supports": spk,
        "sockets": sockets,
        "winning_loadout": best_loadout,
        "serialized_loadout": [v7sim.serialize_jewel(j) for j in best_loadout],
        "base_nodes": best_base,
        "disconnected_nodes": best_disc,
        "total_price_div": best_price,
        "per_jewel_prices": [_price_of(j) for j in best_loadout],
        "budget_cap_single_div": budget_cap.max_single_div,
        "budget_cap_total_div": budget_cap.max_total_div,
        "baseline_rare_score": baseline_score,
        "winning_score": best_res["score"],
        "eval_result": best_res,
        "family_best_preview": family_best_preview,
    }


def main() -> None:
    print("=== PHASE 1: FULL-SIM CHASE (119p, Pool>=7000, Median 75% Lavianga) ===")
    chase_profiles = [
        ("v8_chase_eff2_cc2_vorana_ea2_rig2", 119),
        ("v8_chase_cc2_vorana_ea2_rig2_ib2", 119),
    ]
    ctx = multiprocessing.get_context("fork")
    chase_res = {}
    with ProcessPoolExecutor(max_workers=2, mp_context=ctx) as ex:
        for spk, res, tm, dt in ex.map(optimize_chase_profile, chase_profiles):
            chase_res[spk] = (res, tm)
            n_not, n_attr, cyc, dead = tm
            print(
                f"  [{spk:<34}] sc={res['score']:6.3f} | Ecl={res['offense']['ecl_burst_dps'] / 1e6:5.2f}M "
                f"Sust={res['offense']['sustained_boss_dps'] / 1e6:5.2f}M Uber={res['offense']['ttk_uber_22m']:4.1f}s "
                f"Pool={res['defenses']['pool']} EleMH={res['defenses']['ele_mh']} | "
                f"Mana={res['sustain']['mana_cost_norm']}/{res['sustain']['rec_norm']} OOM={res['sustain']['oom_events']} OK={res['sustain']['sustain_ok']} | "
                f"Not={n_not} Trav={n_attr} ({100 * n_attr / 119:.1f}%) Cyc={cyc} Dead={dead} ({dt}s)",
                flush=True,
            )

    # Pick highest-scoring LEGAL Chase winner (hard gate: sustain_ok=True, oom=0, pool>=7000)!
    legal_chase = [
        (res["score"], spk, res, tm) for spk, (res, tm) in chase_res.items() if passes_hard_acceptance(res, "chase")
    ]
    assert legal_chase, (
        f"No Chase profile passed hard acceptance gate (sustain_ok + pool>={v7sim.POOL_FLOORS['chase']})!"
    )
    legal_chase.sort(key=lambda x: -x[0])
    _, win_chase_spk, win_chase, win_chase_tm = legal_chase[0]
    print(
        f"\n>>> CHASE WINNER: {win_chase_spk} (score={win_chase['score']}, Pool={win_chase['defenses']['pool']}, Sust={win_chase['offense']['sustained_boss_dps'] / 1e6:.2f}M, Ecl={win_chase['offense']['ecl_burst_dps'] / 1e6:.2f}M)"
    )
    print(f"    Notables ({len(win_chase['notables'])}): {win_chase['notables']}")

    print("\n=== PHASE 2: ZERO-RESPEC NESTED ENDGAME PRUNING (Early 98 ⊂ Mid 108 ⊂ Late 115 ⊂ Chase 119) ===")
    # Test all 3 Late support profiles on nested Late (115p) ⊂ Chase (119p)
    late_cands = []
    for lspk in [
        "v8_late_eff2_cc2_vorana_ea2_rapid2",
        "v8_late_eff2_cc2_vorana_ea2_ib2",
        "v8_late_cc2_vorana_ea2_rapid2_ib2",
    ]:
        lnodes, lres, ltm = nested_prune_endgame(win_chase["nodes"], 115, "v8_ele_honed", "late", lspk, req_jewels=2)
        print(
            f"  Late [{lspk:<34}] sc={lres['score']:6.3f} | Ecl={lres['offense']['ecl_burst_dps'] / 1e6:5.2f}M "
            f"Sust={lres['offense']['sustained_boss_dps'] / 1e6:5.2f}M Pool={lres['defenses']['pool']} "
            f"Mana={lres['sustain']['mana_cost_norm']}/{lres['sustain']['rec_norm']} OK={lres['sustain']['sustain_ok']} tm={ltm}",
            flush=True,
        )
        if passes_hard_acceptance(lres, "late"):
            late_cands.append((lres["score"], lspk, lnodes, lres, ltm))
    assert late_cands, f"No Late profile passed hard acceptance gate (sustain_ok + pool>={v7sim.POOL_FLOORS['late']})!"
    late_cands.sort(key=lambda x: -x[0])
    _, _win_late_spk, late_nodes, win_late, late_tm = late_cands[0]

    mid_nodes, win_mid, mid_tm = nested_prune_endgame(
        late_nodes, 108, "v8_ele_honed", "mid", "v8_eff2_cc2_ea2_rapid2_ib2", req_jewels=2
    )
    assert passes_hard_acceptance(win_mid, "mid"), (
        f"Mid failed hard acceptance gate (sustain_ok + pool>={v7sim.POOL_FLOORS['mid']}): pool={win_mid['defenses']['pool']}"
    )
    early_nodes, win_early, early_tm = nested_prune_endgame(
        mid_nodes, 98, "v8_ele_early", "early", "v8_eff2_cc2_ea2_rapid2_ib2", req_jewels=2
    )
    assert passes_hard_acceptance(win_early, "early"), (
        f"Early failed hard acceptance gate (sustain_ok + pool>={v7sim.POOL_FLOORS['early']}): pool={win_early['defenses']['pool']}"
    )
    for lbl, r, tm in [
        ("Early (98p)", win_early, early_tm),
        ("Mid  (108p)", win_mid, mid_tm),
        ("Late (115p)", win_late, late_tm),
        ("Chase(119p)", win_chase, win_chase_tm),
    ]:
        n_not, n_attr, cyc, dead = tm
        print(
            f"  FINAL {lbl}: [{r['supports']:<34}] sc={r['score']:6.3f} | Ecl={r['offense']['ecl_burst_dps'] / 1e6:5.2f}M "
            f"Sust={r['offense']['sustained_boss_dps'] / 1e6:5.2f}M Uber={r['offense']['ttk_uber_22m']:4.1f}s "
            f"Pool={r['defenses']['pool']} EleMH={r['defenses']['ele_mh']} | "
            f"Mana={r['sustain']['mana_cost_norm']}/{r['sustain']['rec_norm']} OOM={r['sustain']['oom_events']} Lav75={r['sustain']['lav75_stress_ok']} | "
            f"Not={n_not} Trav={n_attr} ({100 * n_attr / r['points']:.1f}%) Cyc={cyc} Dead={dead}",
            flush=True,
        )

    print("\n=== PHASE 3: ZERO-RESPEC NESTED CAMPAIGN (Act 1 ⊂ ... ⊂ Act 6 ⊂ Early 98p) ===")
    camp = build_nested_campaign(early_nodes)
    for s in range(1, 7):
        n_not, n_attr, cyc, dead = tree_metrics(camp[s])
        nots = [v10.EFF_NODES[n].get("name") for n in camp[s] if v10.EFF_NODES[n].get("isNotable")]
        print(
            f"  Act {s} ({len(camp[s]):2d}p): Not={n_not:2d} Trav={n_attr:2d} ({100 * n_attr / len(camp[s]):4.1f}%) Cyc={cyc} Dead={dead} | {nots}"
        )

    print(
        "\n=== PHASE 2B: SEQUENTIAL 0-RESPEC UNIQUE & TIME-LOST JEWEL OPTIMIZATION (Act 6 ⊂ Early ⊂ Mid ⊂ Late ⊂ Chase) ==="
    )
    prev_protected_base: set[str] = set(camp[6])
    prev_required_disc: set[str] = set()
    final_by_tier: dict[str, dict] = {}
    for tier_k, r_obj in [
        ("early", win_early),
        ("mid", win_mid),
        ("late", win_late),
        ("chase", win_chase),
    ]:
        jopt = optimize_invoker_jewels(
            tier_k,
            r_obj["nodes"],
            variant_key=r_obj["variant"],
            sup_key=r_obj["supports"],
            protected_nodes=prev_protected_base,
            required_disconnected_nodes=prev_required_disc,
        )
        next_all = set(jopt["base_nodes"]) | set(jopt["disconnected_nodes"])
        prev_all = prev_protected_base | prev_required_disc
        assert prev_all < next_all, (
            f"0-respec nesting broken at tier {tier_k}: lost {sorted(prev_all - next_all, key=int)}"
        )
        prev_protected_base = set(jopt["base_nodes"])
        prev_required_disc = set(jopt["disconnected_nodes"])
        final_obj = dict(jopt["eval_result"])
        final_obj["pre_jewel_score"] = r_obj["score"]
        final_obj["jewel_loadout"] = jopt["serialized_loadout"]
        final_obj["jewel_base_nodes"] = jopt["base_nodes"]
        final_obj["disconnected_nodes"] = jopt["disconnected_nodes"]
        final_obj["jewel_total_price_div"] = jopt["total_price_div"]
        final_obj["jewel_per_price_div"] = jopt["per_jewel_prices"]
        final_obj["jewel_eval_score"] = jopt["winning_score"]
        final_by_tier[tier_k] = final_obj
        fams = [j["family"] for j in jopt["serialized_loadout"]]
        print(
            f"  Jewels {tier_k:<5}: sc={jopt['winning_score']:.4f} (vs rare {jopt['baseline_rare_score']:.4f}) | "
            f"price={jopt['total_price_div']:.2f}/{jopt['budget_cap_total_div']:.0f} Div | "
            f"fams={fams} | disc={jopt['disconnected_nodes']}",
            flush=True,
        )

    res_fp = _P.INVOKER_RESULTS_JSON
    res_all = json.loads(res_fp.read_text())
    res_all["v8_2_nested"] = {
        "early": final_by_tier["early"],
        "mid": final_by_tier["mid"],
        "late": final_by_tier["late"],
        "chase": final_by_tier["chase"],
        "campaign_nodes": {str(k): v for k, v in camp.items()},
    }
    res_fp.write_text(json.dumps(res_all, indent=2) + "\n")
    print("\nSaved v8_2_nested to invoker_results.json!")


if __name__ == "__main__":
    main()
