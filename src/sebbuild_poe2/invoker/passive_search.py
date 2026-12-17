"""Reoptimize settled Invoker trees against the actual gear, links and travel maps."""

from __future__ import annotations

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
            and optimizer.passes_campaign_flashy_herald_gate(result)
        ):
            return result["score"]
        return None
    tier = TIERS[stage - 7]
    result = optimizer._eval_endgame_record_on_tmap(rec, tier, tmap, detailed=False)
    if not optimizer.passes_endgame_acceptance(result, tier):
        return None
    return float(result["score"])


def search_stage(
    pack: dict, stage: int, *, limit: int | None = 32, workers: int = 4, reroute: bool = True
) -> tuple[list[str], dict]:
    """Exact rooted-subtree screen plus combat replay. Return a proposal without mutating the pack.

    Preserve gear, sockets and links. A new endgame route may change its own
    attributes only if all other stages retain their settled allocations.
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
        granted = {rec["amulet_anoint"]}
        for jewel in rec.get("jewel_loadout", ()):
            granted.update(jewel.get("notables", ()))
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
                        and node.get("name") not in granted
                        and "Projectile" not in node.get("name", "")
                        and (i in graph.ATTR_NODES or optimizer._invoker_node_heuristic(i) > 0)
                    ):
                        pool.add(i)
        pool.difference_update(rec["disconnected_nodes"])
    fixed = graph.JEWEL_NODES if reroute and stage >= 7 else graph.ATTR_NODES | graph.JEWEL_NODES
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
        planned = maps
        changes = current.symmetric_difference(nodes)
        if changes & graph.ATTR_NODES or any(
            any(graph.NODE_STATS[i].get(k) for k in ("str", "dex", "int")) for i in changes
        ):
            try:
                planned = builder.plan_10stage_travel_maps_for_results(trial)
            except (AssertionError, ValueError, RuntimeError):
                continue
            if any(planned[i] != maps[i] for i in maps if i != stage):
                continue
        if 6 <= stage <= 8:
            e, m = trial["early"], trial["mid"]
            a6 = set(trial["campaign_nodes"]["6"])
            flips = sum(planned[6][i] != planned[7][i] for i in a6 & set(e["nodes"]) & graph.ATTR_NODES)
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
                    planned[7],
                    planned[8],
                )["total"]
                > 10
            ):
                continue
        jobs.append((stage, record, nodes, planned[stage], lesson))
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
        nodes, evidence = search_stage(pack, stage, workers=workers, limit=limit, reroute=False)
        if stage <= 6:
            key = f"act_{stage}"
            pack["campaign_nodes"][str(stage)] = nodes
        else:
            key = TIERS[stage - 7]
            rec = pack[key]
            rec["jewel_base_nodes"] = nodes
            rec["nodes"] = sorted(set(nodes) | set(rec["disconnected_nodes"]), key=int)
        pack["search_evidence"].setdefault(key, {})["passive_search"] = evidence
    # Use a separate pass so a beam full of unaffordable attribute reroutes
    # cannot crowd out exchanges that work with the original travel map.
    for stage in range(10, 6, -1):
        key = TIERS[stage - 7]
        nodes, evidence = search_stage(pack, stage, workers=workers, limit=limit)
        rec = pack[key]
        rec["jewel_base_nodes"] = nodes
        rec["nodes"] = sorted(set(nodes) | set(rec["disconnected_nodes"]), key=int)
        pack["search_evidence"][key]["reroute_search"] = evidence
    campaign, joint = search_campaign_paths(pack, workers=workers)
    pack["campaign_nodes"] = campaign
    for number, stats in joint.items():
        pack["search_evidence"][f"act_{number}"]["joint_routes"] = stats
    polish_progression(pack, workers=workers)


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


def search_progression(
    pack: dict,
    *,
    workers: int = 4,
    max_changes: int | None = 1,
    _cache: dict | None = None,
    travel_maps: dict[int, dict[str, str]] | None = None,
) -> tuple[list[list[str]], dict]:
    """Solve across all ten layers with gear, attribute choices and sockets fixed.

    Unlike the routed screen this has no heuristic cutoff or parent selection.
    The default searches all simultaneous single replacements. Increasing the
    radius expands the domain exponentially. None removes the distance bound.
    """
    root = graph.START_ID
    maps = builder.plan_10stage_travel_maps_for_results(pack) if travel_maps is None else travel_maps
    rows = []
    layers = []
    evidence = []
    for stage in range(1, 11):
        if stage <= 6:
            row = pack["campaign_stage_meta"][str(stage)]
            base = set(pack["campaign_nodes"][str(stage)])
        else:
            row = pack[TIERS[stage - 7]]
            base = set(row["jewel_base_nodes"])
        rows.append(row)
        fixed = base & (graph.ATTR_NODES | graph.JEWEL_NODES)
        fixed.update(i for i in base if graph.RAW_NODES[i].get("isKeystone"))

        # A fixed travel plan remains valid when flat attributes do not change.
        def has_attributes(i):
            return any(graph.NODE_STATS[i].get(k) for k in ("str", "dex", "int"))

        fixed.update(i for i in base if has_attributes(i))
        forbidden = set(row.get("disconnected_nodes", ()))
        names = {row.get("amulet_anoint")}
        for jewel in row.get("jewel_loadout", ()):
            names.update(jewel.get("notables", ()))
        domain = set(base)
        frontier = base | {root}
        for _ in range(len(base) if max_changes is None else max_changes):
            new = set()
            for u in frontier:
                for v in graph.ADJ[u]:
                    node = graph.EFF_NODES.get(v, {})
                    if (
                        v != root
                        and v not in domain
                        and v not in forbidden
                        and v not in graph.ATTR_NODES
                        and v not in graph.JEWEL_NODES
                        and node.get("stats")
                        and not node.get("isKeystone")
                        and not node.get("isMastery")
                        and not node.get("ascendancyName")
                        and node.get("name") not in names
                        and not has_attributes(v)
                    ):
                        new.add(v)
            domain.update(new)
            frontier = new
            if not new:
                break
        layer = []
        for nodes in trees.connected_allocations(
            root, graph.ADJ, base, domain, required=fixed, max_changes=max_changes
        ):
            nset = set(nodes) | {root}
            n_edges = sum(1 for u in nset for v in graph.ADJ.get(u, ()) if v in nset and int(u) < int(v))
            if n_edges == len(nset) - 1 and not any(optimizer.audit_attribute_node_bloat(nodes)):
                layer.append(nodes)
        layers.append(layer)
        evidence.append({"structural": len(layer)})

    # Encode regular nodes, attribute variants and ascendancy choices as
    # distinct bits. Every removed bit costs one, including a changed +5.
    # This avoids rebuilding sets in the quadratic transition loop.
    bit = {}
    masks = {}
    for stage, (row, layer) in enumerate(zip(rows, layers), 1):
        extras = set(row.get("disconnected_nodes", ())) | set(row["asc_nodes"])
        for nodes in layer:
            mask = 0
            for i in nodes | extras:
                token = (i, maps[stage].get(i) if i in graph.ATTR_NODES else None)
                mask |= 1 << bit.setdefault(token, len(bit))
            masks[stage, nodes] = mask

    def fits(stage, a, b):
        if stage >= 8:
            return True
        removed = masks[stage, a] & ~masks[stage + 1, b]
        return removed.bit_count() <= (0 if stage < 6 else 10)

    # Prune only candidates with no legal continuation. The exact optimum
    # can require a weaker choice in a previous stage.
    for stage in range(7, 0, -1):
        layers[stage - 1] = [a for a in layers[stage - 1] if any(fits(stage, a, b) for b in layers[stage])]
    jobs = []
    for stage, (row, layer) in enumerate(zip(rows, layers), 1):
        for nodes in layer:
            ids = sorted(nodes, key=int)
            rec = (
                row
                if stage <= 6
                else dict(row, jewel_base_nodes=ids, nodes=sorted(nodes | set(row["disconnected_nodes"]), key=int))
            )
            jobs.append((stage, rec, ids, maps[stage], pack["early"]["karui_lesson"]))
    # The memo is local to a single loadout. Consecutive passes substantially
    # overlap, particularly once the uncapped endgame tiers stop changing.
    cache = {} if _cache is None else _cache
    keys = [(stage, tuple(nodes), tuple(sorted(tm.items()))) for stage, _, nodes, tm, _ in jobs]
    pending = {key: job for key, job in zip(keys, jobs) if key not in cache}
    if workers > 1 and pending:
        with ProcessPoolExecutor(max_workers=workers) as executor:
            cache.update(zip(pending, executor.map(_replay, pending.values(), chunksize=6)))
    else:
        cache.update(zip(pending, map(_replay, pending.values())))
    results = [cache[key] for key in keys]
    scores = [[] for _ in layers]
    passed = [[] for _ in layers]
    for job, score in zip(jobs, results):
        if score is not None:
            scores[job[0] - 1].append(score)
            passed[job[0] - 1].append(frozenset(job[2]))
    path = trees.best_progression(scores, lambda stage, i, j: fits(stage, passed[stage - 1][i], passed[stage][j]))
    chosen = []
    for i, idx in enumerate(path.indices):
        nodes = passed[i][idx]
        chosen.append(sorted(nodes, key=int))
        evidence[i].update(replayed=len(layers[i]), passed=len(passed[i]), score=round(scores[i][idx], 5))
    return chosen, {
        "max_replacements": max_changes,
        "new_simulations": len(pending),
        "endgame_objective": "canonical simulator score (hard pool, EHP, sustain and flashy-clear gates)",
        "fixed": "gear, gems, sockets, keystones, attribute passives, ascendancy",
        "feasible_paths": path.feasible_paths,
        "score": round(path.score, 5),
        "stages": evidence,
    }


def polish_progression(pack: dict, *, workers: int = 4, travel_maps: dict[int, dict[str, str]] | None = None) -> None:
    """Re-center the joint exchange search on accepted winners, recording its exact scope."""
    history = []
    cache = {}
    while True:
        chosen, evidence = search_progression(pack, workers=workers, _cache=cache, travel_maps=travel_maps)
        changes = []
        for i, nodes in enumerate(chosen, 1):
            if i <= 6:
                old = pack["campaign_nodes"][str(i)]
                pack["campaign_nodes"][str(i)] = nodes
            else:
                row = pack[TIERS[i - 7]]
                old = row["jewel_base_nodes"]
                row["jewel_base_nodes"] = nodes
                row["nodes"] = sorted(set(nodes) | set(row["disconnected_nodes"]), key=int)
            if set(nodes) != set(old):
                changes.append(
                    {"stage": i, "added": sorted(set(nodes) - set(old)), "removed": sorted(set(old) - set(nodes))}
                )
        history.append({**evidence, "changes": changes})
        if not changes:
            break
    pack["search_evidence"]["joint_progression"] = history
