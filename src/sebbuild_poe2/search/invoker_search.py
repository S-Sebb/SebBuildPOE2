"""Resumable, cached, broad-coverage search engine for Invoker Dagger (all 10 stages)."""

from __future__ import annotations

import copy
import logging
import math
import multiprocessing as mp
import random
import statistics
import time
from collections import deque
from collections.abc import Mapping
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from sebbuild_poe2.core import progression as prog
from sebbuild_poe2.core import tree_opt_helpers as toh
from sebbuild_poe2.invoker import builder as inv_b
from sebbuild_poe2.invoker import items as inv_it
from sebbuild_poe2.invoker import optimizer as inv_opt
from sebbuild_poe2.invoker import passive_search as inv_ps
from sebbuild_poe2.invoker import sim as inv_sim
from sebbuild_poe2.search.cache import EvalCache, IncrementalStatCache, canonical_signature
from sebbuild_poe2.search.coverage import CoverageTracker
from sebbuild_poe2.search.generators import (
    crossover_trees,
    generate_fresh_trees,
    large_neighborhood_moves,
    ranked_branch_exchanges,
    repair_clean_tree,
    select_diverse_starts,
)
from sebbuild_poe2.search.metrics import (
    INV_CAMP_BUDGETS,
    INV_END_BUDGETS,
    TIERS,
    invoker_dmg_equiv_ratio,
    load_checkpoint,
    load_invoker_baselines,
    save_checkpoint,
)

V10 = inv_opt.v10
_LOG = logging.getLogger(__name__)
_EVAL_ERRS = (ValueError, RuntimeError, ZeroDivisionError)
_CTX: dict[str, Any] = {}


def _init_context(cache_path: Path | None = None) -> dict[str, Any]:
    if _CTX and (cache_path is None or _CTX.get("cache_path") == str(cache_path)):
        return _CTX
    root = V10.START_ID
    D = V10.EFF_NODES
    # Exclude unconditionally illegal Spirit-removing keystone Embrace the Night (14793)
    good = {
        i
        for i, d in D.items()
        if i in V10.VALID
        and i != "14793"
        and (d.get("stats") or i in V10.ATTR_NODES or d.get("isJewelSocket"))
        and not d.get("ascendancyName")
        and not d.get("isMastery")
    } | {root}
    adj = {i: set(V10.ADJ.get(i, ())) & good for i in good}
    feats: dict[str, list[float]] = {}
    for i in good:
        if i == root:
            feats[i] = [0.0] * 6
            continue
        bd = inv_opt.score_node_breakdown(i)
        st = inv_sim.V7_NODE_STATS.get(i) or {}
        # Use deterministic domain-aware node heuristic (includes Shade limit, Darkness, etc.; ZERO shipped-tree info)
        heur_v = float(inv_opt._invoker_node_heuristic(i))
        boss_f = max(float(bd.boss_score), heur_v)
        clr_f = float(bd.clear_score) + 0.6 * float(st.get("inc_aoe", 0.0)) + 1.5 * float(st.get("move_speed", 0.0))
        es_ev_f = (
            float(bd.defence_score)
            + 0.7 * float(st.get("es_pct", 0.0))
            + 0.4 * float(st.get("body_es_inc", 0.0))
            + 0.35 * float(st.get("helm_es_inc", 0.0))
            + 0.3 * float(st.get("es_flat", 0.0))
            + 0.25 * float(st.get("evasion_pct", 0.0))
            + 0.2 * float(st.get("body_ev_inc", 0.0))
            + (45.0 if st.get("spectral_ward") else 0.0)
            + (35.0 if st.get("subterfuge_mask") else 0.0)
        )
        life_f = (
            0.8 * float(st.get("life_pct", 0.0))
            + 0.15 * float(st.get("life_flat", 0.0))
            + 0.4 * float(st.get("armour_pct", 0.0))
            + 0.3 * float(st.get("fire_res", 0.0) + st.get("cold_res", 0.0) + st.get("light_res", 0.0))
            + 0.4 * float(st.get("chaos_res", 0.0))
        )
        crit_as_f = (
            0.5 * float(st.get("crit_chance_inc", 0.0))
            + 0.8 * float(st.get("crit_multi", 0.0))
            + 2.0 * float(st.get("attack_speed", 0.0) + st.get("skill_speed", 0.0))
        )
        mana_f = (
            0.5 * float(st.get("mana_pct", 0.0))
            + 0.5 * float(st.get("mana_regen_pct", 0.0) + st.get("mreg_not_low_mana", 0.0))
            + 1.0
            * float(
                st.get("mana_cost_eff", 0.0) + st.get("cost_efficiency", 0.0) + st.get("attack_cost_efficiency", 0.0)
            )
            + 0.2 * float(st.get("int", 0.0) + st.get("dex", 0.0) + st.get("str", 0.0))
        )
        feats[i] = [boss_f, clr_f, es_ev_f, life_f, crit_as_f, mana_f]

    # Precompute BFS hop distance from Monk root for reachability reporting
    hop: dict[str, int] = {root: 0}
    q: deque[str] = deque([root])
    while q:
        u = q.popleft()
        for nb in adj.get(u, ()):
            if nb not in hop:
                hop[nb] = hop[u] + 1
                q.append(nb)

    base_heur = {n: inv_opt._invoker_node_heuristic(n) for n in adj if n != root}
    # Suppress misleading linear keystone scores and give jewel sockets a realistic routing bonus
    for n in list(base_heur):
        if V10.RAW_NODES.get(n, {}).get("isKeystone"):
            base_heur[n] = -5.0
        elif n in V10.JEWEL_NODES:
            base_heur[n] = 65.0
    def_heur = {
        n: (0.0 if V10.RAW_NODES.get(n, {}).get("isKeystone") else feats[n][2] * 3.0 + feats[n][5] * 0.5)
        + (70.0 if n in V10.JEWEL_NODES else 0.0)
        for n in adj
        if n != root
    }
    mana_heur = {
        n: (0.0 if V10.RAW_NODES.get(n, {}).get("isKeystone") else feats[n][5] * 4.0 + base_heur.get(n, 0.0) * 0.4)
        for n in adj
        if n != root
    }
    targets = {
        n
        for n in adj
        if n != root
        and (V10.RAW_NODES[n].get("isNotable") or V10.RAW_NODES[n].get("isKeystone") or n in V10.JEWEL_NODES)
    }
    pack, tmaps, base = load_invoker_baselines()
    # Precompute ranked affordable anointable notables per tier (zero shipped-tree leakage!)
    geom = inv_opt.je.get_default_geometry()
    anoint_pool_by_tier: dict[str, list[str]] = {}
    anoint_all: list[tuple[float, str]] = []
    for nid, node in geom.anointable_notables.items():
        nm = str(node.get("name") or "")
        if not nm:
            continue
        try:
            geom.resolve_anointable_notable_nid(nm)
        except ValueError:
            continue
        anoint_all.append((base_heur.get(nid, 0.0) + 0.55 * def_heur.get(nid, 0.0), nm))
    anoint_all.sort(key=lambda x: (-x[0], x[1]))
    for tk in TIERS:
        cap = inv_opt.ANOINT_SEARCH_BUDGET_CAP_DIV.get(tk)
        cur_list: list[str] = list(inv_opt.CANDIDATE_AMULET_ANOINTS)
        seen_an = set(cur_list)
        for _, nm in anoint_all:
            if nm in seen_an:
                continue
            price = inv_opt.inv_budget.verified_anoint_cost_div(nm)[0]
            if cap is None or (price is not None and price <= cap + 1e-9):
                cur_list.append(nm)
                seen_an.add(nm)
            if len(cur_list) >= 65:
                break
        anoint_pool_by_tier[tk] = cur_list

    # Precompute static unseeded Steiner candidate pool (reused by randomized Steiner growers)
    steiner_pool = inv_opt.build_candidate_pool(max_hops=24, top_n=140)
    steiner_es = [
        n
        for n, st in inv_sim.V7_NODE_STATS.items()
        if (
            st.get("es_pct", 0) >= 20
            or st.get("body_es_inc", 0) >= 40
            or st.get("helm_es_inc", 0) >= 40
            or st.get("spectral_ward", 0) > 0
        )
        and hop.get(n, 999) <= 24
        and n in adj
    ]
    steiner_es.sort(
        key=lambda n: (
            -(
                inv_sim.V7_NODE_STATS[n].get("es_pct", 0) * 4.0
                + inv_sim.V7_NODE_STATS[n].get("body_es_inc", 0) * 1.5
                + inv_sim.V7_NODE_STATS[n].get("helm_es_inc", 0) * 1.5
                + base_heur.get(n, 0.0)
            ),
            int(n),
        )
    )
    steiner_cands = list(dict.fromkeys([*steiner_es, *steiner_pool]))

    _CTX.clear()
    _CTX.update(
        root=root,
        adj=adj,
        feats=feats,
        hop=hop,
        base_heur=base_heur,
        def_heur=def_heur,
        mana_heur=mana_heur,
        targets=targets,
        anoint_pool_by_tier=anoint_pool_by_tier,
        steiner_es=steiner_es,
        steiner_cands=steiner_cands,
        node_names={n: str(V10.RAW_NODES[n].get("name", n)) for n in adj},
        pack=pack,
        tmaps=tmaps,
        base=base,
        lesson=pack["early"]["karui_lesson"],
        cache_path=str(cache_path) if cache_path is not None else "",
        stat_cache=IncrementalStatCache(inv_sim.V7_NODE_STATS),
    )
    return _CTX


def _reachable_sets(budget: int, ctx: dict[str, Any]) -> tuple[list[str], list[str]]:
    hop = ctx["hop"]
    nots = [n for n, d in hop.items() if 0 < d <= budget and V10.RAW_NODES[n].get("isNotable")]
    kss = [n for n, d in hop.items() if 0 < d <= budget and V10.RAW_NODES[n].get("isKeystone")]
    return nots, kss


def _endgame_sig(tier: str, rec: Mapping[str, Any], tmap: Mapping[str, str] | None, mode: str) -> str:
    t = tier.strip().lower()
    rec_d = dict(rec)
    vk = str(rec_d.get("variant") or rec_d.get("variant_key") or ("v8_ele_early" if t == "early" else "v8_ele_honed"))
    vcfg = inv_sim.V7_VARIANTS.get(vk, inv_sim.V7_VARIANTS["v8_ele_honed"])
    kw = inv_b._extract_endgame_stage_kwargs(rec_d, t, vcfg)
    payload = {
        "b": "inv",
        "t": t,
        "m": mode,
        "dedup": inv_opt._endgame_loadout_dedup_key(rec_d, t),
        "vk": vk,
        "sup_key": str(rec_d.get("supports") or rec_d.get("sup_key") or inv_opt.DEFAULT_SUP_BY_TIER[t]),
        "kw": {
            "use_solar_amulet": kw["use_solar_amulet"],
            "amulet_mode": kw["amulet_mode"],
            "weapon_base": kw["weapon_base"],
            "weapon_style": kw["weapon_style"],
            "extra_spirit_buff": kw["extra_spirit_buff"],
            "gear_suffix_profile": kw["gear_suffix_profile"],
            "rune_profile": kw["rune_profile"],
            "mageblood_preset": kw["mageblood_preset"],
            "special_variant": kw["special_variant"],
            "special_variant_removed_affix_index": kw["special_variant_removed_affix_index"],
            "herald_mode": kw["herald_mode"],
            "use_wind_dancer": kw["use_wind_dancer"],
            "use_ghost_dance": kw["use_ghost_dance"],
            "clarity_tier": kw["clarity_tier"],
            "precision_tier": kw["precision_tier"],
            "use_her_decl": kw["use_her_decl"],
            "use_cloak": kw["use_cloak"],
            "utility_supports": kw["utility_supports"],
            "sa_supports_override": list(kw["sa_supports_override"] or ()),
            "use_lavianga": kw["use_lavianga"],
            "utility_gem_lv_cap": kw["utility_gem_lv_cap"],
            "clear_skill_mode": kw["clear_skill_mode"],
            "bon_supports_override": list(kw["bon_supports_override"] or ()),
            "bon_quality": kw["bon_quality"],
            "ascendancy": kw.get("ascendancy"),
            "asc_nodes_override": list(kw.get("asc_nodes_override") or ()),
            "belt_cowards_legacy": bool(kw.get("belt_cowards_legacy", False)),
            "fists_preset": kw.get("fists_preset"),
            "use_jagged_edge": bool(kw.get("use_jagged_edge", False)),
            "use_rune_of_renown": kw.get("use_rune_of_renown"),
            "use_despair": bool(kw.get("use_despair", False)),
            "use_blink": bool(kw.get("use_blink", False)),
            "blink_level": kw.get("blink_level"),
            "blink_quality": int(kw.get("blink_quality", 20)),
            "blink_support_mode": str(kw.get("blink_support_mode") or "none"),
            "use_blasphemy_curse": bool(kw.get("use_blasphemy_curse", False)),
            "blasphemy_curse": kw.get("blasphemy_curse"),
            "blasphemy_quality": int(kw.get("blasphemy_quality", 20)),
            "body_mode_override": kw.get("body_mode_override"),
            "boots_mode": str(kw.get("boots_mode") or "rare"),
            "belt_mode": str(kw.get("belt_mode") or "default"),
            "ring_original_sin": bool(kw.get("ring_original_sin", False)),
            "use_belmunds_bane": bool(kw.get("use_belmunds_bane", False)),
            "meta_trigger_mode": str(kw.get("meta_trigger_mode") or "none"),
            "meta_comet_supports": (
                None if kw.get("meta_comet_supports") is None else list(kw.get("meta_comet_supports"))
            ),
            "use_volatile_shades": bool(kw.get("use_volatile_shades", False)),
            "use_frozen_spite": bool(kw.get("use_frozen_spite", False)),
            "lucid_flame": kw.get("lucid_flame"),
            "threads_of_chaos": kw.get("threads_of_chaos"),
            "archon_quality": int(kw.get("archon_quality", 20)),
        },
        "ee_sp": rec_d.get("ee_support_profile"),
        "ee_q": int(rec_d.get("ee_quality") or 0),
        "ee_sups": list(rec_d.get("ee_supports") or ()),
        "her_sups": list(rec_d.get("herald_supports") or ()),
        "anoint_alt": rec_d.get("anoint"),
        "use_meditate": rec_d.get("use_meditate"),
        "use_protect": rec_d.get("use_protect"),
        "ring2_nirvana": rec_d.get("ring2_nirvana"),
        "is_ci": rec_d.get("is_ci"),
        "oh_wb": rec_d.get("oh_weapon_base"),
        "ring_polcirkeln": bool(rec_d.get("ring_polcirkeln", False)),
        "kl": str(rec_d.get("karui_lesson") or "kaom"),
        "asc_ov": dict(rec_d.get("asc_overrides") or {}),
        "n": sorted(rec_d.get("jewel_base_nodes", rec_d["nodes"]), key=int),
        "d": sorted(rec_d.get("disconnected_nodes") or (), key=int),
        "tm": sorted((str(k), str(v)) for k, v in (tmap or {}).items()),
        "jw": rec_d.get("jewel_loadout") or [],
    }
    return canonical_signature(payload)


def _summarize_endgame(res: dict | None, tier: str) -> dict[str, Any] | None:
    if res is None:
        return None
    ok = bool(inv_opt.passes_endgame_acceptance(res, tier))
    sust = res.get("sustain") or {}
    defs = res.get("defenses") or {}
    off = res.get("offense") or {}
    d = 0.0
    if not ok:
        if not sust.get("sustain_ok", False):
            d += 50.0 + 5.0 * float(sust.get("oom_events", 1))
        pool = float(defs.get("pool", 0.0))
        pool_fl = float(inv_sim.POOL_FLOORS.get(tier, 0.0))
        if pool < pool_fl:
            d += 120.0 * (pool_fl - pool) / max(1.0, pool_fl)
        if not inv_sim.meets_sim_ehp_floor(res, tier):
            ehp = float(defs.get("ehp_combat", 0.0))
            d += 80.0 / max(1.0, ehp / 5000.0 + 0.1)
        if d == 0.0:
            d = 10.0
    return {
        "ok": ok,
        "def": round(d, 4),
        "score": float(res["score"]),
        "boss": int(off.get("sustained_boss_dps", res.get("sustained_boss_dps", 0))),
        "clear": int(off.get("clear_uncond_dps", res.get("clear_uncond_dps", 0))),
        "pool": int(defs.get("pool", 0)),
        "pool_ok": bool(inv_sim.meets_defense_pool_floor(res, tier)),
        "ehp_ok": bool(inv_sim.meets_sim_ehp_floor(res, tier)),
        "sust_ok": bool(sust.get("sustain_ok", False)),
        "her_ok": bool(inv_opt.passes_flashy_herald_gate(res)),
        "herald_mode": str(res.get("herald_mode") or "none").strip().lower(),
    }


def _rank_key(s: dict[str, Any] | None) -> tuple[int, float, float]:
    if s is None:
        return (0, -1e9, -1e9)
    return (int(s["ok"]), -float(s["def"]), float(s["score"]))


def _defense_label(nodes: set[str], rec: Mapping[str, Any]) -> str:
    if "56349" in nodes:
        return "ci"
    if "45918" in nodes:
        return "mom_hybrid"
    if (rec.get("asc_overrides") or {}).get("use_protect"):
        return "armour_es_protect"
    if (rec.get("asc_overrides") or {}).get("use_meditate"):
        return "es_meditate"
    return "es_ev"


def _region_sig(nodes: set[str]) -> str:
    kss = sorted(n for n in nodes if V10.RAW_NODES.get(n, {}).get("isKeystone"))
    socks = sorted(n for n in nodes if n in V10.JEWEL_NODES)
    return f"ks={','.join(kss)}|jw={','.join(socks)}"


def _dim_dict(rec: Mapping[str, Any], nodes: set[str], tmap: Mapping[str, str] | None) -> dict[str, str]:
    kss = sorted(n for n in nodes if V10.RAW_NODES.get(n, {}).get("isKeystone"))
    socks = sorted(n for n in nodes if n in V10.JEWEL_NODES)
    j_fams = sorted(str(j.get("family")) for j in (rec.get("jewel_loadout") or ()))
    tm_cnt = (
        (
            sum(1 for v in tmap.values() if v == "str"),
            sum(1 for v in tmap.values() if v == "dex"),
            sum(1 for v in tmap.values() if v == "int"),
        )
        if tmap
        else (len(nodes & V10.ATTR_NODES), 0, 0)
    )
    return {
        "jewel_sockets_and_choices": f"{','.join(socks)}:{','.join(j_fams)}",
        "attribute_travel": f"{tm_cnt[0]}/{tm_cnt[1]}/{tm_cnt[2]}",
        "weapon_set_split": "single_set",
        "gear_bases_affixes_runes_anoints": f"{rec.get('weapon_base')}|{rec.get('rune_profile')}|{rec.get('gear_suffix_profile')}|{rec.get('amulet_anoint')}",
        "support_links": f"sa={','.join(rec.get('supports_list') or ())}|bo={','.join((rec.get('utility_supports') or {}).get('Blade of Night') or ())}",
        "main_secondary_skill": f"SA+{rec.get('clear_skill_mode')}",
        "herald_grasp_clear": f"{rec.get('herald_mode')}|{rec.get('extra_spirit_buff')}",
        "keystones": ",".join(kss) or "none",
        "ascendancy_paths": str(rec.get("asc_key") or ",".join(sorted(rec.get("asc_nodes") or ()))),
        "defense_type": _defense_label(nodes, rec),
    }


def _eval_cached(
    cache: EvalCache | None,
    stage: int,
    tier: str,
    rec: Mapping[str, Any],
    *,
    full: bool,
    tmap: Mapping[str, str] | None = None,
    cov: CoverageTracker | None = None,
    archetype: str = "unknown",
) -> dict[str, Any] | None:
    """Strictly evaluate and cache ``rec`` under its own canonical signature (never hides fallback mutations)."""
    ns = {str(n) for n in rec.get("jewel_base_nodes", rec["nodes"])}
    if not prog.verify_connected(ns, V10.START_ID, V10.ADJ):
        return None
    mode = "full" if full else "fast"
    sig = _endgame_sig(tier, rec, tmap, mode)
    if cache is not None:
        hit, val = cache.get(sig)
        if hit:
            if cov is not None and full:
                cov.record_cache_hit(
                    sig, nodes=ns, archetype=archetype, dimensions=_dim_dict(rec, ns, tmap), region_sig=_region_sig(ns)
                )
            return val
    try:
        res = inv_opt._eval_endgame_record_on_tmap(
            dict(rec), tier, dict(tmap) if tmap is not None else None, detailed=full, skip_diagnostics=True
        )
    except _EVAL_ERRS:
        return None
    val = _summarize_endgame(res, tier)
    if cache is not None:
        cache.put(sig, "invoker", stage, mode, val)
    if cov is not None:
        if full:
            cov.record_full_sim(
                ns, archetype=archetype, dimensions=_dim_dict(rec, ns, tmap), region_sig=_region_sig(ns), sig=sig
            )
        else:
            cov.prescreen_evals += 1
    return val


def _eval_or_spirit_fallback(
    cache: EvalCache | None,
    stage: int,
    tier: str,
    rec: Mapping[str, Any],
    *,
    full: bool,
    tmap: Mapping[str, str] | None = None,
    cov: CoverageTracker | None = None,
    archetype: str = "unknown",
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """Evaluate ``rec``; if ``None`` and an extra spirit buff is active, retry a repaired copy under its own signature."""
    base_rec = dict(rec)
    val = _eval_cached(cache, stage, tier, base_rec, full=full, tmap=tmap, cov=cov, archetype=archetype)
    if val is None and base_rec.get("extra_spirit_buff") not in (None, "none"):
        repaired = dict(base_rec, extra_spirit_buff="none", precision_tier=0)
        val_r = _eval_cached(cache, stage, tier, repaired, full=full, tmap=tmap, cov=cov, archetype=archetype)
        if val_r is not None:
            return val_r, repaired
    return val, base_rec


def _budget_audit(tier: str, rec: dict, *, tmap: Mapping[str, str] | None = None) -> tuple[bool, float, float]:
    """Return ``(passes_gate, provisional_total_div, target_cap_div)`` for ``rec`` verbatim (no hidden fallback)."""
    if tier == "chase":
        return True, 0.0, 0.0
    tm = dict(tmap) if tmap is not None else None
    try:
        res = inv_opt._eval_endgame_record_on_tmap(rec, tier, tm, detailed=False, skip_diagnostics=True)
        if res is None:
            return False, 999.0, 0.0
        audit = inv_b.audit_stage_budget_from_record(tier, rec, travel_map=tm, res_stage=res)
        prov_raw = audit.get("provisional_whole_build_ceiling_div")
        tgt_raw = audit.get("target_whole_build_div")
        return (
            bool(audit.get("passes_whole_build_budget_gate", False)),
            float(prov_raw) if prov_raw is not None else 999.0,
            float(tgt_raw) if tgt_raw is not None else 0.0,
        )
    except _EVAL_ERRS:
        return False, 999.0, 0.0


def _check_budget_ok(tier: str, rec: dict) -> bool:
    return _budget_audit(tier, rec)[0]


_MONK_OPEN_LOADOUT_KEYS: tuple[str, ...] = (
    "belt_cowards_legacy",
    "use_despair",
    "fists_preset",
    "use_jagged_edge",
    "lucid_flame",
    "threads_of_chaos",
)


def _fresh_endgame_record(
    ctx: dict[str, Any], tier: str, nodes: list[str], asc_entry: dict, herald: str, rng: random.Random
) -> dict:
    """Build a fresh endgame record with ZERO shipped-tree / shipped-jewel seeding."""
    tpl = copy.deepcopy(ctx["pack"][tier])
    ns_sorted = sorted(set(nodes), key=int)
    tpl["jewel_base_nodes"] = ns_sorted
    tpl["nodes"] = ns_sorted
    tpl["disconnected_nodes"] = []
    tpl["jewel_loadout"] = [inv_sim.serialize_jewel(j) for j in inv_opt._dynamic_baseline_jewels(tier, ns_sorted)]
    asc_nodes = list(asc_entry["asc_nodes"])
    asc_ov = dict(asc_entry["asc_overrides"])
    inv_opt.apply_ascendancy_to_record(
        tpl,
        asc_entry["key"],
        asc_ov,
        asc_nodes=asc_nodes,
        ascendancy=asc_entry.get("ascendancy"),
    )
    tpl["asc_key"] = asc_entry["key"]
    tpl["herald_mode"] = herald
    tpl["clear_skill_mode"] = "shadow_assault" if rng.random() < 0.08 else "blade_of_night"
    tpl["travel_map"] = None
    tpl["travel_allocs"] = None
    asc_node_set = set(asc_nodes)
    tpl["belt_cowards_legacy"] = bool(rng.random() < 0.12)
    tpl["use_despair"] = bool(tpl.get("ascendancy") == "acolyte_of_chayula" and rng.random() < 0.45)
    tpl["use_jagged_edge"] = bool(rng.random() < 0.08)
    tpl["fists_preset"] = (
        rng.choice(inv_it.FISTS_OF_STONE_PRESETS)
        if ("39595" in asc_node_set or asc_ov.get("martial_stonefist"))
        else None
    )
    tpl["lucid_flame"] = (
        rng.choice(inv_opt.MONK_OPEN_LUCID_FLAMES)
        if ("52395" in asc_node_set or asc_ov.get("chayula_lucid_dreaming"))
        else "purple"
    )
    tpl["threads_of_chaos"] = (
        rng.choice(inv_opt.MONK_OPEN_THREADS_OF_CHAOS)
        if ("3781" in asc_node_set or asc_ov.get("chayula_threads_of_chaos"))
        else "none"
    )
    if rng.random() < 0.35:
        tpl["gear_suffix_profile"] = rng.choice(inv_opt.CANDIDATE_GEAR_SUFFIX_PROFILES)
    if rng.random() < 0.35:
        tpl["rune_profile"] = rng.choice(inv_opt.CANDIDATE_RUNE_PROFILES)
    if rng.random() < 0.25:
        tpl["weapon_base"] = rng.choice(inv_opt.CANDIDATE_WEAPON_BASES)
    if rng.random() < 0.20:
        tpl["oh_weapon_base"] = rng.choice(inv_opt.CANDIDATE_WEAPON_BASES)
    if herald == "ice" and rng.random() < 0.20:
        tpl["ring_polcirkeln"] = True
    return tpl


def _screen_worker(job: tuple) -> tuple | None:
    rep, tag, tier, stage_idx, raw_nodes, seed, cache_path = job
    ctx = _init_context(Path(cache_path) if cache_path else None)
    bgt = INV_END_BUDGETS[tier]
    comb_w = {
        n: ctx["base_heur"].get(n, 0.0) + ctx["def_heur"].get(n, 0.0) * 0.5 for n in ctx["adj"] if n != ctx["root"]
    }
    ns = repair_clean_tree(
        raw_nodes,
        bgt,
        root=ctx["root"],
        adj=ctx["adj"],
        attr_nodes=V10.ATTR_NODES,
        jewel_nodes=V10.JEWEL_NODES,
        bloat_fn=inv_opt.audit_attribute_node_bloat,
        node_weight=comb_w,
    )
    if ns is None:
        return None
    # Tier-0 analytic screen: require minimum attribute travel nodes to be plausibly equippable
    if len(ns & V10.ATTR_NODES) < 16:
        return None
    ns_list = sorted(ns, key=int)
    rng = random.Random(seed)
    # Try neutral sustainable tier-level loadout + 1 random loadout (zero shipped tree nodes!)
    ship_tpl = ctx["pack"][tier]
    asc_pool = inv_opt.get_monk_ascendancies(include_all_monk=True)
    ship_asc = next(
        (a for a in asc_pool if set(a["asc_nodes"]) == set(ship_tpl["asc_nodes"])),
        asc_pool[0],
    )
    cand_recs = [
        _fresh_endgame_record(
            ctx, tier, ns_list, ship_asc, str(ship_tpl.get("herald_mode") or "ash"), random.Random(0)
        ),
        _fresh_endgame_record(
            ctx,
            tier,
            ns_list,
            rng.choice(asc_pool),
            rng.choice(("ice", "ash", "thunder", "blood", "none")),
            rng,
        ),
    ]
    # Keep neutral loadout clean on cand_recs[0]
    for k in ("gear_suffix_profile", "rune_profile", "weapon_base", "extra_spirit_buff"):
        if k in ship_tpl:
            cand_recs[0][k] = ship_tpl[k]
    cand_recs[0]["clear_skill_mode"] = "blade_of_night"

    best_s = None
    best_rec = None
    for rec in cand_recs:
        s, eff_rec = _eval_or_spirit_fallback(None, stage_idx, tier, rec, full=False)
        if _rank_key(s) > _rank_key(best_s):
            best_s = s
            best_rec = eff_rec
    if best_s is None or best_rec is None:
        return None
    rk = _rank_key(best_s)
    sval = rk[2] if rk[0] else (rk[1] * 10.0 + rk[2] * 0.1 - 1000.0)
    loadout_cfg = {
        k: best_rec[k]
        for k in (
            "gear_suffix_profile",
            "rune_profile",
            "weapon_base",
            "oh_weapon_base",
            "ring_polcirkeln",
            "extra_spirit_buff",
            "precision_tier",
            *_MONK_OPEN_LOADOUT_KEYS,
        )
        if k in best_rec
    }
    return (
        sval,
        rk,
        tag,
        rep,
        ns_list,
        best_rec["asc_key"],
        best_rec["herald_mode"],
        best_rec["clear_skill_mode"],
        loadout_cfg,
    )


def _grow_unseeded_steiner_worker(job: tuple) -> tuple | None:
    """Grow a strictly unseeded randomized-temperature simulator-guided Steiner tree from Monk Start.

    Zero reads from ``invoker_results.json`` trees, jewels, ascendancies, or anoints.
    """
    rep, tier, stage_idx, seed, cache_path = job
    ctx = _init_context(Path(cache_path) if cache_path else None)
    rng = random.Random(seed)
    root = ctx["root"]
    adj = ctx["adj"]
    allowed = set(adj.keys())
    budget = INV_END_BUDGETS[tier]

    sock_opts = {
        "early": (1, 2, 2),
        "mid": (1, 2, 2, 3),
        "late": (2, 3, 4, 4),
        "chase": (3, 4, 4, 5, 5),
    }[tier]
    target_sockets = rng.choice(sock_opts)
    is_ci = tier != "early" and rng.random() < 0.18
    pool_pen = rng.uniform(0.10, 0.28)
    ehp_pen = rng.uniform(0.02, 0.08)
    temp = 0.0 if (rep % 5 == 0) else rng.uniform(0.04, 0.22)

    asc_pool = inv_opt.get_monk_ascendancies(include_all_monk=True)
    if tier == "chase":
        # Keep Grace Invokers plus all Chayula/Martial Artist during partial-tree growth (solar fallback handles Spirit).
        asc_pool = [
            a
            for a in asc_pool
            if (a.get("asc_overrides") or {}).get("use_grace")
            or a.get("ascendancy") in ("acolyte_of_chayula", "martial_artist")
        ] or list(asc_pool)
    asc_entry = rng.choice(asc_pool)
    herald = rng.choice(("ice", "ash", "thunder", "blood", "none"))
    weapon_style = "phys" if (tier != "early" and rng.random() < 0.12) else "triple_ele"
    tag = f"steiner_{target_sockets}s_{'ci' if is_ci else weapon_style[:3]}"

    rec = _fresh_endgame_record(ctx, tier, [], asc_entry, herald, random.Random(0))
    ship_tpl = ctx["pack"][tier]
    # Keep neutral sustainable gear/amulet slots during Steiner tree growth so partial trees don't fail
    # Spirit or resistance gates; _polish_endgame_worker then freely sweeps amulet, asc, herald, runes, etc.
    rec["gear_suffix_profile"] = ship_tpl.get("gear_suffix_profile", "balanced")
    rec["rune_profile"] = ship_tpl.get("rune_profile", "default")
    rec["weapon_base"] = ship_tpl.get("weapon_base", "Hexed Blade")
    # If the chosen ascendancy lacks Lead me through Grace, default to solar amulet so Spirit stays legal.
    # Always start Steiner growth with extra_spirit_buff="none" and precision_tier=0 (polish sweeps them back on)
    # so Chase/Late trees without +Spirit corrupt implicits aren't rejected during growth.
    has_grace = bool((asc_entry.get("asc_overrides") or {}).get("use_grace"))
    amulet_mode = ship_tpl.get("amulet_mode", "solar") if has_grace else "solar"
    rec["amulet_mode"] = amulet_mode
    rec["use_solar"] = amulet_mode == "solar"
    rec["weapon_style"] = weapon_style
    rec["extra_spirit_buff"] = "none"
    rec["precision_tier"] = 0
    rec["clear_skill_mode"] = "blade_of_night"
    an_pool = ctx["anoint_pool_by_tier"][tier]
    rec["amulet_anoint"] = rng.choice(an_pool[:15])

    alloc: set[str] = set()
    if is_ci:
        p_ci = prog.path_within_allowed(alloc | {root}, "56349", allowed, adj, include_src=False)
        if p_ci and len(p_ci) <= budget - 20:
            alloc.update(p_ci)

    # Randomized socket routing from Monk Start (no mandatory socket IDs)
    if target_sockets > 0:
        reachable_socks = [n for n in sorted(V10.JEWEL_NODES, key=int) if n in adj and ctx["hop"].get(n, 999) <= 20]
        for _ in range(target_sockets):
            best_sp: list[str] | None = None
            best_sk = 1e9
            for sn in reachable_socks:
                if sn in alloc:
                    continue
                p = prog.path_within_allowed(alloc | {root}, sn, allowed, adj, include_src=False)
                if not p or len(alloc) + len(p) > budget - 18:
                    continue
                full = alloc | set(p) | {root}
                if sum(1 for u in full for v in adj.get(u, ()) if v in full and int(u) < int(v)) != len(full) - 1:
                    continue
                sk = len(p) + rng.uniform(0.0, 4.5)
                if sk < best_sk:
                    best_sk = sk
                    best_sp = p
            if best_sp is None:
                break
            alloc.update(best_sp)

    floor_v = float(inv_sim.POOL_FLOORS[tier])
    ehp_floor_v = float(inv_sim.SIM_EHP_FLOORS[tier])
    base_h = ctx["base_heur"]
    def_h = ctx["def_heur"]
    cands_all = [n for n in ctx["steiner_cands"] if n in adj]
    es_set = set(ctx["steiner_es"])
    if tier in ("early", "mid"):
        # Avoid accidentally stuffing 5+ sockets onto tight-budget tiers
        cands_all = [n for n in cands_all if n not in V10.JEWEL_NODES]

    def _obj(nset: set[str]) -> tuple[float, float]:
        sl = sorted(nset, key=int)
        r_try = dict(
            rec,
            jewel_base_nodes=sl,
            nodes=sl,
            disconnected_nodes=[],
            jewel_loadout=[inv_sim.serialize_jewel(j) for j in inv_opt._dynamic_baseline_jewels(tier, sl)],
        )
        res = inv_opt._eval_endgame_record_on_tmap(r_try, tier, None, detailed=False, skip_diagnostics=True)
        if res is None and r_try.get("extra_spirit_buff") not in (None, "none"):
            r_try["extra_spirit_buff"] = "none"
            r_try["precision_tier"] = 0
            res = inv_opt._eval_endgame_record_on_tmap(r_try, tier, None, detailed=False, skip_diagnostics=True)
        if res is None:
            return -1e9, 0.0
        pv = float(res["defenses"]["pool"])
        p_def = max(0.0, floor_v - pv)
        ehp_est = float(res["defenses"].get("pob_default_total_ehp_est", 0.0))
        e_def = max(0.0, ehp_floor_v - ehp_est) if ehp_floor_v > 0.0 else 0.0
        s_pen = 0.0 if (res.get("sustain") or {}).get("sustain_ok", False) else -35.0
        return float(res["score"]) - pool_pen * p_def - ehp_pen * e_def + s_pen, pv

    cur_v, cur_pool = _obj(alloc)
    s_adj = prog.as_sorted_adj(adj)
    while len(alloc) < budget:
        rem = budget - len(alloc)
        need_es = cur_pool < floor_v
        need_attr = cur_v <= -1e8 and len(alloc & V10.ATTR_NODES) < 30
        scored_paths: list[tuple[float, list[str]]] = []
        max_p = 14 if need_attr else 8
        hop_lim = min(rem, max_p)
        src_set = alloc | {root}
        bfs_prev, bfs_dist = prog.multi_source_shortest_paths_within(src_set, allowed, s_adj, max_hops=hop_lim)
        for tgt in cands_all:
            if tgt in alloc or tgt == root or tgt not in bfs_prev:
                continue
            d_t = bfs_dist[tgt]
            if d_t <= 0 or d_t > hop_lim:
                continue
            p = prog.extract_bfs_path(bfs_prev, tgt)
            p_set = set(p)
            # Adding simple path `p` to tree `src_set` stays a tree iff edges touching `p` in `src_set | p_set` == len(p).
            edge_cnt = 0
            for u in p_set:
                for v in s_adj.get(u, ()):
                    if v in src_set or v in p_set and u < v:
                        edge_cnt += 1
            if edge_cnt != len(p):
                continue
            if need_attr:
                n_a = sum(1 for x in p if x in V10.ATTR_NODES)
                hw = 100.0 * n_a + (sum(base_h.get(x, 0.0) for x in p) / len(p)) * 0.05
            else:
                hw = sum(
                    (def_h.get(x, 0.0) * 1.4 if need_es and tgt in es_set else base_h.get(x, 0.0)) for x in p
                ) / len(p)
            scored_paths.append((hw + rng.uniform(-1.5, 1.5), p))
        if not scored_paths:
            break
        scored_paths.sort(key=lambda x: -x[0])
        if need_attr:
            # Also consider pure attribute-highway jumps to reach gear attribute reqs (~25 attrs) fast
            pick_p = rng.choice(scored_paths[:4])[1] if temp >= 0.02 and len(scored_paths) >= 4 else scored_paths[0][1]
            alloc.update(pick_p)
            if len(alloc & V10.ATTR_NODES) >= 20:
                cur_v, cur_pool = _obj(alloc)
            continue
        if cur_v <= -1e8:
            cur_v, cur_pool = _obj(alloc)
        shortlist = scored_paths[:28]
        evals: list[tuple[float, list[str], float, float]] = []
        for _, p in shortlist:
            val, pv = _obj(alloc | set(p))
            if val <= -1e8:
                continue
            evals.append(((val - cur_v) / len(p), p, val, pv))
        if not evals:
            # Fallback to highest-heuristic path if all shortlist paths temporarily fail eval
            alloc.update(scored_paths[0][1])
            continue
        evals.sort(key=lambda x: -x[0])
        if temp < 0.02 or len(evals) == 1:
            chosen = evals[0]
        else:
            top_k = evals[:3]
            best_g = top_k[0][0]
            scale = max(0.5, temp * max(1.0, abs(best_g)))
            wts = [math.exp(max(-20.0, (e[0] - best_g) / scale)) for e in top_k]
            chosen = rng.choices(top_k, weights=wts, k=1)[0]
        alloc.update(chosen[1])
        cur_v, cur_pool = chosen[2], chosen[3]

    comb_w = {n: base_h.get(n, 0.0) + 0.5 * def_h.get(n, 0.0) for n in adj if n != root}
    ns = repair_clean_tree(
        sorted(alloc, key=int),
        budget,
        root=root,
        adj=adj,
        attr_nodes=V10.ATTR_NODES,
        jewel_nodes=V10.JEWEL_NODES,
        bloat_fn=inv_opt.audit_attribute_node_bloat,
        node_weight=comb_w,
    )
    if ns is None or len(ns) != budget:
        return None
    ns_list = sorted(ns, key=int)
    rec["jewel_base_nodes"] = ns_list
    rec["nodes"] = ns_list
    rec["jewel_loadout"] = [inv_sim.serialize_jewel(j) for j in inv_opt._dynamic_baseline_jewels(tier, ns_list)]
    s, rec = _eval_or_spirit_fallback(None, stage_idx, tier, rec, full=False)
    if s is None:
        return None
    rk = _rank_key(s)
    sval = rk[2] if rk[0] else (rk[1] * 10.0 + rk[2] * 0.1 - 1000.0)
    loadout_cfg = {
        k: rec[k]
        for k in (
            "gear_suffix_profile",
            "rune_profile",
            "weapon_base",
            "oh_weapon_base",
            "ring_polcirkeln",
            "extra_spirit_buff",
            "precision_tier",
            *_MONK_OPEN_LOADOUT_KEYS,
        )
        if k in rec
    }
    return (
        sval,
        rk,
        tag,
        100000 + rep,
        ns_list,
        rec["asc_key"],
        rec["herald_mode"],
        rec["clear_skill_mode"],
        loadout_cfg,
    )


def _coverage_probe_worker(job: tuple) -> dict[str, Any] | None:
    """Run one full-sim evaluation on a distinct screened tree for honest notable/keystone coverage."""
    tier, stage_idx, ns_list, tag, asc_key, herald, cache_path = job
    ctx = _init_context(Path(cache_path) if cache_path else None)
    asc_pool = inv_opt.get_monk_ascendancies(include_all_monk=True)
    asc_map = {a["key"]: a for a in asc_pool}
    asc_entry = asc_map.get(asc_key, asc_pool[0])
    rec = _fresh_endgame_record(ctx, tier, ns_list, asc_entry, herald, random.Random(0))
    nots, kss = _reachable_sets(INV_END_BUDGETS[tier], ctx)
    cov = CoverageTracker(nots, kss, ctx["node_names"])
    with EvalCache(Path(cache_path) if cache_path else None) as cache:
        _eval_cached(cache, stage_idx, tier, rec, full=True, cov=cov, archetype=f"probe:{tag}")
    return cov.to_dict()


def _polish_endgame_worker(job: tuple) -> dict[str, Any]:
    if len(job) >= 13:
        (
            start_idx,
            tier,
            stage_idx,
            init_nodes,
            tag,
            rep,
            asc_key,
            herald,
            clear_mode,
            seed,
            cache_path,
            lns_rounds,
            init_cfg,
        ) = job[:13]
    else:
        start_idx, tier, stage_idx, init_nodes, tag, rep, asc_key, herald, clear_mode, seed, cache_path, lns_rounds = (
            job
        )
        init_cfg = None
    t0 = time.perf_counter()
    ctx = _init_context(Path(cache_path) if cache_path else None)
    bgt = INV_END_BUDGETS[tier]
    binfo = ctx["base"][stage_idx]
    shipped_set = set(binfo["nodes"])
    init_set = set(init_nodes)
    nots, kss = _reachable_sets(bgt, ctx)
    cov = CoverageTracker(nots, kss, ctx["node_names"])
    rng = random.Random(seed)
    asc_pool = inv_opt.get_monk_ascendancies(include_all_monk=True)
    asc_map = {a["key"]: a for a in asc_pool}
    asc_entry = asc_map.get(asc_key, asc_pool[0])

    rec = _fresh_endgame_record(ctx, tier, init_nodes, asc_entry, herald, random.Random(0))
    ship_tpl = ctx["pack"][tier]
    for k in ("gear_suffix_profile", "rune_profile", "weapon_base", "extra_spirit_buff"):
        if k in ship_tpl:
            rec[k] = ship_tpl[k]
    if isinstance(init_cfg, Mapping):
        for k, v in init_cfg.items():
            if v is not None:
                rec[k] = v
    rec["clear_skill_mode"] = clear_mode

    def set_tree(r: dict, ns: set[str], *, re_jewel: bool = True) -> dict:
        out = dict(r)
        sl = sorted(ns, key=int)
        old_socks = {n for n in r["jewel_base_nodes"] if n in V10.JEWEL_NODES}
        new_socks = {n for n in ns if n in V10.JEWEL_NODES}
        out["jewel_base_nodes"] = sl
        out["disconnected_nodes"] = [] if re_jewel else list(r.get("disconnected_nodes") or ())
        out["nodes"] = sorted(ns | set(out["disconnected_nodes"]), key=int)
        if re_jewel and old_socks != new_socks:
            kept = [j for j in r["jewel_loadout"] if str(j.get("socket_nid")) in new_socks]
            kept_s = {str(j.get("socket_nid")) for j in kept}
            for sn in sorted(new_socks - kept_s, key=int):
                kept.append(inv_sim.serialize_jewel(inv_opt._baseline_rare_jewel(tier, sn)))
            out["jewel_loadout"] = kept
        return out

    with EvalCache(Path(cache_path) if cache_path else None) as cache:
        cur_s, rec = _eval_or_spirit_fallback(cache, stage_idx, tier, rec, full=False, cov=cov, archetype=tag)
        cur_k = _rank_key(cur_s)

        # Quick cached ascendancy pre-screen across the policy-aware Monk pool + herald sweep
        def _polish_asc_eval(tr: dict) -> dict[str, Any] | None:
            nonlocal rec, cur_s, cur_k
            sr, tr_eff = _eval_or_spirit_fallback(cache, stage_idx, tier, tr, full=False, cov=cov, archetype=tag)
            if _rank_key(sr) > cur_k:
                rec, cur_s, cur_k = tr_eff, sr, _rank_key(sr)
            return sr

        finalist_ascs = inv_opt.prescreen_polish_ascendancies(
            rec,
            tier,
            asc_pool,
            _polish_asc_eval,
            top_overall=6,
            top_per_class=2,
            rank_fn=_rank_key,
            try_open_options=True,
        )
        for hm in inv_opt._herald_modes_for_asc(rec.get("asc_nodes"), rec.get("asc_overrides")):
            tr = dict(rec, herald_mode=hm)
            sr, tr = _eval_or_spirit_fallback(cache, stage_idx, tier, tr, full=False, cov=cov, archetype=tag)
            if _rank_key(sr) > cur_k:
                rec, cur_s, cur_k = tr, sr, _rank_key(sr)

        # Step 1: Deep branch-exchange + large-neighborhood climb (sockets unlocked, tier-aware socket bonus!)
        sock_cap_w = {"early": 18.0, "mid": 28.0, "late": 55.0, "chase": 65.0}[tier]
        tier_base_h = {n: (sock_cap_w if n in V10.JEWEL_NODES else v) for n, v in ctx["base_heur"].items()}
        stalls = 0
        for rnd in range(lns_rounds):
            cur_ns = set(rec["jewel_base_nodes"])
            need_def = cur_s is None or (not cur_s.get("pool_ok", False)) or (not cur_s.get("ehp_ok", False))
            need_mana = cur_s is not None and (not cur_s.get("sust_ok", False))
            base_w = ctx["def_heur"] if need_def else (ctx["mana_heur"] if need_mana else tier_base_h)
            if rnd % 3 == 2:
                # Large-neighborhood whole-branch/cluster replacement
                cands = large_neighborhood_moves(
                    cur_ns,
                    root=ctx["root"],
                    adj=ctx["adj"],
                    targets=ctx["targets"],
                    attr_nodes=V10.ATTR_NODES,
                    node_weight=base_w,
                    protected=set(),
                    rng=rng,
                    max_hops=14,
                    width=12,
                    limit=45,
                )
            else:
                w_use = (
                    base_w
                    if rnd % 3 == 0
                    else {n: base_w[n] * rng.uniform(0.7, 1.3) + rng.gauss(0.0, 3.0) for n in base_w}
                )
                cands = ranked_branch_exchanges(
                    cur_ns,
                    root=ctx["root"],
                    adj=ctx["adj"],
                    targets=ctx["targets"],
                    node_weight=w_use,
                    protected=set(),
                    max_hops=12,
                    width=10,
                    limit=60,
                    rng=rng,
                    clean_fn=lambda cs: not any(inv_opt.audit_attribute_node_bloat(cs)),
                )
            improved = False
            best_tr, best_s, best_k = rec, cur_s, cur_k
            for cs in cands:
                if (
                    len(cs) != bgt
                    or not prog.verify_connected(cs, ctx["root"], ctx["adj"])
                    or any(inv_opt.audit_attribute_node_bloat(cs))
                ):
                    continue
                tr = set_tree(rec, cs, re_jewel=True)
                sr, tr = _eval_or_spirit_fallback(cache, stage_idx, tier, tr, full=False, cov=cov, archetype=tag)
                kk = _rank_key(sr)
                if kk > best_k:
                    best_tr, best_s, best_k = tr, sr, kk
                    improved = True
            if improved:
                rec, cur_s, cur_k = best_tr, best_s, best_k
                stalls = 0
            else:
                stalls += 1
                if stalls >= 3:
                    break

        # Step 2: Joint loadout sweep (all Phase B dimensions: clear mode, herald, extra spirit, asc, suffixes, runes, weapon, supports, anoint)
        for cm in ("blade_of_night", "shadow_assault"):
            if cm == rec.get("clear_skill_mode"):
                continue
            tr = dict(rec, clear_skill_mode=cm)
            sr = _eval_cached(cache, stage_idx, tier, tr, full=False, cov=cov, archetype=tag)
            if sr is None:
                continue
            # Never switch to shadow_assault clear if it loses or fails the Herald trigger gate while unqualified
            if cm == "shadow_assault" and not sr["ok"] and not sr["her_ok"]:
                continue
            if _rank_key(sr) > cur_k and _check_budget_ok(tier, tr):
                rec, cur_s, cur_k = tr, sr, _rank_key(sr)

        # Step 2 ascendancy re-check over top pre-screened finalists (reusing prescreen_polish_ascendancies shortlist)
        cur_ak = str(rec.get("asc_key") or rec.get("ascendancy_key") or "")
        step2_ascs = list(finalist_ascs) if finalist_ascs else list(asc_pool)
        if cur_ak and cur_ak in asc_map and all(a["key"] != cur_ak for a in step2_ascs):
            step2_ascs.insert(0, asc_map[cur_ak])
        for a in step2_ascs:
            tr = dict(rec)
            inv_opt.apply_ascendancy_to_record(
                tr, a["key"], a["asc_overrides"], asc_nodes=a.get("asc_nodes"), ascendancy=a.get("ascendancy")
            )
            tr["asc_key"] = a["key"]
            sr, tr = _eval_or_spirit_fallback(cache, stage_idx, tier, tr, full=False, cov=cov, archetype=tag)
            if sr is not None:
                best_a_tr, best_a_sr, best_a_k = tr, sr, _rank_key(sr)
                for opt_patch in inv_opt._iter_monk_open_option_patches(best_a_tr, class_only=True):
                    tr_o = dict(best_a_tr, **opt_patch)
                    sr_o, tr_o = _eval_or_spirit_fallback(
                        cache, stage_idx, tier, tr_o, full=False, cov=cov, archetype=tag
                    )
                    if _rank_key(sr_o) > best_a_k and _check_budget_ok(tier, tr_o):
                        best_a_tr, best_a_sr, best_a_k = tr_o, sr_o, _rank_key(sr_o)
                if best_a_k > cur_k:
                    rec, cur_s, cur_k = best_a_tr, best_a_sr, best_a_k

        for hm in inv_opt._herald_modes_for_asc(rec.get("asc_nodes"), rec.get("asc_overrides")):
            tr = dict(rec, herald_mode=hm)
            sr, tr = _eval_or_spirit_fallback(cache, stage_idx, tier, tr, full=False, cov=cov, archetype=tag)
            if _rank_key(sr) > cur_k and _check_budget_ok(tier, tr):
                rec, cur_s, cur_k = tr, sr, _rank_key(sr)

        for xb in ("none", "elemental_conflux", "attrition"):
            tr = dict(rec, extra_spirit_buff=xb)
            sr = _eval_cached(cache, stage_idx, tier, tr, full=False, cov=cov, archetype=tag)
            if _rank_key(sr) > cur_k and _check_budget_ok(tier, tr):
                rec, cur_s, cur_k = tr, sr, _rank_key(sr)

        for sp in inv_opt.CANDIDATE_GEAR_SUFFIX_PROFILES:
            tr = dict(rec, gear_suffix_profile=sp)
            sr = _eval_cached(cache, stage_idx, tier, tr, full=False, cov=cov, archetype=tag)
            if _rank_key(sr) > cur_k and _check_budget_ok(tier, tr):
                rec, cur_s, cur_k = tr, sr, _rank_key(sr)

        for rp in inv_opt.CANDIDATE_RUNE_PROFILES:
            tr = dict(rec, rune_profile=rp)
            sr = _eval_cached(cache, stage_idx, tier, tr, full=False, cov=cov, archetype=tag)
            if _rank_key(sr) > cur_k and _check_budget_ok(tier, tr):
                rec, cur_s, cur_k = tr, sr, _rank_key(sr)

        for wb in inv_opt.CANDIDATE_WEAPON_BASES:
            tr = dict(rec, weapon_base=wb)
            sr, tr = _eval_or_spirit_fallback(cache, stage_idx, tier, tr, full=False, cov=cov, archetype=tag)
            if _rank_key(sr) > cur_k and _check_budget_ok(tier, tr):
                rec, cur_s, cur_k = tr, sr, _rank_key(sr)

        for oh_wb in (None, *inv_opt.CANDIDATE_WEAPON_BASES):
            if oh_wb == rec.get("oh_weapon_base"):
                continue
            tr = dict(rec, oh_weapon_base=oh_wb)
            sr, tr = _eval_or_spirit_fallback(cache, stage_idx, tier, tr, full=False, cov=cov, archetype=tag)
            if _rank_key(sr) > cur_k and _check_budget_ok(tier, tr):
                rec, cur_s, cur_k = tr, sr, _rank_key(sr)

        if str(rec.get("herald_mode") or "").lower() == "ice":
            for pol in (False, True):
                if pol == bool(rec.get("ring_polcirkeln", False)):
                    continue
                tr = dict(rec, ring_polcirkeln=pol)
                sr, tr = _eval_or_spirit_fallback(cache, stage_idx, tier, tr, full=False, cov=cov, archetype=tag)
                if _rank_key(sr) > cur_k and _check_budget_ok(tier, tr):
                    rec, cur_s, cur_k = tr, sr, _rank_key(sr)

        for am in ("solar", "amber") if tier == "early" else ("solar", "amber", "hinekora"):
            if am == rec.get("amulet_mode"):
                continue
            tr = dict(rec, amulet_mode=am, use_solar=(am == "solar"))
            sr = _eval_cached(cache, stage_idx, tier, tr, full=False, cov=cov, archetype=tag)
            if _rank_key(sr) > cur_k and _check_budget_ok(tier, tr):
                rec, cur_s, cur_k = tr, sr, _rank_key(sr)

        # New Monk open-ascendancy option sweep (Coward's Legacy, Despair, Fists preset, Jagged Edge, Lucid Flame, Threads of Chaos)
        for opt_patch in inv_opt._iter_monk_open_option_patches(rec):
            tr = dict(rec, **opt_patch)
            sr, tr = _eval_or_spirit_fallback(cache, stage_idx, tier, tr, full=False, cov=cov, archetype=tag)
            if _rank_key(sr) > cur_k and _check_budget_ok(tier, tr):
                rec, cur_s, cur_k = tr, sr, _rank_key(sr)

        # Shadow Assault single-support swap sweep (from SA_SUPPORT_CATALOG for this tier)
        cur_sa = list(rec.get("supports_list") or ())
        if cur_sa:
            sa_pool = [
                nm
                for nm, spec in inv_sim.SA_SUPPORT_CATALOG.items()
                if tier in spec.get("tiers", ()) and nm not in cur_sa
            ]
            for pos in range(len(cur_sa)):
                for cand_sup in sa_pool:
                    trial_links = list(cur_sa)
                    trial_links[pos] = cand_sup
                    try:
                        inv_sim.build_sa_support_profile(trial_links, tier=tier)
                        skey = inv_sim.canonical_sa_support_key(trial_links, tier=tier)
                    except ValueError:
                        continue
                    tr = dict(rec, supports_list=trial_links, sa_supports_override=trial_links, supports=skey)
                    sr = _eval_cached(cache, stage_idx, tier, tr, full=False, cov=cov, archetype=tag)
                    if _rank_key(sr) > cur_k and _check_budget_ok(tier, tr):
                        rec, cur_s, cur_k = tr, sr, _rank_key(sr)
                        cur_sa = trial_links
                        sa_pool = [
                            nm
                            for nm, spec in inv_sim.SA_SUPPORT_CATALOG.items()
                            if tier in spec.get("tiers", ()) and nm not in cur_sa
                        ]

        # Blade of Night single-support swap sweep (helps reach Herald trigger gate on fresh trees)
        cur_bon = list(rec.get("bon_supports") or ())
        if cur_bon and hasattr(inv_sim, "BON_SUPPORT_CATALOG"):
            bon_pool = [
                nm
                for nm, spec in inv_sim.BON_SUPPORT_CATALOG.items()
                if tier in spec.get("tiers", ()) and nm not in cur_bon
            ]
            for pos in range(len(cur_bon)):
                for cand_sup in bon_pool[:16]:
                    trial_links = list(cur_bon)
                    trial_links[pos] = cand_sup
                    try:
                        inv_sim.build_bon_support_profile(trial_links, tier=tier)
                    except ValueError:
                        continue
                    tr = dict(rec, bon_supports=trial_links, bon_supports_override=trial_links)
                    sr = _eval_cached(cache, stage_idx, tier, tr, full=False, cov=cov, archetype=tag)
                    if _rank_key(sr) > cur_k and _check_budget_ok(tier, tr):
                        rec, cur_s, cur_k = tr, sr, _rank_key(sr)
                        cur_bon = trial_links
                        bon_pool = [
                            nm
                            for nm, spec in inv_sim.BON_SUPPORT_CATALOG.items()
                            if tier in spec.get("tiers", ()) and nm not in cur_bon
                        ]

        # Ranked affordable amulet anoint sweep (all curated + top affordable anointable notables)
        cur_an = rec.get("amulet_anoint")
        for an in ctx["anoint_pool_by_tier"][tier]:
            if an == cur_an:
                continue
            tr = dict(rec, amulet_anoint=an)
            sr = _eval_cached(cache, stage_idx, tier, tr, full=False, cov=cov, archetype=tag)
            if _rank_key(sr) > cur_k and _check_budget_ok(tier, tr):
                rec, cur_s, cur_k = tr, sr, _rank_key(sr)

        # Step 3: Full 9-family jewel optimization (dynamically budget-aware!)
        socks = sorted({n for n in rec["jewel_base_nodes"] if n in V10.JEWEL_NODES}, key=int)
        if socks:
            try:
                cur_b_ok, _, cap_d = _budget_audit(tier, rec)
                sub_cap = inv_opt.WHOLE_BUILD_JEWEL_SUBBUDGET_DIV.get(tier)
                if tier != "chase" and cap_d > 0.0:
                    no_jw_ok, no_jw_d, _ = _budget_audit(tier, dict(rec, jewel_loadout=[]))
                    if not no_jw_ok and no_jw_d >= 999.0:
                        rec["_jewel_budget_note"] = "jewel_less_eval_failed_using_tier_subbudget"
                        eff_cap = sub_cap
                    else:
                        rem_d = max(0.0, cap_d - no_jw_d - 0.01)
                        eff_cap = rem_d if sub_cap is None else min(float(sub_cap), rem_d)
                else:
                    eff_cap = sub_cap
                jw_res = inv_opt.optimize_invoker_jewels(
                    tier,
                    rec["jewel_base_nodes"],
                    variant_key=rec.get("variant"),
                    sup_key=rec.get("supports"),
                    amulet_anoint=rec.get("amulet_anoint"),
                    top_per_socket=4,
                    top_joint_full_verify=6,
                    asc_overrides=rec.get("asc_overrides"),
                    karui_lesson=str(rec.get("karui_lesson") or ctx["lesson"]),
                    weapon_base=rec.get("weapon_base"),
                    weapon_style=rec.get("weapon_style"),
                    amulet_mode=rec.get("amulet_mode"),
                    gear_suffix_profile=rec.get("gear_suffix_profile", "balanced"),
                    sa_supports_override=rec.get("supports_list"),
                    bon_supports_override=rec.get("bon_supports"),
                    utility_supports=rec.get("utility_supports"),
                    herald_mode=rec.get("herald_mode", "ice"),
                    precision_tier=int(rec.get("precision_tier") or 0),
                    rune_profile=rec.get("rune_profile", "default"),
                    extra_spirit_buff=rec.get("extra_spirit_buff", "none"),
                    use_lavianga=rec.get("use_lavianga"),
                    clear_skill_mode=rec.get("clear_skill_mode", "blade_of_night"),
                    max_jewel_total_div=eff_cap,
                )
                if isinstance(jw_res, dict) and jw_res.get("jewel_loadout") is not None:
                    tr = dict(rec)
                    tr["jewel_loadout"] = [
                        j if isinstance(j, dict) else inv_sim.serialize_jewel(j) for j in jw_res["jewel_loadout"]
                    ]
                    tr["disconnected_nodes"] = sorted(set(jw_res.get("disconnected_nodes") or ()), key=int)
                    if jw_res.get("trimmed_base_nodes"):
                        tr["jewel_base_nodes"] = sorted(set(jw_res["trimmed_base_nodes"]), key=int)
                    tr["nodes"] = sorted(set(tr["jewel_base_nodes"]) | set(tr["disconnected_nodes"]), key=int)
                    sr = _eval_cached(cache, stage_idx, tier, tr, full=False, cov=cov, archetype=tag)
                    tr_b_ok = _check_budget_ok(tier, tr)
                    if (tr_b_ok and not cur_b_ok and sr is not None) or (tr_b_ok and _rank_key(sr) > cur_k):
                        rec, cur_s, cur_k = tr, sr, _rank_key(sr)
            except _EVAL_ERRS as exc:
                rec["_jewel_err"] = f"{type(exc).__name__}: {exc}"

        # Step 4: Final local polish keeping filled sockets fixed + guard disconnected/anoint collisions
        filled_socks = {str(j.get("socket_nid")) for j in rec["jewel_loadout"] if j.get("socket_nid")}
        disc_set = {str(n) for n in (rec.get("disconnected_nodes") or ())}
        anoint_name = str(rec.get("amulet_anoint") or "").strip().lower()
        anoint_nids = (
            {str(nid) for nid, nd in V10.RAW_NODES.items() if str(nd.get("name") or "").strip().lower() == anoint_name}
            if anoint_name
            else set()
        )
        forbid_step4 = disc_set | anoint_nids
        for _ in range(5):
            cur_ns = set(rec["jewel_base_nodes"])
            cands = ranked_branch_exchanges(
                cur_ns,
                root=ctx["root"],
                adj=ctx["adj"],
                targets=ctx["targets"],
                node_weight=ctx["base_heur"],
                protected=filled_socks,
                max_hops=10,
                width=10,
                limit=50,
                rng=rng,
                clean_fn=lambda cs: not (cs & forbid_step4) and not any(inv_opt.audit_attribute_node_bloat(cs)),
            )
            improved = False
            best_tr, best_s, best_k = rec, cur_s, cur_k
            for cs in cands:
                if (
                    len(cs) != len(cur_ns)
                    or (cs & forbid_step4)
                    or not prog.verify_connected(cs, ctx["root"], ctx["adj"])
                    or any(inv_opt.audit_attribute_node_bloat(cs))
                ):
                    continue
                tr = set_tree(rec, cs, re_jewel=False)
                sr = _eval_cached(cache, stage_idx, tier, tr, full=False, cov=cov, archetype=tag)
                kk = _rank_key(sr)
                if kk > best_k:
                    best_tr, best_s, best_k = tr, sr, kk
                    improved = True
            if improved:
                rec, cur_s, cur_k = best_tr, best_s, best_k
            else:
                break

        # Step 5: Exact full-sim verification (detailed=True, skip_diagnostics=True, bit-identical to detailed=True!)
        full_s = _eval_cached(cache, stage_idx, tier, rec, full=True, cov=cov, archetype=tag)
        # Budget repair if still over budget on non-chase tier (drop runes/anoint/excess jewels)
        if tier != "chase" and full_s is not None:
            b_ok, _, cap_d = _budget_audit(tier, rec)
            if not b_ok and cap_d > 0.0:
                if rec.get("rune_profile") != "budget_ele":
                    tr = dict(rec, rune_profile="budget_ele")
                    if _check_budget_ok(tier, tr):
                        sr = _eval_cached(cache, stage_idx, tier, tr, full=True, cov=cov, archetype=tag)
                        if sr is not None:
                            rec, full_s, b_ok = tr, sr, True
                # Downgrade expensive jewels to cheap baseline rares first; avoid empty sockets or < budget trees
                if not b_ok and rec.get("jewel_loadout"):
                    for ji in range(len(rec["jewel_loadout"]) - 1, -1, -1):
                        jws_new = list(rec["jewel_loadout"])
                        sn = str(jws_new[ji].get("socket_nid") or "")
                        if not sn:
                            continue
                        base_j = inv_sim.serialize_jewel(inv_opt._baseline_rare_jewel(tier, sn))
                        jws_new[ji] = base_j
                        base_ns = set(rec["jewel_base_nodes"])
                        if len(base_ns) < bgt:
                            repaired_ns = repair_clean_tree(
                                base_ns,
                                bgt,
                                root=ctx["root"],
                                adj=ctx["adj"],
                                attr_nodes=V10.ATTR_NODES,
                                jewel_nodes=V10.JEWEL_NODES,
                                bloat_fn=inv_opt.audit_attribute_node_bloat,
                                node_weight=ctx["base_heur"],
                                forbid_jewels=True,
                            )
                            if repaired_ns is not None:
                                base_ns = repaired_ns
                        if len(base_ns) != bgt:
                            continue
                        tr = dict(
                            rec,
                            jewel_loadout=jws_new,
                            jewel_base_nodes=sorted(base_ns, key=int),
                            disconnected_nodes=[],
                            nodes=sorted(base_ns, key=int),
                        )
                        sr = _eval_cached(cache, stage_idx, tier, tr, full=True, cov=cov, archetype=tag)
                        if sr is not None:
                            rec, full_s = tr, sr
                            b_ok = _check_budget_ok(tier, rec)
                            if b_ok:
                                break
                while not b_ok and rec.get("jewel_loadout"):
                    # Drop last jewel AND swap its now-empty socket for a connected non-attr/non-jewel passive
                    dropped = rec["jewel_loadout"][-1]
                    drop_sn = str(dropped.get("socket_nid") or "")
                    rem_ns = set(rec["jewel_base_nodes"])
                    if drop_sn in rem_ns and prog.verify_connected(rem_ns - {drop_sn}, ctx["root"], ctx["adj"]):
                        rem_ns = rem_ns - {drop_sn}
                    refilled = repair_clean_tree(
                        rem_ns,
                        bgt,
                        root=ctx["root"],
                        adj=ctx["adj"],
                        attr_nodes=V10.ATTR_NODES,
                        jewel_nodes=V10.JEWEL_NODES,
                        bloat_fn=inv_opt.audit_attribute_node_bloat,
                        node_weight=ctx["base_heur"],
                        forbid_jewels=True,
                    )
                    if refilled is None or (drop_sn in refilled):
                        break
                    tr = dict(
                        rec,
                        jewel_loadout=list(rec["jewel_loadout"][:-1]),
                        jewel_base_nodes=sorted(refilled, key=int),
                        disconnected_nodes=[],
                        nodes=sorted(refilled, key=int),
                    )
                    sr = _eval_cached(cache, stage_idx, tier, tr, full=True, cov=cov, archetype=tag)
                    if sr is None:
                        break
                    rec, full_s = tr, sr
                    b_ok = _check_budget_ok(tier, rec)

        # Record alternate loadout full-sim probes on top tree for honest Phase B dimension coverage
        _alt_hms = [h for h in inv_opt._herald_modes_for_asc(rec.get("asc_nodes")) if h != "none"]
        for alt_hm in _alt_hms:
            if alt_hm != rec.get("herald_mode"):
                tr = dict(rec, herald_mode=alt_hm)
                sr, tr = _eval_or_spirit_fallback(cache, stage_idx, tier, tr, full=True, cov=cov, archetype=tag)
                if _rank_key(sr) > _rank_key(full_s) and _check_budget_ok(tier, tr):
                    rec, full_s = tr, sr
        alt_cm = "shadow_assault" if rec.get("clear_skill_mode") == "blade_of_night" else "blade_of_night"
        tr_cm = dict(rec, clear_skill_mode=alt_cm)
        sr_cm = _eval_cached(cache, stage_idx, tier, tr_cm, full=True, cov=cov, archetype=tag)
        if (
            sr_cm is not None
            and not (alt_cm == "shadow_assault" and not sr_cm["ok"] and not sr_cm["her_ok"])
            and _rank_key(sr_cm) > _rank_key(full_s)
            and _check_budget_ok(tier, tr_cm)
        ):
            rec, full_s = tr_cm, sr_cm
        alt_am = "amber" if rec.get("amulet_mode") != "amber" else "solar"
        tr_am = dict(rec, amulet_mode=alt_am, use_solar=(alt_am == "solar"))
        sr_am = _eval_cached(cache, stage_idx, tier, tr_am, full=True, cov=cov, archetype=tag)
        if _rank_key(sr_am) > _rank_key(full_s) and _check_budget_ok(tier, tr_am):
            rec, full_s = tr_am, sr_am

        # Evaluate finalist under the same 10-stage travel-map constraint as the shipped incumbent,
        # and use that planned travel-map replay for qualification, budget verification, and ranking.
        unplanned_score: float | None = round(float(full_s["score"]), 4) if full_s is not None else None
        travel_map_planned = False
        travel_map_score: float | None = None
        tm_fin: dict[str, str] | None = None
        if full_s is not None:
            try:
                tmp_pack = dict(ctx["pack"])
                tmp_pack[tier] = dict(rec)
                tm_all = inv_b.plan_10stage_travel_maps_for_results(tmp_pack)
                tm_fin = tm_all.get(stage_idx)
                if tm_fin is not None:
                    tm_s = _eval_cached(cache, stage_idx, tier, rec, full=True, tmap=tm_fin)
                    if tm_s is not None:
                        travel_map_planned = True
                        travel_map_score = round(float(tm_s["score"]), 4)
                        full_s = tm_s
                        rec = dict(rec, travel_map=dict(tm_fin))
            except _EVAL_ERRS as exc:
                _LOG.debug("Finalist travel map planning skipped: %s", exc)
            except AssertionError as exc:
                _LOG.warning("Finalist travel map planning skipped due to assertion: %s", exc)

        if travel_map_planned and full_s is not None:
            budget_ok, total_div, cap_div = _budget_audit(tier, rec, tmap=tm_fin)
            qualified = bool(full_s["ok"] and budget_ok)
        else:
            budget_ok, total_div, cap_div = _budget_audit(tier, rec) if full_s is not None else (False, 999.0, 0.0)
            qualified = False

    final_set = set(rec["jewel_base_nodes"])
    score = float(full_s["score"]) if full_s else -1.0
    boss_dps = float(full_s["boss"]) if full_s else 0.0
    clear_dps = float(full_s["clear"]) if full_s else 0.0
    dmg_ratio = (
        invoker_dmg_equiv_ratio(
            stage_idx,
            binfo["score"],
            binfo["boss_dps"],
            binfo["clear_dps"],
            score,
            clear_mult_qol=binfo["clear_mult_qol"],
        )
        if qualified
        else 0.0
    )
    return {
        "start_idx": start_idx,
        "rep": rep,
        "tag": tag,
        "tier": tier,
        "qualified": qualified,
        "budget_ok": budget_ok,
        "total_div": round(total_div, 3),
        "cap_div": round(cap_div, 3),
        "gates": ({k: bool(full_s[k]) for k in ("ok", "pool_ok", "ehp_ok", "sust_ok", "her_ok")} if full_s else None),
        "score": round(score, 4),
        "unplanned_score": unplanned_score,
        "travel_map_planned": travel_map_planned,
        "travel_map_score": travel_map_score,
        "travel_map_delta": (
            round(travel_map_score - unplanned_score, 4)
            if (travel_map_score is not None and unplanned_score is not None)
            else None
        ),
        "boss_dps": round(boss_dps, 1),
        "clear_dps": round(clear_dps, 1),
        "pool": int(full_s["pool"]) if full_s else 0,
        "dmg_equiv_pct": round(dmg_ratio * 100.0, 2),
        "init_sym_diff": len(init_set ^ shipped_set),
        "final_sym_diff": len(final_set ^ shipped_set),
        "n_jewels": len(rec["jewel_loadout"]),
        "herald": rec["herald_mode"],
        "extra_spirit_buff": rec.get("extra_spirit_buff"),
        "clear_mode": rec.get("clear_skill_mode"),
        "amulet_mode": rec.get("amulet_mode"),
        "asc_key": rec.get("asc_key"),
        "defense_type": _defense_label(final_set, rec),
        "weapon_base": rec.get("weapon_base"),
        "rune_profile": rec.get("rune_profile"),
        "gear_suffix_profile": rec.get("gear_suffix_profile"),
        "amulet_anoint": rec.get("amulet_anoint"),
        "elapsed_s": round(time.perf_counter() - t0, 1),
        "nodes": sorted(final_set, key=int),
        "coverage": cov.to_dict(),
        "record": rec if (qualified and score > binfo["score"] - 15.0) else None,
    }


def search_invoker_endgame_tier(
    tier: str,
    *,
    workers: int,
    n_starts: int,
    screen_reps: int,
    lns_rounds: int,
    seed: int,
    cache_path: Path,
    checkpoint_path: Path,
    resume: bool,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    stage_idx = 7 + TIERS.index(tier)
    ctx = _init_context(cache_path)
    bgt = INV_END_BUDGETS[tier]
    binfo = ctx["base"][stage_idx]
    nots, kss = _reachable_sets(bgt, ctx)
    cov = CoverageTracker(nots, kss, ctx["node_names"])

    run_cfg_digest = canonical_signature(
        {
            "b": "inv_end",
            "tier": tier,
            "n_starts": n_starts,
            "screen_reps": screen_reps,
            "lns_rounds": lns_rounds,
            "seed": seed,
            "inc_nodes": binfo["nodes"],
            "inc_score": round(float(binfo["score"]), 6),
        }
    )[:20]
    results: list[dict[str, Any]] = []
    done_idxs: set[int] = set()
    chosen_meta: list[list[Any]] | None = None
    if resume:
        ck = load_checkpoint(checkpoint_path, expected_run_config_digest=run_cfg_digest)
        if ck and ck.get("tier") == tier:
            results = list(ck.get("results") or ())
            done_idxs = {int(r["start_idx"]) for r in results}
            chosen_meta = ck.get("chosen_meta")
            if ck.get("coverage"):
                cov.merge(ck["coverage"])

    mp_ctx = mp.get_context("fork")
    if chosen_meta is None:
        raw = generate_fresh_trees(
            ctx["root"],
            ctx["adj"],
            ctx["feats"],
            V10.EFF_NODES,
            V10.ATTR_NODES,
            V10.JEWEL_NODES,
            (bgt,),
            seed=seed + 97 * stage_idx,
            reps=screen_reps,
            cache_dir=cache_path.parent,
            forbid_jewel_first=False,
        )
        seen: set[frozenset[str]] = set()
        jobs = []
        for rep, tag, st_list in raw:
            fs = frozenset(st_list[0])
            if fs in seen:
                continue
            seen.add(fs)
            jobs.append((rep, tag, tier, stage_idx, st_list[0], seed + 1009 * stage_idx + rep, str(cache_path)))
        with ProcessPoolExecutor(max_workers=workers, mp_context=mp_ctx) as ex:
            screened = [x for x in ex.map(_screen_worker, jobs, chunksize=8) if x is not None]
        cov.prescreen_evals += len(screened)

        # Also grow strictly unseeded randomized-temperature simulator-guided Steiner starts from Monk Start
        n_steiner = min(20, max(14, n_starts))
        s_jobs = [(i, tier, stage_idx, seed + 31337 * stage_idx + i, str(cache_path)) for i in range(n_steiner)]
        with ProcessPoolExecutor(max_workers=min(workers, len(s_jobs)), mp_context=mp_ctx) as ex:
            steiner_screened = [x for x in ex.map(_grow_unseeded_steiner_worker, s_jobs, chunksize=1) if x is not None]
        cov.prescreen_evals += len(steiner_screened)

        all_screened = steiner_screened + screened
        cands_div = [(x[0], x[2], frozenset(x[4]), x) for x in all_screened]
        chosen = select_diverse_starts(cands_div, k=n_starts, min_sym_diff=14, per_tag_quota=1)
        chosen_meta = [list(item[3]) for item in chosen]
        print(
            f"[INV {tier}] fresh={len(raw)} unique={len(jobs)} screened={len(screened)} steiner={len(steiner_screened)} qual_scr={sum(1 for x in all_screened if x[1][0] == 1)} chosen={len(chosen_meta)} ({time.perf_counter() - t0:.1f}s)",
            flush=True,
        )

        # Run a quick full-sim coverage sweep on up to 160 diverse screened trees covering unseen reachable notables
        probe_jobs = []
        seen_nots: set[str] = set()
        not_set = set(nots)
        rem_pool = list(screened)
        while rem_pool and len(probe_jobs) < 160:
            best_i = max(range(len(rem_pool)), key=lambda i: len((set(rem_pool[i][4]) & not_set) - seen_nots))
            gain = len((set(rem_pool[best_i][4]) & not_set) - seen_nots)
            if gain == 0:
                break
            item = rem_pool.pop(best_i)
            seen_nots.update(set(item[4]) & not_set)
            probe_jobs.append((tier, stage_idx, item[4], item[2], item[5], item[6], str(cache_path)))
        if probe_jobs:
            with ProcessPoolExecutor(max_workers=min(workers, len(probe_jobs)), mp_context=mp_ctx) as ex:
                for cdict in ex.map(_coverage_probe_worker, probe_jobs, chunksize=4):
                    if cdict:
                        cov.merge(cdict)
            print(
                f"  [INV {tier}] coverage_probe={len(probe_jobs)} full_sim_nots_seen={len(cov.notable_counts)}/{len(nots)}",
                flush=True,
            )

        save_checkpoint(
            checkpoint_path,
            {"tier": tier, "chosen_meta": chosen_meta, "results": results, "coverage": cov.to_dict()},
            run_config_digest=run_cfg_digest,
        )

    # Polish remaining independent starts
    pjobs = []
    for idx, m in enumerate(chosen_meta):
        if idx in done_idxs:
            continue
        _, _, tag, rep, ns_list, asc_key, herald, cm = m[:8]
        loadout_cfg = m[8] if len(m) >= 9 else None
        pjobs.append(
            (
                idx,
                tier,
                stage_idx,
                ns_list,
                tag,
                rep,
                asc_key,
                herald,
                cm,
                seed + 5003 * stage_idx + idx,
                str(cache_path),
                lns_rounds,
                loadout_cfg,
            )
        )

    if pjobs:
        with ProcessPoolExecutor(max_workers=min(workers, len(pjobs)), mp_context=mp_ctx) as ex:
            futs = [ex.submit(_polish_endgame_worker, pj) for pj in pjobs]
            for fut in as_completed(futs):
                r = fut.result()
                cdict = r.pop("coverage", None)
                if cdict:
                    cov.merge(cdict)
                results.append(r)
                if len(results) % 7 == 0 or len(results) == len(chosen_meta):
                    save_checkpoint(
                        checkpoint_path,
                        {"tier": tier, "chosen_meta": chosen_meta, "results": results, "coverage": cov.to_dict()},
                        run_config_digest=run_cfg_digest,
                    )
                    qn = [x for x in results if x["qualified"]]
                    bn = max((x["score"] for x in qn), default=0.0)
                    print(
                        f"  [INV {tier}] {len(results)}/{len(chosen_meta)} qual={len(qn)} best={bn:.4f} vs shipped={binfo['score']:.4f}",
                        flush=True,
                    )

    # Crossover between top distinct qualified independent finalists (ZERO shipped-tree parents!)
    qual_sorted = sorted([x for x in results if x["qualified"]], key=lambda x: -x["score"])
    if len(qual_sorted) >= 2 and not any(str(x.get("tag", "")).startswith("xover") for x in results):
        rng_x = random.Random(seed + 99991 * stage_idx)
        x_jobs = []
        top_parents = qual_sorted[: min(6, len(qual_sorted))]
        next_idx = len(chosen_meta)
        for i in range(len(top_parents)):
            for j in range(i + 1, len(top_parents)):
                pa, pb = set(top_parents[i]["nodes"]), set(top_parents[j]["nodes"])
                if len(pa ^ pb) < 10:
                    continue
                kids = crossover_trees(
                    pa,
                    pb,
                    root=ctx["root"],
                    adj=ctx["adj"],
                    attr_nodes=V10.ATTR_NODES,
                    targets=ctx["targets"],
                    budget=bgt,
                    node_weight=ctx["base_heur"],
                    rng=rng_x,
                    n_children=2,
                )
                for kd in kids:
                    x_jobs.append(
                        (
                            next_idx,
                            tier,
                            stage_idx,
                            sorted(kd, key=int),
                            "xover",
                            next_idx,
                            top_parents[i]["asc_key"],
                            top_parents[i]["herald"],
                            top_parents[i]["clear_mode"] or "blade_of_night",
                            seed + 77777 + next_idx,
                            str(cache_path),
                            max(6, lns_rounds // 2),
                            {
                                "gear_suffix_profile": top_parents[i].get("gear_suffix_profile"),
                                "rune_profile": top_parents[i].get("rune_profile"),
                                "weapon_base": top_parents[i].get("weapon_base"),
                                "extra_spirit_buff": top_parents[i].get("extra_spirit_buff"),
                            },
                        )
                    )
                    next_idx += 1
                if len(x_jobs) >= 8:
                    break
            if len(x_jobs) >= 8:
                break
        if x_jobs:
            with ProcessPoolExecutor(max_workers=min(workers, len(x_jobs)), mp_context=mp_ctx) as ex:
                for r in ex.map(_polish_endgame_worker, x_jobs, chunksize=1):
                    cdict = r.pop("coverage", None)
                    if cdict:
                        cov.merge(cdict)
                    results.append(r)
            save_checkpoint(
                checkpoint_path,
                {"tier": tier, "chosen_meta": chosen_meta, "results": results, "coverage": cov.to_dict()},
                run_config_digest=run_cfg_digest,
            )

    # Report distribution over independent fresh starts (excluding crossover from independent count, keeping all in best)
    indep_qual = sorted([x for x in results if x["qualified"] and x["tag"] != "xover"], key=lambda x: -x["score"])
    all_qual = sorted([x for x in results if x["qualified"]], key=lambda x: -x["score"])
    scores = [x["score"] for x in indep_qual]
    ratios = [x["dmg_equiv_pct"] for x in indep_qual]
    summary = {
        "build": "invoker",
        "stage": stage_idx,
        "tier": tier,
        "name": tier.capitalize(),
        "shipped": binfo,
        "n_starts": len(chosen_meta),
        "n_total_with_xover": len(results),
        "n_qualified_indep": len(indep_qual),
        "n_qualified_all": len(all_qual),
        "best_score": all_qual[0]["score"] if all_qual else None,
        "best_dmg_equiv_pct": all_qual[0]["dmg_equiv_pct"] if all_qual else None,
        "median_score": round(statistics.median(scores), 4) if scores else None,
        "median_dmg_equiv_pct": round(statistics.median(ratios), 2) if ratios else None,
        "count_within_10pct": sum(1 for r in ratios if r >= 90.0),
        "count_beats_shipped": sum(1 for x in all_qual if x["score"] > binfo["score"] + 1e-4),
        "count_beats_3pct": sum(1 for x in all_qual if x["dmg_equiv_pct"] > 103.0),
        "coverage": cov.summary(),
        "results": results,
        "elapsed_s": round(time.perf_counter() - t0, 1),
    }
    print(
        f"==> [INV {tier}] DONE qual={len(indep_qual)}/{len(chosen_meta)} best={summary['best_score']} ({summary['best_dmg_equiv_pct']}%) med={summary['median_score']} ({summary['median_dmg_equiv_pct']}%) within10%={summary['count_within_10pct']} unseen_not={summary['coverage']['never_evaluated_notable_frac'] * 100:.1f}% ({summary['elapsed_s']}s)",
        flush=True,
    )
    return summary


# --- Campaign progression (Acts 1..6, strictly 0-refund nested) ---


def _camp_dims(sm: Mapping[str, Any], ns: set[str], tmap: Mapping[str, str] | None) -> dict[str, str]:
    kss = sorted(n for n in ns if V10.RAW_NODES.get(n, {}).get("isKeystone"))
    socks = sorted(n for n in ns if n in V10.JEWEL_NODES)
    tm_cnt = (
        sum(1 for n in ns if (tmap or {}).get(n) == "str"),
        sum(1 for n in ns if (tmap or {}).get(n) == "dex"),
        sum(1 for n in ns if (tmap or {}).get(n) == "int"),
    )
    return {
        "jewel_sockets_and_choices": ",".join(socks) or "none",
        "attribute_travel": f"{tm_cnt[0]}/{tm_cnt[1]}/{tm_cnt[2]}",
        "weapon_set_split": "single_set",
        "gear_bases_affixes_runes_anoints": f"{sm.get('dagger_base')}|{sm.get('weapon_style')}",
        "support_links": ",".join(sm.get("bon_supports") or ()),
        "main_secondary_skill": f"SA+{sm.get('clear_skill_mode', 'blade_of_night')}",
        "herald_grasp_clear": str(sm.get("herald_mode") or "none"),
        "keystones": ",".join(kss) or "none",
        "ascendancy_paths": ",".join(sorted(sm.get("asc_nodes") or ())) or "none",
        "defense_type": "ci" if "56349" in ns else "es_ev",
    }


def _grow_unseeded_camp_steiner_worker(job: tuple) -> tuple | None:
    """Grow a strictly unseeded, 0-refund nested Acts 1..6 Steiner progression from Monk Start.

    Zero reads from ``invoker_results.json`` trees.
    """
    rep, seed, cache_path = job
    ctx = _init_context(Path(cache_path) if cache_path else None)
    rng = random.Random(seed)
    root = ctx["root"]
    adj = ctx["adj"]
    allowed = set(adj.keys())
    base_h = ctx["base_heur"]
    def_h = ctx["def_heur"]
    cands_all = [n for n in ctx["steiner_cands"] if n in adj]
    meta = copy.deepcopy(ctx["pack"]["campaign_stage_meta"])
    reqs, gattrs = inv_b.compute_campaign_stage_reqs_and_gear(meta)
    temp = 0.0 if (rep % 5 == 0) else rng.uniform(0.05, 0.25)
    tag = f"camp_steiner_t{int(temp * 100)}"

    alloc: set[str] = set()
    stages: list[list[str]] = []
    for k, bgt in enumerate(INV_CAMP_BUDGETS):
        act = k + 1
        sm = meta[str(act)]
        forbid_jw = k == 0
        req_s = reqs[act]
        ga_s = gattrs[act]

        def _act_score(nset: set[str], _a: int = act, _sm: dict = sm, _rq: Any = req_s, _ga: Any = ga_s) -> float:
            sl = sorted(nset, key=int)
            if any(inv_opt.audit_attribute_node_bloat(nset)):
                return -1e9
            # Quick greedy travel map for partial/act tree
            attrs = [n for n in sl if n in V10.ATTR_NODES]
            ns_req = max(0, math.ceil((_rq[0] - _ga[0]) / 5.0))
            nd_req = max(0, math.ceil((_rq[1] - _ga[1]) / 5.0))
            ni_req = max(0, math.ceil((_rq[2] - _ga[2]) / 5.0))
            tm: dict[str, str] = {}
            idx = 0
            for attr_k, cnt in (("str", ns_req), ("dex", nd_req), ("int", ni_req)):
                for _ in range(min(cnt, len(attrs) - idx)):
                    tm[attrs[idx]] = attr_k
                    idx += 1
            while idx < len(attrs):
                tm[attrs[idx]] = "int"
                idx += 1
            try:
                r = inv_opt.replay_campaign_clear(_a, _sm, sl, tm, ctx["lesson"])
                if r is not None:
                    return float(r["score"])
                r0 = inv_opt.evaluate_campaign_links(_a, _sm, sl, tm, ctx["lesson"])
                if r0 is not None:
                    return float(r0["score"]) - 80.0
            except _EVAL_ERRS:
                pass
            return -1e9

        cur_v = _act_score(alloc) if alloc else -1e9
        s_adj_c = prog.as_sorted_adj(adj)
        while len(alloc) < bgt:
            rem = bgt - len(alloc)
            scored_paths: list[tuple[float, list[str]]] = []
            hop_lim = min(rem, 8)
            src_set_c = alloc | {root}
            bfs_prev_c, bfs_dist_c = prog.multi_source_shortest_paths_within(
                src_set_c, allowed, s_adj_c, max_hops=hop_lim
            )
            for tgt in cands_all:
                if tgt in alloc or tgt == root or (forbid_jw and tgt in V10.JEWEL_NODES) or tgt not in bfs_prev_c:
                    continue
                d_t = bfs_dist_c[tgt]
                if d_t <= 0 or d_t > hop_lim:
                    continue
                p = prog.extract_bfs_path(bfs_prev_c, tgt)
                if forbid_jw and any(x in V10.JEWEL_NODES for x in p):
                    continue
                p_set = set(p)
                edge_cnt = 0
                for u in p_set:
                    for v in s_adj_c.get(u, ()):
                        if v in src_set_c or v in p_set and u < v:
                            edge_cnt += 1
                if edge_cnt != len(p):
                    continue
                hw = sum((base_h.get(x, 0.0) + 0.35 * def_h.get(x, 0.0)) for x in p) / len(p)
                scored_paths.append((hw + rng.uniform(-2.0, 2.0), p))
            if not scored_paths:
                break
            scored_paths.sort(key=lambda x: -x[0])
            evals: list[tuple[float, list[str], float]] = []
            for _, p in scored_paths[:20]:
                val = _act_score(alloc | set(p))
                if val <= -1e8:
                    continue
                gain = (val - cur_v) / len(p) if cur_v > -1e8 else val / len(p)
                evals.append((gain, p, val))
            if not evals:
                alloc.update(scored_paths[0][1])
                cur_v = _act_score(alloc)
                continue
            evals.sort(key=lambda x: -x[0])
            if temp < 0.02 or len(evals) == 1:
                pick = evals[0]
            else:
                top_k = evals[:3]
                bg = top_k[0][0]
                sc = max(0.5, temp * max(1.0, abs(bg)))
                wts = [math.exp(max(-20.0, (e[0] - bg) / sc)) for e in top_k]
                pick = rng.choices(top_k, weights=wts, k=1)[0]
            alloc.update(pick[1])
            cur_v = pick[2]

        # Fill any remaining 1-2 nodes cleanly with non-attr, non-cycle leaves
        while len(alloc) < bgt:
            best_n: str | None = None
            best_k = -1e18
            for u in alloc | {root}:
                for v in adj.get(u, ()):
                    if v in alloc or v == root or v in V10.ATTR_NODES or (forbid_jw and v in V10.JEWEL_NODES):
                        continue
                    if sum(1 for w in adj.get(v, ()) if w in alloc or w == root) != 1:
                        continue
                    kv = base_h.get(v, 0.0) + rng.uniform(-1.0, 1.0)
                    if kv > best_k:
                        best_k = kv
                        best_n = v
            if best_n is None:
                return None
            alloc.add(best_n)
        if len(alloc) != bgt or any(inv_opt.audit_attribute_node_bloat(alloc)):
            return None
        stages.append(sorted(alloc, key=int))

    return _screen_camp_worker((100000 + rep, tag, stages, seed, cache_path))


def _screen_camp_worker(job: tuple) -> tuple | None:
    rep, tag, stages, _seed, cache_path = job
    ctx = _init_context(Path(cache_path) if cache_path else None)
    for k, ns in enumerate(stages):
        s = set(ns)
        if len(s) != INV_CAMP_BUDGETS[k] or any(inv_opt.audit_attribute_node_bloat(s)):
            return None
        if k == 0 and (s & V10.JEWEL_NODES):
            return None
        if k > 0 and not set(stages[k - 1]).issubset(s):
            return None
    nodes_int = {k + 1: sorted(stages[k], key=int) for k in range(6)}
    meta = copy.deepcopy(ctx["pack"]["campaign_stage_meta"])
    try:
        reqs, gattrs = inv_b.compute_campaign_stage_reqs_and_gear(meta)
    except _EVAL_ERRS as exc:
        _LOG.debug("Campaign screen reqs skip: %s", exc)
        return None
    try:
        tmap = inv_b._plan_campaign_travel(nodes_int, reqs, gattrs)
    except (*_EVAL_ERRS, AssertionError) as exc:
        _LOG.debug("Campaign screen travel skip: %s", exc)
        return None
    tot = 0.0
    n_ok = 0
    for s in range(1, 7):
        r = inv_opt.replay_campaign_clear(s, meta[str(s)], nodes_int[s], tmap, ctx["lesson"])
        if r is not None:
            tot += float(r["score"])
            n_ok += 1
        else:
            r0 = inv_opt.evaluate_campaign_links(s, meta[str(s)], nodes_int[s], tmap, ctx["lesson"])
            tot += (float(r0["score"]) - 200.0) if r0 is not None else -500.0
    return (n_ok, tot, tag, rep, stages)


def _polish_camp_worker(job: tuple) -> dict[str, Any]:
    idx, tag, rep, stages, _seed, cache_path = job
    t0 = time.perf_counter()
    ctx = _init_context(Path(cache_path) if cache_path else None)
    nots, kss = _reachable_sets(88, ctx)
    cov = CoverageTracker(nots, kss, ctx["node_names"])
    shipped_a6 = set(ctx["base"][6]["nodes"])
    init_a6 = set(stages[5])
    pack = copy.deepcopy(ctx["pack"])
    for k in range(6):
        sk = str(k + 1)
        pack["campaign_nodes"][sk] = sorted(stages[k], key=int)
        socks = sorted(set(stages[k]) & V10.JEWEL_NODES, key=int)
        pack["campaign_jewels"][sk] = (
            []
            if (k == 0 or not socks)
            else [inv_sim.serialize_jewel(inv_opt.campaign_1mod_jewel_for_socket(sn)) for sn in socks]
        )

    for fn in (
        lambda: inv_ps.refine_campaign_ascendancies(pack, workers=1),
        lambda: inv_ps.refine_campaign_jewels(pack),
        lambda: inv_ps.retime_campaign(pack, workers=1),
    ):
        try:
            fn()
        except _EVAL_ERRS as exc:
            _LOG.debug("Campaign refiner skipped: %s", exc)

    # Fast per-act herald + weapon + single-support sweep on fresh route (avoids 10-min joint combo explosion)
    try:
        from sebbuild_poe2.invoker import items_base as _inv_ib

        nodes_int = {k: list(pack["campaign_nodes"][str(k)]) for k in range(1, 7)}
        reqs, gattrs = inv_b.compute_campaign_stage_reqs_and_gear(pack["campaign_stage_meta"])
        try:
            tmap = inv_b._plan_campaign_travel(nodes_int, reqs, gattrs)
        except AssertionError as exc:
            _LOG.debug("Campaign fast link sweep travel skip: %s", exc)
            raise ValueError("campaign fast link sweep: no travel route") from exc
        for s in range(1, 7):
            sk = str(s)
            sm = dict(pack["campaign_stage_meta"][sk])
            cur_r = inv_opt.replay_campaign_clear(s, sm, nodes_int[s], tmap, ctx["lesson"])
            cur_sc = float(cur_r["score"]) if cur_r else -1e9
            modes = ("none", "ice", "ash", "thunder") if s <= 2 else ("ice", "ash", "thunder")
            for hm in modes:
                if hm == sm.get("herald_mode"):
                    continue
                tr = dict(sm, herald_mode=hm)
                rr = inv_opt.replay_campaign_clear(s, tr, nodes_int[s], tmap, ctx["lesson"])
                if rr is not None and float(rr["score"]) > cur_sc + 1e-4:
                    sm, cur_sc = tr, float(rr["score"])
            for wb in _inv_ib.CAMPAIGN_DAGGER_OPTIONS_BY_ACT[s]:
                for ws in ("phys", "ele"):
                    if wb == sm.get("dagger_base") and ws == sm.get("weapon_style"):
                        continue
                    tr = dict(sm, dagger_base=wb, weapon_style=ws)
                    rr = inv_opt.replay_campaign_clear(s, tr, nodes_int[s], tmap, ctx["lesson"])
                    if rr is not None and float(rr["score"]) > cur_sc + 1e-4:
                        sm, cur_sc = tr, float(rr["score"])
            cur_bon = list(sm.get("bon_supports") or ())
            opts = [o for o in inv_sim.CAMPAIGN_LEGAL_BON_SUPPORTS_BY_ACT[s] if o not in cur_bon]
            for pos in range(len(cur_bon)):
                for cand_s in opts[:10]:
                    tl = list(cur_bon)
                    tl[pos] = cand_s
                    tr = dict(sm, bon_supports=tl)
                    rr = inv_opt.replay_campaign_clear(s, tr, nodes_int[s], tmap, ctx["lesson"])
                    if rr is not None and float(rr["score"]) > cur_sc + 1e-4:
                        sm, cur_sc = tr, float(rr["score"])
                        cur_bon = tl
            pack["campaign_stage_meta"][sk] = sm
    except _EVAL_ERRS as exc:
        _LOG.debug("Campaign fast link sweep skipped: %s", exc)

    # Local Act 6 branch exchanges preserving Act 5 subset
    try:
        nodes_int = {k: list(pack["campaign_nodes"][str(k)]) for k in range(1, 7)}
        reqs, gattrs = inv_b.compute_campaign_stage_reqs_and_gear(pack["campaign_stage_meta"])
        try:
            tmap = inv_b._plan_campaign_travel(nodes_int, reqs, gattrs)
        except AssertionError as exc:
            _LOG.debug("Campaign branch polish travel skip: %s", exc)
            raise ValueError("campaign branch polish: no travel route") from exc
        a5_set = set(nodes_int[5])
        a6_set = set(nodes_int[6])
        cur_r = inv_opt.replay_campaign_clear(6, pack["campaign_stage_meta"]["6"], nodes_int[6], tmap, ctx["lesson"])
        cur_sc = float(cur_r["score"]) if cur_r else -1e9
        for _ in range(4):
            cands = list(
                toh.branch_exchange_candidates(
                    a6_set,
                    ctx["root"],
                    ctx["adj"],
                    ctx["targets"],
                    ctx["base_heur"],
                    protected=a5_set,
                    max_hops=10,
                    width=10,
                )
            )[:50]
            best_c, best_sc, best_tm = None, cur_sc, tmap
            for _, cand in cands:
                cs = set(cand)
                if len(cs) != 88 or not a5_set.issubset(cs) or any(inv_opt.audit_attribute_node_bloat(cs)):
                    continue
                ni_try = dict(nodes_int)
                ni_try[6] = sorted(cs, key=int)
                try:
                    tm_try = inv_b._plan_campaign_travel(ni_try, reqs, gattrs)
                except (*_EVAL_ERRS, AssertionError) as exc:
                    _LOG.debug("Campaign travel skip: %s", exc)
                    continue
                rr = inv_opt.replay_campaign_clear(
                    6, pack["campaign_stage_meta"]["6"], ni_try[6], tm_try, ctx["lesson"]
                )
                cov.record_full_sim(
                    cs,
                    archetype=tag,
                    dimensions=_camp_dims(pack["campaign_stage_meta"]["6"], cs, tm_try),
                    region_sig=_region_sig(cs),
                    sig=canonical_signature({"b": "inv_camp", "s": 6, "n": ni_try[6], "tm": sorted(tm_try.items())}),
                )
                if rr is not None and float(rr["score"]) > best_sc + 1e-4:
                    best_c, best_sc, best_tm = cs, float(rr["score"]), tm_try
            if best_c is not None:
                a6_set, cur_sc, tmap = best_c, best_sc, best_tm
                nodes_int[6] = sorted(a6_set, key=int)
                pack["campaign_nodes"]["6"] = nodes_int[6]
            else:
                break
        inv_ps.retime_campaign(pack, workers=1)
    except _EVAL_ERRS as exc:
        _LOG.debug("Campaign branch polish skipped: %s", exc)

    nodes_int = {k: list(pack["campaign_nodes"][str(k)]) for k in range(1, 7)}
    all_ok = False
    per_act: dict[str, dict[str, Any]] = {}
    tot_score = 0.0
    try:
        reqs, gattrs = inv_b.compute_campaign_stage_reqs_and_gear(pack["campaign_stage_meta"])
        try:
            tmap = inv_b._plan_campaign_travel(nodes_int, reqs, gattrs)
        except AssertionError as exc:
            _LOG.debug("Campaign final travel skip: %s", exc)
            raise ValueError("campaign final eval: no travel route") from exc
        all_ok = True
        for s in range(1, 7):
            ns = set(nodes_int[s])
            if len(ns) != INV_CAMP_BUDGETS[s - 1] or any(inv_opt.audit_attribute_node_bloat(ns)):
                all_ok = False
                break
            if (s > 1 and not set(nodes_int[s - 1]).issubset(ns)) or (s == 1 and (ns & V10.JEWEL_NODES)):
                all_ok = False
                break
            sm = pack["campaign_stage_meta"][str(s)]
            rr = inv_opt.replay_campaign_clear(s, sm, nodes_int[s], tmap, ctx["lesson"])
            if rr is None:
                all_ok = False
                break
            cov.record_full_sim(
                ns,
                archetype=tag,
                dimensions=_camp_dims(sm, ns, tmap),
                region_sig=_region_sig(ns),
                sig=canonical_signature({"b": "inv_camp", "s": s, "n": nodes_int[s], "tm": sorted(tmap.items())}),
            )
            binfo = ctx["base"][s]
            sc = float(rr["score"])
            dmg_r = invoker_dmg_equiv_ratio(s, binfo["score"], binfo["boss_dps"], binfo["clear_dps"], sc)
            per_act[str(s)] = {
                "score": round(sc, 4),
                "boss_dps": round(float(rr["boss_dps"]), 1),
                "clear_dps": round(float(rr["clear_dps"]), 1),
                "dmg_equiv_pct": round(dmg_r * 100.0, 2),
                "herald": sm.get("herald_mode"),
            }
            tot_score += sc
    except _EVAL_ERRS as exc:
        _LOG.debug("Campaign final eval failed: %s", exc)
        all_ok = False

    final_a6 = set(pack["campaign_nodes"]["6"])
    return {
        "start_idx": idx,
        "rep": rep,
        "tag": tag,
        "qualified": all_ok,
        "total_score": round(tot_score, 4) if all_ok else None,
        "per_act": per_act,
        "init_a6_sym_diff": len(init_a6 ^ shipped_a6),
        "final_a6_sym_diff": len(final_a6 ^ shipped_a6),
        "a6_to_early_reg_rem": len(final_a6 - set(ctx["base"][7]["nodes"])),
        "elapsed_s": round(time.perf_counter() - t0, 1),
        "campaign_nodes": pack["campaign_nodes"] if all_ok else None,
        "coverage": cov.to_dict(),
    }


def search_invoker_campaign(
    *,
    workers: int,
    n_starts: int,
    camp_reps: int,
    seed: int,
    cache_path: Path,
    checkpoint_path: Path,
    resume: bool,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    ctx = _init_context(cache_path)
    nots, kss = _reachable_sets(88, ctx)
    cov = CoverageTracker(nots, kss, ctx["node_names"])

    run_cfg_digest = canonical_signature(
        {
            "b": "inv_camp",
            "n_starts": n_starts,
            "camp_reps": camp_reps,
            "seed": seed,
            "inc": {s: round(float(ctx["base"][s]["score"]), 6) for s in range(1, 7)},
        }
    )[:20]
    results: list[dict[str, Any]] = []
    done_idxs: set[int] = set()
    chosen_meta: list[list[Any]] | None = None
    if resume:
        ck = load_checkpoint(checkpoint_path, expected_run_config_digest=run_cfg_digest)
        if ck and ck.get("stage") == "campaign":
            results = list(ck.get("results") or ())
            done_idxs = {int(r["start_idx"]) for r in results}
            chosen_meta = ck.get("chosen_meta")
            if ck.get("coverage"):
                cov.merge(ck["coverage"])

    mp_ctx = mp.get_context("fork")
    if chosen_meta is None:
        raw = generate_fresh_trees(
            ctx["root"],
            ctx["adj"],
            ctx["feats"],
            V10.EFF_NODES,
            V10.ATTR_NODES,
            V10.JEWEL_NODES,
            INV_CAMP_BUDGETS,
            seed=seed + 7777,
            reps=camp_reps,
            cache_dir=cache_path.parent,
            forbid_jewel_first=True,
        )
        seen: set[frozenset[str]] = set()
        jobs = []
        for rep, tag, stages in raw:
            key = frozenset(stages[5])
            if key in seen:
                continue
            seen.add(key)
            jobs.append((rep, tag, stages, seed + 8888 + rep, str(cache_path)))
        with ProcessPoolExecutor(max_workers=workers, mp_context=mp_ctx) as ex:
            screened = [x for x in ex.map(_screen_camp_worker, jobs, chunksize=6) if x is not None]
        cov.prescreen_evals += len(screened)
        # Also grow strictly unseeded 0-refund nested Steiner campaign progressions from Monk Start
        n_cs = min(20, max(14, n_starts))
        cs_jobs = [(i, seed + 44449 + i, str(cache_path)) for i in range(n_cs)]
        with ProcessPoolExecutor(max_workers=min(workers, len(cs_jobs)), mp_context=mp_ctx) as ex:
            cs_screened = [x for x in ex.map(_grow_unseeded_camp_steiner_worker, cs_jobs, chunksize=1) if x is not None]
        cov.prescreen_evals += len(cs_screened)
        all_sc = cs_screened + screened
        cands_div = [(x[0] * 1000.0 + x[1], x[2], frozenset(x[4][5]), x) for x in all_sc]
        chosen = select_diverse_starts(cands_div, k=n_starts, min_sym_diff=12, per_tag_quota=1)
        chosen_meta = [list(item[3]) for item in chosen]
        print(
            f"[INV CAMP] fresh={len(raw)} unique_a6={len(jobs)} screened={len(screened)} steiner={len(cs_screened)} chosen={len(chosen_meta)} ({time.perf_counter() - t0:.1f}s)",
            flush=True,
        )
        save_checkpoint(
            checkpoint_path,
            {"stage": "campaign", "chosen_meta": chosen_meta, "results": results, "coverage": cov.to_dict()},
            run_config_digest=run_cfg_digest,
        )

    pjobs = []
    for idx, m in enumerate(chosen_meta):
        if idx in done_idxs:
            continue
        _, _, tag, rep, stages = m
        pjobs.append((idx, tag, rep, stages, seed + 9999 + idx, str(cache_path)))

    if pjobs:
        with ProcessPoolExecutor(max_workers=min(workers, len(pjobs)), mp_context=mp_ctx) as ex:
            futs = [ex.submit(_polish_camp_worker, pj) for pj in pjobs]
            for fut in as_completed(futs):
                r = fut.result()
                cdict = r.pop("coverage", None)
                if cdict:
                    cov.merge(cdict)
                results.append(r)
                if len(results) % 7 == 0 or len(results) == len(chosen_meta):
                    save_checkpoint(
                        checkpoint_path,
                        {
                            "stage": "campaign",
                            "chosen_meta": chosen_meta,
                            "results": results,
                            "coverage": cov.to_dict(),
                        },
                        run_config_digest=run_cfg_digest,
                    )
                    qn = [x for x in results if x["qualified"]]
                    bt = max((x["total_score"] for x in qn), default=0.0)
                    print(
                        f"  [INV CAMP] {len(results)}/{len(chosen_meta)} qual={len(qn)} best_tot={bt:.4f}", flush=True
                    )

    qual = [x for x in results if x["qualified"]]
    per_act_summary: dict[str, dict[str, Any]] = {}
    for s in range(1, 7):
        sk = str(s)
        binfo = ctx["base"][s]
        scs = sorted([x["per_act"][sk]["score"] for x in qual], reverse=True)
        rats = sorted([x["per_act"][sk]["dmg_equiv_pct"] for x in qual], reverse=True)
        per_act_summary[sk] = {
            "build": "invoker",
            "stage": s,
            "name": f"Act {s}",
            "shipped": binfo,
            "n_starts": len(chosen_meta),
            "n_qualified": len(qual),
            "best_score": scs[0] if scs else None,
            "best_dmg_equiv_pct": rats[0] if rats else None,
            "median_score": round(statistics.median(scs), 4) if scs else None,
            "median_dmg_equiv_pct": round(statistics.median(rats), 2) if rats else None,
            "count_within_10pct": sum(1 for r in rats if r >= 90.0),
            "count_beats_shipped": sum(1 for sc in scs if sc > binfo["score"] + 1e-4),
            "count_beats_3pct": sum(1 for r in rats if r > 103.0),
        }
        print(
            f"==> [INV Act {s}] qual={len(qual)}/{len(chosen_meta)} best={per_act_summary[sk]['best_score']} ({per_act_summary[sk]['best_dmg_equiv_pct']}%) med={per_act_summary[sk]['median_score']} ({per_act_summary[sk]['median_dmg_equiv_pct']}%) within10%={per_act_summary[sk]['count_within_10pct']}",
            flush=True,
        )
    return {
        "build": "invoker",
        "stage": "campaign",
        "n_starts": len(chosen_meta),
        "n_qualified": len(qual),
        "per_act": per_act_summary,
        "coverage": cov.summary(),
        "results": results,
        "elapsed_s": round(time.perf_counter() - t0, 1),
    }


def calibrate_invoker_prescreen(n_per_tier: int = 25, seed: int = 4242) -> dict[str, Any]:
    """Compare Tier-1 fast sim (detailed=False) against Tier-2 full sim (detailed=True, skip_diagnostics=True)."""
    ctx = _init_context()
    rng = random.Random(seed)
    report: dict[str, Any] = {}
    for ti, tier in enumerate(TIERS):
        stage_idx = 7 + ti
        rec0 = ctx["pack"][tier]
        base_ns = set(rec0["jewel_base_nodes"])
        socks = base_ns & V10.JEWEL_NODES
        cands = [base_ns] + large_neighborhood_moves(
            base_ns,
            root=ctx["root"],
            adj=ctx["adj"],
            targets=ctx["targets"],
            attr_nodes=V10.ATTR_NODES,
            node_weight=ctx["base_heur"],
            protected=socks,
            rng=rng,
            max_hops=10,
            width=8,
            limit=n_per_tier - 1,
        )
        pairs = []
        for cs in cands[:n_per_tier]:
            if len(cs) != INV_END_BUDGETS[tier] or any(inv_opt.audit_attribute_node_bloat(cs)):
                continue
            r = dict(
                rec0,
                jewel_base_nodes=sorted(cs, key=int),
                nodes=sorted(cs | set(rec0.get("disconnected_nodes") or ()), key=int),
            )
            sf = _eval_cached(None, stage_idx, tier, r, full=False)
            sd = _eval_cached(None, stage_idx, tier, r, full=True)
            if sf and sd:
                pairs.append((sf, sd))
        if not pairs:
            continue
        diffs = [abs(sd["score"] - sf["score"]) for sf, sd in pairs]
        # False negative: full-sim qualifies & is in top 25% of full scores, yet fast-sim misses top 50%
        pairs_sorted_full = sorted(range(len(pairs)), key=lambda i: -pairs[i][1]["score"])
        top_q = {i for i in pairs_sorted_full[: max(1, len(pairs) // 4)] if pairs[i][1]["ok"]}
        pairs_sorted_fast = sorted(range(len(pairs)), key=lambda i: -pairs[i][0]["score"])
        keep_half = set(pairs_sorted_fast[: max(1, len(pairs) // 2)])
        fn = len(top_q - keep_half)
        report[tier] = {
            "n_compared": len(pairs),
            "mean_abs_score_diff": round(statistics.mean(diffs), 4),
            "max_abs_score_diff": round(max(diffs), 4),
            "top_quartile_qual": len(top_q),
            "dropped_by_fast_top50": fn,
            "false_negative_rate": round(fn / max(1, len(top_q)), 4),
        }
    return report
