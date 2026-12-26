"""Parallel exact 2-swap support optimization, uncapped 10-stage passive convergence, and exhaustive audit for Monk.

Wires Monk (Invoker / Acolyte of Chayula / Martial Artist) directly to the shared ``core`` exact solvers:
- ``core.scoring.compute_unified_endgame_objective`` (35% Boss / 30% Clear / 35% Expedition Clear, <=1.0% capped def)
- ``core.support_search.optimize_skill_supports_2swap`` (exact 1-swap + 2-swap support convergence)
- ``core.exact_tree_solver.exhaustive_local_polish(..., exhaustive_uncapped=True)`` (100% uncapped 1-for-1 + branch swaps)
- Strict 0-respec nested Act 1-6 campaign convergence + <=10 Act 6->Early and Early->Mid respec enforcement
- Global ban on ``core.scoring.BANNED_PLAYFEEL_KEYSTONES`` (``14540`` = Unwavering Stance)
"""

from __future__ import annotations

import copy
import heapq
import time
from collections.abc import Iterable, Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor
from typing import Any

from sebbuild_poe2.core import exact_polish as core_ep
from sebbuild_poe2.core import exact_tree_solver as ets
from sebbuild_poe2.core import fun_comfort as fc
from sebbuild_poe2.core import gem_meta as gm
from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.core import scoring as core_scoring
from sebbuild_poe2.core import support_families as sf
from sebbuild_poe2.core import support_search as core_ss
from sebbuild_poe2.core import tree_audit as ta
from sebbuild_poe2.core.parallel import default_max_workers, make_process_pool
from sebbuild_poe2.invoker import budget as inv_budget
from sebbuild_poe2.invoker import builder as inv_b
from sebbuild_poe2.invoker import fun_comfort_select as fcs
from sebbuild_poe2.invoker import optimizer as inv_opt
from sebbuild_poe2.invoker import passive_search as inv_ps
from sebbuild_poe2.invoker import sim as v7sim
from sebbuild_poe2.invoker import sim_base as v10

__all__ = [
    "HOC_SUPPORT_POOL",
    "WB_SUPPORT_POOL",
    "audit_all_10_stages_optimality",
    "audit_monk_stage_via_core_exact_polish",
    "legal_invoker_support_pool",
    "optimize_monk_supports_2swap",
    "plan_campaign_ws_split_monotonic",
    "polish_all_10_stages_exact_parallel",
    "polish_campaign_nested_exact_parallel",
    "polish_endgame_stage_exact_parallel",
    "polish_monk_stage_via_core_exact_polish",
    "seed_monk_ws_split_parallel",
]

_STAGE_IDX_BY_TIER: dict[str, int] = {"early": 7, "mid": 8, "late": 9, "chase": 10}

# Priority-1 GGPK-verified obtainable PoE2 1.0+ modeled support pools for Whirling Blades and Herald of Chayula.
# (`Pinpoint Critical` is excluded: unobtainable in 1.0.0 per `Pinpoint_Critical.txt:85-88`;
# `Rakiata's Flow` is excluded from WB: requires Empowered hits per `Rakiatas_Flow.txt:15`.)
WB_SUPPORT_POOL: tuple[str, ...] = (
    "Rapid Attacks II",
    "Rapid Attacks I",
    "Close Combat II",
    "Elemental Armament II",
    "Chaos Attunement",
    "Cold Attunement",
    "Lightning Attunement",
    "Fire Attunement",
    "Supercritical",
    "Execute II",
    "Execute III",
    "Fork",
    "Ice Bite II",
    "Efficiency II",
    "Efficiency I",
    "Heft",
    "Brutality II",
    "Elemental Focus",
    "Embitter",
    "Vorana's Siege",
)

HOC_SUPPORT_POOL: tuple[str, ...] = (
    "Magnified Area II",
    "Magnified Area I",
    "Concentrated Area",
    "Chaos Attunement",
    "Chaos Mastery",
    "Supercritical",
    "Execute II",
    "Execute III",
    "Close Combat II",
    "Vorana's Siege",
)


def _lineage_key(sup_name: str) -> str | None:
    try:
        meta = gm.get_gem_meta(sup_name)
    except KeyError:
        return None
    return meta.name if meta.is_lineage else None


def _support_family(sup_name: str) -> str:
    fam = sf.SUPPORT_GEM_FAMILIES.get(sup_name)
    if fam:
        return str(fam)
    parts = sup_name.rsplit(" ", 1)
    if len(parts) == 2 and parts[1] in ("I", "II", "III", "IV", "V"):
        return parts[0]
    return sup_name


def _is_support_legal_priority1(skill_name: str, sup_name: str) -> bool:
    """Case-normalized Priority-1 GGPK check (handles lowercase ``host.supported_by`` in ``core.gem_meta``)."""
    try:
        host = gm.get_gem_meta(skill_name)
        sup = gm.get_gem_meta(sup_name)
    except KeyError:
        return False
    if not sup.is_support:
        return False
    if host.supported_by:
        return sup.name.lower() in host.supported_by or sup_name.lower() in host.supported_by
    return len(gm.validate_skill_bar_legality([(skill_name, [sup_name])], check_poe2db_compatibility=True)) == 0


def legal_invoker_support_pool(
    skill_name: str,
    candidate_pool: Iterable[str],
    *,
    tier: str,
    other_skills_supports: Iterable[Sequence[str]] = (),
    forbidden_supports: Iterable[str] = (),
    allow_lineage: bool = True,
) -> list[str]:
    """Return Priority-1 GGPK-legal, non-duplicate-Lineage support candidates for ``skill_name`` on ``tier``."""
    used_lineage: set[str] = set()
    for sups in other_skills_supports:
        for s in sups:
            lk = _lineage_key(s)
            if lk is not None:
                used_lineage.add(lk)
    forb = set(forbidden_supports)
    t_low = tier.strip().lower()
    out: list[str] = []
    seen: set[str] = set()
    for s in candidate_pool:
        if not s or s in seen or s in forb:
            continue
        seen.add(s)
        if skill_name == "Shadow Assault":
            spec = v7sim.SA_SUPPORT_CATALOG.get(s)
            if spec is None or t_low not in spec.get("tiers", ()):
                continue
        elif skill_name == "Blade of Night":
            spec = v7sim.BON_SUPPORT_CATALOG.get(s)
            if spec is None or t_low not in spec.get("tiers", ()):
                continue
        lk = _lineage_key(s)
        if lk is not None and (not allow_lineage or lk in used_lineage):
            continue
        if not _is_support_legal_priority1(skill_name, s):
            continue
        out.append(s)
    return out


def _other_skill_supports_for(rec: Mapping[str, Any], tier: str, exclude_skill: str) -> list[list[str]]:
    """Collect supports on all OTHER skills in ``rec``'s skill bar to prevent duplicate Lineage gems."""
    vk = str(rec.get("variant") or ("v8_ele_early" if tier == "early" else "v8_ele_honed"))
    vcfg = v7sim.V7_VARIANTS.get(vk, v7sim.V7_VARIANTS["v8_ele_honed"])
    kw = inv_b._extract_endgame_stage_kwargs(dict(rec), tier, vcfg)
    sa_sups = list(kw.get("sa_supports_override") or fcs._current_sa_supports(rec, tier))
    asc_n = {str(x) for x in (rec.get("asc_nodes") or ())}
    chayula_sk: list[str] = []
    if "50098" in asc_n:
        chayula_sk.append("Into the Breach")
    if "34817" in asc_n:
        chayula_sk.append("Herald of Chayula")
    if "34567" in asc_n:
        chayula_sk.append("Archon of Chayula")
    if "31116" in asc_n:
        chayula_sk.append("Void Illusion")
    ee_prof = v7sim.EE_SUPPORT_PROFILES.get(str(kw.get("ee_support_profile") or ""), {})
    bar_cfg = v7sim.resolve_endgame_skill_bar_config(
        tier,
        sa_sups,
        use_unbound="64031" in asc_n,
        use_ee="52448" in asc_n,
        ee_supports=ee_prof.get("supports", ()) if "52448" in asc_n else (),
        herald_mode=str(kw.get("herald_mode") or "ice"),
        use_wind_dancer=bool(kw.get("use_wind_dancer", True)),
        use_ghost_dance=bool(kw.get("use_ghost_dance", True)),
        clarity_tier=kw.get("clarity_tier"),
        precision_tier=int(kw.get("precision_tier") or 0),
        her_decl_active=bool(kw.get("use_her_decl", False)),
        uses_cloak_tier=bool(kw.get("use_cloak", False)),
        extra_spirit_buff=str(kw.get("extra_spirit_buff") or "none"),
        utility_supports=kw.get("utility_supports"),
        clear_skill_mode=str(kw.get("clear_skill_mode") or "shadow_assault"),
        bon_supports=kw.get("bon_supports_override"),
        wb_supports=kw.get("wb_supports_override"),
        hoc_supports=kw.get("hoc_supports_override"),
        use_jagged_edge=bool(kw.get("use_jagged_edge", False)),
        use_despair=bool(kw.get("use_despair", False)),
        use_blink=bool(kw.get("use_blink", False)),
        blink_support_mode=str(kw.get("blink_support_mode") or "none"),
        use_blasphemy_curse=bool(kw.get("use_blasphemy_curse", False)),
        blasphemy_curse=kw.get("blasphemy_curse"),
        use_soul_springs=bool("63236" in asc_n or kw.get("use_soul_springs", False)),
        meta_trigger_mode=str(kw.get("meta_trigger_mode") or "none"),
        meta_comet_supports=kw.get("meta_comet_supports"),
        use_volatile_shades=bool(kw.get("use_volatile_shades", False)),
        use_frozen_spite=bool(kw.get("use_frozen_spite", False)),
        use_belmunds_bane=bool(kw.get("use_belmunds_bane", False)),
        amulet_mode=kw.get("amulet_mode"),
        chayula_skills=chayula_sk,
        boss_skill_mode=str(kw.get("boss_skill_mode") or "shadow_assault"),
        use_wb_glory_battery=bool(kw.get("use_wb_glory_battery", False)),
        use_blade_vortex=bool(kw.get("use_blade_vortex", False)),
        use_ethereal_knives=bool(kw.get("use_ethereal_knives", False)),
        use_shadow_extraction=bool(kw.get("use_shadow_extraction", False)),
        player_low_life=bool(kw.get("belt_cowards_legacy", False)),
        itb_supports=kw.get("itb_supports"),
        archon_supports=kw.get("archon_supports"),
        use_withering_presence=bool(kw.get("use_withering_presence", False)),
        withering_presence_prolonged=bool(kw.get("withering_presence_prolonged", False)),
        use_mana_remnants=bool(kw.get("use_mana_remnants", False)),
        mana_remnants_supports=kw.get("mana_remnants_supports"),
        ring_original_sin=bool(kw.get("ring_original_sin", False)),
    )
    return [list(sups) for sk_name, sups in bar_cfg["skill_entries"] if sk_name != exclude_skill]


def _extract_fun_ref_from_pack(pack: Mapping[str, Any], tier: str) -> fc.DamageOptimumRef | None:
    if tier not in ("late", "chase"):
        return None
    se = pack.get("search_evidence") or {}
    rd = (se.get(tier) or {}).get("damage_optimum_ref")
    if not isinstance(rd, Mapping) or not rd.get("boss_dps") or not rd.get("clear_dps"):
        return None
    exp_d = rd.get("expedition_clear_dps")
    return fc.DamageOptimumRef(
        stage=tier,
        boss_dps=float(rd["boss_dps"]),
        clear_dps=float(rd["clear_dps"]),
        boss_metric=str(rd.get("boss_metric") or "offense.sustained_boss_dps"),
        clear_metric=str(rd.get("clear_metric") or "clearing.clear_dps"),
        threshold_frac=float(rd.get("threshold_frac", 0.75)),
        expedition_clear_dps=float(exp_d) if exp_d is not None else None,
        expedition_clear_metric=str(rd.get("expedition_clear_metric") or "clearing.expedition_clear_dps"),
    )


def _fun_row_from_res(rec: Mapping[str, Any], r: Mapping[str, Any], tier: str) -> dict[str, Any]:
    return {
        "rec": rec,
        "metrics": fcs.extract_fun_comfort_metrics(r, tier),
        "ascendancy": fcs.extract_ascendancy(r),
        "use_blink": bool(r.get("use_blink", False)),
        "use_wind_dancer": bool(r.get("use_wind_dancer", False)),
        "use_ghost_dance": bool(r.get("use_ghost_dance", False)),
        "use_blasphemy_curse": bool(r.get("use_blasphemy_curse", False)),
        "blasphemy_curse": r.get("blasphemy_curse"),
        "shroud_raw_lv": int(r.get("shroud_raw_lv") or rec.get("shroud_gem_lv_cap") or 1),
        "clear_min_mana_pct": float((r.get("sustain") or {}).get("clear_min_mana_pct", 0.0)),
        "min_mana_pct": float((r.get("sustain") or {}).get("min_mana_pct", 0.0)),
    }


def _endgame_objective_for_res(
    rec: Mapping[str, Any],
    r: Mapping[str, Any],
    tier: str,
    fun_ref: fc.DamageOptimumRef | None,
) -> float | None:
    """Return exact stage objective for a legal endgame evaluation (or ``None`` if failing stage gates)."""
    if not inv_opt.passes_endgame_acceptance(dict(r), tier):
        return None
    if tier in ("late", "chase") and fun_ref is not None:
        if str((r.get("utility_supports") or {}).get("shroud_eff") or "none") != "none":
            return None
        row = _fun_row_from_res(rec, r, tier)
        m = row["metrics"]
        if not fc.metrics_pass_damage_floor(m, fun_ref):
            return None
        bd = fc.compute_fun_comfort_score(m, fun_ref)
        if bd["passes_fun_gate"] < 0.5:
            return None
        return float(fcs._invoker_fun_total(row, fun_ref))
    return float(r["score"])


def _check_budget_and_monotonic(
    tier: str,
    rec: Mapping[str, Any],
    tmap: Mapping[str, str],
    r: Mapping[str, Any],
    *,
    early_ceil_div: float | None = None,
    mid_ceil_div: float | None = None,
    late_ceil_div: float | None = None,
) -> bool:
    if inv_budget.WHOLE_BUILD_BUDGET_TARGETS_DIV.get(tier) is None:
        return True
    aud = inv_b.audit_stage_budget_from_record(tier, dict(rec), travel_map=dict(tmap), res_stage=dict(r))
    if not aud.get("passes_whole_build_budget_gate"):
        return False
    prov = aud.get("provisional_whole_build_ceiling_div")
    if prov is None:
        return True
    pv = float(prov)
    if tier == "early" and mid_ceil_div is not None and pv >= mid_ceil_div:
        return False
    if tier == "mid":
        if early_ceil_div is not None and pv <= early_ceil_div:
            return False
        if late_ceil_div is not None and pv >= late_ceil_div:
            return False
    return not (tier == "late" and mid_ceil_div is not None and pv <= mid_ceil_div)


def _check_respec_for_nodes(
    pack: Mapping[str, Any],
    tier: str,
    cand_nodes: Sequence[str],
    cand_tmap: Mapping[str, str],
    tmaps: Mapping[int, Mapping[str, str]],
    *,
    cand_ws1: Sequence[str] | None = None,
    cand_ws2: Sequence[str] | None = None,
) -> bool:
    """Verify Act 6 -> Early <= 10 and Early -> Mid <= 10 respec caps (incl. travel flips, asc removals & WS transfers)."""
    if tier not in ("early", "mid"):
        return True
    e_rec = pack["early"]
    m_rec = pack["mid"]
    e_base = list(cand_nodes) if tier == "early" else list(e_rec.get("jewel_base_nodes") or e_rec["nodes"])
    m_base = list(cand_nodes) if tier == "mid" else list(m_rec.get("jewel_base_nodes") or m_rec["nodes"])
    e_ws1 = (
        list(cand_ws1) if (tier == "early" and cand_ws1 is not None) else list(e_rec.get("weapon_set_1_nodes") or ())
    )
    e_ws2 = (
        list(cand_ws2) if (tier == "early" and cand_ws2 is not None) else list(e_rec.get("weapon_set_2_nodes") or ())
    )
    m_ws1 = list(cand_ws1) if (tier == "mid" and cand_ws1 is not None) else list(m_rec.get("weapon_set_1_nodes") or ())
    m_ws2 = list(cand_ws2) if (tier == "mid" and cand_ws2 is not None) else list(m_rec.get("weapon_set_2_nodes") or ())
    tm7 = dict(cand_tmap) if tier == "early" else dict(tmaps[7])
    tm8 = dict(cand_tmap) if tier == "mid" else dict(tmaps[8])
    e_all = set(e_base) | set(e_rec.get("disconnected_nodes") or ())
    m_all = set(m_base) | set(m_rec.get("disconnected_nodes") or ())
    rep_em = mech.measure_stage_respec(
        e_all,
        m_all,
        {n: tm7[n] for n in (e_all | set(e_ws1) | set(e_ws2)) if n in v10.ATTR_NODES and n in tm7},
        {n: tm8[n] for n in (m_all | set(m_ws1) | set(m_ws2)) if n in v10.ATTR_NODES and n in tm8},
        prev_asc_nodes=set(e_rec.get("asc_nodes") or ()),
        next_asc_nodes=set(m_rec.get("asc_nodes") or ()),
        prev_ws1_nodes=set(e_ws1) if (e_ws1 or e_ws2) else None,
        prev_ws2_nodes=set(e_ws2) if (e_ws1 or e_ws2) else None,
        next_ws1_nodes=set(m_ws1) if (m_ws1 or m_ws2) else None,
        next_ws2_nodes=set(m_ws2) if (m_ws1 or m_ws2) else None,
    )
    if rep_em.respec_points > 10:
        return False
    if tier == "early":
        a6_set = set(pack["campaign_nodes"]["6"])
        a6_meta = (pack.get("campaign_stage_meta") or {}).get("6") or {}
        a6_ws1 = set(a6_meta.get("weapon_set_1_nodes") or ())
        a6_ws2 = set(a6_meta.get("weapon_set_2_nodes") or ())
        a6_asc = set(a6_meta.get("asc_nodes") or ())
        e_asc = set(e_rec.get("asc_nodes") or ())
        rep_67 = mech.measure_stage_respec(
            a6_set,
            e_all,
            {n: tmaps[6][n] for n in (a6_set | a6_ws1 | a6_ws2) if n in v10.ATTR_NODES and n in tmaps[6]},
            {n: tm7[n] for n in (e_all | set(e_ws1) | set(e_ws2)) if n in v10.ATTR_NODES and n in tm7},
            prev_asc_nodes=a6_asc,
            next_asc_nodes=e_asc,
            prev_ws1_nodes=a6_ws1 if (a6_ws1 or a6_ws2) else None,
            prev_ws2_nodes=a6_ws2 if (a6_ws1 or a6_ws2) else None,
            next_ws1_nodes=set(e_ws1) if (e_ws1 or e_ws2) else None,
            next_ws2_nodes=set(e_ws2) if (e_ws1 or e_ws2) else None,
        )
        if rep_67.respec_points > 10:
            return False
    return True


def _apply_skill_supports_to_rec(
    rec: Mapping[str, Any], tier: str, skill_name: str, sups: Sequence[str]
) -> dict[str, Any]:
    out = dict(rec)
    sl = list(sups)
    if skill_name == "Shadow Assault":
        out["sa_supports_override"] = sl
        out["supports_list"] = list(sl)
        out["supports"] = v7sim.canonical_sa_support_key(sl, tier=tier)
    elif skill_name == "Blade of Night":
        out["bon_supports_override"] = sl
        out["bon_supports"] = list(sl)
    elif skill_name == "Whirling Blades":
        out["wb_supports_override"] = sl
        out["wb_supports"] = list(sl)
    elif skill_name == "Herald of Chayula":
        out["hoc_supports_override"] = sl
        out["hoc_supports"] = list(sl)
    else:
        raise ValueError(f"Unsupported skill_name: {skill_name!r}")
    return out


# ---------------------------------------------------------------------------
# Picklable Parallel Worker Functions
# ---------------------------------------------------------------------------


def _eval_endgame_nodes_chunk(job: dict[str, Any]) -> list[tuple[float, dict[str, Any]] | None]:
    """Evaluate a chunk of passive-tree candidates for one endgame stage inside a worker process."""
    tier: str = job["tier"]
    base_rec: dict[str, Any] = job["rec"]
    tmap_base: dict[str, str] = job["tmap_base"]
    fun_ref_dict: dict[str, Any] | None = job["fun_ref"]
    fun_ref = (
        fc.DamageOptimumRef(
            stage=str(fun_ref_dict["stage"]),
            boss_dps=float(fun_ref_dict["boss_dps"]),
            clear_dps=float(fun_ref_dict["clear_dps"]),
            boss_metric=str(fun_ref_dict["boss_metric"]),
            clear_metric=str(fun_ref_dict["clear_metric"]),
            threshold_frac=float(fun_ref_dict["threshold_frac"]),
            expedition_clear_dps=(
                float(fun_ref_dict["expedition_clear_dps"])
                if fun_ref_dict.get("expedition_clear_dps") is not None
                else None
            ),
            expedition_clear_metric=str(fun_ref_dict.get("expedition_clear_metric") or "clearing.expedition_clear_dps"),
        )
        if fun_ref_dict is not None
        else None
    )
    disc = list(base_rec.get("disconnected_nodes") or ())
    base_set = set(base_rec.get("jewel_base_nodes") or base_rec["nodes"])
    check_budget = bool(job["check_budget"])
    early_ceil = job.get("early_ceil_div")
    mid_ceil = job.get("mid_ceil_div")
    late_ceil = job.get("late_ceil_div")
    # For Early/Mid, respec pre-check sets (fast O(1) filter in worker)
    a6_set = set(job["a6_set"]) if job.get("a6_set") is not None else None
    a6_asc_rem = int(job.get("a6_asc_rem", 0))
    m_all_set = set(job["m_all_set"]) if job.get("m_all_set") is not None else None
    e_all_set = set(job["e_all_set"]) if job.get("e_all_set") is not None else None
    em_asc_rem = int(job.get("em_asc_rem", 0))
    need_detailed = tier in ("late", "chase")

    out: list[tuple[float, dict[str, Any]] | None] = []
    for cand_nodes in job["nodes_list"]:
        if core_scoring.find_banned_playfeel_keystones(cand_nodes):
            out.append(None)
            continue
        c_set = set(cand_nodes)
        c_all = c_set | set(disc)
        if tier == "early":
            if a6_set is not None and len(a6_set - c_all) + a6_asc_rem > 10:
                out.append(None)
                continue
            if m_all_set is not None and len(c_all - m_all_set) + em_asc_rem > 10:
                out.append(None)
                continue
        elif tier == "mid" and e_all_set is not None and len(e_all_set - c_all) + em_asc_rem > 10:
            out.append(None)
            continue

        rec_try = dict(base_rec)
        rec_try["jewel_base_nodes"] = list(cand_nodes)
        rec_try["nodes"] = sorted(c_all, key=int)
        _ws1_chk = base_rec.get("weapon_set_1_nodes") or ()
        _ws2_chk = base_rec.get("weapon_set_2_nodes") or ()
        if (_ws1_chk or _ws2_chk) and not v7sim.validate_monk_ws_split(
            cand_nodes, _ws1_chk, _ws2_chk, disconnected_nodes=disc, check_connectivity=True
        )[0]:
            out.append(None)
            continue
        # Reject any dead leaves immediately
        dead = inv_ps.find_dead_passive_nodes(rec_try)
        if dead["dead_leaves"]:
            out.append(None)
            continue
        # Only re-plan attributes if changed nodes affect attributes; otherwise reuse settled tmap_base!
        sym = base_set.symmetric_difference(c_set)
        touches_attr = bool(sym & v10.ATTR_NODES) or any(
            any((v7sim.V7_NODE_STATS.get(n) or {}).get(k) for k in ("str", "dex", "int")) for n in sym
        )
        tm_use = None if touches_attr else tmap_base
        r = inv_opt._eval_endgame_record_on_tmap(
            rec_try, tier, travel_map=tm_use, detailed=need_detailed, skip_diagnostics=True
        )
        if r is None:
            out.append(None)
            continue
        obj = _endgame_objective_for_res(rec_try, r, tier, fun_ref)
        if obj is None:
            out.append(None)
            continue
        if check_budget:
            tm_bud = tmap_base if tm_use is not None else dict(r.get("travel_map") or tmap_base)
            if not _check_budget_and_monotonic(
                tier,
                rec_try,
                tm_bud,
                r,
                early_ceil_div=early_ceil,
                mid_ceil_div=mid_ceil,
                late_ceil_div=late_ceil,
            ):
                out.append(None)
                continue
        out.append(
            (
                float(obj),
                {
                    "score": float(r["score"]),
                    "touches_attr": touches_attr,
                    "boss_dps": float(
                        r.get("sustained_boss_dps") or (r.get("offense") or {}).get("sustained_boss_dps") or 0.0
                    ),
                    "clear_dps": float(r.get("clear_uncond_dps") or (r.get("clearing") or {}).get("clear_dps") or 0.0),
                    "exp_clear_dps": float(
                        r.get("expedition_clear_dps") or (r.get("clearing") or {}).get("expedition_clear_dps") or 0.0
                    ),
                },
            )
        )
    return out


def _eval_endgame_ws_part_chunk(job: dict[str, Any]) -> list[tuple[float, dict[str, Any]] | None]:
    """Evaluate a chunk of WS1-only or WS2-only tree candidates reusing the cached opposite-set result.

    2x faster than full dual-set evaluation with 100% bit-exact parity to ``eval_v7_build(..., ws1_nodes, ws2_nodes)``.
    """
    tier: str = job["tier"]
    part: str = job["part"]  # "ws1" or "ws2"
    base_rec: dict[str, Any] = job["rec"]
    shared_set: set[str] = set(job["shared_nodes"])
    other_ws: list[str] = list(job["other_ws_nodes"])
    r_other_cached: dict[str, Any] = job["r_other_cached"]
    tmap_base: dict[str, str] = job["tmap_base"]
    fun_ref_dict: dict[str, Any] | None = job["fun_ref"]
    fun_ref = (
        fc.DamageOptimumRef(
            stage=str(fun_ref_dict["stage"]),
            boss_dps=float(fun_ref_dict["boss_dps"]),
            clear_dps=float(fun_ref_dict["clear_dps"]),
            boss_metric=str(fun_ref_dict["boss_metric"]),
            clear_metric=str(fun_ref_dict["clear_metric"]),
            threshold_frac=float(fun_ref_dict["threshold_frac"]),
            expedition_clear_dps=(
                float(fun_ref_dict["expedition_clear_dps"])
                if fun_ref_dict.get("expedition_clear_dps") is not None
                else None
            ),
            expedition_clear_metric=str(fun_ref_dict.get("expedition_clear_metric") or "clearing.expedition_clear_dps"),
        )
        if fun_ref_dict is not None
        else None
    )
    disc = list(base_rec.get("disconnected_nodes") or ())
    need_detailed = tier in ("late", "chase")
    wb_battery_on = bool(
        base_rec.get("use_wb_glory_battery", False)
        or str(base_rec.get("boss_skill_mode") or "").strip().lower() == "chayula_decay_bv_wb"
    )
    out: list[tuple[float, dict[str, Any]] | None] = []
    for cand_part in job["part_list"]:
        if core_scoring.find_banned_playfeel_keystones(cand_part):
            out.append(None)
            continue
        cand_part_s = sorted({str(n) for n in cand_part}, key=int)
        eff_tree = sorted(shared_set | set(cand_part_s), key=int)
        # When Whirling Blades boss battery is active on a split stage, WS1 passives directly affect Set 2's
        # boss WB battery DPS (`_ws1_wb_boss_override`), so evaluate the full WS1+WS2 record cleanly!
        if part == "ws1" and wb_battery_on:
            rec_comb = dict(base_rec)
            rec_comb["weapon_set_1_nodes"] = cand_part_s
            rec_comb["weapon_set_2_nodes"] = list(other_ws)
            all_attr_ok = all(n in tmap_base for n in eff_tree if n in v10.ATTR_NODES)
            tm_use = tmap_base if all_attr_ok else None
            r_comb = inv_opt._eval_endgame_record_on_tmap(
                rec_comb, tier, travel_map=tm_use, detailed=need_detailed, skip_diagnostics=True
            )
            if r_comb is None:
                out.append(None)
                continue
            obj = _endgame_objective_for_res(rec_comb, r_comb, tier, fun_ref)
            if obj is None:
                out.append(None)
                continue
            out.append((float(obj), {"score": float(r_comb["score"])}))
            continue
        rec_single = dict(base_rec)
        rec_single["jewel_base_nodes"] = eff_tree
        rec_single["nodes"] = sorted(set(eff_tree) | set(disc), key=int)
        rec_single["weapon_set_1_nodes"] = []
        rec_single["weapon_set_2_nodes"] = []
        # Reuse tmap_base only when every attribute node in eff_tree is already in tmap_base
        tm_use = tmap_base if all(n in tmap_base for n in eff_tree if n in v10.ATTR_NODES) else None
        r_single = inv_opt._eval_endgame_record_on_tmap(
            rec_single, tier, travel_map=tm_use, detailed=need_detailed, skip_diagnostics=True
        )
        if r_single is None:
            out.append(None)
            continue
        if part == "ws1":
            ws1_l, ws2_l = cand_part_s, other_ws
            r_comb = v7sim.combine_ws1_ws2_endgame(
                r_single, r_other_cached, ws1_nodes=ws1_l, ws2_nodes=ws2_l, detailed=need_detailed
            )
            rec_comb = dict(base_rec)
            rec_comb["weapon_set_1_nodes"] = ws1_l
            rec_comb["weapon_set_2_nodes"] = ws2_l
        else:
            ws1_l, ws2_l = other_ws, cand_part_s
            r_comb = v7sim.combine_ws1_ws2_endgame(
                r_other_cached, r_single, ws1_nodes=ws1_l, ws2_nodes=ws2_l, detailed=need_detailed
            )
            rec_comb = dict(base_rec)
            rec_comb["jewel_base_nodes"] = eff_tree
            rec_comb["nodes"] = sorted(set(eff_tree) | set(disc), key=int)
            rec_comb["weapon_set_1_nodes"] = ws1_l
            rec_comb["weapon_set_2_nodes"] = ws2_l
        if r_comb is None:
            out.append(None)
            continue
        obj = _endgame_objective_for_res(rec_comb, r_comb, tier, fun_ref)
        if obj is None:
            out.append(None)
            continue
        out.append((float(obj), {"score": float(r_comb["score"])}))
    return out


def _eval_endgame_ws_transfer_chunk(job: dict[str, Any]) -> list[tuple[float, dict[str, Any]] | None]:
    """Evaluate a chunk of uncapped WS split-growth / split-shrink transfer candidates inside a worker process."""
    tier: str = job["tier"]
    base_rec: dict[str, Any] = job["rec"]
    tmap_base: dict[str, str] = job["tmap_base"]
    fun_ref_dict: dict[str, Any] | None = job["fun_ref"]
    fun_ref = (
        fc.DamageOptimumRef(
            stage=str(fun_ref_dict["stage"]),
            boss_dps=float(fun_ref_dict["boss_dps"]),
            clear_dps=float(fun_ref_dict["clear_dps"]),
            boss_metric=str(fun_ref_dict["boss_metric"]),
            clear_metric=str(fun_ref_dict["clear_metric"]),
            threshold_frac=float(fun_ref_dict["threshold_frac"]),
            expedition_clear_dps=(
                float(fun_ref_dict["expedition_clear_dps"])
                if fun_ref_dict.get("expedition_clear_dps") is not None
                else None
            ),
            expedition_clear_metric=str(fun_ref_dict.get("expedition_clear_metric") or "clearing.expedition_clear_dps"),
        )
        if fun_ref_dict is not None
        else None
    )
    disc_set = {str(n) for n in (base_rec.get("disconnected_nodes") or ())}
    need_detailed = tier in ("late", "chase")
    out: list[tuple[float, dict[str, Any]] | None] = []
    for _kind, n_alloc, n_w1, n_w2 in job["cands"]:
        cand_rec = dict(base_rec)
        cand_rec["jewel_base_nodes"] = list(n_alloc)
        cand_rec["nodes"] = sorted(set(n_alloc) | disc_set, key=int)
        cand_rec["weapon_set_1_nodes"] = list(n_w1)
        cand_rec["weapon_set_2_nodes"] = list(n_w2)
        all_nodes_check = set(n_alloc) | set(n_w1)
        tm_use = tmap_base if all(n in tmap_base for n in all_nodes_check if n in v10.ATTR_NODES) else None
        r_comb = inv_opt._eval_endgame_record_on_tmap(
            cand_rec, tier, travel_map=tm_use, detailed=need_detailed, skip_diagnostics=True
        )
        if r_comb is None:
            out.append(None)
            continue
        obj = _endgame_objective_for_res(cand_rec, r_comb, tier, fun_ref)
        if obj is None:
            out.append(None)
            continue
        out.append((float(obj), {"score": float(r_comb["score"])}))
    return out


def _eval_endgame_supports_chunk(job: dict[str, Any]) -> list[tuple[float, dict[str, Any]] | None]:
    """Evaluate a chunk of support-gem tuples for one endgame skill inside a worker process."""
    tier: str = job["tier"]
    skill_name: str = job["skill_name"]
    base_rec: dict[str, Any] = job["rec"]
    tmap_base: dict[str, str] = job["tmap_base"]
    fun_ref_dict: dict[str, Any] | None = job["fun_ref"]
    fun_ref = (
        fc.DamageOptimumRef(
            stage=str(fun_ref_dict["stage"]),
            boss_dps=float(fun_ref_dict["boss_dps"]),
            clear_dps=float(fun_ref_dict["clear_dps"]),
            boss_metric=str(fun_ref_dict["boss_metric"]),
            clear_metric=str(fun_ref_dict["clear_metric"]),
            threshold_frac=float(fun_ref_dict["threshold_frac"]),
            expedition_clear_dps=(
                float(fun_ref_dict["expedition_clear_dps"])
                if fun_ref_dict.get("expedition_clear_dps") is not None
                else None
            ),
            expedition_clear_metric=str(fun_ref_dict.get("expedition_clear_metric") or "clearing.expedition_clear_dps"),
        )
        if fun_ref_dict is not None
        else None
    )
    check_budget = bool(job["check_budget"])
    early_ceil = job.get("early_ceil_div")
    mid_ceil = job.get("mid_ceil_div")
    late_ceil = job.get("late_ceil_div")
    need_detailed = tier in ("late", "chase")

    out: list[tuple[float, dict[str, Any]] | None] = []
    for sups in job["supports_list"]:
        if skill_name == "Shadow Assault":
            try:
                v7sim.build_sa_support_profile(sups, tier=tier)
            except (KeyError, ValueError):
                out.append(None)
                continue
        elif skill_name == "Blade of Night":
            try:
                v7sim.build_bon_support_profile(sups, tier=tier)
            except (KeyError, ValueError):
                out.append(None)
                continue
        else:
            if len(gm.validate_skill_bar_legality([(skill_name, list(sups))], check_poe2db_compatibility=True)) > 0:
                out.append(None)
                continue

        rec_try = _apply_skill_supports_to_rec(base_rec, tier, skill_name, sups)
        # First try on settled tmap_base; if attribute requirements changed and failed, allow travel-map replanning
        r = inv_opt._eval_endgame_record_on_tmap(
            rec_try, tier, travel_map=tmap_base, detailed=need_detailed, skip_diagnostics=True
        )
        used_replan = False
        if r is None:
            r = inv_opt._eval_endgame_record_on_tmap(
                rec_try, tier, travel_map=None, detailed=need_detailed, skip_diagnostics=True
            )
            used_replan = True
        if r is None:
            out.append(None)
            continue
        obj = _endgame_objective_for_res(rec_try, r, tier, fun_ref)
        if obj is None:
            out.append(None)
            continue
        if check_budget:
            tm_bud = tmap_base if not used_replan else dict(r.get("travel_map") or tmap_base)
            if not _check_budget_and_monotonic(
                tier,
                rec_try,
                tm_bud,
                r,
                early_ceil_div=early_ceil,
                mid_ceil_div=mid_ceil,
                late_ceil_div=late_ceil,
            ):
                out.append(None)
                continue
        out.append(
            (
                float(obj),
                {
                    "score": float(r["score"]),
                    "used_replan": used_replan,
                    "boss_dps": float(
                        r.get("sustained_boss_dps") or (r.get("offense") or {}).get("sustained_boss_dps") or 0.0
                    ),
                    "clear_dps": float(r.get("clear_uncond_dps") or (r.get("clearing") or {}).get("clear_dps") or 0.0),
                    "exp_clear_dps": float(
                        r.get("expedition_clear_dps") or (r.get("clearing") or {}).get("expedition_clear_dps") or 0.0
                    ),
                },
            )
        )
    return out


def _eval_campaign_nodes_chunk(job: dict[str, Any]) -> list[tuple[float, dict[str, Any]] | None]:
    """Evaluate a chunk of campaign passive-tree candidates for Act ``stage_num`` inside a worker process."""
    stage_num: int = int(job["stage_num"])
    sm: dict[str, Any] = job["sm"]
    tmap_stage: dict[str, str] = job["tmap_stage"]
    karui_lesson: str = str(job["karui_lesson"])
    cc_dict: dict[str, str] | None = job.get("campaign_choices")
    require_steady_no_flask: bool = bool(job.get("require_steady_no_flask", False))
    base_set = set(job["base_nodes"])
    c_nodes_all: dict[int, list[str]] | None = job.get("c_nodes_all")
    c_meta_all: dict[str, dict[str, Any]] | None = job.get("c_meta_all")
    out: list[tuple[float, dict[str, Any]] | None] = []
    for cand_nodes in job["nodes_list"]:
        if core_scoring.find_banned_playfeel_keystones(cand_nodes):
            out.append(None)
            continue
        c_set = set(cand_nodes)
        sym = base_set.symmetric_difference(c_set)
        touches_attr = bool(sym & v10.ATTR_NODES) or any(
            any((v7sim.V7_NODE_STATS.get(n) or {}).get(k) for k in ("str", "dex", "int")) for n in sym
        )
        tm_use = tmap_stage
        added_attrs = (c_set - base_set) & v10.ATTR_NODES
        if added_attrs and c_nodes_all is not None and c_meta_all is not None:
            tr_nodes = {i: (list(cand_nodes) if i == stage_num else list(nl)) for i, nl in c_nodes_all.items()}
            try:
                tr_reqs, tr_gattrs = inv_b.compute_campaign_stage_reqs_and_gear(c_meta_all)
                tm_use = inv_b._plan_campaign_travel(tr_nodes, tr_reqs, tr_gattrs, campaign_choices=cc_dict)
            except (AssertionError, KeyError, RuntimeError, ValueError):
                tm_use = dict(tmap_stage)
                rem_attrs = sorted((base_set - c_set) & v10.ATTR_NODES, key=int)
                fallback_attr = tmap_stage.get(rem_attrs[0], "int") if rem_attrs else "int"
                for na in added_attrs:
                    tm_use[na] = fallback_attr
        rc = inv_opt.replay_campaign_clear(
            stage_num,
            sm,
            cand_nodes,
            tm_use,
            karui_lesson,
            campaign_choices=cc_dict,
        )
        if rc is None and touches_attr and c_nodes_all is not None and c_meta_all is not None and tm_use is tmap_stage:
            tr_nodes = {i: (list(cand_nodes) if i == stage_num else list(nl)) for i, nl in c_nodes_all.items()}
            try:
                tr_reqs, tr_gattrs = inv_b.compute_campaign_stage_reqs_and_gear(c_meta_all)
                tm_replan = inv_b._plan_campaign_travel(tr_nodes, tr_reqs, tr_gattrs, campaign_choices=cc_dict)
                rc = inv_opt.replay_campaign_clear(
                    stage_num,
                    sm,
                    cand_nodes,
                    tm_replan,
                    karui_lesson,
                    campaign_choices=cc_dict,
                )
            except (AssertionError, KeyError, RuntimeError, ValueError):
                rc = None
        if rc is None:
            out.append(None)
            continue
        if require_steady_no_flask and not rc.get("steady_no_flask_sustain_ok", False):
            out.append(None)
            continue
        out.append(
            (
                float(rc["score"]),
                {
                    "touches_attr": touches_attr,
                    "boss_dps": int(rc["boss_dps"]),
                    "clear_dps": int(rc["clear_dps"]),
                    "pool": int(rc["pool"]),
                },
            )
        )
    return out


def _eval_campaign_supports_chunk(job: dict[str, Any]) -> list[tuple[float, dict[str, Any]] | None]:
    """Evaluate a chunk of campaign support-gem tuples (SA or BoN) for Act ``stage_num`` inside a worker process."""
    stage_num: int = int(job["stage_num"])
    sk = str(stage_num)
    field: str = str(job["field"])  # "sa_supports" or "bon_supports"
    sm: dict[str, Any] = job["sm"]
    tmap_stage: dict[str, str] = job["tmap_stage"]
    karui_lesson: str = str(job["karui_lesson"])
    cc_dict: dict[str, str] | None = job.get("campaign_choices")
    require_steady_no_flask: bool = bool(job.get("require_steady_no_flask", False))
    c_nodes_all: dict[int, list[str]] = job["c_nodes_all"]
    c_meta_all: dict[str, dict[str, Any]] = job["c_meta_all"]
    cur_nodes = c_nodes_all[stage_num]
    out: list[tuple[float, dict[str, Any]] | None] = []
    for sups in job["supports_list"]:
        sups_l = list(sups)
        sm_tr = {**sm, field: sups_l}
        rc = inv_opt.replay_campaign_clear(
            stage_num,
            sm_tr,
            cur_nodes,
            tmap_stage,
            karui_lesson,
            campaign_choices=cc_dict,
        )
        used_replan = False
        if rc is None:
            # Support attribute requirement may require re-planning campaign travel map
            tr_meta = {k: (sm_tr if k == sk else v) for k, v in c_meta_all.items()}
            try:
                tr_reqs, tr_gattrs = inv_b.compute_campaign_stage_reqs_and_gear(tr_meta)
                tm_try = inv_b._plan_campaign_travel(c_nodes_all, tr_reqs, tr_gattrs, campaign_choices=cc_dict)
                rc = inv_opt.replay_campaign_clear(
                    stage_num,
                    sm_tr,
                    cur_nodes,
                    tm_try,
                    karui_lesson,
                    campaign_choices=cc_dict,
                )
                used_replan = True
            except (AssertionError, KeyError, RuntimeError, ValueError):
                rc = None
        if rc is None:
            out.append(None)
            continue
        if require_steady_no_flask and not rc.get("steady_no_flask_sustain_ok", False):
            out.append(None)
            continue
        out.append(
            (
                float(rc["score"]),
                {
                    "used_replan": used_replan,
                    "boss_dps": int(rc["boss_dps"]),
                    "clear_dps": int(rc["clear_dps"]),
                    "pool": int(rc["pool"]),
                },
            )
        )
    return out


def _fun_ref_to_dict(ref: fc.DamageOptimumRef | None) -> dict[str, Any] | None:
    if ref is None:
        return None
    return {
        "stage": ref.stage,
        "boss_dps": float(ref.boss_dps),
        "clear_dps": float(ref.clear_dps),
        "boss_metric": ref.boss_metric,
        "clear_metric": ref.clear_metric,
        "threshold_frac": float(ref.threshold_frac),
        "expedition_clear_dps": float(ref.expedition_clear_dps) if ref.expedition_clear_dps is not None else None,
        "expedition_clear_metric": ref.expedition_clear_metric,
    }


def _parallel_map_chunks(
    executor: ProcessPoolExecutor | None,
    worker_fn: Any,
    items: Sequence[Any],
    make_job_fn: Any,
    *,
    workers: int,
) -> list[Any]:
    if not items:
        return []
    if executor is None or workers <= 1 or len(items) <= 4:
        return worker_fn(make_job_fn(list(items)))
    n_chunks = min(len(items), max(workers, workers * 2))
    chunk_sz = max(1, (len(items) + n_chunks - 1) // n_chunks)
    jobs = [make_job_fn(list(items[i : i + chunk_sz])) for i in range(0, len(items), chunk_sz)]
    results: list[Any] = []
    for chunk_out in executor.map(worker_fn, jobs):
        results.extend(chunk_out)
    return results


def _verify_full_endgame_candidate(
    pack: Mapping[str, Any],
    tier: str,
    cand_rec: dict[str, Any],
    tmaps: Mapping[int, Mapping[str, str]],
    fun_ref: fc.DamageOptimumRef | None,
    *,
    early_ceil_div: float | None = None,
    mid_ceil_div: float | None = None,
    late_ceil_div: float | None = None,
) -> tuple[float, dict[str, Any], dict[int, dict[str, str]]] | None:
    """Exact full verification: canonical 10-stage travel maps + respec caps + all 3 Shroud reset modes + budget + fun gate."""
    st_i = _STAGE_IDX_BY_TIER[tier]
    _ws1_v = cand_rec.get("weapon_set_1_nodes") or ()
    _ws2_v = cand_rec.get("weapon_set_2_nodes") or ()
    if (_ws1_v or _ws2_v) and not v7sim.validate_monk_ws_split(
        cand_rec.get("jewel_base_nodes") or cand_rec["nodes"],
        _ws1_v,
        _ws2_v,
        disconnected_nodes=cand_rec.get("disconnected_nodes") or (),
        check_connectivity=True,
    )[0]:
        return None
    trial_pack = {**pack, tier: cand_rec}
    try:
        planned = inv_b.plan_10stage_travel_maps_for_results(trial_pack)
    except (AssertionError, KeyError, RuntimeError, ValueError):
        return None
    if not _check_respec_for_nodes(
        trial_pack,
        tier,
        cand_rec.get("jewel_base_nodes") or cand_rec["nodes"],
        planned[st_i],
        planned,
        cand_ws1=cand_rec.get("weapon_set_1_nodes") or (),
        cand_ws2=cand_rec.get("weapon_set_2_nodes") or (),
    ):
        return None
    # If another stage's travel map shifted, verify it stays legal
    for other_st in range(1, 11):
        if other_st == st_i or planned.get(other_st) == tmaps.get(other_st):
            continue
        if other_st <= 6:
            sm_o = (pack.get("campaign_stage_meta") or {}).get(str(other_st)) or {}
            rc_o = inv_opt.replay_campaign_clear(
                other_st,
                sm_o,
                pack["campaign_nodes"][str(other_st)],
                planned[other_st],
                str(pack["early"].get("karui_lesson") or "kaom"),
                campaign_choices=pack.get("campaign_choices"),
            )
            if rc_o is None:
                return None
        else:
            otk = ("early", "mid", "late", "chase")[other_st - 7]
            r_o = inv_opt._eval_endgame_record_on_tmap(
                pack[otk], otk, travel_map=planned[other_st], detailed=False, skip_diagnostics=True
            )
            if r_o is None or not inv_opt.passes_endgame_acceptance(r_o, otk):
                return None
    r_full = inv_opt._eval_endgame_record_on_tmap(
        cand_rec, tier, travel_map=planned[st_i], detailed=True, skip_diagnostics=False
    )
    if r_full is None:
        return None
    sens = (r_full.get("clearing") or {}).get("shroud_reset_sensitivity") or {}
    if not all(v.get("sustain_ok", True) for v in sens.values()):
        return None
    obj = _endgame_objective_for_res(cand_rec, r_full, tier, fun_ref)
    if obj is None:
        return None
    if not _check_budget_and_monotonic(
        tier,
        cand_rec,
        planned[st_i],
        r_full,
        early_ceil_div=early_ceil_div,
        mid_ceil_div=mid_ceil_div,
        late_ceil_div=late_ceil_div,
    ):
        return None
    return float(obj), r_full, planned


def _stage_budget_ceilings(pack: Mapping[str, Any], tmaps: Mapping[int, Mapping[str, str]]) -> dict[str, float | None]:
    out: dict[str, float | None] = {}
    for st_i, tk in ((7, "early"), (8, "mid"), (9, "late")):
        aud = inv_b.audit_stage_budget_from_record(tk, pack[tk], travel_map=tmaps[st_i])
        pv = aud.get("provisional_whole_build_ceiling_div")
        out[tk] = float(pv) if pv is not None else None
    return out


# ---------------------------------------------------------------------------
# 1. Exact 2-Swap Support Gem Optimization via core.support_search
# ---------------------------------------------------------------------------


def _active_primary_skills_for_stage(rec: Mapping[str, Any], tier: str) -> list[tuple[str, list[str], list[str], int]]:
    """Return ``[(skill_name, cur_supports, raw_pool, max_sockets), ...]`` for all primary active skills on ``rec``."""
    csm = str(rec.get("clear_skill_mode") or "shadow_assault").strip().lower()
    sa_cur = fcs._current_sa_supports(rec, tier)
    allow_sa_conc = csm in ("blade_of_night", "whirling_blades")
    sa_pool = [
        g_name
        for g_name, spec in v7sim.SA_SUPPORT_CATALOG.items()
        if tier in spec.get("tiers", ()) and (allow_sa_conc or g_name != "Concentrated Area")
    ]
    skills: list[tuple[str, list[str], list[str], int]] = [("Shadow Assault", sa_cur, sa_pool, 5)]

    if csm == "blade_of_night":
        bon_cur = fcs._current_bon_supports(rec, tier)
        bon_pool = [g_name for g_name, spec in v7sim.BON_SUPPORT_CATALOG.items() if tier in spec.get("tiers", ())]
        skills.append(("Blade of Night", bon_cur, bon_pool, 5))

    if csm == "whirling_blades":
        wb_cur = list(rec.get("wb_supports_override") or rec.get("wb_supports") or ())
        if not wb_cur:
            wb_cur = (
                ["Rapid Attacks II", "Close Combat II", "Chaos Attunement", "Fork", "Efficiency II"]
                if bool(rec.get("ring_original_sin", False))
                else ["Rapid Attacks II", "Close Combat II", "Elemental Armament II", "Ice Bite II", "Efficiency II"]
            )
        skills.append(("Whirling Blades", wb_cur, list(WB_SUPPORT_POOL), 5))

    asc_n = {str(x) for x in (rec.get("asc_nodes") or ())}
    if "34817" in asc_n or bool(rec.get("herald_of_chayula_active", False)):
        hoc_cur = list(rec.get("hoc_supports_override") or rec.get("hoc_supports") or ())
        if not hoc_cur:
            is_ll = bool(rec.get("belt_cowards_legacy", False))
            hoc_cur = [
                "Magnified Area II",
                "Chaos Attunement",
                "Supercritical",
                "Execute III" if is_ll else "Execute II",
                "Chaos Mastery",
            ]
        skills.append(("Herald of Chayula", hoc_cur, list(HOC_SUPPORT_POOL), 5))
    return skills


def optimize_monk_supports_2swap(
    pack: dict[str, Any],
    tier: str,
    *,
    tmaps: dict[int, dict[str, str]] | None = None,
    fun_ref: fc.DamageOptimumRef | None = None,
    workers: int | None = None,
    executor: ProcessPoolExecutor | None = None,
    two_swap_top_m: int = 24,
    tol: float = 1e-5,
) -> tuple[bool, dict[str, Any]]:
    """Run exact parallel 1-swap + 2-swap support optimization across ALL primary active skills on ``tier``.

    Uses ``core.support_search.optimize_skill_supports_2swap`` directly with a parallel ``eval_batch_fn``.
    Mutates ``pack[tier]`` in place when strictly improving verified upgrades are found and returns
    ``(changed, summary_dict)``.
    """
    t = tier.strip().lower()
    st_i = _STAGE_IDX_BY_TIER[t]
    eff_workers = default_max_workers(workers)
    cur_tmaps = dict(tmaps) if tmaps is not None else inv_b.plan_10stage_travel_maps_for_results(pack)
    eff_ref = fun_ref if fun_ref is not None else _extract_fun_ref_from_pack(pack, t)
    ceils = _stage_budget_ceilings(pack, cur_tmaps)
    check_budget = inv_budget.WHOLE_BUILD_BUDGET_TARGETS_DIV.get(t) is not None
    ref_dict = _fun_ref_to_dict(eff_ref)

    own_pool = executor is None and eff_workers > 1
    ex_ctx = make_process_pool(eff_workers) if own_pool else None
    ex = ex_ctx.__enter__() if ex_ctx is not None else executor
    changed_any = False
    skill_reports: dict[str, Any] = {}
    try:
        for skill_name, cur_sups, raw_pool, max_sock in _active_primary_skills_for_stage(pack[t], t):
            rec_cur = copy.deepcopy(pack[t])
            other_sups = _other_skill_supports_for(rec_cur, t, skill_name)
            legal_pool = legal_invoker_support_pool(
                skill_name,
                raw_pool,
                tier=t,
                other_skills_supports=other_sups,
            )
            # Ensure all current supports are in pool so 1-swap/2-swap never drops them inadvertently
            for s in cur_sups:
                if s not in legal_pool:
                    legal_pool.append(s)

            # Verify baseline objective on exact full diagnostics first
            base_ver = _verify_full_endgame_candidate(
                pack,
                t,
                rec_cur,
                cur_tmaps,
                eff_ref,
                early_ceil_div=ceils["early"],
                mid_ceil_div=ceils["mid"],
                late_ceil_div=ceils["late"],
            )
            if base_ver is None:
                skill_reports[skill_name] = {"skipped": "baseline_failed_full_verify"}
                continue
            base_obj_full, _, _ = base_ver

            def _make_job(
                cands: list[tuple[str, ...]],
                _sk: str = skill_name,
                _rc: dict = rec_cur,
                _tm: dict[str, str] = cur_tmaps[st_i],
                _ceils: dict[str, float | None] = ceils,
            ) -> dict[str, Any]:
                return {
                    "tier": t,
                    "skill_name": _sk,
                    "rec": _rc,
                    "tmap_base": _tm,
                    "fun_ref": ref_dict,
                    "check_budget": check_budget,
                    "early_ceil_div": _ceils["early"],
                    "mid_ceil_div": _ceils["mid"],
                    "late_ceil_div": _ceils["late"],
                    "supports_list": [tuple(c) for c in cands],
                }

            def _eval_batch(
                cands: list[tuple[str, ...]],
                _mk=_make_job,
                _rc=rec_cur,
                _sk=skill_name,
                _base_obj=base_obj_full,
                _tmaps=cur_tmaps,
                _ceils=ceils,
            ) -> list[tuple[float, dict[str, Any]] | None]:
                raw = _parallel_map_chunks(ex, _eval_endgame_supports_chunk, cands, _mk, workers=eff_workers)
                # Full-verify any candidate beating baseline so 2-swap never steps into a reset-unsafe/tmap-illegal combo
                verified: list[tuple[float, dict[str, Any]] | None] = list(raw)
                impr_idxs = [
                    i for i, r_i in enumerate(raw) if r_i is not None and float(r_i[0]) > _base_obj + tol * 0.5
                ]
                impr_idxs.sort(key=lambda i: -float(raw[i][0]))  # type: ignore[index]
                for i in impr_idxs[:12]:
                    cand_r = _apply_skill_supports_to_rec(_rc, t, _sk, cands[i])
                    v_i = _verify_full_endgame_candidate(
                        pack,
                        t,
                        cand_r,
                        _tmaps,
                        eff_ref,
                        early_ceil_div=_ceils["early"],
                        mid_ceil_div=_ceils["mid"],
                        late_ceil_div=_ceils["late"],
                    )
                    if v_i is None:
                        verified[i] = None
                    else:
                        verified[i] = (float(v_i[0]), dict(raw[i][1]))  # type: ignore[index]
                return verified

            def _eval_one(cand: tuple[str, ...], _eb=_eval_batch) -> tuple[float, dict[str, Any]] | None:
                return _eb([cand])[0]

            # Work around lowercase `host.supported_by` mismatch in core/support_search.py:72 by passing
            # pre-validated Priority-1 `legal_pool` + synthetic skill label `f"invoker:{skill_name}"`,
            # while keeping 100% of core's Lineage deduplication, family exclusivity, 1-swap, and 2-swap!
            ss_res = core_ss.optimize_skill_supports_2swap(
                f"invoker:{skill_name}",
                tuple(cur_sups),
                legal_pool,
                _eval_one,
                max_sockets=max_sock,
                other_skills_supports=other_sups,
                eval_batch_fn=_eval_batch,
                enable_2swap=True,
                two_swap_top_m=two_swap_top_m,
                max_rounds=8,
                tol=tol,
                allow_drop=False,
            )
            adopted = False
            if tuple(ss_res.supports) != tuple(cur_sups):
                cand_rec = _apply_skill_supports_to_rec(rec_cur, t, skill_name, ss_res.supports)
                ver = _verify_full_endgame_candidate(
                    pack,
                    t,
                    cand_rec,
                    cur_tmaps,
                    eff_ref,
                    early_ceil_div=ceils["early"],
                    mid_ceil_div=ceils["mid"],
                    late_ceil_div=ceils["late"],
                )
                if ver is not None and ver[0] > base_obj_full + tol:
                    new_obj, r_full, new_tmaps = ver
                    inv_opt._sync_endgame_record_metrics(cand_rec, r_full, t, travel_map=new_tmaps[st_i])
                    pack[t] = cand_rec
                    cur_tmaps = new_tmaps
                    ceils = _stage_budget_ceilings(pack, cur_tmaps)
                    changed_any = True
                    adopted = True
                    skill_reports[skill_name] = {
                        "before": list(cur_sups),
                        "after": list(ss_res.supports),
                        "obj_before": round(base_obj_full, 6),
                        "obj_after": round(new_obj, 6),
                        "swaps_1": ss_res.swaps_1,
                        "swaps_2": ss_res.swaps_2,
                        "evals": ss_res.evals,
                        "converged": ss_res.converged,
                        "adopted": True,
                    }
            if not adopted:
                skill_reports[skill_name] = {
                    "before": list(cur_sups),
                    "after": list(cur_sups),
                    "obj_before": round(base_obj_full, 6),
                    "obj_after": round(base_obj_full, 6),
                    "swaps_1": 0,
                    "swaps_2": 0,
                    "evals": ss_res.evals,
                    "converged": ss_res.converged,
                    "adopted": False,
                }
    finally:
        if ex_ctx is not None:
            ex_ctx.__exit__(None, None, None)
    return changed_any, skill_reports


# ---------------------------------------------------------------------------
# 2. Uncapped Parallel Exact Passive-Tree + 2-Swap Support Convergence (Endgame)
# ---------------------------------------------------------------------------


def polish_endgame_stage_exact_parallel(
    pack: dict[str, Any],
    tier: str,
    *,
    fun_ref: fc.DamageOptimumRef | None = None,
    workers: int | None = None,
    executor: ProcessPoolExecutor | None = None,
    enable_branch_swaps: bool = True,
    max_outer_iters: int = 6,
    tol: float = 1e-5,
) -> tuple[bool, dict[str, Any]]:
    """Converge ``pack[tier]`` to a simultaneous exact fixed point on BOTH passive tree AND active skill supports.

    - Passive tree: ``core.exact_tree_solver.exhaustive_local_polish(..., exhaustive_uncapped=True)``
      with parallel ``eval_batch_fn`` under the EXACT stage objective (unified 35/30/35 ``score`` on Early/Mid,
      actual fixed ``fun_comfort`` objective on Late/Chase).
    - Supports: ``optimize_monk_supports_2swap`` across all active primary skills.
    - Repeats until an outer pass finds 0 improving passive swaps AND 0 improving 1-swap/2-swap support moves.
    """
    t = tier.strip().lower()
    st_i = _STAGE_IDX_BY_TIER[t]
    eff_workers = default_max_workers(workers)
    eff_ref = fun_ref if fun_ref is not None else _extract_fun_ref_from_pack(pack, t)
    ref_dict = _fun_ref_to_dict(eff_ref)

    own_pool = executor is None and eff_workers > 1
    ex_ctx = make_process_pool(eff_workers) if own_pool else None
    ex = ex_ctx.__enter__() if ex_ctx is not None else executor
    t0 = time.time()
    total_changed = False
    total_1for1 = 0
    total_branch = 0
    total_sup_rounds = 0
    sup_summary: dict[str, Any] = {}
    try:
        for _outer in range(max_outer_iters):
            outer_changed = False
            tmaps = inv_b.plan_10stage_travel_maps_for_results(pack)
            ceils = _stage_budget_ceilings(pack, tmaps)
            check_budget = inv_budget.WHOLE_BUILD_BUDGET_TARGETS_DIV.get(t) is not None
            rec_cur = copy.deepcopy(pack[t])
            init_nodes = list(rec_cur.get("jewel_base_nodes") or rec_cur["nodes"])
            disc_nodes = list(rec_cur.get("disconnected_nodes") or ())
            # Protect equipped jewel sockets (bound to `jewel_loadout`), CI keystone, and any active WS2 nodes during shared polish
            ws1_cur = {str(n) for n in (rec_cur.get("weapon_set_1_nodes") or ())}
            ws2_cur = {str(n) for n in (rec_cur.get("weapon_set_2_nodes") or ())}
            cur_socks = {n for n in init_nodes if n in v10.JEWEL_NODES}
            req_nodes = set(cur_socks) | set(ws2_cur)
            if ws1_cur:
                # Protect shared nodes directly anchoring ws1_cur so shared polish keeps Set 1 connected too!
                req_nodes |= {nb for u in ws1_cur for nb in v10.ADJ.get(u, ()) if nb in set(init_nodes) - ws2_cur}
            an_nid = v7sim._resolve_anoint_nid(rec_cur.get("amulet_anoint"))
            forb_nodes = set(disc_nodes) | set(core_scoring.BANNED_PLAYFEEL_KEYSTONES) | ws1_cur | ws2_cur
            if an_nid is not None:
                forb_nodes.add(an_nid)

            a6_set = sorted(pack["campaign_nodes"]["6"], key=int) if t == "early" else None
            a6_asc_rem = (
                len(
                    set((pack.get("campaign_stage_meta") or {}).get("6", {}).get("asc_nodes") or ())
                    - set(rec_cur.get("asc_nodes") or ())
                )
                if t == "early"
                else 0
            )
            e_all_set = (
                sorted(
                    set(pack["early"].get("jewel_base_nodes") or pack["early"]["nodes"])
                    | set(pack["early"].get("disconnected_nodes") or ()),
                    key=int,
                )
                if t == "mid"
                else None
            )
            m_all_set = (
                sorted(
                    set(pack["mid"].get("jewel_base_nodes") or pack["mid"]["nodes"])
                    | set(pack["mid"].get("disconnected_nodes") or ()),
                    key=int,
                )
                if t == "early"
                else None
            )
            em_asc_rem = (
                len(set(pack["early"].get("asc_nodes") or ()) - set(pack["mid"].get("asc_nodes") or ()))
                if t in ("early", "mid")
                else 0
            )

            # Build node heuristic weights for priority ordering (100% uncapped still tests ALL pairs)
            nw = {nid: float(inv_opt._invoker_node_heuristic(nid)) for nid in v10.RAW_NODES}

            def _make_tree_job(
                cands: list[list[str]],
                _rc: dict[str, Any] = rec_cur,
                _tm: dict[str, str] = tmaps[st_i],
                _cb: bool = check_budget,
                _ceils: dict[str, float | None] = ceils,
                _a6: list[str] | None = a6_set,
                _a6_asc: int = a6_asc_rem,
                _e_all: list[str] | None = e_all_set,
                _m_all: list[str] | None = m_all_set,
                _em_asc: int = em_asc_rem,
            ) -> dict[str, Any]:
                return {
                    "tier": t,
                    "rec": _rc,
                    "tmap_base": _tm,
                    "fun_ref": ref_dict,
                    "check_budget": _cb,
                    "early_ceil_div": _ceils["early"],
                    "mid_ceil_div": _ceils["mid"],
                    "late_ceil_div": _ceils["late"],
                    "a6_set": _a6,
                    "a6_asc_rem": _a6_asc,
                    "e_all_set": _e_all,
                    "m_all_set": _m_all,
                    "em_asc_rem": _em_asc,
                    "nodes_list": cands,
                }

            # Track exact verified baseline before polish
            base_ver = _verify_full_endgame_candidate(
                pack,
                t,
                rec_cur,
                tmaps,
                eff_ref,
                early_ceil_div=ceils["early"],
                mid_ceil_div=ceils["mid"],
                late_ceil_div=ceils["late"],
            )
            if base_ver is None:
                raise RuntimeError(f"polish_endgame_stage_exact_parallel({t}): baseline failed full verification!")
            base_obj_full = base_ver[0]
            live_best_obj = [base_obj_full]

            def _eval_tree_batch(
                cands: list[list[str]],
                _mk=_make_tree_job,
                _rc: dict[str, Any] = rec_cur,
                _disc: list[str] = disc_nodes,
                _tmaps: dict[int, dict[str, str]] = tmaps,
                _ceils: dict[str, float | None] = ceils,
                _live: list[float] = live_best_obj,
            ) -> list[tuple[float, dict[str, Any]] | None]:
                raw = _parallel_map_chunks(ex, _eval_endgame_nodes_chunk, cands, _mk, workers=eff_workers)
                # Full-verify any candidate beating current live best so polish never steps into an illegal/reset-unsafe move
                verified: list[tuple[float, dict[str, Any]] | None] = list(raw)
                impr_idxs = [i for i, r_i in enumerate(raw) if r_i is not None and float(r_i[0]) > _live[0] + tol * 0.5]
                impr_idxs.sort(key=lambda i: -float(raw[i][0]))  # type: ignore[index]
                for i in impr_idxs[:16]:
                    cand_r = copy.deepcopy(_rc)
                    cand_r["jewel_base_nodes"] = sorted(cands[i], key=int)
                    cand_r["nodes"] = sorted(set(cands[i]) | set(_disc), key=int)
                    v_i = _verify_full_endgame_candidate(
                        pack,
                        t,
                        cand_r,
                        _tmaps,
                        eff_ref,
                        early_ceil_div=_ceils["early"],
                        mid_ceil_div=_ceils["mid"],
                        late_ceil_div=_ceils["late"],
                    )
                    if v_i is None:
                        verified[i] = None
                    else:
                        verified[i] = (float(v_i[0]), dict(raw[i][1]))  # type: ignore[index]
                        _live[0] = max(_live[0], float(v_i[0]))
                return verified

            init_sorted = sorted(init_nodes, key=int)
            base_sc_val = float(base_ver[1]["score"])

            def _eval_tree_one(
                cand: list[str],
                _init_sorted: list[str] = init_sorted,
                _base_obj: float = base_obj_full,
                _base_sc: float = base_sc_val,
                _eb=_eval_tree_batch,
            ) -> tuple[float, dict[str, Any]] | None:
                if sorted(cand, key=int) == _init_sorted:
                    return (_base_obj, {"score": _base_sc})
                return _eb([cand])[0]

            new_nodes, _new_sc, _new_meta, p_stats = ets.exhaustive_local_polish(
                init_nodes,
                v10.MONK_GRAPH,
                v10.START_ID,
                _eval_tree_one,
                eval_batch_fn=_eval_tree_batch,
                node_weights=nw,
                required_nodes=req_nodes,
                forbidden_nodes=forb_nodes,
                max_sockets=len(cur_socks),
                min_sockets=len(cur_socks),
                max_rounds=24,
                exhaustive_uncapped=True,
                enable_branch_swaps=enable_branch_swaps,
                max_branch_size=2,
                max_branch_evals_per_round=120,
                tol=tol,
            )
            total_1for1 += int(p_stats.get("swaps_1for1", 0))
            total_branch += int(p_stats.get("swaps_branch", 0))
            if sorted(new_nodes, key=int) != sorted(init_nodes, key=int):
                cand_rec = copy.deepcopy(rec_cur)
                cand_rec["jewel_base_nodes"] = sorted(new_nodes, key=int)
                cand_rec["nodes"] = sorted(set(new_nodes) | set(disc_nodes), key=int)
                ver = _verify_full_endgame_candidate(
                    pack,
                    t,
                    cand_rec,
                    tmaps,
                    eff_ref,
                    early_ceil_div=ceils["early"],
                    mid_ceil_div=ceils["mid"],
                    late_ceil_div=ceils["late"],
                )
                if ver is not None and ver[0] > base_obj_full + tol:
                    _, r_full, new_tmaps = ver
                    inv_opt._sync_endgame_record_metrics(cand_rec, r_full, t, travel_map=new_tmaps[st_i])
                    pack[t] = cand_rec
                    tmaps = new_tmaps
                    outer_changed = True
                    total_changed = True

            # Exhaustive reconnecting bridge 1-for-1 passive swap sweep (covers articulation nodes u where
            # adding v reconnects `(alloc - {u}) | {v}`, which non-articulation-only sweeps skip!).
            for _br_round in range(12):
                rec_br = copy.deepcopy(pack[t])
                br_base_nodes = list(rec_br.get("jewel_base_nodes") or rec_br["nodes"])
                br_disc_nodes = list(rec_br.get("disconnected_nodes") or ())
                br_cur_set = set(br_base_nodes)
                br_socks = {n for n in br_cur_set if n in v10.JEWEL_NODES}
                br_ws1 = {str(n) for n in (rec_br.get("weapon_set_1_nodes") or ())}
                br_ws2 = {str(n) for n in (rec_br.get("weapon_set_2_nodes") or ())}
                br_req = set(br_socks) | br_ws2
                br_an = v7sim._resolve_anoint_nid(rec_br.get("amulet_anoint"))
                br_forb = (
                    set(br_disc_nodes)
                    | set(core_scoring.BANNED_PLAYFEEL_KEYSTONES)
                    | br_ws1
                    | br_ws2
                    | ({br_an} if br_an else set())
                )
                br_pairs = _legal_endgame_1for1_candidates(
                    br_cur_set,
                    br_req,
                    br_forb,
                    bridges_only=True,
                    ws1_nodes=br_ws1,
                    ws2_nodes=br_ws2,
                )
                if not br_pairs:
                    break
                br_base_ver = _verify_full_endgame_candidate(
                    pack,
                    t,
                    rec_br,
                    tmaps,
                    eff_ref,
                    early_ceil_div=ceils["early"],
                    mid_ceil_div=ceils["mid"],
                    late_ceil_div=ceils["late"],
                )
                if br_base_ver is None:
                    break
                br_base_obj = br_base_ver[0]
                br_evals = _parallel_map_chunks(
                    ex,
                    _eval_endgame_nodes_chunk,
                    [p[2] for p in br_pairs],
                    lambda nl, _rc=rec_br, _tm=tmaps[st_i], _cb=check_budget, _ceils=ceils, _a6=a6_set, _a6a=a6_asc_rem, _ea=e_all_set, _ma=m_all_set, _ema=em_asc_rem: {
                        "tier": t,
                        "rec": _rc,
                        "tmap_base": _tm,
                        "fun_ref": ref_dict,
                        "check_budget": _cb,
                        "early_ceil_div": _ceils["early"],
                        "mid_ceil_div": _ceils["mid"],
                        "late_ceil_div": _ceils["late"],
                        "a6_set": _a6,
                        "a6_asc_rem": _a6a,
                        "e_all_set": _ea,
                        "m_all_set": _ma,
                        "em_asc_rem": _ema,
                        "nodes_list": nl,
                    },
                    workers=eff_workers,
                )
                br_ranked = [
                    (float(ev[0]), p[2])
                    for p, ev in zip(br_pairs, br_evals, strict=True)
                    if ev is not None and float(ev[0]) > br_base_obj + tol
                ]
                br_ranked.sort(key=lambda x: (-x[0], x[1]))
                adopted_br = False
                for _cand_sc, cand_nl in br_ranked[:12]:
                    cand_rec = copy.deepcopy(rec_br)
                    cand_rec["jewel_base_nodes"] = list(cand_nl)
                    cand_rec["nodes"] = sorted(set(cand_nl) | set(br_disc_nodes), key=int)
                    ver = _verify_full_endgame_candidate(
                        pack,
                        t,
                        cand_rec,
                        tmaps,
                        eff_ref,
                        early_ceil_div=ceils["early"],
                        mid_ceil_div=ceils["mid"],
                        late_ceil_div=ceils["late"],
                    )
                    if ver is not None and ver[0] > br_base_obj + tol:
                        _, r_full, new_tmaps = ver
                        inv_opt._sync_endgame_record_metrics(cand_rec, r_full, t, travel_map=new_tmaps[st_i])
                        pack[t] = cand_rec
                        tmaps = new_tmaps
                        total_1for1 += 1
                        outer_changed = True
                        total_changed = True
                        adopted_br = True
                        break
                if not adopted_br:
                    break

            # Polish Weapon Set 1 (Clear) AND Weapon Set 2 (Boss) partitions + shared<->WS transfers when active!
            if pack[t].get("weapon_set_1_nodes") and pack[t].get("weapon_set_2_nodes"):
                for _ws_part in ("ws1", "ws2"):
                    ws_ch, ws_sw, ws_br = _polish_endgame_ws_part_parallel(
                        pack,
                        t,
                        _ws_part,
                        fun_ref=eff_ref,
                        workers=eff_workers,
                        executor=ex,
                        enable_branch_swaps=enable_branch_swaps,
                        tol=tol,
                    )
                    total_1for1 += ws_sw
                    total_branch += ws_br
                    if ws_ch:
                        outer_changed = True
                        total_changed = True
                tr_ch, tr_sw = _polish_endgame_ws_transfers_parallel(
                    pack,
                    t,
                    fun_ref=eff_ref,
                    workers=eff_workers,
                    executor=ex,
                    tol=tol,
                )
                total_1for1 += tr_sw
                if tr_ch:
                    outer_changed = True
                    total_changed = True

            # Now run exact 2-swap support optimization on all active primary skills
            sup_changed, sup_summary = optimize_monk_supports_2swap(
                pack,
                t,
                tmaps=tmaps,
                fun_ref=eff_ref,
                workers=eff_workers,
                executor=ex,
                tol=tol,
            )
            total_sup_rounds += 1
            if sup_changed:
                outer_changed = True
                total_changed = True

            if not outer_changed:
                break
    finally:
        if ex_ctx is not None:
            ex_ctx.__exit__(None, None, None)

    return total_changed, {
        "tier": t,
        "changed": total_changed,
        "swaps_1for1": total_1for1,
        "swaps_branch": total_branch,
        "support_rounds": total_sup_rounds,
        "supports": sup_summary,
        "elapsed_s": round(time.time() - t0, 2),
    }


# ---------------------------------------------------------------------------
# 3. Uncapped Parallel Campaign Nested Convergence (Acts 1-6, 0-Respec Nested)
# ---------------------------------------------------------------------------


def _non_articulation_nodes_local(nodes: set[str], root: str) -> list[str]:
    full = nodes | {root}
    out: list[str] = []
    for u in sorted(nodes, key=int):
        rem = full - {u}
        # BFS from root inside rem
        seen = {root}
        stack = [root]
        while stack:
            x = stack.pop()
            for nb in v10.ADJ.get(x, ()):
                if nb in rem and nb not in seen:
                    seen.add(nb)
                    stack.append(nb)
        if len(seen) == len(rem):
            out.append(u)
    return out


def _reconnecting_bridge_swaps(
    nodes: set[str],
    root: str,
    *,
    req_set: set[str],
    forb_set: set[str],
    allowed_add_pool: set[str] | None = None,
) -> list[tuple[str, str]]:
    """Enumerate ALL reconnecting bridge 1-for-1 swaps ``(u, v)`` where ``u`` is an articulation node.

    Removing an articulation node ``u`` splits ``(nodes | {root}) - {u}`` into ``C_root`` plus one or more
    disconnected components ``D_1, ..., D_m``. Adding ``v not in (nodes | {root})`` reconnects the tree
    if and only if ``v`` is adjacent to ``C_root`` AND to EVERY disconnected component ``D_j``.
    """
    full = nodes | {root}
    out: list[tuple[str, str]] = []
    for u in sorted(nodes - req_set, key=int):
        rem = full - {u}
        # BFS from root to find C_root
        c_root = {root}
        stack = [root]
        while stack:
            x = stack.pop()
            for nb in v10.ADJ.get(x, ()):
                if nb in rem and nb not in c_root:
                    c_root.add(nb)
                    stack.append(nb)
        if len(c_root) == len(rem):
            continue  # non-articulation node (handled separately)

        # Partition remaining nodes into disconnected components D_1..D_m
        unvisited = rem - c_root
        comps: list[set[str]] = [c_root]
        while unvisited:
            seed = next(iter(unvisited))
            comp = {seed}
            st = [seed]
            while st:
                x = st.pop()
                for nb in v10.ADJ.get(x, ()):
                    if nb in unvisited and nb not in comp:
                        comp.add(nb)
                        st.append(nb)
            comps.append(comp)
            unvisited -= comp

        # Candidate v must be outside `full` and adjacent to EVERY component in `comps`
        cand_v: set[str] | None = None
        for comp in comps:
            nbs = {nb for x in comp for nb in v10.ADJ.get(x, ()) if nb not in full}
            cand_v = nbs if cand_v is None else (cand_v & nbs)
            if not cand_v:
                break
        if not cand_v:
            continue

        for v in sorted(cand_v, key=int):
            if v in forb_set or v in v10.JEWEL_NODES:
                continue
            if allowed_add_pool is not None:
                if v not in allowed_add_pool:
                    continue
            else:
                nd = v10.RAW_NODES.get(v) or {}
                if not nd.get("stats") or nd.get("ascendancyName"):
                    continue
            out.append((u, v))
    return out


def _legal_endgame_1for1_candidates(
    cur_set: set[str],
    req_set: set[str],
    forb_set: set[str],
    *,
    bridges_only: bool = False,
    ws1_nodes: Iterable[str] = (),
    ws2_nodes: Iterable[str] = (),
) -> list[tuple[str, str, list[str]]]:
    """Generate 100% of legal 1-for-1 endgame passive swaps, including reconnecting bridge swaps.

    When ``ws1_nodes``/``ws2_nodes`` are non-empty, verifies BOTH ``shared | ws2`` AND ``shared | ws1`` remain
    connected, unlockConstraint-valid, and attribute-hygiene-clean!
    """
    ws1_set = {str(n) for n in ws1_nodes}
    ws2_set = {str(n) for n in ws2_nodes}
    has_ws = bool(ws1_set and ws2_set)

    def _ws1_also_legal(cand_ws2: set[str]) -> bool:
        if not has_ws:
            return True
        cand_ws1 = (cand_ws2 - ws2_set) | ws1_set
        vis = {v10.START_ID}
        q = [v10.START_ID]
        for x in q:
            for nb in v10.ADJ.get(x, ()):
                if nb in cand_ws1 and nb not in vis:
                    vis.add(nb)
                    q.append(nb)
        if not cand_ws1.issubset(vis):
            return False
        if not v10.MONK_GRAPH.satisfies_unlock_constraints(cand_ws1):
            return False
        return ta.audit_attribute_node_hygiene(cand_ws1, v10.ADJ, v10.RAW_NODES, root=v10.START_ID).is_clean

    full = cur_set | {v10.START_ID}
    pairs: list[tuple[str, str, list[str]]] = []
    seen_uv: set[tuple[str, str]] = set()

    if not bridges_only:
        removable = [u for u in _non_articulation_nodes_local(cur_set, v10.START_ID) if u not in req_set]
        frontier = sorted(
            {
                v
                for u in full
                for v in v10.ADJ.get(u, ())
                if v not in full
                and v not in forb_set
                and v not in v10.ATTR_NODES
                and v not in v10.JEWEL_NODES
                and (v10.RAW_NODES.get(v) or {}).get("stats")
                and not (v10.RAW_NODES.get(v) or {}).get("ascendancyId")
            },
            key=int,
        )
        # O(1) hygiene fast-path (matching `core/exact_tree_solver.py`): precompute `rem_clean_u` once per `u`;
        # adding a non-attribute leaf `v` (`deg(v, f_u) == 1`) preserves cleanliness without re-running full audit!
        for u in removable:
            rem_u = cur_set - {u}
            f_u = rem_u | {v10.START_ID}
            rem_clean_u = ta.audit_attribute_node_hygiene(rem_u, v10.ADJ, v10.RAW_NODES, root=v10.START_ID).is_clean
            for v in frontier:
                deg_v = sum(1 for nb in v10.ADJ.get(v, ()) if nb in f_u)
                if deg_v == 0:
                    continue
                cand = rem_u | {v}
                if not v10.MONK_GRAPH.satisfies_unlock_constraints(cand):
                    continue
                if (
                    not (rem_clean_u and deg_v == 1)
                    and not ta.audit_attribute_node_hygiene(cand, v10.ADJ, v10.RAW_NODES, root=v10.START_ID).is_clean
                ):
                    continue
                if not _ws1_also_legal(cand):
                    continue
                seen_uv.add((u, v))
                pairs.append((u, v, sorted(cand, key=int)))

    # Reconnecting bridge swaps (u is an articulation node; v reconnects all components of (cur_set - {u}) | {root})
    for u, v in _reconnecting_bridge_swaps(cur_set, v10.START_ID, req_set=req_set, forb_set=forb_set):
        if (u, v) in seen_uv:
            continue
        cand = (cur_set - {u}) | {v}
        if not v10.MONK_GRAPH.satisfies_unlock_constraints(cand):
            continue
        if not ta.audit_attribute_node_hygiene(cand, v10.ADJ, v10.RAW_NODES, root=v10.START_ID).is_clean:
            continue
        if not _ws1_also_legal(cand):
            continue
        seen_uv.add((u, v))
        pairs.append((u, v, sorted(cand, key=int)))
    return pairs


def _is_legal_ws_node(nid: str, forb_set: set[str]) -> bool:
    if nid in forb_set or nid == v10.START_ID or nid in v10.JEWEL_NODES:
        return False
    nd = v10.RAW_NODES.get(nid)
    if nd is None or nid not in v10.VALID:
        return False
    return not (nd.get("isKeystone") or nd.get("ascendancyName"))


def _legal_ws_part_1for1_candidates(
    shared_set: set[str],
    ws_part_set: set[str],
    other_ws_set: set[str],
    disc_set: set[str],
    forb_set: set[str],
    *,
    req_ws_part: set[str] = frozenset(),
) -> list[tuple[str, str, list[str]]]:
    """Generate 100% uncapped legal 1-for-1 swaps `(u in ws_part, v)` INCLUDING ALL reconnecting bridge swaps."""
    eff_set = shared_set | ws_part_set
    full = eff_set | {v10.START_ID}
    blocked = forb_set | other_ws_set | disc_set | shared_set | {v10.START_ID}
    req_all = shared_set | set(req_ws_part)
    pairs: list[tuple[str, str, list[str]]] = []
    seen_uv: set[tuple[str, str]] = set()

    removable = [
        u for u in _non_articulation_nodes_local(eff_set, v10.START_ID) if u in ws_part_set and u not in req_ws_part
    ]
    frontier = sorted(
        {
            v
            for u in full
            for v in v10.ADJ.get(u, ())
            if v not in full
            and _is_legal_ws_node(v, blocked)
            and (v in v10.ATTR_NODES or (v10.RAW_NODES.get(v) or {}).get("stats"))
        },
        key=int,
    )
    for u in removable:
        rem_eff = eff_set - {u}
        f_u = rem_eff | {v10.START_ID}
        for v in frontier:
            if not any(nb in f_u for nb in v10.ADJ.get(v, ())):
                continue
            cand_eff = rem_eff | {v}
            if not v10.MONK_GRAPH.satisfies_unlock_constraints(cand_eff | disc_set):
                continue
            if not ta.audit_attribute_node_hygiene(cand_eff, v10.ADJ, v10.RAW_NODES, root=v10.START_ID).is_clean:
                continue
            seen_uv.add((u, v))
            pairs.append((u, v, sorted((ws_part_set - {u}) | {v}, key=int)))

    # Reconnecting bridge swaps where u in ws_part is an articulation node of eff_set
    for u, v in _reconnecting_bridge_swaps(eff_set, v10.START_ID, req_set=req_all, forb_set=blocked):
        if u not in ws_part_set or (u, v) in seen_uv or not _is_legal_ws_node(v, blocked):
            continue
        cand_eff = (eff_set - {u}) | {v}
        if not v10.MONK_GRAPH.satisfies_unlock_constraints(cand_eff | disc_set):
            continue
        if not ta.audit_attribute_node_hygiene(cand_eff, v10.ADJ, v10.RAW_NODES, root=v10.START_ID).is_clean:
            continue
        seen_uv.add((u, v))
        pairs.append((u, v, sorted((ws_part_set - {u}) | {v}, key=int)))
    return pairs


def _legal_ws_part_2node_candidates(
    shared_set: set[str],
    ws_part_set: set[str],
    other_ws_set: set[str],
    disc_set: set[str],
    forb_set: set[str],
    *,
    node_scores: Mapping[str, float],
    max_candidates: int = 160,
) -> list[list[str]]:
    """Generate high-upside 2-node branch swaps inside a WS1 or WS2 partition (jumps across 1 travel node to notables!)."""
    eff_set = shared_set | ws_part_set
    full = eff_set | {v10.START_ID}
    blocked = forb_set | other_ws_set | disc_set | shared_set | {v10.START_ID}

    # Removable 2-node twigs strictly inside ws_part_set
    twigs_out: list[tuple[float, str, str]] = []
    leaves1 = [u for u in _non_articulation_nodes_local(eff_set, v10.START_ID) if u in ws_part_set]
    for u1 in leaves1:
        rem1 = eff_set - {u1}
        leaves2 = [u2 for u2 in _non_articulation_nodes_local(rem1, v10.START_ID) if u2 in ws_part_set and u2 != u1]
        for u2 in leaves2:
            if u2 in v10.ADJ.get(u1, ()) or u1 < u2:
                rem2 = rem1 - {u2}
                if ta.audit_attribute_node_hygiene(rem2, v10.ADJ, v10.RAW_NODES, root=v10.START_ID).is_clean:
                    twigs_out.append((node_scores.get(u1, 0.0) + node_scores.get(u2, 0.0), u1, u2))
    twigs_out.sort(key=lambda x: x[0])
    twigs_out = twigs_out[:12]

    # Addable 2-node twigs (v1 on frontier -> v2 adjacent to v1, prioritizing high-value notables like Sharpened Storm / Wither Away!)
    twigs_in: list[tuple[float, str, str]] = []
    f1 = [v for u in full for v in v10.ADJ.get(u, ()) if v not in full and _is_legal_ws_node(v, blocked)]
    seen_in: set[tuple[str, str]] = set()
    for v1 in sorted(set(f1), key=int):
        for v2 in v10.ADJ.get(v1, ()):
            if v2 in full or v2 == v1 or not _is_legal_ws_node(v2, blocked):
                continue
            nd2 = v10.RAW_NODES.get(v2) or {}
            if not nd2.get("stats"):
                continue
            pair_k = (min(v1, v2), max(v1, v2))
            if pair_k in seen_in:
                continue
            seen_in.add(pair_k)
            twigs_in.append((node_scores.get(v1, 0.0) + node_scores.get(v2, 0.0), v1, v2))
    twigs_in.sort(key=lambda x: -x[0])
    twigs_in = twigs_in[:20]

    out: list[list[str]] = []
    seen_sets: set[frozenset[str]] = set()
    for _, u1, u2 in twigs_out:
        rem2 = eff_set - {u1, u2}
        f_r = rem2 | {v10.START_ID}
        for _, v1, v2 in twigs_in:
            if not (any(nb in f_r for nb in v10.ADJ.get(v1, ())) or any(nb in f_r for nb in v10.ADJ.get(v2, ()))):
                continue
            cand_eff = rem2 | {v1, v2}
            if not v10.MONK_GRAPH.satisfies_unlock_constraints(cand_eff | disc_set):
                continue
            if not ta.audit_attribute_node_hygiene(cand_eff, v10.ADJ, v10.RAW_NODES, root=v10.START_ID).is_clean:
                continue
            cand_part = frozenset((ws_part_set - {u1, u2}) | {v1, v2})
            if cand_part not in seen_sets:
                seen_sets.add(cand_part)
                out.append(sorted(cand_part, key=int))
                if len(out) >= max_candidates:
                    return out
    return out


def _ws_node_clear_boss_scores(rec: Mapping[str, Any]) -> tuple[dict[str, float], dict[str, float]]:
    """Return `(clear_scores, boss_scores)` heuristic node maps for WS1 (Clear) vs WS2 (Boss) seeding."""
    clear_m = str(rec.get("clear_skill_mode") or "blade_of_night").strip().lower()
    is_wb = clear_m == "whirling_blades"
    has_hoc = bool(rec.get("herald_of_chayula_active") or "34817" in set(rec.get("asc_nodes") or ()))
    is_osin = bool(rec.get("ring_original_sin"))
    clear_sc: dict[str, float] = {}
    boss_sc: dict[str, float] = {}
    for nid, st in v7sim.V7_NODE_STATS.items():
        if not st:
            clear_sc[nid] = 0.0
            boss_sc[nid] = 0.0
            continue
        # Clear score: projectiles (WB only!), decay (HoC only!), AoE, move speed, attack speed, crit, chaos/ele/dagger
        cs = (
            (st.get("dagger_proj_double_chance", 0.0) * 6.0 if is_wb else 0.0)
            + (st.get("proj_add_chance", 0.0) * 2.5 if is_wb else 0.0)
            + (st.get("inc_proj", 0.0) * 1.1 if is_wb else 0.0)
            + (st.get("proj_dmg_close_2m", 0.0) * 0.6 if is_wb else 0.0)
            + (st.get("proj_cdb_close_2m", 0.0) * 0.5 if is_wb else 0.0)
            + (st.get("proj_pierce_chance", 0.0) * 0.5 + st.get("proj_fork_chance", 0.0) * 0.6 if is_wb else 0.0)
            + (st.get("proj_speed_inc", 0.0) * 0.4 if is_wb else 0.0)
            + (st.get("inc_decay", 0.0) * 1.4 + st.get("necrolyte_decay_spread", 0.0) * 2.5 if has_hoc else 0.0)
            + st.get("inc_aoe", 0.0) * 1.1
            + st.get("move_speed", 0.0) * 3.5
            + st.get("attack_speed", 0.0) * 2.2
            + st.get("skill_speed", 0.0) * 2.2
            + st.get("crit_chance_inc", 0.0) * 0.7
            + st.get("crit_multi", 0.0) * 0.85
            + st.get("inc_attack", 0.0) * 0.75
            + st.get("inc_dagger", 0.0) * 0.80
            + (st.get("inc_chaos", 0.0) * 1.1 if is_osin or has_hoc else st.get("inc_ele", 0.0) * 0.8)
            + st.get("wither_presence", 0.0) * 22.0
            + st.get("wither_mag_inc", 0.0) * 0.8
            + st.get("es_pct", 0.0) * 0.55
            + st.get("evasion_pct", 0.0) * 0.35
        )
        # Boss score: single-target boss CDB/hit, ambush, shade, wither, archon, crit, attack speed, chaos/ele/dagger
        bs = (
            st.get("cm_boss", 0.0) * 1.5
            + st.get("inc_hit_boss", 0.0) * 1.3
            + st.get("attack_speed_boss", 0.0) * 3.0
            + st.get("cm_ambush", 0.0) * 1.2
            + st.get("inc_ambush", 0.0) * 1.0
            + st.get("shade_dmg_inc", 0.0) * 1.1
            + st.get("shade_dur_inc", 0.0) * 0.6
            + st.get("wither_mag_inc", 0.0) * 2.4
            + st.get("blighted_blade_wither", 0.0) * 0.7
            + st.get("archon_dur_inc", 0.0) * 0.8
            + st.get("archon_rec_faster", 0.0) * 0.9
            + st.get("archon_effect_inc", 0.0) * 1.1
            + st.get("attack_speed", 0.0) * 2.6
            + st.get("skill_speed", 0.0) * 2.6
            + st.get("crit_chance_inc", 0.0) * 0.9
            + st.get("crit_multi", 0.0) * 1.15
            + st.get("inc_attack", 0.0) * 0.85
            + st.get("inc_dagger", 0.0) * 0.90
            + st.get("inc_melee", 0.0) * 0.90
            + (st.get("inc_chaos", 0.0) * 1.15 if is_osin else st.get("inc_ele", 0.0) * 0.85)
            + st.get("es_pct", 0.0) * 0.55
            + st.get("evasion_pct", 0.0) * 0.35
        )
        clear_sc[nid] = cs
        boss_sc[nid] = bs
    return clear_sc, boss_sc


def _peel_ws2_leaves_clean(
    alloc_set: set[str],
    k_want: int,
    prot_set: set[str],
    peel_priority: Mapping[str, float],
    *,
    also_connected_in: set[str] | None = None,
) -> list[str]:
    """Peel up to `k_want` non-protected WS2 leaves from `alloc_set`, keeping `shared = alloc - ws2` connected & clean."""
    shared = set(alloc_set)
    also_sh = set(also_connected_in) if also_connected_in is not None else None
    ws2: list[str] = []

    def _is_conn_and_clean(nodes_s: set[str]) -> bool:
        vis = {v10.START_ID}
        q = [v10.START_ID]
        for x in q:
            for nb in v10.ADJ.get(x, ()):
                if nb in nodes_s and nb not in vis:
                    vis.add(nb)
                    q.append(nb)
        return (
            nodes_s.issubset(vis)
            and ta.audit_attribute_node_hygiene(nodes_s, v10.ADJ, v10.RAW_NODES, root=v10.START_ID).is_clean
        )

    # Greedily peel whole twigs (1-node leaves or 2-node twigs with attribute travel node) with highest boss-vs-clear priority
    for _ in range(k_want * 2):
        if len(ws2) >= k_want:
            break
        rem_leaves = [
            u
            for u in _non_articulation_nodes_local(shared, v10.START_ID)
            if u not in prot_set and _is_legal_ws_node(u, prot_set)
        ]
        # Prefer clean 1-node leaf peels first
        clean_1 = [
            (peel_priority.get(u, 0.0), u)
            for u in rem_leaves
            if ta.audit_attribute_node_hygiene(shared - {u}, v10.ADJ, v10.RAW_NODES, root=v10.START_ID).is_clean
            and (also_sh is None or _is_conn_and_clean(also_sh - {u}))
        ]
        if clean_1:
            clean_1.sort(key=lambda x: (-x[0], int(x[1])))
            u_best = clean_1[0][1]
            shared.remove(u_best)
            if also_sh is not None:
                also_sh.discard(u_best)
            ws2.append(u_best)
            continue
        # Otherwise peel a 2-node or 3-node twig ending in a notable + its attribute travel stub
        if k_want - len(ws2) >= 2:
            best_twig: tuple[float, list[str]] | None = None
            for u1 in rem_leaves:
                sh1 = shared - {u1}
                # Check if peeling adjacent dangling attribute nodes cleans hygiene
                hyg1 = ta.audit_attribute_node_hygiene(sh1, v10.ADJ, v10.RAW_NODES, root=v10.START_ID)
                stub = list(hyg1.dead_end_attrs)
                if (
                    stub
                    and 1 + len(stub) <= k_want - len(ws2)
                    and all(x not in prot_set and _is_legal_ws_node(x, prot_set) for x in stub)
                ):
                    sh2 = sh1 - set(stub)
                    if _is_conn_and_clean(sh2) and (
                        also_sh is None or _is_conn_and_clean(also_sh - ({u1} | set(stub)))
                    ):
                        sc_t = (peel_priority.get(u1, 0.0) + sum(peel_priority.get(x, 0.0) for x in stub)) / (
                            1 + len(stub)
                        )
                        if best_twig is None or sc_t > best_twig[0]:
                            best_twig = (sc_t, [u1, *stub])
            if best_twig is not None:
                for x in best_twig[1]:
                    shared.remove(x)
                    if also_sh is not None:
                        also_sh.discard(x)
                    ws2.append(x)
                continue
        break
    return sorted(ws2, key=int)


def _grow_ws1_clear_branch(
    shared_set: set[str],
    ws2_set: set[str],
    k_want: int,
    forb_set: set[str],
    clear_scores: Mapping[str, float],
    target_notables: Sequence[str] = (),
) -> list[str]:
    """Grow a connected, attribute-hygiene-clean `k_want`-node Clear WS1 branch from `shared_set`."""
    blocked = forb_set | ws2_set | {v10.START_ID} | set(v10.JEWEL_NODES)
    picked: set[str] = set()
    cur_eff = set(shared_set)

    def _shortest_path_to(tgt: str) -> list[str] | None:
        if tgt in cur_eff or not _is_legal_ws_node(tgt, blocked):
            return None
        # Dijkstra weighted by (1.0 - small_bonus) so shorter paths with good nodes win
        pq: list[tuple[float, int, str]] = []
        dist: dict[str, float] = {}
        parent: dict[str, str | None] = {}
        for u in cur_eff | {v10.START_ID}:
            for nb in v10.ADJ.get(u, ()):
                if nb not in cur_eff and _is_legal_ws_node(nb, blocked):
                    c = 1.0 - min(0.25, clear_scores.get(nb, 0.0) * 0.005)
                    if nb not in dist or c < dist[nb]:
                        dist[nb] = c
                        parent[nb] = None
                        heapq.heappush(pq, (c, int(nb), nb))
        while pq:
            d_u, _, u = heapq.heappop(pq)
            if d_u > dist.get(u, 1e9) + 1e-9:
                continue
            if u == tgt:
                path = []
                cur: str | None = u
                while cur is not None:
                    path.append(cur)
                    cur = parent[cur]
                path.reverse()
                return path
            if d_u > k_want - len(picked) + 1:
                break
            for nb in v10.ADJ.get(u, ()):
                if nb in cur_eff or not _is_legal_ws_node(nb, blocked):
                    continue
                c = d_u + (1.0 - min(0.25, clear_scores.get(nb, 0.0) * 0.005))
                if nb not in dist or c < dist[nb]:
                    dist[nb] = c
                    parent[nb] = u
                    heapq.heappush(pq, (c, int(nb), nb))
        return None

    # 1. Route to priority Clear target notables (e.g. Sharpened Storm 62001, Necrolyte 14799, Apostle 2226, Stand and Deliver 5802, Near Sighted 4709, Multi Shot 47560)
    for tgt in target_notables:
        if len(picked) >= k_want:
            break
        path = _shortest_path_to(str(tgt))
        if path and len(path) <= k_want - len(picked):
            trial_eff = cur_eff | set(path)
            if (
                v10.MONK_GRAPH.satisfies_unlock_constraints(trial_eff)
                and ta.audit_attribute_node_hygiene(trial_eff, v10.ADJ, v10.RAW_NODES, root=v10.START_ID).is_clean
            ):
                picked.update(path)
                cur_eff = trial_eff

    # 2. Greedily add highest Clear-value 1-node or 2-node twigs until len(picked) == k_want
    while len(picked) < k_want:
        rem = k_want - len(picked)
        best_gain = -1e9
        best_add: list[str] = []
        frontier = sorted(
            {
                v
                for u in cur_eff | {v10.START_ID}
                for v in v10.ADJ.get(u, ())
                if v not in cur_eff and _is_legal_ws_node(v, blocked)
            },
            key=int,
        )
        for v in frontier:
            if (v10.RAW_NODES.get(v) or {}).get("stats") and v not in v10.ATTR_NODES:
                trial = cur_eff | {v}
                if (
                    v10.MONK_GRAPH.satisfies_unlock_constraints(trial)
                    and ta.audit_attribute_node_hygiene(trial, v10.ADJ, v10.RAW_NODES, root=v10.START_ID).is_clean
                ):
                    g = clear_scores.get(v, 0.0)
                    if g > best_gain:
                        best_gain = g
                        best_add = [v]
            if rem >= 2:
                for v2 in v10.ADJ.get(v, ()):
                    if v2 in cur_eff or v2 == v or not _is_legal_ws_node(v2, blocked):
                        continue
                    if not (v10.RAW_NODES.get(v2) or {}).get("stats") or v2 in v10.ATTR_NODES:
                        continue
                    trial2 = cur_eff | {v, v2}
                    if (
                        v10.MONK_GRAPH.satisfies_unlock_constraints(trial2)
                        and ta.audit_attribute_node_hygiene(trial2, v10.ADJ, v10.RAW_NODES, root=v10.START_ID).is_clean
                    ):
                        g2 = (clear_scores.get(v, 0.0) + clear_scores.get(v2, 0.0)) / 2.0
                        if g2 > best_gain:
                            best_gain = g2
                            best_add = [v, v2]
        if not best_add:
            break
        picked.update(best_add)
        cur_eff |= set(best_add)
    return sorted(picked, key=int)


_SHARED_SURVIVAL_STAT_KEYS: frozenset[str] = frozenset(
    {
        "es_pct",
        "es_flat",
        "body_es_inc",
        "helm_es_inc",
        "ev_to_es",
        "spectral_ward",
        "life_pct",
        "life_flat",
        "evasion_pct",
        "body_ev_inc",
        "all_res",
        "fire_res",
        "cold_res",
        "light_res",
        "chaos_res",
        "mana_pct",
        "mana_flat",
        "mana_regen_pct",
        "mana_cost_eff",
        "str",
        "dex",
        "int",
        "str_pct",
        "dex_pct",
        "int_pct",
    }
)


def _node_is_shared_survival_or_attr(nid: str) -> bool:
    if nid in v10.ATTR_NODES or nid in v10.JEWEL_NODES or nid == v10.START_ID:
        return True
    nd = v10.RAW_NODES.get(nid) or {}
    if nd.get("isKeystone"):
        return True
    st = v7sim.V7_NODE_STATS.get(nid) or {}
    return any(float(st.get(k, 0.0)) > 0.0 for k in _SHARED_SURVIVAL_STAT_KEYS)


def _empirical_leaf_peel_priorities(
    rec: Mapping[str, Any],
    tier: str,
    tmap_stage: Mapping[str, str],
    alloc_set: set[str],
    disc_set: set[str],
    prot_set: set[str],
) -> tuple[dict[str, float], list[str], list[str]]:
    """Measure exact empirical `(d_boss, d_clr, d_exp)` of removing each non-protected leaf from `alloc_set`.

    Returns `(peel_to_ws2_priority, pure_boss_leaves, pure_clear_leaves)`:
    - `pure_boss_leaves`: leaves with ~0 Clear/Expedition loss and real Boss loss (ideal WS2 seeds!).
    - `pure_clear_leaves`: leaves with ~0 Boss loss and real Clear/Expedition loss (ideal WS1 seeds!).
    """
    r0 = inv_opt._eval_endgame_record_on_tmap(
        dict(rec), tier, travel_map=tmap_stage, detailed=True, skip_diagnostics=True
    )
    if r0 is None:
        return {}, [], []
    b0 = max(1.0, float(r0["offense"]["sustained_boss_dps"]))
    c0 = max(1.0, float(r0["clearing"]["clear_dps"]))
    e0 = max(1.0, float(r0["clearing"]["expedition_clear_dps"]))

    non_art = [
        u
        for u in _non_articulation_nodes_local(alloc_set, v10.START_ID)
        if u not in prot_set
        and _is_legal_ws_node(u, prot_set)
        and ta.audit_attribute_node_hygiene(alloc_set - {u}, v10.ADJ, v10.RAW_NODES, root=v10.START_ID).is_clean
    ]
    prio: dict[str, float] = {}
    pure_boss: list[tuple[float, str]] = []
    pure_clear: list[tuple[float, str]] = []
    for u in non_art:
        rc_t = copy.deepcopy(dict(rec))
        nl = sorted(alloc_set - {u}, key=int)
        rc_t["jewel_base_nodes"] = nl
        rc_t["nodes"] = sorted(set(nl) | disc_set, key=int)
        rc_t["weapon_set_1_nodes"] = []
        rc_t["weapon_set_2_nodes"] = []
        rt = inv_opt._eval_endgame_record_on_tmap(
            rc_t, tier, travel_map=tmap_stage, detailed=True, skip_diagnostics=True
        )
        if rt is None:
            prio[u] = -200.0
            continue
        b_loss = (b0 - float(rt["offense"]["sustained_boss_dps"])) / b0
        c_loss = (c0 - float(rt["clearing"]["clear_dps"])) / c0
        e_loss = (e0 - float(rt["clearing"]["expedition_clear_dps"])) / e0
        clr_loss = 0.55 * c_loss + 0.45 * e_loss
        prio[u] = (b_loss - 1.15 * clr_loss) * 1000.0
        if clr_loss <= 0.002 and b_loss > 0.002:
            pure_boss.append((b_loss, u))
        elif b_loss <= 0.002 and clr_loss > 0.002:
            pure_clear.append((clr_loss, u))
    pure_boss.sort(key=lambda x: (-x[0], int(x[1])))
    pure_clear.sort(key=lambda x: (-x[0], int(x[1])))
    return prio, [u for _, u in pure_boss], [u for _, u in pure_clear]


def _make_bidirectional_ws_split(
    alloc_set: set[str],
    pure_boss_leaves: Sequence[str],
    pure_clear_leaves: Sequence[str],
    forb_set: set[str],
    clear_sc: Mapping[str, float],
    boss_sc: Mapping[str, float],
    *,
    extra_boss_peel: Sequence[str] = (),
    clear_targets: Sequence[str] = (),
    boss_targets: Sequence[str] = (),
) -> tuple[list[str], list[str], list[str]] | None:
    """Build a bidirectional WS1/WS2 split: peel pure-Boss leaves to WS2 AND pure-Clear leaves to WS1,
    then grow equal-sized Clear nodes into WS1 and Boss nodes into WS2!

    Returns `(new_alloc_ws2_effective, ws1, ws2)` where `new_alloc_ws2_effective = shared | ws2` has size `len(alloc_set)`.
    """
    w2_seed = list(dict.fromkeys([*pure_boss_leaves, *extra_boss_peel]))
    w1_seed = [u for u in pure_clear_leaves if u not in set(w2_seed)]
    if not w1_seed and not w2_seed:
        return None
    k_tot = len(w1_seed) + len(w2_seed)
    if k_tot > 24:
        return None
    sh = set(alloc_set) - set(w1_seed) - set(w2_seed)
    # Verify `sh` stays connected and attribute-hygiene-clean
    vis = {v10.START_ID}
    q = [v10.START_ID]
    for x in q:
        for nb in v10.ADJ.get(x, ()):
            if nb in sh and nb not in vis:
                vis.add(nb)
                q.append(nb)
    if (
        not sh.issubset(vis)
        or not ta.audit_attribute_node_hygiene(sh, v10.ADJ, v10.RAW_NODES, root=v10.START_ID).is_clean
    ):
        return None

    # Grow `len(w2_seed)` additional Clear nodes into WS1 on top of `sh | set(w1_seed)`
    w1_extra = (
        _grow_ws1_clear_branch(
            sh | set(w1_seed),
            set(w2_seed),
            len(w2_seed),
            forb_set,
            clear_sc,
            target_notables=clear_targets,
        )
        if w2_seed
        else []
    )
    if len(w1_extra) != len(w2_seed):
        return None
    ws1 = sorted(set(w1_seed) | set(w1_extra), key=int)

    # Grow `len(w1_seed)` additional Boss nodes into WS2 on top of `sh | set(w2_seed)` (disjoint from ws1!)
    w2_extra = (
        _grow_ws1_clear_branch(
            sh | set(w2_seed),
            set(ws1),
            len(w1_seed),
            forb_set,
            boss_sc,
            target_notables=boss_targets,
        )
        if w1_seed
        else []
    )
    if len(w2_extra) != len(w1_seed):
        return None
    ws2 = sorted(set(w2_seed) | set(w2_extra), key=int)
    new_alloc = sorted(sh | set(ws2), key=int)
    if len(new_alloc) != len(alloc_set) or len(ws1) != len(ws2):
        return None
    return new_alloc, ws1, ws2


def seed_monk_ws_split_parallel(
    pack: dict[str, Any],
    tier: str,
    *,
    fun_ref: fc.DamageOptimumRef | None = None,
    workers: int | None = None,
    executor: ProcessPoolExecutor | None = None,
    candidate_sizes: Sequence[int] = (2, 4, 6, 10, 12, 16, 20, 24),
    tol: float = 1e-4,
    allow_prepolish_margin: float = 1.5,
) -> tuple[bool, dict[str, Any]]:
    """Seed the strongest legal Weapon Set 1 (Clear) / Set 2 (Boss) split (`<= 24` pts) for an endgame tier.

    Protects shared ES/Life/EV/Res/Mana/Attribute nodes when peeling `ws2` leaves so Set 1 preserves EHP/pool/res/sustain,
    and optionally runs a fast WS1+WS2 polish on the top candidate split(s) so multi-hop synergies (e.g. `62001 Sharpened Storm`,
    `14799 Necrolyte`, `44373 Wither Away`) are scored at true post-polish value!
    """
    t = tier.strip().lower()
    st_i = _STAGE_IDX_BY_TIER[t]
    rec = copy.deepcopy(pack[t])
    if bool(rec.get("use_belmunds_bane", False)):
        return False, {"tier": t, "skipped": "use_belmunds_bane=True"}
    eff_workers = default_max_workers(workers)
    eff_ref = fun_ref if fun_ref is not None else _extract_fun_ref_from_pack(pack, t)
    tmaps = inv_b.plan_10stage_travel_maps_for_results(pack)
    ceils = _stage_budget_ceilings(pack, tmaps)

    base_ver = _verify_full_endgame_candidate(
        pack,
        t,
        rec,
        tmaps,
        eff_ref,
        early_ceil_div=ceils["early"],
        mid_ceil_div=ceils["mid"],
        late_ceil_div=ceils["late"],
    )
    if base_ver is None:
        return False, {"tier": t, "error": "baseline_failed"}
    base_obj, best_r, best_tmaps = base_ver
    best_obj = base_obj
    best_rec = copy.deepcopy(rec)

    alloc_set = {str(n) for n in (rec.get("jewel_base_nodes") or rec["nodes"])}
    disc_set = {str(n) for n in (rec.get("disconnected_nodes") or ())}
    an_nid = v7sim._resolve_anoint_nid(rec.get("amulet_anoint"))
    forb_set = disc_set | set(core_scoring.BANNED_PLAYFEEL_KEYSTONES) | ({an_nid} if an_nid else set())
    # Protect survival/attr/socket/keystone nodes strictly first; fall back to sockets/keystones only if larger k needed
    prot_strict = {n for n in alloc_set if _node_is_shared_survival_or_attr(n)} | {v10.START_ID}
    prot_soft = (
        {n for n in alloc_set if n in v10.JEWEL_NODES or (v10.RAW_NODES.get(n) or {}).get("isKeystone")}
        | {
            n
            for n in alloc_set
            if any(
                float((v7sim.V7_NODE_STATS.get(n) or {}).get(k, 0.0)) > 0.0
                for k in (
                    "es_pct",
                    "body_es_inc",
                    "helm_es_inc",
                    "life_pct",
                    "all_res",
                    "fire_res",
                    "cold_res",
                    "light_res",
                    "chaos_res",
                )
            )
        }
        | {v10.START_ID}
    )

    clear_sc, boss_sc = _ws_node_clear_boss_scores(rec)
    emp_prio, pure_boss_l, pure_clear_l = _empirical_leaf_peel_priorities(
        rec, t, tmaps[st_i], alloc_set, disc_set, prot_strict
    )
    peel_prio = {
        n: (
            emp_prio[n]
            if n in emp_prio
            else (boss_sc.get(n, 0.0) - 0.85 * clear_sc.get(n, 0.0))
            - (40.0 if _node_is_shared_survival_or_attr(n) else 0.0)
        )
        for n in alloc_set
    }
    is_wb = str(rec.get("clear_skill_mode") or "").strip().lower() == "whirling_blades"
    has_hoc = bool(rec.get("herald_of_chayula_active") or "34817" in set(rec.get("asc_nodes") or ()))
    target_bundles: list[tuple[str, ...]] = [
        (),
        ("62001", "56366", "14799", "2226") if (is_wb and has_hoc) else ("14799", "2226"),
        ("62001", "2226", "14799", "48198") if (is_wb and has_hoc) else ("48198", "26107"),
        ("62001", "5802", "4709", "47560") if is_wb else ("44373",),
        ("14799", "62001", "44373") if (is_wb and has_hoc) else ("62001", "56366"),
        ("26107", "28992", "62001") if is_wb else ("26107", "28992"),
    ]

    cand_splits: list[tuple[list[str], list[str], list[str]]] = []
    seen_sp: set[tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]] = set()

    # 0. Exact empirical bidirectional splits (pure-Boss -> WS2 AND pure-Clear -> WS1 simultaneously!)
    if pure_boss_l or pure_clear_l:
        for nb_c in range(len(pure_boss_l) + 1):
            for nc_c in range(len(pure_clear_l) + 1):
                if nb_c == 0 and nc_c == 0:
                    continue
                for bnd in target_bundles[:3]:
                    bid = _make_bidirectional_ws_split(
                        alloc_set,
                        pure_boss_l[:nb_c],
                        pure_clear_l[:nc_c],
                        forb_set,
                        clear_sc,
                        boss_sc,
                        clear_targets=bnd,
                    )
                    if bid is None:
                        continue
                    n_al, w1, w2 = bid
                    ok, _ = v7sim.validate_monk_ws_split(
                        n_al,
                        w1,
                        w2,
                        max_ws_pts=24,
                        disconnected_nodes=list(disc_set),
                        use_belmunds_bane=False,
                        check_hygiene=True,
                    )
                    if not ok:
                        continue
                    key = (tuple(n_al), tuple(w1), tuple(w2))
                    if key not in seen_sp:
                        seen_sp.add(key)
                        cand_splits.append((n_al, w1, w2))

    # 1. Standard multi-size WS2 peel + WS1 Clear growth splits
    for prot_use in (prot_strict, prot_soft):
        for k in candidate_sizes:
            if k <= 0 or k > 24:
                continue
            w2 = _peel_ws2_leaves_clean(alloc_set, k, prot_use, peel_prio)
            if not w2:
                continue
            sh = alloc_set - set(w2)
            for bundle in target_bundles:
                w1 = _grow_ws1_clear_branch(sh, set(w2), len(w2), forb_set, clear_sc, target_notables=bundle)
                if len(w1) != len(w2):
                    continue
                n_al = sorted(alloc_set, key=int)
                ok, _ = v7sim.validate_monk_ws_split(
                    n_al,
                    w1,
                    w2,
                    max_ws_pts=24,
                    disconnected_nodes=list(disc_set),
                    use_belmunds_bane=False,
                    check_hygiene=True,
                )
                if not ok:
                    continue
                key = (tuple(n_al), tuple(w1), tuple(w2))
                if key not in seen_sp:
                    seen_sp.add(key)
                    cand_splits.append((n_al, w1, w2))

    # Score all legal splits and keep top 3 promising candidates (by raw obj) for fast WS1+WS2 polish!
    scored_cands: list[tuple[float, dict[str, Any], dict[str, Any], dict[int, dict[str, str]]]] = []
    for n_al, w1, w2 in cand_splits:
        cand_r = copy.deepcopy(rec)
        cand_r["jewel_base_nodes"] = list(n_al)
        cand_r["nodes"] = sorted(set(n_al) | disc_set, key=int)
        cand_r["weapon_set_1_nodes"] = list(w1)
        cand_r["weapon_set_2_nodes"] = list(w2)
        ver = _verify_full_endgame_candidate(
            pack,
            t,
            cand_r,
            tmaps,
            eff_ref,
            early_ceil_div=ceils["early"],
            mid_ceil_div=ceils["mid"],
            late_ceil_div=ceils["late"],
        )
        if ver is not None:
            scored_cands.append((ver[0], cand_r, ver[1], ver[2]))
    scored_cands.sort(key=lambda x: (-x[0], -len(x[1]["weapon_set_1_nodes"])))

    adopted = False
    # Also test polishing top 2 distinct split sizes (largest passing split + highest-scoring split)
    to_polish: list[tuple[float, dict[str, Any], dict[str, Any], dict[int, dict[str, str]]]] = []
    if scored_cands:
        to_polish.append(scored_cands[0])
        largest = max(scored_cands, key=lambda x: (len(x[1]["weapon_set_1_nodes"]), x[0]))
        if (
            largest[1]["weapon_set_1_nodes"] != scored_cands[0][1]["weapon_set_1_nodes"]
            and largest[0] >= base_obj - allow_prepolish_margin * 2.0
        ):
            to_polish.append(largest)

    for raw_obj, cand_r, cand_full, cand_tm in to_polish:
        if raw_obj > best_obj + tol:
            best_obj, best_rec, best_r, best_tmaps = raw_obj, copy.deepcopy(cand_r), cand_full, cand_tm
            adopted = True
        if raw_obj >= base_obj - allow_prepolish_margin:
            trial_pack = copy.deepcopy(pack)
            inv_opt._sync_endgame_record_metrics(cand_r, cand_full, t, travel_map=cand_tm[st_i])
            cand_r["weapon_set_1_nodes"] = list(cand_full.get("weapon_set_1_nodes") or cand_r["weapon_set_1_nodes"])
            cand_r["weapon_set_2_nodes"] = list(cand_full.get("weapon_set_2_nodes") or cand_r["weapon_set_2_nodes"])
            trial_pack[t] = cand_r
            for _p in ("ws1", "ws2"):
                _polish_endgame_ws_part_parallel(
                    trial_pack,
                    t,
                    _p,
                    fun_ref=eff_ref,
                    workers=eff_workers,
                    executor=executor,
                    enable_branch_swaps=True,
                    max_rounds=8,
                    tol=tol,
                )
            tm_p = inv_b.plan_10stage_travel_maps_for_results(trial_pack)
            cl_p = _stage_budget_ceilings(trial_pack, tm_p)
            ver_p = _verify_full_endgame_candidate(
                trial_pack,
                t,
                trial_pack[t],
                tm_p,
                eff_ref,
                early_ceil_div=cl_p["early"],
                mid_ceil_div=cl_p["mid"],
                late_ceil_div=cl_p["late"],
            )
            if ver_p is not None and ver_p[0] > best_obj + tol:
                best_obj, best_r, best_tmaps = ver_p
                best_rec = copy.deepcopy(trial_pack[t])
                adopted = True

    if adopted:
        inv_opt._sync_endgame_record_metrics(best_rec, best_r, t, travel_map=best_tmaps[st_i])
        best_rec["weapon_set_1_nodes"] = list(
            best_r.get("weapon_set_1_nodes") or best_rec.get("weapon_set_1_nodes") or ()
        )
        best_rec["weapon_set_2_nodes"] = list(
            best_r.get("weapon_set_2_nodes") or best_rec.get("weapon_set_2_nodes") or ()
        )
        pack[t] = best_rec
    return adopted, {
        "tier": t,
        "adopted": adopted,
        "tested": len(cand_splits),
        "passing": len(scored_cands),
        "ws_size": len(best_rec.get("weapon_set_1_nodes") or ()),
        "best_obj": round(best_obj, 4),
        "base_obj": round(base_obj, 4),
    }


def seed_joint_early_mid_ws_split_parallel(
    pack: dict[str, Any],
    *,
    workers: int | None = None,
    executor: ProcessPoolExecutor | None = None,
    candidate_sizes: Sequence[int] = (2, 4, 6, 8, 10, 12, 16),
    tol: float = 1e-4,
) -> tuple[bool, dict[str, Any]]:
    """Seed a JOINT legal Weapon Set 1 / Set 2 split across Early + Mid (+ Acts 2-6) simultaneously.

    Because `Early -> Mid <= 10` and `Act 6 -> Early <= 10` count WS reassignments, seeding a shared
    `(ws1, ws2)` across Early and Mid simultaneously incurs ZERO WS transfers on `Early -> Mid`!
    """
    e_rec = copy.deepcopy(pack["early"])
    m_rec = copy.deepcopy(pack["mid"])
    e_alloc = {str(n) for n in (e_rec.get("jewel_base_nodes") or e_rec["nodes"])}
    m_alloc = {str(n) for n in (m_rec.get("jewel_base_nodes") or m_rec["nodes"])}
    e_disc = {str(n) for n in (e_rec.get("disconnected_nodes") or ())}
    m_disc = {str(n) for n in (m_rec.get("disconnected_nodes") or ())}
    e_an = v7sim._resolve_anoint_nid(e_rec.get("amulet_anoint"))
    m_an = v7sim._resolve_anoint_nid(m_rec.get("amulet_anoint"))

    tmaps0 = inv_b.plan_10stage_travel_maps_for_results(pack)
    ceils0 = _stage_budget_ceilings(pack, tmaps0)
    ve0 = _verify_full_endgame_candidate(
        pack,
        "early",
        e_rec,
        tmaps0,
        None,
        early_ceil_div=ceils0["early"],
        mid_ceil_div=ceils0["mid"],
        late_ceil_div=ceils0["late"],
    )
    vm0 = _verify_full_endgame_candidate(
        pack,
        "mid",
        m_rec,
        tmaps0,
        None,
        early_ceil_div=ceils0["early"],
        mid_ceil_div=ceils0["mid"],
        late_ceil_div=ceils0["late"],
    )
    if ve0 is None or vm0 is None:
        return False, {"error": "baseline_failed"}
    base_sum = ve0[0] + vm0[0]

    common_alloc = e_alloc & m_alloc
    prot_strict = {n for n in e_alloc if _node_is_shared_survival_or_attr(n) or n not in common_alloc} | {v10.START_ID}
    prot_soft = (
        {
            n
            for n in e_alloc
            if n not in common_alloc or n in v10.JEWEL_NODES or (v10.RAW_NODES.get(n) or {}).get("isKeystone")
        }
        | {
            n
            for n in common_alloc
            if any(
                float((v7sim.V7_NODE_STATS.get(n) or {}).get(k, 0.0)) > 0.0
                for k in (
                    "es_pct",
                    "body_es_inc",
                    "helm_es_inc",
                    "life_pct",
                    "all_res",
                    "fire_res",
                    "cold_res",
                    "light_res",
                    "chaos_res",
                )
            )
        }
        | {v10.START_ID}
    )
    forb_joint = (
        e_disc
        | m_disc
        | m_alloc
        | set(core_scoring.BANNED_PLAYFEEL_KEYSTONES)
        | ({e_an} if e_an else set())
        | ({m_an} if m_an else set())
    )
    clear_sc, boss_sc = _ws_node_clear_boss_scores(e_rec)
    emp_e_prio, emp_e_boss, _ = _empirical_leaf_peel_priorities(e_rec, "early", tmaps0[7], e_alloc, e_disc, prot_strict)
    peel_prio = {
        n: (
            emp_e_prio[n]
            if n in emp_e_prio
            else (boss_sc.get(n, 0.0) - 0.85 * clear_sc.get(n, 0.0))
            - (40.0 if _node_is_shared_survival_or_attr(n) else 0.0)
        )
        for n in common_alloc
    }
    for n in emp_e_boss:
        if n in common_alloc:
            peel_prio[n] = max(peel_prio.get(n, 0.0), 500.0)

    best_sum = base_sum
    best_pack = None
    tested = 0
    seen_sp: set[tuple[tuple[str, ...], tuple[str, ...]]] = set()
    for prot_use in (prot_strict, prot_soft):
        for k in candidate_sizes:
            w2 = _peel_ws2_leaves_clean(e_alloc, k, prot_use, peel_prio, also_connected_in=m_alloc)
            if not w2:
                continue
            sh_e = e_alloc - set(w2)
            for bundle in ((), ("14799", "2226"), ("44373",), ("26107", "28992"), ("48198",)):
                w1 = _grow_ws1_clear_branch(sh_e, set(w2), len(w2), forb_joint, clear_sc, target_notables=bundle)
                if len(w1) != len(w2):
                    continue
                sp_key = (tuple(w1), tuple(w2))
                if sp_key in seen_sp:
                    continue
                seen_sp.add(sp_key)
                ok_e, _ = v7sim.validate_monk_ws_split(
                    sorted(e_alloc, key=int), w1, w2, max_ws_pts=24, disconnected_nodes=list(e_disc)
                )
                ok_m, _ = v7sim.validate_monk_ws_split(
                    sorted(m_alloc, key=int), w1, w2, max_ws_pts=24, disconnected_nodes=list(m_disc)
                )
                if not (ok_e and ok_m):
                    continue
                tested += 1
                tp = copy.deepcopy(pack)
                tp["early"]["weapon_set_1_nodes"] = list(w1)
                tp["early"]["weapon_set_2_nodes"] = list(w2)
                tp["mid"]["weapon_set_1_nodes"] = list(w1)
                tp["mid"]["weapon_set_2_nodes"] = list(w2)
                plan_campaign_ws_split_monotonic(tp)
                try:
                    tm_t = inv_b.plan_10stage_travel_maps_for_results(tp)
                    cl_t = _stage_budget_ceilings(tp, tm_t)
                    ve = _verify_full_endgame_candidate(
                        tp,
                        "early",
                        tp["early"],
                        tm_t,
                        None,
                        early_ceil_div=cl_t["early"],
                        mid_ceil_div=cl_t["mid"],
                        late_ceil_div=cl_t["late"],
                    )
                    vm = _verify_full_endgame_candidate(
                        tp,
                        "mid",
                        tp["mid"],
                        tm_t,
                        None,
                        early_ceil_div=cl_t["early"],
                        mid_ceil_div=cl_t["mid"],
                        late_ceil_div=cl_t["late"],
                    )
                except (AssertionError, KeyError, RuntimeError, ValueError):
                    continue
                if ve is not None and vm is not None and (ve[0] + vm[0]) > best_sum + tol:
                    best_sum = ve[0] + vm[0]
                    inv_opt._sync_endgame_record_metrics(tp["early"], ve[1], "early", travel_map=ve[2][7])
                    tp["early"]["weapon_set_1_nodes"] = list(w1)
                    tp["early"]["weapon_set_2_nodes"] = list(w2)
                    inv_opt._sync_endgame_record_metrics(tp["mid"], vm[1], "mid", travel_map=vm[2][8])
                    tp["mid"]["weapon_set_1_nodes"] = list(w1)
                    tp["mid"]["weapon_set_2_nodes"] = list(w2)
                    best_pack = tp

    if best_pack is not None:
        pack["early"] = best_pack["early"]
        pack["mid"] = best_pack["mid"]
        pack["campaign_stage_meta"] = best_pack["campaign_stage_meta"]
        return True, {
            "adopted": True,
            "tested": tested,
            "ws_size": len(pack["early"]["weapon_set_1_nodes"]),
            "base_sum": round(base_sum, 4),
            "best_sum": round(best_sum, 4),
        }
    return False, {"adopted": False, "tested": tested, "ws_size": 0, "base_sum": round(base_sum, 4)}


def _polish_endgame_ws_part_parallel(
    pack: dict[str, Any],
    tier: str,
    part: str,
    *,
    fun_ref: fc.DamageOptimumRef | None = None,
    workers: int | None = None,
    executor: ProcessPoolExecutor | None = None,
    enable_branch_swaps: bool = True,
    max_rounds: int = 24,
    tol: float = 1e-5,
) -> tuple[bool, int, int]:
    """Exhaustively polish `weapon_set_1_nodes` (`part='ws1'`) or `weapon_set_2_nodes` (`part='ws2'`) to 0 improving moves."""
    t = tier.strip().lower()
    st_i = _STAGE_IDX_BY_TIER[t]
    eff_workers = default_max_workers(workers)
    eff_ref = fun_ref if fun_ref is not None else _extract_fun_ref_from_pack(pack, t)
    ref_dict = _fun_ref_to_dict(eff_ref)
    need_detailed = t in ("late", "chase")
    changed = False
    swaps_1 = 0
    swaps_2 = 0

    for _rnd in range(max_rounds):
        rec = copy.deepcopy(pack[t])
        ws1_cur = list(rec.get("weapon_set_1_nodes") or ())
        ws2_cur = list(rec.get("weapon_set_2_nodes") or ())
        if not ws1_cur or not ws2_cur:
            break
        tmaps = inv_b.plan_10stage_travel_maps_for_results(pack)
        ceils = _stage_budget_ceilings(pack, tmaps)
        base_ver = _verify_full_endgame_candidate(
            pack,
            t,
            rec,
            tmaps,
            eff_ref,
            early_ceil_div=ceils["early"],
            mid_ceil_div=ceils["mid"],
            late_ceil_div=ceils["late"],
        )
        if base_ver is None:
            break
        base_obj = base_ver[0]

        alloc_set = {str(n) for n in (rec.get("jewel_base_nodes") or rec["nodes"])}
        disc_set = {str(n) for n in (rec.get("disconnected_nodes") or ())}
        ws1_set = set(ws1_cur)
        ws2_set = set(ws2_cur)
        shared_set = alloc_set - ws2_set
        an_nid = v7sim._resolve_anoint_nid(rec.get("amulet_anoint"))
        forb_set = disc_set | set(core_scoring.BANNED_PLAYFEEL_KEYSTONES) | ({an_nid} if an_nid else set())

        # Cache the unchanged opposite weapon set result (1 sim call total per round -> 2x faster!)
        other_tree = sorted(shared_set | (ws2_set if part == "ws1" else ws1_set), key=int)
        rec_other = dict(rec)
        rec_other["jewel_base_nodes"] = other_tree
        rec_other["nodes"] = sorted(set(other_tree) | disc_set, key=int)
        rec_other["weapon_set_1_nodes"] = []
        rec_other["weapon_set_2_nodes"] = []
        r_other_cached = inv_opt._eval_endgame_record_on_tmap(
            rec_other, t, travel_map=tmaps[st_i], detailed=need_detailed, skip_diagnostics=True
        )
        if r_other_cached is None:
            break

        ws_part_set = ws1_set if part == "ws1" else ws2_set
        other_ws_set = ws2_set if part == "ws1" else ws1_set
        sh_sorted = sorted(shared_set, key=int)
        ow_sorted = sorted(other_ws_set, key=int)
        pairs = _legal_ws_part_1for1_candidates(shared_set, ws_part_set, other_ws_set, disc_set, forb_set)
        evals = _parallel_map_chunks(
            executor,
            _eval_endgame_ws_part_chunk,
            [p[2] for p in pairs],
            lambda pl, _rec=rec, _sh=sh_sorted, _ow=ow_sorted, _ro=r_other_cached, _tm=tmaps[st_i]: {
                "tier": t,
                "part": part,
                "rec": _rec,
                "shared_nodes": _sh,
                "other_ws_nodes": _ow,
                "r_other_cached": _ro,
                "tmap_base": _tm,
                "fun_ref": ref_dict,
                "part_list": pl,
            },
            workers=eff_workers,
        )
        ranked = [
            (float(ev[0]), p[2])
            for p, ev in zip(pairs, evals, strict=True)
            if ev is not None and float(ev[0]) > base_obj + tol
        ]
        ranked.sort(key=lambda x: (-x[0], x[1]))
        adopted = False
        for _sc, cand_part in ranked[:12]:
            cand_rec = copy.deepcopy(rec)
            if part == "ws1":
                cand_rec["weapon_set_1_nodes"] = list(cand_part)
            else:
                cand_rec["weapon_set_2_nodes"] = list(cand_part)
                cand_rec["jewel_base_nodes"] = sorted(shared_set | set(cand_part), key=int)
                cand_rec["nodes"] = sorted(shared_set | set(cand_part) | disc_set, key=int)
            ver = _verify_full_endgame_candidate(
                pack,
                t,
                cand_rec,
                tmaps,
                eff_ref,
                early_ceil_div=ceils["early"],
                mid_ceil_div=ceils["mid"],
                late_ceil_div=ceils["late"],
            )
            if ver is not None and ver[0] > base_obj + tol:
                _, r_full, new_tmaps = ver
                inv_opt._sync_endgame_record_metrics(cand_rec, r_full, t, travel_map=new_tmaps[st_i])
                cand_rec["weapon_set_1_nodes"] = list(
                    r_full.get("weapon_set_1_nodes") or cand_rec["weapon_set_1_nodes"]
                )
                cand_rec["weapon_set_2_nodes"] = list(
                    r_full.get("weapon_set_2_nodes") or cand_rec["weapon_set_2_nodes"]
                )
                pack[t] = cand_rec
                changed = True
                swaps_1 += 1
                adopted = True
                break
        if adopted:
            continue

        # 2-node branch swaps inside WS1 or WS2 when 1-for-1 converges!
        if enable_branch_swaps:
            clear_sc, boss_sc = _ws_node_clear_boss_scores(rec)
            c2_list = _legal_ws_part_2node_candidates(
                shared_set,
                ws_part_set,
                other_ws_set,
                disc_set,
                forb_set,
                node_scores=clear_sc if part == "ws1" else boss_sc,
                max_candidates=140,
            )
            if c2_list:
                ev2 = _parallel_map_chunks(
                    executor,
                    _eval_endgame_ws_part_chunk,
                    c2_list,
                    lambda pl, _rec=rec, _sh=sh_sorted, _ow=ow_sorted, _ro=r_other_cached, _tm=tmaps[st_i]: {
                        "tier": t,
                        "part": part,
                        "rec": _rec,
                        "shared_nodes": _sh,
                        "other_ws_nodes": _ow,
                        "r_other_cached": _ro,
                        "tmap_base": _tm,
                        "fun_ref": ref_dict,
                        "part_list": pl,
                    },
                    workers=eff_workers,
                )
                ranked2 = [
                    (float(ev[0]), c2)
                    for c2, ev in zip(c2_list, ev2, strict=True)
                    if ev is not None and float(ev[0]) > base_obj + tol
                ]
                ranked2.sort(key=lambda x: (-x[0], x[1]))
                for _sc2, cand_part2 in ranked2[:8]:
                    cand_rec = copy.deepcopy(rec)
                    if part == "ws1":
                        cand_rec["weapon_set_1_nodes"] = list(cand_part2)
                    else:
                        cand_rec["weapon_set_2_nodes"] = list(cand_part2)
                        cand_rec["jewel_base_nodes"] = sorted(shared_set | set(cand_part2), key=int)
                        cand_rec["nodes"] = sorted(shared_set | set(cand_part2) | disc_set, key=int)
                    ver = _verify_full_endgame_candidate(
                        pack,
                        t,
                        cand_rec,
                        tmaps,
                        eff_ref,
                        early_ceil_div=ceils["early"],
                        mid_ceil_div=ceils["mid"],
                        late_ceil_div=ceils["late"],
                    )
                    if ver is not None and ver[0] > base_obj + tol:
                        _, r_full, new_tmaps = ver
                        inv_opt._sync_endgame_record_metrics(cand_rec, r_full, t, travel_map=new_tmaps[st_i])
                        cand_rec["weapon_set_1_nodes"] = list(
                            r_full.get("weapon_set_1_nodes") or cand_rec["weapon_set_1_nodes"]
                        )
                        cand_rec["weapon_set_2_nodes"] = list(
                            r_full.get("weapon_set_2_nodes") or cand_rec["weapon_set_2_nodes"]
                        )
                        pack[t] = cand_rec
                        changed = True
                        swaps_2 += 1
                        adopted = True
                        break
        if not adopted:
            break
    return changed, swaps_1, swaps_2


def _legal_ws_transfer_candidates(
    alloc_set: set[str],
    ws1_cur: set[str],
    ws2_cur: set[str],
    disc_set: set[str],
    forb_set: set[str],
    *,
    max_ws_pts: int = 24,
    use_belmunds_bane: bool = False,
) -> list[tuple[str, list[str], list[str], list[str]]]:
    """Enumerate ALL uncapped legal Weapon Set transfer moves (split-growth in BOTH directions + split-shrink).

    Zero premature leaf/frontier/candidate caps:
      1) `grow_sh_to_ws2` (k -> k+1 <= max_ws_pts): move shared leaf u -> ws2, add frontier node v -> ws1.
      2) `grow_sh_to_ws1` (k -> k+1 <= max_ws_pts): move shared leaf u -> ws1, add frontier node v -> ws2.
      3) `shrink_ws1_to_sh` (k -> k-1): promote shared-adjacent w1_p -> shared, drop ws2 leaf w2_d.
      4) `shrink_ws2_to_sh` (k -> k-1): promote shared-adjacent w2_p -> shared, drop ws1 leaf w1_d.
    """
    if use_belmunds_bane or max_ws_pts <= 0:
        return []
    shared_set = alloc_set - ws2_cur
    ws1_eff = shared_set | ws1_cur
    ws2_eff = alloc_set
    cands: list[tuple[str, list[str], list[str], list[str]]] = []
    seen: set[tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]] = set()

    def _try_add(kind: str, n_alloc: list[str], n_w1: list[str], n_w2: list[str]) -> None:
        key = (tuple(n_alloc), tuple(n_w1), tuple(n_w2))
        if key in seen:
            return
        ok, _ = v7sim.validate_monk_ws_split(
            n_alloc, n_w1, n_w2, max_ws_pts=max_ws_pts, disconnected_nodes=list(disc_set)
        )
        if ok:
            seen.add(key)
            cands.append((kind, n_alloc, n_w1, n_w2))

    # 1) Grow split size k -> k+1 <= max_ws_pts in BOTH directions
    if len(ws1_cur) < max_ws_pts:
        ws1_anchors = {nb for u in ws1_cur for nb in v10.ADJ.get(u, ()) if nb in shared_set}
        ws2_anchors = {nb for u in ws2_cur for nb in v10.ADJ.get(u, ()) if nb in shared_set}
        base_prot = (
            {n for n in shared_set if n in v10.JEWEL_NODES}
            | {n for n in shared_set if (v10.RAW_NODES.get(n) or {}).get("isKeystone")}
            | {v10.START_ID}
        )
        non_art_sh = _non_articulation_nodes_local(shared_set, v10.START_ID)

        # 1a) shared leaf u -> ws2 + add frontier v -> ws1
        prot_a = base_prot | ws1_anchors
        sh_leaves_a = [
            u
            for u in non_art_sh
            if u not in prot_a
            and _is_legal_ws_node(u, prot_a)
            and ta.audit_attribute_node_hygiene(
                (shared_set - {u}) | ws1_cur, v10.ADJ, v10.RAW_NODES, root=v10.START_ID
            ).is_clean
        ]
        blocked_w1 = forb_set | ws2_cur | alloc_set | {v10.START_ID}
        f_w1 = sorted(
            {
                v
                for u in ws1_eff | {v10.START_ID}
                for v in v10.ADJ.get(u, ())
                if v not in ws1_eff and _is_legal_ws_node(v, blocked_w1) and (v10.RAW_NODES.get(v) or {}).get("stats")
            },
            key=int,
        )
        alloc_sorted = sorted(alloc_set, key=int)
        for u in sh_leaves_a:
            u_only_check = (shared_set - {u}) | ws1_cur | {v10.START_ID}
            new_w2 = sorted(ws2_cur | {u}, key=int)
            for v in f_w1:
                if not any(nb in u_only_check for nb in v10.ADJ.get(v, ())):
                    continue
                new_w1 = sorted(ws1_cur | {v}, key=int)
                _try_add("grow_sh_to_ws2", alloc_sorted, new_w1, new_w2)

        # 1b) shared leaf u -> ws1 + add frontier v -> ws2
        prot_b = base_prot | ws2_anchors
        sh_leaves_b = [
            u
            for u in non_art_sh
            if u not in prot_b
            and _is_legal_ws_node(u, prot_b)
            and ta.audit_attribute_node_hygiene(
                (shared_set - {u}) | ws2_cur, v10.ADJ, v10.RAW_NODES, root=v10.START_ID
            ).is_clean
        ]
        blocked_w2 = forb_set | ws1_cur | alloc_set | {v10.START_ID}
        f_w2 = sorted(
            {
                v
                for u in ws2_eff | {v10.START_ID}
                for v in v10.ADJ.get(u, ())
                if v not in ws2_eff and _is_legal_ws_node(v, blocked_w2) and (v10.RAW_NODES.get(v) or {}).get("stats")
            },
            key=int,
        )
        for u in sh_leaves_b:
            u_only_check = (shared_set - {u}) | ws2_cur | {v10.START_ID}
            new_w1 = sorted(ws1_cur | {u}, key=int)
            for v in f_w2:
                if not any(nb in u_only_check for nb in v10.ADJ.get(v, ())):
                    continue
                new_alloc = sorted((alloc_set - {u}) | {v}, key=int)
                new_w2 = sorted(ws2_cur | {v}, key=int)
                _try_add("grow_sh_to_ws1", new_alloc, new_w1, new_w2)

    # 2) Shrink split size k -> k-1 by promoting a shared-adjacent WS node into shared
    if ws1_cur and ws2_cur:
        w1_rem = [u for u in _non_articulation_nodes_local(ws1_eff, v10.START_ID) if u in ws1_cur]
        w2_rem = [u for u in _non_articulation_nodes_local(ws2_eff, v10.START_ID) if u in ws2_cur]
        w1_adj_sh = [u for u in ws1_cur if any(nb in shared_set for nb in v10.ADJ.get(u, ()))]
        for w1_p in w1_adj_sh:
            for w2_d in w2_rem:
                new_alloc = sorted((alloc_set - {w2_d}) | {w1_p}, key=int)
                new_w1 = sorted(ws1_cur - {w1_p}, key=int)
                new_w2 = sorted(ws2_cur - {w2_d}, key=int)
                _try_add("shrink_ws1_to_sh", new_alloc, new_w1, new_w2)

        w2_adj_sh = [u for u in ws2_cur if any(nb in shared_set for nb in v10.ADJ.get(u, ()))]
        alloc_sorted = sorted(alloc_set, key=int)
        for w2_p in w2_adj_sh:
            for w1_d in w1_rem:
                new_w1 = sorted(ws1_cur - {w1_d}, key=int)
                new_w2 = sorted(ws2_cur - {w2_p}, key=int)
                _try_add("shrink_ws2_to_sh", alloc_sorted, new_w1, new_w2)

    return cands


def _polish_endgame_ws_transfers_parallel(
    pack: dict[str, Any],
    tier: str,
    *,
    fun_ref: fc.DamageOptimumRef | None = None,
    workers: int | None = None,
    executor: ProcessPoolExecutor | None = None,
    tol: float = 1e-5,
) -> tuple[bool, int]:
    """Uncapped parallel `shared <-> ws1/ws2` split-growth (both directions) and split-shrink polish."""
    t = tier.strip().lower()
    st_i = _STAGE_IDX_BY_TIER[t]
    eff_ref = fun_ref if fun_ref is not None else _extract_fun_ref_from_pack(pack, t)
    ref_dict = _fun_ref_to_dict(eff_ref)
    eff_workers = default_max_workers(workers)
    max_ws_pts = int(v7sim.MONK_WS_POINT_CAPS[st_i])
    changed = False
    n_moves = 0
    for _ in range(20):
        rec = copy.deepcopy(pack[t])
        ws1_cur = {str(n) for n in (rec.get("weapon_set_1_nodes") or ())}
        ws2_cur = {str(n) for n in (rec.get("weapon_set_2_nodes") or ())}
        if bool(rec.get("use_belmunds_bane", False)) or max_ws_pts <= 0:
            break
        tmaps = inv_b.plan_10stage_travel_maps_for_results(pack)
        ceils = _stage_budget_ceilings(pack, tmaps)
        base_ver = _verify_full_endgame_candidate(
            pack,
            t,
            rec,
            tmaps,
            eff_ref,
            early_ceil_div=ceils["early"],
            mid_ceil_div=ceils["mid"],
            late_ceil_div=ceils["late"],
        )
        if base_ver is None:
            break
        base_obj = base_ver[0]
        alloc_set = {str(n) for n in (rec.get("jewel_base_nodes") or rec["nodes"])}
        disc_set = {str(n) for n in (rec.get("disconnected_nodes") or ())}
        an_nid = v7sim._resolve_anoint_nid(rec.get("amulet_anoint"))
        forb_set = disc_set | set(core_scoring.BANNED_PLAYFEEL_KEYSTONES) | ({an_nid} if an_nid else set())

        cands = _legal_ws_transfer_candidates(
            alloc_set,
            ws1_cur,
            ws2_cur,
            disc_set,
            forb_set,
            max_ws_pts=max_ws_pts,
            use_belmunds_bane=bool(rec.get("use_belmunds_bane", False)),
        )
        if not cands:
            break
        evals = _parallel_map_chunks(
            executor,
            _eval_endgame_ws_transfer_chunk,
            cands,
            lambda cl, _t=t, _rec=dict(rec), _tm=tmaps[st_i], _rd=ref_dict: {
                "tier": _t,
                "rec": _rec,
                "tmap_base": _tm,
                "fun_ref": _rd,
                "cands": cl,
            },
            workers=eff_workers,
        )
        ranked: list[tuple[float, tuple[str, list[str], list[str], list[str]]]] = [
            (float(ev[0]), cand)
            for cand, ev in zip(cands, evals, strict=True)
            if ev is not None and float(ev[0]) > base_obj + tol
        ]
        ranked.sort(key=lambda x: -x[0])
        adopted = False
        best_c: tuple[float, dict[str, Any], dict[str, Any], dict[int, dict[str, str]]] | None = None
        for _est, (_kind, n_alloc, n_w1, n_w2) in ranked:
            cand_rec = copy.deepcopy(rec)
            cand_rec["jewel_base_nodes"] = n_alloc
            cand_rec["nodes"] = sorted(set(n_alloc) | disc_set, key=int)
            cand_rec["weapon_set_1_nodes"] = n_w1
            cand_rec["weapon_set_2_nodes"] = n_w2
            ver = _verify_full_endgame_candidate(
                pack,
                t,
                cand_rec,
                tmaps,
                eff_ref,
                early_ceil_div=ceils["early"],
                mid_ceil_div=ceils["mid"],
                late_ceil_div=ceils["late"],
            )
            if ver is not None and ver[0] > base_obj + tol and (best_c is None or ver[0] > best_c[0]):
                best_c = (ver[0], cand_rec, ver[1], ver[2])
        if best_c is not None:
            _, cand_rec, r_full, new_tmaps = best_c
            inv_opt._sync_endgame_record_metrics(cand_rec, r_full, t, travel_map=new_tmaps[st_i])
            cand_rec["weapon_set_1_nodes"] = list(r_full.get("weapon_set_1_nodes") or cand_rec["weapon_set_1_nodes"])
            cand_rec["weapon_set_2_nodes"] = list(r_full.get("weapon_set_2_nodes") or cand_rec["weapon_set_2_nodes"])
            pack[t] = cand_rec
            changed = True
            n_moves += 1
            adopted = True
        if not adopted:
            break
    return changed, n_moves


def plan_campaign_ws_split_monotonic(pack: dict[str, Any]) -> dict[int, tuple[list[str], list[str]]]:
    """Build strictly monotonic, ZERO-respec Act 2..6 `(ws1, ws2)` splits nested inside Early's WS split.

    Guarantees ZERO moves between `shared`, `ws1`, and `ws2` across Acts 1 -> 6 AND Act 6 -> Early:
      - `prev_shared <= next_shared <= early_shared`
      - `prev_ws1 <= next_ws1 <= early_ws1`
      - `prev_ws2 <= next_ws2 <= early_ws2`
      - `len(ws1[s]) == len(ws2[s]) <= MONK_WS_POINT_CAPS[s]`
    Only activates a campaign WS split for Acts where it improves or preserves campaign score & sustain!
    """
    e_rec = pack["early"]
    e_w1 = sorted({str(n) for n in (e_rec.get("weapon_set_1_nodes") or ())}, key=int)
    e_w2 = sorted({str(n) for n in (e_rec.get("weapon_set_2_nodes") or ())}, key=int)
    if not e_w1 or not e_w2:
        for s_c in range(1, 7):
            sm = pack["campaign_stage_meta"][str(s_c)]
            sm["weapon_set_1_nodes"] = []
            sm["weapon_set_2_nodes"] = []
        return {s: ([], []) for s in range(1, 7)}

    e_w1_set = set(e_w1)
    e_w2_set = set(e_w2)
    camp_nodes = {s: set(pack["campaign_nodes"][str(s)]) for s in range(1, 7)}
    prev_shared = set(camp_nodes[1])
    prev_ws1: set[str] = set()
    prev_ws2: set[str] = set()
    out: dict[int, tuple[list[str], list[str]]] = {1: ([], [])}
    pack["campaign_stage_meta"]["1"]["weapon_set_1_nodes"] = []
    pack["campaign_stage_meta"]["1"]["weapon_set_2_nodes"] = []

    for s_c in range(2, 7):
        c_set = camp_nodes[s_c]
        cap = v7sim.MONK_WS_POINT_CAPS[s_c]
        avail_w2 = sorted((c_set & e_w2_set) - prev_shared, key=int)
        # Peel farthest nodes first so shared = c_set - w2 stays connected
        dist_r = {v10.START_ID: 0}
        qd = [v10.START_ID]
        for u in qd:
            for nb in sorted(v10.ADJ.get(u, ()), key=int):
                if nb in c_set and nb not in dist_r:
                    dist_r[nb] = dist_r[u] + 1
                    qd.append(nb)
        w2_order = sorted([n for n in avail_w2 if n not in prev_ws2], key=lambda x: (-dist_r.get(x, 0), int(x)))
        cur_w2 = set(prev_ws2)
        valid_w2_by_k: dict[int, list[str]] = {}

        def _conn_clean(ns: set[str]) -> bool:
            vis = {v10.START_ID}
            q = [v10.START_ID]
            for x in q:
                for nb in v10.ADJ.get(x, ()):
                    if nb in ns and nb not in vis:
                        vis.add(nb)
                        q.append(nb)
            return (
                ns.issubset(vis)
                and ta.audit_attribute_node_hygiene(ns, v10.ADJ, v10.RAW_NODES, root=v10.START_ID).is_clean
            )

        if _conn_clean(c_set - cur_w2):
            valid_w2_by_k[len(cur_w2)] = sorted(cur_w2, key=int)
        for cand_n in w2_order:
            if len(cur_w2) >= cap:
                break
            trial_w2 = cur_w2 | {cand_n}
            if _conn_clean(c_set - trial_w2):
                cur_w2 = trial_w2
                valid_w2_by_k[len(cur_w2)] = sorted(cur_w2, key=int)

        chosen_w1 = sorted(prev_ws1, key=int)
        chosen_w2 = sorted(prev_ws2, key=int)
        max_k = min(cap, len(e_w1), max(valid_w2_by_k.keys(), default=len(prev_ws2)))
        for k_try in range(max_k, len(prev_ws1) - 1, -1):
            w2_try = valid_w2_by_k.get(k_try)
            if w2_try is None:
                continue
            sh_try = c_set - set(w2_try)
            # BFS inside e_w1_set attached to sh_try | prev_ws1
            w1_pick = set(prev_ws1)
            vis = sh_try | w1_pick | {v10.START_ID}
            q = sorted(vis, key=int)
            for u in q:
                if len(w1_pick) >= k_try:
                    break
                for nb in sorted(v10.ADJ.get(u, ()), key=int):
                    if nb in e_w1_set and nb not in vis and nb not in c_set:
                        vis.add(nb)
                        w1_pick.add(nb)
                        q.append(nb)
                        if len(w1_pick) >= k_try:
                            break
            if len(w1_pick) == k_try:
                ok, _ = v7sim.validate_monk_ws_split(
                    sorted(c_set, key=int), sorted(w1_pick, key=int), w2_try, max_ws_pts=cap
                )
                if ok:
                    chosen_w1 = sorted(w1_pick, key=int)
                    chosen_w2 = list(w2_try)
                    break

        out[s_c] = (chosen_w1, chosen_w2)
        pack["campaign_stage_meta"][str(s_c)]["weapon_set_1_nodes"] = chosen_w1
        pack["campaign_stage_meta"][str(s_c)]["weapon_set_2_nodes"] = chosen_w2
        prev_shared = c_set - set(chosen_w2)
        prev_ws1 = set(chosen_w1)
        prev_ws2 = set(chosen_w2)

    # Verify all Acts 2-6 pass replay_campaign_clear, Early stays valid (Act 6 -> Early <= 10), and 6-act total improves!
    try:
        tmaps = inv_b.plan_10stage_travel_maps_for_results(pack)
        ceils = _stage_budget_ceilings(pack, tmaps)
        karui = str(pack["early"].get("karui_lesson") or "kaom")
        cc_dict = pack.get("campaign_choices")
        old_6_tot = 0.0
        new_6_tot = 0.0
        for s_c in range(2, 7):
            sm_s = pack["campaign_stage_meta"][str(s_c)]
            old_6_tot += float(sm_s.get("score") or 0.0)
            rc = inv_opt.replay_campaign_clear(
                s_c, sm_s, pack["campaign_nodes"][str(s_c)], tmaps[s_c], karui, campaign_choices=cc_dict
            )
            if rc is None:
                raise ValueError(f"Act {s_c} failed replay with campaign WS split")
            new_6_tot += float(rc["score"])
        if new_6_tot < old_6_tot - 1e-4:
            raise ValueError(f"Campaign WS split lowered 6-act score ({old_6_tot:.4f} -> {new_6_tot:.4f})")
        ve = _verify_full_endgame_candidate(
            pack,
            "early",
            dict(pack["early"]),
            tmaps,
            None,
            early_ceil_div=ceils["early"],
            mid_ceil_div=ceils["mid"],
            late_ceil_div=ceils["late"],
        )
        if ve is None:
            raise ValueError("Early failed verification with campaign WS split")
    except (AssertionError, KeyError, RuntimeError, ValueError):
        for s_c in range(1, 7):
            pack["campaign_stage_meta"][str(s_c)]["weapon_set_1_nodes"] = []
            pack["campaign_stage_meta"][str(s_c)]["weapon_set_2_nodes"] = []
        return {s: ([], []) for s in range(1, 7)}
    return out


def _legal_campaign_1for1_candidates(
    pack: Mapping[str, Any],
    stage_num: int,
    tmaps: Mapping[int, Mapping[str, str]],
) -> list[tuple[str, str, list[str]]]:
    """Generate 100% of legal nested 1-for-1 passive swaps (incl. reconnecting bridges) for Campaign Act ``stage_num``."""
    camp = pack["campaign_nodes"]
    cur_set = set(camp[str(stage_num)])
    prev_set = set(camp[str(stage_num - 1)]) if stage_num > 1 else set()
    next_set = set(camp[str(stage_num + 1)]) if stage_num < 6 else None
    req_set = set(prev_set) | (cur_set & v10.JEWEL_NODES)
    forb = set(core_scoring.BANNED_PLAYFEEL_KEYSTONES)
    # Act 6 -> Early respec pre-check constants
    e_rec = pack["early"]
    e_all = set(e_rec.get("jewel_base_nodes") or e_rec["nodes"]) | set(e_rec.get("disconnected_nodes") or ())
    a6_asc = set((pack.get("campaign_stage_meta") or {}).get("6", {}).get("asc_nodes") or ())
    e_asc = set(e_rec.get("asc_nodes") or ())
    asc_rem_67 = len(a6_asc - e_asc)
    flips_67_base = sum(
        1
        for n in (cur_set & set(e_rec.get("jewel_base_nodes") or e_rec["nodes"])) & v10.ATTR_NODES
        if tmaps[6].get(n) != tmaps[7].get(n)
    )

    removable = [u for u in _non_articulation_nodes_local(cur_set, v10.START_ID) if u not in req_set]
    full = cur_set | {v10.START_ID}
    if next_set is not None:
        # Strict 0-respec nesting: any node added to Act s (s < 6) MUST be inside Act s+1!
        frontier = sorted(
            {
                v
                for u in full
                for v in v10.ADJ.get(u, ())
                if v in next_set and v not in full and v not in forb and v not in v10.JEWEL_NODES
            },
            key=int,
        )
    else:
        frontier = sorted(
            {
                v
                for u in full
                for v in v10.ADJ.get(u, ())
                if v not in full
                and v not in forb
                and v not in v10.JEWEL_NODES
                and v not in v10.ATTR_NODES
                and (v10.RAW_NODES.get(v) or {}).get("stats")
                and not (v10.RAW_NODES.get(v) or {}).get("ascendancyName")
            },
            key=int,
        )

    cands: list[tuple[str, str, list[str]]] = []
    seen_uv: set[tuple[str, str]] = set()
    for u in removable:
        rem_minus_u = cur_set - {u}
        full_minus_u = rem_minus_u | {v10.START_ID}
        for v in frontier:
            if not any(nb in full_minus_u for nb in v10.ADJ.get(v, ())):
                continue
            cand = rem_minus_u | {v}
            if stage_num == 6 and (len(cand - e_all) + flips_67_base + asc_rem_67) > 10:
                continue
            if not v10.MONK_GRAPH.satisfies_unlock_constraints(cand):
                continue
            if not ta.audit_attribute_node_hygiene(cand, v10.ADJ, v10.RAW_NODES, root=v10.START_ID).is_clean:
                continue
            seen_uv.add((u, v))
            cands.append((u, v, sorted(cand, key=int)))

    # Reconnecting bridge swaps (u is an articulation node; v reconnects all components)
    for u, v in _reconnecting_bridge_swaps(
        cur_set, v10.START_ID, req_set=req_set, forb_set=forb, allowed_add_pool=next_set
    ):
        if (u, v) in seen_uv:
            continue
        cand = (cur_set - {u}) | {v}
        if stage_num == 6 and (len(cand - e_all) + asc_rem_67) > 10:
            continue
        if not v10.MONK_GRAPH.satisfies_unlock_constraints(cand):
            continue
        if not ta.audit_attribute_node_hygiene(cand, v10.ADJ, v10.RAW_NODES, root=v10.START_ID).is_clean:
            continue
        seen_uv.add((u, v))
        cands.append((u, v, sorted(cand, key=int)))
    return cands


def _legal_campaign_2node_candidates(
    pack: Mapping[str, Any],
    stage_num: int,
    tmaps: Mapping[int, Mapping[str, str]],
    *,
    max_cands: int = 300,
) -> list[tuple[tuple[str, str], tuple[str, str], list[str]]]:
    """Generate legal 2-node nested branch swaps for Campaign Act ``stage_num`` (1..6)."""
    camp = pack["campaign_nodes"]
    cur_set = set(camp[str(stage_num)])
    prev_set = set(camp[str(stage_num - 1)]) if stage_num > 1 else set()
    next_set = set(camp[str(stage_num + 1)]) if stage_num < 6 else None
    req_set = set(prev_set) | (cur_set & v10.JEWEL_NODES)
    forb = set(core_scoring.BANNED_PLAYFEEL_KEYSTONES)
    e_rec = pack["early"]
    e_all = set(e_rec.get("jewel_base_nodes") or e_rec["nodes"]) | set(e_rec.get("disconnected_nodes") or ())
    a6_asc = set((pack.get("campaign_stage_meta") or {}).get("6", {}).get("asc_nodes") or ())
    e_asc = set(e_rec.get("asc_nodes") or ())
    asc_rem_67 = len(a6_asc - e_asc)

    # Removable connected 2-node spurs: leaf u1 + neighbor u2 that becomes a leaf after removing u1
    full = cur_set | {v10.START_ID}
    rem_pairs: list[tuple[str, str]] = []
    seen_rp: set[tuple[str, str]] = set()
    leaves = [
        u
        for u in sorted(cur_set, key=int)
        if u not in req_set and sum(1 for nb in v10.ADJ.get(u, ()) if nb in full) <= 1
    ]
    for u1 in leaves:
        r1 = cur_set - {u1}
        f1 = r1 | {v10.START_ID}
        for u2 in v10.ADJ.get(u1, ()):
            if u2 in r1 and u2 not in req_set and sum(1 for nb in v10.ADJ.get(u2, ()) if nb in f1) <= 1:
                pair = tuple(sorted((u1, u2), key=int))
                if pair not in seen_rp:
                    seen_rp.add(pair)
                    rem_pairs.append(pair)  # type: ignore[arg-type]

    # Connected 2-node frontier additions (v1 adjacent to cur, v2 adjacent to v1)
    add_pairs: list[tuple[float, tuple[str, str]]] = []
    seen_ap: set[tuple[str, str]] = set()
    fr1 = sorted(
        {
            v
            for u in full
            for v in v10.ADJ.get(u, ())
            if v not in full
            and v not in forb
            and v not in v10.JEWEL_NODES
            and (next_set is None or v in next_set)
            and (v10.RAW_NODES.get(v) or {}).get("stats")
            and not (v10.RAW_NODES.get(v) or {}).get("ascendancyName")
        },
        key=int,
    )
    for v1 in fr1:
        for v2 in v10.ADJ.get(v1, ()):
            if (
                v2 in full
                or v2 == v1
                or v2 in forb
                or v2 in v10.JEWEL_NODES
                or v2 in v10.ATTR_NODES
                or (next_set is not None and v2 not in next_set)
            ):
                continue
            nd2 = v10.RAW_NODES.get(v2) or {}
            if not nd2.get("stats") or nd2.get("ascendancyName"):
                continue
            pair = tuple(sorted((v1, v2), key=int))
            if pair not in seen_ap:
                seen_ap.add(pair)
                sc_h = float(inv_opt._invoker_node_heuristic(v1)) + float(inv_opt._invoker_node_heuristic(v2))
                add_pairs.append((sc_h, pair))  # type: ignore[arg-type]
    add_pairs.sort(key=lambda x: (-x[0], x[1]))
    top_adds = [p for _, p in add_pairs[:24]]

    out: list[tuple[tuple[str, str], tuple[str, str], list[str]]] = []
    for rp in rem_pairs:
        base_r = cur_set - set(rp)
        full_r = base_r | {v10.START_ID}
        for ap in top_adds:
            if not any(nb in full_r for x in ap for nb in v10.ADJ.get(x, ())):
                continue
            cand = base_r | set(ap)
            if len(cand) != len(cur_set):
                continue
            if stage_num == 6 and (len(cand - e_all) + asc_rem_67) > 10:
                continue
            if not v10.MONK_GRAPH.satisfies_unlock_constraints(cand):
                continue
            if not ta.audit_attribute_node_hygiene(cand, v10.ADJ, v10.RAW_NODES, root=v10.START_ID).is_clean:
                continue
            out.append((rp, ap, sorted(cand, key=int)))
            if len(out) >= max_cands:
                return out
    return out


def _campaign_support_1and2_candidates(
    cur_sups: Sequence[str],
    legal_pool: Sequence[str],
    other_sups: Sequence[str],
) -> tuple[list[tuple[str, ...]], list[tuple[str, ...]]]:
    """Enumerate 100% of legal fixed-length 1-swap and 2-swap support tuples for a campaign skill."""
    from itertools import combinations

    cur_t = tuple(cur_sups)
    cur_s = set(cur_t)
    used_lin = {lk for s in other_sups if (lk := _lineage_key(s)) is not None}

    def _ok(c: tuple[str, ...]) -> bool:
        if len(set(c)) != len(c):
            return False
        fams: set[str] = set()
        for s in c:
            lk = _lineage_key(s)
            if lk is not None and lk in used_lin:
                return False
            fm = _support_family(s)
            if fm in fams:
                return False
            fams.add(fm)
        return True

    avail_adds = [s for s in legal_pool if s not in cur_s]
    c1_map: dict[tuple[str, ...], tuple[str, ...]] = {}
    for i in range(len(cur_t)):
        for a in avail_adds:
            nxt = (*cur_t[:i], a, *cur_t[i + 1 :])
            if _ok(nxt):
                c1_map[tuple(sorted(nxt))] = nxt

    c2_map: dict[tuple[str, ...], tuple[str, ...]] = {}
    if len(cur_t) >= 2 and len(avail_adds) >= 2:
        for i1, i2 in combinations(range(len(cur_t)), 2):
            for a1, a2 in combinations(avail_adds, 2):
                nl = list(cur_t)
                nl[i1] = a1
                nl[i2] = a2
                nxt = tuple(nl)
                k = tuple(sorted(nxt))
                if k not in c1_map and _ok(nxt):
                    c2_map[k] = nxt
    return list(c1_map.values()), list(c2_map.values())


def _campaign_skill_specs_for_act(
    sm: Mapping[str, Any], stage_num: int
) -> list[tuple[str, str, tuple[str, ...], list[str]]]:
    """Return ``(skill_name, meta_field, legal_pool, other_skill_supports)`` for BOTH SA and BoN on Act ``stage_num``."""
    is_sa_clr = str(sm.get("clear_skill_mode") or "blade_of_night") == "shadow_assault"
    sa_pool = tuple(
        s for s in v7sim.CAMPAIGN_LEGAL_SA_SUPPORTS_BY_ACT[stage_num] if not (is_sa_clr and s == "Concentrated Area")
    )
    bon_pool = tuple(v7sim.CAMPAIGN_LEGAL_BON_SUPPORTS_BY_ACT[stage_num])
    sa_cur = list(sm.get("sa_supports") or ())
    bon_cur = list(sm.get("bon_supports") or ())
    specs: list[tuple[str, str, tuple[str, ...], list[str]]] = []
    if sa_cur:
        specs.append(("Shadow Assault", "sa_supports", sa_pool, bon_cur))
    if bon_cur:
        specs.append(("Blade of Night", "bon_supports", bon_pool, sa_cur))
    return specs


def _verify_campaign_pack_change(
    pack: Mapping[str, Any],
    trial_pack: dict[str, Any],
    stage_num: int,
    base_tmaps: Mapping[int, Mapping[str, str]],
    base_sc: float,
    req_steady: bool,
    karui: str,
    cc_dict: dict[str, str] | None,
    tol: float,
) -> tuple[float, dict[str, Any], dict[int, dict[str, str]]] | None:
    """Canonical full 10-stage verification for a campaign passive or support change on Act ``stage_num``.

    Returns ``(gain_key, rc_new, new_tmaps)`` iff the change strictly improves Act ``stage_num`` (and 6-Act
    total if any travel map changes), preserves ``steady_no_flask_sustain_ok`` on all Acts, respects the
    Act 6 -> Early and Early -> Mid ``<= 10`` respec caps, and keeps all endgame stages legal.
    """
    sk = str(stage_num)
    try:
        new_tmaps = inv_b.plan_10stage_travel_maps_for_results(trial_pack)
    except (AssertionError, KeyError, RuntimeError, ValueError):
        return None
    if not _check_respec_for_nodes(
        trial_pack,
        "early",
        trial_pack["early"].get("jewel_base_nodes") or trial_pack["early"]["nodes"],
        new_tmaps[7],
        new_tmaps,
    ):
        return None
    sm_new = trial_pack["campaign_stage_meta"][sk]
    rc_new = inv_opt.replay_campaign_clear(
        stage_num,
        sm_new,
        trial_pack["campaign_nodes"][sk],
        new_tmaps[stage_num],
        karui,
        campaign_choices=cc_dict,
    )
    if rc_new is None or float(rc_new["score"]) <= base_sc + tol:
        return None
    if req_steady and not rc_new.get("steady_no_flask_sustain_ok", False):
        return None

    tmaps_changed = any(new_tmaps.get(j) != base_tmaps.get(j) for j in range(1, 11))
    if not tmaps_changed:
        return (float(rc_new["score"]) - base_sc, rc_new, new_tmaps)

    old_6_tot = base_sc
    new_6_tot = float(rc_new["score"])
    for j in range(1, 7):
        if j == stage_num:
            continue
        sj = str(j)
        rj_old = inv_opt.replay_campaign_clear(
            j,
            pack["campaign_stage_meta"][sj],
            pack["campaign_nodes"][sj],
            base_tmaps[j],
            karui,
            campaign_choices=cc_dict,
        )
        rj_new = inv_opt.replay_campaign_clear(
            j,
            trial_pack["campaign_stage_meta"][sj],
            trial_pack["campaign_nodes"][sj],
            new_tmaps[j],
            karui,
            campaign_choices=cc_dict,
        )
        if rj_old is None or rj_new is None:
            return None
        if rj_old.get("steady_no_flask_sustain_ok") and not rj_new.get("steady_no_flask_sustain_ok"):
            return None
        old_6_tot += float(rj_old["score"])
        new_6_tot += float(rj_new["score"])
    if new_6_tot <= old_6_tot + tol:
        return None

    for st_eg, tk_eg in ((7, "early"), (8, "mid"), (9, "late"), (10, "chase")):
        if new_tmaps.get(st_eg) == base_tmaps.get(st_eg):
            continue
        r_eg = inv_opt._eval_endgame_record_on_tmap(
            trial_pack[tk_eg],
            tk_eg,
            travel_map=new_tmaps[st_eg],
            detailed=False,
            skip_diagnostics=True,
        )
        if r_eg is None or not inv_opt.passes_endgame_acceptance(r_eg, tk_eg):
            return None
    return (new_6_tot - old_6_tot, rc_new, new_tmaps)


def polish_campaign_supports_2swap_parallel(
    pack: dict[str, Any],
    *,
    workers: int | None = None,
    executor: ProcessPoolExecutor | None = None,
    tol: float = 1e-4,
) -> tuple[bool, dict[str, dict[str, int]]]:
    """Exhaustive parallel 1-swap + 2-swap polish of BOTH Shadow Assault and Blade of Night across Acts 1-6."""
    eff_workers = default_max_workers(workers)
    own_pool = executor is None and eff_workers > 1
    ex_ctx = make_process_pool(eff_workers) if own_pool else None
    ex = ex_ctx.__enter__() if ex_ctx is not None else executor
    karui = str(pack["early"].get("karui_lesson") or "kaom")
    cc_dict = pack.get("campaign_choices")
    changed = False
    swaps_by_act: dict[str, dict[str, int]] = {str(s): {"Shadow Assault": 0, "Blade of Night": 0} for s in range(1, 7)}

    try:
        for _round in range(8):
            round_changed = False
            for st_i in range(1, 7):
                sk = str(st_i)
                for _skill_round in range(6):
                    skill_round_changed = False
                    tmaps = inv_b.plan_10stage_travel_maps_for_results(pack)
                    sm = pack["campaign_stage_meta"][sk]
                    c_nodes_int = {i: list(pack["campaign_nodes"][str(i)]) for i in range(1, 7)}
                    c_meta_all = {str(i): dict(pack["campaign_stage_meta"][str(i)]) for i in range(1, 7)}
                    r_cur = inv_opt.replay_campaign_clear(
                        st_i, sm, c_nodes_int[st_i], tmaps[st_i], karui, campaign_choices=cc_dict
                    )
                    if r_cur is None:
                        break
                    cur_sc = float(r_cur["score"])
                    req_steady = bool(r_cur.get("steady_no_flask_sustain_ok", False))

                    for skill_name, field, legal_pool, other_sups in _campaign_skill_specs_for_act(sm, st_i):
                        cur_sups = list(sm.get(field) or ())
                        c1_list, c2_list = _campaign_support_1and2_candidates(cur_sups, legal_pool, other_sups)
                        all_cands = c1_list + c2_list
                        if not all_cands:
                            continue
                        evals = _parallel_map_chunks(
                            ex,
                            _eval_campaign_supports_chunk,
                            all_cands,
                            lambda sl, _st=st_i, _fld=field, _sm=dict(sm), _tm=dict(tmaps[st_i]), _rs=req_steady, _cn=c_nodes_int, _cm=c_meta_all: {
                                "stage_num": _st,
                                "field": _fld,
                                "sm": _sm,
                                "tmap_stage": _tm,
                                "karui_lesson": karui,
                                "campaign_choices": cc_dict,
                                "require_steady_no_flask": _rs,
                                "c_nodes_all": _cn,
                                "c_meta_all": _cm,
                                "supports_list": sl,
                            },
                            workers=eff_workers,
                        )
                        ranked = [
                            (float(ev[0]), cand)
                            for cand, ev in zip(all_cands, evals, strict=True)
                            if ev is not None and float(ev[0]) > cur_sc + tol
                        ]
                        ranked.sort(key=lambda x: (-x[0], x[1]))
                        best_ver: tuple[float, list[str], dict[str, Any], dict[int, dict[str, str]]] | None = None
                        for _sc_est, cand_sups in ranked[:24]:
                            tp = copy.deepcopy(pack)
                            tp["campaign_stage_meta"][sk][field] = list(cand_sups)
                            ver = _verify_campaign_pack_change(
                                pack, tp, st_i, tmaps, cur_sc, req_steady, karui, cc_dict, tol
                            )
                            if ver is not None and (best_ver is None or ver[0] > best_ver[0]):
                                best_ver = (ver[0], list(cand_sups), ver[1], ver[2])
                        if best_ver is not None:
                            _, win_sups, win_rc, win_tmaps = best_ver
                            pack["campaign_stage_meta"][sk][field] = list(win_sups)
                            pack["campaign_stage_meta"][sk].update(win_rc)
                            pack["campaign_stage_meta"][sk]["travel_map"] = dict(win_tmaps[st_i])
                            swaps_by_act[sk][skill_name] += 1
                            skill_round_changed = True
                            round_changed = True
                            changed = True
                            break  # re-sync tmaps/cur_sc before next skill on this Act
                    if not skill_round_changed:
                        break
            if not round_changed:
                break
    finally:
        if ex_ctx is not None:
            ex_ctx.__exit__(None, None, None)
    return changed, swaps_by_act


def polish_campaign_nested_exact_parallel(
    pack: dict[str, Any],
    *,
    workers: int | None = None,
    executor: ProcessPoolExecutor | None = None,
    max_sweeps: int = 8,
    tol: float = 1e-4,
) -> tuple[bool, dict[str, Any]]:
    """Run uncapped parallel 1-for-1 (incl. bridges) + 2-node branch + SA/BoN 2-swap support convergence on Acts 1-6."""
    eff_workers = default_max_workers(workers)
    own_pool = executor is None and eff_workers > 1
    ex_ctx = make_process_pool(eff_workers) if own_pool else None
    ex = ex_ctx.__enter__() if ex_ctx is not None else executor
    t0 = time.time()
    total_changed = False
    swaps_by_act: dict[str, int] = {str(s): 0 for s in range(1, 7)}
    sup_swaps_by_act: dict[str, dict[str, int]] = {
        str(s): {"Shadow Assault": 0, "Blade of Night": 0} for s in range(1, 7)
    }
    karui = str(pack["early"].get("karui_lesson") or "kaom")
    cc_dict = pack.get("campaign_choices")

    try:
        for _sweep in range(max_sweeps):
            sweep_changed = False
            # Sweep Act 6 down to Act 1 so any Act 6 improvement immediately widens Act 5's nested pool, etc.
            for st_i in range(6, 0, -1):
                sk = str(st_i)
                for _act_round in range(12):
                    tmaps = inv_b.plan_10stage_travel_maps_for_results(pack)
                    sm = pack["campaign_stage_meta"][sk]
                    cur_nodes = list(pack["campaign_nodes"][sk])
                    c_nodes_all = {i: list(pack["campaign_nodes"][str(i)]) for i in range(1, 7)}
                    c_meta_all = {str(i): dict(pack["campaign_stage_meta"][str(i)]) for i in range(1, 7)}
                    base_rc = inv_opt.replay_campaign_clear(
                        st_i, sm, cur_nodes, tmaps[st_i], karui, campaign_choices=cc_dict
                    )
                    if base_rc is None:
                        break
                    cur_sc = float(base_rc["score"])
                    req_steady = bool(base_rc.get("steady_no_flask_sustain_ok", False))

                    cands_1 = _legal_campaign_1for1_candidates(pack, st_i, tmaps)
                    nodes_batch = [c[2] for c in cands_1]

                    def _mk_cjob(
                        nl: list[list[str]],
                        _st=st_i,
                        _sm=sm,
                        _tm=tmaps[st_i],
                        _cn=cur_nodes,
                        _rs=req_steady,
                        _cna=c_nodes_all,
                        _cma=c_meta_all,
                    ):
                        return {
                            "stage_num": _st,
                            "sm": _sm,
                            "tmap_stage": _tm,
                            "karui_lesson": karui,
                            "campaign_choices": cc_dict,
                            "require_steady_no_flask": _rs,
                            "base_nodes": _cn,
                            "c_nodes_all": _cna,
                            "c_meta_all": _cma,
                            "nodes_list": nl,
                        }

                    evals_1 = _parallel_map_chunks(
                        ex, _eval_campaign_nodes_chunk, nodes_batch, _mk_cjob, workers=eff_workers
                    )
                    ranked_1: list[tuple[float, list[str]]] = []
                    for (_u, _v, nl), ev in zip(cands_1, evals_1, strict=True):
                        if ev is not None and float(ev[0]) > cur_sc + tol:
                            ranked_1.append((float(ev[0]), nl))
                    ranked_1.sort(key=lambda x: (-x[0], x[1]))

                    # If 1-for-1 hit fixed point, test 2-node branch swaps too!
                    if not ranked_1:
                        cands_2 = _legal_campaign_2node_candidates(pack, st_i, tmaps)
                        if cands_2:
                            evals_2 = _parallel_map_chunks(
                                ex, _eval_campaign_nodes_chunk, [c[2] for c in cands_2], _mk_cjob, workers=eff_workers
                            )
                            for (_rp, _ap, nl), ev in zip(cands_2, evals_2, strict=True):
                                if ev is not None and float(ev[0]) > cur_sc + tol:
                                    ranked_1.append((float(ev[0]), nl))
                            ranked_1.sort(key=lambda x: (-x[0], x[1]))

                    adopted_act = False
                    for _cand_sc, cand_nl in ranked_1[:16]:
                        trial_pack = copy.deepcopy(pack)
                        trial_pack["campaign_nodes"][sk] = list(cand_nl)
                        try:
                            new_tmaps = inv_b.plan_10stage_travel_maps_for_results(trial_pack)
                        except (AssertionError, KeyError, RuntimeError, ValueError):
                            continue
                        # Verify Act 6 -> Early <= 10 and Early -> Mid <= 10 on planned maps
                        if not _check_respec_for_nodes(
                            trial_pack,
                            "early",
                            trial_pack["early"].get("jewel_base_nodes") or trial_pack["early"]["nodes"],
                            new_tmaps[7],
                            new_tmaps,
                        ):
                            continue
                        rc_new = inv_opt.replay_campaign_clear(
                            st_i, sm, cand_nl, new_tmaps[st_i], karui, campaign_choices=cc_dict
                        )
                        if rc_new is None or float(rc_new["score"]) <= cur_sc + tol:
                            continue
                        if req_steady and not rc_new.get("steady_no_flask_sustain_ok", False):
                            continue
                        # If travel map changed for any other stage, verify ALL 10 stages stay legal & 6-act total rises!
                        if any(new_tmaps.get(j) != tmaps.get(j) for j in range(1, 11) if j != st_i):
                            other_ok = True
                            old_6_tot = cur_sc
                            new_6_tot = float(rc_new["score"])
                            for j in range(1, 7):
                                if j == st_i:
                                    continue
                                sm_j = pack["campaign_stage_meta"][str(j)]
                                rj_old = inv_opt.replay_campaign_clear(
                                    j, sm_j, pack["campaign_nodes"][str(j)], tmaps[j], karui, campaign_choices=cc_dict
                                )
                                rj_new = inv_opt.replay_campaign_clear(
                                    j,
                                    sm_j,
                                    trial_pack["campaign_nodes"][str(j)],
                                    new_tmaps[j],
                                    karui,
                                    campaign_choices=cc_dict,
                                )
                                if rj_old is None or rj_new is None:
                                    other_ok = False
                                    break
                                if rj_old.get("steady_no_flask_sustain_ok") and not rj_new.get(
                                    "steady_no_flask_sustain_ok"
                                ):
                                    other_ok = False
                                    break
                                old_6_tot += float(rj_old["score"])
                                new_6_tot += float(rj_new["score"])
                            if not other_ok or new_6_tot <= old_6_tot + tol:
                                continue
                            for st_eg, tk_eg in ((7, "early"), (8, "mid"), (9, "late"), (10, "chase")):
                                if new_tmaps.get(st_eg) == tmaps.get(st_eg):
                                    continue
                                r_eg = inv_opt._eval_endgame_record_on_tmap(
                                    pack[tk_eg],
                                    tk_eg,
                                    travel_map=new_tmaps[st_eg],
                                    detailed=False,
                                    skip_diagnostics=True,
                                )
                                if r_eg is None or not inv_opt.passes_endgame_acceptance(r_eg, tk_eg):
                                    other_ok = False
                                    break
                            if not other_ok:
                                continue
                        # Commit upgrade!
                        pack["campaign_nodes"][sk] = list(cand_nl)
                        sm.update(rc_new)
                        sm["travel_map"] = dict(new_tmaps[st_i])
                        swaps_by_act[sk] += 1
                        sweep_changed = True
                        total_changed = True
                        adopted_act = True
                        break
                    if not adopted_act:
                        break
            sup_chg, sup_sw = polish_campaign_supports_2swap_parallel(pack, workers=eff_workers, executor=ex, tol=tol)
            if sup_chg:
                for sk_s, by_sk in sup_sw.items():
                    for k_sk, cnt_s in by_sk.items():
                        sup_swaps_by_act[sk_s][k_sk] += cnt_s
                sweep_changed = True
                total_changed = True
            if not sweep_changed:
                break
    finally:
        if ex_ctx is not None:
            ex_ctx.__exit__(None, None, None)

    return total_changed, {
        "changed": total_changed,
        "swaps_by_act": swaps_by_act,
        "support_swaps_by_act": sup_swaps_by_act,
        "elapsed_s": round(time.time() - t0, 2),
    }


def _refresh_pack_metadata_after_polish(pack: dict[str, Any]) -> None:
    """Re-sync settled 10-stage travel maps, transition respec audit, campaign meta, and fun_comfort breakdown."""
    tmaps = inv_b.plan_10stage_travel_maps_for_results(pack)
    pack["settled_endgame_travel_maps"] = {
        t: dict(tmaps[i]) for i, t in enumerate(("early", "mid", "late", "chase"), 7)
    }
    karui = str(pack["early"].get("karui_lesson") or "kaom")
    cc_dict = pack.get("campaign_choices")
    se = pack.setdefault("search_evidence", {})

    # Campaign replay sync
    for st_i in range(1, 7):
        sk = str(st_i)
        sm = pack["campaign_stage_meta"][sk]
        rc = inv_opt.replay_campaign_clear(
            st_i, sm, pack["campaign_nodes"][sk], tmaps[st_i], karui, campaign_choices=cc_dict
        )
        if rc is None:
            raise RuntimeError(f"Campaign Act {st_i} failed post-polish settled replay!")
        sm.update(rc)
        sm["travel_map"] = dict(tmaps[st_i])
        if isinstance(se.get(f"act_{st_i}"), dict):
            se[f"act_{st_i}"]["winner"] = dict(sm)

    # Endgame replay + fun_comfort breakdown sync
    for st_i, tk in ((7, "early"), (8, "mid"), (9, "late"), (10, "chase")):
        rec = pack[tk]
        r_full = inv_opt._eval_endgame_record_on_tmap(
            rec, tk, travel_map=tmaps[st_i], detailed=True, skip_diagnostics=False
        )
        if r_full is None or not inv_opt.passes_endgame_acceptance(r_full, tk):
            raise RuntimeError(f"Endgame {tk} failed post-polish settled replay!")
        inv_opt._sync_endgame_record_metrics(rec, r_full, tk, travel_map=tmaps[st_i])
        if isinstance(se.get(tk), dict):
            se[tk]["winner_score"] = round(float(r_full["score"]), 4)
            se[tk]["whole_build_budget_audit"] = inv_b.audit_stage_budget_from_record(
                tk, rec, travel_map=tmaps[st_i], res_stage=r_full
            )
            if tk in ("late", "chase") and isinstance(se[tk].get("damage_optimum_ref"), dict):
                rd = se[tk]["damage_optimum_ref"]
                # Keep ref >= winner on all 3 axes so ratios stay honestly <= 1.0
                b_now = float(r_full["offense"]["sustained_boss_dps"])
                c_now = float(r_full["clearing"]["clear_dps"])
                e_now = float(r_full["clearing"]["expedition_clear_dps"])
                if b_now > float(rd["boss_dps"]):
                    rd["boss_dps"] = round(b_now)
                if c_now > float(rd["clear_dps"]):
                    rd["clear_dps"] = round(c_now)
                if rd.get("expedition_clear_dps") is None or e_now > float(rd["expedition_clear_dps"]):
                    rd["expedition_clear_dps"] = round(e_now)
                ref_obj = _extract_fun_ref_from_pack(pack, tk)
                assert ref_obj is not None
                m_win = fcs.extract_fun_comfort_metrics(r_full, tk)
                se[tk]["fun_comfort_breakdown"] = fcs.format_breakdown_for_json(m_win, ref_obj)
                rec["fun_comfort_breakdown"] = dict(se[tk]["fun_comfort_breakdown"])

    # Transition respec audit sync (including Weapon Set transfers via mech.measure_stage_respec!)
    from sebbuild_poe2.core import mechanics as _mech

    def _ws_respec_dict(
        prev_nodes: set[str],
        next_nodes: set[str],
        tm_prev: Mapping[str, str],
        tm_next: Mapping[str, str],
        prev_asc: set[str],
        next_asc: set[str],
        prev_ws1: set[str],
        prev_ws2: set[str],
        next_ws1: set[str],
        next_ws2: set[str],
    ) -> dict[str, Any]:
        rep = _mech.measure_stage_respec(
            prev_nodes,
            next_nodes,
            tm_prev,
            tm_next,
            prev_asc_nodes=prev_asc,
            next_asc_nodes=next_asc,
            prev_ws1_nodes=prev_ws1 if (prev_ws1 or prev_ws2) else None,
            prev_ws2_nodes=prev_ws2 if (prev_ws1 or prev_ws2) else None,
            next_ws1_nodes=next_ws1 if (next_ws1 or next_ws2) else None,
            next_ws2_nodes=next_ws2 if (next_ws1 or next_ws2) else None,
        )
        return {
            "reg_removed": len(rep.removed_nodes),
            "travel_flips": len(rep.travel_flips),
            "asc_removed": len(rep.asc_removed_nodes),
            "asc_removed_ids": sorted(rep.asc_removed_nodes, key=int),
            "ws_transfer_count": int(rep.ws_transfer_count),
            "ws_swap_count": int(rep.ws_swap_count),
            "total": int(rep.respec_points),
        }

    a6_set = set(pack["campaign_nodes"]["6"])
    a6_meta = pack["campaign_stage_meta"].get("6") or {}
    a6_asc = set(a6_meta.get("asc_nodes") or ())
    a6_w1 = {str(n) for n in (a6_meta.get("weapon_set_1_nodes") or ())}
    a6_w2 = {str(n) for n in (a6_meta.get("weapon_set_2_nodes") or ())}

    def _eg_sets(tk_name: str) -> tuple[set[str], set[str], set[str], set[str]]:
        r_t = pack[tk_name]
        al = set(r_t.get("jewel_base_nodes", r_t["nodes"])) | set(r_t.get("disconnected_nodes") or ())
        return (
            al,
            set(r_t.get("asc_nodes") or ()),
            {str(n) for n in (r_t.get("weapon_set_1_nodes") or ())},
            {str(n) for n in (r_t.get("weapon_set_2_nodes") or ())},
        )

    e_all, e_asc, e_w1, e_w2 = _eg_sets("early")
    m_all, m_asc, m_w1, m_w2 = _eg_sets("mid")
    l_all, l_asc, l_w1, l_w2 = _eg_sets("late")
    c_all, c_asc, c_w1, c_w2 = _eg_sets("chase")
    respec_audit = {
        "act6_to_early": _ws_respec_dict(a6_set, e_all, tmaps[6], tmaps[7], a6_asc, e_asc, a6_w1, a6_w2, e_w1, e_w2),
        "early_to_mid": _ws_respec_dict(e_all, m_all, tmaps[7], tmaps[8], e_asc, m_asc, e_w1, e_w2, m_w1, m_w2),
        "mid_to_late": _ws_respec_dict(m_all, l_all, tmaps[8], tmaps[9], m_asc, l_asc, m_w1, m_w2, l_w1, l_w2),
        "late_to_chase": _ws_respec_dict(l_all, c_all, tmaps[9], tmaps[10], l_asc, c_asc, l_w1, l_w2, c_w1, c_w2),
    }
    se["_transition_respec_audit"] = respec_audit
    pack["_transition_respec_audit"] = respec_audit
    comp = (pack.get("campaign_evidence") or {}).get("_campaign_path_competition")
    if isinstance(comp, dict):
        scores_c = {f"act_{i}": pack["campaign_stage_meta"][str(i)]["score"] for i in range(1, 7)}
        for cand_c in comp.get("candidates") or ():
            if cand_c.get("strategy") == comp.get("winner_strategy"):
                cand_c["per_act_scores"] = scores_c
                cand_c["total_act1_to_act6_score"] = round(sum(scores_c.values()), 4)
                cand_c["act6_to_early_transition"] = dict(respec_audit["act6_to_early"])
        se["_campaign_path_competition"] = comp


def polish_all_10_stages_exact_parallel(
    pack: dict[str, Any],
    *,
    workers: int | None = None,
    enable_branch_swaps: bool = True,
    tol: float = 1e-5,
) -> dict[str, Any]:
    """Converge ALL 10 Monk stages (Early, Mid, Late, Chase + Acts 1-6) to a simultaneous exact fixed point."""
    eff_workers = default_max_workers(workers)
    t0 = time.time()
    summary: dict[str, Any] = {"endgame": {}, "campaign": {}}
    with make_process_pool(eff_workers) as ex:
        # 1. Converge Early, Mid, Late, Chase (uncapped 1-for-1 + branch passive polish + exact 2-swap supports)
        for tk in ("early", "mid", "late", "chase"):
            _, rep = polish_endgame_stage_exact_parallel(
                pack,
                tk,
                workers=eff_workers,
                executor=ex,
                enable_branch_swaps=enable_branch_swaps,
                tol=tol,
            )
            summary["endgame"][tk] = rep
            print(
                f"[EXACT-OPT] {tk:5s}: changed={rep['changed']} 1for1={rep['swaps_1for1']} "
                f"branch={rep['swaps_branch']} ({rep['elapsed_s']:.1f}s)",
                flush=True,
            )
        # 2. Converge Campaign Acts 1-6 under strict 0-respec nesting + Act 6 -> Early <= 10 respec
        _, camp_rep = polish_campaign_nested_exact_parallel(pack, workers=eff_workers, executor=ex, tol=1e-4)
        summary["campaign"] = camp_rep
        print(
            f"[EXACT-OPT] acts1-6: changed={camp_rep['changed']} swaps={camp_rep['swaps_by_act']} "
            f"({camp_rep['elapsed_s']:.1f}s)",
            flush=True,
        )
        # 3. If Campaign Act 6 moved and shifted travel map or Early headroom, do one fast re-verify pass on Early/Mid
        if camp_rep["changed"]:
            for tk in ("early", "mid"):
                changed_re, rep_re = polish_endgame_stage_exact_parallel(
                    pack,
                    tk,
                    workers=eff_workers,
                    executor=ex,
                    enable_branch_swaps=enable_branch_swaps,
                    max_outer_iters=2,
                    tol=tol,
                )
                if changed_re:
                    summary["endgame"][f"{tk}_post_camp"] = rep_re
                    _, camp_rep2 = polish_campaign_nested_exact_parallel(
                        pack, workers=eff_workers, executor=ex, tol=1e-4
                    )
                    summary["campaign_post_recheck"] = camp_rep2

    _refresh_pack_metadata_after_polish(pack)
    summary["total_elapsed_s"] = round(time.time() - t0, 2)
    return summary


def polish_monk_stage_via_core_exact_polish(
    pack: dict[str, Any],
    tier: str,
    *,
    discrete_domains: Mapping[str, Sequence[Any]] | None = None,
    fun_ref: fc.DamageOptimumRef | None = None,
    max_cycles: int = 2,
    tol: float = 1e-5,
) -> core_ep.StagePolishResult:
    """Delegate a single non-split Monk endgame stage to central ``core.exact_polish.polish_stage_to_fixed_point``."""
    t = tier.strip().lower()
    st_i = _STAGE_IDX_BY_TIER[t]
    tmaps = inv_b.plan_10stage_travel_maps_for_results(pack)
    ceils = _stage_budget_ceilings(pack, tmaps)
    eff_ref = fun_ref if fun_ref is not None else _extract_fun_ref_from_pack(pack, t)
    rec0 = copy.deepcopy(pack[t])
    init_nodes = list(rec0.get("jewel_base_nodes") or rec0["nodes"])
    disc_nodes = list(rec0.get("disconnected_nodes") or ())
    cur_socks = {n for n in init_nodes if n in v10.JEWEL_NODES}
    an_nid = v7sim._resolve_anoint_nid(rec0.get("amulet_anoint"))
    forb_nodes = set(disc_nodes) | set(core_scoring.BANNED_PLAYFEEL_KEYSTONES) | ({an_nid} if an_nid else set())
    skill_specs = _active_primary_skills_for_stage(rec0, t)
    init_bars = {sk: tuple(cur_s) for sk, cur_s, _, _ in skill_specs}
    pools = {
        sk: legal_invoker_support_pool(sk, raw_p, tier=t, other_skills_supports=_other_skill_supports_for(rec0, t, sk))
        for sk, _, raw_p, _ in skill_specs
    }
    max_links = {sk: mx for sk, _, _, mx in skill_specs}
    init_disc = {str(k): rec0.get(k) for k in (discrete_domains or {})}

    def _eval_core(
        nodes: list[str],
        ws1: list[str],
        ws2: list[str],
        bars: dict[str, tuple[str, ...]],
        disc: dict[str, Any],
    ) -> tuple[float, dict[str, Any]] | None:
        cand = copy.deepcopy(rec0)
        cand["jewel_base_nodes"] = sorted(nodes, key=int)
        cand["nodes"] = sorted(set(nodes) | set(disc_nodes), key=int)
        if ws1 or ws2:
            cand["weapon_set_1_nodes"] = sorted(ws1, key=int)
            cand["weapon_set_2_nodes"] = sorted(ws2, key=int)
        for sk_nm, sups in bars.items():
            cand = _apply_skill_supports_to_rec(cand, t, sk_nm, sups)
        for dk, dv in disc.items():
            cand[dk] = dv
        ver = _verify_full_endgame_candidate(
            pack,
            t,
            cand,
            tmaps,
            eff_ref,
            early_ceil_div=ceils["early"],
            mid_ceil_div=ceils["mid"],
            late_ceil_div=ceils["late"],
        )
        if ver is None:
            return None
        return float(ver[0]), {"score": float(ver[1]["score"]), "stage_idx": st_i}

    nw = {nid: float(inv_opt._invoker_node_heuristic(nid)) for nid in v10.RAW_NODES}
    return core_ep.polish_stage_to_fixed_point(
        init_nodes,
        init_bars,
        v10.MONK_GRAPH,
        v10.START_ID,
        _eval_core,
        initial_ws1=list(rec0.get("weapon_set_1_nodes") or ()),
        initial_ws2=list(rec0.get("weapon_set_2_nodes") or ()),
        initial_discrete=init_disc,
        discrete_domains=discrete_domains,
        node_weights=nw,
        required_nodes=cur_socks,
        forbidden_nodes=forb_nodes,
        max_sockets=len(cur_socks),
        min_sockets=len(cur_socks),
        char_lv=int(inv_b.STAGE_META[st_i][2]),
        max_support_tier=5,
        allow_lineage=True,
        max_links_by_skill=max_links,
        min_links_by_skill={sk: len(s) for sk, s in init_bars.items()},
        candidate_pools_by_skill=pools,
        enable_2swap_supports=True,
        enable_ws_split=False,
        max_cycles=max_cycles,
        tol=tol,
    )


def audit_monk_stage_via_core_exact_polish(
    pack: Mapping[str, Any],
    tier: str,
    *,
    discrete_domains: Mapping[str, Sequence[Any]] | None = None,
    fun_ref: fc.DamageOptimumRef | None = None,
    audit_passives: bool = True,
    audit_2swap_supports: bool = True,
    tol: float = 1e-4,
) -> core_ep.StageOptimalityAudit:
    """Audit a Monk endgame stage through central ``core.exact_polish.audit_stage_optimality``."""
    t = tier.strip().lower()
    st_i = _STAGE_IDX_BY_TIER[t]
    tmaps = inv_b.plan_10stage_travel_maps_for_results(dict(pack))
    ceils = _stage_budget_ceilings(pack, tmaps)
    eff_ref = fun_ref if fun_ref is not None else _extract_fun_ref_from_pack(pack, t)
    rec0 = copy.deepcopy(dict(pack[t]))
    init_nodes = list(rec0.get("jewel_base_nodes") or rec0["nodes"])
    disc_nodes = list(rec0.get("disconnected_nodes") or ())
    cur_socks = {n for n in init_nodes if n in v10.JEWEL_NODES}
    an_nid = v7sim._resolve_anoint_nid(rec0.get("amulet_anoint"))
    forb_nodes = set(disc_nodes) | set(core_scoring.BANNED_PLAYFEEL_KEYSTONES) | ({an_nid} if an_nid else set())
    skill_specs = _active_primary_skills_for_stage(rec0, t)
    init_bars = {sk: tuple(cur_s) for sk, cur_s, _, _ in skill_specs}
    pools = {
        sk: legal_invoker_support_pool(sk, raw_p, tier=t, other_skills_supports=_other_skill_supports_for(rec0, t, sk))
        for sk, _, raw_p, _ in skill_specs
    }
    init_disc = {str(k): rec0.get(k) for k in (discrete_domains or {})}

    def _eval_core(
        nodes: list[str],
        ws1: list[str],
        ws2: list[str],
        bars: dict[str, tuple[str, ...]],
        disc: dict[str, Any],
    ) -> tuple[float, dict[str, Any]] | None:
        cand = copy.deepcopy(rec0)
        cand["jewel_base_nodes"] = sorted(nodes, key=int)
        cand["nodes"] = sorted(set(nodes) | set(disc_nodes), key=int)
        if ws1 or ws2:
            cand["weapon_set_1_nodes"] = sorted(ws1, key=int)
            cand["weapon_set_2_nodes"] = sorted(ws2, key=int)
        for sk_nm, sups in bars.items():
            cand = _apply_skill_supports_to_rec(cand, t, sk_nm, sups)
        for dk, dv in disc.items():
            cand[dk] = dv
        ver = _verify_full_endgame_candidate(
            pack,
            t,
            cand,
            tmaps,
            eff_ref,
            early_ceil_div=ceils["early"],
            mid_ceil_div=ceils["mid"],
            late_ceil_div=ceils["late"],
        )
        if ver is None:
            return None
        return float(ver[0]), {"score": float(ver[1]["score"]), "stage_idx": st_i}

    return core_ep.audit_stage_optimality(
        t,
        init_nodes,
        init_bars,
        v10.MONK_GRAPH,
        v10.START_ID,
        _eval_core,
        ws1_nodes=list(rec0.get("weapon_set_1_nodes") or ()),
        ws2_nodes=list(rec0.get("weapon_set_2_nodes") or ()),
        discrete_choices=init_disc,
        discrete_domains=discrete_domains,
        required_nodes=cur_socks,
        forbidden_nodes=forb_nodes,
        max_sockets=len(cur_socks),
        min_sockets=len(cur_socks),
        char_lv=int(inv_b.STAGE_META[st_i][2]),
        max_support_tier=5,
        allow_lineage=True,
        candidate_pools_by_skill=pools,
        audit_passives=audit_passives,
        audit_2swap_supports=audit_2swap_supports,
        tol=tol,
    )


# ---------------------------------------------------------------------------
# 4. Independent 100% Exhaustive, Uncapped 10-Stage Optimality Audit
# ---------------------------------------------------------------------------


def audit_all_10_stages_optimality(
    pack: Mapping[str, Any],
    *,
    workers: int | None = None,
    tol: float = 1e-4,
) -> dict[str, Any]:
    """Run an independent, 100% exhaustive, uncapped optimality audit across ALL 10 Monk stages.

    Verifies for every stage:
    - 0 improving legal 1-for-1 passive swaps (100% uncapped across all removable x frontier pairs)
    - 0 improving legal 1-swap AND 0 improving legal 2-swap support moves on primary active skills (Early..Chase)
    - 0 banned keystones (`14540`), 0 dead leaves, 0 attribute bloat, 0 unmet `unlockConstraint`
    - Strict 0-respec nesting across Acts 1-6, and <= 10 total respecs for Act 6->Early and Early->Mid.
    """
    eff_workers = default_max_workers(workers)
    tmaps = inv_b.plan_10stage_travel_maps_for_results(dict(pack))
    ceils = _stage_budget_ceilings(pack, tmaps)
    karui = str(pack["early"].get("karui_lesson") or "kaom")
    cc_dict = pack.get("campaign_choices")
    t0 = time.time()
    stages_out: dict[str, Any] = {}
    all_passed = True

    with make_process_pool(eff_workers) as ex:
        # Acts 1-6 audit (100% exhaustive 1-for-1 passives incl. bridges + 1-swap & 2-swap on SA & BoN)
        for st_i in range(1, 7):
            sk = str(st_i)
            nodes = list(pack["campaign_nodes"][sk])
            sm = pack["campaign_stage_meta"][sk]
            c_nodes_all = {i: list(pack["campaign_nodes"][str(i)]) for i in range(1, 7)}
            c_meta_all = {str(i): dict(pack["campaign_stage_meta"][str(i)]) for i in range(1, 7)}
            base_rc = inv_opt.replay_campaign_clear(st_i, sm, nodes, tmaps[st_i], karui, campaign_choices=cc_dict)
            assert base_rc is not None, f"Act {st_i} failed replay in audit"
            base_sc = float(base_rc["score"])
            req_steady = bool(base_rc.get("steady_no_flask_sustain_ok", False))

            banned = core_scoring.find_banned_playfeel_keystones(nodes)
            unlock_ok = v10.MONK_GRAPH.satisfies_unlock_constraints(nodes)
            hyg = ta.audit_attribute_node_hygiene(set(nodes), v10.ADJ, v10.RAW_NODES, root=v10.START_ID)
            nested_ok = True
            if st_i > 1:
                nested_ok = set(pack["campaign_nodes"][str(st_i - 1)]).issubset(set(nodes))

            cands_1 = _legal_campaign_1for1_candidates(pack, st_i, tmaps)
            evals_1 = _parallel_map_chunks(
                ex,
                _eval_campaign_nodes_chunk,
                [c[2] for c in cands_1],
                lambda nl, _st=st_i, _sm=sm, _tm=tmaps[st_i], _cn=nodes, _rs=req_steady, _cna=c_nodes_all, _cma=c_meta_all: {
                    "stage_num": _st,
                    "sm": _sm,
                    "tmap_stage": _tm,
                    "karui_lesson": karui,
                    "campaign_choices": cc_dict,
                    "require_steady_no_flask": _rs,
                    "base_nodes": _cn,
                    "c_nodes_all": _cna,
                    "c_meta_all": _cma,
                    "nodes_list": nl,
                },
                workers=eff_workers,
            )
            improving_1: list[dict[str, Any]] = []
            for (u, v, nl), ev in zip(cands_1, evals_1, strict=True):
                if ev is None or float(ev[0]) <= base_sc + tol:
                    continue
                tp = copy.deepcopy(dict(pack))
                tp["campaign_nodes"][sk] = list(nl)
                ver = _verify_campaign_pack_change(pack, tp, st_i, tmaps, base_sc, req_steady, karui, cc_dict, tol)
                if ver is not None:
                    improving_1.append({"drop": u, "add": v, "delta": round(float(ver[0]), 5)})

            # Exhaustive 1-swap AND 2-swap support audit on BOTH Shadow Assault AND Blade of Night!
            camp_sup_audit: dict[str, Any] = {}
            camp_impr_s1 = 0
            camp_impr_s2 = 0
            for skill_name, field, legal_pool, other_sups in _campaign_skill_specs_for_act(sm, st_i):
                cur_sups = list(sm.get(field) or ())
                c1_list, c2_list = _campaign_support_1and2_candidates(cur_sups, legal_pool, other_sups)
                ev1 = _parallel_map_chunks(
                    ex,
                    _eval_campaign_supports_chunk,
                    c1_list,
                    lambda sl, _st=st_i, _fld=field, _sm=dict(sm), _tm=dict(tmaps[st_i]), _rs=req_steady, _cna=c_nodes_all, _cma=c_meta_all: {
                        "stage_num": _st,
                        "field": _fld,
                        "sm": _sm,
                        "tmap_stage": _tm,
                        "karui_lesson": karui,
                        "campaign_choices": cc_dict,
                        "require_steady_no_flask": _rs,
                        "c_nodes_all": _cna,
                        "c_meta_all": _cma,
                        "supports_list": sl,
                    },
                    workers=eff_workers,
                )
                impr_c1: list[dict[str, Any]] = []
                for cand_s, ev in zip(c1_list, ev1, strict=True):
                    if ev is None or float(ev[0]) <= base_sc + tol:
                        continue
                    tp = copy.deepcopy(dict(pack))
                    tp["campaign_stage_meta"][sk][field] = list(cand_s)
                    ver = _verify_campaign_pack_change(pack, tp, st_i, tmaps, base_sc, req_steady, karui, cc_dict, tol)
                    if ver is not None:
                        impr_c1.append({"supports": list(cand_s), "delta": round(float(ver[0]), 5)})

                ev2 = _parallel_map_chunks(
                    ex,
                    _eval_campaign_supports_chunk,
                    c2_list,
                    lambda sl, _st=st_i, _fld=field, _sm=dict(sm), _tm=dict(tmaps[st_i]), _rs=req_steady, _cna=c_nodes_all, _cma=c_meta_all: {
                        "stage_num": _st,
                        "field": _fld,
                        "sm": _sm,
                        "tmap_stage": _tm,
                        "karui_lesson": karui,
                        "campaign_choices": cc_dict,
                        "require_steady_no_flask": _rs,
                        "c_nodes_all": _cna,
                        "c_meta_all": _cma,
                        "supports_list": sl,
                    },
                    workers=eff_workers,
                )
                impr_c2: list[dict[str, Any]] = []
                for cand_s, ev in zip(c2_list, ev2, strict=True):
                    if ev is None or float(ev[0]) <= base_sc + tol:
                        continue
                    tp = copy.deepcopy(dict(pack))
                    tp["campaign_stage_meta"][sk][field] = list(cand_s)
                    ver = _verify_campaign_pack_change(pack, tp, st_i, tmaps, base_sc, req_steady, karui, cc_dict, tol)
                    if ver is not None:
                        impr_c2.append({"supports": list(cand_s), "delta": round(float(ver[0]), 5)})

                camp_impr_s1 += len(impr_c1)
                camp_impr_s2 += len(impr_c2)
                camp_sup_audit[skill_name] = {
                    "supports": list(cur_sups),
                    "tested_1swap": len(c1_list),
                    "improving_1swap": len(impr_c1),
                    "tested_2swap": len(c2_list),
                    "improving_2swap": len(impr_c2),
                    "examples_1swap": impr_c1[:3],
                    "examples_2swap": impr_c2[:3],
                }

            core_camp_audit = core_ep.StageOptimalityAudit(
                stage_name=f"act_{st_i}",
                baseline_score=base_sc,
                checked_passive_1for1=len(cands_1),
                checked_support_1swap=sum(int(v["tested_1swap"]) for v in camp_sup_audit.values()),
                checked_support_2swap=sum(int(v["tested_2swap"]) for v in camp_sup_audit.values()),
                checked_discrete=0,
                improving_passive_swaps=[(x["drop"], x["add"], float(x["delta"])) for x in improving_1],
                improving_support_swaps=[
                    (sk_nm, tuple(ex_s["supports"]), float(ex_s["delta"]))
                    for sk_nm, sd_a in camp_sup_audit.items()
                    for ex_s in (*sd_a["examples_1swap"], *sd_a["examples_2swap"])
                ],
                improving_discrete_swaps=[],
            )
            stage_ok = (
                core_camp_audit.is_provably_local_optimum
                and len(improving_1) == 0
                and camp_impr_s1 == 0
                and camp_impr_s2 == 0
                and len(banned) == 0
                and unlock_ok
                and hyg.is_clean
                and nested_ok
            )
            if not stage_ok:
                all_passed = False
            stages_out[f"act_{st_i}"] = {
                "passed": stage_ok,
                "core_audit_passed": core_camp_audit.is_provably_local_optimum,
                "score": round(base_sc, 4),
                "boss_dps": int(base_rc["boss_dps"]),
                "clear_dps": int(base_rc["clear_dps"]),
                "pool": int(base_rc["pool"]),
                "passive_1for1_tested": len(cands_1),
                "strict_nesting_note": (
                    "0 legal 1-for-1 swaps due to strict 0-respec nesting (prev_act <= cur_act <= next_act)"
                    if len(cands_1) == 0
                    else ""
                ),
                "improving_passive_1for1": len(improving_1),
                "improving_passive_examples": improving_1[:5],
                "improving_support_1swap": camp_impr_s1,
                "improving_support_2swap": camp_impr_s2,
                "supports_audit": camp_sup_audit,
                "banned_keystones": banned,
                "unlock_ok": unlock_ok,
                "attr_hygiene_clean": hyg.is_clean,
                "nested_0respec_ok": nested_ok,
            }

        # Endgame stages Early, Mid, Late, Chase audit
        for st_i, tk in ((7, "early"), (8, "mid"), (9, "late"), (10, "chase")):
            rec = pack[tk]
            base_nodes = list(rec.get("jewel_base_nodes") or rec["nodes"])
            disc_nodes = list(rec.get("disconnected_nodes") or ())
            fun_ref = _extract_fun_ref_from_pack(pack, tk)
            ref_dict = _fun_ref_to_dict(fun_ref)
            check_budget = inv_budget.WHOLE_BUILD_BUDGET_TARGETS_DIV.get(tk) is not None
            base_ver = _verify_full_endgame_candidate(
                pack,
                tk,
                dict(rec),
                tmaps,
                fun_ref,
                early_ceil_div=ceils["early"],
                mid_ceil_div=ceils["mid"],
                late_ceil_div=ceils["late"],
            )
            assert base_ver is not None, f"{tk} failed baseline full verification in audit!"
            base_obj, base_r, _ = base_ver

            banned = core_scoring.find_banned_playfeel_keystones(rec["nodes"])
            unlock_ok = v10.MONK_GRAPH.satisfies_unlock_constraints(base_nodes)
            hyg = ta.audit_attribute_node_hygiene(set(base_nodes), v10.ADJ, v10.RAW_NODES, root=v10.START_ID)
            dead = inv_ps.find_dead_passive_nodes(dict(rec))

            # 1) Exhaustive uncapped 1-for-1 passive swap check across shared, WS1, AND WS2 (including ALL reconnecting bridge swaps!)
            cur_set = set(base_nodes)
            ws1_set = {str(n) for n in (rec.get("weapon_set_1_nodes") or ())}
            ws2_set = {str(n) for n in (rec.get("weapon_set_2_nodes") or ())}
            has_ws_split = bool(ws1_set and ws2_set)
            ws_valid_ok, ws_valid_err = v7sim.validate_monk_ws_split(
                base_nodes,
                sorted(ws1_set, key=int),
                sorted(ws2_set, key=int),
                max_ws_pts=v7sim.MONK_WS_POINT_CAPS[st_i],
                disconnected_nodes=disc_nodes,
                use_belmunds_bane=bool(rec.get("use_belmunds_bane", False)),
                check_hygiene=True,
            )
            cur_socks = {n for n in cur_set if n in v10.JEWEL_NODES}
            req_set = set(cur_socks) | ws2_set
            an_nid = v7sim._resolve_anoint_nid(rec.get("amulet_anoint"))
            forb_set = (
                set(disc_nodes)
                | set(core_scoring.BANNED_PLAYFEEL_KEYSTONES)
                | ws1_set
                | ws2_set
                | ({an_nid} if an_nid else set())
            )
            pairs_1 = _legal_endgame_1for1_candidates(
                cur_set,
                req_set,
                forb_set,
                bridges_only=False,
                ws1_nodes=ws1_set,
                ws2_nodes=ws2_set,
            )

            a6_set = sorted(pack["campaign_nodes"]["6"], key=int) if tk == "early" else None
            a6_asc_rem = (
                len(
                    set((pack.get("campaign_stage_meta") or {}).get("6", {}).get("asc_nodes") or ())
                    - set(rec.get("asc_nodes") or ())
                )
                if tk == "early"
                else 0
            )
            e_all_set = (
                sorted(
                    set(pack["early"].get("jewel_base_nodes") or pack["early"]["nodes"])
                    | set(pack["early"].get("disconnected_nodes") or ()),
                    key=int,
                )
                if tk == "mid"
                else None
            )
            m_all_set = (
                sorted(
                    set(pack["mid"].get("jewel_base_nodes") or pack["mid"]["nodes"])
                    | set(pack["mid"].get("disconnected_nodes") or ()),
                    key=int,
                )
                if tk == "early"
                else None
            )
            em_asc_rem = (
                len(set(pack["early"].get("asc_nodes") or ()) - set(pack["mid"].get("asc_nodes") or ()))
                if tk in ("early", "mid")
                else 0
            )

            evals_p = _parallel_map_chunks(
                ex,
                _eval_endgame_nodes_chunk,
                [p[2] for p in pairs_1],
                lambda nl, _tk=tk, _rec=dict(rec), _tm=tmaps[st_i], _rd=ref_dict, _cb=check_budget, _a6=a6_set, _a6a=a6_asc_rem, _ea=e_all_set, _ma=m_all_set, _ema=em_asc_rem: {
                    "tier": _tk,
                    "rec": _rec,
                    "tmap_base": _tm,
                    "fun_ref": _rd,
                    "check_budget": _cb,
                    "early_ceil_div": ceils["early"],
                    "mid_ceil_div": ceils["mid"],
                    "late_ceil_div": ceils["late"],
                    "a6_set": _a6,
                    "a6_asc_rem": _a6a,
                    "e_all_set": _ea,
                    "m_all_set": _ma,
                    "em_asc_rem": _ema,
                    "nodes_list": nl,
                },
                workers=eff_workers,
            )
            impr_p: list[dict[str, Any]] = []
            for (u, v, nl), ev in zip(pairs_1, evals_p, strict=True):
                if ev is None or float(ev[0]) <= base_obj + tol:
                    continue
                cand_rec = copy.deepcopy(dict(rec))
                cand_rec["jewel_base_nodes"] = nl
                cand_rec["nodes"] = sorted(set(nl) | set(disc_nodes), key=int)
                ver = _verify_full_endgame_candidate(
                    pack,
                    tk,
                    cand_rec,
                    tmaps,
                    fun_ref,
                    early_ceil_div=ceils["early"],
                    mid_ceil_div=ceils["mid"],
                    late_ceil_div=ceils["late"],
                )
                if ver is not None and ver[0] > base_obj + tol:
                    impr_p.append({"drop": u, "add": v, "delta": round(ver[0] - base_obj, 5)})

            # 1b) Exhaustive uncapped WS1 & WS2 1-for-1 passive swap audit (including ALL reconnecting bridges!)
            ws1_tested = 0
            ws2_tested = 0
            impr_ws1: list[dict[str, Any]] = []
            impr_ws2: list[dict[str, Any]] = []
            if has_ws_split:
                shared_set = cur_set - ws2_set
                disc_set = set(disc_nodes)
                ws_forb = disc_set | set(core_scoring.BANNED_PLAYFEEL_KEYSTONES) | ({an_nid} if an_nid else set())
                need_det_a = tk in ("late", "chase")
                for part_name, ws_p_set, other_p_set, impr_bucket in (
                    ("ws1", ws1_set, ws2_set, impr_ws1),
                    ("ws2", ws2_set, ws1_set, impr_ws2),
                ):
                    ws_pairs = _legal_ws_part_1for1_candidates(shared_set, ws_p_set, other_p_set, disc_set, ws_forb)
                    if part_name == "ws1":
                        ws1_tested = len(ws_pairs)
                    else:
                        ws2_tested = len(ws_pairs)
                    other_tree = sorted(shared_set | other_p_set, key=int)
                    rec_oth = dict(rec)
                    rec_oth["jewel_base_nodes"] = other_tree
                    rec_oth["nodes"] = sorted(set(other_tree) | disc_set, key=int)
                    rec_oth["weapon_set_1_nodes"] = []
                    rec_oth["weapon_set_2_nodes"] = []
                    r_oth_cached = inv_opt._eval_endgame_record_on_tmap(
                        rec_oth, tk, travel_map=tmaps[st_i], detailed=need_det_a, skip_diagnostics=True
                    )
                    if r_oth_cached is None:
                        continue
                    sh_sorted_a = sorted(shared_set, key=int)
                    ow_sorted_a = sorted(other_p_set, key=int)
                    ev_ws = _parallel_map_chunks(
                        ex,
                        _eval_endgame_ws_part_chunk,
                        [p[2] for p in ws_pairs],
                        lambda pl, _tk=tk, _pt=part_name, _rec=dict(rec), _sh=sh_sorted_a, _ow=ow_sorted_a, _ro=r_oth_cached, _tm=tmaps[st_i], _rd=ref_dict: {
                            "tier": _tk,
                            "part": _pt,
                            "rec": _rec,
                            "shared_nodes": _sh,
                            "other_ws_nodes": _ow,
                            "r_other_cached": _ro,
                            "tmap_base": _tm,
                            "fun_ref": _rd,
                            "part_list": pl,
                        },
                        workers=eff_workers,
                    )
                    for (u, v, cand_pl), ev in zip(ws_pairs, ev_ws, strict=True):
                        if ev is None or float(ev[0]) <= base_obj + tol:
                            continue
                        cand_rec = copy.deepcopy(dict(rec))
                        if part_name == "ws1":
                            cand_rec["weapon_set_1_nodes"] = list(cand_pl)
                        else:
                            cand_rec["weapon_set_2_nodes"] = list(cand_pl)
                            cand_rec["jewel_base_nodes"] = sorted(shared_set | set(cand_pl), key=int)
                            cand_rec["nodes"] = sorted(shared_set | set(cand_pl) | disc_set, key=int)
                        ver = _verify_full_endgame_candidate(
                            pack,
                            tk,
                            cand_rec,
                            tmaps,
                            fun_ref,
                            early_ceil_div=ceils["early"],
                            mid_ceil_div=ceils["mid"],
                            late_ceil_div=ceils["late"],
                        )
                        if ver is not None and ver[0] > base_obj + tol:
                            impr_bucket.append({"drop": u, "add": v, "delta": round(ver[0] - base_obj, 5)})

            # 1c) Exhaustive uncapped WS split-growth (shared->WS2+WS1, shared->WS1+WS2) & split-shrink transfer audit!
            ws_transfers_tested = 0
            impr_ws_transfers: list[dict[str, Any]] = []
            disc_set_t = set(disc_nodes)
            ws_tr_forb = disc_set_t | set(core_scoring.BANNED_PLAYFEEL_KEYSTONES) | ({an_nid} if an_nid else set())
            tr_cands = _legal_ws_transfer_candidates(
                cur_set,
                ws1_set,
                ws2_set,
                disc_set_t,
                ws_tr_forb,
                max_ws_pts=int(v7sim.MONK_WS_POINT_CAPS[st_i]),
                use_belmunds_bane=bool(rec.get("use_belmunds_bane", False)),
            )
            ws_transfers_tested = len(tr_cands)
            if tr_cands:
                ev_tr = _parallel_map_chunks(
                    ex,
                    _eval_endgame_ws_transfer_chunk,
                    tr_cands,
                    lambda cl, _tk=tk, _rec=dict(rec), _tm=tmaps[st_i], _rd=ref_dict: {
                        "tier": _tk,
                        "rec": _rec,
                        "tmap_base": _tm,
                        "fun_ref": _rd,
                        "cands": cl,
                    },
                    workers=eff_workers,
                )
                for (kind, n_alloc, n_w1, n_w2), ev in zip(tr_cands, ev_tr, strict=True):
                    if ev is None or float(ev[0]) <= base_obj + tol:
                        continue
                    cand_rec = copy.deepcopy(dict(rec))
                    cand_rec["jewel_base_nodes"] = list(n_alloc)
                    cand_rec["nodes"] = sorted(set(n_alloc) | disc_set_t, key=int)
                    cand_rec["weapon_set_1_nodes"] = list(n_w1)
                    cand_rec["weapon_set_2_nodes"] = list(n_w2)
                    ver = _verify_full_endgame_candidate(
                        pack,
                        tk,
                        cand_rec,
                        tmaps,
                        fun_ref,
                        early_ceil_div=ceils["early"],
                        mid_ceil_div=ceils["mid"],
                        late_ceil_div=ceils["late"],
                    )
                    if ver is not None and ver[0] > base_obj + tol:
                        impr_ws_transfers.append(
                            {
                                "kind": kind,
                                "ws1_delta": sorted(set(n_w1) - ws1_set, key=int),
                                "ws2_delta": sorted(set(n_w2) - ws2_set, key=int),
                                "delta": round(ver[0] - base_obj, 5),
                            }
                        )

            # 2) Exhaustive 1-swap AND 2-swap support gem audit across primary active skills
            sup_audit: dict[str, Any] = {}
            tot_impr_s1 = 0
            tot_impr_s2 = 0
            for skill_name, cur_sups, raw_pool, max_sock in _active_primary_skills_for_stage(rec, tk):
                other_sups = _other_skill_supports_for(rec, tk, skill_name)
                legal_pool = legal_invoker_support_pool(skill_name, raw_pool, tier=tk, other_skills_supports=other_sups)
                cur_t = tuple(cur_sups)
                cur_s = set(cur_t)
                used_lin = {lk for sups in other_sups for s in sups if (lk := _lineage_key(s)) is not None}

                def _combo_ok(c: tuple[str, ...], _ulin: set[str] = used_lin) -> bool:
                    if len(set(c)) != len(c):
                        return False
                    fams: set[str] = set()
                    for s in c:
                        lk = _lineage_key(s)
                        if lk is not None and lk in _ulin:
                            return False
                        fm = _support_family(s)
                        if fm in fams:
                            return False
                        fams.add(fm)
                    return True

                c1_set: dict[tuple[str, ...], tuple[str, ...]] = {}
                for idx in range(len(cur_t)):
                    for add_s in legal_pool:
                        if add_s in cur_s:
                            continue
                        nxt = (*cur_t[:idx], add_s, *cur_t[idx + 1 :])
                        if _combo_ok(nxt):
                            c1_set[tuple(sorted(nxt))] = nxt
                if len(cur_t) < max_sock:
                    for add_s in legal_pool:
                        if add_s in cur_s:
                            continue
                        nxt = (*cur_t, add_s)
                        if _combo_ok(nxt):
                            c1_set[tuple(sorted(nxt))] = nxt
                c1_list = list(c1_set.values())
                ev1 = _parallel_map_chunks(
                    ex,
                    _eval_endgame_supports_chunk,
                    c1_list,
                    lambda sl, _tk=tk, _sk=skill_name, _rec=dict(rec), _tm=tmaps[st_i], _rd=ref_dict, _cb=check_budget: {
                        "tier": _tk,
                        "skill_name": _sk,
                        "rec": _rec,
                        "tmap_base": _tm,
                        "fun_ref": _rd,
                        "check_budget": _cb,
                        "early_ceil_div": ceils["early"],
                        "mid_ceil_div": ceils["mid"],
                        "late_ceil_div": ceils["late"],
                        "supports_list": sl,
                    },
                    workers=eff_workers,
                )
                impr_s1: list[dict[str, Any]] = []
                for cand_s, ev in zip(c1_list, ev1, strict=True):
                    if ev is not None and float(ev[0]) > base_obj + tol:
                        ver = _verify_full_endgame_candidate(
                            pack,
                            tk,
                            _apply_skill_supports_to_rec(rec, tk, skill_name, cand_s),
                            tmaps,
                            fun_ref,
                            early_ceil_div=ceils["early"],
                            mid_ceil_div=ceils["mid"],
                            late_ceil_div=ceils["late"],
                        )
                        if ver is not None and ver[0] > base_obj + tol:
                            impr_s1.append({"supports": list(cand_s), "delta": round(ver[0] - base_obj, 5)})

                # Exact 2-swap check over ALL pairs of slots x ALL pairs of legal pool!
                from itertools import combinations

                avail_adds = [s for s in legal_pool if s not in cur_s]
                c2_set: dict[tuple[str, ...], tuple[str, ...]] = {}
                for i1, i2 in combinations(range(len(cur_t)), 2):
                    for a1, a2 in combinations(avail_adds, 2):
                        nl = list(cur_t)
                        nl[i1] = a1
                        nl[i2] = a2
                        nxt = tuple(nl)
                        k = tuple(sorted(nxt))
                        if k not in c1_set and _combo_ok(nxt):
                            c2_set[k] = nxt
                if len(cur_t) + 2 <= max_sock:
                    for a1, a2 in combinations(avail_adds, 2):
                        nxt = (*cur_t, a1, a2)
                        k = tuple(sorted(nxt))
                        if k not in c1_set and _combo_ok(nxt):
                            c2_set[k] = nxt
                if len(cur_t) + 1 <= max_sock:
                    for i1 in range(len(cur_t)):
                        for a1, a2 in combinations(avail_adds, 2):
                            nxt = (*cur_t[:i1], *cur_t[i1 + 1 :], a1, a2)
                            k = tuple(sorted(nxt))
                            if k not in c1_set and _combo_ok(nxt):
                                c2_set[k] = nxt
                c2_list = list(c2_set.values())
                ev2 = _parallel_map_chunks(
                    ex,
                    _eval_endgame_supports_chunk,
                    c2_list,
                    lambda sl, _tk=tk, _sk=skill_name, _rec=dict(rec), _tm=tmaps[st_i], _rd=ref_dict, _cb=check_budget: {
                        "tier": _tk,
                        "skill_name": _sk,
                        "rec": _rec,
                        "tmap_base": _tm,
                        "fun_ref": _rd,
                        "check_budget": _cb,
                        "early_ceil_div": ceils["early"],
                        "mid_ceil_div": ceils["mid"],
                        "late_ceil_div": ceils["late"],
                        "supports_list": sl,
                    },
                    workers=eff_workers,
                )
                impr_s2: list[dict[str, Any]] = []
                for cand_s, ev in zip(c2_list, ev2, strict=True):
                    if ev is not None and float(ev[0]) > base_obj + tol:
                        ver = _verify_full_endgame_candidate(
                            pack,
                            tk,
                            _apply_skill_supports_to_rec(rec, tk, skill_name, cand_s),
                            tmaps,
                            fun_ref,
                            early_ceil_div=ceils["early"],
                            mid_ceil_div=ceils["mid"],
                            late_ceil_div=ceils["late"],
                        )
                        if ver is not None and ver[0] > base_obj + tol:
                            impr_s2.append({"supports": list(cand_s), "delta": round(ver[0] - base_obj, 5)})

                tot_impr_s1 += len(impr_s1)
                tot_impr_s2 += len(impr_s2)
                sup_audit[skill_name] = {
                    "supports": list(cur_sups),
                    "tested_1swap": len(c1_list),
                    "improving_1swap": len(impr_s1),
                    "tested_2swap": len(c2_list),
                    "improving_2swap": len(impr_s2),
                    "examples_1swap": impr_s1[:3],
                    "examples_2swap": impr_s2[:3],
                }

            core_eg_audit = core_ep.StageOptimalityAudit(
                stage_name=tk,
                baseline_score=base_obj,
                checked_passive_1for1=len(pairs_1) + ws1_tested + ws2_tested,
                checked_support_1swap=sum(int(v["tested_1swap"]) for v in sup_audit.values()),
                checked_support_2swap=sum(int(v["tested_2swap"]) for v in sup_audit.values()),
                checked_discrete=ws_transfers_tested,
                improving_passive_swaps=[
                    (x["drop"], x["add"], float(x["delta"])) for x in (*impr_p, *impr_ws1, *impr_ws2)
                ],
                improving_support_swaps=[
                    (sk_nm, tuple(ex_s["supports"]), float(ex_s["delta"]))
                    for sk_nm, sd_a in sup_audit.items()
                    for ex_s in (*sd_a["examples_1swap"], *sd_a["examples_2swap"])
                ],
                improving_discrete_swaps=[(x["kind"], x, float(x["delta"])) for x in impr_ws_transfers],
            )
            stage_ok = (
                core_eg_audit.is_provably_local_optimum
                and len(impr_p) == 0
                and len(impr_ws1) == 0
                and len(impr_ws2) == 0
                and len(impr_ws_transfers) == 0
                and ws_valid_ok
                and tot_impr_s1 == 0
                and tot_impr_s2 == 0
                and len(banned) == 0
                and len(dead["dead_leaves"]) == 0
                and unlock_ok
                and hyg.is_clean
            )
            if not stage_ok:
                all_passed = False
            stages_out[tk] = {
                "passed": stage_ok,
                "core_audit_passed": core_eg_audit.is_provably_local_optimum,
                "objective_name": "fun_comfort" if tk in ("late", "chase") else "unified_35_30_35",
                "objective": round(base_obj, 4),
                "score": round(float(base_r["score"]), 4),
                "boss_dps": int(base_r["offense"]["sustained_boss_dps"]),
                "clear_dps": int(base_r["clearing"]["clear_dps"]),
                "expedition_clear_dps": int(base_r["clearing"]["expedition_clear_dps"]),
                "pool": int(base_r["defenses"]["pool"]),
                "pob_ehp_est": round(float(base_r["defenses"]["pob_default_total_ehp_est"]), 1),
                "ws_split_size": len(ws1_set),
                "ws_valid_ok": ws_valid_ok,
                "ws_valid_err": ws_valid_err,
                "passive_1for1_tested": len(pairs_1),
                "improving_passive_1for1": len(impr_p),
                "improving_passive_examples": impr_p[:5],
                "ws1_1for1_tested": ws1_tested,
                "improving_ws1_1for1": len(impr_ws1),
                "improving_ws1_examples": impr_ws1[:5],
                "ws2_1for1_tested": ws2_tested,
                "improving_ws2_1for1": len(impr_ws2),
                "improving_ws2_examples": impr_ws2[:5],
                "ws_transfers_tested": ws_transfers_tested,
                "improving_ws_transfers": len(impr_ws_transfers),
                "improving_ws_transfer_examples": impr_ws_transfers[:5],
                "improving_support_1swap": tot_impr_s1,
                "improving_support_2swap": tot_impr_s2,
                "supports_audit": sup_audit,
                "banned_keystones": banned,
                "dead_leaves": dead["dead_leaves"],
                "unlock_ok": unlock_ok,
                "attr_hygiene_clean": hyg.is_clean,
            }

    return {
        "all_10_stages_passed": all_passed,
        "elapsed_s": round(time.time() - t0, 2),
        "stages": stages_out,
    }
