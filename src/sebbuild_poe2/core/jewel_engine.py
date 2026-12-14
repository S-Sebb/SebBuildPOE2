"""
PoE2 1.0 Passive-Tree Jewel Geometry, Family Models, Effect Evaluators, and Price-Tier Gating.

Single shared core engine for all SebBuildPOE2 optimizers covering:
1. Exact PoE2 1.0 `(x, y)` passive-tree Euclidean geometry (`JEWEL_DISTANCE_MULTIPLIER_1_0 = 0.84`)
   from `data/reference/tree-1.0.0.json` without relying on GGG's lossy `keystonesInRadius` field.
2. All 8 PoE2 1.0 Unique & Time-Lost jewel families plus Standard Rare Jewels:
   - `FromNothingJewel`
   - `ControlledMetamorphosisJewel`
   - `TimeLostJewel` (Emerald, Ruby, Sapphire, Diamond; Small / Greater / Grand with -25% small penalty)
   - `PrismOfBeliefJewel`
   - `FleshCrucibleJewel`
   - `MegalomaniacJewel`
   - `AgainstTheDarknessJewel` (21 active 1.0 mods, +6..8 Spirit)
   - `HeartOfTheWellJewel` (35 prefixes, 38 suffixes)
   - `StandardRareJewel`
3. Deterministic PoE2 1.0 market-price tier gating (`early`, `mid`, `late`, `chase`) and full
   loadout + disconnected passive allocation validation.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar, Literal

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
}

CIRCLE_EFFECTIVE_RADII: dict[str, tuple[float, float]] = {
    name: (inner * JEWEL_DISTANCE_MULTIPLIER_1_0, outer * JEWEL_DISTANCE_MULTIPLIER_1_0)
    for name, (inner, outer) in CIRCLE_BASE_RADII.items()
}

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

ORPHANED_SOCKET_IDS: frozenset[str] = frozenset({"43398"})
ASCENDANCY_SOCKET_IDS: frozenset[str] = frozenset({"17788"})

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
        "Shockburst Rounds",
        "Comet",
        "Lightning Conduit",
        "Detonate Dead",
        "Grim Feast",
        "Blade Flurry",
        "Cyclone",
        "Lacerate",
    }
)

DEFAULT_META_NOTABLES: frozenset[str] = frozenset(
    {
        "Pure Power",
        "Spaghettiification",
        "Spaghettification",
        "Wild Storm",
        "Lightning Rod",
        "Heartstopping",
        "Subterfuge Mask",
        "Spectral Ward",
        "Patient Barrier",
        "Enhanced Reflexes",
        "Cooked",
        "Deadly Force",
        "Killer Instinct",
        "Falcon Dive",
        "Stormcharged",
        "Struck Through",
        "Heavy Frost",
        "Shattering",
        "Blood Rush",
        "Titanic",
        "Jack of all Trades",
        "Polymathy",
        "Acceleration",
        "Blur",
        "Escape Strategy",
    }
)


# ---------------------------------------------------------------------------
# Jewel Dataclasses (All 8 Unique & Time-Lost Families + Standard Rare)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CorruptImplicit:
    """Vaal Orb corrupted enchantment on a jewel."""

    key: str
    value: float = 1.0


@dataclass(frozen=True)
class TimeLostGrant:
    """Single per-node grant or desecrated mod on a Time-Lost Jewel."""

    stat_key: str
    value: float
    affix_type: Literal["prefix", "suffix"] = "prefix"
    target: Literal["small", "notable"] = "notable"
    name: str = ""
    mod_family: str = ""


@dataclass(frozen=True)
class AgainstTheDarknessModRoll:
    """Single rolled modifier on an Against the Darkness jewel."""

    mod_key: str
    value: float


@dataclass(frozen=True)
class HeartOfTheWellModRoll:
    """Single rolled prefix or suffix on a Heart of the Well jewel."""

    mod_key: str
    value: float


@dataclass(frozen=True)
class RareJewelMod:
    """Single explicit modifier on a Standard Rare Jewel."""

    stat_key: str
    value: float
    affix_type: Literal["prefix", "suffix"] = "prefix"
    roll_quality: float = 0.65  # 0.0 (low tier) .. 1.0 (perfect T1)


def _norm_nid(nid: str | int) -> str:
    return str(nid)


@dataclass(frozen=True)
class FromNothingJewel:
    """From Nothing (Diamond, Limit: 1) — allocates passives in Small (840.0) radius of a Keystone."""

    family: ClassVar[str] = "from_nothing"
    unique_limit: ClassVar[int | None] = 1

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

    ring_name: str
    socket_nid: str
    all_ele_res_penalty: float
    chaos_res_penalty: float = 0.0
    corrupt_implicit: CorruptImplicit | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "socket_nid", _norm_nid(self.socket_nid))
        object.__setattr__(self, "all_ele_res_penalty", float(self.all_ele_res_penalty))
        object.__setattr__(self, "chaos_res_penalty", float(self.chaos_res_penalty))

    def resistance_deltas(self) -> dict[str, float]:
        """Return elemental & chaos resistance deltas applied by this jewel."""
        return {
            "fire_res": self.all_ele_res_penalty,
            "cold_res": self.all_ele_res_penalty,
            "lightning_res": self.all_ele_res_penalty,
            "chaos_res": self.chaos_res_penalty,
        }


@dataclass(frozen=True)
class TimeLostJewel:
    """Time-Lost Jewel (Emerald / Ruby / Sapphire / Diamond; Small / Greater / Grand)."""

    family: ClassVar[str] = "time_lost"
    unique_limit: ClassVar[int | None] = None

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
        object.__setattr__(self, "small_effect_pct", float(self.small_effect_pct))
        object.__setattr__(self, "notable_effect_pct", float(self.notable_effect_pct))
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

    def validate_affixes(self) -> list[str]:
        """Validate PoE2 1.0 base type, radius tier, effect roll bounds, and affix slot legality."""
        errors: list[str] = []
        if self.base_type not in TIME_LOST_BASE_TYPES:
            errors.append(f"Invalid Time-Lost base_type '{self.base_type}'")
        if self.radius_tier not in TIME_LOST_RADIUS_TIERS:
            errors.append(f"Invalid Time-Lost radius_tier '{self.radius_tier}'")

        lo, hi = TIME_LOST_EFFECT_ROLL_RANGE
        if self.small_effect_pct != 0.0 and not (lo <= self.small_effect_pct <= hi):
            errors.append(f"Time-Lost of Potency small_effect_pct={self.small_effect_pct} outside [{lo}, {hi}]")
        if self.notable_effect_pct != 0.0 and not (lo <= self.notable_effect_pct <= hi):
            errors.append(f"Time-Lost of Supremacy notable_effect_pct={self.notable_effect_pct} outside [{lo}, {hi}]")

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

        return errors


@dataclass(frozen=True)
class PrismOfBeliefJewel:
    """Prism of Belief (Diamond, Limit: 1) — +(1-3) to Level of a specific Skill."""

    family: ClassVar[str] = "prism_of_belief"
    unique_limit: ClassVar[int | None] = 1

    skill_name: str
    level_bonus: int
    socket_nid: str
    corrupt_implicit: CorruptImplicit | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "socket_nid", _norm_nid(self.socket_nid))
        object.__setattr__(self, "level_bonus", int(self.level_bonus))


@dataclass(frozen=True)
class FleshCrucibleJewel:
    """Flesh Crucible (Diamond, Limit: 1) — grants 1 random Keystone with (10-20)% less stat penalty."""

    family: ClassVar[str] = "flesh_crucible"
    unique_limit: ClassVar[int | None] = 1

    keystone_name: str
    penalty_type: Literal["less_damage", "less_defences", "less_life", "less_mana", "less_ms", "less_spirit"]
    penalty_pct: float
    socket_nid: str
    corrupt_implicit: CorruptImplicit | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "socket_nid", _norm_nid(self.socket_nid))
        object.__setattr__(self, "penalty_pct", float(self.penalty_pct))

    def penalty_multiplier(self) -> float:
        """Multiplicative factor for the penalized stat (e.g., 15% less -> 0.85)."""
        return 1.0 - self.penalty_pct / 100.0


@dataclass(frozen=True)
class MegalomaniacJewel:
    """Megalomaniac (Diamond, Limit: 1) — allocates 2 or 3 distinct anointable Notables."""

    family: ClassVar[str] = "megalomaniac"
    unique_limit: ClassVar[int | None] = 1

    notables: tuple[str, ...]
    socket_nid: str
    corrupt_implicit: CorruptImplicit | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "socket_nid", _norm_nid(self.socket_nid))
        object.__setattr__(self, "notables", tuple(self.notables))

    def effective_notables(self, already_allocated_names: Iterable[str]) -> tuple[str, ...]:
        """Return notables from this Megalomaniac not already allocated on tree or amulet."""
        allocated = set(already_allocated_names)
        seen: set[str] = set()
        out: list[str] = []
        for name in self.notables:
            if name not in allocated and name not in seen:
                out.append(name)
                seen.add(name)
        return tuple(out)


@dataclass(frozen=True)
class AgainstTheDarknessJewel:
    """Against the Darkness (Time-Lost Diamond, Limit: 1, Small 840.0 radius, 2 active 1.0 mods)."""

    family: ClassVar[str] = "against_the_darkness"
    unique_limit: ClassVar[int | None] = 1

    socket_nid: str
    mods: tuple[AgainstTheDarknessModRoll, ...]
    corrupt_implicit: CorruptImplicit | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "socket_nid", _norm_nid(self.socket_nid))
        object.__setattr__(self, "mods", tuple(self.mods))


@dataclass(frozen=True)
class HeartOfTheWellJewel:
    """Heart of the Well (Diamond, Limit: 1, up to 2 Desecrated prefixes + up to 2 Desecrated suffixes)."""

    family: ClassVar[str] = "heart_of_the_well"
    unique_limit: ClassVar[int | None] = 1

    socket_nid: str
    prefixes: tuple[HeartOfTheWellModRoll, ...] = ()
    suffixes: tuple[HeartOfTheWellModRoll, ...] = ()
    corrupt_implicit: CorruptImplicit | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "socket_nid", _norm_nid(self.socket_nid))
        object.__setattr__(self, "prefixes", tuple(self.prefixes))
        object.__setattr__(self, "suffixes", tuple(self.suffixes))


@dataclass(frozen=True)
class StandardRareJewel:
    """Standard Rare Jewel (Emerald / Ruby / Sapphire, <=4 explicit mods + optional corrupt implicit)."""

    family: ClassVar[str] = "standard_rare"
    unique_limit: ClassVar[int | None] = None

    base_type: Literal["Emerald", "Ruby", "Sapphire"]
    socket_nid: str
    mods: tuple[RareJewelMod, ...] = ()
    has_liquid_contempt_fracture: bool = False
    corrupt_implicit: CorruptImplicit | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "socket_nid", _norm_nid(self.socket_nid))
        object.__setattr__(self, "mods", tuple(self.mods))


Jewel = (
    FromNothingJewel
    | ControlledMetamorphosisJewel
    | TimeLostJewel
    | PrismOfBeliefJewel
    | FleshCrucibleJewel
    | MegalomaniacJewel
    | AgainstTheDarknessJewel
    | HeartOfTheWellJewel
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
    """Deduplicated Megalomaniac evaluation against allocated tree & amulet notables."""

    newly_granted_notables: tuple[str, ...]
    duplicate_notables: tuple[str, ...]
    stat_totals: dict[str, float]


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
    )


class PassiveTreeGeometry:
    """Fast, cached PoE2 1.0 `(x, y)` passive-tree geometry index built from `tree-1.0.0.json`."""

    def __init__(self, tree_path: Path = _P.TREE_JSON, *, raw_tree: Mapping[str, object] | None = None) -> None:
        raw = raw_tree if raw_tree is not None else json.loads(tree_path.read_text())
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

        # Regular Jewel Sockets (66 regular sockets; excludes ascendancyId & orphaned 43398)
        self.regular_jewel_sockets: frozenset[str] = frozenset(
            nid
            for nid, n in self.nodes.items()
            if n.get("isJewelSocket") is True
            and not n.get("ascendancyId")
            and nid not in ORPHANED_SOCKET_IDS
            and nid not in ASCENDANCY_SOCKET_IDS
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

        # Anointable Notables (958 total, including 17 isBlighted)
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

        # Pre-classified non-excluded candidate pools for fast Euclidean radius queries
        smalls: list[str] = []
        notables: list[str] = []
        ks_candidates: list[str] = []
        socket_candidates: list[str] = []
        for nid, n in self.nodes.items():
            if nid not in self.coords or _is_radius_globally_excluded(n):
                continue
            if n.get("isKeystone") is True:
                ks_candidates.append(nid)
            elif n.get("isJewelSocket") is True:
                if nid not in ORPHANED_SOCKET_IDS and nid not in ASCENDANCY_SOCKET_IDS:
                    socket_candidates.append(nid)
            elif n.get("isNotable") is True:
                notables.append(nid)
            else:
                smalls.append(nid)

        self.small_passives: frozenset[str] = frozenset(smalls)
        self.notable_passives: frozenset[str] = frozenset(notables)

        # Compact coordinate tuples for tight inner-loop scans
        self._small_xy: tuple[tuple[str, float, float], ...] = tuple(
            (nid, self.coords[nid][0], self.coords[nid][1]) for nid in sorted(smalls, key=int)
        )
        self._notable_xy: tuple[tuple[str, float, float], ...] = tuple(
            (nid, self.coords[nid][0], self.coords[nid][1]) for nid in sorted(notables, key=int)
        )
        self._keystone_xy: tuple[tuple[str, float, float], ...] = tuple(
            (nid, self.coords[nid][0], self.coords[nid][1]) for nid in sorted(ks_candidates, key=int)
        )
        self._socket_xy: tuple[tuple[str, float, float], ...] = tuple(
            (nid, self.coords[nid][0], self.coords[nid][1]) for nid in sorted(socket_candidates, key=int)
        )

        # Per-instance query caches
        self._annulus_cache: dict[tuple[str, float, float, bool, bool, bool, bool], frozenset[str]] = {}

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

    def is_regular_jewel_socket(self, nid: str | int) -> bool:
        return str(nid) in self.regular_jewel_sockets

    def is_anointable_notable(self, name_or_nid: str | int) -> bool:
        key = str(name_or_nid)
        return key in self.anointable_notable_names or key in self.anointable_notables

    def is_small_passive(self, nid: str | int) -> bool:
        return str(nid) in self.small_passives

    def is_notable_passive(self, nid: str | int) -> bool:
        return str(nid) in self.notable_passives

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
        include_notable: bool = True,
        include_keystone: bool = False,
        include_jewel_socket: bool = False,
    ) -> frozenset[str]:
        """
        Return all non-excluded passive node IDs satisfying:
            (base_inner * 0.84)^2 <= (nx - cx)^2 + (ny - cy)^2 <= (base_outer * 0.84)^2
        Center node, ascendancy nodes, masteries, only-image nodes, blighted notables,
        and class start nodes are always excluded.
        """
        cid = str(center_nid)
        if cid not in self.coords:
            raise KeyError(f"Unknown passive tree node ID with coordinates: {center_nid!r}")

        cache_key = (
            cid,
            float(base_inner),
            float(base_outer),
            bool(include_small),
            bool(include_notable),
            bool(include_keystone),
            bool(include_jewel_socket),
        )
        cached = self._annulus_cache.get(cache_key)
        if cached is not None:
            return cached

        cx, cy = self.coords[cid]
        eff_inner = base_inner * JEWEL_DISTANCE_MULTIPLIER_1_0
        eff_outer = base_outer * JEWEL_DISTANCE_MULTIPLIER_1_0
        inner_sq = eff_inner * eff_inner
        outer_sq = eff_outer * eff_outer

        pools: list[tuple[tuple[str, float, float], ...]] = []
        if include_small:
            pools.append(self._small_xy)
        if include_notable:
            pools.append(self._notable_xy)
        if include_keystone:
            pools.append(self._keystone_xy)
        if include_jewel_socket:
            pools.append(self._socket_xy)

        hits: set[str] = set()
        for pool in pools:
            for nid, nx, ny in pool:
                if nid == cid:
                    continue
                dx = nx - cx
                dy = ny - cy
                d2 = dx * dx + dy * dy
                if inner_sq <= d2 <= outer_sq:
                    hits.add(nid)

        result = frozenset(hits)
        self._annulus_cache[cache_key] = result
        return result

    def nodes_in_circle(
        self,
        center_nid: str | int,
        radius_name: str,
        *,
        include_small: bool = True,
        include_notable: bool = True,
        include_keystone: bool = False,
        include_jewel_socket: bool = False,
    ) -> frozenset[str]:
        """Return passive node IDs inside a PoE2 1.0 circular jewel radius (`small` | `medium` | `large`)."""
        if radius_name not in CIRCLE_BASE_RADII:
            raise ValueError(f"Unknown circle radius {radius_name!r}; expected one of {sorted(CIRCLE_BASE_RADII)}")
        base_inner, base_outer = CIRCLE_BASE_RADII[radius_name]
        return self.nodes_in_annulus(
            center_nid,
            base_inner,
            base_outer,
            include_small=include_small,
            include_notable=include_notable,
            include_keystone=include_keystone,
            include_jewel_socket=include_jewel_socket,
        )

    def nodes_in_ring(
        self,
        socket_nid: str | int,
        ring_name: str,
        *,
        include_small: bool = True,
        include_notable: bool = True,
        include_keystone: bool = False,
        include_jewel_socket: bool = False,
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
            include_notable=include_notable,
            include_keystone=include_keystone,
            include_jewel_socket=include_jewel_socket,
        )

    def keystones_in_circle(self, center_nid: str | int, radius_name: str = "medium") -> frozenset[str]:
        """Return Keystone node IDs within `radius_name` of `center_nid` using exact Euclidean distance."""
        return self.nodes_in_circle(
            center_nid,
            radius_name,
            include_small=False,
            include_notable=False,
            include_keystone=True,
            include_jewel_socket=False,
        )

    def from_nothing_allocatable(self, keystone_name_or_nid: str | int) -> frozenset[str]:
        """
        Return all passives (smalls & notables) allocatable via `From Nothing` around a Keystone.
        Uses Small (840.0) radius and strictly excludes keystones, jewel sockets, blighted, and ascendancy nodes.
        """
        ks_nid = self.resolve_keystone_nid(keystone_name_or_nid)
        return self.nodes_in_circle(
            ks_nid,
            "small",
            include_small=True,
            include_notable=True,
            include_keystone=False,
            include_jewel_socket=False,
        )

    def controlled_metamorphosis_allocatable(self, socket_nid: str | int, ring_name: str) -> frozenset[str]:
        """
        Return all passives (smalls & notables) allocatable via `Controlled Metamorphosis`
        in `ring_name` around regular jewel socket `socket_nid`.
        Strictly excludes keystones, jewel sockets, blighted, and ascendancy nodes.
        """
        sid = str(socket_nid)
        if sid not in self.regular_jewel_sockets:
            raise ValueError(f"Node {sid!r} is not a regular PoE2 1.0 jewel socket")
        return self.nodes_in_ring(
            sid,
            ring_name,
            include_small=True,
            include_notable=True,
            include_keystone=False,
            include_jewel_socket=False,
        )

    def validate_disconnected_allocations(
        self,
        base_tree_nodes: Iterable[str | int],
        disconnected_nodes: Iterable[str | int],
        equipped_jewels: Sequence[Jewel],
    ) -> DisconnectedAllocationReport:
        """
        Verify every node in `disconnected_nodes`:
        1. Is directly unlocked by an equipped `FromNothingJewel` (in any allocated regular socket)
           or `ControlledMetamorphosisJewel` (in its own allocated regular socket).
        2. Costs 1 passive point each (tracked in `passive_point_cost`).
        3. Does NOT chain outward beyond the direct unlock radius/ring!
        """
        base_set = {str(n) for n in base_tree_nodes}
        disc_set = {str(n) for n in disconnected_nodes}
        errors: list[str] = []

        # Collect legal unlock union from equipped From Nothing & Controlled Metamorphosis jewels
        unlocked: set[str] = set()
        for jewel in equipped_jewels:
            if isinstance(jewel, FromNothingJewel):
                if jewel.socket_nid not in self.regular_jewel_sockets:
                    errors.append(f"From Nothing socket {jewel.socket_nid} is not a regular jewel socket")
                    continue
                if jewel.socket_nid not in base_set:
                    errors.append(f"From Nothing socket {jewel.socket_nid} is not allocated in base_tree_nodes")
                    continue
                try:
                    unlocked.update(self.from_nothing_allocatable(jewel.keystone_name))
                except KeyError as exc:
                    errors.append(str(exc))
            elif isinstance(jewel, ControlledMetamorphosisJewel):
                if jewel.socket_nid not in self.regular_jewel_sockets:
                    errors.append(f"Controlled Metamorphosis socket {jewel.socket_nid} is not a regular jewel socket")
                    continue
                if jewel.socket_nid not in base_set:
                    errors.append(
                        f"Controlled Metamorphosis socket {jewel.socket_nid} is not allocated in base_tree_nodes"
                    )
                    continue
                try:
                    unlocked.update(self.controlled_metamorphosis_allocatable(jewel.socket_nid, jewel.ring_name))
                except ValueError as exc:
                    errors.append(str(exc))

        overlap = disc_set & base_set
        if overlap:
            errors.append(f"Disconnected nodes already present in base_tree_nodes: {sorted(overlap, key=int)}")

        legal_disc = disc_set & unlocked
        illegal_disc = disc_set - unlocked

        # Identify outward chaining attempts: illegal disconnected nodes adjacent to a legal disconnected node
        chained: set[str] = set()
        if illegal_disc:
            # BFS from legal_disc through illegal_disc to catch multi-hop chains too
            frontier = set(legal_disc)
            visited_chain: set[str] = set()
            while frontier:
                nxt: set[str] = set()
                for u in frontier:
                    for nb in self.adj.get(u, ()):
                        if nb in illegal_disc and nb not in visited_chain:
                            visited_chain.add(nb)
                            nxt.add(nb)
                frontier = nxt
            chained = visited_chain

            if chained:
                errors.append(f"Illegal outward chaining from disconnected nodes: {sorted(chained, key=int)}")
            non_chained_illegal = illegal_disc - chained
            if non_chained_illegal:
                errors.append(
                    f"Disconnected nodes not unlocked by any equipped From Nothing / Controlled Metamorphosis: "
                    f"{sorted(non_chained_illegal, key=int)}"
                )

        # Each disconnected node costs exactly 1 passive point (excluding any erroneous base overlap)
        point_cost = len(disc_set - base_set)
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
# PoE2DB 1.0 Time-Lost Mod Pool Loader
# ---------------------------------------------------------------------------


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
    mods: list[dict] = json.loads(main_path.read_text())
    if include_desecrated:
        desc_path = mods_dir / f"Time-Lost_{base_type}_desecrated.json"
        if desc_path.exists():
            mods.extend(json.loads(desc_path.read_text()))
    return mods


# ---------------------------------------------------------------------------
# Jewel Family Effect Evaluators
# ---------------------------------------------------------------------------


def evaluate_time_lost_effects(
    jewel: TimeLostJewel,
    allocated_nodes: Iterable[str | int],
    geom: PassiveTreeGeometry,
    node_stat_fn: Callable[[str], Mapping[str, float]],
) -> TimeLostEvaluation:
    """
    Compute exact PoE2 1.0 radius-scaled stat deltas on allocated Small & Notable passives
    inside `jewel`'s socket radius PLUS per-allocated-node grants (including optional desecrated mod).

    `Grand` (Large radius) enforces its `-25%` (`reduced Effect of Small Passive Skills in Radius`)
    penalty additively with `of Potency` (`+16..24%`).
    """
    alloc_set = {str(n) for n in allocated_nodes}
    in_radius = geom.nodes_in_circle(
        jewel.socket_nid,
        jewel.radius_tier,
        include_small=True,
        include_notable=True,
        include_keystone=False,
        include_jewel_socket=False,
    )
    small_nodes = frozenset(nid for nid in in_radius if nid in alloc_set and geom.is_small_passive(nid))
    notable_nodes = frozenset(nid for nid in in_radius if nid in alloc_set and geom.is_notable_passive(nid))

    net_small_pct = jewel.net_small_effect_pct
    net_notable_pct = jewel.net_notable_effect_pct
    small_ratio = net_small_pct / 100.0
    notable_ratio = net_notable_pct / 100.0

    scaled_deltas: dict[str, float] = {}
    if small_ratio != 0.0:
        for nid in sorted(small_nodes, key=int):
            for stat_key, val in node_stat_fn(nid).items():
                scaled_deltas[stat_key] = scaled_deltas.get(stat_key, 0.0) + float(val) * small_ratio

    if notable_ratio != 0.0:
        for nid in sorted(notable_nodes, key=int):
            for stat_key, val in node_stat_fn(nid).items():
                scaled_deltas[stat_key] = scaled_deltas.get(stat_key, 0.0) + float(val) * notable_ratio

    small_count = len(small_nodes)
    notable_count = len(notable_nodes)

    grant_deltas: dict[str, float] = {}
    if small_count > 0:
        for g in jewel.small_grants:
            grant_deltas[g.stat_key] = grant_deltas.get(g.stat_key, 0.0) + float(g.value) * small_count
    if notable_count > 0:
        for g in jewel.notable_grants:
            grant_deltas[g.stat_key] = grant_deltas.get(g.stat_key, 0.0) + float(g.value) * notable_count
    if jewel.desecrated_mod is not None:
        dm = jewel.desecrated_mod
        mult = small_count if dm.target == "small" else notable_count
        if mult > 0:
            grant_deltas[dm.stat_key] = grant_deltas.get(dm.stat_key, 0.0) + float(dm.value) * mult

    total_deltas: dict[str, float] = dict(scaled_deltas)
    for k, v in grant_deltas.items():
        total_deltas[k] = total_deltas.get(k, 0.0) + v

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
        include_notable=True,
        include_keystone=False,
        include_jewel_socket=False,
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
    amulet_anoint: str | None = None,
    node_stat_fn: Callable[[str], Mapping[str, float]] | None = None,
) -> MegalomaniacEvaluation:
    """
    Evaluate a `MegalomaniacJewel`, deduplicating against all notables already allocated on the
    passive tree (and optional amulet anoint) so identical notables are never double-counted.
    """
    allocated_names: set[str] = set()
    for nid in allocated_nodes:
        n = geom.nodes.get(str(nid))
        if n and n.get("isNotable") and n.get("name"):
            allocated_names.add(str(n["name"]))
    if amulet_anoint:
        allocated_names.add(amulet_anoint)

    newly_granted = jewel.effective_notables(allocated_names)
    newly_set = set(newly_granted)
    duplicates = tuple(name for name in jewel.notables if name not in newly_set)

    stat_totals: dict[str, float] = {}
    if node_stat_fn is not None:
        for name in newly_granted:
            nids = geom.notable_name_to_nids.get(name)
            if nids:
                for k, v in node_stat_fn(nids[0]).items():
                    stat_totals[k] = stat_totals.get(k, 0.0) + float(v)

    return MegalomaniacEvaluation(
        newly_granted_notables=newly_granted,
        duplicate_notables=duplicates,
        stat_totals=stat_totals,
    )


def evaluate_heart_of_the_well(jewel: HeartOfTheWellJewel) -> dict[str, float]:
    """Aggregate rolled prefix & suffix stat bonuses from a Heart of the Well jewel."""
    totals: dict[str, float] = {}
    for roll in jewel.prefixes:
        if roll.mod_key not in HEART_OF_THE_WELL_PREFIXES:
            raise KeyError(f"Unknown Heart of the Well prefix: {roll.mod_key!r}")
        totals[roll.mod_key] = totals.get(roll.mod_key, 0.0) + float(roll.value)
    for roll in jewel.suffixes:
        if roll.mod_key not in HEART_OF_THE_WELL_SUFFIXES:
            raise KeyError(f"Unknown Heart of the Well suffix: {roll.mod_key!r}")
        totals[roll.mod_key] = totals.get(roll.mod_key, 0.0) + float(roll.value)
    return totals


# ---------------------------------------------------------------------------
# Per-Jewel PoE2 1.0 Legality Checks
# ---------------------------------------------------------------------------


def validate_jewel_mechanics(jewel: Jewel, geom: PassiveTreeGeometry | None = None) -> list[str]:
    """Validate PoE2 1.0 mod pools, value bounds, and affix legality for a single jewel."""
    errors: list[str] = []

    if jewel.corrupt_implicit is not None:
        ci = jewel.corrupt_implicit
        bounds = CORRUPTED_JEWEL_IMPLICITS.get(ci.key)
        if bounds is None:
            errors.append(f"Unknown corrupted jewel implicit: {ci.key!r}")
        elif not (bounds[0] <= ci.value <= bounds[1]):
            errors.append(f"Corrupted implicit {ci.key}={ci.value} outside PoE2 1.0 range {bounds}")

    if isinstance(jewel, FromNothingJewel):
        if geom is not None:
            try:
                geom.resolve_keystone_nid(jewel.keystone_name)
            except KeyError:
                errors.append(f"From Nothing keystone {jewel.keystone_name!r} not found in tree-1.0.0.json")
        elif not jewel.keystone_name:
            errors.append("From Nothing keystone_name must be non-empty")

    elif isinstance(jewel, ControlledMetamorphosisJewel):
        if jewel.ring_name not in CONTROLLED_METAMORPHOSIS_BASE_RINGS:
            errors.append(f"Unknown Controlled Metamorphosis ring_name {jewel.ring_name!r}")
        lo, hi = CONTROLLED_METAMORPHOSIS_ELE_RES_RANGE
        if not (lo <= jewel.all_ele_res_penalty <= hi):
            errors.append(
                f"Controlled Metamorphosis all_ele_res_penalty={jewel.all_ele_res_penalty} outside [{lo}, {hi}]"
            )
        if jewel.chaos_res_penalty != 0.0:
            errors.append(
                f"Controlled Metamorphosis chaos_res_penalty={jewel.chaos_res_penalty} is illegal in PoE2 1.0 "
                "(removed in 0.4.0)"
            )

    elif isinstance(jewel, TimeLostJewel):
        errors.extend(jewel.validate_affixes())

    elif isinstance(jewel, PrismOfBeliefJewel):
        if not jewel.skill_name.strip():
            errors.append("Prism of Belief skill_name must be non-empty")
        lo_l, hi_l = PRISM_OF_BELIEF_LEVEL_RANGE
        if not (lo_l <= jewel.level_bonus <= hi_l):
            errors.append(f"Prism of Belief level_bonus={jewel.level_bonus} outside [{lo_l}, {hi_l}]")

    elif isinstance(jewel, FleshCrucibleJewel):
        if geom is not None:
            try:
                geom.resolve_keystone_nid(jewel.keystone_name)
            except KeyError:
                errors.append(f"Flesh Crucible keystone {jewel.keystone_name!r} not found in tree-1.0.0.json")
        elif not jewel.keystone_name:
            errors.append("Flesh Crucible keystone_name must be non-empty")
        bounds = FLESH_CRUCIBLE_PENALTIES.get(jewel.penalty_type)
        if bounds is None:
            errors.append(f"Unknown Flesh Crucible penalty_type {jewel.penalty_type!r}")
        elif not (bounds[0] <= jewel.penalty_pct <= bounds[1]):
            errors.append(f"Flesh Crucible penalty_pct={jewel.penalty_pct} outside [{bounds[0]}, {bounds[1]}]")

    elif isinstance(jewel, MegalomaniacJewel):
        if len(jewel.notables) not in (2, 3):
            errors.append(f"Megalomaniac must have 2 or 3 notables, got {len(jewel.notables)}")
        if len(set(jewel.notables)) != len(jewel.notables):
            errors.append(f"Megalomaniac cannot roll duplicate notables: {jewel.notables}")
        if geom is not None:
            for name in jewel.notables:
                if name not in geom.anointable_notable_names:
                    errors.append(
                        f"Megalomaniac notable {name!r} is not an anointable notable (missing recipe in tree-1.0.0.json)"
                    )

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
            elif not (spec.min_val <= roll.value <= spec.max_val):
                errors.append(
                    f"Against the Darkness mod {roll.mod_key}={roll.value} outside PoE2 1.0 range "
                    f"[{spec.min_val}, {spec.max_val}]"
                )

    elif isinstance(jewel, HeartOfTheWellJewel):
        if len(jewel.prefixes) > 2:
            errors.append(f"Heart of the Well allows at most 2 prefixes, got {len(jewel.prefixes)}")
        if len(jewel.suffixes) > 2:
            errors.append(f"Heart of the Well allows at most 2 suffixes, got {len(jewel.suffixes)}")
        if len(jewel.prefixes) + len(jewel.suffixes) == 0:
            errors.append("Heart of the Well must have at least 1 modifier")
        seen_p: set[str] = set()
        for roll in jewel.prefixes:
            if roll.mod_key in seen_p:
                errors.append(f"Heart of the Well duplicate prefix {roll.mod_key!r}")
            seen_p.add(roll.mod_key)
            spec = HEART_OF_THE_WELL_PREFIXES.get(roll.mod_key)
            if spec is None:
                errors.append(f"Heart of the Well prefix {roll.mod_key!r} not in 35-prefix pool")
            elif not (spec.min_val <= roll.value <= spec.max_val):
                errors.append(
                    f"Heart of the Well prefix {roll.mod_key}={roll.value} outside [{spec.min_val}, {spec.max_val}]"
                )
        seen_s: set[str] = set()
        for roll in jewel.suffixes:
            if roll.mod_key in seen_s:
                errors.append(f"Heart of the Well duplicate suffix {roll.mod_key!r}")
            seen_s.add(roll.mod_key)
            spec = HEART_OF_THE_WELL_SUFFIXES.get(roll.mod_key)
            if spec is None:
                errors.append(f"Heart of the Well suffix {roll.mod_key!r} not in 38-suffix pool")
            elif not (spec.min_val <= roll.value <= spec.max_val):
                errors.append(
                    f"Heart of the Well suffix {roll.mod_key}={roll.value} outside [{spec.min_val}, {spec.max_val}]"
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

    return errors


# ---------------------------------------------------------------------------
# Realistic PoE2 1.0 Market-Price Estimator & Tier Gating
# ---------------------------------------------------------------------------


def _roll_quality(val: float, lo: float, hi: float) -> float:
    if hi <= lo:
        return 1.0
    return max(0.0, min(1.0, (val - lo) / (hi - lo)))


def _corrupt_implicit_premium(implicit: CorruptImplicit | None) -> float:
    if implicit is None:
        return 0.0
    if implicit.key == "corrupted_blood_immunity":
        return 14.0
    if implicit.key in ("immune_maim", "cannot_be_hindered", "cannot_be_blinded"):
        return 3.0
    if implicit.key == "chaos_res":
        return 1.5 + 1.5 * _roll_quality(implicit.value, 3.0, 7.0)
    return 0.5 + 0.5 * _roll_quality(implicit.value, 5.0, 10.0)


def estimate_jewel_price_div(
    jewel: Jewel,
    *,
    meta_skills: Iterable[str] = DEFAULT_META_SKILLS,
    meta_keystones: Iterable[str] = DEFAULT_META_KEYSTONES,
    build_dump_stats: Iterable[str] = (),
    meta_notables: Iterable[str] = DEFAULT_META_NOTABLES,
    good_notables: Iterable[str] = (),
) -> float:
    """
    Deterministic PoE2 1.0 market-price estimator (in Divine Orbs) for tier gating.

    Calibrated to realistic PoE2 1.0 trade liquidity:
    - Off-meta / heavy-penalty / budget 2-3 mod Small Time-Lost / 1-good Megalomaniac sit at 0.5-2 Div (Early/Mid).
    - Mid-tier rolls (Greater Time-Lost, Medium/Med-Large Controlled Metamorphosis, 2-good Megalomaniac) sit at 3-15 Div (Mid).
    - Meta high-end rolls (+3 meta Prism of Belief, meta From Nothing, dump-stat 15% Flesh Crucible) sit at 20-75 Div (Late).
    - Perfect/double-BiS chase rolls (Massive -5% Controlled Metamorphosis, max double-BiS Against the Darkness,
      4x BiS Heart of the Well, 3x S-tier Megalomaniac, double-effect Grand Time-Lost Diamond) sit at 80-250 Div (Chase).
    """
    meta_skill_set = set(meta_skills)
    meta_ks_set = set(meta_keystones)
    dump_stat_set = set(build_dump_stats)
    meta_notable_set = set(meta_notables)
    good_notable_set = set(good_notables)
    implicit_add = _corrupt_implicit_premium(jewel.corrupt_implicit)

    if isinstance(jewel, FromNothingJewel):
        if jewel.keystone_name in DEFAULT_ULTRA_META_KEYSTONES and jewel.keystone_name in meta_ks_set:
            base = 85.0
        elif jewel.keystone_name in meta_ks_set:
            base = 48.0
        elif jewel.keystone_name in DEFAULT_MID_KEYSTONES:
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
        # Ele res roll in [-20, -5]: heavier penalty is much cheaper, -5..-6% commands a steep premium
        pen = jewel.all_ele_res_penalty
        if pen <= -16.0:
            # -20 -> 0.85, -16 -> 1.05
            res_mult = 0.85 + 0.05 * (pen + 20.0)
        elif pen <= -11.0:
            # -15 -> 1.25, -11 -> 1.65
            res_mult = 1.15 + 0.10 * (pen + 16.0)
        elif pen <= -7.0:
            # -10 -> 1.90, -7 -> 2.65
            res_mult = 1.65 + 0.25 * (pen + 11.0)
        else:
            # -6 -> 3.00, -5 -> 3.50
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

        radius_scale = {"small": 1.0, "medium": 2.4, "large": 4.2}[jewel.radius_tier]
        diamond_scale = 2.2 if jewel.base_type == "Diamond" else 1.0

        if has_potency and has_supremacy:
            # Double-effect suffix roll is rare & synergistic (especially on Grand / Diamond)
            avg_q = 0.5 * (q_pot + q_sup)
            price += (8.0 + 10.0 * avg_q) * radius_scale * diamond_scale
        elif has_potency or has_supremacy:
            q = q_pot if has_potency else q_sup
            price += (0.5 + 1.8 * q) * radius_scale * (1.5 if jewel.base_type == "Diamond" else 1.0)

        n_grants = len(jewel.small_grants) + len(jewel.notable_grants)
        if n_grants > 0:
            per_grant = (0.45 if jewel.radius_tier == "small" else 1.6) * (1.8 if jewel.base_type == "Diamond" else 1.0)
            price += n_grants * per_grant
            # 4-mod finished jewel premium (when grants + effect/radius fill all 4 slots)
            if jewel.total_explicit_mods >= 4:
                price *= 1.35 if jewel.radius_tier == "small" else 1.55

        if jewel.desecrated_mod is not None:
            price += 3.5 * (1.5 if jewel.base_type == "Diamond" else 1.0)

        if jewel.has_liquid_contempt_fracture:
            price = price * 1.5 + 12.0

        return round(price + implicit_add, 2)

    if isinstance(jewel, PrismOfBeliefJewel):
        is_meta = jewel.skill_name in meta_skill_set
        if is_meta:
            base = {1: 4.0, 2: 22.0, 3: 68.0}.get(jewel.level_bonus, 68.0)
        else:
            base = {1: 0.8, 2: 4.5, 3: 14.0}.get(jewel.level_bonus, 14.0)
        return round(base + implicit_add, 2)

    if isinstance(jewel, FleshCrucibleJewel):
        if jewel.keystone_name in meta_ks_set:
            ks_base = 22.0
        elif jewel.keystone_name in DEFAULT_MID_KEYSTONES:
            ks_base = 6.0
        else:
            ks_base = 1.5

        universal_dumps = KEYSTONE_UNIVERSAL_DUMP_STATS.get(jewel.keystone_name, frozenset())
        is_dump = jewel.penalty_type in dump_stat_set or jewel.penalty_type in universal_dumps
        if is_dump:
            arb_mult = 3.0
        elif jewel.penalty_type in ("less_damage", "less_ms"):
            arb_mult = 0.35
        else:
            arb_mult = 0.70

        # 10% penalty -> 1.60x, 15% -> 1.075x, 20% -> 0.55x
        roll_factor = max(0.55, 1.60 - 0.105 * (jewel.penalty_pct - 10.0))
        return round(ks_base * arb_mult * roll_factor + implicit_add, 2)

    if isinstance(jewel, MegalomaniacJewel):
        n_meta = sum(1 for n in jewel.notables if n in meta_notable_set)
        n_good = sum(1 for n in jewel.notables if n in good_notable_set and n not in meta_notable_set)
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

    if isinstance(jewel, StandardRareJewel):
        n = len(jewel.mods)
        if n == 0:
            base = 0.05
        else:
            avg_q = sum(max(0.0, min(1.0, m.roll_quality)) for m in jewel.mods) / n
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
    build_dump_stats: Iterable[str] = (),
    meta_notables: Iterable[str] = DEFAULT_META_NOTABLES,
    good_notables: Iterable[str] = (),
) -> bool:
    """Return True iff `jewel` passes PoE2 1.0 mechanics checks and fits `tier`'s single-jewel price cap."""
    budget = TIER_JEWEL_BUDGETS.get(tier)
    if budget is None:
        raise ValueError(f"Unknown endgame tier {tier!r}; expected one of {sorted(TIER_JEWEL_BUDGETS)}")
    if validate_jewel_mechanics(jewel, geom=geom):
        return False
    price = estimate_jewel_price_div(
        jewel,
        meta_skills=meta_skills,
        meta_keystones=meta_keystones,
        build_dump_stats=build_dump_stats,
        meta_notables=meta_notables,
        good_notables=good_notables,
    )
    return price <= budget.max_single_div


def validate_jewel_loadout(
    jewels: Sequence[Jewel],
    tier: str,
    allocated_nodes: Iterable[str | int],
    geom: PassiveTreeGeometry,
    *,
    disconnected_nodes: Iterable[str | int] = (),
    meta_skills: Iterable[str] = DEFAULT_META_SKILLS,
    meta_keystones: Iterable[str] = DEFAULT_META_KEYSTONES,
    build_dump_stats: Iterable[str] = (),
    meta_notables: Iterable[str] = DEFAULT_META_NOTABLES,
    good_notables: Iterable[str] = (),
) -> JewelLoadoutValidation:
    """
    Validate a complete jewel loadout against PoE2 1.0 rules and market-price tier caps:
    - Distinct allocated regular jewel sockets
    - `Limit: 1` per unique jewel family
    - Valid PoE2 1.0 mod rolls, ranges, and affix splits
    - Per-jewel (`max_single_div`) and total-loadout (`max_total_div`) price budget caps
    - Optional disconnected passive allocation legality (no outward chaining)
    """
    errors: list[str] = []
    budget = TIER_JEWEL_BUDGETS.get(tier)
    if budget is None:
        errors.append(f"Unknown endgame tier {tier!r}; expected one of {sorted(TIER_JEWEL_BUDGETS)}")

    alloc_set = {str(n) for n in allocated_nodes}
    used_sockets: set[str] = set()
    family_counts: dict[str, int] = {}
    prices: list[float] = []

    for idx, jewel in enumerate(jewels):
        # 1. Socket legality & distinctness
        sid = jewel.socket_nid
        if not geom.is_regular_jewel_socket(sid):
            errors.append(f"Jewel #{idx} ({jewel.family}) targets non-regular jewel socket {sid!r}")
        elif sid not in alloc_set:
            errors.append(f"Jewel #{idx} ({jewel.family}) targets unallocated jewel socket {sid!r}")
        if sid in used_sockets:
            errors.append(f"Duplicate jewel socket {sid!r} occupied by multiple jewels")
        used_sockets.add(sid)

        # 2. Unique Limit: 1 enforcement
        fam = jewel.family
        family_counts[fam] = family_counts.get(fam, 0) + 1
        if jewel.unique_limit is not None and family_counts[fam] > jewel.unique_limit:
            errors.append(f"Unique jewel family {fam!r} exceeds Limit: {jewel.unique_limit}")

        # 3. Per-jewel 1.0 mechanical legality
        mech_errors = validate_jewel_mechanics(jewel, geom=geom)
        for err in mech_errors:
            errors.append(f"Jewel #{idx} ({fam}): {err}")

        # 4. Price estimation & single-jewel cap
        price = estimate_jewel_price_div(
            jewel,
            meta_skills=meta_skills,
            meta_keystones=meta_keystones,
            build_dump_stats=build_dump_stats,
            meta_notables=meta_notables,
            good_notables=good_notables,
        )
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
        disc_report = geom.validate_disconnected_allocations(alloc_set, disc_list, jewels)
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
