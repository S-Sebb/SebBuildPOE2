"""
PoE2 1.0 Master at Arms (MAA) Sword Simulator wired to centralized `sebbuild_poe2.core`.

All PoE2 1.0 formulas, tables, quality effects, defense shifts, leech resistance,
and jewel validation delegate directly to `sebbuild_poe2.core.*`.
"""

from __future__ import annotations

import functools
import heapq
import json
import math
import re
from collections import deque
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace

from sebbuild_poe2.core import gem_meta as GM
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import mechanics as M
from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.core import roll_policy as RP
from sebbuild_poe2.core import stage_export as SE
from sebbuild_poe2.core import sustain_combat as SC
from sebbuild_poe2.core.jewel_engine import (
    compute_rare_mod_roll_quality,
    validate_standard_rare_jewel_poe2db,
)
from sebbuild_poe2.core.stage_export import deserialize_jewel, serialize_jewel
from sebbuild_poe2.core.tree_graph import PassiveTreeOptimizer, TreeGraph
from sebbuild_poe2.maa_sword import _impale_stream as _imp_mod
from sebbuild_poe2.maa_sword import items as v3items
from sebbuild_poe2.maa_sword import sim_base as v2sim
from sebbuild_poe2.maa_sword._impale_stream import (
    JointTirelessImpaleTracker,
    PackedEventStream,
    _CppJointTirelessImpaleTracker,
    _pack_hit_quad,
    compute_event_bleed_uptimes,
    compute_event_emp_probs,
    run_event_pass_cpp,
)

_USE_CPP_EVENT_PASS = True

__all__ = [
    "MAA_CONDITIONAL_ASSUMPTIONS",
    "MAA_GOOD_NOTABLES",
    "MAA_JEWEL_ASSUMPTIONS",
    "MAA_MEGALOMANIAC_MAX_USEFUL_BY_TIER",
    "MAA_META_KEYSTONES",
    "MAA_META_NOTABLES",
    "MAA_META_SKILLS",
    "MAA_SUPPORTED_FLESH_CRUCIBLE_KEYSTONES",
    "MAA_SUPPORTED_PRISM_SKILLS",
    "RAW_NODES",
    "JointTirelessImpaleTracker",
    "TreeGraph",
    "V3Blueprint",
    "_apply_jewel_stat_delta",
    "_is_jewel_price_cap_error",
    "compute_event_bleed_uptimes",
    "compute_event_emp_probs",
    "compute_jewel_attr_contributions",
    "compute_rare_mod_roll_quality",
    "deserialize_jewel",
    "eval_empowered_leech_rate",
    "exact_ele_max_hit_v4",
    "exact_phys_max_hit_v4",
    "get_v3_blueprints",
    "jewel_to_item_summary",
    "parse_v3_passive_stats",
    "run_wc_resource_sim",
    "score_maa_notable_utility",
    "serialize_jewel",
    "simulate_v3_build_tier",
    "v2_mod",
    "v2sim",
    "v3items",
    "validate_standard_rare_jewel_poe2db",
]

DUEL_DIR = _P.POE2DB_DIR
REF_DIR = _P.REF_DIR
RAW_TREE = json.loads((REF_DIR / "tree-1.0.0.json").read_text())
RAW_NODES = RAW_TREE["nodes"]

v2_mod = v3items.v2


# Precomputed 64-state Markov transition index tables for Sniper's Mark / Frenzy tracking
_MARK_ALL_32: tuple[int, ...] = tuple(i for i in range(64) if i & 8)
_UNMARKED_32: tuple[int, ...] = tuple(i for i in range(64) if not (i & 8))
_MARK_CONSUME_PAIRS: dict[int, tuple[tuple[int, int], ...]] = {
    req: tuple((i, 48 | (i & 7)) for i in range(64) if (i & (8 | req)) == (8 | req)) for req in (0, 1, 2, 4)
}
_GLORY_RAGE_KINDS: frozenset[str] = frozenset(
    {"cyc_hit", "ss_hit", "wc_strike", "wc_sand_emp", "wc_sand_un", "ss_disk", "bb_hit", "bb_expl", "eng_hit"}
)
_WEIGHTED_GLORY_KINDS: frozenset[str] = frozenset({"wc_sand_emp", "wc_sand_un", "ss_disk", "bb_hit", "bb_expl"})
# All player boss-hit event kinds (used for causal rolling Crashing Wave 8s crit & 4s hit-recently trackers)
_BOSS_PLAYER_HIT_KINDS: frozenset[str] = frozenset(
    {
        "wc_strike",
        "wc_sand_emp",
        "wc_sand_un",
        "cyc_hit",
        "cyc_wave",
        "ss_hit",
        "ss_disk",
        "bb_hit",
        "bb_expl",
        "sb_hit",
        "bc_hit",
        "rd_hit",
        "eng_hit",
    }
)
# Stance- or overlap-weighted boss-hit events whose `ev_v` stores the hit-execution probability in [0, 1]
_WEIGHTED_BOSS_HIT_KINDS: frozenset[str] = frozenset(
    {"bb_hit", "bb_expl", "cyc_wave", "ss_disk", "wc_sand_emp", "wc_sand_un"}
)
_MATH_FLOOR = math.floor

# Fast-eval survivability floors (Life, Static Phys Max Hit), synced with `optimizer.MAA_SURVIVABILITY_FLOORS`
MAA_FAST_EVAL_SURVIVABILITY_FLOORS: dict[str, tuple[float, float]] = {
    "early": (2850.0, 5100.0),
    "mid": (2900.0, 5250.0),
    "late": (3050.0, 5500.0),
    "chase": (3050.0, 5500.0),
}
MAA_FAST_EVAL_PMH_SURPLUS_CAP: float = 0.005
MAA_PASSIVE_OPT_MAX_CANDIDATES: int = 180


def compute_monster_melee_light_stun_chance(
    phys_taken: float,
    non_phys_taken: float,
    stun_thresh: float,
    *,
    unwavering_stance: bool = False,
    es_above_hit: bool = False,
) -> float:
    """Exact Priority-1 PoE2 1.0 monster melee hit Light Stun chance against a player.

    Sources:
    - `Data/Misc.lua:48-49` (`LightStunMinimumChancePlayer = 15`): chances below 15% are treated as 0%.
    - `Data/Misc.lua:400-401` (`Metadata/Monsters/Monster.ot`):
      `physical_hit_damage_stun_multiplier_+%_final_from_ot = 100` (2.0x on Physical damage taken),
      `melee_hit_damage_stun_multiplier_+%_final_from_ot = 33` (1.33x on Melee hits, multiplicative).
    - `data/poe2db_1.0/Keywords.txt:660-685`: base chance = `min(100%, eff_dmg / stun_threshold * 100%)`, `< 15% -> 0%`.
    - `Modules/CalcDefence.lua:2747-2748, 2809-2810`: `ES > total_taken_hit` grants 50% chance to avoid Stun;
      `Unwavering Stance` (`14540`) grants cannot be Light Stunned (`0.0`).
    """
    if unwavering_stance:
        return 0.0
    eff_dmg = (max(0.0, float(phys_taken)) * 2.0 + max(0.0, float(non_phys_taken))) * 1.33
    raw_p = min(1.0, eff_dmg / max(1.0, float(stun_thresh)))
    if raw_p < 0.15:
        return 0.0
    if es_above_hit:
        raw_p *= 0.5
    return raw_p


def compute_wc_moving_boss_coverage_proxy(radius_mult: float) -> float:
    """Smooth, bounded [0.85, 1.0] Worldcutter moving-boss AoE coverage factor.

    Maps radius multiplier `r = sqrt((1 + inc_aoe/100) * (0.50 if ConcArea else 1.0))` to a realistic
    single-target hit-connection factor without a hard cliff at `r = 1.0` and without penalizing
    Concentrated Area worse than its own +30% more Area Damage multiplier (e.g. `r=0.707 -> 0.9088`,
    `r=1.0 -> 0.9643`, `r=1.187 -> 0.9820`). Applied strictly to Worldcutter's actual boss DPS share
    inside `_maa_loadout_objective` (`docs/BUILD_PRINCIPLES.md:17-19`).
    """
    r = max(0.0, float(radius_mult))
    return round(max(0.85, min(1.0, 0.85 + 0.15 * math.tanh(2.0 * max(0.0, r - 0.5)))), 4)


def fast_eval_pmh_term(pmh: float, tier: str) -> float:
    """Physical max-hit contribution in `fast_eval`, capped above the tier floor to match `_maa_loadout_objective`."""
    _, f_pmh = MAA_FAST_EVAL_SURVIVABILITY_FLOORS.get(str(tier).strip().lower(), (3050.0, 5500.0))
    pmh_eff = max(1.0, float(pmh))
    if pmh_eff <= f_pmh or f_pmh <= 0.0:
        return 0.25 * math.log(pmh_eff)
    return 0.25 * math.log(f_pmh) + MAA_FAST_EVAL_PMH_SURPLUS_CAP * min(1.0, math.log(pmh_eff / f_pmh) / 0.15)


def compute_falcon_as_pct(tot_dex: int, st_ref: Mapping[str, float]) -> float:
    """Falcon Technique (31172): 1% increased Attack Speed per 20 Dexterity, capped at 12%."""
    if st_ref.get("falcon_technique", 0.0) <= 0.0:
        return 0.0
    rate = float(st_ref.get("falcon_as_rate", 1.0))
    step = max(1, round(float(st_ref.get("falcon_as_step", 20.0))))
    cap = float(st_ref.get("falcon_as_cap", 12.0))
    return min(cap, rate * float(max(0, int(tot_dex)) // step))


def exact_phys_max_hit_v4(pool: float, armour: float, phys_as_fire_pct: float, fire_res_pct: float) -> float:
    """Delegate directly to `core.mechanics.shifted_max_hit` (pre-Armour Phys->Fire shift)."""
    prof = M.DefenceProfile(
        life=pool,
        energy_shield=0.0,
        armour=armour,
        fire_res=max(-1.0, min(0.90, fire_res_pct / 100.0)),
        cold_res=0.75,
        lightning_res=0.75,
        chaos_res=0.75,
    )
    f = max(0.0, min(1.0, phys_as_fire_pct / 100.0))
    conv = {"physical": {"fire": f}} if f > 1e-9 else None
    return M.shifted_max_hit("physical", prof, hit_conversions=conv)


def exact_ele_max_hit_v4(pool: float, armour: float, ele_res_pct: float, armour_applies_ele_pct: float = 0.0) -> float:
    """Delegate directly to `core.mechanics.shifted_max_hit` (pre-res Armour-to-Ele)."""
    er = max(-1.0, min(0.90, ele_res_pct / 100.0))
    prof = M.DefenceProfile(
        life=pool,
        energy_shield=0.0,
        armour=armour,
        fire_res=er,
        cold_res=er,
        lightning_res=er,
        chaos_res=0.75,
        armour_applies_to_ele_pct=armour_applies_ele_pct,
    )
    return M.shifted_max_hit("fire", prof)


def estimate_pob_total_ehp(
    life: float,
    es: float,
    armour: float,
    evade_chance_pct: float,
    deflect_chance_pct: float,
    fire_res_pct: float,
    cold_res_pct: float,
    light_res_pct: float,
    chaos_res_pct: float,
    *,
    phys_taken_as_fire_pct: float = 0.0,
    phys_taken_as_light_pct: float = 0.0,
    armour_applies_to_ele_pct: float = 0.0,
    flat_phys_dr_pct: float = 0.0,
    deflect_effect_pct: float = 40.0,
    crit_extra_dr_pct: float = 0.0,
    chaos_inoculation: bool = False,
) -> float:
    """Analytical estimator matching raw headless PoB2 v0.26.0 Pinnacle default `TotalEHP` (`EHPUnluckyWorstOf=1`).

    Verified directly against PoB2 v0.26.0 `ConfigOptions.lua:2130-2139`, `Data.lua:307-308`, `Data/Misc.lua:10,424`,
    and `CalcDefence.lua:2203-2335,3264-3392` (within ~0.2-0.6% of raw headless PoB2 across Stages 7-10):
    - Pinnacle Lv82 default hit: `round(353.67001342773 * 1.5 * 8 / 4.4) = 965` each Phys/Fire/Cold/Light + `386` Chaos
      (`totalEnemyDamageIn = 4,246`), `3%` Ele Pen, `5%` enemy crit chance * `70%` monster crit damage bonus.
    - PoE2 Evasion applies equally across Melee/Projectile/Spell/SpellProjectile under Average hit category; Deflection
      mitigates all hit damage by `DeflectChance * DeflectEffect`; Chaos drains ES at 2x (`CalcDefence.lua:3178`).
    - Used strictly as a fast search surrogate; live export proof ALWAYS requires raw headless PoB2 measurement.
    """
    base_d = float(_MATH_FLOOR(353.67001342773 * 1.5 * (8.0 / 4.40) + 0.5))  # 965
    chaos_d = float(_MATH_FLOOR(base_d / 2.5 + 0.5))  # 386
    total_in = base_d * 4.0 + chaos_d  # 4246
    ev_c = max(0.0, min(95.0, float(evade_chance_pct)))
    defl_c = max(0.0, min(100.0, float(deflect_chance_pct)))
    defl_eff = max(0.0, min(100.0, float(deflect_effect_pct)))
    eff_crit_ch = 5.0 * (1.0 - ev_c / 100.0)
    crit_eff = 1.0 + (eff_crit_ch / 100.0) * 0.70 * (1.0 - max(0.0, min(100.0, crit_extra_dr_pct)) / 100.0)

    dp = M.DefenceProfile(
        life=max(1.0, float(life)),
        energy_shield=max(0.0, float(es)),
        armour=max(0.0, float(armour)),
        armour_applies_to_ele_pct=max(0.0, float(armour_applies_to_ele_pct)),
        flat_dr={"physical": max(0.0, min(0.90, float(flat_phys_dr_pct) / 100.0))},
        fire_res=max(-1.0, min(0.90, float(fire_res_pct) / 100.0)),
        cold_res=max(-1.0, min(0.90, float(cold_res_pct) / 100.0)),
        lightning_res=max(-1.0, min(0.90, float(light_res_pct) / 100.0)),
        chaos_res=1.0 if chaos_inoculation else max(-1.0, min(0.90, float(chaos_res_pct) / 100.0)),
        chaos_inoculation=chaos_inoculation,
    )
    ptaf = max(0.0, min(1.0, float(phys_taken_as_fire_pct) / 100.0))
    ptal = max(0.0, min(1.0 - ptaf, float(phys_taken_as_light_pct) / 100.0))
    conv_phys: dict[str, float] = {}
    if ptaf > 1e-9:
        conv_phys["fire"] = ptaf
    if ptal > 1e-9:
        conv_phys["lightning"] = ptal
    conv = {"physical": conv_phys} if conv_phys else None
    t_nc = M.mitigate_shifted_hit(base_d * crit_eff, "physical", dp, hit_conversions=conv, enemy_pen_pct=3.0).taken
    for dt in ("fire", "cold", "lightning"):
        t_nc += M.mitigate_hit(base_d * crit_eff, dt, dp, enemy_pen_pct=3.0).taken
    t_c = 0.0 if chaos_inoculation else M.mitigate_hit(chaos_d * crit_eff, "chaos", dp, enemy_pen_pct=0.0).taken

    defl_mult = 1.0 - (defl_c * defl_eff / 10000.0)
    d_nc = t_nc * defl_mult
    d_c = t_c * defl_mult
    es_val = max(0.0, float(es))
    es_rate = d_nc + 2.0 * d_c
    life_rate = d_nc + d_c
    n_hits = (es_val / es_rate if es_val > 0.0 and es_rate > 1e-9 else 0.0) + max(1.0, float(life)) / max(
        1e-9, life_rate
    )
    tot_hits = n_hits / max(1e-9, 1.0 - ev_c / 100.0)
    return float(tot_hits * total_in)


def _max_consecutive_2hits_raw_phys(
    pool_life: float,
    dp_no_es: M.DefenceProfile,
    conv_p: dict[str, dict[str, float]] | None,
    *,
    enemy_pen_pct: float = 3.0,
) -> float:
    """Largest raw Physical hit H such that 2 consecutive landed hits (0 recovery, depleted ES) stay strictly < pool."""
    if pool_life <= 0.0:
        return 0.0
    lo, hi = 0.0, max(1000.0, pool_life * 4.0)
    while (
        2.0
        * M.mitigate_shifted_hit(hi, "physical", dp_no_es, hit_conversions=conv_p, enemy_pen_pct=enemy_pen_pct).taken
        < pool_life
    ):
        hi *= 2.0
        if hi > 1e9:
            return hi
    for _ in range(40):
        mid = 0.5 * (lo + hi)
        if (
            2.0
            * M.mitigate_shifted_hit(
                mid, "physical", dp_no_es, hit_conversions=conv_p, enemy_pen_pct=enemy_pen_pct
            ).taken
            < pool_life
        ):
            lo = mid
        else:
            hi = mid
    return lo


# ---------------------------------------------------------------------------
# Verbatim PoE2DB 1.0 Skill Level Table Parsers
# ---------------------------------------------------------------------------


# Priority-1 GGPK Eviscerate table (`Data/Skills/act_str.lua:EvisceratePlayer`):
# Priority-1 GGPK Eviscerate (`Data/Skills/act_str.lua:EvisceratePlayer`, lines 24498-24517):
# T11 1H/2H Sword Strike; +40% AS; +480% more AS while flickering; 6.0m base -> 12.0m max radius on kills;
# 3 + 1 (20Q) = 4 flickers/Frenzy; +1/2/3 flickers on Normal/Magic/Rare kill; +5% more dmg/flicker;
# `cannot_gain_frenzy_charges_during_skill`; 50ms slice delay.
EVISCERATE_FULL: dict[int, dict[str, float]] = {
    1: {"ad_pct": 65.0, "mana": 12.0, "req_lv": 0.0},
    2: {"ad_pct": 72.0, "mana": 14.0, "req_lv": 3.0},
    3: {"ad_pct": 79.0, "mana": 16.0, "req_lv": 6.0},
    4: {"ad_pct": 87.0, "mana": 19.0, "req_lv": 10.0},
    5: {"ad_pct": 94.0, "mana": 21.0, "req_lv": 14.0},
    6: {"ad_pct": 102.0, "mana": 24.0, "req_lv": 18.0},
    7: {"ad_pct": 110.0, "mana": 26.0, "req_lv": 22.0},
    8: {"ad_pct": 118.0, "mana": 29.0, "req_lv": 26.0},
    9: {"ad_pct": 125.0, "mana": 32.0, "req_lv": 31.0},
    10: {"ad_pct": 133.0, "mana": 36.0, "req_lv": 36.0},
    11: {"ad_pct": 142.0, "mana": 40.0, "req_lv": 41.0},
    12: {"ad_pct": 152.0, "mana": 43.0, "req_lv": 46.0},
    13: {"ad_pct": 162.0, "mana": 48.0, "req_lv": 52.0},
    14: {"ad_pct": 173.0, "mana": 52.0, "req_lv": 58.0},
    15: {"ad_pct": 185.0, "mana": 57.0, "req_lv": 64.0},
    16: {"ad_pct": 199.0, "mana": 62.0, "req_lv": 66.0},
    17: {"ad_pct": 213.0, "mana": 67.0, "req_lv": 72.0},
    18: {"ad_pct": 229.0, "mana": 72.0, "req_lv": 78.0},
    19: {"ad_pct": 246.0, "mana": 78.0, "req_lv": 84.0},
    20: {"ad_pct": 265.0, "mana": 85.0, "req_lv": 90.0},
    21: {"ad_pct": 286.0, "mana": 92.0, "req_lv": 90.0},
    22: {"ad_pct": 308.0, "mana": 99.0, "req_lv": 90.0},
    23: {"ad_pct": 332.0, "mana": 106.0, "req_lv": 90.0},
    24: {"ad_pct": 357.0, "mana": 114.0, "req_lv": 90.0},
    25: {"ad_pct": 385.0, "mana": 123.0, "req_lv": 90.0},
    26: {"ad_pct": 415.0, "mana": 132.0, "req_lv": 90.0},
    27: {"ad_pct": 447.0, "mana": 142.0, "req_lv": 90.0},
    28: {"ad_pct": 481.0, "mana": 152.0, "req_lv": 90.0},
    29: {"ad_pct": 519.0, "mana": 163.0, "req_lv": 90.0},
    30: {"ad_pct": 559.0, "mana": 174.0, "req_lv": 90.0},
}

# Priority-1 GGPK Rending Dash level-dependent cooldown (`Data/Skills/act_str.lua:RendingDashPlayer`).
RENDING_DASH_CD: dict[int, float] = {
    1: 5.0,
    2: 5.0,
    3: 5.0,
    4: 4.9,
    5: 4.9,
    6: 4.8,
    7: 4.8,
    8: 4.7,
    9: 4.7,
    10: 4.6,
    11: 4.6,
    12: 4.5,
    13: 4.5,
    14: 4.4,
    15: 4.4,
    16: 4.3,
    17: 4.3,
    18: 4.2,
    19: 4.2,
    20: 4.1,
    21: 4.1,
    22: 4.0,
    23: 4.0,
    24: 3.9,
    25: 3.9,
    26: 3.8,
    27: 3.8,
    28: 3.7,
    29: 3.7,
    30: 3.6,
    31: 3.6,
    32: 3.6,
    33: 3.6,
    34: 3.5,
    35: 3.5,
}

# Single-source-of-truth default support tuples shared across engine, optimizer, and builder export.
DEFAULT_EVISCERATE_SUPPORTS: tuple[str, ...] = (
    "Brutality II",
    "Close Combat II",
    "Rapid Attacks II",
    "Heft",
    "Magnified Area II",
)
DEFAULT_INFERNAL_STEP_SUPPORTS: tuple[str, ...] = (
    "Fire Attunement",
    "Elemental Armament II",
    "Close Combat II",
    "Volcanic Eruption",
    "Rapid Attacks II",
)
LEGAL_BLASPHEMY_CURSES: frozenset[str] = frozenset({"Vulnerability", "Elemental Weakness"})

# Priority-1 GGPK Infernal Step (`Data/Skills/other.lua:InfernalStepPlayer` + `Oros_Sacrifice.txt` + `Keywords.txt:Sacrificial Flame`):
# Item-granted Lv13 (149% AD), 0 Mana, 0 Spirit, 49% base AS (-51% mult), max 3 Sacrificial Flames (12s dur),
# 2 + 3*stacks = 11 strikes, +113% repeat AS, +15%/stack more dmg (+45% at 0Q, +57% at 20Q), 400*stacks raw Fire self-dmg/cast.
INFERNAL_STEP_LV13: dict[str, float] = {
    "lv": 13.0,
    "ad_pct": 149.0,
    "base_as_mult": 0.49,
    "repeat_as_mult": 2.13,
    "max_flames": 3.0,
    "base_flickers": 2.0,
    "extra_flickers_per_flame": 3.0,
    "more_dmg_pct_per_flame_0q": 15.0,
    "self_fire_per_flame": 400.0,
    "extra_fire_pct_per_flame": 12.0,
    "mana": 0.0,
}


def parse_worldcutter_full() -> dict[int, dict[str, float]]:
    lines = [ln.strip() for ln in (DUEL_DIR / "Worldcutter.txt").read_text().splitlines() if ln.strip()]
    idx = next(i for i, ln in enumerate(lines) if ln.startswith("Level Effect"))
    tbl: dict[int, dict[str, float]] = {}
    i = idx + 10
    while i + 5 < len(lines):
        if not lines[i].isdigit():
            i += 1
            continue
        lv = int(lines[i])
        if lv < 11 or lv > 40:
            break
        if (
            i + 8 < len(lines)
            and lines[i + 4].replace(".", "", 1).isdigit()
            and lines[i + 5].endswith("%")
            and lines[i + 7].endswith("%")
        ):
            tbl[lv] = {
                "mana": float(lines[i + 4]),
                "strike_pct": float(lines[i + 5].rstrip("%")),
                "sand_pct": float(lines[i + 7].rstrip("%")),
            }
            i += 9
        elif lines[i + 1].replace(".", "", 1).isdigit() and lines[i + 2].endswith("%") and lines[i + 4].endswith("%"):
            tbl[lv] = {
                "mana": float(lines[i + 1]),
                "strike_pct": float(lines[i + 2].rstrip("%")),
                "sand_pct": float(lines[i + 4].rstrip("%")),
            }
            i += 6
        else:
            break
    assert 20 in tbl and 30 in tbl, f"WC parse fail: {sorted(tbl)}"
    return tbl


def parse_cyclone_full() -> dict[int, dict[str, float]]:
    lines = [ln.strip() for ln in (DUEL_DIR / "Cyclone.txt").read_text().splitlines() if ln.strip()]
    idx = next(i for i, ln in enumerate(lines) if ln.startswith("Level Effect"))
    tbl: dict[int, dict[str, float]] = {}
    i = idx + 10
    while i + 5 < len(lines):
        if not lines[i].isdigit():
            i += 1
            continue
        lv = int(lines[i])
        if lv < 7 or lv > 40:
            break
        if (
            i + 8 < len(lines)
            and lines[i + 4].replace(".", "", 1).isdigit()
            and lines[i + 5].endswith("%")
            and lines[i + 8].endswith("%")
        ):
            tbl[lv] = {
                "mana": float(lines[i + 4]),
                "cyc_pct": float(lines[i + 5].rstrip("%")),
                "sand_pct": float(lines[i + 7].rstrip("%")),
                "blood_pct": float(lines[i + 8].rstrip("%")),
            }
            i += 9
        elif lines[i + 1].replace(".", "", 1).isdigit() and lines[i + 2].endswith("%") and lines[i + 5].endswith("%"):
            tbl[lv] = {
                "mana": float(lines[i + 1]),
                "cyc_pct": float(lines[i + 2].rstrip("%")),
                "sand_pct": float(lines[i + 4].rstrip("%")),
                "blood_pct": float(lines[i + 5].rstrip("%")),
            }
            i += 6
        else:
            break
    assert 20 in tbl and 30 in tbl, f"Cyc parse fail: {sorted(tbl)}"
    return tbl


def parse_sandblast_table() -> dict[int, dict[str, float]]:
    lines = [ln.strip() for ln in (DUEL_DIR / "Sandblast.txt").read_text().splitlines() if ln.strip()]
    idx = next(i for i, ln in enumerate(lines) if ln.startswith("Level Effect"))
    tbl: dict[int, dict[str, float]] = {}
    i = idx + 7
    while i + 2 < len(lines):
        if not lines[i].isdigit():
            i += 1
            continue
        lv = int(lines[i])
        if lv < 13 or lv > 40:
            break
        if lines[i + 1].replace(".", "", 1).isdigit() and lines[i + 2].endswith("%"):
            tbl[lv] = {"mana": float(lines[i + 1]), "disk_pct": float(lines[i + 2].rstrip("%"))}
            i += 3
        elif i + 5 < len(lines) and lines[i + 4].replace(".", "", 1).isdigit() and lines[i + 5].endswith("%"):
            tbl[lv] = {"mana": float(lines[i + 4]), "disk_pct": float(lines[i + 5].rstrip("%"))}
            i += 6
        else:
            break
    assert 20 in tbl and 30 in tbl, f"Sandblast parse fail: {sorted(tbl)}"
    return tbl


def parse_seething_metal_table() -> dict[int, dict[str, float]]:
    lines = [ln.strip() for ln in (DUEL_DIR / "Seething_Metal.txt").read_text().splitlines() if ln.strip()]
    idx = next(i for i, ln in enumerate(lines) if ln.startswith("Level Effect"))
    tbl: dict[int, dict[str, float]] = {}
    i = idx + 12
    while i + 3 < len(lines):
        if not lines[i].isdigit():
            i += 1
            continue
        lv = int(lines[i])
        if lv < 4 or lv > 40:
            break
        if lines[i + 1].endswith("%") and lines[i + 2].isdigit():
            tbl[lv] = {"proj_pct": float(lines[i + 1].rstrip("%")), "max_swords": int(lines[i + 2])}
            i += 4
        elif i + 6 < len(lines) and lines[i + 4].endswith("%") and lines[i + 5].isdigit():
            tbl[lv] = {"proj_pct": float(lines[i + 4].rstrip("%")), "max_swords": int(lines[i + 5])}
            i += 7
        else:
            break
    assert 20 in tbl and 30 in tbl, f"Seething Metal parse fail: {sorted(tbl)}"
    return tbl


def parse_sand_scour_tables() -> tuple[dict[int, float], dict[int, float], dict[int, float]]:
    lines = [ln.strip() for ln in (DUEL_DIR / "Sand_Scour.txt").read_text().splitlines() if ln.strip()]
    idx = next(i for i, ln in enumerate(lines) if ln.startswith("Level Effect"))
    mana_tbl: dict[int, float] = {}
    strike_tbl: dict[int, float] = {}
    disk_tbl: dict[int, float] = {}
    i = idx + 9
    while i + 4 < len(lines):
        if not lines[i].isdigit():
            i += 1
            continue
        lv = int(lines[i])
        if lv < 1 or lv > 40:
            break
        if lines[i + 1].replace(".", "", 1).isdigit() and lines[i + 2].endswith("%"):
            mana_tbl[lv] = float(lines[i + 1])
            strike_tbl[lv] = float(lines[i + 3].rstrip("%"))
            disk_tbl[lv] = float(lines[i + 4].rstrip("%"))
            i += 5
        elif i + 7 < len(lines) and lines[i + 4].replace(".", "", 1).isdigit() and lines[i + 5].endswith("%"):
            mana_tbl[lv] = float(lines[i + 4])
            strike_tbl[lv] = float(lines[i + 6].rstrip("%"))
            disk_tbl[lv] = float(lines[i + 7].rstrip("%"))
            i += 8
        else:
            break
    assert 1 in mana_tbl and 20 in mana_tbl and 27 in mana_tbl
    return mana_tbl, strike_tbl, disk_tbl


def parse_bloodied_blade_tables() -> tuple[dict[int, float], dict[int, float], dict[int, float]]:
    lines = [ln.strip() for ln in (DUEL_DIR / "Bloodied_Blade.txt").read_text().splitlines() if ln.strip()]
    idx = next(i for i, ln in enumerate(lines) if ln.startswith("Level Effect"))
    mana_tbl: dict[int, float] = {}
    strike_tbl: dict[int, float] = {}
    expl_tbl: dict[int, float] = {}
    i = idx + 13
    while i + 5 < len(lines):
        if not lines[i].isdigit():
            i += 1
            continue
        lv = int(lines[i])
        if lv < 1 or lv > 40:
            break
        if lines[i + 1].replace(".", "", 1).isdigit() and lines[i + 2].endswith("%"):
            mana_tbl[lv] = float(lines[i + 1])
            strike_tbl[lv] = float(lines[i + 3].rstrip("%"))
            expl_tbl[lv] = float(lines[i + 4].rstrip("%"))
            j = i + 5
            while j < len(lines) and not (lines[j].isdigit() and int(lines[j]) == lv + 1):
                j += 1
            i = j
        elif i + 7 < len(lines) and lines[i + 4].replace(".", "", 1).isdigit() and lines[i + 5].endswith("%"):
            mana_tbl[lv] = float(lines[i + 4])
            strike_tbl[lv] = float(lines[i + 6].rstrip("%"))
            expl_tbl[lv] = float(lines[i + 7].rstrip("%"))
            j = i + 8
            while j < len(lines) and not (lines[j].isdigit() and int(lines[j]) == lv + 1):
                j += 1
            i = j
        else:
            break
    assert 1 in mana_tbl and 20 in mana_tbl and 27 in mana_tbl
    return mana_tbl, strike_tbl, expl_tbl


def parse_gladiators_prowess_mana() -> dict[int, float]:
    lines = [ln.strip() for ln in (DUEL_DIR / "Gladiators_Prowess.txt").read_text().splitlines() if ln.strip()]
    idx = next(i for i, ln in enumerate(lines) if ln.startswith("Level Effect"))
    tbl: dict[int, float] = {}
    i = idx + 10
    while i + 4 < len(lines):
        if not lines[i].isdigit():
            i += 1
            continue
        lv = int(lines[i])
        if lv < 9 or lv > 40:
            break
        if lines[i + 1].replace(".", "", 1).isdigit() and lines[i + 2].endswith("%"):
            tbl[lv] = float(lines[i + 1])
            i += 6
        elif i + 7 < len(lines) and lines[i + 4].replace(".", "", 1).isdigit() and lines[i + 5].endswith("%"):
            tbl[lv] = float(lines[i + 4])
            i += 9
        else:
            break
    assert 20 in tbl and 30 in tbl
    return tbl


def parse_rain_of_steel_table() -> dict[int, dict[str, float]]:
    """Parse Priority-1 `data/poe2db_1.0/Rain_of_Steel.txt` (`act_str.lua:RainOfSteelPlayer`)."""
    lines = [ln.strip() for ln in (DUEL_DIR / "Rain_of_Steel.txt").read_text().splitlines() if ln.strip()]
    idx = next(i for i, ln in enumerate(lines) if ln.startswith("Level Effect"))
    tbl: dict[int, dict[str, float]] = {}
    i = idx + 10
    while i + 5 < len(lines):
        if not lines[i].isdigit():
            i += 1
            continue
        lv = int(lines[i])
        if lv < 13 or lv > 40:
            break
        if (
            i + 8 < len(lines)
            and lines[i + 4].replace(".", "", 1).isdigit()
            and lines[i + 5].endswith("%")
            and lines[i + 7].endswith("%")
        ):
            tbl[lv] = {
                "mana": float(lines[i + 4]),
                "ad_pct": float(lines[i + 5].rstrip("%")),
                "eruption_pct": float(lines[i + 7].rstrip("%")),
            }
            i += 9
        elif (
            i + 5 < len(lines)
            and lines[i + 1].replace(".", "", 1).isdigit()
            and lines[i + 2].endswith("%")
            and lines[i + 4].endswith("%")
        ):
            tbl[lv] = {
                "mana": float(lines[i + 1]),
                "ad_pct": float(lines[i + 2].rstrip("%")),
                "eruption_pct": float(lines[i + 4].rstrip("%")),
            }
            i += 6
        else:
            break
    assert 13 in tbl and 20 in tbl and 25 in tbl, f"Rain of Steel parse fail: {sorted(tbl)}"
    return tbl


def parse_blade_plunge_table() -> dict[int, dict[str, float]]:
    """Parse Priority-1 `data/poe2db_1.0/Blade_Plunge.txt` (`act_str.lua:BladePlungePlayer`)."""
    lines = [ln.strip() for ln in (DUEL_DIR / "Blade_Plunge.txt").read_text().splitlines() if ln.strip()]
    idx = next(i for i, ln in enumerate(lines) if ln.startswith("Level Effect"))
    tbl: dict[int, dict[str, float]] = {}
    i = idx + 14
    while i + 9 < len(lines):
        if not lines[i].isdigit():
            i += 1
            continue
        lv = int(lines[i])
        if lv < 5 or lv > 40:
            break
        if (
            i + 12 < len(lines)
            and lines[i + 4].replace(".", "", 1).isdigit()
            and lines[i + 5].endswith("%")
            and lines[i + 7].endswith("%")
            and lines[i + 10].endswith("%")
        ):
            tbl[lv] = {
                "mana_s": float(lines[i + 4]),
                "ad_pct": float(lines[i + 5].rstrip("%")),
                "exp_pct": float(lines[i + 7].rstrip("%")),
                "sand_pct": float(lines[i + 9].rstrip("%")),
                "eruption_pct": float(lines[i + 10].rstrip("%")),
                "blood_dps": float(lines[i + 12]),
            }
            i += 13
        elif (
            i + 9 < len(lines)
            and lines[i + 1].replace(".", "", 1).isdigit()
            and lines[i + 2].endswith("%")
            and lines[i + 4].endswith("%")
            and lines[i + 7].endswith("%")
        ):
            tbl[lv] = {
                "mana_s": float(lines[i + 1]),
                "ad_pct": float(lines[i + 2].rstrip("%")),
                "exp_pct": float(lines[i + 4].rstrip("%")),
                "sand_pct": float(lines[i + 6].rstrip("%")),
                "eruption_pct": float(lines[i + 7].rstrip("%")),
                "blood_dps": float(lines[i + 9]),
            }
            i += 10
        else:
            break
    assert 5 in tbl and 20 in tbl and 25 in tbl, f"Blade Plunge parse fail: {sorted(tbl)}"
    return tbl


def parse_fangs_of_agnar_table() -> dict[int, dict[str, float]]:
    """Parse Priority-1 `data/poe2db_1.0/Fangs_of_Agnar.txt` (`act_str.lua:FangsOfAgnarDividePlayer`)."""
    lines = [ln.strip() for ln in (DUEL_DIR / "Fangs_of_Agnar.txt").read_text().splitlines() if ln.strip()]
    idx = next(i for i, ln in enumerate(lines) if ln.startswith("Level Effect"))
    tbl: dict[int, dict[str, float]] = {}
    i = idx + 10
    while i + 5 < len(lines):
        if not lines[i].isdigit():
            i += 1
            continue
        lv = int(lines[i])
        if lv < 1 or lv > 40:
            break
        if (
            i + 8 < len(lines)
            and lines[i + 4].endswith("%")
            and lines[i + 6].endswith("%")
            and lines[i + 7].endswith("%")
        ):
            tbl[lv] = {
                "slam_pct": float(lines[i + 4].rstrip("%")),
                "crystal_pct": float(lines[i + 6].rstrip("%")),
                "swing_pct": float(lines[i + 7].rstrip("%")),
            }
            i += 9
        elif (
            i + 5 < len(lines)
            and lines[i + 1].endswith("%")
            and lines[i + 3].endswith("%")
            and lines[i + 4].endswith("%")
        ):
            tbl[lv] = {
                "slam_pct": float(lines[i + 1].rstrip("%")),
                "crystal_pct": float(lines[i + 3].rstrip("%")),
                "swing_pct": float(lines[i + 4].rstrip("%")),
            }
            i += 6
        else:
            break
    assert 1 in tbl and 15 in tbl and 20 in tbl, f"Fangs of Agnar parse fail: {sorted(tbl)}"
    return tbl


def parse_warband_tables() -> tuple[dict[int, dict[str, float]], dict[int, dict[str, float]], dict[int, float]]:
    """Parse Priority-1 Warband skill tables: Redblade (`Forge_of_the_Molten_One.txt`),
    Brinerot (`Conduit_of_the_Stormy_Seas.txt`), and Mutewind (`Tempest_of_the_Snowy_Peaks.txt`)."""
    # 1. Redblade: Level | Requires Level | Mana | Flare | Eruption
    rl = [ln.strip() for ln in (DUEL_DIR / "Forge_of_the_Molten_One.txt").read_text().splitlines() if ln.strip()]
    ri = next(i for i, ln in enumerate(rl) if ln.startswith("Level Effect")) + 6
    red_tbl: dict[int, dict[str, float]] = {}
    while ri + 3 < len(rl):
        if not rl[ri].isdigit():
            ri += 1
            continue
        lv = int(rl[ri])
        if lv < 1 or lv > 40:
            break
        if ri + 4 < len(rl) and rl[ri + 2].replace(".", "", 1).isdigit() and rl[ri + 3].endswith("%"):
            red_tbl[lv] = {
                "mana": float(rl[ri + 2]),
                "flare_pct": float(rl[ri + 3].rstrip("%")),
                "eruption_pct": float(rl[ri + 4].rstrip("%")),
            }
            ri += 5
        elif rl[ri + 1].replace(".", "", 1).isdigit() and rl[ri + 2].endswith("%"):
            red_tbl[lv] = {
                "mana": float(rl[ri + 1]),
                "flare_pct": float(rl[ri + 2].rstrip("%")),
                "eruption_pct": float(rl[ri + 3].rstrip("%")),
            }
            ri += 4
        else:
            break
    # 2. Brinerot: Level | Requires Level | BrinerotLivingLightningZapPlayer | BrinerotArcingLightningPlayer
    bl = [ln.strip() for ln in (DUEL_DIR / "Conduit_of_the_Stormy_Seas.txt").read_text().splitlines() if ln.strip()]
    bi = next(i for i, ln in enumerate(bl) if ln.startswith("Level Effect")) + 5
    bri_tbl: dict[int, dict[str, float]] = {}
    while bi + 2 < len(bl):
        if not bl[bi].isdigit():
            bi += 1
            continue
        lv = int(bl[bi])
        if lv < 1 or lv > 40:
            break
        if bi + 3 < len(bl) and bl[bi + 2].endswith("%") and bl[bi + 3].endswith("%"):
            bri_tbl[lv] = {
                "bolt_pct": float(bl[bi + 2].rstrip("%")),
                "arc_pct": float(bl[bi + 3].rstrip("%")),
            }
            bi += 4
        elif bl[bi + 1].endswith("%") and bl[bi + 2].endswith("%"):
            bri_tbl[lv] = {
                "bolt_pct": float(bl[bi + 1].rstrip("%")),
                "arc_pct": float(bl[bi + 2].rstrip("%")),
            }
            bi += 3
        else:
            break
    # 3. Mutewind: Level | Requires Level | MutewindTempestSnowballPlayer
    ml = [ln.strip() for ln in (DUEL_DIR / "Tempest_of_the_Snowy_Peaks.txt").read_text().splitlines() if ln.strip()]
    mi = next(i for i, ln in enumerate(ml) if ln.startswith("Level Effect")) + 4
    mut_tbl: dict[int, float] = {}
    while mi + 1 < len(ml):
        if not ml[mi].isdigit():
            mi += 1
            continue
        lv = int(ml[mi])
        if lv < 1 or lv > 40:
            break
        if mi + 2 < len(ml) and ml[mi + 2].endswith("%"):
            mut_tbl[lv] = float(ml[mi + 2].rstrip("%"))
            mi += 3
        elif ml[mi + 1].endswith("%"):
            mut_tbl[lv] = float(ml[mi + 1].rstrip("%"))
            mi += 2
        else:
            break
    assert 20 in red_tbl and 20 in bri_tbl and 20 in mut_tbl, (
        f"Warband parse fail: red={20 in red_tbl}, bri={20 in bri_tbl}, mut={20 in mut_tbl}"
    )
    return red_tbl, bri_tbl, mut_tbl


WC_FULL = parse_worldcutter_full()
CYC_FULL = parse_cyclone_full()
SANDBLAST_TBL = parse_sandblast_table()
SEETHING_TBL = parse_seething_metal_table()
RAIN_OF_STEEL_FULL = parse_rain_of_steel_table()
BLADE_PLUNGE_FULL = parse_blade_plunge_table()
FANGS_OF_AGNAR_FULL = parse_fangs_of_agnar_table()
WARBAND_REDBLADE_TBL, WARBAND_BRINEROT_TBL, WARBAND_MUTEWIND_TBL = parse_warband_tables()
SAND_SCOUR_MANA, SAND_SCOUR_ATK_PCT, SAND_SCOUR_DISK_PCT = parse_sand_scour_tables()
# Exact Priority-1 GGPK `act_str.lua:24296-24340:EngagePlayer` base Mana cost by skill level (Lv1–40).
ENGAGE_MANA_BY_LV: dict[int, float] = {
    1: 10.0,
    2: 11.0,
    3: 13.0,
    4: 15.0,
    5: 17.0,
    6: 19.0,
    7: 21.0,
    8: 24.0,
    9: 26.0,
    10: 29.0,
    11: 32.0,
    12: 35.0,
    13: 38.0,
    14: 42.0,
    15: 46.0,
    16: 50.0,
    17: 54.0,
    18: 59.0,
    19: 63.0,
    20: 69.0,
    21: 74.0,
    22: 80.0,
    23: 86.0,
    24: 93.0,
    25: 99.0,
    26: 107.0,
    27: 115.0,
    28: 123.0,
    29: 132.0,
    30: 141.0,
    31: 151.0,
    32: 161.0,
    33: 172.0,
    34: 184.0,
    35: 196.0,
    36: 209.0,
    37: 223.0,
    38: 237.0,
    39: 253.0,
    40: 269.0,
}


def parse_engage_damage_tables() -> tuple[dict[int, float], dict[int, float]]:
    """Parse exact Priority-1 Engage strike & explosion Attack Damage % by level (Lv1-40) from Engage.txt."""
    lines = [ln.strip() for ln in (DUEL_DIR / "Engage.txt").read_text().splitlines() if ln.strip()]
    idx = next(i for i, ln in enumerate(lines) if ln.startswith("Level Effect"))
    strike: dict[int, float] = {}
    expl: dict[int, float] = {}
    i = idx + 1
    while i < len(lines) and lines[i] != "1":
        i += 1
    while i + 3 < len(lines):
        if not lines[i].isdigit():
            break
        lv = int(lines[i])
        if lv < 1 or lv > 40:
            break
        if (
            i + 7 < len(lines)
            and lines[i + 5].endswith("%")
            and lines[i + 6].endswith("%")
            and lines[i + 7].endswith("%")
        ):
            strike[lv] = float(lines[i + 5].rstrip("%"))
            expl[lv] = float(lines[i + 7].rstrip("%"))
            i += 8
        elif (
            i + 4 < len(lines)
            and lines[i + 2].endswith("%")
            and lines[i + 3].endswith("%")
            and lines[i + 4].endswith("%")
        ):
            strike[lv] = float(lines[i + 2].rstrip("%"))
            expl[lv] = float(lines[i + 4].rstrip("%"))
            i += 5
        else:
            break
    assert 1 in strike and 20 in strike and 40 in strike, f"Engage parse fail: {sorted(strike)}"
    return strike, expl


ENGAGE_STRIKE_PCT, ENGAGE_EXPL_PCT = parse_engage_damage_tables()
BLOODIED_BLADE_MANA, BLOODIED_BLADE_STRIKE_PCT, BLOODIED_BLADE_EXPL_PCT = parse_bloodied_blade_tables()
GLADIATORS_PROWESS_MANA = parse_gladiators_prowess_mana()
ICRY_TBL = v2sim.ICRY_TBL

DEFAULT_SEETHING_SUPPORTS: tuple[str, ...] = (
    "Multishot II",
    "Cooldown Recovery II",
    "Brutality II",
    "Heft",
    "Pinpoint Critical",
)
DEFAULT_RAIN_OF_STEEL_SUPPORTS: tuple[str, ...] = (
    "Brutality II",
    "Magnified Area II",
    "Close Combat II",
    "Heft",
    "Pinpoint Critical",
)
DEFAULT_BLADE_PLUNGE_SUPPORTS: tuple[str, ...] = (
    "Brutality II",
    "Magnified Area II",
    "Close Combat II",
    "Heavy Swing",
    "Rapid Attacks II",
)
DEFAULT_FANGS_OF_AGNAR_SUPPORTS: tuple[str, ...] = (
    "Elemental Armament II",
    "Close Combat II",
    "Magnified Area II",
    "Heavy Swing",
    "Rapid Attacks II",
)
DEFAULT_SLICING_WINDS_SUPPORTS: tuple[str, ...] = (
    "Brutality II",
    "Prolonged Duration II",
    "Heft",
    "Execute II",
)

# Complete Priority-1 PoE2 1.0 audit of ALL remaining Sword-exclusive skills (GGPK `Data/Skills/act_str.lua`, `other.lua`,
# `Data/Gems.lua`, and `data/poe2db_1.0/*.txt`), recorded in `search_evidence.unmodeled_sword_skills_audit`.
UNMODELED_SWORD_SKILLS_AUDIT: dict[str, dict[str, object]] = {
    "Seething Metal": {
        "source": "data/poe2db_1.0/Seething_Metal.txt; act_str.lua:SeethingMetalReservationPlayer/SeethingMetalProjectilePlayer",
        "weapon_req": "1H/2H Sword",
        "cost": "30 Spirit (persistent), 0 Mana",
        "lv20_stats": "327% AD Projectile/Area (NOT Melee); 9+2(20Q)=11 max floating swords; liquefies 1 Buried Blade / 2.0s (scales with CDR, +30% CDR at 20Q); +1 proj -> 50% Surpassing chance for extra sword (Multishot II = 2x swords @ 0.75x = 1.50x net)",
        "modeled_and_searched": True,
        "verdict": "Modeled honestly in engine.py & searched competitively in Mid/Late/Chase. Requires an active Buried Blade generator (Blade Eruption support / Blade Plunge / Rain of Steel / Fangs of Agnar + Blackguard) AND Ready Stance firing; 0 DPS & 0 flashy credit without both.",
    },
    "Rain of Steel": {
        "source": "data/poe2db_1.0/Rain_of_Steel.txt; act_str.lua:RainOfSteelPlayer",
        "weapon_req": "1H/2H Sword",
        "cost": "73 Mana + 40 Glory (200% MP on Heavy Stun + Knight Lead the Crusade passive Glory)",
        "lv20_stats": "362% AD, 50% base AS (-50%), 15+4(20Q)=19 projectiles across 9m x 3m storm triggering Buried Blades (78% AD eruption, limit 15)",
        "modeled_and_searched": True,
        "verdict": "Modeled honestly in engine.py as both supplemental Glory burst/Buried Blade feeder (`use_rain_of_steel`) and standalone `clear_skill_mode='rain_of_steel'`. Glory-gated cadence makes standalone clear slower than Cyclone, while supplemental RoS feeds Seething Metal.",
    },
    "Blade Plunge": {
        "source": "data/poe2db_1.0/Blade_Plunge.txt; act_str.lua:BladePlungePlayer",
        "weapon_req": "2H Sword",
        "cost": "53.45 Mana/s (channelled)",
        "lv20_stats": "94% AD plunge, 90% AS, 3+1(20Q)=4 fissures triggering Buried Blades (78% AD) + primed explosions (120% x 2.5 = 300% AD, 1.8m radius) + Blood Ground (536.9 Phys/s) / Sand Disks (43% AD/0.15s)",
        "modeled_and_searched": True,
        "verdict": "Modeled honestly in engine.py & searched competitively (`clear_skill_mode='blade_plunge'`, incl. + Seething Metal). Stationary 2-attack primed channel imposes heavy clear movement penalty vs moving Cyclone.",
    },
    "Fangs of Agnar": {
        "source": "data/poe2db_1.0/Fangs_of_Agnar.txt; data/poe2db_1.0/Agnar.txt; act_str.lua:FangsOfAgnarDividePlayer",
        "weapon_req": "2H Sword (Unique `Agnar` granted skill, Lv15-18 by ilvl)",
        "cost": "0 Mana (item-granted), 0 Spirit",
        "lv20_stats": "Slam 612% AD (Lv17=492%, Lv18=528%, 70% Phys->Cold, 5m) + 2x Swings 234% (50% Cold) + Ice Crystal explosions 102% (100% Cold, 5m); Agnar adds (2-4) to (5-7) Cold/char_lv + (5-8)% base Crit + 50% Cold Pen vs Frozen + Cold Life Leech",
        "modeled_and_searched": True,
        "verdict": "Modeled honestly in engine.py & items.py & searched competitively both as WS1 Agnar clear + WS2 Rare Greatsword Worldcutter AND full Agnar Cold + Rakiata's Flow (+ Mutewind).",
    },
    "Arctic Cyclone": {
        "source": "data/poe2db_1.0/Two_Hand_Swords.txt:57-65; Gems.lua:SkillGemArcticCyclone (Tier=0); act_str.lua:ArcticCyclonePlayer",
        "weapon_req": "2H Sword (Unique `Shiversting` Bastard Sword ONLY, Req Lv5)",
        "cost": "0 Mana (item-granted Level 2 on Shiversting)",
        "lv20_stats": "56% AD, 330% AS (attackSpeedMultiplier=230) — identical scaling to normal Cyclone, locked to Lv5 Shiversting (12-22 base Phys + 15-20 to 30-40 Cold = ~70 weapon DPS vs 1000+ DPS endgame rare Greatsword; Legacy of Shiversting rune grants Cannot be Frozen / bonded 20% Extra Cold, NOT Arctic Cyclone)",
        "modeled_and_searched": False,
        "verdict": "Strictly dominated in endgame by regular Cyclone on rare 2H Greatsword (>10x weapon DPS, identical 56% AD / 330% AS skill curve).",
    },
    "Gladiator's Prowess": {
        "source": "data/poe2db_1.0/Gladiators_Prowess.txt; act_str.lua:GladiatorsProwessPlayer (`SkillType.DualWieldOnly`)",
        "weapon_req": "Dual Swords ONLY (`DualWieldOnly` — illegal on single 2H Sword; legal only on DW 1H or Giant's Blood DW 2H)",
        "cost": "62 Mana @Lv20 (+ 1 Frenzy Charge to enter Blood + Sand Stance simultaneously)",
        "lv20_stats": "156% AD Strike + 245% AD Blood Explosion + Sand Disks; consumes 1 Frenzy Charge to enter BOTH Blood and Sand Stance in 1 cast",
        "modeled_and_searched": True,
        "verdict": "Illegal on single 2H Sword (`DualWieldOnly`). Modeled honestly for Giant's Blood DW 2H builds (`use_gladiators_prowess`), saving 1 stance cast & 1 Frenzy Charge per dual-stance setup vs Bloodied Blade + Sand Scour, but Giant's Blood 3x attribute tax & DW 2H penalties still trail single 2H Greatsword.",
    },
    "Eviscerate": {
        "source": "data/poe2db_1.0/Eviscerate.txt; act_str.lua:EvisceratePlayer",
        "weapon_req": "1H/2H Sword",
        "cost": "85 Mana + >=1 Frenzy Charge (`cannot_gain_frenzy_charges_during_skill`)",
        "lv20_stats": "265% AD, 140% AS + 480% more AS flickering (50ms cap = 20/s), 3+1(20Q)=4 Strikes/Frenzy, 6m-12m zone",
        "modeled_and_searched": True,
        "verdict": "Fully modeled & searched competitively (`clear_skill_mode='eviscerate'`) with strict pack-to-pack Frenzy Charge sustain.",
    },
    "Infernal Step": {
        "source": "data/poe2db_1.0/Infernal_Step.txt; Oros_Sacrifice.txt; other.lua:InfernalStepPlayer",
        "weapon_req": "2H Sword (Unique `Oro's Sacrifice` granted Lv13, 0 Phys Damage)",
        "cost": "0 Mana + 400 raw Fire self-damage per Sacrificial Flame (1,200 raw @3 stacks)",
        "lv20_stats": "Lv13: 149% AD, 49% base AS (-51%), 2+3*3=11 teleport Strikes @ 0.49*2.13=1.044x AS, +45% more dmg, +36% Extra Fire",
        "modeled_and_searched": True,
        "verdict": "Fully modeled & searched competitively (`clear_skill_mode='infernal_step'`) via WS1 Oro's Sacrifice + Vaal Artefacts Fire Leech sustain.",
    },
    "Blade Conduit": {
        "source": "data/poe2db_1.0/Blade_Conduit.txt; act_str.lua:BladeConduitPlayer",
        "weapon_req": "1H/2H Sword",
        "cost": "124 Mana @Lv20 (48 @Lv9), 6.00s CD",
        "lv20_stats": "374% AD, 65% AS, 100% Phys->Lightning Nova, 3m Shocked Ground for 4.0s",
        "modeled_and_searched": True,
        "verdict": "Already modeled (`use_blade_conduit`); strictly dominated as a Shocked Ground source by Berek's Grip (permanent 100% moving uptime, 0 casts, 0 downtime).",
    },
    "Echoing Strikes": {
        "source": "data/poe2db_1.0/Echoing_Strikes.txt; act_str.lua:EchoingStrikesPlayer",
        "weapon_req": "1H/2H Sword",
        "cost": "78 Mana + all Frenzy Charges, 9.00s CD, 0.80s cast",
        "lv20_stats": "Empowers next Strike with 1+N afterimages (cannot repeat conditional/Combo Finisher II Worldcutter); competes with Stance Frenzy budget",
        "modeled_and_searched": True,
        "verdict": "Already modeled & searched (`use_echoing_strikes`).",
    },
    "Haemorrhage": {
        "source": "data/poe2db_1.0/Haemorrhage.txt; act_str.lua:HaemorrhagePlayer",
        "weapon_req": "1H/2H Sword",
        "cost": "30 Mana",
        "lv20_stats": "81% AD @125% AS (101% AD*AS), ruptures Bleeding equal to 200% of Phys hit dealt; 3-hit combo or Ready Stance skip",
        "modeled_and_searched": False,
        "verdict": "Strictly dominated: 81% AD * 1.25 AS = 101% base/s vs Cyclone's 56% * 3.30 = 185% base/s while moving 360 deg (1.83x higher + moving AoE) and Worldcutter's 1600%+ charged boss hit.",
    },
    "Perforate": {
        "source": "data/poe2db_1.0/Perforate.txt; act_str.lua:PerforatePlayer",
        "weapon_req": "1H/2H Sword",
        "cost": "29 Mana",
        "lv20_stats": "140% AD @130% AS (182% AD*AS) stationary 3-stab combo; Ready Stance skips to drill + Blood Nova/Sand Disks",
        "modeled_and_searched": False,
        "verdict": "Strictly dominated on clear by moving 360-deg Cyclone (185% AD*AS + full mobility + Blood Waves + Berek's Grip Shocked Ground) and on boss by Worldcutter.",
    },
    "Skewer": {
        "source": "data/poe2db_1.0/Skewer.txt; act_str.lua:SkewerPlayer",
        "weapon_req": "1H/2H Sword",
        "cost": "121 Mana",
        "lv20_stats": "281% AD @70% AS (197% AD*AS), inflicts Weakness (8% / 16% if Heavy Stunned), then applies Immune to Weakness until next Heavy Stun",
        "modeled_and_searched": False,
        "verdict": "Strictly dominated as primary DPS/clear (121 Mana, 70% AS single-target dash; Weakness immunity locks it to 1 debuff per Heavy Stun).",
    },
    "Earthrend": {
        "source": "data/poe2db_1.0/Earthrend.txt; act_str.lua:EarthrendPlayer",
        "weapon_req": "1H/2H Sword",
        "cost": "34 Mana",
        "lv20_stats": "94% AD fissure @110% AS (-70% MS while performing) + 78% AD Buried Blade at terminus (series from Ready Stance)",
        "modeled_and_searched": False,
        "verdict": "Strictly dominated by Blade Plunge (4 Buried Blades + 300% AD primed explosions + Blood Ground/Sand Disks) and Cyclone + Blade Eruption support for Buried Blade supply.",
    },
    "Engage": {
        "source": "data/poe2db_1.0/Engage.txt; act_str.lua:EngagePlayer",
        "weapon_req": "1H/2H Sword",
        "cost": "69 Mana",
        "lv20_stats": "187% AD stab (367% AD explosion + Frenzy ONLY when consuming Parried debuff)",
        "modeled_and_searched": False,
        "verdict": "Strictly dominated on non-Parry 2H builds (requires active Parry debuff to trigger explosion or Frenzy).",
    },
    "Charged Slash": {
        "source": "data/poe2db_1.0/Charged_Slash.txt; act_str.lua:ChargedSlashPlayer",
        "weapon_req": "1H/2H Sword",
        "cost": "33 Mana",
        "lv20_stats": "203% AD @115% AS (60% AS Readied Spin), 75% Phys->Lightning, +325% more Shock chance, charges Buried Blades",
        "modeled_and_searched": False,
        "verdict": "Strictly dominated: 75% Phys->Lightning breaks pure Phys Bleed/Impale/Life Leech while Berek's Grip already grants Cyclone +50% Extra Lightning + permanent Shock while moving.",
    },
}

# Priority-1 GGPK / PoE2DB 1.0 Blade Conduit table (`data/poe2db_1.0/Blade_Conduit.txt:90-173`, `act_str.lua:22061-22072`):
# Requires 1H or 2H Sword; 6.00s CD, 65% base AS, 100% Phys->Lightning, unconditional 3m Shocked Ground (4.0s base).
BLADE_CONDUIT_FULL: dict[int, dict[str, float]] = {
    9: {"mana": 48.0, "ad_pct": 219.0},
    10: {"mana": 53.0, "ad_pct": 230.0},
    11: {"mana": 58.0, "ad_pct": 241.0},
    12: {"mana": 64.0, "ad_pct": 253.0},
    13: {"mana": 70.0, "ad_pct": 266.0},
    14: {"mana": 76.0, "ad_pct": 279.0},
    15: {"mana": 83.0, "ad_pct": 293.0},
    16: {"mana": 90.0, "ad_pct": 308.0},
    17: {"mana": 98.0, "ad_pct": 323.0},
    18: {"mana": 106.0, "ad_pct": 339.0},
    19: {"mana": 115.0, "ad_pct": 356.0},
    20: {"mana": 124.0, "ad_pct": 374.0},
}

# Priority-1 PoE2DB 1.0 & GGPK `act_int.lua:1309-1335` Blink table (`data/poe2db_1.0/Blink.txt:12-31, 54-105`):
# 60 Spirit, Must be active in both Weapon Sets, 0 Mana, 0.70s cast time.
# Normal qualityStats (20Q): +10% increased Cooldown Recovery Rate (`+2.5m` distance is Gemling-only altQualityStats).
BLINK_FULL: dict[int, dict[str, float]] = {
    8: {"int": 48.0, "cd_s": 4.10, "dist_m": 4.3},
    9: {"int": 57.0, "cd_s": 4.10, "dist_m": 4.4},
    10: {"int": 65.0, "cd_s": 4.00, "dist_m": 4.4},
    11: {"int": 74.0, "cd_s": 4.00, "dist_m": 4.5},
    12: {"int": 82.0, "cd_s": 3.90, "dist_m": 4.5},
    13: {"int": 92.0, "cd_s": 3.90, "dist_m": 4.6},
    14: {"int": 103.0, "cd_s": 3.80, "dist_m": 4.6},
    15: {"int": 113.0, "cd_s": 3.80, "dist_m": 4.7},
    16: {"int": 116.0, "cd_s": 3.70, "dist_m": 4.7},
    17: {"int": 126.0, "cd_s": 3.70, "dist_m": 4.8},
    18: {"int": 137.0, "cd_s": 3.60, "dist_m": 4.8},
    19: {"int": 147.0, "cd_s": 3.60, "dist_m": 4.9},
    20: {"int": 157.0, "cd_s": 3.50, "dist_m": 4.9},
}

# Priority-1 PoE2DB 1.0 Defiance Banner reqs (`data/poe2db_1.0/Defiance_Banner.txt:12-30, 45-57`):
# 30 Spirit (20Q +10% inc Reservation Efficiency -> 27 Spirit), 100 Glory, 10s base duration,
# +30% more Armour and Evasion Rating, +30% increased movement speed. (Equal Str/Dex reqs.)
DEFIANCE_BANNER_ATTR_REQS: dict[int, int] = {
    8: 28,
    9: 32,
    10: 37,
    11: 41,
    12: 46,
    13: 51,
    14: 57,
    15: 62,
    16: 64,
    17: 70,
    18: 75,
    19: 80,
    20: 86,
}

# Priority-1 PoE2DB 1.0 Echoing Strikes table (`data/poe2db_1.0/Echoing_Strikes.txt:44-66, 91-162`):
# Spell, Buff, Sword, Conditional; requires 1H/2H Sword and >= 1 Frenzy Charge; 0.80s cast time.
# Consumes all Frenzy Charges to create 1 + N afterimages in additional locations (`duplicant min action distance +% [30]`).
# 20Q: +20% inc CDR, +10% more damage with Afterimages.
ECHOING_STRIKES_FULL: dict[int, dict[str, float]] = {
    9: {"mana": 39.0, "cd_s": 11.20},
    10: {"mana": 42.0, "cd_s": 11.00},
    11: {"mana": 45.0, "cd_s": 10.80},
    12: {"mana": 48.0, "cd_s": 10.60},
    13: {"mana": 51.0, "cd_s": 10.40},
    14: {"mana": 55.0, "cd_s": 10.20},
    15: {"mana": 58.0, "cd_s": 10.00},
    16: {"mana": 62.0, "cd_s": 9.80},
    17: {"mana": 66.0, "cd_s": 9.60},
    18: {"mana": 69.0, "cd_s": 9.40},
    19: {"mana": 73.0, "cd_s": 9.20},
    20: {"mana": 78.0, "cd_s": 9.00},
}

# Priority-1 PoE2DB 1.0 Shock and Awe table (`data/poe2db_1.0/Shock_and_Awe.txt:44-72, 108-163`):
# Requires 1H/2H Sword; 0.75s cast time; 50 Glory (5 Glory per Shock; +0.1/Shock at 20Q); 10s base dur (+3s at 20Q).
# Charged Bolts triggered on Melee Hit: 0.10s CD (3 charges), 100% Phys->Lightning, +1 proj, Chains 3x, Cannot Shock.
SHOCK_AND_AWE_FULL: dict[int, dict[str, float]] = {
    13: {"mana": 43.0, "ad_pct": 66.0, "l_min": 1.0, "l_max": 28.0},
    14: {"mana": 46.0, "ad_pct": 70.0, "l_min": 2.0, "l_max": 31.0},
    15: {"mana": 49.0, "ad_pct": 73.0, "l_min": 2.0, "l_max": 33.0},
    16: {"mana": 52.0, "ad_pct": 77.0, "l_min": 2.0, "l_max": 36.0},
    17: {"mana": 55.0, "ad_pct": 81.0, "l_min": 2.0, "l_max": 38.0},
    18: {"mana": 58.0, "ad_pct": 85.0, "l_min": 2.0, "l_max": 41.0},
    19: {"mana": 61.0, "ad_pct": 89.0, "l_min": 2.0, "l_max": 44.0},
    20: {"mana": 65.0, "ad_pct": 94.0, "l_min": 2.0, "l_max": 47.0},
}

# Priority-1 Cradle of Blood (`Cradle_of_Blood.txt:30-50`, `Keywords.txt:5678-5685`, `Misc.lua:230`):
# Integer roll (2-5) aligned identically to exported PoB2 XML (`Gains 3 Charges ...`, 300% inc max = 200, 10s Bloodwell).
CRADLE_CHARGES_PER_LIFE_PCT: int = 3
CRADLE_MAX_CHARGES: float = 200.0
CRADLE_DURATION_S: float = 10.0

# Priority-1 GGPK `act_str.lua:43-50` & `Ancestral_Cry.txt:49-56`: Ancestral Cry Mana cost by level (13-20), 8.0s base dur.
ANCESTRAL_CRY_COST_BY_LV: dict[int, float] = {
    13: 29.0,
    14: 31.0,
    15: 33.0,
    16: 35.0,
    17: 37.0,
    18: 39.0,
    19: 41.0,
    20: 44.0,
}

# Priority-1 GGPK `other.lua:42143-42162` & `Sand_of_the_Dunes.txt`: Sand Disk Attack Damage % by level (1-20).
# Triggered ONLY on Heavy Stun, 1 stationary 1.5m disk, 0.15s hit interval, 1.4s base dur, cannot_stun.
SAND_OF_THE_DUNES_AD_PCT: dict[int, float] = {
    1: 20.0,
    2: 22.0,
    3: 24.0,
    4: 26.0,
    5: 28.0,
    6: 30.0,
    7: 33.0,
    8: 34.0,
    9: 36.0,
    10: 38.0,
    11: 39.0,
    12: 41.0,
    13: 43.0,
    14: 45.0,
    15: 47.0,
    16: 49.0,
    17: 51.0,
    18: 53.0,
    19: 56.0,
    20: 58.0,
}

# Priority-1 PoE2DB 1.0 Slicing Winds table (`data/poe2db_1.0/Slicing_Winds.txt:44-68, 101-198`):
# Requires 1H/2H Sword and >= 1 Frenzy Charge; 0.75s cast time; 6s dur per Frenzy consumed (20Q +20% inc dur, 10% keep).
# Shockwave on Sword Attacks: 4m cone, is area damage, attack is not melee override, hits inflict 1 Wind Blades.
SLICING_WINDS_FULL: dict[int, dict[str, float]] = {
    7: {"mana": 27.0, "ad_pct": 40.0, "p_min": 1.0, "p_max": 1.0},
    8: {"mana": 30.0, "ad_pct": 42.0, "p_min": 1.0, "p_max": 1.0},
    9: {"mana": 32.0, "ad_pct": 44.0, "p_min": 1.0, "p_max": 2.0},
    10: {"mana": 35.0, "ad_pct": 46.0, "p_min": 1.0, "p_max": 2.0},
    11: {"mana": 37.0, "ad_pct": 48.0, "p_min": 1.0, "p_max": 2.0},
    12: {"mana": 40.0, "ad_pct": 50.0, "p_min": 1.0, "p_max": 2.0},
    13: {"mana": 43.0, "ad_pct": 52.0, "p_min": 1.0, "p_max": 2.0},
    14: {"mana": 46.0, "ad_pct": 54.0, "p_min": 2.0, "p_max": 2.0},
    15: {"mana": 49.0, "ad_pct": 56.0, "p_min": 2.0, "p_max": 3.0},
    16: {"mana": 52.0, "ad_pct": 58.0, "p_min": 2.0, "p_max": 3.0},
    17: {"mana": 55.0, "ad_pct": 60.0, "p_min": 2.0, "p_max": 3.0},
    18: {"mana": 58.0, "ad_pct": 62.0, "p_min": 2.0, "p_max": 3.0},
    19: {"mana": 61.0, "ad_pct": 64.0, "p_min": 2.0, "p_max": 3.0},
    20: {"mana": 65.0, "ad_pct": 66.0, "p_min": 2.0, "p_max": 4.0},
}

# Priority-1 PoE2DB 1.0 Honourbound Blade Wave of Justice Attack Damage % (`data/poe2db_1.0/Honourbound_Blade.txt:85-144`):
HONOURBOUND_BLADE_PCT: dict[int, float] = {
    1: 80.0,
    2: 88.0,
    3: 97.0,
    4: 106.0,
    5: 114.0,
    6: 122.0,
    7: 131.0,
    8: 139.0,
    9: 146.0,
    10: 153.0,
    11: 161.0,
    12: 169.0,
    13: 177.0,
    14: 186.0,
    15: 196.0,
    16: 205.0,
    17: 216.0,
    18: 226.0,
    19: 238.0,
    20: 250.0,
}

# Priority-1 GGPK `act_str.lua:23023-23060` Blood Rage (`BloodRagePlayer`) Life cost by gem level
# (base cooldown = `round(10.0 - 0.1 * lv, 1)`, e.g. Lv19 = 8.1s / 31 Life, Lv20 = 8.0s / 33 Life).
BLOOD_RAGE_LIFE_BY_LV: dict[int, float] = {
    1: 5.0,
    2: 5.0,
    3: 6.0,
    4: 7.0,
    5: 8.0,
    6: 9.0,
    7: 10.0,
    8: 11.0,
    9: 13.0,
    10: 14.0,
    11: 15.0,
    12: 17.0,
    13: 19.0,
    14: 20.0,
    15: 22.0,
    16: 24.0,
    17: 26.0,
    18: 28.0,
    19: 31.0,
    20: 33.0,
    21: 36.0,
    22: 39.0,
    23: 42.0,
    24: 45.0,
    25: 48.0,
    26: 52.0,
    27: 56.0,
    28: 60.0,
    29: 64.0,
    30: 69.0,
    31: 73.0,
    32: 78.0,
    33: 84.0,
    34: 89.0,
    35: 95.0,
    36: 102.0,
    37: 109.0,
    38: 116.0,
    39: 123.0,
    40: 131.0,
}

# Priority-1 GGPK / PoE2DB 1.0 Rending Dash table (`data/poe2db_1.0/Rending_Dash.txt:236-535`, `act_str.lua`):
# 90% base AS, 9.0m dash range, 1.2m width (+0.4m at normal 20Q; +30% CDR is Gemling alt-quality ONLY!),
# Culling Strike, maintains Ready Stance, grants 1/2/3 Frenzy Charges per Normal&Magic / Rare / Unique enemy killed.
RENDING_DASH_FULL: dict[int, dict[str, float]] = {
    15: {"mana": 61.0, "ad_pct": 159.0, "cd_s": 4.4},
    16: {"mana": 67.0, "ad_pct": 169.0, "cd_s": 4.3},
    17: {"mana": 72.0, "ad_pct": 180.0, "cd_s": 4.3},
    18: {"mana": 79.0, "ad_pct": 191.0, "cd_s": 4.2},
    19: {"mana": 85.0, "ad_pct": 204.0, "cd_s": 4.2},
    20: {"mana": 92.0, "ad_pct": 217.0, "cd_s": 4.1},
    21: {"mana": 99.0, "ad_pct": 232.0, "cd_s": 4.1},
    22: {"mana": 107.0, "ad_pct": 247.0, "cd_s": 4.0},
    23: {"mana": 115.0, "ad_pct": 264.0, "cd_s": 4.0},
    24: {"mana": 124.0, "ad_pct": 281.0, "cd_s": 3.9},
    25: {"mana": 133.0, "ad_pct": 300.0, "cd_s": 3.9},
    26: {"mana": 143.0, "ad_pct": 320.0, "cd_s": 3.8},
    27: {"mana": 153.0, "ad_pct": 341.0, "cd_s": 3.8},
    28: {"mana": 164.0, "ad_pct": 364.0, "cd_s": 3.7},
    29: {"mana": 176.0, "ad_pct": 388.0, "cd_s": 3.7},
    30: {"mana": 189.0, "ad_pct": 414.0, "cd_s": 3.6},
    31: {"mana": 202.0, "ad_pct": 442.0, "cd_s": 3.6},
    32: {"mana": 215.0, "ad_pct": 471.0, "cd_s": 3.6},
    33: {"mana": 230.0, "ad_pct": 503.0, "cd_s": 3.6},
    34: {"mana": 246.0, "ad_pct": 536.0, "cd_s": 3.5},
    35: {"mana": 262.0, "ad_pct": 572.0, "cd_s": 3.5},
    36: {"mana": 280.0, "ad_pct": 610.0, "cd_s": 3.5},
    37: {"mana": 298.0, "ad_pct": 651.0, "cd_s": 3.5},
    38: {"mana": 317.0, "ad_pct": 694.0, "cd_s": 3.4},
    39: {"mana": 338.0, "ad_pct": 740.0, "cd_s": 3.4},
    40: {"mana": 360.0, "ad_pct": 789.0, "cd_s": 3.4},
}


@functools.lru_cache(maxsize=12)
def duelist_passive_nodes(asc_nodes: tuple[str, ...]) -> dict[str, dict]:
    # Keep the allocation IDs, but apply Duelist overridePairs before scoring
    # (tree-1.0.0.json:194-217,176239-176301). E.g. 59915 grants attack damage.
    return TreeGraph("Duelist", ascendancy_id="Duelist1", asc_nodes=asc_nodes, roots=["50986"]).eff_nodes


def parse_v3_passive_stats(
    node_ids: Sequence[str],
    eff_nodes: dict[str, dict],
    anoint_node: str | None = None,
    hulking_form: bool = False,
    is_dw: bool = False,
) -> tuple[dict[str, float], list[str]]:
    """Thin delegate to `sim_base.parse_passive_stats` (backed by `core.tree_parser`)."""
    return v2sim.parse_passive_stats(
        node_ids,
        eff_nodes,
        anoint_node=anoint_node,
        hulking_form=hulking_form,
        is_dw=is_dw,
    )


# ---------------------------------------------------------------------------
# Master at Arms Blueprint & Ascendancy Verification
# ---------------------------------------------------------------------------


@dataclass
class V3Blueprint:
    key: str
    short_name: str
    title: str
    class_name: str
    asc_name: str
    asc_id: str
    asc_start: str
    asc_nodes: list[str]
    asc_choices: dict[str, str]
    archetype: str
    weapon_mode: str
    armor_mode: str
    use_hinekora: bool
    heralds: list[str]
    use_seething_metal: bool
    use_sandblast: bool
    use_icry: bool
    stance_mode: str
    boss_lockdown: str
    flashy_effects: list[str]
    flashy_score: float
    anoint_node: str
    anoint_name: str
    extra_passive_pts: int = 0
    hulking_form: bool = False
    stone_skin: bool = False
    asc_more_life: float = 0.0
    asc_flat_life: float = 0.0
    karui_phys_pct: float = 0.0
    use_malice_impale: bool = False
    use_her_decl: bool = False
    v7_maa_supports: bool = False
    boss_all_ws2: bool = False
    cc2_dist_m: float = 1.25
    chase_use_atalui: bool = False
    karui_lesson: str = "kaom"  # "kaom" (+30% global AR/EV/ES) | "rakiata" (full 3-part) | "none"
    vaal_fire_leech: bool = False
    lucky_phys: bool = False
    weapon_attr_red_pct: float = 0.0
    bleed_chance_pct: float = 0.0
    armour_break_phys_pct: float = 0.0
    enemy_fully_broken_armour: bool = False
    use_laviangas: bool = False
    use_cannibalism: bool = False
    wc_supports: tuple[str, ...] | None = None
    sb_supports: tuple[str, ...] | None = None
    bb_supports: tuple[str, ...] | None = None
    ss_supports: tuple[str, ...] | None = None
    wb_supports: tuple[str, ...] | None = None
    cyc_supports: tuple[str, ...] | None = None
    icry_supports: tuple[str, ...] | None = None
    rd_supports: tuple[str, ...] | None = None
    berserk_supports: tuple[str, ...] = ()
    maim_on_herald: bool = False
    clear_cyclone_ws1: bool = False
    spirit_preset: str | None = None
    defensive_style: str = "bait_and_switch"  # "bait_and_switch" | "restraint" | "abundance"
    formative_years: str = "pit_fighter"  # "pit_fighter" | "blackguard" | "slumborn"
    gear_profile: str = "incumbent"
    use_bloodied_blade: bool = True
    use_sand_scour: bool = True
    use_smark: bool = True
    use_blade_conduit: bool = False
    bc_supports: tuple[str, ...] | None = None
    bc_level: int = 9
    bc_quality: int = 0
    smark_supports: tuple[str, ...] | None = None
    # Map stance & charge routing (strictly earned charges, ZERO free charges!):
    # Default "none" preserves pure 1-button mapping & backward replay of prior baselines;
    # set map_stance_mode="blood"|"sand"|"auto" and map_charge_route="smark_rd"|"smark"|"rd_kill"|"combat_frenzy"|"auto"
    # to enter Blood or Sand stance before spinning on maps.
    map_stance_mode: str = "none"
    map_charge_route: str = "none"
    giants_blood: bool = False
    knight_standard: str = "none"  # "none" | "kalguuran" | "ezomyte" | "karui" | "maraketh" | "vaal"
    knight_crusade_mode: str = "boss_dmg"  # "boss_dmg" (48839) | "surrounded_dmg" (996)
    squire_skills: tuple[str, ...] = ()  # Socketed skills in Summon Squire Meta gem (`Summon_Squire.txt:44-69`)
    sacrificial_flame_stacks: float = 0.0  # Oro's Sacrifice stacks (0 unless Infernal Step generates them)
    # Optional flashy / mobility / defensive skills (all verified against data/poe2db_1.0/*.txt)
    use_blink: bool = False
    use_defiance_banner: bool = False
    use_echoing_strikes: bool = False
    use_shock_and_awe: bool = False
    use_slicing_winds: bool = False
    use_blood_rage: bool = False  # `act_str.lua:23009` BloodRagePlayer: UsableWhileMoving, 0 Spirit, Rage -> Frenzy
    blink_supports: tuple[str, ...] | None = None
    defiance_banner_supports: tuple[str, ...] | None = None
    echoing_strikes_supports: tuple[str, ...] | None = None
    shock_and_awe_supports: tuple[str, ...] | None = None
    slicing_winds_supports: tuple[str, ...] | None = None
    blood_rage_supports: tuple[str, ...] | None = None
    # Open Late/Chase clearing mode ("cyclone" | "eviscerate" | "infernal_step" | "blade_plunge" | "rain_of_steel" | "fangs_of_agnar")
    clear_skill_mode: str = "cyclone"
    eviscerate_supports: tuple[str, ...] | None = None
    infernal_step_supports: tuple[str, ...] | None = None
    seething_supports: tuple[str, ...] | None = None
    use_rain_of_steel: bool = False
    rain_of_steel_supports: tuple[str, ...] | None = None
    blade_plunge_supports: tuple[str, ...] | None = None
    fangs_of_agnar_supports: tuple[str, ...] | None = None
    use_gladiators_prowess: bool = (
        False  # DualWieldOnly (`act_str.lua:GladiatorsProwessPlayer`): 1 Frenzy -> Blood+Sand Stance
    )
    chariot_supports: tuple[str, ...] | None = (
        None  # Knight `Liberator's Chariot` supports (incl. `Daresso's Passion` 50% less Glory!)
    )
    use_ws3_greentusk: bool = (
        False  # MAA `Manifold Master` (`50042`) Set III Dual `Greentusk` + `Engage` (3 Frenzy + Parried)
    )
    engage_supports: tuple[str, ...] | None = None
    use_rending_dash: bool = True  # Set False when WS3 Greentusk `Engage` replaces `Rending Dash` within 9 gem slots
    ws3_swap_overhead_s: float = (
        0.25  # Deterministic Set III <-> Set II weapon swap overhead in seconds (used by WS3 Greentusk + Engage)
    )
    ws1_sword_base: str = ""  # Optional WS1 2H Sword swap (e.g. "Oro's Sacrifice", "Agnar")
    use_cradle_of_blood: bool = False  # Blood Magic Mana Flask (`Cradle_of_Blood.txt`: Bloodwell Extra Phys)
    use_ancestral_cry: bool = False  # `AncestralCryPlayer`: Volcanic Steps + Volcanic Eruption
    ancestral_cry_supports: tuple[str, ...] | None = None
    use_blasphemy: bool = (
        False  # `Blasphemy`: auto-curse aura (60 Spirit/curse; requires legal socketed Curse + >=48 INT)
    )
    blasphemy_curse: str = ""  # Socketed Curse skill for Blasphemy ("Vulnerability" | "Elemental Weakness")
    use_coc_comet: bool = False  # Chase `Absent Amulet`: 0-Spirit Cast on Critical + Comet
    warband_choice: str = "none"  # MAA `Lessons in War` (635): "none" | "redblade" | "brinerot" | "mutewind"


GIANTS_BLOOD_NODE = "32349"
MAA_ASC_ROOT = "62386"
KNIGHT_ASC_ROOT = "39383"
KNIGHT_ASC_NODES: frozenset[str] = frozenset(
    {
        "39383",
        "36189",
        "7040",
        "52006",
        "60095",
        "39210",
        "52121",
        "14460",
        "60949",
        "62406",
        "3731",
        "30474",
        "15395",
        "19198",
        "55891",
        "60122",
    }
)
# Summon Squire (`Summon_Squire.txt:50`): restrict strictly to skills actually modeled for Squire automation.
SQUIRE_ALLOWED_SKILLS: frozenset[str] = frozenset(
    {
        "Infernal Cry",
        "Sniper's Mark",
    }
)


def resolve_duelist_asc_meta(
    asc_nodes: Sequence[str] | None = None,
    meta: Mapping[str, object] | None = None,
) -> tuple[str, str, int, str]:
    """Return `(asc_id, ascend_class_name, ascend_class_id, asc_start_node)` for Duelist (`MAA` vs `Knight`)."""
    m = meta or {}
    nodes = [str(n) for n in (asc_nodes if asc_nodes is not None else (m.get("asc_nodes") or ()))]  # type: ignore[union-attr]
    if str(m.get("asc_id") or "") == "Duelist2" or any(n in KNIGHT_ASC_NODES for n in nodes):
        return "Duelist2", "Knight", 2, KNIGHT_ASC_ROOT
    return "Duelist1", "Master at Arms", 1, MAA_ASC_ROOT


def compute_asc_extra_passive_pts(asc_nodes: Sequence[str] | None, asc_id: str = "Duelist1") -> int:
    """Derive bonus passive skill points strictly from allocated ascendancy nodes (e.g., MAA `34463`)."""
    if not asc_nodes:
        return 0
    total = 0
    for raw_n in asc_nodes:
        nid = str(raw_n)
        node = RAW_NODES.get(nid)
        if not node:
            continue
        for st in node.get("stats") or ():
            m_pt = re.search(r"Grants\s+(\d+)\s+Passive\s+Skill\s+Points?", str(st))
            if m_pt:
                total += int(m_pt.group(1))
    return total


def get_v3_blueprints() -> list[V3Blueprint]:
    return [
        V3Blueprint(
            key="master_at_arms_blood_sand_sword",
            short_name="Master at Arms Sword",
            title="Master at Arms — Crit Blood & Sand Worldcutter, Blood-Wave Cyclone & Herald of Blood",
            class_name="Duelist",
            asc_name="Master at Arms",
            asc_id="Duelist1",
            asc_start="62386",
            asc_nodes=[
                "34463",
                "50042",
                "49122",
                "8478",
                "32805",
                "45394",
                "30726",
                "1276",
                "57008",
                "27144",
                "34566",
                "49874",
            ],
            asc_choices={
                "Manifold Master (50042)": (
                    "Weapon-Locked Set I (Clear): Pinpoint (49122: -20% Move Penalty, +20% CDR) / Ruin (32805: +1 Glory/kill) + Set I clear passives; "
                    "Set II (Boss): Malice (8478: Empowered Hits Impale) + Set II bossing passives"
                ),
                "Formative Years (30726)": "Blood of the Arena (49529) — Physical Hits cause Blood Loss + Leech",
                "Defensive Styles (57008)": "Deflect First Hit Every 4s -> Frenzy Charge (25284)",
                "Traditions of Combat (34566)": "Karui Artefacts (49874) — +200 Life + 15% Life Cost as Added Phys",
            },
            archetype="worldcutter",
            weapon_mode="crit_2h",
            armor_mode="armour_bp",
            use_hinekora=True,
            heralds=["Herald of Blood"],
            use_seething_metal=False,
            use_sandblast=True,
            use_icry=True,
            stance_mode="sand_wc_blood_cyc",
            boss_lockdown="Heavy Stun (Sand Scour Crushing Blow) + Automatic Periodic Deflect",
            flashy_effects=[],
            flashy_score=0.0,
            anoint_node="6544",
            anoint_name="Burning Strikes",
            extra_passive_pts=1,
            asc_flat_life=200.0,
            karui_phys_pct=15.0,
            lucky_phys=False,
            weapon_attr_red_pct=20.0,
        ),
    ]


@functools.lru_cache(maxsize=64)
def _verify_asc_nodes_cached(
    bp_key: str, asc_id: str, asc_start: str, asc_nodes_t: tuple[str, ...]
) -> tuple[tuple[str, float], ...]:
    asc_all = {nid for nid, n in RAW_NODES.items() if n.get("ascendancyId") == asc_id}
    adj: dict[str, set[str]] = {nid: set() for nid in asc_all}
    for nid in asc_all:
        n = RAW_NODES[nid]
        for nb in list(n.get("out", [])) + list(n.get("in", [])):
            ns = str(nb)
            if ns in asc_all:
                adj[nid].add(ns)
                adj[ns].add(nid)
    chosen = set(asc_nodes_t)
    free_ch = (
        {"13437", "8478", "32805", "49122", "18262", "18378", "46444", "49874", "1718", "37"}
        if asc_id == "Duelist1"
        else set()
    )
    paid = [x for x in asc_nodes_t if x not in free_ch]
    assert len(paid) == 8, f"{bp_key}: expected 8 paid asc nodes, got {len(paid)} ({list(asc_nodes_t)})"
    seen = {asc_start}
    q = [asc_start]
    while q:
        u = q.pop(0)
        for v in sorted(adj[u], key=int):
            if v in chosen and v not in seen:
                seen.add(v)
                q.append(v)
    assert seen == (chosen | {asc_start}), f"{bp_key}: disconnected asc {(chosen | {asc_start}) - seen}"

    small = {
        "inc_attack": 0.0,
        "inc_armour": 0.0,
        "inc_evasion": 0.0,
        "inc_es": 0.0,
        "inc_cold": 0.0,
        "inc_ele": 0.0,
        "inc_crit": 0.0,
        "inc_crit_dmg": 0.0,
        "inc_skill_speed": 0.0,
        "inc_spirit": 0.0,
        "inc_armour_break": 0.0,
        "inc_acc": 0.0,
        "inc_life_leeched": 0.0,
        "warcry_speed": 0.0,
        "inc_cdr": 0.0,
        "glory_per_2s": 0.0,
        "banner_duration_pct": 0.0,
        "banner_aoe_pct": 0.0,
        "inc_companion_dmg": 0.0,
        "inc_block": 0.0,
    }
    small_nids = [nid for nid in asc_nodes_t if not RAW_NODES[nid].get("isNotable") and nid not in free_ch]
    if small_nids:
        st_small, _ = parse_v3_passive_stats(small_nids, RAW_NODES)
        for k in small:
            if k in st_small:
                small[k] += float(st_small[k])
    if asc_id == "Duelist2":
        # Verified Priority-1 `tree-1.0.0.json` Knight (`Duelist2`) small-node stats
        # (`60949`/`62406` 1 Glory/2s, `3731` 25% Banner dur, `30474` 15% Banner AoE,
        # `15395` 15% Companion dmg, `19198` 8% Block; `55891`/`60122` 15% AR/EV parsed above).
        for nid in small_nids:
            if nid in ("60949", "62406"):
                small["glory_per_2s"] += 1.0
            elif nid == "3731":
                small["banner_duration_pct"] += 25.0
            elif nid == "30474":
                small["banner_aoe_pct"] += 15.0
            elif nid == "15395":
                small["inc_companion_dmg"] += 15.0
            elif nid == "19198":
                small["inc_block"] += 8.0
    return tuple(small.items())


def verify_asc_nodes(bp: V3Blueprint) -> dict[str, float]:
    return dict(_verify_asc_nodes_cached(bp.key, bp.asc_id, bp.asc_start, tuple(bp.asc_nodes)))


# ---------------------------------------------------------------------------
# Explicit Modeling Assumptions Registries
# ---------------------------------------------------------------------------

MAA_CONDITIONAL_ASSUMPTIONS: dict[str, dict[str, object]] = {
    "finality": {
        "node_id": "51867",
        "name": "Finality",
        "verbatim_stats": ["60% increased Damage with [Hit|Hits] against Enemies that are on [LowLife|Low Life]"],
        "low_life_threshold_pct": 35.0,
        "boss_low_life_hp_share_with_blood_price": 35.0 / 90.0,
        "boss_low_life_hp_share_without_blood_price": 35.0 / 100.0,
        "boss_formula": (
            "Two-phase Boss HP bar combined via harmonic-mean TTK DPS: "
            "DPS_eff = 1 / ((high_hp_share / DPS_high) + (low_hp_share / DPS_low)), "
            "with causal phase crossing at boss_eff_hp - 0.35 * 32M in the discrete-event TTK trace."
        ),
        "clear_uptime": 0.0,
        "rationale": (
            "PoE2 1.0 Low Life is <=35% maximum Life. On Pinnacle bosses Blood Price reserves 10% enemy Life "
            "(leaving 90% playable HP, so 35/90 = 38.89% is Low Life); clear trash dies in 1 hit from full HP."
        ),
    },
    "dispatch_foes": {
        "node_id": "58939",
        "name": "Dispatch Foes",
        "verbatim_stats": [
            "50% increased [CriticalDamageBonus|Critical Damage Bonus] against Enemies that are on [LowLife|Low Life]"
        ],
        "low_life_threshold_pct": 35.0,
        "boss_low_life_hp_share_with_blood_price": 35.0 / 90.0,
        "boss_low_life_hp_share_without_blood_price": 35.0 / 100.0,
        "boss_formula": "Evaluated jointly with Finality in the two-phase harmonic-mean TTK model.",
        "clear_uptime": 0.0,
        "rationale": (
            "Scales Critical Damage Bonus strictly during the <=35% Low Life phase on bosses via harmonic-mean "
            "TTK and contributes 0% to one-shot pack clear."
        ),
    },
    "hale_heart": {
        "node_id": "15374",
        "name": "Hale Heart",
        "verbatim_stats": ["15% increased Life Recovery rate"],
        "formula": (
            "life_recovery_rate_mult = 1 + (tree_inc_life_recovery_rate + gear_inc_life_recovery_rate) / 100; "
            "applied multiplicatively to over-time Life Regen and over-time Life Leech ONLY (instant leech is "
            "split BEFORE recovery_rate_mult in LeechSustainLedger; flat + % Life Regen combined BEFORE "
            "regen_rate_mult and recovery_rate_mult; strictly excluded from Mana)."
        ),
        "applied_streams": ["life_regen", "life_leech"],
        "diagnostic_only_streams": ["life_flask"],
        "unmodeled_streams": ["recoup"],
        "rationale": (
            "PoE2 Life Recovery rate scales over-time Life Regen and over-time Life Leech (instant leech and Mana "
            "recovery are strictly unaffected)."
        ),
    },
    "bloodletting": {
        "node_id": "54990",
        "name": "Bloodletting (+ Bleeding Critical Damage Bonus nodes 57227 / 22864 Tainted Strike)",
        "verbatim_stats": [
            "20% increased Attack Damage against Bleeding Enemies",
            "Bleeding you inflict deals Damage 10% faster",
        ],
        "base_bleed_duration_monsters_s": 8.0,
        "duration_formula": "bleed_dur_s = 8.0 * (1 + inc_bleed_dur / 100) / (1 + bleed_faster_pct / 100)",
        "clear_uptime": 0.0,
        "rationale": (
            "Monsters bleed for 8.0s base (PoE2 1.0). Rolling event-level Bleed uptime is computed causally from "
            "Bloodied Blade, Blood-enhanced Cyclone waves, and explicit Bleed chance; 0% on one-shot clear."
        ),
    },
    "adrenaline_rush": {
        "node_id": "17340",
        "name": "Adrenaline Rush",
        "verbatim_stats": [
            "8% increased Attack Speed if you've Killed Recently",
            "4% increased Movement Speed if you've Killed Recently",
        ],
        "recently_window_s": 4.0,
        "clear_pack_spacing_m": 6.0,
        "boss_uptime": 0.0,
        "clear_uptime_formula": "min(1.0, 4.0 / (6.0 / max(0.5, cyc_spin_mps)))",
        "rationale": (
            "Single-target Pinnacle bosses provide zero on-kill triggers (0.0 boss uptime); mapping pack spacing "
            "at 6m sustains the 4s Recently window on Set I clear."
        ),
    },
    "tireless_impale_joint_state": {
        "name": "Joint (emp_charges, active_casts, cycle_stances, impale_queue) State Tracking (Bounded Tail-Merging in 48-Cycle Runs)",
        "verbatim_stats": [
            "Tireless: Empowered Attacks have 25% chance not to remove an Empowered Attack",
            "Impale: 30% of pre-mitigation Physical Hit Damage stored and extracted on next Hit",
        ],
        "production_max_states": 160,
        "max_states_is_soft_target": True,
        "measured_tail_bias_pct": "<0.02% steady-state DPS vs 4000 states",
        "formula": (
            "Probability distribution over (emp_charges, active_cast_flags, cycle_stance_flags, sorted_impale_queue_tuple) "
            "with soft pruning at max_states=160 (top 128 verbatim + tail-merged expected-queue per bucket, "
            "tracking tail_merged_mass_max_step)."
        ),
        "rationale": (
            "Jointly tracks Tireless charge retention and Impale queue contents without blowing up state space, "
            "reporting tail_merged_mass_max_step for full pruning transparency."
        ),
    },
}


# ---------------------------------------------------------------------------
# Centralized PoE2 1.0 Leech & Chronological Sustain Replay (Lv82 93.16% Leech Res)
# ---------------------------------------------------------------------------


def eval_empowered_leech_rate(
    un_pair: tuple[float, float],
    emp_pair: tuple[float, float],
    scale: float,
    p_emp: float,
    leech_pct_val: float,
    leech_inc_mult: float,
    *,
    monster_level: int = 82,
) -> float:
    """PoE2 1.0 40,000-capped Life/Mana Leech amount via `core.mechanics.leech_hit_amount` (93.16% Lv82 res)."""
    if leech_pct_val <= 1e-9 or scale <= 1e-12:
        return 0.0

    def _single(pair: tuple[float, float]) -> float:
        tot_hit = pair[0] * scale
        phys_hit = pair[1] * scale
        if tot_hit <= 1e-6 or phys_hit <= 1e-6:
            return 0.0
        return M.leech_hit_amount(
            tot_hit,
            phys_hit,
            leech_pct_val / 100.0,
            amount_mult=leech_inc_mult,
            monster_level=monster_level,
        )

    pe = max(0.0, min(1.0, float(p_emp)))
    if pe <= 1e-12:
        return _single(un_pair)
    if pe >= 1.0 - 1e-12:
        return _single(emp_pair)
    return pe * _single(emp_pair) + (1.0 - pe) * _single(un_pair)


def run_wc_resource_sim(
    prof_res: dict,
    pool_max: float,
    reg_ws1_s: float,
    reg_ws2_s: float,
    drain_s: float,
    leech_pct_val: float,
    leech_inc_mult: float,
    *,
    use_ws1_ruin: bool,
    is_maa_early_real: bool,
    cyc_spin_mps: float,
    instant_leech_frac: float = 0.0,
    recovery_rate_mult: float = 1.0,
    monster_level: int = 82,
    on_hit_flat: float = 0.0,
    laviangas_base_mps: float = 0.0,
    flask_recovery_inc_pct: float = 0.0,
    mana_regen_inc_pct: float = 0.0,
    cost_scale: float = 1.0,
    drain_trace: Sequence[tuple[float, float]] | None = None,
    event_cost_override: Sequence[float] | None = None,
    incoming_damage_hits: Sequence[tuple[float, float]] | None = None,
    sevira_blood_nova_cd_s: float = 0.0,
    sevira_trigger_events: frozenset[str] = frozenset({"cyc_hit", "wc_strike"}),
) -> dict:
    """Chronological resource & PoE2 1.0 single-instance Leech replay backed by `core.sustain_combat.LeechSustainLedger`.

    - Uses `core.mechanics.leech_hit_amount` (93.16% Lv82 boss leech resistance).
    - Uses exact per-event resolved capped leechable physical hit damage (`_ev_leech_phys`) when provided by
      the DPS pass (P1-1: unified Sustain & DPS hit outcomes including Combo Finisher II, Sniper's Mark,
      extracted Impale, enemy-life/bleed conditionals, and per-outcome 40,000 leech hit cap!).
    - Splits instant leech BEFORE `recovery_rate_mult` (Hale Heart NEVER multiplies instant leech).
    - Preserves exact expiry splits, full-pool clearing, and unrounded float sustain metrics.
    """
    all_ev = prof_res["_all_events"]
    ev_bm = prof_res.get("_ev_buff_mults", [1.0] * len(all_ev))
    ev_hc = prof_res.get("_ev_hc_mults", [1.0] * len(all_ev))
    ev_hit_p = prof_res.get("_ev_hit_probs")
    if ev_hit_p is None or len(ev_hit_p) != len(all_ev):
        ev_hit_p = [1.0] * len(all_ev)
    ev_leech_phys = prof_res.get("_ev_leech_phys")
    use_unified_leech = ev_leech_phys is not None and len(ev_leech_phys) == len(all_ev)
    use_cost_override = event_cost_override is not None and len(event_cost_override) == len(all_ev)
    tot_time = float(prof_res["_tot_sched_t"])
    cyc_recs = prof_res["_cycle_records"]
    ev_emp = prof_res.get("_ev_emp_probs")
    if ev_emp is None or len(ev_emp) != len(all_ev):
        ev_emp, _, _ = compute_event_emp_probs(
            all_ev,
            cyc_recs,
            int(prof_res.get("_max_emp_charges", 2)),
            float(prof_res.get("_p_tireless_keep", 0.0)),
        )

    cyc_base = prof_res["_cyc_one"]
    cyc_emp_base = prof_res.get("_cyc_one_emp", cyc_base)
    bw_base = prof_res.get("_bw_one", (0.0, 0.0))
    bw_emp_base = prof_res.get("_bw_one_emp", bw_base)
    ss_base = prof_res["_ss_one"]
    ss_emp_base = prof_res.get("_ss_one_emp", ss_base)
    ss_d_base = prof_res.get("_ss_disk_one", (0.0, 0.0))
    ss_d_emp_base = prof_res.get("_ss_disk_one_emp", ss_d_base)
    bb_s_base = prof_res.get("_bb_strike_one", (0.0, 0.0))
    bb_s_emp_base = prof_res.get("_bb_strike_one_emp", bb_s_base)
    bb_e_base = prof_res.get("_bb_expl_one", (0.0, 0.0))
    bb_e_emp_base = prof_res.get("_bb_expl_one_emp", bb_e_base)
    wc_s_emp_base = prof_res["_wc_st_emp"]
    wc_s_un_base = prof_res["_wc_st_un"]
    wc_sn_emp_base = prof_res["_wc_sn_emp"]
    wc_sn_un_base = prof_res["_wc_sn_un"]
    sb_base = prof_res["_sb_one"]
    sb_emp_base = prof_res.get("_sb_one_emp", sb_base)

    inst_f = max(0.0, min(1.0, float(instant_leech_frac)))
    rec_m = max(0.01, float(recovery_rate_mult))
    # Note: reg_ws1_s / reg_ws2_s are already post-recovery_rate_mult totals from caller; divide by rec_m
    # when assigning `ledger.flat_regen_s` so `ledger.regen_per_s()` multiplies back cleanly once!
    ledger = SC.LeechSustainLedger(
        pool_max=max(1.0, float(pool_max)),
        flat_regen_s=reg_ws2_s / rec_m,
        pct_regen_per_s=0.0,
        regen_rate_mult=1.0,
        recovery_rate_mult=rec_m,
        drain_s=float(drain_s),
        leech_pct=float(leech_pct_val) / 100.0,
        leech_amount_mult=float(leech_inc_mult),
        instant_leech_frac=inst_f,
        monster_level=monster_level,
        laviangas_base_mps=laviangas_base_mps,
        flask_recovery_inc_pct=flask_recovery_inc_pct,
        mana_regen_inc_pct=mana_regen_inc_pct,
    )

    # Pre-build WS1 intervals with O(1) monotonic cursor lookup
    ws1_intervals: list[tuple[float, float]] = []
    if use_ws1_ruin:
        for cr in cyc_recs:
            ws1_intervals.append((cr["t_cyc_start"], cr["t_cyc_start"] + cr["wt"]))
            iw = cr.get("icry_win")
            if iw is not None:
                ws1_intervals.append((iw[0], iw[1]))
        ws1_intervals.sort()
        # Merge overlapping intervals so a single monotonic cursor is 100% exact
        if len(ws1_intervals) > 1:
            merged_iv: list[tuple[float, float]] = [ws1_intervals[0]]
            for a, b in ws1_intervals[1:]:
                pa, pb = merged_iv[-1]
                if a <= pb:
                    if b > pb:
                        merged_iv[-1] = (pa, b)
                else:
                    merged_iv.append((a, b))
            ws1_intervals = merged_iv

    n_ws1_iv = len(ws1_intervals)
    ws1_iv_idx = 0

    def _is_ws1_at(t_q: float) -> bool:
        nonlocal ws1_iv_idx
        while ws1_iv_idx < n_ws1_iv and ws1_intervals[ws1_iv_idx][1] < t_q:
            ws1_iv_idx += 1
        return ws1_iv_idx < n_ws1_iv and ws1_intervals[ws1_iv_idx][0] <= t_q

    ws_cut_pts: list[float] = sorted({pt for iv in ws1_intervals for pt in iv})
    drain_pts: list[tuple[float, float]] = list(drain_trace) if drain_trace else []
    n_ws_cuts = len(ws_cut_pts)
    n_drain_pts = len(drain_pts)
    drain_idx = 0
    ws_idx = 0
    tot_reg_gross = 0.0
    peak_inst = 0.0
    t_2m_res = 2.0 / max(0.5, cyc_spin_mps)
    inv_rec_m = 1.0 / rec_m
    reg_ws1_div = reg_ws1_s * inv_rec_m
    reg_ws2_div = reg_ws2_s * inv_rec_m
    leech_pct_frac = leech_pct_val * 0.01
    leech_res_mult = max(1.0 - M.monster_leech_resistance(monster_level), 0.0) * max(leech_inc_mult, 0.0)
    leech_cap_val = M.LEECH_HIT_DAMAGE_CAP
    pool_max_m = ledger.pool_max - 1e-9
    one_m_inst = 1.0 - inst_f
    ledger_adv = ledger.advance_to
    has_leech = leech_pct_val > 1e-9

    def _advance_chronological(t_target: float) -> None:
        nonlocal ws_idx, drain_idx, tot_reg_gross
        t_cur = ledger.now_t
        if t_target <= t_cur + 1e-12:
            return
        t_targ_m = t_target - 1e-12
        while t_cur < t_targ_m:
            t_cur_p = t_cur + 1e-12
            while ws_idx < n_ws_cuts and ws_cut_pts[ws_idx] <= t_cur_p:
                ws_idx += 1
            while drain_idx < n_drain_pts and drain_pts[drain_idx][0] <= t_cur_p:
                ledger.drain_s = drain_pts[drain_idx][1]
                drain_idx += 1
            t_next = t_target
            if ws_idx < n_ws_cuts and ws_cut_pts[ws_idx] < t_next:
                t_next = ws_cut_pts[ws_idx]
            if drain_idx < n_drain_pts and drain_pts[drain_idx][0] < t_next:
                t_next = drain_pts[drain_idx][0]
            if use_ws1_ruin and _is_ws1_at(0.5 * (t_cur + t_next)):
                ledger.flat_regen_s = reg_ws1_div
                tot_reg_gross += (max(0.0, reg_ws1_s)) * (t_next - t_cur)
            else:
                ledger.flat_regen_s = reg_ws2_div
                tot_reg_gross += (max(0.0, reg_ws2_s)) * (t_next - t_cur)
            ledger_adv(t_next)
            t_cur = ledger.now_t

    def _apply_hit(
        ev_t: float,
        un_pair: tuple[float, float],
        emp_pair: tuple[float, float],
        scale: float,
        p_e: float,
        leech_weight: float = 1.0,
        on_hit_weight: float | None = None,
    ) -> None:
        nonlocal peak_inst
        oh_w = leech_weight if on_hit_weight is None else on_hit_weight
        if oh_w > 1e-12 and on_hit_flat > 0.0:
            ledger.on_hit(ev_t, total_hit=0.0, eligible_hit=0.0, on_hit_flat=on_hit_flat * oh_w)
        if not has_leech or leech_weight <= 1e-12 or scale <= 1e-12:
            return
        pe = 0.0 if p_e <= 0.0 else (min(1.0, p_e))
        if pe <= 1e-12:
            th = un_pair[0] * scale
            ph = un_pair[1] * scale
            if th <= 1e-6 or ph <= 1e-6:
                return
            share = 1.0 if ph >= th else (ph / th)
            leechable = (min(th, leech_cap_val)) * share
            raw_amt = leechable * leech_pct_frac * leech_res_mult
        elif pe >= 1.0 - 1e-12:
            th = emp_pair[0] * scale
            ph = emp_pair[1] * scale
            if th <= 1e-6 or ph <= 1e-6:
                return
            share = 1.0 if ph >= th else (ph / th)
            leechable = (min(th, leech_cap_val)) * share
            raw_amt = leechable * leech_pct_frac * leech_res_mult
        else:
            th_e = emp_pair[0] * scale
            ph_e = emp_pair[1] * scale
            if th_e > 1e-6 and ph_e > 1e-6:
                sh_e = 1.0 if ph_e >= th_e else (ph_e / th_e)
                amt_e = (min(th_e, leech_cap_val)) * sh_e * leech_pct_frac * leech_res_mult
            else:
                amt_e = 0.0
            th_u = un_pair[0] * scale
            ph_u = un_pair[1] * scale
            if th_u > 1e-6 and ph_u > 1e-6:
                sh_u = 1.0 if ph_u >= th_u else (ph_u / th_u)
                amt_u = (min(th_u, leech_cap_val)) * sh_u * leech_pct_frac * leech_res_mult
            else:
                amt_u = 0.0
            raw_amt = pe * amt_e + (1.0 - pe) * amt_u
        base_amt = raw_amt * leech_weight
        if base_amt <= 1e-12:
            return
        ledger_adv(ev_t)
        if inst_f > 1e-9 and ledger.cur < pool_max_m:
            rem_cap = ledger.pool_max - ledger.cur
            inst_raw = base_amt * inst_f
            inst_gain = min(inst_raw, rem_cap)
            if inst_gain > 0.0:
                ledger.cur += inst_gain
                ledger.total_instant_leech += inst_gain
                ledger.total_leech_effective += inst_gain
                if ledger.cur >= pool_max_m:
                    ledger.cur = ledger.pool_max
                    ledger._active_leeches.clear()
        dot_rate = base_amt * one_m_inst * rec_m
        peak_inst = max(peak_inst, dot_rate)
        if dot_rate > 0.0 and ledger.cur < pool_max_m:
            ledger._active_leeches.append((ev_t + 1.0, dot_rate))

    def _apply_unified_leech(ev_t: float, capped_phys_ev: float, on_hit_weight: float) -> None:
        nonlocal peak_inst
        if on_hit_weight > 1e-12 and on_hit_flat > 0.0:
            ledger.on_hit(ev_t, total_hit=0.0, eligible_hit=0.0, on_hit_flat=on_hit_flat * on_hit_weight)
        if not has_leech or capped_phys_ev <= 1e-9:
            return
        base_amt = capped_phys_ev * leech_pct_frac * leech_res_mult
        if base_amt <= 1e-12:
            return
        ledger_adv(ev_t)
        if inst_f > 1e-9 and ledger.cur < pool_max_m:
            rem_cap = ledger.pool_max - ledger.cur
            inst_raw = base_amt * inst_f
            inst_gain = min(inst_raw, rem_cap)
            if inst_gain > 0.0:
                ledger.cur += inst_gain
                ledger.total_instant_leech += inst_gain
                ledger.total_leech_effective += inst_gain
                if ledger.cur >= pool_max_m:
                    ledger.cur = ledger.pool_max
                    ledger._active_leeches.clear()
        dot_rate = base_amt * one_m_inst * rec_m
        peak_inst = max(peak_inst, dot_rate)
        if dot_rate > 0.0 and ledger.cur < pool_max_m:
            ledger._active_leeches.append((ev_t + 1.0, dot_rate))

    t_min_pool = 0.0
    best_min_pool = float(ledger.pool_max)
    inc_hits = sorted(((float(ht), float(hd)) for ht, hd in (incoming_damage_hits or ())), key=lambda x: x[0])
    inc_idx = 0
    n_inc = len(inc_hits)
    inc_hit_survives = True
    inc_min_after_hits = float(ledger.pool_max)
    inc_hit_snaps: list[tuple[float, float, float]] = []

    def _apply_incoming_hits_up_to(t_lim: float) -> None:
        nonlocal inc_idx, inc_hit_survives, inc_min_after_hits, best_min_pool, t_min_pool
        while inc_idx < n_inc and inc_hits[inc_idx][0] <= t_lim + 1e-12:
            ht, hd = inc_hits[inc_idx]
            inc_idx += 1
            _advance_chronological(ht)
            pool_before = float(ledger.cur)
            rem = pool_before - hd
            inc_hit_snaps.append((round(ht, 4), round(pool_before, 1), round(rem, 1)))
            if rem <= 0.0:
                inc_hit_survives = False
            inc_min_after_hits = min(inc_min_after_hits, rem)
            ledger.spend(ht, hd)
            if ledger.cur < best_min_pool:
                best_min_pool = float(ledger.cur)
                t_min_pool = ht

    next_sevira_t = 0.0
    sevira_cd = float(sevira_blood_nova_cd_s) if sevira_blood_nova_cd_s > 0.0 else 0.0

    for ev_i, (ev_t, ev_k, ev_v, _, ev_ci) in enumerate(all_ev):
        if inc_idx < n_inc and inc_hits[inc_idx][0] <= ev_t + 1e-12:
            _apply_incoming_hits_up_to(ev_t)
        _advance_chronological(ev_t)
        if ledger.cur < best_min_pool:
            best_min_pool = float(ledger.cur)
            t_min_pool = ev_t
        # Priority-1 GGPK `Skills/sup_str.lua:10644-10674` (`Sevira's Devotion` Blood Nova):
        # 4s cooldown; consumes 25% of current Life on supported skill hit (`support_blood_nova_%_of_current_life_consumed = 25`).
        if sevira_cd > 0.0 and ev_k in sevira_trigger_events and ev_t >= next_sevira_t - 1e-12:
            sev_cost = 0.25 * max(0.0, float(ledger.cur))
            if sev_cost > 1e-12:
                ledger.spend(ev_t, sev_cost)
                if ledger.cur < best_min_pool:
                    best_min_pool = float(ledger.cur)
                    t_min_pool = ev_t
                if inc_hits and ev_t >= inc_hits[0][0] - 1e-12:
                    inc_min_after_hits = min(inc_min_after_hits, float(ledger.cur))
            next_sevira_t = ev_t + sevira_cd
        bm = ev_bm[ev_i]
        hc_m = ev_hc[ev_i]
        hit_p = max(0.0, min(1.0, float(ev_hit_p[ev_i])))
        p_e = ev_emp[ev_i]
        cr_ev = cyc_recs[ev_ci]
        ev_spend = float(event_cost_override[ev_i]) if use_cost_override else (ev_v * cost_scale)
        if ev_k in (
            "cost_bb",
            "cost_icry",
            "cost_smark",
            "cost_wc",
            "cost_sb",
            "cost_bc",
            "cost_cyc",
            "cost_eng",
            "cost_rd",
        ):
            if ev_spend > 1e-12:
                ledger.spend(ev_t, ev_spend)
                if ledger.cur < best_min_pool:
                    best_min_pool = float(ledger.cur)
                    t_min_pool = ev_t
        elif ev_k == "cyc_hit":
            if ev_spend > 1e-12:
                ledger.spend(ev_t, ev_spend)
                if ledger.cur < best_min_pool:
                    best_min_pool = float(ledger.cur)
                    t_min_pool = ev_t
            if use_unified_leech:
                _apply_unified_leech(ev_t, float(ev_leech_phys[ev_i]), hit_p)
            else:
                el_c = max(0.0, ev_t - cr_ev["t_cyc_start"])
                c_mb = (1.40 if el_c >= t_2m_res else 1.0) * (
                    1.0 if is_maa_early_real else (1.0 + min(0.40, 0.20 * el_c))
                )
                _apply_hit(ev_t, cyc_base, cyc_emp_base, bm * c_mb, p_e, hc_m, hit_p)
        elif ev_k == "cyc_wave":
            if use_unified_leech:
                _apply_unified_leech(ev_t, float(ev_leech_phys[ev_i]), ev_v * hit_p)
            else:
                el_c = max(0.0, ev_t - cr_ev["t_cyc_start"])
                c_mb = (1.40 if el_c >= t_2m_res else 1.0) * (
                    1.0 if is_maa_early_real else (1.0 + min(0.40, 0.20 * el_c))
                )
                _apply_hit(ev_t, bw_base, bw_emp_base, bm * c_mb, p_e, ev_v * hc_m, ev_v * hit_p)
        elif ev_k == "bb_hit":
            if use_unified_leech:
                _apply_unified_leech(ev_t, float(ev_leech_phys[ev_i]), ev_v * hit_p)
            else:
                _apply_hit(ev_t, bb_s_base, bb_s_emp_base, bm, p_e, ev_v * hc_m, ev_v * hit_p)
        elif ev_k == "bb_expl":
            if use_unified_leech:
                _apply_unified_leech(ev_t, float(ev_leech_phys[ev_i]), ev_v * hit_p)
            else:
                _apply_hit(ev_t, bb_e_base, bb_e_emp_base, bm, p_e, ev_v * hc_m, ev_v * hit_p)
        elif ev_k == "ss_hit":
            if ev_spend > 1e-12:
                ledger.spend(ev_t, ev_spend)
            if use_unified_leech:
                _apply_unified_leech(ev_t, float(ev_leech_phys[ev_i]), hit_p)
            else:
                _apply_hit(ev_t, ss_base, ss_emp_base, bm, p_e, hc_m, hit_p)
        elif ev_k == "ss_disk":
            if use_unified_leech:
                _apply_unified_leech(ev_t, float(ev_leech_phys[ev_i]), ev_v * hit_p)
            else:
                _apply_hit(ev_t, ss_d_base, ss_d_emp_base, bm, p_e, ev_v * hc_m, ev_v * hit_p)
        elif ev_k == "wc_strike":
            if use_unified_leech:
                _apply_unified_leech(ev_t, float(ev_leech_phys[ev_i]), hit_p)
            else:
                _apply_hit(ev_t, wc_s_un_base, wc_s_emp_base, bm * cr_ev["wc_burgeon_m"], p_e, hc_m, hit_p)
        elif ev_k in ("wc_sand_emp", "wc_sand_un"):
            if use_unified_leech:
                _apply_unified_leech(ev_t, float(ev_leech_phys[ev_i]), ev_v * hit_p)
            else:
                _apply_hit(
                    ev_t, wc_sn_un_base, wc_sn_emp_base, bm * cr_ev["wc_burgeon_m"], p_e, ev_v * hc_m, ev_v * hit_p
                )
        elif ev_k == "sb_hit":
            if use_unified_leech:
                _apply_unified_leech(ev_t, float(ev_leech_phys[ev_i]), hit_p)
            else:
                _apply_hit(ev_t, sb_base, sb_emp_base, bm, p_e, hc_m, hit_p)
        elif ev_k == "eng_hit" and use_unified_leech:
            # Dual Greentusk Engage lands 2 weapon strikes + 1 explosion (3 hits for on-hit/leech).
            _apply_unified_leech(ev_t, float(ev_leech_phys[ev_i]), 3.0 * hit_p)
        elif ev_k == "rd_hit" and use_unified_leech:
            _apply_unified_leech(ev_t, float(ev_leech_phys[ev_i]), hit_p)

    if inc_idx < n_inc:
        _apply_incoming_hits_up_to(max(tot_time, inc_hits[-1][0]))
    _advance_chronological(tot_time)
    if ledger.cur < best_min_pool:
        best_min_pool = float(ledger.cur)
        t_min_pool = tot_time
    rep = ledger.report()
    if not inc_hits and rep.oom_events == 0 and rep.min_pool > 1e-6 and rep.total_drain_deficit <= 1e-9:
        assert abs(rep.energy_residual) < 1e-5, f"Resource energy conservation drift: {rep.energy_residual:.3e}"

    inv_t = 1.0 / max(0.01, tot_time)
    out_sim = {
        "min_pct": round(rep.min_pct_exact, 1),
        "end_pct": round(rep.end_pct_exact, 1),
        "min_pct_exact": rep.min_pct_exact,
        "end_pct_exact": rep.end_pct_exact,
        "t_min_pool": round(t_min_pool, 4),
        "avg_regen_s": round(tot_reg_gross * inv_t, 1),
        "avg_eff_regen_s": round((rep.total_regen_effective + rep.total_flask_effective) * inv_t, 1),
        "avg_eff_leech_s": round(rep.total_leech_effective * inv_t, 1),
        "avg_instant_leech_s": round(rep.total_instant_leech * inv_t, 1),
        "avg_on_hit_s": round(rep.total_on_hit_effective * inv_t, 1),
        "peak_inst_leech_s": round(peak_inst, 1),
        "realized_cost_s": round(rep.total_spent * inv_t, 1),
        "energy_residual": round(rep.energy_residual, 9),
        "oom_events": rep.oom_events,
        "sb_casts": prof_res["_sb_casts"],
        "first_sb_t": prof_res["_first_sb_t"],
        "icry_casts": prof_res["_icry_casts"],
        "smark_casts": prof_res["_smark_casts"],
        "p_blood_avg": prof_res["_p_blood_avg"],
        "p_sand_avg": prof_res["_p_sand_avg"],
        "zero_entry_p_blood_avg": prof_res["_zero_entry_p_blood_avg"],
        "zero_entry_p_sand_avg": prof_res["_zero_entry_p_sand_avg"],
        "sb_mark_stolen": prof_res["_sb_mark_stolen"],
        "wc_mark_landed": prof_res["_wc_mark_landed"],
        "tot_mark_consumed": prof_res.get("_tot_mark_consumed", 0.0),
        "avg_sb_dur_s": prof_res.get("_avg_sb_dur_s", 0.0),
        "wb_uptime_steady": prof_res.get("_wb_uptime_steady", 0.0),
        "wb_uptime_ttk": prof_res.get("_wb_uptime_ttk", 0.0),
        "fp_residual": prof_res.get("_fp_residual", 0.0),
    }
    if inc_hits:
        out_sim["incoming_hits_survived"] = bool(inc_hit_survives)
        out_sim["incoming_hits_min_life"] = round(inc_min_after_hits, 1)
        out_sim["incoming_hits_snapshots"] = inc_hit_snaps
    return out_sim


# ---------------------------------------------------------------------------
# Jewel Engine Integration (Delegated to `core.jewel_engine` & `core.stage_export`)
# ---------------------------------------------------------------------------

MAA_META_SKILLS: frozenset[str] = je.DEFAULT_META_SKILLS | frozenset(
    {"Worldcutter", "Sandblast", "Bloodied Blade", "Sand Scour", "Herald of Blood"}
)
MAA_META_KEYSTONES: frozenset[str] = je.DEFAULT_META_KEYSTONES
MAA_META_NOTABLES: frozenset[str] = je.DEFAULT_META_NOTABLES | frozenset(
    {
        "Barbaric Strength",
        "Finality",
        "Dispatch Foes",
        "Hale Heart",
        "Bloodletting",
        "Adrenaline Rush",
        "Crushing Verdict",
        "Singular Purpose",
        "Battle Trance",
        "Pure Chaos",
        "Throatseeker",
        "Honed Blade",
        "Combat Prowess",
    }
)
_MAA_CURATED_GOOD_NOTABLES: frozenset[str] = frozenset(
    {
        "Burning Strikes",
        "Heavy Weaponry",
        "Colossal Weapon",
        "Deafening Cries",
        "The Frenzied Bear",
        "Savagery",
        "Direct Approach",
        "Breaking Point",
        "Titanic",
        "Polymathy",
        "Jack of all Trades",
        "Tainted Strike",
        "Price of Freedom",
        "Finish the Job",
        "Blade Catcher",
        "Viciousness",
        "Deep Trance",
        "Battle Fever",
        "Honed Blade",
        "Combat Prowess",
        "Rapid Strike",
        "Chakra of Life",
        "Greatsword",
        "Grace of the Ancestors",
        "Shatter Palm",
    }
)
MAA_MEGALOMANIAC_MAX_USEFUL_BY_TIER: dict[str, int] = {
    "early": 1,
    "mid": 2,
    "late": 3,
    "chase": 3,
}
MAA_USEFUL_NOTABLE_PRICE_THRESHOLD: float = 4.0


def score_maa_notable_utility(
    nid: str,
    eff_nodes: dict[str, dict] | None = None,
    *,
    has_blood_magic: bool = True,
    has_active_herald: bool = True,
    has_herald_of_blood: bool = True,
) -> float:
    """Single-source-of-truth MAA notable utility score (shared by honest Megalomaniac pricing & optimizer).

    Defaults `has_active_herald=True` and `has_herald_of_blood=True` (matching MAA's default Herald of Blood
    loadout) so callers without explicit Herald context never prune or under-price Herald-conditional nodes.
    """
    nodes_src = eff_nodes if eff_nodes is not None else RAW_NODES
    if str(nid) not in nodes_src:
        return -1e9
    st, _ = parse_v3_passive_stats([str(nid)], nodes_src)
    return (
        st["inc_crit_dmg"] * 0.48
        + st["flat_crit_dmg"] * 0.90
        + st["inc_crit"] * 0.25
        + (
            st["inc_as"]
            + st["inc_skill_speed"]
            + st["frenzy_speed_8s"] * 0.85
            + compute_falcon_as_pct(200, st)
            + (0.0 if has_blood_magic else st.get("as_not_low_mana", 0.0) * 0.65)
        )
        * 2.5
        + st["inc_channel_skill_speed"] * 2.0
        + st["boss_only_as"] * 2.2
        + (
            st["inc_attack"]
            + st["inc_melee"]
            + st["inc_sword"]
            + st["inc_2h"]
            + st["inc_phys"]
            + (st["inc_phys_while_herald_of_blood"] if has_herald_of_blood else 0.0)
            + st["inc_generic_dmg"]
            + (st["inc_dmg_while_herald"] if has_active_herald else 0.0)
            + st.get("inc_dmg_crit_8s", 0.0) * 0.70
            + st.get("inc_hit_vs_ailment", 0.0) * 0.70
            + st["inc_area_dmg"]
            + st["frenzy_dmg_8s"] * 0.70
            + st["dmg_per_recent_warcry"] * 0.90
        )
        * 0.36
        + st["inc_channel_dmg"] * 0.28
        + st["inc_empowered"] * 0.32
        + st["boss_only_dmg"] * 0.36
        + st["boss_only_crit_dmg"] * 0.48
        + st["low_life_enemy_hit_dmg"] * 0.14
        + st["low_life_enemy_crit_dmg"] * 0.19
        + st["bleeding_enemy_attack_dmg"] * 0.25
        + st["bleeding_enemy_crit_dmg"] * 0.32
        + st["extra_chaos"] * 2.2
        + (
            st["extra_fire_all"]
            + st["extra_fire_from_phys"]
            + st["extra_cold_all"]
            + st["extra_light_all"]
            + st["extra_light_from_phys"]
        )
        * 1.4
        + st["max_rage"] * (2.8 if has_blood_magic else 1.8)
        + st["rage_on_melee_hit"] * 4.5
        + st["pct_life"] * 2.2
        + st["flat_life"] * 0.08
        + st["inc_life_recovery_rate"] * (1.8 if has_blood_magic else 0.3)
        + st["inc_life_leeched"] * (0.45 if has_blood_magic else 0.15)
        + st["life_regen_pct"] * (8.0 if has_blood_magic else 1.5)
        + (st["cost_efficiency"] + st["attack_cost_efficiency"] * 0.85) * (1.0 if has_blood_magic else 0.4)
        + (
            0.0
            if has_blood_magic
            else (
                st.get("attack_cost_eff_used_mflask_8s", 0.0) * 0.25
                + st.get("mreg_used_mflask_8s", 0.0) * 0.20
                + st.get("flask_mana_rec_inc", 0.0) * 0.10
            )
        )
        + st["inc_armour"] * 0.10
        + st["warcry_cdr"] * 0.55
        + st["inc_cdr"] * 0.55
        + st["inc_ms"] * 0.45
        + st["max_fire_res"] * 3.0
        + st["str"] * 0.12
        + st["pct_str"] * 1.1
        - (st["life_cost_inc"] + st["mana_cost_inc"]) * 0.55
    )


def _build_maa_good_notables() -> frozenset[str]:
    """Ensure EVERY anointable notable useful to MAA is priced as good (never $0 filler on Megalomaniac)."""
    geom = je.get_default_geometry()
    out: set[str] = set(_MAA_CURATED_GOOD_NOTABLES)
    for nid, nobj in geom.anointable_notables.items():
        sc_bm = score_maa_notable_utility(nid, RAW_NODES, has_blood_magic=True)
        sc_mana = score_maa_notable_utility(nid, RAW_NODES, has_blood_magic=False)
        if max(sc_bm, sc_mana) >= MAA_USEFUL_NOTABLE_PRICE_THRESHOLD:
            out.add(str(nid))
            nm = str(nobj.get("name", ""))
            if nm and nm not in geom.ambiguous_anointable_notable_names:
                out.add(nm)
    return frozenset(out)


MAA_GOOD_NOTABLES: frozenset[str] = _build_maa_good_notables()


@functools.lru_cache(maxsize=4)
def _stripped_anoint_name_map(geom: je.PassiveTreeGeometry) -> dict[str, tuple[str, ...]]:
    """Map stripped notable display names (e.g. 'Shuriken' -> 'Shuriken ') to anointable node IDs."""
    by_stripped: dict[str, list[str]] = {}
    for nid, nobj in geom.anointable_notables.items():
        nm = str(nobj.get("name") or "").strip()
        if nm:
            by_stripped.setdefault(nm, []).append(str(nid))
    return {k: tuple(sorted(v, key=int)) for k, v in by_stripped.items()}


def resolve_anointable_notable_nid_safe(geom: je.PassiveTreeGeometry, name_or_nid: str | int) -> str:
    """Resolve an anointable notable name or node ID, tolerating trailing/leading spaces in `tree-1.0.0.json`
    (e.g. `'Shuriken '` node 37742 and `'Inherited Strength '` node 46683).
    """
    try:
        return geom.resolve_anointable_notable_nid(name_or_nid)
    except KeyError:
        stripped = str(name_or_nid).strip()
        if not stripped:
            raise
        if stripped in geom.anointable_notables:
            return stripped
        nids = _stripped_anoint_name_map(geom).get(stripped)
        if not nids:
            raise KeyError(f"Notable {name_or_nid!r} is not an anointable notable (missing recipe in tree-1.0.0.json)")
        if len(nids) > 1:
            raise ValueError(
                f"Ambiguous notable display name {name_or_nid!r} matches multiple anointable node IDs {list(nids)}; "
                "pass an explicit node ID to disambiguate"
            )
        return nids[0]


@functools.lru_cache(maxsize=4)
def _maa_useful_notable_nids(geom: je.PassiveTreeGeometry) -> frozenset[str]:
    out: set[str] = set()
    for raw_ref in MAA_META_NOTABLES | MAA_GOOD_NOTABLES:
        try:
            out.add(resolve_anointable_notable_nid_safe(geom, raw_ref))
        except (KeyError, ValueError):
            if str(raw_ref) in geom.anointable_notables:
                out.add(str(raw_ref))
    return frozenset(out)


MAA_SUPPORTED_PRISM_SKILLS: dict[str, tuple[str, dict[int, object]]] = {
    "Worldcutter": ("worldcutter_gem_lv", WC_FULL),
    "Cyclone": ("cyclone_gem_lv", CYC_FULL),
    "Sandblast": ("sandblast_gem_lv", SANDBLAST_TBL),
    "Sand Scour": ("sand_scour_gem_lv", SAND_SCOUR_ATK_PCT),
    "Bloodied Blade": ("bloodied_blade_gem_lv", BLOODIED_BLADE_MANA),
    "Infernal Cry": ("infernal_cry_gem_lv", ICRY_TBL),
    "Seething Metal": ("seething_metal_gem_lv", SEETHING_TBL),
    "Gladiator's Prowess": ("gladiators_prowess_gem_lv", GLADIATORS_PROWESS_MANA),
}
MAA_SUPPORTED_FLESH_CRUCIBLE_KEYSTONES: frozenset[str] = frozenset(
    {
        "Blood Magic",
        "Iron Reflexes",
        "Resolute Technique",
        "Glancing Blows",
        "Avatar of Fire",
        "Chaos Inoculation",
        "Mind Over Matter",
        "Eldritch Battery",
        "Primal Hunger",
        "Crimson Assault",
    }
)
MAA_JEWEL_ASSUMPTIONS: dict[str, dict[str, object]] = {
    "geometry_and_tier_gating": {"id": "MAA-JWL-01", "name": "PoE2 1.0 (x, y) Geometry (x0.84) & Limit: 1"},
    "disconnected_allocations": {"id": "MAA-JWL-02", "name": "From Nothing & Controlled Metamorphosis"},
    "time_lost_radius_and_travel": {"id": "MAA-JWL-03", "name": "Time-Lost Jewels & Travel Scaling"},
    "prism_of_belief_gating": {"id": "MAA-JWL-04", "name": "Prism of Belief Tier & Table Gating"},
    "flesh_crucible_arbitrage": {"id": "MAA-JWL-05", "name": "Flesh Crucible Modeled-Keystone Gate"},
    "megalomaniac_dedup_and_penalties": {"id": "MAA-JWL-06", "name": "Megalomaniac Dedup & Penalties"},
    "against_the_darkness_chaos_and_spirit": {"id": "MAA-JWL-07", "name": "Against the Darkness Scaling"},
    "heart_of_the_well_mechanics": {
        "id": "MAA-JWL-08",
        "name": "Heart of the Well Presence, Moving Regen & Instant Leech",
    },
    "standard_rare_poe2db_validation": {"id": "MAA-JWL-09", "name": "Standard Rare Jewel Pool & Roll Policy"},
}


def _is_jewel_price_cap_error(msg: str) -> bool:
    """Return True ONLY for exact market-price cap errors from `validate_jewel_loadout` (NEVER Limit: 1!)."""
    return (" single-jewel cap (" in msg) or (" total cap (" in msg)


_JEWEL_ALIAS_MAP: dict[str, str] = {
    "strength": "str",
    "dexterity": "dex",
    "intelligence": "int",
    "inc_str_pct": "pct_str",
    "inc_dex_pct": "pct_dex",
    "inc_int_pct": "pct_int",
    "lightning_res": "light_res",
    "max_lightning_res": "max_light_res",
    "gain_extra_chaos_pct": "extra_chaos",
    "extra_chaos": "extra_chaos",
    "gain_extra_cold_pct": "extra_cold_all",
    "extra_cold": "extra_cold_all",
    "gain_extra_fire_pct": "extra_fire_all",
    "extra_fire": "extra_fire_all",
    "gain_extra_lightning_pct": "extra_light_all",
    "extra_lightning": "extra_light_all",
    "armour_body_armour": "body_armour_pct",
    "evasion_body_armour": "body_evasion_pct",
    "es_body_armour": "body_es_pct",
    "skill_speed": "inc_skill_speed",
    "channelling_skill_speed": "inc_channel_skill_speed",
    "inc_dmg_channelling": "inc_channel_dmg",
    "attack_speed": "inc_as",
    "movement_speed": "inc_ms",
    "crit_chance": "inc_crit",
    "crit_damage_bonus": "inc_crit_dmg",
    "cooldown_recovery": "inc_cdr",
    "cooldown_recovery_suffix": "inc_cdr",
    "mana_cost_efficiency": "mana_cost_eff",
    "mana_regen_rate": "mana_regen_pct",
    "life_regen_rate": "inc_life_regen_rate",
    "damaging_ailments_faster": "bleed_faster_pct",
    "inc_attack_dmg": "inc_attack",
    "inc_melee_dmg": "inc_melee",
    "inc_phys_dmg": "inc_phys",
    "inc_sword_dmg": "inc_sword",
    "inc_empowered_dmg": "inc_empowered",
    "inc_crit_dmg_bonus": "inc_crit_dmg",
    "inc_attack_speed": "inc_as",
    "inc_movement_speed": "inc_ms",
    "inc_area_of_effect": "inc_aoe",
    "inc_armour_pct": "inc_armour",
    "inc_evasion_pct": "inc_evasion",
    "inc_es_pct": "inc_es",
    "inc_life_pct": "pct_life",
    "inc_mana_pct": "pct_mana",
    "inc_warcry_cdr": "warcry_cdr",
    "inc_warcry_speed": "warcry_speed",
    "inc_accuracy": "inc_acc",
    "flat_accuracy": "flat_acc",
    "accuracy_rating": "flat_acc",
    "inc_bleeding_duration": "inc_bleed_dur",
    "inc_life_leech": "inc_life_leeched",
    "inc_mana_leech": "inc_mana_leeched",
    "mana_leech_amount": "inc_mana_leeched",
    "inc_life_regen": "inc_life_regen_rate",
}


def _apply_jewel_stat_delta(st: dict[str, float], extra: dict[str, float], stat_key: str, value: float) -> None:
    """Map any jewel stat delta into MAA passive/extra buckets (`mana_regen_moving` gated on movement uptime!)."""
    v = float(value)
    if abs(v) <= 1e-12:
        return
    if stat_key == "mana_regen_moving":
        extra["mana_regen_moving"] = extra.get("mana_regen_moving", 0.0) + v
        return
    if stat_key in st:
        st[stat_key] += v
        return
    mapped = _JEWEL_ALIAS_MAP.get(stat_key)
    if mapped is not None and mapped in st:
        st[mapped] += v
        return
    if stat_key == "all_max_ele_res":
        st["max_fire_res"] += v
        st["max_cold_res"] += v
        st["max_light_res"] += v
        return
    if stat_key in ("inc_global_defences", "global_armour_evasion_energy_shield"):
        st["inc_armour"] += v
        st["inc_evasion"] += v
        st["inc_es"] += v
        return
    if stat_key in ("attack_speed_presence", "attack_speed_rare_unique_presence"):
        extra["boss_only_as"] = extra.get("boss_only_as", 0.0) + v
    elif stat_key in ("flat_spirit", "spirit"):
        extra["flat_spirit"] = extra.get("flat_spirit", 0.0) + v
    elif stat_key == "instant_leech":
        extra["instant_leech_pct"] = extra.get("instant_leech_pct", 0.0) + v
    elif stat_key in ("impale_magnitude", "impale_magnitude_pct", "inc_impale_magnitude"):
        extra["impale_magnitude_pct"] = extra.get("impale_magnitude_pct", 0.0) + v
    elif stat_key in ("impale_extra_extract_chance", "impale_surpassing_extraction"):
        extra["impale_extra_extract_chance"] = extra.get("impale_extra_extract_chance", 0.0) + v
    elif stat_key == "lightning_lucky":
        extra["lightning_lucky_pct"] = extra.get("lightning_lucky_pct", 0.0) + v
    elif stat_key in ("inc_mana_leeched", "mana_leech_amount"):
        extra["inc_mana_leeched"] = extra.get("inc_mana_leeched", 0.0) + v
    else:
        extra[stat_key] = extra.get(stat_key, 0.0) + v


def jewel_to_item_summary(
    jewel: je.Jewel,
    slot_idx: int,
    geom: je.PassiveTreeGeometry | None = None,
) -> dict:
    """Delegate formatting to `core.stage_export.format_pob2_jewel` and wrap into `gear_summary` schema."""
    g = geom if geom is not None else je.get_default_geometry()
    pob_txt = SE.format_pob2_jewel(jewel, g)
    raw_lines = [ln.strip() for ln in pob_txt.splitlines() if ln.strip()]
    rarity = "Rare"
    name = f"Jewel #{slot_idx}"
    base = "Jewel"
    implicits: list[str] = []
    explicit_lines: list[str] = []
    idx = 0
    if idx < len(raw_lines) and raw_lines[idx].startswith("Rarity:"):
        r_raw = raw_lines[idx].split(":", 1)[1].strip()
        rarity = r_raw.title()
        idx += 1
    if idx < len(raw_lines):
        name = raw_lines[idx]
        idx += 1
    if idx < len(raw_lines):
        base = raw_lines[idx]
        idx += 1
    imp_count = 0
    for ln in raw_lines[idx:]:
        if ln.startswith("Implicits:"):
            imp_count = int(ln.split(":", 1)[1].strip())
            continue
        if ln.startswith(("Item Level:", "Radius:", "Limited to:")) or ln == "Corrupted":
            continue
        if imp_count > 0:
            implicits.append(ln)
            imp_count -= 1
        else:
            explicit_lines.append(ln)
    return {
        "slot": f"Jewel{slot_idx}",
        "socket_nid": jewel.socket_nid,
        "family": jewel.family,
        "rarity": rarity,
        "name": name,
        "base": base,
        "ilvl": 82,
        "quality": 0,
        "implicits": implicits,
        "lines": implicits + explicit_lines,
        "augments": [],
        "anoint_name": "",
        "notes": f"Socket {jewel.socket_nid}",
        "local": {},
    }


def compute_jewel_attr_contributions(
    alloc_nodes: Sequence[str],
    eff_nodes: dict[str, dict],
    jewel_loadout: Sequence[je.Jewel] | None = None,
    disconnected_nodes: Iterable[str] | None = None,
    amulet_anoint: str | None = None,
    *,
    geom: je.PassiveTreeGeometry | None = None,
    hulking_form: bool = False,
    is_dw: bool = False,
) -> tuple[dict[str, float], list[str], dict[str, float]]:
    """Shared jewel-aware passive & attribute aggregator used by both `engine.py` and `builder.py`."""
    g = geom if geom is not None else je.get_default_geometry()
    disc_set = {str(n) for n in (disconnected_nodes or ())}
    eff_anoint_nid: str | None = None
    if amulet_anoint is not None and str(amulet_anoint).strip():
        eff_anoint_nid = resolve_anointable_notable_nid_safe(g, amulet_anoint)
    alloc_all = sorted({str(n) for n in alloc_nodes} | disc_set, key=int)
    tst, travel_nodes = parse_v3_passive_stats(
        alloc_all, eff_nodes, anoint_node=eff_anoint_nid, hulking_form=hulking_form, is_dw=is_dw
    )
    travel_scale_ratio: dict[str, float] = {}
    if not jewel_loadout:
        return tst, travel_nodes, travel_scale_ratio

    extra_dummy: dict[str, float] = {}
    alloc_all_set = set(alloc_all)

    def _base_node_stats(nid: str) -> dict[str, float]:
        s1, _ = parse_v3_passive_stats([nid], eff_nodes, anoint_node=None, hulking_form=False, is_dw=is_dw)
        return {k: v for k, v in s1.items() if abs(v) > 1e-9}

    for jw in jewel_loadout:
        if jw.corrupt_implicit is not None:
            _apply_jewel_stat_delta(tst, extra_dummy, jw.corrupt_implicit.key, jw.corrupt_implicit.value)
        if isinstance(jw, je.ControlledMetamorphosisJewel):
            for rk, rv in jw.resistance_deltas().items():
                _apply_jewel_stat_delta(tst, extra_dummy, rk, rv)
        elif isinstance(jw, je.MegalomaniacJewel):
            meval = je.evaluate_megalomaniac(jw, alloc_all_set, g, amulet_anoint=eff_anoint_nid)
            if meval.newly_granted_nids:
                m_st, _ = parse_v3_passive_stats(
                    list(meval.newly_granted_nids), eff_nodes, anoint_node=None, hulking_form=False, is_dw=is_dw
                )
                for k, v in m_st.items():
                    if abs(v) > 1e-9:
                        tst[k] = tst.get(k, 0.0) + v
        elif isinstance(jw, je.AgainstTheDarknessJewel):
            aeval = je.evaluate_against_the_darkness(jw, alloc_all_set, g)
            for k, v in aeval.stat_totals.items():
                _apply_jewel_stat_delta(tst, extra_dummy, k, v)
        elif isinstance(jw, je.HeartOfTheWellJewel):
            for k, v in je.evaluate_heart_of_the_well(jw).items():
                _apply_jewel_stat_delta(tst, extra_dummy, k, v)
        elif isinstance(jw, je.StandardRareJewel):
            for mod in jw.mods:
                _apply_jewel_stat_delta(tst, extra_dummy, mod.stat_key, mod.value)
        elif isinstance(jw, je.TimeLostJewel):
            teval = je.evaluate_time_lost_effects(jw, alloc_all_set, g, _base_node_stats)
            for k, v in teval.total_stat_deltas.items():
                _apply_jewel_stat_delta(tst, extra_dummy, k, v)
            # Selectable Attribute travel passives (`isGenericAttribute`) are excluded from
            # `teval.small_nodes` per PoE2 1.0 `Keywords.txt:2708-2711` & `CalcSetup.lua:394`;
            # guard explicitly so `travel_scale_ratio` never scales selectable attribute nodes.
            s_ratio = jw.net_small_effect_pct / 100.0
            if abs(s_ratio) > 1e-12:
                for tnid in travel_nodes:
                    if tnid in teval.small_nodes and not g.is_attribute_passive(tnid):
                        travel_scale_ratio[tnid] = travel_scale_ratio.get(tnid, 0.0) + s_ratio

    return tst, travel_nodes, travel_scale_ratio


@functools.lru_cache(maxsize=32)
def _get_v3_tree_and_node_cache(
    class_name: str,
    asc_id: str,
    asc_nodes: tuple[str, ...],
    root_node: str,
    hulking_form: bool,
    is_dw: bool,
) -> tuple[TreeGraph, dict[str, dict[str, float]], set[str], set[str]]:
    tg = TreeGraph(class_name, ascendancy_id=asc_id, asc_nodes=asc_nodes, roots=[root_node])
    eff_nodes = tg.eff_nodes
    node_cache: dict[str, dict[str, float]] = {}
    travel_set: set[str] = set()
    spell_only_notables: set[str] = set()
    for nid, nobj in eff_nodes.items():
        if nid == root_node:
            continue
        st1, tr1 = parse_v3_passive_stats([nid], eff_nodes, anoint_node=None, hulking_form=hulking_form, is_dw=is_dw)
        nz = {k: v for k, v in st1.items() if abs(v) > 1e-9}
        if nz:
            node_cache[nid] = nz
        if tr1:
            travel_set.add(nid)
        if nobj.get("isNotable"):
            stxt = " ".join(nobj.get("stats", []))
            if "Spell" in stxt and not any(
                k in stxt for k in ("Attack", "Melee", "Energy Shield", "Evasion", "Armour", "Life")
            ):
                spell_only_notables.add(nid)
    return tg, node_cache, travel_set, spell_only_notables


# ---------------------------------------------------------------------------
# PoE2 1.0 Verified Master at Arms Tier Simulator (Bossing + Clearing Split)
# ---------------------------------------------------------------------------


def _compute_stage_attr_requirements(
    bp: V3Blueprint,
    tier_norm: str,
    agg: dict,
    *,
    passive_blood_magic: bool = False,
) -> tuple[int, int, int]:
    """Compute exact PoE2 1.0 `(req_str, req_dex, req_int)` from actual stage gear, active gems & supports."""
    base_gem_lv = {"early": 17, "mid": 19, "late": 20, "chase": 21}[tier_norm]
    cyclone_gem_lv = 19 if tier_norm == "late" else base_gem_lv
    std_gem_lv = min(20, cyclone_gem_lv)
    gg_req = agg.get("global", {}) if isinstance(agg, dict) else {}
    has_bm = (gg_req.get("blood_magic", 0.0) > 0.0) or passive_blood_magic

    wc_sups = tuple(
        bp.wc_supports
        if bp.wc_supports is not None
        else (
            ("Combo Finisher II", "Burgeon II", "Close Combat II", "Heft", "Efficiency II")
            if tier_norm == "early"
            else (
                ("Combo Finisher II", "Burgeon II", "Close Combat II", "Heavy Swing", "Heft")
                if tier_norm == "mid"
                else (
                    ("Combo Finisher II", "Burgeon II", "Close Combat II", "Vorana's Siege", "Atalui's Bloodletting")
                    if tier_norm == "late"
                    else ("Rakiata's Flow", "Close Combat II", "Rigwald's Ferocity", "Combo Finisher II", "Burgeon II")
                )
            )
        )
    )
    sb_sups = tuple(bp.sb_supports if bp.sb_supports is not None else ("Close Combat II", "Heft", "Magnified Area II"))
    bb_sups = tuple(
        bp.bb_supports
        if bp.bb_supports is not None
        else (("Rapid Attacks II", "Efficiency II") if not has_bm else ("Rapid Attacks II", "Heft"))
    )
    ss_sups = tuple(
        bp.ss_supports
        if bp.ss_supports is not None
        else (("Rapid Attacks II", "Efficiency II") if not has_bm else ("Rapid Attacks II", "Heft"))
    )
    wb_sups = tuple(
        bp.wb_supports
        if bp.wb_supports is not None
        else (
            ("Prolonged Duration I", "Magnified Area II")
            if tier_norm == "early"
            else ("Prolonged Duration II", "Magnified Area II")
        )
    )
    cyc_sups = tuple(
        bp.cyc_supports
        if bp.cyc_supports is not None
        else (
            ("Magnified Area II", "Momentum", "Efficiency II", "Rage III")
            if tier_norm == "early"
            else ("Magnified Area II", "Momentum", "Burgeon II", "Rage III", "Heft")
        )
    )
    rd_sups = tuple(
        bp.rd_supports
        if bp.rd_supports is not None
        else (("Efficiency II", "Rapid Attacks II") if not has_bm else ("Rapid Attacks II", "Momentum"))
    )
    icry_sups = tuple(
        bp.icry_supports
        if bp.icry_supports is not None
        else (("Cooldown Recovery II", "Efficiency II") if not has_bm else ("Cooldown Recovery II", "Tireless"))
    )
    # Sniper's Mark: Tireless is illegal on Marks (`Tireless.txt` only supports Empowering skills) — never include it!
    sm_sups: tuple[str, ...] = (
        tuple(bp.smark_supports)
        if bp.smark_supports is not None
        else (("Cooldown Recovery II", "Efficiency II") if not has_bm else ("Cooldown Recovery II",))
    )
    hob_sups = ("Magnified Area II", "Brutality II", "Heft") + (("Maim",) if bp.maim_on_herald else ())
    hoa_sups = ("Magnified Area II",)

    sp_p = (bp.spirit_preset or "").lower()
    sp_p_toks = set(sp_p.split("_")) if sp_p else set()
    want_wb_req = ("wb" in sp_p_toks) if sp_p else True
    want_dfb_req = bool(bp.use_defiance_banner) or ("dfb" in sp_p_toks) or ("defiance" in sp_p)
    want_blink_req = bool(bp.use_blink) or ("blink" in sp_p_toks)
    entries: list[tuple[str, int, tuple[str, ...]]] = [
        ("Cyclone", cyclone_gem_lv, cyc_sups),
    ]
    if bp.use_smark:
        entries.append(("Sniper's Mark", 12, sm_sups))
    if "cf" in sp_p_toks:
        entries.append(("Combat Frenzy", 8, ()))
    for h_nm in bp.heralds:
        if h_nm == "Herald of Ash":
            entries.append(("Herald of Ash", std_gem_lv, hoa_sups))
        elif h_nm in ("Herald of Ice", "Herald of Thunder"):
            entries.append((h_nm, std_gem_lv, ("Elemental Armament I",)))
        else:
            entries.append((h_nm, std_gem_lv, hob_sups))
    if bp.archetype == "worldcutter" or bp.key == "master_at_arms_blood_sand_sword":
        entries.append(("Worldcutter", base_gem_lv, wc_sups))
        if bp.use_bloodied_blade:
            entries.append(("Bloodied Blade", std_gem_lv, bb_sups))
        if bp.use_sand_scour:
            entries.append(("Sand Scour", std_gem_lv, ss_sups))
        if bp.use_sandblast:
            entries.append(("Sandblast", std_gem_lv, sb_sups))
        if getattr(bp, "use_rending_dash", True):
            entries.append(("Rending Dash", std_gem_lv, rd_sups))
    if bp.use_icry:
        entries.append(("Infernal Cry", std_gem_lv, icry_sups))
    if bp.use_blade_conduit:
        bc_sups = (
            tuple(bp.bc_supports)
            if bp.bc_supports is not None
            else (
                ("Cooldown Recovery II", "Rapid Attacks II", "Prolonged Duration II")
                if has_bm
                else ("Cooldown Recovery II", "Rapid Attacks II", "Efficiency II")
            )
        )
        entries.append(("Blade Conduit", int(bp.bc_level), bc_sups))
    if want_wb_req:
        entries.append(("War Banner", std_gem_lv, wb_sups))
    if want_dfb_req:
        dfb_sups = (
            tuple(bp.defiance_banner_supports) if bp.defiance_banner_supports is not None else ("Prolonged Duration I",)
        )
        entries.append(("Defiance Banner", max(8, min(20, std_gem_lv)), dfb_sups))
    if want_blink_req:
        # Reserve lowest legal Blink level (Lv8 = 48 Int, Blink.txt:13,54-56) so Duelist isn't forced to 157 Int.
        bl_sups = tuple(bp.blink_supports) if bp.blink_supports is not None else ("Cooldown Recovery II",)
        entries.append(("Blink", 8, bl_sups))
    if bp.use_echoing_strikes:
        es_sups = (
            tuple(bp.echoing_strikes_supports) if bp.echoing_strikes_supports is not None else ("Cooldown Recovery II",)
        )
        entries.append(("Echoing Strikes", max(9, min(20, std_gem_lv)), es_sups))
    if bp.use_shock_and_awe:
        sa_sups = (
            tuple(bp.shock_and_awe_supports) if bp.shock_and_awe_supports is not None else ("Elemental Armament I",)
        )
        entries.append(("Shock and Awe", max(13, min(20, std_gem_lv)), sa_sups))
    if bp.use_slicing_winds:
        sw_sups = (
            tuple(bp.slicing_winds_supports)
            if bp.slicing_winds_supports is not None
            else DEFAULT_SLICING_WINDS_SUPPORTS
        )
        entries.append(("Slicing Winds", max(7, min(20, std_gem_lv)), sw_sups))
    if bp.use_blood_rage:
        br_sups = tuple(bp.blood_rage_supports) if bp.blood_rage_supports is not None else ()
        entries.append(("Blood Rage", max(7, min(20, std_gem_lv)), br_sups))
    _clr_mode_req = (bp.clear_skill_mode or "cyclone").strip().lower()
    if _clr_mode_req == "eviscerate":
        ev_sups = tuple(bp.eviscerate_supports) if bp.eviscerate_supports is not None else DEFAULT_EVISCERATE_SUPPORTS
        entries.append(("Eviscerate", max(11, min(20, std_gem_lv)), ev_sups))
    elif _clr_mode_req == "infernal_step":
        is_sups = (
            tuple(bp.infernal_step_supports)
            if bp.infernal_step_supports is not None
            else DEFAULT_INFERNAL_STEP_SUPPORTS
        )
        entries.append(("Infernal Step", 13, is_sups))
    elif _clr_mode_req == "blade_plunge":
        bp_sups = (
            tuple(bp.blade_plunge_supports) if bp.blade_plunge_supports is not None else DEFAULT_BLADE_PLUNGE_SUPPORTS
        )
        entries.append(("Blade Plunge", max(5, min(20, std_gem_lv)), bp_sups))
    elif _clr_mode_req == "rain_of_steel":
        ros_sups = (
            tuple(bp.rain_of_steel_supports)
            if bp.rain_of_steel_supports is not None
            else DEFAULT_RAIN_OF_STEEL_SUPPORTS
        )
        entries.append(("Rain of Steel", max(13, min(20, std_gem_lv)), ros_sups))
    elif _clr_mode_req == "fangs_of_agnar":
        fa_sups = (
            tuple(bp.fangs_of_agnar_supports)
            if bp.fangs_of_agnar_supports is not None
            else DEFAULT_FANGS_OF_AGNAR_SUPPORTS
        )
        entries.append(("Fangs of Agnar", 17 if tier_norm == "late" else 18, fa_sups))
    if bp.use_rain_of_steel and _clr_mode_req != "rain_of_steel":
        ros_sups = (
            tuple(bp.rain_of_steel_supports)
            if bp.rain_of_steel_supports is not None
            else DEFAULT_RAIN_OF_STEEL_SUPPORTS
        )
        entries.append(("Rain of Steel", max(13, min(20, std_gem_lv)), ros_sups))
    if bp.use_seething_metal or ("seething" in sp_p.split("_") if sp_p else False):
        sm_sups = tuple(bp.seething_supports) if bp.seething_supports is not None else DEFAULT_SEETHING_SUPPORTS
        entries.append(("Seething Metal", max(4, min(20, std_gem_lv)), sm_sups))
    if bp.use_gladiators_prowess and bp.giants_blood:
        entries.append(("Gladiator's Prowess", max(9, min(20, std_gem_lv)), ()))
    if bp.use_ws3_greentusk:
        _eng_req_sups = tuple(bp.engage_supports) if bp.engage_supports is not None else ("Rapid Attacks II",)
        entries.append(("Engage", std_gem_lv, _eng_req_sups))
    if bp.use_blasphemy and str(bp.blasphemy_curse or "").strip() in LEGAL_BLASPHEMY_CURSES:
        entries.append(("Blasphemy", 8, ("Magnified Area II",)))
    if bp.use_coc_comet or gg_req.get("free_spirit_coc", 0.0) > 0.0:
        entries.append(("Comet", 11, ("Magnified Area II",)))
    want_berserk_req = (
        ("berserk" in sp_p)
        if sp_p
        else (has_bm or (gg_req.get("phys_life_leech", 0.0) >= 5.0 and tier_norm != "early"))
    )
    if want_berserk_req:
        b_sups = bp.berserk_supports
        if (not sp_p) or ("prec1" in sp_p):
            b_sups = b_sups + ("Precision I",)
        if "vit1" in sp_p:
            b_sups = b_sups + ("Vitality I",)
        elif "vit2" in sp_p:
            b_sups = b_sups + ("Vitality II",)
        entries.append(("Berserk", std_gem_lv, b_sups))
    elif want_wb_req and "clarity1" in sp_p:
        entries.append(("War Banner", std_gem_lv, wb_sups + ("Clarity I",)))
    elif want_wb_req and "vit1" in sp_p:
        entries.append(("War Banner", std_gem_lv, wb_sups + ("Vitality I",)))

    act_s = act_d = act_i = 0
    sbar_for_pool: list[tuple[str, tuple[str, ...]]] = []
    lv_caps: dict[str, int] = {}
    for sk, glv, sups in entries:
        req = GM.get_gem_meta(sk).req_at_level(glv)
        act_s = max(act_s, int(req.req_str))
        act_d = max(act_d, int(req.req_dex))
        act_i = max(act_i, int(req.req_int))
        if sk == "Defiance Banner":
            _dfb_req = DEFIANCE_BANNER_ATTR_REQS.get(max(8, min(20, int(glv))), 86)
            act_s = max(act_s, _dfb_req)
            act_d = max(act_d, _dfb_req)
        sbar_for_pool.append((sk, sups))
        lv_caps[sk] = max(lv_caps.get(sk, 0), int(glv))
    gs, gd, gi = GM.calc_global_support_reqs(sbar_for_pool)
    char_lv_req = M.TIER_LEVELS[tier_norm.capitalize()]
    ps, pd, pi = GM.calc_per_skill_support_reqs(sbar_for_pool, char_lv_req, level_caps=lv_caps)
    return (
        max(int(agg["req_str"]), act_s, int(gs), int(ps)),
        max(int(agg["req_dex"]), act_d, int(gd), int(pd)),
        max(int(agg["req_int"]), act_i, int(gi), int(pi)),
    )


def _release_summary(events: list[tuple[float, float, float]]) -> dict:
    """Expected high-life damage per fully charged strike before any boss HP adjustment."""
    if not events:
        return {"count": 0}
    first, channel, opening = events[0]
    return {
        "count": len(events),
        "first_release_s": round(first, 4),
        "first_setup_s": round(first - channel, 4),
        "first_channel_s": round(channel, 4),
        "first_expected_damage": round(opening),
        "mean_expected_damage": round(sum(e[2] for e in events) / len(events)),
        "mean_interval_s": round((events[-1][0] - first) / (len(events) - 1), 4) if len(events) > 1 else None,
    }


_MAA_WS1_MASTERY_PRIORITY: tuple[str, ...] = ("49122", "32805")
_MAA_WS2_MASTERY_PRIORITY: tuple[str, ...] = ("8478", "13437", "46444", "18262", "18378")


def resolve_weapon_set_masteries(asc_nodes: Iterable[str], *, is_maa: bool) -> tuple[str | None, str | None]:
    """Strictly isolate Master at Arms Weapon Set I (clear) vs Weapon Set II (boss) masteries (`Master_at_Arms.txt:49`).

    Each Weapon Set receives AT MOST ONE Weapon Mastery:
    - Set I selects the first clear mastery (`Pinpoint 49122` or `Ruin 32805`), falling back to a lone boss mastery
      only when no Set I mastery is allocated.
    - Set II selects the first boss mastery (`Malice 8478`, `Conviction 13437`, `Determination 46444`,
      `Consideration 18262`, `Bombardment 18378`). `Ruin 32805` NEVER leaks onto Set II when a Set II mastery
      such as `Malice 8478` is present!
    """
    if not is_maa:
        return None, None
    asc_l = [str(n) for n in asc_nodes]
    ws1_cands = [nid for nid in _MAA_WS1_MASTERY_PRIORITY if nid in asc_l]
    ws2_cands = [nid for nid in _MAA_WS2_MASTERY_PRIORITY if nid in asc_l]
    ws1_m = ws1_cands[0] if ws1_cands else (ws2_cands[0] if len(ws2_cands) == 1 else None)
    if ws2_cands:
        ws2_m = ws2_cands[0]
    elif len(ws1_cands) >= 2:
        ws2_m = ws1_cands[1]
    elif len(ws1_cands) == 1:
        ws2_m = ws1_cands[0]
    else:
        ws2_m = None
    return ws1_m, ws2_m


def _advance_bait_and_switch_window(
    t_start: float,
    t_end: float,
    next_cd_t: float,
    hit_acc: float,
    hit_rate: float,
    *,
    cd_s: float = 4.0,
) -> tuple[int, float, float]:
    """Advance Bait and Switch (`Master_at_Arms.txt:116-120`) strictly over `[max(t_start, next_cd_t), t_end]`.

    Only the eligible sub-interval after cooldown expiry contributes hit exposure.
    Returns `(procs, new_hit_acc, new_next_cd_t)`.
    """
    if hit_rate <= 1e-9 or t_end <= t_start + 1e-9:
        return 0, hit_acc, next_cd_t
    procs = 0
    cur_t = max(t_start, next_cd_t)
    acc = hit_acc
    cd_until = next_cd_t
    while cur_t < t_end - 1e-9:
        elig_dt = t_end - cur_t
        need_dt = max(0.0, (1.0 - acc) / hit_rate)
        if need_dt <= elig_dt + 1e-9:
            t_proc = cur_t + need_dt
            acc = 0.0
            procs += 1
            cd_until = t_proc + cd_s
            cur_t = cd_until
        else:
            acc += hit_rate * elig_dt
            break
    return procs, acc, cd_until


def count_blueprint_skill_gem_slots(
    bp: V3Blueprint,
    items: Sequence[v2_mod.LiteralItem],
    active_spirit_gems: Iterable[str],
) -> tuple[int, int, list[str], list[str]]:
    """Count PoE2 1.0 character-global Skill Gem slots (`CalcSetup.lua:1026`: 9 base + Unset Rings).

    Matches `builder.stage_skill_bar` 1-to-1: every enabled non-granted active/spirit/meta gem consumes
    1 slot across Weapon Sets I & II; weapon/item-granted and ascendancy-granted skills consume 0 slots.
    Returns `(used_slots, max_slots, socketed_skills, granted_free_skills)`.
    """
    unset_ring_slots = sum(1 for it in items if str(getattr(it, "base_name", "") or "").strip().lower() == "unset ring")
    max_slots = GM.BASE_SKILL_GEM_SLOTS + unset_ring_slots
    act_sp = set(active_spirit_gems)
    clr_mode = str(getattr(bp, "clear_skill_mode", "cyclone") or "cyclone").strip().lower()
    is_dw_items = any(
        getattr(it, "slot", "") == "Offhand2"
        and getattr(it, "base_name", "") in v2_mod.BASES
        and v2_mod.BASES[it.base_name].item_class != "Shields"
        for it in items
    )

    skills: list[GM.SkillBarEntry] = []
    seen: set[str] = set()

    def _add(name: str, *, source: str = "", is_asc: bool = False) -> None:
        if name in seen:
            return
        seen.add(name)
        skills.append(GM.SkillBarEntry(name=name, source=source, is_ascendancy_granted=is_asc))

    _add("Worldcutter")
    _add("Cyclone")
    if bp.use_bloodied_blade:
        _add("Bloodied Blade")
    if bp.use_sand_scour:
        _add("Sand Scour")
    if getattr(bp, "use_rending_dash", True):
        _add("Rending Dash")
    if bp.use_icry:
        _add("Infernal Cry")
    if bp.use_blade_conduit:
        _add("Blade Conduit")
    if bp.use_sandblast:
        _add("Sandblast")
    if bp.use_smark:
        _add("Sniper's Mark")

    # Persistent / Spirit gems & Meta hosts (Blasphemy curse and CoC Comet share the host's single slot)
    for sp_nm in sorted(act_sp):
        if sp_nm == "Cast on Critical":
            has_free_coc = any(
                float((getattr(it, "computed_global", None) or {}).get("free_spirit_coc", 0.0)) > 0.0 for it in items
            )
            _add("Cast on Critical", source=("Item:Amulet" if has_free_coc else ""))
        elif sp_nm == "Herald of the Royal Queen":
            _add(sp_nm, source="Item:Ring")
        else:
            _add(sp_nm)

    # Clear-skill overrides (item-granted skills consume 0 Skill Gem slots)
    if clr_mode == "eviscerate":
        _add("Eviscerate")
    elif clr_mode == "infernal_step":
        _add("Infernal Step", source="Item:Weapon1")
    elif clr_mode == "blade_plunge":
        _add("Blade Plunge")
    elif clr_mode == "rain_of_steel":
        _add("Rain of Steel")
    elif clr_mode == "fangs_of_agnar":
        _add("Fangs of Agnar", source="Item:Weapon1")

    if bp.use_rain_of_steel and clr_mode != "rain_of_steel":
        _add("Rain of Steel")
    if bp.use_gladiators_prowess and is_dw_items:
        _add("Gladiator's Prowess")
    if bp.use_ws3_greentusk:
        _add("Engage")
    if bp.use_blood_rage:
        _add("Blood Rage")
    if bp.use_slicing_winds:
        _add("Slicing Winds")
    if bp.use_echoing_strikes:
        _add("Echoing Strikes")
    if bp.use_shock_and_awe:
        _add("Shock and Awe")
    if bp.use_ancestral_cry:
        _add("Ancestral Cry")

    used, socketed, granted_free = GM.count_skill_gem_slots(skills)
    return used, max_slots, socketed, granted_free


def _endgame_set1_map_charge_route(route: str, clear_on_set1: bool) -> str:
    """Drop Sniper's Mark from Set I mapping routes in endgame.

    Endgame Mark is bound to Set II only (it is the boss opener that swaps to Set II before Cyclone builds
    Combo for Combo Finisher II). Casting it while clearing on Set I would swap weapon sets, so the honest
    swap-free Set I route earns Frenzy Charges from Rending Dash kills only.
    """
    if clear_on_set1 and route in ("smark", "smark_rd"):
        return "rd_kill"
    return route


def simulate_v3_build_tier(
    bp: V3Blueprint,
    tier: str,
    fixed_jewel_sockets: list[str] | None = None,
    fixed_alloc_nodes: list[str] | None = None,
    travel_allocs_override: dict[str, str] | None = None,
    ws2_nodes_override: list[str] | None = None,
    ws1_nodes_override: list[str] | None = None,
    items_override: list[v2_mod.LiteralItem] | None = None,
    jewel_loadout: Sequence[je.Jewel] | None = None,
    disconnected_nodes: Iterable[str] | None = None,
    amulet_anoint: str | None = None,
    enforce_price_cap: bool = True,
    enforce_roll_policy: bool | None = None,
    enforce_jewel_obtainability: bool = True,
    jewel_market_evidence: je.JewelMarketEvidence | None = None,
    _allow_disconnected_probe: bool = False,
    tree_opt_rounds: tuple[int, int] = (6, 4),
    rageforged_no_skip: bool = False,
    hourglass_post_expiry_cd: bool = False,
    include_stress_replay: bool = False,
    impale_max_states: int = 160,
    _disable_chakra_as: bool = False,
    _ehp_only_probe: bool = False,
    _ws1_clear_probe: bool = False,
) -> dict:
    tier_norm = tier.lower()
    if bp.wc_supports is not None and "Hourglass" in bp.wc_supports and "Combo Finisher II" in bp.wc_supports:
        raise ValueError(
            "Illegal support combination on Worldcutter: Hourglass (adds SkillType.Cooldown, sup_int.lua:5613) "
            "is mutually exclusive with Combo Finisher II (excludes SkillType.Cooldown, sup_dex.lua:1409)."
        )
    char_lv = M.TIER_LEVELS[tier_norm.capitalize()]  # Early=75, Mid=85, Late=95, Chase=98
    eff_extra_passive_pts = (
        compute_asc_extra_passive_pts(bp.asc_nodes, bp.asc_id)
        if bp.asc_id in ("Duelist1", "Duelist2")
        else int(bp.extra_passive_pts)
    )
    point_budget = M.stage_passive_budget(tier_norm, eff_extra_passive_pts)
    is_dw = bp.weapon_mode in ("crit_dw", "crit_dw_2h")
    asc_small = verify_asc_nodes(bp)
    geom = je.get_default_geometry()

    eff_anoint_nid: str | None = bp.anoint_node
    eff_anoint_name: str = bp.anoint_name
    if amulet_anoint is not None:
        anoint_raw = str(amulet_anoint).strip()
        if not anoint_raw:
            eff_anoint_nid = None
            eff_anoint_name = ""
        else:
            try:
                eff_anoint_nid = resolve_anointable_notable_nid_safe(geom, anoint_raw)
                eff_anoint_name = str(geom.anointable_notables[eff_anoint_nid]["name"]).strip()
            except (KeyError, ValueError) as exc:
                raise ValueError(f"Invalid amulet_anoint {amulet_anoint!r}: {exc}") from exc

    # 1. Gear loadout & zero-Expedition-Boon campaign ledger
    prism_skill = "Worldcutter" if bp.archetype == "worldcutter" else "Cyclone"
    if items_override is not None:
        items = list(items_override)
        if amulet_anoint is None and jewel_loadout is not None:
            am_item = next((it for it in items if it.slot == "Amulet1"), None)
            if am_item is not None:
                lit_an = (am_item.anoint_name or "").strip()
                if not lit_an:
                    eff_anoint_nid = None
                    eff_anoint_name = ""
                else:
                    eff_anoint_nid = resolve_anointable_notable_nid_safe(geom, lit_an)
                    eff_anoint_name = str(geom.anointable_notables[eff_anoint_nid]["name"]).strip()
    else:
        items = v3items.build_v3_loadout(
            weapon_mode=bp.weapon_mode,
            armor_mode=bp.armor_mode,
            tier=("late" if tier_norm in ("early", "mid", "late") else "chase"),
            char_lv=char_lv,
            use_hinekora=(bp.use_hinekora and tier_norm != "early"),
            anoint_name=eff_anoint_name,
            prism_skill=prism_skill,
        )
    if jewel_loadout is not None:
        items = [it for it in items if not it.slot.startswith("Jewel")]
    for it in items:
        if not it.slot.startswith("Jewel") and str(it.rarity).upper() == "UNIQUE":
            v2_mod.assert_unique_obtainable(it.name)
    # Ascendancy-derived weapon attribute reduction (Manifold Master 20% + Vaal Artefacts 30% = 50% additive!)
    asc_set_init = set(bp.asc_nodes)
    is_maa = bp.asc_id == "Duelist1"
    is_knight = bp.asc_id == "Duelist2"
    eff_weapon_attr_red = float(bp.weapon_attr_red_pct) if not is_knight else 0.0
    if is_maa and "1718" in asc_set_init and eff_weapon_attr_red < 45.0:
        eff_weapon_attr_red = min(80.0, eff_weapon_attr_red + 30.0)
    has_2h_with_offhand = any(
        it.slot == "Weapon2"
        and v2_mod.BASES.get(it.base_name)
        and v2_mod.BASES[it.base_name].item_class == "Two Hand Swords"
        for it in items
    ) and any(it.slot == "Offhand2" for it in items)
    want_giants_blood = bool(bp.giants_blood or (bp.weapon_mode == "crit_dw_2h") or has_2h_with_offhand)
    fc_grants_gb = any(
        isinstance(jw, je.FleshCrucibleJewel)
        and str(getattr(jw, "keystone_name", "") or "").strip().lower() == "giant's blood"
        for jw in (jewel_loadout or ())
    )
    if fixed_alloc_nodes is not None:
        _fixed_gb_pool = {str(n) for n in fixed_alloc_nodes} | {str(n) for n in (disconnected_nodes or ())}
        eff_giants_blood = (GIANTS_BLOOD_NODE in _fixed_gb_pool) or fc_grants_gb
        if want_giants_blood and not eff_giants_blood:
            raise ValueError(
                f"{bp.key} ({tier_norm}): Giant's Blood requested or 2H+offhand equipped without allocating "
                f"keystone node {GIANTS_BLOOD_NODE} (Giant's Blood)."
            )
    else:
        # When optimizing a tree, route to node 32349 if Giant's Blood is requested, and enforce below.
        eff_giants_blood = bool(want_giants_blood or fc_grants_gb)
    agg = v3items.aggregate_v3_loadout(items, weapon_attr_red_pct=eff_weapon_attr_red, giants_blood=eff_giants_blood)
    # Dual-wielding requires two equipped weapons (never from blueprint weapon_mode alone with a missing offhand).
    is_dw = bool(agg.get("is_dw", False))
    gg = agg["global"]

    karui_choice = bp.karui_lesson if bp.karui_lesson in ("kaom", "rakiata") else "kaom"
    camp_choices = M.CampaignChoices(karui_lesson=karui_choice)
    _, camp_rewards = SC.campaign_ledger(char_lv, choices=camp_choices)
    camp_flat_life = float(camp_rewards.flat_life)
    camp_pct_life = float(camp_rewards.inc_life_pct)
    camp_pct_mana = float(camp_rewards.inc_mana_pct)
    camp_kaom_def = float(camp_rewards.inc_global_defences_pct) if bp.karui_lesson == "kaom" else 0.0
    camp_rakiata_ev_defl = float(camp_rewards.deflection_pct_of_evasion) if bp.karui_lesson == "rakiata" else 0.0
    camp_rakiata_es_rech = float(camp_rewards.faster_es_recharge_start_pct) if bp.karui_lesson == "rakiata" else 0.0
    ele_res_pen = float(-camp_rewards.net_res_pct["fire"])  # Strictly 45.0% across ALL 4 tiers (0 Expedition Boons!)

    # 2. TreeGraph & passive node cache
    root_node = v2sim.CLASS_START_NODE[bp.class_name]
    tg, NODE_CACHE, TRAVEL_SET, SPELL_ONLY_NOTABLES = _get_v3_tree_and_node_cache(
        bp.class_name, bp.asc_id, tuple(bp.asc_nodes), root_node, bp.hulking_form, is_dw
    )
    eff_nodes = tg.eff_nodes
    ANOINT_ST, _ = parse_v3_passive_stats([], eff_nodes, anoint_node=eff_anoint_nid, hulking_form=False, is_dw=is_dw)

    cb_s, cb_d, cb_i = v2sim.CLASS_BASE_ATTRS[bp.class_name]
    req_str, req_dex, req_int = _compute_stage_attr_requirements(
        bp, tier_norm, agg, passive_blood_magic="51749" in (fixed_alloc_nodes or ())
    )
    if fixed_jewel_sockets is not None:
        mandatory_t = [str(s) for s in fixed_jewel_sockets]
        need_js = len(mandatory_t)
    else:
        need_js = 3 if tier_norm == "chase" else 2
        mandatory_t = []
    if want_giants_blood and (not fc_grants_gb) and GIANTS_BLOOD_NODE not in mandatory_t:
        mandatory_t.append(GIANTS_BLOOD_NODE)
    if bp.armor_mode == "armour_bp_passive" and (gg.get("blood_magic", 0.0) <= 0.0) and "51749" not in mandatory_t:
        mandatory_t.append("51749")
    # Weapon + gear flat damage ranges (kept exact as [min, max] for `core.mechanics.resolve_damage_pipeline`!)
    # `no_phys_dmg` on a weapon is local (`Oros_Sacrifice.txt:472-487`); resolve per hand so mixed DW keeps phys on the other hand.
    no_phys_global = gg.get("no_phys_dmg", 0.0) > 0.0
    mh_local: dict[str, float] = dict(agg.get("mh_local") or {})
    oh_local: dict[str, float] = dict(agg.get("oh_local") or {})
    mh_no_phys = no_phys_global or (float(mh_local.get("no_phys_dmg", 0.0)) > 0.0)
    oh_no_phys = no_phys_global or (float(oh_local.get("no_phys_dmg", 0.0)) > 0.0)
    no_phys = (mh_no_phys and oh_no_phys) if is_dw else mh_no_phys
    phys_hands_frac = (
        ((0.0 if mh_no_phys else 0.5) + (0.0 if oh_no_phys else 0.5)) if is_dw else (0.0 if mh_no_phys else 1.0)
    )
    comb_p_min = 0.0 if no_phys else (agg["weapon_phys_min"] + gg.get("flat_phys_min", 0.0) * phys_hands_frac)
    comb_p_max = 0.0 if no_phys else (agg["weapon_phys_max"] + gg.get("flat_phys_max", 0.0) * phys_hands_frac)
    comb_c_min = agg.get("weapon_cold_min", 0.0) + gg.get("flat_cold_min", 0.0)
    comb_c_max = agg.get("weapon_cold_max", 0.0) + gg.get("flat_cold_max", 0.0)
    comb_f_min = agg.get("weapon_fire_min", 0.0) + gg.get("flat_fire_min", 0.0)
    comb_f_max = agg.get("weapon_fire_max", 0.0) + gg.get("flat_fire_max", 0.0)
    comb_l_min = agg.get("weapon_light_min", 0.0) + gg.get("flat_light_min", 0.0)
    comb_l_max = agg.get("weapon_light_max", 0.0) + gg.get("flat_light_max", 0.0)
    comb_ch_min = agg.get("weapon_chaos_min", 0.0) + gg.get("flat_chaos_min", 0.0)
    comb_ch_max = agg.get("weapon_chaos_max", 0.0) + gg.get("flat_chaos_max", 0.0)
    ws1_mastery, ws2_mastery = resolve_weapon_set_masteries(asc_set_init, is_maa=is_maa)
    ws1_has_ruin = is_maa and (ws1_mastery == "32805")
    ws2_has_ruin = is_maa and (ws2_mastery == "32805")
    ws1_has_pinpoint = is_maa and (ws1_mastery == "49122")
    ws2_has_pinpoint = is_maa and (ws2_mastery == "49122")
    eff_lucky_phys = bool(bp.lucky_phys) and (not is_knight) and ((not is_maa) or (ws2_mastery == "13437"))
    eff_malice_impale = bool(bp.use_malice_impale) and (not is_knight) and ((not is_maa) or (ws2_mastery == "8478"))
    eff_det_vampiric = is_maa and (ws2_mastery == "46444")
    eff_vaal_artefacts = is_maa and bool(bp.vaal_fire_leech or ("1718" in asc_set_init))
    eff_maraketh_artefacts = is_maa and ("37" in asc_set_init)
    eff_consideration_spirit = is_maa and (ws2_mastery == "18262")
    eff_karui_artefacts = is_maa and ("49874" in asc_set_init)
    eff_karui_phys_pct = (
        float(bp.karui_phys_pct) if (eff_karui_artefacts or bp.asc_id not in ("Duelist1", "Duelist2")) else 0.0
    )
    eff_asc_flat_life = (
        float(bp.asc_flat_life) if (eff_karui_artefacts or bp.asc_id not in ("Duelist1", "Duelist2")) else 0.0
    )
    eff_abundance = is_maa and (bp.defensive_style == "abundance")
    eff_bait_and_switch = is_maa and (bp.defensive_style == "bait_and_switch")
    eff_restraint = is_maa and (bp.defensive_style == "restraint")
    # Knight (`Duelist2`) ascendancy flags (`tree-1.0.0.json`, start `39383`)
    knight_has_honourbound = is_knight and ("39210" in asc_set_init)
    knight_has_bannerlord = is_knight and ("36189" in asc_set_init)
    knight_has_chariot = is_knight and ("7040" in asc_set_init)
    knight_has_crusade = is_knight and ("52121" in asc_set_init)
    knight_has_squire = is_knight and ("52006" in asc_set_init)
    knight_has_bastion = is_knight and ("60095" in asc_set_init)
    knight_standard = (bp.knight_standard or "none").strip().lower() if knight_has_bannerlord else "none"
    knight_crusade_mode = (bp.knight_crusade_mode or "boss_dmg").strip().lower()
    squire_skills_set: set[str] = set()
    if knight_has_squire and bp.squire_skills:
        for _sq_sk in bp.squire_skills:
            if _sq_sk not in SQUIRE_ALLOWED_SKILLS:
                raise ValueError(
                    f"Skill {_sq_sk!r} is not supported for Summon Squire automation "
                    f"(only modeled skills are allowed: {sorted(SQUIRE_ALLOWED_SKILLS)})."
                )
            squire_skills_set.add(str(_sq_sk))
    squire_auto_icry = knight_has_squire and ("Infernal Cry" in squire_skills_set)
    squire_auto_smark = knight_has_squire and ("Sniper's Mark" in squire_skills_set)
    base_p_hit = M.lucky_range_expected(comb_p_min, comb_p_max) if eff_lucky_phys else 0.5 * (comb_p_min + comb_p_max)

    is_inev = gg.get("inevitable_attack_crits", 0.0) > 0
    # Only actual gear and allocated keystones can convert mana costs.
    # Blood_Price.txt:77 and 1.0 history, tree-1.0.0.json:36087-36095.
    gear_blood_magic = gg.get("blood_magic", 0.0) > 0.0
    mon_lv82 = M.monster_stats(82)
    rt_node_ids = frozenset(nid for nid, nd in eff_nodes.items() if nd.get("name") == "Resolute Technique")
    f_life_fast, f_pmh_fast = MAA_FAST_EVAL_SURVIVABILITY_FLOORS.get(tier_norm, (3050.0, 5500.0))

    def fast_eval(allocated: set[str]) -> float:
        st = dict(ANOINT_ST)
        tr_cnt = 0
        for nid in allocated:
            if nid == root_node:
                continue
            if nid in TRAVEL_SET:
                tr_cnt += 1
            nd = NODE_CACHE.get(nid)
            if nd:
                for k, v in nd.items():
                    st[k] = st.get(k, 0.0) + v
        pm = 1.0 + st.get("pct_attr", 0.0) / 100.0
        s0 = (cb_s + st.get("str", 0.0) + gg.get("str", 0.0)) * pm
        d0 = (cb_d + st.get("dex", 0.0) + gg.get("dex", 0.0)) * pm
        i0 = (cb_i + st.get("int", 0.0) + gg.get("int", 0.0)) * pm
        need_s = max(0, math.ceil((req_str - s0) / (5.0 * pm)))
        need_d = max(0, math.ceil((req_dex - d0) / (5.0 * pm)))
        need_i = max(0, math.ceil((req_int - i0) / (5.0 * pm)))
        rem_tr = tr_cnt - (need_s + need_d + need_i)
        pen = 0.0
        if rem_tr < 0:
            pen += 3.0 * (-rem_tr)
            rem_tr = 0
        for nid in allocated:
            if nid in SPELL_ONLY_NOTABLES:
                pen += 5.0
        tot_s = s0 + 5.0 * (need_s + rem_tr) * pm
        tot_d = d0 + 5.0 * need_d * pm
        tot_i = i0 + 5.0 * need_i * pm
        bs_f = M.base_stats(char_lv, int(tot_s), int(tot_d), int(tot_i))
        gb_fast = (GIANTS_BLOOD_NODE in allocated) or fc_grants_gb
        base_life_f = bs_f.life - (int(tot_s) if gb_fast else 0)
        mlife = (
            base_life_f + st.get("flat_life", 0.0) + gg.get("flat_life", 0.0) + eff_asc_flat_life + camp_flat_life
        ) * (1.0 + (st.get("pct_life", 0.0) + camp_pct_life) / 100.0)
        tot_inc_ar = st.get("inc_armour", 0.0) + gg.get("inc_armour", 0.0) + asc_small["inc_armour"] + camp_kaom_def
        ar_tot = agg["body_local_armour"] * max(0.2, 1.0 + (tot_inc_ar + st.get("body_armour_pct", 0.0)) / 100.0) + (
            (agg["gear_local_armour"] - agg["body_local_armour"])
            + gg.get("global_flat_ar", 0.0)
            + st.get("flat_armour", 0.0)
        ) * max(0.2, 1.0 + tot_inc_ar / 100.0)
        f_shift = max(0.0, min(1.0, gg.get("phys_taken_as_fire", 0.0) / 100.0))
        if f_shift <= 1e-9:
            pmh = 0.5 * (mlife + math.sqrt(mlife * mlife + 0.4 * ar_tot * mlife)) if ar_tot > 0.0 else mlife
        else:
            fr_est = max(
                -1.0,
                min(
                    0.90,
                    min(
                        75.0 + st.get("max_fire_res", 0.0),
                        st.get("fire_res", 0.0) + gg.get("fire_res", 0.0) - ele_res_pen,
                    )
                    / 100.0,
                ),
            )
            p_rem_est = (1.0 - f_shift) * mlife * 1.6
            ar_dr_est = min(0.90, ar_tot / (ar_tot + 10.0 * p_rem_est)) if (ar_tot > 0.0 and p_rem_est > 0.0) else 0.0
            pmh = mlife / max(0.05, f_shift * (1.0 - fr_est) + (1.0 - f_shift) * (1.0 - ar_dr_est))
        fast_has_herald = any(h.startswith("Herald of ") for h in bp.heralds)
        fast_has_hob = "Herald of Blood" in bp.heralds
        fast_bm = gear_blood_magic or ("51749" in allocated)
        rt_f = bool(rt_node_ids & allocated)
        p_crit_f = (
            0.0
            if rt_f
            else min(
                1.0,
                (agg["weapon_crit"] / 100.0)
                * (1.0 + (st.get("inc_crit", 0.0) + gg.get("inc_crit", 0.0) + asc_small["inc_crit"]) / 100.0),
            )
        )
        cw_u_f = (1.0 if is_inev else (1.0 - (1.0 - p_crit_f) ** 12.0)) if (not rt_f and p_crit_f > 0.0) else 0.0
        inc_com = (
            st.get("inc_attack", 0.0)
            + st.get("inc_melee", 0.0)
            + st.get("inc_sword", 0.0)
            + (0.0 if (is_dw and not eff_giants_blood) else st.get("inc_2h", 0.0))
            + st.get("inc_generic_dmg", 0.0)
            + (st.get("inc_dmg_while_herald", 0.0) if fast_has_herald else 0.0)
            + st.get("inc_dmg_crit_8s", 0.0) * cw_u_f
            + st.get("inc_hit_vs_ailment", 0.0) * 0.50
            + st.get("inc_channel_dmg", 0.0) * 0.78
            + st.get("inc_area_dmg", 0.0)
            + st.get("boss_only_dmg", 0.0)
            + gg.get("inc_melee_dmg", 0.0)
            + gg.get("inc_attack_dmg", 0.0)
            + asc_small["inc_attack"]
            + st.get("frenzy_dmg_8s", 0.0) * 0.7
            + (st.get("inc_empowered", 0.0) + gg.get("inc_empowered_dmg", 0.0) if bp.use_icry else 0.0)
        )
        inc_p = (
            1.0
            + (
                inc_com
                + st.get("inc_phys", 0.0)
                + (st.get("inc_phys_while_herald_of_blood", 0.0) if fast_has_hob else 0.0)
            )
            / 100.0
        )
        spd_m = max(
            0.5,
            1.0
            + (
                st.get("inc_as", 0.0)
                + compute_falcon_as_pct(int(tot_d), st)
                + (0.0 if fast_bm else st.get("as_not_low_mana", 0.0))
                + st.get("boss_only_as", 0.0)
                + st.get("inc_skill_speed", 0.0)
                + st.get("inc_channel_skill_speed", 0.0) * 0.80
                + gg.get("inc_as", 0.0)
                + gg.get("inc_skill_speed", 0.0)
                + asc_small["inc_skill_speed"]
            )
            / 100.0,
        )
        cdb_flat_f = 1.0 + (gg.get("crit_mult_flat", 0.0) + st.get("flat_crit_dmg", 0.0)) / 100.0
        cdb_f = cdb_flat_f * (
            1.0
            + (
                st.get("inc_crit_dmg", 0.0)
                + gg.get("inc_crit_dmg", 0.0)
                + st.get("boss_only_crit_dmg", 0.0)
                + asc_small["inc_crit_dmg"]
            )
            / 100.0
        )
        crit_m_f = M.effective_crit_expectation(
            p_crit_f, 1.0, cdb_f, inevitable=(is_inev and not rt_f)
        ).damage_multiplier
        # Include elemental damage contribution so Agnar / Oro's Sacrifice / Berek's Grip aren't scored on Phys-only proxy.
        base_f_hit = 0.5 * (comb_f_min + comb_f_max)
        base_c_hit = 0.5 * (comb_c_min + comb_c_max)
        base_l_hit = 0.5 * (comb_l_min + comb_l_max)
        inc_ele_f = st.get("inc_ele", 0.0) + asc_small["inc_ele"]
        inc_f = 1.0 + (inc_com + st.get("inc_fire", 0.0) + inc_ele_f) / 100.0
        inc_c = (
            1.0
            + (inc_com + st.get("inc_cold", 0.0) + gg.get("inc_cold", 0.0) + asc_small["inc_cold"] + inc_ele_f) / 100.0
        )
        inc_l = 1.0 + (inc_com + st.get("inc_light", 0.0) + inc_ele_f) / 100.0
        extra_ele_p = (
            base_p_hit
            * (
                (gg.get("extra_fire_all", 0.0) + st.get("extra_fire_all", 0.0)) * inc_f
                + (gg.get("extra_cold_all", 0.0) + st.get("extra_cold_all", 0.0)) * inc_c
                + (
                    gg.get("extra_light_all", 0.0)
                    + st.get("extra_light_all", 0.0)
                    + (25.0 if gg.get("wind_shocked_ground", 0.0) > 0.0 else 0.0)
                )
                * inc_l
            )
            / 100.0
        )
        base_scaled_hit = (
            base_p_hit * inc_p + base_f_hit * inc_f + base_c_hit * inc_c + base_l_hit * inc_l + extra_ele_p
        )
        dps_proxy = max(1.0, base_scaled_hit * spd_m * crit_m_f)
        if mlife < f_life_fast:
            pen += 1.5 * (1.0 - mlife / f_life_fast)
        if pmh < f_pmh_fast:
            pen += 1.0 * (1.0 - pmh / f_pmh_fast)
        return (
            math.log(dps_proxy)
            + fast_eval_pmh_term(pmh, tier_norm)
            + 0.0055 * min(120.0, st.get("inc_aoe", 0.0))
            + 0.0030 * st.get("inc_ms", 0.0)
            - pen
        )

    if fixed_alloc_nodes is not None:
        alloc_nodes = sorted(fixed_alloc_nodes, key=int)
    else:
        opt = PassiveTreeOptimizer(
            tg,
            point_budget=point_budget,
            eval_fn=fast_eval,
            mandatory_targets=mandatory_t,
            min_jewel_sockets=need_js,
            max_target_dist=34,
            max_candidates=MAA_PASSIVE_OPT_MAX_CANDIDATES,
            seed=300 + (0 if tier_norm == "late" else 1),
        )
        n_sec, n_ils = int(tree_opt_rounds[0]), int(tree_opt_rounds[1])
        alloc_nodes = opt.optimize(n_sectors=n_sec, ils_rounds=n_ils).alloc_nodes
    assert not (set(alloc_nodes) & SPELL_ONLY_NOTABLES), (
        f"{bp.key} ({tier_norm}): allocated forbidden Spell-only notable(s): {set(alloc_nodes) & SPELL_ONLY_NOTABLES}"
    )

    has_blood_magic = gear_blood_magic or "51749" in alloc_nodes
    if fixed_alloc_nodes is None and has_blood_magic:
        req_str, req_dex, req_int = _compute_stage_attr_requirements(bp, tier_norm, agg, passive_blood_magic=True)
    disc_list: list[str] = sorted({str(n) for n in (disconnected_nodes or ())}, key=int)
    jewels_seq: tuple[je.Jewel, ...] = tuple(jewel_loadout) if jewel_loadout is not None else ()
    has_jewel_engine_inputs = (jewel_loadout is not None) or bool(disc_list)
    check_roll_pol = enforce_price_cap if enforce_roll_policy is None else enforce_roll_policy

    # Unconditionally validate fixed passive trees (unknown nodes, budget, and Set II connectivity!)
    if fixed_alloc_nodes is not None and not _allow_disconnected_probe:
        unknown_nids = sorted(set(alloc_nodes) - set(eff_nodes), key=int)
        if unknown_nids:
            raise ValueError(f"{bp.key} ({tier_norm}): unknown passive node(s): {unknown_nids}")
        unique_total = len(set(alloc_nodes) | set(disc_list))
        if unique_total > point_budget:
            raise ValueError(
                f"{bp.key} ({tier_norm}): passive point budget exceeded ({len(alloc_nodes)} connected + "
                f"{len(disc_list)} disconnected = {unique_total} > {point_budget})"
            )
        conn_ws2_set = set(alloc_nodes) - set(disc_list)
        if conn_ws2_set:
            seen_ws2: set[str] = {root_node}
            q_ws2: list[str] = [root_node]
            while q_ws2:
                u_n = q_ws2.pop()
                for nb_n in tg.adj.get(u_n, ()):
                    if nb_n in conn_ws2_set and nb_n not in seen_ws2:
                        seen_ws2.add(nb_n)
                        q_ws2.append(nb_n)
            unreach_ws2 = sorted(conn_ws2_set - seen_ws2, key=int)
            if unreach_ws2:
                raise ValueError(
                    f"{bp.key} ({tier_norm}): disconnected passive node(s) in Set II without authorizing jewel: "
                    f"{unreach_ws2}"
                )
        unmet_ws2_fixed = tg.unmet_unlock_constraints(set(alloc_nodes) | set(disc_list))
        if unmet_ws2_fixed:
            details_fixed = ", ".join(
                f"{nid} requires {sorted(reqs, key=int)}" for nid, reqs in unmet_ws2_fixed.items()
            )
            raise ValueError(f"{bp.key} ({tier_norm}): unmet passive unlockConstraint(s) in Set II: {details_fixed}")

    jewel_validation: je.JewelLoadoutValidation | None = None
    roll_policy_errors: list[str] = []
    if has_jewel_engine_inputs:
        total_pts_spent = len(alloc_nodes) + len(disc_list)
        if total_pts_spent > point_budget:
            raise ValueError(
                f"{bp.key} ({tier_norm}): passive point budget exceeded ({len(alloc_nodes)} connected + "
                f"{len(disc_list)} disconnected = {total_pts_spent} > {point_budget})"
            )
        dump_stats_for_pricing = frozenset({"less_mana"}) if has_blood_magic else frozenset()
        jewel_validation = je.validate_jewel_loadout(
            jewels_seq,
            tier_norm,
            alloc_nodes,
            geom,
            disconnected_nodes=disc_list,
            ascendancy_id=bp.asc_id,
            unlocked_nodes=bp.asc_nodes,
            meta_skills=MAA_META_SKILLS,
            meta_keystones=MAA_META_KEYSTONES,
            build_dump_stats=dump_stats_for_pricing,
            meta_notables=MAA_META_NOTABLES,
            good_notables=MAA_GOOD_NOTABLES,
            enforce_obtainability=enforce_jewel_obtainability,
            market_evidence=jewel_market_evidence,
        )
        active_val_errors = list(jewel_validation.errors)
        if not enforce_price_cap:
            active_val_errors = [e for e in active_val_errors if not _is_jewel_price_cap_error(e)]
        for idx_j, jw in enumerate(jewels_seq):
            if isinstance(jw, je.StandardRareJewel):
                active_val_errors.extend(validate_standard_rare_jewel_poe2db(jw))
            elif isinstance(jw, je.PrismOfBeliefJewel):
                try:
                    sk_canon = je.canonicalize_poe2_skill_name(jw.skill_name)
                except KeyError:
                    sk_canon = ""
                if sk_canon and sk_canon not in MAA_SUPPORTED_PRISM_SKILLS:
                    active_val_errors.append(f"Jewel #{idx_j} (prism_of_belief): unsupported MAA skill {sk_canon!r}")
            elif isinstance(jw, je.FleshCrucibleJewel):
                try:
                    ks_canon = geom.canonical_keystone_name(jw.keystone_name)
                except KeyError:
                    ks_canon = ""
                if ks_canon and ks_canon not in MAA_SUPPORTED_FLESH_CRUCIBLE_KEYSTONES:
                    active_val_errors.append(
                        f"Jewel #{idx_j} (flesh_crucible): keystone {ks_canon!r} is not modeled in MAA simulator"
                    )
            elif isinstance(jw, je.MegalomaniacJewel) and (enforce_price_cap or check_roll_pol):
                useful_nids = _maa_useful_notable_nids(geom)
                n_useful_mega = 0
                for raw_ref in jw.notables:
                    try:
                        c_nid = resolve_anointable_notable_nid_safe(geom, raw_ref)
                    except (KeyError, ValueError):
                        c_nid = str(raw_ref)
                    if c_nid in useful_nids:
                        n_useful_mega += 1
                max_useful = MAA_MEGALOMANIAC_MAX_USEFUL_BY_TIER.get(tier_norm, 3)
                if n_useful_mega > max_useful:
                    active_val_errors.append(
                        f"Jewel #{idx_j} (megalomaniac): {n_useful_mega} useful MAA notables exceeds "
                        f"{tier_norm} tier scarcity cap ({max_useful})"
                    )
            rp_errs = RP.validate_jewel_roll_realism(jw, tier_norm)
            roll_policy_errors.extend(rp_errs)
            if check_roll_pol:
                active_val_errors.extend(rp_errs)
        if active_val_errors:
            raise ValueError(f"{bp.key} ({tier_norm}) illegal jewel loadout: " + "; ".join(active_val_errors))

    alloc_js = [n for n in alloc_nodes if eff_nodes[n].get("isJewelSocket")]

    # An unsplit candidate uses the same tree on both weapons. The search
    # supplies explicit branches when comparing specialized weapon sets.
    ws2_nodes = sorted(ws2_nodes_override or (), key=int)
    ws1_nodes = sorted(ws1_nodes_override or (), key=int)
    use_ws1_ruin = bool(ws1_nodes) and (not bp.boss_all_ws2)
    ws1_full_nodes = sorted((set(alloc_nodes) - set(ws2_nodes)) | set(ws1_nodes), key=int)
    alloc_all_ws2 = sorted(set(alloc_nodes) | set(disc_list), key=int)
    alloc_all_ws1 = sorted(set(ws1_full_nodes) | set(disc_list), key=int)

    if (
        fixed_alloc_nodes is not None or ws2_nodes_override is not None or ws1_nodes_override is not None
    ) and not _allow_disconnected_probe:
        bad_ws2_unk = sorted(set(ws2_nodes) - set(eff_nodes), key=int)
        if bad_ws2_unk:
            raise ValueError(f"{bp.key} ({tier_norm}): unknown Set II passive node(s): {bad_ws2_unk}")
        bad_ws1_unk = sorted(set(ws1_nodes) - set(eff_nodes), key=int)
        if bad_ws1_unk:
            raise ValueError(f"{bp.key} ({tier_norm}): unknown Set I passive node(s): {bad_ws1_unk}")
        ws2_not_in_alloc = sorted(set(ws2_nodes) - set(alloc_nodes), key=int)
        if ws2_not_in_alloc:
            raise ValueError(
                f"{bp.key} ({tier_norm}): Set II node(s) not present in allocated passive tree: {ws2_not_in_alloc}"
            )
        ws_overlap = sorted(set(ws1_nodes) & set(ws2_nodes), key=int)
        if ws_overlap:
            raise ValueError(f"{bp.key} ({tier_norm}): passive node(s) assigned to both Set I and Set II: {ws_overlap}")
        shared_nodes_set = set(alloc_nodes) - set(ws2_nodes)
        ws1_in_shared = sorted(set(ws1_nodes) & shared_nodes_set, key=int)
        if ws1_in_shared:
            raise ValueError(
                f"{bp.key} ({tier_norm}): Set I exclusive node(s) already present in shared tree: {ws1_in_shared}"
            )
        # Manifold Master converts six regular points to weapon points.
        # tree-1.0.0.json:116262-116274. The overall per-set budget stays unchanged.
        max_ws_pts = M.CAMPAIGN_QUEST_PASSIVES + sum(
            int(RAW_NODES[n].get("weaponPassivePointsGranted", 0)) for n in asc_set_init
        )
        if len(ws2_nodes) > max_ws_pts:
            raise ValueError(
                f"{bp.key} ({tier_norm}): Set II weapon-set point cap exceeded ({len(ws2_nodes)} > {max_ws_pts})"
            )
        if len(ws1_nodes) > max_ws_pts:
            raise ValueError(
                f"{bp.key} ({tier_norm}): Set I weapon-set point cap exceeded ({len(ws1_nodes)} > {max_ws_pts})"
            )
        if len(alloc_all_ws2) > point_budget:
            raise ValueError(
                f"{bp.key} ({tier_norm}): Set II passive point budget exceeded ({len(alloc_all_ws2)} > {point_budget})"
            )
        if len(alloc_all_ws1) > point_budget:
            raise ValueError(
                f"{bp.key} ({tier_norm}): Set I passive point budget exceeded ({len(alloc_all_ws1)} > {point_budget})"
            )

        def _check_connected(node_set: set[str], label: str) -> None:
            if not node_set:
                return
            seen_c: set[str] = {root_node}
            q_c: list[str] = [root_node]
            while q_c:
                u_n = q_c.pop()
                for nb_n in tg.adj.get(u_n, ()):
                    if nb_n in node_set and nb_n not in seen_c:
                        seen_c.add(nb_n)
                        q_c.append(nb_n)
            unreach_c = sorted(node_set - seen_c, key=int)
            if unreach_c:
                raise ValueError(
                    f"{bp.key} ({tier_norm}): disconnected passive node(s) in {label} without authorizing jewel: "
                    f"{unreach_c}"
                )

        if ws2_nodes:
            _check_connected(shared_nodes_set - set(disc_list), "shared tree")
        if ws1_nodes:
            _check_connected(set(ws1_full_nodes) - set(disc_list), "Set I")
        unmet_ws2_eff = tg.unmet_unlock_constraints(alloc_all_ws2)
        if unmet_ws2_eff:
            details_ws2 = ", ".join(f"{nid} requires {sorted(reqs, key=int)}" for nid, reqs in unmet_ws2_eff.items())
            raise ValueError(f"{bp.key} ({tier_norm}): unmet passive unlockConstraint(s) in Set II: {details_ws2}")
        unmet_ws1_eff = tg.unmet_unlock_constraints(alloc_all_ws1)
        if unmet_ws1_eff:
            details_ws1 = ", ".join(f"{nid} requires {sorted(reqs, key=int)}" for nid, reqs in unmet_ws1_eff.items())
            raise ValueError(f"{bp.key} ({tier_norm}): unmet passive unlockConstraint(s) in Set I: {details_ws1}")
    tst, travel_nodes = parse_v3_passive_stats(
        alloc_all_ws2, eff_nodes, anoint_node=eff_anoint_nid, hulking_form=bp.hulking_form, is_dw=is_dw
    )
    tst_ws1, ws1_travel_nodes = parse_v3_passive_stats(
        alloc_all_ws1, eff_nodes, anoint_node=eff_anoint_nid, hulking_form=bp.hulking_form, is_dw=is_dw
    )
    ws1_travel_allocs = {
        tnid: (
            str(travel_allocs_override[tnid])
            if (travel_allocs_override is not None and tnid in travel_allocs_override)
            else "str"
        )
        for tnid in sorted(ws1_travel_nodes, key=int)
        if tnid in set(ws1_nodes)
    }

    # Evaluate jewels onto Set II & Set I stats
    jwl_extra: dict[str, float] = {}
    jwl_extra_ws1: dict[str, float] = {}
    prism_bonuses: dict[str, int] = {}
    independent_keystones: set[str] = set()
    active_keystones_ws2: set[str] = {geom.keystone_nid_to_name[n] for n in alloc_all_ws2 if n in geom.keystones}
    active_keystones_ws1: set[str] = {geom.keystone_nid_to_name[n] for n in alloc_all_ws1 if n in geom.keystones}
    active_keystones: set[str] = active_keystones_ws2
    if not gear_blood_magic and ("51749" in alloc_all_ws2) != ("51749" in alloc_all_ws1):
        raise ValueError("Blood Magic differs between weapon sets; cannot replay a single sustain model")
    if gear_blood_magic:
        independent_keystones.add("Blood Magic")
        active_keystones_ws2.add("Blood Magic")
        active_keystones_ws1.add("Blood Magic")

    fc_dmg_m = fc_def_m = fc_life_m = fc_mana_m = fc_ms_m = fc_spirit_m = 1.0
    megalomaniac_granted: list[str] = []
    megalomaniac_duplicates: list[str] = []
    time_lost_evals: list[dict[str, object]] = []
    atd_evals: list[dict[str, object]] = []
    tl_travel_ratio_ws2: dict[str, float] = {}

    if jewels_seq:
        alloc_all_ws2_set = set(alloc_all_ws2)
        alloc_all_ws1_set = set(alloc_all_ws1)

        def _node_stats_no_travel(nid: str) -> dict[str, float]:
            s1, _ = parse_v3_passive_stats([nid], eff_nodes, anoint_node=None, hulking_form=False, is_dw=is_dw)
            return {k: v for k, v in s1.items() if abs(v) > 1e-9}

        for jw in jewels_seq:
            if jw.corrupt_implicit is not None:
                _apply_jewel_stat_delta(tst, jwl_extra, jw.corrupt_implicit.key, jw.corrupt_implicit.value)
                _apply_jewel_stat_delta(tst_ws1, jwl_extra_ws1, jw.corrupt_implicit.key, jw.corrupt_implicit.value)
            if isinstance(jw, je.ControlledMetamorphosisJewel):
                for rk, rv in jw.resistance_deltas().items():
                    _apply_jewel_stat_delta(tst, jwl_extra, rk, rv)
                    _apply_jewel_stat_delta(tst_ws1, jwl_extra_ws1, rk, rv)
            elif isinstance(jw, je.PrismOfBeliefJewel):
                sk_canon = je.canonicalize_poe2_skill_name(jw.skill_name)
                lv_key, _ = MAA_SUPPORTED_PRISM_SKILLS[sk_canon]
                prism_bonuses[lv_key] = prism_bonuses.get(lv_key, 0) + int(jw.level_bonus)
            elif isinstance(jw, je.FleshCrucibleJewel):
                _fc_ks = geom.canonical_keystone_name(jw.keystone_name)
                independent_keystones.add(_fc_ks)
                active_keystones_ws2.add(_fc_ks)
                active_keystones_ws1.add(_fc_ks)
                p_mult = jw.penalty_multiplier()
                if jw.penalty_type == "less_damage":
                    fc_dmg_m *= p_mult
                elif jw.penalty_type == "less_defences":
                    fc_def_m *= p_mult
                elif jw.penalty_type == "less_life":
                    fc_life_m *= p_mult
                elif jw.penalty_type == "less_mana":
                    fc_mana_m *= p_mult
                elif jw.penalty_type == "less_ms":
                    fc_ms_m *= p_mult
                elif jw.penalty_type == "less_spirit":
                    fc_spirit_m *= p_mult
            elif isinstance(jw, je.MegalomaniacJewel):
                meval2 = je.evaluate_megalomaniac(jw, alloc_all_ws2_set, geom, amulet_anoint=eff_anoint_nid)
                megalomaniac_granted.extend(meval2.newly_granted_notables)
                megalomaniac_duplicates.extend(meval2.duplicate_notables)
                if meval2.newly_granted_nids:
                    m_st2, _ = parse_v3_passive_stats(
                        list(meval2.newly_granted_nids), eff_nodes, anoint_node=None, hulking_form=False, is_dw=is_dw
                    )
                    for k, v in m_st2.items():
                        if abs(v) > 1e-9:
                            tst[k] = tst.get(k, 0.0) + v
                meval1 = je.evaluate_megalomaniac(jw, alloc_all_ws1_set, geom, amulet_anoint=eff_anoint_nid)
                if meval1.newly_granted_nids:
                    m_st1, _ = parse_v3_passive_stats(
                        list(meval1.newly_granted_nids), eff_nodes, anoint_node=None, hulking_form=False, is_dw=is_dw
                    )
                    for k, v in m_st1.items():
                        if abs(v) > 1e-9:
                            tst_ws1[k] = tst_ws1.get(k, 0.0) + v
            elif isinstance(jw, je.AgainstTheDarknessJewel):
                aeval2 = je.evaluate_against_the_darkness(jw, alloc_all_ws2_set, geom)
                for k, v in aeval2.stat_totals.items():
                    _apply_jewel_stat_delta(tst, jwl_extra, k, v)
                aeval1 = je.evaluate_against_the_darkness(jw, alloc_all_ws1_set, geom)
                for k, v in aeval1.stat_totals.items():
                    _apply_jewel_stat_delta(tst_ws1, jwl_extra_ws1, k, v)
                atd_evals.append(
                    {
                        "socket_nid": jw.socket_nid,
                        "small_count": aeval2.small_count,
                        "notable_count": aeval2.notable_count,
                        "stat_totals": {k: round(v, 4) for k, v in sorted(aeval2.stat_totals.items())},
                    }
                )
            elif isinstance(jw, je.HeartOfTheWellJewel):
                for k, v in je.evaluate_heart_of_the_well(jw).items():
                    _apply_jewel_stat_delta(tst, jwl_extra, k, v)
                    _apply_jewel_stat_delta(tst_ws1, jwl_extra_ws1, k, v)
            elif isinstance(jw, je.StandardRareJewel):
                for mod in jw.mods:
                    _apply_jewel_stat_delta(tst, jwl_extra, mod.stat_key, mod.value)
                    _apply_jewel_stat_delta(tst_ws1, jwl_extra_ws1, mod.stat_key, mod.value)
            elif isinstance(jw, je.TimeLostJewel):
                teval2 = je.evaluate_time_lost_effects(jw, alloc_all_ws2_set, geom, _node_stats_no_travel)
                for k, v in teval2.total_stat_deltas.items():
                    _apply_jewel_stat_delta(tst, jwl_extra, k, v)
                teval1 = je.evaluate_time_lost_effects(jw, alloc_all_ws1_set, geom, _node_stats_no_travel)
                for k, v in teval1.total_stat_deltas.items():
                    _apply_jewel_stat_delta(tst_ws1, jwl_extra_ws1, k, v)
                s_ratio = jw.net_small_effect_pct / 100.0
                if abs(s_ratio) > 1e-12:
                    for tnid in travel_nodes:
                        if tnid in teval2.small_nodes and not geom.is_attribute_passive(tnid):
                            tl_travel_ratio_ws2[tnid] = tl_travel_ratio_ws2.get(tnid, 0.0) + s_ratio

    has_blood_magic = "Blood Magic" in active_keystones or "51749" in alloc_all_ws2
    has_gb_ws2 = ("Giant's Blood" in active_keystones_ws2) or (GIANTS_BLOOD_NODE in alloc_all_ws2)
    has_gb_ws1 = ("Giant's Blood" in active_keystones_ws1) or (GIANTS_BLOOD_NODE in alloc_all_ws1)
    has_gb_allocated = has_gb_ws2
    if want_giants_blood and not has_gb_ws2:
        raise ValueError(
            f"{bp.key} ({tier_norm}): Giant's Blood requested or 2H+offhand equipped without allocating "
            f"keystone node {GIANTS_BLOOD_NODE} (Giant's Blood) on Set II."
        )
    if want_giants_blood and (ws1_nodes or ws2_nodes) and not has_gb_ws1:
        raise ValueError(
            f"{bp.key} ({tier_norm}): Giant's Blood keystone node {GIANTS_BLOOD_NODE} must also be allocated on Set I "
            "(validated independently of Set II)."
        )
    if has_gb_allocated and not eff_giants_blood:
        eff_giants_blood = True
        agg = v3items.aggregate_v3_loadout(items, weapon_attr_red_pct=eff_weapon_attr_red, giants_blood=True)
        gg = agg["global"]
        mh_local = dict(agg.get("mh_local") or {})
        oh_local = dict(agg.get("oh_local") or {})
        req_str, req_dex, req_int = _compute_stage_attr_requirements(
            bp, tier_norm, agg, passive_blood_magic=has_blood_magic
        )
    elif not has_gb_allocated and eff_giants_blood:
        eff_giants_blood = False

    # 3. Deterministic travel attribute allocation (incl. Maraketh Artefacts +15% Strength!)
    maraketh_pct_str = 15.0 if eff_maraketh_artefacts else 0.0
    less_attr_m = math.exp(tst.get("less_attr_log", 0.0))
    pm_s = max(0.1, (1.0 + (tst["pct_attr"] + tst.get("pct_str", 0.0) + maraketh_pct_str) / 100.0) * less_attr_m)
    pm_d = max(0.1, (1.0 + (tst["pct_attr"] + tst.get("pct_dex", 0.0)) / 100.0) * less_attr_m)
    pm_i = max(0.1, (1.0 + (tst["pct_attr"] + tst.get("pct_int", 0.0)) / 100.0) * less_attr_m)
    cur_s = (cb_s + tst["str"] + gg.get("str", 0.0)) * pm_s
    cur_d = (cb_d + tst["dex"] + gg.get("dex", 0.0)) * pm_d
    cur_i = (cb_i + tst["int"] + gg.get("int", 0.0)) * pm_i
    travel_allocs: dict[str, str] = {}
    if travel_allocs_override is not None:
        for tnid in sorted(travel_nodes, key=int):
            ch = travel_allocs_override[tnid]
            travel_allocs[tnid] = ch
            tr_step = 5.0 * max(0.0, 1.0 + tl_travel_ratio_ws2.get(tnid, 0.0))
            if ch == "str":
                cur_s += tr_step * pm_s
            elif ch == "dex":
                cur_d += tr_step * pm_d
            elif ch == "int":
                cur_i += tr_step * pm_i
    else:
        for tnid in sorted(travel_nodes, key=int):
            tr_step = 5.0 * max(0.0, 1.0 + tl_travel_ratio_ws2.get(tnid, 0.0))
            if cur_s < req_str:
                travel_allocs[tnid] = "str"
                cur_s += tr_step * pm_s
            elif cur_d < req_dex:
                travel_allocs[tnid] = "dex"
                cur_d += tr_step * pm_d
            elif cur_i < req_int:
                travel_allocs[tnid] = "int"
                cur_i += tr_step * pm_i
            else:
                travel_allocs[tnid] = "str"
                cur_s += tr_step * pm_s
    tot_str, tot_dex, tot_int = math.floor(cur_s), math.floor(cur_d), math.floor(cur_i)
    assert tot_str >= req_str and tot_dex >= req_dex and tot_int >= req_int, (
        f"{bp.key} ({tier_norm}): attr shortfall {tot_str}/{tot_dex}/{tot_int} vs {req_str}/{req_dex}/{req_int}"
    )
    # Validate optional distinct Weapon1 swap item (e.g. WS1 Oro's Sacrifice: Lv54, 62 Str, 44 Dex)
    _ws1_item = next((it for it in items if it.slot == "Weapon1"), None)
    if _ws1_item is not None:
        _ws1_mult = 3.0 if eff_giants_blood else 1.0
        _ws1_scale = max(0.0, 1.0 - eff_weapon_attr_red / 100.0)
        _ws1_req_s = math.floor(_ws1_item.req_str * _ws1_mult * _ws1_scale)
        _ws1_req_d = math.floor(_ws1_item.req_dex * _ws1_mult * _ws1_scale)
        _ws1_req_i = math.floor(_ws1_item.req_int * _ws1_mult * _ws1_scale)
        assert char_lv >= int(_ws1_item.req_lv), (
            f"{bp.key} ({tier_norm}): WS1 {_ws1_item.name} requires Lv{_ws1_item.req_lv} > Lv{char_lv}"
        )
        assert tot_str >= _ws1_req_s and tot_dex >= _ws1_req_d and tot_int >= _ws1_req_i, (
            f"{bp.key} ({tier_norm}): WS1 {_ws1_item.name} attr shortfall "
            f"{tot_str}/{tot_dex}/{tot_int} vs {_ws1_req_s}/{_ws1_req_d}/{_ws1_req_i}"
        )

    if jewels_seq:
        alloc_all_ws2_set = set(alloc_all_ws2)

        for jw in jewels_seq:
            if isinstance(jw, je.TimeLostJewel):
                # Selectable Attribute travel passives (`isGenericAttribute`) are NOT Small Passive
                # Skills (`Keywords.txt:2708-2711`, `CalcSetup.lua:225-231, 394`), so `evaluate_time_lost_effects`
                # excludes them from `small_nodes` and never scales their selected +5 attribute.
                teval_full = je.evaluate_time_lost_effects(jw, alloc_all_ws2_set, geom, _node_stats_no_travel)
                time_lost_evals.append(
                    {
                        "socket_nid": jw.socket_nid,
                        "base_type": jw.base_type,
                        "radius_tier": jw.radius_tier,
                        "small_count": teval_full.small_count,
                        "notable_count": teval_full.notable_count,
                        "net_small_effect_pct": teval_full.net_small_effect_pct,
                        "net_notable_effect_pct": teval_full.net_notable_effect_pct,
                        "total_stat_deltas": {k: round(v, 4) for k, v in sorted(teval_full.total_stat_deltas.items())},
                    }
                )

    # 4. Defenses via `core.mechanics.base_stats` & `core.sustain_combat.compute_defense_summary`
    #    (Handles Cloak of Flame pre-Armour Phys->Fire shift, pre-res Armour->Ele, full 3-part Rakiata's Lesson,
    #     zero Expedition Boons -45% Ele Res, and Sand in the Eyes self-Blind!)
    base_stats = M.base_stats(char_lv, tot_str, tot_dex, tot_int)

    def _life_for_set(stats, strength):
        if "Chaos Inoculation" in active_keystones:
            return 1.0
        # Giant's Blood (`32349`, `tree-1.0.0.json`): inherent Life granted by Strength is halved (`2 -> 1` per Str).
        base_str_life = M.base_stats(char_lv, strength).life - (int(strength) if eff_giants_blood else 0)
        return (
            (base_str_life + stats["flat_life"] + gg.get("flat_life", 0.0) + eff_asc_flat_life + camp_flat_life)
            * max(0.1, 1.0 + (stats["pct_life"] + gg.get("pct_life", 0.0) + camp_pct_life) / 100.0)
            * (1.0 + bp.asc_more_life)
            * math.exp(stats.get("less_life_log", 0.0))
            * fc_life_m
        )

    max_life = _life_for_set(tst, tot_str)

    tot_inc_es = tst["inc_es"] + gg.get("inc_es", 0.0) + asc_small["inc_es"] + camp_kaom_def
    spec_es = (agg["body_local_evasion"] / 12.0) if tst["spectral_ward"] > 0 else 0.0
    max_es = (
        agg["body_local_es"] * max(0.2, 1.0 + (tot_inc_es + tst.get("body_es_pct", 0.0)) / 100.0)
        + ((agg["gear_local_es"] - agg["body_local_es"]) + gg.get("global_flat_es", 0.0) + spec_es)
        * max(0.2, 1.0 + tot_inc_es / 100.0)
    ) * fc_def_m

    mota_def = 45.0 if (tst["champ_theopolis"] > 0 and tst["champ_sarn"] > 0) else 0.0
    tot_inc_ev = (
        tst["inc_evasion"]
        + gg.get("inc_evasion", 0.0)
        + asc_small["inc_evasion"]
        + camp_kaom_def
        + (mota_def if mota_def else (30.0 if tst["champ_sarn"] > 0 else 0.0))
    )
    # Subterfuge Mask (`tree-1.0.0.json` 55193): PoE2 1.0 grants +1 Evasion per 1 Item ES on Equipped Helmet (NOT +2!)
    sub_ev = (1.0 * agg["helm_local_es"]) if tst["subterfuge_mask"] > 0 else 0.0
    ev_flat_other = (
        base_stats.evasion
        + (agg["gear_local_evasion"] - agg["body_local_evasion"])
        + gg.get("global_flat_ev", 0.0)
        + tst["flat_evasion"]
        + sub_ev
    )
    raw_ev = (
        (
            agg["body_local_evasion"] * max(0.2, 1.0 + (tot_inc_ev + tst.get("body_evasion_pct", 0.0)) / 100.0)
            + ev_flat_other * max(0.2, 1.0 + tot_inc_ev / 100.0)
        )
        * math.exp(tst.get("less_evasion_log", 0.0))
        * fc_def_m
    )

    # Sand in the Eyes (25619): self-Blind (-20% less Accuracy & Evasion) unless immune (Hinekora's Sight / corrupt implicit)
    cannot_be_blinded = (gg.get("cannot_be_blinded", 0.0) > 0) or (jwl_extra.get("cannot_be_blinded", 0.0) > 0)
    self_blind_active = (tst.get("self_blind_on_blind_hit", 0.0) > 0) and (not cannot_be_blinded)
    self_blind_mult = (1.0 - SC.BLIND_LESS_EV_ACC_FRAC) if self_blind_active else 1.0
    eff_ev = raw_ev * self_blind_mult

    tot_inc_ar = (
        tst["inc_armour"]
        + gg.get("inc_armour", 0.0)
        + asc_small["inc_armour"]
        + camp_kaom_def
        + (mota_def if mota_def else (30.0 if tst["champ_theopolis"] > 0 else 0.0))
    )
    if "Iron Reflexes" in active_keystones:
        # PoE2 1.0 `Stat Conversion` (`Keywords.txt`): base/flat Evasion converts to Armour BEFORE % increased Armour,
        # scaling ONLY with Armour % modifiers (NOT Evasion % modifiers!).
        body_ar_base = agg["body_local_armour"] + agg["body_local_evasion"]
        other_ar_base = (
            (agg["gear_local_armour"] - agg["body_local_armour"])
            + gg.get("global_flat_ar", 0.0)
            + tst["flat_armour"]
            + ev_flat_other
        )
        armour = (
            (
                body_ar_base
                * max(0.2, 1.0 + (tot_inc_ar + tst["body_armour_pct"]) / 100.0)
                * (1.50 if bp.stone_skin else 1.0)
                + other_ar_base * max(0.2, 1.0 + tot_inc_ar / 100.0)
            )
            * math.exp(tst.get("less_armour_log", 0.0))
            * fc_def_m
        )
        eff_ev = 0.0
    else:
        armour = (
            (
                agg["body_local_armour"]
                * max(0.2, 1.0 + (tot_inc_ar + tst["body_armour_pct"]) / 100.0)
                * (1.50 if bp.stone_skin else 1.0)
                + (
                    (agg["gear_local_armour"] - agg["body_local_armour"])
                    + gg.get("global_flat_ar", 0.0)
                    + tst["flat_armour"]
                )
                * max(0.2, 1.0 + tot_inc_ar / 100.0)
            )
            * math.exp(tst.get("less_armour_log", 0.0))
            * fc_def_m
        )

    eb_es_to_mana = max_es if "Eldritch Battery" in active_keystones else 0.0
    if "Eldritch Battery" in active_keystones:
        max_es = 0.0
    raw_max_mana = (
        (base_stats.mana + tst.get("flat_mana", 0.0) + gg.get("flat_mana", 0.0))
        * max(0.1, 1.0 + (camp_pct_mana + tst.get("pct_mana", 0.0)) / 100.0)
        * math.exp(tst.get("less_mana_log", 0.0))
        * fc_mana_m
    ) + eb_es_to_mana
    if has_blood_magic:
        raw_max_mana = 0.0

    raw_fire_total = tst["fire_res"] + gg.get("fire_res", 0.0)
    raw_cold_total = tst["cold_res"] + gg.get("cold_res", 0.0)
    raw_light_total = tst["light_res"] + gg.get("light_res", 0.0)
    raw_chaos = tst["chaos_res"] + gg.get("chaos_res", 0.0)
    raw_fire = raw_fire_total - ele_res_pen
    raw_cold = raw_cold_total - ele_res_pen
    raw_light = raw_light_total - ele_res_pen

    # Base Soul Tether (`Soul_Tether.txt:68-72`) drains 5% max ES/s out of combat (`es_degen_pct_per_sec > 0`),
    # so static ES before combat hits is 0 unless cultivated to replace the ES drain or offset by Life Regen -> ES!
    es_degen_pct = gg.get("es_degen_pct_per_sec", 0.0) + gg.get("es_degen_pct", 0.0)
    soul_tether_active = gg.get("soul_tether", 0.0) > 0.0
    es_rec_rate_m = 1.0 + gg.get("inc_es_recovery_rate", 0.0) / 100.0
    life_regen_to_es = gg.get("life_regen_to_es", 0.0) > 0.0
    static_es_for_hits = 0.0 if (es_degen_pct > 0.0 and not life_regen_to_es) else max_es

    # Mind Over Matter (100%) + Chakra of Thought (29306, 8% Damage taken from Mana before Life); 0% under Blood Magic
    mom_pct_eff = (
        0.0
        if has_blood_magic
        else (100.0 if "Mind Over Matter" in active_keystones else min(100.0, float(tst.get("mom_pct", 0.0))))
    )
    max_fire_base = min(90.0, 75.0 + tst["max_fire_res"] + gg.get("max_fire_res", 0.0))
    max_cold_base = min(90.0, 75.0 + tst["max_cold_res"] + gg.get("max_cold_res", 0.0))
    max_light_base = min(90.0, 75.0 + tst["max_light_res"] + gg.get("max_light_res", 0.0))
    def_sum = SC.compute_defense_summary(
        level=char_lv,
        life=max_life,
        energy_shield=static_es_for_hits,
        armour=armour,
        evasion=eff_ev,
        raw_fire_res_pct=raw_fire_total,
        raw_cold_res_pct=raw_cold_total,
        raw_light_res_pct=raw_light_total,
        raw_chaos_res_pct=raw_chaos,
        max_fire_res_pct=max_fire_base,
        max_cold_res_pct=max_cold_base,
        max_light_res_pct=max_light_base,
        max_chaos_res_pct=min(90.0, 75.0 + tst.get("max_chaos_res", 0.0) + gg.get("max_chaos_res", 0.0)),
        armour_applies_to_ele_pct=tst.get("armour_to_ele", 0.0) + gg.get("armour_to_ele", 0.0),
        deflection_pct_of_evasion=tst["ev_to_deflect"] + gg.get("ev_to_deflection_pct", 0.0),
        phys_taken_as_fire_pct=gg.get("phys_taken_as_fire", 0.0),
        chaos_inoculation=("Chaos Inoculation" in active_keystones),
        mind_over_matter_pct=mom_pct_eff,
        available_mana=raw_max_mana,
        lucky_deflect=("Glancing Blows" in active_keystones),
        campaign_choices=camp_choices if bp.karui_lesson in ("kaom", "rakiata") else None,
        monster_level=82,
    )
    net_fire = def_sum.net_fire_res_pct
    net_cold = def_sum.net_cold_res_pct
    net_light = def_sum.net_light_res_pct
    net_chaos = def_sum.net_chaos_res_pct
    min_ch_req = 35.0 if tier_norm == "early" else 75.0
    assert net_fire >= 75.0 and net_cold >= 75.0 and net_light >= 75.0 and net_chaos >= min_ch_req, (
        f"{bp.key} ({tier_norm}): Uncapped Res {net_fire}/{net_cold}/{net_light}/{net_chaos} "
        f"(raw {raw_fire:.1f}/{raw_cold:.1f}/{raw_light:.1f}/{raw_chaos:.1f})"
    )
    if (
        bp.key == "master_at_arms_blood_sand_sword"
        and has_blood_magic
        and gg.get("blood_price_pct", 0.0) > 0.0
        and "Chaos Inoculation" not in active_keystones
    ):
        assert raw_chaos >= 86.0 - 1e-9, (
            f"{bp.key} ({tier_norm}): Blood Price raw Chaos Res {raw_chaos:.1f}% < 86.0% overcap gate!"
        )

    # Separate configured Pinnacle 3% Ele Pen defense report (preserving original unpenetrated static floor definition!)
    def_sum_pen = SC.compute_defense_summary(
        level=char_lv,
        life=max_life,
        energy_shield=static_es_for_hits,
        armour=armour,
        evasion=eff_ev,
        raw_fire_res_pct=raw_fire_total,
        raw_cold_res_pct=raw_cold_total,
        raw_light_res_pct=raw_light_total,
        raw_chaos_res_pct=raw_chaos,
        max_fire_res_pct=min(90.0, 75.0 + tst["max_fire_res"] + gg.get("max_fire_res", 0.0)),
        max_cold_res_pct=min(90.0, 75.0 + tst["max_cold_res"] + gg.get("max_cold_res", 0.0)),
        max_light_res_pct=min(90.0, 75.0 + tst["max_light_res"] + gg.get("max_light_res", 0.0)),
        max_chaos_res_pct=min(90.0, 75.0 + tst.get("max_chaos_res", 0.0) + gg.get("max_chaos_res", 0.0)),
        armour_applies_to_ele_pct=tst.get("armour_to_ele", 0.0) + gg.get("armour_to_ele", 0.0),
        deflection_pct_of_evasion=tst["ev_to_deflect"] + gg.get("ev_to_deflection_pct", 0.0),
        phys_taken_as_fire_pct=gg.get("phys_taken_as_fire", 0.0),
        chaos_inoculation=("Chaos Inoculation" in active_keystones),
        mind_over_matter_pct=mom_pct_eff,
        available_mana=raw_max_mana,
        lucky_deflect=("Glancing Blows" in active_keystones),
        campaign_choices=camp_choices if bp.karui_lesson in ("kaom", "rakiata") else None,
        monster_level=82,
        monster_profile="pinnacle",
        include_boss_ele_pen=True,
    )
    pinnacle_pen_phys_mh = def_sum_pen.phys_max_hit
    pinnacle_pen_ele_mh = def_sum_pen.ele_max_hit
    pinnacle_pen_chaos_mh = 999_999_999.0 if "Chaos Inoculation" in active_keystones else def_sum_pen.chaos_max_hit

    static_phys_mh = def_sum.phys_max_hit
    static_ele_mh = def_sum.ele_max_hit
    static_chaos_mh = 999_999_999.0 if "Chaos Inoculation" in active_keystones else def_sum.chaos_max_hit
    add_pdr = min(0.90, max(0.0, gg.get("phys_dr_pct", 0.0) / 100.0))
    ptal_static_pct = max(0.0, min(100.0, gg.get("phys_taken_as_light", 0.0)))
    boar_dr_pct = max(0.0, min(25.0, gg.get("boar_dr_pct", 0.0)))
    ar_chaos_eff = max(0.0, float(tst.get("armour_to_chaos", 0.0) + gg.get("armour_to_chaos", 0.0)))
    if add_pdr > 0.0 or ptal_static_pct > 0.0 or boar_dr_pct > 0.0 or ar_chaos_eff > 0.0:
        ptaf = max(0.0, min(1.0, gg.get("phys_taken_as_fire", 0.0) / 100.0))
        ptal = max(0.0, min(1.0 - ptaf, ptal_static_pct / 100.0))
        conv_dict: dict[str, float] = {}
        if ptaf > 0.0:
            conv_dict["fire"] = ptaf
        if ptal > 0.0:
            conv_dict["lightning"] = ptal
        conv_p = {"physical": conv_dict} if conv_dict else None
        ar_ele_eff = (
            tst.get("armour_to_ele", 0.0)
            + gg.get("armour_to_ele", 0.0)
            + (15.0 if bp.karui_lesson == "rakiata" else 0.0)
        )
        dp_base = M.DefenceProfile(
            life=max_life,
            energy_shield=static_es_for_hits,
            armour=armour,
            armour_applies_to_ele_pct=ar_ele_eff,
            armour_applies_to_chaos_pct=ar_chaos_eff,
            flat_dr={"physical": add_pdr},
            fire_res=net_fire / 100.0,
            cold_res=net_cold / 100.0,
            lightning_res=net_light / 100.0,
            chaos_res=net_chaos / 100.0,
            chaos_inoculation=("Chaos Inoculation" in active_keystones),
        )
        _boar_mh_m = 1.0 / max(0.5, 1.0 - boar_dr_pct / 100.0)
        static_phys_mh = M.shifted_max_hit("physical", dp_base, hit_conversions=conv_p) * _boar_mh_m
        pinnacle_pen_phys_mh = (
            M.shifted_max_hit("physical", dp_base, hit_conversions=conv_p, enemy_pen_pct=3.0) * _boar_mh_m
        )
        if ar_chaos_eff > 0.0 and "Chaos Inoculation" not in active_keystones:
            static_chaos_mh = M.shifted_max_hit("chaos", dp_base, enemy_pen_pct=0.0) * _boar_mh_m
            pinnacle_pen_chaos_mh = M.shifted_max_hit("chaos", dp_base, enemy_pen_pct=0.0) * _boar_mh_m
        if boar_dr_pct > 0.0:
            static_ele_mh *= _boar_mh_m
            pinnacle_pen_ele_mh *= _boar_mh_m
            if ar_chaos_eff <= 0.0 and "Chaos Inoculation" not in active_keystones:
                static_chaos_mh *= _boar_mh_m
                pinnacle_pen_chaos_mh *= _boar_mh_m
    ehp_norm = def_sum.phys_ehp
    if _ehp_only_probe:
        _deflect_eff_p = max(0.0, min(100.0, 40.0 + float(gg.get("deflection_dmg_prevented_pct", 0.0))))
        _ptaf_p = float(gg.get("phys_taken_as_fire", 0.0))
        _ptal_p = float(gg.get("phys_taken_as_light", 0.0))
        _pdr_p = float(gg.get("phys_dr_pct", 0.0))
        _pob_ehp_p = estimate_pob_total_ehp(
            life=max_life,
            es=static_es_for_hits,
            armour=armour,
            evade_chance_pct=def_sum.evade_chance * 100.0,
            deflect_chance_pct=def_sum.deflect_chance * 100.0,
            fire_res_pct=net_fire,
            cold_res_pct=net_cold,
            light_res_pct=net_light,
            chaos_res_pct=net_chaos,
            phys_taken_as_fire_pct=_ptaf_p,
            phys_taken_as_light_pct=_ptal_p,
            armour_applies_to_ele_pct=float(def_sum.armour_applies_to_ele_pct),
            flat_phys_dr_pct=_pdr_p,
            deflect_effect_pct=_deflect_eff_p,
            chaos_inoculation=("Chaos Inoculation" in active_keystones),
        ) * (1.0 / max(0.5, 1.0 - boar_dr_pct / 100.0))
        return {"defenses": {"pob_total_ehp_est": round(_pob_ehp_p, 2)}}

    # 5. Spirit Budget (100 Campaign Spirit + gear + jewels; zero Expedition Boons!; host-grouped Lua rounding)
    cons_spirit_inc = 10.0 if eff_consideration_spirit else 0.0
    total_spirit = math.floor(
        (float(camp_rewards.spirit) + gg.get("spirit", 0.0) + jwl_extra.get("flat_spirit", 0.0))
        * (1.0 + (asc_small["inc_spirit"] + cons_spirit_inc) / 100.0)
        * fc_spirit_m
    )
    sp_res_eff_div = max(0.2, 1.0 + tst.get("spirit_res_eff", 0.0) / 100.0)
    sp_mult = 1.0 / sp_res_eff_div

    def _lua_round(x: float) -> int:
        return math.floor(x + 0.5)

    sp_used = 0
    active_spirit_gems: list[str] = []
    # Chase-only Portent/Lament/Absent Amulets grant 0-Spirit skills (`grantedSkillsHaveNoReservation = true`).
    free_sp_blink = gg.get("free_spirit_blink", 0.0) > 0.0
    free_sp_hob = gg.get("free_spirit_hob", 0.0) > 0.0
    free_sp_coc = gg.get("free_spirit_coc", 0.0) > 0.0
    has_coming_calamity = gg.get("coming_calamity_triherald", 0.0) > 0.0
    enemies_zero_ele_res = gg.get("enemies_zero_ele_res", 0.0) > 0.0
    surrounded_boss_active = (
        max(gg.get("surrounded_fewer_enemies", 0.0), gg.get("fewer_enemies_surrounded", 0.0)) >= 4.0
    )
    for h in bp.heralds:
        if h == "Herald of Blood" and free_sp_hob:
            active_spirit_gems.append(h)
        else:
            # Priority-1 `poe2db.tw/us/The_Coming_Calamity`: grants Lv14 Heralds with NORMAL Spirit reservation!
            sp_used += _lua_round(30.0 * sp_mult)
            active_spirit_gems.append(h)
    if free_sp_hob and "Herald of Blood" not in active_spirit_gems:
        active_spirit_gems.append("Herald of Blood")
    _cc_active_heralds = (
        sum(1 for _cc_h in ("Herald of Ash", "Herald of Ice", "Herald of Thunder") if _cc_h in active_spirit_gems)
        if has_coming_calamity
        else 0
    )
    # 0-Spirit item-granted persistent skills (`Atziri's Acuity`, `Birth of Fury`)
    has_herald_royal_queen = (
        gg.get("has_herald_royal_queen", 0.0) > 0.0 or gg.get("granted_skill_herald_of_the_royal_queen", 0.0) > 0.0
    )
    if has_herald_royal_queen:
        active_spirit_gems.append("Herald of the Royal Queen")
    has_flamewalker = gg.get("has_flamewalker", 0.0) > 0.0 or gg.get("granted_skill_flamewalker", 0.0) > 0.0
    if has_flamewalker:
        active_spirit_gems.append("Flamewalker")
    # Chase Absent Amulet: 0-Spirit Lv12 Cast on Critical (+ Comet)
    use_coc_comet = bool(free_sp_coc)
    if use_coc_comet:
        active_spirit_gems.append("Cast on Critical")
    sp_preset = (bp.spirit_preset or "").strip().lower()
    sp_preset_toks = set(sp_preset.split("_")) if sp_preset else set()
    want_wb_sp = ("wb" in sp_preset_toks) if sp_preset else True
    wb_q = M.get_skill_quality_effects("War Banner", 20, gemling_quality=False)
    wb_res_eff_pct = float(wb_q.get("base_reservation_efficiency_+%", 10))
    wb_sp = _lua_round(30.0 * sp_mult / (1.0 + wb_res_eff_pct / 100.0))
    use_war_banner = want_wb_sp and (sp_used + wb_sp <= total_spirit)
    if use_war_banner:
        sp_used += wb_sp
        active_spirit_gems.append("War Banner")
    # Dread Banner (`data/poe2db_1.0/Dread_Banner.txt`): 30 Spirit base, 20Q = +10% inc Reservation Efficiency -> 27 Spirit.
    want_db_sp = bool(sp_preset) and (
        "dread" in sp_preset or sp_preset.startswith("db_") or "_db_" in sp_preset or sp_preset.endswith("_db")
    )
    db_sp = _lua_round(30.0 * sp_mult / 1.10)
    use_dread_banner = want_db_sp and (sp_used + db_sp <= total_spirit)
    if use_dread_banner:
        sp_used += db_sp
        active_spirit_gems.append("Dread Banner")
    # Wind Dancer (`data/poe2db_1.0/Wind_Dancer.txt`): 30 Spirit base, 3 max stages x 10% more Evasion Rating per stage.
    want_wd_sp = bool(sp_preset) and (
        "wind_dancer" in sp_preset or sp_preset.startswith("wd_") or "_wd_" in sp_preset or sp_preset.endswith("_wd")
    )
    wd_sp = _lua_round(30.0 * sp_mult)
    use_wind_dancer = want_wd_sp and (sp_used + wd_sp <= total_spirit)
    if use_wind_dancer:
        sp_used += wd_sp
        active_spirit_gems.append("Wind Dancer")
    # Defiance Banner (`data/poe2db_1.0/Defiance_Banner.txt:12-30`): 30 Spirit base, 20Q = +10% inc Res Eff -> 27 Spirit.
    want_dfb_sp = bool(bp.use_defiance_banner) or ("dfb" in sp_preset_toks) or ("defiance" in sp_preset)
    dfb_sp = _lua_round(30.0 * sp_mult / 1.10)
    use_defiance_banner = want_dfb_sp and (sp_used + dfb_sp <= total_spirit)
    if use_defiance_banner:
        sp_used += dfb_sp
        active_spirit_gems.append("Defiance Banner")
    # Blink (`data/poe2db_1.0/Blink.txt:12-31, 54-105`): 60 Spirit (0 Spirit via Chase Portent Amulet), Must be active in both Weapon Sets, Lv8 min (48 Int).
    want_blink_sp = bool(bp.use_blink) or ("blink" in sp_preset_toks) or free_sp_blink
    blink_sp = 0 if free_sp_blink else _lua_round(60.0 * sp_mult)
    blink_lv = 0
    _blink_cap_lv = {"early": 17, "mid": 19, "late": 19, "chase": 20}[tier_norm]
    if want_blink_sp and char_lv >= 26 and (free_sp_blink or tot_int >= 48) and (sp_used + blink_sp <= total_spirit):
        if free_sp_blink:
            blink_lv = 11
        else:
            legal_bl = [
                lv
                for lv, row in BLINK_FULL.items()
                if lv <= _blink_cap_lv and tot_int >= int(row["int"]) and GM.GEM_REQ_LV[lv] <= char_lv
            ]
            if legal_bl:
                blink_lv = max(legal_bl)
    use_blink = blink_lv >= 8
    if use_blink:
        sp_used += blink_sp
        active_spirit_gems.append("Blink")
    # Blasphemy (`Blasphemy.txt`): 60 Spirit per socketed Curse; requires legal socketed Curse AND >= 48 INT (Lv8+).
    _blasphemy_curse = str(bp.blasphemy_curse or "").strip()
    _blasphemy_has_legal_curse = _blasphemy_curse in LEGAL_BLASPHEMY_CURSES
    blasphemy_sp = _lua_round(60.0 * sp_mult)
    use_blasphemy = (
        bool(bp.use_blasphemy or ("blasphemy" in sp_preset_toks))
        and _blasphemy_has_legal_curse
        and (tot_int >= 48)
        and (sp_used + blasphemy_sp <= total_spirit)
    )
    if use_blasphemy:
        sp_used += blasphemy_sp
        active_spirit_gems.append("Blasphemy")
    want_cf_sp = "cf" in sp_preset_toks
    cf_sp = _lua_round(30.0 * sp_mult)
    if want_cf_sp and (sp_used + cf_sp <= total_spirit):
        sp_used += cf_sp
        active_spirit_gems.append("Combat Frenzy")
    # Seething Metal (`Seething_Metal.txt`, `act_str.lua:SeethingMetalReservationPlayer`): 30 Spirit persistent Sword buff.
    want_seething_sp = bool(bp.use_seething_metal) or ("seething" in sp_preset_toks)
    seething_sp = _lua_round(30.0 * sp_mult)
    use_seething_metal_reserved = want_seething_sp and (sp_used + seething_sp <= total_spirit)
    if use_seething_metal_reserved:
        sp_used += seething_sp
        active_spirit_gems.append("Seething Metal")
    # Attrition (`GGPK:Gems.lua:12542-12561`, `act_str.lua:AttritionPlayer`): T4/Lv10, 30 Spirit persistent buff.
    # +1% MORE Hit damage vs Rare/Unique per 2 seconds in Presence (up to 39+lv%) + Cull at >= cull_s seconds.
    want_attr_sp = ("attr" in sp_preset_toks) or ("attrition" in sp_preset_toks)
    attr_sp = _lua_round(30.0 * sp_mult)
    use_attrition = want_attr_sp and (sp_used + attr_sp <= total_spirit)
    if use_attrition:
        sp_used += attr_sp
        active_spirit_gems.append("Attrition")

    use_precision1_on_berserk = False
    use_clarity1 = False
    use_vitality1 = False
    use_vitality = False
    if sp_preset:
        want_berserk = ("berserk" in sp_preset) and (not knight_has_honourbound)
        want_prec1 = "prec1" in sp_preset
        want_vit2 = "vit2" in sp_preset
        want_vit1 = ("vit1" in sp_preset) and (not want_vit2)
        want_clarity1 = "clarity1" in sp_preset
        use_berserk = False
        if want_berserk:
            b_add = (10.0 if want_prec1 else 0.0) + (40.0 if want_vit2 else (20.0 if want_vit1 else 0.0))
            b_cost = _lua_round((30.0 + b_add) * sp_mult)
            if sp_used + b_cost <= total_spirit:
                sp_used += b_cost
                use_berserk = True
                active_spirit_gems.append("Berserk")
                use_precision1_on_berserk = want_prec1
                use_vitality = want_vit2
                use_vitality1 = want_vit1
            elif sp_used + _lua_round(30.0 * sp_mult) <= total_spirit:
                # Fallback without extra supports if Spirit tight
                b_add2 = 10.0 if want_prec1 else 0.0
                if sp_used + _lua_round((30.0 + b_add2) * sp_mult) <= total_spirit:
                    sp_used += _lua_round((30.0 + b_add2) * sp_mult)
                    use_berserk = True
                    active_spirit_gems.append("Berserk")
                    use_precision1_on_berserk = want_prec1
                else:
                    sp_used += _lua_round(30.0 * sp_mult)
                    use_berserk = True
                    active_spirit_gems.append("Berserk")
        else:
            if want_vit2 and sp_used + _lua_round(40.0 * sp_mult) <= total_spirit:
                sp_used += _lua_round(40.0 * sp_mult)
                use_vitality = True
            elif want_vit1 and sp_used + _lua_round(20.0 * sp_mult) <= total_spirit:
                sp_used += _lua_round(20.0 * sp_mult)
                use_vitality1 = True
        if want_clarity1 and (not has_blood_magic) and sp_used + _lua_round(10.0 * sp_mult) <= total_spirit:
            sp_used += _lua_round(10.0 * sp_mult)
            use_clarity1 = True
    else:
        use_berserk = (
            (not knight_has_honourbound)
            and (
                has_blood_magic
                or (
                    gg.get("phys_life_leech", 0.0) >= 5.0
                    and not (bp.key == "master_at_arms_blood_sand_sword" and tier_norm == "early")
                )
            )
            and (sp_used + _lua_round(30.0 * sp_mult) <= total_spirit)
        )
        if use_berserk:
            b_with_p1 = _lua_round((30.0 + 10.0) * sp_mult)
            if sp_used + b_with_p1 <= total_spirit:
                sp_used += b_with_p1
                use_precision1_on_berserk = True
            else:
                sp_used += _lua_round(30.0 * sp_mult)
            active_spirit_gems.append("Berserk")
        use_vitality = has_blood_magic and (sp_used + _lua_round(40.0 * sp_mult) <= total_spirit)
        if use_vitality:
            sp_used += _lua_round(40.0 * sp_mult)
    use_cannibalism = bp.use_cannibalism and (sp_used + _lua_round(15.0 * sp_mult) <= total_spirit)
    if use_cannibalism:
        sp_used += _lua_round(15.0 * sp_mult)

    # 6. Gem Levels & Verified PoE2 1.0 Ordinary 20Q Effects (ZERO Gemling Alt-Quality Leaks!)
    wc_q = M.get_skill_quality_effects("Worldcutter", 20, gemling_quality=False)
    ss_q = M.get_skill_quality_effects("Sand Scour", 20, gemling_quality=False)
    berserk_q = M.get_skill_quality_effects("Berserk", 20, gemling_quality=False)
    hob_q = M.get_skill_quality_effects("Herald of Blood", 20, gemling_quality=False)
    cyc_q = M.get_skill_quality_effects("Cyclone", 20, gemling_quality=False)
    sb_q = M.get_skill_quality_effects("Sandblast", 20, gemling_quality=False)
    icry_q = M.get_skill_quality_effects("Infernal Cry", 20, gemling_quality=False)
    smark_q = M.get_skill_quality_effects("Sniper's Mark", 20, gemling_quality=False)

    # Worldcutter ordinary 20Q: 4.0x max stage (1 + 2*1.50), +100% stun threshold (NO alt-quality 5.0x!)
    wc_stage_mult = 1.0 + (M.WORLDCUTTER_MAX_STAGES - 1) * (M.WORLDCUTTER_DAMAGE_PER_ADDITIONAL_STAGE_PCT / 100.0)
    wc_stun_thresh_q = int(wc_q.get("active_skill_stun_threshold_+%_while_performing_action", 0))
    # Sand Scour ordinary 20Q: 3 disks (NO alt-quality 4th disk!), +30% stun multiplier
    ss_disks_per_cast = 3.0
    ss_stun_mult_q = int(ss_q.get("active_skill_hit_damage_stun_multiplier_+%_final", 0))
    # Berserk ordinary 20Q: +10% Rage effect ONLY (NO alt-quality +5 max Rage!)
    berserk_q_rage_eff = int(berserk_q.get("skill_base_rage_effect_+%_to_apply", 0))
    # Herald of Blood ordinary 20Q: +4% Blood Loss explosion ONLY (NO +20% global Phys; can_bleed=False!)
    hob_blood_loss_pct = 15.0 + float(
        hob_q.get("skill_herald_bleeding_enemies_explode_for_%_blood_loss_as_unscalable_physical_damage", 0)
    )
    assert not SC.HERALD_OF_BLOOD_FLAGS.can_bleed, "Herald of Blood can NEVER inflict Bleeding / self-chain!"

    base_gem_lv = {"early": 17, "mid": 19, "late": 20, "chase": 21}[tier_norm]
    # On Late (25 Div whole-build target), invest Uncut Skill Gem Lv20 (2.26 Div) ONLY on Worldcutter and keep
    # secondary/utility/spirit gems at Lv19 (0.07-0.10 Div each), matching `builder._stage_level_caps(9)` 1-to-1!
    other_base_lv = 19 if tier_norm == "late" else base_gem_lv
    melee_plus = int(gg.get("melee_gem_lv", 0.0))
    sword_plus = int(gg.get("sword_gem_lv", 0.0))
    all_plus = int(gg.get("all_gem_lv", 0.0) or gg.get("all_skill_lv", 0.0))
    wc_lv = (
        base_gem_lv
        + melee_plus
        + sword_plus
        + all_plus
        + int(gg.get("worldcutter_gem_lv", 0.0))
        + prism_bonuses.get("worldcutter_gem_lv", 0)
    )
    cyc_lv = (
        other_base_lv
        + melee_plus
        + sword_plus
        + all_plus
        + int(gg.get("cyclone_gem_lv", 0.0))
        + prism_bonuses.get("cyclone_gem_lv", 0)
    )
    sb_lv = min(20, other_base_lv) + melee_plus + sword_plus + all_plus + prism_bonuses.get("sandblast_gem_lv", 0)
    sm_lv = min(20, other_base_lv) + sword_plus + all_plus + prism_bonuses.get("seething_metal_gem_lv", 0)
    icry_lv = min(20, other_base_lv) + all_plus + prism_bonuses.get("infernal_cry_gem_lv", 0)
    ss_base_lv = min(20, other_base_lv)
    ss_eff_lv = ss_base_lv + melee_plus + sword_plus + all_plus + prism_bonuses.get("sand_scour_gem_lv", 0)
    bb_eff_lv = ss_base_lv + melee_plus + sword_plus + all_plus + prism_bonuses.get("bloodied_blade_gem_lv", 0)

    if sword_plus > 0 or eff_giants_blood:
        wc_lv = min(max(WC_FULL), wc_lv)
        cyc_lv = min(max(CYC_FULL), cyc_lv)
        sb_lv = min(max(SANDBLAST_TBL), sb_lv)
        ss_eff_lv = min(max(SAND_SCOUR_MANA), ss_eff_lv)
        bb_eff_lv = min(max(BLOODIED_BLADE_MANA), bb_eff_lv)

    if has_jewel_engine_inputs:
        for _sk_lbl, _lv_val, _tbl_ref in (
            ("Worldcutter", wc_lv, WC_FULL),
            ("Cyclone", cyc_lv, CYC_FULL),
            ("Sandblast", sb_lv, SANDBLAST_TBL),
            ("Infernal Cry", icry_lv, ICRY_TBL),
            ("Sand Scour", ss_eff_lv, SAND_SCOUR_MANA),
            ("Bloodied Blade", bb_eff_lv, BLOODIED_BLADE_MANA),
        ):
            if _lv_val not in _tbl_ref:
                raise ValueError(
                    f"{bp.key} ({tier_norm}): {_sk_lbl} level {_lv_val} outside PoE2DB table [{min(_tbl_ref)}, {max(_tbl_ref)}]"
                )
    else:
        wc_lv = min(40, wc_lv)
        cyc_lv = min(40, cyc_lv)
        sb_lv = min(40, sb_lv)
        sm_lv = min(40, sm_lv)
        icry_lv = min(40, icry_lv)
        ss_eff_lv = min(40, ss_eff_lv)
        bb_eff_lv = min(40, bb_eff_lv)

    # 7. Accuracy, Hit Chance (with dynamic War Banner +50% Accuracy & Sand in the Eyes self-Blind!), & Crit
    prec1_acc = 30.0 if use_precision1_on_berserk else 0.0
    rt_active = "Resolute Technique" in active_keystones
    if rt_active:
        is_inev = False

    mon_clear_lv82 = M.monster_stats(82, profile="clear")

    def _compute_hit_chance(
        st_ref: dict[str, float],
        wb_active: bool,
        is_ws1_ref: bool = False,
        enemy_ev: float | None = None,
    ) -> float:
        wb_acc = 50.0 if (wb_active and use_war_banner) else 0.0
        p1_acc = 0.0 if is_ws1_ref else prec1_acc
        acc = (
            (base_stats.accuracy + gg.get("flat_acc", 0.0) + st_ref.get("flat_acc", 0.0))
            * max(0.1, 1.0 + (st_ref["inc_acc"] + asc_small["inc_acc"] + p1_acc + wb_acc) / 100.0)
            * self_blind_mult
            * (2.0 if rt_active else 1.0)
        )
        ev_tgt = float(mon_lv82.evasion) if enemy_ev is None else float(enemy_ev)
        return 1.0 if rt_active else M.player_hit_chance(acc, ev_tgt)

    hit_chance = _compute_hit_chance(tst, wb_active=False, is_ws1_ref=False)
    hit_chance_wb = _compute_hit_chance(tst, wb_active=True, is_ws1_ref=False)
    hit_chance_ws1 = _compute_hit_chance(tst_ws1, wb_active=False, is_ws1_ref=True)
    hit_chance_ws1_wb = _compute_hit_chance(tst_ws1, wb_active=True, is_ws1_ref=True)
    hit_chance_clear = _compute_hit_chance(
        tst_ws1 if bool(ws1_nodes) and (bp.clear_cyclone_ws1 or use_ws1_ruin) else tst,
        wb_active=False,
        is_ws1_ref=bool(ws1_nodes) and (bp.clear_cyclone_ws1 or use_ws1_ruin),
        enemy_ev=float(mon_clear_lv82.evasion),
    )

    p_crit = (
        0.0
        if rt_active
        else max(
            0.0,
            min(
                1.0,
                (agg["weapon_crit"] / 100.0)
                * max(0.0, 1.0 + (tst["inc_crit"] + gg.get("inc_crit", 0.0) + asc_small["inc_crit"]) / 100.0),
            ),
        )
    )
    p_crit_ws1 = (
        0.0
        if rt_active
        else max(
            0.0,
            min(
                1.0,
                (agg["weapon_crit"] / 100.0)
                * max(0.0, 1.0 + (tst_ws1["inc_crit"] + gg.get("inc_crit", 0.0) + asc_small["inc_crit"]) / 100.0),
            ),
        )
    )
    # PoE2 1.0 Critical Damage Bonus (`Keywords.txt:914-925`, `CalcOffence.lua:4154-4157`):
    # `extraDamage = (Sum("BASE", "CritMultiplier") / 100) * (1 + Sum("INC", "CritMultiplier") / 100)`.
    # Default BASE is +100% (`1.0`); `+X% to Critical Damage Bonus` adds to BASE before `% increased` multiplies it!
    cdb_flat_base = 1.0 + (gg.get("crit_mult_flat", 0.0) + tst["flat_crit_dmg"]) / 100.0
    cdb_base = cdb_flat_base * (
        1.0
        + (tst["inc_crit_dmg"] + gg.get("inc_crit_dmg", 0.0) + tst["boss_only_crit_dmg"] + asc_small["inc_crit_dmg"])
        / 100.0
    )
    cdb_low_life = cdb_flat_base * (
        1.0
        + (
            tst["inc_crit_dmg"]
            + gg.get("inc_crit_dmg", 0.0)
            + tst["boss_only_crit_dmg"]
            + tst["low_life_enemy_crit_dmg"]
            + asc_small["inc_crit_dmg"]
        )
        / 100.0
    )
    cdb_clear = cdb_flat_base * (
        1.0 + (tst["inc_crit_dmg"] + gg.get("inc_crit_dmg", 0.0) + asc_small["inc_crit_dmg"]) / 100.0
    )
    cdb_flat_base_ws1 = 1.0 + (gg.get("crit_mult_flat", 0.0) + tst_ws1["flat_crit_dmg"]) / 100.0
    cdb_base_ws1 = cdb_flat_base_ws1 * (
        1.0
        + (
            tst_ws1["inc_crit_dmg"]
            + gg.get("inc_crit_dmg", 0.0)
            + tst_ws1["boss_only_crit_dmg"]
            + asc_small["inc_crit_dmg"]
        )
        / 100.0
    )
    cdb_low_life_ws1 = cdb_flat_base_ws1 * (
        1.0
        + (
            tst_ws1["inc_crit_dmg"]
            + gg.get("inc_crit_dmg", 0.0)
            + tst_ws1["boss_only_crit_dmg"]
            + tst_ws1["low_life_enemy_crit_dmg"]
            + asc_small["inc_crit_dmg"]
        )
        / 100.0
    )
    cdb_clear_ws1 = cdb_flat_base_ws1 * (
        1.0 + (tst_ws1["inc_crit_dmg"] + gg.get("inc_crit_dmg", 0.0) + asc_small["inc_crit_dmg"]) / 100.0
    )

    def _crit_exp(p_c: float, hc_val: float, cdb_val: float, mark_bonus: float = 0.0) -> M.CritExpectation:
        return M.effective_crit_expectation(
            p_c,
            hc_val,
            cdb_val,
            inevitable=is_inev,
            accuracy_check=True,
            enemy_self_crit_bonus=mark_bonus,
        )

    crit_exp_base = _crit_exp(p_crit, hit_chance, cdb_base)
    crit_exp_base_wb = _crit_exp(p_crit, hit_chance_wb, cdb_base)
    crit_exp_ws1 = _crit_exp(p_crit_ws1, hit_chance_ws1, cdb_base_ws1)
    crit_exp_ws1_wb = _crit_exp(p_crit_ws1, hit_chance_ws1_wb, cdb_base_ws1)
    crit_mult = crit_exp_base.damage_multiplier
    crit_mult_low_life = _crit_exp(p_crit, hit_chance, cdb_low_life).damage_multiplier
    crit_mult_clear = _crit_exp(p_crit, hit_chance, cdb_clear).damage_multiplier
    crit_mult_ws1 = crit_exp_ws1.damage_multiplier
    crit_mult_low_life_ws1 = _crit_exp(p_crit_ws1, hit_chance_ws1, cdb_low_life_ws1).damage_multiplier
    crit_mult_clear_ws1 = _crit_exp(p_crit_ws1, hit_chance_ws1, cdb_clear_ws1).damage_multiplier
    # War Banner boosts accuracy -> slightly improves second accuracy check on crits too!
    crit_wb_ratio_ws2 = crit_exp_base_wb.damage_multiplier / max(1.0, crit_mult)
    crit_wb_ratio_ws1 = crit_exp_ws1_wb.damage_multiplier / max(1.0, crit_mult_ws1)

    # Attack speed base (note: frenzy_speed_8s is applied dynamically inside event stream ONLY while Frenzy spent in last 8s!)
    # User in-game verification: Lavianga's Spirits counts as constantly using a Mana Flask in PoE2 1.0
    # (overrides the card text "cannot be used" for Distilled Power / Altered Brain Chemistry 8s conditions).
    recent_mana_flask = (not has_blood_magic) and bool(bp.use_laviangas)
    # Chakra of Thought (29306): +15% AS while not on Low Mana (>35% Max Mana). Blood Magic has 0 Mana -> 0%.
    chakra_as_enabled = (not _disable_chakra_as) and (not has_blood_magic) and (raw_max_mana > 0.0)
    chakra_as_ws2 = float(tst.get("as_not_low_mana", 0.0)) if chakra_as_enabled else 0.0
    chakra_as_ws1 = float(tst_ws1.get("as_not_low_mana", 0.0)) if chakra_as_enabled else 0.0
    # Falcon Technique (31172): 1% AS per 20 Dexterity, capped at 12%
    falcon_as_ws2 = compute_falcon_as_pct(tot_dex, tst)
    if tst_ws1.get("falcon_technique", 0.0) > 0.0 and ws1_nodes:
        tr_dex_ws1 = 5.0 * sum(travel_allocs.get(n, ws1_travel_allocs.get(n)) == "dex" for n in ws1_travel_nodes)
        pm_d_ws1 = max(
            0.1,
            (1.0 + (tst_ws1["pct_attr"] + tst_ws1.get("pct_dex", 0.0)) / 100.0)
            * math.exp(tst_ws1.get("less_attr_log", 0.0)),
        )
        tot_dex_ws1 = math.floor((cb_d + tst_ws1["dex"] + gg.get("dex", 0.0) + tr_dex_ws1) * pm_d_ws1)
        falcon_as_ws1 = compute_falcon_as_pct(tot_dex_ws1, tst_ws1)
    else:
        falcon_as_ws1 = compute_falcon_as_pct(tot_dex, tst_ws1)
    mota_spd = (
        15.0 if (tst["champ_theopolis"] > 0 and tst["champ_sarn"] > 0) else (10.0 if tst["champ_sarn"] > 0 else 0.0)
    )
    boss_presence_as = tst["boss_only_as"] + jwl_extra.get("boss_only_as", 0.0)
    sable_leech_as = float(gg.get("as_while_leeching", 0.0)) if (gg.get("phys_life_leech", 0.0) > 0.0) else 0.0
    tot_inc_as_clear = (
        tst["inc_as"]
        + falcon_as_ws2
        + chakra_as_ws2
        + tst["inc_skill_speed"]
        + mota_spd
        + gg.get("inc_as", 0.0)
        + gg.get("inc_skill_speed", 0.0)
        + asc_small["inc_skill_speed"]
        + sable_leech_as
    )
    tot_inc_as = tot_inc_as_clear + boss_presence_as
    mota_spd_ws1 = (
        15.0
        if (tst_ws1["champ_theopolis"] > 0 and tst_ws1["champ_sarn"] > 0)
        else (10.0 if tst_ws1["champ_sarn"] > 0 else 0.0)
    )
    boss_presence_as_ws1 = tst_ws1["boss_only_as"] + jwl_extra.get("boss_only_as", 0.0)
    tot_inc_as_ws1_clear = (
        tst_ws1["inc_as"]
        + falcon_as_ws1
        + chakra_as_ws1
        + tst_ws1["inc_skill_speed"]
        + mota_spd_ws1
        + gg.get("inc_as", 0.0)
        + gg.get("inc_skill_speed", 0.0)
        + asc_small["inc_skill_speed"]
        + sable_leech_as
    )
    tot_inc_as_ws1 = tot_inc_as_ws1_clear + boss_presence_as_ws1

    # Rage & Berserk (NO +5 max Rage from ordinary 20Q Berserk!; floor(R * M) via `core.mechanics.effective_rage`)
    # Craving Slaughter (9323): +15 maximum Rage if you've used a Glory skill (War Banner) in the past 20s (Boss only!)
    glory_rage_bonus = int(tst.get("glory_recent_max_rage", 0.0)) if use_war_banner else 0
    use_ws1_clear = bool(ws1_nodes) and (bp.clear_cyclone_ws1 or use_ws1_ruin)
    clear_stats = tst_ws1 if use_ws1_clear else tst
    # Set II may own Unbending and Strength travel. Only count the active set for drain, regen and leech.
    clear_life = max_life
    if use_ws1_clear:
        travel_str = 5 * sum(travel_allocs.get(n, ws1_travel_allocs.get(n)) == "str" for n in ws1_travel_nodes)
        strength_mult = max(
            0.1,
            (1 + (tst_ws1["pct_attr"] + tst_ws1.get("pct_str", 0.0) + maraketh_pct_str) / 100)
            * math.exp(tst_ws1.get("less_attr_log", 0.0)),
        )
        clear_strength = math.floor((cb_s + tst_ws1["str"] + gg.get("str", 0.0) + travel_str) * strength_mult)
        clear_life = _life_for_set(tst_ws1, clear_strength)
    max_rage_clear = int(M.RAGE_BASE_MAX + clear_stats["max_rage"] + gg.get("max_rage", 0.0))
    max_rage = int(M.RAGE_BASE_MAX + tst["max_rage"] + gg.get("max_rage", 0.0)) + glory_rage_bonus
    if knight_has_honourbound:
        # Priority-1 `data/poe2db_1.0/Darkness.txt:108-111`:
        # "While you have Valour, you may not gain Rage or Darkness. Any Valour gained while you have Rage
        # instead removes an equal amount of Rage." Honourbound strips Rage completely.
        max_rage = 0
        max_rage_clear = 0
        rage_eff = 0.0
    elif "Primal Hunger" in active_keystones:
        max_rage *= 2
        max_rage_clear *= 2
        rage_eff = 0.0
    else:
        # Berserk.txt:69-106, Uhtreds_Exodus.txt:73-76. Late exports Lv19.
        berserk_lv = min(20, other_base_lv)
        if bp.berserk_supports == ("Uhtred's Exodus",) and not use_precision1_on_berserk:
            berserk_lv += 3
        berserk_base_eff = 39.0 + berserk_lv
        rage_eff = (1.0 + (berserk_base_eff + berserk_q_rage_eff) / 100.0) if use_berserk else 1.0
        # Defensive Styles -> Restraint (60964): 30% less effects of Rage (`TreeData/1_0/tree.lua`)
        if eff_restraint:
            rage_eff *= 0.70
    cyc_sups_check = set(bp.cyc_supports) if bp.cyc_supports is not None else None
    has_rage3 = (
        ("Rage III" in cyc_sups_check) if cyc_sups_check is not None else (use_berserk or (bp.armor_mode != "ev_es"))
    )
    rage_on_hit_ws2 = float(tst.get("rage_on_melee_hit", 0.0) + gg.get("rage_on_melee_hit", 0.0))
    rage_on_hit_ws1 = float(
        (tst_ws1.get("rage_on_melee_hit", 0.0) if use_ws1_ruin else tst.get("rage_on_melee_hit", 0.0))
        + gg.get("rage_on_melee_hit", 0.0)
    )

    # Glory passive generation (Glorious Anticipation 63031: +0.5 Glory/s in presence of Rare/Unique)
    # plus Knight (`Duelist2`) Lead the Crusade (`52121`: 3 Glory/2s = 1.5/s) & small nodes (`60949`/`62406`: 1 Glory/2s each).
    has_glorious_anticipation = tst.get("glory_per_s_rare_unique", 0.0) > 0.0
    knight_glory_passive_s = 0.5 * asc_small.get("glory_per_2s", 0.0) + (1.5 if knight_has_crusade else 0.0)
    glory_passive_s = float(tst.get("glory_per_s_rare_unique", 0.0)) + knight_glory_passive_s

    # War Banner Priority 1 verified parameters:
    # - Base duration = 10.0s (`data/poe2db_1.0/War_Banner.txt:151-153`)
    # - Planting cast time = 0.50s (`act_str.lua:21061-21066`, `WarBannerPlayer.castTime = 0.5`)
    # - Prolonged Duration I = +30% more (`Prolonged_Duration_I.txt:78-79`, Early -> 13.0s)
    # - Prolonged Duration II = +35% more (`Prolonged_Duration_II.txt:56-57`, Mid/Late/Chase -> 13.5s)
    # - Daresso's Passion (Lineage, `Daressos_Passion.txt`): 50% less Glory required -> 50 Glory!
    WB_BASE_DUR_S = 10.0
    if bp.wb_supports is not None:
        wb_sups_set = set(bp.wb_supports)
        wb_prolonged_more = (
            0.35 if "Prolonged Duration II" in wb_sups_set else (0.30 if "Prolonged Duration I" in wb_sups_set else 0.0)
        )
        wb_glory_req = 50.0 if "Daresso's Passion" in wb_sups_set else 100.0
    else:
        wb_prolonged_more = 0.30 if tier_norm == "early" else 0.35
        wb_glory_req = 100.0
    banner_dur_inc_pct = float(asc_small.get("banner_duration_pct", 0.0))
    wb_dur_s = WB_BASE_DUR_S * (1.0 + banner_dur_inc_pct / 100.0) * (1.0 + wb_prolonged_more)
    WB_CAST_T = 0.50  # Verified Priority 1 GGPK `act_str.lua:21066` (`WarBannerPlayer.castTime = 0.5`)
    skill_spd_ws2 = tst["inc_skill_speed"] + gg.get("inc_skill_speed", 0.0) + asc_small["inc_skill_speed"]
    skill_spd_ws1 = tst_ws1["inc_skill_speed"] + gg.get("inc_skill_speed", 0.0) + asc_small["inc_skill_speed"]
    wb_cast_t_base = WB_CAST_T / max(0.5, 1.0 + skill_spd_ws2 / 100.0)

    # Cyclone dual-wield (`data/poe2db_1.0/Cyclone.txt`): "While Dual Wielding, 35% less attack speed and both weapons Hit separately"
    # -> 0.65 * 2.0 = 1.30x total DPS for identical swords. Worldcutter has NO DW line -> alternates hands (`Dual_Wielding.txt`).
    cyc_dw_as_mult = 0.65 if is_dw else 1.0
    cyc_dw_hit_mult = 2.0 if is_dw else 1.0

    # War Banner analytical reference via `core.sustain_combat.sim_glory_uptime`
    est_hits_s = max(3.0, agg["weapon_aps"] * 3.30 * cyc_dw_as_mult * (1.0 + tot_inc_as / 100.0))
    wb_glory_ref = (
        SC.sim_glory_uptime(
            mode="war_banner",
            hits_per_s=est_hits_s,
            duration_s=wb_dur_s,
            can_gen_while_active=True,
            fight_dur_s=180.0,
            cast_time_s=wb_cast_t_base,
            has_glorious_anticipation=has_glorious_anticipation,
        )
        if use_war_banner
        else None
    )

    # Increased Damage buckets (NO Herald of Blood +20% alt-quality Phys!; Frenzy 8s & Deafening Cries timed!)
    # Nodes 28835 / 56847 (`inc_dmg_while_herald`): generic Damage for ALL hits ONLY when any Herald is active!
    # Node 43088 (`inc_phys_while_herald_of_blood`): +40% Physical Damage ONLY when Herald of Blood is active!
    hob_active = "Herald of Blood" in active_spirit_gems
    has_active_herald = any(g_sp.startswith("Herald of ") for g_sp in active_spirit_gems)
    two_h = 0.0 if (is_dw and not eff_giants_blood) else tst["inc_2h"]
    inc_common = (
        tst["inc_attack"]
        + tst["inc_melee"]
        + tst["inc_sword"]
        + two_h
        + tst["inc_generic_dmg"]
        + (tst["inc_dmg_while_herald"] if has_active_herald else 0.0)
        + tst["inc_area_dmg"]
        + tst["boss_only_dmg"]
        + gg.get("inc_melee_dmg", 0.0)
        + gg.get("inc_attack_dmg", 0.0)
        + asc_small["inc_attack"]
    )
    two_h_ws1 = 0.0 if (is_dw and not eff_giants_blood) else tst_ws1["inc_2h"]
    inc_common_ws1 = (
        tst_ws1["inc_attack"]
        + tst_ws1["inc_melee"]
        + tst_ws1["inc_sword"]
        + two_h_ws1
        + tst_ws1["inc_generic_dmg"]
        + (tst_ws1["inc_dmg_while_herald"] if has_active_herald else 0.0)
        + tst_ws1["inc_area_dmg"]
        + tst_ws1["boss_only_dmg"]
        + gg.get("inc_melee_dmg", 0.0)
        + gg.get("inc_attack_dmg", 0.0)
        + asc_small["inc_attack"]
    )
    inc_clear_common = (
        (inc_common_ws1 - tst_ws1["boss_only_dmg"]) if use_ws1_clear else (inc_common - tst["boss_only_dmg"])
    )

    # Killer Instinct (56453): +40% Attack Damage while on Full Life, +60% while on Low Life.
    # Conservative uptime: 0% Full Life whenever continuous life spend/drain dips Life (Blood Magic, Berserk,
    # item life degen, or Mana-to-Life cost conversion); 0% Low Life (never invent free Low Life uptime).
    if "Chaos Inoculation" in active_keystones:
        ki_full_u, ki_low_u = 1.0, 0.0
    elif (
        has_blood_magic
        or use_berserk
        or gg.get("life_degen_pct", 0.0) > 0.0
        or tst.get("mana_cost_converted_to_life", 0.0) > 0.0
    ):
        ki_full_u, ki_low_u = 0.0, 0.0
    else:
        _es_prot = min(1.0, max(0.0, static_es_for_hits) / 3500.0)
        _ev_prot = max(0.0, min(0.95, float(def_sum.evade_chance)))
        _ch_pen = 0.004 * max(0.0, 75.0 - float(net_chaos))
        _off_full = (0.65 * (1.0 - 0.55 * _ev_prot) + _ch_pen) * (1.0 - _es_prot) + (
            0.15 + 0.10 * (1.0 - _ev_prot) + _ch_pen
        ) * _es_prot
        ki_full_u = round(max(0.20, min(0.85, 1.0 - _off_full)), 4)
        ki_low_u = 0.0

    # Banner & Chariot steady-state uptimes on Unique boss:
    # - `Keywords.txt:952`: Unique monsters always have 20 Power.
    # - `War_Banner.txt:111-115`, `Dread_Banner.txt:22`, `Liberators_Chariot.txt:49`:
    #   "This skill generates 50% less Glory from Unique Monsters" -> 20 * 0.50 = 10.0 Glory per eligible hit.
    # - `Keywords.txt:4443`: 0.5s Glory ICD per skill per monster; discrete hit cadence matches `core.sustain_combat.sim_glory_uptime`.
    _UNIQUE_MONSTER_POWER = 20.0
    _UNIQUE_GLORY_LESS_MULT = 0.50
    _boss_glory_per_hit = _UNIQUE_MONSTER_POWER * _UNIQUE_GLORY_LESS_MULT  # 10.0 Glory/hit
    _hit_dt_g = 1.0 / max(1e-6, est_hits_s)
    _elig_step_g = max(1, math.ceil(0.50 / _hit_dt_g - 1e-12)) * _hit_dt_g
    _boss_hit_glory_s = _boss_glory_per_hit / _elig_step_g
    _boss_glory_rate_s = _boss_hit_glory_s + glory_passive_s
    _wb_up_est = (
        min(0.96, wb_dur_s / (wb_dur_s + wb_cast_t_base))
        if (use_war_banner and _boss_glory_rate_s * wb_dur_s >= wb_glory_req)
        else (min(0.96, wb_dur_s * _boss_glory_rate_s / wb_glory_req) if use_war_banner else 0.0)
    )
    _db_dur_s = 10.0 * (1.0 + banner_dur_inc_pct / 100.0)
    dread_banner_uptime = (
        min(0.96, _db_dur_s / (_db_dur_s + wb_cast_t_base))
        if (use_dread_banner and _boss_glory_rate_s * _db_dur_s >= 100.0)
        else (min(0.96, _db_dur_s * _boss_glory_rate_s / 100.0) if use_dread_banner else 0.0)
    )
    _dfb_dur_s = 10.0 * (1.0 + banner_dur_inc_pct / 100.0)
    defiance_banner_uptime = (
        min(0.96, _dfb_dur_s / (_dfb_dur_s + wb_cast_t_base))
        if (use_defiance_banner and _boss_glory_rate_s * _dfb_dur_s >= 100.0)
        else (min(0.96, _dfb_dur_s * _boss_glory_rate_s / 100.0) if use_defiance_banner else 0.0)
    )
    # `Keywords.txt:3702`: "Normally you have a limit of a single Banner placed at one time."
    # Enforce mutually exclusive placed-banner uptimes unless a verified modifier raises `max_placed_banners`.
    _max_placed_banners = max(1, 1 + int(tst.get("max_placed_banners", 0) + gg.get("max_placed_banners", 0)))
    _rem_banner_slot = max(0.0, float(_max_placed_banners) - _wb_up_est)
    dread_banner_uptime = min(dread_banner_uptime, _rem_banner_slot)
    _rem_banner_slot = max(0.0, _rem_banner_slot - dread_banner_uptime)
    defiance_banner_uptime = min(defiance_banner_uptime, _rem_banner_slot)
    chariot_dur_s = 10.0 * (1.0 + banner_dur_inc_pct / 100.0)
    # Priority-1 `Daressos_Passion.txt` (`Supported Gem /4`): explicitly supports `Liberator's Chariot` (50% less Glory -> 50.0)!
    _chariot_sups_set = set(bp.chariot_supports or ())
    chariot_glory_req = 50.0 if ("Daresso's Passion" in _chariot_sups_set) else 100.0
    chariot_uptime = (
        min(0.92, chariot_dur_s * _boss_glory_rate_s / (chariot_glory_req + chariot_dur_s * _boss_glory_rate_s))
        if knight_has_chariot
        else 0.0
    )
    knight_banner_uptime = (
        min(1.0, max(_wb_up_est + dread_banner_uptime + defiance_banner_uptime, chariot_uptime))
        if (use_war_banner or use_dread_banner or use_defiance_banner or knight_has_chariot)
        else 0.0
    )
    knight_kalguuran_extra_light = (10.0 * knight_banner_uptime) if knight_standard == "kalguuran" else 0.0
    # Oro's Sacrifice (`Oros_Sacrifice.txt:56-62`): 12% extra Fire per Sacrificial Flame; 0 unless actually generated.
    _oro_stacks = max(0.0, min(3.0, float(bp.sacrificial_flame_stacks)))
    oro_extra_fire = float(gg.get("oro_extra_fire_per_flame", 0.0)) * _oro_stacks

    ex_cold_base = gg.get("extra_cold_all", 0.0) + tst.get("extra_cold_all", 0.0)
    ex_fire_base = gg.get("extra_fire_all", 0.0) + tst.get("extra_fire_all", 0.0) + oro_extra_fire
    ex_light_base = gg.get("extra_light_all", 0.0) + tst.get("extra_light_all", 0.0) + knight_kalguuran_extra_light
    ex_chaos_base = tst.get("extra_chaos", 0.0) + gg.get("extra_chaos_all", 0.0)
    icry_q_fire = float(icry_q.get("infernal_cry_exerted_attack_all_damage_%_to_gain_as_fire_%", 10))
    icry_extra_fire = (ICRY_TBL[icry_lv]["extra_fire_pct"] + icry_q_fire) if bp.use_icry else 0.0
    aof_active = "Avatar of Fire" in active_keystones
    light_lucky_m = 1.0 + 0.30 * min(1.0, max(0.0, jwl_extra.get("lightning_lucky_pct", 0.0) / 100.0))

    # Ezomyte Standard (`Ezomyte_Standard.txt`): Banner aura auto-applies socketed Curse at 36% less magnitude (Lv20 -> 0.64x).
    # Vulnerability Lv20: -19,210 Total Armour (`Vulnerability.txt`); applied both in direct and deferred boss armour mitigation.
    ezomyte_uses_ele_curse = no_phys or agg.get("weapon_phys_max", 0.0) < 1.0
    ezomyte_armour_red = (
        19210.0 * 0.64 * knight_banner_uptime
        if (knight_standard == "ezomyte" and knight_banner_uptime > 0.0 and not ezomyte_uses_ele_curse)
        else 0.0
    )
    cold_leech_enabled = gg.get("cold_leech_enabled", 0.0) > 0.0
    _last_eval_cold_frac = [0.0]
    # Per-hand weapon-local leech ratios for mixed dual-wielding (`items_base._extract_hand_leech`).
    # When both weapons share the same leech rate (or 1 weapon), `has_mixed_dw_*` is False and behavior is unchanged.
    _non_wep_ll = float(agg.get("non_wep_phys_life_leech", 0.0))
    _mh_wep_ll = float(agg.get("mh_phys_life_leech", 0.0))
    _oh_wep_ll = float(agg.get("oh_phys_life_leech", 0.0))
    has_mixed_dw_ll = is_dw and abs(_mh_wep_ll - _oh_wep_ll) > 1e-6
    _mh_p_avg_l = (
        0.0
        if mh_no_phys
        else 0.5
        * (
            float(mh_local.get("phys_min", 0.0))
            + float(mh_local.get("phys_max", 0.0))
            + gg.get("flat_phys_min", 0.0)
            + gg.get("flat_phys_max", 0.0)
        )
    )
    _oh_p_avg_l = (
        0.0
        if oh_no_phys
        else 0.5
        * (
            float(oh_local.get("phys_min", 0.0))
            + float(oh_local.get("phys_max", 0.0))
            + gg.get("flat_phys_min", 0.0)
            + gg.get("flat_phys_max", 0.0)
        )
    )
    _mh_c_avg_l = (
        0.5
        * (
            float(mh_local.get("cold_min", 0.0))
            + float(mh_local.get("cold_max", 0.0))
            + gg.get("flat_cold_min", 0.0)
            + gg.get("flat_cold_max", 0.0)
        )
        if cold_leech_enabled
        else 0.0
    )
    _oh_c_avg_l = (
        0.5
        * (
            float(oh_local.get("cold_min", 0.0))
            + float(oh_local.get("cold_max", 0.0))
            + gg.get("flat_cold_min", 0.0)
            + gg.get("flat_cold_max", 0.0)
        )
        if cold_leech_enabled
        else 0.0
    )
    if has_mixed_dw_ll:
        _ref_ll = max(1e-9, float(gg.get("phys_life_leech", _non_wep_ll + 0.5 * (_mh_wep_ll + _oh_wep_ll))))
        mh_ll_ratio = (_non_wep_ll + _mh_wep_ll) / _ref_ll
        oh_ll_ratio = (_non_wep_ll + _oh_wep_ll) / _ref_ll
        _mh_w_l, _oh_w_l = _mh_p_avg_l + _mh_c_avg_l, _oh_p_avg_l + _oh_c_avg_l
        alt_ll_ratio_life = (
            (_mh_w_l * mh_ll_ratio + _oh_w_l * oh_ll_ratio) / (_mh_w_l + _oh_w_l) if (_mh_w_l + _oh_w_l) > 1e-6 else 0.0
        )
    else:
        mh_ll_ratio = oh_ll_ratio = alt_ll_ratio_life = 1.0

    _non_wep_ml = float(agg.get("non_wep_phys_mana_leech", 0.0))
    _mh_wep_ml = float(agg.get("mh_phys_mana_leech", 0.0))
    _oh_wep_ml = float(agg.get("oh_phys_mana_leech", 0.0))
    has_mixed_dw_ml = is_dw and abs(_mh_wep_ml - _oh_wep_ml) > 1e-6
    if has_mixed_dw_ml:
        _ref_ml = max(1e-9, float(gg.get("phys_mana_leech", _non_wep_ml + 0.5 * (_mh_wep_ml + _oh_wep_ml))))
        mh_ml_ratio = (_non_wep_ml + _mh_wep_ml) / _ref_ml
        oh_ml_ratio = (_non_wep_ml + _oh_wep_ml) / _ref_ml
        alt_ll_ratio_mana = (
            (_mh_p_avg_l * mh_ml_ratio + _oh_p_avg_l * oh_ml_ratio) / (_mh_p_avg_l + _oh_p_avg_l)
            if (_mh_p_avg_l + _oh_p_avg_l) > 1e-6
            else 0.0
        )
    else:
        mh_ml_ratio = oh_ml_ratio = alt_ll_ratio_mana = 1.0

    # Exact 5-Type Damage Pipeline via `core.mechanics.resolve_damage_pipeline` + per-hit Enemy Armour!
    def eval_damage_hit(
        ad_pct: float,
        more_mult: float,
        boss_armour: float,
        boss_ele: float,
        use_rakiata: bool,
        is_empowered: bool,
        added_bp_phys: float = 0.0,
        is_boss: bool = True,
        extra_phys_bonus: float = 0.0,
        use_ws1: bool = False,
        phys_more_mult: float = 1.0,
        ele_more_mult: float = 1.0,
        heft_max_phys: bool = False,
        return_split: bool = False,
        enemy_low_life: bool = False,
        enemy_bleeding_frac: float = 0.0,
        clear_killed_dmg_add: float = 0.0,
        boss_chaos: float = 0.0,
        extra_inc_dmg: float = 0.0,
        ele_pen: float = 0.0,
        fully_broken_armour: bool = False,
        hit_chance_override: float | None = None,
        return_pre_mit_phys: bool = False,
        defer_armour: bool = False,
        is_channelling: bool = False,
        extra_fire_bonus: float = 0.0,
        extra_cold_bonus: float = 0.0,
        extra_light_bonus: float = 0.0,
        cold_light_more_mult: float = 1.0,
        fire_light_more_mult: float = 1.0,
        fire_cold_more_mult: float = 1.0,
        phys_to_light_conv: float = 0.0,
        phys_to_fire_conv: float = 0.0,
        bloodwell_extra_phys_pct: float = 0.0,
        no_ele_chaos: bool = False,
        extra_inc_cdb: float = 0.0,
        crit_chance_more_mult: float = 1.0,
        hand_override: Mapping[str, float] | None = None,
    ):
        use_ws1_eff = use_ws1 and bool(ws1_nodes) and (use_ws1_ruin or (not is_boss and use_ws1_clear))
        st_ref = tst_ws1 if use_ws1_eff else tst
        sc = ad_pct / 100.0
        if hand_override:
            _hand_no_phys = no_phys_global or (float(hand_override.get("no_phys_dmg", 0.0)) > 0.0)
            _hp_min = (
                0.0 if _hand_no_phys else (float(hand_override.get("phys_min", 0.0)) + gg.get("flat_phys_min", 0.0))
            )
            _hp_max = (
                0.0 if _hand_no_phys else (float(hand_override.get("phys_max", 0.0)) + gg.get("flat_phys_max", 0.0))
            )
            _hc_min = float(hand_override.get("cold_min", 0.0)) + gg.get("flat_cold_min", 0.0)
            _hc_max = float(hand_override.get("cold_max", 0.0)) + gg.get("flat_cold_max", 0.0)
            _hf_min = float(hand_override.get("fire_min", 0.0)) + gg.get("flat_fire_min", 0.0)
            _hf_max = float(hand_override.get("fire_max", 0.0)) + gg.get("flat_fire_max", 0.0)
            _hl_min = float(hand_override.get("light_min", 0.0)) + gg.get("flat_light_min", 0.0)
            _hl_max = float(hand_override.get("light_max", 0.0)) + gg.get("flat_light_max", 0.0)
            _hch_min = float(hand_override.get("chaos_min", 0.0)) + gg.get("flat_chaos_min", 0.0)
            _hch_max = float(hand_override.get("chaos_max", 0.0)) + gg.get("flat_chaos_max", 0.0)
            _h_crit = float(hand_override.get("crit_chance", agg["weapon_crit"]))
            if agg["weapon_crit"] > 0.01 and abs(_h_crit - float(agg["weapon_crit"])) > 1e-4:
                crit_chance_more_mult = crit_chance_more_mult * (_h_crit / float(agg["weapon_crit"]))
        else:
            _hand_no_phys = no_phys
            _hp_min, _hp_max = comb_p_min, comb_p_max
            _hc_min, _hc_max = comb_c_min, comb_c_max
            _hf_min, _hf_max = comb_f_min, comb_f_max
            _hl_min, _hl_max = comb_l_min, comb_l_max
            _hch_min, _hch_max = comb_ch_min, comb_ch_max
        _bp_phys_add = added_bp_phys if hand_override else (added_bp_phys * phys_hands_frac)
        p_min = 0.0 if _hand_no_phys else (_hp_min + _bp_phys_add) * sc
        p_max = 0.0 if _hand_no_phys else (_hp_max + _bp_phys_add) * sc
        base_min_map = {
            "physical": p_min,
            "cold": _hc_min * sc,
            "fire": _hf_min * sc,
            "lightning": _hl_min * sc,
            "chaos": _hch_min * sc,
        }
        base_max_map = {
            "physical": p_max,
            "cold": _hc_max * sc,
            "fire": _hf_max * sc,
            "lightning": _hl_max * sc,
            "chaos": _hch_max * sc,
        }
        global_conv = (
            {
                "physical": {"fire": 0.75},
                "cold": {"fire": 0.75},
                "lightning": {"fire": 0.75},
            }
            if aof_active
            else None
        )
        gain_from_all = {
            "physical": (extra_phys_bonus + bloodwell_extra_phys_pct) / 100.0,
            "cold": (ex_cold_base + extra_cold_bonus) / 100.0,
            "fire": (ex_fire_base + extra_fire_bonus + (icry_extra_fire if is_empowered else 0.0)) / 100.0,
            "lightning": (ex_light_base + extra_light_bonus) / 100.0,
            "chaos": ex_chaos_base / 100.0,
        }
        gain_from_type = {
            "physical": {
                "fire": st_ref["extra_fire_from_phys"] / 100.0,
                "lightning": st_ref["extra_light_from_phys"] / 100.0,
            }
        }
        emp_add = (st_ref["inc_empowered"] + gg.get("inc_empowered_dmg", 0.0)) if is_empowered else 0.0
        # Vile Wounds (30695) / Wasting (51213) `inc_hit_vs_ailment` gated strictly on causal `enemy_bleeding_frac`
        # (0.0 on Hit 1 and fresh clear packs; conservative when only Shock is active without Bleed).
        ki_add = ki_full_u * st_ref.get("inc_atk_full_life", 0.0) + ki_low_u * st_ref.get("inc_atk_low_life", 0.0)
        cond_add = (
            (
                (st_ref["low_life_enemy_hit_dmg"] if enemy_low_life else 0.0)
                + (st_ref["bleeding_enemy_attack_dmg"] + st_ref.get("inc_hit_vs_ailment", 0.0))
                * max(0.0, min(1.0, enemy_bleeding_frac))
                + ki_add
            )
            if is_boss
            else clear_killed_dmg_add
        )
        inc_clear_ws1 = inc_common_ws1 - tst_ws1["boss_only_dmg"]
        inc_clear_ws2 = inc_common - tst["boss_only_dmg"]
        base_inc_src = (
            (
                (inc_common_ws1 if use_ws1_eff else inc_common)
                if is_boss
                else (inc_clear_ws1 if use_ws1_eff else inc_clear_ws2)
            )
            + (st_ref["inc_channel_dmg"] if is_channelling else 0.0)
            + emp_add
            + cond_add
            + extra_inc_dmg
        )
        # Agonising Calamity (43088): +40% inc Physical Damage ONLY while affected by Herald of Blood (#28 canonical key)!
        inc_by_type = {
            "physical": (
                base_inc_src + st_ref["inc_phys"] + (st_ref["inc_phys_while_herald_of_blood"] if hob_active else 0.0)
            )
            / 100.0,
            "cold": (
                base_inc_src
                + st_ref["inc_cold"]
                + st_ref["inc_ele"]
                + gg.get("inc_cold", 0.0)
                + asc_small["inc_cold"]
                + asc_small["inc_ele"]
            )
            / 100.0,
            "fire": (base_inc_src + st_ref["inc_fire"] + st_ref["inc_ele"] + asc_small["inc_ele"]) / 100.0,
            "lightning": (base_inc_src + st_ref["inc_light"] + st_ref["inc_ele"] + asc_small["inc_ele"]) / 100.0,
            "chaos": (base_inc_src + st_ref.get("inc_chaos", 0.0)) / 100.0,
        }
        eff_more = more_mult * fc_dmg_m
        # Lead the Crusade (`52121`, `tree-1.0.0.json`): 48839 = 15% more vs single Rare/Unique; 996 = 15% more while Surrounded
        # (`Constricting Command` `fewer_enemies_surrounded >= 4` makes 1v1 boss count as Surrounded!).
        if knight_has_crusade and (
            (is_boss and (knight_crusade_mode == "boss_dmg" or surrounded_boss_active))
            or ((not is_boss) and knight_crusade_mode == "surrounded_dmg")
        ):
            eff_more *= 1.15
        if enemies_zero_ele_res:
            boss_ele = 0.0
        if knight_standard == "ezomyte" and knight_banner_uptime > 0.0 and is_boss:
            if ezomyte_uses_ele_curse:
                boss_ele = max(-1.0, boss_ele - 0.46 * 0.64 * knight_banner_uptime)
            else:
                boss_armour = max(0.0, boss_armour - ezomyte_armour_red)
        more_by_type = {
            "physical": phys_more_mult,
            "cold": 0.0 if no_ele_chaos else (ele_more_mult * cold_light_more_mult * fire_cold_more_mult),
            "fire": 0.0 if no_ele_chaos else (ele_more_mult * fire_light_more_mult * fire_cold_more_mult),
            "lightning": 0.0
            if no_ele_chaos
            else (light_lucky_m * ele_more_mult * cold_light_more_mult * fire_light_more_mult),
            "chaos": 0.0 if no_ele_chaos else 1.0,
        }
        # Ryslatha's Coil (`Ryslathas_Coil.txt` 1.0.0: 30-40% more max Phys, 30% less min Phys) + Heft (+30% max Phys)!
        rys_max_m = 1.0 + gg.get("ryslatha_more_max_phys", 0.0) / 100.0
        rys_min_m = max(0.05, 1.0 - gg.get("ryslatha_less_min_phys", 0.0) / 100.0)
        p_max_m = (1.30 if heft_max_phys else 1.0) * rys_max_m
        _phys_conv_map: dict[str, float] = {}
        if phys_to_light_conv > 1e-9:
            _phys_conv_map["lightning"] = phys_to_light_conv
        if phys_to_fire_conv > 1e-9:
            _phys_conv_map["fire"] = phys_to_fire_conv
        skill_conv_map = {"physical": _phys_conv_map} if _phys_conv_map else None
        pipe = M.resolve_damage_pipeline(
            base_min_map,
            base_max_map,
            skill_conv=skill_conv_map,
            global_conv=global_conv,
            gain_from_type=gain_from_type,
            gain_from_all=gain_from_all,
            inc_by_type=inc_by_type,
            more_by_type=more_by_type,
            global_more=eff_more,
            min_more_by_type={"physical": rys_min_m} if abs(rys_min_m - 1.0) > 1e-9 else None,
            max_more_by_type={"physical": p_max_m} if abs(p_max_m - 1.0) > 1e-9 else None,
            round_endpoints=False,
        )
        # Conviction Lucky Phys applies strictly on whichever Weapon Set holds Conviction (13437)!
        is_lucky_p = (ws1_mastery == "13437") if use_ws1_eff else eff_lucky_phys
        d_p = (
            0.0
            if aof_active
            else (
                M.lucky_range_expected(pipe.min_by_type["physical"], pipe.max_by_type["physical"])
                if is_lucky_p
                else pipe.avg_by_type["physical"]
            )
        )
        d_c = 0.0 if (aof_active or no_ele_chaos) else pipe.avg_by_type["cold"]
        d_f = 0.0 if no_ele_chaos else pipe.avg_by_type["fire"]
        d_l = 0.0 if (aof_active or no_ele_chaos) else pipe.avg_by_type["lightning"]
        d_ch = 0.0 if (aof_active or no_ele_chaos) else pipe.avg_by_type["chaos"]

        # Crit & Hit Chance (P1-6: PoB2 second accuracy check on crits; BASE * INC CritMultiplier; Supercritical!)
        cdb_flat_ref = cdb_flat_base_ws1 if use_ws1_eff else cdb_flat_base
        bleed_cdb_add = (
            cdb_flat_ref * ((st_ref["bleeding_enemy_crit_dmg"] * max(0.0, min(1.0, enemy_bleeding_frac))) / 100.0)
            if is_boss
            else 0.0
        )
        sup_cdb_add = cdb_flat_ref * (extra_inc_cdb / 100.0) if abs(extra_inc_cdb) > 1e-9 else 0.0
        has_custom_crit = (abs(extra_inc_cdb) > 1e-9) or (abs(crit_chance_more_mult - 1.0) > 1e-9)
        crit_ignores_ele = gg.get("crit_ignores_ele_res", 0.0) > 0.0
        if use_ws1_eff:
            hc = hit_chance_ws1 if hit_chance_override is None else hit_chance_override
            pc_use = min(1.0, max(0.0, p_crit_ws1 * crit_chance_more_mult))
            if is_boss:
                if bleed_cdb_add > 0.0 or hit_chance_override is not None or has_custom_crit or crit_ignores_ele:
                    ce_obj = _crit_exp(
                        pc_use, hc, (cdb_low_life_ws1 if enemy_low_life else cdb_base_ws1) + bleed_cdb_add + sup_cdb_add
                    )
                    cm = ce_obj.damage_multiplier
                    eff_cc = ce_obj.effective_crit_chance
                else:
                    cm = crit_mult_low_life_ws1 if enemy_low_life else crit_mult_ws1
                    eff_cc = crit_exp_ws1.effective_crit_chance
            else:
                if hit_chance_override is not None or has_custom_crit:
                    ce_obj = _crit_exp(pc_use, hc, cdb_clear_ws1 + sup_cdb_add)
                    cm = ce_obj.damage_multiplier
                    eff_cc = ce_obj.effective_crit_chance
                else:
                    cm = crit_mult_clear_ws1
                    eff_cc = crit_exp_ws1.effective_crit_chance
        else:
            hc = hit_chance if hit_chance_override is None else hit_chance_override
            pc_use = min(1.0, max(0.0, p_crit * crit_chance_more_mult))
            if is_boss:
                if bleed_cdb_add > 0.0 or hit_chance_override is not None or has_custom_crit or crit_ignores_ele:
                    ce_obj = _crit_exp(
                        pc_use, hc, (cdb_low_life if enemy_low_life else cdb_base) + bleed_cdb_add + sup_cdb_add
                    )
                    cm = ce_obj.damage_multiplier
                    eff_cc = ce_obj.effective_crit_chance
                else:
                    cm = crit_mult_low_life if enemy_low_life else crit_mult
                    eff_cc = crit_exp_base.effective_crit_chance
            else:
                if hit_chance_override is not None or has_custom_crit:
                    ce_obj = _crit_exp(pc_use, hc, cdb_clear + sup_cdb_add)
                    cm = ce_obj.damage_multiplier
                    eff_cc = ce_obj.effective_crit_chance
                else:
                    cm = crit_mult_clear
                    eff_cc = crit_exp_base.effective_crit_chance

        pre_mit_phys_hit = d_p * cm
        # Elemental & Chaos mitigation via `core.mechanics.effective_penetration_res` (preserving negative Rakiata res!)
        # + Beacon of Azis (`Beacon_of_Azis.txt`: Critical Hits ignore Enemy Monster Elemental Resistances -> 0% res on crits!)
        if not is_boss:
            e_mit_c = e_mit_f = e_mit_l = ch_mit = 1.0
        else:
            eff_ele_res = -boss_ele if use_rakiata else M.effective_penetration_res(boss_ele, ele_pen)
            if crit_ignores_ele and not use_rakiata:
                # Non-crit share uses (1 - eff_ele_res), crit share ignores Ele Res -> 1.0!
                # Weight by actual damage share of crits vs non-crits:
                crit_dmg_share = (
                    (eff_cc * (1.0 + (cm - 1.0) / max(1e-9, eff_cc))) / max(1e-9, cm) if eff_cc > 1e-9 else 0.0
                )
                crit_dmg_share = max(0.0, min(1.0, crit_dmg_share))
                e_mit_val = crit_dmg_share * 1.0 + (1.0 - crit_dmg_share) * (1.0 - eff_ele_res)
                e_mit_c = e_mit_f = e_mit_l = e_mit_val
            else:
                e_mit_c = e_mit_f = e_mit_l = 1.0 - eff_ele_res
            ch_mit = 1.0 - boss_chaos

        _np_sum = d_c * e_mit_c + d_f * e_mit_f + d_l * e_mit_l + d_ch * ch_mit
        if cold_leech_enabled:
            _last_eval_cold_frac[0] = (d_c * e_mit_c / _np_sum) if _np_sum > 1e-12 else 0.0
        e_out = _np_sum * cm * hc
        if defer_armour:
            # Return (linear_nonphys_out, pre_armour_phys_out, pre_armour_single_hit_phys) so nonlinear
            # PoE2 Enemy Armour DR (`A / (A + 10*D)`) is evaluated AFTER Combo/Burgeon/Rage/Banner/Mark!
            return e_out, pre_mit_phys_hit * hc, pre_mit_phys_hit

        # Per-hit Enemy Armour reduction (8063 Pinnacle Lv82, 75% monster cap) + Fully Broken Armour (+25% Phys hit taken!)
        if boss_armour > 0.0 and pre_mit_phys_hit > 0.0:
            ar_dr = M.enemy_armour_reduction(boss_armour, pre_mit_phys_hit, fully_broken=fully_broken_armour)
        else:
            ar_dr = 0.0
        broken_phys_m = (1.0 + M.FULLY_BROKEN_ARMOUR_PHYS_TAKEN_INC) if fully_broken_armour else 1.0
        p_mit = (1.0 - ar_dr) * broken_phys_m
        p_out = pre_mit_phys_hit * p_mit * hc
        if return_pre_mit_phys:
            return (p_out + e_out), p_out, pre_mit_phys_hit * hc
        if return_split:
            return (p_out + e_out), p_out
        return p_out + e_out

    # 8. Boss & Clear Parameters
    boss_res_frac = gg.get("boss_life_reserved_pct", 0.0) / 100.0
    bp_res_div = max(0.10, 1.0 - boss_res_frac)
    boss_eff_hp = 32_000_000.0 * bp_res_div
    low_life_hp_share = min(1.0, 0.35 / bp_res_div)
    high_life_hp_share = max(0.0, 1.0 - low_life_hp_share)
    low_life_dmg_threshold = max(0.0, boss_eff_hp - 32_000_000.0 * 0.35)
    has_low_life_mods = (
        tst["low_life_enemy_hit_dmg"] > 0.0
        or tst["low_life_enemy_crit_dmg"] > 0.0
        or (use_ws1_ruin and (tst_ws1["low_life_enemy_hit_dmg"] > 0.0 or tst_ws1["low_life_enemy_crit_dmg"] > 0.0))
    )

    can_bleed_phys = (base_p_hit > 0.0) and (not no_phys) and (not aof_active)
    bleed_chance_pct_ws2 = (
        (tst["bleed_chance"] + gg.get("bleed_chance", 0.0) + bp.bleed_chance_pct) if can_bleed_phys else 0.0
    )
    bleed_chance_pct_ws1 = (
        (
            (tst_ws1["bleed_chance"] if use_ws1_ruin else tst["bleed_chance"])
            + gg.get("bleed_chance", 0.0)
            + bp.bleed_chance_pct
        )
        if can_bleed_phys
        else 0.0
    )
    bleed_chance_frac_ws2 = min(1.0, max(0.0, bleed_chance_pct_ws2 / 100.0))
    bleed_chance_frac_ws1 = min(1.0, max(0.0, bleed_chance_pct_ws1 / 100.0))
    base_bleed_dur = 1.0 if "Crimson Assault" in active_keystones else M.BLEED_DURATION_MONSTER_S
    bleed_dur_s = (
        base_bleed_dur
        * (1.0 + (tst["inc_bleed_dur"] + tst.get("ailment_dur_inc", 0.0)) / 100.0)
        / max(0.1, 1.0 + tst["bleed_faster_pct"] / 100.0)
    )
    # P1-4: Herald of Blood permanent Bleed Magnitude buff (`Herald_of_Blood.txt:302-313`, `act_str.lua:7603-7604`: lv + 6%!)
    hob_active_buff = "Herald of Blood" in active_spirit_gems
    hob_gem_lv = min(20, other_base_lv) + prism_bonuses.get("herald_of_blood_gem_lv", 0)
    hob_bleed_mag_inc = float(min(36, hob_gem_lv + 6)) if hob_active_buff else 0.0
    # P2-10: Per-active-Bleed causal Aggravation (incl. Vaal Artefacts +10% Aggravate!)
    bleed_crimson_assault = "Crimson Assault" in active_keystones
    bleed_aggravate_chance = min(
        1.0,
        max(0.0, (jwl_extra.get("aggravate_bleeding_chance", 0.0) + (10.0 if eff_vaal_artefacts else 0.0)) / 100.0),
    )
    bleed_base_mag_mult = (
        M.BLEED_BASE_DPS_FRAC
        * (1.0 + tst["bleed_faster_pct"] / 100.0)
        * (
            1.0
            + (
                tst.get("bleed_mag_inc", 0.0)
                + tst.get("inc_bleed_mag", 0.0)
                + gg.get("bleed_mag_inc", 0.0)
                + hob_bleed_mag_inc
            )
            / 100.0
        )
    )
    # P2-8: Bloodied Blade ordinary 20Q grants 20% more Magnitude of Bleeding inflicted (`Bloodied_Blade.txt:61-62`, `act_str.lua:23136`)
    bb_20q_bleed_more = 1.20
    has_bleed_dmg_mod = (
        tst["bleeding_enemy_attack_dmg"] > 0.0
        or tst["bleeding_enemy_crit_dmg"] > 0.0
        or tst.get("inc_hit_vs_ailment", 0.0) > 0.0
        or (
            use_ws1_ruin
            and (
                tst_ws1["bleeding_enemy_attack_dmg"] > 0.0
                or tst_ws1["bleeding_enemy_crit_dmg"] > 0.0
                or tst_ws1.get("inc_hit_vs_ailment", 0.0) > 0.0
            )
        )
    )

    is_maa_dual = bp.key == "master_at_arms_blood_sand_sword"
    is_maa_early_real = is_maa_dual and tier_norm == "early"
    is_maa_mid_real = is_maa_dual and tier_norm == "mid"
    is_maa_late_real = is_maa_dual and tier_norm == "late"
    is_maa_nonchase = is_maa_early_real or is_maa_mid_real or is_maa_late_real
    cyc_as_src = tot_inc_as_ws1 if use_ws1_ruin else tot_inc_as
    # Priority 1 gem tags (`act_str.lua`): ONLY Worldcutter & Cyclone have `SkillType.Channel`!
    wc_chan_spd = tst["inc_channel_skill_speed"]
    cyc_chan_spd = tst_ws1["inc_channel_skill_speed"] if use_ws1_ruin else tst["inc_channel_skill_speed"]

    # Priority-1 support category exclusivity guard (`data/poe2db_1.0/Magnified_Area_I.txt`, `Magnified_Area_II.txt`,
    # `Concentrated_Area.txt`, `Voranas_Siege.txt`): a skill cannot socket two supports sharing a Category.
    _SUPPORT_CATEGORY_MAP: dict[str, tuple[str, ...]] = {
        "Magnified Area I": ("Increased Area of Effect",),
        "Magnified Area II": ("Increased Area of Effect",),
        "Concentrated Area": ("Concentrated Area",),
        "Vorana's Siege": ("Increased Area of Effect", "Concentrated Area"),
        "Efficiency I": ("Efficiency",),
        "Efficiency II": ("Efficiency",),
        "Close Combat I": ("Close Combat",),
        "Close Combat II": ("Close Combat",),
        "Rapid Attacks I": ("Rapid Attacks",),
        "Rapid Attacks II": ("Rapid Attacks",),
        "Brutality I": ("Brutality",),
        "Brutality II": ("Brutality",),
        "Pure Brutality": ("Brutality",),
        "Burgeon I": ("Burgeon",),
        "Burgeon II": ("Burgeon",),
        "Cooldown Recovery I": ("Cooldown Recovery",),
        "Cooldown Recovery II": ("Cooldown Recovery",),
        "Prolonged Duration I": ("Prolonged Duration",),
        "Prolonged Duration II": ("Prolonged Duration",),
        "Armour Demolisher I": ("Armour Demolisher",),
        "Armour Demolisher II": ("Armour Demolisher",),
        "Uruk's Smelting": ("Armour Demolisher",),
        "Zerphi's Infamy": ("Zerphi's Legacy",),
        "Meginord's Pride": ("Meginord's Pride",),
        "Heightened Charges": ("Heightened Charges",),
        "Vampirism": ("Boosted Strike",),
        "Silas' Hunger": ("Boosted Strike",),
        "Ancestral Call I": ("Boosted Strike",),
        "Ancestral Call II": ("Boosted Strike",),
        "Ancestral Advantage": ("Ancestral Advantage",),
        "Echoing Cry": ("Echoing Cry",),
        "Blazing Critical": ("Blazing Critical",),
        "Exploit Weakness": ("Exploit Weakness",),
    }

    def _assert_support_categories_legal(skill_nm: str, sups: Sequence[str] | None) -> None:
        if not sups:
            return
        seen_cats: dict[str, str] = {}
        for _sn in sups:
            for _cat in _SUPPORT_CATEGORY_MAP.get(_sn, ()):
                if _cat in seen_cats:
                    raise ValueError(
                        f"Illegal support category conflict on {skill_nm}: {_sn!r} conflicts with "
                        f"{seen_cats[_cat]!r} (shared Category: {_cat!r})"
                    )
                seen_cats[_cat] = _sn
        _sset = set(sups)
        if "Meginord's Pride" in _sset and "Zerphi's Infamy" in _sset:
            raise ValueError(
                f"Illegal support combination on {skill_nm}: 'Meginord's Pride' cannot support a skill that "
                "already requires Glory via 'Zerphi's Infamy' (sup_str.lua:SupportMeginordsPridePlayer excludes CanGainGlory)."
            )
        if skill_nm == "Sandblast" and "Meginord's Pride" in _sset:
            raise ValueError(
                "Illegal support combination on Sandblast: 'Meginord's Pride' cannot support skills which already "
                "require Glory (act_str.lua:SandblastPlayer has SkillType.CanGainGlory)."
            )

    _assert_support_categories_legal("Worldcutter", bp.wc_supports)
    _assert_support_categories_legal("Cyclone", bp.cyc_supports)
    _assert_support_categories_legal("Sandblast", bp.sb_supports)
    _assert_support_categories_legal("Bloodied Blade", bp.bb_supports)
    _assert_support_categories_legal("Sand Scour", bp.ss_supports)
    _assert_support_categories_legal("War Banner", bp.wb_supports)
    _assert_support_categories_legal("Infernal Cry", bp.icry_supports)
    _assert_support_categories_legal("Rending Dash", bp.rd_supports)
    _assert_support_categories_legal("Eviscerate", bp.eviscerate_supports)
    _assert_support_categories_legal("Slicing Winds", bp.slicing_winds_supports)
    _assert_support_categories_legal("Engage", bp.engage_supports)

    # Resolve Support Gems (either explicit searched tuples on `V3Blueprint` or backwards-compatible defaults)
    cc2_more = 1.0 + 0.30 * max(0.0, min(1.0, (3.5 - bp.cc2_dist_m) / 2.5))
    # Keep raw hit DPS strictly mechanical (`Concentrated Area` = 1.30x more Area Damage, 50% less AoE -> 0.707x radius).
    # Moving-boss AoE coverage is evaluated ONCE per affected skill as a labeled coverage proxy (`wc_moving_boss_coverage_proxy`).
    wc_aoe_sup_add = 0.0
    if bp.wc_supports is not None:
        wc_s = set(bp.wc_supports)
        wc_has_combo_finisher = "Combo Finisher II" in wc_s
        wc_has_hourglass = "Hourglass" in wc_s
        wc_has_ancestral_call = ("Ancestral Call II" in wc_s) or ("Ancestral Call I" in wc_s)
        if wc_has_hourglass and wc_has_combo_finisher:
            raise ValueError(
                "Illegal support combination on Worldcutter: Hourglass (adds SkillType.Cooldown, sup_int.lua:5613) "
                "is mutually exclusive with Combo Finisher II (excludes SkillType.Cooldown, sup_dex.lua:1409)."
            )
        if wc_has_ancestral_call and wc_has_combo_finisher:
            raise ValueError(
                "Illegal support combination on Worldcutter: Combo Finisher II (adds SkillType.HasUsageCondition, "
                "sup_dex.lua:1408) is mutually exclusive with Ancestral Call (excludes SkillType.HasUsageCondition, "
                "sup_str.lua:142)."
            )
        wc_has_rageforged = "Rageforged II" in wc_s
        wc_has_culmination = ("Culmination II" in wc_s) and (not wc_has_combo_finisher)
        wc_has_burgeon = "Burgeon II" in wc_s
        uses_rakiata_wc = "Rakiata's Flow" in wc_s
        uses_atalui = "Atalui's Bloodletting" in wc_s
        wc_has_heft = "Heft" in wc_s
        wc_has_execute = "Execute II" in wc_s
        wc_has_conc = "Concentrated Area" in wc_s
        wc_has_impale = "Impale" in wc_s
        wc_has_silas = "Silas' Hunger" in wc_s
        wc_has_uruk = "Uruk's Smelting" in wc_s
        wc_has_zerphi = "Zerphi's Infamy" in wc_s
        wc_has_meginord = "Meginord's Pride" in wc_s
        wc_has_vampirism = "Vampirism" in wc_s
        wc_has_blazing_crit = "Blazing Critical" in wc_s
        wc_has_exploit_weakness = "Exploit Weakness" in wc_s
        wc_ab_more_m = (
            1.70
            if (wc_has_uruk or "Armour Demolisher II" in wc_s)
            else (1.50 if "Armour Demolisher I" in wc_s else 1.0)
        )
        if "Magnified Area II" in wc_s:
            wc_aoe_sup_add += 45.0
        elif "Magnified Area I" in wc_s or "Vorana's Siege" in wc_s:
            wc_aoe_sup_add += 35.0
        if wc_has_zerphi:
            # Priority-1 `sup_str.lua:8949`, live `poe2db.tw/us/Zerphis_Infamy`: 50% INCREASED AoE (NOT more!)
            wc_aoe_sup_add += 50.0
        wc_extra_fire_sup = 25.0 if "Fire Attunement" in wc_s else 0.0
        wc_cold_light_more = 0.50 if "Fire Attunement" in wc_s else 1.0
        wc_no_ele_chaos = "Pure Brutality" in wc_s
        wc_phys_more = (
            (1.35 if "Heavy Swing" in wc_s else 1.0)
            * (1.30 if wc_no_ele_chaos else 1.0)
            * (1.30 if wc_has_silas else 1.0)
        )
        wc_extra_phys_sup = 30.0 if "Brutality II" in wc_s else 0.0
        wc_ele_more = (0.50 if "Brutality II" in wc_s else 1.0) * (1.25 if "Elemental Armament II" in wc_s else 1.0)
        wc_extra_inc_cdb = 75.0 if "Supercritical" in wc_s else 0.0
        wc_crit_chance_more = 0.80 if "Supercritical" in wc_s else 1.0
        rigwald_wc_pen = (-10.0 if "Rigwald's Ferocity" in wc_s else 0.0) + (
            20.0 if "Rapid Attacks II" in wc_s else 0.0
        )
        heavy_swing_as_m = 0.90 if "Heavy Swing" in wc_s else 1.0
        wc_eff2_more = 0.60 if "Efficiency II" in wc_s else 1.0
        wc_sup_no_combo = 1.0
        if "Close Combat II" in wc_s:
            wc_sup_no_combo *= cc2_more
        if wc_has_conc:
            wc_sup_no_combo *= 1.30
        if "Vorana's Siege" in wc_s:
            wc_sup_no_combo *= 1.25
        if "Rigwald's Ferocity" in wc_s:
            wc_sup_no_combo *= 1.30
        if "Stoicism II" in wc_s:
            wc_sup_no_combo *= 1.20  # Conservative 4s avg (+5%/s up to 30%, resets on Dodge Roll/Travel)
        if wc_has_hourglass:
            wc_sup_no_combo *= 1.30  # Hourglass (sup_int.lua:5633): 30% more Damage + 10.0s Cooldown gate in timeline
        if wc_has_zerphi:
            # Priority-1 `sup_str.lua:8950`: 50% more Damage (STRICTLY gated by 50 Glory from 1,000 Life spent on OTHER skills!)
            wc_sup_no_combo *= 1.50
        if wc_has_meginord:
            # Priority-1 `sup_str.lua:SupportMeginordsPridePlayer`: +20% more Damage, 30 Glory req, inflicts Sundered Armour on FBA
            wc_sup_no_combo *= 1.20
        wc_cost_m = 1.0
        for _sn in bp.wc_supports:
            if _sn in (
                "Burgeon II",
                "Close Combat II",
                "Heft",
                "Rakiata's Flow",
                "Brutality II",
                "Pure Brutality",
                "Elemental Armament II",
                "Open Wound",
                "Impale",
                "Silas' Hunger",
                "Ancestral Call I",
                "Ancestral Call II",
                "Vampirism",
                "Exploit Weakness",
            ):
                wc_cost_m *= 1.20
            elif _sn in ("Execute II", "Excision"):
                wc_cost_m *= 1.10
            elif _sn in ("Magnified Area I", "Magnified Area II"):
                wc_cost_m *= 1.30
    else:
        wc_has_combo_finisher = is_maa_dual
        wc_has_hourglass = False
        wc_has_ancestral_call = False
        wc_has_rageforged = False
        wc_has_culmination = False
        wc_has_burgeon = True
        wc_has_execute = False
        wc_has_conc = False
        wc_has_impale = False
        wc_has_silas = False
        wc_has_uruk = False
        wc_has_zerphi = False
        wc_has_meginord = False
        wc_has_vampirism = False
        wc_has_blazing_crit = False
        wc_has_exploit_weakness = False
        wc_ab_more_m = 1.0
        wc_extra_fire_sup = 0.0
        wc_cold_light_more = 1.0
        wc_no_ele_chaos = False
        wc_extra_phys_sup = 0.0
        wc_ele_more = 1.0
        wc_extra_inc_cdb = 0.0
        wc_crit_chance_more = 1.0
        rigwald_wc_pen = 0.0 if is_maa_nonchase else -10.0
        heavy_swing_as_m = 0.90 if is_maa_mid_real else 1.0
        if bp.v7_maa_supports and is_maa_late_real:
            uses_rakiata_wc = False
            uses_atalui = True
            wc_has_heft = False
            wc_phys_more = 1.0
            wc_cost_m = 1.00 * 1.20 * 1.20 * 1.00 * 1.00
            wc_eff2_more = 1.0
            vorana_or_atalui_more = 1.25
        elif bp.v7_maa_supports and is_maa_dual and tier_norm == "chase" and (not bp.chase_use_atalui):
            uses_rakiata_wc = True
            uses_atalui = False
            wc_has_heft = False
            wc_phys_more = 1.0
            wc_cost_m = 1.20 * 1.20 * 1.00 * 1.00 * 1.20
            wc_eff2_more = 1.0
            vorana_or_atalui_more = cc2_more
        elif bp.v7_maa_supports and is_maa_dual and tier_norm == "chase" and bp.chase_use_atalui:
            uses_rakiata_wc = True
            uses_atalui = True
            wc_has_heft = False
            wc_phys_more = 1.0
            wc_cost_m = 1.20 * 1.00 * 1.00 * 1.00 * 1.20
            wc_eff2_more = 1.0
            vorana_or_atalui_more = 1.0
        else:
            uses_rakiata_wc = not is_maa_nonchase
            uses_atalui = has_blood_magic and (not is_maa_nonchase)
            wc_has_heft = is_maa_nonchase
            wc_phys_more = 1.35 if is_maa_mid_real else 1.0
            if is_maa_early_real:
                wc_cost_m = 1.00 * 1.20 * 1.20 * 1.20
                wc_eff2_more = 0.60
            elif is_maa_mid_real or is_maa_late_real:
                wc_cost_m = 1.00 * 1.20 * 1.20 * 1.00 * 1.20
                wc_eff2_more = 1.0
            else:
                wc_cost_m = 1.00 * 1.20 * 1.00 * 1.00 * 1.20
                wc_eff2_more = 1.0
            vorana_or_atalui_more = 1.0 if uses_atalui else 1.25
        if is_maa_early_real or is_maa_mid_real:
            wc_sup_no_combo = cc2_more
        elif is_maa_late_real:
            wc_sup_no_combo = cc2_more * vorana_or_atalui_more
        else:
            wc_sup_no_combo = 1.30 * vorana_or_atalui_more
    wc_sand_cov_m = 1.0
    wc_inc_aoe = tst["inc_aoe"] + gg.get("inc_aoe", 0.0) + wc_aoe_sup_add
    wc_aoe_more_m = 0.50 if wc_has_conc else 1.0
    # Labeled Worldcutter AoE radius multiplier & smooth moving-boss coverage proxy
    # (evaluated ONCE in objective, scaled strictly to Worldcutter's actual boss DPS share)
    wc_aoe_radius_mult = round(math.sqrt(max(0.1, (1.0 + wc_inc_aoe / 100.0) * wc_aoe_more_m)), 3)
    wc_moving_boss_coverage_proxy = compute_wc_moving_boss_coverage_proxy(wc_aoe_radius_mult)

    if bp.sb_supports is not None:
        sb_s = set(bp.sb_supports)
        sb_has_heft = "Heft" in sb_s
        sb_has_execute = "Execute II" in sb_s
        sb_has_conc = "Concentrated Area" in sb_s
        sb_has_impale = "Impale" in sb_s
        sb_has_rageforged = "Rageforged II" in sb_s
        sb_has_hourglass = "Hourglass" in sb_s
        sb_has_uruk = "Uruk's Smelting" in sb_s
        sb_has_zerphi = "Zerphi's Infamy" in sb_s
        sb_has_blazing_crit = "Blazing Critical" in sb_s
        sb_has_exploit_weakness = "Exploit Weakness" in sb_s
        sb_ab_more_m = (
            1.70
            if (sb_has_uruk or "Armour Demolisher II" in sb_s)
            else (1.50 if "Armour Demolisher I" in sb_s else 1.0)
        )
        sb_extra_fire_sup = 25.0 if "Fire Attunement" in sb_s else 0.0
        sb_cold_light_more = 0.50 if "Fire Attunement" in sb_s else 1.0
        sb_no_ele_chaos = "Pure Brutality" in sb_s
        sb_phys_more = (1.35 if "Heavy Swing" in sb_s else 1.0) * (1.30 if sb_no_ele_chaos else 1.0)
        sb_extra_phys_sup = 30.0 if "Brutality II" in sb_s else 0.0
        sb_ele_more = (0.50 if "Brutality II" in sb_s else 1.0) * (1.25 if "Elemental Armament II" in sb_s else 1.0)
        sb_extra_inc_cdb = 75.0 if "Supercritical" in sb_s else 0.0
        sb_crit_chance_more = 0.80 if "Supercritical" in sb_s else 1.0
        sb_uses_rakiata = "Rakiata's Flow" in sb_s
        sb_uses_atalui = "Atalui's Bloodletting" in sb_s
        sb_as_m = 0.90 if "Heavy Swing" in sb_s else 1.0
        sb_rigwald_pen = (-10.0 if "Rigwald's Ferocity" in sb_s else 0.0) + (
            20.0 if "Rapid Attacks II" in sb_s else 0.0
        )
        sb_eff2_more = 0.60 if "Efficiency II" in sb_s else 1.0
        sb_sup_more = 1.0
        if "Close Combat II" in sb_s:
            sb_sup_more *= cc2_more
        if sb_has_conc:
            sb_sup_more *= 1.30
        if "Vorana's Siege" in sb_s:
            sb_sup_more *= 1.25
        if "Rigwald's Ferocity" in sb_s:
            sb_sup_more *= 1.30
        if "Stoicism II" in sb_s:
            sb_sup_more *= 1.20
        if sb_has_hourglass:
            sb_sup_more *= 1.30  # Hourglass (sup_int.lua:5633): 30% more Damage + 10.0s Cooldown gate in timeline
        if sb_has_zerphi:
            # Priority-1 `sup_str.lua:8950`: 50% more Damage; stacks +50 Glory req onto Sandblast's 100 Glory -> 150 Glory!
            sb_sup_more *= 1.50
        sb_cost_m = 1.0
        for _sn in bp.sb_supports:
            if _sn in (
                "Close Combat II",
                "Heft",
                "Rakiata's Flow",
                "Brutality II",
                "Pure Brutality",
                "Elemental Armament II",
                "Open Wound",
                "Impale",
                "Exploit Weakness",
            ):
                sb_cost_m *= 1.20
            elif _sn in ("Execute II", "Excision"):
                sb_cost_m *= 1.10
            elif _sn == "Magnified Area II":
                sb_cost_m *= 1.30
    else:
        sb_has_heft = True
        sb_has_execute = False
        sb_has_conc = False
        sb_has_impale = False
        sb_has_rageforged = False
        sb_has_hourglass = False
        sb_has_uruk = False
        sb_has_zerphi = False
        sb_has_blazing_crit = False
        sb_has_exploit_weakness = False
        sb_ab_more_m = 1.0
        sb_extra_fire_sup = 0.0
        sb_cold_light_more = 1.0
        sb_no_ele_chaos = False
        sb_phys_more = 1.0
        sb_extra_phys_sup = 0.0
        sb_ele_more = 1.0
        sb_extra_inc_cdb = 0.0
        sb_crit_chance_more = 1.0
        sb_uses_rakiata = False
        sb_uses_atalui = False
        sb_as_m = 1.0
        sb_rigwald_pen = 0.0
        sb_eff2_more = 1.0
        sb_sup_more = cc2_more
        sb_cost_m = 1.30 * 1.20 * 1.20

    # Brutality_II.txt:11-15 and 1.0.0 history. Apply the gain before mitigation,
    # including on secondary hits, never to the Cyclone enhanced by the stance.
    def setup_hit_mods(links):
        if "Brutality II" in links:
            return {"extra_phys_bonus": 30.0, "ele_more_mult": 0.50}
        return {}

    bb_hit_mods = setup_hit_mods(bp.bb_supports or ())
    ss_hit_mods = setup_hit_mods(bp.ss_supports or ())
    if bp.bb_supports is not None:
        bb_s = set(bp.bb_supports)
        bb_has_heft = "Heft" in bb_s
        bb_as_add = 20.0 if "Rapid Attacks II" in bb_s else 0.0
        bb_eff2_more = 0.60 if "Efficiency II" in bb_s else 1.0
        bb_has_perpetual = "Perpetual Charge" in bb_s
        bb_has_uruk = "Uruk's Smelting" in bb_s
        bb_has_zerphi = "Zerphi's Infamy" in bb_s
        bb_has_meginord = "Meginord's Pride" in bb_s
        bb_has_blazing_crit = "Blazing Critical" in bb_s
        bb_has_exploit_weakness = "Exploit Weakness" in bb_s
        bb_ab_more_m = (
            1.70
            if (bb_has_uruk or "Armour Demolisher II" in bb_s)
            else (1.50 if "Armour Demolisher I" in bb_s else 1.0)
        )
        bb_sup_more = (1.50 if bb_has_zerphi else 1.0) * (1.20 if bb_has_meginord else 1.0)
        bb_cost_m = 1.0
        for _sn in bp.bb_supports:
            if _sn in ("Heft", "Open Wound", "Brutality II", "Pure Brutality", "Exploit Weakness"):
                bb_cost_m *= 1.20
            elif _sn == "Perpetual Charge":
                bb_cost_m *= 1.30
        bb_has_ow = "Open Wound" in bb_s
    else:
        bb_has_heft = has_blood_magic
        bb_as_add = 20.0
        bb_eff2_more = 0.60 if not has_blood_magic else 1.0
        bb_has_perpetual = False
        bb_has_uruk = False
        bb_has_zerphi = False
        bb_has_meginord = False
        bb_has_blazing_crit = False
        bb_has_exploit_weakness = False
        bb_ab_more_m = 1.0
        bb_sup_more = 1.0
        bb_cost_m = 1.20 if has_blood_magic else 1.0
        bb_has_ow = False

    if bp.ss_supports is not None:
        ss_s = set(bp.ss_supports)
        ss_has_heft = "Heft" in ss_s
        ss_as_add = 20.0 if "Rapid Attacks II" in ss_s else 0.0
        ss_eff2_more = 0.60 if "Efficiency II" in ss_s else 1.0
        ss_has_perpetual = "Perpetual Charge" in ss_s
        ss_has_uruk = "Uruk's Smelting" in ss_s
        ss_has_zerphi = "Zerphi's Infamy" in ss_s
        ss_has_meginord = "Meginord's Pride" in ss_s
        ss_has_blazing_crit = "Blazing Critical" in ss_s
        ss_has_exploit_weakness = "Exploit Weakness" in ss_s
        ss_ab_more_m = (
            1.70
            if (ss_has_uruk or "Armour Demolisher II" in ss_s)
            else (1.50 if "Armour Demolisher I" in ss_s else 1.0)
        )
        ss_sup_more = (1.50 if ss_has_zerphi else 1.0) * (1.20 if ss_has_meginord else 1.0)
        ss_cost_m = 1.0
        for _sn in bp.ss_supports:
            if _sn in ("Heft", "Open Wound", "Brutality II", "Pure Brutality", "Exploit Weakness"):
                ss_cost_m *= 1.20
            elif _sn == "Perpetual Charge":
                ss_cost_m *= 1.30
        ss_has_ow = "Open Wound" in ss_s
    else:
        ss_has_heft = has_blood_magic
        ss_as_add = 20.0
        ss_eff2_more = 0.60 if not has_blood_magic else 1.0
        ss_has_perpetual = False
        ss_has_uruk = False
        ss_has_zerphi = False
        ss_has_meginord = False
        ss_has_blazing_crit = False
        ss_has_exploit_weakness = False
        ss_ab_more_m = 1.0
        ss_sup_more = 1.0
        ss_cost_m = 1.20 if has_blood_magic else 1.0
        ss_has_ow = False

    # Sniper's Mark supports (`Cooldown Recovery I/II` 1.30x, `Eternal Mark` 1.10x, `Efficiency II` 0.60x)
    if bp.smark_supports is not None:
        _assert_support_categories_legal("Sniper's Mark", bp.smark_supports)
        sm_s = set(bp.smark_supports)
    else:
        sm_s = {"Cooldown Recovery II", "Efficiency II"} if not has_blood_magic else {"Cooldown Recovery II"}
    smark_has_cdr2 = "Cooldown Recovery II" in sm_s
    smark_has_cdr1 = ("Cooldown Recovery I" in sm_s) and not smark_has_cdr2
    smark_has_eternal = "Eternal Mark" in sm_s
    smark_has_eff2 = "Efficiency II" in sm_s
    smark_cost_m = (1.30 if (smark_has_cdr2 or smark_has_cdr1) else 1.0) * (1.10 if smark_has_eternal else 1.0)
    smark_eff_m_cfg = 0.60 if smark_has_eff2 else 1.0

    # Rending Dash supports (`Cooldown Recovery I/II` 1.30x, `Rapid Attacks II`, `Momentum` 1.20x, `Efficiency II` 0.60x)
    rd_s = (
        set(bp.rd_supports)
        if bp.rd_supports is not None
        else ({"Efficiency II", "Rapid Attacks II"} if not has_blood_magic else {"Rapid Attacks II", "Momentum"})
    )
    rd_has_cdr2 = "Cooldown Recovery II" in rd_s
    rd_has_cdr1 = ("Cooldown Recovery I" in rd_s) and not rd_has_cdr2
    rd_has_rapid = "Rapid Attacks II" in rd_s
    rd_has_mom = "Momentum" in rd_s
    rd_has_eff2 = "Efficiency II" in rd_s
    rd_has_meginord = "Meginord's Pride" in rd_s
    rd_has_blazing_crit = "Blazing Critical" in rd_s
    rd_has_uruk = "Uruk's Smelting" in rd_s
    rd_has_exploit_weakness = "Exploit Weakness" in rd_s
    rd_ab_more_m = (
        1.70 if (rd_has_uruk or "Armour Demolisher II" in rd_s) else (1.50 if "Armour Demolisher I" in rd_s else 1.0)
    )
    rd_cost_m = (1.30 if (rd_has_cdr2 or rd_has_cdr1) else 1.0) * (1.20 if rd_has_mom else 1.0)
    # Heft.txt:49-63, Close_Combat_II.txt:9-16. Use the same 2m pack distance as Cyclone.
    rd_cost_m *= 1.20 ** len(rd_s & {"Heft", "Brutality II", "Close Combat II", "Exploit Weakness"})
    rd_eff2_more = 0.60 if rd_has_eff2 else 1.0

    # Cyclone & Infernal Cry supports (honor explicit bp.cyc_supports / bp.icry_supports!)
    if bp.cyc_supports is not None:
        cyc_s = set(bp.cyc_supports)
        cyc_has_mag = "Magnified Area II" in cyc_s
        cyc_has_mag1 = "Magnified Area I" in cyc_s
        cyc_has_vorana = "Vorana's Siege" in cyc_s
        cyc_has_mom = "Momentum" in cyc_s
        cyc_has_burg = "Burgeon II" in cyc_s
        cyc_has_heft = "Heft" in cyc_s
        cyc_has_mob = "Mobility" in cyc_s
        cyc_has_fire_att = "Fire Attunement" in cyc_s
        cyc_has_cold_att = "Cold Attunement" in cyc_s
        cyc_has_light_att = "Lightning Attunement" in cyc_s
        cyc_has_ele_arm2 = "Elemental Armament II" in cyc_s
        cyc_has_cc2 = "Close Combat II" in cyc_s
        cyc_has_brut2 = "Brutality II" in cyc_s
        cyc_has_pure_brut = "Pure Brutality" in cyc_s
        cyc_has_rapid = "Rapid Attacks II" in cyc_s
        cyc_has_rageforged = "Rageforged II" in cyc_s
        cyc_has_ac2 = "Ancestral Call II" in cyc_s
        cyc_has_ac1 = ("Ancestral Call I" in cyc_s) and (not cyc_has_ac2)
        cyc_has_uruk = "Uruk's Smelting" in cyc_s
        cyc_has_zerphi = "Zerphi's Infamy" in cyc_s
        cyc_has_meginord = "Meginord's Pride" in cyc_s
        cyc_has_blazing_crit = "Blazing Critical" in cyc_s
        cyc_has_exploit_weakness = "Exploit Weakness" in cyc_s
        cyc_ab_more_m = (
            1.70
            if (cyc_has_uruk or "Armour Demolisher II" in cyc_s)
            else (1.50 if "Armour Demolisher I" in cyc_s else 1.0)
        )
        cyc_eff2_more = 0.60 if "Efficiency II" in cyc_s else 1.0
        cyc_sup_cost_m = 1.0
        for _sn in bp.cyc_supports:
            if _sn in ("Magnified Area I", "Magnified Area II"):
                cyc_sup_cost_m *= 1.30
            elif _sn in (
                "Momentum",
                "Burgeon II",
                "Heft",
                "Brutality II",
                "Pure Brutality",
                "Close Combat II",
                "Elemental Armament II",
                "Ancestral Call I",
                "Ancestral Call II",
                "Exploit Weakness",
            ):
                cyc_sup_cost_m *= 1.20
            elif _sn in ("Excision", "Execute II"):
                cyc_sup_cost_m *= 1.10
    else:
        cyc_has_mag = True
        cyc_has_mag1 = False
        cyc_has_vorana = False
        cyc_has_mom = True
        cyc_has_burg = not is_maa_early_real
        cyc_has_heft = has_blood_magic and (not bp.use_seething_metal)
        cyc_has_mob = False
        cyc_has_fire_att = False
        cyc_has_cold_att = False
        cyc_has_light_att = False
        cyc_has_ele_arm2 = False
        cyc_has_cc2 = False
        cyc_has_brut2 = False
        cyc_has_pure_brut = False
        cyc_has_rapid = False
        cyc_has_rageforged = False
        cyc_has_ac2 = False
        cyc_has_ac1 = False
        cyc_has_uruk = False
        cyc_has_zerphi = False
        cyc_has_meginord = False
        cyc_has_blazing_crit = False
        cyc_has_exploit_weakness = False
        cyc_ab_more_m = 1.0
        cyc_eff2_more = 0.60 if (is_maa_early_real or not has_blood_magic) else 1.0
        cyc_sup_cost_m = (
            (1.30 * 1.20)
            if is_maa_early_real
            else ((1.30 * 1.20 * 1.20) if not has_blood_magic else (1.30 * 1.20 * 1.20 * 1.20))
        )
    cyc_ac_interval_s = 3.0 if cyc_has_ac2 else (5.0 if cyc_has_ac1 else 0.0)
    cyc_aoe_sup_add = (45.0 if cyc_has_mag else (35.0 if (cyc_has_mag1 or cyc_has_vorana) else 0.0)) + (
        50.0 if cyc_has_zerphi else 0.0
    )
    cyc_boss_vorana_more = (
        (1.25 if cyc_has_vorana else 1.0)
        * (cc2_more if cyc_has_cc2 else 1.0)
        * (1.50 if cyc_has_zerphi else 1.0)
        * (1.20 if cyc_has_meginord else 1.0)
    )
    cyc_as_sup_add = 20.0 if cyc_has_rapid else 0.0
    cyc_extra_fire_sup = 25.0 if cyc_has_fire_att else 0.0
    cyc_extra_cold_sup = 25.0 if cyc_has_cold_att else 0.0
    cyc_extra_light_sup = 25.0 if cyc_has_light_att else 0.0
    cyc_cold_light_more = 0.50 if cyc_has_fire_att else 1.0
    cyc_fire_light_more = 0.50 if cyc_has_cold_att else 1.0
    cyc_fire_cold_more = 0.50 if cyc_has_light_att else 1.0
    cyc_extra_phys_sup = 30.0 if cyc_has_brut2 else 0.0
    cyc_phys_more_sup = 1.30 if cyc_has_pure_brut else 1.0
    cyc_ele_more_sup = (0.50 if cyc_has_brut2 else 1.0) * (1.25 if cyc_has_ele_arm2 else 1.0)
    cyc_no_ele_chaos = cyc_has_pure_brut
    # Close Combat II on map packs: average distance across spin radius (1.0 + 0.30*clamp((3.5 - d)/2.5) at ~2.0m pack mean -> 1.18x)
    cyc_clear_cc2_more = (1.0 + 0.30 * max(0.0, min(1.0, (3.5 - 2.0) / 2.5))) if cyc_has_cc2 else 1.0

    # Blade Conduit (Lv9 default: 48 Mana/Life, 6.00s CD, 65% base AS, 3m unconditional Shocked Ground lasting 4.0s)
    has_wake_of_destruction = gg.get("drop_shocked_ground_moving", 0.0) > 0.0
    taming_ground_p = float(gg.get("wind_taming_ground_chance_pct", 0.0)) / 100.0
    has_the_taming = taming_ground_p > 0.0
    has_bereks_grip = (gg.get("wind_shocked_ground", 0.0) > 0.0) or has_wake_of_destruction
    bc_lv = max(9, min(20, int(bp.bc_level)))
    bc_q = max(0, min(20, int(bp.bc_quality)))
    if bp.bc_supports is not None:
        _assert_support_categories_legal("Blade Conduit", bp.bc_supports)
        bc_s = set(bp.bc_supports)
    else:
        bc_s = (
            {"Cooldown Recovery II", "Rapid Attacks II", "Prolonged Duration II"}
            if has_blood_magic
            else {"Cooldown Recovery II", "Rapid Attacks II", "Efficiency II"}
        )
    bc_has_cdr2 = "Cooldown Recovery II" in bc_s
    bc_has_cdr1 = ("Cooldown Recovery I" in bc_s) and not bc_has_cdr2
    bc_has_rapid = "Rapid Attacks II" in bc_s
    bc_has_pd2 = "Prolonged Duration II" in bc_s
    bc_has_pd1 = "Prolonged Duration I" in bc_s
    bc_has_mob = "Mobility" in bc_s
    bc_has_mag2 = "Magnified Area II" in bc_s
    bc_eff2_more = 0.60 if "Efficiency II" in bc_s else 1.0
    bc_cost_m = (
        (1.30 if (bc_has_cdr2 or bc_has_cdr1) else 1.0)
        * (1.20 if (bc_has_pd2 or bc_has_pd1) else 1.0)
        * (1.30 if bc_has_mag2 else 1.0)
    )
    bc_as_add = 20.0 if bc_has_rapid else 0.0
    bc_dur_more = 1.35 if bc_has_pd2 else (1.25 if bc_has_pd1 else 1.0)
    bc_cdr_inc = (40.0 if bc_has_cdr2 else (30.0 if bc_has_cdr1 else 0.0)) + float(bc_q)
    bc_cd_s = 6.0 / max(0.5, 1.0 + (bc_cdr_inc + tst["inc_cdr"] + asc_small["inc_cdr"]) / 100.0)
    bc_ground_dur_s = 4.0 * (1.0 + tst.get("inc_skill_dur", 0.0) / 100.0) * bc_dur_more

    if bp.icry_supports is not None:
        icry_s = set(bp.icry_supports)
        icry_has_cdr2 = "Cooldown Recovery II" in icry_s
        icry_has_cdr1 = ("Cooldown Recovery I" in icry_s) and not icry_has_cdr2
        icry_has_tireless = bp.use_icry and ("Tireless" in icry_s)
        icry_has_raging_cry = bp.use_icry and ("Raging Cry" in icry_s)
        icry_has_zerphi = bp.use_icry and ("Zerphi's Infamy" in icry_s)
        icry_has_echoing_cry = bp.use_icry and ("Echoing Cry" in icry_s)
        icry_eff_m_cfg = 0.60 if "Efficiency II" in icry_s else 1.00
        icry_cm_cfg = (
            (1.30 if (icry_has_cdr2 or icry_has_cdr1) else 1.0)
            * (1.20 if icry_has_tireless else 1.0)
            * (1.50 if icry_has_echoing_cry else 1.0)
        )
    else:
        icry_has_cdr2 = True
        icry_has_cdr1 = False
        icry_has_tireless = bp.use_icry and has_blood_magic
        icry_has_raging_cry = False
        icry_has_zerphi = False
        icry_has_echoing_cry = False
        icry_eff_m_cfg = 0.60 if (not has_blood_magic) else 1.00
        icry_cm_cfg = 1.30 * (1.20 if has_blood_magic else 1.00)
    # Impale active if either Weapon Mastery: Malice (Empowered Impale) OR Impale support on WC/SB!
    any_impale_active = eff_malice_impale or wc_has_impale or sb_has_impale

    ow_bleed_kinds: set[str] = set()
    if bb_has_ow:
        ow_bleed_kinds.update(("bb_hit", "bb_expl"))
    if ss_has_ow:
        ow_bleed_kinds.update(("ss_hit", "ss_disk"))
    if bp.sb_supports is not None and "Open Wound" in bp.sb_supports:
        ow_bleed_kinds.add("sb_hit")
    if bp.wc_supports is not None and "Open Wound" in bp.wc_supports:
        ow_bleed_kinds.update(("wc_strike", "wc_sand_emp", "wc_sand_un"))
    has_open_wound = bool(ow_bleed_kinds)
    if wc_has_execute or sb_has_execute:
        has_low_life_mods = True

    # Walk / Cyclone MS (PoE2 1.0 base walk speed = 3.7 m/s; body armour MS penalty is BASE per Item.lua:2784 &
    # CalcDefence.lua:1893: `MovementSpeedMod = (1 + BASE) * (1 + INC) * MORE`; Cyclone 20Q = -20% MS penalty -> 32%;
    # Weapon Mastery: Pinpoint (49122) on Set I = 20% less MS penalty while moving -> 25.6%!)
    body_pen = agg["gear_ms_pen"]
    body_ms_base = 1.0 + body_pen / 100.0
    walk_ms_inc = tst["inc_ms"] + gg.get("inc_ms", 0.0)
    walk_ms = (body_ms_base * (1.0 + walk_ms_inc / 100.0) * fc_ms_m - 1.0) * 100.0
    cyc_ms_q_red = abs(float(cyc_q.get("movement_speed_penalty_+%_while_performing_action", -20))) / 100.0
    # Mobility Support (`Mobility.txt`: 25% less Movement Speed penalty while using Supported Skills)
    cyc_pen = 40.0 * (1.0 - cyc_ms_q_red) * (0.75 if cyc_has_mob else 1.0)
    cyc_ms = ((1.0 + walk_ms / 100.0) * (1.0 - cyc_pen / 100.0) - 1.0) * 100.0
    cyc_spin_mps = max(0.5, M.BASE_WALK_SPEED_MPS * (1.0 + cyc_ms / 100.0))

    # P1-2: Split Mana & Life Cost per PoB2 `CalcOffence.lua:2396-2505`:
    # Convert base cost BEFORE applying resource-specific increases (`mana_cost_inc` vs `life_cost_inc`),
    # multipliers (Eldritch Battery applies ONLY to Mana; Efficiency II applies to both), efficiency, and rounding!
    eb_cost_m = 2.0 if ("Eldritch Battery" in active_keystones and not has_blood_magic) else 1.0
    mana_to_life_split_frac = (
        0.0
        if has_blood_magic
        else min(
            1.0,
            max(
                0.0,
                (tst.get("mana_cost_converted_to_life", 0.0) + jwl_extra.get("mana_cost_converted_to_life", 0.0))
                / 100.0,
            ),
        )
    )

    def _pob_round_mult(val: float, mult: float) -> float:
        if mult < 1.0:
            return float(math.ceil(val * mult))
        return float(math.floor(val * mult))

    def _calc_split_skill_cost(
        base_mana: float,
        support_cost_mult: float,
        *,
        is_attack: bool,
        use_ws1_cost: bool = False,
        eff2_more: float = 1.0,
        upfront: bool = True,
        atalui_to_life: bool = False,
    ) -> tuple[float, float]:
        """Return `(mana_cost, life_cost)` matching PoB2 `CalcOffence.lua:2396-2505` (incl. Atalui's Bloodletting!)."""
        if base_mana <= 0.0:
            return 0.0, 0.0
        st_c = tst_ws1 if (use_ws1_cost and use_ws1_ruin) else tst
        final_base = float(math.floor(base_mana * support_cost_mult)) if upfront else (base_mana * support_cost_mult)
        if has_blood_magic or atalui_to_life:
            mana_base = 0.0
            life_base = final_base
            hybrid_f = 0.0
        elif mana_to_life_split_frac > 1e-9:
            hybrid_f = mana_to_life_split_frac
            life_base = float(round(final_base * hybrid_f)) if upfront else (final_base * hybrid_f)
            mana_base = final_base
        else:
            hybrid_f = 0.0
            life_base = 0.0
            mana_base = final_base

        atk_eff_add = st_c.get("attack_cost_efficiency", 0.0) if is_attack else 0.0
        # Distilled Power (4544): +25% Mana Cost Efficiency of Attacks if Mana Flask used in past 8s (Mana ONLY, not Life)
        mflask_atk_eff = st_c.get("attack_cost_eff_used_mflask_8s", 0.0) if (is_attack and recent_mana_flask) else 0.0
        base_eff_pct = st_c["cost_efficiency"] + atk_eff_add + st_c["mana_cost_red"]

        mana_out = 0.0
        if mana_base > 0.0:
            m_inc = st_c["mana_cost_inc"]
            m_eff = max(0.2, 1.0 + (base_eff_pct + st_c.get("mana_cost_eff", 0.0) + mflask_atk_eff) / 100.0)
            if upfront:
                c_m = max(0.0, _pob_round_mult(mana_base, 1.0 + m_inc / 100.0))
                c_m = max(0.0, _pob_round_mult(c_m, eb_cost_m))
                c_m = max(0.0, _pob_round_mult(c_m, eff2_more))
                c_m = max(0.0, float(round(c_m / m_eff)))
                if hybrid_f > 1e-9:
                    c_m = max(0.0, float(math.floor((1.0 - hybrid_f) * c_m)))
                mana_out = c_m
            else:
                c_m = max(0.0, mana_base * (1.0 + m_inc / 100.0) * eb_cost_m * eff2_more / m_eff)
                if hybrid_f > 1e-9:
                    c_m = max(0.0, (1.0 - hybrid_f) * c_m)
                mana_out = c_m

        life_out = 0.0
        if life_base > 0.0:
            l_inc = st_c["life_cost_inc"]
            l_eff = max(0.2, 1.0 + base_eff_pct / 100.0)
            if upfront:
                c_l = max(0.0, _pob_round_mult(life_base, 1.0 + l_inc / 100.0))
                c_l = max(0.0, _pob_round_mult(c_l, eff2_more))
                c_l = max(0.0, float(round(c_l / l_eff)))
                life_out = c_l
            else:
                life_out = max(0.0, life_base * (1.0 + l_inc / 100.0) * eff2_more / l_eff)

        return mana_out, life_out

    # Character/gear base AoE (strictly isolated from Cyclone-only support gems like Magnified Area II!)
    base_char_inc_aoe = (tst_ws1["inc_aoe"] if use_ws1_clear else tst["inc_aoe"]) + gg.get("inc_aoe", 0.0)
    # Cyclone AoE (ordinary 20Q Cyclone has NO alt-quality +20% more AoE!; Magnified Area II adds +40% only to Cyclone)
    cyc_inc_aoe = base_char_inc_aoe + cyc_aoe_sup_add
    cyc_radius_m = round(2.2 * math.sqrt(max(0.2, 1.0 + cyc_inc_aoe / 100.0)), 2)

    # Exact PoE2 1.0 Skill Cast/Attack Times & Quality Durations
    SMARK_CAST_T = float(M.SKILL_QUALITY_SPECS["Sniper's Mark"].cast_time_s)  # 0.50s
    SMARK_CD_BASE = float(M.SKILL_QUALITY_SPECS["Sniper's Mark"].cooldown_s or 6.0)  # 6.0s
    SB_CAST_T = float(M.SKILL_QUALITY_SPECS["Sandblast"].cast_time_s)  # 0.75s
    sb_dur_20q = 10.0 + float(sb_q.get("base_skill_effect_duration", 3000)) / 1000.0  # 13.0s
    smark_q_cdb = float(smark_q.get("enemy_additional_critical_strike_multiplier_against_self", 15)) / 100.0
    smark_cdb_raw = 0.53 + smark_q_cdb  # Lv12 Sniper's Mark: 53% base + 15% 20Q = 0.68

    # Single-source-of-truth WS3 Dual `Greentusk` (`Sanctuary Sword`) + `Engage` parameters
    # (`Bases/sword.lua:39-47`, `ModRunes.lua:9320-9326`, `poe2db.tw/us/Greentusk`,
    # `act_str.lua:24277-24460:EngagePlayer`, `Keywords.txt:4144-4152`):
    # - Sanctuary Sword base: 10-17 Phys, 1.45 APS, `+1.0s` Parried duration (`parry_duration_ms_+`, global
    #   `localMod = false` per `ModRunes.lua:9323`, summing across both dual-wielded Greentusks -> 2.0 + 2*1.0 = 4.0s!)
    # - Greentusk explicit midpoint rolls: Adds 10-17 Phys (total 20-34, avg 27.0), 12% local AS (1.45 * 1.12 = 1.624 APS)
    # - Dual-wielding Greentusk on Set III does NOT inherit main 2H weapon +melee levels or +max_rage!
    _ws3_greentusk_active = bool(
        bp.use_ws3_greentusk
        and is_maa
        and ("50042" in asc_set_init)
        and (bp.warband_choice or "none").strip().lower() in ("", "none")
    )
    _GREENTUSK_LOCAL_PHYS_AVG = 27.0  # Base Sanctuary Sword (10-17) + explicit Greentusk (10-17) = 20-34 (avg 27.0)
    _GREENTUSK_LOCAL_APS = 1.45 * 1.12  # Base 1.45 APS * (1 + 12% local AS) = 1.624 APS
    _GREENTUSK_PARRIED_DUR_S = 4.0  # 2.0s base (`Keywords.txt:4144-4152`) + 2x 1.0s global `parry_duration_ms_+`
    _eng_base_gem_lv = min(20, int(other_base_lv))
    _eng_lv = _eng_base_gem_lv
    _eng_frenzy_gain = 3 if _eng_lv >= 16 else (2 if _eng_lv >= 8 else 1)
    _eng_sups_tup: tuple[str, ...] = (
        tuple(bp.engage_supports) if bp.engage_supports is not None else ("Rapid Attacks II",)
    )
    _eng_sups_set = set(_eng_sups_tup)
    _eng_has_ancestral_adv = False
    _eng_base_mana = float(ENGAGE_MANA_BY_LV[_eng_lv])
    _eng_cost_mult = 1.0
    _eng_mana_cost = 0.0
    _eng_life_cost = 0.0
    _eng_cost = 0.0
    _eng_sup_inc_as = 0.0
    _eng_sup_as_more = 1.0
    _ws3_swap_s = max(0.0, float(bp.ws3_swap_overhead_s))
    _ws3_inc_as_boss = tot_inc_as
    _ws3_inc_as_clear = tot_inc_as_clear
    _eng_boss_aps = _GREENTUSK_LOCAL_APS
    _eng_clear_aps = _GREENTUSK_LOCAL_APS
    ws3_max_rage = float(max_rage)
    ws3_max_rage_clear = float(max_rage_clear)
    if _ws3_greentusk_active:
        _wep_slots_excl = {"Weapon1", "Weapon2", "Offhand1", "Offhand2", "Weapon3", "Offhand3"}
        _ws3_melee_plus = int(
            sum(it.computed_global.get("melee_gem_lv", 0.0) for it in items if it.slot not in _wep_slots_excl)
        )
        _ws3_sword_plus = int(
            sum(it.computed_global.get("sword_gem_lv", 0.0) for it in items if it.slot not in _wep_slots_excl)
        )
        _ws3_all_plus = int(
            sum(
                it.computed_global.get("all_gem_lv", 0.0) or it.computed_global.get("all_skill_lv", 0.0)
                for it in items
                if it.slot not in _wep_slots_excl
            )
        )
        _eng_lv = max(1, min(40, int(_eng_base_gem_lv + _ws3_melee_plus + _ws3_sword_plus + _ws3_all_plus)))
        _eng_frenzy_gain = 3 if _eng_lv >= 16 else (2 if _eng_lv >= 8 else 1)
        _gm_eng_all = GM.load_all_gem_meta()
        _eng_base_mana = float(ENGAGE_MANA_BY_LV[_eng_lv])
        _eng_cost_mult = 1.0
        for _esn in _eng_sups_tup:
            _em = _gm_eng_all.get(_esn)
            if _em is not None and _em.cost_multiplier_pct:
                _eng_cost_mult *= float(_em.cost_multiplier_pct) / 100.0
        _eng_eff2_more = 0.60 if "Efficiency II" in _eng_sups_set else 1.0
        _eng_has_ancestral_adv = "Ancestral Advantage" in _eng_sups_set
        _eng_sup_inc_as = (
            20.0 if "Rapid Attacks II" in _eng_sups_set else (15.0 if "Rapid Attacks I" in _eng_sups_set else 0.0)
        )
        _eng_sup_as_more = 0.90 if "Heavy Swing" in _eng_sups_set else 1.0
        _eng_mana_cost, _eng_life_cost = _calc_split_skill_cost(
            _eng_base_mana,
            _eng_cost_mult,
            is_attack=True,
            use_ws1_cost=False,
            eff2_more=_eng_eff2_more,
            upfront=True,
        )
        _eng_cost = _eng_life_cost if has_blood_magic else _eng_mana_cost
        _ws2_only_st_gt, _ = parse_v3_passive_stats(ws2_nodes, RAW_NODES) if ws2_nodes else ({}, [])
        _ws1_only_st_gt, _ = parse_v3_passive_stats(ws1_nodes, RAW_NODES) if ws1_nodes else ({}, [])
        _ws3_inc_as_boss = max(
            0.0,
            tot_inc_as - float(_ws2_only_st_gt.get("inc_as", 0.0)) - float(_ws2_only_st_gt.get("inc_skill_speed", 0.0)),
        )
        _ws3_inc_as_clear = max(
            0.0,
            tot_inc_as_clear
            - float(_ws2_only_st_gt.get("inc_as", 0.0))
            - float(_ws2_only_st_gt.get("inc_skill_speed", 0.0)),
        )
        _eng_boss_aps = max(
            1.0, _GREENTUSK_LOCAL_APS * (1.0 + (_ws3_inc_as_boss + _eng_sup_inc_as) / 100.0) * _eng_sup_as_more
        )
        _eng_clear_aps = max(
            1.0, _GREENTUSK_LOCAL_APS * (1.0 + (_ws3_inc_as_clear + _eng_sup_inc_as) / 100.0) * _eng_sup_as_more
        )
        _ws2_wep_max_rage = sum(
            float(it.computed_global.get("max_rage", 0.0)) for it in items if it.slot in ("Weapon2", "Offhand2")
        )
        _ws2_only_max_rage = float(_ws2_only_st_gt.get("max_rage", 0.0))
        _has_w1_distinct_gt = any(it.slot == "Weapon1" for it in items)
        _ws1_wep_max_rage = sum(
            float(it.computed_global.get("max_rage", 0.0))
            for it in items
            if it.slot in (("Weapon1",) if _has_w1_distinct_gt else ("Weapon2", "Offhand2"))
        )
        _ws1_only_max_rage = float(_ws1_only_st_gt.get("max_rage", 0.0))
        _ph_mult_gt = 2.0 if "Primal Hunger" in active_keystones else 1.0
        ws3_max_rage = (
            0.0
            if knight_has_honourbound
            else max(0.0, float(max_rage) - _ph_mult_gt * (_ws2_wep_max_rage + _ws2_only_max_rage))
        )
        ws3_max_rage_clear = (
            0.0
            if knight_has_honourbound
            else max(0.0, float(max_rage_clear) - _ph_mult_gt * (_ws1_wep_max_rage + _ws1_only_max_rage))
        )

    _wc_stream_cache: dict[str, object] = {}

    def eval_profile(boss_armour: float, boss_ele: float, boss_chaos: float = 0.0) -> dict[str, float]:
        sm_base_mana = 49.0  # Lv12 Sniper's Mark
        bp_karui_pct = (gg.get("blood_price_pct", 0.0) + eff_karui_phys_pct) / 100.0

        wc_mana_cost, wc_life_cost = _calc_split_skill_cost(
            WC_FULL[wc_lv]["mana"],
            wc_cost_m,
            is_attack=True,
            eff2_more=wc_eff2_more,
            upfront=True,
            atalui_to_life=uses_atalui,
        )
        wc_cost = wc_life_cost if has_blood_magic else wc_mana_cost
        # P1-3: Karui Artefacts + Blood Price scale from actual Attack Life cost (incl. Early 18% Price of Freedom & Atalui!)
        added_bp = wc_life_cost * bp_karui_pct if wc_life_cost > 0.0 else 0.0
        atalui_ex_p = min(40.0, 2.0 * math.floor(wc_life_cost / 20.0)) if (uses_atalui and wc_life_cost > 0.0) else 0.0

        warcry_spd_base = (tst_ws1["warcry_speed"] if use_ws1_ruin else tst["warcry_speed"]) + asc_small["warcry_speed"]
        icry_skill_spd_base = skill_spd_ws1 if use_ws1_ruin else skill_spd_ws2
        icry_base_cast_t = float(M.SKILL_QUALITY_SPECS["Infernal Cry"].cast_time_s) if bp.use_icry else 0.0
        icry_cast_t_est = (
            icry_base_cast_t / max(0.5, 1.0 + (warcry_spd_base + icry_skill_spd_base) / 100.0) if bp.use_icry else 0.0
        )
        icry_cdr_src = tst_ws1["inc_cdr"] if use_ws1_ruin else tst["inc_cdr"]
        warcry_cdr_src = tst_ws1.get("warcry_cdr", 0.0) if use_ws1_ruin else tst.get("warcry_cdr", 0.0)
        icry_cdr_sup = 0.40 if icry_has_cdr2 else (0.30 if icry_has_cdr1 else 0.0)
        icry_cd = (
            0.0
            if not bp.use_icry
            else (8.0 / (1.0 + icry_cdr_sup + (icry_cdr_src + warcry_cdr_src + asc_small["inc_cdr"]) / 100.0))
        )
        smark_cd = SMARK_CD_BASE / (
            1.0
            + (0.40 if smark_has_cdr2 else (0.30 if smark_has_cdr1 else 0.0))
            + (tst["inc_cdr"] + asc_small["inc_cdr"]) / 100.0
        )
        smark_eff_m = smark_eff_m_cfg
        # Non-attack skills (Sniper's Mark & Infernal Cry): Price of Freedom +15% Attack efficiency EXCLUDED!
        smark_mana_cost, smark_life_cost = _calc_split_skill_cost(
            sm_base_mana, smark_cost_m, is_attack=False, eff2_more=smark_eff_m, upfront=True
        )
        smark_full_cost = smark_life_cost if has_blood_magic else smark_mana_cost
        # P2-11: Use Priority-1 parsed Infernal Cry Mana cost table for all levels (incl. >Lv20!)
        icry_base_mana = float(ICRY_TBL[icry_lv]["mana"]) if bp.use_icry else 0.0
        icry_cm = icry_cm_cfg
        icry_eff_m = icry_eff_m_cfg
        icry_mana_cost, icry_life_cost = (
            _calc_split_skill_cost(
                icry_base_mana, icry_cm, is_attack=False, use_ws1_cost=True, eff2_more=icry_eff_m, upfront=True
            )
            if bp.use_icry
            else (0.0, 0.0)
        )
        icry_full_cost = icry_life_cost if has_blood_magic else icry_mana_cost

        # Attack skills: Price of Freedom +15% Attack cost efficiency INCLUDED!
        ss_mana_cost, ss_life_cost = _calc_split_skill_cost(
            SAND_SCOUR_MANA[ss_eff_lv], ss_cost_m, is_attack=True, eff2_more=ss_eff2_more, upfront=True
        )
        sand_scour_cost = ss_life_cost if has_blood_magic else ss_mana_cost
        bb_mana_cost, bb_life_cost = (
            _calc_split_skill_cost(
                BLOODIED_BLADE_MANA[bb_eff_lv], bb_cost_m, is_attack=True, eff2_more=bb_eff2_more, upfront=True
            )
            if bp.stance_mode == "sand_wc_blood_cyc"
            else (0.0, 0.0)
        )
        blood_blade_cost = bb_life_cost if has_blood_magic else bb_mana_cost
        sb_mana_cost, sb_life_cost = (
            _calc_split_skill_cost(
                SANDBLAST_TBL[sb_lv]["mana"],
                sb_cost_m,
                is_attack=True,
                eff2_more=sb_eff2_more,
                upfront=True,
                atalui_to_life=sb_uses_atalui,
            )
            if bp.use_sandblast
            else (0.0, 0.0)
        )
        sb_act_cost = sb_life_cost if has_blood_magic else sb_mana_cost
        sb_added_bp = sb_life_cost * bp_karui_pct if sb_life_cost > 0.0 else 0.0
        sb_atalui_ex_p = (
            min(40.0, 2.0 * math.floor(sb_life_cost / 20.0)) if (sb_uses_atalui and sb_life_cost > 0.0) else 0.0
        )
        bb_added_bp = bb_life_cost * bp_karui_pct if bb_life_cost > 0.0 else 0.0
        ss_added_bp = ss_life_cost * bp_karui_pct if ss_life_cost > 0.0 else 0.0

        cyc_mana_s, cyc_life_s = _calc_split_skill_cost(
            CYC_FULL[cyc_lv]["mana"],
            cyc_sup_cost_m,
            is_attack=True,
            use_ws1_cost=True,
            eff2_more=cyc_eff2_more,
            upfront=False,
        )
        # Priority-1 `act_str.lua:23708-23727` (`ManaPerMinute`), `Cyclone.txt:31-36`: Cyclone has a per-second
        # channeling cost (`cyc_cost_s`), NOT a per-hit cost; sustain and Glory both integrate `dt_chan * cyc_cost_s`.
        cyc_cost_s = cyc_life_s if has_blood_magic else cyc_mana_s
        cyc_per_hit_life = cyc_life_s / 3.30
        cyc_added_bp = cyc_per_hit_life * bp_karui_pct if cyc_per_hit_life > 0.0 else 0.0

        bc_mana_cost, bc_life_cost = (
            _calc_split_skill_cost(
                BLADE_CONDUIT_FULL[bc_lv]["mana"],
                bc_cost_m,
                is_attack=True,
                eff2_more=bc_eff2_more,
                upfront=True,
            )
            if bp.use_blade_conduit
            else (0.0, 0.0)
        )
        bc_act_cost = bc_life_cost if has_blood_magic else bc_mana_cost
        bc_added_bp = bc_life_cost * bp_karui_pct if bc_life_cost > 0.0 else 0.0

        # Boss Rending Dash (woven only when `Meginord's Pride` is socketed to inflict `Sundered Armour` on FBA!)
        _boss_rd_base_lv = {"early": 17, "mid": 19, "late": 19, "chase": 20}[tier_norm]
        boss_rd_lv = max(1, min(35, int(_boss_rd_base_lv + melee_plus + sword_plus + all_plus)))
        boss_rd_tbl = RENDING_DASH_FULL[boss_rd_lv]
        boss_rd_mana_cost, boss_rd_life_cost = _calc_split_skill_cost(
            float(boss_rd_tbl["mana"]),
            rd_cost_m,
            is_attack=True,
            eff2_more=rd_eff2_more,
            upfront=True,
        )
        boss_rd_cost = boss_rd_life_cost if has_blood_magic else boss_rd_mana_cost
        boss_rd_added_bp = boss_rd_life_cost * bp_karui_pct if boss_rd_life_cost > 0.0 else 0.0
        boss_rd_cd = float(boss_rd_tbl["cd_s"]) / max(
            0.5,
            1.0
            + ((40.0 if rd_has_cdr2 else (30.0 if rd_has_cdr1 else 0.0)) + tst["inc_cdr"] + asc_small["inc_cdr"])
            / 100.0,
        )
        _base_ab_phys_pct_pre = (
            float(bp.armour_break_phys_pct)
            + float(gg.get("armour_break_phys_pct", 0.0))
            + float(tst.get("armour_break_phys_pct", 0.0))
        )
        _boss_rd_sunder_enabled = bool(
            rd_has_meginord
            and getattr(bp, "use_rending_dash", True)
            and (_base_ab_phys_pct_pre > 1e-9 or bp.enemy_fully_broken_armour)
        )
        # Pinnacle Boss Power = 20 (40 with Redblade Banner) -> Meginord's Pride generates 50% MP = 10 (or 20) Glory / 0.5s ICD
        _meginord_boss_glory_per_hit = 10.0 * (2.0 if gg.get("double_enemy_power", 0.0) > 0.0 else 1.0)
        any_meginord_boss = bool(
            wc_has_meginord or bb_has_meginord or ss_has_meginord or cyc_has_meginord or _boss_rd_sunder_enabled
        )

        N_DISC_CYCLES = 48
        WC_SAND_TICKS = 8
        SS_DISK_TICKS = 9
        SB_TICK_DT = 0.15
        t_2m = 2.0 / cyc_spin_mps

        # Target-side Sniper's Mark conditional crit-multiplier delta via `core.mechanics.effective_crit_expectation`
        # (P1-6: includes second accuracy check on crits, added AFTER Inevitable Crit degradation!)
        mark_cond_inc_frac = (
            _crit_exp(p_crit, hit_chance, cdb_base, smark_cdb_raw).damage_multiplier / max(1.0, crit_mult) - 1.0
        )
        mark_cond_inc_frac_ll = (
            _crit_exp(p_crit, hit_chance, cdb_low_life, smark_cdb_raw).damage_multiplier / max(1.0, crit_mult_low_life)
            - 1.0
        )
        if use_ws1_ruin:
            mark_cond_inc_frac_ws1 = (
                _crit_exp(p_crit_ws1, hit_chance_ws1, cdb_base_ws1, smark_cdb_raw).damage_multiplier
                / max(1.0, crit_mult_ws1)
                - 1.0
            )
            mark_cond_inc_frac_ws1_ll = (
                _crit_exp(p_crit_ws1, hit_chance_ws1, cdb_low_life_ws1, smark_cdb_raw).damage_multiplier
                / max(1.0, crit_mult_low_life_ws1)
                - 1.0
            )
        else:
            mark_cond_inc_frac_ws1 = mark_cond_inc_frac
            mark_cond_inc_frac_ws1_ll = mark_cond_inc_frac_ll

        def _build_and_trace_stream(
            p_blood_in: list[float],
            p_sand_in: list[float],
            init_frenzy: list[float],
            *,
            check_fp: bool = False,
        ):
            t_cur_s = 0.0
            next_icry_t = 0.0
            next_smark_t = 0.0
            ev_heap: list[tuple[float, int, int, str, float, bool, int]] = []
            ev_seq = 0
            # (ev_t, ev_k, ev_v, ev_ws1, ev_ci, wb_on_ev, rage_v_ev, fr_len, ic_len)
            processed_ev: list[tuple[float, str, float, bool, int, bool, float, int, int]] = []
            cyc_recs: list[dict] = []
            icry_c = 0
            smark_c = 0
            squire_icry_c = 0
            squire_smark_c = 0
            icry_times: list[float] = []
            frenzy_spend_events: list[tuple[float, float]] = []  # (t, prob_spent)

            glory_v = 0.0
            last_g_t = -999.0
            sb_active_start = -1.0
            sb_until_t = -1.0
            sb_ext_frac = 0.0
            sb_next_tick_t = -1.0
            sb_durs: list[float] = []
            sb_windows: list[tuple[float, float]] = []
            sb_cast_windows: list[tuple[float, float]] = []
            sb_c = 0
            first_sb = -1.0
            wb_glory_v = 0.0
            wb_last_g_t = -999.0
            wb_until_t = -1.0
            wb_last_ws = -1.0
            wb_last_we = -1.0
            wb_windows: list[tuple[float, float]] = []
            wb_cast_windows: list[tuple[float, float]] = []

            rage_v = 0.0
            rage_last_g_t = -1e9
            rage_t_cur = 0.0
            glory_t_cur = 0.0
            last_popped_t = -1e9
            max_r_f = float(max_rage)
            cyc_rage_gain = (5.0 if has_rage3 else 0.0) + rage_on_hit_ws1
            _eng_boss_shared_rage = (
                max(
                    0.0,
                    float(tst.get("rage_on_melee_hit", 0.0)) - float(_ws2_only_st_gt.get("rage_on_melee_hit", 0.0)),
                )
                + float(gg.get("rage_on_melee_hit", 0.0))
                if _ws3_greentusk_active
                else 0.0
            )
            eng_rage_gain = _eng_boss_shared_rage + (5.0 if ("Rage III" in _eng_sups_set) else 0.0)
            drain_trace: list[tuple[float, float]] = [(0.0, 0.0)]
            rage_area = 0.0

            # Exact discrete 10-or-0 Rageforged II spend (sup_str.lua:6225-6227: 10 Rage, 30% skip chance ->
            # stratified deterministic 10-cast pattern with opener spending 10; 0% skip when rageforged_no_skip=True)
            _rf2_skip_pattern = (False, False, True, False, False, False, True, False, False, True)
            wc_rf2_cast_idx = 0
            wc_rf2_activated = 0
            wc_rf2_failed_gate = 0
            wc_rf2_spent_casts = 0
            sb_rf2_cast_idx = 0
            sb_rf2_activated = 0
            sb_rf2_failed_gate = 0
            sb_rf2_spent_casts = 0
            sb_rf2_active_cur = False
            cyc_rf2_cast_idx = 0
            cyc_rf2_activated = 0
            cyc_rf2_failed_gate = 0
            cyc_rf2_spent_casts = 0
            next_cyc_ac_t = 0.0
            cyc_ac_boosted_weaves = 0

            # Exact Hourglass 10.0s Cooldown (sup_int.lua:5618) scaled by global CDR
            hg_cd_s = 10.0 / max(0.5, 1.0 + (tst["inc_cdr"] + asc_small["inc_cdr"]) / 100.0)
            wc_next_hg_cd_t = -1e9
            sb_next_hg_cd_t = -1e9
            wc_hg_blocked_cycles = 0
            sb_hg_blocked_checks = 0

            # Priority-1 Zerphi's Infamy (`sup_str.lua:8916-8959`, live `poe2db.tw/us/Zerphis_Infamy`):
            # - Requires 50 Glory to use (`1,000` Life spent on OTHER skills at 5% of Life spent -> Glory).
            # - NEVER counts the supported skill's own Life cost; NEVER counts Mana cost; NEVER counts Berserk drain.
            # - Starts at 0 Glory on cold opener; stacks +50 Glory req onto Sandblast's 100 -> 150 Glory.
            sb_glory_req = 150.0 if sb_has_zerphi else 100.0
            any_zerphi_boss = bool(
                wc_has_zerphi or sb_has_zerphi or cyc_has_zerphi or icry_has_zerphi or bb_has_zerphi or ss_has_zerphi
            )
            wc_zerphi_glory_v = 0.0
            wc_zerphi_last_g_t = -999.0
            wc_channeling_now = False
            wc_active_until_t = -1.0
            wc_linger_lockout_s = 0.0
            wc_zerphi_blocked_cycles = 0
            wc_zerphi_extra_waits: list[float] = []
            wc_zerphi_other_life_cur = 0.0
            wc_zerphi_other_life_per_cyc: list[float] = []
            wc_zerphi_lockout_blocked_life = 0.0
            cyc_channeling_now = False
            cyc_chan_credited_t = 0.0
            cyc_zerphi_chan_s_tot = 0.0
            cyc_zerphi_life_tot = 0.0
            cyc_zerphi_glory_v = 0.0
            cyc_zerphi_blocked_cycles = 0
            icry_zerphi_glory_v = 0.0
            icry_zerphi_blocked_cycles = 0
            bb_zerphi_glory_v = 0.0
            ss_zerphi_glory_v = 0.0

            # Priority-1 Meginord's Pride (`sup_str.lua:SupportMeginordsPridePlayer`, `Keywords.txt:4442-4446`):
            # 30 Glory req, builds 50% MP (10 Glory on Pinnacle Boss) per attack hit (0.5s ICD per monster),
            # strict no-Glory-while-active lockout (`Keywords.txt:4444`), cold opener at 0 Glory!
            wc_meg_glory_v = 0.0
            wc_meg_last_g_t = -999.0
            wc_meg_active_until_t = -1.0
            wc_meg_blocked_cycles = 0
            wc_meg_lockout_blocked_hits = 0
            bb_meg_glory_v = 0.0
            bb_meg_last_g_t = -999.0
            bb_meg_active_until_t = -1.0
            bb_meg_blocked_cycles = 0
            ss_meg_glory_v = 0.0
            ss_meg_last_g_t = -999.0
            ss_meg_active_until_t = -1.0
            cyc_meg_glory_v = 0.0
            cyc_meg_last_g_t = -999.0
            cyc_meg_blocked_cycles = 0
            rd_meg_glory_v = 0.0
            rd_meg_last_g_t = -999.0
            rd_meg_active_until_t = -1.0
            rd_meg_casts = 0
            rd_meg_blocked_checks = 0
            next_rd_boss_t = 0.0

            # Priority-1 Vampirism (`sup_dex.lua:SupportVampirismPlayer`, `Keywords.txt:7172-7188`):
            # Chronological 6.0s cooldown Vampiric Boost (+30% more Phys & 30% Phys Life Leech on boosted Strikes!)
            wc_next_vamp_t = 0.0
            wc_vamp_boosted_casts = 0
            wc_vamp_total_casts = 0

            # Priority-1 Echoing Cry (`sup_str.lua:SupportEchoingCryPlayer`):
            # Requires 10.0m movement before use (`skill_unusable_until_moved_X_distance = 100`); echoes 2x at 1.3s!
            icry_dist_moved_m = 0.0
            icry_echo_blocked_cycles = 0
            icry_echo_total_echoes = 0

            # Real Combo Finisher II 8-stack counter (6.0s expiry, reset on weapon swap!)
            combo_stacks = 0
            combo_expiry_t = -1.0
            combo_active_ws = 2  # WS1=1, WS2=2, WS3=3
            combo_ready_cycles = 0
            combo_stacks_at_wc: list[int] = []

            # Chronological WS3 Dual Greentusk + Engage state (swaps, Rage clamp, Parried expiry, Ancestral Advantage)
            eng_c = 0
            ws3_swaps = 0
            ws3_rage_clamped = 0
            ws3_swap_times: list[float] = []
            eng_hit_times: list[float] = []
            on_ws3_now = False

            rage_decay_delay = M.RAGE_DECAY_DELAY_S
            rage_decay_per_s = M.RAGE_DECAY_PER_S
            rage_icd_m = M.RAGE_GAIN_ICD_S - 1e-9
            heappush = heapq.heappush
            heappop = heapq.heappop
            proc_append = processed_ev.append
            use_sb_bp = bp.use_sandblast
            fr_spd_ws2_base = tst["frenzy_speed_8s"]
            fr_spd_ws1_base = tst_ws1["frenzy_speed_8s"] if use_ws1_ruin else fr_spd_ws2_base
            has_fr_spd = (fr_spd_ws2_base != 0.0) or (fr_spd_ws1_base != 0.0)
            has_glory_passive = glory_passive_s > 0.0

            def _record_drain(t_q: float) -> None:
                if not use_berserk:
                    return
                not_losing = (t_q - rage_last_g_t) <= rage_decay_delay + 1e-9 and rage_v > 0.0
                dr_now = (max_life * 0.001 * rage_v) if not_losing else 0.0
                if abs(dr_now - drain_trace[-1][1]) > 1e-6:
                    drain_trace.append((t_q, dr_now))

            def _adv_rage_to(t_to: float) -> None:
                nonlocal rage_v, rage_t_cur, rage_area, wb_glory_v, glory_v, glory_t_cur
                nonlocal \
                    wc_zerphi_glory_v, \
                    cyc_zerphi_glory_v, \
                    icry_zerphi_glory_v, \
                    bb_zerphi_glory_v, \
                    ss_zerphi_glory_v
                nonlocal wc_meg_glory_v, bb_meg_glory_v, ss_meg_glory_v, cyc_meg_glory_v, rd_meg_glory_v
                if glory_passive_s > 0.0 and t_to > glory_t_cur + 1e-12:
                    t_g0 = glory_t_cur
                    dt_g = t_to - t_g0
                    if use_war_banner:
                        wg = wb_glory_v + glory_passive_s * dt_g
                        wb_glory_v = min(wg, wb_glory_req)
                    if use_sb_bp and sb_active_start < 0.0:
                        t_sb_g0 = max(t_g0, sb_until_t)
                        if t_to > t_sb_g0 + 1e-12:
                            gv = glory_v + glory_passive_s * (t_to - t_sb_g0)
                            glory_v = min(gv, sb_glory_req)
                    if wc_has_zerphi and not wc_channeling_now:
                        t_wc_g0 = max(t_g0, wc_active_until_t)
                        if t_to > t_wc_g0 + 1e-12:
                            wc_zerphi_glory_v = min(50.0, wc_zerphi_glory_v + glory_passive_s * (t_to - t_wc_g0))
                    if wc_has_meginord and not wc_channeling_now:
                        t_wm_g0 = max(t_g0, wc_meg_active_until_t)
                        if t_to > t_wm_g0 + 1e-12:
                            wc_meg_glory_v = min(30.0, wc_meg_glory_v + glory_passive_s * (t_to - t_wm_g0))
                    if bb_has_meginord:
                        t_bm_g0 = max(t_g0, bb_meg_active_until_t)
                        if t_to > t_bm_g0 + 1e-12:
                            bb_meg_glory_v = min(30.0, bb_meg_glory_v + glory_passive_s * (t_to - t_bm_g0))
                    if ss_has_meginord:
                        t_sm_g0 = max(t_g0, ss_meg_active_until_t)
                        if t_to > t_sm_g0 + 1e-12:
                            ss_meg_glory_v = min(30.0, ss_meg_glory_v + glory_passive_s * (t_to - t_sm_g0))
                    if cyc_has_meginord and not cyc_channeling_now:
                        cyc_meg_glory_v = min(30.0, cyc_meg_glory_v + glory_passive_s * dt_g)
                    if _boss_rd_sunder_enabled:
                        t_rm_g0 = max(t_g0, rd_meg_active_until_t)
                        if t_to > t_rm_g0 + 1e-12:
                            rd_meg_glory_v = min(30.0, rd_meg_glory_v + glory_passive_s * (t_to - t_rm_g0))
                    if cyc_has_zerphi and not cyc_channeling_now:
                        cyc_zerphi_glory_v = min(50.0, cyc_zerphi_glory_v + glory_passive_s * dt_g)
                    if icry_has_zerphi:
                        icry_zerphi_glory_v = min(50.0, icry_zerphi_glory_v + glory_passive_s * dt_g)
                    if bb_has_zerphi:
                        bb_zerphi_glory_v = min(50.0, bb_zerphi_glory_v + glory_passive_s * dt_g)
                    if ss_has_zerphi:
                        ss_zerphi_glory_v = min(50.0, ss_zerphi_glory_v + glory_passive_s * dt_g)
                    glory_t_cur = t_to
                if t_to <= rage_t_cur + 1e-12:
                    return
                t_dec_raw = rage_last_g_t + rage_decay_delay
                t_dec = max(t_dec_raw, rage_t_cur)
                t_dec = min(t_dec, t_to)
                if t_dec > rage_t_cur:
                    rage_area += rage_v * (t_dec - rage_t_cur)
                if t_to > t_dec:
                    if use_berserk:
                        _record_drain(t_dec)
                    if rage_v > 0.0:
                        t_zero = t_dec + rage_v / rage_decay_per_s
                        t_zero = min(t_zero, t_to)
                        dt_act = t_zero - t_dec
                        r_end = rage_v - rage_decay_per_s * dt_act
                        r_end = max(r_end, 0.0)
                        rage_area += 0.5 * (rage_v + r_end) * dt_act
                        rage_v = r_end
                    if use_berserk and drain_trace[-1][1] > 1e-6:
                        drain_trace.append((t_dec, 0.0))
                rage_t_cur = t_to

            def _wb_active_at(t_q: float) -> bool:
                if not use_war_banner or not wb_windows:
                    return False
                ws, we = wb_windows[-1]
                if ws <= t_q < we:
                    return True
                if t_q >= we:
                    return False
                for ws, we in wb_windows:
                    if ws <= t_q < we:
                        return True
                return False

            def _frenzy_8s_prob_at(t_q: float, limit: int = -1) -> float:
                # Probability at least one Frenzy charge was expended within (t_q - 8.0, t_q]
                n_f = len(frenzy_spend_events) if limit < 0 else limit
                if not n_f:
                    return 0.0
                p_none = 1.0
                t_lo = t_q - 8.0 - 1e-9
                t_hi = t_q + 1e-9
                for idx_f in range(n_f - 1, -1, -1):
                    tf, pf = frenzy_spend_events[idx_f]
                    if tf < t_lo:
                        break
                    if tf <= t_hi:
                        if pf >= 1.0:
                            return 1.0
                        p_none *= 1.0 - pf
                return 1.0 - p_none

            def _recent_warcry_count_at(t_q: float, limit: int = -1) -> int:
                n_i = len(icry_times) if limit < 0 else limit
                if not n_i:
                    return 0
                cnt = 0
                t_lo = t_q - 4.0 - 1e-9
                t_hi = t_q + 1e-9
                for idx_i in range(n_i - 1, -1, -1):
                    tc = icry_times[idx_i]
                    if tc < t_lo:
                        break
                    if tc <= t_hi:
                        cnt += 1
                return cnt

            def _eff_as_now(t_q: float) -> tuple[float, float, float, float, float, float]:
                if has_glory_passive or t_q > rage_t_cur + 1e-12:
                    _adv_rage_to(t_q)
                if not use_war_banner:
                    wb_as_n = 0.0
                elif wb_last_ws <= t_q < wb_last_we:
                    wb_as_n = 25.0
                elif t_q >= wb_last_we:
                    wb_as_n = 0.0
                else:
                    wb_as_n = 25.0 if _wb_active_at(t_q) else 0.0
                r3_as_n = 10.0 if (has_rage3 and rage_v < max_r_f - 1e-6) else 0.0
                if has_fr_spd:
                    fr_p = _frenzy_8s_prob_at(t_q)
                    fr_spd_ws2 = fr_spd_ws2_base * fr_p
                    fr_spd_ws1 = fr_spd_ws1_base * fr_p
                else:
                    fr_spd_ws2 = 0.0
                    fr_spd_ws1 = 0.0
                as_wc = (
                    1.0 + (tot_inc_as + wc_chan_spd + wb_as_n + fr_spd_ws2 + rigwald_wc_pen) * 0.01
                ) * heavy_swing_as_m
                as_wc = max(as_wc, 0.5)
                # Rapid_Attacks_II.txt:12–13,53–54 applies to the Combo builder too.
                as_cyc = 1.0 + (cyc_as_src + cyc_chan_spd + cyc_as_sup_add + wb_as_n + fr_spd_ws1 + r3_as_n) * 0.01
                as_cyc = max(as_cyc, 0.5)
                as_bb = max(0.5, 1.0 + (tot_inc_as + wb_as_n + fr_spd_ws2 + bb_as_add) * 0.01)
                as_ss = max(0.5, 1.0 + (tot_inc_as + wb_as_n + fr_spd_ws2 + ss_as_add) * 0.01)
                return as_wc, as_cyc, as_bb, as_ss, fr_spd_ws2, fr_spd_ws1

            def _push_ev(t_ev: float, k_ev: str, v_ev: float, ws1_ev: bool, ci_ev: int) -> None:
                nonlocal ev_seq
                ev_seq += 1
                prio = 0 if k_ev == "smark_apply" else 1
                heappush(ev_heap, (t_ev, prio, ev_seq, k_ev, v_ev, ws1_ev, ci_ev))

            def _close_sb(end_t: float) -> None:
                nonlocal sb_active_start
                if sb_active_start >= 0.0:
                    sb_durs.append(end_t - sb_active_start)
                    sb_windows.append((sb_active_start, end_t))
                    sb_active_start = -1.0

            def _combo_record_hit(t_ev: float, ws_id: int) -> None:
                nonlocal combo_stacks, combo_expiry_t, combo_active_ws
                if t_ev > combo_expiry_t + 1e-9 or ws_id != combo_active_ws:
                    combo_stacks = 0
                combo_active_ws = ws_id
                combo_stacks = combo_stacks + 1 if combo_stacks < 100 else 100
                combo_expiry_t = t_ev + 6.0

            def _combo_check_swap(t_ev: float, ws_id: int) -> None:
                nonlocal combo_stacks, combo_active_ws
                if t_ev > combo_expiry_t + 1e-9 or ws_id != combo_active_ws:
                    combo_stacks = 0
                    combo_active_ws = ws_id

            def _credit_cyc_chan_to(t_to: float) -> None:
                """Integrate Cyclone's per-second channeling Life cost (`act_str.lua:23708-23727` `ManaPerMinute`)
                strictly over elapsed channeling time `[cyc_chan_credited_t, t_to]`, honoring active-instance
                Glory lockouts (`Keywords.txt:4444`)."""
                nonlocal cyc_chan_credited_t, cyc_zerphi_chan_s_tot, cyc_zerphi_life_tot
                nonlocal wc_zerphi_glory_v, wc_zerphi_last_g_t, wc_zerphi_other_life_cur, wc_zerphi_lockout_blocked_life
                nonlocal glory_v, icry_zerphi_glory_v, bb_zerphi_glory_v, ss_zerphi_glory_v
                if not cyc_channeling_now or t_to <= cyc_chan_credited_t + 1e-12:
                    return
                t_a = cyc_chan_credited_t
                t_b = t_to
                dt_c = t_b - t_a
                cyc_chan_credited_t = t_b
                cyc_zerphi_chan_s_tot += dt_c
                if cyc_life_s <= 1e-12:
                    return
                life_c = dt_c * cyc_life_s
                cyc_zerphi_life_tot += life_c
                if not any_zerphi_boss:
                    return
                if wc_has_zerphi:
                    if wc_channeling_now:
                        wc_zerphi_lockout_blocked_life += life_c
                    else:
                        t_elig_a = max(t_a, wc_active_until_t)
                        dt_blk = max(0.0, min(t_b, wc_active_until_t) - t_a)
                        if dt_blk > 1e-12:
                            wc_zerphi_lockout_blocked_life += dt_blk * cyc_life_s
                        if t_b > t_elig_a + 1e-12:
                            life_wc = (t_b - t_elig_a) * cyc_life_s
                            if wc_zerphi_last_g_t > -100.0 and (t_elig_a - wc_zerphi_last_g_t) > 15.0:
                                wc_zerphi_glory_v = max(
                                    0.0, wc_zerphi_glory_v - 2.0 * ((t_elig_a - wc_zerphi_last_g_t) - 15.0)
                                )
                            wc_zerphi_glory_v = min(50.0, wc_zerphi_glory_v + 0.05 * life_wc)
                            wc_zerphi_last_g_t = t_b
                            wc_zerphi_other_life_cur += life_wc
                if sb_has_zerphi and use_sb_bp and sb_active_start < 0.0:
                    t_sb_a = max(t_a, sb_until_t)
                    if t_b > t_sb_a + 1e-12:
                        glory_v = min(sb_glory_req, glory_v + 0.05 * (t_b - t_sb_a) * cyc_life_s)
                if icry_has_zerphi:
                    icry_zerphi_glory_v = min(50.0, icry_zerphi_glory_v + 0.05 * life_c)
                if bb_has_zerphi:
                    bb_zerphi_glory_v = min(50.0, bb_zerphi_glory_v + 0.05 * life_c)
                if ss_has_zerphi:
                    ss_zerphi_glory_v = min(50.0, ss_zerphi_glory_v + 0.05 * life_c)

            def _advance_state_to(t_lim: float, ci_tag: int) -> None:
                nonlocal glory_v, last_g_t, sb_active_start, sb_until_t, sb_ext_frac, sb_next_tick_t, sb_next_hg_cd_t
                nonlocal wb_glory_v, wb_last_g_t, rage_v, rage_last_g_t, rage_t_cur, rage_area, last_popped_t
                nonlocal wc_zerphi_glory_v, wc_zerphi_last_g_t, wc_zerphi_other_life_cur, wc_zerphi_lockout_blocked_life
                nonlocal cyc_zerphi_glory_v, icry_zerphi_glory_v, bb_zerphi_glory_v, ss_zerphi_glory_v
                nonlocal wc_meg_glory_v, wc_meg_last_g_t, wc_meg_lockout_blocked_hits
                nonlocal bb_meg_glory_v, bb_meg_last_g_t, ss_meg_glory_v, ss_meg_last_g_t
                nonlocal cyc_meg_glory_v, cyc_meg_last_g_t, rd_meg_glory_v, rd_meg_last_g_t
                while True:
                    has_sb_tick = sb_active_start >= 0.0 and sb_next_tick_t <= t_lim and sb_next_tick_t < sb_until_t
                    has_heap_ev = bool(ev_heap) and ev_heap[0][0] <= t_lim
                    if has_sb_tick and (not has_heap_ev or sb_next_tick_t < ev_heap[0][0]):
                        t_tk = sb_next_tick_t
                        if t_tk < last_popped_t:
                            raise AssertionError("Non-monotonic sb_tick")
                        last_popped_t = t_tk
                        if cyc_channeling_now:
                            _credit_cyc_chan_to(t_tk)
                        sb_next_tick_t += SB_TICK_DT
                        if not has_glory_passive and t_tk <= rage_last_g_t + rage_decay_delay:
                            if t_tk > rage_t_cur + 1e-12:
                                rage_area += rage_v * (t_tk - rage_t_cur)
                                rage_t_cur = t_tk
                        else:
                            _adv_rage_to(t_tk)
                        if not use_war_banner:
                            wb_on = False
                        elif wb_last_ws <= t_tk < wb_last_we:
                            wb_on = True
                        elif t_tk >= wb_last_we:
                            wb_on = False
                        else:
                            wb_on = _wb_active_at(t_tk)
                        proc_append(
                            (
                                t_tk,
                                "sb_hit",
                                1.35 if sb_rf2_active_cur else 1.0,
                                False,
                                ci_tag,
                                wb_on,
                                rage_v,
                                len(frenzy_spend_events),
                                len(icry_times),
                            )
                        )
                        if use_war_banner and (t_tk - wb_last_g_t) >= 0.50 - 1e-9:
                            wg = wb_glory_v + 10.0
                            wb_glory_v = min(wg, wb_glory_req)
                            wb_last_g_t = t_tk
                        if rage_on_hit_ws2 > 0.0 and (t_tk - rage_last_g_t) >= rage_icd_m:
                            rv = rage_v + rage_on_hit_ws2
                            rage_v = min(rv, max_r_f)
                            rage_last_g_t = t_tk
                            if use_berserk:
                                _record_drain(t_tk)
                    elif has_heap_ev:
                        ev_t, _, _, ev_k, ev_v, ev_ws1, ev_ci = heappop(ev_heap)
                        if ev_t < last_popped_t:
                            raise AssertionError("Non-monotonic heap event")
                        last_popped_t = ev_t
                        if cyc_channeling_now:
                            _credit_cyc_chan_to(ev_t)
                        if sb_active_start >= 0.0 and ev_t >= sb_until_t:
                            _close_sb(sb_until_t)
                        if not has_glory_passive and ev_t <= rage_last_g_t + rage_decay_delay:
                            if ev_t > rage_t_cur + 1e-12:
                                rage_area += rage_v * (ev_t - rage_t_cur)
                                rage_t_cur = ev_t
                        else:
                            _adv_rage_to(ev_t)
                        if not use_war_banner:
                            wb_on = False
                        elif wb_last_ws <= ev_t < wb_last_we:
                            wb_on = True
                        elif ev_t >= wb_last_we:
                            wb_on = False
                        else:
                            wb_on = _wb_active_at(ev_t)
                        proc_append(
                            (
                                ev_t,
                                ev_k,
                                ev_v,
                                ev_ws1,
                                ev_ci,
                                wb_on,
                                rage_v,
                                len(frenzy_spend_events),
                                len(icry_times),
                            )
                        )
                        if ev_k == "ss_hit" and sb_active_start >= 0.0 and ev_t < sb_until_t:
                            # Ordinary 20Q Sand Scour fires 3 disks (NOT 4!)
                            added_m = ss_disks_per_cast * 0.7 * p_sand_in[ev_ci]
                            se_n = sb_ext_frac + 0.10 * added_m
                            sb_ext_frac = min(se_n, 1.0)
                            sb_until_t = sb_active_start + sb_dur_20q * (1.0 + sb_ext_frac)
                            if sb_has_hourglass and hourglass_post_expiry_cd:
                                sb_next_hg_cd_t = sb_until_t + hg_cd_s
                        if ev_k in ("cost_icry", "cost_icry_echo") and icry_has_raging_cry:
                            # Raging Cry (`Raging_Cry.txt`: 4 Rage per 5 Power -> +16 Rage on Pinnacle Boss Power 20).
                            # Echoing Cry (`sup_str.lua:2992`: -50% Monster Power) halves Boss Power to 10 -> +8 Rage!
                            _rc_rage_add = 8.0 if icry_has_echoing_cry else 16.0
                            rv = rage_v + _rc_rage_add
                            rage_v = min(rv, max_r_f)
                            rage_last_g_t = ev_t
                            if use_berserk:
                                _record_drain(ev_t)
                        if any_zerphi_boss:
                            # Zerphi's Infamy (`sup_str.lua:8948`): gain Glory = 5% of Life spent on OTHER skills only!
                            # Strictly excludes Mana costs, Berserk Life drain, Squire auto-casts, 0-cost Echoing Cry
                            # echoes (`cost_icry_echo`), and the skill's own Life cost!
                            # Cyclone's per-second channeling cost (`ManaPerMinute`) is integrated chronologically by
                            # `_credit_cyc_chan_to` over elapsed channeling time (NOT per `cyc_hit`).
                            _z_life_ev = 0.0
                            if ev_k == "cost_bb":
                                _z_life_ev = bb_life_cost * p_blood_in[ev_ci]
                            elif ev_k == "ss_hit":
                                _z_life_ev = ss_life_cost
                            elif ev_k == "cost_icry":
                                _z_life_ev = icry_life_cost
                            elif ev_k == "cost_smark":
                                _z_life_ev = 0.0 if squire_auto_smark else smark_life_cost
                            elif ev_k == "cost_sb":
                                _z_life_ev = sb_life_cost
                            elif ev_k == "cost_bc":
                                _z_life_ev = bc_life_cost
                            elif ev_k == "cost_wc":
                                _z_life_ev = wc_life_cost
                            elif ev_k == "cost_rd":
                                _z_life_ev = boss_rd_life_cost
                            elif ev_k == "cost_eng":
                                _z_life_ev = _eng_life_cost
                            if _z_life_ev > 1e-12:
                                _z_g_gain = 0.05 * _z_life_ev
                                if wc_has_zerphi and ev_k != "cost_wc":
                                    if wc_channeling_now or ev_t <= wc_active_until_t + 1e-9:
                                        wc_zerphi_lockout_blocked_life += _z_life_ev
                                    else:
                                        if wc_zerphi_last_g_t > -100.0 and (ev_t - wc_zerphi_last_g_t) > 15.0:
                                            wc_zerphi_glory_v = max(
                                                0.0, wc_zerphi_glory_v - 2.0 * ((ev_t - wc_zerphi_last_g_t) - 15.0)
                                            )
                                        wc_zerphi_glory_v = min(50.0, wc_zerphi_glory_v + _z_g_gain)
                                        wc_zerphi_last_g_t = ev_t
                                        wc_zerphi_other_life_cur += _z_life_ev
                                if (
                                    sb_has_zerphi
                                    and ev_k != "cost_sb"
                                    and use_sb_bp
                                    and sb_active_start < 0.0
                                    and ev_t >= sb_until_t - 1e-9
                                ):
                                    glory_v = min(sb_glory_req, glory_v + _z_g_gain)
                                if cyc_has_zerphi and ev_k != "cyc_hit" and not cyc_channeling_now:
                                    cyc_zerphi_glory_v = min(50.0, cyc_zerphi_glory_v + _z_g_gain)
                                if icry_has_zerphi and ev_k not in ("cost_icry", "cost_icry_echo"):
                                    icry_zerphi_glory_v = min(50.0, icry_zerphi_glory_v + _z_g_gain)
                                if bb_has_zerphi and ev_k != "cost_bb":
                                    bb_zerphi_glory_v = min(50.0, bb_zerphi_glory_v + _z_g_gain)
                                if ss_has_zerphi and ev_k != "ss_hit":
                                    ss_zerphi_glory_v = min(50.0, ss_zerphi_glory_v + _z_g_gain)
                        if ev_k in _GLORY_RAGE_KINDS:
                            g_weight = ev_v if ev_k in _WEIGHTED_GLORY_KINDS else 1.0
                            if g_weight >= 1.0 - 1e-9:
                                if use_war_banner and (ev_t - wb_last_g_t) >= 0.50 - 1e-9:
                                    wg = wb_glory_v + 10.0
                                    wb_glory_v = min(wg, wb_glory_req)
                                    wb_last_g_t = ev_t
                                if (
                                    use_sb_bp
                                    and sb_active_start < 0.0
                                    and ev_t >= sb_until_t
                                    and (ev_t - last_g_t) >= 0.50 - 1e-9
                                ):
                                    gv = glory_v + 10.0
                                    glory_v = min(gv, sb_glory_req)
                                    last_g_t = ev_t
                                if any_meginord_boss:
                                    # Priority-1 Meginord's Pride (`sup_str.lua:SupportMeginordsPridePlayer`, `Keywords.txt:4442-4446`):
                                    # 50% MP Glory per attack hit (0.5s/monster ICD), strictly blocked while any instance is active!
                                    # Explicitly exclude Worldcutter's own strike/sandstorm ticks and use inclusive `<=` lockout!
                                    if wc_has_meginord:
                                        if (
                                            wc_channeling_now
                                            or ev_k in ("wc_strike", "wc_sand_emp", "wc_sand_un")
                                            or ev_t <= wc_meg_active_until_t + 1e-9
                                        ):
                                            wc_meg_lockout_blocked_hits += 1
                                        elif (ev_t - wc_meg_last_g_t) >= 0.50 - 1e-9:
                                            if wc_meg_last_g_t > -100.0 and (ev_t - wc_meg_last_g_t) > 15.0:
                                                wc_meg_glory_v = max(
                                                    0.0, wc_meg_glory_v - 2.0 * ((ev_t - wc_meg_last_g_t) - 15.0)
                                                )
                                            wc_meg_glory_v = min(30.0, wc_meg_glory_v + _meginord_boss_glory_per_hit)
                                            wc_meg_last_g_t = ev_t
                                    if (
                                        bb_has_meginord
                                        and ev_k not in ("bb_hit", "bb_expl")
                                        and ev_t > bb_meg_active_until_t + 1e-9
                                        and (ev_t - bb_meg_last_g_t) >= 0.50 - 1e-9
                                    ):
                                        bb_meg_glory_v = min(30.0, bb_meg_glory_v + _meginord_boss_glory_per_hit)
                                        bb_meg_last_g_t = ev_t
                                    if (
                                        ss_has_meginord
                                        and ev_k not in ("ss_hit", "ss_disk")
                                        and ev_t > ss_meg_active_until_t + 1e-9
                                        and (ev_t - ss_meg_last_g_t) >= 0.50 - 1e-9
                                    ):
                                        ss_meg_glory_v = min(30.0, ss_meg_glory_v + _meginord_boss_glory_per_hit)
                                        ss_meg_last_g_t = ev_t
                                    if (
                                        cyc_has_meginord
                                        and ev_k not in ("cyc_hit", "cyc_wave")
                                        and (not cyc_channeling_now)
                                        and (ev_t - cyc_meg_last_g_t) >= 0.50 - 1e-9
                                    ):
                                        cyc_meg_glory_v = min(30.0, cyc_meg_glory_v + _meginord_boss_glory_per_hit)
                                        cyc_meg_last_g_t = ev_t
                                    if (
                                        _boss_rd_sunder_enabled
                                        and ev_k != "rd_hit"
                                        and ev_t > rd_meg_active_until_t + 1e-9
                                        and (ev_t - rd_meg_last_g_t) >= 0.50 - 1e-9
                                    ):
                                        rd_meg_glory_v = min(30.0, rd_meg_glory_v + _meginord_boss_glory_per_hit)
                                        rd_meg_last_g_t = ev_t
                                r_gain = (
                                    cyc_rage_gain
                                    if ev_k == "cyc_hit"
                                    else (eng_rage_gain if ev_k == "eng_hit" else rage_on_hit_ws2)
                                )
                                if r_gain > 0.0 and (ev_t - rage_last_g_t) >= rage_icd_m:
                                    _cur_r_cap = ws3_max_rage if on_ws3_now else max_r_f
                                    rv = rage_v + r_gain
                                    rage_v = min(rv, _cur_r_cap)
                                    rage_last_g_t = ev_t
                                    if use_berserk:
                                        _record_drain(ev_t)
                    else:
                        break
                if cyc_channeling_now:
                    _credit_cyc_chan_to(t_lim)
                if sb_active_start >= 0.0 and t_lim >= sb_until_t:
                    _close_sb(sb_until_t)
                if not has_glory_passive and t_lim <= rage_last_g_t + rage_decay_delay:
                    if t_lim > rage_t_cur + 1e-12:
                        rage_area += rage_v * (t_lim - rage_t_cur)
                        rage_t_cur = t_lim
                else:
                    _adv_rage_to(t_lim)

            def _try_cast_glory_skills(ci_tag: int) -> None:
                nonlocal t_cur_s, wb_glory_v, wb_until_t, wb_last_ws, wb_last_we, glory_v, sb_c, first_sb
                nonlocal sb_active_start, sb_ext_frac, sb_until_t, sb_next_tick_t
                nonlocal rage_v, sb_rf2_cast_idx, sb_rf2_activated, sb_rf2_failed_gate, sb_rf2_spent_casts
                nonlocal sb_rf2_active_cur, sb_next_hg_cd_t, sb_hg_blocked_checks
                _advance_state_to(t_cur_s, ci_tag)
                if use_war_banner and wb_glory_v >= wb_glory_req - 1e-9 and t_cur_s >= wb_until_t:
                    wb_glory_v = 0.0
                    t_w0 = t_cur_s
                    _, _, _, _, fr_spd_w, _ = _eff_as_now(t_w0)
                    # P1-7: Generic & conditional Skill Speed scales War Banner planting time!
                    wb_cast_now = WB_CAST_T / max(0.5, 1.0 + (skill_spd_ws2 + fr_spd_w) * 0.01)
                    _push_ev(t_w0, "wb_cast", 0.0, False, ci_tag)
                    t_cur_s += wb_cast_now
                    wb_cast_windows.append((t_w0, t_cur_s))
                    wb_until_t = t_cur_s + wb_dur_s
                    wb_last_ws = t_cur_s
                    wb_last_we = wb_until_t
                    wb_windows.append((t_cur_s, wb_until_t))
                    _advance_state_to(t_cur_s, ci_tag)
                if (
                    bp.use_sandblast
                    and glory_v >= sb_glory_req - 1e-9
                    and sb_active_start < 0.0
                    and t_cur_s >= sb_until_t
                ):
                    if sb_has_hourglass and t_cur_s < sb_next_hg_cd_t - 1e-9:
                        sb_hg_blocked_checks += 1
                    else:
                        glory_v = 0.0
                        sb_c += 1
                        t_s0 = t_cur_s
                        # Exact discrete 10-or-0 Rageforged II gate & spend at Sandblast cast start
                        if sb_has_rageforged:
                            if rage_v >= 10.0 - 1e-9:
                                sb_rf2_active_cur = True
                                sb_rf2_activated += 1
                                skip_sb = (not rageforged_no_skip) and _rf2_skip_pattern[sb_rf2_cast_idx % 10]
                                sb_rf2_cast_idx += 1
                                if not skip_sb:
                                    rage_v = max(0.0, rage_v - 10.0)
                                    sb_rf2_spent_casts += 1
                                    if use_berserk:
                                        _record_drain(t_s0)
                            else:
                                sb_rf2_active_cur = False
                                sb_rf2_failed_gate += 1
                        else:
                            sb_rf2_active_cur = False
                        _, _, _, _, fr_spd_s, _ = _eff_as_now(t_s0)
                        wb_as_s = 25.0 if (use_war_banner and wb_last_ws <= t_s0 < wb_last_we) else 0.0
                        sb_spd_now = max(
                            0.5, (1.0 + (tot_inc_as + wb_as_s + fr_spd_s + sb_rigwald_pen) * 0.01) * sb_as_m
                        )
                        sb_cast_now = SB_CAST_T / sb_spd_now
                        _push_ev(t_s0, "cost_sb", sb_act_cost, False, ci_tag)
                        t_cur_s += sb_cast_now
                        sb_cast_windows.append((t_s0, t_cur_s))
                        if first_sb < 0.0:
                            first_sb = t_cur_s
                        sb_active_start = t_cur_s
                        sb_ext_frac = 0.0
                        sb_until_t = t_cur_s + sb_dur_20q
                        if sb_has_hourglass:
                            sb_next_hg_cd_t = (sb_until_t + hg_cd_s) if hourglass_post_expiry_cd else (t_s0 + hg_cd_s)
                        sb_next_tick_t = t_cur_s + SB_TICK_DT
                        _advance_state_to(t_cur_s, ci_tag)

            def _do_ws3_engage(ci_tag: int) -> None:
                """Chronological WS2 -> WS3 swap, Rage clamp, Dual Greentusk Engage cast, and WS3 -> WS2 swap-back."""
                nonlocal t_cur_s, rage_v, eng_c, ws3_swaps, ws3_rage_clamped, on_ws3_now
                # 1. Swap WS2 -> WS3 (resets Combo per `Keywords.txt:2598`; clamps Rage when leaving +max_rage 2H sword!)
                t_cur_s += _ws3_swap_s
                ws3_swaps += 1
                ws3_swap_times.append(t_cur_s)
                _advance_state_to(t_cur_s, ci_tag)
                _adv_rage_to(t_cur_s)
                if rage_v > ws3_max_rage + 1e-9:
                    rage_v = ws3_max_rage
                    ws3_rage_clamped += 1
                    if use_berserk:
                        _record_drain(t_cur_s)
                _combo_check_swap(t_cur_s, 3)
                # 2. Cast Engage on WS3 Dual Greentusk (local 1.45 * 1.12 = 1.624 APS + WS3 shared AS + Engage supports)
                _, _, _, _, fr_spd_e, _ = _eff_as_now(t_cur_s)
                wb_as_e = 25.0 if (use_war_banner and wb_last_ws <= t_cur_s < wb_last_we) else 0.0
                r3_as_e = 10.0 if ("Rage III" in _eng_sups_set and rage_v < ws3_max_rage - 1e-6) else 0.0
                eff_as_eng_now = max(
                    0.5,
                    (1.0 + (_ws3_inc_as_boss + _eng_sup_inc_as + wb_as_e + fr_spd_e + r3_as_e) * 0.01)
                    * _eng_sup_as_more,
                )
                eng_cast_now = 1.0 / max(1.0, _GREENTUSK_LOCAL_APS * eff_as_eng_now)
                _push_ev(t_cur_s, "cost_eng", _eng_cost, False, ci_tag)
                t_eng_hit = t_cur_s + eng_cast_now
                _push_ev(t_eng_hit, "eng_hit", 1.0, False, ci_tag)
                on_ws3_now = True
                _advance_state_to(t_eng_hit, ci_tag)
                on_ws3_now = False
                t_cur_s = t_eng_hit
                eng_c += 1
                eng_hit_times.append(t_eng_hit)
                # 3. Swap WS3 -> WS2 (remaining usable Parried window = 4.0s - _ws3_swap_s = 3.750s!)
                t_cur_s += _ws3_swap_s
                ws3_swaps += 1
                ws3_swap_times.append(t_cur_s)
                _combo_check_swap(t_cur_s, 2)
                _advance_state_to(t_cur_s, ci_tag)

            eff_use_bb = bp.use_bloodied_blade and (bp.stance_mode == "sand_wc_blood_cyc")
            eff_use_ss = bp.use_sand_scour
            eff_use_smark = bp.use_smark
            eff_use_bc = bool(bp.use_blade_conduit)
            _eng_before_cyc = bool(_ws3_greentusk_active and (wc_has_combo_finisher or wc_has_culmination))
            _eng_after_cyc = bool(_ws3_greentusk_active and not _eng_before_cyc)
            bb_c = 0
            ss_c = 0
            wc_c = 0
            bc_c = 0
            next_bc_t = 0.0
            bc_ground_until_t = -1.0
            bc_shock_est_until_t = -1.0
            bc_ground_windows: list[tuple[float, float]] = []

            for ci in range(N_DISC_CYCLES):
                t_c0 = t_cur_s
                pb = p_blood_in[ci] if eff_use_bb else 0.0
                ps = p_sand_in[ci] if eff_use_ss else 0.0
                _advance_state_to(t_cur_s, ci)
                # Refresh Blade Conduit at opener OR whenever 8.0s Cyclone-applied Shock would expire before
                # this cycle's Worldcutter strike releases (~4.2s ahead), avoiding redundant cast pauses on every cycle!
                est_wc_rel_ahead = 4.4
                bc_needs_refresh = (ci == 0) or (t_cur_s + est_wc_rel_ahead > bc_shock_est_until_t - 0.15)
                if eff_use_bc and t_cur_s >= next_bc_t - 1e-9 and bc_needs_refresh:
                    # Blade Conduit (`Blade_Conduit.txt:46-61`): 65% base AS, 100% Phys->Lightning, unconditional 3m Shocked Ground (4s base).
                    _, _, _, _, fr_spd_bc, _ = _eff_as_now(t_cur_s)
                    wb_as_bc = 25.0 if (use_war_banner and t_cur_s < wb_until_t - 1e-9) else 0.0
                    eff_as_bc_now = max(0.5, 1.0 + (tot_inc_as + bc_as_add + wb_as_bc + fr_spd_bc) * 0.01)
                    bc_cast_t_now = 1.0 / max(0.5, agg["weapon_aps"] * 0.65 * eff_as_bc_now)
                    _push_ev(t_cur_s, "cost_bc", bc_act_cost, False, ci)
                    _push_ev(t_cur_s + 0.50 * bc_cast_t_now, "bc_hit", 1.0, False, ci)
                    t_cur_s += bc_cast_t_now
                    bc_ground_until_t = t_cur_s + bc_ground_dur_s
                    next_bc_t = t_cur_s + bc_cd_s
                    bc_ground_windows.append((t_cur_s, bc_ground_until_t))
                    bc_c += 1
                    _advance_state_to(t_cur_s, ci)
                # When Worldcutter requires Combo (`Combo Finisher II` / `Culmination II`), WS3 Engage MUST run
                # BEFORE Cyclone builds Combo (`Keywords.txt:2598`: Combo is lost on weapon swap!).
                if _eng_before_cyc:
                    _do_ws3_engage(ci)
                _, _, eff_as_bb_now, _, _, _ = _eff_as_now(t_cur_s)
                # Bloodied Blade exact PoE2 1.0 timing: (1/A + 0.50) / (0.90 * S); FULL duration when attempted!
                blood_blade_t_now = (
                    M.skill_base_attack_time_s("Bloodied Blade", agg["weapon_aps"], eff_as_bb_now)
                    if eff_use_bb
                    else 0.0
                )
                if eff_use_bb:
                    _bb_z_ok = (not bb_has_zerphi) or (bb_zerphi_glory_v >= 50.0 - 1e-9)
                    _bb_m_ok = (not bb_has_meginord) or (bb_meg_glory_v >= 30.0 - 1e-9)
                    if _bb_z_ok and _bb_m_ok:
                        if bb_has_zerphi and pb > 1e-9:
                            bb_zerphi_glory_v = 0.0
                        if bb_has_meginord and pb > 1e-9:
                            bb_meg_glory_v = 0.0
                            bb_meg_active_until_t = t_cur_s + blood_blade_t_now
                        _combo_check_swap(t_cur_s, 2)
                        _push_ev(t_cur_s, "cost_bb", blood_blade_cost * pb, False, ci)
                        if pb > 1e-9:
                            bb_c += 1
                            frenzy_spend_events.append((t_cur_s, pb))
                            _push_ev(t_cur_s + 0.35 * blood_blade_t_now, "bb_hit", pb, False, ci)
                            _push_ev(t_cur_s + 0.75 * blood_blade_t_now, "bb_hit", pb, False, ci)
                            _push_ev(t_cur_s + 0.80 * blood_blade_t_now, "bb_expl", pb, False, ci)
                            if pb >= 0.5:
                                _combo_record_hit(t_cur_s + 0.35 * blood_blade_t_now, 2)
                                _combo_record_hit(t_cur_s + 0.75 * blood_blade_t_now, 2)
                            t_cur_s += blood_blade_t_now  # FULL animation duration (NEVER shrunk by * pb!)
                    elif not _bb_m_ok:
                        bb_meg_blocked_cycles += 1
                _advance_state_to(t_cur_s, ci)
                # Causal Sniper's Mark before Cyclone on cold opener (0 Frenzy) or when ready on Sand/Blood Stance builds
                # so Cyclone's first Critical Hit pops Mark and grants +3 Frenzy Charges BEFORE Sand Scour / Bloodied Blade!
                has_mark_i = False
                if (
                    eff_use_smark
                    and (eff_use_ss or eff_use_bb)
                    and t_cur_s >= next_smark_t - 1e-9
                    and (ci == 0 or not bp.use_icry)
                ):
                    has_mark_i = True
                    if squire_auto_smark:
                        squire_smark_c += 1
                        _push_ev(t_cur_s, "cost_smark", 0.0, False, ci)
                        _push_ev(t_cur_s, "smark_apply", 0.0, False, ci)
                        next_smark_t = t_cur_s + smark_cd
                    else:
                        smark_c += 1
                        _, _, _, _, fr_spd_sm0, _ = _eff_as_now(t_cur_s)
                        smark_cast_now0 = SMARK_CAST_T / max(0.5, 1.0 + (skill_spd_ws2 + fr_spd_sm0) * 0.01)
                        _push_ev(t_cur_s, "cost_smark", smark_full_cost, False, ci)
                        _push_ev(t_cur_s + smark_cast_now0, "smark_apply", 0.0, False, ci)
                        next_smark_t = t_cur_s + smark_cd
                        t_cur_s += smark_cast_now0
                        _advance_state_to(t_cur_s, ci)
                t_cyc_start = t_cur_s
                cyc_is_shock_ele_i = bool(has_bereks_grip or (t_cyc_start < bc_ground_until_t - 1e-9))
                cyc_ws_id = 1 if use_ws1_ruin else 2
                _combo_check_swap(t_cyc_start, cyc_ws_id)
                # Discrete 10-or-0 Rageforged II spend at Cyclone channel start (sup_str.lua:6225-6227)
                cyc_rf2_m_i = 1.0
                if cyc_has_rageforged:
                    _adv_rage_to(t_cyc_start)
                    if rage_v >= 10.0 - 1e-9:
                        cyc_rf2_m_i = 1.35
                        cyc_rf2_activated += 1
                        skip_cyc = (not rageforged_no_skip) and _rf2_skip_pattern[cyc_rf2_cast_idx % 10]
                        cyc_rf2_cast_idx += 1
                        if not skip_cyc:
                            rage_v = max(0.0, rage_v - 10.0)
                            cyc_rf2_spent_casts += 1
                            if use_berserk:
                                _record_drain(t_cyc_start)
                    else:
                        cyc_rf2_failed_gate += 1
                cyc_ac_boosted_i = False
                if cyc_ac_interval_s > 0.0 and t_cyc_start >= next_cyc_ac_t - 1e-9:
                    cyc_ac_boosted_i = True
                    cyc_ac_boosted_weaves += 1
                    next_cyc_ac_t = t_cyc_start + cyc_ac_interval_s
                _, eff_as_cyc_0, _, eff_as_ss_0, _, _ = _eff_as_now(t_cyc_start)
                sand_scour_t_est = (
                    M.skill_base_attack_time_s("Sand Scour", agg["weapon_aps"], eff_as_ss_0) if eff_use_ss else 0.0
                )
                # Build >= 8 Combo stacks (or >= 10 for Culmination II) during Cyclone weave on same weapon set!
                target_combo = 10 if wc_has_culmination else 8
                extra_combo_from_stances = 1 if eff_use_ss else 0
                need_cyc_combo = max(7, target_combo - extra_combo_from_stances)
                min_cyc_hits = (
                    max(need_cyc_combo, math.ceil(float(need_cyc_combo) / max(0.5, hit_chance)))
                    if (not use_ws1_ruin)
                    else need_cyc_combo
                )
                # Ensure strictly >= target_combo hits when no stance builder supplies extra combo!
                if not eff_use_ss:
                    min_cyc_hits = max(min_cyc_hits, math.ceil(float(target_combo) / max(0.5, hit_chance)) + 1)
                base_wt_now = max(
                    0.90, float(min_cyc_hits) / max(1.0, agg["weapon_aps"] * 3.30 * cyc_dw_as_mult * eff_as_cyc_0)
                )
                wt_i = base_wt_now
                t_est_mark = (
                    t_cyc_start
                    + wt_i
                    + sand_scour_t_est
                    + (
                        icry_cast_t_est
                        if (
                            bp.use_icry
                            and (not squire_auto_icry)
                            and t_cyc_start + wt_i + sand_scour_t_est >= next_icry_t - 1e-9
                        )
                        else 0.0
                    )
                )
                if eff_use_smark and next_smark_t > t_est_mark and (next_smark_t - t_est_mark) <= 0.95:
                    wt_i += (next_smark_t - t_est_mark) + 1e-4
                tk = 0.0
                has_bw = eff_use_bb
                tw = (0.62 / max(0.5, eff_as_cyc_0)) if has_bw else 1e9
                ch_i = 0
                ch_ele_i = 0
                cyc_last_ele_hit_t = -1.0
                bw_i = 0
                extra_glory_wait_i = 0.0
                cyc_zerphi_ready_i = (not cyc_has_zerphi) or (cyc_zerphi_glory_v >= 50.0 - 1e-9)
                cyc_meg_ready_i = (not cyc_has_meginord) or (cyc_meg_glory_v >= 30.0 - 1e-9)
                if not (cyc_zerphi_ready_i and cyc_meg_ready_i):
                    if not cyc_zerphi_ready_i:
                        cyc_zerphi_blocked_cycles += 1
                    if not cyc_meg_ready_i:
                        cyc_meg_blocked_cycles += 1
                    wt_i = 0.0
                else:
                    if cyc_has_zerphi:
                        cyc_zerphi_glory_v = 0.0
                    if cyc_has_meginord:
                        cyc_meg_glory_v = 0.0
                    _advance_state_to(t_cyc_start, ci)
                    cyc_channeling_now = True
                    cyc_chan_credited_t = t_cyc_start
                    cyc_sustain_wt_credited = 0.0
                    while tk < wt_i - 1e-9 or (has_bw and tw < wt_i - 1e-9):
                        if tk <= tw and tk < wt_i - 1e-9:
                            t_hit = t_cyc_start + tk
                            dt_cyc_cost = max(0.0, tk - cyc_sustain_wt_credited)
                            cyc_sustain_wt_credited = tk
                            _push_ev(t_hit, "cyc_hit", dt_cyc_cost * cyc_cost_s, True, ci)
                            _combo_record_hit(t_hit, cyc_ws_id)
                            _advance_state_to(t_hit, ci)
                            if has_bereks_grip or (t_hit <= bc_ground_until_t + 1e-9):
                                ch_ele_i += 1
                                cyc_last_ele_hit_t = t_hit
                            _, eff_as_cyc_now, _, _, _, _ = _eff_as_now(t_hit)
                            ch_i += 1
                            tk += 1.0 / max(1.0, agg["weapon_aps"] * 3.30 * cyc_dw_as_mult * eff_as_cyc_now)
                        elif has_bw and tw < wt_i - 1e-9:
                            t_wv = t_cyc_start + tw
                            _push_ev(t_wv, "cyc_wave", pb * 0.65, True, ci)
                            _advance_state_to(t_wv, ci)
                            _, eff_as_wv, _, _, _, _ = _eff_as_now(t_wv)
                            bw_i += 1
                            tw += 0.62 / max(0.5, eff_as_wv)
                        else:
                            break
                    _advance_state_to(t_cyc_start + wt_i, ci)
                    if wc_has_zerphi:
                        # Honest Zerphi's Infamy Glory cadence: if OTHER skills' Life spent (strictly after
                        # Worldcutter's previous active instance expired!) + guaranteed pre-Worldcutter casts
                        # (Sand Scour, Infernal Cry, Sniper's Mark occurring >= wc_active_until_t) < 1,000 Life
                        # (50 Glory), extend the Cyclone weave chronologically using exact time-integrated
                        # `cyc_life_s` (paying every extra hit's real Blood Magic sustain cost!).
                        base_wt_before_zerphi = wt_i
                        if cyc_life_s > 1e-9 or glory_passive_s > 1e-9:
                            _z_max_ext_t = base_wt_before_zerphi + 25.0
                            _g_rate_cyc = 0.05 * cyc_life_s + glory_passive_s
                            for _ in range(32):
                                _t_chk = t_cyc_start + wt_i
                                _pre_wc_life = (
                                    ss_life_cost if (eff_use_ss and _t_chk >= wc_active_until_t - 1e-9) else 0.0
                                )
                                _t_icry_est = _t_chk + sand_scour_t_est
                                _icry_will_cast = bool(
                                    bp.use_icry and (not squire_auto_icry) and _t_icry_est >= next_icry_t - 1e-9
                                )
                                if _icry_will_cast and _t_icry_est >= wc_active_until_t - 1e-9:
                                    _pre_wc_life += icry_life_cost
                                _t_smark_est = _t_icry_est + (icry_cast_t_est if _icry_will_cast else 0.0)
                                _smark_will_cast = bool(
                                    eff_use_smark
                                    and (not has_mark_i)
                                    and (not squire_auto_smark)
                                    and _t_smark_est >= next_smark_t - 1e-9
                                )
                                if _smark_will_cast and _t_smark_est >= wc_active_until_t - 1e-9:
                                    _pre_wc_life += smark_life_cost
                                _t_wc_est = _t_smark_est + (SMARK_CAST_T if _smark_will_cast else 0.0)
                                _pre_wc_pass_dt = max(0.0, _t_wc_est - max(_t_chk, wc_active_until_t))
                                _pre_wc_g = 0.05 * _pre_wc_life + glory_passive_s * _pre_wc_pass_dt
                                _g_def = 50.0 - (wc_zerphi_glory_v + _pre_wc_g)
                                if _g_def <= 1e-9:
                                    break
                                _t_need = max(_t_chk, wc_active_until_t) + (_g_def / _g_rate_cyc) + 1e-6
                                _wt_target = min(_z_max_ext_t, _t_need - t_cyc_start)
                                if _wt_target <= wt_i + 1e-9:
                                    break
                                while tk < _wt_target - 1e-9 or (has_bw and tw < _wt_target - 1e-9):
                                    if tk <= tw and tk < _wt_target - 1e-9:
                                        t_hit = t_cyc_start + tk
                                        dt_cyc_cost = max(0.0, tk - cyc_sustain_wt_credited)
                                        cyc_sustain_wt_credited = tk
                                        _push_ev(t_hit, "cyc_hit", dt_cyc_cost * cyc_cost_s, True, ci)
                                        _combo_record_hit(t_hit, cyc_ws_id)
                                        _advance_state_to(t_hit, ci)
                                        if has_bereks_grip or (t_hit <= bc_ground_until_t + 1e-9):
                                            ch_ele_i += 1
                                            cyc_last_ele_hit_t = t_hit
                                        _, eff_as_cyc_now, _, _, _, _ = _eff_as_now(t_hit)
                                        ch_i += 1
                                        tk += 1.0 / max(1.0, agg["weapon_aps"] * 3.30 * cyc_dw_as_mult * eff_as_cyc_now)
                                    elif has_bw and tw < _wt_target - 1e-9:
                                        t_wv = t_cyc_start + tw
                                        _push_ev(t_wv, "cyc_wave", pb * 0.65, True, ci)
                                        _advance_state_to(t_wv, ci)
                                        _, eff_as_wv, _, _, _, _ = _eff_as_now(t_wv)
                                        bw_i += 1
                                        tw += 0.62 / max(0.5, eff_as_wv)
                                    else:
                                        break
                                wt_i = _wt_target
                                _advance_state_to(t_cyc_start + wt_i, ci)
                                if wt_i >= _z_max_ext_t - 1e-9:
                                    break
                            extra_glory_wait_i = max(0.0, wt_i - base_wt_before_zerphi)
                        wc_zerphi_extra_waits.append(extra_glory_wait_i)
                    if wc_has_meginord and wc_meg_glory_v < 30.0 - 1e-9:
                        # Honest Meginord's Pride 30-Glory cadence: extend Cyclone weave chronologically if needed
                        # to hit 30 Glory strictly AFTER Worldcutter's previous active lockout (`wc_meg_active_until_t`)!
                        _meg_max_ext_t = wt_i + 10.0
                        while wc_meg_glory_v < 30.0 - 1e-9 and wt_i < _meg_max_ext_t - 1e-9:
                            _wt_step_m = min(_meg_max_ext_t, wt_i + 0.55)
                            while tk < _wt_step_m - 1e-9 or (has_bw and tw < _wt_step_m - 1e-9):
                                if tk <= tw and tk < _wt_step_m - 1e-9:
                                    t_hit = t_cyc_start + tk
                                    dt_cyc_cost = max(0.0, tk - cyc_sustain_wt_credited)
                                    cyc_sustain_wt_credited = tk
                                    _push_ev(t_hit, "cyc_hit", dt_cyc_cost * cyc_cost_s, True, ci)
                                    _combo_record_hit(t_hit, cyc_ws_id)
                                    _advance_state_to(t_hit, ci)
                                    if has_bereks_grip or (t_hit <= bc_ground_until_t + 1e-9):
                                        ch_ele_i += 1
                                        cyc_last_ele_hit_t = t_hit
                                    _, eff_as_cyc_now, _, _, _, _ = _eff_as_now(t_hit)
                                    ch_i += 1
                                    tk += 1.0 / max(1.0, agg["weapon_aps"] * 3.30 * cyc_dw_as_mult * eff_as_cyc_now)
                                elif has_bw and tw < _wt_step_m - 1e-9:
                                    t_wv = t_cyc_start + tw
                                    _push_ev(t_wv, "cyc_wave", pb * 0.65, True, ci)
                                    _advance_state_to(t_wv, ci)
                                    _, eff_as_wv, _, _, _, _ = _eff_as_now(t_wv)
                                    bw_i += 1
                                    tw += 0.62 / max(0.5, eff_as_wv)
                                else:
                                    break
                            wt_i = _wt_step_m
                            _advance_state_to(t_cyc_start + wt_i, ci)
                    if wt_i > cyc_sustain_wt_credited + 1e-12:
                        _push_ev(
                            t_cyc_start + wt_i,
                            "cost_cyc",
                            (wt_i - cyc_sustain_wt_credited) * cyc_cost_s,
                            True,
                            ci,
                        )
                        cyc_sustain_wt_credited = wt_i
                    _advance_state_to(t_cyc_start + wt_i, ci)
                    cyc_channeling_now = False
                    if icry_has_echoing_cry:
                        # On a melee boss (staying within cc2_dist_m), Cyclone repositioning covers ~1.5m/s max
                        icry_dist_moved_m += wt_i * min(1.5, cyc_spin_mps * 0.40)
                t_cur_s = t_cyc_start + wt_i
                cyc_is_shock_ele_i = ch_ele_i > 0
                if cyc_last_ele_hit_t >= 0.0:
                    bc_shock_est_until_t = max(bc_shock_est_until_t, cyc_last_ele_hit_t + 8.0)
                _try_cast_glory_skills(ci)
                # When Worldcutter does NOT use Combo, WS3 Engage runs AFTER Cyclone and BEFORE Sand Scour &
                # Infernal Cry (`Keywords.txt:5931`: casting Engage after Sand Scour breaks Ready Stance; casting
                # after Infernal Cry steals Empowered Attack!).
                if _eng_after_cyc:
                    _do_ws3_engage(ci)
                t_ss = t_cur_s
                if eff_use_ss:
                    _ss_z_ok = (not ss_has_zerphi) or (ss_zerphi_glory_v >= 50.0 - 1e-9)
                    _ss_m_ok = (not ss_has_meginord) or (ss_meg_glory_v >= 30.0 - 1e-9)
                    if _ss_z_ok and _ss_m_ok:
                        if ss_has_zerphi:
                            ss_zerphi_glory_v = 0.0
                        _, _, _, eff_as_ss_now, _, _ = _eff_as_now(t_cur_s)
                        # Sand Scour exact PoE2 1.0 timing: (1/A + 0.25) / S
                        sand_scour_t_now = M.skill_base_attack_time_s("Sand Scour", agg["weapon_aps"], eff_as_ss_now)
                        if ss_has_meginord:
                            ss_meg_glory_v = 0.0
                            ss_meg_active_until_t = t_ss + max(sand_scour_t_now, 0.15 * SS_DISK_TICKS)
                        ss_c += 1
                        _combo_check_swap(t_ss, 2)
                        _push_ev(t_ss, "ss_hit", sand_scour_cost, False, ci)
                        _combo_record_hit(t_ss, 2)
                        if ps > 1e-9:
                            frenzy_spend_events.append((t_ss, ps))
                        for sd_i in range(SS_DISK_TICKS):
                            _push_ev(t_ss + 0.15 * (sd_i + 1), "ss_disk", ps, False, ci)
                        t_cur_s += sand_scour_t_now
                    else:
                        sand_scour_t_now = 0.0
                else:
                    sand_scour_t_now = 0.0
                # Boss Rending Dash weave when `Meginord's Pride` is socketed to inflict `Sundered Armour` (+25% Phys taken)
                # on a Fully Armour Broken boss! Cast BEFORE Infernal Cry so it NEVER steals Infernal Cry empowerment from Worldcutter!
                _advance_state_to(t_cur_s, ci)
                if _boss_rd_sunder_enabled and t_cur_s >= next_rd_boss_t - 1e-9:
                    if rd_meg_glory_v >= 30.0 - 1e-9:
                        rd_meg_glory_v = 0.0
                        _, _, _, _, fr_spd_rd, _ = _eff_as_now(t_cur_s)
                        wb_as_rd = 25.0 if (use_war_banner and wb_last_ws <= t_cur_s < wb_last_we) else 0.0
                        r3_as_rd = 10.0 if ("Rage III" in rd_s and rage_v < max_r_f - 1e-6) else 0.0
                        eff_as_rd_b = max(
                            0.5,
                            1.0
                            + (tot_inc_as + (20.0 if rd_has_rapid else 0.0) + wb_as_rd + fr_spd_rd + r3_as_rd) * 0.01,
                        )
                        rd_cast_t_b = 1.0 / max(0.5, agg["weapon_aps"] * 0.90 * eff_as_rd_b)
                        _combo_check_swap(t_cur_s, 2)
                        _push_ev(t_cur_s, "cost_rd", boss_rd_cost, False, ci)
                        _push_ev(t_cur_s + 0.50 * rd_cast_t_b, "rd_hit", 1.0, False, ci)
                        _combo_record_hit(t_cur_s + 0.50 * rd_cast_t_b, 2)
                        rd_meg_active_until_t = t_cur_s + max(rd_cast_t_b, 0.55)
                        rd_meg_casts += 1
                        # Re-apply cleanly across FBA windows (on RD CD if Exploit Weakness consumes FBA, else ~8s cadence)
                        _any_ew_b = bool(
                            wc_has_exploit_weakness
                            or sb_has_exploit_weakness
                            or bb_has_exploit_weakness
                            or ss_has_exploit_weakness
                            or cyc_has_exploit_weakness
                        )
                        _rd_refresh_s = boss_rd_cd if (_any_ew_b or ci == 0) else max(boss_rd_cd, 7.5)
                        next_rd_boss_t = t_cur_s + _rd_refresh_s
                        t_cur_s += rd_cast_t_b
                        _advance_state_to(t_cur_s, ci)
                    else:
                        rd_meg_blocked_checks += 1
                is_emp_i = False
                icry_win_i: tuple[float, float] | None = None
                if bp.use_icry and t_cur_s >= next_icry_t - 1e-9:
                    if squire_auto_icry:
                        # Infernal_Cry.txt:50 empowers the caster's subsequent melee attacks; Summon_Squire.txt:44-69
                        # does not transfer empowerment, impale refill, Raging Cry Rage, or warcry recency to the player.
                        squire_icry_c += 1
                        _push_ev(t_cur_s, "squire_icry", 0.0, True, ci)
                        next_icry_t = t_cur_s + icry_cd
                    else:
                        _advance_state_to(t_cur_s, ci)
                        _icry_z_ok = (not icry_has_zerphi) or (icry_zerphi_glory_v >= 50.0 - 1e-9)
                        _icry_echo_ok = (not icry_has_echoing_cry) or (icry_dist_moved_m >= 10.0 - 1e-9)
                        if _icry_z_ok and _icry_echo_ok:
                            if icry_has_zerphi:
                                icry_zerphi_glory_v = 0.0
                            if icry_has_echoing_cry:
                                icry_dist_moved_m = 0.0
                            is_emp_i = True
                            icry_c += 1
                            if use_ws1_ruin:
                                _combo_check_swap(t_cur_s, 1)
                            _, _, _, _, fr_spd_i2, fr_spd_i1 = _eff_as_now(t_cur_s)
                            fr_spd_ic = fr_spd_i1 if use_ws1_ruin else fr_spd_i2
                            # P1-7: Generic & conditional Skill Speed stacks additively with Warcry Speed!
                            icry_cast_now = icry_base_cast_t / max(
                                0.5, 1.0 + (warcry_spd_base + icry_skill_spd_base + fr_spd_ic) * 0.01
                            )
                            _push_ev(t_cur_s, "cost_icry", icry_full_cost, True, ci)
                            icry_times.append(t_cur_s)
                            if icry_has_echoing_cry:
                                # Echoing Cry (`sup_str.lua:SupportEchoingCryPlayer`): 2 echoes at 1.3s intervals
                                # (0 Life/Mana cost -> pushed as `cost_icry_echo`, never crediting Zerphi Life-spend Glory!)
                                _push_ev(t_cur_s + 1.30, "cost_icry_echo", 0.0, True, ci)
                                _push_ev(t_cur_s + 2.60, "cost_icry_echo", 0.0, True, ci)
                                icry_echo_total_echoes += 2
                            next_icry_t = t_cur_s + icry_cd
                            icry_win_i = (t_cur_s, t_cur_s + icry_cast_now)
                            t_cur_s += icry_cast_now
                        else:
                            if not _icry_z_ok:
                                icry_zerphi_blocked_cycles += 1
                            if not _icry_echo_ok:
                                icry_echo_blocked_cycles += 1
                if eff_use_smark and (not has_mark_i) and t_cur_s >= next_smark_t - 1e-9:
                    has_mark_i = True
                    if squire_auto_smark:
                        squire_smark_c += 1
                        _push_ev(t_cur_s, "cost_smark", 0.0, False, ci)
                        _push_ev(t_cur_s, "smark_apply", 0.0, False, ci)
                        next_smark_t = t_cur_s + smark_cd
                    else:
                        smark_c += 1
                        _, _, _, _, fr_spd_sm, _ = _eff_as_now(t_cur_s)
                        # P1-7: Generic & conditional Skill Speed scales Sniper's Mark cast time!
                        smark_cast_now = SMARK_CAST_T / max(0.5, 1.0 + (skill_spd_ws2 + fr_spd_sm) * 0.01)
                        _push_ev(t_cur_s, "cost_smark", smark_full_cost, False, ci)
                        _push_ev(t_cur_s + smark_cast_now, "smark_apply", 0.0, False, ci)
                        next_smark_t = t_cur_s + smark_cd
                        t_cur_s += smark_cast_now
                _advance_state_to(t_cur_s, ci)
                _combo_check_swap(t_cur_s, 2)
                eff_as_wc_now, _, _, _, _, _ = _eff_as_now(t_cur_s)
                # Worldcutter exact PoE2 1.0 timing: 2.666 / S
                wc_swing_t_now = M.skill_base_attack_time_s("Worldcutter", agg["weapon_aps"], eff_as_wc_now)
                wc_burg_now = (1.0 + min(0.40, 0.20 * wc_swing_t_now)) if wc_has_burgeon else 1.0
                # Combo Finisher II (`Combo_Finisher_II.txt:45-47, 81`):
                # HARD CAST GATE — "Supported Skills cannot be used until enough Combo has been built up" (8 Combo).
                # Culmination II (`Culmination_II.txt`): NO hard gate, +4% more per Combo up to 10, expends all Combo!
                combo_at_wc = combo_stacks if (t_cur_s <= combo_expiry_t + 1e-9) else 0
                combo_ready_i = combo_at_wc >= 8
                combo_stacks_at_wc.append(combo_at_wc)
                wc_hg_ready_i = (not wc_has_hourglass) or (t_cur_s >= wc_next_hg_cd_t - 1e-9)
                wc_zerphi_ready_i = (not wc_has_zerphi) or (wc_zerphi_glory_v >= 50.0 - 1e-9)
                wc_meg_ready_i = (not wc_has_meginord) or (wc_meg_glory_v >= 30.0 - 1e-9)
                wc_cast_performed_i = (
                    (combo_ready_i or (not wc_has_combo_finisher))
                    and wc_hg_ready_i
                    and wc_zerphi_ready_i
                    and wc_meg_ready_i
                )
                wc_rf2_m_i = 1.0
                wc_vamp_boosted_i = False
                if wc_cast_performed_i:
                    wc_c += 1
                    wc_vamp_total_casts += 1
                    if wc_has_vampirism and t_cur_s >= wc_next_vamp_t - 1e-9:
                        wc_vamp_boosted_i = True
                        wc_vamp_boosted_casts += 1
                        wc_next_vamp_t = t_cur_s + 6.0
                    if wc_has_zerphi:
                        wc_zerphi_glory_v = 0.0
                        wc_zerphi_other_life_per_cyc.append(wc_zerphi_other_life_cur)
                        wc_zerphi_other_life_cur = 0.0
                    if wc_has_meginord:
                        wc_meg_glory_v = 0.0
                    if wc_has_combo_finisher and combo_ready_i:
                        combo_ready_cycles += 1
                        combo_stacks = 0  # Combo Finisher II consumes all Combo stacks on release!
                    elif wc_has_culmination:
                        if combo_at_wc >= 8:
                            combo_ready_cycles += 1
                        combo_stacks = 0  # Culmination II expends all Combo on use!
                    if wc_has_hourglass:
                        wc_next_hg_cd_t = t_cur_s + hg_cd_s
                    # Exact discrete 10-or-0 Rageforged II spend at cast start (BEFORE channel release strike!)
                    if wc_has_rageforged:
                        if rage_v >= 10.0 - 1e-9:
                            wc_rf2_m_i = 1.35
                            wc_rf2_activated += 1
                            skip_wc = (not rageforged_no_skip) and _rf2_skip_pattern[wc_rf2_cast_idx % 10]
                            wc_rf2_cast_idx += 1
                            if not skip_wc:
                                rage_v = max(0.0, rage_v - 10.0)
                                wc_rf2_spent_casts += 1
                                if use_berserk:
                                    _record_drain(t_cur_s)
                        else:
                            wc_rf2_failed_gate += 1
                    _push_ev(t_cur_s, "cost_wc", wc_cost, False, ci)
                    t_rel = t_cur_s + wc_swing_t_now
                    _push_ev(t_rel, "wc_strike", 1.0 if is_emp_i else 0.0, False, ci)
                    if eff_use_ss:
                        sn_kind = "wc_sand_emp" if is_emp_i else "wc_sand_un"
                        for sn_i in range(WC_SAND_TICKS):
                            _push_ev(t_rel + 0.15 * (sn_i + 1), sn_kind, ps, False, ci)
                    if wc_has_zerphi or wc_has_meginord:
                        # Keywords.txt:4444 ("You cannot gain Glory for a Skill while any instance of that Skill is active"):
                        # Lock Worldcutter Glory during BOTH its channel (`t_cur_s .. t_rel`) AND its lingering
                        # Blood Ground (`8.0s`, `Worldcutter.txt:70`) or Sandstorm wind wall
                        # (`1.20s = 0.15 * WC_SAND_TICKS`, `Worldcutter.txt:80-81`)!
                        if bp.stance_mode == "blood_wc_sand_cyc":
                            wc_linger_lockout_s = 8.0
                        elif eff_use_ss and ps > 1e-9:
                            wc_linger_lockout_s = 0.15 * WC_SAND_TICKS
                        else:
                            wc_linger_lockout_s = 0.0
                        if wc_has_zerphi:
                            wc_active_until_t = t_rel + wc_linger_lockout_s
                        if wc_has_meginord:
                            wc_meg_active_until_t = t_rel + wc_linger_lockout_s
                        wc_channeling_now = True
                        _advance_state_to(t_rel, ci)
                        wc_channeling_now = False
                    t_cur_s = t_rel
                else:
                    if not wc_hg_ready_i:
                        wc_hg_blocked_cycles += 1
                    if not wc_zerphi_ready_i:
                        wc_zerphi_blocked_cycles += 1
                    if not wc_meg_ready_i:
                        wc_meg_blocked_cycles += 1
                    # Hard cast gate blocked Worldcutter: 0 cost, 0 animation, 0 strikes, 0 sand waves!
                    wc_swing_t_now = 0.0
                    wc_burg_now = 1.0
                    t_rel = t_cur_s
                if t_cur_s <= t_c0 + 1e-9:
                    # Keep chronological time advancing if every skill in this cycle was Glory-blocked
                    t_cur_s = t_c0 + 1.0
                _try_cast_glory_skills(ci)
                cyc_mom_ci = (
                    ((min(wt_i, t_2m) * 1.0 + max(0.0, wt_i - t_2m) * 1.40) / max(0.01, wt_i)) if cyc_has_mom else 1.0
                )
                cyc_burg_ci = (
                    (1.0 + (0.10 * wt_i if wt_i <= 2.0 else (0.40 * wt_i - 0.40) / wt_i)) if cyc_has_burg else 1.0
                )
                cyc_recs.append(
                    {
                        "ci": ci,
                        "t0": t_c0,
                        "t_end": t_cur_s,
                        "dt": t_cur_s - t_c0,
                        "t_cyc_start": t_cyc_start,
                        "wt": wt_i,
                        "cyc_hits": ch_i,
                        "bw_hits": bw_i,
                        "t_ss": t_ss,
                        "t_rel": t_rel,
                        "wc_swing_t": wc_swing_t_now,
                        "wc_burgeon_m": wc_burg_now,
                        "wc_rf2_m": wc_rf2_m_i,
                        "wc_vamp_boosted": wc_vamp_boosted_i,
                        "cyc_rf2_m": cyc_rf2_m_i,
                        "cyc_ac_boosted": cyc_ac_boosted_i,
                        "combo_ready": combo_ready_i,
                        "combo_stacks": combo_at_wc,
                        "icry_win": icry_win_i,
                        "cyc_mom_burg": cyc_mom_ci * cyc_burg_ci,
                        "p_blood": pb,
                        "p_sand": ps,
                        "is_emp": is_emp_i,
                        "has_mark": has_mark_i,
                        "cyc_is_shock_ele": cyc_is_shock_ele_i,
                    }
                )
            tot_t = t_cur_s + 1.25
            _advance_state_to(tot_t, N_DISC_CYCLES - 1)
            if sb_active_start >= 0.0:
                _close_sb(min(tot_t, sb_until_t))

            # 64-state (or 96-state with Eternal Mark) Markov chain for Sniper's Mark & Frenzy stance transitions
            # Bits (standard 64-state): (fk << 4) | (mark_bit << 3) | stance_bits (0..7)
            # With Eternal Mark (96-state): fk*24 + mark_rem*8 + stance_bits where mark_rem in {0, 1, 2}
            n_proc = len(processed_ev)
            use_eternal_mark_mc = bool(smark_has_eternal and eff_use_smark)
            bb_min_fk = 2 if eff_use_ss else 1
            p_bb_keep = 0.25 if bb_has_perpetual else 0.0
            p_ss_keep = 0.25 if ss_has_perpetual else 0.0
            if use_eternal_mark_mc:
                joint = [0.0] * 96
                for fk in range(4):
                    joint[fk * 24] = init_frenzy[fk]
            else:
                joint = [0.0] * 64
                for fk in range(4):
                    joint[fk << 4] = init_frenzy[fk]
            mark_exp_t = -1.0
            mark_active = False
            cons_by_kind = {
                "sb_hit": 0.0,
                "wc_strike_emp": 0.0,
                "wc_strike_un": 0.0,
                "wc_sand_emp": 0.0,
                "wc_sand_un": 0.0,
                "cyc_hit": 0.0,
                "cyc_wave": 0.0,
                "ss_hit": 0.0,
                "ss_disk": 0.0,
                "bb_hit": 0.0,
                "bb_expl": 0.0,
            }
            tot_mark_cons = 0.0
            tot_frenzy_refills = 0.0
            ev_mark_cons: list[float] = [0.0] * n_proc
            p_blood_out = [0.0] * N_DISC_CYCLES
            p_sand_out = [0.0] * N_DISC_CYCLES
            bb_checked = [False] * N_DISC_CYCLES

            def _do_bb(ci_idx: int) -> None:
                nonlocal joint
                if bb_checked[ci_idx]:
                    return
                bb_checked[ci_idx] = True
                if use_eternal_mark_mc:
                    nxt = [0.0] * 96
                    if not eff_use_bb:
                        p_blood_out[ci_idx] = 0.0
                        for idx, v in enumerate(joint):
                            if v:
                                fk = idx // 24
                                rem = idx % 24
                                mr = rem // 8
                                st_b = rem & 7
                                nxt[fk * 24 + mr * 8 + (st_b & ~4)] += v
                        joint = nxt
                        return
                    pb_val = 0.0
                    for idx, v in enumerate(joint):
                        if not v:
                            continue
                        fk = idx // 24
                        rem = idx % 24
                        mr = rem // 8
                        st_b = rem & 7
                        if fk >= bb_min_fk:
                            pb_val += v
                            nxt[(fk - 1) * 24 + mr * 8 + (st_b | 4)] += v * (1.0 - p_bb_keep)
                            if p_bb_keep > 0.0:
                                nxt[fk * 24 + mr * 8 + (st_b | 4)] += v * p_bb_keep
                        else:
                            nxt[fk * 24 + mr * 8 + (st_b & ~4)] += v
                    p_blood_out[ci_idx] = pb_val
                    joint = nxt
                    return
                nxt = [0.0] * 64
                if not eff_use_bb:
                    p_blood_out[ci_idx] = 0.0
                    for idx, v in enumerate(joint):
                        if v:
                            nxt[idx & ~4] += v
                    joint = nxt
                    return
                pb_val = 0.0
                for idx, v in enumerate(joint):
                    if not v:
                        continue
                    fk = idx >> 4
                    low = idx & 0b01011
                    if fk >= bb_min_fk:
                        pb_val += v
                        nxt[((fk - 1) << 4) | low | 4] += v * (1.0 - p_bb_keep)
                        if p_bb_keep > 0.0:
                            nxt[(fk << 4) | low | 4] += v * p_bb_keep
                    else:
                        nxt[(fk << 4) | low] += v
                p_blood_out[ci_idx] = pb_val
                joint = nxt

            def _consume_mark_hit(ev_idx: int, kind_key: str, p_c_val: float, req_mask: int = 0) -> None:
                nonlocal tot_mark_cons, tot_frenzy_refills, mark_active, joint
                if use_eternal_mark_mc:
                    mass = 0.0
                    for idx, v in enumerate(joint):
                        if not v:
                            continue
                        rem = idx % 24
                        mr = rem // 8
                        if mr > 0 and ((rem & 7) & req_mask) == req_mask:
                            mass += v
                    c_prob = mass * p_c_val
                    if c_prob > 1e-12:
                        cons_by_kind[kind_key] += c_prob
                        ev_mark_cons[ev_idx] = c_prob
                        keep = 1.0 - p_c_val
                        nxt_m = [0.0] * 96
                        refilled = 0.0
                        any_rem = False
                        for idx, v in enumerate(joint):
                            if not v:
                                continue
                            fk = idx // 24
                            rem = idx % 24
                            mr = rem // 8
                            st_b = rem & 7
                            if mr > 0 and (st_b & req_mask) == req_mask:
                                delta = v * p_c_val
                                stay = v * keep
                                if stay > 0.0:
                                    nxt_m[idx] += stay
                                    any_rem = True
                                dst_mr = mr - 1
                                # Priority-1 Snipers_Mark.txt:65-106,321-327 + Eternal_Mark.txt + sup_int.lua:4493,4511:
                                # Charges are granted ONLY on Mark CONSUMPTION (mr == 1 -> 0).
                                # Eternal Mark deterministically prevents first consumption (mr == 2 -> 1 grants 0 charges)!
                                dst_fk = 3 if mr == 1 else fk
                                nxt_m[dst_fk * 24 + dst_mr * 8 + st_b] += delta
                                if dst_mr > 0:
                                    any_rem = True
                                if mr == 1:
                                    refilled += delta
                            else:
                                nxt_m[idx] += v
                                if mr > 0:
                                    any_rem = True
                        joint = nxt_m
                        tot_mark_cons += refilled
                        tot_frenzy_refills += refilled
                        if not any_rem:
                            mark_active = False
                    return
                pairs = _MARK_CONSUME_PAIRS[req_mask]
                mass = 0.0
                for idx, _ in pairs:
                    mass += joint[idx]
                c_prob = mass * p_c_val
                if c_prob > 1e-12:
                    cons_by_kind[kind_key] += c_prob
                    ev_mark_cons[ev_idx] = c_prob
                    tot_mark_cons += c_prob
                    keep = 1.0 - p_c_val
                    # Source indices (bit 3 = 1) and destination indices `48 | (idx & 7)` (bit 3 = 0) are disjoint -> in-place!
                    refilled = 0.0
                    for idx, dst in pairs:
                        v = joint[idx]
                        if v:
                            delta = v * p_c_val
                            joint[idx] = v * keep
                            joint[dst] += delta
                            refilled += delta
                    tot_frenzy_refills += refilled
                    if req_mask == 0 and keep <= 1e-15:
                        mark_active = False

            # P1-6: Sniper's Mark consumption uses PoB2 second-accuracy-check effective crit probability!
            hc2_no_wb = hit_chance * crit_exp_base.effective_crit_chance
            hc2_wb = hit_chance_wb * crit_exp_base_wb.effective_crit_chance
            hc1_no_wb = (hit_chance_ws1 * crit_exp_ws1.effective_crit_chance) if use_ws1_ruin else hc2_no_wb
            hc1_wb = (hit_chance_ws1_wb * crit_exp_ws1_wb.effective_crit_chance) if use_ws1_ruin else hc2_wb

            for ev_idx, (ev_t, ev_k, ev_v, ev_ws1, ev_ci, wb_on_ev, _, _, _) in enumerate(processed_ev):
                if mark_active and ev_t > mark_exp_t + 1e-9:
                    if use_eternal_mark_mc:
                        nxt_e = [0.0] * 96
                        for idx, v in enumerate(joint):
                            if v:
                                fk = idx // 24
                                st_b = (idx % 24) & 7
                                nxt_e[fk * 24 + st_b] += v
                        joint = nxt_e
                    else:
                        for idx in _MARK_ALL_32:
                            v = joint[idx]
                            if v:
                                joint[idx & ~8] += v
                                joint[idx] = 0.0
                    mark_active = False
                if ev_k == "cost_bb":
                    _do_bb(ev_ci)
                elif ev_k == "eng_hit":
                    # Dual Greentusk Engage (`act_str.lua:EngagePlayer`): consuming Parried grants `_eng_frenzy_gain`
                    # Frenzy Charges (capped at 3) deterministically in the chronological Frenzy Markov chain!
                    if use_eternal_mark_mc:
                        nxt_eg = [0.0] * 96
                        for idx, v in enumerate(joint):
                            if v:
                                fk = idx // 24
                                rem = idx % 24
                                dst_fk = min(3, fk + _eng_frenzy_gain)
                                nxt_eg[dst_fk * 24 + rem] += v
                        joint = nxt_eg
                    else:
                        nxt_eg = [0.0] * 64
                        for idx, v in enumerate(joint):
                            if v:
                                fk = idx >> 4
                                low = idx & 0b01111
                                dst_fk = min(3, fk + _eng_frenzy_gain)
                                nxt_eg[(dst_fk << 4) | low] += v
                        joint = nxt_eg
                elif ev_k == "smark_apply":
                    if use_eternal_mark_mc:
                        nxt_a = [0.0] * 96
                        for idx, v in enumerate(joint):
                            if v:
                                fk = idx // 24
                                st_b = (idx % 24) & 7
                                nxt_a[fk * 24 + 2 * 8 + st_b] += v
                        joint = nxt_a
                    else:
                        for idx in _UNMARKED_32:
                            v = joint[idx]
                            if v:
                                joint[idx | 8] += v
                                joint[idx] = 0.0
                    mark_exp_t = ev_t + 8.0
                    mark_active = True
                elif ev_k == "ss_hit":
                    if not bb_checked[ev_ci]:
                        _do_bb(ev_ci)
                    s_bit = 1 if (ev_ci & 1) else 2
                    if use_eternal_mark_mc:
                        ps_val = 0.0
                        nxt_s = [0.0] * 96
                        for idx, v in enumerate(joint):
                            if not v:
                                continue
                            fk = idx // 24
                            rem = idx % 24
                            mr = rem // 8
                            st_b = (rem & 7) & ~s_bit
                            if fk >= 1:
                                ps_val += v
                                nxt_s[(fk - 1) * 24 + mr * 8 + (st_b | s_bit)] += v * (1.0 - p_ss_keep)
                                if p_ss_keep > 0.0:
                                    nxt_s[fk * 24 + mr * 8 + (st_b | s_bit)] += v * p_ss_keep
                            else:
                                nxt_s[fk * 24 + mr * 8 + st_b] += v
                        p_sand_out[ev_ci] = ps_val
                        joint = nxt_s
                    else:
                        s_keep = (~s_bit) & 0b01111
                        ps_val = 0.0
                        nxt_s = [0.0] * 64
                        for idx, v in enumerate(joint):
                            if not v:
                                continue
                            fk = idx >> 4
                            low = idx & s_keep
                            if fk >= 1:
                                ps_val += v
                                nxt_s[((fk - 1) << 4) | low | s_bit] += v * (1.0 - p_ss_keep)
                                if p_ss_keep > 0.0:
                                    nxt_s[(fk << 4) | low | s_bit] += v * p_ss_keep
                            else:
                                nxt_s[low] += v
                        p_sand_out[ev_ci] = ps_val
                        joint = nxt_s
                    if mark_active:
                        _consume_mark_hit(ev_idx, "ss_hit", hc2_wb if wb_on_ev else hc2_no_wb)
                elif ev_k == "cyc_hit":
                    if not bb_checked[ev_ci]:
                        _do_bb(ev_ci)
                    if mark_active:
                        _consume_mark_hit(ev_idx, "cyc_hit", hc1_wb if wb_on_ev else hc1_no_wb)
                elif ev_k == "cyc_wave":
                    if not bb_checked[ev_ci]:
                        _do_bb(ev_ci)
                    if mark_active:
                        _consume_mark_hit(ev_idx, "cyc_wave", (hc1_wb if wb_on_ev else hc1_no_wb) * 0.65, req_mask=4)
                elif ev_k == "bb_hit" or ev_k == "bb_expl":
                    if not bb_checked[ev_ci]:
                        _do_bb(ev_ci)
                    if mark_active:
                        _consume_mark_hit(ev_idx, ev_k, hc2_wb if wb_on_ev else hc2_no_wb, req_mask=4)
                elif mark_active:
                    if ev_k == "ss_disk":
                        _consume_mark_hit(
                            ev_idx,
                            "ss_disk",
                            hc2_wb if wb_on_ev else hc2_no_wb,
                            req_mask=(1 if (ev_ci & 1) else 2),
                        )
                    elif ev_k == "sb_hit":
                        _consume_mark_hit(ev_idx, "sb_hit", hc2_wb if wb_on_ev else hc2_no_wb)
                    elif ev_k == "wc_strike":
                        _consume_mark_hit(
                            ev_idx,
                            "wc_strike_emp" if ev_v > 0.5 else "wc_strike_un",
                            hc2_wb if wb_on_ev else hc2_no_wb,
                        )
                    elif ev_k == "wc_sand_emp" or ev_k == "wc_sand_un":
                        _consume_mark_hit(
                            ev_idx,
                            ev_k,
                            hc2_wb if wb_on_ev else hc2_no_wb,
                            req_mask=(1 if (ev_ci & 1) else 2),
                        )

            assert abs(sum(joint) - 1.0) < 1e-12
            assert abs(tot_mark_cons - tot_frenzy_refills) < 1e-12

            if check_fp:
                res_max_fp = max(
                    max(abs(p_blood_out[i] - p_blood_in[i]) for i in range(N_DISC_CYCLES)),
                    max(abs(p_sand_out[i] - p_sand_in[i]) for i in range(N_DISC_CYCLES)),
                )
                if res_max_fp >= 1e-6:
                    return {
                        "p_blood_out": p_blood_out,
                        "p_sand_out": p_sand_out,
                        "_res_max": res_max_fp,
                    }
            else:
                res_max_fp = -1.0

            avg_sb_dur_s = (sum(sb_durs) / len(sb_durs)) if sb_durs else 0.0
            merged = [(e[0], e[1], e[2], e[3], e[4]) for e in processed_ev]
            # Keep true single-hit damage multiplier (Rage * War Banner +25% MORE) strictly separate
            # from War Banner Accuracy hit-chance ratio so hit chance NEVER inflates single-hit Armour penetration!
            hc_wb_ratio_ws2 = hit_chance_wb / max(1e-6, hit_chance)
            hc_wb_ratio_ws1 = hit_chance_ws1_wb / max(1e-6, hit_chance_ws1)
            ev_buff_mults: list[float] = []
            ev_hc_mults: list[float] = []
            ev_hit_probs: list[float] = []
            ev_timed_inc: list[float] = []
            ev_parried_mults: list[float] = []
            # Chronological Parried debuff state (`Keywords.txt:4144-4152`, `Bases/sword.lua:44`, `ModRunes.lua:9320-9326`, `Bloodied_Blade.txt:100`):
            # - Dual Greentusk `Engage` applies `Parried` at `t_eng_hit` lasting `4.0s` (2.0s base + 2x 1.0s global Sanctuary Sword implicit).
            # - While `ev_t <= parried_until_t + 1e-9`, Attack hits take 50% more Attack Damage (`1.50`) and cannot be Evaded (`hc=1.0`).
            # - `Bloodied Blade` on WS2 (without Main-Hand Greentusk) has `consume parried on hit [1]` -> consumes & removes `Parried`!
            parried_until_t = -1.0
            last_eng_hit_t = -1e9
            wc_parried_casts = 0
            parried_atk_hits = 0
            tot_non_eng_atk_hits = 0
            parried_consumed_by_bb = 0
            wc_arrival_after_ws2_s: list[float] = []
            aa_boss_cd_until = -1e9
            aa_boss_buff_exp = -1e9
            aa_boss_procs = 0
            aa_boss_consumed = 0
            aa_boss_blocked_cond = 0
            aa_boss_expired = 0
            fr_dmg_ws2 = tst["frenzy_dmg_8s"]
            fr_dmg_ws1 = tst_ws1["frenzy_dmg_8s"] if use_ws1_ruin else fr_dmg_ws2
            wc_dmg_ws2 = tst.get("dmg_per_recent_warcry", 0.0)
            wc_dmg_ws1 = tst_ws1.get("dmg_per_recent_warcry", 0.0) if use_ws1_ruin else wc_dmg_ws2
            cw_dmg_ws2 = tst.get("inc_dmg_crit_8s", 0.0)
            cw_dmg_ws1 = tst_ws1.get("inc_dmg_crit_8s", 0.0) if use_ws1_ruin else cw_dmg_ws2
            # Causal 8.0s rolling player-crit probability queue (Crashing Wave 34168) & 4.0s hit-recently queue
            # (ev_hit_recently). Strictly 0.0 before Hit 1; strictly 0.0 crit under Resolute Technique / 0% crit.
            hc2_wc_no_wb = (
                hit_chance * _crit_exp(p_crit * wc_crit_chance_more, hit_chance, cdb_base).effective_crit_chance
                if abs(wc_crit_chance_more - 1.0) > 1e-9
                else hc2_no_wb
            )
            hc2_wc_wb = (
                hit_chance_wb * _crit_exp(p_crit * wc_crit_chance_more, hit_chance_wb, cdb_base).effective_crit_chance
                if abs(wc_crit_chance_more - 1.0) > 1e-9
                else hc2_wb
            )
            hc2_sb_no_wb = (
                hit_chance * _crit_exp(p_crit * sb_crit_chance_more, hit_chance, cdb_base).effective_crit_chance
                if abs(sb_crit_chance_more - 1.0) > 1e-9
                else hc2_no_wb
            )
            hc2_sb_wb = (
                hit_chance_wb * _crit_exp(p_crit * sb_crit_chance_more, hit_chance_wb, cdb_base).effective_crit_chance
                if abs(sb_crit_chance_more - 1.0) > 1e-9
                else hc2_wb
            )
            crit_8s_q: deque[tuple[float, float]] = deque()
            hit_4s_q: deque[tuple[float, float]] = deque()
            sum_fr_8s = 0.0
            sum_rec_wc = 0
            sum_crit_8s = 0.0
            sum_hit_4s = 0.0
            n_hit_ev_crit = 0
            first_hit_crit_8s_prob = 0.0
            for ev_t, ev_k, ev_v, ws1_e, _, wb_on_e, rv_e, fr_lim, ic_lim in processed_ev:
                while crit_8s_q and crit_8s_q[0][0] <= ev_t + 1e-9:
                    crit_8s_q.popleft()
                while hit_4s_q and hit_4s_q[0][0] <= ev_t + 1e-9:
                    hit_4s_q.popleft()
                hc_rat = (hc_wb_ratio_ws1 if (ws1_e and use_ws1_ruin) else hc_wb_ratio_ws2) if wb_on_e else 1.0
                hit_p_e = (
                    (hit_chance_ws1_wb if wb_on_e else hit_chance_ws1)
                    if (ws1_e and use_ws1_ruin)
                    else (hit_chance_wb if wb_on_e else hit_chance)
                )
                wb_m_e = (
                    (1.25 * (crit_wb_ratio_ws1 if (ws1_e and use_ws1_ruin) else crit_wb_ratio_ws2)) if wb_on_e else 1.0
                )
                rg_m_e = 1.0 + _MATH_FLOOR(rv_e * rage_eff) * 0.01
                parry_m_e = 1.0
                if _ws3_greentusk_active:
                    if ev_k == "eng_hit":
                        parried_until_t = ev_t + _GREENTUSK_PARRIED_DUR_S
                        last_eng_hit_t = ev_t
                        if _eng_has_ancestral_adv:
                            if aa_boss_buff_exp > 0.0 and ev_t > aa_boss_buff_exp + 1e-9:
                                aa_boss_expired += 1
                                aa_boss_buff_exp = -1e9
                            if ev_t >= aa_boss_cd_until - 1e-9:
                                aa_boss_procs += 1
                                aa_boss_cd_until = ev_t + 2.0
                                aa_boss_buff_exp = ev_t + 8.0
                    elif ev_k in _BOSS_PLAYER_HIT_KINDS:
                        tot_non_eng_atk_hits += 1
                        if ev_t <= parried_until_t + 1e-9:
                            parry_m_e = 1.50
                            parried_atk_hits += 1
                            # `Keywords.txt:4147`: Parried targets cannot Evade Attacks -> 100% hit chance
                            hit_p_e = 1.0
                            hc_rat = 1.0 / max(1e-6, hit_chance_ws1 if (ws1_e and use_ws1_ruin) else hit_chance)
                            if ev_k == "wc_strike":
                                wc_parried_casts += 1
                            elif ev_k == "bb_hit":
                                # `Bloodied_Blade.txt:100`: `consume parried on hit [1]` removes Parried on WS2!
                                parried_until_t = -1.0
                                parried_consumed_by_bb += 1
                        if ev_k == "wc_strike":
                            if last_eng_hit_t > -1e8:
                                wc_arrival_after_ws2_s.append(ev_t - (last_eng_hit_t + _ws3_swap_s))
                            if _eng_has_ancestral_adv and aa_boss_buff_exp > 0.0:
                                if ev_t <= aa_boss_buff_exp + 1e-9:
                                    if wc_has_combo_finisher:
                                        aa_boss_blocked_cond += 1
                                    else:
                                        aa_boss_consumed += 1
                                else:
                                    aa_boss_expired += 1
                                aa_boss_buff_exp = -1e9
                ev_parried_mults.append(parry_m_e)
                ev_buff_mults.append(wb_m_e * rg_m_e)
                ev_hc_mults.append(hc_rat)
                ev_hit_probs.append(max(0.0, min(1.0, float(hit_p_e))))
                fr_8s_e = _frenzy_8s_prob_at(ev_t, fr_lim)
                rec_wc_e = _recent_warcry_count_at(ev_t, ic_lim)
                sum_fr_8s += fr_8s_e
                sum_rec_wc += rec_wc_e
                if rt_active or not crit_8s_q:
                    p_crit_8s_e = 0.0
                elif crit_8s_q[-1][1] <= 0.0:
                    p_crit_8s_e = 1.0
                else:
                    q_nc_tot = 1.0
                    for _, q_i in crit_8s_q:
                        q_nc_tot *= q_i
                    p_crit_8s_e = max(0.0, min(1.0, 1.0 - q_nc_tot))
                if not hit_4s_q:
                    p_hit_4s_e = 0.0
                elif hit_4s_q[-1][1] <= 0.0:
                    p_hit_4s_e = 1.0
                else:
                    q_nh_tot = 1.0
                    for _, q_i in hit_4s_q:
                        q_nh_tot *= q_i
                    p_hit_4s_e = max(0.0, min(1.0, 1.0 - q_nh_tot))
                if ws1_e and use_ws1_ruin:
                    t_inc_e = fr_dmg_ws1 * fr_8s_e + wc_dmg_ws1 * float(rec_wc_e)
                    if cw_dmg_ws1 > 0.0:
                        t_inc_e += cw_dmg_ws1 * p_crit_8s_e
                else:
                    t_inc_e = fr_dmg_ws2 * fr_8s_e + wc_dmg_ws2 * float(rec_wc_e)
                    if cw_dmg_ws2 > 0.0:
                        t_inc_e += cw_dmg_ws2 * p_crit_8s_e
                ev_timed_inc.append(t_inc_e)
                if ev_k in _BOSS_PLAYER_HIT_KINDS:
                    if n_hit_ev_crit == 0:
                        first_hit_crit_8s_prob = p_crit_8s_e
                    sum_crit_8s += p_crit_8s_e
                    sum_hit_4s += p_hit_4s_e
                    n_hit_ev_crit += 1
                    ev_w_h = max(0.0, min(1.0, float(ev_v))) if ev_k in _WEIGHTED_BOSS_HIT_KINDS else 1.0
                    p_h_land = max(0.0, min(1.0, ev_w_h * float(hit_p_e)))
                    if p_h_land > 0.0:
                        q_h = 0.0 if p_h_land >= 1.0 - 1e-12 else (1.0 - p_h_land)
                        ex_h = ev_t + 4.0
                        if hit_4s_q and abs(hit_4s_q[-1][0] - ex_h) <= 1e-12:
                            hit_4s_q[-1] = (ex_h, hit_4s_q[-1][1] * q_h)
                        else:
                            hit_4s_q.append((ex_h, q_h))
                    if not rt_active:
                        if ev_k in ("wc_strike", "wc_sand_emp", "wc_sand_un"):
                            p_c_base = hc2_wc_wb if wb_on_e else hc2_wc_no_wb
                        elif ev_k == "sb_hit":
                            p_c_base = hc2_sb_wb if wb_on_e else hc2_sb_no_wb
                        elif ws1_e and use_ws1_ruin:
                            p_c_base = hc1_wb if wb_on_e else hc1_no_wb
                        else:
                            p_c_base = hc2_wb if wb_on_e else hc2_no_wb
                        p_c_ev = max(0.0, min(1.0, ev_w_h * p_c_base))
                        if p_c_ev > 0.0:
                            q_c = 0.0 if p_c_ev >= 1.0 - 1e-12 else (1.0 - p_c_ev)
                            ex_c = ev_t + 8.0
                            if crit_8s_q and abs(crit_8s_q[-1][0] - ex_c) <= 1e-12:
                                crit_8s_q[-1] = (ex_c, crit_8s_q[-1][1] * q_c)
                            else:
                                crit_8s_q.append((ex_c, q_c))

            moving_time_s = sum(cr["wt"] for cr in cyc_recs)
            return {
                "all_events": merged,
                "ev_buff_mults": ev_buff_mults,
                "ev_hc_mults": ev_hc_mults,
                "ev_hit_probs": ev_hit_probs,
                "ev_timed_inc": ev_timed_inc,
                "ev_parried_mults": ev_parried_mults if _ws3_greentusk_active else [],
                "cycle_records": cyc_recs,
                "tot_t": tot_t,
                "wc_casts": wc_c,
                "cyc_weaves": N_DISC_CYCLES,
                "bb_casts": bb_c,
                "ss_casts": ss_c,
                "icry_casts": icry_c,
                "smark_casts": smark_c,
                "squire_icry_casts": squire_icry_c,
                "squire_smark_casts": squire_smark_c,
                "sb_casts": sb_c,
                "wb_casts": len(wb_cast_windows),
                "bc_casts": bc_c,
                "eng_casts": eng_c,
                "ws3_diag": {
                    "eng_casts": eng_c,
                    "ws3_swaps": ws3_swaps,
                    "ws3_swap_times": ws3_swap_times,
                    "ws3_rage_clamped": ws3_rage_clamped,
                    "wc_parried_casts": wc_parried_casts,
                    "wc_total_casts": wc_c,
                    "parried_atk_hits": parried_atk_hits,
                    "tot_non_eng_atk_hits": tot_non_eng_atk_hits,
                    "parried_consumed_by_bb": parried_consumed_by_bb,
                    "mean_wc_arrival_after_ws2_s": round(sum(wc_arrival_after_ws2_s) / len(wc_arrival_after_ws2_s), 3)
                    if wc_arrival_after_ws2_s
                    else 0.0,
                    "min_wc_arrival_after_ws2_s": round(min(wc_arrival_after_ws2_s), 3)
                    if wc_arrival_after_ws2_s
                    else 0.0,
                    "max_wc_arrival_after_ws2_s": round(max(wc_arrival_after_ws2_s), 3)
                    if wc_arrival_after_ws2_s
                    else 0.0,
                    "aa_boss_procs": aa_boss_procs,
                    "aa_boss_consumed": aa_boss_consumed,
                    "aa_boss_blocked_cond": aa_boss_blocked_cond,
                    "aa_boss_expired": aa_boss_expired,
                },
                "bc_ground_windows": bc_ground_windows,
                "cyc_ele_frac": sum(1 for cr in cyc_recs if cr.get("cyc_is_shock_ele")) / max(1, len(cyc_recs)),
                "first_sb_t": first_sb,
                "avg_sb_dur_s": avg_sb_dur_s,
                "wb_windows": wb_windows,
                "cons_by_kind": cons_by_kind,
                "tot_mark_cons": tot_mark_cons,
                "ev_mark_cons": ev_mark_cons,
                "p_blood_out": p_blood_out,
                "p_sand_out": p_sand_out,
                "_res_max": res_max_fp,
                "avg_rage": rage_area / max(0.01, tot_t),
                "drain_trace": drain_trace,
                "moving_uptime_frac": min(1.0, moving_time_s / max(0.01, tot_t)),
                "combo_ready_frac": combo_ready_cycles / max(1, N_DISC_CYCLES),
                "combo_avg_stacks": sum(combo_stacks_at_wc) / max(1, len(combo_stacks_at_wc)),
                "avg_frenzy_8s_uptime": sum_fr_8s / max(1, n_proc),
                "avg_recent_warcries": sum_rec_wc / max(1, n_proc),
                "avg_crit_8s_uptime": sum_crit_8s / max(1, n_hit_ev_crit),
                "first_hit_crit_8s_prob": first_hit_crit_8s_prob,
                "avg_hit_4s_uptime": sum_hit_4s / max(1, n_hit_ev_crit),
                "rf2_hg_diag": {
                    "wc_rf2_activated": wc_rf2_activated,
                    "wc_rf2_failed_gate": wc_rf2_failed_gate,
                    "wc_rf2_spent_casts": wc_rf2_spent_casts,
                    "sb_rf2_activated": sb_rf2_activated,
                    "sb_rf2_failed_gate": sb_rf2_failed_gate,
                    "sb_rf2_spent_casts": sb_rf2_spent_casts,
                    "cyc_rf2_activated": cyc_rf2_activated,
                    "cyc_rf2_failed_gate": cyc_rf2_failed_gate,
                    "cyc_rf2_spent_casts": cyc_rf2_spent_casts,
                    "cyc_ac_boosted_weaves": cyc_ac_boosted_weaves,
                    "wc_hg_blocked_cycles": wc_hg_blocked_cycles,
                    "sb_hg_blocked_checks": sb_hg_blocked_checks,
                    "hg_cd_s": round(hg_cd_s, 3),
                    "rageforged_no_skip": rageforged_no_skip,
                    "hourglass_post_expiry_cd": hourglass_post_expiry_cd,
                },
                "zerphi_diag": {
                    "wc_has_zerphi": wc_has_zerphi,
                    "sb_has_zerphi": sb_has_zerphi,
                    "cyc_has_zerphi": cyc_has_zerphi,
                    "icry_has_zerphi": icry_has_zerphi,
                    "wc_zerphi_casts": wc_c if wc_has_zerphi else 0,
                    "wc_zerphi_blocked_cycles": wc_zerphi_blocked_cycles,
                    "wc_zerphi_opener_extra_wait_s": round(wc_zerphi_extra_waits[0], 3)
                    if wc_zerphi_extra_waits
                    else 0.0,
                    "wc_zerphi_mean_extra_wait_s": round(
                        sum(wc_zerphi_extra_waits) / max(1, len(wc_zerphi_extra_waits)), 3
                    )
                    if wc_zerphi_extra_waits
                    else 0.0,
                    "wc_zerphi_mean_other_life_per_cycle": round(
                        sum(wc_zerphi_other_life_per_cyc) / max(1, len(wc_zerphi_other_life_per_cyc)), 1
                    )
                    if wc_zerphi_other_life_per_cyc
                    else 0.0,
                    "wc_zerphi_lockout_blocked_life": round(wc_zerphi_lockout_blocked_life, 1),
                    "wc_linger_lockout_s": round(wc_linger_lockout_s, 3),
                    "cyc_zerphi_chan_s_tot": round(cyc_zerphi_chan_s_tot, 6),
                    "cyc_zerphi_life_tot": round(cyc_zerphi_life_tot, 4),
                    "cyc_life_s": round(cyc_life_s, 4),
                    "cyc_zerphi_blocked_cycles": cyc_zerphi_blocked_cycles,
                    "icry_zerphi_blocked_cycles": icry_zerphi_blocked_cycles,
                    "sb_glory_req": sb_glory_req,
                },
                "meginord_diag": {
                    "any_meginord_boss": any_meginord_boss,
                    "wc_has_meginord": wc_has_meginord,
                    "bb_has_meginord": bb_has_meginord,
                    "rd_has_meginord": rd_has_meginord,
                    "boss_rd_sunder_enabled": _boss_rd_sunder_enabled,
                    "rd_meg_casts": rd_meg_casts,
                    "rd_meg_blocked_checks": rd_meg_blocked_checks,
                    "wc_meg_blocked_cycles": wc_meg_blocked_cycles,
                    "wc_meg_lockout_blocked_hits": wc_meg_lockout_blocked_hits,
                    "bb_meg_blocked_cycles": bb_meg_blocked_cycles,
                    "cyc_meg_blocked_cycles": cyc_meg_blocked_cycles,
                },
                "vampirism_diag": {
                    "wc_has_vampirism": wc_has_vampirism,
                    "wc_vamp_boosted_casts": wc_vamp_boosted_casts,
                    "wc_vamp_total_casts": wc_vamp_total_casts,
                    "wc_vamp_uptime": round(wc_vamp_boosted_casts / max(1, wc_vamp_total_casts), 4)
                    if wc_has_vampirism
                    else 0.0,
                },
                "echoing_cry_diag": {
                    "icry_has_echoing_cry": icry_has_echoing_cry,
                    "icry_casts": icry_c,
                    "icry_echo_total_echoes": icry_echo_total_echoes,
                    "icry_echo_blocked_cycles": icry_echo_blocked_cycles,
                },
            }

        def _solve_fp(
            init_fr: list[float],
            pb_init: list[float] | None = None,
            ps_init: list[float] | None = None,
        ) -> tuple[dict, float]:
            pb_g = list(pb_init) if pb_init is not None else [0.0] * N_DISC_CYCLES
            ps_g = (
                list(ps_init)
                if ps_init is not None
                else ([1.0] * N_DISC_CYCLES if bp.use_sand_scour else [0.0] * N_DISC_CYCLES)
            )
            tr_cur: dict = {}
            res_max = 1.0
            for fp_it in range(18):
                is_last = fp_it == 17
                tr_cur = _build_and_trace_stream(pb_g, ps_g, init_fr, check_fp=not is_last)
                pb_n, ps_n = tr_cur["p_blood_out"], tr_cur["p_sand_out"]
                res_max = (
                    tr_cur["_res_max"]
                    if not is_last
                    else max(
                        max(abs(pb_n[i] - pb_g[i]) for i in range(N_DISC_CYCLES)),
                        max(abs(ps_n[i] - ps_g[i]) for i in range(N_DISC_CYCLES)),
                    )
                )
                pb_g, ps_g = pb_n, ps_n
                if res_max < 1e-6:
                    break
            return tr_cur, res_max

        if "tr" in _wc_stream_cache:
            tr = _wc_stream_cache["tr"]  # type: ignore[assignment]
            fp_residual = _wc_stream_cache["fp_residual"]  # type: ignore[assignment]
            tr_zero = _wc_stream_cache["tr_zero"]  # type: ignore[assignment]
            tr_worst_bb = _wc_stream_cache["tr_worst_bb"]  # type: ignore[assignment]
        else:
            # Strictly causal 0-Frenzy cold opener (`[1.0, 0.0, 0.0, 0.0]`): NEVER start a lone boss with a free Frenzy Charge!
            tr, fp_residual = _solve_fp([1.0, 0.0, 0.0, 0.0])
            tr_zero = tr
            tr_worst_bb = (
                _build_and_trace_stream(
                    ([1.0] * N_DISC_CYCLES if bp.use_bloodied_blade else [0.0] * N_DISC_CYCLES),
                    ([1.0] * N_DISC_CYCLES if bp.use_sand_scour else [0.0] * N_DISC_CYCLES),
                    [0.0, 0.0, 0.0, 1.0],
                )
                if is_maa_early_real
                else tr
            )
            _wc_stream_cache["tr"] = tr
            _wc_stream_cache["fp_residual"] = fp_residual
            _wc_stream_cache["tr_zero"] = tr_zero
            _wc_stream_cache["tr_worst_bb"] = tr_worst_bb

        all_events = tr["all_events"]
        ev_buff_mults = tr["ev_buff_mults"]
        ev_hc_mults = tr["ev_hc_mults"]
        ev_hit_probs = tr["ev_hit_probs"]
        ev_timed_inc = tr["ev_timed_inc"]
        ev_parried_mults = tr.get("ev_parried_mults") or []
        _has_parried_boss = bool(ev_parried_mults)
        cycle_records = tr["cycle_records"]
        tot_sched_t = tr["tot_t"]
        ev_mark_cons = tr["ev_mark_cons"]
        avg_rg_full = tr["avg_rage"]
        has_timed_inc = any(abs(x) > 1e-9 for x in ev_timed_inc)

        # Priority-1 Cradle of Blood (`Cradle_of_Blood.txt:30-50`, `Keywords.txt:5678-5685`, `Misc.lua:230`):
        # Only skills with an UPFRONT Life cost generate charges (`act_str.lua:23720`: Cyclone has 0 upfront cost!).
        # Inject `bloodwell_extra_phys_pct` ADDITIVELY into `Gain as Extra Physical` inside `eval_damage_hit`.
        _bw_boss_upfront_life_s = 0.0
        _bw_boss_charges_10s = 0.0
        _bw_boss_extra_phys_pct = 0.0
        if bp.use_cradle_of_blood and (has_blood_magic or mana_to_life_split_frac > 0.0):
            _tot_upfront_boss_life = (
                wc_life_cost * float(tr.get("wc_casts", 0))
                + icry_life_cost * float(tr.get("icry_casts", 0))
                + smark_life_cost * float(tr.get("smark_casts", 0))
                + bb_life_cost * float(tr.get("bb_casts", 0))
                + ss_life_cost * float(tr.get("ss_casts", 0))
                + sb_life_cost * float(tr.get("sb_casts", 0))
                + bc_life_cost * float(tr.get("bc_casts", 0))
                + _eng_life_cost * float(tr.get("eng_casts", 0))
            )
            _bw_boss_upfront_life_s = _tot_upfront_boss_life / max(1.0, float(tot_sched_t))
            _bw_boss_life_pct_10s = (_bw_boss_upfront_life_s * CRADLE_DURATION_S / max(1.0, max_life)) * 100.0
            _bw_boss_charges_10s = min(CRADLE_MAX_CHARGES, _bw_boss_life_pct_10s * CRADLE_CHARGES_PER_LIFE_PCT)
            _bw_boss_extra_phys_pct = float(math.floor(_bw_boss_charges_10s / 10.0))

        # Priority-1 Blazing Critical (`sup_int.lua:SupportBlazingCriticalPlayer`):
        # "Attacks Gain 15% of Damage as Fire Damage for 5 seconds on Critically Hitting with Supported Skills."
        # Compute exact causal 5.0s rolling crit-window uptime over `all_events` (0% before Hit 1, 0% under RT!).
        _any_blazing_boss = bool(
            wc_has_blazing_crit
            or cyc_has_blazing_crit
            or bb_has_blazing_crit
            or ss_has_blazing_crit
            or sb_has_blazing_crit
            or (rd_has_blazing_crit and _boss_rd_sunder_enabled)
        )
        _blazing_boss_uptime = 0.0
        if _any_blazing_boss and (not rt_active) and (is_inev or p_crit > 1e-6):
            _bc_src_kinds: set[str] = set()
            if cyc_has_blazing_crit:
                _bc_src_kinds.update(("cyc_hit", "cyc_wave"))
            if wc_has_blazing_crit:
                _bc_src_kinds.update(("wc_strike", "wc_sand_emp", "wc_sand_un"))
            if ss_has_blazing_crit:
                _bc_src_kinds.update(("ss_hit", "ss_disk"))
            if bb_has_blazing_crit:
                _bc_src_kinds.update(("bb_hit", "bb_expl"))
            if sb_has_blazing_crit:
                _bc_src_kinds.add("sb_hit")
            if rd_has_blazing_crit and _boss_rd_sunder_enabled:
                _bc_src_kinds.add("rd_hit")
            _bc_all_hit_kinds = frozenset(
                {
                    "wc_strike",
                    "wc_sand_emp",
                    "wc_sand_un",
                    "cyc_hit",
                    "cyc_wave",
                    "ss_hit",
                    "ss_disk",
                    "bb_hit",
                    "bb_expl",
                    "sb_hit",
                    "rd_hit",
                    "eng_hit",
                }
            )
            # Priority-1 (`Keywords.txt:5660`, `Hinekoras_Sight.txt:52-55`): use effective crit chance
            # including Hinekora's Sight `Inevitable Critical Hits` (effective crit = 1.0 per landed hit!).
            _bc_eff_cc_base = float(crit_exp_base.effective_crit_chance)
            _bc_eff_cc_ws1 = float(crit_exp_ws1.effective_crit_chance) if use_ws1_ruin else _bc_eff_cc_base
            _bc_eff_cc_wc = (
                float(_crit_exp(p_crit * wc_crit_chance_more, hit_chance, cdb_base).effective_crit_chance)
                if abs(wc_crit_chance_more - 1.0) > 1e-9
                else _bc_eff_cc_base
            )
            _bc_eff_cc_sb = (
                float(_crit_exp(p_crit * sb_crit_chance_more, hit_chance, cdb_base).effective_crit_chance)
                if abs(sb_crit_chance_more - 1.0) > 1e-9
                else _bc_eff_cc_base
            )
            _bc_q: deque[tuple[float, float]] = deque()
            ev_bc_probs: list[float] = [0.0] * len(all_events)
            _bc_sum_p = 0.0
            _bc_n_hits = 0
            _bc_first_hit_p = 0.0
            _bc_first_hit_seen = False
            for _idx_bc, (_ev_t_b, _ev_k_b, _, _ev_ws1_b, _ev_ci_b) in enumerate(all_events):
                while _bc_q and _bc_q[0][0] <= _ev_t_b + 1e-9:
                    _bc_q.popleft()
                if _ev_k_b in _bc_all_hit_kinds:
                    if not _bc_q:
                        _p_bc_now = 0.0
                    else:
                        _q_nc_b = 1.0
                        for _, _q_i_b in _bc_q:
                            _q_nc_b *= _q_i_b
                        _p_bc_now = max(0.0, min(1.0, 1.0 - _q_nc_b))
                    ev_bc_probs[_idx_bc] = _p_bc_now
                    if not _bc_first_hit_seen:
                        _bc_first_hit_p = _p_bc_now
                        _bc_first_hit_seen = True
                    _bc_sum_p += _p_bc_now
                    _bc_n_hits += 1
                if _ev_k_b in _bc_src_kinds:
                    # Weight each triggering crit strictly by its real event execution probability `p_exec`
                    # (Blood Stance probability for Bloodied Blade, Sand Stance probability for Sand Scour)!
                    if _ev_k_b in ("bb_hit", "bb_expl"):
                        _p_exec_bc = float(cycle_records[_ev_ci_b]["p_blood"])
                    elif _ev_k_b in ("ss_hit", "ss_disk"):
                        _p_exec_bc = float(cycle_records[_ev_ci_b]["p_sand"])
                    else:
                        _p_exec_bc = 1.0
                    _eff_cc_ev = (
                        _bc_eff_cc_wc
                        if _ev_k_b.startswith("wc_")
                        else (
                            _bc_eff_cc_sb
                            if _ev_k_b == "sb_hit"
                            else (_bc_eff_cc_ws1 if (_ev_ws1_b and use_ws1_ruin) else _bc_eff_cc_base)
                        )
                    )
                    _p_src_c = max(0.0, min(1.0, _p_exec_bc * float(ev_hit_probs[_idx_bc]) * _eff_cc_ev))
                    if _p_src_c > 1e-12:
                        _bc_q.append((_ev_t_b + 5.0, max(0.0, 1.0 - min(1.0, _p_src_c))))
            if _bc_n_hits > 0:
                _blazing_boss_uptime = _bc_sum_p / float(_bc_n_hits)
        else:
            ev_bc_probs = []
            _bc_first_hit_p = 0.0
        _blazing_boss_extra_fire_pct = 15.0 * _blazing_boss_uptime

        def _build_phase_unit_hits(
            enemy_low_life: bool,
            enemy_bleed_frac: float,
            extra_inc_val: float = 0.0,
            blazing_fire_pct: float = 0.0,
        ) -> dict:
            _cf_map: dict[str, float] = {}

            def _eh(*a, _cf_key: str = "", **kw):
                kw.setdefault("boss_chaos", boss_chaos)
                kw.setdefault("extra_inc_dmg", extra_inc_val)
                kw.setdefault("fully_broken_armour", bp.enemy_fully_broken_armour)
                if _bw_boss_extra_phys_pct > 0.0:
                    kw.setdefault("bloodwell_extra_phys_pct", _bw_boss_extra_phys_pct)
                if blazing_fire_pct > 1e-9:
                    kw["extra_fire_bonus"] = float(kw.get("extra_fire_bonus", 0.0)) + blazing_fire_pct
                kw["defer_armour"] = True
                res_eh = eval_damage_hit(*a, **kw)
                if cold_leech_enabled and _cf_key:
                    _cf_map[_cf_key] = _last_eval_cold_frac[0]
                return res_eh

            wc_ll_more = 1.50 if (wc_has_execute and enemy_low_life) else 1.0
            sb_ll_more = 1.50 if (sb_has_execute and enemy_low_life) else 1.0

            def _wc_base(is_emp: bool, heft_on: bool = wc_has_heft):
                # Ordinary 20Q Worldcutter = 4.0x max stage (NOT 5.0x!)
                # Weapon Mastery: Determination (46444) grants Vampiric Boost (30% more Phys) once per 6s on Strikes!
                det_phys_m = 1.15 if eff_det_vampiric else 1.0  # ~50% of WC casts (~3-4s cadence vs 6s ICD)
                st_tot, st_p, st_pre = _eh(
                    WC_FULL[wc_lv]["strike_pct"] * wc_stage_mult,
                    wc_sup_no_combo * wc_ll_more,
                    boss_armour,
                    boss_ele,
                    use_rakiata=(uses_rakiata_wc and is_emp),
                    is_empowered=is_emp,
                    added_bp_phys=added_bp,
                    is_boss=True,
                    extra_phys_bonus=atalui_ex_p + wc_extra_phys_sup,
                    phys_more_mult=wc_phys_more * det_phys_m,
                    ele_more_mult=wc_ele_more,
                    heft_max_phys=heft_on,
                    return_pre_mit_phys=True,
                    enemy_low_life=enemy_low_life,
                    enemy_bleeding_frac=enemy_bleed_frac,
                    is_channelling=True,
                    extra_fire_bonus=wc_extra_fire_sup,
                    cold_light_more_mult=wc_cold_light_more,
                    no_ele_chaos=wc_no_ele_chaos,
                    extra_inc_cdb=wc_extra_inc_cdb,
                    crit_chance_more_mult=wc_crit_chance_more,
                    _cf_key=("wc_st_e" if is_emp else "wc_st_u") if heft_on == wc_has_heft else "",
                )
                sn_tot, sn_p, sn_pre = _eh(
                    WC_FULL[wc_lv]["sand_pct"] * wc_stage_mult,
                    wc_sup_no_combo * wc_ll_more * wc_sand_cov_m,
                    boss_armour,
                    boss_ele,
                    use_rakiata=(uses_rakiata_wc and is_emp),
                    is_empowered=is_emp,
                    added_bp_phys=added_bp,
                    is_boss=True,
                    extra_phys_bonus=atalui_ex_p + wc_extra_phys_sup,
                    phys_more_mult=wc_phys_more,
                    ele_more_mult=wc_ele_more,
                    heft_max_phys=heft_on,
                    return_pre_mit_phys=True,
                    enemy_low_life=enemy_low_life,
                    enemy_bleeding_frac=enemy_bleed_frac,
                    is_channelling=True,
                    extra_fire_bonus=wc_extra_fire_sup,
                    cold_light_more_mult=wc_cold_light_more,
                    no_ele_chaos=wc_no_ele_chaos,
                    extra_inc_cdb=wc_extra_inc_cdb,
                    crit_chance_more_mult=wc_crit_chance_more,
                )
                return (st_tot, st_p, st_pre), (sn_tot, sn_p, sn_pre)

            wc_st_e, wc_sn_e = _wc_base(True)
            wc_st_u, wc_sn_u = _wc_base(False)
            wc_st_e_nh = wc_st_u_nh = wc_sn_e_nh = wc_sn_u_nh = (0.0, 0.0, 0.0)
            if is_maa_early_real and (not enemy_low_life) and enemy_bleed_frac <= 0.0 and extra_inc_val == 0.0:
                wc_st_e_nh, wc_sn_e_nh = _wc_base(True, heft_on=False)
                wc_st_u_nh, wc_sn_u_nh = _wc_base(False, heft_on=False)

            ss_u = _eh(
                SAND_SCOUR_ATK_PCT[ss_eff_lv],
                ss_sup_more,
                boss_armour,
                boss_ele,
                False,
                False,
                added_bp_phys=ss_added_bp,
                is_boss=True,
                **ss_hit_mods,
                heft_max_phys=ss_has_heft,
                return_pre_mit_phys=True,
                enemy_low_life=enemy_low_life,
                enemy_bleeding_frac=enemy_bleed_frac,
            )
            ss_e = _eh(
                SAND_SCOUR_ATK_PCT[ss_eff_lv],
                ss_sup_more,
                boss_armour,
                boss_ele,
                False,
                True,
                added_bp_phys=ss_added_bp,
                is_boss=True,
                **ss_hit_mods,
                heft_max_phys=ss_has_heft,
                return_pre_mit_phys=True,
                enemy_low_life=enemy_low_life,
                enemy_bleeding_frac=enemy_bleed_frac,
            )
            ssd_u = _eh(
                SAND_SCOUR_DISK_PCT[ss_eff_lv],
                ss_sup_more,
                boss_armour,
                boss_ele,
                False,
                False,
                added_bp_phys=ss_added_bp,
                is_boss=True,
                **ss_hit_mods,
                heft_max_phys=ss_has_heft,
                return_pre_mit_phys=True,
                enemy_low_life=enemy_low_life,
                enemy_bleeding_frac=enemy_bleed_frac,
            )
            ssd_e = _eh(
                SAND_SCOUR_DISK_PCT[ss_eff_lv],
                ss_sup_more,
                boss_armour,
                boss_ele,
                False,
                True,
                added_bp_phys=ss_added_bp,
                is_boss=True,
                **ss_hit_mods,
                heft_max_phys=ss_has_heft,
                return_pre_mit_phys=True,
                enemy_low_life=enemy_low_life,
                enemy_bleeding_frac=enemy_bleed_frac,
            )
            if bp.stance_mode == "sand_wc_blood_cyc":
                bbs_u = _eh(
                    BLOODIED_BLADE_STRIKE_PCT[bb_eff_lv],
                    bb_sup_more,
                    boss_armour,
                    boss_ele,
                    False,
                    False,
                    added_bp_phys=bb_added_bp,
                    is_boss=True,
                    **bb_hit_mods,
                    heft_max_phys=bb_has_heft,
                    return_pre_mit_phys=True,
                    enemy_low_life=enemy_low_life,
                    enemy_bleeding_frac=enemy_bleed_frac,
                )
                bbs_e = _eh(
                    BLOODIED_BLADE_STRIKE_PCT[bb_eff_lv],
                    bb_sup_more,
                    boss_armour,
                    boss_ele,
                    False,
                    True,
                    added_bp_phys=bb_added_bp,
                    is_boss=True,
                    **bb_hit_mods,
                    heft_max_phys=bb_has_heft,
                    return_pre_mit_phys=True,
                    enemy_low_life=enemy_low_life,
                    enemy_bleeding_frac=enemy_bleed_frac,
                )
                bbe_u = _eh(
                    BLOODIED_BLADE_EXPL_PCT[bb_eff_lv],
                    bb_sup_more,
                    boss_armour,
                    boss_ele,
                    False,
                    False,
                    added_bp_phys=bb_added_bp,
                    is_boss=True,
                    **bb_hit_mods,
                    heft_max_phys=bb_has_heft,
                    return_pre_mit_phys=True,
                    enemy_low_life=enemy_low_life,
                    enemy_bleeding_frac=enemy_bleed_frac,
                )
                bbe_e = _eh(
                    BLOODIED_BLADE_EXPL_PCT[bb_eff_lv],
                    bb_sup_more,
                    boss_armour,
                    boss_ele,
                    False,
                    True,
                    added_bp_phys=bb_added_bp,
                    is_boss=True,
                    **bb_hit_mods,
                    heft_max_phys=bb_has_heft,
                    return_pre_mit_phys=True,
                    enemy_low_life=enemy_low_life,
                    enemy_bleeding_frac=enemy_bleed_frac,
                )
            else:
                bbs_u = bbs_e = bbe_u = bbe_e = (0.0, 0.0, 0.0)

            def _cyc_eh_hand(
                is_emp: bool, *, is_el: bool = False, hand: Mapping[str, float] | None = None, cf_k: str = ""
            ):
                return _eh(
                    CYC_FULL[cyc_lv]["cyc_pct"],
                    cyc_boss_vorana_more,
                    boss_armour,
                    boss_ele,
                    False,
                    is_emp,
                    added_bp_phys=cyc_added_bp,
                    is_boss=True,
                    use_ws1=use_ws1_ruin,
                    extra_phys_bonus=cyc_extra_phys_sup,
                    phys_more_mult=cyc_phys_more_sup,
                    ele_more_mult=cyc_ele_more_sup,
                    heft_max_phys=cyc_has_heft,
                    return_pre_mit_phys=True,
                    enemy_low_life=enemy_low_life,
                    enemy_bleeding_frac=enemy_bleed_frac,
                    is_channelling=True,
                    extra_fire_bonus=cyc_extra_fire_sup,
                    extra_cold_bonus=cyc_extra_cold_sup,
                    extra_light_bonus=cyc_extra_light_sup + (50.0 if is_el else 0.0),
                    cold_light_more_mult=cyc_cold_light_more,
                    fire_light_more_mult=cyc_fire_light_more,
                    fire_cold_more_mult=cyc_fire_cold_more,
                    no_ele_chaos=cyc_no_ele_chaos,
                    hand_override=hand,
                    _cf_key=cf_k,
                )

            # Cyclone.txt:78-84: "While Dual Wielding, 35% less attack speed and both weapons Hit separately"
            # Compute MH and OH as separate single-hand hits so nonlinear enemy Armour mitigates each hand independently!
            _cyc_mh_arg = mh_local if (is_dw and mh_local) else None
            _cyc_oh_arg = oh_local if (is_dw and oh_local) else None
            cyc_u = _cyc_eh_hand(False, is_el=False, hand=_cyc_mh_arg, cf_k="cyc_u")
            cyc_e = _cyc_eh_hand(True, is_el=False, hand=_cyc_mh_arg, cf_k="cyc_e")
            cyc_u_oh = _cyc_eh_hand(False, is_el=False, hand=_cyc_oh_arg, cf_k="cyc_u_oh") if is_dw else (0.0, 0.0, 0.0)
            cyc_e_oh = _cyc_eh_hand(True, is_el=False, hand=_cyc_oh_arg, cf_k="cyc_e_oh") if is_dw else (0.0, 0.0, 0.0)
            # Elemental (Shocked Ground) Cyclone (`Cyclone.txt:52,60`, `act_str.lua:23764`): +50% Gain as Extra Lightning
            if has_bereks_grip or bp.use_blade_conduit:
                cyc_u_el = _cyc_eh_hand(False, is_el=True, hand=_cyc_mh_arg, cf_k="cyc_u_el")
                cyc_e_el = _cyc_eh_hand(True, is_el=True, hand=_cyc_mh_arg, cf_k="cyc_e_el")
                cyc_u_el_oh = (
                    _cyc_eh_hand(False, is_el=True, hand=_cyc_oh_arg, cf_k="cyc_u_el_oh") if is_dw else (0.0, 0.0, 0.0)
                )
                cyc_e_el_oh = (
                    _cyc_eh_hand(True, is_el=True, hand=_cyc_oh_arg, cf_k="cyc_e_el_oh") if is_dw else (0.0, 0.0, 0.0)
                )
            else:
                cyc_u_el, cyc_e_el = cyc_u, cyc_e
                cyc_u_el_oh, cyc_e_el_oh = cyc_u_oh, cyc_e_oh
            bc_u = (
                _eh(
                    BLADE_CONDUIT_FULL[bc_lv]["ad_pct"],
                    1.0,
                    boss_armour,
                    boss_ele,
                    False,
                    False,
                    added_bp_phys=bc_added_bp,
                    is_boss=True,
                    return_pre_mit_phys=True,
                    enemy_low_life=enemy_low_life,
                    enemy_bleeding_frac=enemy_bleed_frac,
                    phys_to_light_conv=1.0,
                )
                if bp.use_blade_conduit
                else (0.0, 0.0, 0.0)
            )
            bw_u = (
                _eh(
                    CYC_FULL[cyc_lv]["blood_pct"],
                    cyc_boss_vorana_more,
                    boss_armour,
                    boss_ele,
                    False,
                    False,
                    added_bp_phys=cyc_added_bp,
                    is_boss=True,
                    use_ws1=use_ws1_ruin,
                    extra_phys_bonus=cyc_extra_phys_sup,
                    phys_more_mult=cyc_phys_more_sup,
                    ele_more_mult=cyc_ele_more_sup,
                    heft_max_phys=cyc_has_heft,
                    return_pre_mit_phys=True,
                    enemy_low_life=enemy_low_life,
                    enemy_bleeding_frac=enemy_bleed_frac,
                    is_channelling=True,
                    extra_fire_bonus=cyc_extra_fire_sup,
                    extra_cold_bonus=cyc_extra_cold_sup,
                    extra_light_bonus=cyc_extra_light_sup,
                    cold_light_more_mult=cyc_cold_light_more,
                    fire_light_more_mult=cyc_fire_light_more,
                    fire_cold_more_mult=cyc_fire_cold_more,
                    no_ele_chaos=cyc_no_ele_chaos,
                )
                if bp.stance_mode == "sand_wc_blood_cyc"
                else (0.0, 0.0, 0.0)
            )
            bw_e = (
                _eh(
                    CYC_FULL[cyc_lv]["blood_pct"],
                    cyc_boss_vorana_more,
                    boss_armour,
                    boss_ele,
                    False,
                    True,
                    added_bp_phys=cyc_added_bp,
                    is_boss=True,
                    use_ws1=use_ws1_ruin,
                    extra_phys_bonus=cyc_extra_phys_sup,
                    phys_more_mult=cyc_phys_more_sup,
                    ele_more_mult=cyc_ele_more_sup,
                    heft_max_phys=cyc_has_heft,
                    return_pre_mit_phys=True,
                    enemy_low_life=enemy_low_life,
                    enemy_bleeding_frac=enemy_bleed_frac,
                    is_channelling=True,
                    extra_fire_bonus=cyc_extra_fire_sup,
                    extra_cold_bonus=cyc_extra_cold_sup,
                    extra_light_bonus=cyc_extra_light_sup,
                    cold_light_more_mult=cyc_cold_light_more,
                    fire_light_more_mult=cyc_fire_light_more,
                    fire_cold_more_mult=cyc_fire_cold_more,
                    no_ele_chaos=cyc_no_ele_chaos,
                )
                if bp.stance_mode == "sand_wc_blood_cyc"
                else (0.0, 0.0, 0.0)
            )
            # Blood-Enhanced + Elemental (Shocked Ground) Cyclone (`Cyclone.txt:112`: twister_gain_%_ele = 50 on Blood statSet!)
            if (has_bereks_grip or bp.use_blade_conduit) and bp.stance_mode == "sand_wc_blood_cyc":
                bw_u_el = _eh(
                    CYC_FULL[cyc_lv]["blood_pct"],
                    cyc_boss_vorana_more,
                    boss_armour,
                    boss_ele,
                    False,
                    False,
                    added_bp_phys=cyc_added_bp,
                    is_boss=True,
                    use_ws1=use_ws1_ruin,
                    extra_phys_bonus=cyc_extra_phys_sup,
                    phys_more_mult=cyc_phys_more_sup,
                    ele_more_mult=cyc_ele_more_sup,
                    heft_max_phys=cyc_has_heft,
                    return_pre_mit_phys=True,
                    enemy_low_life=enemy_low_life,
                    enemy_bleeding_frac=enemy_bleed_frac,
                    is_channelling=True,
                    extra_fire_bonus=cyc_extra_fire_sup,
                    extra_cold_bonus=cyc_extra_cold_sup,
                    extra_light_bonus=cyc_extra_light_sup + 50.0,
                    cold_light_more_mult=cyc_cold_light_more,
                    fire_light_more_mult=cyc_fire_light_more,
                    fire_cold_more_mult=cyc_fire_cold_more,
                    no_ele_chaos=cyc_no_ele_chaos,
                )
                bw_e_el = _eh(
                    CYC_FULL[cyc_lv]["blood_pct"],
                    cyc_boss_vorana_more,
                    boss_armour,
                    boss_ele,
                    False,
                    True,
                    added_bp_phys=cyc_added_bp,
                    is_boss=True,
                    use_ws1=use_ws1_ruin,
                    extra_phys_bonus=cyc_extra_phys_sup,
                    phys_more_mult=cyc_phys_more_sup,
                    ele_more_mult=cyc_ele_more_sup,
                    heft_max_phys=cyc_has_heft,
                    return_pre_mit_phys=True,
                    enemy_low_life=enemy_low_life,
                    enemy_bleeding_frac=enemy_bleed_frac,
                    is_channelling=True,
                    extra_fire_bonus=cyc_extra_fire_sup,
                    extra_cold_bonus=cyc_extra_cold_sup,
                    extra_light_bonus=cyc_extra_light_sup + 50.0,
                    cold_light_more_mult=cyc_cold_light_more,
                    fire_light_more_mult=cyc_fire_light_more,
                    fire_cold_more_mult=cyc_fire_cold_more,
                    no_ele_chaos=cyc_no_ele_chaos,
                )
            else:
                bw_u_el, bw_e_el = bw_u, bw_e
            # BUG FIX (#1): Rakiata's Flow (`Rakiatas_Flow.txt` 1.0.0 VH) ONLY inverts Ele Res on EMPOWERED hits!
            sb_u = (
                _eh(
                    SANDBLAST_TBL[sb_lv]["disk_pct"],
                    sb_sup_more * sb_ll_more,
                    boss_armour,
                    boss_ele,
                    False,
                    False,
                    added_bp_phys=sb_added_bp,
                    is_boss=True,
                    extra_phys_bonus=sb_atalui_ex_p + sb_extra_phys_sup,
                    phys_more_mult=sb_phys_more,
                    ele_more_mult=sb_ele_more,
                    heft_max_phys=sb_has_heft,
                    return_pre_mit_phys=True,
                    enemy_low_life=enemy_low_life,
                    enemy_bleeding_frac=enemy_bleed_frac,
                    extra_fire_bonus=sb_extra_fire_sup,
                    cold_light_more_mult=sb_cold_light_more,
                    no_ele_chaos=sb_no_ele_chaos,
                    extra_inc_cdb=sb_extra_inc_cdb,
                    crit_chance_more_mult=sb_crit_chance_more,
                )
                if bp.use_sandblast
                else (0.0, 0.0, 0.0)
            )
            sb_e = (
                _eh(
                    SANDBLAST_TBL[sb_lv]["disk_pct"],
                    sb_sup_more * sb_ll_more,
                    boss_armour,
                    boss_ele,
                    sb_uses_rakiata,
                    True,
                    added_bp_phys=sb_added_bp,
                    is_boss=True,
                    extra_phys_bonus=sb_atalui_ex_p + sb_extra_phys_sup,
                    phys_more_mult=sb_phys_more,
                    ele_more_mult=sb_ele_more,
                    heft_max_phys=sb_has_heft,
                    return_pre_mit_phys=True,
                    enemy_low_life=enemy_low_life,
                    enemy_bleeding_frac=enemy_bleed_frac,
                    extra_fire_bonus=sb_extra_fire_sup,
                    cold_light_more_mult=sb_cold_light_more,
                    no_ele_chaos=sb_no_ele_chaos,
                    extra_inc_cdb=sb_extra_inc_cdb,
                    crit_chance_more_mult=sb_crit_chance_more,
                )
                if bp.use_sandblast
                else (0.0, 0.0, 0.0)
            )
            rd_boss_more = (
                (1.20 if rd_has_meginord else 1.0)
                * (1.40 if rd_has_mom else 1.0)
                * (cc2_more if "Close Combat II" in rd_s else 1.0)
            )
            rd_u = (
                _eh(
                    float(boss_rd_tbl["ad_pct"]),
                    rd_boss_more,
                    boss_armour,
                    boss_ele,
                    False,
                    False,
                    added_bp_phys=boss_rd_added_bp,
                    is_boss=True,
                    **setup_hit_mods(rd_s),
                    heft_max_phys="Heft" in rd_s,
                    return_pre_mit_phys=True,
                    enemy_low_life=enemy_low_life,
                    enemy_bleeding_frac=enemy_bleed_frac,
                )
                if _boss_rd_sunder_enabled
                else (0.0, 0.0, 0.0)
            )
            rd_e = (
                _eh(
                    float(boss_rd_tbl["ad_pct"]),
                    rd_boss_more,
                    boss_armour,
                    boss_ele,
                    False,
                    True,
                    added_bp_phys=boss_rd_added_bp,
                    is_boss=True,
                    **setup_hit_mods(rd_s),
                    heft_max_phys="Heft" in rd_s,
                    return_pre_mit_phys=True,
                    enemy_low_life=enemy_low_life,
                    enemy_bleeding_frac=enemy_bleed_frac,
                )
                if _boss_rd_sunder_enabled
                else (0.0, 0.0, 0.0)
            )
            # Dual Greentusk `Engage` (`Bases/sword.lua:46` 10-17 + explicit `Greentusk` 10-17 = 20-34 avg 27.0 Phys,
            # `Engage.txt:52-57`: two separate weapon strikes at 65% dmg + one Parried-consuming Explosion —
            # mitigated individually through nonlinear Armour, NEVER summed prior to Armour!):
            if _ws3_greentusk_active:
                _eng_flat_gear = 0.5 * (gg.get("flat_phys_min", 0.0) + gg.get("flat_phys_max", 0.0))
                _eng_added_bp_b = _eng_life_cost * bp_karui_pct if _eng_life_cost > 0.0 else 0.0
                _eng_wep_ratio = (_GREENTUSK_LOCAL_PHYS_AVG + _eng_flat_gear + _eng_added_bp_b) / max(1.0, base_p_hit)
                eng_s_u = _eh(
                    0.65 * ENGAGE_STRIKE_PCT[_eng_lv] * _eng_wep_ratio,
                    1.0,
                    boss_armour,
                    boss_ele,
                    False,
                    False,
                    is_boss=True,
                    return_pre_mit_phys=True,
                    enemy_low_life=enemy_low_life,
                    enemy_bleeding_frac=enemy_bleed_frac,
                )
                eng_e_u = _eh(
                    ENGAGE_EXPL_PCT[_eng_lv] * _eng_wep_ratio,
                    1.0,
                    boss_armour,
                    boss_ele,
                    False,
                    False,
                    is_boss=True,
                    return_pre_mit_phys=True,
                    enemy_low_life=enemy_low_life,
                    enemy_bleeding_frac=enemy_bleed_frac,
                )
            else:
                eng_s_u = (0.0, 0.0, 0.0)
                eng_e_u = (0.0, 0.0, 0.0)
            return {
                "wc_st_e": wc_st_e,
                "wc_st_u": wc_st_u,
                "wc_sn_e": wc_sn_e,
                "wc_sn_u": wc_sn_u,
                "wc_st_e_nh": wc_st_e_nh,
                "wc_st_u_nh": wc_st_u_nh,
                "wc_sn_e_nh": wc_sn_e_nh,
                "wc_sn_u_nh": wc_sn_u_nh,
                "ss_u": ss_u,
                "ss_e": ss_e,
                "ssd_u": ssd_u,
                "ssd_e": ssd_e,
                "bbs_u": bbs_u,
                "bbs_e": bbs_e,
                "bbe_u": bbe_u,
                "bbe_e": bbe_e,
                "cyc_u": cyc_u,
                "cyc_e": cyc_e,
                "cyc_u_el": cyc_u_el,
                "cyc_e_el": cyc_e_el,
                "cyc_u_oh": cyc_u_oh,
                "cyc_e_oh": cyc_e_oh,
                "cyc_u_el_oh": cyc_u_el_oh,
                "cyc_e_el_oh": cyc_e_el_oh,
                "_cf": _cf_map,
                "bc_u": bc_u,
                "bw_u": bw_u,
                "bw_e": bw_e,
                "bw_u_el": bw_u_el,
                "bw_e_el": bw_e_el,
                "sb_u": sb_u,
                "sb_e": sb_e,
                "rd_u": rd_u,
                "rd_e": rd_e,
                "eng_s_u": eng_s_u,
                "eng_e_u": eng_e_u,
            }

        # P2-14: Exact per-event `ev_timed_inc` via linear affine (base@0 + (ev_timed_inc/100) * slope@100)!
        # Blazing Critical: causal per-event Extra Fire delta attached per table (never applied globally to opening hits!).
        def _build_phase_with_bc(enemy_low_life: bool, enemy_bleed_frac: float, extra_inc_val: float = 0.0) -> dict:
            h_base = _build_phase_unit_hits(enemy_low_life, enemy_bleed_frac, extra_inc_val, blazing_fire_pct=0.0)
            if _any_blazing_boss:
                h_bc = _build_phase_unit_hits(enemy_low_life, enemy_bleed_frac, extra_inc_val, blazing_fire_pct=15.0)
                h_base["_bc_delta"] = {
                    k: float(h_bc[k][0]) - float(h_base[k][0]) for k in h_base if k not in ("_cf", "_bc_delta")
                }
            return h_base

        hits_hi_0 = _build_phase_with_bc(False, 0.0, 0.0)
        hits_hi_b = _build_phase_with_bc(False, 1.0, 0.0) if has_bleed_dmg_mod else hits_hi_0
        hits_hi_0_s = _build_phase_with_bc(False, 0.0, 100.0) if has_timed_inc else hits_hi_0
        hits_hi_b_s = _build_phase_with_bc(False, 1.0, 100.0) if (has_timed_inc and has_bleed_dmg_mod) else hits_hi_0_s
        if has_low_life_mods:
            hits_lo_0 = _build_phase_with_bc(True, 0.0, 0.0)
            hits_lo_b = _build_phase_with_bc(True, 1.0, 0.0) if has_bleed_dmg_mod else hits_lo_0
            hits_lo_0_s = _build_phase_with_bc(True, 0.0, 100.0) if has_timed_inc else hits_lo_0
            hits_lo_b_s = (
                _build_phase_with_bc(True, 1.0, 100.0) if (has_timed_inc and has_bleed_dmg_mod) else hits_lo_0_s
            )
        else:
            hits_lo_0, hits_lo_b = hits_hi_0, hits_hi_b
            hits_lo_0_s, hits_lo_b_s = hits_hi_0_s, hits_hi_b_s

        if "ev_bleed_probs" in _wc_stream_cache:
            ev_bleed_probs = _wc_stream_cache["ev_bleed_probs"]  # type: ignore[assignment]
            bleed_uptime_boss = _wc_stream_cache["bleed_uptime_boss"]  # type: ignore[assignment]
            bleed_uptime_boss_steady = _wc_stream_cache["bleed_uptime_boss_steady"]  # type: ignore[assignment]
            ev_ow_probs = _wc_stream_cache["ev_ow_probs"]  # type: ignore[assignment]
            ow_uptime_boss = _wc_stream_cache["ow_uptime_boss"]  # type: ignore[assignment]
        else:
            ev_bleed_probs, bleed_uptime_boss, bleed_uptime_boss_steady = compute_event_bleed_uptimes(
                all_events,
                cycle_records,
                bleed_dur_s,
                can_bleed_phys,
                bleed_chance_frac_ws1,
                bleed_chance_frac_ws2,
                hit_chance_ws1 if use_ws1_ruin else hit_chance,
                hit_chance,
                bp.stance_mode,
                tot_sched_t,
            )
            if has_open_wound:
                all_hit_kinds = frozenset(
                    {
                        "wc_strike",
                        "wc_sand_emp",
                        "wc_sand_un",
                        "cyc_hit",
                        "cyc_wave",
                        "ss_hit",
                        "ss_disk",
                        "bb_hit",
                        "bb_expl",
                        "sb_hit",
                    }
                )
                ev_ow_probs, ow_uptime_boss, _ = compute_event_bleed_uptimes(
                    all_events,
                    cycle_records,
                    bleed_dur_s,
                    can_bleed_phys,
                    bleed_chance_frac_ws1,
                    bleed_chance_frac_ws2,
                    hit_chance_ws1 if use_ws1_ruin else hit_chance,
                    hit_chance,
                    bp.stance_mode,
                    tot_sched_t,
                    no_bleed_kinds=all_hit_kinds - ow_bleed_kinds,
                )
            else:
                ev_ow_probs = [0.0] * len(all_events)
                ow_uptime_boss = 0.0
            _wc_stream_cache["ev_bleed_probs"] = ev_bleed_probs
            _wc_stream_cache["bleed_uptime_boss"] = bleed_uptime_boss
            _wc_stream_cache["bleed_uptime_boss_steady"] = bleed_uptime_boss_steady
            _wc_stream_cache["ev_ow_probs"] = ev_ow_probs
            _wc_stream_cache["ow_uptime_boss"] = ow_uptime_boss

        wb_steady_ev = (
            sum(max(0.0, min(we, tot_sched_t) - ws) for (ws, we) in tr["wb_windows"]) / max(0.01, tot_sched_t)
            if use_war_banner
            else 0.0
        )

        broken_phys_m = (1.0 + M.FULLY_BROKEN_ARMOUR_PHYS_TAKEN_INC) if bp.enemy_fully_broken_armour else 1.0
        eff_boss_armour = max(0.0, boss_armour - ezomyte_armour_red)
        # Priority-1 Dynamic Armour Break + Uruk's Smelting (`Uruks_Smelting.txt`, `sup_str.lua:8418-8454`) +
        # Exploit Weakness (`Exploit_Weakness.txt`, `sup_str.lua:3555-3589`) + Fully Broken Armour (`Keywords.txt:1759-1771`,
        # `Data/Misc.lua:199`: 15.0s base duration, +25% Physical Hit damage taken, cannot re-break while Fully Broken
        # unless expired or consumed!). ZERO free stacks when base_ab_phys_pct == 0.0!
        base_ab_phys_pct = (
            float(bp.armour_break_phys_pct)
            + float(gg.get("armour_break_phys_pct", 0.0))
            + float(tst.get("armour_break_phys_pct", 0.0))
        )
        inc_armour_break_pct = (
            float(tst.get("inc_armour_break", 0.0))
            + float(asc_small.get("inc_armour_break", 0.0))
            + float(gg.get("inc_armour_break", 0.0))
        )
        fba_dur_s = M.FULLY_BROKEN_ARMOUR_DURATION_S * (
            1.0 + (float(tst.get("armour_break_dur_inc", 0.0)) + float(gg.get("inc_armour_break_dur", 0.0))) / 100.0
        )
        dynamic_ab_active = bool(
            (not bp.enemy_fully_broken_armour) and base_ab_phys_pct > 1e-9 and eff_boss_armour > 1e-9
        )
        _ab_or_sunder_active = bool(dynamic_ab_active or (bp.enemy_fully_broken_armour and any_meginord_boss))
        # (has_uruk, has_exploit_weakness, ab_more_mult, has_meginord)
        _slot_ab_cfg: tuple[tuple[bool, bool, float, bool], ...] = (
            (wc_has_uruk, wc_has_exploit_weakness, wc_ab_more_m, wc_has_meginord),  # 0: SLOT_WC
            (bb_has_uruk, bb_has_exploit_weakness, bb_ab_more_m, bb_has_meginord),  # 1: SLOT_BB
            (cyc_has_uruk, cyc_has_exploit_weakness, cyc_ab_more_m, cyc_has_meginord),  # 2: SLOT_CYC
            (ss_has_uruk, ss_has_exploit_weakness, ss_ab_more_m, ss_has_meginord),  # 3: SLOT_SS
            (sb_has_uruk, sb_has_exploit_weakness, sb_ab_more_m, False),  # 4: SLOT_SB
            (rd_has_uruk, rd_has_exploit_weakness, rd_ab_more_m, rd_has_meginord),  # 5: SLOT_RD
        )
        any_uruk_socketed = bool(
            wc_has_uruk or bb_has_uruk or cyc_has_uruk or ss_has_uruk or sb_has_uruk or rd_has_uruk
        )

        def _resolve_hit_with_armour(
            e_np: float,
            pre_hc: float,
            pre_hit: float,
            mult: float,
            hc_mult: float = 1.0,
            phys_taken_m: float = 1.0,
            nonphys_taken_m: float = 1.0,
            *,
            fully_broken_override: bool | None = None,
            additive_fba_already_in_phys_taken: bool = False,
            armour_override: float | None = None,
        ) -> tuple[float, float]:
            """Resolve post-multiplier nonlinear PoE2 Enemy Armour (`A / (A + 10*D)`) on a single hit,
            then apply War Banner accuracy/hit-chance scaling strictly AFTER Armour mitigation."""
            if mult <= 1e-12 or hc_mult <= 1e-12:
                return 0.0, 0.0
            fb_now = bp.enemy_fully_broken_armour if fully_broken_override is None else bool(fully_broken_override)
            eff_ar_now = eff_boss_armour if armour_override is None else max(0.0, float(armour_override))
            scaled_hit = pre_hit * mult
            ar_dr = (
                M.enemy_armour_reduction(eff_ar_now, scaled_hit, fully_broken=fb_now)
                if (eff_ar_now > 0.0 and scaled_hit > 0.0)
                else 0.0
            )
            br_m = (
                1.0
                if additive_fba_already_in_phys_taken
                else ((1.0 + M.FULLY_BROKEN_ARMOUR_PHYS_TAKEN_INC) if fb_now else 1.0)
            )
            phys_post = pre_hc * mult * (1.0 - ar_dr) * br_m * phys_taken_m * hc_mult
            return e_np * mult * nonphys_taken_m * hc_mult + phys_post, phys_post

        has_tireless = icry_has_tireless
        p_tireless_keep = 0.25 if has_tireless else 0.0
        # Strict Weapon-Set Mastery Isolation (`Master_at_Arms.txt:49`):
        # Set I `Weapon Mastery: Ruin` (`32805`) NEVER grants +1 Warcry empowerment to Set II `Infernal Cry`!
        boss_icry_has_ruin = ws1_has_ruin if use_ws1_ruin else ws2_has_ruin
        # Infernal_Cry.txt:52-53 ("1 Attack per 10 enemy Power, counting up to 50 Power"), Keywords.txt:952
        # (Unique = 20 Power), Redblade_Banner.txt ("Enemies in your Presence have double Power" -> 40 -> 4 charges).
        # Echoing Cry (`sup_str.lua:SupportEchoingCryPlayer`): 50% less Monster Power counted!
        _unique_power = 20 * (2 if gg.get("double_enemy_power", 0.0) > 0.0 else 1)
        if icry_has_echoing_cry:
            _unique_power = _unique_power // 2
        base_icry_emp_charges = min(50, _unique_power) // 10
        max_emp_charges = base_icry_emp_charges + (1 if boss_icry_has_ruin else 0)

        if "ev_emp_probs" in _wc_stream_cache:
            ev_emp_probs = _wc_stream_cache["ev_emp_probs"]  # type: ignore[assignment]
            ev_cast_ids = _wc_stream_cache["ev_cast_ids"]  # type: ignore[assignment]
            emp_avgs = _wc_stream_cache["emp_avgs"]  # type: ignore[assignment]
            last_idx_for_cid = _wc_stream_cache["last_idx_for_cid"]  # type: ignore[assignment]
        else:
            ev_emp_probs, ev_cast_ids, emp_avgs = compute_event_emp_probs(
                all_events, cycle_records, max_emp_charges, p_tireless_keep
            )
            last_idx_for_cid: dict[int, int] = {}
            for _idx_c, _cid in enumerate(ev_cast_ids):
                if _cid >= 0:
                    last_idx_for_cid[_cid] = _idx_c
            _wc_stream_cache["ev_emp_probs"] = ev_emp_probs
            _wc_stream_cache["ev_cast_ids"] = ev_cast_ids
            _wc_stream_cache["emp_avgs"] = emp_avgs
            _wc_stream_cache["last_idx_for_cid"] = last_idx_for_cid

        def _interp_triple_core(
            h0: dict,
            hb: dict,
            h0_s: dict,
            hb_s: dict,
            key: str,
            p_bl: float,
            ti_frac: float,
            p_bc: float = 0.0,
        ) -> tuple[float, float, float]:
            a0, b0, c0 = h0[key]
            if p_bl > 1e-12 and (hb is not h0):
                a1, b1, c1 = hb[key]
                a0 += p_bl * (a1 - a0)
                b0 += p_bl * (b1 - b0)
                c0 += p_bl * (c1 - c0)
            if ti_frac > 1e-12 and (h0_s is not h0):
                as0, bs0, cs0 = h0_s[key]
                if p_bl > 1e-12 and (hb_s is not h0_s):
                    as1, bs1, cs1 = hb_s[key]
                    as0 += p_bl * (as1 - as0)
                    bs0 += p_bl * (bs1 - bs0)
                    cs0 += p_bl * (cs1 - cs0)
                a0 += ti_frac * (as0 - a0)
                b0 += ti_frac * (bs0 - b0)
                c0 += ti_frac * (cs0 - c0)
            if p_bc > 1e-12:
                _bd0 = (h0.get("_bc_delta") or {}).get(key, 0.0)
                if p_bl > 1e-12 and (hb is not h0):
                    _bd1 = (hb.get("_bc_delta") or {}).get(key, _bd0)
                    _bd0 += p_bl * (_bd1 - _bd0)
                if ti_frac > 1e-12 and (h0_s is not h0):
                    _bds0 = (h0_s.get("_bc_delta") or {}).get(key, _bd0)
                    if p_bl > 1e-12 and (hb_s is not h0_s):
                        _bds1 = (hb_s.get("_bc_delta") or {}).get(key, _bds0)
                        _bds0 += p_bl * (_bds1 - _bds0)
                    _bd0 += ti_frac * (_bds0 - _bd0)
                a0 += p_bc * _bd0
            return a0, b0, c0

        def _expected_max_bleed_dps(bl_list: list[list[float]]) -> float:
            """Exact O(k log k) E[max_i R_i] over independent active bleed instances `[expiry, p_inflict, base_dps, p_agg]`.

            Each instance i deals:
              - `2.0 * base_dps` with prob `p_inflict * p_agg` (Aggravated)
              - `1.0 * base_dps` with prob `p_inflict * (1 - p_agg)` (Unaggravated)
              - `0.0` with prob `1 - p_inflict`
            Sweeps descending from max rate and short-circuits the moment `p_all_below <= 1e-9` (exact to <1e-9!).
            """
            n_b = len(bl_list)
            if n_b == 0:
                return 0.0
            if n_b == 1:
                _, p0, d0, pa0 = bl_list[0]
                return p0 * d0 * (1.0 + pa0)
            all_binary_agg = True
            for item in bl_list:
                pa = item[3]
                if 1e-9 < pa < 1.0 - 1e-9:
                    all_binary_agg = False
                    break
            if all_binary_agg:
                # Exact Bernoulli E[max] matching `core.sustain_combat.active_bleed_dps`!
                pairs = [((2.0 * item[2]) if item[3] >= 0.5 else item[2], item[1]) for item in bl_list]
                pairs.sort(key=lambda x: -x[0])
                exp_d = 0.0
                q_higher = 1.0
                for rate, p in pairs:
                    exp_d += q_higher * p * rate
                    q_higher *= 1.0 - p
                    if q_higher <= 1e-9:
                        break
                return exp_d
            # Exact O(k log k) descending survival sweep: E[max_i R_i] = int_0^inf (1 - prod_i P(R_i < r)) dr
            # Events: (threshold_r, factor_new, factor_old) when moving downward past threshold_r.
            events: list[tuple[float, float, float]] = []
            ev_app = events.append
            for item in bl_list:
                p_i = item[1]
                d_i = item[2]
                pa_i = item[3]
                q_agg = 1.0 - p_i * pa_i
                q_base = 1.0 - p_i
                if pa_i > 1e-9:
                    ev_app((2.0 * d_i, q_agg, 1.0))
                    ev_app((d_i, q_base, q_agg))
                else:
                    ev_app((d_i, q_base, 1.0))
            events.sort(key=lambda x: -x[0])
            exp_d = 0.0
            p_all_below = 1.0
            zero_cnt = 0
            prev_r = events[0][0]
            for r, f_new, f_old in events:
                if r < prev_r:
                    surv = 1.0 if zero_cnt > 0 else (1.0 - p_all_below)
                    exp_d += (prev_r - r) * surv
                    prev_r = r
                    if zero_cnt > 0 or p_all_below <= 1e-9:
                        # Remaining integral from r down to 0 has survival probability 1.0!
                        exp_d += prev_r
                        return exp_d
                if f_old <= 1e-12:
                    zero_cnt -= 1
                else:
                    p_all_below /= f_old
                if f_new <= 1e-12:
                    zero_cnt += 1
                else:
                    p_all_below *= f_new
            if prev_r > 0.0:
                surv = 1.0 if zero_cnt > 0 else (1.0 - p_all_below)
                exp_d += prev_r * surv
            return exp_d

        attr_lv_ep = max(4, min(20, int(other_base_lv))) if use_attrition else 0
        attr_max_pct_ep = (39.0 + float(attr_lv_ep)) if use_attrition else 0.0
        # GGPK `act_str.lua:AttritionPlayer`: Unique Cull at (41 - 0.5*lv) - 0.25*quality (20Q: -5s).
        attr_cull_s_ep = max(25.0, (41.0 - 0.5 * float(attr_lv_ep)) - 5.0) if use_attrition else 1e18

        def _run_event_pass(
            phase_mode: str, *, track_leech_pass: bool = False, disable_ele_shock: bool = False
        ) -> dict:
            # Physical + Impale outcomes depend ONLY on (phase_mode, boss_armour), NOT boss_ele or boss_chaos!
            # Only `ev_leech_phys` depends on nonphys ele/chaos damage (via the 40k total-hit leech cap).
            # Never share impale cache when `disable_ele_shock=True` (changes phys/nonphys taken multipliers!).
            imp_s_cache_key = (
                f"imp_s:{phase_mode}:{eff_boss_armour}"
                if (
                    any_impale_active
                    and (not disable_ele_shock)
                    and (not _ab_or_sunder_active)
                    and (not wc_has_vampirism)
                    and (not is_dw)
                    and phase_mode in ("high", "low")
                )
                else None
            )
            imp_s_cached = _wc_stream_cache.get(imp_s_cache_key) if imp_s_cache_key is not None else None
            use_imp_s_cache = imp_s_cached is not None
            rec_imp_s_cache = (imp_s_cache_key is not None) and (not use_imp_s_cache)

            imp_cache_key = (
                (
                    f"imp_phys:{phase_mode}:{eff_boss_armour}:{boss_ele}:{boss_chaos}"
                    if track_leech_pass
                    else f"imp_phys:{phase_mode}:{eff_boss_armour}"
                )
                if (
                    any_impale_active
                    and (not disable_ele_shock)
                    and (not _ab_or_sunder_active)
                    and (not wc_has_vampirism)
                    and (not is_dw)
                    and phase_mode in ("high", "low")
                )
                else None
            )
            imp_cached = _wc_stream_cache.get(imp_cache_key) if imp_cache_key is not None else None
            use_imp_cache = imp_cached is not None
            rec_imp_cache = (imp_cache_key is not None) and (not use_imp_cache)

            imp_mag_pct = jwl_extra.get("impale_magnitude_pct", 0.0)
            # Reusing one queue pool across passes keeps all hit/damage outputs invariant to warm-up;
            # cached incremental queue weights can vary by <=1 ULP if an identical queue is interned first
            # along a different arithmetic path (tested in tests/test_impale_stream_accel.py).
            shared_imp_pool = _wc_stream_cache.get("_shared_imp_pool") if _wc_stream_cache is not None else None
            if use_imp_cache:
                imp_f, cached_phys_f, cached_leech_f, imp_dmg_f = imp_cached  # type: ignore[misc]
                if shared_imp_pool is None and _wc_stream_cache is not None:
                    shared_imp_pool = _wc_stream_cache.setdefault("_shared_imp_pool", imp_f)
            else:
                imp_f = JointTirelessImpaleTracker(
                    1.0,
                    max_emp_charges=max_emp_charges,
                    p_tireless_keep=p_tireless_keep,
                    max_stacks=20.0,
                    max_states=impale_max_states,
                    impale_magnitude_pct=imp_mag_pct,
                    _shared_pool=shared_imp_pool,
                )
                if shared_imp_pool is None and _wc_stream_cache is not None:
                    shared_imp_pool = _wc_stream_cache.setdefault("_shared_imp_pool", imp_f)
                imp_dmg_f = 0.0
                cached_phys_f = [0.0] * len(all_events) if rec_imp_cache else []
                cached_leech_f = [0.0] * len(all_events) if (rec_imp_cache and track_leech_pass) else []
            if use_imp_s_cache:
                imp_s, cached_phys_s, imp_dmg_s = imp_s_cached  # type: ignore[misc]
            else:
                imp_s = JointTirelessImpaleTracker(
                    1.0,
                    max_emp_charges=max_emp_charges,
                    p_tireless_keep=p_tireless_keep,
                    max_stacks=20.0,
                    max_states=impale_max_states,
                    impale_magnitude_pct=imp_mag_pct,
                    _shared_pool=(
                        shared_imp_pool if shared_imp_pool is not None else (imp_f if not use_imp_cache else None)
                    ),
                )
                imp_dmg_s = 0.0
                cached_phys_s = []
            leech_cap_v = M.LEECH_HIT_DAMAGE_CAP if track_leech_pass else 0.0
            imp_lib = _imp_mod._ACCEL_LIB if _imp_mod._ACCEL_TRIED else _imp_mod._load_impale_accel()
            use_cpp_event_pass = (
                _USE_CPP_EVENT_PASS
                and (not _ab_or_sunder_active)
                and (not wc_has_vampirism)
                and imp_lib is not None
                and (
                    not any_impale_active
                    or (
                        isinstance(imp_f, _CppJointTirelessImpaleTracker)
                        and isinstance(imp_s, _CppJointTirelessImpaleTracker)
                    )
                )
            )
            if use_cpp_event_pass:
                cpp_stream = _wc_stream_cache.get("_cpp_stream")
                if not isinstance(cpp_stream, PackedEventStream):
                    cpp_stream = PackedEventStream(
                        all_events,
                        cycle_records,
                        ev_buff_mults,
                        ev_hc_mults,
                        ev_mark_cons,
                        ev_emp_probs,
                        ev_cast_ids,
                        last_idx_for_cid,
                        ev_bleed_probs,
                        ev_ow_probs,
                        ev_timed_inc,
                        tr.get("bc_ground_windows") or (),
                        ev_bc_probs=ev_bc_probs if _any_blazing_boss else None,
                        ev_parried_mults=ev_parried_mults if _has_parried_boss else None,
                    )
                    _wc_stream_cache["_cpp_stream"] = cpp_stream
                hp_hi = _pack_hit_quad(hits_hi_0, hits_hi_b, hits_hi_0_s, hits_hi_b_s)
                hp_lo = (
                    hp_hi
                    if (
                        hits_lo_0 is hits_hi_0
                        and hits_lo_b is hits_hi_b
                        and hits_lo_0_s is hits_hi_0_s
                        and hits_lo_b_s is hits_hi_b_s
                    )
                    else _pack_hit_quad(hits_lo_0, hits_lo_b, hits_lo_0_s, hits_lo_b_s)
                )
                cpp_res = run_event_pass_cpp(
                    cpp_stream,
                    phase_mode=phase_mode,
                    track_leech_pass=track_leech_pass,
                    disable_ele_shock=disable_ele_shock,
                    any_impale_active=any_impale_active,
                    eff_malice_impale=eff_malice_impale,
                    wc_has_impale=wc_has_impale,
                    sb_has_impale=sb_has_impale,
                    use_imp_cache=use_imp_cache,
                    rec_imp_cache=rec_imp_cache,
                    use_imp_s_cache=use_imp_s_cache,
                    rec_imp_s_cache=rec_imp_s_cache,
                    cached_phys_f=cached_phys_f,
                    cached_leech_f=cached_leech_f,
                    cached_phys_s=cached_phys_s,
                    imp_f=imp_f if isinstance(imp_f, _CppJointTirelessImpaleTracker) else None,
                    imp_s=imp_s if isinstance(imp_s, _CppJointTirelessImpaleTracker) else None,
                    init_imp_dmg_f=imp_dmg_f,
                    init_imp_dmg_s=imp_dmg_s,
                    hits_hi_packed=hp_hi,
                    hits_lo_packed=hp_lo,
                    hi_hb_diff=hits_hi_b is not hits_hi_0,
                    hi_h0s_diff=hits_hi_0_s is not hits_hi_0,
                    hi_hbs_diff=hits_hi_b_s is not hits_hi_0_s,
                    lo_hb_diff=hits_lo_b is not hits_lo_0,
                    lo_h0s_diff=hits_lo_0_s is not hits_lo_0,
                    lo_hbs_diff=hits_lo_b_s is not hits_lo_0_s,
                    cold_leech_enabled=cold_leech_enabled,
                    has_mixed_dw_ll=has_mixed_dw_ll,
                    has_mixed_dw_ml=has_mixed_dw_ml,
                    is_dw=is_dw,
                    has_bereks_grip=bool(has_bereks_grip),
                    is_sand_wc_blood_cyc=(bp.stance_mode == "sand_wc_blood_cyc"),
                    enemy_fully_broken_armour=bool(bp.enemy_fully_broken_armour),
                    use_ws1_ruin=bool(use_ws1_ruin),
                    has_timed_inc=bool(has_timed_inc),
                    wc_has_combo_finisher=bool(wc_has_combo_finisher),
                    wc_has_culmination=bool(wc_has_culmination),
                    cyc_has_mom=bool(cyc_has_mom),
                    cyc_has_burg=bool(cyc_has_burg),
                    can_bleed_phys=bool(can_bleed_phys),
                    bleed_crimson_assault=bool(bleed_crimson_assault),
                    max_emp_charges=max_emp_charges,
                    tot_sched_t=tot_sched_t,
                    boss_eff_hp=boss_eff_hp,
                    low_life_dmg_threshold=low_life_dmg_threshold,
                    eff_boss_armour=eff_boss_armour,
                    broken_phys_m=broken_phys_m,
                    leech_cap_v=leech_cap_v,
                    alt_ll_ratio_life=alt_ll_ratio_life,
                    alt_ll_ratio_mana=alt_ll_ratio_mana,
                    mh_ll_ratio=mh_ll_ratio,
                    mh_ml_ratio=mh_ml_ratio,
                    oh_ll_ratio=oh_ll_ratio,
                    oh_ml_ratio=oh_ml_ratio,
                    mark_cond_inc_frac=mark_cond_inc_frac,
                    mark_cond_inc_frac_ll=mark_cond_inc_frac_ll,
                    mark_cond_inc_frac_ws1=mark_cond_inc_frac_ws1,
                    mark_cond_inc_frac_ws1_ll=mark_cond_inc_frac_ws1_ll,
                    hit_chance=hit_chance,
                    hit_chance_ws1=hit_chance_ws1,
                    t_2m=t_2m,
                    bleed_dur_s=bleed_dur_s,
                    bleed_base_mag_mult=bleed_base_mag_mult,
                    bleed_aggravate_chance=bleed_aggravate_chance,
                    bleed_chance_frac_ws1=bleed_chance_frac_ws1,
                    bleed_chance_frac_ws2=bleed_chance_frac_ws2,
                    bb_20q_bleed_more=bb_20q_bleed_more,
                    use_attrition=use_attrition,
                    attr_max_pct=attr_max_pct_ep,
                    attr_cull_s=attr_cull_s_ep,
                )
                if cpp_res is not None:
                    new_cpf = cpp_res.pop("_cached_phys_f")
                    new_clf = cpp_res.pop("_cached_leech_f")
                    new_cps = cpp_res.pop("_cached_phys_s")
                    if any_impale_active:
                        if not use_imp_cache and rec_imp_cache and imp_cache_key is not None:
                            _wc_stream_cache[imp_cache_key] = (
                                imp_f,
                                new_cpf,
                                new_clf if new_clf is not None else [],
                                cpp_res["imp_dmg_f"],
                            )
                        if not use_imp_s_cache and rec_imp_s_cache and imp_s_cache_key is not None:
                            _wc_stream_cache[imp_s_cache_key] = (
                                imp_s,
                                new_cps,
                                cpp_res["imp_dmg_s"],
                            )
                    cpp_res["imp_f"] = imp_f
                    cpp_res["imp_s"] = imp_s
                    return cpp_res
            if rec_imp_s_cache and not cached_phys_s:
                cached_phys_s = [0.0] * len(all_events)
            _track_life_leech = track_leech_pass and (cold_leech_enabled or has_mixed_dw_ll or wc_has_vampirism)
            _track_mana_leech = track_leech_pass and has_mixed_dw_ml
            ev_leech_phys: list[float] = [0.0] * len(all_events) if track_leech_pass else []
            ev_leech_life: list[float] = [0.0] * len(all_events) if _track_life_leech else []
            ev_leech_mana: list[float] = [0.0] * len(all_events) if _track_mana_leech else []
            cum_d = cum_ds = cum_d_mid = cum_ds_mid = 0.0
            cum_hit_base = cum_hit_base_s = cum_hit_base_mid = cum_hit_base_s_mid = 0.0
            bleed_dmg_tot = bleed_dmg_mid = 0.0
            cur_attr_hit_m = 1.0
            # Each entry: [expiry_t, p_inflict, base_dps, p_agg] (monotonically ordered by expiry_t!)
            active_bleeds: list[list[float]] = []
            cached_bdps = 0.0
            bdps_dirty = False
            t_mid_s = 0.5 * tot_sched_t
            mid_rec = False
            ttk_v = -1.0
            t_prev = 0.0
            wc_tot = sec_tot = sb_tot = 0.0
            releases = []
            cyc_started_ci = -1
            slot_wc = JointTirelessImpaleTracker.SLOT_WC
            slot_bb = JointTirelessImpaleTracker.SLOT_BB
            slot_cyc = JointTirelessImpaleTracker.SLOT_CYC
            slot_ss = JointTirelessImpaleTracker.SLOT_SS
            slot_sb = JointTirelessImpaleTracker.SLOT_SB
            cur_ev_idx = 0
            cur_ev_t = 0.0
            leech_cap_v = M.LEECH_HIT_DAMAGE_CAP if track_leech_pass else 0.0
            # Chronological dynamic Armour Break / Uruk's Smelting / Sundered Armour / Exploit Weakness state
            broken_armour_accum = 0.0
            partial_ab_last_t = -1e9
            fully_broken_until_t = 1e9 if bp.enemy_fully_broken_armour else -1.0
            sundered_until_t = -1.0
            sundered_area_to_ttk = 0.0
            sundered_applications = 0
            sundered_cleared_by_ew = 0
            uruk_stacks = 0
            uruk_stacks_at_ttk = 0
            uruk_area_to_ttk = 0.0
            fba_area_to_ttk = 0.0
            rem_armour_area_to_ttk = 0.0
            ab_area_prev_t = 0.0
            uruk_full_break_times: list[float] = []
            total_full_breaks = 0
            full_breaks_to_ttk = 0
            exploit_consumes = 0

            def _integrate_ab_area_to(t_to: float) -> None:
                nonlocal ab_area_prev_t, uruk_area_to_ttk, fba_area_to_ttk, rem_armour_area_to_ttk, sundered_area_to_ttk
                if not _ab_or_sunder_active:
                    return
                t_cap = ttk_v if ttk_v >= 0.0 else t_to
                t_end = min(t_to, t_cap)
                if t_end <= ab_area_prev_t + 1e-12:
                    return
                dt_ab = t_end - ab_area_prev_t
                if uruk_stacks > 0:
                    uruk_area_to_ttk += float(uruk_stacks) * dt_ab
                fba_ov = 0.0
                if fully_broken_until_t > ab_area_prev_t:
                    fba_ov = min(t_end, fully_broken_until_t) - ab_area_prev_t
                    if fba_ov > 0.0:
                        fba_area_to_ttk += fba_ov
                if sundered_until_t > ab_area_prev_t and fully_broken_until_t > ab_area_prev_t:
                    _sun_end = min(t_end, sundered_until_t, fully_broken_until_t)
                    if _sun_end > ab_area_prev_t:
                        sundered_area_to_ttk += _sun_end - ab_area_prev_t
                non_fba_dt = max(0.0, dt_ab - fba_ov)
                if non_fba_dt > 0.0:
                    cur_rem_ar = (
                        eff_boss_armour
                        if (ab_area_prev_t - partial_ab_last_t) > fba_dur_s
                        else max(0.0, eff_boss_armour - broken_armour_accum)
                    )
                    rem_armour_area_to_ttk += cur_rem_ar * non_fba_dt
                ab_area_prev_t = t_end

            def _advance_bleed_to(t_to: float) -> None:
                nonlocal \
                    active_bleeds, \
                    cached_bdps, \
                    bdps_dirty, \
                    bleed_dmg_tot, \
                    cum_d, \
                    cum_ds, \
                    ttk_v, \
                    t_prev, \
                    mid_rec, \
                    cum_d_mid, \
                    cum_ds_mid, \
                    cum_hit_base_mid, \
                    cum_hit_base_s_mid, \
                    bleed_dmg_mid, \
                    uruk_stacks_at_ttk, \
                    full_breaks_to_ttk
                if t_to <= t_prev + 1e-12:
                    t_prev = t_to
                    return
                if not active_bleeds:
                    if not mid_rec and t_to >= t_mid_s - 1e-12:
                        cum_d_mid = cum_d
                        cum_ds_mid = cum_ds
                        cum_hit_base_mid = cum_hit_base
                        cum_hit_base_s_mid = cum_hit_base_s
                        bleed_dmg_mid = bleed_dmg_tot
                        mid_rec = True
                    t_prev = t_to
                    return
                tp = t_prev
                t_to_m = t_to - 1e-12
                while tp < t_to_m:
                    tp_eps = tp + 1e-9
                    if active_bleeds and active_bleeds[0][0] <= tp_eps:
                        active_bleeds = [x for x in active_bleeds if x[0] > tp_eps]
                        bdps_dirty = True
                    tn = t_to
                    if not mid_rec and tp < t_mid_s < tn:
                        tn = t_mid_s
                    if active_bleeds:
                        ex0 = active_bleeds[0][0]
                        if tp_eps < ex0 < t_to_m and ex0 < tn:
                            tn = ex0
                    if bdps_dirty:
                        cached_bdps = _expected_max_bleed_dps(active_bleeds)
                        bdps_dirty = False
                    if cached_bdps > 0.0:
                        _bleed_uruk_m = (
                            (1.0 + 0.05 * float(uruk_stacks)) if (dynamic_ab_active and uruk_stacks > 0) else 1.0
                        )
                        _eff_bdps = cached_bdps * _bleed_uruk_m
                        seg_b = _eff_bdps * (tn - tp)
                        if ttk_v < 0.0 and cum_d + seg_b >= boss_eff_hp:
                            ttk_v = tp + (boss_eff_hp - cum_d) / _eff_bdps
                            uruk_stacks_at_ttk = uruk_stacks
                            full_breaks_to_ttk = total_full_breaks
                        bleed_dmg_tot += seg_b
                        cum_d += seg_b
                        cum_ds += seg_b
                    if not mid_rec and tn >= t_mid_s - 1e-12:
                        cum_d_mid = cum_d
                        cum_ds_mid = cum_ds
                        cum_hit_base_mid = cum_hit_base
                        cum_hit_base_s_mid = cum_hit_base_s
                        bleed_dmg_mid = bleed_dmg_tot
                        mid_rec = True
                    tp = tn
                t_prev = t_to

            def _aggravate_active_bleeds(hit_prob_ev: float) -> None:
                """P2-10: Update per-active-Bleed Aggravation causally on each eligible hit (`Keywords.txt:2436-2452`)."""
                nonlocal bdps_dirty
                if bleed_crimson_assault or bleed_aggravate_chance <= 1e-9 or not active_bleeds:
                    return
                p_agg_h = min(1.0, bleed_aggravate_chance * max(0.0, min(1.0, hit_prob_ev)))
                if p_agg_h <= 1e-9:
                    return
                keep_u = 1.0 - p_agg_h
                changed = False
                for item in active_bleeds:
                    if item[3] < 1.0 - 1e-9:
                        item[3] = 1.0 - (1.0 - item[3]) * keep_u
                        changed = True
                if changed:
                    bdps_dirty = True

            def _maybe_inflict_bleed(
                ev_t: float, pre_mit_phys: float, chance: float, *, extra_bleed_more: float = 1.0
            ) -> None:
                nonlocal active_bleeds, bdps_dirty
                if can_bleed_phys and pre_mit_phys > 1e-6 and chance > 1e-9:
                    p_inf = min(1.0, max(0.0, chance))
                    base_rate = pre_mit_phys * bleed_base_mag_mult * extra_bleed_more
                    if base_rate > 1e-6:
                        ex_new = ev_t + bleed_dur_s
                        p_agg_init = 1.0 if bleed_crimson_assault else 0.0
                        # Prune strictly dominated older bleeds (p==1, lower base_rate, lower/eq p_agg, earlier expiry)
                        if p_inf >= 1.0 - 1e-9 and active_bleeds:
                            active_bleeds = [
                                x
                                for x in active_bleeds
                                if not (x[0] <= ex_new and x[2] <= base_rate and x[3] <= p_agg_init + 1e-9)
                            ]
                        # Skip if strictly dominated by an existing guaranteed stronger bleed with later expiry
                        for x in active_bleeds:
                            if x[1] >= 1.0 - 1e-9 and x[0] >= ex_new and x[2] >= base_rate and x[3] >= p_agg_init:
                                return
                        active_bleeds.append([ex_new, p_inf, base_rate, p_agg_init])
                        bdps_dirty = True

            def _resolve_ev(
                slot_id: int,
                en_e_: float,
                ph_e_: float,
                hit_e_: float,
                en_u_: float,
                ph_u_: float,
                hit_u_: float,
                sc_m: float,
                p_e_: float,
                hc_ev_: float,
                hc_eff_: float,
                hc_base_v: float,
                phys_taken_m: float,
                *,
                nonphys_taken_m: float = 1.0,
                ev_mult_v: float = 1.0,
                imp_hit_prob: float = 1.0,
                can_push_f: bool = True,
                can_push_s: bool = True,
                use_skip: bool = False,
                req_sec: bool = False,
                cold_frac_e: float | None = None,
                cold_frac_u: float | None = None,
                life_leech_mult: float | None = None,
                mana_leech_mult: float | None = None,
                phys_only_more_m: float = 1.0,
            ) -> tuple[float, float]:
                nonlocal imp_dmg_f, imp_dmg_s
                nonlocal broken_armour_accum, partial_ab_last_t, fully_broken_until_t
                nonlocal sundered_until_t, sundered_applications, sundered_cleared_by_ew
                nonlocal uruk_stacks, total_full_breaks, exploit_consumes
                if ev_mult_v <= 1e-9 or sc_m <= 1e-12 or hc_eff_ <= 1e-12:
                    return 0.0, 0.0
                if phys_only_more_m != 1.0:
                    ph_e_ = ph_e_ * phys_only_more_m
                    hit_e_ = hit_e_ * phys_only_more_m
                    ph_u_ = ph_u_ * phys_only_more_m
                    hit_u_ = hit_u_ * phys_only_more_m
                if _ab_or_sunder_active:
                    _s_has_uruk, _s_has_ew, _s_ab_more_m, _s_has_meg = _slot_ab_cfg[slot_id]
                    _is_fba_now = True if bp.enemy_fully_broken_armour else (cur_ev_t < fully_broken_until_t - 1e-9)
                    if not _is_fba_now:
                        sundered_until_t = -1.0
                    _is_sundered_now = _is_fba_now and (cur_ev_t < sundered_until_t - 1e-9)
                    if (
                        dynamic_ab_active
                        and (not _is_fba_now)
                        and broken_armour_accum > 0.0
                        and (cur_ev_t - partial_ab_last_t) > fba_dur_s
                    ):
                        broken_armour_accum = 0.0
                    # Priority-1 `Keywords.txt:1755-1764, 1793-1799`: partial Armour Break reduces enemy Armour
                    # continuously BEFORE reaching Fully Broken Armour (`0.0` while FBA, else `base - broken`).
                    _cur_rem_armour = 0.0 if _is_fba_now else max(0.0, eff_boss_armour - broken_armour_accum)
                    _consume_fba = bool(_s_has_ew and _is_fba_now and dynamic_ab_active)
                    if _consume_fba:
                        sc_m = sc_m * 1.40
                    # Sundered Armour (`Keywords.txt:5518-5537`): ADDITIONAL +25% Physical Damage Taken from Hits,
                    # stacking additively with Fully Broken Armour's +25% (+50% total Phys Hit Taken!).
                    _phys_taken_eff = (
                        phys_taken_m
                        + 0.05 * float(uruk_stacks)
                        + (M.FULLY_BROKEN_ARMOUR_PHYS_TAKEN_INC if _is_fba_now else 0.0)
                        + (0.25 if _is_sundered_now else 0.0)
                    )
                    _imp_fba_flag = _is_fba_now
                    _imp_phys_taken_arg = (
                        (_phys_taken_eff / (1.0 + M.FULLY_BROKEN_ARMOUR_PHYS_TAKEN_INC))
                        if _is_fba_now
                        else _phys_taken_eff
                    )
                else:
                    _s_has_uruk = False
                    _s_has_ew = False
                    _s_ab_more_m = 1.0
                    _s_has_meg = False
                    _is_fba_now = bp.enemy_fully_broken_armour
                    _is_sundered_now = False
                    _cur_rem_armour = eff_boss_armour
                    _consume_fba = False
                    _phys_taken_eff = phys_taken_m
                    _imp_fba_flag = bp.enemy_fully_broken_armour
                    _imp_phys_taken_arg = phys_taken_m
                _default_ll_m = (
                    0.0
                    if (wc_has_vampirism and gg.get("phys_life_leech", 0.0) <= 0.0)
                    else (alt_ll_ratio_life if has_mixed_dw_ll else 1.0)
                )
                _llm = _default_ll_m if life_leech_mult is None else float(life_leech_mult)
                _mlm = (
                    (alt_ll_ratio_mana if has_mixed_dw_ml else 1.0)
                    if mana_leech_mult is None
                    else float(mana_leech_mult)
                )
                if cold_leech_enabled and track_leech_pass:
                    # Callers that omit explicit `cold_frac_e`/`cold_frac_u` (Sandblast, Bloodied Blade, Sand Scour)
                    # share the same base weapon/gear cold fraction as Cyclone (`cyc_e`/`cyc_u`).
                    _cf_dict = h0.get("_cf") or {}
                    _cf_e = float(_cf_dict.get("cyc_e", 0.0)) if cold_frac_e is None else float(cold_frac_e)
                    _cf_u = float(_cf_dict.get("cyc_u", 0.0)) if cold_frac_u is None else float(cold_frac_u)
                else:
                    _cf_e = _cf_u = 0.0
                if any_impale_active and 0 <= slot_id <= 4:
                    eff_can_push_f = (
                        can_push_f
                        if eff_malice_impale
                        else ((wc_has_impale and slot_id == slot_wc) or (sb_has_impale and slot_id == slot_sb))
                    )
                    eff_can_push_s = (
                        can_push_s
                        if eff_malice_impale
                        else ((wc_has_impale and slot_id == slot_wc) or (sb_has_impale and slot_id == slot_sb))
                    )
                    nonphys_ev = ev_mult_v * (p_e_ * en_e_ + (1.0 - p_e_) * en_u_) * sc_m * nonphys_taken_m * hc_ev_
                    if use_imp_cache:
                        phys_f = cached_phys_f[cur_ev_idx]
                        if track_leech_pass and cached_leech_f:
                            ev_leech_phys[cur_ev_idx] = cached_leech_f[cur_ev_idx]
                            if cold_leech_enabled:
                                _cold_ev_i = nonphys_ev * (p_e_ * _cf_e + (1.0 - p_e_) * _cf_u)
                                if _cold_ev_i <= 1e-12:
                                    ev_leech_life[cur_ev_idx] = ev_leech_phys[cur_ev_idx] * _llm
                                else:
                                    _inv_hce_i = 1.0 / max(1e-6, ev_mult_v * hc_eff_)
                                    _t_1_i = (phys_f + nonphys_ev) * _inv_hce_i
                                    _elig_1_i = (phys_f + _cold_ev_i) * _inv_hce_i
                                    _c_life_i = (
                                        _elig_1_i
                                        if _t_1_i <= leech_cap_v
                                        else (leech_cap_v * _elig_1_i / _t_1_i)
                                        if _t_1_i > 1e-9
                                        else 0.0
                                    )
                                    ev_leech_life[cur_ev_idx] = ev_mult_v * hc_eff_ * _c_life_i * _llm
                            elif _track_life_leech:
                                ev_leech_life[cur_ev_idx] = cached_leech_f[cur_ev_idx] * _llm
                            if _track_mana_leech:
                                ev_leech_mana[cur_ev_idx] = cached_leech_f[cur_ev_idx] * _mlm
                    else:
                        # Per-outcome combined (base_phys + extracted_impale) resolved BEFORE nonlinear Armour
                        # and BEFORE probability weighting across empowered/unempowered & queue outcomes!
                        inv_hcb = 1.0 / max(1e-6, hc_base_v)
                        np_e_single = en_e_ * inv_hcb * sc_m * nonphys_taken_m
                        np_u_single = en_u_ * inv_hcb * sc_m * nonphys_taken_m
                        phys_f, ex_f = imp_f.process_hit(
                            slot_id,
                            imp_hit_prob,
                            hit_e_ * sc_m,
                            can_push_emp=eff_can_push_f,
                            use_slot_skip=use_skip,
                            require_secondary=req_sec,
                            base_extract_phys_hit=hit_u_ * sc_m,
                            base_emp_phys_hit=hit_e_ * sc_m,
                            boss_armour=_cur_rem_armour,
                            fully_broken_armour=_imp_fba_flag,
                            return_combined_phys=True,
                            phys_taken_mult=_imp_phys_taken_arg,
                            leech_hit_cap=leech_cap_v,
                            nonphys_emp_hit=np_e_single,
                            nonphys_extract_hit=np_u_single,
                        )
                        imp_dmg_f += ex_f
                        if track_leech_pass:
                            ev_leech_phys[cur_ev_idx] = imp_f.last_capped_phys
                            if cold_leech_enabled:
                                _cold_ev_i = nonphys_ev * (p_e_ * _cf_e + (1.0 - p_e_) * _cf_u)
                                if _cold_ev_i <= 1e-12:
                                    ev_leech_life[cur_ev_idx] = ev_leech_phys[cur_ev_idx] * _llm
                                else:
                                    _inv_hce_i = 1.0 / max(1e-6, ev_mult_v * hc_eff_)
                                    _t_1_i = (phys_f + nonphys_ev) * _inv_hce_i
                                    _elig_1_i = (phys_f + _cold_ev_i) * _inv_hce_i
                                    _c_life_i = (
                                        _elig_1_i
                                        if _t_1_i <= leech_cap_v
                                        else (leech_cap_v * _elig_1_i / _t_1_i)
                                        if _t_1_i > 1e-9
                                        else 0.0
                                    )
                                    ev_leech_life[cur_ev_idx] = ev_mult_v * hc_eff_ * _c_life_i * _llm
                            elif _track_life_leech:
                                ev_leech_life[cur_ev_idx] = imp_f.last_capped_phys * _llm
                            if _track_mana_leech:
                                ev_leech_mana[cur_ev_idx] = imp_f.last_capped_phys * _mlm
                        if rec_imp_cache:
                            cached_phys_f[cur_ev_idx] = phys_f
                            if track_leech_pass:
                                cached_leech_f[cur_ev_idx] = imp_f.last_capped_phys
                    if use_imp_s_cache:
                        phys_s = cached_phys_s[cur_ev_idx]
                    else:
                        phys_s, ex_s = imp_s.process_hit(
                            slot_id,
                            imp_hit_prob,
                            hit_e_ * sc_m,
                            can_push_emp=eff_can_push_s,
                            use_slot_skip=use_skip,
                            require_secondary=req_sec,
                            base_extract_phys_hit=hit_u_ * sc_m,
                            base_emp_phys_hit=hit_e_ * sc_m,
                            boss_armour=_cur_rem_armour,
                            fully_broken_armour=_imp_fba_flag,
                            return_combined_phys=True,
                            phys_taken_mult=_imp_phys_taken_arg,
                        )
                        imp_dmg_s += ex_s
                        if rec_imp_s_cache:
                            cached_phys_s[cur_ev_idx] = phys_s
                    if _ab_or_sunder_active:
                        if _consume_fba:
                            if sundered_until_t > cur_ev_t:
                                sundered_cleared_by_ew += 1
                            fully_broken_until_t = -1.0
                            sundered_until_t = -1.0
                            broken_armour_accum = 0.0
                            exploit_consumes += 1
                        elif _s_has_meg and _is_fba_now:
                            # Keywords.txt:5530-5532: Sundered Armour has the same duration as Fully Broken Armour,
                            # and the duration is refreshed when applied!
                            if bp.enemy_fully_broken_armour:
                                sundered_until_t = 1e9
                            else:
                                fully_broken_until_t = cur_ev_t + fba_dur_s
                                sundered_until_t = fully_broken_until_t
                            sundered_applications += 1
                        elif dynamic_ab_active and (not _is_fba_now) and (not _s_has_ew) and phys_f > 0.0:
                            if cur_ev_t - partial_ab_last_t > fba_dur_s:
                                broken_armour_accum = 0.0
                            _ab_amt = (
                                phys_f
                                * (base_ab_phys_pct / 100.0)
                                * (1.0 + inc_armour_break_pct / 100.0)
                                * _s_ab_more_m
                            )
                            broken_armour_accum += _ab_amt
                            partial_ab_last_t = cur_ev_t
                            if broken_armour_accum >= eff_boss_armour:
                                fully_broken_until_t = cur_ev_t + fba_dur_s
                                broken_armour_accum = 0.0
                                total_full_breaks += 1
                                if _s_has_uruk:
                                    if uruk_stacks < 4:
                                        uruk_stacks += 1
                                    uruk_full_break_times.append(round(cur_ev_t, 3))
                    return (nonphys_ev + phys_f) * cur_attr_hit_m, (nonphys_ev + phys_s) * cur_attr_hit_m
                tot_e_, p_e_out = _resolve_hit_with_armour(
                    en_e_,
                    ph_e_,
                    hit_e_,
                    sc_m,
                    hc_ev_,
                    _phys_taken_eff,
                    nonphys_taken_m,
                    fully_broken_override=_is_fba_now if _ab_or_sunder_active else None,
                    additive_fba_already_in_phys_taken=_ab_or_sunder_active,
                    armour_override=_cur_rem_armour if _ab_or_sunder_active else None,
                )
                tot_u_, p_u_out = _resolve_hit_with_armour(
                    en_u_,
                    ph_u_,
                    hit_u_,
                    sc_m,
                    hc_ev_,
                    _phys_taken_eff,
                    nonphys_taken_m,
                    fully_broken_override=_is_fba_now if _ab_or_sunder_active else None,
                    additive_fba_already_in_phys_taken=_ab_or_sunder_active,
                    armour_override=_cur_rem_armour if _ab_or_sunder_active else None,
                )
                if _ab_or_sunder_active:
                    _phys_post_ab = ev_mult_v * (p_e_ * p_e_out + (1.0 - p_e_) * p_u_out)
                    if _consume_fba:
                        if sundered_until_t > cur_ev_t:
                            sundered_cleared_by_ew += 1
                        fully_broken_until_t = -1.0
                        sundered_until_t = -1.0
                        broken_armour_accum = 0.0
                        exploit_consumes += 1
                    elif _s_has_meg and _is_fba_now:
                        # Keywords.txt:5530-5532: Sundered Armour has the same duration as Fully Broken Armour,
                        # and the duration is refreshed when applied!
                        if bp.enemy_fully_broken_armour:
                            sundered_until_t = 1e9
                        else:
                            fully_broken_until_t = cur_ev_t + fba_dur_s
                            sundered_until_t = fully_broken_until_t
                        sundered_applications += 1
                    elif dynamic_ab_active and (not _is_fba_now) and (not _s_has_ew) and _phys_post_ab > 0.0:
                        if cur_ev_t - partial_ab_last_t > fba_dur_s:
                            broken_armour_accum = 0.0
                        _ab_amt = (
                            _phys_post_ab
                            * (base_ab_phys_pct / 100.0)
                            * (1.0 + inc_armour_break_pct / 100.0)
                            * _s_ab_more_m
                        )
                        broken_armour_accum += _ab_amt
                        partial_ab_last_t = cur_ev_t
                        if broken_armour_accum >= eff_boss_armour:
                            fully_broken_until_t = cur_ev_t + fba_dur_s
                            broken_armour_accum = 0.0
                            total_full_breaks += 1
                            if _s_has_uruk:
                                if uruk_stacks < 4:
                                    uruk_stacks += 1
                                uruk_full_break_times.append(round(cur_ev_t, 3))
                if track_leech_pass:
                    inv_hce = 1.0 / max(1e-6, hc_eff_)
                    t_e_1 = tot_e_ * inv_hce
                    p_e_1 = p_e_out * inv_hce
                    c_e_1 = p_e_1 if t_e_1 <= leech_cap_v else (leech_cap_v * (p_e_1 / t_e_1)) if t_e_1 > 1e-9 else 0.0
                    t_u_1 = tot_u_ * inv_hce
                    p_u_1 = p_u_out * inv_hce
                    c_u_1 = p_u_1 if t_u_1 <= leech_cap_v else (leech_cap_v * (p_u_1 / t_u_1)) if t_u_1 > 1e-9 else 0.0
                    ev_leech_phys[cur_ev_idx] = ev_mult_v * hc_eff_ * (p_e_ * c_e_1 + (1.0 - p_e_) * c_u_1)
                    if cold_leech_enabled:
                        np_e_1 = en_e_ * sc_m * nonphys_taken_m * hc_ev_ * inv_hce
                        np_u_1 = en_u_ * sc_m * nonphys_taken_m * hc_ev_ * inv_hce
                        el_e_1 = p_e_1 + np_e_1 * _cf_e
                        el_u_1 = p_u_1 + np_u_1 * _cf_u
                        cl_e_1 = (
                            el_e_1 if t_e_1 <= leech_cap_v else (leech_cap_v * el_e_1 / t_e_1) if t_e_1 > 1e-9 else 0.0
                        )
                        cl_u_1 = (
                            el_u_1 if t_u_1 <= leech_cap_v else (leech_cap_v * el_u_1 / t_u_1) if t_u_1 > 1e-9 else 0.0
                        )
                        ev_leech_life[cur_ev_idx] = ev_mult_v * hc_eff_ * (p_e_ * cl_e_1 + (1.0 - p_e_) * cl_u_1) * _llm
                    elif _track_life_leech:
                        ev_leech_life[cur_ev_idx] = ev_leech_phys[cur_ev_idx] * _llm
                    if _track_mana_leech:
                        ev_leech_mana[cur_ev_idx] = ev_leech_phys[cur_ev_idx] * _mlm
                d_no_imp = ev_mult_v * (p_e_ * tot_e_ + (1.0 - p_e_) * tot_u_) * cur_attr_hit_m
                return d_no_imp, d_no_imp

            bc_ground_wins = tr.get("bc_ground_windows") or ()
            shock_until_t = -1.0
            shock_ev_hit_cnt = 0
            shock_ev_tot_cnt = 0
            cyc_el_hits_pass = 0
            cyc_tot_hits_pass = 0

            def _is_boss_shocked(t_q: float) -> bool:
                if disable_ele_shock:
                    return False
                if t_q <= shock_until_t + 1e-9:
                    return True
                for _gs, _ge in bc_ground_wins:
                    if _gs <= t_q <= _ge + 1e-9:
                        return True
                return False

            cur_ev_bc_p = 0.0

            def _interp_triple(
                h0_: dict,
                hb_: dict,
                h0_s_: dict,
                hb_s_: dict,
                key_: str,
                p_bl_: float,
                ti_frac_: float,
            ) -> tuple[float, float, float]:
                return _interp_triple_core(h0_, hb_, h0_s_, hb_s_, key_, p_bl_, ti_frac_, p_bc=cur_ev_bc_p)

            for idx_e, (ev_t, ev_k, ev_v, ev_ws1, ev_ci) in enumerate(all_events):
                cur_ev_idx = idx_e
                cur_ev_t = ev_t
                cur_ev_bc_p = ev_bc_probs[idx_e] if _any_blazing_boss else 0.0
                _integrate_ab_area_to(ev_t)
                cur_attr_hit_m = (1.0 + min(attr_max_pct_ep, float(int(ev_t // 2.0))) / 100.0) if use_attrition else 1.0
                _advance_bleed_to(ev_t)

                if any_impale_active and (not use_imp_cache or not use_imp_s_cache):
                    if ev_k in ("cost_icry", "cost_icry_echo"):
                        if not use_imp_cache:
                            imp_f.reset_charges()
                        if not use_imp_s_cache:
                            imp_s.reset_charges()
                    elif ev_k == "cost_wc":
                        s_ch = (
                            JointTirelessImpaleTracker.STANCE_SAND_ODD
                            if (ev_ci & 1)
                            else JointTirelessImpaleTracker.STANCE_SAND_EVEN
                        )
                        if not use_imp_cache:
                            imp_f.start_cast(slot_wc, 1.0, inherit_secondary_stance=s_ch)
                        if not use_imp_s_cache:
                            imp_s.start_cast(slot_wc, 1.0, inherit_secondary_stance=s_ch)
                    elif ev_k == "cost_sb":
                        if not use_imp_cache:
                            imp_f.start_cast(slot_sb, 1.0)
                        if not use_imp_s_cache:
                            imp_s.start_cast(slot_sb, 1.0)
                    elif ev_k == "cost_bb":
                        pb_c = cycle_records[ev_ci]["p_blood"]
                        if not use_imp_cache:
                            imp_f.start_cast(slot_bb, pb_c, record_stance=JointTirelessImpaleTracker.STANCE_BLOOD)
                        if not use_imp_s_cache:
                            imp_s.start_cast(slot_bb, pb_c, record_stance=JointTirelessImpaleTracker.STANCE_BLOOD)
                    elif ev_k in ("cyc_hit", "cyc_wave") and ev_ci != cyc_started_ci:
                        cyc_started_ci = ev_ci
                        if bp.stance_mode == "sand_wc_blood_cyc":
                            if not use_imp_cache:
                                imp_f.start_cast(
                                    slot_cyc, 1.0, inherit_secondary_stance=JointTirelessImpaleTracker.STANCE_BLOOD
                                )
                            if not use_imp_s_cache:
                                imp_s.start_cast(
                                    slot_cyc, 1.0, inherit_secondary_stance=JointTirelessImpaleTracker.STANCE_BLOOD
                                )
                        else:
                            if not use_imp_cache:
                                imp_f.start_cast(slot_cyc, 1.0, p_secondary=0.0)
                            if not use_imp_s_cache:
                                imp_s.start_cast(slot_cyc, 1.0, p_secondary=0.0)
                    elif ev_k == "ss_hit":
                        ps_c = cycle_records[ev_ci]["p_sand"]
                        s_ch = (
                            JointTirelessImpaleTracker.STANCE_SAND_ODD
                            if (ev_ci & 1)
                            else JointTirelessImpaleTracker.STANCE_SAND_EVEN
                        )
                        if not use_imp_cache:
                            imp_f.start_cast(slot_ss, 1.0, p_secondary=ps_c, record_secondary_stance=s_ch)
                        if not use_imp_s_cache:
                            imp_s.start_cast(slot_ss, 1.0, p_secondary=ps_c, record_secondary_stance=s_ch)

                in_ll = (phase_mode == "low") or (phase_mode == "causal_ttk" and cum_d >= low_life_dmg_threshold)
                h0 = hits_lo_0 if in_ll else hits_hi_0
                hb = hits_lo_b if in_ll else hits_hi_b
                h0_s = hits_lo_0_s if in_ll else hits_hi_0_s
                hb_s = hits_lo_b_s if in_ll else hits_hi_b_s
                m_cf = mark_cond_inc_frac_ll if in_ll else mark_cond_inc_frac
                m_cf_w1 = mark_cond_inc_frac_ws1_ll if in_ll else mark_cond_inc_frac_ws1

                bm_ev = ev_buff_mults[idx_e]
                hc_ev = ev_hc_mults[idx_e]
                hc_base_ev = hit_chance_ws1 if (ev_ws1 and use_ws1_ruin) else hit_chance
                hc_eff = min(1.0, hc_base_ev * hc_ev)
                mc_ev = ev_mark_cons[idx_e]
                p_e = ev_emp_probs[idx_e]
                cid = ev_cast_ids[idx_e]
                p_bl = ev_bleed_probs[idx_e]
                shock_on_ev = _is_boss_shocked(ev_t)
                shock_inc_ev = 0.20 if shock_on_ev else 0.0
                parry_m_ev = ev_parried_mults[idx_e] if _has_parried_boss else 1.0
                shock_m_ev = (1.0 + shock_inc_ev) * parry_m_ev
                ow_phys_m = (1.0 + 0.15 * ev_ow_probs[idx_e] + shock_inc_ev) * parry_m_ev
                if ev_k in (
                    "wc_strike",
                    "wc_sand_emp",
                    "wc_sand_un",
                    "cyc_hit",
                    "cyc_wave",
                    "ss_hit",
                    "ss_disk",
                    "bb_hit",
                    "bb_expl",
                    "sb_hit",
                    "bc_hit",
                    "eng_hit",
                ):
                    shock_ev_tot_cnt += 1
                    if shock_on_ev:
                        shock_ev_hit_cnt += 1
                ti_frac = ev_timed_inc[idx_e] * 0.01 if has_timed_inc else 0.0
                cr_ev = cycle_records[ev_ci]
                if wc_has_combo_finisher:
                    wc_combo_m = 1.50 if cr_ev["combo_ready"] else 1.0
                elif wc_has_culmination:
                    wc_combo_m = 1.0 + 0.04 * min(10, int(cr_ev["combo_stacks"]))
                else:
                    wc_combo_m = 1.0
                ev_dmg = ev_dmg_st = 0.0
                done_slot = -1

                if ev_k == "wc_strike":
                    done_slot = slot_wc
                    en_e, ph_e, hit_e = _interp_triple(h0, hb, h0_s, hb_s, "wc_st_e", p_bl, ti_frac)
                    en_u, ph_u, hit_u = _interp_triple(h0, hb, h0_s, hb_s, "wc_st_u", p_bl, ti_frac)
                    m_mark = 1.0 + mc_ev * m_cf
                    # Priority-1/2 (Ancestral_Boost.txt:44-50, CalcSetup.lua:1029-1031, CalcOffence.lua:3878):
                    # Ancestral Boost on non-Slam Strikes grants +2 AdditionalStrikeTarget (0% single-target damage on lone boss;
                    # CalcOffence.lua:3878 also excludes Channel skills from AncestralCallDamageEffect). Never credit free 1.50x!
                    wc_ac_m = 1.0
                    # Priority-1 Vampirism (`sup_dex.lua:SupportVampirismPlayer`, `Keywords.txt:7172-7188`):
                    # Chronological 6.0s CD Vampiric Boost = 30% more Physical damage + 30% Phys Life Leech!
                    # Never double-stack with Weapon Mastery: Determination (`eff_det_vampiric`).
                    _wc_vamp_now = bool(cr_ev.get("wc_vamp_boosted", False))
                    _wc_vamp_phys_m = (1.30 / (1.15 if eff_det_vampiric else 1.0)) if _wc_vamp_now else 1.0
                    _base_ll_wc = float(gg.get("phys_life_leech", 0.0))
                    _wc_vamp_ll_m = (
                        (((_base_ll_wc + 30.0) / _base_ll_wc) if _base_ll_wc > 0.0 else 30.0) if _wc_vamp_now else None
                    )
                    sc_wc = wc_combo_m * cr_ev["wc_burgeon_m"] * cr_ev.get("wc_rf2_m", 1.0) * wc_ac_m * bm_ev * m_mark
                    ev_dmg, ev_dmg_st = _resolve_ev(
                        slot_wc,
                        en_e,
                        ph_e,
                        hit_e,
                        en_u,
                        ph_u,
                        hit_u,
                        sc_wc,
                        p_e,
                        hc_ev,
                        hc_eff,
                        hc_base_ev,
                        ow_phys_m,
                        nonphys_taken_m=shock_m_ev,
                        imp_hit_prob=hc_eff,
                        can_push_f=True,
                        can_push_s=True,
                        cold_frac_e=(h0.get("_cf") or {}).get("wc_st_e") if cold_leech_enabled else None,
                        cold_frac_u=(h0.get("_cf") or {}).get("wc_st_u") if cold_leech_enabled else None,
                        life_leech_mult=_wc_vamp_ll_m,
                        phys_only_more_m=_wc_vamp_phys_m,
                    )
                    _aggravate_active_bleeds(hc_eff)
                    _maybe_inflict_bleed(
                        ev_t, (p_e * hit_e + (1.0 - p_e) * hit_u) * sc_wc, bleed_chance_frac_ws2 * hc_eff
                    )
                    # Strike event only, including impales extracted by the strike. Exclude later waves and DoT.
                    if phase_mode == "high":
                        releases.append((ev_t, cr_ev["wc_swing_t"], ev_dmg))
                    wc_tot += ev_dmg
                elif ev_k in ("wc_sand_emp", "wc_sand_un"):
                    done_slot = slot_wc
                    en_e, ph_e, hit_e = _interp_triple(h0, hb, h0_s, hb_s, "wc_sn_e", p_bl, ti_frac)
                    en_u, ph_u, hit_u = _interp_triple(h0, hb, h0_s, hb_s, "wc_sn_u", p_bl, ti_frac)
                    m_mark = ev_v + mc_ev * m_cf
                    per_hit_m = (
                        wc_combo_m
                        * cr_ev["wc_burgeon_m"]
                        * cr_ev.get("wc_rf2_m", 1.0)
                        * bm_ev
                        * (m_mark / max(1e-9, ev_v))
                    )
                    ev_dmg, ev_dmg_st = _resolve_ev(
                        slot_wc,
                        en_e,
                        ph_e,
                        hit_e,
                        en_u,
                        ph_u,
                        hit_u,
                        per_hit_m,
                        p_e,
                        hc_ev,
                        hc_eff,
                        hc_base_ev,
                        ow_phys_m,
                        nonphys_taken_m=shock_m_ev,
                        ev_mult_v=ev_v,
                        imp_hit_prob=hc_eff,
                        can_push_f=True,
                        can_push_s=False,
                        req_sec=True,
                    )
                    _aggravate_active_bleeds(ev_v * hc_eff)
                    _maybe_inflict_bleed(
                        ev_t,
                        (p_e * hit_e + (1.0 - p_e) * hit_u) * wc_combo_m * cr_ev["wc_burgeon_m"] * bm_ev,
                        bleed_chance_frac_ws2 * ev_v * hc_eff,
                    )
                    wc_tot += ev_dmg
                elif ev_k == "cyc_hit":
                    done_slot = slot_cyc
                    # Check per-hit elemental state directly against `bc_ground_windows` (NOT channel start alone!)
                    bc_wins_ev = tr.get("bc_ground_windows") or ()
                    is_cyc_el = bool(has_bereks_grip or any(w0 - 1e-9 <= ev_t <= w1 + 1e-9 for w0, w1 in bc_wins_ev))
                    cyc_el_hits_pass += 1 if is_cyc_el else 0
                    cyc_tot_hits_pass += 1
                    _cyc_ke = "cyc_e_el" if is_cyc_el else "cyc_e"
                    _cyc_ku = "cyc_u_el" if is_cyc_el else "cyc_u"
                    _cf_h0 = h0.get("_cf") or {} if cold_leech_enabled else {}
                    en_e, ph_e, hit_e = _interp_triple(h0, hb, h0_s, hb_s, _cyc_ke, p_bl, ti_frac)
                    en_u, ph_u, hit_u = _interp_triple(h0, hb, h0_s, hb_s, _cyc_ku, p_bl, ti_frac)
                    el_c = max(0.0, ev_t - cr_ev["t_cyc_start"])
                    c_ac_m = 1.50 if (cr_ev.get("cyc_ac_boosted") and el_c <= 1.0 + 1e-9) else 1.0
                    c_mb = (
                        (1.40 if (cyc_has_mom and el_c >= t_2m) else 1.0)
                        * ((1.0 + min(0.40, 0.20 * el_c)) if cyc_has_burg else 1.0)
                        * cr_ev.get("cyc_rf2_m", 1.0)
                        * c_ac_m
                    )
                    m_mark = 1.0 + mc_ev * m_cf_w1
                    sc_cyc = c_mb * bm_ev * m_mark
                    ev_dmg, ev_dmg_st = _resolve_ev(
                        slot_cyc,
                        en_e,
                        ph_e,
                        hit_e,
                        en_u,
                        ph_u,
                        hit_u,
                        sc_cyc,
                        p_e,
                        hc_ev,
                        hc_eff,
                        hc_base_ev,
                        ow_phys_m,
                        nonphys_taken_m=shock_m_ev,
                        imp_hit_prob=hc_eff,
                        can_push_f=True,
                        can_push_s=False,
                        cold_frac_e=_cf_h0.get(_cyc_ke) if cold_leech_enabled else None,
                        cold_frac_u=_cf_h0.get(_cyc_ku) if cold_leech_enabled else None,
                        life_leech_mult=mh_ll_ratio,
                        mana_leech_mult=mh_ml_ratio,
                    )
                    if is_dw:
                        _lp_mh = ev_leech_phys[cur_ev_idx] if track_leech_pass else 0.0
                        _ll_mh = ev_leech_life[cur_ev_idx] if _track_life_leech else 0.0
                        _lm_mh = ev_leech_mana[cur_ev_idx] if _track_mana_leech else 0.0
                        _cyc_ke_oh = "cyc_e_el_oh" if is_cyc_el else "cyc_e_oh"
                        _cyc_ku_oh = "cyc_u_el_oh" if is_cyc_el else "cyc_u_oh"
                        en_eo, ph_eo, hit_eo = _interp_triple(h0, hb, h0_s, hb_s, _cyc_ke_oh, p_bl, ti_frac)
                        en_uo, ph_uo, hit_uo = _interp_triple(h0, hb, h0_s, hb_s, _cyc_ku_oh, p_bl, ti_frac)
                        ev_dmg_oh, ev_dmg_st_oh = _resolve_ev(
                            slot_cyc,
                            en_eo,
                            ph_eo,
                            hit_eo,
                            en_uo,
                            ph_uo,
                            hit_uo,
                            sc_cyc,
                            p_e,
                            hc_ev,
                            hc_eff,
                            hc_base_ev,
                            ow_phys_m,
                            nonphys_taken_m=shock_m_ev,
                            imp_hit_prob=hc_eff,
                            can_push_f=True,
                            can_push_s=False,
                            cold_frac_e=_cf_h0.get(_cyc_ke_oh) if cold_leech_enabled else None,
                            cold_frac_u=_cf_h0.get(_cyc_ku_oh) if cold_leech_enabled else None,
                            life_leech_mult=oh_ll_ratio,
                            mana_leech_mult=oh_ml_ratio,
                        )
                        ev_dmg += ev_dmg_oh
                        ev_dmg_st += ev_dmg_st_oh
                        if track_leech_pass:
                            ev_leech_phys[cur_ev_idx] += _lp_mh
                            if _track_life_leech:
                                ev_leech_life[cur_ev_idx] += _ll_mh
                            if _track_mana_leech:
                                ev_leech_mana[cur_ev_idx] += _lm_mh
                    # Cyclone.txt:52 applies the surface debuff on hit. Assume the default
                    # non-player Shock duration (Keywords.txt:574-577, Misc.lua:98 BaseShockDuration).
                    # Surface lifetime is separate. The sensitivity pass omits hit-applied Shock.
                    if is_cyc_el and (not disable_ele_shock):
                        shock_until_t = max(shock_until_t, ev_t + 8.0)
                    _aggravate_active_bleeds(hc_eff)
                    _maybe_inflict_bleed(
                        ev_t, (p_e * hit_e + (1.0 - p_e) * hit_u) * c_mb * bm_ev, bleed_chance_frac_ws1 * hc_eff
                    )
                elif ev_k == "bc_hit":
                    # Blade Conduit (`Blade_Conduit.txt:41-56`): Attack, Sword, AoE, Lightning, Nova (NO Melee tag ->
                    # NEVER consumes Infernal Cry empowerment; 100% Phys->Lightning -> 0 Phys/Bleed/Impale!)
                    en_b, ph_b, hit_b = _interp_triple(h0, hb, h0_s, hb_s, "bc_u", p_bl, ti_frac)
                    sc_bc = bm_ev
                    tot_bc_, _ = _resolve_hit_with_armour(en_b, ph_b, hit_b, sc_bc, hc_ev, ow_phys_m, shock_m_ev)
                    ev_dmg = ev_dmg_st = tot_bc_ * cur_attr_hit_m
                    sec_tot += ev_dmg
                elif ev_k == "eng_hit":
                    # Dual Greentusk Engage (`Engage.txt:52-57`): 2 separate weapon strikes (each 65% dmg) + 1 explosion,
                    # each mitigated individually through nonlinear Armour, plus per-hit capped Phys/Life/Mana leech!
                    en_gs, ph_gs, hit_gs = _interp_triple(h0, hb, h0_s, hb_s, "eng_s_u", p_bl, ti_frac)
                    en_ge, ph_ge, hit_ge = _interp_triple(h0, hb, h0_s, hb_s, "eng_e_u", p_bl, ti_frac)
                    tot_gs_, p_gs_out = _resolve_hit_with_armour(
                        en_gs, ph_gs, hit_gs, bm_ev, hc_ev, ow_phys_m, shock_m_ev
                    )
                    tot_ge_, p_ge_out = _resolve_hit_with_armour(
                        en_ge, ph_ge, hit_ge, bm_ev, hc_ev, ow_phys_m, shock_m_ev
                    )
                    if track_leech_pass:
                        inv_hce = 1.0 / max(1e-6, hc_eff)
                        t_s_1 = tot_gs_ * inv_hce
                        p_s_1 = p_gs_out * inv_hce
                        c_s_1 = (
                            p_s_1 if t_s_1 <= leech_cap_v else (leech_cap_v * (p_s_1 / t_s_1)) if t_s_1 > 1e-9 else 0.0
                        )
                        t_e_1 = tot_ge_ * inv_hce
                        p_e_1 = p_ge_out * inv_hce
                        c_e_1 = (
                            p_e_1 if t_e_1 <= leech_cap_v else (leech_cap_v * (p_e_1 / t_e_1)) if t_e_1 > 1e-9 else 0.0
                        )
                        lp_g = hc_eff * (2.0 * c_s_1 + c_e_1)
                        ev_leech_phys[cur_ev_idx] = lp_g
                        if cold_leech_enabled or _track_life_leech:
                            ev_leech_life[cur_ev_idx] = lp_g
                        if _track_mana_leech:
                            ev_leech_mana[cur_ev_idx] = lp_g
                    tot_g_ = 2.0 * tot_gs_ + tot_ge_
                    ev_dmg = ev_dmg_st = tot_g_ * cur_attr_hit_m
                    sec_tot += ev_dmg
                elif ev_k == "rd_hit":
                    en_r_e, ph_r_e, hit_r_e = _interp_triple(h0, hb, h0_s, hb_s, "rd_e", p_bl, ti_frac)
                    en_r_u, ph_r_u, hit_r_u = _interp_triple(h0, hb, h0_s, hb_s, "rd_u", p_bl, ti_frac)
                    sc_rd_b = bm_ev
                    ev_dmg, ev_dmg_st = _resolve_ev(
                        5,  # SLOT_RD
                        en_r_e,
                        ph_r_e,
                        hit_r_e,
                        en_r_u,
                        ph_r_u,
                        hit_r_u,
                        sc_rd_b,
                        p_e,
                        hc_ev,
                        hc_eff,
                        hc_base_ev,
                        ow_phys_m,
                        nonphys_taken_m=shock_m_ev,
                        imp_hit_prob=hc_eff,
                        can_push_f=False,
                        can_push_s=False,
                    )
                    sec_tot += ev_dmg
                elif ev_k == "cyc_wave":
                    done_slot = slot_cyc
                    bc_wins_ev = tr.get("bc_ground_windows") or ()
                    is_bw_el = bool(has_bereks_grip or any(w0 - 1e-9 <= ev_t <= w1 + 1e-9 for w0, w1 in bc_wins_ev))
                    en_e, ph_e, hit_e = _interp_triple(
                        h0, hb, h0_s, hb_s, "bw_e_el" if is_bw_el else "bw_e", p_bl, ti_frac
                    )
                    en_u, ph_u, hit_u = _interp_triple(
                        h0, hb, h0_s, hb_s, "bw_u_el" if is_bw_el else "bw_u", p_bl, ti_frac
                    )
                    el_c = max(0.0, ev_t - cr_ev["t_cyc_start"])
                    c_mb = (
                        (1.40 if (cyc_has_mom and el_c >= t_2m) else 1.0)
                        * ((1.0 + min(0.40, 0.20 * el_c)) if cyc_has_burg else 1.0)
                        * cr_ev.get("cyc_rf2_m", 1.0)
                    )
                    m_mark = ev_v + mc_ev * m_cf_w1
                    per_hit_m = c_mb * bm_ev * (m_mark / max(1e-9, ev_v))
                    ev_dmg, ev_dmg_st = _resolve_ev(
                        slot_cyc,
                        en_e,
                        ph_e,
                        hit_e,
                        en_u,
                        ph_u,
                        hit_u,
                        per_hit_m,
                        p_e,
                        hc_ev,
                        hc_eff,
                        hc_base_ev,
                        ow_phys_m,
                        nonphys_taken_m=shock_m_ev,
                        ev_mult_v=ev_v,
                        imp_hit_prob=0.65 * hc_eff,
                        can_push_f=True,
                        can_push_s=False,
                        req_sec=True,
                    )
                    _aggravate_active_bleeds(ev_v * hc_eff)
                    # Blood Waves innately inflict Bleeding on hit (Cyclone.txt:94)
                    _maybe_inflict_bleed(ev_t, (p_e * hit_e + (1.0 - p_e) * hit_u) * c_mb * bm_ev, ev_v * hc_eff)
                    sec_tot += ev_dmg
                elif ev_k == "ss_hit":
                    done_slot = slot_ss
                    en_e, ph_e, hit_e = _interp_triple(h0, hb, h0_s, hb_s, "ss_e", p_bl, ti_frac)
                    en_u, ph_u, hit_u = _interp_triple(h0, hb, h0_s, hb_s, "ss_u", p_bl, ti_frac)
                    m_mark = 1.0 + mc_ev * m_cf
                    sc_ss = bm_ev * m_mark
                    ev_dmg, ev_dmg_st = _resolve_ev(
                        slot_ss,
                        en_e,
                        ph_e,
                        hit_e,
                        en_u,
                        ph_u,
                        hit_u,
                        sc_ss,
                        p_e,
                        hc_ev,
                        hc_eff,
                        hc_base_ev,
                        ow_phys_m,
                        nonphys_taken_m=shock_m_ev,
                        imp_hit_prob=hc_eff,
                        can_push_f=True,
                        can_push_s=True,
                        cold_frac_e=(h0.get("_cf") or {}).get("wc_st_e") if cold_leech_enabled else None,
                        cold_frac_u=(h0.get("_cf") or {}).get("wc_st_u") if cold_leech_enabled else None,
                    )
                    _aggravate_active_bleeds(hc_eff)
                    _maybe_inflict_bleed(
                        ev_t, (p_e * hit_e + (1.0 - p_e) * hit_u) * bm_ev, bleed_chance_frac_ws2 * hc_eff
                    )
                    sec_tot += ev_dmg
                elif ev_k == "ss_disk":
                    done_slot = slot_ss
                    en_e, ph_e, hit_e = _interp_triple(h0, hb, h0_s, hb_s, "ssd_e", p_bl, ti_frac)
                    en_u, ph_u, hit_u = _interp_triple(h0, hb, h0_s, hb_s, "ssd_u", p_bl, ti_frac)
                    m_mark = ev_v + mc_ev * m_cf
                    per_hit_m = bm_ev * (m_mark / max(1e-9, ev_v))
                    ev_dmg, ev_dmg_st = _resolve_ev(
                        slot_ss,
                        en_e,
                        ph_e,
                        hit_e,
                        en_u,
                        ph_u,
                        hit_u,
                        per_hit_m,
                        p_e,
                        hc_ev,
                        hc_eff,
                        hc_base_ev,
                        ow_phys_m,
                        nonphys_taken_m=shock_m_ev,
                        ev_mult_v=ev_v,
                        imp_hit_prob=hc_eff,
                        can_push_f=True,
                        can_push_s=False,
                        req_sec=True,
                    )
                    _aggravate_active_bleeds(ev_v * hc_eff)
                    # P2-9: Route Sand Scour disk hits through _maybe_inflict_bleed!
                    _maybe_inflict_bleed(
                        ev_t, (p_e * hit_e + (1.0 - p_e) * hit_u) * bm_ev, bleed_chance_frac_ws2 * ev_v * hc_eff
                    )
                    sec_tot += ev_dmg
                elif ev_k == "bb_hit":
                    done_slot = slot_bb
                    en_e, ph_e, hit_e = _interp_triple(h0, hb, h0_s, hb_s, "bbs_e", p_bl, ti_frac)
                    en_u, ph_u, hit_u = _interp_triple(h0, hb, h0_s, hb_s, "bbs_u", p_bl, ti_frac)
                    m_mark = ev_v + mc_ev * m_cf
                    per_hit_m = bm_ev * (m_mark / max(1e-9, ev_v))
                    ev_dmg, ev_dmg_st = _resolve_ev(
                        slot_bb,
                        en_e,
                        ph_e,
                        hit_e,
                        en_u,
                        ph_u,
                        hit_u,
                        per_hit_m,
                        p_e,
                        hc_ev,
                        hc_eff,
                        hc_base_ev,
                        ow_phys_m,
                        nonphys_taken_m=shock_m_ev,
                        ev_mult_v=ev_v,
                        imp_hit_prob=hc_eff,
                        can_push_f=True,
                        can_push_s=True,
                        use_skip=True,
                    )
                    _aggravate_active_bleeds(ev_v * hc_eff)
                    # P2-8: Bloodied Blade ordinary 20Q = 20% more Bleed magnitude!
                    _maybe_inflict_bleed(
                        ev_t,
                        (p_e * hit_e + (1.0 - p_e) * hit_u) * bm_ev,
                        bleed_chance_frac_ws2 * ev_v * hc_eff,
                        extra_bleed_more=bb_20q_bleed_more,
                    )
                    sec_tot += ev_dmg
                elif ev_k == "bb_expl":
                    done_slot = slot_bb
                    en_e, ph_e, hit_e = _interp_triple(h0, hb, h0_s, hb_s, "bbe_e", p_bl, ti_frac)
                    en_u, ph_u, hit_u = _interp_triple(h0, hb, h0_s, hb_s, "bbe_u", p_bl, ti_frac)
                    m_mark = ev_v + mc_ev * m_cf
                    per_hit_m = bm_ev * (m_mark / max(1e-9, ev_v))
                    ev_dmg, ev_dmg_st = _resolve_ev(
                        slot_bb,
                        en_e,
                        ph_e,
                        hit_e,
                        en_u,
                        ph_u,
                        hit_u,
                        per_hit_m,
                        p_e,
                        hc_ev,
                        hc_eff,
                        hc_base_ev,
                        ow_phys_m,
                        nonphys_taken_m=shock_m_ev,
                        ev_mult_v=ev_v,
                        imp_hit_prob=hc_eff,
                        can_push_f=True,
                        can_push_s=True,
                        use_skip=True,
                    )
                    _aggravate_active_bleeds(ev_v * hc_eff)
                    # Bloodied Blade explosion innately inflicts Bleeding + 20Q 20% more Bleed magnitude (Bloodied_Blade.txt:61-66)
                    _maybe_inflict_bleed(
                        ev_t,
                        (p_e * hit_e + (1.0 - p_e) * hit_u) * bm_ev,
                        ev_v * hc_eff,
                        extra_bleed_more=bb_20q_bleed_more,
                    )
                    sec_tot += ev_dmg
                elif ev_k == "sb_hit":
                    done_slot = slot_sb
                    en_e, ph_e, hit_e = _interp_triple(h0, hb, h0_s, hb_s, "sb_e", p_bl, ti_frac)
                    en_u, ph_u, hit_u = _interp_triple(h0, hb, h0_s, hb_s, "sb_u", p_bl, ti_frac)
                    m_mark = 1.0 + mc_ev * m_cf
                    sb_rf2_m = ev_v if ev_v > 0.5 else 1.0
                    sc_sb = bm_ev * m_mark * sb_rf2_m
                    ev_dmg, ev_dmg_st = _resolve_ev(
                        slot_sb,
                        en_e,
                        ph_e,
                        hit_e,
                        en_u,
                        ph_u,
                        hit_u,
                        sc_sb,
                        p_e,
                        hc_ev,
                        hc_eff,
                        hc_base_ev,
                        ow_phys_m,
                        nonphys_taken_m=shock_m_ev,
                        imp_hit_prob=hc_eff,
                        can_push_f=True,
                        can_push_s=True,
                        cold_frac_e=(h0.get("_cf") or {}).get("wc_st_e") if cold_leech_enabled else None,
                        cold_frac_u=(h0.get("_cf") or {}).get("wc_st_u") if cold_leech_enabled else None,
                    )
                    _aggravate_active_bleeds(hc_eff)
                    # P2-9: Route Sandblast disk hits through _maybe_inflict_bleed!
                    _maybe_inflict_bleed(
                        ev_t, (p_e * hit_e + (1.0 - p_e) * hit_u) * sc_sb, bleed_chance_frac_ws2 * hc_eff
                    )
                    sb_tot += ev_dmg
                    sec_tot += ev_dmg

                if (
                    any_impale_active
                    and (not use_imp_cache or not use_imp_s_cache)
                    and done_slot >= 0
                    and cid >= 0
                    and last_idx_for_cid.get(cid) == idx_e
                ):
                    clr_st: int | None = None
                    if done_slot == slot_cyc:
                        clr_st = JointTirelessImpaleTracker.STANCE_BLOOD
                    elif done_slot == slot_wc:
                        clr_st = (
                            JointTirelessImpaleTracker.STANCE_SAND_ODD
                            if (ev_ci & 1)
                            else JointTirelessImpaleTracker.STANCE_SAND_EVEN
                        )
                    if not use_imp_cache:
                        imp_f.finish_cast(done_slot, clear_stance=clr_st)
                    if not use_imp_s_cache:
                        imp_s.finish_cast(done_slot, clear_stance=clr_st)

                cum_d += ev_dmg
                cum_ds += ev_dmg_st
                if ev_dmg > 0.0:
                    cum_hit_base += ev_dmg / cur_attr_hit_m
                    cum_hit_base_s += ev_dmg_st / cur_attr_hit_m
                kill_hp_now = (
                    (0.95 * boss_eff_hp) if (use_attrition and ev_t >= attr_cull_s_ep and ev_dmg > 0.0) else boss_eff_hp
                )
                if ttk_v < 0.0 and cum_d >= kill_hp_now:
                    ttk_v = ev_t
                    uruk_stacks_at_ttk = uruk_stacks
                    full_breaks_to_ttk = total_full_breaks

            _advance_bleed_to(tot_sched_t)
            _integrate_ab_area_to(tot_sched_t)
            _ab_end_t = ttk_v if ttk_v >= 0.0 else tot_sched_t
            _uruk_diag_pass = {
                "any_uruk_socketed": any_uruk_socketed,
                "dynamic_ab_active": dynamic_ab_active,
                "armour_break_phys_pct": round(base_ab_phys_pct, 3),
                "fba_duration_s": round(fba_dur_s, 2),
                "uruk_stacks_at_ttk": int(uruk_stacks_at_ttk if ttk_v >= 0.0 else uruk_stacks),
                "uruk_stacks_final": int(uruk_stacks),
                "avg_uruk_phys_taken_pct_to_ttk": round(5.0 * uruk_area_to_ttk / max(0.01, _ab_end_t), 3)
                if dynamic_ab_active
                else 0.0,
                "fba_uptime_to_ttk": round(fba_area_to_ttk / max(0.01, _ab_end_t), 4) if dynamic_ab_active else 0.0,
                "avg_remaining_armour_to_ttk": round(rem_armour_area_to_ttk / max(0.01, _ab_end_t), 1)
                if dynamic_ab_active
                else round(eff_boss_armour, 1),
                "full_breaks_to_ttk": int(full_breaks_to_ttk if ttk_v >= 0.0 else total_full_breaks),
                "total_full_breaks": int(total_full_breaks),
                "uruk_full_break_times": uruk_full_break_times[:10],
                "exploit_weakness_consumes": int(exploit_consumes),
                "sundered_armour_uptime_to_ttk": round(sundered_area_to_ttk / max(0.01, _ab_end_t), 4)
                if _ab_or_sunder_active
                else 0.0,
                "sundered_armour_applications": int(sundered_applications),
                "sundered_armour_cleared_by_ew": int(sundered_cleared_by_ew),
            }
            if not mid_rec:
                cum_d_mid = 0.5 * cum_d
                cum_ds_mid = 0.5 * cum_ds
                cum_hit_base_mid = 0.5 * cum_hit_base
                cum_hit_base_s_mid = 0.5 * cum_hit_base_s
                bleed_dmg_mid = 0.5 * bleed_dmg_tot
            if any_impale_active:
                if not use_imp_cache:
                    assert abs(sum(imp_f.states.values()) - 1.0) < 1e-6
                    if rec_imp_cache and imp_cache_key is not None:
                        _wc_stream_cache[imp_cache_key] = (
                            imp_f,
                            cached_phys_f,
                            cached_leech_f,
                            imp_dmg_f,
                        )
                if not use_imp_s_cache and rec_imp_s_cache and imp_s_cache_key is not None:
                    _wc_stream_cache[imp_s_cache_key] = (
                        imp_s,
                        cached_phys_s,
                        imp_dmg_s,
                    )
            _tail_dt = max(0.01, tot_sched_t - t_mid_s)
            tail_d = max(1.0, (cum_d - cum_d_mid) / _tail_dt)
            tail_ds = max(1.0, (cum_ds - cum_ds_mid) / _tail_dt)
            tail_hit_base = max(0.0, (cum_hit_base - cum_hit_base_mid) / _tail_dt)
            tail_hit_base_s = max(0.0, (cum_hit_base_s - cum_hit_base_s_mid) / _tail_dt)
            tail_bleed_d = max(0.0, (bleed_dmg_tot - bleed_dmg_mid) / _tail_dt)
            return {
                "imp_f": imp_f,
                "imp_s": imp_s,
                "imp_dmg_f": imp_dmg_f,
                "imp_dmg_s": imp_dmg_s,
                "cum_d": cum_d,
                "cum_ds": cum_ds,
                "tail_d": tail_d,
                "tail_ds": tail_ds,
                "tail_hit_base": tail_hit_base,
                "tail_hit_base_s": tail_hit_base_s,
                "tail_bleed_d": tail_bleed_d,
                "ttk_v": ttk_v,
                "wc_tot": wc_tot,
                "releases": releases,
                "sec_tot": sec_tot,
                "sb_tot": sb_tot,
                "bleed_dps": bleed_dmg_tot / max(0.01, tot_sched_t),
                "ev_leech_phys": ev_leech_phys,
                "ev_leech_life": ev_leech_life,
                "ev_leech_mana": ev_leech_mana,
                "shock_uptime": shock_ev_hit_cnt / max(1, shock_ev_tot_cnt),
                "cyc_ele_hit_frac": cyc_el_hits_pass / max(1, cyc_tot_hits_pass),
                "uruk_diag": _uruk_diag_pass,
            }

        if has_low_life_mods:
            pass_hi = _run_event_pass("high", track_leech_pass=False)
            pass_lo = _run_event_pass("low", track_leech_pass=False)
            pass_ttk = _run_event_pass("causal_ttk", track_leech_pass=True)
        else:
            pass_hi = _run_event_pass("high", track_leech_pass=True)
            pass_lo = pass_ttk = pass_hi

        # Explicit no-Shock sensitivity pass when Berek's Grip or Blade Conduit is active (transparently separates
        # +50% Extra Lightning from +20% Shock damage-taken credit!).
        no_shock_eff_dps = 0.0
        no_shock_wc1 = 0.0
        if has_bereks_grip or bp.use_blade_conduit:
            pass_ns_ref = pass_ttk if has_low_life_mods else pass_hi
            if pass_ns_ref.get("shock_uptime", 0.0) <= 0.0:
                pass_ns = pass_ns_ref
            else:
                pass_ns = _run_event_pass(
                    "causal_ttk" if has_low_life_mods else "high", track_leech_pass=False, disable_ele_shock=True
                )
            ns_ttk_s = pass_ns["ttk_v"]
            if ns_ttk_s < 0.0:
                if has_low_life_mods and pass_ns is not pass_ns_ref:
                    pass_ns_hi = _run_event_pass("high", track_leech_pass=False, disable_ele_shock=True)
                    pass_ns_lo = _run_event_pass("low", track_leech_pass=False, disable_ele_shock=True)
                    ns_hi_d = max(1.0, float(pass_ns_hi["tail_d"]))
                    ns_lo_d = max(1.0, float(pass_ns_lo["tail_d"]))
                    if pass_ns["cum_d"] < low_life_dmg_threshold:
                        ns_ttk_s = (
                            tot_sched_t
                            + (low_life_dmg_threshold - pass_ns["cum_d"]) / ns_hi_d
                            + (boss_eff_hp - low_life_dmg_threshold) / ns_lo_d
                        )
                    else:
                        ns_ttk_s = tot_sched_t + (boss_eff_hp - pass_ns["cum_d"]) / ns_lo_d
                else:
                    ns_ttk_s = tot_sched_t + max(0.0, boss_eff_hp - pass_ns["cum_d"]) / max(1.0, pass_ns["tail_d"])
            no_shock_eff_dps = 32_000_000.0 / max(0.01, ns_ttk_s)
            ns_rels = pass_ns.get("releases") or ()
            no_shock_wc1 = float(ns_rels[0][2]) if ns_rels else 0.0

        def _integrate_attrition_tail_ttk(
            start_t: float,
            start_dmg: float,
            hit_hi: float,
            bleed_hi: float,
            hit_lo: float,
            bleed_lo: float,
        ) -> float:
            """Exact causal piecewise integration of Hit-only Attrition ramp + Unique Cull past `tot_sched_t`."""
            t_c = start_t
            d_c = start_dmg
            cull_hp = 0.95 * boss_eff_hp
            t_cap = 2.0 * attr_max_pct_ep
            for _ in range(500):
                target_hp = cull_hp if t_c >= attr_cull_s_ep - 1e-9 else boss_eff_hp
                if d_c >= target_hp:
                    return t_c
                in_lo = d_c >= low_life_dmg_threshold
                h_rate = hit_lo if in_lo else hit_hi
                b_rate = bleed_lo if in_lo else bleed_hi
                stacks = min(attr_max_pct_ep, float(int(t_c // 2.0)))
                rate = max(1.0, h_rate * (1.0 + stacks / 100.0) + b_rate)
                next_bounds: list[float] = []
                if t_c < t_cap - 1e-9:
                    next_bounds.append(float(int(t_c // 2.0) + 1) * 2.0)
                if t_c < attr_cull_s_ep - 1e-9:
                    next_bounds.append(attr_cull_s_ep)
                next_t = min(next_bounds) if next_bounds else 1e9
                dt_seg = next_t - t_c
                if not in_lo and d_c + rate * dt_seg >= low_life_dmg_threshold and low_life_dmg_threshold < target_hp:
                    dt_to_ll = (low_life_dmg_threshold - d_c) / rate
                    t_c += dt_to_ll
                    d_c = low_life_dmg_threshold
                    continue
                if d_c + rate * dt_seg >= target_hp:
                    return t_c + (target_hp - d_c) / rate
                d_c += rate * dt_seg
                t_c = next_t
            return t_c

        if use_attrition:
            _attr_max_m = 1.0 + attr_max_pct_ep / 100.0
            tail_dps_hi = max(1.0, pass_hi["tail_hit_base"] * _attr_max_m + pass_hi["tail_bleed_d"])
            tail_dps_lo = max(1.0, pass_lo["tail_hit_base"] * _attr_max_m + pass_lo["tail_bleed_d"])
            tail_ds_hi = max(1.0, pass_hi["tail_hit_base_s"] * _attr_max_m + pass_hi["tail_bleed_d"])
            tail_ds_lo = max(1.0, pass_lo["tail_hit_base_s"] * _attr_max_m + pass_lo["tail_bleed_d"])
        else:
            tail_dps_hi = pass_hi["tail_d"]
            tail_dps_lo = pass_lo["tail_d"]
            tail_ds_hi = pass_hi["tail_ds"]
            tail_ds_lo = pass_lo["tail_ds"]
        tail_dps_raw = 1.0 / (high_life_hp_share / tail_dps_hi + low_life_hp_share / tail_dps_lo)
        tail_dps_strike_raw = 1.0 / (high_life_hp_share / tail_ds_hi + low_life_hp_share / tail_ds_lo)
        low_life_time_uptime = (low_life_hp_share / tail_dps_lo) / (
            high_life_hp_share / tail_dps_hi + low_life_hp_share / tail_dps_lo
        )
        ttk_s = pass_ttk["ttk_v"]
        if ttk_s < 0.0:
            if use_attrition:
                ttk_s = _integrate_attrition_tail_ttk(
                    tot_sched_t,
                    pass_ttk["cum_d"],
                    pass_hi["tail_hit_base"],
                    pass_hi["tail_bleed_d"],
                    pass_lo["tail_hit_base"],
                    pass_lo["tail_bleed_d"],
                )
            elif pass_ttk["cum_d"] < low_life_dmg_threshold:
                ttk_s = (
                    tot_sched_t
                    + (low_life_dmg_threshold - pass_ttk["cum_d"]) / tail_dps_hi
                    + (boss_eff_hp - low_life_dmg_threshold) / tail_dps_lo
                )
            else:
                ttk_s = tot_sched_t + (boss_eff_hp - pass_ttk["cum_d"]) / tail_dps_lo

        imp_q_full = pass_ttk["imp_f"]
        cum_dmg = pass_ttk["cum_d"]
        cum_dmg_strike = pass_ttk["cum_ds"]
        t_mid_sched = 0.5 * tot_sched_t
        if use_war_banner:
            wb_wins = tr["wb_windows"]
            if ttk_s <= tot_sched_t:
                used_wb_uptime = min(1.0, sum(max(0.0, min(we, ttk_s) - ws) for (ws, we) in wb_wins) / max(0.01, ttk_s))
            else:
                wb_act_base = sum(max(0.0, min(we, tot_sched_t) - ws) for (ws, we) in wb_wins)
                wb_tail = sum(max(0.0, min(we, tot_sched_t) - max(ws, t_mid_sched)) for (ws, we) in wb_wins)
                used_wb_uptime = min(
                    1.0,
                    (wb_act_base + (ttk_s - tot_sched_t) * (wb_tail / max(0.01, tot_sched_t - t_mid_sched)))
                    / max(0.01, ttk_s),
                )
        else:
            used_wb_uptime = 0.0

        # Actual chronological average Berserk drain (0.1% max Life per Rage/s ONLY while NOT losing Rage!)
        dt_tr = tr["drain_trace"]
        drain_area = 0.0
        for _di in range(len(dt_tr)):
            t_a = dt_tr[_di][0]
            t_b = dt_tr[_di + 1][0] if (_di + 1 < len(dt_tr)) else tot_sched_t
            if t_b > t_a:
                drain_area += dt_tr[_di][1] * (t_b - t_a)
        avg_berserk_drain_s = (drain_area / max(0.01, tot_sched_t)) if use_berserk else 0.0

        cyc_sustain_cost_tot = sum(ev_v for _, ev_k, ev_v, _, _ in all_events if ev_k in ("cyc_hit", "cost_cyc"))
        disc_evt_cost_tot = sum(
            ev_v
            for _, ev_k, ev_v, _, _ in all_events
            if ev_k
            in (
                "cost_bb",
                "cyc_hit",
                "cost_cyc",
                "ss_hit",
                "cost_icry",
                "cost_smark",
                "cost_wc",
                "cost_sb",
                "cost_bc",
                "cost_rd",
                "cost_eng",
            )
        )
        cost_per_s = disc_evt_cost_tot / max(0.01, tot_sched_t) + (avg_berserk_drain_s if has_blood_magic else 0.0)
        cons_by_kind = tr["cons_by_kind"]

        def _p2(triple: tuple[float, float, float]) -> tuple[float, float]:
            return _resolve_hit_with_armour(triple[0], triple[1], triple[2], 1.0)

        sb_u_post = _p2(hits_hi_0["sb_u"])
        sb_e_post = _p2(hits_hi_0["sb_e"])

        # Build exact per-event Life cost array for non-BM Price of Freedom Life-split OR Atalui's Bloodletting!
        if not has_blood_magic and (mana_to_life_split_frac > 1e-9 or uses_atalui or sb_uses_atalui):
            _cyc_life_per_mana = (cyc_life_s / cyc_mana_s) if cyc_mana_s > 1e-12 else 0.0
            ev_life_costs: list[float] = []
            for _, ev_k, ev_v, _, ev_ci in all_events:
                if ev_k == "cost_wc":
                    ev_life_costs.append(wc_life_cost)
                elif ev_k == "cost_icry":
                    ev_life_costs.append(icry_life_cost)
                elif ev_k == "cost_smark":
                    ev_life_costs.append(smark_life_cost)
                elif ev_k == "cost_sb":
                    ev_life_costs.append(sb_life_cost)
                elif ev_k == "cost_bc":
                    ev_life_costs.append(bc_life_cost)
                elif ev_k == "cost_rd":
                    ev_life_costs.append(boss_rd_life_cost)
                elif ev_k == "cost_eng":
                    ev_life_costs.append(_eng_life_cost)
                elif ev_k == "cost_bb":
                    ev_life_costs.append(bb_life_cost * cycle_records[ev_ci]["p_blood"])
                elif ev_k == "ss_hit":
                    ev_life_costs.append(ss_life_cost)
                elif ev_k in ("cyc_hit", "cost_cyc"):
                    ev_life_costs.append(ev_v * _cyc_life_per_mana)
                else:
                    ev_life_costs.append(0.0)
        else:
            ev_life_costs = []

        return {
            "raw_dps": round(boss_eff_hp / max(0.01, ttk_s)),
            "eff_dps_32m": round(32_000_000.0 / max(0.01, ttk_s)),
            "steady_state_dps": round(tail_dps_raw / bp_res_div),
            "steady_state_dps_high_life": round(tail_dps_hi / bp_res_div),
            "steady_state_dps_low_life": round(tail_dps_lo / bp_res_div),
            "steady_state_dps_strike_only_impale": round(tail_dps_strike_raw / bp_res_div),
            "raw_trace_dps": round((cum_dmg / max(0.01, tot_sched_t)) / bp_res_div),
            "bleed_dps": round(pass_ttk["bleed_dps"], 1),
            "ttk_s": round(ttk_s, 2),
            "icry_cd_s": round(icry_cd, 3),
            "combo_ready_frac": round(tr["combo_ready_frac"], 4),
            "combo_avg_stacks": round(tr["combo_avg_stacks"], 2),
            "impale_diag": {
                "stored": round(imp_q_full.stored_total, 2),
                "extracted": round(imp_q_full.extracted_total, 2),
                "peak_stacks": round(imp_q_full.peak_stacks, 2),
                "unextracted_end": round(imp_q_full.total_weight(), 2),
                "impale_dps_share_pct": round(100.0 * pass_ttk["imp_dmg_f"] / max(1.0, cum_dmg), 1),
                "strike_only_impale_dps_share_pct": round(100.0 * pass_ttk["imp_dmg_s"] / max(1.0, cum_dmg_strike), 1),
                "joint_max_states": imp_q_full.max_state_count,
                "tail_merged_mass_max_step": round(imp_q_full.tail_merged_mass_max_step, 6),
                "tail_merged_mass": round(imp_q_full.tail_merged_mass_max_step, 6),
                "tail_merge_steps": imp_q_full.tail_merge_steps,
            },
            "emp_diag": {
                "has_tireless": has_tireless,
                "tireless_p_keep": p_tireless_keep,
                **emp_avgs,
                "sb_one_unemp_tot": round(sb_u_post[0], 2),
                "sb_one_emp_tot": round(sb_e_post[0], 2),
                "sb_one_unemp_phys": round(sb_u_post[1], 2),
                "sb_one_emp_phys": round(sb_e_post[1], 2),
            },
            "avg_rage": round(avg_rg_full, 2),
            "worldcutter_release": _release_summary(pass_hi["releases"]),
            "wc_dps": round((pass_ttk["wc_tot"] / max(0.01, tot_sched_t)) / bp_res_div),
            "wc_dps_share": round((pass_ttk["wc_tot"] / max(1.0, cum_dmg)) * 100.0, 1),
            "wc_dps_share_high_life": round((pass_hi["wc_tot"] / max(1.0, pass_hi["cum_d"])) * 100.0, 1),
            "secondary_dps": round(pass_ttk["sec_tot"] / max(0.01, tot_sched_t)),
            "cost_per_s": round(cost_per_s, 1),
            "uruk_smelting": pass_ttk.get(
                "uruk_diag",
                {
                    "any_uruk_socketed": any_uruk_socketed,
                    "dynamic_ab_active": False,
                    "armour_break_phys_pct": round(base_ab_phys_pct, 3),
                    "fba_duration_s": round(fba_dur_s, 2),
                    "uruk_stacks_at_ttk": 0,
                    "uruk_stacks_final": 0,
                    "avg_uruk_phys_taken_pct_to_ttk": 0.0,
                    "fba_uptime_to_ttk": 0.0,
                    "full_breaks_to_ttk": 0,
                    "total_full_breaks": 0,
                    "uruk_full_break_times": [],
                    "exploit_weakness_consumes": 0,
                },
            ),
            "zerphi_infamy": {
                **tr.get("zerphi_diag", {}),
                "cyc_sustain_cost_tot": round(cyc_sustain_cost_tot, 4),
            },
            "meginord_pride": {
                **tr.get("meginord_diag", {}),
                "sundered_armour_uptime_to_ttk": float(
                    (pass_ttk.get("uruk_diag") or {}).get("sundered_armour_uptime_to_ttk", 0.0)
                ),
                "sundered_armour_applications": int(
                    (pass_ttk.get("uruk_diag") or {}).get("sundered_armour_applications", 0)
                ),
                "sundered_armour_cleared_by_ew": int(
                    (pass_ttk.get("uruk_diag") or {}).get("sundered_armour_cleared_by_ew", 0)
                ),
            },
            "vampirism": dict(tr.get("vampirism_diag") or {}),
            "echoing_cry": dict(tr.get("echoing_cry_diag") or {}),
            "blazing_critical": {
                "active": _any_blazing_boss,
                "causal_per_event": True,
                "p_exec_weighted": True,
                "opening_hit_uptime": round(_bc_first_hit_p, 6),
                "uptime": round(_blazing_boss_uptime, 4),
                "extra_fire_pct": round(_blazing_boss_extra_fire_pct, 3),
            },
            "_avg_berserk_drain_s": avg_berserk_drain_s,
            "_drain_trace": tr["drain_trace"],
            "_moving_uptime_frac": tr["moving_uptime_frac"],
            "_avg_frenzy_8s_uptime": tr["avg_frenzy_8s_uptime"],
            "_avg_recent_warcries": tr["avg_recent_warcries"],
            "_avg_crit_8s_uptime": tr["avg_crit_8s_uptime"],
            "_first_hit_crit_8s_prob": tr["first_hit_crit_8s_prob"],
            "_avg_hit_4s_uptime": tr["avg_hit_4s_uptime"],
            "_low_life_time_uptime": low_life_time_uptime,
            "_bleed_uptime_boss": bleed_uptime_boss,
            "_bleed_uptime_boss_steady": bleed_uptime_boss_steady,
            "_ow_uptime_boss": ow_uptime_boss,
            "_impale_joint_max_states": imp_q_full.max_state_count,
            "_impale_tail_merged_mass_max_step": imp_q_full.tail_merged_mass_max_step,
            "_impale_tail_merged_mass": imp_q_full.tail_merged_mass_max_step,
            "_all_events": all_events,
            "_ev_buff_mults": ev_buff_mults,
            "_ev_hc_mults": ev_hc_mults,
            "_ev_hit_probs": ev_hit_probs,
            "_ev_emp_probs": ev_emp_probs,
            "_ev_leech_phys": pass_ttk["ev_leech_phys"],
            "_ev_leech_life": pass_ttk["ev_leech_life"],
            "_ev_leech_mana": pass_ttk["ev_leech_mana"],
            "_ev_life_costs": ev_life_costs,
            "_max_emp_charges": max_emp_charges,
            "_p_tireless_keep": p_tireless_keep,
            "_cycle_records": cycle_records,
            "_tot_sched_t": tot_sched_t,
            "_tr_worst_bb": tr_worst_bb,
            "_wc_cost": wc_cost,
            "_wc_life_cost": wc_life_cost,
            "_wc_mana_cost": wc_mana_cost,
            "_icry_full_cost": icry_full_cost,
            "_smark_cost": smark_full_cost,
            "_bw_boss_upfront_life_s": _bw_boss_upfront_life_s,
            "_bw_boss_charges_10s": _bw_boss_charges_10s,
            "_bw_boss_extra_phys_pct": _bw_boss_extra_phys_pct,
            "_avg_weave_dt_s": (
                sum(float(c["dt"]) for c in cycle_records) / max(1, len(cycle_records)) if cycle_records else 4.5
            ),
            "_avg_cyc_wt_s": (
                sum(float(c["wt"]) for c in cycle_records) / max(1, len(cycle_records)) if cycle_records else 1.1
            ),
            "_avg_cyc_hits": (
                sum(float(c["cyc_hits"]) for c in cycle_records) / max(1, len(cycle_records)) if cycle_records else 5.0
            ),
            "_icry_casts": tr["icry_casts"],
            "_smark_casts": tr["smark_casts"],
            "_manual_counts": {
                "tot_t": round(tot_sched_t, 2),
                "wc_casts": int(tr.get("wc_casts", 0)),
                "cyc_weaves": int(tr.get("cyc_weaves", N_DISC_CYCLES)),
                "bb_casts": int(tr.get("bb_casts", 0)),
                "ss_casts": int(tr.get("ss_casts", 0)),
                "icry_casts": int(tr.get("icry_casts", 0)),
                "smark_casts": int(tr.get("smark_casts", 0)),
                "squire_icry_casts": int(tr.get("squire_icry_casts", 0)),
                "squire_smark_casts": int(tr.get("squire_smark_casts", 0)),
                "sb_casts": int(tr.get("sb_casts", 0)),
                "wb_casts": int(tr.get("wb_casts", 0)),
                "bc_casts": int(tr.get("bc_casts", 0)),
                "eng_casts": int(tr.get("eng_casts", 0)),
            },
            "_ws3_diag": dict(tr.get("ws3_diag") or {}),
            "_boss_shock_uptime": round(float(pass_ttk.get("shock_uptime", 0.0)), 4),
            "_boss_cyc_ele_frac": round(float(pass_ttk.get("cyc_ele_hit_frac", 0.0)), 4),
            "_boss_no_shock_eff_dps": round(no_shock_eff_dps),
            "_boss_no_shock_wc1": round(no_shock_wc1),
            "_bc_cost": round(float(bc_act_cost), 2),
            "_p_blood_avg": round(sum(tr["p_blood_out"]) / N_DISC_CYCLES, 3),
            "_p_sand_avg": round(sum(tr["p_sand_out"]) / N_DISC_CYCLES, 3),
            "_zero_entry_p_blood_avg": round(sum(tr_zero["p_blood_out"]) / N_DISC_CYCLES, 3),
            "_zero_entry_p_sand_avg": round(sum(tr_zero["p_sand_out"]) / N_DISC_CYCLES, 3),
            "_sb_mark_stolen": round(cons_by_kind["sb_hit"], 2),
            "_wc_mark_landed": round(cons_by_kind["wc_strike_emp"] + cons_by_kind["wc_strike_un"], 2),
            "_tot_mark_consumed": round(tr["tot_mark_cons"], 2),
            "_sb_casts": tr["sb_casts"],
            "_first_sb_t": round(tr["first_sb_t"], 3),
            "_avg_sb_dur_s": round(tr["avg_sb_dur_s"], 2),
            "_wb_uptime_steady": round(wb_steady_ev, 3),
            "_wb_uptime_ttk": round(used_wb_uptime, 3),
            "_fp_residual": fp_residual,
            "_rf2_hg_diag": tr.get("rf2_hg_diag", {}),
            "_wc_st_emp": _p2(hits_hi_0["wc_st_e"]),
            "_wc_st_un": _p2(hits_hi_0["wc_st_u"]),
            "_wc_sn_emp": _p2(hits_hi_0["wc_sn_e"]),
            "_wc_sn_un": _p2(hits_hi_0["wc_sn_u"]),
            "_wc_st_emp_noheft": _p2(hits_hi_0["wc_st_e_nh"]),
            "_wc_st_un_noheft": _p2(hits_hi_0["wc_st_u_nh"]),
            "_wc_sn_emp_noheft": _p2(hits_hi_0["wc_sn_e_nh"]),
            "_wc_sn_un_noheft": _p2(hits_hi_0["wc_sn_u_nh"]),
            "_cyc_one": _p2(hits_hi_0["cyc_u"]),
            "_cyc_one_emp": _p2(hits_hi_0["cyc_e"]),
            "_bw_one": _p2(hits_hi_0["bw_u"]),
            "_bw_one_emp": _p2(hits_hi_0["bw_e"]),
            "_ss_one": _p2(hits_hi_0["ss_u"]),
            "_ss_one_emp": _p2(hits_hi_0["ss_e"]),
            "_ss_disk_one": _p2(hits_hi_0["ssd_u"]),
            "_ss_disk_one_emp": _p2(hits_hi_0["ssd_e"]),
            "_bb_strike_one": _p2(hits_hi_0["bbs_u"]),
            "_bb_strike_one_emp": _p2(hits_hi_0["bbs_e"]),
            "_bb_expl_one": _p2(hits_hi_0["bbe_u"]),
            "_bb_expl_one_emp": _p2(hits_hi_0["bbe_e"]),
            "_sb_one": _p2(hits_hi_0["sb_u"]),
            "_sb_one_emp": _p2(hits_hi_0["sb_e"]),
        }

    # Evaluate Pinnacle Lv82 Boss profiles with exact per-hit Enemy Armour (`8063` from GGPK table!)
    if _ws1_clear_probe:
        _stub_boss: dict[str, object] = {
            "eff_dps_32m": 1.0,
            "steady_state_dps": 1.0,
            "ttk_s": 32.0,
            "wc_dps": 0.5,
            "wc_dps_share": 50.0,
            "bleed_dps": 0.0,
            "cost_per_s": 0.0,
            "combo_ready_frac": 1.0,
            "avg_rage": max_rage * 0.5,
            "_avg_berserk_drain_s": 0.0,
            "_moving_uptime_frac": 0.5,
            "_manual_counts": {},
            "_tot_sched_t": 60.0,
            "worldcutter_release": {"first_expected_damage": 1.0, "channel_time_s": 1.8},
            "impale_diag": {"impale_dps_share_pct": 0.0},
        }
        std_res = dict(_stub_boss)
        exp_res = dict(_stub_boss)
    else:
        std_res = eval_profile(float(mon_lv82.armour), 0.50, 0.30)
        exp_res = eval_profile(float(mon_lv82.armour), 0.75, 0.50)

    # 9. Honest Clearing Model (Multi-target map clear — Herald of Blood 19% pop NEVER self-chains!;
    #    supports dedicated Weapon Set I Clear Cyclone + Weapon Mastery: Pinpoint 49122!)
    clr_kr_st = tst_ws1 if ws1_nodes else tst
    clr_ms_st = tst_ws1 if use_ws1_clear else tst
    clr_walk_ms_inc = clr_ms_st["inc_ms"] + gg.get("inc_ms", 0.0)
    clear_has_pinpoint = ws1_has_pinpoint if use_ws1_clear else ws2_has_pinpoint
    clear_has_ruin = ws1_has_ruin if use_ws1_clear else ws2_has_ruin
    has_pinpoint_ws1 = clear_has_pinpoint
    # Weapon Mastery: Pinpoint (`49122`): `20% less Movement Speed Penalty from using Skills while moving`
    cyc_pen_clear = cyc_pen * (0.80 if has_pinpoint_ws1 else 1.0)
    clr_base_walk_ms = (body_ms_base * (1.0 + clr_walk_ms_inc / 100.0) * fc_ms_m - 1.0) * 100.0
    clr_base_cyc_ms = ((1.0 + clr_base_walk_ms / 100.0) * (1.0 - cyc_pen_clear / 100.0) - 1.0) * 100.0
    clr_base_spin_mps = max(0.5, M.BASE_WALK_SPEED_MPS * (1.0 + clr_base_cyc_ms / 100.0))
    clear_pack_spacing_m = 6.0
    clear_kill_cadence_s = clear_pack_spacing_m / max(0.5, clr_base_spin_mps)
    killed_recently_clear_uptime = min(1.0, 4.0 / max(1e-6, clear_kill_cadence_s))
    clr_killed_as_add = clr_kr_st["killed_recently_as"] * killed_recently_clear_uptime
    clr_killed_ms_add = clr_kr_st["killed_recently_ms"] * killed_recently_clear_uptime
    clr_killed_dmg_add = clr_kr_st["killed_recently_dmg"] * killed_recently_clear_uptime
    clr_killed_aoe_add = clr_kr_st["killed_recently_aoe"] * killed_recently_clear_uptime
    clear_walk_ms = (body_ms_base * (1.0 + (clr_walk_ms_inc + clr_killed_ms_add) / 100.0) * fc_ms_m - 1.0) * 100.0
    clear_cyc_ms = ((1.0 + clear_walk_ms / 100.0) * (1.0 - cyc_pen_clear / 100.0) - 1.0) * 100.0
    clear_cyc_spin_mps = max(0.5, M.BASE_WALK_SPEED_MPS * (1.0 + clear_cyc_ms / 100.0))
    # Priority-1 (`act_str.lua:23750-23775`): Cyclone statSet[1] (main spin) defines NO `active_skill_base_area_of_effect_radius`;
    # `statSet[2]` (Sand Disks) = 0.9m base, `statSet[3]` (Blood Waves) = 2.5m base; ordinary 20Q grants 0% AoE (`altQualityStats` is Gemling-only).
    # Report exact relative sustained radius multiplier (`sustained_cyc_radius_mult`) strictly separate from temporary on-kill AoE
    # (`on_kill_cyc_radius_mult`), and label `2.2m` explicitly as an unverified historic proxy scale!
    sustained_cyc_radius_mult = round(math.sqrt(max(0.2, 1.0 + cyc_inc_aoe / 100.0)), 4)
    on_kill_cyc_radius_mult = round(math.sqrt(max(0.2, 1.0 + (cyc_inc_aoe + clr_killed_aoe_add) / 100.0)), 4)
    clear_cyc_radius_m_sustained_proxy = round(2.2 * sustained_cyc_radius_mult, 2)
    clear_cyc_radius_m = round(2.2 * on_kill_cyc_radius_mult, 2)

    # -----------------------------------------------------------------------
    # 9. Causal 4-Scenario Map Clear Simulator (Cold Start, Multi-Pack, Sparse, Tough Rare)
    #    - Strictly ZERO free Frenzy Charges (every scenario starts at 0 Frenzy & 0 Rage!)
    #    - Bloodied Blade (hold -> Blood Stance) -> Blood-Enhanced Cyclone (6.0s, 2.5m spiral Blood Waves, AS-scaled)
    #    - Sand Scour (hold -> Sand Stance) -> Sand-Enhanced Cyclone (6.0s, 0.333s disks, 1.2s dur, 0.15s ticks)
    #    - Standalone OR combined with Elemental Cyclone (`Berek's Grip` or `Blade Conduit` Lv9 Shocked Ground)
    #    - Actual earned charge routes: `smark` (Normal/Magic=1, Rare=2, Unique=3 on Consumption; Eternal Mark
    #      deterministically skips 1st consumption and grants 1/2/3 ONCE on 2nd crit if target survives),
    #      `rd_kill` (Rending Dash kills 1/2/3; 0 on lone tough rare!), `smark_rd` (hybrid), `combat_frenzy` (30Sp+Pin/Elec)
    #    - Full setup animation + stance hold time, -50%/-70% MS penalties (reduced by Pinpoint -20%), 6.0s expiry,
    #      Momentum/Burgeon II channel restart ramp, Rageforged II 10-Rage gate/rebuild, Ancestral Call II echo burst,
    #      and per-scenario WS1/WS2 resource sustain!
    # -----------------------------------------------------------------------
    clr_has_bereks = bool(has_bereks_grip)
    clr_use_bc = bool(bp.use_blade_conduit) and (not clr_has_bereks)

    # Resolve map charge route & map stance mode strictly from actual equipped/enabled skills (ZERO free charges!)
    _raw_st = str(getattr(bp, "map_stance_mode", "none") or "none").strip().lower()
    _raw_cr = str(getattr(bp, "map_charge_route", "none") or "none").strip().lower()
    if _raw_st == "none":
        eff_map_charge_route = "none"
        eff_map_stance = "none"
    else:
        if _raw_cr == "auto":
            eff_map_charge_route = "smark_rd" if bp.use_smark else "none"
        else:
            eff_map_charge_route = _raw_cr
        if eff_map_charge_route in ("smark", "smark_rd") and not bp.use_smark:
            eff_map_charge_route = "rd_kill" if eff_map_charge_route == "smark_rd" else "none"
        eff_map_charge_route = _endgame_set1_map_charge_route(eff_map_charge_route, use_ws1_clear)
        if eff_map_charge_route == "combat_frenzy" and (
            "Combat Frenzy" not in active_spirit_gems or "Pin" not in set(bp.cyc_supports or ())
        ):
            eff_map_charge_route = "none"
        if eff_map_charge_route == "none":
            eff_map_stance = "none"
        elif _raw_st == "blood":
            eff_map_stance = "blood" if bp.use_bloodied_blade else "none"
        elif _raw_st == "sand":
            eff_map_stance = "sand" if bp.use_sand_scour else "none"
        else:  # "auto"
            if bp.use_bloodied_blade:
                eff_map_stance = "blood"
            elif bp.use_sand_scour:
                eff_map_stance = "sand"
            else:
                eff_map_stance = "none"

    # Weapon Set clear stats (WS1 if clear_cyclone_ws1 else WS2; Blade Conduit / BB / SS / SMark bound to BOTH!)
    clr_cyc_as_src = tot_inc_as_ws1_clear if use_ws1_clear else tot_inc_as_clear
    clr_cyc_chan_spd = tst_ws1["inc_channel_skill_speed"] if use_ws1_clear else tst["inc_channel_skill_speed"]
    clr_skill_spd = skill_spd_ws1 if use_ws1_clear else skill_spd_ws2
    clr_inc_cdr = (
        (tst_ws1["inc_cdr"] if use_ws1_clear else tst["inc_cdr"]) + asc_small["inc_cdr"] + float(gg.get("inc_cdr", 0.0))
    )
    clr_pinpoint_cdr = 20.0 if has_pinpoint_ws1 else 0.0
    clr_pinpoint_ms_red = 0.80 if has_pinpoint_ws1 else 1.0
    clr_crit_per_hit = hit_chance_clear * (
        crit_exp_ws1.effective_crit_chance if use_ws1_clear else crit_exp_base.effective_crit_chance
    )

    clr_eff_as_bc = max(0.5, 1.0 + (clr_cyc_as_src + clr_killed_as_add + bc_as_add) / 100.0)
    clr_eff_as_bb = max(0.5, 1.0 + (clr_cyc_as_src + clr_killed_as_add + bb_as_add) / 100.0)
    clr_eff_as_ss = max(0.5, 1.0 + (clr_cyc_as_src + clr_killed_as_add + ss_as_add) / 100.0)
    rd_has_rage3 = "Rage III" in rd_s
    clr_eff_as_rd = max(0.5, 1.0 + (clr_cyc_as_src + clr_killed_as_add + (20.0 if rd_has_rapid else 0.0)) / 100.0)
    clr_eff_as_rd_below_max = max(
        0.5,
        1.0
        + (clr_cyc_as_src + clr_killed_as_add + (20.0 if rd_has_rapid else 0.0) + (10.0 if rd_has_rage3 else 0.0))
        / 100.0,
    )
    clr_eff_as_cyc = max(
        0.5,
        1.0 + (clr_cyc_as_src + clr_cyc_chan_spd + clr_killed_as_add + cyc_as_sup_add) / 100.0,
    )
    clr_hits_s = agg["weapon_aps"] * 3.30 * cyc_dw_as_mult * clr_eff_as_cyc

    # Exact PoE2 1.0 action times + hold transition (0.12s hold to enter Blood/Sand Stance) & MS during setup
    STANCE_HOLD_S = 0.12
    clr_bc_cast_t = (1.0 / max(0.5, agg["weapon_aps"] * 0.65 * clr_eff_as_bc)) if clr_use_bc else 0.0
    clr_bb_atk_t = (
        M.skill_base_attack_time_s("Bloodied Blade", agg["weapon_aps"], clr_eff_as_bb)
        if eff_map_stance == "blood"
        else 0.0
    )
    clr_ss_atk_t = (
        M.skill_base_attack_time_s("Sand Scour", agg["weapon_aps"], clr_eff_as_ss) if eff_map_stance == "sand" else 0.0
    )
    clr_stance_setup_t = (
        (clr_bb_atk_t + STANCE_HOLD_S)
        if eff_map_stance == "blood"
        else ((clr_ss_atk_t + STANCE_HOLD_S) if eff_map_stance == "sand" else 0.0)
    )
    clr_smark_cast_t = (
        SMARK_CAST_T / max(0.5, 1.0 + clr_skill_spd / 100.0) if eff_map_charge_route in ("smark", "smark_rd") else 0.0
    )
    clr_smark_cd = SMARK_CD_BASE / max(
        0.5,
        1.0
        + ((40.0 if smark_has_cdr2 else (30.0 if smark_has_cdr1 else 0.0)) + clr_pinpoint_cdr + clr_inc_cdr) / 100.0,
    )
    # Dash has its own base level and does not inherit Cyclone-specific bonuses.
    rd_lv_clr = min(20, other_base_lv) + melee_plus + all_plus + prism_bonuses.get("rending_dash_gem_lv", 0)
    rd_tbl_clr = RENDING_DASH_FULL[rd_lv_clr]
    clr_rd_cd = rd_tbl_clr["cd_s"] / max(
        0.5,
        1.0 + ((40.0 if rd_has_cdr2 else (30.0 if rd_has_cdr1 else 0.0)) + clr_pinpoint_cdr + clr_inc_cdr) / 100.0,
    )
    clr_rd_atk_t = 1.0 / max(0.5, agg["weapon_aps"] * 0.90 * clr_eff_as_rd)
    clr_rd_atk_t_below_max = 1.0 / max(0.5, agg["weapon_aps"] * 0.90 * clr_eff_as_rd_below_max)

    # Movement speeds during actions (Bloodied_Blade.txt:81 -50%, Blade_Conduit.txt:59 -50%, Snipers_Mark.txt:109 -70%)
    pure_spin_cyc_ms = clear_cyc_ms
    walk_mps_clr = max(0.5, M.BASE_WALK_SPEED_MPS * (1.0 + clear_walk_ms / 100.0))
    hold_pen_clr = 50.0 * clr_pinpoint_ms_red
    hold_mps_clr = max(0.5, walk_mps_clr * (1.0 - hold_pen_clr / 100.0))
    smark_pen_clr = 70.0 * clr_pinpoint_ms_red
    smark_mps_clr = max(0.5, walk_mps_clr * (1.0 - smark_pen_clr / 100.0))
    bc_pen_clr = 50.0 * (0.75 if bc_has_mob else 1.0) * clr_pinpoint_ms_red
    bc_clr_mps = max(0.5, walk_mps_clr * (1.0 - bc_pen_clr / 100.0))
    # During stance swing + hold: Bloodied Blade / Sand Scour are AttackInPlace (~0.25x walk avg over swing + hold_mps during hold)
    stance_eff_mps_clr = (
        (
            (0.25 * walk_mps_clr * (clr_stance_setup_t - STANCE_HOLD_S) + hold_mps_clr * STANCE_HOLD_S)
            / clr_stance_setup_t
        )
        if clr_stance_setup_t > 0.0
        else clear_cyc_spin_mps
    )
    clear_cyc_ms_with_bc_cast = pure_spin_cyc_ms
    if clr_use_bc and clr_bc_cast_t > 0.0:
        net_bc_mps = (6.0 * clear_cyc_spin_mps + clr_bc_cast_t * bc_clr_mps) / (6.0 + clr_bc_cast_t)
        clear_cyc_ms_with_bc_cast = (net_bc_mps / M.BASE_WALK_SPEED_MPS - 1.0) * 100.0

    # WS1/clear skill costs (honest per-skill Weapon Set costs!)
    clr_cyc_has_heft = cyc_has_heft
    clr_cyc_sup_cost_m = cyc_sup_cost_m
    clr_cyc_eff2_m = cyc_eff2_more
    clr_cyc_mana_s, clr_cyc_life_s = _calc_split_skill_cost(
        CYC_FULL[cyc_lv]["mana"],
        clr_cyc_sup_cost_m,
        is_attack=True,
        use_ws1_cost=use_ws1_clear,
        eff2_more=clr_cyc_eff2_m,
        upfront=False,
    )
    clr_per_hit_life = clr_cyc_life_s / 3.30
    clr_bp_karui_pct = (gg.get("blood_price_pct", 0.0) + eff_karui_phys_pct) / 100.0
    clr_added_bp = clr_per_hit_life * clr_bp_karui_pct if clr_per_hit_life > 0.0 else 0.0

    _bb_m_c, _bb_l_c = _calc_split_skill_cost(
        BLOODIED_BLADE_MANA[bb_eff_lv],
        bb_cost_m,
        is_attack=True,
        use_ws1_cost=use_ws1_clear,
        eff2_more=bb_eff2_more,
        upfront=True,
    )
    clr_bb_cost = _bb_l_c if has_blood_magic else _bb_m_c
    clr_bb_added_bp = _bb_l_c * clr_bp_karui_pct if _bb_l_c > 0.0 else 0.0

    _ss_m_c, _ss_l_c = _calc_split_skill_cost(
        SAND_SCOUR_MANA[ss_eff_lv],
        ss_cost_m,
        is_attack=True,
        use_ws1_cost=use_ws1_clear,
        eff2_more=ss_eff2_more,
        upfront=True,
    )
    clr_ss_cost = _ss_l_c if has_blood_magic else _ss_m_c
    clr_ss_added_bp = _ss_l_c * clr_bp_karui_pct if _ss_l_c > 0.0 else 0.0

    _sm_m_c, _sm_l_c = _calc_split_skill_cost(
        49.0,
        smark_cost_m,
        is_attack=False,
        use_ws1_cost=use_ws1_clear,
        eff2_more=smark_eff_m_cfg,
        upfront=True,
    )
    clr_smark_cost = _sm_l_c if has_blood_magic else _sm_m_c

    _rd_m_c, _rd_l_c = _calc_split_skill_cost(
        rd_tbl_clr["mana"],
        rd_cost_m,
        is_attack=True,
        use_ws1_cost=use_ws1_clear,
        eff2_more=rd_eff2_more,
        upfront=True,
    )
    clr_rd_cost = _rd_l_c if has_blood_magic else _rd_m_c
    clr_rd_added_bp = _rd_l_c * clr_bp_karui_pct if _rd_l_c > 0.0 else 0.0

    _bc_m_c, _bc_l_c = (
        _calc_split_skill_cost(
            BLADE_CONDUIT_FULL[bc_lv]["mana"],
            bc_cost_m,
            is_attack=True,
            use_ws1_cost=use_ws1_clear,
            eff2_more=bc_eff2_more,
            upfront=True,
        )
        if clr_use_bc
        else (0.0, 0.0)
    )
    clr_bc_cost = _bc_l_c if has_blood_magic else _bc_m_c

    # Rage, Momentum, Burgeon II ramp helpers
    clr_rage_gain_per_icd = (
        (5.0 if has_rage3 else 0.0) + clear_stats["rage_on_melee_hit"] + gg.get("rage_on_melee_hit", 0.0)
    )
    clr_avg_rage = float(max_rage_clear) * 0.85 if clr_rage_gain_per_icd > 0.0 else 0.0
    clr_rage_more = 1.0 + M.effective_rage(clr_avg_rage, rage_eff) / 100.0
    t_2m_clr = min(6.0, 2.0 / clear_cyc_spin_mps)

    def _avg_mom_burg_window(dur_s: float, *, start_chan_t: float = 0.0) -> float:
        """Exact average of Momentum(t) * BurgeonII(t) over [start_chan_t, start_chan_t + dur_s]."""
        if dur_s <= 1e-9:
            return 1.0
        a0 = max(0.0, start_chan_t)
        b0 = a0 + dur_s

        def _int_b(lo: float, hi: float) -> float:
            if hi <= lo:
                return 0.0
            if not cyc_has_burg:
                return hi - lo
            lo1, hi1 = lo, min(hi, 2.0)
            p1 = ((hi1 - lo1) + 0.10 * (hi1 * hi1 - lo1 * lo1)) if hi1 > lo1 else 0.0
            lo2, hi2 = max(lo, 2.0), hi
            p2 = (1.40 * (hi2 - lo2)) if hi2 > lo2 else 0.0
            return p1 + p2

        if cyc_has_mom:
            split_t = min(max(a0, t_2m_clr), b0)
            return (1.0 * _int_b(a0, split_t) + 1.40 * _int_b(split_t, b0)) / dur_s
        return _int_b(a0, b0) / dur_s

    clr_mom_burg_6s = _avg_mom_burg_window(6.0, start_chan_t=0.0)
    clr_more_unit = cyc_clear_cc2_more  # base multiplier without Rage/Momentum/Burgeon/RF2/AC2 (applied per-window!)

    def _eval_clr_cyc_hit(
        ad_pct: float,
        *,
        with_ele: bool,
        mult: float = 1.0,
        return_split: bool = True,
        hand_override: Mapping[str, float] | None = None,
    ):
        return eval_damage_hit(
            ad_pct,
            mult,
            float(mon_clear_lv82.armour),
            0.0,
            False,
            False,
            added_bp_phys=clr_added_bp,
            is_boss=False,
            use_ws1=use_ws1_clear,
            extra_phys_bonus=cyc_extra_phys_sup,
            phys_more_mult=cyc_phys_more_sup,
            ele_more_mult=cyc_ele_more_sup,
            heft_max_phys=clr_cyc_has_heft,
            return_split=return_split,
            clear_killed_dmg_add=clr_killed_dmg_add,
            is_channelling=True,
            hit_chance_override=hit_chance_clear,
            extra_fire_bonus=cyc_extra_fire_sup,
            extra_cold_bonus=cyc_extra_cold_sup,
            extra_light_bonus=cyc_extra_light_sup + (50.0 if with_ele else 0.0),
            cold_light_more_mult=cyc_cold_light_more,
            fire_light_more_mult=cyc_fire_light_more,
            fire_cold_more_mult=cyc_fire_cold_more,
            no_ele_chaos=cyc_no_ele_chaos,
            hand_override=hand_override,
        )

    def _eval_clr_cyc_spin_dw(with_ele: bool) -> tuple[float, float]:
        if is_dw:
            t_mh, p_mh = _eval_clr_cyc_hit(
                CYC_FULL[cyc_lv]["cyc_pct"],
                with_ele=with_ele,
                mult=clr_more_unit,
                return_split=True,
                hand_override=mh_local or None,
            )
            t_oh, p_oh = _eval_clr_cyc_hit(
                CYC_FULL[cyc_lv]["cyc_pct"],
                with_ele=with_ele,
                mult=clr_more_unit,
                return_split=True,
                hand_override=oh_local or None,
            )
            return t_mh + t_oh, p_mh + p_oh
        return _eval_clr_cyc_hit(
            CYC_FULL[cyc_lv]["cyc_pct"],
            with_ele=with_ele,
            mult=clr_more_unit,
            return_split=True,
        )

    # Unit hits (mult = clr_more_unit; Rage/Mom/Burg/RF2/AC2 applied causally per scenario window!)
    u_spin_el_tot, u_spin_el_phys = _eval_clr_cyc_spin_dw(clr_has_bereks or clr_use_bc)
    u_spin_noel_tot, u_spin_noel_phys = _eval_clr_cyc_spin_dw(False) if clr_use_bc else (u_spin_el_tot, u_spin_el_phys)
    # Blood-Enhanced Cyclone Waves (`Cyclone.txt:92-112`: 2.5m radius, 1 wave per 0.62s scaled by AS, inflicts Bleeding, +50% ele if Elemental!)
    u_bw_el_tot, u_bw_el_phys = (
        _eval_clr_cyc_hit(
            CYC_FULL[cyc_lv]["blood_pct"],
            with_ele=(clr_has_bereks or clr_use_bc),
            mult=clr_more_unit,
            return_split=True,
        )
        if eff_map_stance == "blood"
        else (0.0, 0.0)
    )
    u_bw_noel_tot, u_bw_noel_phys = (
        _eval_clr_cyc_hit(CYC_FULL[cyc_lv]["blood_pct"], with_ele=False, mult=clr_more_unit, return_split=True)
        if (eff_map_stance == "blood" and clr_use_bc)
        else (u_bw_el_tot, u_bw_el_phys)
    )

    # Sand-Enhanced Cyclone Disks (`Cyclone.txt:72-91`: 1 disk per 0.333s FIXED, 1.2s dur, 0.15s hit -> 24.024 emitted ticks/s, +50% ele if Elemental!)
    u_sd_el_tot, u_sd_el_phys = (
        _eval_clr_cyc_hit(
            CYC_FULL[cyc_lv]["sand_pct"],
            with_ele=(clr_has_bereks or clr_use_bc),
            mult=clr_more_unit,
            return_split=True,
        )
        if eff_map_stance == "sand"
        else (0.0, 0.0)
    )
    u_sd_noel_tot, u_sd_noel_phys = (
        _eval_clr_cyc_hit(CYC_FULL[cyc_lv]["sand_pct"], with_ele=False, mult=clr_more_unit, return_split=True)
        if (eff_map_stance == "sand" and clr_use_bc)
        else (u_sd_el_tot, u_sd_el_phys)
    )
    clr_sd_emitted_ticks_s = (1.0 / 0.333) * (1.2 / 0.15)  # 24.024 ticks/s across ~3.6 active disks

    # Setup skill hit damages (Rending Dash, Bloodied Blade, Sand Scour) on clear Lv82 mob
    u_rd_tot, _ = eval_damage_hit(
        rd_tbl_clr["ad_pct"],
        (1.40 if rd_has_mom else 1.0)
        * (1.18 if "Close Combat II" in rd_s else 1.0)
        * (1.20 if rd_has_meginord else 1.0),
        float(mon_clear_lv82.armour),
        0.0,
        False,
        False,
        added_bp_phys=clr_rd_added_bp,
        **setup_hit_mods(rd_s),
        heft_max_phys="Heft" in rd_s,
        is_boss=False,
        use_ws1=use_ws1_clear,
        return_split=True,
        clear_killed_dmg_add=clr_killed_dmg_add,
        hit_chance_override=hit_chance_clear,
    )
    u_bb_strike_tot, u_bb_strike_phys = (
        eval_damage_hit(
            BLOODIED_BLADE_STRIKE_PCT[bb_eff_lv],
            1.0,
            float(mon_clear_lv82.armour),
            0.0,
            False,
            False,
            added_bp_phys=clr_bb_added_bp,
            is_boss=False,
            use_ws1=use_ws1_clear,
            **bb_hit_mods,
            heft_max_phys=bb_has_heft,
            return_split=True,
            clear_killed_dmg_add=clr_killed_dmg_add,
            hit_chance_override=hit_chance_clear,
        )
        if eff_map_stance == "blood"
        else (0.0, 0.0)
    )
    u_bb_expl_tot, u_bb_expl_phys = (
        eval_damage_hit(
            BLOODIED_BLADE_EXPL_PCT[bb_eff_lv],
            1.0,
            float(mon_clear_lv82.armour),
            0.0,
            False,
            False,
            added_bp_phys=clr_bb_added_bp,
            is_boss=False,
            use_ws1=use_ws1_clear,
            **bb_hit_mods,
            heft_max_phys=bb_has_heft,
            return_split=True,
            clear_killed_dmg_add=clr_killed_dmg_add,
            hit_chance_override=hit_chance_clear,
        )
        if eff_map_stance == "blood"
        else (0.0, 0.0)
    )
    u_ss_strike_tot, u_ss_strike_phys = (
        eval_damage_hit(
            SAND_SCOUR_ATK_PCT[ss_eff_lv],
            1.0,
            float(mon_clear_lv82.armour),
            0.0,
            False,
            False,
            added_bp_phys=clr_ss_added_bp,
            is_boss=False,
            use_ws1=use_ws1_clear,
            **ss_hit_mods,
            heft_max_phys=ss_has_heft,
            return_split=True,
            clear_killed_dmg_add=clr_killed_dmg_add,
            hit_chance_override=hit_chance_clear,
        )
        if eff_map_stance == "sand"
        else (0.0, 0.0)
    )
    u_ss_disk_tot, u_ss_disk_phys = (
        eval_damage_hit(
            SAND_SCOUR_DISK_PCT[ss_eff_lv],
            1.0,
            float(mon_clear_lv82.armour),
            0.0,
            False,
            False,
            added_bp_phys=clr_ss_added_bp,
            is_boss=False,
            use_ws1=use_ws1_clear,
            **ss_hit_mods,
            heft_max_phys=ss_has_heft,
            return_split=True,
            clear_killed_dmg_add=clr_killed_dmg_add,
            hit_chance_override=hit_chance_clear,
        )
        if eff_map_stance == "sand"
        else (0.0, 0.0)
    )

    # Backwards-compatible 6s unenhanced / Berek / Blade Conduit reference values
    clr_spin_tot_hit = u_spin_el_tot * clr_mom_burg_6s * clr_rage_more
    clr_spin_phys_hit = u_spin_el_phys * clr_mom_burg_6s * clr_rage_more

    if clr_has_bereks or clr_use_bc:
        est_rare_hits_clr = max(1, math.ceil((6.0 * float(mon_clear_lv82.base_life)) / max(1.0, clr_spin_tot_hit)))
        clr_shock_mult = (1.0 + float(est_rare_hits_clr - 1) * 1.20) / float(est_rare_hits_clr)
    else:
        est_rare_hits_clr = 1
        clr_shock_mult = 1.0

    # Conservative Ancestral Call II map echo multiplier (`sup_str.lua:164-184`, `Keywords.txt:Echoing Skills`):
    # 2 spirits echo for 50% less damage each on skill start every 3.0s/5.0s; capped at 1.0s echo burst!
    # Overlap: pack=0.70 (2*0.50*0.70 = +0.70x for 1.0s), sparse=0.50, tough_rare=0.50 (conservative 1-spirit).
    def _ac2_mult_for_weave(dur_s: float, overlap_f: float, boosted: bool) -> float:
        if (not boosted) or dur_s <= 1e-9:
            return 1.0
        return 1.0 + (2.0 * 0.50 * overlap_f) * min(dur_s, 1.0) / dur_s

    # Conservative Rageforged II 1-button steady multiplier (if RF2 is on Cyclone without stance refresh)
    def _rf2_clear_mult(rage_before: float, spend_now: bool) -> tuple[float, float]:
        if not cyc_has_rageforged:
            return 1.0, rage_before
        if rage_before >= 10.0 - 1e-9:
            exp_spend = 10.0 if rageforged_no_skip else 7.0
            return 1.35, max(0.0, rage_before - (exp_spend if spend_now else 0.0))
        return 1.0, rage_before

    # Causal discrete-event scenario runner for ALL 4 map scenarios (0 starting Frenzy, 0 starting Rage!)
    # Models continuous 6.0s Cyclone spinning across packs (NOT cancelling Cyclone on every pack!) so:
    # - 1-button / Berek holds Cyclone continuously across packs (zero setup downtime, zero Momentum/Burgeon reset!)
    # - Blood/Sand Stance enters Bloodied Blade / Sand Scour (hold) ONCE per 6.0s enhancement window when Frenzy >= 1
    #   (paying real attack + 0.12s hold downtime, -50% hold MS, WS cost, and resetting Momentum/Burgeon II to t=0!)
    # - Strictly ZERO free charges: cold start earns first charge via Sniper's Mark -> crit (Normal/Magic=1, Rare=2)
    #   or Rending Dash pack kill (0 on lone tough rare!), and pauses if charge-starved!
    _MOB_LIFE = float(mon_clear_lv82.base_life)
    _PERP_COST_FRENZY = (
        (0.75 if bb_has_perpetual else 1.0)
        if eff_map_stance == "blood"
        else ((0.75 if ss_has_perpetual else 1.0) if eff_map_stance == "sand" else 1.0)
    )
    _MAX_FRENZY_CLR = 3.0
    _OVLP_BW = {"pack": 0.85, "sparse": 0.55, "tough_rare": 0.65}
    _OVLP_SD = {"pack": 0.45, "sparse": 0.25, "tough_rare": 0.25}
    _OVLP_AC = {"pack": 0.70, "sparse": 0.50, "tough_rare": 0.0}

    def _run_map_scenario(
        *,
        sc_name: str,
        total_dur_s: float,
        pack_spacing_m: float,
        rarity: str,
        n_mobs: int,
        overlap_mode: str,
        allow_optional_bc: bool = False,
        use_stance_here: bool = True,
        continuous_combat: bool = False,
    ) -> dict[str, object]:
        t_s = 0.0
        frenzy = 0.0  # STRICTLY ZERO FREE CHARGES!
        rage_m = 0.0  # STRICTLY ZERO FREE RAGE!
        next_rage_t = swing_progress = 0.0
        spin_base_hits = agg["weapon_aps"] * 3.30 * cyc_dw_as_mult

        def spin_contact(duration: float, initial: float, progress: float):
            nonlocal next_rage_t, swing_progress
            end, next_rage_t, avg, speed, swing_progress, hits = M.melee_rage_window(
                duration,
                t_s,
                initial,
                next_rage_t,
                max_rage_clear,
                clr_rage_gain_per_icd,
                spin_base_hits,
                clr_eff_as_cyc,
                has_rage3,
                progress,
            )
            return end, avg, speed, hits

        enh_until_t = -1.0
        bc_gnd_until_t = -1.0
        next_smark_t = 0.0
        next_rd_t = 0.0
        next_bc_t = 0.0
        next_cf_t = 0.0
        next_ac_t = 0.0
        cyc_chan_t = 0.0  # continuous Cyclone channel duration (resets on stance/mark/BC/dash!)
        cur_chan_rf2_m = 1.0  # per-channel Rageforged II activation state (reset on every fresh channel start!)

        tot_dmg = 0.0
        tot_phys_dmg = 0.0
        tot_setup_t = 0.0
        tot_spin_t = 0.0
        tot_enh_spin_t = 0.0
        tot_travel_empty_t = 0.0
        tot_cost = 0.0
        tot_charges_earned = 0.0
        tot_charges_spent = 0.0
        stance_entries = 0
        smark_presses = 0
        rd_combat_presses = 0
        bc_presses = 0
        rf2_ok_weaves = 0
        rf2_fail_weaves = 0
        bw_active_phys_hit_max = 0.0
        bleed_from_bw_t = 0.0

        ov_bw = _OVLP_BW[overlap_mode]
        ov_sd = _OVLP_SD[overlap_mode]
        ov_ac = _OVLP_AC[overlap_mode]
        want_stance = use_stance_here and (eff_map_stance in ("blood", "sand"))
        has_smark_cr = eff_map_charge_route in ("smark", "smark_rd")
        has_rd_cr = bool(getattr(bp, "use_rending_dash", True)) and eff_map_charge_route in ("rd_kill", "smark_rd")
        has_cf_cr = eff_map_charge_route == "combat_frenzy"

        # Fraction of spin time in contact with enemies vs empty corridor between packs:
        # Use constant unsupported Cyclone baseline radius proxy (2.2m) here so AoE scaling is NOT
        # double-counted inside `map_scenarios`; Cyclone sustained reach is scored strictly ONCE via
        # `MAA_OBJECTIVE_WEIGHTS["clear_cyc_reach_log"]` (`docs/BUILD_PRINCIPLES.md:17-19`).
        pack_contact_m = 4.0 + 2.2
        contact_frac = 1.0 if continuous_combat else min(1.0, pack_contact_m / max(pack_contact_m, pack_spacing_m))

        # Expected Rending Dash kill/cull probability evaluated dynamically at ACTUAL current `rage_m`
        # (`Rending_Dash.txt:95-137,550`, `Keywords.txt:214-217`):
        # - Cold-start fresh pack (`is_cold_fresh=True`): targets are at 100% HP and Rage=0 -> Dash MUST kill
        #   strictly with its own hit damage (`rd_dmg_now >= _MOB_LIFE`), zero assumed pre-damage!
        # - Subsequent pack bridges (`is_cold_fresh=False`): explicit live cull/kill model on weakened living mobs
        #   (`<=35%` Cull threshold OR Dash's own hit at current `rage_m`), gated by living overlap so mobs
        #   already killed by Cyclone are NOT credited to Dash. Strictly 0.0 on lone tough rares!
        def _rd_kill_prob_at(rage_cur: float, *, is_cold_fresh: bool) -> float:
            if rarity == "rare" or n_mobs <= 1:
                return 0.0
            rg_now = 1.0 + M.effective_rage(rage_cur, rage_eff) / 100.0
            rd_dmg_now = u_rd_tot * rg_now
            pack_ov = 0.75 if overlap_mode == "pack" else 0.45
            if is_cold_fresh:
                # Fresh 100% HP Normal target: no pre-damage; Dash must kill with its own hit (with roll variance)
                p_fresh = min(1.0, max(0.0, (rd_dmg_now / max(1.0, _MOB_LIFE) - 0.85) / 0.30))
                return p_fresh * pack_ov
            # Active pack bridge: Dash 1-shots full-HP targets OR culls/kills living targets damaged into (0, rd_lethal_hp]
            rd_lethal_hp = min(_MOB_LIFE, max(0.35 * _MOB_LIFE, rd_dmg_now))
            sp_dps_now = max(1.0, clr_hits_s * (u_spin_el_tot if clr_has_bereks else u_spin_noel_tot) * rg_now)
            t_cyc_kill = _MOB_LIFE / sp_dps_now
            living_ov = min(1.0, t_cyc_kill / max(0.25, clr_rd_atk_t + 0.20))
            p_bridge = 1.0 if rd_dmg_now >= _MOB_LIFE else (rd_lethal_hp / max(1.0, _MOB_LIFE)) * living_ov
            return p_bridge * pack_ov

        eternal_mark_rem_hits = 0.0
        eternal_mark_base_y = 0.0
        eternal_mark_p0 = 0.0
        eternal_mark_p1 = 0.0

        # Simulate chronologically up to `total_dur_s`
        step_guard = 0
        while t_s < total_dur_s - 1e-6 and step_guard < 32:
            step_guard += 1
            rem_t = total_dur_s - t_s

            # 1. Optional Blade Conduit Lv9 (only when enabled & requested, e.g. tough rare / stationary pack)
            if (
                allow_optional_bc
                and clr_use_bc
                and t_s >= next_bc_t - 1e-9
                and t_s >= bc_gnd_until_t - 0.15
                and rem_t > clr_bc_cast_t
            ):
                t_s += clr_bc_cast_t
                tot_setup_t += clr_bc_cast_t
                tot_cost += clr_bc_cost
                bc_gnd_until_t = t_s + bc_ground_dur_s
                next_bc_t = t_s + bc_cd_s
                bc_presses += 1
                cyc_chan_t = 0.0
                rem_t = total_dur_s - t_s
                if rem_t <= 1e-6:
                    break

            # 2. Check Blood/Sand Stance entry / 6.0s refresh
            enh_active = want_stance and (t_s < enh_until_t - 1e-6)
            if want_stance and not enh_active:
                if frenzy >= 1.0 - 1e-9 and rem_t > clr_stance_setup_t:
                    # Enter Blood Stance (`Bloodied Blade` hold) or Sand Stance (`Sand Scour` hold)
                    t_s += clr_stance_setup_t
                    tot_setup_t += clr_stance_setup_t
                    tot_cost += clr_bb_cost if eff_map_stance == "blood" else clr_ss_cost
                    frenzy = max(0.0, frenzy - _PERP_COST_FRENZY)
                    tot_charges_spent += _PERP_COST_FRENZY
                    stance_entries += 1
                    enh_until_t = t_s + 6.0  # Exact 6.0s duration (`Cyclone.txt:58`)!
                    enh_active = True
                    cyc_chan_t = 0.0  # Stopping to enter stance resets Momentum & Burgeon II!
                    rg_m_st = 1.0 + M.effective_rage(rage_m, rage_eff) / 100.0
                    if eff_map_stance == "blood":
                        tot_dmg += (2.0 * u_bb_strike_tot + u_bb_expl_tot) * rg_m_st
                        tot_phys_dmg += (2.0 * u_bb_strike_phys + u_bb_expl_phys) * rg_m_st
                    else:
                        tot_dmg += (u_ss_strike_tot + 3.0 * 0.45 * u_ss_disk_tot) * rg_m_st
                        tot_phys_dmg += (u_ss_strike_phys + 3.0 * 0.45 * u_ss_disk_phys) * rg_m_st
                    rem_t = total_dur_s - t_s
                    if rem_t <= 1e-6:
                        break
                elif (
                    has_rd_cr
                    and (p_rd_now := _rd_kill_prob_at(rage_m, is_cold_fresh=(tot_spin_t <= 1e-9))) > 0.25
                    and t_s >= next_rd_t - 1e-9
                    and rem_t > clr_rd_atk_t
                ):
                    # Earn Frenzy Charge via Rending Dash's OWN kill/cull at actual current Rage (0.0 on lone tough rare!)
                    t_s += clr_rd_atk_t
                    tot_setup_t += clr_rd_atk_t
                    tot_cost += clr_rd_cost
                    next_rd_t = t_s + clr_rd_cd
                    rd_combat_presses += 1
                    cyc_chan_t = 0.0
                    rg_rd = 1.0 + M.effective_rage(rage_m, rage_eff) / 100.0
                    rd_dmg_pack = u_rd_tot * rg_rd * min(n_mobs, 3)
                    tot_dmg += rd_dmg_pack
                    tot_phys_dmg += rd_dmg_pack * 0.85
                    earned_rd = min(_MAX_FRENZY_CLR - frenzy, p_rd_now * (2.0 if overlap_mode == "pack" else 1.2))
                    frenzy = min(_MAX_FRENZY_CLR, frenzy + earned_rd)
                    tot_charges_earned += earned_rd
                    continue
                elif has_smark_cr and t_s >= next_smark_t - 1e-9 and rem_t > clr_smark_cast_t + 0.1:
                    # Earn Frenzy Charge via Sniper's Mark -> Consumption crit at real rarity (`Snipers_Mark.txt:65-106,321-327`,
                    # `Eternal_Mark.txt`, `sup_int.lua:4493,4511`):
                    # - WITHOUT Eternal Mark: 1st crit Consumes Mark -> grants 1 (Normal/Magic) or 2 (Rare) Frenzy Charges.
                    # - WITH Eternal Mark: 1st crit Activates WITHOUT Consuming (0 charges); ONLY 2nd crit Consumes Mark
                    #   and grants 1/2 Frenzy Charges ONCE (requires target to survive >= 2 hits and take >= 2 crits; NO 50% or 2x!).
                    t_s += clr_smark_cast_t
                    tot_setup_t += clr_smark_cast_t
                    tot_cost += clr_smark_cost
                    next_smark_t = t_s + clr_smark_cd
                    smark_presses += 1
                    cyc_chan_t = 0.0
                    crits_needed = 2.0 if smark_has_eternal else 1.0
                    mark_rate = spin_base_hits * (
                        clr_eff_as_cyc + (0.10 if has_rage3 and rage_m < max_rage_clear else 0.0)
                    )
                    dt_crit = min(
                        total_dur_s - t_s,
                        crits_needed / max(0.4, mark_rate * max(0.05, clr_crit_per_hit)),
                    )
                    rg_pre = 1.0 + M.effective_rage(rage_m, rage_eff) / 100.0
                    mb_pre = _avg_mom_burg_window(dt_crit, start_chan_t=0.0)
                    ele_pre = clr_has_bereks or (allow_optional_bc and t_s < bc_gnd_until_t)
                    shk_pre = clr_shock_mult if ele_pre else 1.0
                    sp_h_pre = (u_spin_el_tot if ele_pre else u_spin_noel_tot) * rg_pre * mb_pre
                    sp_p_pre = (u_spin_el_phys if ele_pre else u_spin_noel_phys) * rg_pre * mb_pre
                    mob_hits_to_kill = max(1.0, (_MOB_LIFE * (18.0 if rarity == "rare" else 1.5)) / max(1.0, sp_h_pre))
                    # Bound spin time on the marked target by actual target survival (cannot keep hitting a dead mob!)
                    dt_crit = min(dt_crit, max(1.0 / max(0.5, mark_rate), mob_hits_to_kill / max(0.5, mark_rate)))
                    rage_m, _, mark_speed, hits_crit_win = spin_contact(dt_crit, rage_m, 0.0)
                    mark_rate = spin_base_hits * mark_speed
                    tot_dmg += mark_rate * sp_h_pre * shk_pre * dt_crit
                    tot_phys_dmg += mark_rate * sp_p_pre * dt_crit
                    tot_spin_t += dt_crit
                    tot_cost += (clr_cyc_life_s if has_blood_magic else clr_cyc_mana_s) * mark_speed * dt_crit
                    t_s += dt_crit
                    cyc_chan_t += dt_crit
                    # `clr_crit_per_hit` already includes accuracy (`Hinekoras_Sight.txt:52-55` + `Keywords.txt:5660-73`:
                    # Inevitable Critical Hits + Cannot be Evaded -> exact 1.0, NEVER clamp to 0.99!)
                    p_c_sm = min(1.0, max(0.0, clr_crit_per_hit))
                    actual_hits_elapsed = min(hits_crit_win, mob_hits_to_kill)
                    base_y = 2.0 if rarity == "rare" else 1.0
                    if smark_has_eternal:
                        # Deterministic consumption ONLY on 2nd crit (0 charges on 1st crit; 0 charges if target dies on hit 1!)
                        if actual_hits_elapsed >= 2.0:
                            if p_c_sm >= 1.0 - 1e-12:
                                p_0c, p_1c_only, p_2c_elapsed = 0.0, 0.0, 1.0
                            else:
                                p_0c = (1.0 - p_c_sm) ** actual_hits_elapsed
                                p_1c_only = (
                                    actual_hits_elapsed * p_c_sm * (1.0 - p_c_sm) ** max(0.0, actual_hits_elapsed - 1.0)
                                )
                                p_2c_elapsed = max(0.0, min(1.0, 1.0 - p_0c - p_1c_only))
                            y_sm = base_y * p_2c_elapsed
                        else:
                            p_0c = 0.0 if p_c_sm >= 1.0 - 1e-12 else (1.0 - p_c_sm) ** actual_hits_elapsed
                            p_1c_only = 1.0 - p_0c
                            y_sm = 0.0
                        rem_hits_surv = max(0.0, mob_hits_to_kill - actual_hits_elapsed)
                        if rem_hits_surv > 0.5 and (p_0c + p_1c_only) > 1e-6:
                            eternal_mark_rem_hits = rem_hits_surv
                            eternal_mark_base_y = base_y
                            eternal_mark_p0 = p_0c
                            eternal_mark_p1 = p_1c_only
                        else:
                            eternal_mark_rem_hits = 0.0
                            eternal_mark_p0 = 0.0
                            eternal_mark_p1 = 0.0
                    else:
                        # No Eternal Mark: 1st crit immediately Consumes Mark -> grants 1 (Normal) / 2 (Rare) charges!
                        p_1c_elapsed = 1.0 if p_c_sm >= 1.0 - 1e-12 else (1.0 - (1.0 - p_c_sm) ** actual_hits_elapsed)
                        y_sm = base_y * p_1c_elapsed
                        eternal_mark_rem_hits = 0.0
                        eternal_mark_p0 = 0.0
                        eternal_mark_p1 = 0.0
                    earned_sm = min(_MAX_FRENZY_CLR - frenzy, y_sm) if hits_crit_win else 0.0
                    frenzy = min(_MAX_FRENZY_CLR, frenzy + earned_sm)
                    tot_charges_earned += earned_sm
                    continue

            # 3. Spin slice duration:
            #    - If enhanced: spin until 6.0s enhancement expires (or end of scenario)!
            #    - If unenhanced & want_stance: spin until next charge generator CD (smark / rd / cf) or 2.0s!
            #    - If not want_stance (1-button / Berek / BC): spin continuously for remaining window (or BC refresh)!
            if enh_active:
                dt_sl = min(rem_t, max(0.1, enh_until_t - t_s))
            elif want_stance:
                next_gen_t = total_dur_s
                if has_smark_cr:
                    next_gen_t = min(next_gen_t, max(t_s + 0.5, next_smark_t))
                if has_rd_cr:
                    # Even if cold-start fresh mobs exceed a 1-shot RD hit (e.g. Early Lv75), spin briefly (~0.75s)
                    # to weaken mobs into Rending Dash's 35% Cull threshold & build Rage, then re-evaluate RD!
                    if _rd_kill_prob_at(rage_m, is_cold_fresh=(tot_spin_t <= 1e-9)) > 0.25:
                        next_gen_t = min(next_gen_t, max(t_s + 0.5, next_rd_t))
                    elif tot_spin_t <= 1e-9 and _rd_kill_prob_at(max(rage_m, 10.0), is_cold_fresh=False) > 0.25:
                        next_gen_t = min(next_gen_t, max(t_s + 0.75, next_rd_t))
                if has_cf_cr:
                    next_gen_t = min(next_gen_t, max(t_s + 0.5, next_cf_t))
                dt_sl = min(rem_t, max(0.5, next_gen_t - t_s))
            elif allow_optional_bc and clr_use_bc:
                dt_sl = min(rem_t, max(0.5, next_bc_t - t_s))
            else:
                dt_sl = rem_t

            # Check Rageforged II & Ancestral Call II on fresh Cyclone channel start
            is_fresh = cyc_chan_t <= 1e-9
            if is_fresh and cyc_has_rageforged:
                cur_chan_rf2_m, rage_m = _rf2_clear_mult(rage_m, spend_now=True)
                if cur_chan_rf2_m > 1.0:
                    rf2_ok_weaves += 1
                else:
                    rf2_fail_weaves += 1
            elif not cyc_has_rageforged:
                cur_chan_rf2_m = 1.0
            rf2_m_now = cur_chan_rf2_m

            ac_boosted_now = False
            if cyc_ac_interval_s > 0.0 and is_fresh and t_s >= next_ac_t - 1e-9:
                ac_boosted_now = True
                next_ac_t = t_s + cyc_ac_interval_s

            # Sparse travel consumes channel time but cannot grant Rage or consume a Mark.
            eff_contact_sl = contact_frac if overlap_mode == "sparse" else 1.0
            rage_end, rage_avg_sl, spin_speed, contact_hits = spin_contact(
                dt_sl * eff_contact_sl, rage_m, 0.0 if is_fresh else swing_progress
            )
            spin_rate = spin_base_hits * spin_speed
            clr_bw_rate_s = spin_speed / 0.62
            travel_speed = clr_eff_as_cyc + (0.10 if has_rage3 and rage_end < max_rage_clear else 0.0)
            cost_speed = spin_speed * eff_contact_sl + travel_speed * (1 - eff_contact_sl)
            rg_m_sl = 1.0 + M.effective_rage(rage_avg_sl, rage_eff) / 100.0
            mb_sl = _avg_mom_burg_window(dt_sl, start_chan_t=cyc_chan_t)
            ac_sl = _ac2_mult_for_weave(dt_sl, ov_ac, ac_boosted_now)

            # Elemental ground overlap during this slice
            if clr_has_bereks:
                ele_frac_sl = 1.0
            elif allow_optional_bc and clr_use_bc and t_s < bc_gnd_until_t - 1e-9:
                rem_gnd_t = max(0.0, bc_gnd_until_t - t_s)
                if continuous_combat:
                    ele_frac_sl = min(1.0, rem_gnd_t / max(0.1, dt_sl))
                else:
                    ele_frac_sl = min(1.0, min(rem_gnd_t, 3.0 / max(0.5, clear_cyc_spin_mps)) / max(0.1, dt_sl))
            else:
                ele_frac_sl = 0.0

            base_scale_spin = rg_m_sl * mb_sl * rf2_m_now * ac_sl
            base_scale_sec = rg_m_sl * mb_sl * rf2_m_now
            shk_el = clr_shock_mult if ele_frac_sl > 0.0 else 1.0

            spin_dps_sl = (
                spin_rate
                * base_scale_spin
                * (ele_frac_sl * u_spin_el_tot * shk_el + (1.0 - ele_frac_sl) * u_spin_noel_tot)
            )
            spin_phys_sl = (
                spin_rate * base_scale_spin * (ele_frac_sl * u_spin_el_phys + (1.0 - ele_frac_sl) * u_spin_noel_phys)
            )
            sec_dps_sl = 0.0
            sec_phys_sl = 0.0
            if enh_active:
                if eff_map_stance == "blood":
                    sec_dps_sl = (
                        clr_bw_rate_s
                        * ov_bw
                        * base_scale_sec
                        * (ele_frac_sl * u_bw_el_tot * shk_el + (1.0 - ele_frac_sl) * u_bw_noel_tot)
                    )
                    sec_phys_sl = (
                        clr_bw_rate_s
                        * ov_bw
                        * base_scale_sec
                        * (ele_frac_sl * u_bw_el_phys + (1.0 - ele_frac_sl) * u_bw_noel_phys)
                    )
                    bw_active_phys_hit_max = max(
                        bw_active_phys_hit_max,
                        base_scale_sec * (ele_frac_sl * u_bw_el_phys + (1.0 - ele_frac_sl) * u_bw_noel_phys),
                    )
                elif eff_map_stance == "sand":
                    sec_dps_sl = (
                        clr_sd_emitted_ticks_s
                        * ov_sd
                        * base_scale_sec
                        * (ele_frac_sl * u_sd_el_tot * shk_el + (1.0 - ele_frac_sl) * u_sd_noel_tot)
                    )
                    sec_phys_sl = (
                        clr_sd_emitted_ticks_s
                        * ov_sd
                        * base_scale_sec
                        * (ele_frac_sl * u_sd_el_phys + (1.0 - ele_frac_sl) * u_sd_noel_phys)
                    )

            # On sparse packs, empty travel between packs reduces active enemy contact fraction (`contact_frac`)
            # while enhancement timer still ticks down honestly!
            tot_dmg += (spin_dps_sl + sec_dps_sl) * dt_sl * eff_contact_sl
            tot_phys_dmg += (spin_phys_sl + sec_phys_sl) * dt_sl * eff_contact_sl
            tot_spin_t += dt_sl
            if overlap_mode == "sparse":
                tot_travel_empty_t += dt_sl * (1.0 - eff_contact_sl)
            if enh_active:
                tot_enh_spin_t += dt_sl
                if eff_map_stance == "blood":
                    bleed_from_bw_t += dt_sl
            tot_cost += (clr_cyc_life_s if has_blood_magic else clr_cyc_mana_s) * cost_speed * dt_sl
            t_s += dt_sl
            cyc_chan_t += dt_sl
            rage_m = rage_end

            # Causal Eternal Mark 2nd-crit Consumption ONLY after subsequent spin hits actually elapse on a surviving target!
            if eternal_mark_rem_hits > 0.5 and contact_hits:
                slice_hits_em = min(eternal_mark_rem_hits, contact_hits)
                p_c_em = min(1.0, max(0.0, clr_crit_per_hit))
                if p_c_em >= 1.0 - 1e-12:
                    p_0_sl = 0.0
                    p_ge1_sl = min(1.0, slice_hits_em)
                    p_1_sl = 1.0 if (1.0 <= slice_hits_em < 2.0) else 0.0
                    p_ge2_sl = 1.0 if slice_hits_em >= 2.0 else 0.0
                else:
                    p_0_sl = (1.0 - p_c_em) ** slice_hits_em
                    p_ge1_sl = 1.0 - p_0_sl
                    p_1_sl = slice_hits_em * p_c_em * (1.0 - p_c_em) ** max(0.0, slice_hits_em - 1.0)
                    p_ge2_sl = max(0.0, min(1.0, 1.0 - p_0_sl - p_1_sl)) if slice_hits_em >= 2.0 else 0.0
                p_consume_now = eternal_mark_p1 * p_ge1_sl + eternal_mark_p0 * p_ge2_sl
                earned_em = min(_MAX_FRENZY_CLR - frenzy, eternal_mark_base_y * p_consume_now)
                frenzy = min(_MAX_FRENZY_CLR, frenzy + earned_em)
                tot_charges_earned += earned_em
                eternal_mark_rem_hits = max(0.0, eternal_mark_rem_hits - slice_hits_em)
                new_p0 = eternal_mark_p0 * p_0_sl
                new_p1 = eternal_mark_p1 * p_0_sl + eternal_mark_p0 * p_1_sl
                eternal_mark_p0, eternal_mark_p1 = new_p0, new_p1

            # Passive Combat Frenzy trigger (6.1-6.4s ICD)
            if has_cf_cr and t_s >= next_cf_t - 1e-9:
                cf_icd = 6.4 if tier_norm == "early" else (6.2 if tier_norm == "mid" else 6.1)
                frenzy = min(_MAX_FRENZY_CLR, frenzy + 1.10)
                tot_charges_earned += 1.10
                next_cf_t = t_s + cf_icd

            # After a 6s spin finishes across packs, bridging into a NEW pack meets FRESH full-HP targets at current Rage!
            p_rd_bridge_now = _rd_kill_prob_at(rage_m, is_cold_fresh=True) if has_rd_cr else 0.0
            if (
                has_rd_cr
                and want_stance
                and (not continuous_combat)
                and frenzy < 1.0 - 1e-9
                and p_rd_bridge_now > 0.25
                and t_s >= next_rd_t - 1e-9
                and (total_dur_s - t_s) > clr_rd_atk_t
            ):
                t_s += clr_rd_atk_t
                tot_setup_t += clr_rd_atk_t
                tot_cost += clr_rd_cost
                next_rd_t = t_s + clr_rd_cd
                rd_combat_presses += 1
                cyc_chan_t = 0.0
                earned_rd2 = min(_MAX_FRENZY_CLR - frenzy, p_rd_bridge_now * (2.0 if overlap_mode == "pack" else 1.2))
                frenzy = min(_MAX_FRENZY_CLR, frenzy + earned_rd2)
                tot_charges_earned += earned_rd2

        tot_elapsed = max(0.01, tot_spin_t + tot_setup_t)
        eff_dps_sc = tot_dmg / tot_elapsed
        eff_phys_dps_sc = tot_phys_dmg / tot_elapsed
        enh_uptime_sc = tot_enh_spin_t / max(0.01, tot_spin_t)
        setup_frac_sc = tot_setup_t / tot_elapsed

        # Exact movement speed during combat (NEVER exceeds pure spin MS when paying setup pauses!)
        setup_dist_m = (
            stance_eff_mps_clr * (stance_entries * clr_stance_setup_t)
            + smark_mps_clr * (smark_presses * clr_smark_cast_t)
            + bc_clr_mps * (bc_presses * clr_bc_cast_t)
            + clear_cyc_spin_mps * (rd_combat_presses * clr_rd_atk_t)
        )
        net_combat_mps = (tot_spin_t * clear_cyc_spin_mps + setup_dist_m) / tot_elapsed
        net_ms_pct_sc = (net_combat_mps / M.BASE_WALK_SPEED_MPS - 1.0) * 100.0
        cost_per_s_sc = tot_cost / tot_elapsed
        tot_presses_sc = stance_entries + smark_presses + bc_presses + rd_combat_presses
        return {
            "scenario": sc_name,
            "effective_dps": round(eff_dps_sc),
            "effective_phys_dps": round(eff_phys_dps_sc),
            "elapsed_s": round(tot_elapsed, 3),
            "setup_downtime_s": round(tot_setup_t, 3),
            "setup_downtime_frac": round(setup_frac_sc, 4),
            "enhanced_spin_uptime_frac": round(enh_uptime_sc, 4),
            "charges_earned": round(tot_charges_earned, 2),
            "charges_spent": round(tot_charges_spent, 2),
            "stance_entries": stance_entries,
            "smark_casts": smark_presses,
            "rd_casts": rd_combat_presses,
            "bc_casts": bc_presses,
            "setup_presses_per_10s": round(tot_presses_sc * 10.0 / tot_elapsed, 2),
            "net_combat_mps": round(net_combat_mps, 3),
            "net_effective_ms_pct": round(net_ms_pct_sc, 1),
            "cost_per_s": round(cost_per_s_sc, 1),
            "rf2_ok_weaves": rf2_ok_weaves,
            "rf2_fail_weaves": rf2_fail_weaves,
            "_bw_phys_hit_max": bw_active_phys_hit_max,
            "_bleed_from_bw_frac": bleed_from_bw_t / max(0.01, tot_spin_t),
        }

    # Evaluate all 4 explicit map scenarios (0 starting Frenzy, 0 starting Rage!)
    sc_cold = _run_map_scenario(
        sc_name="cold_start_pack1",
        total_dur_s=6.0,
        pack_spacing_m=6.0,
        rarity="normal",
        n_mobs=6,
        overlap_mode="pack",
        allow_optional_bc=False,
    )
    sc_multi = _run_map_scenario(
        sc_name="multi_pack_chain",
        total_dur_s=24.0,
        pack_spacing_m=6.0,
        rarity="normal",
        n_mobs=6,
        overlap_mode="pack",
        allow_optional_bc=False,
    )
    sc_sparse = _run_map_scenario(
        sc_name="sparse_packs",
        total_dur_s=24.0,
        pack_spacing_m=11.0,
        rarity="normal",
        n_mobs=3,
        overlap_mode="sparse",
        allow_optional_bc=False,
    )
    sc_tough = _run_map_scenario(
        sc_name="tough_rare",
        total_dur_s=12.0,
        pack_spacing_m=0.0,
        rarity="rare",
        n_mobs=1,
        overlap_mode="tough_rare",
        allow_optional_bc=clr_use_bc,
        continuous_combat=True,
    )
    # Exact no-setup 1-button baseline on the EXACT SAME multi-pack scenario for apples-to-apples gain!
    sc_no_setup_multi = _run_map_scenario(
        sc_name="no_setup_1btn_multi",
        total_dur_s=24.0,
        pack_spacing_m=6.0,
        rarity="normal",
        n_mobs=6,
        overlap_mode="pack",
        allow_optional_bc=False,
        use_stance_here=False,
    )

    # Ancestral Call II map sensitivity bounds (explicitly disclosed when AC2 is linked on Cyclone!)
    clr_ac2_sensitivity: dict[str, object] | None = None
    if cyc_has_ac2 or cyc_has_ac1:
        clr_ac2_sensitivity = {
            "support": "Ancestral Call II" if cyc_has_ac2 else "Ancestral Call I",
            "interval_s": cyc_ac_interval_s,
            "modeled_baseline_note": (
                "Priority-1/2 GGPK & PoB2 (sup_str.lua:164-184, Ancestral_Boost.txt:44-50, CalcSetup.lua:1029-1031, "
                "CalcOffence.lua:3878) confirm Cyclone (Strike) is legal with Ancestral Call (3.0s interval, +2 additional "
                "strike targets echoing at 50% less damage), while single-target lone-boss/Channel overlap is 0% (1.0x) in PoB2. "
                "Baseline models 1.0x on lone targets/bosses and caps multi-target pack echo burst at 1.0s (0.70 pack overlap)."
            ),
            "single_target_zero_overlap_mult": 1.0,
            "single_target_modeled_mult": 1.0,
            "single_target_upper_2spirit_mult": 2.0,
        }

    # Authoritative clear_dps & clear_cyc_ms_pct — 100% apples-to-apples across ALL routes on the same 24s causal timeline!
    # - 1-button / Berek / Blade Conduit (off-ground) use `sc_no_setup_multi` (`use_stance_here=False`, 0 setup downtime, 0 MS penalty).
    # - Stance routes (`blood_stance` / `sand_stance`, standalone or + Berek/BC) use `sc_multi` (honest setup/hold downtime, MS slowdown,
    #   6.0s duration, Momentum/Burgeon restart ramp, and real earned Frenzy charge supply).
    clr_waves_phys_hit = float(sc_multi.get("_bw_phys_hit_max", 0.0))

    if eff_map_stance in ("blood", "sand") and float(sc_multi["enhanced_spin_uptime_frac"]) > 0.0:
        clear_dps = float(sc_multi["effective_dps"])
        clear_cyc_ms = float(sc_multi["net_effective_ms_pct"])
        clear_dps_no_bc_1btn = float(sc_no_setup_multi["effective_dps"])
        clear_dps_unshocked = clear_dps / (clr_shock_mult if clr_has_bereks else 1.0)
        if clr_use_bc:
            bc_stationary_overlap_frac = min(1.0, bc_ground_dur_s / 6.0)
            bc_moving_overlap_frac = min(1.0, min(bc_ground_dur_s, 3.0 / max(0.5, clear_cyc_spin_mps)) / 6.0)
            clear_dps_bc_on_ground = float(sc_tough["effective_dps"])
            clear_dps_bc_moving = float(sc_multi["effective_dps"])
        else:
            bc_stationary_overlap_frac = 1.0 if clr_has_bereks else 0.0
            bc_moving_overlap_frac = 1.0 if clr_has_bereks else 0.0
            clear_dps_bc_on_ground = float(sc_tough["effective_dps"])
            clear_dps_bc_moving = clear_dps
    elif clr_has_bereks:
        clear_dps = float(sc_no_setup_multi["effective_dps"])
        clear_dps_unshocked = clear_dps / max(1.0, clr_shock_mult)
        clear_dps_no_bc_1btn = clear_dps_unshocked
        clear_dps_bc_on_ground = clear_dps
        clear_dps_bc_moving = clear_dps
        bc_stationary_overlap_frac = 1.0
        bc_moving_overlap_frac = 1.0
    elif clr_use_bc:
        bc_stationary_overlap_frac = min(1.0, bc_ground_dur_s / 6.0)
        bc_moving_overlap_frac = min(1.0, min(bc_ground_dur_s, 3.0 / max(0.5, clear_cyc_spin_mps)) / 6.0)
        clear_dps_no_bc_1btn = float(sc_no_setup_multi["effective_dps"])
        clear_dps_bc_on_ground = float(sc_tough["effective_dps"])
        sc_bc_moving = _run_map_scenario(
            sc_name="bc_moving_pack",
            total_dur_s=24.0,
            pack_spacing_m=6.0,
            rarity="normal",
            n_mobs=6,
            overlap_mode="pack",
            allow_optional_bc=True,
            use_stance_here=False,
        )
        clear_dps_bc_moving = float(sc_bc_moving["effective_dps"])
        clear_dps_unshocked = clear_dps_bc_on_ground / max(1.0, clr_shock_mult)
        # Main ordinary clear benchmark uses ordinary 1-button Cyclone outside the stationary 3m ground patch!
        clear_dps = clear_dps_no_bc_1btn
    else:
        clear_dps = float(sc_no_setup_multi["effective_dps"])
        clear_dps_unshocked = clear_dps
        clear_dps_no_bc_1btn = clear_dps
        clear_dps_bc_on_ground = clear_dps
        clear_dps_bc_moving = clear_dps
        bc_stationary_overlap_frac = 0.0
        bc_moving_overlap_frac = 0.0

    # Clean internal keys from scenario dicts for JSON serialization
    _bw_bleed_frac_multi = float(sc_multi.pop("_bleed_from_bw_frac", 0.0))
    for _sc_d in (sc_cold, sc_multi, sc_sparse, sc_tough, sc_no_setup_multi):
        _sc_d.pop("_bw_phys_hit_max", None)
        _sc_d.pop("_bleed_from_bw_frac", None)
    map_scenarios_out = {
        "map_stance_mode": eff_map_stance,
        "map_charge_route": eff_map_charge_route,
        "cold_start_pack1": sc_cold,
        "multi_pack_chain": sc_multi,
        "sparse_packs": sc_sparse,
        "tough_rare": sc_tough,
        "no_setup_1btn_multi": sc_no_setup_multi,
        "effective_gain_vs_1btn_pct": round(
            100.0 * (clear_dps / max(1.0, float(sc_no_setup_multi["effective_dps"])) - 1.0), 1
        ),
        "smark_cd_ws1_s": round(clr_smark_cd, 2),
        "rd_cd_ws1_s": round(clr_rd_cd, 2),
        "stance_setup_t_s": round(clr_stance_setup_t, 3),
        "perpetual_charge_active": bool(
            (eff_map_stance == "blood" and bb_has_perpetual) or (eff_map_stance == "sand" and ss_has_perpetual)
        ),
        "eternal_mark_active": bool(smark_has_eternal and eff_map_charge_route in ("smark", "smark_rd")),
    }
    if clr_ac2_sensitivity is not None:
        map_scenarios_out["ancestral_call_sensitivity"] = clr_ac2_sensitivity

    # Sustained Cyclone effective reach proxy (driven strictly by sustained_cyc_radius_mult, NEVER temporary on-kill AoE!)
    clear_cyc_reach_proxy = round(min(sustained_cyc_radius_mult, 2.0), 4)
    # Priority-1 trigger-based Herald clear accounting (`Herald_of_Blood.txt:104-148`, `Blood_of_the_Arena.txt:46`,
    # `Herald_of_Ash.txt:51-64, 216-217`, `act_str.lua:7296-7325, 7491-7520`):
    hoa_active = "Herald of Ash" in active_spirit_gems
    clr_phys_dps = (
        float(sc_multi["effective_phys_dps"])
        if (eff_map_stance in ("blood", "sand") and float(sc_multi["enhanced_spin_uptime_frac"]) > 0.0)
        else (clr_hits_s * clr_spin_phys_hit)
    )
    clr_phys_share = min(1.0, max(0.0, clr_phys_dps / max(1e-6, clear_dps)))
    clr_bleed_ch = bleed_chance_frac_ws1 if use_ws1_clear else bleed_chance_frac_ws2
    clr_bleed_mag = (
        1.0
        + (
            tst.get("bleed_mag_inc", 0.0)
            + tst.get("inc_bleed_mag", 0.0)
            + gg.get("bleed_mag_inc", 0.0)
            + hob_bleed_mag_inc
        )
        / 100.0
    ) * (1.0 + bleed_aggravate_chance)
    clr_best_phys_hit = max(clr_spin_phys_hit, clr_waves_phys_hit)
    # Blood-Enhanced Cyclone Waves innately inflict Bleeding on hit (`Cyclone.txt:94`) -> boosts bleed probability!
    clr_bleed_apply_spin = 1.0 - (1.0 - clr_bleed_ch) ** max(1.0, clr_hits_s * 0.5) if clr_bleed_ch > 0.0 else 0.0
    clr_bleed_apply_p = min(1.0, clr_bleed_apply_spin + (1.0 - clr_bleed_apply_spin) * _bw_bleed_frac_multi)
    clr_bleed_dps = clr_best_phys_hit * M.BLEED_BASE_DPS_FRAC * clr_bleed_mag * clr_bleed_apply_p
    clr_bleed_share = clr_bleed_dps / max(1e-6, clear_dps + clr_bleed_dps)
    has_blood_of_arena = (
        (bp.asc_id == "Duelist1") and ("30726" in bp.asc_nodes) and (bp.formative_years == "pit_fighter")
    )
    clr_blood_loss_frac = min(1.0, clr_bleed_share + (0.20 * clr_phys_share if has_blood_of_arena else 0.0))
    # Unscalable Physical explosion mitigated by Lv82 clear monster Armour=5375 (using actual clear mob life ~10k proxy)
    hob_pop_raw_est = max(133.5, (hob_blood_loss_pct / 100.0) * clr_blood_loss_frac * float(mon_clear_lv82.base_life))
    hob_pop_ar_dr = M.enemy_armour_reduction(float(mon_clear_lv82.armour), hob_pop_raw_est)
    hob_clear_bonus_frac = (
        (hob_blood_loss_pct / 100.0) * clr_blood_loss_frac * (1.0 - hob_pop_ar_dr) if hob_active else 0.0
    )
    hoa_clear_bonus_frac = (
        0.0  # Conservative no-credit for unverified >=20% Overkill 1.2m Ignite DoT during Cyclone clear
    )
    pack_clear_mult = 1.0 + hob_clear_bonus_frac + hoa_clear_bonus_frac
    pack_clear_dps = clear_dps * pack_clear_mult

    # 10. Sustain Audit via `LeechSustainLedger` (Lv82 93.16% Leech Res, Instant-Leech BEFORE Hale Heart,
    #     Flat+Pct Life Regen combined BEFORE regen-rate scaling, Unrounded Float Sustain Gates!)
    # Silas' Hunger (`Silas_Hunger.txt`): inflicts 10% max Life/s Corrupted Blood on self per WC hit (~5s duration)
    has_vaal_pact = (gg.get("has_vaal_pact", 0.0) > 0.0) or (gg.get("vaal_pact", 0.0) > 0.0)
    silas_cb_drain_s = (0.10 * max_life) if wc_has_silas else 0.0
    berserk_drain_s = float(exp_res["_avg_berserk_drain_s"]) + silas_cb_drain_s
    # Priority-1 GGPK `Skills/sup_str.lua:10644-10674` & `Seviras_Devotion.txt:63`:
    # Sevira's Devotion Blood Nova (4s CD, consumes 25% of current Life) triggers on ANY supported attack hit!
    _sevira_on_cyc = "Sevira's Devotion" in set(bp.cyc_supports or ())
    _sevira_on_wc = "Sevira's Devotion" in set(bp.wc_supports or ())
    _sevira_on_bb = bool(bp.use_bloodied_blade and "Sevira's Devotion" in set(bp.bb_supports or ()))
    _sevira_on_ss = bool(bp.use_sand_scour and "Sevira's Devotion" in set(bp.ss_supports or ()))
    _sevira_on_rd = "Sevira's Devotion" in set(bp.rd_supports or ())
    _sevira_on_ev = bool(
        (bp.clear_skill_mode or "").strip().lower() == "eviscerate"
        and "Sevira's Devotion" in set(bp.eviscerate_supports or ())
    )
    _sevira_on_is = bool(
        (bp.clear_skill_mode or "").strip().lower() == "infernal_step"
        and "Sevira's Devotion" in set(bp.infernal_step_supports or ())
    )
    _clr_mode_sevira = (bp.clear_skill_mode or "cyclone").strip().lower()
    _sevira_on_boss = bool(_sevira_on_cyc or _sevira_on_wc or _sevira_on_bb or _sevira_on_ss)
    _sevira_on_clear = bool(
        (_sevira_on_cyc and _clr_mode_sevira == "cyclone")
        or (_sevira_on_bb and _clr_mode_sevira == "cyclone" and eff_map_stance == "blood")
        or (_sevira_on_ss and _clr_mode_sevira == "cyclone" and eff_map_stance == "sand")
        or _sevira_on_rd
        or _sevira_on_ev
        or _sevira_on_is
    )
    _has_sevira_sustain = bool(_sevira_on_boss or _sevira_on_clear)
    _sevira_cd_s = 4.0 if _sevira_on_boss else 0.0
    _sevira_trig_evts = frozenset(
        [
            *(() if not _sevira_on_cyc else ("cyc_hit", "cyc_wave")),
            *(() if not _sevira_on_wc else ("wc_strike", "wc_sand_emp", "wc_sand_un")),
            *(() if not _sevira_on_bb else ("bb_hit", "bb_expl")),
            *(() if not _sevira_on_ss else ("ss_hit", "ss_disk")),
        ]
    )
    _sevira_avg_drain_s = (0.25 * max_life / 4.0) if _has_sevira_sustain else 0.0
    inst_leech_frac = 1.0 if has_vaal_pact else min(1.0, max(0.0, jwl_extra.get("instant_leech_pct", 0.0) / 100.0))
    life_rec_rate_m_ws2 = 1.0 + (tst["inc_life_recovery_rate"] + gg.get("inc_life_recovery_rate", 0.0)) / 100.0
    life_rec_rate_m_ws1 = (
        1.0
        + (
            (tst_ws1["inc_life_recovery_rate"] if use_ws1_ruin else tst["inc_life_recovery_rate"])
            + gg.get("inc_life_recovery_rate", 0.0)
        )
        / 100.0
    )
    life_flask_rec_rate_m = (
        1.0 + (tst["inc_flask_life_recovery_rate"] + gg.get("inc_flask_life_recovery_rate", 0.0)) / 100.0
    ) * life_rec_rate_m_ws2
    life_on_hit_flat = float(gg.get("life_on_hit", 0.0) + tst.get("life_on_hit", 0.0))
    mana_on_hit_flat = float(gg.get("mana_on_hit", 0.0) + tst.get("mana_on_hit", 0.0))
    vit_regen_pct = 0.0 if has_vaal_pact else (2.0 if use_vitality else (1.0 if use_vitality1 else 0.0))
    item_life_degen_s = max_life * (gg.get("life_degen_pct", 0.0) / 100.0)
    berserk_drain_s = berserk_drain_s + item_life_degen_s
    sustain_detail: dict[str, object] = {}

    def _life_leech_prof(prof: dict) -> dict:
        """Use per-hand weighted / Phys+Cold / Vampirism eligible hit damage for Life Leech (`Agnar.txt:70-75`, mixed DW, Vampirism)."""
        if (cold_leech_enabled or has_mixed_dw_ll or wc_has_vampirism) and prof.get("_ev_leech_life"):
            return {**prof, "_ev_leech_phys": prof["_ev_leech_life"]}
        return prof

    def _mana_leech_prof(prof: dict) -> dict:
        """Use per-hand weighted eligible hit damage for Mana Leech when dual-wielding mixed leech weapons."""
        if has_mixed_dw_ml and prof.get("_ev_leech_mana"):
            return {**prof, "_ev_leech_phys": prof["_ev_leech_mana"]}
        return prof

    if _ws1_clear_probe:
        base_ll_pct = gg.get("phys_life_leech", 0.0)
        eff_base_ll = base_ll_pct if base_ll_pct > 0.0 else (1.0 if wc_has_vampirism else 0.0)
        leech_pct = eff_base_ll * (1.30 if (eff_vaal_artefacts and base_ll_pct > 0.0) else 1.0)
        max_mana = raw_max_mana
        mana_flask_rec_inc = float(tst.get("flask_mana_rec_inc", 0.0))
        mom_rec_m = (0.50 if "Mind Over Matter" in active_keystones else 1.0) * (
            (1.0 + float(tst.get("mreg_used_mflask_8s", 0.0)) / 100.0) if recent_mana_flask else 1.0
        )
        eff_mana_regen_inc = tst["mana_regen_pct"] + gg.get("mana_regen_pct", 0.0) + (30.0 if use_clarity1 else 0.0)
        base_m_regen = 0.04 * max_mana * max(0.1, 1.0 + eff_mana_regen_inc / 100.0) * mom_rec_m
        lav_base = 27.75 if bp.use_laviangas else 0.0
        lav_eff_s = (
            SC.compute_laviangas_spirits_rate(
                lav_base,
                flask_recovery_inc_pct=mana_flask_rec_inc,
                mana_regen_inc_pct=eff_mana_regen_inc,
                recovery_rate_mult=mom_rec_m,
            )
            if lav_base > 0.0
            else 0.0
        )
        m_leech_pct = gg.get("phys_mana_leech", 0.0)
        m_leech_amt_m = 1.0 + (tst.get("inc_mana_leeched", 0.0) + jwl_extra.get("inc_mana_leeched", 0.0)) / 100.0
        recovery_s = 1e6
        life_recovery_s = 1e6
        rs = {"min_pct_exact": 100.0, "t_min_pool": 0.0, "peak_inst_leech_s": 0.0}
        rs_std = dict(rs)
        rs_life_split = dict(rs)
        reg_s_ws2 = 0.0
        l_regen_s = 0.0
        sustain_detail = {"sustain_ok": True}
        sustain_type = "ws1_clear_probe"
    elif has_blood_magic:
        flat_reg_gear = gg.get("life_regen_flat", 0.0) + tst.get("life_regen_flat", 0.0)
        regen_pct_ws2 = vit_regen_pct + tst["life_regen_pct"]
        regen_pct_ws1 = vit_regen_pct + (tst_ws1["life_regen_pct"] if use_ws1_ruin else tst["life_regen_pct"])
        # Combine flat + percent Life regen BEFORE regen-rate scaling AND recovery-rate scaling!
        # Cultivated Soul Tether (`Life Regeneration is applied to Energy Shield instead`) diverts Life regen out of Life sustain!
        reg_s_ws2 = (
            0.0
            if life_regen_to_es
            else (
                (flat_reg_gear + max_life * (regen_pct_ws2 / 100.0))
                * (1.0 + tst["inc_life_regen_rate"] / 100.0)
                * life_rec_rate_m_ws2
            )
        )
        reg_s_ws1 = (
            0.0
            if life_regen_to_es
            else (
                (flat_reg_gear + max_life * (regen_pct_ws1 / 100.0))
                * (1.0 + (tst_ws1["inc_life_regen_rate"] if use_ws1_ruin else tst["inc_life_regen_rate"]) / 100.0)
                * life_rec_rate_m_ws1
            )
        )
        # Vaal Artefacts (`1718`): Life Leech recovers based on Fire damage as well as Physical damage (NO fake +5% rate!)
        # Because Fire hit share adds ~35-55% extra leechable damage on top of Phys (capped at 40k/hit), model honestly
        # via effective leech-eligible scaling rather than fabricating free leech% when phys_life_leech == 0!
        base_ll_pct = gg.get("phys_life_leech", 0.0)
        leech_pct = base_ll_pct * (1.30 if eff_vaal_artefacts else 1.0)
        boss_leech_pct = leech_pct if base_ll_pct > 0.0 else (1.0 if wc_has_vampirism else 0.0)
        # Pass leech_inc_mult WITHOUT Hale Heart; pass recovery_rate_mult separately so instant leech is NOT multiplied!
        leech_amount_mult = (
            1.0 + (tst["inc_life_leeched"] + asc_small["inc_life_leeched"] + gg.get("inc_life_leeched", 0.0)) / 100.0
        )
        rs = run_wc_resource_sim(
            _life_leech_prof(exp_res),
            max_life,
            reg_s_ws1,
            reg_s_ws2,
            berserk_drain_s,
            boss_leech_pct,
            leech_amount_mult,
            use_ws1_ruin=use_ws1_ruin,
            is_maa_early_real=is_maa_early_real,
            cyc_spin_mps=cyc_spin_mps,
            instant_leech_frac=inst_leech_frac,
            recovery_rate_mult=life_rec_rate_m_ws2,
            on_hit_flat=life_on_hit_flat,
            drain_trace=exp_res["_drain_trace"],
            sevira_blood_nova_cd_s=_sevira_cd_s,
            sevira_trigger_events=_sevira_trig_evts,
        )
        rs_std = run_wc_resource_sim(
            _life_leech_prof(std_res),
            max_life,
            reg_s_ws1,
            reg_s_ws2,
            berserk_drain_s,
            boss_leech_pct,
            leech_amount_mult,
            use_ws1_ruin=use_ws1_ruin,
            is_maa_early_real=is_maa_early_real,
            cyc_spin_mps=cyc_spin_mps,
            instant_leech_frac=inst_leech_frac,
            recovery_rate_mult=life_rec_rate_m_ws2,
            on_hit_flat=life_on_hit_flat,
            drain_trace=std_res["_drain_trace"],
            sevira_blood_nova_cd_s=_sevira_cd_s,
            sevira_trigger_events=_sevira_trig_evts,
        )
        recovery_s = rs["avg_regen_s"] + rs["peak_inst_leech_s"] + rs["avg_on_hit_s"]
        life_recovery_s = rs["avg_eff_regen_s"] + rs["avg_eff_leech_s"] + rs["avg_on_hit_s"]
        exp_res["cost_per_s"] = rs["realized_cost_s"]
        std_res["cost_per_s"] = rs_std["realized_cost_s"]
        # Evaluate sustain gate on UNROUNDED floats!
        sustain_ok_bm = (
            rs["min_pct_exact"] >= 60.0
            and rs["end_pct_exact"] >= 85.0
            and rs["oom_events"] == 0
            and rs_std["min_pct_exact"] >= 60.0
            and rs_std["end_pct_exact"] >= 85.0
            and rs_std["oom_events"] == 0
        )
        sustain_detail = {
            "min_life_pct": rs["min_pct"],
            "min_life_pct_exact": rs["min_pct_exact"],
            "std_min_life_pct": rs_std["min_pct"],
            "end_life_pct": rs["end_pct"],
            "end_life_pct_exact": rs["end_pct_exact"],
            "std_end_life_pct": rs_std["end_pct"],
            "avg_regen_s": rs["avg_regen_s"],
            "avg_eff_leech_s": rs["avg_eff_leech_s"],
            "avg_instant_leech_s": rs["avg_instant_leech_s"],
            "avg_on_hit_s": rs["avg_on_hit_s"],
            "peak_instance_leech_s": rs["peak_inst_leech_s"],
            "life_recovery_rate_mult": round(life_rec_rate_m_ws2, 4),
            "realized_cost_s": rs["realized_cost_s"],
            "icry_casts_48cyc": rs["icry_casts"],
            "smark_casts_48cyc": rs["smark_casts"],
            "p_blood_avg_0deflect": rs["p_blood_avg"],
            "p_sand_avg_0deflect": rs["p_sand_avg"],
            "zero_entry_p_blood_avg": rs["zero_entry_p_blood_avg"],
            "zero_entry_p_sand_avg": rs["zero_entry_p_sand_avg"],
            "sb_mark_consumed_48cyc": rs["sb_mark_stolen"],
            "wc_mark_landed_48cyc": rs["wc_mark_landed"],
            "tot_mark_consumed_48cyc": rs["tot_mark_consumed"],
            "first_sb_t": rs["first_sb_t"],
            "sb_casts": rs["sb_casts"],
            "avg_sb_dur_s": rs["avg_sb_dur_s"],
            "wb_uptime_steady": rs["wb_uptime_steady"],
            "wb_uptime_ttk": rs["wb_uptime_ttk"],
            "fp_residual": rs["fp_residual"],
            "sandstorm_ticks": 8,
            "sandblast_tick_s": 0.15,
            "soul_tether_active": soul_tether_active,
            "es_recovery_rate_mult": round(es_rec_rate_m, 4),
            "es_degen_s": round(max_es * (es_degen_pct / 100.0), 2),
            "soul_tether_es_recovery_s": round(
                (
                    (
                        max(
                            0.0,
                            float(rs["avg_eff_leech_s"])
                            + float(rs["avg_instant_leech_s"])
                            - (float(rs["realized_cost_s"]) + berserk_drain_s),
                        )
                        if soul_tether_active
                        else 0.0
                    )
                    + (
                        (flat_reg_gear + max_life * (regen_pct_ws2 / 100.0))
                        * (1.0 + tst["inc_life_regen_rate"] / 100.0)
                        if life_regen_to_es
                        else 0.0
                    )
                )
                * es_rec_rate_m
                - max_es * (es_degen_pct / 100.0),
                2,
            )
            if (soul_tether_active or life_regen_to_es or es_degen_pct > 0.0)
            else 0.0,
            "sustain_ok": sustain_ok_bm,
        }
        sustain_type = (
            "Blood Magic (48-cycle PoE2 1.0 93.16% Lv82 leech res, incl. Berserk drain)"
            if use_berserk
            else "Blood Magic (48-cycle PoE2 1.0 93.16% Lv82 leech res)"
        )
    else:
        max_mana = raw_max_mana
        mana_flask_rec_inc = float(tst.get("flask_mana_rec_inc", 0.0))
        mom_rec_m = (0.50 if "Mind Over Matter" in active_keystones else 1.0) * (
            (1.0 + float(tst.get("mreg_used_mflask_8s", 0.0)) / 100.0) if recent_mana_flask else 1.0
        )
        moving_up = float(exp_res["_moving_uptime_frac"])
        # Heart of the Well `mana_regen_moving` strictly gated on real movement uptime! Clarity I adds +30% Mana Regen!
        eff_mana_regen_inc = (
            tst["mana_regen_pct"]
            + gg.get("mana_regen_pct", 0.0)
            + jwl_extra.get("mana_regen_moving", 0.0) * moving_up
            + (30.0 if use_clarity1 else 0.0)
        )
        base_m_regen = 0.04 * max_mana * max(0.1, 1.0 + eff_mana_regen_inc / 100.0) * mom_rec_m
        # Lavianga's Spirits 75% median roll (27.75/s base via `core.sustain_combat.compute_laviangas_spirits_rate`)
        lav_base = 27.75 if bp.use_laviangas else 0.0
        lav_eff_s = (
            SC.compute_laviangas_spirits_rate(
                lav_base,
                flask_recovery_inc_pct=mana_flask_rec_inc,
                mana_regen_inc_pct=eff_mana_regen_inc,
                recovery_rate_mult=mom_rec_m,
            )
            if lav_base > 0.0
            else 0.0
        )
        m_leech_pct = gg.get("phys_mana_leech", 0.0)
        m_leech_amt_m = 1.0 + (tst.get("inc_mana_leeched", 0.0) + jwl_extra.get("inc_mana_leeched", 0.0)) / 100.0
        # P1-2: `all_events` already carries exact post-split Mana costs (`wc_mana_cost`, etc.), so cost_scale=1.0!
        rs_m = run_wc_resource_sim(
            _mana_leech_prof(exp_res),
            max_mana,
            base_m_regen,
            base_m_regen,
            0.0,
            m_leech_pct,
            m_leech_amt_m,
            use_ws1_ruin=use_ws1_ruin,
            is_maa_early_real=is_maa_early_real,
            cyc_spin_mps=cyc_spin_mps,
            instant_leech_frac=inst_leech_frac,
            recovery_rate_mult=mom_rec_m,
            on_hit_flat=mana_on_hit_flat,
            laviangas_base_mps=lav_base,
            flask_recovery_inc_pct=mana_flask_rec_inc,
            mana_regen_inc_pct=eff_mana_regen_inc,
            cost_scale=1.0,
        )
        rs_m_std = run_wc_resource_sim(
            _mana_leech_prof(std_res),
            max_mana,
            base_m_regen,
            base_m_regen,
            0.0,
            m_leech_pct,
            m_leech_amt_m,
            use_ws1_ruin=use_ws1_ruin,
            is_maa_early_real=is_maa_early_real,
            cyc_spin_mps=cyc_spin_mps,
            instant_leech_frac=inst_leech_frac,
            recovery_rate_mult=mom_rec_m,
            on_hit_flat=mana_on_hit_flat,
            laviangas_base_mps=lav_base,
            flask_recovery_inc_pct=mana_flask_rec_inc,
            mana_regen_inc_pct=eff_mana_regen_inc,
            cost_scale=1.0,
        )
        if (
            chakra_as_enabled
            and (chakra_as_ws2 > 0.0 or chakra_as_ws1 > 0.0)
            and min(float(rs_m["min_pct_exact"]), float(rs_m_std["min_pct_exact"])) <= 35.0
        ):
            # Conservative Low-Mana gate: if the boss trace dips to <=35% Mana, revoke Chakra of Thought AS and re-eval.
            return simulate_v3_build_tier(
                bp,
                tier,
                fixed_jewel_sockets=fixed_jewel_sockets,
                fixed_alloc_nodes=alloc_nodes,
                travel_allocs_override={**ws1_travel_allocs, **travel_allocs},
                ws2_nodes_override=ws2_nodes_override,
                ws1_nodes_override=ws1_nodes_override,
                items_override=items_override,
                jewel_loadout=jewel_loadout,
                disconnected_nodes=disconnected_nodes,
                amulet_anoint=amulet_anoint,
                enforce_price_cap=enforce_price_cap,
                enforce_roll_policy=enforce_roll_policy,
                _allow_disconnected_probe=_allow_disconnected_probe,
                tree_opt_rounds=tree_opt_rounds,
                rageforged_no_skip=rageforged_no_skip,
                hourglass_post_expiry_cd=hourglass_post_expiry_cd,
                include_stress_replay=include_stress_replay,
                impale_max_states=impale_max_states,
                _disable_chakra_as=True,
            )
        wc_4sup_cost = exp_res["_wc_cost"] / 1.20
        ev_4sup = [(t, k, (wc_4sup_cost if k == "cost_wc" else v), w, c) for (t, k, v, w, c) in exp_res["_all_events"]]
        prof_4sup = dict(
            exp_res,
            _all_events=ev_4sup,
            _ev_leech_phys=None,
            _wc_st_emp=exp_res["_wc_st_emp_noheft"],
            _wc_st_un=exp_res["_wc_st_un_noheft"],
            _wc_sn_emp=exp_res["_wc_sn_emp_noheft"],
            _wc_sn_un=exp_res["_wc_sn_un_noheft"],
        )
        rs_m_4sup = run_wc_resource_sim(
            prof_4sup,
            max_mana,
            base_m_regen,
            base_m_regen,
            0.0,
            m_leech_pct,
            m_leech_amt_m,
            use_ws1_ruin=use_ws1_ruin,
            is_maa_early_real=is_maa_early_real,
            cyc_spin_mps=cyc_spin_mps,
            instant_leech_frac=inst_leech_frac,
            recovery_rate_mult=mom_rec_m,
            on_hit_flat=mana_on_hit_flat,
            laviangas_base_mps=lav_base,
            flask_recovery_inc_pct=mana_flask_rec_inc,
            mana_regen_inc_pct=eff_mana_regen_inc,
            cost_scale=1.0,
        )
        tr_w = exp_res["_tr_worst_bb"]
        prof_w = dict(
            exp_res,
            _all_events=tr_w["all_events"],
            _ev_buff_mults=tr_w["ev_buff_mults"],
            _ev_hc_mults=tr_w["ev_hc_mults"],
            _ev_hit_probs=tr_w["ev_hit_probs"],
            _ev_emp_probs=None,
            _ev_leech_phys=None,
            _cycle_records=tr_w["cycle_records"],
            _tot_sched_t=tr_w["tot_t"],
        )
        rs_m_worst = run_wc_resource_sim(
            prof_w,
            max_mana,
            base_m_regen,
            base_m_regen,
            0.0,
            m_leech_pct,
            m_leech_amt_m,
            use_ws1_ruin=use_ws1_ruin,
            is_maa_early_real=is_maa_early_real,
            cyc_spin_mps=cyc_spin_mps,
            instant_leech_frac=inst_leech_frac,
            recovery_rate_mult=mom_rec_m,
            on_hit_flat=mana_on_hit_flat,
            laviangas_base_mps=lav_base,
            flask_recovery_inc_pct=mana_flask_rec_inc,
            mana_regen_inc_pct=eff_mana_regen_inc,
            cost_scale=1.0,
        )

        # Separate Life sustain ledger (P1-2: exact post-split Life costs via `event_cost_override`!)
        flat_reg_l = gg.get("life_regen_flat", 0.0) + tst.get("life_regen_flat", 0.0)
        l_regen_s = (
            0.0
            if life_regen_to_es
            else (
                (flat_reg_l + max_life * ((vit_regen_pct + tst["life_regen_pct"]) / 100.0))
                * (1.0 + tst["inc_life_regen_rate"] / 100.0)
                * life_rec_rate_m_ws2
            )
        )
        l_leech_pct = gg.get("phys_life_leech", 0.0) * (1.30 if eff_vaal_artefacts else 1.0)
        l_leech_amt_m = (
            1.0 + (tst["inc_life_leeched"] + asc_small["inc_life_leeched"] + gg.get("inc_life_leeched", 0.0)) / 100.0
        )
        ev_life_costs_exp = exp_res.get("_ev_life_costs") or None
        rs_life_split = run_wc_resource_sim(
            _life_leech_prof(exp_res),
            max_life,
            l_regen_s,
            l_regen_s,
            berserk_drain_s,
            l_leech_pct,
            l_leech_amt_m,
            use_ws1_ruin=use_ws1_ruin,
            is_maa_early_real=is_maa_early_real,
            cyc_spin_mps=cyc_spin_mps,
            instant_leech_frac=inst_leech_frac,
            recovery_rate_mult=life_rec_rate_m_ws2,
            on_hit_flat=life_on_hit_flat,
            cost_scale=0.0 if ev_life_costs_exp is None else 1.0,
            drain_trace=exp_res["_drain_trace"],
            event_cost_override=ev_life_costs_exp,
            sevira_blood_nova_cd_s=_sevira_cd_s,
            sevira_trigger_events=_sevira_trig_evts,
        )
        life_recovery_s = l_regen_s + rs_life_split["peak_inst_leech_s"] + rs_life_split["avg_on_hit_s"]
        recovery_s = rs_m["avg_eff_regen_s"] + rs_m["avg_eff_leech_s"]
        exp_res["cost_per_s"] = rs_m["realized_cost_s"]
        std_res["cost_per_s"] = rs_m_std["realized_cost_s"]
        has_non_bm_life_spend = (
            mana_to_life_split_frac > 1e-9
            or uses_atalui
            or sb_uses_atalui
            or use_berserk
            or wc_has_silas
            or _has_sevira_sustain
        )
        sustain_ok_mana = (
            rs_m["oom_events"] == 0
            and rs_m["min_pct_exact"] >= 10.0
            and rs_m["end_pct_exact"] >= 20.0
            and rs_m_std["oom_events"] == 0
            and rs_m_std["min_pct_exact"] >= 10.0
            and rs_m_std["end_pct_exact"] >= 20.0
            and rs_m_4sup["oom_events"] == 0
            and rs_m_worst["oom_events"] == 0
            and (
                (not has_non_bm_life_spend)
                or (rs_life_split["oom_events"] == 0 and rs_life_split["min_pct_exact"] >= 60.0)
            )
        )
        sustain_detail = {
            "max_mana": round(max_mana, 1),
            "wc_cost": round(exp_res["_wc_cost"], 1),
            "wc_life_cost": round(exp_res["_wc_life_cost"], 1),
            "wc_4sup_starter_cost": round(wc_4sup_cost, 1),
            "opener_combo_mana": round(exp_res["_wc_cost"] + exp_res["_icry_full_cost"] + exp_res["_smark_cost"], 1),
            "price_of_freedom_life_split_frac": round(mana_to_life_split_frac, 4),
            "life_split_min_pct": rs_life_split["min_pct"],
            "life_split_cost_s": rs_life_split["realized_cost_s"],
            "base_m_regen_s": round(base_m_regen, 1),
            "laviangas_eff_s": round(lav_eff_s, 1),
            "moving_uptime_frac": round(moving_up, 4),
            "avg_eff_m_regen_s": rs_m["avg_eff_regen_s"],
            "avg_eff_m_leech_s": rs_m["avg_eff_leech_s"],
            "peak_inst_m_leech_s": rs_m["peak_inst_leech_s"],
            "realized_cost_s": rs_m["realized_cost_s"],
            "icry_casts_48cyc": rs_m["icry_casts"],
            "smark_casts_48cyc": rs_m["smark_casts"],
            "p_blood_avg_0deflect": rs_m["p_blood_avg"],
            "p_sand_avg_0deflect": rs_m["p_sand_avg"],
            "zero_entry_p_blood_avg": rs_m["zero_entry_p_blood_avg"],
            "zero_entry_p_sand_avg": rs_m["zero_entry_p_sand_avg"],
            "sb_mark_consumed_48cyc": rs_m["sb_mark_stolen"],
            "wc_mark_landed_48cyc": rs_m["wc_mark_landed"],
            "tot_mark_consumed_48cyc": rs_m["tot_mark_consumed"],
            "min_mana_pct": rs_m["min_pct"],
            "min_mana_pct_exact": rs_m["min_pct_exact"],
            "std_min_mana_pct": rs_m_std["min_pct"],
            "end_mana_pct": rs_m["end_pct"],
            "end_mana_pct_exact": rs_m["end_pct_exact"],
            "std_end_mana_pct": rs_m_std["end_pct"],
            "oom_events": rs_m["oom_events"],
            "std_oom_events": rs_m_std["oom_events"],
            "worst_case_all48_bb_min_mana_pct": rs_m_worst["min_pct"],
            "worst_case_all48_bb_oom_events": rs_m_worst["oom_events"],
            "starter_4sup_min_mana_pct": rs_m_4sup["min_pct"],
            "starter_4sup_oom_events": rs_m_4sup["oom_events"],
            "first_sb_t": rs_m["first_sb_t"],
            "sb_casts": rs_m["sb_casts"],
            "avg_sb_dur_s": rs_m["avg_sb_dur_s"],
            "wb_uptime_steady": rs_m["wb_uptime_steady"],
            "wb_uptime_ttk": rs_m["wb_uptime_ttk"],
            "fp_residual": rs_m["fp_residual"],
            "sandstorm_ticks": 8,
            "sandblast_tick_s": 0.15,
            "flask_m_s": round(lav_eff_s, 1),
            "soul_tether_active": soul_tether_active,
            "es_recovery_rate_mult": round(es_rec_rate_m, 4),
            "es_degen_s": round(max_es * (es_degen_pct / 100.0), 2),
            "soul_tether_es_recovery_s": round(
                (
                    (
                        max(0.0, float(rs_life_split["peak_inst_leech_s"]) - berserk_drain_s)
                        if soul_tether_active
                        else 0.0
                    )
                    + (
                        (flat_reg_l + max_life * ((vit_regen_pct + tst["life_regen_pct"]) / 100.0))
                        * (1.0 + tst["inc_life_regen_rate"] / 100.0)
                        if life_regen_to_es
                        else 0.0
                    )
                )
                * es_rec_rate_m
                - max_es * (es_degen_pct / 100.0),
                2,
            )
            if (soul_tether_active or life_regen_to_es or es_degen_pct > 0.0)
            else 0.0,
            "sustain_ok": sustain_ok_mana,
        }
        sustain_type = "Early Zero-Flask Mana (48-cycle PoE2 1.0 93.16% Lv82 leech res + Base Regen)"

    # Separate analytical PoB2 v0.26.0 Pinnacle default TotalEHP estimator (for fast beam search only; live export
    # proof ALWAYS requires raw headless PoB2 measurement!) and combat defense stress diagnostics.
    deflect_eff_pct = max(0.0, min(100.0, 40.0 + float(gg.get("deflection_dmg_prevented_pct", 0.0))))
    ptaf_pct_val = float(gg.get("phys_taken_as_fire", 0.0))
    ptal_pct_val = float(gg.get("phys_taken_as_light", 0.0))
    pdr_pct_val = float(gg.get("phys_dr_pct", 0.0))
    ar_ele_eff_total = float(def_sum.armour_applies_to_ele_pct)
    pob_total_ehp_est = estimate_pob_total_ehp(
        life=max_life,
        es=static_es_for_hits,
        armour=armour,
        evade_chance_pct=def_sum.evade_chance * 100.0,
        deflect_chance_pct=def_sum.deflect_chance * 100.0,
        fire_res_pct=net_fire,
        cold_res_pct=net_cold,
        light_res_pct=net_light,
        chaos_res_pct=net_chaos,
        phys_taken_as_fire_pct=ptaf_pct_val,
        phys_taken_as_light_pct=ptal_pct_val,
        armour_applies_to_ele_pct=ar_ele_eff_total,
        flat_phys_dr_pct=pdr_pct_val,
        deflect_effect_pct=deflect_eff_pct,
        chaos_inoculation=("Chaos Inoculation" in active_keystones),
    ) * (1.0 / max(0.5, 1.0 - boar_dr_pct / 100.0))

    # Honest combat-active defense summary (SEPARATE from `pob_total_ehp_est` so headless PoB2 v0.26.0 alignment holds!)
    # - Karui Artefacts (`49874`, `tree-1.0.0.json`): Mana Flask -> Guard equal to 100% of recovery amount for 4s.
    #   Lavianga's Spirits (`Laviangas_Spirits.txt:40-63`, `core/item_model.py:1461`): 185 * (1-0.75) * 1.20 = 55.5 Mana.
    _mflask_rec_inc = float(tst.get("flask_mana_rec_inc", 0.0))
    karui_mana_flask_guard = (
        55.5 * (1.0 + _mflask_rec_inc / 100.0) if (eff_karui_artefacts and recent_mana_flask) else 0.0
    )
    kalguuran_guard = (125.0 * knight_banner_uptime) if knight_standard == "kalguuran" else 0.0
    _max_block = min(90.0, 75.0 + float(gg.get("max_block_pct", 0.0)))
    block_chance_pct = min(
        _max_block,
        float(agg.get("shield_block", 0.0))
        * (1.0 + (float(tst.get("inc_block", 0.0)) + asc_small.get("inc_block", 0.0)) / 100.0),
    )
    # Righteous Bastion (`60095`, `tree-1.0.0.json`): Guard for 4s equal to 25% of Damage Blocked (4,246 Pinnacle ref hit).
    righteous_bastion_guard = (
        0.25 * 4246.0 * (block_chance_pct / 100.0) if (knight_has_bastion and block_chance_pct > 0.0) else 0.0
    )
    guard_pool = karui_mana_flask_guard + kalguuran_guard + righteous_bastion_guard

    # Defensive Styles -> Abundance (`14514`, `tree-1.0.0.json`): Life Leech can Overflow max Life, 80% less while on Full Life.
    # Priority-1 `Keywords.txt:72104`: Overflow recovery caps at 1.5x maximum (+0.50 * max_life), NOT 2.0x!
    # Strictly 0.0 when not leeching or under Chaos Inoculation.
    abundance_max_overflow_cap = (
        0.50 * max_life if (eff_abundance and "Chaos Inoculation" not in active_keystones) else 0.0
    )
    _obs_ll_pct = float(gg.get("phys_life_leech", 0.0))
    if eff_abundance and _obs_ll_pct > 0.0 and "Chaos Inoculation" not in active_keystones:
        if has_blood_magic:
            _raw_ll_s = max(float(rs.get("avg_eff_leech_s", 0.0)), float(rs.get("peak_inst_leech_s", 0.0)))
            _ll_drain_s = float(berserk_drain_s) + float(rs.get("realized_cost_s", 0.0))
        else:
            _raw_ll_s = max(
                float(rs_life_split.get("avg_eff_leech_s", 0.0)), float(rs_life_split.get("peak_inst_leech_s", 0.0))
            )
            _ll_drain_s = float(berserk_drain_s)
        _full_life_ll_s = 0.20 * _raw_ll_s
        abundance_overflow_life = min(abundance_max_overflow_cap, max(0.0, _full_life_ll_s - _ll_drain_s))
    else:
        abundance_overflow_life = 0.0

    # Defensive Styles -> Bait and Switch (`25284`, `tree-1.0.0.json`):
    # "Deflect Hits you take if you haven't Deflected Recently; Deflecting grants a Frenzy Charge if you haven't Deflected Recently"
    # Honest periodic model: 1 guaranteed Deflect + 1 Frenzy Charge every 4.0s (25% marginal deflect uptime at 1 hit/s cadence).
    bs_deflect_uptime_pct = 25.0 if eff_bait_and_switch else 0.0
    bs_frenzy_per_s = 0.25 if eff_bait_and_switch else 0.0
    _base_defl_frac = float(def_sum.deflect_chance)
    _combat_defl_pct = (
        (_base_defl_frac + (1.0 - _base_defl_frac) * 0.25) * 100.0 if eff_bait_and_switch else _base_defl_frac * 100.0
    )

    # Knight Standards (`Bannerlord` `36189`), Dread Banner, and Wind Dancer combat bonuses
    knight_karui_ar_bonus = (
        0.40 * float(agg.get("gear_local_armour", 0.0)) * knight_banner_uptime
        if (knight_standard == "karui" and bp.use_icry)
        else 0.0
    )
    knight_maraketh_ev_bonus = (
        0.40 * float(agg.get("gear_local_evasion", 0.0)) * knight_banner_uptime
        if knight_standard == "maraketh"
        else 0.0
    )
    knight_vaal_recoup_pct = (30.0 * knight_banner_uptime) if knight_standard == "vaal" else 0.0
    # Dread Banner (`Dread_Banner.txt:26`): +4% to all Maximum Elemental Resistances — only raises effective
    # current resistance when uncapped resistance actually exceeds the base cap!
    _db_up = dread_banner_uptime if use_dread_banner else 0.0
    _combat_fire_res = net_fire + _db_up * max(0.0, min(raw_fire, min(90.0, max_fire_base + 4.0)) - net_fire)
    _combat_cold_res = net_cold + _db_up * max(0.0, min(raw_cold, min(90.0, max_cold_base + 4.0)) - net_cold)
    _combat_light_res = net_light + _db_up * max(0.0, min(raw_light, min(90.0, max_light_base + 4.0)) - net_light)
    # Wind Dancer (`Wind_Dancer.txt:21-25`): 3 max stages, +10% more EV/stage, gain 1 stage every (1.52 - 0.02*lv)s,
    # lose ALL stages when hit by an enemy. Solve 4-state continuous-time Markov chain at 1.0 incoming attack/s.
    _ev_base_combat = eff_ev + knight_maraketh_ev_bonus
    wd_avg_stages = 0.0
    if use_wind_dancer:
        _wd_lv = max(4, min(20, int(other_base_lv)))
        _wd_stage_dt = 1.52 - 0.02 * _wd_lv
        _wd_g = 1.0 / max(0.5, _wd_stage_dt)
        _wd_r_in = 1.0  # 1 incoming attack/s cadence (matches Bait and Switch)
        _wd_h = []
        for _k in range(4):
            _ev_k = _ev_base_combat * (1.0 + 0.10 * _k)
            _pev_k = min(0.95, float(M.player_evade_chance(_ev_k, mon_lv82.accuracy))) if _ev_k > 0.0 else 0.0
            _wd_h.append(_wd_r_in * (1.0 - _pev_k))
        _pi0 = 1.0
        _pi1 = _pi0 * _wd_g / (_wd_g + _wd_h[1])
        _pi2 = _pi1 * _wd_g / (_wd_g + _wd_h[2])
        _pi3 = _pi2 * _wd_g / max(1e-6, _wd_h[3])
        _pi_sum = _pi0 + _pi1 + _pi2 + _pi3
        wd_avg_stages = (_pi1 + 2.0 * _pi2 + 3.0 * _pi3) / _pi_sum
    # Defiance Banner (`Defiance_Banner.txt:26-27`): +30% more Armour & Evasion, +30% inc Movement Speed.
    _dfb_up = defiance_banner_uptime if use_defiance_banner else 0.0
    _dfb_ar_ev_m = 1.0 + 0.30 * _dfb_up
    defiance_banner_ms_bonus_pct = 30.0 * _dfb_up
    # Honourbound Valour (`Darkness.txt:108-111`, `Honourbound_Blade.txt:46-49`, node `39210`):
    # 40 max Valour, +1% more AR/EV per Valour (+40% more AR/EV at max/Honourbound).
    # Generates 4 Valour / 2s in presence of Rare/Unique (2.0/s) + 4 Valour / 10 Glory consumed (0.4 * glory_spent/s).
    # While Honourbound, Strikes consume 5 Valour (0.25s CD -> 8 Waves of Justice per 40-Valour cycle).
    honourbound_valour_avg = 0.0
    honourbound_uptime = 0.0
    honourbound_wave_dps = 0.0
    if knight_has_honourbound:
        _glory_spent_s = 0.0
        if use_war_banner and wb_dur_s > 0.0:
            _glory_spent_s += float(wb_glory_req) * _wb_up_est / wb_dur_s
        if use_dread_banner and _db_dur_s > 0.0:
            _glory_spent_s += 100.0 * dread_banner_uptime / _db_dur_s
        if use_defiance_banner and _dfb_dur_s > 0.0:
            _glory_spent_s += 100.0 * defiance_banner_uptime / _dfb_dur_s
        _valour_rate_s = 2.0 + 0.40 * _glory_spent_s
        _valour_ramp_s = 40.0 / max(0.1, _valour_rate_s)
        _mc_hb = exp_res.get("_manual_counts") or {}
        _tot_t_hb = max(0.01, float(_mc_hb.get("timeline_s") or exp_res.get("_tot_sched_t") or 60.0))
        _wc_casts_hb = float(_mc_hb.get("wc_casts", 0))
        _strike_rate_s = max(0.0, _wc_casts_hb / _tot_t_hb)
        if _strike_rate_s > 1e-6:
            _wave_dt = max(0.25, 1.0 / _strike_rate_s)
            _spend_s = 8.0 * _wave_dt
            _cyc_hb_s = _valour_ramp_s + _spend_s
            honourbound_uptime = _spend_s / _cyc_hb_s
            honourbound_valour_avg = (20.0 * _valour_ramp_s + 40.0 * _spend_s) / _cyc_hb_s
            _hb_lv = max(1, min(20, int(other_base_lv)))
            _hb_ad_m = HONOURBOUND_BLADE_PCT[_hb_lv] / 100.0
            _hb_raw_hit = max(
                0.0,
                base_p_hit
                * _hb_ad_m
                * (
                    1.0
                    + (tst["inc_phys"] + tst["inc_melee"] + tst["inc_attack"] + tst.get("inc_area_dmg", 0.0)) / 100.0
                )
                * crit_mult,
            )
            _hb_ar_dr = (mon_lv82.armour / (mon_lv82.armour + 10.0 * _hb_raw_hit)) if _hb_raw_hit > 0.0 else 0.0
            honourbound_wave_dps = (8.0 * _hb_raw_hit * (1.0 - min(0.90, _hb_ar_dr)) * hit_chance) / _cyc_hb_s
        else:
            # No Strikes consume Valour: reaches max 40 Valour and stays at 40 (counts as max Valour while Honourbound).
            honourbound_uptime = 1.0
            honourbound_valour_avg = 40.0
    _valour_ar_ev_m = 1.0 + 0.01 * honourbound_valour_avg
    # Knight Oathsworn (`14460`): 20s random non-damaging Shrine buff on becoming Honourbound
    # (conservative expected avg across Acceleration/Impenetrable/Replenishing/Gloom: +15% AR/EV & +10% MS * uptime).
    knight_has_oathsworn = bool(is_knight and ("14460" in asc_set_init))
    oathsworn_shrine_ar_ev_m = (1.0 + 0.15 * honourbound_uptime) if knight_has_oathsworn else 1.0
    oathsworn_shrine_ms_pct = (10.0 * honourbound_uptime) if knight_has_oathsworn else 0.0
    # MAA Defensive Styles -> Restraint (`60964`, `TreeData/1_0/tree.lua`):
    # Prevent 0.5% of Hit Life Loss per Rage (up to 50%) over 4s (conservative 65% effective survival value since staggered loss ticks over 4s).
    _avg_rage_restraint = float(exp_res.get("avg_rage", max_rage * 0.5)) if max_rage > 0 else 0.0
    restraint_stagger_pct = min(50.0, 0.5 * _avg_rage_restraint) if eff_restraint else 0.0
    _restraint_ehp_m = 1.0 / max(0.50, 1.0 - 0.65 * (restraint_stagger_pct / 100.0)) if eff_restraint else 1.0
    _combat_ev_raw = (
        _ev_base_combat * (1.0 + 0.10 * wd_avg_stages) * _dfb_ar_ev_m * _valour_ar_ev_m * oathsworn_shrine_ar_ev_m
    )
    _combat_ev_pct = (
        min(95.0, float(M.player_evade_chance(_combat_ev_raw, mon_lv82.accuracy)) * 100.0)
        if _combat_ev_raw > 0.0
        else 0.0
    )
    _combat_ar_raw = (armour + knight_karui_ar_bonus) * _dfb_ar_ev_m * _valour_ar_ev_m * oathsworn_shrine_ar_ev_m
    _combat_ehp_base = estimate_pob_total_ehp(
        life=max_life + guard_pool + abundance_overflow_life,
        es=static_es_for_hits,
        armour=_combat_ar_raw,
        evade_chance_pct=_combat_ev_pct,
        deflect_chance_pct=_combat_defl_pct,
        fire_res_pct=_combat_fire_res,
        cold_res_pct=_combat_cold_res,
        light_res_pct=_combat_light_res,
        chaos_res_pct=net_chaos,
        phys_taken_as_fire_pct=ptaf_pct_val,
        phys_taken_as_light_pct=ptal_pct_val,
        armour_applies_to_ele_pct=ar_ele_eff_total,
        flat_phys_dr_pct=pdr_pct_val,
        deflect_effect_pct=deflect_eff_pct,
        chaos_inoculation=("Chaos Inoculation" in active_keystones),
    ) * (1.0 / max(0.5, 1.0 - boar_dr_pct / 100.0))
    _block_ehp_m = 1.0 / max(0.10, 1.0 - block_chance_pct / 100.0)
    _crusade_dr_m = (1.0 / 0.85) if (knight_has_crusade and knight_crusade_mode == "surrounded_dmg") else 1.0
    combat_ehp_est = _combat_ehp_base * _block_ehp_m * _crusade_dr_m * _restraint_ehp_m

    # Esteemed Mentor (`52006`, `Summon_Squire.txt`): 0-Spirit reviving companion.
    # Conservative model: auto-casts Warcries/Marks to free player buttons + modest 3% base companion DPS
    # scaled by `inc_companion_dmg` (small node `15395`: +15% -> 3.45%). Explicitly documented, NOT inflated.
    squire_dps_frac = (0.03 * (1.0 + asc_small.get("inc_companion_dmg", 0.0) / 100.0)) if knight_has_squire else 0.0
    squire_conservative_dps = round(float(exp_res["steady_state_dps"]) * squire_dps_frac)
    boss_icry_has_ruin_out = ws1_has_ruin if use_ws1_ruin else ws2_has_ruin

    # Diagnostic combat stress (NEVER alters original static MAA_SURVIVABILITY_FLOORS; strictly diagnostic!)
    if has_blood_magic:
        obs_min_life_pct = min(float(rs["min_pct_exact"]), float(rs_std["min_pct_exact"]))
        t_trough_use = (
            float(rs["t_min_pool"]) if rs["min_pct_exact"] <= rs_std["min_pct_exact"] else float(rs_std["t_min_pool"])
        )
        trough_prof_use = exp_res if rs["min_pct_exact"] <= rs_std["min_pct_exact"] else std_res
        idle_regen_s = float(reg_s_ws2) - float(item_life_degen_s)
        idle_net_berserk_s = float(reg_s_ws2) - float(berserk_drain_s)
    else:
        obs_min_life_pct = min(100.0, float(rs_life_split["min_pct_exact"]))
        t_trough_use = float(rs_life_split.get("t_min_pool", 0.0))
        trough_prof_use = exp_res
        idle_regen_s = float(l_regen_s) - float(item_life_degen_s)
        idle_net_berserk_s = float(l_regen_s) - float(berserk_drain_s)

    trough_life = max(1.0, max_life * (obs_min_life_pct / 100.0))
    conv_stress = {"physical": {"fire": max(0.0, min(1.0, ptaf_pct_val / 100.0))}} if ptaf_pct_val > 1e-9 else None
    dp_full_no_es = M.DefenceProfile(
        life=max_life,
        energy_shield=0.0,
        armour=armour,
        armour_applies_to_ele_pct=ar_ele_eff_total,
        armour_applies_to_chaos_pct=ar_chaos_eff,
        flat_dr={"physical": min(0.90, max(0.0, pdr_pct_val / 100.0))},
        fire_res=net_fire / 100.0,
        cold_res=net_cold / 100.0,
        lightning_res=net_light / 100.0,
        chaos_res=net_chaos / 100.0,
        chaos_inoculation=("Chaos Inoculation" in active_keystones),
    )
    dp_trough_no_es = replace(dp_full_no_es, life=trough_life)
    full_no_es_pen3_phys_mh = M.shifted_max_hit(
        "physical", dp_full_no_es, hit_conversions=conv_stress, enemy_pen_pct=3.0
    )
    trough_no_es_pen3_phys_mh = M.shifted_max_hit(
        "physical", dp_trough_no_es, hit_conversions=conv_stress, enemy_pen_pct=3.0
    )
    trough_no_es_pen3_ele_mh = min(
        M.shifted_max_hit("fire", dp_trough_no_es, enemy_pen_pct=3.0),
        M.shifted_max_hit("cold", dp_trough_no_es, enemy_pen_pct=3.0),
        M.shifted_max_hit("lightning", dp_trough_no_es, enemy_pen_pct=3.0),
    )
    trough_no_es_pen3_chaos_mh = (
        999_999_999.0
        if "Chaos Inoculation" in active_keystones
        else M.shifted_max_hit("chaos", dp_trough_no_es, enemy_pen_pct=0.0)
    )
    hit_3k = M.mitigate_shifted_hit(3000.0, "physical", dp_trough_no_es, hit_conversions=conv_stress, enemy_pen_pct=3.0)
    taken_3k = float(hit_3k.taken)
    rem_2x3k_full = max_life - 2.0 * taken_3k
    rem_2x3k_trough = trough_life - 2.0 * taken_3k
    ev_frac = float(def_sum.evade_chance)
    defl_frac = float(def_sum.deflect_chance)
    missing_prot: list[str] = ["0% Block (2H Sword)"]
    if defl_frac <= 1e-6:
        missing_prot.append("0% Deflection")
    if ev_frac <= 1e-6:
        missing_prot.append("0% Evasion")
    else:
        missing_prot.append("0% Evasion vs unavoidable AoE Slams (Acrobatics absent)")
    if has_blood_magic and obs_min_life_pct < 90.0:
        missing_prot.append(f"Blood Magic combat Life trough drops pool to {obs_min_life_pct:.2f}% ({trough_life:.0f})")
    if idle_regen_s <= 1.0:
        missing_prot.append("Near-zero passive Life Regeneration when disengaged (0 Life Flask assumed)")
    if berserk_drain_s > idle_regen_s + 1.0:
        missing_prot.append(f"Berserk net idle drain -{berserk_drain_s - idle_regen_s:.1f} Life/s while raging")
    if armour < 3500.0:
        missing_prot.append(f"Low raw Armour ({armour:.0f}) -> limited non-shifted Physical hit mitigation")

    stress_diag: dict[str, object] = {
        "observed_min_life_pct": round(obs_min_life_pct, 2),
        "trough_life": round(trough_life, 1),
        "full_life_no_es_pen3_phys_mh": round(full_no_es_pen3_phys_mh),
        "trough_no_es_pen3_phys_mh": round(trough_no_es_pen3_phys_mh),
        "trough_no_es_pen3_ele_mh": round(trough_no_es_pen3_ele_mh),
        "trough_no_es_pen3_chaos_mh": round(trough_no_es_pen3_chaos_mh),
        "taken_3k_raw_phys_pen3": round(taken_3k, 1),
        "rem_life_2x3k_no_rec_full": round(rem_2x3k_full, 1),
        "survives_2x3k_no_rec_full": bool(rem_2x3k_full > 0.0),
        "rem_life_2x3k_no_rec_trough": round(rem_2x3k_trough, 1),
        "survives_2x3k_no_rec_trough": bool(rem_2x3k_trough > 0.0),
        "idle_life_regen_s": round(idle_regen_s, 1),
        "idle_net_with_berserk_s": round(idle_net_berserk_s, 1),
        "disengaged_2x3k_trough_dt1_0s_berserk_off": round(
            min(max_life, max(0.0, trough_life - taken_3k) + max(0.0, idle_regen_s) * 1.0) - taken_3k, 1
        ),
        "disengaged_2x3k_trough_dt1_0s_berserk_on": round(
            min(max_life, max(0.0, trough_life - taken_3k) + idle_net_berserk_s * 1.0) - taken_3k, 1
        ),
        "disengaged_2x3k_trough_dt1_5s_berserk_off": round(
            min(max_life, max(0.0, trough_life - taken_3k) + max(0.0, idle_regen_s) * 1.5) - taken_3k, 1
        ),
        "prob_both_2x3k_land_evadable_pct": round(((1.0 - ev_frac) ** 2) * 100.0, 1),
        "prob_both_2x3k_land_unavoidable_aoe_pct": 100.0,
        "missing_protections": missing_prot,
    }
    if include_stress_replay:
        stress_diag["max_2hit_raw_phys_no_rec_full"] = round(
            _max_consecutive_2hits_raw_phys(max_life, dp_full_no_es, conv_stress, enemy_pen_pct=3.0)
        )
        stress_diag["max_2hit_raw_phys_no_rec_trough"] = round(
            _max_consecutive_2hits_raw_phys(trough_life, dp_trough_no_es, conv_stress, enemy_pen_pct=3.0)
        )
        # Exact chronological LeechSustainLedger replay injecting 2x3000 raw Phys landed hits at t_trough & t_trough+dt
        # using the EXACT SAME pool/leech/regen/skill-cost/Berserk ledger (ZERO double-counting leech, ZERO flasks, ZERO assumed full Rage!)
        replay_out: dict[str, object] = {}
        # Anchor at `t_trough_use + 1e-4` so the first incoming hit lands immediately AFTER the trough-causing
        # spend / Sevira Blood Nova drain at `t_trough_use`, never right before it!
        t_anchor = max(0.5, min(float(trough_prof_use["_tot_sched_t"]) - 2.0, t_trough_use + 1e-4))
        for dt_s in (1.0, 1.5):
            inc_seq = ((t_anchor, taken_3k), (t_anchor + dt_s, taken_3k))
            if has_blood_magic:
                rp_sim = run_wc_resource_sim(
                    _life_leech_prof(trough_prof_use),
                    max_life,
                    reg_s_ws1,
                    reg_s_ws2,
                    berserk_drain_s,
                    leech_pct,
                    leech_amount_mult,
                    use_ws1_ruin=use_ws1_ruin,
                    is_maa_early_real=is_maa_early_real,
                    cyc_spin_mps=cyc_spin_mps,
                    instant_leech_frac=inst_leech_frac,
                    recovery_rate_mult=life_rec_rate_m_ws2,
                    on_hit_flat=life_on_hit_flat,
                    drain_trace=trough_prof_use["_drain_trace"],
                    incoming_damage_hits=inc_seq,
                    sevira_blood_nova_cd_s=_sevira_cd_s,
                    sevira_trigger_events=_sevira_trig_evts,
                )
            else:
                rp_sim = run_wc_resource_sim(
                    _life_leech_prof(trough_prof_use),
                    max_life,
                    l_regen_s,
                    l_regen_s,
                    berserk_drain_s,
                    float(gg.get("phys_life_leech", 0.0)) * (1.30 if eff_vaal_artefacts else 1.0),
                    1.0
                    + (tst["inc_life_leeched"] + asc_small["inc_life_leeched"] + gg.get("inc_life_leeched", 0.0))
                    / 100.0,
                    use_ws1_ruin=use_ws1_ruin,
                    is_maa_early_real=is_maa_early_real,
                    cyc_spin_mps=0.0,
                    instant_leech_frac=inst_leech_frac,
                    recovery_rate_mult=life_rec_rate_m_ws2,
                    on_hit_flat=life_on_hit_flat,
                    cost_scale=mana_to_life_split_frac,
                    drain_trace=trough_prof_use["_drain_trace"],
                    incoming_damage_hits=inc_seq,
                    sevira_blood_nova_cd_s=_sevira_cd_s,
                    sevira_trigger_events=_sevira_trig_evts,
                )
            snaps = rp_sim.get("incoming_hits_snapshots") or []
            rec_between = round(float(snaps[1][1]) - max(0.0, float(snaps[0][2])), 1) if len(snaps) >= 2 else 0.0
            replay_out[f"dt_{dt_s:.1f}s"] = {
                "t_first_hit_s": round(t_anchor, 3),
                "survives": bool(rp_sim.get("incoming_hits_survived", False)),
                "min_life_after_hits": float(rp_sim.get("incoming_hits_min_life", 0.0)),
                "net_recovery_between_hits": rec_between,
                "hit_snapshots_t_pre_post": snaps,
            }
        stress_diag["active_combat_ledger_replay"] = replay_out

    # Combat Evasion (`ev_hit_recently`: Agile Succession / Afterimage / 47895).
    # Static pre-hit evasion (`def_sum`, `eff_ev`, `pob_total_ehp_est`) receives strictly 0% credit.
    hit_rec_uptime = float(exp_res.get("_avg_hit_4s_uptime", 0.0))
    ev_hit_rec_pct = float(tst.get("ev_hit_recently", 0.0))
    if ev_hit_rec_pct > 0.0 and "Iron Reflexes" not in active_keystones:
        tot_inc_ev_combat = tot_inc_ev + hit_rec_uptime * ev_hit_rec_pct
        raw_ev_combat = (
            (
                agg["body_local_evasion"]
                * max(0.2, 1.0 + (tot_inc_ev_combat + tst.get("body_evasion_pct", 0.0)) / 100.0)
                + ev_flat_other * max(0.2, 1.0 + tot_inc_ev_combat / 100.0)
            )
            * math.exp(tst.get("less_evasion_log", 0.0))
            * fc_def_m
        )
        combat_ev = raw_ev_combat * self_blind_mult
        def_sum_combat = SC.compute_defense_summary(
            level=char_lv,
            life=max_life,
            energy_shield=static_es_for_hits,
            armour=armour,
            evasion=combat_ev,
            raw_fire_res_pct=raw_fire_total,
            raw_cold_res_pct=raw_cold_total,
            raw_light_res_pct=raw_light_total,
            raw_chaos_res_pct=raw_chaos,
            max_fire_res_pct=min(90.0, 75.0 + tst["max_fire_res"] + gg.get("max_fire_res", 0.0)),
            max_cold_res_pct=min(90.0, 75.0 + tst["max_cold_res"] + gg.get("max_cold_res", 0.0)),
            max_light_res_pct=min(90.0, 75.0 + tst["max_light_res"] + gg.get("max_light_res", 0.0)),
            max_chaos_res_pct=min(90.0, 75.0 + tst.get("max_chaos_res", 0.0) + gg.get("max_chaos_res", 0.0)),
            armour_applies_to_ele_pct=tst.get("armour_to_ele", 0.0) + gg.get("armour_to_ele", 0.0),
            deflection_pct_of_evasion=tst["ev_to_deflect"] + gg.get("ev_to_deflection_pct", 0.0),
            phys_taken_as_fire_pct=gg.get("phys_taken_as_fire", 0.0),
            chaos_inoculation=("Chaos Inoculation" in active_keystones),
            mind_over_matter_pct=mom_pct_eff,
            available_mana=raw_max_mana,
            lucky_deflect=("Glancing Blows" in active_keystones),
            campaign_choices=camp_choices if bp.karui_lesson in ("kaom", "rakiata") else None,
            monster_level=82,
        )
        combat_evade_chance = float(def_sum_combat.evade_chance)
    else:
        combat_ev = eff_ev
        combat_evade_chance = float(def_sum.evade_chance)

    conditional_uptimes = {
        "boss_low_life_hp_share": round(low_life_hp_share, 4),
        "boss_low_life_time_uptime_std": round(float(std_res.get("_low_life_time_uptime", low_life_hp_share)), 4),
        "boss_low_life_time_uptime_exp": round(float(exp_res.get("_low_life_time_uptime", low_life_hp_share)), 4),
        "clear_low_life_uptime": 0.0,
        "finality_parsed_pct": round(tst["low_life_enemy_hit_dmg"], 1),
        "dispatch_foes_parsed_pct": round(tst["low_life_enemy_crit_dmg"], 1),
        "boss_bleed_uptime_std": round(float(std_res.get("_bleed_uptime_boss", 0.0)), 4),
        "boss_bleed_uptime_exp": round(float(exp_res.get("_bleed_uptime_boss", 0.0)), 4),
        "boss_bleed_uptime_steady_exp": round(float(exp_res.get("_bleed_uptime_boss_steady", 0.0)), 4),
        "boss_open_wound_uptime_exp": round(float(exp_res.get("_ow_uptime_boss", 0.0)), 4),
        "hob_bleed_mag_inc_pct": round(hob_bleed_mag_inc, 1),
        "clear_bleed_uptime": 0.0,
        "bleed_duration_s": round(bleed_dur_s, 3),
        "bleed_chance_pct": round(bleed_chance_pct_ws2, 1),
        "bloodletting_parsed_pct": round(tst["bleeding_enemy_attack_dmg"], 1),
        "bleeding_crit_dmg_parsed_pct": round(tst["bleeding_enemy_crit_dmg"], 1),
        "hale_heart_life_recovery_rate_mult": round(life_rec_rate_m_ws2, 4),
        "life_flask_recovery_rate_mult": round(life_flask_rec_rate_m, 4),
        "adrenaline_rush_boss_uptime": 0.0,
        "adrenaline_rush_clear_uptime": round(killed_recently_clear_uptime, 4),
        "clear_kill_cadence_s": round(clear_kill_cadence_s, 3),
        "adrenaline_rush_clear_as_pct": round(clr_killed_as_add, 2),
        "adrenaline_rush_clear_ms_pct": round(clr_killed_ms_add, 2),
        "frenzy_8s_boss_uptime": round(float(exp_res.get("_avg_frenzy_8s_uptime", 0.0)), 4),
        "recent_warcries_avg": round(float(exp_res.get("_avg_recent_warcries", 0.0)), 3),
        "crashing_wave_parsed_pct": round(float(tst.get("inc_dmg_crit_8s", 0.0)), 1),
        "crashing_wave_boss_uptime_exp": round(float(exp_res.get("_avg_crit_8s_uptime", 0.0)), 4),
        "crashing_wave_first_hit_prob": round(float(exp_res.get("_first_hit_crit_8s_prob", 0.0)), 6),
        "crashing_wave_clear_uptime": 0.0,
        "ev_hit_recently_parsed_pct": round(ev_hit_rec_pct, 1),
        "ev_hit_recently_boss_uptime": round(hit_rec_uptime, 4),
        "ev_hit_recently_static_uptime": 0.0,
        "vile_wounds_parsed_pct": round(float(tst.get("inc_hit_vs_ailment", 0.0)), 1),
        "ailment_dur_inc_pct": round(float(tst.get("ailment_dur_inc", 0.0)), 1),
        "killer_instinct_full_life_uptime": round(ki_full_u, 4),
        "killer_instinct_low_life_uptime": round(ki_low_u, 4),
        "chakra_of_thought_as_pct": round(chakra_as_ws2, 1),
        "chakra_of_thought_mom_pct": round(mom_pct_eff, 1),
        "falcon_technique_as_pct": round(falcon_as_ws2, 1),
        "self_blind_active": self_blind_active,
        "wb_glory_ref_uptime": round(wb_glory_ref.uptime, 4) if wb_glory_ref is not None else 0.0,
        "impale_joint_max_states_exp": int(exp_res.get("_impale_joint_max_states", 0)),
        "impale_tail_merged_mass_max_step_exp": round(float(exp_res.get("_impale_tail_merged_mass_max_step", 0.0)), 6),
        "impale_tail_merged_mass_exp": round(float(exp_res.get("_impale_tail_merged_mass", 0.0)), 6),
    }

    # Consecutive-pack & worst-case tough-rare map clear sustain (honestly includes stance entry, Sniper's Mark,
    # Rending Dash, Blade Conduit cast costs + Cyclone spin cost + Berserk drain vs. Lv82 monster leech resistance + regen;
    # uses conservative 1-target leech so sustain holds even on lone map rares!).
    bc_cost_out = float(exp_res.get("_bc_cost", 0.0))
    clr_leech_res_m = max(1.0 - M.monster_leech_resistance(82), 0.0)
    clr_bc_cost_s = (bc_cost_out / (6.0 + clr_bc_cast_t)) if clr_use_bc else 0.0
    clr_stance_extra_cost_s = 0.0
    if eff_map_stance in ("blood", "sand") and float(sc_multi["enhanced_spin_uptime_frac"]) > 0.0:
        # Worst-case per-second skill cost across multi-pack and lone tough rare!
        clr_stance_extra_cost_s = max(
            0.0,
            max(float(sc_multi["cost_per_s"]), float(sc_tough["cost_per_s"]))
            - ((clr_cyc_life_s if has_blood_magic else clr_cyc_mana_s) * clr_eff_as_cyc),
        )
    if has_blood_magic:
        clear_recovery_rate = (
            1.0 + (clear_stats["inc_life_recovery_rate"] + gg.get("inc_life_recovery_rate", 0.0)) / 100.0
        )
        clear_regen = (
            0.0
            if (life_regen_to_es or has_vaal_pact)
            else (
                (
                    gg.get("life_regen_flat", 0.0)
                    + clear_stats.get("life_regen_flat", 0.0)
                    + clear_life * (vit_regen_pct + clear_stats["life_regen_pct"]) / 100.0
                )
                * (1.0 + clear_stats["inc_life_regen_rate"] / 100.0)
                * clear_recovery_rate
            )
        )
        clear_leech_mult = (
            1.0
            + (clear_stats["inc_life_leeched"] + asc_small["inc_life_leeched"] + gg.get("inc_life_leeched", 0.0))
            / 100.0
        )
        clear_on_hit = gg.get("life_on_hit", 0.0) + clear_stats.get("life_on_hit", 0.0)
        clr_berserk_drain_s = (0.001 * clear_life * clr_avg_rage) if use_berserk else 0.0
        clr_sevira_drain_s = (0.25 * clear_life / 4.0) if _sevira_on_clear else 0.0
        clr_cyc_spin_cost_s = clr_cyc_life_s * clr_eff_as_cyc
        clr_cost_s = (
            clr_cyc_spin_cost_s + clr_bc_cost_s + clr_stance_extra_cost_s + clr_berserk_drain_s + clr_sevira_drain_s
        )
        clr_leech_phys_dps = max(clr_spin_phys_hit * clr_hits_s, float(sc_tough["effective_phys_dps"]))
        clr_leech_s = min(
            0.10 * clear_life * clear_recovery_rate,
            clr_leech_phys_dps * (leech_pct / 100.0) * clr_leech_res_m * clear_leech_mult * clear_recovery_rate,
        )
        clr_rec_hit_s = clr_leech_s + clear_on_hit * clr_hits_s
        clr_rec_s = clear_regen + clr_rec_hit_s
        clear_sustain_ok = bool(clr_rec_s >= clr_cost_s - 1e-6)
    else:
        clr_cyc_spin_cost_s = clr_cyc_mana_s * clr_eff_as_cyc
        clr_cost_s = clr_cyc_spin_cost_s + clr_bc_cost_s + clr_stance_extra_cost_s
        clr_leech_phys_dps = max(clr_spin_phys_hit * clr_hits_s, float(sc_tough["effective_phys_dps"]))
        clr_m_leech_s = min(
            0.10 * max_mana * mom_rec_m,
            clr_leech_phys_dps * (m_leech_pct / 100.0) * clr_leech_res_m * m_leech_amt_m * mom_rec_m,
        )
        clr_rec_hit_s = clr_m_leech_s + mana_on_hit_flat * clr_hits_s
        clr_rec_s = base_m_regen + lav_eff_s + clr_rec_hit_s
        clr_sevira_drain_s = (0.25 * clear_life / 4.0) if _sevira_on_clear else 0.0
        clear_sustain_ok = bool(
            clr_rec_s >= clr_cost_s - 1e-6 and ((not _sevira_on_clear) or life_recovery_s >= clr_sevira_drain_s - 1e-6)
        )
    _boss_sustain_ok = bool(sustain_detail["sustain_ok"])
    if cyc_has_zerphi:
        # Zerphi's Infamy on Cyclone clear requires 50 Glory = 1,000 Life spent on OTHER skills per spin!
        # Pure 1-button Cyclone spends 0 Life on other skills -> cannot spin -> 0 clear DPS & fails clear sustain!
        _cyc_clr_other_life_s = (clr_bc_cost_s + clr_stance_extra_cost_s) if has_blood_magic else 0.0
        _cyc_clr_z_glory_s = 0.05 * _cyc_clr_other_life_s + glory_passive_s
        _cyc_clr_z_up = min(1.0, (_cyc_clr_z_glory_s / 50.0) * 4.0) if _cyc_clr_z_glory_s > 1e-9 else 0.0
        clear_dps *= _cyc_clr_z_up
        pack_clear_dps = clear_dps * pack_clear_mult
        clear_dps_no_bc_1btn = 0.0
        clear_dps_unshocked *= _cyc_clr_z_up
        clear_dps_bc_on_ground *= _cyc_clr_z_up
        clear_dps_bc_moving *= _cyc_clr_z_up
        if (bp.clear_skill_mode or "cyclone").strip().lower() == "cyclone":
            clear_sustain_ok = False
    sustain_detail["sevira_life_drain_s"] = round(_sevira_avg_drain_s, 1)
    sustain_detail["clear_sustain_ok"] = clear_sustain_ok
    sustain_detail["clear_cost_s"] = round(clr_cost_s, 1)
    sustain_detail["clear_rec_s"] = round(clr_rec_s, 1)
    if not clear_sustain_ok:
        sustain_detail["sustain_ok"] = False

    wb_steady_out = float(exp_res.get("_wb_uptime_steady", 0.0))
    boss_shock_uptime_exp = float(exp_res.get("_boss_shock_uptime", 0.0))
    boss_cyc_ele_frac_exp = float(exp_res.get("_boss_cyc_ele_frac", 0.0))
    boss_p_blood_exp = float(exp_res.get("_p_blood_avg", 0.0))
    boss_p_sand_exp = float(exp_res.get("_p_sand_avg", 0.0))
    # Eligibility means the player has a verified, causally earned map enhancement AND reliable boss enhancement!
    # Stance routes (`blood_stance` / `sand_stance`) ONLY qualify if earned charge supply yields real enhanced uptime!
    map_stance_active = bool(
        eff_map_stance in ("blood", "sand") and float(sc_multi["enhanced_spin_uptime_frac"]) >= 0.25
    )
    map_cyclone_enhanced = bool(clr_has_bereks or clr_use_bc or map_stance_active)
    boss_cyclone_enhanced = bool(
        has_bereks_grip
        or (bp.use_blade_conduit and boss_cyc_ele_frac_exp > 0.0)
        or (bp.use_bloodied_blade and boss_p_blood_exp > 0.5)
    )
    boss_wc_sand_enhanced = bool(bp.use_sand_scour and boss_p_sand_exp > 0.5)
    qualifies_map_and_boss_enhancement = bool(map_cyclone_enhanced and (boss_cyclone_enhanced or boss_wc_sand_enhanced))
    _mode_parts: list[str] = []
    if map_stance_active:
        _mode_parts.append(f"{eff_map_stance}_stance_{eff_map_charge_route}")
    if clr_has_bereks:
        _mode_parts.append("bereks_grip_permanent")
    elif clr_use_bc:
        _mode_parts.append("blade_conduit_lv9_optional_on_ground")
    map_cyclone_enhancement_mode = "+".join(_mode_parts) if _mode_parts else "none"
    no_shock_sensitivity_out = {
        "std_eff_dps_32m_no_shock": int(std_res.get("_boss_no_shock_eff_dps", 0)) or std_res["eff_dps_32m"],
        "exp_eff_dps_32m_no_shock": int(exp_res.get("_boss_no_shock_eff_dps", 0)) or exp_res["eff_dps_32m"],
        "_base_std_eff_dps_for_no_shock": float(std_res["eff_dps_32m"]),
        "_base_exp_eff_dps_for_no_shock": float(exp_res["eff_dps_32m"]),
        "wc1_std_no_shock": int(std_res.get("_boss_no_shock_wc1", 0))
        or int((std_res.get("worldcutter_release") or {}).get("first_expected_damage", 0)),
        "clear_dps_unshocked": round(clear_dps_unshocked),
        "shock_assumption_note": (
            "Berek's Grip ('Wind Skills which can be boosted by Elemental Ground Surfaces count as being boosted by Shocked Ground', "
            "ModItemExclusive.lua:2044) combined with Cyclone ('applying the Elemental Ground Surface's Debuff to enemies Hit', "
            "Cyclone.txt:52) is modeled as applying 20% Shock on hit after hit #1. No-Shock values above isolate the +50% Extra Lightning "
            "portion alone if Shock is resisted or excluded."
            if has_bereks_grip
            else (
                "Blade Conduit Lv9 unconditionally creates 3m Shocked Ground (4.0s base); no-Shock values above isolate +50% Extra Lightning alone."
                if bp.use_blade_conduit
                else "No Elemental Cyclone Shock credit active."
            )
        ),
    }
    ele_cyc_source = "bereks_grip" if clr_has_bereks else ("blade_conduit_lv9" if bp.use_blade_conduit else "none")
    rf2_hg_diag_out = dict(exp_res.get("_rf2_hg_diag", {}))
    mc_exp = dict(exp_res.get("_manual_counts", {}))
    _ws3_diag_exp = dict(exp_res.get("_ws3_diag") or {})
    _cb_wc_cost_saved = float(exp_res.get("_wc_life_cost", 0.0) or exp_res.get("_wc_cost", 0.0))
    _cb_icry_cost_saved = float(exp_res.get("_icry_full_cost", 0.0))
    _cb_smark_cost_saved = float(exp_res.get("_smark_cost", 0.0))
    _bw_boss_upfront_life_s_saved = float(exp_res.get("_bw_boss_upfront_life_s", 0.0))
    _bw_boss_charges_10s_saved = float(exp_res.get("_bw_boss_charges_10s", 0.0))
    _bw_boss_extra_phys_pct_saved = float(exp_res.get("_bw_boss_extra_phys_pct", 0.0))
    _avg_weave_dt_saved = float(exp_res.get("_avg_weave_dt_s", 4.5))
    _avg_cyc_wt_saved = float(exp_res.get("_avg_cyc_wt_s", 1.1))
    _avg_cyc_hits_saved = float(exp_res.get("_avg_cyc_hits", 5.0))
    icry_max_emp_charges_out = int(exp_res.get("_max_emp_charges", 2))
    tot_t_mc = max(0.01, float(mc_exp.get("tot_t", 1.0)))
    boss_setup_detail: list[dict[str, object]] = []
    for _sk_nm, _cnt_k, _role in (
        ("Infernal Cry", "icry_casts", "warcry_empower"),
        ("Blade Conduit", "bc_casts", "shocked_ground_setup"),
        ("War Banner", "wb_casts", "glory_banner"),
        ("Bloodied Blade", "bb_casts", "blood_stance_toggle"),
        ("Sand Scour", "ss_casts", "sand_stance_toggle"),
        ("Sniper's Mark", "smark_casts", "manual_mark"),
        ("Sandblast", "sb_casts", "glory_sandstorm"),
    ):
        _c_val = int(mc_exp.get(_cnt_k, 0))
        if _c_val > 0:
            boss_setup_detail.append(
                {
                    "skill": _sk_nm,
                    "role": _role,
                    "casts_48cyc": _c_val,
                    "avg_cadence_s": round(tot_t_mc / _c_val, 2),
                }
            )
    map_recurring_setups: list[str] = []
    map_optional_setups: list[str] = []
    if map_stance_active:
        if eff_map_stance == "blood":
            map_recurring_setups.append("Bloodied Blade (hold -> Blood Stance, 6s Blood Waves)")
        elif eff_map_stance == "sand":
            map_recurring_setups.append("Sand Scour (hold -> Sand Stance, 6s Sand Disks)")
        if eff_map_charge_route == "smark":
            map_recurring_setups.append("Sniper's Mark (crit -> earned Frenzy Charges)")
        elif eff_map_charge_route == "smark_rd":
            map_optional_setups.append("Sniper's Mark (cold-start / sparse / tough-rare Frenzy Charges)")
    if clr_use_bc:
        map_optional_setups.append("Blade Conduit Lv9 (optional tough/rare pack Shocked Ground)")
    manual_actions_out = {
        "mapping": {
            "core_inputs": ["Cyclone"],
            "movement_inputs": (["Rending Dash"] if getattr(bp, "use_rending_dash", True) else ["Dodge Roll"]),
            "recurring_setup_inputs": map_recurring_setups,
            "optional_setup_inputs": map_optional_setups,
            "passive_spirit_auras": list(active_spirit_gems),
            "combat_button_count": 1 + len(map_recurring_setups) + len(map_optional_setups),
            "ordinary_clear_button_count": 1 + len(map_recurring_setups),
            "setup_presses_per_10s": float(sc_multi["setup_presses_per_10s"]),
            "map_stance_mode": eff_map_stance,
            "map_charge_route": eff_map_charge_route,
        },
        "bossing": {
            "core_inputs": ["Cyclone", "Worldcutter"],
            "setup_actions": boss_setup_detail,
            "setup_button_count": len(boss_setup_detail),
            "total_combat_buttons": 2 + len(boss_setup_detail),
            "weapon_swaps_per_boss_fight": 0,
            "timeline_s_48cyc": round(tot_t_mc, 2),
            "wc_casts_48cyc": int(mc_exp.get("wc_casts", 0)),
            "cyc_weaves_48cyc": int(mc_exp.get("cyc_weaves", 48)),
            "flask_burden": (
                (
                    "Mageblood auto-utility + manual Cradle of Blood before Worldcutter (emergency Life Flask only)"
                    if (bp.use_cradle_of_blood and (has_blood_magic or mana_to_life_split_frac > 0.0))
                    else "Mageblood auto-utility (0 utility presses; emergency Life Flask only)"
                )
                if any(it.name == "Mageblood" for it in items)
                else (
                    "Manual Cradle of Blood before Worldcutter (emergency Life Flask only)"
                    if (bp.use_cradle_of_blood and (has_blood_magic or mana_to_life_split_frac > 0.0))
                    else "Zero-flask verified Mana/Life sustain (emergency Life Flask only)"
                )
            ),
        },
        "rotation_flags": {
            "use_icry": bool(bp.use_icry),
            "use_blade_conduit": bool(bp.use_blade_conduit),
            "use_war_banner": bool(use_war_banner),
            "use_bloodied_blade": bool(bp.use_bloodied_blade),
            "use_sand_scour": bool(bp.use_sand_scour),
            "use_smark": bool(bp.use_smark),
            "use_sandblast": bool(bp.use_sandblast),
            **({"use_rending_dash": False} if not getattr(bp, "use_rending_dash", True) else {}),
            **(
                {
                    "use_blink": bool(bp.use_blink or use_blink),
                    "use_defiance_banner": bool(bp.use_defiance_banner or use_defiance_banner),
                    "use_echoing_strikes": bool(bp.use_echoing_strikes),
                    "use_shock_and_awe": bool(bp.use_shock_and_awe),
                    "use_slicing_winds": bool(bp.use_slicing_winds),
                    **({"use_seething_metal": True} if (bp.use_seething_metal or use_seething_metal_reserved) else {}),
                    **({"use_rain_of_steel": True} if bp.use_rain_of_steel else {}),
                    **({"use_gladiators_prowess": True} if bp.use_gladiators_prowess else {}),
                    **({"use_ws3_greentusk": True} if bp.use_ws3_greentusk else {}),
                    **({"use_rending_dash": False} if not getattr(bp, "use_rending_dash", True) else {}),
                    **({"use_blood_rage": True} if bp.use_blood_rage else {}),
                }
                if (
                    bp.use_blink
                    or use_blink
                    or bp.use_defiance_banner
                    or use_defiance_banner
                    or bp.use_echoing_strikes
                    or bp.use_shock_and_awe
                    or bp.use_slicing_winds
                    or bp.use_seething_metal
                    or use_seething_metal_reserved
                    or bp.use_rain_of_steel
                    or bp.use_gladiators_prowess
                    or bp.use_ws3_greentusk
                    or bp.use_blood_rage
                )
                else {}
            ),
            **(
                {
                    "use_ancestral_cry": bool(bp.use_ancestral_cry),
                    "use_blasphemy": bool(use_blasphemy),
                    "blasphemy_curse": _blasphemy_curse if use_blasphemy else "",
                    "use_coc_comet": bool(use_coc_comet),
                }
                if (bp.use_ancestral_cry or use_blasphemy or use_coc_comet)
                else {}
            ),
            "map_stance_mode": eff_map_stance,
            "map_charge_route": eff_map_charge_route,
        },
    }
    for _d in (std_res, exp_res):
        for _k in [k for k in list(_d.keys()) if k.startswith("_")]:
            del _d[_k]

    dyn_asc_choices = {} if bp.asc_id == "Duelist2" else dict(bp.asc_choices)
    if bp.asc_id == "Duelist2":
        asc_alloc_set = {str(n) for n in bp.asc_nodes}
        if "36189" in asc_alloc_set:
            dyn_asc_choices["Bannerlord (36189)"] = f"{knight_standard.capitalize()} Standard"
        if "7040" in asc_alloc_set:
            dyn_asc_choices["Glorious Entrance (7040)"] = "Liberator's Chariot (mobile Glory Banner)"
        if "52121" in asc_alloc_set:
            dyn_asc_choices["Lead the Crusade (52121)"] = (
                "15% more Damage while Surrounded (996)"
                if knight_crusade_mode == "surrounded_dmg"
                else "15% more Damage vs single Rare/Unique (48839)"
            ) + "; 3 Glory every 2s"
        if "52006" in asc_alloc_set:
            sq_lbl = ", ".join(sorted(squire_skills_set)) if squire_skills_set else "none socketed"
            dyn_asc_choices["Esteemed Mentor (52006)"] = f"Summon Squire (socketed: {sq_lbl})"
        if "60095" in asc_alloc_set:
            dyn_asc_choices["Righteous Bastion (60095)"] = "Gain Guard for 4s equal to 25% of Damage Blocked"
        if "39210" in asc_alloc_set:
            dyn_asc_choices["Honourbound (39210)"] = "Honourbound Blade / Valour (strips Rage per Darkness.txt:108-111)"
        if "14460" in asc_alloc_set:
            dyn_asc_choices["Oathsworn (14460)"] = "Oathsworn"
    elif bp.asc_id == "Duelist1":
        asc_alloc_set = {str(n) for n in bp.asc_nodes}
        # Derive Manifold Master (50042) strictly from Weapon Mastery nodes actually in `bp.asc_nodes` (zero phantom 32805!).
        wm_labels = {
            "49122": "Weapon Mastery: Pinpoint (49122: -20% Move Penalty, +20% CDR)",
            "8478": "Weapon Mastery: Malice (8478: Empowered Attacks Impale)",
            "32805": "Weapon Mastery: Ruin (32805: +1 Glory on kill, +1 Empowered Attack)",
            "13437": "Weapon Mastery: Conviction (13437: Lucky Physical Hits)",
            "18262": "Weapon Mastery: Consideration (18262: +10% Spirit, +15% Block)",
            "46444": "Weapon Mastery: Determination (46444: Intimidate on Kill, Vampiric Strike)",
        }
        active_wms = [wm_labels[k] for k in ("49122", "8478", "13437", "32805", "18262", "46444") if k in asc_alloc_set]
        if has_pinpoint_ws1:
            mm_parts = [
                f"Weapon-Locked Set I (Clear: Cyclone & Rending Dash): Weapon Mastery: Pinpoint (49122: -20% Move Penalty, +20% CDR) + {len(ws1_nodes)} Set I clear/MS passives",
                f"Set II (Boss — 0 swaps!): {wm_labels['8478'] if '8478' in asc_alloc_set else (active_wms[0] if active_wms else 'None')} + {len(ws2_nodes)} Set II boss/Warcry/crit passives",
            ]
            if "32805" in asc_alloc_set:
                mm_parts.append(f"Set III (Utility): {wm_labels['32805']}")
            dyn_asc_choices["Manifold Master (50042)"] = "; ".join(mm_parts)
        elif active_wms:
            dyn_asc_choices["Manifold Master (50042)"] = "; ".join(active_wms)
        else:
            dyn_asc_choices.pop("Manifold Master (50042)", None)

        if "30726" in asc_alloc_set:
            if bp.formative_years == "slumborn":
                dyn_asc_choices["Formative Years (30726)"] = (
                    "Slumborn Cunning (52303) — Grants Sand of the Dunes (Heavy-Stun triggered Sand Disks)"
                )
            elif bp.formative_years == "blackguard":
                dyn_asc_choices["Formative Years (30726)"] = (
                    "Blackguard Training (19496) — Grants Blades of the Blackguard"
                )
            else:
                dyn_asc_choices["Formative Years (30726)"] = (
                    "Pit Fighter (49529) — Grants Blood of the Arena (20% Phys Hit Damage causes Blood Loss + Leech)"
                )
        else:
            dyn_asc_choices.pop("Formative Years (30726)", None)

        if "57008" in asc_alloc_set:
            if bp.defensive_style == "restraint":
                dyn_asc_choices["Defensive Styles (57008)"] = (
                    "Restraint (60964) — Prevent 0.5% Hit Life Loss per Rage (up to 50%) over 4s, 30% less Rage effects"
                )
            elif bp.defensive_style == "abundance":
                dyn_asc_choices["Defensive Styles (57008)"] = (
                    "Abundance (14514) — Life Leech can Overflow up to 1.5x max Life, 80% less while on Full Life"
                )
            else:
                dyn_asc_choices["Defensive Styles (57008)"] = (
                    "Bait and Switch (25284) — Deflect Hit + Frenzy Charge if haven't Deflected Recently"
                )
        else:
            dyn_asc_choices.pop("Defensive Styles (57008)", None)

        if "1718" in asc_alloc_set:
            dyn_asc_choices["Traditions of Combat (34566)"] = (
                "Vaal Artefacts (1718) — 10% Bleed Aggravate, -30% Martial Weapon Attr Reqs, Fire+Phys Life Leech"
            )
        elif "49874" in asc_alloc_set:
            dyn_asc_choices["Traditions of Combat (34566)"] = (
                "Karui Artefacts (49874) — +200 Life + 15% Life Cost as Added Phys + Mana Flask Guard"
            )
        elif "37" in asc_alloc_set:
            dyn_asc_choices["Traditions of Combat (34566)"] = (
                "Maraketh Artefacts (37) — +15% Strength, Cold Contributes to Ignite, Sand Disk Wind Blade"
            )
        else:
            dyn_asc_choices.pop("Traditions of Combat (34566)", None)
    # --- Strict 7-Criterion Flashy Visuals / Auto-Triggers / Other-Fun + Open Late/Chase Clearing + 1.0 Tech ---
    # ZERO invisible/stat-only buffs (`War/Dread/Defiance Banner`, `Berserk`, `Bannerlord`, `Giant's Blood`,
    # `Berek's Grip`, `Blink`, `Summon Squire`, `Cradle of Blood`, `Mageblood`, `Ryslatha's Coil`, `Sable Edge`,
    # `Meginord's Girdle`) may EVER enter `dyn_flashy`, `_flashy_pts`, `verified_visual_sources`,
    # `verified_auto_trigger_sources`, or `verified_other_fun_sources`!
    _flat_cd_delta_s = float(gg.get("flat_cd_delta_s", 0.0))  # Temporalis (-1.5s pooled-roll midpoint; 0.10s floor!)
    _gear_inc_cdr = float(gg.get("inc_cdr", 0.0))  # Quipolatl's Soul Core of Flow (+8% CDR)
    _tot_inc_cdr_all = float(tst["inc_cdr"] + asc_small["inc_cdr"] + _gear_inc_cdr)
    _has_temporalis = _flat_cd_delta_s <= -0.5
    _has_headhunter = gg.get("has_headhunter", 0.0) > 0.0
    _has_choir = gg.get("has_choir_lightning_bolt", 0.0) > 0.0
    _has_trampletoe = gg.get("trampletoe_overkill_pct", 0.0) >= 25.0
    _has_legacy_trampletoe = (gg.get("has_legacy_trampletoe", 0.0) > 0.0) or (
        0.0 < gg.get("trampletoe_overkill_pct", 0.0) < 25.0
    )
    _has_venopuncture = gg.get("venopuncture_shatter", 0.0) > 0.0
    _has_masters_reach = gg.get("has_masters_reach", 0.0) > 0.0
    _has_boar = gg.get("spirit_of_the_boar", 0.0) > 0.0
    _has_valako = gg.get("has_valakos_charge", 0.0) > 0.0
    _has_bereks_respite = gg.get("wind_ignited_ground", 0.0) > 0.0
    _has_meginord = gg.get("meginord_glory_per_s", 0.0) > 0.0
    _cyc_sup_set_all = set(bp.cyc_supports or ())
    _wc_sup_set_all = set(bp.wc_supports or ())
    _has_fan_the_flames = bool(
        ("Fan The Flames II" in _cyc_sup_set_all or "Fan The Flames I" in _cyc_sup_set_all)
        and (_has_bereks_respite or has_flamewalker or bp.use_icry)
    )
    _has_haemocrystals = bool("Haemocrystals" in _cyc_sup_set_all and (clr_bleed_apply_p > 0.05 or has_blood_of_arena))
    _has_sevira_devotion = bool("Sevira's Devotion" in (_cyc_sup_set_all | _wc_sup_set_all))
    _has_tear_sup = bool("Tear" in _cyc_sup_set_all and clr_bleed_apply_p > 0.05)

    # 1. `Cradle of Blood` (`Cradle_of_Blood.txt:30-50` + `Keywords.txt:5678-5685` + `Misc.lua:230`):
    # Strictly stat-only DPS buff on upfront-Life-cost builds (ZERO B/C/E fun credit!).
    # Boss Bloodwell (`_bw_boss_extra_phys_pct_saved`) is ALREADY injected ADDITIVELY into `Gain as Extra Physical`
    # inside `eval_damage_hit` during `eval_profile` (NOT a post-hoc multiplicative DPS boost!).
    # Clear Bloodwell uses ONLY actual mapping upfront-cost skills (`act_str.lua:23720`: Cyclone has 0 upfront cost!),
    # with integer roll `CRADLE_CHARGES_PER_LIFE_PCT = 3` aligned identically to exported PoB2 XML.
    _bw_clear_upfront_life_s = 0.0
    _bw_clear_charges_10s = 0.0
    _bw_clear_extra_phys_pct = 0.0
    if bp.use_cradle_of_blood and (has_blood_magic or mana_to_life_split_frac > 0.0):
        _sc_clr_ref = (
            sc_multi
            if (eff_map_stance in ("blood", "sand") and float(sc_multi["enhanced_spin_uptime_frac"]) > 0.0)
            else sc_no_setup_multi
        )
        _stance_l_c_clr = _bb_l_c if eff_map_stance == "blood" else (_ss_l_c if eff_map_stance == "sand" else 0.0)
        _clr_upfront_tot_life = (
            _stance_l_c_clr * float(_sc_clr_ref.get("stance_entries", 0))
            + _sm_l_c * float(_sc_clr_ref.get("smark_casts", 0))
            + _rd_l_c * float(_sc_clr_ref.get("rd_casts", 0))
            + _bc_l_c * float(_sc_clr_ref.get("bc_casts", 0))
        )
        _bw_clear_upfront_life_s = _clr_upfront_tot_life / max(1.0, float(_sc_clr_ref.get("elapsed_s", 24.0)))
        _bw_clr_life_pct_10s = (_bw_clear_upfront_life_s * CRADLE_DURATION_S / max(1.0, clear_life)) * 100.0
        _bw_clear_charges_10s = min(CRADLE_MAX_CHARGES, _bw_clr_life_pct_10s * CRADLE_CHARGES_PER_LIFE_PCT)
        _bw_clear_extra_phys_pct = float(math.floor(_bw_clear_charges_10s / 10.0))
        if _bw_clear_extra_phys_pct > 0.0:
            # Apply clear Bloodwell ADDITIVELY into `Gain as Extra Physical` via `eval_damage_hit`!
            _u_clr_no_bw, _u_clr_no_bw_p = _eval_clr_cyc_hit(
                CYC_FULL[cyc_lv]["cyc_pct"],
                with_ele=(clr_has_bereks or clr_use_bc),
                mult=clr_more_unit,
                return_split=True,
            )
            _u_clr_with_bw, _u_clr_with_bw_p = eval_damage_hit(
                CYC_FULL[cyc_lv]["cyc_pct"],
                clr_more_unit,
                float(mon_clear_lv82.armour),
                0.0,
                False,
                False,
                added_bp_phys=clr_added_bp,
                is_boss=False,
                use_ws1=use_ws1_clear,
                extra_phys_bonus=cyc_extra_phys_sup,
                bloodwell_extra_phys_pct=_bw_clear_extra_phys_pct,
                phys_more_mult=cyc_phys_more_sup,
                ele_more_mult=cyc_ele_more_sup,
                heft_max_phys=clr_cyc_has_heft,
                return_split=True,
                clear_killed_dmg_add=clr_killed_dmg_add,
                is_channelling=True,
                hit_chance_override=hit_chance_clear,
                extra_fire_bonus=cyc_extra_fire_sup,
                extra_cold_bonus=cyc_extra_cold_sup,
                extra_light_bonus=cyc_extra_light_sup + (50.0 if (clr_has_bereks or clr_use_bc) else 0.0),
                cold_light_more_mult=cyc_cold_light_more,
                fire_light_more_mult=cyc_fire_light_more,
                fire_cold_more_mult=cyc_fire_cold_more,
                no_ele_chaos=cyc_no_ele_chaos,
            )
            _clr_bw_ratio = _u_clr_with_bw / max(1e-6, _u_clr_no_bw)
            clear_dps *= _clr_bw_ratio
    _cradle_detail: dict[str, object] = {
        "active": (_bw_boss_extra_phys_pct_saved > 0.0) or (_bw_clear_extra_phys_pct > 0.0),
        "charges_per_life_pct_roll": CRADLE_CHARGES_PER_LIFE_PCT,
        "upfront_life_cost_s": round(_bw_boss_upfront_life_s_saved, 1),
        "charges_gained_10s": round(_bw_boss_charges_10s_saved, 1),
        "bloodwell_extra_phys_pct": _bw_boss_extra_phys_pct_saved,
        "clear_upfront_life_cost_s": round(_bw_clear_upfront_life_s, 1),
        "clear_charges_gained_10s": round(_bw_clear_charges_10s, 1),
        "clear_bloodwell_extra_phys_pct": _bw_clear_extra_phys_pct,
    }

    # 2. Additional Priority-1 Boss & Clear Tech (`Choir of the Storm`, `The Master's Reach`, `Edyrn's Tusks`,
    #    `Lessons in War` Warbands, `Bannerlord` 20Q Extra Dmg + Hazards, `Liberator's Chariot`, `Oathsworn`,
    #    `Cast on Critical + Comet`, `Atziri's Acuity` Royal Queen, `Trampletoe`, `Venopuncture`, `Fan The Flames II`,
    #    `Haemocrystals`, `Sevira's Devotion`, `Ancestral Cry`, `Sand of the Dunes`).
    _boss_add_dps = 0.0
    _boss_mult_extra = 1.0
    _clear_add_dps = 0.0
    _clear_mult_extra = 1.0

    # Choir of the Storm (`Choir_of_the_Storm.txt`): auto 0-Sp/0-Mana Lv13 Lightning Bolt (0.5s CD) on Crit + Crits Ignore Light Res!
    _choir_bolt_dps = 0.0
    if _has_choir:
        _choir_cd = max(0.10, (0.50 + _flat_cd_delta_s) / max(0.5, 1.0 + _tot_inc_cdr_all / 100.0))
        _choir_proc_s = min(1.0 / _choir_cd, max(0.5, float(est_hits_s) * (1.0 if is_inev else float(p_crit))))
        _choir_avg_base = 340.0 * (1.0 + (tst["inc_light"] + tst["inc_ele"] + tst["inc_generic_dmg"]) / 100.0)
        _choir_bolt_dps = _choir_avg_base * _choir_proc_s * crit_mult
        _boss_add_dps += _choir_bolt_dps
        _clear_add_dps += _choir_bolt_dps * 1.35
        if has_bereks_grip:
            # Crits ignore boss 50%/75% Lightning Res on lightning portion of Cyclone/Berek hits (~+12% conservative boss gain)
            _boss_mult_extra *= 1.12

    # The Master's Reach (`The_Masters_Reach.txt`): Open Weakness (+20% more dmg @50% uptime -> +10%) + Boss Soul Eater (+20% skill speed avg)
    if _has_masters_reach:
        _boss_mult_extra *= 1.10 * 1.12

    # Edyrn's Tusks (`Edyrns_Tusks.txt` + `Keywords.txt:Spirit Of The Boar`): +20% Extra Phys + exploding Boars
    if _has_boar:
        _boss_mult_extra *= 1.16
        _clear_mult_extra *= 1.20

    # Knight Liberator's Chariot (`7040`): +10% Banner aura MS + +30% charge MS + 1168% AD crash boom
    if knight_has_chariot:
        _chariot_ms_add = 10.0 * knight_banner_uptime + 30.0 * chariot_uptime
        clear_walk_ms += _chariot_ms_add
        walk_ms += _chariot_ms_add
        clear_cyc_ms += 10.0 * knight_banner_uptime
        _chariot_boom_hit = (
            base_p_hit * 11.68 * (1.0 + (tst["inc_phys"] + tst["inc_melee"] + tst["inc_attack"]) / 100.0) * crit_mult
        )
        _chariot_boom_dps = (
            _chariot_boom_hit
            * (1.0 - min(0.85, mon_lv82.armour / (mon_lv82.armour + 10.0 * max(1.0, _chariot_boom_hit))))
            / 14.0
        ) * max(0.2, chariot_uptime)
        _boss_add_dps += _chariot_boom_dps * 0.5
        _clear_add_dps += _chariot_boom_dps
    if knight_has_oathsworn and oathsworn_shrine_ms_pct > 0.0:
        clear_walk_ms += oathsworn_shrine_ms_pct
        walk_ms += oathsworn_shrine_ms_pct

    # Knight Bannerlord (`36189`): triggered Standard hazards (`other.lua:CulturalBanner*`, `qualityStats = {}` -> no ungrounded boss DPS bonus; Maraketh grants +10% MS & Whirlwind clear).
    if knight_has_bannerlord and knight_banner_uptime > 0.0:
        if knight_standard == "karui":
            _clear_mult_extra *= 1.0 + 0.10 * knight_banner_uptime
        elif knight_standard == "maraketh":
            clear_walk_ms += 10.0 * knight_banner_uptime
            walk_ms += 10.0 * knight_banner_uptime
            _clear_mult_extra *= 1.0 + 0.12 * knight_banner_uptime
        elif knight_standard == "vaal":
            _clear_mult_extra *= 1.0 + 0.10 * knight_banner_uptime

    # MAA `Lessons in War` (`635`) Warbands (requires `635` in asc_nodes, `50042` Manifold Master, AND an actually
    # equipped dedicated Set III thrown weapon in slot `Weapon3` — per `Tempest_of_the_Snowy_Peaks.txt:43-45`
    # "Cannot Attack with thrown weapon until recalled", NEVER silently borrowing WS2's active sword!).
    # Exact Priority-1 tables from `Forge_of_the_Molten_One.txt`, `Conduit_of_the_Stormy_Seas.txt`,
    # `Tempest_of_the_Snowy_Peaks.txt`, and `tree-1.0.0.json`!
    _extra_boss_cost_s = 0.0
    _extra_clr_cost_s = 0.0
    _warband_eff = (bp.warband_choice or "none").strip().lower()
    _wb_wep3 = next((it for it in items if it.slot == "Weapon3"), None)
    _has_warband_node = (
        is_maa
        and ("635" in asc_set_init)
        and ("50042" in asc_set_init)
        and (not bp.use_ws3_greentusk)
        and (_wb_wep3 is not None)
    )
    _warband_summary: dict[str, object] = {
        "active": False,
        "warband": _warband_eff if _warband_eff in ("redblade", "brinerot", "mutewind") else "none",
        **(
            {"reason": "no_ws3_thrown_weapon"}
            if (_warband_eff in ("redblade", "brinerot", "mutewind") and _wb_wep3 is None)
            else {}
        ),
    }
    _wb_lv = max(1, min(20, int(other_base_lv)))
    if _has_warband_node and _warband_eff in ("redblade", "brinerot", "mutewind") and _wb_wep3 is not None:
        _wb_inc_all = (
            tst["inc_attack"]
            + tst["inc_sword"]
            + tst["inc_2h"]
            + tst["inc_area_dmg"]
            + tst["inc_generic_dmg"]
            + gg.get("inc_attack", 0.0)
        )
        # Actual dedicated Set III thrown weapon (`Weapon3`) local damage & attack speed!
        _w3_loc = _wb_wep3.computed_local or {}
        _wb_weapon_base_phys = 0.5 * (float(_w3_loc.get("phys_min", 0.0)) + float(_w3_loc.get("phys_max", 0.0)))
        _wb_weapon_base_cold = 0.5 * (float(_w3_loc.get("cold_min", 0.0)) + float(_w3_loc.get("cold_max", 0.0)))
        _wb_weapon_base_fire = 0.5 * (float(_w3_loc.get("fire_min", 0.0)) + float(_w3_loc.get("fire_max", 0.0)))
        _wb_weapon_base_light = 0.5 * (float(_w3_loc.get("light_min", 0.0)) + float(_w3_loc.get("light_max", 0.0)))
        _wb_weapon_tot = max(
            1.0, _wb_weapon_base_phys + _wb_weapon_base_cold + _wb_weapon_base_fire + _wb_weapon_base_light
        )
        # Honest throw cast time & Mana/Life cost (thrown once per 10s duration; swap+throw displaces active attack time)
        _wb_throw_aps = max(0.5, float(_w3_loc.get("aps", 1.25)) * (1.0 + tot_inc_as / 100.0))
        _wb_throw_cast_s = (1.0 / _wb_throw_aps) + max(0.0, float(bp.ws3_swap_overhead_s))
        _wb_recast_cadence_s = (
            10.0  # `Forge`/`Tempest` 10s duration (6s CD); `Conduit` 30s dur / 10-hit depletion ~6-10s
        )
        _wb_time_mult = max(0.75, 1.0 - (_wb_throw_cast_s / _wb_recast_cadence_s))
        _wb_mana_cost = float(WARBAND_REDBLADE_TBL[_wb_lv]["mana"])
        _extra_boss_cost_s += _wb_mana_cost / _wb_recast_cadence_s
        _extra_clr_cost_s += _wb_mana_cost / _wb_recast_cadence_s
        _boss_mult_extra *= _wb_time_mult
        _clear_mult_extra *= _wb_time_mult
        _wb_sk_label = {
            "redblade": "Forge of the Molten One",
            "brinerot": "Conduit of the Stormy Seas",
            "mutewind": "Tempest of the Snowy Peaks",
        }[_warband_eff]
        _b_wb_list = list(manual_actions_out["bossing"].get("setup_actions") or ())
        if not any(isinstance(x, dict) and x.get("skill") == _wb_sk_label for x in _b_wb_list):
            _b_wb_list.append(
                {
                    "skill": _wb_sk_label,
                    "role": f"Set III thrown {_wb_wep3.name} ({_wb_wep3.base_name}) -> Warband hazard",
                    "casts_48cyc": round(tot_t_mc / _wb_recast_cadence_s, 1),
                    "avg_cadence_s": round(_wb_recast_cadence_s, 2),
                }
            )
            manual_actions_out["bossing"]["setup_actions"] = _b_wb_list
            manual_actions_out["bossing"]["setup_button_count"] = len(_b_wb_list)
            manual_actions_out["bossing"]["total_combat_buttons"] = 2 + len(_b_wb_list)
            manual_actions_out["bossing"]["weapon_swaps_per_boss_fight"] = max(
                2, int(manual_actions_out["bossing"].get("weapon_swaps_per_boss_fight", 0))
            )
        _m_rec_wb = list(manual_actions_out["mapping"].get("recurring_setup_inputs") or ())
        _wb_map_tag = f"{_wb_sk_label} (Set III thrown {_wb_wep3.base_name})"
        if _wb_map_tag not in _m_rec_wb:
            _m_rec_wb.append(_wb_map_tag)
            manual_actions_out["mapping"]["recurring_setup_inputs"] = _m_rec_wb
            manual_actions_out["mapping"]["combat_button_count"] = (
                len(manual_actions_out["mapping"].get("core_inputs") or ())
                + len(_m_rec_wb)
                + len(manual_actions_out["mapping"].get("optional_setup_inputs") or ())
            )
            manual_actions_out["mapping"]["ordinary_clear_button_count"] = len(
                manual_actions_out["mapping"].get("core_inputs") or ()
            ) + len(_m_rec_wb)
        manual_actions_out["mapping"]["setup_presses_per_10s"] = round(
            float(manual_actions_out["mapping"].get("setup_presses_per_10s", 0.0)) + (10.0 / _wb_recast_cadence_s), 2
        )
        if _warband_eff == "redblade":
            # `Forge_of_the_Molten_One.txt`: 6s CD, 10s dur, grants 1 Redblade-Forged / 0.6s within 3m (1.667/s).
            # Strikes consume 1 stack -> Flare (`163%` AD @Lv20, 100% Phys->Fire, 5m).
            # `Heat Mirage` (`15479`): consuming Redblade-Forged causes Forged Mirage to Echo the Strike (~50% less dmg).
            # `Molten Offering` (`15234`): +30% of thrown weapon's local Fire damage as added Fire Attack damage.
            _rb_row = WARBAND_REDBLADE_TBL[_wb_lv]
            _rb_has_mirage = "15479" in asc_set_init
            _rb_has_offering = "15234" in asc_set_init
            _rb_has_forged_pain = "52449" in asc_set_init
            _rb_has_ashes = "29066" in asc_set_init
            _rb_stacks_s = 1.0 / 0.60  # 1.667 Redblade-Forged / s while within 3m of Molten Sphere
            _rb_inc_fire = 1.0 + (_wb_inc_all + tst["inc_fire"] + tst["inc_ele"]) / 100.0
            _rb_flare_raw = (
                _wb_weapon_tot
                * (_rb_row["flare_pct"] / 100.0)
                * _rb_inc_fire
                * crit_mult
                * hit_chance
                * float(clr_rage_more)
            )
            _rb_boss_res_m = 1.0 - 0.50  # Conservative 50% pinnacle Fire res
            _rb_clr_res_m = 1.0 - float(mon_clear_lv82.fire_res)
            _rb_flare_boss_dps = _rb_flare_raw * _rb_boss_res_m * _rb_stacks_s * 0.80  # 80% sphere proximity uptime
            _rb_flare_clr_dps = _rb_flare_raw * _rb_clr_res_m * _rb_stacks_s * 0.65
            # Heat Mirage echoes Strikes at 50% less dmg on each Redblade-Forged consumption (capped by 1.667/s)
            _rb_mirage_boss_m = 1.09 if _rb_has_mirage else 1.0
            _rb_mirage_clr_m = 1.12 if _rb_has_mirage else 1.0
            # Molten Offering: +30% of thrown weapon's local Fire damage (honest 0% if pure Phys sword!)
            _rb_offering_frac = (0.30 * _wb_weapon_base_fire / max(1.0, _wb_weapon_tot)) if _rb_has_offering else 0.0
            _boss_mult_extra *= _rb_mirage_boss_m * (1.0 + _rb_offering_frac * _rb_boss_res_m)
            _clear_mult_extra *= (
                _rb_mirage_clr_m * (1.0 + _rb_offering_frac * _rb_clr_res_m) * (1.04 if _rb_has_ashes else 1.0)
            )
            _boss_add_dps += _rb_flare_boss_dps
            _clear_add_dps += _rb_flare_clr_dps
            _warband_summary = {
                "active": True,
                "warband": "redblade",
                "skill": "Forge of the Molten One",
                "level": _wb_lv,
                "flare_ad_pct": _rb_row["flare_pct"],
                "eruption_ad_pct": _rb_row["eruption_pct"],
                "heat_mirage_echo": _rb_has_mirage,
                "molten_offering": _rb_has_offering,
                "forged_in_pain": _rb_has_forged_pain,
                "from_the_ashes": _rb_has_ashes,
                "flare_boss_dps": round(_rb_flare_boss_dps),
                "flare_clear_dps": round(_rb_flare_clr_dps),
            }
        elif _warband_eff == "brinerot":
            # `Conduit_of_the_Stormy_Seas.txt`: 6s CD, 30s dur, 10 hits/Conduit.
            # `Deadly Current` (`2349`): 2 Conduits (20 total hits / 6s = 3.33 triggers/s max), Brinerot Arc chains 5+1=6x.
            # `Lightning Strikes` (`5252`): Strikes within Conduit radius trigger Brinerot Arc (`187%` AD @Lv20, 0.15s CD,
            # 5 proj, 100% Phys->Lightning) + Living Bolt (`40%` AD @Lv20, 100% Phys->Lightning, chains 3x).
            # `The Storm Lord` (`9029`): Lightning builds Electrocute & Electrocuted targets are Shocked.
            # `Tsoatha's Blessing` (`62321`): +30% of thrown weapon's local Lightning damage.
            _br_row = WARBAND_BRINEROT_TBL[_wb_lv]
            _br_has_dc = "2349" in asc_set_init
            _br_has_ls = "5252" in asc_set_init
            _br_has_storm = "9029" in asc_set_init
            _br_has_tsoatha = "62321" in asc_set_init
            _br_conduits = 2 if _br_has_dc else 1
            _br_chains = 6 if _br_has_dc else 5
            _br_inc_light = 1.0 + (_wb_inc_all + tst["inc_light"] + tst["inc_ele"]) / 100.0
            _br_arc_cd = max(0.15, 0.15 / max(0.5, 1.0 + _tot_inc_cdr_all / 100.0))
            # Capped honestly by Conduit durability (10 hits * n_conduits per 6s CD) & 0.15s Arc ICD
            _br_trig_s = min((10.0 * _br_conduits) / 6.0, 1.0 / max(0.15, _br_arc_cd)) if _br_has_ls else 0.0
            _br_arc_raw = (
                _wb_weapon_tot
                * (_br_row["arc_pct"] / 100.0)
                * _br_inc_light
                * crit_mult
                * hit_chance
                * float(clr_rage_more)
            )
            _br_bolt_raw = (
                _wb_weapon_tot
                * (_br_row["bolt_pct"] / 100.0)
                * _br_inc_light
                * crit_mult
                * hit_chance
                * float(clr_rage_more)
            )
            _br_boss_res_m = 1.0 - 0.50
            _br_clr_res_m = 1.0 - float(mon_clear_lv82.lightning_res)
            # Single-target boss: 1 projectile hits boss per Arc trigger + Living Conduit bolts (3 bolts/conduit);
            # Pack clear: 5 projectiles x 6 chains fan across packs!
            _br_boss_dps = (_br_arc_raw * _br_trig_s * 0.70 + _br_bolt_raw * 2.0) * _br_boss_res_m
            _br_clr_dps = (_br_arc_raw * _br_trig_s * 1.45 + _br_bolt_raw * 3.0) * _br_clr_res_m
            _br_tsoatha_frac = (0.30 * _wb_weapon_base_light / max(1.0, _wb_weapon_tot)) if _br_has_tsoatha else 0.0
            if _br_tsoatha_frac > 0.0:
                _boss_mult_extra *= 1.0 + _br_tsoatha_frac * _br_boss_res_m
                _clear_mult_extra *= 1.0 + _br_tsoatha_frac * _br_clr_res_m
            _boss_add_dps += _br_boss_dps
            _clear_add_dps += _br_clr_dps
            _warband_summary = {
                "active": True,
                "warband": "brinerot",
                "skill": "Conduit of the Stormy Seas",
                "level": _wb_lv,
                "arc_ad_pct": _br_row["arc_pct"],
                "bolt_ad_pct": _br_row["bolt_pct"],
                "brinerot_arc_conduits": _br_conduits,
                "chains": _br_chains,
                "lightning_strikes": _br_has_ls,
                "the_storm_lord": _br_has_storm,
                "tsoathas_blessing": _br_has_tsoatha,
                "boss_add_dps": round(_br_boss_dps),
                "clear_add_dps": round(_br_clr_dps),
            }
        elif _warband_eff == "mutewind":
            # `Tempest_of_the_Snowy_Peaks.txt` (`other.lua:MutewindTempestPlayer`/`MutewindTempestSnowballPlayer`):
            # 6s CD, 10s dur, 10 hits/Tempest (Slam = 2 hits); triggers Ice Burst (`326%` AD @Lv20, 100% Phys->Cold, 1m radius).
            # `Myriad Flurry` (`40578`): Create 3 Tempests with 40% less Durability (3 x 6 = 18 total hits).
            # `Avalanche` (`26959`): Tempests destroyed by Projectiles Trigger Icy Slam (Ice Burst `326%` AD Cold within 4m).
            # `One with Winter` (`54987`): Freeze can be Consumed +1 times before removal.
            # `Mountain's Favour` (`38214`): Gain added Cold Attack dmg equal to 30% of thrown weapon's local Cold dmg.
            _mw_ice_pct = float(WARBAND_MUTEWIND_TBL[_wb_lv])
            _mw_has_flurry = "40578" in asc_set_init
            _mw_has_avalanche = "26959" in asc_set_init
            _mw_has_winter = "54987" in asc_set_init
            _mw_has_mountain = "38214" in asc_set_init
            _mw_tempests = 3 if _mw_has_flurry else 1
            _mw_total_durability = 18.0 if _mw_has_flurry else 10.0
            _mw_inc_cold = 1.0 + (_wb_inc_all + tst["inc_cold"] + tst["inc_ele"]) / 100.0
            # Check if build actively triggers Tempest via Slams (`Fangs of Agnar`) or Projectiles (`Seething Metal`,
            # `Rain of Steel`, `Blood Waves` / `Sand Disks` / `Slicing Winds`!)
            _mw_has_slam = (bp.clear_skill_mode or "").strip().lower() == "fangs_of_agnar"
            _mw_has_proj = bool(
                use_seething_metal_reserved or bp.use_rain_of_steel or bp.use_slicing_winds or bp.use_sandblast
            )
            # Honest Ice Burst trigger rate:
            # - With Slam (`Fangs of Agnar`) or Projectile + Avalanche: ~1.5-2.5 Ice Bursts/s across 3 Tempests (capped by 18/6s=3/s).
            # - With Strike-only Cyclone/Worldcutter (Sand Scour/Sandblast/Blood Waves only): modest ~0.8/s.
            if _mw_has_slam:
                _mw_bursts_boss_s = min(_mw_total_durability / 6.0, 1.8 if _mw_has_flurry else 0.9)
                _mw_bursts_clr_s = min(_mw_total_durability / 6.0, 2.2 if _mw_has_flurry else 1.1)
            elif _mw_has_proj and _mw_has_avalanche:
                _mw_bursts_boss_s = min(_mw_total_durability / 6.0, 1.5 if _mw_has_flurry else 0.75)
                _mw_bursts_clr_s = min(_mw_total_durability / 6.0, 2.0 if _mw_has_flurry else 1.0)
            else:
                _mw_bursts_boss_s = 0.75 if _mw_has_flurry else 0.40
                _mw_bursts_clr_s = 1.10 if _mw_has_flurry else 0.55
            _mw_ice_raw = (
                _wb_weapon_tot * (_mw_ice_pct / 100.0) * _mw_inc_cold * crit_mult * hit_chance * float(clr_rage_more)
            )
            _mw_boss_res_m = 1.50 if uses_rakiata_wc else (1.0 - 0.50)
            _mw_clr_res_m = 1.0 - float(mon_clear_lv82.cold_res)
            _mw_boss_dps = _mw_ice_raw * _mw_boss_res_m * _mw_bursts_boss_s
            _mw_clr_dps = _mw_ice_raw * _mw_clr_res_m * _mw_bursts_clr_s
            # Mountain's Favour (`38214`): +30% of thrown Set III weapon's local Cold damage (honest 0% if pure Phys sword!).
            _mw_local_cold_avg = min(150.0, _wb_weapon_base_cold) if _wb_wep3.name == "Agnar" else _wb_weapon_base_cold
            _mw_mountain_frac = (0.30 * _mw_local_cold_avg / max(1.0, _wb_weapon_tot)) if _mw_has_mountain else 0.0
            if _mw_mountain_frac > 0.0:
                _boss_mult_extra *= 1.0 + _mw_mountain_frac * _mw_boss_res_m
                _clear_mult_extra *= 1.0 + _mw_mountain_frac * _mw_clr_res_m
            _boss_add_dps += _mw_boss_dps
            _clear_add_dps += _mw_clr_dps
            _warband_summary = {
                "active": True,
                "warband": "mutewind",
                "skill": "Tempest of the Snowy Peaks",
                "level": _wb_lv,
                "thrown_weapon": f"{_wb_wep3.name} ({_wb_wep3.base_name})",
                "ice_burst_ad_pct": _mw_ice_pct,
                "tempest_count": _mw_tempests,
                "myriad_flurry": _mw_has_flurry,
                "avalanche": _mw_has_avalanche,
                "one_with_winter": _mw_has_winter,
                "mountains_favour": _mw_has_mountain,
                "mountain_cold_bonus_pct": round(_mw_mountain_frac * 100.0, 2),
                "boss_add_dps": round(_mw_boss_dps),
                "clear_add_dps": round(_mw_clr_dps),
            }
        if _warband_summary.get("active"):
            _warband_summary["thrown_weapon"] = f"{_wb_wep3.name} ({_wb_wep3.base_name})"
            _warband_summary["throw_time_mult"] = round(_wb_time_mult, 4)

    # The Taming (`ModItemExclusive.lua:2930,2934`, `poe2db.tw/us/The_Taming`):
    # (25-50)% chance each for Wind Skills (`Cyclone`, NOT `Worldcutter` or `Eviscerate`) to count as boosted by
    # Ignited/Shocked/Chilled Ground + (10-20)% increased Damage for each type of Elemental Ailment on Enemy.
    # Honest P0 #3 model:
    # - True expected distinct elemental ailments from 3 independent chances p_i = `sum(p_i) = 3 * p` (~1.35 @45%,
    #   NOT `2.5 * p_any_gnd` ~2.09!).
    # - NEVER smuggle a hidden `_taming_shock_m` multiplier when `boss_shock_uptime_exp == 0.0` (nor double-count
    #   when Shock is already modeled inside `exp_res`).
    # - Apply Wind-skill Elemental Ground `+50% Gain as Extra Ele` strictly to Cyclone's actual DPS share on bosses
    #   and ONLY when clearing with Cyclone (NOT non-Wind `Eviscerate`!).
    _taming_std_m = 1.0
    _taming_exp_m = 1.0
    _taming_detail: dict[str, object] = {"active": False}
    if has_the_taming:
        _taming_p_any_gnd = 1.0 - (1.0 - taming_ground_p) ** 3  # Prob Cyclone gets >=1 elemental coating
        # Expected distinct Elemental Ailments on boss from 3 independent Wind ground chances (Ignite/Shock/Chill):
        _taming_exp_ailments_boss = 3.0 * taming_ground_p  # Exact sum(p_i): 1.35 @45%, 1.20 @40%
        _taming_inc_per_ail = float(gg.get("inc_dmg_per_ele_ailment", 0.0))
        _taming_ail_inc_boss = _taming_inc_per_ail * _taming_exp_ailments_boss
        _boss_inc_pool_taming = max(
            100.0,
            100.0 + inc_common + tst["inc_phys"] + (tst["inc_phys_while_herald_of_blood"] if hob_active else 0.0),
        )
        _taming_inc_ratio_boss = 1.0 + _taming_ail_inc_boss / _boss_inc_pool_taming
        # Actual Cyclone boss DPS share (never over-credit Worldcutter, Bleed, or Sandblast with +50% Wind Extra Ele!)
        _exp_ss_tot = max(1.0, float(exp_res.get("steady_state_dps", 1.0)))
        _exp_non_cyc = (
            float(exp_res.get("wc_dps", 0.0)) + float(exp_res.get("bleed_dps", 0.0)) + float(exp_res.get("sb_dps", 0.0))
        )
        _taming_cyc_share = max(0.0, min(1.0, (_exp_ss_tot - _exp_non_cyc) / _exp_ss_tot))
        _taming_std_res_m = 1.0 if enemies_zero_ele_res else 0.50
        _taming_exp_res_m = 1.0 if enemies_zero_ele_res else 0.25
        # Strictly ZERO hidden Shock multiplier when boss_shock_uptime == 0.0 (and never double-count existing Shock).
        _taming_shock_m = 1.0
        _taming_std_m = _taming_inc_ratio_boss * (
            1.0 + _taming_cyc_share * 0.50 * _taming_p_any_gnd * _taming_std_res_m
        )
        _taming_exp_m = _taming_inc_ratio_boss * (
            1.0 + _taming_cyc_share * 0.50 * _taming_p_any_gnd * _taming_exp_res_m
        )
        _clr_inc_pool_taming = max(
            100.0,
            100.0
            + inc_clear_common
            + clear_stats["inc_phys"]
            + (clear_stats["inc_phys_while_herald_of_blood"] if hob_active else 0.0),
        )
        _clr_mode_taming = str(bp.clear_skill_mode or "cyclone").strip().lower()
        if _clr_mode_taming == "cyclone":
            _taming_exp_ailments_clr = 3.0 * taming_ground_p
            _taming_clr_inc_ratio = 1.0 + (_taming_inc_per_ail * _taming_exp_ailments_clr) / _clr_inc_pool_taming
            _taming_clr_res_m = 1.0 if enemies_zero_ele_res else 0.85
            _taming_clr_m = _taming_clr_inc_ratio * (1.0 + 0.50 * _taming_p_any_gnd * _taming_clr_res_m)
        elif _clr_mode_taming == "infernal_step":
            # Infernal Step is NOT a Wind skill, but Oro's Sacrifice always Ignites Full Life (1 elemental ailment).
            _taming_exp_ailments_clr = 1.0
            _taming_clr_m = 1.0 + (_taming_inc_per_ail * _taming_exp_ailments_clr) / _clr_inc_pool_taming
        else:
            # Non-Wind clear skills (e.g. Eviscerate, Blade Plunge, Rain of Steel): 0 Wind ground boost!
            # Only credit elemental ailments actually applied by non-Taming sources (e.g. Berek/Wake/Blade Conduit).
            _taming_exp_ailments_clr = (1.0 if (clr_has_bereks or has_wake_of_destruction or clr_use_bc) else 0.0) + (
                1.0 if has_flamewalker else 0.0
            )
            _taming_clr_m = 1.0 + (_taming_inc_per_ail * _taming_exp_ailments_clr) / _clr_inc_pool_taming
        _clear_mult_extra *= _taming_clr_m
        _taming_detail = {
            "active": True,
            "ground_chance_per_element": round(taming_ground_p, 4),
            "expected_ele_ailments_boss": round(_taming_exp_ailments_boss, 4),
            "expected_ele_ailments_clear": round(_taming_exp_ailments_clr, 4),
            "inc_dmg_per_ele_ailment": round(_taming_inc_per_ail, 1),
            "boss_inc_pool": round(_boss_inc_pool_taming, 1),
            "boss_cyc_dps_share": round(_taming_cyc_share, 4),
            "hidden_shock_mult": _taming_shock_m,
            "boss_std_mult": round(_taming_std_m, 4),
            "boss_exp_mult": round(_taming_exp_m, 4),
            "clear_mult": round(_taming_clr_m, 4),
            "clear_skill_is_wind": bool(_clr_mode_taming == "cyclone"),
        }

    # Gladiator's Prowess (`Gladiators_Prowess.txt`, `act_str.lua:24870-24950:GladiatorsProwessPlayer`):
    # STRICTLY `SkillType.DualWieldOnly` (illegal on single 2H Sword; legal only on Giant's Blood DW 2H Swords!).
    # Priority-1 stats (`act_str.lua:24888`): `additionalAttackTime = 0.45`, `baseMultiplier = 1.56` @Lv20, Mana 62.
    # Deterministic cast-time savings: replaces 2 separate stance refreshes (`Bloodied Blade` + `Sand Scour`) with
    # 1 cast (`gp_cast_s = 0.45 + 1.0 / dw_aps`) on a 6.0s stance refresh cycle when BOTH stances are used!
    _gladiators_prowess_active = bool(bp.use_gladiators_prowess and is_dw)
    _gp_detail: dict[str, object] = {"active": False}
    if _gladiators_prowess_active:
        _gp_aps_boss = max(0.5, float(agg["weapon_aps"]) * (1.0 + tot_inc_as / 100.0))
        _gp_aps_clr = max(0.5, float(agg["weapon_aps"]) * (1.0 + clr_cyc_as_src / 100.0))
        _gp_cast_boss_s = 0.45 + 1.0 / _gp_aps_boss
        _gp_cast_clr_s = 0.45 + 1.0 / _gp_aps_clr
        _dual_stance_boss = bool(bp.use_bloodied_blade and bp.use_sand_scour)
        _bb_ss_two_casts_s = M.skill_base_attack_time_s(
            "Bloodied Blade", agg["weapon_aps"], max(0.5, 1.0 + tot_inc_as / 100.0)
        ) + M.skill_base_attack_time_s("Sand Scour", agg["weapon_aps"], max(0.5, 1.0 + tot_inc_as / 100.0))
        _gp_boss_saved_s = max(0.0, _bb_ss_two_casts_s - _gp_cast_boss_s) if _dual_stance_boss else 0.0
        _gp_boss_mult = 1.0 + (_gp_boss_saved_s / 6.0)
        # On clear, entering Blood+Sand simultaneously in 1 Frenzy spend adds the secondary stance's wave/disk fraction
        # minus the single `gp_cast_clr_s` overhead per 6.0s stance window (only when map stance is active!).
        _gp_clr_mult = (
            max(0.95, (1.0 + 0.10) * (6.0 / (6.0 + _gp_cast_clr_s)))
            if (eff_map_stance in ("blood", "sand") and map_stance_active)
            else 1.0
        )
        _boss_mult_extra *= _gp_boss_mult
        _clear_mult_extra *= _gp_clr_mult
        _gp_detail = {
            "active": True,
            "cast_boss_s": round(_gp_cast_boss_s, 3),
            "boss_saved_s_per_6s": round(_gp_boss_saved_s, 3),
            "boss_mult": round(_gp_boss_mult, 4),
            "clear_mult": round(_gp_clr_mult, 4),
        }

    # 3rd Weapon Set (`Manifold Master` `50042`) Dual `Greentusk` + `Engage` (`ModItemExclusive.lua:6378-6379`,
    # `act_str.lua:24277-24460:EngagePlayer`, `Bases/sword.lua:39-47:Sanctuary Sword`, `Keywords.txt:4144-4152`):
    # ALL bossing swaps, Rage clamping, Engage Life costs, Dual Greentusk hits, and chronological 4.0s Parried
    # windows (`2.0s` base + `2x 1.0s` global `parry_duration_ms_+`, `3.75s` usable after `0.25s` swap) are executed
    # natively INSIDE `eval_profile` / `_build_and_trace_stream` and `run_wc_resource_sim` (ZERO post-hoc multiplier!).
    _ws3_greentusk_detail: dict[str, object] = {"active": False}
    if _ws3_greentusk_active:
        _eng_cast_s = 1.0 / max(1.0, _eng_boss_aps)
        _parried_eff_s = max(0.0, _GREENTUSK_PARRIED_DUR_S - _ws3_swap_s)
        _eng_casts_48 = int(_ws3_diag_exp.get("eng_casts", 0))
        _ws3_swaps_48 = int(_ws3_diag_exp.get("ws3_swaps", 0))
        _ws3_swap_ts = list(_ws3_diag_exp.get("ws3_swap_times") or ())
        _ttk_exp_ws3 = float(exp_res.get("ttk_s", 0.0))
        _ws3_swaps_ttk = (
            sum(1 for _st in _ws3_swap_ts if float(_st) <= _ttk_exp_ws3 + 1e-9)
            if _ws3_swap_ts and _ttk_exp_ws3 > 0.0
            else _ws3_swaps_48
        )
        _wc_parried_n = int(_ws3_diag_exp.get("wc_parried_casts", 0))
        _wc_tot_n = max(1, int(_ws3_diag_exp.get("wc_total_casts", mc_exp.get("wc_casts", 1))))
        _parried_hits_n = int(_ws3_diag_exp.get("parried_atk_hits", 0))
        _tot_hits_n = max(1, int(_ws3_diag_exp.get("tot_non_eng_atk_hits", 1)))
        _ws3_greentusk_detail = {
            "active": True,
            "chronological": True,
            "engage_supports": list(_eng_sups_tup),
            "engage_base_gem_lv": _eng_base_gem_lv,
            "engage_lv": _eng_lv,
            "engage_base_mana": round(_eng_base_mana, 1),
            "engage_cost_mult": round(_eng_cost_mult, 2),
            "engage_cost": round(_eng_cost, 1),
            "engage_life_cost": round(_eng_life_cost, 1),
            "frenzy_gain_on_boss": _eng_frenzy_gain,
            "greentusk_local_phys_avg": _GREENTUSK_LOCAL_PHYS_AVG,
            "greentusk_local_aps": round(_GREENTUSK_LOCAL_APS, 3),
            "engage_aps": round(_eng_boss_aps, 3),
            "engage_clear_aps": round(_eng_clear_aps, 3),
            "engage_cast_s": round(_eng_cast_s, 3),
            "swap_overhead_s": round(_ws3_swap_s, 3),
            "parried_eff_s": round(_parried_eff_s, 3),
            "ws3_max_rage": round(ws3_max_rage, 1),
            "ws3_rage_clamped_swaps": int(_ws3_diag_exp.get("ws3_rage_clamped", 0)),
            "boss_engage_casts_48cyc": _eng_casts_48,
            "boss_weapon_swaps_48cyc": _ws3_swaps_48,
            "boss_weapon_swaps_to_ttk": int(_ws3_swaps_ttk),
            "wc_parried_casts": _wc_parried_n,
            "wc_total_casts": int(_ws3_diag_exp.get("wc_total_casts", 0)),
            "wc_parry_covered": bool(_wc_parried_n > 0),
            "wc_parry_coverage_frac": round(_wc_parried_n / _wc_tot_n, 4),
            "mean_wc_arrival_after_ws2_s": float(_ws3_diag_exp.get("mean_wc_arrival_after_ws2_s", 0.0)),
            "min_wc_arrival_after_ws2_s": float(_ws3_diag_exp.get("min_wc_arrival_after_ws2_s", 0.0)),
            "max_wc_arrival_after_ws2_s": float(_ws3_diag_exp.get("max_wc_arrival_after_ws2_s", 0.0)),
            "parried_hit_frac": round(_parried_hits_n / _tot_hits_n, 4),
            "parried_consumed_by_bb_48cyc": int(_ws3_diag_exp.get("parried_consumed_by_bb", 0)),
            "ancestral_advantage": {
                "socketed": _eng_has_ancestral_adv,
                "cooldown_s": 2.0,
                "duration_s": 8.0,
                "boss_procs": int(_ws3_diag_exp.get("aa_boss_procs", 0)),
                "boss_consumed_by_strike": int(_ws3_diag_exp.get("aa_boss_consumed", 0)),
                "boss_blocked_conditional_strike": int(_ws3_diag_exp.get("aa_boss_blocked_cond", 0)),
                "boss_expired_unused": int(_ws3_diag_exp.get("aa_boss_expired", 0)),
                "boss_single_target_mult": 1.0,
                "eviscerate_echo_legal": False,
                "priority1_note": (
                    "Keywords.txt:1827-1834 & 7820-7828, CalcSetup.lua:1029-1031: Ancestrally Boosted Strikes "
                    "summon 2 spirits that Echo (+2 AdditionalStrikeTarget, 0% single-target boss overlap); "
                    "Conditional Skills (Eviscerate, Worldcutter+Combo Finisher II) cannot be Echoed."
                ),
            },
        }
        _b_set_list = list(manual_actions_out["bossing"].get("setup_actions") or ())
        if _eng_casts_48 > 0 and not any(isinstance(x, dict) and x.get("skill") == "Engage" for x in _b_set_list):
            _b_set_list.append(
                {
                    "skill": "Engage",
                    "role": (
                        f"Set III Dual Greentusk (Manifold Master) -> {_eng_frenzy_gain} Frenzy + "
                        f"Parried (+50% more Attack dmg for {_parried_eff_s:.2f}s)"
                    ),
                    "casts_48cyc": _eng_casts_48,
                    "avg_cadence_s": round(tot_t_mc / max(1, _eng_casts_48), 2),
                }
            )
        manual_actions_out["bossing"]["setup_actions"] = _b_set_list
        manual_actions_out["bossing"]["setup_button_count"] = len(_b_set_list)
        manual_actions_out["bossing"]["total_combat_buttons"] = 2 + len(_b_set_list)
        manual_actions_out["bossing"]["weapon_swaps_per_boss_fight"] = int(_ws3_swaps_ttk)

    # The Coming Calamity (`poe2db.tw/us/The_Coming_Calamity`): Lv14 Heralds pay NORMAL Spirit reservation;
    # credit Herald damage scaling strictly proportional to actually reserved granted Heralds (0 if none reserved)!
    # 0% Enemy Elemental Resistances in Presence is already applied inside `eval_damage_hit` via `enemies_zero_ele_res`.
    if has_coming_calamity and _cc_active_heralds > 0:
        _cc_her_m = 1.0 + float(gg.get("inc_herald_dmg", 80.0)) / 100.0
        _clear_mult_extra *= 1.0 + 0.14 * (_cc_active_heralds / 3.0) * _cc_her_m

    # MAA Formative Years -> Slumborn Cunning (`52303`, `other.lua:42133-42210`, `Sand_of_the_Dunes.txt`):
    # Triggers 1 stationary 1.5m Sand Disk (58% AD @Lv20, 0.15s hit interval, 1.4s dur = 9 ticks, cannot_stun)
    # ONLY when you Heavy Stun a target! Negligible on 1-shot map packs; only meaningful on high-HP rares/bosses
    # where Heavy Stun actually occurs (NO unmodeled unconditional 1.08x clear multiplier!).
    _has_sand_disks = bool(is_maa and ("30726" in asc_set_init) and bp.formative_years == "slumborn")
    _sd_clear_triggers_s = 0.0
    _sd_boss_triggers_s = 0.0
    _sd_clear_dps = 0.0
    _sd_boss_dps_std = 0.0
    _sd_boss_dps_exp = 0.0
    if _has_sand_disks:
        _sd_lv = max(1, min(20, int(other_base_lv)))
        _sd_ad_pct = SAND_OF_THE_DUNES_AD_PCT[_sd_lv]
        _sd_ticks = 9.0  # 1.4s / 0.15s = 9 ticks (`other.lua:42191-42193`)
        _sd_boss_hit_std = float(
            eval_damage_hit(
                _sd_ad_pct,
                1.0,
                float(mon_lv82.armour),
                0.50,
                False,
                False,
                is_boss=True,
                bloodwell_extra_phys_pct=_bw_boss_extra_phys_pct_saved,
            )
        )
        _sd_boss_hit_exp = float(
            eval_damage_hit(
                _sd_ad_pct,
                1.0,
                float(mon_lv82.armour),
                0.75,
                False,
                False,
                is_boss=True,
                bloodwell_extra_phys_pct=_bw_boss_extra_phys_pct_saved,
            )
        )
        _sd_clr_hit = float(
            eval_damage_hit(
                _sd_ad_pct,
                1.0,
                float(mon_clear_lv82.armour),
                0.0,
                False,
                False,
                is_boss=False,
                use_ws1=use_ws1_clear,
                bloodwell_extra_phys_pct=_bw_clear_extra_phys_pct,
                clear_killed_dmg_add=clr_killed_dmg_add,
                hit_chance_override=hit_chance_clear,
            )
        )
        # Pinnacle boss: escalating Heavy Stun threshold -> ~1.5 Heavy Stuns across a 32M fight (~100% overlap while boss is stunned).
        _boss_ttk_ref = max(6.0, float(exp_res.get("ttk_s", 20.0)))
        _sd_boss_triggers_s = min(0.10, 1.5 / _boss_ttk_ref)
        _sd_boss_dps_std = _sd_boss_hit_std * _sd_ticks * _sd_boss_triggers_s
        _sd_boss_dps_exp = _sd_boss_hit_exp * _sd_ticks * _sd_boss_triggers_s

    # Absent Amulet 0-Spirit Cast on Critical + Comet (Chase!)
    _coc_comet_dps = 0.0
    if use_coc_comet:
        _coc_cd = max(0.15, (0.50 + _flat_cd_delta_s) / max(0.5, 1.0 + _tot_inc_cdr_all / 100.0))
        _coc_comet_dps = (
            1850.0
            * (1.0 + (tst["inc_cold"] + tst["inc_ele"] + tst["inc_generic_dmg"]) / 100.0)
            * (1.0 / max(0.35, _coc_cd))
            * 0.65
        )
        _boss_add_dps += _coc_comet_dps
        _clear_add_dps += _coc_comet_dps * 1.40

    # Clear-only explosive mechanics (`Herald of the Royal Queen`, `Trampletoe`, `Venopuncture`, `Flamewalker`,
    # `Valako's Charge`, `Headhunter` mapping-only!).
    # Skill-specific Cyclone supports (`Fan The Flames II`, `Haemocrystals`, `Tear`, `Sevira's Devotion`) apply
    # STRICTLY to Cyclone (NEVER via shared `_clear_mult_extra` onto `Eviscerate` or `Infernal Step`!).
    _tear_on_kill_m = 1.50 if _has_tear_sup else 1.0
    _royal_queen_bonus_frac = (0.14 * clr_phys_share * _tear_on_kill_m) if has_herald_royal_queen else 0.0
    _trampletoe_bonus_frac = (
        (0.18 * _tear_on_kill_m) if _has_trampletoe else ((0.08 * _tear_on_kill_m) if _has_legacy_trampletoe else 0.0)
    )
    _venopuncture_bonus_frac = (0.10 * clr_bleed_apply_p * _tear_on_kill_m) if _has_venopuncture else 0.0
    _cyc_only_clear_mult = (
        (1.14 if _has_fan_the_flames else 1.0)
        * (1.12 if _has_haemocrystals else 1.0)
        * (1.10 if ("Sevira's Devotion" in _cyc_sup_set_all) else 1.0)
    )
    if _has_sevira_devotion:
        _boss_mult_extra *= 1.05
    if _has_valako:
        _clear_mult_extra *= 1.08
    if _has_headhunter:
        # Headhunter steals Rare mods while mapping (STRICTLY 0% Boss DPS credit on pinnacle bosses with no Rares!).
        _clear_mult_extra *= 1.22
        clear_walk_ms += 20.0
        clear_cyc_ms += 15.0
    if _has_meginord and (use_war_banner or use_defiance_banner or use_dread_banner):
        # Meginord's Girdle (+10 Glory/s during Life Flasks): strictly stat-only, ZERO B/C/E credit!
        _boss_mult_extra *= 1.03

    # Priority-1 Worldcutter channel Light Stun & hit-tanking safety (`CalcDefence.lua:2727-2810`,
    # `Data/Misc.lua:48-49`, `Worldcutter.txt:64` +100% Stun Threshold at 20Q):
    _wc_rel_exp = exp_res.get("worldcutter_release") or {}
    wc_channel_s = float(_wc_rel_exp.get("first_channel_s") or 0.0)
    if wc_channel_s <= 0.0:
        _wc_eff_as_fb = max(
            0.35,
            (1.0 + (tot_inc_as + wc_chan_spd + rigwald_wc_pen) / 100.0) * heavy_swing_as_m,
        )
        wc_channel_s = M.skill_base_attack_time_s("Worldcutter", agg["weapon_aps"], _wc_eff_as_fb)
    wc_channel_s = round(wc_channel_s, 3)
    _item_armour_sum = sum(
        float(it.computed_local.get("armour", 0.0))
        for it in items
        if it.slot in ("Helm1", "BodyArmour1", "Gloves1", "Boots1", "Offhand1", "Offhand2")
    )
    _avg_rage_wc = float(exp_res.get("avg_rage", max_rage * 0.5)) if max_rage > 0 else 0.0
    _wc_st_base = (
        max_life
        + tst.get("flat_stun_threshold", 0.0)
        + tst.get("stun_threshold_per_str", 0.0) * tot_str
        + tst.get("stun_threshold_per_dex", 0.0) * tot_dex
        + gg.get("stun_threshold", 0.0)
        + _item_armour_sum * (tst.get("stun_threshold_pct_item_armour", 0.0) / 100.0)
    )
    _wc_st_inc = (
        tst.get("inc_stun_threshold", 0.0)
        + tst.get("inc_stun_threshold_channelling", 0.0)
        + (tst.get("inc_stun_threshold_empowered", 0.0) if bp.use_icry else 0.0)
        + tst.get("inc_stun_threshold_per_rage", 0.0) * _avg_rage_wc
        + float(wc_stun_thresh_q)
    )
    wc_stun_thresh = round(_wc_st_base * (1.0 + _wc_st_inc / 100.0), 1)
    _wc_bench_raw = 2500.0
    _wc_dp_bench = M.DefenceProfile(
        life=max(1.0, float(max_life)),
        energy_shield=max(0.0, float(static_es_for_hits)),
        armour=max(0.0, float(armour)),
        armour_applies_to_ele_pct=max(0.0, float(def_sum.armour_applies_to_ele_pct)),
        flat_dr={"physical": max(0.0, min(0.90, float(pdr_pct_val) / 100.0))},
        fire_res=max(-1.0, min(0.90, net_fire / 100.0)),
        cold_res=max(-1.0, min(0.90, net_cold / 100.0)),
        lightning_res=max(-1.0, min(0.90, net_light / 100.0)),
        chaos_res=max(-1.0, min(0.90, net_chaos / 100.0)),
    )
    _wc_conv_p = {"physical": {"fire": max(0.0, min(1.0, ptaf_pct_val / 100.0))}} if ptaf_pct_val > 1e-6 else None
    _wc_mit_full = M.mitigate_shifted_hit(
        _wc_bench_raw, "physical", _wc_dp_bench, hit_conversions=_wc_conv_p, enemy_pen_pct=3.0
    )
    _wc_phys_taken_full = (
        float(_wc_mit_full.components["physical"].taken) if "physical" in _wc_mit_full.components else 0.0
    )
    _wc_non_phys_taken_full = max(0.0, float(_wc_mit_full.taken) - _wc_phys_taken_full)
    _wc_defl_p = min(1.0, max(0.0, float(def_sum.deflect_chance) + (0.25 if eff_bait_and_switch else 0.0)))
    _wc_defl_scale = 1.0 - max(0.0, min(1.0, deflect_eff_pct / 100.0))
    _wc_unwavering = tst.get("unwavering_stance", 0.0) > 0.5
    _wc_ls_full = compute_monster_melee_light_stun_chance(
        _wc_phys_taken_full,
        _wc_non_phys_taken_full,
        wc_stun_thresh,
        unwavering_stance=_wc_unwavering,
        es_above_hit=(static_es_for_hits > float(_wc_mit_full.taken)),
    )
    _wc_ls_defl = compute_monster_melee_light_stun_chance(
        _wc_phys_taken_full * _wc_defl_scale,
        _wc_non_phys_taken_full * _wc_defl_scale,
        wc_stun_thresh,
        unwavering_stance=_wc_unwavering,
        es_above_hit=(static_es_for_hits > float(_wc_mit_full.taken) * _wc_defl_scale),
    )
    _wc_ls_p = (1.0 - _wc_defl_p) * _wc_ls_full + _wc_defl_p * _wc_ls_defl
    wc_light_stun_chance_pct = round(_wc_ls_p * 100.0, 2)
    _boss_immob_frac = 0.22 if bp.use_sand_scour else 0.12
    _p_hit_lands = (1.0 - min(0.95, max(0.0, float(combat_evade_chance)))) * (
        1.0 - min(0.75, max(0.0, float(block_chance_pct) / 100.0))
    )
    _wc_exp_hits = (wc_channel_s / 1.6) * _p_hit_lands * (1.0 - _boss_immob_frac)
    _wc_p_cancel = 1.0 - (1.0 - _wc_ls_p) ** max(0.0, _wc_exp_hits)
    _wc_long_chan_m = 1.0 / (1.0 + max(0.0, wc_channel_s - 2.0) * 0.25)
    wc_effective_landing_mult = round(max(0.65, 1.0 - _wc_p_cancel) * _wc_long_chan_m, 4)
    _wc_share_frac = max(
        0.0, min(1.0, float(exp_res.get("wc_dps_share_high_life", exp_res.get("wc_dps_share", 0.0))) / 100.0)
    )
    _wc_stun_boss_scale = 1.0 - _wc_share_frac * (1.0 - wc_effective_landing_mult)
    if _wc_stun_boss_scale < 1.0 - 1e-9:
        _boss_mult_extra *= _wc_stun_boss_scale

    if (
        _boss_mult_extra != 1.0
        or _taming_std_m != 1.0
        or _taming_exp_m != 1.0
        or _boss_add_dps > 0.0
        or _sd_boss_dps_std > 0.0
        or _sd_boss_dps_exp > 0.0
    ):
        _tot_add_std = _boss_add_dps + _sd_boss_dps_std
        _tot_add_exp = _boss_add_dps + _sd_boss_dps_exp
        _std_m = _boss_mult_extra * _taming_std_m
        _exp_m = _boss_mult_extra * _taming_exp_m
        _new_std_eff = round(float(std_res["eff_dps_32m"]) * _std_m + _tot_add_std)
        _new_exp_eff = round(float(exp_res["eff_dps_32m"]) * _exp_m + _tot_add_exp)
        std_res = {
            **std_res,
            "eff_dps_32m": _new_std_eff,
            "ttk_s": round(32_000_000.0 / max(1.0, float(_new_std_eff)), 2),
            "steady_state_dps": round(float(std_res["steady_state_dps"]) * _std_m + _tot_add_std),
            **(
                {
                    "steady_state_dps_high_life": round(
                        float(std_res["steady_state_dps_high_life"]) * _std_m + _tot_add_std
                    )
                }
                if "steady_state_dps_high_life" in std_res
                else {}
            ),
            **(
                {
                    "steady_state_dps_low_life": round(
                        float(std_res["steady_state_dps_low_life"]) * _std_m + _tot_add_std
                    )
                }
                if "steady_state_dps_low_life" in std_res
                else {}
            ),
        }
        exp_res = {
            **exp_res,
            "eff_dps_32m": _new_exp_eff,
            "ttk_s": round(32_000_000.0 / max(1.0, float(_new_exp_eff)), 2),
            "steady_state_dps": round(float(exp_res["steady_state_dps"]) * _exp_m + _tot_add_exp),
            **(
                {
                    "steady_state_dps_high_life": round(
                        float(exp_res["steady_state_dps_high_life"]) * _exp_m + _tot_add_exp
                    )
                }
                if "steady_state_dps_high_life" in exp_res
                else {}
            ),
            **(
                {
                    "steady_state_dps_low_life": round(
                        float(exp_res["steady_state_dps_low_life"]) * _exp_m + _tot_add_exp
                    )
                }
                if "steady_state_dps_low_life" in exp_res
                else {}
            ),
            "wc_dps": round(float(exp_res.get("wc_dps", 0.0)) * _wc_stun_boss_scale),
        }
    _cyc_tot_clear_m = _clear_mult_extra * _cyc_only_clear_mult
    if _cyc_tot_clear_m != 1.0 or _clear_add_dps > 0.0:
        clear_dps = clear_dps * _cyc_tot_clear_m + _clear_add_dps
    pack_clear_mult = (
        1.0
        + hob_clear_bonus_frac * _tear_on_kill_m
        + hoa_clear_bonus_frac
        + _royal_queen_bonus_frac
        + _trampletoe_bonus_frac
        + _venopuncture_bonus_frac
    )
    pack_clear_dps = clear_dps * pack_clear_mult

    # 3. Open Late & Chase Clearing Modes (`cyclone` | `eviscerate` | `infernal_step` | `blade_plunge` | `rain_of_steel` | `fangs_of_agnar`)
    # Worldcutter remains the required bossing skill on WS2!
    _clear_skill_mode = (bp.clear_skill_mode or "cyclone").strip().lower()
    if _clear_skill_mode not in (
        "cyclone",
        "eviscerate",
        "infernal_step",
        "blade_plunge",
        "rain_of_steel",
        "fangs_of_agnar",
    ):
        _clear_skill_mode = "cyclone"
    _clear_skill_detail: dict[str, object] = {"mode": _clear_skill_mode}
    _eviscerate_active = False
    _infernal_step_active = False
    _blade_plunge_active = False
    _rain_of_steel_clear_active = False
    _fangs_of_agnar_active = False
    _eff_clear_radius_m = float(clear_cyc_radius_m)

    # Precompute Rending Dash exact level-dependent CD (`act_str.lua:RendingDashPlayer`: 4.90s..4.10s..3.60s)
    # Strictly isolate Set I CDR (`clr_inc_cdr + clr_pinpoint_cdr`) — NEVER borrow Set II `Authority` (`20397`)!
    _rd_base_lv = {"early": 17, "mid": 19, "late": 19, "chase": 20}[tier_norm]
    _rd_lv = max(1, min(35, int(_rd_base_lv + melee_plus + sword_plus + all_plus)))
    _rd_base_cd_s = float(RENDING_DASH_CD[_rd_lv])
    _rd_sups_set = set(bp.rd_supports or ())
    _rd_cdr_pct = (
        clr_inc_cdr
        + clr_pinpoint_cdr
        + (40.0 if "Cooldown Recovery II" in _rd_sups_set else (30.0 if "Cooldown Recovery I" in _rd_sups_set else 0.0))
    )
    _rd_eff_cd_s = max(0.10, (_rd_base_cd_s + _flat_cd_delta_s) / max(0.5, 1.0 + _rd_cdr_pct / 100.0))

    _ev_frenzy_spent_s = 0.0
    _ev_frenzy_surplus_s = 0.0
    if _clear_skill_mode == "eviscerate":
        # Priority-1 GGPK `act_str.lua:EvisceratePlayer` (T11 1H/2H Sword Strike):
        # 265% AD @Lv20, +40% AS, +480% more AS while flickering (50ms slice delay cap = 20/s),
        # 6.0m base -> 12.0m max zone radius on kills, 3 + 1 (20Q) = 4 flickers/Frenzy + 1/2/3 on kills
        # (NO hardcoded 10-flicker cap!), +5% more dmg/flicker, `cannot_gain_frenzy_charges_during_skill`!
        _ev_base_lv = {"early": 17, "mid": 19, "late": 19, "chase": 20}[tier_norm]
        _ev_lv = max(1, min(30, int(_ev_base_lv + melee_plus + sword_plus + all_plus)))
        _ev_row = EVISCERATE_FULL[_ev_lv]
        _ev_sups = set(bp.eviscerate_supports or DEFAULT_EVISCERATE_SUPPORTS)
        _gm_all_ev = GM.load_all_gem_meta()
        _ev_cost_m = 1.0
        _ev_more_dmg = 1.0
        _ev_phys_more = 1.0
        _ev_ele_more = 1.0
        _ev_extra_phys = 0.0
        _ev_extra_fire = 0.0
        _ev_cold_light_more = 1.0
        _ev_no_ele_chaos = False
        _ev_has_heft = False
        _ev_extra_cdb = 0.0
        _ev_crit_more = 1.0
        _ev_as_more_m = 1.0
        _ev_inc_as_add = 0.0
        _ev_inc_aoe = 0.0
        _ev_has_perpetual = False
        _ev_has_heightened = False
        _ev_has_vampirism = False
        _ev_has_blazing_crit = False
        _ev_has_meginord = False
        _ev_uses_atalui = False
        # Isolate Eviscerate Rage generation strictly from Cyclone's `Rage III` support!
        _ev_rage_gain_per_icd = (
            (5.0 if "Rage III" in _ev_sups else 0.0)
            + clear_stats.get("rage_on_melee_hit", 0.0)
            + gg.get("rage_on_melee_hit", 0.0)
        )
        _ev_has_rageforged = "Rageforged II" in _ev_sups
        for _sn in _ev_sups:
            _cm_v = _gm_all_ev[_sn].cost_multiplier_pct if _sn in _gm_all_ev else None
            if _cm_v:
                _ev_cost_m *= float(_cm_v) / 100.0
            if _sn == "Brutality II":
                # `Brutality_II.txt:58`, `sup_str.lua:SupportBrutalityPlayerTwo`: +30% Extra Phys, 50% less Ele
                _ev_extra_phys += 30.0
                _ev_ele_more *= 0.50
            elif _sn == "Pure Brutality":
                # `Pure_Brutality.txt`, `sup_str.lua:SupportBrutalityPlayerThree`: 30% more Phys, 0 Ele/Chaos
                _ev_phys_more *= 1.30
                _ev_no_ele_chaos = True
            elif _sn == "Close Combat II":
                # `Close_Combat_II.txt`, `sup_dex.lua:SupportCloseCombatPlayerTwo`: up to 30% more at melee teleport range
                _ev_more_dmg *= 1.28
            elif _sn == "Close Combat I":
                _ev_more_dmg *= 1.18
            elif _sn == "Heavy Swing":
                # `Heavy_Swing.txt:46-47`: 35% more Melee Physical Damage, 10% less Attack Speed
                _ev_phys_more *= 1.35
                _ev_as_more_m *= 0.90
            elif _sn == "Heft":
                # `Heft.txt:59-64`: 30% more Maximum Physical Hit Damage (exact max-endpoint in `eval_damage_hit`)
                _ev_has_heft = True
            elif _sn == "Rageforged II":
                # Applied below from the unified Eviscerate map Rage budget (zero double-counting with Blood Rage!).
                pass
            elif _sn == "Rigwald's Ferocity":
                # `Rigwalds_Ferocity.txt:46-53`: WS1 +30% inc AS / -15% less Dmg; WS2 -10% red AS / +30% more Dmg
                if use_ws1_clear:
                    _ev_inc_as_add += 30.0
                    _ev_more_dmg *= 0.85
                else:
                    _ev_inc_as_add -= 10.0
                    _ev_more_dmg *= 1.30
            elif _sn == "Execute II":
                # `Execute_II.txt:46`: 50% more Hit Damage vs Low Life (<=35%) -> conservative 1.08x pack avg
                _ev_more_dmg *= 1.08
            elif _sn == "Supercritical":
                # `Supercritical.txt:42`: +75% inc Crit Damage Bonus, 20% less Crit Chance
                _ev_extra_cdb += 75.0
                _ev_crit_more *= 0.80
            elif _sn == "Vorana's Siege":
                _ev_more_dmg *= 1.25
                _ev_inc_aoe += 35.0
            elif _sn == "Perpetual Charge":
                # `sup_int.lua:SupportPerpetualChargePlayer`: 25% chance to not consume Frenzy Charges
                _ev_has_perpetual = True
            elif _sn == "Heightened Charges":
                # `sup_dex.lua:SupportHeightenedChargesPlayer` (115% cost): 25% chance to double charge-consumption benefit
                # -> +25% expected bonus strikes from consumed Frenzy Charges (NOT doubling base non-charge damage!)
                _ev_has_heightened = True
            elif _sn == "Vampirism":
                # `sup_dex.lua:SupportVampirismPlayer` (120% cost, 6.0s CD): Vampiric Boost (+30% more Phys + 30% Phys leech)
                _ev_has_vampirism = True
            elif _sn == "Blazing Critical":
                # `sup_int.lua:SupportBlazingCriticalPlayer` (100% cost): +15% Gain as Fire for 5.0s on crit
                _ev_has_blazing_crit = True
            elif _sn == "Meginord's Pride":
                # `sup_str.lua:SupportMeginordsPridePlayer`: +20% more Damage, 30 Glory req
                _ev_has_meginord = True
                _ev_more_dmg *= 1.20
            elif _sn == "Momentum":
                # Priority-1 `sup_dex.lua:SupportMomentumPlayer`: "Teleportation does not count towards the distance
                # travelled." Eviscerate teleports to targets (`Eviscerate.txt:48`), so 0% Momentum bonus while flickering!
                pass
            elif _sn == "Atalui's Bloodletting":
                _ev_uses_atalui = True
            elif _sn == "Fire Attunement":
                _ev_extra_fire += 25.0
                _ev_cold_light_more *= 0.50
            elif _sn == "Elemental Armament II":
                _ev_ele_more *= 1.25
            elif _sn == "Rapid Attacks II":
                # `data/poe2db_1.0/Rapid_Attacks_II.txt:13-14,50-54`: 20% INCREASED Attack Speed (additive, NOT more!).
                _ev_inc_as_add += 20.0
            elif _sn == "Rapid Attacks I":
                _ev_inc_as_add += 15.0
            elif _sn == "Magnified Area II":
                _ev_inc_aoe += 40.0
            elif _sn == "Magnified Area I":
                _ev_inc_aoe += 30.0
            elif _sn == "Zerphi's Infamy":
                # Priority-1 `sup_str.lua:8916-8959`, live `poe2db.tw/us/Zerphis_Infamy`:
                # +50% more Damage, +50% increased AoE, STRICTLY gated by 50 Glory (1,000 Life spent on OTHER skills)!
                _ev_more_dmg *= 1.50
                _ev_inc_aoe += 50.0
        _ev_has_zerphi = "Zerphi's Infamy" in _ev_sups
        _ev_has_rage3 = "Rage III" in _ev_sups
        # Isolate Eviscerate attack speed strictly from Cyclone-only supports (`cyc_as_sup_add`) & channeling speed!
        _ev_eff_as = max(0.5, (1.0 + (clr_cyc_as_src + clr_killed_as_add + _ev_inc_as_add) / 100.0) * _ev_as_more_m)
        # Priority-1 `sup_str.lua:6150-6152`, `Rage_III.txt:47`: +10% inc Attack Speed while below max Rage!
        _ev_eff_as_below_max = max(
            0.5,
            (1.0 + (clr_cyc_as_src + clr_killed_as_add + _ev_inc_as_add + (10.0 if _ev_has_rage3 else 0.0)) / 100.0)
            * _ev_as_more_m,
        )
        _ev_m_cost, _ev_l_cost = _calc_split_skill_cost(
            float(_ev_row["mana"]),
            _ev_cost_m,
            is_attack=True,
            use_ws1_cost=use_ws1_clear,
            eff2_more=(0.60 if "Efficiency II" in _ev_sups else 1.0),
            upfront=True,
        )
        _ev_mana = _ev_l_cost if has_blood_magic else _ev_m_cost
        _ev_added_bp = _ev_l_cost * clr_bp_karui_pct if _ev_l_cost > 0.0 else 0.0
        if _ev_uses_atalui and _ev_l_cost > 0.0:
            # Priority-1 `Ataluis_Bloodletting.txt:66-70`, `sup_str.lua:556-565`, `ModStore.lua:625`:
            # +2% Extra Phys per full 20 Life Cost (integer floor step!), capped at 40%.
            _ev_extra_phys += min(40.0, 2.0 * float(math.floor(_ev_l_cost / 20.0)))
        if _ev_has_blazing_crit and (not rt_active) and float(clr_crit_per_hit) > 1e-6:
            # Causal 5.0s crit-refresh uptime across Eviscerate flickers (~8+ hits/5s) -> +15% Gain as Fire
            _ev_bc_uptime = 1.0 - (1.0 - max(0.0, min(1.0, float(clr_crit_per_hit)))) ** 8.0
            _ev_extra_fire += 15.0 * _ev_bc_uptime
        # Fair Chronological Multi-Scenario Eviscerate Clear Replay (P0 #4):
        # Matches Cyclone's 4-scenario benchmark (dense / standard / sparse / tough-rare) starting from cold 0 Frenzy
        # and 0 Rage, strictly blocking ALL Frenzy gain during Eviscerate (`Eviscerate.txt:49`), crediting
        # `Bait and Switch` deflections ONLY outside Eviscerate with 4.0s `Recently` ICD and real hit-taken exposure
        # (`Master_at_Arms.txt:116-120`), modeling real `Rending Dash` / `Blood Rage` / `Sniper's Mark` / fallback
        # `Cyclone` recovery when charges are empty, and computing kill-expanded zone radius strictly from actual
        # killing blows (`6.0m` base + `10%` per actual killing blow up to `+100%`, NEVER permanent `12.0m`!).
        _ev_st_src = clear_stats if use_ws1_clear else tst
        _max_frenzy_ev = int(3 + _ev_st_src.get("max_frenzy", 0.0) + gg.get("max_frenzy", 0.0))
        _ev_frenzy_sources: list[str] = []
        _raw_ev_cr = str(getattr(bp, "map_charge_route", "none") or "none").strip().lower()
        _ev_eff_cr = _endgame_set1_map_charge_route(
            _raw_ev_cr if _raw_ev_cr != "none" else eff_map_charge_route, use_ws1_clear
        )
        _ev_uses_rd_frenzy = bool(
            getattr(bp, "use_rending_dash", True) and _ev_eff_cr in ("rd_kill", "rending_dash", "smark_rd")
        )
        _ev_uses_map_smark = bool(bp.use_smark and _ev_eff_cr in ("smark", "smark_rd"))
        # Strip Cyclone-only Bloodied Blade / Sand Scour stance setups when clearing with Eviscerate.
        map_recurring_setups[:] = [
            s for s in map_recurring_setups if not s.startswith(("Bloodied Blade", "Sand Scour"))
        ]
        manual_actions_out["mapping"]["map_stance_mode"] = "none"
        eff_map_stance = "none"

        if _ev_uses_rd_frenzy:
            _ev_frenzy_sources.append("rending_dash")
            if not any("Rending Dash" in s for s in map_recurring_setups + map_optional_setups):
                map_recurring_setups.append("Rending Dash (Cull/kill between packs -> Frenzy Charges)")
        if _ev_uses_map_smark:
            _ev_frenzy_sources.append("snipers_mark")
            if not any("Sniper's Mark" in s for s in map_recurring_setups + map_optional_setups):
                map_recurring_setups.append("Sniper's Mark (non-Eviscerate crit -> earned Frenzy Charges)")
        if eff_bait_and_switch:
            _ev_frenzy_sources.append("bait_and_switch")
        if "Combat Frenzy" in active_spirit_gems:
            _ev_frenzy_sources.append("combat_frenzy")
        if gg.get("oro_frenzy_per_s", 0.0) > 0.0:
            _ev_frenzy_sources.append("oros_sacrifice")
        if _ws3_greentusk_active:
            _ev_frenzy_sources.append("ws3_greentusk_engage")
            if not any("Engage" in s for s in map_recurring_setups + map_optional_setups):
                # When Rending Dash is equipped, ordinary packs map Dash-first (`Rending Dash -> Eviscerate`, 2 buttons)
                # and WS3 Dual Greentusk Engage serves as elite/rare/empty-charge fallback (matching `smark_rd`!).
                # Without Rending Dash, the player must weapon-swap into melee Engage on ordinary packs.
                if _ev_uses_rd_frenzy:
                    map_optional_setups.append(
                        "Engage (Set III Dual Greentusk -> elite/rare/empty-charge Frenzy fallback)"
                    )
                else:
                    map_recurring_setups.append("Engage (Set III Dual Greentusk -> melee swap Frenzy)")

        _ev_flicker_rate = min(20.0, float(agg["weapon_aps"]) * _ev_eff_as * 1.40 * 5.80)
        _ev_flicker_rate_below_max = min(20.0, float(agg["weapon_aps"]) * _ev_eff_as_below_max * 1.40 * 5.80)
        # Ordinary 20Q Eviscerate grants +1 strike per Frenzy Charge (`act_str.lua:24481-24483`), NOT the 10%
        # Frenzy Charge skip-consume chance (`altQualityStats`, Gemling Legionnaire only per `CalcTools.lua:170-175`).
        # Perpetual Charge (`sup_int.lua:SupportPerpetualChargePlayer`) grants 25% chance to not consume charges.
        _ev_p_keep_frenzy = 0.25 if _ev_has_perpetual else 0.0
        _ev_br_lv = max(7, min(40, min(20, int(other_base_lv)) + int(all_plus)))
        _ev_br_base_cd_s = round(10.0 - 0.1 * _ev_br_lv, 1)
        _ev_br_base_life = float(BLOOD_RAGE_LIFE_BY_LV[_ev_br_lv])
        _br_sups_ev = set(bp.blood_rage_supports or ())
        _br_cdr_ev = (
            40.0 if "Cooldown Recovery II" in _br_sups_ev else (30.0 if "Cooldown Recovery I" in _br_sups_ev else 0.0)
        ) + float(_ev_st_src.get("inc_cdr", 0.0) + asc_small["inc_cdr"] + gg.get("inc_cdr", 0.0))
        _ev_br_cd_s = _ev_br_base_cd_s / max(0.5, 1.0 + _br_cdr_ev / 100.0)
        _br_has_cp1 = "Charge Profusion I" in _br_sups_ev
        _br_has_cdr_cost = ("Cooldown Recovery II" in _br_sups_ev) or ("Cooldown Recovery I" in _br_sups_ev)
        _ev_br_life_cost = _ev_br_base_life * (1.20 if _br_has_cp1 else 1.0) * (1.30 if _br_has_cdr_cost else 1.0)
        # Clear WS3 Engage uses Dual Greentusk's own 1.45*1.12=1.624 local APS + WS3 shared AS + Engage supports
        # (NEVER inheriting Eviscerate's `_ev_eff_as`!). If `Rage III` is socketed on Engage, apply its +10% inc AS
        # while below max Rage and +5 Rage per melee hit (`Rage_III.txt:46-47`).
        _eng_has_rage3 = "Rage III" in _eng_sups_set
        _eng_clear_aps_below_max = (
            max(
                1.0,
                _GREENTUSK_LOCAL_APS * (1.0 + (_ws3_inc_as_clear + _eng_sup_inc_as + 10.0) / 100.0) * _eng_sup_as_more,
            )
            if (_ws3_greentusk_active and _eng_has_rage3)
            else _eng_clear_aps
        )
        _ev_eng_ovh_s = (1.0 / max(1.0, _eng_clear_aps)) + 2.0 * _ws3_swap_s + 0.35 if _ws3_greentusk_active else 0.0
        _ev_eng_ovh_s_below_max = (
            (1.0 / max(1.0, _eng_clear_aps_below_max)) + 2.0 * _ws3_swap_s + 0.35 if _ws3_greentusk_active else 0.0
        )
        _eng_shared_rage_on_hit = (
            max(
                0.0,
                float(clear_stats.get("rage_on_melee_hit", 0.0)) - float(_ws1_only_st_gt.get("rage_on_melee_hit", 0.0)),
            )
            + float(gg.get("rage_on_melee_hit", 0.0))
            if _ws3_greentusk_active
            else 0.0
        )
        _ev_eng_rage_gain_per_icd = (
            (_eng_shared_rage_on_hit + (5.0 if _eng_has_rage3 else 0.0)) if _ws3_greentusk_active else 0.0
        )
        _ev_eng_frenzy_yield = min(
            float(_max_frenzy_ev),
            float(_eng_frenzy_gain) + (0.30 if "Charge Profusion I" in _eng_sups_set else 0.0),
        )
        _ev_eng_cost = 0.0
        _ev_eng_life_c = 0.0
        if _ws3_greentusk_active:
            _ev_eng_cost = _eng_cost
            _ev_eng_life_c = _eng_life_cost

        # Melee Splash ONLY when actually allocated via active clear set `Weapon Mastery: Ruin` (`32805`) or `Tribal Fury` (`750`)!
        _ev_ws1_set = {str(n) for n in ws1_nodes} if use_ws1_clear else set()
        _ev_has_splash = bool(
            clear_has_ruin
            or ("750" in {str(n) for n in alloc_nodes})
            or ("750" in _ev_ws1_set)
            or (str(eff_anoint_nid or "") == "750")
        )
        _ev_aoe_sqrt = math.sqrt(max(0.2, 1.0 + (base_char_inc_aoe + _ev_inc_aoe) / 100.0))

        # Base un-raged, un-flicker-ramped Eviscerate single-strike damage on WS1 `clear_stats`
        _ev_br_q_inc_dmg = 20.0 if bp.use_blood_rage else 0.0
        _ev_hit_base_post, _ev_hit_base_phys = eval_damage_hit(
            float(_ev_row["ad_pct"]),
            _ev_more_dmg,
            float(mon_clear_lv82.armour),
            0.0,
            False,
            False,
            added_bp_phys=_ev_added_bp,
            is_boss=False,
            use_ws1=use_ws1_clear,
            extra_phys_bonus=_ev_extra_phys,
            phys_more_mult=_ev_phys_more,
            ele_more_mult=_ev_ele_more,
            heft_max_phys=_ev_has_heft,
            return_split=True,
            clear_killed_dmg_add=clr_killed_dmg_add + _ev_br_q_inc_dmg,
            hit_chance_override=hit_chance_clear,
            extra_fire_bonus=_ev_extra_fire,
            cold_light_more_mult=_ev_cold_light_more,
            no_ele_chaos=_ev_no_ele_chaos,
            extra_inc_cdb=_ev_extra_cdb,
            crit_chance_more_mult=_ev_crit_more,
        )
        _ev_bleed_est_p = 1.0 - (1.0 - clr_bleed_ch) ** 4.0 if clr_bleed_ch > 0.0 else 0.0
        _ev_only_clear_mult = (
            (
                1.14
                if (
                    ("Fan The Flames II" in _ev_sups or "Fan The Flames I" in _ev_sups)
                    and (_has_bereks_respite or has_flamewalker or bp.use_icry)
                )
                else 1.0
            )
            * (1.12 if ("Haemocrystals" in _ev_sups and (_ev_bleed_est_p > 0.05 or has_blood_of_arena)) else 1.0)
            * (1.10 if ("Sevira's Devotion" in _ev_sups) else 1.0)
        )
        _ev_hit_scaled = _ev_hit_base_post * _clear_mult_extra * _ev_only_clear_mult
        _ev_phys_scaled = _ev_hit_base_phys * _clear_mult_extra * _ev_only_clear_mult

        # Fallback Set II Cyclone spin DPS/cost when Eviscerate has 0 Frenzy Charges:
        # On Eviscerate-clear stages, Cyclone is bound exclusively to Weapon Set II (`set1="false" set2="true"`) to
        # prevent Combo wipes (`Keywords.txt:2594`), so fallback Cyclone uses its actual Set II stats (`use_ws1=False`,
        # Set II increased damage, and Set II on-kill bonuses — zero Set I leak!) and tracks `active_ws` so 0.25s
        # swap overhead is charged only on actual weapon-set transitions!
        # Strictly isolated from Cyclone's boss/clear support gems (never leaks Sevira's Devotion / Haemocrystals /
        # Fan The Flames / Tear / Rapid Attacks II into Eviscerate clear DPS or Life cost!).
        _ws2_killed_dmg_add = tst["killed_recently_dmg"] * killed_recently_clear_uptime
        _ws2_killed_as_add = tst["killed_recently_as"] * killed_recently_clear_uptime
        _ev_fb_hit_post, _ev_fb_hit_phys = eval_damage_hit(
            float(CYC_FULL[cyc_lv]["cyc_pct"]),
            1.0,
            float(mon_clear_lv82.armour),
            0.0,
            False,
            False,
            is_boss=False,
            use_ws1=False,
            return_split=True,
            clear_killed_dmg_add=_ws2_killed_dmg_add,
            hit_chance_override=hit_chance,
        )
        _ev_fb_eff_as = max(0.5, 1.0 + (tot_inc_as_clear + tst["inc_channel_skill_speed"] + _ws2_killed_as_add) / 100.0)
        # Cyclone.txt:78-84: "While Dual Wielding, 35% less attack speed and both weapons Hit separately"
        _ev_fb_hits_s = agg["weapon_aps"] * 3.30 * cyc_dw_as_mult * _ev_fb_eff_as
        _ev_fb_spin_dps_u = _ev_fb_hits_s * cyc_dw_hit_mult * _ev_fb_hit_post
        _ev_fb_spin_phys_u = _ev_fb_hits_s * cyc_dw_hit_mult * _ev_fb_hit_phys
        # Fallback Set II Cyclone uses Cyclone's own Rage generation (`Rage_I.txt:65`=3, `Rage_II.txt:65`=5, `Rage_III.txt:46`=5)
        # + Set II tree/gear/jewel melee Rage on hit, strictly isolated from Eviscerate's support gems!
        _cyc_sups_ev_fb = set(bp.cyc_supports or ())
        _cyc_fb_has_rageforged2 = "Rageforged II" in _cyc_sups_ev_fb
        _cyc_fb_rage_sup = (
            5.0
            if ("Rage III" in _cyc_sups_ev_fb or "Rage II" in _cyc_sups_ev_fb)
            else (3.0 if "Rage I" in _cyc_sups_ev_fb else 0.0)
        )
        _ev_fb_cyc_rage_gain_per_icd = max(
            0.0,
            float(tst.get("rage_on_melee_hit", 0.0) + gg.get("rage_on_melee_hit", 0.0) + _cyc_fb_rage_sup),
        )
        # Rending Dash uses Rending Dash's own Rage support (`rd_s`) + Set I tree/gear/jewel melee Rage on hit!
        _rd_rage_sup = 5.0 if ("Rage III" in rd_s or "Rage II" in rd_s) else (3.0 if "Rage I" in rd_s else 0.0)
        _ev_rd_rage_gain_per_icd = max(
            0.0,
            float(_ev_st_src.get("rage_on_melee_hit", 0.0) + gg.get("rage_on_melee_hit", 0.0) + _rd_rage_sup),
        )
        # Priority-1 `act_str.lua:23708-23727` (`ManaPerMinute`), matching main bossing `engine.py:6426`:
        # Set II Cyclone pays its actual support-multiplied per-second Mana/Life cost (NEVER scaled by APS!).
        _ev_fb_m_s, _ev_fb_l_s = _calc_split_skill_cost(
            float(CYC_FULL[cyc_lv]["mana"]),
            clr_cyc_sup_cost_m,
            is_attack=True,
            use_ws1_cost=False,
            eff2_more=clr_cyc_eff2_m,
            upfront=False,
        )
        _ev_fb_cyc_cost_s = _ev_fb_l_s if has_blood_magic else _ev_fb_m_s
        _ev_fb_cyc_life_s = _ev_fb_l_s
        _ev_fb_swap_s = 0.25 if use_ws1_clear else 0.0
        _ev_fb_spin_mps = max(
            0.5,
            M.BASE_WALK_SPEED_MPS * (1.0 + walk_ms / 100.0) * (1.0 - (0.32 * (0.80 if ws2_has_pinpoint else 1.0))),
        )
        _ev_walk_mps = max(0.5, walk_mps_clr)
        _ev_rd_cost = _rd_l_c if has_blood_magic else _rd_m_c
        _ev_sm_cost = _sm_l_c if has_blood_magic else _sm_m_c
        # Realistic hit-taken exposure for Bait and Switch (`Master_at_Arms.txt:116-120`:
        # "Deflect Hits you take if you haven't Deflected Recently" -> 4.0s ICD, ONLY outside Eviscerate,
        # scaled by `(1 - combat_evade_chance)` since evaded hits are NOT taken!).
        _ev_hit_taken_frac = max(0.05, 1.0 - min(0.95, max(0.0, float(combat_evade_chance))))
        _ev_non_ev_crit_p = min(1.0, max(0.0, float(clr_crit_per_hit)))

        def _run_eviscerate_scenario(
            *,
            sc_name: str,
            total_dur_s: float,
            pack_spacing_m: float,
            rarity: str,
            n_mobs: int,
            enemy_atk_rate_s: float,
            continuous_combat: bool = False,
        ) -> dict[str, object]:
            t_s = 0.0
            frenzy = 0.0  # Cold start: 0 starting Frenzy!
            rage_m = 0.0  # Cold start: 0 starting Rage!
            next_rage_icd_t = 0.0
            next_rd_t = 0.0
            next_smark_t = 0.0
            next_br_t = 0.0
            next_cf_t = 0.0
            next_eng_t = 0.0
            next_bs_t = 0.0  # Bait and Switch 4.0s Recently ICD
            next_ev_vamp_t = 0.0  # Vampirism 6.0s chronological CD
            aa_clr_cd_until = -1e9  # Ancestral Advantage 2.0s chronological CD
            aa_clr_buff_exp = -1e9  # Ancestral Advantage 8.0s buff duration
            tot_aa_clr_procs = 0
            tot_aa_clr_blocked_cond = 0
            tot_aa_clr_expired = 0
            bs_hit_acc = 0.0
            oro_acc = 0.0
            zerphi_glory = 0.0
            ev_meg_glory = 0.0
            rd_meg_glory_clr = 0.0
            tot_ev_vamp_casts = 0
            tot_ev_vamp_phys_dmg = 0.0

            tot_dmg = 0.0
            tot_phys_dmg = 0.0
            tot_cost = 0.0
            tot_gen_cost = 0.0
            tot_other_life_spent = 0.0
            tot_ev_time_s = 0.0
            tot_fb_time_s = 0.0
            tot_travel_s = 0.0
            tot_setup_s = 0.0
            tot_dist_m = 0.0
            tot_rage_area = 0.0
            tot_frenzy_earned = 0.0
            tot_frenzy_spent = 0.0
            tot_frenzy_overflow = 0.0
            tot_ev_casts = 0
            tot_ev_flickers = 0.0
            tot_ev_kills = 0.0
            tot_ev_radius_sum = 0.0
            tot_rf2_spent = 0.0
            tot_br_spent = 0.0
            tot_br_frenzy = 0.0
            tot_br_casts = 0
            tot_rd_casts = 0
            tot_smark_casts = 0
            tot_eng_casts = 0
            tot_bs_procs = 0
            tot_rage_gen = 0.0
            tot_frenzy_during_ev = 0.0  # Invariant guard: MUST remain 0.0!

            def _grant_frenzy(raw_amt: float) -> float:
                nonlocal frenzy, tot_frenzy_earned, tot_frenzy_overflow
                if raw_amt <= 0.0:
                    return 0.0
                room = max(0.0, float(_max_frenzy_ev) - frenzy)
                gained = min(room, raw_amt)
                overflow = max(0.0, raw_amt - gained)
                frenzy += gained
                tot_frenzy_earned += gained
                tot_frenzy_overflow += overflow
                return gained

            # Per-target pack damage coverage per flicker:
            # - Single tough rare (n_mobs=1): 1.0 (every flicker hits the rare directly)
            # - Multi-mob pack: direct hit (1/n_mobs) + Melee Splash to nearby packmates (`0.45` overlap if Splash, 0 if none)
            splash_ov = 0.45 if _ev_has_splash else 0.0
            per_target_flicker_m = (
                1.0 if n_mobs <= 1 else min(1.0, (1.0 + float(n_mobs - 1) * splash_ov) / float(n_mobs))
            )
            mob_hp_sc = _MOB_LIFE * (18.0 if rarity == "rare" else 1.0)
            kill_bonus_per_mob = 3 if rarity == "rare" else 1

            def _add_rage_window(t_start_w: float, dur_w: float, rate_per_icd: float) -> float:
                nonlocal rage_m, next_rage_icd_t, tot_rage_gen
                if rate_per_icd <= 0.0 or dur_w <= 1e-9:
                    return rage_m
                r0 = rage_m
                t_end_w = t_start_w + dur_w
                t_tick = max(t_start_w, next_rage_icd_t)
                while t_tick <= t_end_w + 1e-12:
                    gained = min(float(max_rage_clear) - rage_m, rate_per_icd)
                    rage_m += max(0.0, gained)
                    tot_rage_gen += max(0.0, gained)
                    t_tick += 0.50
                next_rage_icd_t = t_tick
                return 0.5 * (r0 + rage_m)

            def _tick_non_ev_passives(t_start_w: float, dt_w: float, *, in_combat: bool) -> None:
                nonlocal frenzy, next_bs_t, bs_hit_acc, next_cf_t, oro_acc
                nonlocal tot_frenzy_earned, tot_bs_procs, zerphi_glory
                if dt_w <= 1e-9:
                    return
                t_end_w = t_start_w + dt_w
                if _ev_has_zerphi and glory_passive_s > 0.0:
                    zerphi_glory = min(50.0, zerphi_glory + glory_passive_s * dt_w)
                # Passive Combat Frenzy (6.1s ICD) — ONLY outside Eviscerate!
                if "Combat Frenzy" in active_spirit_gems and in_combat:
                    while next_cf_t <= t_end_w + 1e-9:
                        t_cf_trig = max(t_start_w, next_cf_t)
                        _grant_frenzy(1.40)
                        next_cf_t = t_cf_trig + 6.1
                # Oro's Sacrifice Frenzy (1/s at max flames) — ONLY outside Eviscerate!
                if gg.get("oro_frenzy_per_s", 0.0) > 0.0:
                    oro_acc += dt_w
                    while oro_acc >= 1.0 - 1e-9:
                        oro_acc -= 1.0
                        _grant_frenzy(1.0)
                # Bait and Switch (`Master_at_Arms.txt:116-120`):
                # Deflect a hit you TAKE (not evaded) if not Deflected in the last 4.0s — ONLY in combat & outside
                # Eviscerate, and strictly over the post-cooldown sub-interval `[max(t_start_w, next_bs_t), t_end_w]`!
                if eff_bait_and_switch and in_combat:
                    n_bs, bs_hit_acc, next_bs_t = _advance_bait_and_switch_window(
                        t_start_w,
                        t_end_w,
                        next_bs_t,
                        bs_hit_acc,
                        enemy_atk_rate_s * _ev_hit_taken_frac,
                        cd_s=4.0,
                    )
                    for _ in range(n_bs):
                        _grant_frenzy(1.0)
                        tot_bs_procs += 1

            def _try_blood_rage_outside_ev() -> bool:
                nonlocal t_s, rage_m, next_br_t, tot_br_spent, tot_br_frenzy, tot_br_casts
                nonlocal tot_cost, tot_gen_cost, tot_other_life_spent, zerphi_glory
                nonlocal tot_setup_s, tot_dist_m
                if not bp.use_blood_rage or t_s < next_br_t - 1e-9:
                    return False
                rem_br = total_dur_s - t_s
                if rem_br <= 1e-6:
                    return False
                # Priority-1 `act_str.lua:23014-23021`: Blood Rage consumes ALL current Rage (NEVER reserving 10 Rage
                # for Rageforged II!) and has a real 0.50s cast time (`UsableWhileMoving`, matching `campaign_opt.py:4175-4181`).
                if rage_m < 10.0 and frenzy >= 1.0 - 1e-9:
                    return False
                if rage_m < 1.0:
                    return False
                spent_r = rage_m
                rage_m = 0.0
                exp_f = (spent_r * 0.05) + (0.30 if (_br_has_cp1 and spent_r > 0.0) else 0.0)
                g_br = _grant_frenzy(exp_f)
                tot_br_spent += spent_r
                tot_br_frenzy += g_br
                tot_br_casts += 1
                tot_other_life_spent += _ev_br_life_cost
                if has_blood_magic:
                    tot_cost += _ev_br_life_cost
                    tot_gen_cost += _ev_br_life_cost
                if _ev_has_zerphi:
                    zerphi_glory = min(50.0, zerphi_glory + 0.05 * _ev_br_life_cost)
                t_br0 = t_s
                dt_br = min(rem_br, 0.50)
                t_s += dt_br
                tot_setup_s += dt_br
                tot_dist_m += dt_br * _ev_walk_mps
                _tick_non_ev_passives(t_br0, dt_br, in_combat=at_pack)
                next_br_t = t_s + max(1.0, _ev_br_cd_s)
                _break_fb_cyc()
                return True

            step_guard = 0
            active_ws = (
                1  # Track active weapon set: 1=Set I (Eviscerate/Dash), 2=Set II (Cyclone/Mark), 3=Set III (Engage)
            )
            fb_cyc_channeling = False
            fb_cyc_rf2_mult = 1.0
            at_pack = True  # Start engaged with pack 1 (cold: 0 Frenzy, 0 Rage)
            pack_fresh = True
            pack_rem_mobs = 1 if continuous_combat else max(1, n_mobs)
            rare_rem_hp = mob_hp_sc if (rarity == "rare" and n_mobs == 1 and not continuous_combat) else 1e18

            def _break_fb_cyc() -> None:
                nonlocal fb_cyc_channeling, fb_cyc_rf2_mult
                fb_cyc_channeling = False
                fb_cyc_rf2_mult = 1.0

            def _start_or_continue_fb_cyc() -> float:
                nonlocal fb_cyc_channeling, fb_cyc_rf2_mult, rage_m, tot_rf2_spent
                if not fb_cyc_channeling:
                    fb_cyc_rf2_mult = 1.0
                    # Priority-1 `Rageforged_II.txt:46-55`: spend 10 Rage (30% skip -> 7.0 expected) once at
                    # fresh fallback Cyclone channel start when Rage >= 10 for 35% more damage across that
                    # continuous channel until broken by another skill, swap, or walking.
                    if _cyc_fb_has_rageforged2 and rage_m >= 10.0 - 1e-9:
                        _fb_rf2_spend = 7.0
                        rage_m = max(0.0, rage_m - _fb_rf2_spend)
                        tot_rf2_spent += _fb_rf2_spend
                        fb_cyc_rf2_mult = 1.35
                    fb_cyc_channeling = True
                return fb_cyc_rf2_mult

            def _ensure_ws(target_ws: int, *, in_combat_sw: bool = True) -> None:
                nonlocal active_ws, t_s, tot_rage_area, tot_setup_s, tot_dist_m
                if active_ws == target_ws:
                    return
                _break_fb_cyc()
                # WS3 Engage pre-pays both entry and exit swaps (`2 * _ws3_swap_s` in `_ev_eng_ovh_s`),
                # so transitioning out of `active_ws == 3` does not pay a third swap.
                if _ev_fb_swap_s > 0.0 and active_ws != 3:
                    rem_sw = total_dur_s - t_s
                    dt_sw = min(rem_sw, _ev_fb_swap_s)
                    if dt_sw > 1e-9:
                        t_sw0 = t_s
                        tot_rage_area += rage_m * dt_sw
                        t_s += dt_sw
                        tot_setup_s += dt_sw
                        tot_dist_m += dt_sw * _ev_walk_mps
                        _tick_non_ev_passives(t_sw0, dt_sw, in_combat=in_combat_sw)
                active_ws = target_ws

            while t_s < total_dur_s - 1e-6 and step_guard < 96:
                step_guard += 1
                rem_t = total_dur_s - t_s
                if rarity == "rare" and n_mobs == 1 and (not continuous_combat) and rare_rem_hp <= 1e-6:
                    break

                # 0. Travel to next pack when previous pack was cleared and next pack is outside reach:
                #    - If Rending Dash (9.0m travel dash) is equipped & off CD (and has 30 Glory if Meginord's Pride),
                #      walk any excess > 9.0m and dash into pack!
                #    - Otherwise (e.g., WS3 Greentusk without Rending Dash, or RD on CD/Glory-locked), walk pack_spacing_m.
                if not at_pack and not continuous_combat:
                    _break_fb_cyc()
                    _full_walk_t = pack_spacing_m / _ev_walk_mps
                    _rd_cd_wait_t = max(0.0, next_rd_t - t_s)
                    _rd_meg_ready_gap = (not rd_has_meginord) or (rd_meg_glory_clr >= 30.0 - 1e-9)
                    _rd_atk_t_now = (
                        clr_rd_atk_t_below_max
                        if (rd_has_rage3 and rage_m < float(max_rage_clear) - 1e-6)
                        else clr_rd_atk_t
                    )
                    _rd_can_gap_close = bool(
                        getattr(bp, "use_rending_dash", True)
                        and _rd_meg_ready_gap
                        and _rd_cd_wait_t < _full_walk_t - 0.15
                        and rem_t > _rd_cd_wait_t + _rd_atk_t_now + 1e-6
                    )
                    if _rd_can_gap_close:
                        walk_before_dash_m = max(
                            _rd_cd_wait_t * _ev_walk_mps,
                            max(0.0, pack_spacing_m - 9.0),
                        )
                        if walk_before_dash_m > 1e-6:
                            t_tr0 = t_s
                            travel_t = min(rem_t, walk_before_dash_m / _ev_walk_mps)
                            tot_rage_area += rage_m * travel_t
                            t_s += travel_t
                            tot_travel_s += travel_t
                            tot_dist_m += travel_t * _ev_walk_mps
                            _tick_non_ev_passives(t_tr0, travel_t, in_combat=False)
                            _try_blood_rage_outside_ev()
                            rem_t = total_dur_s - t_s
                            if rem_t <= _rd_atk_t_now + 1e-6:
                                at_pack = True
                                pack_fresh = True
                                pack_rem_mobs = max(1, n_mobs)
                                continue
                        # Dash remaining distance (up to 9.0m) straight into the fresh pack with Rending Dash (Set I)!
                        _ensure_ws(1, in_combat_sw=False)
                        rem_t = total_dur_s - t_s
                        if rem_t <= 1e-6:
                            break
                        _rd_atk_t_now = (
                            clr_rd_atk_t_below_max
                            if (rd_has_rage3 and rage_m < float(max_rage_clear) - 1e-6)
                            else clr_rd_atk_t
                        )
                        dash_dist_m = max(0.0, min(9.0, pack_spacing_m - walk_before_dash_m))
                        t_rd0 = t_s
                        avg_r_rd = _add_rage_window(t_s, _rd_atk_t_now, _ev_rd_rage_gain_per_icd)
                        tot_rage_area += avg_r_rd * _rd_atk_t_now
                        rg_rd = 1.0 + M.effective_rage(avg_r_rd, rage_eff) / 100.0
                        rd_dmg_dash = u_rd_tot * rg_rd
                        tot_dmg += rd_dmg_dash
                        tot_phys_dmg += rd_dmg_dash * 0.85
                        tot_cost += _ev_rd_cost
                        tot_gen_cost += _ev_rd_cost
                        tot_other_life_spent += _rd_l_c
                        if _ev_has_zerphi:
                            zerphi_glory = min(50.0, zerphi_glory + 0.05 * _rd_l_c)
                        t_s += _rd_atk_t_now
                        tot_setup_s += _rd_atk_t_now
                        tot_dist_m += dash_dist_m
                        tot_rd_casts += 1
                        if rd_has_meginord:
                            rd_meg_glory_clr = 0.0
                        next_rd_t = t_s + max(1.6, _rd_eff_cd_s)
                        pack_rem_mobs = max(1, n_mobs)
                        if _ev_uses_rd_frenzy and rarity != "rare" and n_mobs > 1:
                            pack_ov_rd = 0.80 if n_mobs >= 6 else 0.70
                            p_fr = min(1.0, max(0.0, (rd_dmg_dash / max(1.0, _MOB_LIFE) - 0.85) / 0.30))
                            rd_p_dash = p_fr * pack_ov_rd
                            if rd_p_dash > 0.0:
                                rd_yield_d = rd_p_dash * (1.8 if n_mobs >= 6 else 1.5)
                                _grant_frenzy(rd_yield_d)
                                rd_kills_d = min(pack_rem_mobs, max(1 if rd_p_dash >= 0.5 else 0, round(rd_yield_d)))
                                pack_rem_mobs = max(0, pack_rem_mobs - rd_kills_d)
                        _tick_non_ev_passives(t_rd0, _rd_atk_t_now, in_combat=True)
                        at_pack = pack_rem_mobs > 0
                        pack_fresh = False
                        continue
                    t_tr0 = t_s
                    travel_t = min(rem_t, pack_spacing_m / _ev_walk_mps)
                    tot_rage_area += rage_m * travel_t
                    t_s += travel_t
                    tot_travel_s += travel_t
                    tot_dist_m += travel_t * _ev_walk_mps
                    _tick_non_ev_passives(t_tr0, travel_t, in_combat=False)
                    _try_blood_rage_outside_ev()
                    at_pack = True
                    pack_fresh = True
                    pack_rem_mobs = max(1, n_mobs)
                    continue

                # 1. Blood Rage (`UsableWhileMoving`, 0.50s cast time, consumes ALL Rage) outside Eviscerate when we need Frenzy
                if frenzy < 1.0 - 1e-9 and _try_blood_rage_outside_ev():
                    continue

                # 2. If we have >= 1 integer Frenzy Charge (and Zerphi/Meginord Glory ready if socketed), cast Eviscerate!
                zerphi_ready = (not _ev_has_zerphi) or (zerphi_glory >= 50.0 - 1e-9)
                meg_ready_ev = (not _ev_has_meginord) or (ev_meg_glory >= 30.0 - 1e-9)
                if frenzy >= 1.0 - 1e-9 and zerphi_ready and meg_ready_ev:
                    _break_fb_cyc()
                    _ensure_ws(1, in_combat_sw=True)
                    rem_t = total_dur_s - t_s
                    if rem_t <= 1e-6:
                        break
                    consumed_n = max(1, min(_max_frenzy_ev, math.floor(frenzy + 1e-9)))
                    # Rageforged II consumes 10 Rage (7.0 expected with 30% skip) on cast start
                    rf2_m_cast = 1.0
                    if _ev_has_rageforged and rage_m >= 10.0 - 1e-9:
                        rf2_spend = 7.0
                        rage_m = max(0.0, rage_m - rf2_spend)
                        tot_rf2_spent += rf2_spend
                        rf2_m_cast = 1.35
                    # Vampirism (`sup_dex.lua:SupportVampirismPlayer`, 6.0s chronological CD):
                    # Vampiric Boost grants +30% more Physical damage AND 30% Phys Life Leech on this cast ONLY!
                    ev_vamp_now = bool(_ev_has_vampirism and t_s >= next_ev_vamp_t - 1e-9)
                    if ev_vamp_now:
                        next_ev_vamp_t = t_s + 6.0
                        tot_ev_vamp_casts += 1
                    ev_vamp_phys_m = 1.30 if ev_vamp_now else 1.0
                    rg_m_cast = 1.0 + M.effective_rage(rage_m, rage_eff) / 100.0
                    # Base flickers = 4 per Frenzy consumed (3 base + 1 at 20Q);
                    # Heightened Charges (`sup_dex.lua:SupportHeightenedChargesPlayer`, 25% chance to double charge benefit):
                    # +25% expected bonus strikes strictly from consumed Frenzy Charges (NOT doubling base hit dmg or kills!).
                    base_flickers = round(4.0 * float(consumed_n) * (1.25 if _ev_has_heightened else 1.0))
                    _ev_hit_vamp_cast = (_ev_hit_scaled - _ev_phys_scaled) + _ev_phys_scaled * ev_vamp_phys_m
                    est_hit_now = _ev_hit_vamp_cast * rg_m_cast * rf2_m_cast
                    strikes_per_kill = max(1, math.ceil(mob_hp_sc / max(1.0, est_hit_now)))
                    # Compute actual killing blows sequentially within this pack.
                    # On a lone tough rare (`rarity == "rare"`, `n_mobs == 1`):
                    # - In `continuous_combat=True` (high-HP tanky lone rare benchmark): 0 kills & 0 kill bonuses while alive!
                    # - In `continuous_combat=False` (finite-HP lone rare): track real `rare_rem_hp`; once dead, NEVER
                    #   grant phantom `+3` bonus kill-chain strikes on an empty room / corpse and stop hitting it!
                    kills_this_cast = 0
                    kills_chained_next = 0
                    avail_flickers = base_flickers
                    active_pack_mobs = 1 if rarity == "rare" else max(1, pack_rem_mobs)
                    rem_mobs_pack = active_pack_mobs
                    if rarity == "rare" and n_mobs == 1:
                        if continuous_combat:
                            # Surviving high-HP lone rare: 0 kills, 0 kill-chain bonuses, base flickers only
                            actual_flickers = float(base_flickers)
                        else:
                            strikes_to_finish = max(1, math.ceil(rare_rem_hp / max(1.0, est_hit_now)))
                            if strikes_to_finish <= base_flickers:
                                kills_this_cast = 1
                                rem_mobs_pack = 0
                                actual_flickers = float(strikes_to_finish)
                            else:
                                actual_flickers = float(base_flickers)
                    else:
                        # Normal pack: each kill grants +1 flicker and +10% zone radius (capped consistently at 12.0m)
                        flickers_used_k = 0
                        while rem_mobs_pack > 0 and (avail_flickers - flickers_used_k) >= strikes_per_kill:
                            flickers_used_k += strikes_per_kill
                            rem_mobs_pack -= 1
                            kills_this_cast += 1
                            avail_flickers += kill_bonus_per_mob
                        # On packs where the capped 12.0m kill-expanded radius reaches the adjacent pack, extra flickers
                        # can chain into that next pack (capped consistently at 12.0m, NEVER 12.0 * _ev_aoe_sqrt!).
                        cur_rad_chk = min(12.0, 6.0 * (1.0 + 0.10 * min(10, kills_this_cast)) * _ev_aoe_sqrt)
                        if not continuous_combat and cur_rad_chk >= pack_spacing_m and rem_mobs_pack == 0:
                            extra_mobs = min(n_mobs, max(0, (avail_flickers - flickers_used_k) // strikes_per_kill))
                            kills_chained_next = extra_mobs
                            kills_this_cast += extra_mobs
                            avail_flickers += extra_mobs * kill_bonus_per_mob

                        # Actual flickers performed: in non-continuous packs, Eviscerate stops once all reachable targets
                        # are dead — NEVER credit phantom empty-air hits after a small pack is wiped!
                        if not continuous_combat:
                            if rem_mobs_pack == 0:
                                actual_flickers = float(max(1, kills_this_cast * strikes_per_kill))
                            else:
                                actual_flickers = float(avail_flickers)
                        else:
                            actual_flickers = float(avail_flickers)

                    _ev_rate_cast = (
                        _ev_flicker_rate_below_max
                        if (_ev_has_rage3 and rage_m < float(max_rage_clear) - 1e-6)
                        else _ev_flicker_rate
                    )
                    full_dur_s = max(0.20, actual_flickers / max(1.0, _ev_rate_cast))
                    cast_dur_s = min(rem_t, full_dur_s)
                    frac_done = cast_dur_s / full_dur_s
                    eff_flickers = actual_flickers * frac_done
                    # Scenario-boundary truncation: kills & kill-expanded radius strictly reflect executed strikes!
                    executed_strikes = math.floor(eff_flickers + 1e-9)
                    if rarity == "rare" and n_mobs == 1:
                        if continuous_combat:
                            realized_kills = 0
                        else:
                            realized_kills = 1 if (kills_this_cast == 1 and frac_done >= 1.0 - 1e-9) else 0
                    else:
                        realized_kills = min(kills_this_cast, executed_strikes // max(1, strikes_per_kill))
                    avg_flicker_m = 1.0 + 0.05 * max(0.0, eff_flickers - 1.0) / 2.0

                    # Rage gained on Eviscerate hits (0.50s ICD) — ZERO Frenzy gained during Eviscerate!
                    frenzy_before_ev = frenzy
                    frenzy_spent_now = float(consumed_n) * (1.0 - _ev_p_keep_frenzy)
                    frenzy = max(0.0, frenzy - frenzy_spent_now)
                    tot_frenzy_spent += frenzy_spent_now
                    if _ev_has_zerphi:
                        zerphi_glory = 0.0
                    if _ev_has_meginord:
                        ev_meg_glory = 0.0
                    if rd_has_meginord:
                        # 50% Monster Power per LIVE mob hit (obeying `Keywords.txt:4443` per-monster 0.5s ICD strictly
                        # while the target is alive — never crediting repeated hits against already-killed targets!):
                        if rarity == "rare":
                            _rare_alive_strikes = (
                                executed_strikes if continuous_combat else min(executed_strikes, strikes_per_kill)
                            )
                            if _rare_alive_strikes > 0:
                                _rare_alive_dur_s = cast_dur_s * (
                                    float(_rare_alive_strikes) / max(1.0, float(executed_strikes))
                                )
                                _rare_icds = max(
                                    1, min(_rare_alive_strikes, 1 + int(max(0.0, _rare_alive_dur_s - 1e-9) / 0.50))
                                )
                                rd_meg_glory_clr = min(30.0, rd_meg_glory_clr + 2.5 * float(_rare_icds))
                        else:
                            _live_mobs_hit = min(
                                active_pack_mobs + (n_mobs if kills_chained_next > 0 else 0),
                                executed_strikes,
                            )
                            _live_hits_per_mob = min(strikes_per_kill, 1 + int(cast_dur_s / 0.50))
                            _live_glory_hits = min(executed_strikes, _live_mobs_hit * max(1, _live_hits_per_mob))
                            rd_meg_glory_clr = min(30.0, rd_meg_glory_clr + 0.5 * float(_live_glory_hits))
                    if _eng_has_ancestral_adv and aa_clr_buff_exp > 0.0:
                        if t_s <= aa_clr_buff_exp + 1e-9:
                            # Conditional Skill (`Eviscerate`) cannot be Echoed (`Keywords.txt:1827-1834`)
                            tot_aa_clr_blocked_cond += 1
                        else:
                            tot_aa_clr_expired += 1
                        aa_clr_buff_exp = -1e9

                    avg_rage_ev = _add_rage_window(t_s, cast_dur_s, _ev_rage_gain_per_icd)
                    rg_m_ev = 1.0 + M.effective_rage(avg_rage_ev, rage_eff) / 100.0
                    tot_rage_area += avg_rage_ev * cast_dur_s

                    # Progressive average zone radius during this cast (6.0m base -> +10% per realized killing blow, cap 12.0m)
                    avg_kills_prog = 0.5 * min(10.0, float(realized_kills))
                    cast_radius_m = min(12.0, 6.0 * (1.0 + 0.10 * avg_kills_prog) * _ev_aoe_sqrt)
                    end_radius_m = min(12.0, 6.0 * (1.0 + 0.10 * min(10.0, float(realized_kills))) * _ev_aoe_sqrt)

                    cast_phys_tot = (
                        _ev_phys_scaled
                        * ev_vamp_phys_m
                        * rg_m_ev
                        * rf2_m_cast
                        * avg_flicker_m
                        * eff_flickers
                        * per_target_flicker_m
                    )
                    cast_nonphys_tot = (
                        (_ev_hit_scaled - _ev_phys_scaled)
                        * rg_m_ev
                        * rf2_m_cast
                        * avg_flicker_m
                        * eff_flickers
                        * per_target_flicker_m
                    )
                    cast_dmg_tot = cast_phys_tot + cast_nonphys_tot
                    tot_dmg += cast_dmg_tot
                    tot_phys_dmg += cast_phys_tot
                    if rarity == "rare" and n_mobs == 1 and not continuous_combat:
                        rare_rem_hp = max(0.0, rare_rem_hp - cast_dmg_tot)
                    if ev_vamp_now:
                        tot_ev_vamp_phys_dmg += cast_phys_tot
                    tot_cost += _ev_mana
                    t_s += cast_dur_s
                    tot_ev_time_s += cast_dur_s
                    chained_done = max(0, realized_kills - active_pack_mobs) if kills_chained_next > 0 else 0
                    tot_dist_m += pack_spacing_m if chained_done > 0 else min(pack_spacing_m, end_radius_m) * 0.25
                    tot_ev_casts += 1
                    tot_ev_flickers += eff_flickers
                    tot_ev_kills += float(realized_kills)
                    tot_ev_radius_sum += cast_radius_m
                    # Strict Priority-1 invariant (`Eviscerate.txt:49`): ZERO Frenzy gained during Eviscerate!
                    tot_frenzy_during_ev += max(0.0, frenzy - (frenzy_before_ev - frenzy_spent_now))
                    pack_fresh = False
                    if not continuous_combat:
                        if realized_kills < active_pack_mobs:
                            # Survivors remain in the current pack
                            pack_rem_mobs = active_pack_mobs - realized_kills
                            at_pack = True
                        elif chained_done > 0 and chained_done < n_mobs:
                            # Advanced into the chained pack, leaving only its un-killed survivors
                            pack_rem_mobs = n_mobs - chained_done
                            at_pack = True
                        else:
                            # Current pack (and any chained pack) is completely cleared: MUST walk to the next un-engaged pack!
                            pack_rem_mobs = 0
                            at_pack = False
                    continue

                # 3. Frenzy < 1 (or Zerphi Glory < 50): Earn Frenzy OUTSIDE Eviscerate!
                #    Dash-first mapping (`use_rending_dash=True`): ordinary trash packs use Rending Dash only
                #    (reserving WS3 Dual Greentusk Engage for tough rares & bosses, matching the 2-button guide!).
                #    Without Rending Dash, WS3 Engage runs on ordinary packs too (matching recurring_setup_inputs).
                _eng_allowed_sc = bool(_ws3_greentusk_active and (rarity == "rare" or not _ev_uses_rd_frenzy))
                _eng_below_max_now = bool(_eng_has_rage3 and rage_m < ws3_max_rage_clear - 1e-6)
                _eng_ovh_now = _ev_eng_ovh_s_below_max if _eng_below_max_now else _ev_eng_ovh_s
                if _eng_allowed_sc and t_s >= next_eng_t - 1e-9 and rem_t > _eng_ovh_now:
                    _break_fb_cyc()
                    t_eng0 = t_s
                    # Leaving WS1 2H Sword to WS3 Dual Greentusk clamps Rage to `ws3_max_rage_clear`!
                    if rage_m > ws3_max_rage_clear + 1e-9:
                        rage_m = ws3_max_rage_clear
                    # Engage resolves as a single melee cast (< 0.50s ICD per `Keywords.txt:559-561`), so at most
                    # ONE Rage gain per cast is eligible (NEVER include the 0.35s setup overhead in the ICD window!).
                    _eng_cast_clr_now = 1.0 / max(
                        1.0, _eng_clear_aps_below_max if _eng_below_max_now else _eng_clear_aps
                    )
                    _t_eng_hit_clr = t_s + _ws3_swap_s + _eng_cast_clr_now
                    if _ev_eng_rage_gain_per_icd > 0.0 and _t_eng_hit_clr >= next_rage_icd_t - 1e-12:
                        _r_eng_before = rage_m
                        _gained_eng = min(max(0.0, ws3_max_rage_clear - rage_m), _ev_eng_rage_gain_per_icd)
                        rage_m += _gained_eng
                        tot_rage_gen += _gained_eng
                        next_rage_icd_t = _t_eng_hit_clr + 0.50
                        tot_rage_area += 0.5 * (_r_eng_before + rage_m) * _eng_ovh_now
                    else:
                        tot_rage_area += rage_m * _eng_ovh_now
                    t_s += _eng_ovh_now
                    tot_setup_s += _eng_ovh_now
                    tot_cost += _ev_eng_cost
                    tot_gen_cost += _ev_eng_cost
                    tot_other_life_spent += _ev_eng_life_c
                    if _ev_has_zerphi:
                        zerphi_glory = min(50.0, zerphi_glory + 0.05 * _ev_eng_life_c)
                    _grant_frenzy(_ev_eng_frenzy_yield)
                    if _eng_has_ancestral_adv and t_eng0 >= aa_clr_cd_until - 1e-9:
                        if aa_clr_buff_exp > 0.0 and t_eng0 > aa_clr_buff_exp:
                            tot_aa_clr_expired += 1
                        tot_aa_clr_procs += 1
                        aa_clr_cd_until = t_eng0 + 2.0
                        aa_clr_buff_exp = t_eng0 + 8.0
                    tot_eng_casts += 1
                    active_ws = 3
                    next_eng_t = t_s + max(2.8, _eng_ovh_now + 1.8)
                    _tick_non_ev_passives(t_eng0, _eng_ovh_now, in_combat=True)
                    continue

                # Rending Dash pack kill/cull (0.0 on lone tough rare; cold-start requires own 1-shot or pre-damage!)
                rd_p_kill = 0.0
                _rd_meg_ready_kill = (not rd_has_meginord) or (rd_meg_glory_clr >= 30.0 - 1e-9)
                if (
                    _ev_uses_rd_frenzy
                    and _rd_meg_ready_kill
                    and rarity != "rare"
                    and n_mobs > 1
                    and t_s >= next_rd_t - 1e-9
                ):
                    rg_rd_chk = 1.0 + M.effective_rage(rage_m, rage_eff) / 100.0
                    rd_dmg_chk = u_rd_tot * rg_rd_chk
                    pack_ov_rd = 0.80 if n_mobs >= 6 else 0.70
                    if pack_fresh:
                        p_fr = min(1.0, max(0.0, (rd_dmg_chk / max(1.0, _MOB_LIFE) - 0.85) / 0.30))
                        rd_p_kill = p_fr * pack_ov_rd
                    else:
                        rd_lethal = min(_MOB_LIFE, max(0.35 * _MOB_LIFE, rd_dmg_chk))
                        rd_p_kill = min(1.0, rd_lethal / max(1.0, _MOB_LIFE)) * pack_ov_rd

                _rd_atk_t_combat = (
                    clr_rd_atk_t_below_max if (rd_has_rage3 and rage_m < float(max_rage_clear) - 1e-6) else clr_rd_atk_t
                )
                if rd_p_kill > 0.20 and rem_t > _rd_atk_t_combat:
                    _break_fb_cyc()
                    _ensure_ws(1, in_combat_sw=True)
                    rem_t = total_dur_s - t_s
                    if rem_t <= _rd_atk_t_combat:
                        continue
                    t_rd0 = t_s
                    avg_r_rd = _add_rage_window(t_s, _rd_atk_t_combat, _ev_rd_rage_gain_per_icd)
                    tot_rage_area += avg_r_rd * _rd_atk_t_combat
                    rg_rd = 1.0 + M.effective_rage(avg_r_rd, rage_eff) / 100.0
                    tot_dmg += u_rd_tot * rg_rd
                    tot_phys_dmg += u_rd_tot * rg_rd * 0.85
                    tot_cost += _ev_rd_cost
                    tot_gen_cost += _ev_rd_cost
                    tot_other_life_spent += _rd_l_c
                    if _ev_has_zerphi:
                        zerphi_glory = min(50.0, zerphi_glory + 0.05 * _rd_l_c)
                    t_s += _rd_atk_t_combat
                    tot_setup_s += _rd_atk_t_combat
                    tot_dist_m += _rd_atk_t_combat * _ev_walk_mps
                    tot_rd_casts += 1
                    if rd_has_meginord:
                        rd_meg_glory_clr = 0.0
                    next_rd_t = t_s + max(1.6, _rd_eff_cd_s)
                    # Conservative pack kill Frenzy: 1 per normal kill (~1.4 on dense/standard, ~1.05 on sparse)
                    rd_yield = rd_p_kill * (1.8 if n_mobs >= 6 else 1.5)
                    _grant_frenzy(rd_yield)
                    _tick_non_ev_passives(t_rd0, _rd_atk_t_combat, in_combat=True)
                    pack_fresh = False
                    if not continuous_combat:
                        rd_kills = min(pack_rem_mobs, max(1 if rd_p_kill >= 0.5 else 0, round(rd_yield)))
                        pack_rem_mobs = max(0, pack_rem_mobs - rd_kills)
                        if pack_rem_mobs <= 0:
                            at_pack = False
                    continue

                if _ev_uses_map_smark and t_s >= next_smark_t - 1e-9 and rem_t > SMARK_CAST_T + 0.15:
                    _break_fb_cyc()
                    _ensure_ws(2, in_combat_sw=True)
                    rem_t = total_dur_s - t_s
                    if rem_t <= SMARK_CAST_T + 0.15:
                        continue
                    t_sm0 = t_s
                    tot_rage_area += rage_m * SMARK_CAST_T
                    t_s += SMARK_CAST_T
                    tot_setup_s += SMARK_CAST_T
                    tot_dist_m += SMARK_CAST_T * smark_mps_clr
                    tot_cost += _ev_sm_cost
                    tot_gen_cost += _ev_sm_cost
                    tot_other_life_spent += _sm_l_c
                    if _ev_has_zerphi:
                        zerphi_glory = min(50.0, zerphi_glory + 0.05 * _sm_l_c)
                    tot_smark_casts += 1
                    next_smark_t = t_s + max(2.0, float(clr_smark_cd))
                    # Spin fallback Cyclone briefly to crit and consume Sniper's Mark
                    dt_sm_fb = min(
                        total_dur_s - t_s,
                        max(0.20, 1.0 / max(1.0, _ev_fb_hits_s * cyc_dw_hit_mult * max(0.10, _ev_non_ev_crit_p))),
                    )
                    _sm_rf2_m = _start_or_continue_fb_cyc()
                    avg_r_fb = _add_rage_window(t_s, dt_sm_fb, _ev_fb_cyc_rage_gain_per_icd)
                    tot_rage_area += avg_r_fb * dt_sm_fb
                    rg_fb = 1.0 + M.effective_rage(avg_r_fb, rage_eff) / 100.0
                    _sm_fb_dmg = _ev_fb_spin_dps_u * rg_fb * _sm_rf2_m * dt_sm_fb
                    tot_dmg += _sm_fb_dmg
                    tot_phys_dmg += _ev_fb_spin_phys_u * rg_fb * _sm_rf2_m * dt_sm_fb
                    if rarity == "rare" and n_mobs == 1 and not continuous_combat:
                        rare_rem_hp = max(0.0, rare_rem_hp - _sm_fb_dmg)
                    tot_cost += _ev_fb_cyc_cost_s * dt_sm_fb
                    tot_gen_cost += _ev_fb_cyc_cost_s * dt_sm_fb
                    tot_other_life_spent += _ev_fb_cyc_life_s * dt_sm_fb
                    if _ev_has_zerphi:
                        zerphi_glory = min(50.0, zerphi_glory + 0.05 * _ev_fb_cyc_life_s * dt_sm_fb)
                    t_s += dt_sm_fb
                    tot_fb_time_s += dt_sm_fb
                    tot_dist_m += dt_sm_fb * _ev_fb_spin_mps
                    sm_yield = 2.0 if rarity == "rare" else 1.0
                    _grant_frenzy(
                        sm_yield
                        * (1.0 - (1.0 - _ev_non_ev_crit_p) ** max(1.0, _ev_fb_hits_s * cyc_dw_hit_mult * dt_sm_fb))
                    )
                    _tick_non_ev_passives(t_sm0, SMARK_CAST_T + dt_sm_fb, in_combat=True)
                    pack_fresh = False
                    if not continuous_combat:
                        sm_fb_kills = min(pack_rem_mobs, int(_sm_fb_dmg / max(1.0, mob_hp_sc)))
                        pack_rem_mobs = max(0, pack_rem_mobs - sm_fb_kills)
                        if pack_rem_mobs <= 0:
                            at_pack = False
                    continue

                # Fallback Set II Cyclone spinning while waiting for Frenzy / CDs (builds Rage & damages pack!)
                # Charges 0.25s WS1<->WS2 swap overhead ONLY on actual weapon-set transitions (`active_ws != 2`).
                next_wake = total_dur_s
                if _ev_uses_rd_frenzy and rarity != "rare" and n_mobs > 1:
                    next_wake = min(next_wake, max(t_s + 0.40, next_rd_t))
                if _ev_uses_map_smark:
                    next_wake = min(next_wake, max(t_s + 0.40, next_smark_t))
                if bp.use_blood_rage:
                    next_wake = min(next_wake, max(t_s + 0.50, next_br_t))
                if _eng_allowed_sc:
                    next_wake = min(next_wake, max(t_s + 0.40, next_eng_t))
                if "Combat Frenzy" in active_spirit_gems:
                    next_wake = min(next_wake, max(t_s + 0.50, next_cf_t))
                if eff_bait_and_switch:
                    next_wake = min(next_wake, max(t_s + 0.50, next_bs_t))
                _ensure_ws(2, in_combat_sw=True)
                rem_t = total_dur_s - t_s
                if rem_t <= 1e-6:
                    break
                t_fb0 = t_s
                dt_fb = min(rem_t, max(0.35, min(1.0, next_wake - t_s)))
                _fb_rf2_m = _start_or_continue_fb_cyc()
                avg_r_fb2 = _add_rage_window(t_s, dt_fb, _ev_fb_cyc_rage_gain_per_icd)
                tot_rage_area += avg_r_fb2 * dt_fb
                rg_fb2 = 1.0 + M.effective_rage(avg_r_fb2, rage_eff) / 100.0
                _fb2_dmg = _ev_fb_spin_dps_u * rg_fb2 * _fb_rf2_m * dt_fb
                tot_dmg += _fb2_dmg
                tot_phys_dmg += _ev_fb_spin_phys_u * rg_fb2 * _fb_rf2_m * dt_fb
                if rarity == "rare" and n_mobs == 1 and not continuous_combat:
                    rare_rem_hp = max(0.0, rare_rem_hp - _fb2_dmg)
                tot_cost += _ev_fb_cyc_cost_s * dt_fb
                tot_gen_cost += _ev_fb_cyc_cost_s * dt_fb
                tot_other_life_spent += _ev_fb_cyc_life_s * dt_fb
                if _ev_has_zerphi:
                    zerphi_glory = min(50.0, zerphi_glory + 0.05 * _ev_fb_cyc_life_s * dt_fb)
                _live_fb_mobs = 1 if rarity == "rare" else max(0, pack_rem_mobs)
                _fb_kills_est = 0 if continuous_combat else min(_live_fb_mobs, int(_fb2_dmg / max(1.0, mob_hp_sc)))
                _avg_live_fb = 1.0 if rarity == "rare" else max(0.0, float(_live_fb_mobs) - 0.5 * float(_fb_kills_est))
                if _ev_has_meginord and _avg_live_fb > 0.0:
                    _mp_fb = 2.5 if rarity == "rare" else 0.5 * _avg_live_fb
                    ev_meg_glory = min(30.0, ev_meg_glory + _mp_fb * max(1.0, dt_fb / 0.50))
                if rd_has_meginord and _avg_live_fb > 0.0:
                    _mp_fb_r = 2.5 if rarity == "rare" else 0.5 * _avg_live_fb
                    rd_meg_glory_clr = min(30.0, rd_meg_glory_clr + _mp_fb_r * max(1.0, dt_fb / 0.50))
                t_s += dt_fb
                tot_fb_time_s += dt_fb
                tot_dist_m += dt_fb * _ev_fb_spin_mps
                _tick_non_ev_passives(t_fb0, dt_fb, in_combat=True)
                _try_blood_rage_outside_ev()
                pack_fresh = False
                if not continuous_combat:
                    fb_kills = min(pack_rem_mobs, int(_fb2_dmg / max(1.0, mob_hp_sc)))
                    pack_rem_mobs = max(0, pack_rem_mobs - fb_kills)
                    if pack_rem_mobs <= 0:
                        at_pack = False

            tot_el = max(0.01, t_s)
            avg_rad_sc = (
                (tot_ev_radius_sum / tot_ev_casts) if tot_ev_casts > 0 else round(min(12.0, 6.0 * _ev_aoe_sqrt), 2)
            )
            net_mps_sc = tot_dist_m / tot_el
            net_ms_pct_sc = (net_mps_sc / M.BASE_WALK_SPEED_MPS - 1.0) * 100.0
            presses_sc = tot_ev_casts + tot_rd_casts + tot_smark_casts + tot_br_casts + tot_eng_casts
            return {
                "scenario": sc_name,
                "effective_dps": round(tot_dmg / tot_el),
                "effective_phys_dps": round(tot_phys_dmg / tot_el),
                "elapsed_s": round(tot_el, 3),
                "ev_casts": tot_ev_casts,
                "ev_time_s": round(tot_ev_time_s, 3),
                "fallback_cyclone_s": round(tot_fb_time_s, 3),
                "travel_time_s": round(tot_travel_s, 3),
                "setup_downtime_s": round(tot_setup_s, 3),
                "setup_downtime_frac": round(tot_setup_s / tot_el, 4),
                "ev_uptime_frac": round(tot_ev_time_s / tot_el, 4),
                "avg_flickers_per_cast": round(tot_ev_flickers / max(1, tot_ev_casts), 2),
                "avg_kills_per_cast": round(tot_ev_kills / max(1, tot_ev_casts), 2),
                "avg_radius_m": round(avg_rad_sc, 2),
                "charges_earned": round(tot_frenzy_earned, 2),
                "charges_spent": round(tot_frenzy_spent, 2),
                "charges_overflow": round(tot_frenzy_overflow, 2),
                "frenzy_gained_during_ev": round(tot_frenzy_during_ev, 6),
                "rd_casts": tot_rd_casts,
                "smark_casts": tot_smark_casts,
                "br_casts": tot_br_casts,
                "eng_casts": tot_eng_casts,
                "bs_deflect_procs": tot_bs_procs,
                "setup_presses_per_10s": round(
                    (tot_rd_casts + tot_smark_casts + tot_br_casts + tot_eng_casts) * 10.0 / tot_el, 2
                ),
                "total_presses_per_10s": round(presses_sc * 10.0 / tot_el, 2),
                "net_combat_mps": round(net_mps_sc, 3),
                "net_effective_ms_pct": round(net_ms_pct_sc, 1),
                "cost_per_s": round(tot_cost / tot_el, 1),
                "gen_cost_per_s": round(tot_gen_cost / tot_el, 1),
                "other_life_spend_s": round(tot_other_life_spent / tot_el, 1),
                "avg_rage": round(tot_rage_area / tot_el, 2),
                "rage_gen_s": round(tot_rage_gen / tot_el, 4),
                "rf2_rage_s": round(tot_rf2_spent / tot_el, 4),
                "br_rage_s": round(tot_br_spent / tot_el, 4),
                "br_frenzy_s": round(tot_br_frenzy / tot_el, 4),
                "ev_vamp_casts": tot_ev_vamp_casts,
                "ev_vamp_phys_dps": round(tot_ev_vamp_phys_dmg / tot_el, 1),
                "aa_clr_procs": tot_aa_clr_procs,
                "aa_clr_blocked_conditional": tot_aa_clr_blocked_cond,
                "aa_clr_expired": tot_aa_clr_expired,
            }

        # Evaluate ALL 4 chronological Eviscerate scenarios matching Cyclone's benchmark (cold 0 Frenzy / 0 Rage!)
        ev_sc_dense = _run_eviscerate_scenario(
            sc_name="dense_packs",
            total_dur_s=24.0,
            pack_spacing_m=4.5,
            rarity="normal",
            n_mobs=10,
            enemy_atk_rate_s=1.20,
        )
        ev_sc_multi = _run_eviscerate_scenario(
            sc_name="multi_pack_chain",
            total_dur_s=24.0,
            pack_spacing_m=6.0,
            rarity="normal",
            n_mobs=6,
            enemy_atk_rate_s=0.90,
        )
        ev_sc_sparse = _run_eviscerate_scenario(
            sc_name="sparse_packs",
            total_dur_s=24.0,
            pack_spacing_m=11.0,
            rarity="normal",
            n_mobs=3,
            enemy_atk_rate_s=0.55,
        )
        ev_sc_tough = _run_eviscerate_scenario(
            sc_name="tough_rare",
            total_dur_s=12.0,
            pack_spacing_m=0.0,
            rarity="rare",
            n_mobs=1,
            enemy_atk_rate_s=0.80,
            continuous_combat=True,
        )
        _ev_sc_weights = (
            (0.20, ev_sc_dense),
            (0.45, ev_sc_multi),
            (0.20, ev_sc_sparse),
            (0.15, ev_sc_tough),
        )
        _ev_clear_dps = sum(w * float(sc["effective_dps"]) for w, sc in _ev_sc_weights) + _clear_add_dps
        _ev_phys_clear_dps = sum(w * float(sc["effective_phys_dps"]) for w, sc in _ev_sc_weights)
        _ev_radius_m = sum(w * float(sc["avg_radius_m"]) for w, sc in _ev_sc_weights)
        _ev_avg_rage = sum(w * float(sc["avg_rage"]) for w, sc in _ev_sc_weights)
        _ev_rage_gen_s = sum(w * float(sc["rage_gen_s"]) for w, sc in _ev_sc_weights)
        _ev_rf2_rage_s = sum(w * float(sc["rf2_rage_s"]) for w, sc in _ev_sc_weights)
        _ev_br_rage_s = sum(w * float(sc["br_rage_s"]) for w, sc in _ev_sc_weights)
        _ev_br_frenzy_s = sum(w * float(sc["br_frenzy_s"]) for w, sc in _ev_sc_weights)
        _ev_frenzy_gen_s = sum(
            w * (float(sc["charges_earned"]) / max(0.01, float(sc["elapsed_s"]))) for w, sc in _ev_sc_weights
        )
        _ev_frenzy_spent_s = sum(
            w * (float(sc["charges_spent"]) / max(0.01, float(sc["elapsed_s"]))) for w, sc in _ev_sc_weights
        )
        _ev_frenzy_surplus_s = sum(
            w * (float(sc["charges_overflow"]) / max(0.01, float(sc["elapsed_s"]))) for w, sc in _ev_sc_weights
        )
        _ev_tot_flickers = float(ev_sc_multi["avg_flickers_per_cast"])
        _ev_casts_multi = int(ev_sc_multi["ev_casts"])
        _ev_cycle_s = float(ev_sc_multi["elapsed_s"]) / float(_ev_casts_multi) if _ev_casts_multi > 0 else 24.0
        _ev_frenzy_used = (
            max(
                1,
                round(
                    float(ev_sc_multi["charges_spent"]) / max(1, _ev_casts_multi) / max(0.05, 1.0 - _ev_p_keep_frenzy)
                ),
            )
            if _ev_casts_multi > 0
            else 0
        )
        _ev_br_active = bool(bp.use_blood_rage and any(int(sc["br_casts"]) > 0 for _, sc in _ev_sc_weights))
        if _ev_br_active:
            _ev_frenzy_sources.append("blood_rage")
            if not any("Blood Rage" in s for s in map_recurring_setups + map_optional_setups):
                map_optional_setups.append(f"Blood Rage (UsableWhileMoving every ~{round(_ev_br_cd_s, 1)}s -> Frenzy)")

        _ev_setup_presses_10s = sum(w * float(sc["setup_presses_per_10s"]) for w, sc in _ev_sc_weights)
        _ev_berserk_drain_s = (0.001 * clear_life * _ev_avg_rage) if use_berserk else 0.0
        _ev_zerphi_ok = (not _ev_has_zerphi) or (int(ev_sc_multi["ev_casts"]) > 0)
        if not _ev_zerphi_ok:
            _ev_clear_dps = 0.0
            _ev_phys_clear_dps = 0.0

        _ev_cost_s_raw = sum(w * float(sc["cost_per_s"]) for w, sc in _ev_sc_weights)
        _ev_frenzy_gen_cost_s = sum(w * float(sc["gen_cost_per_s"]) for w, sc in _ev_sc_weights)
        _ev_cost_s = (
            _ev_cost_s_raw
            + (_ev_berserk_drain_s if has_blood_magic else 0.0)
            + (clr_sevira_drain_s if (has_blood_magic and _sevira_on_clear) else 0.0)
        )
        _ev_hits_s = (float(ev_sc_multi["ev_casts"]) * float(ev_sc_multi["avg_flickers_per_cast"])) / max(
            0.01, float(ev_sc_multi["elapsed_s"])
        )
        if has_blood_magic:
            _ev_vamp_phys_dps_w = sum(w * float(sc.get("ev_vamp_phys_dps", 0.0)) for w, sc in _ev_sc_weights)
            _ev_leech_s = min(
                0.10 * clear_life * clear_recovery_rate,
                (_ev_phys_clear_dps * (leech_pct / 100.0) + _ev_vamp_phys_dps_w * 0.30)
                * clr_leech_res_m
                * clear_leech_mult
                * clear_recovery_rate,
            )
            clr_rec_s = clear_regen + _ev_leech_s + clear_on_hit * max(1.0, _ev_hits_s)
        else:
            _ev_m_leech_s = min(
                0.10 * max_mana * mom_rec_m,
                _ev_phys_clear_dps * (m_leech_pct / 100.0) * clr_leech_res_m * m_leech_amt_m * mom_rec_m,
            )
            clr_rec_s = base_m_regen + lav_eff_s + _ev_m_leech_s + mana_on_hit_flat * max(1.0, _ev_hits_s)

        _ev_br_life_rate = (
            sum(
                w * (int(sc["br_casts"]) * _ev_br_life_cost / max(0.01, float(sc["elapsed_s"])))
                for w, sc in _ev_sc_weights
            )
            if _ev_br_active
            else 0.0
        )
        _ev_frenzy_sustain_ok = bool(
            _ev_casts_multi >= 4 and int(ev_sc_sparse["ev_casts"]) >= 2 and _ev_frenzy_gen_s >= 0.35
        )
        _ev_cost_ok = bool(
            clr_rec_s >= _ev_cost_s - 1e-6
            and (
                has_blood_magic
                or life_recovery_s >= (clr_sevira_drain_s if _sevira_on_clear else 0.0) + _ev_br_life_rate - 1e-6
            )
        )
        _eviscerate_active = bool(_ev_frenzy_sustain_ok and _ev_cost_ok and _ev_zerphi_ok)

        # Update mapping rotation metadata & map_scenarios_out accurately for Eviscerate
        manual_actions_out["mapping"]["core_inputs"] = ["Eviscerate"]
        manual_actions_out["mapping"]["map_charge_route"] = _ev_eff_cr
        manual_actions_out["rotation_flags"]["map_charge_route"] = _ev_eff_cr
        manual_actions_out["mapping"]["setup_presses_per_10s"] = round(_ev_setup_presses_10s, 2)
        manual_actions_out["mapping"]["combat_button_count"] = 1 + len(map_recurring_setups) + len(map_optional_setups)
        manual_actions_out["mapping"]["ordinary_clear_button_count"] = 1 + len(map_recurring_setups)
        eff_map_charge_route = _ev_eff_cr
        map_scenarios_out = {
            **map_scenarios_out,
            "clear_skill_mode": "eviscerate",
            "dense_packs": ev_sc_dense,
            "multi_pack_chain": ev_sc_multi,
            "sparse_packs": ev_sc_sparse,
            "tough_rare": ev_sc_tough,
        }

        clear_dps = _ev_clear_dps
        _ev_bleed_apply_p = 1.0 - (1.0 - clr_bleed_ch) ** max(1.0, _ev_hits_s * 0.5) if clr_bleed_ch > 0.0 else 0.0
        _ev_tear_m = 1.50 if ("Tear" in _ev_sups and _ev_bleed_apply_p > 0.05) else 1.0
        _ev_bleed_dps = _ev_hit_base_phys * M.BLEED_BASE_DPS_FRAC * clr_bleed_mag * _ev_bleed_apply_p
        _ev_bleed_share = _ev_bleed_dps / max(1e-6, clear_dps + _ev_bleed_dps)
        clr_blood_loss_frac = min(1.0, _ev_bleed_share + (0.20 if has_blood_of_arena else 0.0))
        hob_pop_raw_est = max(
            133.5, (hob_blood_loss_pct / 100.0) * clr_blood_loss_frac * float(mon_clear_lv82.base_life)
        )
        hob_pop_ar_dr = M.enemy_armour_reduction(float(mon_clear_lv82.armour), hob_pop_raw_est)
        hob_clear_bonus_frac = (
            (hob_blood_loss_pct / 100.0) * clr_blood_loss_frac * (1.0 - hob_pop_ar_dr) if hob_active else 0.0
        )
        _ev_rq_bonus = (0.14 * clr_phys_share * _ev_tear_m) if has_herald_royal_queen else 0.0
        _ev_tramp_bonus = (
            (0.18 * _ev_tear_m) if _has_trampletoe else ((0.08 * _ev_tear_m) if _has_legacy_trampletoe else 0.0)
        )
        _ev_veno_bonus = (0.10 * _ev_bleed_apply_p * _ev_tear_m) if _has_venopuncture else 0.0
        pack_clear_mult = (
            1.0
            + hob_clear_bonus_frac * _ev_tear_m
            + hoa_clear_bonus_frac
            + _ev_rq_bonus
            + _ev_tramp_bonus
            + _ev_veno_bonus
        )
        pack_clear_dps = clear_dps * pack_clear_mult
        _eff_clear_radius_m = round(_ev_radius_m, 2)
        clear_cyc_radius_m = _eff_clear_radius_m
        clear_cyc_ms = round(sum(w * float(sc["net_effective_ms_pct"]) for w, sc in _ev_sc_weights), 1)
        clr_cost_s = _ev_cost_s
        clear_sustain_ok = _eviscerate_active
        sustain_detail["clear_sustain_ok"] = clear_sustain_ok
        sustain_detail["clear_cost_s"] = round(clr_cost_s, 1)
        sustain_detail["clear_rec_s"] = round(clr_rec_s, 1)
        sustain_detail["sustain_ok"] = bool(_boss_sustain_ok and clear_sustain_ok)
        _clear_skill_detail = {
            "mode": "eviscerate",
            "active": _eviscerate_active,
            "chronological_replay": True,
            "level": _ev_lv,
            "ad_pct": float(_ev_row["ad_pct"]),
            "frenzy_used": int(_ev_frenzy_used),
            "p_keep_frenzy": round(_ev_p_keep_frenzy, 4),
            "flickers_per_cast": round(_ev_tot_flickers, 1),
            "flicker_rate_s": round(_ev_flicker_rate, 1),
            "cycle_s": round(_ev_cycle_s, 3),
            "eff_as_mult": round(_ev_eff_as, 4),
            "effective_radius_m": _eff_clear_radius_m,
            "melee_splash": _ev_has_splash,
            "frenzy_gen_s": round(_ev_frenzy_gen_s, 3),
            "frenzy_spent_s": round(_ev_frenzy_spent_s, 3),
            "frenzy_surplus_s": round(_ev_frenzy_surplus_s, 3),
            "frenzy_gained_during_ev": round(sum(float(sc["frenzy_gained_during_ev"]) for _, sc in _ev_sc_weights), 6),
            "frenzy_gen_cost_s": round(_ev_frenzy_gen_cost_s, 1),
            "ev_rage_gen_s": round(_ev_rage_gen_s, 4),
            "rageforged_rage_s": round(_ev_rf2_rage_s, 4),
            "blood_rage_consumed_s": round(_ev_br_rage_s, 4),
            "ev_avg_rage": round(_ev_avg_rage, 2),
            "ev_berserk_drain_s": round(_ev_berserk_drain_s, 2),
            "blood_rage_active": _ev_br_active,
            "blood_rage_lv": int(_ev_br_lv) if _ev_br_active else 0,
            "blood_rage_base_cd_s": _ev_br_base_cd_s if _ev_br_active else 0.0,
            "blood_rage_cd_s": round(_ev_br_cd_s, 3) if _ev_br_active else 0.0,
            "blood_rage_life_cost": round(_ev_br_life_cost, 1) if _ev_br_active else 0.0,
            "blood_rage_frenzy_s": round(_ev_br_frenzy_s, 3),
            "frenzy_sources": _ev_frenzy_sources,
            "frenzy_sustain_ok": _ev_frenzy_sustain_ok,
            "cost_sustain_ok": _ev_cost_ok,
            "mana_cost": round(_ev_mana, 1),
            "rd_base_cd_s": _rd_base_cd_s,
            "rd_eff_cd_s": round(_rd_eff_cd_s, 3),
            "uses_rd_frenzy": _ev_uses_rd_frenzy,
            "uses_map_smark": _ev_uses_map_smark,
            "supports": sorted(_ev_sups),
            "scenarios": {
                "dense_packs": ev_sc_dense,
                "multi_pack_chain": ev_sc_multi,
                "sparse_packs": ev_sc_sparse,
                "tough_rare": ev_sc_tough,
            },
        }
    elif _clear_skill_mode == "infernal_step":
        # Priority-1 GGPK `other.lua:InfernalStepPlayer` + `Oros_Sacrifice.txt` + `Keywords.txt:Sacrificial Flame`:
        # WS1 Oro's Sacrifice (2H Sword) + WS2 Rare 2H Greatsword Worldcutter (100% 2H Swords on BOTH weapon sets!).
        # Lv13 (149% AD), 0 Mana, 0 Spirit, 49% base AS (-51% mult), max 3 Sacrificial Flames -> 2 + 3*3 = 11 teleport Strikes,
        # repeat AS multiplies ON TOP of base AS (`0.49 * 2.13 = 1.0437x`), +45% more dmg (0Q), +36% Extra Fire,
        # NO Physical Damage, Always Ignites Full Life, 400*3 = 1,200 raw Fire self-damage per cast!
        _oro_item = next(
            (it for it in items if it.slot not in ("Weapon3", "Offhand3") and it.name == "Oro's Sacrifice"), None
        )
        _has_oro_ws1_or_ws2 = bool(_oro_item is not None)
        _is_flames = 3.0
        _is_strikes = (
            INFERNAL_STEP_LV13["base_flickers"] + INFERNAL_STEP_LV13["extra_flickers_per_flame"] * _is_flames
        )  # 11
        _is_more_dmg = 1.0 + (INFERNAL_STEP_LV13["more_dmg_pct_per_flame_0q"] * _is_flames) / 100.0  # 1.45
        _is_extra_fire_pct = INFERNAL_STEP_LV13["extra_fire_pct_per_flame"] * _is_flames  # 36.0%
        # Read actual equipped Oro's Sacrifice rolled Fire damage & APS when constructed in items!
        if _oro_item is not None:
            _oro_w_fmin = float(_oro_item.computed_local.get("fire_min", 251.0))
            _oro_w_fmax = float(_oro_item.computed_local.get("fire_max", 371.0))
            _oro_base_fire = 0.5 * (_oro_w_fmin + _oro_w_fmax) if (_oro_w_fmin + _oro_w_fmax) > 0.0 else 311.0
            _oro_aps = float(_oro_item.computed_local.get("aps", 1.48)) or 1.48
        else:
            _oro_base_fire = 311.0
            _oro_aps = 1.48
        _oro_avg_fire = _oro_base_fire + 0.5 * (gg.get("glob_fire_min", 0.0) + gg.get("glob_fire_max", 0.0))
        _is_sups = set(bp.infernal_step_supports or DEFAULT_INFERNAL_STEP_SUPPORTS)
        _is_sup_dmg = 1.0
        _is_inc_as_add = 0.0
        _is_as_more_m = 1.0
        _is_inc_aoe = 0.0
        _is_aoe_more_m = 1.0
        _is_extra_cdb = 0.0
        _is_crit_more = 1.0
        _is_has_ele_focus = "Elemental Focus" in _is_sups
        _is_has_volcanic = ("Volcanic Eruption" in _is_sups) and (not _is_has_ele_focus)
        _is_has_ac2 = "Ancestral Call II" in _is_sups
        # Isolate Infernal Step Rage strictly from Cyclone's `Rage III` support!
        _is_rage_gain_per_icd = (
            (5.0 if "Rage III" in _is_sups else 0.0)
            + clear_stats.get("rage_on_melee_hit", 0.0)
            + gg.get("rage_on_melee_hit", 0.0)
        )
        _is_avg_rage = float(max_rage_clear) * 0.85 if _is_rage_gain_per_icd > 0.0 else 0.0
        _is_rage_more = 1.0 + M.effective_rage(_is_avg_rage, rage_eff) / 100.0
        for _sn in _is_sups:
            if _sn == "Fire Attunement":
                # `Fire_Attunement.txt`: +25% Gain as Extra Fire (additive into Extra Fire pool)
                _is_extra_fire_pct += 25.0
            elif _sn == "Elemental Armament II":
                # `sup_str.lua:SupportElementalArmamentPlayerTwo`: 25% more Attack Elemental Damage
                _is_sup_dmg *= 1.25
            elif _sn == "Elemental Armament I":
                _is_sup_dmg *= 1.18
            elif _sn == "Elemental Focus":
                # `sup_int.lua:SupportElementalFocusPlayer`: 25% more Elemental Damage, cannot inflict Elemental Ailments
                _is_sup_dmg *= 1.25
            elif _sn == "Close Combat II":
                # `sup_dex.lua:SupportCloseCombatPlayerTwo`: up to 30% more at melee teleport contact
                _is_sup_dmg *= 1.28
            elif _sn == "Rageforged II":
                if _is_avg_rage >= 10.0 and _is_rage_gain_per_icd > 0.0:
                    _is_rf2_up = min(1.0, (_is_rage_gain_per_icd * 2.5) / 7.0)
                    _is_sup_dmg *= 1.0 + 0.35 * _is_rf2_up
            elif _sn == "Concentrated Area":
                # `other.lua:InfernalStepPlayer` has `is_area_damage`: 30% more Area Damage, 50% less AoE
                _is_sup_dmg *= 1.30
                _is_aoe_more_m *= 0.50
            elif _sn == "Supercritical":
                _is_extra_cdb += 75.0
                _is_crit_more *= 0.80
            elif _sn == "Vorana's Siege":
                _is_sup_dmg *= 1.25
                _is_inc_aoe += 35.0
            elif _sn == "Execute II":
                _is_sup_dmg *= 1.08
            elif _sn == "Rigwald's Ferocity":
                if use_ws1_clear:
                    _is_inc_as_add += 30.0
                    _is_sup_dmg *= 0.85
                else:
                    _is_inc_as_add -= 10.0
                    _is_sup_dmg *= 1.30
            elif _sn == "Rapid Attacks II":
                # `data/poe2db_1.0/Rapid_Attacks_II.txt:13-14,50-54`: 20% INCREASED Attack Speed (additive, NOT more!).
                _is_inc_as_add += 20.0
            elif _sn == "Rapid Attacks I":
                _is_inc_as_add += 15.0
            elif _sn == "Magnified Area II":
                _is_inc_aoe += 40.0
            elif _sn == "Magnified Area I":
                _is_inc_aoe += 30.0
        # Isolate Infernal Step attack speed strictly from Cyclone-only supports (`cyc_as_sup_add`) & channeling speed!
        _is_eff_as = max(0.5, (1.0 + (clr_cyc_as_src + clr_killed_as_add + _is_inc_as_add) / 100.0) * _is_as_more_m)
        # GGPK `other.lua:InfernalStepPlayer`: `attackSpeedMultiplier = -51` (0.49x) applies to the whole skill,
        # and `flicker_strike_repeat_attack_speed_+%_final = +113%` (2.13x) multiplies ON TOP of 0.49x (`0.49 * 2.13`).
        _is_first_rate = max(0.3, _oro_aps * _is_eff_as * INFERNAL_STEP_LV13["base_as_mult"])
        _is_first_t = 1.0 / _is_first_rate
        _is_rep_rate = min(
            18.0,
            _oro_aps * _is_eff_as * INFERNAL_STEP_LV13["base_as_mult"] * INFERNAL_STEP_LV13["repeat_as_mult"],
        )
        _is_cast_dur_s = _is_first_t + (_is_strikes - 1.0) / max(0.5, _is_rep_rate)
        _is_cycle_s = max(0.85, _is_cast_dur_s + 0.25)
        manual_actions_out["mapping"]["core_inputs"] = ["Infernal Step"]
        _is_ws1_set = {str(n) for n in ws1_nodes} if use_ws1_clear else set()
        _is_has_splash = bool(
            clear_has_ruin
            or ("750" in {str(n) for n in alloc_nodes})
            or ("750" in _is_ws1_set)
            or (str(eff_anoint_nid or "") == "750")
        )
        # Volcanic Eruption (`SupportVolcanicEruptionPlayer`): 100% trigger vs Ignited enemies (Oro always ignites Full Life!).
        _is_volcanic_m = 1.45 if _is_has_volcanic else 1.0
        # Ancestral Call II (legal on Strike without HasUsageCondition): 2 spirit echoes at 50% less dmg every 3.0s
        _is_ac2_m = (1.0 + (2.0 * 0.50 * 0.70) / max(1.0, _is_cycle_s)) if _is_has_ac2 else 1.0
        _is_splash_m = (_is_volcanic_m if _is_has_splash else (0.65 * _is_volcanic_m)) * _is_ac2_m
        # Read strictly from WS1 `clear_stats` (NOT WS2 boss `tst`!)
        _is_st = clear_stats if use_ws1_clear else tst
        _is_inc_fire = (
            1.0
            + (
                _is_st["inc_fire"]
                + _is_st["inc_ele"]
                + _is_st["inc_attack"]
                + _is_st["inc_melee"]
                + _is_st["inc_sword"]
                + _is_st["inc_2h"]
                + _is_st["inc_area_dmg"]
                + _is_st["inc_generic_dmg"]
                + _is_st.get("inc_dmg_crit_8s", 0.0)
                + _is_st.get("inc_hit_vs_ailment", 0.0)
                + _is_st.get("inc_dmg_while_herald", 0.0)
                + clr_killed_dmg_add
                + gg.get("inc_attack", 0.0)
                + gg.get("inc_fire", 0.0)
            )
            / 100.0
        )
        _is_extra_fire_only_m = (
            1.0 + (_is_extra_fire_pct + _is_st.get("extra_fire_all", 0.0) + gg.get("extra_fire_all", 0.0)) / 100.0
        )
        _is_extra_all_m = (
            _is_extra_fire_only_m
            + (
                _is_st.get("extra_cold_all", 0.0)
                + _is_st.get("extra_light_all", 0.0)
                + _is_st.get("extra_chaos", 0.0)
                + gg.get("extra_light_all", 0.0)
            )
            / 100.0
        )
        # WS1 Crit multiplier honoring Hinekora's Sight Inevitable Crits & Supercritical
        _is_cdb_eff = float(cdb_base_ws1 if use_ws1_clear else cdb_base) + _is_extra_cdb / 100.0
        _is_raw_pc = min(1.0, max(0.0, float(p_crit_ws1 if use_ws1_clear else p_crit) * _is_crit_more))
        _is_crit_m = _crit_exp(_is_raw_pc, hit_chance_clear, _is_cdb_eff).damage_multiplier
        _is_hit_base = (
            _oro_avg_fire
            * (INFERNAL_STEP_LV13["ad_pct"] / 100.0)
            * _is_more_dmg
            * _is_sup_dmg
            * float(_is_rage_more)
            * _is_inc_fire
            * _is_crit_m
            * hit_chance_clear
            * (1.0 - float(mon_clear_lv82.fire_res))
        )
        # Priority-1 Ignite (`Keywords.txt:303-333`): ONLY Fire damage contributes to Ignite magnitude!
        # Extra Cold, Lightning, and Chaos contribute to Hit DPS ONLY, NEVER Ignite DPS!
        _is_hit_fire_only = _is_hit_base * _is_extra_fire_only_m
        _is_hit_fire = _is_hit_base * _is_extra_all_m
        # Priority-1 Ignite DoT (`Oros_Sacrifice.txt:50-55` Always Ignites Full Life, `Keywords.txt:Ignite` = 20%/s
        # of post-mitigation Fire Hit, single strongest Ignite instance; 0 if Elemental Focus disables ailments!).
        # Skill-specific supports apply to Infernal Step ONLY if socketed on Infernal Step (ZERO Cyclone leakage!).
        _is_only_clear_mult = (1.14 if ("Fan The Flames II" in _is_sups or "Fan The Flames I" in _is_sups) else 1.0) * (
            1.10 if ("Sevira's Devotion" in _is_sups) else 1.0
        )
        _is_ignite_dps = 0.0 if _is_has_ele_focus else (_is_hit_fire_only * 0.20 * _is_splash_m * _is_only_clear_mult)
        _is_hit_clear_dps = (
            ((_is_hit_fire * _is_strikes) / _is_cycle_s) * _is_splash_m * _clear_mult_extra * _is_only_clear_mult
        )
        _is_clear_dps = _is_hit_clear_dps + _is_ignite_dps + _clear_add_dps
        # Strict Fire self-damage + zero-Phys-Leech WS1 sustain gate!
        _is_self_fire_raw = INFERNAL_STEP_LV13["self_fire_per_flame"] * _is_flames  # 1,200 raw Fire
        _is_self_fire_post = _is_self_fire_raw * (1.0 - net_fire / 100.0)  # 300.0 at 75% Fire Res
        _is_self_fire_dps = _is_self_fire_post / _is_cycle_s
        # Oro's Sacrifice has NO Physical Damage -> WS1 Phys Life Leech is STRICTLY 0.0!
        # Recovery MUST come from Fire Life Leech (`eff_vaal_artefacts` / `bp.vaal_fire_leech`), regen, Life Recoup, LoK, or LoH!
        _is_fire_leech_pct = 5.0 if (eff_vaal_artefacts or bp.vaal_fire_leech) else 0.0
        _is_fire_leech_s = min(
            0.10
            * clear_life
            * (1.0 + (clear_stats["inc_life_recovery_rate"] + gg.get("inc_life_recovery_rate", 0.0)) / 100.0),
            _is_hit_clear_dps * (_is_fire_leech_pct / 100.0) * clr_leech_res_m,
        )
        _is_recoup_s = (
            _is_self_fire_post * ((_is_st.get("life_recoup_pct", 0.0) + gg.get("life_recoup_pct", 0.0)) / 100.0) / 8.0
        )
        _is_lok_s = (0.04 * clear_life * 2.5) if use_cannibalism else 0.0
        _is_regen_s = (
            0.0
            if (life_regen_to_es or has_vaal_pact)
            else (
                gg.get("life_regen_flat", 0.0)
                + clear_stats.get("life_regen_flat", 0.0)
                + clear_life * (vit_regen_pct + clear_stats["life_regen_pct"]) / 100.0
            )
        )
        _is_ws1_rec_s = (
            _is_fire_leech_s + _is_regen_s + _is_recoup_s + _is_lok_s + life_on_hit_flat * (_is_strikes / _is_cycle_s)
        )
        _is_ws1_drain_s = _is_self_fire_dps + (clr_berserk_drain_s if has_blood_magic else 0.0) + clr_sevira_drain_s
        _is_sustain_ok = bool(
            _has_oro_ws1_or_ws2
            and (_is_ws1_rec_s >= _is_ws1_drain_s - 1e-6)
            and (clear_life - _is_self_fire_post > 0.5 * clear_life)
        )
        _infernal_step_active = _is_sustain_ok
        clear_dps = _is_clear_dps
        # Oro's Sacrifice deals NO Physical Damage -> 0 Phys Bleed / Blood Loss -> 0 Herald of Blood bonus (zero Cyclone leak!)
        # Herald of Ash (`Herald_of_Ash.txt:51-64`): if single hit overkills Lv82 mob by >= 20% max Life, 1.2m unscalable
        # Fire Ignite explosion at 54% (Lv20 20Q) of Overkill damage (20%/s DoT)!
        clr_blood_loss_frac = 0.0
        hob_clear_bonus_frac = 0.0
        if hoa_active and _is_hit_fire > 1.20 * float(mon_clear_lv82.base_life):
            _hoa_ovk_frac = min(1.0, (_is_hit_fire - float(mon_clear_lv82.base_life)) / max(1.0, _is_hit_fire))
            hoa_clear_bonus_frac = min(0.12, 0.54 * 0.20 * _hoa_ovk_frac * (1.0 - float(mon_clear_lv82.fire_res)))
        # Isolate Infernal Step pack bonuses from Cyclone's `Tear` (`_tear_on_kill_m`); Oro's Sacrifice has 0 Phys Bleed!
        _is_tramp_bonus = 0.18 if _has_trampletoe else (0.08 if _has_legacy_trampletoe else 0.0)
        pack_clear_mult = 1.0 + hoa_clear_bonus_frac + _is_tramp_bonus
        pack_clear_dps = clear_dps * pack_clear_mult
        # Strictly isolate Infernal Step AoE from Cyclone-only support gems (`base_char_inc_aoe + _is_inc_aoe`)!
        _eff_clear_radius_m = round(
            6.5 * math.sqrt(max(0.2, (1.0 + (base_char_inc_aoe + _is_inc_aoe) / 100.0) * _is_aoe_more_m)), 2
        )
        clear_cyc_radius_m = _eff_clear_radius_m
        clear_cyc_ms = max(clear_cyc_ms, clear_walk_ms)
        clr_cost_s = _is_ws1_drain_s
        clr_rec_s = _is_ws1_rec_s
        clear_sustain_ok = _is_sustain_ok
        sustain_detail["clear_sustain_ok"] = clear_sustain_ok
        sustain_detail["clear_cost_s"] = round(clr_cost_s, 1)
        sustain_detail["clear_rec_s"] = round(clr_rec_s, 1)
        sustain_detail["sustain_ok"] = bool(_boss_sustain_ok and clear_sustain_ok)
        _clear_skill_detail = {
            "mode": "infernal_step",
            "active": _infernal_step_active,
            "has_oro": _has_oro_ws1_or_ws2,
            "level": 13,
            "ad_pct": 149.0,
            "sacrificial_flames": 3,
            "strikes_per_cast": int(_is_strikes),
            "repeat_rate_s": round(_is_rep_rate, 3),
            "eff_as_mult": round(_is_eff_as, 4),
            "cast_dur_s": round(_is_cast_dur_s, 3),
            "effective_radius_m": _eff_clear_radius_m,
            "melee_splash": _is_has_splash,
            "ignite_dps": round(_is_ignite_dps, 1),
            "self_fire_raw_per_cast": round(_is_self_fire_raw, 1),
            "self_fire_post_res_per_cast": round(_is_self_fire_post, 1),
            "self_fire_dps": round(_is_self_fire_dps, 1),
            "ws1_phys_leech_s": 0.0,
            "ws1_fire_leech_s": round(_is_fire_leech_s, 1),
            "ws1_total_rec_s": round(_is_ws1_rec_s, 1),
            "sustain_ok": _is_sustain_ok,
            "volcanic_eruption": _is_has_volcanic,
            "supports": sorted(_is_sups),
        }
    elif _clear_skill_mode == "blade_plunge":
        # Priority-1 `Blade_Plunge.txt`, `act_str.lua:BladePlungePlayer` (Tier 5, 2H Sword, Channelling):
        # Lv20: 53.45 Mana/s, 90% AS, 94% plunge + 3+1(20Q)=4 fissures triggering Buried Blades (78% AD eruption)
        # + Primed explosions (120% x 2.5 = 300% AD @1.8m radius) + Blood Ground / Sand Disks.
        # Stationary 2-attack primed channel imposes clear movement penalty vs moving Cyclone!
        _bp_base_lv = {"early": 17, "mid": 19, "late": 19, "chase": 20}[tier_norm]
        _bp_lv = max(5, min(30, int(_bp_base_lv + melee_plus + sword_plus + all_plus)))
        _bp_row = BLADE_PLUNGE_FULL[_bp_lv]
        _bp_sups = set(bp.blade_plunge_supports or DEFAULT_BLADE_PLUNGE_SUPPORTS)
        _bp_cost_m = 1.0
        _bp_more_dmg = 1.0
        _bp_inc_as_add = 0.0
        _bp_inc_aoe = 0.0
        _gm_all_bp = GM.load_all_gem_meta()
        for _sn in _bp_sups:
            _cm_v = _gm_all_bp[_sn].cost_multiplier_pct if _sn in _gm_all_bp else None
            if _cm_v:
                _bp_cost_m *= float(_cm_v) / 100.0
            if _sn in ("Brutality II", "Close Combat II", "Heavy Swing"):
                _bp_more_dmg *= 1.25
            elif _sn == "Heft":
                _bp_more_dmg *= 1.15
            elif _sn == "Rapid Attacks II":
                _bp_inc_as_add += 20.0
            elif _sn == "Rapid Attacks I":
                _bp_inc_as_add += 15.0
            elif _sn == "Magnified Area II":
                _bp_inc_aoe += 40.0
        _bp_eff_as = max(0.5, 1.0 + (clr_cyc_as_src + clr_killed_as_add + _bp_inc_as_add) / 100.0)
        _bp_atk_t = 1.0 / max(0.3, float(agg["weapon_aps"]) * _bp_eff_as * 0.90)
        # Primed Blade Plunge requires 2 attack times channelling + 0.25s pack step
        _bp_chan_t = 2.0 * _bp_atk_t
        _bp_cycle_s = max(0.70, _bp_chan_t + 0.25)
        manual_actions_out["mapping"]["core_inputs"] = ["Blade Plunge"]
        # Pack damage per cycle: 1x plunge (94%) + 2.0x blade eruptions (78%) + 2.5x primed explosions (120% * 2.5 = 300%)
        _bp_tot_ad_pct = (
            float(_bp_row["ad_pct"]) + 2.0 * float(_bp_row["eruption_pct"]) + 2.5 * float(_bp_row["exp_pct"]) * 2.5
        )
        _bp_inc_tot = (
            1.0
            + (
                tst["inc_phys"]
                + tst["inc_melee"]
                + tst["inc_attack"]
                + tst["inc_sword"]
                + tst["inc_2h"]
                + tst["inc_area_dmg"]
                + tst["inc_generic_dmg"]
                + gg.get("inc_phys", 0.0)
                + gg.get("inc_attack", 0.0)
            )
            / 100.0
        )
        _bp_hit_raw = (
            base_p_hit
            * (_bp_tot_ad_pct / 100.0)
            * _bp_more_dmg
            * float(clr_rage_more)
            * _bp_inc_tot
            * crit_mult
            * hit_chance
        )
        _bp_ar_dr = M.enemy_armour_reduction(float(mon_clear_lv82.armour), _bp_hit_raw / 4.0)
        _bp_clear_dps = ((_bp_hit_raw * (1.0 - _bp_ar_dr)) / _bp_cycle_s) * _clear_mult_extra + _clear_add_dps
        _bp_cost_eff_div = max(
            0.5,
            1.0 + (clear_stats.get("cost_efficiency", 0.0) + clear_stats.get("attack_cost_efficiency", 0.0)) / 100.0,
        )
        # Blade Plunge cost scales with Attack Speed (`Blade_Plunge.txt:50`) during channel fraction
        _bp_mana_s = (
            float(_bp_row["mana_s"]) * _bp_cost_m * _bp_eff_as * (_bp_chan_t / _bp_cycle_s)
        ) / _bp_cost_eff_div
        _bp_cost_s = (
            _bp_mana_s
            + (clr_berserk_drain_s if has_blood_magic else 0.0)
            + (clr_sevira_drain_s if has_blood_magic else 0.0)
        )
        if has_blood_magic:
            _bp_leech_s = min(
                0.10 * clear_life * clear_recovery_rate,
                _bp_clear_dps * (leech_pct / 100.0) * clr_leech_res_m * clear_leech_mult * clear_recovery_rate,
            )
            clr_rec_s = clear_regen + _bp_leech_s + clear_on_hit * (4.0 / _bp_cycle_s)
        else:
            _bp_m_leech_s = min(
                0.10 * max_mana * mom_rec_m,
                _bp_clear_dps * (m_leech_pct / 100.0) * clr_leech_res_m * m_leech_amt_m * mom_rec_m,
            )
            clr_rec_s = base_m_regen + lav_eff_s + _bp_m_leech_s + mana_on_hit_flat * (4.0 / _bp_cycle_s)
        _bp_sustain_ok = bool(clr_rec_s >= _bp_cost_s - 1e-6)
        _blade_plunge_active = _bp_sustain_ok
        clear_dps = _bp_clear_dps
        pack_clear_dps = clear_dps * pack_clear_mult
        _eff_clear_radius_m = round(3.4 * math.sqrt(max(0.2, 1.0 + (base_char_inc_aoe + _bp_inc_aoe) / 100.0)), 2)
        clear_cyc_radius_m = _eff_clear_radius_m
        # Stationary 2-attack primed channel cannot move while channelling -> honest -35% effective clear movement speed!
        clear_cyc_ms = round(clear_walk_ms - 35.0, 1)
        clr_cost_s = _bp_cost_s
        clear_sustain_ok = _bp_sustain_ok
        sustain_detail["clear_sustain_ok"] = clear_sustain_ok
        sustain_detail["clear_cost_s"] = round(clr_cost_s, 1)
        sustain_detail["clear_rec_s"] = round(clr_rec_s, 1)
        sustain_detail["sustain_ok"] = bool(_boss_sustain_ok and clear_sustain_ok)
        _clear_skill_detail = {
            "mode": "blade_plunge",
            "active": _blade_plunge_active,
            "level": _bp_lv,
            "plunge_ad_pct": float(_bp_row["ad_pct"]),
            "primed_exp_ad_pct": round(float(_bp_row["exp_pct"]) * 2.5, 1),
            "fissures_blades_per_cast": 4,
            "buried_blades_per_s": round(4.0 / _bp_cycle_s, 2),
            "cycle_s": round(_bp_cycle_s, 3),
            "effective_radius_m": _eff_clear_radius_m,
            "sustain_ok": _bp_sustain_ok,
        }
    elif _clear_skill_mode == "rain_of_steel":
        # Priority-1 `Rain_of_Steel.txt`, `act_str.lua:RainOfSteelPlayer` (Tier 13, 1H/2H Sword, 40 Glory):
        # Lv20: 73 Mana, 50% AS, 362% AD, 15+4(20Q)=19 projectiles across 9m x 3m storm triggering Buried Blades (78% AD).
        # Requires 40 Glory (200% MP on Heavy Stun + Knight Lead the Crusade passive Glory + Meginord's Girdle).
        _ros_base_lv = {"early": 17, "mid": 19, "late": 19, "chase": 20}[tier_norm]
        _ros_lv = max(13, min(30, int(_ros_base_lv + melee_plus + sword_plus + all_plus)))
        _ros_row = RAIN_OF_STEEL_FULL[_ros_lv]
        _ros_sups = set(bp.rain_of_steel_supports or DEFAULT_RAIN_OF_STEEL_SUPPORTS)
        _ros_more_dmg = 1.0
        _ros_cost_m = 1.0
        _ros_inc_aoe = 0.0
        _gm_all_ros = GM.load_all_gem_meta()
        for _sn in _ros_sups:
            _cm_v = _gm_all_ros[_sn].cost_multiplier_pct if _sn in _gm_all_ros else None
            if _cm_v:
                _ros_cost_m *= float(_cm_v) / 100.0
            if _sn in ("Brutality II", "Close Combat II"):
                _ros_more_dmg *= 1.25
            elif _sn == "Heft":
                _ros_more_dmg *= 1.15
            elif _sn == "Magnified Area II":
                _ros_inc_aoe += 40.0
        # Honest Glory cadence on clear: Heavy Stun pack rares (~3.5 Glory/s) + Knight Lead the Crusade (+1.5/s from 52121) + Meginord
        _ros_clr_glory_s = (
            3.5 + knight_glory_passive_s + (float(gg.get("meginord_glory_per_s", 0.0)) if _has_meginord else 0.0)
        )
        _ros_cast_t = 1.0 / max(0.3, float(agg["weapon_aps"]) * 0.50 * (1.0 + clr_cyc_as_src / 100.0))
        _ros_cycle_s = max(_ros_cast_t + 0.50, 40.0 / max(0.5, _ros_clr_glory_s))
        manual_actions_out["mapping"]["core_inputs"] = ["Rain of Steel"]
        # 4.0 average overlapping projectile impacts per target + 3.0 Buried Blade eruptions across the 9m x 3m storm
        _ros_tot_ad_pct = 4.0 * float(_ros_row["ad_pct"]) + 3.0 * float(_ros_row["eruption_pct"])
        _ros_inc_tot = (
            1.0
            + (
                tst["inc_phys"]
                + tst["inc_melee"]
                + tst["inc_attack"]
                + tst["inc_sword"]
                + tst["inc_2h"]
                + tst["inc_area_dmg"]
                + tst["inc_generic_dmg"]
                + gg.get("inc_phys", 0.0)
                + gg.get("inc_attack", 0.0)
            )
            / 100.0
        )
        _ros_hit_raw = (
            base_p_hit
            * (_ros_tot_ad_pct / 100.0)
            * _ros_more_dmg
            * float(clr_rage_more)
            * _ros_inc_tot
            * crit_mult
            * hit_chance
        )
        _ros_ar_dr = M.enemy_armour_reduction(float(mon_clear_lv82.armour), _ros_hit_raw / 4.0)
        # Glory-gated standalone clear is bottlenecked by 40-Glory recharge time (`_ros_cycle_s` ~ 6.7-11.4s!)
        _ros_clear_dps = ((_ros_hit_raw * (1.0 - _ros_ar_dr)) / _ros_cycle_s) * _clear_mult_extra + _clear_add_dps
        _ros_cost_s = (float(_ros_row["mana"]) * _ros_cost_m / _ros_cycle_s) + (
            clr_berserk_drain_s if has_blood_magic else 0.0
        )
        _ros_sustain_ok = bool(clr_rec_s >= _ros_cost_s - 1e-6)
        _rain_of_steel_clear_active = _ros_sustain_ok
        clear_dps = _ros_clear_dps
        pack_clear_dps = clear_dps * pack_clear_mult
        _eff_clear_radius_m = round(4.5 * math.sqrt(max(0.2, 1.0 + (base_char_inc_aoe + _ros_inc_aoe) / 100.0)), 2)
        clear_cyc_radius_m = _eff_clear_radius_m
        clear_cyc_ms = round(clear_walk_ms - 25.0, 1)  # -70% MS during cast, waiting on Glory between storms
        clr_cost_s = _ros_cost_s
        clear_sustain_ok = _ros_sustain_ok
        sustain_detail["clear_sustain_ok"] = clear_sustain_ok
        sustain_detail["clear_cost_s"] = round(clr_cost_s, 1)
        sustain_detail["sustain_ok"] = bool(_boss_sustain_ok and clear_sustain_ok)
        _clear_skill_detail = {
            "mode": "rain_of_steel",
            "active": _rain_of_steel_clear_active,
            "level": _ros_lv,
            "ad_pct": float(_ros_row["ad_pct"]),
            "projectiles": 19,
            "glory_per_s": round(_ros_clr_glory_s, 2),
            "cycle_s": round(_ros_cycle_s, 2),
            "effective_radius_m": _eff_clear_radius_m,
            "sustain_ok": _ros_sustain_ok,
        }
    elif _clear_skill_mode == "fangs_of_agnar":
        # Priority-1 `Fangs_of_Agnar.txt` + `Agnar.txt` + `act_str.lua:FangsOfAgnarDividePlayer`:
        # Granted by Unique 2H Sword `Agnar` (WS1 Agnar clear + WS2 Rare Greatsword Worldcutter, OR full Agnar Cold!).
        # 0 Mana cost! Fixed Lv15 (`Unique_Two_Hand_Swords.txt:56`): Slam (70% Phys->Cold, 5m) + Swings (50% Cold, 2.5m)
        # + Ice Crystal explosions (100% Cold, 5m). Agnar has Cold Life Leech + 50% Cold Pen vs Frozen!
        _agnar_item = next((it for it in items if it.slot not in ("Weapon3", "Offhand3") and it.name == "Agnar"), None)
        _has_agnar = bool(_agnar_item is not None)
        _fa_lv = 15
        if _agnar_item is not None:
            for _ln_ag in _agnar_item.unique_lines or ():
                _m_ag = re.match(r"^Grants Skill: Level (\d+) Fangs of Agnar$", str(_ln_ag).strip())
                if _m_ag:
                    _fa_lv = max(1, min(20, int(_m_ag.group(1))))
                    break
        _fa_row = FANGS_OF_AGNAR_FULL[_fa_lv]
        _fa_sups = set(bp.fangs_of_agnar_supports or DEFAULT_FANGS_OF_AGNAR_SUPPORTS)
        _fa_sup_dmg = 1.0
        _fa_inc_as_add = 0.0
        _fa_inc_aoe = 0.0
        _fa_rakiata = "Rakiata's Flow" in _fa_sups
        for _sn in _fa_sups:
            if _sn in ("Elemental Armament II", "Close Combat II", "Heavy Swing"):
                _fa_sup_dmg *= 1.25
            elif _sn == "Elemental Armament I":
                _fa_sup_dmg *= 1.18
            elif _sn == "Rapid Attacks II":
                _fa_inc_as_add += 20.0
            elif _sn == "Rapid Attacks I":
                _fa_inc_as_add += 15.0
            elif _sn == "Magnified Area II":
                _fa_inc_aoe += 40.0
        if _agnar_item is not None:
            _ag_p_avg = 0.5 * (
                float(_agnar_item.computed_local.get("phys_min", 25.0))
                + float(_agnar_item.computed_local.get("phys_max", 45.0))
            ) + 0.5 * (gg.get("glob_phys_min", 0.0) + gg.get("glob_phys_max", 0.0))
            _ag_c_avg = 0.5 * (
                float(_agnar_item.computed_local.get("cold_min", 285.0))
                + float(_agnar_item.computed_local.get("cold_max", 570.0))
            ) + 0.5 * (gg.get("glob_cold_min", 0.0) + gg.get("glob_cold_max", 0.0))
            _ag_aps = float(_agnar_item.computed_local.get("aps", 1.25)) or 1.25
            _ag_crit_base = float(_agnar_item.computed_local.get("crit", 11.0)) / 100.0
        else:
            _ag_p_avg, _ag_c_avg, _ag_aps, _ag_crit_base = 35.0, 427.5, 1.25, 0.11
        _fa_p_crit = min(1.0, _ag_crit_base * (1.0 + (tst["inc_crit"] + gg.get("inc_crit", 0.0)) / 100.0))
        _fa_crit_m = 1.0 + _fa_p_crit * max(0.0, cdb_base)
        _fa_eff_as = max(0.5, 1.0 + (clr_cyc_as_src + clr_killed_as_add + _fa_inc_as_add) / 100.0)
        # 2 side swings + 1 slam animation (`action_attack_or_cast_time_uses_animation_length`) ~ 1.35x base attack time + 0.20s step
        _fa_cycle_s = max(0.55, 1.35 / max(0.3, _ag_aps * _fa_eff_as) + 0.20)
        manual_actions_out["mapping"]["core_inputs"] = ["Fangs of Agnar"]
        _fa_inc_cold = (
            1.0
            + (
                tst["inc_cold"]
                + tst["inc_ele"]
                + tst["inc_melee"]
                + tst["inc_attack"]
                + tst["inc_sword"]
                + tst["inc_2h"]
                + tst["inc_area_dmg"]
                + tst["inc_generic_dmg"]
                + gg.get("inc_attack", 0.0)
            )
            / 100.0
        )
        _fa_inc_phys = (
            1.0
            + (
                tst["inc_phys"]
                + tst["inc_melee"]
                + tst["inc_attack"]
                + tst["inc_sword"]
                + tst["inc_2h"]
                + tst["inc_area_dmg"]
                + tst["inc_generic_dmg"]
                + gg.get("inc_phys", 0.0)
                + gg.get("inc_attack", 0.0)
            )
            / 100.0
        )
        # Per cast: 1.0x Swing (50% Phys->Cold) + 1.0x Slam (70% Phys->Cold) + 2.5x Crystal explosions (100% Cold)
        _fa_cold_ad = (
            1.0 * (float(_fa_row["swing_pct"]) / 100.0) * (_ag_c_avg + 0.50 * _ag_p_avg)
            + 1.0 * (float(_fa_row["slam_pct"]) / 100.0) * (_ag_c_avg + 0.70 * _ag_p_avg)
            + 2.5 * (float(_fa_row["crystal_pct"]) / 100.0) * (_ag_c_avg + 1.00 * _ag_p_avg)
        )
        _fa_phys_ad = 1.0 * (float(_fa_row["swing_pct"]) / 100.0) * (0.50 * _ag_p_avg) + 1.0 * (
            float(_fa_row["slam_pct"]) / 100.0
        ) * (0.30 * _ag_p_avg)
        _fa_clr_cold_res = (
            -float(mon_clear_lv82.cold_res) if _fa_rakiata else max(0.0, float(mon_clear_lv82.cold_res) - 0.35)
        )
        _fa_cold_dmg = (
            _fa_cold_ad
            * _fa_sup_dmg
            * float(clr_rage_more)
            * _fa_inc_cold
            * _fa_crit_m
            * hit_chance
            * (1.0 - _fa_clr_cold_res)
        )
        _fa_phys_dmg = _fa_phys_ad * _fa_sup_dmg * float(clr_rage_more) * _fa_inc_phys * _fa_crit_m * hit_chance
        _fa_clear_dps = ((_fa_cold_dmg + _fa_phys_dmg) / _fa_cycle_s) * _clear_mult_extra + _clear_add_dps
        # 0 Mana cost! Agnar has 8-12% Cold+Phys Life Leech -> effortless Blood Magic + Berserk sustain!
        _fa_leech_s = min(
            0.10 * clear_life * clear_recovery_rate,
            _fa_clear_dps * (max(10.0, leech_pct) / 100.0) * clr_leech_res_m * clear_leech_mult * clear_recovery_rate,
        )
        _fa_cost_s = (clr_berserk_drain_s if has_blood_magic else 0.0) + (
            clr_sevira_drain_s if has_blood_magic else 0.0
        )
        _fa_rec_s = clear_regen + _fa_leech_s
        _fa_sustain_ok = bool(_has_agnar and (_fa_rec_s >= _fa_cost_s - 1e-6))
        _fangs_of_agnar_active = _fa_sustain_ok
        clear_dps = _fa_clear_dps
        # Primarily Cold hit (very little Phys Bleed) -> Herald of Blood scaled strictly by Phys fraction!
        _fa_phys_frac = _fa_phys_dmg / max(1.0, _fa_cold_dmg + _fa_phys_dmg)
        hob_clear_bonus_frac *= _fa_phys_frac
        pack_clear_mult = (
            1.0
            + hob_clear_bonus_frac * _tear_on_kill_m
            + hoa_clear_bonus_frac
            + _royal_queen_bonus_frac
            + _trampletoe_bonus_frac
            + _venopuncture_bonus_frac
        )
        pack_clear_dps = clear_dps * pack_clear_mult
        _eff_clear_radius_m = round(5.0 * math.sqrt(max(0.2, 1.0 + (base_char_inc_aoe + _fa_inc_aoe) / 100.0)), 2)
        clear_cyc_radius_m = _eff_clear_radius_m
        clear_cyc_ms = round(clear_walk_ms - 22.0, 1)  # Stationary 2-swing + Slam vs moving Cyclone
        clr_cost_s = _fa_cost_s
        clr_rec_s = _fa_rec_s
        clear_sustain_ok = _fa_sustain_ok
        sustain_detail["clear_sustain_ok"] = clear_sustain_ok
        sustain_detail["clear_cost_s"] = round(clr_cost_s, 1)
        sustain_detail["clear_rec_s"] = round(clr_rec_s, 1)
        sustain_detail["sustain_ok"] = bool(_boss_sustain_ok and clear_sustain_ok)
        _clear_skill_detail = {
            "mode": "fangs_of_agnar",
            "active": _fangs_of_agnar_active,
            "has_agnar": _has_agnar,
            "level": _fa_lv,
            "slam_ad_pct": float(_fa_row["slam_pct"]),
            "crystal_ad_pct": float(_fa_row["crystal_pct"]),
            "swing_ad_pct": float(_fa_row["swing_pct"]),
            "cycle_s": round(_fa_cycle_s, 3),
            "rakiatas_flow": _fa_rakiata,
            "effective_radius_m": _eff_clear_radius_m,
            "sustain_ok": _fa_sustain_ok,
        }

    # 3b. Supplemental `Rain of Steel` (Glory burst + 19 Buried Blades feeder) & `Seething Metal` (30 Spirit floating swords)
    # Priority-1 `act_str.lua:26386-26425:RainOfSteelPlayer`: `attackSpeedMultiplier = -50` (0.50x AS cast time!),
    # 40 Glory cost, Mana cost (`73` @Lv20 * support cost mult). Honestly accounts for cast-time displacement of active
    # boss/clear attacks, resource sustain cost, and `manual_actions` boss/clear buttons!
    _ros_supp_active = False
    _ros_supp_boss_dps = 0.0
    _ros_supp_clear_dps = 0.0
    _ros_buried_boss_s = 0.0
    _ros_buried_clear_s = 0.0
    _ros_boss_time_frac = 0.0
    _ros_clr_time_frac = 0.0
    if bp.use_rain_of_steel and _clear_skill_mode != "rain_of_steel":
        _ros_base_lv = {"early": 17, "mid": 19, "late": 19, "chase": 20}[tier_norm]
        _ros_lv = max(13, min(30, int(_ros_base_lv + melee_plus + sword_plus + all_plus)))
        _ros_row = RAIN_OF_STEEL_FULL[_ros_lv]
        _ros_sups = set(bp.rain_of_steel_supports or DEFAULT_RAIN_OF_STEEL_SUPPORTS)
        _ros_more_dmg = 1.0
        _ros_cost_m = 1.0
        _gm_all_ros_s = GM.load_all_gem_meta()
        for _sn in _ros_sups:
            _cm_v = _gm_all_ros_s[_sn].cost_multiplier_pct if _sn in _gm_all_ros_s else None
            if _cm_v:
                _ros_cost_m *= float(_cm_v) / 100.0
            if _sn in ("Brutality II", "Close Combat II"):
                _ros_more_dmg *= 1.25
            elif _sn == "Heft":
                _ros_more_dmg *= 1.15
        # Boss Glory: Heavy Stun Unique boss (20 MP * 200% = 40 Glory per Heavy Stun ~1.5x/fight) + Knight passive Glory!
        _boss_ttk_ref_r = max(8.0, float(exp_res.get("ttk_s", 20.0)))
        _ros_boss_glory_s = (
            (60.0 / _boss_ttk_ref_r)
            + knight_glory_passive_s
            + (float(gg.get("meginord_glory_per_s", 0.0)) if _has_meginord else 0.0)
        )
        _ros_clr_glory_s = (
            3.5 + knight_glory_passive_s + (float(gg.get("meginord_glory_per_s", 0.0)) if _has_meginord else 0.0)
        )
        _ros_cast_boss_s = 1.0 / max(0.30, float(agg["weapon_aps"]) * 0.50 * (1.0 + tot_inc_as / 100.0))
        _ros_cast_clr_s = 1.0 / max(0.30, float(agg["weapon_aps"]) * 0.50 * (1.0 + clr_cyc_as_src / 100.0))
        _ros_boss_casts_s = min(0.20, _ros_boss_glory_s / 40.0)
        _ros_clr_casts_s = min(0.25, _ros_clr_glory_s / 40.0)
        _ros_boss_time_frac = min(0.45, _ros_boss_casts_s * _ros_cast_boss_s)
        _ros_clr_time_frac = min(0.40, _ros_clr_casts_s * _ros_cast_clr_s)
        _ros_mana_per_cast = float(_ros_row["mana"]) * _ros_cost_m
        _ros_inc_tot = (
            1.0
            + (
                tst["inc_phys"]
                + tst["inc_melee"]
                + tst["inc_attack"]
                + tst["inc_sword"]
                + tst["inc_2h"]
                + tst["inc_area_dmg"]
                + tst["inc_generic_dmg"]
                + gg.get("inc_phys", 0.0)
                + gg.get("inc_attack", 0.0)
            )
            / 100.0
        )
        _ros_raw_boss = (
            base_p_hit
            * ((3.5 * float(_ros_row["ad_pct"]) + 2.5 * float(_ros_row["eruption_pct"])) / 100.0)
            * _ros_more_dmg
            * float(clr_rage_more)
            * _ros_inc_tot
            * crit_mult
            * hit_chance
        )
        _ros_ar_boss = M.enemy_armour_reduction(float(mon_lv82.armour), _ros_raw_boss / 4.0)
        _ros_supp_boss_dps = _ros_raw_boss * (1.0 - _ros_ar_boss) * _ros_boss_casts_s
        _ros_supp_clear_dps = _ros_raw_boss * 1.15 * _ros_clr_casts_s
        _ros_buried_boss_s = 19.0 * _ros_boss_casts_s
        _ros_buried_clear_s = 19.0 * _ros_clr_casts_s
        _ros_supp_active = bool(_ros_boss_casts_s > 0.0 or _ros_clr_casts_s > 0.0)
        if _ros_supp_active:
            # Honest cast-time opportunity cost: displace active boss/clear DPS by `_ros_*_time_frac`!
            std_res = {
                **std_res,
                "eff_dps_32m": round(float(std_res["eff_dps_32m"]) * (1.0 - _ros_boss_time_frac) + _ros_supp_boss_dps),
                "steady_state_dps": round(
                    float(std_res["steady_state_dps"]) * (1.0 - _ros_boss_time_frac) + _ros_supp_boss_dps
                ),
            }
            exp_res = {
                **exp_res,
                "eff_dps_32m": round(float(exp_res["eff_dps_32m"]) * (1.0 - _ros_boss_time_frac) + _ros_supp_boss_dps),
                "steady_state_dps": round(
                    float(exp_res["steady_state_dps"]) * (1.0 - _ros_boss_time_frac) + _ros_supp_boss_dps
                ),
            }
            clear_dps = clear_dps * (1.0 - _ros_clr_time_frac) + _ros_supp_clear_dps
            pack_clear_dps = clear_dps * pack_clear_mult
            # Displace Cyclone's clear resource expenditure & hit-based clear recovery/leech consistently by `(1 - _ros_clr_time_frac)`!
            if _clear_skill_mode == "cyclone":
                clr_cost_s -= clr_cyc_spin_cost_s * _ros_clr_time_frac
                clr_rec_s -= clr_rec_hit_s * _ros_clr_time_frac
                sustain_detail["clear_cost_s"] = round(clr_cost_s, 1)
                sustain_detail["clear_rec_s"] = round(clr_rec_s, 1)
            # Honest Mana/Life sustain cost
            _extra_boss_cost_s += _ros_mana_per_cast * _ros_boss_casts_s
            _extra_clr_cost_s += _ros_mana_per_cast * _ros_clr_casts_s
            # Honest manual_actions boss & map accounting (1-to-1 with simulated casts!)
            _b_ros_list = list(manual_actions_out["bossing"].get("setup_actions") or ())
            if not any(isinstance(x, dict) and x.get("skill") == "Rain of Steel" for x in _b_ros_list):
                _b_ros_list.append(
                    {
                        "skill": "Rain of Steel",
                        "role": f"40 Glory burst + 19 Buried Blades ({_ros_cast_boss_s:.2f}s cast)",
                        "casts_48cyc": round(_ros_boss_casts_s * tot_t_mc, 1),
                        "avg_cadence_s": round(1.0 / max(1e-6, _ros_boss_casts_s), 2),
                    }
                )
                manual_actions_out["bossing"]["setup_actions"] = _b_ros_list
                manual_actions_out["bossing"]["setup_button_count"] = len(_b_ros_list)
                manual_actions_out["bossing"]["total_combat_buttons"] = 2 + len(_b_ros_list)
            _m_rec_ros = list(manual_actions_out["mapping"].get("recurring_setup_inputs") or ())
            _m_opt_ros = list(manual_actions_out["mapping"].get("optional_setup_inputs") or ())
            _ros_map_tag = "Rain of Steel (40 Glory -> 19 Buried Blades)"
            if use_seething_metal_reserved:
                if _ros_map_tag not in _m_rec_ros:
                    _m_rec_ros.append(_ros_map_tag)
                manual_actions_out["mapping"]["recurring_setup_inputs"] = _m_rec_ros
            else:
                if _ros_map_tag not in _m_opt_ros:
                    _m_opt_ros.append(_ros_map_tag)
                manual_actions_out["mapping"]["optional_setup_inputs"] = _m_opt_ros
            manual_actions_out["mapping"]["combat_button_count"] = (
                len(manual_actions_out["mapping"].get("core_inputs") or ()) + len(_m_rec_ros) + len(_m_opt_ros)
            )
            manual_actions_out["mapping"]["ordinary_clear_button_count"] = len(
                manual_actions_out["mapping"].get("core_inputs") or ()
            ) + len(_m_rec_ros)
            manual_actions_out["mapping"]["setup_presses_per_10s"] = round(
                float(manual_actions_out["mapping"].get("setup_presses_per_10s", 0.0)) + (_ros_clr_casts_s * 10.0), 2
            )

    # Seething Metal (`Seething_Metal.txt`, `act_str.lua:SeethingMetalReservationPlayer`/`SeethingMetalProjectilePlayer`):
    # STRICT HONESTY: Requires (1) 30 Spirit reserved (`use_seething_metal_reserved`), (2) an active Buried Blade
    # generator (`Blade Eruption` support, `Blade Plunge`, `Rain of Steel`, or `Blades of the Blackguard` on Slam),
    # AND (3) Ready Stance firing! Zero DPS & zero flashy credit if any of these 3 is missing!
    _seething_active = False
    _seething_boss_dps = 0.0
    _seething_clear_dps = 0.0
    _seething_detail: dict[str, object] = {"active": False, "reserved": bool(use_seething_metal_reserved)}
    if use_seething_metal_reserved:
        _sm_lv_clamped = max(4, min(40, int(sm_lv)))
        _sm_row = SEETHING_TBL[_sm_lv_clamped]
        _sm_sups = set(bp.seething_supports or DEFAULT_SEETHING_SUPPORTS)
        _sm_more_dmg = 1.0
        _sm_extra_proj = 0
        _sm_cdr_sup = 0.0
        _sm_crit_bonus = 0.0
        for _sn in _sm_sups:
            if _sn == "Multishot II":
                _sm_extra_proj += 2
                _sm_more_dmg *= 0.75  # `sup_dex.lua:SupportMultishotPlayerTwo`: -25% less damage
            elif _sn == "Multishot I":
                _sm_extra_proj += 2
                _sm_more_dmg *= 0.65
            elif _sn == "Cooldown Recovery II":
                _sm_cdr_sup += 40.0
            elif _sn == "Cooldown Recovery I":
                _sm_cdr_sup += 30.0
            elif _sn in ("Brutality II", "Elemental Armament II", "Close Combat II"):
                _sm_more_dmg *= 1.25
            elif _sn == "Heft":
                _sm_more_dmg *= 1.15
            elif _sn == "Pinpoint Critical":
                _sm_crit_bonus += 0.25
        # 50% Surpassing chance per additional projectile -> +2 proj = +100% = 2.0x swords per liquefy!
        _sm_swords_per_liq = 1.0 + 0.50 * _sm_extra_proj
        _sm_cdr_tot = 30.0 + _tot_inc_cdr_all + _sm_cdr_sup  # 20Q grants +30% CDR (`Seething_Metal.txt:54`)
        _sm_liq_rate_s = (1.0 + _sm_cdr_tot / 100.0) / 2.0  # Base 1 liquefy / 2.0s
        # Check real Buried Blade supply rates (boss & clear)
        _cyc_has_blade_erup = "Blade Eruption" in set(bp.cyc_supports or ())
        _wc_has_blade_erup = "Blade Eruption" in set(bp.wc_supports or ())
        _has_blackguard_slam = bool(
            is_maa and ("30726" in asc_set_init) and bp.formative_years == "blackguard" and _fangs_of_agnar_active
        )
        _bb_gen_boss_s = _ros_buried_boss_s
        _bb_gen_clr_s = _ros_buried_clear_s
        _bb_sources: list[str] = []
        if _ros_buried_boss_s > 0.0 or _ros_buried_clear_s > 0.0:
            _bb_sources.append("rain_of_steel")
        if _blade_plunge_active:
            _bb_gen_clr_s += float(_clear_skill_detail.get("buried_blades_per_s", 3.0))
            _bb_sources.append("blade_plunge")
        if _rain_of_steel_clear_active:
            _bb_gen_clr_s += 19.0 / max(1.0, float(_clear_skill_detail.get("cycle_s", 8.0)))
            _bb_sources.append("rain_of_steel_clear")
        if _cyc_has_blade_erup:
            # `SupportBladeEruptionPlayer`: 5% chance on hit, 150ms min interval (max 6.67/s)
            _bb_gen_boss_s += min(6.67, max(0.0, float(est_hits_s)) * 0.05)
            _bb_gen_clr_s += min(6.67, max(0.0, float(est_hits_s)) * 4.0 * 0.05)  # ~4 pack targets hit simultaneously
            _bb_sources.append("blade_eruption_cyclone")
        if _wc_has_blade_erup:
            _bb_gen_boss_s += 0.05 * (float(mc_exp.get("wc_casts", 0)) / max(1.0, float(tot_t_mc)))
            _bb_sources.append("blade_eruption_worldcutter")
        if _has_blackguard_slam:
            _bb_gen_clr_s += 1.0 / max(0.5, float(_clear_skill_detail.get("cycle_s", 1.0)))
            _bb_sources.append("blades_of_the_blackguard")
        # STRICT Ready Stance firing gate (`Seething_Metal.txt:84-88`: "Using a Skill from Ready Stance fires the
        # accumulated swords at targets in front of you"). Requires an actual Ready Stance transition independently
        # of Buried Blade generation (Blade Plunge / Rain of Steel alone do NOT satisfy the firing gate!).
        _sm_boss_ready_ok = bool(bp.use_bloodied_blade or bp.use_sand_scour or _gladiators_prowess_active)
        _sm_clr_ready_ok = bool(
            (eff_map_stance in ("blood", "sand") and map_stance_active) or _gladiators_prowess_active
        )
        _sm_boss_swords_s = (min(_bb_gen_boss_s, _sm_liq_rate_s) * _sm_swords_per_liq) if _sm_boss_ready_ok else 0.0
        _sm_clr_swords_s = (min(_bb_gen_clr_s, _sm_liq_rate_s) * _sm_swords_per_liq) if _sm_clr_ready_ok else 0.0
        # SeethingMetalProjectilePlayer is Projectile + Area + Attack + Sword (EXCLUDES `inc_melee`!)
        _sm_inc_tot = (
            1.0
            + (
                tst["inc_phys"]
                + tst["inc_attack"]
                + tst["inc_sword"]
                + tst["inc_2h"]
                + tst["inc_area_dmg"]
                + tst.get("inc_proj", 0.0)
                + tst["inc_generic_dmg"]
                + gg.get("inc_phys", 0.0)
                + gg.get("inc_attack", 0.0)
            )
            / 100.0
        )
        _sm_crit_m = 1.0 + min(1.0, p_crit * (1.0 + _sm_crit_bonus)) * max(0.0, cdb_base)
        _sm_hit_raw = (
            base_p_hit
            * (float(_sm_row["proj_pct"]) / 100.0)
            * _sm_more_dmg
            * float(clr_rage_more)
            * _sm_inc_tot
            * _sm_crit_m
            * hit_chance
        )
        _sm_ar_boss = M.enemy_armour_reduction(float(mon_lv82.armour), _sm_hit_raw)
        _sm_ar_clr = M.enemy_armour_reduction(float(mon_clear_lv82.armour), _sm_hit_raw)
        _seething_boss_dps = _sm_hit_raw * (1.0 - _sm_ar_boss) * _sm_boss_swords_s
        _seething_clear_dps = _sm_hit_raw * (1.0 - _sm_ar_clr) * _sm_clr_swords_s
        _seething_active = bool(_seething_boss_dps > 0.0 or _seething_clear_dps > 0.0)
        if _seething_boss_dps > 0.0:
            std_res = {
                **std_res,
                "eff_dps_32m": round(float(std_res["eff_dps_32m"]) + _seething_boss_dps),
                "steady_state_dps": round(float(std_res["steady_state_dps"]) + _seething_boss_dps),
            }
            exp_res = {
                **exp_res,
                "eff_dps_32m": round(float(exp_res["eff_dps_32m"]) + _seething_boss_dps),
                "steady_state_dps": round(float(exp_res["steady_state_dps"]) + _seething_boss_dps),
            }
        if _seething_clear_dps > 0.0:
            clear_dps += _seething_clear_dps
            pack_clear_dps = clear_dps * pack_clear_mult
        _seething_detail = {
            "active": _seething_active,
            "reserved": True,
            "spirit": seething_sp,
            "level": _sm_lv_clamped,
            "proj_ad_pct": float(_sm_row["proj_pct"]),
            "max_swords": int(_sm_row["max_swords"]) + 2,
            "swords_per_liquefy": round(_sm_swords_per_liq, 2),
            "liquefy_rate_s": round(_sm_liq_rate_s, 3),
            "buried_blade_sources": _bb_sources,
            "boss_swords_s": round(_sm_boss_swords_s, 3),
            "clear_swords_s": round(_sm_clr_swords_s, 3),
            "boss_dps": round(_seething_boss_dps),
            "clear_dps": round(_seething_clear_dps),
        }

    # Mapping Heavy Stun Sand Disks (`Sand of the Dunes`): evaluate AFTER clear-mode resolution
    # strictly from the active clear skill's DPS so Cyclone stats NEVER leak into Eviscerate/Infernal Step!
    if _has_sand_disks:
        _clr_mob_ttk_s = float(mon_clear_lv82.base_life) / max(1.0, float(clear_dps))
        _sd_clear_triggers_s = 0.08 if _clr_mob_ttk_s < 0.15 else min(0.45, 0.08 + 0.60 * min(0.60, _clr_mob_ttk_s))
        _sd_clear_dps = _sd_clr_hit * _sd_ticks * 0.35 * _sd_clear_triggers_s
        clear_dps += _sd_clear_dps
        pack_clear_dps = clear_dps * pack_clear_mult

    # --- Verified observable flashy visuals, auto-triggers, and other-fun sources (ZERO invisible buffs!) ---
    dyn_flashy: list[str] = []
    _flashy_pts = 0.0
    _vis_sources: list[str] = []
    _auto_sources: list[str] = []
    _other_fun_sources: list[str] = []

    if "Herald of Blood" in active_spirit_gems and hob_clear_bonus_frac > 0.0:
        dyn_flashy.append("Herald of Blood (blood-loss gore pack explosions)")
        _flashy_pts += 2.0
        _vis_sources.append("herald_blood")
        _auto_sources.append("herald_blood")
    if "Herald of Ash" in active_spirit_gems and hoa_clear_bonus_frac > 0.0:
        dyn_flashy.append("Herald of Ash (overkill ignite pack explosions)")
        _flashy_pts += 1.5
        _vis_sources.append("herald_ash")
        _auto_sources.append("herald_ash")
    if "Herald of Ice" in active_spirit_gems and _venopuncture_bonus_frac > 0.0:
        dyn_flashy.append("Herald of Ice (shatter cold pack explosions)")
        _flashy_pts += 2.0
        _vis_sources.append("herald_ice")
        _auto_sources.append("herald_ice")
    if "Herald of Thunder" in active_spirit_gems and clr_shock_mult > 1.0:
        dyn_flashy.append("Herald of Thunder (lightning bolts on attacks after killing Shocked enemies)")
        _flashy_pts += 2.0
        _vis_sources.append("herald_thunder")
        _auto_sources.append("herald_thunder")
    if has_herald_royal_queen and _royal_queen_bonus_frac > 0.0:
        dyn_flashy.append("Herald of the Royal Queen (corpse-destroying Blood Loss explosions)")
        _flashy_pts += 2.0
        _vis_sources.append("herald_of_the_royal_queen")
        _auto_sources.append("herald_of_the_royal_queen")
        _other_fun_sources.append("royal_queen_explosions")
    if bp.use_blade_conduit:
        dyn_flashy.append("Blade Conduit (3m Shocked Ground + elemental Cyclone)")
        _flashy_pts += 1.0
        _vis_sources.append("blade_conduit")
        _auto_sources.append("blade_conduit")
    # Credit Blood Waves & Sandblast in mapping visual/auto-trigger sources ONLY when actually used in mapping
    # (never credit boss-only Bloodied Blade Cyclone / Sandblast onto non-Cyclone Eviscerate/Infernal Step clears!).
    if _clear_skill_mode == "cyclone" and (
        (bp.use_bloodied_blade and boss_cyclone_enhanced) or (eff_map_stance == "blood" and map_stance_active)
    ):
        dyn_flashy.append("Blood-Enhanced Cyclone (crimson Blood Waves)")
        _flashy_pts += 1.2
        _vis_sources.append("blood_waves")
        _auto_sources.append("blood_waves")
    if _clear_skill_mode == "cyclone" and bp.use_sandblast:
        dyn_flashy.append("Sandblast (orbiting Sandstorm Disk)")
        _flashy_pts += 1.2
        _vis_sources.append("sandblast")
    if _has_sand_disks and _sd_clear_triggers_s >= 0.35:
        dyn_flashy.append("Sand of the Dunes (Heavy-Stun triggered Sand Disks)")
        _flashy_pts += 1.0
        _vis_sources.append("sand_disks")
        _auto_sources.append("sand_disks")
    if knight_has_chariot:
        dyn_flashy.append("Liberator's Chariot (mounted Glory charge & crash explosion)")
        _flashy_pts += 1.8
        _vis_sources.append("liberators_chariot")
        _other_fun_sources.append("liberators_chariot")
    if knight_has_bannerlord and knight_banner_uptime > 0.0:
        _std_tok = {
            "karui": "karui_standard_slam",
            "maraketh": "maraketh_standard_whirlwind",
            "kalguuran": "kalguuran_runemarks",
            "vaal": "vaal_blood_field",
        }.get(knight_standard)
        if _std_tok:
            dyn_flashy.append(f"{knight_standard.capitalize()} Standard (triggered banner hazard)")
            _flashy_pts += 1.2
            _vis_sources.append(_std_tok)
            _auto_sources.append(_std_tok)
    if knight_has_honourbound and (honourbound_uptime > 0.0 or honourbound_wave_dps > 0.0):
        dyn_flashy.append("Honourbound Blade (Valour-triggered Waves of Justice)")
        _flashy_pts += 1.5
        _vis_sources.append("honourbound_blade")
        _auto_sources.append("honourbound_blade")
    if knight_has_oathsworn and honourbound_uptime > 0.0:
        _other_fun_sources.append("honourbound_shrines")
    if knight_has_squire:
        _other_fun_sources.append("summon_squire_active")
    if _eviscerate_active:
        dyn_flashy.append("Eviscerate (Frenzy-consuming teleport-flicker Strike zone)")
        _flashy_pts += 2.2
        _vis_sources.append("eviscerate")
        _other_fun_sources.append("eviscerate_flicker")
    if _infernal_step_active:
        dyn_flashy.append("Infernal Step (11-strike Sacrificial Flame teleport Strikes)")
        _flashy_pts += 2.2
        _vis_sources.append("infernal_step")
        _other_fun_sources.append("infernal_step_flicker")
    if _blade_plunge_active:
        dyn_flashy.append("Blade Plunge (4 fissures + primed Buried Blade explosions)")
        _flashy_pts += 1.8
        _vis_sources.append("blade_plunge")
    if _rain_of_steel_clear_active or _ros_supp_active:
        dyn_flashy.append("Rain of Steel (19-sword hailstorm + Buried Blades)")
        _flashy_pts += 1.8
        _vis_sources.append("rain_of_steel")
    if _fangs_of_agnar_active:
        dyn_flashy.append("Fangs of Agnar (Ice Crystal walls + 5m Cold Slam shatter)")
        _flashy_pts += 2.0
        _vis_sources.append("fangs_of_agnar")
    if _seething_active:
        dyn_flashy.append("Seething Metal (liquefied floating swords firing from Ready Stance)")
        _flashy_pts += 1.8
        _vis_sources.append("seething_metal")
        _auto_sources.append("seething_metal")
    if has_coming_calamity and _cc_active_heralds > 0:
        dyn_flashy.append(f"The Coming Calamity ({_cc_active_heralds}x Lv14 Herald + 0% Enemy Ele Res)")
        _flashy_pts += 2.2 * (_cc_active_heralds / 3.0)
        _vis_sources.append("coming_calamity_triherald")
        _auto_sources.append("coming_calamity_triherald")
        _other_fun_sources.append("coming_calamity_triherald")
    if _ws3_greentusk_active:
        _other_fun_sources.append("ws3_greentusk_engage")
    if _has_trampletoe:
        dyn_flashy.append("Trampletoe (30% Overkill 2m chain explosions)")
        _flashy_pts += 1.8
        _vis_sources.append("trampletoe")
        _auto_sources.append("trampletoe")
        _other_fun_sources.append("trampletoe")
    elif _has_legacy_trampletoe:
        dyn_flashy.append("Legacy of Trampletoe (10% Overkill 2m chain explosions)")
        _flashy_pts += 1.5
        _vis_sources.append("legacy_of_trampletoe")
        _auto_sources.append("legacy_of_trampletoe")
        _other_fun_sources.append("legacy_of_trampletoe")
    if _has_choir:
        dyn_flashy.append("Choir of the Storm (auto-triggered Lightning Bolt on Crit)")
        _flashy_pts += 1.8
        _vis_sources.append("choir_lightning_bolt")
        _auto_sources.append("choir_lightning_bolt")
        _other_fun_sources.append("choir_of_the_storm")
    if _has_venopuncture and clr_bleed_apply_p > 0.05:
        dyn_flashy.append("Venopuncture (Bleeding enemies killed with Hits Shatter)")
        _flashy_pts += 1.4
        _vis_sources.append("venopuncture_shatter")
        _auto_sources.append("venopuncture_shatter")
        _other_fun_sources.append("venopuncture_shatter")
    if has_flamewalker:
        dyn_flashy.append("Flamewalker (spreading Ignited Ground trail)")
        _flashy_pts += 1.4
        _vis_sources.append("flamewalker")
        _auto_sources.append("flamewalker")
        _other_fun_sources.append("flamewalker_trail")
    _ev_sup_set_vis = (
        set(bp.eviscerate_supports or DEFAULT_EVISCERATE_SUPPORTS) if _clear_skill_mode == "eviscerate" else set()
    )
    _is_sup_set_vis = (
        set(bp.infernal_step_supports or DEFAULT_INFERNAL_STEP_SUPPORTS)
        if _clear_skill_mode == "infernal_step"
        else set()
    )
    _ftf_on_clear = (
        (_clear_skill_mode == "cyclone" and _has_fan_the_flames)
        or (_clear_skill_mode == "eviscerate" and bool({"Fan The Flames I", "Fan The Flames II"} & _ev_sup_set_vis))
        or (_clear_skill_mode == "infernal_step" and bool({"Fan The Flames I", "Fan The Flames II"} & _is_sup_set_vis))
    )
    _haemo_on_clear = (_clear_skill_mode == "cyclone" and _has_haemocrystals) or (
        _clear_skill_mode == "eviscerate" and "Haemocrystals" in _ev_sup_set_vis
    )
    if _ftf_on_clear:
        dyn_flashy.append("Fan The Flames II (cone fiery explosion + Ignite spread)")
        _flashy_pts += 1.4
        _vis_sources.append("fan_the_flames")
        _auto_sources.append("fan_the_flames")
        _other_fun_sources.append("fan_the_flames")
    if _haemo_on_clear:
        dyn_flashy.append("Haemocrystals (explosive blood crystal fragments)")
        _flashy_pts += 1.3
        _vis_sources.append("haemocrystals")
        _auto_sources.append("haemocrystals")
        _other_fun_sources.append("haemocrystals")
    if _sevira_on_clear:
        dyn_flashy.append("Sevira's Devotion (triggered Blood Nova + Blood Ground)")
        _flashy_pts += 1.4
        _vis_sources.append("sevira_blood_nova")
        _auto_sources.append("sevira_blood_nova")
        _other_fun_sources.append("sevira_blood_nova")
    if _has_boar:
        dyn_flashy.append("Edyrn's Tusks (Spirit of the Boar exploding Boars)")
        _flashy_pts += 1.4
        _vis_sources.append("edyrn_exploding_boars")
        _auto_sources.append("edyrn_exploding_boars")
        _other_fun_sources.append("edyrn_exploding_boars")
    if _has_valako:
        dyn_flashy.append("Lightning Coil (Valako's Charge chaining Lightning Bolts)")
        _flashy_pts += 1.4
        _vis_sources.append("valako_charge_bolts")
        _auto_sources.append("valako_charge_bolts")
        _other_fun_sources.append("valako_charge_bolts")
    if use_coc_comet:
        dyn_flashy.append("Absent Amulet Cast on Critical + Comet (sky-Comet on Crit)")
        _flashy_pts += 2.0
        _vis_sources.append("coc_comet")
        _auto_sources.append("coc_comet")
        _other_fun_sources.append("coc_comet")
    if _warband_summary.get("active"):
        _wb_tok = {
            "redblade": "warband_heat_mirage",
            "brinerot": "warband_brinerot_arc",
            "mutewind": "warband_tempest",
        }.get(str(_warband_summary.get("warband")))
        if _wb_tok:
            dyn_flashy.append(f"Lessons in War ({_warband_summary.get('skill')})")
            _flashy_pts += 1.8
            _vis_sources.append(_wb_tok)
            _auto_sources.append(_wb_tok)
            _other_fun_sources.append("warband_thrown_weapon")
            if _wb_tok == "warband_heat_mirage":
                _vis_sources.append("repeated_worldcutter")
    if _has_headhunter:
        _other_fun_sources.append("headhunter")
    if _has_temporalis:
        _other_fun_sources.append("temporalis_fast_cd")
    if _has_masters_reach:
        _other_fun_sources.append("masters_reach_souleater")
    if getattr(bp, "use_rending_dash", True) and _rd_eff_cd_s <= 4.2:
        _other_fun_sources.append("rending_dash_cull_frenzy")

    # Optional flashy / mobility skill calculations (exact Priority-1 datamine stats; 0 cost/effect when disabled)
    _opt_skills: dict[str, dict[str, object]] = {}
    _opt_boss_cost_s = _extra_boss_cost_s
    _opt_clear_cost_s = _extra_clr_cost_s
    _wc_sup_set_opt = set(bp.wc_supports or ())
    _max_frenzy_opt = int(3 + tst.get("max_frenzy", 0.0) + gg.get("max_frenzy", 0.0))
    # Use actual simulated Sniper's Mark casts (player + Squire) over `tot_t_mc` instead of raw cooldown
    # (`Snipers_Mark.txt:327`: 3 Frenzy vs Unique; 1 Frenzy vs non-Unique for clear).
    _smark_casts_tot_opt = float(mc_exp.get("smark_casts", 0)) + float(mc_exp.get("squire_smark_casts", 0))
    _smark_rate_s_opt = (_smark_casts_tot_opt / max(1.0, float(tot_t_mc))) if bp.use_smark else 0.0
    _frenzy_gen_s_opt = (
        float(bs_frenzy_per_s)
        + 3.0 * _smark_rate_s_opt
        + ((1.0 / 6.2) if "Combat Frenzy" in active_spirit_gems else 0.0)
    )
    # Single shared Frenzy budget: subtract Bloodied Blade & Sand Scour spend first so optional skills never double-spend.
    _bb_ss_casts_opt = float(mc_exp.get("bb_casts", 0) if bp.use_bloodied_blade else 0) + float(
        mc_exp.get("ss_casts", 0) if bp.use_sand_scour else 0
    )
    _bb_ss_frenzy_s = _bb_ss_casts_opt / max(1.0, float(tot_t_mc))
    _frenzy_rem_s = max(0.0, _frenzy_gen_s_opt - _bb_ss_frenzy_s)
    if use_blink:
        _bl_row = BLINK_FULL[blink_lv]
        _bl_sups = set(bp.blink_supports or ("Cooldown Recovery II",))
        _bl_uhtred = "Uhtred's Constellation" in _bl_sups
        _bl_cdr = 10.0 + (
            40.0 if "Cooldown Recovery II" in _bl_sups else (30.0 if "Cooldown Recovery I" in _bl_sups else 0.0)
        )
        _bl_cdr += _tot_inc_cdr_all
        # Priority-1 GGPK `Skills/other.lua:19802-19805`: `base_cooldown_speed_+%_final = -50` (x0.50 CDR rate!)
        _bl_more_cdr = 0.50 if _bl_uhtred else 1.0
        _bl_cd_s = max(
            0.10, (float(_bl_row["cd_s"]) + _flat_cd_delta_s) / max(0.25, (1.0 + _bl_cdr / 100.0) * _bl_more_cdr)
        )
        _bl_dist_m = float(_bl_row["dist_m"])  # +2.5m distance is Gemling-only altQualityStats
        _opt_skills["Blink"] = {
            "active": True,
            "level": blink_lv,
            "spirit": blink_sp,
            "mana_cost": 0.0,
            "cast_time_s": 0.70,
            "cooldown_s": round(_bl_cd_s, 3),
            "distance_m": round(_bl_dist_m, 2),
            "stored_uses": 3 if _bl_uhtred else 1,
            "uhtred_constellation": _bl_uhtred,
            "both_weapon_sets_required": True,
        }
        if _bl_uhtred:
            _other_fun_sources.append("uhtred_3charge_blink")
    if bp.use_ancestral_cry:
        # Priority-1 GGPK `act_str.lua:9-156` & `Ancestral_Cry.txt:49-56`:
        # - Base dur 8.0s * (1.35 Prolonged Duration II / 1.30 PD I); base cost by level * support cost mult.
        # - Requires 100 Glory; generates 100% Monster Power as Glory ONLY when you Ignite a target (NOT hardcoded 8.0/s!).
        # - Converts 100% of Physical Damage to Fire on Boosted Melee Strikes (`Worldcutter`, `Cyclone`,
        #   `Bloodied Blade`, `Sand Scour` ALL have `SkillType.Strike`!).
        # - Without Fire Leech (`eff_vaal_artefacts`), 100% Phys->Fire zeroes Physical Life/Mana Leech for the entire
        #   10.8s window (bricking Blood Magic + Berserk sustain!), zeroes `Malice` Impale storage & Bleed,
        #   and triggers `Brutality II`'s `50% less Elemental` (or `Pure Brutality`'s 0x Elemental!).
        _ac_lv = max(13, min(20, int(other_base_lv)))
        _ac_sups = set(bp.ancestral_cry_supports or ("Prolonged Duration II",))
        _gm_all_ac = GM.load_all_gem_meta()
        _ac_cost_m = 1.0
        for _sn in _ac_sups:
            _cm = _gm_all_ac[_sn].cost_multiplier_pct if _sn in _gm_all_ac else None
            if _cm:
                _ac_cost_m *= float(_cm) / 100.0
        _ac_cost = ANCESTRAL_CRY_COST_BY_LV.get(_ac_lv, 44.0) * _ac_cost_m
        _ac_dur_m = (
            1.35 if "Prolonged Duration II" in _ac_sups else (1.30 if "Prolonged Duration I" in _ac_sups else 1.0)
        )
        _ac_dur_s = 8.0 * _ac_dur_m
        _ac_cast_t = 0.80 / max(0.5, 1.0 + (tst.get("inc_skill_speed", 0.0) + asc_small["inc_skill_speed"]) / 100.0)
        _ac_meginord_g = float(gg.get("meginord_glory_per_s", 0.0)) if _has_meginord else 0.0

        # Boss Ignite Glory rate (Unique boss MP = 20, 5s base Ignite dur, 0% if no Fire damage on hits!)
        _wc_has_fire_hit = (not wc_no_ele_chaos) and (
            aof_active
            or bp.use_icry
            or comb_f_max > 0.0
            or ex_fire_base > 0.0
            or wc_extra_fire_sup > 0.0
            or tst["extra_fire_from_phys"] > 0.0
        )
        _cyc_has_fire_hit = (not cyc_no_ele_chaos) and (
            aof_active
            or comb_f_max > 0.0
            or ex_fire_base > 0.0
            or cyc_extra_fire_sup > 0.0
            or tst["extra_fire_from_phys"] > 0.0
        )
        _ac_boss_ignite_glory_s = 0.0
        if aof_active:
            _ac_boss_ignite_glory_s = 4.0  # Continuous Fire hits re-igniting MP=20 Unique boss (~every 5s)
        elif _wc_has_fire_hit or _cyc_has_fire_hit:
            # Physical build with Infernal Cry / small flat Fire: single empowered WC per ~4.5s weave;
            # Brutality II halves Fire hit (50% less Elemental) -> low Flammability buildup vs 32M pinnacle boss.
            _icry_ignite_p = 0.25 if ("Brutality II" in wc_s) else 0.55
            _wc_rate_s = float(mc_exp.get("wc_casts", 0)) / max(1.0, float(tot_t_mc))
            _ac_boss_ignite_glory_s = (min(4.0, 20.0 * _icry_ignite_p * _wc_rate_s) if _wc_has_fire_hit else 0.0) + (
                1.5 if _cyc_has_fire_hit else 0.0
            )
        _ac_boss_glory_s = _ac_boss_ignite_glory_s + _ac_meginord_g + knight_glory_passive_s

        # Clear Ignite Glory rate (0.0 on pure Physical Cyclone with no Fire damage!)
        _clr_has_fire_hit = bool(
            _infernal_step_active
            or aof_active
            or has_flamewalker
            or _has_bereks_respite
            or (
                (not cyc_no_ele_chaos)
                and (
                    comb_f_max > 0.0
                    or ex_fire_base > 0.0
                    or cyc_extra_fire_sup > 0.0
                    or tst["extra_fire_from_phys"] > 0.0
                )
            )
        )
        if _infernal_step_active or aof_active:
            _ac_clear_ignite_glory_s = 12.0
        elif has_flamewalker or _has_bereks_respite:
            _ac_clear_ignite_glory_s = 6.0 * (0.5 if cyc_has_brut2 else 1.0)
        elif _clr_has_fire_hit:
            _ac_clear_ignite_glory_s = 3.0 * (0.5 if cyc_has_brut2 else 1.0)
        else:
            _ac_clear_ignite_glory_s = 0.0
        _ac_clear_glory_s = _ac_clear_ignite_glory_s + _ac_meginord_g + knight_glory_passive_s

        _ac_boss_cyc_s = (_ac_dur_s + _ac_cast_t + 100.0 / _ac_boss_glory_s) if _ac_boss_glory_s > 1e-6 else 0.0
        _ac_clear_cyc_s = (_ac_dur_s + _ac_cast_t + 100.0 / _ac_clear_glory_s) if _ac_clear_glory_s > 1e-6 else 0.0
        _ac_boss_uptime = (_ac_dur_s / _ac_boss_cyc_s) if _ac_boss_cyc_s > 0.0 else 0.0
        _ac_clear_uptime = (_ac_dur_s / _ac_clear_cyc_s) if _ac_clear_cyc_s > 0.0 else 0.0
        _ac_uptime = max(_ac_boss_uptime, _ac_clear_uptime)

        _ac_boss_cost_s = (_ac_cost / _ac_boss_cyc_s) if _ac_boss_cyc_s > 0.0 else 0.0
        _ac_clear_cost_s = (_ac_cost / _ac_clear_cyc_s) if _ac_clear_cyc_s > 0.0 else 0.0
        _opt_boss_cost_s += _ac_boss_cost_s
        _opt_clear_cost_s += _ac_clear_cost_s

        # Model exact 100% Phys->Fire conversion impact on Worldcutter & Cyclone during Ancestral Cry!
        _ac_boss_exp_mult = 1.0
        _ac_boss_std_mult = 1.0
        _ac_clear_dmg_mult = 1.0
        _ac_bricks_boss_sustain = False
        _ac_bricks_clear_sustain = False

        if _ac_boss_uptime > 0.0:
            _ac_wc_added_bp = _cb_wc_cost_saved * clr_bp_karui_pct if has_blood_magic else 0.0
            _ac_wc_atalui_p = (
                min(40.0, 2.0 * math.floor(_cb_wc_cost_saved / 20.0))
                if (uses_atalui and has_blood_magic and _cb_wc_cost_saved > 0.0)
                else 0.0
            )
            _wc_norm_std = float(
                eval_damage_hit(
                    WC_FULL[wc_lv]["strike_pct"] * wc_stage_mult,
                    wc_sup_no_combo,
                    float(mon_lv82.armour),
                    0.50,
                    uses_rakiata_wc,
                    bp.use_icry,
                    added_bp_phys=_ac_wc_added_bp,
                    is_boss=True,
                    extra_phys_bonus=_ac_wc_atalui_p + wc_extra_phys_sup,
                    bloodwell_extra_phys_pct=_bw_boss_extra_phys_pct_saved,
                    phys_more_mult=wc_phys_more,
                    ele_more_mult=wc_ele_more,
                    heft_max_phys=wc_has_heft,
                    is_channelling=True,
                    extra_fire_bonus=wc_extra_fire_sup,
                    cold_light_more_mult=wc_cold_light_more,
                    no_ele_chaos=wc_no_ele_chaos,
                    extra_inc_cdb=wc_extra_inc_cdb,
                    crit_chance_more_mult=wc_crit_chance_more,
                )
            )
            _wc_conv_std = float(
                eval_damage_hit(
                    WC_FULL[wc_lv]["strike_pct"] * wc_stage_mult,
                    wc_sup_no_combo * 1.30,  # Ancestral Boost: +30% more dmg (`Misc.lua:191`)
                    float(mon_lv82.armour),
                    0.50,
                    uses_rakiata_wc,
                    bp.use_icry,
                    added_bp_phys=_ac_wc_added_bp,
                    is_boss=True,
                    extra_phys_bonus=_ac_wc_atalui_p + wc_extra_phys_sup,
                    bloodwell_extra_phys_pct=_bw_boss_extra_phys_pct_saved,
                    phys_more_mult=wc_phys_more,
                    ele_more_mult=wc_ele_more,
                    heft_max_phys=wc_has_heft,
                    is_channelling=True,
                    extra_fire_bonus=wc_extra_fire_sup,
                    cold_light_more_mult=wc_cold_light_more,
                    phys_to_fire_conv=1.0,
                    no_ele_chaos=wc_no_ele_chaos,
                    extra_inc_cdb=wc_extra_inc_cdb,
                    crit_chance_more_mult=wc_crit_chance_more,
                )
            )
            _wc_norm_exp = float(
                eval_damage_hit(
                    WC_FULL[wc_lv]["strike_pct"] * wc_stage_mult,
                    wc_sup_no_combo,
                    float(mon_lv82.armour),
                    0.75,
                    uses_rakiata_wc,
                    bp.use_icry,
                    added_bp_phys=_ac_wc_added_bp,
                    is_boss=True,
                    extra_phys_bonus=_ac_wc_atalui_p + wc_extra_phys_sup,
                    bloodwell_extra_phys_pct=_bw_boss_extra_phys_pct_saved,
                    phys_more_mult=wc_phys_more,
                    ele_more_mult=wc_ele_more,
                    heft_max_phys=wc_has_heft,
                    is_channelling=True,
                    extra_fire_bonus=wc_extra_fire_sup,
                    cold_light_more_mult=wc_cold_light_more,
                    no_ele_chaos=wc_no_ele_chaos,
                    extra_inc_cdb=wc_extra_inc_cdb,
                    crit_chance_more_mult=wc_crit_chance_more,
                )
            )
            _wc_conv_exp = float(
                eval_damage_hit(
                    WC_FULL[wc_lv]["strike_pct"] * wc_stage_mult,
                    wc_sup_no_combo * 1.30,
                    float(mon_lv82.armour),
                    0.75,
                    uses_rakiata_wc,
                    bp.use_icry,
                    added_bp_phys=_ac_wc_added_bp,
                    is_boss=True,
                    extra_phys_bonus=_ac_wc_atalui_p + wc_extra_phys_sup,
                    bloodwell_extra_phys_pct=_bw_boss_extra_phys_pct_saved,
                    phys_more_mult=wc_phys_more,
                    ele_more_mult=wc_ele_more,
                    heft_max_phys=wc_has_heft,
                    is_channelling=True,
                    extra_fire_bonus=wc_extra_fire_sup,
                    cold_light_more_mult=wc_cold_light_more,
                    phys_to_fire_conv=1.0,
                    no_ele_chaos=wc_no_ele_chaos,
                    extra_inc_cdb=wc_extra_inc_cdb,
                    crit_chance_more_mult=wc_crit_chance_more,
                )
            )
            # During Ancestral Cry, 0 Physical Hit Damage -> 0 Impale storage & 0 Bleed!
            _imp_sh_exp = float((exp_res.get("impale_diag") or {}).get("impale_dps_share_pct", 0.0)) / 100.0
            _bld_sh_exp = float(exp_res.get("bleed_dps", 0.0)) / max(1.0, float(exp_res.get("steady_state_dps", 1.0)))
            _phys_proc_keep = max(0.0, 1.0 - _imp_sh_exp - _bld_sh_exp)
            _wc_ratio_std = (_wc_conv_std / max(1.0, _wc_norm_std)) * _phys_proc_keep
            _wc_ratio_exp = (_wc_conv_exp / max(1.0, _wc_norm_exp)) * _phys_proc_keep
            _ac_cast_pen = 1.0 - (_ac_cast_t / max(1.0, _ac_boss_cyc_s))
            _ac_boss_std_mult = ((1.0 - _ac_boss_uptime) + _ac_boss_uptime * _wc_ratio_std) * _ac_cast_pen
            _ac_boss_exp_mult = ((1.0 - _ac_boss_uptime) + _ac_boss_uptime * _wc_ratio_exp) * _ac_cast_pen
            # Sustain check without Fire Leech (`not eff_vaal_artefacts`): Physical Leech drops to 0 for the full 10.8s window!
            if not eff_vaal_artefacts:
                _boss_phys_leech_s = float(sustain_detail.get("avg_eff_leech_s", 0.0)) + float(
                    sustain_detail.get("avg_instant_leech_s", 0.0)
                )
                _boss_non_leech_rec_s = max(0.0, float(recovery_s) - _boss_phys_leech_s)
                _boss_win_drain_s = (
                    float(exp_res["cost_per_s"])
                    + _ac_boss_cost_s
                    + (berserk_drain_s if has_blood_magic else 0.0)
                    + (_sevira_avg_drain_s if has_blood_magic else 0.0)
                )
                _boss_win_deficit = max(0.0, _boss_win_drain_s - _boss_non_leech_rec_s) * _ac_dur_s
                _boss_avg_rec_ac = _boss_non_leech_rec_s + _boss_phys_leech_s * (1.0 - _ac_boss_uptime)
                if (has_blood_magic and _boss_win_deficit > 0.35 * max_life) or (
                    _boss_avg_rec_ac < _boss_win_drain_s - 1e-6
                ):
                    _ac_bricks_boss_sustain = True

            # Volcanic Eruption (0.40s CD, 211% AD Fire, 100% Phys->Fire, 1 proj hitting boss):
            # Defer applying boss DPS until clear sustain brick check also runs so a self-bricking skill
            # NEVER awards positive DPS upside anywhere!
            _ve_hit_std = float(
                eval_damage_hit(
                    211.0, 1.0, float(mon_lv82.armour), 0.50, False, False, is_boss=True, phys_to_fire_conv=1.0
                )
            )
            _ve_hit_exp = float(
                eval_damage_hit(
                    211.0, 1.0, float(mon_lv82.armour), 0.75, False, False, is_boss=True, phys_to_fire_conv=1.0
                )
            )
            _ve_rate_s = min(2.5, float(est_hits_s))
        else:
            _ve_hit_std = 0.0
            _ve_hit_exp = 0.0
            _ve_rate_s = 0.0

        _ac_clear_dmg_mult = 1.0
        if _ac_clear_uptime > 0.0:
            _cyc_norm_c = float(
                eval_damage_hit(
                    CYC_FULL[cyc_lv]["cyc_pct"],
                    clr_more_unit,
                    float(mon_clear_lv82.armour),
                    0.0,
                    False,
                    False,
                    added_bp_phys=clr_added_bp,
                    is_boss=False,
                    use_ws1=use_ws1_clear,
                    extra_phys_bonus=cyc_extra_phys_sup,
                    bloodwell_extra_phys_pct=_bw_clear_extra_phys_pct,
                    phys_more_mult=cyc_phys_more_sup,
                    ele_more_mult=cyc_ele_more_sup,
                    heft_max_phys=clr_cyc_has_heft,
                    clear_killed_dmg_add=clr_killed_dmg_add,
                    is_channelling=True,
                    hit_chance_override=hit_chance_clear,
                    no_ele_chaos=cyc_no_ele_chaos,
                )
            )
            _cyc_conv_c = float(
                eval_damage_hit(
                    CYC_FULL[cyc_lv]["cyc_pct"],
                    clr_more_unit * 1.30,
                    float(mon_clear_lv82.armour),
                    0.0,
                    False,
                    False,
                    added_bp_phys=clr_added_bp,
                    is_boss=False,
                    use_ws1=use_ws1_clear,
                    extra_phys_bonus=cyc_extra_phys_sup,
                    bloodwell_extra_phys_pct=_bw_clear_extra_phys_pct,
                    phys_more_mult=cyc_phys_more_sup,
                    ele_more_mult=cyc_ele_more_sup,
                    heft_max_phys=clr_cyc_has_heft,
                    clear_killed_dmg_add=clr_killed_dmg_add,
                    is_channelling=True,
                    hit_chance_override=hit_chance_clear,
                    phys_to_fire_conv=1.0,
                    no_ele_chaos=cyc_no_ele_chaos,
                )
            )
            if not eff_vaal_artefacts:
                _clr_non_leech_rec_s = (
                    (clear_regen + clear_on_hit * clr_hits_s)
                    if has_blood_magic
                    else (base_m_regen + lav_eff_s + mana_on_hit_flat * clr_hits_s)
                )
                _clr_phys_leech_val = max(0.0, clr_rec_s - _clr_non_leech_rec_s)
                _clr_win_drain_s = clr_cost_s + _ac_clear_cost_s
                _clr_win_deficit = max(0.0, _clr_win_drain_s - _clr_non_leech_rec_s) * _ac_dur_s
                _clr_avg_rec_ac = _clr_non_leech_rec_s + _clr_phys_leech_val * (1.0 - _ac_clear_uptime)
                if (has_blood_magic and _clr_win_deficit > 0.35 * clear_life) or (
                    _clr_avg_rec_ac < _clr_win_drain_s - 1e-6
                ):
                    _ac_bricks_clear_sustain = True
            _ac_clear_dmg_mult = (1.0 - _ac_clear_uptime) + _ac_clear_uptime * (_cyc_conv_c / max(1.0, _cyc_norm_c))

        _ac_bricks_any = _ac_bricks_boss_sustain or _ac_bricks_clear_sustain
        if _ac_boss_uptime > 0.0:
            _eff_ac_std_m = min(1.0, _ac_boss_std_mult) if _ac_bricks_any else _ac_boss_std_mult
            _eff_ac_exp_m = min(1.0, _ac_boss_exp_mult) if _ac_bricks_any else _ac_boss_exp_mult
            _eff_ve_std = 0.0 if _ac_bricks_any else (_ve_hit_std * _ve_rate_s * _ac_boss_uptime)
            _eff_ve_exp = 0.0 if _ac_bricks_any else (_ve_hit_exp * _ve_rate_s * _ac_boss_uptime)
            std_res = {
                **std_res,
                "eff_dps_32m": round(float(std_res["eff_dps_32m"]) * _eff_ac_std_m + _eff_ve_std),
                "steady_state_dps": round(float(std_res["steady_state_dps"]) * _eff_ac_std_m + _eff_ve_std),
            }
            exp_res = {
                **exp_res,
                "eff_dps_32m": round(float(exp_res["eff_dps_32m"]) * _eff_ac_exp_m + _eff_ve_exp),
                "steady_state_dps": round(float(exp_res["steady_state_dps"]) * _eff_ac_exp_m + _eff_ve_exp),
            }
        if _ac_clear_uptime > 0.0:
            if _ac_bricks_any:
                _ac_clear_dmg_mult = min(1.0, _ac_clear_dmg_mult)
            clear_dps *= _ac_clear_dmg_mult
            pack_clear_dps = clear_dps * pack_clear_mult

        if _ac_bricks_boss_sustain:
            sustain_detail["boss_sustain_ok"] = False
            sustain_detail["sustain_ok"] = False
            sustain_detail["ancestral_cry_bricks_phys_leech"] = True
        if _ac_bricks_clear_sustain:
            clear_sustain_ok = False
            sustain_detail["clear_sustain_ok"] = False
            sustain_detail["sustain_ok"] = False
            sustain_detail["ancestral_cry_bricks_phys_leech"] = True

        _ac_usable = bool(_ac_uptime >= 0.05 and (not _ac_bricks_boss_sustain) and (not _ac_bricks_clear_sustain))
        _ac_flashy_ok = bool(
            _ac_usable and (_ac_clear_uptime >= 0.10 or (_ac_boss_uptime >= 0.10 and _ac_boss_exp_mult >= 1.0))
        )
        _opt_skills["Ancestral Cry"] = {
            "active": _ac_usable,
            "level": _ac_lv,
            "supports": sorted(_ac_sups),
            "cost": round(_ac_cost, 1),
            "duration_s": round(_ac_dur_s, 2),
            "boss_ignite_glory_s": round(_ac_boss_ignite_glory_s, 2),
            "clear_ignite_glory_s": round(_ac_clear_ignite_glory_s, 2),
            "boss_uptime": round(_ac_boss_uptime, 3),
            "clear_uptime": round(_ac_clear_uptime, 3),
            "uptime": round(_ac_uptime, 3),
            "phys_to_fire_conv_pct": 100,
            "has_fire_leech": bool(eff_vaal_artefacts),
            "bricks_sustain": bool(_ac_bricks_boss_sustain or _ac_bricks_clear_sustain),
            "boss_exp_mult": round(_ac_boss_exp_mult, 4),
            "volcanic_steps": _ac_flashy_ok,
        }
        if _ac_flashy_ok:
            dyn_flashy.append("Ancestral Cry (Volcanic Steps shockwaves + extra Strike targets)")
            _flashy_pts += 1.5
            _vis_sources.append("ancestral_cry_volcanic")
            _auto_sources.append("ancestral_cry_volcanic")
            _other_fun_sources.append("ancestral_cry_volcanic")
    if use_blasphemy:
        _opt_skills["Blasphemy"] = {
            "active": True,
            "spirit": blasphemy_sp,
            "curse": _blasphemy_curse,
            "auto_curse": True,
        }
    if use_defiance_banner:
        _dfb_lv = max(8, min(20, int(other_base_lv)))
        _opt_skills["Defiance Banner"] = {
            "active": True,
            "level": _dfb_lv,
            "spirit": dfb_sp,
            "glory_req": 100,
            "duration_s": round(_dfb_dur_s, 2),
            "uptime": round(defiance_banner_uptime, 3),
            "more_ar_ev_pct": 30.0,
            "inc_ms_pct": 30.0,
        }
    # Allocate shared remaining Frenzy to Slicing Winds first, then Echoing Strikes (zero double-counting).
    # Model bossing and mapping Frenzy competition SEPARATELY:
    # - `Slicing_Winds.txt:48`: consumes ALL Frenzy Charges on cast (0.75s base cast time).
    # - In mapping with `map_stance_mode in ("blood", "sand")`, Bloodied Blade / Sand Scour consume Frenzy FIRST;
    #   ONLY genuine mapping Frenzy surplus (`sc_multi.charges_earned - sc_multi.charges_spent >= 1.0` over the 24s
    #   multi-pack map) can fund Slicing Winds in clear — NEVER bossing Sniper's Mark surplus!
    # - Count Slicing Winds' periodic manual cast honestly in `manual_actions` (`setup_presses_per_10s`, button counts)
    #   and deduct its cast-time opportunity cost from clear DPS!
    if bp.use_slicing_winds:
        _sw_lv = max(7, min(20, int(other_base_lv)))
        _sw_row = SLICING_WINDS_FULL[_sw_lv]
        _sw_sups_tup = (
            tuple(bp.slicing_winds_supports)
            if bp.slicing_winds_supports is not None
            else DEFAULT_SLICING_WINDS_SUPPORTS
        )
        _sw_sups = set(_sw_sups_tup)
        _sw_cost = float(_sw_row["mana"])
        _sw_cost_m = 1.0
        _gm_all_sw = GM.load_all_gem_meta()
        for _sn in _sw_sups:
            _cm = _gm_all_sw[_sn].cost_multiplier_pct if _sn in _gm_all_sw else None
            if _cm:
                _sw_cost_m *= float(_cm) / 100.0
        _sw_cost *= _sw_cost_m
        _sw_dur_m = (
            1.35 if "Prolonged Duration II" in _sw_sups else (1.30 if "Prolonged Duration I" in _sw_sups else 1.0)
        )
        _sw_perp_m = 0.75 if "Perpetual Charge" in _sw_sups else 1.0
        # Heightened Charges (`sup_dex.lua:SupportHeightenedChargesPlayer`, 115% cost):
        # 25% chance to double charge-consumption benefit -> 1.25x expected buff duration (added phys stays capped at max_frenzy).
        _sw_hc_m = 1.25 if "Heightened Charges" in _sw_sups else 1.0
        # Priority-1 `Brutality_I.txt:14-15` (+25% Extra Phys, 50% less Ele), `Brutality_II.txt:14-15,51-53` (1.0.0:
        # +30% Extra Phys additive with Bloodwell/global extra phys, 50% less Ele), `Pure_Brutality.txt:49-69`
        # (30% more Phys, 0 Ele/Chaos), `Execute_II.txt:41-47` (+50% more hit dmg vs Low Life <=35%), `Heft.txt:60-66`
        # (+30% more Maximum Physical Hit Damage applied to max endpoint only), `Magnified_Area_I/II.txt` (+35%/+45%).
        _sw_extra_phys_pct = 30.0 if "Brutality II" in _sw_sups else (25.0 if "Brutality I" in _sw_sups else 0.0)
        _sw_phys_more = 1.30 if "Pure Brutality" in _sw_sups else 1.0
        _sw_ele_more = (
            0.0
            if "Pure Brutality" in _sw_sups
            else (0.50 if ("Brutality II" in _sw_sups or "Brutality I" in _sw_sups) else 1.0)
        )
        _sw_chaos_more = 0.0 if "Pure Brutality" in _sw_sups else 1.0
        _sw_exec_boss_m = (
            (1.0 / (0.65 + 0.35 / 1.50))
            if "Execute II" in _sw_sups
            else ((1.0 / (0.65 + 0.35 / 1.40)) if "Execute I" in _sw_sups else 1.0)
        )
        _sw_heft_max_m = 1.30 if "Heft" in _sw_sups else 1.0
        _sw_conc_m = 1.30 if "Concentrated Area" in _sw_sups else 1.0
        _sw_inc_aoe = float(tst.get("inc_aoe", 0.0)) + (
            45.0 if "Magnified Area II" in _sw_sups else (35.0 if "Magnified Area I" in _sw_sups else 0.0)
        )
        _sw_wave_radius_m = round(4.0 * math.sqrt(max(0.25, 1.0 + _sw_inc_aoe / 100.0)), 2)
        _sw_cast_t = 0.75 / max(0.5, 1.0 + (tst.get("inc_skill_speed", 0.0) + asc_small["inc_skill_speed"]) / 100.0)

        # 1. Bossing Slicing Winds uptime strictly from bossing Frenzy surplus (`_frenzy_rem_s`)
        if _frenzy_rem_s > 1e-6:
            _sw_charges = max(1, _max_frenzy_opt)
            _sw_dur_s = (
                6.0 * _sw_charges * _sw_hc_m * 1.20 * _sw_dur_m
            )  # 20Q +20% inc duration (`Slicing_Winds.txt:62`)
            _sw_eff_charges_cost = float(_sw_charges) * _sw_perp_m
            _sw_ramp_s = _sw_eff_charges_cost / _frenzy_rem_s
            _sw_cyc_s = max(_sw_dur_s, _sw_ramp_s) + _sw_cast_t
            _sw_boss_uptime = min(1.0, _sw_dur_s / _sw_cyc_s)
            _frenzy_rem_s = max(0.0, _frenzy_rem_s - (_sw_eff_charges_cost / _sw_cyc_s))
            _sw_boss_cost_rate = _sw_cost / max(0.5, _sw_cyc_s)
            _opt_boss_cost_s += _sw_boss_cost_rate
            _sw_p_min_tot = float(comb_p_min) + float(_sw_row["p_min"]) * _sw_charges
            _sw_p_max_tot = (float(comb_p_max) + float(_sw_row["p_max"]) * _sw_charges) * _sw_heft_max_m
            _sw_expected_p = (
                M.lucky_range_expected(_sw_p_min_tot, _sw_p_max_tot)
                if eff_lucky_phys
                else 0.5 * (_sw_p_min_tot + _sw_p_max_tot)
            )
            _sw_base_phys = _sw_expected_p * (float(_sw_row["ad_pct"]) / 100.0)
            _sw_phys_part = (
                _sw_base_phys
                * (1.0 + (_sw_extra_phys_pct + _bw_boss_extra_phys_pct_saved) / 100.0)
                * _sw_phys_more
                * (1.0 + (tst["inc_phys"] + tst["inc_area_dmg"] + tst["inc_attack"]) / 100.0)
            )
            _sw_ele_extra_frac = (ex_fire_base + ex_cold_base + ex_light_base) / 100.0
            _sw_ele_part = (
                _sw_base_phys
                * _sw_ele_extra_frac
                * _sw_ele_more
                * (1.0 + (tst.get("inc_ele", 0.0) + tst["inc_area_dmg"] + tst["inc_attack"]) / 100.0)
                * (1.0 - 0.50)  # conservative 50% pinnacle elemental resist before pen/exposure
            )
            _sw_chaos_part = (
                _sw_base_phys
                * (ex_chaos_base / 100.0)
                * _sw_chaos_more
                * (1.0 + (tst["inc_area_dmg"] + tst["inc_attack"]) / 100.0)
                * (1.0 - 0.30)
            )
            _sw_wave_hit = (_sw_phys_part + _sw_ele_part + _sw_chaos_part) * _sw_conc_m * _sw_exec_boss_m * hit_chance
            _sw_wave_dps = _sw_wave_hit * float(est_hits_s) * _sw_boss_uptime
            # Honest boss cast-time opportunity cost + conservative Shockwave contribution!
            _sw_boss_cast_frac = min(0.25, _sw_cast_t / max(0.5, _sw_cyc_s))
            _sw_std_net = round(float(std_res["eff_dps_32m"]) * (1.0 - _sw_boss_cast_frac) + _sw_wave_dps)
            _sw_exp_net = round(float(exp_res["eff_dps_32m"]) * (1.0 - _sw_boss_cast_frac) + _sw_wave_dps)
            std_res = {
                **std_res,
                "eff_dps_32m": _sw_std_net,
                "steady_state_dps": round(
                    float(std_res["steady_state_dps"]) * (1.0 - _sw_boss_cast_frac) + _sw_wave_dps
                ),
            }
            exp_res = {
                **exp_res,
                "eff_dps_32m": _sw_exp_net,
                "steady_state_dps": round(
                    float(exp_res["steady_state_dps"]) * (1.0 - _sw_boss_cast_frac) + _sw_wave_dps
                ),
            }
            # Record manual boss setup action onto the live `manual_actions_out` list (preserves WS3 Greentusk Engage!)
            _sw_boss_casts_48 = max(1, round(tot_t_mc / max(1.0, _sw_cyc_s)))
            _sw_b_set = list(manual_actions_out["bossing"].get("setup_actions") or ())
            if not any(isinstance(x, dict) and x.get("skill") == "Slicing Winds" for x in _sw_b_set):
                _sw_b_set.append(
                    {
                        "skill": "Slicing Winds",
                        "role": "frenzy_wind_waves_buff",
                        "casts_48cyc": _sw_boss_casts_48,
                        "avg_cadence_s": round(_sw_cyc_s, 2),
                    }
                )
            manual_actions_out["bossing"]["setup_actions"] = _sw_b_set
            manual_actions_out["bossing"]["setup_button_count"] = len(_sw_b_set)
            manual_actions_out["bossing"]["total_combat_buttons"] = 2 + len(_sw_b_set)
        else:
            _sw_charges = 0
            _sw_dur_s = 0.0
            _sw_cyc_s = 0.0
            _sw_boss_uptime = 0.0
            _sw_boss_cost_rate = 0.0
            _sw_wave_dps = 0.0

        # 2. Mapping Slicing Winds uptime strictly from MAPPING Frenzy surplus AFTER Eviscerate or Bloodied Blade / Sand Scour!
        # Priority-1 `Slicing_Winds.txt:48`: Slicing Winds consumes ALL Frenzy Charges on use (not 1 surplus charge!).
        # When mapping with charge-gated Eviscerate (which also consumes ALL Frenzy Charges), Slicing Winds directly
        # conflicts with Eviscerate unless mapping overflows a full `_max_frenzy_opt` stack over the 24s map window.
        _sw_map_elapsed = max(1.0, float(sc_multi["elapsed_s"]))
        _sw_ev_conflict = bool(_clear_skill_mode == "eviscerate" and _eviscerate_active)
        if _sw_ev_conflict:
            _map_frenzy_rem_s = float(_ev_frenzy_surplus_s)
            _map_frenzy_surplus_24s = _map_frenzy_rem_s * _sw_map_elapsed
        elif eff_map_stance in ("blood", "sand") and float(sc_multi["enhanced_spin_uptime_frac"]) > 0.0:
            _map_frenzy_surplus_24s = max(0.0, float(sc_multi["charges_earned"]) - float(sc_multi["charges_spent"]))
            _map_frenzy_rem_s = _map_frenzy_surplus_24s / _sw_map_elapsed
        else:
            _map_frenzy_surplus_24s = float(sc_multi["charges_earned"]) + float(bs_frenzy_per_s) * _sw_map_elapsed
            _map_frenzy_rem_s = _map_frenzy_surplus_24s / _sw_map_elapsed

        _sw_map_min_surplus = float(max(1, _max_frenzy_opt)) if _sw_ev_conflict else 1.0
        if _map_frenzy_surplus_24s >= _sw_map_min_surplus - 1e-9 and _map_frenzy_rem_s > 1e-6:
            _sw_map_charges = (
                max(1, _max_frenzy_opt)
                if _sw_ev_conflict
                else max(1, min(_max_frenzy_opt, math.floor(_map_frenzy_surplus_24s + 1e-9)))
            )
            _sw_map_dur_s = 6.0 * _sw_map_charges * _sw_hc_m * 1.20 * _sw_dur_m
            _sw_map_eff_ch = float(_sw_map_charges) * _sw_perp_m
            _sw_map_ramp_s = _sw_map_eff_ch / _map_frenzy_rem_s
            _sw_map_cyc_s = max(_sw_map_dur_s, _sw_map_ramp_s) + _sw_cast_t
            _sw_map_uptime = min(1.0, _sw_map_dur_s / _sw_map_cyc_s)
            _sw_map_cost_rate = _sw_cost / max(0.5, _sw_map_cyc_s)
            _opt_clear_cost_s += _sw_map_cost_rate
            # Honest manual cast-time pause & periodic button press in mapping!
            _sw_map_cast_frac = min(0.25, _sw_cast_t / max(0.5, _sw_map_cyc_s))
            clear_dps *= 1.0 - _sw_map_cast_frac
            pack_clear_dps = clear_dps * pack_clear_mult
            _sw_presses_10s = 10.0 / max(1.0, _sw_map_cyc_s)
            _map_ma = manual_actions_out["mapping"]
            _map_ma["optional_setup_inputs"].append(
                f"Slicing Winds (consume surplus Frenzy every ~{round(_sw_map_cyc_s, 1)}s -> 4m Wind Waves)"
            )
            _map_ma["combat_button_count"] = (
                1 + len(_map_ma["recurring_setup_inputs"]) + len(_map_ma["optional_setup_inputs"])
            )
            _map_ma["setup_presses_per_10s"] = round(float(_map_ma["setup_presses_per_10s"]) + _sw_presses_10s, 2)
        else:
            _sw_map_charges = 0
            _sw_map_dur_s = 0.0
            _sw_map_cyc_s = 0.0
            _sw_map_uptime = 0.0
            _sw_map_cost_rate = 0.0

        _sw_map_active = bool(_sw_map_uptime >= 0.25)
        _sw_boss_active = bool(_sw_boss_uptime >= 0.25)
        _sw_uptime = _sw_map_uptime if _sw_map_active else _sw_boss_uptime
        _opt_skills["Slicing Winds"] = {
            "active": bool(_sw_map_active or _sw_boss_active),
            "map_active": _sw_map_active,
            "boss_active": _sw_boss_active,
            "level": _sw_lv,
            "supports": list(_sw_sups_tup),
            "cost": round(_sw_cost, 1),
            "cost_resource": "life" if has_blood_magic else "mana",
            "cast_time_s": round(_sw_cast_t, 3),
            "frenzy_consumed": _sw_charges,
            "map_frenzy_consumed": _sw_map_charges,
            "map_frenzy_surplus_24s": round(_map_frenzy_surplus_24s, 2),
            "duration_s": round(_sw_dur_s, 2),
            "map_duration_s": round(_sw_map_dur_s, 2),
            "map_cycle_s": round(_sw_map_cyc_s, 2),
            "uptime": round(_sw_uptime, 3),
            "boss_uptime": round(_sw_boss_uptime, 3),
            "map_uptime": round(_sw_map_uptime, 3),
            "boss_cost_per_s": round(_sw_boss_cost_rate, 2),
            "clear_cost_per_s": round(_sw_map_cost_rate, 2),
            "extra_phys_pct": round(_sw_extra_phys_pct, 1),
            "ele_more_mult": round(_sw_ele_more, 2),
            "execute_boss_mult": round(_sw_exec_boss_m, 4),
            "wave_radius_m": _sw_wave_radius_m,
            "shockwave_conservative_dps": round(_sw_wave_dps, 1),
        }
        # Only award mapping flashy/auto-trigger credit when Slicing Winds has genuine MAPPING uptime!
        if _sw_map_active:
            dyn_flashy.append("Slicing Winds (4m cone Shockwaves + Wind Blades)")
            _flashy_pts += 1.5
            _vis_sources.append("slicing_winds")
            _auto_sources.append("slicing_winds")
    if bp.use_echoing_strikes:
        _es_lv = max(9, min(20, int(other_base_lv)))
        _es_row = ECHOING_STRIKES_FULL[_es_lv]
        _es_sups = set(bp.echoing_strikes_supports or ("Cooldown Recovery II",))
        _es_cdr = 20.0 + (
            40.0 if "Cooldown Recovery II" in _es_sups else (30.0 if "Cooldown Recovery I" in _es_sups else 0.0)
        )
        _es_cdr += float(tst["inc_cdr"] + asc_small["inc_cdr"])
        _es_cd_s = float(_es_row["cd_s"]) / max(0.5, 1.0 + _es_cdr / 100.0)
        _es_cost = float(_es_row["mana"])
        _es_cost_m = 1.0
        for _sn in _es_sups:
            _cm = GM.get_gem_meta(_sn).cost_multiplier_pct if _sn in GM.load_all_gem_meta() else None
            if _cm:
                _es_cost_m *= float(_cm) / 100.0
        _es_cost *= _es_cost_m
        _es_cast_t = 0.80 / max(0.5, 1.0 + (tst.get("inc_skill_speed", 0.0) + asc_small["inc_skill_speed"]) / 100.0)
        # `Keywords.txt:7827`: "Conditional Skills cannot be Echoed."
        # `Worldcutter.txt:331` is `Strike` without `Conditional` unless linked with `Combo Finisher` (`Combo_Finisher_II.txt:41`).
        # `Echoing_Strikes.txt:49,60` echoes in additional locations (`Keywords.txt:7822`: Echo deals 50% less damage);
        # retain conservative 0.0 single-target boss overlap DPS.
        _wc_has_cf = bool(wc_has_combo_finisher) or bool(_wc_sup_set_opt & {"Combo Finisher I", "Combo Finisher II"})
        _es_can_echo_wc = not _wc_has_cf
        _es_map_elapsed = max(1.0, float(sc_multi["elapsed_s"]))
        if _clear_skill_mode == "eviscerate" and _eviscerate_active:
            # Strict shared Frenzy budget: fund Echoing Strikes ONLY from remaining Eviscerate surplus AFTER Slicing Winds!
            _sw_map_spent_s = 0.0
            if bp.use_slicing_winds:
                _sw_d = _opt_skills.get("Slicing Winds") or {}
                _sw_mc = float(_sw_d.get("map_frenzy_consumed") or 0.0)
                _sw_mcyc = float(_sw_d.get("map_cycle_s") or 0.0)
                if _sw_mc > 0.0 and _sw_mcyc > 0.0:
                    _sw_perp_f = 0.75 if "Perpetual Charge" in set(_sw_d.get("supports") or ()) else 1.0
                    _sw_map_spent_s = (_sw_mc * _sw_perp_f) / _sw_mcyc
            _es_map_frenzy_s = max(0.0, float(_ev_frenzy_surplus_s) - _sw_map_spent_s)
        elif eff_map_stance in ("blood", "sand") and float(sc_multi["enhanced_spin_uptime_frac"]) > 0.0:
            _es_map_frenzy_s = (
                max(0.0, float(sc_multi["charges_earned"]) - float(sc_multi["charges_spent"])) / _es_map_elapsed
            )
        else:
            _es_map_frenzy_s = (
                float(sc_multi["charges_earned"]) + float(bs_frenzy_per_s) * _es_map_elapsed
            ) / _es_map_elapsed
        _es_frenzy_src_s = _frenzy_rem_s if _es_can_echo_wc else _es_map_frenzy_s
        _es_consumed = min(_max_frenzy_opt, math.floor(_es_frenzy_src_s * _es_cd_s))
        _es_can_cast = _es_consumed >= 1
        _es_afterimages = (1 + _es_consumed) if _es_can_cast else 0
        if _es_can_cast:
            if _es_can_echo_wc:
                _frenzy_rem_s = max(0.0, _frenzy_rem_s - (_es_consumed / max(0.5, _es_cd_s)))
            _es_cost_rate = _es_cost / max(0.5, _es_cd_s)
            _opt_clear_cost_s += _es_cost_rate
            if _es_can_echo_wc:
                _opt_boss_cost_s += _es_cost_rate
        _opt_skills["Echoing Strikes"] = {
            "active": _es_can_cast,
            "level": _es_lv,
            "cost": round(_es_cost, 1),
            "cost_resource": "life" if has_blood_magic else "mana",
            "cast_time_s": round(_es_cast_t, 3),
            "cooldown_s": round(_es_cd_s, 3),
            "frenzy_consumed": _es_consumed,
            "afterimages": _es_afterimages,
            "can_echo_worldcutter": _es_can_echo_wc,
            "worldcutter_blocked_reason": "Conditional (Combo Finisher)" if _wc_has_cf else "",
            "single_target_overlap_dps": 0.0,
        }
        if _es_can_cast:
            dyn_flashy.append(f"Echoing Strikes ({_es_afterimages} afterimages, pack coverage)")
            _flashy_pts += 1.4
            _vis_sources.append("echoing_strikes")
    if bp.use_shock_and_awe:
        _sa_lv = max(13, min(20, int(other_base_lv)))
        _sa_row = SHOCK_AND_AWE_FULL[_sa_lv]
        _sa_sups = set(bp.shock_and_awe_supports or ("Elemental Armament I",))
        _sa_cost = float(_sa_row["mana"])
        _sa_cost_m = 1.0
        _gm_all_sa = GM.load_all_gem_meta()
        for _sn in _sa_sups:
            _cm = _gm_all_sa[_sn].cost_multiplier_pct if _sn in _gm_all_sa else None
            if _cm:
                _sa_cost_m *= float(_cm) / 100.0
        _sa_cost *= _sa_cost_m
        _sa_dur_m = (
            1.35 if "Prolonged Duration II" in _sa_sups else (1.30 if "Prolonged Duration I" in _sa_sups else 1.0)
        )
        _sa_dur_s = 13.0 * _sa_dur_m  # 10s base + 3s at 20Q (`Shock_and_Awe.txt:54,62`)
        _sa_cast_t = 0.75 / max(0.5, 1.0 + (tst.get("inc_skill_speed", 0.0) + asc_small["inc_skill_speed"]) / 100.0)
        # Priority-1 bursty Cyclone weave Glory cadence (`Keywords.txt:4443`: 0.50s Glory ICD per skill per monster;
        # `Keywords.txt:4444`: cannot gain Glory while active; `Shock_and_Awe.txt:52`: 5 Glory per Shock).
        # Cyclone only spins for `wt` (~1.1s) inside each `dt` (~4.5s) weave separated by non-Shock Worldcutter/Sand Scour/
        # Infernal Cry -> ~2-3 Glory ticks per ~4.5s rotation, NOT continuous uniform hits every 0.50s!
        _sa_weave_dt = max(1.0, _avg_weave_dt_saved)
        _sa_cyc_shock_wt = max(0.0, _avg_cyc_wt_saved) * float(boss_cyc_ele_frac_exp)
        _sa_cyc_shock_hits = max(0.0, _avg_cyc_hits_saved) * float(boss_cyc_ele_frac_exp) * float(hit_chance)
        if (has_bereks_grip or bp.use_blade_conduit) and _sa_cyc_shock_wt > 1e-6 and _sa_cyc_shock_hits > 1e-6:
            _hit_dt_cyc = _sa_cyc_shock_wt / max(1.0, _sa_cyc_shock_hits)
            _sa_ticks_per_weave = min(
                _sa_cyc_shock_hits,
                1.0 + math.floor(max(0.0, _sa_cyc_shock_wt - _hit_dt_cyc) / 0.50),
            )
            _sa_glory_s = (5.0 * _sa_ticks_per_weave) / _sa_weave_dt
        elif boss_shock_uptime_exp > 0.05:
            _sa_glory_s = 5.0 * (float(boss_shock_uptime_exp) / 8.0)
        else:
            _sa_glory_s = 0.0
        if _has_meginord and _sa_glory_s > 0.0:
            _sa_glory_s += float(gg.get("meginord_glory_per_s", 0.0))
        if knight_glory_passive_s > 0.0:
            # Priority-1 `Knight.txt:61,65,142`: "Skills which require Glory generate 1/3 Glory every 2 seconds"
            _sa_glory_s += knight_glory_passive_s

        _sa_ramp_s = 0.0
        _sa_cyc_s = 0.0
        _sa_clr_cyc_s = 0.0
        _sa_boss_cost_rate = 0.0
        _sa_clr_cost_rate = 0.0
        _sa_cast_opp_pen_pct = 0.0
        _sa_net_boss_exp_delta = 0.0
        _sa_net_clear_dps_delta = 0.0
        _sa_atk_light_std_dps = 0.0
        _sa_atk_light_exp_dps = 0.0
        _sa_atk_light_clr_dps = 0.0
        if _sa_glory_s > 1e-6:
            _sa_ramp_s = 50.0 / _sa_glory_s
            _sa_cyc_s = _sa_ramp_s + _sa_cast_t + _sa_dur_s
            _sa_uptime = _sa_dur_s / _sa_cyc_s
            _sa_clr_cyc_s = 5.0 + _sa_cast_t + _sa_dur_s
            _sa_clr_uptime = _sa_dur_s / _sa_clr_cyc_s
            # Boss uses boss weave cadence; clear uses faster pack Shock cadence (`_sa_clr_cyc_s`)!
            _sa_boss_cost_rate = _sa_cost / max(0.5, _sa_cyc_s)
            _sa_clr_cost_rate = _sa_cost / max(0.5, _sa_clr_cyc_s)
            _opt_boss_cost_s += _sa_boss_cost_rate
            _opt_clear_cost_s += _sa_clr_cost_rate
            # Cast-time opportunity cost (~0.65s cast every _sa_cyc_s) vs honest Lightning-res-mitigated
            # Charged Bolts AND Shock and Awe's added Attack Lightning damage on ordinary Attacks
            # (`Shock_and_Awe.txt:49-53`: Buff grants (1-2) to (28-47) added Attack Lightning damage)!
            _sa_cast_opp_frac = _sa_cast_t / max(1.0, _sa_cyc_s)
            _sa_cast_opp_pen_pct = _sa_cast_opp_frac * 100.0
            _sa_wc_rate_s = float(mc_exp.get("wc_casts", 0)) / max(1.0, float(tot_t_mc))
            _sa_cyc_hits_s = (_avg_cyc_hits_saved * float(mc_exp.get("cyc_weaves", 48))) / max(1.0, float(tot_t_mc))
            _sa_boss_melee_hits_s = min(
                10.0,
                (
                    float(mc_exp.get("wc_casts", 0))
                    + float(mc_exp.get("bb_casts", 0))
                    + float(mc_exp.get("ss_casts", 0))
                    + _avg_cyc_hits_saved * float(mc_exp.get("cyc_weaves", 48))
                )
                / max(1.0, float(tot_t_mc)),
            )
            _sa_avg_flat_l = 0.5 * (float(_sa_row["l_min"]) + float(_sa_row["l_max"]))
            _sa_ele_more = (
                1.25 if "Elemental Armament II" in _sa_sups else (1.20 if "Elemental Armament I" in _sa_sups else 1.0)
            )
            _sa_crit_ign = gg.get("crit_ignores_ele_res", 0.0) > 0.0
            _sa_res_std = 1.0 if _sa_crit_ign else 0.50
            _sa_res_exp = 1.0 if _sa_crit_ign else 0.25
            _sa_wc_res_std = 1.50 if uses_rakiata_wc else _sa_res_std
            _sa_wc_res_exp = 1.75 if uses_rakiata_wc else _sa_res_exp
            _sa_bolt_raw = (
                (base_p_hit + _sa_avg_flat_l)
                * (float(_sa_row["ad_pct"]) / 100.0)
                * hit_chance
                * crit_mult
                * _sa_ele_more
                * (1.0 + (tst["inc_light"] + tst["inc_ele"] + tst["inc_attack"]) / 100.0)
            )
            _sa_bolt_dps_std = _sa_bolt_raw * _sa_boss_melee_hits_s * _sa_uptime * _sa_res_std
            _sa_bolt_dps_exp = _sa_bolt_raw * _sa_boss_melee_hits_s * _sa_uptime * _sa_res_exp
            _sa_bolt_dps = _sa_bolt_dps_exp

            # Uptime-weighted added Attack Lightning damage on ordinary boss Attacks (Worldcutter + Cyclone),
            # respecting Brutality II (0.50x ele), Pure Brutality (0.0x ele), Rakiata's Flow, and enemy Lightning Res!
            _sa_boss_inc_l = 1.0 + (inc_common + tst["inc_light"] + tst["inc_ele"] + asc_small["inc_ele"]) / 100.0
            _sa_boss_rage_m = 1.0 + M.effective_rage(float(exp_res.get("avg_rage", 0.0)), rage_eff) / 100.0
            _sa_wc_ad_s = (
                (
                    WC_FULL[wc_lv]["strike_pct"] * wc_stage_mult
                    + (8.0 * WC_FULL[wc_lv]["sand_pct"] * wc_stage_mult * wc_sand_cov_m if bp.use_sand_scour else 0.0)
                )
                / 100.0
                * _sa_wc_rate_s
            )
            _sa_wc_ele_m = (
                0.0
                if wc_no_ele_chaos
                else (wc_sup_no_combo * (1.50 if wc_has_combo_finisher else 1.0) * wc_ele_more * wc_cold_light_more)
            )
            _sa_cyc_ad_s = (CYC_FULL[cyc_lv]["cyc_pct"] / 100.0) * _sa_cyc_hits_s
            _sa_cyc_ele_m = 0.0 if cyc_no_ele_chaos else (cyc_ele_more_sup * cyc_cold_light_more * cyc_fire_light_more)
            _sa_atk_common = _sa_avg_flat_l * hit_chance * crit_mult * _sa_boss_inc_l * _sa_boss_rage_m * _sa_uptime
            _sa_atk_light_std_dps = _sa_atk_common * (
                _sa_wc_ad_s * _sa_wc_ele_m * _sa_wc_res_std + _sa_cyc_ad_s * _sa_cyc_ele_m * _sa_res_std
            )
            _sa_atk_light_exp_dps = _sa_atk_common * (
                _sa_wc_ad_s * _sa_wc_ele_m * _sa_wc_res_exp + _sa_cyc_ad_s * _sa_cyc_ele_m * _sa_res_exp
            )

            _std_before_sa = float(std_res["eff_dps_32m"])
            _exp_before_sa = float(exp_res["eff_dps_32m"])
            _sa_add_std = _sa_bolt_dps_std + _sa_atk_light_std_dps
            _sa_add_exp = _sa_bolt_dps_exp + _sa_atk_light_exp_dps
            std_res = {
                **std_res,
                "eff_dps_32m": round(_std_before_sa * (1.0 - _sa_cast_opp_frac) + _sa_add_std),
                "steady_state_dps": round(float(std_res["steady_state_dps"]) * (1.0 - _sa_cast_opp_frac) + _sa_add_std),
            }
            exp_res = {
                **exp_res,
                "eff_dps_32m": round(_exp_before_sa * (1.0 - _sa_cast_opp_frac) + _sa_add_exp),
                "steady_state_dps": round(float(exp_res["steady_state_dps"]) * (1.0 - _sa_cast_opp_frac) + _sa_add_exp),
            }
            _sa_net_boss_exp_delta = float(exp_res["eff_dps_32m"]) - _exp_before_sa

            # Clear cast-time opportunity cost vs clear Charged Bolts + added Attack Lightning on clear Attacks
            _sa_clr_cast_opp = _sa_cast_t / _sa_clr_cyc_s
            _sa_clr_bolt_dps = _sa_bolt_raw * min(10.0, float(clr_hits_s)) * _sa_clr_uptime
            _sa_clr_inc_l = (
                1.0 + (inc_clear_common + clr_ms_st["inc_light"] + clr_ms_st["inc_ele"] + asc_small["inc_ele"]) / 100.0
            )
            if _clear_skill_mode == "cyclone":
                _sa_atk_light_clr_dps = (
                    _sa_avg_flat_l
                    * (CYC_FULL[cyc_lv]["cyc_pct"] / 100.0)
                    * float(clr_hits_s)
                    * clr_more_unit
                    * _sa_cyc_ele_m
                    * hit_chance_clear
                    * crit_mult_clear
                    * _sa_clr_inc_l
                    * float(clr_rage_more)
                    * _sa_clr_uptime
                )
            elif _clear_skill_mode == "eviscerate" and _eviscerate_active:
                _sa_atk_light_clr_dps = (
                    _sa_avg_flat_l
                    * (float(_clear_skill_detail.get("ad_pct", 100.0)) / 100.0)
                    * float(_clear_skill_detail.get("flicker_rate_s", 1.0))
                    * hit_chance
                    * crit_mult
                    * _sa_clr_inc_l
                    * float(clr_rage_more)
                    * _sa_clr_uptime
                )
            _clr_before_sa = float(clear_dps)
            clear_dps = _clr_before_sa * (1.0 - _sa_clr_cast_opp) + _sa_clr_bolt_dps + _sa_atk_light_clr_dps
            pack_clear_dps = clear_dps * pack_clear_mult
            _sa_net_clear_dps_delta = float(clear_dps) - _clr_before_sa
        else:
            _sa_uptime = 0.0
            _sa_bolt_dps = 0.0
        _sa_net_positive = bool(_sa_uptime > 0.0 and (_sa_net_boss_exp_delta > 0.0 or _sa_net_clear_dps_delta > 0.0))
        _opt_skills["Shock and Awe"] = {
            "active": _sa_uptime > 0.0,
            "net_positive": _sa_net_positive,
            "level": _sa_lv,
            "cost": round(_sa_cost, 1),
            "cost_resource": "life" if has_blood_magic else "mana",
            "cast_time_s": round(_sa_cast_t, 3),
            "boss_cost_per_s": round(_sa_boss_cost_rate, 2),
            "clear_cost_per_s": round(_sa_clr_cost_rate, 2),
            "glory_req": 50,
            "weave_glory_per_s": round(_sa_glory_s, 2),
            "ramp_s": round(_sa_ramp_s, 2),
            "cast_time_opportunity_cost_pct": round(_sa_cast_opp_pen_pct, 2),
            "duration_s": round(_sa_dur_s, 2),
            "uptime": round(_sa_uptime, 3),
            "added_light_min": float(_sa_row["l_min"]),
            "added_light_max": float(_sa_row["l_max"]),
            "charged_bolts_conservative_dps": round(_sa_bolt_dps, 1),
            "added_light_attacks_boss_std_dps": round(_sa_atk_light_std_dps, 1),
            "added_light_attacks_boss_exp_dps": round(_sa_atk_light_exp_dps, 1),
            "added_light_attacks_clear_dps": round(_sa_atk_light_clr_dps, 1),
            "net_boss_exp_dps_delta": round(_sa_net_boss_exp_delta, 1),
            "net_clear_dps_delta": round(_sa_net_clear_dps_delta, 1),
        }
        if _sa_net_positive:
            dyn_flashy.append("Shock and Awe (Charged Bolts triggered on Melee Hit)")
            _flashy_pts += 1.6
            _vis_sources.append("shock_and_awe")
            _auto_sources.append("shock_and_awe")
    # Keep boss and clear sustain checks independent; update local `clear_sustain_ok` & `clr_cost_s` so `:11416` matches.
    if _opt_clear_cost_s > 0.0:
        clr_cost_s += _opt_clear_cost_s
        clear_sustain_ok = bool(clr_rec_s >= clr_cost_s - 1e-6)
        sustain_detail["clear_sustain_ok"] = clear_sustain_ok
        sustain_detail["clear_cost_s"] = round(clr_cost_s, 1)
        sustain_detail["clear_optional_skills_cost_s"] = round(_opt_clear_cost_s, 2)
        if not clear_sustain_ok:
            sustain_detail["sustain_ok"] = False
    if _opt_boss_cost_s > 0.0:
        sustain_detail["boss_optional_skills_cost_s"] = round(_opt_boss_cost_s, 2)
        _boss_opt_ok = bool(recovery_s >= (float(exp_res["cost_per_s"]) + _opt_boss_cost_s) - 1e-6)
        _prev_boss_ok = bool(sustain_detail.get("boss_sustain_ok", sustain_detail.get("sustain_ok", True)))
        sustain_detail["boss_sustain_ok"] = bool(_prev_boss_ok and _boss_opt_ok)
        if not _boss_opt_ok:
            sustain_detail["sustain_ok"] = False
    # Credit conservative Honourbound Wave of Justice DPS in scored bossing totals when active.
    if knight_has_honourbound and honourbound_wave_dps > 0.0:
        _hb_add = round(honourbound_wave_dps)
        std_res = {
            **std_res,
            "eff_dps_32m": round(float(std_res["eff_dps_32m"]) + _hb_add),
            "steady_state_dps": round(float(std_res["steady_state_dps"]) + _hb_add),
        }
        exp_res = {
            **exp_res,
            "eff_dps_32m": round(float(exp_res["eff_dps_32m"]) + _hb_add),
            "steady_state_dps": round(float(exp_res["steady_state_dps"]) + _hb_add),
        }
    dyn_flashy_score = round(min(10.0, _flashy_pts), 2)

    gear_summary_out = [
        {
            "slot": it.slot,
            "rarity": it.rarity,
            "name": it.name,
            "base": it.base_name,
            "ilvl": it.ilvl,
            "quality": it.quality,
            "lines": it.all_explicit_lines(),
            "augments": it.augments,
            "anoint_name": (
                eff_anoint_name
                if (it.slot == "Amulet1" and (amulet_anoint is not None or jewel_loadout is not None))
                else it.anoint_name
            ),
            "notes": it.notes,
            "local": it.computed_local,
        }
        for it in items
    ]
    if jewel_loadout is not None:
        for idx_j, jw in enumerate(jewels_seq, start=1):
            gear_summary_out.append(jewel_to_item_summary(jw, idx_j, geom))

    # Synchronize `ttk_s` with final post-modifier `eff_dps_32m` so `offense.*.ttk_s == bossing.exp_ttk_s` identically!
    _base_std_ns = float(no_shock_sensitivity_out.pop("_base_std_eff_dps_for_no_shock", 0.0) or 0.0)
    _base_exp_ns = float(no_shock_sensitivity_out.pop("_base_exp_eff_dps_for_no_shock", 0.0) or 0.0)
    if _base_std_ns > 0.0 and float(std_res["eff_dps_32m"]) != _base_std_ns:
        no_shock_sensitivity_out["std_eff_dps_32m_no_shock"] = round(
            float(no_shock_sensitivity_out["std_eff_dps_32m_no_shock"]) * (float(std_res["eff_dps_32m"]) / _base_std_ns)
        )
    if _base_exp_ns > 0.0 and float(exp_res["eff_dps_32m"]) != _base_exp_ns:
        no_shock_sensitivity_out["exp_eff_dps_32m_no_shock"] = round(
            float(no_shock_sensitivity_out["exp_eff_dps_32m_no_shock"]) * (float(exp_res["eff_dps_32m"]) / _base_exp_ns)
        )
    std_res = {**std_res, "ttk_s": round(32_000_000.0 / max(1.0, float(std_res["eff_dps_32m"])), 2)}
    exp_res = {**exp_res, "ttk_s": round(32_000_000.0 / max(1.0, float(exp_res["eff_dps_32m"])), 2)}
    _slot_used, _slot_max, _slot_socketed, _slot_free = count_blueprint_skill_gem_slots(bp, items, active_spirit_gems)
    _skill_gem_slots_out = {
        "used": _slot_used,
        "max": _slot_max,
        "socketed": _slot_socketed,
        "granted_free": _slot_free,
        "legal": bool(_slot_used <= _slot_max),
    }

    out_dict: dict[str, object] = {
        "key": bp.key,
        "short_name": bp.short_name,
        "title": bp.title,
        "tier": tier_norm,
        "char_lv": char_lv,
        "class_name": bp.class_name,
        "asc_name": bp.asc_name,
        "asc_id": bp.asc_id,
        "asc_start": bp.asc_start,
        "asc_nodes": bp.asc_nodes,
        "asc_choices": dyn_asc_choices,
        "root_node": root_node,
        "alloc_nodes": alloc_nodes,
        "disconnected_nodes": disc_list,
        "weapon_set_1_nodes": ws1_nodes,
        "weapon_set_2_nodes": ws2_nodes,
        "ws1_travel_allocs": ws1_travel_allocs,
        "alloc_jewel_sockets": alloc_js,
        "points_spent": len(alloc_nodes) + len(disc_list),
        "point_budget": point_budget,
        "travel_allocs": travel_allocs,
        "anoint_node": eff_anoint_nid,
        "anoint_name": eff_anoint_name,
        "archetype": bp.archetype,
        "weapon_mode": bp.weapon_mode,
        "giants_blood": bool(eff_giants_blood),
        "use_laviangas": bool(bp.use_laviangas),
        **(
            {
                "knight_standard": knight_standard,
                "knight_crusade_mode": knight_crusade_mode,
                "squire_skills": list(bp.squire_skills),
            }
            if is_knight
            else {}
        ),
        "armor_mode": bp.armor_mode,
        "karui_lesson": bp.karui_lesson,
        "chase_use_atalui": bool(bp.chase_use_atalui),
        "cc2_dist_m": bp.cc2_dist_m,
        "boss_all_ws2": bp.boss_all_ws2,
        "clear_cyclone_ws1": bp.clear_cyclone_ws1,
        "searched_supports": {
            "Worldcutter": list(bp.wc_supports) if bp.wc_supports is not None else None,
            "Sandblast": list(bp.sb_supports) if bp.sb_supports is not None else None,
            "Bloodied Blade": list(bp.bb_supports) if bp.bb_supports is not None else None,
            "Sand Scour": list(bp.ss_supports) if bp.ss_supports is not None else None,
            "War Banner": list(bp.wb_supports) if bp.wb_supports is not None else None,
            "Cyclone": list(bp.cyc_supports) if bp.cyc_supports is not None else None,
            "Infernal Cry": list(bp.icry_supports) if bp.icry_supports is not None else None,
            "Rending Dash": list(bp.rd_supports) if bp.rd_supports is not None else None,
            "Sniper's Mark": list(bp.smark_supports or ()),
            "Berserk": list(bp.berserk_supports),
            "Herald of Blood": ["Maim"] if bp.maim_on_herald else [],
            **({"Blink": list(bp.blink_supports)} if bp.blink_supports else {}),
            **({"Defiance Banner": list(bp.defiance_banner_supports)} if bp.defiance_banner_supports else {}),
            **({"Echoing Strikes": list(bp.echoing_strikes_supports)} if bp.echoing_strikes_supports else {}),
            **({"Shock and Awe": list(bp.shock_and_awe_supports)} if bp.shock_and_awe_supports else {}),
            **(
                {"Slicing Winds": list(bp.slicing_winds_supports or DEFAULT_SLICING_WINDS_SUPPORTS)}
                if (bp.use_slicing_winds or bp.slicing_winds_supports)
                else {}
            ),
            **(
                {"Eviscerate": list(bp.eviscerate_supports or DEFAULT_EVISCERATE_SUPPORTS)}
                if (_clear_skill_mode == "eviscerate" or bp.eviscerate_supports)
                else {}
            ),
            **(
                {"Infernal Step": list(bp.infernal_step_supports or DEFAULT_INFERNAL_STEP_SUPPORTS)}
                if (_clear_skill_mode == "infernal_step" or bp.infernal_step_supports)
                else {}
            ),
            **({"Seething Metal": list(bp.seething_supports)} if bp.seething_supports else {}),
            **({"Rain of Steel": list(bp.rain_of_steel_supports)} if bp.rain_of_steel_supports else {}),
            **({"Blade Plunge": list(bp.blade_plunge_supports)} if bp.blade_plunge_supports else {}),
            **({"Fangs of Agnar": list(bp.fangs_of_agnar_supports)} if bp.fangs_of_agnar_supports else {}),
            **({"Liberator's Chariot": list(bp.chariot_supports)} if bp.chariot_supports else {}),
            **(
                {"Engage": list(bp.engage_supports or ("Rapid Attacks II",))}
                if (bp.use_ws3_greentusk or bp.engage_supports)
                else {}
            ),
        },
        "defensive_style": bp.defensive_style,
        "formative_years": bp.formative_years,
        "gear_profile": bp.gear_profile,
        "spirit_preset": bp.spirit_preset,
        "heralds": bp.heralds,
        "active_spirit_gems": active_spirit_gems,
        "spirit": {
            "used": sp_used,
            "total": total_spirit,
            "use_precision1_on_berserk": use_precision1_on_berserk,
            "use_vitality": use_vitality,
            "use_vitality1": use_vitality1,
            "use_clarity1": use_clarity1,
            "use_cannibalism": use_cannibalism,
        },
        "boss_lockdown": bp.boss_lockdown,
        "flashy_effects": dyn_flashy,
        "flashy_score": dyn_flashy_score,
        "clear_skill_mode": _clear_skill_mode,
        "clear_skill_detail": _clear_skill_detail,
        "seething_metal": _seething_detail,
        "rain_of_steel": {
            "active": bool(_ros_supp_active or _rain_of_steel_clear_active),
            "supplemental": bool(_ros_supp_active),
            "boss_dps": round(_ros_supp_boss_dps),
            "clear_dps": round(_ros_supp_clear_dps),
            "boss_time_frac": round(_ros_boss_time_frac, 4),
            "clear_time_frac": round(_ros_clr_time_frac, 4),
        },
        "gladiators_prowess_active": _gladiators_prowess_active,
        "gladiators_prowess": _gp_detail,
        "ws3_greentusk": _ws3_greentusk_detail,
        "cradle_of_blood": _cradle_detail,
        "warband_summary": _warband_summary,
        "the_taming_detail": _taming_detail,
        "skill_gem_slots": _skill_gem_slots_out,
        "flashiness": {
            "has_herald": bool(
                ("herald_blood" in _vis_sources)
                or ("herald_thunder" in _vis_sources)
                or ("herald_ice" in _vis_sources)
                or ("herald_ash" in _vis_sources)
                or ("herald_of_the_royal_queen" in _vis_sources)
            ),
            "herald_count": sum(1 for g_sp in active_spirit_gems if g_sp.startswith("Herald of ")),
            "has_blink": bool(use_blink),
            "has_blasphemy": bool(use_blasphemy),
            "has_defiance_banner": bool(use_defiance_banner),
            "has_echoing_strikes": bool(
                bp.use_echoing_strikes and _opt_skills.get("Echoing Strikes", {}).get("active")
            ),
            "has_shock_and_awe": bool(
                bp.use_shock_and_awe and _opt_skills.get("Shock and Awe", {}).get("net_positive")
            ),
            "has_slicing_winds": bool(bp.use_slicing_winds and _opt_skills.get("Slicing Winds", {}).get("map_active")),
            "has_ancestral_cry": bool(bp.use_ancestral_cry and _opt_skills.get("Ancestral Cry", {}).get("active")),
            "has_eviscerate": bool(_eviscerate_active),
            "has_infernal_step": bool(_infernal_step_active),
            "has_blade_plunge": bool(_blade_plunge_active),
            "has_rain_of_steel": bool(_rain_of_steel_clear_active or _ros_supp_active),
            "has_fangs_of_agnar": bool(_fangs_of_agnar_active),
            "has_seething_metal": bool(_seething_active),
            "verified_visual_sources": sorted(set(_vis_sources)),
            "verified_auto_trigger_sources": sorted(set(_auto_sources)),
            "verified_other_fun_sources": sorted(set(_other_fun_sources)),
            "is_flashy": bool(len(set(_vis_sources)) > 0),
            "soft_preference_only": True,
        },
        **({"optional_skills": _opt_skills} if _opt_skills else {}),
        "attributes": {
            "str": tot_str,
            "dex": tot_dex,
            "int": tot_int,
            "req_str": req_str,
            "req_dex": req_dex,
            "req_int": req_int,
        },
        "offense": {
            "std": {**std_res, "ttk_s": round(32_000_000.0 / max(1.0, float(std_res["eff_dps_32m"])), 2)},
            "exp": {**exp_res, "ttk_s": round(32_000_000.0 / max(1.0, float(exp_res["eff_dps_32m"])), 2)},
            "clear_dps": round(clear_dps),
            "pack_clear_dps": round(pack_clear_dps),
            "eff_crit_pct": round(100.0 if is_inev else 100.0 * p_crit, 1),
            "raw_crit_pct": round(100.0 * p_crit, 1),
            "cdb_pct": round(cdb_base * 100.0, 1),
            "hit_chance_pct": round(hit_chance * 100.0, 2),
            "hit_chance_wb_pct": round(hit_chance_wb * 100.0, 2),
            "cyc_radius_m": cyc_radius_m,
            "clear_cyc_radius_m": clear_cyc_radius_m,
            "cyc_inc_aoe": round(cyc_inc_aoe, 1),
            "wc_lv": wc_lv,
            "wc_stage_mult": wc_stage_mult,
            "wc_stun_thresh_q": wc_stun_thresh_q,
            "ss_disks_per_cast": int(ss_disks_per_cast),
            "ss_stun_mult_q": ss_stun_mult_q,
            "cyc_lv": cyc_lv,
            "rd_lv": rd_lv_clr,
            "bloodied_blade_lv": bb_eff_lv if bp.use_bloodied_blade else None,
            "sand_scour_lv": ss_eff_lv if bp.use_sand_scour else None,
            "herald_of_blood_lv": hob_gem_lv if hob_active_buff else None,
            "sb_lv": sb_lv,
            "seething_lv": sm_lv,
            "smark_lv": 12,
            "max_rage": max_rage,
            "rage_eff_mult": round(rage_eff, 4),
            "rage_on_melee_hit": rage_on_hit_ws2,
            "cyc_rage_on_hit": (5.0 if has_rage3 else 0.0) + rage_on_hit_ws1,
            "sustain_type": sustain_type,
            "cost_per_s": exp_res["cost_per_s"],
            "recovery_s": round(recovery_s, 1),
            "berserk_drain_s": round(berserk_drain_s, 1),
            "life_recovery_s": round(life_recovery_s, 1),
            "sustain_detail": sustain_detail,
            "rageforged_hourglass_diag": rf2_hg_diag_out,
        },
        "bossing": {
            "std_eff_dps_32m": std_res["eff_dps_32m"],
            "exp_eff_dps_32m": exp_res["eff_dps_32m"],
            "exp_steady_state_dps": exp_res["steady_state_dps"],
            "exp_ttk_s": exp_res["ttk_s"],
            "wc_dps_exp": exp_res["wc_dps"],
            "wc_dps_share": exp_res["wc_dps_share"],
            "bleed_dps_exp": exp_res["bleed_dps"],
            "sustain_ok": bool(sustain_detail.get("sustain_ok", False)),
            "combo_ready_frac": exp_res["combo_ready_frac"],
            "wb_dur_s": round(wb_dur_s, 2),
            "wb_uptime_steady": round(wb_steady_out, 3),
            "hit_chance_pct": round(hit_chance * 100.0, 2),
            "hit_chance_wb_pct": round(hit_chance_wb * 100.0, 2),
            "herald_on_kill_procs": 0.0,
            "wc_aoe_radius_mult": wc_aoe_radius_mult,
            "wc_moving_boss_coverage_proxy": wc_moving_boss_coverage_proxy,
            "wc_concentrated_area_active": bool(wc_has_conc),
            "wc_channel_s": wc_channel_s,
            "wc_stun_thresh": wc_stun_thresh,
            "wc_light_stun_chance_pct": wc_light_stun_chance_pct,
            "wc_effective_landing_mult": wc_effective_landing_mult,
            "boss_shock_uptime": round(boss_shock_uptime_exp, 4),
            "boss_cyc_ele_frac": round(boss_cyc_ele_frac_exp, 4),
            "boss_cyclone_enhanced": boss_cyclone_enhanced,
            "boss_wc_sand_enhanced": boss_wc_sand_enhanced,
            "boss_p_sand_cold_opener": round(boss_p_sand_exp, 4),
            "boss_p_blood_cold_opener": round(boss_p_blood_exp, 4),
            "elemental_cyclone_source": ele_cyc_source,
            "bc_cost_per_cast": round(bc_cost_out, 2),
            "bc_ground_dur_s": round(bc_ground_dur_s, 2) if bp.use_blade_conduit else 0.0,
            "no_shock_sensitivity": no_shock_sensitivity_out,
        },
        "clearing": {
            "clear_dps": round(clear_dps),
            "clear_dps_unshocked": round(clear_dps_unshocked),
            "clear_dps_no_bc_1btn": round(clear_dps_no_bc_1btn),
            "clear_dps_bc_on_ground": round(clear_dps_bc_on_ground),
            "clear_dps_bc_moving": round(clear_dps_bc_moving),
            "bc_stationary_overlap_frac": round(bc_stationary_overlap_frac, 4),
            "bc_moving_overlap_frac": round(bc_moving_overlap_frac, 4),
            "elemental_cyclone_source": ele_cyc_source,
            "map_stance_mode": eff_map_stance,
            "map_charge_route": eff_map_charge_route,
            "map_cyclone_enhanced": map_cyclone_enhanced,
            "map_cyclone_enhancement_mode": map_cyclone_enhancement_mode,
            "qualifies_map_and_boss_enhancement": qualifies_map_and_boss_enhancement,
            "map_scenarios": map_scenarios_out,
            "clear_shock_mult": round(clr_shock_mult, 4),
            "clear_est_rare_hits": int(est_rare_hits_clr),
            "clear_bc_cast_t_s": round(clr_bc_cast_t, 3),
            "pure_spin_cyc_ms_pct": round(pure_spin_cyc_ms, 1),
            "clear_cyc_ms_with_bc_cast": round(clear_cyc_ms_with_bc_cast, 1),
            "clear_sustain_ok": clear_sustain_ok,
            "clear_cost_s": round(clr_cost_s, 1),
            "clear_rec_s": round(clr_rec_s, 1),
            "clear_life": round(clear_life),
            "pack_clear_dps": round(pack_clear_dps),
            "pack_clear_mult": round(pack_clear_mult, 4),
            "herald_of_blood_pop_pct": hob_blood_loss_pct if hob_active else 0.0,
            "herald_of_blood_blood_loss_frac": round(clr_blood_loss_frac, 4) if hob_active else 0.0,
            "herald_of_blood_clear_bonus_pct": round(hob_clear_bonus_frac * 100.0, 2),
            "herald_of_ash_clear_bonus_pct": round(hoa_clear_bonus_frac * 100.0, 2),
            "herald_clear_sensitivity": {
                "no_credit_clear_dps": round(clear_dps),
                "trigger_based_pack_clear_dps": round(pack_clear_dps),
                "hoa_active": bool(hoa_active),
                "hoa_note": (
                    "Herald of Ash (Herald_of_Ash.txt:51-64, act_str.lua:7296-7325) grants 0% Fire buff on non-Gemling "
                    "and requires >=20% enemy max-Life Overkill for a 1.2m unscalable Ignite DoT; conservative 0% credit."
                ),
            },
            "herald_of_blood_can_self_chain": False,
            "clear_cyc_inc_aoe_sustained": round(cyc_inc_aoe, 1),
            "clear_cyc_inc_aoe_on_kill_bonus": round(clr_killed_aoe_add, 1),
            "sustained_cyc_radius_mult": sustained_cyc_radius_mult,
            "on_kill_cyc_radius_mult": on_kill_cyc_radius_mult,
            "clear_cyc_radius_m_sustained_proxy": clear_cyc_radius_m_sustained_proxy,
            "clear_cyc_radius_m": clear_cyc_radius_m,
            "clear_cyc_radius_note": (
                "GGPK act_str.lua:23750-23775 omits base radius on Cyclone statSet[1] (main spin; Sand Disk=0.9m, Blood Wave=2.5m; "
                "normal 20Q=0% AoE, alt-quality AoE is Gemling-only). `sustained_cyc_radius_mult` is exact relative radius; "
                "`clear_cyc_radius_m*` uses an explicitly labeled historic 2.2m reference proxy."
            ),
            "clear_cyc_reach_proxy": clear_cyc_reach_proxy,
            "clear_cyc_ms_pct": round(clear_cyc_ms, 1),
            "adrenaline_rush_uptime": round(killed_recently_clear_uptime, 4),
        },
        "manual_actions": manual_actions_out,
        "defenses": {
            "life": round(max_life),
            "es": round(max_es),
            "armour": round(armour),
            "evasion": round(eff_ev),
            "combat_evasion": round(combat_ev),
            "deflection_rating": round(def_sum.deflection_rating),
            "evade_chance_pct": round(def_sum.evade_chance * 100.0, 1),
            "combat_evade_chance_pct": round(combat_evade_chance * 100.0, 1),
            "deflect_chance_pct": round(def_sum.deflect_chance * 100.0, 1),
            "deflect_effect_pct": round(deflect_eff_pct, 1),
            "phys_taken_as_fire_pct": round(ptaf_pct_val, 1),
            "phys_dr_pct": round(pdr_pct_val, 1),
            "armour_applies_to_ele_pct": def_sum.armour_applies_to_ele_pct,
            "faster_es_recharge_start_pct": def_sum.faster_es_recharge_start_pct,
            "rakiata_ev_to_deflect_pct": camp_rakiata_ev_defl,
            "rakiata_es_recharge_pct": camp_rakiata_es_rech,
            "self_blind_active": self_blind_active,
            "static_phys_mh": round(static_phys_mh),
            "static_ele_mh": round(static_ele_mh),
            "static_fire_mh": round(def_sum.fire_max_hit),
            "static_cold_mh": round(def_sum.cold_max_hit),
            "static_light_mh": round(def_sum.light_max_hit),
            "static_chaos_mh": round(static_chaos_mh),
            "pinnacle_pen_phys_mh": round(pinnacle_pen_phys_mh),
            "pinnacle_pen_ele_mh": round(pinnacle_pen_ele_mh),
            "pinnacle_pen_chaos_mh": round(pinnacle_pen_chaos_mh),
            "pob_total_ehp_est": round(pob_total_ehp_est, 2),
            "ehp_norm": round(ehp_norm),
            "res": f"{net_fire:.0f}/{net_cold:.0f}/{net_light:.0f}/{net_chaos:.0f}",
            "raw_res": {
                "fire": round(raw_fire, 1),
                "cold": round(raw_cold, 1),
                "light": round(raw_light, 1),
                "chaos": round(raw_chaos, 1),
            },
            "stress_diagnostics": stress_diag,
        },
        "mobility": {
            "walk_ms_pct": round(walk_ms, 1),
            "cyclone_ms_pct": round(cyc_ms, 1),
            "clear_walk_ms_pct": round(clear_walk_ms, 1),
            "clear_cyclone_ms_pct": round(clear_cyc_ms, 1),
        },
        "travel_skill": {
            "rd_cd_s": round(_rd_eff_cd_s, 3),
            "rd_distance_m": 9.0,
        },
        "combat_defenses": {
            "combat_ehp_est": round(combat_ehp_est, 2),
            "restraint_stagger_pct": round(restraint_stagger_pct, 2),
            "oathsworn_shrine_ms_pct": round(oathsworn_shrine_ms_pct, 2),
            "guard_pool": round(guard_pool, 1),
            "karui_mana_flask_guard": round(karui_mana_flask_guard, 1),
            "kalguuran_guard": round(kalguuran_guard, 1),
            "righteous_bastion_guard": round(righteous_bastion_guard, 1),
            "abundance_overflow_life": round(abundance_overflow_life, 1),
            "abundance_max_overflow_cap": round(abundance_max_overflow_cap, 1),
            "bait_and_switch_active": bool(eff_bait_and_switch),
            "bait_and_switch_deflect_uptime_pct": bs_deflect_uptime_pct,
            "bait_and_switch_frenzy_per_s": bs_frenzy_per_s,
            "block_chance_pct": round(block_chance_pct, 1),
            "dread_banner_active": bool(use_dread_banner),
            "dread_banner_uptime": round(dread_banner_uptime, 3),
            "defiance_banner_active": bool(use_defiance_banner),
            "defiance_banner_uptime": round(defiance_banner_uptime, 3),
            "defiance_banner_ms_bonus_pct": round(defiance_banner_ms_bonus_pct, 1),
            "combat_fire_res_pct": round(_combat_fire_res, 2),
            "combat_cold_res_pct": round(_combat_cold_res, 2),
            "combat_light_res_pct": round(_combat_light_res, 2),
            "wind_dancer_active": bool(use_wind_dancer),
            "wind_dancer_avg_stages": round(wd_avg_stages, 3),
            "knight_karui_ar_bonus": round(knight_karui_ar_bonus, 1),
            "knight_maraketh_ev_bonus": round(knight_maraketh_ev_bonus, 1),
            "knight_vaal_recoup_pct": round(knight_vaal_recoup_pct, 1),
        },
        "duelist_mechanics": {
            "ws1_mastery": ws1_mastery,
            "ws2_mastery": ws2_mastery,
            "icry_max_emp_charges": icry_max_emp_charges_out,
            "ruin_extra_empowered_attacks": 1 if boss_icry_has_ruin_out else 0,
            "ruin_melee_splash": bool(clear_has_ruin),
            "ruin_glory_on_kill": 1 if clear_has_ruin else 0,
            "cyc_dw_as_mult": cyc_dw_as_mult,
            "cyc_dw_hit_mult": cyc_dw_hit_mult,
            "squire_auto_warcry_mark": bool(squire_auto_icry or squire_auto_smark),
            "squire_automated_skills": sorted(squire_skills_set),
            "squire_icry_casts_48cyc": int(mc_exp.get("squire_icry_casts", 0)),
            "squire_smark_casts_48cyc": int(mc_exp.get("squire_smark_casts", 0)),
            "squire_conservative_dps": squire_conservative_dps,
            "squire_note": (
                f"Esteemed Mentor (52006) Summon Squire: 0 Spirit; socketed skills ({', '.join(sorted(squire_skills_set)) or 'none'}) "
                f"are removed from player cast time/cost (`Summon_Squire.txt:44-69`); "
                f"conservative {squire_dps_frac * 100.0:.2f}% player steady DPS companion estimate."
                if knight_has_squire
                else ""
            ),
        },
        **(
            {
                "knight_summary": {
                    "standard": knight_standard,
                    "crusade_mode": knight_crusade_mode,
                    "banner_uptime": round(knight_banner_uptime, 3),
                    "chariot_uptime": round(chariot_uptime, 3),
                    "glory_passive_s": round(knight_glory_passive_s, 2),
                    "honourbound_strips_rage": bool(knight_has_honourbound),
                    "honourbound_valour_avg": round(honourbound_valour_avg, 2),
                    "honourbound_uptime": round(honourbound_uptime, 3),
                    "honourbound_ar_ev_more_pct": round(honourbound_valour_avg, 1),
                    "honourbound_wave_conservative_dps": round(honourbound_wave_dps, 1),
                    "has_oathsworn": bool(is_knight and ("14460" in asc_set_init)),
                    "has_squire": bool(knight_has_squire),
                    "has_bastion": bool(knight_has_bastion),
                }
            }
            if is_knight
            else {}
        ),
        "conditional_uptimes": conditional_uptimes,
        "gear_summary": gear_summary_out,
    }
    if has_jewel_engine_inputs:
        out_dict["jewel_summary"] = {
            "tier": tier_norm,
            "jewels": [serialize_jewel(jw) for jw in jewels_seq],
            "disconnected_nodes": disc_list,
            "total_price_div": jewel_validation.total_price_div if jewel_validation is not None else 0.0,
            "per_jewel_prices": list(jewel_validation.per_jewel_prices) if jewel_validation is not None else [],
            "price_cap_enforced": bool(enforce_price_cap),
            "roll_policy_enforced": bool(check_roll_pol),
            "roll_policy_errors": roll_policy_errors,
            "active_keystones": sorted(active_keystones),
            "megalomaniac_granted": megalomaniac_granted,
            "megalomaniac_duplicates": megalomaniac_duplicates,
            "time_lost_evals": time_lost_evals,
            "against_the_darkness_evals": atd_evals,
            "flesh_crucible_multipliers": {
                "damage": round(fc_dmg_m, 4),
                "defences": round(fc_def_m, 4),
                "life": round(fc_life_m, 4),
                "mana": round(fc_mana_m, 4),
                "ms": round(fc_ms_m, 4),
                "spirit": round(fc_spirit_m, 4),
            },
        }
    return out_dict


def main() -> None:
    bp = get_v3_blueprints()[0]
    out: dict[str, dict[str, dict]] = {bp.key: {}}
    late = simulate_v3_build_tier(bp, "late")
    chase = simulate_v3_build_tier(bp, "chase", fixed_jewel_sockets=late["alloc_jewel_sockets"])
    out[bp.key]["late"] = late
    out[bp.key]["chase"] = chase
    _P.MAA_V3_BASELINE_JSON.write_text(json.dumps(out, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
