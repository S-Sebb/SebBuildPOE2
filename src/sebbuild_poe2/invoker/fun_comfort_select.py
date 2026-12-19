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

# Verified non-herald observable flashy visual/triggered sources emitted by `sim.py`
# (ZERO invisible/stat-only buffs: Unbound Avatar, Into the Breach, Archon of Chayula, Hollow Focus, Mageblood!).
NON_HERALD_FLASHY_SOURCES: frozenset[str] = frozenset(
    {
        "elemental_expression",
        "hollow_resonance",
        "void_illusion",
        "grasp_of_darkness",
        "volatile_shades",
        "frozen_spite",
        "coea_comet",
        "coc_comet",
        "trampletoe",
        "legacy_of_trampletoe",
        "batwing_brume",
        "choir_lightning_bolt",
        "everlasting_gaze_moonbeams",
        "eonyr_thunder",
        "sevira_blood_nova",
        "shade_swarm_5plus",
        "shade_swarm_6plus",
        "nightwalker_8shades",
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
    # Build verified visual, auto-trigger, and other-fun sources strictly from allowlists (ZERO stat-only buffs!).
    visual_set: set[str] = set()
    auto_set: set[str] = set()
    other_fun_set: set[str] = set()

    if herald_active_and_verified:
        if hm in ("ice", "ash", "thunder", "blood"):
            tok = f"herald_{hm}"
            visual_set.add(tok)
            auto_set.add(tok)
        if hoc_on:
            visual_set.add("herald_of_chayula")
            auto_set.add("herald_of_chayula")

    for src in raw_sources:
        if src in NON_HERALD_FLASHY_SOURCES:
            if src in fc.ALLOWED_VISUAL_SOURCES:
                visual_set.add(src)
            if (
                src in fc.ALLOWED_AUTO_TRIGGER_SOURCES
                and src not in fc.MANUAL_ONLY_SKILLS
                and src != "everlasting_gaze_moonbeams"
            ):
                auto_set.add(src)

    grasp_expl = cl.get("clear_earned_grasp_explosions_per_pack")
    if grasp_expl is not None and float(grasp_expl) > 0.0:
        visual_set.add("grasp_of_darkness")
        auto_set.add("grasp_of_darkness")

    trampletoe_procs = int(res.get("trampletoe_procs", diag.get("trampletoe_procs", 0)) or 0)
    boots_mode = str(res.get("boots_mode", diag.get("boots_mode", "rare")) or "rare").strip().lower()
    if trampletoe_procs > 0:
        tt_tok = "legacy_of_trampletoe" if boots_mode == "rare_legacy_trampletoe" else "trampletoe"
        visual_set.add(tt_tok)
        auto_set.add(tt_tok)
        other_fun_set.add(tt_tok)

    vol_procs = int(res.get("volatile_shades_procs", diag.get("volatile_shades_procs", 0)) or 0)
    if vol_procs > 0:
        visual_set.add("volatile_shades")
        auto_set.add("volatile_shades")
        other_fun_set.add("volatile_shades")

    fs_procs = int(res.get("frozen_spite_procs", diag.get("frozen_spite_procs", 0)) or 0)
    if fs_procs > 0:
        visual_set.add("frozen_spite")
        auto_set.add("frozen_spite")
        other_fun_set.add("frozen_spite_shards")

    meta_mode = str(res.get("meta_trigger_mode", diag.get("meta_trigger_mode", "none")) or "none").strip().lower()
    meta_trig_s = float(res.get("meta_comet_triggers_s", diag.get("meta_comet_triggers_s", 0.0)) or 0.0)
    if meta_mode in ("coea_comet", "coc_comet") and meta_trig_s > 0.0:
        visual_set.add(meta_mode)
        auto_set.add(meta_mode)
        other_fun_set.add(meta_mode)

    choir_dps = float(res.get("choir_bolt_dps", diag.get("choir_bolt_dps", 0.0)) or 0.0)
    if choir_dps > 0.0:
        visual_set.add("choir_lightning_bolt")
        auto_set.add("choir_lightning_bolt")
        other_fun_set.add("choir_of_the_storm")

    # GGPK `Skills/act_str.lua:22769-22783`: Blessing of Lunaris requires manual activation + ES cost + timed buff
    # (NOT passive auto-triggered Moonbeams -> ZERO Criterion C auto_set credit!).
    if bool(res.get("everlasting_moonbeams_active", diag.get("everlasting_moonbeams_active", False))):
        visual_set.add("everlasting_gaze_moonbeams")
        other_fun_set.add("everlasting_gaze_moonbeams")

    batwing_on = bool(res.get("batwing_brume_active", diag.get("batwing_brume_active", False)))
    if batwing_on:
        visual_set.add("batwing_brume")
        other_fun_set.add("batwing_brume")

    shade_limit = int(off.get("shades_total") or res.get("shades_total") or 3)
    if boots_mode == "nightwalker" and shade_limit >= 8:
        visual_set.add("nightwalker_8shades")
        other_fun_set.add("nightwalker_8shades")
    elif shade_limit >= 6:
        visual_set.add("shade_swarm_6plus")
        other_fun_set.add("shade_swarm_6plus")
    elif shade_limit >= 5 and "shade_swarm_5plus" in raw_sources:
        visual_set.add("shade_swarm_5plus")

    belt_mode = str(res.get("belt_mode", diag.get("belt_mode", "default")) or "default").strip().lower()
    if belt_mode == "headhunter":
        other_fun_set.add("headhunter")

    has_blink = bool(res.get("use_blink", False))
    blink_cd_raw = res.get("blink_cd_s")
    blink_cd_s = float(blink_cd_raw) if blink_cd_raw is not None else 4.0
    blink_dist_raw = res.get("blink_dist_m")
    blink_dist_m = float(blink_dist_raw) if blink_dist_raw is not None else (5.0 if has_blink else 0.0)
    blink_sup_mode = (
        str(res.get("blink_support_mode", diag.get("blink_support_mode", "none")) or "none").strip().lower()
    )
    if has_blink and blink_sup_mode == "uhtred":
        other_fun_set.add("uhtred_3charge_blink")

    body_mode = str(res.get("body_mode", diag.get("body_mode", "rare_garb")) or "rare_garb").strip().lower()
    flat_cd_s = float(res.get("flat_skill_cd_s", 0.0) or 0.0)
    if body_mode == "temporalis" and ((has_blink and blink_cd_s <= 1.2) or abs(flat_cd_s) >= 1.0):
        other_fun_set.add("temporalis_fast_cd")

    verified_visuals = fc.sanitize_fun_sources(sorted(visual_set), allowlist=fc.ALLOWED_VISUAL_SOURCES)
    verified_auto = fc.sanitize_fun_sources(
        sorted(auto_set), allowlist=fc.ALLOWED_AUTO_TRIGGER_SOURCES, exclude=fc.MANUAL_ONLY_SKILLS
    )
    verified_other_fun = fc.sanitize_fun_sources(sorted(other_fun_set), allowlist=fc.ALLOWED_OTHER_FUN_SOURCES)
    # Non-herald flashy trigger sources for legacy field parity (zero invisible buffs, zero herald double-count).
    flashy_sources = tuple(sorted(s for s in verified_visuals if s not in fc.HERALD_TOKENS))

    ms_raw = off.get("move_speed_pct")
    if ms_raw is None:
        ms_raw = cl.get("move_speed_pct", res.get("eff_ms_pct", 0.0))
    net_move_speed_pct = float(ms_raw)
    sust_ms_raw = res.get("sustained_map_ms_pct", diag.get("sustained_map_ms_pct"))
    sustained_map_ms_pct = float(sust_ms_raw) if sust_ms_raw is not None else net_move_speed_pct

    # Verified active teleport/dash attack (NEVER blindly hardcoded True!).
    if "has_active_teleport_attack" in res:
        has_teleport_attack = bool(res["has_active_teleport_attack"])
    elif "has_active_teleport_attack" in diag:
        has_teleport_attack = bool(diag["has_active_teleport_attack"])
    else:
        csm = str(res.get("clear_skill_mode", cl.get("clear_skill_mode", "")) or "").strip().lower()
        has_teleport_attack = bool(
            batwing_on
            or (clear_dps > 0.0 and csm in ("blade_of_night", "shadow_assault") and clear_active_buttons >= 2)
        )

    atk_travel_raw = res.get("attack_travel_distance_m", diag.get("attack_travel_distance_m"))
    if atk_travel_raw is not None:
        attack_travel_distance_m = float(atk_travel_raw)
    else:
        csm = str(res.get("clear_skill_mode", cl.get("clear_skill_mode", "")) or "").strip().lower()
        attack_travel_distance_m = (
            7.8 if (has_teleport_attack and csm == "blade_of_night") else (6.8 if has_teleport_attack else 0.0)
        )

    clear_rad_raw = res.get("clear_effective_radius_m", diag.get("clear_effective_radius_m"))
    if clear_rad_raw is not None:
        clear_effective_radius_m = float(clear_rad_raw)
    else:
        csm = str(res.get("clear_skill_mode", cl.get("clear_skill_mode", "blade_of_night")) or "blade_of_night").lower()
        base_r = 2.15 if csm == "blade_of_night" else 1.15
        if "grasp_of_darkness" in verified_visuals:
            base_r = max(base_r, 3.95)
        if herald_active_and_verified:
            base_r = max(base_r, 4.15)
        clear_effective_radius_m = base_r

    has_screen_clear_chain = bool(
        herald_active_and_verified
        or bool(
            set(verified_visuals)
            & {
                "grasp_of_darkness",
                "trampletoe",
                "legacy_of_trampletoe",
                "volatile_shades",
                "frozen_spite",
                "coea_comet",
                "coc_comet",
                "elemental_expression",
            }
        )
    )

    batwing_cd_raw = res.get("batwing_brume_cd_s", diag.get("batwing_brume_cd_s"))
    has_fast_travel_skill = bool(batwing_on or has_blink)
    if batwing_on and batwing_cd_raw is not None:
        travel_skill_cd_s = float(batwing_cd_raw)
        travel_skill_distance_m = 12.0
    elif has_blink:
        travel_skill_cd_s = blink_cd_s
        travel_skill_distance_m = blink_dist_m
    else:
        travel_skill_cd_s = 99.0
        travel_skill_distance_m = 0.0

    periodic_buff_buttons = int(res.get("periodic_buff_buttons", diag.get("periodic_buff_buttons", 0)) or 0)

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
        has_teleport_attack=has_teleport_attack,
        net_move_speed_pct=net_move_speed_pct,
        ehp_headroom_ratio=ehp_headroom_ratio,
        phys_mh_headroom_ratio=phys_mh_headroom_ratio,
        sustain_margin_norm=sustain_margin_norm,
        auto_utility_comfort=auto_utility_comfort,
        extra_shade_bonus=extra_shade_bonus,
        clear_effective_radius_m=clear_effective_radius_m,
        has_screen_clear_chain=has_screen_clear_chain,
        verified_flashy_visual_sources=verified_visuals,
        verified_auto_trigger_sources=verified_auto,
        verified_other_fun_sources=verified_other_fun,
        attack_movement_speed_pct=net_move_speed_pct,
        attack_travel_distance_m=attack_travel_distance_m,
        sustained_map_ms_pct=sustained_map_ms_pct,
        has_fast_travel_skill=has_fast_travel_skill,
        travel_skill_cd_s=travel_skill_cd_s,
        travel_skill_distance_m=travel_skill_distance_m,
        periodic_buff_buttons=periodic_buff_buttons,
    )


_STALE_RESULT_KEYS: tuple[str, ...] = (
    "offense",
    "clearing",
    "defenses",
    "sustain",
    "freeze_stress",
    "freeze_profile",
    "alternate_clear_2x",
    "search_evidence",
    "monk_open_diag",
    "assumptions_and_proxies",
    "paid_casts",
    "failed_casts",
    "mana_spend_by_skill",
)


def _apply_patch(rec: Mapping[str, Any], patch: Mapping[str, Any]) -> dict[str, Any]:
    """Return a shallow-copied record with ``patch`` applied and dependent fields kept consistent."""
    prev_hm = str(rec.get("herald_mode") or "none").strip().lower()
    out = {k: v for k, v in rec.items() if k not in _STALE_RESULT_KEYS}
    out.update(patch)
    if "amulet_mode" in patch:
        is_solar = str(patch["amulet_mode"]).strip().lower() == "solar"
        out["use_solar_amulet"] = is_solar
        out["use_solar"] = is_solar
    if "herald_mode" in patch:
        new_hm = str(out.get("herald_mode") or "none").strip().lower()
        us = dict(out.get("utility_supports") or {})
        if new_hm == "none":
            us.pop("herald_supports", None)
        elif prev_hm == "none" or not us.get("herald_supports"):
            # Bug fix: restoring Herald from "none" must also restore ["Magnified Area II"] on Herald!
            us["herald_supports"] = ["Magnified Area II"]
        out["utility_supports"] = us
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
        if not out.get("blink_support_mode"):
            out["blink_support_mode"] = "cdr2"
    else:
        out["use_blink"] = False
        out["blink_support_mode"] = "none"
    if out.get("ring_original_sin"):
        out["ring_polcirkeln"] = False
    elif out.get("ring_polcirkeln"):
        out["ring_original_sin"] = False
    if out.get("use_belmunds_bane"):
        # Belmund's Bane occupies WS2; replace Rigwald's Ferocity on SA if present so WS2 doesn't conflict!
        sa_s = list(out.get("sa_supports_override") or out.get("supports_list") or ())
        if "Rigwald's Ferocity" in sa_s:
            repl = next(
                (
                    cand
                    for cand in ("Overabundance II", "Close Combat II", "Elemental Armament II", "Rapid Attacks II")
                    if cand not in sa_s
                ),
                "Rapid Attacks II",
            )
            sa_s = [repl if x == "Rigwald's Ferocity" else x for x in sa_s]
            out["sa_supports_override"] = sa_s
            out["supports_list"] = sa_s
    # Remove cached travel_map when gear/amulet/ascendancy/gems change so sim chooses optimal legal attr split.
    out.pop("travel_map", None)
    return out


def _trim_late_budget_step(rec: dict[str, Any]) -> dict[str, Any] | None:
    """Trim one modest non-defense cost item (unused BoN quality or 1 non-ES rare jewel mod) to fit <=25D."""
    # 1. Drop Blade of Night quality if clearing with Shadow Assault.
    if (
        str(rec.get("clear_skill_mode") or "shadow_assault").strip().lower() == "shadow_assault"
        and int(rec.get("bon_quality") or 0) > 0
    ):
        out = dict(rec, bon_quality=0)
        out.pop("travel_map", None)
        return out
    # 2. Downgrade one 3+ mod standard_rare jewel by dropping 1 non-ES/non-Life mod (~1.03D saved, pool intact!).
    jws = list(rec.get("jewel_loadout") or ())
    _def_keys = {"inc_es", "inc_life", "inc_evasion", "max_es", "max_life", "all_res", "chaos_res"}
    best_idx = -1
    best_mod_idx = -1
    best_len = 2
    for j_i, jw in enumerate(jws):
        if not isinstance(jw, Mapping) or jw.get("family") != "standard_rare":
            continue
        mods = list(jw.get("mods") or ())
        if len(mods) > best_len:
            for m_i in range(len(mods) - 1, -1, -1):
                sk = str(mods[m_i].get("stat_key") or "")
                if sk not in _def_keys:
                    best_idx = j_i
                    best_mod_idx = m_i
                    best_len = len(mods)
                    break
    if best_idx >= 0:
        new_jws = copy.deepcopy(jws)
        new_jws[best_idx]["mods"].pop(best_mod_idx)
        out = dict(rec, jewel_loadout=new_jws)
        out.pop("travel_map", None)
        return out
    # 3. Drop one non-ES 2-mod standard_rare jewel (~0.40D saved).
    for j_i, jw in enumerate(jws):
        if not isinstance(jw, Mapping) or jw.get("family") != "standard_rare":
            continue
        mods = list(jw.get("mods") or ())
        if not any(str(m.get("stat_key") or "") in _def_keys for m in mods):
            new_jws = copy.deepcopy(jws)
            new_jws.pop(j_i)
            out = dict(rec, jewel_loadout=new_jws)
            out.pop("travel_map", None)
            return out
    return None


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
        # When adding flashy/mobility gems (Blink/CoC/Volatile Shades/BoN) pushes a 24.8D seed just over 25D,
        # trim up to 2 modest non-defense jewel mods (~1-2D saved) so flashy builds compete fairly under <=25D!
        if not aud.get("passes_whole_build_budget_gate"):
            prov_init = aud.get("provisional_whole_build_ceiling_div")
            if prov_init is not None and 25.0 < float(prov_init) <= 31.0:
                cur_rec = rec
                cur_res = res
                cur_aud = aud
                for _ in range(5):
                    nxt_rec = _trim_late_budget_step(cur_rec)
                    if nxt_rec is None:
                        break
                    try:
                        nxt_res = opt._eval_endgame_record_on_tmap(
                            nxt_rec, tier, travel_map=None, detailed=True, skip_diagnostics=True
                        )
                    except (AssertionError, KeyError, RuntimeError, TypeError, ValueError):
                        break
                    if nxt_res is None or not opt.passes_endgame_acceptance(nxt_res, tier):
                        break
                    try:
                        nxt_aud = _inv_b.audit_stage_budget_from_record("late", nxt_rec, res_stage=nxt_res)
                    except (AssertionError, KeyError, RuntimeError, TypeError, ValueError):
                        break
                    cur_rec, cur_res, cur_aud = nxt_rec, nxt_res, nxt_aud
                    if cur_aud.get("passes_whole_build_budget_gate"):
                        rec, res, aud = cur_rec, cur_res, cur_aud
                        sig = opt._endgame_loadout_dedup_key(rec, tier)
                        break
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
        rows = list(executor.map(_compact_eval_worker, tasks, chunksize=max(1, min(4, len(tasks) // 96))))
    else:
        n_w = default_max_workers(workers)
        if n_w > 1 and len(tasks) > 1:
            with make_process_pool(min(n_w, len(tasks))) as ex:
                rows = list(ex.map(_compact_eval_worker, tasks, chunksize=max(1, min(4, len(tasks) // 96))))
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
    all_ascs = opt.get_monk_ascendancies(include_all_monk=True, include_meta_spell_branch=True)
    eval_fn = opt._make_cached_polish_eval(tier, skip_diagnostics=True)
    try:
        screened = opt.prescreen_polish_ascendancies(
            base_rec,
            tier,
            all_ascs,
            eval_fn,
            top_overall=6,
            top_per_class=3,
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
    # Honest pure-Clear support sweep (mirrors PR #63): ensure DamageOptimumRef.opt_clear
    # captures true legal pure-Clear optima (dedicated 5-link BoN 20Q & SA + Volatile Shades)
    # without Blink/Blasphemy Spirit drag!
    raw_base = bases[-1][1]
    pref_h = "ice" if "ice" in heralds else ("ash" if "ash" in heralds else "none")
    pure_bon_bars: tuple[tuple[str, list[str]], ...] = (
        (
            "bon_pure_cc2_ea2_ef_mom",
            ["Magnified Area II", "Elemental Armament II", "Close Combat II", "Elemental Focus", "Momentum"],
        ),
        (
            "bon_pure_cc2_ea2_ra2_ib2",
            ["Magnified Area II", "Elemental Armament II", "Close Combat II", "Rapid Attacks II", "Ice Bite II"],
        ),
        (
            "bon_pure_cc2_ea2_eff2_emb",
            ["Magnified Area II", "Elemental Armament II", "Close Combat II", "Efficiency II", "Embitter"],
        ),
    )
    for b_lbl, b_sups in pure_bon_bars:
        out.append(
            (
                f"{tag}:dmg_{b_lbl}",
                _apply_patch(
                    raw_base,
                    {
                        "clear_skill_mode": "blade_of_night",
                        "bon_quality": 20,
                        "bon_supports_override": list(b_sups),
                        "herald_mode": pref_h,
                        "extra_spirit_buff": "elemental_conflux",
                        "use_wind_dancer": False,
                    },
                ),
            )
        )
    for sa_hm in (pref_h, "none"):
        out.append(
            (
                f"{tag}:dmg_sa_vol_{sa_hm}",
                _apply_patch(
                    raw_base,
                    {
                        "clear_skill_mode": "shadow_assault",
                        "use_volatile_shades": True,
                        "herald_mode": sa_hm,
                        "extra_spirit_buff": "elemental_conflux",
                        "use_wind_dancer": False,
                    },
                ),
            )
        )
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
        (
            "no_buff_clar",
            {"extra_spirit_buff": "none", "use_wind_dancer": False, "clarity_tier": 0, "precision_tier": 0},
        ),
        ("no_buff_solar", {"extra_spirit_buff": "none", "amulet_mode": "solar", "use_wind_dancer": False}),
    ]
    if cur_hm != "none":
        spirit_frees.extend(
            [
                ("no_herald_wd", {"herald_mode": "none", "use_wind_dancer": False, "use_her_decl": False}),
                ("no_herald_buff", {"herald_mode": "none", "extra_spirit_buff": "none"}),
            ]
        )

    # 1. Blink variants (bug fix: ALSO explicitly try use_blasphemy_curse=False + CDR II / Uhtred supports!)
    for s_name, s_patch in spirit_frees:
        bsups = ("cdr2", "uhtred") if s_name in ("direct", "no_wd", "no_buff_wd") else ("cdr2",)
        for bsup in bsups:
            p = {**s_patch, "use_blink": True, "blink_quality": 20, "blink_support_mode": bsup}
            out.append((f"{tag}:blink_{bsup}_{s_name}", _apply_patch(seed_rec, p)))
            # Explicitly drop Blasphemy so Blink never silently drops Conflux/Herald on Blasphemy seeds!
            if seed_rec.get("use_blasphemy_curse") and bsup == "cdr2":
                out.append(
                    (
                        f"{tag}:blink_noblas_{s_name}",
                        _apply_patch(seed_rec, {**p, "use_blasphemy_curse": False, "blasphemy_curse": None}),
                    )
                )
            if (
                "herald_mode" not in s_patch
                and cur_hm == "none"
                and bsup == "cdr2"
                and s_name in ("direct", "no_buff_wd")
            ):
                out.append(
                    (
                        f"{tag}:blink_{s_name}_h{pref_hm}",
                        _apply_patch(
                            seed_rec,
                            {**p, "herald_mode": pref_hm, "use_blasphemy_curse": False, "blasphemy_curse": None},
                        ),
                    )
                )

    # 2. Blasphemy auto-curse variants (Despair & Elemental Weakness)
    for curse in ("elemental_weakness", "despair"):
        for s_name, s_patch in spirit_frees[:5]:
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
    seed_asc = extract_ascendancy(seed_rec)
    uses_grace = opt._record_uses_grace(seed_rec)
    if uses_grace:
        for curse in ("elemental_weakness", "despair"):
            for s_name, s_patch in combo_frees:
                if s_name.startswith("no_herald") and cur_hm == "none":
                    continue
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

    # 6. Priority-1 Flashy & Speed Tech (Late <=25D & Chase 500+D; bounded for <=6 min runtime!)
    asc_nset = {str(n) for n in (seed_rec.get("asc_nodes") or ())}
    has_ee = "52448" in asc_nset or bool((seed_rec.get("asc_overrides") or {}).get("use_ee"))
    # High-impact Late/Chase boots: Nightwalker (+2 Shades!), Trampletoe (30% Overkill), Seven-League (+40% MS)
    for bmode in ("nightwalker", "trampletoe", "seven_league_step"):
        out.append((f"{tag}:boots_{bmode}", _apply_patch(seed_rec, {"boots_mode": bmode})))
        out.append(
            (
                f"{tag}:boots_{bmode}_bal",
                _apply_patch(seed_rec, {"boots_mode": bmode, "gear_suffix_profile": "balanced"}),
            )
        )
        out.append(
            (
                f"{tag}:boots_{bmode}_blink",
                _apply_patch(
                    seed_rec,
                    {
                        "boots_mode": bmode,
                        "gear_suffix_profile": "balanced",
                        "use_blink": True,
                        "blink_support_mode": "cdr2",
                        "use_blasphemy_curse": False,
                        "extra_spirit_buff": "none",
                        "use_wind_dancer": False,
                    },
                ),
            )
        )
        if bmode in ("nightwalker", "trampletoe"):
            out.append(
                (
                    f"{tag}:boots_{bmode}_vol_blink_keep",
                    _apply_patch(
                        seed_rec,
                        {
                            "boots_mode": bmode,
                            "gear_suffix_profile": "balanced",
                            "use_volatile_shades": True,
                            "use_blink": True,
                            "blink_support_mode": "cdr2",
                            "use_blasphemy_curse": False,
                            "use_wind_dancer": False,
                            "use_her_decl": False,
                        },
                    ),
                )
            )
    # Polcirkeln Ring -> unlocks Herald of Ice Shatters on Late!
    out.append(
        (
            f"{tag}:polcirkeln_hoi",
            _apply_patch(
                seed_rec,
                {
                    "ring_polcirkeln": True,
                    "ring_original_sin": False,
                    "herald_mode": "ice",
                    "gear_suffix_profile": "balanced",
                },
            ),
        )
    )
    out.append(
        (
            f"{tag}:polcirkeln_hoi_bon_blink",
            _apply_patch(
                seed_rec,
                {
                    "ring_polcirkeln": True,
                    "ring_original_sin": False,
                    "herald_mode": "ice",
                    "clear_skill_mode": "blade_of_night",
                    "gear_suffix_profile": "balanced",
                    "use_blink": True,
                    "blink_support_mode": "cdr2",
                    "use_blasphemy_curse": False,
                    "use_wind_dancer": False,
                    "use_her_decl": False,
                },
            ),
        )
    )
    out.append(
        (
            f"{tag}:polcirkeln_hoi_blink",
            _apply_patch(
                seed_rec,
                {
                    "ring_polcirkeln": True,
                    "ring_original_sin": False,
                    "herald_mode": "ice",
                    "gear_suffix_profile": "balanced",
                    "use_blink": True,
                    "blink_support_mode": "cdr2",
                    "use_blasphemy_curse": False,
                    "extra_spirit_buff": "none",
                    "use_wind_dancer": False,
                },
            ),
        )
    )
    # Body modes: Reckoner Jacket (Tailwind), Queen of the Forest (+75% MS), Rare Garb Spirit (non-Grace only!)
    out.append((f"{tag}:body_reckoner", _apply_patch(seed_rec, {"body_mode_override": "reckoner_jacket"})))
    out.append((f"{tag}:body_qotf", _apply_patch(seed_rec, {"body_mode_override": "queen_of_the_forest"})))
    if not uses_grace:
        out.append((f"{tag}:body_spirit", _apply_patch(seed_rec, {"body_mode_override": "rare_garb_spirit"})))
        out.append(
            (
                f"{tag}:body_spirit_blink",
                _apply_patch(
                    seed_rec,
                    {
                        "body_mode_override": "rare_garb_spirit",
                        "use_blink": True,
                        "blink_support_mode": "cdr2",
                        "use_blasphemy_curse": False,
                        "extra_spirit_buff": "none",
                    },
                ),
            )
        )
    # Choir of the Storm (0-Sp/0-Mana Lightning Bolt on Crit) & The Everlasting Gaze (Moonbeams on Cold Spells)
    out.append((f"{tag}:am_choir", _apply_patch(seed_rec, {"amulet_mode": "choir_of_the_storm"})))
    if has_ee:
        out.append((f"{tag}:am_everlasting_ee", _apply_patch(seed_rec, {"amulet_mode": "everlasting_gaze"})))
        for ee_p in ("ee_dominus_grasp_5link", "ee_nova_5link"):
            out.append((f"{tag}:{ee_p}", _apply_patch(seed_rec, {"ee_support_profile": ee_p})))
    # Volatile Shades (on Shroud), Frozen Spite (on BoN), Quipolatl's Soul Core of Flow (Helm CDR)
    out.append((f"{tag}:vol_shades", _apply_patch(seed_rec, {"use_volatile_shades": True})))
    for bsup in ("cdr2", "uhtred"):
        # Keep Conflux/Spirit buff by freeing Wind Dancer first, then also test dropping extra_spirit_buff
        out.append(
            (
                f"{tag}:vol_blink_{bsup}_keep",
                _apply_patch(
                    seed_rec,
                    {
                        "use_volatile_shades": True,
                        "use_blink": True,
                        "blink_quality": 20,
                        "blink_support_mode": bsup,
                        "use_wind_dancer": False,
                        "use_her_decl": False,
                        "use_blasphemy_curse": False,
                        "blasphemy_curse": None,
                    },
                ),
            )
        )
        out.append(
            (
                f"{tag}:vol_blink_{bsup}_nobuff",
                _apply_patch(
                    seed_rec,
                    {
                        "use_volatile_shades": True,
                        "use_blink": True,
                        "blink_quality": 20,
                        "blink_support_mode": bsup,
                        "extra_spirit_buff": "none",
                        "use_wind_dancer": False,
                        "use_her_decl": False,
                        "use_blasphemy_curse": False,
                        "blasphemy_curse": None,
                    },
                ),
            )
        )
    out.append((f"{tag}:frozen_spite", _apply_patch(seed_rec, {"use_frozen_spite": True})))
    out.append(
        (
            f"{tag}:frozen_spite_bon_blink",
            _apply_patch(
                seed_rec,
                {
                    "use_frozen_spite": True,
                    "clear_skill_mode": "blade_of_night",
                    "use_blink": True,
                    "blink_support_mode": "cdr2",
                    "use_wind_dancer": False,
                    "use_her_decl": False,
                    "use_blasphemy_curse": False,
                },
            ),
        )
    )
    out.append((f"{tag}:rune_flow", _apply_patch(seed_rec, {"rune_profile": "flow"})))
    # Cast on Elemental Ailment / Cast on Critical + Comet (especially strong with 63236 / Grace / Solar / Spirit body!)
    for meta_m in ("coea_comet", "coc_comet"):
        out.append(
            (
                f"{tag}:meta_{meta_m}",
                _apply_patch(
                    seed_rec,
                    {
                        "meta_trigger_mode": meta_m,
                        "extra_spirit_buff": "none",
                        "use_wind_dancer": False,
                        "use_her_decl": False,
                        "use_cloak": False,
                        "use_blasphemy_curse": False,
                        "precision_tier": 0,
                        "clarity_tier": 0,
                    },
                ),
            )
        )
        if uses_grace:
            for cl_t in (0, 2):
                out.append(
                    (
                        f"{tag}:meta_{meta_m}_blink_cl{cl_t}",
                        _apply_patch(
                            seed_rec,
                            {
                                "meta_trigger_mode": meta_m,
                                "extra_spirit_buff": "none",
                                "use_blink": True,
                                "blink_quality": 20,
                                "blink_support_mode": "cdr2",
                                "use_ghost_dance": False,
                                "use_wind_dancer": False,
                                "use_her_decl": False,
                                "use_cloak": False,
                                "use_blasphemy_curse": False,
                                "precision_tier": 0,
                                "clarity_tier": cl_t,
                            },
                        ),
                    )
                )
    # Chayula Original Sin (100% Ele->Chaos + 0 Enemy Chaos Res)
    if seed_asc == "acolyte_of_chayula":
        out.append(
            (
                f"{tag}:chayula_orig_sin",
                _apply_patch(seed_rec, {"ring_original_sin": True, "ring_polcirkeln": False}),
            )
        )

    # 7. Chase-only ceiling breakers (Headhunter, Belmund's Bane WS2, Temporalis, Portent/Lament/Absent, Legacy of Trampletoe, Mageblood)
    if tier == "chase":
        for mbp in opt.CANDIDATE_MAGEBLOOD_PRESETS:
            out.append((f"{tag}:mb_{mbp}", _apply_patch(seed_rec, {"mageblood_preset": mbp})))
        # Headhunter replacing invisible Mageblood (verified Boss >=75% with zero fake Boss Arena mods!)
        out.append((f"{tag}:hh_direct", _apply_patch(seed_rec, {"belt_mode": "headhunter"})))
        out.append(
            (
                f"{tag}:hh_blink_cdr2",
                _apply_patch(
                    seed_rec,
                    {
                        "belt_mode": "headhunter",
                        "use_blink": True,
                        "blink_support_mode": "cdr2",
                        "use_blasphemy_curse": False,
                        "extra_spirit_buff": "none",
                        "use_wind_dancer": False,
                    },
                ),
            )
        )
        out.append(
            (
                f"{tag}:hh_legacy_tt",
                _apply_patch(seed_rec, {"belt_mode": "headhunter", "boots_mode": "rare_legacy_trampletoe"}),
            )
        )
        out.append((f"{tag}:boots_legacy_tt", _apply_patch(seed_rec, {"boots_mode": "rare_legacy_trampletoe"})))
        # WS2 Belmund's Bane (0-Spirit 12.0m Batwing Brume teleport + Bat Swarm; strictly Dagger-only WS1 & WS2!)
        out.append((f"{tag}:belmunds_bane", _apply_patch(seed_rec, {"use_belmunds_bane": True})))
        out.append(
            (
                f"{tag}:belmunds_vol",
                _apply_patch(seed_rec, {"use_belmunds_bane": True, "use_volatile_shades": True}),
            )
        )
        out.append(
            (
                f"{tag}:belmunds_leg_tt_vol",
                _apply_patch(
                    seed_rec,
                    {
                        "use_belmunds_bane": True,
                        "boots_mode": "rare_legacy_trampletoe",
                        "use_volatile_shades": True,
                    },
                ),
            )
        )
        out.append(
            (
                f"{tag}:belmunds_nw_vol",
                _apply_patch(
                    seed_rec,
                    {
                        "use_belmunds_bane": True,
                        "boots_mode": "nightwalker",
                        "gear_suffix_profile": "balanced",
                        "use_volatile_shades": True,
                    },
                ),
            )
        )
        out.append(
            (
                f"{tag}:belmunds_hh",
                _apply_patch(seed_rec, {"use_belmunds_bane": True, "belt_mode": "headhunter"}),
            )
        )
        out.append(
            (
                f"{tag}:belmunds_hh_vol",
                _apply_patch(
                    seed_rec,
                    {"use_belmunds_bane": True, "belt_mode": "headhunter", "use_volatile_shades": True},
                ),
            )
        )
        out.append(
            (
                f"{tag}:belmunds_hh_leg_tt",
                _apply_patch(
                    seed_rec,
                    {
                        "use_belmunds_bane": True,
                        "belt_mode": "headhunter",
                        "boots_mode": "rare_legacy_trampletoe",
                        "use_volatile_shades": True,
                    },
                ),
            )
        )
        # Temporalis (-1.50s median flat Skill CD -> sub-1.2s Blink!)
        out.append(
            (
                f"{tag}:temporalis_blink",
                _apply_patch(
                    seed_rec,
                    {
                        "body_mode_override": "temporalis",
                        "use_blink": True,
                        "blink_support_mode": "cdr2",
                        "use_blasphemy_curse": False,
                        "extra_spirit_buff": "none",
                        "use_wind_dancer": False,
                    },
                ),
            )
        )
        out.append(
            (
                f"{tag}:temporalis_vol_blink",
                _apply_patch(
                    seed_rec,
                    {
                        "body_mode_override": "temporalis",
                        "gear_suffix_profile": "balanced",
                        "use_volatile_shades": True,
                        "use_blink": True,
                        "blink_support_mode": "cdr2",
                        "use_blasphemy_curse": False,
                        "extra_spirit_buff": "none",
                        "use_wind_dancer": False,
                    },
                ),
            )
        )
        # Chase 0-Spirit Grant Amulets (Portent / Lament / Absent with strict affix caps!)
        out.append(
            (
                f"{tag}:am_portent_blink",
                _apply_patch(
                    seed_rec, {"amulet_mode": "portent_blink", "use_blink": True, "blink_support_mode": "cdr2"}
                ),
            )
        )
        out.append(
            (
                f"{tag}:am_portent_vol_blink",
                _apply_patch(
                    seed_rec,
                    {
                        "amulet_mode": "portent_blink",
                        "gear_suffix_profile": "balanced",
                        "use_volatile_shades": True,
                        "use_blink": True,
                        "blink_support_mode": "cdr2",
                    },
                ),
            )
        )
        out.append(
            (
                f"{tag}:am_lament_herald",
                _apply_patch(seed_rec, {"amulet_mode": "lament_herald", "herald_mode": pref_hm}),
            )
        )
        out.append(
            (
                f"{tag}:am_absent_coea",
                _apply_patch(seed_rec, {"amulet_mode": "absent_coea", "meta_trigger_mode": "coea_comet"}),
            )
        )
        out.append(
            (
                f"{tag}:am_absent_coc",
                _apply_patch(seed_rec, {"amulet_mode": "absent_coc", "meta_trigger_mode": "coc_comet"}),
            )
        )

    # 8. Clear skill mode (with proper legal Blade of Night 20Q + supports!) & Shadow Assault + Volatile Shades + Blink
    _bon_ice_sups = (
        ["Magnified Area II", "Elemental Armament II", "Efficiency II", "Embitter", "Freeze"]
        if tier == "chase"
        else ["Magnified Area II", "Elemental Armament II", "Efficiency II", "Freeze"]
    )
    _bon_ele_sups = ["Magnified Area II", "Elemental Armament II", "Elemental Focus", "Efficiency II"]
    for csm in ("blade_of_night", "shadow_assault"):
        out.append((f"{tag}:csm_{csm}", _apply_patch(seed_rec, {"clear_skill_mode": csm})))
    # Properly configured Blade of Night + Grasp of Darkness (with Heralds & Blink!) so cold-start SA seeds compete fairly!
    for hm_bon, b_sups in (
        ("ice", _bon_ice_sups),
        ("ash", _bon_ele_sups),
        ("thunder", _bon_ele_sups),
        ("none", _bon_ele_sups),
    ):
        if hm_bon not in heralds:
            continue
        bon_base = {
            "clear_skill_mode": "blade_of_night",
            "bon_quality": 20,
            "bon_supports_override": list(b_sups),
            "bon_supports": list(b_sups),
            "herald_mode": hm_bon,
        }
        out.append((f"{tag}:bon20_h{hm_bon}", _apply_patch(seed_rec, bon_base)))
        out.append(
            (
                f"{tag}:bon20_h{hm_bon}_blink",
                _apply_patch(
                    seed_rec,
                    {
                        **bon_base,
                        "use_blink": True,
                        "blink_quality": 20,
                        "blink_support_mode": "cdr2",
                        "use_wind_dancer": False,
                        "use_her_decl": False,
                        "use_blasphemy_curse": False,
                        "blasphemy_curse": None,
                    },
                ),
            )
        )
        out.append(
            (
                f"{tag}:bon20_h{hm_bon}_vol_blink",
                _apply_patch(
                    seed_rec,
                    {
                        **bon_base,
                        "use_volatile_shades": True,
                        "use_blink": True,
                        "blink_quality": 20,
                        "blink_support_mode": "cdr2",
                        "use_wind_dancer": False,
                        "use_her_decl": False,
                        "use_blasphemy_curse": False,
                        "blasphemy_curse": None,
                    },
                ),
            )
        )
    # Explicitly test SA + Volatile Shades + Blink (e.g., on Blade of Night seeds -> unlocks 1-swing Shade Explosion clear!)
    out.append(
        (
            f"{tag}:sa_vol_blink_keep",
            _apply_patch(
                seed_rec,
                {
                    "clear_skill_mode": "shadow_assault",
                    "herald_mode": "none",
                    "use_volatile_shades": True,
                    "use_blink": True,
                    "blink_quality": 20,
                    "blink_support_mode": "cdr2",
                    "use_wind_dancer": False,
                    "use_her_decl": False,
                    "use_blasphemy_curse": False,
                    "blasphemy_curse": None,
                },
            ),
        )
    )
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
        "verified_flashy_visual_sources": list(fc.resolve_visual_sources(m)),
        "verified_auto_trigger_sources": list(fc.resolve_auto_trigger_sources(m)),
        "verified_other_fun_sources": list(fc.resolve_other_fun_sources(m)),
        "budget_prov_div": round(float(row["budget_prov_div"]), 4) if row.get("budget_prov_div") is not None else None,
    }
    if bd is not None:
        out["fun_comfort_total"] = round(float(bd["total"]), 4)
        out["boss_ratio"] = round(float(bd["boss_ratio"]), 4)
        out["clear_ratio"] = round(float(bd["clear_ratio"]), 4)
        out["passes_floor"] = bool(bd["passes_floor"] >= 0.5)
        out["criteria_met_count"] = round(float(bd["criteria_met_count"]))
        out["passes_fun_gate"] = bool(bd["passes_fun_gate"] >= 0.5)
        out["criteria"] = {k: bool(bd[f"criterion_{k}"] >= 0.5) for k in fc.FUN_CRITERIA_KEYS}
    return out


def format_breakdown_for_json(metrics: fc.FunComfortMetrics, ref: fc.DamageOptimumRef) -> dict[str, Any]:
    """Return a clean JSON-serializable ``fun_comfort_breakdown`` dict matching ``core.fun_comfort``."""
    bd = fc.compute_fun_comfort_score(metrics, ref)
    bool_keys = {"passes_floor", "passes_fun_gate", *(f"criterion_{k}" for k in fc.FUN_CRITERIA_KEYS)}
    out: dict[str, Any] = {
        k: (
            bool(v >= 0.5) if k in bool_keys else (round(float(v)) if k == "criteria_met_count" else round(float(v), 4))
        )
        for k, v in bd.items()
    }
    out["criteria"] = {k: bool(bd[f"criterion_{k}"] >= 0.5) for k in fc.FUN_CRITERIA_KEYS}
    out["verified_flashy_visual_sources"] = list(fc.resolve_visual_sources(metrics))
    out["verified_auto_trigger_sources"] = list(fc.resolve_auto_trigger_sources(metrics))
    out["verified_other_fun_sources"] = list(fc.resolve_other_fun_sources(metrics))
    m_dict = asdict(metrics)
    m_dict["flashy_trigger_sources"] = list(metrics.flashy_trigger_sources)
    m_dict["verified_flashy_visual_sources"] = list(fc.resolve_visual_sources(metrics))
    m_dict["verified_auto_trigger_sources"] = list(fc.resolve_auto_trigger_sources(metrics))
    m_dict["verified_other_fun_sources"] = list(fc.resolve_other_fun_sources(metrics))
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


def _repair_unique_gear_worker(task: dict[str, Any]) -> tuple[str, dict[str, Any]] | None:
    """Run a bounded local-swap passive-tree repair so unique boots/body/amulets can clear POOL_FLOORS."""
    from sebbuild_poe2.core import tree_opt_helpers as toh
    from sebbuild_poe2.invoker import optimizer as opt

    tier = str(task["tier"])
    origin = str(task["origin"])
    rec = dict(task["rec"])
    max_rounds = int(task.get("max_rounds", 2))
    force_polish = bool(task.get("force_polish", False))
    v10 = opt.v10

    eval_fast = opt._make_cached_polish_eval(tier, skip_diagnostics=True)
    r0 = eval_fast(rec)
    # Only repair when the unique gear actually fits Spirit/Res/Attrs (or needs balanced res) and misses pool/EHP/sustain.
    if r0 is None:
        if rec.get("gear_suffix_profile") != "balanced":
            rec = _apply_patch(rec, {"gear_suffix_profile": "balanced"})
            r0 = eval_fast(rec)
        if r0 is None:
            return None
    if opt.passes_endgame_acceptance(r0, tier) and not force_polish:
        return (origin, rec)

    base_nodes = [str(n) for n in (rec.get("jewel_base_nodes") or rec.get("nodes") or ())]
    disc_nodes = [str(n) for n in (rec.get("disconnected_nodes") or ())]
    if not base_nodes:
        return None
    bud = len(base_nodes)
    disc_set = set(disc_nodes)
    prot = {n for n in base_nodes if n in v10.JEWEL_NODES}
    # Compact bounded neighborhood around the seed tree (all 1-hop neighbors + top-40 2-hop ES/DPS nodes)
    # so each parallel repair worker completes in ~2-3s instead of ~15s.
    base_set = set(base_nodes)
    hop1: set[str] = set()
    for u in base_set | {v10.START_ID}:
        for nb in v10.ADJ.get(u, ()):
            nd = v10.RAW_NODES.get(nb) or {}
            if nb != v10.START_ID and nd.get("stats") and not nd.get("ascendancyName") and nb not in disc_set:
                hop1.add(nb)
    hop2: set[str] = set()
    for u in hop1 - base_set:
        for nb in v10.ADJ.get(u, ()):
            nd = v10.RAW_NODES.get(nb) or {}
            if nb != v10.START_ID and nd.get("stats") and not nd.get("ascendancyName") and nb not in disc_set:
                hop2.add(nb)
    extra_hop2 = sorted(
        hop2 - base_set - hop1,
        key=lambda n: (
            float(opt._NODE_TOTAL_WEIGHTS.get(n, 0.0))
            + (20.0 if any(k in (v7sim.V7_NODE_STATS.get(n) or {}) for k in ("inc_es", "inc_life", "max_es")) else 0.0)
        ),
        reverse=True,
    )[:40]
    pool_list = sorted((base_set | hop1 | set(extra_hop2)) - disc_set, key=int)
    floor_v = float(v7sim.POOL_FLOORS[tier])
    ehp_floor_v = float(ehp_gate.SIM_EHP_FLOORS[tier])

    def _ev(nset: set[str]) -> float:
        if not prot.issubset(nset):
            return -1e9
        dead, cyc, zero = opt.audit_attribute_node_bloat(nset)
        if dead or cyc or zero:
            return -1e8
        trial = dict(rec, nodes=sorted(nset | disc_set, key=int), jewel_base_nodes=sorted(nset, key=int))
        trial.pop("travel_map", None)
        r = eval_fast(trial)
        if r is None:
            return -1e9
        pv = float(r["defenses"]["pool"])
        ev = float(r["defenses"].get("pob_default_total_ehp_est", 0.0))
        pen = (
            0.0
            if opt.passes_hard_acceptance(r, tier)
            else (
                (-2000.0 - 2.5 * max(0.0, floor_v - pv) - 0.5 * max(0.0, ehp_floor_v - ev))
                + (0.0 if r["sustain"]["sustain_ok"] else -1500.0)
            )
        )
        return float(r["score"]) + pen

    try:
        ls = toh.local_branch_swap_search(
            base_nodes,
            bud,
            pool_list,
            v10.START_ID,
            opt._SORTED_ADJ,
            _ev,
            node_weights=opt._NODE_TOTAL_WEIGHTS,
            protected=prot,
            max_rounds=max_rounds,
        )
    except (AssertionError, KeyError, RuntimeError, TypeError, ValueError):
        return None
    new_base = sorted(ls.alloc_nodes, key=int)
    repaired = dict(rec, nodes=sorted(set(new_base) | disc_set, key=int), jewel_base_nodes=new_base)
    repaired.pop("travel_map", None)
    return (origin, repaired)


def _generate_unique_gear_repair_tasks(
    tier: str, seeds: Sequence[dict[str, Any]], *, max_rounds: int = 2
) -> list[dict[str, Any]]:
    """Build bounded unique-gear pool-repair tasks for Nightwalker / Trampletoe / Choir / Temporalis."""
    tasks: list[dict[str, Any]] = []
    for idx, s_row in enumerate(seeds):
        s_rec = s_row["rec"]
        tag = f"rep{idx}_{s_row['ascendancy'][:3]}"
        # Nightwalker (+2 Shades = up to 8 Shades!) — both pure damage (for fair ref) and flashy combos!
        patches: list[tuple[str, dict[str, Any]]] = [
            ("nw_bal", {"boots_mode": "nightwalker", "gear_suffix_profile": "balanced"}),
            (
                "nw_vol_blink",
                {
                    "boots_mode": "nightwalker",
                    "gear_suffix_profile": "balanced",
                    "use_volatile_shades": True,
                    "use_blink": True,
                    "blink_support_mode": "cdr2",
                    "use_wind_dancer": False,
                    "use_her_decl": False,
                    "use_blasphemy_curse": False,
                },
            ),
            (
                "tt_vol_blink",
                {
                    "boots_mode": "trampletoe",
                    "gear_suffix_profile": "balanced",
                    "use_volatile_shades": True,
                    "use_blink": True,
                    "blink_support_mode": "cdr2",
                    "use_wind_dancer": False,
                    "use_her_decl": False,
                    "use_blasphemy_curse": False,
                },
            ),
        ]
        if tier == "chase":
            patches.extend(
                [
                    (
                        "nw_vol_belm",
                        {
                            "boots_mode": "nightwalker",
                            "gear_suffix_profile": "balanced",
                            "use_volatile_shades": True,
                            "use_belmunds_bane": True,
                        },
                    ),
                    (
                        "nw_belm",
                        {
                            "boots_mode": "nightwalker",
                            "gear_suffix_profile": "balanced",
                            "use_belmunds_bane": True,
                        },
                    ),
                    (
                        "temp_vol_blink",
                        {
                            "body_mode_override": "temporalis",
                            "gear_suffix_profile": "balanced",
                            "use_volatile_shades": True,
                            "use_blink": True,
                            "blink_support_mode": "cdr2",
                            "extra_spirit_buff": "none",
                            "use_wind_dancer": False,
                            "use_her_decl": False,
                            "use_blasphemy_curse": False,
                        },
                    ),
                ]
            )
        else:
            from sebbuild_poe2.invoker import optimizer as opt

            patches.append(
                (
                    "choir_vol_blink",
                    {
                        "amulet_mode": "choir_of_the_storm",
                        "gear_suffix_profile": "balanced",
                        "use_volatile_shades": True,
                        "use_blink": True,
                        "blink_support_mode": "cdr2",
                        "use_wind_dancer": False,
                        "use_her_decl": False,
                        "use_blasphemy_curse": False,
                    },
                )
            )
            # Late <=25D: Grace + CoC/CoEA + Comet + Blink with force_polish so excess Amber ES pool converts to Boss DPS!
            if s_row["ascendancy"] == "invoker":
                _ascs = {
                    a["key"]: a
                    for a in opt.get_monk_ascendancies(include_all_monk=True, include_meta_spell_branch=True)
                }
                _bg = _ascs.get("asc_blizzard_grace_sunder_unbound")
                if _bg is not None:
                    # Without Elemental Conflux, Embitter loses its Extra Damage conversion; swap to Close Combat II!
                    _sa_base = list(s_rec.get("sa_supports_override") or s_rec.get("supports_list") or ())
                    _sa_clean = (
                        [
                            ("Close Combat II" if x == "Embitter" and "Close Combat II" not in _sa_base else x)
                            for x in _sa_base
                        ]
                        if _sa_base
                        else None
                    )
                    for _mm, _cl in (("coc_comet", 2), ("coea_comet", 1)):
                        _meta_patch: dict[str, Any] = {
                            "ascendancy_key": _bg["key"],
                            "asc_nodes": list(_bg["asc_nodes"]),
                            "asc_overrides": dict(_bg["asc_overrides"]),
                            "amulet_mode": "amber",
                            "gear_suffix_profile": "helm_crit",
                            "meta_trigger_mode": _mm,
                            "extra_spirit_buff": "none",
                            "use_blink": True,
                            "blink_quality": 20,
                            "blink_support_mode": "cdr2",
                            "use_ghost_dance": False,
                            "use_blasphemy_curse": False,
                            "use_wind_dancer": False,
                            "use_her_decl": False,
                            "use_cloak": False,
                            "precision_tier": 0,
                            "clarity_tier": _cl,
                        }
                        if _sa_clean is not None:
                            _meta_patch["sa_supports_override"] = _sa_clean
                            _meta_patch["supports_list"] = _sa_clean
                        tasks.append(
                            {
                                "tier": tier,
                                "origin": f"{tag}:bg_{_mm}_blink",
                                "rec": _apply_patch(s_rec, _meta_patch),
                                "max_rounds": max_rounds,
                                "force_polish": True,
                            }
                        )
        for p_lbl, p_dict in patches:
            tasks.append(
                {
                    "tier": tier,
                    "origin": f"{tag}:{p_lbl}",
                    "rec": _apply_patch(s_rec, p_dict),
                    "max_rounds": max_rounds,
                }
            )
    return tasks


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
        p1_seeds = _pick_diverse_seeds(all_legal, max_seeds=4)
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
        p2_seeds = _pick_diverse_seeds(all_legal, max_seeds=5)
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

        # Pass 2b: Bounded parallel passive-tree pool repair for high-value unique gear
        # (Nightwalker 8 Shades, Trampletoe, Choir of the Storm, Temporalis) whose rare-gear trees
        # sit right at POOL_FLOORS and lose ~450 raw pool upon unique swap.
        # Keep fast in single-worker unit tests (`workers <= 1`: repair only top-1 seed if no 5/7 candidate yet).
        prelim_pre_rep, _, _ = _build_ref(all_legal)
        has_pre_rep_winner = any(
            fc.passes_damage_floor(r["metrics"].boss_dps, r["metrics"].clear_dps, prelim_pre_rep)
            and fc.compute_fun_comfort_score(r["metrics"], prelim_pre_rep)["passes_fun_gate"] >= 0.5
            for r in all_legal
        )
        if n_pool_w > 1 or not has_pre_rep_winner:
            rep_seeds = _pick_diverse_seeds(all_legal, max_seeds=2 if n_pool_w > 1 else 1)
            # Ensure top-2 distinct Invoker trees (e.g. primary Grace + non-Grace Solar/Blizzard) are represented.
            if n_pool_w > 1 and not has_pre_rep_winner:
                inv_trees_seen = {
                    tuple(sorted(r["rec"].get("jewel_base_nodes") or r["rec"].get("nodes") or ()))
                    for r in rep_seeds
                    if r["ascendancy"] == "invoker"
                }
                if len(inv_trees_seen) < 2:
                    for cand_inv in sorted(
                        (r for r in all_legal if r["ascendancy"] == "invoker"),
                        key=lambda r: (r["metrics"].boss_dps, r["metrics"].clear_dps),
                        reverse=True,
                    ):
                        tk_inv = tuple(
                            sorted(cand_inv["rec"].get("jewel_base_nodes") or cand_inv["rec"].get("nodes") or ())
                        )
                        if tk_inv not in inv_trees_seen:
                            rep_seeds.append(cand_inv)
                            inv_trees_seen.add(tk_inv)
                            if len(inv_trees_seen) >= 2:
                                break
            rep_tasks = _generate_unique_gear_repair_tasks(t, rep_seeds, max_rounds=1 if has_pre_rep_winner else 2)
            if has_pre_rep_winner:
                rep_tasks = [rt for rt in rep_tasks if not rt.get("force_polish")]
            if rep_tasks:
                if shared_ex is not None and len(rep_tasks) > 1:
                    rep_out = list(shared_ex.map(_repair_unique_gear_worker, rep_tasks, chunksize=1))
                else:
                    rep_out = [_repair_unique_gear_worker(rt) for rt in rep_tasks]
                rep_cands = [pair for pair in rep_out if pair is not None]
                if rep_cands:
                    all_legal.extend(
                        _eval_batch(
                            t,
                            rep_cands,
                            seen_sigs=seen_sigs,
                            workers=workers,
                            check_budget=check_budget,
                            mid_ceiling_div=mid_ceiling_div,
                            executor=shared_ex,
                            class_stats=class_stats,
                        )
                    )

        # Preliminary ref to pick top-3 comfort finalists PLUS top-2 >=75% damage-floor passers for joint polish.
        prelim_ref, _, _ = _build_ref(all_legal)
        from sebbuild_poe2.invoker import optimizer as opt

        top_comfort = sorted(
            all_legal,
            key=lambda r: fc.rank_fun_comfort_key(True, r["metrics"], prelim_ref),
            reverse=True,
        )[:3]
        seen_pol_sigs = {r["sig"] for r in top_comfort}
        top_floor_extra = sorted(
            (
                r
                for r in all_legal
                if r["sig"] not in seen_pol_sigs
                and fc.passes_damage_floor(r["metrics"].boss_dps, r["metrics"].clear_dps, prelim_ref)
            ),
            key=lambda r: (
                fc.compute_fun_comfort_score(r["metrics"], prelim_ref)["criteria_met_count"],
                fc.compute_fun_comfort_score(r["metrics"], prelim_ref)["total"],
            ),
            reverse=True,
        )[:2]
        polish_seeds = [*top_comfort, *top_floor_extra]
        polish_cands: list[tuple[str, dict[str, Any]]] = []
        for c_idx, c_row in enumerate(polish_seeds):
            crec = c_row["rec"]
            heralds = opt._herald_modes_for_asc(crec.get("asc_nodes"), crec.get("asc_overrides"))
            for hm in heralds:
                polish_cands.append((f"pol{c_idx}:h_{hm}", _apply_patch(crec, {"herald_mode": hm})))
            for wd in (False, True):
                polish_cands.append((f"pol{c_idx}:wd_{wd}", _apply_patch(crec, {"use_wind_dancer": wd})))
            for gp in ("balanced", "helm_crit", "mana_leech_ring", "helm_crit_leech", "dual_leech_regen"):
                polish_cands.append((f"pol{c_idx}:gp_{gp}", _apply_patch(crec, {"gear_suffix_profile": gp})))
            # Layer high-synergy flashy/mobility mechanics onto top finalists & >=75% damage passers!
            polish_cands.append((f"pol{c_idx}:vol", _apply_patch(crec, {"use_volatile_shades": True})))
            for bsup in ("cdr2", "uhtred"):
                polish_cands.append(
                    (
                        f"pol{c_idx}:vol_blink_{bsup}_keep",
                        _apply_patch(
                            crec,
                            {
                                "use_volatile_shades": True,
                                "use_blink": True,
                                "blink_quality": 20,
                                "blink_support_mode": bsup,
                                "use_wind_dancer": False,
                                "use_her_decl": False,
                                "use_blasphemy_curse": False,
                                "blasphemy_curse": None,
                            },
                        ),
                    )
                )
                polish_cands.append(
                    (
                        f"pol{c_idx}:sa_vol_blink_{bsup}",
                        _apply_patch(
                            crec,
                            {
                                "clear_skill_mode": "shadow_assault",
                                "herald_mode": "none",
                                "use_volatile_shades": True,
                                "use_blink": True,
                                "blink_quality": 20,
                                "blink_support_mode": bsup,
                                "use_wind_dancer": False,
                                "use_her_decl": False,
                                "use_blasphemy_curse": False,
                                "blasphemy_curse": None,
                            },
                        ),
                    )
                )
            if crec.get("use_despair"):
                polish_cands.append((f"pol{c_idx}:no_desp", _apply_patch(crec, {"use_despair": False})))
            if str(crec.get("clear_skill_mode") or "") == "blade_of_night":
                polish_cands.append((f"pol{c_idx}:fs", _apply_patch(crec, {"use_frozen_spite": True})))
            for opt_patch in opt._iter_monk_open_option_patches(crec):
                polish_cands.append((f"pol{c_idx}:open", _apply_patch(crec, opt_patch)))
            if t == "chase":
                polish_cands.append((f"pol{c_idx}:belm", _apply_patch(crec, {"use_belmunds_bane": True})))
                polish_cands.append(
                    (
                        f"pol{c_idx}:belm_vol",
                        _apply_patch(crec, {"use_belmunds_bane": True, "use_volatile_shades": True}),
                    )
                )
                polish_cands.append(
                    (
                        f"pol{c_idx}:belm_leg_tt_vol",
                        _apply_patch(
                            crec,
                            {
                                "use_belmunds_bane": True,
                                "boots_mode": "rare_legacy_trampletoe",
                                "use_volatile_shades": True,
                            },
                        ),
                    )
                )
                polish_cands.append((f"pol{c_idx}:hh", _apply_patch(crec, {"belt_mode": "headhunter"})))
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
        floor_passers = [
            r for r in ordered_legal if fc.passes_damage_floor(r["metrics"].boss_dps, r["metrics"].clear_dps, ref)
        ]
        if not floor_passers:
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
                f"select_tier_fun_comfort({t}): damage-floor failure — no legal candidate met both "
                f"0.75*boss ({ref.boss_dps:.0f}) and 0.75*clear ({ref.clear_dps:.0f}) separately! Closest: {diag_str}"
            )
        scored_floor = [(r, fc.compute_fun_comfort_score(r["metrics"], ref)) for r in floor_passers]
        scored_floor.sort(key=lambda pair: (pair[1]["criteria_met_count"], pair[1]["total"]), reverse=True)
        diag_str = "; ".join(
            f"{r['ascendancy']} ({r.get('origin', '')}) criteria={round(bd['criteria_met_count'])}/7 "
            f"[{','.join(k for k in fc.FUN_CRITERIA_KEYS if bd[f'criterion_{k}'] >= 0.5)}] "
            f"boss={bd['boss_ratio']:.3f} clear={bd['clear_ratio']:.3f}"
            for r, bd in scored_floor[:3]
        )
        raise RuntimeError(
            f"select_tier_fun_comfort({t}): fun-gate failure (< {fc.MIN_FUN_CRITERIA_MET}/7 criteria A-G) — "
            f"{len(floor_passers)} legal candidates met both 0.75 DPS floors, but none met >= "
            f"{fc.MIN_FUN_CRITERIA_MET}/7 fun criteria! Closest: {diag_str}"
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
        (
            r
            for r in ordered_legal
            if fc.passes_damage_floor(r["metrics"].boss_dps, r["metrics"].clear_dps, ref)
            and fc.compute_fun_comfort_score(r["metrics"], ref)["passes_fun_gate"] >= 0.5
        ),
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
            "qualifying_candidates_count": len(all_qualifying),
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
