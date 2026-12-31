"""
PoE2 1.0 Passive-Tree Jewel Geometry, Family Models, Effect Evaluators, and Price-Tier Gating.

Single shared core engine for all SebBuildPOE2 optimizers covering:
1. Exact PoE2 1.0 `(x, y)` passive-tree Euclidean geometry (`JEWEL_DISTANCE_MULTIPLIER_1_0 = 0.84`)
   from `data/reference/tree-1.0.0.json` without relying on GGG's lossy `keystonesInRadius` field,
   while enforcing `unlockConstraint` exclusions by default.
2. All 8 PoE2 1.0 Unique & Time-Lost jewel families plus Standard Rare Jewels:
   - `FromNothingJewel` (drops Corrupted)
   - `ControlledMetamorphosisJewel`
   - `TimeLostJewel` (Emerald, Ruby, Sapphire, Diamond; Small / Greater / Grand with -25% small
     penalty; every grant validated against committed PoE2DB 1.0 JSON mod pools)
   - `PrismOfBeliefJewel` (drops Corrupted)
   - `FleshCrucibleJewel` (drops Corrupted)
   - `MegalomaniacJewel` (drops Corrupted; anointable notables resolved by canonical node ID)
   - `AgainstTheDarknessJewel` (21 active 1.0 mods, +6..8 Spirit)
   - `HeartOfTheWellJewel` (35 prefixes, 38 suffixes; complete 2P + 2S split)
   - `StandardRareJewel`
3. Deterministic PoE2 1.0 market-price tier gating (`early`, `mid`, `late`, `chase`) with
   canonicalized keystone/notable lookup and structured, crash-free loadout validation.
"""

from __future__ import annotations

import copy
import json
import math
import re
import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import MappingProxyType
from typing import Any, ClassVar, Literal

from sebbuild_poe2.core import paths as _P

# ---------------------------------------------------------------------------
# PoE2 1.0 Geometry Constants
# ---------------------------------------------------------------------------

# PoE2 1.0 applies a 30% jewel radius reduction relative to the 1.20x tree coordinate scale:
# 1.20 * 0.70 = 0.84 (verified against GGG's `keystonesInRadius` at Medium 966.0 and PoB2 1.0).
JEWEL_DISTANCE_MULTIPLIER_1_0: float = 0.84

CIRCLE_BASE_RADII: dict[str, tuple[float, float]] = {
    "small": (0.0, 1000.0),
    "medium": (0.0, 1150.0),
    "large": (0.0, 1300.0),
    "very_large": (0.0, 1500.0),
}

CIRCLE_EFFECTIVE_RADII: dict[str, tuple[float, float]] = {
    name: (inner * JEWEL_DISTANCE_MULTIPLIER_1_0, outer * JEWEL_DISTANCE_MULTIPLIER_1_0)
    for name, (inner, outer) in CIRCLE_BASE_RADII.items()
}

# Disciple of Varashta `Baryanic Leylines` +40% non-unique Time-Lost radius upgrade
# (verified against PathOfBuilding-PoE2 `dev` `src/Modules/Data.lua:709-723`).
BARYANIC_LEYLINES_TIME_LOST_BASE_RADII: dict[str, tuple[float, float]] = {
    "small": (0.0, 1400.0),
    "medium": (0.0, 1610.0),
    "large": (0.0, 1820.0),
    "very_large": (0.0, 2100.0),
}

BARYANIC_LEYLINES_TIME_LOST_EFFECTIVE_RADII: dict[str, tuple[float, float]] = {
    name: (inner * JEWEL_DISTANCE_MULTIPLIER_1_0, outer * JEWEL_DISTANCE_MULTIPLIER_1_0)
    for name, (inner, outer) in BARYANIC_LEYLINES_TIME_LOST_BASE_RADII.items()
}

# Verified directly from PathOfBuilding-PoE2 `src/Modules/Data.lua` (`data.jewelRadii["0_1"]`, lines 689-696).
# Note: GGG's `very_large` ring intentionally steps +250 from `large` ((1400, 1700) -> (1650, 1950)),
# then +150 to `massive` (1800, 2100).
CONTROLLED_METAMORPHOSIS_BASE_RINGS: dict[str, tuple[float, float]] = {
    "very_small": (650.0, 950.0),
    "small": (800.0, 1100.0),
    "medium_small": (950.0, 1250.0),
    "medium": (1100.0, 1400.0),
    "medium_large": (1250.0, 1550.0),
    "large": (1400.0, 1700.0),
    "very_large": (1650.0, 1950.0),
    "massive": (1800.0, 2100.0),
}

CONTROLLED_METAMORPHOSIS_EFFECTIVE_RINGS: dict[str, tuple[float, float]] = {
    name: (inner * JEWEL_DISTANCE_MULTIPLIER_1_0, outer * JEWEL_DISTANCE_MULTIPLIER_1_0)
    for name, (inner, outer) in CONTROLLED_METAMORPHOSIS_BASE_RINGS.items()
}

# Ascendancy jewel socket in `tree-1.0.0.json` (17788 = Witch3 Crystalline Phylactery).
# Excluding `ascendancyId` yields the exact 66 regular jewel sockets in `tree-1.0.0.json`.
ASCENDANCY_SOCKET_IDS: frozenset[str] = frozenset({"17788"})

# Exact 5 Sinister Jewel Sockets in `tree-1.0.0.json` ordered by official slot ID (`voices_jewel_slot1..5`).
SINISTER_JEWEL_SOCKET_ORDER: tuple[str, ...] = ("62152", "26178", "23960", "39087", "3367")
SINISTER_JEWEL_SOCKET_IDS: frozenset[str] = frozenset(SINISTER_JEWEL_SOCKET_ORDER)
# Additional anointable Delirium Sinister Jewel Socket (`DeliriumAnoint_ZarokhsGift_`, PoB2 `TreeData/1_0/tree.lua`).
ZAROKHS_GIFT_SOCKET_ID: str = "11184"
ALL_SINISTER_JEWEL_SOCKET_IDS: frozenset[str] = SINISTER_JEWEL_SOCKET_IDS | frozenset({ZAROKHS_GIFT_SOCKET_ID})

# ---------------------------------------------------------------------------
# PoE2 1.0 Jewel Family Constants & Verbatim Modifier Pools
# ---------------------------------------------------------------------------

TIME_LOST_BASE_TYPES: frozenset[str] = frozenset({"Emerald", "Ruby", "Sapphire", "Diamond"})
STANDARD_RARE_BASE_TYPES: frozenset[str] = frozenset({"Emerald", "Ruby", "Sapphire"})
TIME_LOST_RADIUS_TIERS: frozenset[str] = frozenset({"small", "medium", "large"})
GRAND_TIME_LOST_SMALL_EFFECT_PENALTY_PCT: float = -25.0
TIME_LOST_EFFECT_ROLL_RANGE: tuple[float, float] = (16.0, 24.0)

CONTROLLED_METAMORPHOSIS_ELE_RES_RANGE: tuple[float, float] = (-20.0, -5.0)
PRISM_OF_BELIEF_LEVEL_RANGE: tuple[int, int] = (1, 3)

# Priority-1 PoE2 1.0 verified in `data/poe2db_1.0/Jewels.txt`, `Ruby.txt`, `Emerald.txt`, `Sapphire.txt`,
# and PoB2 `src/Data/Uniques/jewel.lua:45-64` (note: Ruby=Life, Emerald=Spirit, Sapphire=All Ele Res).
GRAND_SPECTRUM_LIMIT: int = 3
GRAND_SPECTRUM_VARIANT_STATS: dict[str, tuple[str, float]] = {
    "ruby": ("inc_life", 2.0),
    "emerald": ("inc_spirit", 2.0),
    "sapphire": ("all_ele_res", 6.0),
}
# Priority-1 PoE2 1.0.0 rework verified in `data/poe2db_1.0/The_Adorned.txt:357-363` and `uniques_1.0.json`.
THE_ADORNED_EFFECT_RANGE: tuple[float, float] = (13.0, 127.0)
THE_ADORNED_RARE_EFFECT_RANGE: tuple[float, float] = (3.0, 29.0)
THE_ADORNED_CULTIVATED_PENALTY_RANGE: tuple[float, float] = (-30.0, 30.0)
# Exact 9 cultivated penalty/bonus mods from `uniques_1.0.json["uniques"]["The Adorned"]["cultivated_pool"]`:
# key -> (canonical_stat_key, sign_multiplier, positive_template, negative_template)
THE_ADORNED_CULTIVATED_PENALTIES: dict[str, tuple[str, float, str, str]] = {
    "reduced_global_phys_dmg": (
        "inc_phys",
        -1.0,
        "{v}% reduced Global Physical Damage",
        "{av}% increased Global Physical Damage",
    ),
    "reduced_fire_dmg": ("inc_fire", -1.0, "{v}% reduced Fire Damage", "{av}% increased Fire Damage"),
    "reduced_cold_dmg": ("inc_cold", -1.0, "{v}% reduced Cold Damage", "{av}% increased Cold Damage"),
    "reduced_lightning_dmg": ("inc_light", -1.0, "{v}% reduced Lightning Damage", "{av}% increased Lightning Damage"),
    "reduced_chaos_dmg": ("inc_chaos", -1.0, "{v}% reduced Chaos Damage", "{av}% increased Chaos Damage"),
    "reduced_armour": ("inc_armour", -1.0, "{v}% reduced Armour", "{av}% increased Armour"),
    "reduced_evasion": ("inc_evasion", -1.0, "{v}% reduced Evasion Rating", "{av}% increased Evasion Rating"),
    "flat_max_es": ("global_flat_es", 1.0, "+{v} to maximum Energy Shield", "-{av} to maximum Energy Shield"),
    "reduced_minion_dmg": (
        "minion_inc_dmg",
        -1.0,
        "Minions deal {v}% reduced Damage",
        "Minions deal {av}% increased Damage",
    ),
}

# Priority-1 PoE2 1.0.1 Timeless (`Historic`), `Voices`, `Split Personality`, and `Pale Sovereign's Demand` constants
# verified directly from `data/poe2db_1.0/uniques_1.0.json` and `data/reference/tree-1.0.0.json`.
HISTORIC_LIMIT_GROUP: str = "Historic"

HEROIC_TRAGEDY_SEED_RANGE: tuple[int, int] = (100, 8000)
HEROIC_TRAGEDY_LEADERS: dict[str, str] = {
    "Vorana": "Black Scythe Training",
    "Medved": "Circular Teachings",
    "Olroth": "Knightly Tenets",
}
HEROIC_TRAGEDY_LEADER_EFFECTS: dict[str, tuple[str, ...]] = {
    "Vorana": (
        "Gain no inherent bonus from Strength",
        "1% increased Energy Shield per 2 Strength",
    ),
    "Medved": (
        "Gain no inherent bonus from Dexterity",
        "1% increased Armour per 2 Dexterity",
    ),
    "Olroth": (
        "Gain no inherent bonus from Intelligence",
        "1% increased Evasion Rating per 2 Intelligence",
    ),
}

UNDYING_HATE_SEED_RANGE: tuple[int, int] = (79, 30977)
UNDYING_HATE_MAX_DESECRATIONS: int = 4
UNDYING_HATE_LEADERS: dict[str, str] = {
    "Amanamu": "Sacrifice of Flesh",
    "Kulemak": "Sacrifice of Loyalty",
    "Kurgal": "Sacrifice of Mind",
    "Tecrod": "Sacrifice of Blood",
    "Ulaman": "Sacrifice of Sight",
}
UNDYING_HATE_LEADER_EFFECTS: dict[str, tuple[str, ...]] = {
    "Amanamu": (
        "When taking damage from Hits, 20% of Life Loss is prevented, then 150% of Life Loss prevented this way is Lost over 4 seconds",
    ),
    "Kulemak": (
        "You deal 1% more Damage per 2 total Power of your Undead Minions",
        "Undead Minions have 25% less maximum Life",
    ),
    "Kurgal": (
        "Mana Recovery from Regeneration Overflows maximum Mana",
        "50% less Mana Regeneration Rate",
    ),
    "Tecrod": (
        "Regenerate 1 Life per second per 16 Life spent in the past 4 seconds",
        "20% more Life Cost of Skills",
    ),
    "Ulaman": (
        "Projectiles do one of the following at random: Fork an additional time, Chain an additional time, Chain from Terrain an additional time, or Cannot collide with targets",
    ),
}

VOICES_SOCKET_VARIANTS: frozenset[int] = frozenset({2, 3, 4})

# Exact 6 starting-hub node IDs from `data/reference/tree-1.0.0.json` (`classStartIndex`).
SPLIT_PERSONALITY_CLASS_ROOTS: dict[str, str] = {
    "Warrior": "47175",
    "Ranger": "50459",
    "Sorceress": "54447",
    "Mercenary": "50986",
    "Templar": "61525",
    "Shadow": "44683",
}


@dataclass(frozen=True)
class UndyingHateDesecratedModSpec:
    """Single PoE2 1.0.1 Undying Hate desecrated modifier spec (18-mod pool in `uniques_1.0.json`)."""

    key: str
    target: Literal["attribute", "small"]
    stat_key: str
    min_val: float
    max_val: float
    description: str


# Exact 18 desecrated modifiers verified verbatim from `data/poe2db_1.0/uniques_1.0.json`.
UNDYING_HATE_DESECRATED_MODS: Mapping[str, UndyingHateDesecratedModSpec] = MappingProxyType(
    {
        "attr_all_attributes": UndyingHateDesecratedModSpec(
            "attr_all_attributes",
            "attribute",
            "all_attributes",
            2.0,
            3.0,
            "Conquered Attribute Passive Skills also grant +(2-3) to all Attributes",
        ),
        "attr_dexterity": UndyingHateDesecratedModSpec(
            "attr_dexterity",
            "attribute",
            "dex",
            4.0,
            8.0,
            "Conquered Attribute Passive Skills also grant +(4-8) to Dexterity",
        ),
        "attr_intelligence": UndyingHateDesecratedModSpec(
            "attr_intelligence",
            "attribute",
            "int",
            4.0,
            8.0,
            "Conquered Attribute Passive Skills also grant +(4-8) to Intelligence",
        ),
        "attr_strength": UndyingHateDesecratedModSpec(
            "attr_strength",
            "attribute",
            "str",
            4.0,
            8.0,
            "Conquered Attribute Passive Skills also grant +(4-8) to Strength",
        ),
        "attr_tribute": UndyingHateDesecratedModSpec(
            "attr_tribute",
            "attribute",
            "tribute",
            2.0,
            5.0,
            "Conquered Attribute Passive Skills also grant +(2-5) to Tribute",
        ),
        "small_armour": UndyingHateDesecratedModSpec(
            "small_armour",
            "small",
            "inc_armour",
            2.0,
            4.0,
            "Conquered Small Passive Skills also grant (2-4)% increased Armour",
        ),
        "small_attack_damage": UndyingHateDesecratedModSpec(
            "small_attack_damage",
            "small",
            "inc_attack",
            3.0,
            5.0,
            "Conquered Small Passive Skills also grant (3-5)% increased Attack damage",
        ),
        "small_chaos_damage": UndyingHateDesecratedModSpec(
            "small_chaos_damage",
            "small",
            "inc_chaos",
            3.0,
            5.0,
            "Conquered Small Passive Skills also grant (3-5)% increased Chaos damage",
        ),
        "small_ele_ailment_threshold": UndyingHateDesecratedModSpec(
            "small_ele_ailment_threshold",
            "small",
            "ele_ailment_threshold_inc",
            3.0,
            6.0,
            "Conquered Small Passive Skills also grant (3-6)% increased Elemental Ailment Threshold",
        ),
        "small_elemental_damage": UndyingHateDesecratedModSpec(
            "small_elemental_damage",
            "small",
            "inc_ele",
            3.0,
            5.0,
            "Conquered Small Passive Skills also grant (3-5)% increased Elemental Damage",
        ),
        "small_energy_shield": UndyingHateDesecratedModSpec(
            "small_energy_shield",
            "small",
            "inc_es",
            2.0,
            4.0,
            "Conquered Small Passive Skills also grant (2-4)% increased Energy Shield",
        ),
        "small_evasion": UndyingHateDesecratedModSpec(
            "small_evasion",
            "small",
            "inc_evasion",
            2.0,
            4.0,
            "Conquered Small Passive Skills also grant (2-4)% increased Evasion Rating",
        ),
        "small_life_regen_rate": UndyingHateDesecratedModSpec(
            "small_life_regen_rate",
            "small",
            "life_regen_rate_inc",
            2.0,
            3.0,
            "Conquered Small Passive Skills also grant (2-3)% increased Life Regeneration rate",
        ),
        "small_mana_regen_rate": UndyingHateDesecratedModSpec(
            "small_mana_regen_rate",
            "small",
            "mana_regen_pct",
            2.0,
            3.0,
            "Conquered Small Passive Skills also grant (2-3)% increased Mana Regeneration rate",
        ),
        "small_minion_damage": UndyingHateDesecratedModSpec(
            "small_minion_damage",
            "small",
            "minion_inc_dmg",
            3.0,
            5.0,
            "Conquered Small Passive Skills also grant Minions deal (3-5)% increased damage",
        ),
        "small_physical_damage": UndyingHateDesecratedModSpec(
            "small_physical_damage",
            "small",
            "inc_phys",
            3.0,
            5.0,
            "Conquered Small Passive Skills also grant (3-5)% increased Physical damage",
        ),
        "small_spell_damage": UndyingHateDesecratedModSpec(
            "small_spell_damage",
            "small",
            "inc_spell",
            3.0,
            5.0,
            "Conquered Small Passive Skills also grant (3-5)% increased Spell damage",
        ),
        "small_stun_threshold": UndyingHateDesecratedModSpec(
            "small_stun_threshold",
            "small",
            "stun_threshold_inc",
            3.0,
            6.0,
            "Conquered Small Passive Skills also grant (3-6)% increased Stun Threshold",
        ),
    }
)


@dataclass(frozen=True)
class PaleSovereignAffinitySpec:
    """Single PoE2 1.0.1 Pale Sovereign's Demand Affinity modifier definition (97 total in `uniques_1.0.json`)."""

    name: str
    tier: Literal["lesser", "moderate", "greater"]
    tag: str
    bonuses: tuple[str, ...]


_PALE_SOVEREIGN_AFFINITIES_CACHE: Mapping[str, PaleSovereignAffinitySpec] | None = None


def load_pale_sovereign_affinities(
    uniques_path: Path | None = None,
) -> Mapping[str, PaleSovereignAffinitySpec]:
    """Load and cache all 97 `affinities_ggpk` entries for `Pale Sovereign's Demand` from `uniques_1.0.json`."""
    global _PALE_SOVEREIGN_AFFINITIES_CACHE
    path = uniques_path if uniques_path is not None else (_P.POE2DB_DIR / "uniques_1.0.json")
    if uniques_path is None and _PALE_SOVEREIGN_AFFINITIES_CACHE is not None:
        return _PALE_SOVEREIGN_AFFINITIES_CACHE
    raw = json.loads(path.read_text(encoding="utf-8"))
    psd = raw["uniques"]["Pale Sovereign's Demand"]
    affs_raw = psd["affinities_ggpk"]
    out: dict[str, PaleSovereignAffinitySpec] = {}
    for k, v in affs_raw.items():
        name = str(v.get("name", k)).strip().lower()
        tier = str(v["tier"]).strip().lower()
        tag = str(v["tag"]).strip().lower()
        bonuses = tuple(str(b).strip() for b in v.get("bonuses", ()) if str(b).strip())
        out[name] = PaleSovereignAffinitySpec(
            name=name,
            tier=tier,  # type: ignore[arg-type]
            tag=tag,
            bonuses=bonuses,
        )
    frozen = MappingProxyType(out)
    if uniques_path is None:
        _PALE_SOVEREIGN_AFFINITIES_CACHE = frozen
    return frozen


FLESH_CRUCIBLE_PENALTIES: dict[str, tuple[float, float]] = {
    "less_damage": (10.0, 20.0),
    "less_defences": (10.0, 20.0),
    "less_life": (10.0, 20.0),
    "less_mana": (10.0, 20.0),
    "less_ms": (10.0, 20.0),
    "less_spirit": (10.0, 20.0),
}

# Built-in universal keystone -> dump-stat synergies for Flesh Crucible arbitrage pricing
KEYSTONE_UNIVERSAL_DUMP_STATS: dict[str, frozenset[str]] = {
    "Blood Magic": frozenset({"less_mana"}),
    "Chaos Inoculation": frozenset({"less_life"}),
    "Embrace the Night": frozenset({"less_spirit"}),
}

# 11 Vaal Orb Corrupted Jewel Enchantments (verified verbatim in PoE2DB 1.0)
CORRUPTED_JEWEL_IMPLICITS: dict[str, tuple[float, float]] = {
    "strength": (4.0, 6.0),
    "dexterity": (4.0, 6.0),
    "intelligence": (4.0, 6.0),
    "fire_res": (5.0, 10.0),
    "cold_res": (5.0, 10.0),
    "lightning_res": (5.0, 10.0),
    "chaos_res": (3.0, 7.0),
    "immune_maim": (1.0, 1.0),
    "cannot_be_hindered": (1.0, 1.0),
    "corrupted_blood_immunity": (1.0, 1.0),
    "cannot_be_blinded": (1.0, 1.0),
}


@dataclass(frozen=True)
class TimeLostModSpec:
    """Normalized PoE2DB 1.0 Time-Lost grant modifier parsed from `data/poe2db_1.0/mods_json/`."""

    name: str
    affix_type: Literal["prefix", "suffix"]
    mod_family: str
    target: Literal["small", "notable"]
    min_val: float
    max_val: float
    description: str
    is_desecrated: bool
    canonical_stat_key: str
    allowed_stat_tokens: frozenset[str]


@dataclass(frozen=True)
class AgainstTheDarknessModSpec:
    """Single active PoE2 1.0 modifier specification from Against the Darkness (21-mod pool)."""

    key: str
    target: Literal["small", "notable"]
    stat_key: str
    min_val: float
    max_val: float
    description: str
    market_tier: Literal["bis", "high", "mid", "low"]


# Exact 21 active PoE2 1.0 modifiers from data/poe2db_1.0/Against_the_Darkness.txt
# (Excludes 0.2.0 legacy 1% inc Life/Mana, internal base-radius stat, and unused unallocated overrides.)
AGAINST_THE_DARKNESS_MODS: dict[str, AgainstTheDarknessModSpec] = {
    # Small Passive Skills in Radius (9 active mods)
    "small_chaos_res": AgainstTheDarknessModSpec(
        "small_chaos_res",
        "small",
        "chaos_res",
        2.0,
        3.0,
        "Small Passive Skills in Radius also grant +(2-3)% to Chaos Resistance",
        "mid",
    ),
    "small_cold_res": AgainstTheDarknessModSpec(
        "small_cold_res",
        "small",
        "cold_res",
        2.0,
        4.0,
        "Small Passive Skills in Radius also grant +(2-4)% to Cold Resistance",
        "mid",
    ),
    "small_fire_res": AgainstTheDarknessModSpec(
        "small_fire_res",
        "small",
        "fire_res",
        2.0,
        4.0,
        "Small Passive Skills in Radius also grant +(2-4)% to Fire Resistance",
        "mid",
    ),
    "small_lightning_res": AgainstTheDarknessModSpec(
        "small_lightning_res",
        "small",
        "lightning_res",
        2.0,
        4.0,
        "Small Passive Skills in Radius also grant +(2-4)% to Lightning Resistance",
        "mid",
    ),
    "small_reduced_freeze_dur": AgainstTheDarknessModSpec(
        "small_reduced_freeze_dur",
        "small",
        "reduced_freeze_duration_pct",
        4.0,
        6.0,
        "Small Passive Skills in Radius also grant (4-6)% reduced Freeze Duration on you",
        "low",
    ),
    "small_reduced_ignite_dur": AgainstTheDarknessModSpec(
        "small_reduced_ignite_dur",
        "small",
        "reduced_ignite_duration_pct",
        4.0,
        6.0,
        "Small Passive Skills in Radius also grant (4-6)% reduced Ignite Duration on you",
        "low",
    ),
    "small_reduced_shock_dur": AgainstTheDarknessModSpec(
        "small_reduced_shock_dur",
        "small",
        "reduced_shock_duration_pct",
        4.0,
        6.0,
        "Small Passive Skills in Radius also grant (4-6)% reduced Shock duration on you",
        "low",
    ),
    "small_flat_life": AgainstTheDarknessModSpec(
        "small_flat_life",
        "small",
        "flat_life",
        8.0,
        8.0,
        "Small Passive Skills in Radius also grant +8 to maximum Life",
        "mid",
    ),
    "small_flat_mana": AgainstTheDarknessModSpec(
        "small_flat_mana",
        "small",
        "flat_mana",
        8.0,
        8.0,
        "Small Passive Skills in Radius also grant +8 to maximum Mana",
        "mid",
    ),
    # Notable Passive Skills in Radius (12 active mods)
    "notable_extra_chaos": AgainstTheDarknessModSpec(
        "notable_extra_chaos",
        "notable",
        "gain_extra_chaos_pct",
        2.0,
        4.0,
        "Notable Passive Skills in Radius also grant Gain (2-4)% of Damage as Extra Chaos Damage",
        "bis",
    ),
    "notable_extra_cold": AgainstTheDarknessModSpec(
        "notable_extra_cold",
        "notable",
        "gain_extra_cold_pct",
        2.0,
        4.0,
        "Notable Passive Skills in Radius also grant Gain (2-4)% of Damage as Extra Cold Damage",
        "bis",
    ),
    "notable_extra_fire": AgainstTheDarknessModSpec(
        "notable_extra_fire",
        "notable",
        "gain_extra_fire_pct",
        2.0,
        4.0,
        "Notable Passive Skills in Radius also grant Gain (2-4)% of Damage as Extra Fire Damage",
        "bis",
    ),
    "notable_extra_lightning": AgainstTheDarknessModSpec(
        "notable_extra_lightning",
        "notable",
        "gain_extra_lightning_pct",
        2.0,
        4.0,
        "Notable Passive Skills in Radius also grant Gain (2-4)% of Damage as Extra Lightning Damage",
        "bis",
    ),
    "notable_max_chaos_res": AgainstTheDarknessModSpec(
        "notable_max_chaos_res",
        "notable",
        "max_chaos_res",
        1.0,
        1.0,
        "Notable Passive Skills in Radius also grant +1% to Maximum Chaos Resistance",
        "high",
    ),
    "notable_max_cold_res": AgainstTheDarknessModSpec(
        "notable_max_cold_res",
        "notable",
        "max_cold_res",
        1.0,
        1.0,
        "Notable Passive Skills in Radius also grant +1% to Maximum Cold Resistance",
        "high",
    ),
    "notable_max_fire_res": AgainstTheDarknessModSpec(
        "notable_max_fire_res",
        "notable",
        "max_fire_res",
        1.0,
        1.0,
        "Notable Passive Skills in Radius also grant +1% to Maximum Fire Resistance",
        "high",
    ),
    "notable_max_lightning_res": AgainstTheDarknessModSpec(
        "notable_max_lightning_res",
        "notable",
        "max_lightning_res",
        1.0,
        1.0,
        "Notable Passive Skills in Radius also grant +1% to Maximum Lightning Resistance",
        "high",
    ),
    "notable_pct_dex": AgainstTheDarknessModSpec(
        "notable_pct_dex",
        "notable",
        "inc_dex_pct",
        2.0,
        3.0,
        "Notable Passive Skills in Radius also grant (2-3)% increased Dexterity",
        "high",
    ),
    "notable_pct_int": AgainstTheDarknessModSpec(
        "notable_pct_int",
        "notable",
        "inc_int_pct",
        2.0,
        3.0,
        "Notable Passive Skills in Radius also grant (2-3)% increased Intelligence",
        "high",
    ),
    "notable_pct_str": AgainstTheDarknessModSpec(
        "notable_pct_str",
        "notable",
        "inc_str_pct",
        2.0,
        3.0,
        "Notable Passive Skills in Radius also grant (2-3)% increased Strength",
        "high",
    ),
    "notable_spirit": AgainstTheDarknessModSpec(
        "notable_spirit",
        "notable",
        "flat_spirit",
        6.0,
        8.0,
        "Notable Passive Skills in Radius also grant +(6-8) to Spirit",
        "bis",
    ),
}


@dataclass(frozen=True)
class HeartOfTheWellModSpec:
    """Single PoE2 1.0 prefix or suffix specification from Heart of the Well."""

    key: str
    affix_type: Literal["prefix", "suffix"]
    min_val: float
    max_val: float
    description: str
    market_tier: Literal["bis", "high", "mid", "low"]


# Shared ModFamilyList/group exclusions across Heart of the Well prefixes and suffixes
# (data/poe2db_1.0/special_mods_1.0.json, `heart_unique_jewel`).
HEART_OF_THE_WELL_MOD_FAMILIES: dict[str, str] = {
    "cooldown_recovery": "GlobalCooldownRecovery",
    "cooldown_recovery_suffix": "GlobalCooldownRecovery",
    "skill_effect_duration": "SkillEffectDuration",
    "skill_effect_duration_suffix": "SkillEffectDuration",
}

# Exact 35 Prefixes from data/poe2db_1.0/Heart_of_the_Well.txt
HEART_OF_THE_WELL_PREFIXES: dict[str, HeartOfTheWellModSpec] = {
    "aggravate_bleeding_chance": HeartOfTheWellModSpec(
        "aggravate_bleeding_chance",
        "prefix",
        5.0,
        10.0,
        "(5-10)% chance to Aggravate Bleeding on targets you Hit with Attacks",
        "mid",
    ),
    "attack_speed_presence": HeartOfTheWellModSpec(
        "attack_speed_presence",
        "prefix",
        5.0,
        8.0,
        "(5-8)% increased Attack Speed while a Rare or Unique Enemy is in your Presence",
        "bis",
    ),
    "armour_body_armour": HeartOfTheWellModSpec(
        "armour_body_armour",
        "prefix",
        40.0,
        60.0,
        "(40-60)% increased Armour from Equipped Body Armour",
        "high",
    ),
    "surpassing_pierce_chance": HeartOfTheWellModSpec(
        "surpassing_pierce_chance",
        "prefix",
        30.0,
        50.0,
        "+(30-50)% Surpassing chance to Pierce a target",
        "mid",
    ),
    "charm_free_trigger_chance": HeartOfTheWellModSpec(
        "charm_free_trigger_chance",
        "prefix",
        10.0,
        15.0,
        "(10-15)% chance when a Charm is used to use another Charm without consuming Charges",
        "low",
    ),
    "charm_effect": HeartOfTheWellModSpec(
        "charm_effect",
        "prefix",
        15.0,
        25.0,
        "Charms applied to you have (15-25)% increased Effect",
        "low",
    ),
    "charm_recover_mana": HeartOfTheWellModSpec(
        "charm_recover_mana",
        "prefix",
        5.0,
        10.0,
        "Recover (5-10)% of maximum Mana when a Charm is used",
        "low",
    ),
    "culling_strike_threshold": HeartOfTheWellModSpec(
        "culling_strike_threshold",
        "prefix",
        15.0,
        25.0,
        "(15-25)% increased Culling Strike Threshold",
        "mid",
    ),
    "extra_lightning": HeartOfTheWellModSpec(
        "extra_lightning",
        "prefix",
        9.0,
        15.0,
        "Gain (9-15)% of Damage as Extra Lightning Damage",
        "bis",
    ),
    "extra_chaos": HeartOfTheWellModSpec(
        "extra_chaos",
        "prefix",
        7.0,
        13.0,
        "Gain (7-13)% of Damage as Extra Chaos Damage",
        "bis",
    ),
    "extra_fire": HeartOfTheWellModSpec(
        "extra_fire",
        "prefix",
        9.0,
        15.0,
        "Gain (9-15)% of Damage as Extra Fire Damage",
        "bis",
    ),
    "extra_cold": HeartOfTheWellModSpec(
        "extra_cold",
        "prefix",
        9.0,
        15.0,
        "Gain (9-15)% of Damage as Extra Cold Damage",
        "bis",
    ),
    "damage_companion_presence": HeartOfTheWellModSpec(
        "damage_companion_presence",
        "prefix",
        15.0,
        25.0,
        "(15-25)% increased Damage while your Companion is in your Presence",
        "mid",
    ),
    "exposure_effect": HeartOfTheWellModSpec(
        "exposure_effect",
        "prefix",
        15.0,
        25.0,
        "(15-25)% increased Exposure Effect",
        "high",
    ),
    "evasion_body_armour": HeartOfTheWellModSpec(
        "evasion_body_armour",
        "prefix",
        40.0,
        60.0,
        "(40-60)% increased Evasion Rating from Equipped Body Armour",
        "high",
    ),
    "life_regen_after_flask": HeartOfTheWellModSpec(
        "life_regen_after_flask",
        "prefix",
        1.0,
        1.5,
        "Regenerate (1-1.5)% of maximum Life per Second if you've used a Life Flask in the past 10 seconds",
        "mid",
    ),
    "cooldown_recovery": HeartOfTheWellModSpec(
        "cooldown_recovery",
        "prefix",
        10.0,
        18.0,
        "(10-18)% increased Cooldown Recovery Rate",
        "high",
    ),
    "ice_crystal_life": HeartOfTheWellModSpec(
        "ice_crystal_life",
        "prefix",
        40.0,
        60.0,
        "(40-60)% increased Ice Crystal Life",
        "low",
    ),
    "skill_speed": HeartOfTheWellModSpec(
        "skill_speed",
        "prefix",
        4.0,
        8.0,
        "(4-8)% increased Skill Speed",
        "bis",
    ),
    "lightning_lucky": HeartOfTheWellModSpec(
        "lightning_lucky",
        "prefix",
        15.0,
        25.0,
        "(15-25)% chance for Lightning Damage with Hits to be Lucky",
        "bis",
    ),
    "mana_cost_efficiency": HeartOfTheWellModSpec(
        "mana_cost_efficiency",
        "prefix",
        8.0,
        16.0,
        "(8-16)% increased Mana Cost Efficiency",
        "high",
    ),
    "mana_regen_moving": HeartOfTheWellModSpec(
        "mana_regen_moving",
        "prefix",
        20.0,
        30.0,
        "(20-30)% increased Mana Regeneration Rate while moving",
        "mid",
    ),
    "all_max_ele_res": HeartOfTheWellModSpec(
        "all_max_ele_res",
        "prefix",
        1.0,
        1.0,
        "+1% to all Maximum Elemental Resistances",
        "bis",
    ),
    "es_body_armour": HeartOfTheWellModSpec(
        "es_body_armour",
        "prefix",
        40.0,
        60.0,
        "(40-60)% increased Energy Shield from Equipped Body Armour",
        "bis",
    ),
    "minions_life_as_extra_es": HeartOfTheWellModSpec(
        "minions_life_as_extra_es",
        "prefix",
        10.0,
        15.0,
        "Minions gain (10-15)% of their maximum Life as Extra maximum Energy Shield",
        "mid",
    ),
    "minions_life_regen": HeartOfTheWellModSpec(
        "minions_life_regen",
        "prefix",
        1.0,
        3.0,
        "Minions Regenerate (1-3)% of maximum Life per second",
        "low",
    ),
    "minions_revive_speed": HeartOfTheWellModSpec(
        "minions_revive_speed",
        "prefix",
        5.0,
        10.0,
        "Minions Revive (5-10)% faster",
        "low",
    ),
    "instant_leech": HeartOfTheWellModSpec(
        "instant_leech",
        "prefix",
        8.0,
        15.0,
        "(8-15)% of Leech is Instant",
        "bis",
    ),
    "phys_prevented_recouped_life": HeartOfTheWellModSpec(
        "phys_prevented_recouped_life",
        "prefix",
        5.0,
        10.0,
        "(5-10)% of Physical Damage prevented Recouped as Life",
        "mid",
    ),
    "recoup_speed": HeartOfTheWellModSpec(
        "recoup_speed",
        "prefix",
        8.0,
        14.0,
        "(8-14)% increased speed of Recoup Effects",
        "mid",
    ),
    "recover_life_on_poisoned_kill": HeartOfTheWellModSpec(
        "recover_life_on_poisoned_kill",
        "prefix",
        2.0,
        4.0,
        "Recover (2-4)% of maximum Life on Killing a Poisoned Enemy",
        "low",
    ),
    "skill_effect_duration": HeartOfTheWellModSpec(
        "skill_effect_duration",
        "prefix",
        10.0,
        15.0,
        "(10-15)% increased Skill Effect Duration",
        "mid",
    ),
    "thorns_crit_chance": HeartOfTheWellModSpec(
        "thorns_crit_chance",
        "prefix",
        2.0,
        4.0,
        "+(2-4)% to Thorns Critical Hit Chance",
        "low",
    ),
    "phys_thorns_from_body_armour": HeartOfTheWellModSpec(
        "phys_thorns_from_body_armour",
        "prefix",
        4.0,
        6.0,
        "Gain Physical Thorns damage equal to (4-6)% of Item Armour on Equipped Body Armour",
        "low",
    ),
    "trigger_refund_half_energy": HeartOfTheWellModSpec(
        "trigger_refund_half_energy",
        "prefix",
        6.0,
        12.0,
        "(6-12)% chance for Trigger skills to refund half of Energy Spent",
        "high",
    ),
}

# Exact 38 Suffixes from data/poe2db_1.0/Heart_of_the_Well.txt
HEART_OF_THE_WELL_SUFFIXES: dict[str, HeartOfTheWellModSpec] = {
    "ailment_chance": HeartOfTheWellModSpec(
        "ailment_chance",
        "suffix",
        4.0,
        8.0,
        "(4-8)% increased chance to inflict Ailments",
        "mid",
    ),
    "es_to_ailment_threshold": HeartOfTheWellModSpec(
        "es_to_ailment_threshold",
        "suffix",
        4.0,
        10.0,
        "Add (4-10)% of maximum Energy Shield to your Ailment Threshold",
        "high",
    ),
    "bleed_chance": HeartOfTheWellModSpec(
        "bleed_chance",
        "suffix",
        5.0,
        10.0,
        "(5-10)% chance to inflict Bleeding",
        "mid",
    ),
    "poison_chance": HeartOfTheWellModSpec(
        "poison_chance",
        "suffix",
        5.0,
        10.0,
        "(5-10)% chance to Poison on Hit",
        "mid",
    ),
    "crit_chance": HeartOfTheWellModSpec(
        "crit_chance",
        "suffix",
        4.0,
        8.0,
        "(4-8)% increased Critical Hit Chance",
        "bis",
    ),
    "crit_damage_bonus": HeartOfTheWellModSpec(
        "crit_damage_bonus",
        "suffix",
        6.0,
        12.0,
        "(6-12)% increased Critical Damage Bonus",
        "bis",
    ),
    "damage_taken_from_mana": HeartOfTheWellModSpec(
        "damage_taken_from_mana",
        "suffix",
        2.0,
        3.0,
        "(2-3)% of Damage is taken from Mana before Life",
        "high",
    ),
    "debuffs_expire_faster": HeartOfTheWellModSpec(
        "debuffs_expire_faster",
        "suffix",
        4.0,
        8.0,
        "Debuffs on you expire (4-8)% faster",
        "mid",
    ),
    "damaging_ailments_faster": HeartOfTheWellModSpec(
        "damaging_ailments_faster",
        "suffix",
        2.0,
        4.0,
        "Damaging Ailments deal damage (2-4)% faster",
        "high",
    ),
    "flask_duration": HeartOfTheWellModSpec(
        "flask_duration",
        "suffix",
        4.0,
        8.0,
        "(4-8)% increased Flask Effect Duration",
        "low",
    ),
    "rage_when_hit": HeartOfTheWellModSpec(
        "rage_when_hit",
        "suffix",
        1.0,
        2.0,
        "Gain (1-2) Rage when Hit by an Enemy",
        "mid",
    ),
    "cooldown_recovery_suffix": HeartOfTheWellModSpec(
        "cooldown_recovery_suffix",
        "suffix",
        2.0,
        3.0,
        "(2-3)% increased Cooldown Recovery Rate",
        "high",
    ),
    "ele_ailment_threshold": HeartOfTheWellModSpec(
        "ele_ailment_threshold",
        "suffix",
        6.0,
        12.0,
        "(6-12)% increased Elemental Ailment Threshold",
        "mid",
    ),
    "attack_speed": HeartOfTheWellModSpec(
        "attack_speed",
        "suffix",
        2.0,
        3.0,
        "(2-3)% increased Attack Speed",
        "bis",
    ),
    "cast_speed": HeartOfTheWellModSpec(
        "cast_speed",
        "suffix",
        2.0,
        3.0,
        "(2-3)% increased Cast Speed",
        "bis",
    ),
    "flask_charges_gained": HeartOfTheWellModSpec(
        "flask_charges_gained",
        "suffix",
        4.0,
        8.0,
        "(4-8)% increased Flask Charges gained",
        "low",
    ),
    "stun_threshold": HeartOfTheWellModSpec(
        "stun_threshold",
        "suffix",
        5.0,
        10.0,
        "(5-10)% increased Stun Threshold",
        "mid",
    ),
    "mana_cost_converted_to_life": HeartOfTheWellModSpec(
        "mana_cost_converted_to_life",
        "suffix",
        2.0,
        3.0,
        "(2-3)% of Skill Mana Costs Converted to Life Costs",
        "mid",
    ),
    "damage_recouped_as_life": HeartOfTheWellModSpec(
        "damage_recouped_as_life",
        "suffix",
        2.0,
        3.0,
        "(2-3)% of Damage taken Recouped as Life",
        "mid",
    ),
    "life_regen_rate": HeartOfTheWellModSpec(
        "life_regen_rate",
        "suffix",
        6.0,
        12.0,
        "(6-12)% increased Life Regeneration rate",
        "mid",
    ),
    "recover_mana_on_kill": HeartOfTheWellModSpec(
        "recover_mana_on_kill",
        "suffix",
        1.0,
        2.0,
        "Recover (1-2)% of maximum Mana on Kill",
        "high",
    ),
    "mana_regen_rate": HeartOfTheWellModSpec(
        "mana_regen_rate",
        "suffix",
        4.0,
        8.0,
        "(4-8)% increased Mana Regeneration Rate",
        "mid",
    ),
    "max_cold_res": HeartOfTheWellModSpec(
        "max_cold_res",
        "suffix",
        1.0,
        1.0,
        "+1% to Maximum Cold Resistance",
        "bis",
    ),
    "max_fire_res": HeartOfTheWellModSpec(
        "max_fire_res",
        "suffix",
        1.0,
        1.0,
        "+1% to Maximum Fire Resistance",
        "bis",
    ),
    "recover_life_on_kill": HeartOfTheWellModSpec(
        "recover_life_on_kill",
        "suffix",
        1.0,
        2.0,
        "Recover (1-2)% of maximum Life on Kill",
        "high",
    ),
    "max_lightning_res": HeartOfTheWellModSpec(
        "max_lightning_res",
        "suffix",
        1.0,
        1.0,
        "+1% to Maximum Lightning Resistance",
        "bis",
    ),
    "minions_attack_cast_speed": HeartOfTheWellModSpec(
        "minions_attack_cast_speed",
        "suffix",
        2.0,
        3.0,
        "Minions have (2-3)% increased Attack and Cast Speed",
        "mid",
    ),
    "minions_crit_chance": HeartOfTheWellModSpec(
        "minions_crit_chance",
        "suffix",
        6.0,
        12.0,
        "Minions have (6-12)% increased Critical Hit Chance",
        "mid",
    ),
    "minions_all_ele_res": HeartOfTheWellModSpec(
        "minions_all_ele_res",
        "suffix",
        3.0,
        4.0,
        "Minions have +(3-4)% to all Elemental Resistances",
        "low",
    ),
    "minions_pdr": HeartOfTheWellModSpec(
        "minions_pdr",
        "suffix",
        3.0,
        12.0,
        "Minions have (3-12)% additional Physical Damage Reduction",
        "low",
    ),
    "movement_speed": HeartOfTheWellModSpec(
        "movement_speed",
        "suffix",
        1.0,
        2.0,
        "(1-2)% increased Movement Speed",
        "bis",
    ),
    "rage_on_melee_hit": HeartOfTheWellModSpec(
        "rage_on_melee_hit",
        "suffix",
        1.0,
        1.0,
        "Gain 1 Rage on Melee Hit",
        "bis",
    ),
    "skill_effect_duration_suffix": HeartOfTheWellModSpec(
        "skill_effect_duration_suffix",
        "suffix",
        3.0,
        8.0,
        "(3-8)% increased Skill Effect Duration",
        "low",
    ),
    "reduced_slow_potency": HeartOfTheWellModSpec(
        "reduced_slow_potency",
        "suffix",
        5.0,
        10.0,
        "(5-10)% reduced Slowing Potency of Debuffs on You",
        "mid",
    ),
    "spell_crit_chance": HeartOfTheWellModSpec(
        "spell_crit_chance",
        "suffix",
        4.0,
        8.0,
        "(4-8)% increased Critical Hit Chance for Spells",
        "bis",
    ),
    "spell_crit_damage_bonus": HeartOfTheWellModSpec(
        "spell_crit_damage_bonus",
        "suffix",
        6.0,
        12.0,
        "(6-12)% increased Critical Spell Damage Bonus",
        "bis",
    ),
    "stun_buildup": HeartOfTheWellModSpec(
        "stun_buildup",
        "suffix",
        6.0,
        12.0,
        "(6-12)% increased Stun Buildup",
        "low",
    ),
    "es_to_stun_threshold": HeartOfTheWellModSpec(
        "es_to_stun_threshold",
        "suffix",
        4.0,
        10.0,
        "Add (4-10)% of maximum Energy Shield to your Stun Threshold",
        "high",
    ),
}

# ---------------------------------------------------------------------------
# Price-Evaluated Tier Budget Caps
# ---------------------------------------------------------------------------

EndgameTier = Literal["early", "mid", "late", "chase"]


@dataclass(frozen=True)
class TierJewelBudget:
    """Per-jewel and total-loadout Divine Orb budget caps for an endgame tier."""

    max_single_div: float
    max_total_div: float


TIER_JEWEL_BUDGETS: dict[str, TierJewelBudget] = {
    "early": TierJewelBudget(max_single_div=2.0, max_total_div=4.0),
    "mid": TierJewelBudget(max_single_div=15.0, max_total_div=25.0),
    "late": TierJewelBudget(max_single_div=75.0, max_total_div=130.0),
    "chase": TierJewelBudget(max_single_div=400.0, max_total_div=800.0),
}

# Default PoE2 1.0 market meta reference sets (overridable per-call by optimizers)
DEFAULT_ULTRA_META_KEYSTONES: frozenset[str] = frozenset(
    {
        "Chaos Inoculation",
        "Resonance",
        "Mind Over Matter",
    }
)

DEFAULT_META_KEYSTONES: frozenset[str] = frozenset(
    {
        "Chaos Inoculation",
        "Resonance",
        "Mind Over Matter",
        "Giant's Blood",
        "Eldritch Battery",
        "Pain Attunement",
        "Blood Magic",
        "Zealot's Oath",
    }
)

DEFAULT_MID_KEYSTONES: frozenset[str] = frozenset(
    {
        "Vaal Pact",
        "Iron Reflexes",
        "Whispers of Doom",
        "Glancing Blows",
        "Unwavering Stance",
        "Hollow Palm Technique",
        "Elemental Equilibrium",
        "Avatar of Fire",
        "Resolute Technique",
        "Eternal Youth",
    }
)

DEFAULT_META_SKILLS: frozenset[str] = frozenset(
    {
        "Lightning Arrow",
        "Spark",
        "Tempest Flurry",
        "Ice Strike",
        "Herald of Ice",
        "Herald of Thunder",
        "Whirling Blades",
        "Flicker Strike",
        "Cast on Critical",
        "Cast on Freeze",
        "Charged Staff",
        "Storm Wave",
        "Archmage",
        "Gas Arrow",
        "Explosive Shot",
        "Shockburst Shards",
        "Comet",
        "Lightning Conduit",
        "Detonate Dead",
        "Grim Feast",
        "Blade Vortex",
        "Cyclone",
        "Viper Strike",
    }
)

# Every entry is verified anointable (has `recipe` and unique display name) in `data/reference/tree-1.0.0.json`
DEFAULT_META_NOTABLES: frozenset[str] = frozenset(
    {
        "Pure Power",
        "Spaghettification",
        "Wild Storm",
        "Lightning Rod",
        "Subterfuge Mask",
        "Spectral Ward",
        "Patient Barrier",
        "Enhanced Reflexes",
        "Cooked",
        "Killer Instinct",
        "Stormcharged",
        "Heavy Frost",
        "Shattering",
        "Blood Rush",
        "Titanic",
        "Jack of all Trades",
        "Polymathy",
        "Acceleration",
        "Escape Strategy",
        "Breaking Point",
        "Direct Approach",
        "Barbaric Strength",
        "Drenched",
        "Master Fletching",
        "Sniper",
    }
)


# ---------------------------------------------------------------------------
# PoE2DB 1.0 Time-Lost Mod Pool Loader & Normalized Spec Cache
# ---------------------------------------------------------------------------

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_RANGE_RE = re.compile(r"\((\d+(?:\.\d+)?)[—–-](\d+(?:\.\d+)?)\)")
_SINGLE_NUM_RE = re.compile(r"(\d+(?:\.\d+)?)")
_WORD_RE = re.compile(r"[a-z]+")
_SKILL_GEM_LINE_RE = re.compile(r"^(.+?)\s+SkillGem([A-Za-z0-9_]+)$")

# Generic noise words stripped when binding a caller's `TimeLostGrant.stat_key` to a PoE2DB mod spec
_STAT_NOISE_WORDS: frozenset[str] = frozenset(
    {
        "a",
        "add",
        "additional",
        "against",
        "all",
        "an",
        "and",
        "are",
        "as",
        "at",
        "before",
        "bonus",
        "by",
        "chance",
        "create",
        "deal",
        "dealt",
        "effect",
        "effects",
        "eight",
        "enemies",
        "enemy",
        "equipped",
        "flat",
        "for",
        "from",
        "gain",
        "gained",
        "generation",
        "global",
        "have",
        "if",
        "in",
        "inc",
        "increased",
        "inflict",
        "is",
        "less",
        "max",
        "maximum",
        "more",
        "of",
        "on",
        "or",
        "past",
        "pct",
        "per",
        "percent",
        "rate",
        "rating",
        "recently",
        "red",
        "reduced",
        "second",
        "seconds",
        "skill",
        "skills",
        "surpassing",
        "taken",
        "target",
        "the",
        "time",
        "to",
        "ve",
        "while",
        "with",
        "you",
        "your",
    }
)

# Canonical singular/abbreviation normalization for Time-Lost stat-key binding
_STAT_TOKEN_ALIASES: dict[str, str] = {
    "ailments": "ailment",
    "attacks": "attack",
    "banners": "banner",
    "bleeding": "bleed",
    "bows": "bow",
    "cd": "cooldown",
    "cdr": "cooldown",
    "charges": "charge",
    "charms": "charm",
    "companions": "companion",
    "crit": "critical",
    "curses": "curse",
    "daggers": "dagger",
    "debuffs": "debuff",
    "def": "defence",
    "defence": "defence",
    "defences": "defence",
    "defense": "defence",
    "defenses": "defence",
    "disks": "disk",
    "dmg": "damage",
    "dur": "duration",
    "ele": "elemental",
    "flasks": "flask",
    "hazards": "hazard",
    "hits": "hit",
    "maces": "mace",
    "mag": "magnitude",
    "magnitudes": "magnitude",
    "marks": "mark",
    "minions": "minion",
    "ms": "movement",
    "parrying": "parry",
    "pen": "penetration",
    "penetrates": "penetration",
    "phys": "physical",
    "projectiles": "projectile",
    "quarterstaves": "quarterstaff",
    "recouped": "recoup",
    "regen": "regenerate",
    "res": "resistance",
    "resist": "resistance",
    "resistances": "resistance",
    "shades": "shade",
    "spears": "spear",
    "spells": "spell",
    "swords": "sword",
    "totems": "totem",
    "traps": "trap",
    "warcries": "warcry",
}

_MULTI_WORD_ALIASES: dict[str, tuple[str, ...]] = {
    "aoe": ("area",),
    "es": ("energy", "shield"),
}

_TIME_LOST_SPEC_CACHE: dict[tuple[str, Path, bool], tuple[TimeLostModSpec, ...]] = {}
_ACTIVE_SKILLS_CACHE: dict[Path, tuple[frozenset[str], dict[str, str]]] = {}


def _tokenize_stat_text(text: str, *, is_description: bool = False) -> frozenset[str]:
    lowered = text.lower()
    if is_description:
        # "Damage taken" / "Damage is taken" describes mitigation/recoup, NOT outgoing damage!
        lowered = re.sub(r"\bdamage\s+(?:is\s+)?taken\b", "hit_taken", lowered)
    raw_words = _WORD_RE.findall(lowered)
    tokens: set[str] = set()
    for w in raw_words:
        if w in _MULTI_WORD_ALIASES:
            tokens.update(_MULTI_WORD_ALIASES[w])
            continue
        norm = _STAT_TOKEN_ALIASES.get(w, w)
        if norm not in _STAT_NOISE_WORDS and norm != "hit_taken":
            tokens.add(norm)
    if is_description and {"armour", "evasion", "energy", "shield"} <= tokens:
        tokens.add("defence")
    return frozenset(tokens)


def _derive_canonical_stat_key(description: str) -> str:
    low = description.strip().lower()
    if re.fullmatch(r"\d+(?:\.\d+)?%\s+increased\s+maximum\s+mana", low):
        return "mana_pct"
    if re.fullmatch(r"recover\s+\d+(?:\.\d+)?%\s+of\s+maximum\s+mana\s+on\s+kill", low):
        return "mana_on_kill_pct"
    cleaned = _RANGE_RE.sub("", description)
    cleaned = _SINGLE_NUM_RE.sub("", cleaned)
    words = [
        _STAT_TOKEN_ALIASES.get(w, w)
        for w in _WORD_RE.findall(cleaned.lower())
        if _STAT_TOKEN_ALIASES.get(w, w) not in _STAT_NOISE_WORDS
    ]
    if not words:
        return "stat"
    # Deduplicate preserving order
    seen: set[str] = set()
    ordered = [w for w in words if not (w in seen or seen.add(w))]
    return "_".join(ordered)


def get_poe2_active_skills(poe2db_dir: Path = _P.POE2DB_DIR) -> frozenset[str]:
    """
    Return the cached set of canonical PoE2 1.0 active & spirit skill names parsed verbatim from
    `data/poe2db_1.0/Prism_of_Belief.txt` plus individual non-support `SkillGem*` dumps in `poe2db_dir`.
    """
    cached = _ACTIVE_SKILLS_CACHE.get(poe2db_dir)
    if cached is not None:
        return cached[0]

    skills: set[str] = set()
    pob_path = poe2db_dir / "Prism_of_Belief.txt"
    if pob_path.exists():
        txt = pob_path.read_text(encoding="utf-8")
        parts = txt.split("Trade Search /")
        if len(parts) >= 3:
            sec = parts[2].split("Community Wiki")[0]
            lines = [line.strip() for line in sec.splitlines() if line.strip()]
            for i, line in enumerate(lines):
                if line in ("+1", "+1 ·", "+2", "+2 ·", "+3", "+3 ·") and i > 0:
                    prev = lines[i - 1]
                    if not prev.startswith("The Market") and prev not in ("skills", "# to Level of all # Skills"):
                        skills.add(prev)

    for fp in sorted(poe2db_dir.glob("*.txt")):
        if fp.stem.endswith(("_kw", "_tw", "_sup")) or fp.name in (
            "Support_Gems.txt",
            "Prism_of_Belief.txt",
            "Jewels.txt",
        ):
            continue
        for line in fp.read_text(encoding="utf-8", errors="ignore").splitlines()[:120]:
            m = _SKILL_GEM_LINE_RE.match(line.strip())
            if not m:
                continue
            nm, gid = m.group(1).strip(), m.group(2)
            if gid.startswith(("PlayerDefault", "Ascendancy", "Unique")):
                continue
            skills.add(nm)

    frozen = frozenset(skills)
    lower_map = {s.casefold(): s for s in sorted(frozen)}
    _ACTIVE_SKILLS_CACHE[poe2db_dir] = (frozen, lower_map)
    return frozen


def canonicalize_poe2_skill_name(skill_name: str, *, poe2db_dir: Path = _P.POE2DB_DIR) -> str:
    """Resolve a PoE2 1.0 active/spirit skill name (case-insensitive) to its canonical display name."""
    get_poe2_active_skills(poe2db_dir)
    lower_map = _ACTIVE_SKILLS_CACHE[poe2db_dir][1]
    canonical = lower_map.get(skill_name.strip().casefold())
    if canonical is None:
        raise KeyError(f"Unknown PoE2 1.0 active/spirit skill name: {skill_name!r}")
    return canonical


def load_time_lost_mod_pool(
    base_type: str,
    *,
    include_desecrated: bool = True,
    mods_dir: Path = _P.MODS_DIR,
) -> list[dict]:
    """Load verbatim PoE2DB 1.0 Time-Lost modifier JSON entries for Emerald/Ruby/Sapphire/Diamond."""
    if base_type not in TIME_LOST_BASE_TYPES:
        raise ValueError(f"Unknown Time-Lost base_type {base_type!r}; expected one of {sorted(TIME_LOST_BASE_TYPES)}")
    main_path = mods_dir / f"Time-Lost_{base_type}.json"
    mods: list[dict] = json.loads(main_path.read_text(encoding="utf-8"))
    if include_desecrated:
        desc_path = mods_dir / f"Time-Lost_{base_type}_desecrated.json"
        if desc_path.exists():
            mods.extend(json.loads(desc_path.read_text(encoding="utf-8")))
    return mods


def _parse_time_lost_grant_spec(entry: Mapping[str, object], *, is_desecrated: bool) -> TimeLostModSpec | None:
    raw_str = str(entry.get("str", "")).replace("<br>", " | ")
    plain = _HTML_TAG_RE.sub("", raw_str).strip()
    if plain.startswith("Small Passive Skills in Radius also grant "):
        target: Literal["small", "notable"] = "small"
        body = plain.split("also grant ", 1)[1].strip()
    elif plain.startswith("Notable Passive Skills in Radius also grant "):
        target = "notable"
        body = plain.split("also grant ", 1)[1].strip()
    else:
        # Radius upgrades (Greater/Grand) and effect scalers (of Potency/of Supremacy) are modeled explicitly
        return None

    m_range = _RANGE_RE.search(body)
    if m_range:
        lo, hi = float(m_range.group(1)), float(m_range.group(2))
    else:
        m_num = _SINGLE_NUM_RE.search(body)
        if not m_num:
            return None
        lo = hi = float(m_num.group(1))

    gen_id = str(entry.get("ModGenerationTypeID", ""))
    affix_type: Literal["prefix", "suffix"] = "prefix" if gen_id == "1" else "suffix"
    fams = entry.get("ModFamilyList")
    mod_family = str(fams[0]) if isinstance(fams, list) and fams else ""
    return TimeLostModSpec(
        name=str(entry.get("Name", "")),
        affix_type=affix_type,
        mod_family=mod_family,
        target=target,
        min_val=lo,
        max_val=hi,
        description=body,
        is_desecrated=is_desecrated,
        canonical_stat_key=_derive_canonical_stat_key(body),
        allowed_stat_tokens=_tokenize_stat_text(body, is_description=True),
    )


def get_time_lost_mod_specs(
    base_type: str,
    *,
    desecrated_only: bool = False,
    mods_dir: Path = _P.MODS_DIR,
) -> tuple[TimeLostModSpec, ...]:
    """Return cached normalized PoE2DB 1.0 grant specs for `base_type` (main or desecrated pool)."""
    if base_type not in TIME_LOST_BASE_TYPES:
        raise ValueError(f"Unknown Time-Lost base_type {base_type!r}; expected one of {sorted(TIME_LOST_BASE_TYPES)}")
    mods_dir_resolved = Path(mods_dir).resolve()
    cache_key = (base_type, mods_dir_resolved, desecrated_only)
    cached = _TIME_LOST_SPEC_CACHE.get(cache_key)
    if cached is not None:
        return cached

    fp = mods_dir_resolved / (
        f"Time-Lost_{base_type}_desecrated.json" if desecrated_only else f"Time-Lost_{base_type}.json"
    )
    raw_entries: list[dict] = json.loads(fp.read_text(encoding="utf-8"))
    specs = tuple(
        spec
        for entry in raw_entries
        if (spec := _parse_time_lost_grant_spec(entry, is_desecrated=desecrated_only)) is not None
    )
    _TIME_LOST_SPEC_CACHE[cache_key] = specs
    return specs


# ---------------------------------------------------------------------------
# Jewel Dataclasses (All 8 Unique & Time-Lost Families + Standard Rare)
# ---------------------------------------------------------------------------


def _norm_nid(nid: str | int) -> str:
    return str(nid)


def _reject_bool_real(val: object, field_name: str) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise TypeError(f"{field_name} must be a real number, not {type(val).__name__}")
    try:
        return float(val)
    except OverflowError as exc:
        raise ValueError(f"{field_name} out of float range: {val!r}") from exc


def _is_bad_real(val: object) -> bool:
    return isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val))


@dataclass(frozen=True)
class CorruptImplicit:
    """Vaal Orb corrupted enchantment on a jewel."""

    key: str
    value: float = 1.0

    def __post_init__(self) -> None:
        object.__setattr__(self, "value", _reject_bool_real(self.value, "CorruptImplicit.value"))


@dataclass(frozen=True)
class TimeLostGrant:
    """
    Single per-node grant or desecrated mod on a Time-Lost Jewel.

    Must identify a valid PoE2DB 1.0 modifier via `mod_family` and/or `name` (plus optional
    `description_match` when disambiguating mods sharing a family such as `AbyssRadiusJewelMod`).
    """

    stat_key: str
    value: float
    affix_type: Literal["prefix", "suffix"] = "prefix"
    target: Literal["small", "notable"] = "notable"
    name: str = ""
    mod_family: str = ""
    description_match: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "value", _reject_bool_real(self.value, "TimeLostGrant.value"))
        if self.target not in ("small", "notable"):
            raise ValueError(
                f"Unsupported TimeLostGrant target {self.target!r}; "
                "PoE2 1.0 Time-Lost jewels only support 'small' or 'notable' grant targets"
            )


@dataclass(frozen=True)
class AgainstTheDarknessModRoll:
    """Single rolled modifier on an Against the Darkness jewel."""

    mod_key: str
    value: float

    def __post_init__(self) -> None:
        object.__setattr__(self, "value", _reject_bool_real(self.value, "AgainstTheDarknessModRoll.value"))


@dataclass(frozen=True)
class HeartOfTheWellModRoll:
    """Single rolled prefix or suffix on a Heart of the Well jewel."""

    mod_key: str
    value: float

    def __post_init__(self) -> None:
        object.__setattr__(self, "value", _reject_bool_real(self.value, "HeartOfTheWellModRoll.value"))


@dataclass(frozen=True)
class RareJewelMod:
    """Single explicit modifier on a Standard Rare Jewel."""

    stat_key: str
    value: float
    affix_type: Literal["prefix", "suffix"] = "prefix"
    roll_quality: float = 0.65  # 0.0 (low tier) .. 1.0 (perfect T1)

    def __post_init__(self) -> None:
        object.__setattr__(self, "value", _reject_bool_real(self.value, "RareJewelMod.value"))
        object.__setattr__(self, "roll_quality", _reject_bool_real(self.roll_quality, "RareJewelMod.roll_quality"))


def _sort_node_ids(ids: Iterable[str]) -> list[str]:
    """Deterministic sort placing numeric node IDs in integer order before any non-numeric strings."""
    return sorted(ids, key=lambda x: (0, int(x), "") if x.isdigit() else (1, 0, x))


@dataclass(frozen=True)
class FromNothingJewel:
    """From Nothing (Diamond, Limit: 1, drops Corrupted) — allocates passives in Small (840.0) radius of a Keystone."""

    family: ClassVar[str] = "from_nothing"
    unique_limit: ClassVar[int | None] = 1
    allows_corrupt_implicit: ClassVar[bool] = False

    keystone_name: str
    socket_nid: str
    corrupt_implicit: CorruptImplicit | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "socket_nid", _norm_nid(self.socket_nid))


@dataclass(frozen=True)
class ControlledMetamorphosisJewel:
    """Controlled Metamorphosis (Diamond, Limit: 1) — allocates passives in an annular ring around socket."""

    family: ClassVar[str] = "controlled_metamorphosis"
    unique_limit: ClassVar[int | None] = 1
    allows_corrupt_implicit: ClassVar[bool] = True

    ring_name: str
    socket_nid: str
    all_ele_res_penalty: float
    chaos_res_penalty: float = 0.0
    corrupt_implicit: CorruptImplicit | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "socket_nid", _norm_nid(self.socket_nid))
        object.__setattr__(
            self,
            "all_ele_res_penalty",
            _reject_bool_real(self.all_ele_res_penalty, "ControlledMetamorphosisJewel.all_ele_res_penalty"),
        )
        object.__setattr__(
            self,
            "chaos_res_penalty",
            _reject_bool_real(self.chaos_res_penalty, "ControlledMetamorphosisJewel.chaos_res_penalty"),
        )

    def resistance_deltas(self) -> dict[str, float]:
        """Return elemental & chaos resistance deltas applied by this jewel."""
        return {
            "fire_res": self.all_ele_res_penalty,
            "cold_res": self.all_ele_res_penalty,
            "lightning_res": self.all_ele_res_penalty,
            "chaos_res": self.chaos_res_penalty,
        }


def _validate_time_lost_grant(
    grant: TimeLostGrant,
    *,
    base_type: str,
    expected_target: Literal["small", "notable"] | None,
    is_desecrated: bool,
    mods_dir: Path = _P.MODS_DIR,
) -> tuple[TimeLostModSpec | None, list[str]]:
    """Resolve and validate a single `TimeLostGrant` against the committed PoE2DB 1.0 JSON pool."""
    errors: list[str] = []
    label = "desecrated_mod" if is_desecrated else f"{expected_target}_grants"

    if expected_target is not None and grant.target != expected_target:
        errors.append(
            f"Time-Lost {label} entry {grant.stat_key!r} has target={grant.target!r}, expected {expected_target!r}"
        )

    if not grant.mod_family and not grant.name:
        errors.append(
            f"Time-Lost {label} entry {grant.stat_key!r} must specify PoE2DB mod_family or name for pool validation"
        )
        return None, errors

    specs = get_time_lost_mod_specs(base_type, desecrated_only=is_desecrated, mods_dir=mods_dir)
    candidates = [
        s
        for s in specs
        if (not grant.mod_family or s.mod_family == grant.mod_family)
        and (not grant.name or s.name == grant.name)
        and (not grant.description_match or grant.description_match.casefold() in s.description.casefold())
    ]

    if not candidates:
        pool_kind = "desecrated" if is_desecrated else "explicit"
        errors.append(
            f"Time-Lost {label} entry {grant.stat_key!r} (name={grant.name!r}, mod_family={grant.mod_family!r}) "
            f"not found in Time-Lost_{base_type} {pool_kind} pool"
        )
        return None, errors

    target_matches = [s for s in candidates if s.target == grant.target]
    if not target_matches:
        valid_targets = sorted({s.target for s in candidates})
        errors.append(
            f"Time-Lost {label} entry {grant.stat_key!r} ({grant.name or grant.mod_family}) has target={grant.target!r}, "
            f"but PoE2DB pool specifies target in {valid_targets}"
        )
        return None, errors

    affix_matches = [s for s in target_matches if s.affix_type == grant.affix_type]
    if not affix_matches:
        valid_affixes = sorted({s.affix_type for s in target_matches})
        errors.append(
            f"Time-Lost {label} entry {grant.stat_key!r} ({grant.name or grant.mod_family}) has "
            f"affix_type={grant.affix_type!r}, but PoE2DB pool specifies {valid_affixes}"
        )
        return None, errors

    if len(affix_matches) != 1:
        descs = [f"{s.name}: {s.description}" for s in affix_matches[:4]]
        errors.append(
            f"Time-Lost {label} entry {grant.stat_key!r} ambiguously matches {len(affix_matches)} PoE2DB mods "
            f"({descs}); specify `name` and/or `description_match` to select exactly 1 mod"
        )
        return None, errors

    resolved = affix_matches[0]
    grant_tokens = _tokenize_stat_text(grant.stat_key, is_description=False)
    if not grant_tokens or not (grant_tokens <= resolved.allowed_stat_tokens):
        errors.append(
            f"Time-Lost {label} stat_key={grant.stat_key!r} does not match resolved PoE2DB mod "
            f"'{resolved.name}' ({resolved.description!r}; canonical stat_key={resolved.canonical_stat_key!r})"
        )

    if _is_bad_real(grant.value):
        errors.append(
            f"Time-Lost {label} entry {grant.stat_key!r} ({resolved.name}/{resolved.mod_family}) "
            f"has invalid value {grant.value!r}"
        )
    elif not (resolved.min_val <= grant.value <= resolved.max_val):
        errors.append(
            f"Time-Lost {label} entry {grant.stat_key!r} ({resolved.name}/{resolved.mod_family}) value={grant.value} "
            f"outside PoE2DB 1.0 range [{resolved.min_val}, {resolved.max_val}]"
        )
    elif (
        float(resolved.min_val).is_integer()
        and float(resolved.max_val).is_integer()
        and not float(grant.value).is_integer()
    ):
        errors.append(
            f"Time-Lost {label} entry {grant.stat_key!r} ({resolved.name}/{resolved.mod_family}) value={grant.value} "
            f"must be an integer in [{resolved.min_val:g}, {resolved.max_val:g}]"
        )

    return resolved, errors


@dataclass(frozen=True)
class TimeLostJewel:
    """Time-Lost Jewel (Emerald / Ruby / Sapphire / Diamond; Small / Greater / Grand)."""

    family: ClassVar[str] = "time_lost"
    unique_limit: ClassVar[int | None] = None
    allows_corrupt_implicit: ClassVar[bool] = True

    base_type: Literal["Emerald", "Ruby", "Sapphire", "Diamond"]
    socket_nid: str
    radius_tier: Literal["small", "medium", "large"] = "small"
    small_effect_pct: float = 0.0
    notable_effect_pct: float = 0.0
    small_grants: tuple[TimeLostGrant, ...] = ()
    notable_grants: tuple[TimeLostGrant, ...] = ()
    desecrated_mod: TimeLostGrant | None = None
    has_liquid_contempt_fracture: bool = False
    corrupt_implicit: CorruptImplicit | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "socket_nid", _norm_nid(self.socket_nid))
        object.__setattr__(
            self, "small_effect_pct", _reject_bool_real(self.small_effect_pct, "TimeLostJewel.small_effect_pct")
        )
        object.__setattr__(
            self, "notable_effect_pct", _reject_bool_real(self.notable_effect_pct, "TimeLostJewel.notable_effect_pct")
        )
        object.__setattr__(self, "small_grants", tuple(self.small_grants))
        object.__setattr__(self, "notable_grants", tuple(self.notable_grants))

    @property
    def net_small_effect_pct(self) -> float:
        """Net % effect modifier on Small Passives in Radius (Grand -25% is additive with of Potency)."""
        penalty = GRAND_TIME_LOST_SMALL_EFFECT_PENALTY_PCT if self.radius_tier == "large" else 0.0
        return self.small_effect_pct + penalty

    @property
    def net_notable_effect_pct(self) -> float:
        """Net % effect modifier on Notable Passives in Radius."""
        return self.notable_effect_pct

    @property
    def prefix_count(self) -> int:
        count = 1 if self.radius_tier in ("medium", "large") else 0
        count += sum(1 for g in self.small_grants if g.affix_type == "prefix")
        count += sum(1 for g in self.notable_grants if g.affix_type == "prefix")
        if self.desecrated_mod is not None and self.desecrated_mod.affix_type == "prefix":
            count += 1
        return count

    @property
    def suffix_count(self) -> int:
        count = 0
        if self.small_effect_pct > 0.0:
            count += 1
        if self.notable_effect_pct > 0.0:
            count += 1
        count += sum(1 for g in self.small_grants if g.affix_type == "suffix")
        count += sum(1 for g in self.notable_grants if g.affix_type == "suffix")
        if self.desecrated_mod is not None and self.desecrated_mod.affix_type == "suffix":
            count += 1
        return count

    @property
    def total_explicit_mods(self) -> int:
        return self.prefix_count + self.suffix_count

    def validate_affixes(self, *, mods_dir: Path = _P.MODS_DIR) -> list[str]:
        """Validate base type, radius tier, effect bounds, affix split, and PoE2DB 1.0 mod-pool legality."""
        errors: list[str] = []
        valid_base = self.base_type in TIME_LOST_BASE_TYPES
        if not valid_base:
            errors.append(f"Invalid Time-Lost base_type {self.base_type!r}")
        if self.radius_tier not in TIME_LOST_RADIUS_TIERS:
            errors.append(f"Invalid Time-Lost radius_tier {self.radius_tier!r}")

        lo, hi = TIME_LOST_EFFECT_ROLL_RANGE
        if self.small_effect_pct != 0.0:
            if _is_bad_real(self.small_effect_pct) or not (lo <= float(self.small_effect_pct) <= hi):
                errors.append(f"Time-Lost of Potency small_effect_pct={self.small_effect_pct!r} outside [{lo}, {hi}]")
            elif not float(self.small_effect_pct).is_integer():
                errors.append(
                    f"Time-Lost of Potency small_effect_pct={self.small_effect_pct} must be an integer in [{int(lo)}, {int(hi)}]"
                )
        if self.notable_effect_pct != 0.0:
            if _is_bad_real(self.notable_effect_pct) or not (lo <= float(self.notable_effect_pct) <= hi):
                errors.append(
                    f"Time-Lost of Supremacy notable_effect_pct={self.notable_effect_pct!r} outside [{lo}, {hi}]"
                )
            elif not float(self.notable_effect_pct).is_integer():
                errors.append(
                    f"Time-Lost of Supremacy notable_effect_pct={self.notable_effect_pct} must be an integer in [{int(lo)}, {int(hi)}]"
                )

        p, s = self.prefix_count, self.suffix_count
        total = p + s
        if total > 4:
            errors.append(f"Time-Lost jewel has {total} explicit mods (max 4)")
        if self.has_liquid_contempt_fracture:
            valid_split = (p <= 2 and s <= 2) or (p <= 3 and s <= 1) or (p <= 1 and s <= 3)
            if not valid_split:
                errors.append(f"Time-Lost jewel has illegal fractured affix split {p}P/{s}S")
        else:
            if p > 2 or s > 2:
                errors.append(f"Time-Lost jewel has illegal affix split {p}P/{s}S (max 2P/2S without Liquid Contempt)")

        if valid_base:
            used_families: set[str] = set()
            if self.radius_tier in ("medium", "large"):
                used_families.add("JewelRadiusLargerRadius")
            if self.small_effect_pct > 0.0:
                used_families.add("JewelRadiusSmallNodeEffect")
            if self.notable_effect_pct > 0.0:
                used_families.add("JewelRadiusNotableEffect")

            for grant in self.small_grants:
                spec, g_errs = _validate_time_lost_grant(
                    grant,
                    base_type=self.base_type,
                    expected_target="small",
                    is_desecrated=False,
                    mods_dir=mods_dir,
                )
                errors.extend(g_errs)
                if spec is not None:
                    if spec.mod_family in used_families:
                        errors.append(f"Duplicate Time-Lost mod family {spec.mod_family!r}")
                    used_families.add(spec.mod_family)

            for grant in self.notable_grants:
                spec, g_errs = _validate_time_lost_grant(
                    grant,
                    base_type=self.base_type,
                    expected_target="notable",
                    is_desecrated=False,
                    mods_dir=mods_dir,
                )
                errors.extend(g_errs)
                if spec is not None:
                    if spec.mod_family in used_families:
                        errors.append(f"Duplicate Time-Lost mod family {spec.mod_family!r}")
                    used_families.add(spec.mod_family)

            if self.desecrated_mod is not None:
                spec, g_errs = _validate_time_lost_grant(
                    self.desecrated_mod,
                    base_type=self.base_type,
                    expected_target=None,
                    is_desecrated=True,
                    mods_dir=mods_dir,
                )
                errors.extend(g_errs)
                if spec is not None:
                    if spec.mod_family in used_families:
                        errors.append(f"Duplicate Time-Lost mod family {spec.mod_family!r}")
                    used_families.add(spec.mod_family)

        return errors


@dataclass(frozen=True)
class PrismOfBeliefJewel:
    """Prism of Belief (Diamond, Limit: 1, drops Corrupted) — +(1-3) to Level of a specific Skill."""

    family: ClassVar[str] = "prism_of_belief"
    unique_limit: ClassVar[int | None] = 1
    allows_corrupt_implicit: ClassVar[bool] = False

    skill_name: str
    level_bonus: int
    socket_nid: str
    corrupt_implicit: CorruptImplicit | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "socket_nid", _norm_nid(self.socket_nid))
        if isinstance(self.level_bonus, bool) or not isinstance(self.level_bonus, int):
            raise TypeError(f"PrismOfBeliefJewel.level_bonus must be int, not {type(self.level_bonus).__name__}")
        object.__setattr__(self, "level_bonus", int(self.level_bonus))


@dataclass(frozen=True)
class FleshCrucibleJewel:
    """Flesh Crucible (Diamond, Limit: 1, drops Corrupted) — grants 1 random Keystone with (10-20)% less stat penalty."""

    family: ClassVar[str] = "flesh_crucible"
    unique_limit: ClassVar[int | None] = 1
    allows_corrupt_implicit: ClassVar[bool] = False

    keystone_name: str
    penalty_type: Literal["less_damage", "less_defences", "less_life", "less_mana", "less_ms", "less_spirit"]
    penalty_pct: float
    socket_nid: str
    corrupt_implicit: CorruptImplicit | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "socket_nid", _norm_nid(self.socket_nid))
        object.__setattr__(
            self,
            "penalty_pct",
            _reject_bool_real(self.penalty_pct, "FleshCrucibleJewel.penalty_pct"),
        )

    def penalty_multiplier(self) -> float:
        """Multiplicative factor for the penalized stat (e.g., 15% less -> 0.85)."""
        return 1.0 - self.penalty_pct / 100.0


@dataclass(frozen=True)
class MegalomaniacJewel:
    """Megalomaniac (Diamond, Limit: 1, drops Corrupted) — allocates 2 or 3 distinct anointable Notables."""

    family: ClassVar[str] = "megalomaniac"
    unique_limit: ClassVar[int | None] = 1
    allows_corrupt_implicit: ClassVar[bool] = False

    notables: tuple[str, ...]
    socket_nid: str
    corrupt_implicit: CorruptImplicit | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "socket_nid", _norm_nid(self.socket_nid))
        if not isinstance(self.notables, Sequence) or isinstance(self.notables, (str, bytes, bytearray)):
            raise TypeError(
                f"MegalomaniacJewel.notables must be a sequence of strings, not {type(self.notables).__name__}"
            )
        norm_n: list[str] = []
        for x in self.notables:
            if not isinstance(x, str):
                raise TypeError(f"MegalomaniacJewel.notables elements must be str, not {type(x).__name__}")
            norm_n.append(x)
        object.__setattr__(self, "notables", tuple(norm_n))

    def effective_notables(
        self,
        already_allocated: Iterable[str | int],
        *,
        geom: PassiveTreeGeometry | None = None,
    ) -> tuple[str, ...]:
        """
        Return notables from this Megalomaniac not already allocated on tree or amulet,
        resolving both inputs via canonical notable node IDs (e.g. `"Pure Power"` <-> `"28975"`).
        """
        g = geom if geom is not None else get_default_geometry()
        allocated_nids: set[str] = set()
        for item in already_allocated:
            s = str(item)
            if s in g.nodes and g.nodes[s].get("isNotable"):
                allocated_nids.add(s)
                continue
            try:
                allocated_nids.add(g.resolve_anointable_notable_nid(s))
            except (KeyError, ValueError):
                # Non-anointable or ambiguous bare tree notable name: add all matching notable nids if any
                allocated_nids.update(g.notable_name_to_nids.get(s, ()))

        seen_nids: set[str] = set()
        out: list[str] = []
        for entry in self.notables:
            nid = g.resolve_anointable_notable_nid(entry)
            if nid not in allocated_nids and nid not in seen_nids:
                out.append(entry)
                seen_nids.add(nid)
        return tuple(out)


@dataclass(frozen=True)
class AgainstTheDarknessJewel:
    """Against the Darkness (Time-Lost Diamond, Limit: 1, Small 840.0 radius, 2 active 1.0 mods)."""

    family: ClassVar[str] = "against_the_darkness"
    unique_limit: ClassVar[int | None] = 1
    allows_corrupt_implicit: ClassVar[bool] = True

    socket_nid: str
    mods: tuple[AgainstTheDarknessModRoll, ...]
    corrupt_implicit: CorruptImplicit | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "socket_nid", _norm_nid(self.socket_nid))
        object.__setattr__(self, "mods", tuple(self.mods))


@dataclass(frozen=True)
class HeartOfTheWellJewel:
    """Heart of the Well (Diamond, Limit: 1, exact 2 Desecrated prefixes + 2 Desecrated suffixes)."""

    family: ClassVar[str] = "heart_of_the_well"
    unique_limit: ClassVar[int | None] = 1
    allows_corrupt_implicit: ClassVar[bool] = True

    socket_nid: str
    prefixes: tuple[HeartOfTheWellModRoll, ...] = ()
    suffixes: tuple[HeartOfTheWellModRoll, ...] = ()
    corrupt_implicit: CorruptImplicit | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "socket_nid", _norm_nid(self.socket_nid))
        object.__setattr__(self, "prefixes", tuple(self.prefixes))
        object.__setattr__(self, "suffixes", tuple(self.suffixes))


@dataclass(frozen=True)
class GrandSpectrumJewel:
    """Grand Spectrum (Ruby / Emerald / Sapphire, Limit: 3 total across all variants).

    PoE2 1.0 per-socketed-Grand-Spectrum bonuses (`Jewels.txt`, `Ruby.txt`, `Emerald.txt`, `Sapphire.txt`,
    PoB2 `Data/Uniques/jewel.lua:45-64`):
    - ``ruby``: +2% increased Maximum Life (`inc_life`)
    - ``emerald``: +2% increased Spirit (`inc_spirit`)
    - ``sapphire``: +6% to all Elemental Resistances (`all_ele_res`)
    """

    family: ClassVar[str] = "grand_spectrum"
    unique_limit: ClassVar[int | None] = GRAND_SPECTRUM_LIMIT
    allows_corrupt_implicit: ClassVar[bool] = True

    variant: Literal["ruby", "emerald", "sapphire"]
    socket_nid: str
    corrupt_implicit: CorruptImplicit | str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "variant", str(self.variant).strip().lower())
        object.__setattr__(self, "socket_nid", _norm_nid(self.socket_nid))


@dataclass(frozen=True)
class TheAdornedJewel:
    """The Adorned (Diamond, Limit: 1, drops Corrupted) — boosts Corrupted Magic OR cultivated Corrupted Rare jewels.

    PoE2 1.0.0 rework (`data/poe2db_1.0/The_Adorned.txt:357-363`, `uniques_1.0.json` `cultivated_pool`):
    - Base (`is_cultivated=False`): `(13-127)%` increased Effect of Jewel Socket Passive Skills containing Corrupted Magic Jewels.
    - Cultivated (`is_cultivated=True`): **replaces** the Magic line with `(3-29)%` increased Effect of Jewel Socket
      Passive Skills containing Corrupted Rare Jewels + one of 9 random penalty/bonus rolls in `[-30, 30]`.
    """

    family: ClassVar[str] = "the_adorned"
    unique_limit: ClassVar[int | None] = 1
    allows_corrupt_implicit: ClassVar[bool] = False

    effect_pct: float
    socket_nid: str
    corrupt_implicit: CorruptImplicit | None = None
    rare_effect_pct: float = 0.0
    is_cultivated: bool = False
    cultivated_penalty_key: str | None = None
    cultivated_penalty_value: float = 0.0

    def __post_init__(self) -> None:
        object.__setattr__(self, "effect_pct", _reject_bool_real(self.effect_pct, "TheAdornedJewel.effect_pct"))
        object.__setattr__(
            self, "rare_effect_pct", _reject_bool_real(self.rare_effect_pct, "TheAdornedJewel.rare_effect_pct")
        )
        object.__setattr__(self, "socket_nid", _norm_nid(self.socket_nid))
        object.__setattr__(self, "is_cultivated", bool(self.is_cultivated))
        if self.cultivated_penalty_key is not None:
            object.__setattr__(self, "cultivated_penalty_key", str(self.cultivated_penalty_key).strip().lower())
        object.__setattr__(
            self,
            "cultivated_penalty_value",
            _reject_bool_real(self.cultivated_penalty_value, "TheAdornedJewel.cultivated_penalty_value"),
        )


@dataclass(frozen=True)
class HeroicTragedyJewel:
    """Heroic Tragedy (Timeless Jewel, Limit: 1 Historic, Very Large 1260.0 radius, Kalguur leaders)."""

    family: ClassVar[str] = "heroic_tragedy"
    unique_limit: ClassVar[int | None] = 1
    limited_to_group: ClassVar[str | None] = HISTORIC_LIMIT_GROUP
    allows_corrupt_implicit: ClassVar[bool] = True

    leader: str
    seed: int
    socket_nid: str
    corrupt_implicit: CorruptImplicit | None = None

    def __post_init__(self) -> None:
        if isinstance(self.seed, bool) or not isinstance(self.seed, int):
            raise TypeError(f"HeroicTragedyJewel.seed must be int, not {type(self.seed).__name__}")
        raw_l = str(self.leader).strip()
        canon_l = next((k for k in HEROIC_TRAGEDY_LEADERS if k.casefold() == raw_l.casefold()), raw_l)
        object.__setattr__(self, "leader", canon_l)
        object.__setattr__(self, "socket_nid", _norm_nid(self.socket_nid))

    @property
    def keystone_name(self) -> str:
        return HEROIC_TRAGEDY_LEADERS[self.leader]

    @property
    def keystone_effects(self) -> tuple[str, ...]:
        return HEROIC_TRAGEDY_LEADER_EFFECTS[self.leader]


@dataclass(frozen=True)
class UndyingHateDesecratedRoll:
    """One rolled desecrated modifier on an `UndyingHateJewel` (up to 4 from the 18-mod pool)."""

    mod_key: str
    value: float

    def __post_init__(self) -> None:
        object.__setattr__(self, "mod_key", str(self.mod_key).strip().lower())
        object.__setattr__(self, "value", _reject_bool_real(self.value, "UndyingHateDesecratedRoll.value"))


@dataclass(frozen=True)
class UndyingHateJewel:
    """Undying Hate (Timeless Jewel, Limit: 1 Historic, Very Large 1260.0 radius, Abyssal leaders + <=4 desecrated mods)."""

    family: ClassVar[str] = "undying_hate"
    unique_limit: ClassVar[int | None] = 1
    limited_to_group: ClassVar[str | None] = HISTORIC_LIMIT_GROUP
    allows_corrupt_implicit: ClassVar[bool] = True

    leader: str
    seed: int
    socket_nid: str
    desecrated_mods: tuple[UndyingHateDesecratedRoll, ...] = ()
    corrupt_implicit: CorruptImplicit | None = None
    override_names: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if isinstance(self.seed, bool) or not isinstance(self.seed, int):
            raise TypeError(f"UndyingHateJewel.seed must be int, not {type(self.seed).__name__}")
        raw_l = str(self.leader).strip()
        canon_l = next((k for k in UNDYING_HATE_LEADERS if k.casefold() == raw_l.casefold()), raw_l)
        object.__setattr__(self, "leader", canon_l)
        object.__setattr__(self, "socket_nid", _norm_nid(self.socket_nid))
        object.__setattr__(self, "desecrated_mods", tuple(self.desecrated_mods))
        if not isinstance(self.override_names, Sequence) or isinstance(self.override_names, (str, bytes, bytearray)):
            raise TypeError(
                f"UndyingHateJewel.override_names must be a sequence of strings, not {type(self.override_names).__name__}"
            )
        norm_ovs: list[str] = []
        for x in self.override_names:
            if not isinstance(x, str):
                raise TypeError(f"UndyingHateJewel.override_names elements must be str, not {type(x).__name__}")
            xs = x.strip()
            if xs:
                norm_ovs.append(xs)
        object.__setattr__(self, "override_names", tuple(norm_ovs))

    @property
    def keystone_name(self) -> str:
        return UNDYING_HATE_LEADERS[self.leader]

    @property
    def keystone_effects(self) -> tuple[str, ...]:
        return UNDYING_HATE_LEADER_EFFECTS[self.leader]


@dataclass(frozen=True)
class VoicesJewel:
    """Voices (Sapphire, Limit: 1, drops Corrupted) — allocates 2, 3, or 4 Sinister Jewel sockets."""

    family: ClassVar[str] = "voices"
    unique_limit: ClassVar[int | None] = 1
    allows_corrupt_implicit: ClassVar[bool] = False

    sinister_sockets: int
    socket_nid: str
    allocated_sinister_sockets: tuple[str, ...] = ()
    corrupt_implicit: CorruptImplicit | None = None

    def __post_init__(self) -> None:
        if isinstance(self.sinister_sockets, bool) or not isinstance(self.sinister_sockets, int):
            raise TypeError(f"VoicesJewel.sinister_sockets must be int, not {type(self.sinister_sockets).__name__}")
        object.__setattr__(self, "socket_nid", _norm_nid(self.socket_nid))
        raw_alloc = self.allocated_sinister_sockets
        if not isinstance(raw_alloc, Sequence) or isinstance(raw_alloc, (str, bytes, bytearray)):
            raise TypeError(
                f"VoicesJewel.allocated_sinister_sockets must be a sequence of node IDs, not {type(raw_alloc).__name__}"
            )
        norm_alloc: list[str] = []
        for x in raw_alloc:
            if isinstance(x, bool) or not isinstance(x, (str, int)):
                raise TypeError(
                    f"VoicesJewel.allocated_sinister_sockets elements must be str or int, not {type(x).__name__}"
                )
            norm_alloc.append(_norm_nid(x))
        object.__setattr__(self, "allocated_sinister_sockets", tuple(norm_alloc))

    def effective_sinister_sockets(self) -> tuple[str, ...]:
        """Return the Sinister Jewel socket IDs allocated by this `VoicesJewel` in official tree slot order."""
        if (
            isinstance(self.sinister_sockets, bool)
            or not isinstance(self.sinister_sockets, int)
            or self.sinister_sockets not in VOICES_SOCKET_VARIANTS
        ):
            return ()
        if self.allocated_sinister_sockets:
            if (
                len(self.allocated_sinister_sockets) != self.sinister_sockets
                or len(set(self.allocated_sinister_sockets)) != self.sinister_sockets
                or any(snid not in SINISTER_JEWEL_SOCKET_IDS for snid in self.allocated_sinister_sockets)
            ):
                return ()
            return self.allocated_sinister_sockets
        return SINISTER_JEWEL_SOCKET_ORDER[: self.sinister_sockets]


@dataclass(frozen=True)
class SplitPersonalityJewel:
    """Split Personality (Ruby, Limit: 1, drops Corrupted) — allows allocating from another class's starting point."""

    family: ClassVar[str] = "split_personality"
    unique_limit: ClassVar[int | None] = 1
    allows_corrupt_implicit: ClassVar[bool] = False

    starting_class: str
    socket_nid: str
    corrupt_implicit: CorruptImplicit | None = None

    def __post_init__(self) -> None:
        raw_c = str(self.starting_class).strip()
        canon_c = next((k for k in SPLIT_PERSONALITY_CLASS_ROOTS if k.casefold() == raw_c.casefold()), raw_c)
        object.__setattr__(self, "starting_class", canon_c)
        object.__setattr__(self, "socket_nid", _norm_nid(self.socket_nid))

    @property
    def starting_root_nid(self) -> str:
        return SPLIT_PERSONALITY_CLASS_ROOTS[self.starting_class]


@dataclass(frozen=True)
class PaleSovereignsDemandJewel:
    """Pale Sovereign's Demand (Diamond, Limit: 1) — grants 1 Lesser, 1 Moderate, and 0-1 Greater Affinity."""

    family: ClassVar[str] = "pale_sovereigns_demand"
    unique_limit: ClassVar[int | None] = 1
    allows_corrupt_implicit: ClassVar[bool] = True

    lesser_affinity: str
    moderate_affinity: str
    socket_nid: str
    greater_affinity: str | None = None
    corrupt_implicit: CorruptImplicit | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "lesser_affinity", str(self.lesser_affinity).strip().lower())
        object.__setattr__(self, "moderate_affinity", str(self.moderate_affinity).strip().lower())
        object.__setattr__(self, "socket_nid", _norm_nid(self.socket_nid))
        if self.greater_affinity is not None:
            ga = str(self.greater_affinity).strip().lower()
            object.__setattr__(self, "greater_affinity", ga if ga else None)

    @property
    def active_affinities(self) -> tuple[str, ...]:
        if self.greater_affinity is not None:
            return (self.lesser_affinity, self.moderate_affinity, self.greater_affinity)
        return (self.lesser_affinity, self.moderate_affinity)


@dataclass(frozen=True)
class StandardRareJewel:
    """Standard Rare (or Corrupted Magic) Jewel (Emerald / Ruby / Sapphire, <=4 explicit mods + optional corrupt implicit)."""

    family: ClassVar[str] = "standard_rare"
    unique_limit: ClassVar[int | None] = None
    allows_corrupt_implicit: ClassVar[bool] = True

    base_type: Literal["Emerald", "Ruby", "Sapphire"]
    socket_nid: str
    mods: tuple[RareJewelMod, ...] = ()
    has_liquid_contempt_fracture: bool = False
    corrupt_implicit: CorruptImplicit | None = None
    is_corrupted: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "socket_nid", _norm_nid(self.socket_nid))
        object.__setattr__(self, "mods", tuple(self.mods))
        object.__setattr__(self, "is_corrupted", bool(self.is_corrupted))


Jewel = (
    FromNothingJewel
    | ControlledMetamorphosisJewel
    | TimeLostJewel
    | PrismOfBeliefJewel
    | FleshCrucibleJewel
    | MegalomaniacJewel
    | AgainstTheDarknessJewel
    | HeartOfTheWellJewel
    | GrandSpectrumJewel
    | TheAdornedJewel
    | HeroicTragedyJewel
    | UndyingHateJewel
    | VoicesJewel
    | SplitPersonalityJewel
    | PaleSovereignsDemandJewel
    | StandardRareJewel
)


# ---------------------------------------------------------------------------
# Validation & Evaluation Result Dataclasses
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DisconnectedAllocationReport:
    """Verification report for disconnected passive allocations (From Nothing / Controlled Metamorphosis)."""

    valid: bool
    passive_point_cost: int
    unlocked_nodes: frozenset[str]
    illegal_nodes: frozenset[str]
    chained_nodes: frozenset[str]
    errors: tuple[str, ...]


@dataclass(frozen=True)
class TimeLostEvaluation:
    """Exact radius-scaled effect delta + per-node grants for a Time-Lost Jewel."""

    small_count: int
    notable_count: int
    small_nodes: frozenset[str]
    notable_nodes: frozenset[str]
    net_small_effect_pct: float
    net_notable_effect_pct: float
    scaled_stat_deltas: dict[str, float]
    grant_stat_deltas: dict[str, float]
    total_stat_deltas: dict[str, float]


@dataclass(frozen=True)
class AgainstTheDarknessEvaluation:
    """Exact Small-radius (840.0) count-scaled bonuses for an Against the Darkness jewel."""

    small_count: int
    notable_count: int
    small_nodes: frozenset[str]
    notable_nodes: frozenset[str]
    stat_totals: dict[str, float]


@dataclass(frozen=True)
class MegalomaniacEvaluation:
    """Deduplicated Megalomaniac evaluation resolved by canonical node IDs against tree & amulet notables."""

    newly_granted_notables: tuple[str, ...]
    duplicate_notables: tuple[str, ...]
    newly_granted_nids: tuple[str, ...]
    duplicate_nids: tuple[str, ...]
    stat_totals: dict[str, float]


@dataclass(frozen=True)
class HeroicTragedyEvaluation:
    """Deterministic Very Large (1260.0) conquered-radius, notable replacements & keystone conversion for `HeroicTragedyJewel`."""

    leader: str
    seed: int
    conquered_small_nodes: frozenset[str]
    conquered_attribute_nodes: frozenset[str]
    conquered_notable_nodes: frozenset[str]
    conquered_keystone_nodes: frozenset[str]
    converted_keystone: str | None
    converted_keystone_effects: tuple[str, ...]
    replaced_notables: dict[str, str] = field(default_factory=dict)
    stat_totals: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class UndyingHateEvaluation:
    """Deterministic Very Large (1260.0) conquered-radius, Tribute, overrides, keystone & mod totals for `UndyingHateJewel`."""

    leader: str
    seed: int
    conquered_small_nodes: frozenset[str]
    conquered_attribute_nodes: frozenset[str]
    conquered_notable_nodes: frozenset[str]
    conquered_keystone_nodes: frozenset[str]
    converted_keystone: str | None
    converted_keystone_effects: tuple[str, ...]
    stat_totals: dict[str, float]
    replaced_notables: dict[str, str] = field(default_factory=dict)
    override_placements: dict[str, str] = field(default_factory=dict)
    total_tribute: int = 0


@dataclass(frozen=True)
class VoicesEvaluation:
    """Sinister Jewel socket expansion report for `VoicesJewel`."""

    sinister_sockets: int
    socket_nid: str
    unlocked_socket_nids: frozenset[str]


@dataclass(frozen=True)
class SplitPersonalityEvaluation:
    """Cross-class starting-point reachability report for `SplitPersonalityJewel`."""

    starting_class: str
    unlocked_root_nid: str
    socket_nid: str
    reachable_allocated_nodes: frozenset[str]
    shortest_path_to_socket: int | None


@dataclass(frozen=True)
class PaleSovereignEvaluation:
    """Evaluated PoE2 1.0.1 Affinity bonuses (Hotfix 1 & 3 compliant) for `PaleSovereignsDemandJewel`."""

    tag_counts: dict[str, int]
    active_bonus_lines: tuple[str, ...]
    stat_totals: dict[str, float]
    unparsed_bonus_lines: tuple[str, ...]


@dataclass(frozen=True)
class JewelLoadoutValidation:
    """Full loadout legality, uniqueness, socket, geometry, and price-tier report."""

    valid: bool
    tier: str
    total_price_div: float
    per_jewel_prices: tuple[float, ...]
    errors: tuple[str, ...]
    disconnected_report: DisconnectedAllocationReport | None = None


# ---------------------------------------------------------------------------
# Exact PoE2 1.0 Passive Tree Geometry Engine
# ---------------------------------------------------------------------------


def _is_radius_globally_excluded(node: Mapping[str, object]) -> bool:
    """Universal exclusions for all passive-tree jewel radius queries."""
    return bool(
        node.get("ascendancyId")
        or node.get("isMastery")
        or node.get("isOnlyImage")
        or node.get("isBlighted")
        or node.get("classStartIndex") is not None
        or (
            not str(node.get("name") or "").strip()
            and not node.get("stats")
            and not node.get("in")
            and not node.get("out")
        )
    )


def _is_selectable_attribute_passive(node: Mapping[str, object]) -> bool:
    """Return True iff `node` is a selectable Attribute travel passive (`isGenericAttribute`).

    Per PoE2 1.0 `Keywords.txt:2708-2711` and PoB2 `CalcSetup.lua:225-231, 394` / `ModParser.lua:7209`,
    selectable Attribute passives are NOT Small Passive Skills and are distinct from both Small and
    Notable passives while remaining geographically reachable for non-type-scoped radius mechanics
    (`From Nothing`, `Controlled Metamorphosis`) and explicit Attribute-passive-targeted mods.
    """
    return node.get("isGenericAttribute") is True


def _satisfies_unlock_constraint(
    node: Mapping[str, object],
    *,
    ascendancy_id: str = "",
    unlocked_nodes: frozenset[str] = frozenset(),
) -> bool:
    """Return True iff `node` has no `unlockConstraint` or the build satisfies its requirements."""
    uc = node.get("unlockConstraint")
    if not uc or not isinstance(uc, Mapping):
        return True
    req_asc = uc.get("ascendancy")
    if req_asc and str(req_asc) != ascendancy_id:
        return False
    req_nodes = uc.get("nodes") or ()
    return all(str(rn) in unlocked_nodes for rn in req_nodes)


class PassiveTreeGeometry:
    """Fast, cached PoE2 1.0 `(x, y)` passive-tree geometry index built from `tree-1.0.0.json`."""

    def __init__(self, tree_path: Path = _P.TREE_JSON, *, raw_tree: Mapping[str, object] | None = None) -> None:
        raw = raw_tree if raw_tree is not None else json.loads(tree_path.read_text(encoding="utf-8"))
        raw_nodes = raw["nodes"]
        assert isinstance(raw_nodes, dict)

        self.nodes: dict[str, dict] = {str(nid): n for nid, n in raw_nodes.items() if str(nid).isdigit()}
        self.coords: dict[str, tuple[float, float]] = {
            nid: (float(n["x"]), float(n["y"])) for nid, n in self.nodes.items() if "x" in n and "y" in n
        }

        # Undirected adjacency (for chaining diagnostics on disconnected allocations)
        adj_sets: dict[str, set[str]] = {nid: set() for nid in self.nodes}
        for nid, n in self.nodes.items():
            for nb in [*(n.get("in") or ()), *(n.get("out") or ())]:
                nb_s = str(nb)
                if nb_s in adj_sets:
                    adj_sets[nid].add(nb_s)
                    adj_sets[nb_s].add(nid)
        self.adj: dict[str, frozenset[str]] = {nid: frozenset(nbs) for nid, nbs in adj_sets.items()}

        # Regular Jewel Sockets (66 regular sockets; excludes ascendancyId socket 17788)
        self.regular_jewel_sockets: frozenset[str] = frozenset(
            nid
            for nid, n in self.nodes.items()
            if n.get("isJewelSocket") is True and not n.get("ascendancyId") and nid not in ASCENDANCY_SOCKET_IDS
        )
        # 5 Sinister Jewel Sockets (subset of regular sockets unlocked via `Voices`)
        self.sinister_jewel_sockets: frozenset[str] = frozenset(
            nid
            for nid in self.regular_jewel_sockets
            if nid in SINISTER_JEWEL_SOCKET_IDS or "sinister" in str(self.nodes[nid].get("name", "")).lower()
        )

        # Keystones (38 total)
        self.keystones: dict[str, dict] = {nid: n for nid, n in self.nodes.items() if n.get("isKeystone") is True}
        self.keystone_name_to_nid: dict[str, str] = {
            str(n["name"]): nid for nid, n in self.keystones.items() if n.get("name")
        }
        self._keystone_lower_to_nid: dict[str, str] = {
            name.casefold(): nid for name, nid in self.keystone_name_to_nid.items()
        }
        self.keystone_nid_to_name: dict[str, str] = {
            nid: str(n["name"]) for nid, n in self.keystones.items() if n.get("name")
        }

        # Anointable Notables (958 total, including 17 isBlighted).
        # Verified in `tree-1.0.0.json`: all class starting-area notables (hop dist <= 5) already omit `recipe`.
        self.anointable_notables: dict[str, dict] = {
            nid: n
            for nid, n in self.nodes.items()
            if n.get("isNotable") is True and not n.get("ascendancyId") and bool(n.get("recipe"))
        }
        self.blighted_notables: frozenset[str] = frozenset(
            nid for nid, n in self.anointable_notables.items() if n.get("isBlighted") is True
        )
        name_to_nids: dict[str, list[str]] = {}
        for nid in sorted(self.anointable_notables, key=int):
            name = str(self.anointable_notables[nid].get("name", ""))
            if name:
                name_to_nids.setdefault(name, []).append(nid)
        self.notable_name_to_nids: dict[str, tuple[str, ...]] = {
            name: tuple(nids) for name, nids in name_to_nids.items()
        }
        self.anointable_notable_names: frozenset[str] = frozenset(self.notable_name_to_nids)
        self.ambiguous_anointable_notable_names: frozenset[str] = frozenset(
            name for name, nids in self.notable_name_to_nids.items() if len(nids) > 1
        )

        # Track unlockConstraint-gated nodes (e.g., Oracle Druid1 + 5571 node 40511)
        self.constrained_nodes: frozenset[str] = frozenset(
            nid for nid, n in self.nodes.items() if bool(n.get("unlockConstraint"))
        )

        # Pre-classified non-excluded candidate pools for fast Euclidean radius queries.
        # Constrained nodes are segregated so they are excluded by default and only included
        # when the caller satisfies their `unlockConstraint` or explicitly passes `eligible_nodes`.
        # Selectable Attribute travel passives (`isGenericAttribute`) are segregated out of
        # `smalls` per PoE2 1.0 `Keywords.txt:2708-2711` & PoB2 `CalcSetup.lua:225-231, 394`
        # so Small Passive Skill effects/grants never touch them, while geographic radius mechanics
        # (`From Nothing`, `Controlled Metamorphosis`, explicit Attribute-target mods) still reach them.
        smalls: list[str] = []
        attributes: list[str] = []
        notables: list[str] = []
        constrained_smalls: list[str] = []
        constrained_attributes: list[str] = []
        constrained_notables: list[str] = []
        ks_candidates: list[str] = []
        socket_candidates: list[str] = []
        for nid, n in self.nodes.items():
            if nid not in self.coords or _is_radius_globally_excluded(n):
                continue
            is_constrained = bool(n.get("unlockConstraint"))
            if n.get("isKeystone") is True:
                ks_candidates.append(nid)
            elif n.get("isJewelSocket") is True:
                if nid not in ASCENDANCY_SOCKET_IDS and nid not in ALL_SINISTER_JEWEL_SOCKET_IDS:
                    socket_candidates.append(nid)
            elif n.get("isNotable") is True:
                if is_constrained:
                    constrained_notables.append(nid)
                else:
                    notables.append(nid)
            elif _is_selectable_attribute_passive(n):
                if is_constrained:
                    constrained_attributes.append(nid)
                else:
                    attributes.append(nid)
            else:
                if is_constrained:
                    constrained_smalls.append(nid)
                else:
                    smalls.append(nid)

        self.small_passives: frozenset[str] = frozenset(smalls)
        self.attribute_passives: frozenset[str] = frozenset(attributes)
        self.notable_passives: frozenset[str] = frozenset(notables)
        self.all_small_passives: frozenset[str] = frozenset(smalls + constrained_smalls)
        self.all_attribute_passives: frozenset[str] = frozenset(attributes + constrained_attributes)
        self.all_notable_passives: frozenset[str] = frozenset(notables + constrained_notables)

        # Compact coordinate tuples for tight inner-loop scans
        self._small_xy: tuple[tuple[str, float, float], ...] = tuple(
            (nid, self.coords[nid][0], self.coords[nid][1]) for nid in sorted(smalls, key=int)
        )
        self._attribute_xy: tuple[tuple[str, float, float], ...] = tuple(
            (nid, self.coords[nid][0], self.coords[nid][1]) for nid in sorted(attributes, key=int)
        )
        self._notable_xy: tuple[tuple[str, float, float], ...] = tuple(
            (nid, self.coords[nid][0], self.coords[nid][1]) for nid in sorted(notables, key=int)
        )
        self._constrained_small_xy: tuple[tuple[str, float, float], ...] = tuple(
            (nid, self.coords[nid][0], self.coords[nid][1]) for nid in sorted(constrained_smalls, key=int)
        )
        self._constrained_attribute_xy: tuple[tuple[str, float, float], ...] = tuple(
            (nid, self.coords[nid][0], self.coords[nid][1]) for nid in sorted(constrained_attributes, key=int)
        )
        self._constrained_notable_xy: tuple[tuple[str, float, float], ...] = tuple(
            (nid, self.coords[nid][0], self.coords[nid][1]) for nid in sorted(constrained_notables, key=int)
        )
        self._keystone_xy: tuple[tuple[str, float, float], ...] = tuple(
            (nid, self.coords[nid][0], self.coords[nid][1]) for nid in sorted(ks_candidates, key=int)
        )
        self._socket_xy: tuple[tuple[str, float, float], ...] = tuple(
            (nid, self.coords[nid][0], self.coords[nid][1]) for nid in sorted(socket_candidates, key=int)
        )

        # Per-instance query caches (for default unconstrained queries)
        self._annulus_cache: dict[tuple[str, float, float, bool, bool, bool, bool, bool], frozenset[str]] = {}

    # -- Lookup helpers --

    def resolve_keystone_nid(self, keystone_name_or_nid: str | int) -> str:
        """Resolve a keystone display name or numeric node ID to its canonical string node ID."""
        key = str(keystone_name_or_nid)
        if key in self.keystones:
            return key
        if key in self.keystone_name_to_nid:
            return self.keystone_name_to_nid[key]
        lowered = key.casefold()
        if lowered in self._keystone_lower_to_nid:
            return self._keystone_lower_to_nid[lowered]
        raise KeyError(f"Unknown PoE2 1.0 keystone: {keystone_name_or_nid!r}")

    def canonical_keystone_name(self, keystone_name_or_nid: str | int) -> str:
        """Resolve any accepted keystone name (case-insensitive) or node ID to its canonical display name."""
        nid = self.resolve_keystone_nid(keystone_name_or_nid)
        return self.keystone_nid_to_name[nid]

    def resolve_anointable_notable_nid(self, name_or_nid: str | int) -> str:
        """
        Resolve an anointable notable display name or numeric node ID to its canonical node ID.
        Raises `ValueError` for ambiguous duplicate display names (e.g. `Devastation`, `Strike True`)
        and `KeyError` for non-anointable or unknown notables.
        """
        key = str(name_or_nid)
        if key in self.anointable_notables:
            return key
        nids = self.notable_name_to_nids.get(key)
        if nids is None:
            raise KeyError(f"Notable {name_or_nid!r} is not an anointable notable (missing recipe in tree-1.0.0.json)")
        if len(nids) > 1:
            raise ValueError(
                f"Ambiguous notable display name {name_or_nid!r} matches multiple anointable node IDs {nids}; "
                "pass an explicit node ID to disambiguate"
            )
        return nids[0]

    def is_regular_jewel_socket(self, nid: str | int) -> bool:
        return str(nid) in self.regular_jewel_sockets

    def is_sinister_jewel_socket(self, nid: str | int) -> bool:
        return str(nid) in self.sinister_jewel_sockets

    def is_anointable_notable(self, name_or_nid: str | int) -> bool:
        key = str(name_or_nid)
        return key in self.anointable_notable_names or key in self.anointable_notables

    def is_small_passive(self, nid: str | int) -> bool:
        return str(nid) in self.all_small_passives

    def is_attribute_passive(self, nid: str | int) -> bool:
        return str(nid) in self.all_attribute_passives

    def is_notable_passive(self, nid: str | int) -> bool:
        return str(nid) in self.all_notable_passives

    def distance_sq(self, nid_a: str | int, nid_b: str | int) -> float:
        ax, ay = self.coords[str(nid_a)]
        bx, by = self.coords[str(nid_b)]
        dx = ax - bx
        dy = ay - by
        return dx * dx + dy * dy

    def distance(self, nid_a: str | int, nid_b: str | int) -> float:
        return math.sqrt(self.distance_sq(nid_a, nid_b))

    # -- Core Euclidean radius & ring queries --

    def nodes_in_annulus(
        self,
        center_nid: str | int,
        base_inner: float,
        base_outer: float,
        *,
        include_small: bool = True,
        include_attribute: bool | None = None,
        include_notable: bool = True,
        include_keystone: bool = False,
        include_jewel_socket: bool = False,
        ascendancy_id: str = "",
        unlocked_nodes: Iterable[str | int] = (),
        eligible_nodes: Iterable[str | int] | None = None,
    ) -> frozenset[str]:
        """
        Return all non-excluded passive node IDs satisfying:
            (base_inner * 0.84)^2 <= (nx - cx)^2 + (ny - cy)^2 <= (base_outer * 0.84)^2

        Exclusions always applied: center node, ascendancyId, isMastery, isOnlyImage, isBlighted,
        classStartIndex. Nodes with `unlockConstraint` are excluded by default unless their
        constraint is satisfied by `(ascendancy_id, unlocked_nodes)` or explicitly present in
        `eligible_nodes` (e.g., `TreeGraph.eff_nodes`).

        `include_attribute`: controls selectable Attribute travel passives (`isGenericAttribute`).
        When omitted (`None`), defaults to `True` for full geographic passive queries
        (`include_small=True` and `include_notable=True`) and `False` for type-scoped queries
        (such as `include_small=True, include_notable=False` querying genuine Small Passive Skills).
        """
        cid = str(center_nid)
        if cid not in self.coords:
            raise KeyError(f"Unknown passive tree node ID with coordinates: {center_nid!r}")
        if cid in ALL_SINISTER_JEWEL_SOCKET_IDS:
            return frozenset()

        unlocked_set = frozenset(str(n) for n in unlocked_nodes)
        eligible_set = frozenset(str(n) for n in eligible_nodes) if eligible_nodes is not None else None
        use_default_cache = not ascendancy_id and not unlocked_set and eligible_set is None
        inc_attr = (
            (bool(include_small) and bool(include_notable)) if include_attribute is None else bool(include_attribute)
        )

        cache_key = (
            cid,
            float(base_inner),
            float(base_outer),
            bool(include_small),
            inc_attr,
            bool(include_notable),
            bool(include_keystone),
            bool(include_jewel_socket),
        )
        if use_default_cache:
            cached = self._annulus_cache.get(cache_key)
            if cached is not None:
                return cached

        sup_cache = self.__dict__.setdefault("_annulus_superset_cache", {})
        sup = sup_cache.get(cache_key)
        if sup is None:
            cx, cy = self.coords[cid]
            eff_inner = base_inner * JEWEL_DISTANCE_MULTIPLIER_1_0
            eff_outer = base_outer * JEWEL_DISTANCE_MULTIPLIER_1_0
            inner_sq = eff_inner * eff_inner
            outer_sq = eff_outer * eff_outer

            base_pools: list[tuple[tuple[str, float, float], ...]] = []
            constrained_pools: list[tuple[tuple[str, float, float], ...]] = []
            if include_small:
                base_pools.append(self._small_xy)
                constrained_pools.append(self._constrained_small_xy)
            if inc_attr:
                base_pools.append(self._attribute_xy)
                constrained_pools.append(self._constrained_attribute_xy)
            if include_notable:
                base_pools.append(self._notable_xy)
                constrained_pools.append(self._constrained_notable_xy)
            if include_keystone:
                base_pools.append(self._keystone_xy)
            if include_jewel_socket:
                base_pools.append(self._socket_xy)

            base_hits_s: set[str] = set()
            for pool in base_pools:
                for nid, nx, ny in pool:
                    if nid == cid:
                        continue
                    dx = nx - cx
                    dy = ny - cy
                    d2 = dx * dx + dy * dy
                    if inner_sq <= d2 <= outer_sq:
                        base_hits_s.add(nid)

            constrained_hits_s: set[str] = set()
            for pool in constrained_pools:
                for nid, nx, ny in pool:
                    if nid == cid:
                        continue
                    dx = nx - cx
                    dy = ny - cy
                    d2 = dx * dx + dy * dy
                    if inner_sq <= d2 <= outer_sq:
                        constrained_hits_s.add(nid)

            sup = (frozenset(base_hits_s), frozenset(constrained_hits_s))
            sup_cache[cache_key] = sup

        base_hits, constrained_hits = sup
        if use_default_cache:
            self._annulus_cache[cache_key] = base_hits
            return base_hits

        if eligible_set is not None:
            return (base_hits & eligible_set) | (constrained_hits & eligible_set)

        hits = set(base_hits)
        for nid in constrained_hits:
            if _satisfies_unlock_constraint(self.nodes[nid], ascendancy_id=ascendancy_id, unlocked_nodes=unlocked_set):
                hits.add(nid)
        return frozenset(hits)

    def nodes_in_circle(
        self,
        center_nid: str | int,
        radius_name: str,
        *,
        include_small: bool = True,
        include_attribute: bool | None = None,
        include_notable: bool = True,
        include_keystone: bool = False,
        include_jewel_socket: bool = False,
        ascendancy_id: str = "",
        unlocked_nodes: Iterable[str | int] = (),
        eligible_nodes: Iterable[str | int] | None = None,
        baryanic_leylines: bool = False,
    ) -> frozenset[str]:
        """Return passive node IDs inside a PoE2 1.0 circular jewel radius (`small` | `medium` | `large`)."""
        radii_tbl = BARYANIC_LEYLINES_TIME_LOST_BASE_RADII if baryanic_leylines else CIRCLE_BASE_RADII
        if radius_name not in radii_tbl:
            raise ValueError(f"Unknown circle radius {radius_name!r}; expected one of {sorted(radii_tbl)}")
        base_inner, base_outer = radii_tbl[radius_name]
        return self.nodes_in_annulus(
            center_nid,
            base_inner,
            base_outer,
            include_small=include_small,
            include_attribute=include_attribute,
            include_notable=include_notable,
            include_keystone=include_keystone,
            include_jewel_socket=include_jewel_socket,
            ascendancy_id=ascendancy_id,
            unlocked_nodes=unlocked_nodes,
            eligible_nodes=eligible_nodes,
        )

    def nodes_in_ring(
        self,
        socket_nid: str | int,
        ring_name: str,
        *,
        include_small: bool = True,
        include_attribute: bool | None = None,
        include_notable: bool = True,
        include_keystone: bool = False,
        include_jewel_socket: bool = False,
        ascendancy_id: str = "",
        unlocked_nodes: Iterable[str | int] = (),
        eligible_nodes: Iterable[str | int] | None = None,
    ) -> frozenset[str]:
        """Return passive node IDs inside one of the 8 Controlled Metamorphosis annular rings."""
        if ring_name not in CONTROLLED_METAMORPHOSIS_BASE_RINGS:
            raise ValueError(
                f"Unknown Controlled Metamorphosis ring {ring_name!r}; "
                f"expected one of {sorted(CONTROLLED_METAMORPHOSIS_BASE_RINGS)}"
            )
        base_inner, base_outer = CONTROLLED_METAMORPHOSIS_BASE_RINGS[ring_name]
        return self.nodes_in_annulus(
            socket_nid,
            base_inner,
            base_outer,
            include_small=include_small,
            include_attribute=include_attribute,
            include_notable=include_notable,
            include_keystone=include_keystone,
            include_jewel_socket=include_jewel_socket,
            ascendancy_id=ascendancy_id,
            unlocked_nodes=unlocked_nodes,
            eligible_nodes=eligible_nodes,
        )

    def keystones_in_circle(self, center_nid: str | int, radius_name: str = "medium") -> frozenset[str]:
        """Return Keystone node IDs within `radius_name` of `center_nid` using exact Euclidean distance."""
        return self.nodes_in_circle(
            center_nid,
            radius_name,
            include_small=False,
            include_attribute=False,
            include_notable=False,
            include_keystone=True,
            include_jewel_socket=False,
        )

    def from_nothing_allocatable(
        self,
        keystone_name_or_nid: str | int,
        *,
        ascendancy_id: str = "",
        unlocked_nodes: Iterable[str | int] = (),
        eligible_nodes: Iterable[str | int] | None = None,
    ) -> frozenset[str]:
        """
        Return all passives (smalls, selectable attributes & notables) allocatable via `From Nothing`
        around a Keystone. Uses Small (840.0) radius and strictly excludes keystones, jewel sockets,
        blighted, ascendancy, and locked `unlockConstraint` nodes.
        """
        ks_nid = self.resolve_keystone_nid(keystone_name_or_nid)
        return self.nodes_in_circle(
            ks_nid,
            "small",
            include_small=True,
            include_attribute=True,
            include_notable=True,
            include_keystone=False,
            include_jewel_socket=False,
            ascendancy_id=ascendancy_id,
            unlocked_nodes=unlocked_nodes,
            eligible_nodes=eligible_nodes,
        )

    def controlled_metamorphosis_allocatable(
        self,
        socket_nid: str | int,
        ring_name: str,
        *,
        ascendancy_id: str = "",
        unlocked_nodes: Iterable[str | int] = (),
        eligible_nodes: Iterable[str | int] | None = None,
    ) -> frozenset[str]:
        """
        Return all passives (smalls, selectable attributes & notables) allocatable via
        `Controlled Metamorphosis` in `ring_name` around regular jewel socket `socket_nid`.
        Strictly excludes keystones, jewel sockets, blighted, ascendancy, and locked `unlockConstraint` nodes.
        """
        sid = str(socket_nid)
        if sid not in self.regular_jewel_sockets:
            raise ValueError(f"Node {sid!r} is not a regular PoE2 1.0 jewel socket")
        return self.nodes_in_ring(
            sid,
            ring_name,
            include_small=True,
            include_attribute=True,
            include_notable=True,
            include_keystone=False,
            include_jewel_socket=False,
            ascendancy_id=ascendancy_id,
            unlocked_nodes=unlocked_nodes,
            eligible_nodes=eligible_nodes,
        )

    def conquered_nodes_in_very_large_radius(
        self,
        socket_nid: str | int,
        *,
        include_small: bool = True,
        include_attribute: bool = True,
        include_notable: bool = True,
        include_keystone: bool = True,
        include_jewel_socket: bool = False,
        ascendancy_id: str = "",
        unlocked_nodes: Iterable[str | int] = (),
        eligible_nodes: Iterable[str | int] | None = None,
    ) -> frozenset[str]:
        """Return passive node IDs inside the `Very Large` (`1500 * 0.84 = 1260.0`) Timeless Jewel radius."""
        return self.nodes_in_circle(
            socket_nid,
            "very_large",
            include_small=include_small,
            include_attribute=include_attribute,
            include_notable=include_notable,
            include_keystone=include_keystone,
            include_jewel_socket=include_jewel_socket,
            ascendancy_id=ascendancy_id,
            unlocked_nodes=unlocked_nodes,
            eligible_nodes=eligible_nodes,
        )

    def validate_disconnected_allocations(
        self,
        base_tree_nodes: Iterable[str | int],
        disconnected_nodes: Iterable[str | int],
        equipped_jewels: Sequence[Jewel],
        *,
        ascendancy_id: str = "",
        unlocked_nodes: Iterable[str | int] = (),
        eligible_nodes: Iterable[str | int] | None = None,
    ) -> DisconnectedAllocationReport:
        """
        Verify every node in `disconnected_nodes`:
        1. Is directly unlocked by an equipped `FromNothingJewel` (in any allocated regular socket),
           `ControlledMetamorphosisJewel` (in its own allocated regular socket), `VoicesJewel`
           (Sinister Jewel sockets allocated at 0 passive-point cost), or reachable as a connected
           subtree from a `SplitPersonalityJewel`'s starting-point hub.
        2. Costs 1 passive point each (tracked in `passive_point_cost`, excluding free Sinister
           sockets granted by `Voices` and starting-hub sentinel nodes).
        3. Does NOT chain outward beyond direct From Nothing / Controlled Metamorphosis unlock radii!
           (Connected subtrees from a `SplitPersonalityJewel` starting hub ARE legal.)

        Precondition: `base_tree_nodes` is assumed to be a pre-validated connected passive tree
        (for example, verified via `TreeGraph.is_connected`). Invalid / non-numeric node IDs are
        reported as structured errors rather than raising exceptions.
        """
        base_set = {str(n) for n in base_tree_nodes}
        disc_set = {str(n) for n in disconnected_nodes}
        unlocked_req_set = frozenset(str(n) for n in unlocked_nodes)
        eligible_set = frozenset(str(n) for n in eligible_nodes) if eligible_nodes is not None else None
        errors: list[str] = []

        # Collect legal unlock union from equipped radius, Voices, & Split Personality jewels
        # Pass 1: validate & collect Voices-unlocked Sinister sockets first so jewels inside them (e.g. Split Personality)
        # are recognized consistently with `validate_jewel_loadout`.
        unlocked: set[str] = set()
        free_point_nodes: set[str] = set()
        split_roots: set[str] = set()
        voices_unlocked_sockets: set[str] = set()
        for jewel in equipped_jewels:
            if not isinstance(jewel, VoicesJewel):
                continue
            if (
                isinstance(jewel.sinister_sockets, bool)
                or not isinstance(jewel.sinister_sockets, int)
                or jewel.sinister_sockets not in VOICES_SOCKET_VARIANTS
            ):
                errors.append(
                    f"Voices sinister_sockets={jewel.sinister_sockets!r} must be an integer in {sorted(VOICES_SOCKET_VARIANTS)}"
                )
                continue
            if jewel.allocated_sinister_sockets and (
                len(jewel.allocated_sinister_sockets) != jewel.sinister_sockets
                or len(set(jewel.allocated_sinister_sockets)) != jewel.sinister_sockets
                or any(snid not in self.sinister_jewel_sockets for snid in jewel.allocated_sinister_sockets)
            ):
                errors.append(
                    f"Voices allocated_sinister_sockets {jewel.allocated_sinister_sockets!r} is invalid for "
                    f"sinister_sockets={jewel.sinister_sockets}"
                )
                continue
            if jewel.socket_nid not in self.regular_jewel_sockets or jewel.socket_nid in self.sinister_jewel_sockets:
                errors.append(f"Voices socket {jewel.socket_nid!r} must be a non-Sinister regular jewel socket")
                continue
            if jewel.socket_nid not in base_set:
                errors.append(f"Voices socket {jewel.socket_nid!r} is not allocated in base_tree_nodes")
                continue
            sin_socks = set(jewel.effective_sinister_sockets()) & self.sinister_jewel_sockets
            voices_unlocked_sockets.update(sin_socks)
            unlocked.update(sin_socks)
            free_point_nodes.update(sin_socks)

        effective_host_sockets = base_set | voices_unlocked_sockets
        for jewel in equipped_jewels:
            if isinstance(jewel, FromNothingJewel):
                if jewel.socket_nid not in self.regular_jewel_sockets:
                    errors.append(f"From Nothing socket {jewel.socket_nid!r} is not a regular jewel socket")
                    continue
                if jewel.socket_nid not in effective_host_sockets:
                    errors.append(f"From Nothing socket {jewel.socket_nid!r} is not allocated in base_tree_nodes")
                    continue
                try:
                    unlocked.update(
                        self.from_nothing_allocatable(
                            jewel.keystone_name,
                            ascendancy_id=ascendancy_id,
                            unlocked_nodes=unlocked_req_set,
                            eligible_nodes=eligible_set,
                        )
                    )
                except KeyError as exc:
                    errors.append(str(exc))
            elif isinstance(jewel, ControlledMetamorphosisJewel):
                if jewel.socket_nid not in self.regular_jewel_sockets:
                    errors.append(f"Controlled Metamorphosis socket {jewel.socket_nid!r} is not a regular jewel socket")
                    continue
                if jewel.socket_nid not in effective_host_sockets:
                    errors.append(
                        f"Controlled Metamorphosis socket {jewel.socket_nid!r} is not allocated in base_tree_nodes"
                    )
                    continue
                try:
                    unlocked.update(
                        self.controlled_metamorphosis_allocatable(
                            jewel.socket_nid,
                            jewel.ring_name,
                            ascendancy_id=ascendancy_id,
                            unlocked_nodes=unlocked_req_set,
                            eligible_nodes=eligible_set,
                        )
                    )
                except ValueError as exc:
                    errors.append(str(exc))
            elif isinstance(jewel, SplitPersonalityJewel):
                if jewel.socket_nid not in self.regular_jewel_sockets:
                    errors.append(f"Split Personality socket {jewel.socket_nid!r} is not a regular jewel socket")
                    continue
                if jewel.socket_nid not in effective_host_sockets:
                    errors.append(f"Split Personality socket {jewel.socket_nid!r} is not allocated in base_tree_nodes")
                    continue
                sp_root = SPLIT_PERSONALITY_CLASS_ROOTS.get(jewel.starting_class)
                if sp_root is None:
                    errors.append(f"Unknown Split Personality starting_class {jewel.starting_class!r}")
                else:
                    split_roots.add(sp_root)
                    free_point_nodes.add(sp_root)

        # Traverse legal connected subtrees growing outward from Split Personality starting hubs
        if split_roots:
            frontier_sp = set(split_roots)
            visited_sp: set[str] = set(split_roots)
            while frontier_sp:
                nxt_sp: set[str] = set()
                for u in frontier_sp:
                    for nb in self.adj.get(u, ()):
                        if nb in disc_set and nb not in visited_sp and nb not in base_set:
                            nd = self.nodes.get(nb)
                            if nd is None or _is_radius_globally_excluded(nd):
                                continue
                            if (
                                nd.get("unlockConstraint")
                                and not _satisfies_unlock_constraint(
                                    nd, ascendancy_id=ascendancy_id, unlocked_nodes=unlocked_req_set
                                )
                                and (eligible_set is None or nb not in eligible_set)
                            ):
                                continue
                            visited_sp.add(nb)
                            unlocked.add(nb)
                            nxt_sp.add(nb)
                frontier_sp = nxt_sp
            for sr in split_roots:
                if sr in disc_set:
                    unlocked.add(sr)

        overlap = disc_set & base_set
        if overlap:
            errors.append(f"Disconnected nodes already present in base_tree_nodes: {_sort_node_ids(overlap)}")

        unknown_disc = {nid for nid in disc_set if nid not in self.nodes}
        if unknown_disc:
            errors.append(f"Unknown passive tree node IDs in disconnected_nodes: {_sort_node_ids(unknown_disc)}")

        legal_disc = disc_set & unlocked
        illegal_disc = disc_set - unlocked

        # Identify outward chaining attempts: illegal disconnected nodes adjacent to a legal disconnected node
        # Restrict BFS strictly to `illegal_disc - overlap - unknown_disc` so base-tree overlaps / unknown IDs
        # are never traversed or misclassified as outward chains.
        chained: set[str] = set()
        chain_candidates = illegal_disc - overlap - unknown_disc
        if chain_candidates:
            frontier = set(legal_disc)
            visited_chain: set[str] = set()
            while frontier:
                nxt: set[str] = set()
                for u in frontier:
                    for nb in self.adj.get(u, ()):
                        if nb in chain_candidates and nb not in visited_chain:
                            visited_chain.add(nb)
                            nxt.add(nb)
                frontier = nxt
            chained = visited_chain

            if chained:
                errors.append(f"Illegal outward chaining from disconnected nodes: {_sort_node_ids(chained)}")
            non_chained_illegal = chain_candidates - chained
            if non_chained_illegal:
                errors.append(
                    "Disconnected nodes not unlocked by any equipped From Nothing / Controlled Metamorphosis / Voices / Split Personality: "
                    f"{_sort_node_ids(non_chained_illegal)}"
                )

        point_cost = len((disc_set - base_set) - free_point_nodes)
        return DisconnectedAllocationReport(
            valid=(len(errors) == 0),
            passive_point_cost=point_cost,
            unlocked_nodes=frozenset(unlocked),
            illegal_nodes=frozenset(illegal_disc),
            chained_nodes=frozenset(chained),
            errors=tuple(errors),
        )


_DEFAULT_GEOMETRY: PassiveTreeGeometry | None = None


def get_default_geometry(tree_path: Path = _P.TREE_JSON) -> PassiveTreeGeometry:
    """Return a cached singleton `PassiveTreeGeometry` for `data/reference/tree-1.0.0.json`."""
    global _DEFAULT_GEOMETRY
    if tree_path == _P.TREE_JSON:
        if _DEFAULT_GEOMETRY is None:
            _DEFAULT_GEOMETRY = PassiveTreeGeometry(tree_path)
        return _DEFAULT_GEOMETRY
    return PassiveTreeGeometry(tree_path)


# ---------------------------------------------------------------------------
# Jewel Family Effect Evaluators
# ---------------------------------------------------------------------------

# High-precision BASE modifier families matching PoB2 `src/Modules/Data.lua:491-614`
# (`data.highPrecisionMods`): ONLY true BASE fractional/rate stats receive decimal precision
# (2 decimals for `% of max Life/Mana/ES regen/degen`, `BASE CritChance`, and `BASE *Leech`;
# 1 decimal for flat per-second `*Regen`/`*Degen`/`RageRegen`). Increased rates such as
# `mana_regen_pct` (`% increased Mana Regeneration Rate`, e.g. node 4970 in socket 344) and
# `es_regen_pct` (`% increased ES Regeneration/Recharge Rate`) are `INC` integer stats and
# MUST NOT appear here.
_TIME_LOST_HIGH_PRECISION_2_STATS: frozenset[str] = frozenset(
    {
        "life_regen_pct",
        "mana_regen_pct_max",
        "es_regen_pct_max",
        "life_degen_pct",
        "es_degen_pct",
        "mana_degen_pct",
        "base_crit",
        "base_crit_chance",
        "crit_flat",
        "life_leech_pct",
        "mana_leech_pct",
        "es_leech_pct",
        "phys_life_leech",
        "phys_mana_leech",
        "ele_life_leech",
        "ele_mana_leech",
    }
)
_TIME_LOST_HIGH_PRECISION_1_STATS: frozenset[str] = frozenset(
    {
        "life_regen",
        "flat_life_regen",
        "life_regen_flat",
        "mana_regen",
        "flat_mana_regen",
        "es_regen",
        "flat_es_regen",
        "rage_regen",
        "rage_regen_s",
        "life_degen",
        "mana_degen",
        "es_degen",
    }
)


def scale_time_lost_stat_value(value: float, scale: float, *, stat_key: str = "") -> float:
    """Scale a single passive/grant modifier value by `scale` using PoB2 `ModStore.lua:106-116` rules.

    * `scale == 1.0` or `value == 0.0` returns `float(value)` unchanged.
    * `scale <= 0.0` clamps to `0.0` (never inverts sign).
    * High-precision BASE stats (`Data.lua:491-614`) preserve their table precision (`2` for BASE
      `% max regen/degen`, `BASE CritChance`, `BASE Leech`; `1` for BASE flat regen/degen), and any
      other non-integer fractional modifier NOT listed in `data.highPrecisionMods` (such as
      `LifeFlaskChargesGenerated` from `ModParser.lua:5622`, e.g. notable `26363 Weary Traveller`
      `0.25` charges/s) uses `data.defaultHighPrecision = 1` (`Data.lua:491`, `ModStore.lua:107`).
      All high-precision values **floor** at that precision via
      `math.floor(round(v * eff_scale * 10**p, 4)) / 10**p`, matching `ModStore.lua:110`
      (`m_floor(subMod.value * scale * power) / power`, e.g. `0.25 * 1.18 -> 0.2`, `-0.5 * 0.75 -> -0.38`)
      while preventing IEEE-754 boundary underflow (e.g. `1.0 * 1.15 -> 1.15`).
    * Integer stats (including `INC` rate stats like `mana_regen_pct` and `es_regen_pct`) truncate
      toward zero via `math.trunc(round(value * eff_scale, 2))`, matching `ModStore.lua:114`
      (`m_modf(round(subMod.value * scale, 2))`) for both positive and negative values.
    """
    v = float(value)
    eff_scale = max(0.0, float(scale))
    if v == 0.0 or eff_scale == 1.0:
        return v
    if eff_scale == 0.0:
        return 0.0

    if stat_key in _TIME_LOST_HIGH_PRECISION_2_STATS:
        precision = 2
    elif stat_key in _TIME_LOST_HIGH_PRECISION_1_STATS:
        precision = 1
    elif not v.is_integer():
        precision = 1  # PoB2 `Data.lua:491` (`data.defaultHighPrecision = 1`) & `ModStore.lua:107`
    else:
        precision = 0

    if precision > 0:
        power = 10**precision
        return float(math.floor(round(v * eff_scale * power, 4))) / power
    return float(math.trunc(round(v * eff_scale, 2)))


def evaluate_time_lost_effects(
    jewel: TimeLostJewel,
    allocated_nodes: Iterable[str | int],
    geom: PassiveTreeGeometry,
    node_stat_fn: Callable[[str], Mapping[str, float]],
    *,
    ascendancy_id: str = "",
    unlocked_nodes: Iterable[str | int] = (),
    eligible_nodes: Iterable[str | int] | None = None,
    baryanic_leylines: bool = False,
) -> TimeLostEvaluation:
    """
    Compute per-node radius-scaled stat deltas on allocated Small & Notable passives inside `jewel`'s
    socket radius PLUS per-node effect-scaled `"also grant"` bonuses (including optional desecrated mod),
    matching PoB2 `CalcSetup.lua:225-231, 394-406` (for positive net effect) & `ModStore.lua:106-116`.

    * `Grand` (Large radius) enforces its Priority 1 `-25%` (`reduced Effect of Small Passive Skills
      in Radius`, `Data/ModJewel.lua:194`) additively with `of Potency` (`+16..24%`); note that
      upstream PoB2 `CalcSetup.lua:393-394` currently skips net negative scaling (`> 0` guard).
    * Selectable Attribute passives (`isGenericAttribute`) are strictly excluded per PoE2 1.0
      `Keywords.txt:2708-2711` and `CalcSetup.lua:225-231, 394`.
    * Note on aggregate rounding: because `node_stat_fn(nid)` returns one aggregated `stat_key -> value`
      dict per passive, if a single passive merges two distinct raw stat lines into the same `stat_key`,
      scaling applies to their per-node sum rather than each raw line independently.
    """
    if str(jewel.socket_nid) in ALL_SINISTER_JEWEL_SOCKET_IDS:
        return TimeLostEvaluation(
            small_count=0,
            notable_count=0,
            small_nodes=frozenset(),
            notable_nodes=frozenset(),
            net_small_effect_pct=jewel.net_small_effect_pct,
            net_notable_effect_pct=jewel.net_notable_effect_pct,
            scaled_stat_deltas={},
            grant_stat_deltas={},
            total_stat_deltas={},
        )

    alloc_set = {str(n) for n in allocated_nodes}
    in_radius = geom.nodes_in_circle(
        jewel.socket_nid,
        jewel.radius_tier,
        include_small=True,
        include_attribute=False,
        include_notable=True,
        include_keystone=False,
        include_jewel_socket=False,
        ascendancy_id=ascendancy_id,
        unlocked_nodes=unlocked_nodes,
        eligible_nodes=eligible_nodes,
        baryanic_leylines=baryanic_leylines,
    )
    small_nodes = frozenset(nid for nid in in_radius if nid in alloc_set and geom.is_small_passive(nid))
    notable_nodes = frozenset(nid for nid in in_radius if nid in alloc_set and geom.is_notable_passive(nid))

    net_small_pct = jewel.net_small_effect_pct
    net_notable_pct = jewel.net_notable_effect_pct
    small_scale = max(0.0, 1.0 + net_small_pct / 100.0)
    notable_scale = max(0.0, 1.0 + net_notable_pct / 100.0)

    scaled_deltas: dict[str, float] = {}
    if small_scale != 1.0:
        for nid in sorted(small_nodes, key=int):
            for stat_key, val in node_stat_fn(nid).items():
                v = float(val)
                delta = scale_time_lost_stat_value(v, small_scale, stat_key=stat_key) - v
                if delta != 0.0:
                    scaled_deltas[stat_key] = scaled_deltas.get(stat_key, 0.0) + delta

    if notable_scale != 1.0:
        for nid in sorted(notable_nodes, key=int):
            for stat_key, val in node_stat_fn(nid).items():
                v = float(val)
                delta = scale_time_lost_stat_value(v, notable_scale, stat_key=stat_key) - v
                if delta != 0.0:
                    scaled_deltas[stat_key] = scaled_deltas.get(stat_key, 0.0) + delta

    small_count = len(small_nodes)
    notable_count = len(notable_nodes)

    grant_deltas: dict[str, float] = {}
    for g in jewel.small_grants:
        if g.target != "small":
            raise ValueError(f"TimeLostJewel.small_grants entry {g.stat_key!r} has unsupported target={g.target!r}")
        if small_count > 0:
            per_node = scale_time_lost_stat_value(float(g.value), small_scale, stat_key=g.stat_key)
            if per_node != 0.0:
                grant_deltas[g.stat_key] = grant_deltas.get(g.stat_key, 0.0) + per_node * small_count
    for g in jewel.notable_grants:
        if g.target != "notable":
            raise ValueError(f"TimeLostJewel.notable_grants entry {g.stat_key!r} has unsupported target={g.target!r}")
        if notable_count > 0:
            per_node = scale_time_lost_stat_value(float(g.value), notable_scale, stat_key=g.stat_key)
            if per_node != 0.0:
                grant_deltas[g.stat_key] = grant_deltas.get(g.stat_key, 0.0) + per_node * notable_count
    if jewel.desecrated_mod is not None:
        dm = jewel.desecrated_mod
        if dm.target == "small":
            mult, dm_scale = small_count, small_scale
        elif dm.target == "notable":
            mult, dm_scale = notable_count, notable_scale
        else:
            raise ValueError(f"TimeLostJewel.desecrated_mod {dm.stat_key!r} has unsupported target={dm.target!r}")
        if mult > 0:
            per_node = scale_time_lost_stat_value(float(dm.value), dm_scale, stat_key=dm.stat_key)
            if per_node != 0.0:
                grant_deltas[dm.stat_key] = grant_deltas.get(dm.stat_key, 0.0) + per_node * mult

    scaled_deltas = {k: round(v, 6) for k, v in scaled_deltas.items() if abs(v) > 1e-12}
    grant_deltas = {k: round(v, 6) for k, v in grant_deltas.items() if abs(v) > 1e-12}

    total_deltas: dict[str, float] = dict(scaled_deltas)
    for k, v in grant_deltas.items():
        total_deltas[k] = round(total_deltas.get(k, 0.0) + v, 6)
    total_deltas = {k: v for k, v in total_deltas.items() if abs(v) > 1e-12}

    return TimeLostEvaluation(
        small_count=small_count,
        notable_count=notable_count,
        small_nodes=small_nodes,
        notable_nodes=notable_nodes,
        net_small_effect_pct=net_small_pct,
        net_notable_effect_pct=net_notable_pct,
        scaled_stat_deltas=scaled_deltas,
        grant_stat_deltas=grant_deltas,
        total_stat_deltas=total_deltas,
    )


def evaluate_against_the_darkness(
    jewel: AgainstTheDarknessJewel,
    allocated_nodes: Iterable[str | int],
    geom: PassiveTreeGeometry,
    *,
    ascendancy_id: str = "",
    unlocked_nodes: Iterable[str | int] = (),
    eligible_nodes: Iterable[str | int] | None = None,
) -> AgainstTheDarknessEvaluation:
    """
    Evaluate an `AgainstTheDarknessJewel` in Small (`840.0`) radius of `jewel.socket_nid`,
    multiplying each active modifier by the count of allocated Small or Notable passives in radius.
    """
    alloc_set = {str(n) for n in allocated_nodes}
    in_radius = geom.nodes_in_circle(
        jewel.socket_nid,
        "small",
        include_small=True,
        include_attribute=False,
        include_notable=True,
        include_keystone=False,
        include_jewel_socket=False,
        ascendancy_id=ascendancy_id,
        unlocked_nodes=unlocked_nodes,
        eligible_nodes=eligible_nodes,
    )
    small_nodes = frozenset(nid for nid in in_radius if nid in alloc_set and geom.is_small_passive(nid))
    notable_nodes = frozenset(nid for nid in in_radius if nid in alloc_set and geom.is_notable_passive(nid))
    small_count = len(small_nodes)
    notable_count = len(notable_nodes)

    totals: dict[str, float] = {}
    for roll in jewel.mods:
        spec = AGAINST_THE_DARKNESS_MODS.get(roll.mod_key)
        if spec is None:
            raise KeyError(f"Unknown Against the Darkness active 1.0 mod: {roll.mod_key!r}")
        mult = small_count if spec.target == "small" else notable_count
        if mult > 0:
            totals[spec.stat_key] = totals.get(spec.stat_key, 0.0) + float(roll.value) * mult

    return AgainstTheDarknessEvaluation(
        small_count=small_count,
        notable_count=notable_count,
        small_nodes=small_nodes,
        notable_nodes=notable_nodes,
        stat_totals=totals,
    )


def evaluate_megalomaniac(
    jewel: MegalomaniacJewel,
    allocated_nodes: Iterable[str | int],
    geom: PassiveTreeGeometry,
    *,
    amulet_anoint: str | int | None = None,
    node_stat_fn: Callable[[str], Mapping[str, float]] | None = None,
) -> MegalomaniacEvaluation:
    """
    Evaluate a `MegalomaniacJewel` by resolving all notables to canonical node IDs internally,
    deduplicating against already-allocated tree notables and optional amulet anoint so identical
    notables (and disambiguated duplicate display names like Devastation / Strike True) are handled
    with exact node-ID accuracy.
    """
    allocated_nids: set[str] = set()
    for nid in allocated_nodes:
        sid = str(nid)
        n = geom.nodes.get(sid)
        if n and n.get("isNotable"):
            allocated_nids.add(sid)
    if amulet_anoint is not None and str(amulet_anoint):
        allocated_nids.add(geom.resolve_anointable_notable_nid(amulet_anoint))

    newly_names: list[str] = []
    dup_names: list[str] = []
    newly_nids: list[str] = []
    dup_nids: list[str] = []
    seen_nids: set[str] = set()

    for entry in jewel.notables:
        nid = _resolve_notable_nid_deterministic(entry, geom)
        display_name = str(geom.anointable_notables[nid].get("name", entry))
        if nid in allocated_nids or nid in seen_nids:
            dup_nids.append(nid)
            dup_names.append(display_name)
        else:
            seen_nids.add(nid)
            newly_nids.append(nid)
            newly_names.append(display_name)

    stat_totals: dict[str, float] = {}
    if node_stat_fn is not None:
        for nid in newly_nids:
            for k, v in node_stat_fn(nid).items():
                stat_totals[k] = stat_totals.get(k, 0.0) + float(v)

    return MegalomaniacEvaluation(
        newly_granted_notables=tuple(newly_names),
        duplicate_notables=tuple(dup_names),
        newly_granted_nids=tuple(newly_nids),
        duplicate_nids=tuple(dup_nids),
        stat_totals=stat_totals,
    )


def evaluate_heart_of_the_well(jewel: HeartOfTheWellJewel) -> dict[str, float]:
    """Aggregate rolled prefix & suffix stat bonuses from a Heart of the Well jewel."""
    _HOTW_KEY_MAP = {
        "recoup_speed": "recoup_speed_inc",
        "culling_strike_threshold": "culling_strike_threshold_inc",
        "recover_mana_on_kill": "mana_on_kill_pct",
        "damage_recouped_as_life": "recoup_life_pct",
        "stun_buildup": "stun_buildup_inc",
        "poison_chance": "poison_chance_pct",
        "spell_crit_chance": "spell_crit_chance_inc",
        "spell_crit_damage_bonus": "spell_crit_dmg_bonus",
        "minions_attack_cast_speed": "minion_attack_speed",
        "ailment_chance": "ailment_chance_inc",
        "ele_ailment_threshold": "ele_ailment_threshold_inc",
        "stun_threshold": "stun_threshold_inc",
        "minions_all_ele_res": "minion_all_ele_res",
        "minions_pdr": "minion_pdr_pct",
        "reduced_slow_potency": "reduced_slow_potency_pct",
        "debuffs_expire_faster": "faster_debuff_expiry_pct",
    }
    totals: dict[str, float] = {}
    for roll in jewel.prefixes:
        if roll.mod_key not in HEART_OF_THE_WELL_PREFIXES:
            raise KeyError(f"Unknown Heart of the Well prefix: {roll.mod_key!r}")
        out_key = _HOTW_KEY_MAP.get(roll.mod_key, roll.mod_key)
        totals[out_key] = totals.get(out_key, 0.0) + float(roll.value)
    for roll in jewel.suffixes:
        if roll.mod_key not in HEART_OF_THE_WELL_SUFFIXES:
            raise KeyError(f"Unknown Heart of the Well suffix: {roll.mod_key!r}")
        out_key = _HOTW_KEY_MAP.get(roll.mod_key, roll.mod_key)
        totals[out_key] = totals.get(out_key, 0.0) + float(roll.value)
    return totals


def is_corrupted_magic_jewel(jewel: Jewel) -> bool:
    """Return True iff ``jewel`` is a Corrupted Magic `StandardRareJewel` (`is_corrupted=True`, 1..2 prefix/suffix mods, <=1P, <=1S)."""
    if not isinstance(jewel, StandardRareJewel) or not jewel.is_corrupted:
        return False
    if not (1 <= len(jewel.mods) <= 2):
        return False
    if not all(m.affix_type in ("prefix", "suffix") for m in jewel.mods):
        return False
    p = sum(1 for m in jewel.mods if m.affix_type == "prefix")
    s = sum(1 for m in jewel.mods if m.affix_type == "suffix")
    return p <= 1 and s <= 1


def evaluate_grand_spectrum(jewels: Sequence[Jewel]) -> dict[str, float]:
    """Aggregate count-scaled PoE2 1.0 Grand Spectrum bonuses across all socketed Grand Spectrum jewels.

    Defensively enforces PoE2's `GRAND_SPECTRUM_LIMIT = 3` cap (raising `ValueError` if exceeded).
    """
    gs_jewels = [j for j in jewels if isinstance(j, GrandSpectrumJewel)]
    count = len(gs_jewels)
    if count == 0:
        return {}
    if count > GRAND_SPECTRUM_LIMIT:
        raise ValueError(f"Grand Spectrum loadout has {count} jewels, exceeding PoE2 1.0 Limit: {GRAND_SPECTRUM_LIMIT}")
    totals: dict[str, float] = {}
    for j in gs_jewels:
        spec = GRAND_SPECTRUM_VARIANT_STATS.get(j.variant)
        if spec is None:
            raise KeyError(f"Unknown Grand Spectrum variant: {j.variant!r}")
        stat_key, per_jewel = spec
        totals[stat_key] = totals.get(stat_key, 0.0) + per_jewel * count
    return totals


def is_corrupted_rare_jewel(jewel: Jewel) -> bool:
    """Return True iff ``jewel`` is a Corrupted Rare `StandardRareJewel` (`is_corrupted=True`, >=1 mod, and not Magic)."""
    return (
        isinstance(jewel, StandardRareJewel)
        and jewel.is_corrupted
        and len(jewel.mods) >= 1
        and not is_corrupted_magic_jewel(jewel)
    )


def evaluate_the_adorned_multiplier(jewels: Sequence[Jewel]) -> float:
    """Return the Corrupted Magic jewel stat multiplier from an uncultivated `TheAdornedJewel` (1.0 if none or cultivated)."""
    for j in jewels:
        if isinstance(j, TheAdornedJewel):
            if j.is_cultivated:
                return 1.0
            return 1.0 + float(j.effect_pct) / 100.0
    return 1.0


def evaluate_the_adorned_rare_multiplier(jewels: Sequence[Jewel]) -> float:
    """Return the Corrupted Rare jewel stat multiplier from a cultivated `TheAdornedJewel` (1.0 if none or uncultivated)."""
    for j in jewels:
        if isinstance(j, TheAdornedJewel):
            if not j.is_cultivated:
                return 1.0
            return 1.0 + float(j.rare_effect_pct) / 100.0
    return 1.0


def evaluate_the_adorned_cultivated_penalty(jewel: TheAdornedJewel) -> dict[str, float]:
    """Return the stat delta dict for a cultivated `TheAdornedJewel`'s random `[-30, 30]` penalty/bonus roll."""
    if not jewel.is_cultivated or jewel.cultivated_penalty_key is None:
        return {}
    spec = THE_ADORNED_CULTIVATED_PENALTIES.get(jewel.cultivated_penalty_key)
    if spec is None:
        raise KeyError(f"Unknown The Adorned cultivated penalty key: {jewel.cultivated_penalty_key!r}")
    stat_key, sign, _pos_tmpl, _neg_tmpl = spec
    delta = sign * float(jewel.cultivated_penalty_value)
    return {stat_key: delta} if delta != 0.0 else {}


def evaluate_heroic_tragedy(
    jewel: HeroicTragedyJewel,
    allocated_nodes: Iterable[str | int],
    geom: PassiveTreeGeometry,
    *,
    ascendancy_id: str = "",
    unlocked_nodes: Iterable[str | int] = (),
    eligible_nodes: Iterable[str | int] | None = None,
) -> HeroicTragedyEvaluation:
    """Deterministically evaluate `HeroicTragedyJewel` conquered-radius membership (`Very Large` 1260.0) and keystone conversion."""
    if jewel.leader not in HEROIC_TRAGEDY_LEADERS:
        raise KeyError(f"Unknown Heroic Tragedy leader: {jewel.leader!r}")
    alloc_set = {str(n) for n in allocated_nodes}
    in_radius = geom.conquered_nodes_in_very_large_radius(
        jewel.socket_nid,
        include_small=True,
        include_attribute=True,
        include_notable=True,
        include_keystone=True,
        include_jewel_socket=False,
        ascendancy_id=ascendancy_id,
        unlocked_nodes=unlocked_nodes,
        eligible_nodes=eligible_nodes,
    )
    conquered_alloc = in_radius & alloc_set
    small_nodes = frozenset(nid for nid in conquered_alloc if geom.is_small_passive(nid))
    attr_nodes = frozenset(nid for nid in conquered_alloc if geom.is_attribute_passive(nid))
    notable_nodes = frozenset(nid for nid in conquered_alloc if geom.is_notable_passive(nid))
    ks_nodes = frozenset(nid for nid in conquered_alloc if nid in geom.keystones)
    converted_ks = jewel.keystone_name if ks_nodes else None
    converted_effs = jewel.keystone_effects if ks_nodes else ()
    from sebbuild_poe2.core import timeless_engine as te

    seed_res = te.evaluate_timeless_seed(
        "heroic_tragedy",
        jewel.socket_nid,
        jewel.seed,
        notable_nodes,
    )
    return HeroicTragedyEvaluation(
        leader=jewel.leader,
        seed=jewel.seed,
        conquered_small_nodes=small_nodes,
        conquered_attribute_nodes=attr_nodes,
        conquered_notable_nodes=notable_nodes,
        conquered_keystone_nodes=ks_nodes,
        converted_keystone=converted_ks,
        converted_keystone_effects=converted_effs,
        replaced_notables={nid: nd.dn for nid, nd in seed_res.replaced_notables.items()},
        stat_totals=dict(seed_res.stat_totals),
    )


def evaluate_undying_hate(
    jewel: UndyingHateJewel,
    allocated_nodes: Iterable[str | int],
    geom: PassiveTreeGeometry,
    *,
    ascendancy_id: str = "",
    unlocked_nodes: Iterable[str | int] = (),
    eligible_nodes: Iterable[str | int] | None = None,
) -> UndyingHateEvaluation:
    """Deterministically evaluate `UndyingHateJewel` (`Very Large` 1260.0), Tribute, overrides, keystone & <=4 desecrated mods."""
    if jewel.leader not in UNDYING_HATE_LEADERS:
        raise KeyError(f"Unknown Undying Hate leader: {jewel.leader!r}")
    alloc_set = {str(n) for n in allocated_nodes}
    in_radius = geom.conquered_nodes_in_very_large_radius(
        jewel.socket_nid,
        include_small=True,
        include_attribute=True,
        include_notable=True,
        include_keystone=True,
        include_jewel_socket=False,
        ascendancy_id=ascendancy_id,
        unlocked_nodes=unlocked_nodes,
        eligible_nodes=eligible_nodes,
    )
    conquered_alloc = in_radius & alloc_set
    small_nodes = frozenset(nid for nid in conquered_alloc if geom.is_small_passive(nid))
    attr_nodes = frozenset(nid for nid in conquered_alloc if geom.is_attribute_passive(nid))
    notable_nodes = frozenset(nid for nid in conquered_alloc if geom.is_notable_passive(nid))
    ks_nodes = frozenset(nid for nid in conquered_alloc if nid in geom.keystones)
    converted_ks = jewel.keystone_name if ks_nodes else None
    converted_effs = jewel.keystone_effects if ks_nodes else ()

    totals: dict[str, float] = {}
    extra_tribute_flat = 0
    for roll in jewel.desecrated_mods:
        spec = UNDYING_HATE_DESECRATED_MODS.get(roll.mod_key)
        if spec is None:
            raise KeyError(f"Unknown Undying Hate desecrated mod: {roll.mod_key!r}")
        mult = len(attr_nodes) if spec.target == "attribute" else len(small_nodes)
        if mult <= 0:
            continue
        val = float(roll.value) * mult
        if spec.stat_key == "tribute":
            extra_tribute_flat += int(val)
        elif spec.stat_key == "all_attributes":
            for ak in ("str", "dex", "int"):
                totals[ak] = totals.get(ak, 0.0) + val
        else:
            totals[spec.stat_key] = totals.get(spec.stat_key, 0.0) + val

    from sebbuild_poe2.core import timeless_engine as te

    seed_res = te.evaluate_timeless_seed(
        "undying_hate",
        jewel.socket_nid,
        jewel.seed,
        notable_nodes,
        num_small=len(small_nodes),
        num_attr=len(attr_nodes),
        extra_tribute_flat=extra_tribute_flat,
        override_names=jewel.override_names,
    )
    for sk, sv in seed_res.stat_totals.items():
        totals[sk] = totals.get(sk, 0.0) + float(sv)

    return UndyingHateEvaluation(
        leader=jewel.leader,
        seed=jewel.seed,
        conquered_small_nodes=small_nodes,
        conquered_attribute_nodes=attr_nodes,
        conquered_notable_nodes=notable_nodes,
        conquered_keystone_nodes=ks_nodes,
        converted_keystone=converted_ks,
        converted_keystone_effects=converted_effs,
        stat_totals=totals,
        replaced_notables={nid: nd.dn for nid, nd in seed_res.replaced_notables.items()},
        override_placements={nid: nd.dn for nid, nd in seed_res.override_placements.items()},
        total_tribute=seed_res.total_tribute,
    )


def socket_landmark_label(
    socket_nid: str | int,
    geom: PassiveTreeGeometry | None = None,
    *,
    locale: str = "en",
    max_landmarks: int = 2,
) -> str:
    """Return a player-friendly BFS landmark label (nearest notable names) for a jewel socket."""
    from collections import deque

    from sebbuild_poe2.core import paths as _P

    g = geom if geom is not None else get_default_geometry()
    sid = str(socket_nid)
    if sid not in g.nodes:
        return f"Socket {sid}"

    # Build lightweight undirected adjacency from `out`/`in` on `g.nodes`.
    visited: set[str] = {sid}
    dq: deque[tuple[str, int]] = deque([(sid, 0)])
    found: list[str] = []
    max_d = 6
    while dq and len(found) < max(1, int(max_landmarks)):
        cur, dist = dq.popleft()
        node = g.nodes.get(cur) or {}
        if cur != sid and node.get("isNotable") and node.get("name"):
            nm = str(node["name"])
            if nm not in found:
                found.append(nm)
                if len(found) >= max(1, int(max_landmarks)):
                    break
        if dist >= max_d:
            continue
        for nbr in (*(node.get("out") or ()), *(node.get("in") or ())):
            ns = str(nbr)
            if ns not in visited and ns in g.nodes:
                visited.add(ns)
                dq.append((ns, dist + 1))

    if not found:
        return f"珠寶插槽 {sid}" if locale == "zh_TW" else f"Socket {sid}"
    if locale == "zh_TW":
        try:
            zdict_p = _P.POE2DB_DIR / "zh_tw_dictionary_1.0.json"
            zdict = json.loads(zdict_p.read_text(encoding="utf-8")) if zdict_p.is_file() else {}
            passives_map = zdict.get("passives") or zdict.get("notables") or {}
            loc_found = [str(passives_map.get(nm) or "") for nm in found if passives_map.get(nm)]
            if loc_found:
                return f"近「{'、'.join(loc_found)}」"
            return f"珠寶插槽 {sid}"
        except (OSError, json.JSONDecodeError, ValueError):
            return f"珠寶插槽 {sid}"
    return f"near {' / '.join(found)}"


def evaluate_voices(
    jewel: VoicesJewel,
    geom: PassiveTreeGeometry | None = None,
) -> VoicesEvaluation:
    """Evaluate the Sinister Jewel sockets unlocked by a `VoicesJewel`."""
    g = geom if geom is not None else get_default_geometry()
    unlocked = frozenset(s for s in jewel.effective_sinister_sockets() if s in g.sinister_jewel_sockets)
    return VoicesEvaluation(
        sinister_sockets=int(jewel.sinister_sockets),
        socket_nid=jewel.socket_nid,
        unlocked_socket_nids=unlocked,
    )


def evaluate_split_personality(
    jewel: SplitPersonalityJewel,
    allocated_nodes: Iterable[str | int],
    geom: PassiveTreeGeometry,
    *,
    tree_graph: Any | None = None,
) -> SplitPersonalityEvaluation:
    """Evaluate cross-class starting-point reachability for a `SplitPersonalityJewel`."""
    if jewel.starting_class not in SPLIT_PERSONALITY_CLASS_ROOTS:
        raise KeyError(f"Unknown Split Personality starting_class: {jewel.starting_class!r}")
    root_nid = SPLIT_PERSONALITY_CLASS_ROOTS[jewel.starting_class]
    alloc_set = {str(n) for n in allocated_nodes}
    reachable: set[str] = set()
    frontier = {root_nid}
    visited = {root_nid}
    while frontier:
        nxt: set[str] = set()
        for u in frontier:
            for nb in geom.adj.get(u, ()):
                if nb in alloc_set and nb not in visited:
                    visited.add(nb)
                    reachable.add(nb)
                    nxt.add(nb)
        frontier = nxt
    sp_dist: int | None = None
    if tree_graph is not None and hasattr(tree_graph, "shortest_path"):
        path = tree_graph.shortest_path({root_nid}, jewel.socket_nid)
        if path is not None:
            sp_dist = max(0, len(path) - 1)
    return SplitPersonalityEvaluation(
        starting_class=jewel.starting_class,
        unlocked_root_nid=root_nid,
        socket_nid=jewel.socket_nid,
        reachable_allocated_nodes=frozenset(reachable),
        shortest_path_to_socket=sp_dist,
    )


def _resolve_base_def_for_affinity(base_name: str) -> Any:
    if not base_name:
        return None
    from sebbuild_poe2.core import item_model as im

    return im.BASES.get(base_name)


def _is_affinity_eligible_item(item: Any) -> bool:
    """Return True iff `item` is an equipped gear item (weapons/armour/jewellery across ALL weapon sets; excludes flasks/charms/jewels)."""
    slot = str(getattr(item, "slot", "") or "").lower()
    if any(tok in slot for tok in ("flask", "charm", "jewel")):
        return False
    raw_item_class = str(getattr(item, "item_class", "") or "")
    if not raw_item_class:
        base_name = str(getattr(item, "base_name", "") or "")
        base_def = _resolve_base_def_for_affinity(base_name)
        raw_item_class = str(base_def.item_class if base_def else "")
    item_class = raw_item_class.lower()
    return not any(tok in item_class for tok in ("flask", "charm", "jewel"))


def count_affinity_items(
    equipped_items: Sequence[Any] | Mapping[str, Any],
    tag: str,
    *,
    extra_item_tags: Mapping[str, Iterable[str]] | None = None,
) -> int:
    """Count equipped items matching `tag` per PoE2 1.0.1 Hotfix 1 & 3 rules.

    - Hotfix 1: Counts across ALL weapon sets (do not filter by active weapon set).
    - Hotfix 3: Includes weapon modifier affinities.
    - Corrupted affixes & unique/implicit lines are taken into account (`Pale_Sovereigns_Demand`).
    - Dedupe: Each equipped item counts at most once per individual Affinity modifier
      even if it carries multiple affixes with `tag`.
    """
    from sebbuild_poe2.core import item_model as im

    norm_tag = str(tag).strip().lower()
    items_iter = equipped_items.values() if isinstance(equipped_items, Mapping) else equipped_items
    count = 0
    for item in items_iter:
        if item is None or not _is_affinity_eligible_item(item):
            continue
        base_name = str(getattr(item, "base_name", "") or "")
        base_def = _resolve_base_def_for_affinity(base_name)
        item_class_s = str(getattr(item, "item_class", "") or (base_def.item_class if base_def else ""))
        is_atk_weapon = item_class_s in (im.WEAPON_CLASSES - {"Wands", "Staves", "Sceptres"})

        item_tags: set[str] = set()
        for afx in getattr(item, "affixes", ()) or ():
            afx_tags = getattr(afx, "tags", ()) or ()
            if afx_tags:
                for t in afx_tags:
                    item_tags.add(str(t).strip().lower())
            else:
                resolved = im.resolve_affix_tags(
                    str(getattr(afx, "table", "") or ""),
                    str(getattr(afx, "mod_name", "") or ""),
                    str(getattr(afx, "text", "") or ""),
                    mod_families=getattr(afx, "families", ()) or (),
                )
                item_tags.update(resolved)
        for t in getattr(item, "tags", ()) or ():
            item_tags.add(str(t).strip().lower())
        for line in getattr(item, "unique_lines", ()) or ():
            item_tags.update(im.classify_mod_text_affinity_tags(str(line), is_attack_weapon=is_atk_weapon))
        for line in getattr(item, "corrupted_implicit_lines", ()) or ():
            item_tags.update(im.classify_mod_text_affinity_tags(str(line), is_attack_weapon=is_atk_weapon))
        imp_override = getattr(item, "implicit_lines_override", None)
        if imp_override is not None:
            for line in imp_override:
                item_tags.update(im.classify_mod_text_affinity_tags(str(line), is_attack_weapon=is_atk_weapon))
        elif base_def is not None and getattr(base_def, "implicit_lines", ()):
            for line in base_def.implicit_lines:
                item_tags.update(im.classify_mod_text_affinity_tags(str(line), is_attack_weapon=is_atk_weapon))
        if extra_item_tags:
            slot_key = str(getattr(item, "slot", "") or "")
            name_key = str(getattr(item, "name", "") or "")
            for lookup in (slot_key, name_key):
                if lookup and lookup in extra_item_tags:
                    for t in extra_item_tags[lookup]:
                        item_tags.add(str(t).strip().lower())
        if norm_tag in item_tags:
            count += 1
    return count


def evaluate_pale_sovereigns_demand(
    jewel: PaleSovereignsDemandJewel,
    equipped_items: Sequence[Any] | Mapping[str, Any],
    *,
    extra_item_tags: Mapping[str, Iterable[str]] | None = None,
    affinities: Mapping[str, PaleSovereignAffinitySpec] | None = None,
) -> PaleSovereignEvaluation:
    """Evaluate `PaleSovereignsDemandJewel` against all equipped items (1.0.1 Hotfix 1 & 3).

    Parses active bonus lines through `item_model.parse_mod_line` (global mode) and records any
    non-numeric / conditional bonus lines in `unparsed_bonus_lines` (fail-closed, never crashes).
    """
    from sebbuild_poe2.core import item_model as im

    aff_map = affinities if affinities is not None else load_pale_sovereign_affinities()
    tag_counts: dict[str, int] = {}
    active_lines: list[str] = []
    totals: dict[str, float] = {}
    unparsed: list[str] = []

    for aff_name in jewel.active_affinities:
        spec = aff_map.get(aff_name)
        if spec is None:
            raise KeyError(f"Unknown Pale Sovereign's Demand affinity: {aff_name!r}")
        if spec.tag not in tag_counts:
            tag_counts[spec.tag] = count_affinity_items(equipped_items, spec.tag, extra_item_tags=extra_item_tags)
        n_active = min(tag_counts[spec.tag], len(spec.bonuses))
        for line in spec.bonuses[:n_active]:
            active_lines.append(line)
            loc: dict[str, float] = {}
            glob: dict[str, float] = {}
            try:
                im.parse_mod_line(line, False, False, loc, glob)
            except ValueError:
                unparsed.append(line)
                continue
            if not glob and not loc:
                # Non-numeric / ignored line that produced no stat delta
                if not im.is_safe_non_combat_line(line):
                    unparsed.append(line)
                continue
            if "mom_pct" in glob and "dmg_taken_from_mana_before_life_pct" in glob:
                glob.pop("dmg_taken_from_mana_before_life_pct", None)
            for k, v in glob.items():
                totals[k] = totals.get(k, 0.0) + float(v)

    return PaleSovereignEvaluation(
        tag_counts=tag_counts,
        active_bonus_lines=tuple(active_lines),
        stat_totals=totals,
        unparsed_bonus_lines=tuple(unparsed),
    )


def aggregate_jewel_loadout_stats(
    jewels: Sequence[Jewel],
    *,
    equipped_items: Sequence[Any] | Mapping[str, Any] = (),
    extra_item_tags: Mapping[str, Iterable[str]] | None = None,
) -> dict[str, float]:
    """Aggregate direct stat bonuses across a jewel loadout including `GrandSpectrumJewel` scaling,
    `TheAdornedJewel` amplification (Magic vs cultivated Rare exclusivity + cultivated penalty),
    `HeartOfTheWellJewel`, `PaleSovereignsDemandJewel` (when `equipped_items` is provided),
    and structured `CorruptImplicit` bonuses.
    """
    totals: dict[str, float] = {}
    adorned_mult = evaluate_the_adorned_multiplier(jewels)
    adorned_rare_mult = evaluate_the_adorned_rare_multiplier(jewels)

    for k, v in evaluate_grand_spectrum(jewels).items():
        totals[k] = totals.get(k, 0.0) + float(v)

    for j in jewels:
        if isinstance(j, TheAdornedJewel):
            for k, v in evaluate_the_adorned_cultivated_penalty(j).items():
                totals[k] = totals.get(k, 0.0) + float(v)
        elif isinstance(j, StandardRareJewel):
            if str(j.socket_nid) in ALL_SINISTER_JEWEL_SOCKET_IDS:
                mult = 1.0
            elif is_corrupted_magic_jewel(j):
                mult = adorned_mult
            elif is_corrupted_rare_jewel(j):
                mult = adorned_rare_mult
            else:
                mult = 1.0
            for m in j.mods:
                ck = canonical_rare_jewel_stat_key(m.stat_key)
                totals[ck] = totals.get(ck, 0.0) + float(m.value) * mult
            if j.corrupt_implicit is not None and isinstance(j.corrupt_implicit, CorruptImplicit):
                totals[j.corrupt_implicit.key] = (
                    totals.get(j.corrupt_implicit.key, 0.0) + float(j.corrupt_implicit.value) * mult
                )
        elif isinstance(j, HeartOfTheWellJewel):
            for k, v in evaluate_heart_of_the_well(j).items():
                totals[k] = totals.get(k, 0.0) + float(v)
            if j.corrupt_implicit is not None and isinstance(j.corrupt_implicit, CorruptImplicit):
                totals[j.corrupt_implicit.key] = totals.get(j.corrupt_implicit.key, 0.0) + float(
                    j.corrupt_implicit.value
                )
        elif isinstance(j, PaleSovereignsDemandJewel):
            if equipped_items:
                for k, v in evaluate_pale_sovereigns_demand(
                    j, equipped_items, extra_item_tags=extra_item_tags
                ).stat_totals.items():
                    totals[k] = totals.get(k, 0.0) + float(v)
            if j.corrupt_implicit is not None and isinstance(j.corrupt_implicit, CorruptImplicit):
                totals[j.corrupt_implicit.key] = totals.get(j.corrupt_implicit.key, 0.0) + float(
                    j.corrupt_implicit.value
                )
        else:
            ci = getattr(j, "corrupt_implicit", None)
            if isinstance(ci, CorruptImplicit):
                totals[ci.key] = totals.get(ci.key, 0.0) + float(ci.value)

    return totals


# ---------------------------------------------------------------------------
# Per-Jewel PoE2 1.0 Legality Checks
# ---------------------------------------------------------------------------


def validate_jewel_mechanics(
    jewel: Jewel,
    geom: PassiveTreeGeometry | None = None,
    *,
    mods_dir: Path = _P.MODS_DIR,
) -> list[str]:
    """Validate PoE2 1.0 mod pools, value bounds, Corrupted-drop rules, and affix legality for a single jewel."""
    errors: list[str] = []

    if jewel.corrupt_implicit is not None:
        if not jewel.allows_corrupt_implicit:
            errors.append(
                f"{jewel.family} drops already Corrupted in PoE2 1.0 and cannot receive a Vaal Orb corrupt_implicit"
            )
        elif isinstance(jewel.corrupt_implicit, str):
            if not jewel.corrupt_implicit.strip():
                errors.append(f"{jewel.family} corrupt_implicit string must be non-empty")
        else:
            ci = jewel.corrupt_implicit
            bounds = CORRUPTED_JEWEL_IMPLICITS.get(ci.key)
            if bounds is None:
                errors.append(f"Unknown corrupted jewel implicit: {ci.key!r}")
            elif _is_bad_real(ci.value):
                errors.append(f"Corrupted implicit {ci.key}={ci.value!r} must be a finite real number")
            elif not (bounds[0] <= ci.value <= bounds[1]):
                errors.append(f"Corrupted implicit {ci.key}={ci.value} outside PoE2 1.0 range {bounds}")
            elif float(bounds[0]).is_integer() and float(bounds[1]).is_integer() and not float(ci.value).is_integer():
                errors.append(f"Corrupted implicit {ci.key}={ci.value} must be an integer in {bounds}")

    if jewel.unique_limit is not None and jewel.socket_nid in ALL_SINISTER_JEWEL_SOCKET_IDS:
        errors.append(
            f"Unique jewel {jewel.family!r} cannot be socketed inside Sinister Jewel socket {jewel.socket_nid!r} "
            "(PoE2 1.0: Unique Jewels cannot be socketed in Sinister Jewel Sockets)"
        )

    if isinstance(jewel, FromNothingJewel):
        g = geom if geom is not None else get_default_geometry()
        try:
            g.resolve_keystone_nid(jewel.keystone_name)
        except KeyError:
            errors.append(f"From Nothing keystone {jewel.keystone_name!r} not found in tree-1.0.0.json")

    elif isinstance(jewel, ControlledMetamorphosisJewel):
        if jewel.ring_name not in CONTROLLED_METAMORPHOSIS_BASE_RINGS:
            errors.append(f"Unknown Controlled Metamorphosis ring_name {jewel.ring_name!r}")
        lo, hi = CONTROLLED_METAMORPHOSIS_ELE_RES_RANGE
        if _is_bad_real(jewel.all_ele_res_penalty) or not (lo <= float(jewel.all_ele_res_penalty) <= hi):
            errors.append(
                f"Controlled Metamorphosis all_ele_res_penalty={jewel.all_ele_res_penalty!r} outside [{lo}, {hi}]"
            )
        elif not float(jewel.all_ele_res_penalty).is_integer():
            errors.append(
                f"Controlled Metamorphosis all_ele_res_penalty={jewel.all_ele_res_penalty} must be an integer in [{int(lo)}, {int(hi)}]"
            )
        if _is_bad_real(jewel.chaos_res_penalty) or float(jewel.chaos_res_penalty) != 0.0:
            errors.append(
                f"Controlled Metamorphosis chaos_res_penalty={jewel.chaos_res_penalty!r} is illegal in PoE2 1.0 "
                "(removed in 0.4.0)"
            )

    elif isinstance(jewel, TimeLostJewel):
        errors.extend(jewel.validate_affixes(mods_dir=mods_dir))

    elif isinstance(jewel, PrismOfBeliefJewel):
        if not jewel.skill_name.strip():
            errors.append("Prism of Belief skill_name must be non-empty")
        else:
            try:
                canonicalize_poe2_skill_name(jewel.skill_name)
            except KeyError as exc:
                errors.append(f"Prism of Belief: {exc}")
        lo_l, hi_l = PRISM_OF_BELIEF_LEVEL_RANGE
        if isinstance(jewel.level_bonus, bool) or not isinstance(jewel.level_bonus, int):
            errors.append(f"Prism of Belief level_bonus must be int, not {type(jewel.level_bonus).__name__}")
        elif not (lo_l <= jewel.level_bonus <= hi_l):
            errors.append(f"Prism of Belief level_bonus={jewel.level_bonus} outside [{lo_l}, {hi_l}]")

    elif isinstance(jewel, FleshCrucibleJewel):
        g = geom if geom is not None else get_default_geometry()
        try:
            g.resolve_keystone_nid(jewel.keystone_name)
        except KeyError:
            errors.append(f"Flesh Crucible keystone {jewel.keystone_name!r} not found in tree-1.0.0.json")
        bounds = FLESH_CRUCIBLE_PENALTIES.get(jewel.penalty_type)
        if bounds is None:
            errors.append(f"Unknown Flesh Crucible penalty_type {jewel.penalty_type!r}")
        elif _is_bad_real(jewel.penalty_pct) or not (bounds[0] <= float(jewel.penalty_pct) <= bounds[1]):
            errors.append(f"Flesh Crucible penalty_pct={jewel.penalty_pct!r} outside [{bounds[0]}, {bounds[1]}]")
        elif not float(jewel.penalty_pct).is_integer():
            errors.append(
                f"Flesh Crucible penalty_pct={jewel.penalty_pct} must be an integer in [{int(bounds[0])}, {int(bounds[1])}]"
            )

    elif isinstance(jewel, MegalomaniacJewel):
        if len(jewel.notables) not in (2, 3):
            errors.append(f"Megalomaniac must have 2 or 3 notables, got {len(jewel.notables)}")
        g = geom if geom is not None else get_default_geometry()
        resolved_nids: set[str] = set()
        for entry in jewel.notables:
            try:
                nid = g.resolve_anointable_notable_nid(entry)
            except (KeyError, ValueError) as exc:
                errors.append(f"Megalomaniac: {exc}")
                continue
            if nid in resolved_nids:
                errors.append(f"Megalomaniac cannot roll duplicate notable {entry!r} (node {nid})")
            resolved_nids.add(nid)

    elif isinstance(jewel, AgainstTheDarknessJewel):
        if len(jewel.mods) != 2:
            errors.append(f"Against the Darkness must have exactly 2 active modifiers, got {len(jewel.mods)}")
        seen_keys: set[str] = set()
        for roll in jewel.mods:
            if roll.mod_key in seen_keys:
                errors.append(f"Against the Darkness cannot roll duplicate mod {roll.mod_key!r}")
            seen_keys.add(roll.mod_key)
            spec = AGAINST_THE_DARKNESS_MODS.get(roll.mod_key)
            if spec is None:
                errors.append(f"Against the Darkness mod {roll.mod_key!r} is not in the 21-mod active 1.0 pool")
            elif _is_bad_real(roll.value):
                errors.append(f"Against the Darkness mod {roll.mod_key}={roll.value!r} must be a finite real number")
            elif not (spec.min_val <= roll.value <= spec.max_val):
                errors.append(
                    f"Against the Darkness mod {roll.mod_key}={roll.value} outside PoE2 1.0 range "
                    f"[{spec.min_val}, {spec.max_val}]"
                )
            elif (
                float(spec.min_val).is_integer()
                and float(spec.max_val).is_integer()
                and not float(roll.value).is_integer()
            ):
                errors.append(
                    f"Against the Darkness mod {roll.mod_key}={roll.value} must be an integer in "
                    f"[{spec.min_val:g}, {spec.max_val:g}]"
                )

    elif isinstance(jewel, HeartOfTheWellJewel):
        if len(jewel.prefixes) != 2:
            errors.append(
                f"Heart of the Well requires exactly 2 Desecrated prefixes per PoE2DB 1.0, got {len(jewel.prefixes)}"
            )
        if len(jewel.suffixes) != 2:
            errors.append(
                f"Heart of the Well requires exactly 2 Desecrated suffixes per PoE2DB 1.0, got {len(jewel.suffixes)}"
            )
        seen_families: set[str] = set()
        seen_p: set[str] = set()
        for roll in jewel.prefixes:
            if roll.mod_key in seen_p:
                errors.append(f"Heart of the Well duplicate prefix {roll.mod_key!r}")
            seen_p.add(roll.mod_key)
            fam = HEART_OF_THE_WELL_MOD_FAMILIES.get(roll.mod_key)
            if fam is not None:
                if fam in seen_families:
                    errors.append(
                        f"Heart of the Well cannot roll multiple modifiers in family {fam!r} "
                        f"(duplicate on prefix {roll.mod_key!r})"
                    )
                seen_families.add(fam)
            spec = HEART_OF_THE_WELL_PREFIXES.get(roll.mod_key)
            if spec is None:
                errors.append(f"Heart of the Well prefix {roll.mod_key!r} not in 35-prefix pool")
            elif _is_bad_real(roll.value):
                errors.append(f"Heart of the Well prefix {roll.mod_key}={roll.value!r} must be a finite real number")
            elif not (spec.min_val <= roll.value <= spec.max_val):
                errors.append(
                    f"Heart of the Well prefix {roll.mod_key}={roll.value} outside [{spec.min_val}, {spec.max_val}]"
                )
            elif (
                float(spec.min_val).is_integer()
                and float(spec.max_val).is_integer()
                and not float(roll.value).is_integer()
            ):
                errors.append(
                    f"Heart of the Well prefix {roll.mod_key}={roll.value} must be an integer in "
                    f"[{spec.min_val:g}, {spec.max_val:g}]"
                )
        seen_s: set[str] = set()
        for roll in jewel.suffixes:
            if roll.mod_key in seen_s:
                errors.append(f"Heart of the Well duplicate suffix {roll.mod_key!r}")
            seen_s.add(roll.mod_key)
            fam = HEART_OF_THE_WELL_MOD_FAMILIES.get(roll.mod_key)
            if fam is not None:
                if fam in seen_families:
                    errors.append(
                        f"Heart of the Well cannot roll multiple modifiers in family {fam!r} "
                        f"(duplicate on suffix {roll.mod_key!r})"
                    )
                seen_families.add(fam)
            spec = HEART_OF_THE_WELL_SUFFIXES.get(roll.mod_key)
            if spec is None:
                errors.append(f"Heart of the Well suffix {roll.mod_key!r} not in 38-suffix pool")
            elif _is_bad_real(roll.value):
                errors.append(f"Heart of the Well suffix {roll.mod_key}={roll.value!r} must be a finite real number")
            elif not (spec.min_val <= roll.value <= spec.max_val):
                errors.append(
                    f"Heart of the Well suffix {roll.mod_key}={roll.value} outside [{spec.min_val}, {spec.max_val}]"
                )
            elif (
                float(spec.min_val).is_integer()
                and float(spec.max_val).is_integer()
                and not float(roll.value).is_integer()
            ):
                errors.append(
                    f"Heart of the Well suffix {roll.mod_key}={roll.value} must be an integer in "
                    f"[{spec.min_val:g}, {spec.max_val:g}]"
                )

    elif isinstance(jewel, GrandSpectrumJewel):
        if jewel.variant not in GRAND_SPECTRUM_VARIANT_STATS:
            errors.append(
                f"Invalid Grand Spectrum variant {jewel.variant!r}; expected one of {sorted(GRAND_SPECTRUM_VARIANT_STATS)}"
            )

    elif isinstance(jewel, TheAdornedJewel):
        if jewel.is_cultivated:
            r_lo, r_hi = THE_ADORNED_RARE_EFFECT_RANGE
            if _is_bad_real(jewel.rare_effect_pct) or not (r_lo <= float(jewel.rare_effect_pct) <= r_hi):
                errors.append(
                    f"The Adorned (Cultivated) rare_effect_pct={jewel.rare_effect_pct} outside PoE2 1.0 range "
                    f"[{r_lo:g}, {r_hi:g}]"
                )
            elif not float(jewel.rare_effect_pct).is_integer():
                errors.append(
                    f"The Adorned (Cultivated) rare_effect_pct={jewel.rare_effect_pct} must be an integer in "
                    f"[{r_lo:g}, {r_hi:g}]"
                )
            if jewel.cultivated_penalty_key is None:
                errors.append("The Adorned (Cultivated) requires a cultivated_penalty_key from the 9-mod pool")
            elif jewel.cultivated_penalty_key not in THE_ADORNED_CULTIVATED_PENALTIES:
                errors.append(
                    f"Unknown The Adorned cultivated_penalty_key {jewel.cultivated_penalty_key!r}; "
                    f"expected one of {sorted(THE_ADORNED_CULTIVATED_PENALTIES)}"
                )
            p_lo, p_hi = THE_ADORNED_CULTIVATED_PENALTY_RANGE
            if _is_bad_real(jewel.cultivated_penalty_value) or not (
                p_lo <= float(jewel.cultivated_penalty_value) <= p_hi
            ):
                errors.append(
                    f"The Adorned (Cultivated) cultivated_penalty_value={jewel.cultivated_penalty_value} "
                    f"outside PoE2 1.0 range [{p_lo:g}, {p_hi:g}]"
                )
            elif not float(jewel.cultivated_penalty_value).is_integer():
                errors.append(
                    f"The Adorned (Cultivated) cultivated_penalty_value={jewel.cultivated_penalty_value} "
                    f"must be an integer in [{p_lo:g}, {p_hi:g}]"
                )
        else:
            lo, hi = THE_ADORNED_EFFECT_RANGE
            if _is_bad_real(jewel.effect_pct) or not (lo <= float(jewel.effect_pct) <= hi):
                errors.append(f"The Adorned effect_pct={jewel.effect_pct} outside PoE2 1.0 range [{lo:g}, {hi:g}]")
            elif not float(jewel.effect_pct).is_integer():
                errors.append(f"The Adorned effect_pct={jewel.effect_pct} must be an integer in [{lo:g}, {hi:g}]")
            if (
                jewel.cultivated_penalty_key is not None
                or _is_bad_real(jewel.cultivated_penalty_value)
                or float(jewel.cultivated_penalty_value) != 0.0
            ):
                errors.append(
                    "Uncultivated The Adorned cannot carry a cultivated_penalty_key or cultivated_penalty_value"
                )
            if _is_bad_real(jewel.rare_effect_pct) or abs(float(jewel.rare_effect_pct)) > 1e-9:
                errors.append(f"Uncultivated The Adorned cannot carry non-zero rare_effect_pct={jewel.rare_effect_pct}")

    elif isinstance(jewel, HeroicTragedyJewel):
        if jewel.leader not in HEROIC_TRAGEDY_LEADERS:
            errors.append(
                f"Unknown Heroic Tragedy leader {jewel.leader!r}; expected one of {sorted(HEROIC_TRAGEDY_LEADERS)}"
            )
        lo_s, hi_s = HEROIC_TRAGEDY_SEED_RANGE
        if isinstance(jewel.seed, bool) or not isinstance(jewel.seed, int) or not (lo_s <= jewel.seed <= hi_s):
            errors.append(f"Heroic Tragedy seed={jewel.seed!r} must be an integer in [{lo_s}, {hi_s}]")

    elif isinstance(jewel, UndyingHateJewel):
        if jewel.leader not in UNDYING_HATE_LEADERS:
            errors.append(
                f"Unknown Undying Hate leader {jewel.leader!r}; expected one of {sorted(UNDYING_HATE_LEADERS)}"
            )
        lo_s, hi_s = UNDYING_HATE_SEED_RANGE
        if isinstance(jewel.seed, bool) or not isinstance(jewel.seed, int) or not (lo_s <= jewel.seed <= hi_s):
            errors.append(f"Undying Hate seed={jewel.seed!r} must be an integer in [{lo_s}, {hi_s}]")
        if len(jewel.desecrated_mods) > UNDYING_HATE_MAX_DESECRATIONS:
            errors.append(
                f"Undying Hate has {len(jewel.desecrated_mods)} desecrated mods (max {UNDYING_HATE_MAX_DESECRATIONS})"
            )
        seen_uh: set[str] = set()
        for roll in jewel.desecrated_mods:
            if roll.mod_key in seen_uh:
                errors.append(f"Undying Hate duplicate desecrated mod {roll.mod_key!r}")
            seen_uh.add(roll.mod_key)
            spec = UNDYING_HATE_DESECRATED_MODS.get(roll.mod_key)
            if spec is None:
                errors.append(f"Undying Hate desecrated mod {roll.mod_key!r} is not in the 18-mod PoE2 1.0.1 pool")
            elif _is_bad_real(roll.value) or not (spec.min_val <= float(roll.value) <= spec.max_val):
                errors.append(
                    f"Undying Hate desecrated mod {roll.mod_key}={roll.value} outside [{spec.min_val:g}, {spec.max_val:g}]"
                )
            elif (
                float(spec.min_val).is_integer()
                and float(spec.max_val).is_integer()
                and not float(roll.value).is_integer()
            ):
                errors.append(
                    f"Undying Hate desecrated mod {roll.mod_key}={roll.value} must be an integer in "
                    f"[{spec.min_val:g}, {spec.max_val:g}]"
                )

        if len(jewel.override_names) > 2:
            errors.append(f"Undying Hate has {len(jewel.override_names)} override_names (max 2)")
        if jewel.override_names:
            from sebbuild_poe2.core import timeless_engine as _te

            valid_ovs = _te.get_override_by_name()
            seen_ov: set[str] = set()
            for ov_nm in jewel.override_names:
                if ov_nm in seen_ov:
                    errors.append(f"Undying Hate duplicate override name {ov_nm!r}")
                seen_ov.add(ov_nm)
                if ov_nm not in valid_ovs:
                    errors.append(f"Undying Hate unknown override name {ov_nm!r}")

    elif isinstance(jewel, VoicesJewel):
        if (
            isinstance(jewel.sinister_sockets, bool)
            or not isinstance(jewel.sinister_sockets, int)
            or jewel.sinister_sockets not in VOICES_SOCKET_VARIANTS
        ):
            errors.append(
                f"Voices sinister_sockets={jewel.sinister_sockets!r} must be an integer in {sorted(VOICES_SOCKET_VARIANTS)}"
            )
        if jewel.allocated_sinister_sockets:
            if (
                isinstance(jewel.sinister_sockets, int)
                and not isinstance(jewel.sinister_sockets, bool)
                and len(jewel.allocated_sinister_sockets) != jewel.sinister_sockets
            ):
                errors.append(
                    f"Voices allocated_sinister_sockets length {len(jewel.allocated_sinister_sockets)} "
                    f"must equal sinister_sockets={jewel.sinister_sockets}"
                )
            if len(set(jewel.allocated_sinister_sockets)) != len(jewel.allocated_sinister_sockets):
                errors.append("Voices allocated_sinister_sockets contains duplicate socket IDs")
            for snid in jewel.allocated_sinister_sockets:
                if snid not in SINISTER_JEWEL_SOCKET_IDS:
                    errors.append(f"Voices allocated_sinister_sockets entry {snid!r} is not a valid Sinister socket")

    elif isinstance(jewel, SplitPersonalityJewel):
        if jewel.starting_class not in SPLIT_PERSONALITY_CLASS_ROOTS:
            errors.append(
                f"Unknown Split Personality starting_class {jewel.starting_class!r}; "
                f"expected one of {sorted(SPLIT_PERSONALITY_CLASS_ROOTS)}"
            )

    elif isinstance(jewel, PaleSovereignsDemandJewel):
        aff_map = load_pale_sovereign_affinities()
        lesser_spec = aff_map.get(jewel.lesser_affinity)
        if lesser_spec is None or lesser_spec.tier != "lesser":
            errors.append(
                f"Pale Sovereign's Demand lesser_affinity={jewel.lesser_affinity!r} is not a valid Lesser Affinity"
            )
        mod_spec = aff_map.get(jewel.moderate_affinity)
        if mod_spec is None or mod_spec.tier != "moderate":
            errors.append(
                f"Pale Sovereign's Demand moderate_affinity={jewel.moderate_affinity!r} is not a valid Moderate Affinity"
            )
        if jewel.greater_affinity is not None:
            gr_spec = aff_map.get(jewel.greater_affinity)
            if gr_spec is None or gr_spec.tier != "greater":
                errors.append(
                    f"Pale Sovereign's Demand greater_affinity={jewel.greater_affinity!r} is not a valid Greater Affinity"
                )

    elif isinstance(jewel, StandardRareJewel):
        if jewel.base_type not in STANDARD_RARE_BASE_TYPES:
            errors.append(f"Invalid StandardRareJewel base_type {jewel.base_type!r}")
        if len(jewel.mods) > 4:
            errors.append(f"StandardRareJewel has {len(jewel.mods)} explicit mods (max 4)")
        p = sum(1 for m in jewel.mods if m.affix_type == "prefix")
        s = sum(1 for m in jewel.mods if m.affix_type == "suffix")
        if jewel.has_liquid_contempt_fracture:
            if not ((p <= 2 and s <= 2) or (p <= 3 and s <= 1) or (p <= 1 and s <= 3)):
                errors.append(f"StandardRareJewel illegal fractured split {p}P/{s}S")
        elif p > 2 or s > 2:
            errors.append(f"StandardRareJewel illegal split {p}P/{s}S (max 2P/2S)")
        bpool = load_standard_rare_jewel_pool().get(jewel.base_type, {})
        seen_stat_keys: set[str] = set()
        seen_families: set[str] = set()
        for m in jewel.mods:
            if m.affix_type not in ("prefix", "suffix"):
                errors.append(
                    f"StandardRareJewel {m.stat_key!r} has invalid affix_type {m.affix_type!r} (expected 'prefix' or 'suffix')"
                )
            norm_sk = canonical_rare_jewel_stat_key(m.stat_key.strip().lower())
            if norm_sk in seen_stat_keys:
                errors.append(f"StandardRareJewel duplicate stat_key {m.stat_key!r} (canonical {norm_sk!r})")
            seen_stat_keys.add(norm_sk)
            if _is_bad_real(m.roll_quality) or not (0.0 <= float(m.roll_quality) <= 1.0):
                errors.append(
                    f"StandardRareJewel {m.stat_key!r} has invalid roll_quality={m.roll_quality!r} (must be finite in [0, 1])"
                )
            if _is_bad_real(m.value):
                errors.append(f"StandardRareJewel {m.stat_key!r} has non-finite value {m.value!r}")
            else:
                pspec = bpool.get(norm_sk)
                if pspec is not None:
                    if pspec.mod_family:
                        if pspec.mod_family in seen_families:
                            errors.append(
                                f"StandardRareJewel ({jewel.base_type}) duplicate mod family {pspec.mod_family!r}"
                            )
                        seen_families.add(pspec.mod_family)
                    if m.affix_type in ("prefix", "suffix") and m.affix_type != pspec.affix_type:
                        errors.append(
                            f"StandardRareJewel ({jewel.base_type}) {m.stat_key!r} affix_type={m.affix_type!r}, "
                            f"PoE2DB '{pspec.name}' is a {pspec.affix_type}"
                        )
                    if not (pspec.min_val <= float(m.value) <= pspec.max_val):
                        errors.append(
                            f"StandardRareJewel ({jewel.base_type}) {m.stat_key!r}={m.value} outside PoE2DB range "
                            f"[{pspec.min_val:g}, {pspec.max_val:g}]"
                        )
                    elif (
                        float(pspec.min_val).is_integer()
                        and float(pspec.max_val).is_integer()
                        and not float(m.value).is_integer()
                    ):
                        errors.append(
                            f"StandardRareJewel {m.stat_key!r}={m.value} must be an integer in "
                            f"[{pspec.min_val:g}, {pspec.max_val:g}]"
                        )

    return errors


# ---------------------------------------------------------------------------
# Jewel Obtainability Policy (Untargetable Random-Roll Combinations)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ExactRollMarketEvidence:
    """Verified market listing evidence for an exact random-roll jewel combination."""

    listing_count: int
    price_div: float | None = None
    snapshot_date: str = ""
    source: str = ""


#: Canonical key identifying an exact random-roll jewel combination: ``(family, sorted_canonical_mod_ids)``.
JewelExactRollKey = tuple[str, tuple[str, ...]]
#: Mapping of canonical exact-roll keys to verified market listing evidence (or raw listing count).
JewelMarketEvidence = Mapping[JewelExactRollKey, ExactRollMarketEvidence | int]

#: Jewel families whose exact random-roll combinations cannot be realistically bought or targeted
#: without verified exact-combination market listing evidence.
#:
#: PoE2 1.0 audit (2026-12-18 ``Conquerors of Wraeclast`` poe.ninja snapshot + ``data/poe2db_1.0/*.txt``):
#: - ``megalomaniac``: drops Corrupted & identified from Kosis in Simulacrum
#:   (``data/poe2db_1.0/Megalomaniac.txt:42-46,278-286,299-316``), rolling 2 or 3 distinct anointable
#:   non-starting notables out of 958 (``C(958,2)=458,403`` pairs, ``C(958,3)=146,077,756`` triples).
#:   Aggregate supply is 2,440 listings (floor 2.0 Div), yielding ~0.0053–0.0160 expected listings per
#:   exact pair and ~1.67e-5 per exact triple, with zero crafting or targeting path.
#: - Audited and NOT blocked: ``from_nothing`` (38 keystones, 3,313 listings), ``controlled_metamorphosis``
#:   (8 rings, 711 listings, Divinable), ``flesh_crucible`` (38*6=228, 1,636 listings), ``against_the_darkness``
#:   (21 active 1.0 mods / 25 listed, ``C(21,2)=210``, 1,242 listings, Divinable), ``prism_of_belief``
#:   (301 skills * 3 levels = 903, 10,000+ listings), ``heart_of_the_well`` (uncorrupted, 10,000+ listings,
#:   targetable via Well of Souls 3-choice unveil + ``Omen of Abyssal Echoes`` reroll per
#:   ``poe2db.tw/us/Omen_of_Abyssal_Echoes``), ``time_lost`` (craftable rare), ``standard_rare`` (craftable rare).
UNTARGETABLE_RANDOM_COMBO_JEWEL_FAMILIES: frozenset[str] = frozenset({"megalomaniac"})

#: Minimum verified listing count required to treat an exact random-roll jewel combination as obtainable.
MIN_VERIFIED_JEWEL_LISTINGS: int = 1

#: Committed verified exact-combination jewel market evidence (currently empty: no exact Megalomaniac
#: combination has verified trade listing evidence; ``pathofexile.com/api/trade2`` is Cloudflare-gated
#: and ``poe.ninja`` only reports aggregate family floors).
VERIFIED_JEWEL_MARKET_EVIDENCE: Mapping[JewelExactRollKey, ExactRollMarketEvidence] = MappingProxyType({})


def jewel_exact_roll_key(jewel: Jewel, *, geom: PassiveTreeGeometry | None = None) -> JewelExactRollKey | None:
    """Return canonical ``(family, sorted_ids)`` for families requiring exact-roll market evidence, else ``None``."""
    if jewel.family not in UNTARGETABLE_RANDOM_COMBO_JEWEL_FAMILIES:
        return None
    if isinstance(jewel, MegalomaniacJewel):
        g = geom if geom is not None else get_default_geometry()
        nids: list[str] = []
        for entry in jewel.notables:
            nid = _safe_canonical_notable_nid(entry, g)
            if nid is None:
                return None
            nids.append(nid)
        return ("megalomaniac", tuple(sorted(nids, key=int)))
    return None


def validate_jewel_obtainability(
    jewel: Jewel,
    *,
    geom: PassiveTreeGeometry | None = None,
    market_evidence: JewelMarketEvidence | None = None,
    min_listings: int = MIN_VERIFIED_JEWEL_LISTINGS,
) -> list[str]:
    """Return errors if ``jewel`` belongs to an untargetable random-combo family without verified market evidence."""
    if jewel.family not in UNTARGETABLE_RANDOM_COMBO_JEWEL_FAMILIES:
        return []
    key = jewel_exact_roll_key(jewel, geom=geom)
    evidence = VERIFIED_JEWEL_MARKET_EVIDENCE if market_evidence is None else market_evidence
    if key is not None and key in evidence:
        rec = evidence[key]
        count = rec.listing_count if isinstance(rec, ExactRollMarketEvidence) else int(rec)
        if count >= min_listings:
            return []
        return [
            (
                f"unobtainable {jewel.family}: exact roll combination {key[1]!r} has only {count} "
                f"verified listing(s) (minimum {min_listings} required)"
            )
        ]
    detail = f" {jewel.notables!r}" if isinstance(jewel, MegalomaniacJewel) else ""
    return [
        (
            f"unobtainable {jewel.family}: exact roll combination{detail} has no verified market listing "
            "evidence and cannot be realistically bought or targeted"
        )
    ]


def verified_exact_roll_price_div(
    jewel: Jewel,
    *,
    geom: PassiveTreeGeometry | None = None,
    market_evidence: JewelMarketEvidence | None = None,
) -> float | None:
    """Verified market price for an exact random-roll combination, if the evidence records one."""
    key = jewel_exact_roll_key(jewel, geom=geom)
    if key is None:
        return None
    evidence = VERIFIED_JEWEL_MARKET_EVIDENCE if market_evidence is None else market_evidence
    ev = evidence.get(key)
    if isinstance(ev, ExactRollMarketEvidence) and ev.price_div is not None:
        return float(ev.price_div)
    return None


def is_jewel_obtainable(
    jewel: Jewel,
    *,
    geom: PassiveTreeGeometry | None = None,
    market_evidence: JewelMarketEvidence | None = None,
    min_listings: int = MIN_VERIFIED_JEWEL_LISTINGS,
) -> bool:
    """Return True iff ``jewel`` satisfies the obtainability policy (not an unverified untargetable random combo)."""
    return not validate_jewel_obtainability(
        jewel,
        geom=geom,
        market_evidence=market_evidence,
        min_listings=min_listings,
    )


# ---------------------------------------------------------------------------
# Realistic PoE2 1.0 Market-Price Estimator & Tier Gating
# ---------------------------------------------------------------------------


def _roll_quality(val: float, lo: float, hi: float) -> float:
    fval, flo, fhi = float(val), float(lo), float(hi)
    if not (math.isfinite(fval) and math.isfinite(flo) and math.isfinite(fhi)):
        raise ValueError(f"Non-finite roll value ({val!r}, {lo!r}, {hi!r})")
    if fhi <= flo:
        return 1.0
    return max(0.0, min(1.0, (fval - flo) / (fhi - flo)))


def _corrupt_implicit_premium(implicit: CorruptImplicit | str | None) -> float:
    if implicit is None or isinstance(implicit, str):
        return 0.0
    if implicit.key == "corrupted_blood_immunity":
        return 14.0
    if implicit.key in ("immune_maim", "cannot_be_hindered", "cannot_be_blinded"):
        return 3.0
    if implicit.key == "chaos_res":
        return 1.5 + 1.5 * _roll_quality(implicit.value, 3.0, 7.0)
    if implicit.key in ("strength", "dexterity", "intelligence"):
        return 0.5 + 0.5 * _roll_quality(implicit.value, 4.0, 6.0)
    return 0.5 + 0.5 * _roll_quality(implicit.value, 5.0, 10.0)


def _safe_canonical_keystone(keystone_name_or_nid: str | int, geom: PassiveTreeGeometry) -> str:
    try:
        return geom.canonical_keystone_name(keystone_name_or_nid)
    except KeyError:
        return str(keystone_name_or_nid)


def _resolve_notable_nid_deterministic(entry: str | int, geom: PassiveTreeGeometry) -> str:
    """Resolve an anointable notable name/ID, picking the lowest numeric node ID for ambiguous names."""
    try:
        return geom.resolve_anointable_notable_nid(entry)
    except ValueError:
        nids = geom.notable_name_to_nids.get(str(entry))
        if nids:
            return min(nids, key=lambda s: (int(s) if s.isdigit() else float("inf"), s))
        raise


def _safe_canonical_notable_nid(entry: str | int, geom: PassiveTreeGeometry) -> str | None:
    try:
        return _resolve_notable_nid_deterministic(entry, geom)
    except (KeyError, ValueError):
        return None


def _safe_canonical_skill(skill_name: str) -> str:
    try:
        return canonicalize_poe2_skill_name(skill_name)
    except KeyError:
        return skill_name.strip()


def estimate_jewel_price_div(
    jewel: Jewel,
    *,
    geom: PassiveTreeGeometry | None = None,
    meta_skills: Iterable[str] = DEFAULT_META_SKILLS,
    meta_keystones: Iterable[str] = DEFAULT_META_KEYSTONES,
    ultra_meta_keystones: Iterable[str] | None = None,
    build_dump_stats: Iterable[str] = (),
    meta_notables: Iterable[str] = DEFAULT_META_NOTABLES,
    good_notables: Iterable[str] = (),
) -> float:
    """
    Deterministic PoE2 1.0 market-price estimator (in Divine Orbs) for tier gating.

    Canonicalizes keystone, skill, and notable inputs (case-insensitive names and numeric node IDs)
    so every accepted representation prices identically and distinct duplicate-name notables never collide.
    """
    g = geom if geom is not None else get_default_geometry()
    meta_skill_set = frozenset(_safe_canonical_skill(s) for s in meta_skills)
    meta_ks_set = frozenset(_safe_canonical_keystone(k, g) for k in meta_keystones)
    ultra_ks_set = (
        frozenset(_safe_canonical_keystone(k, g) for k in ultra_meta_keystones)
        if ultra_meta_keystones is not None
        else DEFAULT_ULTRA_META_KEYSTONES
    )
    dump_stat_set = frozenset(build_dump_stats)
    meta_notable_nids = frozenset(nid for n in meta_notables if (nid := _safe_canonical_notable_nid(n, g)) is not None)
    good_notable_nids = frozenset(nid for n in good_notables if (nid := _safe_canonical_notable_nid(n, g)) is not None)
    implicit_add = _corrupt_implicit_premium(jewel.corrupt_implicit)

    if isinstance(jewel, FromNothingJewel):
        ks_name = _safe_canonical_keystone(jewel.keystone_name, g)
        # If caller explicitly customized `ultra_meta_keystones`, honor it directly;
        # otherwise top-3 default ultra-meta keystones only command 85 Div if still in `meta_keystones`.
        if ks_name in ultra_ks_set and (ultra_meta_keystones is not None or ks_name in meta_ks_set):
            base = 85.0
        elif ks_name in meta_ks_set:
            base = 48.0
        elif ks_name in DEFAULT_MID_KEYSTONES:
            base = 9.0
        else:
            base = 1.0
        return round(base + implicit_add, 2)

    if isinstance(jewel, ControlledMetamorphosisJewel):
        ring_base_map: dict[str, float] = {
            "very_small": 0.9,
            "small": 1.1,
            "medium_small": 1.4,
            "medium": 4.0,
            "medium_large": 8.0,
            "large": 18.0,
            "very_large": 32.0,
            "massive": 48.0,
        }
        ring_base = ring_base_map.get(jewel.ring_name, 10.0)
        pen = jewel.all_ele_res_penalty
        if pen <= -16.0:
            res_mult = 0.85 + 0.05 * (pen + 20.0)
        elif pen <= -11.0:
            res_mult = 1.15 + 0.10 * (pen + 16.0)
        elif pen <= -7.0:
            res_mult = 1.65 + 0.25 * (pen + 11.0)
        else:
            res_mult = 2.65 + 0.425 * (pen + 7.0)
        return round(ring_base * res_mult + implicit_add, 2)

    if isinstance(jewel, TimeLostJewel):
        if jewel.base_type == "Diamond":
            base_map = {"small": 3.0, "medium": 10.0, "large": 18.0}
        else:
            base_map = {"small": 0.4, "medium": 2.5, "large": 5.0}
        price = base_map.get(jewel.radius_tier, 2.0)

        has_potency = jewel.small_effect_pct > 0.0
        has_supremacy = jewel.notable_effect_pct > 0.0
        q_pot = _roll_quality(jewel.small_effect_pct, *TIME_LOST_EFFECT_ROLL_RANGE) if has_potency else 0.0
        q_sup = _roll_quality(jewel.notable_effect_pct, *TIME_LOST_EFFECT_ROLL_RANGE) if has_supremacy else 0.0

        radius_scale = {"small": 1.0, "medium": 2.4, "large": 4.2}.get(jewel.radius_tier, 1.0)
        diamond_scale = 2.2 if jewel.base_type == "Diamond" else 1.0

        if has_potency and has_supremacy:
            avg_q = 0.5 * (q_pot + q_sup)
            price += (8.0 + 10.0 * avg_q) * radius_scale * diamond_scale
        elif has_potency or has_supremacy:
            q = q_pot if has_potency else q_sup
            price += (0.5 + 1.8 * q) * radius_scale * (1.5 if jewel.base_type == "Diamond" else 1.0)

        n_grants = len(jewel.small_grants) + len(jewel.notable_grants)
        if n_grants > 0:
            per_grant = (0.45 if jewel.radius_tier == "small" else 1.6) * (1.8 if jewel.base_type == "Diamond" else 1.0)
            price += n_grants * per_grant
            if jewel.total_explicit_mods >= 4:
                price *= 1.35 if jewel.radius_tier == "small" else 1.55

        if jewel.desecrated_mod is not None:
            price += 3.5 * (1.5 if jewel.base_type == "Diamond" else 1.0)

        if jewel.has_liquid_contempt_fracture:
            price = price * 1.5 + 12.0

        return round(price + implicit_add, 2)

    if isinstance(jewel, PrismOfBeliefJewel):
        is_meta = _safe_canonical_skill(jewel.skill_name) in meta_skill_set
        if is_meta:
            base = {1: 4.0, 2: 22.0, 3: 68.0}.get(jewel.level_bonus, 68.0)
        else:
            base = {1: 0.8, 2: 4.5, 3: 14.0}.get(jewel.level_bonus, 14.0)
        return round(base + implicit_add, 2)

    if isinstance(jewel, FleshCrucibleJewel):
        ks_name = _safe_canonical_keystone(jewel.keystone_name, g)
        if ks_name in meta_ks_set or ks_name in ultra_ks_set:
            ks_base = 22.0
        elif ks_name in DEFAULT_MID_KEYSTONES:
            ks_base = 6.0
        else:
            ks_base = 1.5

        universal_dumps = KEYSTONE_UNIVERSAL_DUMP_STATS.get(ks_name, frozenset())
        is_dump = jewel.penalty_type in dump_stat_set or jewel.penalty_type in universal_dumps
        if is_dump:
            arb_mult = 3.0
        elif jewel.penalty_type in ("less_damage", "less_ms"):
            arb_mult = 0.35
        else:
            arb_mult = 0.70

        roll_factor = max(0.55, 1.60 - 0.105 * (jewel.penalty_pct - 10.0))
        return round(ks_base * arb_mult * roll_factor + implicit_add, 2)

    if isinstance(jewel, MegalomaniacJewel):
        canonical_nids = [nid for n in jewel.notables if (nid := _safe_canonical_notable_nid(n, g)) is not None]
        n_meta = sum(1 for nid in canonical_nids if nid in meta_notable_nids)
        n_good = sum(1 for nid in canonical_nids if nid in good_notable_nids and nid not in meta_notable_nids)
        if n_meta >= 3:
            base = 160.0
        elif n_meta == 2 and n_good >= 1:
            base = 65.0
        elif n_meta == 2:
            base = 38.0
        elif n_meta == 1 and n_good >= 2:
            base = 24.0
        elif n_meta == 1 and n_good == 1:
            base = 10.0
        elif n_good >= 3:
            base = 18.0
        elif n_good == 2:
            base = 7.5
        elif n_meta == 1:
            base = 1.8
        elif n_good == 1:
            base = 1.1
        else:
            base = 0.5
        return round(base + implicit_add, 2)

    if isinstance(jewel, AgainstTheDarknessJewel):
        tiers: list[str] = []
        qualities: list[float] = []
        for roll in jewel.mods:
            spec = AGAINST_THE_DARKNESS_MODS.get(roll.mod_key)
            if spec is None:
                tiers.append("low")
                qualities.append(0.5)
            else:
                tiers.append(spec.market_tier)
                qualities.append(_roll_quality(roll.value, spec.min_val, spec.max_val))
        avg_q = sum(qualities) / len(qualities) if qualities else 0.5
        tier_rank = {"bis": 3, "high": 2, "mid": 1, "low": 0}
        pair = tuple(sorted(tiers, key=lambda t: tier_rank[t], reverse=True))
        if pair == ("bis", "bis"):
            base = 55.0 + 75.0 * avg_q
        elif pair == ("bis", "high"):
            base = 22.0 + 28.0 * avg_q
        elif pair == ("bis", "mid"):
            base = 8.0 + 8.0 * avg_q
        elif pair == ("bis", "low"):
            base = 3.5 + 3.5 * avg_q
        elif pair == ("high", "high"):
            base = 12.0 + 16.0 * avg_q
        elif pair in (("high", "mid"), ("mid", "mid")):
            base = 2.5 + 3.5 * avg_q
        else:
            base = 1.0 + 0.8 * avg_q
        return round(base + implicit_add, 2)

    if isinstance(jewel, HeartOfTheWellJewel):
        n_bis = 0
        n_high = 0
        qualities = []
        for roll in jewel.prefixes:
            spec = HEART_OF_THE_WELL_PREFIXES.get(roll.mod_key)
            if spec is not None:
                if spec.market_tier == "bis":
                    n_bis += 1
                elif spec.market_tier == "high":
                    n_high += 1
                qualities.append(_roll_quality(roll.value, spec.min_val, spec.max_val))
        for roll in jewel.suffixes:
            spec = HEART_OF_THE_WELL_SUFFIXES.get(roll.mod_key)
            if spec is not None:
                if spec.market_tier == "bis":
                    n_bis += 1
                elif spec.market_tier == "high":
                    n_high += 1
                qualities.append(_roll_quality(roll.value, spec.min_val, spec.max_val))
        avg_q = sum(qualities) / len(qualities) if qualities else 0.5
        if n_bis >= 4:
            base = 95.0 + 85.0 * avg_q
        elif n_bis == 3:
            base = 42.0 + 30.0 * avg_q
        elif n_bis == 2 and n_high >= 2:
            base = 24.0 + 20.0 * avg_q
        elif n_bis == 2 and n_high == 1:
            base = 14.0 + 14.0 * avg_q
        elif n_bis == 2:
            base = 8.0 + 6.0 * avg_q
        elif n_bis == 1 and n_high >= 2:
            base = 7.0 + 6.0 * avg_q
        elif n_bis == 1 or n_high >= 2:
            base = 2.5 + 3.0 * avg_q
        else:
            base = 1.0 + 0.8 * avg_q
        return round(base + implicit_add, 2)

    if isinstance(jewel, GrandSpectrumJewel):
        variant_base = {"sapphire": 1.5, "ruby": 6.0, "emerald": 8.0}
        base = variant_base.get(jewel.variant, 2.0)
        return round(base + implicit_add, 2)

    if isinstance(jewel, TheAdornedJewel):
        if jewel.is_cultivated:
            r_lo, r_hi = THE_ADORNED_RARE_EFFECT_RANGE
            q = _roll_quality(jewel.rare_effect_pct, r_lo, r_hi)
            # Anchored to `uniques_1.0.json` `the_adorned_cult_rare_jewels` (100.0 Div mid-roll, chase tier)
            base = 60.0 + 40.0 * q + 80.0 * (q**2)
        else:
            lo, hi = THE_ADORNED_EFFECT_RANGE
            q = _roll_quality(jewel.effect_pct, lo, hi)
            base = 2.0 + 18.0 * q + 140.0 * (q**3)
        return round(base + implicit_add, 2)

    if isinstance(jewel, HeroicTragedyJewel):
        # Anchored to `uniques_1.0.json` market_price_div = 0.3019
        return round(0.30 + implicit_add, 2)

    if isinstance(jewel, UndyingHateJewel):
        # Anchored to `uniques_1.0.json` market_price_div = 1.13, scaling with desecrated mods (unstable risk)
        n_des = len(jewel.desecrated_mods)
        base = 1.13 + (0.0 if n_des == 0 else (1.5 * (2.2 ** (n_des - 1))))
        return round(base + implicit_add, 2)

    if isinstance(jewel, VoicesJewel):
        if isinstance(jewel.sinister_sockets, bool) or not isinstance(jewel.sinister_sockets, int):
            raise TypeError(f"VoicesJewel.sinister_sockets must be int, not {type(jewel.sinister_sockets).__name__}")
        if jewel.sinister_sockets not in VOICES_SOCKET_VARIANTS:
            raise ValueError(
                f"Invalid Voices sinister_sockets={jewel.sinister_sockets!r}; "
                f"expected an integer in {sorted(VOICES_SOCKET_VARIANTS)}"
            )
        # Anchored to `uniques_1.0.json` market_price_div = 215.4 (chase; 4 Sinister sockets is BiS)
        socket_base = {2: 65.0, 3: 130.0, 4: 215.4}
        base = socket_base[jewel.sinister_sockets]
        return round(base + implicit_add, 2)

    if isinstance(jewel, SplitPersonalityJewel):
        return round(2.0 + implicit_add, 2)

    if isinstance(jewel, PaleSovereignsDemandJewel):
        # Anchored to `uniques_1.0.json` tier_variants: base 9.0 Div, with Greater Affinity BiS 30.0 Div
        base = 30.0 if jewel.greater_affinity is not None else 9.0
        return round(base + implicit_add, 2)

    if isinstance(jewel, StandardRareJewel):
        n = len(jewel.mods)
        if n == 0:
            base = 0.05
        else:
            rqs: list[float] = []
            for m in jewel.mods:
                rq = float(m.roll_quality)
                if not math.isfinite(rq):
                    raise ValueError(f"StandardRareJewel {m.stat_key!r} has non-finite roll_quality={m.roll_quality!r}")
                rqs.append(max(0.0, min(1.0, rq)))
            avg_q = sum(rqs) / n
            if n <= 2:
                base = 0.2 + 0.3 * avg_q
            elif n == 3:
                base = 0.7 + 1.1 * avg_q
            else:
                base = 2.5 + 22.0 * (avg_q**2)
            if jewel.has_liquid_contempt_fracture:
                base = base * 1.5 + 10.0
        return round(base + implicit_add, 2)

    raise TypeError(f"Unsupported jewel type: {type(jewel).__name__}")


def is_jewel_legal_for_tier(
    jewel: Jewel,
    tier: str,
    *,
    geom: PassiveTreeGeometry | None = None,
    meta_skills: Iterable[str] = DEFAULT_META_SKILLS,
    meta_keystones: Iterable[str] = DEFAULT_META_KEYSTONES,
    ultra_meta_keystones: Iterable[str] | None = None,
    build_dump_stats: Iterable[str] = (),
    meta_notables: Iterable[str] = DEFAULT_META_NOTABLES,
    good_notables: Iterable[str] = (),
    enforce_obtainability: bool = True,
    market_evidence: JewelMarketEvidence | None = None,
) -> bool:
    """
    Return True iff `tier` is a valid PoE2 endgame tier, `jewel` passes PoE2 1.0 mechanics checks,
    satisfies obtainability (when `enforce_obtainability=True`), and its estimated price fits `tier`'s
    single-jewel cap. Returns False (never raises) on unknown tier.
    """
    budget = TIER_JEWEL_BUDGETS.get(tier)
    if budget is None:
        return False
    if validate_jewel_mechanics(jewel, geom=geom):
        return False
    if enforce_obtainability and validate_jewel_obtainability(jewel, geom=geom, market_evidence=market_evidence):
        return False
    price = estimate_jewel_price_div(
        jewel,
        geom=geom,
        meta_skills=meta_skills,
        meta_keystones=meta_keystones,
        ultra_meta_keystones=ultra_meta_keystones,
        build_dump_stats=build_dump_stats,
        meta_notables=meta_notables,
        good_notables=good_notables,
    )
    verified_px = verified_exact_roll_price_div(jewel, geom=geom, market_evidence=market_evidence)
    if verified_px is not None:
        price = verified_px
    return price <= budget.max_single_div


def validate_jewel_loadout_structural(
    jewels: Sequence[Jewel],
    allocated_nodes: Iterable[str | int],
    geom: PassiveTreeGeometry,
) -> tuple[dict[str, Jewel], list[str]]:
    """Shared structural socket, Voices Sinister-unlock, Limit: 1/3, Historic exclusion & mechanics validation."""
    alloc_set = {str(n) for n in allocated_nodes}
    voices_unlocked_sockets: set[str] = set()
    for jw in jewels:
        if (
            isinstance(jw, VoicesJewel)
            and jw.socket_nid in alloc_set
            and jw.socket_nid in geom.regular_jewel_sockets
            and jw.socket_nid not in geom.sinister_jewel_sockets
            and not validate_jewel_mechanics(jw, geom=geom)
        ):
            voices_unlocked_sockets.update(jw.effective_sinister_sockets())
    effective_alloc_sockets = alloc_set | voices_unlocked_sockets

    jewel_by_sock: dict[str, Jewel] = {}
    family_counts: dict[str, int] = {}
    group_counts: dict[str, int] = {}
    errors: list[str] = []

    for idx, jewel in enumerate(jewels):
        sid = jewel.socket_nid
        if not geom.is_regular_jewel_socket(sid):
            errors.append(f"Jewel #{idx} ({jewel.family}) targets non-regular jewel socket {sid!r}")
        elif sid not in effective_alloc_sockets:
            if sid in geom.sinister_jewel_sockets:
                errors.append(
                    f"Jewel #{idx} ({jewel.family}) targets Sinister jewel socket {sid!r} not unlocked by Voices"
                )
            else:
                errors.append(f"Jewel #{idx} ({jewel.family}) targets unallocated jewel socket {sid!r}")
        elif sid in jewel_by_sock:
            errors.append(
                f"Duplicate jewel socket {sid!r}: occupied by both {jewel_by_sock[sid].family!r} and {jewel.family!r}"
            )
        else:
            jewel_by_sock[sid] = jewel

        fam = jewel.family
        family_counts[fam] = family_counts.get(fam, 0) + 1
        if jewel.unique_limit is not None and family_counts[fam] > jewel.unique_limit:
            errors.append(f"Unique jewel family {fam!r} exceeds Limit: {jewel.unique_limit}")
        lim_grp = getattr(jewel, "limited_to_group", None)
        if lim_grp:
            group_counts[lim_grp] = group_counts.get(lim_grp, 0) + 1
            if group_counts[lim_grp] > 1:
                errors.append(
                    f"Mutual exclusion violation: {lim_grp} jewels exceed Limit: 1 "
                    "(Heroic Tragedy and Undying Hate cannot both be equipped)"
                )

        for err in validate_jewel_mechanics(jewel, geom=geom):
            errors.append(f"Jewel #{idx} ({fam}): {err}")

    return jewel_by_sock, errors


def validate_jewel_loadout(
    jewels: Sequence[Jewel],
    tier: str,
    allocated_nodes: Iterable[str | int],
    geom: PassiveTreeGeometry,
    *,
    disconnected_nodes: Iterable[str | int] = (),
    ascendancy_id: str = "",
    unlocked_nodes: Iterable[str | int] = (),
    eligible_nodes: Iterable[str | int] | None = None,
    meta_skills: Iterable[str] = DEFAULT_META_SKILLS,
    meta_keystones: Iterable[str] = DEFAULT_META_KEYSTONES,
    ultra_meta_keystones: Iterable[str] | None = None,
    build_dump_stats: Iterable[str] = (),
    meta_notables: Iterable[str] = DEFAULT_META_NOTABLES,
    good_notables: Iterable[str] = (),
    enforce_obtainability: bool = True,
    market_evidence: JewelMarketEvidence | None = None,
) -> JewelLoadoutValidation:
    """
    Validate a complete jewel loadout against PoE2 1.0 rules and market-price tier caps:
    - Valid endgame tier (unknown tiers return structured failure without raising)
    - Distinct allocated regular jewel sockets
    - `Limit: 1` per unique jewel family
    - Valid PoE2 1.0 mod pools, roll ranges, Corrupted-drop rules, and affix splits
    - Per-jewel (`max_single_div`) and total-loadout (`max_total_div`) price budget caps
    - Optional disconnected passive allocation legality (`unlockConstraint` + no outward chaining)
    """
    errors: list[str] = []
    budget = TIER_JEWEL_BUDGETS.get(tier)
    if budget is None:
        errors.append(f"Unknown endgame tier {tier!r}; expected one of {sorted(TIER_JEWEL_BUDGETS)}")

    # Materialize all iterable market-reference arguments once so generators work across every jewel
    meta_skill_set = frozenset(meta_skills)
    meta_ks_set = frozenset(meta_keystones)
    ultra_ks_set = frozenset(ultra_meta_keystones) if ultra_meta_keystones is not None else None
    dump_stat_set = frozenset(build_dump_stats)
    meta_notable_set = frozenset(meta_notables)
    good_notable_set = frozenset(good_notables)

    alloc_set = {str(n) for n in allocated_nodes}
    # Pre-scan equipped Voices jewels (in allocated non-Sinister regular sockets) to unlock Sinister sockets
    voices_unlocked_sockets: set[str] = set()
    for jw in jewels:
        if (
            isinstance(jw, VoicesJewel)
            and jw.socket_nid in alloc_set
            and jw.socket_nid in geom.regular_jewel_sockets
            and jw.socket_nid not in geom.sinister_jewel_sockets
            and not validate_jewel_mechanics(jw, geom=geom)
        ):
            voices_unlocked_sockets.update(jw.effective_sinister_sockets())
    effective_alloc_sockets = alloc_set | voices_unlocked_sockets

    used_sockets: set[str] = set()
    family_counts: dict[str, int] = {}
    group_counts: dict[str, int] = {}
    prices: list[float] = []

    for idx, jewel in enumerate(jewels):
        # 1. Socket legality & distinctness
        sid = jewel.socket_nid
        if not geom.is_regular_jewel_socket(sid):
            errors.append(f"Jewel #{idx} ({jewel.family}) targets non-regular jewel socket {sid!r}")
        elif sid not in effective_alloc_sockets:
            if sid in geom.sinister_jewel_sockets:
                errors.append(
                    f"Jewel #{idx} ({jewel.family}) targets Sinister jewel socket {sid!r} not unlocked by Voices"
                )
            else:
                errors.append(f"Jewel #{idx} ({jewel.family}) targets unallocated jewel socket {sid!r}")
        if sid in used_sockets:
            errors.append(f"Duplicate jewel socket {sid!r} occupied by multiple jewels")
        used_sockets.add(sid)

        # 2. Unique Limit: 1 enforcement & Limited-To group mutual exclusion (e.g. `Historic`)
        fam = jewel.family
        family_counts[fam] = family_counts.get(fam, 0) + 1
        if jewel.unique_limit is not None and family_counts[fam] > jewel.unique_limit:
            errors.append(f"Unique jewel family {fam!r} exceeds Limit: {jewel.unique_limit}")
        lim_grp = getattr(jewel, "limited_to_group", None)
        if lim_grp:
            group_counts[lim_grp] = group_counts.get(lim_grp, 0) + 1
            if group_counts[lim_grp] > 1:
                errors.append(
                    f"Mutual exclusion violation: {lim_grp} jewels exceed Limit: 1 "
                    "(Heroic Tragedy and Undying Hate cannot both be equipped)"
                )

        # 3. Per-jewel 1.0 mechanical legality
        mech_errors = validate_jewel_mechanics(jewel, geom=geom)
        for err in mech_errors:
            errors.append(f"Jewel #{idx} ({fam}): {err}")

        # 3b. Obtainability gating (reject untargetable random-combo families without market evidence)
        if enforce_obtainability and not mech_errors:
            for err in validate_jewel_obtainability(jewel, geom=geom, market_evidence=market_evidence):
                errors.append(f"Jewel #{idx} ({fam}): {err}")

        # 4. Price estimation & single-jewel cap (skip pricing on mechanically invalid jewels so we never crash)
        if mech_errors:
            prices.append(0.0)
            continue

        price = estimate_jewel_price_div(
            jewel,
            geom=geom,
            meta_skills=meta_skill_set,
            meta_keystones=meta_ks_set,
            ultra_meta_keystones=ultra_ks_set,
            build_dump_stats=dump_stat_set,
            meta_notables=meta_notable_set,
            good_notables=good_notable_set,
        )
        verified_px = verified_exact_roll_price_div(jewel, geom=geom, market_evidence=market_evidence)
        if verified_px is not None:
            price = verified_px
        prices.append(price)
        if budget is not None and price > budget.max_single_div:
            errors.append(
                f"Jewel #{idx} ({fam}) estimated at {price:.2f} Div exceeds {tier} single-jewel cap "
                f"({budget.max_single_div:.2f} Div)"
            )

    total_price = round(sum(prices), 2)
    if budget is not None and total_price > budget.max_total_div:
        errors.append(
            f"Total jewel loadout estimated at {total_price:.2f} Div exceeds {tier} total cap "
            f"({budget.max_total_div:.2f} Div)"
        )

    disc_report: DisconnectedAllocationReport | None = None
    disc_list = [str(n) for n in disconnected_nodes]
    if disc_list:
        disc_report = geom.validate_disconnected_allocations(
            alloc_set,
            disc_list,
            jewels,
            ascendancy_id=ascendancy_id,
            unlocked_nodes=unlocked_nodes,
            eligible_nodes=eligible_nodes,
        )
        if not disc_report.valid:
            errors.extend(disc_report.errors)

    return JewelLoadoutValidation(
        valid=(len(errors) == 0),
        tier=tier,
        total_price_div=total_price,
        per_jewel_prices=tuple(prices),
        errors=tuple(errors),
        disconnected_report=disc_report,
    )


# ---------------------------------------------------------------------------
# PoE2DB-Strict Standard Rare Jewel Pool, Roll Quality & Publishability (shared by every build)
# ---------------------------------------------------------------------------

#: PoE2 allows 4 explicit mods on a Rare Jewel; non-Chase publishable builds assume <= 3 *ideal* mods.
STANDARD_RARE_PUBLISHABLE_MAX_MODS: int = 3
#: Chase-tier publishable builds allow up to 4 legal mods (`2P+2S`, or fractured `3P+1S`/`1P+3S`).
CHASE_RARE_PUBLISHABLE_MAX_MODS: int = 4


@dataclass(frozen=True)
class RareJewelPoolSpec:
    """Exact PoE2DB 1.0 roll range for one canonical Standard Rare Jewel `stat_key` on one base."""

    stat_key: str
    base_type: str
    affix_type: Literal["prefix", "suffix"]
    mod_family: str
    name: str
    min_val: float
    max_val: float
    template: str


#: (PoE2DB `Name`, first `ModFamilyList` entry) -> canonical `RareJewelMod.stat_key` (union of Invoker + MAA keys).
STANDARD_RARE_POE2DB_TO_STAT_KEY: dict[tuple[str, str], str] = {
    ("Angry", "MaximumRage"): "max_rage",
    ("Empowering", "ExertedAttackDamage"): "inc_empowered",
    ("Clashing", "MeleeDamage"): "inc_melee",
    ("Combat", "AttackDamage"): "inc_attack",
    ("Sharpened", "PhysicalDamagePercent"): "inc_phys",
    ("Vicious", "SpecificWeaponDamage"): "inc_sword",
    ("Lethal", "SpecificWeaponDamage"): "inc_dagger",
    ("Armoured", "IncreasedPhysicalDamageReductionRatingPercent"): "inc_armour",
    ("Blasting", "AreaOfEffect"): "inc_aoe",
    ("Flaming", "FireDamagePercentage"): "inc_fire",
    ("Chilling", "ColdDamagePercentage"): "inc_cold",
    ("Humming", "LightningDamagePercentage"): "inc_light",
    ("Chaotic", "IncreasedChaosDamage"): "inc_chaos",
    ("Prismatic", "ElementalDamagePercent"): "inc_ele",
    ("Shattering", "ArmourBreak"): "armour_break_inc",
    ("Accurate", "IncreasedAccuracyPercent"): "inc_acc",
    ("Evasive", "EvasionRatingPercent"): "inc_evasion",
    ("Shimmering", "EnergyShieldPercent"): "inc_es",
    ("Serene", "EnergyShieldDelay"): "faster_es_recharge_start",
    ("Surprising", "AmbushDamage"): "inc_ambush",
    ("Slaying", "DamageVsRareOrUnique"): "inc_dmg_vs_rare_unique",
    ("Deepening", "ShadeLife"): "shade_life",
    ("of Night", "ShadeDuration"): "shade_dur_inc",
    ("of Potency", "CriticalStrikeMultiplier"): "inc_crit_dmg",
    ("of Raging", "RageOnHit"): "rage_on_melee_hit",
    ("of Frenzy", "LifeLeech"): "inc_life_leeched",
    ("of Regeneration", "LifeRegenerationRate"): "inc_life_regen_rate",
    ("of the Phoenix", "MaximumFireResist"): "max_fire_res",
    ("of the Kraken", "MaximumColdResist"): "max_cold_res",
    ("of the Leviathan", "MaximumLightningResistance"): "max_light_res",
    ("of Rallying", "WarcryCooldownSpeed"): "warcry_cdr",
    ("of Lungs", "WarcrySpeed"): "warcry_speed",
    ("of Haemophilia", "BleedDuration"): "bleed_duration_inc",
    ("of Resonating", "ArmourBreakDuration"): "inc_armour_break_dur",
    ("of Alacrity", "IncreasedAttackSpeed"): "inc_as",
    ("of Enchanting", "IncreasedCastSpeed"): "cast_speed",
    ("of Chronomancy", "CooldownRecovery"): "cdr",
    ("of Speed", "MovementVelocity"): "inc_ms",
    ("of Thirsting", "ManaLeechAmount"): "inc_mana_leeched",
    ("of Energy", "ManaRegeneration"): "mana_regen_pct",
    ("of Mind", "DamageRemovedFromManaBeforeLife"): "mom_pct",
    ("of Enduring", "AilmentThreshold"): "ele_ailment_threshold_inc",
    ("of Withstanding", "IncreasedStunThreshold"): "stun_threshold_inc",
    # Additional PoE2 1.0 Ruby / Emerald / Sapphire rare jewel modifiers
    ("Protecting", "IncreasedBlockChance"): "inc_block",
    ("Rancorous", "CriticalAilmentEffect"): "crit_ailment_mag",
    ("Exploiting", "DamagevsArmourBrokenEnemies"): "inc_dmg_vs_armour_broken",
    ("Searing", "FireResistancePenetration"): "pen_fire",
    ("of Ignition", "IgniteChanceIncrease"): "inc_flammability_mag",
    ("Burning", "IgniteEffect"): "ignite_mag_inc",
    ("of Lengthening", "SkillEffectDuration"): "skill_dur_inc",
    ("of Fending", "Knockback"): "inc_knockback_dist",
    ("of Sacrifice", "LifeCost"): "mana_cost_to_life_pct",
    ("Beating", "SpecificWeaponDamage"): "inc_mace",
    ("of Thumping", "MaceStun"): "mace_stun_buildup",
    ("Companion", "MinionAreaOfEffect"): "minion_aoe",
    ("Fortuitous", "MinionLife"): "minion_life",
    ("of Confidence", "MinionPhysicalDamageReduction"): "minion_pdr_pct",
    ("of Retribution", "GainRage"): "rage_when_hit",
    ("Shielding", "ShieldArmourIncrease"): "inc_shield_defences",
    ("of Stunning", "StunDamageIncrease"): "stun_buildup_inc",
    ("Haemorrhaging", "BleedingDamage"): "inc_bleed_mag",
    ("Retaliating", "Thorns"): "inc_thorns_dmg",
    ("Shaman's", "TotemDamage"): "inc_totem_dmg",
    ("Carved", "IncreasedTotemLife"): "inc_totem_life",
    ("of Ancestry", "SummonTotemCastSpeed"): "inc_totem_placement_speed",
    ("Yelling", "WarcryDamage"): "inc_warcry_dmg",
    ("of Valour", "BannerValourGained"): "inc_banner_glory",
    ("Rallying", "BannerArea"): "inc_banner_aoe",
    ("of Inspiring", "BannerDuration"): "inc_banner_duration",
    ("Iconic", "PresenceRadius"): "presence_aoe_inc",
    ("of Kinesis", "SanddiskArea"): "sand_disk_aoe_inc",
    ("of Hurling", "SanddiskTravelDistance"): "sand_disk_travel_distance_inc",
    ("of Apocalypse", "SurpassingChanceFissure"): "surpassing_chance_fissure",
    ("Bestial", "DamageForm"): "inc_dmg_shapeshifted",
    ("Overgrown", "DamageForm"): "inc_plant_dmg",
    ("of Ailing", "AilmentChance"): "ailment_chance_inc",
    ("Acrimonious", "AilmentEffect"): "ailment_mag",
    ("Stifling", "BlindEffect"): "blind_effect_inc",
    ("Precise", "SpecificWeaponAccuracy"): "bow_acc_inc",
    ("Perforating", "SpecificWeaponDamage"): "inc_bow",
    ("of Chaining", "ChainFromTerrain"): "chain_from_terrain_chance",
    ("of the Woodland", "CharmDuration"): "charm_duration",
    ("of the Thicker", "CharmChargesGained"): "charm_charges_gained",
    ("Verdant", "CharmDamageWhileUsing"): "inc_dmg_active_charm",
    ("Bolting", "CrossbowDamage"): "inc_crossbow",
    ("of Reloading", "CrossbowReloadSpeed"): "crossbow_reload_speed",
    ("of Suffusion", "DamagingAilmentDuration"): "damaging_ailment_duration",
    ("of Diminishing", "DebuffTime"): "faster_debuff_expiry_pct",
    ("of Suffering", "ElementalAilmentDuration"): "ele_ailment_duration",
    ("of Decrepifying", "FasterAilmentDamage"): "faster_ailment_dmg",
    ("of Gathering", "BeltFlaskChargesGained"): "flask_charges_gained",
    ("of Prolonging", "FlaskDuration"): "flask_duration",
    ("of Forking", "ForkingProjectiles"): "fork_extra_proj_chance",
    ("Heralding", "HeraldDamage"): "herald_dmg_inc",
    ("of Recovery", "FlaskLifeRecovery"): "flask_life_rec_inc",
    ("of Pathfinding", "FlaskChargeGenerationPercent"): "life_flask_charges_gained",
    ("Surging", "LightningResistancePenetration"): "pen_light",
    ("of Quenching", "FlaskManaRecovery"): "flask_mana_recovery",
    ("of Fountains", "FlaskChargeGenerationPercent"): "mana_flask_charges_gained",
    ("of Targeting", "CurseCastSpeed"): "mark_use_speed",
    ("of Tracking", "MarkDuration"): "mark_duration",
    ("Marking", "CurseEffectiveness"): "mark_effect_inc",
    ("of Piercing", "ChanceToPierce"): "surpassing_chance_pierce",
    ("of Pinning", "PinBuildup"): "pin_buildup_inc",
    ("Venomous", "PoisonEffect"): "poison_mag_inc",
    ("of Infection", "PoisonDuration"): "poison_duration",
    ("Archer's", "ProjectileDamage"): "inc_proj",
    ("Soaring", "ProjectileSpeed"): "proj_speed_inc",
    ("Monk's", "SpecificWeaponDamage"): "inc_quarterstaff",
    ("of Glaciers", "QuarterstaffFreezeBuildup"): "quarterstaff_freeze_buildup",
    ("Fletching", "EquipmentModifierEffect"): "inc_quiver_bonuses",
    ("of Shocking", "ShockChanceIncrease"): "shock_chance_inc",
    ("of Paralyzing", "ShockDuration"): "shock_duration",
    ("Jolting", "ShockEffect"): "shock_mag_inc",
    ("of Hastening", "SlowPotency"): "reduced_slow_potency_pct",
    ("Spearheaded", "SpearDamage"): "inc_spear",
    ("of Stoutness", "IncreasedStunThresholdIfNoRecentStun"): "stun_threshold_no_recent_stun",
    ("Retreating", "ProjectileDamageIfMeleeHitRecently"): "inc_proj_dmg_recent_melee",
    ("Engaging", "MeleeDamageIfProjectileHitRecently"): "inc_melee_dmg_recent_proj",
    ("Parrying", "AllDamage"): "inc_parry_dmg",
    ("of Unsettling", "ParriedDebuff"): "parried_debuff_duration",
    ("of Biding", "StunThresholdDuringParry"): "stun_threshold_during_parry",
    ("Kinship", "CompanionDamage"): "inc_companion_dmg",
    ("Kindred", "CompanionLife"): "inc_companion_life",
    ("Hazardous", "HazardDamage"): "inc_hazard_dmg",
    ("of Scavenging", "TrapCooldownRecovery"): "trap_cdr",
    ("Shanking", "ImpaleEffect"): "impale_mag_inc",
    ("Sadistic", "ImpaleSurpassingChanceExtraction"): "surpassing_chance_impale_extract",
    ("of Suffering", "AdditionalMaximumImpale"): "max_impales",
    ("of Rearming", "HazardRearmChance"): "hazard_rearm_chance",
    ("Clustered", "HazardRearmChance"): "inc_fragment_dmg",
    ("of Frost", "IncreasedChillDuration"): "chill_duration",
    ("Numbing", "ColdResistancePenetration"): "pen_cold",
    ("Necromantic", "AllDamage"): "inc_dmg_recent_corpse",
    ("Expanding", "CurseAreaOfEffect"): "curse_aoe_inc",
    ("of Chanting", "CurseDelay"): "faster_curse_activation_pct",
    ("of Continuation", "BaseCurseDuration"): "curse_duration",
    ("Hexing", "CurseEffectiveness"): "curse_mag_inc",
    ("of Generation", "Energy"): "meta_energy_gain_inc",
    ("Focusing", "FocusEnergyShield"): "inc_focus_es",
    ("of Freezing", "FreezeDamageIncrease"): "freeze_buildup_inc",
    ("of Snowbreathing", "FreezeThreshold"): "freeze_threshold",
    ("of Success", "MaximumLifeOnKillPercent"): "recover_life_on_kill",
    ("of Infusion", "DamageTakenGainedAsLife"): "recoup_life_pct",
    ("of Osmosis", "ManaGainedOnKillPercentage"): "mana_on_kill_pct",
    ("of Orchestration", "MinionAttackSpeedAndCastSpeed"): "minion_attack_speed",
    ("of Righteousness", "MinionChaosResistance"): "minion_chaos_res",
    ("of Gripping", "MinionCriticalStrikeMultiplier"): "minion_crit_dmg",
    ("Authoritative", "MinionDamage"): "minion_inc_dmg",
    ("of Acclimatisation", "MinionElementalResistances"): "minion_ele_res",
    ("of Offering", "OfferingDuration"): "offering_duration",
    ("Sacrificial", "OfferingLife"): "offering_life",
    ("Mystic", "WeaponCasterDamagePrefix"): "inc_spell",
    ("of Barriers", "StunThresholdfromEnergyShield"): "es_to_stun_threshold",
    ("of Inuring", "AilmentThresholdfromEnergyShield"): "es_to_ailment_threshold",
    ("Trapping", "TrapDamage"): "inc_trap_dmg",
    ("Triggered", "DamageWithTriggeredSpells"): "inc_triggered_spell_dmg",
    ("Withering", "WitheredEffect"): "wither_mag_inc",
}

#: Legacy optimizer aliases -> canonical key (Invoker historically used different names for the same mods).
STANDARD_RARE_STAT_KEY_ALIASES: dict[str, str] = {
    "es_pct": "inc_es",
    "crit_multi": "inc_crit_dmg",
    "attack_speed": "inc_as",
    "evasion_pct": "inc_evasion",
    "inc_armour_break": "armour_break_inc",
    "inc_presence_aoe": "presence_aoe_inc",
    "inc_proj_speed": "proj_speed_inc",
    "inc_minion_dmg": "minion_inc_dmg",
    "faster_es_start": "faster_es_recharge_start",
    "flask_life_recovery": "flask_life_rec_inc",
    "life_on_kill_pct": "recover_life_on_kill",
    "blind_effect": "blind_effect_inc",
    "curse_mag": "curse_mag_inc",
    "freeze_buildup": "freeze_buildup_inc",
    "ignite_mag": "ignite_mag_inc",
    "inc_cast_speed": "cast_speed",
    "life_recoup": "recoup_life_pct",
    "mark_effect": "mark_effect_inc",
    "poison_mag": "poison_mag_inc",
    "shade_duration": "shade_dur_inc",
    "shock_mag": "shock_mag_inc",
    "skill_duration": "skill_dur_inc",
    "stun_buildup": "stun_buildup_inc",
    "withered_mag": "wither_mag_inc",
    "inc_herald_dmg": "herald_dmg_inc",
    "sand_disk_aoe": "sand_disk_aoe_inc",
    "sand_disk_travel_dist": "sand_disk_travel_distance_inc",
    "minion_speed": "minion_attack_speed",
    "inc_bleed_dur": "bleed_duration_inc",
    "inc_ele_ailment_threshold": "ele_ailment_threshold_inc",
    "inc_stun_threshold": "stun_threshold_inc",
    "minion_pdr": "minion_pdr_pct",
    "faster_debuff_expiry": "faster_debuff_expiry_pct",
    "pin_buildup": "pin_buildup_inc",
    "reduced_slow_potency": "reduced_slow_potency_pct",
    "impale_mag": "impale_mag_inc",
    "curse_aoe": "curse_aoe_inc",
    "faster_curse_activation": "faster_curse_activation_pct",
    "meta_energy_gain": "meta_energy_gain_inc",
}

_CACHE_LOCK = threading.RLock()
_STD_RARE_POOL_CACHE: dict[Path, dict[str, dict[str, RareJewelPoolSpec]]] = {}


def clear_caches() -> None:
    """Clear all memoized jewel data-pool caches (for tests or data refreshes)."""
    global _PALE_SOVEREIGN_AFFINITIES_CACHE
    with _CACHE_LOCK:
        _PALE_SOVEREIGN_AFFINITIES_CACHE = None
        _TIME_LOST_SPEC_CACHE.clear()
        _ACTIVE_SKILLS_CACHE.clear()
        _STD_RARE_POOL_CACHE.clear()
        _NORMAL_JEWEL_MOD_POOL_CACHE.clear()
        _ABYSS_DESECRATED_JEWEL_POOL_CACHE.clear()


def canonical_rare_jewel_stat_key(stat_key: str) -> str:
    k = str(stat_key).strip().lower()
    return STANDARD_RARE_STAT_KEY_ALIASES.get(k, k)


def load_standard_rare_jewel_pool(mods_dir: Path = _P.MODS_DIR) -> dict[str, dict[str, RareJewelPoolSpec]]:
    """Load exact roll ranges from `data/poe2db_1.0/mods_json/{Ruby,Emerald,Sapphire}.json` (cached per dir)."""
    key = Path(mods_dir).resolve()
    if key in _STD_RARE_POOL_CACHE:
        return _STD_RARE_POOL_CACHE[key]
    pool: dict[str, dict[str, RareJewelPoolSpec]] = {}
    for base in sorted(STANDARD_RARE_BASE_TYPES):
        raw = json.loads((key / f"{base}.json").read_text(encoding="utf-8"))
        bmap: dict[str, RareJewelPoolSpec] = {}
        for entry in raw:
            name = str(entry.get("Name", ""))
            fams = entry.get("ModFamilyList") or []
            fam = str(fams[0]) if fams else ""
            skey = STANDARD_RARE_POE2DB_TO_STAT_KEY.get((name, fam))
            if skey is None:
                continue
            plain = _HTML_TAG_RE.sub("", str(entry.get("str", ""))).strip()
            m_rng = _RANGE_RE.search(plain)
            if m_rng:
                lo, hi = float(m_rng.group(1)), float(m_rng.group(2))
            else:
                m_one = _SINGLE_NUM_RE.search(plain)
                if not m_one:
                    continue
                lo = hi = float(m_one.group(1))
            atype: Literal["prefix", "suffix"] = (
                "prefix" if str(entry.get("ModGenerationTypeID", "")) == "1" else "suffix"
            )
            bmap[skey] = RareJewelPoolSpec(skey, base, atype, fam, name, lo, hi, plain)
        pool[base] = bmap
    _STD_RARE_POOL_CACHE[key] = pool
    return pool


def compute_rare_mod_roll_quality(
    base_type: str, stat_key: str, value: float, *, mods_dir: Path = _P.MODS_DIR
) -> float:
    """Exact `[0, 1]` roll position from PoE2DB bounds; raises `KeyError` for mods absent from the base's pool."""
    spec = load_standard_rare_jewel_pool(mods_dir).get(base_type, {}).get(canonical_rare_jewel_stat_key(stat_key))
    if spec is None:
        raise KeyError(f"{stat_key!r} is not a PoE2DB 1.0 {base_type} Jewel modifier")
    return _roll_quality(float(value), spec.min_val, spec.max_val)


def recompute_standard_rare_jewel(jewel: StandardRareJewel, *, mods_dir: Path = _P.MODS_DIR) -> StandardRareJewel:
    """Return a copy whose every `roll_quality` is re-derived from PoE2DB (unknown mods are left untouched)."""
    mods = []
    for m in jewel.mods:
        try:
            q = compute_rare_mod_roll_quality(jewel.base_type, m.stat_key, m.value, mods_dir=mods_dir)
        except KeyError:
            mods.append(m)
            continue
        mods.append(replace(m, roll_quality=q))
    return replace(jewel, mods=tuple(mods))


def validate_standard_rare_jewel_poe2db(jewel: StandardRareJewel, *, mods_dir: Path = _P.MODS_DIR) -> list[str]:
    """Validate pool membership, affix type, duplicate family, range, and *exact* PoE2DB-derived `roll_quality`."""
    bmap = load_standard_rare_jewel_pool(mods_dir).get(jewel.base_type)
    if bmap is None:
        return [f"Unknown StandardRareJewel base_type {jewel.base_type!r}"]
    errors: list[str] = []
    seen_fams: set[str] = set()
    for mod in jewel.mods:
        spec = bmap.get(canonical_rare_jewel_stat_key(mod.stat_key))
        if spec is None:
            errors.append(
                f"StandardRareJewel ({jewel.base_type}) {mod.stat_key!r} is not in PoE2DB {jewel.base_type}.json"
            )
            continue
        if mod.affix_type != spec.affix_type:
            errors.append(
                f"StandardRareJewel ({jewel.base_type}) {mod.stat_key!r} affix_type={mod.affix_type!r}, "
                f"PoE2DB '{spec.name}' is a {spec.affix_type}"
            )
        if spec.mod_family in seen_fams:
            errors.append(f"StandardRareJewel ({jewel.base_type}) duplicate mod family {spec.mod_family!r}")
        seen_fams.add(spec.mod_family)
        if _is_bad_real(mod.value) or not (spec.min_val <= float(mod.value) <= spec.max_val):
            errors.append(
                f"StandardRareJewel ({jewel.base_type}) {mod.stat_key!r}={mod.value} outside PoE2DB range "
                f"[{spec.min_val:g}, {spec.max_val:g}]"
            )
            continue
        if float(spec.min_val).is_integer() and float(spec.max_val).is_integer() and not float(mod.value).is_integer():
            errors.append(
                f"StandardRareJewel ({jewel.base_type}) {mod.stat_key!r}={mod.value} must be an integer in "
                f"[{spec.min_val:g}, {spec.max_val:g}]"
            )
            continue
        expected = _roll_quality(float(mod.value), spec.min_val, spec.max_val)
        if _is_bad_real(mod.roll_quality) or abs(float(mod.roll_quality) - expected) > 1e-6:
            errors.append(
                f"StandardRareJewel ({jewel.base_type}) {mod.stat_key!r}={mod.value:g} declares roll_quality="
                f"{mod.roll_quality!r} but PoE2DB [{spec.min_val:g}, {spec.max_val:g}] gives {expected:.4f}"
            )
    return errors


def validate_standard_rare_jewel_publishability(
    jewel: StandardRareJewel,
    *,
    tier: str | None = None,
    mods_dir: Path = _P.MODS_DIR,
) -> list[str]:
    """Publishing gate: `<= 3` ideal mods by default (non-Chase), `<= 4` when `tier='chase'`, plus legal affix split + PoE2DB validation."""
    errors: list[str] = []
    is_chase = tier is not None and str(tier).strip().lower() == "chase"
    max_mods = CHASE_RARE_PUBLISHABLE_MAX_MODS if is_chase else STANDARD_RARE_PUBLISHABLE_MAX_MODS
    if len(jewel.mods) > max_mods:
        tier_note = f"tier={tier!r}" if tier is not None else "non-chase"
        errors.append(
            f"StandardRareJewel has {len(jewel.mods)} ideal mods; publishable builds ({tier_note}) assume at most "
            f"{max_mods}"
        )
    p = sum(1 for m in jewel.mods if m.affix_type == "prefix")
    s = sum(1 for m in jewel.mods if m.affix_type == "suffix")
    if jewel.has_liquid_contempt_fracture:
        if not ((p <= 2 and s <= 2) or (p <= 3 and s <= 1) or (p <= 1 and s <= 3)):
            errors.append(f"StandardRareJewel illegal fractured split {p}P/{s}S")
    elif p > 2 or s > 2:
        errors.append(f"StandardRareJewel illegal split {p}P/{s}S (max 2P/2S without Liquid Contempt fracture)")
    errors.extend(validate_standard_rare_jewel_poe2db(jewel, mods_dir=mods_dir))
    return errors


# ---------------------------------------------------------------------------
# Serialization / Deserialization Helpers (all Jewel families incl. GrandSpectrum & TheAdorned)
# ---------------------------------------------------------------------------


def serialize_jewel_dict(jewel: Jewel) -> dict[str, Any]:
    """Serialize any `core.jewel_engine.Jewel` instance into a JSON-safe dict."""
    ci_raw = getattr(jewel, "corrupt_implicit", None)
    if isinstance(ci_raw, CorruptImplicit):
        ci_out: Any = {"key": ci_raw.key, "value": float(ci_raw.value)}
    elif isinstance(ci_raw, str):
        ci_out = ci_raw
    else:
        ci_out = None

    if isinstance(jewel, GrandSpectrumJewel):
        return {
            "family": jewel.family,
            "variant": jewel.variant,
            "socket_nid": jewel.socket_nid,
            "corrupt_implicit": ci_out,
        }
    if isinstance(jewel, TheAdornedJewel):
        return {
            "family": jewel.family,
            "effect_pct": float(jewel.effect_pct),
            "rare_effect_pct": float(jewel.rare_effect_pct),
            "is_cultivated": bool(jewel.is_cultivated),
            "cultivated_penalty_key": jewel.cultivated_penalty_key,
            "cultivated_penalty_value": float(jewel.cultivated_penalty_value),
            "socket_nid": jewel.socket_nid,
            "corrupt_implicit": ci_out,
        }
    if isinstance(jewel, HeroicTragedyJewel):
        if isinstance(jewel.seed, bool) or not isinstance(jewel.seed, int):
            raise TypeError(
                f"HeroicTragedyJewel.seed must be an int (not bool/float), got {type(jewel.seed).__name__}: {jewel.seed!r}"
            )
        return {
            "family": jewel.family,
            "leader": jewel.leader,
            "seed": jewel.seed,
            "socket_nid": jewel.socket_nid,
            "corrupt_implicit": ci_out,
        }
    if isinstance(jewel, UndyingHateJewel):
        if isinstance(jewel.seed, bool) or not isinstance(jewel.seed, int):
            raise TypeError(
                f"UndyingHateJewel.seed must be an int (not bool/float), got {type(jewel.seed).__name__}: {jewel.seed!r}"
            )
        return {
            "family": jewel.family,
            "leader": jewel.leader,
            "seed": jewel.seed,
            "socket_nid": jewel.socket_nid,
            "desecrated_mods": [{"mod_key": r.mod_key, "value": float(r.value)} for r in jewel.desecrated_mods],
            "override_names": list(jewel.override_names),
            "corrupt_implicit": ci_out,
        }
    if isinstance(jewel, VoicesJewel):
        if isinstance(jewel.sinister_sockets, bool) or not isinstance(jewel.sinister_sockets, int):
            raise TypeError(f"VoicesJewel.sinister_sockets must be int, not {type(jewel.sinister_sockets).__name__}")
        if jewel.sinister_sockets not in VOICES_SOCKET_VARIANTS:
            raise ValueError(
                f"Invalid Voices sinister_sockets={jewel.sinister_sockets!r}; "
                f"expected an integer in {sorted(VOICES_SOCKET_VARIANTS)}"
            )
        return {
            "family": jewel.family,
            "sinister_sockets": jewel.sinister_sockets,
            "socket_nid": jewel.socket_nid,
            "allocated_sinister_sockets": list(jewel.allocated_sinister_sockets),
            "corrupt_implicit": ci_out,
        }
    if isinstance(jewel, SplitPersonalityJewel):
        return {
            "family": jewel.family,
            "starting_class": jewel.starting_class,
            "socket_nid": jewel.socket_nid,
            "corrupt_implicit": ci_out,
        }
    if isinstance(jewel, PaleSovereignsDemandJewel):
        return {
            "family": jewel.family,
            "lesser_affinity": jewel.lesser_affinity,
            "moderate_affinity": jewel.moderate_affinity,
            "greater_affinity": jewel.greater_affinity,
            "socket_nid": jewel.socket_nid,
            "corrupt_implicit": ci_out,
        }
    if isinstance(jewel, StandardRareJewel):
        return {
            "family": jewel.family,
            "base_type": jewel.base_type,
            "socket_nid": jewel.socket_nid,
            "mods": [
                {
                    "stat_key": m.stat_key,
                    "value": float(m.value),
                    "affix_type": m.affix_type,
                    "roll_quality": float(m.roll_quality),
                }
                for m in jewel.mods
            ],
            "has_liquid_contempt_fracture": bool(jewel.has_liquid_contempt_fracture),
            "is_corrupted": bool(jewel.is_corrupted),
            "corrupt_implicit": ci_out,
        }
    if isinstance(jewel, FromNothingJewel):
        return {
            "family": jewel.family,
            "keystone_name": jewel.keystone_name,
            "socket_nid": jewel.socket_nid,
            "corrupt_implicit": ci_out,
        }
    if isinstance(jewel, ControlledMetamorphosisJewel):
        return {
            "family": jewel.family,
            "ring_name": jewel.ring_name,
            "socket_nid": jewel.socket_nid,
            "all_ele_res_penalty": float(jewel.all_ele_res_penalty),
            "chaos_res_penalty": float(jewel.chaos_res_penalty),
            "corrupt_implicit": ci_out,
        }
    if isinstance(jewel, PrismOfBeliefJewel):
        if isinstance(jewel.level_bonus, bool) or not isinstance(jewel.level_bonus, int):
            raise TypeError(f"PrismOfBeliefJewel.level_bonus must be int, not {type(jewel.level_bonus).__name__}")
        return {
            "family": jewel.family,
            "skill_name": jewel.skill_name,
            "level_bonus": jewel.level_bonus,
            "socket_nid": jewel.socket_nid,
            "corrupt_implicit": ci_out,
        }
    if isinstance(jewel, FleshCrucibleJewel):
        return {
            "family": jewel.family,
            "keystone_name": jewel.keystone_name,
            "penalty_type": jewel.penalty_type,
            "penalty_pct": float(jewel.penalty_pct),
            "socket_nid": jewel.socket_nid,
            "corrupt_implicit": ci_out,
        }
    if isinstance(jewel, MegalomaniacJewel):
        return {
            "family": jewel.family,
            "notables": list(jewel.notables),
            "socket_nid": jewel.socket_nid,
            "corrupt_implicit": ci_out,
        }
    if isinstance(jewel, AgainstTheDarknessJewel):
        return {
            "family": jewel.family,
            "socket_nid": jewel.socket_nid,
            "mods": [{"mod_key": r.mod_key, "value": float(r.value)} for r in jewel.mods],
            "corrupt_implicit": ci_out,
        }
    if isinstance(jewel, HeartOfTheWellJewel):
        return {
            "family": jewel.family,
            "socket_nid": jewel.socket_nid,
            "prefixes": [{"mod_key": r.mod_key, "value": float(r.value)} for r in jewel.prefixes],
            "suffixes": [{"mod_key": r.mod_key, "value": float(r.value)} for r in jewel.suffixes],
            "corrupt_implicit": ci_out,
        }
    if isinstance(jewel, TimeLostJewel):

        def _ser_g(g: TimeLostGrant) -> dict[str, Any]:
            return {
                "stat_key": g.stat_key,
                "value": float(g.value),
                "target": g.target,
                "affix_type": g.affix_type,
                "mod_family": g.mod_family,
                "name": g.name,
                "description_match": g.description_match,
            }

        return {
            "family": jewel.family,
            "base_type": jewel.base_type,
            "socket_nid": jewel.socket_nid,
            "radius_tier": jewel.radius_tier,
            "small_effect_pct": float(jewel.small_effect_pct),
            "notable_effect_pct": float(jewel.notable_effect_pct),
            "small_grants": [_ser_g(g) for g in jewel.small_grants],
            "notable_grants": [_ser_g(g) for g in jewel.notable_grants],
            "desecrated_mod": _ser_g(jewel.desecrated_mod) if jewel.desecrated_mod is not None else None,
            "has_liquid_contempt_fracture": bool(jewel.has_liquid_contempt_fracture),
            "corrupt_implicit": ci_out,
        }
    raise TypeError(f"Unsupported jewel type for serialization: {type(jewel).__name__}")


def deserialize_jewel_dict(data: Mapping[str, Any]) -> Jewel:
    """Deserialize a dict produced by `serialize_jewel_dict` back into a `core.jewel_engine.Jewel`."""
    fam = str(data.get("family", "")).strip().lower()
    raw_ci = data.get("corrupt_implicit")
    ci_obj: CorruptImplicit | None = None
    ci_str: str | None = None
    if isinstance(raw_ci, Mapping):
        ci_obj = CorruptImplicit(str(raw_ci["key"]), _reject_bool_real(raw_ci["value"], "corrupt_implicit.value"))
    elif isinstance(raw_ci, str):
        ci_str = raw_ci
    elif raw_ci is not None:
        raise TypeError(
            f"corrupt_implicit in deserialize_jewel_dict must be Mapping, str, or None, not {type(raw_ci).__name__}"
        )

    ci_eff = ci_obj if ci_obj is not None else ci_str

    def _validate_mapping_seq(val: Any, field_name: str) -> tuple[Mapping[str, Any], ...]:
        if val is None:
            return ()
        if not isinstance(val, Sequence) or isinstance(val, (str, bytes, bytearray)):
            raise TypeError(
                f"{field_name} in deserialize_jewel_dict must be a sequence of mappings, not {type(val).__name__}"
            )
        out_seq: list[Mapping[str, Any]] = []
        for idx_x, el_x in enumerate(val):
            if not isinstance(el_x, Mapping):
                raise TypeError(
                    f"{field_name}[{idx_x}] in deserialize_jewel_dict must be a mapping, not {type(el_x).__name__}"
                )
            out_seq.append(el_x)
        return tuple(out_seq)

    if fam == "grand_spectrum":
        return GrandSpectrumJewel(
            variant=data["variant"],  # type: ignore[arg-type]
            socket_nid=str(data["socket_nid"]),
            corrupt_implicit=ci_eff,
        )
    if fam == "the_adorned":
        raw_pk = data.get("cultivated_penalty_key")
        return TheAdornedJewel(
            effect_pct=_reject_bool_real(data["effect_pct"], "TheAdornedJewel.effect_pct"),
            rare_effect_pct=_reject_bool_real(data.get("rare_effect_pct", 0.0), "TheAdornedJewel.rare_effect_pct"),
            is_cultivated=bool(data.get("is_cultivated", False)),
            cultivated_penalty_key=str(raw_pk) if raw_pk is not None else None,
            cultivated_penalty_value=_reject_bool_real(
                data.get("cultivated_penalty_value", 0.0), "TheAdornedJewel.cultivated_penalty_value"
            ),
            socket_nid=str(data["socket_nid"]),
            corrupt_implicit=ci_eff,
        )
    if fam == "heroic_tragedy":
        raw_seed = data["seed"]
        if isinstance(raw_seed, bool) or not isinstance(raw_seed, int):
            raise TypeError(
                f"HeroicTragedyJewel seed in deserialize_jewel_dict must be int, not {type(raw_seed).__name__}"
            )
        return HeroicTragedyJewel(
            leader=str(data["leader"]),
            seed=raw_seed,
            socket_nid=str(data["socket_nid"]),
            corrupt_implicit=ci_eff,
        )
    if fam == "undying_hate":
        raw_seed = data["seed"]
        if isinstance(raw_seed, bool) or not isinstance(raw_seed, int):
            raise TypeError(
                f"UndyingHateJewel seed in deserialize_jewel_dict must be int, not {type(raw_seed).__name__}"
            )
        dmods = tuple(
            UndyingHateDesecratedRoll(
                str(r["mod_key"]), _reject_bool_real(r["value"], "UndyingHateDesecratedRoll.value")
            )
            for r in _validate_mapping_seq(data.get("desecrated_mods"), "desecrated_mods")
        )
        raw_ov = data.get("override_names")
        if raw_ov is None:
            raw_ov = ()
        if not isinstance(raw_ov, Sequence) or isinstance(raw_ov, (str, bytes, bytearray)):
            raise TypeError(
                f"override_names in deserialize_jewel_dict must be a sequence of strings, not {type(raw_ov).__name__}"
            )
        for x in raw_ov:
            if not isinstance(x, str):
                raise TypeError(
                    f"override_names elements in deserialize_jewel_dict must be str, not {type(x).__name__}"
                )
        return UndyingHateJewel(
            leader=str(data["leader"]),
            seed=raw_seed,
            socket_nid=str(data["socket_nid"]),
            desecrated_mods=dmods,
            override_names=tuple(raw_ov),
            corrupt_implicit=ci_eff,
        )
    if fam == "voices":
        raw_ss = data["sinister_sockets"]
        if isinstance(raw_ss, bool) or not isinstance(raw_ss, int):
            raise TypeError(
                f"Voices sinister_sockets in deserialize_jewel_dict must be int, not {type(raw_ss).__name__}"
            )
        if raw_ss not in VOICES_SOCKET_VARIANTS:
            raise ValueError(
                f"Invalid Voices sinister_sockets={raw_ss!r} in deserialize_jewel_dict; "
                f"expected an integer in {sorted(VOICES_SOCKET_VARIANTS)}"
            )
        raw_alloc_v = data.get("allocated_sinister_sockets")
        if raw_alloc_v is None:
            alloc_v: tuple[str, ...] = ()
        else:
            if not isinstance(raw_alloc_v, Sequence) or isinstance(raw_alloc_v, (str, bytes, bytearray)):
                raise TypeError(
                    "allocated_sinister_sockets in deserialize_jewel_dict must be a sequence of node IDs, "
                    f"not {type(raw_alloc_v).__name__}"
                )
            for x in raw_alloc_v:
                if isinstance(x, bool) or not isinstance(x, (str, int)):
                    raise TypeError(
                        "allocated_sinister_sockets elements in deserialize_jewel_dict must be str or int, "
                        f"not {type(x).__name__}"
                    )
            alloc_v = tuple(str(x) for x in raw_alloc_v)
        return VoicesJewel(
            sinister_sockets=raw_ss,
            socket_nid=str(data["socket_nid"]),
            allocated_sinister_sockets=alloc_v,
            corrupt_implicit=ci_eff,
        )
    if fam == "split_personality":
        return SplitPersonalityJewel(
            starting_class=str(data["starting_class"]),
            socket_nid=str(data["socket_nid"]),
            corrupt_implicit=ci_eff,
        )
    if fam == "pale_sovereigns_demand":
        raw_ga = data.get("greater_affinity")
        return PaleSovereignsDemandJewel(
            lesser_affinity=str(data["lesser_affinity"]),
            moderate_affinity=str(data["moderate_affinity"]),
            greater_affinity=str(raw_ga) if raw_ga is not None else None,
            socket_nid=str(data["socket_nid"]),
            corrupt_implicit=ci_eff,
        )
    if fam == "standard_rare":
        mods = tuple(
            RareJewelMod(
                stat_key=str(m["stat_key"]),
                value=_reject_bool_real(m["value"], "RareJewelMod.value"),
                affix_type=m.get("affix_type", "prefix"),
                roll_quality=_reject_bool_real(m.get("roll_quality", 0.65), "RareJewelMod.roll_quality"),
            )
            for m in _validate_mapping_seq(data.get("mods"), "mods")
        )
        return StandardRareJewel(
            base_type=data["base_type"],  # type: ignore[arg-type]
            socket_nid=str(data["socket_nid"]),
            mods=mods,
            has_liquid_contempt_fracture=bool(data.get("has_liquid_contempt_fracture", False)),
            corrupt_implicit=ci_eff,
            is_corrupted=bool(data.get("is_corrupted", False)),
        )
    if fam == "from_nothing":
        return FromNothingJewel(
            keystone_name=str(data["keystone_name"]),
            socket_nid=str(data["socket_nid"]),
            corrupt_implicit=ci_eff,
        )
    if fam == "controlled_metamorphosis":
        return ControlledMetamorphosisJewel(
            ring_name=str(data["ring_name"]),
            socket_nid=str(data["socket_nid"]),
            all_ele_res_penalty=_reject_bool_real(
                data["all_ele_res_penalty"], "ControlledMetamorphosisJewel.all_ele_res_penalty"
            ),
            chaos_res_penalty=_reject_bool_real(
                data.get("chaos_res_penalty", 0.0), "ControlledMetamorphosisJewel.chaos_res_penalty"
            ),
            corrupt_implicit=ci_eff,
        )
    if fam == "prism_of_belief":
        raw_lb = data["level_bonus"]
        if isinstance(raw_lb, bool) or not isinstance(raw_lb, int):
            raise TypeError(
                f"PrismOfBeliefJewel level_bonus in deserialize_jewel_dict must be int, not {type(raw_lb).__name__}"
            )
        return PrismOfBeliefJewel(
            skill_name=str(data["skill_name"]),
            level_bonus=raw_lb,
            socket_nid=str(data["socket_nid"]),
            corrupt_implicit=ci_eff,
        )
    if fam == "flesh_crucible":
        return FleshCrucibleJewel(
            keystone_name=str(data["keystone_name"]),
            penalty_type=data["penalty_type"],  # type: ignore[arg-type]
            penalty_pct=_reject_bool_real(data["penalty_pct"], "FleshCrucibleJewel.penalty_pct"),
            socket_nid=str(data["socket_nid"]),
            corrupt_implicit=ci_eff,
        )
    if fam == "megalomaniac":
        raw_notables = data.get("notables")
        if raw_notables is None:
            notables_t: tuple[str, ...] = ()
        else:
            if not isinstance(raw_notables, Sequence) or isinstance(raw_notables, (str, bytes, bytearray)):
                raise TypeError(
                    "notables in deserialize_jewel_dict must be a sequence of strings, "
                    f"not {type(raw_notables).__name__}"
                )
            for x in raw_notables:
                if not isinstance(x, str):
                    raise TypeError(f"notables elements in deserialize_jewel_dict must be str, not {type(x).__name__}")
            notables_t = tuple(raw_notables)
        return MegalomaniacJewel(
            notables=notables_t,
            socket_nid=str(data["socket_nid"]),
            corrupt_implicit=ci_eff,
        )
    if fam == "against_the_darkness":
        mods = tuple(
            AgainstTheDarknessModRoll(
                str(r["mod_key"]), _reject_bool_real(r["value"], "AgainstTheDarknessModRoll.value")
            )
            for r in _validate_mapping_seq(data.get("mods"), "mods")
        )
        return AgainstTheDarknessJewel(
            socket_nid=str(data["socket_nid"]),
            mods=mods,
            corrupt_implicit=ci_eff,
        )
    if fam == "heart_of_the_well":
        prefs = tuple(
            HeartOfTheWellModRoll(str(r["mod_key"]), _reject_bool_real(r["value"], "HeartOfTheWellModRoll.value"))
            for r in _validate_mapping_seq(data.get("prefixes"), "prefixes")
        )
        suffs = tuple(
            HeartOfTheWellModRoll(str(r["mod_key"]), _reject_bool_real(r["value"], "HeartOfTheWellModRoll.value"))
            for r in _validate_mapping_seq(data.get("suffixes"), "suffixes")
        )
        return HeartOfTheWellJewel(
            socket_nid=str(data["socket_nid"]),
            prefixes=prefs,
            suffixes=suffs,
            corrupt_implicit=ci_eff,
        )
    if fam == "time_lost":

        def _des_g(g: Mapping[str, Any]) -> TimeLostGrant:
            return TimeLostGrant(
                stat_key=str(g["stat_key"]),
                value=_reject_bool_real(g["value"], "TimeLostGrant.value"),
                target=g["target"],  # type: ignore[arg-type]
                affix_type=g["affix_type"],  # type: ignore[arg-type]
                mod_family=str(g.get("mod_family", "")),
                name=str(g.get("name", "")),
                description_match=str(g.get("description_match", "")),
            )

        dm = data.get("desecrated_mod")
        if dm is not None and not isinstance(dm, Mapping):
            raise TypeError(
                f"desecrated_mod in deserialize_jewel_dict must be Mapping or None, not {type(dm).__name__}"
            )
        return TimeLostJewel(
            base_type=data["base_type"],  # type: ignore[arg-type]
            socket_nid=str(data["socket_nid"]),
            radius_tier=data.get("radius_tier", "small"),  # type: ignore[arg-type]
            small_effect_pct=_reject_bool_real(data.get("small_effect_pct", 0.0), "TimeLostJewel.small_effect_pct"),
            notable_effect_pct=_reject_bool_real(
                data.get("notable_effect_pct", 0.0), "TimeLostJewel.notable_effect_pct"
            ),
            small_grants=tuple(_des_g(g) for g in _validate_mapping_seq(data.get("small_grants"), "small_grants")),
            notable_grants=tuple(
                _des_g(g) for g in _validate_mapping_seq(data.get("notable_grants"), "notable_grants")
            ),
            desecrated_mod=_des_g(dm) if isinstance(dm, Mapping) else None,
            has_liquid_contempt_fracture=bool(data.get("has_liquid_contempt_fracture", False)),
            corrupt_implicit=ci_eff,
        )
    raise ValueError(f"Unknown jewel family in deserialize_jewel_dict: {fam!r}")


def resolve_time_lost_grant_spec(
    grant: TimeLostGrant,
    *,
    base_type: str,
    is_desecrated: bool = False,
    mods_dir: Path = _P.MODS_DIR,
) -> TimeLostModSpec | None:
    """Public wrapper resolving a `TimeLostGrant` to its unique PoE2DB 1.0 spec (or `None` if unresolvable)."""
    spec, _ = _validate_time_lost_grant(
        grant,
        base_type=base_type,
        expected_target=None if is_desecrated else grant.target,
        is_desecrated=is_desecrated,
        mods_dir=mods_dir,
    )
    return spec


# ---------------------------------------------------------------------------
# PoE2 1.0 Special Jewel Mod Pools & Affix-Limit Validation (v16a)
# ---------------------------------------------------------------------------

DEFAULT_SPECIAL_MODS_PATH: Path = _P.POE2DB_DIR / "special_mods_1.0.json"

_NORMAL_JEWEL_MOD_POOL_CACHE: dict[tuple[Path, int, int], tuple[dict[str, Any], ...]] = {}
_ABYSS_DESECRATED_JEWEL_POOL_CACHE: dict[tuple[Path, int, int], dict[str, tuple[dict[str, Any], ...]]] = {}


def _stat_special_mods_file(special_mods_path: Path | None) -> tuple[Path, int, int] | None:
    path = (Path(special_mods_path) if special_mods_path is not None else DEFAULT_SPECIAL_MODS_PATH).resolve()
    try:
        st = path.stat()
    except OSError:
        return None
    if not path.is_file():
        return None
    return (path, st.st_mtime_ns, st.st_size)


def _read_special_mods_payload(path: Path) -> Mapping[str, Any] | None:
    try:
        raw_txt = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    data = json.loads(raw_txt)
    return data if isinstance(data, Mapping) else None


def _is_radius_jewel_entry(entry: Mapping[str, Any]) -> bool:
    if entry.get("is_radius_jewel") is True:
        return True
    for key in ("weight_key", "weight_keys", "weightKey"):
        raw = entry.get(key)
        if (
            isinstance(raw, Sequence)
            and not isinstance(raw, (str, bytes))
            and any("radius_jewel" in str(item).lower() for item in raw)
        ):
            return True
    raw_weights = entry.get("weights")
    return isinstance(raw_weights, Mapping) and any("radius_jewel" in str(k).lower() for k in raw_weights)


def _is_unspawnable_jewel_entry(entry: Mapping[str, Any]) -> bool:
    if entry.get("spawnable") is False:
        return True
    if "weight_val" in entry:
        wv = entry.get("weight_val")
        if not isinstance(wv, Sequence) or isinstance(wv, (str, bytes)):
            return True
        return not any(isinstance(w, (int, float)) and not isinstance(w, bool) and w > 0 for w in wv)
    if "weights" in entry:
        rw = entry.get("weights")
        if not isinstance(rw, Mapping):
            return True
        return not any(isinstance(w, (int, float)) and not isinstance(w, bool) and w > 0 for w in rw.values())
    return False


def _evict_path_cache(cache: dict[tuple[Path, int, int], Any], resolved_path: Path) -> None:
    stale = [k for k in cache if k[0] == resolved_path]
    for k in stale:
        cache.pop(k, None)


def _classify_desecrated_jewel_pool(entry: Mapping[str, Any], fallback_group: str = "") -> str:
    """Map an untyped `ModVeiled.lua` jewel entry to its canonical pool bucket."""
    tokens: list[str] = []
    if fallback_group:
        tokens.append(fallback_group.lower())

    for key in ("pool", "group", "category", "id", "mod_id"):
        val = entry.get(key)
        if isinstance(val, str) and val:
            tokens.append(val.lower())

    weight_keys: list[str] = []
    for key in ("weight_keys", "weightKey", "weight_key"):
        raw = entry.get(key)
        if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
            weight_keys.extend(str(item).lower() for item in raw if item)
    raw_weights = entry.get("weights")
    if isinstance(raw_weights, Mapping):
        weight_keys.extend(str(k).lower() for k in raw_weights if k)
    tokens.extend(weight_keys)

    joined = " ".join(tokens)
    if "historic_abyss_jewel" in joined or "historicabyssjewel" in joined:
        return "historic_abyss_jewel"
    if "heart_unique_jewel" in joined or "uniqueheart" in joined:
        return "heart_unique_jewel"
    if "watcher_abyss" in joined or "watcherabyss" in joined or "uniquewatcherveiled" in joined:
        return "watcher_abyss"
    if "normal_abyss_jewel" in joined or "normalabyssjewel" in joined:
        return "normal_abyss_jewel"
    if "radius_abyss_jewel" in joined or "radiusabyssjewel" in joined:
        return "radius_abyss_jewel"
    if "kulemak_abyss_special_prefix" in joined or "kulemak_abyss" in joined or "kulemakabyss" in joined:
        return "kulemak_abyss_special_prefix"

    for wk in weight_keys:
        if wk and wk != "default":
            return wk
    if fallback_group:
        return fallback_group
    return "other_desecrated_jewel"


def load_normal_jewel_mod_pool(
    special_mods_path: Path | None = None,
    *,
    include_radius: bool = False,
    include_unspawnable: bool = False,
) -> tuple[dict[str, Any], ...]:
    """
    Load the PoE2 1.0 `ModJewel.lua` Prefix/Suffix entries (`jewel_mods`) from
    `data/poe2db_1.0/special_mods_1.0.json` (or `special_mods_path`).

    By default filters out radius-jewel mods and unspawnable all-zero-weight mods.
    Pass `include_radius=True` and/or `include_unspawnable=True` for diagnostic inspection.
    Gracefully returns `()` if the file is missing, unreadable, or lacks `jewel_mods`.
    Returns defensive deep copies so caller mutations cannot poison the module cache.
    """
    cache_key = _stat_special_mods_file(special_mods_path)
    if cache_key is None:
        return ()
    cached = _NORMAL_JEWEL_MOD_POOL_CACHE.get(cache_key)
    if cached is None:
        payload = _read_special_mods_payload(cache_key[0])
        if payload is None:
            return ()

        raw = payload.get("jewel_mods")
        if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
            entries = tuple(copy.deepcopy(dict(item)) for item in raw if isinstance(item, Mapping))
        elif isinstance(raw, Mapping):
            entries = tuple(
                copy.deepcopy({"id": str(mod_id), **dict(item)} if "id" not in item else dict(item))
                for mod_id, item in raw.items()
                if isinstance(item, Mapping)
            )
        else:
            return ()

        _evict_path_cache(_NORMAL_JEWEL_MOD_POOL_CACHE, cache_key[0])
        _NORMAL_JEWEL_MOD_POOL_CACHE[cache_key] = entries
        cached = entries

    filtered = [
        item
        for item in cached
        if (include_radius or not _is_radius_jewel_entry(item))
        and (include_unspawnable or not _is_unspawnable_jewel_entry(item))
    ]
    return tuple(copy.deepcopy(item) for item in filtered)


def load_abyss_desecrated_jewel_pools(
    special_mods_path: Path | None = None,
    *,
    include_unspawnable: bool = False,
) -> dict[str, tuple[dict[str, Any], ...]]:
    """
    Load the untyped `ModVeiled.lua` jewel entries (`desecrated_jewel_mods`) from
    `data/poe2db_1.0/special_mods_1.0.json`, grouped into canonical pools such as:
    `historic_abyss_jewel`, `heart_unique_jewel`, `watcher_abyss`,
    `normal_abyss_jewel`, `radius_abyss_jewel`, and `kulemak_abyss_special_prefix`.

    By default filters out unspawnable all-zero-weight mods (`include_unspawnable=True`
    keeps them). Gracefully returns `{}` if the file is missing, unreadable, or lacks
    `desecrated_jewel_mods`. Returns defensive deep copies so caller mutations cannot
    poison the module cache.
    """
    cache_key = _stat_special_mods_file(special_mods_path)
    if cache_key is None:
        return {}
    cached = _ABYSS_DESECRATED_JEWEL_POOL_CACHE.get(cache_key)
    if cached is None:
        payload = _read_special_mods_payload(cache_key[0])
        if payload is None:
            return {}

        raw = payload.get("desecrated_jewel_mods")
        grouped: dict[str, list[dict[str, Any]]] = {}

        if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
            for item in raw:
                if not isinstance(item, Mapping):
                    continue
                pool_name = _classify_desecrated_jewel_pool(item)
                grouped.setdefault(pool_name, []).append(copy.deepcopy(dict(item)))
        elif isinstance(raw, Mapping):
            for k, v in raw.items():
                if isinstance(v, Sequence) and not isinstance(v, (str, bytes)):
                    for item in v:
                        if not isinstance(item, Mapping):
                            continue
                        pool_name = _classify_desecrated_jewel_pool(item, fallback_group=str(k))
                        grouped.setdefault(pool_name, []).append(copy.deepcopy(dict(item)))
                elif isinstance(v, Mapping):
                    entry = {"id": str(k), **dict(v)} if "id" not in v else dict(v)
                    pool_name = _classify_desecrated_jewel_pool(entry)
                    grouped.setdefault(pool_name, []).append(copy.deepcopy(entry))
        else:
            return {}

        frozen = {pool_name: tuple(items) for pool_name, items in grouped.items()}
        _evict_path_cache(_ABYSS_DESECRATED_JEWEL_POOL_CACHE, cache_key[0])
        _ABYSS_DESECRATED_JEWEL_POOL_CACHE[cache_key] = frozen
        cached = frozen

    out: dict[str, tuple[dict[str, Any], ...]] = {}
    for pool_name, items in cached.items():
        if include_unspawnable:
            kept = tuple(copy.deepcopy(item) for item in items)
        else:
            kept = tuple(copy.deepcopy(item) for item in items if not _is_unspawnable_jewel_entry(item))
        if kept:
            out[pool_name] = kept
    return out


def jewel_affix_limits(
    base_type: str,
    *,
    rarity: str = "Rare",
    is_corrupted: bool = False,
    is_abyss: bool = False,
) -> tuple[int, int, int]:
    """
    Return `(max_prefixes, max_suffixes, max_total)` for a PoE2 1.0 jewel
    (per PoB2 `Classes/Item.lua:1833-1855`):
    - Normal or Unique rarity jewel: `(0, 0, 0)`
    - Magic jewel: `(1, 1, 2)`
    - Standard Rare jewel (including non-corrupted Abyss jewel): `(2, 2, 4)`
    - Corrupted Abyss Rare jewel: `(3, 3, 6)`
    """
    rarity_norm = rarity.strip().lower()
    abyss_flag = is_abyss or ("abyss" in base_type.lower())

    if rarity_norm in ("normal", "unique"):
        return (0, 0, 0)
    if rarity_norm == "magic":
        return (1, 1, 2)
    if rarity_norm != "rare":
        raise ValueError(f"Unknown jewel rarity {rarity!r}; expected one of 'Normal', 'Magic', 'Rare', 'Unique'")
    if abyss_flag and is_corrupted:
        return (3, 3, 6)
    return (2, 2, 4)


def validate_jewel_affix_counts(
    rarity: str,
    prefixes: int,
    suffixes: int,
    *,
    is_corrupted: bool = False,
    is_abyss: bool = False,
    base_type: str = "",
) -> list[str]:
    """
    Validate explicit prefix/suffix counts against PoE2 1.0 jewel affix limits
    (`Classes/Item.lua:1833-1855`). Returns a list of error strings (empty when legal).
    """
    errors: list[str] = []
    if isinstance(prefixes, bool) or not isinstance(prefixes, int):
        errors.append(f"Jewel prefix count must be int, not {type(prefixes).__name__}")
    elif prefixes < 0:
        errors.append(f"Jewel prefix count cannot be negative: {prefixes}")
    if isinstance(suffixes, bool) or not isinstance(suffixes, int):
        errors.append(f"Jewel suffix count must be int, not {type(suffixes).__name__}")
    elif suffixes < 0:
        errors.append(f"Jewel suffix count cannot be negative: {suffixes}")
    if errors:
        return errors

    max_p, max_s, max_total = jewel_affix_limits(
        base_type,
        rarity=rarity,
        is_corrupted=is_corrupted,
        is_abyss=is_abyss,
    )
    total = prefixes + suffixes
    label = f"{rarity} {'Corrupted ' if is_corrupted else ''}{'Abyss ' if (is_abyss or 'abyss' in base_type.lower()) else ''}Jewel"
    if prefixes > max_p:
        errors.append(f"{label} has {prefixes} prefixes (max {max_p})")
    if suffixes > max_s:
        errors.append(f"{label} has {suffixes} suffixes (max {max_s})")
    if total > max_total:
        errors.append(f"{label} has {total} total affixes (max {max_total})")
    return errors
