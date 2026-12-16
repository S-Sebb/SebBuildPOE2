"""Deterministic PoE2 1.0 Special-Currency Hidden-Mod & Vaal Unique Variant Engine.

Single source of truth shared across SebBuildPOE2 optimizers (Invoker Dagger & Master at Arms Sword) for
hidden / special-currency item outcomes backed strictly by Priority-1 PoE2 1.0 datamine files in
``data/poe2db_1.0/`` (including ``1.0.0`` version-history overrides) and dated public market snapshots:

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
  2. **Ordinary Vaal Orb Corruption** (``data/poe2db_1.0/Vaal_Orb.txt`` + slot tables):
       * Applies to **Uncorrupted** Unique or Rare equipment/jewels (``Omen of Corruption`` removes the
         no-change outcome).
       * Adds a slot-legal **Corrupted Enchantment** (e.g. ``Hinekora's Sight`` with ``Leech 2% of Physical
         Attack Damage as Mana``, ``Leech 3% of Physical Attack Damage as Life``, ``+1 to Level of all
         Skills``, ``+1% to all Maximum Elemental Resistances``) OR ``+1 Augment Socket`` on socketable
         equipment — mutually exclusive from a single Vaal Orb (getting both requires an ``Architect's Orb``
         double-corruption with destruction risk).
  3. **Orbs of Sacrifice** (``Yaomac's`` Weapon/Quiver, ``Kopec's`` Armour, ``Kamasa's`` Amulet/Ring/Belt,
     ``Yugul's`` Jewel — ``data/poe2db_1.0/*_Orb_of_Sacrifice.txt``):
       * Applies ONLY to **Corrupted Rare** items (NEVER Uniques!) of the matching slot class that ALREADY
         carry a compatible Corruption Enchantment.
       * Upgrades the Corruption Enchantment to the matching ``Corrupted Upgrade Mod`` (e.g. Gloves ``+1``
         -> ``+2 to Level of all Melee Skills``, Amulet ``+1`` -> ``+2 to Level of all Skills`` or ``2%`` ->
         ``6% Physical Attack Mana Leech``, Helmet ``+20-30`` -> ``+40-50 Spirit``) AND **removes 1 random
         explicit modifier** (max 5 explicits on equipment, max 2 on 3-mod Rare Jewels).
  4. **Other PoE2 1.0 Special Currencies**:
       * ``Vaal Blacksmith's / Armourer's / Arcanist's / Catalysing Infuser``: pushes a 20% quality item up
         to **30% quality** with a chance to Corrupt it.
       * ``Omen of Sanctification`` + ``Divine Orb``: **Uncorrupted Rare** items ONLY; multiplies each
         modifier roll by ``78%–122%`` and marks the item **Sanctified** (mutually exclusive with Corruption).
       * ``Architect's Orb`` / ``Crystallised Corruption``: modifies an already-Corrupted Equipment/Jewel or
         Skill Gem unpredictably or destroys it.
  5. **Realistic Market Pricing & Break-Even Separation**:
       * Verified prices come strictly from dated public market snapshots (``Conquerors of Wraeclast``,
         ``pathofexile.com/api/trade2`` instant-buyout ``securable`` listings + ``poe.ninja/poe2``).
       * Never invents prices or assumes ``bare base + 1 orb`` guarantees a rare outcome.
       * Variants without adequate public market pricing for the actual outcome are explicitly flagged
         ``status="unpriced_what_if"`` (``price_div=None``), excluded from verified affordable wins, and
         exposed separately with analytical ``outcome_probability``, theoretical craft floor, and
         deterministic ``compute_break_even_threshold(...)`` reporting.
"""

from __future__ import annotations

import copy
import functools
import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.core import roll_policy as rp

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
PriceStatus = Literal["priced_verified", "unpriced_what_if"]
PriceConfidence = Literal["high", "medium", "low", "none"]
BuildArchetype = Literal["invoker_dagger", "maa_sword", "both"]

SPECIAL_CURRENCIES_JSON: Path = _P.POE2DB_DIR / "special_currencies_1.0.json"
MARKET_SNAPSHOT_JSON: Path = _P.POE2DB_DIR / "special_variant_market_2026-12-16.json"

TIER_ORDER: dict[str, int] = {"early": 0, "mid": 1, "late": 2, "chase": 3}

#: Sensible default per-slot ceiling (Divines) when a caller does not pass `max_price_div`.
#: Optimizers are encouraged to pass their own exact stage budget cap explicitly.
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

#: Exact PoE2 1.0 Enchantment -> Orb of Sacrifice Upgrade pairs (`data/poe2db_1.0/Yaomacs_Orb_of_Sacrifice.txt`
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


# ===========================================================================
# 2. Core Data Structures
# ===========================================================================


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
    """Dated, source-attributed market pricing (or explicit unpriced what-if disclosure) for an actual outcome."""

    status: PriceStatus
    price_div: float | None
    price_low_div: float | None
    price_high_div: float | None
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

    @property
    def is_verified_priced(self) -> bool:
        return (
            self.status == "priced_verified"
            and self.price_div is not None
            and math.isfinite(self.price_div)
            and self.price_div >= 0.0
            and self.confidence != "none"
        )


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
    stat_deltas: Mapping[str, float] = field(default_factory=dict)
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
        "unpriced_what_if_promising",
        "unpriced_what_if_weak",
    ]
    explanation: str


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
        marks_corrupted=True,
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
        marks_corrupted=True,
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
    "Vaal Catalysing Infuser": SpecialCurrencyRule(
        currency_name="Vaal Catalysing Infuser",
        mechanism="vaal_quality_infuser",
        allowed_rarities=("Unique", "Rare", "Magic", "Normal"),
        requires_corrupted=False,
        marks_corrupted=True,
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
        source_ref="data/poe2db_1.0/Omen_of_Sanctification.txt",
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
# 4. Template Matching & Roll/Tier Legality Helpers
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


def match_mod_line_to_templates(
    rendered_line: str,
    templates: Sequence[str],
    *,
    tier: str | None = None,
    item_name: str = "Item",
) -> tuple[str | None, list[str]]:
    """Match a concrete mod line against a list of PoE2DB templates and validate numeric rolls & `roll_policy`.

    Also handles PoE2's negative-reduced inversion (e.g. template `(-40—40)% reduced Attack Damage while Surrounded`
    matches concrete `30% increased Attack Damage while Surrounded`, treating `30% increased` as `-30` on `[-40, 40]`
    with `higher_is_better=False` -> position `(40 - (-30)) / 80 = 0.875`!).
    """
    line = _norm_ws(rendered_line)
    # Handle both exact match and negative-reduced <-> positive-increased phrasing
    for tmpl in templates:
        pat, ranges = _template_to_regex_and_ranges(tmpl)
        m = pat.match(line)
        inverted_reduced = False
        if m is None and "reduced" in tmpl.lower() and "increased" in line.lower():
            # Try matching `(-X—X)% reduced ...` against `Y% increased ...`
            alt_tmpl = re.sub(r"\breduced\b", "increased", tmpl, count=1, flags=re.IGNORECASE)
            pat2, ranges2 = _template_to_regex_and_ranges(alt_tmpl)
            m = pat2.match(line)
            if m is not None and ranges2 and ranges2[0][0] < 0.0 < ranges2[0][1]:
                ranges = ranges2
                inverted_reduced = True
        if m is None and "slower" in tmpl.lower() and "faster" in line.lower():
            alt_tmpl = re.sub(r"\bslower\b", "faster", tmpl, count=1, flags=re.IGNORECASE)
            pat2, ranges2 = _template_to_regex_and_ranges(alt_tmpl)
            m = pat2.match(line)
            if m is not None and ranges2 and ranges2[0][0] < 0.0 < ranges2[0][1]:
                ranges = ranges2
                inverted_reduced = True

        if m is None:
            continue

        errs: list[str] = []
        rolls: list[rp.UniqueRoll] = []
        for idx, (lo, hi) in enumerate(ranges):
            raw_v = float(m.group(idx + 1))
            if inverted_reduced and idx == 0:
                # Positive "Y% increased" corresponds to -Y on the "(-X..X)% reduced" scale (lower is better!)
                check_v = -raw_v
                higher_better = False
            else:
                check_v = raw_v
                # If template says "reduced ... on you" or "less ..." or "Lose ..." with positive range, lower is better
                low_tmpl = tmpl.lower()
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


def get_ordinary_enchant_templates_for_class(item_class: str) -> list[str]:
    """Return all PoE2 1.0 ordinary Vaal Orb Corrupted Enchantment templates legal for `item_class`."""
    raw = load_special_currencies_datamine().get("ordinary_vaal_corrupted_enchants", {})
    key_map: dict[str, tuple[str, ...]] = {
        "Amulets": ("Amulets",),
        "Rings": ("Rings",),
        "Belts": ("Belts",),
        "Body Armours": ("BodyArmours_DEX_INT", "BodyArmours_STR_DEX_INT"),
        "Helmets": ("Helmets_DEX_INT", "Helmets_STR"),
        "Gloves": ("Gloves_STR", "Gloves_DEX_INT"),
        "Boots": ("Boots_DEX", "Boots_DEX_INT"),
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
    # Include armour-type local defence enchants (Armour / Evasion / ES / hybrids) on Body Armours
    if item_class == "Body Armours":
        for extra in (
            "(15—25)% increased Armour",
            "(15—25)% increased Evasion Rating",
            "(15—25)% increased Energy Shield",
            "(15—25)% increased Armour and Evasion",
            "(15—25)% increased Armour and Energy Shield",
        ):
            if extra not in seen:
                seen.append(extra)
    return seen


# ===========================================================================
# 5. Deterministic Legality Validators
# ===========================================================================


def validate_vaal_cultivation(
    unique_name: str,
    lost_explicits: Sequence[str],
    added_cultivated: Sequence[str],
    *,
    is_base_corrupted: bool = True,
    tier: str = "late",
) -> list[str]:
    """Validate a `Vaal Cultivation Orb` outcome against exact PoE2 1.0 datamine & 1.0.0 version history."""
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
    if not (1 <= len(added_cultivated) <= spec.max_replacements):
        errors.append(
            f"{unique_name}: Vaal Cultivation Orb replaces 1..{spec.max_replacements} modifiers, got {len(added_cultivated)} added."
        )
    if len(lost_explicits) != len(added_cultivated):
        errors.append(
            f"{unique_name}: Vaal Cultivation Orb replaces modifiers 1-for-1 (lost={len(lost_explicits)} != added={len(added_cultivated)})."
        )

    # Check every lost explicit is genuinely replaceable and NOT protected by 1.0.0 rules
    if spec.replaceable_explicits or spec.protected_explicits:
        for lost in lost_explicits:
            prot_match, _ = match_mod_line_to_templates(lost, spec.protected_explicits, item_name=unique_name)
            if prot_match is not None:
                errors.append(
                    f"{unique_name}: modifier {lost!r} is PROTECTED in PoE2 1.0 and cannot be removed by Vaal Cultivation Orb."
                )
                continue
            if spec.replaceable_explicits:
                repl_match, _ = match_mod_line_to_templates(lost, spec.replaceable_explicits, item_name=unique_name)
                if repl_match is None:
                    errors.append(
                        f"{unique_name}: lost modifier {lost!r} is not in its replaceable explicit pool {list(spec.replaceable_explicits)}."
                    )

    # Check every added cultivated mod belongs to THIS item's exact cultivated pool & obeys roll_policy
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
    extra_socket: bool = False,
    already_corrupted: bool = False,
    already_sanctified: bool = False,
    use_architect_orb: bool = False,
    tier: str = "late",
    item_name: str = "Item",
) -> list[str]:
    """Validate an ordinary `Vaal Orb` (or `Architect's Orb` double-corrupt) outcome."""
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
    if extra_socket and item_class not in SOCKETABLE_ITEM_CLASSES:
        errors.append(f"{item_name}: item class {item_class!r} cannot receive +1 Augment Socket.")
    if enchant_line is not None:
        pool = get_ordinary_enchant_templates_for_class(item_class)
        if not pool:
            errors.append(
                f"{item_name}: no PoE2 1.0 Vaal Orb Corrupted Enchantment pool registered for {item_class!r}."
            )
        else:
            _, match_errs = match_mod_line_to_templates(enchant_line, pool, tier=tier, item_name=item_name)
            errors.extend(match_errs)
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
    """Validate an `Orb of Sacrifice` (`Yaomac's`/`Kopec's`/`Kamasa's`/`Yugul's`) outcome."""
    errors: list[str] = []
    if rarity != "Rare":
        errors.append(f"{item_name}: Orbs of Sacrifice apply ONLY to Corrupted Rare items (got rarity={rarity!r}).")
    if not is_corrupted:
        errors.append(
            f"{item_name}: Orbs of Sacrifice require the Rare item to already be Corrupted with a Corruption Enchantment."
        )
    if item_class not in SACRIFICE_ORB_BY_ITEM_CLASS:
        errors.append(f"{item_name}: no Orb of Sacrifice applies to item class {item_class!r}.")
    if not removed_explicit.strip():
        errors.append(
            f"{item_name}: Orb of Sacrifice always removes 1 random explicit modifier; removed_explicit must be specified."
        )
    max_rem = 2 if item_class == "Jewels" else 5
    if remaining_explicit_count > max_rem:
        errors.append(
            f"{item_name}: after Orb of Sacrifice removes 1 explicit modifier, remaining explicit count must be <= {max_rem} (got {remaining_explicit_count})."
        )
    pairs = SACRIFICE_UPGRADE_PAIRS.get(item_class, {})
    if pairs:
        base_tmpl, base_errs = match_mod_line_to_templates(base_enchant, list(pairs.keys()), item_name=item_name)
        if base_tmpl is None:
            errors.append(
                f"{item_name}: base enchant {base_enchant!r} has no registered Sacrifice upgrade for {item_class!r}."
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
        errors.append(f"{item_name}: no Vaal Quality Infuser applies to item class {item_class!r}.")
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


def validate_special_variant(variant: SpecialVariantCandidate, tier: str | None = None) -> list[str]:
    """Run complete PoE2 1.0 legality & `core.roll_policy` validation on a `SpecialVariantCandidate`."""
    t = variant.min_tier if tier is None else tier.strip().lower()
    if t not in rp.TIERS:
        return [f"{variant.variant_id}: unknown tier {t!r}"]
    errors: list[str] = []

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
        if variant.rarity != "Rare":
            errors.append(f"{variant.variant_id}: orb_of_sacrifice applies ONLY to Rare items.")
        if len(variant.added_lines) != 1:
            errors.append(f"{variant.variant_id}: orb_of_sacrifice must specify 1 upgraded enchant line.")
        if len(variant.lost_lines) != 1:
            errors.append(f"{variant.variant_id}: orb_of_sacrifice must account for 1 removed explicit modifier.")
        pairs = SACRIFICE_UPGRADE_PAIRS.get(variant.item_class, {})
        if variant.added_lines and pairs:
            _, up_errs = match_mod_line_to_templates(
                variant.added_lines[0],
                list(pairs.values()),
                tier=t,
                item_name=variant.display_name,
            )
            errors.extend(up_errs)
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
        if variant.is_sanctified:
            errors.append(f"{variant.variant_id}: Sanctified items cannot be modified by Architect's Orb.")
        if variant.added_lines:
            errors.extend(
                validate_ordinary_corruption(
                    variant.item_class,
                    variant.added_lines[0],
                    extra_socket=variant.extra_sockets > 0,
                    already_corrupted=True,
                    use_architect_orb=True,
                    tier=t,
                    item_name=variant.display_name,
                )
            )

    # Pricing integrity guard: never claim verified pricing without a concrete numeric price & confidence
    if variant.pricing.status == "priced_verified":
        if (
            variant.pricing.price_div is None
            or variant.pricing.confidence == "none"
            or variant.pricing.listing_count <= 0
        ):
            errors.append(
                f"{variant.variant_id}: priced_verified requires price_div, confidence != 'none', and listing_count > 0."
            )
    elif variant.pricing.price_div is not None:
        errors.append(
            f"{variant.variant_id}: unpriced_what_if must have price_div=None (use expected_craft_cost_floor_div for analytical floor)."
        )

    return errors


# ===========================================================================
# 6. Market Pricing Helpers & Break-Even Evaluator
# ===========================================================================


def _price_from_snapshot(
    key: str,
    *,
    base_unique_key: str | None = None,
    outcome_probability: float | None = None,
    orb_cost_div: float = 0.0,
    break_even_note: str = "",
) -> MarketPriceEvidence:
    """Resolve dated market pricing from `special_variant_market_2026-12-16.json`, or cleanly emit unpriced what-if."""
    snap = load_market_snapshot()
    league = str(snap.get("league", CURRENCY_MARKET_LEAGUE))
    sdate = str(snap.get("snapshot_date", CURRENCY_MARKET_SNAPSHOT_DATE))
    base_prices: dict = snap.get("base_uniques", {})
    variants: dict = snap.get("variants", {})

    base_div: float | None = None
    if base_unique_key and base_unique_key in base_prices:
        bv = base_prices[base_unique_key].get("price_div")
        if bv is not None:
            base_div = round(float(bv), 4)

    craft_floor: float | None = None
    if outcome_probability is not None and outcome_probability > 0.0:
        b_cost = base_div if base_div is not None else 0.0
        craft_floor = round((b_cost + orb_cost_div) / outcome_probability, 3)

    rec = variants.get(key)
    if (
        rec
        and rec.get("status") == "priced_verified"
        and rec.get("price_div") is not None
        and int(rec.get("listing_count", 0)) > 0
    ):
        p_div = round(float(rec["price_div"]), 4)
        p_lo = round(float(rec["price_low_div"]), 4) if rec.get("price_low_div") is not None else p_div
        p_hi = round(float(rec["price_high_div"]), 4) if rec.get("price_high_div") is not None else p_div
        inc_div = round(max(0.0, p_div - base_div), 4) if base_div is not None else None
        return MarketPriceEvidence(
            status="priced_verified",
            price_div=p_div,
            price_low_div=p_lo,
            price_high_div=p_hi,
            base_item_price_div=base_div,
            incremental_price_div=inc_div,
            listing_count=int(rec["listing_count"]),
            source=str(rec.get("source", "pathofexile.com/api/trade2 (securable)")),
            league=league,
            snapshot_date=sdate,
            confidence=rec.get("confidence", "medium"),
            outcome_probability=outcome_probability,
            expected_craft_cost_floor_div=craft_floor,
            break_even_note=break_even_note or str(rec.get("note", "")),
        )

    return MarketPriceEvidence(
        status="unpriced_what_if",
        price_div=None,
        price_low_div=None,
        price_high_div=None,
        base_item_price_div=base_div,
        incremental_price_div=None,
        listing_count=int(rec.get("listing_count", 0)) if rec else 0,
        source=str(rec.get("source", "unavailable")) if rec else "unavailable",
        league=league,
        snapshot_date=sdate,
        confidence="none",
        outcome_probability=outcome_probability,
        expected_craft_cost_floor_div=craft_floor,
        break_even_note=break_even_note
        or "No reliable public market listings for this exact rolled outcome; excluded from verified affordable wins.",
    )


def compute_break_even_threshold(
    variant: SpecialVariantCandidate,
    *,
    delta_dps_pct: float,
    delta_ehp_pct: float,
    baseline_div_per_1pct_upgrade: float,
    stage_budget_div: float,
    ehp_weight: float = 0.65,
) -> BreakEvenReport:
    """Compute realistic break-even price threshold and affordability verdict for a special variant.

    * Unpriced variants (`not variant.pricing.is_verified_priced`) NEVER return `is_verified_affordable_win=True`.
    * `composite_gain_pct = delta_dps_pct + ehp_weight * delta_ehp_pct`.
    * `max_justified_price_div = min(stage_budget_div, max(0.0, composite_gain_pct * baseline_div_per_1pct_upgrade))`.
    """
    comp_gain = round(float(delta_dps_pct) + float(ehp_weight) * float(delta_ehp_pct), 3)
    raw_val = max(0.0, comp_gain * max(0.0, float(baseline_div_per_1pct_upgrade)))
    max_justified = round(min(float(stage_budget_div), raw_val), 3)

    if variant.pricing.is_verified_priced:
        p = float(variant.pricing.price_div)  # type: ignore[arg-type]
        affordable_win = comp_gain > 0.0 and p <= max_justified + 1e-9 and p <= stage_budget_div + 1e-9
        verdict: Literal[
            "verified_affordable_win",
            "verified_overpriced",
            "unpriced_what_if_promising",
            "unpriced_what_if_weak",
        ] = "verified_affordable_win" if affordable_win else "verified_overpriced"
        expl = (
            f"Verified {variant.pricing.league} ({variant.pricing.snapshot_date}) price {p:.2f} Div "
            f"(n={variant.pricing.listing_count}, {variant.pricing.confidence} conf) vs break-even {max_justified:.2f} Div "
            f"(stage cap {stage_budget_div:.2f} Div, +{comp_gain:.2f}% composite gain)."
        )
        return BreakEvenReport(
            variant_id=variant.variant_id,
            composite_gain_pct=comp_gain,
            max_justified_price_div=max_justified,
            stage_budget_div=float(stage_budget_div),
            verified_price_div=p,
            is_verified_affordable_win=affordable_win,
            verdict=verdict,
            explanation=expl,
        )

    promising = comp_gain > 0.0 and max_justified > 0.0
    verdict = "unpriced_what_if_promising" if promising else "unpriced_what_if_weak"
    floor_txt = (
        f"; theoretical craft floor ~{variant.pricing.expected_craft_cost_floor_div:.2f} Div"
        if variant.pricing.expected_craft_cost_floor_div is not None
        else ""
    )
    expl = (
        f"UNPRICED WHAT-IF (excluded from verified affordable wins): +{comp_gain:.2f}% composite gain justifies up to "
        f"{max_justified:.2f} Div (stage cap {stage_budget_div:.2f} Div{floor_txt})."
    )
    return BreakEvenReport(
        variant_id=variant.variant_id,
        composite_gain_pct=comp_gain,
        max_justified_price_div=max_justified,
        stage_budget_div=float(stage_budget_div),
        verified_price_div=None,
        is_verified_affordable_win=False,
        verdict=verdict,
        explanation=expl,
    )


# ===========================================================================
# 7. Concrete Curated Variants Catalog (Invoker Dagger & MAA Sword)
# ===========================================================================


@functools.lru_cache(maxsize=1)
def get_all_special_variants() -> dict[str, SpecialVariantCandidate]:
    """Return the complete deterministic catalog of PoE2 1.0 special-currency variants for Invoker & MAA."""
    cp = get_currency_prices_div()
    vaal_div = cp.get("Vaal Orb", 0.0062)
    cult_div = cp.get("Vaal Cultivation Orb", 0.5738)
    yaomac_div = cp.get("Yaomac's Orb of Sacrifice", 0.0304)
    kopec_div = cp.get("Kopec's Orb of Sacrifice", 0.0408)
    kamasa_div = cp.get("Kamasa's Orb of Sacrifice", 0.1527)
    bs_inf_div = cp.get("Vaal Blacksmith's Infuser", 0.4308)
    ar_inf_div = cp.get("Vaal Armourer's Infuser", 0.1460)
    sanct_div = cp.get("Omen of Sanctification", 0.3099) + 1.0  # Omen + 1 Divine Orb

    # Note: Ordinary Vaal Orb has ~25% chance to hit an Enchantment outcome, split across N equal-weight enchants
    # (exact enchant count from PoE2DB: Amulets=12, Rings=12, Belts=12, Helmets=9, Gloves=9, Body=9, Boots=10, Weapons=12).
    # Vaal Cultivation Orb replaces 1 or 2 random mods from R replaceable mods with M cultivated mods.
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
            pricing=_price_from_snapshot(
                "hinekora_mana_leech_2pct",
                base_unique_key="Hinekora's Sight",
                outcome_probability=0.25 / 12.0,
                orb_cost_div=vaal_div,
                break_even_note="Solves physical attack mana sustain on Invoker Dagger (frees Mana Regen/Leech suffixes) & Early/non-BM MAA Sword.",
            ),
            source_evidence="data/poe2db_1.0/Hinekoras_Sight.txt:15-20,52-55",
            notes="Ordinary Vaal Orb Corrupted Enchantment (1/12 enchant pool); preserves 1.0 Req Lv 24 & Inevitable Attack Critical Hits.",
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
            pricing=_price_from_snapshot(
                "hinekora_life_leech_3pct",
                base_unique_key="Hinekora's Sight",
                outcome_probability=0.25 / 12.0,
                orb_cost_div=vaal_div,
                break_even_note="High-value Life Leech source (synergizes directly with Blood Magic MAA Sword and Soul Tether ES overleech).",
            ),
            source_evidence="data/poe2db_1.0/Hinekoras_Sight.txt:15-18,52-55",
            notes="Ordinary Vaal Orb Corrupted Enchantment (1/12 enchant pool).",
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
            pricing=_price_from_snapshot(
                "hinekora_plus1_all_skills",
                base_unique_key="Hinekora's Sight",
                outcome_probability=0.25 / 12.0,
                orb_cost_div=vaal_div,
                break_even_note="Premium DPS corruption scaling attack, herald, mark, and spirit gem levels simultaneously.",
            ),
            source_evidence="data/poe2db_1.0/Hinekoras_Sight.txt:31-32,52-55",
            notes="Ordinary Vaal Orb Corrupted Enchantment (1/12 enchant pool); check mana/life cost scaling.",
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
            pricing=_price_from_snapshot(
                "hinekora_max_ele_res_1pct",
                base_unique_key="Hinekora's Sight",
                outcome_probability=0.25 / 12.0,
                orb_cost_div=vaal_div,
                break_even_note="~4% less elemental hit damage taken across all 3 elements on top of Inevitable Crits.",
            ),
            source_evidence="data/poe2db_1.0/Hinekoras_Sight.txt:22-23,52-55",
            notes="Ordinary Vaal Orb Corrupted Enchantment (1/12 enchant pool).",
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
            pricing=_price_from_snapshot(
                "hinekora_all_ele_res_8pct",
                base_unique_key="Hinekora's Sight",
                outcome_probability=0.25 / 12.0,
                orb_cost_div=vaal_div,
                break_even_note="Eases Zero Expedition Boons (-45% Ele Res) suffix pressure (24% total Ele Res).",
            ),
            source_evidence="data/poe2db_1.0/Hinekoras_Sight.txt:25-26,52-55",
            notes="Roll 8% in [5, 10] (position 0.60, Mid/Late/Chase legal).",
        ),
        # -------------------------------------------------------------------
        # B. Cultivated Vaal Uniques (Vaal Cultivation Orb on Corrupted Vaal Uniques)
        #    Strictly tracks lost explicit(s) & 1.0.0 version-history rules!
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
                "+52 to maximum Energy Shield",
                "+26 to Intelligence",
                "Excess Life Recovery from Leech is applied to Energy Shield",
            ),
            stat_deltas={"inc_es_recovery_rate": 13.0, "soul_tether": 1.0, "es_degen_removed": 1.0},
            pricing=_price_from_snapshot(
                "soul_tether_cult_es_recovery_no_degen",
                base_unique_key="Soul Tether",
                # 4 replaceable mods, 4 cultivated mods; ~1/4 hit degen * 1/4 hit ES recov (~1/16 for 1-mod swap)
                outcome_probability=1.0 / 16.0,
                orb_cost_div=vaal_div + cult_div,
                break_even_note="Keeps ES Overleech while deleting Soul Tether's 5% ES/s drain + adding 13% ES Recovery Rate.",
            ),
            source_evidence="data/poe2db_1.0/Soul_Tether.txt:80-115; Vaal_Cultivation_Orb.txt",
            notes="13% in [10, 15] (pos 0.60, Mid/Late/Chase legal). Must verify 'Excess Life Recovery from Leech' was kept.",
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
                "+52 to maximum Energy Shield",
                "+26 to Intelligence",
                "Excess Life Recovery from Leech is applied to Energy Shield",
            ),
            stat_deltas={"life_regen_to_es": 1.0, "soul_tether": 1.0, "es_degen_removed": 1.0},
            pricing=_price_from_snapshot(
                "soul_tether_cult_regen_to_es_no_degen",
                base_unique_key="Soul Tether",
                outcome_probability=1.0 / 16.0,
                orb_cost_div=vaal_div + cult_div,
                break_even_note="Converts passive/gear Life Regen directly into ES while preserving ES Overleech and removing 5% ES/s drain (caution on Blood Magic MAA).",
            ),
            source_evidence="data/poe2db_1.0/Soul_Tether.txt:80-115; Vaal_Cultivation_Orb.txt",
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
            pricing=_price_from_snapshot(
                "hateforge_cult_25as_no_rage_loss",
                base_unique_key="Hateforge",
                # 5 replaceable mods, 3 cultivated mods -> ~1/15 to replace 'Lose all Rage' specifically with 25% AS
                outcome_probability=1.0 / 15.0,
                orb_cost_div=vaal_div + cult_div,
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
            pricing=_price_from_snapshot(
                "hateforge_cult_glory_rage_no_rage_loss",
                base_unique_key="Hateforge",
                outcome_probability=1.0 / 15.0,
                orb_cost_div=vaal_div + cult_div,
                break_even_note="Conservative live card roll +9 in [8, 10] (pos 0.50); adds +13 total Max Rage when Glory skill is active (e.g. War Banner / Ancestral Cry).",
            ),
            source_evidence="data/poe2db_1.0/Hateforge.txt; Vaal_Cultivation_Orb.txt",
            notes="Uses conservative live PoE2DB card range +(8-10) (0.5.0 VH mentions +16-30).",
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
                "180% increased Armour",
                "+130 to maximum Life",
                "Leech 10% of Physical Attack Damage as Life",
                "Vaal Pact",
            ),
            stat_deltas={"inc_life": 8.0, "flat_life": 130.0, "phys_life_leech": 10.0, "vaal_pact": 1.0},
            pricing=_price_from_snapshot(
                "atziris_acuity_cult_pct_life",
                base_unique_key="Atziri's Acuity",
                # 3 replaceable mods (Armour, Life, Blood Loss); Leech 10% & Vaal Pact are PROTECTED in 1.0!
                outcome_probability=1.0 / 9.0,
                orb_cost_div=vaal_div + cult_div,
                break_even_note="1.0.0 rework grants Vaal Pact + 10% Phys Life Leech (both protected!) + 130 flat Life + cultivated 8% inc max Life.",
            ),
            source_evidence="data/poe2db_1.0/Atziris_Acuity.txt (0.5.0 & 1.0.0 VH); Vaal_Cultivation_Orb.txt",
            notes="8% in [5, 10] (pos 0.60, Mid/Late/Chase legal). Note Vaal Pact disables Life Regeneration — incompatible with pure regen setups, awesome for instant leech.",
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
            pricing=_price_from_snapshot(
                "atziris_step_cult_defl_moving_no_pen",
                base_unique_key="Atziri's Step",
                # 6 replaceable mods, 3 cultivated mods -> ~1/18
                outcome_probability=1.0 / 18.0,
                orb_cost_div=vaal_div + cult_div,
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
            pricing=_price_from_snapshot(
                "atziris_step_cult_flat_ev_no_pen",
                base_unique_key="Atziri's Step",
                outcome_probability=1.0 / 18.0,
                orb_cost_div=vaal_div + cult_div,
                break_even_note="Adds +110 local flat Evasion (scales with 104% inc EV + 20%Q to ~815 EV boots!) while removing Deflection mitigation penalty.",
            ),
            source_evidence="data/poe2db_1.0/Atziris_Step.txt; Vaal_Cultivation_Orb.txt",
            notes="110 in [50, 150] (pos 0.60, Mid/Late/Chase legal).",
        ),
        SpecialVariantCandidate(
            variant_id="powertread_cult_crit_dmg_pc",
            display_name="Cultivated Powertread (+36% Crit Dmg Bonus on Power Charge Consumed)",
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
                "18% increased Movement Speed",
                "72% increased Evasion and Energy Shield",
                "+1 to Maximum Power Charges",
                "20% chance when you spawn a Remnant for it to be a Power Charge Remnant instead",
            ),
            stat_deltas={"inc_ms": 18.0, "max_power_charges": 1.0, "inc_crit_dmg_power_charge_recent": 24.0},
            pricing=_price_from_snapshot(
                "powertread_cult_crit_dmg_pc",
                base_unique_key="Powertread",
                # Positive roll (>= +20% inc = <= -20% reduced on [-60, 60] -> ~1/3 of rolls) * 1/4 mod * 1/3 pool
                outcome_probability=1.0 / 36.0,
                orb_cost_div=vaal_div + cult_div,
                break_even_note="1.0.0 Powertread grants Power Leylines + +1 Max Power Charge; negative-reduced cultivated roll grants +24% (Late pos 0.70) to +36% (Chase pos 0.80) inc Crit Damage Bonus.",
            ),
            source_evidence="data/poe2db_1.0/Powertread.txt (1.0.0 VH); Vaal_Cultivation_Orb.txt",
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
            pricing=_price_from_snapshot(
                "constricting_command_cult_surrounded_atk",
                base_unique_key="Constricting Command",
                outcome_probability=1.0 / 48.0,
                orb_cost_div=vaal_div + cult_div,
                break_even_note="Keeps 'Require 3 fewer enemies to be Surrounded' (unlocks Surrounded passives in boss/pack fights) + adds +24% Attack Damage while Surrounded (pos 0.80 on [-40, 40]).",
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
            pricing=_price_from_snapshot(
                "zerphis_serape_cult_boss_soul_eater",
                base_unique_key="Zerphi's Serape",
                outcome_probability=1.0 / 20.0,
                orb_cost_div=vaal_div + cult_div,
                break_even_note="Enables Soul Eater stacks directly on Pinnacle Bosses (1 Soul per 0.5s on Hit) on a ~985 EV / ~304 ES Reckoner Jacket with Tailwind on Stealth.",
            ),
            source_evidence="data/poe2db_1.0/Zerphis_Serape.txt (1.0.0 VH); Vaal_Cultivation_Orb.txt",
            notes="1.0.0 rework on Reckoner Jacket (EV 234, ES 72, Tailwind on Stealth). Must preserve 'Soul Eater' explicit!",
        ),
        SpecialVariantCandidate(
            variant_id="atziris_splendour_cult_cost_eff",
            display_name="Cultivated Atziri's Splendour (16% Cost Efficiency; 6 Soul Core Sockets)",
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
                "Has 6 Augment Sockets (Hidden)",
            ),
            stat_deltas={
                "cost_efficiency": 16.0,
                "fire_res": 16.0,
                "cold_res": 16.0,
                "light_res": 16.0,
                "corrupted_gem_lv": 1.0,
            },
            pricing=_price_from_snapshot(
                "atziris_splendour_cult_cost_eff",
                base_unique_key="Atziri's Splendour",
                outcome_probability=1.0 / 32.0,
                orb_cost_div=vaal_div + cult_div,
                break_even_note="6 Soul Core sockets + +1 Corrupted Skill Gems + cultivated 16% Cost Efficiency (or Soul Core effect).",
            ),
            source_evidence="data/poe2db_1.0/Atziris_Splendour.txt; Vaal_Cultivation_Orb.txt",
            notes="16% in [10, 20] (pos 0.60). Only Soul Cores can be socketed.",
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
                "+40 to Evasion Rating",
                "+40 to maximum Energy Shield",
                "You count as on Full Mana while at 90% of maximum Mana or above",
                "12% increased Skill Speed while on Full Mana",
            ),
            stat_deltas={"phys_mana_leech": 5.0, "inc_skill_speed_full_mana": 12.0},
            pricing=_price_from_snapshot(
                "idle_hands_cult_mana_leech",
                base_unique_key="Idle Hands",
                outcome_probability=1.0 / 20.0,
                orb_cost_div=vaal_div + cult_div,
                break_even_note="1.0.0 Idle Hands (12% Skill Speed on Full Mana) + cultivated 5% Phys Mana Leech keeps Full Mana permanently active; trades off +2 Melee Rare Gloves.",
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
            pricing=_price_from_snapshot(
                "the_adorned_cult_rare_jewels",
                base_unique_key="The Adorned",
                # 10 cultivated mods on The Adorned -> 1/10 to hit Rare Jewels mod
                outcome_probability=1.0 / 10.0,
                orb_cost_div=vaal_div + cult_div,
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
            pricing=_price_from_snapshot(
                "fidelio_vaal_spirit_26",
                base_unique_key="Fidelio",
                outcome_probability=0.25 / 9.0,
                orb_cost_div=vaal_div,
                break_even_note="Unlocks extra Spirit buff/Herald on non-Lead-Me-Through-Grace Invoker (note: stripped if Lead Me Through Grace is allocated!).",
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
            pricing=_price_from_snapshot(
                "fidelio_vaal_power_charge",
                base_unique_key="Fidelio",
                outcome_probability=0.25 / 9.0,
                orb_cost_div=vaal_div,
                break_even_note="+1 Maximum Power Charge on Fidelio (synergizes with Power Charge Invoker scaling).",
            ),
            source_evidence="data/poe2db_1.0/Fidelio.txt",
            notes="Ordinary Vaal Orb Corrupted Enchantment (1/9 Helm pool).",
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
            pricing=_price_from_snapshot(
                "blood_price_vaal_spirit_26",
                base_unique_key="Blood Price",
                outcome_probability=0.25 / 9.0,
                orb_cost_div=vaal_div,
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
            pricing=_price_from_snapshot(
                "blood_price_vaal_max_cold_res_2",
                base_unique_key="Blood Price",
                outcome_probability=0.25 / 9.0,
                orb_cost_div=vaal_div,
                break_even_note="Adds +2% Max Cold Res on Blood Price (2 in [1, 3], pos 0.50).",
            ),
            source_evidence="data/poe2db_1.0/Blood_Price.txt",
            notes="Ordinary Vaal Orb Corrupted Enchantment (1/9 Helm pool).",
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
            pricing=_price_from_snapshot(
                "sorrowshroud_vaal_max_ele_res_1pct",
                base_unique_key="Sorrowshroud",
                outcome_probability=0.25 / 9.0,
                orb_cost_div=vaal_div,
                break_even_note="Adds +1% all Max Ele Res to Sorrowshroud (mutually exclusive with 3rd Augment Socket).",
            ),
            source_evidence="data/poe2db_1.0/Sorrowshroud.txt",
            notes="Ordinary Vaal Orb Corrupted Enchantment (1/9 Body pool).",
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
            pricing=_price_from_snapshot(
                "cloak_of_flame_vaal_max_ele_res_1pct",
                base_unique_key="Cloak of Flame",
                outcome_probability=0.25 / 9.0,
                orb_cost_div=vaal_div,
                break_even_note="Directly amplifies Cloak of Flame's 50% Phys taken as Fire mitigation via +1% Max Fire/Cold/Light Res.",
            ),
            source_evidence="data/poe2db_1.0/Cloak_of_Flame.txt",
            notes="Ordinary Vaal Orb Corrupted Enchantment (1/9 Body pool).",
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
            pricing=_price_from_snapshot(
                "mageblood_vaal_endurance_charge",
                base_unique_key="Mageblood",
                outcome_probability=0.25 / 12.0,
                orb_cost_div=vaal_div,
                break_even_note="Chase-only corruption on 250+ Div Mageblood; usually unpriced/illiquid for exact 40% dup + 2-charm rolls.",
            ),
            source_evidence="data/poe2db_1.0/Mageblood.txt",
            notes="Ordinary Vaal Orb Corrupted Enchantment (1/12 Belt pool).",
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
            pricing=_price_from_snapshot(
                "agnar_vaal_as_7pct",
                base_unique_key="Agnar",
                outcome_probability=0.25 / 12.0,
                orb_cost_div=vaal_div,
                break_even_note="Local 7% increased Attack Speed directly multiplies Agnar's Cold-per-level DPS (7 in [6, 8], pos 0.50).",
            ),
            source_evidence="data/poe2db_1.0/Agnar.txt",
            notes="Ordinary Vaal Orb Corrupted Enchantment (1/12 2H Sword pool).",
        ),
        # -------------------------------------------------------------------
        # D. Rare Item Special Currency Variants (Ordinary Vaal, Orbs of Sacrifice,
        #    Vaal Infusers, Omen of Sanctification)
        #    Note: Rare outcomes depend heavily on the underlying 5-6 mod rare base,
        #    so exact market listings are typically unpriced_what_if with analytical
        #    odds + break-even thresholds — NEVER fabricated!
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
            pricing=_price_from_snapshot(
                "rare_gloves_vaal_plus1_melee",
                outcome_probability=0.25 / 9.0,
                orb_cost_div=vaal_div,
                break_even_note="Stacks with explicit +2 Melee Skills suffix for +3 Melee Gloves; 1/36 single-attempt odds on finished rare gloves.",
            ),
            source_evidence="data/poe2db_1.0/Gloves.txt",
            notes="Unpriced what-if (price depends on underlying rare gloves); use compute_break_even_threshold in optimizer.",
        ),
        SpecialVariantCandidate(
            variant_id="rare_gloves_kopec_plus2_melee",
            display_name="Rare Gloves (Kopec's Sacrifice: +2 Melee Skills, -1 random explicit)",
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
            lost_lines=("1 random explicit modifier removed by Kopec's Orb of Sacrifice",),
            stat_deltas={"melee_gem_lv": 2.0, "rare_explicit_slots_delta": -1.0},
            pricing=_price_from_snapshot(
                "rare_gloves_kopec_plus2_melee",
                # Must hit +1 Melee enchant (1/36) AND Kopec's Sacrifice not delete the core +2 Melee suffix (5/6)
                outcome_probability=(0.25 / 9.0) * (5.0 / 6.0),
                orb_cost_div=vaal_div + kopec_div,
                break_even_note="Upgrades +1 -> +2 Melee Skills enchant (+4 Melee Gloves total!) at the cost of losing 1 of 6 explicit affixes (5-mod rare).",
            ),
            source_evidence="data/poe2db_1.0/Kopecs_Orb_of_Sacrifice.txt",
            notes="Rare Gloves ONLY (illegal on Uniques). Optimizer must drop 1 explicit affix when simulating.",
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
            pricing=_price_from_snapshot(
                "rare_amulet_vaal_mana_leech_2pct",
                outcome_probability=0.25 / 12.0,
                orb_cost_div=vaal_div,
                break_even_note="Alternative to Hinekora's Sight when running a Rare Solar/Amber Amulet (+Spirit/+Melee/+Crit).",
            ),
            source_evidence="data/poe2db_1.0/Hinekoras_Sight.txt:15-20; Vaal_Orb.txt",
            notes="Unpriced what-if (rare base dependent).",
        ),
        SpecialVariantCandidate(
            variant_id="rare_amulet_kamasa_plus2_all_skills",
            display_name="Rare Amulet (Kamasa's Sacrifice: +2 all Skills, -1 random explicit)",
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
            lost_lines=("1 random explicit modifier removed by Kamasa's Orb of Sacrifice",),
            stat_deltas={"all_gem_lv": 2.0, "rare_explicit_slots_delta": -1.0},
            pricing=_price_from_snapshot(
                "rare_amulet_kamasa_plus2_all_skills",
                outcome_probability=(0.25 / 12.0) * (5.0 / 6.0),
                orb_cost_div=vaal_div + kamasa_div,
                break_even_note="Massive +2 to Level of all Skills on a 5-mod Rare Solar Amulet (illegal on Hinekora's Sight!).",
            ),
            source_evidence="data/poe2db_1.0/Kamasas_Orb_of_Sacrifice.txt",
            notes="Rare Amulet ONLY (illegal on Uniques). Optimizer must drop 1 explicit affix when simulating.",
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
            pricing=_price_from_snapshot(
                "rare_helm_vaal_spirit_26",
                outcome_probability=0.25 / 9.0,
                orb_cost_div=vaal_div,
                break_even_note="+26 Spirit on Rare Helm (only valuable when Lead Me Through Grace is NOT allocated).",
            ),
            source_evidence="data/poe2db_1.0/Helmets.txt",
            notes="26 in [20, 30] (pos 0.60).",
        ),
        SpecialVariantCandidate(
            variant_id="rare_helm_kopec_spirit_46",
            display_name="Rare Helmet (Kopec's Sacrifice: +46 Spirit, -1 random explicit)",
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
            lost_lines=("1 random explicit modifier removed by Kopec's Orb of Sacrifice",),
            stat_deltas={"spirit": 46.0, "rare_explicit_slots_delta": -1.0},
            pricing=_price_from_snapshot(
                "rare_helm_kopec_spirit_46",
                outcome_probability=(0.25 / 9.0) * (5.0 / 6.0),
                orb_cost_div=vaal_div + kopec_div,
                break_even_note="Upgrades Helm +Spirit enchant to +46 Spirit (46 in [40, 50], pos 0.60) on a 5-mod Rare Helm; unlocks a full extra Spirit buff.",
            ),
            source_evidence="data/poe2db_1.0/Kopecs_Orb_of_Sacrifice.txt",
            notes="Rare Helmet ONLY; stripped if Lead Me Through Grace is allocated.",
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
            pricing=_price_from_snapshot(
                "rare_ring_vaal_skill_speed_5pct",
                outcome_probability=0.25 / 12.0,
                orb_cost_div=vaal_div,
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
            pricing=_price_from_snapshot(
                "rare_ring_vaal_crit_dmg_18pct",
                outcome_probability=0.25 / 12.0,
                orb_cost_div=vaal_div,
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
            pricing=_price_from_snapshot(
                "rare_dagger_infuser_26q",
                outcome_probability=None,
                orb_cost_div=bs_inf_div,
                break_even_note="26% Quality (pos 0.60 on [20, 30]) multiplies local weapon phys DPS by 1.26/1.20 = +5.0% MORE weapon phys DPS (risk of corrupting early on each infuser click).",
            ),
            source_evidence="data/poe2db_1.0/Vaal_Blacksmiths_Infuser.txt",
            notes="Requires 20% quality uncorrupted Martial Weapon; corrupts unpredictably while pushing toward 30%.",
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
            pricing=_price_from_snapshot(
                "rare_dagger_vaal_extra_socket",
                outcome_probability=0.25,
                orb_cost_div=vaal_div,
                break_even_note="Adds an extra weapon augment socket (e.g. +20% local phys Iron Rune); mutually exclusive with Corrupted Enchantment.",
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
            pricing=_price_from_snapshot(
                "rare_sword_infuser_26q",
                outcome_probability=None,
                orb_cost_div=bs_inf_div,
                break_even_note="26% Quality multiplies local Greatsword phys DPS by 1.26/1.20 = +5.0% MORE weapon phys DPS.",
            ),
            source_evidence="data/poe2db_1.0/Vaal_Blacksmiths_Infuser.txt",
            notes="Requires 20% quality uncorrupted Martial Weapon.",
        ),
        SpecialVariantCandidate(
            variant_id="rare_sword_yaomac_phys_52pct",
            display_name="Rare 2H Sword (Yaomac's Sacrifice: 52% Local Phys, -1 random explicit)",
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
            lost_lines=("1 random explicit modifier removed by Yaomac's Orb of Sacrifice",),
            stat_deltas={"local_phys_pct": 52.0, "rare_explicit_slots_delta": -1.0},
            pricing=_price_from_snapshot(
                "rare_sword_yaomac_phys_52pct",
                outcome_probability=(0.25 / 12.0) * (3.0 / 6.0),
                orb_cost_div=vaal_div + yaomac_div,
                break_even_note="Upgrades 15–25% -> 40–60% local Physical Damage enchant (52% = pos 0.60) while removing 1 random explicit affix (high brick risk on 6-mod sword).",
            ),
            source_evidence="data/poe2db_1.0/Yaomacs_Orb_of_Sacrifice.txt",
            notes="Rare Weapon ONLY (illegal on Agnar / Oro's Sacrifice).",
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
            pricing=_price_from_snapshot(
                "rare_body_infuser_26q",
                outcome_probability=None,
                orb_cost_div=ar_inf_div,
                break_even_note="26% Quality multiplies local Body Armour EV/ES/Armour by 1.26/1.20 = +5.0% MORE local defences (also scales Lead Me Through Grace Spirit!).",
            ),
            source_evidence="data/poe2db_1.0/Vaal_Armourers_Infuser.txt",
            notes="Requires 20% quality uncorrupted Armour.",
        ),
        SpecialVariantCandidate(
            variant_id="rare_weapon_sanctified_108",
            display_name="Rare Weapon (Omen of Sanctification: 1.08x mod values, Sanctified)",
            archetypes=("invoker_dagger", "maa_sword"),
            slot="Weapon1",
            item_name="Rare Weapon",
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
            pricing=_price_from_snapshot(
                "rare_weapon_sanctified_108",
                outcome_probability=None,
                orb_cost_div=sanct_div,
                break_even_note="Sanctification multiplies each modifier by 78%–122% independently (1.08x = realistic pos 0.68 average positive roll); mutually exclusive with Vaal Corruption.",
            ),
            source_evidence="data/poe2db_1.0/Omen_of_Sanctification.txt",
            notes="Rare items ONLY; locks item from further crafting or corruption.",
        ),
    ]
    return {v.variant_id: v for v in variants}


# ===========================================================================
# 8. Optimizer Query & Item Construction / Application Helpers
# ===========================================================================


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
    * `include_unpriced` is retained as a flag controlling whether unpriced variants are returned in the second
      list (`True` returns all what-if + over-budget; `False` still returns over-budget & unpriced in the second
      list so callers can inspect break-even thresholds — never mixed into list 1!).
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
    """Construct a complete, `finalize_item`-validated `LiteralItem` for any curated Cultivated Vaal Unique."""
    catalog = get_all_special_variants()
    if variant_id not in catalog:
        raise KeyError(f"Unknown special variant {variant_id!r}")
    v = catalog[variant_id]
    if v.mechanism != "vaal_cultivation":
        raise ValueError(f"{variant_id!r} is mechanism={v.mechanism!r}, not 'vaal_cultivation'")
    t = tier.strip().lower()
    # Adjust tier-sensitive negative-reduced rolls cleanly across Late (0.70) vs Chase (0.80)
    added = list(v.added_lines)
    if variant_id == "powertread_cult_crit_dmg_pc" and t == "chase":
        added = ["36% increased Critical Damage Bonus if you've consumed a Power Charge Recently"]
    elif variant_id == "constricting_command_cult_surrounded_atk" and t != "chase":
        added = ["16% increased Attack Damage while Surrounded"]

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
    if v.item_name == "Atziri's Splendour" and augments is None:
        eff_augs = ["Soul Core of Tacati", "Soul Core of Tacati"]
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
        notes=f"Cultivated Vaal Unique ({v.variant_id}): replaced {list(v.lost_lines)} -> {added}. {v.notes}",
    )


def apply_special_variant(
    item: im.LiteralItem,
    variant: SpecialVariantCandidate,
    *,
    tier: str = "late",
    removed_affix_index: int | None = None,
    extra_augment: str | None = None,
) -> im.LiteralItem:
    """Non-destructively apply a validated `SpecialVariantCandidate` onto a `LiteralItem` and re-finalize stats.

    * Enforces item rarity, base/unique identity, PoE2 1.0 legality (`validate_special_variant`), and `roll_policy`.
    * For `ordinary_vaal_enchant`: appends the corrupted enchantment line and re-computes `computed_local`/`computed_global`.
    * For `vaal_cultivation`: removes `variant.lost_lines` from `unique_lines` and inserts `variant.added_lines`.
    * For `orb_of_sacrifice`: removes 1 explicit affix (`removed_affix_index`, defaulting to the last affix) and adds
      the upgraded corruption enchantment line.
    * For `vaal_quality_infuser`: sets `quality = variant.quality_override` and re-finalizes local weapon/armour stats.
    * For `ordinary_vaal_socket`: appends `extra_augment` if provided and records the extra socket in notes.
    """
    base = im.BASES[item.base_name]
    if item.rarity != variant.rarity:
        raise ValueError(
            f"Cannot apply {variant.variant_id!r} (rarity={variant.rarity!r}) to {item.name!r} (rarity={item.rarity!r})"
        )
    if variant.rarity == "Unique" and item.name != variant.item_name:
        raise ValueError(f"Cannot apply {variant.variant_id!r} ({variant.item_name!r}) to unique {item.name!r}")
    if base.item_class != variant.item_class and not (
        variant.rarity == "Rare"
        and variant.mechanism in ("sanctification", "vaal_quality_infuser")
        and (base.item_class in im.WEAPON_CLASSES) == (variant.item_class in im.WEAPON_CLASSES)
    ):
        raise ValueError(
            f"Cannot apply {variant.variant_id!r} (item_class={variant.item_class!r}) to {item.name!r} ({base.item_class!r})"
        )

    errs = validate_special_variant(variant, tier=tier)
    if errs:
        raise ValueError("; ".join(errs))

    cloned = copy.deepcopy(item)

    if variant.mechanism == "ordinary_vaal_enchant":
        cloned.unique_lines.extend(variant.added_lines)
        if "Corrupted" not in cloned.unique_lines:
            cloned.unique_lines.append("Corrupted")
    elif variant.mechanism == "vaal_cultivation":
        remaining = list(cloned.unique_lines)
        for lost in variant.lost_lines:
            # Remove matching base explicit line (by exact text or template match)
            idx_hit = next(
                (i for i, ln in enumerate(remaining) if _norm_ws(ln).lower() == _norm_ws(lost).lower()), None
            )
            if idx_hit is None:
                raise ValueError(f"{variant.variant_id}: expected base line {lost!r} not found on {item.name!r}")
            remaining.pop(idx_hit)
        remaining.extend(variant.added_lines)
        if "Corrupted" not in remaining:
            remaining.append("Corrupted")
        cloned.unique_lines = remaining
    elif variant.mechanism == "orb_of_sacrifice":
        if not cloned.affixes:
            raise ValueError(
                f"{variant.variant_id}: Rare item {item.name!r} has no explicit affixes for Orb of Sacrifice to remove."
            )
        rm_idx = len(cloned.affixes) - 1 if removed_affix_index is None else int(removed_affix_index)
        cloned.affixes.pop(rm_idx)
        cloned.unique_lines.extend(variant.added_lines)
        if "Corrupted" not in cloned.unique_lines:
            cloned.unique_lines.append("Corrupted")
    elif variant.mechanism == "vaal_quality_infuser":
        assert variant.quality_override is not None
        cloned.quality = int(variant.quality_override)
        if "Corrupted" not in cloned.unique_lines:
            cloned.unique_lines.append("Corrupted")
    elif variant.mechanism == "ordinary_vaal_socket":
        if extra_augment is not None:
            cloned.augments.append(extra_augment)
        if "Corrupted" not in cloned.unique_lines:
            cloned.unique_lines.append("Corrupted")
    elif variant.mechanism == "sanctification":
        # Sanctification scales numeric values on rare explicit affixes by sanctify_multiplier (78%–122%)
        mult = float(variant.stat_deltas.get("sanctify_multiplier", 1.0))
        scaled_affixes: list[im.ValidatedAffix] = []
        for aff in cloned.affixes:
            new_vals = tuple(round(v * mult, 1) for v in aff.values)
            new_txt = aff.text
            for old_v, new_v in zip(aff.values, new_vals):
                old_s = str(int(old_v)) if float(old_v).is_integer() else f"{old_v:.1f}"
                new_s = str(round(new_v)) if float(old_v).is_integer() else f"{new_v:.1f}"
                new_txt = new_txt.replace(old_s, new_s, 1)
            scaled_affixes.append(
                im.ValidatedAffix(
                    table=aff.table,
                    mod_name=aff.mod_name,
                    gen=aff.gen,
                    level=aff.level,
                    families=aff.families,
                    values=new_vals,
                    text=new_txt,
                    affix_tier=aff.affix_tier,
                )
            )
        cloned.affixes = scaled_affixes

    tag = f"[SpecialVariant:{variant.variant_id}|{variant.mechanism}]"
    cloned.notes = f"{cloned.notes} {tag}".strip() if cloned.notes else tag
    return im.finalize_item(cloned, req_lv_override=item.req_lv if item.rarity == "Unique" else None)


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
    "QUALITY_INFUSER_BY_ITEM_CLASS",
    "SACRIFICE_ORB_BY_ITEM_CLASS",
    "SACRIFICE_UPGRADE_PAIRS",
    "SOCKETABLE_ITEM_CLASSES",
    "SPECIAL_CURRENCIES_JSON",
    "SPECIAL_CURRENCY_RULES",
    "BreakEvenReport",
    "BuildArchetype",
    "MarketPriceEvidence",
    "MechanismKind",
    "PriceConfidence",
    "PriceStatus",
    "SpecialCurrencyRule",
    "SpecialVariantCandidate",
    "VaalCultivationSpec",
    "apply_special_variant",
    "build_corrupted_hinekoras_sight",
    "build_cultivated_unique_item",
    "compute_break_even_threshold",
    "format_special_variant_pob_lines",
    "get_all_special_variants",
    "get_candidates_for_build",
    "get_currency_prices_div",
    "get_ordinary_enchant_templates_for_class",
    "get_vaal_cultivation_specs",
    "load_market_snapshot",
    "load_special_currencies_datamine",
    "match_mod_line_to_templates",
    "validate_orb_of_sacrifice",
    "validate_ordinary_corruption",
    "validate_quality_infuser",
    "validate_sanctification",
    "validate_special_variant",
    "validate_vaal_cultivation",
]
