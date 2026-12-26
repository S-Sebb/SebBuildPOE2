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
import functools
import itertools
import multiprocessing as _mp
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from typing import Any

from sebbuild_poe2.core import fun_comfort as fc
from sebbuild_poe2.core import gear_search as _core_gs
from sebbuild_poe2.core import gem_meta as _core_gm
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import scoring as _core_scoring
from sebbuild_poe2.core import skill_search as _core_sks
from sebbuild_poe2.core import tree_opt_helpers as toh
from sebbuild_poe2.core.parallel import default_max_workers, make_process_pool


def _in_worker_process() -> bool:
    """Return True when already executing inside a worker process (prevents nested ProcessPool oversubscription)."""
    return _mp.current_process().name != "MainProcess"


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
        "whirling_blades",
        "blade_vortex",
        "coming_calamity_triherald",
        "fidelio_curtain_call",
        "midnight_zenith",
        "gloomform_shadow_illusion",
        "dreamers_path",
        "hollow_form",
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


def extract_expedition_clear_dps(res: Mapping[str, Any] | None) -> float:
    """Return measured Expedition Clearing DPS (tough non-boss Runic waves) from a Monk result."""
    if not res:
        return 0.0
    cl = res.get("clearing")
    if isinstance(cl, Mapping) and cl.get("expedition_clear_dps") is not None:
        return float(cl["expedition_clear_dps"])
    val = res.get("expedition_clear_dps")
    if val is not None:
        return float(val)
    return extract_clear_dps(res)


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

    pack_swings = cl.get("clear_swings_per_pack")
    if pack_swings is None:
        pack_swings = res.get("clear_avg_swings_per_pack", 12.0)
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
        if src in ("volatile_shades", "coea_comet", "coc_comet"):
            # Gated below by measured damage/clear contribution floors.
            continue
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
    vol_std_procs = int(res.get("volatile_shades_std_procs", diag.get("volatile_shades_std_procs", 0)) or 0)
    vol_spread_procs = int(res.get("volatile_shades_spread_procs", diag.get("volatile_shades_spread_procs", 0)) or 0)
    vol_clear_share = float(
        res.get("volatile_shades_clear_share_pct", diag.get("volatile_shades_clear_share_pct", 0.0)) or 0.0
    )
    if (
        vol_procs >= v7sim.VOLATILE_SHADES_MIN_CLEAR_PROCS
        and vol_std_procs >= 1
        and vol_spread_procs >= 1
        and vol_clear_share >= v7sim.VOLATILE_SHADES_MIN_CLEAR_SHARE_PCT
    ):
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
    meta_boss_dps = float(res.get("meta_comet_boss_dps", diag.get("meta_comet_boss_dps", 0.0)) or 0.0)
    meta_boss_share_raw = res.get("meta_comet_boss_share_pct", diag.get("meta_comet_boss_share_pct"))
    meta_boss_share_pct = (
        float(meta_boss_share_raw)
        if meta_boss_share_raw is not None
        else ((100.0 * meta_boss_dps / boss_dps) if (meta_boss_dps > 0.0 and boss_dps > 0.0) else 0.0)
    )
    meta_clear_procs = float(res.get("meta_comet_clear_procs", diag.get("meta_comet_clear_procs", 0.0)) or 0.0)
    meta_clear_share_pct = float(
        res.get("meta_comet_clear_share_pct", diag.get("meta_comet_clear_share_pct", 0.0)) or 0.0
    )
    meta_comet_clear_ok = bool(
        meta_mode in ("coea_comet", "coc_comet")
        and meta_clear_procs >= v7sim.META_COMET_MIN_CLEAR_PROCS
        and meta_clear_share_pct >= v7sim.META_COMET_MIN_CLEAR_SHARE_PCT
    )
    meta_comet_verified = bool(
        meta_mode in ("coea_comet", "coc_comet")
        and meta_trig_s > 0.0
        and (meta_boss_share_pct >= v7sim.META_COMET_MIN_BOSS_SHARE_PCT or meta_comet_clear_ok)
    )
    if meta_comet_verified:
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
    blink_sup_mode = (
        str(res.get("blink_support_mode", diag.get("blink_support_mode", "none")) or "none").strip().lower()
    )
    if has_blink and blink_sup_mode == "uhtred":
        other_fun_set.add("uhtred_3charge_blink")

    body_mode = str(res.get("body_mode", diag.get("body_mode", "rare_garb")) or "rare_garb").strip().lower()
    helm_mode = str(res.get("helm_mode", res.get("helm_mode_override", "rare_tiara")) or "rare_tiara").strip().lower()
    am_mode_fc = str(res.get("amulet_mode", "") or "").strip().lower()
    csm_fc = str(res.get("clear_skill_mode", cl.get("clear_skill_mode", "")) or "").strip().lower()
    flat_cd_s = float(res.get("flat_skill_cd_s", 0.0) or 0.0)
    if body_mode == "temporalis" and ((has_blink and blink_cd_s <= 1.2) or abs(flat_cd_s) >= 1.0):
        other_fun_set.add("temporalis_fast_cd")

    # P0/P1 deep skills & public-meta uniques (strictly verified active sources; ZERO invisible buffs!)
    if body_mode == "coming_calamity" and herald_active_and_verified:
        visual_set.add("coming_calamity_triherald")
        auto_set.add("coming_calamity_triherald")
        other_fun_set.add("coming_calamity_triherald")
    if helm_mode == "fidelio" or "fidelio_curtain_call" in raw_sources:
        visual_set.add("fidelio_curtain_call")
        auto_set.add("fidelio_curtain_call")
        other_fun_set.add("fidelio_curtain_call")
    if am_mode_fc == "eventide_petals" or "midnight_zenith" in raw_sources:
        visual_set.add("midnight_zenith")
        auto_set.add("midnight_zenith")
        other_fun_set.add("midnight_zenith")
    if body_mode == "gloomform" or "gloomform_shadow_illusion" in raw_sources:
        visual_set.add("gloomform_shadow_illusion")
        auto_set.add("gloomform_shadow_illusion")
        other_fun_set.add("gloomform_shadow_illusion")
    dreamers_path_on = bool(
        "dreamers_path" in raw_sources
        or "41076" in {str(x) for x in (res.get("asc_nodes") or ())}
        or (res.get("asc_overrides") or {}).get("chayula_shared_teachings")
    )
    if dreamers_path_on:
        visual_set.add("dreamers_path")
        other_fun_set.add("dreamers_path_swap")
    if "hollow_form" in raw_sources or bool(res.get("use_hollow_form", False)):
        visual_set.add("hollow_form")
        other_fun_set.add("hollow_form_clones")
    if csm_fc == "whirling_blades" or "whirling_blades" in raw_sources:
        visual_set.add("whirling_blades")
    if "blade_vortex" in raw_sources:
        visual_set.add("blade_vortex")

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
            or (
                clear_dps > 0.0
                and csm in ("blade_of_night", "shadow_assault", "whirling_blades")
                and clear_active_buttons >= 2
            )
        )

    atk_travel_raw = res.get("attack_travel_distance_m", diag.get("attack_travel_distance_m"))
    if atk_travel_raw is not None:
        attack_travel_distance_m = float(atk_travel_raw)
    else:
        csm = str(res.get("clear_skill_mode", cl.get("clear_skill_mode", "")) or "").strip().lower()
        attack_travel_distance_m = (
            7.8
            if (has_teleport_attack and csm == "blade_of_night")
            else (6.0 if (has_teleport_attack and csm == "whirling_blades") else (6.8 if has_teleport_attack else 0.0))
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
        or meta_comet_clear_ok
        or bool(
            set(verified_visuals)
            & {
                "grasp_of_darkness",
                "trampletoe",
                "legacy_of_trampletoe",
                "volatile_shades",
                "frozen_spite",
                "elemental_expression",
            }
        )
    )

    batwing_cd_raw = res.get("batwing_brume_cd_s", diag.get("batwing_brume_cd_s"))
    # Strictly non-Blink travel skills so Blink is scored cleanly once via `has_blink` / `blink_cd_s`.
    has_fast_travel_skill = bool(batwing_on or dreamers_path_on)
    if dreamers_path_on:
        # Shared Teachings (41076) Dreamer's Path: 1.0s instant Chaos teleport swap (`Skills/other.lua`).
        travel_skill_cd_s = 1.0
        travel_skill_distance_m = 12.0 if batwing_on else 10.0
    elif batwing_on and batwing_cd_raw is not None:
        travel_skill_cd_s = float(batwing_cd_raw)
        travel_skill_distance_m = 12.0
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
        expedition_clear_dps=extract_expedition_clear_dps(res),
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
    # Lead me through Grace (8143: "Cannot gain Spirit from Equipment") renders Solar Amulet's +61 Spirit dead.
    _out_asc_nodes = {str(n) for n in (out.get("asc_nodes") or ())}
    _out_has_grace = (
        ("8143" in _out_asc_nodes) if _out_asc_nodes else bool((out.get("asc_overrides") or {}).get("use_grace"))
    )
    if _out_has_grace and str(out.get("amulet_mode") or "").strip().lower() == "solar":
        out["amulet_mode"] = "amber"
        out["use_solar_amulet"] = False
        out["use_solar"] = False
    if _out_has_grace and str(out.get("body_mode_override") or "").strip().lower() == "rare_garb_spirit":
        out["body_mode_override"] = "rare_garb"
    if "herald_mode" in patch:
        new_hm = str(out.get("herald_mode") or "none").strip().lower()
        us = dict(out.get("utility_supports") or {})
        if new_hm == "none":
            us.pop("herald_supports", None)
        elif new_hm != prev_hm or not us.get("herald_supports"):
            # Reset to safe universal ["Magnified Area II"] on herald switch (never carry Lightning/Cold Attunement
            # or Elemental Focus onto Herald of Ash / Blood!).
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
        # Original Sin sets enemy Chaos Resistance in Presence to 0% -> Despair has ZERO effect and wastes mana/time!
        out["ring_polcirkeln"] = False
        out["ring_blackflame"] = False
        out["use_despair"] = False
        if out.get("use_blasphemy_curse") and str(out.get("blasphemy_curse") or "").strip().lower() == "despair":
            out["use_blasphemy_curse"] = False
            out["blasphemy_curse"] = None
    elif out.get("ring_blackflame"):
        out["ring_original_sin"] = False
        out["ring_polcirkeln"] = False
    elif out.get("ring_polcirkeln"):
        out["ring_original_sin"] = False
        out["ring_blackflame"] = False
    if _out_asc_nodes:
        if "50098" not in _out_asc_nodes:
            out.pop("itb_supports", None)
        if "34567" not in _out_asc_nodes:
            out.pop("archon_supports", None)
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
    # 2. Downgrade one 3+ mod standard_rare jewel by dropping 1 non-ES/non-Life/non-MS mod (~1.03D saved).
    jws = list(rec.get("jewel_loadout") or ())
    _def_keys = {"inc_es", "inc_life", "inc_evasion", "max_es", "max_life", "all_res", "chaos_res", "inc_ms"}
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
    report_rejected = bool(task.get("report_rejected", False))
    cand_all_nodes = {str(n) for n in (rec.get("nodes") or rec.get("jewel_base_nodes") or ())} | {
        str(n) for n in (rec.get("disconnected_nodes") or ())
    }
    if not opt.v10.MONK_GRAPH.satisfies_unlock_constraints(cand_all_nodes):
        return None
    if task.get("tree_audit") and opt.has_attribute_node_bloat(
        [str(n) for n in (rec.get("jewel_base_nodes") or rec.get("nodes") or ())]
    ):
        # Passive-swap moves are Attribute-bloat audited here (in parallel) instead of in the parent.
        return None

    def _rejected(r_rej: Mapping[str, Any], kind: str = "budget") -> dict[str, Any] | None:
        # Raw (illegal) damage of a rejected move, so the joint ascent can pair it with a repairing move.
        if not report_rejected:
            return None
        return {
            "rejected": True,
            "origin": origin,
            "sig": sig,
            "boss": extract_boss_dps(r_rej),
            "clear": extract_clear_dps(r_rej),
            "exp_clear": extract_expedition_clear_dps(r_rej),
            "kind": kind,
        }

    try:
        res = opt._eval_endgame_record_on_tmap(rec, tier, travel_map=None, detailed=True, skip_diagnostics=True)
    except (AssertionError, KeyError, RuntimeError, TypeError, ValueError):
        return None
    if res is None:
        return None
    if not opt.passes_endgame_acceptance(res, tier):
        sust_rej = res.get("sustain") or {}
        mana_fail = not sust_rej.get("sustain_ok", False) or int(sust_rej.get("oom_events", 1)) != 0
        return _rejected(res, "sustain" if mana_fail else "other")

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
                cur_aud = aud
                trimmed_ok = False
                for _ in range(5):
                    nxt_rec = _trim_late_budget_step(cur_rec)
                    if nxt_rec is None:
                        break
                    try:
                        nxt_aud = _inv_b.audit_stage_budget_from_record("late", nxt_rec, res_stage=res)
                    except (AssertionError, KeyError, RuntimeError, TypeError, ValueError):
                        break
                    cur_rec, cur_aud = nxt_rec, nxt_aud
                    if cur_aud.get("passes_whole_build_budget_gate"):
                        trimmed_ok = True
                        break
                if trimmed_ok:
                    try:
                        nxt_res = opt._eval_endgame_record_on_tmap(
                            cur_rec, tier, travel_map=None, detailed=True, skip_diagnostics=True
                        )
                    except (AssertionError, KeyError, RuntimeError, TypeError, ValueError):
                        nxt_res = None
                    if nxt_res is not None and opt.passes_endgame_acceptance(nxt_res, tier):
                        try:
                            fin_aud = _inv_b.audit_stage_budget_from_record("late", cur_rec, res_stage=nxt_res)
                        except (AssertionError, KeyError, RuntimeError, TypeError, ValueError):
                            fin_aud = None
                        if fin_aud is not None and fin_aud.get("passes_whole_build_budget_gate"):
                            rec, res, aud = cur_rec, nxt_res, fin_aud
                            sig = opt._endgame_loadout_dedup_key(rec, tier)
        if not aud.get("passes_whole_build_budget_gate"):
            return _rejected(res)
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
        "use_ghost_dance": bool(res.get("use_ghost_dance", False)),
        "shroud_raw_lv": int(res.get("shroud_raw_lv") or rec.get("shroud_gem_lv_cap") or 1),
        "pool": int(defs.get("pool") or 0),
        "phys_mh_static": int(defs.get("phys_mh_static") or defs.get("pool") or 0),
        "pob_default_total_ehp_est": float(defs.get("pob_default_total_ehp_est") or 0.0),
        "move_speed_pct": float(off.get("move_speed_pct", cl.get("move_speed_pct", 0.0))),
        "shades_total": int(off.get("shades_total") or 3),
        "clear_avg_swings_per_pack": float(
            cl["clear_swings_per_pack"]
            if cl.get("clear_swings_per_pack") is not None
            else res.get("clear_avg_swings_per_pack", 12.0)
        ),
        "min_mana_pct": float(sust.get("min_mana_pct") or 0.0),
        "clear_min_mana_pct": float(sust.get("clear_min_mana_pct") or 0.0),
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
    rejected_out: list[dict[str, Any]] | None = None,
    sig_out: list[tuple[str, str]] | None = None,
    allowed_ascendancies: frozenset[str] | None = None,
) -> list[dict[str, Any]]:
    """Deduplicate and evaluate a batch of ``(origin, rec)`` pairs in parallel.

    When ``rejected_out`` is given, raw boss/clear DPS of candidates failing acceptance/budget are appended to it.
    When ``sig_out`` is given, ``(origin, sig)`` of EVERY candidate (incl. already-seen duplicates) is appended to it.
    """
    from sebbuild_poe2.invoker import optimizer as opt

    tasks: list[dict[str, Any]] = []
    task_ascs: list[str] = []
    for origin, rec in candidates:
        if allowed_ascendancies is not None and extract_ascendancy(rec) not in allowed_ascendancies:
            continue
        sig = opt._endgame_loadout_dedup_key(rec, tier)
        if sig_out is not None:
            sig_out.append((origin, sig))
        if sig in seen_sigs:
            continue
        seen_sigs.add(sig)
        tree_audit = bool(rec.get(_TREE_AUDIT_KEY))
        if tree_audit:
            rec = {k: v for k, v in rec.items() if k != _TREE_AUDIT_KEY}
        # Strip heavy diagnostic/output sub-dicts before pickling to forked workers (3x less IPC overhead).
        rec = {
            k: v
            for k, v in rec.items()
            if k
            not in (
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
            )
        }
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
                "report_rejected": rejected_out is not None,
                "tree_audit": tree_audit,
            }
        )
    if not tasks:
        return []
    chunk = max(1, min(32, len(tasks) // 192))
    if executor is not None and len(tasks) > 1:
        rows = list(executor.map(_compact_eval_worker, tasks, chunksize=chunk))
    else:
        n_w = 1 if _in_worker_process() else default_max_workers(workers)
        if n_w > 1 and len(tasks) > 1:
            with make_process_pool(min(n_w, len(tasks))) as ex:
                rows = list(ex.map(_compact_eval_worker, tasks, chunksize=chunk))
        else:
            rows = [_compact_eval_worker(t) for t in tasks]
    accepted: list[dict[str, Any]] = []
    for asc_cls, r in zip(task_ascs, rows, strict=True):
        if r is not None and r.get("rejected"):
            if rejected_out is not None:
                rejected_out.append(r)
            if class_stats is not None:
                class_stats[asc_cls]["rejected"] += 1
        elif r is not None:
            accepted.append(r)
            if class_stats is not None:
                class_stats[asc_cls]["accepted"] += 1
        elif class_stats is not None:
            class_stats[asc_cls]["rejected"] += 1
    return accepted


def _build_chayula_decay_tree(base_rec: Mapping[str, Any]) -> list[str] | None:
    """Build a connected, bloat-free Chaos/Decay/Crit passive tree for Acolyte of Chayula.

    Starts from ``base_rec``'s legal Monk tree, routes to the PoE2 1.0 Decay & Chaos clusters
    (`Necrolyte 14799`, `Withering Disintegration 59451`, `Apostle of Decay 2226`, Decay small nodes,
    `Lingering Horror 56063`, `Event Horizon 52191`), and swaps out an equal count of Elemental-only
    leaf nodes while preserving jewel sockets, ES, Crit, connectivity, and zero Attribute bloat.
    """
    from sebbuild_poe2.invoker import optimizer as opt

    v10 = opt.v10
    base_nodes = {str(n) for n in (base_rec.get("jewel_base_nodes") or base_rec.get("nodes") or ())}
    if not base_nodes:
        return None
    disc = {str(n) for n in (base_rec.get("disconnected_nodes") or ())}
    working = set(base_nodes)
    working_full = working | {v10.START_ID}
    added: list[str] = []

    decay_targets = (
        "42064",
        "56176",
        "33104",
        "14799",
        "53756",
        "8480",
        "21377",
        "59451",
        "3437",
        "45922",
        "2226",
        "46643",
        "56063",
        "52191",
    )
    for t_nid in decay_targets:
        if t_nid in working or t_nid in disc or t_nid not in v10.RAW_NODES:
            continue
        q: list[tuple[str, list[str]]] = [(n, [n]) for n in sorted(working_full, key=int)]
        vis = set(working_full)
        t_path: list[str] | None = None
        head = 0
        while head < len(q):
            cur, path = q[head]
            head += 1
            if cur == t_nid:
                t_path = path[1:]
                break
            if len(path) >= 8:
                continue
            for nb in v10.ADJ.get(cur, ()):
                nb_s = str(nb)
                if nb_s in vis or nb_s in disc:
                    continue
                nd = v10.RAW_NODES.get(nb_s) or {}
                if nd.get("ascendancyName") or nd.get("isMastery") or nd.get("isKeystone"):
                    continue
                vis.add(nb_s)
                q.append((nb_s, [*path, nb_s]))
        if t_path and len(added) + len(t_path) <= 22:
            for n in t_path:
                if n not in working:
                    added.append(n)
                    working.add(n)
                    working_full.add(n)
    if not added:
        return None

    protected = set(added) | set(v10.JEWEL_NODES) | {v10.START_ID}
    # Prune an equal number of Elemental/Cold-focused or low-priority leaves while keeping connectivity.
    for _ in range(len(added)):
        leaves = [
            n
            for n in sorted(working, key=int)
            if n not in protected and sum(1 for nb in v10.ADJ.get(n, ()) if str(nb) in working_full) <= 1
        ]
        if not leaves:
            leaves = [
                n
                for n in sorted(working, key=int)
                if n not in protected and _connected_from_root(working - {n}, v10.START_ID, v10.ADJ)
            ]
        if not leaves:
            return None

        def _prune_key(nid: str) -> tuple[int, int, int, int]:
            st = v7sim.V7_NODE_STATS.get(nid, {})
            is_chaos_decay = (
                1 if (st.get("inc_decay") or st.get("inc_chaos") or st.get("necrolyte_decay_spread")) else 0
            )
            is_es_crit = 1 if (st.get("es_pct") or st.get("inc_crit") or st.get("inc_cdb")) else 0
            is_ele_only = (
                1 if (st.get("inc_ele") or st.get("inc_cold") or st.get("inc_light")) and not is_es_crit else 0
            )
            is_not = 1 if (v10.RAW_NODES.get(nid) or {}).get("isNotable") else 0
            return (is_chaos_decay, -is_ele_only, is_es_crit, is_not)

        leaves.sort(key=_prune_key)
        drop_n = leaves[0]
        working.remove(drop_n)
        working_full.remove(drop_n)

    ordered = sorted(working, key=int)
    if not _connected_from_root(working, v10.START_ID, v10.ADJ):
        return None
    for _ in range(12):
        dead, cyc, emp = opt.audit_attribute_node_bloat(ordered)
        bloat_nodes = [n for n in (*dead, *cyc, *emp) if n in working and n not in set(v10.JEWEL_NODES)]
        if not bloat_nodes:
            break
        dropped_nids: set[str] = set()
        for bn in bloat_nodes:
            if bn not in working:
                continue
            rem = working - {bn}
            # Find nodes still reachable from START_ID without bn
            seen_r = {v10.START_ID}
            stk_r = [v10.START_ID]
            while stk_r:
                cur_r = stk_r.pop()
                for nb_r in v10.ADJ.get(cur_r, ()):
                    nbs_r = str(nb_r)
                    if nbs_r in rem and nbs_r not in seen_r:
                        seen_r.add(nbs_r)
                        stk_r.append(nbs_r)
            lost = (working - seen_r) | {bn}
            if not (lost & set(v10.JEWEL_NODES)) and "59451" not in lost and len(lost) <= 8:
                working -= lost
                working_full -= lost
                dropped_nids = lost
                break
        if not dropped_nids:
            break
        # Refill exact count of non-attribute adjacent nodes (preferring ES/Chaos/Crit/Attack Speed)
        for _rf in range(len(dropped_nids)):
            refills = sorted(
                {
                    str(nb)
                    for u in working_full
                    for nb in v10.ADJ.get(u, ())
                    if str(nb) not in working
                    and str(nb) not in disc
                    and str(nb) != v10.START_ID
                    and str(nb) not in v10.ATTR_NODES
                    and not (v10.RAW_NODES.get(str(nb)) or {}).get("ascendancyName")
                    and not (v10.RAW_NODES.get(str(nb)) or {}).get("isMastery")
                    and not (v10.RAW_NODES.get(str(nb)) or {}).get("isKeystone")
                },
                key=lambda x: (
                    -(
                        float(v7sim.V7_NODE_STATS.get(x, {}).get("es_pct", 0.0))
                        + float(v7sim.V7_NODE_STATS.get(x, {}).get("inc_chaos", 0.0))
                        + float(v7sim.V7_NODE_STATS.get(x, {}).get("crit_multi", 0.0))
                        + float(v7sim.V7_NODE_STATS.get(x, {}).get("crit_chance_inc", 0.0))
                        + 2.0 * float(v7sim.V7_NODE_STATS.get(x, {}).get("attack_speed", 0.0))
                    ),
                    int(x),
                ),
            )
            if not refills:
                return None
            rn = refills[0]
            working.add(rn)
            working_full.add(rn)
        ordered = sorted(working, key=int)
    dead, cyc, emp = opt.audit_attribute_node_bloat(ordered)
    if dead or cyc or emp:
        return None
    return ordered


def _build_chayula_chaos_tree(
    base_rec: Mapping[str, Any], *, hybrid_ele: bool = False, allow_withering_disint: bool = True
) -> list[str] | None:
    """Build a connected, bloat-free Chaos-Hit / Wither / Crit / ES tree for Acolyte of Chayula.

    Routes cleanly to `Withering Disintegration` (`59451`: Withered grants +5% inc Chaos Hit Damage Taken per stack,
    up to 1.50x at 10 stacks) and nearby Chaos Hit notables (`Lingering Horror 56063`, `Event Horizon 52191`,
    `Distant Dreamer 52245`; plus `Spaghettification 34473`, `Spiral into Insanity 2138`, `Pure Chaos 55149`,
    `Void 3492` for Pure-Chaos `Original Sin`), swapping out dead Elemental-only leaves while keeping ES, Crit,
    Jewel sockets, connectivity, and zero Attribute bloat.
    """
    from sebbuild_poe2.invoker import optimizer as opt

    v10 = opt.v10
    base_nodes = {str(n) for n in (base_rec.get("jewel_base_nodes") or base_rec.get("nodes") or ())}
    if not base_nodes:
        return None
    disc = {str(n) for n in (base_rec.get("disconnected_nodes") or ())}
    working = set(base_nodes)
    working_full = working | {v10.START_ID}
    added: list[str] = []

    chaos_targets = (
        (("59451",) if allow_withering_disint else ()) + ("56063", "52191", "52245", "2138")
        if hybrid_ele
        else (("59451",) if allow_withering_disint else ())
        + ("56063", "52191", "52245", "2138", "34473", "55149", "3492")
    )
    max_add = 18 if hybrid_ele else 26
    for t_nid in chaos_targets:
        if t_nid in working or t_nid in disc or t_nid not in v10.RAW_NODES:
            continue
        q: list[tuple[str, list[str]]] = [(n, [n]) for n in sorted(working_full, key=int)]
        vis = set(working_full)
        t_path: list[str] | None = None
        head = 0
        while head < len(q):
            cur, path = q[head]
            head += 1
            if cur == t_nid:
                t_path = path[1:]
                break
            if len(path) >= 14:
                continue
            for nb in v10.ADJ.get(cur, ()):
                nb_s = str(nb)
                if nb_s in vis or nb_s in disc:
                    continue
                nd = v10.RAW_NODES.get(nb_s) or {}
                if nd.get("ascendancyName") or nd.get("isMastery"):
                    continue
                if nd.get("isKeystone") and nb_s != t_nid:
                    continue
                vis.add(nb_s)
                q.append((nb_s, [*path, nb_s]))
        if t_path and len(added) + len(t_path) <= max_add:
            for n in t_path:
                if n not in working:
                    added.append(n)
                    working.add(n)
                    working_full.add(n)
    # Add up to 3 adjacent ES nodes (>=10% ES or Body/Helm ES) so non-Grace Original Sin Chayula clears
    # POOL_FLOORS cleanly on BOTH Late (>=6800) and Chase (>=7000) without over-pruning DPS/AoE nodes.
    if not hybrid_ele:

        def _es_val(nid_e: str) -> float:
            st_e = v7sim.V7_NODE_STATS.get(nid_e, {})
            return (
                float(st_e.get("es_pct", 0.0))
                + 0.4 * float(st_e.get("body_es_inc", 0.0))
                + 0.4 * float(st_e.get("helm_es_inc", 0.0))
            )

        for _ in range(3):
            adj_es_c = sorted(
                {
                    str(nb)
                    for u in working_full
                    for nb in v10.ADJ.get(u, ())
                    if str(nb) not in working
                    and str(nb) not in disc
                    and str(nb) != v10.START_ID
                    and not (v10.RAW_NODES.get(str(nb)) or {}).get("ascendancyName")
                    and not (v10.RAW_NODES.get(str(nb)) or {}).get("isKeystone")
                    and _es_val(str(nb)) >= 10.0
                },
                key=lambda x: (-_es_val(x), int(x)),
            )
            if not adj_es_c:
                break
            es_n = adj_es_c[0]
            added.append(es_n)
            working.add(es_n)
            working_full.add(es_n)
    if not added:
        return None

    protected = set(added) | set(v10.JEWEL_NODES) | {v10.START_ID}
    for _ in range(len(added)):
        leaves = [
            n
            for n in sorted(working, key=int)
            if n not in protected and sum(1 for nb in v10.ADJ.get(n, ()) if str(nb) in working_full) <= 1
        ]
        if not leaves:
            leaves = [
                n
                for n in sorted(working, key=int)
                if n not in protected and _connected_from_root(working - {n}, v10.START_ID, v10.ADJ)
            ]
        if not leaves:
            return None

        def _prune_key(nid: str) -> tuple[int, int, int, int, int]:
            st = v7sim.V7_NODE_STATS.get(nid, {})
            is_core = (
                1
                if (
                    st.get("shade_limit")
                    or st.get("max_dark")
                    or st.get("inc_chaos")
                    or st.get("extra_chaos")
                    or st.get("extra_phys_chaos")
                    or st.get("spirit_res_eff")
                    or nid in ("59451", "52971")
                )
                else 0
            )
            is_def = (
                1
                if (
                    st.get("es_pct")
                    or st.get("life_pct")
                    or st.get("es_flat")
                    or st.get("body_es_inc")
                    or st.get("helm_es_inc")
                    or st.get("spectral_ward")
                    or st.get("subterfuge_mask")
                )
                else 0
            )
            is_high_off = (
                1
                if (
                    st.get("crit_chance_inc")
                    or st.get("crit_multi")
                    or st.get("attack_speed")
                    or st.get("skill_speed")
                    or st.get("inc_dmg_crit_8s")
                    or st.get("mana_regen_pct")
                    or st.get("mana_pct")
                    or st.get("cost_efficiency")
                    or st.get("mana_cost_eff")
                )
                else 0
            )
            is_ele_only = (
                1
                if (
                    st.get("inc_ele")
                    or st.get("inc_cold")
                    or st.get("inc_light")
                    or st.get("inc_ele_chilled_rec")
                    or st.get("inc_ele_shocked_rec")
                    or st.get("pen_ele")
                    or st.get("pen_cold")
                    or st.get("pen_light")
                    or st.get("freeze_buildup_inc")
                    or st.get("chill_mag")
                    or st.get("shock_chance_inc")
                    or st.get("ailment_chance_inc")
                )
                and not is_def
                and not is_high_off
                and not is_core
                else 0
            )
            is_not = 1 if (v10.RAW_NODES.get(nid) or {}).get("isNotable") else 0
            return (is_core, is_def, -is_ele_only if not hybrid_ele else 0, is_high_off, is_not)

        leaves.sort(key=_prune_key)
        drop_n = leaves[0]
        working.remove(drop_n)
        working_full.remove(drop_n)

    ordered = sorted(working, key=int)
    if not _connected_from_root(working, v10.START_ID, v10.ADJ):
        return None
    for _ in range(12):
        dead, cyc, emp = opt.audit_attribute_node_bloat(ordered)
        bloat_nodes = [n for n in (*dead, *cyc, *emp) if n in working and n not in set(v10.JEWEL_NODES)]
        if not bloat_nodes:
            break
        dropped_nids: set[str] = set()
        for bn in bloat_nodes:
            if bn not in working:
                continue
            rem = working - {bn}
            # Find nodes still reachable from START_ID without bn
            seen_r = {v10.START_ID}
            stk_r = [v10.START_ID]
            while stk_r:
                cur_r = stk_r.pop()
                for nb_r in v10.ADJ.get(cur_r, ()):
                    nbs_r = str(nb_r)
                    if nbs_r in rem and nbs_r not in seen_r:
                        seen_r.add(nbs_r)
                        stk_r.append(nbs_r)
            lost = (working - seen_r) | {bn}
            if not (lost & set(v10.JEWEL_NODES)) and "59451" not in lost and len(lost) <= 8:
                working -= lost
                working_full -= lost
                dropped_nids = lost
                break
        if not dropped_nids:
            break
        # Refill exact count of non-attribute adjacent nodes (preferring ES/Chaos/Crit/Attack Speed)
        for _rf in range(len(dropped_nids)):
            refills = sorted(
                {
                    str(nb)
                    for u in working_full
                    for nb in v10.ADJ.get(u, ())
                    if str(nb) not in working
                    and str(nb) not in disc
                    and str(nb) != v10.START_ID
                    and str(nb) not in v10.ATTR_NODES
                    and not (v10.RAW_NODES.get(str(nb)) or {}).get("ascendancyName")
                    and not (v10.RAW_NODES.get(str(nb)) or {}).get("isMastery")
                    and not (v10.RAW_NODES.get(str(nb)) or {}).get("isKeystone")
                },
                key=lambda x: (
                    -(
                        float(v7sim.V7_NODE_STATS.get(x, {}).get("es_pct", 0.0))
                        + float(v7sim.V7_NODE_STATS.get(x, {}).get("inc_chaos", 0.0))
                        + float(v7sim.V7_NODE_STATS.get(x, {}).get("crit_multi", 0.0))
                        + float(v7sim.V7_NODE_STATS.get(x, {}).get("crit_chance_inc", 0.0))
                        + 2.0 * float(v7sim.V7_NODE_STATS.get(x, {}).get("attack_speed", 0.0))
                    ),
                    int(x),
                ),
            )
            if not refills:
                return None
            rn = refills[0]
            working.add(rn)
            working_full.add(rn)
        ordered = sorted(working, key=int)
    dead, cyc, emp = opt.audit_attribute_node_bloat(ordered)
    if dead or cyc or emp:
        return None
    return ordered


def _generate_deep_skill_archetype_seeds(
    tier: str,
    base_rec: dict[str, Any],
    all_ascs: Sequence[dict[str, Any]],
) -> list[tuple[str, dict[str, Any]]]:
    """Generate focused P0/P1 Monk deep-skill, ascendancy, and public-meta unique seeds."""
    from sebbuild_poe2.invoker import optimizer as opt

    out: list[tuple[str, dict[str, Any]]] = []
    asc_by_key = {str(a["key"]): a for a in all_ascs}

    def _with_asc(rec: dict[str, Any], asc_d: dict[str, Any]) -> dict[str, Any]:
        tr = copy.deepcopy(rec)
        asc_cls = str(asc_d.get("ascendancy") or v7sim.infer_ascendancy_from_nodes(asc_d.get("asc_nodes")))
        opt.apply_ascendancy_to_record(
            tr, asc_d["key"], asc_d["asc_overrides"], asc_nodes=asc_d.get("asc_nodes"), ascendancy=asc_cls
        )
        tr.pop("travel_map", None)
        return tr

    # 1. P0 #1 — Invoker native triple_ele + Elemental Conflux + Perma-Eclipse seeds
    #    Always build native triple_ele Invoker bases even when `base_rec` is Phys/Chaos Chayula so
    #    Invoker vs Acolyte of Chayula competition is 100% symmetric regardless of `primary_rec`!
    _inv_ele_sa = [
        "Efficiency II",
        "Ice Bite II",
        "Elemental Armament II",
        "Overabundance II",
        "Concentrated Area",
    ]
    _inv_ele_bon = [
        "Magnified Area II",
        "Efficiency II",
        "Elemental Armament II",
        "Close Combat II",
        "Elemental Focus",
    ]
    inv_seed_bases: list[tuple[str, dict[str, Any]]] = []
    if extract_ascendancy(base_rec) == "invoker":
        inv_seed_bases.append(("base", base_rec))
    for _inv_lbl, _inv_key in (
        ("bliz_sun_th_unb", "asc_blizzard_sunder_thunder_unbound"),
        ("grace_sun_th_unb", "asc_grace_sunder_thunder_unbound"),
        ("ee_grace_sun_th", "asc_ee_grace_sunder_thunder"),
        ("ee_sun_th_unb", "asc_ee_sunder_thunder_unbound"),
        ("bliz_ee_sun_unb", "asc_blizzard_ee_sunder_unbound"),
    ):
        _a_inv = asc_by_key.get(_inv_key)
        if _a_inv is None:
            continue
        _inv_uses_grace = bool((_a_inv.get("asc_overrides") or {}).get("use_grace"))
        _inv_has_ee = bool((_a_inv.get("asc_overrides") or {}).get("use_ee"))
        _inv_tr = _apply_patch(
            _with_asc(base_rec, _a_inv),
            {
                "weapon_style": "triple_ele",
                "amulet_mode": "amber" if _inv_uses_grace else "solar",
                "body_mode_override": "rare_garb" if _inv_uses_grace else "rare_garb_spirit",
                **({"gear_suffix_profile": "helm_ruin+int_ring"} if not _inv_uses_grace else {}),
                "extra_spirit_buff": "elemental_conflux",
                "herald_mode": "ash" if _inv_uses_grace else "ice",
                **({"ee_support_profile": "ee_focus_cc2_eff_5link"} if _inv_has_ee else {}),
                "use_despair": False,
                "ring_original_sin": False,
                "ring_blackflame": False,
                "use_withering_presence": False,
                "withering_presence_prolonged": False,
                "itb_supports": [],
                "archon_supports": [],
                "use_blade_vortex": False,
                "use_ethereal_knives": False,
                "boss_skill_mode": "shadow_assault",
                "clear_skill_mode": "blade_of_night",
                "sa_supports_override": list(_inv_ele_sa),
                "supports_list": list(_inv_ele_sa),
                "supports": v7sim.canonical_sa_support_key(_inv_ele_sa, tier=tier),
                "bon_supports_override": list(_inv_ele_bon),
                "bon_supports": list(_inv_ele_bon),
            },
        )
        inv_seed_bases.append((_inv_lbl, _inv_tr))
        out.append((f"p0_invoker_native_{_inv_lbl}_bon", _inv_tr))
        out.append(
            (
                f"p0_invoker_native_{_inv_lbl}_sa",
                _apply_patch(_inv_tr, {"clear_skill_mode": "shadow_assault"}),
            )
        )
        out.append(
            (
                f"p0_invoker_native_{_inv_lbl}_perma_bon",
                _apply_patch(_inv_tr, {"use_wb_glory_battery": True, "clear_skill_mode": "blade_of_night"}),
            )
        )
        if not _inv_uses_grace:
            # Also seed non-Grace with rare_garb_spirit + Solar + Blink (222 Spirit fits Conflux + Herald + Blink!)
            out.append(
                (
                    f"p0_invoker_native_{_inv_lbl}_spirit_blink",
                    _apply_patch(
                        _inv_tr,
                        {
                            "body_mode_override": "rare_garb_spirit",
                            "amulet_mode": "solar",
                            "use_blink": True,
                            "blink_support_mode": "cdr2",
                            "use_wind_dancer": False,
                            "use_her_decl": False,
                        },
                    ),
                )
            )
            out.append(
                (
                    f"p0_invoker_native_{_inv_lbl}_garb_solar",
                    _apply_patch(_inv_tr, {"body_mode_override": "rare_garb", "herald_mode": "none"}),
                )
            )
    inv_primary = inv_seed_bases[0][1] if inv_seed_bases else base_rec
    # Lineage support head-to-head seeds: Breachlord's Rift (Late & Chase, Cold Freeze without Elemental Focus)
    # and Oisin's Oath (Chase-only Elemental Mana Leech paired with real % mana leech gear, zero free leech!).
    if tier in ("late", "chase"):
        _br_sa = [
            "Breachlord's Rift",
            "Efficiency II",
            "Concentrated Area",
            "Elemental Armament II",
            "Overabundance II",
        ]
        out.append(
            (
                "p0_invoker_breachlords_rift_sa",
                _apply_patch(
                    inv_primary,
                    {
                        "sa_supports_override": list(_br_sa),
                        "supports_list": list(_br_sa),
                        "supports": v7sim.canonical_sa_support_key(_br_sa, tier=tier),
                    },
                ),
            )
        )
    if tier == "chase":
        _oi_sa = ["Oisin's Oath", "Close Combat II", "Concentrated Area", "Elemental Armament II", "Overabundance II"]
        _oi_bon = ["Magnified Area II", "Elemental Armament II", "Close Combat II", "Rapid Attacks II", "Efficiency II"]
        for _oi_lbl, _oi_gp, _oi_lav in (
            ("oisin_ring_nolav", "mana_leech_ring", False),
            ("oisin_glove_nolav", "mana_leech_gloves", False),
            ("oisin_dual_nolav", "dual_leech_regen", False),
        ):
            out.append(
                (
                    f"p0_invoker_{_oi_lbl}",
                    _apply_patch(
                        inv_primary,
                        {
                            "gear_suffix_profile": _oi_gp,
                            "use_lavianga": _oi_lav,
                            "sa_supports_override": list(_oi_sa),
                            "supports_list": list(_oi_sa),
                            "supports": v7sim.canonical_sa_support_key(_oi_sa, tier=tier),
                            "bon_supports_override": list(_oi_bon),
                            "bon_supports": list(_oi_bon),
                        },
                    ),
                )
            )
    _pe_slot_free = {
        "use_blink": False,
        "use_wind_dancer": False,
        "use_ghost_dance": False,
        "use_blasphemy_curse": False,
        "blasphemy_curse": None,
        "shroud_gem_lv_cap": 1,
    }
    out.append(
        (
            "p0_invoker_perma_eclipse_bon",
            _apply_patch(
                inv_primary,
                {**_pe_slot_free, "use_wb_glory_battery": True, "clear_skill_mode": "blade_of_night"},
            ),
        )
    )
    out.append(
        (
            "p0_invoker_perma_eclipse_wb",
            _apply_patch(
                inv_primary,
                {**_pe_slot_free, "use_wb_glory_battery": True, "clear_skill_mode": "whirling_blades"},
            ),
        )
    )
    out.append(
        (
            "p0_invoker_perma_eclipse_wb_nomr",
            _apply_patch(
                inv_primary,
                {
                    **_pe_slot_free,
                    "use_mana_remnants": False,
                    "use_blasphemy_curse": False,
                    "blasphemy_curse": None,
                    "use_wb_glory_battery": True,
                    "clear_skill_mode": "whirling_blades",
                },
            ),
        )
    )
    out.append(
        (
            "p0_invoker_perma_eclipse_bv",
            _apply_patch(
                inv_primary,
                {
                    **_pe_slot_free,
                    "use_wb_glory_battery": True,
                    "use_blade_vortex": True,
                    "clear_skill_mode": "blade_of_night",
                },
            ),
        )
    )

    # 2. P0 #2 — Acolyte of Chayula (dedicated Pure-Chaos Original Sin + Withering Disintegration 59451,
    #    Hybrid Ele+Chaos Rakiata's Flow + Withering Disintegration, and Phys/Ele+Despair Chayula with
    #    Priority-1 GGPK supported Into the Breach, supported Archon of Chayula, and Withering Presence!)
    decay_tree = _build_chayula_decay_tree(base_rec)
    chaos_tree = _build_chayula_chaos_tree(base_rec, hybrid_ele=False)
    hybrid_wither_tree = _build_chayula_chaos_tree(base_rec, hybrid_ele=True)
    blackflame_tree = _build_chayula_chaos_tree(base_rec, hybrid_ele=True, allow_withering_disint=False)
    _itb_res_sups = ["Abundant Remnants II", "Harmonic Remnants II", "Remnant Resonance"]
    _itb_pot_sups = ["Abundant Remnants II", "Harmonic Remnants II", "Remnant Potency"]
    _arch_chaos_sups = [
        "Prolonged Duration II",
        "Concentrated Area",
        "Chaos Attunement",
        "Close Combat II",
        "Execute II",
    ]
    _arch_wither_sups = [
        "Prolonged Duration II",
        "Concentrated Area",
        "Chaos Attunement",
        "Close Combat II",
        "Withering Touch",
    ]
    _arch_hyb_sups = [
        "Prolonged Duration II",
        "Concentrated Area",
        "Chaos Attunement",
        "Elemental Armament II",
        "Withering Touch",
    ]
    _cha_ele_sa = (
        ["Rakiata's Flow", "Efficiency II", "Concentrated Area", "Elemental Armament II", "Overabundance II"]
        if tier == "chase"
        else ["Efficiency II", "Close Combat II", "Elemental Armament II", "Rapid Attacks II", "Overabundance II"]
    )
    _cha_ele_bon = [
        "Magnified Area II",
        "Efficiency II",
        "Elemental Armament II",
        "Close Combat II",
        "Rapid Attacks II",
    ]
    _cha_chaos_sa = (
        ["Rigwald's Ferocity", "Efficiency II", "Concentrated Area", "Overabundance II", "Chaos Attunement"]
        if tier == "chase"
        else ["Efficiency II", "Close Combat II", "Concentrated Area", "Overabundance II", "Chaos Attunement"]
    )
    _cha_chaos_sa_nodrain = (
        ["Rigwald's Ferocity", "Concentrated Area", "Overabundance II", "Chaos Attunement", "Execute II"]
        if tier == "chase"
        else ["Close Combat II", "Concentrated Area", "Overabundance II", "Chaos Attunement", "Execute II"]
    )
    _cha_chaos_sa_wt = (
        ["Rigwald's Ferocity", "Efficiency II", "Concentrated Area", "Chaos Attunement", "Withering Touch"]
        if tier == "chase"
        else ["Efficiency II", "Concentrated Area", "Overabundance II", "Chaos Attunement", "Withering Touch"]
    )
    _cha_chaos_bon = ["Magnified Area II", "Efficiency II", "Close Combat II", "Rapid Attacks II", "Chaos Attunement"]
    cha_targets = [
        ("dreamer_breach_lucid_archon", {"34817", "50098", "52395", "34567"}),
        ("gift_breach_lucid_archon", {"59759", "50098", "52395", "34567"}),
        ("dreamer_breach_lucid_threads", {"34817", "50098", "52395", "3781"}),
        ("archon_breach_lucid_threads", {"34567", "50098", "52395", "3781"}),
        ("sap_breach_lucid_threads", {"25781", "50098", "52395", "3781"}),
        ("dreamer_sap_breach_lucid", {"34817", "25781", "50098", "52395"}),
        ("decay_keeper_shared", {"34817", "59759", "18826", "41076"}),
    ]

    def _prep_late_non_grace_base(rec_ng: dict[str, Any]) -> dict[str, Any]:
        """Ensure Late non-Grace (Chayula / Martial Artist) seeds meet pool>=6800, sustain, and <=25D cleanly."""
        if tier != "late":
            return rec_ng
        out_ng = copy.deepcopy(rec_ng)
        out_ng["use_lavianga"] = True
        us_ng = dict(out_ng.get("utility_supports") or {})
        us_ng["shroud_resilient"] = False
        us_ng["shroud_deatheater"] = False
        us_ng["shroud_mag_area"] = False
        out_ng["utility_supports"] = us_ng
        # Non-Grace switches amber->solar (losing +134 flat life) and Invoker's small ES/EV ascendancy nodes;
        # swap 2 non-ES leaves for 2 adjacent >=12% ES nodes so Chayula/MA clear POOL_FLOORS["late"]=6800!
        from sebbuild_poe2.invoker import passive_search as ps

        bn = {str(n) for n in (out_ng.get("jewel_base_nodes") or out_ng.get("nodes") or ())}
        dn = {str(n) for n in (out_ng.get("disconnected_nodes") or ())}
        if bn:
            adj_es = sorted(
                {
                    nb
                    for u in (bn | {ps.graph.START_ID})
                    for nb in ps.graph.ADJ.get(u, ())
                    if nb not in bn and nb not in dn and ps.sim.V7_NODE_STATS.get(nb, {}).get("es_pct", 0.0) >= 12.0
                },
                key=lambda x: (-ps.sim.V7_NODE_STATS[x].get("es_pct", 0.0), int(x)),
            )
            adds = adj_es[:2]
            if adds:
                ns = set(bn) | set(adds)
                prot = set(adds) | set(ps.graph.JEWEL_NODES) | {ps.graph.START_ID}
                for _ in range(len(adds)):
                    full_n = ns | {ps.graph.START_ID}
                    lf = [
                        n
                        for n in ns
                        if n not in prot
                        and not (ps.graph.RAW_NODES.get(n) or {}).get("isKeystone")
                        and sum(1 for nb in ps.graph.ADJ.get(n, ()) if nb in full_n) <= 1
                        and not any(
                            k in (ps.sim.V7_NODE_STATS.get(n) or {})
                            for k in ("es_pct", "life_pct", "evasion_pct", "spectral_ward", "move_speed")
                        )
                    ]
                    if not lf:
                        break
                    ns.remove(min(lf, key=lambda n: (opt._invoker_node_heuristic(n), int(n))))
                if len(ns) == len(bn) and ns.issubset(opt.connected_from_start(ns)):
                    out_ng["jewel_base_nodes"] = sorted(ns, key=int)
                    out_ng["nodes"] = sorted(ns | dn, key=int)
                    out_ng.pop("travel_map", None)
        return out_ng

    for c_lbl, req_nots in cha_targets:
        a_match = next(
            (a for a in all_ascs if a.get("ascendancy") == "acolyte_of_chayula" and req_nots <= set(a["asc_nodes"])),
            None,
        )
        if a_match is None:
            continue
        c_base = _prep_late_non_grace_base(opt.make_neutral_non_grace_loadout(_with_asc(base_rec, a_match)))
        c_base.pop("travel_map", None)
        # Keep healthy mana sustain (Clarity II + dual_leech_regen + Efficiency II on BoN) so non-Grace Chayula
        # seeds pass acceptance cleanly and enter Pass 1b full-depth coordinate ascent!
        c_base["clarity_tier"] = 2
        c_base["gear_suffix_profile"] = "dual_leech_regen"
        c_base["use_lavianga"] = False
        tree_patch = {"nodes": decay_tree, "jewel_base_nodes": decay_tree} if decay_tree is not None else {}
        chaos_tree_patch = {"nodes": chaos_tree, "jewel_base_nodes": chaos_tree} if chaos_tree is not None else {}
        hyb_tree_patch = (
            {"nodes": hybrid_wither_tree, "jewel_base_nodes": hybrid_wither_tree}
            if hybrid_wither_tree is not None
            else {}
        )
        bf_tree_patch = (
            {"nodes": blackflame_tree, "jewel_base_nodes": blackflame_tree} if blackflame_tree is not None else {}
        )
        _has_itb_c = "50098" in req_nots
        _has_arch_c = "34567" in req_nots
        _has_toc_c = "3781" in req_nots
        _itb_p_res = {"itb_supports": list(_itb_res_sups)} if _has_itb_c else {}
        _itb_p_pot = {"itb_supports": list(_itb_pot_sups)} if _has_itb_c else {}
        _arch_p_ch = {"archon_supports": list(_arch_chaos_sups)} if _has_arch_c else {}
        _arch_p_wt = {"archon_supports": list(_arch_wither_sups)} if _has_arch_c else {}
        _arch_p_hyb = {"archon_supports": list(_arch_hyb_sups)} if _has_arch_c else {}
        _toc_p = {"threads_of_chaos": "shock"} if _has_toc_c else {}
        _anoint_chaos_c = "Dominion" if _has_arch_c else ("Celestial Concoction" if tier == "late" else "Pure Chaos")
        # 2a0. Native Phys+Chaos Despair+Attrition Chayula (high raw Phys weapon -> +139.5% ITB Extra Chaos!)
        _cha_phys_sa = [
            "Efficiency II",
            "Close Combat II",
            "Overabundance II",
            "Execute II",
            "Concentrated Area",
        ]
        _cha_phys_bon = [
            "Magnified Area II",
            "Efficiency II",
            "Close Combat II",
            "Execute II",
            "Momentum",
        ]
        for _csm_p, _p_tag in (
            ("blade_of_night", "phys_bon_desp"),
            ("whirling_blades", "phys_wb_nod"),
        ):
            out.append(
                (
                    f"p0_chayula_{c_lbl}_{_p_tag}",
                    _apply_patch(
                        c_base,
                        {
                            **_itb_p_pot,
                            **_arch_p_ch,
                            **_toc_p,
                            "weapon_style": "phys",
                            "amulet_mode": "amber",
                            "ring_original_sin": False,
                            "ring_polcirkeln": False,
                            "herald_mode": "none",
                            "extra_spirit_buff": "attrition",
                            "use_withering_presence": False,
                            "withering_presence_prolonged": False,
                            "use_ghost_dance": False,
                            "use_wind_dancer": False,
                            "use_her_decl": False,
                            "boss_skill_mode": "shadow_assault",
                            "clear_skill_mode": _csm_p,
                            "use_wb_glory_battery": False,
                            "use_blade_vortex": (_csm_p == "whirling_blades"),
                            "use_despair": (_csm_p != "whirling_blades"),
                            "use_belmunds_bane": False,
                            "sa_supports_override": list(_cha_phys_sa),
                            "supports_list": list(_cha_phys_sa),
                            "supports": v7sim.canonical_sa_support_key(_cha_phys_sa, tier=tier),
                            "bon_supports_override": list(_cha_phys_bon),
                            "bon_supports": list(_cha_phys_bon),
                        },
                    ),
                )
            )
        # 2a. Hybrid Ele+Chaos Chayula (Rakiata's Flow on Chase; Triple-Ele + Conflux + supported ITB/Archon + 59451!)
        for _csm_ch, _c_tag, _use_desp_c, _use_wp_c, _tp_c in (
            ("blade_of_night", "hyb_ele_conflux", False, False, hyb_tree_patch),
            ("blade_of_night", "hyb_ele_wither", True, True, hyb_tree_patch),
            ("shadow_assault", "sa_ele_conflux", False, False, {}),
        ):
            out.append(
                (
                    f"p0_chayula_{c_lbl}_{_c_tag}",
                    _apply_patch(
                        c_base,
                        {
                            **_tp_c,
                            **_itb_p_pot,
                            **_arch_p_hyb,
                            **_toc_p,
                            "amulet_mode": "solar",
                            "ring_original_sin": False,
                            "ring_polcirkeln": False,
                            "herald_mode": "none",
                            "extra_spirit_buff": "none" if _use_wp_c else "elemental_conflux",
                            "use_withering_presence": _use_wp_c,
                            "withering_presence_prolonged": _use_wp_c,
                            "use_ghost_dance": False,
                            "use_wind_dancer": False,
                            "use_her_decl": False,
                            "boss_skill_mode": "shadow_assault",
                            "clear_skill_mode": _csm_ch,
                            "use_wb_glory_battery": False,
                            "use_blade_vortex": False,
                            "use_despair": _use_desp_c,
                            "use_belmunds_bane": False,
                            "sa_supports_override": list(_cha_ele_sa),
                            "supports_list": list(_cha_ele_sa),
                            "supports": v7sim.canonical_sa_support_key(_cha_ele_sa, tier=tier),
                            "bon_supports_override": list(_cha_ele_bon),
                            "bon_supports": list(_cha_ele_bon),
                        },
                    ),
                )
            )
        # 2b. Pure-Chaos Original Sin Chayula (NEVER pair with Despair! Drops Ele-only nodes & Elemental Conflux,
        #     runs Withering Disintegration 59451 + Withering Presence + supported Into the Breach + supported Archon;
        #     Original Sin is ~1.43 Div so Late & Chase both test Lavianga's Spirits + BoN and Whirling Blades + BV!)
        for _tag_o, _sa_o, _buff_o, _wp_o, _blink_o, _itb_o, _arch_o, _lav_o, _clr_o, _bv_o in (
            (
                "osin_wp_attr",
                _cha_chaos_sa,
                "attrition",
                True,
                False,
                _itb_p_pot,
                _arch_p_wt,
                None,
                "blade_of_night",
                False,
            ),
            (
                "osin_wp_exec",
                _cha_chaos_sa_nodrain,
                "attrition",
                True,
                False,
                _itb_p_pot,
                _arch_p_ch,
                None,
                "blade_of_night",
                False,
            ),
            (
                "osin_wt_attr",
                _cha_chaos_sa_wt,
                "attrition",
                False,
                False,
                _itb_p_pot,
                _arch_p_ch,
                None,
                "blade_of_night",
                False,
            ),
            ("osin_blink_wp", _cha_chaos_sa, "none", True, True, _itb_p_pot, _arch_p_wt, None, "blade_of_night", False),
            (
                "osin_lav_bon_wp",
                _cha_chaos_sa_nodrain,
                "attrition",
                True,
                False,
                _itb_p_pot,
                _arch_p_wt,
                True,
                "blade_of_night",
                False,
            ),
            (
                "osin_lav_wb_wp",
                _cha_chaos_sa_nodrain,
                "none",
                True,
                False,
                _itb_p_pot,
                _arch_p_wt,
                True,
                "whirling_blades",
                True,
            ),
            (
                "osin_lav_wb_attr",
                _cha_chaos_sa_nodrain,
                "attrition",
                True,
                False,
                _itb_p_pot,
                _arch_p_ch,
                True,
                "whirling_blades",
                True,
            ),
        ):
            _lav_patch = {"use_lavianga": _lav_o} if _lav_o is not None else {}
            out.append(
                (
                    f"p0_chayula_{c_lbl}_{_tag_o}",
                    _apply_patch(
                        c_base,
                        {
                            **chaos_tree_patch,
                            **_itb_o,
                            **_arch_o,
                            **_toc_p,
                            **_lav_patch,
                            "amulet_mode": "solar",
                            "amulet_anoint": _anoint_chaos_c,
                            "ring_original_sin": True,
                            "ring_polcirkeln": False,
                            "herald_mode": "none",
                            "extra_spirit_buff": _buff_o,
                            "use_withering_presence": _wp_o,
                            "withering_presence_prolonged": _wp_o,
                            "use_blink": _blink_o,
                            "blink_support_mode": "cdr2" if _blink_o else "none",
                            "use_ghost_dance": False,
                            "use_wind_dancer": False,
                            "use_her_decl": False,
                            "boss_skill_mode": "shadow_assault",
                            "clear_skill_mode": _clr_o,
                            "use_wb_glory_battery": _bv_o,
                            "use_blade_vortex": _bv_o,
                            "use_despair": False,
                            "use_belmunds_bane": False,
                            "sa_supports_override": list(_sa_o),
                            "supports_list": list(_sa_o),
                            "supports": v7sim.canonical_sa_support_key(_sa_o, tier=tier),
                            "bon_supports_override": list(_cha_chaos_bon),
                            "bon_supports": list(_cha_chaos_bon),
                        },
                    ),
                )
            )
        # 2b2. Weaving Fire (63530) + Blackflame Chaos-Ignite + Wither non-expiration Chayula
        #      (strictly mutually exclusive with Withering Disintegration 59451; pays Ring2 opportunity cost!)
        if _has_toc_c and "34817" in req_nots:
            for _bf_tag, _bf_ws, _bf_sa, _bf_bon, _bf_buff in (
                ("bf_phys_wp", "phys", _cha_phys_sa, _cha_phys_bon, "none"),
                ("bf_chaos_wp", "triple_ele", _cha_chaos_sa, _cha_chaos_bon, "attrition"),
            ):
                out.append(
                    (
                        f"p0_chayula_{c_lbl}_{_bf_tag}",
                        _apply_patch(
                            c_base,
                            {
                                **bf_tree_patch,
                                **_itb_p_pot,
                                **_arch_p_wt,
                                "weapon_style": _bf_ws,
                                "amulet_mode": "solar",
                                "amulet_anoint": _anoint_chaos_c,
                                "ring_original_sin": False,
                                "ring_blackflame": True,
                                "ring_polcirkeln": False,
                                "threads_of_chaos": "ignite",
                                "herald_mode": "none",
                                "extra_spirit_buff": _bf_buff,
                                "use_withering_presence": True,
                                "withering_presence_prolonged": True,
                                "use_ghost_dance": False,
                                "use_wind_dancer": False,
                                "use_her_decl": False,
                                "boss_skill_mode": "shadow_assault",
                                "clear_skill_mode": "blade_of_night",
                                "use_wb_glory_battery": False,
                                "use_blade_vortex": False,
                                "use_despair": True,
                                "use_belmunds_bane": False,
                                "sa_supports_override": list(_bf_sa),
                                "supports_list": list(_bf_sa),
                                "supports": v7sim.canonical_sa_support_key(_bf_sa, tier=tier),
                                "bon_supports_override": list(_bf_bon),
                                "bon_supports": list(_bf_bon),
                            },
                        ),
                    )
                )
        # 2c. Core Acolyte of Decay rotation: WB + Blade Vortex + EK + Dreamer's Wrath + Despair (only on 34817)
        if "34817" in req_nots:
            for _wb_suf, _wb_an in (("", {}), ("_pb", {"amulet_anoint": "Patient Barrier"})):
                out.append(
                    (
                        f"p0_chayula_{c_lbl}_wb{_wb_suf}",
                        _apply_patch(
                            c_base,
                            {
                                **tree_patch,
                                **_wb_an,
                                "amulet_mode": "solar",
                                "herald_mode": "none",
                                "extra_spirit_buff": "none",
                                "use_wind_dancer": False,
                                "use_her_decl": False,
                                "boss_skill_mode": "chayula_decay_bv_wb",
                                "clear_skill_mode": "whirling_blades",
                                "use_wb_glory_battery": True,
                                "use_blade_vortex": True,
                                "use_ethereal_knives": True,
                                "use_despair": True,
                                "use_belmunds_bane": (tier == "chase"),
                            },
                        ),
                    )
                )

    # 3. P1 — Martial Artist (rare_garb pool-safe seeds + Coming Calamity variants so MA passes acceptance cleanly!)
    ma_targets = [
        ("ma_adept_master_mountain_hollow", {"41751", "61586", "51546", "1739"}),
        ("ma_adept_master_mountain_runic", {"41751", "61586", "51546", "39552"}),
    ]
    for m_lbl, req_nots in ma_targets:
        a_match = next(
            (a for a in all_ascs if a.get("ascendancy") == "martial_artist" and req_nots <= set(a["asc_nodes"])),
            None,
        )
        if a_match is None:
            continue
        m_base = _prep_late_non_grace_base(opt.make_neutral_non_grace_loadout(_with_asc(base_rec, a_match)))
        m_base.pop("travel_map", None)
        m_base["clarity_tier"] = 2
        m_base["gear_suffix_profile"] = "dual_leech_regen"
        out.append(
            (
                f"p1_{m_lbl}_rare_garb_conflux",
                _apply_patch(
                    m_base,
                    {
                        "body_mode_override": "rare_garb",
                        "amulet_mode": "solar",
                        "herald_mode": "none",
                        "extra_spirit_buff": "elemental_conflux",
                        "use_ghost_dance": False,
                        "use_wind_dancer": False,
                        "use_her_decl": False,
                        "clear_skill_mode": "shadow_assault",
                        "use_blade_vortex": False,
                        "use_wb_glory_battery": False,
                        "sa_supports_override": list(_cha_ele_sa),
                        "supports_list": list(_cha_ele_sa),
                        "supports": v7sim.canonical_sa_support_key(_cha_ele_sa, tier=tier),
                        "bon_supports_override": list(_cha_ele_bon),
                        "bon_supports": list(_cha_ele_bon),
                    },
                ),
            )
        )
        m_base = opt.make_neutral_non_grace_loadout(_with_asc(base_rec, a_match))
        m_base.pop("travel_map", None)
        out.append(
            (
                f"p1_{m_lbl}_coming_calamity",
                _apply_patch(
                    m_base,
                    {
                        "body_mode_override": "coming_calamity",
                        "herald_mode": "ice",
                        "extra_spirit_buff": "none",
                        "use_wind_dancer": False,
                        "use_her_decl": False,
                        "use_wb_glory_battery": True,
                        "use_blade_vortex": True,
                        "use_hollow_form": ("1739" in req_nots),
                        "clear_skill_mode": "blade_of_night",
                    },
                ),
            )
        )
        if "1739" in req_nots:
            out.append(
                (
                    f"p1_{m_lbl}_nonchannel_calamity",
                    _apply_patch(
                        m_base,
                        {
                            "body_mode_override": "coming_calamity",
                            "herald_mode": "ice",
                            "extra_spirit_buff": "none",
                            "use_wind_dancer": False,
                            "use_her_decl": False,
                            "use_wb_glory_battery": True,
                            "use_hollow_form": False,
                            "clear_skill_mode": "blade_of_night",
                        },
                    ),
                )
            )

    # 4. P1 — Public-Meta Uniques & Tech on Invoker (Fidelio, Coming Calamity, Eventide Petals, Gloomform,
    #    Legacy of Winter's Bite, Ethereal Knives, Shadow Extraction, Soul Springs Eternal)
    p1_inv_patches: list[tuple[str, dict[str, Any]]] = [
        ("p1_inv_fidelio", {"helm_mode_override": "fidelio", "use_wb_glory_battery": True}),
        (
            "p1_inv_coming_calamity",
            {
                "body_mode_override": "coming_calamity",
                "herald_mode": "ice",
                "extra_spirit_buff": "none",
                "use_wind_dancer": False,
                "use_her_decl": False,
                "use_wb_glory_battery": True,
            },
        ),
        (
            "p1_inv_eventide_petals",
            {"amulet_mode": "eventide_petals", "use_solar_amulet": False, "use_wb_glory_battery": True},
        ),
        (
            "p1_inv_gloomform",
            {
                "body_mode_override": "gloomform",
                "extra_spirit_buff": "none",
                "use_wind_dancer": False,
                "use_her_decl": False,
                "use_wb_glory_battery": True,
            },
        ),
        (
            "p1_inv_legacy_winters_bite_bv",
            {
                "rune_profile": "legacy_winters_bite",
                "boots_mode": "rare",
                "use_blade_vortex": True,
                "use_wb_glory_battery": True,
            },
        ),
        ("p1_inv_ethereal_knives_bv", {"use_ethereal_knives": True, "use_blade_vortex": True}),
        ("p1_inv_shadow_extraction", {"use_shadow_extraction": True, "use_wb_glory_battery": True}),
    ]
    for lbl, p in p1_inv_patches:
        out.append((lbl, _apply_patch(base_rec, p)))

    for ss_key in (
        "asc_blizzard_grace_soul_springs_sunder",
        "asc_grace_soul_springs_sunder_thunder",
        "asc_ee_grace_soul_springs_sunder",
    ):
        a_ss = asc_by_key.get(ss_key)
        if a_ss is not None:
            out.append(
                (
                    f"p1_inv_soul_springs_{ss_key}",
                    _apply_patch(
                        _with_asc(base_rec, a_ss),
                        {
                            "meta_trigger_mode": "coea_comet",
                            "extra_spirit_buff": "none",
                            "use_wind_dancer": False,
                            "use_her_decl": False,
                            "clarity_tier": 1,
                            "precision_tier": 0,
                        },
                    ),
                )
            )

    # On Late <=25D with Lead me through Grace, also seed clean socket relocations to [6230] The Noble Wolf
    # (+5% Spirit Reservation Efficiency + 20% Ailment Mag -> unlocks CoEA + Blink + Clarity I + Precision I)
    # and [53779] Chakra of Impact, plus 4-link Shroud (frees 0.75D Perfect Jeweller's Orb for jewels/anoints).
    if tier == "late" and opt._record_uses_grace(base_rec):
        from sebbuild_poe2.invoker import passive_search as ps

        base_nodes_l = {str(n) for n in (base_rec.get("jewel_base_nodes") or base_rec.get("nodes") or ())}
        disc_nodes_l = {str(n) for n in (base_rec.get("disconnected_nodes") or ())}
        jws_l = list(base_rec.get("jewel_loadout") or ())
        std_socks = [
            str(j.get("socket_nid"))
            for j in jws_l
            if isinstance(j, dict)
            and j.get("family") in (None, "standard_rare")
            and str(j.get("socket_nid")) in base_nodes_l
        ]
        if std_socks:
            # Prefer dropping a dead-branch socket (e.g. 15438) or the socket with longest pure-branch tail
            def _sock_branch(sn: str) -> set[str]:
                rem_s = base_nodes_l - {sn}
                while True:
                    full_s = rem_s | {ps.graph.START_ID}
                    peel_s = [
                        n
                        for n in rem_s
                        if n not in ps.graph.JEWEL_NODES
                        and n != ps.graph.START_ID
                        and not (ps.graph.RAW_NODES.get(n) or {}).get("isKeystone")
                        and sum(1 for nb in ps.graph.ADJ.get(n, ()) if nb in full_s) <= 1
                        and (
                            n in ps.graph.ATTR_NODES
                            or not (ps.sim.V7_NODE_STATS.get(n) or {})
                            or ps._is_dead_category_node(n, base_rec)
                        )
                    ]
                    if not peel_s:
                        break
                    rem_s -= set(peel_s)
                return base_nodes_l - rem_s

            d_sock_pick = max(std_socks, key=lambda s: (len(_sock_branch(s)), int(s)))
            drop_grp = _sock_branch(d_sock_pick)
            rest_l = base_nodes_l - drop_grp
            _ms_seed_base: tuple[set[str], list[dict[str, Any]], set[str]] | None = None
            if rest_l and rest_l.issubset(opt.connected_from_start(rest_l)):
                for tgt_sock in ("6230", "53779"):
                    if tgt_sock in base_nodes_l:
                        continue
                    p_tgt = ps._shortest_non_dead_path_to_socket(
                        rest_l | {ps.graph.START_ID}, tgt_sock, base_rec, drop_grp
                    )
                    if p_tgt is None or len(rest_l) + len(p_tgt) > len(base_nodes_l) + 4:
                        continue
                    ns_t = set(rest_l) | set(p_tgt)
                    over_t = len(ns_t) - len(base_nodes_l)
                    ok_peel = True
                    for _ in range(max(0, over_t)):
                        full_t = ns_t | {ps.graph.START_ID}
                        lf_cands = [
                            n
                            for n in ns_t
                            if n not in set(p_tgt)
                            and n not in ps.graph.JEWEL_NODES
                            and n != ps.graph.START_ID
                            and not (ps.graph.RAW_NODES.get(n) or {}).get("isKeystone")
                            and sum(1 for nb in ps.graph.ADJ.get(n, ()) if nb in full_t) <= 1
                        ]
                        non_def_t = [
                            n
                            for n in lf_cands
                            if not any(
                                k in (ps.sim.V7_NODE_STATS.get(n) or {})
                                for k in ("es_pct", "life_pct", "evasion_pct", "spectral_ward", "attack_speed")
                            )
                        ]
                        if non_def_t:
                            lf_cands = non_def_t
                        if not lf_cands:
                            ok_peel = False
                            break
                        ns_t.remove(min(lf_cands, key=lambda n: (opt._invoker_node_heuristic(n), int(n))))
                    if not ok_peel or len(ns_t) != len(base_nodes_l):
                        continue
                    if not ns_t.issubset(opt.connected_from_start(ns_t)):
                        continue
                    nj_t = copy.deepcopy(jws_l)
                    for jw_d in nj_t:
                        if isinstance(jw_d, dict) and str(jw_d.get("socket_nid")) == d_sock_pick:
                            jw_d["socket_nid"] = tgt_sock
                    us4_l = dict(base_rec.get("utility_supports") or {})
                    us4_l["shroud_resilient"] = False
                    us4_l["shroud_deatheater"] = False
                    us4_l["shroud_mag_area"] = False
                    rec_t = dict(
                        base_rec,
                        jewel_base_nodes=sorted(ns_t, key=int),
                        nodes=sorted(ns_t | disc_nodes_l, key=int),
                        jewel_loadout=nj_t,
                        travel_map=None,
                    )
                    out.append(
                        (
                            f"p1_inv_late_sock{tgt_sock}_coea_blink_4l",
                            _apply_patch(
                                rec_t,
                                {
                                    "meta_trigger_mode": "coea_comet",
                                    "extra_spirit_buff": "none",
                                    "herald_mode": "none",
                                    "use_blink": True,
                                    "blink_quality": 20,
                                    "blink_support_mode": "cdr2",
                                    "use_blasphemy_curse": False,
                                    "blasphemy_curse": None,
                                    "use_wind_dancer": False,
                                    "use_ghost_dance": False,
                                    "use_her_decl": False,
                                    "use_cloak": False,
                                    "clarity_tier": 1,
                                    "precision_tier": 1 if tgt_sock == "6230" else 0,
                                    "use_volatile_shades": False,
                                    "utility_supports": us4_l,
                                },
                            ),
                        )
                    )
                    if tgt_sock == "53779":
                        _ms_seed_base = (
                            set(ns_t),
                            copy.deepcopy(nj_t),
                            set(p_tgt),
                        )
            if _ms_seed_base is None:
                _ms_seed_base = (set(base_nodes_l), copy.deepcopy(jws_l), set())
            if _ms_seed_base is not None:
                # High-MS (45%+ sustained Map MS) Conflux + CoEA Comet archetype: keeps Elemental Conflux (60 Sp)
                # instead of Blink (60 Sp) and reaches >=45% Map MS via Shimmering (+3%) + Acceleration (+3%) +
                # Speed Emeralds (+5%), with 4-link Shroud keeping total <=25D.
                _ns_in, _nj_in, _prot_in = _ms_seed_base
                ns_ms = set(_ns_in)
                _adj_es = sorted(
                    {
                        nb
                        for u in (ns_ms | {ps.graph.START_ID})
                        for nb in ps.graph.ADJ.get(u, ())
                        if nb not in ns_ms and ps.sim.V7_NODE_STATS.get(nb, {}).get("es_pct", 0.0) >= 10.0
                    },
                    key=lambda x: (-ps.sim.V7_NODE_STATS[x].get("es_pct", 0.0), int(x)),
                )
                # Count how many Sapphires we will replace with Emeralds so we add matching +12% ES nodes
                # to preserve the pool >= 6800 floor even on 4-Sapphire cold-start trees!
                _n_sap_in = sum(
                    1
                    for j in _nj_in
                    if isinstance(j, dict)
                    and j.get("family") in (None, "standard_rare")
                    and j.get("base_type") == "Sapphire"
                )
                _n_es_add = max(1, min(3, _n_sap_in - 1))
                _ms_add_targets = ("53941", "28963", *_adj_es[:_n_es_add])
                _ms_adds = [
                    n_a
                    for n_a in _ms_add_targets
                    if n_a not in ns_ms and any(nb in (ns_ms | {ps.graph.START_ID}) for nb in ps.graph.ADJ.get(n_a, ()))
                ]
                ns_ms.update(_ms_adds)
                _ms_prot = set(_prot_in) | set(_ms_adds)
                for _ in range(max(0, len(ns_ms) - len(base_nodes_l))):
                    full_m = ns_ms | {ps.graph.START_ID}
                    lf_m = [
                        n
                        for n in ns_ms
                        if n not in _ms_prot
                        and n not in ps.graph.JEWEL_NODES
                        and n != ps.graph.START_ID
                        and not (ps.graph.RAW_NODES.get(n) or {}).get("isKeystone")
                        and sum(1 for nb in ps.graph.ADJ.get(n, ()) if nb in full_m) <= 1
                    ]
                    non_def_m = [
                        n
                        for n in lf_m
                        if not any(
                            k in (ps.sim.V7_NODE_STATS.get(n) or {})
                            for k in ("es_pct", "life_pct", "evasion_pct", "spectral_ward", "attack_speed")
                        )
                    ]
                    if non_def_m:
                        lf_m = non_def_m
                    if not lf_m:
                        break
                    ns_ms.remove(min(lf_m, key=lambda n: (opt._invoker_node_heuristic(n), int(n))))
                if len(ns_ms) == len(base_nodes_l) and ns_ms.issubset(opt.connected_from_start(ns_ms)):
                    nj_ms = copy.deepcopy(_nj_in)
                    # Replace existing Emeralds first so at least one ES Sapphire stays intact (preserving pool >= 6800!).
                    _std_jws = [j for j in nj_ms if isinstance(j, dict) and j.get("family") in (None, "standard_rare")]
                    _std_sids = [
                        str(j.get("socket_nid"))
                        for j in sorted(
                            _std_jws,
                            key=lambda j: (0 if j.get("base_type") == "Emerald" else 1, int(str(j.get("socket_nid")))),
                        )
                    ]
                    if len(_std_sids) >= 3:
                        _ms_plans = (
                            (
                                _std_sids[0],
                                "Emerald",
                                (
                                    ("inc_crit_dmg", "suffix", 16.0),
                                    ("inc_ms", "suffix", 2.0),
                                    ("inc_dmg_vs_rare_unique", "prefix", 16.0),
                                ),
                            ),
                            (
                                _std_sids[1],
                                "Emerald",
                                (
                                    ("inc_crit_dmg", "suffix", 16.0),
                                    ("inc_ms", "suffix", 2.0),
                                    ("inc_dmg_vs_rare_unique", "prefix", 16.0),
                                ),
                            ),
                            (
                                _std_sids[2],
                                "Emerald",
                                (
                                    ("inc_as", "suffix", 3.0),
                                    ("inc_ms", "suffix", 1.0),
                                    ("inc_dmg_vs_rare_unique", "prefix", 14.0),
                                ),
                            ),
                        )
                        for _sn_m, _bt_m, _md_m in _ms_plans:
                            _upd = _apply_jewel_template(nj_ms, _bt_m, _md_m, socket_nid=_sn_m)
                            if _upd is not None:
                                nj_ms = _upd
                    us4_ms = {
                        **dict(base_rec.get("utility_supports") or {}),
                        "shroud_resilient": False,
                        "shroud_deatheater": False,
                        "shroud_mag_area": False,
                    }
                    rec_ms = dict(
                        base_rec,
                        jewel_base_nodes=sorted(ns_ms, key=int),
                        nodes=sorted(ns_ms | disc_nodes_l, key=int),
                        jewel_loadout=nj_ms,
                        travel_map=None,
                    )
                    _ms_base_patch = {
                        "use_lavianga": True,
                        "meta_trigger_mode": "coea_comet",
                        "extra_spirit_buff": "elemental_conflux",
                        "herald_mode": "none",
                        "use_blink": False,
                        "blink_support_mode": "none",
                        "use_blasphemy_curse": False,
                        "blasphemy_curse": None,
                        "use_wind_dancer": False,
                        "use_ghost_dance": False,
                        "use_her_decl": False,
                        "use_cloak": False,
                        "clarity_tier": 1,
                        "precision_tier": 0,
                        "amulet_anoint": "Cross Strike",
                        "use_volatile_shades": False,
                        "utility_supports": us4_ms,
                    }
                    _sa_ms_exec = [
                        "Efficiency II",
                        "Execute II",
                        "Elemental Armament II",
                        "Ice Bite II",
                        "Concentrated Area",
                    ]
                    _sa_ms_rap = [
                        "Efficiency II",
                        "Rapid Attacks II",
                        "Elemental Armament II",
                        "Ice Bite II",
                        "Concentrated Area",
                    ]
                    out.append(
                        (
                            "p1_inv_late_fast_ms45_conflux_coea_exec",
                            _apply_patch(
                                rec_ms,
                                {**_ms_base_patch, "sa_supports_override": _sa_ms_exec, "supports_list": _sa_ms_exec},
                            ),
                        )
                    )
                    out.append(
                        (
                            "p1_inv_late_fast_ms45_conflux_coea_rap",
                            _apply_patch(
                                rec_ms,
                                {**_ms_base_patch, "sa_supports_override": _sa_ms_rap, "supports_list": _sa_ms_rap},
                            ),
                        )
                    )
    return out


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
            tr_sp = _apply_patch(
                tr_neut,
                {
                    "amulet_mode": "solar",
                    "body_mode_override": "rare_garb_spirit",
                    "extra_spirit_buff": "elemental_conflux",
                },
            )
            out.append((f"asc_prescreen_spirit_body:{asc_cls}:{asc_d['key']}", tr_sp))
    out.extend(_generate_deep_skill_archetype_seeds(tier, base_rec, all_ascs))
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
    _rec_uses_grace = opt._record_uses_grace(seed_rec)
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
        for am in (
            ("amber", "lapis", "stellar", "hinekora")
            if _rec_uses_grace
            else ("amber", "lapis", "stellar", "solar", "hinekora")
        ):
            out.append((f"{b_tag}:dmg_am_{am}", _apply_patch(b_rec, {"amulet_mode": am})))
        if not _rec_uses_grace:
            out.append(
                (
                    f"{b_tag}:dmg_body_spirit_solar",
                    _apply_patch(b_rec, {"body_mode_override": "rare_garb_spirit", "amulet_mode": "solar"}),
                )
            )
    for csm in ("blade_of_night", "shadow_assault", "whirling_blades"):
        out.append((f"{tag}:dmg_csm_{csm}", _apply_patch(seed_rec, {"clear_skill_mode": csm})))
    for wb_bat in (True, False):
        out.append((f"{tag}:dmg_wb_bat_{int(wb_bat)}", _apply_patch(seed_rec, {"use_wb_glory_battery": wb_bat})))
    out.append(
        (
            f"{tag}:dmg_wb_bat_bv",
            _apply_patch(seed_rec, {"use_wb_glory_battery": True, "use_blade_vortex": True}),
        )
    )
    if extract_ascendancy(seed_rec) != "invoker":
        out.append(
            (
                f"{tag}:dmg_coming_calamity",
                _apply_patch(
                    seed_rec,
                    {
                        "body_mode_override": "coming_calamity",
                        "herald_mode": "ice",
                        "extra_spirit_buff": "none",
                        "use_wind_dancer": False,
                        "use_her_decl": False,
                        "use_wb_glory_battery": True,
                    },
                ),
            )
        )
    _us_seed_raw = dict(seed_rec.get("utility_supports") or {})
    for _wcm in ("never", "eclipse_only", "on_cooldown"):
        out.append(
            (
                f"{tag}:dmg_whisp_{_wcm}",
                _apply_patch(seed_rec, {"utility_supports": {**_us_seed_raw, "whispers_cast_mode": _wcm}}),
            )
        )
        out.append(
            (
                f"{tag}:dmg_whisp_{_wcm}_blz_noeff",
                _apply_patch(
                    seed_rec,
                    {
                        "utility_supports": {
                            **_us_seed_raw,
                            "shroud_eff": "none",
                            "shroud_blazing_crit": True,
                            "eclipse_eff": "none",
                            "whispers_eff": "none",
                            "whispers_cast_mode": _wcm,
                        }
                    },
                ),
            )
        )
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
    # Also seed Shadow Assault + Volatile Shades + Overabundance II + AoE Sapphire jewels (with & without Blasphemy)
    # so Pass 1b's clear ascent always reaches the AoE-scaled Volatile Shades clear optimum regardless of seed jewels.
    aoe_tmpl = next(
        (
            (b, m)
            for b, m in _jewel_templates(tier)
            if b == "Sapphire" and {k for k, _a, _v in m} == {"inc_aoe", "inc_crit_dmg", "inc_es"}
        ),
        None,
    )
    sa_vol_bar = ["Efficiency II", "Volatile Shades", "Ice Bite II", "Concentrated Area", "Overabundance II"]
    if aoe_tmpl is not None and _legal_sa(sa_vol_bar, tier):
        for v_lbl, v_extra in (
            ("dmg_sa_vol_aoe", {}),
            (
                "dmg_sa_vol_aoe_ew",
                {"use_blasphemy_curse": True, "blasphemy_curse": "elemental_weakness", "blasphemy_quality": 20},
            ),
        ):
            vc = _apply_joint_patch(
                raw_base,
                {
                    "clear_skill_mode": "shadow_assault",
                    "use_volatile_shades": True,
                    "herald_mode": "none",
                    "extra_spirit_buff": "elemental_conflux",
                    "use_wind_dancer": False,
                    "sa_supports_override": list(sa_vol_bar),
                    "supports_list": list(sa_vol_bar),
                    _JEWEL_TEMPLATE_KEY: aoe_tmpl,
                    **v_extra,
                },
            )
            if vc is not None:
                out.append((f"{tag}:{v_lbl}", vc))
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


# ---------------------------------------------------------------------------------------------------------------------
# Joint legal damage optimizer (Pass 1b) and fun-preserving damage recovery (Pass 3).
# Cheap (~3-5 ms) exact simulator evaluations let ``DamageOptimumRef`` be built from a real joint coordinate ascent over
# every independently purchasable / socketable damage axis instead of a handful of hand-picked patches:
# main-hand & off-hand dagger bases, every modeled anointable notable, Spirit reservations (incl. Elemental Conflux +
# Her Declaration while dropping Herald / Ghost Dance / Blink and keeping Blasphemy), gear suffix / rune / amulet /
# Mageblood profiles, boots, Shadow Assault & Blade of Night support 1-swaps (all PoE2DB-legal per
# ``build_sa_support_profile`` / ``build_bon_support_profile``), BoN 20Q, and bounded local passive branch swaps.
# ---------------------------------------------------------------------------------------------------------------------

# Shadow Assault swap pool (each entry validated per candidate by ``v7sim.build_sa_support_profile``).
_SA_SWAP_POOL: tuple[str, ...] = (
    "Overabundance II",
    "Rapid Attacks II",
    "Magnified Area II",
    "Close Combat II",
    "Elemental Armament II",
    "Elemental Focus",
    "Elemental Confluence",
    "Volatile Shades",
    "Ice Bite II",
    "Crescendo II",
    "Ancestral Crescendo",
    "Efficiency II",
    "Concentrated Area",
    "Vorana's Siege",
    "Supercritical",
    "Embitter",
    "Execute II",
    "Execute III",
    "Rigwald's Ferocity",
    "Rakiata's Flow",
    "Tul's Stillness",
    "Dark Torture",
    "Cold Attunement",
    "Heavy Swing",
    "Chaos Attunement",
    "Withering Touch",
    "Oisin's Oath",
    "Breachlord's Rift",
)

_COMFORT_SA_SWAP_ADDS: frozenset[str] = frozenset(
    {
        "Volatile Shades",
        "Overabundance II",
        "Ice Bite II",
        "Execute II",
        "Rapid Attacks II",
        "Magnified Area II",
        "Close Combat II",
        "Elemental Armament II",
        "Elemental Focus",
    }
)

_MANA_SUPPORTS: tuple[str, ...] = ("Efficiency II", "Efficiency I", "Oisin's Oath")

_JOINT_BOOTS_MODES: tuple[str, ...] = ("rare", "nightwalker", "trampletoe", "seven_league_step")


# Standard rare jewel axis of the joint ascent over every PoE2DB-legal publishable 3-mod rare (<= 2 prefixes, <= 2
# suffixes, distinct mod families; `jewel_engine.validate_standard_rare_jewel_publishability`) on Sapphire / Emerald /
# Ruby built from the rare-jewel stat keys the simulator models (`sim._JEWEL_STAT_TO_AGG`), each rolled at the tier's
# roll-policy-realistic value (`tree_opt_helpers.realistic_roll_value`). A move re-rolls EVERY standard rare socket of
# the record to one template, so jewel base + mods are optimized jointly with anoint / passive / support moves. Moves
# are the coordinate neighbours of the record's current jewels (one mod swapped on the same base, or a base switch
# keeping every mod that is legal on the new base), so successive ascent rounds walk the whole template space.
_JEWEL_MOVE_BASES: tuple[str, ...] = ("Sapphire", "Emerald", "Ruby")
_JEWEL_MOVE_KEYS: frozenset[str] = frozenset(
    {
        "inc_attack",
        "inc_melee",
        "inc_dagger",
        "inc_ele",
        "inc_cold",
        "inc_light",
        "inc_fire",
        "inc_phys",
        "inc_chaos",
        "inc_ambush",
        "inc_dmg_vs_rare_unique",
        "inc_aoe",
        "inc_es",
        "inc_evasion",
        "inc_crit_dmg",
        "inc_as",
        "mana_regen_pct",
        "mom_pct",
        "cdr",
        "inc_ms",
        "shade_duration",
    }
)
_JEWEL_TEMPLATE_KEY = "_jewel_template"
# Strictly dominated single-type prefixes on each base (identical [8, 12] roll range to broader prefixes on the same
# base that cover every damage type/skill they buff, with a broader/stronger 2nd prefix available on the same base):
# - Sapphire: `inc_cold` [8,12] <= `inc_ele` [8,12] (and `inc_dagger` [9,12] covers all dagger attacks)
# - Emerald:  `inc_light` [8,12] <= `inc_ele` [8,12] (and `inc_attack` [8,12] covers all attacks)
# - Ruby:     `inc_fire` [8,12] <= `inc_ele` [8,12], `inc_phys` [8,12] <= `inc_attack`/`inc_melee` [8,12]
_JEWEL_DOMINATED_KEYS: dict[str, frozenset[str]] = {
    "Sapphire": frozenset({"inc_cold"}),
    "Emerald": frozenset({"inc_light"}),
    "Ruby": frozenset({"inc_fire", "inc_phys"}),
}


@functools.lru_cache(maxsize=8)
def _jewel_templates(tier: str) -> tuple[tuple[str, tuple[tuple[str, str, float], ...]], ...]:
    """All undominated legal 3-mod standard rare templates ``(base, ((stat_key, affix_type, value), ...))``."""
    t = tier.strip().lower()
    pool = je.load_standard_rare_jewel_pool()
    out: list[tuple[str, tuple[tuple[str, str, float], ...]]] = []
    for base in _JEWEL_MOVE_BASES:
        dominated = _JEWEL_DOMINATED_KEYS.get(base, frozenset())
        specs = sorted(
            (spec for key, spec in pool.get(base, {}).items() if key in _JEWEL_MOVE_KEYS and key not in dominated),
            key=lambda sp: sp.stat_key,
        )
        for combo in itertools.combinations(specs, 3):
            n_pre = sum(1 for sp in combo if sp.affix_type == "prefix")
            if n_pre not in (1, 2) or len({sp.mod_family for sp in combo}) != 3:
                continue
            mods = tuple(
                (sp.stat_key, sp.affix_type, toh.realistic_roll_value(sp.min_val, sp.max_val, t)) for sp in combo
            )
            if je.validate_standard_rare_jewel_publishability(_template_jewel(base, mods, "0")):
                continue
            out.append((base, mods))
    return tuple(out)


def _template_jewel(base: str, mods: Sequence[tuple[str, str, float]], socket_nid: str) -> je.StandardRareJewel:
    return je.recompute_standard_rare_jewel(
        je.StandardRareJewel(
            base_type=base,
            socket_nid=str(socket_nid),
            mods=tuple(
                je.RareJewelMod(k, float(v), a, roll_quality=je.compute_rare_mod_roll_quality(base, k, float(v)))
                for k, a, v in mods
            ),
        )
    )


def _jewel_template_label(base: str, mods: Sequence[tuple[str, str, float]]) -> str:
    return f"jw_{base}_" + "_".join(f"{k}{v:g}" for k, _a, v in mods)


def _apply_jewel_template(
    loadout: Sequence[Mapping[str, Any]],
    base: str,
    mods: Sequence[tuple[str, str, float]],
    socket_nid: str | None = None,
) -> list[dict[str, Any]] | None:
    """Re-roll every (or only ``socket_nid``'s) standard rare jewel of a serialized loadout to the template.

    Returns ``None`` if nothing changes.
    """
    out: list[dict[str, Any]] = []
    changed = False
    for jw in loadout:
        if (
            isinstance(jw, Mapping)
            and jw.get("family") == "standard_rare"
            and (socket_nid is None or str(jw.get("socket_nid")) == socket_nid)
        ):
            new = v7sim.serialize_jewel(_template_jewel(base, mods, str(jw.get("socket_nid"))))
            changed = changed or new != dict(jw)
            out.append(new)
        else:
            out.append(copy.deepcopy(dict(jw)))
    return out if changed else None


def _jewel_key(jw: Mapping[str, Any]) -> tuple[str, frozenset[str]]:
    return str(jw.get("base_type")), frozenset(str(m.get("stat_key")) for m in jw.get("mods") or ())


def _jewel_neighbours(
    tier: str,
    currents: Sequence[tuple[str, frozenset[str]]],
    pool: Mapping[str, Mapping[str, Any]],
    *,
    narrow: bool = False,
) -> list[tuple[str, tuple[tuple[str, str, float], ...]]]:
    """Templates that are coordinate neighbours of any of ``currents`` (see ``_jewel_moves``).

    ``narrow`` neighbours share at least two mods with the current jewel on any base.
    """
    out: list[tuple[str, tuple[tuple[str, str, float], ...]]] = []
    for base, mods in _jewel_templates(tier):
        keys = {k for k, _a, _v in mods}
        for cur_base, cur_keys in currents:
            if base == cur_base or narrow:
                hit = len(keys & cur_keys) >= min(2, len(cur_keys))
            else:
                hit = {k for k in cur_keys if k in pool.get(base, {})} <= keys
            if hit:
                out.append((base, mods))
                break
    return out


def _jewel_moves(tier: str, rec: Mapping[str, Any]) -> list[tuple[str, str, dict[str, Any]]]:
    """Joint-ascent jewel axes: coordinate neighbour templates of the record's standard rare jewels.

    Neighbours of a jewel ``(base, keys)``: every template on the same base sharing two of its mods, every template on
    another base containing all of its mods that are legal there, and the jewel's own template. Group ``jewel``
    re-rolls every standard rare socket to one template (uniform loadouts); group ``jewel:<socket>`` re-rolls a single
    socket to a neighbour of its own jewel or to another socket's jewel, so mixed loadouts (e.g. AoE + crit) are
    reachable and per-socket moves on different sockets combine in one ascent step. Per-socket neighbours are narrow
    (templates sharing two mods with the socket's jewel on any base).
    """
    pool = je.load_standard_rare_jewel_pool()
    rares = [j for j in rec.get("jewel_loadout") or () if isinstance(j, Mapping) and j.get("family") == "standard_rare"]
    if not rares:
        return []
    currents = sorted({_jewel_key(j) for j in rares}, key=lambda c: (c[0], sorted(c[1])))
    out: list[tuple[str, str, dict[str, Any]]] = [
        ("jewel", _jewel_template_label(base, mods), {_JEWEL_TEMPLATE_KEY: (base, mods)})
        for base, mods in _jewel_neighbours(tier, currents, pool)
    ]
    if len(rares) < 2:
        return out
    templates = {(b, frozenset(k for k, _a, _v in m)): (b, m) for b, m in _jewel_templates(tier)}
    for jw in sorted(rares, key=lambda j: int(str(j.get("socket_nid")))):
        sid = str(jw.get("socket_nid"))
        own = _jewel_key(jw)
        cands = list(_jewel_neighbours(tier, [own], pool, narrow=True))
        for other in currents:
            if other != own and other in templates:
                cands.append(templates[other])
        if tier == "late":
            if len(own[1]) <= 2:
                cands.extend(
                    (
                        (
                            "Emerald",
                            (
                                ("inc_as", "suffix", 3.0),
                                ("inc_crit_dmg", "suffix", 14.0),
                                ("inc_dmg_vs_rare_unique", "prefix", 14.0),
                            ),
                        ),
                        (
                            "Emerald",
                            (
                                ("inc_as", "suffix", 3.0),
                                ("inc_ms", "suffix", 2.0),
                                ("inc_dmg_vs_rare_unique", "prefix", 14.0),
                            ),
                        ),
                        (
                            "Emerald",
                            (
                                ("inc_crit_dmg", "suffix", 16.0),
                                ("inc_ms", "suffix", 2.0),
                                ("inc_dmg_vs_rare_unique", "prefix", 16.0),
                            ),
                        ),
                    )
                )
            elif own[0] == "Emerald":
                cands.append(
                    (
                        "Emerald",
                        (
                            ("inc_as", "suffix", 3.0),
                            ("inc_ms", "suffix", 2.0),
                            ("inc_dmg_vs_rare_unique", "prefix", 14.0),
                        ),
                    )
                )
            elif own[0] == "Sapphire":
                cands.append(
                    (
                        "Sapphire",
                        (
                            ("inc_crit_dmg", "suffix", 14.0),
                            ("inc_dagger", "prefix", 10.0),
                            ("inc_es", "prefix", 15.0),
                        ),
                    )
                )
        seen: set[str] = set()
        for base, mods in cands:
            lbl = _jewel_template_label(base, mods)
            if lbl in seen:
                continue
            seen.add(lbl)
            out.append((f"jewel:{sid}", f"{lbl}@{sid}", {f"{_JEWEL_TEMPLATE_KEY}@{sid}": (base, mods)}))
    return out


def _current_sa_supports(rec: Mapping[str, Any], tier: str) -> list[str]:
    raw = rec.get("sa_supports_override") or rec.get("supports_list")
    if raw:
        return [str(s) for s in raw]
    from sebbuild_poe2.invoker import optimizer as opt

    key = str(rec.get("supports") or opt.DEFAULT_SUP_BY_TIER[tier])
    prof = v7sim.V7_SUPPORT_PROFILES.get(key)
    if prof is not None:
        return [str(s) for s in prof["supports"]]
    dec = v7sim._decode_canonical_sa_support_key(key)
    return list(dec or ())


def _current_bon_supports(rec: Mapping[str, Any], tier: str) -> list[str]:
    raw = rec.get("bon_supports_override") or rec.get("bon_supports")
    if raw:
        return [str(s) for s in raw]
    return list(v7sim.DEFAULT_BON_SUPPORTS_BY_TIER[tier])


def _legal_sa(sups: Sequence[str], tier: str) -> bool:
    try:
        v7sim.build_sa_support_profile(sups, tier=tier)
    except (KeyError, ValueError):
        return False
    return True


def _legal_bon(sups: Sequence[str], tier: str) -> bool:
    try:
        v7sim.build_bon_support_profile(sups, tier=tier)
    except (KeyError, ValueError):
        return False
    return True


def _sa_patch(sups: Sequence[str], tier: str) -> dict[str, Any]:
    lst = list(sups)
    return {
        "sa_supports_override": lst,
        "supports_list": list(lst),
        "supports": v7sim.canonical_sa_support_key(lst, tier=tier),
    }


def _sa_swap_moves(rec: Mapping[str, Any], tier: str) -> list[tuple[str, str, dict[str, Any]]]:
    """All PoE2DB-legal Shadow Assault 1-swaps (and 1-adds when < 5 supports) around ``rec``."""
    cur = _current_sa_supports(rec, tier)
    _gp_leech = str(rec.get("gear_suffix_profile") or "balanced") in (
        "mana_leech_ring",
        "mana_leech_gloves",
        "dual_leech_regen",
    )
    out: list[tuple[str, str, dict[str, Any]]] = []
    seen: set[tuple[str, ...]] = {tuple(sorted(cur))}
    trials: list[list[str]] = []
    for i in range(len(cur)):
        for s in _SA_SWAP_POOL:
            if s not in cur:
                trials.append([*cur[:i], s, *cur[i + 1 :]])
    if len(cur) < 5:
        trials.extend([*cur, s] for s in _SA_SWAP_POOL if s not in cur)
    for new in trials:
        if "Breachlord's Rift" in new and ("Elemental Focus" in new or "Elemental Confluence" in new):
            continue  # Provably 0 Freeze/Electrocute -> 0 Armour Break!
        if "Oisin's Oath" in new and not _gp_leech:
            continue  # Provably 0.0 leech without a % mana leech source (joint oisin_sustain handles pairing)!
        k = tuple(sorted(new))
        if k in seen or not _legal_sa(new, tier):
            continue
        seen.add(k)
        out.append(("sa", f"sa_{'+'.join(new)}", _sa_patch(new, tier)))
    return out


def _sa_2swap_cands(rec: Mapping[str, Any], tier: str, tag_prefix: str) -> list[tuple[str, dict[str, Any]]]:
    """All PoE2DB-legal Shadow Assault 2-gem swaps around ``rec`` (breaks 2-gem cost/AoE local minima)."""
    import itertools

    cur = _current_sa_supports(rec, tier)
    if len(cur) < 2:
        return []
    _gp_leech = str(rec.get("gear_suffix_profile") or "balanced") in (
        "mana_leech_ring",
        "mana_leech_gloves",
        "dual_leech_regen",
    )
    # Cap `avail` to the highest-impact legal SA supports on this tier so 2-swap stays < 0.5s on 24 workers.
    _CORE_2SWAP_ORDER = (
        "Efficiency II",
        "Overabundance II",
        "Supercritical",
        "Crescendo II",
        "Concentrated Area",
        "Close Combat II",
        "Rapid Attacks II",
        "Heavy Swing",
        "Execute II",
        "Execute III",
        "Vorana's Siege",
        "Elemental Armament II",
        "Elemental Focus",
        "Chaos Attunement",
        "Cold Attunement",
        "Rakiata's Flow",
        "Ice Bite II",
        "Dark Torture",
    )
    avail = [s for s in _CORE_2SWAP_ORDER if s in _SA_SWAP_POOL and s not in cur and _legal_sa([*cur[:-1], s], tier)]
    out: list[tuple[str, dict[str, Any]]] = []
    seen: set[tuple[str, ...]] = {tuple(sorted(cur))}
    for i, j in itertools.combinations(range(len(cur)), 2):
        rem = [cur[k] for k in range(len(cur)) if k != i and k != j]
        for s1, s2 in itertools.combinations(avail, 2):
            new = [*rem, s1, s2]
            if "Breachlord's Rift" in new and ("Elemental Focus" in new or "Elemental Confluence" in new):
                continue
            if "Oisin's Oath" in new and not _gp_leech:
                continue
            k = tuple(sorted(new))
            if k in seen or not _legal_sa(new, tier):
                continue
            seen.add(k)
            out.append((f"{tag_prefix}_{'+'.join(s[:4] for s in (s1, s2))}", _apply_patch(rec, _sa_patch(new, tier))))
    return out


def _bon_swap_moves(rec: Mapping[str, Any], tier: str) -> list[tuple[str, str, dict[str, Any]]]:
    """All PoE2DB-legal Blade of Night 1-swaps / 1-adds (keeping Magnified Area II coverage) at 20 quality."""
    cur = _current_bon_supports(rec, tier)
    _gp_leech = str(rec.get("gear_suffix_profile") or "balanced") in (
        "mana_leech_ring",
        "mana_leech_gloves",
        "dual_leech_regen",
    )
    pool = tuple(v7sim.BON_SUPPORT_CATALOG)
    out: list[tuple[str, str, dict[str, Any]]] = []
    seen: set[tuple[str, ...]] = {tuple(sorted(cur))}
    trials: list[list[str]] = []
    for i in range(len(cur)):
        for s in pool:
            if s not in cur:
                trials.append([*cur[:i], s, *cur[i + 1 :]])
    if len(cur) < 5:
        trials.extend([*cur, s] for s in pool if s not in cur)
    for new in trials:
        if "Breachlord's Rift" in new and ("Elemental Focus" in new or "Elemental Confluence" in new):
            continue
        if "Oisin's Oath" in new and not _gp_leech:
            continue
        k = tuple(sorted(new))
        if k in seen or not _legal_bon(new, tier):
            continue
        seen.add(k)
        out.append(
            (
                "bon",
                f"bon_{'+'.join(new)}",
                {"bon_supports_override": list(new), "bon_supports": list(new), "bon_quality": 20},
            )
        )
    return out


def _all_modeled_anoints(tier: str, allocated_nodes: Sequence[str]) -> list[str]:
    """Every anointable notable the simulator models (Chase: all; Late: all verified <= 8D, since base gear/gems >= 17D)."""
    from sebbuild_poe2.invoker import budget as inv_budget
    from sebbuild_poe2.invoker import optimizer as opt

    if tier not in ("late", "chase"):
        return opt._anoint_candidates_for_tier(tier, allocated_nodes)
    alloc = {str(n) for n in allocated_nodes}
    cap_div = 8.0 if tier == "late" else None
    names: set[str] = set()
    for nid, nd in opt.v10.RAW_NODES.items():
        if nd.get("isNotable") and nd.get("recipe") and nid not in alloc and v7sim.V7_NODE_STATS.get(nid):
            nm = str(nd.get("name") or "")
            if not nm:
                continue
            if cap_div is not None:
                c_div, _ = inv_budget.verified_anoint_cost_div(nm)
                if c_div is None or c_div > cap_div + 1e-9:
                    continue
            names.add(nm)
    return sorted(names)


def _joint_damage_moves(tier: str, rec: Mapping[str, Any]) -> list[tuple[str, str, dict[str, Any]]]:
    """Single-axis (and Spirit-compound) moves for the joint legal damage coordinate ascent: ``(group, label, patch)``."""
    from sebbuild_poe2.invoker import optimizer as opt

    out: list[tuple[str, str, dict[str, Any]]] = []
    heralds = opt._herald_modes_for_asc(rec.get("asc_nodes"), rec.get("asc_overrides"))
    _cur_wb = rec.get("weapon_base")
    _cur_oh = rec.get("oh_weapon_base")
    for wb in opt.CANDIDATE_WEAPON_BASES:
        if wb != _cur_wb:
            out.append(("weapon", f"wb_{wb}", {"weapon_base": wb}))
    for wb in ("Hexed Blade", "Honed Dagger", "Spectral Kris", "Ornate Knife", "Crescent Dagger", "Midnight Dirk"):
        if wb in opt.CANDIDATE_WEAPON_BASES and (wb != _cur_wb or wb != _cur_oh):
            out.append(("weapon_pair", f"wb_pair_{wb}", {"weapon_base": wb, "oh_weapon_base": wb}))
    for ob in (None, *opt.CANDIDATE_WEAPON_BASES):
        if ob != _cur_oh:
            out.append(("offhand", f"oh_{ob}", {"oh_weapon_base": ob}))
    alloc = [str(n) for n in (rec.get("nodes") or ())]
    for an in _all_modeled_anoints(tier, alloc):
        out.append(("anoint", f"an_{an}", {"amulet_anoint": an}))
    for gp in opt.CANDIDATE_GEAR_SUFFIX_PROFILES:
        out.append(("gear", f"gp_{gp}", {"gear_suffix_profile": gp}))
    for rp_ in opt.CANDIDATE_RUNE_PROFILES:
        if rp_ == "legacy_winters_bite":
            out.append(("rune", "rp_legacy_winters_bite", {"rune_profile": rp_, "boots_mode": "rare"}))
        else:
            out.append(("rune", f"rp_{rp_}", {"rune_profile": rp_}))
    _cur_ws = str(rec.get("weapon_style") or "triple_ele").strip().lower()
    for ws in ("triple_ele", "phys"):
        if ws != _cur_ws:
            out.append(("wstyle", f"ws_{ws}", {"weapon_style": ws}))
    _has_grace_m = opt._record_uses_grace(rec)
    for am in (
        ("amber", "lapis", "stellar", "hinekora")
        if _has_grace_m
        else ("amber", "lapis", "stellar", "solar", "hinekora")
    ):
        out.append(("amulet", f"am_{am}", {"amulet_mode": am}))
    if not _has_grace_m:
        _cur_bm = str(rec.get("body_mode_override") or "rare_garb").strip().lower()
        for b_opt in ("rare_garb", "rare_garb_spirit"):
            if b_opt != _cur_bm:
                out.append(("body", f"body_{b_opt}", {"body_mode_override": b_opt}))
    for bm in _JOINT_BOOTS_MODES:
        out.append(("boots", f"boots_{bm}", {"boots_mode": bm}))
    if tier == "chase":
        out.append(("boots", "boots_rare_legacy_trampletoe", {"boots_mode": "rare_legacy_trampletoe"}))
        for mbp in opt.CANDIDATE_MAGEBLOOD_PRESETS:
            out.append(("mageblood", f"mb_{mbp}", {"mageblood_preset": mbp}))
        _cur_belt = str(rec.get("belt_mode") or "default").strip().lower()
        for bm_belt in ("default", "headhunter"):
            if bm_belt != _cur_belt:
                out.append(("belt", f"belt_{bm_belt}", {"belt_mode": bm_belt}))
        _cur_belm = bool(rec.get("use_belmunds_bane", False))
        out.append(("ws2_belm", "belm_off" if _cur_belm else "belm_on", {"use_belmunds_bane": not _cur_belm}))
    # Spirit reservations: single toggles + compounds that free Spirit for Elemental Conflux / Her Declaration.
    spirit: list[tuple[str, dict[str, Any]]] = [
        *((f"buff_{b}", {"extra_spirit_buff": b}) for b in opt.CANDIDATE_SPIRIT_BUFFS),
        *((f"herald_{hm}", {"herald_mode": hm}) for hm in heralds),
        ("hd_on", {"use_her_decl": True}),
        ("hd_off", {"use_her_decl": False}),
        ("gd_on", {"use_ghost_dance": True}),
        ("gd_off", {"use_ghost_dance": False}),
        ("wd_on", {"use_wind_dancer": True}),
        ("wd_off", {"use_wind_dancer": False}),
        ("cl2_pr1", {"clarity_tier": 2, "precision_tier": 1}),
        ("cl1_pr1", {"clarity_tier": 1, "precision_tier": 1}),
        ("cl2_pr0", {"clarity_tier": 2, "precision_tier": 0}),
        ("cl1_pr0", {"clarity_tier": 1, "precision_tier": 0}),
        ("cl0_pr0", {"clarity_tier": 0, "precision_tier": 0}),
        ("meta_off", {"meta_trigger_mode": "none"}),
        ("meta_coea_cl1", {"meta_trigger_mode": "coea_comet", "clarity_tier": 1, "precision_tier": 0}),
        (
            "meta_coea11_cl2",
            {
                "meta_trigger_mode": "coea_comet",
                "meta_comet_supports": ["Spell Cascade"],
                "utility_gem_lv_cap": 11,
                "clarity_tier": 2,
                "precision_tier": 0,
                "use_wind_dancer": False,
                "use_ghost_dance": False,
                "use_her_decl": False,
                "use_blasphemy_curse": False,
                "blasphemy_curse": None,
                "use_blink": False,
                "blink_support_mode": "none",
                "utility_supports": {
                    **dict(rec.get("utility_supports") or {}),
                    "grim_defensive_buff": "none",
                    "gd_defensive_buff": "none",
                    "conflux_prolonged_dur": False,
                    "conflux_uhtred": "none",
                },
            },
        ),
        (
            "meta_coea11_cl1",
            {
                "meta_trigger_mode": "coea_comet",
                "meta_comet_supports": ["Spell Cascade"],
                "utility_gem_lv_cap": 11,
                "clarity_tier": 1,
                "precision_tier": 0,
                "use_wind_dancer": False,
                "use_ghost_dance": False,
                "use_her_decl": False,
                "use_blasphemy_curse": False,
                "blasphemy_curse": None,
                "use_blink": False,
                "blink_support_mode": "none",
            },
        ),
        ("blink_off", {"use_blink": False}),
        (
            "blink_noblas",
            {
                "use_blasphemy_curse": False,
                "blasphemy_curse": None,
                "use_blink": True,
                "blink_quality": 20,
                "blink_support_mode": "cdr2",
            },
        ),
        ("blas_off", {"use_blasphemy_curse": False, "blasphemy_curse": None}),
        *(
            (f"blas_{c}", {"use_blasphemy_curse": True, "blasphemy_curse": c, "blasphemy_quality": 20})
            for c in ("elemental_weakness", "despair")
        ),
        *(
            (
                f"blas_{c}_noblink",
                {
                    "use_blink": False,
                    "blink_support_mode": "none",
                    "use_blasphemy_curse": True,
                    "blasphemy_curse": c,
                    "blasphemy_quality": 20,
                },
            )
            for c in ("elemental_weakness", "despair")
        ),
    ]
    conflux_hd = {"extra_spirit_buff": "elemental_conflux", "use_her_decl": True}
    for drop_lbl, drop in (
        ("noh", {"herald_mode": "none"}),
        ("noh_nogd", {"herald_mode": "none", "use_ghost_dance": False}),
        ("noh_nogd_noblink", {"herald_mode": "none", "use_ghost_dance": False, "use_blink": False}),
        (
            "noh_nogd_noblink_nowd",
            {"herald_mode": "none", "use_ghost_dance": False, "use_blink": False, "use_wind_dancer": False},
        ),
        (
            "noh_nogd_nowd_keepblink",
            {
                "herald_mode": "none",
                "use_ghost_dance": False,
                "use_wind_dancer": False,
                "use_her_decl": False,
                "use_blasphemy_curse": False,
                "blasphemy_curse": None,
                "use_blink": True,
                "blink_quality": 20,
                "blink_support_mode": "cdr2",
            },
        ),
        (
            "noh_nogd_nowd_keepblas",
            {
                "herald_mode": "none",
                "use_ghost_dance": False,
                "use_wind_dancer": False,
                "use_her_decl": False,
                "use_blink": False,
                "use_blasphemy_curse": True,
                "blasphemy_curse": "elemental_weakness",
                "blasphemy_quality": 20,
            },
        ),
        ("nogd_noblink", {"use_ghost_dance": False, "use_blink": False}),
        ("nogd_noblink_nowd", {"use_ghost_dance": False, "use_blink": False, "use_wind_dancer": False}),
    ):
        spirit.append((f"conf_hd_{drop_lbl}", {**conflux_hd, **drop}))
        spirit.append((f"conf_{drop_lbl}", {"extra_spirit_buff": "elemental_conflux", **drop}))
    out.extend(("spirit", lbl, p) for lbl, p in spirit)
    # Priority-1 Mana Remnants (30 Spirit, 1 of 9 Skill Slots) + Blazing Critical + Whispers cast mode + Efficiency II elimination moves
    _us_cur_m = dict(rec.get("utility_supports") or {})
    _us_noeff_blz = {
        **_us_cur_m,
        "shroud_eff": "none",
        "shroud_blazing_crit": True,
        "eclipse_eff": "none",
        "whispers_eff": "none",
    }
    for _wcm_m in ("never", "eclipse_only", "on_cooldown"):
        out.append(("util_tech", f"whisp_{_wcm_m}", {"utility_supports": {**_us_cur_m, "whispers_cast_mode": _wcm_m}}))
        out.append(
            (
                "util_tech",
                f"whisp_{_wcm_m}_tireless",
                {"utility_supports": {**_us_cur_m, "whispers_cast_mode": _wcm_m, "whispers_tireless": True}},
            )
        )
        out.append(
            (
                "util_tech",
                f"shroud_blazing_noeff_{_wcm_m}",
                {"utility_supports": {**_us_noeff_blz, "whispers_cast_mode": _wcm_m}},
            )
        )
        out.append(
            (
                "util_tech",
                f"shroud_blazing_cdr_{_wcm_m}",
                {"utility_supports": {**_us_noeff_blz, "shroud_cdr": True, "whispers_cast_mode": _wcm_m}},
            )
        )
    out.append(("mana_remnants", "mr_on", {"use_mana_remnants": True, "mana_remnants_supports": None}))
    out.append(("mana_remnants", "mr_off", {"use_mana_remnants": False, "mana_remnants_supports": None}))
    for _mr_lbl, _mr_free in (
        ("mr_nowd", {"use_mana_remnants": True, "mana_remnants_supports": None, "use_wind_dancer": False}),
        ("mr_nogd", {"use_mana_remnants": True, "mana_remnants_supports": None, "use_ghost_dance": False}),
        (
            "mr_nocl",
            {"use_mana_remnants": True, "mana_remnants_supports": None, "clarity_tier": 0, "precision_tier": 0},
        ),
        ("mr_noh", {"use_mana_remnants": True, "mana_remnants_supports": None, "herald_mode": "none"}),
        (
            "mr_noblas",
            {
                "use_mana_remnants": True,
                "mana_remnants_supports": None,
                "use_blasphemy_curse": False,
                "blasphemy_curse": None,
            },
        ),
        (
            "mr_nowd_nocl",
            {"use_mana_remnants": True, "mana_remnants_supports": None, "use_wind_dancer": False, "clarity_tier": 0},
        ),
        (
            "mr_nogd_nocl",
            {"use_mana_remnants": True, "mana_remnants_supports": None, "use_ghost_dance": False, "clarity_tier": 0},
        ),
    ):
        out.append(("mana_remnants", _mr_lbl, _mr_free))
    _cur_sa_m = _current_sa_supports(rec, tier)
    _cur_bon_m = _current_bon_supports(rec, tier)
    _sa_eff_i = next((i for i, s in enumerate(_cur_sa_m) if s in ("Efficiency II", "Efficiency I")), None)
    _bon_eff_i = next((i for i, s in enumerate(_cur_bon_m) if s in ("Efficiency II", "Efficiency I")), None)
    _bon_noeff_cands: list[tuple[str, list[str]]] = []
    if str(rec.get("clear_skill_mode") or "shadow_assault") == "blade_of_night" and _bon_eff_i is not None:
        for _cand_b in (
            "Ancestral Call II",
            "Blazing Critical",
            "Close Combat II",
            "Elemental Armament II",
            "Rapid Attacks II",
            "Ice Bite II",
        ):
            if _cand_b not in _cur_bon_m:
                _tb = [*_cur_bon_m[:_bon_eff_i], _cand_b, *_cur_bon_m[_bon_eff_i + 1 :]]
                if _legal_bon(_tb, tier):
                    _bon_noeff_cands.append((_cand_b.lower().replace(" ", "")[:6], _tb))
                    if len(_bon_noeff_cands) >= 2:
                        break
    if _sa_eff_i is not None or _bon_eff_i is not None:
        _sa_reps: list[tuple[str, list[str]]] = []
        if _sa_eff_i is not None:
            for _cand_s in (
                "Close Combat II",
                "Elemental Armament II",
                "Overabundance II",
                "Crescendo II",
                "Embitter",
                "Ice Bite II",
                "Concentrated Area",
                "Elemental Focus",
                "Vorana's Siege",
                "Rigwald's Ferocity",
                "Rapid Attacks II",
                "Execute II",
            ):
                if _cand_s not in _cur_sa_m:
                    _ts = [*_cur_sa_m[:_sa_eff_i], _cand_s, *_cur_sa_m[_sa_eff_i + 1 :]]
                    if _legal_sa(_ts, tier):
                        _sa_reps.append((_cand_s.lower().replace(" ", "").replace("'", "")[:8], _ts))
                        if len(_sa_reps) >= 6:
                            break
        if not _sa_reps:
            _sa_reps = [("keep", list(_cur_sa_m))]
        _sustain_unlocks: list[tuple[str, dict[str, Any]]] = [
            ("mr_direct", {"use_mana_remnants": True, "mana_remnants_supports": None}),
            ("mr_nowd", {"use_mana_remnants": True, "mana_remnants_supports": None, "use_wind_dancer": False}),
            ("mr_nogd", {"use_mana_remnants": True, "mana_remnants_supports": None, "use_ghost_dance": False}),
            (
                "mr_nowd_nocl",
                {
                    "use_mana_remnants": True,
                    "mana_remnants_supports": None,
                    "use_wind_dancer": False,
                    "clarity_tier": 0,
                },
            ),
            ("mr_noh", {"use_mana_remnants": True, "mana_remnants_supports": None, "herald_mode": "none"}),
            (
                "mr_noblas",
                {
                    "use_mana_remnants": True,
                    "mana_remnants_supports": None,
                    "use_blasphemy_curse": False,
                    "blasphemy_curse": None,
                },
            ),
        ]
        if tier in ("late", "chase"):
            _sustain_unlocks.append(("lav_direct", {"use_lavianga": True}))
            _sustain_unlocks.append(
                (
                    "lav_mr_nowd",
                    {
                        "use_lavianga": True,
                        "use_mana_remnants": True,
                        "mana_remnants_supports": None,
                        "use_wind_dancer": False,
                    },
                )
            )
        for _u_lbl, _u_sp in _sustain_unlocks:
            for _sr_lbl, _sr_sups in _sa_reps:
                _p_m: dict[str, Any] = {
                    **_u_sp,
                    "utility_supports": _us_noeff_blz,
                }
                if _sa_eff_i is not None:
                    _p_m.update(_sa_patch(_sr_sups, tier))
                out.append(("mana_tech", f"{_u_lbl}_{_sr_lbl}", _p_m))
                for _b_lbl, _b_sups in _bon_noeff_cands:
                    _p_mb = {**_p_m, "bon_supports_override": list(_b_sups), "bon_supports": list(_b_sups)}
                    out.append(("mana_tech", f"{_u_lbl}_{_sr_lbl}_{_b_lbl}", _p_mb))
    out.append(("bonq", "bonq_20", {"bon_quality": 20}))
    _rec_asc = extract_ascendancy(rec)
    _csm_opts = (
        ("shadow_assault", "blade_of_night", "whirling_blades")
        if (_rec_asc == "acolyte_of_chayula" or str(rec.get("clear_skill_mode") or "").lower() == "whirling_blades")
        else ("shadow_assault", "blade_of_night")
    )
    for csm in _csm_opts:
        out.append(("clear_mode", f"csm_{csm}", {"clear_skill_mode": csm, "bon_quality": 20}))
    out.append(("wb_battery", "wb_battery_on", {"use_wb_glory_battery": True}))
    out.append(("wb_battery", "wb_battery_off", {"use_wb_glory_battery": False}))
    if _rec_asc == "acolyte_of_chayula":
        out.append(("boss_mode", "bm_sa", {"boss_skill_mode": "shadow_assault", "use_blade_vortex": False}))
        out.append(
            (
                "boss_mode",
                "bm_decay_bv",
                {
                    "boss_skill_mode": "chayula_decay_bv_wb",
                    "use_wb_glory_battery": True,
                    "use_blade_vortex": True,
                    "use_ethereal_knives": True,
                },
            )
        )
        # Never pair Original Sin with Despair (Original Sin overrides enemy Chaos Res to 0%).
        out.append(
            (
                "chayula_osin",
                "osin_pure_chaos",
                {
                    "ring_original_sin": True,
                    "ring_polcirkeln": False,
                    "use_despair": False,
                    "extra_spirit_buff": "attrition",
                    "use_withering_presence": True,
                    "withering_presence_prolonged": True,
                },
            )
        )
        out.append(
            (
                "chayula_osin",
                "osin_on_nodesp",
                {"ring_original_sin": True, "ring_polcirkeln": False, "use_despair": False},
            )
        )
        out.append(("chayula_osin", "osin_off_desp", {"ring_original_sin": False, "use_despair": True}))
        out.append(("chayula_osin", "osin_off", {"ring_original_sin": False, "use_despair": False}))
        _rec_nodes_c = {str(n) for n in (rec.get("jewel_base_nodes") or rec.get("nodes") or ())}
        if "59451" not in _rec_nodes_c:
            out.append(
                (
                    "chayula_blackflame",
                    "bf_ignite_wp",
                    {
                        "ring_blackflame": True,
                        "ring_original_sin": False,
                        "ring_polcirkeln": False,
                        "threads_of_chaos": "ignite",
                        "use_withering_presence": True,
                        "withering_presence_prolonged": True,
                        "use_despair": True,
                    },
                )
            )
            out.append(("chayula_blackflame", "bf_off", {"ring_blackflame": False}))
        # Withering Presence (30 Spirit) + optional Prolonged Duration II
        out.append(
            (
                "chayula_wp",
                "wp_prol",
                {"use_withering_presence": True, "withering_presence_prolonged": True, "use_wind_dancer": False},
            )
        )
        out.append(
            (
                "chayula_wp",
                "wp_bare",
                {"use_withering_presence": True, "withering_presence_prolonged": False, "use_wind_dancer": False},
            )
        )
        out.append(("chayula_wp", "wp_off", {"use_withering_presence": False, "withering_presence_prolonged": False}))
        # Into the Breach Remnant supports (`Abundant Remnants II`, `Harmonic Remnants II`, `Remnant Resonance`/`Potency`)
        _rec_an_set = {str(n) for n in (rec.get("asc_nodes") or ())}
        if "50098" in _rec_an_set or (rec.get("asc_overrides") or {}).get("chayula_waking_dream"):
            out.append(
                (
                    "chayula_itb",
                    "itb_res",
                    {"itb_supports": ["Abundant Remnants II", "Harmonic Remnants II", "Remnant Resonance"]},
                )
            )
            out.append(
                (
                    "chayula_itb",
                    "itb_pot",
                    {"itb_supports": ["Abundant Remnants II", "Harmonic Remnants II", "Remnant Potency"]},
                )
            )
        # Supported Archon of Chayula (`Chayula's Will` tornado)
        if "34567" in _rec_an_set or (rec.get("asc_overrides") or {}).get("chayula_archon"):
            out.append(
                (
                    "chayula_arch",
                    "arch_wt",
                    {
                        "archon_supports": [
                            "Prolonged Duration II",
                            "Concentrated Area",
                            "Chaos Attunement",
                            "Close Combat II",
                            "Withering Touch",
                        ]
                    },
                )
            )
            out.append(
                (
                    "chayula_arch",
                    "arch_exec2",
                    {
                        "archon_supports": [
                            "Prolonged Duration II",
                            "Concentrated Area",
                            "Chaos Attunement",
                            "Close Combat II",
                            "Execute II",
                        ]
                    },
                )
            )
            out.append(
                (
                    "chayula_arch",
                    "arch_hyb",
                    {
                        "archon_supports": [
                            "Prolonged Duration II",
                            "Concentrated Area",
                            "Chaos Attunement",
                            "Elemental Armament II",
                            "Withering Touch",
                        ]
                    },
                )
            )
        # Allow Chayula coordinate ascent to switch between key 8-pt ascendancy notable combos
        # (Herald of the Dreamer 34817, Waking Dream 50098 + Lucid Dreaming 52395, Archon 34567,
        # Order of the Keepers 18826, Shared Teachings 41076, Chayula's Gift 59759).
        _cha_all = [
            a for a in opt.get_monk_ascendancies(include_all_monk=True) if a.get("ascendancy") == "acolyte_of_chayula"
        ]
        _cur_asc_k = str(rec.get("ascendancy_key") or "")
        for _c_lbl_m, _c_req_m in (
            ("dr_br_lu_ar", {"34817", "50098", "52395", "34567"}),
            ("gf_br_lu_ar", {"59759", "50098", "52395", "34567"}),
            ("dr_br_lu_tc", {"34817", "50098", "52395", "3781"}),
            ("sp_br_lu_tc", {"25781", "50098", "52395", "3781"}),
            ("dr_sp_br_lu", {"34817", "25781", "50098", "52395"}),
        ):
            _am = next((a for a in _cha_all if _c_req_m <= set(a["asc_nodes"])), None)
            if _am is not None and _am["key"] != _cur_asc_k:
                out.append(
                    (
                        "asc_branch",
                        f"asc_{_c_lbl_m}",
                        {
                            "ascendancy": "acolyte_of_chayula",
                            "ascendancy_key": _am["key"],
                            "asc_nodes": list(_am["asc_nodes"]),
                            "asc_overrides": dict(_am["asc_overrides"]),
                        },
                    )
                )
    _bv_can_fire = (
        str(rec.get("boss_skill_mode") or "shadow_assault") == "chayula_decay_bv_wb"
        or str(rec.get("clear_skill_mode") or "") == "whirling_blades"
    )
    if _bv_can_fire:
        out.append(("bv", "bv_on", {"use_blade_vortex": True}))
    if bool(rec.get("use_blade_vortex", False)):
        out.append(("bv", "bv_off", {"use_blade_vortex": False}))
    us_cur_vol = dict(rec.get("utility_supports") or {})
    out.append(("vol", "vol_shroud_on", {"use_volatile_shades": True}))
    out.append(("vol", "vol_shroud_off", {"use_volatile_shades": False}))
    out.append(("vol", "vol_shroud_on_cap4", {"use_volatile_shades": True, "shroud_gem_lv_cap": 4}))
    out.append(("vol", "vol_shroud_on_cap1", {"use_volatile_shades": True, "shroud_gem_lv_cap": 1}))
    out.append(
        (
            "vol",
            "vol_shroud_on_eff2",
            {"use_volatile_shades": True, "utility_supports": {**us_cur_vol, "shroud_eff": "eff2"}},
        )
    )
    us_noeff_sh = {**us_cur_vol, "shroud_eff": "none", "shroud_cdr": True}
    for _shc_m in (1, 4, 7, 9, 10, 12, 14, 16, 18, 20, None):
        out.append(("vol", f"shroud_cap_{_shc_m}", {"shroud_gem_lv_cap": _shc_m}))
    for _shc_ne in (1, 4, 9, 14, 16, 20, None):
        out.append(
            ("vol", f"shroud_cap_{_shc_ne}_noeff", {"shroud_gem_lv_cap": _shc_ne, "utility_supports": us_noeff_sh})
        )
    _cur_bon_ef = list(rec.get("bon_supports") or ())
    if str(rec.get("clear_skill_mode") or "") == "blade_of_night" and "Elemental Focus" in _cur_bon_ef:
        # Dropping Elemental Focus from BoN unlocks ailments/Mana Remnants during clear so higher Shroud caps stay 0-OOM!
        _bon_no_ef = [s for s in _cur_bon_ef if s != "Elemental Focus"]
        for _shc_ef in (None, 20, 18, 16, 14):
            out.append(
                (
                    "vol",
                    f"bon_drop_ef_shcap_{_shc_ef}",
                    {
                        "bon_supports": list(_bon_no_ef),
                        "bon_supports_override": list(_bon_no_ef),
                        "shroud_gem_lv_cap": _shc_ef,
                    },
                )
            )
    out.append(("vol", "shroud_eff2", {"utility_supports": {**us_cur_vol, "shroud_eff": "eff2"}}))
    if tier == "late":
        out.append(("flask", "lavianga_on", {"use_lavianga": True}))
        out.append(("flask", "lavianga_off", {"use_lavianga": False}))
        us_cur = dict(rec.get("utility_supports") or {})
        us_4l = {**us_cur, "shroud_resilient": False, "shroud_deatheater": False, "shroud_mag_area": False}
        # Dropping Shroud from 5 supports (0.77D Perfect Jeweller's Orb) to 4 supports (0.015D Greater)
        # frees ~0.75D under the 25D Late cap for stronger anoints or 3-mod jewels at zero DPS loss!
        if bool(rec.get("use_volatile_shades", False)) or bool(us_cur.get("shroud_resilient", False)):
            out.append(("vol", "shroud_4link", {"use_volatile_shades": False, "utility_supports": us_4l}))
            for _an_v in ("Reaving", "Celestial Concoction", "Precision Salvo", "Locked On", "Blade Flurry"):
                out.append(
                    (
                        "vol",
                        f"sh4l_an_{_an_v}",
                        {"use_volatile_shades": False, "utility_supports": us_4l, "amulet_anoint": _an_v},
                    )
                )
            out.append(
                (
                    "vol",
                    "sh4l_blas_ew",
                    {
                        "use_volatile_shades": False,
                        "utility_supports": us_4l,
                        "use_blink": False,
                        "blink_support_mode": "none",
                        "use_blasphemy_curse": True,
                        "blasphemy_curse": "elemental_weakness",
                        "blasphemy_quality": 20,
                    },
                )
            )
    out.extend(_sa_swap_moves(rec, tier))
    if tier == "chase":
        _cur_sa_o = _current_sa_supports(rec, tier)
        _eff_idx = next((i for i, s in enumerate(_cur_sa_o) if s in ("Efficiency II", "Efficiency I")), None)
        if _eff_idx is not None and "Oisin's Oath" not in _cur_sa_o:
            _sa_oisin = list(_cur_sa_o)
            _sa_oisin[_eff_idx] = "Oisin's Oath"
            out.append(
                (
                    "oisin_sustain",
                    "oisin_sa_ring_lav",
                    {
                        "sa_supports_override": list(_sa_oisin),
                        "gear_suffix_profile": "mana_leech_ring",
                        "use_lavianga": True,
                    },
                )
            )
            out.append(
                (
                    "oisin_sustain",
                    "oisin_sa_dual_nolav",
                    {
                        "sa_supports_override": list(_sa_oisin),
                        "gear_suffix_profile": "dual_leech_regen",
                        "use_lavianga": False,
                    },
                )
            )
    if str(rec.get("clear_skill_mode") or "shadow_assault") == "blade_of_night":
        out.extend(_bon_swap_moves(rec, tier))
    if str(rec.get("meta_trigger_mode") or "none").lower() in ("coea_comet", "coc_comet"):
        for _ucap in (None, 11, 12, 13, 14, 15, 16):
            if rec.get("utility_gem_lv_cap") != _ucap:
                out.append(("meta_cap", f"meta_cap_{_ucap}", {"utility_gem_lv_cap": _ucap}))
        for _ms_lbl, _ms_val in (
            ("casc", ["Spell Cascade"]),
            ("be2_casc", ["Boundless Energy II", "Spell Cascade"]),
        ):
            if list(rec.get("meta_comet_supports") or []) != _ms_val:
                out.append(("meta_sups", f"meta_sups_{_ms_lbl}", {"meta_comet_supports": list(_ms_val)}))
    for patch in opt._iter_monk_open_option_patches(rec):
        out.append(("open", f"open_{sorted(patch.items())}", dict(patch)))
    out.extend(_jewel_moves(tier, rec))
    return out


def _tree_swap_moves(
    rec: Mapping[str, Any], *, include_cycle_nodes: bool = False
) -> list[tuple[str, str, dict[str, Any]]]:
    """Legal 1-for-1 passive swaps (connected, bloat-free, jewel sockets kept) around ``rec``.

    Includes BOTH:
    1) Standard removals (deg-1 leaves, plus non-articulation cycle nodes when ``include_cycle_nodes=True``)
       paired with any non-attribute frontier neighbor of ``base - {rem}``.
    2) Reconnecting bridge replacements: removing an articulation node ``rem`` whose removal splits
       ``(base - {rem}) | {START_ID}`` into ``k >= 2`` components and replacing it with any node ``add``
       adjacent to every component so ``(base - {rem}) | {add}`` stays connected (e.g., ``8975 -> 4157``,
       ``8975 -> 32545``, ``8975 -> 21336``).
    """
    from sebbuild_poe2.invoker import optimizer as opt

    v10 = opt.v10
    base = {str(n) for n in (rec.get("jewel_base_nodes") or rec.get("nodes") or ())}
    if not base:
        return []
    disc = {str(n) for n in (rec.get("disconnected_nodes") or ())}
    root = v10.START_ID
    adj = v10.ADJ
    full = base | {root}
    out: list[tuple[str, str, dict[str, Any]]] = []
    seen_pairs: set[tuple[str, str]] = set()
    leaves: list[str] = []
    for n in sorted(base, key=int):
        if n in v10.JEWEL_NODES:
            continue
        deg_n = sum(1 for w in adj.get(n, ()) if w in full)
        if deg_n <= 1:
            leaves.append(n)
            continue
        rest = base - {n}
        rest_full = rest | {root}
        # Find connected components of rest_full; if 1 component, n is a cycle node; if >=2, n is a bridge node.
        unvisited = set(rest_full)
        comps: list[set[str]] = []
        while unvisited:
            start = next(iter(unvisited))
            comp = {start}
            stack = [start]
            unvisited.remove(start)
            while stack:
                u = stack.pop()
                for w in adj.get(u, ()):
                    if w in unvisited:
                        unvisited.remove(w)
                        comp.add(w)
                        stack.append(w)
            comps.append(comp)
        if len(comps) == 1:
            if include_cycle_nodes:
                leaves.append(n)
            continue
        # Bridge node `n`: any replacement `add` adjacent to ALL components reconnects the tree cleanly!
        cand_adds: set[str] | None = None
        for comp in comps:
            ext: set[str] = set()
            for u in comp:
                for w in adj.get(u, ()):
                    if w not in rest_full and w != n and w not in disc:
                        ext.add(w)
            cand_adds = ext if cand_adds is None else (cand_adds & ext)
            if not cand_adds:
                break
        if cand_adds:
            for add in sorted(cand_adds, key=int):
                if add in _core_scoring.BANNED_PLAYFEEL_KEYSTONES:
                    continue
                nd = v10.RAW_NODES.get(add) or {}
                if (
                    nd.get("stats")
                    and not nd.get("ascendancyName")
                    and add in opt._SORTED_ADJ_KEYS
                    and (n, add) not in seen_pairs
                ):
                    seen_pairs.add((n, add))
                    out.append((f"tree:{n}", f"tree_{n}_{add}", {"_tree_swap": (n, add)}))
    for leaf in leaves:
        rest = base - {leaf}
        rest_full = rest | {root}
        adds: set[str] = set()
        for u in rest_full:
            for w in adj.get(u, ()):
                # A newly added Attribute node is never needed for connectivity (``rest`` is already connected), so
                # it is always dead / cycle Attribute bloat: skip it without running the full bloat scan.
                if (
                    w in rest_full
                    or w == leaf
                    or w in disc
                    or w in v10.ATTR_NODES
                    or w in _core_scoring.BANNED_PLAYFEEL_KEYSTONES
                ):
                    continue
                nd = v10.RAW_NODES.get(w) or {}
                if nd.get("stats") and not nd.get("ascendancyName") and w in opt._SORTED_ADJ_KEYS:
                    adds.add(w)
        # Attribute-bloat of each swapped tree is audited in the parallel evaluation worker (``tree_audit``).
        for add in sorted(adds, key=int):
            if (leaf, add) not in seen_pairs:
                seen_pairs.add((leaf, add))
                out.append((f"tree:{leaf}", f"tree_{leaf}_{add}", {"_tree_swap": (leaf, add)}))

    # 3) Multi-node internal Attribute bridge compression (2..4 connected Attribute nodes -> shorter or
    #    fewer-Attribute reconnecting bridge, refilling any saved points with top-heuristic frontier stat nodes).
    from sebbuild_poe2.core import tree_opt_helpers as _toh

    _bridge_cands = _toh.find_attribute_bridge_replacements(
        base,
        root,
        adj,
        v10.ATTR_NODES,
        max_k=4,
        protected=v10.JEWEL_NODES,
        forbidden=disc,
    )
    _seen_multi: set[tuple[tuple[str, ...], tuple[str, ...]]] = set()
    for bc in _bridge_cands:
        if len(bc.drop_nodes) == 1 and len(bc.add_nodes) == 1:
            continue  # Already covered by 1-for-1 reconnecting bridge swaps above
        drop_t = bc.drop_nodes
        add_base = bc.add_nodes
        if bc.points_saved == 0:
            if not all(
                (v10.RAW_NODES.get(a) or {}).get("stats")
                and not (v10.RAW_NODES.get(a) or {}).get("ascendancyName")
                and a in opt._SORTED_ADJ_KEYS
                for a in add_base
            ):
                continue
            mk = (drop_t, add_base)
            if mk not in _seen_multi:
                _seen_multi.add(mk)
                pairs = tuple(zip(drop_t, add_base, strict=True))
                grp = f"bridge:{'_'.join(drop_t)}"
                out.append((grp, f"bridge_{'_'.join(drop_t)}_to_{'_'.join(add_base)}", {"_tree_swaps": pairs}))
        elif bc.points_saved > 0:
            # Greedily refill `points_saved` freed points from top-heuristic legal non-Attribute frontier nodes
            # (also try a handful of top-ranked 1st-pick variants so coordinate ascent sees the best DPS/ES fill).
            cur_bb = (base - set(drop_t)) | set(add_base)
            V_bb = cur_bb | {root}
            fr_scored: list[tuple[float, str]] = []
            for u in V_bb:
                for w in adj.get(u, ()):
                    if w in V_bb or w in disc or w in v10.ATTR_NODES or w in drop_t:
                        continue
                    nd = v10.RAW_NODES.get(w) or {}
                    if nd.get("stats") and not nd.get("ascendancyName") and w in opt._SORTED_ADJ_KEYS:
                        fr_scored.append((float(opt._invoker_node_heuristic(w)), w))
            fr_dedup: list[str] = []
            _seen_fw: set[str] = set()
            for _, w in sorted(fr_scored, key=lambda x: (-x[0], int(x[1]))):
                if w not in _seen_fw:
                    _seen_fw.add(w)
                    fr_dedup.append(w)
            n_need = bc.points_saved
            top_k = 10 if n_need == 1 else (6 if n_need == 2 else 4)
            # Generate top refill tuples of exact length `n_need`
            refill_opts: list[tuple[str, ...]] = []
            if n_need == 1:
                refill_opts = [(w,) for w in fr_dedup[:top_k]]
            else:
                for first_w in fr_dedup[:top_k]:
                    picked = [first_w]
                    cur_f = cur_bb | {first_w}
                    while len(picked) < n_need:
                        Vf = cur_f | {root}
                        best_nx: tuple[float, str] | None = None
                        for u in Vf:
                            for w in adj.get(u, ()):
                                if w in Vf or w in disc or w in v10.ATTR_NODES or w in drop_t:
                                    continue
                                nd = v10.RAW_NODES.get(w) or {}
                                if nd.get("stats") and not nd.get("ascendancyName") and w in opt._SORTED_ADJ_KEYS:
                                    hv = float(opt._invoker_node_heuristic(w))
                                    if best_nx is None or hv > best_nx[0]:
                                        best_nx = (hv, w)
                        if best_nx is None:
                            break
                        picked.append(best_nx[1])
                        cur_f.add(best_nx[1])
                    if len(picked) == n_need:
                        refill_opts.append(tuple(picked))
            for rf in refill_opts:
                full_add = tuple(sorted(set(add_base) | set(rf), key=int))
                if len(full_add) != len(drop_t):
                    continue
                mk = (drop_t, full_add)
                if mk not in _seen_multi:
                    _seen_multi.add(mk)
                    pairs = tuple(zip(drop_t, full_add, strict=True))
                    grp = f"bridge:{'_'.join(drop_t)}"
                    out.append((grp, f"bridge_{'_'.join(drop_t)}_to_{'_'.join(full_add)}", {"_tree_swaps": pairs}))
    return out


def _tree_pair_extension_moves(
    rec: Mapping[str, Any], *, objective: str = "boss"
) -> list[tuple[str, str, dict[str, Any]]]:
    """Legal 2-for-2 passive swaps: remove a 2-node leaf stub or weak leaf pair, add a 2-node notable extension."""
    from sebbuild_poe2.invoker import optimizer as opt

    v10 = opt.v10
    base = {str(n) for n in (rec.get("jewel_base_nodes") or rec.get("nodes") or ())}
    if len(base) < 4:
        return []
    disc = {str(n) for n in (rec.get("disconnected_nodes") or ())}
    root = v10.START_ID
    full = base | {root}
    adj = v10.ADJ

    # 1. Removable 2-node pairs:
    #    (a) 2-node leaf stubs (leaf -> deg-2 parent),
    #    (b) weak leaf pairs: weakest deg-1 leaves AND balanced (1 defense leaf + 1 offense leaf) pairs so
    #        replacing a defense leaf with an ES/MS extension preserves POOL_FLOORS!
    deg = {n: sum(1 for w in adj.get(n, ()) if w in full) for n in base}
    leaves = sorted(
        (n for n in base if deg[n] <= 1 and n not in v10.JEWEL_NODES and n != root),
        key=lambda n: (opt._invoker_node_heuristic(n), int(n)),
    )
    rem_pairs: list[tuple[str, str]] = []
    seen_rem: set[tuple[str, str]] = set()

    def _add_rem_pair(a: str, b: str) -> None:
        if a == b:
            return
        pair = (a, b) if int(a) < int(b) else (b, a)
        if pair not in seen_rem:
            seen_rem.add(pair)
            rem_pairs.append(pair)

    stub_pairs: list[tuple[str, str]] = []
    for leaf in leaves:
        nbs = [w for w in adj.get(leaf, ()) if w in base]
        if len(nbs) == 1:
            par = nbs[0]
            if par not in v10.JEWEL_NODES and par != root and deg.get(par, 0) == 2:
                _add_rem_pair(leaf, par)
                stub = (leaf, par) if int(leaf) < int(par) else (par, leaf)
                if stub not in stub_pairs:
                    stub_pairs.append(stub)
    weak_leaves = leaves[:5]
    for i in range(len(weak_leaves)):
        for j in range(i + 1, len(weak_leaves)):
            _add_rem_pair(weak_leaves[i], weak_leaves[j])
    # Defense-vs-offense balanced pairs (crucial when swapping into ES+MS extensions like 17367->53941 Shimmering!).
    def_leaves = [
        n
        for n in leaves
        if float(v7sim.V7_NODE_STATS.get(n, {}).get("es_pct", 0.0) or 0.0) > 0.0
        or float(v7sim.V7_NODE_STATS.get(n, {}).get("evasion_pct", 0.0) or 0.0) > 0.0
        or float(v7sim.V7_NODE_STATS.get(n, {}).get("spectral_ward", 0.0) or 0.0) > 0.0
        or float(v7sim.V7_NODE_STATS.get(n, {}).get("flat_life", 0.0) or 0.0) > 0.0
        or float(v7sim.V7_NODE_STATS.get(n, {}).get("spirit_res_eff", 0.0) or 0.0) > 0.0
    ]
    def_set = set(def_leaves)
    off_leaves = [n for n in leaves if n not in def_set]
    bal_pairs: list[tuple[str, str]] = []
    for dl in def_leaves[:4]:
        for ol in off_leaves[:5]:
            pair = (dl, ol) if int(dl) < int(ol) else (ol, dl)
            if pair not in seen_rem:
                seen_rem.add(pair)
                bal_pairs.append(pair)
    rem_pairs.sort(
        key=lambda p: (opt._invoker_node_heuristic(p[0]) + opt._invoker_node_heuristic(p[1]), int(p[0]), int(p[1]))
    )
    bal_pairs.sort(
        key=lambda p: (opt._invoker_node_heuristic(p[0]) + opt._invoker_node_heuristic(p[1]), int(p[0]), int(p[1]))
    )
    selected_rem: list[tuple[str, str]] = []
    for p in [*stub_pairs, *rem_pairs[:6], *bal_pairs[:6]]:
        if p not in selected_rem:
            selected_rem.append(p)
    # On clear reference ascent, overkill pure-damage leaves (0 defense, 0 MS/AS/AoE/CDR/Falcon) can be dropped in
    # ANY pair to fund 2-node clear-speed extensions (e.g. 24070->58397 Proficiency for Falcon AS or 17367->53941
    # Shimmering MS) without relying on boss-heuristic leaf order (which can misrank radius-jewel or crit-multi leaves).
    clear_dmg_pairs: list[tuple[str, str]] = []
    if objective == "clear":
        pure_dmg_leaves = [
            n
            for n in off_leaves
            if float(v7sim.V7_NODE_STATS.get(n, {}).get("move_speed", 0.0) or 0.0) <= 0.0
            and float(v7sim.V7_NODE_STATS.get(n, {}).get("attack_speed", 0.0) or 0.0) <= 0.0
            and float(v7sim.V7_NODE_STATS.get(n, {}).get("skill_speed", 0.0) or 0.0) <= 0.0
            and float(v7sim.V7_NODE_STATS.get(n, {}).get("as_not_low_mana", 0.0) or 0.0) <= 0.0
            and float(v7sim.V7_NODE_STATS.get(n, {}).get("inc_area", 0.0) or 0.0) <= 0.0
            and float(v7sim.V7_NODE_STATS.get(n, {}).get("inc_aoe", 0.0) or 0.0) <= 0.0
            and float(v7sim.V7_NODE_STATS.get(n, {}).get("falcon_technique", 0.0) or 0.0) <= 0.0
            and float(v7sim.V7_NODE_STATS.get(n, {}).get("cdr", 0.0) or 0.0) <= 0.0
        ]
        # Cap at 12 pure-damage leaves (<= 66 pairs) paired ONLY against the top clear-speed extensions below.
        for i in range(min(12, len(pure_dmg_leaves))):
            for j in range(i + 1, min(12, len(pure_dmg_leaves))):
                a, b = pure_dmg_leaves[i], pure_dmg_leaves[j]
                pair = (a, b) if int(a) < int(b) else (b, a)
                clear_dmg_pairs.append(pair)

        # Also include 2-node pure-damage leaf stubs (leaf -> deg-2 parent, e.g. Shock Effect pairs on Phys/Chaos
        # builds) so removing a dead 2-node damage branch can fund a 2-node MS/AS extension like Shimmering!
        def _is_pure_dmg_node(nid_c: str) -> bool:
            st_c = v7sim.V7_NODE_STATS.get(nid_c, {})
            return (
                nid_c not in def_set
                and float(st_c.get("es_pct", 0.0) or 0.0) <= 0.0
                and float(st_c.get("evasion_pct", 0.0) or 0.0) <= 0.0
                and float(st_c.get("spectral_ward", 0.0) or 0.0) <= 0.0
                and float(st_c.get("flat_life", 0.0) or 0.0) <= 0.0
                and float(st_c.get("spirit_res_eff", 0.0) or 0.0) <= 0.0
                and float(st_c.get("move_speed", 0.0) or 0.0) <= 0.0
                and float(st_c.get("attack_speed", 0.0) or 0.0) <= 0.0
                and float(st_c.get("skill_speed", 0.0) or 0.0) <= 0.0
                and float(st_c.get("as_not_low_mana", 0.0) or 0.0) <= 0.0
                and float(st_c.get("inc_area", 0.0) or 0.0) <= 0.0
                and float(st_c.get("inc_aoe", 0.0) or 0.0) <= 0.0
                and float(st_c.get("falcon_technique", 0.0) or 0.0) <= 0.0
                and float(st_c.get("cdr", 0.0) or 0.0) <= 0.0
            )

        for leaf in pure_dmg_leaves[:12]:
            nbs_l = [w for w in adj.get(leaf, ()) if w in base]
            if len(nbs_l) == 1:
                par_l = nbs_l[0]
                if (
                    par_l not in v10.JEWEL_NODES
                    and par_l != root
                    and deg.get(par_l, 0) == 2
                    and _is_pure_dmg_node(par_l)
                ):
                    stub = (leaf, par_l) if int(leaf) < int(par_l) else (par_l, leaf)
                    if stub not in clear_dmg_pairs:
                        clear_dmg_pairs.append(stub)
    if not selected_rem and not clear_dmg_pairs:
        return []

    # 2. Addable 2-node connected extensions (a1 -> a2) where a1 borders ``full`` and a2 is a Notable.
    has_falcon = "31172" in base
    ext_map: dict[tuple[str, str], float] = {}
    ms_aoe_exts: dict[tuple[str, str], float] = {}
    for u in sorted(full, key=int):
        for a1 in adj.get(u, ()):
            if a1 in full or a1 in disc or a1 not in opt._SORTED_ADJ_KEYS:
                continue
            nd1 = v10.RAW_NODES.get(a1) or {}
            if not nd1.get("stats") or nd1.get("ascendancyName") or nd1.get("isKeystone"):
                continue
            h1 = opt._invoker_node_heuristic(a1)
            st1 = v7sim.V7_NODE_STATS.get(a1, {})
            for a2 in adj.get(a1, ()):
                if a2 in full or a2 == a1 or a2 in disc or a2 in v10.ATTR_NODES or a2 not in opt._SORTED_ADJ_KEYS:
                    continue
                nd2 = v10.RAW_NODES.get(a2) or {}
                if not nd2.get("stats") or nd2.get("ascendancyName") or nd2.get("isKeystone"):
                    continue
                if not nd2.get("isNotable"):
                    continue
                key = (a1, a2)
                sc = h1 + opt._invoker_node_heuristic(a2)
                if key not in ext_map or sc > ext_map[key]:
                    ext_map[key] = sc
                st2 = v7sim.V7_NODE_STATS.get(a2, {})
                ms_val = float(st1.get("move_speed", 0.0) or 0.0) + float(st2.get("move_speed", 0.0) or 0.0)
                aoe_val = (
                    float(st1.get("inc_aoe", 0.0) or 0.0)
                    + float(st1.get("inc_area", 0.0) or 0.0)
                    + float(st2.get("inc_aoe", 0.0) or 0.0)
                    + float(st2.get("inc_area", 0.0) or 0.0)
                )
                as_val = (
                    float(st1.get("attack_speed", 0.0) or 0.0)
                    + float(st1.get("skill_speed", 0.0) or 0.0)
                    + float(st2.get("attack_speed", 0.0) or 0.0)
                    + float(st2.get("skill_speed", 0.0) or 0.0)
                )
                cdr_val = float(st1.get("cdr", 0.0) or 0.0) + float(st2.get("cdr", 0.0) or 0.0)
                dex_val = float(st1.get("dex", 0.0) or 0.0) + float(st2.get("dex", 0.0) or 0.0)
                falcon_as = (dex_val / 20.0) if has_falcon else 0.0
                if ms_val > 0.0 or aoe_val >= 15.0 or as_val > 0.0 or cdr_val > 0.0 or falcon_as >= 1.0:
                    ms_sc = ms_val * 25.0 + as_val * 8.0 + falcon_as * 8.0 + cdr_val * 4.0 + aoe_val * 1.5 + sc
                    if key not in ms_aoe_exts or ms_sc > ms_aoe_exts[key]:
                        ms_aoe_exts[key] = ms_sc
    if not ext_map:
        return []
    top_exts = sorted(ext_map, key=lambda k: (-ext_map[k], int(k[1]), int(k[0])))[:12]
    clear_speed_exts: list[tuple[str, str]] = []
    if objective in ("clear", "fun", "fun_score") and ms_aoe_exts:
        clear_speed_exts = sorted(ms_aoe_exts, key=lambda k: (-ms_aoe_exts[k], int(k[1]), int(k[0])))[:4]
        for k_ms in clear_speed_exts:
            if k_ms not in top_exts:
                top_exts.append(k_ms)

    out: list[tuple[str, str, dict[str, Any]]] = []
    seen_moves: set[tuple[str, str, str, str]] = set()
    for r1, r2 in selected_rem:
        rest_full = (base - {r1, r2}) | {root}
        for a1, a2 in top_exts:
            if not any(w in rest_full for w in adj.get(a1, ())):
                continue
            mk = (r1, r2, a1, a2)
            if mk in seen_moves:
                continue
            seen_moves.add(mk)
            out.append(
                (
                    f"tree2:{r1}_{r2}",
                    f"tree2_{r1}_{r2}_to_{a1}_{a2}",
                    {"_tree_swaps": ((r1, a1), (r2, a2))},
                )
            )
    if clear_dmg_pairs and clear_speed_exts:
        for r1, r2 in clear_dmg_pairs:
            rest_full = (base - {r1, r2}) | {root}
            for a1, a2 in clear_speed_exts[:3]:
                if not any(w in rest_full for w in adj.get(a1, ())):
                    continue
                mk = (r1, r2, a1, a2)
                if mk in seen_moves:
                    continue
                seen_moves.add(mk)
                out.append(
                    (
                        f"tree2:{r1}_{r2}",
                        f"tree2_{r1}_{r2}_to_{a1}_{a2}",
                        {"_tree_swaps": ((r1, a1), (r2, a2))},
                    )
                )
    return out


_TREE_AUDIT_KEY = "_fcs_tree_audit"


def _tree_socket_and_branch_exchange_moves(
    rec: Mapping[str, Any], *, objective: str = "boss"
) -> list[tuple[str, str, dict[str, Any]]]:
    """Multi-node jewel-socket relocations & whole-branch exchanges so coordinate ascent escapes travel snakes."""
    from sebbuild_poe2.invoker import optimizer as opt
    from sebbuild_poe2.invoker import passive_search as ps

    v10 = opt.v10
    base = {str(n) for n in (rec.get("jewel_base_nodes") or rec.get("nodes") or ())}
    if len(base) < 10:
        return []
    disc = {str(n) for n in (rec.get("disconnected_nodes") or ())}
    root = v10.START_ID
    granted = {str(rec.get("amulet_anoint") or "")}
    for jw in rec.get("jewel_loadout") or ():
        if isinstance(jw, Mapping):
            granted.update(str(x) for x in (jw.get("notables") or ()))

    targets: set[str] = set()
    for nid, nd in v10.EFF_NODES.items():
        if nid in base or nid in disc or nid == root:
            continue
        if (
            nid in v10.VALID
            and nd.get("isNotable")
            and not nd.get("isMastery")
            and not nd.get("isKeystone")
            and not nd.get("ascendancyName")
            and str(nd.get("name") or "") not in granted
        ):
            targets.add(nid)

    out: list[tuple[str, str, dict[str, Any]]] = []
    seen_sets: set[frozenset[str]] = {frozenset(base)}

    # 1. Jewel-socket relocation + travel-snake pruning (e.g., 8-node snake to 31683 -> 0-travel 25809/22613!)
    cur_attr_n = sum(1 for n in base if n in v10.ATTR_NODES)
    cur_gp = str(rec.get("gear_suffix_profile") or "balanced").strip().lower()
    cur_am = str(rec.get("amulet_mode") or "amber").strip().lower()
    _gp_base = cur_gp.split("+", 1)[0]
    sock_cands = ps._generate_socket_relocation_candidates(
        dict(rec), base, targets, max_socket_hops=6, max_per_socket=4
    )
    for idx_s, (cand_set, cand_jws) in enumerate(sock_cands[:10]):
        if cand_set in seen_sets:
            continue
        seen_sets.add(cand_set)
        old_s = sorted((base - cand_set) & v10.JEWEL_NODES, key=int)
        new_s = sorted((cand_set - base) & v10.JEWEL_NODES, key=int)
        lbl = f"sock_reloc_{'_'.join(old_s)}_to_{'_'.join(new_s)}_{idx_s}"
        sorted_c = tuple(sorted(cand_set, key=int))
        out.append(
            (
                "tree_branch",
                lbl,
                {
                    "_tree_replace_nodes": sorted_c,
                    "jewel_loadout": cand_jws,
                },
            )
        )
        # Coupled saddle-point escape: when relocating a socket or cutting a snake drops Attribute travel nodes,
        # pair it with decoupled gear +INT suffixes that PRESERVE Ring2's +30 DEX (`+int_gloves`, `+int_amulet`,
        # `+int_gloves+int_amulet` + `lapis`/`stellar`) so INT-capped builds can immediately drop the travel snake!
        new_attr_n = sum(1 for n in cand_set if n in v10.ATTR_NODES)
        if new_attr_n < cur_attr_n and _gp_base in ("helm_ruin", "helm_crit", "balanced"):
            am_lapis_patch = {"amulet_mode": "lapis"} if cur_am == "amber" else {}
            am_stellar_patch = {"amulet_mode": "stellar"} if cur_am == "amber" else {}
            out.append(
                (
                    "tree_branch",
                    f"{lbl}_intgl_lapis",
                    {
                        "_tree_replace_nodes": sorted_c,
                        "jewel_loadout": cand_jws,
                        "gear_suffix_profile": f"{_gp_base}+int_gloves",
                        **am_lapis_patch,
                    },
                )
            )
            out.append(
                (
                    "tree_branch",
                    f"{lbl}_intam_lapis",
                    {
                        "_tree_replace_nodes": sorted_c,
                        "jewel_loadout": cand_jws,
                        "gear_suffix_profile": f"{_gp_base}+int_amulet",
                        **am_lapis_patch,
                    },
                )
            )
            if cur_attr_n - new_attr_n >= 4:
                out.append(
                    (
                        "tree_branch",
                        f"{lbl}_intglam_lapis",
                        {
                            "_tree_replace_nodes": sorted_c,
                            "jewel_loadout": cand_jws,
                            "gear_suffix_profile": f"{_gp_base}+int_gloves+int_amulet",
                            **am_lapis_patch,
                        },
                    )
                )
                out.append(
                    (
                        "tree_branch",
                        f"{lbl}_intgl_stellar",
                        {
                            "_tree_replace_nodes": sorted_c,
                            "jewel_loadout": cand_jws,
                            "gear_suffix_profile": f"{_gp_base}+int_gloves",
                            **am_stellar_patch,
                        },
                    )
                )

    # 2. Whole-branch multi-node non-jewel spur exchange via `core.tree_opt_helpers.find_leaf_spurs`
    adj = v10.ADJ
    spurs = toh.find_leaf_spurs(
        base,
        root=root,
        adj=adj,
        jewel_nodes=v10.JEWEL_NODES,
        raw_nodes=v10.RAW_NODES,
        min_len=3,
        max_len=7,
    )
    # Prioritize spurs with highest Attribute-node share or lowest average heuristic
    spurs.sort(
        key=lambda sp_s: (
            -sum(1 for x in sp_s if x in v10.ATTR_NODES) / len(sp_s),
            sum(opt._invoker_node_heuristic(x) for x in sp_s) / len(sp_s),
        )
    )
    top_tgts = sorted(targets, key=lambda n: (-opt._invoker_node_heuristic(n), int(n)))[:6]
    for sp_idx, spur in enumerate(spurs[:2]):
        rest = base - spur
        if not _connected_from_root(rest, root, adj):
            continue
        freed = len(spur)
        # Reinvest freed points into top frontier nodes (objective-aligned) or shortest path to top unallocated notables
        for mode_i, def_bias in ((0, False), (1, objective == "fun")):
            ns = set(rest)
            for _ in range(freed):
                full_c = ns | {root}
                cands_f = [
                    nb
                    for u in full_c
                    for nb in adj.get(u, ())
                    if nb not in full_c
                    and nb not in disc
                    and nb not in spur
                    and nb not in v10.ATTR_NODES
                    and nb not in v10.JEWEL_NODES
                    and (v10.RAW_NODES.get(nb) or {}).get("stats")
                    and not (v10.RAW_NODES.get(nb) or {}).get("isKeystone")
                    and not (v10.RAW_NODES.get(nb) or {}).get("isMastery")
                    and not (v10.RAW_NODES.get(nb) or {}).get("ascendancyName")
                    and str((v10.RAW_NODES.get(nb) or {}).get("name") or "") not in granted
                    and not ps._is_dead_category_node(nb, dict(rec))
                ]
                if not cands_f:
                    break

                def _sc_f(nid_f: str, _db: bool = def_bias) -> float:
                    h = float(opt._invoker_node_heuristic(nid_f))
                    if _db:
                        st = v7sim.V7_NODE_STATS.get(nid_f) or {}
                        h += 3.0 * float(st.get("es_pct", 0.0) or 0.0) + 15.0 * float(st.get("move_speed", 0.0) or 0.0)
                    return h

                best_nb = max(set(cands_f), key=lambda x: (_sc_f(x), -int(x)))
                ns.add(best_nb)
            fk_ns = frozenset(ns)
            if len(ns) == len(base) and fk_ns not in seen_sets:
                seen_sets.add(fk_ns)
                out.append(
                    (
                        "tree_branch",
                        f"branch_ex_{sp_idx}_m{mode_i}",
                        {"_tree_replace_nodes": tuple(sorted(ns, key=int))},
                    )
                )
        # Also try routing directly to a top unallocated notable within `freed` hops via `core.tree_opt_helpers`
        pt_map = toh.bfs_shortest_paths_to_targets(
            rest,
            {t for t in top_tgts[:2] if t not in rest},
            root=root,
            adj=adj,
            nodes_meta=v10.RAW_NODES,
            jewel_nodes=v10.JEWEL_NODES,
            forbidden=disc | spur,
            max_hops=freed,
            include_root=True,
            allow_target_jewel=False,
        )
        for t_idx, tgt in enumerate(top_tgts[:2]):
            path_t = pt_map.get(tgt)
            if path_t is None or len(path_t) > freed:
                continue
            ns = rest | set(path_t)
            while len(ns) < len(base):
                full_c = ns | {root}
                cands_f = [
                    nb
                    for u in full_c
                    for nb in adj.get(u, ())
                    if nb not in full_c
                    and nb not in disc
                    and nb not in spur
                    and nb not in v10.ATTR_NODES
                    and nb not in v10.JEWEL_NODES
                    and (v10.RAW_NODES.get(nb) or {}).get("stats")
                    and not (v10.RAW_NODES.get(nb) or {}).get("isKeystone")
                    and not (v10.RAW_NODES.get(nb) or {}).get("isMastery")
                    and not (v10.RAW_NODES.get(nb) or {}).get("ascendancyName")
                    and not ps._is_dead_category_node(nb, dict(rec))
                ]
                if not cands_f:
                    break
                ns.add(max(set(cands_f), key=lambda x: (opt._invoker_node_heuristic(x), -int(x))))
            fk_ns = frozenset(ns)
            if len(ns) == len(base) and fk_ns not in seen_sets:
                seen_sets.add(fk_ns)
                out.append(
                    (
                        "tree_branch",
                        f"branch_tgt_{sp_idx}_{t_idx}_{tgt}",
                        {"_tree_replace_nodes": tuple(sorted(ns, key=int))},
                    )
                )
    return out


def _connected_from_root(nodes: set[str], root: str, adj: Mapping[str, Any]) -> bool:
    """Order-free BFS: ``True`` iff every node in ``nodes`` is reachable from ``root`` inside ``nodes | {root}``."""
    full = nodes | {root}
    seen = {root}
    stack = [root]
    while stack:
        u = stack.pop()
        for w in adj.get(u, ()):
            w = str(w)
            if w in full and w not in seen:
                seen.add(w)
                stack.append(w)
    return seen == full


def _apply_joint_patch(rec: Mapping[str, Any], patch: Mapping[str, Any]) -> dict[str, Any] | None:
    """Apply a (possibly combined) joint move; passive swaps are applied and re-validated for connectivity/bloat."""
    from sebbuild_poe2.invoker import optimizer as opt

    swaps = list(patch.get("_tree_swaps") or ())
    if "_tree_swap" in patch:
        swaps.append(patch["_tree_swap"])
    replace_nodes = patch.get("_tree_replace_nodes")
    jw_keys = sorted(k for k in patch if k.startswith(_JEWEL_TEMPLATE_KEY))
    plain = {
        k: v
        for k, v in patch.items()
        if k not in ("_tree_swap", "_tree_swaps", "_tree_replace_nodes") and k not in jw_keys
    }
    if jw_keys:
        # Uniform template first, then per-socket ones (``_jewel_template@<socket>``) in socket order.
        new_jws: list[dict[str, Any]] | None = list(plain.get("jewel_loadout") or rec.get("jewel_loadout") or ())
        any_change = False
        for jk in jw_keys:
            jw_base, jw_mods = patch[jk]
            sock = jk.split("@", 1)[1] if "@" in jk else None
            nxt = _apply_jewel_template(new_jws or (), jw_base, jw_mods, sock)
            if nxt is not None:
                new_jws, any_change = nxt, True
        if not any_change:
            return None
        plain["jewel_loadout"] = new_jws
    if replace_nodes is not None:
        if swaps:
            return None
        new = {str(n) for n in replace_nodes}
        if _core_scoring.find_banned_playfeel_keystones(new):
            return None
        if not _connected_from_root(new, opt.v10.START_ID, opt.v10.ADJ):
            return None
        disc = {str(n) for n in (rec.get("disconnected_nodes") or ())}
        plain["jewel_base_nodes"] = sorted(new, key=int)
        plain["nodes"] = sorted(new | disc, key=int)
    elif swaps:
        base = {str(n) for n in (rec.get("jewel_base_nodes") or rec.get("nodes") or ())}
        new = set(base)
        for rem, add in swaps:
            if rem not in new or add in new or add in _core_scoring.BANNED_PLAYFEEL_KEYSTONES:
                return None
            new.discard(rem)
            new.add(add)
        if len(new) != len(base):
            return None
        adj = opt.v10.ADJ
        root = opt.v10.START_ID
        if len(swaps) == 1:
            # Connected base: removing a leaf and adding a node adjacent to the remaining tree keeps it connected.
            rem, add = swaps[0]
            full_old = base | {root}
            rest_full = new - {add} | {root}
            trivially_ok = sum(1 for w in adj.get(rem, ()) if w in full_old) <= 1 and any(
                w in rest_full for w in adj.get(add, ())
            )
            if not trivially_ok and not _connected_from_root(new, root, adj):
                return None
        elif not _connected_from_root(new, root, adj):
            return None
        disc = {str(n) for n in (rec.get("disconnected_nodes") or ())}
        plain["jewel_base_nodes"] = sorted(new, key=int)
        plain["nodes"] = sorted(new | disc, key=int)
    out = _apply_patch(rec, plain)
    out.pop("travel_map", None)
    if swaps or replace_nodes is not None:
        out[_TREE_AUDIT_KEY] = True
    return out


def _merge_joint_patches(acc: Mapping[str, Any], patch: Mapping[str, Any]) -> dict[str, Any]:
    merged = {k: v for k, v in acc.items() if k != "_tree_swaps"}
    swaps = list(acc.get("_tree_swaps") or ())
    for k, v in patch.items():
        if k == "_tree_swap":
            swaps.append(v)
        elif k == "_tree_swaps":
            swaps.extend(v)
        else:
            merged[k] = v
    if swaps:
        merged["_tree_swaps"] = tuple(swaps)
    return merged


def _invoker_playfeel_delta(row: Mapping[str, Any]) -> float:
    """Invoker-specific playfeel & ergonomics adjustment layered cleanly on top of core fun-comfort score.

    1. Penalizes dodge-roll-replacing slow Blink (`blink_cd_s > 1.5s`) when Shroud / attack dash already provides
       instant dash mobility (Temporalis `<= 1.5s` Blink is never penalized).
    2. Credits `Wind Dancer` (+30% more Evasion at 3 stages + instant dodge roll + Gale Force knockback) which
       `ev_c_static`-based EHP headroom does not reflect.
    3. Keeps `Shroud` at Lv1 across all stages rather than chasing +0.002% Volatile Shades DPS per gem level at
       the cost of fast-pack ordinary-map mana margin and downward level whipsaws across stages.
    """
    delta = 0.0
    m = row["metrics"]
    rec_r = row.get("rec") or {}
    if bool(row.get("use_blink")) and float(m.blink_cd_s) > 1.5 and bool(m.has_teleport_attack):
        delta -= 11.0
    if (
        str(row.get("ascendancy") or "").strip().lower() == "invoker"
        and bool(row.get("use_blasphemy_curse"))
        and str(row.get("blasphemy_curse") or "").strip().lower() == "despair"
        and str(rec_r.get("weapon_style") or "triple_ele").strip().lower() != "chaos"
        and not bool(rec_r.get("ring_original_sin", False))
    ):
        # Prevent Triple-Ele Invoker from burning 50 Spirit on a ~0.7% Chaos-sliver Blasphemy Despair
        # solely to farm +5.0 auto_utility_comfort over real defensive auras (Wind Dancer / Ghost Dance).
        delta -= 5.5
    if bool(row.get("use_wind_dancer") or rec_r.get("use_wind_dancer")):
        delta += 1.5
    if bool(row.get("use_ghost_dance") or rec_r.get("use_ghost_dance")):
        delta += 1.5
    _sh_raw = int(row.get("shroud_raw_lv") or rec_r.get("shroud_gem_lv_cap") or 1)
    if _sh_raw > 1:
        delta -= 0.05 * float(_sh_raw - 1)
    return delta


def _invoker_fun_total(row: Mapping[str, Any], ref: fc.DamageOptimumRef) -> float:
    return float(fc.compute_fun_comfort_score(row["metrics"], ref)["total"]) + _invoker_playfeel_delta(row)


def _invoker_rank_key(row: Mapping[str, Any], ref: fc.DamageOptimumRef) -> tuple[int, int, float, float, float]:
    m = row["metrics"]
    bd = fc.compute_fun_comfort_score(m, ref)
    passes_floor = 1 if fc.metrics_pass_damage_floor(m, ref) else 0
    passes_fun = 1 if bd["passes_fun_gate"] >= 0.5 else 0
    return (
        passes_floor,
        passes_fun,
        round(float(bd["total"]) + _invoker_playfeel_delta(row), 6),
        round(float(row.get("clear_min_mana_pct", 0.0)), 1),
        round(float(row.get("min_mana_pct", 0.0)), 1),
    )


def _objective_value(row: Mapping[str, Any], objective: str, ref: fc.DamageOptimumRef | None = None) -> float:
    m = row["metrics"]
    if objective == "boss":
        return float(m.boss_dps)
    if objective == "clear":
        return float(m.clear_dps)
    if objective == "expedition_clear":
        return float(m.expedition_clear_dps if m.expedition_clear_dps is not None else m.clear_dps)
    assert ref is not None
    sc = fc.compute_fun_comfort_score(m, ref)
    if sc["passes_fun_gate"] < 0.5:
        return -1.0
    _ratios = [float(m.boss_dps) / ref.boss_dps, float(m.clear_dps) / ref.clear_dps]
    if ref.expedition_clear_dps is not None:
        _exp_v = float(m.expedition_clear_dps) if m.expedition_clear_dps is not None else 0.0
        _ratios.append(_exp_v / ref.expedition_clear_dps)
    if objective == "fun_score":
        # Once all >= 75% damage floors pass (Bossing, Clearing, Expedition Clearing) AND `shroud_eff == "none"`,
        # optimize the playfeel-adjusted fun-comfort total score; below the floor or while still carrying
        # `shroud_eff != "none"`, return min ratio in [0, 0.99) so finalists climb cleanly into the >1.0 regime.
        _sh_eff = str(((row.get("rec") or {}).get("utility_supports") or {}).get("shroud_eff") or "none")
        if _sh_eff == "none" and fc.metrics_pass_damage_floor(m, ref):
            return 1.0 + float(sc["total"]) + _invoker_playfeel_delta(row)
        return min(0.99, min(_ratios))
    return min(_ratios)


def _joint_coordinate_ascent(
    tier: str,
    starts: Sequence[tuple[dict[str, Any], str]],
    *,
    tag: str,
    rounds: int,
    eval_fn: Any,
    ref_fn: Any = None,
    beam: int = 2,
    max_frontier_per_objective: int = 3,
    repair_top_k: int = 48,
    repair_per_group: int = 16,
    repair_partners_per_group: int = 3,
    include_cycle_nodes: bool = False,
    include_pair_extensions: bool = False,
    tree_swaps_start_round: int = 0,
) -> list[dict[str, Any]]:
    """Deterministic batched joint coordinate (beam) ascent from ``starts`` = ``[(row, objective), ...]``.

    Each round evaluates every legal single-axis move (incl. 1-for-1 passive leaf swaps) around every frontier record
    in ONE parallel batch, then the greedy combinations of each frontier's top improving moves from distinct axes, and
    advances to the best ``beam`` strictly-improving children per frontier (capped per objective). ``objective`` is
    ``boss``, ``clear`` or ``fun`` (min damage ratio vs the live ``ref_fn()`` while keeping >= 5/7 fun criteria).
    Moves that would raise the objective but fail acceptance / budget on their own (e.g. a stronger anoint that runs
    out of Mana) are paired with every non-passive single-axis move of the same frontier (e.g. Efficiency II) so
    coupled improvements are found too.
    Returns the best row reached by every (start lineage, objective).
    """

    def _raw_obj(
        boss: float, clear: float, obj: str, ref_o: fc.DamageOptimumRef | None, exp_clear: float | None = None
    ) -> float:
        if obj == "boss":
            return boss
        if obj == "clear":
            return clear
        if obj == "expedition_clear":
            return float(exp_clear if exp_clear is not None else clear)
        assert ref_o is not None
        _rs = [boss / ref_o.boss_dps, clear / ref_o.clear_dps]
        if ref_o.expedition_clear_dps is not None:
            _rs.append(float(exp_clear if exp_clear is not None else clear) / ref_o.expedition_clear_dps)
        return min(_rs)

    frontier = [(row, obj) for row, obj in starts]
    lineage = list(range(len(frontier)))
    final_rows: dict[tuple[int, str], dict[str, Any]] = {(i, obj): row for i, (row, obj) in enumerate(frontier)}
    for rnd in range(rounds):
        ref = ref_fn() if ref_fn is not None else None
        cands: list[tuple[str, dict[str, Any]]] = []
        meta: dict[str, tuple[int, str, dict[str, Any]]] = {}
        front_moves: list[list[tuple[str, str, dict[str, Any]]]] = []
        for f_idx, (f_row, _obj) in enumerate(frontier):
            do_tree = rnd >= tree_swaps_start_round
            moves = [
                *_joint_damage_moves(tier, f_row["rec"]),
                *(_tree_swap_moves(f_row["rec"], include_cycle_nodes=include_cycle_nodes) if do_tree else ()),
                *(
                    _tree_pair_extension_moves(f_row["rec"], objective=_obj)
                    if (do_tree and include_pair_extensions)
                    else ()
                ),
                *(
                    _tree_socket_and_branch_exchange_moves(f_row["rec"], objective=_obj)
                    if (do_tree and include_pair_extensions and rnd == tree_swaps_start_round)
                    else ()
                ),
            ]
            front_moves.append(moves)
            for grp, lbl, patch in moves:
                cand = _apply_joint_patch(f_row["rec"], patch)
                if cand is None:
                    continue
                origin = f"{tag}:r{rnd}f{f_idx}:{lbl}"
                meta[origin] = (f_idx, grp, patch)
                cands.append((origin, cand))
        rejected: list[dict[str, Any]] = []
        rows = eval_fn(cands, rejected_out=rejected)
        by_front: dict[int, list[tuple[float, str, str, dict[str, Any]]]] = {}
        legal_val: dict[str, float] = {}
        for r in rows:
            mt = meta.get(r["origin"])
            if mt is None:
                continue
            f_idx, grp, patch = mt
            f_row, obj = frontier[f_idx]
            legal_val[r["origin"]] = _objective_value(r, obj, ref)
            gain = _objective_value(r, obj, ref) - _objective_value(f_row, obj, ref)
            if gain > 0.0:
                by_front.setdefault(f_idx, []).append((gain, r["sig"], grp, patch))
        combo_cands: list[tuple[str, dict[str, Any]]] = []
        for f_idx, lst in sorted(by_front.items()):
            lst.sort(key=lambda x: (-x[0], x[1]))
            used: set[str] = set()
            used_adds: set[str] = set()
            acc: dict[str, Any] = {}
            for _, _, grp, patch in lst:
                if grp in used:
                    continue
                if "_tree_replace_nodes" in patch and (
                    "_tree_replace_nodes" in acc or "_tree_swap" in acc or "_tree_swaps" in acc
                ):
                    continue
                if "_tree_swap" in patch:
                    if "_tree_replace_nodes" in acc:
                        continue
                    if patch["_tree_swap"][1] in used_adds:
                        continue
                    used_adds.add(patch["_tree_swap"][1])
                if "_tree_swaps" in patch:
                    if "_tree_replace_nodes" in acc:
                        continue
                    if any(a in used_adds for _, a in patch["_tree_swaps"]):
                        continue
                    for _, a in patch["_tree_swaps"]:
                        used_adds.add(a)
                used.add(grp)
                acc = _merge_joint_patches(acc, patch)
                if len(used) >= 2:
                    cand = _apply_joint_patch(frontier[f_idx][0]["rec"], acc)
                    if cand is not None:
                        combo_cands.append((f"{tag}:r{rnd}f{f_idx}:combo{len(used)}", cand))
                if len(used) >= 6:
                    break
        # Repair pairs: moves that would raise the objective but are rejected on their own are paired with every
        # repairing move of the same frontier: Mana-starved moves (e.g. a stronger anoint that runs out of Mana) x
        # Efficiency on Shadow Assault / Blade of Night, leech/regen gear, runes and Spirit/curse toggles; other
        # acceptance failures (e.g. an off-hand that only fits once a Herald's Spirit is freed) x Spirit toggles.
        # At most ``repair_per_group`` rejected moves per axis keep different axes (anoint, off-hand, ...) represented.
        for f_idx, moves_f in enumerate(front_moves):
            rej_sorted = sorted(
                (
                    (
                        _raw_obj(
                            float(rj["boss"]),
                            float(rj["clear"]),
                            frontier[f_idx][1],
                            ref,
                            float(rj["exp_clear"]) if rj.get("exp_clear") is not None else None,
                        ),
                        rj["sig"],
                        rj["origin"],
                        str(rj.get("kind")),
                    )
                    for rj in rejected
                    if rj.get("kind") in ("sustain", "other")
                    and rj["origin"] in meta
                    and meta[rj["origin"]][0] == f_idx
                    and "_tree_swap" not in meta[rj["origin"]][2]
                    and "_tree_swaps" not in meta[rj["origin"]][2]
                    and "_tree_replace_nodes" not in meta[rj["origin"]][2]
                ),
                key=lambda x: (-x[0], x[1], x[2]),
            )
            if not rej_sorted:
                continue
            picked_rej: list[tuple[str, str]] = []
            per_grp: dict[str, int] = {}
            for _v, _sg, origin_r, kind_r in rej_sorted:
                grp_r = meta[origin_r][1]
                if per_grp.get(grp_r, 0) >= repair_per_group:
                    continue
                per_grp[grp_r] = per_grp.get(grp_r, 0) + 1
                picked_rej.append((origin_r, kind_r))
                if len(picked_rej) >= repair_top_k:
                    break
            cur_sa_f = set(_current_sa_supports(frontier[f_idx][0]["rec"], tier))
            cur_bon_f = set(_current_bon_supports(frontier[f_idx][0]["rec"], tier))

            def _is_mana_move(
                grp_p: str,
                patch_p: Mapping[str, Any],
                cur_sa: set[str] = cur_sa_f,
                cur_bon: set[str] = cur_bon_f,
            ) -> bool:
                if grp_p in ("gear", "rune", "mana_remnants", "flask", "mana_tech"):
                    return True
                if grp_p == "sa":
                    return any(e in patch_p["sa_supports_override"] and e not in cur_sa for e in _MANA_SUPPORTS)
                if grp_p == "bon":
                    return any(e in patch_p["bon_supports_override"] and e not in cur_bon for e in _MANA_SUPPORTS)
                return False

            # Partners = the best LEGAL single repairing moves of this frontier (by their own objective value).
            mana_ranked: dict[str, list[tuple[float, str, str, dict[str, Any]]]] = {}
            spirit_ranked: list[tuple[float, str, str, dict[str, Any]]] = []
            for grp_p, lbl_p, patch_p in moves_f:
                v_p = legal_val.get(f"{tag}:r{rnd}f{f_idx}:{lbl_p}")
                if v_p is None:
                    continue
                if grp_p == "spirit":
                    spirit_ranked.append((v_p, lbl_p, grp_p, patch_p))
                elif _is_mana_move(grp_p, patch_p):
                    mana_ranked.setdefault(grp_p, []).append((v_p, lbl_p, grp_p, patch_p))
            mana_partners = [
                x
                for grp_p in sorted(mana_ranked)
                for x in sorted(mana_ranked[grp_p], key=lambda y: (-y[0], y[1]))[:repair_partners_per_group]
            ]
            spirit_partners = sorted(spirit_ranked, key=lambda y: (-y[0], y[1]))[: 2 * repair_partners_per_group]
            for origin_r, kind_r in picked_rej:
                _fi, grp_r, patch_r = meta[origin_r]
                for _vp, lbl_p, grp_p, patch_p in mana_partners if kind_r == "sustain" else spirit_partners:
                    if grp_p == grp_r:
                        continue
                    cand = _apply_joint_patch(frontier[f_idx][0]["rec"], _merge_joint_patches(patch_r, patch_p))
                    if cand is not None:
                        combo_cands.append((f"{origin_r}+{lbl_p}", cand))
        combo_rows = eval_fn(combo_cands) if combo_cands else []
        ref = ref_fn() if ref_fn is not None else ref
        # Children: every lineage (ascent start) keeps its best strictly-improving child so a start with a different
        # co-adapted tree is never crowded out by another start's higher early values; remaining slots go to the
        # best other children per objective. Frontiers without any strictly-improving child are local optima of
        # this move set (all single moves + combos + repairs were evaluated) and retire.
        children: list[tuple[str, int, float, str, dict[str, Any]]] = []
        for f_idx, (f_row, obj) in enumerate(frontier):
            pref = f"{tag}:r{rnd}f{f_idx}:"
            base_v = _objective_value(f_row, obj, ref)
            better = sorted(
                (
                    (_objective_value(r, obj, ref), round(float(r.get("clear_min_mana_pct", 0.0)), 1), r["sig"], r)
                    for r in (*rows, *combo_rows)
                    if str(r["origin"]).startswith(pref)
                ),
                key=lambda x: (-x[0], -x[1], x[2]),
            )
            better = [x for x in better if x[0] > base_v + 1e-12 * abs(base_v)]
            if better:
                final_rows[(lineage[f_idx], obj)] = better[0][3]
            children.extend((obj, lineage[f_idx], v, sg, rw) for v, _cm, sg, rw in better[:beam])
        if not children:
            break
        children.sort(key=lambda x: (x[0], -x[2], x[3]))
        new_front: list[tuple[dict[str, Any], str]] = []
        new_lineage: list[int] = []
        kept_sigs: set[tuple[str, str]] = set()
        per_obj: dict[str, int] = {}
        for obj_c, lin_c, _v, sig_c, row_c in children:
            if lin_c in new_lineage or (obj_c, sig_c) in kept_sigs:
                continue
            kept_sigs.add((obj_c, sig_c))
            new_front.append((row_c, obj_c))
            new_lineage.append(lin_c)
            per_obj[obj_c] = per_obj.get(obj_c, 0) + 1
        for obj_c, lin_c, _v, sig_c, row_c in children:
            if per_obj.get(obj_c, 0) >= max_frontier_per_objective or (obj_c, sig_c) in kept_sigs:
                continue
            kept_sigs.add((obj_c, sig_c))
            new_front.append((row_c, obj_c))
            new_lineage.append(lin_c)
            per_obj[obj_c] = per_obj.get(obj_c, 0) + 1
        frontier = new_front
        lineage = new_lineage
    return [final_rows[k] for k in sorted(final_rows)]


def datamined_monk_support_pool(
    skill_name: str,
    tier: str,
    *,
    candidate_pool: Sequence[str] | None = None,
    other_skills_supports: Sequence[Sequence[str]] = (),
    forbidden_supports: Sequence[str] = (),
) -> list[str]:
    """Resolve Priority-1 datamined legal supports for a Monk skill via ``core.skill_search.datamined_legal_supports``."""
    tier_lv = {"early": 75, "mid": 85, "late": 95, "chase": 98}.get(str(tier).strip().lower(), 98)
    return _core_sks.datamined_legal_supports(
        skill_name,
        char_lv=tier_lv,
        max_support_tier=5,
        allow_lineage=True,
        candidate_pool=candidate_pool,
        other_skills_supports=other_skills_supports,
        forbidden_supports=forbidden_supports,
    )


_OPTIONAL_MONK_SKILL_FLAGS: tuple[tuple[str, str], ...] = (
    ("Blade Vortex", "use_blade_vortex"),
    ("Ethereal Knives", "use_ethereal_knives"),
    ("Shadow Extraction", "use_shadow_extraction"),
    ("Volatile Shades", "use_volatile_shades"),
    ("Frozen Spite", "use_frozen_spite"),
    ("Despair", "use_despair"),
    ("Jagged Edge", "use_jagged_edge"),
    ("Withering Presence", "use_withering_presence"),
    ("Mana Remnants", "use_mana_remnants"),
)


def prune_optional_monk_skills_by_value(
    rec: Mapping[str, Any],
    tier: str,
    *,
    max_slots: int = _core_gm.BASE_SKILL_GEM_SLOTS,
    fun_ref: fc.DamageOptimumRef | None = None,
) -> dict[str, Any]:
    """Prune over-cap or redundant optional Monk skills via ``core.skill_search.prune_skill_bar_by_value``."""
    from sebbuild_poe2.invoker import optimizer as opt

    out = copy.deepcopy(dict(rec))
    active_opt_flags = {sk: flag for sk, flag in _OPTIONAL_MONK_SKILL_FLAGS if bool(out.get(flag, False))}
    if not active_opt_flags:
        return out

    # Always lock primary boss/clear/movement skills; only optional auxiliary flags are eligible for value pruning.
    locked: list[str] = ["Shadow Assault"]
    csm = str(out.get("clear_skill_mode") or "shadow_assault").strip().lower()
    if csm == "blade_of_night":
        locked.append("Blade of Night")
    elif csm == "whirling_blades":
        locked.append("Whirling Blades")
    if out.get("use_blink"):
        locked.append("Blink")
    if out.get("use_blasphemy_curse"):
        locked.append("Blasphemy")
    if str(out.get("herald_mode") or "none").strip().lower() != "none":
        locked.append(f"Herald:{out.get('herald_mode')}")
    if out.get("use_wind_dancer"):
        locked.append("Wind Dancer")
    if out.get("use_ghost_dance"):
        locked.append("Ghost Dance")
    if out.get("use_her_decl"):
        locked.append("Her Declaration")
    if out.get("extra_spirit_buff") and str(out.get("extra_spirit_buff")).lower() != "none":
        locked.append(str(out.get("extra_spirit_buff")))

    active_bar = [*locked, *sorted(active_opt_flags)]

    def _eval_skill_subset(kept: list[str]) -> tuple[float, dict[str, Any]] | None:
        kept_set = set(kept)
        trial = copy.deepcopy(out)
        for sk_nm, flg in active_opt_flags.items():
            if sk_nm not in kept_set:
                trial[flg] = False
        trial.pop("travel_map", None)
        r = opt._eval_endgame_record_on_tmap(trial, tier, travel_map=None, detailed=True, skip_diagnostics=True)
        if r is None or not opt.passes_endgame_acceptance(r, tier):
            return None
        if fun_ref is not None and tier in ("late", "chase"):
            m = extract_fun_comfort_metrics(r, tier)
            if not fc.metrics_pass_damage_floor(m, fun_ref):
                return None
            bd = fc.compute_fun_comfort_score(m, fun_ref)
            if bd["passes_fun_gate"] < 0.5:
                return None
            return float(bd["total"]), {"rec": trial}
        return float(r["score"]), {"rec": trial}

    eff_cap = max(int(max_slots), len(locked))
    if len(active_bar) > eff_cap:
        try:
            kept, _, meta = _core_sks.prune_skill_bar_by_value(
                active_bar,
                _eval_skill_subset,
                max_slots=eff_cap,
                locked_skills=locked,
            )
            if meta.get("rec") is not None:
                out = copy.deepcopy(meta["rec"])
                active_opt_flags = {sk: flg for sk, flg in active_opt_flags.items() if sk in set(kept)}
        except ValueError:
            pass

    # Drop strictly non-synergistic Blade Vortex when neither Chayula Decay nor Whirling Blades clear is active.
    if (
        out.get("use_blade_vortex")
        and str(out.get("boss_skill_mode") or "shadow_assault") != "chayula_decay_bv_wb"
        and str(out.get("clear_skill_mode") or "shadow_assault") != "whirling_blades"
    ):
        try:
            kept_bv, _, meta_bv = _core_sks.prune_skill_bar_by_value(
                [*locked, "Blade Vortex"],
                _eval_skill_subset,
                max_slots=len(locked),
                locked_skills=locked,
            )
            if "Blade Vortex" not in kept_bv and meta_bv.get("rec") is not None:
                out = copy.deepcopy(meta_bv["rec"])
        except ValueError:
            out["use_blade_vortex"] = False
    return out


def run_monk_orthogonal_gear_beam(
    tier: str,
    seed_rows: Sequence[Mapping[str, Any]],
    *,
    eval_into_pool_fn: Any,
    ref_fn: Any,
    tag: str = "core_gs",
    config: _core_gs.GearBeamConfig | None = None,
) -> _core_gs.GearBeamResult:
    """Run central ``core.gear_search.search_orthogonal_beam`` over Monk gear, Spirit, mobility & clear-skill slots."""
    if not seed_rows:
        return _core_gs.GearBeamResult(None, None, None, None, None, [], 0, 0, True)

    anchor_by_idx: dict[int, dict[str, Any]] = {}
    init_states: list[dict[str, Any]] = []
    for idx, row in enumerate(seed_rows):
        rec = copy.deepcopy(dict(row["rec"]))
        anchor_by_idx[idx] = rec
        init_states.append(
            {
                "anchor_idx": idx,
                "amulet_mode": str(rec.get("amulet_mode") or "hinekora"),
                "body_mode_override": str(rec.get("body_mode_override") or rec.get("body_mode") or "rare_garb"),
                "boots_mode": str(rec.get("boots_mode") or "rare"),
                "herald_mode": str(rec.get("herald_mode") or "none"),
                "clear_skill_mode": str(rec.get("clear_skill_mode") or "blade_of_night"),
                "use_blink": bool(rec.get("use_blink", False)),
                "use_blasphemy_curse": bool(rec.get("use_blasphemy_curse", False)),
                "use_volatile_shades": bool(rec.get("use_volatile_shades", False)),
                "rune_profile": str(rec.get("rune_profile") or "default"),
                "gear_suffix_profile": str(rec.get("gear_suffix_profile") or "balanced"),
                **({"mageblood_preset": str(rec.get("mageblood_preset") or "crit_res")} if tier == "chase" else {}),
            }
        )

    slot_domains: dict[str, list[Any]] = {
        "amulet_mode": ["hinekora", "solar", "amber", "eventide_petals"],
        "body_mode_override": ["rare_garb", "reckoner_jacket", "gloomform", "coming_calamity"],
        "boots_mode": list(_JOINT_BOOTS_MODES),
        "herald_mode": ["none", "ice", "ash", "thunder", "blood"],
        "clear_skill_mode": ["blade_of_night", "whirling_blades", "shadow_assault"],
        "use_blink": [False, True],
        "use_blasphemy_curse": [False, True],
        "use_volatile_shades": [False, True],
        "rune_profile": ["default", "legacy_winters_bite"],
        "gear_suffix_profile": ["balanced", "helm_crit_leech", "mana_leech_ring", "dual_leech_regen"],
    }
    if tier == "chase":
        slot_domains["mageblood_preset"] = ["crit_res", "speed_res", "ev_crit", "balanced_ms"]

    coupled_pairs: tuple[tuple[str, str], ...] = (
        ("amulet_mode", "herald_mode"),
        ("amulet_mode", "use_blink"),
        ("body_mode_override", "herald_mode"),
        ("boots_mode", "use_blink"),
        ("clear_skill_mode", "herald_mode"),
    )

    def _mutate_monk_state(base_st: dict[str, Any], delta: Mapping[str, Any]) -> dict[str, Any] | None:
        nxt = dict(base_st)
        nxt.update(delta)
        anc = anchor_by_idx[int(nxt["anchor_idx"])]
        asc_nodes = {str(x) for x in (anc.get("asc_nodes") or ())}
        if "8143" in asc_nodes and nxt.get("amulet_mode") == "solar":
            return None  # Lead me through Grace forbids Spirit from Equipment
        return nxt

    pool_floor = float(v7sim.POOL_FLOORS[tier])
    ehp_floor = float(ehp_gate.SIM_EHP_FLOORS[tier])
    eval_counter = [0]

    def _eval_beam_batch(states: list[dict[str, Any]]) -> list[_core_gs.EvaluatedState | None]:
        cands: list[tuple[str, dict[str, Any]]] = []
        origins: list[str] = []
        for st in states:
            eval_counter[0] += 1
            org = f"{tag}:{eval_counter[0]}"
            anc = anchor_by_idx[int(st["anchor_idx"])]
            patch = {k: v for k, v in st.items() if k != "anchor_idx"}
            if patch.get("use_blasphemy_curse") and not anc.get("blasphemy_curse"):
                patch["blasphemy_curse"] = "despair" if anc.get("ring_original_sin") is False else "elemental_weakness"
            cand_rec = _apply_patch(anc, patch)
            origins.append(org)
            cands.append((org, cand_rec))
        rows = eval_into_pool_fn(cands)
        by_origin = {str(r["origin"]): r for r in rows}
        ref_now = ref_fn()
        out: list[_core_gs.EvaluatedState | None] = []
        for st, org in zip(states, origins, strict=True):
            r = by_origin.get(org)
            if r is None:
                out.append(None)
                continue
            m = r["metrics"]
            bd = fc.compute_fun_comfort_score(m, ref_now)
            passes_fun = bool(bd["passes_fun_gate"] >= 0.5)
            has_headroom = bool(
                float(r.get("pool", 0)) >= pool_floor * 1.04
                and float(r.get("pob_default_total_ehp_est", 0.0)) >= ehp_floor * 1.05
            )
            out.append(
                _core_gs.EvaluatedState(
                    state=dict(st),
                    objective=float(_invoker_fun_total(r, ref_now)),
                    hard_ok=True,
                    boss_dps=float(m.boss_dps),
                    clear_dps=float(m.clear_dps),
                    expedition_clear_dps=float(m.expedition_clear_dps or m.clear_dps),
                    fun_score=float(bd["total"]),
                    fun_criteria_count=round(bd["criteria_met_count"]),
                    passes_fun_gate=passes_fun,
                    has_survival_headroom=has_headroom,
                    diverse_bucket=(
                        str(r.get("ascendancy", "")),
                        str(st.get("clear_skill_mode", "")),
                        str(st.get("herald_mode", "")),
                    ),
                    meta={"sig": r["sig"]},
                )
            )
        return out

    beam_cfg = config or _core_gs.GearBeamConfig(
        max_rounds=2,
        top_overall_seeds=3,
        top_per_axis_seeds=2,
        top_fun_seeds=2,
        top_near_fun_seeds=2,
        top_headroom_seeds=2,
        top_diverse_buckets=3,
        max_coupled_per_pair=16,
    )
    return _core_gs.search_orthogonal_beam(
        init_states,
        slot_domains,
        _eval_beam_batch,
        coupled_pairs=coupled_pairs,
        apply_mutation_fn=_mutate_monk_state,
        config=beam_cfg,
    )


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
    ]
    if cur_hm != "none":
        spirit_frees.extend(
            [
                ("no_herald_wd", {"herald_mode": "none", "use_wind_dancer": False, "use_her_decl": False}),
                ("no_herald_buff", {"herald_mode": "none", "extra_spirit_buff": "none"}),
                (
                    "no_herald_solar",
                    {
                        "herald_mode": "none",
                        "extra_spirit_buff": "none",
                        "amulet_mode": "solar",
                        "use_wind_dancer": False,
                    },
                ),
            ]
        )

    # 1. Blink variants (bug fix: ALSO explicitly try use_blasphemy_curse=False + CDR II / Uhtred supports!)
    for s_name, s_patch in spirit_frees:
        for bsup in ("cdr2", "uhtred"):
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
            if "herald_mode" not in s_patch and cur_hm == "none" and bsup == "cdr2":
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
    seed_asc = extract_ascendancy(seed_rec)
    uses_grace = opt._record_uses_grace(seed_rec)
    for curse in ("elemental_weakness", "despair"):
        for s_name, s_patch in combo_frees:
            if s_name.startswith("no_herald") and cur_hm == "none":
                continue
            for bsup in (None, "cdr2", "uhtred"):
                p = {
                    **s_patch,
                    "use_blink": True,
                    "blink_quality": 20,
                    **({"blink_support_mode": bsup} if bsup else {}),
                    "use_blasphemy_curse": True,
                    "blasphemy_curse": curse,
                    "blasphemy_quality": 20,
                }
                out.append((f"{tag}:blink_blas_{curse}_{bsup}_{s_name}", _apply_patch(seed_rec, p)))

    # 4. Button-reduction tweak: drop manual Despair if currently on; also compete Whispers cast mode & Blazing Critical!
    if seed_rec.get("use_despair"):
        out.append((f"{tag}:no_manual_despair", _apply_patch(seed_rec, {"use_despair": False})))
    _us_cf = dict(seed_rec.get("utility_supports") or {})
    for _wcm_cf in ("never", "eclipse_only", "on_cooldown"):
        out.append(
            (
                f"{tag}:whisp_{_wcm_cf}",
                _apply_patch(seed_rec, {"utility_supports": {**_us_cf, "whispers_cast_mode": _wcm_cf}}),
            )
        )
        out.append(
            (
                f"{tag}:whisp_{_wcm_cf}_blz_noeff",
                _apply_patch(
                    seed_rec,
                    {
                        "utility_supports": {
                            **_us_cf,
                            "shroud_eff": "none",
                            "shroud_blazing_crit": True,
                            "eclipse_eff": "none",
                            "whispers_eff": "none",
                            "whispers_cast_mode": _wcm_cf,
                        }
                    },
                ),
            )
        )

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
    # Shadow Assault support swaps on comfort/fun seeds: Volatile Shades ON Shadow Assault (its OWN Final-Strike Shades
    # explode, `Volatile_Shades.txt:13`), Overabundance II, Rapid Attacks II, Magnified Area II, Close Combat II,
    # Elemental Armament II, Elemental Focus (all PoE2DB-legal via `build_sa_support_profile`).
    cur_sa = _current_sa_supports(seed_rec, tier)
    for _grp, lbl, patch in _sa_swap_moves(seed_rec, tier):
        new_sa = patch["sa_supports_override"]
        added = [x for x in new_sa if x not in cur_sa]
        if not added or added[0] not in _COMFORT_SA_SWAP_ADDS:
            continue
        out.append((f"{tag}:{lbl}", _apply_patch(seed_rec, patch)))
        if added[0] == "Volatile Shades":
            out.append(
                (
                    f"{tag}:{lbl}_blink",
                    _apply_patch(
                        seed_rec,
                        {
                            **patch,
                            "clear_skill_mode": "shadow_assault",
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
            _us_coea_clean = {
                **dict(seed_rec.get("utility_supports") or {}),
                "shroud_resilient": False,
                "shroud_deatheater": False,
                "shroud_mag_area": False,
                "conflux_prolonged_dur": False,
                "conflux_uhtred": "none",
                "grim_uhtred_exodus": False,
                "grim_defensive_buff": "none",
                "gd_defensive_buff": "none",
            }
            if meta_m == "coea_comet":
                for cl_c in (1, 2):
                    out.append(
                        (
                            f"{tag}:meta_coea11_conflux_cl{cl_c}",
                            _apply_patch(
                                seed_rec,
                                {
                                    "use_lavianga": True,
                                    "meta_trigger_mode": "coea_comet",
                                    "meta_comet_supports": ["Spell Cascade"],
                                    "utility_gem_lv_cap": 11,
                                    "herald_mode": "none",
                                    "extra_spirit_buff": "elemental_conflux",
                                    "use_blink": False,
                                    "blink_support_mode": "none",
                                    "use_ghost_dance": False,
                                    "use_wind_dancer": False,
                                    "use_her_decl": False,
                                    "use_cloak": False,
                                    "use_blasphemy_curse": False,
                                    "blasphemy_curse": None,
                                    "precision_tier": 0,
                                    "clarity_tier": cl_c,
                                    "utility_supports": _us_coea_clean,
                                },
                            ),
                        )
                    )
            for cl_t in (0, 1, 2):
                _meta_b_patch: dict[str, Any] = {
                    "use_lavianga": True,
                    "meta_trigger_mode": meta_m,
                    "meta_comet_supports": ["Spell Cascade"],
                    "utility_gem_lv_cap": 11,
                    "herald_mode": "none",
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
                    "utility_supports": _us_coea_clean,
                }
                out.append((f"{tag}:meta_{meta_m}_blink_cl{cl_t}", _apply_patch(seed_rec, _meta_b_patch)))
                if cl_t == 1 and meta_m == "coea_comet":
                    _us4_p2 = {
                        **dict(seed_rec.get("utility_supports") or {}),
                        "shroud_resilient": False,
                        "shroud_deatheater": False,
                        "shroud_mag_area": False,
                    }
                    out.append(
                        (
                            f"{tag}:meta_coea_blink_cl1_pr1",
                            _apply_patch(
                                seed_rec,
                                {
                                    **_meta_b_patch,
                                    "precision_tier": 1,
                                    "use_volatile_shades": False,
                                    "utility_supports": _us4_p2,
                                },
                            ),
                        )
                    )
                    out.append(
                        (
                            f"{tag}:meta_coea_blink_cl1_4l",
                            _apply_patch(
                                seed_rec,
                                {**_meta_b_patch, "use_volatile_shades": False, "utility_supports": _us4_p2},
                            ),
                        )
                    )
                    out.append(
                        (
                            f"{tag}:meta_coea_blas_ew_cl1",
                            _apply_patch(
                                seed_rec,
                                {
                                    **_meta_b_patch,
                                    "use_blink": False,
                                    "blink_support_mode": "none",
                                    "use_blasphemy_curse": True,
                                    "blasphemy_curse": "elemental_weakness",
                                    "blasphemy_quality": 20,
                                    "use_volatile_shades": False,
                                    "utility_supports": _us4_p2,
                                },
                            ),
                        )
                    )
                    _cur_sa_m = _current_sa_supports(seed_rec, tier)
                    if "Rapid Attacks II" not in _cur_sa_m and len(_cur_sa_m) == 5:
                        for _rep_s in ("Execute II", "Close Combat II", "Overabundance II"):
                            if _rep_s in _cur_sa_m:
                                _new_sa_m = ["Rapid Attacks II" if x == _rep_s else x for x in _cur_sa_m]
                                if _legal_sa(_new_sa_m, tier):
                                    out.append(
                                        (
                                            f"{tag}:meta_coea_blink_cl1_rap",
                                            _apply_patch(seed_rec, {**_meta_b_patch, **_sa_patch(_new_sa_m, tier)}),
                                        )
                                    )
                                    break
    # P0/P1 deep skills & public-meta comfort/fun variants (Perma-Eclipse, WB, BV, Fidelio, Coming Calamity, Eventide, Gloomform, Winter's Bite)
    out.append((f"{tag}:perma_eclipse_bon", _apply_patch(seed_rec, {"use_wb_glory_battery": True})))
    out.append(
        (
            f"{tag}:perma_eclipse_wb",
            _apply_patch(seed_rec, {"use_wb_glory_battery": True, "clear_skill_mode": "whirling_blades"}),
        )
    )
    out.append(
        (
            f"{tag}:perma_eclipse_bv",
            _apply_patch(seed_rec, {"use_wb_glory_battery": True, "use_blade_vortex": True}),
        )
    )
    out.append((f"{tag}:helm_fidelio", _apply_patch(seed_rec, {"helm_mode_override": "fidelio"})))
    out.append(
        (
            f"{tag}:body_coming_calamity",
            _apply_patch(
                seed_rec,
                {
                    "body_mode_override": "coming_calamity",
                    "herald_mode": "ice",
                    "extra_spirit_buff": "none",
                    "use_wind_dancer": False,
                    "use_her_decl": False,
                },
            ),
        )
    )
    out.append(
        (
            f"{tag}:am_eventide_petals",
            _apply_patch(seed_rec, {"amulet_mode": "eventide_petals", "use_solar_amulet": False}),
        )
    )
    out.append(
        (
            f"{tag}:body_gloomform",
            _apply_patch(
                seed_rec,
                {
                    "body_mode_override": "gloomform",
                    "extra_spirit_buff": "none",
                    "use_wind_dancer": False,
                    "use_her_decl": False,
                },
            ),
        )
    )
    out.append(
        (
            f"{tag}:legacy_winters_bite_bv",
            _apply_patch(
                seed_rec,
                {
                    "rune_profile": "legacy_winters_bite",
                    "boots_mode": "rare",
                    "use_blade_vortex": True,
                    "use_wb_glory_battery": True,
                },
            ),
        )
    )
    out.append((f"{tag}:shadow_extraction", _apply_patch(seed_rec, {"use_shadow_extraction": True})))
    # Chayula Original Sin (100% Ele->Chaos + 0 Enemy Chaos Res — never paired with Despair!) & Withering Presence
    if seed_asc == "acolyte_of_chayula":
        out.append(
            (
                f"{tag}:chayula_orig_sin",
                _apply_patch(
                    seed_rec,
                    {
                        "ring_original_sin": True,
                        "ring_polcirkeln": False,
                        "use_despair": False,
                        "use_withering_presence": True,
                        "withering_presence_prolonged": True,
                    },
                ),
            )
        )
        out.append(
            (
                f"{tag}:chayula_orig_sin_blink",
                _apply_patch(
                    seed_rec,
                    {
                        "ring_original_sin": True,
                        "ring_polcirkeln": False,
                        "use_despair": False,
                        "extra_spirit_buff": "none",
                        "use_wind_dancer": False,
                        "use_ghost_dance": False,
                        "use_withering_presence": True,
                        "withering_presence_prolonged": True,
                        "use_blink": True,
                        "blink_support_mode": "cdr2",
                    },
                ),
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
        "body_mode": str(
            (row.get("rec") or {}).get("body_mode_override") or (row.get("rec") or {}).get("body_mode") or ""
        ),
        "helm_mode": str(
            (row.get("rec") or {}).get("helm_mode_override") or (row.get("rec") or {}).get("helm_mode") or ""
        ),
        "rune_profile": str((row.get("rec") or {}).get("rune_profile") or "default"),
        "clear_skill_mode": str((row.get("rec") or {}).get("clear_skill_mode") or "shadow_assault"),
        "boss_skill_mode": str((row.get("rec") or {}).get("boss_skill_mode") or "shadow_assault"),
        "use_wb_glory_battery": bool((row.get("rec") or {}).get("use_wb_glory_battery", False)),
        "use_blade_vortex": bool((row.get("rec") or {}).get("use_blade_vortex", False)),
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
    preserve_ms_floor = float(task.get("preserve_ms_floor") or 0.0)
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
    if opt.passes_endgame_acceptance(r0, tier) and (not force_polish or preserve_ms_floor > 0.0):
        return (origin, rec)

    base_nodes = [str(n) for n in (rec.get("jewel_base_nodes") or rec.get("nodes") or ())]
    disc_nodes = [str(n) for n in (rec.get("disconnected_nodes") or ())]
    if not base_nodes:
        return None
    bud = len(base_nodes)
    disc_set = set(disc_nodes)
    prot = {n for n in base_nodes if n in v10.JEWEL_NODES}
    if preserve_ms_floor > 0.0:
        prot |= {
            n
            for n in base_nodes
            if float(v7sim.V7_NODE_STATS.get(n, {}).get("move_speed", 0.0) or 0.0) > 0.0 or n in ("52971", "48974")
        }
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
        ms_pen = 0.0
        if preserve_ms_floor > 0.0:
            ms_now = float(
                (r.get("offense") or {}).get("move_speed_pct", (r.get("clearing") or {}).get("move_speed_pct", 0.0))
                or 0.0
            )
            if ms_now < preserve_ms_floor - 1e-9:
                ms_pen = -5000.0 - 200.0 * (preserve_ms_floor - ms_now)
        return float(r["score"]) + pen + ms_pen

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
            # Late <=25D: Grace + CoC/CoEA + Comet + Blink (+ Lavianga mana sustain & Uhtred 3-charge Blink)
            # with force_polish so non-Volatile-Shades flashy Comet builds compete cleanly on Late!
            if s_row["ascendancy"] == "invoker":
                _ascs = {
                    a["key"]: a
                    for a in opt.get_monk_ascendancies(include_all_monk=True, include_meta_spell_branch=True)
                }
                _sa_base = _current_sa_supports(s_rec, tier)
                _sa_ea2 = [
                    ("Elemental Armament II" if x == "Embitter" and "Elemental Armament II" not in _sa_base else x)
                    for x in _sa_base
                ]
                if not _legal_sa(_sa_ea2, tier):
                    _sa_ea2 = [
                        "Efficiency II",
                        "Elemental Armament II",
                        "Ice Bite II",
                        "Rapid Attacks II",
                        "Concentrated Area",
                    ]
                _sa_ea2_ra2 = list(_sa_ea2)
                if "Rapid Attacks II" not in _sa_ea2_ra2 and len(_sa_ea2_ra2) == 5:
                    for _drop in (
                        "Embitter",
                        "Execute II",
                        "Close Combat II",
                        "Overabundance II",
                        "Ambush",
                        "Elemental Focus",
                    ):
                        if _drop in _sa_ea2_ra2:
                            _cand_sa = [("Rapid Attacks II" if x == _drop else x) for x in _sa_ea2_ra2]
                            if _legal_sa(_cand_sa, tier):
                                _sa_ea2_ra2 = _cand_sa
                                break
                _meta_ascs = [
                    ("gt", _ascs.get("asc_grace_sunder_thunder_unbound")),
                    ("bg", _ascs.get("asc_blizzard_grace_sunder_unbound")),
                    ("bg_ss", _ascs.get("asc_blizzard_grace_soul_springs_sunder")),
                    ("gt_ss", _ascs.get("asc_grace_soul_springs_sunder_thunder")),
                ]

                def _ms_speed_tree_and_jewels(
                    base_rec: Mapping[str, Any],
                    *,
                    anoint: str,
                    extra_es_nodes: int,
                    extra_mana_nodes: int = 0,
                ) -> dict[str, Any] | None:
                    v10 = opt.v10
                    base_nodes = {str(n) for n in (base_rec.get("jewel_base_nodes") or base_rec.get("nodes") or ())}
                    if not base_nodes:
                        return None
                    disc = {str(n) for n in (base_rec.get("disconnected_nodes") or ())}
                    working = set(base_nodes)
                    working_full = working | {v10.START_ID}
                    add_nodes: list[str] = []

                    def _tree_ms(nset: set[str]) -> float:
                        return sum(float(v7sim.V7_NODE_STATS.get(n, {}).get("move_speed", 0.0) or 0.0) for n in nset)

                    # Reach >=7% tree MS via non-projectile ES/MS notables AND ensure The Soul Meridian (52971,
                    # 10% Spirit Reservation Efficiency + 10% Mana Cost Efficiency) + Altered Brain Chemistry (48974,
                    # +40% Flask Mana Recovery) for sustained CoEA Lv11 + Conflux + Clarity II under Lavianga!
                    for _ms_target in ("Step Like Mist", "Shimmering", "The Soul Meridian", "Altered Brain Chemistry"):
                        if (
                            _ms_target not in ("The Soul Meridian", "Altered Brain Chemistry")
                            and _tree_ms(working) >= 7.0 - 1e-9
                        ):
                            continue
                        t_nid = next(
                            (
                                str(k)
                                for k, nd in v10.RAW_NODES.items()
                                if nd.get("name") == _ms_target and not nd.get("ascendancyName")
                            ),
                            None,
                        )
                        if not t_nid or t_nid in working:
                            continue
                        q: list[tuple[str, list[str]]] = [(n, [n]) for n in sorted(working_full, key=int)]
                        vis = set(working_full)
                        t_path: list[str] | None = None
                        head = 0
                        while head < len(q):
                            cur, path = q[head]
                            head += 1
                            if cur == t_nid:
                                t_path = path[1:]
                                break
                            if len(path) >= 12:
                                continue
                            for nb in v10.ADJ.get(cur, ()):
                                if nb in vis or nb in disc:
                                    continue
                                nd = v10.RAW_NODES.get(nb) or {}
                                if nd.get("ascendancyName") or nd.get("isMastery") or nd.get("isKeystone"):
                                    continue
                                vis.add(nb)
                                q.append((nb, [*path, nb]))
                        if t_path:
                            for n in t_path:
                                if n not in working:
                                    add_nodes.append(n)
                                    working.add(n)
                                    working_full.add(n)
                    if _tree_ms(working) < 7.0 - 1e-9:
                        return None
                    # Optional 1-step adjacent >=12% ES small nodes when replacing ES Sapphires with MS Emeralds.
                    for _ in range(extra_es_nodes):
                        es_cands = []
                        for u in sorted(working_full, key=int):
                            for nb in v10.ADJ.get(u, ()):
                                if nb in working_full or nb in disc or nb in v10.ATTR_NODES:
                                    continue
                                nd = v10.RAW_NODES.get(nb) or {}
                                if nd.get("ascendancyName") or nd.get("isMastery") or nd.get("isKeystone"):
                                    continue
                                es_v = float(v7sim.V7_NODE_STATS.get(nb, {}).get("es_pct", 0.0) or 0.0)
                                if es_v >= 12.0:
                                    es_cands.append((-es_v, int(nb), nb))
                        if not es_cands:
                            break
                        es_cands.sort()
                        pick = es_cands[0][2]
                        add_nodes.append(pick)
                        working.add(pick)
                        working_full.add(pick)
                    # Ensure >=3 jewel sockets so 3x 2%-MS Emeralds (+6% MS) fit even on a 2-socket cold Late tree.
                    while len(working & set(v10.JEWEL_NODES)) < 3:
                        q_j: list[tuple[str, list[str]]] = [(n, [n]) for n in sorted(working_full, key=int)]
                        vis_j = set(working_full)
                        j_path: list[str] | None = None
                        hj = 0
                        while hj < len(q_j):
                            cur_j, p_j = q_j[hj]
                            hj += 1
                            if cur_j in v10.JEWEL_NODES and cur_j not in working:
                                j_path = p_j[1:]
                                break
                            if len(p_j) >= 8:
                                continue
                            for nb_j in v10.ADJ.get(cur_j, ()):
                                if nb_j in vis_j or nb_j in disc:
                                    continue
                                nd_j = v10.RAW_NODES.get(nb_j) or {}
                                if nd_j.get("ascendancyName") or nd_j.get("isMastery") or nd_j.get("isKeystone"):
                                    continue
                                vis_j.add(nb_j)
                                q_j.append((nb_j, [*p_j, nb_j]))
                        if not j_path:
                            break
                        for n_j in j_path:
                            if n_j not in working:
                                add_nodes.append(n_j)
                                working.add(n_j)
                                working_full.add(n_j)
                    # Optional 1-step (or up to 3-hop) mana/flask recovery node for sustained CoEA Comet under Lavianga.
                    for _ in range(extra_mana_nodes):
                        mr_cands = []
                        for u in sorted(working_full, key=int):
                            for nb in v10.ADJ.get(u, ()):
                                if nb in working_full or nb in disc or nb in v10.ATTR_NODES:
                                    continue
                                nd = v10.RAW_NODES.get(nb) or {}
                                if nd.get("ascendancyName") or nd.get("isMastery") or nd.get("isKeystone"):
                                    continue
                                st_nb = v7sim.V7_NODE_STATS.get(nb, {})
                                mr_v = float(st_nb.get("flask_mana_rec_inc", 0.0) or 0.0) + float(
                                    st_nb.get("mana_regen_pct", 0.0) or 0.0
                                )
                                if mr_v >= 15.0:
                                    mr_cands.append((-mr_v, int(nb), nb))
                        if mr_cands:
                            mr_cands.sort()
                            pick_m = mr_cands[0][2]
                            add_nodes.append(pick_m)
                            working.add(pick_m)
                            working_full.add(pick_m)
                            continue
                        # 2-3 hop fallback to Mana Flask Recovery (22115 / 53958) if none directly adjacent.
                        q_m: list[tuple[str, list[str]]] = [(n, [n]) for n in sorted(working_full, key=int)]
                        vis_m = set(working_full)
                        m_path: list[str] | None = None
                        hm = 0
                        while hm < len(q_m):
                            cur_m, p_m = q_m[hm]
                            hm += 1
                            if cur_m in ("22115", "53958") and cur_m not in working:
                                m_path = p_m[1:]
                                break
                            if len(p_m) >= 4:
                                continue
                            for nb_m in v10.ADJ.get(cur_m, ()):
                                if nb_m in vis_m or nb_m in disc:
                                    continue
                                nd_m = v10.RAW_NODES.get(nb_m) or {}
                                if nd_m.get("ascendancyName") or nd_m.get("isMastery") or nd_m.get("isKeystone"):
                                    continue
                                vis_m.add(nb_m)
                                q_m.append((nb_m, [*p_m, nb_m]))
                        if not m_path:
                            break
                        for n_m in m_path:
                            if n_m not in working:
                                add_nodes.append(n_m)
                                working.add(n_m)
                                working_full.add(n_m)
                    protected = set(add_nodes) | set(v10.JEWEL_NODES) | {v10.START_ID, "52971", "48974", "34324"}
                    target_pts = len(base_nodes) + len(disc)

                    def _is_def_keep(nid_k: str) -> bool:
                        st_k = v7sim.V7_NODE_STATS.get(nid_k, {})
                        if any(
                            st_k.get(kf)
                            for kf in (
                                "es_pct",
                                "flat_es",
                                "flat_life",
                                "life_pct",
                                "ev_pct",
                                "move_speed",
                                "flask_mana_rec_inc",
                            )
                        ):
                            return True
                        txt_k = " ".join(str(x) for x in (v10.RAW_NODES.get(nid_k) or {}).get("stats", ()))
                        return "Energy Shield" in txt_k or "Movement Speed" in txt_k or "Shade" in txt_k

                    while len(working) > target_pts:
                        leaves = [
                            n
                            for n in sorted(working, key=int)
                            if n not in protected
                            and sum(1 for nb in v10.ADJ.get(n, ()) if nb in working_full) <= 1
                            and not _is_def_keep(n)
                        ]
                        if not leaves:
                            leaves = [
                                n
                                for n in sorted(working, key=int)
                                if n not in protected
                                and sum(1 for nb in v10.ADJ.get(n, ()) if nb in working_full) <= 1
                                and not v7sim.V7_NODE_STATS.get(n, {}).get("move_speed")
                            ]
                        if not leaves:
                            return None
                        from sebbuild_poe2.invoker import passive_search as _ps_ms

                        leaves.sort(
                            key=lambda n: (
                                0 if _ps_ms._is_dead_category_node(n, base_rec) else 1,
                                1 if (v10.RAW_NODES.get(n) or {}).get("isNotable") else 0,
                                opt._invoker_node_heuristic(n),
                                int(n),
                            )
                        )
                        drop_n = leaves[0]
                        working.remove(drop_n)
                        working_full.remove(drop_n)
                    while len(working) < target_pts:
                        adj_fill = sorted(
                            {
                                nb
                                for u in working_full
                                for nb in v10.ADJ.get(u, ())
                                if nb not in working_full
                                and nb not in v10.ATTR_NODES
                                and nb not in v10.JEWEL_NODES
                                and not (v10.RAW_NODES.get(nb) or {}).get("ascendancyName")
                                and not (v10.RAW_NODES.get(nb) or {}).get("isMastery")
                                and not (v10.RAW_NODES.get(nb) or {}).get("isKeystone")
                                and (v10.RAW_NODES.get(nb) or {}).get("stats")
                            },
                            key=lambda n: (-opt._invoker_node_heuristic(n), int(n)),
                        )
                        if not adj_fill:
                            return None
                        working.add(adj_fill[0])
                        working_full.add(adj_fill[0])
                    sock_ids = sorted(working & set(v10.JEWEL_NODES), key=int)
                    if len(sock_ids) < 3:
                        return None
                    em_cd_ms2 = (
                        ("inc_crit_dmg", "suffix", 16.0),
                        ("inc_ms", "suffix", 2.0),
                        ("inc_dmg_vs_rare_unique", "prefix", 16.0),
                    )
                    em_as_ms2 = (
                        ("inc_as", "suffix", 3.0),
                        ("inc_ms", "suffix", 2.0),
                        ("inc_dmg_vs_rare_unique", "prefix", 16.0),
                    )
                    sap_es_cd_2m = (
                        ("inc_es", "prefix", 16.0),
                        ("inc_crit_dmg", "suffix", 16.0),
                    )
                    jwl = [
                        v7sim.serialize_jewel(
                            _template_jewel("Emerald", em_cd_ms2 if k_j == 0 else em_as_ms2, sid_j)
                            if k_j < 3
                            else _template_jewel("Sapphire", sap_es_cd_2m, sid_j)
                        )
                        for k_j, sid_j in enumerate(sock_ids)
                    ]
                    ordered = sorted(working, key=int)
                    return {
                        "nodes": ordered,
                        "jewel_base_nodes": ordered,
                        "disconnected_nodes": [],
                        "amulet_anoint": anoint,
                        "jewel_loadout": jwl,
                    }

                # Late <=25D: Honest CoEA Comet + Elemental Conflux + Lavianga + >=45% MS speed-clear (0 Volatile Shades,
                # 0 dead Projectile nodes, 0 Imbibed Power!) across Grace+Thunder & Blizzard+Grace.
                _ms_acc_patch = _ms_speed_tree_and_jewels(
                    s_rec, anoint="Acceleration", extra_es_nodes=0, extra_mana_nodes=0
                )
                _us4_late = {
                    **dict(s_rec.get("utility_supports") or {}),
                    "shroud_resilient": False,
                    "shroud_deatheater": False,
                    "shroud_mag_area": False,
                    "conflux_prolonged_dur": False,
                    "conflux_uhtred": "none",
                    "grim_uhtred_exodus": False,
                    "grim_defensive_buff": "none",
                    "gd_defensive_buff": "none",
                }
                _sa_cc2_conc = [
                    "Efficiency II",
                    "Close Combat II",
                    "Elemental Armament II",
                    "Ice Bite II",
                    "Concentrated Area",
                ]
                for _a_lbl, _a_spec in _meta_ascs[:2]:
                    if _a_spec is None:
                        continue
                    _clean_late_base: dict[str, Any] = {
                        "helm_mode_override": None,
                        "ring_polcirkeln": False,
                        "ring_original_sin": False,
                        "belt_cowards_legacy": False,
                        "use_jagged_edge": False,
                        "use_despair": False,
                        "use_belmunds_bane": False,
                        "use_blade_vortex": False,
                        "use_ethereal_knives": False,
                        "use_shadow_extraction": False,
                        "use_hollow_form": False,
                        "use_wb_glory_battery": False,
                        "clear_skill_mode": "shadow_assault",
                        "boss_skill_mode": "shadow_assault",
                        "weapon_style": "triple_ele",
                        "weapon_base": "Hexed Blade",
                        "oh_weapon_base": "Hexed Blade",
                    }
                    if _ms_acc_patch is not None:
                        for _mm_lbl, _mm_extra in (
                            (
                                "coea11_acc_hr",
                                {
                                    "meta_trigger_mode": "coea_comet",
                                    "meta_comet_supports": ["Spell Cascade"],
                                    "utility_gem_lv_cap": 11,
                                    "amulet_anoint": "Acceleration",
                                    "gear_suffix_profile": "helm_ruin",
                                    "clarity_tier": 2,
                                    "precision_tier": 1,
                                },
                            ),
                            (
                                "coea11_xs_hr",
                                {
                                    "meta_trigger_mode": "coea_comet",
                                    "meta_comet_supports": ["Spell Cascade"],
                                    "utility_gem_lv_cap": 11,
                                    "amulet_anoint": "Cross Strike",
                                    "gear_suffix_profile": "helm_ruin",
                                    "clarity_tier": 2,
                                    "precision_tier": 1,
                                },
                            ),
                        ):
                            _p_ms = {
                                **_clean_late_base,
                                "ascendancy_key": _a_spec["key"],
                                "asc_nodes": list(_a_spec["asc_nodes"]),
                                "asc_overrides": dict(_a_spec["asc_overrides"]),
                                "amulet_mode": "amber",
                                "boots_mode": "rare",
                                "body_mode_override": "rare_garb",
                                "belt_mode": "default",
                                "rune_profile": "budget_ele",
                                "herald_mode": "none",
                                "extra_spirit_buff": "elemental_conflux",
                                "use_blink": False,
                                "blink_support_mode": "none",
                                "use_volatile_shades": False,
                                "use_ghost_dance": False,
                                "use_blasphemy_curse": False,
                                "blasphemy_curse": None,
                                "use_wind_dancer": False,
                                "use_her_decl": False,
                                "use_cloak": False,
                                "use_lavianga": True,
                                "bon_quality": 0,
                                "precision_tier": 0,
                                "utility_supports": _us4_late,
                                **_ms_acc_patch,
                                **_mm_extra,
                            }
                            _p_ms.update(_sa_patch(_sa_cc2_conc, tier))
                            tasks.append(
                                {
                                    "tier": tier,
                                    "origin": f"{tag}:{_a_lbl}_{_mm_lbl}_conflux_ms45_cc2",
                                    "rec": _apply_patch(s_rec, _p_ms),
                                    "max_rounds": max(max_rounds, 3),
                                    "force_polish": True,
                                    "preserve_ms_floor": 45.0,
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


def _global_tree_and_jewel_opt_worker(task: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """Run blank-slate / warm-start ``core.exact_tree_solver`` + full ``optimize_invoker_jewels_for_record`` on one candidate.

    100% equal-footing across Invoker, Acolyte of Chayula, and Martial Artist over ALL ~4,282 reachable Monk nodes!
    """
    from sebbuild_poe2.invoker import builder as _inv_b
    from sebbuild_poe2.invoker import optimizer as opt

    t = str(task["tier"]).strip().lower()
    tag = str(task["tag"])
    rec = copy.deepcopy(task["rec"])
    blank_slate = bool(task.get("blank_slate", True))
    max_iters = int(task.get("max_iters", 4))
    pareto_profile = str(task.get("pareto_profile", "standard"))
    polish_rounds = int(task.get("polish_rounds", 8))
    polish_branch = bool(task.get("polish_branch", True))
    w_boss = float(task.get("w_boss", _core_scoring.UNIFIED_BOSS_WEIGHT))
    w_clear = float(task.get("w_clear", _core_scoring.UNIFIED_CLEAR_WEIGHT))
    w_exp_clear = float(task.get("w_exp_clear", _core_scoring.UNIFIED_EXPEDITION_CLEAR_WEIGHT))
    req_nodes = tuple(str(x) for x in (task.get("required_nodes") or ()))
    max_jw_div = opt.WHOLE_BUILD_JEWEL_SUBBUDGET_DIV.get(t)

    vk = str(rec.get("variant") or ("v8_ele_early" if t == "early" else "v8_ele_honed"))
    vcfg = v7sim.V7_VARIANTS.get(vk, v7sim.V7_VARIANTS["v8_ele_honed"])
    kw = _inv_b._extract_endgame_stage_kwargs(rec, t, vcfg)

    cfg: dict[str, Any] = {
        **rec,
        **kw,
        "tier": t,
        "sup": str(rec.get("supports") or opt.DEFAULT_SUP_BY_TIER[t]),
        "anoint": rec.get("amulet_anoint") or ("Patient Barrier" if t == "early" else "Celestial Concoction"),
        "karui": str(rec.get("karui_lesson") or "kaom"),
        "ee_prof": rec.get("ee_support_profile"),
        "use_solar": bool(kw["use_solar_amulet"]),
        "buff": kw["extra_spirit_buff"],
    }
    base_gp = str(cfg.get("gear_suffix_profile") or "balanced")
    gp_opts = [base_gp]
    if "+" not in base_gp:
        gp_opts.extend([f"{base_gp}+int_ring", f"{base_gp}+int_gloves", f"{base_gp}+dex_gloves"])

    init_n = None if blank_slate else list(rec.get("jewel_base_nodes") or rec.get("nodes") or ())
    out_cands: list[tuple[str, dict[str, Any]]] = []
    try:
        nodes, r_sol, s_stats = opt.solve_invoker_passive_tree_global(
            t,
            cfg,
            initial_nodes=init_n,
            required_nodes=req_nodes,
            max_iters=max_iters,
            pareto_profile=pareto_profile,
            do_local_polish=True,
            polish_max_rounds=polish_rounds,
            polish_branch_swaps=polish_branch,
            gear_attr_profiles=gp_opts,
            w_boss=w_boss,
            w_clear=w_clear,
            w_exp_clear=w_exp_clear,
            seed=2026 + sum(ord(c) for c in tag),
        )
    except (ValueError, RuntimeError, KeyError, AssertionError):
        return []
    if not nodes or r_sol is None:
        return []

    win_gp = str(s_stats.get("gear_suffix_profile") or base_gp)
    rec_tree = _apply_patch(
        rec,
        {
            "nodes": list(nodes),
            "jewel_base_nodes": list(nodes),
            "disconnected_nodes": [],
            "gear_suffix_profile": win_gp,
            "jewel_loadout": [v7sim.serialize_jewel(j) for j in opt._dynamic_baseline_jewels(t, nodes)],
        },
    )
    out_cands.append((f"{tag}_tree", rec_tree))

    # Full 9-family jewel optimization (including Chaos jewels for Chayula!) on the globally optimal tree
    try:
        jw_opt = opt.optimize_invoker_jewels_for_record(
            t,
            rec_tree,
            base_nodes=nodes,
            max_jewel_total_div=max_jw_div,
            top_per_socket=6,
            top_joint_full_verify=8,
        )
    except (ValueError, RuntimeError, KeyError, AssertionError):
        jw_opt = None
    if jw_opt is not None:
        jw_base = sorted(jw_opt["base_nodes"], key=int)
        jw_disc = sorted(jw_opt["disconnected_nodes"], key=int)
        rec_jw = _apply_patch(
            rec_tree,
            {
                "nodes": sorted(set(jw_base) | set(jw_disc), key=int),
                "jewel_base_nodes": jw_base,
                "disconnected_nodes": jw_disc,
                "jewel_loadout": list(jw_opt["serialized_loadout"]),
                "jewel_cost_div": round(float(jw_opt["total_price_div"]), 4),
            },
        )
        out_cands.append((f"{tag}_tree_jw", rec_jw))
        # Quick non-overlapping anoint polish on the exact (tree + jewels)
        an_cur = str(rec_jw.get("amulet_anoint") or "")
        used_n = set(jw_base) | set(jw_disc)
        if v7sim._resolve_anoint_nid(an_cur) in used_n:
            best_an, _ = opt._pick_best_non_overlapping_anoint(
                t,
                jw_base,
                {**cfg, "gear_suffix_profile": win_gp},
                jewel_loadout=jw_opt["winning_loadout"],
                disconnected_nodes=jw_disc,
            )
            if best_an and best_an != an_cur:
                out_cands.append((f"{tag}_tree_jw_an", _apply_patch(rec_jw, {"amulet_anoint": best_an})))
    return out_cands


def select_tier_fun_comfort(
    tier: str,
    primary_rec: dict[str, Any],
    pool_recs: Sequence[dict[str, Any]] = (),
    *,
    incumbent_rec: dict[str, Any] | None = None,
    workers: int = 1,
    mid_ceiling_div: float | None = None,
    prior_champion_recs: Sequence[dict[str, Any]] = (),
    run_global_tree_opt: bool = True,
    allowed_ascendancies: Sequence[str] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run two-phase fair ``fun_comfort`` selection for ``late`` or ``chase``.

    Returns ``(winning_rec, evidence_payload)`` where ``evidence_payload`` contains
    ``damage_optimum_ref``, ``fun_comfort_breakdown``, and ``fun_comfort_runner_ups``.

    The search itself never starts from ``incumbent_rec`` or ``prior_champion_recs`` (the previous run's exact
    DamageOptimumRef boss/clear champions); both are only re-evaluated and compete as extra candidates at the end.
    Re-running with a run's own winner and champions therefore sees a subset of that run's candidate set that still
    contains the winner and both champions, i.e. the same reference and the same winner (a fixed point).
    """
    t = str(tier).strip().lower()
    if t not in ("late", "chase"):
        raise ValueError(f"select_tier_fun_comfort only supports late/chase, got {tier!r}")
    allowed_asc_set: frozenset[str] | None = (
        frozenset(v7sim.normalize_monk_ascendancy(a) for a in allowed_ascendancies) if allowed_ascendancies else None
    )
    check_budget = t == "late"
    seen_sigs: set[str] = set()
    all_legal: list[dict[str, Any]] = []
    class_stats: dict[str, dict[str, int]] = {
        asc: {"attempted": 0, "accepted": 0, "rejected": 0} for asc in MONK_ASCENDANCIES
    }
    n_pool_w = 1 if _in_worker_process() else default_max_workers(workers)
    # Raw damage of every candidate rejected by acceptance / budget (any pass), so the joint ascent can pair a
    # previously rejected Mana-starved move with a repairing move even if an earlier pass evaluated it first.
    rej_all: list[dict[str, Any]] = []

    def _is_ship_shroud_noeff(r_chk: Mapping[str, Any]) -> bool:
        return str(((r_chk.get("rec") or {}).get("utility_supports") or {}).get("shroud_eff") or "none") == "none"

    def _build_ref(rows: Sequence[dict[str, Any]]) -> tuple[fc.DamageOptimumRef, dict[str, Any], dict[str, Any]]:
        boss_ch = max(rows, key=lambda r: (r["metrics"].boss_dps, r["score"], r["sig"]))
        clear_ch = max(rows, key=lambda r: (r["metrics"].clear_dps, r["score"], r["sig"]))
        noeff_idxs = [i for i, r in enumerate(rows) if _is_ship_shroud_noeff(r)]
        axis_tuples = [
            (
                float(r["metrics"].boss_dps),
                float(r["metrics"].clear_dps),
                float(
                    r["metrics"].expedition_clear_dps
                    if r["metrics"].expedition_clear_dps is not None
                    else r["metrics"].clear_dps
                ),
            )
            for r in rows
        ]
        ref_obj, used_unified, unified_idx = fc.build_feasible_damage_ref(
            t,
            axis_tuples,
            boss_metric="sustained_boss_dps",
            clear_metric="clear_dps",
            expedition_clear_metric="expedition_clear_dps",
            threshold_frac=fc.MIN_DAMAGE_FLOOR_FRAC,
            eligible_indices=noeff_idxs if noeff_idxs else None,
        )
        if used_unified and 0 <= unified_idx < len(rows):
            boss_ch = rows[unified_idx]
            clear_ch = rows[unified_idx]
        return ref_obj, boss_ch, clear_ch

    from contextlib import nullcontext

    # Pre-warm special-variant & market price caches in the parent BEFORE forking workers.
    from sebbuild_poe2.core import special_variants as _sv_warm
    from sebbuild_poe2.invoker import budget as _bud_warm

    _sv_warm.get_all_special_variants()
    _bud_warm._flat_verified_prices()
    _bud_warm._lineage_support_prices()

    pool_cm = make_process_pool(n_pool_w) if n_pool_w > 1 else nullcontext(None)
    with pool_cm as shared_ex:
        from sebbuild_poe2.invoker import optimizer as opt

        # Step 0: Evaluate initial damage-first pool (primary + refined finalists). The exact incumbent (also present
        # in the upstream refined pool) is held out of the search and only competes at the end.
        has_inc = incumbent_rec is not None and bool(incumbent_rec.get("nodes"))
        inc_sig = opt._endgame_loadout_dedup_key(incumbent_rec, t) if has_inc else None
        init_cands: list[tuple[str, dict[str, Any]]] = [
            ("damage_first_primary", _apply_patch(primary_rec, {})),
            ("damage_first_primary_sh1", _apply_patch(primary_rec, {"shroud_gem_lv_cap": 1})),
        ]
        for i, r in enumerate(pool_recs):
            if isinstance(r, Mapping) and r.get("nodes") and opt._endgame_loadout_dedup_key(r, t) != inc_sig:
                init_cands.append((f"pool_{i}", _apply_patch(r, {})))
                if r.get("shroud_gem_lv_cap") != 1:
                    init_cands.append((f"pool_{i}_sh1", _apply_patch(r, {"shroud_gem_lv_cap": 1})))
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
                rejected_out=rej_all,
            )
        )

        # Ensure all three Monk ascendancies are represented before the Pass 1 damage sweep
        # (all 3 are benchmarked honestly for `ascendancy_coverage`, `damage_optimum_ref`, and
        # `deep_skills_head_to_head`; `allowed_ascendancies` constrains ONLY the final winner selection).
        _p1_base_rec = (
            next((r["rec"] for r in all_legal if str(r.get("origin") or "") == "primary"), all_legal[0]["rec"])
            if all_legal
            else primary_rec
        )
        asc_cands = _ensure_all_three_ascendancy_bases(t, _p1_base_rec, all_legal)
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
                rejected_out=rej_all,
            )
        )
        if not all_legal:
            raise RuntimeError(f"select_tier_fun_comfort({t}): zero legal candidates in initial pool!")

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
                rejected_out=rej_all,
            )
        )

        by_sig: dict[str, dict[str, Any]] = {}
        rej_by_sig: dict[str, dict[str, Any]] = {}
        len_indexed = [0, 0]

        def _eval_into_pool(
            cands: Sequence[tuple[str, dict[str, Any]]], rejected_out: list[dict[str, Any]] | None = None
        ) -> list[dict[str, Any]]:
            """Evaluate ``cands`` into the shared legal pool.

            Returns the newly evaluated rows PLUS origin-relabelled aliases of every already-evaluated duplicate
            (and of already-rejected duplicates into ``rejected_out``), so an ascent lineage still sees a move whose
            result another lineage / an earlier pass already produced. Aliases are never added to the pool twice.
            """
            for r_k in all_legal[len_indexed[0] :]:
                by_sig.setdefault(r_k["sig"], r_k)
            len_indexed[0] = len(all_legal)
            for rj in rej_all[len_indexed[1] :]:
                rej_by_sig.setdefault(rj["sig"], rj)
            rej_new: list[dict[str, Any]] = []
            sig_pairs: list[tuple[str, str]] = []
            rows_ev = _eval_batch(
                t,
                cands,
                seen_sigs=seen_sigs,
                workers=workers,
                check_budget=check_budget,
                mid_ceiling_div=mid_ceiling_div,
                executor=shared_ex,
                class_stats=class_stats,
                rejected_out=rej_new,
                sig_out=sig_pairs,
            )
            all_legal.extend(rows_ev)
            for r_k in rows_ev:
                by_sig.setdefault(r_k["sig"], r_k)
            len_indexed[0] = len(all_legal)
            rej_all.extend(rej_new)
            for rj in rej_new:
                rej_by_sig.setdefault(rj["sig"], rj)
            len_indexed[1] = len(rej_all)
            out_rows = list(rows_ev)
            fresh = {r_k["origin"] for r_k in rows_ev} | {rj["origin"] for rj in rej_new}
            for origin_k, sig_k in sig_pairs:
                if origin_k in fresh:
                    continue
                if sig_k in by_sig:
                    out_rows.append({**by_sig[sig_k], "origin": origin_k})
                elif sig_k in rej_by_sig:
                    rej_new.append({**rej_by_sig[sig_k], "origin": origin_k})
            if rejected_out is not None:
                rejected_out.extend(rej_new)
            return out_rows

        def _top_rows(objective: str, k: int) -> list[dict[str, Any]]:
            ranked = sorted(
                all_legal,
                key=lambda r: (
                    -(r["metrics"].boss_dps if objective == "boss" else r["metrics"].clear_dps),
                    -(r["metrics"].clear_dps if objective == "boss" else r["metrics"].boss_dps),
                    r["sig"],
                ),
            )
            return ranked[:k]

        # Pass 1b: Joint legal damage coordinate ascent (pure Boss AND pure Clear) over weapon/off-hand bases, every
        # modeled anoint, Spirit reservations, gear/rune/amulet/boots/Mageblood, SA & BoN 20Q support swaps, then
        # bounded local passive branch swaps on the champions and a final joint round on the swapped trees.
        # The damage-first primary is always an ascent start too: its (co-adapted) tree often leads to a different,
        # higher local optimum than the top single-axis Pass-1 variants.
        prim_row = next((r for r in all_legal if r["origin"] == "damage_first_primary"), None)
        jd_starts: list[tuple[dict[str, Any], str]] = []
        jd_seen: set[tuple[str, str]] = set()
        for r_s, o_s in (
            *((r, "boss") for r in _top_rows("boss", 1)),
            *((r, "clear") for r in _top_rows("clear", 1)),
            *((prim_row, o) for o in ("boss", "clear") if prim_row is not None),
        ):
            if (r_s["sig"], o_s) not in jd_seen:
                jd_seen.add((r_s["sig"], o_s))
                jd_starts.append((r_s, o_s))
        # Guarantee full-depth coordinate ascent for Acolyte of Chayula (Boss + Clear) and Martial Artist (Boss)
        # alongside Invoker while keeping total lineages <= 7 so cold 10-stage stays well under 360s!
        for asc_cls_fair, fair_objs in (
            ("acolyte_of_chayula", ("boss", "clear")),
            ("martial_artist", ("boss",)),
            ("invoker", ("boss", "clear")),
        ):
            cls_rows = [r for r in all_legal if r["ascendancy"] == asc_cls_fair]
            if not cls_rows:
                continue
            for obj_f in fair_objs:
                best_cls = max(
                    cls_rows,
                    key=lambda r: (
                        r["metrics"].boss_dps if obj_f == "boss" else r["metrics"].clear_dps,
                        r["metrics"].clear_dps if obj_f == "boss" else r["metrics"].boss_dps,
                    ),
                )
                if (best_cls["sig"], obj_f) not in jd_seen:
                    jd_seen.add((best_cls["sig"], obj_f))
                    jd_starts.append((best_cls, obj_f))
            # If Chayula's top boss start is Original Sin, also check its top non-Original-Sin (Rakiata/Hybrid) boss
            # start on Chase (where Rakiata's Flow is affordable) only if competitive (>=70% of top Chayula boss).
            if asc_cls_fair == "acolyte_of_chayula" and t == "chase":
                top_cha_boss = max(cls_rows, key=lambda r: r["metrics"].boss_dps)
                alt_osin = not bool(top_cha_boss["rec"].get("ring_original_sin", False))
                alt_rows = [r for r in cls_rows if bool(r["rec"].get("ring_original_sin", False)) == alt_osin]
                if alt_rows:
                    best_alt = max(alt_rows, key=lambda r: (r["metrics"].boss_dps, r["metrics"].clear_dps))
                    if (
                        best_alt["metrics"].boss_dps >= 0.70 * top_cha_boss["metrics"].boss_dps
                        and (best_alt["sig"], "boss") not in jd_seen
                    ):
                        jd_seen.add((best_alt["sig"], "boss"))
                        jd_starts.append((best_alt, "boss"))
        _joint_coordinate_ascent(
            t,
            jd_starts,
            tag="jd",
            rounds=2,
            eval_fn=_eval_into_pool,
            beam=1,
            max_frontier_per_objective=1,
            tree_swaps_start_round=1,
        )

        # Pass 1c: Equal-Footing Global Exact Tree Solver + Full Jewel Optimization across ALL 3 Ascendancies!
        # Runs blank-slate `core.exact_tree_solver` over 100% of ALL 4,282 reachable nodes + full 9-family
        # `optimize_invoker_jewels_for_record` on top Invoker, Acolyte of Chayula (Original Sin & Despair/Hybrid),
        # and Martial Artist candidates so NO ascendancy is ever trapped by a suboptimal seed or snake tree!
        if run_global_tree_opt and (n_pool_w > 1 or len(all_legal) >= 5):
            _gopt_tasks: list[dict[str, Any]] = []
            _gopt_seen: set[tuple[str, bool, tuple[str, ...]]] = set()
            _g_prof = "standard" if n_pool_w > 1 else "fast"
            _g_iters = 4 if n_pool_w > 1 else 2
            _g_polish = 8 if n_pool_w > 1 else 3
            for _asc_g in MONK_ASCENDANCIES:
                _asc_rows_g = [r for r in all_legal if r["ascendancy"] == _asc_g]
                if not _asc_rows_g:
                    continue
                _top_b_g = max(_asc_rows_g, key=lambda r: (r["metrics"].boss_dps, r["metrics"].clear_dps))
                _top_c_g = max(_asc_rows_g, key=lambda r: (r["metrics"].clear_dps, r["metrics"].boss_dps))
                _picks_g: list[tuple[str, dict[str, Any], tuple[str, ...]]] = [
                    (
                        f"gopt_{_asc_g[:3]}_boss",
                        _top_b_g,
                        ("59451",) if _top_b_g["rec"].get("ring_original_sin") else (),
                    ),
                ]
                if _top_c_g["sig"] != _top_b_g["sig"]:
                    _picks_g.append(
                        (
                            f"gopt_{_asc_g[:3]}_clear",
                            _top_c_g,
                            ("59451",) if _top_c_g["rec"].get("ring_original_sin") else (),
                        )
                    )
                if _asc_g == "acolyte_of_chayula":
                    # Also ensure BOTH Original Sin + Withering Disintegration AND Despair/Non-OSin compete globally!
                    _alt_osin_flag = not bool(_top_b_g["rec"].get("ring_original_sin", False))
                    _alt_cha = [
                        r for r in _asc_rows_g if bool(r["rec"].get("ring_original_sin", False)) == _alt_osin_flag
                    ]
                    if _alt_cha:
                        _top_alt = max(_alt_cha, key=lambda r: (r["metrics"].boss_dps, r["metrics"].clear_dps))
                        _picks_g.append(
                            (
                                "gopt_cha_alt",
                                _top_alt,
                                ("59451",) if _alt_osin_flag else (),
                            )
                        )
                for _tg_lbl, _row_g, _req_g in _picks_g:
                    _gk = (_row_g["sig"], True, _req_g)
                    if _gk in _gopt_seen:
                        continue
                    _gopt_seen.add(_gk)
                    _gopt_tasks.append(
                        {
                            "tier": t,
                            "tag": _tg_lbl,
                            "rec": _row_g["rec"],
                            "blank_slate": True,
                            "required_nodes": _req_g,
                            "max_iters": _g_iters,
                            "pareto_profile": _g_prof,
                            "polish_rounds": _g_polish,
                            "polish_branch": n_pool_w > 1,
                            "w_clear": 0.45 if "clear" in _tg_lbl else 0.25,
                        }
                    )
            if _gopt_tasks:
                if shared_ex is not None and len(_gopt_tasks) > 1:
                    _gopt_nested = list(shared_ex.map(_global_tree_and_jewel_opt_worker, _gopt_tasks))
                else:
                    _gopt_nested = [_global_tree_and_jewel_opt_worker(tk_g) for tk_g in _gopt_tasks]
                _gopt_cands = [pair for chunk in _gopt_nested for pair in chunk]
                if _gopt_cands:
                    _eval_into_pool(_gopt_cands)

        # Pass 2: Rich Comfort & Fun candidate sweep across top diverse seeds (all 3 ascendancies).
        p2_seeds = _pick_diverse_seeds(all_legal, max_seeds=6)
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
                rejected_out=rej_all,
            )
        )

        # Pass 2b: Bounded parallel passive-tree pool repair for high-value unique gear
        # (Nightwalker 8 Shades, Trampletoe, Choir of the Storm, Temporalis) whose rare-gear trees
        # sit right at POOL_FLOORS and lose ~450 raw pool upon unique swap.
        # Keep fast in single-worker unit tests (`workers <= 1`: repair only top-1 seed if no 5/7 candidate yet).
        prelim_pre_rep, _, _ = _build_ref(all_legal)
        has_pre_rep_winner = any(
            r["metrics"].boss_dps >= 0.82 * prelim_pre_rep.boss_dps
            and r["metrics"].clear_dps >= 0.82 * prelim_pre_rep.clear_dps
            and fc.compute_fun_comfort_score(r["metrics"], prelim_pre_rep)["passes_fun_gate"] >= 0.5
            for r in all_legal
        )
        if n_pool_w > 1 or not has_pre_rep_winner:
            rep_seeds = _pick_diverse_seeds(all_legal, max_seeds=2 if n_pool_w > 1 else 1)
            # Ensure top-2 distinct Invoker trees (e.g. primary Grace + non-Grace Solar/Blizzard) are represented.
            if n_pool_w > 1 and not has_pre_rep_winner:
                if prim_row is not None and prim_row["sig"] not in {r["sig"] for r in rep_seeds}:
                    rep_seeds.append(prim_row)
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
                # On Late, also include up to 1 distinct 3-socket Cooked (56776) + Honed Blade (53150) tree
                # from `pool_recs` (even if its raw pre-budget loadout exceeded 25D) so Pass 2b can pair it with
                # an affordable <=25D CoEA Lv11 + Conflux + >=45% MS loadout!
                if t == "late" and not any(
                    "56776" in set(r["rec"].get("jewel_base_nodes") or r["rec"].get("nodes") or ())
                    and "53150" in set(r["rec"].get("jewel_base_nodes") or r["rec"].get("nodes") or ())
                    and not (r["rec"].get("disconnected_nodes") or ())
                    for r in rep_seeds
                    if r["ascendancy"] == "invoker"
                ):
                    _ch_pool = [
                        pr_cand
                        for pr_cand in pool_recs
                        if isinstance(pr_cand, Mapping)
                        and opt._endgame_loadout_dedup_key(pr_cand, t) != inc_sig
                        and "56776" in {str(n) for n in (pr_cand.get("jewel_base_nodes") or pr_cand.get("nodes") or ())}
                        and "53150" in {str(n) for n in (pr_cand.get("jewel_base_nodes") or pr_cand.get("nodes") or ())}
                        and not (pr_cand.get("disconnected_nodes") or ())
                        and len(
                            {str(n) for n in (pr_cand.get("jewel_base_nodes") or pr_cand.get("nodes") or ())}
                            & set(opt.v10.JEWEL_NODES)
                        )
                        == 3
                        and str(pr_cand.get("ascendancy") or "invoker") == "invoker"
                    ]
                    _ch_pool.sort(
                        key=lambda c: (
                            -float((c.get("offense") or {}).get("sustained_boss_dps") or 0.0),
                            -float(c.get("score") or 0.0),
                        )
                    )
                    for pr_cand in _ch_pool:
                        p_ns = {str(n) for n in (pr_cand.get("jewel_base_nodes") or pr_cand.get("nodes") or ())}
                        tk_pr = tuple(sorted(p_ns))
                        if tk_pr not in inv_trees_seen:
                            rep_seeds.append(
                                {"rec": dict(pr_cand), "ascendancy": "invoker", "sig": f"pool_ch_{len(rep_seeds)}"}
                            )
                            inv_trees_seen.add(tk_pr)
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
                            rejected_out=rej_all,
                        )
                    )

        # Preliminary ref to pick top-6 comfort finalists PLUS top-3 >=75% damage-floor passers for joint polish.
        prelim_ref, prelim_boss_ch, prelim_clear_ch = _build_ref(all_legal)
        # Jewel templates of the current pure-damage champions, transplanted onto every polish seed.
        champ_jewel_templates = sorted(
            {
                (
                    str(j["base_type"]),
                    tuple(
                        sorted(
                            (str(m["stat_key"]), str(m["affix_type"]), float(m["value"])) for m in j.get("mods") or ()
                        )
                    ),
                )
                for ch_row in (prelim_boss_ch, prelim_clear_ch)
                for j in ch_row["rec"].get("jewel_loadout") or ()
                if isinstance(j, Mapping) and j.get("family") == "standard_rare"
            }
        )

        top_comfort = sorted(
            all_legal,
            key=lambda r: _invoker_rank_key(r, prelim_ref),
            reverse=True,
        )[:6]
        seen_pol_sigs = {r["sig"] for r in top_comfort}
        top_floor_extra = sorted(
            (
                r
                for r in all_legal
                if r["sig"] not in seen_pol_sigs and fc.metrics_pass_damage_floor(r["metrics"], prelim_ref)
            ),
            key=lambda r: (
                fc.compute_fun_comfort_score(r["metrics"], prelim_ref)["criteria_met_count"],
                fc.compute_fun_comfort_score(r["metrics"], prelim_ref)["total"],
            ),
            reverse=True,
        )[:3]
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
            for jw_base, jw_mods in champ_jewel_templates:
                jw_cand = _apply_joint_patch(crec, {_JEWEL_TEMPLATE_KEY: (jw_base, jw_mods)})
                if jw_cand is not None:
                    polish_cands.append((f"pol{c_idx}:{_jewel_template_label(jw_base, jw_mods)}", jw_cand))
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
                rejected_out=rej_all,
            )
        )

        # Local-optimum reference ascent (R3 Blocker #2 fix): run a single-axis + tree-swap + jewel/support/anoint
        # damage ascent on the fresh search's boss & clear champions BEFORE Pass 3 so no legal 1-move upgrade
        # (including non-articulation cycle swaps) can later improve DamageOptimumRef and push the winner below 75%.
        verified_ref_sigs: set[tuple[str, str]] = set()
        verified_ref_vals: dict[str, float] = {"boss": 0.0, "clear": 0.0}

        def _ascent_verify_reference_champions(tag_prefix: str) -> bool:
            _, init_boss_ch, init_clear_ch = _build_ref(all_legal)
            prev_boss = float(init_boss_ch["metrics"].boss_dps)
            prev_clear = float(init_clear_ch["metrics"].clear_dps)
            any_ran = False
            for _ref_it in range(6):
                _, cur_boss_ch, cur_clear_ch = _build_ref(all_legal)
                ref_starts: list[tuple[dict[str, Any], str]] = []
                for ch_row, ch_obj in ((cur_boss_ch, "boss"), (cur_clear_ch, "clear")):
                    if (ch_row["sig"], ch_obj) not in verified_ref_sigs:
                        ref_starts.append((ch_row, ch_obj))
                if not ref_starts:
                    break
                any_ran = True
                _joint_coordinate_ascent(
                    t,
                    ref_starts,
                    tag=f"{tag_prefix}_i{_ref_it}",
                    rounds=4,
                    eval_fn=_eval_into_pool,
                    beam=1,
                    max_frontier_per_objective=1,
                    include_cycle_nodes=True,
                    include_pair_extensions=True,
                )
                # Mark ONLY champions whose own full 1-move neighbourhood was actually expanded above.
                # Any new champion discovered during ascent or the Shroud sweep remains unverified and is
                # expanded on the next iteration until both Boss & Clear references are strict 1-move optima!
                for ch_row, ch_obj in ref_starts:
                    verified_ref_sigs.add((ch_row["sig"], ch_obj))
                # Exact dense sweep over all legal `shroud_gem_lv_cap` levels (1..20 + None, both with and without
                # BoN Elemental Focus) on the boss reference champion so the Boss DamageOptimumRef is never undercut
                # by skipped intermediate Shroud levels or BoN Elemental Focus suppressing Mana Remnants.
                _, _bc_pre_sh, _ = _build_ref(all_legal)
                _bc_rec_sh = _bc_pre_sh["rec"]
                _bc_bon_sh = list(_bc_rec_sh.get("bon_supports") or ())
                _bc_bon_opts: list[tuple[str, list[str] | None]] = [("cur", None)]
                if (
                    str(_bc_rec_sh.get("clear_skill_mode") or "") == "blade_of_night"
                    and "Elemental Focus" in _bc_bon_sh
                ):
                    _bc_bon_opts.append(("noef", [s for s in _bc_bon_sh if s != "Elemental Focus"]))
                _sh_ref_cands: list[tuple[str, dict[str, Any]]] = []
                for _blbl_sh, _bval_sh in _bc_bon_opts:
                    for _shc_ref in (*range(1, 21), None):
                        _p_sh_ref: dict[str, Any] = {"shroud_gem_lv_cap": _shc_ref}
                        if _bval_sh is not None:
                            _p_sh_ref["bon_supports"] = list(_bval_sh)
                            _p_sh_ref["bon_supports_override"] = list(_bval_sh)
                        _sh_ref_cands.append(
                            (
                                f"{tag_prefix}_i{_ref_it}_shcap_{_blbl_sh}_{_shc_ref}",
                                _apply_patch(_bc_rec_sh, _p_sh_ref),
                            )
                        )
                if _sh_ref_cands:
                    _eval_into_pool(_sh_ref_cands)
            if not any_ran:
                return False
            _, new_boss_ch, new_clear_ch = _build_ref(all_legal)
            verified_ref_vals["boss"] = max(verified_ref_vals["boss"], float(new_boss_ch["metrics"].boss_dps))
            verified_ref_vals["clear"] = max(verified_ref_vals["clear"], float(new_clear_ch["metrics"].clear_dps))
            return float(new_boss_ch["metrics"].boss_dps) > prev_boss * (1.0 + 1e-9) or float(
                new_clear_ch["metrics"].clear_dps
            ) > prev_clear * (1.0 + 1e-9)

        # Evaluate prior run's pure-damage champions BEFORE ref_pre (and WITHOUT pre-marking them verified) so
        # `ref_pre` ascends EVERY champion (including prior champions under newly added 2-node pair swaps) to a true
        # local optimum BEFORE Pass 3 optimizes against DamageOptimumRef — guaranteeing both >=75% true local-opt
        # headroom and an exact fixed point across consecutive runs.
        prior_champ_cands: list[tuple[str, dict[str, Any]]] = []
        for i, r in enumerate(prior_champion_recs):
            if isinstance(r, Mapping) and r.get("nodes"):
                prior_champ_cands.append((f"prior_champion_{i}", _apply_patch(r, {})))
                if r.get("shroud_gem_lv_cap") != 1:
                    prior_champ_cands.append((f"prior_champion_{i}_sh1", _apply_patch(r, {"shroud_gem_lv_cap": 1})))
                _us_pc = dict(r.get("utility_supports") or {})
                if _us_pc.get("whispers_cast_mode") != "never":
                    prior_champ_cands.append(
                        (
                            f"prior_champion_{i}_sh1_whnev",
                            _apply_patch(
                                r,
                                {
                                    "shroud_gem_lv_cap": 1,
                                    "utility_supports": {**_us_pc, "whispers_cast_mode": "never"},
                                },
                            ),
                        )
                    )
        if prior_champ_cands:
            _eval_into_pool(prior_champ_cands)

        _ascent_verify_reference_champions("ref_pre")

        # Pass 3: Fun-preserving joint damage recovery. Re-run the SAME joint ascent (incl. Shadow Assault support
        # swaps, weapons, anoints, Spirit, gear, passive swaps) on the top >= 5/7 fun candidates, maximizing
        # min(boss/ref_boss, clear/ref_clear) against the live reference while keeping the fun gate. Any candidate it
        # evaluates also raises ``DamageOptimumRef`` if it beats the current pure-damage maxima.
        def _live_ref() -> fc.DamageOptimumRef:
            return _build_ref(all_legal)[0]

        def _fun_arch_key(row: Mapping[str, Any]) -> tuple[str, str, bool, str, str, bool, str]:
            rec_r = row["rec"]
            return (
                str(row["ascendancy"]),
                str(row["clear_skill_mode"]),
                bool(row["use_blink"]),
                str(rec_r.get("meta_trigger_mode") or "none"),
                str(row["herald_mode"]),
                bool(rec_r.get("use_volatile_shades", False)),
                str(rec_r.get("boots_mode") or "rare"),
            )

        ref_p3 = _live_ref()
        fun_rows = sorted(
            (r for r in all_legal if fc.compute_fun_comfort_score(r["metrics"], ref_p3)["passes_fun_gate"] >= 0.5),
            key=lambda r: (-_objective_value(r, "fun", ref_p3), r["sig"]),
        )
        fun_starts: list[tuple[dict[str, Any], str]] = []
        seen_fun_sigs: set[str] = set()
        seen_fun_arch: set[tuple[str, str, bool, str, str, bool, str]] = set()
        # Seed Pareto corners (highest-boss fun build already >=75% clear, highest-clear fun build already >=75% boss)
        # alongside top diverse flashy-archetype balanced fun builds so neither corner nor flashy archetype is starved.
        for corner_pool, corner_key in (
            (
                [r for r in fun_rows if r["metrics"].clear_dps >= ref_p3.threshold_frac * ref_p3.clear_dps],
                lambda r: (-float(r["metrics"].boss_dps), r["sig"]),
            ),
            (
                [r for r in fun_rows if r["metrics"].boss_dps >= ref_p3.threshold_frac * ref_p3.boss_dps],
                lambda r: (-float(r["metrics"].clear_dps), r["sig"]),
            ),
        ):
            if corner_pool:
                best_c = min(corner_pool, key=corner_key)
                if best_c["sig"] not in seen_fun_sigs:
                    seen_fun_sigs.add(best_c["sig"])
                    seen_fun_arch.add(_fun_arch_key(best_c))
                    fun_starts.append((best_c, "fun"))
        for r in fun_rows:
            if r["sig"] in seen_fun_sigs:
                continue
            key_f = _fun_arch_key(r)
            if key_f in seen_fun_arch:
                continue
            seen_fun_sigs.add(r["sig"])
            seen_fun_arch.add(key_f)
            fun_starts.append((r, "fun"))
            if len(fun_starts) >= 4:
                break
        for asc_cls_f in ("acolyte_of_chayula", "martial_artist", "invoker"):
            cls_fun = [r for r in fun_rows if r["ascendancy"] == asc_cls_f and r["sig"] not in seen_fun_sigs]
            if cls_fun and len(fun_starts) < 5:
                seen_fun_sigs.add(cls_fun[0]["sig"])
                fun_starts.append((cls_fun[0], "fun"))
        if fun_starts:
            _joint_coordinate_ascent(
                t,
                fun_starts,
                tag="fd",
                rounds=2,
                eval_fn=_eval_into_pool,
                ref_fn=_live_ref,
                tree_swaps_start_round=1,
            )

        # Pass 3b: Pareto-corner recovery when Pass 3 shifted DamageOptimumRef (e.g. a late-round clear/boss
        # breakthrough raised the 75% floor) or no >= 5/7 fun candidate clears both floors yet. Seeds the balanced
        # leader plus the best >= 5/7 fun candidates already above the clear floor (needs boss) and boss floor (needs
        # clear) so a late-round champion gets full joint rounds to recover its lagging dimension.
        ref_p3b = _live_ref()
        p3_winners = [
            r
            for r in all_legal
            if fc.metrics_pass_damage_floor(r["metrics"], ref_p3b)
            and fc.compute_fun_comfort_score(r["metrics"], ref_p3b)["passes_fun_gate"] >= 0.5
        ]
        has_p3_winner = bool(p3_winners)
        tight_headroom = has_p3_winner and max(_objective_value(r, "fun", ref_p3b) for r in p3_winners) < 0.752
        ref_shifted = (
            ref_p3b.boss_dps > ref_p3.boss_dps * 1.01
            or ref_p3b.clear_dps > ref_p3.clear_dps * 1.01
            or (
                ref_p3b.expedition_clear_dps is not None
                and ref_p3.expedition_clear_dps is not None
                and ref_p3b.expedition_clear_dps > ref_p3.expedition_clear_dps * 1.01
            )
        )

        def _seed_invoker_hybrids(tag_prefix: str) -> None:
            """Seed balanced Invoker hybrid candidates (combining Invoker's top Boss & Clear champions +
            budget-safe 2-mod jewel variants and 5-link Close Combat II BoN setups) so coherent-ascendancy
            Invoker always gets a fair shot to clear >=75% of BOTH global Boss & Clear references."""
            _inv_all = [r for r in all_legal if r["ascendancy"] == "invoker"]
            if not _inv_all:
                return
            _inv_bc = max(
                _inv_all,
                key=lambda r: (float(r["metrics"].boss_dps), float(r["metrics"].clear_dps), float(r["score"])),
            )
            _inv_cc = max(
                _inv_all,
                key=lambda r: (float(r["metrics"].clear_dps), float(r["metrics"].boss_dps), float(r["score"])),
            )
            _inv_hybs: list[tuple[str, dict[str, Any]]] = []
            _c_bon = list(_inv_cc["rec"].get("bon_supports") or ())
            _bc_base_n = list(_inv_bc["rec"].get("jewel_base_nodes") or _inv_bc["rec"].get("nodes") or ())
            _bc_socks = sorted((str(n) for n in _bc_base_n if str(n) in opt.v10.JEWEL_NODES), key=int)
            _inv_asc_bgst = next(
                (a for a in opt.ENUMERATED_ASCENDANCIES if a.get("key") == "asc_blizzard_grace_sunder_thunder"),
                None,
            )
            _hyb_ascs: list[tuple[str, dict[str, Any]]] = [
                (
                    "casc",
                    {
                        "ascendancy_key": _inv_cc["rec"].get("ascendancy_key"),
                        "asc_nodes": list(_inv_cc["rec"].get("asc_nodes") or ()),
                        "asc_overrides": dict(_inv_cc["rec"].get("asc_overrides") or {}),
                    },
                )
            ]
            if _inv_asc_bgst is not None and _inv_asc_bgst.get("key") != _inv_cc["rec"].get("ascendancy_key"):
                _hyb_ascs.append(
                    (
                        "bgst",
                        {
                            "ascendancy_key": _inv_asc_bgst["key"],
                            "asc_nodes": list(_inv_asc_bgst["asc_nodes"]),
                            "asc_overrides": dict(_inv_asc_bgst["asc_overrides"]),
                        },
                    )
                )
            _cc_jws_raw = _inv_cc["rec"].get("jewel_loadout") or ()
            _jw_variants: list[tuple[str, list[dict[str, Any]] | None]] = [("basejw", None)]
            if _cc_jws_raw and len(_cc_jws_raw) == len(_bc_socks):
                _remapped_cc = []
                for _jw_it, _snid in zip(_cc_jws_raw, _bc_socks, strict=True):
                    _jwc = copy.deepcopy(_jw_it)
                    _jwc["socket_nid"] = _snid
                    _remapped_cc.append(_jwc)
                _jw_variants.append(("cjw", _remapped_cc))
            _bc_jws_raw = _inv_bc["rec"].get("jewel_loadout") or ()
            _bc2m_jws: list[dict[str, Any]] | None = None
            if _bc_jws_raw:
                _jws_2m = copy.deepcopy(list(_bc_jws_raw))
                for _jwi in _jws_2m:
                    if _jwi.get("family") == "standard_rare" and len(_jwi.get("mods") or ()) >= 3:
                        _jwi["mods"] = [m for m in _jwi["mods"] if m.get("stat_key") != "inc_dagger"][:2]
                        if len(_jwi["mods"]) == 2:
                            _bc2m_jws = _jws_2m
                            _jw_variants.append(("bc2m", _jws_2m))
                        break
            if _c_bon:
                _inv_hybs.append(
                    (
                        f"{tag_prefix}_bc_cbon",
                        _apply_patch(
                            _inv_bc["rec"],
                            {
                                "bon_supports": list(_c_bon),
                                "bon_supports_override": list(_c_bon),
                                "shroud_gem_lv_cap": 1,
                            },
                        ),
                    )
                )
                for _albl, _apatch in _hyb_ascs:
                    for _jlbl, _jval in _jw_variants:
                        for _sh_v in (1, None):
                            _p_hyb: dict[str, Any] = {
                                "bon_supports": list(_c_bon),
                                "bon_supports_override": list(_c_bon),
                                **_apatch,
                                "shroud_gem_lv_cap": _sh_v,
                            }
                            if _jval is not None:
                                _p_hyb["jewel_loadout"] = copy.deepcopy(_jval)
                            _inv_hybs.append(
                                (f"{tag_prefix}_{_albl}_{_jlbl}_{_sh_v}", _apply_patch(_inv_bc["rec"], _p_hyb))
                            )
            # Balanced 5-link Invoker BoN setups (Close Combat II + Elemental Focus + Blazing Critical /
            # Rapid Attacks II) paired with key balanced-clear levers + budget-safe 2-mod jewel downgrade.
            _bon5_jw_opts: list[tuple[str, list[dict[str, Any]] | None]] = [("basejw", None)]
            if _bc2m_jws is not None:
                _bon5_jw_opts.append(("bc2m", _bc2m_jws))
            for _albl, _apatch in _hyb_ascs:
                for _jlbl, _jval in _bon5_jw_opts:
                    for _blbl, _bon5 in (
                        (
                            "cc2efbc",
                            [
                                "Magnified Area II",
                                "Elemental Armament II",
                                "Close Combat II",
                                "Elemental Focus",
                                "Blazing Critical",
                            ],
                        ),
                        (
                            "cc2efra",
                            [
                                "Magnified Area II",
                                "Elemental Armament II",
                                "Close Combat II",
                                "Elemental Focus",
                                "Rapid Attacks II",
                            ],
                        ),
                    ):
                        for _llbl, _lpatch in (
                            ("base", {}),
                            ("helm_crit", {"gear_suffix_profile": "helm_crit"}),
                            ("overwhelm", {"amulet_anoint": "Overwhelming Strike"}),
                            (
                                "bv",
                                {
                                    "use_blade_vortex": True,
                                    "use_blasphemy_curse": False,
                                    "blasphemy_curse": None,
                                },
                            ),
                            (
                                "helm_crit_blink",
                                {
                                    "gear_suffix_profile": "helm_crit",
                                    "use_blink": True,
                                    "blink_quality": 20,
                                    "blink_support_mode": "cdr2",
                                    "use_blasphemy_curse": False,
                                    "blasphemy_curse": None,
                                    "use_wind_dancer": False,
                                },
                            ),
                        ):
                            _p_b5: dict[str, Any] = {
                                "clear_skill_mode": "blade_of_night",
                                "use_shadow_extraction": False,
                                "use_ethereal_knives": False,
                                "bon_supports": list(_bon5),
                                "bon_supports_override": list(_bon5),
                                **_apatch,
                                "shroud_gem_lv_cap": 1,
                                **_lpatch,
                            }
                            if _jval is not None:
                                _p_b5["jewel_loadout"] = copy.deepcopy(_jval)
                            _inv_hybs.append(
                                (f"{tag_prefix}_{_albl}_{_jlbl}_{_blbl}_{_llbl}", _apply_patch(_inv_bc["rec"], _p_b5))
                            )
            _inv_hybs.append(
                (
                    f"{tag_prefix}_cc_bsa_basc",
                    _apply_patch(
                        _inv_cc["rec"],
                        {
                            "sa_supports_override": list(
                                _inv_bc["rec"].get("sa_supports_override") or _inv_bc["rec"].get("supports_list") or ()
                            ),
                            "supports_list": list(
                                _inv_bc["rec"].get("sa_supports_override") or _inv_bc["rec"].get("supports_list") or ()
                            ),
                            "ascendancy_key": _inv_bc["rec"].get("ascendancy_key"),
                            "asc_nodes": list(_inv_bc["rec"].get("asc_nodes") or ()),
                            "asc_overrides": dict(_inv_bc["rec"].get("asc_overrides") or {}),
                            "shroud_gem_lv_cap": 1,
                        },
                    ),
                )
            )
            if _inv_hybs:
                _eval_into_pool(_inv_hybs)

        has_inv_winner = any(r["ascendancy"] == "invoker" for r in p3_winners)
        if not has_p3_winner or not has_inv_winner or ref_shifted or tight_headroom:
            # First try direct fun-preserving upgrades on any 4/7 floor-passers (e.g. boots_rare -> rare_legacy_trampletoe,
            # Headhunter, Belmund's Bane, or Blink) before Pass 3b ascent so high-DPS 4/7 builds can immediately unlock 5/7!
            if not has_p3_winner:
                floor_sub5 = [
                    r
                    for r in all_legal
                    if fc.metrics_pass_damage_floor(r["metrics"], ref_p3b)
                    and fc.compute_fun_comfort_score(r["metrics"], ref_p3b)["passes_fun_gate"] < 0.5
                ]
                sub5_upgrades: list[tuple[str, dict[str, Any]]] = []
                for s_i, r_s in enumerate(
                    sorted(
                        floor_sub5,
                        key=lambda r: (
                            -fc.compute_fun_comfort_score(r["metrics"], ref_p3b)["criteria_met_count"],
                            -min(r["metrics"].boss_dps / ref_p3b.boss_dps, r["metrics"].clear_dps / ref_p3b.clear_dps),
                            r["sig"],
                        ),
                    )[:6]
                ):
                    rc_s = r_s["rec"]
                    if t == "chase":
                        sub5_upgrades.append(
                            (f"sub5_{s_i}:legacy_tt", _apply_patch(rc_s, {"boots_mode": "rare_legacy_trampletoe"}))
                        )
                        sub5_upgrades.append((f"sub5_{s_i}:hh", _apply_patch(rc_s, {"belt_mode": "headhunter"})))
                        sub5_upgrades.append((f"sub5_{s_i}:belm", _apply_patch(rc_s, {"use_belmunds_bane": True})))
                    sub5_upgrades.append((f"sub5_{s_i}:nw", _apply_patch(rc_s, {"boots_mode": "nightwalker"})))
                    sub5_upgrades.append((f"sub5_{s_i}:tt", _apply_patch(rc_s, {"boots_mode": "trampletoe"})))
                    sub5_upgrades.append(
                        (
                            f"sub5_{s_i}:blink_cdr2",
                            _apply_patch(
                                rc_s,
                                {
                                    "use_blink": True,
                                    "blink_quality": 20,
                                    "blink_support_mode": "cdr2",
                                    "use_blasphemy_curse": False,
                                    "blasphemy_curse": None,
                                    "use_wind_dancer": False,
                                },
                            ),
                        )
                    )
                if sub5_upgrades:
                    _eval_into_pool(sub5_upgrades)
                    ref_p3b = _live_ref()
                    p3_winners = [
                        r
                        for r in all_legal
                        if fc.metrics_pass_damage_floor(r["metrics"], ref_p3b)
                        and fc.compute_fun_comfort_score(r["metrics"], ref_p3b)["passes_fun_gate"] >= 0.5
                    ]
                    has_p3_winner = bool(p3_winners)
                    has_inv_winner = any(r["ascendancy"] == "invoker" for r in p3_winners)
            if not has_inv_winner and (allowed_asc_set is None or "invoker" in allowed_asc_set):
                _seed_invoker_hybrids("inv_hyb")
                ref_p3b = _live_ref()
                p3_winners = [
                    r
                    for r in all_legal
                    if fc.metrics_pass_damage_floor(r["metrics"], ref_p3b)
                    and fc.compute_fun_comfort_score(r["metrics"], ref_p3b)["passes_fun_gate"] >= 0.5
                ]
                has_p3_winner = bool(p3_winners)
                has_inv_winner = any(r["ascendancy"] == "invoker" for r in p3_winners)

            # Equal-footing cross-champion hybrid seeder across ALL eligible Monk ascendancies when no winner exists:
            # crosses each ascendancy's top Boss/Expedition champion with its top Clear champion's clear skill,
            # non-conflicting supports, utility/shroud settings, mobility/Herald comfort, and attribute suffixes.
            def _seed_cross_champion_hybrids(xtag: str) -> None:
                _elig_ascs_x = tuple(allowed_asc_set) if allowed_asc_set is not None else MONK_ASCENDANCIES
                _cross_hybs: list[tuple[str, dict[str, Any]]] = []
                for _asc_x in _elig_ascs_x:
                    _ax_rows = [r for r in all_legal if r["ascendancy"] == _asc_x]
                    if not _ax_rows:
                        continue
                    _ax_bc = max(_ax_rows, key=lambda r: (float(r["metrics"].boss_dps), float(r["score"])))
                    _ax_cc = max(_ax_rows, key=lambda r: (float(r["metrics"].clear_dps), float(r["score"])))
                    _ax_ec = max(
                        _ax_rows,
                        key=lambda r: (
                            float(r["metrics"].expedition_clear_dps or r["metrics"].clear_dps),
                            float(r["score"]),
                        ),
                    )
                    _cc_rec = _ax_cc["rec"]
                    _bc_rec = _ax_bc["rec"]
                    _cc_cm = str(_cc_rec.get("clear_skill_mode") or "blade_of_night")
                    _cc_bon = list(_cc_rec.get("bon_supports") or _cc_rec.get("bon_supports_override") or ())
                    _cc_wb = list(_cc_rec.get("wb_supports") or _cc_rec.get("wb_supports_override") or ())
                    _cc_her = str(_cc_rec.get("herald_mode") or "none")
                    _cc_clear_patch: dict[str, Any] = {
                        "clear_skill_mode": _cc_cm,
                        "herald_mode": _cc_her,
                    }
                    for _ck in (
                        "use_herald_of_chayula",
                        "use_hoc_wrath",
                        "use_blade_vortex",
                        "use_wb_glory_battery",
                        "hoc_supports",
                        "bv_supports",
                    ):
                        if _ck in _cc_rec:
                            _cc_clear_patch[_ck] = copy.deepcopy(_cc_rec[_ck])
                    if _cc_wb:
                        _cc_clear_patch["wb_supports"] = list(_cc_wb)
                        _cc_clear_patch["wb_supports_override"] = list(_cc_wb)
                    # Direction A: Start from Boss / Expedition champions and graft Clear champion's clear engine.
                    for _bi, _src_row in enumerate([_ax_bc] + ([_ax_ec] if _ax_ec["sig"] != _ax_bc["sig"] else [])):
                        _srec = _src_row["rec"]
                        _sa_cur_set = set(_current_sa_supports(_srec, t))
                        _clean_bon = [s for s in _cc_bon if s not in _sa_cur_set]
                        for _fb_s in (
                            "Magnified Area II",
                            "Elemental Armament II",
                            "Chaos Attunement",
                            "Execute II",
                            "Momentum",
                            "Elemental Focus",
                            "Close Combat II",
                            "Efficiency II",
                        ):
                            if len(_clean_bon) >= 5:
                                break
                            if _fb_s not in _clean_bon and _fb_s not in _sa_cur_set:
                                _clean_bon.append(_fb_s)
                        _gp_base_x = str(_srec.get("gear_suffix_profile") or "balanced").split("+", 1)[0]
                        _gp_cands_x = [
                            str(_srec.get("gear_suffix_profile") or "balanced"),
                            f"{_gp_base_x}+dex_gloves",
                            f"{_gp_base_x}+int_gloves",
                        ]
                        _min_patch = dict(_cc_clear_patch)
                        if _cc_cm == "blade_of_night" and _clean_bon:
                            _min_patch["bon_supports"] = list(_clean_bon[:5])
                            _min_patch["bon_supports_override"] = list(_clean_bon[:5])
                        _min_rec = _apply_patch(_srec, _min_patch)
                        _cross_hybs.append((f"{xtag}_min_{_asc_x[:3]}_{_bi}", _min_rec))
                        # Budget-safe jewel-trimmed variant when grafting BV/WB onto a budget-tight Late Boss champ
                        # (e.g. 24.63 Div + 2.09 Div BV -> trim 3-mod jewels to cheaper 2-mod jewels to stay <= 25 Div!).
                        _min_rec_bud = _min_rec
                        if t == "late" and _min_rec.get("jewel_loadout"):
                            _trim_jw = []
                            for _jw_d in _min_rec.get("jewel_loadout") or ():
                                if isinstance(_jw_d, Mapping) and len(_jw_d.get("mods") or ()) >= 3:
                                    _j2 = dict(_jw_d)
                                    # Keep ES/Life + best crit/dmg mod (2-mod rare jewel drops ~1.0+ Div each!)
                                    _mods_j = list(_jw_d.get("mods") or ())
                                    _es_m = [
                                        m
                                        for m in _mods_j
                                        if "es" in str(m.get("stat_key") or "")
                                        or "life" in str(m.get("stat_key") or "")
                                    ]
                                    _ot_m = [m for m in _mods_j if m not in _es_m]
                                    _j2["mods"] = (_es_m[:1] + _ot_m[:1])[:2]
                                    _trim_jw.append(_j2)
                                else:
                                    _trim_jw.append(_jw_d)
                            _min_rec_bud = _apply_patch(_min_rec, {"jewel_loadout": _trim_jw})
                            _cross_hybs.append((f"{xtag}_minbud_{_asc_x[:3]}_{_bi}", _min_rec_bud))
                        # Exhaustive legal 2-gem Shadow Assault swap search on BOTH the Boss+Clear hybrid AND Clear champ!
                        if _bi == 0:
                            _cross_hybs.extend(_sa_2swap_cands(_min_rec, t, f"{xtag}_sa2_{_asc_x[:3]}"))
                            if _min_rec_bud is not _min_rec:
                                _cross_hybs.extend(_sa_2swap_cands(_min_rec_bud, t, f"{xtag}_sa2bud_{_asc_x[:3]}"))
                            _cross_hybs.extend(_sa_2swap_cands(_cc_rec, t, f"{xtag}_cc_sa2_{_asc_x[:3]}"))
                            for _base_b_tag, _base_b_rec in (
                                ("mb", _min_rec_bud),
                                ("cc", _cc_rec),
                            ):
                                _blk_r = _apply_patch(
                                    _base_b_rec,
                                    {
                                        "use_blink": True,
                                        "blink_quality": 20,
                                        "blink_support_mode": "cdr2",
                                        "use_blasphemy_curse": False,
                                        "blasphemy_curse": None,
                                        "use_wind_dancer": False,
                                    },
                                )
                                _cross_hybs.extend(
                                    _sa_2swap_cands(_blk_r, t, f"{xtag}_sa2_{_base_b_tag}b_{_asc_x[:3]}")
                                )
                        for _cm_x in {_cc_cm, "whirling_blades", "blade_of_night"}:
                            for _her_x in {str(_srec.get("herald_mode") or "none"), _cc_her}:
                                for _blk_x in (False, True):
                                    for _bm_x in (str(_srec.get("boots_mode") or "rare"), "nightwalker", "trampletoe"):
                                        for _vol_x in (bool(_srec.get("use_volatile_shades", False)), True):
                                            _patch_x: dict[str, Any] = {
                                                **_cc_clear_patch,
                                                "clear_skill_mode": _cm_x,
                                                "herald_mode": _her_x,
                                                "use_blink": _blk_x,
                                                "boots_mode": _bm_x,
                                                "use_volatile_shades": _vol_x,
                                            }
                                            if _blk_x:
                                                _patch_x["blink_quality"] = 20
                                                _patch_x["blink_support_mode"] = "cdr2"
                                                _patch_x["use_blasphemy_curse"] = False
                                                _patch_x["blasphemy_curse"] = None
                                                _patch_x["use_wind_dancer"] = False
                                            if _cm_x == "blade_of_night" and _clean_bon:
                                                _patch_x["bon_supports"] = list(_clean_bon[:5])
                                                _patch_x["bon_supports_override"] = list(_clean_bon[:5])
                                            _cross_hybs.append(
                                                (
                                                    f"{xtag}_{_asc_x[:3]}_{_bi}_{_cm_x[:3]}_{_her_x[:3]}_b{int(_blk_x)}_{_bm_x[:3]}_v{int(_vol_x)}",
                                                    _apply_patch(_srec, _patch_x),
                                                )
                                            )
                                            for _gp_x in _gp_cands_x[1:]:
                                                if not _vol_x:
                                                    _cross_hybs.append(
                                                        (
                                                            f"{xtag}_{_asc_x[:3]}_{_bi}_{_cm_x[:3]}_b{int(_blk_x)}_{_bm_x[:3]}_{_gp_x}",
                                                            _apply_patch(
                                                                _srec, {**_patch_x, "gear_suffix_profile": _gp_x}
                                                            ),
                                                        )
                                                    )
                    # Direction B: Start from Clear champion and graft Boss champion's boss engine / supports / tree / utility!
                    _bc_boss_patch: dict[str, Any] = {}
                    for _bk in (
                        "boss_skill_mode",
                        "sa_supports_override",
                        "supports_list",
                        "supports",
                        "use_blade_vortex",
                        "use_wb_glory_battery",
                        "use_herald_of_chayula",
                        "use_hoc_wrath",
                        "hoc_supports",
                        "bv_supports",
                        "amulet_anoint",
                        "ring_original_sin",
                        "use_despair",
                        "ascendancy_key",
                        "asc_nodes",
                        "asc_overrides",
                        "lucid_flame",
                        "variant",
                        "utility_supports",
                        "shroud_gem_lv_cap",
                    ):
                        if _bk in _bc_rec:
                            _bc_boss_patch[_bk] = copy.deepcopy(_bc_rec[_bk])
                    _bc_tree_patch = {
                        k: copy.deepcopy(_bc_rec[k])
                        for k in (
                            "nodes",
                            "jewel_base_nodes",
                            "disconnected_nodes",
                            "jewel_loadout",
                            "gear_suffix_profile",
                        )
                        if k in _bc_rec
                    }
                    _cross_hybs.append((f"{xtag}_c2b_eng_{_asc_x[:3]}", _apply_patch(_cc_rec, _bc_boss_patch)))
                    _cross_hybs.append(
                        (f"{xtag}_c2b_full_{_asc_x[:3]}", _apply_patch(_cc_rec, {**_bc_boss_patch, **_bc_tree_patch}))
                    )
                    for _blk_b in (False, True):
                        for _bm_b in (str(_cc_rec.get("boots_mode") or "rare"), "nightwalker", "trampletoe"):
                            _pb_b: dict[str, Any] = {
                                **_bc_boss_patch,
                                **_bc_tree_patch,
                                "use_blink": _blk_b,
                                "boots_mode": _bm_b,
                                "use_volatile_shades": True,
                            }
                            if _blk_b:
                                _pb_b["blink_quality"] = 20
                                _pb_b["blink_support_mode"] = "cdr2"
                                _pb_b["use_blasphemy_curse"] = False
                                _pb_b["blasphemy_curse"] = None
                                _pb_b["use_wind_dancer"] = False
                            _cross_hybs.append(
                                (f"{xtag}_c2b_{_asc_x[:3]}_b{int(_blk_b)}_{_bm_b[:3]}", _apply_patch(_cc_rec, _pb_b))
                            )
                if _cross_hybs:
                    _eval_into_pool(_cross_hybs)

            _elig_ascs_p3b = tuple(allowed_asc_set) if allowed_asc_set is not None else MONK_ASCENDANCIES
            if not any(r["ascendancy"] in _elig_ascs_p3b for r in p3_winners):
                _seed_cross_champion_hybrids("xhyb")
                ref_p3b = _live_ref()
                p3_winners = [
                    r
                    for r in all_legal
                    if fc.metrics_pass_damage_floor(r["metrics"], ref_p3b)
                    and fc.compute_fun_comfort_score(r["metrics"], ref_p3b)["passes_fun_gate"] >= 0.5
                ]
                has_p3_winner = bool(p3_winners)
                has_inv_winner = any(r["ascendancy"] == "invoker" for r in p3_winners)

            fun_p3b = [
                r
                for r in all_legal
                if (allowed_asc_set is None or r["ascendancy"] in allowed_asc_set)
                and fc.compute_fun_comfort_score(r["metrics"], ref_p3b)["passes_fun_gate"] >= 0.5
            ]
            if not fun_p3b:
                fun_p3b = [
                    r
                    for r in all_legal
                    if fc.compute_fun_comfort_score(r["metrics"], ref_p3b)["passes_fun_gate"] >= 0.5
                ]
            rec_starts: list[tuple[dict[str, Any], str]] = []
            seen_rec_sigs: set[str] = set()
            need_deep_fd2 = (not has_p3_winner) or (
                (allowed_asc_set is None or "invoker" in allowed_asc_set) and not has_inv_winner
            )
            max_rec_starts = 5 if need_deep_fd2 else 2

            def _add_rec_start(row: dict[str, Any] | None) -> None:
                if row is not None and row["sig"] not in seen_rec_sigs and len(rec_starts) < max_rec_starts:
                    seen_rec_sigs.add(row["sig"])
                    rec_starts.append((row, "fun"))

            if fun_p3b:
                _fun_inv = (
                    [r for r in fun_p3b if r["ascendancy"] == "invoker"]
                    if (allowed_asc_set is None or "invoker" in allowed_asc_set)
                    else []
                )
                if _fun_inv:
                    _inv_q = [r for r in _fun_inv if fc.metrics_pass_damage_floor(r["metrics"], ref_p3b)]
                    if _inv_q:
                        _add_rec_start(
                            min(
                                _inv_q,
                                key=lambda r: (
                                    -fc.compute_fun_comfort_score(r["metrics"], ref_p3b)["total"],
                                    -float(r.get("clear_min_mana_pct", 0.0)),
                                    r["sig"],
                                ),
                            )
                        )
                    elif not has_inv_winner:
                        for _ri in sorted(_fun_inv, key=lambda r: (-_objective_value(r, "fun", ref_p3b), r["sig"]))[:3]:
                            _add_rec_start(_ri)
                _add_rec_start(
                    min(
                        fun_p3b,
                        key=lambda r: (-_objective_value(r, "fun", ref_p3b), r["sig"]),
                    )
                )
                clear_floor_p3b = ref_p3b.threshold_frac * ref_p3b.clear_dps
                boss_floor_p3b = ref_p3b.threshold_frac * ref_p3b.boss_dps
                exp_floor_p3b = (
                    ref_p3b.threshold_frac * ref_p3b.expedition_clear_dps
                    if ref_p3b.expedition_clear_dps is not None
                    else 0.0
                )
                clear_ok = [r for r in fun_p3b if r["metrics"].clear_dps >= clear_floor_p3b]
                if clear_ok:
                    _add_rec_start(min(clear_ok, key=lambda r: (-float(r["metrics"].boss_dps), r["sig"])))
                boss_ok = [r for r in fun_p3b if r["metrics"].boss_dps >= boss_floor_p3b]
                if boss_ok:
                    _add_rec_start(min(boss_ok, key=lambda r: (-float(r["metrics"].clear_dps), r["sig"])))
                exp_ok = [
                    r
                    for r in fun_p3b
                    if float(r["metrics"].expedition_clear_dps or r["metrics"].clear_dps) >= exp_floor_p3b
                ]
                if exp_ok:
                    _add_rec_start(min(exp_ok, key=lambda r: (-_objective_value(r, "fun", ref_p3b), r["sig"])))
                for r in sorted(fun_p3b, key=lambda r: (-_objective_value(r, "fun", ref_p3b), r["sig"])):
                    _add_rec_start(r)
            if rec_starts:
                _joint_coordinate_ascent(
                    t,
                    rec_starts,
                    tag="fd2",
                    rounds=4 if need_deep_fd2 else 2,
                    beam=2 if need_deep_fd2 else 1,
                    eval_fn=_eval_into_pool,
                    ref_fn=_live_ref,
                    include_cycle_nodes=True,
                    include_pair_extensions=need_deep_fd2,
                )

        # Final competitor: the exact incumbent (held out of the search so it can compete fairly at the end).
        fin_cands: list[tuple[str, dict[str, Any]]] = []
        if has_inc:
            fin_cands.append(("incumbent_baseline", _apply_patch(incumbent_rec, {})))
            if incumbent_rec.get("shroud_gem_lv_cap") != 1:
                fin_cands.append(("incumbent_baseline_sh1", _apply_patch(incumbent_rec, {"shroud_gem_lv_cap": 1})))
        if fin_cands:
            _eval_into_pool(fin_cands)
        inc_row = by_sig.get(inc_sig) if inc_sig is not None else None

        # Final local-optimum verification on boss & clear champions BEFORE finalizing DamageOptimumRef and
        # selecting Late & Chase winners (if Pass 3 / 3b / incumbent introduced a new champion, ascend it to a true
        # local optimum, and if that shifts the 75% floor above our fun winner, run a targeted recovery pass).
        for _fin_it in range(2):
            shifted_fin = _ascent_verify_reference_champions(f"ref_fin{_fin_it}")
            if not shifted_fin:
                break
            ref_fin_chk = _live_ref()
            has_fin_winner = any(
                fc.metrics_pass_damage_floor(r["metrics"], ref_fin_chk)
                and fc.compute_fun_comfort_score(r["metrics"], ref_fin_chk)["passes_fun_gate"] >= 0.5
                for r in all_legal
            )
            if not has_fin_winner:
                fun_fin = [
                    r
                    for r in all_legal
                    if fc.compute_fun_comfort_score(r["metrics"], ref_fin_chk)["passes_fun_gate"] >= 0.5
                ]
                fin_starts: list[tuple[dict[str, Any], str]] = []
                seen_fin_s: set[str] = set()
                for r in sorted(fun_fin, key=lambda r: (-_objective_value(r, "fun", ref_fin_chk), r["sig"]))[:4]:
                    if r["sig"] not in seen_fin_s:
                        seen_fin_s.add(r["sig"])
                        fin_starts.append((r, "fun"))
                if fin_starts:
                    _joint_coordinate_ascent(
                        t,
                        fin_starts,
                        tag=f"fd_fin{_fin_it}",
                        rounds=4,
                        beam=2,
                        eval_fn=_eval_into_pool,
                        ref_fn=_live_ref,
                        include_pair_extensions=True,
                    )

        # Ensure coherent-ascendancy Invoker is always seeded & locally polished against the finalized
        # DamageOptimumRef (even when `shifted_fin` was False on the final ref check!).
        _ref_post_fin = _live_ref()
        _has_post_fin_inv = any(
            r["ascendancy"] == "invoker"
            and fc.metrics_pass_damage_floor(r["metrics"], _ref_post_fin)
            and fc.compute_fun_comfort_score(r["metrics"], _ref_post_fin)["passes_fun_gate"] >= 0.5
            for r in all_legal
        )
        if not _has_post_fin_inv:
            _seed_invoker_hybrids("inv_hyb_post_fin")
            _ref_post_fin = _live_ref()
            _inv_fin_q = [
                r
                for r in all_legal
                if r["ascendancy"] == "invoker"
                and fc.metrics_pass_damage_floor(r["metrics"], _ref_post_fin)
                and fc.compute_fun_comfort_score(r["metrics"], _ref_post_fin)["passes_fun_gate"] >= 0.5
            ]
            if _inv_fin_q:
                _top_inv_fin = min(
                    _inv_fin_q,
                    key=lambda r: (
                        -fc.compute_fun_comfort_score(r["metrics"], _ref_post_fin)["total"],
                        -float(r.get("clear_min_mana_pct", 0.0)),
                        r["sig"],
                    ),
                )
                _joint_coordinate_ascent(
                    t,
                    [(_top_inv_fin, "fun")],
                    tag="fd_inv_post_fin",
                    rounds=2,
                    beam=1,
                    eval_fn=_eval_into_pool,
                    ref_fn=_live_ref,
                    include_cycle_nodes=False,
                    include_pair_extensions=False,
                )

        # Pre-selection sustain-margin & Chase SA Ice Bite II polish on top fun-comfort finalists so
        # exact-score ties (e.g. `shroud_gem_lv_cap=14` raising 60-pack clear min mana at identical DPS)
        # and Chase SA `Ice Bite II` upgrades are always represented in `all_legal` before final selection.
        _ref_pre_fin = _live_ref()
        _top_fin_qual = sorted(
            (
                r
                for r in all_legal
                if fc.metrics_pass_damage_floor(r["metrics"], _ref_pre_fin)
                and fc.compute_fun_comfort_score(r["metrics"], _ref_pre_fin)["passes_fun_gate"] >= 0.5
            ),
            key=lambda r: _invoker_rank_key(r, _ref_pre_fin),
            reverse=True,
        )[:4]
        _fin_margin_cands: list[tuple[str, dict[str, Any]]] = []
        for _fi, _fr in enumerate(_top_fin_qual):
            _frec = _fr["rec"]
            _us_f = dict(_frec.get("utility_supports") or {})
            _us_f_noeff = {**_us_f, "shroud_eff": "none", "shroud_cdr": True}
            for _shc in (14, 10, 7, 4, 1, None):
                if _frec.get("shroud_gem_lv_cap") != _shc:
                    _fin_margin_cands.append(
                        (f"fin_shcap_{_fi}_{_shc}", _apply_patch(_frec, {"shroud_gem_lv_cap": _shc}))
                    )
                if _us_f.get("shroud_eff", "none") != "none":
                    _fin_margin_cands.append(
                        (
                            f"fin_shcap_noeff_{_fi}_{_shc}",
                            _apply_patch(_frec, {"shroud_gem_lv_cap": _shc, "utility_supports": _us_f_noeff}),
                        )
                    )
            if t == "chase":
                _cur_bon_f = list(_frec.get("bon_supports") or ())
                if _frec.get("clear_skill_mode") == "blade_of_night" and "Oisin's Oath" not in _cur_bon_f:
                    for _gp_oi in ("helm_crit_leech", "mana_leech_ring", "dual_leech_regen"):
                        _bon_oi = [
                            "Magnified Area II",
                            "Elemental Armament II",
                            "Elemental Focus",
                            "Blazing Critical",
                            "Oisin's Oath",
                        ]
                        _fin_margin_cands.append(
                            (
                                f"fin_oisin_bon_{_fi}_{_gp_oi}",
                                _apply_patch(
                                    _frec,
                                    {
                                        "gear_suffix_profile": _gp_oi,
                                        "bon_supports": list(_bon_oi),
                                        "bon_supports_override": list(_bon_oi),
                                        "utility_supports": _us_f_noeff,
                                        "shroud_gem_lv_cap": _frec.get("shroud_gem_lv_cap") or 1,
                                    },
                                ),
                            )
                        )
                _cur_sa_f = _current_sa_supports(_frec, t)
                if "Ice Bite II" not in _cur_sa_f:
                    for _si_f, _old_s in enumerate(_cur_sa_f):
                        if _old_s in ("Overabundance II", "Execute II", "Rapid Attacks II", "Elemental Focus"):
                            _new_sa_f = [*_cur_sa_f[:_si_f], "Ice Bite II", *_cur_sa_f[_si_f + 1 :]]
                            if _legal_sa(_new_sa_f, t):
                                for _shc in (_frec.get("shroud_gem_lv_cap"), 14, 10, 4, 1):
                                    _fin_margin_cands.append(
                                        (
                                            f"fin_ib2_{_fi}_{_si_f}_{_shc}",
                                            _apply_patch(
                                                _frec,
                                                {
                                                    "sa_supports_override": list(_new_sa_f),
                                                    "supports_list": list(_new_sa_f),
                                                    "supports": v7sim.canonical_sa_support_key(_new_sa_f, tier=t),
                                                    "shroud_gem_lv_cap": _shc,
                                                    "utility_supports": _us_f_noeff,
                                                },
                                            ),
                                        )
                                    )
        if _fin_margin_cands:
            _eval_into_pool(_fin_margin_cands)

        # Final joint support-swap + reconnecting-passive + Shroud-cap + Volatile Shades fixed-point
        # convergence loop on the post-margin finalist(s), ranked by ACTUAL `fun_score` (`objective="fun_score"`).
        # Repeats up to 12 iterations and breaks ONLY when the top reset-safe `shroud_eff="none"` finalist has
        # had its own full 1-move neighbourhood expanded AND a full iteration produces ZERO improvement on the
        # winner or DamageOptimumRef!
        def _is_shroud_noeff(r_chk: Mapping[str, Any]) -> bool:
            return str(((r_chk.get("rec") or {}).get("utility_supports") or {}).get("shroud_eff") or "none") == "none"

        _reset_fail_sigs: set[str] = set()
        _reset_pass_sigs: set[str] = set()
        _conv_expanded_sigs: set[str] = set()

        def _check_reset_safe(row_chk: Mapping[str, Any]) -> bool:
            sg = str(row_chk["sig"])
            if sg in _reset_pass_sigs:
                return True
            if sg in _reset_fail_sigs:
                return False
            r_full = opt._eval_endgame_record_on_tmap(
                row_chk["rec"], t, travel_map=None, detailed=True, skip_diagnostics=False
            )
            sens_full = ((r_full or {}).get("clearing") or {}).get("shroud_reset_sensitivity") or {}
            ok_rs = r_full is not None and all(v.get("sustain_ok", True) for v in sens_full.values())
            if ok_rs:
                _reset_pass_sigs.add(sg)
            else:
                _reset_fail_sigs.add(sg)
            return ok_rs

        _ascent_verify_reference_champions("ref_post_margin")

        # Central orthogonal gear/Spirit/skill beam search (`core.gear_search.search_orthogonal_beam`) across
        # top diverse finalists of all 3 Monk ascendancies before Pass 4 & final fixed-point convergence.
        _ref_pre_beam = _live_ref()
        _beam_seeds: list[dict[str, Any]] = []
        _beam_seen_sigs: set[str] = set()
        for _asc_bm in MONK_ASCENDANCIES:
            _asc_bm_rows = [r for r in all_legal if r["ascendancy"] == _asc_bm and r["sig"] not in _reset_fail_sigs]
            if not _asc_bm_rows:
                continue
            _bm_best = max(_asc_bm_rows, key=lambda r: _invoker_rank_key(r, _ref_pre_beam))
            if _bm_best["sig"] not in _beam_seen_sigs:
                _beam_seen_sigs.add(_bm_best["sig"])
                _beam_seeds.append(_bm_best)
        if _beam_seeds:
            run_monk_orthogonal_gear_beam(
                t,
                _beam_seeds,
                eval_into_pool_fn=_eval_into_pool,
                ref_fn=_live_ref,
                tag="core_gs_beam",
            )

        # Pass 4: Equal-Footing Global Exact Tree Solver + Full Jewel Optimization on the top fun-comfort
        # finalists of Invoker, Acolyte of Chayula, and Martial Artist BEFORE final fixed-point convergence!
        if run_global_tree_opt and n_pool_w > 1:
            _ref_pre_g4 = _live_ref()
            _g4_tasks: list[dict[str, Any]] = []
            _g4_seen: set[str] = set()
            for _asc_g4 in MONK_ASCENDANCIES:
                _asc_rows_g4 = [r for r in all_legal if r["ascendancy"] == _asc_g4 and r["sig"] not in _reset_fail_sigs]
                if not _asc_rows_g4:
                    continue
                _asc_qual_g4 = [
                    r
                    for r in _asc_rows_g4
                    if fc.metrics_pass_damage_floor(r["metrics"], _ref_pre_g4)
                    and fc.compute_fun_comfort_score(r["metrics"], _ref_pre_g4)["passes_fun_gate"] >= 0.5
                ]
                _pool_pick = _asc_qual_g4 if _asc_qual_g4 else _asc_rows_g4
                _best_g4 = max(_pool_pick, key=lambda r: _invoker_rank_key(r, _ref_pre_g4))
                if _best_g4["sig"] in _g4_seen:
                    continue
                _g4_seen.add(_best_g4["sig"])
                _req_g4 = ("59451",) if _best_g4["rec"].get("ring_original_sin") else ()
                _g4_tasks.append(
                    {
                        "tier": t,
                        "tag": f"gopt_fin_{_asc_g4[:3]}_blank",
                        "rec": _best_g4["rec"],
                        "blank_slate": True,
                        "required_nodes": _req_g4,
                        "max_iters": 3,
                        "pareto_profile": "standard",
                        "polish_rounds": 6,
                        "polish_branch": True,
                        "w_boss": _core_scoring.UNIFIED_BOSS_WEIGHT,
                        "w_clear": _core_scoring.UNIFIED_CLEAR_WEIGHT,
                        "w_exp_clear": _core_scoring.UNIFIED_EXPEDITION_CLEAR_WEIGHT,
                    }
                )
                _g4_tasks.append(
                    {
                        "tier": t,
                        "tag": f"gopt_fin_{_asc_g4[:3]}_warm",
                        "rec": _best_g4["rec"],
                        "blank_slate": False,
                        "required_nodes": _req_g4,
                        "max_iters": 2,
                        "pareto_profile": "standard",
                        "polish_rounds": 6,
                        "polish_branch": True,
                        "w_boss": _core_scoring.UNIFIED_BOSS_WEIGHT,
                        "w_clear": _core_scoring.UNIFIED_CLEAR_WEIGHT,
                        "w_exp_clear": _core_scoring.UNIFIED_EXPEDITION_CLEAR_WEIGHT,
                    }
                )
            if _g4_tasks:
                if shared_ex is not None and len(_g4_tasks) > 1:
                    _g4_nested = list(shared_ex.map(_global_tree_and_jewel_opt_worker, _g4_tasks))
                else:
                    _g4_nested = [_global_tree_and_jewel_opt_worker(tk_g) for tk_g in _g4_tasks]
                _g4_cands = [pair for chunk in _g4_nested for pair in chunk]
                if _g4_cands:
                    _eval_into_pool(_g4_cands)
                    _ascent_verify_reference_champions("ref_post_gopt4")

        _conv_converged = False
        for _conv_it in range(12):
            _ref_conv = _live_ref()
            # Promote any high-Fun near-floor candidate (e.g. a high-fun build just under 75% after exact
            # boss-ref polish) by sweeping all legal `shroud_gem_lv_cap` 1..20 + None before convergence.
            _near_floor_hi_fun = sorted(
                (
                    r
                    for r in all_legal
                    if r["sig"] not in _reset_fail_sigs
                    and not fc.metrics_pass_damage_floor(r["metrics"], _ref_conv)
                    and r["metrics"].boss_dps >= 0.72 * _ref_conv.boss_dps
                    and r["metrics"].clear_dps >= 0.72 * _ref_conv.clear_dps
                    and (
                        _ref_conv.expedition_clear_dps is None
                        or float(r["metrics"].expedition_clear_dps or 0.0) >= 0.72 * _ref_conv.expedition_clear_dps
                    )
                    and fc.compute_fun_comfort_score(r["metrics"], _ref_conv)["passes_fun_gate"] >= 0.5
                ),
                key=lambda r: (
                    -fc.compute_fun_comfort_score(r["metrics"], _ref_conv)["total"],
                    -min(
                        r["metrics"].boss_dps / _ref_conv.boss_dps,
                        r["metrics"].clear_dps / _ref_conv.clear_dps,
                        (
                            float(r["metrics"].expedition_clear_dps or 0.0) / _ref_conv.expedition_clear_dps
                            if _ref_conv.expedition_clear_dps
                            else 1.0
                        ),
                    ),
                    r["sig"],
                ),
            )[:3]
            if _near_floor_hi_fun:
                _nf_cands: list[tuple[str, dict[str, Any]]] = []
                for _nfi, _nfr in enumerate(_near_floor_hi_fun):
                    _nf_rec = _nfr["rec"]
                    _nf_us = {**dict(_nf_rec.get("utility_supports") or {}), "shroud_eff": "none", "shroud_cdr": True}
                    for _shc_nf in (*range(1, 21), None):
                        _nf_cands.append(
                            (
                                f"nf_sh_{_conv_it}_{_nfi}_{_shc_nf}",
                                _apply_patch(_nf_rec, {"shroud_gem_lv_cap": _shc_nf, "utility_supports": _nf_us}),
                            )
                        )
                _eval_into_pool(_nf_cands)
                _ref_conv = _live_ref()
            _conv_qual_all = [
                r
                for r in all_legal
                if r["sig"] not in _reset_fail_sigs
                and (allowed_asc_set is None or r["ascendancy"] in allowed_asc_set)
                and fc.metrics_pass_damage_floor(r["metrics"], _ref_conv)
                and fc.compute_fun_comfort_score(r["metrics"], _ref_conv)["passes_fun_gate"] >= 0.5
            ]
            # If post-margin / post-gopt reference verification raised Boss/Clear/Exp maxima above all existing
            # qualifying finalists, re-run the equal-footing bidirectional cross-champion hybrid seeder immediately!
            if not _conv_qual_all and _conv_it == 0:
                _seed_cross_champion_hybrids(f"xhyb_c{_conv_it}")
                _ref_conv = _live_ref()
                _conv_qual_all = [
                    r
                    for r in all_legal
                    if r["sig"] not in _reset_fail_sigs
                    and (allowed_asc_set is None or r["ascendancy"] in allowed_asc_set)
                    and fc.metrics_pass_damage_floor(r["metrics"], _ref_conv)
                    and fc.compute_fun_comfort_score(r["metrics"], _ref_conv)["passes_fun_gate"] >= 0.5
                ]
            _conv_qual_noeff = [r for r in _conv_qual_all if _is_shroud_noeff(r)]
            _conv_qual = sorted(
                _conv_qual_noeff if _conv_qual_noeff else _conv_qual_all,
                key=lambda r: _invoker_rank_key(r, _ref_conv),
                reverse=True,
            )
            # Drop any top finalists that fail `shroud_reset_sensitivity` before launching ascent so we
            # always converge the true reset-safe winner.
            while _conv_qual and not _check_reset_safe(_conv_qual[0]):
                _conv_qual.pop(0)
            _prev_state = (
                _conv_qual[0]["sig"] if _conv_qual else None,
                round(_invoker_fun_total(_conv_qual[0], _ref_conv), 4) if _conv_qual else None,
                round(_ref_conv.boss_dps, 1),
                round(_ref_conv.clear_dps, 1),
            )
            _conv_starts: list[tuple[dict[str, Any], str]] = []
            _conv_seen: set[str] = set()
            for _cr in _conv_qual[:2]:
                if _cr["sig"] not in _conv_seen:
                    _conv_seen.add(_cr["sig"])
                    _conv_starts.append((_cr, "fun_score"))
            for _asc_c in ("invoker", "acolyte_of_chayula", "martial_artist"):
                _asc_conv = [r for r in _conv_qual if r["ascendancy"] == _asc_c]
                if _asc_conv and _asc_conv[0]["sig"] not in _conv_seen:
                    _conv_seen.add(_asc_conv[0]["sig"])
                    _conv_starts.append((_asc_conv[0], "fun_score"))
            for _nfr in _near_floor_hi_fun[:1]:
                if _nfr["sig"] not in _conv_seen and (
                    not _conv_qual or _invoker_fun_total(_nfr, _ref_conv) > _invoker_fun_total(_conv_qual[0], _ref_conv)
                ):
                    _conv_seen.add(_nfr["sig"])
                    _conv_starts.append((_nfr, "fun_score"))
            if not _conv_qual and not _conv_starts and _conv_it <= 2:
                _rec_fallback = sorted(
                    (
                        r
                        for r in all_legal
                        if r["sig"] not in _reset_fail_sigs
                        and r["sig"] not in _conv_expanded_sigs
                        and (allowed_asc_set is None or r["ascendancy"] in allowed_asc_set)
                        and fc.compute_fun_comfort_score(r["metrics"], _ref_conv)["passes_fun_gate"] >= 0.5
                    ),
                    key=lambda r: (-_objective_value(r, "fun", _ref_conv), r["sig"]),
                )[:3]
                for _rf_row in _rec_fallback:
                    _conv_seen.add(_rf_row["sig"])
                    _conv_starts.append((_rf_row, "fun_score"))
            if not _conv_starts:
                _conv_converged = True
                break
            _joint_coordinate_ascent(
                t,
                _conv_starts,
                tag=f"fd_conv{_conv_it}",
                rounds=4,
                beam=2,
                eval_fn=_eval_into_pool,
                ref_fn=_live_ref,
                tree_swaps_start_round=0,
                include_cycle_nodes=True,
                include_pair_extensions=False,
            )
            for _cs_row, _ in _conv_starts:
                _conv_expanded_sigs.add(_cs_row["sig"])
            # Re-verify DamageOptimumRef if convergence uncovered a new Boss/Clear peak, then sweep exact
            # `shroud_gem_lv_cap` 1..20 + None x `use_volatile_shades` (with `shroud_eff="none"`) on top finalists.
            _ascent_verify_reference_champions(f"ref_post_conv{_conv_it}")
            _ref_post_conv = _live_ref()
            _post_qual_all = [
                r
                for r in all_legal
                if r["sig"] not in _reset_fail_sigs
                and fc.metrics_pass_damage_floor(r["metrics"], _ref_post_conv)
                and fc.compute_fun_comfort_score(r["metrics"], _ref_post_conv)["passes_fun_gate"] >= 0.5
            ]
            _post_qual_pool = [r for r in _post_qual_all if _is_shroud_noeff(r)] or _post_qual_all
            _conv_top_post = sorted(
                _post_qual_pool,
                key=lambda r: _invoker_rank_key(r, _ref_post_conv),
                reverse=True,
            )[:3]
            _inv_top_post = [
                r
                for r in sorted(
                    (x for x in _post_qual_pool if x["ascendancy"] == "invoker"),
                    key=lambda x: _invoker_rank_key(x, _ref_post_conv),
                    reverse=True,
                )[:2]
                if r not in _conv_top_post
            ]
            _post_conv_sh: list[tuple[str, dict[str, Any]]] = []
            for _pi, _pr in enumerate([*_conv_top_post, *_inv_top_post]):
                _prec = _pr["rec"]
                _pus = {**dict(_prec.get("utility_supports") or {}), "shroud_eff": "none", "shroud_cdr": True}
                for _vol_p in (True, False):
                    for _shc_p in (*range(1, 21), None):
                        _post_conv_sh.append(
                            (
                                f"post_conv_sh_{_conv_it}_{_pi}_v{int(_vol_p)}_{_shc_p}",
                                _apply_patch(
                                    _prec,
                                    {
                                        "use_volatile_shades": _vol_p,
                                        "shroud_gem_lv_cap": _shc_p,
                                        "utility_supports": _pus,
                                    },
                                ),
                            )
                        )
            if _post_conv_sh:
                _eval_into_pool(_post_conv_sh)
            _ref_after = _live_ref()
            _after_qual_all = [
                r
                for r in all_legal
                if r["sig"] not in _reset_fail_sigs
                and fc.metrics_pass_damage_floor(r["metrics"], _ref_after)
                and fc.compute_fun_comfort_score(r["metrics"], _ref_after)["passes_fun_gate"] >= 0.5
            ]
            _after_qual = sorted(
                [r for r in _after_qual_all if _is_shroud_noeff(r)] or _after_qual_all,
                key=lambda r: _invoker_rank_key(r, _ref_after),
                reverse=True,
            )
            while _after_qual and not _check_reset_safe(_after_qual[0]):
                _after_qual.pop(0)
            _after_top = _after_qual[0] if _after_qual else None
            _after_state = (
                _after_top["sig"] if _after_top is not None else None,
                round(_invoker_fun_total(_after_top, _ref_after), 4) if _after_top is not None else None,
                round(_ref_after.boss_dps, 1),
                round(_ref_after.clear_dps, 1),
            )
            if (
                _after_state == _prev_state
                and _after_top is not None
                and _after_top["sig"] in _conv_expanded_sigs
                and _after_top["sig"] in _reset_pass_sigs
            ):
                _conv_converged = True
                break
        if not _conv_converged:
            raise RuntimeError(
                f"select_tier_fun_comfort({t}): final convergence loop did not reach a fixed point within 12 iterations!"
            )

    # Final DamageOptimumRef across ALL legal Monk candidates evaluated (100% open & equal-footing across
    # Invoker, Acolyte of Chayula, and Martial Artist — ZERO ascendancy favouritism!).
    ref_global, boss_champ_g, clear_champ_g = _build_ref(all_legal)
    ref, boss_champ, clear_champ = ref_global, boss_champ_g, clear_champ_g

    # Deterministic selection via `core.fun_comfort.select_fun_comfort_winner`.
    # Enforce `shroud_eff == "none"` (matching `optimizer.py`'s shipped acceptance gate) whenever any
    # qualifying `shroud_eff == "none"` candidate exists, and sort by higher 60-pack Clear/Boss min-mana
    # margin before `sig` so exact ties on `rank_fun_comfort_key` always win cleanly!
    def _is_ship_shroud_noeff(r_chk: Mapping[str, Any]) -> bool:
        return str(((r_chk.get("rec") or {}).get("utility_supports") or {}).get("shroud_eff") or "none") == "none"

    ordered_legal_all = sorted(
        all_legal,
        key=lambda r: (
            -round(float(r.get("clear_min_mana_pct", 0.0)), 1),
            -round(float(r.get("min_mana_pct", 0.0)), 1),
            r["sig"],
        ),
    )

    def _select_from_pool(
        pool_rows: list[dict[str, Any]], ref_use: fc.DamageOptimumRef
    ) -> tuple[dict[str, Any] | None, list[dict[str, Any]], list[dict[str, Any]]]:
        noeff_q = [
            r
            for r in pool_rows
            if _is_ship_shroud_noeff(r)
            and r["sig"] not in _reset_fail_sigs
            and fc.metrics_pass_damage_floor(r["metrics"], ref_use)
            and fc.compute_fun_comfort_score(r["metrics"], ref_use)["passes_fun_gate"] >= 0.5
        ]
        if noeff_q:
            for _rc in sorted(noeff_q, key=lambda r: _invoker_rank_key(r, ref_use), reverse=True)[:12]:
                if _rc["sig"] in _reset_pass_sigs:
                    break
                _r_full = opt._eval_endgame_record_on_tmap(
                    _rc["rec"], t, travel_map=None, detailed=True, skip_diagnostics=False
                )
                _sens_full = ((_r_full or {}).get("clearing") or {}).get("shroud_reset_sensitivity") or {}
                if _r_full is None or not all(v.get("sustain_ok", True) for v in _sens_full.values()):
                    _reset_fail_sigs.add(_rc["sig"])
                else:
                    _reset_pass_sigs.add(_rc["sig"])
                    break
        ship_p = [r for r in pool_rows if _is_ship_shroud_noeff(r) and r["sig"] not in _reset_fail_sigs]
        has_q = any(
            fc.metrics_pass_damage_floor(r["metrics"], ref_use)
            and fc.compute_fun_comfort_score(r["metrics"], ref_use)["passes_fun_gate"] >= 0.5
            for r in ship_p
        )
        eff_p = ship_p if has_q else pool_rows
        qual = sorted(
            (
                r
                for r in eff_p
                if fc.metrics_pass_damage_floor(r["metrics"], ref_use)
                and fc.compute_fun_comfort_score(r["metrics"], ref_use)["passes_fun_gate"] >= 0.5
            ),
            key=lambda r: _invoker_rank_key(r, ref_use),
            reverse=True,
        )
        return (qual[0] if qual else None), eff_p, qual

    _winner_eligible = (
        [r for r in ordered_legal_all if r["ascendancy"] in allowed_asc_set]
        if allowed_asc_set is not None
        else ordered_legal_all
    )
    win_global, ordered_legal, _qual_for_select = _select_from_pool(_winner_eligible, ref_global)
    selected = (win_global, None) if win_global is not None else None

    # Per-ascendancy qualification (G-FUN-01 same-archetype 75%/75% floor) whenever cross-ascendancy pure-Boss
    # and pure-Clear peaks belong to DIFFERENT ascendancies (chimera floor that no single ascendancy can satisfy).
    # All qualifying ascendancy champions still compete head-to-head on 100% EQUAL FOOTING against `ref_global`!
    per_asc_qual_pools: dict[str, list[dict[str, Any]]] = {asc: [] for asc in MONK_ASCENDANCIES}
    per_asc_refs: dict[str, tuple[fc.DamageOptimumRef, dict[str, Any], dict[str, Any]]] = {}
    for _asc_k in MONK_ASCENDANCIES:
        _a_rows = [r for r in ordered_legal_all if r["ascendancy"] == _asc_k]
        if not _a_rows:
            continue
        _ra, _bca, _cca = _build_ref(_a_rows)
        per_asc_refs[_asc_k] = (_ra, _bca, _cca)
        _, _, _qa = _select_from_pool(_a_rows, _ra)
        per_asc_qual_pools[_asc_k] = _qa

    if selected is None and (boss_champ_g["ascendancy"] != clear_champ_g["ascendancy"] or allowed_asc_set is not None):
        _asc_champs: list[tuple[float, str, dict[str, Any], fc.DamageOptimumRef, dict[str, Any], dict[str, Any]]] = []
        for _asc_k, _qa in per_asc_qual_pools.items():
            if not _qa or (allowed_asc_set is not None and _asc_k not in allowed_asc_set):
                continue
            _ch_a = _qa[0]
            _ra, _bca, _cca = per_asc_refs[_asc_k]
            # Equal-footing head-to-head score against the unified global reference (`ref_global`)!
            _h2h_sc = float(
                fc.compute_fun_comfort_score(_ch_a["metrics"], ref_global)["total"]
            ) + _invoker_playfeel_delta(_ch_a)
            _asc_champs.append((_h2h_sc, _asc_k, _ch_a, _ra, _bca, _cca))
        if _asc_champs:
            _asc_champs.sort(key=lambda x: (-x[0], x[1]))
            _, _win_asc_k, _win_ch, _win_ra, _win_bca, _win_cca = _asc_champs[0]
            selected = (_win_ch, None)
            ref, boss_champ, clear_champ = _win_ra, _win_bca, _win_cca
            ordered_legal = [r for r in ordered_legal_all if r["ascendancy"] == _win_asc_k]
            _qual_for_select = list(per_asc_qual_pools[_win_asc_k])
    if selected is None:
        floor_passers = [r for r in ordered_legal if fc.metrics_pass_damage_floor(r["metrics"], ref)]
        if not floor_passers:
            top_diag = sorted(
                ordered_legal,
                key=lambda r: min(
                    r["metrics"].boss_dps / ref.boss_dps,
                    r["metrics"].clear_dps / ref.clear_dps,
                    (
                        (r["metrics"].expedition_clear_dps / ref.expedition_clear_dps)
                        if (r["metrics"].expedition_clear_dps is not None and ref.expedition_clear_dps)
                        else 1.0
                    ),
                ),
                reverse=True,
            )[:3]
            exp_champ = max(
                all_legal,
                key=lambda r: (
                    float(r["metrics"].expedition_clear_dps or r["metrics"].clear_dps),
                    r["score"],
                    r["sig"],
                ),
            )

            def _fmt_ch(rc: Mapping[str, Any]) -> str:
                rr = rc.get("rec") or {}
                m = rc["metrics"]
                return (
                    f"{rc['ascendancy']}[bm={rr.get('boss_skill_mode')},cm={rr.get('clear_skill_mode')},"
                    f"bv={int(bool(rr.get('use_blade_vortex')))},osin={int(bool(rr.get('ring_original_sin')))},"
                    f"her={rr.get('herald_mode')},hoc={int(bool(rr.get('use_herald_of_chayula')))},"
                    f"blk={int(bool(rr.get('use_blink')))},bt={rr.get('boots_mode')},"
                    f"sa={rr.get('sa_supports_override') or rr.get('supports_list')}]"
                    f"({m.boss_dps:.0f}/{m.clear_dps:.0f}/{float(m.expedition_clear_dps or 0):.0f})"
                )

            diag_str = "; ".join(
                f"{_fmt_ch(r)} ratios=({r['metrics'].boss_dps / ref.boss_dps:.3f}/"
                f"{r['metrics'].clear_dps / ref.clear_dps:.3f}/"
                f"{(float(r['metrics'].expedition_clear_dps or 0) / ref.expedition_clear_dps) if ref.expedition_clear_dps else 1.0:.3f})"
                for r in top_diag
            )
            raise RuntimeError(
                f"select_tier_fun_comfort({t}): damage-floor failure — no legal candidate met "
                f"0.75*boss ({ref.boss_dps:.0f} {_fmt_ch(boss_champ)}), "
                f"0.75*clear ({ref.clear_dps:.0f} {_fmt_ch(clear_champ)}), and "
                f"0.75*exp ({float(ref.expedition_clear_dps or 0):.0f} {_fmt_ch(exp_champ)}) "
                f"separately! Closest: {diag_str}"
            )
        scored_floor = [(r, fc.compute_fun_comfort_score(r["metrics"], ref)) for r in floor_passers]
        scored_floor.sort(key=lambda pair: (pair[1]["criteria_met_count"], pair[1]["total"]), reverse=True)
        diag_str = "; ".join(
            f"{r['ascendancy']} ({r.get('origin', '')}) criteria={round(bd['criteria_met_count'])}/7 "
            f"[{','.join(k for k in fc.FUN_CRITERIA_KEYS if bd[f'criterion_{k}'] >= 0.5)}] "
            f"boss={bd['boss_ratio']:.3f} clear={bd['clear_ratio']:.3f}"
            for r, bd in scored_floor[:3]
        )
        top_fun_diag = sorted(
            (r for r in ordered_legal if fc.compute_fun_comfort_score(r["metrics"], ref)["passes_fun_gate"] >= 0.5),
            key=lambda r: min(r["metrics"].boss_dps / ref.boss_dps, r["metrics"].clear_dps / ref.clear_dps),
            reverse=True,
        )[:3]
        fun_diag_str = "; ".join(
            f"{r['ascendancy']} ({r.get('origin', '')}) boss={r['metrics'].boss_dps:.0f} ({r['metrics'].boss_dps / ref.boss_dps:.3f}) "
            f"clear={r['metrics'].clear_dps:.0f} ({r['metrics'].clear_dps / ref.clear_dps:.3f})"
            for r in top_fun_diag
        )
        raise RuntimeError(
            f"select_tier_fun_comfort({t}): fun-gate failure (< {fc.MIN_FUN_CRITERIA_MET}/7 criteria A-G) — "
            f"{len(floor_passers)} legal candidates met both 0.75 DPS floors "
            f"(ref_boss={ref.boss_dps:.0f}, ref_clear={ref.clear_dps:.0f}), but none met >= "
            f"{fc.MIN_FUN_CRITERIA_MET}/7 fun criteria! Closest floor: {diag_str} | Closest fun>=5: {fun_diag_str}"
        )

    winner_row, _ = selected

    # Build runner-up summaries across ALL Monk ascendancies (Invoker, Acolyte of Chayula, Martial Artist)
    # reporting each ascendancy's best qualifying champion (and global cross-ascendancy ref transparently!).
    best_per_asc: dict[str, dict[str, Any] | None] = {}
    for asc in MONK_ASCENDANCIES:
        asc_rows = [r for r in ordered_legal_all if r["ascendancy"] == asc]
        if not asc_rows:
            best_per_asc[asc] = None
            continue
        _qa_asc = per_asc_qual_pools.get(asc) or []
        best_r = _qa_asc[0] if _qa_asc else max(asc_rows, key=lambda r: _invoker_rank_key(r, ref_global))
        best_per_asc[asc] = _summarize_candidate(best_r, ref_global)

    best_dmg_row = max(ordered_legal, key=lambda r: (r["score"], r["metrics"].boss_dps))
    all_qualifying = sorted(
        (
            r
            for r in ordered_legal
            if fc.metrics_pass_damage_floor(r["metrics"], ref)
            and fc.compute_fun_comfort_score(r["metrics"], ref)["passes_fun_gate"] >= 0.5
        ),
        key=lambda r: _invoker_rank_key(r, ref),
        reverse=True,
    )
    top_qualifying = all_qualifying[:5]

    # Head-to-head comparison evidence across Monk deep skills, ascendancies, and P0/P1 public-meta tech.
    def _best_matching(pred) -> dict[str, Any] | None:
        matched = [r for r in ordered_legal_all if pred(r)]
        if not matched:
            return None
        best_m = max(matched, key=lambda r: _invoker_rank_key(r, ref))
        return _summarize_candidate(best_m, ref)

    deep_skills_h2h = {
        "invoker_perma_eclipse": _best_matching(
            lambda r: r["ascendancy"] == "invoker" and bool(r["rec"].get("use_wb_glory_battery", False))
        ),
        "invoker_standard_eclipse": _best_matching(
            lambda r: r["ascendancy"] == "invoker" and not bool(r["rec"].get("use_wb_glory_battery", False))
        ),
        "invoker_soul_springs": _best_matching(
            lambda r: "63236" in {str(x) for x in (r["rec"].get("asc_nodes") or ())}
        ),
        "acolyte_of_decay": _best_matching(
            lambda r: (
                r["ascendancy"] == "acolyte_of_chayula"
                and (
                    str(r["rec"].get("boss_skill_mode") or "") == "chayula_decay_bv_wb"
                    or "34817" in {str(x) for x in (r["rec"].get("asc_nodes") or ())}
                )
            )
        ),
        "acolyte_keeper_shared": _best_matching(
            lambda r: bool({"18826", "41076"} & {str(x) for x in (r["rec"].get("asc_nodes") or ())})
        ),
        "martial_artist_adept_master_mountain": _best_matching(
            lambda r: (
                r["ascendancy"] == "martial_artist"
                and bool({"41751", "61586", "51546"} & {str(x) for x in (r["rec"].get("asc_nodes") or ())})
            )
        ),
        "martial_artist_hollow_form": _best_matching(
            lambda r: "1739" in {str(x) for x in (r["rec"].get("asc_nodes") or ())}
        ),
        "whirling_blades_clear": _best_matching(
            lambda r: str(r["rec"].get("clear_skill_mode") or "").lower() == "whirling_blades"
        ),
        "blade_vortex": _best_matching(lambda r: bool(r["rec"].get("use_blade_vortex", False))),
        "fidelio": _best_matching(
            lambda r: str(r["rec"].get("helm_mode_override") or r["rec"].get("helm_mode") or "").lower() == "fidelio"
        ),
        "coming_calamity": _best_matching(
            lambda r: (
                str(r["rec"].get("body_mode_override") or r["rec"].get("body_mode") or "").lower() == "coming_calamity"
            )
        ),
        "eventide_petals": _best_matching(
            lambda r: str(r["rec"].get("amulet_mode") or "").lower() == "eventide_petals"
        ),
        "gloomform": _best_matching(
            lambda r: str(r["rec"].get("body_mode_override") or r["rec"].get("body_mode") or "").lower() == "gloomform"
        ),
        "legacy_winters_bite": _best_matching(
            lambda r: str(r["rec"].get("rune_profile") or "").lower() == "legacy_winters_bite"
        ),
        "ethereal_knives": _best_matching(lambda r: bool(r["rec"].get("use_ethereal_knives", False))),
        "shadow_extraction": _best_matching(lambda r: bool(r["rec"].get("use_shadow_extraction", False))),
    }

    exp_clr_champ = max(
        ordered_legal_all,
        key=lambda r: (
            float(
                r["metrics"].expedition_clear_dps
                if r["metrics"].expedition_clear_dps is not None
                else r["metrics"].clear_dps
            ),
            r["score"],
            r["sig"],
        ),
    )
    evidence = {
        "damage_optimum_ref": {
            "stage": ref.stage,
            "boss_dps": round(ref.boss_dps),
            "clear_dps": round(ref.clear_dps),
            "expedition_clear_dps": round(ref.expedition_clear_dps or ref.clear_dps),
            "boss_metric": ref.boss_metric,
            "clear_metric": ref.clear_metric,
            "expedition_clear_metric": ref.expedition_clear_metric,
            "threshold_frac": float(ref.threshold_frac),
            "boss_champion": _summarize_candidate(boss_champ, ref),
            "clear_champion": _summarize_candidate(clear_champ, ref),
            "expedition_clear_champion": _summarize_candidate(exp_clr_champ, ref),
            "champion_recs": [copy.deepcopy(boss_champ["rec"]), copy.deepcopy(clear_champ["rec"])],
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
        "deep_skills_head_to_head": deep_skills_h2h,
        "_ranked_recs": [
            copy.deepcopy(r["rec"])
            for r in (
                all_qualifying[:20]
                + [
                    r
                    for r in sorted(
                        (x for x in all_qualifying if float(x.get("clear_min_mana_pct", 0.0)) >= 50.0),
                        key=lambda x: _invoker_rank_key(x, ref),
                        reverse=True,
                    )[:10]
                    if r not in all_qualifying[:20]
                ]
            )
        ],
        "_damage_optimum_ref_by_asc": {
            asc: {
                "stage": per_asc_refs[asc][0].stage,
                "boss_dps": round(per_asc_refs[asc][0].boss_dps),
                "clear_dps": round(per_asc_refs[asc][0].clear_dps),
                "expedition_clear_dps": round(
                    per_asc_refs[asc][0].expedition_clear_dps or per_asc_refs[asc][0].clear_dps
                ),
                "boss_metric": per_asc_refs[asc][0].boss_metric,
                "clear_metric": per_asc_refs[asc][0].clear_metric,
                "expedition_clear_metric": per_asc_refs[asc][0].expedition_clear_metric,
                "threshold_frac": float(per_asc_refs[asc][0].threshold_frac),
                "boss_champion": _summarize_candidate(per_asc_refs[asc][1], per_asc_refs[asc][0]),
                "clear_champion": _summarize_candidate(per_asc_refs[asc][2], per_asc_refs[asc][0]),
                "champion_recs": [
                    copy.deepcopy(per_asc_refs[asc][1]["rec"]),
                    copy.deepcopy(per_asc_refs[asc][2]["rec"]),
                ],
                "incumbent_baseline": (
                    _summarize_candidate(inc_row, per_asc_refs[asc][0]) if inc_row is not None else None
                ),
                "total_legal_candidates_evaluated": sum(1 for r in ordered_legal_all if r["ascendancy"] == asc),
                "qualifying_candidates_count": len(per_asc_qual_pools.get(asc) or ()),
                "ascendancy_coverage": class_stats,
            }
            for asc in MONK_ASCENDANCIES
            if asc in per_asc_refs
        },
        "_ranked_recs_by_asc": {
            asc: [
                copy.deepcopy(r["rec"])
                for r in (
                    (per_asc_qual_pools.get(asc) or [x for x in all_qualifying if x["ascendancy"] == asc])[:15]
                    + [
                        x
                        for x in sorted(
                            (
                                y
                                for y in (
                                    per_asc_qual_pools.get(asc) or [z for z in all_qualifying if z["ascendancy"] == asc]
                                )
                                if float(y.get("clear_min_mana_pct", 0.0)) >= 50.0
                            ),
                            key=lambda y: _invoker_rank_key(y, (per_asc_refs[asc][0] if asc in per_asc_refs else ref)),
                            reverse=True,
                        )[:10]
                        if x
                        not in (per_asc_qual_pools.get(asc) or [z for z in all_qualifying if z["ascendancy"] == asc])[
                            :15
                        ]
                    ]
                )
            ]
            for asc in MONK_ASCENDANCIES
        },
    }

    winner_out = prune_optional_monk_skills_by_value(winner_row["rec"], t, fun_ref=ref)
    return winner_out, evidence


def _fun_comfort_child(conn: Any, kwargs: dict[str, Any]) -> None:
    import traceback

    try:
        conn.send(("ok", select_tier_fun_comfort(**kwargs)))
    except BaseException:  # noqa: BLE001 - re-raised in the parent with the child traceback
        conn.send(("err", traceback.format_exc()))
    finally:
        conn.close()


def select_late_and_chase_fun_comfort(
    late_kwargs: dict[str, Any], chase_kwargs: dict[str, Any]
) -> tuple[tuple[dict[str, Any], dict[str, Any]], tuple[dict[str, Any], dict[str, Any]]]:
    """Run the independent Late and Chase ``select_tier_fun_comfort`` selections sequentially in the parent
    process so each gets the full outer worker pool without nested ProcessPool oversubscription."""
    return select_tier_fun_comfort(**late_kwargs), select_tier_fun_comfort(**chase_kwargs)
