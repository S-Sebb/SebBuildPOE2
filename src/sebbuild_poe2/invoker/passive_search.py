"""Reoptimize settled Invoker trees against the actual gear, links and travel maps."""

from __future__ import annotations

import copy
import multiprocessing as _mp
from collections import deque
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import replace
from itertools import chain, combinations, product

from sebbuild_poe2.core import gem_meta, progression
from sebbuild_poe2.core import tree_opt_helpers as trees
from sebbuild_poe2.core.parallel import make_process_pool
from sebbuild_poe2.invoker import builder, items_base, optimizer, sim
from sebbuild_poe2.invoker import sim_base as graph

TIERS = ("early", "mid", "late", "chase")
ICE_SELECTION_TRIALS = 100

# Explicit fast vs full search-breadth profiles.
# Lossless speedups (_slim_rec worker IPC stripping, skip_diagnostics=True where identical to
# detailed=True, shared ProcessPoolExecutor, larger chunksize) are always active in both profiles.
# Only the breadth parameters below trade search budget for runtime so `"fast"` completes within
# 6 minutes on 96-vCPU hardware (`--workers 40`).
SEARCH_PROFILES: dict[str, dict[str, int]] = {
    "fast": {
        "ice_selection_trials": 100,
        "refine_trees_limit": 8,
        "reroute_limit": 4,
        "branch_max_hops": 6,
        "campaign_prog_rounds": 1,
        "retune_campaign_rounds": 1,
        "polish_recombinations": 0,
        "polish_start_limit": 0,
        "polish_max_iters": 1,
        "retune_recombinations": 0,
        "retune_start_limit": 0,
        "freeze_prescreen_overall": 6,
        "freeze_prescreen_per_class": 2,
        "asc_prescreen_overall": 12,
        "asc_prescreen_per_class": 4,
        "phase_b_max_rounds": 2,
        "mid_rebuild_pool_top_n": 120,
        "mid_rebuild_pool_cap": 100,
        "mid_rebuild_max_rounds": 1,
    },
    "full": {
        "ice_selection_trials": 300,
        "refine_trees_limit": 24,
        "reroute_limit": 24,
        "branch_max_hops": 8,
        "campaign_prog_rounds": 7,
        "retune_campaign_rounds": 5,
        "polish_recombinations": 1400,
        "polish_start_limit": 160,
        "polish_max_iters": 0,  # 0 = unbounded until convergence
        "retune_recombinations": 600,
        "retune_start_limit": 30,
        "freeze_prescreen_overall": 0,  # 0 = evaluate all Monk ascendancies
        "freeze_prescreen_per_class": 0,
        "asc_prescreen_overall": 0,  # 0 = evaluate all Monk ascendancies
        "asc_prescreen_per_class": 0,
        "phase_b_max_rounds": 4,
        "mid_rebuild_pool_top_n": 180,
        "mid_rebuild_pool_cap": 150,
        "mid_rebuild_max_rounds": 4,
    },
}


def resolve_search_profile(search_profile: str = "fast") -> tuple[str, dict[str, int]]:
    """Validate and return ``(canonical_name, params)`` for ``search_profile`` (``'fast'`` or ``'full'``)."""
    name = str(search_profile or "fast").strip().lower()
    if name not in SEARCH_PROFILES:
        raise ValueError(f"Unknown search_profile {search_profile!r}; expected one of {tuple(SEARCH_PROFILES)}")
    return name, dict(SEARCH_PROFILES[name])


_ACTIVE_POOL: ContextVar[ProcessPoolExecutor | None] = ContextVar("_ACTIVE_POOL", default=None)


@contextmanager
def _pool_ctx(workers: int):
    """Reuse an enclosing worker pool (e.g. from ``refine_trees``) or open a fork pool."""
    if workers <= 1 or _mp.current_process().name != "MainProcess":
        yield None
        return
    existing = _ACTIVE_POOL.get()
    if existing is not None:
        yield existing
        return
    from sebbuild_poe2.core import special_variants as _sv_warm
    from sebbuild_poe2.invoker import budget as _bud_warm

    _sv_warm.get_all_special_variants()
    _bud_warm._flat_verified_prices()
    _bud_warm._lineage_support_prices()
    with make_process_pool(workers) as executor:
        token = _ACTIVE_POOL.set(executor)
        try:
            yield executor
        finally:
            _ACTIVE_POOL.reset(token)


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
        if not optimizer.has_attribute_node_bloat(route) and graph.MONK_GRAPH.satisfies_unlock_constraints(route):
            valid.append(sorted(route, key=int))
    return result.count, sorted(valid)


_HEAVY_REPLAY_KEYS: frozenset[str] = frozenset(
    {
        "clearing",
        "offense",
        "bossing",
        "sustain",
        "defenses",
        "conditional_uptimes",
        "rotation_summary",
        "freeze_profile",
        "freeze_stress",
        "alternate_clear_2x",
        "jewel_eval",
        "monk_open_diag",
        "notables",
        "attrs",
        "spirit",
        "res",
    }
)


def _slim_rec(row: dict) -> dict:
    """Drop large diagnostic/output sub-dicts before pickling a record to worker processes."""
    return {k: v for k, v in row.items() if k not in _HEAVY_REPLAY_KEYS}


def _replay_boss_links_chunk(job):
    """Evaluate a chunk of Shadow Assault support tuples on a single shared slim record (500x less pickle IPC)."""
    stage, rec_slim, _nodes, tmap, links_chunk = job
    tier = TIERS[stage - 7]
    out: list[float | None] = []
    for links in links_chunk:
        trial = dict(
            rec_slim,
            supports_list=list(links),
            sa_supports_override=list(links),
            supports=sim.canonical_sa_support_key(links, tier=tier),
        )
        result = optimizer._eval_endgame_record_on_tmap(trial, tier, tmap, detailed=False, skip_diagnostics=True)
        if not optimizer.passes_endgame_acceptance(result, tier):
            out.append(None)
        else:
            out.append(float(result["score"]))
    return out


def _replay_fast(job):
    stage, rec, nodes, tmap, lesson = job
    if stage < 7:
        result = optimizer.replay_campaign_clear(stage, rec, nodes, tmap, lesson)
        return result["score"] if result else None
    tier = TIERS[stage - 7]
    result = optimizer._eval_endgame_record_on_tmap(rec, tier, tmap, detailed=False, skip_diagnostics=True)
    if not optimizer.passes_endgame_acceptance(result, tier):
        return None
    return float(result["score"])


def _replay(job):
    stage, rec, nodes, tmap, lesson = job
    if stage < 7:
        result = optimizer.replay_campaign_clear(stage, rec, nodes, tmap, lesson)
        return result["score"] if result else None
    tier = TIERS[stage - 7]
    result = optimizer._eval_endgame_record_on_tmap(rec, tier, tmap, detailed=True, skip_diagnostics=True)
    if not optimizer.passes_endgame_acceptance(result, tier):
        return None
    return float(result["score"])


def search_campaign_links(pack: dict, *, workers: int = 4) -> None:
    """Compete full Blade link sets and Heralds on the actual campaign route.

    The sweep preserves the other skills, defenses, and travel attributes.
    A winner must also preserve the actual planner's ten-stage attribute plan.
    """
    maps = builder.plan_10stage_travel_maps_for_results(pack)
    meta = pack["campaign_stage_meta"]
    lesson = pack["early"]["karui_lesson"]
    jobs = []
    for n in range(1, 7):
        row = meta[str(n)]
        modes = ("none", "ice", "ash", "thunder") if n <= 2 else ("ice", "ash", "thunder")
        options = sim.CAMPAIGN_LEGAL_BON_SUPPORTS_BY_ACT[n]
        candidates = [(row["herald_mode"], tuple(row["bon_supports"]))]
        for links in combinations(options, len(row["bon_supports"])):
            for mode in modes:
                if mode in ("ice", "thunder") and "Elemental Focus" in links:
                    continue
                if mode == row["herald_mode"] and set(links) == set(row["bon_supports"]):
                    continue
                candidates.append((mode, links))
        weapons = [(row["dagger_base"], row["weapon_style"])]
        weapons.extend(
            (base, style)
            for base in items_base.CAMPAIGN_DAGGER_OPTIONS_BY_ACT[n]
            for style in ("phys", "ele")
            if (base, style) != weapons[0]
        )
        for mode, links in candidates:
            for base, style in weapons:
                rec = dict(row, herald_mode=mode, bon_supports=list(links), dagger_base=base, weapon_style=style)
                jobs.append((n, rec, pack["campaign_nodes"][str(n)], maps[n], lesson))
    if workers > 1:
        with _pool_ctx(workers) as executor:
            results = list(executor.map(_replay, jobs, chunksize=8))
    else:
        results = list(map(_replay, jobs))
    for stage in range(1, 7):
        candidates = [(sc, job[1]) for sc, job in zip(results, jobs) if job[0] == stage and sc is not None]
        picked_stage = False
        for score, row in sorted(candidates, key=lambda pair: pair[0], reverse=True):
            trial = dict(pack, campaign_stage_meta={**meta, str(stage): row})
            try:
                if builder.plan_10stage_travel_maps_for_results(trial) != maps:
                    continue
            except (AssertionError, ValueError, RuntimeError):
                continue
            selected = optimizer.replay_campaign_clear(
                stage, row, pack["campaign_nodes"][str(stage)], maps[stage], lesson
            )
            if not selected or selected["score"] != score:
                raise ValueError(f"Campaign link winner failed replay in Act {stage}")
            meta[str(stage)] = {**row, **selected}
            pack["search_evidence"].setdefault(f"act_{stage}", {})["clear_link_search"] = {
                "replayed": sum(job[0] == stage for job in jobs),
                "passed_on_input_map": len(candidates),
                "qualified_ice": sum(r["herald_mode"] == "ice" for _, r in candidates),
                "weapon": row["dagger_base"],
                "style": row["weapon_style"],
                "score": score,
                "herald": row["herald_mode"],
                "supports": row["bon_supports"],
            }
            picked_stage = True
            break
        if not picked_stage:
            # Fallback when settled 10-stage travel map trimmed INT/Mana slightly on an early Act
            # (causing `steady_no_flask_sustain_ok=False` on SA): also allow legal SA support swaps
            # while strictly preserving the exact settled 10-stage travel map!
            base_row = meta[str(stage)]
            sa_opts = sim.CAMPAIGN_LEGAL_SA_SUPPORTS_BY_ACT[stage]
            sa_len = len(base_row["sa_supports"])
            fb_jobs = []
            for sa_links in combinations(sa_opts, sa_len):
                if set(sa_links) == set(base_row["sa_supports"]):
                    continue
                for mode in ("none", "ice", "ash", "thunder") if stage <= 2 else ("ice", "ash", "thunder"):
                    rec = dict(base_row, sa_supports=list(sa_links), herald_mode=mode)
                    fb_jobs.append((stage, rec, pack["campaign_nodes"][str(stage)], maps[stage], lesson))
            if workers > 1 and fb_jobs:
                with _pool_ctx(workers) as executor:
                    fb_results = list(executor.map(_replay, fb_jobs, chunksize=8))
            else:
                fb_results = list(map(_replay, fb_jobs))
            fb_cands = [(sc, job[1]) for sc, job in zip(fb_results, fb_jobs) if sc is not None]
            for score, row in sorted(fb_cands, key=lambda pair: pair[0], reverse=True):
                trial = dict(pack, campaign_stage_meta={**meta, str(stage): row})
                try:
                    if builder.plan_10stage_travel_maps_for_results(trial) != maps:
                        continue
                except (AssertionError, ValueError, RuntimeError):
                    continue
                selected = optimizer.replay_campaign_clear(
                    stage, row, pack["campaign_nodes"][str(stage)], maps[stage], lesson
                )
                if not selected or selected["score"] != score:
                    raise ValueError(f"Campaign link fallback winner failed replay in Act {stage}")
                meta[str(stage)] = {**row, **selected}
                pack["search_evidence"].setdefault(f"act_{stage}", {})["clear_link_search"] = {
                    "replayed": sum(job[0] == stage for job in jobs) + len(fb_jobs),
                    "passed_on_input_map": len(fb_cands),
                    "qualified_ice": sum(r["herald_mode"] == "ice" for _, r in fb_cands),
                    "weapon": row["dagger_base"],
                    "style": row["weapon_style"],
                    "score": score,
                    "herald": row["herald_mode"],
                    "supports": row["bon_supports"],
                    "sa_supports_recovered": row["sa_supports"],
                }
                picked_stage = True
                break
        if not picked_stage:
            raise ValueError(f"No reliable clear configuration for Act {stage} on the settled route")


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
        _allow_proj_pool = bool(
            str(rec.get("clear_skill_mode") or "").lower() == "whirling_blades"
            or rec.get("use_wb_glory_battery")
            or rec.get("use_ethereal_knives")
        )
        _allow_trig_spell_pool = str(rec.get("meta_trigger_mode") or "none").lower() != "none"
        for _ in range(4):
            for u in list(pool | {graph.START_ID}):
                for i in graph.ADJ[u]:
                    node = graph.RAW_NODES[i]
                    _nm_i = node.get("name", "")
                    if (
                        node.get("stats")
                        and i != graph.START_ID
                        and not node.get("isKeystone")
                        and not node.get("isMastery")
                        and not node.get("ascendancyName")
                        and _nm_i not in granted
                        and (_allow_proj_pool or "Projectile" not in _nm_i)
                        and (_allow_trig_spell_pool or "Triggered Spell" not in _nm_i)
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
        with _pool_ctx(workers) as executor:
            scores = list(
                executor.map(_replay, [(st, _slim_rec(r), n, tm, ls) for st, r, n, tm, ls in jobs], chunksize=16)
            )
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


def _screen_links(job):
    tier, rec, tmap = job
    result = optimizer._eval_endgame_record_on_tmap(rec, tier, tmap, detailed=False)
    if optimizer.passes_endgame_acceptance(result, tier):
        return result["score"]
    return None


def search_freeze_loadouts(pack: dict, tier: str, *, workers: int = 4, search_profile: str = "fast") -> dict:
    """Compete cold conversion, extra cold and buildup together on the settled tree.

    The preliminary attribute plan is per weapon and style. Re-plan each
    finalist including its actual links before the full simulation and budget
    check. Earlier stages must remain valid on their original maps.
    """
    stage = 7 + TIERS.index(tier)
    row = pack[tier]
    maps = builder.plan_10stage_travel_maps_for_results(pack)
    utility = dict(row.get("utility_supports") or {})
    if row.get("herald_mode") != "ice":
        utility["herald_supports"] = ["Magnified Area II"]
    slots = len(row.get("bon_supports") or ())
    if slots <= 0:
        return {"screened": 0, "skipped": "no_blade_of_night_slots"}
    catalog = [
        name
        for name, spec in sim.BON_SUPPORT_CATALOG.items()
        if tier in spec["tiers"] and name not in ("Magnified Area II", "Momentum", "Elemental Focus")
    ]
    options = [
        ["Magnified Area II", *combo]
        for combo in combinations(catalog, slots - 1)
        if not {"Efficiency I", "Efficiency II"} <= set(combo) and ("Freeze" in combo or "Embitter" in combo)
    ]
    # Daggers.txt:109-114, Lunaris_Boosted.txt:39-56. Compare the existing
    # base to the conversion base when available (requires character Lv79).
    bases = [row["weapon_base"]]
    if tier != "early" and "Crescent Dagger" not in bases:
        bases.append("Crescent Dagger")
    jobs = []
    _, _sp = resolve_search_profile(search_profile)
    all_monk_ascs = optimizer.get_monk_ascendancies(include_all_monk=True)
    if stage >= 9 and _sp["freeze_prescreen_overall"] > 0:
        screened_ascs = optimizer.prescreen_polish_ascendancies(
            row,
            tier,
            all_monk_ascs,
            optimizer._make_cached_polish_eval(tier, skip_diagnostics=True),
            top_overall=_sp["freeze_prescreen_overall"],
            top_per_class=_sp["freeze_prescreen_per_class"],
            try_open_options=True,
        )
    else:
        screened_ascs = all_monk_ascs
    for base in bases:
        for style in ("phys", "triple_ele"):
            seed = dict(row, weapon_base=base, weapon_style=style, herald_mode="ice", utility_supports=utility)
            try:
                travel = builder.plan_10stage_travel_maps_for_results({**pack, tier: seed})[stage]
            except (AssertionError, ValueError, RuntimeError):
                continue
            for links in options:
                trial = dict(seed, bon_supports=links, bon_supports_override=links)
                jobs.append((tier, trial, travel))
            # A Strength support moved to Blade can be paid for by switching
            # a damage link on Shadow Assault. Recheck the actual rune and
            # ascendancy with that new split even when the old seed fails.
            if stage >= 9:
                for links in options:
                    if not {"Freeze", "Embitter"} <= set(links):
                        continue
                    for support in links:
                        if support not in row["supports_list"] or "Ice Bite II" in row["supports_list"]:
                            continue
                        sa = ["Ice Bite II" if x == support else x for x in row["supports_list"]]
                        for asc in screened_ascs:
                            trial = dict(
                                seed,
                                bon_supports=links,
                                bon_supports_override=links,
                                supports_list=sa,
                                sa_supports_override=sa,
                                ascendancy=asc.get("ascendancy"),
                                asc_nodes=asc["asc_nodes"],
                                asc_overrides=asc["asc_overrides"],
                                ascendancy_key=asc["key"],
                            )
                            jobs.append((tier, trial, travel))
    if row.get("herald_mode") == "ice":
        jobs.append((tier, dict(row), maps[stage]))
    if workers > 1:
        with _pool_ctx(workers) as executor:
            scores = list(executor.map(_screen_links, [(t, _slim_rec(tr), tm) for t, tr, tm in jobs], chunksize=24))
    else:
        scores = list(map(_screen_links, jobs))
    passing = [(score, job[1]) for job, score in zip(jobs, scores) if score is not None]
    finalists = 0
    best = None
    if row.get("herald_mode") == "ice":
        current = optimizer._eval_endgame_record_on_tmap(row, tier, maps[stage])
        if optimizer.passes_endgame_acceptance(current, tier):
            best = dict(row)
            optimizer._sync_endgame_record_metrics(best, current, tier, travel_map=maps[stage])
    # Recheck the best links for each base/style against rune and ascendancy options.
    seen = set()
    expanded = []
    for _, seed in sorted(passing, key=lambda item: -item[0]):
        key = seed["weapon_base"], seed["weapon_style"]
        if key in seen:
            continue
        seen.add(key)
        for rune in dict.fromkeys((row["rune_profile"], *optimizer.CANDIDATE_RUNE_PROFILES)):
            for asc in screened_ascs:
                if stage <= 8 and set(asc["asc_nodes"]) != set(row["asc_nodes"]):
                    continue
                trial = dict(
                    seed,
                    rune_profile=rune,
                    ascendancy=asc.get("ascendancy"),
                    ascendancy_key=asc["key"],
                    asc_nodes=asc["asc_nodes"],
                    asc_overrides=asc["asc_overrides"],
                )
                expanded.append(trial)

    def replay(trial):
        nonlocal best, finalists
        try:
            planned = builder.plan_10stage_travel_maps_for_results({**pack, tier: trial})
        except (AssertionError, ValueError, RuntimeError):
            return
        if any(planned[i] != maps[i] for i in maps if i != stage):
            return
        finalists += 1
        result = optimizer._eval_endgame_record_on_tmap(trial, tier, planned[stage], skip_diagnostics=True)
        if not optimizer.passes_endgame_acceptance(result, tier):
            return
        if best is not None and result["score"] <= best["score"]:
            return
        result = optimizer._eval_endgame_record_on_tmap(trial, tier, planned[stage])
        optimizer._sync_endgame_record_metrics(trial, result, tier, travel_map=planned[stage])
        audit = builder.audit_stage_budget_from_record(tier, trial, travel_map=planned[stage], res_stage=result)
        if audit["passes_whole_build_budget_gate"]:
            best = trial

    for trial in expanded:
        replay(trial)
    for _, trial in sorted(passing, key=lambda item: -item[0])[:12]:
        replay(trial)
    if best is not None:
        pack[tier] = best
    return {
        "screened": len(jobs),
        "screen_passed": len(passing),
        "detailed_replays": finalists,
        "adopted": best is not None,
        "score": best["score"] if best else None,
        "weapon": best["weapon_base"] if best else None,
        "style": best["weapon_style"] if best else None,
    }


def recover_clear(pack: dict, tier: str, *, workers: int = 4) -> dict:
    """Find a qualifying clear skill (Blade of Night or Shadow Assault) and Herald setup on the actual map."""
    stage = TIERS.index(tier) + 7
    maps = builder.plan_10stage_travel_maps_for_results(pack)
    row = pack[tier]
    incumbent = optimizer._eval_endgame_record_on_tmap(row, tier, maps[stage])
    if incumbent and optimizer.passes_endgame_acceptance(incumbent, tier):
        return {"screened": 0, "retained": True}
    catalog = [
        name
        for name, spec in sim.BON_SUPPORT_CATALOG.items()
        if tier in spec["tiers"] and name not in ("Magnified Area II", "Momentum")
    ]
    slots = len(row.get("bon_supports") or ()) or (4 if stage <= 8 else 5)
    jobs = []
    for mode in ("ice", "ash", "thunder", "blood", "none"):
        utility = dict(row.get("utility_supports") or {})
        if mode == "none":
            utility.pop("herald_supports", None)
        elif mode != row.get("herald_mode") or mode == "ash":
            utility["herald_supports"] = ["Magnified Area II"]
        for combo in combinations(catalog, slots - 1):
            if {"Efficiency I", "Efficiency II"} <= set(combo):
                continue
            # Elemental Focus disables Elemental Ailments (`Elemental_Focus.txt:55-60`), which blocks
            # Herald of Ice (Shatter/Freeze, `Herald_of_Ice.txt:103-112`) and Herald of Thunder
            # (Shock, `Herald_of_Thunder.txt:16`), but NOT Ash (Overkill), Blood (Bleed/Physical), or none.
            if mode in ("ice", "thunder") and "Elemental Focus" in combo:
                continue
            links = ["Magnified Area II", *combo]
            trial = dict(
                row,
                herald_mode=mode,
                utility_supports=utility,
                clear_skill_mode="blade_of_night",
                bon_supports=links,
                bon_supports_override=links,
            )
            jobs.append((tier, trial, maps[stage]))
    for mode in ("ice", "ash", "thunder", "blood", "none"):
        utility = dict(row.get("utility_supports") or {})
        if mode == "none":
            utility.pop("herald_supports", None)
        elif mode != row.get("herald_mode") or mode == "ash":
            utility["herald_supports"] = ["Magnified Area II"]
        jobs.append(
            (
                tier,
                dict(row, herald_mode=mode, utility_supports=utility, clear_skill_mode="shadow_assault"),
                maps[stage],
            )
        )
    if workers > 1:
        with _pool_ctx(workers) as executor:
            scores = list(executor.map(_screen_links, jobs, chunksize=8))
    else:
        scores = list(map(_screen_links, jobs))
    passing = [(score, job[1]) for job, score in zip(jobs, scores) if score is not None]
    for _, trial in sorted(passing, key=lambda pair: pair[0], reverse=True):
        result = optimizer._eval_endgame_record_on_tmap(trial, tier, maps[stage])
        if not optimizer.passes_endgame_acceptance(result, tier):
            continue
        optimizer._sync_endgame_record_metrics(trial, result, tier, travel_map=maps[stage])
        audit = builder.audit_stage_budget_from_record(tier, trial, travel_map=maps[stage], res_stage=result)
        if not audit["passes_whole_build_budget_gate"]:
            continue
        try:
            if builder.plan_10stage_travel_maps_for_results({**pack, tier: trial}) != maps:
                continue
        except (AssertionError, ValueError, RuntimeError):
            continue
        pack[tier] = trial
        return {"screened": len(jobs), "passed": len(passing), "retained": False, "score": result["score"]}
    raise ValueError(f"No affordable, reliable clear skill and Herald setup on the {tier} travel map")


def _eval_branch(job):
    if len(job) == 5:
        tier, rec, ids, tmap, jws = job
    else:
        tier, rec, ids, tmap = job
        jws = rec.get("jewel_loadout")
    trial = dict(
        rec,
        jewel_base_nodes=ids,
        nodes=sorted(set(ids) | set(rec["disconnected_nodes"]), key=int),
        jewel_loadout=jws,
    )
    result = optimizer._eval_endgame_record_on_tmap(trial, tier, tmap, detailed=False)
    return optimizer._endgame_rank_key(result, tier)


def _remap_jewel_loadout_sockets(
    jewel_loadout: list[dict] | tuple[dict, ...] | None,
    old_base: set[str],
    new_base: set[str],
    *,
    has_disconnected: bool = False,
) -> list[dict] | None:
    """Remap occupied jewel sockets when a branch/socket exchange moves sockets cleanly.

    Returns ``None`` if socket counts differ or a ``controlled_metamorphosis`` socket required by
    ``disconnected_nodes`` would be dropped. Radius jewels (``time_lost``, ``against_the_darkness``)
    re-evaluate dynamically on their new socket inside ``eval_v7_build``.
    """
    jws = copy.deepcopy(list(jewel_loadout or ()))
    old_socks = old_base & graph.JEWEL_NODES
    new_socks = new_base & graph.JEWEL_NODES
    dropped = sorted(old_socks - new_socks, key=int)
    added = sorted(new_socks - old_socks, key=int)
    if not dropped and not added:
        return jws
    if len(dropped) != len(added):
        return None
    if has_disconnected:
        for jw in jws:
            if (
                isinstance(jw, dict)
                and str(jw.get("family") or "") == "controlled_metamorphosis"
                and str(jw.get("socket_nid") or "") in dropped
            ):
                return None
    mapping = dict(zip(dropped, added, strict=True))
    for jw in jws:
        if isinstance(jw, dict) and str(jw.get("socket_nid") or "") in mapping:
            jw["socket_nid"] = mapping[str(jw["socket_nid"])]
    return jws


def _peel_socket_tail(base: set[str], old_sock: str, *, peel_mode: str = "travel") -> set[str]:
    """Remove ``old_sock`` and ONLY its dedicated upstream branch from ``base`` (never unrelated leaves).

    - ``peel_mode="travel"``: walk upstream from ``old_sock``, peeling newly-orphaned Attribute/empty nodes.
    - ``peel_mode="branch"``: walk upstream from ``old_sock``, peeling the entire dedicated degree-1 spur up to
      the first junction (e.g. removing the 8-node dedicated branch behind ``31683`` without touching other leaves!).
    """
    rest = set(base) - {old_sock}
    frontier = [nb for nb in graph.ADJ.get(old_sock, ()) if nb in rest]
    while frontier:
        nxt_f: list[str] = []
        full_r = rest | {graph.START_ID}
        for u in frontier:
            if u not in rest or u in graph.JEWEL_NODES or u == graph.START_ID:
                continue
            nd = graph.RAW_NODES.get(u) or {}
            if nd.get("isKeystone") or nd.get("ascendancyName"):
                continue
            deg = sum(1 for w in graph.ADJ.get(u, ()) if w in full_r)
            if deg > 1:
                continue
            if peel_mode == "branch" or u in graph.ATTR_NODES or not (sim.V7_NODE_STATS.get(u) or {}):
                rest.remove(u)
                nxt_f.extend(w for w in graph.ADJ.get(u, ()) if w in rest)
        frontier = nxt_f
    return rest


def _find_attr_snake_cuts(
    base: set[str], locked_sockets: set[str], *, max_tail: int = 18, min_attr: int = 4
) -> list[tuple[set[str], list[str]]]:
    """Find heavy Attribute travel snakes (cut-bridges) containing <= 1 unlocked jewel socket.

    Returns ``[(rest_set, dropped_sockets), ...]`` sorted by ``(n_attr_dropped, len_dropped)`` descending
    so multi-node snakes like Chase's 16-node ``13411..31683`` (8 Attribute nodes + 1 socket) are cut atomically.
    """
    root = graph.START_ID
    adj = graph.ADJ
    out: list[tuple[int, int, set[str], list[str]]] = []
    seen_tails: set[frozenset[str]] = set()
    for a in sorted(base & graph.ATTR_NODES, key=int):
        rest_try = base - {a}
        seen = {root}
        stack = [root]
        while stack:
            u = stack.pop()
            for w in adj.get(u, ()):
                if w in rest_try and w not in seen:
                    seen.add(w)
                    stack.append(w)
        tail = base - seen
        if not (5 <= len(tail) <= max_tail):
            continue
        t_socks = sorted(tail & graph.JEWEL_NODES, key=int)
        if len(t_socks) > 1 or (set(t_socks) & locked_sockets):
            continue
        if any((graph.RAW_NODES.get(x) or {}).get("isKeystone") for x in tail):
            continue
        n_attr_t = sum(1 for x in tail if x in graph.ATTR_NODES)
        if n_attr_t < min_attr:
            continue
        fk = frozenset(tail)
        if fk in seen_tails:
            continue
        seen_tails.add(fk)
        out.append((n_attr_t, len(tail), base - tail, t_socks))
    out.sort(key=lambda x: (-x[0], -x[1]))
    return [(r, s) for _, _, r, s in out[:6]]


def _generate_socket_relocation_candidates(
    rec: dict,
    base: set[str],
    targets: set[str],
    *,
    max_socket_hops: int = 8,
    max_per_socket: int = 12,
) -> list[tuple[frozenset[str], list[dict]]]:
    """Generate jewel-socket relocation + heavy Attribute-snake cut reinvestment candidates around ``base``."""
    root = graph.START_ID
    disc = {str(n) for n in (rec.get("disconnected_nodes") or ())}
    jws_orig = list(rec.get("jewel_loadout") or ())
    locked_socks: set[str] = set()
    if disc:
        for jw in jws_orig:
            if isinstance(jw, dict) and str(jw.get("family") or "") == "controlled_metamorphosis":
                locked_socks.add(str(jw.get("socket_nid") or ""))
    occ_socks = sorted((base & graph.JEWEL_NODES) - locked_socks, key=int)
    if not occ_socks:
        return []

    granted = {str(rec.get("amulet_anoint") or "")}
    for jw in jws_orig:
        if isinstance(jw, dict):
            granted.update(str(x) for x in (jw.get("notables") or ()))

    def _frontier_sorted(cur_set: set[str], *, defense_bias: bool = False) -> list[str]:
        full_c = cur_set | {root}
        cands: set[str] = set()
        for u in full_c:
            for nb in graph.ADJ.get(u, ()):
                if nb in full_c or nb in disc or nb in graph.ATTR_NODES or nb in graph.JEWEL_NODES:
                    continue
                nd = graph.RAW_NODES.get(nb) or {}
                if (
                    not nd.get("stats")
                    or nd.get("isKeystone")
                    or nd.get("isMastery")
                    or nd.get("ascendancyName")
                    or str(nd.get("name") or "") in granted
                    or _is_dead_category_node(nb, rec)
                ):
                    continue
                cands.add(nb)

        def _score_n(nid_c: str) -> float:
            nd_c = graph.RAW_NODES.get(nid_c) or {}
            if "decay" in str(nd_c.get("name") or "").lower():
                return -1e6
            h = float(optimizer._invoker_node_heuristic(nid_c))
            if defense_bias:
                st = sim.V7_NODE_STATS.get(nid_c) or {}
                h += 4.0 * float(st.get("es_pct", 0.0) or 0.0) + 1.5 * float(st.get("evasion_pct", 0.0) or 0.0)
            return h

        return sorted(cands, key=lambda nid_c: (-_score_n(nid_c), int(nid_c)))

    def _shortest_paths_to_many(
        cur_set: set[str], target_ids: set[str], forbidden: set[str], max_len: int, *, allow_target_jewel: bool = False
    ) -> dict[str, list[str]]:
        from collections import deque

        if not target_ids or max_len <= 0:
            return {}
        full_c = cur_set | {root}
        parent: dict[str, str | None] = {u: None for u in full_c}
        depth: dict[str, int] = {u: 0 for u in full_c}
        q: deque[str] = deque(sorted(full_c, key=int))
        found: dict[str, list[str]] = {}
        while q and len(found) < len(target_ids):
            u = q.popleft()
            du = depth[u]
            if du >= max_len:
                continue
            for nb in graph.ADJ.get(u, ()):
                if nb in parent or nb in forbidden or nb in disc or nb == root:
                    continue
                nd = graph.RAW_NODES.get(nb) or {}
                if nd.get("ascendancyName") or nd.get("isKeystone") or nd.get("isMastery"):
                    continue
                is_tgt = nb in target_ids
                if not is_tgt and (nb in graph.JEWEL_NODES or _is_dead_category_node(nb, rec)):
                    continue
                if is_tgt and not allow_target_jewel and nb in graph.JEWEL_NODES:
                    continue
                parent[nb] = u
                depth[nb] = du + 1
                if is_tgt:
                    path: list[str] = []
                    cur_p: str | None = nb
                    while cur_p is not None and cur_p not in full_c:
                        path.append(cur_p)
                        cur_p = parent[cur_p]
                    path.reverse()
                    found[nb] = path
                if nb not in graph.JEWEL_NODES:
                    q.append(nb)
        return found

    out: list[tuple[frozenset[str], list[dict]]] = []
    seen_keys: set[frozenset[str]] = set()
    top_targets = sorted(
        (t for t in targets if t not in base and t not in disc and not _is_dead_category_node(t, rec)),
        key=lambda n: (-optimizer._invoker_node_heuristic(n), int(n)),
    )[:24]

    # Collect (rest_set, old_sock_or_None) base cuts:
    # (a) Heavy Attribute travel snakes (e.g. Chase's 16-node `13411..31683` with 8 Attribute nodes!),
    # (b) Dedicated socket branches behind each occupied unlocked socket!
    cut_bases: list[tuple[set[str], str | None]] = []
    seen_rests: set[frozenset[str]] = set()
    for rest_sn, drop_socks in _find_attr_snake_cuts(base, locked_socks):
        fk_r = frozenset(rest_sn)
        if fk_r not in seen_rests:
            seen_rests.add(fk_r)
            cut_bases.append((rest_sn, drop_socks[0] if drop_socks else None))
    for old_sock in occ_socks:
        for pmode in ("branch", "travel"):
            rest_b = _peel_socket_tail(base, old_sock, peel_mode=pmode)
            if not rest_b or not rest_b.issubset(optimizer.connected_from_start(rest_b)):
                continue
            fk_r = frozenset(rest_b)
            if fk_r not in seen_rests:
                seen_rests.add(fk_r)
                cut_bases.append((rest_b, old_sock))

    for rest, old_sock in cut_bases:
        per_cut_added = 0
        removed_tail = base - rest
        if old_sock is None:
            core_list: list[set[str]] = [set(rest)]
        else:
            open_socks = {s for s in graph.JEWEL_NODES if s not in rest and s != old_sock}
            sock_map = _shortest_paths_to_many(
                rest, open_socks, removed_tail, max_len=max_socket_hops, allow_target_jewel=True
            )
            sock_paths: list[list[str]] = [
                p_s
                for p_s in sock_map.values()
                if len(p_s) <= max_socket_hops and len(rest) + len(p_s) <= len(base) + 1
            ]
            # Rank open sockets by (fewest Attribute nodes in path, shortest path, node id) so 0-attr 25809/22613 win!
            sock_paths.sort(key=lambda p: (sum(1 for x in p if x in graph.ATTR_NODES), len(p), int(p[-1])))
            core_list = []
            for p_s in sock_paths[:6]:
                core_s = rest | set(p_s)
                if len(core_s) > len(base):
                    full_c = core_s | {root}
                    peelable = [
                        n
                        for n in core_s
                        if n not in set(p_s)
                        and n not in graph.JEWEL_NODES
                        and n != root
                        and sum(1 for nb in graph.ADJ.get(n, ()) if nb in full_c) <= 1
                    ]
                    if not peelable:
                        continue
                    worst_l = min(peelable, key=lambda n: (optimizer._invoker_node_heuristic(n), int(n)))
                    core_s = core_s - {worst_l}
                core_list.append(core_s)
        for core_s in core_list:
            freed = len(base) - len(core_s)
            if freed < 0:
                continue
            fill_variants: list[set[str]] = []
            # Variant 1: greedy DPS/heuristic & ES/defense frontier fill
            for def_bias in (False, True):
                ns = set(core_s)
                for _ in range(freed):
                    fr = _frontier_sorted(ns, defense_bias=def_bias)
                    if not fr:
                        break
                    ns.add(fr[0])
                if len(ns) == len(base):
                    fill_variants.append(ns)
            # Variant 2: invest freed points directly into shortest-path notable clusters (single multi-target BFS!)
            if freed >= 2:
                tgt_sub = {t for t in top_targets[:8] if t not in core_s}
                pt_map = _shortest_paths_to_many(core_s, tgt_sub, removed_tail, max_len=min(freed, 6))
                for tgt in top_targets[:8]:
                    pt = pt_map.get(tgt)
                    if pt is None or len(pt) > freed:
                        continue
                    ns = set(core_s) | set(pt)
                    rem_f = len(base) - len(ns)
                    for _ in range(rem_f):
                        fr = _frontier_sorted(ns, defense_bias=False)
                        if not fr:
                            break
                        ns.add(fr[0])
                    if len(ns) == len(base):
                        fill_variants.append(ns)
            for ns in fill_variants:
                key_ns = frozenset(ns)
                if key_ns in seen_keys or key_ns == frozenset(base):
                    continue
                if optimizer.has_attribute_node_bloat(ns):
                    continue
                if not graph.MONK_GRAPH.satisfies_unlock_constraints(ns | disc):
                    continue
                remapped = _remap_jewel_loadout_sockets(jws_orig, base, ns, has_disconnected=bool(disc))
                if remapped is None:
                    continue
                seen_keys.add(key_ns)
                out.append((key_ns, remapped))
                per_cut_added += 1
                if per_cut_added >= max_per_socket:
                    break
            if per_cut_added >= max_per_socket:
                break
    return out


def search_branches(pack: dict, tier: str, *, workers: int = 4, width: int = 16, max_hops: int = 8) -> dict:
    """Measure leaf losses, exchange whole paths AND relocate jewel sockets, then replan finalists.

    Shortest routes, jewel-socket relocations, and a beam of cuts generate proposals only. A replacement
    must beat the incumbent in a detailed replay on the actual ten-stage plan.
    No named notable is required. Non-radius (and re-validated radius) jewels may relocate freely.
    """
    stage = 7 + TIERS.index(tier)
    rec = pack[tier]
    base = set(rec["jewel_base_nodes"])
    maps = builder.plan_10stage_travel_maps_for_results(pack)
    root = graph.START_ID
    granted = {rec.get("amulet_anoint")}
    for jewel in rec.get("jewel_loadout", ()):
        granted.update(jewel.get("notables", ()))
    disc = set(rec["disconnected_nodes"])
    avoid = set(disc) | (graph.JEWEL_NODES - base)
    targets = set()
    freeze = set()
    for i, node in graph.EFF_NODES.items():
        if i in base or i == root:
            continue
        if (
            i not in graph.VALID
            or node.get("isMastery")
            or node.get("isKeystone")
            or node.get("ascendancyName")
            or node.get("name") in granted
        ):
            avoid.add(i)
        elif node.get("isNotable"):
            targets.add(i)
        if rec.get("herald_mode") == "ice" and sim.V7_NODE_STATS.get(i, {}).get("freeze_buildup_inc", 0) > 0:
            freeze.add(i)
    targets -= avoid
    freeze -= avoid
    # Unlock jewel sockets: only protect controlled_metamorphosis sockets required by disconnected_nodes!
    locked_sockets: set[str] = set()
    if disc:
        for jw in rec.get("jewel_loadout") or ():
            if isinstance(jw, dict) and str(jw.get("family") or "") == "controlled_metamorphosis":
                locked_sockets.add(str(jw.get("socket_nid") or ""))
    # Keep blocked nodes out of BFS so a valid alternative route can still be found.
    adj = {i: set(nbs) - avoid for i, nbs in graph.ADJ.items() if i not in avoid}
    protected = base & locked_sockets
    leaves = sorted((i for i in base - protected if len(adj[i] & (base | {root})) == 1), key=int)

    def screen(option_pairs):
        jobs = [
            (tier, rec, sorted(ids, key=int), {i: maps[stage].get(i, "int") for i in ids & graph.ATTR_NODES}, jws)
            for ids, jws in option_pairs
        ]
        if workers > 1 and len(jobs) > 8:
            with _pool_ctx(workers) as executor:
                return list(executor.map(_eval_branch, jobs, chunksize=4))
        return list(map(_eval_branch, jobs))

    orig_jws = list(rec.get("jewel_loadout") or ())
    first, *trimmed = screen([(base, orig_jws), *((base - {i}, orig_jws) for i in leaves)])
    weights = {i: optimizer._invoker_node_heuristic(i) for i in base}
    for i, rank in zip(leaves, trimmed):
        # Losing feasibility on a lone cut is expensive but not forbidden.
        weights[i] = min(1e3, first[2] - rank[2]) + (100 if rank[:2] < first[:2] else 0)
    options: dict[frozenset[str], list[dict]] = {}
    # 1. Explicit jewel-socket relocation + whole-branch reinvestment proposals (unlocked JEWEL_NODES!)
    for cand_key, cand_jws in _generate_socket_relocation_candidates(rec, base, targets):
        options[cand_key] = cand_jws
    # 2. Whole-path branch exchanges (keeping socket count consistent via `_remap_jewel_loadout_sockets`)
    for ends, breadth in ((targets, width), (freeze, 8 * width)):
        if not ends:
            continue
        for _, candidate in trees.branch_exchange_candidates(
            base, root, adj, ends, weights, protected=protected, max_hops=max_hops, width=breadth
        ):
            key = frozenset(candidate)
            if (
                key not in options
                and not optimizer.has_attribute_node_bloat(candidate)
                and graph.MONK_GRAPH.satisfies_unlock_constraints(candidate | disc)
            ):
                remapped = _remap_jewel_loadout_sockets(orig_jws, base, set(candidate), has_disconnected=bool(disc))
                if remapped is not None:
                    options[key] = remapped
    option_items = list(options.items())
    ranks = screen(option_items)
    initial = optimizer._eval_endgame_record_on_tmap(rec, tier, maps[stage], detailed=True)
    best = optimizer._endgame_rank_key(initial, tier)
    winner = rec
    finalists = 0
    replans = 0
    passing = sum(rank[:2] == (1, 1) for rank in ranks)
    for rank, (nodes, cand_jws) in sorted(zip(ranks, option_items), key=lambda pair: pair[0], reverse=True):
        if finalists >= width or (best[:2] == (1, 1) and rank[:2] < (1, 1)):
            break
        ids = sorted(nodes, key=int)
        trial = dict(
            rec,
            jewel_base_nodes=ids,
            nodes=sorted(nodes | set(rec["disconnected_nodes"]), key=int),
            jewel_loadout=cand_jws,
        )
        if stage == 7 and (
            len(set(pack["campaign_nodes"]["6"]) - set(trial["nodes"])) > 10
            or len(set(trial["nodes"]) - set(pack["mid"]["nodes"])) > 10
        ):
            continue
        if stage == 8 and len(set(pack["early"]["nodes"]) - set(trial["nodes"])) > 10:
            continue
        changed = nodes ^ base
        planned = maps
        if changed & graph.ATTR_NODES or any(
            graph.NODE_STATS[i].get(k) for i in changed for k in ("str", "dex", "int")
        ):
            try:
                if replans >= width:
                    continue
                replans += 1
                planned = builder.plan_10stage_travel_maps_for_results({**pack, tier: trial})
            except (AssertionError, ValueError, RuntimeError):
                continue
            if any(planned[i] != maps[i] for i in maps if i != stage):
                continue
        if stage <= 8:
            early, mid = (trial, pack["mid"]) if stage == 7 else (pack["early"], trial)
            a6 = set(pack["campaign_nodes"]["6"])
            flips = sum(planned[6][i] != planned[7][i] for i in a6 & set(early["nodes"]) & graph.ATTR_NODES)
            asc = set(pack["campaign_stage_meta"]["6"]["asc_nodes"]) - set(early["asc_nodes"])
            if len(a6 - set(early["nodes"])) + flips + len(asc) > 10:
                continue
            if (
                optimizer._calc_early_to_mid_respec(
                    early["jewel_base_nodes"],
                    early["disconnected_nodes"],
                    early["asc_nodes"],
                    mid["jewel_base_nodes"],
                    mid["disconnected_nodes"],
                    mid["asc_nodes"],
                    planned[7],
                    planned[8],
                )["total"]
                > 10
            ):
                continue
        finalists += 1
        ev = optimizer._eval_endgame_record_on_tmap(trial, tier, planned[stage], detailed=True)
        candidate_rank = optimizer._endgame_rank_key(ev, tier)
        if candidate_rank > best and optimizer.passes_endgame_acceptance(ev, tier):
            best = candidate_rank
            trial["travel_map"] = planned[stage]
            winner = trial
    pack[tier] = winner
    chosen = set(winner["jewel_base_nodes"])
    return {
        "width": width,
        "max_hops": max_hops,
        "leaf_probes": len(leaves),
        "screened": len(options),
        "screen_passed": passing,
        "detailed_finalists": finalists,
        "travel_replans": replans,
        "score": best[2],
        "added": sorted(chosen - base, key=int),
        "removed": sorted(base - chosen, key=int),
    }


def _campaign_groups(stage, row, key):
    """Group full links by the only constraint shared by the two combat timelines."""
    boss = key == "sa_supports"
    catalog = sim.CAMPAIGN_LEGAL_SA_SUPPORTS_BY_ACT if boss else sim.CAMPAIGN_LEGAL_BON_SUPPORTS_BY_ACT
    host = "Shadow Assault" if boss else "Blade of Night"
    current = tuple(row[key])
    groups = {}
    clear_mode = str(row.get("clear_skill_mode") or "blade_of_night")
    alternatives = (x for x in combinations(catalog[stage], len(current)) if set(x) != set(current))
    for links in chain((current,), alternatives):
        if boss and clear_mode == "shadow_assault" and "Concentrated Area" in links:
            continue
        # Discard illegal categories and tiers before choosing representatives.
        # Attribute checks are deferred to the full equipped bar.
        if not sim.resolve_campaign_skill_bar_config(
            stage,
            sa_supports=links if boss else row["sa_supports"],
            bon_supports=row["bon_supports"] if boss else links,
            clear_skill_mode=clear_mode,
            herald_mode="none",
            use_wind_dancer=False,
        ):
            continue
        req = gem_meta.calc_global_support_reqs([(host, links)])
        groups.setdefault(req, []).append(links)
    return groups


def _pack_tiebreak(result):
    """Compare equally fast clears against mixed packs and increased monster life."""
    probe = result.get("tough_pack_2x_herald_events") or result.get("freeze_stress", {}).get("hp2_threshold2", {})
    coverage = probe.get("packs_with_herald_damage", 0) if probe.get("sustained") else 0
    return result["clear_tough_pack_dps"], coverage, result["clear_min_mana_pct"]


def _campaign_link_probe(job):
    stage, row, nodes, tmap, lesson, key, links, partners, _ = job
    boss = key == "sa_supports"
    other = "bon_supports" if boss else "sa_supports"
    for partner in partners:
        trial = dict(row, **{key: links, other: partner})
        r = optimizer.evaluate_campaign_links(stage, trial, nodes, tmap, lesson)
        if not r:
            continue
        # Within a requirement group the same first compatible partner is used
        # throughout. Its score and any failure penalty are constant. Only the
        # timeline under test needs to pass here. Final pairs must pass both.
        if boss:
            ok = r["steady_no_flask_sustain_ok"] and not (r["boss_oom_events"] or r["prebuilt_100_glory_120s_oom"])
        else:
            ok = not (
                r["clear_oom_events"]
                or r["clear_tough_pack_oom"]
                or r["clear_packs_failed"]
                or r["clear_tough_pack_failed"]
            ) and optimizer.passes_campaign_kept_herald_gate(r)
        return (r["score"], () if boss else _pack_tiebreak(r)) if ok else None
    return None


def _campaign_ring_profiles(stage, row):
    profile = row["accessory_profile"]
    base, _ = items_base.split_ring_profile(profile)
    options = [profile]
    if stage > 1 and base in ("flat_ele_dmg", "mana_sustain", "spirit_amulet"):
        options.extend((base, base + "+leech", base + "+double_leech"))
    return tuple(dict.fromkeys(options))


def search_joint_campaign_links(pack: dict, *, workers: int = 4, stages: tuple[int, ...] = tuple(range(1, 7))) -> None:
    """Cross independent boss and pack timelines under shared attribute and ring constraints.

    For a fixed Act, ring profile and skill bar, only support colours couple
    the two groups. Rank each colour combination separately, then replay all
    pairs of winners with the production sustain, herald and travel checks.
    """
    maps = builder.plan_10stage_travel_maps_for_results(pack)
    meta = pack["campaign_stage_meta"]
    lesson = pack["early"]["karui_lesson"]
    jobs = []
    counts = {}
    for stage in stages:
        row = meta[str(stage)]
        nodes = pack["campaign_nodes"][str(stage)]
        groups = {key: _campaign_groups(stage, row, key) for key in ("sa_supports", "bon_supports")}
        for profile in _campaign_ring_profiles(stage, row):
            rec = dict(row, accessory_profile=profile)
            counts[stage, profile] = {key: sum(map(len, buckets.values())) for key, buckets in groups.items()}
            for key, other in (("sa_supports", "bon_supports"), ("bon_supports", "sa_supports")):
                partners = tuple(group[0] for group in groups[other].values())
                for req, group in groups[key].items():
                    for links in group:
                        jobs.append((stage, rec, nodes, maps[stage], lesson, key, links, partners, req))

    with _pool_ctx(workers) as executor:
        scores = executor.map(_campaign_link_probe, jobs, chunksize=12) if executor else map(_campaign_link_probe, jobs)
        best = {}
        for job, score in zip(jobs, scores, strict=True):
            stage, rec, _, _, _, key, links, _, req = job
            by_req = best.setdefault((stage, rec["accessory_profile"], key), {})
            if score is not None and (req not in by_req or score > by_req[req][0]):
                by_req[req] = score, links
        pairs = []
        for stage, profile in counts:
            bosses = best.get((stage, profile, "sa_supports"), {}).values()
            blades = best.get((stage, profile, "bon_supports"), {}).values()
            for (_, boss), (_, blade) in product(bosses, blades):
                trial = dict(
                    meta[str(stage)], accessory_profile=profile, sa_supports=list(boss), bon_supports=list(blade)
                )
                pairs.append((stage, trial, pack["campaign_nodes"][str(stage)], maps[stage], lesson))
        results = list(executor.map(_replay, pairs, chunksize=4) if executor else map(_replay, pairs))
    for stage in stages:
        old = meta[str(stage)]
        nodes = pack["campaign_nodes"][str(stage)]
        initial = optimizer.replay_campaign_clear(stage, old, nodes, maps[stage], lesson)
        candidates = [
            (sc, job[1]) for sc, job in zip(results, pairs, strict=True) if job[0] == stage and sc is not None
        ]
        winner = initial
        for score, trial in sorted(candidates, key=lambda pair: -pair[0]):
            if initial and score <= initial["score"]:
                break
            try:
                proposed = dict(pack, campaign_stage_meta={**meta, str(stage): trial})
                replanned = builder.plan_10stage_travel_maps_for_results(proposed)
                if replanned != maps:
                    # A support colour can move an attribute between two nodes
                    # without changing any totals. Replay the exact assignments
                    # and refund caps before discarding a higher-scoring pair.
                    _, before = search_progression(pack, active_stages=(), workers=1, travel_maps=maps)
                    _, after = search_progression(proposed, active_stages=(), workers=1, travel_maps=replanned)
                    if any(
                        a["score"] != (score if i == stage else b["score"])
                        for i, (a, b) in enumerate(zip(after["stages"], before["stages"], strict=True), 1)
                    ):
                        continue
            except (AssertionError, RuntimeError, ValueError):
                continue
            winner = optimizer.replay_campaign_clear(stage, trial, nodes, replanned[stage], lesson)
            if not winner or winner["score"] != score:
                raise ValueError(f"Joint campaign link replay mismatch in Act {stage}")
            # A sub-DPS rounding difference at 60s can reverse at 120s.
            if (
                initial
                and winner["boss_dps"] == initial["boss_dps"]
                and winner["clear_dps"] == initial["clear_dps"]
                and winner["boss_dps_120s"] < initial["boss_dps_120s"]
                and winner["boss_min_mana_pct"] < initial["boss_min_mana_pct"]
            ):
                winner = initial
                continue
            maps = replanned
            meta[str(stage)] = {**trial, **winner}
            break
        if not winner:
            raise ValueError(f"No viable campaign links in Act {stage}")

        # One-shot pack clears can tie on the main score while leaving a
        # large difference against a rare. Keep the boss links, sustain and
        # travel fixed and compare tied Blade groups on the tougher packs.
        # Hold the original mana floor fixed. Updating the floor after
        # each tie makes the winner depend on the order of the candidates.
        mana_floor = min(winner["boss_min_mana_pct"], winner["clear_min_mana_pct"])
        for score, trial in candidates:
            if (
                score != winner["score"]
                or trial["sa_supports"] != winner["sa_supports"]
                or trial["accessory_profile"] != winner["accessory_profile"]
                or trial["bon_supports"] == winner["bon_supports"]
            ):
                continue
            result = optimizer.replay_campaign_clear(stage, trial, nodes, maps[stage], lesson)
            if (
                result
                and result["score"] == score
                and _pack_tiebreak(result) > _pack_tiebreak(winner)
                and min(result["boss_min_mana_pct"], result["clear_min_mana_pct"]) >= mana_floor
                and result["clear_dps"] >= winner["clear_dps"]
            ):
                proposed = dict(pack, campaign_stage_meta={**meta, str(stage): trial})
                if builder.plan_10stage_travel_maps_for_results(proposed) == maps:
                    winner = result
                    meta[str(stage)] = {**trial, **winner}

        # A capped sustain score can hide a large difference in mana left.
        # Compare identical links so a tie never trades away pack coverage.
        def headroom(result):
            return min(result["boss_min_mana_pct"], result["clear_min_mana_pct"])

        margins = {}
        for profile in _campaign_ring_profiles(stage, meta[str(stage)]):
            trial = dict(meta[str(stage)], accessory_profile=profile)
            result = optimizer.replay_campaign_clear(stage, trial, nodes, maps[stage], lesson)
            if not result or result["score"] != winner["score"]:
                continue
            margins[profile] = headroom(result)
            if headroom(result) <= headroom(winner):
                continue
            proposed = dict(pack, campaign_stage_meta={**meta, str(stage): trial})
            if builder.plan_10stage_travel_maps_for_results(proposed) == maps:
                winner = result
                meta[str(stage)] = {**trial, **winner}
        # The route can change while the links stay optimal.
        meta[str(stage)].update(winner, nodes=nodes, travel_map=maps[stage])
        pack["search_evidence"].setdefault(f"act_{stage}", {})["joint_link_search"] = {
            "tied_min_mana_pct": margins,
            "groups_by_profile": {p: ns for (n, p), ns in counts.items() if n == stage},
            "best_score_on_input_map": {
                p: max((score for score, r in candidates if r["accessory_profile"] == p), default=None)
                for n, p in counts
                if n == stage
            },
            "pairs_before_attribute_and_combat_checks": sum(
                ns["sa_supports"] * ns["bon_supports"] for (n, _), ns in counts.items() if n == stage
            ),
            "finalist_pairs_replayed": sum(job[0] == stage for job in pairs),
            "qualified_on_input_map": len(candidates),
            "before": initial["score"] if initial else None,
            "after": winner["score"],
            "profile": winner["accessory_profile"],
            "shadow_assault": winner["sa_supports"],
            "blade_of_night": winner["bon_supports"],
        }


def _mana_pairs(stage, row):
    """Cross ring suffixes with legal skill replacements, keeping unrelated affixes unchanged."""
    blade = tuple(row["bon_supports"])
    if stage <= 6:
        sa = tuple(row["sa_supports"])
        is_sa_clear = str(row.get("clear_skill_mode") or "blade_of_night") == "shadow_assault"
        # Include every legal boss link combination, even when Efficiency is absent.
        # Respect the boss-only Concentrated Area coverage restriction when SA is the clear skill.
        if not (is_sa_clear and "Concentrated Area" in sa):
            yield sa, blade
        sa_pool = tuple(
            s for s in sim.CAMPAIGN_LEGAL_SA_SUPPORTS_BY_ACT[stage] if not (is_sa_clear and s == "Concentrated Area")
        )
        for links in combinations(sa_pool, len(sa)):
            if set(links) != set(sa):
                yield links, blade
        return

    tier = TIERS[stage - 7]

    def options(current, catalog, validate):
        yield current
        for index, socket in enumerate(current):
            if not socket.startswith("Efficiency "):
                continue
            for name in catalog:
                if name in current:
                    continue
                links = (*current[:index], name, *current[index + 1 :])
                try:
                    validate(links, tier=tier)
                except ValueError:
                    continue
                yield links

    boss_options = options(tuple(row["supports_list"]), sim.SA_SUPPORT_CATALOG, sim.build_sa_support_profile)
    clear_options = list(options(blade, sim.BON_SUPPORT_CATALOG, sim.build_bon_support_profile))
    for sa in boss_options:
        for links in clear_options:
            yield sa, links


def _mana_score(job):
    stage, row, nodes, tmap, lesson = job
    if stage <= 6:
        r = optimizer.replay_campaign_clear(stage, row, nodes, tmap, lesson)
        if not r:
            return None
        return r["score"], r["boss_leech_mps"], r["clear_leech_mps"]
    tier = TIERS[stage - 7]
    r = optimizer._eval_endgame_record_on_tmap(row, tier, tmap)
    if not optimizer.passes_endgame_acceptance(r, tier):
        return None
    return r["score"], r["sustain"]["boss_leech_mps"], r["sustain"]["clear_leech_mps"]


def search_mana_links(pack: dict, *, workers: int = 4, stages: tuple[int, ...] = tuple(range(1, 11))) -> None:
    """Compete regeneration and physical leech with links on the actual ten-stage gear."""
    maps = builder.plan_10stage_travel_maps_for_results(pack)
    meta = pack["campaign_stage_meta"]
    lesson = pack["early"]["karui_lesson"]
    jobs = []
    for stage in stages:
        camp = stage <= 6
        row = meta[str(stage)] if camp else pack[TIERS[stage - 7]]
        key = "accessory_profile" if camp else "gear_suffix_profile"
        profile = row[key]
        base, _ = items_base.split_ring_profile(profile)
        profiles = [profile]
        if camp:
            profiles = list(_campaign_ring_profiles(stage, row))
        else:
            profiles.extend((base + "+leech", base + "+glove_leech"))
            if base in ("mana_leech_ring", "helm_crit_leech") or profile != base or stage == 7:
                profiles.append(base + "+regen")
            if stage > 7:
                profiles.append(base + "+double_leech")
        nodes = pack["campaign_nodes"][str(stage)] if camp else row["jewel_base_nodes"]
        pairs = list(_mana_pairs(stage, row))
        for choice in dict.fromkeys(profiles):
            for sa, blade in pairs:
                trial = dict(row, **{key: choice}, bon_supports=list(blade))
                if camp:
                    trial["sa_supports"] = list(sa)
                    jobs.append((stage, trial, nodes, maps[stage], lesson))
                    continue
                trial.update(supports_list=list(sa), sa_supports_override=list(sa), bon_supports_override=list(blade))
                # Keep generated profiles separate from the simulator's support lookup.
                # A cheaper trigger can free a damage socket on either attack (only when EE 52448 is allocated).
                ee_options = [row.get("ee_support_profile")]
                if "52448" in {str(n) for n in (row.get("asc_nodes") or ())}:
                    ee_options.extend(
                        k
                        for k, cfg in sim.EE_SUPPORT_PROFILES.items()
                        if not cfg.get("mana_to_life") and not cfg.get("rakiata")
                    )
                for style in dict.fromkeys((row["weapon_style"], "phys", "triple_ele")):
                    for ee in dict.fromkeys(ee_options):
                        candidate = dict(trial, weapon_style=style, ee_support_profile=ee)
                        jobs.append((stage, candidate, nodes, maps[stage], lesson))
    if workers > 1:
        with _pool_ctx(workers) as executor:
            scores = list(executor.map(_mana_score, jobs, chunksize=8))
    else:
        scores = list(map(_mana_score, jobs))
    for stage in stages:
        camp = stage <= 6
        label = f"act_{stage}" if camp else TIERS[stage - 7]
        key = "accessory_profile" if camp else "gear_suffix_profile"
        candidates = []
        stats = {}
        for job, result in zip(jobs, scores, strict=True):
            if job[0] != stage:
                continue
            trial = job[1]
            counts = stats.setdefault(
                trial[key],
                {
                    "tried": 0,
                    "passed_on_input_map": 0,
                    "without_efficiency": 0,
                    "without_boss_efficiency": 0,
                    "without_clear_efficiency": 0,
                },
            )
            counts["tried"] += 1
            # Hold all other inputs constant to measure the real suffix trade.
            if not camp and "same_links" not in counts:
                ev = optimizer._eval_endgame_record_on_tmap(trial, label, maps[stage])
                counts["same_links"] = (
                    None
                    if not ev
                    else {
                        "accepted": optimizer.passes_endgame_acceptance(ev, label),
                        **{
                            k: ev["sustain"][k]
                            for k in (
                                "leech_pct_frac",
                                "normal_leech_mps",
                                "eclipse_leech_mps",
                                "clear_leech_mps",
                                "boss_oom_events",
                                "clear_oom_events",
                                "min_mana_pct",
                                "clear_min_mana_pct",
                            )
                        },
                    }
                )
            if result is None:
                continue
            counts["passed_on_input_map"] += 1
            counts["best_score_on_input_map"] = max(counts.get("best_score_on_input_map", -float("inf")), result[0])
            sa = trial["sa_supports" if camp else "supports_list"]
            counts["without_boss_efficiency"] += int(not any(x.startswith("Efficiency ") for x in sa))
            counts["without_clear_efficiency"] += int(
                not any(x.startswith("Efficiency ") for x in trial["bon_supports"])
            )
            if not any(x.startswith("Efficiency ") for x in (*sa, *trial["bon_supports"])):
                counts["without_efficiency"] += 1
            candidates.append((result, trial))
        # Stable ties retain the incumbent. A better simulated score still needs
        # a legal planner bar, the same travel choices and a whole-build budget.
        for (score, boss_leech, clear_leech), trial in sorted(candidates, key=lambda x: -x[0][0]):
            proposal = {**pack, "campaign_stage_meta": {**meta, str(stage): trial}} if camp else {**pack, label: trial}
            try:
                if not camp:
                    ev = optimizer._eval_endgame_record_on_tmap(trial, label, maps[stage])
                    optimizer._sync_endgame_record_metrics(trial, ev, label, travel_map=maps[stage])
                    audit = builder.audit_stage_budget_from_record(label, trial, travel_map=maps[stage], res_stage=ev)
                    if not audit["passes_whole_build_budget_gate"]:
                        continue
                if builder.plan_10stage_travel_maps_for_results(proposal) != maps:
                    continue
            except (AssertionError, ValueError, RuntimeError):
                continue
            if camp:
                trial.update(
                    optimizer.replay_campaign_clear(
                        stage, trial, pack["campaign_nodes"][str(stage)], maps[stage], lesson
                    )
                )
                meta[str(stage)] = trial
            else:
                pack[label] = trial
            pack["search_evidence"].setdefault(label, {})["mana_link_search"] = {
                "profiles": stats,
                "selected": trial[key],
                "score": score,
                "boss_leech_mps": boss_leech,
                "clear_leech_mps": clear_leech,
                "shadow_assault": trial["sa_supports" if camp else "supports_list"],
                "blade_of_night": trial["bon_supports"],
                "weapon_style": trial["weapon_style"],
                "ee_profile": trial.get("ee_support_profile"),
            }
            break
        else:
            raise ValueError(f"No qualified mana and support combination for {label}")


def refine_boss_links(pack: dict, *, workers: int = 4) -> None:
    """Recheck every modeled Shadow Assault group after settling the gear and Blade links."""
    maps = builder.plan_10stage_travel_maps_for_results(pack)
    with _pool_ctx(workers) as executor:
        tier_specs: list[tuple[int, str, dict, list[str], dict, list[tuple[str, ...]]]] = []
        chunk_jobs: list[tuple[int, dict, list[str], dict, list[tuple[str, ...]]]] = []
        tier_chunk_ranges: list[tuple[int, int]] = []
        for stage, tier in enumerate(TIERS, 7):
            row = pack[tier]
            current = tuple(row["supports_list"])
            has_wd_59451 = "59451" in {str(n) for n in (row.get("nodes") or ())}
            pool = [
                name
                for name, spec in sim.SA_SUPPORT_CATALOG.items()
                if tier in spec["tiers"] and (name != "Withering Touch" or has_wd_59451 or name in current)
            ]
            links_list: list[tuple[str, ...]] = [current]
            for links in combinations(pool, len(current)):
                if set(links) == set(current):
                    continue
                try:
                    sim.build_sa_support_profile(links, tier=tier)
                except ValueError:
                    continue
                links_list.append(tuple(links))
            row_slim = _slim_rec(row)
            nodes_t = row["jewel_base_nodes"]
            tmap_t = maps[stage]
            tier_specs.append((stage, tier, row, nodes_t, tmap_t, links_list))
            c_start = len(chunk_jobs)
            c_sz = 256
            for ci in range(0, len(links_list), c_sz):
                chunk_jobs.append((stage, row_slim, nodes_t, tmap_t, links_list[ci : ci + c_sz]))
            tier_chunk_ranges.append((c_start, len(chunk_jobs)))
        # Two-stage lossless screen: fast (detailed=False) in chunked IPC across all C(N,k) combos, then exact
        # detailed=True replay on the starting baseline + top 80 fast finalists per tier.
        chunk_outs = (
            list(executor.map(_replay_boss_links_chunk, chunk_jobs, chunksize=1))
            if executor
            else list(map(_replay_boss_links_chunk, chunk_jobs))
        )
        verify_jobs: list[tuple[int, dict, list[str], dict, None]] = []
        tier_verify_meta: list[tuple[list[int], int]] = []
        for t_i, (stage, tier, row, nodes_t, tmap_t, links_list) in enumerate(tier_specs):
            c_start, c_end = tier_chunk_ranges[t_i]
            f_slice = [sc for sub in chunk_outs[c_start:c_end] for sc in sub]
            passing_count = sum(1 for sc in f_slice if sc is not None)
            ranked_idx = (
                [0]
                + sorted(
                    (i for i in range(1, len(links_list)) if f_slice[i] is not None),
                    key=lambda i: (-float(f_slice[i]), i),  # type: ignore[arg-type]
                )[:80]
            )
            tier_verify_meta.append((ranked_idx, passing_count))
            row_slim = _slim_rec(row)
            for idx in ranked_idx:
                links = links_list[idx]
                trial_s = (
                    row_slim
                    if idx == 0
                    else dict(
                        row_slim,
                        supports_list=list(links),
                        sa_supports_override=list(links),
                        supports=sim.canonical_sa_support_key(links, tier=tier),
                    )
                )
                verify_jobs.append((stage, trial_s, nodes_t, tmap_t, None))
        verify_scores = (
            list(executor.map(_replay, verify_jobs, chunksize=8)) if executor else list(map(_replay, verify_jobs))
        )
        v_off = 0
        for t_i, (stage, tier, row, _nodes_t, _tmap_t, links_list) in enumerate(tier_specs):
            ranked_idx, passing_count = tier_verify_meta[t_i]
            v_slice = verify_scores[v_off : v_off + len(ranked_idx)]
            v_off += len(ranked_idx)
            base_det = v_slice[0]
            if base_det is None:
                raise ValueError(f"Invalid starting Shadow Assault configuration for {tier}")
            passing = []
            for idx, sc in zip(ranked_idx, v_slice, strict=True):
                if sc is None:
                    continue
                links = links_list[idx]
                trial = (
                    row
                    if idx == 0
                    else dict(
                        row,
                        supports_list=list(links),
                        sa_supports_override=list(links),
                        supports=sim.canonical_sa_support_key(links, tier=tier),
                    )
                )
                passing.append((float(sc), trial))
            selected = float(base_det)
            for score, trial in sorted(passing, key=lambda x: -x[0]):
                if score <= float(base_det):
                    break
                try:
                    if builder.plan_10stage_travel_maps_for_results({**pack, tier: trial}) != maps:
                        continue
                    result = optimizer._eval_endgame_record_on_tmap(trial, tier, maps[stage])
                    optimizer._sync_endgame_record_metrics(trial, result, tier, travel_map=maps[stage])
                    audit = builder.audit_stage_budget_from_record(
                        tier, trial, travel_map=maps[stage], res_stage=result
                    )
                except (AssertionError, ValueError, RuntimeError):
                    continue
                if audit["passes_whole_build_budget_gate"]:
                    pack[tier] = trial
                    selected = score
                    break
            pack["search_evidence"].setdefault(tier, {})["settled_boss_links"] = {
                "replayed": len(links_list),
                "passed_on_input_map": passing_count,
                "before": float(base_det),
                "after": selected,
                "supports": pack[tier]["supports_list"],
            }


def refine_anoints(pack: dict, *, workers: int = 4) -> None:
    """Reconsider all affordable anointments on the settled tree and travel map."""
    maps = builder.plan_10stage_travel_maps_for_results(pack)
    geom = optimizer.je.get_default_geometry()
    jobs = []
    for stage, tier in enumerate(TIERS, 7):
        row = pack[tier]
        taken = set(row["nodes"]) | set(row.get("disconnected_nodes", ()))
        excluded = {n for j in row["jewel_loadout"] for n in j.get("notables", ())}
        cap = optimizer.ANOINT_SEARCH_BUDGET_CAP_DIV[tier]
        names = [row["amulet_anoint"]]
        for nid, node in geom.anointable_notables.items():
            # The exported amulet identifies the notable by name.
            try:
                geom.resolve_anointable_notable_nid(node["name"])
            except ValueError:
                continue
            name = node["name"]
            if nid in taken or name in excluded or name == names[0]:
                continue
            price = optimizer.inv_budget.verified_anoint_cost_div(name)[0]
            if cap is None or (price is not None and price <= cap + 1e-9):
                names.append(name)
        jobs.extend(
            (stage, dict(row, amulet_anoint=name), row["jewel_base_nodes"], maps[stage], pack["early"]["karui_lesson"])
            for name in names
        )
    if workers > 1:
        with _pool_ctx(workers) as executor:
            scores = list(
                executor.map(_replay, [(st, _slim_rec(r), n, tm, ls) for st, r, n, tm, ls in jobs], chunksize=16)
            )
    else:
        scores = list(map(_replay, jobs))
    for stage, tier in enumerate(TIERS, 7):
        qualified = [
            (score, job[1]) for score, job in zip(scores, jobs, strict=True) if job[0] == stage and score is not None
        ]
        for score, trial in sorted(qualified, key=lambda pair: -pair[0]):
            try:
                if builder.plan_10stage_travel_maps_for_results({**pack, tier: trial}) != maps:
                    continue
                result = optimizer._eval_endgame_record_on_tmap(trial, tier, maps[stage])
                optimizer._sync_endgame_record_metrics(trial, result, tier, travel_map=maps[stage])
                audit = builder.audit_stage_budget_from_record(tier, trial, travel_map=maps[stage], res_stage=result)
            except (ValueError, RuntimeError, AssertionError):
                continue
            if not audit["passes_whole_build_budget_gate"]:
                continue
            pack[tier] = trial
            pack["search_evidence"][tier]["final_anoints"] = {
                "checked": sum(j[0] == stage for j in jobs),
                "passed_simulation": len(qualified),
                "selected": trial["amulet_anoint"],
                "score": score,
            }
            break
        else:
            raise ValueError(f"No eligible anoint for {tier}")


def _eval_asc_trial(job):
    tier, trial, tmap = job
    result = optimizer._eval_endgame_record_on_tmap(trial, tier, tmap, skip_diagnostics=True)
    if not optimizer.passes_endgame_acceptance(result, tier):
        return None
    audit = builder.audit_stage_budget_from_record(tier, trial, travel_map=tmap, res_stage=result)
    if not audit["passes_whole_build_budget_gate"]:
        return None
    return result


def refine_ascendancies(pack: dict, *, workers: int = 1, search_profile: str = "fast") -> None:
    """Recheck ascendancies after jewels, supports and conversion have settled."""
    maps = builder.plan_10stage_travel_maps_for_results(pack)
    with _pool_ctx(workers) as executor:
        for stage, tier in enumerate(TIERS, 7):
            row = pack[tier]
            options = [row]
            _, _sp = resolve_search_profile(search_profile)
            all_monk_ascs = optimizer.get_monk_ascendancies(include_all_monk=True)
            cand_ascs = (
                optimizer.prescreen_polish_ascendancies(
                    row,
                    tier,
                    all_monk_ascs,
                    optimizer._make_cached_polish_eval(tier, skip_diagnostics=True),
                    top_overall=_sp["asc_prescreen_overall"],
                    top_per_class=_sp["asc_prescreen_per_class"],
                    try_open_options=True,
                )
                if _sp["asc_prescreen_overall"] > 0
                else all_monk_ascs
            )
            for asc in cand_ascs:
                if len(asc["asc_nodes"]) != len(row["asc_nodes"]) or set(asc["asc_nodes"]) == set(row["asc_nodes"]):
                    continue
                _trial_asc = dict(
                    row,
                    ascendancy=asc.get("ascendancy"),
                    asc_nodes=asc["asc_nodes"],
                    ascendancy_key=asc["key"],
                    asc_overrides=asc["asc_overrides"],
                )
                # Lead me through Grace (8143) disables Equipment Spirit: never carry Solar Amulet onto a Grace asc!
                if "8143" in set(asc["asc_nodes"]) and str(_trial_asc.get("amulet_mode") or "").lower() == "solar":
                    _trial_asc["amulet_mode"] = "amber"
                    _trial_asc["use_solar_amulet"] = False
                options.append(_trial_asc)
            feasible = []
            for trial in options:
                try:
                    planned = builder.plan_10stage_travel_maps_for_results({**pack, tier: trial})
                except (AssertionError, ValueError, RuntimeError):
                    continue
                if planned != maps:
                    continue
                if stage <= 8:
                    # Keep Act 6 -> Early -> Mid strictly on the same Monk ascendancy class!
                    cur_cls = sim.infer_ascendancy_from_nodes(row.get("asc_nodes"), row.get("asc_overrides"))
                    try_cls = sim.infer_ascendancy_from_nodes(trial.get("asc_nodes"), trial.get("asc_overrides"))
                    if try_cls != cur_cls:
                        continue
                    transitions = [
                        dict(
                            pack["campaign_stage_meta"]["6"],
                            stage=6,
                            reg_nodes=pack["campaign_nodes"]["6"],
                            travel_map=maps[6],
                        )
                    ]
                    for st in (7, 8):
                        rec = trial if stage == st else pack[TIERS[st - 7]]
                        transitions.append(dict(rec, stage=st, reg_nodes=rec["jewel_base_nodes"], travel_map=maps[st]))
                    if any(change["total"] > 10 for change in builder.compute_stage_transitions(transitions).values()):
                        continue
                feasible.append(trial)
            jobs = [(tier, trial, maps[stage]) for trial in feasible]
            evals = (
                list(executor.map(_eval_asc_trial, jobs, chunksize=2))
                if executor and len(jobs) > 1
                else list(map(_eval_asc_trial, jobs))
            )
            passed = [
                (result["score"], trial, result)
                for trial, result in zip(feasible, evals, strict=True)
                if result is not None
            ]
            if not passed:
                raise ValueError(f"{tier} has no qualified ascendancy on the final travel plan")
            score, winner, metrics = max(passed, key=lambda entry: entry[0])
            optimizer._sync_endgame_record_metrics(winner, metrics, tier, travel_map=maps[stage])
            pack[tier] = winner
            pack["search_evidence"][tier]["settled_ascendancies"] = {
                "checked": len(options),
                "qualified": len(passed),
                "score": score,
                "selected": winner["ascendancy_key"],
            }


def _ice_probe(job):
    record, tm, trials = job
    result = optimizer._eval_endgame_record_on_tmap(
        record, "chase", tm, ambush_trials=trials, skip_diagnostics=(trials == 0)
    )
    if not optimizer.passes_endgame_acceptance(result, "chase"):
        return None
    profile = result["freeze_profile"]
    if not profile.get("ambush"):
        return None
    if profile["ambush"]["cold_share"] != 1 or result["offense"]["hit_pct"] != 100 or result["offense"]["inev_crit"]:
        return None
    metrics = {
        "score": result["score"],
        "boss": result["offense"]["sustained_boss_dps"],
        "clear": result["clearing"]["clear_dps"],
        "margin": profile["ambush"]["weak_crit_buildup_at_double_threshold"],
    }
    if trials:
        counts = profile["ambush_roll_sensitivity"]
        probes = [r for k, r in counts.items() if k.startswith(("hp2_", "hp3_"))]
        if any(r["oom_events"] or r["grasp_or_ice_damage"] < r["packs"] for r in probes):
            return None
        metrics["packs_per_case"] = 4 * trials
        metrics["ice_hits"] = [
            r["ice_damage"] for k, r in counts.items() if k.startswith(("hp2_", "hp3_")) and k.endswith("_uniform")
        ]
        metrics["cleared"] = [
            r["cleared"] for k, r in counts.items() if k.startswith(("hp2_", "hp3_")) and k.endswith("_uniform")
        ]
    return metrics


def refine_ice_reliability(pack: dict, *, workers: int = 4, search_profile: str = "fast") -> None:
    """Break near ties using actual Ice coverage under both critical-roll models."""
    row = pack["chase"]
    if (
        row.get("herald_mode") != "ice"
        or "Ice Bite II" in (row.get("bon_supports_override") or row.get("bon_supports") or ())
        or items_base.EXTRA_DAGGER_BASES.get(row.get("weapon_base"), {}).get("lucky_ambush")
    ):
        return
    tm = builder.plan_10stage_travel_maps_for_results(pack)[10]
    ref = _ice_probe((row, tm, 0))
    if not ref:
        return
    base = set(row["jewel_base_nodes"])
    root = graph.START_ID
    avoid = set(row["disconnected_nodes"])
    names = {row.get("amulet_anoint")}
    for j in row.get("jewel_loadout", ()):
        names.update(j.get("notables", ()))
    movable = {
        n
        for n, d in graph.EFF_NODES.items()
        if n in graph.VALID
        and n not in avoid
        and n not in graph.ATTR_NODES
        and n != root
        and d.get("stats")
        and d.get("name") not in names
        and not any(d.get(k) for k in ("isKeystone", "isJewelSocket", "isMastery", "ascendancyName"))
        and not any(graph.NODE_STATS[n].get(k) for k in ("str", "dex", "int"))
    }
    # Exchange a whole one- or two-point branch, including its connector.
    options = [row]
    seen = {frozenset(base)}
    for drop in sorted(movable & base, key=int):
        keep = (base - {drop}) & optimizer.connected_from_start(base - {drop})
        if len(base - keep) > 2 or not (base - keep) <= movable:
            continue
        frontier = set().union(*(graph.ADJ[i] for i in keep | {root})) & movable - base
        for first in sorted(frontier, key=int):
            ends = {first} if len(base - keep) == 1 else (set(graph.ADJ[first]) & movable) - base
            for last in sorted(ends, key=int):
                ns = frozenset(keep | {first, last})
                if (
                    len(ns) != len(base)
                    or ns in seen
                    or optimizer.has_attribute_node_bloat(ns)
                    or not graph.MONK_GRAPH.satisfies_unlock_constraints(ns | avoid)
                ):
                    continue
                seen.add(ns)
                options.append(dict(row, jewel_base_nodes=sorted(ns, key=int), nodes=sorted(ns | avoid, key=int)))

    def evaluate(rows, trials):
        jobs = [(r, tm, trials) for r in rows]
        if workers <= 1:
            return list(map(_ice_probe, jobs))
        with _pool_ctx(workers) as ex:
            return list(ex.map(_ice_probe, jobs, chunksize=1 if trials else 6))

    scores = evaluate(options, 0)
    # Preserve the weaker-hand threshold, both DPS figures within 1%, and
    # the ten-stage score within one point before comparing roll sensitivity.
    close = [
        r
        for r, m in zip(options, scores, strict=True)
        if m
        and m["score"] >= ref["score"] - 1
        and m["margin"] >= ref["margin"]
        and m["boss"] >= ref["boss"] * 0.99
        and m["clear"] >= ref["clear"] * 0.99
    ]
    _, _sp_ice = resolve_search_profile(search_profile)
    probes = evaluate(close, _sp_ice["ice_selection_trials"])
    if not probes or not probes[0]:
        return
    incumbent = probes[0]
    eligible = [
        i
        for i, x in enumerate(probes)
        if x and all(a >= b for key in ("cleared", "ice_hits") for a, b in zip(x[key], incumbent[key], strict=True))
    ]
    best = max(eligible, key=lambda i: (min(probes[i]["ice_hits"]), sum(probes[i]["ice_hits"]), probes[i]["score"]))
    pack["chase"] = close[best]
    chosen = set(close[best]["jewel_base_nodes"])
    pack["search_evidence"]["chase"]["freeze_route_trials"] = {
        "checked": len(options),
        "eligible": len(eligible),
        "randomized": len(close),
        "before": incumbent,
        "after": probes[best],
        "order": "2x independent, 2x shared, 3x independent, 3x shared. Random opener, expected later hits.",
        "added": sorted(chosen - base),
        "removed": sorted(base - chosen),
    }


def _run_tier_freeze_branch_recover(
    pack: dict, tier: str, *, workers: int, limit: int, search_profile: str = "fast"
) -> dict:
    _, _sp = resolve_search_profile(search_profile)
    evidence = pack["search_evidence"].setdefault(tier, {})
    evidence["freeze_loadouts"] = search_freeze_loadouts(pack, tier, workers=workers, search_profile=search_profile)
    evidence["branch_search"] = search_branches(
        pack, tier, workers=workers, width=limit, max_hops=_sp["branch_max_hops"]
    )
    evidence["clear_recovery"] = recover_clear(pack, tier, workers=workers)
    return evidence


def _compress_invoker_endgame_bridges(
    pack: dict, *, workers: int = 4, enforce_respec_cap: bool = False
) -> dict[str, int]:
    """Run simulator-verified multi-node Attribute bridge compression on Early, Mid, Late, and Chase."""
    stats: dict[str, int] = {}
    maps = builder.plan_10stage_travel_maps_for_results(pack)
    for idx, tier in enumerate(TIERS, start=7):
        rec = pack[tier]
        base_nodes = list(rec.get("jewel_base_nodes") or rec.get("nodes") or ())
        disc = {str(x) for x in (rec.get("disconnected_nodes") or ())}
        budget = len(set(base_nodes) | disc)
        prot = {n for n in base_nodes if n in graph.JEWEL_NODES}
        # When compressing Early before Mid, prefer refills already in Mid so Early -> Mid stays <= 10;
        # when compressing Mid after Early, always enforce Early -> Mid <= 10!
        peer_nodes = (
            set(pack["mid"]["jewel_base_nodes"])
            if tier == "early"
            else (set(pack["early"]["jewel_base_nodes"]) if tier == "mid" else set())
        )

        def _eval_tier_cand(
            cset: set[str],
            _tier: str = tier,
            _idx: int = idx,
            _rec: dict = rec,
            _disc: set[str] = disc,
            _peer: set[str] = peer_nodes,
        ) -> tuple[bool, float]:
            bb = sorted(cset - _disc, key=int)
            full_n = sorted(set(bb) | _disc, key=int)
            if optimizer.has_attribute_node_bloat(bb) or not graph.MONK_GRAPH.satisfies_unlock_constraints(full_n):
                return False, -1e9
            trial = dict(_rec, nodes=full_n, jewel_base_nodes=bb)
            pack2 = dict(pack)
            pack2[_tier] = trial
            try:
                planned = builder.plan_10stage_travel_maps_for_results(pack2)
                tm2 = planned[_idx]
            except (AssertionError, ValueError, RuntimeError):
                return False, -1e9
            if enforce_respec_cap and _idx in (7, 8):
                e_rec = pack2["early"]
                m_rec = pack2["mid"]
                if (
                    optimizer._calc_early_to_mid_respec(
                        e_rec["jewel_base_nodes"],
                        e_rec["disconnected_nodes"],
                        e_rec["asc_nodes"],
                        m_rec["jewel_base_nodes"],
                        m_rec["disconnected_nodes"],
                        m_rec["asc_nodes"],
                        planned[7],
                        planned[8],
                    )["total"]
                    > 10
                ):
                    return False, -1e9
                if _idx == 7:
                    a6 = set(pack2["campaign_nodes"]["6"])
                    flips = sum(planned[6][i] != planned[7][i] for i in a6 & set(e_rec["nodes"]) & graph.ATTR_NODES)
                    asc_rm = set(pack2["campaign_stage_meta"]["6"]["asc_nodes"]) - set(e_rec["asc_nodes"])
                    if len(a6 - set(e_rec["nodes"])) + flips + len(asc_rm) > 10:
                        return False, -1e9
            ev2 = optimizer._eval_endgame_record_on_tmap(trial, _tier, tm2, skip_diagnostics=False)
            if not optimizer.passes_endgame_acceptance(ev2, _tier):
                return False, -1e9
            if _tier != "chase":
                aud2 = builder.audit_stage_budget_from_record(_tier, trial, travel_map=tm2, res_stage=ev2)
                if not aud2["passes_whole_build_budget_gate"]:
                    return False, -1e9
            # Small tie-breaker toward nodes already shared with the adjacent stage (Early <-> Mid)
            # so joint Early+Mid compression stays naturally within the 10-point Early->Mid respec cap.
            overlap_bonus = 0.05 * len(set(bb) & _peer) if _peer else 0.0
            return True, float(ev2["score"]) + overlap_bonus

        new_all, moves = trees.compress_attribute_bridges(
            sorted(set(base_nodes) | disc, key=int),
            budget,
            graph.START_ID,
            graph.ADJ,
            graph.ATTR_NODES,
            _eval_tier_cand,
            protected=prot,
            disconnected_allowed=disc,
            max_k=4,
            max_rounds=10,
        )
        stats[tier] = len(moves)
        if moves:
            new_bb = sorted(set(new_all) - disc, key=int)
            rec["jewel_base_nodes"] = new_bb
            rec["nodes"] = sorted(set(new_bb) | disc, key=int)
            maps = builder.plan_10stage_travel_maps_for_results(pack)
            ev_fin = optimizer._eval_endgame_record_on_tmap(rec, tier, maps[idx])
            optimizer._sync_endgame_record_metrics(rec, ev_fin, tier, travel_map=maps[idx])
    return stats


def _compress_invoker_campaign_bridges(pack: dict) -> int:
    """Simultaneously compress nested 1..4-node Attribute bridges across Campaign Acts 1-6 (0 respec preserved)."""
    applied_total = 0
    early_set = set(pack["early"]["jewel_base_nodes"])
    lesson = pack["early"]["karui_lesson"]
    for _ in range(10):
        camp = {a: set(pack["campaign_nodes"][str(a)]) for a in range(1, 7)}
        maps = builder.plan_10stage_travel_maps_for_results(pack)
        e_rec0 = pack["early"]
        base_flips = sum(maps[6][i] != maps[7][i] for i in camp[6] & set(e_rec0["nodes"]) & graph.ATTR_NODES)
        base_asc_rm = len(set(pack["campaign_stage_meta"]["6"]["asc_nodes"]) - set(e_rec0["asc_nodes"]))
        max_a6_respec = max(10, len(camp[6] - set(e_rec0["nodes"])) + base_flips + base_asc_rm)
        base_scores = {
            a: _replay((a, pack["campaign_stage_meta"][str(a)], sorted(camp[a], key=int), maps[a], lesson))
            for a in range(1, 7)
        }
        if any(s is None for s in base_scores.values()):
            break
        # Collect unique bridge upgrades across Acts 1..6
        best_pick: tuple[tuple[int, float, int], dict[int, set[str]]] | None = None
        seen_moves: set[tuple[tuple[str, ...], tuple[str, ...]]] = set()
        for src_a in range(1, 7):
            cands = trees.find_attribute_bridge_replacements(
                camp[src_a], graph.START_ID, graph.ADJ, graph.ATTR_NODES, max_k=4, protected=graph.JEWEL_NODES
            )
            for bc in cands:
                mk = (bc.drop_nodes, bc.add_nodes)
                if mk in seen_moves:
                    continue
                seen_moves.add(mk)
                drop_s = set(bc.drop_nodes)
                add_s = set(bc.add_nodes)
                # Find earliest act where drop_s is fully present; apply simultaneously to all acts >= first_a
                first_a = next((a for a in range(1, 7) if drop_s <= camp[a]), None)
                if first_a is None:
                    continue
                if first_a > 1 and (camp[first_a - 1] & drop_s):
                    # Partial overlap in earlier act would break strict nesting; skip
                    continue
                trial_camp = {a: set(camp[a]) for a in range(1, 7)}
                for a in range(first_a, 7):
                    trial_camp[a] = (trial_camp[a] - drop_s) | add_s
                # If `first_a < src_a` and removing `drop_s` disconnects an earlier act because the
                # shortcut bridge relies on 1-2 nodes first taken in `src_a` (e.g. `34233+21336` in Act 2
                # for Act 1's `8975+53960 -> 32545`), pull those connector nodes early from `camp[src_a]`
                # and defer an equal count of weak leaves to `a + 1` (preserving 0-respec nesting!).
                ok_pull = True
                for a in range(first_a, src_a):
                    if progression.verify_connected(trial_camp[a], graph.START_ID, graph.ADJ):
                        continue
                    pool_a = (camp[src_a] - drop_s) | add_s | {graph.START_ID}
                    # Shortest path inside `pool_a` bridging the disconnected components of `trial_camp[a]`
                    cur_s = set(trial_camp[a])
                    for _ in range(3):
                        if progression.verify_connected(cur_s, graph.START_ID, graph.ADJ):
                            break
                        comp0 = optimizer.connected_from_start(cur_s) | {graph.START_ID}
                        comp_rem = cur_s - comp0
                        if not comp_rem:
                            break
                        q_p: deque[list[str]] = deque()
                        seen_p = set(comp0)
                        for u in sorted(comp0, key=int):
                            for nb in graph.ADJ.get(u, ()):
                                if nb in pool_a and nb not in seen_p:
                                    seen_p.add(nb)
                                    q_p.append([nb])
                        bridge_extra: list[str] | None = None
                        while q_p:
                            p_cur = q_p.popleft()
                            if p_cur[-1] in comp_rem:
                                bridge_extra = p_cur[:-1]
                                break
                            if len(p_cur) >= 4:
                                continue
                            for nb in graph.ADJ.get(p_cur[-1], ()):
                                if nb in pool_a and nb not in seen_p:
                                    seen_p.add(nb)
                                    q_p.append([*p_cur, nb])
                        if not bridge_extra:
                            ok_pull = False
                            break
                        cur_s.update(bridge_extra)
                    if not ok_pull or not progression.verify_connected(cur_s, graph.START_ID, graph.ADJ):
                        ok_pull = False
                        break
                    # Propagate pulled nodes to acts `a..src_a-1` and peel excess weak leaves from `cur_s`
                    pulled = cur_s - trial_camp[a]
                    protected_a = add_s | pulled | (trial_camp[a - 1] if a > 1 else set())
                    while len(cur_s) > len(camp[a]):
                        Vf_a = cur_s | {graph.START_ID}
                        leaves_a = [
                            n
                            for n in cur_s
                            if n not in protected_a
                            and n not in graph.JEWEL_NODES
                            and n != graph.START_ID
                            and sum(1 for nb in graph.ADJ.get(n, ()) if nb in Vf_a) <= 1
                            and not optimizer.has_attribute_node_bloat(cur_s - {n})
                        ]
                        if not leaves_a:
                            ok_pull = False
                            break
                        drop_l = min(
                            leaves_a,
                            key=lambda n: (
                                0 if n in graph.ATTR_NODES else 1,
                                optimizer._invoker_node_heuristic(n),
                                int(n),
                            ),
                        )
                        cur_s.remove(drop_l)
                    if not ok_pull:
                        break
                    trial_camp[a] = cur_s
                    for k in range(a + 1, src_a):
                        trial_camp[k].update(pulled)
                if not ok_pull:
                    continue
                total_pts_saved = sum(len(camp[a]) - len(trial_camp[a]) for a in range(first_a, 7))
                # If points were saved in any act >= first_a (including when an added node was already
                # allocated in a later act, e.g. Act 1 adding `34233+32545` where Act 2+ already has `34233`),
                # greedily refill at the earliest act that has free budget and propagate forward!
                ok_fill = True
                for a in range(first_a, 7):
                    while len(trial_camp[a]) < len(camp[a]):
                        V_f = trial_camp[a] | {graph.START_ID}
                        fr = sorted(
                            {
                                nb
                                for u in V_f
                                for nb in graph.ADJ.get(u, ())
                                if nb not in V_f
                                and nb not in graph.ATTR_NODES
                                and nb not in graph.JEWEL_NODES
                                and nb not in drop_s
                                and (graph.RAW_NODES.get(nb) or {}).get("stats")
                                and not (graph.RAW_NODES.get(nb) or {}).get("ascendancyName")
                            },
                            key=lambda x: (0 if x in early_set else 1, -optimizer._invoker_node_heuristic(x), int(x)),
                        )
                        picked_r = next(
                            (cand_r for cand_r in fr[:16] if not any(cand_r in trial_camp[k] for k in range(a, 7))),
                            None,
                        )
                        if picked_r is None:
                            ok_fill = False
                            break
                        for k in range(a, 7):
                            if len(trial_camp[k]) < len(camp[k]):
                                trial_camp[k].add(picked_r)
                    if not ok_fill:
                        break
                if not ok_fill:
                    continue
                # Validate strict budgets, nesting, connectivity, bloat, travel maps, and Act 6 -> Early <= 10
                ok_all = True
                for a in range(1, 7):
                    if len(trial_camp[a]) != len(camp[a]):
                        ok_all = False
                        break
                    if a > 1 and not (trial_camp[a - 1] <= trial_camp[a]):
                        ok_all = False
                        break
                    if not progression.verify_connected(trial_camp[a], graph.START_ID, graph.ADJ):
                        ok_all = False
                        break
                    if optimizer.has_attribute_node_bloat(trial_camp[a]):
                        ok_all = False
                        break
                    if not graph.MONK_GRAPH.satisfies_unlock_constraints(trial_camp[a]):
                        ok_all = False
                        break
                if not ok_all:
                    continue
                pack2 = dict(pack, campaign_nodes={str(a): sorted(trial_camp[a], key=int) for a in range(1, 7)})
                try:
                    maps2 = builder.plan_10stage_travel_maps_for_results(pack2)
                except (AssertionError, ValueError, RuntimeError):
                    continue
                e_rec = pack2["early"]
                flips = sum(maps2[6][i] != maps2[7][i] for i in trial_camp[6] & set(e_rec["nodes"]) & graph.ATTR_NODES)
                asc_rm = set(pack2["campaign_stage_meta"]["6"]["asc_nodes"]) - set(e_rec["asc_nodes"])
                if len(trial_camp[6] - set(e_rec["nodes"])) + flips + len(asc_rm) > max_a6_respec:
                    continue
                delta_sum = 0.0
                for a in range(first_a, 7):
                    sc_a = _replay(
                        (a, pack["campaign_stage_meta"][str(a)], sorted(trial_camp[a], key=int), maps2[a], lesson)
                    )
                    if sc_a is None:
                        ok_all = False
                        break
                    delta_sum += float(sc_a) - float(base_scores[a])  # type: ignore[arg-type]
                if not ok_all:
                    continue
                # Accept any strictly-shorter bridge (as long as campaign score doesn't collapse) or strictly-improving same-size bridge
                if total_pts_saved == 0 and delta_sum < -1e-6:
                    continue
                rank = (total_pts_saved, round(delta_sum, 6), bc.attr_saved)
                if best_pick is None or rank > best_pick[0]:
                    best_pick = (rank, trial_camp)
        if best_pick is None:
            break
        _, chosen_camp = best_pick
        pack["campaign_nodes"] = {str(a): sorted(chosen_camp[a], key=int) for a in range(1, 7)}
        applied_total += 1
    return applied_total


def _compress_coupled_early_mid_campaign(pack: dict) -> int:
    """Simultaneously compress shared Attribute bridges across Campaign Acts 1-6, Early, and Mid.

    Applying a shared bridge swap (e.g., ``5702+13411 -> 40068`` or ``17248+55342 -> 42857 / 20024+44223``)
    across Acts 1-6, Early, and Mid in one atomic step keeps ``Act 6 -> Early <= 10`` and
    ``Early -> Mid <= 10`` intact instead of hitting the 10-point respec cap when moving one stage at a time.
    """

    def _pick_refills(cur_bb: set[str], target_len: int, prefer_set: set[str], forb: set[str]) -> set[str] | None:
        res = set(cur_bb)
        while len(res) < target_len:
            Vf = res | {graph.START_ID}
            fr = sorted(
                {
                    nb
                    for u in Vf
                    for nb in graph.ADJ.get(u, ())
                    if nb not in Vf
                    and nb not in forb
                    and nb not in graph.ATTR_NODES
                    and nb not in graph.JEWEL_NODES
                    and (graph.RAW_NODES.get(nb) or {}).get("stats")
                    and not (graph.RAW_NODES.get(nb) or {}).get("ascendancyName")
                },
                key=lambda nid: (0 if nid in prefer_set else 1, -optimizer._invoker_node_heuristic(nid), int(nid)),
            )
            if not fr:
                return None
            res.add(fr[0])
        return res

    def _find_zero_attr_bridge_plus1(
        cur_bb: set[str], drop_s: set[str], forb: set[str], prefer_set: set[str]
    ) -> list[str] | None:
        """Find a shortest zero-Attribute reconnecting path of length <= len(drop_s) + 1."""
        max_len = len(drop_s) + 1
        rem = (cur_bb - drop_s) | {graph.START_ID}
        # BFS connected component containing START_ID
        comp0: set[str] = {graph.START_ID}
        q = deque([graph.START_ID])
        while q:
            u = q.popleft()
            for nb in graph.ADJ.get(u, ()):
                if nb in rem and nb not in comp0:
                    comp0.add(nb)
                    q.append(nb)
        comp1 = rem - comp0
        if not comp1:
            return []
        # Verify comp1 is a single connected component
        seed1 = next(iter(comp1))
        seen1 = {seed1}
        q1 = deque([seed1])
        while q1:
            u = q1.popleft()
            for nb in graph.ADJ.get(u, ()):
                if nb in comp1 and nb not in seen1:
                    seen1.add(nb)
                    q1.append(nb)
        if seen1 != comp1:
            return None
        # Shortest zero-Attribute path from comp0 to comp1 outside rem
        blocked = rem | forb | drop_s | graph.ATTR_NODES | graph.JEWEL_NODES
        paths: list[list[str]] = []
        queue: deque[list[str]] = deque()
        for u in sorted(comp0, key=int):
            for nb in graph.ADJ.get(u, ()):
                if nb in comp1:
                    return []
                if (
                    nb not in blocked
                    and (graph.RAW_NODES.get(nb) or {}).get("stats")
                    and not (graph.RAW_NODES.get(nb) or {}).get("ascendancyName")
                ):
                    queue.append([nb])
        visited_depth: dict[str, int] = {}
        while queue:
            path = queue.popleft()
            last = path[-1]
            if len(path) > max_len:
                continue
            hit = any(nb in comp1 for nb in graph.ADJ.get(last, ()))
            if hit:
                paths.append(path)
                continue
            if len(path) == max_len:
                continue
            for nb in graph.ADJ.get(last, ()):
                if nb in path or nb in blocked:
                    continue
                nd = graph.RAW_NODES.get(nb) or {}
                if not nd.get("stats") or nd.get("ascendancyName") or nd.get("isKeystone") or nd.get("isMastery"):
                    continue
                if visited_depth.get(nb, 99) < len(path) + 1:
                    continue
                visited_depth[nb] = len(path) + 1
                queue.append([*path, nb])
        if not paths:
            return None
        paths.sort(
            key=lambda p: (
                len(p),
                -sum(1 for x in p if x in prefer_set),
                -sum(optimizer._invoker_node_heuristic(x) for x in p),
                [int(x) for x in p],
            )
        )
        return paths[0]

    def _peel_one_leaf(cur_bb: set[str], protected: set[str], prefer_drop_not_in: set[str]) -> set[str] | None:
        Vf = cur_bb | {graph.START_ID}
        leaves = [
            n
            for n in cur_bb
            if n not in protected
            and n not in graph.JEWEL_NODES
            and n != graph.START_ID
            and not (graph.RAW_NODES.get(n) or {}).get("isKeystone")
            and not (graph.RAW_NODES.get(n) or {}).get("ascendancyName")
            and sum(1 for nb in graph.ADJ.get(n, ()) if nb in Vf) <= 1
        ]
        if not leaves:
            return None
        pick = min(
            leaves,
            key=lambda n: (0 if n not in prefer_drop_not_in else 1, optimizer._invoker_node_heuristic(n), int(n)),
        )
        return cur_bb - {pick}

    applied = 0
    lesson = pack["early"]["karui_lesson"]
    for _ in range(8):
        e_rec = pack["early"]
        m_rec = pack["mid"]
        e_bb = set(e_rec["jewel_base_nodes"])
        m_bb = set(m_rec["jewel_base_nodes"])
        e_disc = set(e_rec.get("disconnected_nodes") or ())
        m_disc = set(m_rec.get("disconnected_nodes") or ())
        camp = {a: set(pack["campaign_nodes"][str(a)]) for a in range(1, 7)}
        maps0 = builder.plan_10stage_travel_maps_for_results(pack)
        ev_e0 = optimizer._eval_endgame_record_on_tmap(e_rec, "early", maps0[7], skip_diagnostics=True)
        ev_m0 = optimizer._eval_endgame_record_on_tmap(m_rec, "mid", maps0[8], skip_diagnostics=True)
        sc_e0, sc_m0 = float(ev_e0["score"]), float(ev_m0["score"])

        # Collect candidate bridges per stage so each stage can apply its OWN optimal reconnecting bridge
        # for the same underlying Attribute cut (e.g., `17248+55342` -> `20024+44223` on Act 1-6, `42857` on Mid).
        e_bcs = trees.find_attribute_bridge_replacements(
            e_bb, graph.START_ID, graph.ADJ, graph.ATTR_NODES, max_k=4, protected=graph.JEWEL_NODES
        )
        m_bcs = trees.find_attribute_bridge_replacements(
            m_bb, graph.START_ID, graph.ADJ, graph.ATTR_NODES, max_k=4, protected=graph.JEWEL_NODES
        )
        c6_bcs = trees.find_attribute_bridge_replacements(
            camp[6], graph.START_ID, graph.ADJ, graph.ATTR_NODES, max_k=4, protected=graph.JEWEL_NODES
        )
        e_by_drop = {frozenset(b.drop_nodes): b for b in e_bcs}
        m_by_drop = {frozenset(b.drop_nodes): b for b in m_bcs}
        c6_by_drop = {frozenset(b.drop_nodes): b for b in c6_bcs}
        all_drops = sorted(
            set(e_by_drop) | set(m_by_drop) | set(c6_by_drop),
            key=lambda s: (-len(s), sorted(s, key=int)),
        )

        best_move: tuple[tuple[int, float, int], dict] | None = None
        for drop_fs in all_drops:
            drop_s = set(drop_fs)
            bc_e = e_by_drop.get(drop_fs)
            bc_m = m_by_drop.get(drop_fs)
            bc_c6 = c6_by_drop.get(drop_fs)
            if bc_e is None and bc_m is None and bc_c6 is None:
                continue

            # Candidate Mid first (so Early can align its +1 bridge/peel with Mid if needed)
            nm = (
                ((m_bb - drop_s) | set(bc_m.add_nodes))
                if (bc_m is not None and not (set(bc_m.add_nodes) & m_disc))
                else set(m_bb)
            )
            # Candidate Early: use exact bridge if available; else if Early also contains `drop_s`
            # (e.g. `17248+55342`), try a zero-Attribute +1 bridge + peel 1 leaf so Early aligns with Act 6 & Mid!
            early_variants: list[set[str]] = []
            if bc_e is not None and not (set(bc_e.add_nodes) & e_disc):
                early_variants.append((e_bb - drop_s) | set(bc_e.add_nodes))
            else:
                if drop_s <= e_bb:
                    p_plus1 = _find_zero_attr_bridge_plus1(e_bb, drop_s, e_disc, nm)
                    if p_plus1 is not None:
                        ne_raw = (e_bb - drop_s) | set(p_plus1)
                        while len(ne_raw) > len(e_bb):
                            peeled = _peel_one_leaf(ne_raw, set(p_plus1), nm)
                            if peeled is None:
                                ne_raw = set()
                                break
                            ne_raw = peeled
                        if ne_raw and len(ne_raw) <= len(e_bb):
                            early_variants.append(ne_raw)
                early_variants.append(set(e_bb))

            for ne in early_variants:
                # Refill Early & Mid to their exact budgets, preferring shared legal frontier stat nodes!
                ne_f = _pick_refills(ne, len(e_bb), nm, e_disc | drop_s) if len(ne) < len(e_bb) else ne
                if ne_f is None or len(ne_f) != len(e_bb):
                    continue
                nm_f = _pick_refills(nm, len(m_bb), ne_f, m_disc | drop_s) if len(nm) < len(m_bb) else nm
                if nm_f is None or len(nm_f) != len(m_bb):
                    continue
                if not (
                    progression.verify_connected(ne_f, graph.START_ID, graph.ADJ)
                    and progression.verify_connected(nm_f, graph.START_ID, graph.ADJ)
                    and not optimizer.has_attribute_node_bloat(ne_f)
                    and not optimizer.has_attribute_node_bloat(nm_f)
                    and graph.MONK_GRAPH.satisfies_unlock_constraints(ne_f | e_disc)
                    and graph.MONK_GRAPH.satisfies_unlock_constraints(nm_f | m_disc)
                ):
                    continue

                # Apply campaign bridge swap across Acts first_a..6 whenever cleanly nested!
                trial_camp = {a: set(camp[a]) for a in range(1, 7)}
                first_a = next((a for a in range(1, 7) if drop_s <= camp[a]), None)
                camp_changed = False
                if first_a is not None and not (first_a > 1 and (camp[first_a - 1] & drop_s)):
                    # Try ALL bridges for `drop_s` on `first_a` (preferring those with fewest collisions on Acts first_a+1..6
                    # and highest overlap with `ne_f` / `nm_f`, e.g. `20024+44223` instead of `7576+33866`!)
                    fa_bcs = trees.find_attribute_bridge_replacements(
                        camp[first_a], graph.START_ID, graph.ADJ, graph.ATTR_NODES, max_k=4, protected=graph.JEWEL_NODES
                    )
                    fa_matches = [b for b in fa_bcs if frozenset(b.drop_nodes) == drop_fs]
                    if bc_c6 is not None and bc_c6 not in fa_matches:
                        fa_matches.append(bc_c6)
                    fa_matches.sort(
                        key=lambda b: (
                            sum(len(set(b.add_nodes) & camp[k]) for k in range(first_a + 1, 7)),
                            -sum(1 for x in b.add_nodes if x in ne_f or x in nm_f),
                            -b.points_saved,
                            -b.attr_saved,
                        )
                    )
                    for bc_fa in fa_matches:
                        add_c = set(bc_fa.add_nodes)
                        tc_try = {a: set(camp[a]) for a in range(1, 7)}
                        for a in range(first_a, 7):
                            tc_try[a] = (tc_try[a] - drop_s) | add_c
                        ok_c = True
                        for a in range(first_a, 7):
                            while len(tc_try[a]) < len(camp[a]):
                                Vf = tc_try[a] | {graph.START_ID}
                                fr_c = sorted(
                                    {
                                        nb
                                        for u in Vf
                                        for nb in graph.ADJ.get(u, ())
                                        if nb not in Vf
                                        and nb not in graph.ATTR_NODES
                                        and nb not in graph.JEWEL_NODES
                                        and nb not in drop_s
                                        and (graph.RAW_NODES.get(nb) or {}).get("stats")
                                        and not (graph.RAW_NODES.get(nb) or {}).get("ascendancyName")
                                    },
                                    key=lambda x: (
                                        0 if x in ne_f else 1,
                                        -optimizer._invoker_node_heuristic(x),
                                        int(x),
                                    ),
                                )
                                pick_c = next((x for x in fr_c if not any(x in tc_try[k] for k in range(a, 7))), None)
                                if pick_c is None:
                                    ok_c = False
                                    break
                                for k in range(a, 7):
                                    if len(tc_try[k]) < len(camp[k]):
                                        tc_try[k].add(pick_c)
                            if not ok_c:
                                break
                        if ok_c and all(
                            len(tc_try[a]) == len(camp[a])
                            and (a == 1 or tc_try[a - 1] <= tc_try[a])
                            and progression.verify_connected(tc_try[a], graph.START_ID, graph.ADJ)
                            and not optimizer.has_attribute_node_bloat(tc_try[a])
                            and graph.MONK_GRAPH.satisfies_unlock_constraints(tc_try[a])
                            for a in range(1, 7)
                        ):
                            trial_camp = tc_try
                            camp_changed = True
                            break

                if ne_f == e_bb and nm_f == m_bb and not camp_changed:
                    continue

                e_tr = dict(e_rec, jewel_base_nodes=sorted(ne_f, key=int), nodes=sorted(ne_f | e_disc, key=int))
                m_tr = dict(m_rec, jewel_base_nodes=sorted(nm_f, key=int), nodes=sorted(nm_f | m_disc, key=int))
                pack2 = dict(
                    pack,
                    early=e_tr,
                    mid=m_tr,
                    campaign_nodes={str(a): sorted(trial_camp[a], key=int) for a in range(1, 7)},
                )
                try:
                    maps2 = builder.plan_10stage_travel_maps_for_results(pack2)
                except (AssertionError, ValueError, RuntimeError):
                    continue
                # Strictly enforce BOTH Act 6 -> Early <= 10 AND Early -> Mid <= 10!
                a6_flips = sum(
                    maps2[6][i] != maps2[7][i] for i in trial_camp[6] & set(e_tr["nodes"]) & graph.ATTR_NODES
                )
                a6_asc = len(set(pack2["campaign_stage_meta"]["6"]["asc_nodes"]) - set(e_tr["asc_nodes"]))
                if len(trial_camp[6] - set(e_tr["nodes"])) + a6_flips + a6_asc > 10:
                    continue
                if (
                    optimizer._calc_early_to_mid_respec(
                        e_tr["jewel_base_nodes"],
                        e_tr["disconnected_nodes"],
                        e_tr["asc_nodes"],
                        m_tr["jewel_base_nodes"],
                        m_tr["disconnected_nodes"],
                        m_tr["asc_nodes"],
                        maps2[7],
                        maps2[8],
                    )["total"]
                    > 10
                ):
                    continue
                ev_e2 = optimizer._eval_endgame_record_on_tmap(e_tr, "early", maps2[7], skip_diagnostics=False)
                ev_m2 = optimizer._eval_endgame_record_on_tmap(m_tr, "mid", maps2[8], skip_diagnostics=False)
                if not (
                    optimizer.passes_endgame_acceptance(ev_e2, "early")
                    and optimizer.passes_endgame_acceptance(ev_m2, "mid")
                    and builder.audit_stage_budget_from_record("early", e_tr, travel_map=maps2[7], res_stage=ev_e2)[
                        "passes_whole_build_budget_gate"
                    ]
                    and builder.audit_stage_budget_from_record("mid", m_tr, travel_map=maps2[8], res_stage=ev_m2)[
                        "passes_whole_build_budget_gate"
                    ]
                ):
                    continue
                if any(
                    _replay(
                        (a, pack2["campaign_stage_meta"][str(a)], pack2["campaign_nodes"][str(a)], maps2[a], lesson)
                    )
                    is None
                    for a in range(1, 7)
                ):
                    continue
                pts_saved_max = max(
                    bc_e.points_saved if bc_e else 0,
                    bc_m.points_saved if bc_m else 0,
                    bc_c6.points_saved if bc_c6 else 0,
                )
                attr_saved_max = max(
                    bc_e.attr_saved if bc_e else 0,
                    bc_m.attr_saved if bc_m else 0,
                    bc_c6.attr_saved if bc_c6 else 0,
                )
                delta_em = (float(ev_e2["score"]) - sc_e0) + (float(ev_m2["score"]) - sc_m0)
                if pts_saved_max == 0 and delta_em < -1e-6:
                    continue
                if pts_saved_max > 0 and delta_em < -2.0:
                    continue
                rank = (pts_saved_max, round(delta_em, 6), attr_saved_max)
                if best_move is None or rank > best_move[0]:
                    best_move = (rank, pack2)
        if best_move is None:
            break
        _, chosen_pack = best_move
        pack["early"] = chosen_pack["early"]
        pack["mid"] = chosen_pack["mid"]
        pack["campaign_nodes"] = chosen_pack["campaign_nodes"]
        maps_f = builder.plan_10stage_travel_maps_for_results(pack)
        for idx_s, t_s in ((7, "early"), (8, "mid")):
            ev_f = optimizer._eval_endgame_record_on_tmap(pack[t_s], t_s, maps_f[idx_s])
            optimizer._sync_endgame_record_metrics(pack[t_s], ev_f, t_s, travel_map=maps_f[idx_s])
        applied += 1
    return applied


def _polish_invoker_clusters_and_stubs(pack: dict) -> dict[str, int]:
    """Convert stray 1..3-point small leaves into strictly better Notable clusters across Acts 1-6 & Endgame."""
    report: dict[str, int] = {}
    lesson = pack["early"]["karui_lesson"]

    # 1) Endgame (Early, Mid, Late, Chase)
    for idx, tier in enumerate(TIERS, start=7):
        rec = pack[tier]
        base_nodes = list(rec.get("jewel_base_nodes") or rec.get("nodes") or ())
        disc = {str(x) for x in (rec.get("disconnected_nodes") or ())}
        budget = len(set(base_nodes) | disc)
        prot = {n for n in base_nodes if n in graph.JEWEL_NODES}

        def _eval_end(
            cset: set[str],
            _tier: str = tier,
            _idx: int = idx,
            _rec: dict = rec,
            _disc: set[str] = disc,
        ) -> tuple[bool, float]:
            bb = sorted(cset - _disc, key=int)
            full_n = sorted(set(bb) | _disc, key=int)
            if (
                optimizer.has_attribute_node_bloat(bb)
                or not progression.verify_connected(set(bb), graph.START_ID, graph.ADJ)
                or not graph.MONK_GRAPH.satisfies_unlock_constraints(full_n)
            ):
                return False, -1e9
            trial = dict(_rec, nodes=full_n, jewel_base_nodes=bb)
            pack2 = dict(pack)
            pack2[_tier] = trial
            try:
                planned = builder.plan_10stage_travel_maps_for_results(pack2)
                tm2 = planned[_idx]
            except (AssertionError, ValueError, RuntimeError):
                return False, -1e9
            if _idx in (7, 8):
                e_rec = pack2["early"]
                m_rec = pack2["mid"]
                if (
                    optimizer._calc_early_to_mid_respec(
                        e_rec["jewel_base_nodes"],
                        e_rec["disconnected_nodes"],
                        e_rec["asc_nodes"],
                        m_rec["jewel_base_nodes"],
                        m_rec["disconnected_nodes"],
                        m_rec["asc_nodes"],
                        planned[7],
                        planned[8],
                    )["total"]
                    > 10
                ):
                    return False, -1e9
                if _idx == 7:
                    a6 = set(pack2["campaign_nodes"]["6"])
                    flips = sum(planned[6][i] != planned[7][i] for i in a6 & set(e_rec["nodes"]) & graph.ATTR_NODES)
                    asc_rm = set(pack2["campaign_stage_meta"]["6"]["asc_nodes"]) - set(e_rec["asc_nodes"])
                    if len(a6 - set(e_rec["nodes"])) + flips + len(asc_rm) > 10:
                        return False, -1e9
            ev2 = optimizer._eval_endgame_record_on_tmap(trial, _tier, tm2, skip_diagnostics=False)
            if not optimizer.passes_endgame_acceptance(ev2, _tier):
                return False, -1e9
            if _tier != "chase":
                aud2 = builder.audit_stage_budget_from_record(_tier, trial, travel_map=tm2, res_stage=ev2)
                if not aud2["passes_whole_build_budget_gate"]:
                    return False, -1e9
            return True, float(ev2["score"])

        new_all, moves = trees.optimize_tree_clusters_and_stubs(
            sorted(set(base_nodes) | disc, key=int),
            budget,
            graph.START_ID,
            graph.ADJ,
            graph.RAW_NODES,
            graph.ATTR_NODES,
            graph.JEWEL_NODES,
            _eval_end,
            node_heuristic_fn=optimizer._invoker_node_heuristic,
            protected=prot,
            disconnected_allowed=disc,
            max_k=3,
            max_rounds=8,
        )
        report[tier] = len(moves)
        if moves:
            new_bb = sorted(set(new_all) - disc, key=int)
            rec["jewel_base_nodes"] = new_bb
            rec["nodes"] = sorted(set(new_bb) | disc, key=int)
            maps_f = builder.plan_10stage_travel_maps_for_results(pack)
            ev_f = optimizer._eval_endgame_record_on_tmap(rec, tier, maps_f[idx])
            optimizer._sync_endgame_record_metrics(rec, ev_f, tier, travel_map=maps_f[idx])

    # 2) Campaign Acts 1-6 (strictly nested 0-respec cluster swaps propagating act_a..6!)
    camp_moves = 0
    for act_a in range(1, 7):
        camp = {a: set(pack["campaign_nodes"][str(a)]) for a in range(1, 7)}
        prot_a = (camp[act_a - 1] if act_a > 1 else set()) | graph.JEWEL_NODES
        # Protect nodes that are required as bridges in later acts by validating connectivity across act_a..6!
        maps0 = builder.plan_10stage_travel_maps_for_results(pack)
        base_sum = sum(
            float(_replay((a, pack["campaign_stage_meta"][str(a)], sorted(camp[a], key=int), maps0[a], lesson)) or 0.0)
            for a in range(act_a, 7)
        )
        _ = base_sum

        def _build_nested_camp_after(
            cur_c: dict[int, set[str]], act_i: int, drop_a: set[str], add_a: set[str]
        ) -> dict[int, set[str]] | None:
            tc = trees.propagate_nested_stage_swap(
                cur_c,
                act_i,
                drop_a,
                add_a,
                root=graph.START_ID,
                adj=graph.ADJ,
                is_bloat_fn=lambda nodes: (
                    optimizer.has_attribute_node_bloat(nodes)
                    or not graph.MONK_GRAPH.satisfies_unlock_constraints(nodes)
                ),
            )
            if tc is not None and any(
                not graph.MONK_GRAPH.satisfies_unlock_constraints(tc[a]) for a in range(act_i, 7)
            ):
                return None
            return tc

        def _eval_camp_act(cset: set[str], _act_a: int = act_a) -> tuple[bool, float]:
            cur_c = {a: set(pack["campaign_nodes"][str(a)]) for a in range(1, 7)}
            drop_a = cur_c[_act_a] - cset
            add_a = cset - cur_c[_act_a]
            if not drop_a and not add_a:
                maps_b = builder.plan_10stage_travel_maps_for_results(pack)
                tot_b = 0.0
                for a in range(_act_a, 7):
                    sc_b = _replay(
                        (a, pack["campaign_stage_meta"][str(a)], sorted(cur_c[a], key=int), maps_b[a], lesson)
                    )
                    if sc_b is None:
                        return False, -1e9
                    tot_b += float(sc_b)
                return True, tot_b
            tc = _build_nested_camp_after(cur_c, _act_a, drop_a, add_a)
            if tc is None:
                return False, -1e9
            pack2 = dict(pack, campaign_nodes={str(a): sorted(tc[a], key=int) for a in range(1, 7)})
            try:
                maps2 = builder.plan_10stage_travel_maps_for_results(pack2)
            except (AssertionError, ValueError, RuntimeError):
                return False, -1e9
            e_rec = pack2["early"]
            flips = sum(maps2[6][i] != maps2[7][i] for i in tc[6] & set(e_rec["nodes"]) & graph.ATTR_NODES)
            asc_rm = set(pack2["campaign_stage_meta"]["6"]["asc_nodes"]) - set(e_rec["asc_nodes"])
            if len(tc[6] - set(e_rec["nodes"])) + flips + len(asc_rm) > 10:
                return False, -1e9
            tot = 0.0
            for a in range(_act_a, 7):
                sc_a = _replay((a, pack2["campaign_stage_meta"][str(a)], sorted(tc[a], key=int), maps2[a], lesson))
                if sc_a is None:
                    return False, -1e9
                tot += float(sc_a)
            return True, tot

        cur_a = set(pack["campaign_nodes"][str(act_a)])
        _new_a, moves_a = trees.optimize_tree_clusters_and_stubs(
            sorted(cur_a, key=int),
            len(cur_a),
            graph.START_ID,
            graph.ADJ,
            graph.RAW_NODES,
            graph.ATTR_NODES,
            graph.JEWEL_NODES,
            _eval_camp_act,
            node_heuristic_fn=optimizer._invoker_node_heuristic,
            protected=prot_a,
            max_k=3,
            max_rounds=6,
        )
        if moves_a:
            cur_c_fin = {a: set(pack["campaign_nodes"][str(a)]) for a in range(1, 7)}
            for drop_k, add_k in moves_a:
                tc_step = _build_nested_camp_after(cur_c_fin, act_a, set(drop_k), set(add_k))
                if tc_step is not None:
                    cur_c_fin = tc_step
            pack["campaign_nodes"] = {str(a): sorted(cur_c_fin[a], key=int) for a in range(1, 7)}
            camp_moves += len(moves_a)
        report[f"act_{act_a}"] = len(moves_a)
    report["campaign_total"] = camp_moves
    return report


def refine_trees(pack: dict, *, workers: int = 4, limit: int | None = None, search_profile: str = "fast") -> None:
    """Work backwards from Act 6, then forwards from Early. Replay winners in budget finalization."""
    sp_name, sp = resolve_search_profile(search_profile)
    eff_limit = sp["refine_trees_limit"] if limit is None else int(limit)
    reroute_limit = min(sp["reroute_limit"], eff_limit) if sp_name == "fast" else eff_limit
    with _pool_ctx(workers):
        search_campaign_links(pack, workers=workers)
        for tier in TIERS:
            _run_tier_freeze_branch_recover(pack, tier, workers=workers, limit=eff_limit, search_profile=sp_name)
        for stage in (*range(6, 0, -1), 7, 8, 9, 10):
            nodes, evidence = search_stage(pack, stage, workers=workers, limit=eff_limit, reroute=False)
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
            nodes, evidence = search_stage(pack, stage, workers=workers, limit=reroute_limit)
            rec = pack[key]
            rec["jewel_base_nodes"] = nodes
            rec["nodes"] = sorted(set(nodes) | set(rec["disconnected_nodes"]), key=int)
            pack["search_evidence"][key]["reroute_search"] = evidence
        # 1) Coupled compression across Acts 1-6 + Early + Mid (keeps Act6->Early <= 10 & Early->Mid <= 10!)
        pack["search_evidence"]["coupled_bridge_compression_pre"] = _compress_coupled_early_mid_campaign(pack)
        # 2) Independent single-stage compression with respec caps strictly enforced (compresses Late/Chase + any remaining!)
        pack["search_evidence"]["mid_bridge_compression"] = _compress_invoker_endgame_bridges(
            pack, workers=workers, enforce_respec_cap=True
        )
        pack["search_evidence"]["campaign_bridge_compression_pre"] = _compress_invoker_campaign_bridges(pack)
        pack["search_evidence"]["cluster_stub_polish_pre"] = _polish_invoker_clusters_and_stubs(pack)
        campaign, joint = search_campaign_paths(pack, workers=workers)
        pack["campaign_nodes"] = campaign
        for number, stats in joint.items():
            pack["search_evidence"][f"act_{number}"]["joint_routes"] = stats
        search_mana_links(pack, workers=workers)
        refine_anoints(pack, workers=workers)
        polish_progression(pack, workers=workers, search_profile=sp_name)
        refine_jewels(pack, workers=workers)
        refine_ascendancies(pack, workers=workers, search_profile=sp_name)
        refine_boss_links(pack, workers=workers)
        refine_ice_reliability(pack, workers=workers, search_profile=sp_name)
        pack["search_evidence"]["campaign_timing"] = retime_campaign(pack, workers=workers)
        refine_campaign_jewels(pack)
        refine_campaign_progression(pack, workers=workers, search_profile=sp_name)
        pack["search_evidence"]["coupled_bridge_compression_post"] = _compress_coupled_early_mid_campaign(pack)
        pack["search_evidence"]["post_bridge_compression"] = _compress_invoker_endgame_bridges(
            pack, workers=workers, enforce_respec_cap=True
        )
        pack["search_evidence"]["campaign_bridge_compression_post"] = _compress_invoker_campaign_bridges(pack)
        pack["search_evidence"]["cluster_stub_polish_post"] = _polish_invoker_clusters_and_stubs(pack)


def _campaign_ascendancies(points: int, *, root: str = "9994"):
    """Keep distinct connector choices since they can have different refund costs (all 3 Monk ascendancies!)."""
    if not points:
        yield frozenset()
        return
    asc_id = graph.RAW_NODES[root]["ascendancyId"]
    domain = {i for i, node in graph.RAW_NODES.items() if node.get("ascendancyId") == asc_id}
    if root == "9994" and optimizer.REQUIRE_EE_NO_UNBOUND:
        domain.discard("64031")
    adj = {i: set(graph.RAW_NODES[i].get("in", ())) | set(graph.RAW_NODES[i].get("out", ())) for i in domain}
    # Only the size of the seed is relevant for unbounded connected enumeration.
    seed = sorted(domain - {root}, key=int)[:points]
    req_notables = points // 2
    for nodes in trees.connected_allocations(root, adj, seed, domain):
        if points % 2 == 0 and sum(bool(graph.RAW_NODES[n].get("isNotable")) for n in nodes) != req_notables:
            continue
        yield nodes | {root}


def refine_campaign_ascendancies(pack: dict, *, workers: int = 4) -> dict:
    """Revisit the entire ascendancy chain on settled gear, links and normal passives."""
    maps = builder.plan_10stage_travel_maps_for_results(pack)
    rows = pack["campaign_stage_meta"]
    early = pack["early"]
    campaign = pack["campaign_nodes"]
    early_asc_set = {str(n) for n in early.get("asc_nodes", ())}
    camp_root = (
        "74"
        if ("74" in early_asc_set or bool(early_asc_set & {"34817", "50098", "59759"}))
        else ("11495" if ("11495" in early_asc_set or bool(early_asc_set & {"39552", "41751", "19370"})) else "9994")
    )
    refunds = len(set(campaign["6"]) - set(early["nodes"]))
    refunds += sum(maps[6][i] != maps[7][i] for i in maps[6].keys() & maps[7].keys())
    layers, scores, stats = [], [], []
    with _pool_ctx(workers) as executor:
        for stage in range(1, 7):
            key = str(stage)
            row = rows[key]
            current = frozenset(row["asc_nodes"])
            points = sim.CAMPAIGN_STAGE_CONFIG[stage]["asc_points"]
            options = [
                nodes
                for nodes in dict.fromkeys(chain((current,), _campaign_ascendancies(points, root=camp_root)))
                if (not layers or any(prev <= nodes for prev in layers[-1]))
                and (stage != 6 or refunds + len(nodes - set(early["asc_nodes"])) <= 10)
            ]
            jobs = [
                (stage, dict(row, asc_nodes=sorted(asc, key=int)), campaign[key], maps[stage], early["karui_lesson"])
                for asc in options
            ]
            values = executor.map(_replay, jobs, chunksize=2) if executor else map(_replay, jobs)
            passed = {a: s for a, s in zip(options, values, strict=True) if s is not None}
            if current not in passed:
                raise ValueError(f"Act {stage} failed ascendancy baseline replay")
            layers.append(list(passed))
            scores.append(list(passed.values()))
            stats.append({"tested": len(options), "qualified": len(passed)})
    path = trees.best_progression(scores, lambda k, a, b: layers[k - 1][a] <= layers[k][b])
    evidence = {"stages": stats, "feasible_paths": path.feasible_paths, "accepted": False}
    if not any(path.indices):
        return evidence
    trial = {
        str(i): dict(rows[str(i)], asc_nodes=sorted(layers[i - 1][idx], key=int))
        for i, idx in enumerate(path.indices, 1)
    }
    _, before = search_progression(pack, workers=workers, active_stages=(), travel_maps=maps)
    try:
        _, after = search_progression(dict(pack, campaign_stage_meta=trial), workers=workers, active_stages=())
    except (AssertionError, ValueError) as exc:
        evidence["rejected"] = str(exc)
        return evidence
    evidence.update(before=before["score"], after=after["score"])
    if after["score"] > before["score"]:
        rows.update(trial)
        evidence["accepted"] = True
    return evidence


def _campaign_exit_routes(current, retiring, prior, row):
    """Replace a branch refunded at Early, optionally paying with two more leaves."""
    root = graph.START_ID
    base = current - retiring
    if not progression.verify_connected(base, root, graph.ADJ):
        return
    names = {row.get("amulet_anoint")}
    for jewel in row.get("jewel_loadout", ()):
        names.update(jewel.get("notables", ()))
    allowed = {
        i
        for i, node in graph.EFF_NODES.items()
        if i in graph.VALID
        and (node.get("stats") or i in graph.ATTR_NODES)
        and node.get("name") not in names
        and not node.get("isMastery")
        and not node.get("ascendancyName")
        and i not in graph.JEWEL_NODES
    }
    allowed.update(base | {root})
    allowed.difference_update(retiring)
    adj = {i: allowed.intersection(graph.ADJ.get(i, ())) for i in allowed}
    targets = {i for i in allowed if graph.EFF_NODES[i].get("isNotable")}
    budget = len(current) - len(base)
    routes = trees.branch_paths(base | {root}, adj, targets, max_hops=budget + 2)
    removable = base - prior - graph.ATTR_NODES - graph.JEWEL_NODES
    for route in routes.values():
        if len(route) < budget:
            continue
        joined = base | route
        cuts = {frozenset()}
        for _ in range(len(route) - budget):
            cuts = {cut | {i} for cut in cuts for i in removable - cut if len(adj[i] & (joined - cut | {root})) == 1}
        for cut in sorted(cuts, key=sorted):
            yield frozenset(joined - cut)


def refine_exit_branches(pack: dict, *, workers: int = 4, extend: bool = False) -> dict:
    """Compete temporary campaign branches, including partial Act 3 paths into Act 4."""
    base = {int(k): frozenset(v) for k, v in pack["campaign_nodes"].items()}
    early = pack["early"]
    retiring = base[6] - set(early["nodes"]) - base[2] - graph.JEWEL_NODES
    if extend:
        # Attach one- and two-point routes paid for by leaf cuts, without
        # first stripping the temporary branch that earned its place.
        retiring = frozenset()
    elif not retiring:
        return {"retiring": []}
    rows = pack["campaign_stage_meta"]
    lesson = early["karui_lesson"]
    maps = builder.plan_10stage_travel_maps_for_results(pack)
    layers, scores = {}, {}
    evidence = {"retiring": sorted(retiring, key=int), "stages": {}}
    max_removals = 10 - len(set(rows["6"]["asc_nodes"]) - set(early["asc_nodes"]))

    def proposals(stage):
        yield base[stage]
        if stage == 3 and not extend:
            required = base[2] | (base[3] & graph.JEWEL_NODES)
            for parent in layers[4]:
                yield from trees.connected_allocations(graph.START_ID, graph.ADJ, base[3], parent, required=required)
        else:
            yield from _campaign_exit_routes(base[stage], retiring, base[2], rows[str(stage)])

    with _pool_ctx(workers) as executor:
        for stage in (6, 5, 4, 3):
            candidates = []
            for nodes in dict.fromkeys(proposals(stage)):
                if nodes & graph.JEWEL_NODES != base[stage] & graph.JEWEL_NODES:
                    continue
                if stage == 6:
                    if len(nodes - set(early["nodes"])) > max_removals:
                        continue
                elif not any(nodes <= parent for parent in layers[stage + 1]):
                    continue
                if not optimizer.has_attribute_node_bloat(nodes) and graph.MONK_GRAPH.satisfies_unlock_constraints(
                    nodes
                ):
                    candidates.append(nodes)
            # Attribute choices on new connectors are provisional. The finalist
            # must survive the full travel planner and ten-stage replay below.
            jobs = [
                (
                    stage,
                    rows[str(stage)],
                    sorted(nodes, key=int),
                    {i: maps[6].get(i, "int") for i in nodes & graph.ATTR_NODES},
                    lesson,
                )
                for nodes in candidates
            ]
            values = executor.map(_replay, jobs, chunksize=5) if executor else map(_replay, jobs)
            passed = {nodes: sc for nodes, sc in zip(candidates, values, strict=True) if sc is not None}
            if base[stage] not in passed:
                raise ValueError(f"Act {stage} failed campaign branch baseline replay")
            layers[stage], scores[stage] = list(passed), list(passed.values())
            evidence["stages"][str(stage)] = {"tested": len(jobs), "qualified": len(passed)}
    path = trees.best_progression(
        [scores[i] for i in range(3, 7)],
        lambda layer, a, b: layers[layer + 2][a] <= layers[layer + 3][b],
    )
    evidence.update(feasible_paths=path.feasible_paths, accepted=False)
    if not any(path.indices):
        return evidence
    campaign = dict(pack["campaign_nodes"])
    for stage, index in enumerate(path.indices, 3):
        campaign[str(stage)] = sorted(layers[stage][index], key=int)
    trial = dict(pack, campaign_nodes=campaign)
    _, before = search_progression(pack, workers=workers, active_stages=(), travel_maps=maps)
    try:
        _, after = search_progression(trial, workers=workers, active_stages=())
    except (AssertionError, ValueError) as exc:
        evidence["rejected"] = str(exc)
        return evidence
    evidence.update(before=before["score"], after=after["score"])
    if after["score"] > before["score"]:
        pack["campaign_nodes"] = campaign
        evidence["accepted"] = True
    return evidence


def _retimed_accessory_score(job):
    stage, row, campaign, requirements, gear, lesson = job
    try:
        travel = builder._plan_campaign_travel(campaign, requirements, gear)
    except AssertionError:
        return None
    return _replay((stage, row, campaign[stage], travel, lesson))


def refine_campaign_accessories(pack: dict, *, workers: int = 4, finalists: int = 8) -> list[dict]:
    """Replan travel for alternate branch timings, amulets and physical leech rings.

    A connector can arrive several Acts earlier if an amulet or ring covers
    the missing attribute or mana. Screen by the affected Act, then replay
    the shortlisted progressions including both capped endgame transitions.
    """
    history = []
    lesson = pack["early"]["karui_lesson"]
    rows = pack["campaign_stage_meta"]
    _, baseline = search_progression(pack, workers=workers, active_stages=())
    with _pool_ctx(workers) as executor:
        for stage in range(6, 0, -1):
            campaign = {int(k): v for k, v in pack["campaign_nodes"].items()}
            key = str(stage)
            row = rows[key]
            nodes = campaign[stage]
            sockets = set(nodes) & graph.JEWEL_NODES
            required = set(campaign.get(stage - 1, ())) | sockets
            if stage == 6:
                # The next tree can refund campaign branches. Keep those
                # branches for this pass and retime everything carried into Early.
                early = set(pack["early"]["jewel_base_nodes"])
                required.update(set(nodes) - early)
                domain = required | early
            else:
                domain = campaign[stage + 1]
            options = [
                sorted(route, key=int)
                for route in trees.connected_allocations(graph.START_ID, graph.ADJ, nodes, domain, required=required)
                if route & graph.JEWEL_NODES == sockets
                and not optimizer.has_attribute_node_bloat(route)
                and graph.MONK_GRAPH.satisfies_unlock_constraints(route)
            ]
            jobs = []
            for amulet, profile in product(
                items_base.CAMPAIGN_AMULET_OPTIONS_BY_ACT[stage], _campaign_ring_profiles(stage, row)
            ):
                trial = dict(row, amulet_base=amulet, accessory_profile=profile)
                reqs, gear = builder.compute_campaign_stage_reqs_and_gear({**rows, key: trial})
                for route in options:
                    jobs.append((stage, trial, {**campaign, stage: route}, reqs, gear, lesson))
            values = (
                executor.map(_retimed_accessory_score, jobs, chunksize=12)
                if executor
                else map(_retimed_accessory_score, jobs)
            )
            passed = [(score, job) for score, job in zip(values, jobs, strict=True) if score is not None]
            previous = baseline["score"]
            best = None
            tested = 0
            for score, (_, trial, route, *_) in sorted(passed, key=lambda x: -x[0])[:finalists]:
                if score <= baseline["stages"][stage - 1]["score"]:
                    break
                tested += 1
                candidate = dict(
                    pack,
                    campaign_nodes={**pack["campaign_nodes"], key: route[stage]},
                    campaign_stage_meta={**rows, key: trial},
                )
                try:
                    _, result = search_progression(candidate, active_stages=(), workers=1)
                except (AssertionError, ValueError):
                    continue
                if result["score"] > (best[0]["score"] if best else previous):
                    best = result, trial, route[stage]
            if best:
                baseline, rows[key], pack["campaign_nodes"][key] = best
            history.append(
                {
                    "stage": stage,
                    "routes": len(options),
                    "tested": len(jobs),
                    "qualified": len(passed),
                    "progressions_replayed": tested,
                    "before": previous,
                    "after": baseline["score"],
                }
            )
    return history


def refine_campaign_progression(pack: dict, *, workers: int = 4, search_profile: str = "fast") -> None:
    """Recenter the search when a link or gear change unlocks an earlier branch."""
    sp_name, sp = resolve_search_profile(search_profile)
    evidence = pack["search_evidence"]
    rounds = []
    for _ in range(sp["campaign_prog_rounds"]):
        ascendancies = refine_campaign_ascendancies(pack, workers=workers)
        extensions = refine_exit_branches(pack, workers=workers, extend=True)
        branches = refine_exit_branches(pack, workers=workers)
        accessories = refine_campaign_accessories(pack, workers=workers)
        links = _retune_campaign_links(pack, workers=workers, search_profile=sp_name)
        before = accessories[0]["before"]
        after = links[-1]["score"]
        if links[-1]["changed_acts"]:
            _, replay = search_progression(pack, workers=workers, active_stages=())
            after = replay["score"]
        rounds.append(
            {
                "ascendancies": ascendancies,
                "extensions": extensions,
                "exit_branches": branches,
                "accessories": accessories,
                "settled_score": after,
            }
        )
        if after <= before and not any(step.get("accepted") for step in (ascendancies, extensions, branches)):
            break
    evidence["campaign_route_rounds"] = rounds
    evidence["campaign_after_links"] = links

    # Final single-support Shadow Assault swap polish on finalized Acts 1-6 trees & settled 0-flip travel maps
    # so no legal same-travel single-support swap can beat any settled Act 1-6 winner after tree refinement.
    final_maps = builder.plan_10stage_travel_maps_for_results(pack)
    meta_fin = pack["campaign_stage_meta"]
    nodes_fin = pack["campaign_nodes"]
    lesson_fin = str(pack["early"].get("karui_lesson") or "kaom")
    for act_i in range(1, 7):
        sk = str(act_i)
        sm = meta_fin[sk]
        cur_sups = list(sm.get("sa_supports") or ())
        if not cur_sups:
            continue
        cur_res = optimizer.replay_campaign_clear(act_i, sm, nodes_fin[sk], final_maps[act_i], lesson_fin)
        if cur_res is None:
            continue
        best_sc = float(cur_res["score"])
        best_sm: dict | None = None
        best_res: dict | None = None
        is_sa_clear_fin = str(sm.get("clear_skill_mode") or "blade_of_night") == "shadow_assault"
        legal_pool = [
            s
            for s in sim.CAMPAIGN_LEGAL_SA_SUPPORTS_BY_ACT.get(act_i, ())
            if not (is_sa_clear_fin and s == "Concentrated Area")
        ]
        for idx_s in range(len(cur_sups)):
            for cand_s in legal_pool:
                if cand_s in cur_sups:
                    continue
                trial_sups = list(cur_sups)
                trial_sups[idx_s] = cand_s
                fams = [gem_meta.SUPPORT_GEM_FAMILIES.get(s, s) for s in trial_sups]
                if len(fams) != len(set(fams)):
                    continue
                trial_sm = dict(sm, sa_supports=trial_sups)
                trial_pack = {**pack, "campaign_stage_meta": {**meta_fin, sk: trial_sm}}
                try:
                    if builder.plan_10stage_travel_maps_for_results(trial_pack) != final_maps:
                        continue
                except (AssertionError, ValueError, RuntimeError):
                    continue
                r_tr = optimizer.replay_campaign_clear(act_i, trial_sm, nodes_fin[sk], final_maps[act_i], lesson_fin)
                if (
                    r_tr is not None
                    and float(r_tr["score"]) > best_sc + 1e-6
                    and (not cur_res.get("steady_no_flask_sustain_ok") or r_tr.get("steady_no_flask_sustain_ok"))
                ):
                    best_sc = float(r_tr["score"])
                    best_sm = trial_sm
                    best_res = r_tr
        if best_sm is not None and best_res is not None:
            meta_fin[sk] = {**best_sm, **best_res, "travel_map": dict(final_maps[act_i])}


def _retune_campaign_links(pack: dict, *, workers: int, search_profile: str = "fast") -> list[dict]:
    """A leech suffix can release passive points spent on mana efficiency."""
    _, sp = resolve_search_profile(search_profile)
    history = []
    stages = tuple(range(1, 7))
    for _ in range(sp["retune_campaign_rounds"]):
        search_joint_campaign_links(pack, workers=workers, stages=stages)
        for timing_only in (False, True):
            routes, evidence = search_progression(
                pack,
                workers=workers,
                active_stages=tuple(range(1, 6 if timing_only else 7)),
                max_changes=2 if timing_only else 1,
                campaign_timing_only=timing_only,
                recombinations=sp["retune_recombinations"] if not history else 0,
                start_limit=sp["retune_start_limit"] if not history else 0,
            )
            changed = []
            for stage in range(1, 7):
                key = str(stage)
                if set(pack["campaign_nodes"][key]) != set(routes[stage - 1]):
                    pack["campaign_nodes"][key] = routes[stage - 1]
                    changed.append(stage)
            history.append(dict(evidence, changed_acts=changed))
            if changed:
                stages = tuple(changed)
                break
        else:
            break
    else:
        # The final route change still needs its own links and mana replay.
        search_joint_campaign_links(pack, workers=workers, stages=stages)
    return history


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
        with _pool_ctx(workers) as executor:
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


def _starting_routes(base, fixed, forbidden, names, limit):
    """Shortlist independent replacements across the Monk class overrides."""
    import heapq

    pool = {
        n
        for n, node in graph.EFF_NODES.items()
        if node != graph.RAW_NODES[n]
        and n not in fixed
        and n not in forbidden
        and node.get("name") not in names
        and not any(graph.NODE_STATS[n].get(k) for k in ("str", "dex", "int"))
    }
    # Rank proposals from several directions. Only simulator scores are used
    # by the progression solver. Include the current route in the main layer.
    weights = {}
    for n in pool:
        st = graph.NODE_STATS[n]
        offense = st.get("inc_attack", 0) + st.get("inc_dmg_crit_8s", 0) + st.get("crit_multi", 0)
        offense += 3 * sum(st.get(k, 0) for k in ("skill_speed", "extra_light", "extra_cold"))
        defense = st.get("es_pct", 0) + st.get("es_flat", 0) + st.get("evasion_pct", 0)
        weights[n] = (
            optimizer._invoker_node_heuristic(n),
            offense,
            offense + defense / 2,
            offense + st.get("freeze_buildup_inc", 0) + st.get("mana_regen_pct", 0),
        )
    heaps = [[] for _ in range(4)]
    for i, nodes in enumerate(trees.region_exchanges(graph.START_ID, graph.ADJ, base, pool)):
        scores = [0.0] * 4
        for n in sorted(nodes & pool):
            for j, weight in enumerate(weights[n]):
                scores[j] += weight
        for heap, value in zip(heaps, scores, strict=True):
            if len(heap) < limit:
                heapq.heappush(heap, (value, -i, nodes))
            elif value > heap[0][0]:
                heapq.heapreplace(heap, (value, -i, nodes))
    return list(dict.fromkeys(nodes for heap in heaps for _, _, nodes in sorted(heap, reverse=True)))


def search_progression(
    pack: dict,
    *,
    workers: int = 4,
    max_changes: int | None = 1,
    recombinations: int = 0,
    recombination_seed: int = 415630,
    start_limit: int = 0,
    campaign_timing_only: bool = False,
    active_stages: tuple[int, ...] = tuple(range(1, 11)),
    _cache: dict | None = None,
    travel_maps: dict[int, dict[str, str]] | None = None,
) -> tuple[list[list[str]], dict]:
    """Solve across all ten layers with gear, attribute choices and sockets fixed.

    Exact within the stated exchange radius. Optional additional multi-point combinations are sampled.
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
        if stage not in active_stages:
            layers.append([frozenset(base)])
            evidence.append({"structural": 1, "extra_starting_routes": 0})
            continue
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
        if campaign_timing_only and stage <= 6:
            # Permit a later branch to arrive several Acts early. Adjacent
            # interval searches miss gains that require moving two Acts at once.
            domain.intersection_update(pack["campaign_nodes"]["6"])
        stage_disc = set(row.get("disconnected_nodes", ()))
        layer = []
        for nodes in trees.connected_allocations(
            root, graph.ADJ, base, domain, required=fixed, max_changes=max_changes
        ):
            if not optimizer.has_attribute_node_bloat(nodes) and graph.MONK_GRAPH.satisfies_unlock_constraints(
                nodes | stage_disc
            ):
                layer.append(nodes)
        local = len(layer)
        if start_limit:
            seen = set(layer)
            for nodes in _starting_routes(base, fixed, forbidden, names, start_limit):
                if (
                    nodes not in seen
                    and not optimizer.has_attribute_node_bloat(nodes)
                    and graph.MONK_GRAPH.satisfies_unlock_constraints(nodes | stage_disc)
                ):
                    layer.append(nodes)
        layers.append(layer)
        evidence.append({"structural": len(layer), "extra_starting_routes": len(layer) - local})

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
    slim_rows = [row if stage <= 6 else _slim_rec(row) for stage, row in enumerate(rows, 1)]
    jobs = []
    for stage, (row, layer) in enumerate(zip(slim_rows, layers), 1):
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
        with _pool_ctx(workers) as executor:
            cache.update(zip(pending, executor.map(_replay, pending.values(), chunksize=24)))
    else:
        cache.update(zip(pending, map(_replay, pending.values())))
    results = [cache[key] for key in keys]
    scores = [[] for _ in layers]
    passed = [[] for _ in layers]
    for job, score in zip(jobs, results):
        if score is not None:
            scores[job[0] - 1].append(score)
            passed[job[0] - 1].append(frozenset(job[2]))
    extras = []
    if (
        recombinations
        and max_changes == 1
        and all(
            layer and layer[0] == set(pack["campaign_nodes"][str(i)] if i <= 6 else rows[i - 1]["jewel_base_nodes"])
            for i, layer in enumerate(passed, 1)
        )
    ):

        def valid(stage, nodes):
            disc_s = set(rows[stage - 1].get("disconnected_nodes", ()))
            return (
                progression.verify_connected(nodes, root, graph.ADJ)
                and not optimizer.has_attribute_node_bloat(nodes)
                and graph.MONK_GRAPH.satisfies_unlock_constraints(nodes | disc_s)
            )

        for stage, nodes in trees.recombine_exchanges(
            passed, scores, masks, valid, per_stage=recombinations, seed=recombination_seed
        ):
            row = slim_rows[stage - 1]
            ids = sorted(nodes, key=int)
            if stage >= 7:
                row = dict(row, jewel_base_nodes=ids, nodes=sorted(nodes | set(row["disconnected_nodes"]), key=int))
            extras.append((stage, row, ids, maps[stage], pack["early"]["karui_lesson"]))
        if workers > 1:
            with _pool_ctx(workers) as executor:
                results = list(executor.map(_replay, extras, chunksize=24))
        else:
            results = list(map(_replay, extras))
        for job, score in zip(extras, results, strict=True):
            if score is not None:
                scores[job[0] - 1].append(score)
                passed[job[0] - 1].append(frozenset(job[2]))
    path = trees.best_progression(scores, lambda stage, i, j: fits(stage, passed[stage - 1][i], passed[stage][j]))
    chosen = []
    for i, idx in enumerate(path.indices):
        nodes = passed[i][idx]
        chosen.append(sorted(nodes, key=int))
        best_sampled = max(scores[i])
        evidence[i].update(
            replayed=len(layers[i]) + sum(job[0] == i + 1 for job in extras),
            passed=len(passed[i]),
            score=round(scores[i][idx], 5),
            best_sampled=best_sampled,
            fraction_of_best_sampled_score=scores[i][idx] / best_sampled if best_sampled > 0 else None,
        )
    return chosen, {
        "max_replacements": max_changes,
        "campaign_timing_only": campaign_timing_only,
        "active_stages": list(active_stages),
        "class_start_limit_per_ranking": start_limit,
        "new_simulations": len(pending) + len(extras),
        "sampled_recombinations": len(extras),
        "recombination_limit_per_stage": recombinations,
        "recombination_seed": recombination_seed,
        "endgame_objective": "detailed simulator score with pool, EHP, sustain and Herald checks",
        "fixed": "gear, gems, sockets, keystones, attribute passives, ascendancy",
        "feasible_paths": path.feasible_paths,
        "score": round(path.score, 5),
        "stages": evidence,
    }


def polish_progression(
    pack: dict, *, workers: int = 4, travel_maps: dict[int, dict[str, str]] | None = None, search_profile: str = "fast"
) -> None:
    """Re-center the joint exchange search on accepted winners, recording its exact scope."""
    _, sp = resolve_search_profile(search_profile)
    max_iters = int(sp["polish_max_iters"])
    history = []
    cache = {}
    while True:
        chosen, evidence = search_progression(
            pack,
            workers=workers,
            _cache=cache,
            travel_maps=travel_maps,
            recombinations=sp["polish_recombinations"] if not history else 0,
            start_limit=sp["polish_start_limit"] if not history else 0,
        )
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
        if not changes or (max_iters > 0 and len(history) >= max_iters):
            break
    pack["search_evidence"]["joint_progression"] = history


def retime_campaign(pack: dict, *, workers: int = 4) -> list[dict]:
    """Compete branch timing with fixed Act 6, gear, links and attribute choices."""
    maps = builder.plan_10stage_travel_maps_for_results(pack)
    rows = pack["campaign_stage_meta"]
    lesson = pack["early"]["karui_lesson"]
    with _pool_ctx(workers) as executor:

        def evaluate(stage, choices):
            jobs = [(stage, rows[str(stage)], ids, maps[6], lesson) for ids in choices]
            return executor.map(_replay, jobs, chunksize=6) if executor else map(_replay, jobs)

        chosen, history = trees.retime_campaign(
            graph.START_ID,
            graph.ADJ,
            [pack["campaign_nodes"][str(i)] for i in range(1, 7)],
            graph.JEWEL_NODES,
            lambda nodes: (
                not optimizer.has_attribute_node_bloat(nodes) and graph.MONK_GRAPH.satisfies_unlock_constraints(nodes)
            ),
            evaluate,
        )
    campaign = {str(i): ids for i, ids in enumerate(chosen, 1)}
    if builder.plan_10stage_travel_maps_for_results(dict(pack, campaign_nodes=campaign)) != maps:
        # The retimed branches were scored on the CURRENT travel plan; if re-planning them would move attribute
        # travel choices (same counts, different node IDs) those scores no longer hold, so keep the incumbent
        # campaign unchanged instead of adopting an unverified timing.
        history.append({"rejected": "retimed campaign changes the 10-stage travel plan; incumbent timing kept"})
        return history
    pack["campaign_nodes"] = campaign
    for key, ids in campaign.items():
        result = optimizer.replay_campaign_clear(int(key), rows[key], ids, maps[int(key)], lesson)
        if result is None:
            raise ValueError(f"Act {key} failed travel replay after retiming")
        rows[key].update(result, travel_map=maps[int(key)], nodes=ids)
    return history


def refine_campaign_jewels(pack: dict) -> None:
    """Reprice the actual sockets after progression and clear stale removed-socket metadata."""
    maps = builder.plan_10stage_travel_maps_for_results(pack)
    allowed = {k for k, v in sim._JEWEL_STAT_TO_AGG.items() if isinstance(v, str)}
    for stage in range(1, 7):
        key = str(stage)
        row = pack["campaign_stage_meta"][key]
        ids = pack["campaign_nodes"][key]
        sockets = sorted(set(ids) & graph.JEWEL_NODES, key=int)
        options = (
            list(trees.rare_jewel_options(f"act{stage}", sockets[0], max_price=float("inf"), allowed=allowed))
            if sockets
            else [None]
        )
        best = None
        for jewel in options:
            label, stat = "none", None
            if jewel:
                mod = jewel.mods[0]
                label = f"{jewel.base_type}:{mod.stat_key}"
                stat = [sim._JEWEL_STAT_TO_AGG[mod.stat_key], mod.value]
            trial = dict(row, jewel_mod=label, jewel_mod_stat=stat)
            result = optimizer.replay_campaign_clear(stage, trial, ids, maps[stage], pack["early"]["karui_lesson"])
            if result and (best is None or result["score"] > best[0]["score"]):
                best = result, label, stat, jewel
        if best is None:
            raise ValueError(f"No feasible Act {stage} jewel loadout")
        result, label, stat, jewel = best
        row.update(result, jewel_mod=label, jewel_mod_stat=stat, nodes=ids, travel_map=maps[stage])
        pack["campaign_jewels"][key] = [sim.serialize_jewel(replace(jewel, socket_nid=n)) for n in sockets]
        evidence = pack["search_evidence"][f"act_{stage}"]
        evidence["settled_jewel_search"] = {"checked": len(options), "selected": label, "score": result["score"]}
        evidence["winner"] = dict(row)


def refine_jewels(pack: dict, *, workers: int = 4) -> None:
    """Replay rare and Megalomaniac substitutions and reprice each winner on the full export."""
    je = optimizer.je
    geom = je.get_default_geometry()
    maps = builder.plan_10stage_travel_maps_for_results(pack)
    allowed = {k for k, v in sim._JEWEL_STAT_TO_AGG.items() if isinstance(v, str)}
    with _pool_ctx(workers) as executor:
        for stage, tier in enumerate(TIERS, 7):
            row = pack[tier]
            history = []
            for index, raw in enumerate(row["jewel_loadout"]):
                old = sim.deserialize_jewel(raw)
                if not isinstance(old, (je.StandardRareJewel, je.MegalomaniacJewel)):
                    continue
                current = optimizer._eval_endgame_record_on_tmap(row, tier, maps[stage])
                audit = builder.audit_stage_budget_from_record(tier, row, travel_map=maps[stage], res_stage=current)
                cap = audit["target_whole_build_div"]
                room = float("inf") if cap is None else cap - audit["provisional_whole_build_ceiling_div"]
                ceiling = room + optimizer.inv_budget.jewel_cost(old)
                before = (
                    current["score"]
                    if audit["passes_whole_build_budget_gate"] and optimizer.passes_endgame_acceptance(current, tier)
                    else None
                )

                def replace_jewel(jewel, row=row, index=index):
                    jewels = list(row["jewel_loadout"])
                    jewels[index] = sim.serialize_jewel(jewel)
                    return dict(row, jewel_loadout=jewels)

                def evaluate(options, stage=stage, row=row, replace_jewel=replace_jewel):
                    jobs = [
                        (stage, replace_jewel(j), row["jewel_base_nodes"], maps[stage], row["karui_lesson"])
                        for j in options
                    ]
                    return executor.map(_replay, jobs, chunksize=4) if executor else map(_replay, jobs)

                if isinstance(old, je.MegalomaniacJewel):
                    blocked = set(row["nodes"])
                    if row.get("amulet_anoint"):
                        blocked.add(geom.resolve_anointable_notable_nid(row["amulet_anoint"]))
                    ranked, count = trees.compete_megalomaniac(
                        old, blocked, evaluate, optimizer.inv_budget.jewel_cost, ceiling
                    )
                else:
                    options = list(trees.rare_jewel_options(tier, old.socket_nid, max_price=ceiling, allowed=allowed))
                    count = len(options)
                    pairs = [(s, j) for s, j in zip(evaluate(options), options, strict=True) if s is not None]
                    ranked = [j for _, j in sorted(pairs, key=lambda pair: -pair[0])]
                after = before
                for jewel in ranked:
                    trial = replace_jewel(jewel)
                    result = optimizer._eval_endgame_record_on_tmap(trial, tier, maps[stage])
                    if before is not None and result["score"] <= before:
                        break
                    optimizer._sync_endgame_record_metrics(trial, result, tier, travel_map=maps[stage])
                    try:
                        if builder.plan_10stage_travel_maps_for_results({**pack, tier: trial}) != maps:
                            continue
                        updated = builder.audit_stage_budget_from_record(
                            tier, trial, travel_map=maps[stage], res_stage=result
                        )
                    except (ValueError, RuntimeError, AssertionError):
                        continue
                    if updated["passes_whole_build_budget_gate"]:
                        row = pack[tier] = trial
                        after = result["score"]
                        break
                history.append({"socket": old.socket_nid, "checked": count, "before": before, "after": after})
            pack["search_evidence"][tier]["settled_jewel_search"] = history


_DEAD_LEAF_ONLY_STATS: frozenset[str] = frozenset({"shade_life_inc", "shade_life_pct", "light_radius"})
_DEAD_USED_FLASK_8S_STATS: frozenset[str] = frozenset(
    {
        "as_used_flask_8s",
        "inc_dmg_recent_life_flask",
        "inc_ele_atk_used_flask_8s",
        "mom_used_mflask_8s",
        "attack_cost_eff_used_mflask_8s",
        "mreg_used_mflask_8s",
        "flask_charges_gained_inc",
    }
)
_DEAD_PROJECTILE_BRANCH: frozenset[str] = frozenset({"12078", "53771", "52361", "26107"})
_DEAD_TRIGGERED_SPELL_BRANCH: frozenset[str] = frozenset({"22219", "47614", "3688"})
_HALF_DEAD_LIGHTNING_SKILL_NODES: frozenset[str] = frozenset({"27875"})
_HALF_DEAD_POWER_CHARGE_NODES: frozenset[str] = frozenset({"40480"})


def _is_dead_category_node(nid: str, rec: dict) -> bool:
    """Return True if ``nid`` is a dead-category passive (Projectile/Triggered Spell/Shade Life/Lavianga-dead Flask) for ``rec``."""
    raw = graph.RAW_NODES.get(nid) or {}
    nm = str(raw.get("name") or "")
    has_proj = bool(
        str(rec.get("clear_skill_mode") or "").lower() == "whirling_blades"
        or rec.get("use_wb_glory_battery")
        or rec.get("use_ethereal_knives")
    )
    has_meta = str(rec.get("meta_trigger_mode") or "none").lower() != "none"
    if not has_proj and (nid in _DEAD_PROJECTILE_BRANCH or "Projectile" in nm):
        return True
    if not has_meta and (nid in _DEAD_TRIGGERED_SPELL_BRANCH or "Triggered Spell" in nm):
        return True
    st = sim.V7_NODE_STATS.get(nid) or {}
    uses_lavianga = bool(rec.get("use_lavianga", str(rec.get("tier") or "").lower() != "early"))
    dead_stats = _DEAD_LEAF_ONLY_STATS | (_DEAD_USED_FLASK_8S_STATS if uses_lavianga else frozenset())
    return bool(st and set(st).issubset(dead_stats))


def find_dead_passive_nodes(rec: dict) -> dict[str, list[str]]:
    """Audit ``rec``'s allocated passive tree for orphaned degree-1 dead leaves and dead/half-dead branches."""
    base = {str(n) for n in (rec.get("jewel_base_nodes") or rec.get("nodes") or ())}
    full = base | {graph.START_ID}
    uses_lavianga = bool(rec.get("use_lavianga", str(rec.get("tier") or "").lower() != "early"))
    dead_stats = _DEAD_LEAF_ONLY_STATS | (_DEAD_USED_FLASK_8S_STATS if uses_lavianga else frozenset())
    dead_leaves: list[str] = []
    for n in sorted(base, key=int):
        if n in graph.JEWEL_NODES or n == graph.START_ID:
            continue
        raw = graph.RAW_NODES.get(n) or {}
        if raw.get("isKeystone") or raw.get("ascendancyName"):
            continue
        deg = sum(1 for nb in graph.ADJ.get(n, ()) if nb in full)
        if deg > 1:
            continue
        st = sim.V7_NODE_STATS.get(n) or {}
        if not st or set(st).issubset(dead_stats) or _is_dead_category_node(n, rec):
            dead_leaves.append(n)

    has_proj = bool(
        str(rec.get("clear_skill_mode") or "").lower() == "whirling_blades"
        or rec.get("use_wb_glory_battery")
        or rec.get("use_ethereal_knives")
    )
    has_meta = str(rec.get("meta_trigger_mode") or "none").lower() != "none"
    has_light_skill = str(rec.get("herald_mode") or "none").lower() == "thunder"

    dead_branches: list[str] = []
    if not has_proj:
        dead_branches.extend(sorted(base & _DEAD_PROJECTILE_BRANCH, key=int))
    if not has_meta:
        dead_branches.extend(sorted(base & _DEAD_TRIGGERED_SPELL_BRANCH, key=int))
    if not has_light_skill:
        dead_branches.extend(sorted(base & _HALF_DEAD_LIGHTNING_SKILL_NODES, key=int))
    dead_branches.extend(sorted(base & _HALF_DEAD_POWER_CHARGE_NODES, key=int))
    # Any allocated node whose ONLY stats require "used a (Mana/Life) Flask in the past 8 seconds"
    # (e.g. Imbibed Power 50912, Stimulants 7163, Crystal Elixir 38895, Fortified Flask 29875) is dead
    # under Lavianga's Spirits ("This Flask cannot be Used"), while ACTIVE when drinking a regular Mana Flask!
    if uses_lavianga:
        for n in sorted(base, key=int):
            if n in graph.JEWEL_NODES or n == graph.START_ID:
                continue
            st = sim.V7_NODE_STATS.get(n) or {}
            if st and set(st).issubset(_DEAD_USED_FLASK_8S_STATS):
                dead_branches.append(n)
    return {"dead_leaves": dead_leaves, "dead_branches": sorted(set(dead_branches), key=int)}


def _shortest_non_dead_path_to_socket(
    start_set: set[str], target_socket: str, rec: dict, forbidden: set[str]
) -> list[str] | None:
    """BFS shortest connected path from ``start_set`` to ``target_socket`` avoiding dead/forbidden nodes."""
    from collections import deque

    q: deque[tuple[str, list[str]]] = deque((u, []) for u in sorted(start_set, key=int))
    seen = set(start_set)
    while q:
        u, path = q.popleft()
        if len(path) >= 8:
            continue
        for nb in sorted(graph.ADJ.get(u, ()), key=int):
            if nb in seen or nb in forbidden or nb == graph.START_ID:
                continue
            nd = graph.RAW_NODES.get(nb) or {}
            if nd.get("ascendancyName") or nd.get("isKeystone") or nd.get("isMastery"):
                continue
            if nb != target_socket and _is_dead_category_node(nb, rec):
                continue
            nxt = [*path, nb]
            if nb == target_socket:
                return nxt
            seen.add(nb)
            q.append((nb, nxt))
    return None


def prune_dead_passive_nodes(
    pack: dict,
    *,
    workers: int = 4,
    tiers: tuple[str, ...] = ("early", "mid", "late", "chase"),
    fc_refs: dict[str, object] | None = None,
) -> dict[str, dict]:
    """Deterministically prune orphaned dead leaves and audit/replace dead passive branches across endgame stages.

    Preserves connectivity, travel maps, Act6->Early / Early->Mid <= 10 respec caps, whole-build budget caps,
    endgame acceptance, and (when ``fc_refs`` is given for Late/Chase) both >= 75% DamageOptimumRef and >= 5/7 fun.
    """
    from sebbuild_poe2.core import fun_comfort as fc
    from sebbuild_poe2.invoker import fun_comfort_select as fcs

    report: dict[str, dict] = {}
    for tier in tiers:
        stage = 7 + TIERS.index(tier)
        row = pack[tier]
        maps = builder.plan_10stage_travel_maps_for_results(pack)
        cur_res = optimizer._eval_endgame_record_on_tmap(row, tier, maps[stage], detailed=True)
        if cur_res is None:
            continue

        ref_obj = (fc_refs or {}).get(tier)

        def _candidate_ok(
            trial: dict,
            stage_i: int = stage,
            tier_k: str = tier,
            *,
            need_tmap_replan: bool = True,
            detailed_eval: bool = False,
            _maps: dict = maps,
            _ref_obj: object = ref_obj,
        ) -> tuple[dict, dict, dict] | None:
            if not graph.MONK_GRAPH.satisfies_unlock_constraints(set(trial["nodes"])):
                return None
            if need_tmap_replan:
                try:
                    planned = builder.plan_10stage_travel_maps_for_results({**pack, tier_k: trial})
                except (AssertionError, ValueError, RuntimeError):
                    return None
            else:
                planned = _maps
            if stage_i <= 8:
                transitions = [
                    dict(
                        pack["campaign_stage_meta"]["6"],
                        stage=6,
                        reg_nodes=pack["campaign_nodes"]["6"],
                        travel_map=planned[6],
                    )
                ]
                for st in (7, 8):
                    rec_t = trial if stage_i == st else pack[TIERS[st - 7]]
                    transitions.append(
                        dict(rec_t, stage=st, reg_nodes=rec_t["jewel_base_nodes"], travel_map=planned[st])
                    )
                if any(ch["total"] > 10 for ch in builder.compute_stage_transitions(transitions).values()):
                    return None
            res_t = optimizer._eval_endgame_record_on_tmap(trial, tier_k, planned[stage_i], detailed=detailed_eval)
            if res_t is None or not optimizer.passes_endgame_acceptance(res_t, tier_k):
                return None
            if tier_k != "chase":
                aud_t = builder.audit_stage_budget_from_record(
                    tier_k, trial, travel_map=planned[stage_i], res_stage=res_t
                )
                if not aud_t["passes_whole_build_budget_gate"]:
                    return None
            if _ref_obj is not None and tier_k in ("late", "chase"):
                met_t = fcs.extract_fun_comfort_metrics(res_t, tier_k)
                if not fc.passes_damage_floor(met_t.boss_dps, met_t.clear_dps, _ref_obj):
                    return None
                if fc.compute_fun_comfort_score(met_t, _ref_obj)["passes_fun_gate"] < 0.5:
                    return None
            return trial, res_t, planned

        def _active_frontier_adds(base_set: set[str], rec_c: dict, disc_set: set[str]) -> list[str]:
            full_c = base_set | {graph.START_ID}
            granted = {str(rec_c.get("amulet_anoint") or "")}
            for jw in rec_c.get("jewel_loadout") or ():
                if isinstance(jw, dict):
                    granted.update(str(x) for x in (jw.get("notables") or ()))
            cands: set[str] = set()
            for u in full_c:
                for nb in graph.ADJ.get(u, ()):
                    if nb in full_c or nb in disc_set or nb in graph.ATTR_NODES or nb in graph.JEWEL_NODES:
                        continue
                    nd = graph.RAW_NODES.get(nb) or {}
                    if (
                        not nd.get("stats")
                        or nd.get("isKeystone")
                        or nd.get("isMastery")
                        or nd.get("ascendancyName")
                        or str(nd.get("name") or "") in granted
                        or _is_dead_category_node(nb, rec_c)
                    ):
                        continue
                    cands.add(nb)
            return sorted(cands, key=lambda nid_c: (-optimizer._invoker_node_heuristic(nid_c), int(nid_c)))

        removed_all: list[str] = []
        added_all: list[str] = []
        clean_branch_alts: list[dict] = []

        # Step A: Eliminate ALL orphaned degree-1 dead leaves (e.g. [31840] Shade Life on Chase!)
        for _ in range(12):
            audit_d = find_dead_passive_nodes(row)
            if not audit_d["dead_leaves"]:
                break
            leaf = audit_d["dead_leaves"][0]
            base = set(row["jewel_base_nodes"])
            disc = set(row.get("disconnected_nodes") or ())
            rest = base - {leaf}
            adds = _active_frontier_adds(rest, row, disc)[:16]
            best_swap: tuple[float, dict, dict, dict, str] | None = None
            for add in adds[:8]:
                new_base = sorted(rest | {add}, key=int)
                trial = dict(row, jewel_base_nodes=new_base, nodes=sorted(set(new_base) | disc, key=int))
                need_replan = (
                    leaf in graph.ATTR_NODES
                    or add in graph.ATTR_NODES
                    or any(graph.NODE_STATS.get(x, {}).get(k) for x in (leaf, add) for k in ("str", "dex", "int"))
                )
                chk = _candidate_ok(trial, need_tmap_replan=need_replan, detailed_eval=(ref_obj is not None))
                if chk is None:
                    continue
                t_ok, r_ok, p_ok = chk
                sc_ok = float(r_ok["score"])
                if best_swap is None or sc_ok > best_swap[0]:
                    best_swap = (sc_ok, t_ok, r_ok, p_ok, add)
            if best_swap is None:
                break
            _, row, cur_res, maps, chosen_add = best_swap
            cur_res = optimizer._eval_endgame_record_on_tmap(row, tier, maps[stage], detailed=True) or cur_res
            optimizer._sync_endgame_record_metrics(row, cur_res, tier, travel_map=maps[stage])
            pack[tier] = row
            removed_all.append(leaf)
            added_all.append(chosen_add)

        # Step B: Audit & replace dead/half-dead branches (Triggered Spell on zero-Meta, Projectile on zero-Proj,
        # half-dead General Electric / Harmonic Generator) when an alternative active connected path wins or ties!
        audit_b = find_dead_passive_nodes(row)
        branch_groups: list[set[str]] = []
        base_b = set(row["jewel_base_nodes"])
        if set(audit_b["dead_branches"]) & _DEAD_TRIGGERED_SPELL_BRANCH:
            branch_groups.append(base_b & _DEAD_TRIGGERED_SPELL_BRANCH)
        if set(audit_b["dead_branches"]) & _DEAD_PROJECTILE_BRANCH:
            # Include any jewel socket (e.g. 15438) that becomes disconnected when removing the Projectile branch!
            proj_rem = set(base_b & _DEAD_PROJECTILE_BRANCH)
            rem_after = base_b - proj_rem
            conn_after = optimizer.connected_from_start(rem_after)
            branch_groups.append(base_b - conn_after)
        for single_dead in sorted(
            (set(audit_b["dead_branches"]) & (_HALF_DEAD_LIGHTNING_SKILL_NODES | _HALF_DEAD_POWER_CHARGE_NODES)),
            key=int,
        ):
            rem_s = base_b - {single_dead}
            conn_s = optimizer.connected_from_start(rem_s)
            branch_groups.append(base_b - conn_s)

        for rem_grp in branch_groups:
            base_cur = set(row["jewel_base_nodes"])
            disc_cur = set(row.get("disconnected_nodes") or ())
            rem_actual = rem_grp & base_cur
            if not rem_actual:
                continue
            rest = base_cur - rem_actual
            # Also peel any newly-orphaned non-jewel dead leaves (e.g. Shock Effect travel nodes to Harmonic Generator)
            while True:
                full_r = rest | {graph.START_ID}
                peel = [
                    n
                    for n in sorted(rest, key=int)
                    if n not in graph.JEWEL_NODES
                    and n != graph.START_ID
                    and sum(1 for nb in graph.ADJ.get(n, ()) if nb in full_r) <= 1
                    and (
                        n in graph.ATTR_NODES or not (sim.V7_NODE_STATS.get(n) or {}) or _is_dead_category_node(n, row)
                    )
                ]
                if not peel:
                    break
                rest -= set(peel)
                rem_actual |= set(peel)
            if not rest or not rest.issubset(optimizer.connected_from_start(rest)):
                continue
            dropped_sockets = sorted(rem_actual & graph.JEWEL_NODES, key=int)
            jws_cur = copy.deepcopy(list(row.get("jewel_loadout") or ()))

            def _peel_weak_leaves(
                node_set: set[str],
                count: int,
                protected: set[str],
                *,
                avoid_defensive: bool = True,
                avoid_speed: bool = False,
            ) -> set[str] | None:
                cur_p = set(node_set)
                for _ in range(count):
                    full_p = cur_p | {graph.START_ID}
                    cands_p = [
                        n
                        for n in cur_p
                        if n not in protected
                        and n not in graph.JEWEL_NODES
                        and n != graph.START_ID
                        and not (graph.RAW_NODES.get(n) or {}).get("isKeystone")
                        and not (graph.RAW_NODES.get(n) or {}).get("ascendancyName")
                        and sum(1 for nb in graph.ADJ.get(n, ()) if nb in full_p) <= 1
                    ]
                    if not cands_p:
                        return None
                    if avoid_defensive:
                        non_def = [
                            n
                            for n in cands_p
                            if not any(
                                k in (sim.V7_NODE_STATS.get(n) or {})
                                for k in (
                                    "es_pct",
                                    "life_pct",
                                    "evasion_pct",
                                    "spectral_ward",
                                    "es_flat",
                                    "life_flat",
                                    "es_inc",
                                    "life_inc",
                                    "flat_es",
                                    "flat_life",
                                    "ev_es_inc",
                                )
                            )
                        ]
                        if non_def:
                            cands_p = non_def
                    if avoid_speed:
                        non_spd = [
                            n
                            for n in cands_p
                            if not any(
                                k in (sim.V7_NODE_STATS.get(n) or {})
                                for k in ("attack_speed", "move_speed", "move_speed_stealth")
                            )
                        ]
                        if non_spd:
                            cands_p = non_spd
                    worst = min(cands_p, key=lambda n: (optimizer._invoker_node_heuristic(n), int(n)))
                    cur_p.remove(worst)
                return cur_p

            # Build candidate (new_set, new_jws) replacements. If a single jewel socket was dropped on a
            # dead branch (e.g. [15438] behind the Projectile chain), test EVERY non-dead open socket within
            # +2 points (peeling up to 2 lowest-heuristic degree-1 leaves, preferring non-defensive peels so
            # ES/pool gates stay intact) so pure-DPS routes like [53779] / [25809] / [6230] / [22613] are all evaluated!
            cand_replacements: list[tuple[set[str], list[dict]]] = []
            if not dropped_sockets:
                cand_replacements.append((set(rest), list(jws_cur)))
            elif len(dropped_sockets) == 1:
                d_sock = dropped_sockets[0]
                open_socks = sorted(
                    (s for s in graph.JEWEL_NODES if s not in rest and s not in rem_actual),
                    key=int,
                )
                sock_paths: list[list[str]] = []
                for osock in open_socks:
                    p_s = _shortest_non_dead_path_to_socket(rest | {graph.START_ID}, osock, row, rem_actual)
                    if p_s is not None and len(rest) + len(p_s) <= len(base_cur) + 2:
                        sock_paths.append(p_s)
                sock_paths.sort(key=lambda p: (len(p), int(p[-1])))
                seen_ns: set[frozenset[str]] = set()
                for p_s in sock_paths[:8]:
                    ns0 = set(rest) | set(p_s)
                    peel_variants: list[set[str]] = []
                    if len(ns0) <= len(base_cur):
                        peel_variants.append(ns0)
                    else:
                        over = len(ns0) - len(base_cur)
                        for avoid_def, avoid_spd in ((True, True), (True, False), (False, False)):
                            peeled = _peel_weak_leaves(
                                ns0, over, set(p_s), avoid_defensive=avoid_def, avoid_speed=avoid_spd
                            )
                            if peeled is not None:
                                peel_variants.append(peeled)
                    for ns in peel_variants:
                        key_ns = frozenset(ns)
                        if key_ns in seen_ns:
                            continue
                        seen_ns.add(key_ns)
                        nj = copy.deepcopy(jws_cur)
                        for jw_d in nj:
                            if isinstance(jw_d, dict) and str(jw_d.get("socket_nid")) == d_sock:
                                jw_d["socket_nid"] = p_s[-1]
                        cand_replacements.append((ns, nj))
            else:
                new_set = set(rest)
                new_jws = copy.deepcopy(jws_cur)
                socket_ok = True
                for d_sock in dropped_sockets:
                    open_socks = sorted(
                        (s for s in graph.JEWEL_NODES if s not in new_set and s not in rem_actual),
                        key=int,
                    )
                    best_path: list[str] | None = None
                    for osock in open_socks:
                        p_s = _shortest_non_dead_path_to_socket(new_set | {graph.START_ID}, osock, row, rem_actual)
                        if (
                            p_s is not None
                            and len(new_set) + len(p_s) <= len(base_cur) + 2
                            and (best_path is None or len(p_s) < len(best_path))
                        ):
                            best_path = p_s
                    if best_path is None:
                        socket_ok = False
                        break
                    new_set.update(best_path)
                    if len(new_set) > len(base_cur):
                        peeled = _peel_weak_leaves(new_set, len(new_set) - len(base_cur), set(best_path))
                        if peeled is None:
                            socket_ok = False
                            break
                        new_set = peeled
                    new_sock = best_path[-1]
                    for jw_d in new_jws:
                        if isinstance(jw_d, dict) and str(jw_d.get("socket_nid")) == d_sock:
                            jw_d["socket_nid"] = new_sock
                if socket_ok:
                    cand_replacements.append((new_set, new_jws))

            best_b: tuple[float, set[str], dict, dict, dict] | None = None
            all_valid_b: list[tuple[float, dict, dict, dict]] = []
            seen_fill_sets: set[frozenset[str]] = set()
            for ns_cand, nj_cand in cand_replacements:
                need_k = len(base_cur) - len(ns_cand)
                if need_k < 0:
                    continue
                first_adds = _active_frontier_adds(ns_cand, row, disc_cur)[: (4 if need_k > 0 else 1)]
                seed_fills: list[set[str]] = []
                if need_k == 0:
                    seed_fills.append(set(ns_cand))
                else:
                    for fa in first_adds:
                        ns_fill = set(ns_cand) | {fa}
                        for _ in range(need_k - 1):
                            adds_k = _active_frontier_adds(ns_fill, row, disc_cur)
                            if not adds_k:
                                break
                            ns_fill.add(adds_k[0])
                        if len(ns_fill) == len(base_cur):
                            seed_fills.append(ns_fill)
                for ns_fill in seed_fills:
                    fk_ns = frozenset(ns_fill)
                    if fk_ns in seen_fill_sets or not ns_fill.issubset(optimizer.connected_from_start(ns_fill)):
                        continue
                    seen_fill_sets.add(fk_ns)
                    new_base_s = sorted(ns_fill, key=int)
                    trial_b = dict(
                        row,
                        jewel_base_nodes=new_base_s,
                        nodes=sorted(set(new_base_s) | disc_cur, key=int),
                        jewel_loadout=nj_cand,
                    )
                    chk_b = _candidate_ok(trial_b, detailed_eval=True)
                    if chk_b is None:
                        continue
                    t_ok, r_ok, p_ok = chk_b
                    sc_ok = float(r_ok["score"])
                    all_valid_b.append((sc_ok, t_ok, r_ok, p_ok))
                    if best_b is None or sc_ok > best_b[0]:
                        best_b = (sc_ok, ns_fill, t_ok, r_ok, p_ok)
            if all_valid_b:
                # Keep top-2 distinct clean socket relocations: highest overall score (Boss-leaning) + highest clear DPS
                # (Clear/Reservation-leaning like [6230] The Noble Wolf) so fun_comfort gets both corners without bloat.
                by_sc = sorted(all_valid_b, key=lambda x: x[0], reverse=True)
                by_clr = sorted(all_valid_b, key=lambda x: float(x[2]["clearing"]["clear_dps"]), reverse=True)
                seen_sock_sigs: set[tuple[str, ...]] = set()
                for _sc_a, t_a, r_a, p_a in (by_sc[0], by_clr[0], *by_sc[1:3]):
                    s_sig = tuple(
                        sorted(
                            str(j.get("socket_nid")) for j in (t_a.get("jewel_loadout") or ()) if isinstance(j, dict)
                        )
                    )
                    if s_sig in seen_sock_sigs:
                        continue
                    seen_sock_sigs.add(s_sig)
                    alt_copy = copy.deepcopy(t_a)
                    optimizer._sync_endgame_record_metrics(alt_copy, r_a, tier, travel_map=p_a[stage])
                    clean_branch_alts.append(alt_copy)
                    if len(clean_branch_alts) >= 3:
                        break
            if best_b is None:
                continue
            sc_b, new_set_b, t_ok, r_ok, p_ok = best_b
            # Accept clean non-dead branch when it beats or matches incumbent (within 1% score tolerance
            # when eliminating flagged dead branches like Triggered Spell / Projectile / Harmonic Generator!).
            has_flagged_dead = bool(rem_actual & set(audit_b["dead_branches"])) or any(
                not (sim.V7_NODE_STATS.get(x) or {}) for x in rem_actual
            )
            tol = 0.01 * abs(float(cur_res["score"])) if has_flagged_dead else 0.0
            if sc_b >= float(cur_res["score"]) - tol:
                removed_all.extend(sorted(base_cur - new_set_b, key=int))
                added_all.extend(sorted(new_set_b - base_cur, key=int))
                row, cur_res, maps = t_ok, r_ok, p_ok
                optimizer._sync_endgame_record_metrics(row, cur_res, tier, travel_map=maps[stage])
                pack[tier] = row

        ev_entry = {
            "removed": sorted(set(removed_all), key=int),
            "added": sorted(set(added_all), key=int),
            "remaining_audit": find_dead_passive_nodes(row),
        }
        pack["search_evidence"].setdefault(tier, {})["dead_node_prune"] = ev_entry
        report[tier] = {**ev_entry, "clean_branch_alternatives": clean_branch_alts}
    return report
