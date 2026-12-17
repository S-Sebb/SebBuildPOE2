"""Reoptimize settled Invoker trees against the actual gear, links and travel maps."""

from __future__ import annotations

import math
from collections import deque
from concurrent.futures import ProcessPoolExecutor

from sebbuild_poe2.core import tree_opt_helpers as trees
from sebbuild_poe2.invoker import builder, optimizer, sim
from sebbuild_poe2.invoker import sim_base as graph

TIERS = ("early", "mid", "late", "chase")


def _proposals(current, required, pool, *, limit):
    """Route the current tree first and then attach alternative branches by distance."""
    root = graph.START_ID
    parent = {}
    for domain in (current, pool):
        queue = deque(sorted({root, *parent}, key=int))
        while queue:
            u = queue.popleft()
            for v in sorted(graph.ADJ.get(u, ()), key=int):
                if v in domain and v not in parent and v != root:
                    parent[v] = u
                    queue.append(v)
    goals = {i for i in parent if any(graph.RAW_NODES[i].get(k) for k in ("isNotable", "isKeystone", "isJewelSocket"))}
    weights = {i: optimizer._invoker_node_heuristic(i) for i in parent}
    result = trees.ranked_subtrees(
        root, parent, len(current), weights, attributes=graph.ATTR_NODES, targets=goals, required=required, limit=limit
    )
    seen = {frozenset(current), *result.candidates}
    # Also test a single full route at a time. This covers cases where the
    # best additive combinations all lose the same multiplicative interaction.
    if limit is not None:
        for _, route in trees.branch_exchange_candidates(
            current, root, graph.ADJ, pool - current, weights, protected=required, width=4
        ):
            if route <= pool:
                seen.add(frozenset(route))
    valid = []
    for route in seen:
        full = route | {root}
        if sum(len(full.intersection(graph.ADJ[i])) for i in full) != 2 * len(route):
            continue
        if not any(optimizer.audit_attribute_node_bloat(route)):
            valid.append(sorted(route, key=int))
    return result.count, sorted(valid)


def _replay(job):
    stage, rec, nodes, tmap, lesson = job
    if stage < 7:
        kw = {
            k: rec[k]
            for k in (
                "asc_nodes",
                "sa_supports",
                "bon_supports",
                "dagger_base",
                "weapon_style",
                "amulet_base",
                "accessory_profile",
                "herald_mode",
                "use_wind_dancer",
                "use_ghost_dance",
                "clarity_tier",
                "use_shroud_second_wind2",
            )
        }
        result = sim.eval_campaign_stage_build(
            stage,
            nodes,
            travel_map=tmap,
            karui_lesson=lesson,
            use_whispers=rec["has_whispers"],
            use_eclipse=rec["has_eclipse"],
            clear_skill_mode="blade_of_night",
            campaign_jewel_mod=tuple(rec["jewel_mod_stat"] or ("es_pct", 15.0)),
            enforce_sustain=True,
            **kw,
        )
        if (
            result
            and result["steady_no_flask_sustain_ok"]
            and not (result["clear_packs_failed"] or result["clear_tough_pack_failed"])
        ):
            return result["score"]
        return None
    tier = TIERS[stage - 7]
    result = optimizer._eval_endgame_record_on_tmap(rec, tier, tmap, detailed=False)
    if not optimizer.passes_hard_acceptance(result, tier):
        return None
    defense = result["defenses"]
    return (
        result["score"]
        + 45 * math.log(defense["ehp_combat"] / 10000)
        + 15 * math.log(defense["pob_default_total_ehp_est"] / 15000)
    )


def search_stage(pack: dict, stage: int, *, limit: int | None = 32, workers: int = 4) -> tuple[list[str], dict]:
    """Exact rooted-subtree screen plus combat replay. Return a proposal without mutating the pack.

    Freeze sockets, gear, links and the settled attribute plan. Replanning a
    shared attribute under one stage can invalidate an adjacent stage.
    """
    if stage not in range(1, 11):
        raise ValueError(stage)
    campaign = pack["campaign_nodes"]
    maps = builder.plan_10stage_travel_maps_for_results(pack)
    lesson = pack["early"]["karui_lesson"]
    if stage <= 6:
        rec = pack["campaign_stage_meta"][str(stage)]
        current = set(campaign[str(stage)])
        required = set(campaign.get(str(stage - 1), ()))
        pool = current | set(campaign[str(stage + 1)] if stage < 6 else pack["early"]["jewel_base_nodes"])
    else:
        tier = TIERS[stage - 7]
        rec = pack[tier]
        current = set(rec["jewel_base_nodes"])
        required = set()
        pool = set(current)
        for _ in range(4):
            for u in list(pool | {graph.START_ID}):
                for i in graph.ADJ[u]:
                    node = graph.RAW_NODES[i]
                    if (
                        node.get("stats")
                        and i != graph.START_ID
                        and not node.get("isKeystone")
                        and not node.get("isMastery")
                        and not node.get("ascendancyName")
                        and node.get("name") != rec["amulet_anoint"]
                        and "Projectile" not in node.get("name", "")
                        and optimizer._invoker_node_heuristic(i) > 0
                    ):
                        pool.add(i)
        pool.difference_update(rec["disconnected_nodes"])
    fixed = graph.ATTR_NODES | graph.JEWEL_NODES
    pool -= fixed - current
    required |= current & fixed
    required.update(i for i in current if graph.RAW_NODES[i].get("isKeystone"))
    count, candidates = _proposals(current, required, pool, limit=limit)
    jobs = []
    for nodes in candidates:
        trial = dict(pack)
        if stage <= 6:
            trial["campaign_nodes"] = {**campaign, str(stage): nodes}
            record = rec
        else:
            record = dict(
                rec, jewel_base_nodes=nodes, nodes=sorted(set(nodes) | set(rec["disconnected_nodes"]), key=int)
            )
            trial[tier] = record
        if 6 <= stage <= 8:
            e, m = trial["early"], trial["mid"]
            a6 = set(trial["campaign_nodes"]["6"])
            flips = sum(maps[6][i] != maps[7][i] for i in a6 & set(e["nodes"]) & graph.ATTR_NODES)
            asc = set(pack["campaign_stage_meta"]["6"]["asc_nodes"]) - set(e["asc_nodes"])
            if len(a6 - set(e["nodes"])) + flips + len(asc) > 10:
                continue
            if (
                optimizer._calc_early_to_mid_respec(
                    e["jewel_base_nodes"],
                    e["disconnected_nodes"],
                    e["asc_nodes"],
                    m["jewel_base_nodes"],
                    m["disconnected_nodes"],
                    m["asc_nodes"],
                    maps[7],
                    maps[8],
                )["total"]
                > 10
            ):
                continue
        # Only passive stats that affect attribute planning need another solve.
        if any(
            any(graph.NODE_STATS[i].get(k) for k in ("str", "dex", "int")) for i in current.symmetric_difference(nodes)
        ):
            try:
                if builder.plan_10stage_travel_maps_for_results(trial) != maps:
                    continue
            except (AssertionError, ValueError, RuntimeError):
                continue
        jobs.append((stage, record, nodes, maps[stage], lesson))
    if workers > 1 and len(jobs) > 8:
        with ProcessPoolExecutor(max_workers=workers) as executor:
            scores = list(executor.map(_replay, jobs, chunksize=4))
    else:
        scores = list(map(_replay, jobs))
    passing = [(s, set(job[2]) == current, job[2]) for s, job in zip(scores, jobs) if s is not None]
    if not passing:
        raise ValueError(f"No legal passive allocation for stage {stage}")
    score, _, winner = max(passing)
    return winner, {
        "rooted_subtrees": count,
        "proposal_limit": limit,
        "combat_replays": len(jobs),
        "passed": len(passing),
        "objective": round(score, 5),
        "removed": sorted(current - set(winner), key=int),
        "added": sorted(set(winner) - current, key=int),
    }


def refine_trees(pack: dict, *, workers: int = 4, limit: int = 24) -> None:
    """Work backwards from Act 6, then forwards from Early. Replay winners in budget finalization."""
    for stage in (*range(6, 0, -1), 7, 8, 9, 10):
        nodes, evidence = search_stage(pack, stage, workers=workers, limit=limit)
        if stage <= 6:
            key = f"act_{stage}"
            pack["campaign_nodes"][str(stage)] = nodes
        else:
            key = TIERS[stage - 7]
            rec = pack[key]
            rec["jewel_base_nodes"] = nodes
            rec["nodes"] = sorted(set(nodes) | set(rec["disconnected_nodes"]), key=int)
        pack["search_evidence"].setdefault(key, {})["passive_search"] = evidence
    campaign, joint = search_campaign_paths(pack, workers=workers)
    pack["campaign_nodes"] = campaign
    for number, stats in joint.items():
        pack["search_evidence"][f"act_{number}"]["joint_routes"] = stats


def search_campaign_paths(pack: dict, *, workers: int = 4, limit: int = 64) -> tuple[dict, dict]:
    """Jointly retime branches. Optimize over all nested chains of replayed candidates.

    Keep a path's score and predecessor for each ending allocation. This allows an
    individually weaker act to unlock stronger later acts without a single refund.
    """
    campaign = pack["campaign_nodes"]
    maps = builder.plan_10stage_travel_maps_for_results(pack)
    early = pack["early"]
    pool = set(early["jewel_base_nodes"]) | set(campaign["6"])
    fixed = graph.ATTR_NODES | graph.JEWEL_NODES
    jobs = []
    evidence = {}
    for stage in range(1, 7):
        key = str(stage)
        rec = pack["campaign_stage_meta"][key]
        current = set(campaign[key])
        count, candidates = _proposals(current, current & fixed, pool - (fixed - current), limit=limit)
        evidence[key] = {"rooted_subtrees": count, "proposal_limit": limit, "replayed": 0, "passed": 0}
        for nodes in candidates:
            # Preserve all three fixed attributes so the frozen maps are valid
            # for *any* combination, not just the one tested in isolation.
            if any(
                sum(graph.NODE_STATS[i].get(k, 0) for i in nodes) != sum(graph.NODE_STATS[i].get(k, 0) for i in current)
                for k in ("str", "dex", "int")
            ):
                continue
            if stage == 6:
                removed = len(set(nodes) - set(early["nodes"]))
                flips = sum(maps[6][i] != maps[7][i] for i in current & set(early["nodes"]) & graph.ATTR_NODES)
                if removed + flips + len(set(rec["asc_nodes"]) - set(early["asc_nodes"])) > 10:
                    continue
            jobs.append((stage, rec, nodes, maps[stage], early["karui_lesson"]))
            evidence[key]["replayed"] += 1
    if workers > 1:
        with ProcessPoolExecutor(max_workers=workers) as executor:
            scores = list(executor.map(_replay, jobs, chunksize=8))
    else:
        scores = list(map(_replay, jobs))
    paths = {frozenset(): (0.0, 0, [])}
    for stage in range(1, 7):
        layer = {}
        for job, score in zip(jobs, scores):
            if job[0] != stage or score is None:
                continue
            evidence[str(stage)]["passed"] += 1
            nodes = frozenset(job[2])
            best = max((prev for end, prev in paths.items() if end <= nodes), default=None)
            if best is not None:
                layer[nodes] = (best[0] + score, best[1] + int(nodes == set(campaign[str(stage)])), best[2] + [job[2]])
        if not layer:
            raise ValueError(f"No nested campaign path through Act {stage}")
        evidence[str(stage)]["reachable"] = len(layer)
        paths = layer
    return {str(i): ids for i, ids in enumerate(max(paths.values())[2], 1)}, evidence
