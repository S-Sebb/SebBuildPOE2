"""Deterministic two-phase Late/Chase fun & comfort selection contract.

Shared identically by BOTH Monk Dagger and Master at Arms Sword:

Phase 1 (3-axis damage floor): a candidate must achieve at least ``threshold_frac`` (default ``0.75``)
of the same-stage legal damage-first optimum **separately** across all three axes:
- **Clearing** (``clear_dps``): ordinary T15/T16 map packs.
- **Expedition Clearing** (``expedition_clear_dps``): Expedition waves (no Pinnacle bosses —
  dense waves of much tougher Magic/Rare Runic monsters with ``4.0x`` HP, ``1.75x`` Armour,
  ``75%`` Elemental Res, and ``50%`` Chaos Res).
- **Bossing** (``boss_dps``): single-target Lv82 Pinnacle Boss (32M HP, ``50%`` Ele Res, ``0%`` Chaos Res).

Phase 2 (strict 7-criterion fun & comfort gate): among qualifying (``hard_ok`` and passing all
damage floors) candidates, enforce the hard ``>= MIN_FUN_CRITERIA_MET`` (``5 / 7`` across A-G)
fun & comfort gate — strictly excluding invisible/stat-only buffs from flashy/other-fun credit —
and maximize a smooth, bounded/diminishing-return composite score covering mobility/blink,
clear feel, flashy observable visuals & automatic triggers, tactile other-fun mechanics,
button comfort, defensive headroom, sustain margin, criteria count, and a mild log-DPS tiebreak.
"""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TypeVar

from sebbuild_poe2.core.scoring import (
    EXPEDITION_CLEAR_ARMOUR_MULT,
    EXPEDITION_CLEAR_CHAOS_RES,
    EXPEDITION_CLEAR_ELE_RES,
    EXPEDITION_CLEAR_HP_MULT,
    compute_unified_endgame_objective,
)

T = TypeVar("T")

MIN_DAMAGE_FLOOR_FRAC: float = 0.75
MIN_FUN_CRITERIA_MET: int = 5
FUN_CRITERIA_KEYS: tuple[str, ...] = ("A", "B", "C", "D", "E", "F", "G")

# Re-exported from `core.scoring` (canonical shared PoE2 Expedition Clearing monster toughness profile).
__all_expedition_targets = (
    EXPEDITION_CLEAR_HP_MULT,
    EXPEDITION_CLEAR_ARMOUR_MULT,
    EXPEDITION_CLEAR_ELE_RES,
    EXPEDITION_CLEAR_CHAOS_RES,
)

# Invisible / stat-only buffs that MUST NEVER receive Criterion B (visuals),
# Criterion C (auto triggers), Criterion E (other fun), or flashy score credit.
EXCLUDED_STAT_ONLY_BUFFS: frozenset[str] = frozenset(
    {
        "unbound_avatar",
        "mageblood",
        "archon_of_chayula",
        "hollow_focus",
        "into_the_breach",
        "berserk",
        "war_banner",
        "dread_banner",
        "defiance_banner",
        "bannerlord",
        "charge_regulation",
        "attrition",
        "elemental_conflux",
        "wind_dancer",
        "ghost_dance",
        "giants_blood",
        "cloak_of_darkness",
        "bereks_grip",
        "hinekoras_sight",
        "blood_price",
        "cloak_of_flame",
        "eternal_rage",
        "cradle_of_blood",
        "original_sin",
        "the_pandemonius",
        "sine_aequo",
        "pale_sovereigns_demand",
        "abyssus",
        "ryslathas_coil",
        "cowards_legacy",
        "sable_edge",
        "meginords_girdle",
        "daressos_defiance",
        "onslaught",
        "tailwind",
        "rage",
        "blood_stance",
        "sand_scour",
    }
)

# Manual-only skills that MUST NOT count as automatic triggers for Criterion C.
MANUAL_ONLY_SKILLS: frozenset[str] = frozenset(
    {
        "echoing_strikes",
        "infernal_step",
        "eviscerate",
        "rending_dash",
        "blink",
        "sandblast",
        "worldcutter",
        "shadow_assault",
        "blade_of_night",
        "batwing_brume",
        "dreamers_path",
        "hollow_form",
        "liberators_chariot",
        "reapers_invocation_burst",
        "melting_maelstrom",
        "tear_through_reality",
        "perfect_draw",
        "blade_vortex",
        "whirling_blades",
        "rain_of_steel",
    }
)

# Canonical Herald tokens used to prevent double-counting a specific Herald alongside `verified_herald`.
HERALD_TOKENS: frozenset[str] = frozenset(
    {
        "verified_herald",
        "herald_ice",
        "herald_ash",
        "herald_thunder",
        "herald_blood",
        "herald_of_chayula",
        "herald_of_the_royal_queen",
    }
)
_SPECIFIC_HERALD_TOKENS: frozenset[str] = HERALD_TOKENS - {"verified_herald"}

# Curated Priority-1-verified allowlist of observable flashy visual skill effects for Criterion B.
ALLOWED_VISUAL_SOURCES: frozenset[str] = frozenset(
    {
        "verified_herald",
        "herald_ice",
        "herald_ash",
        "herald_thunder",
        "herald_blood",
        "herald_of_chayula",
        "herald_of_the_royal_queen",
        "elemental_expression",
        "grasp_of_darkness",
        "void_illusion",
        "hollow_resonance",
        "hollow_form",
        "volatile_shades",
        "shade_swarm_5plus",
        "shade_swarm_6plus",
        "nightwalker_8shades",
        "frozen_spite",
        "eonyr_thunder",
        "sevira_blood_nova",
        "coc_comet",
        "coea_comet",
        "reapers_invocation_burst",
        "choir_lightning_bolt",
        "trampletoe",
        "legacy_of_trampletoe",
        "everlasting_gaze_moonbeams",
        "midnight_zenith",
        "batwing_brume",
        "dreamers_path",
        "coming_calamity_triherald",
        "blood_waves",
        "repeated_worldcutter",
        "echoing_strikes",
        "shock_and_awe",
        "slicing_winds",
        "honourbound_blade",
        "infernal_step",
        "eviscerate",
        "liberators_chariot",
        "sandblast",
        "sand_disks",
        "blade_conduit",
        "flamewalker",
        "venopuncture_shatter",
        "ancestral_cry_volcanic",
        "fan_the_flames",
        "haemocrystals",
        "impaling_blade",
        "warband_heat_mirage",
        "warband_brinerot_arc",
        "warband_tempest",
        "vaal_blood_field",
        "karui_standard_slam",
        "maraketh_standard_whirlwind",
        "kalguuran_runemarks",
        "edyrn_exploding_boars",
        "valako_charge_bolts",
        "melting_maelstrom",
        "byrnabas_storm",
        "gloomform_shadow_illusion",
        "vow_of_naoma_mirages",
        "blade_vortex",
        "whirling_blades",
        "rain_of_steel",
        "seething_metal",
        "blade_plunge",
        "fangs_of_agnar",
        "tear_through_reality",
        "perfect_draw",
        "guillotine",
        "fidelio_curtain_call",
        "armour_explosion",
    }
)

# Curated Priority-1-verified allowlist of strictly automatic (non-manual) triggers for Criterion C.
ALLOWED_AUTO_TRIGGER_SOURCES: frozenset[str] = frozenset(
    {
        "verified_herald",
        "herald_ice",
        "herald_ash",
        "herald_thunder",
        "herald_blood",
        "herald_of_chayula",
        "herald_of_the_royal_queen",
        "elemental_expression",
        "grasp_of_darkness",
        "void_illusion",
        "hollow_resonance",
        "volatile_shades",
        "frozen_spite",
        "eonyr_thunder",
        "sevira_blood_nova",
        "coc_comet",
        "coea_comet",
        "choir_lightning_bolt",
        "trampletoe",
        "legacy_of_trampletoe",
        "everlasting_gaze_moonbeams",
        "midnight_zenith",
        "blood_waves",
        "shock_and_awe",
        "slicing_winds",
        "honourbound_blade",
        "sand_disks",
        "blade_conduit",
        "flamewalker",
        "venopuncture_shatter",
        "ancestral_cry_volcanic",
        "fan_the_flames",
        "haemocrystals",
        "impaling_blade",
        "warband_heat_mirage",
        "warband_brinerot_arc",
        "warband_tempest",
        "vaal_blood_field",
        "karui_standard_slam",
        "maraketh_standard_whirlwind",
        "kalguuran_runemarks",
        "edyrn_exploding_boars",
        "valako_charge_bolts",
        "armour_explosion",
        "gloomform_shadow_illusion",
        "byrnabas_storm",
        "coming_calamity_triherald",
        "fidelio_curtain_call",
        "seething_metal",
    }
)

# Curated allowlist of observable/tactile fun mechanics for Criterion E (never stat-sticks).
ALLOWED_OTHER_FUN_SOURCES: frozenset[str] = frozenset(
    {
        "headhunter",
        "temporalis_fast_cd",
        "trampletoe",
        "legacy_of_trampletoe",
        "choir_of_the_storm",
        "volatile_shades",
        "batwing_brume",
        "coc_comet",
        "coea_comet",
        "reapers_invocation_burst",
        "shade_swarm_6plus",
        "nightwalker_8shades",
        "infernal_step_flicker",
        "eviscerate_flicker",
        "dreamers_path_swap",
        "hollow_form_clones",
        "sand_blink_3charge",
        "uhtred_3charge_blink",
        "liberators_chariot",
        "honourbound_shrines",
        "warband_thrown_weapon",
        "flamewalker_trail",
        "frozen_spite_shards",
        "rending_dash_cull_frenzy",
        "summon_squire_active",
        "masters_reach_souleater",
        "venopuncture_shatter",
        "coming_calamity_triherald",
        "everlasting_gaze_moonbeams",
        "royal_queen_explosions",
        "ancestral_cry_volcanic",
        "fan_the_flames",
        "haemocrystals",
        "sevira_blood_nova",
        "eonyr_thunder_explosion",
        "edyrn_exploding_boars",
        "fidelio_curtain_call",
        "midnight_zenith",
        "vow_of_naoma_mirages",
        "behead_rare_mods",
        "valako_roar_frenzy_engine",
    }
)

# Invariant: no invisible/stat-only buff may ever enter any allowlist, and no manual-only skill may enter C.
assert EXCLUDED_STAT_ONLY_BUFFS.isdisjoint(ALLOWED_VISUAL_SOURCES)
assert EXCLUDED_STAT_ONLY_BUFFS.isdisjoint(ALLOWED_AUTO_TRIGGER_SOURCES)
assert EXCLUDED_STAT_ONLY_BUFFS.isdisjoint(ALLOWED_OTHER_FUN_SOURCES)
assert MANUAL_ONLY_SKILLS.isdisjoint(ALLOWED_AUTO_TRIGGER_SOURCES)

_VISUAL_SOURCE_WEIGHTS: tuple[float, ...] = (5.0, 4.5, 3.5, 2.5, 1.5)
_AUTO_TRIGGER_WEIGHTS: tuple[float, ...] = (6.0, 5.0, 4.0, 3.0, 2.0)
_OTHER_FUN_WEIGHTS: tuple[float, ...] = (8.0, 5.5, 3.5, 2.0)
_NORM_SEP_RE = re.compile(r"[\s\-]+")

# Canonical source-family map preventing any single item/proc from double- or triple-dipping
# additive fun points across Visual (B) + Auto-Trigger (C) + Other Fun (E).
# Criterion booleans B/C/E still evaluate honestly on their respective allowlists; only the
# additive point sum deduplicates shared source families!
_FUN_SOURCE_FAMILY_ALIASES: dict[str, str] = {
    "eviscerate_flicker": "eviscerate",
    "infernal_step_flicker": "infernal_step",
    "dreamers_path_swap": "dreamers_path",
    "hollow_form_clones": "hollow_form",
    "flamewalker_trail": "flamewalker",
    "frozen_spite_shards": "frozen_spite",
    "venopuncture_shatter": "venopuncture",
    "coming_calamity_triherald": "coming_calamity",
    "everlasting_gaze_moonbeams": "everlasting_gaze",
    "royal_queen_explosions": "herald_of_the_royal_queen",
    "eonyr_thunder_explosion": "eonyr_thunder",
    "choir_of_the_storm": "choir_lightning_bolt",
    "shade_swarm_5plus": "shade_swarm",
    "shade_swarm_6plus": "shade_swarm",
    "nightwalker_8shades": "shade_swarm",
    "valako_charge_bolts": "valako_coil",
    "valako_roar_frenzy_engine": "valako_roar_frenzy_engine",
}


def _canonical_fun_family(token: str) -> str:
    return _FUN_SOURCE_FAMILY_ALIASES.get(token, token)


def _finite_or(value: float, default: float = 0.0) -> float:
    return float(value) if math.isfinite(value) else default


def _norm_source_key(token: str) -> str:
    s = str(token).strip().lower().replace("'", "").replace("\u2019", "")
    s = _NORM_SEP_RE.sub("_", s)
    return re.sub(r"_+", "_", s).strip("_")


def _validate_min_criteria(min_criteria: int) -> int:
    if isinstance(min_criteria, bool) or not isinstance(min_criteria, int):
        raise TypeError(
            f"min_criteria must be an int in [{MIN_FUN_CRITERIA_MET}, {len(FUN_CRITERIA_KEYS)}]; got {min_criteria!r}"
        )
    if not (MIN_FUN_CRITERIA_MET <= min_criteria <= len(FUN_CRITERIA_KEYS)):
        raise ValueError(
            f"min_criteria must be in [{MIN_FUN_CRITERIA_MET}, {len(FUN_CRITERIA_KEYS)}]; got {min_criteria!r}"
        )
    return min_criteria


def sanitize_fun_sources(
    sources: Sequence[str],
    *,
    allowlist: frozenset[str] | None = None,
    exclude: frozenset[str] = frozenset(),
) -> tuple[str, ...]:
    """Normalize, deduplicate (sorted), strip stat-only buffs, and optionally enforce an allowlist."""
    if isinstance(sources, (str, bytes)):
        raise TypeError(f"sources must be a sequence of token strings, not bare {type(sources).__name__!r}")
    cleaned: set[str] = set()
    for raw in sources:
        if not isinstance(raw, str):
            raise TypeError(f"source tokens must be str; got {type(raw).__name__!r}")
        key = _norm_source_key(raw)
        if not key or key in EXCLUDED_STAT_ONLY_BUFFS or key in exclude:
            continue
        if allowlist is not None and key not in allowlist:
            continue
        cleaned.add(key)
    return tuple(sorted(cleaned))


def _dedupe_generic_herald(tokens: tuple[str, ...]) -> tuple[str, ...]:
    """Drop generic ``verified_herald`` whenever a specific Herald token is already present."""
    if "verified_herald" in tokens and (set(tokens) & _SPECIFIC_HERALD_TOKENS):
        return tuple(t for t in tokens if t != "verified_herald")
    return tokens


@dataclass(frozen=True)
class DamageOptimumRef:
    """Same-stage legal damage-first reference optimum across Bossing, Clearing, and Expedition Clearing."""

    stage: str
    boss_dps: float
    clear_dps: float
    boss_metric: str
    clear_metric: str
    threshold_frac: float = 0.75
    expedition_clear_dps: float | None = None
    expedition_clear_metric: str | None = "expedition_clear_dps"

    def __post_init__(self) -> None:
        if not math.isfinite(self.threshold_frac) or not (MIN_DAMAGE_FLOOR_FRAC <= self.threshold_frac <= 1.0):
            raise ValueError(
                f"threshold_frac must be finite and in [{MIN_DAMAGE_FLOOR_FRAC}, 1]; got {self.threshold_frac!r}"
            )
        if not math.isfinite(self.boss_dps) or self.boss_dps <= 0.0:
            raise ValueError(f"boss_dps must be finite and > 0; got {self.boss_dps!r}")
        if not math.isfinite(self.clear_dps) or self.clear_dps <= 0.0:
            raise ValueError(f"clear_dps must be finite and > 0; got {self.clear_dps!r}")
        if self.expedition_clear_dps is not None and (
            not math.isfinite(self.expedition_clear_dps) or self.expedition_clear_dps <= 0.0
        ):
            raise ValueError(f"expedition_clear_dps must be None or finite and > 0; got {self.expedition_clear_dps!r}")


@dataclass(frozen=True)
class FunComfortMetrics:
    """Verified gameplay, mobility, comfort, and headroom metrics for one candidate."""

    boss_dps: float
    clear_dps: float
    clear_active_buttons: int
    boss_active_buttons: int
    clear_coverage_score: float
    herald_active_and_verified: bool
    flashy_trigger_count: int
    flashy_trigger_sources: tuple[str, ...] = ()
    has_blink: bool = False
    blink_cd_s: float = 4.0
    has_teleport_attack: bool = False
    net_move_speed_pct: float = 0.0
    ehp_headroom_ratio: float = 1.0
    phys_mh_headroom_ratio: float = 1.0
    sustain_margin_norm: float = 0.0
    auto_utility_comfort: bool = False
    extra_shade_bonus: float = 0.0
    # Extended 7-criterion (A-G) fields (backward-compatible keyword defaults).
    clear_effective_radius_m: float = 0.0
    has_screen_clear_chain: bool = False
    verified_flashy_visual_sources: tuple[str, ...] | None = None
    verified_auto_trigger_sources: tuple[str, ...] | None = None
    verified_other_fun_sources: tuple[str, ...] = ()
    attack_movement_speed_pct: float | None = None
    attack_travel_distance_m: float = 0.0
    sustained_map_ms_pct: float | None = None
    has_fast_travel_skill: bool = False
    travel_skill_cd_s: float = 99.0
    travel_skill_distance_m: float = 0.0
    periodic_buff_buttons: int = 0
    expedition_clear_dps: float | None = None

    def __post_init__(self) -> None:
        for fname in ("clear_active_buttons", "boss_active_buttons", "periodic_buff_buttons"):
            val = getattr(self, fname)
            if isinstance(val, bool) or not isinstance(val, int):
                raise TypeError(f"{fname} must be a non-negative int; got {val!r}")
            if val < 0:
                raise ValueError(f"{fname} must be >= 0; got {val!r}")
        for fname in ("flashy_trigger_sources", "verified_other_fun_sources"):
            if isinstance(getattr(self, fname), (str, bytes)):
                raise TypeError(f"{fname} must be a sequence of token strings, not bare str/bytes")
        for fname in ("verified_flashy_visual_sources", "verified_auto_trigger_sources"):
            val = getattr(self, fname)
            if val is not None and isinstance(val, (str, bytes)):
                raise TypeError(f"{fname} must be None or a sequence of token strings, not bare str/bytes")
        if self.has_blink and (not math.isfinite(self.blink_cd_s) or self.blink_cd_s <= 0.0):
            raise ValueError(f"blink_cd_s must be finite and > 0 when has_blink=True; got {self.blink_cd_s!r}")
        if self.has_fast_travel_skill and (not math.isfinite(self.travel_skill_cd_s) or self.travel_skill_cd_s <= 0.0):
            raise ValueError(
                f"travel_skill_cd_s must be finite and > 0 when has_fast_travel_skill=True; "
                f"got {self.travel_skill_cd_s!r}"
            )


def resolve_visual_sources(metrics: FunComfortMetrics) -> tuple[str, ...]:
    """Return curated, deduplicated observable visual skill effects for Criterion B (zero stat-only buffs)."""
    if metrics.verified_flashy_visual_sources is not None:
        base = sanitize_fun_sources(metrics.verified_flashy_visual_sources, allowlist=ALLOWED_VISUAL_SOURCES)
        return _dedupe_generic_herald(base)
    base = sanitize_fun_sources(metrics.flashy_trigger_sources, allowlist=ALLOWED_VISUAL_SOURCES)
    if metrics.herald_active_and_verified and not (set(base) & HERALD_TOKENS):
        base = tuple(sorted((*base, "verified_herald")))
    return _dedupe_generic_herald(base)


def resolve_auto_trigger_sources(metrics: FunComfortMetrics) -> tuple[str, ...]:
    """Return curated, deduplicated automatic non-manual triggers for Criterion C."""
    if metrics.verified_auto_trigger_sources is not None:
        base = sanitize_fun_sources(
            metrics.verified_auto_trigger_sources,
            allowlist=ALLOWED_AUTO_TRIGGER_SOURCES,
            exclude=MANUAL_ONLY_SKILLS,
        )
        return _dedupe_generic_herald(base)
    base = sanitize_fun_sources(
        metrics.flashy_trigger_sources,
        allowlist=ALLOWED_AUTO_TRIGGER_SOURCES,
        exclude=MANUAL_ONLY_SKILLS,
    )
    if metrics.herald_active_and_verified and not (set(base) & HERALD_TOKENS):
        base = tuple(sorted((*base, "verified_herald")))
    return _dedupe_generic_herald(base)


def resolve_other_fun_sources(metrics: FunComfortMetrics) -> tuple[str, ...]:
    """Return sanitized allowlisted tactile fun mechanics for Criterion E (zero stat-sticks)."""
    sources = sanitize_fun_sources(metrics.verified_other_fun_sources, allowlist=ALLOWED_OTHER_FUN_SOURCES)
    if "uhtred_3charge_blink" in sources and not (
        metrics.has_blink and 0.0 < _finite_or(metrics.blink_cd_s, 99.0) <= 4.0
    ):
        sources = tuple(s for s in sources if s != "uhtred_3charge_blink")
    return sources


def evaluate_fun_criteria(metrics: FunComfortMetrics) -> dict[str, bool]:
    """Deterministically evaluate the 7 user fun & comfort criteria (A-G) with zero stat-buff loopholes."""
    cov = _finite_or(metrics.clear_coverage_score, 0.0)
    clear_radius_m = _finite_or(metrics.clear_effective_radius_m, 0.0)
    clear_btns = int(metrics.clear_active_buttons)
    boss_btns = int(metrics.boss_active_buttons)

    visual_sources = resolve_visual_sources(metrics)
    auto_trigger_sources = resolve_auto_trigger_sources(metrics)
    other_fun_sources = resolve_other_fun_sources(metrics)

    attack_ms = _finite_or(
        metrics.net_move_speed_pct if metrics.attack_movement_speed_pct is None else metrics.attack_movement_speed_pct,
        0.0,
    )
    attack_travel_m = _finite_or(metrics.attack_travel_distance_m, 0.0)
    map_ms = _finite_or(
        metrics.net_move_speed_pct if metrics.sustained_map_ms_pct is None else metrics.sustained_map_ms_pct,
        0.0,
    )

    ehp_ratio = _finite_or(metrics.ehp_headroom_ratio, 0.0)
    phys_ratio = _finite_or(metrics.phys_mh_headroom_ratio, 0.0)
    sustain = _finite_or(metrics.sustain_margin_norm, 0.0)

    blink_cd = _finite_or(metrics.blink_cd_s, 99.0)
    travel_cd = _finite_or(metrics.travel_skill_cd_s, 99.0)
    travel_dist = _finite_or(metrics.travel_skill_distance_m, 0.0)

    crit_a = bool(
        clear_btns <= 2
        and cov >= 0.85
        and (metrics.has_screen_clear_chain or metrics.herald_active_and_verified or clear_radius_m >= 4.0)
    )
    crit_b = len(visual_sources) >= 2
    crit_c = len(auto_trigger_sources) >= 1
    crit_d = bool(metrics.has_teleport_attack or (attack_ms >= 25.0 and attack_travel_m >= 5.0))
    crit_e = len(other_fun_sources) >= 1
    crit_f = bool(
        ehp_ratio >= 1.05
        and phys_ratio >= 1.0
        and sustain >= 0.40
        and clear_btns <= 2
        and (boss_btns <= 4 or (boss_btns <= 5 and metrics.auto_utility_comfort))
        and map_ms >= 15.0
    )
    crit_g = bool(
        (metrics.has_blink and 0.0 < blink_cd <= 3.00)
        or (metrics.has_blink and 0.0 < blink_cd <= 3.60 and map_ms >= 25.0)
        or (metrics.has_fast_travel_skill and 0.0 < travel_cd <= 4.2 and travel_dist >= 8.0 and map_ms >= 20.0)
        or (metrics.has_teleport_attack and map_ms >= 25.0)
        or (map_ms >= 45.0)
    )

    return {
        "A": crit_a,
        "B": crit_b,
        "C": crit_c,
        "D": crit_d,
        "E": crit_e,
        "F": crit_f,
        "G": crit_g,
    }


def passes_damage_floor(
    boss_dps: float,
    clear_dps: float,
    ref: DamageOptimumRef,
    *,
    expedition_clear_dps: float | None = None,
) -> bool:
    """Return True iff all active DPS axes (Bossing, Clearing, and Expedition Clearing) meet ``ref.threshold_frac``."""
    base_ok = (
        math.isfinite(boss_dps)
        and math.isfinite(clear_dps)
        and boss_dps >= ref.threshold_frac * ref.boss_dps
        and clear_dps >= ref.threshold_frac * ref.clear_dps
    )
    if not base_ok:
        return False
    if ref.expedition_clear_dps is not None:
        if expedition_clear_dps is None or not math.isfinite(expedition_clear_dps):
            return False
        if expedition_clear_dps < ref.threshold_frac * ref.expedition_clear_dps:
            return False
    return True


def metrics_pass_damage_floor(metrics: FunComfortMetrics, ref: DamageOptimumRef) -> bool:
    """Convenience wrapper checking all active axes (Bossing, Clearing, Expedition Clearing) on ``metrics``."""
    return passes_damage_floor(
        metrics.boss_dps,
        metrics.clear_dps,
        ref,
        expedition_clear_dps=metrics.expedition_clear_dps,
    )


def build_feasible_damage_ref(
    stage: str,
    axis_tuples: Sequence[tuple[float, float, float | None]],
    *,
    boss_metric: str,
    clear_metric: str,
    expedition_clear_metric: str | None = None,
    threshold_frac: float = MIN_DAMAGE_FLOOR_FRAC,
    eligible_indices: Sequence[int] | None = None,
) -> tuple[DamageOptimumRef, bool, int]:
    """Build a guaranteed-feasible 3-axis ``DamageOptimumRef`` shared by Monk and MAA.

    1. First constructs the independent per-axis specialist optimum ``(max_boss, max_clear, max_exp)``.
       Whenever at least one eligible candidate satisfies ``>= threshold_frac`` on all active axes
       simultaneously, returns ``(chimera_ref, False, -1)`` (exact per-axis box).
    2. When the 3-specialist chimera box is mathematically empty due to concave Pareto trade-offs
       across Bossing, Clearing, and Expedition Clearing (e.g., mutually exclusive ascendancy/support
       choices), anchors ``DamageOptimumRef`` to the single feasible global unified 35/30/35 optimum
       ``argmax compute_unified_endgame_objective(boss, clear, exp)`` over ``eligible_indices`` and
       returns ``(unified_ref, True, unified_idx)``. This keeps ``threshold_frac`` strictly intact
       (no loosened floors or tier hardcoding) while guaranteeing feasibility.
    """
    if not axis_tuples:
        raise ValueError(f"Cannot build DamageOptimumRef for stage={stage!r} from empty candidate pool")
    elig = tuple(eligible_indices) if eligible_indices is not None else tuple(range(len(axis_tuples)))
    if not elig:
        elig = tuple(range(len(axis_tuples)))

    has_exp = any(axis_tuples[i][2] is not None for i in elig)
    max_b = max(float(axis_tuples[i][0]) for i in elig)
    max_c = max(float(axis_tuples[i][1]) for i in elig)
    max_e = max(float(axis_tuples[i][2]) for i in elig if axis_tuples[i][2] is not None) if has_exp else None

    chimera_ref = DamageOptimumRef(
        stage=stage,
        boss_dps=max(1.0, max_b),
        clear_dps=max(1.0, max_c),
        expedition_clear_dps=(max(1.0, max_e) if max_e is not None else None),
        boss_metric=boss_metric,
        clear_metric=clear_metric,
        expedition_clear_metric=expedition_clear_metric if has_exp else None,
        threshold_frac=threshold_frac,
    )
    if any(
        passes_damage_floor(
            float(axis_tuples[i][0]),
            float(axis_tuples[i][1]),
            chimera_ref,
            expedition_clear_dps=(float(axis_tuples[i][2]) if axis_tuples[i][2] is not None else None),
        )
        for i in elig
    ):
        return chimera_ref, False, -1

    unified_elig = tuple(i for i in elig if axis_tuples[i][2] is not None) if has_exp else elig
    best_idx = max(
        unified_elig,
        key=lambda i: (
            compute_unified_endgame_objective(
                max(1.0, float(axis_tuples[i][0])),
                max(1.0, float(axis_tuples[i][1])),
                max(1.0, float(axis_tuples[i][2]) if has_exp else float(axis_tuples[i][1])),
            ),
            float(axis_tuples[i][0]),
            float(axis_tuples[i][1]),
            -i,
        ),
    )
    ub, uc, ue = axis_tuples[best_idx]
    unified_ref = DamageOptimumRef(
        stage=stage,
        boss_dps=max(1.0, float(ub)),
        clear_dps=max(1.0, float(uc)),
        expedition_clear_dps=(max(1.0, float(ue)) if (has_exp and ue is not None) else None),
        boss_metric=boss_metric,
        clear_metric=clear_metric,
        expedition_clear_metric=expedition_clear_metric if has_exp else None,
        threshold_frac=threshold_frac,
    )
    return unified_ref, True, best_idx


def damage_ratios(boss_dps: float, clear_dps: float, ref: DamageOptimumRef) -> tuple[float, float]:
    """Return ``(boss_dps / ref.boss_dps, clear_dps / ref.clear_dps)``."""
    return (boss_dps / ref.boss_dps, clear_dps / ref.clear_dps)


def compute_fun_comfort_score(
    metrics: FunComfortMetrics,
    ref: DamageOptimumRef,
    *,
    min_criteria: int = MIN_FUN_CRITERIA_MET,
) -> dict[str, float]:
    """Compute an itemized, finite fun & comfort score breakdown and 7-criterion audit against ``ref``."""
    req_criteria = _validate_min_criteria(min_criteria)
    exp_clr = metrics.expedition_clear_dps
    passes = passes_damage_floor(metrics.boss_dps, metrics.clear_dps, ref, expedition_clear_dps=exp_clr)
    boss_ratio, clear_ratio = damage_ratios(metrics.boss_dps, metrics.clear_dps, ref)
    if ref.expedition_clear_dps is not None:
        exp_clr_ratio = (
            (exp_clr / ref.expedition_clear_dps) if (exp_clr is not None and math.isfinite(exp_clr)) else 0.0
        )
    else:
        exp_clr_ratio = clear_ratio

    criteria = evaluate_fun_criteria(metrics)
    criteria_met_count = sum(1 for ok in criteria.values() if ok)
    passes_fun_gate = criteria_met_count >= req_criteria

    visual_sources = resolve_visual_sources(metrics)
    auto_trigger_sources = resolve_auto_trigger_sources(metrics)
    other_fun_sources = resolve_other_fun_sources(metrics)

    blink_cd = _finite_or(metrics.blink_cd_s, 4.0)
    blink_pts = 12.0 * min(1.0, (1.6 / max(1.0, blink_cd)) ** 0.70) if (metrics.has_blink and blink_cd > 0.0) else 0.0
    travel_cd = _finite_or(metrics.travel_skill_cd_s, 99.0)
    travel_dist = _finite_or(metrics.travel_skill_distance_m, 0.0)
    fast_travel_pts = (
        min(12.0, 6.0 * min(1.5, travel_dist / 8.0) * min(1.5, 4.2 / max(1.5, travel_cd)))
        if (metrics.has_fast_travel_skill and travel_dist >= 8.0 and 0.0 < travel_cd <= 4.2)
        else 0.0
    )
    attack_ms = _finite_or(
        metrics.net_move_speed_pct if metrics.attack_movement_speed_pct is None else metrics.attack_movement_speed_pct,
        0.0,
    )
    attack_travel_m = _finite_or(metrics.attack_travel_distance_m, 0.0)
    tp_pts = 6.0 if metrics.has_teleport_attack else (4.0 if (attack_ms >= 25.0 and attack_travel_m >= 5.0) else 0.0)
    map_ms = _finite_or(
        metrics.net_move_speed_pct if metrics.sustained_map_ms_pct is None else metrics.sustained_map_ms_pct,
        0.0,
    )
    ms_pts = 12.0 * math.log1p(map_ms / 35.0) if map_ms >= 0.0 else -20.0 * abs(map_ms) / 30.0
    travel_combo_pts = (
        max(blink_pts, fast_travel_pts) + 0.25 * min(blink_pts, fast_travel_pts)
        if (metrics.has_blink and 0.0 < blink_cd <= 1.80)
        else max(blink_pts, fast_travel_pts)
    )
    mobility_blink = travel_combo_pts + tp_pts + ms_pts

    clear_btns = int(metrics.clear_active_buttons)
    if clear_btns <= 1:
        clear_btn_pts = 14.0
    elif clear_btns == 2:
        clear_btn_pts = 10.0
    elif clear_btns == 3:
        clear_btn_pts = 4.0
    else:
        clear_btn_pts = 0.0
    cov = _finite_or(metrics.clear_coverage_score, 0.0)
    clear_radius_m = _finite_or(metrics.clear_effective_radius_m, 0.0)
    has_reach = bool(metrics.has_screen_clear_chain or metrics.herald_active_and_verified or clear_radius_m >= 4.0)
    if cov <= 0.0:
        cov_gate = 0.0
    elif cov < 0.25 and not has_reach:
        cov_gate = cov / 0.25
    else:
        cov_gate = 1.0
    clear_btn_pts *= cov_gate
    reach_pts = 4.0 if (has_reach and cov >= 0.50) else 0.0
    clear_feel = clear_btn_pts + 12.0 * min(1.5, max(0.0, cov)) + reach_pts

    herald_pts = 8.0 if metrics.herald_active_and_verified else 0.0
    # Deduplicate canonical source families across Other Fun > Auto-Trigger > Visual when summing
    # additive score points so a single item/proc (e.g. Lightning Coil's Valako's Charge) cannot
    # triple-dip B + C + E for inflated score! Criterion booleans B/C/E above remain unaffected.
    claimed_families: set[str] = set()
    uniq_other: list[str] = []
    for s in other_fun_sources:
        fam = _canonical_fun_family(s)
        if fam not in claimed_families:
            claimed_families.add(fam)
            uniq_other.append(s)
    other_cnt = min(len(_OTHER_FUN_WEIGHTS), len(uniq_other))
    other_fun = sum(_OTHER_FUN_WEIGHTS[:other_cnt])

    uniq_auto: list[str] = []
    for s in auto_trigger_sources:
        fam = _canonical_fun_family(s)
        if fam not in claimed_families:
            claimed_families.add(fam)
            uniq_auto.append(s)
    auto_cnt = min(len(_AUTO_TRIGGER_WEIGHTS), len(uniq_auto))
    auto_pts = sum(_AUTO_TRIGGER_WEIGHTS[:auto_cnt])

    uniq_vis: list[str] = []
    for s in visual_sources:
        fam = _canonical_fun_family(s)
        if fam not in claimed_families:
            claimed_families.add(fam)
            uniq_vis.append(s)
    vis_cnt = min(len(_VISUAL_SOURCE_WEIGHTS), len(uniq_vis))
    vis_pts = sum(_VISUAL_SOURCE_WEIGHTS[:vis_cnt])

    shade = _finite_or(metrics.extra_shade_bonus, 0.0)
    flashy_triggers = herald_pts + vis_pts + auto_pts + 4.0 * min(1.0, max(0.0, shade))

    periodic_pen = 0.5 * max(0, int(metrics.periodic_buff_buttons))
    boss_btn_pts = 10.0 * max(0.0, 1.0 - max(0, int(metrics.boss_active_buttons) - 2) * 0.20)
    comfort_buttons = max(0.0, boss_btn_pts - periodic_pen) + (5.0 if metrics.auto_utility_comfort else 0.0)

    ehp_ratio = _finite_or(metrics.ehp_headroom_ratio, 0.0)
    phys_ratio = _finite_or(metrics.phys_mh_headroom_ratio, 0.0)
    # Strictly capped near-tie defense tiebreaker (<= 1.0 pt max total above met hard floors) so
    # excess tankiness above already-cleared EHP/Phys-MH floors NEVER overrides real DPS upgrades!
    comfort_defense = min(
        1.0,
        0.65 * (1.0 - math.exp(-2.0 * max(0.0, ehp_ratio - 1.0)))
        + 0.35 * (1.0 - math.exp(-2.0 * max(0.0, phys_ratio - 1.0))),
    )

    sustain = _finite_or(metrics.sustain_margin_norm, 0.0)
    comfort_sustain = 12.0 * min(1.5, max(0.0, sustain))

    criteria_bonus = 6.0 * float(criteria_met_count)

    # Unified 3-axis DPS tiebreak matching `core/scoring.py`: 35% Bossing, 30% Clearing, 35% Expedition Clearing.
    if passes:
        if ref.expedition_clear_dps is not None:
            dps_tiebreak = 25.0 * (
                0.35 * math.log(max(ref.threshold_frac, boss_ratio) / ref.threshold_frac)
                + 0.30 * math.log(max(ref.threshold_frac, clear_ratio) / ref.threshold_frac)
                + 0.35 * math.log(max(ref.threshold_frac, exp_clr_ratio) / ref.threshold_frac)
            )
        else:
            dps_tiebreak = 25.0 * (
                0.50 * math.log(max(ref.threshold_frac, boss_ratio) / ref.threshold_frac)
                + 0.50 * math.log(max(ref.threshold_frac, clear_ratio) / ref.threshold_frac)
            )
    else:
        dps_tiebreak = 0.0

    total = (
        mobility_blink
        + clear_feel
        + flashy_triggers
        + other_fun
        + comfort_buttons
        + comfort_defense
        + comfort_sustain
        + criteria_bonus
        + dps_tiebreak
    )

    return {
        "total": total,
        "mobility_blink": mobility_blink,
        "clear_feel": clear_feel,
        "flashy_triggers": flashy_triggers,
        "other_fun": other_fun,
        "comfort_buttons": comfort_buttons,
        "comfort_defense": comfort_defense,
        "comfort_sustain": comfort_sustain,
        "criteria_bonus": criteria_bonus,
        "dps_tiebreak": dps_tiebreak,
        "boss_ratio": _finite_or(boss_ratio, 0.0),
        "clear_ratio": _finite_or(clear_ratio, 0.0),
        "expedition_clear_ratio": _finite_or(exp_clr_ratio, 0.0),
        "passes_floor": 1.0 if passes else 0.0,
        "criteria_met_count": float(criteria_met_count),
        "passes_fun_gate": 1.0 if passes_fun_gate else 0.0,
        "criterion_A": 1.0 if criteria["A"] else 0.0,
        "criterion_B": 1.0 if criteria["B"] else 0.0,
        "criterion_C": 1.0 if criteria["C"] else 0.0,
        "criterion_D": 1.0 if criteria["D"] else 0.0,
        "criterion_E": 1.0 if criteria["E"] else 0.0,
        "criterion_F": 1.0 if criteria["F"] else 0.0,
        "criterion_G": 1.0 if criteria["G"] else 0.0,
    }


def rank_fun_comfort_key(
    hard_ok: bool,
    metrics: FunComfortMetrics,
    ref: DamageOptimumRef,
    *,
    breakdown: dict[str, float] | None = None,
    min_criteria: int = MIN_FUN_CRITERIA_MET,
) -> tuple[bool, bool, bool, float, float, float]:
    """Deterministic sort key (higher is better) for two-phase fun & comfort ranking.

    Gate booleans (``passes_floor`` and ``passes_fun_gate``) are always computed directly from
    ``(metrics, ref)`` so a stale or forged ``breakdown`` cannot bypass either gate.
    """
    req_criteria = _validate_min_criteria(min_criteria)
    _ = breakdown  # Always recompute from (metrics, ref) so stale/forged breakdowns cannot spoof gates or total.
    bd = compute_fun_comfort_score(metrics, ref, min_criteria=req_criteria)
    passes_floor = bd["passes_floor"] >= 0.5
    passes_fun_gate = bd["passes_fun_gate"] >= 0.5
    total_key = _finite_or(float(bd["total"]), float("-inf"))
    boss_key = metrics.boss_dps if math.isfinite(metrics.boss_dps) else 0.0
    clear_key = metrics.clear_dps if math.isfinite(metrics.clear_dps) else 0.0
    return (bool(hard_ok), passes_floor, passes_fun_gate, total_key, boss_key, clear_key)


def select_fun_comfort_winner(
    candidates: Sequence[tuple[T, bool, FunComfortMetrics]],
    ref: DamageOptimumRef,
    *,
    min_criteria: int = MIN_FUN_CRITERIA_MET,
) -> tuple[T, dict[str, float]] | None:
    """Return the highest-ranked candidate with ``hard_ok``, ``passes_floor``, and ``criteria_met_count >= min_criteria``."""
    req_criteria = _validate_min_criteria(min_criteria)
    best_item: T | None = None
    best_breakdown: dict[str, float] | None = None
    best_key: tuple[bool, bool, bool, float, float, float, int] | None = None

    for idx, (item, hard_ok, metrics) in enumerate(candidates):
        if not hard_ok:
            continue
        breakdown = compute_fun_comfort_score(metrics, ref, min_criteria=req_criteria)
        if breakdown["passes_floor"] < 0.5 or breakdown["passes_fun_gate"] < 0.5:
            continue
        key = (*rank_fun_comfort_key(True, metrics, ref, breakdown=breakdown, min_criteria=req_criteria), -idx)
        if best_key is None or key > best_key:
            best_key = key
            best_item = item
            best_breakdown = breakdown

    if best_breakdown is None:
        return None
    return (best_item, best_breakdown)  # type: ignore[return-value]
