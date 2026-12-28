"""Deterministic PoE2 1.0 Special-Currency Hidden-Mod & Vaal Unique Variant Engine.

Single source of truth shared across SebBuildPOE2 optimizers (Invoker Dagger & Master at Arms Sword) for
hidden / special-currency item outcomes backed strictly by Priority-1 PoE2 1.0 datamine files in
``data/poe2db_1.0/`` (including ``1.0.0`` version-history overrides) and dated, anonymized public market
snapshots:

  1. **Vaal Cultivation Orb** (``data/poe2db_1.0/Vaal_Cultivation_Orb.txt``, 48 eligible Vaal Uniques, 216
     cultivated mods):
       * Applies ONLY to an already-**Corrupted** item from the exact 48-unique Vaal allowlist.
       * Using it on any non-Vaal unique (e.g. ``Hinekora's Sight``, ``Mageblood``, ``Sorrowshroud``,
         ``Fidelio``, ``Blood Price``, ``Cloak of Flame``) destroys/replaces it with a random Corrupted
         Unique of the same item class — never cultivates it.
       * **Replaces** 1 or 2 replaceable explicit modifiers with item-specific cultivated modifiers from that
         unique's own pool (never cross-item), strictly tracking ``lost_lines`` and honoring 1.0.0
         ``protected_explicits`` (e.g. ``Redflare Conduit`` cannot remove ``Lose all Power Charges on
         reaching maximum Power Charges`` in 1.0.0; ``Atziri's Acuity`` protects ``Leech 10%`` & ``Vaal
         Pact`` and replaced ``Chance to Bleed`` with ``30-50% increased Magnitude of Bleeding`` in 1.0.0).
       * Fails closed if a Vaal unique's replaceable-explicit table is absent from the datamine.
  2. **Ordinary Vaal Orb Corruption** (``data/poe2db_1.0/Vaal_Orb.txt`` + slot tables):
       * Applies ONLY to **Uncorrupted**, **Unsanctified** Unique or Rare equipment/jewels.
       * Adds a slot-legal **Corrupted Enchantment** (e.g. ``Hinekora's Sight`` with ``Leech 2% of Physical
         Attack Damage as Mana``, ``Leech 3% of Physical Attack Damage as Life``, ``+1 to Level of all
         Skills``, ``+1% to all Maximum Elemental Resistances``) OR ``+1 Augment Socket`` on socketable
         equipment — mutually exclusive from a single Vaal Orb (getting both requires an ``Architect's Orb``
         double-corruption with destruction risk). Never stacks a second ordinary enchant onto an already
         corrupted/enchanted item.
  3. **Orbs of Sacrifice** (``Yaomac's`` Weapon/Quiver, ``Kopec's`` Armour, ``Kamasa's`` Amulet/Ring/Belt,
     ``Yugul's`` Jewel — ``data/poe2db_1.0/*_Orb_of_Sacrifice.txt``):
       * Applies ONLY to **Corrupted Rare** items (NEVER Uniques!) of the matching slot class that ALREADY
         carry the exact paired predecessor Corruption Enchantment.
       * **Replaces** (removes predecessor, inserts upgraded) the Corruption Enchantment with the exact paired
         ``Corrupted Upgrade Mod`` AND **removes 1 explicit modifier** (max 5 explicits on equipment, max 2 on
         3-mod Rare Jewels). Fails closed on unknown classes, unpaired enchants, or fabricated loss labels.
  4. **Other PoE2 1.0 Special Currencies**:
       * ``Vaal Blacksmith's / Armourer's / Arcanist's / Catalysing Infuser``: pushes an uncorrupted 20%
         quality item up to **30% quality** with a chance to Corrupt it.
       * ``Omen of Sanctification`` + ``Divine Orb``: **Uncorrupted Rare** items ONLY; multiplies each
         modifier roll by ``78%–122%`` and marks the item **Sanctified** (mutually exclusive with Corruption).
       * ``Architect's Orb`` / ``Crystallised Corruption``: modifies an already-Corrupted Equipment/Jewel or
         Skill Gem unpredictably or destroys it.
  5. **Verified Anonymized Market Pricing & Break-Even Separation**:
       * A variant is accepted as ``status="priced_verified"`` ONLY when the dated snapshot preserves complete
         anonymized evidence: exact ``query_filters``, full ``full_prices_div`` supporting the exact median,
         and ``anonymized_listings`` proving matching/present & absent/replaced mods with zero secrets or
         seller IDs. Any outcome missing complete evidence is automatically downgraded to ``unpriced_what_if``
         (``price_div=None``) and strictly excluded from verified affordable wins.
       * Zero invented craft probabilities or fabricated prices.
"""

from __future__ import annotations

import copy
import functools
import itertools
import json
import math
import re
import statistics
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.core import validators as val

# ===========================================================================
# 1. Public Types, Constants & Datamine Paths
# ===========================================================================

MechanismKind = Literal[
    "ordinary_vaal_enchant",
    "ordinary_vaal_socket",
    "vaal_cultivation",
    "orb_of_sacrifice",
    "vaal_quality_infuser",
    "architect_double_corrupt",
    "sanctification",
]
PriceStatus = Literal["priced_verified", "indicative_low_sample", "unpriced_what_if"]
PriceConfidence = Literal["high", "medium", "low", "none"]
BuildArchetype = Literal["invoker_dagger", "maa_sword", "both"]

#: Minimum verified matching listing count required to qualify as `priced_verified` (`n < 3` is indicative only).
MIN_VERIFIED_SAMPLE_SIZE: int = 3

SPECIAL_CURRENCIES_JSON: Path = _P.POE2DB_DIR / "special_currencies_1.0.json"
MARKET_SNAPSHOT_JSON: Path = _P.POE2DB_DIR / "special_variant_market_2026-12-16.json"

TIER_ORDER: dict[str, int] = {"early": 0, "mid": 1, "late": 2, "chase": 3}

#: Sensible default per-slot ceiling (Divines) when a caller does not pass `max_price_div`.
DEFAULT_STAGE_MAX_ITEM_PRICE_DIV: dict[str, float] = {
    "early": 0.5,
    "mid": 3.0,
    "late": 15.0,
    "chase": 150.0,
}

#: Item classes with Augment sockets eligible for ordinary Vaal Orb `+1 Augment Socket`.
SOCKETABLE_ITEM_CLASSES: frozenset[str] = frozenset(
    {
        "Two Hand Swords",
        "One Hand Swords",
        "Daggers",
        "Claws",
        "One Hand Axes",
        "Two Hand Axes",
        "One Hand Maces",
        "Two Hand Maces",
        "Spears",
        "Quarterstaves",
        "Bows",
        "Crossbows",
        "Flails",
        "Wands",
        "Staves",
        "Sceptres",
        "Body Armours",
        "Helmets",
        "Gloves",
        "Boots",
        "Shields",
        "Foci",
    }
)

#: Priority-1 PoE2 1.0 base explicit template lists for non-Vaal uniques used in strict full-multiset
#: market evidence verification (live `poe2db.tw/us/*` + GGPK `Data/StatDescriptions/stat_descriptions.lua`).
NON_VAAL_UNIQUE_BASE_EXPLICITS: dict[str, tuple[str, ...]] = {
    "Hinekora's Sight": (
        "+(500—1000) to Accuracy Rating",
        "+(500—1000) to Evasion Rating",
        "Cannot be Blinded",
        "Inevitable Attack Critical Hits",
    ),
    # Live `https://poe2db.tw/us/Blood_Price` + PoB2 dev `src/Data/StatDescriptions/stat_descriptions.lua:248028-248033`
    # (`blood_price_extra_blood` -> `Extra blood`)
    "Blood Price": (
        "(80—100)% increased Armour",
        "+(180—220) to maximum Life",
        "Attacks gain added Physical damage equal to (15—20)% of their Life Cost",
        "Enemies in your Presence have at least 10% of Life Reserved",
        "Blood Magic",
        "Extra blood",
    ),
    "Cloak of Flame": (
        "+(30—50) to maximum Energy Shield",
        "+(30—50)% to Fire Resistance",
        "(30—50)% reduced Ignite Duration on you",
        "50% of Physical Damage taken as Fire Damage",
        "25 to 35 Fire Thorns damage",
    ),
    # Live `https://poe2db.tw/us/Fidelio` (`data/poe2db_1.0/Fidelio.txt`, 1.0.0)
    "Fidelio": (
        "(100—120)% increased Evasion and Energy Shield",
        "+(10—20) to Dexterity and Intelligence",
        "Chance to Deflect Hits is Lucky if Stealth has broken Recently",
        "Surprise enemies in your Presence when you break Stealth",
        "Trigger Curtain Call when your Marks Activate",
    ),
    "Sorrowshroud": (
        "(180—240)% increased Evasion and Energy Shield",
        "+(20—30) to Dexterity",
        "(30—50)% increased Critical Hit chance with Ambushing Skills",
        "Shades cannot be damaged by enemies while you have no Equipped Helmet",
        "Shade duration is infinite",
    ),
    "Mageblood": ("All Mage's Legacies have (25—50)% increased effect per duplicate Mage's Legacy you have",),
    # Live `https://poe2db.tw/us/Agnar` (`data/poe2db_1.0/Agnar.txt`, 1.0.0: `+(5—8)% to Critical Hit Chance`)
    "Agnar": (
        "Hits with this Weapon have (2—4) to (5—7) Added Cold Damage per Player Level",
        "+(5—8)% to Critical Hit Chance",
        "+(10—20)% to Critical Damage Bonus",
        "Hits with this Weapon Penetrate 50% Cold Resistance against Frozen Enemies",
        "(50—100)% increased Immobilisation Buildup",
        "Life Leech recovers based on your Cold damage as well as Physical damage",
    ),
}

#: Descriptive / metadata keys that must NEVER count as real simulator support or cause false-positive audits.
_PSEUDO_SIM_EFFECT_KEYS: frozenset[str] = frozenset(
    {
        "es_degen_removed",
        "rage_loss_removed",
        "deflection_penalty_removed",
        "rare_explicit_slots_delta",
        "quality_delta",
        "extra_sockets",
        "sanctify_multiplier",
    }
)

#: Item-construction invariants enforced by `item_model`/`validators` (not combat-simulator formulas).
_ITEM_INVARIANT_GLOBAL_KEYS: frozenset[str] = frozenset(
    {
        "augment_socket_override",
        "only_soul_cores",
        "no_attr_requirements",
    }
)

#: Maps Item Class -> Orb of Sacrifice name (`data/poe2db_1.0/*_Orb_of_Sacrifice.txt`).
SACRIFICE_ORB_BY_ITEM_CLASS: dict[str, str] = {
    "Daggers": "Yaomac's Orb of Sacrifice",
    "One Hand Swords": "Yaomac's Orb of Sacrifice",
    "Two Hand Swords": "Yaomac's Orb of Sacrifice",
    "Claws": "Yaomac's Orb of Sacrifice",
    "One Hand Axes": "Yaomac's Orb of Sacrifice",
    "Two Hand Axes": "Yaomac's Orb of Sacrifice",
    "One Hand Maces": "Yaomac's Orb of Sacrifice",
    "Two Hand Maces": "Yaomac's Orb of Sacrifice",
    "Spears": "Yaomac's Orb of Sacrifice",
    "Quarterstaves": "Yaomac's Orb of Sacrifice",
    "Bows": "Yaomac's Orb of Sacrifice",
    "Crossbows": "Yaomac's Orb of Sacrifice",
    "Flails": "Yaomac's Orb of Sacrifice",
    "Wands": "Yaomac's Orb of Sacrifice",
    "Staves": "Yaomac's Orb of Sacrifice",
    "Sceptres": "Yaomac's Orb of Sacrifice",
    "Quivers": "Yaomac's Orb of Sacrifice",
    "Body Armours": "Kopec's Orb of Sacrifice",
    "Helmets": "Kopec's Orb of Sacrifice",
    "Gloves": "Kopec's Orb of Sacrifice",
    "Boots": "Kopec's Orb of Sacrifice",
    "Shields": "Kopec's Orb of Sacrifice",
    "Foci": "Kopec's Orb of Sacrifice",
    "Amulets": "Kamasa's Orb of Sacrifice",
    "Rings": "Kamasa's Orb of Sacrifice",
    "Belts": "Kamasa's Orb of Sacrifice",
    "Jewels": "Yugul's Orb of Sacrifice",
}

#: Maps Item Class -> Vaal Quality Infuser (`data/poe2db_1.0/Vaal_*_Infuser.txt`, caps quality at 30%).
QUALITY_INFUSER_BY_ITEM_CLASS: dict[str, str] = {
    "Daggers": "Vaal Blacksmith's Infuser",
    "One Hand Swords": "Vaal Blacksmith's Infuser",
    "Two Hand Swords": "Vaal Blacksmith's Infuser",
    "Claws": "Vaal Blacksmith's Infuser",
    "One Hand Axes": "Vaal Blacksmith's Infuser",
    "Two Hand Axes": "Vaal Blacksmith's Infuser",
    "One Hand Maces": "Vaal Blacksmith's Infuser",
    "Two Hand Maces": "Vaal Blacksmith's Infuser",
    "Spears": "Vaal Blacksmith's Infuser",
    "Quarterstaves": "Vaal Blacksmith's Infuser",
    "Bows": "Vaal Blacksmith's Infuser",
    "Crossbows": "Vaal Blacksmith's Infuser",
    "Flails": "Vaal Blacksmith's Infuser",
    "Body Armours": "Vaal Armourer's Infuser",
    "Helmets": "Vaal Armourer's Infuser",
    "Gloves": "Vaal Armourer's Infuser",
    "Boots": "Vaal Armourer's Infuser",
    "Shields": "Vaal Armourer's Infuser",
    "Foci": "Vaal Armourer's Infuser",
    "Wands": "Vaal Arcanist's Infuser",
    "Staves": "Vaal Arcanist's Infuser",
    "Sceptres": "Vaal Arcanist's Infuser",
    "Amulets": "Vaal Catalysing Infuser",
    "Rings": "Vaal Catalysing Infuser",
}

#: Exact PoE2 1.0 Enchantment -> Orb of Sacrifice Upgrade pairs (`data/poe2db_1.0/*_Orb_of_Sacrifice.txt`
#: & `special_currencies_1.0.json` Corrupted Upgrade Mods /190).
SACRIFICE_UPGRADE_PAIRS: dict[str, dict[str, str]] = {
    "Amulets": {
        "Leech 2% of Physical Attack Damage as Mana": "Leech 6% of Physical Attack Damage as Mana",
        "Leech 3% of Physical Attack Damage as Life": "Leech 9% of Physical Attack Damage as Life",
        "+1 to Level of all Skills": "+2 to Level of all Skills",
        "+1% to all Maximum Elemental Resistances": "+2% to all Maximum Elemental Resistances",
        "+(5—10)% to all Elemental Resistances": "+(15—35)% to all Elemental Resistances",
        "(10—15)% increased Rarity of Items found": "(25—35)% increased Rarity of Items found",
        "+(10—15) to Strength": "+(35—50) to Strength",
        "+(10—15) to Dexterity": "+(35—50) to Dexterity",
        "+(10—15) to Intelligence": "+(35—50) to Intelligence",
    },
    "Rings": {
        "(4—6)% increased Skill Speed": "(8—16)% increased Skill Speed",
        "(15—20)% increased Critical Damage Bonus": "(30—50)% increased Critical Damage Bonus",
        "(20—30)% increased Damage": "(40—60)% increased Damage",
        "+(5—10)% to all Elemental Resistances": "+(15—35)% to all Elemental Resistances",
        "+(13—19)% to Chaos Resistance": "+(31—47)% to Chaos Resistance",
        "+(20—25) to maximum Mana": "+(80—100) to maximum Mana",
        "(15—25)% increased Life Regeneration rate": "(35—50)% increased Life Regeneration rate",
        "(20—30)% increased Mana Regeneration Rate": "(35—50)% increased Mana Regeneration Rate",
        "+(10—15) to Strength": "+(35—50) to Strength",
        "+(10—15) to Dexterity": "+(35—50) to Dexterity",
        "+(10—15) to Intelligence": "+(35—50) to Intelligence",
    },
    "Belts": {
        "+(30—40) to maximum Life": "+(120—160) to maximum Life",
        "+1 to Maximum Endurance Charges": "+2 to Maximum Endurance Charges",
        "+(1—3)% to Maximum Fire Resistance": "+(4—5)% to Maximum Fire Resistance",
        "(15—25)% increased Armour": "(40—60)% increased Armour",
        "(15—25)% increased Evasion Rating": "(40—60)% increased Evasion Rating",
        "(15—25)% increased maximum Energy Shield": "(40—60)% increased maximum Energy Shield",
        "+(20—25)% to Fire Resistance": "+(50—75)% to Fire Resistance",
        "+(20—25)% to Cold Resistance": "+(50—75)% to Cold Resistance",
        "+(20—25)% to Lightning Resistance": "+(50—75)% to Lightning Resistance",
    },
    "Body Armours": {
        "+1% to all Maximum Elemental Resistances": "+2% to all Maximum Elemental Resistances",
        "(3—5)% additional Physical Damage Reduction": "(6—9)% additional Physical Damage Reduction",
        "+(13—19)% to Chaos Resistance": "+(31—47)% to Chaos Resistance",
        "+(30—40) to maximum Life": "+(120—160) to maximum Life",
        "(10—20)% of Damage taken Recouped as Life": "(25—35)% of Damage taken Recouped as Life",
        "(10—20)% of Damage taken Recouped as Mana": "(25—35)% of Damage taken Recouped as Mana",
    },
    "Helmets": {
        "+(20—30) to Spirit": "+(40—50) to Spirit",
        "+1 to Maximum Power Charges": "+2 to Maximum Power Charges",
        "+(1—3)% to Maximum Cold Resistance": "+(4—5)% to Maximum Cold Resistance",
        "+(50—100) to Accuracy Rating": "+(150—300) to Accuracy Rating",
        "(15—25)% increased Life Regeneration rate": "(35—50)% increased Life Regeneration rate",
        "(20—30)% increased Mana Regeneration Rate": "(35—50)% increased Mana Regeneration Rate",
        "+1 to Level of all Minion Skills": "+2 to Level of all Minion Skills",
    },
    "Gloves": {
        "+1 to Level of all Melee Skills": "+2 to Level of all Melee Skills",
        "+1 to Maximum Frenzy Charges": "+2 to Maximum Frenzy Charges",
        "Damage Penetrates (10—15)% Fire Resistance": "Damage Penetrates (25—40)% Fire Resistance",
        "Damage Penetrates (10—15)% Cold Resistance": "Damage Penetrates (25—40)% Cold Resistance",
        "Damage Penetrates (10—15)% Lightning Resistance": "Damage Penetrates (25—40)% Lightning Resistance",
        "Break (10—15)% increased Armour": "Break (25—40)% increased Armour",
    },
    "Boots": {
        "(3—5)% increased Movement Speed": "(10—15)% increased Movement Speed",
        "+(1—3)% to Maximum Lightning Resistance": "+(4—5)% to Maximum Lightning Resistance",
        "+(20—25)% to Fire Resistance": "+(50—75)% to Fire Resistance",
        "+(20—25)% to Cold Resistance": "+(50—75)% to Cold Resistance",
        "+(20—25)% to Lightning Resistance": "+(50—75)% to Lightning Resistance",
    },
    "Daggers": {
        "(15—25)% increased Physical Damage": "(40—60)% increased Physical Damage",
        "(6—8)% increased Attack Speed": "(12—16)% increased Attack Speed",
        "+(5—10)% to Critical Damage Bonus": "+(15—25)% to Critical Damage Bonus",
        "Grants 1 Rage on Hit": "Grants (4—6) Rage on Hit",
        "(20—30)% increased Elemental Damage with Attacks": "(60—90)% increased Elemental Damage with Attacks",
        "Adds (8—12) to (13—19) Cold Damage": "Adds (28—42) to (53—69) Cold Damage",
        "Adds (9—14) to (15—22) Fire Damage": "Adds (30—44) to (55—72) Fire Damage",
        "Adds (1—2) to (29—43) Lightning Damage": "Adds (1—2) to (79—103) Lightning Damage",
        "Adds (7—11) to (12—18) Chaos damage": "Adds (27—31) to (42—48) Chaos damage",
    },
    "One Hand Swords": {
        "(15—25)% increased Physical Damage": "(40—60)% increased Physical Damage",
        "(6—8)% increased Attack Speed": "(12—16)% increased Attack Speed",
        "+(5—10)% to Critical Damage Bonus": "+(15—25)% to Critical Damage Bonus",
        "Grants 1 Rage on Hit": "Grants (4—6) Rage on Hit",
        "(20—30)% increased Elemental Damage with Attacks": "(60—90)% increased Elemental Damage with Attacks",
        "Adds (8—12) to (13—19) Cold Damage": "Adds (28—42) to (53—69) Cold Damage",
        "Adds (9—14) to (15—22) Fire Damage": "Adds (30—44) to (55—72) Fire Damage",
        "Adds (1—2) to (29—43) Lightning Damage": "Adds (1—2) to (79—103) Lightning Damage",
        "Adds (7—11) to (12—18) Chaos damage": "Adds (27—31) to (42—48) Chaos damage",
    },
    "Two Hand Swords": {
        "(15—25)% increased Physical Damage": "(40—60)% increased Physical Damage",
        "(6—8)% increased Attack Speed": "(12—16)% increased Attack Speed",
        "+(5—10)% to Critical Damage Bonus": "+(15—25)% to Critical Damage Bonus",
        "Grants 1 Rage on Hit": "Grants (4—6) Rage on Hit",
        "(40—50)% increased Elemental Damage with Attacks": "(120—150)% increased Elemental Damage with Attacks",
        "Adds (11—17) to (18—26) Cold Damage": "Adds (51—57) to (88—96) Cold Damage",
        "Adds (13—20) to (21—31) Fire Damage": "Adds (73—80) to (91—101) Fire Damage",
        "Adds (1—3) to (41—61) Lightning Damage": "Adds (1—3) to (131—141) Lightning Damage",
        "Adds (10—16) to (17—25) Chaos damage": "Adds (40—46) to (67—75) Chaos damage",
    },
}

_FORBIDDEN_EVIDENCE_KEYS: frozenset[str] = frozenset(
    {
        "account",
        "account_name",
        "seller",
        "seller_id",
        "character",
        "lastcharactername",
        "whisper",
        "whisper_token",
        "token",
        "stash",
        "listing_id",
        "id",
    }
)

_FABRICATED_LOSS_MARKERS: tuple[str, ...] = (
    "random explicit",
    "removed by",
    "placeholder",
    "unknown mod",
    "tbd",
)


# ===========================================================================
# 2. Core Data Structures
# ===========================================================================


@dataclass(frozen=True)
class ItemSpecialState:
    """Observed special-currency modification state on a `LiteralItem`."""

    is_corrupted: bool
    is_sanctified: bool
    is_cultivated: bool
    is_sacrificed: bool
    has_extra_vaal_socket: bool
    corrupted_enchants: tuple[str, ...]


@dataclass(frozen=True)
class SpecialCurrencyRule:
    """Datamined PoE2 1.0 rule specification for one special crafting/corruption currency."""

    currency_name: str
    mechanism: MechanismKind
    allowed_rarities: tuple[str, ...]
    requires_corrupted: bool
    marks_corrupted: bool
    marks_sanctified: bool
    allowed_item_classes: tuple[str, ...]
    requires_vaal_unique: bool
    requires_existing_corrupted_enchant: bool
    removes_random_explicit: bool
    replaces_explicits_max: int
    quality_cap: int | None
    mutually_exclusive_with: tuple[MechanismKind, ...]
    summary: str
    source_ref: str


@dataclass(frozen=True)
class VaalCultivationSpec:
    """Exact PoE2 1.0 cultivation eligibility and replaceable/protected mod specification for one Vaal Unique."""

    unique_name: str
    slug: str
    base_name: str
    item_class: str
    base_explicits: tuple[str, ...]
    replaceable_explicits: tuple[str, ...]
    protected_explicits: tuple[str, ...]
    cultivated_mod_pool: tuple[str, ...]
    max_replacements: int = 2
    version_1_0_notes: str = ""
    source_file: str = ""


@dataclass(frozen=True)
class MarketPriceEvidence:
    """Dated, source-attributed market pricing (or explicit indicative/unpriced disclosure) for an actual outcome."""

    status: PriceStatus
    price_div: float | None  # Exact median of full_prices_div
    price_low_div: float | None  # Alias of price_p25_div (25th percentile quartile)
    price_high_div: float | None  # Alias of price_p75_div (75th percentile quartile)
    base_item_price_div: float | None
    incremental_price_div: float | None
    listing_count: int
    source: str
    league: str
    snapshot_date: str
    confidence: PriceConfidence
    outcome_probability: float | None = None
    expected_craft_cost_floor_div: float | None = None
    break_even_note: str = ""
    price_min_div: float | None = None
    price_p25_div: float | None = None
    price_p75_div: float | None = None
    price_max_div: float | None = None
    full_prices_div: tuple[float, ...] = ()
    verified_sample_size: int = 0
    query_filters: Mapping[str, object] = field(default_factory=dict)
    roll_matching_scope: str = ""

    @property
    def is_verified_priced(self) -> bool:
        return (
            self.status == "priced_verified"
            and self.price_div is not None
            and math.isfinite(self.price_div)
            and self.price_div >= 0.0
            and self.confidence in ("high", "medium")
            and len(self.full_prices_div) >= MIN_VERIFIED_SAMPLE_SIZE
            and self.verified_sample_size >= MIN_VERIFIED_SAMPLE_SIZE
            and self.listing_count >= MIN_VERIFIED_SAMPLE_SIZE
            and bool(self.query_filters)
        )

    @property
    def is_indicative_low_sample(self) -> bool:
        return self.status == "indicative_low_sample" and self.price_div is not None


@dataclass(frozen=True)
class VariantSupportAudit:
    """Reports whether a combat simulator supports every retained, removed, and gained effect of a variant."""

    variant_id: str
    is_fully_supported: bool
    required_effects: tuple[str, ...]
    supported_effects: tuple[str, ...]
    unsupported_effects: tuple[str, ...]
    retained_effects: tuple[str, ...] = ()
    removed_effects: tuple[str, ...] = ()
    gained_effects: tuple[str, ...] = ()
    audited_from_finalized_item: bool = False


@dataclass(frozen=True)
class SpecialVariantCandidate:
    """Concrete, validated special-currency item variant ready for optimizer competition."""

    variant_id: str
    display_name: str
    archetypes: tuple[BuildArchetype, ...]
    slot: str
    item_name: str
    base_name: str
    item_class: str
    rarity: Literal["Unique", "Rare"]
    mechanism: MechanismKind
    currency_used: tuple[str, ...]
    min_tier: Literal["early", "mid", "late", "chase"]
    added_lines: tuple[str, ...]
    lost_lines: tuple[str, ...] = ()
    kept_lines: tuple[str, ...] = ()
    predecessor_enchant: str | None = None
    stat_deltas: Mapping[str, float] = field(default_factory=dict)
    required_sim_effects: tuple[str, ...] = ()
    quality_override: int | None = None
    extra_sockets: int = 0
    is_corrupted: bool = True
    is_sanctified: bool = False
    pricing: MarketPriceEvidence = field(
        default_factory=lambda: MarketPriceEvidence(
            status="unpriced_what_if",
            price_div=None,
            price_low_div=None,
            price_high_div=None,
            base_item_price_div=None,
            incremental_price_div=None,
            listing_count=0,
            source="unavailable",
            league="Conquerors of Wraeclast",
            snapshot_date="2026-12-16",
            confidence="none",
        )
    )
    source_evidence: str = ""
    notes: str = ""


@dataclass(frozen=True)
class BreakEvenReport:
    """Deterministic affordability and break-even valuation report for one special variant."""

    variant_id: str
    composite_gain_pct: float
    max_justified_price_div: float
    stage_budget_div: float
    verified_price_div: float | None
    is_verified_affordable_win: bool
    verdict: Literal[
        "verified_affordable_win",
        "verified_overpriced",
        "indicative_low_sample_promising",
        "indicative_low_sample_weak",
        "unpriced_what_if_promising",
        "unpriced_what_if_weak",
    ]
    explanation: str
    indicative_price_div: float | None = None
    absolute_purchase_cap_div: float = 0.0
    marginal_break_even_div: float = 0.0
    baseline_credit_div: float = 0.0
    effective_net_cost_div: float | None = None
    passes_absolute_cap: bool = False
    passes_marginal_break_even: bool = False


# ===========================================================================
# 3. Datamine & Market Snapshot Loaders (Priority-1 PoE2DB 1.0)
# ===========================================================================


@functools.lru_cache(maxsize=2)
def load_special_currencies_datamine(path: Path = SPECIAL_CURRENCIES_JSON) -> dict:
    """Load the cached live PoE2DB 1.0 special-currency & Vaal cultivation datamine JSON."""
    return json.loads(Path(path).read_text(encoding="utf-8"))


@functools.lru_cache(maxsize=2)
def load_market_snapshot(path: Path = MARKET_SNAPSHOT_JSON) -> dict:
    """Load the dated public market snapshot JSON (or empty structure if absent)."""
    p = Path(path)
    if not p.exists():
        return {"league": "Conquerors of Wraeclast", "snapshot_date": "2026-12-16", "base_uniques": {}, "variants": {}}
    return json.loads(p.read_text(encoding="utf-8"))


@functools.lru_cache(maxsize=1)
def get_currency_prices_div() -> dict[str, float]:
    """Return dated `poe.ninja/poe2` currency prices in Divines (`Conquerors of Wraeclast`)."""
    raw = load_special_currencies_datamine()
    return {str(k): float(v) for k, v in raw.get("currency_prices_div", {}).items()}


@functools.lru_cache(maxsize=1)
def get_vaal_cultivation_specs() -> dict[str, VaalCultivationSpec]:
    """Return all 48 PoE2 1.0 Vaal Cultivation Orb eligible uniques keyed by canonical unique name."""
    raw = load_special_currencies_datamine()
    out: dict[str, VaalCultivationSpec] = {}
    for entry in raw.get("vaal_cultivation_uniques", []):
        name = str(entry["name"])
        slug = str(entry["slug"])
        out[name] = VaalCultivationSpec(
            unique_name=name,
            slug=slug,
            base_name=str(entry.get("base_name", "")),
            item_class=str(entry.get("item_class", "")),
            base_explicits=tuple(entry.get("explicits", ())),
            replaceable_explicits=tuple(entry.get("replaceable_explicits", ())),
            protected_explicits=tuple(entry.get("protected_explicits", ())),
            cultivated_mod_pool=tuple(entry.get("cultivated_mod_pool", ())),
            max_replacements=1 if len(entry.get("explicits", ())) == 1 else 2,
            version_1_0_notes=str(entry.get("version_1_0_notes", "")),
            source_file=f"data/poe2db_1.0/{slug}.txt",
        )
    return out


#: Exact 48 eligible PoE2 1.0 Vaal Uniques from `https://poe2db.tw/us/Vaal_Cultivation_Orb` (`Cultivated Uniques /48`).
CULTIVATION_ELIGIBLE_UNIQUES: frozenset[str] = frozenset(get_vaal_cultivation_specs().keys())

#: All 216 PoE2 1.0 Cultivated Mod templates from `https://poe2db.tw/us/Vaal_Cultivation_Orb` (`Cultivated Mods /216`).
CULTIVATED_ALL_MODS_216: tuple[str, ...] = tuple(
    load_special_currencies_datamine().get("vaal_cultivation_all_mods_216", ())
)

CURRENCY_MARKET_SNAPSHOT_DATE: str = str(load_special_currencies_datamine().get("snapshot_date", "2026-12-16"))
CURRENCY_MARKET_LEAGUE: str = str(load_special_currencies_datamine().get("market_league", "Conquerors of Wraeclast"))

#: Authoritative PoE2 1.0 Special Currency Rules (`data/poe2db_1.0/*`).
SPECIAL_CURRENCY_RULES: dict[str, SpecialCurrencyRule] = {
    "Vaal Orb": SpecialCurrencyRule(
        currency_name="Vaal Orb",
        mechanism="ordinary_vaal_enchant",
        allowed_rarities=("Unique", "Rare", "Magic", "Normal"),
        requires_corrupted=False,
        marks_corrupted=True,
        marks_sanctified=False,
        allowed_item_classes=tuple(
            sorted(SOCKETABLE_ITEM_CLASSES | {"Amulets", "Rings", "Belts", "Jewels", "Quivers"})
        ),
        requires_vaal_unique=False,
        requires_existing_corrupted_enchant=False,
        removes_random_explicit=False,
        replaces_explicits_max=0,
        quality_cap=None,
        mutually_exclusive_with=("ordinary_vaal_socket", "sanctification"),
        summary="Modifies an uncorrupted item unpredictably and Corrupts it (adds Corrupted Enchantment OR +1 Socket OR rerolls/no change; Omen of Corruption removes no-change).",
        source_ref="data/poe2db_1.0/Vaal_Orb.txt",
    ),
    "Vaal Cultivation Orb": SpecialCurrencyRule(
        currency_name="Vaal Cultivation Orb",
        mechanism="vaal_cultivation",
        allowed_rarities=("Unique",),
        requires_corrupted=True,
        marks_corrupted=True,
        marks_sanctified=False,
        allowed_item_classes=tuple(
            sorted(SOCKETABLE_ITEM_CLASSES | {"Amulets", "Rings", "Belts", "Jewels", "Quivers"})
        ),
        requires_vaal_unique=True,
        requires_existing_corrupted_enchant=False,
        removes_random_explicit=False,
        replaces_explicits_max=2,
        quality_cap=None,
        mutually_exclusive_with=("orb_of_sacrifice", "sanctification"),
        summary="Replaces up to 2 replaceable explicit modifiers on an already-Corrupted Vaal Unique (exact 48-unique allowlist) with item-specific cultivated modifiers; destroys non-Vaal uniques into a random Corrupted Unique of the same class.",
        source_ref="data/poe2db_1.0/Vaal_Cultivation_Orb.txt",
    ),
    "Yaomac's Orb of Sacrifice": SpecialCurrencyRule(
        currency_name="Yaomac's Orb of Sacrifice",
        mechanism="orb_of_sacrifice",
        allowed_rarities=("Rare",),
        requires_corrupted=True,
        marks_corrupted=True,
        marks_sanctified=False,
        allowed_item_classes=tuple(sorted(im.WEAPON_CLASSES | {"Quivers"})),
        requires_vaal_unique=False,
        requires_existing_corrupted_enchant=True,
        removes_random_explicit=True,
        replaces_explicits_max=0,
        quality_cap=None,
        mutually_exclusive_with=("vaal_cultivation", "sanctification"),
        summary="Upgrades an existing Corruption Enchantment on a Corrupted Rare Weapon or Quiver and removes 1 random explicit modifier.",
        source_ref="data/poe2db_1.0/Yaomacs_Orb_of_Sacrifice.txt",
    ),
    "Kopec's Orb of Sacrifice": SpecialCurrencyRule(
        currency_name="Kopec's Orb of Sacrifice",
        mechanism="orb_of_sacrifice",
        allowed_rarities=("Rare",),
        requires_corrupted=True,
        marks_corrupted=True,
        marks_sanctified=False,
        allowed_item_classes=tuple(sorted(im.ARMOUR_CLASSES)),
        requires_vaal_unique=False,
        requires_existing_corrupted_enchant=True,
        removes_random_explicit=True,
        replaces_explicits_max=0,
        quality_cap=None,
        mutually_exclusive_with=("vaal_cultivation", "sanctification"),
        summary="Upgrades an existing Corruption Enchantment on a Corrupted Rare Armour and removes 1 random explicit modifier.",
        source_ref="data/poe2db_1.0/Kopecs_Orb_of_Sacrifice.txt",
    ),
    "Kamasa's Orb of Sacrifice": SpecialCurrencyRule(
        currency_name="Kamasa's Orb of Sacrifice",
        mechanism="orb_of_sacrifice",
        allowed_rarities=("Rare",),
        requires_corrupted=True,
        marks_corrupted=True,
        marks_sanctified=False,
        allowed_item_classes=("Amulets", "Rings", "Belts"),
        requires_vaal_unique=False,
        requires_existing_corrupted_enchant=True,
        removes_random_explicit=True,
        replaces_explicits_max=0,
        quality_cap=None,
        mutually_exclusive_with=("vaal_cultivation", "sanctification"),
        summary="Upgrades an existing Corruption Enchantment on a Corrupted Rare Amulet, Ring, or Belt and removes 1 random explicit modifier.",
        source_ref="data/poe2db_1.0/Kamasas_Orb_of_Sacrifice.txt",
    ),
    "Yugul's Orb of Sacrifice": SpecialCurrencyRule(
        currency_name="Yugul's Orb of Sacrifice",
        mechanism="orb_of_sacrifice",
        allowed_rarities=("Rare",),
        requires_corrupted=True,
        marks_corrupted=True,
        marks_sanctified=False,
        allowed_item_classes=("Jewels",),
        requires_vaal_unique=False,
        requires_existing_corrupted_enchant=True,
        removes_random_explicit=True,
        replaces_explicits_max=0,
        quality_cap=None,
        mutually_exclusive_with=("vaal_cultivation", "sanctification"),
        summary="Upgrades an existing Corruption Enchantment on a Corrupted Rare Jewel and removes 1 random explicit modifier.",
        source_ref="data/poe2db_1.0/Yuguls_Orb_of_Sacrifice.txt",
    ),
    "Vaal Blacksmith's Infuser": SpecialCurrencyRule(
        currency_name="Vaal Blacksmith's Infuser",
        mechanism="vaal_quality_infuser",
        allowed_rarities=("Unique", "Rare", "Magic", "Normal"),
        requires_corrupted=False,
        marks_corrupted=False,
        marks_sanctified=False,
        allowed_item_classes=tuple(sorted(k for k, v in QUALITY_INFUSER_BY_ITEM_CLASS.items() if "Blacksmith" in v)),
        requires_vaal_unique=False,
        requires_existing_corrupted_enchant=False,
        removes_random_explicit=False,
        replaces_explicits_max=0,
        quality_cap=30,
        mutually_exclusive_with=("sanctification",),
        summary="Improves a 20% quality Martial Weapon above maximum quality by up to +10% (to 30%) with a chance of Corrupting it.",
        source_ref="data/poe2db_1.0/Vaal_Blacksmiths_Infuser.txt",
    ),
    "Vaal Armourer's Infuser": SpecialCurrencyRule(
        currency_name="Vaal Armourer's Infuser",
        mechanism="vaal_quality_infuser",
        allowed_rarities=("Unique", "Rare", "Magic", "Normal"),
        requires_corrupted=False,
        marks_corrupted=False,
        marks_sanctified=False,
        allowed_item_classes=tuple(sorted(im.ARMOUR_CLASSES)),
        requires_vaal_unique=False,
        requires_existing_corrupted_enchant=False,
        removes_random_explicit=False,
        replaces_explicits_max=0,
        quality_cap=30,
        mutually_exclusive_with=("sanctification",),
        summary="Improves a 20% quality Armour above maximum quality by up to +10% (to 30%) with a chance of Corrupting it.",
        source_ref="data/poe2db_1.0/Vaal_Armourers_Infuser.txt",
    ),
    "Vaal Arcanist's Infuser": SpecialCurrencyRule(
        currency_name="Vaal Arcanist's Infuser",
        mechanism="vaal_quality_infuser",
        allowed_rarities=("Unique", "Rare", "Magic", "Normal"),
        requires_corrupted=False,
        marks_corrupted=False,
        marks_sanctified=False,
        allowed_item_classes=tuple(sorted(k for k, v in QUALITY_INFUSER_BY_ITEM_CLASS.items() if "Arcanist" in v)),
        requires_vaal_unique=False,
        requires_existing_corrupted_enchant=False,
        removes_random_explicit=False,
        replaces_explicits_max=0,
        quality_cap=30,
        mutually_exclusive_with=("sanctification",),
        summary="Improves a 20% quality Wand, Staff, or Sceptre above maximum quality by up to +10% (to 30%) with a chance of Corrupting it.",
        source_ref="data/poe2db_1.0/Vaal_Arcanists_Infuser.txt",
    ),
    "Vaal Catalysing Infuser": SpecialCurrencyRule(
        currency_name="Vaal Catalysing Infuser",
        mechanism="vaal_quality_infuser",
        allowed_rarities=("Unique", "Rare", "Magic", "Normal"),
        requires_corrupted=False,
        marks_corrupted=False,
        marks_sanctified=False,
        allowed_item_classes=("Amulets", "Rings"),
        requires_vaal_unique=False,
        requires_existing_corrupted_enchant=False,
        removes_random_explicit=False,
        replaces_explicits_max=0,
        quality_cap=30,
        mutually_exclusive_with=("sanctification",),
        summary="Improves a 20% Catalyst-quality Ring or Amulet above maximum quality by up to +10% (to 30%) with a chance of Corrupting it.",
        source_ref="data/poe2db_1.0/Vaal_Catalysing_Infuser.txt",
    ),
    "Omen of Sanctification": SpecialCurrencyRule(
        currency_name="Omen of Sanctification",
        mechanism="sanctification",
        allowed_rarities=("Rare",),
        requires_corrupted=False,
        marks_corrupted=False,
        marks_sanctified=True,
        allowed_item_classes=tuple(
            sorted(SOCKETABLE_ITEM_CLASSES | {"Amulets", "Rings", "Belts", "Jewels", "Quivers"})
        ),
        requires_vaal_unique=False,
        requires_existing_corrupted_enchant=False,
        removes_random_explicit=False,
        replaces_explicits_max=0,
        quality_cap=None,
        mutually_exclusive_with=(
            "ordinary_vaal_enchant",
            "ordinary_vaal_socket",
            "vaal_cultivation",
            "orb_of_sacrifice",
            "architect_double_corrupt",
        ),
        summary="Next Divine Orb on an uncorrupted Rare item Sanctifies it, multiplying each modifier roll by 78%–122% and locking further modification.",
        source_ref="data/poe2db_1.0/Omen_of_Sanctification.txt; data/poe2db_1.0/Sanctified_Items.txt",
    ),
    "Architect's Orb": SpecialCurrencyRule(
        currency_name="Architect's Orb",
        mechanism="architect_double_corrupt",
        allowed_rarities=("Unique", "Rare", "Magic", "Normal"),
        requires_corrupted=True,
        marks_corrupted=True,
        marks_sanctified=False,
        allowed_item_classes=tuple(
            sorted(SOCKETABLE_ITEM_CLASSES | {"Amulets", "Rings", "Belts", "Jewels", "Quivers"})
        ),
        requires_vaal_unique=False,
        requires_existing_corrupted_enchant=False,
        removes_random_explicit=False,
        replaces_explicits_max=0,
        quality_cap=None,
        mutually_exclusive_with=("sanctification",),
        summary="Modifies an already-Corrupted Equipment or Jewel item unpredictably or destroys it (only path to combining corrupted enchant + extra socket).",
        source_ref="data/poe2db_1.0/Architects_Orb.txt",
    ),
}


# ===========================================================================
# 4. Template Matching, State Inspection & Roll/Tier Legality Helpers
# ===========================================================================

_RANGE_RE = re.compile(r"\(([+-]?\d+(?:\.\d+)?)[—–-]([+-]?\d+(?:\.\d+)?)\)")


def _norm_ws(s: str) -> str:
    return re.sub(r"\s+", " ", s.strip()).replace("+ (", "+(").replace(" ,", ",")


def _template_to_regex_and_ranges(template: str) -> tuple[re.Pattern[str], list[tuple[float, float]]]:
    """Convert a PoE2DB range template like `+(10—15) to Strength` into a matcher & numeric bounds."""
    tmpl = _norm_ws(template)
    ranges: list[tuple[float, float]] = []
    parts: list[str] = []
    pos = 0
    for m in _RANGE_RE.finditer(tmpl):
        parts.append(re.escape(tmpl[pos : m.start()]))
        lo, hi = float(m.group(1)), float(m.group(2))
        ranges.append((min(lo, hi), max(lo, hi)))
        parts.append(r"([+-]?\d+(?:\.\d+)?)")
        pos = m.end()
    parts.append(re.escape(tmpl[pos:]))
    pat = re.compile("^" + "".join(parts) + "$", re.IGNORECASE)
    return pat, ranges


_INVERTIBLE_WORD_RE = re.compile(r"\b(reduced|slower)\b", re.IGNORECASE)


def match_mod_line_to_templates(
    rendered_line: str,
    templates: Sequence[str],
    *,
    tier: str | None = None,
    item_name: str = "Item",
) -> tuple[str | None, list[str]]:
    """Match a concrete mod line against a list of PoE2DB templates and validate numeric rolls & `roll_policy`."""
    line = _norm_ws(rendered_line)
    line_low = line.lower()
    for tmpl in templates:
        tmpl_norm = _norm_ws(tmpl)
        pat, ranges = _template_to_regex_and_ranges(tmpl_norm)
        m = pat.match(line)
        inverted_indices: set[int] = set()

        if m is None and ("increased" in line_low or "faster" in line_low):
            range_matches = list(_RANGE_RE.finditer(tmpl_norm))
            flippable: list[tuple[int, int, str, int]] = []
            for wm in _INVERTIBLE_WORD_RE.finditer(tmpl_norm):
                w_low = wm.group(1).lower()
                repl = "increased" if w_low == "reduced" else "faster"
                if repl not in line_low:
                    continue
                # Associate each reduced/slower token with its nearest preceding range (else nearest following).
                r_idx: int | None = None
                for ri, rm in enumerate(range_matches):
                    if rm.end() <= wm.start():
                        r_idx = ri
                    elif r_idx is None:
                        r_idx = ri
                        break
                if r_idx is not None and ranges[r_idx][0] < 0.0 < ranges[r_idx][1]:
                    flippable.append((wm.start(), wm.end(), repl, r_idx))
            if flippable and len(flippable) <= 4:
                for k in range(1, len(flippable) + 1):
                    for combo in itertools.combinations(flippable, k):
                        parts_alt: list[str] = []
                        cursor = 0
                        for st, en, repl, _ in combo:
                            parts_alt.append(tmpl_norm[cursor:st])
                            parts_alt.append(repl)
                            cursor = en
                        parts_alt.append(tmpl_norm[cursor:])
                        alt_tmpl = "".join(parts_alt)
                        pat2, ranges2 = _template_to_regex_and_ranges(alt_tmpl)
                        m2 = pat2.match(line)
                        if m2 is not None:
                            m = m2
                            ranges = ranges2
                            inverted_indices = {r_idx for _, _, _, r_idx in combo}
                            break
                    if m is not None:
                        break

        if m is None:
            continue

        errs: list[str] = []
        rolls: list[rp.UniqueRoll] = []
        for idx, (lo, hi) in enumerate(ranges):
            raw_v = float(m.group(idx + 1))
            if idx in inverted_indices:
                check_v = -raw_v
                higher_better = False
            else:
                check_v = raw_v
                low_tmpl = tmpl_norm.lower()
                higher_better = not (
                    (lo >= 0.0 and ("lose " in low_tmpl or " less " in low_tmpl))
                    or (lo < 0.0 < hi and ("reduced" in low_tmpl or "slower" in low_tmpl))
                )
            if not (lo - 1e-9 <= check_v <= hi + 1e-9):
                errs.append(f"{item_name}: value {raw_v:g} in {line!r} outside PoE2DB range [{lo:g}, {hi:g}]")
            else:
                rolls.append(rp.UniqueRoll(f"roll_{idx}", check_v, lo, hi, higher_is_better=higher_better))

        if tier is not None and rolls and not errs:
            errs.extend(rp.validate_unique_rolls(item_name, rolls, tier))
        return tmpl, errs

    return None, [f"{item_name}: line {line!r} is not in the legal PoE2 1.0 mod pool"]


_ATTR_TYPED_ARMOUR_PREFIX: dict[str, str] = {
    "Body Armours": "BodyArmours",
    "Helmets": "Helmets",
    "Gloves": "Gloves",
    "Boots": "Boots",
}


def get_ordinary_enchant_templates_for_class(
    item_class: str,
    *,
    base_name: str | None = None,
    attr_tag: str | None = None,
) -> list[str]:
    """Return all PoE2 1.0 ordinary Vaal Orb Corrupted Enchantment templates legal for `(item_class, base_name/attr_tag)`.

    For attribute-typed armour classes (`Body Armours`, `Helmets`, `Gloves`, `Boots`), strictly follows the actual
    base's GGPK attribute defence tag (`STR`, `DEX`, `INT`, `STR_DEX`, `STR_INT`, `DEX_INT`, `STR_DEX_INT`) from
    `PathOfBuilding-PoE2` `Data/ModCorrupted.lua` and `data/poe2db_1.0/special_currencies_1.0.json`.
    Fails closed (returns `[]`) when the armour base/attribute type is missing, unknown, or ambiguous.
    """
    raw = load_special_currencies_datamine().get("ordinary_vaal_corrupted_enchants", {})
    if item_class in _ATTR_TYPED_ARMOUR_PREFIX:
        tag: str | None = None
        if attr_tag is not None:
            tag = attr_tag.strip().upper().replace("-", "_")
        elif base_name is not None:
            base = im.BASES.get(base_name)
            if base is None or base.item_class != item_class:
                return []
            derived = im._armour_defence_tag(base)
            if not derived:
                return []
            tag = derived.upper()
        if not tag:
            # Fail closed on attribute-type ambiguity for armour slots
            return []
        pool_key = f"{_ATTR_TYPED_ARMOUR_PREFIX[item_class]}_{tag}"
        entries = raw.get(pool_key)
        if not entries:
            return []
        return [str(entry["text"]) for entry in entries]

    key_map: dict[str, tuple[str, ...]] = {
        "Amulets": ("Amulets",),
        "Rings": ("Rings",),
        "Belts": ("Belts",),
        "Shields": ("Shields",),
        "Daggers": ("Daggers",),
        "One Hand Swords": ("OneHandSwords",),
        "Two Hand Swords": ("TwoHandSwords",),
        "Jewels": ("Jewels",),
    }
    seen: list[str] = []
    for k in key_map.get(item_class, ()):
        for entry in raw.get(k, ()):
            t = str(entry["text"])
            if t not in seen:
                seen.append(t)
    return seen


def inspect_item_special_state(item: im.LiteralItem) -> ItemSpecialState:
    """Inspect real Corrupted / Sanctified / Cultivated / Sacrificed / Enchanted state on a `LiteralItem`."""
    base = im.BASES[item.base_name]
    norm_lines = [_norm_ws(ln) for ln in item.unique_lines]
    low_lines = {ln.lower() for ln in norm_lines}
    notes = item.notes or ""

    is_sanctified = ("sanctified" in low_lines) or bool(re.search(r"\[SpecialVariant:[^]]*\|sanctification\]", notes))
    is_cultivated = ("cultivated vaal unique" in notes.lower()) or bool(
        re.search(r"\[SpecialVariant:[^]]*\|vaal_cultivation\]", notes)
    )
    is_sacrificed = bool(re.search(r"\[SpecialVariant:[^]]*\|orb_of_sacrifice\]", notes))
    has_extra_socket = bool(re.search(r"\[SpecialVariant:[^]]*\|ordinary_vaal_socket\]", notes)) or bool(
        re.search(r"\[SpecialVariant:[^]]*\|architect_double_corrupt\|extra_socket\]", notes)
    )
    # Note: Vaal Quality Infusers have a *chance* of corrupting, so uncorrupted outcomes carry `|vaal_quality_infuser|uncorrupted`
    # and do NOT set `"Corrupted"` in `unique_lines`.
    is_corrupted = (
        ("corrupted" in low_lines)
        or is_cultivated
        or is_sacrificed
        or has_extra_socket
        or bool(
            re.search(
                r"\[SpecialVariant:[^]]*\|(?:ordinary_vaal_enchant|architect_double_corrupt)(?:\|[^]]*)?\]",
                notes,
            )
        )
        or bool(re.search(r"\[SpecialVariant:[^]]*\|vaal_quality_infuser\|corrupted\]", notes))
    )

    # Identify corrupted enchant lines present in `unique_lines` (excluding native unique explicits)
    ord_pool = get_ordinary_enchant_templates_for_class(base.item_class, base_name=item.base_name)
    up_pool = list(SACRIFICE_UPGRADE_PAIRS.get(base.item_class, {}).values())
    all_enchant_pool = list(dict.fromkeys([*ord_pool, *up_pool]))

    native_unique_tmpls: tuple[str, ...] = ()
    if item.rarity == "Unique":
        spec = get_vaal_cultivation_specs().get(item.name)
        if spec is not None:
            native_unique_tmpls = (*spec.base_explicits, *spec.cultivated_mod_pool)
        else:
            native_unique_tmpls = NON_VAAL_UNIQUE_BASE_EXPLICITS.get(item.name, ())

    enchants: list[str] = []
    for ln in norm_lines:
        if ln.lower() in ("corrupted", "sanctified"):
            continue
        if item.rarity == "Unique" and native_unique_tmpls:
            nat_m, nat_errs = match_mod_line_to_templates(ln, native_unique_tmpls, item_name=item.name)
            if nat_m is not None and not nat_errs:
                continue
        if all_enchant_pool:
            em, _ = match_mod_line_to_templates(ln, all_enchant_pool, item_name=item.name)
            if em is not None:
                enchants.append(ln)

    return ItemSpecialState(
        is_corrupted=is_corrupted,
        is_sanctified=is_sanctified,
        is_cultivated=is_cultivated,
        is_sacrificed=is_sacrificed,
        has_extra_vaal_socket=has_extra_socket,
        corrupted_enchants=tuple(enchants),
    )


def mark_item_corrupted(item: im.LiteralItem) -> im.LiteralItem:
    """Return a non-destructive copy of an uncorrupted, unsanctified `LiteralItem` marked `Corrupted`."""
    state = inspect_item_special_state(item)
    if state.is_sanctified:
        raise ValueError(f"{item.name}: Sanctified items cannot be Corrupted.")
    if state.is_corrupted:
        raise ValueError(f"{item.name}: item is already Corrupted.")
    cloned = copy.deepcopy(item)
    cloned.unique_lines.append("Corrupted")
    return im.finalize_item(cloned, req_lv_override=item.req_lv if item.rarity == "Unique" else None)


# ===========================================================================
# 5. Deterministic Fail-Closed Legality Validators
# ===========================================================================


def validate_vaal_cultivation(
    unique_name: str,
    lost_explicits: Sequence[str],
    added_cultivated: Sequence[str],
    *,
    is_base_corrupted: bool = True,
    tier: str = "late",
) -> list[str]:
    """Validate a `Vaal Cultivation Orb` outcome against exact PoE2 1.0 datamine & 1.0.0 version history.

    Fails closed when a Vaal unique's replaceable-explicit table is absent from `special_currencies_1.0.json`
    or when any lost modifier is fabricated / protected in PoE2 1.0.
    """
    errors: list[str] = []
    specs = get_vaal_cultivation_specs()
    if unique_name not in specs:
        return [
            (
                f"{unique_name!r} is NOT one of the 48 eligible PoE2 1.0 Vaal Uniques; "
                "using a Vaal Cultivation Orb on it destroys/replaces it with a random Corrupted Unique of the same class."
            )
        ]
    spec = specs[unique_name]
    if not is_base_corrupted:
        errors.append(f"{unique_name}: Vaal Cultivation Orb requires the target Vaal Unique to already be Corrupted.")
    if not spec.cultivated_mod_pool:
        errors.append(f"{unique_name}: cultivated mod pool is empty in datamine; failing closed.")
        return errors
    if not spec.replaceable_explicits:
        errors.append(
            f"{unique_name}: replaceable explicit table is not yet datamined in {SPECIAL_CURRENCIES_JSON.name}; failing closed."
        )
        return errors
    if not (1 <= len(added_cultivated) <= spec.max_replacements):
        errors.append(
            f"{unique_name}: Vaal Cultivation Orb replaces 1..{spec.max_replacements} modifiers, got {len(added_cultivated)} added."
        )
    if len(lost_explicits) != len(added_cultivated):
        errors.append(
            f"{unique_name}: Vaal Cultivation Orb replaces modifiers 1-for-1 (lost={len(lost_explicits)} != added={len(added_cultivated)})."
        )

    seen_lost_tmpls: set[str] = set()
    for lost in lost_explicits:
        low_l = _norm_ws(lost).lower()
        if not low_l or any(mk in low_l for mk in _FABRICATED_LOSS_MARKERS):
            errors.append(f"{unique_name}: fabricated or placeholder lost modifier {lost!r} is forbidden.")
            continue
        if spec.protected_explicits:
            prot_match, _ = match_mod_line_to_templates(lost, spec.protected_explicits, item_name=unique_name)
            if prot_match is not None:
                errors.append(
                    f"{unique_name}: modifier {lost!r} is PROTECTED in PoE2 1.0 and cannot be removed by Vaal Cultivation Orb."
                )
                continue
        repl_match, _ = match_mod_line_to_templates(lost, spec.replaceable_explicits, item_name=unique_name)
        if repl_match is None:
            errors.append(
                f"{unique_name}: lost modifier {lost!r} is not in its replaceable explicit pool {list(spec.replaceable_explicits)}."
            )
        else:
            if repl_match in seen_lost_tmpls:
                errors.append(f"{unique_name}: duplicate lost modifier template {repl_match!r}.")
            seen_lost_tmpls.add(repl_match)

    seen_tmpls: set[str] = set()
    for added in added_cultivated:
        matched_tmpl, match_errs = match_mod_line_to_templates(
            added,
            spec.cultivated_mod_pool,
            tier=tier,
            item_name=f"Cultivated {unique_name}",
        )
        if matched_tmpl is None:
            errors.append(
                f"{unique_name}: cultivated modifier {added!r} is NOT in {unique_name}'s PoE2 1.0 cultivated pool."
            )
        else:
            if matched_tmpl in seen_tmpls:
                errors.append(f"{unique_name}: duplicate cultivated modifier template {matched_tmpl!r}.")
            seen_tmpls.add(matched_tmpl)
            errors.extend(match_errs)

    return errors


def validate_ordinary_corruption(
    item_class: str,
    enchant_line: str | None = None,
    *,
    base_name: str | None = None,
    attr_tag: str | None = None,
    extra_socket: bool = False,
    already_corrupted: bool = False,
    already_sanctified: bool = False,
    use_architect_orb: bool = False,
    tier: str = "late",
    item_name: str = "Item",
) -> list[str]:
    """Validate an ordinary `Vaal Orb` (or `Architect's Orb` double-corrupt) outcome; fails closed on unknown/ambiguous bases."""
    errors: list[str] = []
    if already_sanctified:
        errors.append(f"{item_name}: Sanctified items cannot be modified by Vaal Orb or Architect's Orb.")
    if already_corrupted and not use_architect_orb:
        errors.append(
            f"{item_name}: already Corrupted; requires Architect's Orb (with destruction risk) for a second corruption."
        )
    if enchant_line is not None and extra_socket and not use_architect_orb:
        errors.append(
            f"{item_name}: a single Vaal Orb cannot grant both a Corrupted Enchantment and +1 Augment Socket "
            "(mutually exclusive without Architect's Orb double-corruption)."
        )
    if enchant_line is None and not extra_socket:
        errors.append(f"{item_name}: ordinary corruption must specify an enchant_line or extra_socket=True.")
    if extra_socket and item_class not in SOCKETABLE_ITEM_CLASSES:
        errors.append(f"{item_name}: item class {item_class!r} cannot receive +1 Augment Socket.")
    if enchant_line is not None:
        pool = get_ordinary_enchant_templates_for_class(item_class, base_name=base_name, attr_tag=attr_tag)
        if not pool:
            errors.append(
                f"{item_name}: no unambiguous PoE2 1.0 Vaal Orb Corrupted Enchantment pool registered for "
                f"(item_class={item_class!r}, base_name={base_name!r}, attr_tag={attr_tag!r}); failing closed."
            )
        else:
            _, match_errs = match_mod_line_to_templates(enchant_line, pool, tier=tier, item_name=item_name)
            errors.extend(match_errs)
    return errors


def validate_orb_of_sacrifice_template(
    rarity: str,
    item_class: str,
    predecessor_enchant: str,
    upgraded_enchant: str,
    *,
    is_corrupted: bool = True,
    tier: str = "late",
    item_name: str = "Rare Item",
) -> list[str]:
    """Validate an unapplied `Orb of Sacrifice` catalog template (predecessor -> upgraded pair & roll legality).

    Distinct from `validate_orb_of_sacrifice`, which additionally requires a concrete non-fabricated removed
    explicit modifier from an actual applied rare item outcome.
    """
    errors: list[str] = []
    if rarity != "Rare":
        errors.append(f"{item_name}: Orbs of Sacrifice apply ONLY to Corrupted Rare items (got rarity={rarity!r}).")
    if not is_corrupted:
        errors.append(
            f"{item_name}: Orbs of Sacrifice require the Rare item to already be Corrupted with a Corruption Enchantment."
        )
    if item_class not in SACRIFICE_ORB_BY_ITEM_CLASS:
        errors.append(f"{item_name}: no Orb of Sacrifice applies to item class {item_class!r}; failing closed.")
    pairs = SACRIFICE_UPGRADE_PAIRS.get(item_class)
    if not pairs:
        errors.append(
            f"{item_name}: no datamined Sacrifice upgrade pair table registered for {item_class!r}; failing closed."
        )
        return errors
    norm_pred = _norm_ws(predecessor_enchant)
    base_tmpl: str | None = next((k for k in pairs if _norm_ws(k) == norm_pred), None)
    base_errs: list[str] = []
    if base_tmpl is None:
        base_tmpl, base_errs = match_mod_line_to_templates(predecessor_enchant, list(pairs.keys()), item_name=item_name)
    if base_tmpl is None:
        errors.append(
            f"{item_name}: base enchant {predecessor_enchant!r} has no registered Sacrifice upgrade for {item_class!r}."
        )
    else:
        errors.extend(base_errs)
        expected_up_tmpl = pairs[base_tmpl]
        _, up_errs = match_mod_line_to_templates(
            upgraded_enchant,
            [expected_up_tmpl],
            tier=tier,
            item_name=f"Sacrificed {item_name}",
        )
        errors.extend(up_errs)
    return errors


def validate_orb_of_sacrifice(
    rarity: str,
    item_class: str,
    base_enchant: str,
    upgraded_enchant: str,
    removed_explicit: str,
    *,
    is_corrupted: bool = True,
    remaining_explicit_count: int = 5,
    tier: str = "late",
    item_name: str = "Rare Item",
) -> list[str]:
    """Validate an APPLIED `Orb of Sacrifice` outcome with a concrete removed explicit modifier; fails closed."""
    errors = validate_orb_of_sacrifice_template(
        rarity,
        item_class,
        base_enchant,
        upgraded_enchant,
        is_corrupted=is_corrupted,
        tier=tier,
        item_name=item_name,
    )
    low_rm = _norm_ws(removed_explicit).lower()
    if not low_rm or any(mk in low_rm for mk in _FABRICATED_LOSS_MARKERS):
        errors.append(
            f"{item_name}: Orb of Sacrifice requires a concrete removed explicit modifier name/text (got {removed_explicit!r})."
        )
    max_rem = 2 if item_class == "Jewels" else 5
    if remaining_explicit_count > max_rem:
        errors.append(
            f"{item_name}: after Orb of Sacrifice removes 1 explicit modifier, remaining explicit count must be <= {max_rem} (got {remaining_explicit_count})."
        )
    return errors


def validate_sanctification(
    rarity: str,
    *,
    already_corrupted: bool = False,
    already_sanctified: bool = False,
    scale_factor: float = 1.0,
    tier: str = "late",
    item_name: str = "Rare Item",
) -> list[str]:
    """Validate `Omen of Sanctification` + `Divine Orb` (`78%–122%` per-mod multiplier on Rare items only)."""
    errors: list[str] = []
    if rarity != "Rare":
        errors.append(f"{item_name}: Omen of Sanctification applies ONLY to Rare items (got rarity={rarity!r}).")
    if already_corrupted:
        errors.append(f"{item_name}: Corrupted items cannot be Sanctified.")
    if already_sanctified:
        errors.append(f"{item_name}: item is already Sanctified and cannot be modified again.")
    if not (0.78 - 1e-9 <= scale_factor <= 1.22 + 1e-9):
        errors.append(f"{item_name}: Sanctification multiplier {scale_factor:.3f} outside PoE2 1.0 range [0.78, 1.22].")
    else:
        errors.extend(
            rp.validate_unique_rolls(
                f"Sanctified {item_name}",
                [rp.UniqueRoll("sanctify_multiplier", scale_factor, 0.78, 1.22, step=0.01)],
                tier,
            )
        )
    return errors


def validate_quality_infuser(
    item_class: str,
    target_quality: int,
    *,
    base_quality: int = 20,
    already_corrupted: bool = False,
    already_sanctified: bool = False,
    tier: str = "late",
    item_name: str = "Item",
) -> list[str]:
    """Validate `Vaal Blacksmith's / Armourer's / Arcanist's / Catalysing Infuser` (21%–30% quality)."""
    errors: list[str] = []
    if item_class not in QUALITY_INFUSER_BY_ITEM_CLASS:
        errors.append(f"{item_name}: no Vaal Quality Infuser applies to item class {item_class!r}; failing closed.")
    if already_corrupted or already_sanctified:
        errors.append(f"{item_name}: Vaal Quality Infuser cannot be used on already Corrupted or Sanctified items.")
    if base_quality < 20:
        errors.append(
            f"{item_name}: Vaal Quality Infuser requires item to already be at >= 20% quality (got {base_quality}%)."
        )
    if not (21 <= target_quality <= 30):
        errors.append(
            f"{item_name}: Vaal Quality Infuser target quality {target_quality}% outside legal range [21, 30]."
        )
    else:
        errors.extend(
            rp.validate_unique_rolls(
                f"Infused {item_name}",
                [rp.UniqueRoll("infused_quality", float(target_quality), 20.0, 30.0)],
                tier,
            )
        )
    return errors


def validate_special_variant(
    variant: SpecialVariantCandidate,
    tier: str | None = None,
    *,
    require_applied_loss: bool = False,
) -> list[str]:
    """Run complete PoE2 1.0 legality, roll_policy, and anonymized pricing-evidence checks on a candidate.

    For `orb_of_sacrifice`, distinguishes template-level validity (`lost_lines=()` with `require_applied_loss=False`,
    validated via `validate_orb_of_sacrifice_template`) from concrete applied-loss validity (`require_applied_loss=True`
    or non-empty `lost_lines`, validated via strict `validate_orb_of_sacrifice`).
    """
    t = variant.min_tier if tier is None else tier.strip().lower()
    if t not in rp.TIERS:
        return [f"{variant.variant_id}: unknown tier {t!r}"]
    errors: list[str] = []

    if variant.base_name not in im.BASES:
        errors.append(f"{variant.variant_id}: unknown base_name {variant.base_name!r}")
    elif im.BASES[variant.base_name].item_class != variant.item_class:
        errors.append(
            f"{variant.variant_id}: base {variant.base_name!r} has class {im.BASES[variant.base_name].item_class!r} != {variant.item_class!r}"
        )

    if variant.mechanism == "vaal_cultivation":
        if variant.rarity != "Unique":
            errors.append(f"{variant.variant_id}: Vaal Cultivation applies only to Unique items.")
        errors.extend(
            validate_vaal_cultivation(
                variant.item_name,
                variant.lost_lines,
                variant.added_lines,
                is_base_corrupted=variant.is_corrupted,
                tier=t,
            )
        )
    elif variant.mechanism == "ordinary_vaal_enchant":
        if len(variant.added_lines) != 1:
            errors.append(f"{variant.variant_id}: ordinary_vaal_enchant must specify exactly 1 enchant line.")
        else:
            errors.extend(
                validate_ordinary_corruption(
                    variant.item_class,
                    variant.added_lines[0],
                    base_name=variant.base_name,
                    extra_socket=variant.extra_sockets > 0,
                    already_sanctified=variant.is_sanctified,
                    use_architect_orb=False,
                    tier=t,
                    item_name=variant.display_name,
                )
            )
    elif variant.mechanism == "ordinary_vaal_socket":
        errors.extend(
            validate_ordinary_corruption(
                variant.item_class,
                None,
                base_name=variant.base_name,
                extra_socket=variant.extra_sockets == 1,
                already_sanctified=variant.is_sanctified,
                use_architect_orb=False,
                tier=t,
                item_name=variant.display_name,
            )
        )
        if variant.extra_sockets != 1:
            errors.append(f"{variant.variant_id}: ordinary_vaal_socket must set extra_sockets=1.")
    elif variant.mechanism == "orb_of_sacrifice":
        if len(variant.added_lines) != 1:
            errors.append(f"{variant.variant_id}: orb_of_sacrifice must specify exactly 1 upgraded enchant line.")
        if not variant.predecessor_enchant:
            errors.append(f"{variant.variant_id}: orb_of_sacrifice must specify predecessor_enchant.")
        if variant.lost_lines:
            for lf in variant.lost_lines:
                if any(mk in lf.lower() for mk in _FABRICATED_LOSS_MARKERS):
                    errors.append(f"{variant.variant_id}: fabricated lost_lines placeholder {lf!r} is forbidden.")
        if variant.added_lines and variant.predecessor_enchant:
            if require_applied_loss or variant.lost_lines:
                if len(variant.lost_lines) != 1:
                    errors.append(
                        f"{variant.variant_id}: applied orb_of_sacrifice outcome must specify exactly 1 concrete lost_lines explicit (got {len(variant.lost_lines)})."
                    )
                else:
                    errors.extend(
                        validate_orb_of_sacrifice(
                            variant.rarity,
                            variant.item_class,
                            variant.predecessor_enchant,
                            variant.added_lines[0],
                            variant.lost_lines[0],
                            is_corrupted=variant.is_corrupted,
                            remaining_explicit_count=2 if variant.item_class == "Jewels" else 5,
                            tier=t,
                            item_name=variant.display_name,
                        )
                    )
            else:
                errors.extend(
                    validate_orb_of_sacrifice_template(
                        variant.rarity,
                        variant.item_class,
                        variant.predecessor_enchant,
                        variant.added_lines[0],
                        is_corrupted=variant.is_corrupted,
                        tier=t,
                        item_name=variant.display_name,
                    )
                )
    elif variant.mechanism == "vaal_quality_infuser":
        if variant.quality_override is None:
            errors.append(f"{variant.variant_id}: vaal_quality_infuser requires quality_override in [21, 30].")
        else:
            errors.extend(
                validate_quality_infuser(
                    variant.item_class,
                    variant.quality_override,
                    already_sanctified=variant.is_sanctified,
                    tier=t,
                    item_name=variant.display_name,
                )
            )
    elif variant.mechanism == "sanctification":
        mult = float(variant.stat_deltas.get("sanctify_multiplier", 1.0))
        errors.extend(
            validate_sanctification(
                variant.rarity,
                already_corrupted=variant.is_corrupted,
                scale_factor=mult,
                tier=t,
                item_name=variant.display_name,
            )
        )
    elif variant.mechanism == "architect_double_corrupt":
        if not variant.added_lines and variant.extra_sockets <= 0:
            errors.append(
                f"{variant.variant_id}: architect_double_corrupt must specify an enchant line and/or extra_sockets > 0."
            )
        errors.extend(
            validate_ordinary_corruption(
                variant.item_class,
                variant.added_lines[0] if variant.added_lines else None,
                base_name=variant.base_name,
                extra_socket=variant.extra_sockets > 0,
                already_corrupted=True,
                already_sanctified=variant.is_sanctified,
                use_architect_orb=True,
                tier=t,
                item_name=variant.display_name,
            )
        )

    # Strict pricing & evidence integrity guard
    if variant.pricing.status == "priced_verified":
        if not variant.pricing.is_verified_priced:
            errors.append(
                f"{variant.variant_id}: priced_verified requires full anonymized evidence "
                f"(price_div, confidence in ('high','medium'), listing_count >= {MIN_VERIFIED_SAMPLE_SIZE}, "
                f"verified_sample_size >= {MIN_VERIFIED_SAMPLE_SIZE}, query_filters)."
            )
        elif variant.pricing.full_prices_div:
            calc_med = round(statistics.median(variant.pricing.full_prices_div), 4)
            if abs(float(variant.pricing.price_div or 0.0) - calc_med) > 1e-4:
                errors.append(
                    f"{variant.variant_id}: price_div={variant.pricing.price_div} does not match median({calc_med}) of full_prices_div."
                )
    elif variant.pricing.status == "indicative_low_sample":
        if variant.pricing.price_div is None or not (
            1 <= len(variant.pricing.full_prices_div) < MIN_VERIFIED_SAMPLE_SIZE
        ):
            errors.append(
                f"{variant.variant_id}: indicative_low_sample requires 1..{MIN_VERIFIED_SAMPLE_SIZE - 1} matching listings and numeric price_div."
            )
    elif variant.pricing.price_div is not None:
        errors.append(f"{variant.variant_id}: unpriced_what_if must have price_div=None.")

    return errors


# ===========================================================================
# 6. Anonymized Market Pricing Verification & Break-Even Evaluator
# ===========================================================================


def _has_forbidden_pii_keys(obj: object) -> bool:
    if isinstance(obj, Mapping):
        for k, v in obj.items():
            if str(k).strip().lower() in _FORBIDDEN_EVIDENCE_KEYS:
                return True
            if _has_forbidden_pii_keys(v):
                return True
    elif isinstance(obj, (list, tuple)):
        return any(_has_forbidden_pii_keys(x) for x in obj)
    return False


def _linear_percentile(sorted_vals: Sequence[float], q: float) -> float:
    n = len(sorted_vals)
    if n == 1:
        return round(float(sorted_vals[0]), 4)
    idx = q * (n - 1)
    lo = int(idx)
    hi = min(n - 1, lo + 1)
    frac = idx - lo
    return round(float(sorted_vals[lo]) * (1.0 - frac) + float(sorted_vals[hi]) * frac, 4)


_SPLENDOUR_EXTRA_TEMPLATES: tuple[str, ...] = (
    "This item gains bonuses from Socketed Soul Cores as though it was also a Helmet",
    "This item gains bonuses from Socketed Soul Cores as though it was also Gloves",
    "This item gains bonuses from Socketed Soul Cores as though it was also Boots",
    "This item gains bonuses from Socketed Soul Cores as though it was also a Shield",
    "(200—300)% increased Armour",
    "(200—300)% increased Evasion Rating",
    "(200—300)% increased Energy Shield",
    "(120—180)% increased Armour and Evasion",
    "(120—180)% increased Armour and Energy Shield",
    "(120—180)% increased Evasion and Energy Shield",
)

_NON_EXPLICIT_DISPLAY_PREFIXES: tuple[str, ...] = (
    "Grants Skill:",
    "Has ",
)


def canonical_template_multiset(
    lines: Sequence[str],
    template_universe: Sequence[str],
) -> tuple[Counter[str], list[str]]:
    """Map rendered mod lines onto canonical PoE2DB templates with strict Priority-1 numeric range checks.

    Returns `(template_counts, unmatched_or_out_of_range_lines)`. Never ignores unexpected enchants/anoints
    or out-of-range Vaal/Catalyst rolls.
    """
    counts: Counter[str] = Counter()
    unmatched: list[str] = []
    for raw_ln in lines:
        ln = _norm_ws(str(raw_ln).replace("\n", " "))
        if not ln or ln.lower() in ("corrupted", "sanctified"):
            continue
        tmpl, errs = match_mod_line_to_templates(ln, template_universe, tier=None, item_name="MarketListing")
        if tmpl is not None and not errs:
            counts[_norm_ws(tmpl)] += 1
        else:
            unmatched.append(ln)
    return counts, unmatched


def verify_listing_template_multiset(
    item_rec: Mapping[str, object],
    *,
    mechanism: MechanismKind,
    item_name: str,
    item_class: str,
    base_name: str,
    added_lines: Sequence[str] = (),
    kept_lines: Sequence[str] = (),
    lost_lines: Sequence[str] = (),
    require_corrupted: bool = True,
) -> list[str]:
    """Verify exact FULL retained/lost/added modifier template multiset equality on one anonymized Trade2 listing.

    Rejects:
      * Uncorrupted items when `require_corrupted=True`.
      * Extra Vaal outcomes (e.g. second cultivated substitution, bonus corrupted enchant on a cultivated item,
        Architect double-corrupt adding a second enchant, or unwanted foreign amulet anoint).
      * Missing retained modifiers or unexpectedly retained lost modifiers (e.g. Powertread retaining Intelligence).
      * Out-of-range numeric rolls (e.g. Vaal-divined `Gain 7 Rage on Hit` outside `3—6`, `+1096 EV` >1000).
      * Any unknown item missing a Priority-1 base explicit template table (fails closed).
    """
    errors: list[str] = []
    if require_corrupted and not bool(item_rec.get("corrupted", False)):
        return ["listing is not corrupted"]

    ench = [str(x) for x in (item_rec.get("enchant_mods") or ())]  # type: ignore[union-attr]
    mut = [str(x) for x in (item_rec.get("mutated_mods") or ())]  # type: ignore[union-attr]
    exp = [str(x) for x in (item_rec.get("explicit_mods") or ())]  # type: ignore[union-attr]

    if mechanism == "ordinary_vaal_enchant":
        if mut:
            errors.append(f"unexpected mutated_mods on ordinary Vaal enchant listing: {mut}")
        ench_pool = get_ordinary_enchant_templates_for_class(item_class, base_name=base_name)
        if not ench_pool:
            return [f"no unambiguous ordinary enchant pool for ({item_class!r}, {base_name!r}); failing closed"]
        exp_ench_cnt, unm_ce = canonical_template_multiset(added_lines, ench_pool)
        if unm_ce or not exp_ench_cnt:
            return [f"candidate added_lines {list(added_lines)} failed enchant pool match: {unm_ce}"]
        obs_ench, unm_e = canonical_template_multiset(ench, ench_pool)
        if unm_e or obs_ench != exp_ench_cnt:
            errors.append(
                f"enchant multiset mismatch: expected={dict(exp_ench_cnt)}, observed={dict(obs_ench)}, unmatched={unm_e}"
            )
        base_tmpls = NON_VAAL_UNIQUE_BASE_EXPLICITS.get(item_name)
        if not base_tmpls:
            return [f"no Priority-1 base explicit template list for non-Vaal unique {item_name!r}; failing closed"]
        if item_name == "Mageblood":
            valid_legacy_lines = frozenset(f"Legacy of {k}" for k in im.MAGEBLOOD_LEGACY_BASE)
            non_leg = [ln for ln in exp if not ln.startswith("Legacy of ")]
            leg = [ln for ln in exp if ln.startswith("Legacy of ")]
            invalid_leg = [ln for ln in leg if _norm_ws(ln) not in valid_legacy_lines]
            obs_exp, unm_x = canonical_template_multiset(non_leg, base_tmpls)
            if unm_x or obs_exp != Counter(base_tmpls) or len(leg) != 4 or invalid_leg:
                errors.append(
                    f"Mageblood explicit mismatch: observed={dict(obs_exp)}, legacy_count={len(leg)}, "
                    f"invalid_legacies={invalid_leg}, unmatched={unm_x}"
                )
        else:
            tmpl_uni = list(base_tmpls)
            if item_name == "Cloak of Flame":
                tmpl_uni.append("(25—35) Fire Thorns damage")
            obs_exp, unm_x = canonical_template_multiset(exp, tmpl_uni)
            if item_name == "Cloak of Flame" and "(25—35) Fire Thorns damage" in obs_exp:
                obs_exp["25 to 35 Fire Thorns damage"] += obs_exp.pop("(25—35) Fire Thorns damage")
            expected_exp = Counter(base_tmpls)
            if unm_x or obs_exp != expected_exp:
                errors.append(
                    f"explicit multiset mismatch: expected={dict(expected_exp)}, observed={dict(obs_exp)}, unmatched={unm_x}"
                )
        return errors

    if mechanism == "vaal_cultivation":
        if ench:
            errors.append(f"unexpected bonus enchant_mods on cultivated listing (extra outcome): {ench}")
        spec = get_vaal_cultivation_specs().get(item_name)
        if spec is None or not spec.base_explicits or not spec.cultivated_mod_pool:
            return [f"incomplete Priority-1 cultivation spec for {item_name!r}; failing closed"]
        extra = _SPLENDOUR_EXTRA_TEMPLATES if item_name == "Atziri's Splendour" else ()
        universe = list(dict.fromkeys([*spec.base_explicits, *spec.cultivated_mod_pool, *extra]))
        # Exclude implicit/granted-skill/charm-implicit display lines from explicit+mutated comparison
        expected_lines = [
            ln
            for ln in (*kept_lines, *added_lines)
            if not ln.startswith(_NON_EXPLICIT_DISPLAY_PREFIXES) and "Charm Effect Duration" not in ln
        ]
        exp_cnt, exp_unm = canonical_template_multiset(expected_lines, universe)
        if exp_unm or not exp_cnt:
            return [f"candidate expected cultivated lines unmatched: {exp_unm}"]
        if lost_lines:
            lost_cnt, _ = canonical_template_multiset(lost_lines, universe)
            overlap = set(lost_cnt) & set(exp_cnt)
            if overlap:
                return [f"candidate kept/added overlaps lost templates: {sorted(overlap)}"]
        combined = [*exp, *mut]
        obs_cnt, obs_unm = canonical_template_multiset(combined, universe)
        if obs_unm or obs_cnt != exp_cnt:
            errors.append(
                f"cultivated multiset mismatch: extra={dict(obs_cnt - exp_cnt)}, "
                f"missing={dict(exp_cnt - obs_cnt)}, unmatched={obs_unm}"
            )
        return errors

    return [f"unsupported market multiset verification mechanism={mechanism!r}; failing closed"]


def validate_market_evidence_record(
    rec: Mapping[str, object],
    *,
    required_present_substrings: Sequence[str] = (),
    required_absent_substrings: Sequence[str] = (),
    mechanism: MechanismKind | None = None,
    item_name: str | None = None,
    item_class: str | None = None,
    base_name: str | None = None,
    added_lines: Sequence[str] = (),
    kept_lines: Sequence[str] = (),
    lost_lines: Sequence[str] = (),
    require_corrupted: bool = True,
    min_sample_size: int = MIN_VERIFIED_SAMPLE_SIZE,
) -> list[str]:
    """Validate that a market snapshot variant record preserves complete, secret-free anonymized proof.

    When full outcome template metadata (`mechanism`, `item_name`, `item_class`, `base_name`) is supplied,
    enforces exact FULL retained/lost/added template multiset equality on EVERY listing in `anonymized_listings`.
    """
    errors: list[str] = []
    # Check top-level keys (excluding Trade2's `query_filters` which legitimately uses `"id": "enchant.stat_..."`)
    rec_no_query = {k: v for k, v in rec.items() if k != "query_filters"}
    if _has_forbidden_pii_keys(rec_no_query):
        errors.append("Record contains forbidden secret/seller/account/whisper/ID keys.")
    q_filters = rec.get("query_filters")
    if not isinstance(q_filters, Mapping) or not q_filters:
        errors.append("Missing non-empty query_filters.")
    full_prices = rec.get("full_prices_div")
    if not isinstance(full_prices, list) or len(full_prices) < min_sample_size:
        errors.append(f"Missing full_prices_div with >= {min_sample_size} verified prices supporting median.")
    else:
        try:
            raw_fvals = [float(x) for x in full_prices]
        except (TypeError, ValueError):
            errors.append("Non-numeric entry in full_prices_div.")
            raw_fvals = []
        if raw_fvals and any((not math.isfinite(x)) or x < 0.0 for x in raw_fvals):
            errors.append("full_prices_div contains negative or non-finite price(s).")
            fvals: list[float] = []
        else:
            fvals = sorted(raw_fvals)
        if rec.get("price_div") is not None:
            try:
                p_div = float(rec["price_div"])  # type: ignore[arg-type]
            except (TypeError, ValueError):
                errors.append("Non-numeric price_div.")
                p_div = float("nan")
            if not math.isfinite(p_div) or p_div < 0.0:
                errors.append(f"Invalid negative or non-finite price_div={rec['price_div']!r}.")
            elif fvals:
                med = round(statistics.median(fvals), 4)
                if abs(p_div - med) > 1e-4:
                    errors.append(f"price_div={rec['price_div']} != median(full_prices_div)={med}.")

    anon = rec.get("anonymized_listings")
    if not isinstance(anon, list) or len(anon) < min_sample_size:
        errors.append(f"Missing anonymized_listings with >= {min_sample_size} proven matching listings.")
    else:
        if isinstance(full_prices, list) and len(anon) != len(full_prices):
            errors.append(f"anonymized_listings count ({len(anon)}) != full_prices_div count ({len(full_prices)}).")
        use_full_multiset = (
            mechanism is not None and item_name is not None and item_class is not None and base_name is not None
        )
        for idx, item_rec in enumerate(anon):
            if not isinstance(item_rec, Mapping):
                errors.append(f"anonymized_listings[{idx}] is not a mapping.")
                continue
            if item_rec.get("price_div") is not None:
                try:
                    item_pv = float(item_rec["price_div"])  # type: ignore[arg-type]
                except (TypeError, ValueError):
                    errors.append(f"anonymized_listings[{idx}] has non-numeric price_div.")
                else:
                    if not math.isfinite(item_pv) or item_pv < 0.0:
                        errors.append(
                            f"anonymized_listings[{idx}] has invalid negative or non-finite price_div={item_rec['price_div']!r}."
                        )
            if require_corrupted and not bool(item_rec.get("corrupted", False)):
                errors.append(f"anonymized_listings[{idx}] is not corrupted.")
            if use_full_multiset:
                ms_errs = verify_listing_template_multiset(
                    item_rec,
                    mechanism=mechanism,  # type: ignore[arg-type]
                    item_name=item_name,  # type: ignore[arg-type]
                    item_class=item_class,  # type: ignore[arg-type]
                    base_name=base_name,  # type: ignore[arg-type]
                    added_lines=added_lines,
                    kept_lines=kept_lines,
                    lost_lines=lost_lines,
                    require_corrupted=require_corrupted,
                )
                for me in ms_errs:
                    errors.append(f"anonymized_listings[{idx}]: {me}")
            if required_present_substrings or required_absent_substrings:
                mods_blob = "\n".join(
                    str(m)
                    for field_name in ("implicit_mods", "enchant_mods", "mutated_mods", "explicit_mods")
                    for m in (item_rec.get(field_name) or ())  # type: ignore[union-attr]
                ).lower()
                for req_p in required_present_substrings:
                    if req_p.lower() not in mods_blob:
                        errors.append(f"anonymized_listings[{idx}] missing required present mod {req_p!r}.")
                for req_a in required_absent_substrings:
                    if req_a.lower() in mods_blob:
                        errors.append(f"anonymized_listings[{idx}] still contains supposedly replaced mod {req_a!r}.")
    return errors


def _price_from_snapshot(
    key: str,
    *,
    base_unique_key: str | None = None,
    mechanism: MechanismKind | None = None,
    item_name: str | None = None,
    item_class: str | None = None,
    base_name: str | None = None,
    added_lines: Sequence[str] = (),
    kept_lines: Sequence[str] = (),
    lost_lines: Sequence[str] = (),
    required_present_substrings: Sequence[str] = (),
    required_absent_substrings: Sequence[str] = (),
    require_corrupted: bool = True,
    break_even_note: str = "",
) -> MarketPriceEvidence:
    """Resolve dated market pricing from `special_variant_market_2026-12-16.json` via strict full-multiset verification.

    * Re-verifies EVERY row in `anonymized_listings` against exact retained/lost/added template multisets &
      legal PoE2 1.0 roll ranges, dropping any non-qualifying row and recomputing min/p25/median/p75/max & status
      from strictly qualifying rows ONLY.
    * `n >= 3` strictly qualifying anonymized rows -> `status="priced_verified"` (disclosing pooled roll-range scope).
    * `1 <= n < 3` strictly qualifying rows -> `status="indicative_low_sample"` (excluded from verified wins).
    * `0` qualifying rows, PII leak, or missing `query_filters` -> fails closed to `status="unpriced_what_if"`.
    """
    snap = load_market_snapshot()
    league = str(snap.get("league", CURRENCY_MARKET_LEAGUE))
    sdate = str(snap.get("snapshot_date", CURRENCY_MARKET_SNAPSHOT_DATE))
    base_prices: dict = snap.get("base_uniques", {})
    variants: dict = snap.get("variants", {})

    base_div: float | None = None
    if base_unique_key and base_unique_key in base_prices:
        bv = base_prices[base_unique_key].get("price_div")
        if bv is not None:
            try:
                bv_f = float(bv)
            except (TypeError, ValueError):
                bv_f = float("nan")
            if math.isfinite(bv_f) and bv_f >= 0.0:
                base_div = round(bv_f, 4)

    rec = variants.get(key)
    if isinstance(rec, Mapping):
        rec_no_query = {k: v for k, v in rec.items() if k != "query_filters"}
        q_filters = rec.get("query_filters")
        anon = rec.get("anonymized_listings")
        if _has_forbidden_pii_keys(rec_no_query) or not isinstance(q_filters, Mapping) or not q_filters:
            return MarketPriceEvidence(
                status="unpriced_what_if",
                price_div=None,
                price_low_div=None,
                price_high_div=None,
                base_item_price_div=base_div,
                incremental_price_div=None,
                listing_count=int(rec.get("listing_count", 0)),
                source=f"{rec.get('source', 'unavailable')} (downgraded: missing query_filters or PII detected)",
                league=league,
                snapshot_date=sdate,
                confidence="none",
                outcome_probability=None,
                expected_craft_cost_floor_div=None,
                break_even_note=f"Downgraded to unpriced_what_if (invalid metadata/PII). {break_even_note}".strip(),
            )
        if isinstance(anon, list) and anon:
            use_full_multiset = (
                mechanism is not None and item_name is not None and item_class is not None and base_name is not None
            )
            qualifying_prices: list[float] = []
            rejected_cnt = 0
            for item_rec in anon:
                if not isinstance(item_rec, Mapping) or item_rec.get("price_div") is None:
                    rejected_cnt += 1
                    continue
                try:
                    raw_pv = float(item_rec["price_div"])  # type: ignore[arg-type]
                except (TypeError, ValueError):
                    rejected_cnt += 1
                    continue
                if not math.isfinite(raw_pv) or raw_pv < 0.0:
                    rejected_cnt += 1
                    continue
                row_errs: list[str] = []
                if require_corrupted and not bool(item_rec.get("corrupted", False)):
                    row_errs.append("not_corrupted")
                if not row_errs and use_full_multiset:
                    row_errs.extend(
                        verify_listing_template_multiset(
                            item_rec,
                            mechanism=mechanism,  # type: ignore[arg-type]
                            item_name=item_name,  # type: ignore[arg-type]
                            item_class=item_class,  # type: ignore[arg-type]
                            base_name=base_name,  # type: ignore[arg-type]
                            added_lines=added_lines,
                            kept_lines=kept_lines,
                            lost_lines=lost_lines,
                            require_corrupted=require_corrupted,
                        )
                    )
                if not row_errs and (required_present_substrings or required_absent_substrings):
                    mods_blob = "\n".join(
                        str(m)
                        for fn in ("implicit_mods", "enchant_mods", "mutated_mods", "explicit_mods")
                        for m in (item_rec.get(fn) or ())  # type: ignore[union-attr]
                    ).lower()
                    if any(rp_s.lower() not in mods_blob for rp_s in required_present_substrings) or any(
                        ra_s.lower() in mods_blob for ra_s in required_absent_substrings
                    ):
                        row_errs.append("substring_mismatch")
                if row_errs:
                    rejected_cnt += 1
                else:
                    qualifying_prices.append(round(raw_pv, 4))

            if qualifying_prices:
                full_p = tuple(sorted(qualifying_prices))
                n = len(full_p)
                tot = max(n, int(rec.get("listing_count", n)))
                p_min = full_p[0]
                p_p25 = _linear_percentile(full_p, 0.25)
                p_med = round(statistics.median(full_p), 4)
                p_p75 = _linear_percentile(full_p, 0.75)
                p_max = full_p[-1]
                inc_div = round(max(0.0, p_med - base_div), 4) if base_div is not None else None
                scope_disclosure = (
                    "Pricing pools qualifying listings across legal PoE2 1.0 roll ranges for this exact template "
                    "multiset (not exact roll-for-roll equality with the single modeled sim roll)."
                )
                if n >= MIN_VERIFIED_SAMPLE_SIZE and tot >= MIN_VERIFIED_SAMPLE_SIZE:
                    conf: PriceConfidence = "high" if (tot >= 15 and n >= 6) else "medium"
                    return MarketPriceEvidence(
                        status="priced_verified",
                        price_div=p_med,
                        price_low_div=p_p25,
                        price_high_div=p_p75,
                        price_min_div=p_min,
                        price_p25_div=p_p25,
                        price_p75_div=p_p75,
                        price_max_div=p_max,
                        base_item_price_div=base_div,
                        incremental_price_div=inc_div,
                        listing_count=tot,
                        source=str(rec.get("source", "pathofexile.com/api/trade2 (securable; full multiset verified)")),
                        league=league,
                        snapshot_date=sdate,
                        confidence=conf,
                        outcome_probability=None,
                        expected_craft_cost_floor_div=None,
                        break_even_note=f"{break_even_note or str(rec.get('note', ''))} {scope_disclosure}".strip(),
                        full_prices_div=full_p,
                        verified_sample_size=n,
                        query_filters=dict(q_filters),
                        roll_matching_scope="pooled_legal_roll_range_vs_exact_sim_roll",
                    )
                return MarketPriceEvidence(
                    status="indicative_low_sample",
                    price_div=p_med,
                    price_low_div=p_p25,
                    price_high_div=p_p75,
                    price_min_div=p_min,
                    price_p25_div=p_p25,
                    price_p75_div=p_p75,
                    price_max_div=p_max,
                    base_item_price_div=base_div,
                    incremental_price_div=inc_div,
                    listing_count=tot,
                    source=str(rec.get("source", "pathofexile.com/api/trade2 (securable; indicative n<3)")),
                    league=league,
                    snapshot_date=sdate,
                    confidence="low",
                    outcome_probability=None,
                    expected_craft_cost_floor_div=None,
                    break_even_note=(
                        f"Indicative low-sample only (qualifying n={n} < {MIN_VERIFIED_SAMPLE_SIZE}, "
                        f"rejected={rejected_cnt}; excluded from verified wins). {scope_disclosure} {break_even_note}"
                    ).strip(),
                    full_prices_div=full_p,
                    verified_sample_size=n,
                    query_filters=dict(q_filters),
                    roll_matching_scope="pooled_legal_roll_range_vs_exact_sim_roll",
                )

            return MarketPriceEvidence(
                status="unpriced_what_if",
                price_div=None,
                price_low_div=None,
                price_high_div=None,
                base_item_price_div=base_div,
                incremental_price_div=None,
                listing_count=int(rec.get("listing_count", 0)),
                source=f"{rec.get('source', 'unavailable')} (downgraded: 0/{len(anon)} listings passed full template-multiset check)",
                league=league,
                snapshot_date=sdate,
                confidence="none",
                outcome_probability=None,
                expected_craft_cost_floor_div=None,
                break_even_note=f"Downgraded to unpriced_what_if (0/{len(anon)} strict multiset matches). {break_even_note}".strip(),
            )

    return MarketPriceEvidence(
        status="unpriced_what_if",
        price_div=None,
        price_low_div=None,
        price_high_div=None,
        base_item_price_div=base_div,
        incremental_price_div=None,
        listing_count=int(rec.get("listing_count", 0)) if isinstance(rec, Mapping) else 0,
        source=str(rec.get("source", "unavailable")) if isinstance(rec, Mapping) else "unavailable",
        league=league,
        snapshot_date=sdate,
        confidence="none",
        outcome_probability=None,
        expected_craft_cost_floor_div=None,
        break_even_note=break_even_note
        or (str(rec.get("note", "")) if isinstance(rec, Mapping) else "")
        or "No verified anonymized public market listings for this exact rolled outcome; excluded from verified affordable wins.",
    )


def compute_break_even_threshold(
    variant: SpecialVariantCandidate,
    *,
    delta_dps_pct: float,
    delta_ehp_pct: float,
    baseline_div_per_1pct_upgrade: float,
    stage_budget_div: float,
    ehp_weight: float = 0.65,
    already_owns_same_unique: bool = False,
    baseline_credit_div: float = 0.0,
) -> BreakEvenReport:
    """Compute separated absolute purchase cap vs marginal break-even threshold for a special variant.

    * Unpriced AND `indicative_low_sample` (`n < 3`) variants NEVER return `is_verified_affordable_win=True`.
    * `absolute_purchase_cap_div = stage_budget_div`: sticker price MUST satisfy `verified_price_div <= stage_budget_div`.
    * `marginal_break_even_div = max(0.0, composite_gain_pct * baseline_div_per_1pct_upgrade)`: marginal upgrade value.
    * `baseline_credit_div`: explicit resale/trade-in credit ONLY when `already_owns_same_unique=True` (strictly `0.0`
      otherwise; passing `baseline_credit_div > 0` with `already_owns_same_unique=False` raises `ValueError`).
    * `effective_net_cost_div = max(0.0, verified_price_div - baseline_credit_div)` must satisfy
      `effective_net_cost_div <= marginal_break_even_div` AND `verified_price_div <= absolute_purchase_cap_div`.
    """
    if baseline_credit_div < 0.0:
        raise ValueError(f"baseline_credit_div cannot be negative (got {baseline_credit_div})")
    if not already_owns_same_unique and baseline_credit_div > 0.0:
        raise ValueError(
            f"baseline_credit_div={baseline_credit_div} is forbidden when already_owns_same_unique=False "
            "(zero baseline credit applies unless the build already owns the same unique)."
        )
    if already_owns_same_unique and variant.rarity != "Unique":
        raise ValueError(
            f"already_owns_same_unique=True applies only to Unique variants (got rarity={variant.rarity!r})."
        )

    comp_gain = round(float(delta_dps_pct) + float(ehp_weight) * float(delta_ehp_pct), 3)
    abs_cap = round(float(stage_budget_div), 4)
    marg_be = round(max(0.0, comp_gain * max(0.0, float(baseline_div_per_1pct_upgrade))), 4)
    eff_credit = round(float(baseline_credit_div), 4) if already_owns_same_unique else 0.0
    max_justified = round(min(abs_cap, marg_be + eff_credit), 3)

    if variant.pricing.is_verified_priced:
        p = float(variant.pricing.price_div)  # type: ignore[arg-type]
        net_cost = round(max(0.0, p - eff_credit), 4)
        passes_abs = p <= abs_cap + 1e-9
        passes_marg = comp_gain > 0.0 and net_cost <= marg_be + 1e-9
        affordable_win = passes_abs and passes_marg
        verdict: Literal[
            "verified_affordable_win",
            "verified_overpriced",
            "indicative_low_sample_promising",
            "indicative_low_sample_weak",
            "unpriced_what_if_promising",
            "unpriced_what_if_weak",
        ] = "verified_affordable_win" if affordable_win else "verified_overpriced"
        expl = (
            f"Verified {variant.pricing.league} ({variant.pricing.snapshot_date}) median {p:.2f} Div "
            f"[min={variant.pricing.price_min_div}, p25={variant.pricing.price_p25_div}, p75={variant.pricing.price_p75_div}, "
            f"max={variant.pricing.price_max_div}] (n={variant.pricing.verified_sample_size}/{variant.pricing.listing_count}, "
            f"{variant.pricing.confidence} conf) | absolute cap {abs_cap:.2f} Div ({'PASS' if passes_abs else 'FAIL'}) | "
            f"net cost {net_cost:.2f} Div (credit {eff_credit:.2f} Div) vs marginal break-even {marg_be:.2f} Div "
            f"({'PASS' if passes_marg else 'FAIL'}, +{comp_gain:.2f}% composite gain)."
        )
        return BreakEvenReport(
            variant_id=variant.variant_id,
            composite_gain_pct=comp_gain,
            max_justified_price_div=max_justified,
            stage_budget_div=abs_cap,
            verified_price_div=p,
            is_verified_affordable_win=affordable_win,
            verdict=verdict,
            explanation=expl,
            absolute_purchase_cap_div=abs_cap,
            marginal_break_even_div=marg_be,
            baseline_credit_div=eff_credit,
            effective_net_cost_div=net_cost,
            passes_absolute_cap=passes_abs,
            passes_marginal_break_even=passes_marg,
        )

    if variant.pricing.is_indicative_low_sample:
        ind_p = float(variant.pricing.price_div)  # type: ignore[arg-type]
        ind_net = round(max(0.0, ind_p - eff_credit), 4)
        passes_abs = ind_p <= abs_cap + 1e-9
        passes_marg = comp_gain > 0.0 and ind_net <= marg_be + 1e-9
        promising = passes_abs and passes_marg
        verdict = "indicative_low_sample_promising" if promising else "indicative_low_sample_weak"
        expl = (
            f"INDICATIVE LOW-SAMPLE ONLY (n={variant.pricing.verified_sample_size} < {MIN_VERIFIED_SAMPLE_SIZE}, "
            f"excluded from verified affordable wins): indicative median {ind_p:.2f} Div vs "
            f"absolute cap {abs_cap:.2f} Div & marginal break-even {marg_be:.2f} Div (credit {eff_credit:.2f} Div, +{comp_gain:.2f}% gain)."
        )
        return BreakEvenReport(
            variant_id=variant.variant_id,
            composite_gain_pct=comp_gain,
            max_justified_price_div=max_justified,
            stage_budget_div=abs_cap,
            verified_price_div=None,
            indicative_price_div=ind_p,
            is_verified_affordable_win=False,
            verdict=verdict,
            explanation=expl,
            absolute_purchase_cap_div=abs_cap,
            marginal_break_even_div=marg_be,
            baseline_credit_div=eff_credit,
            effective_net_cost_div=None,
            passes_absolute_cap=passes_abs,
            passes_marginal_break_even=passes_marg,
        )

    promising = comp_gain > 0.0 and max_justified > 0.0
    verdict = "unpriced_what_if_promising" if promising else "unpriced_what_if_weak"
    expl = (
        f"UNPRICED WHAT-IF (excluded from verified affordable wins): +{comp_gain:.2f}% composite gain justifies "
        f"marginal net cost <= {marg_be:.2f} Div (credit {eff_credit:.2f} Div, absolute cap {abs_cap:.2f} Div)."
    )
    return BreakEvenReport(
        variant_id=variant.variant_id,
        composite_gain_pct=comp_gain,
        max_justified_price_div=max_justified,
        stage_budget_div=abs_cap,
        verified_price_div=None,
        is_verified_affordable_win=False,
        verdict=verdict,
        explanation=expl,
        absolute_purchase_cap_div=abs_cap,
        marginal_break_even_div=marg_be,
        baseline_credit_div=eff_credit,
        effective_net_cost_div=None,
        passes_absolute_cap=False,
        passes_marginal_break_even=False,
    )


# ===========================================================================
# 7. Concrete Curated Variants Catalog (Invoker Dagger & MAA Sword)
# ===========================================================================


def _deferred_pricing(
    _key: str = "",
    *,
    base_unique_key: str | None = None,
    required_present_substrings: Sequence[str] = (),
    required_absent_substrings: Sequence[str] = (),
    require_corrupted: bool = True,
    break_even_note: str = "",
) -> MarketPriceEvidence:
    """Lightweight placeholder carrying ``break_even_note`` until ``get_all_special_variants`` runs strict pricing once."""
    del _key, base_unique_key, required_present_substrings, required_absent_substrings, require_corrupted
    return MarketPriceEvidence(
        status="unpriced_what_if",
        price_div=None,
        price_low_div=None,
        price_high_div=None,
        base_item_price_div=None,
        incremental_price_div=None,
        listing_count=0,
        source="deferred",
        league=CURRENCY_MARKET_LEAGUE,
        snapshot_date=CURRENCY_MARKET_SNAPSHOT_DATE,
        confidence="none",
        outcome_probability=None,
        expected_craft_cost_floor_div=None,
        break_even_note=break_even_note,
    )


@functools.lru_cache(maxsize=1)
def get_all_special_variants() -> dict[str, SpecialVariantCandidate]:
    """Return the complete deterministic catalog of PoE2 1.0 special-currency variants for Invoker & MAA."""
    variants: list[SpecialVariantCandidate] = [
        # -------------------------------------------------------------------
        # A. Ordinary Vaal Orb Corrupted Enchantments on Hinekora's Sight
        #    (Non-Vaal unique -> Vaal Orb ONLY, NEVER Vaal Cultivation Orb!)
        # -------------------------------------------------------------------
        SpecialVariantCandidate(
            variant_id="hinekora_mana_leech_2pct",
            display_name="Hinekora's Sight (Corrupted: 2% Phys Attack Mana Leech)",
            archetypes=("invoker_dagger", "maa_sword"),
            slot="Amulet1",
            item_name="Hinekora's Sight",
            base_name="Stellar Amulet",
            item_class="Amulets",
            rarity="Unique",
            mechanism="ordinary_vaal_enchant",
            currency_used=("Vaal Orb",),
            min_tier="mid",
            added_lines=("Leech 2% of Physical Attack Damage as Mana",),
            stat_deltas={"phys_mana_leech": 2.0},
            pricing=_deferred_pricing(
                "hinekora_mana_leech_2pct",
                base_unique_key="Hinekora's Sight",
                required_present_substrings=("2% of physical attack damage as mana", "inevitable attack critical hits"),
                break_even_note="Solves physical attack mana sustain on Invoker Dagger (frees Mana Regen/Leech suffixes) & Early/non-BM MAA Sword.",
            ),
            source_evidence="data/poe2db_1.0/Hinekoras_Sight.txt:15-20,52-55",
            notes="Ordinary Vaal Orb Corrupted Enchantment (from the 12-mod amulet pool; server-side spawn weights undisclosed); preserves 1.0 Req Lv 24 & Inevitable Attack Critical Hits.",
        ),
        SpecialVariantCandidate(
            variant_id="hinekora_life_leech_3pct",
            display_name="Hinekora's Sight (Corrupted: 3% Phys Attack Life Leech)",
            archetypes=("invoker_dagger", "maa_sword"),
            slot="Amulet1",
            item_name="Hinekora's Sight",
            base_name="Stellar Amulet",
            item_class="Amulets",
            rarity="Unique",
            mechanism="ordinary_vaal_enchant",
            currency_used=("Vaal Orb",),
            min_tier="mid",
            added_lines=("Leech 3% of Physical Attack Damage as Life",),
            stat_deltas={"phys_life_leech": 3.0},
            pricing=_deferred_pricing(
                "hinekora_life_leech_3pct",
                base_unique_key="Hinekora's Sight",
                required_present_substrings=("3% of physical attack damage as life", "inevitable attack critical hits"),
                break_even_note="High-value Life Leech source (synergizes directly with Blood Magic MAA Sword and Soul Tether ES overleech).",
            ),
            source_evidence="data/poe2db_1.0/Hinekoras_Sight.txt:15-18,52-55",
            notes="Ordinary Vaal Orb Corrupted Enchantment (from the 12-mod amulet pool; server-side spawn weights undisclosed).",
        ),
        SpecialVariantCandidate(
            variant_id="hinekora_plus1_all_skills",
            display_name="Hinekora's Sight (Corrupted: +1 to Level of all Skills)",
            archetypes=("invoker_dagger", "maa_sword"),
            slot="Amulet1",
            item_name="Hinekora's Sight",
            base_name="Stellar Amulet",
            item_class="Amulets",
            rarity="Unique",
            mechanism="ordinary_vaal_enchant",
            currency_used=("Vaal Orb",),
            min_tier="late",
            added_lines=("+1 to Level of all Skills",),
            stat_deltas={"all_gem_lv": 1.0},
            pricing=_deferred_pricing(
                "hinekora_plus1_all_skills",
                base_unique_key="Hinekora's Sight",
                required_present_substrings=("+1 to level of all skills", "inevitable attack critical hits"),
                break_even_note="Premium DPS corruption scaling attack, herald, mark, and spirit gem levels simultaneously.",
            ),
            source_evidence="data/poe2db_1.0/Hinekoras_Sight.txt:31-32,52-55",
            notes="Ordinary Vaal Orb Corrupted Enchantment (from the 12-mod amulet pool; server-side spawn weights undisclosed); check mana/life cost scaling.",
        ),
        SpecialVariantCandidate(
            variant_id="hinekora_max_ele_res_1pct",
            display_name="Hinekora's Sight (Corrupted: +1% to all Max Elemental Resistances)",
            archetypes=("invoker_dagger", "maa_sword"),
            slot="Amulet1",
            item_name="Hinekora's Sight",
            base_name="Stellar Amulet",
            item_class="Amulets",
            rarity="Unique",
            mechanism="ordinary_vaal_enchant",
            currency_used=("Vaal Orb",),
            min_tier="late",
            added_lines=("+1% to all Maximum Elemental Resistances",),
            stat_deltas={"max_fire_res": 1.0, "max_cold_res": 1.0, "max_light_res": 1.0},
            pricing=_deferred_pricing(
                "hinekora_max_ele_res_1pct",
                base_unique_key="Hinekora's Sight",
                required_present_substrings=(
                    "+1% to all maximum elemental resistances",
                    "inevitable attack critical hits",
                ),
                break_even_note="~4% less elemental hit damage taken across all 3 elements on top of Inevitable Crits.",
            ),
            source_evidence="data/poe2db_1.0/Hinekoras_Sight.txt:22-23,52-55",
            notes="Ordinary Vaal Orb Corrupted Enchantment (from the 12-mod amulet pool; server-side spawn weights undisclosed).",
        ),
        SpecialVariantCandidate(
            variant_id="hinekora_all_ele_res_8pct",
            display_name="Hinekora's Sight (Corrupted: +8% to all Elemental Resistances)",
            archetypes=("invoker_dagger", "maa_sword"),
            slot="Amulet1",
            item_name="Hinekora's Sight",
            base_name="Stellar Amulet",
            item_class="Amulets",
            rarity="Unique",
            mechanism="ordinary_vaal_enchant",
            currency_used=("Vaal Orb",),
            min_tier="mid",
            added_lines=("+8% to all Elemental Resistances",),
            stat_deltas={"fire_res": 8.0, "cold_res": 8.0, "light_res": 8.0},
            pricing=_deferred_pricing(
                "hinekora_all_ele_res_8pct",
                base_unique_key="Hinekora's Sight",
                required_present_substrings=("to all elemental resistances", "inevitable attack critical hits"),
                break_even_note="Eases Zero Expedition Boons (-45% Ele Res) suffix pressure (24% total Ele Res).",
            ),
            source_evidence="data/poe2db_1.0/Hinekoras_Sight.txt:25-26,52-55",
            notes="Roll 8% in [5, 10] (position 0.60, Mid/Late/Chase legal).",
        ),
        # -------------------------------------------------------------------
        # B. Cultivated Vaal Uniques (Vaal Cultivation Orb on Corrupted Vaal Uniques)
        #    Strictly tracks lost explicit(s), surviving mods & 1.0.0 rules!
        # -------------------------------------------------------------------
        SpecialVariantCandidate(
            variant_id="soul_tether_cult_es_recovery_no_degen",
            display_name="Cultivated Soul Tether (ES Recovery Rate; removes 5% ES/s degen)",
            archetypes=("invoker_dagger", "maa_sword"),
            slot="Belt1",
            item_name="Soul Tether",
            base_name="Long Belt",
            item_class="Belts",
            rarity="Unique",
            mechanism="vaal_cultivation",
            currency_used=("Vaal Orb", "Vaal Cultivation Orb"),
            min_tier="mid",
            added_lines=("13% increased Energy Shield Recovery rate",),
            lost_lines=("You lose 5% of maximum Energy Shield per second",),
            kept_lines=(
                "Has 2 Charm Slots",
                "18% increased Charm Effect Duration",
                "+52 to maximum Energy Shield",
                "+26 to Intelligence",
                "Excess Life Recovery from Leech is applied to Energy Shield",
            ),
            stat_deltas={"inc_es_recovery_rate": 13.0, "soul_tether": 1.0, "es_degen_removed": 1.0},
            pricing=_deferred_pricing(
                "soul_tether_cult_es_recovery_no_degen",
                base_unique_key="Soul Tether",
                required_present_substrings=(
                    "excess life recovery from leech is applied to energy shield",
                    "increased energy shield recovery rate",
                    "to maximum energy shield",
                    "to intelligence",
                ),
                required_absent_substrings=(
                    "lose 5% of maximum energy shield per second",
                    "leech life",
                    "of maximum life per second",
                ),
                break_even_note="Keeps ES Overleech + 2 Charm Slots + 18% Charm Duration while deleting 5% ES/s drain + adding 13% ES Recovery Rate.",
            ),
            source_evidence="data/poe2db_1.0/Soul_Tether.txt:46-115; Vaal_Cultivation_Orb.txt",
            notes="13% in [10, 15] (pos 0.60, Mid/Late/Chase legal). Must prove 'Excess Life Recovery from Leech' is retained.",
        ),
        SpecialVariantCandidate(
            variant_id="soul_tether_cult_regen_to_es_no_degen",
            display_name="Cultivated Soul Tether (Life Regen -> ES; removes 5% ES/s degen)",
            archetypes=("invoker_dagger", "maa_sword"),
            slot="Belt1",
            item_name="Soul Tether",
            base_name="Long Belt",
            item_class="Belts",
            rarity="Unique",
            mechanism="vaal_cultivation",
            currency_used=("Vaal Orb", "Vaal Cultivation Orb"),
            min_tier="mid",
            added_lines=("Life Regeneration is applied to Energy Shield instead",),
            lost_lines=("You lose 5% of maximum Energy Shield per second",),
            kept_lines=(
                "Has 2 Charm Slots",
                "18% increased Charm Effect Duration",
                "+52 to maximum Energy Shield",
                "+26 to Intelligence",
                "Excess Life Recovery from Leech is applied to Energy Shield",
            ),
            stat_deltas={"life_regen_to_es": 1.0, "soul_tether": 1.0, "es_degen_removed": 1.0},
            pricing=_deferred_pricing(
                "soul_tether_cult_regen_to_es_no_degen",
                base_unique_key="Soul Tether",
                required_present_substrings=(
                    "excess life recovery from leech is applied to energy shield",
                    "life regeneration is applied to energy shield instead",
                    "to maximum energy shield",
                    "to intelligence",
                ),
                required_absent_substrings=(
                    "lose 5% of maximum energy shield per second",
                    "leech life",
                    "of maximum life per second",
                ),
                break_even_note="Converts passive/gear Life Regen directly into ES while preserving ES Overleech and removing 5% ES/s drain (caution on Blood Magic MAA).",
            ),
            source_evidence="data/poe2db_1.0/Soul_Tether.txt:46-115; Vaal_Cultivation_Orb.txt",
            notes="Strongest on non-Blood-Magic EV/ES Invoker Dagger; avoid if Blood Magic relies on Life Regen.",
        ),
        SpecialVariantCandidate(
            variant_id="hateforge_cult_25as_no_rage_loss",
            display_name="Cultivated Hateforge (25% Attack Speed; removes 'Lose all Rage at Max')",
            archetypes=("maa_sword",),
            slot="Gloves1",
            item_name="Hateforge",
            base_name="Moulded Mitts",
            item_class="Gloves",
            rarity="Unique",
            mechanism="vaal_cultivation",
            currency_used=("Vaal Orb", "Vaal Cultivation Orb"),
            min_tier="late",
            added_lines=("25% increased Attack Speed",),
            lost_lines=("Lose all Rage on reaching Maximum Rage",),
            kept_lines=(
                "360% increased Armour",
                "Gain 5 Rage on Hit",
                "Gain a random Charge on reaching Maximum Rage, no more than once every 4 seconds",
                "+4 to Maximum Rage",
            ),
            stat_deltas={"inc_as": 25.0, "rage_on_hit": 5.0, "max_rage": 4.0, "rage_loss_removed": 1.0},
            pricing=_deferred_pricing(
                "hateforge_cult_25as_no_rage_loss",
                base_unique_key="Hateforge",
                required_present_substrings=("25% increased attack speed", "rage on hit", "to maximum rage"),
                required_absent_substrings=("lose all rage on reaching maximum rage",),
                break_even_note="Deletes Hateforge's 'Lose all Rage on reaching Maximum Rage' downside while granting +25% global Attack Speed + 5 Rage on Hit + 4 Max Rage.",
            ),
            source_evidence="data/poe2db_1.0/Hateforge.txt; Vaal_Cultivation_Orb.txt",
            notes="Huge MAA Sword contender vs Rare +2 Melee Gloves; loses +2 Melee gem levels & res suffixes so must beat them in sim.",
        ),
        SpecialVariantCandidate(
            variant_id="hateforge_cult_glory_rage_no_rage_loss",
            display_name="Cultivated Hateforge (+9 Max Rage w/ Glory; removes 'Lose all Rage')",
            archetypes=("maa_sword",),
            slot="Gloves1",
            item_name="Hateforge",
            base_name="Moulded Mitts",
            item_class="Gloves",
            rarity="Unique",
            mechanism="vaal_cultivation",
            currency_used=("Vaal Orb", "Vaal Cultivation Orb"),
            min_tier="late",
            added_lines=("+9 maximum Rage if you've used a Skill that Requires Glory in the past 20 seconds",),
            lost_lines=("Lose all Rage on reaching Maximum Rage",),
            kept_lines=(
                "360% increased Armour",
                "Gain 5 Rage on Hit",
                "Gain a random Charge on reaching Maximum Rage, no more than once every 4 seconds",
                "+4 to Maximum Rage",
            ),
            stat_deltas={"glory_max_rage": 9.0, "rage_on_hit": 5.0, "max_rage": 4.0, "rage_loss_removed": 1.0},
            pricing=_deferred_pricing(
                "hateforge_cult_glory_rage_no_rage_loss",
                base_unique_key="Hateforge",
                required_present_substrings=("requires glory", "rage on hit"),
                required_absent_substrings=("lose all rage on reaching maximum rage",),
                break_even_note="Conservative live card roll +9 in [8, 10] (pos 0.50); adds +13 total Max Rage when Glory skill is active.",
            ),
            source_evidence="data/poe2db_1.0/Hateforge.txt:144-150,559-565; Vaal_Cultivation_Orb.txt",
            notes="Priority-1 live PoE2 1.0.0 GGPK datamine & live 1.0.0 Conquerors of Wraeclast Trade2 listing (+8) confirm +(8—10), superseding pre-1.0 0.5.0 patch note (+16-30).",
        ),
        SpecialVariantCandidate(
            variant_id="atziris_acuity_cult_pct_life",
            display_name="Cultivated Atziri's Acuity (8% inc Max Life; keeps 10% Leech & Vaal Pact)",
            archetypes=("maa_sword",),
            slot="Gloves1",
            item_name="Atziri's Acuity",
            base_name="Moulded Mitts",
            item_class="Gloves",
            rarity="Unique",
            mechanism="vaal_cultivation",
            currency_used=("Vaal Orb", "Vaal Cultivation Orb"),
            min_tier="mid",
            added_lines=("8% increased maximum Life",),
            lost_lines=("10% of Physical damage dealt by your Hits causes Blood Loss",),
            kept_lines=(
                "Grants Skill: Level 9 Herald of the Royal Queen",
                "180% increased Armour",
                "+130 to maximum Life",
                "Leech 10% of Physical Attack Damage as Life",
                "Vaal Pact",
            ),
            stat_deltas={"inc_life": 8.0, "flat_life": 130.0, "phys_life_leech": 10.0, "vaal_pact": 1.0},
            pricing=_deferred_pricing(
                "atziris_acuity_cult_pct_life",
                base_unique_key="Atziri's Acuity",
                required_present_substrings=(
                    "increased maximum life",
                    "vaal pact",
                    "leech 10% of physical attack damage as life",
                ),
                required_absent_substrings=("causes blood loss",),
                break_even_note="1.0.0 rework grants Herald of the Royal Queen + Vaal Pact + 10% Phys Life Leech (both protected!) + 130 flat Life + cultivated 8% inc max Life.",
            ),
            source_evidence="data/poe2db_1.0/Atziris_Acuity.txt (0.5.0 & 1.0.0 VH); Vaal_Cultivation_Orb.txt",
            notes="8% in [5, 10] (pos 0.60, Mid/Late/Chase legal). Note Vaal Pact disables Life Regeneration.",
        ),
        SpecialVariantCandidate(
            variant_id="atziris_step_cult_defl_moving_no_pen",
            display_name="Cultivated Atziri's Step (21% Deflection Moving; removes -Deflection penalty)",
            archetypes=("invoker_dagger",),
            slot="Boots1",
            item_name="Atziri's Step",
            base_name="Cinched Boots",
            item_class="Boots",
            rarity="Unique",
            mechanism="vaal_cultivation",
            currency_used=("Vaal Orb", "Vaal Cultivation Orb"),
            min_tier="mid",
            added_lines=("21% increased Deflection Rating while moving",),
            lost_lines=("-9% to amount of Damage Prevented by Deflection",),
            kept_lines=(
                "30% increased Movement Speed",
                "104% increased Evasion Rating",
                "Gain Deflection Rating equal to 52% of Evasion Rating",
                "+88 to maximum Life",
                "Cannot be Light Stunned by Deflected Hits",
            ),
            stat_deltas={
                "inc_ms": 30.0,
                "flat_life": 88.0,
                "ev_to_deflection_pct": 52.0,
                "inc_deflection_while_moving": 21.0,
                "deflection_penalty_removed": 1.0,
            },
            pricing=_deferred_pricing(
                "atziris_step_cult_defl_moving_no_pen",
                base_unique_key="Atziri's Step",
                required_present_substrings=(
                    "deflection rating equal to",
                    "deflection rating while moving",
                    "increased movement speed",
                    "cannot be light stunned by deflected hits",
                ),
                required_absent_substrings=("prevented by deflection",),
                break_even_note="Deletes Atziri's Step's -6..-12% Deflection mitigation penalty while keeping 30% MS, ~540 local EV, +88 Life, and 52% EV->Deflection.",
            ),
            source_evidence="data/poe2db_1.0/Atziris_Step.txt; Vaal_Cultivation_Orb.txt",
            notes="21% in [15, 25] (pos 0.60, Mid/Late/Chase legal). Competes with Rare Boots on EV/Deflection Invoker Dagger.",
        ),
        SpecialVariantCandidate(
            variant_id="atziris_step_cult_flat_ev_no_pen",
            display_name="Cultivated Atziri's Step (+110 Evasion; removes -Deflection penalty)",
            archetypes=("invoker_dagger",),
            slot="Boots1",
            item_name="Atziri's Step",
            base_name="Cinched Boots",
            item_class="Boots",
            rarity="Unique",
            mechanism="vaal_cultivation",
            currency_used=("Vaal Orb", "Vaal Cultivation Orb"),
            min_tier="mid",
            added_lines=("+110 to Evasion Rating",),
            lost_lines=("-9% to amount of Damage Prevented by Deflection",),
            kept_lines=(
                "30% increased Movement Speed",
                "104% increased Evasion Rating",
                "Gain Deflection Rating equal to 52% of Evasion Rating",
                "+88 to maximum Life",
                "Cannot be Light Stunned by Deflected Hits",
            ),
            stat_deltas={
                "inc_ms": 30.0,
                "flat_life": 88.0,
                "ev_to_deflection_pct": 52.0,
                "deflection_penalty_removed": 1.0,
            },
            pricing=_deferred_pricing(
                "atziris_step_cult_flat_ev_no_pen",
                base_unique_key="Atziri's Step",
                required_present_substrings=(
                    "deflection rating equal to",
                    "to evasion rating",
                    "increased movement speed",
                ),
                required_absent_substrings=("prevented by deflection",),
                break_even_note="Adds +110 local flat Evasion (scales with 104% inc EV + 20%Q to ~815 EV boots!) while removing Deflection mitigation penalty.",
            ),
            source_evidence="data/poe2db_1.0/Atziris_Step.txt; Vaal_Cultivation_Orb.txt",
            notes="110 in [50, 150] (pos 0.60, Mid/Late/Chase legal).",
        ),
        SpecialVariantCandidate(
            variant_id="powertread_cult_crit_dmg_pc",
            display_name="Cultivated Powertread (+24% Crit Dmg Bonus on Power Charge Consumed)",
            archetypes=("invoker_dagger",),
            slot="Boots1",
            item_name="Powertread",
            base_name="Hunting Shoes",
            item_class="Boots",
            rarity="Unique",
            mechanism="vaal_cultivation",
            currency_used=("Vaal Orb", "Vaal Cultivation Orb"),
            min_tier="late",
            added_lines=("24% increased Critical Damage Bonus if you've consumed a Power Charge Recently",),
            lost_lines=("+15 to Intelligence",),
            kept_lines=(
                "Grants Skill: Level 9 Power Leylines",
                "18% increased Movement Speed",
                "72% increased Evasion and Energy Shield",
                "+1 to Maximum Power Charges",
                "20% chance when you spawn a Remnant for it to be a Power Charge Remnant instead",
            ),
            stat_deltas={"inc_ms": 18.0, "max_power_charges": 1.0, "inc_crit_dmg_power_charge_recent": 24.0},
            pricing=_deferred_pricing(
                "powertread_cult_crit_dmg_pc",
                base_unique_key="Powertread",
                required_present_substrings=(
                    "critical damage bonus if you've consumed a power charge",
                    "increased movement speed",
                    "+1 to maximum power charges",
                ),
                break_even_note="1.0.0 Powertread grants Power Leylines + +1 Max Power Charge; negative-reduced cultivated roll grants +24% (Late pos 0.70) to +36% (Chase pos 0.80) inc Crit Damage Bonus.",
            ),
            source_evidence="data/poe2db_1.0/Powertread.txt:57-85 (1.0.0 VH); Vaal_Cultivation_Orb.txt",
            notes="On [-60, 60]% reduced, -24% reduced (= +24% increased) is roll position 0.70 (Late cap); Chase builder scales up to 36% (pos 0.80).",
        ),
        SpecialVariantCandidate(
            variant_id="constricting_command_cult_surrounded_atk",
            display_name="Cultivated Constricting Command (+24% Attack Damage while Surrounded)",
            archetypes=("maa_sword", "invoker_dagger"),
            slot="Helm1",
            item_name="Constricting Command",
            base_name="Viper Cap",
            item_class="Helmets",
            rarity="Unique",
            mechanism="vaal_cultivation",
            currency_used=("Vaal Orb", "Vaal Cultivation Orb"),
            min_tier="chase",
            added_lines=("24% increased Attack Damage while Surrounded",),
            lost_lines=("10 Life Regeneration per second",),
            kept_lines=(
                "+104 to maximum Life",
                "+13 to all Attributes",
                "Require 3 fewer enemies to be Surrounded",
            ),
            stat_deltas={
                "flat_life": 104.0,
                "str": 13.0,
                "dex": 13.0,
                "int": 13.0,
                "surrounded_fewer_enemies": 3.0,
                "inc_attack_dmg_surrounded": 24.0,
            },
            pricing=_deferred_pricing(
                "constricting_command_cult_surrounded_atk",
                base_unique_key="Constricting Command",
                required_present_substrings=("attack damage while surrounded", "fewer enemies to be surrounded"),
                break_even_note="Keeps 'Require 3 fewer enemies to be Surrounded' + adds +24% Attack Damage while Surrounded (pos 0.80 on [-40, 40]).",
            ),
            source_evidence="data/poe2db_1.0/Constricting_Command.txt; Vaal_Cultivation_Orb.txt",
            notes="24% increased = -24% reduced on [-40, 40] (roll pos 0.80 -> Chase cap; use 16% for Late).",
        ),
        SpecialVariantCandidate(
            variant_id="zerphis_serape_cult_boss_soul_eater",
            display_name="Cultivated Zerphi's Serape (Boss Soul Eater on Hit; 1.0 Reckoner Jacket)",
            archetypes=("invoker_dagger", "maa_sword"),
            slot="BodyArmour1",
            item_name="Zerphi's Serape",
            base_name="Reckoner Jacket",
            item_class="Body Armours",
            rarity="Unique",
            mechanism="vaal_cultivation",
            currency_used=("Vaal Orb", "Vaal Cultivation Orb"),
            min_tier="late",
            added_lines=("Eat a Soul when you Hit a Unique Enemy, no more than once every 0.5 seconds",),
            lost_lines=("25% less Life Regeneration Rate",),
            kept_lines=(
                "252% increased Evasion and Energy Shield",
                "Lose 1% of maximum Life per second while you have a Soul",
                "Life Regeneration can Overflow Maximum Life",
                "3% increased Life Regeneration rate per Soul",
                "Soul Eater",
            ),
            stat_deltas={"soul_eater": 1.0, "boss_soul_eater": 1.0, "life_regen_overflow": 1.0},
            pricing=_deferred_pricing(
                "zerphis_serape_cult_boss_soul_eater",
                base_unique_key="Zerphi's Serape",
                required_present_substrings=("soul eater", "eat a soul when you hit a unique enemy"),
                break_even_note="Enables Soul Eater stacks directly on Pinnacle Bosses (1 Soul per 0.5s on Hit) on a ~985 EV / ~304 ES Reckoner Jacket with Tailwind on Stealth.",
            ),
            source_evidence="data/poe2db_1.0/Zerphis_Serape.txt (1.0.0 VH); Vaal_Cultivation_Orb.txt",
            notes="1.0.0 rework on Reckoner Jacket (EV 234, ES 72, Tailwind on Stealth). Must preserve 'Soul Eater' explicit!",
        ),
        SpecialVariantCandidate(
            variant_id="atziris_splendour_cult_cost_eff",
            display_name="Cultivated Atziri's Splendour (16% Cost Efficiency; 6 Soul-Core-Only Sockets)",
            archetypes=("invoker_dagger", "maa_sword"),
            slot="BodyArmour1",
            item_name="Atziri's Splendour",
            base_name="Sacrificial Regalia",
            item_class="Body Armours",
            rarity="Unique",
            mechanism="vaal_cultivation",
            currency_used=("Vaal Orb", "Vaal Cultivation Orb"),
            min_tier="late",
            added_lines=("16% increased Cost Efficiency",),
            lost_lines=("Has no Attribute Requirements",),
            kept_lines=(
                "Only Soul Cores can be Socketed in this item",
                "104% increased Armour, Evasion and Energy Shield",
                "+16% to all Elemental Resistances",
                "Skills from Corrupted Gems have 50% of Mana Costs Converted to Life Costs",
                "This item gains bonuses from Socketed Soul Cores as though it was also a Helmet",
                "Has 6 Augment Sockets (Hidden)",
            ),
            stat_deltas={
                "cost_efficiency": 16.0,
                "fire_res": 16.0,
                "cold_res": 16.0,
                "light_res": 16.0,
                "corrupted_gem_lv": 1.0,
            },
            pricing=_deferred_pricing(
                "atziris_splendour_cult_cost_eff",
                base_unique_key="Atziri's Splendour",
                required_present_substrings=("increased cost efficiency", "only soul cores can be socketed"),
                required_absent_substrings=("has no attribute requirements",),
                break_even_note="6 Soul-Core-only sockets + +1 Corrupted Skill Gems + cultivated 16% Cost Efficiency (loses 'Has no Attribute Requirements' -> 72 Str/Dex/Int).",
            ),
            source_evidence="data/poe2db_1.0/Atziris_Splendour.txt:58-93; Vaal_Cultivation_Orb.txt",
            notes="16% in [10, 20] (pos 0.60). Only Soul Cores can be socketed (max 6).",
        ),
        SpecialVariantCandidate(
            variant_id="atziris_splendour_cult_soul_core_effect",
            display_name="Cultivated Atziri's Splendour (16% Soul Core Effect; 6 Soul-Core-Only Sockets)",
            archetypes=("invoker_dagger", "maa_sword"),
            slot="BodyArmour1",
            item_name="Atziri's Splendour",
            base_name="Sacrificial Regalia",
            item_class="Body Armours",
            rarity="Unique",
            mechanism="vaal_cultivation",
            currency_used=("Vaal Orb", "Vaal Cultivation Orb"),
            min_tier="late",
            added_lines=("16% increased effect of Socketed Soul Cores",),
            lost_lines=("Has no Attribute Requirements",),
            kept_lines=(
                "Only Soul Cores can be Socketed in this item",
                "104% increased Armour, Evasion and Energy Shield",
                "+16% to all Elemental Resistances",
                "Skills from Corrupted Gems have 50% of Mana Costs Converted to Life Costs",
                "This item gains bonuses from Socketed Soul Cores as though it was also a Helmet",
                "Has 6 Augment Sockets (Hidden)",
            ),
            stat_deltas={
                "soul_core_effect_pct": 16.0,
                "fire_res": 16.0,
                "cold_res": 16.0,
                "light_res": 16.0,
                "corrupted_gem_lv": 1.0,
            },
            pricing=_deferred_pricing(
                "atziris_splendour_cult_soul_core_effect",
                base_unique_key="Atziri's Splendour",
                required_present_substrings=("effect of socketed soul cores", "only soul cores can be socketed"),
                required_absent_substrings=("has no attribute requirements",),
                break_even_note="Amplifies all 6 socketed Soul Cores by 1.16x (e.g. 6x Soul Core of Tacati = 6x15 = +90% Chaos Res!).",
            ),
            source_evidence="data/poe2db_1.0/Atziris_Splendour.txt:58-93; Vaal_Cultivation_Orb.txt",
            notes="16% in [10, 20] (pos 0.60). Only Soul Cores can be socketed (max 6); restores 72 Str/Dex/Int reqs.",
        ),
        SpecialVariantCandidate(
            variant_id="idle_hands_cult_mana_leech",
            display_name="Cultivated Idle Hands (5% Phys Attack Mana Leech)",
            archetypes=("invoker_dagger",),
            slot="Gloves1",
            item_name="Idle Hands",
            base_name="Sectioned Bracers",
            item_class="Gloves",
            rarity="Unique",
            mechanism="vaal_cultivation",
            currency_used=("Vaal Orb", "Vaal Cultivation Orb"),
            min_tier="mid",
            added_lines=("Leech 5% of Physical Attack Damage as Mana",),
            lost_lines=("+20 to Intelligence",),
            kept_lines=(
                "Grants Skill: Level 8 Idle Hands",
                "+40 to Evasion Rating",
                "+40 to maximum Energy Shield",
                "You count as on Full Mana while at 90% of maximum Mana or above",
                "12% increased Skill Speed while on Full Mana",
            ),
            stat_deltas={"phys_mana_leech": 5.0, "inc_skill_speed_full_mana": 12.0},
            pricing=_deferred_pricing(
                "idle_hands_cult_mana_leech",
                base_unique_key="Idle Hands",
                required_present_substrings=("physical attack damage as mana", "full mana"),
                break_even_note="1.0.0 Idle Hands (Level 8 Idle Hands + 12% Skill Speed on Full Mana) + cultivated 5% Phys Mana Leech; trades off +2 Melee Rare Gloves.",
            ),
            source_evidence="data/poe2db_1.0/Idle_Hands.txt (1.0.0 VH); Vaal_Cultivation_Orb.txt",
            notes="5% in [4, 6] (pos 0.50).",
        ),
        SpecialVariantCandidate(
            variant_id="the_adorned_cult_rare_jewels",
            display_name="Cultivated The Adorned (21% Corrupted Rare Jewel Effect; 1.0.0)",
            archetypes=("invoker_dagger", "maa_sword"),
            slot="Jewel",
            item_name="The Adorned",
            base_name="Diamond",
            item_class="Jewels",
            rarity="Unique",
            mechanism="vaal_cultivation",
            currency_used=("Vaal Orb", "Vaal Cultivation Orb"),
            min_tier="chase",
            added_lines=("21% increased Effect of Jewel Socket Passive Skills containing Corrupted Rare Jewels",),
            lost_lines=("70% increased Effect of Jewel Socket Passive Skills containing Corrupted Magic Jewels",),
            kept_lines=(),
            stat_deltas={"adorned_corrupted_rare_jewel_eff_pct": 21.0},
            pricing=_deferred_pricing(
                "the_adorned_cult_rare_jewels",
                base_unique_key="The Adorned",
                required_present_substrings=("containing corrupted rare jewels",),
                required_absent_substrings=("containing corrupted magic jewels",),
                break_even_note="1.0.0 nerfed Rare Jewel scaling to 3–29% (21% = pos 0.69); competes against 1 Jewel Socket slot + requires all other Rare Jewels to be Corrupted.",
            ),
            source_evidence="data/poe2db_1.0/The_Adorned.txt (1.0.0 VH); Vaal_Cultivation_Orb.txt",
            notes="Limited to: 1. Must beat a 3-mod Rare Jewel or Unique Jewel in that socket.",
        ),
        # -------------------------------------------------------------------
        # C. Ordinary Corrupted Enchantments on Other Build-Core Non-Vaal Uniques
        # -------------------------------------------------------------------
        SpecialVariantCandidate(
            variant_id="fidelio_vaal_spirit_26",
            display_name="Fidelio (Corrupted: +26 to Spirit)",
            archetypes=("invoker_dagger",),
            slot="Helm1",
            item_name="Fidelio",
            base_name="Shaded Mask",
            item_class="Helmets",
            rarity="Unique",
            mechanism="ordinary_vaal_enchant",
            currency_used=("Vaal Orb",),
            min_tier="mid",
            added_lines=("+26 to Spirit",),
            stat_deltas={"spirit": 26.0},
            pricing=_deferred_pricing(
                "fidelio_vaal_spirit_26",
                base_unique_key="Fidelio",
                required_present_substrings=("to spirit",),
                break_even_note="Unlocks extra Spirit buff/Herald on non-Lead-Me-Through-Grace Invoker (stripped if Lead Me Through Grace is allocated!).",
            ),
            source_evidence="data/poe2db_1.0/Fidelio.txt",
            notes="26 in [20, 30] (pos 0.60). Worthless with Lead Me Through Grace (CannotGainSpiritFromEquipment).",
        ),
        SpecialVariantCandidate(
            variant_id="fidelio_vaal_power_charge",
            display_name="Fidelio (Corrupted: +1 to Maximum Power Charges)",
            archetypes=("invoker_dagger",),
            slot="Helm1",
            item_name="Fidelio",
            base_name="Shaded Mask",
            item_class="Helmets",
            rarity="Unique",
            mechanism="ordinary_vaal_enchant",
            currency_used=("Vaal Orb",),
            min_tier="mid",
            added_lines=("+1 to Maximum Power Charges",),
            stat_deltas={"max_power_charges": 1.0},
            pricing=_deferred_pricing(
                "fidelio_vaal_power_charge",
                base_unique_key="Fidelio",
                required_present_substrings=("maximum power charges",),
                break_even_note="+1 Maximum Power Charge on Fidelio (synergizes with Power Charge Invoker scaling).",
            ),
            source_evidence="data/poe2db_1.0/Fidelio.txt",
            notes="Ordinary Vaal Orb Corrupted Enchantment (1 of 9 Helm enchants).",
        ),
        SpecialVariantCandidate(
            variant_id="blood_price_vaal_spirit_26",
            display_name="Blood Price (Corrupted: +26 to Spirit)",
            archetypes=("maa_sword",),
            slot="Helm1",
            item_name="Blood Price",
            base_name="Fierce Greathelm",
            item_class="Helmets",
            rarity="Unique",
            mechanism="ordinary_vaal_enchant",
            currency_used=("Vaal Orb",),
            min_tier="mid",
            added_lines=("+26 to Spirit",),
            stat_deltas={"spirit": 26.0},
            pricing=_deferred_pricing(
                "blood_price_vaal_spirit_26",
                base_unique_key="Blood Price",
                required_present_substrings=("to spirit",),
                break_even_note="Adds +26 Spirit directly to MAA Sword's core Blood Price helm (frees Spirit pressure for War Banner / Berserk / Heralds).",
            ),
            source_evidence="data/poe2db_1.0/Blood_Price.txt",
            notes="26 in [20, 30] (pos 0.60, Mid/Late/Chase legal).",
        ),
        SpecialVariantCandidate(
            variant_id="blood_price_vaal_max_cold_res_2",
            display_name="Blood Price (Corrupted: +2% to Maximum Cold Resistance)",
            archetypes=("maa_sword",),
            slot="Helm1",
            item_name="Blood Price",
            base_name="Fierce Greathelm",
            item_class="Helmets",
            rarity="Unique",
            mechanism="ordinary_vaal_enchant",
            currency_used=("Vaal Orb",),
            min_tier="mid",
            added_lines=("+2% to Maximum Cold Resistance",),
            stat_deltas={"max_cold_res": 2.0},
            pricing=_deferred_pricing(
                "blood_price_vaal_max_cold_res_2",
                base_unique_key="Blood Price",
                required_present_substrings=("maximum cold resistance",),
                break_even_note="Adds +2% Max Cold Res on Blood Price (2 in [1, 3], pos 0.50).",
            ),
            source_evidence="data/poe2db_1.0/Blood_Price.txt",
            notes="Ordinary Vaal Orb Corrupted Enchantment (1 of 9 Helm enchants).",
        ),
        SpecialVariantCandidate(
            variant_id="sorrowshroud_vaal_max_ele_res_1pct",
            display_name="Sorrowshroud (Corrupted: +1% to all Max Elemental Resistances)",
            archetypes=("invoker_dagger",),
            slot="BodyArmour1",
            item_name="Sorrowshroud",
            base_name="Ascetic Garb",
            item_class="Body Armours",
            rarity="Unique",
            mechanism="ordinary_vaal_enchant",
            currency_used=("Vaal Orb",),
            min_tier="late",
            added_lines=("+1% to all Maximum Elemental Resistances",),
            stat_deltas={"max_fire_res": 1.0, "max_cold_res": 1.0, "max_light_res": 1.0},
            pricing=_deferred_pricing(
                "sorrowshroud_vaal_max_ele_res_1pct",
                base_unique_key="Sorrowshroud",
                required_present_substrings=("+1% to all maximum elemental resistances",),
                break_even_note="Adds +1% all Max Ele Res to Sorrowshroud (mutually exclusive with 3rd Augment Socket).",
            ),
            source_evidence="data/poe2db_1.0/Sorrowshroud.txt",
            notes="Ordinary Vaal Orb Corrupted Enchantment (1 of 9 Body enchants).",
        ),
        SpecialVariantCandidate(
            variant_id="cloak_of_flame_vaal_max_ele_res_1pct",
            display_name="Cloak of Flame (Corrupted: +1% to all Max Elemental Resistances)",
            archetypes=("maa_sword", "invoker_dagger"),
            slot="BodyArmour1",
            item_name="Cloak of Flame",
            base_name="Silk Robe",
            item_class="Body Armours",
            rarity="Unique",
            mechanism="ordinary_vaal_enchant",
            currency_used=("Vaal Orb",),
            min_tier="mid",
            added_lines=("+1% to all Maximum Elemental Resistances",),
            stat_deltas={"max_fire_res": 1.0, "max_cold_res": 1.0, "max_light_res": 1.0},
            pricing=_deferred_pricing(
                "cloak_of_flame_vaal_max_ele_res_1pct",
                base_unique_key="Cloak of Flame",
                required_present_substrings=("+1% to all maximum elemental resistances",),
                break_even_note="Directly amplifies Cloak of Flame's 50% Phys taken as Fire mitigation via +1% Max Fire/Cold/Light Res.",
            ),
            source_evidence="data/poe2db_1.0/Cloak_of_Flame.txt",
            notes="Ordinary Vaal Orb Corrupted Enchantment (1 of 9 Body enchants).",
        ),
        SpecialVariantCandidate(
            variant_id="mageblood_vaal_endurance_charge",
            display_name="Mageblood (Corrupted: +1 to Maximum Endurance Charges)",
            archetypes=("invoker_dagger", "maa_sword"),
            slot="Belt1",
            item_name="Mageblood",
            base_name="Utility Belt",
            item_class="Belts",
            rarity="Unique",
            mechanism="ordinary_vaal_enchant",
            currency_used=("Vaal Orb",),
            min_tier="chase",
            added_lines=("+1 to Maximum Endurance Charges",),
            stat_deltas={"max_endurance_charges": 1.0},
            pricing=_deferred_pricing(
                "mageblood_vaal_endurance_charge",
                base_unique_key="Mageblood",
                required_present_substrings=("maximum endurance charges",),
                break_even_note="Chase-only corruption on 250+ Div Mageblood; unpriced for exact 40% dup + 2-charm rolls.",
            ),
            source_evidence="data/poe2db_1.0/Mageblood.txt",
            notes="Ordinary Vaal Orb Corrupted Enchantment (1 of 12 Belt enchants).",
        ),
        SpecialVariantCandidate(
            variant_id="agnar_vaal_as_7pct",
            display_name="Agnar (Corrupted: 7% increased Attack Speed)",
            archetypes=("maa_sword",),
            slot="Weapon2",
            item_name="Agnar",
            base_name="Vampiric Longsword",
            item_class="Two Hand Swords",
            rarity="Unique",
            mechanism="ordinary_vaal_enchant",
            currency_used=("Vaal Orb",),
            min_tier="late",
            added_lines=("7% increased Attack Speed",),
            stat_deltas={"local_aps_pct": 7.0},
            pricing=_deferred_pricing(
                "agnar_vaal_as_7pct",
                base_unique_key="Agnar",
                required_present_substrings=("increased attack speed",),
                break_even_note="Local 7% increased Attack Speed directly multiplies Agnar's Cold-per-level DPS (7 in [6, 8], pos 0.50).",
            ),
            source_evidence="data/poe2db_1.0/Agnar.txt",
            notes="Ordinary Vaal Orb Corrupted Enchantment (1 of 12 2H Sword enchants).",
        ),
        # -------------------------------------------------------------------
        # D. Rare Item Special Currency Variants (Ordinary Vaal, Orbs of Sacrifice,
        #    Vaal Infusers, Omen of Sanctification)
        #    Explicitly unpriced_what_if (underlying 5-6 mod rare base dependent);
        #    NEVER invented prices or guessed probabilities!
        # -------------------------------------------------------------------
        SpecialVariantCandidate(
            variant_id="rare_gloves_vaal_plus1_melee",
            display_name="Rare Gloves (Corrupted: +1 to Level of all Melee Skills)",
            archetypes=("invoker_dagger", "maa_sword"),
            slot="Gloves1",
            item_name="Rare Gloves",
            base_name="Secured Wraps",
            item_class="Gloves",
            rarity="Rare",
            mechanism="ordinary_vaal_enchant",
            currency_used=("Vaal Orb",),
            min_tier="late",
            added_lines=("+1 to Level of all Melee Skills",),
            stat_deltas={"melee_gem_lv": 1.0},
            pricing=_deferred_pricing(
                "rare_gloves_vaal_plus1_melee",
                break_even_note="Stacks with explicit +2 Melee Skills suffix for +3 Melee Gloves (1 of 9 Gloves enchants).",
            ),
            source_evidence="data/poe2db_1.0/Gloves.txt",
            notes="Unpriced what-if (price depends on underlying rare gloves); use compute_break_even_threshold in optimizer.",
        ),
        SpecialVariantCandidate(
            variant_id="rare_gloves_kopec_plus2_melee",
            display_name="Rare Gloves (Kopec's Sacrifice: +2 Melee Skills, replaces +1 Melee & -1 explicit)",
            archetypes=("invoker_dagger", "maa_sword"),
            slot="Gloves1",
            item_name="Rare Gloves",
            base_name="Secured Wraps",
            item_class="Gloves",
            rarity="Rare",
            mechanism="orb_of_sacrifice",
            currency_used=("Vaal Orb", "Kopec's Orb of Sacrifice"),
            min_tier="chase",
            added_lines=("+2 to Level of all Melee Skills",),
            predecessor_enchant="+1 to Level of all Melee Skills",
            stat_deltas={"melee_gem_lv": 2.0, "rare_explicit_slots_delta": -1.0},
            pricing=_deferred_pricing(
                "rare_gloves_kopec_plus2_melee",
                break_even_note="Upgrades/replaces +1 -> +2 Melee Skills enchant (+4 Melee Gloves total!) while removing 1 explicit affix (5-mod rare).",
            ),
            source_evidence="data/poe2db_1.0/Kopecs_Orb_of_Sacrifice.txt",
            notes="Rare Gloves ONLY (illegal on Uniques). Requires existing '+1 to Level of all Melee Skills' corrupted enchant.",
        ),
        SpecialVariantCandidate(
            variant_id="rare_amulet_vaal_mana_leech_2pct",
            display_name="Rare Amulet (Corrupted: 2% Phys Attack Mana Leech)",
            archetypes=("invoker_dagger", "maa_sword"),
            slot="Amulet1",
            item_name="Rare Amulet",
            base_name="Solar Amulet",
            item_class="Amulets",
            rarity="Rare",
            mechanism="ordinary_vaal_enchant",
            currency_used=("Vaal Orb",),
            min_tier="mid",
            added_lines=("Leech 2% of Physical Attack Damage as Mana",),
            stat_deltas={"phys_mana_leech": 2.0},
            pricing=_deferred_pricing(
                "rare_amulet_vaal_mana_leech_2pct",
                break_even_note="Alternative to Hinekora's Sight when running a Rare Solar/Amber Amulet (+Spirit/+Melee/+Crit).",
            ),
            source_evidence="data/poe2db_1.0/Hinekoras_Sight.txt:15-20; Vaal_Orb.txt",
            notes="Unpriced what-if (rare base dependent).",
        ),
        SpecialVariantCandidate(
            variant_id="rare_amulet_vaal_plus1_all_skills",
            display_name="Rare Amulet (Corrupted: +1 to Level of all Skills)",
            archetypes=("invoker_dagger", "maa_sword"),
            slot="Amulet1",
            item_name="Rare Amulet",
            base_name="Solar Amulet",
            item_class="Amulets",
            rarity="Rare",
            mechanism="ordinary_vaal_enchant",
            currency_used=("Vaal Orb",),
            min_tier="late",
            added_lines=("+1 to Level of all Skills",),
            stat_deltas={"all_gem_lv": 1.0},
            pricing=_deferred_pricing(
                "rare_amulet_vaal_plus1_all_skills",
                break_even_note="Predecessor enchant on Rare Amulet for Kamasa's Orb of Sacrifice (+2 to Level of all Skills).",
            ),
            source_evidence="data/poe2db_1.0/Hinekoras_Sight.txt:31-32; Vaal_Orb.txt",
            notes="Unpriced what-if (rare base dependent).",
        ),
        SpecialVariantCandidate(
            variant_id="rare_amulet_kamasa_plus2_all_skills",
            display_name="Rare Amulet (Kamasa's Sacrifice: +2 all Skills, replaces +1 & -1 explicit)",
            archetypes=("invoker_dagger", "maa_sword"),
            slot="Amulet1",
            item_name="Rare Amulet",
            base_name="Solar Amulet",
            item_class="Amulets",
            rarity="Rare",
            mechanism="orb_of_sacrifice",
            currency_used=("Vaal Orb", "Kamasa's Orb of Sacrifice"),
            min_tier="chase",
            added_lines=("+2 to Level of all Skills",),
            predecessor_enchant="+1 to Level of all Skills",
            stat_deltas={"all_gem_lv": 2.0, "rare_explicit_slots_delta": -1.0},
            pricing=_deferred_pricing(
                "rare_amulet_kamasa_plus2_all_skills",
                break_even_note="Upgrades/replaces +1 -> +2 to Level of all Skills on a 5-mod Rare Solar Amulet (illegal on Hinekora's Sight!).",
            ),
            source_evidence="data/poe2db_1.0/Kamasas_Orb_of_Sacrifice.txt",
            notes="Rare Amulet ONLY (illegal on Uniques). Requires existing '+1 to Level of all Skills' corrupted enchant.",
        ),
        SpecialVariantCandidate(
            variant_id="rare_helm_vaal_spirit_26",
            display_name="Rare Helmet (Corrupted: +26 to Spirit)",
            archetypes=("invoker_dagger", "maa_sword"),
            slot="Helm1",
            item_name="Rare Helmet",
            base_name="Ancestral Tiara",
            item_class="Helmets",
            rarity="Rare",
            mechanism="ordinary_vaal_enchant",
            currency_used=("Vaal Orb",),
            min_tier="late",
            added_lines=("+26 to Spirit",),
            stat_deltas={"spirit": 26.0},
            pricing=_deferred_pricing(
                "rare_helm_vaal_spirit_26",
                break_even_note="+26 Spirit on Rare Helm (only valuable when Lead Me Through Grace is NOT allocated).",
            ),
            source_evidence="data/poe2db_1.0/Helmets.txt",
            notes="26 in [20, 30] (pos 0.60).",
        ),
        SpecialVariantCandidate(
            variant_id="rare_helm_kopec_spirit_46",
            display_name="Rare Helmet (Kopec's Sacrifice: +46 Spirit, replaces +Spirit & -1 explicit)",
            archetypes=("invoker_dagger", "maa_sword"),
            slot="Helm1",
            item_name="Rare Helmet",
            base_name="Ancestral Tiara",
            item_class="Helmets",
            rarity="Rare",
            mechanism="orb_of_sacrifice",
            currency_used=("Vaal Orb", "Kopec's Orb of Sacrifice"),
            min_tier="chase",
            added_lines=("+46 to Spirit",),
            predecessor_enchant="+(20—30) to Spirit",
            stat_deltas={"spirit": 46.0, "rare_explicit_slots_delta": -1.0},
            pricing=_deferred_pricing(
                "rare_helm_kopec_spirit_46",
                break_even_note="Upgrades/replaces Helm +20-30 Spirit enchant to +46 Spirit (46 in [40, 50], pos 0.60) on a 5-mod Rare Helm.",
            ),
            source_evidence="data/poe2db_1.0/Kopecs_Orb_of_Sacrifice.txt",
            notes="Rare Helmet ONLY; requires existing '+(20—30) to Spirit' corrupted enchant; stripped if Lead Me Through Grace is allocated.",
        ),
        SpecialVariantCandidate(
            variant_id="rare_ring_vaal_skill_speed_5pct",
            display_name="Rare Ring (Corrupted: 5% increased Skill Speed)",
            archetypes=("invoker_dagger", "maa_sword"),
            slot="Ring1",
            item_name="Rare Ring",
            base_name="Prismatic Ring",
            item_class="Rings",
            rarity="Rare",
            mechanism="ordinary_vaal_enchant",
            currency_used=("Vaal Orb",),
            min_tier="late",
            added_lines=("5% increased Skill Speed",),
            stat_deltas={"inc_skill_speed": 5.0},
            pricing=_deferred_pricing(
                "rare_ring_vaal_skill_speed_5pct",
                break_even_note="5% Skill Speed (reflected by Kalandra's Touch to 10% total if on mirrored ring!).",
            ),
            source_evidence="data/poe2db_1.0/Rings.txt",
            notes="5% in [4, 6] (pos 0.50).",
        ),
        SpecialVariantCandidate(
            variant_id="rare_ring_vaal_crit_dmg_18pct",
            display_name="Rare Ring (Corrupted: 18% increased Critical Damage Bonus)",
            archetypes=("invoker_dagger", "maa_sword"),
            slot="Ring1",
            item_name="Rare Ring",
            base_name="Prismatic Ring",
            item_class="Rings",
            rarity="Rare",
            mechanism="ordinary_vaal_enchant",
            currency_used=("Vaal Orb",),
            min_tier="late",
            added_lines=("18% increased Critical Damage Bonus",),
            stat_deltas={"inc_crit_dmg": 18.0},
            pricing=_deferred_pricing(
                "rare_ring_vaal_crit_dmg_18pct",
                break_even_note="18% Crit Damage Bonus (reflected by Kalandra's Touch to 36% total on Inevitable Crit Hinekora builds!).",
            ),
            source_evidence="data/poe2db_1.0/Rings.txt",
            notes="18% in [15, 20] (pos 0.60).",
        ),
        SpecialVariantCandidate(
            variant_id="rare_dagger_infuser_26q",
            display_name="Rare Dagger (Vaal Blacksmith's Infuser: 26% Quality)",
            archetypes=("invoker_dagger",),
            slot="Weapon1",
            item_name="Rare Dagger",
            base_name="Honed Dagger",
            item_class="Daggers",
            rarity="Rare",
            mechanism="vaal_quality_infuser",
            currency_used=("Vaal Blacksmith's Infuser",),
            min_tier="late",
            added_lines=(),
            stat_deltas={"quality_delta": 6.0},
            quality_override=26,
            pricing=_deferred_pricing(
                "rare_dagger_infuser_26q",
                break_even_note="26% Quality (pos 0.60 on [20, 30]) multiplies local weapon phys DPS by 1.26/1.20 = +5.0% MORE weapon phys DPS.",
            ),
            source_evidence="data/poe2db_1.0/Vaal_Blacksmiths_Infuser.txt",
            notes="Requires 20% quality uncorrupted Dagger.",
        ),
        SpecialVariantCandidate(
            variant_id="rare_dagger_vaal_extra_socket",
            display_name="Rare Dagger (Corrupted: +1 Augment Socket)",
            archetypes=("invoker_dagger",),
            slot="Weapon1",
            item_name="Rare Dagger",
            base_name="Honed Dagger",
            item_class="Daggers",
            rarity="Rare",
            mechanism="ordinary_vaal_socket",
            currency_used=("Vaal Orb",),
            min_tier="late",
            added_lines=(),
            stat_deltas={"extra_sockets": 1.0},
            extra_sockets=1,
            pricing=_deferred_pricing(
                "rare_dagger_vaal_extra_socket",
                break_even_note="Adds an extra Dagger augment socket (e.g. +20% local phys Iron Rune); mutually exclusive with Corrupted Enchantment.",
            ),
            source_evidence="data/poe2db_1.0/Vaal_Orb.txt",
            notes="Mutually exclusive with Corrupted Enchantment without Architect's Orb.",
        ),
        SpecialVariantCandidate(
            variant_id="rare_sword_infuser_26q",
            display_name="Rare 2H Sword (Vaal Blacksmith's Infuser: 26% Quality)",
            archetypes=("maa_sword",),
            slot="Weapon2",
            item_name="Rare Greatsword",
            base_name="Greatsword",
            item_class="Two Hand Swords",
            rarity="Rare",
            mechanism="vaal_quality_infuser",
            currency_used=("Vaal Blacksmith's Infuser",),
            min_tier="late",
            added_lines=(),
            stat_deltas={"quality_delta": 6.0},
            quality_override=26,
            pricing=_deferred_pricing(
                "rare_sword_infuser_26q",
                break_even_note="26% Quality multiplies local Greatsword phys DPS by 1.26/1.20 = +5.0% MORE weapon phys DPS.",
            ),
            source_evidence="data/poe2db_1.0/Vaal_Blacksmiths_Infuser.txt",
            notes="Requires 20% quality uncorrupted Two Hand Sword.",
        ),
        SpecialVariantCandidate(
            variant_id="rare_sword_vaal_phys_21pct",
            display_name="Rare 2H Sword (Corrupted: 21% increased Physical Damage)",
            archetypes=("maa_sword",),
            slot="Weapon2",
            item_name="Rare Greatsword",
            base_name="Greatsword",
            item_class="Two Hand Swords",
            rarity="Rare",
            mechanism="ordinary_vaal_enchant",
            currency_used=("Vaal Orb",),
            min_tier="late",
            added_lines=("21% increased Physical Damage",),
            stat_deltas={"local_phys_pct": 21.0},
            pricing=_deferred_pricing(
                "rare_sword_vaal_phys_21pct",
                break_even_note="Predecessor enchant on Rare 2H Sword for Yaomac's Orb of Sacrifice (40–60% local Phys).",
            ),
            source_evidence="data/poe2db_1.0/Two_Hand_Swords.txt",
            notes="21% in [15, 25] (pos 0.60).",
        ),
        SpecialVariantCandidate(
            variant_id="rare_sword_yaomac_phys_52pct",
            display_name="Rare 2H Sword (Yaomac's Sacrifice: 52% Local Phys, replaces 15-25% Phys & -1 explicit)",
            archetypes=("maa_sword",),
            slot="Weapon2",
            item_name="Rare Greatsword",
            base_name="Greatsword",
            item_class="Two Hand Swords",
            rarity="Rare",
            mechanism="orb_of_sacrifice",
            currency_used=("Vaal Orb", "Yaomac's Orb of Sacrifice"),
            min_tier="chase",
            added_lines=("52% increased Physical Damage",),
            predecessor_enchant="(15—25)% increased Physical Damage",
            stat_deltas={"local_phys_pct": 52.0, "rare_explicit_slots_delta": -1.0},
            pricing=_deferred_pricing(
                "rare_sword_yaomac_phys_52pct",
                break_even_note="Upgrades/replaces 15–25% -> 40–60% local Physical Damage enchant (52% = pos 0.60) while removing 1 explicit affix.",
            ),
            source_evidence="data/poe2db_1.0/Yaomacs_Orb_of_Sacrifice.txt",
            notes="Rare Two Hand Sword ONLY (illegal on Agnar / Oro's Sacrifice).",
        ),
        SpecialVariantCandidate(
            variant_id="rare_body_infuser_26q",
            display_name="Rare Body Armour (Vaal Armourer's Infuser: 26% Quality)",
            archetypes=("invoker_dagger", "maa_sword"),
            slot="BodyArmour1",
            item_name="Rare Body Armour",
            base_name="Assassin Garb",
            item_class="Body Armours",
            rarity="Rare",
            mechanism="vaal_quality_infuser",
            currency_used=("Vaal Armourer's Infuser",),
            min_tier="late",
            added_lines=(),
            stat_deltas={"quality_delta": 6.0},
            quality_override=26,
            pricing=_deferred_pricing(
                "rare_body_infuser_26q",
                break_even_note="26% Quality multiplies local Body Armour EV/ES/Armour by 1.26/1.20 = +5.0% MORE local defences (also scales Lead Me Through Grace Spirit!).",
            ),
            source_evidence="data/poe2db_1.0/Vaal_Armourers_Infuser.txt",
            notes="Requires 20% quality uncorrupted Body Armour.",
        ),
        SpecialVariantCandidate(
            variant_id="rare_dagger_sanctified_108",
            display_name="Rare Dagger (Omen of Sanctification: 1.08x mod values, Sanctified)",
            archetypes=("invoker_dagger",),
            slot="Weapon1",
            item_name="Rare Dagger",
            base_name="Honed Dagger",
            item_class="Daggers",
            rarity="Rare",
            mechanism="sanctification",
            currency_used=("Omen of Sanctification", "Divine Orb"),
            min_tier="chase",
            added_lines=(),
            stat_deltas={"sanctify_multiplier": 1.08},
            is_corrupted=False,
            is_sanctified=True,
            pricing=_deferred_pricing(
                "rare_dagger_sanctified_108",
                require_corrupted=False,
                break_even_note="Sanctification multiplies each modifier by 78%–122% independently (1.08x = pos 0.68 average positive roll); mutually exclusive with Vaal Corruption.",
            ),
            source_evidence="data/poe2db_1.0/Omen_of_Sanctification.txt; data/poe2db_1.0/Sanctified_Items.txt",
            notes="Rare Daggers ONLY; locks item from further crafting or corruption.",
        ),
        SpecialVariantCandidate(
            variant_id="rare_sword_sanctified_108",
            display_name="Rare 2H Sword (Omen of Sanctification: 1.08x mod values, Sanctified)",
            archetypes=("maa_sword",),
            slot="Weapon2",
            item_name="Rare Greatsword",
            base_name="Greatsword",
            item_class="Two Hand Swords",
            rarity="Rare",
            mechanism="sanctification",
            currency_used=("Omen of Sanctification", "Divine Orb"),
            min_tier="chase",
            added_lines=(),
            stat_deltas={"sanctify_multiplier": 1.08},
            is_corrupted=False,
            is_sanctified=True,
            pricing=_deferred_pricing(
                "rare_sword_sanctified_108",
                require_corrupted=False,
                break_even_note="Sanctification multiplies each modifier by 78%–122% independently (1.08x = pos 0.68 average positive roll); mutually exclusive with Vaal Corruption.",
            ),
            source_evidence="data/poe2db_1.0/Omen_of_Sanctification.txt; data/poe2db_1.0/Sanctified_Items.txt",
            notes="Rare Two Hand Swords ONLY; locks item from further crafting or corruption.",
        ),
    ]
    out: dict[str, SpecialVariantCandidate] = {}
    for v in variants:
        base_ukey = v.item_name if v.rarity == "Unique" else None
        raw_note = v.pricing.break_even_note
        # Always evaluate snapshot pricing via strict FULL retained/lost/added template multiset verification
        strict_pricing = _price_from_snapshot(
            v.variant_id,
            base_unique_key=base_ukey,
            mechanism=v.mechanism,
            item_name=v.item_name,
            item_class=v.item_class,
            base_name=v.base_name,
            added_lines=v.added_lines,
            kept_lines=v.kept_lines,
            lost_lines=v.lost_lines,
            require_corrupted=(v.mechanism != "sanctification"),
            break_even_note=raw_note,
        )
        req_effs = tuple(
            k
            for k in (v.required_sim_effects if v.required_sim_effects else sorted(v.stat_deltas.keys()))
            if k not in _PSEUDO_SIM_EFFECT_KEYS
        )
        v = SpecialVariantCandidate(
            variant_id=v.variant_id,
            display_name=v.display_name,
            archetypes=v.archetypes,
            slot=v.slot,
            item_name=v.item_name,
            base_name=v.base_name,
            item_class=v.item_class,
            rarity=v.rarity,
            mechanism=v.mechanism,
            currency_used=v.currency_used,
            min_tier=v.min_tier,
            added_lines=v.added_lines,
            lost_lines=v.lost_lines,
            kept_lines=v.kept_lines,
            predecessor_enchant=v.predecessor_enchant,
            stat_deltas=v.stat_deltas,
            required_sim_effects=req_effs,
            quality_override=v.quality_override,
            extra_sockets=v.extra_sockets,
            is_corrupted=v.is_corrupted,
            is_sanctified=v.is_sanctified,
            pricing=strict_pricing,
            source_evidence=v.source_evidence,
            notes=v.notes,
        )
        out[v.variant_id] = v
    return out


# ===========================================================================
# 8. Optimizer Query & Item Construction / Application Helpers
# ===========================================================================

_GLOBAL_ALIAS_SKIP: frozenset[str] = frozenset(
    {
        "global_flat_acc",
        "flat_phys_min",
        "flat_phys_max",
        "flat_cold_min",
        "flat_cold_max",
        "flat_fire_min",
        "flat_fire_max",
        "flat_light_min",
        "flat_light_max",
        "flat_chaos_min",
        "flat_chaos_max",
    }
)


def _extract_item_effect_keys(item: im.LiteralItem) -> dict[str, float]:
    """Extract canonical mechanical effect keys from a finalized `LiteralItem` (no pseudo-keys or duplicate aliases)."""
    out: dict[str, float] = {}
    for k, v in item.computed_global.items():
        if k in _GLOBAL_ALIAS_SKIP or k in _ITEM_INVARIANT_GLOBAL_KEYS or k in _PSEUDO_SIM_EFFECT_KEYS:
            continue
        if abs(float(v)) > 1e-12:
            out[k] = float(v)
    return out


def _build_unmodified_unique_baseline(variant: SpecialVariantCandidate, tier: str) -> im.LiteralItem | None:
    """Build an unmodified baseline `LiteralItem` for a curated unique variant when deterministically supported."""
    if variant.rarity != "Unique":
        return None
    if variant.item_name == "Hinekora's Sight":
        return im.make_hinekoras_sight(tier=tier, slot=variant.slot)
    if variant.item_name == "Cloak of Flame":
        return im.make_cloak_of_flame(tier=tier, slot=variant.slot, augments=())
    if variant.item_name == "Soul Tether":
        return im.make_soul_tether(tier=tier, slot=variant.slot)
    if variant.item_name == "Mageblood":
        return im.make_mageblood(tier="chase", slot=variant.slot)
    if variant.item_name == "Fidelio":
        return im.build_unique(
            slot=variant.slot,
            name="Fidelio",
            base_name="Shaded Mask",
            ilvl=75,
            req_lv=54,
            unique_lines=[
                "110% increased Evasion and Energy Shield",
                "+15 to Dexterity and Intelligence",
                "Chance to Deflect Hits is Lucky if Stealth has broken Recently",
                "Surprise enemies in your Presence when you break Stealth",
                "Trigger Curtain Call when your Marks Activate",
            ],
            augments=(),
            quality=20,
        )
    if variant.item_name == "Blood Price":
        return im.build_unique(
            slot=variant.slot,
            name="Blood Price",
            base_name="Fierce Greathelm",
            ilvl=75,
            req_lv=51,
            unique_lines=[
                "90% increased Armour",
                "+200 to maximum Life",
                "Attacks gain added Physical damage equal to 17% of their Life Cost",
                "Enemies in your Presence have at least 10% of Life Reserved",
                "Blood Magic",
                "Extra blood",
            ],
            augments=(),
            quality=20,
        )
    if variant.item_name == "Sorrowshroud":
        return im.build_unique(
            slot=variant.slot,
            name="Sorrowshroud",
            base_name="Ascetic Garb",
            ilvl=75,
            req_lv=51,
            unique_lines=[
                "210% increased Evasion and Energy Shield",
                "+25 to Dexterity",
                "40% increased Critical Hit chance with Ambushing Skills",
                "Shades cannot be damaged by enemies while you have no Equipped Helmet",
                "Shade duration is infinite",
            ],
            augments=(),
            quality=20,
        )
    if variant.mechanism == "vaal_cultivation":
        # Reconstruct pre-cultivation base unique using kept_lines + lost_lines (exact same rolls!)
        lines = [*variant.kept_lines, *variant.lost_lines]
        qual = 0 if variant.item_class in ("Belts", "Amulets", "Rings", "Jewels") else 20
        return im.build_unique(
            slot=variant.slot,
            name=variant.item_name,
            base_name=variant.base_name,
            ilvl=75,
            unique_lines=lines,
            augments=(),
            quality=qual,
        )
    return None


def audit_variant_sim_support(
    variant: SpecialVariantCandidate,
    supported_effect_keys: Sequence[str] | set[str] | frozenset[str],
    *,
    finalized_item: im.LiteralItem | None = None,
    baseline_item: im.LiteralItem | None = None,
    tier: str | None = None,
) -> VariantSupportAudit:
    """Audit whether a combat simulator supports EVERY retained, removed, and gained effect of `variant`.

    Audits directly from the actual finalized `LiteralItem` and baseline `LiteralItem` (never merely `stat_deltas`),
    auto-building curated unique baseline/finalized items when not supplied. Fails closed for unmodeled uniques
    (e.g. `Agnar`) and any unparseable `parse_mod_line` lines, and strips pseudo-keys so they never produce
    false-positive support verdicts.
    """
    sup_set = {k for k in supported_effect_keys if k not in _PSEUDO_SIM_EFFECT_KEYS}
    t = variant.min_tier if tier is None else tier.strip().lower()

    fin = finalized_item
    base = baseline_item
    if fin is None:
        if variant.mechanism == "vaal_cultivation":
            fin = build_cultivated_unique_item(variant.variant_id, tier=t, augments=())
        elif variant.rarity == "Unique" and variant.mechanism == "ordinary_vaal_enchant":
            base_auto = base or _build_unmodified_unique_baseline(variant, t)
            if base_auto is not None:
                base = base_auto
                fin = apply_special_variant(base_auto, variant, tier=t)
    if base is None and fin is not None:
        base = _build_unmodified_unique_baseline(variant, t)

    # Fail closed on Unique variants lacking a finalized/baseline item builder (e.g. Agnar with unparsed unique lines)
    if fin is None and variant.rarity == "Unique":
        unmodeled_key = f"unmodeled_unique_baseline:{variant.item_name}"
        return VariantSupportAudit(
            variant_id=variant.variant_id,
            is_fully_supported=False,
            required_effects=(unmodeled_key,),
            supported_effects=(),
            unsupported_effects=(unmodeled_key,),
            retained_effects=(),
            removed_effects=(),
            gained_effects=(unmodeled_key,),
            audited_from_finalized_item=False,
        )

    if fin is not None:
        fin_effs = _extract_item_effect_keys(fin)
        base_effs = _extract_item_effect_keys(base) if base is not None else {}

        retained: set[str] = set()
        gained: set[str] = set()
        removed: set[str] = set()

        for k, fv in fin_effs.items():
            if k not in base_effs:
                gained.add(k)
            elif abs(fv - base_effs[k]) > 1e-9:
                gained.add(k)
                retained.add(k)
            else:
                retained.add(k)
        for k in base_effs:
            if k not in fin_effs:
                removed.add(k)

        # Detect local weapon/armour stat changes (e.g. local_aps_pct, local_phys_pct, quality/sanctify local scaling)
        if base is not None:
            for lk in ("pdps", "edps", "cdps", "aps", "crit_chance", "armour", "evasion", "es"):
                fv = float(fin.computed_local.get(lk, 0.0))
                bv = float(base.computed_local.get(lk, 0.0))
                if abs(fv - bv) > 1e-6:
                    gained.add(f"local_{lk}")

        # Include any non-pseudo added explicit keys from variant.added_lines not already captured; fail closed on ValueError
        if variant.added_lines:
            base_def = im.BASES.get(variant.base_name)
            is_w = base_def is not None and base_def.item_class in im.WEAPON_CLASSES
            is_a = base_def is not None and base_def.item_class in im.ARMOUR_CLASSES
            tmp_loc: dict[str, float] = {}
            tmp_glob: dict[str, float] = {}
            for ln in variant.added_lines:
                try:
                    im.parse_mod_line(ln, is_w, is_a, tmp_loc, tmp_glob)
                except ValueError:
                    gained.add(f"unparsed_mod:{ln}")
            for k in tmp_glob:
                if (
                    k not in _GLOBAL_ALIAS_SKIP
                    and k not in _ITEM_INVARIANT_GLOBAL_KEYS
                    and k not in _PSEUDO_SIM_EFFECT_KEYS
                ):
                    gained.add(k)
            for k in tmp_loc:
                gained.add(f"local_{k}")

        # If baseline is the SAME unique (e.g. uncorrupted -> corrupted Hinekora's Sight), retained baseline effects
        # are still audited so a simulator cannot score an item whose core mechanics it doesn't model.
        req_set = retained | removed | gained
        req = tuple(sorted(req_set))
        supported = tuple(k for k in req if k in sup_set)
        unsupported = tuple(k for k in req if k not in sup_set)
        return VariantSupportAudit(
            variant_id=variant.variant_id,
            is_fully_supported=len(unsupported) == 0 and len(req) > 0,
            required_effects=req,
            supported_effects=supported,
            unsupported_effects=unsupported,
            retained_effects=tuple(sorted(retained)),
            removed_effects=tuple(sorted(removed)),
            gained_effects=tuple(sorted(gained)),
            audited_from_finalized_item=True,
        )

    # Fallback for generic unapplied Rare templates: parse added_lines/lost_lines directly + fail closed on ValueError
    base_def = im.BASES.get(variant.base_name)
    is_w = base_def is not None and base_def.item_class in im.WEAPON_CLASSES
    is_a = base_def is not None and base_def.item_class in im.ARMOUR_CLASSES
    gained_fb: set[str] = set()
    removed_fb: set[str] = set()
    for ln in variant.added_lines:
        tmp_loc: dict[str, float] = {}
        tmp_glob: dict[str, float] = {}
        try:
            im.parse_mod_line(ln, is_w, is_a, tmp_loc, tmp_glob)
        except ValueError:
            gained_fb.add(f"unparsed_mod:{ln}")
        for k in tmp_glob:
            if (
                k not in _GLOBAL_ALIAS_SKIP
                and k not in _ITEM_INVARIANT_GLOBAL_KEYS
                and k not in _PSEUDO_SIM_EFFECT_KEYS
            ):
                gained_fb.add(k)
        for k in tmp_loc:
            gained_fb.add(f"local_{k}")
    for ln in variant.lost_lines:
        tmp_loc2: dict[str, float] = {}
        tmp_glob2: dict[str, float] = {}
        try:
            im.parse_mod_line(ln, is_w, is_a, tmp_loc2, tmp_glob2)
        except ValueError:
            removed_fb.add(f"unparsed_mod:{ln}")
        for k in tmp_glob2:
            if (
                k not in _GLOBAL_ALIAS_SKIP
                and k not in _ITEM_INVARIANT_GLOBAL_KEYS
                and k not in _PSEUDO_SIM_EFFECT_KEYS
            ):
                removed_fb.add(k)
    for k in variant.required_sim_effects or variant.stat_deltas.keys():
        if k not in _PSEUDO_SIM_EFFECT_KEYS and k not in _ITEM_INVARIANT_GLOBAL_KEYS:
            gained_fb.add(k)
    if variant.mechanism == "vaal_quality_infuser":
        gained_fb.add("local_pdps" if is_w else "local_armour_defences")
    elif variant.mechanism == "ordinary_vaal_socket":
        gained_fb.add("augment_socket_effect")
    elif variant.mechanism == "sanctification":
        gained_fb.add("sanctified_scaled_affixes")
    if variant.mechanism == "orb_of_sacrifice":
        removed_fb.add("sacrificed_explicit_affix")

    req = tuple(sorted(gained_fb | removed_fb))
    supported = tuple(k for k in req if k in sup_set)
    unsupported = tuple(k for k in req if k not in sup_set)
    return VariantSupportAudit(
        variant_id=variant.variant_id,
        is_fully_supported=len(unsupported) == 0 and len(req) > 0,
        required_effects=req,
        supported_effects=supported,
        unsupported_effects=unsupported,
        retained_effects=(),
        removed_effects=tuple(sorted(removed_fb)),
        gained_effects=tuple(sorted(gained_fb)),
        audited_from_finalized_item=False,
    )


def filter_supported_candidates(
    candidates: Sequence[SpecialVariantCandidate],
    supported_effect_keys: Sequence[str] | set[str] | frozenset[str],
    *,
    finalized_items: Mapping[str, im.LiteralItem] | None = None,
    baseline_items: Mapping[str, im.LiteralItem] | None = None,
    tier: str | None = None,
) -> tuple[list[SpecialVariantCandidate], list[VariantSupportAudit]]:
    """Split `candidates` into `(fully_supported_candidates, unsupported_audits)` so partially modeled variants stay out of ranking."""
    sup_list: list[SpecialVariantCandidate] = []
    unsup_audits: list[VariantSupportAudit] = []
    for c in candidates:
        aud = audit_variant_sim_support(
            c,
            supported_effect_keys,
            finalized_item=(finalized_items or {}).get(c.variant_id),
            baseline_item=(baseline_items or {}).get(c.variant_id),
            tier=tier,
        )
        if aud.is_fully_supported:
            sup_list.append(c)
        else:
            unsup_audits.append(aud)
    return sup_list, unsup_audits


def summarize_catalog_pricing(
    archetype: Literal["invoker_dagger", "maa_sword"] | None = None,
) -> dict[str, int]:
    """Return explicit counts of `priced_verified`, `indicative_low_sample`, and `unpriced_what_if` catalog variants."""
    counts = {"priced_verified": 0, "indicative_low_sample": 0, "unpriced_what_if": 0}
    for v in get_all_special_variants().values():
        if archetype is not None and archetype not in v.archetypes and "both" not in v.archetypes:
            continue
        counts[v.pricing.status] += 1
    return counts


def get_candidates_for_build(
    archetype: Literal["invoker_dagger", "maa_sword"],
    tier: str,
    *,
    slot: str | None = None,
    max_price_div: float | None = None,
    include_unpriced: bool = False,
) -> tuple[list[SpecialVariantCandidate], list[SpecialVariantCandidate]]:
    """Return `(verified_affordable_candidates, what_if_unpriced_or_overbudget_candidates)` for an optimizer stage.

    * `verified_affordable_candidates`: ONLY variants with `pricing.is_verified_priced == True`,
      `pricing.price_div <= effective_budget`, and `tier >= variant.min_tier`.
    * `what_if_unpriced_or_overbudget_candidates`: unpriced what-if variants AND over-budget verified variants,
      kept strictly separate so optimizers never declare an unpriced variant a verified affordable win.
    """
    t = tier.strip().lower()
    if t not in TIER_ORDER:
        raise KeyError(f"Unknown tier {tier!r}; expected one of {tuple(TIER_ORDER)}")
    budget = DEFAULT_STAGE_MAX_ITEM_PRICE_DIV[t] if max_price_div is None else float(max_price_div)

    verified_affordable: list[SpecialVariantCandidate] = []
    what_if: list[SpecialVariantCandidate] = []

    for v in get_all_special_variants().values():
        if archetype not in v.archetypes and "both" not in v.archetypes:
            continue
        if slot is not None and v.slot != slot:
            continue
        if TIER_ORDER[v.min_tier] > TIER_ORDER[t]:
            continue
        if v.pricing.is_verified_priced and float(v.pricing.price_div) <= budget + 1e-9:  # type: ignore[arg-type]
            verified_affordable.append(v)
        elif include_unpriced or v.pricing.is_verified_priced:
            what_if.append(v)

    verified_affordable.sort(key=lambda x: (float(x.pricing.price_div or 0.0), x.variant_id))
    what_if.sort(
        key=lambda x: (0 if x.pricing.is_verified_priced else 1, float(x.pricing.price_div or 1e9), x.variant_id)
    )
    return verified_affordable, what_if


_HINEKORA_ENCHANT_MAP: dict[str, str] = {
    "mana_leech_2pct": "hinekora_mana_leech_2pct",
    "life_leech_3pct": "hinekora_life_leech_3pct",
    "plus1_all_skills": "hinekora_plus1_all_skills",
    "max_ele_res_1pct": "hinekora_max_ele_res_1pct",
    "all_ele_res_8pct": "hinekora_all_ele_res_8pct",
}


def build_corrupted_hinekoras_sight(
    enchant_id: str,
    tier: str = "late",
    *,
    acc: int | None = None,
    ev: int | None = None,
    all_attr: int | None = None,
    anoint_node: str | None = None,
    anoint_name: str | None = None,
    slot: str = "Amulet1",
) -> im.LiteralItem:
    """Build a PoE2 1.0 `Hinekora's Sight` with a validated ordinary Vaal Orb Corrupted Enchantment."""
    vid = _HINEKORA_ENCHANT_MAP.get(enchant_id, enchant_id)
    catalog = get_all_special_variants()
    if vid not in catalog or catalog[vid].item_name != "Hinekora's Sight":
        raise KeyError(
            f"Unknown Hinekora's Sight corrupted enchant {enchant_id!r}; expected one of {sorted(_HINEKORA_ENCHANT_MAP)}"
        )
    base_item = im.make_hinekoras_sight(
        tier=tier,
        acc=acc,
        ev=ev,
        all_attr=all_attr,
        anoint_node=anoint_node,
        anoint_name=anoint_name,
        slot=slot,
    )
    return apply_special_variant(base_item, catalog[vid], tier=tier)


def build_cultivated_unique_item(
    variant_id: str,
    tier: str = "late",
    *,
    slot: str | None = None,
    augments: Sequence[str] | None = None,
    anoint_name: str | None = None,
    anoint_node: str | None = None,
) -> im.LiteralItem:
    """Construct a complete, `finalize_item`-validated `LiteralItem` for any curated Cultivated Vaal Unique.

    Preserves EVERY surviving modifier, granted skill, charm slot/duration, attribute requirement, and socket
    restriction (including Atziri's Splendour 6 Soul-Core-only sockets & Soul Core effect scaling).
    """
    catalog = get_all_special_variants()
    if variant_id not in catalog:
        raise KeyError(f"Unknown special variant {variant_id!r}")
    v = catalog[variant_id]
    if v.mechanism != "vaal_cultivation":
        raise ValueError(f"{variant_id!r} is mechanism={v.mechanism!r}, not 'vaal_cultivation'")
    t = tier.strip().lower()
    if TIER_ORDER[t] < TIER_ORDER[v.min_tier]:
        raise ValueError(f"{variant_id!r} requires min_tier={v.min_tier!r} (got tier={t!r})")
    # Keep concrete builder rolls strictly 1-to-1 with the catalog definition (`v.added_lines` & `v.kept_lines`)
    added = list(v.added_lines)

    errs = validate_vaal_cultivation(v.item_name, v.lost_lines, added, is_base_corrupted=True, tier=t)
    if errs:
        raise ValueError("; ".join(errs))

    req_lv_map: dict[str, int] = {
        "Soul Tether": 20,
        "Hateforge": 60,
        "Atziri's Acuity": 33,
        "Atziri's Step": 65,
        "Powertread": 33,
        "Constricting Command": 38,
        "Zerphi's Serape": 61,
        "Atziri's Splendour": 65,
        "Idle Hands": 28,
        "The Adorned": 1,
    }
    default_augs: dict[str, tuple[str, ...]] = {
        "BodyArmour1": ("Perfect Iron Rune (EV/ES)", "Perfect Iron Rune (EV/ES)"),
        "Gloves1": ("Perfect Iron Rune (Armour)",),
        "Boots1": ("Farrul's Rune of the Chase",),
        "Helm1": ("Perfect Iron Rune (EV/ES)",),
    }
    eff_slot = slot or v.slot
    eff_augs = list(augments) if augments is not None else list(default_augs.get(eff_slot, ()))
    sock_override = 6 if v.item_name == "Atziri's Splendour" else None
    if v.item_name == "Atziri's Splendour":
        if augments is None:
            eff_augs = ["Soul Core of Tacati"] * 6
        for ak in eff_augs:
            aug_def = im.AUGMENTS.get(ak)
            if aug_def is None or ("soul core" not in aug_def.name.lower() and "soul core" not in ak.lower()):
                raise ValueError(f"Atziri's Splendour: Only Soul Cores can be Socketed in this item (got {ak!r})")
    sock_caps = val.get_augment_socket_caps(v.item_class, eff_slot, explicit_socket_override=sock_override)
    if sock_caps is None:
        raise ValueError(f"{v.item_name} ({v.item_class}): unknown PoE2 1.0 socket limit; failing closed.")
    _, corrupted_cap, hard_cap = sock_caps
    max_socks = hard_cap if sock_override is not None else corrupted_cap
    if len(eff_augs) > max_socks:
        raise ValueError(
            f"{v.item_name} ({v.item_class}): has {len(eff_augs)} augments, exceeding socket cap {max_socks}"
        )
    qual = 0 if v.item_class in ("Belts", "Amulets", "Rings", "Jewels") else 20

    lines = [*v.kept_lines, *added, "Corrupted"]
    return im.build_unique(
        slot=eff_slot,
        name=v.item_name,
        base_name=v.base_name,
        ilvl=max(req_lv_map.get(v.item_name, 65), 75),
        req_lv=req_lv_map.get(v.item_name),
        unique_lines=lines,
        augments=eff_augs,
        quality=qual,
        anoint_node=anoint_node,
        anoint_name=anoint_name,
        notes=(
            f"Cultivated Vaal Unique [SpecialVariant:{v.variant_id}|vaal_cultivation]: "
            f"replaced {list(v.lost_lines)} -> {added}. {v.notes}"
        ),
    )


def apply_special_variant(
    item: im.LiteralItem,
    variant: SpecialVariantCandidate,
    *,
    tier: str = "late",
    removed_affix_index: int | None = None,
    removed_affix_name: str | None = None,
    extra_augment: str | None = None,
    corrupt_outcome: bool | None = None,
) -> im.LiteralItem:
    """Non-destructively apply a validated `SpecialVariantCandidate` onto a `LiteralItem` with strict state guards.

    Enforces:
      * Exact rarity, exact item class, exact base attribute enchant pool, and (for Uniques) exact unique & base name.
      * Real input state (`inspect_item_special_state`): rejects modifying Sanctified items, rejects re-corrupting
        or stacking enchants on already-Corrupted/Enchanted items, requires already-Corrupted input for
        `vaal_cultivation`, `orb_of_sacrifice`, and `architect_double_corrupt`.
      * For `orb_of_sacrifice`: verifies the exact matching predecessor Corrupted Enchantment is present, REMOVES
        the predecessor enchant and REPLACES it with the upgraded enchant (never stacking), and removes 1 explicit
        affix (enforcing `<= 5` remaining explicits on equipment / `<= 2` on Rare Jewels).
      * Reconciled Priority-1 `socketLimit` caps (never double-adding +1), `AugmentDef.slot_type` compatibility
        (including additional sourced slot types like Atziri's Splendour's Helmet bonus), and `Only Soul Cores`.
      * Uncorrupted OR Corrupted `vaal_quality_infuser` outcomes (`corrupt_outcome` defaults to `variant.is_corrupted`).
      * Exact numeric/text roll parity on `sanctification`.
    """
    base = im.BASES[item.base_name]
    if item.rarity != variant.rarity:
        raise ValueError(
            f"Cannot apply {variant.variant_id!r} (rarity={variant.rarity!r}) to {item.name!r} (rarity={item.rarity!r})"
        )
    if base.item_class != variant.item_class:
        raise ValueError(
            f"Cannot apply {variant.variant_id!r} (item_class={variant.item_class!r}) to {item.name!r} ({base.item_class!r})"
        )
    if variant.rarity == "Unique" and (item.name != variant.item_name or item.base_name != variant.base_name):
        raise ValueError(
            f"Cannot apply {variant.variant_id!r} ({variant.item_name!r} on {variant.base_name!r}) "
            f"to unique {item.name!r} ({item.base_name!r})"
        )

    errs = validate_special_variant(variant, tier=tier)
    if errs:
        raise ValueError("; ".join(errs))

    state = inspect_item_special_state(item)
    if state.is_sanctified:
        raise ValueError(f"Cannot apply {variant.variant_id!r} to {item.name!r}: item is already Sanctified.")

    cloned = copy.deepcopy(item)
    extra_tag = ""

    if variant.mechanism == "ordinary_vaal_enchant":
        if state.is_corrupted:
            raise ValueError(
                f"Cannot apply ordinary Vaal enchant {variant.variant_id!r} to {item.name!r}: item is already Corrupted."
            )
        if state.corrupted_enchants:
            raise ValueError(
                f"Cannot stack ordinary Vaal enchant {variant.variant_id!r} onto {item.name!r}: "
                f"already has Corrupted Enchantment(s) {list(state.corrupted_enchants)}."
            )
        if state.has_extra_vaal_socket:
            raise ValueError(
                f"Cannot apply ordinary Vaal enchant {variant.variant_id!r} to {item.name!r}: "
                "mutually exclusive with +1 Augment Socket without Architect's Orb."
            )
        # Re-validate enchant against ACTUAL target item base attribute type (rejects e.g. STR enchant on DEX/INT base!)
        actual_errs = validate_ordinary_corruption(
            base.item_class,
            variant.added_lines[0],
            base_name=item.base_name,
            tier=tier,
            item_name=item.name,
        )
        if actual_errs:
            raise ValueError("; ".join(actual_errs))
        cloned.unique_lines.extend(variant.added_lines)
        cloned.unique_lines.append("Corrupted")

    elif variant.mechanism == "ordinary_vaal_socket":
        if state.is_corrupted:
            raise ValueError(
                f"Cannot apply ordinary Vaal +1 Socket {variant.variant_id!r} to {item.name!r}: item is already Corrupted."
            )
        if state.corrupted_enchants:
            raise ValueError(
                f"Cannot apply ordinary Vaal +1 Socket {variant.variant_id!r} to {item.name!r}: "
                "mutually exclusive with Corrupted Enchantment without Architect's Orb."
            )
        if base.item_class not in SOCKETABLE_ITEM_CLASSES:
            raise ValueError(f"{item.name!r} ({base.item_class!r}) cannot receive +1 Augment Socket.")
        sock_ov = int(item.computed_global.get("augment_socket_override", 0.0))
        sock_caps = val.get_augment_socket_caps(
            base.item_class,
            item.slot,
            explicit_socket_override=sock_ov if sock_ov > 0 else None,
        )
        if sock_caps is None:
            raise ValueError(f"{item.name!r} ({base.item_class!r}): unknown socket limit; failing closed.")
        _, corrupted_cap, hard_cap = sock_caps
        # Never exceed min(hard_cap, corrupted_cap) via ordinary Vaal +1 Socket!
        allowed_after_corrupt = min(hard_cap, corrupted_cap)
        if len(cloned.augments) >= allowed_after_corrupt:
            raise ValueError(
                f"{item.name!r} ({base.item_class!r}): already at corrupted/hard socket cap ({allowed_after_corrupt}); cannot add +1 Augment Socket."
            )
        if extra_augment is not None:
            if len(cloned.augments) + 1 > allowed_after_corrupt:
                raise ValueError(
                    f"{item.name!r}: adding {extra_augment!r} exceeds corrupted socket cap ({allowed_after_corrupt})."
                )
            add_slots = im.parse_additional_augment_slot_types(cloned.all_explicit_lines())
            im.validate_augment_slot_compatibility(
                extra_augment,
                base.item_class,
                additional_slot_types=add_slots,
                item_name=item.name,
            )
            if item.computed_global.get("only_soul_cores", 0.0) > 0.0 and "soul core" not in extra_augment.lower():
                raise ValueError(
                    f"{item.name!r}: Only Soul Cores can be Socketed in this item (got {extra_augment!r})."
                )
            cloned.augments.append(extra_augment)
        cloned.unique_lines.append("Corrupted")

    elif variant.mechanism == "vaal_cultivation":
        if not state.is_corrupted:
            raise ValueError(
                f"Cannot apply Vaal Cultivation {variant.variant_id!r} to uncorrupted {item.name!r}: "
                "Vaal Cultivation Orb requires an already-Corrupted Vaal Unique (call mark_item_corrupted first)."
            )
        if state.is_cultivated:
            raise ValueError(
                f"Cannot apply Vaal Cultivation {variant.variant_id!r} to already-Cultivated {item.name!r}."
            )
        remaining = list(cloned.unique_lines)
        for lost in variant.lost_lines:
            idx_hit = next(
                (i for i, ln in enumerate(remaining) if _norm_ws(ln).lower() == _norm_ws(lost).lower()), None
            )
            if idx_hit is None:
                # Also allow template match for variable-roll lines like `(-12—-6)% to amount of Damage Prevented...`
                spec = get_vaal_cultivation_specs()[variant.item_name]
                lost_tmpl, _ = match_mod_line_to_templates(lost, spec.replaceable_explicits, item_name=item.name)
                if lost_tmpl is not None:
                    idx_hit = next(
                        (
                            i
                            for i, ln in enumerate(remaining)
                            if match_mod_line_to_templates(ln, [lost_tmpl], item_name=item.name)[0] is not None
                        ),
                        None,
                    )
            if idx_hit is None:
                raise ValueError(
                    f"{variant.variant_id}: expected replaceable base line {lost!r} not found on {item.name!r}"
                )
            remaining.pop(idx_hit)
        # Insert cultivated lines before trailing "Corrupted"
        remaining = [ln for ln in remaining if _norm_ws(ln).lower() != "corrupted"]
        remaining.extend(variant.added_lines)
        remaining.append("Corrupted")
        cloned.unique_lines = remaining

    elif variant.mechanism == "orb_of_sacrifice":
        if not state.is_corrupted:
            raise ValueError(
                f"Cannot apply Orb of Sacrifice {variant.variant_id!r} to uncorrupted {item.name!r}: "
                "requires an already-Corrupted Rare item carrying the predecessor Corrupted Enchantment."
            )
        if state.is_sacrificed:
            raise ValueError(
                f"Cannot apply Orb of Sacrifice {variant.variant_id!r} to already-Sacrificed {item.name!r}."
            )
        if not variant.predecessor_enchant:
            raise ValueError(f"{variant.variant_id}: missing predecessor_enchant.")
        # Find and REMOVE exact matching predecessor Corrupted Enchantment (NEVER stack!)
        pred_idx = next(
            (
                i
                for i, ln in enumerate(cloned.unique_lines)
                if match_mod_line_to_templates(ln, [variant.predecessor_enchant], item_name=item.name)[0] is not None
            ),
            None,
        )
        if pred_idx is None:
            raise ValueError(
                f"Cannot apply Orb of Sacrifice {variant.variant_id!r} to {item.name!r}: "
                f"missing required predecessor Corrupted Enchantment matching {variant.predecessor_enchant!r}."
            )
        if not cloned.affixes:
            raise ValueError(
                f"{variant.variant_id}: Rare item {item.name!r} has no explicit affixes for Orb of Sacrifice to remove."
            )
        if removed_affix_index is None and removed_affix_name is None:
            raise ValueError(
                f"{variant.variant_id}: Orb of Sacrifice removes a random explicit modifier; caller must explicitly "
                "pass removed_affix_index or removed_affix_name (never assume the last affix is lost), or use "
                "enumerate_orb_of_sacrifice_outcomes(item, variant)."
            )
        if removed_affix_name is not None:
            rm_idx = next((i for i, a in enumerate(cloned.affixes) if a.mod_name == removed_affix_name), None)
            if rm_idx is None:
                raise ValueError(
                    f"{variant.variant_id}: removed_affix_name={removed_affix_name!r} not found in "
                    f"{[a.mod_name for a in cloned.affixes]}."
                )
        else:
            rm_idx = int(removed_affix_index)  # type: ignore[arg-type]
        if not (0 <= rm_idx < len(cloned.affixes)):
            raise IndexError(f"removed_affix_index={rm_idx} out of range for {len(cloned.affixes)} affixes.")
        removed_aff = cloned.affixes.pop(rm_idx)
        sac_errs = validate_orb_of_sacrifice(
            item.rarity,
            base.item_class,
            cloned.unique_lines[pred_idx],
            variant.added_lines[0],
            removed_aff.mod_name,
            is_corrupted=True,
            remaining_explicit_count=len(cloned.affixes),
            tier=tier,
            item_name=item.name,
        )
        if sac_errs:
            raise ValueError("; ".join(sac_errs))
        # Replace predecessor enchant in place with upgraded enchant
        cloned.unique_lines[pred_idx] = variant.added_lines[0]

    elif variant.mechanism == "vaal_quality_infuser":
        if state.is_corrupted:
            raise ValueError(
                f"Cannot apply Vaal Quality Infuser {variant.variant_id!r} to already-Corrupted {item.name!r}."
            )
        assert variant.quality_override is not None
        if item.quality < 20:
            raise ValueError(
                f"Cannot apply Vaal Quality Infuser {variant.variant_id!r} to {item.name!r}: "
                f"item quality {item.quality}% must be >= 20%."
            )
        if variant.quality_override <= item.quality:
            raise ValueError(
                f"{variant.variant_id}: target quality {variant.quality_override}% must exceed current {item.quality}%."
            )
        cloned.quality = int(variant.quality_override)
        eff_corrupted = variant.is_corrupted if corrupt_outcome is None else bool(corrupt_outcome)
        if eff_corrupted:
            cloned.unique_lines.append("Corrupted")
            extra_tag = "|corrupted"
        else:
            extra_tag = "|uncorrupted"

    elif variant.mechanism == "sanctification":
        if state.is_corrupted:
            raise ValueError(f"Cannot Sanctify already-Corrupted {item.name!r}.")
        mult = float(variant.stat_deltas.get("sanctify_multiplier", 1.0))
        scaled_affixes: list[im.ValidatedAffix] = []
        num_pat = re.compile(r"(?<![A-Za-z0-9.])-?\d+(?:\.\d+)?(?![A-Za-z0-9.])")
        for aff in cloned.affixes:
            if not aff.values:
                scaled_affixes.append(aff)
                continue
            final_vals: list[float] = []
            rendered_tokens: list[str] = []
            for old_v in aff.values:
                if float(old_v).is_integer():
                    fv = float(round(old_v * mult))
                    final_vals.append(fv)
                    rendered_tokens.append(str(int(fv)))
                else:
                    fv = round(old_v * mult, 1)
                    final_vals.append(fv)
                    rendered_tokens.append(f"{fv:.1f}")
            # Positional replacement matching each rolled value in sequence so displayed text == aff.values == parsed stats
            val_idx = 0
            out_parts: list[str] = []
            last_end = 0
            for nm in num_pat.finditer(aff.text):
                if val_idx >= len(aff.values):
                    break
                if abs(float(nm.group(0)) - float(aff.values[val_idx])) <= 1e-6:
                    out_parts.append(aff.text[last_end : nm.start()])
                    out_parts.append(rendered_tokens[val_idx])
                    last_end = nm.end()
                    val_idx += 1
            out_parts.append(aff.text[last_end:])
            new_txt = "".join(out_parts)
            if val_idx != len(aff.values):
                raise ValueError(
                    f"{variant.variant_id}: Sanctification positional roll sync failed on {aff.mod_name!r} ({aff.text!r})"
                )
            scaled_affixes.append(
                im.ValidatedAffix(
                    table=aff.table,
                    mod_name=aff.mod_name,
                    gen=aff.gen,
                    level=aff.level,
                    families=aff.families,
                    values=tuple(final_vals),
                    text=new_txt,
                    affix_tier=aff.affix_tier,
                )
            )
        cloned.affixes = scaled_affixes
        cloned.unique_lines.append("Sanctified")

    elif variant.mechanism == "architect_double_corrupt":
        if not state.is_corrupted:
            raise ValueError(f"Architect's Orb {variant.variant_id!r} requires an already-Corrupted item.")
        if variant.added_lines:
            if state.corrupted_enchants:
                raise ValueError(
                    f"{item.name!r}: already has Corrupted Enchantment(s) {list(state.corrupted_enchants)}."
                )
            actual_errs = validate_ordinary_corruption(
                base.item_class,
                variant.added_lines[0],
                base_name=item.base_name,
                already_corrupted=True,
                use_architect_orb=True,
                tier=tier,
                item_name=item.name,
            )
            if actual_errs:
                raise ValueError("; ".join(actual_errs))
            cloned.unique_lines.extend(variant.added_lines)
        if variant.extra_sockets > 0:
            if state.has_extra_vaal_socket:
                raise ValueError(f"{item.name!r}: already has an extra Vaal socket.")
            sock_ov = int(item.computed_global.get("augment_socket_override", 0.0))
            sock_caps = val.get_augment_socket_caps(
                base.item_class,
                item.slot,
                explicit_socket_override=sock_ov if sock_ov > 0 else None,
            )
            if sock_caps is None:
                raise ValueError(f"{item.name!r} ({base.item_class!r}): unknown socket limit; failing closed.")
            _, _, hard_cap = sock_caps
            if len(cloned.augments) >= hard_cap:
                raise ValueError(
                    f"{item.name!r} ({base.item_class!r}): already at hard socket cap ({hard_cap}); cannot add +1 Augment Socket."
                )
            if extra_augment is not None:
                add_slots = im.parse_additional_augment_slot_types(cloned.all_explicit_lines())
                im.validate_augment_slot_compatibility(
                    extra_augment,
                    base.item_class,
                    additional_slot_types=add_slots,
                    item_name=item.name,
                )
                if item.computed_global.get("only_soul_cores", 0.0) > 0.0 and "soul core" not in extra_augment.lower():
                    raise ValueError(
                        f"{item.name!r}: Only Soul Cores can be Socketed in this item (got {extra_augment!r})."
                    )
                cloned.augments.append(extra_augment)
            extra_tag = "|extra_socket"

    tag = f"[SpecialVariant:{variant.variant_id}|{variant.mechanism}{extra_tag}]"
    cloned.notes = f"{cloned.notes} {tag}".strip() if cloned.notes else tag
    return im.finalize_item(cloned, req_lv_override=item.req_lv if item.rarity == "Unique" else None)


def enumerate_orb_of_sacrifice_outcomes(
    item: im.LiteralItem,
    variant: SpecialVariantCandidate,
    *,
    tier: str = "late",
) -> list[tuple[str, im.LiteralItem]]:
    """Enumerate EVERY exact 1-explicit-lost outcome when applying an Orb of Sacrifice to a Corrupted Rare item.

    Returns `[(removed_mod_name, resulting_item), ...]` with one entry per existing explicit affix on `item`
    so optimizers evaluate every possible loss rather than assuming the least-valuable affix is always removed.
    """
    if variant.mechanism != "orb_of_sacrifice":
        raise ValueError(f"{variant.variant_id!r} is mechanism={variant.mechanism!r}, not 'orb_of_sacrifice'")
    if not item.affixes:
        raise ValueError(f"{item.name!r} has no explicit affixes for Orb of Sacrifice to remove.")
    outcomes: list[tuple[str, im.LiteralItem]] = []
    for idx, aff in enumerate(item.affixes):
        res_item = apply_special_variant(item, variant, tier=tier, removed_affix_index=idx)
        outcomes.append((aff.mod_name, res_item))
    return outcomes


def format_special_variant_pob_lines(variant: SpecialVariantCandidate) -> list[str]:
    """Return PoB2-compatible mod / status lines for exporting a special-currency variant."""
    lines: list[str] = []
    if variant.mechanism in ("ordinary_vaal_enchant", "orb_of_sacrifice", "architect_double_corrupt"):
        for ln in variant.added_lines:
            lines.append(f"{{crafted}}{ln}")
    elif variant.mechanism == "vaal_cultivation":
        for ln in variant.added_lines:
            lines.append(f"{{mutated}}{ln}")
    if variant.is_corrupted:
        lines.append("Corrupted")
    if variant.is_sanctified:
        lines.append("Sanctified")
    return lines


__all__ = [
    "CULTIVATED_ALL_MODS_216",
    "CULTIVATION_ELIGIBLE_UNIQUES",
    "CURRENCY_MARKET_LEAGUE",
    "CURRENCY_MARKET_SNAPSHOT_DATE",
    "DEFAULT_STAGE_MAX_ITEM_PRICE_DIV",
    "MARKET_SNAPSHOT_JSON",
    "MIN_VERIFIED_SAMPLE_SIZE",
    "NON_VAAL_UNIQUE_BASE_EXPLICITS",
    "QUALITY_INFUSER_BY_ITEM_CLASS",
    "SACRIFICE_ORB_BY_ITEM_CLASS",
    "SACRIFICE_UPGRADE_PAIRS",
    "SOCKETABLE_ITEM_CLASSES",
    "SPECIAL_CURRENCIES_JSON",
    "SPECIAL_CURRENCY_RULES",
    "BreakEvenReport",
    "BuildArchetype",
    "ItemSpecialState",
    "MarketPriceEvidence",
    "MechanismKind",
    "PriceConfidence",
    "PriceStatus",
    "SpecialCurrencyRule",
    "SpecialVariantCandidate",
    "VaalCultivationSpec",
    "VariantSupportAudit",
    "apply_special_variant",
    "audit_variant_sim_support",
    "build_corrupted_hinekoras_sight",
    "build_cultivated_unique_item",
    "canonical_template_multiset",
    "compute_break_even_threshold",
    "enumerate_orb_of_sacrifice_outcomes",
    "filter_supported_candidates",
    "format_special_variant_pob_lines",
    "get_all_special_variants",
    "get_candidates_for_build",
    "get_currency_prices_div",
    "get_ordinary_enchant_templates_for_class",
    "get_vaal_cultivation_specs",
    "inspect_item_special_state",
    "load_market_snapshot",
    "load_special_currencies_datamine",
    "mark_item_corrupted",
    "match_mod_line_to_templates",
    "summarize_catalog_pricing",
    "validate_market_evidence_record",
    "validate_orb_of_sacrifice",
    "validate_orb_of_sacrifice_template",
    "validate_ordinary_corruption",
    "validate_quality_infuser",
    "validate_sanctification",
    "validate_special_variant",
    "validate_vaal_cultivation",
    "verify_listing_template_multiset",
]
