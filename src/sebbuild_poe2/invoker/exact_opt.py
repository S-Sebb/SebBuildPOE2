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
import time
from collections.abc import Iterable, Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor
from typing import Any

from sebbuild_poe2.core import exact_tree_solver as ets
from sebbuild_poe2.core import fun_comfort as fc
from sebbuild_poe2.core import gem_meta as gm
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
    "legal_invoker_support_pool",
    "optimize_monk_supports_2swap",
    "polish_all_10_stages_exact_parallel",
    "polish_campaign_nested_exact_parallel",
    "polish_endgame_stage_exact_parallel",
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
) -> bool:
    """Verify Act 6 -> Early <= 10 and Early -> Mid <= 10 respec caps (incl. travel flips & asc removals)."""
    if tier not in ("early", "mid"):
        return True
    e_rec = pack["early"]
    m_rec = pack["mid"]
    e_base = list(cand_nodes) if tier == "early" else list(e_rec.get("jewel_base_nodes") or e_rec["nodes"])
    m_base = list(cand_nodes) if tier == "mid" else list(m_rec.get("jewel_base_nodes") or m_rec["nodes"])
    tm7 = dict(cand_tmap) if tier == "early" else dict(tmaps[7])
    tm8 = dict(cand_tmap) if tier == "mid" else dict(tmaps[8])
    em = inv_opt._calc_early_to_mid_respec(
        e_base,
        e_rec.get("disconnected_nodes") or (),
        e_rec.get("asc_nodes") or (),
        m_base,
        m_rec.get("disconnected_nodes") or (),
        m_rec.get("asc_nodes") or (),
        tmap_7=tm7,
        tmap_8=tm8,
    )
    if int(em["total"]) > 10:
        return False
    if tier == "early":
        a6_set = set(pack["campaign_nodes"]["6"])
        e_base_s = set(e_base)
        e_all = e_base_s | set(e_rec.get("disconnected_nodes") or ())
        a6_asc = set((pack.get("campaign_stage_meta") or {}).get("6", {}).get("asc_nodes") or ())
        e_asc = set(e_rec.get("asc_nodes") or ())
        flips_67 = sum(1 for n in (a6_set & e_base_s) & v10.ATTR_NODES if tmaps[6].get(n) != tm7.get(n))
        tot_67 = len(a6_set - e_all) + flips_67 + len(a6_asc - e_asc)
        if tot_67 > 10:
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
                tm_use = inv_b._plan_campaign_travel(tr_nodes, tr_reqs, tr_gattrs)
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
                tm_replan = inv_b._plan_campaign_travel(tr_nodes, tr_reqs, tr_gattrs)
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
                tm_try = inv_b._plan_campaign_travel(c_nodes_all, tr_reqs, tr_gattrs)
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
            # Protect equipped jewel sockets (bound to `jewel_loadout`) and keystones that define the architecture (e.g. CI)
            cur_socks = {n for n in init_nodes if n in v10.JEWEL_NODES}
            req_nodes = set(cur_socks)
            if "56349" in init_nodes:
                req_nodes.add("56349")
            an_nid = v7sim._resolve_anoint_nid(rec_cur.get("amulet_anoint"))
            forb_nodes = set(disc_nodes) | set(core_scoring.BANNED_PLAYFEEL_KEYSTONES)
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
                br_req = set(br_socks)
                if "56349" in br_cur_set:
                    br_req.add("56349")
                br_an = v7sim._resolve_anoint_nid(rec_br.get("amulet_anoint"))
                br_forb = (
                    set(br_disc_nodes) | set(core_scoring.BANNED_PLAYFEEL_KEYSTONES) | ({br_an} if br_an else set())
                )
                br_pairs = _legal_endgame_1for1_candidates(br_cur_set, br_req, br_forb, bridges_only=True)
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
) -> list[tuple[str, str, list[str]]]:
    """Generate 100% of legal 1-for-1 endgame passive swaps, including reconnecting bridge swaps."""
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
                and not (v10.RAW_NODES.get(v) or {}).get("ascendancyName")
            },
            key=int,
        )
        for u in removable:
            rem_u = cur_set - {u}
            f_u = rem_u | {v10.START_ID}
            for v in frontier:
                if not any(nb in f_u for nb in v10.ADJ.get(v, ())):
                    continue
                cand = rem_u | {v}
                if not v10.MONK_GRAPH.satisfies_unlock_constraints(cand):
                    continue
                if not ta.audit_attribute_node_hygiene(cand, v10.ADJ, v10.RAW_NODES, root=v10.START_ID).is_clean:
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
        seen_uv.add((u, v))
        pairs.append((u, v, sorted(cand, key=int)))
    return pairs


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
    req_set = (
        set(prev_set)
        | (cur_set & v10.JEWEL_NODES)
        | {n for n in cur_set if (v10.RAW_NODES.get(n) or {}).get("isKeystone")}
    )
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
    req_set = (
        set(prev_set)
        | (cur_set & v10.JEWEL_NODES)
        | {n for n in cur_set if (v10.RAW_NODES.get(n) or {}).get("isKeystone")}
    )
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

    # Transition respec audit sync
    a6_set = set(pack["campaign_nodes"]["6"])
    e_base = set(pack["early"].get("jewel_base_nodes", pack["early"]["nodes"]))
    e_all = e_base | set(pack["early"].get("disconnected_nodes") or ())
    a6_asc = set((pack["campaign_stage_meta"].get("6") or {}).get("asc_nodes") or ())
    e_asc = set(pack["early"].get("asc_nodes") or ())
    flips_67 = sum(1 for n in (a6_set & e_base) & v10.ATTR_NODES if tmaps[6].get(n) != tmaps[7].get(n))
    asc_rem_67 = len(a6_asc - e_asc)
    respec_audit = {
        "act6_to_early": {
            "reg_removed": len(a6_set - e_all),
            "travel_flips": flips_67,
            "asc_removed": asc_rem_67,
            "asc_removed_ids": sorted(a6_asc - e_asc, key=int),
            "total": len(a6_set - e_all) + flips_67 + asc_rem_67,
        },
        "early_to_mid": dict(
            inv_opt._calc_early_to_mid_respec(
                pack["early"].get("jewel_base_nodes", pack["early"]["nodes"]),
                pack["early"].get("disconnected_nodes", ()),
                pack["early"].get("asc_nodes", ()),
                pack["mid"].get("jewel_base_nodes", pack["mid"]["nodes"]),
                pack["mid"].get("disconnected_nodes", ()),
                pack["mid"].get("asc_nodes", ()),
                tmap_7=tmaps[7],
                tmap_8=tmaps[8],
            )
        ),
        "mid_to_late": dict(
            inv_opt._calc_early_to_mid_respec(
                pack["mid"].get("jewel_base_nodes", pack["mid"]["nodes"]),
                pack["mid"].get("disconnected_nodes", ()),
                pack["mid"].get("asc_nodes", ()),
                pack["late"].get("jewel_base_nodes", pack["late"]["nodes"]),
                pack["late"].get("disconnected_nodes", ()),
                pack["late"].get("asc_nodes", ()),
                tmap_7=tmaps[8],
                tmap_8=tmaps[9],
            )
        ),
        "late_to_chase": dict(
            inv_opt._calc_early_to_mid_respec(
                pack["late"].get("jewel_base_nodes", pack["late"]["nodes"]),
                pack["late"].get("disconnected_nodes", ()),
                pack["late"].get("asc_nodes", ()),
                pack["chase"].get("jewel_base_nodes", pack["chase"]["nodes"]),
                pack["chase"].get("disconnected_nodes", ()),
                pack["chase"].get("asc_nodes", ()),
                tmap_7=tmaps[9],
                tmap_8=tmaps[10],
            )
        ),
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

            stage_ok = (
                len(improving_1) == 0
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
                "score": round(base_sc, 4),
                "boss_dps": int(base_rc["boss_dps"]),
                "clear_dps": int(base_rc["clear_dps"]),
                "pool": int(base_rc["pool"]),
                "passive_1for1_tested": len(cands_1),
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

            # 1) Exhaustive uncapped 1-for-1 passive swap check (including reconnecting bridge swaps!)
            cur_set = set(base_nodes)
            cur_socks = {n for n in cur_set if n in v10.JEWEL_NODES}
            req_set = set(cur_socks)
            if "56349" in cur_set:
                req_set.add("56349")
            an_nid = v7sim._resolve_anoint_nid(rec.get("amulet_anoint"))
            forb_set = set(disc_nodes) | set(core_scoring.BANNED_PLAYFEEL_KEYSTONES) | ({an_nid} if an_nid else set())
            pairs_1 = _legal_endgame_1for1_candidates(cur_set, req_set, forb_set, bridges_only=False)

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

            stage_ok = (
                len(impr_p) == 0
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
                "objective_name": "fun_comfort" if tk in ("late", "chase") else "unified_35_30_35",
                "objective": round(base_obj, 4),
                "score": round(float(base_r["score"]), 4),
                "boss_dps": int(base_r["offense"]["sustained_boss_dps"]),
                "clear_dps": int(base_r["clearing"]["clear_dps"]),
                "expedition_clear_dps": int(base_r["clearing"]["expedition_clear_dps"]),
                "pool": int(base_r["defenses"]["pool"]),
                "pob_ehp_est": round(float(base_r["defenses"]["pob_default_total_ehp_est"]), 1),
                "passive_1for1_tested": len(pairs_1),
                "improving_passive_1for1": len(impr_p),
                "improving_passive_examples": impr_p[:5],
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
