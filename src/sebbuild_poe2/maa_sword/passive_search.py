"""Combine qualified Sword trees across the campaign and both weapon sets."""

from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor

from sebbuild_poe2.core import tree_opt_helpers as trees
from sebbuild_poe2.maa_sword import builder, campaign_opt, optimizer

TIERS = ("early", "mid", "late", "chase")


def _score(job):
    stage, rec, ids, lesson = job
    if stage <= 6:
        result = campaign_opt.evaluate_campaign_act(
            stage,
            ids,
            rec["weapon_base"],
            rec["gear_profile"],
            rec["skill_setup"],
            rec["asc_nodes"],
            travel_map_override=rec["travel_allocs"],
            jewel_loadout=builder.build_campaign_jewels(stage, ids),
            karui_lesson=lesson,
        )
        return result["objective"] if result["legal"] else None
    result = optimizer._eval_endgame_passive_candidate(
        dict(rec, alloc_nodes=ids), tier=TIERS[stage - 7], ehp_tie_weight=0.0
    )
    return result["objective"] if result and result["legal"] else None


def search_progression(
    pack: dict, *, workers: int = 4, max_changes: int = 1, _cache: dict | None = None
) -> tuple[list[list[str]], dict]:
    """Exhaust shared passive exchanges inside the stated radius, with fixed WS assignments."""
    root = builder.DUELIST_ROOT
    tg = builder.TreeGraph("Duelist", ascendancy_id="Duelist1", asc_nodes=builder.ASC_STAGES[8], roots=[root])
    acts = pack["campaign_stages"]["acts"]
    early = pack["early"]
    w1, w2 = builder._plan_campaign_weapon_sets(
        {i: acts[f"act_{i}"]["alloc_nodes"] for i in range(1, 7)},
        early["alloc_nodes"],
        early["weapon_set_1_nodes"],
        early["weapon_set_2_nodes"],
        tg,
    )
    lesson = pack["chase"].get("karui_lesson", "kaom")
    jobs = []
    masks = {}
    tokens = {}
    sizes = []
    for stage in range(1, 11):
        if stage <= 6:
            row = acts[f"act_{stage}"]
            s1, s2 = set(w1.get(stage, ())), set(w2.get(stage, ()))
        else:
            row = dict(pack[TIERS[stage - 7]], search_evidence={})
            s1, s2 = set(row["weapon_set_1_nodes"]), set(row["weapon_set_2_nodes"])
        base = set(row["alloc_nodes"])
        fixed = (
            s2
            | set(row["travel_allocs"])
            | {i for i in base if tg.eff_nodes[i].get("isKeystone") or tg.eff_nodes[i].get("isJewelSocket")}
        )
        locked = s1 | set(row.get("disconnected_nodes", ()))
        domain = set(base)
        frontier = base | {root}
        for _ in range(max_changes):
            extra = set()
            for u in frontier:
                for i in tg.adj[u]:
                    node = tg.eff_nodes.get(i, {})
                    if (
                        i != root
                        and i not in domain
                        and i not in locked
                        and node.get("stats")
                        and not any(node.get(k) for k in ("isKeystone", "isMastery", "isJewelSocket", "ascendancyName"))
                        and not optimizer._is_attr_node(i, tg.eff_nodes)
                        and node.get("name") != row.get("anoint_name")
                    ):
                        extra.add(i)
            frontier = extra
            domain.update(extra)
        n_before = len(jobs)
        for nodes in trees.connected_allocations(root, tg.adj, base, domain, required=fixed, max_changes=max_changes):
            shared = nodes - s2
            if not optimizer.verify_connected(shared | s1, root, tg.adj):
                continue
            if any(
                not optimizer.audit_attribute_node_hygiene(shared | w, tg.adj, builder.RAW_NODES, root=root).is_clean
                for w in (s1, s2)
            ):
                continue
            mask = 0
            for group, bucket in enumerate(
                (shared, s1, s2, set(row["asc_nodes"]) - {"62386"}, row.get("disconnected_nodes", ()))
            ):
                for nid in bucket:
                    key = (nid, group, row["travel_allocs"].get(nid))
                    mask |= 1 << tokens.setdefault(key, len(tokens))
            masks[stage, nodes] = mask
            jobs.append((stage, row, sorted(nodes, key=int), lesson))
        sizes.append(len(jobs) - n_before)
    # Reuse combat results only for the same loadout during this optimization.
    cache = {} if _cache is None else _cache
    keys = [(stage, tuple(nodes), tuple(sorted(row["travel_allocs"].items()))) for stage, row, nodes, _ in jobs]
    pending = {key: job for key, job in zip(keys, jobs) if key not in cache}
    if workers > 1 and pending:
        with ProcessPoolExecutor(max_workers=workers) as executor:
            cache.update(zip(pending, executor.map(_score, pending.values(), chunksize=3)))
    else:
        cache.update(zip(pending, map(_score, pending.values())))
    results = [cache[k] for k in keys]
    layers = [[] for _ in sizes]
    scores = [[] for _ in sizes]
    for (stage, _, nodes, _), score in zip(jobs, results):
        if score is not None:
            layers[stage - 1].append(frozenset(nodes))
            scores[stage - 1].append(score)

    def fits(stage, i, j):
        if stage >= 8:
            return True
        a = masks[stage, layers[stage - 1][i]]
        b = masks[stage + 1, layers[stage][j]]
        return (a & ~b).bit_count() <= (0 if stage < 6 else 10)

    path = trees.best_progression(scores, fits)
    chosen = [sorted(layer[i], key=int) for layer, i in zip(layers, path.indices)]
    return chosen, {
        "max_shared_replacements": max_changes,
        "fixed": "equipment, skills, ascendancy, weapon branches, travel, keystones and sockets",
        "replayed": sizes,
        "new_simulations": len(pending),
        "endgame_objective": "canonical _maa_loadout_objective (hard life, max-hit, EHP and sustain gates)",
        "passed": list(map(len, layers)),
        "feasible_paths": path.feasible_paths,
        "score": path.score,
    }


def polish_progression(pack: dict, *, workers: int = 4) -> list[dict]:
    """Recenter after each improving pass. Keep equipment and skill groups unchanged."""
    history = []
    cache = {}
    acts = pack["campaign_stages"]["acts"]
    labels = [*(f"act_{i}" for i in range(1, 7)), *TIERS]
    while True:
        chosen, evidence = search_progression(pack, workers=workers, _cache=cache)
        changes = []
        for key, nodes in zip(labels, chosen, strict=True):
            row = pack[key] if key in TIERS else acts[key]
            old = set(row["alloc_nodes"])
            if old != set(nodes):
                changes.append({"stage": key, "added": sorted(set(nodes) - old), "removed": sorted(old - set(nodes))})
                row["alloc_nodes"] = nodes
        history.append(dict(evidence, changes=changes))
        if not changes:
            return history


def replay_progression(pack: dict) -> dict:
    """Replan travel after exchanges and record the actual exported winners."""
    synced = builder.sync_endgame_with_monotonic_travel(
        *(pack[t] for t in TIERS),
        campaign_result=pack["campaign_stages"],
        karui_lesson=pack["chase"]["karui_lesson"],
        chase_use_atalui=bool(pack["chase"].get("chase_use_atalui")),
    )
    for tier, key in zip(TIERS, "EMLC"):
        row = synced[key]
        refine_mark(tier, row)
        result = optimizer._eval_endgame_passive_candidate(row, tier=tier)
        if not result or not result["legal"]:
            raise ValueError(f"{tier} failed final Sword replay after travel planning")
        evidence = row["search_evidence"]
        stats = evidence["recursive_tree_search"]
        stats.setdefault("before_progression", stats["final_metrics"])
        stats["final_metrics"] = result
        if "low_button_playstyle_comparison" in evidence:
            evidence["low_button_playstyle_comparison"] = optimizer._final_playstyle_comparison(row, tier)
    return synced


def refine_mark(tier: str, row: dict) -> None:
    """Recheck Mark consumption after the tree changes crit chance and attack speed."""
    skill = "Sniper's Mark"
    links = row["searched_supports"].get(skill, ())
    if not links or row["manual_actions"]["mapping"]["map_charge_route"] != "smark_rd":
        return
    # Eternal_Mark.txt:48-67 and Snipers_Mark.txt:321-327. Test both charge
    # routes, since a successful Dash can hide the delayed Mark consumption.
    alternate = [s for s in links if s != "Eternal Mark"] if "Eternal Mark" in links else [*links, "Eternal Mark"]
    stage = TIERS.index(tier) + 7
    if not alternate or len(alternate) > (4 if stage == 7 else 5):
        return
    trial = dict(row, searched_supports={**row["searched_supports"], skill: alternate}, smark_supports=alternate)
    try:
        candidate, bp, items, *_ = optimizer._replay_tier(tier, trial)
        if optimizer._maa_loadout_objective(candidate) <= optimizer._maa_loadout_objective(row):
            return
        summary = optimizer._compact_eval_summary(candidate, tier, label="mark")
        optimizer._price_probe(summary, candidate, bp, tier, items, row)
        if not summary["legal"] or not candidate["clearing"]["clear_sustain_ok"]:
            return
        attrs = candidate["attributes"]
        builder.assert_stage_legal(
            stage,
            builder.stage_skill_bar(stage, candidate),
            candidate["char_lv"],
            attrs["str"],
            attrs["dex"],
            attrs["int"],
            5,
            candidate["spirit"]["total"],
        )
        packs = []
        for rec in (row, trial):
            actions = rec["manual_actions"]
            flags = dict(actions["rotation_flags"], map_charge_route="smark")
            control = dict(rec, manual_actions=dict(actions, rotation_flags=flags))
            result = optimizer._replay_tier(tier, control)[0]
            if not result["clearing"]["clear_sustain_ok"] or not result["bossing"]["sustain_ok"]:
                return
            packs.append(result["clearing"]["map_scenarios"]["multi_pack_chain"])
    except (ValueError, AssertionError):
        return
    if all(packs[1][k] < packs[0][k] for k in ("effective_dps", "enhanced_spin_uptime_frac")):
        return
    row.update(candidate)
    row["smark_supports"] = alternate
    row["search_evidence"]["exported_utility_links"][skill] = alternate
