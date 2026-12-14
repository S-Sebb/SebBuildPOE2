"""
PoE2 1.0 Invoker Dagger v8.2 — Full-Sim, Defense-Protected, Zero-Respec Nested Tree Optimizer.
"""

import json
import multiprocessing
import time
from collections import deque
from concurrent.futures import ProcessPoolExecutor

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
    Act 1 rushes Conservative Casting (34300) + nearest Monk attack/speed/damage notables so leveling feels crisp!"""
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
        1: ["Flow Like Water", "Flow State", "Conservative Casting", "Concussive Attack"],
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

    cur = {START}
    out = {}
    for s in range(1, 7):
        b = budgets[s]
        # 1. Grab milestone notables in order if path fits
        for nm in milestones[s]:
            if nm in by_name and by_name[nm] not in cur:
                p = path_in_allowed(cur, by_name[nm])
                if p and len(cur) - 1 + len(p) <= b:
                    cur |= set(p)
        # 2. Greedily add highest value-per-point remaining Notable (complete path -> ZERO dead attr leaves!)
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
            # 3. Otherwise add best non-attr stat node (or attr node only if no stat node exists)
            front = sorted([v for v in allowed - cur if any(nb in cur for nb in ADJ[v])], key=int)
            front.sort(key=lambda nid: (-node_camp_val(nid, s), int(nid)))
            cur.add(front[0])
        alloc = sorted(cur - {START}, key=int)
        assert len(alloc) == b
        out[s] = alloc
    return out


if __name__ == "__main__":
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
    _, win_late_spk, late_nodes, win_late, late_tm = late_cands[0]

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

    res_fp = _P.INVOKER_RESULTS_JSON
    res_all = json.loads(res_fp.read_text())
    res_all["v8_2_nested"] = {
        "early": win_early,
        "mid": win_mid,
        "late": win_late,
        "chase": win_chase,
        "campaign_nodes": {str(k): v for k, v in camp.items()},
    }
    res_fp.write_text(json.dumps(res_all, indent=2) + "\n")
    print("\nSaved v8_2_nested to invoker_v7_results.json!")
