"""Two-phase Late/Chase fun & comfort selection for Monk (Invoker/Chayula/Martial Artist).

Delegates the mathematical selection contract to :mod:`sebbuild_poe2.core.fun_comfort`
and applies it strictly to ``late`` and ``chase`` tiers (Acts 1-6, Early, and Mid remain
damage-first with ``include_flash_bonus=False``).

Phase 1 builds a fair, open-ascendancy ``DamageOptimumRef`` across all 3 Monk ascendancies
under the exact same budget, obtainability, sustain, pool, and EHP gates, including a
targeted pure-Boss and pure-Clear legal sweep (and updating against any legal Phase 2
candidate so the reference is always the true observed maximum legal Boss & Clear DPS).

Phase 2 generates a rich, fair Comfort & Fun candidate pool (all 3 Monk ascendancies,
Blink, Blasphemy Despair/Elemental Weakness, Blink+Blasphemy, all legal Heralds,
flashy ascendancy triggers, Mageblood presets on Chase, defensive/MS/sustain/button-reduction
tweaks), evaluates them with ``detailed=True`` to read exact measured simulator outputs
(zero fake/0%-uptime credits), and selects the winner via ``select_fun_comfort_winner``
(enforcing ``boss_dps >= 0.75 * opt_boss_dps`` AND ``clear_dps >= 0.75 * opt_clear_dps``
separately).
"""

from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from typing import Any

from sebbuild_poe2.core import fun_comfort as fc
from sebbuild_poe2.core.parallel import default_max_workers, make_process_pool
from sebbuild_poe2.invoker import ehp_gate
from sebbuild_poe2.invoker import sim as v7sim

MONK_ASCENDANCIES: tuple[str, ...] = ("invoker", "acolyte_of_chayula", "martial_artist")

# Verified non-herald flashy trigger sources emitted by `sim.py` (all gated on >0 uptime/dps/procs).
# Heralds (`herald_ice`, `herald_ash`, `herald_thunder`, `herald_blood`, `herald_of_chayula`) are
# tracked exclusively by `herald_active_and_verified` to avoid double-counting.
NON_HERALD_FLASHY_SOURCES: frozenset[str] = frozenset(
    {
        "elemental_expression",
        "unbound_avatar",
        "hollow_resonance",
        "hollow_focus",
        "void_illusion",
        "into_the_breach",
        "archon_of_chayula",
        "grasp_of_darkness",
    }
)


def extract_boss_dps(res: Mapping[str, Any] | None) -> float:
    """Return measured sustained boss DPS from either a ``detailed=True`` or ``detailed=False`` result."""
    if not res:
        return 0.0
    off = res.get("offense")
    if isinstance(off, Mapping) and off.get("sustained_boss_dps") is not None:
        return float(off["sustained_boss_dps"])
    boss = res.get("bossing")
    if isinstance(boss, Mapping) and boss.get("sustained_dps") is not None:
        return float(boss["sustained_dps"])
    val = res.get("sustained_boss_dps")
    return float(val) if val is not None else 0.0


def extract_clear_dps(res: Mapping[str, Any] | None) -> float:
    """Return measured clear DPS from either a ``detailed=True`` or ``detailed=False`` result."""
    if not res:
        return 0.0
    cl = res.get("clearing")
    if isinstance(cl, Mapping) and cl.get("clear_dps") is not None:
        return float(cl["clear_dps"])
    off = res.get("offense")
    if isinstance(off, Mapping) and off.get("clear_uncond_dps") is not None:
        return float(off["clear_uncond_dps"])
    val = res.get("clear_uncond_dps", res.get("clear_dps"))
    return float(val) if val is not None else 0.0


def extract_ascendancy(rec_or_res: Mapping[str, Any]) -> str:
    """Return normalized Monk ascendancy slug for a record or simulator result."""
    raw = rec_or_res.get("ascendancy")
    if raw:
        return v7sim.normalize_monk_ascendancy(str(raw))
    asc_nodes = rec_or_res.get("asc_nodes") or ()
    asc_ov = rec_or_res.get("asc_overrides")
    return v7sim.infer_ascendancy_from_nodes(asc_nodes, asc_ov if isinstance(asc_ov, Mapping) else None)


def extract_fun_comfort_metrics(res: Mapping[str, Any], tier: str) -> fc.FunComfortMetrics:
    """Map measured Monk simulator outputs (prefer ``detailed=True``) into ``FunComfortMetrics``.

    Zero fake or 0%-uptime credits: every trigger comes from simulator-measured counts/uptimes,
    and ``herald_active_and_verified`` requires an active Herald passing ``passes_flashy_herald_gate``.
    """
    from sebbuild_poe2.invoker import optimizer as opt

    t = str(tier).strip().lower()
    if t not in ("late", "chase"):
        raise ValueError(f"fun_comfort metrics are only defined for late/chase, got {tier!r}")

    boss_dps = extract_boss_dps(res)
    clear_dps = extract_clear_dps(res)
    clear_active_buttons = int(res.get("clear_active_buttons", 2))
    boss_active_buttons = int(res.get("boss_active_buttons", 4))

    cl = res.get("clearing") if isinstance(res.get("clearing"), Mapping) else {}
    off = res.get("offense") if isinstance(res.get("offense"), Mapping) else {}
    defs = res.get("defenses") if isinstance(res.get("defenses"), Mapping) else {}
    sust = res.get("sustain") if isinstance(res.get("sustain"), Mapping) else {}

    pack_swings = res.get("clear_avg_swings_per_pack")
    if pack_swings is None:
        pack_swings = cl.get("clear_swings_per_pack", 12.0)
    clear_coverage_score = 1.0 / max(0.67, float(pack_swings))

    hm = str(res.get("herald_mode") or "none").strip().lower()
    diag = res.get("monk_open_diag") if isinstance(res.get("monk_open_diag"), Mapping) else {}
    hoc_on = bool(res.get("herald_of_chayula_active") or diag.get("herald_of_chayula_active"))
    herald_active_and_verified = bool((hm != "none" or hoc_on) and opt.passes_flashy_herald_gate(dict(res)))

    raw_sources = {str(s) for s in (res.get("flashiness_sources") or ())}
    flashy_set = {s for s in raw_sources if s in NON_HERALD_FLASHY_SOURCES}
    grasp_expl = cl.get("clear_earned_grasp_explosions_per_pack")
    if grasp_expl is not None and float(grasp_expl) > 0.0:
        flashy_set.add("grasp_of_darkness")
    flashy_sources = tuple(sorted(flashy_set))

    has_blink = bool(res.get("use_blink", False))
    blink_cd_raw = res.get("blink_cd_s")
    blink_cd_s = float(blink_cd_raw) if blink_cd_raw is not None else 4.0

    ms_raw = off.get("move_speed_pct")
    if ms_raw is None:
        ms_raw = cl.get("move_speed_pct", res.get("eff_ms_pct", 0.0))
    net_move_speed_pct = float(ms_raw)

    ehp_est = float(defs.get("pob_default_total_ehp_est") or 0.0)
    ehp_floor = float(ehp_gate.SIM_EHP_FLOORS[t])
    ehp_headroom_ratio = ehp_est / max(1.0, ehp_floor)

    phys_mh = float(defs.get("phys_mh_static") or defs.get("pool") or 0.0)
    pool_floor = float(v7sim.POOL_FLOORS[t])
    phys_mh_headroom_ratio = phys_mh / max(1.0, pool_floor)

    if all(k in sust and sust[k] is not None for k in ("rec_ecl", "mana_cost_ecl", "rec_norm", "mana_cost_norm")):
        min_surplus_s = min(
            float(sust["rec_ecl"]) - float(sust["mana_cost_ecl"]),
            float(sust["rec_norm"]) - float(sust["mana_cost_norm"]),
        )
        sustain_margin_norm = min(1.5, max(0.0, min_surplus_s / 30.0))
    else:
        sustain_margin_norm = 0.0

    auto_utility_comfort = bool(res.get("use_blasphemy_curse", False))
    shade_limit = int(off.get("shades_total") or 3)
    extra_shade_bonus = min(1.0, max(0.0, (shade_limit - 3) / 3.0))

    return fc.FunComfortMetrics(
        boss_dps=boss_dps,
        clear_dps=clear_dps,
        clear_active_buttons=clear_active_buttons,
        boss_active_buttons=boss_active_buttons,
        clear_coverage_score=clear_coverage_score,
        herald_active_and_verified=herald_active_and_verified,
        flashy_trigger_count=len(flashy_sources),
        flashy_trigger_sources=flashy_sources,
        has_blink=has_blink,
        blink_cd_s=blink_cd_s,
        has_teleport_attack=True,  # Shadow Assault / dagger stealth dashes & teleports
        net_move_speed_pct=net_move_speed_pct,
        ehp_headroom_ratio=ehp_headroom_ratio,
        phys_mh_headroom_ratio=phys_mh_headroom_ratio,
        sustain_margin_norm=sustain_margin_norm,
        auto_utility_comfort=auto_utility_comfort,
        extra_shade_bonus=extra_shade_bonus,
    )


def _apply_patch(rec: Mapping[str, Any], patch: Mapping[str, Any]) -> dict[str, Any]:
    """Return a shallow-copied record with ``patch`` applied and dependent fields kept consistent."""
    out = dict(rec)
    out.update(patch)
    if "amulet_mode" in patch:
        is_solar = str(patch["amulet_mode"]).strip().lower() == "solar"
        out["use_solar_amulet"] = is_solar
        out["use_solar"] = is_solar
    if out.get("use_blasphemy_curse"):
        # Blasphemy applies the socketed curse as a passive aura; clear manual Despair to respect 1-curse limit.
        out["use_blasphemy_curse"] = True
        out["use_despair"] = False
        if not out.get("blasphemy_curse"):
            out["blasphemy_curse"] = "elemental_weakness"
        out.setdefault("blasphemy_quality", 20)
    else:
        out["use_blasphemy_curse"] = False
        out["blasphemy_curse"] = None
    if out.get("use_blink"):
        out["use_blink"] = True
        out.setdefault("blink_quality", 20)
    else:
        out["use_blink"] = False
    # Remove cached travel_map when gear/amulet/ascendancy/gems change so sim chooses optimal legal attr split.
    out.pop("travel_map", None)
    return out


def _compact_eval_worker(task: dict[str, Any]) -> dict[str, Any] | None:
    """Evaluate one candidate with ``detailed=True, skip_diagnostics=True`` and check hard/budget gates."""
    from sebbuild_poe2.invoker import builder as _inv_b
    from sebbuild_poe2.invoker import optimizer as opt

    tier = str(task["tier"])
    rec = dict(task["rec"])
    check_budget = bool(task.get("check_budget", False))
    mid_ceiling_div = task.get("mid_ceiling_div")
    sig = str(task["sig"])
    origin = str(task.get("origin", "pool"))

    try:
        res = opt._eval_endgame_record_on_tmap(rec, tier, travel_map=None, detailed=True, skip_diagnostics=True)
    except (AssertionError, KeyError, RuntimeError, TypeError, ValueError):
        return None
    if res is None or not opt.passes_endgame_acceptance(res, tier):
        return None

    budget_prov: float | None = None
    if check_budget and tier == "late":
        try:
            aud = _inv_b.audit_stage_budget_from_record("late", rec, res_stage=res)
        except (AssertionError, KeyError, RuntimeError, TypeError, ValueError):
            return None
        if not aud.get("passes_whole_build_budget_gate"):
            return None
        prov = aud.get("provisional_whole_build_ceiling_div")
        if prov is not None:
            budget_prov = float(prov)
            if mid_ceiling_div is not None and budget_prov <= float(mid_ceiling_div):
                return None

    # Keep only compact fields needed for ranking/evidence (full detailed replay runs once on winner).
    cl = res.get("clearing") or {}
    off = res.get("offense") or {}
    defs = res.get("defenses") or {}
    sust = res.get("sustain") or {}
    metrics = extract_fun_comfort_metrics(res, tier)
    return {
        "sig": sig,
        "origin": origin,
        "rec": rec,
        "score": float(res["score"]),
        "ascendancy": extract_ascendancy(res),
        "ascendancy_key": str(rec.get("ascendancy_key") or ""),
        "herald_mode": str(res.get("herald_mode") or "none"),
        "herald_of_chayula_active": bool(res.get("herald_of_chayula_active", False)),
        "extra_spirit_buff": str(res.get("extra_spirit_buff") or "none"),
        "amulet_mode": str(res.get("amulet_mode") or ""),
        "mageblood_preset": str(res.get("mageblood_preset") or "crit_res"),
        "clear_skill_mode": str(res.get("clear_skill_mode") or "blade_of_night"),
        "use_blink": bool(res.get("use_blink", False)),
        "blink_cd_s": res.get("blink_cd_s"),
        "use_blasphemy_curse": bool(res.get("use_blasphemy_curse", False)),
        "blasphemy_curse": res.get("blasphemy_curse"),
        "use_wind_dancer": bool(res.get("use_wind_dancer", False)),
        "pool": int(defs.get("pool") or 0),
        "phys_mh_static": int(defs.get("phys_mh_static") or defs.get("pool") or 0),
        "pob_default_total_ehp_est": float(defs.get("pob_default_total_ehp_est") or 0.0),
        "move_speed_pct": float(off.get("move_speed_pct", cl.get("move_speed_pct", 0.0))),
        "shades_total": int(off.get("shades_total") or 3),
        "clear_avg_swings_per_pack": float(
            res.get("clear_avg_swings_per_pack") or cl.get("clear_swings_per_pack", 12.0)
        ),
        "min_mana_pct": float(sust.get("min_mana_pct") or 0.0),
        "budget_prov_div": budget_prov,
        "metrics": metrics,
    }


def _eval_batch(
    tier: str,
    candidates: Sequence[tuple[str, dict[str, Any]]],
    *,
    seen_sigs: set[str],
    workers: int,
    check_budget: bool,
    mid_ceiling_div: float | None,
    executor: Any | None = None,
    class_stats: dict[str, dict[str, int]] | None = None,
) -> list[dict[str, Any]]:
    """Deduplicate and evaluate a batch of ``(origin, rec)`` pairs in parallel."""
    from sebbuild_poe2.invoker import optimizer as opt

    tasks: list[dict[str, Any]] = []
    task_ascs: list[str] = []
    for origin, rec in candidates:
        sig = opt._endgame_loadout_dedup_key(rec, tier)
        if sig in seen_sigs:
            continue
        seen_sigs.add(sig)
        asc_cls = extract_ascendancy(rec)
        task_ascs.append(asc_cls)
        if class_stats is not None:
            class_stats.setdefault(asc_cls, {"attempted": 0, "accepted": 0, "rejected": 0})["attempted"] += 1
        tasks.append(
            {
                "tier": tier,
                "origin": origin,
                "rec": rec,
                "sig": sig,
                "check_budget": check_budget,
                "mid_ceiling_div": mid_ceiling_div,
            }
        )
    if not tasks:
        return []
    if executor is not None and len(tasks) > 1:
        rows = list(executor.map(_compact_eval_worker, tasks, chunksize=max(1, len(tasks) // 64)))
    else:
        n_w = default_max_workers(workers)
        if n_w > 1 and len(tasks) > 1:
            with make_process_pool(min(n_w, len(tasks))) as ex:
                rows = list(ex.map(_compact_eval_worker, tasks, chunksize=max(1, len(tasks) // 64)))
        else:
            rows = [_compact_eval_worker(t) for t in tasks]
    accepted: list[dict[str, Any]] = []
    for asc_cls, r in zip(task_ascs, rows, strict=True):
        if r is not None:
            accepted.append(r)
            if class_stats is not None:
                class_stats[asc_cls]["accepted"] += 1
        elif class_stats is not None:
            class_stats[asc_cls]["rejected"] += 1
    return accepted


def _ensure_all_three_ascendancy_bases(
    tier: str,
    base_rec: dict[str, Any],
    existing_legal: Sequence[dict[str, Any]],
) -> list[tuple[str, dict[str, Any]]]:
    """Ensure every Monk ascendancy class has representative seed records for fair Pass 1/2 comparison."""
    from sebbuild_poe2.invoker import optimizer as opt

    out: list[tuple[str, dict[str, Any]]] = []
    present = {r["ascendancy"] for r in existing_legal}
    all_ascs = opt.get_monk_ascendancies(include_all_monk=True)
    eval_fn = opt._make_cached_polish_eval(tier, skip_diagnostics=True)
    try:
        screened = opt.prescreen_polish_ascendancies(
            base_rec,
            tier,
            all_ascs,
            eval_fn,
            top_overall=6,
            top_per_class=2,
            try_open_options=True,
        )
    except (AssertionError, KeyError, RuntimeError, TypeError, ValueError):
        screened = []
    for asc_d in screened:
        asc_cls = str(asc_d.get("ascendancy") or v7sim.infer_ascendancy_from_nodes(asc_d.get("asc_nodes")))
        if asc_cls in present and len(out) >= 6:
            continue
        tr = copy.deepcopy(base_rec)
        opt.apply_ascendancy_to_record(
            tr,
            asc_d["key"],
            asc_d["asc_overrides"],
            asc_nodes=asc_d.get("asc_nodes"),
            ascendancy=asc_cls,
        )
        tr.pop("travel_map", None)
        out.append((f"asc_prescreen:{asc_cls}:{asc_d['key']}", tr))
        # Also include neutral reduced-Spirit + Solar-amulet variants for non-Grace ascendancies
        # so Chayula and Martial Artist never fail Spirit checks solely from an Invoker Grace loadout.
        if not (asc_d.get("asc_overrides") or {}).get("use_grace"):
            tr_neut = opt.make_neutral_non_grace_loadout(tr)
            tr_neut.pop("travel_map", None)
            out.append((f"asc_prescreen_neutral:{asc_cls}:{asc_d['key']}", tr_neut))
            tr_sol = _apply_patch(tr_neut, {"amulet_mode": "solar", "extra_spirit_buff": "none"})
            out.append((f"asc_prescreen_solar:{asc_cls}:{asc_d['key']}", tr_sol))
    return out


def _generate_damage_sweep_variants(tier: str, seed_rec: dict[str, Any], tag: str) -> list[tuple[str, dict[str, Any]]]:
    """Generate targeted pure-Boss and pure-Clear legal sweep variants around one seed.

    Always evaluates Spirit-buff/Herald damage variants both on the seed as-is and with
    comfort-only Spirit reservations (``Blink``/``Blasphemy``) stripped so a seed retained
    from a prior ``fun_comfort`` run can never shrink ``DamageOptimumRef``.
    """
    from sebbuild_poe2.invoker import optimizer as opt

    out: list[tuple[str, dict[str, Any]]] = []
    heralds = opt._herald_modes_for_asc(seed_rec.get("asc_nodes"), seed_rec.get("asc_overrides"))
    bases: list[tuple[str, dict[str, Any]]] = [(tag, seed_rec)]
    if seed_rec.get("use_blink") or seed_rec.get("use_blasphemy_curse"):
        stripped = _apply_patch(
            seed_rec,
            {"use_blink": False, "use_blasphemy_curse": False, "blasphemy_curse": None},
        )
        out.append((f"{tag}:dmg_strip_comfort", stripped))
        bases.append((f"{tag}_raw", stripped))
    for b_tag, b_rec in bases:
        for buff in ("none", "attrition", "elemental_conflux"):
            out.append((f"{b_tag}:dmg_buff_{buff}", _apply_patch(b_rec, {"extra_spirit_buff": buff})))
            for wd in (False, True):
                out.append(
                    (
                        f"{b_tag}:dmg_buff_{buff}_wd{int(wd)}",
                        _apply_patch(b_rec, {"extra_spirit_buff": buff, "use_wind_dancer": wd}),
                    )
                )
        for hm in heralds:
            out.append((f"{b_tag}:dmg_herald_{hm}", _apply_patch(b_rec, {"herald_mode": hm})))
        for am in ("amber", "solar", "hinekora"):
            out.append((f"{b_tag}:dmg_am_{am}", _apply_patch(b_rec, {"amulet_mode": am})))
    for csm in ("blade_of_night", "shadow_assault"):
        out.append((f"{tag}:dmg_csm_{csm}", _apply_patch(seed_rec, {"clear_skill_mode": csm})))
    for bq in (0, 20):
        out.append((f"{tag}:dmg_bonq_{bq}", _apply_patch(seed_rec, {"bon_quality": bq})))
    for patch in opt._iter_monk_open_option_patches(seed_rec):
        out.append((f"{tag}:dmg_open", _apply_patch(seed_rec, patch)))
    if tier == "chase":
        for mbp in opt.CANDIDATE_MAGEBLOOD_PRESETS:
            out.append((f"{tag}:dmg_mb_{mbp}", _apply_patch(seed_rec, {"mageblood_preset": mbp})))
    # Also try Blasphemy Elemental Weakness / Despair in case it raises pure boss/clear DPS.
    for curse in ("despair", "elemental_weakness"):
        out.append(
            (
                f"{tag}:dmg_blas_{curse}",
                _apply_patch(seed_rec, {"use_blasphemy_curse": True, "blasphemy_curse": curse}),
            )
        )
        out.append(
            (
                f"{tag}:dmg_blas_{curse}_nobuff",
                _apply_patch(
                    seed_rec,
                    {"use_blasphemy_curse": True, "blasphemy_curse": curse, "extra_spirit_buff": "none"},
                ),
            )
        )
    return out


def _generate_comfort_variants(tier: str, seed_rec: dict[str, Any], tag: str) -> list[tuple[str, dict[str, Any]]]:
    """Generate rich, fair Comfort & Fun variants around one seed record."""
    from sebbuild_poe2.invoker import optimizer as opt

    out: list[tuple[str, dict[str, Any]]] = []
    heralds = opt._herald_modes_for_asc(seed_rec.get("asc_nodes"), seed_rec.get("asc_overrides"))
    active_heralds = tuple(h for h in heralds if h != "none")
    cur_hm = str(seed_rec.get("herald_mode") or "none").strip().lower()
    pref_hm = cur_hm if cur_hm != "none" else ("ice" if "ice" in active_heralds else "ash")

    # Spirit-freeing templates (try keeping Herald first, then dropping optional 30/60 Spirit buffs).
    spirit_frees: list[tuple[str, dict[str, Any]]] = [
        ("direct", {}),
        ("no_wd", {"use_wind_dancer": False, "use_her_decl": False}),
        ("no_buff", {"extra_spirit_buff": "none"}),
        ("no_buff_wd", {"extra_spirit_buff": "none", "use_wind_dancer": False, "use_her_decl": False}),
        ("no_clar_prec", {"clarity_tier": 0, "precision_tier": 0}),
        (
            "no_buff_clar",
            {"extra_spirit_buff": "none", "use_wind_dancer": False, "clarity_tier": 0, "precision_tier": 0},
        ),
        ("no_buff_solar", {"extra_spirit_buff": "none", "amulet_mode": "solar", "use_wind_dancer": False}),
        ("no_herald_wd", {"herald_mode": "none", "use_wind_dancer": False, "use_her_decl": False}),
        ("no_herald_buff", {"herald_mode": "none", "extra_spirit_buff": "none"}),
        (
            "no_herald_solar",
            {"herald_mode": "none", "extra_spirit_buff": "none", "amulet_mode": "solar", "use_wind_dancer": False},
        ),
    ]

    # 1. Blink variants
    for s_name, s_patch in spirit_frees:
        p = {**s_patch, "use_blink": True, "blink_quality": 20}
        out.append((f"{tag}:blink_{s_name}", _apply_patch(seed_rec, p)))
        if "herald_mode" not in s_patch and cur_hm == "none":
            out.append((f"{tag}:blink_{s_name}_h{pref_hm}", _apply_patch(seed_rec, {**p, "herald_mode": pref_hm})))

    # 2. Blasphemy auto-curse variants (Despair & Elemental Weakness)
    for curse in ("elemental_weakness", "despair"):
        for s_name, s_patch in spirit_frees[:7]:
            p = {**s_patch, "use_blasphemy_curse": True, "blasphemy_curse": curse, "blasphemy_quality": 20}
            out.append((f"{tag}:blas_{curse}_{s_name}", _apply_patch(seed_rec, p)))

    # 3. Blink + Blasphemy combined (for Grace / Solar high-Spirit setups)
    combo_frees: list[tuple[str, dict[str, Any]]] = [
        ("direct", {}),
        ("no_buff", {"extra_spirit_buff": "none"}),
        ("no_buff_wd", {"extra_spirit_buff": "none", "use_wind_dancer": False, "use_her_decl": False}),
        (
            "no_buff_wd_clar",
            {
                "extra_spirit_buff": "none",
                "use_wind_dancer": False,
                "use_her_decl": False,
                "clarity_tier": 0,
                "precision_tier": 0,
            },
        ),
        (
            "no_buff_wd_gd",
            {
                "extra_spirit_buff": "none",
                "use_wind_dancer": False,
                "use_her_decl": False,
                "use_ghost_dance": False,
                "clarity_tier": 0,
                "precision_tier": 0,
            },
        ),
        (
            "solar_min",
            {
                "amulet_mode": "solar",
                "extra_spirit_buff": "none",
                "use_wind_dancer": False,
                "use_her_decl": False,
                "clarity_tier": 0,
                "precision_tier": 0,
            },
        ),
        (
            "no_herald_min",
            {
                "herald_mode": "none",
                "extra_spirit_buff": "none",
                "use_wind_dancer": False,
                "use_her_decl": False,
                "clarity_tier": 0,
                "precision_tier": 0,
            },
        ),
        (
            "no_herald_no_gd",
            {
                "herald_mode": "none",
                "extra_spirit_buff": "none",
                "use_wind_dancer": False,
                "use_her_decl": False,
                "use_ghost_dance": False,
                "clarity_tier": 0,
                "precision_tier": 0,
            },
        ),
    ]
    for curse in ("elemental_weakness", "despair"):
        for s_name, s_patch in combo_frees:
            p = {
                **s_patch,
                "use_blink": True,
                "blink_quality": 20,
                "use_blasphemy_curse": True,
                "blasphemy_curse": curse,
                "blasphemy_quality": 20,
            }
            out.append((f"{tag}:blink_blas_{curse}_{s_name}", _apply_patch(seed_rec, p)))

    # 4. Button-reduction tweak: drop manual Despair if currently on
    if seed_rec.get("use_despair"):
        out.append((f"{tag}:no_manual_despair", _apply_patch(seed_rec, {"use_despair": False})))

    # 5. All legal Heralds (also tested on no_buff+blink so Herald+Blink works on tight Spirit)
    for hm in heralds:
        out.append((f"{tag}:herald_{hm}", _apply_patch(seed_rec, {"herald_mode": hm})))
        out.append(
            (
                f"{tag}:blink_nobuff_h{hm}",
                _apply_patch(
                    seed_rec,
                    {
                        "herald_mode": hm,
                        "use_blink": True,
                        "blink_quality": 20,
                        "extra_spirit_buff": "none",
                        "use_wind_dancer": False,
                    },
                ),
            )
        )

    # 6. Chase Mageblood presets (Quicksilver/Silver/Diamond/Jade/Res variants)
    if tier == "chase":
        for mbp in opt.CANDIDATE_MAGEBLOOD_PRESETS:
            out.append((f"{tag}:mb_{mbp}", _apply_patch(seed_rec, {"mageblood_preset": mbp})))

    # 7. Clear skill mode & Wind Dancer & suffix comfort tweaks
    for csm in ("blade_of_night", "shadow_assault"):
        out.append((f"{tag}:csm_{csm}", _apply_patch(seed_rec, {"clear_skill_mode": csm})))
    for gp in ("balanced", "mana_leech_ring", "helm_crit_leech", "dual_leech_regen"):
        if gp != seed_rec.get("gear_suffix_profile"):
            out.append((f"{tag}:gp_{gp}", _apply_patch(seed_rec, {"gear_suffix_profile": gp})))

    return out


def _summarize_candidate(row: Mapping[str, Any], ref: fc.DamageOptimumRef | None = None) -> dict[str, Any]:
    """Build a compact JSON-serializable summary for ``search_evidence`` runner-ups & champions."""
    m: fc.FunComfortMetrics = row["metrics"]
    bd = fc.compute_fun_comfort_score(m, ref) if ref is not None else None
    out: dict[str, Any] = {
        "origin": str(row.get("origin", "")),
        "ascendancy": str(row.get("ascendancy", "")),
        "ascendancy_key": str(row.get("ascendancy_key", "")),
        "score": round(float(row["score"]), 4),
        "boss_dps": round(m.boss_dps),
        "clear_dps": round(m.clear_dps),
        "pool": int(row.get("pool", 0)),
        "phys_mh_static": int(row.get("phys_mh_static", 0)),
        "sim_ehp": round(float(row.get("pob_default_total_ehp_est", 0.0)), 2),
        "move_speed_pct": round(float(row.get("move_speed_pct", 0.0)), 1),
        "herald_mode": str(row.get("herald_mode", "none")),
        "herald_verified": bool(m.herald_active_and_verified),
        "extra_spirit_buff": str(row.get("extra_spirit_buff", "none")),
        "amulet_mode": str(row.get("amulet_mode", "")),
        "mageblood_preset": str(row.get("mageblood_preset", "crit_res")),
        "use_blink": bool(m.has_blink),
        "blink_cd_s": round(float(m.blink_cd_s), 2) if m.has_blink else None,
        "use_blasphemy_curse": bool(m.auto_utility_comfort),
        "blasphemy_curse": row.get("blasphemy_curse"),
        "clear_active_buttons": int(m.clear_active_buttons),
        "boss_active_buttons": int(m.boss_active_buttons),
        "flashy_trigger_sources": list(m.flashy_trigger_sources),
        "budget_prov_div": round(float(row["budget_prov_div"]), 4) if row.get("budget_prov_div") is not None else None,
    }
    if bd is not None:
        out["fun_comfort_total"] = round(float(bd["total"]), 4)
        out["boss_ratio"] = round(float(bd["boss_ratio"]), 4)
        out["clear_ratio"] = round(float(bd["clear_ratio"]), 4)
        out["passes_floor"] = bool(bd["passes_floor"] >= 0.5)
    return out


def format_breakdown_for_json(metrics: fc.FunComfortMetrics, ref: fc.DamageOptimumRef) -> dict[str, Any]:
    """Return a clean JSON-serializable ``fun_comfort_breakdown`` dict matching ``core.fun_comfort``."""
    bd = fc.compute_fun_comfort_score(metrics, ref)
    out = {k: (bool(v >= 0.5) if k == "passes_floor" else round(float(v), 4)) for k, v in bd.items()}
    m_dict = asdict(metrics)
    m_dict["flashy_trigger_sources"] = list(metrics.flashy_trigger_sources)
    m_dict["clear_coverage_score"] = round(float(metrics.clear_coverage_score), 4)
    m_dict["ehp_headroom_ratio"] = round(float(metrics.ehp_headroom_ratio), 4)
    m_dict["phys_mh_headroom_ratio"] = round(float(metrics.phys_mh_headroom_ratio), 4)
    m_dict["sustain_margin_norm"] = round(float(metrics.sustain_margin_norm), 4)
    m_dict["extra_shade_bonus"] = round(float(metrics.extra_shade_bonus), 4)
    out["metrics"] = m_dict
    return out


def _pick_diverse_seeds(rows: Sequence[dict[str, Any]], *, max_seeds: int = 12) -> list[dict[str, Any]]:
    """Select diverse top legal seeds covering overall, boss/clear leaders, and all 3 Monk ascendancies."""
    picked: list[dict[str, Any]] = []
    seen: set[str] = set()

    def _add(r: dict[str, Any]) -> None:
        if len(picked) >= max_seeds or r["sig"] in seen:
            return
        seen.add(r["sig"])
        picked.append(r)

    by_score = sorted(rows, key=lambda r: (r["score"], r["metrics"].boss_dps), reverse=True)
    by_boss = sorted(rows, key=lambda r: (r["metrics"].boss_dps, r["score"]), reverse=True)
    by_clear = sorted(rows, key=lambda r: (r["metrics"].clear_dps, r["score"]), reverse=True)

    # Reserve at least 1 slot per Monk ascendancy class before filling remaining seed slots
    # so Invoker / Acolyte of Chayula / Martial Artist can never be crowded out by a small cap.
    for asc in MONK_ASCENDANCIES:
        asc_rows = [r for r in by_score if r["ascendancy"] == asc]
        if asc_rows:
            _add(asc_rows[0])
    for r in by_score[:2]:
        _add(r)
    for r in by_boss[:2]:
        _add(r)
    for r in by_clear[:2]:
        _add(r)
    for asc in MONK_ASCENDANCIES:
        asc_rows = [r for r in by_score if r["ascendancy"] == asc]
        for r in asc_rows[1:2]:
            _add(r)
    for r in by_score:
        _add(r)
    return picked


def select_tier_fun_comfort(
    tier: str,
    primary_rec: dict[str, Any],
    pool_recs: Sequence[dict[str, Any]] = (),
    *,
    incumbent_rec: dict[str, Any] | None = None,
    workers: int = 1,
    mid_ceiling_div: float | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run two-phase fair ``fun_comfort`` selection for ``late`` or ``chase``.

    Returns ``(winning_rec, evidence_payload)`` where ``evidence_payload`` contains
    ``damage_optimum_ref``, ``fun_comfort_breakdown``, and ``fun_comfort_runner_ups``.
    """
    t = str(tier).strip().lower()
    if t not in ("late", "chase"):
        raise ValueError(f"select_tier_fun_comfort only supports late/chase, got {tier!r}")
    check_budget = t == "late"
    seen_sigs: set[str] = set()
    all_legal: list[dict[str, Any]] = []
    class_stats: dict[str, dict[str, int]] = {
        asc: {"attempted": 0, "accepted": 0, "rejected": 0} for asc in MONK_ASCENDANCIES
    }
    n_pool_w = default_max_workers(workers)

    def _build_ref(rows: Sequence[dict[str, Any]]) -> tuple[fc.DamageOptimumRef, dict[str, Any], dict[str, Any]]:
        boss_ch = max(rows, key=lambda r: (r["metrics"].boss_dps, r["score"]))
        clear_ch = max(rows, key=lambda r: (r["metrics"].clear_dps, r["score"]))
        ref_obj = fc.DamageOptimumRef(
            stage=t,
            boss_dps=max(1.0, float(boss_ch["metrics"].boss_dps)),
            clear_dps=max(1.0, float(clear_ch["metrics"].clear_dps)),
            boss_metric="sustained_boss_dps",
            clear_metric="clear_dps",
            threshold_frac=fc.MIN_DAMAGE_FLOOR_FRAC,
        )
        return ref_obj, boss_ch, clear_ch

    from contextlib import nullcontext

    pool_cm = make_process_pool(n_pool_w) if n_pool_w > 1 else nullcontext(None)
    with pool_cm as shared_ex:
        # Step 0: Evaluate initial damage-first pool (primary + refined finalists + exact incumbent).
        init_cands: list[tuple[str, dict[str, Any]]] = [("damage_first_primary", _apply_patch(primary_rec, {}))]
        if incumbent_rec is not None and incumbent_rec.get("nodes"):
            init_cands.append(("incumbent_baseline", _apply_patch(incumbent_rec, {})))
        for i, r in enumerate(pool_recs):
            if isinstance(r, Mapping) and r.get("nodes"):
                init_cands.append((f"pool_{i}", _apply_patch(r, {})))
        all_legal.extend(
            _eval_batch(
                t,
                init_cands,
                seen_sigs=seen_sigs,
                workers=workers,
                check_budget=check_budget,
                mid_ceiling_div=mid_ceiling_div,
                executor=shared_ex,
                class_stats=class_stats,
            )
        )
        if not all_legal:
            raise RuntimeError(f"select_tier_fun_comfort({t}): zero legal candidates in initial pool!")

        inc_row = next((r for r in all_legal if r["origin"] == "incumbent_baseline"), None)
        if inc_row is None and incumbent_rec is not None and incumbent_rec.get("nodes"):
            from sebbuild_poe2.invoker import optimizer as opt

            inc_sig = opt._endgame_loadout_dedup_key(incumbent_rec, t)
            inc_row = next((r for r in all_legal if r["sig"] == inc_sig), None)

        # Ensure all 3 Monk ascendancies are represented before the Pass 1 damage sweep.
        asc_cands = _ensure_all_three_ascendancy_bases(t, all_legal[0]["rec"], all_legal)
        all_legal.extend(
            _eval_batch(
                t,
                asc_cands,
                seen_sigs=seen_sigs,
                workers=workers,
                check_budget=check_budget,
                mid_ceiling_div=mid_ceiling_div,
                executor=shared_ex,
                class_stats=class_stats,
            )
        )

        # Pass 1: Targeted pure-Boss and pure-Clear legal sweep across top diverse seeds (all 3 ascendancies).
        p1_seeds = _pick_diverse_seeds(all_legal, max_seeds=8)
        p1_cands: list[tuple[str, dict[str, Any]]] = []
        for s_idx, s_row in enumerate(p1_seeds):
            p1_cands.extend(_generate_damage_sweep_variants(t, s_row["rec"], f"p1s{s_idx}_{s_row['ascendancy'][:3]}"))
        all_legal.extend(
            _eval_batch(
                t,
                p1_cands,
                seen_sigs=seen_sigs,
                workers=workers,
                check_budget=check_budget,
                mid_ceiling_div=mid_ceiling_div,
                executor=shared_ex,
                class_stats=class_stats,
            )
        )

        # Pass 2: Rich Comfort & Fun candidate sweep across top diverse seeds (all 3 ascendancies).
        p2_seeds = _pick_diverse_seeds(all_legal, max_seeds=8)
        p2_cands: list[tuple[str, dict[str, Any]]] = []
        for s_idx, s_row in enumerate(p2_seeds):
            p2_cands.extend(_generate_comfort_variants(t, s_row["rec"], f"p2s{s_idx}_{s_row['ascendancy'][:3]}"))
        all_legal.extend(
            _eval_batch(
                t,
                p2_cands,
                seen_sigs=seen_sigs,
                workers=workers,
                check_budget=check_budget,
                mid_ceiling_div=mid_ceiling_div,
                executor=shared_ex,
                class_stats=class_stats,
            )
        )

        # Preliminary ref to pick top-6 comfort finalists for a targeted joint polish.
        prelim_ref, _, _ = _build_ref(all_legal)
        from sebbuild_poe2.invoker import optimizer as opt

        top_comfort = sorted(
            all_legal,
            key=lambda r: fc.rank_fun_comfort_key(True, r["metrics"], prelim_ref),
            reverse=True,
        )[:6]
        polish_cands: list[tuple[str, dict[str, Any]]] = []
        for c_idx, c_row in enumerate(top_comfort):
            crec = c_row["rec"]
            heralds = opt._herald_modes_for_asc(crec.get("asc_nodes"), crec.get("asc_overrides"))
            for hm in heralds:
                polish_cands.append((f"pol{c_idx}:h_{hm}", _apply_patch(crec, {"herald_mode": hm})))
            for wd in (False, True):
                polish_cands.append((f"pol{c_idx}:wd_{wd}", _apply_patch(crec, {"use_wind_dancer": wd})))
            for gp in ("balanced", "helm_crit", "mana_leech_ring", "helm_crit_leech", "dual_leech_regen"):
                polish_cands.append((f"pol{c_idx}:gp_{gp}", _apply_patch(crec, {"gear_suffix_profile": gp})))
            for opt_patch in opt._iter_monk_open_option_patches(crec):
                polish_cands.append((f"pol{c_idx}:open", _apply_patch(crec, opt_patch)))
            if t == "chase":
                for mbp in opt.CANDIDATE_MAGEBLOOD_PRESETS:
                    polish_cands.append((f"pol{c_idx}:mb_{mbp}", _apply_patch(crec, {"mageblood_preset": mbp})))
                    for hm in heralds:
                        if hm != "none":
                            polish_cands.append(
                                (
                                    f"pol{c_idx}:mb_{mbp}_h_{hm}",
                                    _apply_patch(crec, {"mageblood_preset": mbp, "herald_mode": hm}),
                                )
                            )
        all_legal.extend(
            _eval_batch(
                t,
                polish_cands,
                seen_sigs=seen_sigs,
                workers=workers,
                check_budget=check_budget,
                mid_ceiling_div=mid_ceiling_div,
                executor=shared_ex,
                class_stats=class_stats,
            )
        )

    # Final DamageOptimumRef across ALL legal candidates evaluated (Pass 1 + Pass 2 + polish).
    # Guarantees opt_boss_dps and opt_clear_dps are strictly the true observed legal maxima.
    ref, boss_champ, clear_champ = _build_ref(all_legal)

    # Deterministic selection via `core.fun_comfort.select_fun_comfort_winner`.
    # Sort deterministically by sig first so tie-breaks don't depend on parallel completion order.
    ordered_legal = sorted(all_legal, key=lambda r: r["sig"])
    fc_inputs: list[tuple[dict[str, Any], bool, fc.FunComfortMetrics]] = [
        (r, True, r["metrics"]) for r in ordered_legal
    ]
    selected = fc.select_fun_comfort_winner(fc_inputs, ref)
    if selected is None:
        top_diag = sorted(
            ordered_legal,
            key=lambda r: min(
                r["metrics"].boss_dps / ref.boss_dps,
                r["metrics"].clear_dps / ref.clear_dps,
            ),
            reverse=True,
        )[:3]
        diag_str = "; ".join(
            f"{r['ascendancy']} boss={r['metrics'].boss_dps:.0f} ({r['metrics'].boss_dps / ref.boss_dps:.3f}) "
            f"clear={r['metrics'].clear_dps:.0f} ({r['metrics'].clear_dps / ref.clear_dps:.3f})"
            for r in top_diag
        )
        raise RuntimeError(
            f"select_tier_fun_comfort({t}): no legal candidate met both 0.75*boss ({ref.boss_dps:.0f}) "
            f"and 0.75*clear ({ref.clear_dps:.0f}) separately! Closest: {diag_str}"
        )

    winner_row, _ = selected

    # Build runner-up summaries: best per ascendancy, best damage-first, top 5 fun-comfort.
    best_per_asc: dict[str, dict[str, Any] | None] = {}
    for asc in MONK_ASCENDANCIES:
        asc_rows = [r for r in ordered_legal if r["ascendancy"] == asc]
        if not asc_rows:
            best_per_asc[asc] = None
            continue
        best_r = max(asc_rows, key=lambda r: fc.rank_fun_comfort_key(True, r["metrics"], ref))
        best_per_asc[asc] = _summarize_candidate(best_r, ref)

    best_dmg_row = max(ordered_legal, key=lambda r: (r["score"], r["metrics"].boss_dps))
    all_qualifying = sorted(
        (r for r in ordered_legal if fc.passes_damage_floor(r["metrics"].boss_dps, r["metrics"].clear_dps, ref)),
        key=lambda r: fc.rank_fun_comfort_key(True, r["metrics"], ref),
        reverse=True,
    )
    top_qualifying = all_qualifying[:5]

    evidence = {
        "damage_optimum_ref": {
            "stage": ref.stage,
            "boss_dps": round(ref.boss_dps),
            "clear_dps": round(ref.clear_dps),
            "boss_metric": ref.boss_metric,
            "clear_metric": ref.clear_metric,
            "threshold_frac": float(ref.threshold_frac),
            "boss_champion": _summarize_candidate(boss_champ, ref),
            "clear_champion": _summarize_candidate(clear_champ, ref),
            "incumbent_baseline": _summarize_candidate(inc_row, ref) if inc_row is not None else None,
            "total_legal_candidates_evaluated": len(ordered_legal),
            "qualifying_candidates_count": sum(
                1 for r in ordered_legal if fc.passes_damage_floor(r["metrics"].boss_dps, r["metrics"].clear_dps, ref)
            ),
            "ascendancy_coverage": class_stats,
        },
        "fun_comfort_breakdown": format_breakdown_for_json(winner_row["metrics"], ref),
        "fun_comfort_runner_ups": {
            "best_per_ascendancy": best_per_asc,
            "best_damage_first": _summarize_candidate(best_dmg_row, ref),
            "top_fun_comfort": [_summarize_candidate(r, ref) for r in top_qualifying],
        },
        "_ranked_recs": [copy.deepcopy(r["rec"]) for r in all_qualifying[:20]],
    }

    return copy.deepcopy(winner_row["rec"]), evidence
