"""
Unified PoE2 1.0 Item, Unique Catalog & Gear Loadout Aggregation Engine.

Consolidates the table-driven literal item model shared across SebBuildPOE2 builds:
  * Strict PoE2DB `mods_json` affix resolution & tier ranking (`load_mod_table`, `make_affix`, `ValidatedAffix`).
  * Single monkey-patch-free line parser (`parse_mod_line`) handling all 5 damage types (phys, cold, fire, light,
    chaos), local/global armour/evasion/ES, attributes, resists, Spirit, and Priority-1 unique mechanics.
  * Exact local weapon/armour computation & rare legality enforcement (`finalize_item`, `build_rare`, `build_unique`),
    integrated directly with `core.roll_policy` and `core.validators`.
  * Priority-1 PoE2DB-verified shared unique builders:
      - `make_hinekoras_sight` (`Hinekoras_Sight.txt:52-77`, Req Lv 24, `Inevitable Attack Critical Hits`,
        `+(500-1000)` Acc & EV capped `<= 900` in Chase, `+(5-7)` all attributes, `Cannot be Blinded`)
      - `make_cloak_of_flame` (`Cloak_of_Flame.txt:40-84,318-320`, 50% Phys taken as Fire, `<= 46/46%` Chase cap)
      - `make_soul_tether` (`Soul_Tether.txt:40-76`)
      - `make_mageblood` (`Mageblood.txt:62-95,539-628`, `<= 40%` dup effect & `<= 2` Charm slots per `roll_policy`)
      - `make_kalandras_touch` (`Kalandras_Touch.txt:37-43,90-91`, reflects opposite ring)
      - `make_laviangas_spirits` (`Laviangas_Spirits.txt:40-63`, median `75%` reduced roll)
  * Campaign Karui Lesson + Tattoo helper (`resolve_campaign_gear_ledger`) wiring `Rakiata's Lesson` (3-part:
    15% Armour→Ele, 12% EV→Defl, 12% faster ES recharge) vs `Kaom's Lesson` (+30% Global Defences) + 3 Resistance
    Tattoos (`-45%` net Ele Res with zero Expedition Boons).
  * `aggregate_loadout` honoring Weapon Set selection, `Kalandra's Touch` reflection, Limited-to-1 augments, and
    `CannotGainSpiritFromEquipment` (`lead_me_through_grace=True` stripping flat Spirit from ALL item slots including
    jewel items per `CalcSetup.lua:1522-1530`).
"""

from __future__ import annotations

import copy
import functools
import json
import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.core import validators as val

WEAPON_CLASSES: frozenset[str] = frozenset(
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
        "Talismans",
    }
)
TWO_HAND_WEAPON_CLASSES: frozenset[str] = frozenset(
    {
        "Two Hand Swords",
        "Two Hand Axes",
        "Two Hand Maces",
        "Quarterstaves",
        "Bows",
        "Crossbows",
        "Staves",
        "Talismans",
    }
)
ONE_HAND_WEAPON_CLASSES: frozenset[str] = frozenset(
    {
        "One Hand Swords",
        "One Hand Axes",
        "One Hand Maces",
        "Daggers",
        "Claws",
        "Flails",
        "Spears",
        "Wands",
        "Sceptres",
    }
)
SHIELD_CLASSES: frozenset[str] = frozenset({"Shields", "Tower Shields", "Bucklers", "Targes", "Crest Shields"})
ARMOUR_CLASSES: frozenset[str] = frozenset(
    {
        "Body Armours",
        "Helmets",
        "Gloves",
        "Boots",
        "Shields",
        "Tower Shields",
        "Bucklers",
        "Targes",
        "Crest Shields",
        "Foci",
    }
)
JEWEL_SLOT_PREFIXES: tuple[str, ...] = ("Jewel", "Socket")

# ===========================================================================
# 1. Core Data Structures
# ===========================================================================


@dataclass(frozen=True)
class ValidatedAffix:
    """One PoE2DB `mods_json`-validated rare affix with its resolved tier (1 = T1)."""

    table: str
    mod_name: str
    gen: Literal["P", "S"]
    level: int
    families: tuple[str, ...]
    values: tuple[float, ...]
    text: str
    affix_tier: int = 1
    is_desecrated: bool = False
    is_essence: bool = False
    tags: tuple[str, ...] = ()


@dataclass(frozen=True)
class AugmentDef:
    """One socketable Rune / Soul Core / Idol / Ancient Augment definition."""

    name: str
    slot_type: str
    text: str
    effects: Mapping[str, float]
    aug_type: str = ""
    limit: int | None = None
    limit_id: str | None = None
    local_mod: bool = False
    level_req: int = 0
    can_socket_in_unique: bool = True
    bonded_lines: tuple[str, ...] = ()
    unparsed_lines: tuple[str, ...] = ()


@dataclass(frozen=True)
class BaseItemDef:
    """Immutable PoE2 1.0 base item definition."""

    base_name: str
    item_class: str
    req_lv: int
    req_str: int = 0
    req_dex: int = 0
    req_int: int = 0
    base_armour: float = 0.0
    base_evasion: float = 0.0
    base_es: float = 0.0
    base_block: float = 0.0
    base_ms_pen: float = 0.0
    phys_min: float = 0.0
    phys_max: float = 0.0
    base_crit: float = 0.0
    base_aps: float = 0.0
    implicit_lines: tuple[str, ...] = ()
    implicit_effects: Mapping[str, float] = field(default_factory=dict)
    cold_min: float = 0.0
    cold_max: float = 0.0
    fire_min: float = 0.0
    fire_max: float = 0.0
    lightning_min: float = 0.0
    lightning_max: float = 0.0
    chaos_min: float = 0.0
    chaos_max: float = 0.0


@dataclass
class LiteralItem:
    """Concrete validated equipment, flask, or jewel item."""

    slot: str
    rarity: Literal["Rare", "Unique", "Magic", "Normal"]
    name: str
    base_name: str
    ilvl: int
    quality: int
    affixes: list[ValidatedAffix] = field(default_factory=list)
    unique_lines: list[str] = field(default_factory=list)
    augments: list[str] = field(default_factory=list)
    computed_local: dict[str, float] = field(default_factory=dict)
    computed_global: dict[str, float] = field(default_factory=dict)
    req_lv: int = 0
    req_str: int = 0
    req_dex: int = 0
    req_int: int = 0
    anoint_node: str | None = None
    anoint_name: str | None = None
    implicit_lines_override: tuple[str, ...] | None = None
    implicit_effects_override: dict[str, float] | None = None
    notes: str = ""
    corrupted: bool = False
    corrupted_implicit_lines: tuple[str, ...] = ()
    is_corrupted: bool = False
    is_sanctified: bool = False
    bonded_applied: bool = False

    def all_explicit_lines(self) -> list[str]:
        out: list[str] = []
        for a in self.affixes:
            out.extend(a.text.splitlines())
        out.extend(self.unique_lines)
        return out


# ===========================================================================
# 2. Canonical Base & Augment Registries (PoE2 1.0 Verified)
# ===========================================================================

BASES: dict[str, BaseItemDef] = {
    # --- Weapons ---
    "Greatsword": BaseItemDef(
        "Greatsword",
        "Two Hand Swords",
        73,
        req_str=114,
        req_dex=41,
        phys_min=81.0,
        phys_max=190.0,
        base_crit=7.5,
        base_aps=1.00,
        implicit_lines=("25% increased Melee Strike Range with this weapon",),
        implicit_effects={"melee_strike_range_pct": 25.0},
    ),
    "Flamberge": BaseItemDef(
        "Flamberge",
        "Two Hand Swords",
        71,
        req_str=87,
        req_dex=62,
        phys_min=57.0,
        phys_max=118.0,
        base_crit=8.0,
        base_aps=1.25,
        implicit_lines=("Hits have 12% chance to refresh Bleeding Duration",),
    ),
    "Vampiric Longsword": BaseItemDef(
        "Vampiric Longsword",
        "Two Hand Swords",
        9,
        req_str=14,
        req_dex=11,
        phys_min=15.0,
        phys_max=25.0,
        base_crit=5.0,
        base_aps=1.25,
        implicit_lines=("Leeches 10% of Physical Damage as Life",),
        implicit_effects={"phys_life_leech": 10.0},
    ),
    "Twilight Longsword": BaseItemDef(
        "Twilight Longsword",
        "Two Hand Swords",
        54,
        req_str=62,
        req_dex=44,
        phys_min=48.0,
        phys_max=101.0,
        base_crit=5.0,
        base_aps=1.25,
    ),
    "Temporal Blade": BaseItemDef(
        "Temporal Blade",
        "One Hand Swords",
        76,
        phys_min=47.0,
        phys_max=78.0,
        base_crit=7.0,
        base_aps=1.40,
        implicit_lines=("10% increased Skill Speed",),
        implicit_effects={"inc_skill_speed": 10.0},
    ),
    "Winged Dagger": BaseItemDef(
        "Winged Dagger",
        "Daggers",
        61,
        req_dex=69,
        req_int=49,
        phys_min=23.0,
        phys_max=69.0,
        base_crit=15.0,
        base_aps=1.40,
        implicit_lines=("Projectile Attacks Chain an additional time",),
    ),
    "Honed Dagger": BaseItemDef(
        "Honed Dagger",
        "Daggers",
        72,
        req_dex=88,
        req_int=67,
        phys_min=22.0,
        phys_max=51.0,
        base_crit=15.0,
        base_aps=1.90,
    ),
    "Crescent Dagger": BaseItemDef(
        "Crescent Dagger",
        "Daggers",
        79,
        req_dex=102,
        req_int=82,
        phys_min=22.0,
        phys_max=50.0,
        base_crit=15.0,
        base_aps=1.80,
        implicit_lines=("Ambushing Strikes are Lunaris Boosted",),
        implicit_effects={"lunaris_ambush": 1.0},
    ),
    "Spectral Kris": BaseItemDef(
        "Spectral Kris",
        "Daggers",
        76,
        req_dex=96,
        req_int=76,
        phys_min=18.0,
        phys_max=55.0,
        base_crit=15.0,
        base_aps=1.75,
        implicit_lines=("+6 to Maximum Darkness",),
        implicit_effects={"max_darkness": 6.0},
    ),
    # --- Body Armours ---
    "Abyssal Cuirass": BaseItemDef(
        "Abyssal Cuirass", "Body Armours", 73, req_str=121, base_armour=570.0, base_ms_pen=-5.0
    ),
    "Assassin Garb": BaseItemDef(
        "Assassin Garb", "Body Armours", 73, req_dex=67, req_int=67, base_evasion=285.0, base_es=87.0, base_ms_pen=-3.0
    ),
    "Ascetic Garb": BaseItemDef(
        "Ascetic Garb", "Body Armours", 51, req_dex=45, req_int=45, base_evasion=197.0, base_es=63.0, base_ms_pen=-3.0
    ),
    "Silk Robe": BaseItemDef("Silk Robe", "Body Armours", 22, req_int=37, base_es=64.0, base_ms_pen=-3.0),
    "Reckoner Jacket": BaseItemDef(
        "Reckoner Jacket",
        "Body Armours",
        61,
        req_dex=58,
        req_int=58,
        base_evasion=234.0,
        base_es=72.0,
        base_ms_pen=-3.0,
        implicit_lines=("Gain 1 Tailwind when you enter Stealth",),
        implicit_effects={"tailwind_on_stealth": 1.0},
    ),
    "Sacrificial Regalia": BaseItemDef(
        "Sacrificial Regalia",
        "Body Armours",
        65,
        req_str=72,
        req_dex=72,
        req_int=72,
        base_armour=273.0,
        base_evasion=248.0,
        base_es=76.0,
        base_ms_pen=-3.0,
        implicit_lines=("+1 to Level of all Corrupted Skill Gems",),
        implicit_effects={"corrupted_gem_lv": 1.0},
    ),
    "Explorer Armour": BaseItemDef(
        "Explorer Armour",
        "Body Armours",
        33,
        req_str=31,
        req_dex=31,
        base_armour=149.0,
        base_evasion=132.0,
        base_ms_pen=-4.0,
    ),
    "Anchorite Garb": BaseItemDef(
        "Anchorite Garb",
        "Body Armours",
        33,
        req_dex=31,
        req_int=31,
        base_evasion=132.0,
        base_es=46.0,
        base_ms_pen=-3.0,
    ),
    # --- Helmets ---
    "Imperial Greathelm": BaseItemDef("Imperial Greathelm", "Helmets", 80, req_str=115, base_armour=374.0),
    "Fierce Greathelm": BaseItemDef("Fierce Greathelm", "Helmets", 51, req_str=73, base_armour=260.0),
    "Kamasan Tiara": BaseItemDef("Kamasan Tiara", "Helmets", 75, req_int=107, base_es=103.0),
    "Ancestral Tiara": BaseItemDef("Ancestral Tiara", "Helmets", 80, req_int=115, base_es=109.0),
    "Shaded Mask": BaseItemDef("Shaded Mask", "Helmets", 54, req_dex=42, req_int=42, base_evasion=137.0, base_es=43.0),
    "Viper Cap": BaseItemDef("Viper Cap", "Helmets", 38, req_dex=54, base_evasion=179.0),
    "Gold Circlet": BaseItemDef("Gold Circlet", "Helmets", 40, req_int=58, base_es=62.0),
    "Tribal Mask": BaseItemDef("Tribal Mask", "Helmets", 33, req_dex=27, req_int=27, base_evasion=87.0, base_es=30.0),
    # --- Gloves ---
    "Massive Mitts": BaseItemDef("Massive Mitts", "Gloves", 80, req_str=101, base_armour=187.0),
    "Vaal Mitts": BaseItemDef("Vaal Mitts", "Gloves", 75, req_str=94, base_armour=179.0),
    "Moulded Mitts": BaseItemDef("Moulded Mitts", "Gloves", 33, req_str=42, base_armour=89.0),
    "Sectioned Bracers": BaseItemDef("Sectioned Bracers", "Gloves", 28, req_dex=36, base_evasion=68.0),
    # PoE2DB 1.0 Gloves.txt:2333-2345. War Wraps also beat the level 70 and 75 bases.
    "War Wraps": BaseItemDef("War Wraps", "Gloves", 65, req_dex=44, req_int=44, base_evasion=94.0, base_es=29.0),
    "Secured Wraps": BaseItemDef(
        "Secured Wraps", "Gloves", 80, req_dex=55, req_int=55, base_evasion=94.0, base_es=29.0
    ),
    "Furtive Wraps": BaseItemDef(
        "Furtive Wraps", "Gloves", 54, req_dex=37, req_int=37, base_evasion=68.0, base_es=21.0
    ),
    # --- Boots ---
    "Tasalian Greaves": BaseItemDef("Tasalian Greaves", "Boots", 80, req_str=108, base_armour=280.0),
    "Vaal Greaves": BaseItemDef("Vaal Greaves", "Boots", 75, req_str=101, base_armour=268.0),
    "Stone Greaves": BaseItemDef("Stone Greaves", "Boots", 33, req_str=45, base_armour=133.0),
    "Cinched Boots": BaseItemDef("Cinched Boots", "Boots", 65, req_dex=86, base_evasion=222.0),
    "Hunting Shoes": BaseItemDef("Hunting Shoes", "Boots", 33, req_dex=26, req_int=26, base_evasion=65.0, base_es=22.0),
    # PoE2DB 1.0 Boots.txt:1712-1724.
    "Quickslip Shoes": BaseItemDef(
        "Quickslip Shoes", "Boots", 75, req_dex=56, req_int=56, base_evasion=134.0, base_es=41.0
    ),
    "Daggerfoot Shoes": BaseItemDef(
        "Daggerfoot Shoes", "Boots", 80, req_dex=59, req_int=59, base_evasion=140.0, base_es=43.0
    ),
    "Velour Shoes": BaseItemDef("Velour Shoes", "Boots", 54, req_dex=40, req_int=40, base_evasion=102.0, base_es=32.0),
    # --- Shields ---
    "Blacksteel Tower Shield": BaseItemDef(
        "Blacksteel Tower Shield", "Shields", 61, req_str=86, base_armour=192.0, base_block=26.0, base_ms_pen=-3.0
    ),
    # --- Jewellery ---
    "Prismatic Ring": BaseItemDef(
        "Prismatic Ring",
        "Rings",
        35,
        implicit_lines=("+9% to all Elemental Resistances",),
        implicit_effects={"fire_res": 9.0, "cold_res": 9.0, "light_res": 9.0},
    ),
    "Amethyst Ring": BaseItemDef(
        "Amethyst Ring", "Rings", 20, implicit_lines=("+11% to Chaos Resistance",), implicit_effects={"chaos_res": 11.0}
    ),
    "Ring": BaseItemDef("Ring", "Rings", 1),
    "Amber Amulet": BaseItemDef(
        "Amber Amulet", "Amulets", 8, implicit_lines=("+14 to Strength",), implicit_effects={"str": 14.0}
    ),
    "Solar Amulet": BaseItemDef(
        "Solar Amulet", "Amulets", 30, implicit_lines=("+13 to Spirit",), implicit_effects={"spirit": 13.0}
    ),
    "Stellar Amulet": BaseItemDef(
        "Stellar Amulet",
        "Amulets",
        24,
        implicit_lines=("+6 to all Attributes",),
        implicit_effects={"str": 6.0, "dex": 6.0, "int": 6.0},
    ),
    "Enriched Bloodstone Amulet": BaseItemDef(
        "Enriched Bloodstone Amulet",
        "Amulets",
        65,
        implicit_lines=("6% increased maximum Life",),
        implicit_effects={"pct_life": 6.0, "inc_life": 6.0},
    ),
    "Enriched Crimson Amulet": BaseItemDef(
        "Enriched Crimson Amulet",
        "Amulets",
        65,
        implicit_lines=("Regenerate 2.5% of maximum Life per second",),
        implicit_effects={"life_regen_pct": 2.5},
    ),
    "Heavy Belt": BaseItemDef(
        "Heavy Belt",
        "Belts",
        50,
        implicit_lines=("25% increased Stun Threshold", "Has 1 Charm Slot"),
        implicit_effects={"stun_threshold_inc": 25.0, "charm_slots": 1.0},
    ),
    "Ornate Belt": BaseItemDef(
        "Ornate Belt",
        "Belts",
        31,
        implicit_lines=("12% reduced Charm Charges used", "Has 1 Charm Slot"),
        implicit_effects={"charm_charges_used_red": 12.0, "charm_slots": 1.0},
    ),
    "Utility Belt": BaseItemDef(
        "Utility Belt",
        "Belts",
        55,
        implicit_lines=("20% of Flask Recovery applied Instantly", "Has 1 Charm Slot"),
        implicit_effects={"instant_flask_recovery_pct": 20.0, "charm_slots": 1.0},
    ),
    "Long Belt": BaseItemDef(
        "Long Belt",
        "Belts",
        20,
        implicit_lines=("18% increased Charm Effect Duration", "Has 1 Charm Slot"),
        implicit_effects={"charm_duration_inc": 18.0, "charm_slots": 1.0},
    ),
    # --- Flasks & Jewels ---
    "Gargantuan Mana Flask": BaseItemDef("Gargantuan Mana Flask", "Mana Flasks", 40),
    "Ruby": BaseItemDef("Ruby", "Jewels", 1),
    "Sapphire": BaseItemDef("Sapphire", "Jewels", 1),
    "Emerald": BaseItemDef("Emerald", "Jewels", 1),
    "Diamond": BaseItemDef("Diamond", "Jewels", 1),
}

AUGMENTS: dict[str, AugmentDef] = {
    "Iron Rune (Weapon)": AugmentDef("Iron Rune", "weapon", "16% increased Physical Damage", {"local_phys_pct": 16.0}),
    "Greater Iron Rune (Weapon)": AugmentDef(
        "Greater Iron Rune", "weapon", "18% increased Physical Damage", {"local_phys_pct": 18.0}
    ),
    "Perfect Iron Rune (Weapon)": AugmentDef(
        "Perfect Iron Rune", "weapon", "20% increased Physical Damage", {"local_phys_pct": 20.0}
    ),
    "Greater Glacial Rune (Weapon)": AugmentDef(
        "Greater Glacial Rune", "weapon", "Adds 9 to 15 Cold Damage", {"local_cold_min": 9.0, "local_cold_max": 15.0}
    ),
    "Saqawal's Rune of the Sky": AugmentDef(
        "Saqawal's Rune of the Sky",
        "weapon",
        "Gain 5% of Damage as Extra Damage of all Elements",
        {"extra_fire_all": 5.0, "extra_cold_all": 5.0, "extra_light_all": 5.0},
    ),
    "Fenumus' Rune of Agony": AugmentDef(
        "Fenumus' Rune of Agony", "weapon", "Gain 13% of Damage as Extra Chaos Damage", {"extra_chaos_all": 13.0}
    ),
    "Jiquani's Soul Core of Severing": AugmentDef(
        "Jiquani's Soul Core of Severing", "weapon", "+1 to Level of all Strike Skill Gems", {"strike_gem_lv": 1.0}
    ),
    "Greater Iron Rune (EV/ES)": AugmentDef(
        "Greater Iron Rune",
        "armour",
        "18% increased Armour, Evasion and Energy Shield",
        {"local_ar_pct": 18.0, "local_ev_pct": 18.0, "local_es_pct": 18.0},
    ),
    "Perfect Iron Rune (Armour)": AugmentDef(
        "Perfect Iron Rune",
        "armour",
        "20% increased Armour, Evasion and Energy Shield",
        {"local_ar_pct": 20.0, "local_ev_pct": 20.0, "local_es_pct": 20.0},
    ),
    "Perfect Iron Rune (EV/ES)": AugmentDef(
        "Perfect Iron Rune",
        "armour",
        "20% increased Armour, Evasion and Energy Shield",
        {"local_ar_pct": 20.0, "local_ev_pct": 20.0, "local_es_pct": 20.0},
    ),
    "Soul Core of Ticaba": AugmentDef(
        "Soul Core of Ticaba",
        "body",
        "Hits against you have 50% reduced Critical Damage Bonus",
        {"reduced_crit_dmg_taken": 50.0},
    ),
    "Soul Core of Tacati": AugmentDef("Soul Core of Tacati", "armour", "+13% to Chaos Resistance", {"chaos_res": 13.0}),
    "Greater Body Rune": AugmentDef("Greater Body Rune", "armour", "+75 to maximum Life", {"flat_life": 75.0}),
    "Perfect Body Rune": AugmentDef("Perfect Body Rune", "armour", "+90 to maximum Life", {"flat_life": 90.0}),
    "Idol of Sirrius": AugmentDef("Idol of Sirrius", "gloves", "8% increased Attack Speed", {"inc_as": 8.0}),
    "Rune of Renown": AugmentDef("Rune of Renown", "gloves", "50% increased Glory generation", {"inc_glory_gen": 50.0}),
    "Farrul's Rune of the Chase": AugmentDef(
        "Farrul's Rune of the Chase", "boots", "5% increased Movement Speed", {"inc_ms": 5.0}
    ),
    "Perfect Desert Rune": AugmentDef("Perfect Desert Rune", "armour", "+22% to Fire Resistance", {"fire_res": 22.0}),
    "Perfect Glacial Rune": AugmentDef("Perfect Glacial Rune", "armour", "+22% to Cold Resistance", {"cold_res": 22.0}),
    "Perfect Storm Rune": AugmentDef(
        "Perfect Storm Rune", "armour", "+22% to Lightning Resistance", {"light_res": 22.0}
    ),
}

#: Verbatim Mageblood Legacy base effects (`data/poe2db_1.0/Mageblood.txt:539-628`).
MAGEBLOOD_LEGACY_BASE: dict[str, tuple[str, dict[str, float]]] = {
    "Amethyst": ("+{v}% to Chaos Resistance", {"chaos_res": 45.0}),
    "Basalt": ("{v}% increased Armour", {"inc_armour": 150.0}),
    "Bismuth": ("+{v}% to all Elemental Resistances", {"fire_res": 45.0, "cold_res": 45.0, "light_res": 45.0}),
    "Diamond": ("{v}% increased Critical Hit Chance", {"inc_crit": 75.0}),
    "Gold": ("{v}% increased Rarity of Items found", {"item_rarity": 45.0}),
    "Granite": ("+{v} to Armour", {"global_flat_ar": 2000.0}),
    "Jade": ("+{v} to Evasion Rating", {"global_flat_ev": 2000.0}),
    "Quicksilver": ("{v}% increased Movement Speed", {"inc_ms": 30.0}),
    "Ruby": ("+{v}% to Fire Resistance", {"fire_res": 60.0, "max_fire_res": 5.0}),
    "Sapphire": ("+{v}% to Cold Resistance", {"cold_res": 60.0, "max_cold_res": 5.0}),
    "Silver": ("{v}% increased Skill Speed", {"inc_skill_speed": 30.0}),
    "Stibnite": ("{v}% increased Evasion Rating", {"inc_evasion": 150.0}),
    "Sulphur": ("{v}% increased Damage", {"inc_generic_dmg": 60.0}),
    "Topaz": ("+{v}% to Lightning Resistance", {"light_res": 60.0, "max_light_res": 5.0}),
}


# ===========================================================================
# 3. PoE2DB mods_json Loader & Affix Validator
# ===========================================================================


#: Allowed `BaseItemDef.item_class` (and optional defence-attr or base-name constraint) per PoE2DB `mods_json` table.
#: Prevents cross-class illegal crafting (e.g. putting a `Two_Hand_Swords` Merciless prefix onto a `Ring`).
MOD_TABLE_COMPATIBILITY: dict[str, tuple[str, str | None]] = {
    # table_name -> (required_item_class, optional_tag_or_base)
    "Two_Hand_Swords": ("Two Hand Swords", None),
    "One_Hand_Swords": ("One Hand Swords", None),
    "Daggers": ("Daggers", None),
    "Bows": ("Bows", None),
    "Quarterstaves": ("Quarterstaves", None),
    "Two_Hand_Maces": ("Two Hand Maces", None),
    "One_Hand_Maces": ("One Hand Maces", None),
    "Two_Hand_Axes": ("Two Hand Axes", None),
    "One_Hand_Axes": ("One Hand Axes", None),
    "Spears": ("Spears", None),
    "Crossbows": ("Crossbows", None),
    "Claws": ("Claws", None),
    "Flails": ("Flails", None),
    "Wands": ("Wands", None),
    "Staves": ("Staves", None),
    "Sceptres": ("Sceptres", None),
    "Talismans": ("Talismans", None),
    "Quivers": ("Quivers", None),
    "Shields_str": ("Shields", "str"),
    "Shields_str_dex": ("Shields", "str_dex"),
    "Shields_str_int": ("Shields", "str_int"),
    "Bucklers_dex": ("Bucklers", None),
    "Foci_int": ("Foci", None),
    "Rings": ("Rings", None),
    "Amulets": ("Amulets", None),
    "Belts": ("Belts", None),
    "Body_Armours_str": ("Body Armours", "str"),
    "Body_Armours_dex": ("Body Armours", "dex"),
    "Body_Armours_int": ("Body Armours", "int"),
    "Body_Armours_str_dex": ("Body Armours", "str_dex"),
    "Body_Armours_str_int": ("Body Armours", "str_int"),
    "Body_Armours_dex_int": ("Body Armours", "dex_int"),
    "Helmets_str": ("Helmets", "str"),
    "Helmets_dex": ("Helmets", "dex"),
    "Helmets_int": ("Helmets", "int"),
    "Helmets_str_dex": ("Helmets", "str_dex"),
    "Helmets_str_int": ("Helmets", "str_int"),
    "Helmets_dex_int": ("Helmets", "dex_int"),
    "Gloves_str": ("Gloves", "str"),
    "Gloves_dex": ("Gloves", "dex"),
    "Gloves_int": ("Gloves", "int"),
    "Gloves_str_dex": ("Gloves", "str_dex"),
    "Gloves_str_int": ("Gloves", "str_int"),
    "Gloves_dex_int": ("Gloves", "dex_int"),
    "Boots_str": ("Boots", "str"),
    "Boots_dex": ("Boots", "dex"),
    "Boots_int": ("Boots", "int"),
    "Boots_str_dex": ("Boots", "str_dex"),
    "Boots_str_int": ("Boots", "str_int"),
    "Boots_dex_int": ("Boots", "dex_int"),
    "Ruby": ("Jewels", "Ruby"),
    "Sapphire": ("Jewels", "Sapphire"),
    "Emerald": ("Jewels", "Emerald"),
    "Diamond": ("Jewels", "Diamond"),
    "Time-Lost_Ruby": ("Jewels", "Ruby"),
    "Time-Lost_Ruby_desecrated": ("Jewels", "Ruby"),
    "Time-Lost_Sapphire": ("Jewels", "Sapphire"),
    "Time-Lost_Sapphire_desecrated": ("Jewels", "Sapphire"),
    "Time-Lost_Emerald": ("Jewels", "Emerald"),
    "Time-Lost_Emerald_desecrated": ("Jewels", "Emerald"),
    "Time-Lost_Diamond": ("Jewels", "Diamond"),
    "Time-Lost_Diamond_desecrated": ("Jewels", "Diamond"),
}


_ADDITIONAL_AUGMENT_SLOT_RE = re.compile(
    r"This item gains bonuses from Socketed (?:Soul Cores|Items) as though it was(?: also)? (?:a |an )?"
    r"(Helmet|Gloves|Boots|Shield|Body Armour|Focus|Weapon)",
    re.IGNORECASE,
)

_SLOT_NAME_NORMALIZATION: dict[str, str] = {
    "helmet": "helmet",
    "gloves": "gloves",
    "boots": "boots",
    "shield": "shield",
    "body armour": "body",
    "focus": "focus",
    "weapon": "weapon",
}

_ARMOUR_SUBSLOT_TYPES: frozenset[str] = frozenset(
    {
        "armour",
        "body",
        "body armour",
        "helmet",
        "gloves",
        "boots",
        "shield",
        "tower shield",
        "buckler",
        "targe",
        "crest shield",
        "focus",
    }
)
_CASTER_WEAPON_CLASSES: frozenset[str] = frozenset({"Wands", "Staves", "Sceptres"})
_MARTIAL_WEAPON_CLASSES: frozenset[str] = WEAPON_CLASSES - _CASTER_WEAPON_CLASSES
_WEAPON_SUBSLOT_TO_CLASSES: dict[str, frozenset[str]] = {
    "weapon": _MARTIAL_WEAPON_CLASSES,
    "caster": _CASTER_WEAPON_CLASSES,
    "bow": frozenset({"Bows"}),
    "crossbow": frozenset({"Crossbows"}),
    "dagger": frozenset({"Daggers"}),
    "claw": frozenset({"Claws"}),
    "flail": frozenset({"Flails"}),
    "one hand mace": frozenset({"One Hand Maces"}),
    "one hand sword": frozenset({"One Hand Swords"}),
    "one hand axe": frozenset({"One Hand Axes"}),
    "two hand mace": frozenset({"Two Hand Maces"}),
    "two hand sword": frozenset({"Two Hand Swords"}),
    "two hand axe": frozenset({"Two Hand Axes"}),
    "sword": frozenset({"One Hand Swords", "Two Hand Swords"}),
    "quarterstaff": frozenset({"Quarterstaves"}),
    "spear": frozenset({"Spears"}),
    "talisman": frozenset({"Talismans"}),
    "wand": frozenset({"Wands"}),
    "staff": frozenset({"Staves"}),
    "sceptre": frozenset({"Sceptres"}),
}
_SHIELD_SUBSLOTS: frozenset[str] = frozenset({"shield", "tower shield", "buckler", "targe", "crest shield"})
_KNOWN_AUGMENT_SLOT_TYPES: frozenset[str] = (
    frozenset(_WEAPON_SUBSLOT_TO_CLASSES.keys()) | _ARMOUR_SUBSLOT_TYPES | frozenset({"trap"})
)


def parse_additional_augment_slot_types(lines: Sequence[str]) -> frozenset[str]:
    """Extract additional sourced equipment slot types granted by unique/base lines (e.g. Atziri's Splendour Helmet)."""
    extra: set[str] = set()
    for ln in lines:
        m = _ADDITIONAL_AUGMENT_SLOT_RE.search(ln)
        if m:
            norm = _SLOT_NAME_NORMALIZATION.get(m.group(1).strip().lower())
            if norm:
                extra.add(norm)
    return frozenset(extra)


#: Canonical path to the generated PoE2 1.0+ augments catalog (optional on disk; falls back to `AUGMENTS`).
AUGMENTS_JSON_PATH: Path = _P.POE2DB_DIR / "augments_1.0.json"


def _parse_augment_lines(lines: Sequence[str], slot_type: str) -> tuple[dict[str, float], tuple[str, ...]]:
    """Parse augment stat lines into `(effects, unparsed_lines)`.

    Fail-closed: for multi-line augments where at least one line fails to parse, return empty `effects`
    so an upside is never applied without its unparsed downside.
    """
    loc: dict[str, float] = {}
    glob: dict[str, float] = {}
    slot_l = slot_type.strip().lower()
    is_w = slot_l in _WEAPON_SUBSLOT_TO_CLASSES
    is_a = slot_l in _ARMOUR_SUBSLOT_TYPES
    non_empty = [str(ln).strip() for ln in lines if str(ln).strip()]
    unparsed: list[str] = []
    parsed_count = 0
    for ln_s in non_empty:
        try:
            parse_mod_line(ln_s, is_w, is_a, loc, glob)
            parsed_count += 1
        except ValueError:
            unparsed.append(ln_s)
    if parsed_count > 0 and unparsed:
        return {}, tuple(unparsed)
    effects: dict[str, float] = {}
    for lk, lv in loc.items():
        effects[f"local_{lk}" if not lk.startswith("local_") else lk] = float(lv)
    for gk, gv in glob.items():
        effects[gk] = float(gv)
    return effects, tuple(unparsed)


@functools.lru_cache(maxsize=4)
def load_all_augments_data(path: Path | None = None) -> dict[str, AugmentDef]:
    """Load and cache `data/poe2db_1.0/augments_1.0.json` if present, falling back to built-in `AUGMENTS`.

    Preserves exact PoE2 1.0+ augment slot types (matching PoB2 `Classes/Item.lua:2546-2563`) and metadata
    (`aug_type`, `limit`, `limit_id`, `local_mod`, `level_req`, `can_socket_in_unique`, `bonded_lines`).
    """
    merged: dict[str, AugmentDef] = dict(AUGMENTS)
    p = AUGMENTS_JSON_PATH if path is None else Path(path)
    if not p.is_file():
        return merged

    raw = json.loads(p.read_text(encoding="utf-8"))
    slot_alias = {
        "body armour": "body",
        "body": "body",
        "martial weapon": "weapon",
    }

    if isinstance(raw, Mapping) and isinstance(raw.get("augments"), Mapping):
        json_by_slot_key: dict[str, AugmentDef] = {}
        json_by_name_slot: dict[tuple[str, str], AugmentDef] = {}
        json_by_name_first: dict[str, AugmentDef] = {}
        for name_raw, obj in raw["augments"].items():
            if not isinstance(obj, Mapping):
                continue
            name = str(obj.get("name") or name_raw)
            slots = obj.get("slots")
            if not isinstance(slots, Mapping):
                continue
            for slot_raw, sdata in slots.items():
                if not isinstance(sdata, Mapping):
                    continue
                slot_l = str(slot_raw).strip().lower()
                slot_type = slot_alias.get(slot_l, slot_l)
                raw_lines = sdata.get("lines") or ()
                lines = [str(x).strip() for x in raw_lines if str(x).strip()]
                raw_eff = sdata.get("effects")
                unparsed: tuple[str, ...] = ()
                if isinstance(raw_eff, Mapping):
                    effects = {str(ek): float(ev) for ek, ev in raw_eff.items()}
                else:
                    effects, unparsed = _parse_augment_lines(lines, slot_type)
                limit_raw = sdata.get("limit")
                bonded_raw = sdata.get("bonded_lines") or ()
                adef = AugmentDef(
                    name=name,
                    slot_type=slot_type,
                    text="\n".join(lines),
                    effects=effects,
                    aug_type=str(sdata.get("type") or ""),
                    limit=int(limit_raw) if limit_raw is not None else None,
                    limit_id=str(sdata["limit_id"]) if sdata.get("limit_id") is not None else None,
                    local_mod=bool(sdata.get("local_mod", False)),
                    level_req=int(sdata.get("level_req") or 0),
                    can_socket_in_unique=bool(sdata.get("can_socket_in_unique", True)),
                    bonded_lines=tuple(str(x).strip() for x in bonded_raw if str(x).strip()),
                    unparsed_lines=unparsed,
                )
                slot_key = f"{name} ({str(slot_raw).strip().title()})"
                json_by_slot_key.setdefault(slot_key, adef)
                json_by_name_slot.setdefault((name, slot_type), adef)
                json_by_name_first.setdefault(name, adef)

        merged = {}
        for k, orig in AUGMENTS.items():
            meta = json_by_slot_key.get(k) or json_by_name_slot.get((orig.name, orig.slot_type))
            if meta is None and orig.slot_type == "armour":
                meta = json_by_name_slot.get((orig.name, "body"))
            elif meta is None and orig.slot_type == "body":
                meta = json_by_name_slot.get((orig.name, "armour"))
            if meta is not None:
                merged[k] = AugmentDef(
                    name=orig.name,
                    slot_type=orig.slot_type,
                    text=orig.text or meta.text,
                    effects=orig.effects if orig.effects else meta.effects,
                    aug_type=meta.aug_type or orig.aug_type,
                    limit=meta.limit if meta.limit is not None else orig.limit,
                    limit_id=meta.limit_id if meta.limit_id is not None else orig.limit_id,
                    local_mod=meta.local_mod or orig.local_mod,
                    level_req=meta.level_req if meta.level_req else orig.level_req,
                    can_socket_in_unique=meta.can_socket_in_unique,
                    bonded_lines=meta.bonded_lines if meta.bonded_lines else orig.bonded_lines,
                    unparsed_lines=orig.unparsed_lines if orig.effects else meta.unparsed_lines,
                )
            else:
                merged[k] = orig
        for sk, adef in json_by_slot_key.items():
            if sk not in merged:
                merged[sk] = adef
        for nm, adef in json_by_name_first.items():
            if nm not in merged:
                merged[nm] = adef
        return merged

    entries: list[tuple[str, Mapping[str, object]]] = []
    if isinstance(raw, Mapping):
        for k, v in raw.items():
            if isinstance(v, Mapping):
                entries.append((str(k), v))
    elif isinstance(raw, list):
        for v in raw:
            if isinstance(v, Mapping):
                key = str(v.get("key") or v.get("name") or "").strip()
                if key:
                    entries.append((key, v))

    for key, obj in entries:
        if key in merged:
            continue
        name = str(obj.get("name") or key)
        slot_raw = str(obj.get("slot_type") or obj.get("slot") or "armour").strip().lower()
        slot_type = slot_alias.get(slot_raw, slot_raw)
        text = str(obj.get("text") or obj.get("stats_text") or "")
        raw_effects = obj.get("effects")
        unparsed = ()
        if isinstance(raw_effects, Mapping):
            effects = {str(ek): float(ev) for ek, ev in raw_effects.items()}
        elif text:
            effects, unparsed = _parse_augment_lines(text.splitlines(), slot_type)
        else:
            effects = {}
        merged[key] = AugmentDef(
            name=name,
            slot_type=slot_type,
            text=text,
            effects=effects,
            unparsed_lines=unparsed,
        )
    return merged


def _resolve_augment(aug_key: str) -> AugmentDef | None:
    """Resolve an augment definition from enriched `load_all_augments_data()`, falling back to `AUGMENTS`."""
    aug = load_all_augments_data().get(aug_key)
    if aug is not None:
        return aug
    return AUGMENTS.get(aug_key)


_AUG_EFF_KEYS = ("socketed_augment_effect_pct", "soul_core_effect_pct", "socketed_rune_effect_pct")


def compute_augment_effect_mult(
    aug_key: str,
    aug_name: str,
    glob: Mapping[str, float],
    *,
    aug_type: str = "",
) -> tuple[float, bool]:
    """Compute PoB2 0.28.1 `Item.lua:2438-2446,3086-3100` additive augment effect multiplier.

    Returns ``(eff_mult, is_soul_core)``. ``SocketedAugmentItemEffect`` stacks additively with
    ``SocketedSoulCoreEffect`` (for Soul Cores) or ``SocketedRuneEffect`` (for Runes). Uses
    exact GGPK ``aug_type`` whenever available (falling back to substring only if absent).
    """
    eff_type = aug_type
    if not eff_type:
        adef = _resolve_augment(aug_key)
        if adef is not None and adef.aug_type:
            eff_type = adef.aug_type
    if eff_type:
        is_soul_core = eff_type == "SoulCore"
        is_rune = eff_type == "Rune"
    else:
        key_l = aug_key.lower()
        name_l = aug_name.lower()
        is_soul_core = ("soul core" in name_l) or ("soul core" in key_l)
        is_rune = (not is_soul_core) and (("rune" in name_l) or ("rune" in key_l))
    pct = float(glob.get("socketed_augment_effect_pct", 0.0) or 0.0)
    if is_soul_core:
        pct += float(glob.get("soul_core_effect_pct", 0.0) or 0.0)
    elif is_rune:
        pct += float(glob.get("socketed_rune_effect_pct", 0.0) or 0.0)
    return max(0.0, 1.0 + pct / 100.0), is_soul_core


def _shield_subslot_for_base(base_item: BaseItemDef | None) -> str | None:
    """Derive PoE2 shield sub-slot (`tower shield`/`buckler`/`targe`/`crest shield`) matching `Item.lua:2552-2555`."""
    if base_item is None:
        return None
    has_ar = base_item.base_armour > 0.0
    has_ev = base_item.base_evasion > 0.0
    has_es = base_item.base_es > 0.0
    if has_ar and has_ev and not has_es:
        return "targe"
    if has_ar and has_es and not has_ev:
        return "crest shield"
    if has_ar and not has_ev and not has_es:
        return "tower shield"
    if has_ev and not has_ar and not has_es:
        return "buckler"
    return None


def validate_augment_slot_compatibility(
    aug_key: str,
    item_class: str,
    *,
    additional_slot_types: Iterable[str] = (),
    base_item: BaseItemDef | None = None,
    item_name: str = "Item",
) -> None:
    """Enforce `AugmentDef.slot_type` against actual equipment class, base defences, and additional slot types.

    Matches PoB2 `Classes/Item.lua:2546-2563`:
    - `caster` ONLY matches `Wands`, `Staves`, `Sceptres` (NEVER `Foci`).
    - `weapon` ONLY matches martial weapons (`WEAPON_CLASSES - {"Wands", "Staves", "Sceptres"}`).
    - `sword` matches `One Hand Swords` and `Two Hand Swords`; specific weapon/shield sub-slots match their exact
      sub-class (`base_item` ar/ev/es distinguishes `tower shield`/`buckler`/`targe`/`crest shield`).
    - `trap` rejects cleanly with `ValueError` on all non-Trap equipment.
    """
    aug = _resolve_augment(aug_key)
    if aug is None:
        raise KeyError(f"{item_name}: unknown augment {aug_key!r}")
    req = aug.slot_type.strip().lower()
    if req == "body armour":
        req = "body"
    if req not in _KNOWN_AUGMENT_SLOT_TYPES:
        raise ValueError(f"{item_name}: unsupported augment slot_type {aug.slot_type!r} on {aug_key!r}")

    extra_slots = {str(s).strip().lower() for s in additional_slot_types if str(s).strip()}
    allowed_slots: set[str] = set(extra_slots)

    if req == "trap":
        if item_class != "Traps":
            raise ValueError(
                f"{item_name} ({item_class}): augment {aug_key!r} requires slot_type='trap', incompatible with non-Trap item"
            )
        return

    if item_class in ARMOUR_CLASSES:
        allowed_slots.add("armour")
    class_to_subslot = {
        "Body Armours": "body",
        "Helmets": "helmet",
        "Gloves": "gloves",
        "Boots": "boots",
        "Shields": "shield",
        "Tower Shields": "shield",
        "Bucklers": "buckler",
        "Targes": "shield",
        "Crest Shields": "shield",
        "Foci": "focus",
    }
    sub = class_to_subslot.get(item_class)
    if sub is not None:
        allowed_slots.add(sub)
        if sub == "buckler":
            allowed_slots.add("shield")
    if item_class in ("Shields", "Tower Shields", "Bucklers", "Targes", "Crest Shields"):
        derived = _shield_subslot_for_base(base_item)
        if derived is not None:
            allowed_slots.add(derived)
        elif item_class == "Tower Shields":
            allowed_slots.add("tower shield")
        elif item_class == "Targes":
            allowed_slots.add("targe")
        elif item_class == "Crest Shields":
            allowed_slots.add("crest shield")
        elif item_class == "Shields" and req in ("tower shield", "targe", "crest shield"):
            # Safe fallback when base_item is omitted: generic shield permits shield sub-slots
            allowed_slots.add(req)

    if allowed_slots & _ARMOUR_SUBSLOT_TYPES:
        allowed_slots.add("armour")

    if req in _WEAPON_SUBSLOT_TO_CLASSES:
        valid_classes = _WEAPON_SUBSLOT_TO_CLASSES[req]
        if item_class in valid_classes:
            return
        if "weapon" in extra_slots and req == "weapon":
            return
        raise ValueError(
            f"{item_name} ({item_class}, additional_slots={sorted(extra_slots)}): "
            f"augment {aug_key!r} requires slot_type={req!r}, which is incompatible with {item_class!r}"
        )

    if req not in allowed_slots:
        raise ValueError(
            f"{item_name} ({item_class}, additional_slots={sorted(extra_slots)}): "
            f"augment {aug_key!r} requires slot_type={req!r}, which is incompatible with allowed slots {sorted(allowed_slots)}"
        )


def _armour_defence_tag(base: BaseItemDef) -> str:
    """Derive a PoE2 armour base's defence tag (`str`, `dex`, `int`, `str_dex`, `str_int`, `dex_int`)."""
    tags: list[str] = []
    if base.base_armour > 0.0:
        tags.append("str")
    if base.base_evasion > 0.0:
        tags.append("dex")
    if base.base_es > 0.0:
        tags.append("int")
    return "_".join(tags)


def validate_mod_table_for_base(table: str, base: BaseItemDef) -> None:
    """Validate that a PoE2DB `mods_json` table is legal for `base` (raises `ValueError` on mismatch)."""
    spec = MOD_TABLE_COMPATIBILITY.get(table)
    if spec is None:
        # Derive expected class for any non-listed future table by matching normalized item_class prefix
        norm_tbl = table.lower().replace("_", " ")
        norm_cls = base.item_class.lower()
        if not norm_tbl.startswith(norm_cls):
            raise ValueError(
                f"Mod table {table!r} is incompatible with base {base.base_name!r} (item_class={base.item_class!r})"
            )
        return
    req_cls, req_tag = spec
    if base.item_class != req_cls:
        raise ValueError(
            f"Mod table {table!r} requires item_class={req_cls!r}, but {base.base_name!r} has item_class={base.item_class!r}"
        )
    if req_tag is not None:
        if req_cls == "Jewels":
            if base.base_name != req_tag:
                raise ValueError(f"Jewel mod table {table!r} requires base {req_tag!r}, got {base.base_name!r}")
        elif req_cls in ARMOUR_CLASSES:
            actual_tag = _armour_defence_tag(base)
            if actual_tag and actual_tag != req_tag:
                raise ValueError(
                    f"Armour mod table {table!r} requires defence tag {req_tag!r}, "
                    f"but {base.base_name!r} has {actual_tag!r}"
                )


def _clean_html(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", s)).strip()


# Canonical mod-family alias map bridging PoB2 GGPK `group` names (`special_mods_1.0.json`)
# and PoE2DB `ModFamilyList` names (`mods_json/*.json`). Verified via cross-table sweep +
# live `poe2db.tw/us/Amulets` (`AbyssModAmuletUlamanSuffixGlobalLevelOfSkillGems` has
# `ModFamilyList=["IncreaseSocketedGemLevel"]`).
CANONICAL_MOD_FAMILY_ALIASES: dict[str, str] = {
    "LocalIncreasedAttackSpeed": "IncreasedAttackSpeed",
    "LocalColdDamage": "ColdDamage",
    "LocalFireDamage": "FireDamage",
    "LocalLightningDamage": "LightningDamage",
    "LocalPhysicalDamage": "PhysicalDamage",
    "LocalCriticalStrikeChance": "CriticalStrikeChanceIncrease",
    "CriticalStrikeChance": "CriticalStrikeChanceIncrease",
    "LocalCriticalStrikeMultiplier": "CriticalStrikeMultiplier",
    "LocalAccuracyRating": "IncreasedAccuracy",
    "LocalLightRadiusAndAccuracy": "LightRadiusAndAccuracy",
    "LocalIncreasedBlockPercentage": "IncreasedBlockChance",
    "LocalStunDamageIncrease": "StunDamageIncrease",
    "LifeGainPerTargetLocal": "LifeGainPerTarget",
    "LocalRageOnHit": "RageOnHit",
    "LocalPhysicalDamageReductionRating": "BaseLocalDefences",
    "LocalEvasionRating": "BaseLocalDefences",
    "LocalEnergyShield": "BaseLocalDefences",
    "LocalBaseArmourAndEvasionRating": "BaseLocalDefences",
    "LocalBaseArmourAndEnergyShield": "BaseLocalDefences",
    "LocalBaseEvasionRatingAndEnergyShield": "BaseLocalDefences",
    "LocalPhysicalDamageReductionRatingPercent": "DefencesPercent",
    "LocalEvasionRatingIncreasePercent": "DefencesPercent",
    "LocalEnergyShieldPercent": "DefencesPercent",
    "LocalArmourAndEvasion": "DefencesPercent",
    "LocalArmourAndEnergyShield": "DefencesPercent",
    "LocalEvasionAndEnergyShield": "DefencesPercent",
    "LocalArmourAndStunThreshold": "DefencesPercentAndStunThreshold",
    "LocalArmourAndEvasionAndStunThreshold": "DefencesPercentAndStunThreshold",
    "LocalArmourAndEnergyShieldAndStunThreshold": "DefencesPercentAndStunThreshold",
    "LocalEnergyShieldAndStunThreshold": "DefencesPercentAndStunThreshold",
    "LocalEvasionAndStunThreshold": "DefencesPercentAndStunThreshold",
    "LocalIncreasedArmourAndEnergyShieldAndLife": "BaseLocalDefencesAndLife",
    "LocalIncreasedEvasionAndEnergyShieldAndLife": "BaseLocalDefencesAndLife",
    "LocalIncreasedEnergyShieldAndLife": "BaseLocalDefencesAndLife",
    "LocalIncreasedEvasionAndLife": "BaseLocalDefencesAndLife",
    "LocalIncreasedArmourAndEnergyShieldAndMana": "BaseLocalDefencesAndMana",
    "LocalIncreasedEvasionAndEnergyShieldAndMana": "BaseLocalDefencesAndMana",
    "LocalIncreasedEvasionAndMana": "BaseLocalDefencesAndMana",
    "LocalIncreasedEnergyShieldAndMana": "BaseLocalDefencesAndMana",
    "DamageasExtraFire": "DamageGainedAsFire",
    "DamageasExtraCold": "DamageGainedAsCold",
    "DamageasExtraLightning": "DamageGainedAsLightning",
    "GlobalSkillGemLevel": "IncreaseSocketedGemLevel",
    "EssenceSpellSkillLevel": "IncreaseSocketedGemLevel",
    "GlobalIncreaseSpellSkillGemLevel": "IncreaseSocketedGemLevel",
    "GlobalIncreaseSpellSkillGemLevelWeapon": "IncreaseSocketedGemLevel",
    "GlobalIncreaseMeleeSkillGemLevel": "IncreaseSocketedGemLevel",
    "GlobalIncreaseMeleeSkillGemLevelWeapon": "IncreaseSocketedGemLevel",
    "GlobalIncreaseMinionSpellSkillGemLevel": "IncreaseSocketedGemLevel",
    "GlobalIncreaseMinionSpellSkillGemLevelWeapon": "IncreaseSocketedGemLevel",
    "GlobalIncreaseProjectileSkillGemLevel": "IncreaseSocketedGemLevel",
    "GlobalIncreaseProjectileSkillGemLevelWeapon": "IncreaseSocketedGemLevel",
    "GlobalIncreaseTrapSkillGemLevel": "IncreaseSocketedGemLevel",
    "GlobalIncreaseChaosSpellSkillGemLevel": "GlobalIncreaseChaosSpellSkillGemLevelWeapon",
    "GlobalIncreaseColdSpellSkillGemLevel": "GlobalIncreaseColdSpellSkillGemLevelWeapon",
    "GlobalIncreaseFireSpellSkillGemLevel": "GlobalIncreaseFireSpellSkillGemLevelWeapon",
    "GlobalIncreaseLightningSpellSkillGemLevel": "GlobalIncreaseLightningSpellSkillGemLevelWeapon",
    "GlobalIncreasePhysicalSpellSkillGemLevel": "GlobalIncreasePhysicalSpellSkillGemLevelWeapon",
    "EssenceReducedCriticalDamageAgainstYou": "ReducedExtraDamageFromCrits",
    "ReducedIgniteDurationOnSelf": "ReducedBurnDuration",
    "ParryDuration": "ParriedDebuff",
    "RecoverPercentMaxLifeOnKill": "MaximumLifeOnKillPercent",
    "GlobalCooldownRecovery": "CooldownRecovery",
    "LifeLeechAmount": "LifeLeech",
    "LifeLeechPermyriad": "LifeLeech",
    "LifeLeechLocalPermyriad": "LifeLeech",
    "ManaLeechAmount": "ManaLeech",
    "ManaLeechPermyriad": "ManaLeech",
    "ManaLeechLocalPermyriad": "ManaLeech",
    "CasterElementalDamagePercent": "ElementalDamagePercent",
    "QuiverModifierEffect": "EquipmentModifierEffect",
    "MeleeDamageIfProjectileAttackHitRecently": "MeleeDamageIfProjectileHitRecently",
    "AdditionalMaximumImpaleStacks": "AdditionalMaximumImpale",
    "TrapCooldownRecoveryAndDuration": "TrapCooldownRecovery",
    "EnergyGeneration": "Energy",
    "ThornsDamageIncrease": "Thorns",
    "ThornsPhysicalDamage": "Thorns",
    "WeaponSpellDamage": "SpellDamage",
    "WeaponCasterDamagePrefix": "SpellDamage",
    "BeltCharmChargesGained": "CharmChargesGained",
    "BeltCharmDuration": "CharmDuration",
    "DamagingAilmentEffect": "AilmentEffect",
    "GloryOnKill": "GloryGeneration",
    "AdditionalFrenzyChargeChance": "AdditionalChargeChance",
}


def canonicalize_mod_family(family: str) -> str:
    """Map a PoB2 GGPK `group` or PoE2DB `ModFamilyList` token to its canonical family key."""
    key = str(family or "").strip()
    if not key:
        return ""
    seen: set[str] = set()
    while key in CANONICAL_MOD_FAMILY_ALIASES and key not in seen:
        seen.add(key)
        key = CANONICAL_MOD_FAMILY_ALIASES[key]
    return key


def canonicalize_mod_families(families: Iterable[str]) -> tuple[str, ...]:
    """Return deduplicated, order-preserving canonical mod family tokens."""
    out: list[str] = []
    for f in families:
        cf = canonicalize_mod_family(f)
        if cf and cf not in out:
            out.append(cf)
    return tuple(out)


def normalize_mod_stat_signature(text: str) -> str:
    """Normalize rendered mod text into a numeric-stripped signature for duplicate-mod defense."""
    s = str(text or "").replace("\u2014", "-").replace("\u2013", "-")
    s = re.sub(r"\(\s*\d+(?:\.\d+)?\s*-\s*\d+(?:\.\d+)?\s*\)", "#", s)
    s = re.sub(r"\d+(?:\.\d+)?", "#", s)
    s = re.sub(r"[+\s]+", " ", s.lower()).strip()
    return s


@functools.lru_cache(maxsize=64)
def load_mod_table(table_name: str, mods_dir: Path = _P.MODS_DIR) -> dict[str, dict]:
    """Load and cache one PoE2DB `mods_json/<table_name>.json` table indexed by mod `Name`."""
    p = Path(mods_dir) / f"{table_name}.json"
    if not p.is_file():
        raise FileNotFoundError(f"Missing PoE2DB mods_json table: {p}")
    raw = json.loads(p.read_text(encoding="utf-8"))
    by_name: dict[str, dict] = {}
    family_levels: dict[tuple[str, tuple[str, ...]], list[int]] = {}
    for entry in raw:
        gen_id = str(entry.get("ModGenerationTypeID", ""))
        if gen_id not in ("1", "2"):
            continue
        name = entry["Name"]
        lv = int(entry.get("Level", 0))
        fams = tuple(entry.get("ModFamilyList", []))
        if name not in by_name:
            by_name[name] = dict(entry)
        else:
            existing_fams = tuple(by_name[name].get("ModFamilyList", []))
            if fams == existing_fams:
                if lv > int(by_name[name].get("Level", 0)):
                    by_name[name] = dict(entry)
            else:
                fam_tag = ",".join(fams) if fams else f"gen{gen_id}"
                disamb = f"{name} [{fam_tag}]"
                if disamb not in by_name or lv > int(by_name[disamb].get("Level", 0)):
                    by_name[disamb] = dict(entry)
        family_levels.setdefault((gen_id, fams), []).append(lv)

    # Compute exact affix tier (1 = T1 highest level in (gen, family))
    rank_maps = {
        k: {lv: idx + 1 for idx, lv in enumerate(sorted(set(lvs), reverse=True))} for k, lvs in family_levels.items()
    }
    for entry in by_name.values():
        k = (str(entry["ModGenerationTypeID"]), tuple(entry.get("ModFamilyList", [])))
        entry["_tier"] = rank_maps[k][int(entry.get("Level", 0))]
    return by_name


def make_affix(
    table: str,
    mod_name: str,
    values: Sequence[float] = (),
    *,
    mods_dir: Path = _P.MODS_DIR,
) -> ValidatedAffix:
    """Resolve and strictly validate a rare affix against verbatim PoE2DB `mods_json`."""
    tbl = load_mod_table(table, mods_dir)
    if mod_name not in tbl:
        raise KeyError(f"Mod {mod_name!r} not found in {table}.json")
    entry = tbl[mod_name]
    gen_id = str(entry["ModGenerationTypeID"])
    if gen_id not in ("1", "2"):
        raise ValueError(f"Unexpected ModGenerationTypeID {gen_id!r} for {table}.{mod_name}")
    gen: Literal["P", "S"] = "P" if gen_id == "1" else "S"
    level = int(entry["Level"])
    families = tuple(entry.get("ModFamilyList", []))
    affix_tier = int(entry.get("_tier", 1))

    raw_html = entry.get("str", "")
    raw_lines = [
        _clean_html(part) for part in re.split(r"<br\s*/?>", raw_html, flags=re.IGNORECASE) if _clean_html(part)
    ]
    joined = "\n".join(raw_lines)

    ranges = list(re.finditer(r"\(([0-9.]+)[—–-]([0-9.]+)\)", joined))
    vals = tuple(float(v) for v in values)
    if len(vals) != len(ranges):
        raise ValueError(f"{table}.{mod_name}: expected {len(ranges)} rolled values for {joined!r}, got {vals}")

    rendered = joined
    for m, val_num in reversed(list(zip(ranges, vals))):
        lo, hi = float(m.group(1)), float(m.group(2))
        if not (lo - 1e-9 <= val_num <= hi + 1e-9):
            raise ValueError(f"{table}.{mod_name}: roll {val_num} outside legal range [{lo}, {hi}] in {joined!r}")
        fmt_val = str(int(val_num)) if float(val_num).is_integer() else f"{val_num:.1f}"
        rendered = rendered[: m.start()] + fmt_val + rendered[m.end() :]

    raw_tags = entry.get("fossil_no") or ()
    tags = tuple(str(t).strip().lower() for t in raw_tags if str(t).strip())
    if not tags:
        tags = resolve_affix_tags(table, mod_name, rendered, families, mods_dir=mods_dir)

    return ValidatedAffix(
        table=table,
        mod_name=mod_name,
        gen=gen,
        level=level,
        families=families,
        values=vals,
        text=rendered,
        affix_tier=affix_tier,
        tags=tags,
    )


# Priority-1 PoE2 1.0.1 Pale Sovereign's Demand 19 Affinity tags (verified against `uniques_1.0.json`
# and PoB2 `Data/ModItem.lua`).
AFFINITY_TAGS: frozenset[str] = frozenset(
    {
        "fire",
        "cold",
        "lightning",
        "chaos",
        "physical",
        "attack",
        "caster",
        "speed",
        "critical",
        "life",
        "mana",
        "armour",
        "evasion",
        "energy_shield",
        "resistance",
        "ailment",
        "minion",
        "curse",
        "aura",
    }
)

_ATTACK_WEAPON_MOD_TABLES: frozenset[str] = frozenset(
    {
        "Bows",
        "Claws",
        "Crossbows",
        "Daggers",
        "Flails",
        "One_Hand_Axes",
        "One_Hand_Maces",
        "One_Hand_Swords",
        "Quarterstaves",
        "Spears",
        "Two_Hand_Axes",
        "Two_Hand_Maces",
        "Two_Hand_Swords",
    }
)

_CROSS_TABLE_TAG_INDEX_CACHE: dict[
    Path,
    tuple[
        dict[tuple[str, tuple[str, ...]], tuple[str, ...]],
        dict[tuple[str, ...], tuple[str, ...]],
        dict[str, tuple[str, ...]],
    ],
] = {}


def _get_cross_table_affix_tag_index(
    mods_dir: Path = _P.MODS_DIR,
) -> tuple[
    dict[tuple[str, tuple[str, ...]], tuple[str, ...]],
    dict[tuple[str, ...], tuple[str, ...]],
    dict[str, tuple[str, ...]],
]:
    """Build cached unambiguous `(mod_name, families)`, `families`, and `mod_name` -> tags indices across all 61 `mods_json`."""
    resolved = Path(mods_dir).resolve()
    cached = _CROSS_TABLE_TAG_INDEX_CACHE.get(resolved)
    if cached is not None:
        return cached

    nf_sets: dict[tuple[str, tuple[str, ...]], set[frozenset[str]]] = {}
    f_sets: dict[tuple[str, ...], set[frozenset[str]]] = {}
    n_sets: dict[str, set[frozenset[str]]] = {}

    if resolved.is_dir():
        for p in sorted(resolved.glob("*.json")):
            try:
                rows = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError, ValueError):
                continue
            if not isinstance(rows, list):
                continue
            for entry in rows:
                if not isinstance(entry, dict):
                    continue
                raw_t = entry.get("fossil_no") or ()
                tset = frozenset(str(t).strip().lower() for t in raw_t if str(t).strip())
                if not tset:
                    continue
                nm = str(entry.get("Name") or "").strip()
                fams = tuple(str(f) for f in (entry.get("ModFamilyList") or ()))
                if nm and fams:
                    nf_sets.setdefault((nm, fams), set()).add(tset)
                if fams:
                    f_sets.setdefault(fams, set()).add(tset)
                if nm:
                    n_sets.setdefault(nm, set()).add(tset)

    by_nf = {k: tuple(sorted(next(iter(v)))) for k, v in nf_sets.items() if len(v) == 1}
    by_f = {k: tuple(sorted(next(iter(v)))) for k, v in f_sets.items() if len(v) == 1}
    by_n = {k: tuple(sorted(next(iter(v)))) for k, v in n_sets.items() if len(v) == 1}
    res = (by_nf, by_f, by_n)
    _CROSS_TABLE_TAG_INDEX_CACHE[resolved] = res
    return res


_TAG_RE_FIRE = re.compile(r"\b(?:fire|ignite|ignited|ignites|flammability|burning)\b")
_TAG_RE_COLD = re.compile(r"\b(?:cold|chill|chilled|chills|freeze|frozen|freezes)\b")
_TAG_RE_LIGHT = re.compile(r"\b(?:lightning|shock|shocked|shocks|electrocute|electrocuted)\b")
_TAG_RE_ELE_ALL = re.compile(r"\belemental\s+(?:damage|resistances?|exposure)\b")
_TAG_RE_ARMOUR_TO_ELE = re.compile(r"\barmour\s+also\s+applies\s+to\s+elemental\b")
_TAG_RE_CHAOS = re.compile(r"\b(?:chaos|poison|poisoned|wither|withered|decay)\b")
_TAG_RE_PHYS = re.compile(r"\b(?:physical|bleed|bleeding|impale|impales)\b")
_TAG_RE_ATTACK = re.compile(
    r"\b(?:attacks?|melee|bows?|crossbows?|spears?|maces?|swords?|axes?|claws?|daggers?|quarterstaff|quarterstaves|"
    r"flails?|unarmed|accuracy|leech|bolts?|ammo|fissures?|slams?|strikes?|warcry|warcries|thorns)\b"
)
_TAG_RE_CASTER = re.compile(
    r"\b(?:spells?|cast|casting|caster|wands?|staves?|staff|focus|foci|invocation|invocated|arcane\s+surge)\b"
)
_TAG_RE_SPEED = re.compile(
    r"\b(?:attack\s+speed|cast\s+speed|skill\s+speed|movement\s+speed|reload\s+speed|projectile\s+speed|"
    r"use\s+speed|warcry\s+speed|placement\s+speed|bolt\s+speed)\b"
)
_TAG_RE_CRIT = re.compile(r"\b(?:critical|crit)\b")
_TAG_RE_LIFE = re.compile(r"\blife\b")
_TAG_RE_MANA = re.compile(r"\bmana\b")
_TAG_RE_ARMOUR = re.compile(r"\barmour\b")
_TAG_RE_ARMOUR_BREAK = re.compile(r"\b(?:armour\s+break|break\b.*\barmour|broken\s+armour)\b")
_TAG_RE_EVASION = re.compile(r"\b(?:evasion|deflect|deflection)\b")
_TAG_RE_ES = re.compile(r"\benergy\s+shield\b")
_TAG_RE_RES = re.compile(r"\bresistances?\b")
_TAG_RE_AILMENT = re.compile(
    r"\b(?:ailments?|ignite|ignited|ignites|chill|chilled|chills|freeze|frozen|freezes|"
    r"shock|shocked|shocks|electrocute|electrocuted|bleed|bleeding|poison|poisoned|flammability|decay)\b"
)
_TAG_RE_MINION = re.compile(r"\b(?:minions?|companions?|undead|offerings?)\b")
_TAG_RE_CURSE = re.compile(r"\b(?:curses?|cursed|hex)\b")
_TAG_RE_AURA = re.compile(r"\b(?:auras?|presence|banners?)\b")
_TAG_RE_WEAPON_LOCAL_ATK = re.compile(
    r"\b(?:physical\s+damage|fire\s+damage|cold\s+damage|lightning\s+damage|chaos\s+damage|"
    r"elemental\s+damage|critical\s+hit\s+chance|critical\s+damage|attack\s+speed)\b"
)


def classify_mod_text_affinity_tags(text: str, *, is_attack_weapon: bool = False) -> tuple[str, ...]:
    """Deterministic Priority-1 tag classifier over all 19 Pale Sovereign's Demand affinity tags.

    Verified against PoE2 1.0.1 `data/poe2db_1.0/mods_json/*.json` (`fossil_no`) and PoB2 `Data/ModItem.lua`.
    """
    cleaned = re.sub(r"<[^>]+>", " ", str(text or ""))
    s = re.sub(r"\s+", " ", cleaned).strip().lower()
    if not s:
        return ()

    tags: set[str] = set()
    has_ele_all = bool(_TAG_RE_ELE_ALL.search(s)) and not bool(_TAG_RE_ARMOUR_TO_ELE.search(s))
    if _TAG_RE_FIRE.search(s) or has_ele_all:
        tags.add("fire")
    if _TAG_RE_COLD.search(s) or has_ele_all:
        tags.add("cold")
    if _TAG_RE_LIGHT.search(s) or has_ele_all:
        tags.add("lightning")
    if _TAG_RE_CHAOS.search(s):
        tags.add("chaos")
    if _TAG_RE_PHYS.search(s):
        tags.add("physical")
    if _TAG_RE_ATTACK.search(s) or (is_attack_weapon and _TAG_RE_WEAPON_LOCAL_ATK.search(s)):
        tags.add("attack")
    if _TAG_RE_CASTER.search(s):
        tags.add("caster")
    if _TAG_RE_SPEED.search(s):
        tags.add("speed")
    if _TAG_RE_CRIT.search(s):
        tags.add("critical")
    if _TAG_RE_LIFE.search(s):
        tags.add("life")
    if _TAG_RE_MANA.search(s):
        tags.add("mana")
    if _TAG_RE_ARMOUR.search(s) and not _TAG_RE_ARMOUR_BREAK.search(s):
        tags.add("armour")
    if _TAG_RE_EVASION.search(s):
        tags.add("evasion")
    if _TAG_RE_ES.search(s):
        tags.add("energy_shield")
    if _TAG_RE_RES.search(s):
        tags.add("resistance")
    if _TAG_RE_AILMENT.search(s):
        tags.add("ailment")
    if _TAG_RE_MINION.search(s):
        tags.add("minion")
    if _TAG_RE_CURSE.search(s):
        tags.add("curse")
    if _TAG_RE_AURA.search(s):
        tags.add("aura")
    return tuple(sorted(tags))


def resolve_affix_tags(
    table: str,
    mod_name: str,
    text: str,
    mod_families: Sequence[str] = (),
    *,
    mods_dir: Path = _P.MODS_DIR,
) -> tuple[str, ...]:
    """Resolve PoE2 1.0.1 modifier tags across all 61 `mods_json` tables, desecrated/essence mods, and serialized items.

    Priority order:
    (a) Exact `fossil_no` from `mods_json/<table>.json` when present and non-empty.
    (b) Unambiguous cross-table `(mod_name, families)` -> `families` -> `mod_name` lookup across all 61 `mods_json` tables.
    (c) Deterministic Priority-1 text classifier over all 19 affinity tags (`classify_mod_text_affinity_tags`).
    """
    fams = tuple(str(f) for f in mod_families if str(f))
    is_atk_weapon = str(table) in _ATTACK_WEAPON_MOD_TABLES

    # (a) Direct mods_json fossil_no lookup
    if table and mod_name:
        try:
            tbl = load_mod_table(table, mods_dir)
        except (FileNotFoundError, OSError, KeyError, ValueError):
            tbl = {}
        entry = tbl.get(mod_name)
        if isinstance(entry, dict):
            raw_t = entry.get("fossil_no") or ()
            direct = tuple(str(t).strip().lower() for t in raw_t if str(t).strip())
            if direct:
                return direct
            if not fams:
                fams = tuple(str(f) for f in (entry.get("ModFamilyList") or ()) if str(f))

    # (b) Cross-table index built from all 61 mods_json tables
    by_nf, by_f, by_n = _get_cross_table_affix_tag_index(mods_dir)
    found: tuple[str, ...] = ()
    if mod_name and fams and (mod_name, fams) in by_nf:
        found = by_nf[(mod_name, fams)]
    elif fams and fams in by_f:
        found = by_f[fams]
    elif mod_name and not fams and mod_name in by_n:
        found = by_n[mod_name]

    if found:
        if is_atk_weapon and "attack" not in found and _TAG_RE_WEAPON_LOCAL_ATK.search(str(text or "").lower()):
            return tuple(sorted((*found, "attack")))
        return found

    # (c) Deterministic Priority-1 text classifier over all 19 affinity tags
    return classify_mod_text_affinity_tags(text, is_attack_weapon=is_atk_weapon)


# ===========================================================================
# 4. Unified Strict Mod-Line Parser (All 5 Damage Types, Zero Monkey-Patching)
# ===========================================================================


# Precompiled regex patterns for `parse_mod_line` (exact flags preserved)
_PM_RE_001 = re.compile("(\\d+(?:\\.\\d+)?)% increased Physical Damage")
_PM_RE_002 = re.compile(
    "Adds (\\d+(?:\\.\\d+)?) to (\\d+(?:\\.\\d+)?) (Physical|Cold|Fire|Lightning|Chaos) Damage", re.IGNORECASE
)
_PM_RE_003 = re.compile("(\\d+(?:\\.\\d+)?)% increased Attack Speed")
_PM_RE_004 = re.compile("(\\d+(?:\\.\\d+)?)% reduced Attack Speed")
_PM_RE_005 = re.compile("\\+?([0-9.]+)% to Critical Hit Chance")
_PM_RE_006 = re.compile("(\\d+(?:\\.\\d+)?)% increased Critical Hit Chance")
_PM_RE_007 = re.compile("\\+(\\d+(?:\\.\\d+)?)% to Critical Damage Bonus")
_PM_RE_008 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Armour, Evasion and Energy Shield")
_PM_RE_009 = re.compile("(\\d+(?:\\.\\d+)?)% increased Armour and Evasion(?: Rating)?")
_PM_RE_010 = re.compile("(\\d+(?:\\.\\d+)?)% increased Armour and Energy Shield")
_PM_RE_011 = re.compile("(\\d+(?:\\.\\d+)?)% increased Evasion(?: Rating)? and Energy Shield")
_PM_RE_012 = re.compile("(\\d+(?:\\.\\d+)?)% increased Armour")
_PM_RE_013 = re.compile("\\+(\\d+(?:\\.\\d+)?) to Armour")
_PM_RE_014 = re.compile("(\\d+(?:\\.\\d+)?)% increased Evasion Rating")
_PM_RE_015 = re.compile("\\+(\\d+(?:\\.\\d+)?) to Evasion Rating")
_PM_RE_016 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) (maximum )?Energy Shield")
_PM_RE_017 = re.compile("\\+(\\d+(?:\\.\\d+)?) to maximum Energy Shield")
_PM_RE_018 = re.compile(
    "Adds (\\d+(?:\\.\\d+)?) to (\\d+(?:\\.\\d+)?) (Physical|Cold|Fire|Lightning|Chaos) [Dd]amage to Attacks"
)
_PM_RE_019 = re.compile("\\+(\\d+(?:\\.\\d+)?) to maximum Life")
_PM_RE_020 = re.compile("\\+(\\d+(?:\\.\\d+)?) to maximum Mana")
_PM_RE_021 = re.compile("\\+(\\d+(?:\\.\\d+)?) to Spirit")
_PM_RE_022 = re.compile("(\\d+(?:\\.\\d+)?)% increased (?:maximum )?Energy Shield")
_PM_RE_023 = re.compile("\\+(\\d+(?:\\.\\d+)?)% of Armour also applies to Elemental Damage")
_PM_RE_024 = re.compile("\\+(\\d+(?:\\.\\d+)?)% of Armour also applies to Fire Damage")
_PM_RE_025 = re.compile("\\+(\\d+) to Strength")
_PM_RE_026 = re.compile("-(\\d+(?:\\.\\d+)?) to Strength")
_PM_RE_027 = re.compile("\\+(\\d+) to Dexterity")
_PM_RE_028 = re.compile("-(\\d+(?:\\.\\d+)?) to Dexterity")
_PM_RE_029 = re.compile("\\+(\\d+) to Intelligence")
_PM_RE_030 = re.compile("-(\\d+(?:\\.\\d+)?) to Intelligence")
_PM_RE_031 = re.compile(
    "\\+(\\d+(?:\\.\\d+)?) to (Strength|Dexterity|Intelligence) and (Strength|Dexterity|Intelligence)"
)
_PM_RE_032 = re.compile("(\\d+(?:\\.\\d+)?)% (increased|reduced) (Strength|Dexterity|Intelligence)")
_PM_RE_033 = re.compile("\\+(\\d+) to all Attributes")
_PM_RE_034 = re.compile("([+-]?\\d+(?:\\.\\d+)?)% to (Fire|Cold|Lightning|Chaos) Resistance")
_PM_RE_035 = re.compile("\\+(\\d+(?:\\.\\d+)?)% to (Fire|Cold|Lightning) and (Fire|Cold|Lightning) Resistances")
_PM_RE_036 = re.compile("([+-]?\\d+(?:\\.\\d+)?)% to all Elemental Resistances")
_PM_RE_037 = re.compile("([+-]?\\d+(?:\\.\\d+)?)% to all Maximum Elemental Resistances", re.IGNORECASE)
_PM_RE_038 = re.compile("\\+(\\d+)% to Maximum (Fire|Cold|Lightning|Chaos) Resistance", re.IGNORECASE)
_PM_RE_039 = re.compile("\\+(\\d+) to Level of all Skills")
_PM_RE_040 = re.compile("\\+(\\d+) to Level of all Corrupted Skill Gems")
_PM_RE_041 = re.compile("\\+(\\d+) to Level of all Melee Skills")
_PM_RE_042 = re.compile("\\+(\\d+) to Level of all (.+) Skills")
_NON_ALNUM_RE = re.compile("[^a-z0-9]+")
_PM_RE_043 = re.compile("(\\d+(?:\\.\\d+)?)% increased maximum Life")
_PM_RE_044 = re.compile("(\\d+(?:\\.\\d+)?)% increased maximum Mana")
_PM_RE_045 = re.compile("(\\d+(?:\\.\\d+)?)% additional Physical Damage Reduction")
_PM_RE_046 = re.compile("\\+(\\d+) to Maximum (Power|Frenzy|Endurance) Charges", re.IGNORECASE)
_PM_RE_047 = re.compile("Damage Penetrates (\\d+(?:\\.\\d+)?)% (Fire|Cold|Lightning) Resistance", re.IGNORECASE)
_PM_RE_048 = re.compile("(\\d+(?:\\.\\d+)?)% increased Elemental Damage with Attacks")
_PM_RE_049 = re.compile("(\\d+(?:\\.\\d+)?)% increased Life Regeneration rate", re.IGNORECASE)
_PM_RE_050 = re.compile("(\\d+(?:\\.\\d+)?)% increased Energy Shield Recovery rate", re.IGNORECASE)
_PM_RE_051 = re.compile("(\\d+(?:\\.\\d+)?)% increased Cost Efficiency", re.IGNORECASE)
_PM_RE_052 = re.compile("(\\d+(?:\\.\\d+)?)% increased Mana Cost Efficiency", re.IGNORECASE)
_PM_RE_053 = re.compile("(\\d+(?:\\.\\d+)?)% increased Life Cost Efficiency", re.IGNORECASE)
_PM_RE_054 = re.compile("(\\d+(?:\\.\\d+)?)% increased effect of Socketed Soul Cores", re.IGNORECASE)
_PM_RE_055 = re.compile("(\\d+(?:\\.\\d+)?)% increased effect of Socketed Augment(?:s| Items)?", re.IGNORECASE)
_PM_RE_056 = re.compile("(\\d+(?:\\.\\d+)?)% increased Magnitude of Bleeding you inflict", re.IGNORECASE)
_PM_RE_057 = re.compile("([+-]?\\d+) to Maximum Rage")
_PM_RE_058 = re.compile("(?:Gain|Grants) (\\d+) Rage on Hit")
_PM_RE_059 = re.compile(
    "\\+(\\d+) maximum Rage if you've used a Skill that Requires Glory in the past 20 seconds", re.IGNORECASE
)
_PM_RE_060 = re.compile(
    "(\\d+(?:\\.\\d+)?)% chance that if you would gain Rage on Hit, you instead gain up to your maximum Rage",
    re.IGNORECASE,
)
_PM_RE_061 = re.compile("Gain Deflection Rating equal to (\\d+(?:\\.\\d+)?)% of Evasion Rating", re.IGNORECASE)
_PM_RE_062 = re.compile("(\\d+(?:\\.\\d+)?)% increased Deflection Rating while moving", re.IGNORECASE)
_PM_RE_063 = re.compile("([+-]?\\d+(?:\\.\\d+)?)% to amount of Damage Prevented by Deflection", re.IGNORECASE)
_PM_RE_064 = re.compile(
    "(\\d+(?:\\.\\d+)?)% increased Critical Damage Bonus if you've consumed a Power Charge Recently", re.IGNORECASE
)
_PM_RE_065 = re.compile("(\\d+(?:\\.\\d+)?)% increased Attack Damage while Surrounded", re.IGNORECASE)
_PM_RE_066 = re.compile("Require (\\d+) fewer enemies to be Surrounded", re.IGNORECASE)
_PM_RE_067 = re.compile("(\\d+(?:\\.\\d+)?)% increased Skill Speed while on Full Mana", re.IGNORECASE)
_PM_RE_068 = re.compile("Gain (\\d+(?:\\.\\d+)?)% of maximum Life as Extra maximum Energy Shield", re.IGNORECASE)
_PM_RE_069 = re.compile("(\\d+(?:\\.\\d+)?)% of Damage is taken from Mana before Life", re.IGNORECASE)
_PM_RE_070 = re.compile("(\\d+(?:\\.\\d+)?)% of Damage taken Recouped as (Life|Mana)", re.IGNORECASE)
_PM_RE_071 = re.compile("(\\d+(?:\\.\\d+)?)% of Physical damage dealt by your Hits causes Blood Loss", re.IGNORECASE)
_PM_RE_072 = re.compile(
    "(\\d+(?:\\.\\d+)?)% increased Effect of Jewel Socket Passive Skills containing Corrupted (Magic|Rare) Jewels",
    re.IGNORECASE,
)
_PM_RE_073 = re.compile("Leech Life ([+-]?\\d+(?:\\.\\d+)?)% (slower|faster)", re.IGNORECASE)
_PM_RE_074 = re.compile("(\\d+(?:\\.\\d+)?)% less Attack Damage")
_PM_RE_075 = re.compile("(\\d+(?:\\.\\d+)?)% less Skill Speed")
_PM_RE_076 = re.compile("(\\d+(?:\\.\\d+)?)% (increased|reduced) Cast Speed")
_PM_RE_077 = re.compile("(\\d+(?:\\.\\d+)?)% (increased|reduced) Cooldown Recovery Rate")
_PM_RE_078 = re.compile("(\\d+(?:\\.\\d+)?)% (increased|reduced) Skill Effect Duration")
_PM_RE_079 = re.compile("(\\d+(?:\\.\\d+)?)% increased Skill Speed")
_PM_RE_080 = re.compile("(\\d+(?:\\.\\d+)?)% increased Movement Speed")
_PM_RE_081 = re.compile("(\\d+(?:\\.\\d+)?)% reduced Movement Speed")
_PM_RE_082 = re.compile("(\\d+(?:\\.\\d+)?)% increased Critical Damage Bonus")
_PM_RE_083 = re.compile("(\\d+(?:\\.\\d+)?)% increased Critical Hit chance with Ambushing Skills", re.IGNORECASE)
_PM_RE_084 = re.compile("\\+(\\d+(?:\\.\\d+)?) to Accuracy Rating")
_PM_RE_085 = re.compile("(\\d+(?:\\.\\d+)?)% increased Mana Regeneration Rate", re.IGNORECASE)
_PM_RE_086 = re.compile("([0-9.]+) Life Regeneration per second")
_PM_RE_087 = re.compile("Regenerate (\\d+(?:\\.\\d+)?)% of maximum Life per second", re.IGNORECASE)
_PM_RE_088 = re.compile("Leech(?:es)? ([0-9.]+)% of Physical(?: Attack)? Damage as Life")
_PM_RE_089 = re.compile("Leech(?:es)? ([0-9.]+)% of Physical(?: Attack)? Damage as Mana")
_PM_RE_090 = re.compile("([0-9.]+)% increased amount of Life Leeched")
_PM_RE_091 = re.compile("Gain (\\d+) Rage on Melee Hit")
_PM_RE_092 = re.compile(
    "(\\d+(?:\\.\\d+)?)% increased (Melee|Attack|Cold|Fire|Lightning|Physical|Chaos|Elemental) Damage"
)
_PM_RE_093 = re.compile("Empowered Attacks deal (\\d+(?:\\.\\d+)?)% increased Damage")
_PM_RE_094 = re.compile("(\\d+(?:\\.\\d+)?)% increased Block chance", re.IGNORECASE)
_PM_RE_095 = re.compile("(\\d+(?:\\.\\d+)?)% increased Area of Effect")
_PM_RE_096 = re.compile("(\\d+(?:\\.\\d+)?)% increased Damage")
_PM_RE_097 = re.compile("(\\d+(?:\\.\\d+)?)% increased Rarity of Items found")
_PM_RE_098 = re.compile("(\\d+(?:\\.\\d+)?)% reduced Rarity of Items found")
_PM_RE_099 = re.compile("(\\d+(?:\\.\\d+)?)% increased Light Radius", re.IGNORECASE)
_PM_RE_100 = re.compile(
    "(\\d+(?:\\.\\d+)?)% increased Rarity of Items found per (?:Socket filled|Socketed Rune or Soul Core)"
)
_PM_RE_101 = re.compile("\\+(\\d+(?:\\.\\d+)?) to all Attributes per Socket filled")
_PM_RE_102 = re.compile("\\+(\\d+(?:\\.\\d+)?)% to all Elemental Resistances per Socket filled")
_PM_RE_103 = re.compile("\\+(\\d+(?:\\.\\d+)?) to maximum Life per Socket filled")
_PM_RE_104 = re.compile("\\+(\\d+(?:\\.\\d+)?) to maximum Mana per Socket filled")
_PM_RE_105 = re.compile("\\+(\\d+(?:\\.\\d+)?)% to Chaos Resistance per Socket filled")
_PM_RE_106 = re.compile("(\\d+(?:\\.\\d+)?)% increased Global Armour, Evasion and Energy Shield per Socket filled")
_PM_RE_107 = re.compile("(\\d+(?:\\.\\d+)?) Life Regeneration per second per Socket filled")
_PM_RE_108 = re.compile("Hits against you have (\\d+(?:\\.\\d+)?)% reduced Critical Damage Bonus per Socket filled")
_PM_RE_109 = re.compile("\\+(\\d+(?:\\.\\d+)?) to Spirit per Socket filled")
_PM_RE_110 = re.compile("\\+(\\d+(?:\\.\\d+)?) to Stun Threshold per Socket filled")
_PM_RE_111 = re.compile("(\\d+(?:\\.\\d+)?)% reduced maximum Life")
_PM_RE_112 = re.compile("(\\d+(?:\\.\\d+)?)% reduced Global (?:Armour, Evasion and Energy Shield|Defences)")
_PM_RE_113 = re.compile("(\\d+(?:\\.\\d+)?)% increased Spell Damage")
_PM_RE_114 = re.compile("Skills have ([+-]?\\d+(?:\\.\\d+)?) seconds? to Cooldown")
_PM_RE_115 = re.compile("(\\d+(?:\\.\\d+)?)% increased bonuses gained from Equipped Quiver")
_PM_RE_116 = re.compile("(\\d+(?:\\.\\d+)?)% more [Mm]aximum Physical Attack Damage")
_PM_RE_117 = re.compile("(\\d+(?:\\.\\d+)?)% less [Mm]inimum Physical Attack Damage")
_PM_RE_118 = re.compile(
    "Enemies take (\\d+(?:\\.\\d+)?)% increased Damage for each Elemental Ailment(?: type among your Ailments on them)?"
)
_PM_RE_119 = re.compile("(\\d+(?:\\.\\d+)?)% reduced Duration of Ignite, Shock and Chill(?: on Enemies)?")
_PM_RE_120 = re.compile("(\\d+(?:\\.\\d+)?)% of Non-Fire Damage is taken as Fire damage", re.IGNORECASE)
_PM_RE_121 = re.compile("Enemies in your Presence have -(\\d+(?:\\.\\d+)?)% to Fire Resistance")
_PM_RE_122 = re.compile("(\\d+(?:\\.\\d+)?)% of Damage taken bypasses Energy Shield", re.IGNORECASE)
_PM_RE_123 = re.compile("Gain (\\d+(?:\\.\\d+)?)% of maximum Mana as Extra maximum Energy Shield", re.IGNORECASE)
_PM_RE_124 = re.compile(
    "Every Rage also grants (\\d+(?:\\.\\d+)?) to (\\d+(?:\\.\\d+)?) Added Physical Damage to Melee Attacks"
)
_PM_RE_125 = re.compile(r"Every Rage also grants (\d+(?:\.\d+)?)% increased (?:[Pp]hysical )?Damage Taken")
_PM_RE_126 = re.compile("Every Rage also grants (\\d+(?:\\.\\d+)?) Life gained per enemy killed", re.IGNORECASE)
_PM_RE_127 = re.compile(
    "Gain (\\d+(?:\\.\\d+)?)% of (Physical |Elemental |)?Damage as Extra (Fire|Cold|Lightning|Chaos|Physical) Damage"
)
_PM_RE_128 = re.compile("Lose (\\d+(?:\\.\\d+)?)% of maximum Life per second")
_PM_RE_129 = re.compile("(\\d+(?:\\.\\d+)?)% (increased|reduced) Life Recovery [Rr]ate")
_PM_RE_130 = re.compile("(\\d+(?:\\.\\d+)?)% (increased|reduced) Energy Shield Recharge Rate")
_PM_RE_131 = re.compile("(\\d+(?:\\.\\d+)?)% of [Mm]aximum Life [Cc]onverted to Energy Shield")
_PM_RE_132 = re.compile(
    "(\\d+(?:\\.\\d+)?)% of Physical [Dd]amage from Hits taken as (Fire|Cold|Lightning|Chaos) [Dd]amage"
)
_PM_RE_133 = re.compile("Gain (\\d+(?:\\.\\d+)?) (Life|Mana) per [Ee]nemy [Kk]illed")
_PM_RE_134 = re.compile("(\\d+(?:\\.\\d+)?)% (increased|reduced) Spirit")
_PM_RE_135 = re.compile("(\\d+(?:\\.\\d+)?)% (increased|reduced) Spirit Reservation Efficiency")
_PM_RE_136 = re.compile("(\\d+(?:\\.\\d+)?)% increased Attribute Requirements")
_PM_RE_137 = re.compile("(\\d+(?:\\.\\d+)?)% increased Flask (Life|Mana) Recovery rate")
_PM_RE_138 = re.compile("(Life|Mana) Flasks gain (\\d+(?:\\.\\d+)?) charges? per Second")
_PM_RE_139 = re.compile("(\\d+(?:\\.\\d+)?)% of Physical Damage taken as Fire Damage")
_PM_RE_140 = re.compile("(\\d+(?:\\.\\d+)?)% reduced Amount Recovered")
_PM_RE_141 = re.compile("Attacks gain added Physical damage equal to (\\d+(?:\\.\\d+)?)% of their Life Cost")
_PM_RE_142 = re.compile("Has (\\d+) Augment Sockets(?: \\(Hidden\\))?", re.IGNORECASE)
_PM_RE_143 = re.compile(
    "Skills from Corrupted Gems have (\\d+(?:\\.\\d+)?)% of Mana Costs Converted to Life Costs", re.IGNORECASE
)
_PM_RE_144 = re.compile("You lose (\\d+(?:\\.\\d+)?)% of maximum Energy Shield per second", re.IGNORECASE)
_PM_RE_145 = re.compile("Lose (\\d+(?:\\.\\d+)?)% of maximum Life per second while you have a Soul", re.IGNORECASE)
_PM_RE_146 = re.compile("(\\d+(?:\\.\\d+)?)% less Life Regeneration Rate", re.IGNORECASE)
_PM_RE_147 = re.compile("(\\d+(?:\\.\\d+)?)% increased Life Regeneration rate per Soul", re.IGNORECASE)
_PM_RE_148 = re.compile(
    "Gain a random Charge on reaching Maximum Rage, no more than once every (\\d+(?:\\.\\d+)?) seconds", re.IGNORECASE
)
_PM_RE_149 = re.compile("Grants Skill: Level (\\d+) (.+)", re.IGNORECASE)
_PM_RE_150 = re.compile(
    "You count as on Full Mana while at (\\d+(?:\\.\\d+)?)% of maximum Mana or above", re.IGNORECASE
)
_PM_RE_151 = re.compile(
    "(\\d+(?:\\.\\d+)?)% chance when you spawn a Remnant for it to be a Power Charge Remnant instead", re.IGNORECASE
)
_PM_RE_152 = re.compile("(\\d+(?:\\.\\d+)?)% of Flask Recovery applied Instantly")
_PM_RE_153 = re.compile("Mageblood Legacy \\(([^)]+)\\): (.+)")

# --- Wave 16a: Precompiled generic rare / augment / base / unique / special-mod patterns ---
_PM_RE_154 = re.compile(r"(\d+(?:\.\d+)?)% increased Flask Charges gained")
_PM_RE_155 = re.compile(r"(\d+(?:\.\d+)?)% reduced Flask Charges used")
_PM_RE_156 = re.compile(r"Flasks gain (\d+(?:\.\d+)?) charges? per Second")
_PM_RE_157 = re.compile(r"(\d+(?:\.\d+)?)% increased Flask Effect Duration")
_PM_RE_158 = re.compile(r"(\d+(?:\.\d+)?)% increased Life and Mana Recovery from Flasks")
_PM_RE_159 = re.compile(r"(\d+(?:\.\d+)?)% increased Charm Charges gained")
_PM_RE_160 = re.compile(r"(\d+(?:\.\d+)?)% reduced Charm Charges used")
_PM_RE_161 = re.compile(r"Charms gain (\d+(?:\.\d+)?) charges? per Second")
_PM_RE_162 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Global Armour, Evasion and Energy Shield")
_PM_RE_163 = re.compile(r"(\d+(?:\.\d+)?)% of (Skill |Spell )?Mana Costs? Converted to Life Costs?")
_PM_RE_164 = re.compile(r"(\d+(?:\.\d+)?)% reduced (Mana |Life )?Cost Efficiency", re.IGNORECASE)
_PM_RE_165 = re.compile(r"(\d+(?:\.\d+)?)% reduced maximum Mana")
_PM_RE_166 = re.compile(r"\+?(\d+(?:\.\d+)?)% to maximum Block chance")
_PM_RE_167 = re.compile(r"\+?(\d+(?:\.\d+)?)% (?:to Block chance|Chance to Block)")
_PM_RE_168 = re.compile(r"\+?(\d+(?:\.\d+)?) to Maximum Darkness")
_PM_RE_169 = re.compile(r"Gain (\d+(?:\.\d+)?)% of Evasion Rating as extra Armour")
_PM_RE_170 = re.compile(r"\+?(\d+(?:\.\d+)?) to Stun Threshold")
_PM_RE_171 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Stun Threshold")
_PM_RE_172 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Elemental Ailment Threshold")
_PM_RE_173 = re.compile(r"\+?(\d+(?:\.\d+)?) to Stun and Ailment Threshold")
_PM_RE_174 = re.compile(r"(\d+(?:\.\d+)?)% reduced Attribute Requirements")
_PM_RE_175 = re.compile(r"Causes (\d+(?:\.\d+)?)% (increased|reduced) Stun Buildup")
_PM_RE_176 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Flammability Magnitude")
_PM_RE_177 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Ignite Magnitude")
_PM_RE_178 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) chance to Shock")
_PM_RE_179 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Magnitude of Shock you inflict")
_PM_RE_180 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Magnitude of Chill you inflict")
_PM_RE_181 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Freeze Buildup")
_PM_RE_182 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Immobilisation Buildup")
_PM_RE_183 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Magnitude of (Damaging )?Ailments you inflict")
_PM_RE_184 = re.compile(r"(\d+(?:\.\d+)?)% reduced Duration of Bleeding on [Yy]ou")
_PM_RE_185 = re.compile(r"(\d+(?:\.\d+)?)% reduced Poison Duration on [Yy]ou")
_PM_RE_186 = re.compile(
    r"(\d+(?:\.\d+)?)% reduced (?:(Effect|effect|Magnitude|Duration|duration) of )?(Chill|Freeze|Ignite|Shock)(?: (Duration|duration))? on [Yy]ou"
)
_PM_RE_187 = re.compile(r"(\d+(?:\.\d+)?)% reduced Elemental Ailment Duration on [Yy]ou")
_PM_RE_188 = re.compile(r"(\d+(?:\.\d+)?) to (\d+(?:\.\d+)?) Physical Thorns damage")
_PM_RE_189 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Thorns damage")
_PM_RE_190 = re.compile(r"(?:Grants|Gain) (\d+(?:\.\d+)?) Life per Enemy Hit( with Attacks)?")
_PM_RE_191 = re.compile(r"(\d+(?:\.\d+)?)% (more|less) Spell Damage")
_PM_RE_192 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Critical Hit Chance for Spells")
_PM_RE_193 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Critical Spell Damage Bonus")
_PM_RE_194 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Critical Hit Chance for Attacks")
_PM_RE_195 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Critical Damage Bonus for Attack Damage")
_PM_RE_196 = re.compile(r"Attacks have \+?(\d+(?:\.\d+)?)% to Critical Hit Chance")
_PM_RE_197 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Damage with Bow Skills")
_PM_RE_198 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Projectile Speed(?: with this Weapon)?")
_PM_RE_199 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Arrow Speed")
_PM_RE_200 = re.compile(r"Break (\d+(?:\.\d+)?)% increased Armour")
_PM_RE_201 = re.compile(r"\+?(\d+(?:\.\d+)?) to maximum Runic Ward")
_PM_RE_202 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Runic Ward Regeneration Rate")
_PM_RE_203 = re.compile(r"Regenerate (\d+(?:\.\d+)?) Runic Ward per second")
_PM_RE_204 = re.compile(r"Gain (\d+(?:\.\d+)?)% of maximum Life as Extra maximum Runic Ward")
_PM_RE_205 = re.compile(r"Hits against you have (\d+(?:\.\d+)?)% reduced Critical Damage Bonus")
_PM_RE_206 = re.compile(r"Hits have (\d+(?:\.\d+)?)% reduced Critical Hit Chance against you")
_PM_RE_207 = re.compile(
    r"(\d+(?:\.\d+)?)% chance when you gain an? (Frenzy|Power|Endurance) Charge to gain an additional (?:Frenzy|Power|Endurance) Charge"
)
_PM_RE_208 = re.compile(r"Meta Skills gain (\d+(?:\.\d+)?)% increased Energy")
_PM_RE_209 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Curse Magnitudes?")
_PM_RE_210 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Withered Magnitude")
_PM_RE_211 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Exposure Effect")
_PM_RE_212 = re.compile(r"(\d+(?:\.\d+)?)% reduced Movement Speed Penalty from using Skills while moving")
_PM_RE_213 = re.compile(r"(\d+(?:\.\d+)?)% increased Melee Strike Range with this weapon")
_PM_RE_214 = re.compile(
    r"\+?(\d+) to Level of all (Totem|Warcry|Herald|Nova|Slam|Grenade|Hazard|Plant|Wind|Storm|Bow|Spell|Attack|Melee|Fire|Cold|Lightning|Chaos|Physical|Elemental|Minion) Skill Gems"
)
_PM_RE_215 = re.compile(r"Generate (\d+(?:\.\d+)?) Glory when you kill an enemy")
_PM_RE_216 = re.compile(r"Prevent (\d+(?:\.\d+)?)% of Damage from Deflected Hits")
_PM_RE_217 = re.compile(r"Gain (\d+(?:\.\d+)?)% of Damage as Extra Damage of all Elements")
_PM_RE_218 = re.compile(r"Gain (\d+(?:\.\d+)?)% of Damage as Extra Damage of a random Element")
_PM_RE_219 = re.compile(r"Recover (\d+(?:\.\d+)?) Life when you Block")
_PM_RE_220 = re.compile(r"You take (\d+(?:\.\d+)?)% of damage from Blocked Hits")
_PM_RE_221 = re.compile(r"(\d+(?:\.\d+)?)% of damage Blocked is Recouped as Mana")
_PM_RE_222 = re.compile(r"(\d+(?:\.\d+)?)% reduced Light Radius", re.IGNORECASE)
_PM_RE_223 = re.compile(r"(\d+(?:\.\d+)?)% increased Quantity of Gold(?: Dropped by Slain Enemies)?")
_PM_RE_224 = re.compile(r"-(\d+(?:\.\d+)?) Physical Damage taken from Attack Hits")
_PM_RE_225 = re.compile(r"(\d+(?:\.\d+)?)% reduced Skill Speed")
_PM_RE_226 = re.compile(r"(\d+(?:\.\d+)?)% (reduced|less) Damage")
_PM_RE_227 = re.compile(r"Allies in your Presence deal (\d+(?:\.\d+)?)% increased Damage")
_PM_RE_228 = re.compile(
    r"Allies in your Presence deal (\d+(?:\.\d+)?) to (\d+(?:\.\d+)?) added Attack (Physical|Cold|Fire|Lightning|Chaos) Damage"
)
_PM_RE_229 = re.compile(r"Allies in your Presence Regenerate (\d+(?:\.\d+)?) Life per second")
_PM_RE_230 = re.compile(r"Allies in your Presence have \+?(\d+(?:\.\d+)?)% to all Elemental Resistances")
_PM_RE_231 = re.compile(r"(\d+(?:\.\d+)?)% increased Experience gain")
_PM_RE_232 = re.compile(r"(\d+(?:\.\d+)?)% increased Strength Requirement")
_PM_RE_233 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Stun Recovery")
_PM_RE_234 = re.compile(r"(\d+(?:\.\d+)?)% faster start of Energy Shield Recharge")
_PM_RE_235 = re.compile(
    r"Spells have a (\d+(?:\.\d+)?)% chance to inflict Withered for (\d+(?:\.\d+)?) seconds? on Hit"
)
_PM_RE_236 = re.compile(r"(\d+(?:\.\d+)?)% increased Movement Speed per Frenzy Charge")
_PM_RE_237 = re.compile(r"Every Rage also grants (\d+(?:\.\d+)?)% increased Armour")
_PM_RE_238 = re.compile(r"Every Rage also grants (\d+(?:\.\d+)?)% increased Stun Threshold")
_PM_RE_239 = re.compile(r"\+?(\d+(?:\.\d+)?)% of Armour also applies to Chaos Damage")
_PM_RE_240 = re.compile(r"(\d+(?:\.\d+)?)% of Evasion Rating also grants Chaos Damage reduction")
_PM_RE_241 = re.compile(r"Minions deal (\d+(?:\.\d+)?)% (increased|reduced) Damage")
_PM_RE_242 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Totem Damage")
_PM_RE_243 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Presence Area of Effect")
_PM_RE_244 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) chance to Poison")
_PM_RE_245 = re.compile(r"Companions deal (\d+(?:\.\d+)?)% (increased|reduced) Damage")
_PM_RE_246 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Warcry Speed")
_PM_RE_247 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Area of Effect")
_PM_RE_248 = re.compile(r"Bow Attacks have \+?(\d+(?:\.\d+)?)% Surpassing chance to fire an additional Projectile")
_PM_RE_249 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Bolt Speed")
_PM_RE_250 = re.compile(r"Breaks (\d+(?:\.\d+)?) Armour on Hit")
_PM_RE_251 = re.compile(r"Bleeding you inflict deals damage (\d+(?:\.\d+)?)% faster")
_PM_RE_252 = re.compile(r"(\d+(?:\.\d+)?)% chance to Maim on Hit")
_PM_RE_253 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) (Spell )?Critical Hit Chance")
_PM_RE_254 = re.compile(
    r"(\d+(?:\.\d+)?)% (increased|reduced) (Fire|Cold|Lightning|Chaos|Physical|Elemental|Spell|Attack|Melee) Damage"
)
_PM_RE_255 = re.compile(r"Socketed Idols use Bonded Modifiers|SocketedIdolsUseBondedModifiers", re.IGNORECASE)
_PM_RE_256 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Mana Recovery Rate", re.IGNORECASE)
_PM_RE_257 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) amount of Mana Leeched", re.IGNORECASE)
_PM_RE_258 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Flask Charges used", re.IGNORECASE)
_PM_RE_259 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Effect of Socketed Runes", re.IGNORECASE)
_PM_RE_260 = re.compile(r"Grants Skill: (?:Raise Shield|Parry|Spear Throw|Chaos Bolt|Impurity)")
_PM_RE_261 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Charm Effect Duration", re.IGNORECASE)
_PM_RE_262 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Flask Life Recovery rate", re.IGNORECASE)
_PM_RE_263 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Flask Mana Recovery rate", re.IGNORECASE)
_PM_RE_264 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Amount Recovered", re.IGNORECASE)
_PM_RE_265 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Recovery rate", re.IGNORECASE)
_PM_RE_266 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Charges per use", re.IGNORECASE)
_PM_RE_267 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Maximum Charges", re.IGNORECASE)
_PM_RE_268 = re.compile(r"\+?(\d+(?:\.\d+)?) to Maximum Charges", re.IGNORECASE)
_PM_RE_269 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Charge recovery", re.IGNORECASE)
_PM_RE_270 = re.compile(r"(\d+(?:\.\d+)?)% chance to gain a Flask Charge when you deal a Critical Hit", re.IGNORECASE)
_PM_RE_271 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Duration", re.IGNORECASE)
_PM_RE_272 = re.compile(r"\+?(\d+(?:\.\d+)?)% to Quality", re.IGNORECASE)
_PM_RE_273 = re.compile(r"\+?(\d+(?:\.\d+)?) to Maximum Quality", re.IGNORECASE)
_PM_RE_274 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Life Regeneration rate", re.IGNORECASE)
_PM_RE_275 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Elemental Damage with Attacks", re.IGNORECASE)
_PM_RE_276 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Projectile Damage", re.IGNORECASE)
_PM_RE_277 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Crossbow Reload Speed", re.IGNORECASE)
_PM_RE_278 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Skill Speed", re.IGNORECASE)
_PM_RE_279 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Attack Speed", re.IGNORECASE)
_PM_RE_280 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Chaos Resistance", re.IGNORECASE)
_PM_RE_281 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) (?:maximum )?Energy Shield", re.IGNORECASE)
_PM_RE_282 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) maximum Life", re.IGNORECASE)
_PM_RE_283 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) maximum Mana", re.IGNORECASE)
_PM_RE_284 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Armour", re.IGNORECASE)
_PM_RE_285 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Evasion Rating", re.IGNORECASE)
_PM_RE_286 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Block chance", re.IGNORECASE)
_PM_RE_287 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Accuracy Rating", re.IGNORECASE)
_PM_RE_288 = re.compile(r"Allies in your Presence have (\d+(?:\.\d+)?)% increased Attack Speed")
_PM_RE_289 = re.compile(r"Allies in your Presence have (\d+(?:\.\d+)?)% increased Cast Speed")
_PM_RE_290 = re.compile(r"Allies in your Presence have (\d+(?:\.\d+)?)% increased Critical Hit Chance")
_PM_RE_291 = re.compile(r"Allies in your Presence have (\d+(?:\.\d+)?)% increased Critical Damage Bonus")
_PM_RE_292 = re.compile(r"(\d+(?:\.\d+)?)% chance to gain a Charge when you Kill an Enemy", re.IGNORECASE)
_PM_RE_293 = re.compile(r"Grants (\d+(?:\.\d+)?) Mana per Enemy Hit", re.IGNORECASE)
_PM_RE_294 = re.compile(r"Gain (\d+(?:\.\d+)?) Mana per Enemy Hit( with Attacks)?", re.IGNORECASE)
_PM_RE_295 = re.compile(r"(\d+(?:\.\d+)?)% of Damage taken Recouped as Energy Shield", re.IGNORECASE)
_PM_RE_296 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Armour and Evasion(?: Rating)?", re.IGNORECASE)
_PM_RE_297 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Armour and Energy Shield", re.IGNORECASE)
_PM_RE_298 = re.compile(r"(\d+(?:\.\d+)?)% (increased|reduced) Evasion(?: Rating)? and Energy Shield", re.IGNORECASE)
_PM_RE_299 = re.compile(r"Recover (\d+(?:\.\d+)?)% of maximum Mana on Kill", re.IGNORECASE)
_PM_RE_300 = re.compile(r"Leech Mana ([+-]?\d+(?:\.\d+)?)% (slower|faster)", re.IGNORECASE)
_PM_RE_301 = re.compile(r"(\d+(?:\.\d+)?)% increased Cost Efficiency of Attacks", re.IGNORECASE)
_PM_RE_302 = re.compile(
    r"(\d+(?:\.\d+)?)% increased Mana Cost Efficiency if you haven't Dodge Rolled Recently", re.IGNORECASE
)
_PM_RE_303 = re.compile(r"(\d+(?:\.\d+)?)% increased Charges gained", re.IGNORECASE)
_PM_RE_304 = re.compile(r"(\d+(?:\.\d+)?)% increased (Life|Mana) Recovered", re.IGNORECASE)
_PM_RE_305 = re.compile(r"Removes (\d+(?:\.\d+)?)% of (Life|Mana) Recovered from (Mana|Life) when used", re.IGNORECASE)
_PM_RE_306 = re.compile(r"(\d+(?:\.\d+)?)% more Recovery if used while on Low (Life|Mana)", re.IGNORECASE)
_PM_RE_307 = re.compile(r"(\d+(?:\.\d+)?)% of Recovery applied Instantly", re.IGNORECASE)
_PM_RE_308 = re.compile(r"Grants (\d+(?:\.\d+)?)% of Life Recovery to Minions", re.IGNORECASE)
_PM_RE_309 = re.compile(r"Recover (\d+(?:\.\d+)?) (Life|Mana) when Used", re.IGNORECASE)
_PM_RE_310 = re.compile(r"Also grants (\d+(?:\.\d+)?) Guard", re.IGNORECASE)

# --- Wave 21: Original Sin, dropped augments (augments_1.0.json), & desecrated dual res ---
_PM_RE_311 = re.compile(r"100%\s+of\s+Elemental\s+Damage\s+Converted\s+to\s+Chaos\s+Damage", re.IGNORECASE)
_PM_RE_312 = re.compile(
    r"(\d+(?:\.\d+)?)%?\s+increased\s+Attack\s+Damage\s+against\s+Rare\s+or\s+Unique\s+Enemies", re.IGNORECASE
)
_PM_RE_313 = re.compile(
    r"Attacks\s+with\s+this\s+Weapon\s+Penetrate\s+(\d+(?:\.\d+)?)%?\s+Elemental\s+Resistances?", re.IGNORECASE
)
_PM_RE_314 = re.compile(
    r"Hits\s+with\s+this\s+Weapon\s+Penetrate\s+(\d+(?:\.\d+)?)%?\s+(Fire|Cold|Lightning)\s+Resistances?",
    re.IGNORECASE,
)
_PM_RE_315 = re.compile(r"\+?(\d+(?:\.\d+)?)\s+to\s+Level\s+of\s+all\s+Strike\s+Skill\s+Gems", re.IGNORECASE)
_PM_RE_316 = re.compile(
    r"(\d+(?:\.\d+)?)%?\s+increased\s+Skill\s+Speed\s+for\s+each\s+Corrupted\s+Item\s+Equipped", re.IGNORECASE
)
_PM_RE_317 = re.compile(
    r"(\d+(?:\.\d+)?)%?\s+increased\s+Spirit\s+for\s+each\s+Corrupted\s+Item\s+Equipped", re.IGNORECASE
)
_PM_RE_318 = re.compile(
    r"\+?(\d+(?:\.\d+)?)%?\s+to\s+Chaos\s+Resistance\s+for\s+each\s+Corrupted\s+Item\s+Equipped", re.IGNORECASE
)
_PM_RE_319 = re.compile(
    r"Gain\s+(\d+(?:\.\d+)?)%?\s+of\s+Damage\s+as\s+Extra\s+Damage\s+of\s+a\s+random\s+Element\s+per\s+Rune\s+Socketed\s+in\s+Equipped\s+Items",
    re.IGNORECASE,
)
_PM_RE_320 = re.compile(
    r"\+?(\d+(?:\.\d+)?)\s+to\s+Spirit\s+per\s+Idol\s+socketed\s+in\s+your\s+Equipment", re.IGNORECASE
)
_PM_RE_321 = re.compile(r"Enemies\s+you\s+Curse\s+take\s+(\d+(?:\.\d+)?)%?\s+increased\s+Damage", re.IGNORECASE)
_PM_RE_322 = re.compile(
    r"\+?(\d+(?:\.\d+)?)%?\s+to\s+(Fire|Cold|Lightning)\s+and\s+Chaos\s+Resistances?", re.IGNORECASE
)
# --- PoE2 1.0.1 Pale Sovereign's Demand / Cultivated Adorned global parsers ---
_PM_RE_323 = re.compile(r"(\d+(?:\.\d+)?)%?\s+(increased|reduced)\s+Global\s+Physical\s+Damage", re.IGNORECASE)
_PM_RE_324 = re.compile(r"(\d+(?:\.\d+)?)%?\s+increased\s+Cost\s+Efficiency\s+of\s+Spells", re.IGNORECASE)
_PM_RE_325 = re.compile(
    r"(\d+(?:\.\d+)?)%?\s+increased\s+(Armour|Evasion\s+Rating|Energy\s+Shield)\s+from\s+Equipped\s+Body\s+Armour",
    re.IGNORECASE,
)
_PM_RE_326 = re.compile(r"(\d+(?:\.\d+)?)%?\s+increased\s+(Life|Mana)\s+Recovery\s+from\s+Flasks", re.IGNORECASE)
_PM_RE_327 = re.compile(r"(\d+(?:\.\d+)?)%?\s+increased\s+(Life|Mana)\s+Flask\s+Charges\s+gained", re.IGNORECASE)
_PM_RE_329 = re.compile(r"Hits\s+Ignore\s+enemy\s+(Fire|Cold|Lightning)\s+Resistance", re.IGNORECASE)
_PM_RE_330 = re.compile(
    r"(\d+(?:\.\d+)?)%?\s+of\s+(Physical|Elemental)\s+Damage\s+taken\s+Recouped\s+as\s+Energy\s+Shield", re.IGNORECASE
)
_PM_RE_331 = re.compile(r"(\d+(?:\.\d+)?)%?\s+increased\s+Area\s+of\s+Effect\s+for\s+Attacks", re.IGNORECASE)
_PM_RE_332 = re.compile(r"Spell\s+Skills\s+have\s+(\d+(?:\.\d+)?)%?\s+increased\s+Area\s+of\s+Effect", re.IGNORECASE)
_PM_RE_333 = re.compile(
    r"(\d+(?:\.\d+)?)%?\s+increased\s+Reservation\s+Efficiency\s+of\s+(Aura|Minion|Companion)\s+Skills", re.IGNORECASE
)
_PM_RE_334 = re.compile(r"Minions\s+have\s+\+?(\d+(?:\.\d+)?)%?\s+to\s+all\s+Elemental\s+Resistances", re.IGNORECASE)
_PM_RE_335 = re.compile(r"Minions\s+have\s+(\d+(?:\.\d+)?)%?\s+increased\s+maximum\s+Life", re.IGNORECASE)
_PM_RE_336 = re.compile(r"Minions\s+have\s+(\d+(?:\.\d+)?)%?\s+increased\s+Movement\s+Speed", re.IGNORECASE)
_PM_RE_337 = re.compile(r"Minions\s+have\s+\+?(\d+(?:\.\d+)?)%?\s+to\s+Chaos\s+Resistance", re.IGNORECASE)
_PM_RE_338 = re.compile(r"\+?(\d+(?:\.\d+)?)%\s+to\s+all\s+maximum\s+Resistances", re.IGNORECASE)
_PM_RE_339 = re.compile(r"(\d+(?:\.\d+)?)%\s+(increased|reduced)\s+Elemental\s+Resistances", re.IGNORECASE)
_PM_RE_340 = re.compile(r"(\d+(?:\.\d+)?)%\s+(increased|reduced)\s+Deflection\s+Rating", re.IGNORECASE)
_PM_RE_341 = re.compile(r"Prevent\s+\+?(\d+(?:\.\d+)?)%\s+of\s+Damage\s+from\s+Deflected\s+Hits", re.IGNORECASE)
_PM_RE_342 = re.compile(r"(\d+(?:\.\d+)?)%\s+(increased|reduced)\s+Stun\s+Buildup", re.IGNORECASE)
_PM_RE_343 = re.compile(
    r"Add\s+(\d+(?:\.\d+)?)%\s+of\s+maximum\s+Energy\s+Shield\s+to\s+your\s+(Stun|Ailment)\s+Threshold",
    re.IGNORECASE,
)
_PM_RE_344 = re.compile(
    r"(\d+(?:\.\d+)?)%\s+increased\s+Attack\s+and\s+Cast\s+Speed\s+with\s+(Fire|Cold|Lightning)\s+Skills",
    re.IGNORECASE,
)
_PM_RE_345 = re.compile(r"(\d+(?:\.\d+)?)%\s+chance\s+to\s+Poison\s+on\s+Hit", re.IGNORECASE)
_PM_RE_346 = re.compile(
    r"(\d+(?:\.\d+)?)%\s+(increased|reduced)\s+(Poison|Bleeding|Ignite|Chill|Freeze|Pin)\s+Duration(?:\s+on\s+Enemies)?",
    re.IGNORECASE,
)
_PM_RE_347 = re.compile(
    r"(\d+(?:\.\d+)?)%\s+(increased|reduced)\s+Magnitude\s+of\s+(Poison|Ignite|Bleeding|Shock|Chill)\s+you\s+inflict",
    re.IGNORECASE,
)
_PM_RE_348 = re.compile(r"Ignites\s+you\s+inflict\s+deal\s+Damage\s+(\d+(?:\.\d+)?)%\s+faster", re.IGNORECASE)
_PM_RE_349 = re.compile(r"Damaging\s+Ailments\s+deal\s+damage\s+(\d+(?:\.\d+)?)%\s+faster", re.IGNORECASE)
_PM_RE_350 = re.compile(
    r"(\d+(?:\.\d+)?)%\s+(increased|reduced)\s+Duration\s+of\s+Damaging\s+Ailments\s+on\s+Enemies", re.IGNORECASE
)
_PM_RE_351 = re.compile(r"(\d+(?:\.\d+)?)%\s+(increased|reduced)\s+chance\s+to\s+inflict\s+Ailments", re.IGNORECASE)
_PM_RE_352 = re.compile(r"(\d+(?:\.\d+)?)%\s+reduced\s+duration\s+of\s+Ailments\s+on\s+you", re.IGNORECASE)
_PM_RE_353 = re.compile(r"(\d+(?:\.\d+)?)%\s+increased\s+Damage\s+with\s+(Bone|Plant)\s+Skills", re.IGNORECASE)
_PM_RE_354 = re.compile(r"(\d+(?:\.\d+)?)%\s+increased\s+Spell\s+Area\s+Damage", re.IGNORECASE)
_PM_RE_355 = re.compile(r"\+?(\d+(?:\.\d+)?)\s+metres?\s+to\s+Melee\s+Strike\s+Range", re.IGNORECASE)
_PM_RE_356 = re.compile(r"You\s+can\s+apply\s+an\s+additional\s+Curse", re.IGNORECASE)
_PM_RE_357 = re.compile(r"Recover\s+(\d+(?:\.\d+)?)%\s+of\s+maximum\s+Life\s+on\s+Kill", re.IGNORECASE)
_PM_RE_358 = re.compile(r"Aura\s+Skills\s+have\s+(\d+(?:\.\d+)?)%\s+increased\s+Magnitudes?", re.IGNORECASE)
_PM_RE_359 = re.compile(r"(\d+(?:\.\d+)?)%\s+increased\s+Area\s+of\s+Effect\s+of\s+Curses", re.IGNORECASE)
_PM_RE_360 = re.compile(r"(\d+(?:\.\d+)?)%\s+faster\s+Curse\s+Activation", re.IGNORECASE)
_PM_RE_361 = re.compile(r"(\d+(?:\.\d+)?)%\s+reduced\s+effect\s+of\s+Curses\s+on\s+you", re.IGNORECASE)
_PM_RE_362 = re.compile(r"Curse\s+Skills\s+have\s+(\d+(?:\.\d+)?)%\s+increased\s+Cast\s+Speed", re.IGNORECASE)
_PM_RE_363 = re.compile(r"(\d+(?:\.\d+)?)%\s+increased\s+Mana\s+Cost\s+Efficiency\s+of\s+Curses", re.IGNORECASE)
_PM_RE_364 = re.compile(
    r"(\d+(?:\.\d+)?)%\s+increased\s+(Blind\s+Effect|Decay\s+inflicted|Pin\s+Buildup|Impale\s+Magnitude|Culling\s+Strike\s+Threshold)",
    re.IGNORECASE,
)
_PM_RE_365 = re.compile(r"You\s+can\s+apply\s+\+(\d+(?:\.\d+)?)\s+Maximum\s+Impales\s+on\s+targets", re.IGNORECASE)
_PM_RE_366 = re.compile(
    r"Targets\s+can\s+be\s+affected\s+by\s+\+(\d+(?:\.\d+)?)\s+of\s+your\s+Poisons\s+at\s+the\s+same\s+time",
    re.IGNORECASE,
)
_PM_RE_367 = re.compile(r"(\d+(?:\.\d+)?)%\s+increased\s+Projectile\s+Speed\s+for\s+Spell\s+Skills", re.IGNORECASE)
_PM_RE_368 = re.compile(r"Minions\s+Revive\s+(\d+(?:\.\d+)?)%\s+faster", re.IGNORECASE)
_PM_RE_369 = re.compile(
    r"Minions\s+have\s+(\d+(?:\.\d+)?)%\s+additional\s+Physical\s+Damage\s+Reduction", re.IGNORECASE
)
_PM_RE_370 = re.compile(r"Minions\s+Regenerate\s+(\d+(?:\.\d+)?)%\s+of\s+maximum\s+Life\s+per\s+second", re.IGNORECASE)
_PM_RE_371 = re.compile(
    r"Companions\s+have\s+(\d+(?:\.\d+)?)%\s+increased\s+(Movement\s+Speed|maximum\s+Life)", re.IGNORECASE
)
_PM_RE_372 = re.compile(r"Companions\s+have\s+\+?(\d+(?:\.\d+)?)%\s+to\s+all\s+Elemental\s+Resistances", re.IGNORECASE)
_PM_RE_373 = re.compile(r"(\d+(?:\.\d+)?)%\s+increased\s+Effect\s+of\s+your\s+Mark\s+Skills", re.IGNORECASE)
_PM_RE_374 = re.compile(r"Warcry\s+Skills\s+have\s+(\d+(?:\.\d+)?)%\s+increased\s+Area\s+of\s+Effect", re.IGNORECASE)
_PM_RE_375 = re.compile(r"(\d+(?:\.\d+)?)%\s+increased\s+total\s+Power\s+counted\s+by\s+Warcries", re.IGNORECASE)
_PM_RE_376 = re.compile(
    r"Empowered\s+Attacks\s+Gain\s+(\d+(?:\.\d+)?)%\s+of\s+Damage\s+as\s+Extra\s+Physical\s+Damage", re.IGNORECASE
)
_PM_RE_377 = re.compile(r"(\d+(?:\.\d+)?)%\s+reduced\s+Slowing\s+Potency\s+of\s+Debuffs\s+on\s+You", re.IGNORECASE)
_PM_RE_378 = re.compile(r"Debuffs\s+on\s+you\s+expire\s+(\d+(?:\.\d+)?)%\s+faster", re.IGNORECASE)
_PM_RE_379 = re.compile(r"Buffs\s+on\s+you\s+expire\s+(\d+(?:\.\d+)?)%\s+slower", re.IGNORECASE)

# --- PoE2 1.0.1 PR 4 unique equipment & weapon-local elemental parsers ---
_PM_RE_380 = re.compile(r"(?:This\s+Weapon\s+)?has\s+(\d+(?:\.\d+)?)%\s+increased\s+Elemental\s+Damage", re.IGNORECASE)
_PM_RE_381 = re.compile(
    r"(?:This\s+Weapon\s+)?has\s+(\d+(?:\.\d+)?)%\s+increased\s+(Fire|Cold|Lightning)\s+Damage", re.IGNORECASE
)
_PM_RE_382 = re.compile(r"Has\s+(\+?)(\d+)\s+Charm\s+Slots?", re.IGNORECASE)
_PM_RE_383 = re.compile(
    r"(\d+(?:\.\d+)?)%\s+(increased|reduced)\s+(?:Flask\s+)?(Life|Mana)\s+Recovery(?:\s+from\s+Flasks|\s+rate)",
    re.IGNORECASE,
)
_PM_RE_384 = re.compile(r"Offering\s+Skills\s+have\s+(\d+(?:\.\d+)?)%\s+increased\s+Buff\s+effect", re.IGNORECASE)
_PM_RE_385 = re.compile(r"Intimidate\s+enemies\s+when\s+they\s+Hit\s+you", re.IGNORECASE)
_PM_RE_386 = re.compile(r"(\d+(?:\.\d+)?)%\s+increased\s+Life\s+and\s+Mana\s+Regeneration\s+Rate", re.IGNORECASE)
_PM_RE_387 = re.compile(r"(\d+(?:\.\d+)?)%\s+increased\s+speed\s+of\s+Recoup\s+Effects", re.IGNORECASE)
_PM_RE_388 = re.compile(r"\+?(\d+(?:\.\d+)?)\s+to\s+Ailment\s+Threshold", re.IGNORECASE)
_PM_RE_389 = re.compile(r"\+\s*(\d+)\s+to\s+maximum\s+(Fire|Cold|Lightning)\s+Infusions?", re.IGNORECASE)
_PM_RE_390 = re.compile(r"\+(\d+)\s+(Strength|Dexterity|Intelligence)\s+Requirement", re.IGNORECASE)
_PM_RE_391 = re.compile(r"(\d+(?:\.\d+)?)%\s+increased\s+(Dexterity|Intelligence)\s+Requirement", re.IGNORECASE)
_PM_RE_392 = re.compile(
    r"(\d+(?:\.\d+)?)%\s+more\s+Spell\s+(Physical|Fire|Cold|Lightning|Chaos)\s+Damage", re.IGNORECASE
)
_PM_RE_393 = re.compile(r"Spells\s+have\s+\+(\d+(?:\.\d+)?)\s+seconds?\s+to\s+Total\s+Cast\s+Time", re.IGNORECASE)
_PM_RE_394 = re.compile(r"Lose\s+(\d+(?:\.\d+)?)%\s+of\s+maximum\s+(Life|Mana)\s+on\s+Kill", re.IGNORECASE)
_PM_RE_395 = re.compile(r"Gain\s+no\s+inherent\s+bonus\s+from\s+Intelligence", re.IGNORECASE)
_PM_RE_396 = re.compile(
    r"Your\s+base\s+Energy\s+Shield\s+Recharge\s+Delay\s+is\s+(\d+(?:\.\d+)?)\s+seconds?", re.IGNORECASE
)
_PM_RE_397 = re.compile(
    r"(\d+(?:\.\d+)?)%\s+chance\s+to\s+be\s+inflicted\s+with\s+Bleeding\s+when\s+Hit", re.IGNORECASE
)
_PM_RE_398 = re.compile(r"(\d+(?:\.\d+)?)%\s+less\s+Rage\s+effect", re.IGNORECASE)
_PM_RE_399 = re.compile(r"(\d+(?:\.\d+)?)%\s+more\s+Global\s+Evasion\s+Rating\s+and\s+Energy\s+Shield", re.IGNORECASE)
_PM_RE_400 = re.compile(r"(\d+(?:\.\d+)?)%\s+chance\s+to\s+inflict\s+Bleeding\s+on\s+Hit", re.IGNORECASE)
_PM_RE_401 = re.compile(
    r"local\s+weapon\s+implicit\s+hidden\s*%?\s*base\s+damage\s+is\s+cold\s*\[(\d+(?:\.\d+)?)\]", re.IGNORECASE
)
_PM_RE_402 = re.compile(
    r"local\s+weapon\s+implicit\s+hidden\s*%?\s*base\s+damage\s+is\s+fire\s*\[(\d+(?:\.\d+)?)\]", re.IGNORECASE
)
_PM_RE_403 = re.compile(
    r"Attacks\s+Gain\s+(\d+(?:\.\d+)?)%\s+of\s+Damage\s+as\s+Extra\s+(Physical|Fire|Cold|Lightning|Chaos)\s+Damage",
    re.IGNORECASE,
)
_PM_RE_404 = re.compile(
    r"(-?\d+(?:\.\d+)?)%\s+(increased|reduced)\s+Charm\s+Charges\s+(gained|used)",
    re.IGNORECASE,
)
_PM_RE_405 = re.compile(
    r"(\d+(?:\.\d+)?)%\s+(increased|reduced)\s+Mana\s+Cost\s+of\s+Skills",
    re.IGNORECASE,
)
_PM_RE_406 = re.compile(
    r"(\d+(?:\.\d+)?)%\s+chance\s+to\s+gain\s+an\s+additional\s+random\s+Charge\s+when\s+you\s+gain\s+a\s+Charge",
    re.IGNORECASE,
)
_PM_RE_407 = re.compile(
    r"Skills\s+have\s+(\d+(?:\.\d+)?)%\s+chance\s+to\s+not\s+remove\s+Charges\s+but\s+still\s+count\s+as\s+consuming\s+them",
    re.IGNORECASE,
)
_PM_RE_408 = re.compile(
    r"(-?\d+(?:\.\d+)?)%\s+(reduced|increased)\s+Endurance,\s+Frenzy\s+and\s+Power\s+Charge\s+Duration",
    re.IGNORECASE,
)

# Strictly verified zero-combat, zero-downside utility / cosmetic lines.
_SAFE_NON_COMBAT_RE: tuple[re.Pattern[str], ...] = (
    re.compile(r"^\d+(?:\.\d+)?%\s+(?:increased|reduced)\s+Light Radius$", re.IGNORECASE),
    re.compile(r"^\d+(?:\.\d+)?%\s+increased Quantity of Gold(?: Dropped by Slain Enemies)?$", re.IGNORECASE),
    re.compile(r"^\d+(?:\.\d+)?%\s+increased Experience gain$", re.IGNORECASE),
    re.compile(r"^\d+(?:\.\d+)?%\s+reduced Experience gained per \d+ Player levels$", re.IGNORECASE),
    re.compile(r"^Extra gore$", re.IGNORECASE),
    re.compile(r"^Surprise enemies in your Presence when you break Stealth$", re.IGNORECASE),
    re.compile(r"^Corrupting will always result in change$", re.IGNORECASE),
    re.compile(r"^Grants Skill:\s*(?:Parry|Spear Throw|Raise Shield|Chaos Bolt|Impurity)$", re.IGNORECASE),
    re.compile(r"^(?:Corrupted|Mirrored|Sanctified|Unmodifiable)$"),
)


def is_safe_non_combat_line(line: str) -> bool:
    """Return True ONLY for verified zero-combat, zero-downside utility or metadata lines.

    Never returns True for any line with a combat downside, conditional combat effect, or unmodeled mechanic.
    """
    s = line.strip()
    if not s:
        return False
    return any(pat.fullmatch(s) is not None for pat in _SAFE_NON_COMBAT_RE)


@functools.lru_cache(maxsize=16384)
def _parse_mod_line_ops(
    s: str,
    is_weapon: bool,
    is_armour: bool,
) -> tuple[tuple[bool, int, str, float], ...]:
    """Pure cached parser returning `(is_glob, op, key, val)` ops (`op`: 0=add, 1=set, 2=max)."""
    ops: list[tuple[bool, int, str, float]] = []

    # --- Weapon-local mods (all 5 damage types: phys, cold, fire, light, chaos) ---
    if is_weapon:
        if m := _PM_RE_001.fullmatch(s):
            ops.append((False, 0, "phys_pct", float(m.group(1))))
            return tuple(ops)
        if m := _PM_RE_002.fullmatch(s):
            dt = "light" if m.group(3).lower() == "lightning" else m.group(3).lower()[:4]
            if m.group(3).lower() == "chaos":
                dt = "chaos"
            ops.append((False, 0, f"{dt}_min", float(m.group(1))))
            ops.append((False, 0, f"{dt}_max", float(m.group(2))))
            return tuple(ops)
        if m := _PM_RE_003.fullmatch(s):
            ops.append((False, 0, "aps_pct", float(m.group(1))))
            return tuple(ops)
        if m := _PM_RE_004.fullmatch(s):
            v = -float(m.group(1))
            ops.append((False, 0, "local_as_inc", v))
            ops.append((False, 0, "aps_pct", v))
            return tuple(ops)
        if m := _PM_RE_005.fullmatch(s):
            ops.append((False, 0, "crit_flat", float(m.group(1))))
            return tuple(ops)
        if m := _PM_RE_006.fullmatch(s):
            ops.append((False, 0, "crit_pct", float(m.group(1))))
            return tuple(ops)
        if m := _PM_RE_007.fullmatch(s):
            ops.append((True, 0, "crit_mult_flat", float(m.group(1))))
            return tuple(ops)
        if m := _PM_RE_380.fullmatch(s):
            ops.append((False, 0, "ele_pct", float(m.group(1))))
            return tuple(ops)
        if m := _PM_RE_381.fullmatch(s):
            ek = "light" if m.group(2).lower() == "lightning" else m.group(2).lower()
            ops.append((False, 0, f"{ek}_pct", float(m.group(1))))
            return tuple(ops)
        if m := _PM_RE_401.fullmatch(s):
            ops.append((True, 0, "base_dmg_to_cold_pct", float(m.group(1))))
            return tuple(ops)
        if m := _PM_RE_402.fullmatch(s):
            ops.append((True, 0, "base_dmg_to_fire_pct", float(m.group(1))))
            return tuple(ops)

    # --- Armour-local mods ---
    if is_armour:
        if m := _PM_RE_008.fullmatch(s):
            v = float(m.group(1)) * (1.0 if m.group(2) == "increased" else -1.0)
            ops.append((False, 0, "ar_pct", v))
            ops.append((False, 0, "ev_pct", v))
            ops.append((False, 0, "es_pct", v))
            return tuple(ops)
        if m := _PM_RE_009.fullmatch(s):
            v = float(m.group(1))
            ops.append((False, 0, "ar_pct", v))
            ops.append((False, 0, "ev_pct", v))
            return tuple(ops)
        if m := _PM_RE_010.fullmatch(s):
            v = float(m.group(1))
            ops.append((False, 0, "ar_pct", v))
            ops.append((False, 0, "es_pct", v))
            return tuple(ops)
        if m := _PM_RE_011.fullmatch(s):
            v = float(m.group(1))
            ops.append((False, 0, "ev_pct", v))
            ops.append((False, 0, "es_pct", v))
            return tuple(ops)
        if m := _PM_RE_012.fullmatch(s):
            ops.append((False, 0, "ar_pct", float(m.group(1))))
            return tuple(ops)
        if m := _PM_RE_013.fullmatch(s):
            ops.append((False, 0, "ar_flat", float(m.group(1))))
            return tuple(ops)
        if m := _PM_RE_014.fullmatch(s):
            ops.append((False, 0, "ev_pct", float(m.group(1))))
            return tuple(ops)
        if m := _PM_RE_015.fullmatch(s):
            ops.append((False, 0, "ev_flat", float(m.group(1))))
            return tuple(ops)
        if m := _PM_RE_016.fullmatch(s):
            v = float(m.group(1)) * (1.0 if m.group(2) == "increased" else -1.0)
            if m.group(3):
                ops.append((True, 0, "inc_es", v))
            else:
                ops.append((False, 0, "es_pct", v))
            return tuple(ops)
        if m := _PM_RE_017.fullmatch(s):
            ops.append((False, 0, "es_flat", float(m.group(1))))
            return tuple(ops)

    # --- Global flat attack damage (all 5 types -> canonical `glob_<type>_min/max` only) ---
    if m := _PM_RE_018.fullmatch(s):
        dt = (
            "light"
            if m.group(3).lower() == "lightning"
            else ("chaos" if m.group(3).lower() == "chaos" else m.group(3).lower()[:4])
        )
        lo_v, hi_v = float(m.group(1)), float(m.group(2))
        ops.append((True, 0, f"glob_{dt}_min", lo_v))
        ops.append((True, 0, f"glob_{dt}_max", hi_v))
        return tuple(ops)

    # Non-weapon `Adds X to Y <Type> Damage` (e.g. Quivers, Rings) -> canonical `glob_<type>_min/max`
    if not is_weapon and (m := _PM_RE_002.fullmatch(s)):
        dt_l = m.group(3).lower()
        dt = "light" if dt_l == "lightning" else ("chaos" if dt_l == "chaos" else dt_l[:4])
        ops.append((True, 0, f"glob_{dt}_min", float(m.group(1))))
        ops.append((True, 0, f"glob_{dt}_max", float(m.group(2))))
        return tuple(ops)

    # --- Global pools, Spirit, Defences, Attributes, Resists ---
    if m := _PM_RE_019.fullmatch(s):
        ops.append((True, 0, "flat_life", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_020.fullmatch(s):
        ops.append((True, 0, "flat_mana", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_021.fullmatch(s):
        ops.append((True, 0, "spirit", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_013.fullmatch(s):
        ops.append((True, 0, "global_flat_ar", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_015.fullmatch(s):
        ops.append((True, 0, "global_flat_ev", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_017.fullmatch(s):
        ops.append((True, 0, "global_flat_es", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_012.fullmatch(s):
        ops.append((True, 0, "inc_armour", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_014.fullmatch(s):
        ops.append((True, 0, "inc_evasion", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_022.fullmatch(s):
        ops.append((True, 0, "inc_es", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_023.fullmatch(s):
        ops.append((True, 0, "armour_to_ele", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_024.fullmatch(s):
        ops.append((True, 0, "armour_to_fire", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_025.fullmatch(s):
        ops.append((True, 0, "str", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_026.fullmatch(s):
        ops.append((True, 0, "str", -(float(m.group(1)))))
        return tuple(ops)
    if m := _PM_RE_027.fullmatch(s):
        ops.append((True, 0, "dex", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_028.fullmatch(s):
        ops.append((True, 0, "dex", -(float(m.group(1)))))
        return tuple(ops)
    if m := _PM_RE_029.fullmatch(s):
        ops.append((True, 0, "int", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_030.fullmatch(s):
        ops.append((True, 0, "int", -(float(m.group(1)))))
        return tuple(ops)
    if m := _PM_RE_031.fullmatch(s):
        v = float(m.group(1))
        amap = {"strength": "str", "dexterity": "dex", "intelligence": "int"}
        for grp in (m.group(2), m.group(3)):
            ak = amap[grp.lower()]
            ops.append((True, 0, ak, v))
        return tuple(ops)
    if m := _PM_RE_032.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2) == "increased" else -1.0)
        amap = {"strength": "pct_str", "dexterity": "pct_dex", "intelligence": "pct_int"}
        ak = amap[m.group(3).lower()]
        ops.append((True, 0, ak, v))
        return tuple(ops)
    if m := _PM_RE_033.fullmatch(s):
        v = float(m.group(1))
        ops.append((True, 0, "str", v))
        ops.append((True, 0, "dex", v))
        ops.append((True, 0, "int", v))
        return tuple(ops)
    if m := _PM_RE_034.fullmatch(s):
        rmap = {"fire": "fire_res", "cold": "cold_res", "lightning": "light_res", "chaos": "chaos_res"}
        rk = rmap[m.group(2).lower()]
        ops.append((True, 0, rk, float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_035.fullmatch(s):
        v = float(m.group(1))
        rmap = {"fire": "fire_res", "cold": "cold_res", "lightning": "light_res"}
        for grp in (m.group(2), m.group(3)):
            rk = rmap[grp.lower()]
            ops.append((True, 0, rk, v))
        return tuple(ops)
    if m := _PM_RE_036.fullmatch(s):
        v = float(m.group(1))
        ops.append((True, 0, "fire_res", v))
        ops.append((True, 0, "cold_res", v))
        ops.append((True, 0, "light_res", v))
        return tuple(ops)
    if m := _PM_RE_037.fullmatch(s):
        v = float(m.group(1))
        ops.append((True, 0, "max_fire_res", v))
        ops.append((True, 0, "max_cold_res", v))
        ops.append((True, 0, "max_light_res", v))
        return tuple(ops)
    if m := _PM_RE_038.fullmatch(s):
        k = f"max_{'light' if m.group(2).lower() == 'lightning' else m.group(2).lower()}_res"
        ops.append((True, 0, k, float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_039.fullmatch(s):
        ops.append((True, 0, "all_gem_lv", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_040.fullmatch(s):
        ops.append((True, 0, "corrupted_gem_lv", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_041.fullmatch(s):
        ops.append((True, 0, "melee_gem_lv", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_042.fullmatch(s):
        sk = _NON_ALNUM_RE.sub("_", m.group(2).lower()).strip("_")
        ops.append((True, 0, f"{sk}_gem_lv", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_043.fullmatch(s):
        ops.append((True, 0, "inc_life", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_044.fullmatch(s):
        ops.append((True, 0, "inc_mana", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_045.fullmatch(s):
        ops.append((True, 0, "phys_dr_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_046.fullmatch(s):
        ck = m.group(2).lower()
        ops.append((True, 0, f"max_{ck}_charges", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_047.fullmatch(s):
        ek = "light" if m.group(2).lower() == "lightning" else m.group(2).lower()
        ops.append((True, 0, f"pen_{ek}", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_048.fullmatch(s):
        ops.append((True, 0, "inc_ele_attack_dmg", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_007.fullmatch(s):
        ops.append((True, 0, "crit_mult_flat", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_049.fullmatch(s):
        ops.append((True, 0, "inc_life_regen_rate", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_050.fullmatch(s):
        ops.append((True, 0, "inc_es_recovery_rate", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_051.fullmatch(s):
        ops.append((True, 0, "cost_efficiency", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_052.fullmatch(s):
        ops.append((True, 0, "mana_cost_efficiency", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_053.fullmatch(s):
        ops.append((True, 0, "life_cost_efficiency", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_054.fullmatch(s):
        ops.append((True, 0, "soul_core_effect_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_055.fullmatch(s):
        ops.append((True, 0, "socketed_augment_effect_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_056.fullmatch(s):
        ops.append((True, 0, "inc_bleed_mag", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_057.fullmatch(s):
        ops.append((True, 0, "max_rage", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_058.fullmatch(s):
        ops.append((True, 0, "rage_on_hit", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_059.fullmatch(s):
        ops.append((True, 0, "glory_max_rage", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_060.fullmatch(s):
        ops.append((True, 0, "instant_max_rage_chance_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_061.fullmatch(s):
        ops.append((True, 0, "ev_to_deflection_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_062.fullmatch(s):
        ops.append((True, 0, "inc_deflection_while_moving", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_063.fullmatch(s):
        ops.append((True, 0, "deflection_dmg_prevented_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_064.fullmatch(s):
        ops.append((True, 0, "inc_crit_dmg_power_charge_recent", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_065.fullmatch(s):
        ops.append((True, 0, "inc_attack_dmg_surrounded", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_066.fullmatch(s):
        ops.append((True, 0, "surrounded_fewer_enemies", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_067.fullmatch(s):
        ops.append((True, 0, "inc_skill_speed_full_mana", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_068.fullmatch(s):
        ops.append((True, 0, "life_as_extra_es_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_069.fullmatch(s):
        ops.append((True, 0, "mom_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_070.fullmatch(s):
        rk = m.group(2).lower()
        ops.append((True, 0, f"recoup_{rk}_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_071.fullmatch(s):
        ops.append((True, 0, "phys_blood_loss_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_072.fullmatch(s):
        rk = m.group(2).lower()
        ops.append((True, 0, f"adorned_corrupted_{rk}_jewel_eff_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_073.fullmatch(s):
        val_l = float(m.group(1))
        ops.append((True, 0, "life_leech_speed_pct", val_l if m.group(2).lower() == "faster" else -val_l))
        return tuple(ops)
    if m := _PM_RE_003.fullmatch(s):
        ops.append((True, 0, "inc_as", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_004.fullmatch(s):
        ops.append((True, 0, "inc_as", -(float(m.group(1)))))
        return tuple(ops)
    if m := _PM_RE_074.fullmatch(s):
        ops.append((True, 0, "less_attack_dmg_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_075.fullmatch(s):
        ops.append((True, 0, "less_skill_speed_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_076.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2) == "increased" else -1.0)
        ops.append((True, 0, "cast_speed", v))
        return tuple(ops)
    if m := _PM_RE_077.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2) == "increased" else -1.0)
        ops.append((True, 0, "cdr_inc", v))
        return tuple(ops)
    if m := _PM_RE_078.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2) == "increased" else -1.0)
        ops.append((True, 0, "skill_dur_inc", v))
        return tuple(ops)
    if m := _PM_RE_079.fullmatch(s):
        ops.append((True, 0, "inc_skill_speed", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_080.fullmatch(s):
        ops.append((True, 0, "inc_ms", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_081.fullmatch(s):
        ops.append((True, 0, "inc_ms", -(float(m.group(1)))))
        return tuple(ops)
    if m := _PM_RE_006.fullmatch(s):
        ops.append((True, 0, "inc_crit", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_082.fullmatch(s):
        ops.append((True, 0, "inc_crit_dmg", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_083.fullmatch(s):
        ops.append((True, 0, "cc_ambush", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_084.fullmatch(s):
        v = float(m.group(1))
        ops.append((True, 0, "flat_acc", v))
        return tuple(ops)
    if m := _PM_RE_085.fullmatch(s):
        ops.append((True, 0, "mana_regen_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_086.fullmatch(s):
        ops.append((True, 0, "life_regen_flat", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_087.fullmatch(s):
        ops.append((True, 0, "life_regen_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_088.fullmatch(s):
        ops.append((True, 0, "phys_life_leech", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_089.fullmatch(s):
        ops.append((True, 0, "phys_mana_leech", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_090.fullmatch(s):
        ops.append((True, 0, "inc_life_leeched", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_091.fullmatch(s):
        ops.append((True, 0, "rage_on_melee_hit", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_092.fullmatch(s):
        kmap = {
            "melee": "inc_melee_dmg",
            "attack": "inc_attack_dmg",
            "cold": "inc_cold",
            "fire": "inc_fire",
            "lightning": "inc_light",
            "physical": "inc_phys",
            "chaos": "inc_chaos",
            "elemental": "inc_ele",
        }
        k = kmap[m.group(2).lower()]
        ops.append((True, 0, k, float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_093.fullmatch(s):
        ops.append((True, 0, "inc_empowered_dmg", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_094.fullmatch(s):
        ops.append((True, 0, "inc_block", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_095.fullmatch(s):
        ops.append((True, 0, "inc_aoe", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_096.fullmatch(s):
        ops.append((True, 0, "inc_generic_dmg", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_097.fullmatch(s):
        ops.append((True, 0, "item_rarity", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_098.fullmatch(s):
        ops.append((True, 0, "item_rarity", -(float(m.group(1)))))
        return tuple(ops)
    if m := _PM_RE_099.fullmatch(s):
        return tuple(ops)
    if m := _PM_RE_100.fullmatch(s):
        ops.append((True, 0, "item_rarity_per_socket", float(m.group(1))))
        return tuple(ops)
    # --- Morior Invictus (all 10 PoE2 1.0 random_mod_pool `per Socket filled` lines) ---
    if m := _PM_RE_101.fullmatch(s):
        ops.append((True, 0, "all_attrs_per_socket", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_102.fullmatch(s):
        ops.append((True, 0, "all_ele_res_per_socket", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_103.fullmatch(s):
        ops.append((True, 0, "life_per_socket", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_104.fullmatch(s):
        ops.append((True, 0, "mana_per_socket", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_105.fullmatch(s):
        ops.append((True, 0, "chaos_res_per_socket", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_106.fullmatch(s):
        ops.append((True, 0, "global_def_pct_per_socket", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_107.fullmatch(s):
        ops.append((True, 0, "life_regen_per_socket", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_108.fullmatch(s):
        ops.append((True, 0, "reduced_crit_taken_per_socket", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_109.fullmatch(s):
        ops.append((True, 0, "spirit_per_socket", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_110.fullmatch(s):
        ops.append((True, 0, "stun_thresh_per_socket", float(m.group(1))))
        return tuple(ops)
    # --- Additional unique downsides & PoE2 1.0 chase unique mechanics ---
    if m := _PM_RE_111.fullmatch(s):
        ops.append((True, 0, "inc_life", -(float(m.group(1)))))
        return tuple(ops)
    if m := _PM_RE_112.fullmatch(s):
        v = float(m.group(1))
        ops.append((True, 0, "inc_armour", -(v)))
        ops.append((True, 0, "inc_evasion", -(v)))
        ops.append((True, 0, "inc_es", -(v)))
        return tuple(ops)
    if m := _PM_RE_113.fullmatch(s):
        ops.append((True, 0, "inc_spell", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_114.fullmatch(s):
        ops.append((True, 0, "flat_cd_s", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_115.fullmatch(s):
        ops.append((True, 0, "widowhail_quiver_eff_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_116.fullmatch(s):
        ops.append((True, 0, "ryslatha_more_max_phys_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_117.fullmatch(s):
        ops.append((True, 0, "ryslatha_less_min_phys_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_118.fullmatch(s):
        ops.append((True, 0, "yoke_inc_dmg_per_ailment", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_119.fullmatch(s):
        ops.append((True, 0, "reduced_ele_ailment_dur_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_120.fullmatch(s):
        ops.append((True, 0, "non_fire_taken_as_fire_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_121.fullmatch(s):
        ops.append((True, 0, "presence_enemy_fire_res", -(float(m.group(1)))))
        return tuple(ops)
    if s == "Avatar of Fire":
        ops.append((True, 1, "avatar_of_fire", 1.0))
        return tuple(ops)
    if m := _PM_RE_122.fullmatch(s):
        ops.append((True, 0, "dmg_bypasses_es_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_123.fullmatch(s):
        ops.append((True, 0, "mana_as_extra_es_pct", float(m.group(1))))
        return tuple(ops)
    if s == "Your Critical Hit Chance cannot be Rerolled":
        ops.append((True, 1, "cannot_reroll_crit", 1.0))
        return tuple(ops)
    if s == "Armour is increased by Uncapped Fire Resistance":
        ops.append((True, 1, "uncapped_fire_res_to_armour", 1.0))
        return tuple(ops)
    if s == "Energy Shield is increased by Uncapped Cold Resistance":
        ops.append((True, 1, "uncapped_cold_res_to_es", 1.0))
        return tuple(ops)
    if s == "Evasion Rating is increased by Uncapped Lightning Resistance":
        ops.append((True, 1, "uncapped_light_res_to_evasion", 1.0))
        return tuple(ops)
    if s == "Elemental Ailment Threshold is increased by Uncapped Chaos Resistance":
        ops.append((True, 1, "uncapped_chaos_res_to_ailment_thresh", 1.0))
        return tuple(ops)
    if m := _PM_RE_124.fullmatch(s):
        ops.append((True, 0, "abyssus_phys_min_per_rage", float(m.group(1))))
        ops.append((True, 0, "abyssus_phys_max_per_rage", float(m.group(2))))
        return tuple(ops)
    if m := _PM_RE_125.fullmatch(s):
        ops.append((True, 0, "abyssus_inc_phys_taken_per_rage", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_126.fullmatch(s):
        ops.append((True, 0, "abyssus_life_on_kill_per_rage", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_127.fullmatch(s):
        src_scope = (m.group(2) or "").strip().lower()
        dst = {
            "fire": "fire",
            "cold": "cold",
            "lightning": "light",
            "chaos": "chaos",
            "physical": "phys",
        }[m.group(3).lower()]
        val_f = float(m.group(1))
        if not src_scope:
            ek = f"extra_{dst}"
        elif src_scope == "physical":
            ek = f"extra_phys_{dst}"
        elif src_scope == "elemental":
            ek = f"extra_ele_{dst}"
        else:
            ek = f"extra_{dst}"
        ops.append((True, 0, ek, val_f))
        return tuple(ops)
    if m := _PM_RE_128.fullmatch(s):
        ops.append((True, 0, "self_life_degen_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_129.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2) == "increased" else -1.0)
        ops.append((True, 0, "life_recovery_rate_inc", v))
        return tuple(ops)
    if m := _PM_RE_130.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2) == "increased" else -1.0)
        ops.append((True, 0, "es_recharge_rate_inc", v))
        return tuple(ops)
    if m := _PM_RE_131.fullmatch(s):
        ops.append((True, 0, "life_to_es_conv_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_132.fullmatch(s):
        dmap = {
            "fire": "phys_taken_as_fire",
            "cold": "phys_taken_as_cold",
            "lightning": "phys_taken_as_light",
            "chaos": "phys_taken_as_chaos",
        }
        dk = dmap[m.group(2).lower()]
        ops.append((True, 0, dk, float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_133.fullmatch(s):
        lk = "life_on_kill" if m.group(2) == "Life" else "mana_on_kill"
        ops.append((True, 0, lk, float(m.group(1))))
        return tuple(ops)
    if s == "You have no Spirit":
        ops.append((True, 1, "no_spirit", 1.0))
        return tuple(ops)
    if m := _PM_RE_134.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2) == "increased" else -1.0)
        ops.append((True, 0, "spirit_pct", v))
        return tuple(ops)
    if m := _PM_RE_135.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2) == "increased" else -1.0)
        ops.append((True, 0, "spirit_res_eff", v))
        return tuple(ops)
    if m := _PM_RE_136.fullmatch(s):
        ops.append((True, 0, "attr_req_inc_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_137.fullmatch(s):
        fk = "flask_life_rec_rate_inc" if m.group(2) == "Life" else "flask_mana_rec_rate_inc"
        ops.append((True, 0, fk, float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_138.fullmatch(s):
        fk = "life_flask_charges_per_s" if m.group(1) == "Life" else "mana_flask_charges_per_s"
        ops.append((True, 0, fk, float(m.group(2))))
        return tuple(ops)

    # --- Canonical PoE2 1.0 Unique Mechanics & Flags ---
    if s == "Inevitable Attack Critical Hits":
        ops.append((True, 1, "inevitable_attack_crits", 1.0))
        return tuple(ops)
    if s == "Cannot be Blinded":
        ops.append((True, 1, "cannot_be_blinded", 1.0))
        return tuple(ops)
    if s == "Blood Magic":
        ops.append((True, 1, "blood_magic", 1.0))
        return tuple(ops)
    if m := _PM_RE_139.fullmatch(s):
        ops.append((True, 0, "phys_taken_as_fire", float(m.group(1))))
        return tuple(ops)
    if "Excess Life Recovery from Leech is applied to Energy Shield" in s:
        ops.append((True, 1, "soul_tether", 1.0))
        return tuple(ops)
    if s == "Reflects opposite Ring":
        ops.append((True, 1, "kalandras_touch", 1.0))
        return tuple(ops)
    if s == "This Flask cannot be Used but applies its Effect constantly":
        ops.append((True, 1, "laviangas_spirits", 1.0))
        return tuple(ops)
    if m := _PM_RE_140.fullmatch(s):
        ops.append((True, 1, "flask_reduced_amount_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_141.fullmatch(s):
        ops.append((True, 1, "blood_price_pct", float(m.group(1))))
        return tuple(ops)
    if s == "Enemies in your Presence have at least 10% of Life Reserved":
        ops.append((True, 2, "boss_life_reserved_pct", 10.0))
        return tuple(ops)
    if s == "Critical Hits ignore Enemy Monster Elemental Resistances":
        ops.append((True, 1, "crit_ignores_ele_res", 1.0))
        return tuple(ops)
    if "Shade duration is infinite" in s:
        ops.append((True, 1, "infinite_shades", 1.0))
        return tuple(ops)
    if "Trigger Curtain Call when your Marks Activate" in s:
        ops.append((True, 1, "fidelio_curtain_call", 1.0))
        return tuple(ops)
    if s == "Vaal Pact":
        ops.append((True, 1, "vaal_pact", 1.0))
        return tuple(ops)
    if s == "Life Regeneration is applied to Energy Shield instead":
        ops.append((True, 1, "life_regen_to_es", 1.0))
        return tuple(ops)
    if s == "Soul Eater":
        ops.append((True, 1, "soul_eater", 1.0))
        return tuple(ops)
    if "Eat a Soul when you Hit a Unique Enemy" in s:
        ops.append((True, 1, "boss_soul_eater", 1.0))
        return tuple(ops)
    if s == "Lose all Rage on reaching Maximum Rage":
        ops.append((True, 1, "lose_all_rage_at_max", 1.0))
        return tuple(ops)
    if s == "Lose all Power Charges on reaching maximum Power Charges":
        ops.append((True, 1, "lose_all_power_charges_at_max", 1.0))
        return tuple(ops)
    if s == "Glancing Blows":
        ops.append((True, 1, "glancing_blows", 1.0))
        return tuple(ops)
    if s == "Only Soul Cores can be Socketed in this item":
        ops.append((True, 1, "only_soul_cores", 1.0))
        return tuple(ops)
    if m := _PM_RE_142.fullmatch(s):
        ops.append((True, 1, "augment_socket_override", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_143.fullmatch(s):
        ops.append((True, 0, "corrupted_gem_mana_to_life_pct", float(m.group(1))))
        return tuple(ops)
    if m := _ADDITIONAL_AUGMENT_SLOT_RE.fullmatch(s):
        norm_slot = _SLOT_NAME_NORMALIZATION.get(m.group(1).strip().lower(), m.group(1).strip().lower())
        key_prefix = "soul_core_also_" if "soul core" in s.lower() else "augment_also_"
        ops.append((True, 1, f"{key_prefix}{norm_slot}", 1.0))
        return tuple(ops)
    if m := _PM_RE_144.fullmatch(s):
        ops.append((True, 0, "es_degen_pct_per_sec", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_145.fullmatch(s):
        ops.append((True, 0, "life_degen_per_sec_with_soul", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_146.fullmatch(s):
        ops.append((True, 0, "less_life_regen_rate_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_147.fullmatch(s):
        ops.append((True, 0, "inc_life_regen_per_soul", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_148.fullmatch(s):
        ops.append((True, 1, "random_charge_on_max_rage_cd", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_149.fullmatch(s):
        slug = _NON_ALNUM_RE.sub("_", m.group(2).strip().lower()).strip("_")
        ops.append((True, 1, f"granted_skill_{slug}", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_150.fullmatch(s):
        ops.append((True, 1, "full_mana_threshold_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_151.fullmatch(s):
        ops.append((True, 0, "power_charge_remnant_chance_pct", float(m.group(1))))
        return tuple(ops)
    if s == "Has no Attribute Requirements":
        ops.append((True, 1, "no_attr_requirements", 1.0))
        return tuple(ops)
    if s == "Cannot be Light Stunned by Deflected Hits":
        ops.append((True, 1, "cannot_be_light_stunned_deflected", 1.0))
        return tuple(ops)
    if s == "Life Recovery from Flasks is instant":
        ops.append((True, 1, "instant_life_flask", 1.0))
        return tuple(ops)
    if s == "Life Recovery from Flasks can Overflow Maximum Life":
        ops.append((True, 1, "life_flask_overflow", 1.0))
        return tuple(ops)
    if s == "Life Regeneration can Overflow Maximum Life":
        ops.append((True, 1, "life_regen_overflow", 1.0))
        return tuple(ops)
    if s == "No Physical Damage":
        ops.append((True, 1, "no_phys_dmg", 1.0))
        return tuple(ops)
    if m := _PM_RE_152.fullmatch(s):
        ops.append((True, 0, "instant_flask_recovery_pct", float(m.group(1))))
        return tuple(ops)
    if "Consecrated Ground" in s and "stationary" in s.lower():
        ops.append((True, 1, "sulphur_consecrated_ground", 1.0))
        return tuple(ops)
    if m := _PM_RE_153.fullmatch(s):
        eff = m.group(2).strip()
        if eff.startswith("+") and "increased" in eff:
            eff = eff[1:]
        return _parse_mod_line_ops(eff, False, False)

    # --- Wave 16a: Generic rare, augment, base, unique & special-mod rules ---
    if _PM_RE_255.fullmatch(s):
        ops.append((True, 1, "socketed_idols_use_bonded_modifiers", 1.0))
        return tuple(ops)
    if m := _PM_RE_154.fullmatch(s):
        ops.append((True, 0, "flask_charges_gained_inc", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_155.fullmatch(s):
        ops.append((True, 0, "flask_charges_used_red", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_156.fullmatch(s):
        ops.append((True, 0, "flask_charges_per_second", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_157.fullmatch(s):
        ops.append((True, 0, "flask_duration_inc", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_158.fullmatch(s):
        v = float(m.group(1))
        ops.append((True, 0, "flask_life_rec_inc", v))
        ops.append((True, 0, "flask_mana_rec_inc", v))
        return tuple(ops)
    if m := _PM_RE_159.fullmatch(s):
        ops.append((True, 0, "charm_charges_gained_inc", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_160.fullmatch(s):
        ops.append((True, 0, "charm_charges_used_red", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_161.fullmatch(s):
        ops.append((True, 0, "charm_charges_per_second", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_162.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2) == "increased" else -1.0)
        ops.append((True, 0, "inc_armour", v))
        ops.append((True, 0, "inc_evasion", v))
        ops.append((True, 0, "inc_es", v))
        return tuple(ops)
    if m := _PM_RE_163.fullmatch(s):
        scope = (m.group(2) or "").strip().lower()
        key = "spell_mana_cost_to_life_pct" if scope == "spell" else "mana_cost_to_life_pct"
        ops.append((True, 0, key, float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_164.fullmatch(s):
        scope = (m.group(2) or "").strip().lower()
        key = (
            "mana_cost_efficiency"
            if scope == "mana"
            else ("life_cost_efficiency" if scope == "life" else "cost_efficiency")
        )
        ops.append((True, 0, key, -float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_165.fullmatch(s):
        ops.append((True, 0, "inc_mana", -float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_166.fullmatch(s):
        ops.append((True, 0, "max_block_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_167.fullmatch(s):
        ops.append((True, 0, "block_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_168.fullmatch(s):
        ops.append((True, 0, "max_darkness", float(m.group(1))))
        return tuple(ops)
    if s == "Cannot be Ignited":
        ops.append((True, 1, "cannot_be_ignited", 1.0))
        return tuple(ops)
    if s == "Flammability cannot be inflicted on you":
        ops.append((True, 1, "flammability_immune", 1.0))
        return tuple(ops)
    if s == "Cannot be Light Stunned":
        ops.append((True, 1, "cannot_be_light_stunned", 1.0))
        return tuple(ops)
    if s == "Your speed is unaffected by Slows":
        ops.append((True, 1, "unaffected_by_slows", 1.0))
        return tuple(ops)
    if s == "Ignore all Movement Penalties from Armour":
        ops.append((True, 1, "ignore_armour_ms_pen", 1.0))
        return tuple(ops)
    if s == "Gain Accuracy Rating equal to your Intelligence":
        ops.append((True, 1, "acc_equal_to_int", 1.0))
        return tuple(ops)
    if s == "Share Charges with Allies in your Presence":
        ops.append((True, 1, "share_charges_allies", 1.0))
        return tuple(ops)
    if m := _PM_RE_169.fullmatch(s):
        ops.append((True, 0, "ev_as_extra_armour_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_170.fullmatch(s):
        ops.append((True, 0, "stun_threshold_flat", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_171.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2) == "increased" else -1.0)
        ops.append((True, 0, "stun_threshold_inc", v))
        return tuple(ops)
    if m := _PM_RE_172.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2) == "increased" else -1.0)
        ops.append((True, 0, "ele_ailment_threshold_inc", v))
        return tuple(ops)
    if m := _PM_RE_173.fullmatch(s):
        v = float(m.group(1))
        ops.append((True, 0, "stun_threshold_flat", v))
        ops.append((True, 0, "ailment_threshold_flat", v))
        return tuple(ops)
    if m := _PM_RE_174.fullmatch(s):
        ops.append((True, 0, "attr_req_inc_pct", -float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_175.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2) == "increased" else -1.0)
        ops.append((True, 0, "stun_buildup_inc", v))
        return tuple(ops)
    if m := _PM_RE_176.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2) == "increased" else -1.0)
        ops.append((True, 0, "flammability_mag_inc", v))
        return tuple(ops)
    if m := _PM_RE_177.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2) == "increased" else -1.0)
        ops.append((True, 0, "ignite_mag_inc", v))
        return tuple(ops)
    if m := _PM_RE_178.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2) == "increased" else -1.0)
        ops.append((True, 0, "shock_chance_inc", v))
        return tuple(ops)
    if m := _PM_RE_179.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2) == "increased" else -1.0)
        ops.append((True, 0, "shock_mag_inc", v))
        return tuple(ops)
    if m := _PM_RE_180.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2) == "increased" else -1.0)
        ops.append((True, 0, "chill_mag_inc", v))
        return tuple(ops)
    if m := _PM_RE_181.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2) == "increased" else -1.0)
        ops.append((True, 0, "freeze_buildup_inc", v))
        return tuple(ops)
    if m := _PM_RE_182.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2) == "increased" else -1.0)
        ops.append((True, 0, "immobilisation_buildup_inc", v))
        return tuple(ops)
    if m := _PM_RE_183.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2) == "increased" else -1.0)
        key = "damaging_ailment_mag_inc" if m.group(3) else "ailment_mag_inc"
        ops.append((True, 0, key, v))
        return tuple(ops)
    if m := _PM_RE_184.fullmatch(s):
        ops.append((True, 0, "reduced_bleed_dur_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_185.fullmatch(s):
        ops.append((True, 0, "reduced_poison_dur_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_186.fullmatch(s):
        v = float(m.group(1))
        ail = m.group(3).lower()
        kind_raw = (m.group(2) or m.group(4) or "duration").lower()
        if kind_raw == "duration":
            ops.append((True, 0, f"reduced_{ail}_dur_pct", v))
        else:
            ops.append((True, 0, f"reduced_{ail}_effect_pct", v))
        return tuple(ops)
    if m := _PM_RE_187.fullmatch(s):
        ops.append((True, 0, "reduced_ele_ailment_dur_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_188.fullmatch(s):
        ops.append((True, 0, "thorns_phys_min", float(m.group(1))))
        ops.append((True, 0, "thorns_phys_max", float(m.group(2))))
        return tuple(ops)
    if m := _PM_RE_189.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2) == "increased" else -1.0)
        ops.append((True, 0, "thorns_dmg_inc", v))
        return tuple(ops)
    if m := _PM_RE_190.fullmatch(s):
        key = "attack_life_on_hit" if m.group(2) else "life_on_hit"
        ops.append((True, 0, key, float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_191.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2) == "more" else -1.0)
        ops.append((True, 0, "more_spell_dmg_pct", v))
        return tuple(ops)
    if m := _PM_RE_192.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2) == "increased" else -1.0)
        ops.append((True, 0, "spell_crit_chance_inc", v))
        return tuple(ops)
    if m := _PM_RE_193.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2) == "increased" else -1.0)
        ops.append((True, 0, "spell_crit_dmg_bonus", v))
        return tuple(ops)
    if m := _PM_RE_194.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2) == "increased" else -1.0)
        ops.append((True, 0, "attack_crit_chance_inc", v))
        return tuple(ops)
    if m := _PM_RE_195.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2) == "increased" else -1.0)
        ops.append((True, 0, "attack_crit_dmg_bonus", v))
        return tuple(ops)
    if m := _PM_RE_196.fullmatch(s):
        ops.append((True, 0, "attack_base_crit_flat", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_197.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2) == "increased" else -1.0)
        ops.append((True, 0, "inc_bow_dmg", v))
        return tuple(ops)
    if m := _PM_RE_198.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2) == "increased" else -1.0)
        ops.append((True, 0, "proj_speed_inc", v))
        return tuple(ops)
    if m := _PM_RE_199.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2) == "increased" else -1.0)
        ops.append((True, 0, "proj_speed_inc", v))
        return tuple(ops)
    if m := _PM_RE_200.fullmatch(s):
        ops.append((True, 0, "armour_break_inc", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_201.fullmatch(s):
        ops.append((True, 0, "runic_ward_flat", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_202.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2) == "increased" else -1.0)
        ops.append((True, 0, "runic_ward_regen_rate_inc", v))
        return tuple(ops)
    if m := _PM_RE_203.fullmatch(s):
        ops.append((True, 0, "runic_ward_regen_flat", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_204.fullmatch(s):
        ops.append((True, 0, "life_as_extra_runic_ward_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_205.fullmatch(s):
        ops.append((True, 0, "reduced_crit_dmg_taken", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_206.fullmatch(s):
        ops.append((True, 0, "crit_chance_taken_red_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_207.fullmatch(s):
        ck = m.group(2).lower()
        ops.append((True, 0, f"extra_{ck}_charge_chance_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_208.fullmatch(s):
        ops.append((True, 0, "meta_energy_gain_inc", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_209.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2) == "increased" else -1.0)
        ops.append((True, 0, "curse_mag_inc", v))
        return tuple(ops)
    if m := _PM_RE_210.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2) == "increased" else -1.0)
        ops.append((True, 0, "withered_mag_inc", v))
        return tuple(ops)
    if m := _PM_RE_211.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2) == "increased" else -1.0)
        ops.append((True, 0, "exposure_effect_inc", v))
        return tuple(ops)
    if m := _PM_RE_212.fullmatch(s):
        ops.append((True, 0, "skill_ms_penalty_red_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_213.fullmatch(s):
        ops.append((False, 0, "melee_strike_range_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_214.fullmatch(s):
        tag = m.group(2).lower()
        ops.append((True, 0, f"{tag}_gem_lv", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_215.fullmatch(s):
        ops.append((True, 0, "glory_on_kill", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_216.fullmatch(s):
        ops.append((True, 0, "deflect_prevent_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_217.fullmatch(s):
        v = float(m.group(1))
        ops.append((True, 0, "extra_fire", v))
        ops.append((True, 0, "extra_cold", v))
        ops.append((True, 0, "extra_light", v))
        return tuple(ops)
    if m := _PM_RE_218.fullmatch(s):
        v = float(m.group(1)) / 3.0
        ops.append((True, 0, "extra_fire", v))
        ops.append((True, 0, "extra_cold", v))
        ops.append((True, 0, "extra_light", v))
        return tuple(ops)
    if m := _PM_RE_219.fullmatch(s):
        ops.append((True, 0, "life_on_block", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_220.fullmatch(s):
        ops.append((True, 0, "blocked_hit_dmg_taken_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_221.fullmatch(s):
        ops.append((True, 0, "blocked_dmg_recoup_mana_pct", float(m.group(1))))
        return tuple(ops)
    if _PM_RE_222.fullmatch(s):
        return tuple(ops)
    if m := _PM_RE_223.fullmatch(s):
        ops.append((True, 0, "gold_quantity_inc", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_224.fullmatch(s):
        ops.append((True, 0, "flat_phys_taken_from_attacks", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_225.fullmatch(s):
        ops.append((True, 0, "inc_skill_speed", -float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_226.fullmatch(s):
        key = "less_dmg_pct" if m.group(2) == "less" else "inc_generic_dmg"
        ops.append((True, 0, key, -float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_227.fullmatch(s):
        ops.append((True, 0, "ally_inc_dmg", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_228.fullmatch(s):
        dt_l = m.group(3).lower()
        dt = "light" if dt_l == "lightning" else ("chaos" if dt_l == "chaos" else dt_l[:4])
        ops.append((True, 0, f"ally_flat_{dt}_min", float(m.group(1))))
        ops.append((True, 0, f"ally_flat_{dt}_max", float(m.group(2))))
        return tuple(ops)
    if m := _PM_RE_229.fullmatch(s):
        ops.append((True, 0, "ally_life_regen_flat", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_230.fullmatch(s):
        ops.append((True, 0, "ally_all_ele_res", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_231.fullmatch(s):
        ops.append((True, 0, "exp_gain_inc", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_232.fullmatch(s):
        ops.append((True, 0, "str_req_inc_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_233.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2) == "increased" else -1.0)
        ops.append((True, 0, "stun_recovery_inc", v))
        return tuple(ops)
    if m := _PM_RE_234.fullmatch(s):
        ops.append((True, 0, "es_recharge_delay_faster_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_235.fullmatch(s):
        ops.append((True, 0, "spell_wither_chance_on_hit", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_236.fullmatch(s):
        ops.append((True, 0, "move_speed_per_frenzy", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_237.fullmatch(s):
        ops.append((True, 0, "armour_pct_per_rage", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_238.fullmatch(s):
        ops.append((True, 0, "stun_thresh_per_rage", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_239.fullmatch(s):
        ops.append((True, 0, "armour_to_chaos", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_240.fullmatch(s):
        ops.append((True, 0, "ev_to_chaos_dr", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_241.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2) == "increased" else -1.0)
        ops.append((True, 0, "minion_inc_dmg", v))
        return tuple(ops)
    if m := _PM_RE_242.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2) == "increased" else -1.0)
        ops.append((True, 0, "totem_inc_dmg", v))
        return tuple(ops)
    if m := _PM_RE_243.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2) == "increased" else -1.0)
        ops.append((True, 0, "presence_aoe_inc", v))
        return tuple(ops)
    if m := _PM_RE_244.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2) == "increased" else -1.0)
        ops.append((True, 0, "poison_chance_inc", v))
        return tuple(ops)
    if m := _PM_RE_245.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2) == "increased" else -1.0)
        ops.append((True, 0, "companion_inc_dmg", v))
        return tuple(ops)
    if m := _PM_RE_246.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2) == "increased" else -1.0)
        ops.append((True, 0, "warcry_speed_inc", v))
        return tuple(ops)
    if m := _PM_RE_247.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2) == "increased" else -1.0)
        ops.append((True, 0, "inc_aoe", v))
        return tuple(ops)
    if m := _PM_RE_248.fullmatch(s):
        ops.append((True, 0, "bow_extra_proj_chance_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_249.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2) == "increased" else -1.0)
        ops.append((True, 0, "bolt_speed_inc", v))
        return tuple(ops)
    if m := _PM_RE_250.fullmatch(s):
        ops.append((True, 0, "armour_break_flat", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_251.fullmatch(s):
        ops.append((True, 0, "bleed_faster_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_252.fullmatch(s):
        ops.append((True, 0, "maim_chance_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_253.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2) == "increased" else -1.0)
        key = "spell_crit_chance_inc" if m.group(3) else "inc_crit"
        ops.append((True, 0, key, v))
        return tuple(ops)
    if m := _PM_RE_254.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2) == "increased" else -1.0)
        kmap = {
            "fire": "inc_fire",
            "cold": "inc_cold",
            "lightning": "inc_light",
            "chaos": "inc_chaos",
            "physical": "inc_phys",
            "elemental": "inc_ele",
            "spell": "inc_spell",
            "attack": "inc_attack_dmg",
            "melee": "inc_melee_dmg",
        }
        ops.append((True, 0, kmap[m.group(3).lower()], v))
        return tuple(ops)
    if m := _PM_RE_256.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2).lower() == "increased" else -1.0)
        ops.append((True, 0, "mana_recovery_rate_inc", v))
        return tuple(ops)
    if m := _PM_RE_257.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2).lower() == "increased" else -1.0)
        ops.append((True, 0, "inc_mana_leeched", v))
        return tuple(ops)
    if m := _PM_RE_258.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2).lower() == "increased" else -1.0)
        ops.append((True, 0, "flask_charges_used_red", -v))
        return tuple(ops)
    if m := _PM_RE_259.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2).lower() == "increased" else -1.0)
        ops.append((True, 0, "socketed_rune_effect_pct", v))
        return tuple(ops)
    if _PM_RE_260.fullmatch(s):
        return tuple(ops)
    if m := _PM_RE_261.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2).lower() == "increased" else -1.0)
        ops.append((True, 0, "charm_duration_inc", v))
        return tuple(ops)
    if m := _PM_RE_262.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2).lower() == "increased" else -1.0)
        ops.append((True, 0, "flask_life_rec_rate_inc", v))
        return tuple(ops)
    if m := _PM_RE_263.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2).lower() == "increased" else -1.0)
        ops.append((True, 0, "flask_mana_rec_rate_inc", v))
        return tuple(ops)
    if m := _PM_RE_264.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2).lower() == "increased" else -1.0)
        ops.append((True, 0, "flask_amount_recovered_inc", v))
        return tuple(ops)
    if m := _PM_RE_265.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2).lower() == "increased" else -1.0)
        ops.append((True, 0, "flask_recovery_rate_inc", v))
        return tuple(ops)
    if m := _PM_RE_266.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2).lower() == "increased" else -1.0)
        ops.append((True, 0, "flask_charges_used_red", -v))
        return tuple(ops)
    if m := _PM_RE_267.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2).lower() == "increased" else -1.0)
        ops.append((True, 0, "flask_max_charges_inc", v))
        return tuple(ops)
    if m := _PM_RE_268.fullmatch(s):
        ops.append((True, 0, "flask_max_charges_flat", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_269.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2).lower() == "increased" else -1.0)
        ops.append((True, 0, "flask_charges_gained_inc", v))
        return tuple(ops)
    if m := _PM_RE_270.fullmatch(s):
        ops.append((True, 0, "flask_charge_on_crit_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_271.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2).lower() == "increased" else -1.0)
        ops.append((True, 0, "flask_duration_inc", v))
        return tuple(ops)
    if m := _PM_RE_272.fullmatch(s):
        ops.append((True, 0, "quality_bonus", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_273.fullmatch(s):
        ops.append((True, 0, "max_quality_bonus", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_274.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2).lower() == "increased" else -1.0)
        ops.append((True, 0, "inc_life_regen_rate", v))
        return tuple(ops)
    if m := _PM_RE_275.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2).lower() == "increased" else -1.0)
        ops.append((True, 0, "inc_ele_attack_dmg", v))
        return tuple(ops)
    if m := _PM_RE_276.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2).lower() == "increased" else -1.0)
        ops.append((True, 0, "proj_dmg_inc", v))
        return tuple(ops)
    if m := _PM_RE_277.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2).lower() == "increased" else -1.0)
        ops.append((True, 0, "crossbow_reload_speed_inc", v))
        return tuple(ops)
    if m := _PM_RE_278.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2).lower() == "increased" else -1.0)
        ops.append((True, 0, "inc_skill_speed", v))
        return tuple(ops)
    if m := _PM_RE_279.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2).lower() == "increased" else -1.0)
        ops.append((True, 0, "inc_as", v))
        return tuple(ops)
    if m := _PM_RE_280.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2).lower() == "increased" else -1.0)
        ops.append((True, 0, "chaos_res", v))
        return tuple(ops)
    if m := _PM_RE_281.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2).lower() == "increased" else -1.0)
        ops.append((True, 0, "inc_es", v))
        return tuple(ops)
    if m := _PM_RE_282.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2).lower() == "increased" else -1.0)
        ops.append((True, 0, "inc_life", v))
        return tuple(ops)
    if m := _PM_RE_283.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2).lower() == "increased" else -1.0)
        ops.append((True, 0, "inc_mana", v))
        return tuple(ops)
    if m := _PM_RE_284.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2).lower() == "increased" else -1.0)
        ops.append((False, 0, "ar_pct", v) if is_armour else (True, 0, "inc_armour", v))
        return tuple(ops)
    if m := _PM_RE_285.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2).lower() == "increased" else -1.0)
        ops.append((False, 0, "ev_pct", v) if is_armour else (True, 0, "inc_evasion", v))
        return tuple(ops)
    if m := _PM_RE_286.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2).lower() == "increased" else -1.0)
        ops.append((True, 0, "inc_block", v))
        return tuple(ops)
    if m := _PM_RE_287.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2).lower() == "increased" else -1.0)
        ops.append((True, 0, "acc_inc", v))
        return tuple(ops)
    if m := _PM_RE_288.fullmatch(s):
        ops.append((True, 0, "ally_inc_as", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_289.fullmatch(s):
        ops.append((True, 0, "ally_inc_cast_speed", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_290.fullmatch(s):
        ops.append((True, 0, "ally_inc_crit", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_291.fullmatch(s):
        ops.append((True, 0, "ally_inc_crit_dmg", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_292.fullmatch(s):
        ops.append((True, 0, "flask_charge_on_kill_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_293.fullmatch(s):
        ops.append((True, 0, "mana_on_hit", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_294.fullmatch(s):
        key = "attack_mana_on_hit" if m.group(2) else "mana_on_hit"
        ops.append((True, 0, key, float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_295.fullmatch(s):
        ops.append((True, 0, "recoup_es_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_296.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2).lower() == "increased" else -1.0)
        ops.append((False, 0, "ar_pct", v) if is_armour else (True, 0, "inc_armour", v))
        ops.append((False, 0, "ev_pct", v) if is_armour else (True, 0, "inc_evasion", v))
        return tuple(ops)
    if m := _PM_RE_297.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2).lower() == "increased" else -1.0)
        ops.append((False, 0, "ar_pct", v) if is_armour else (True, 0, "inc_armour", v))
        ops.append((False, 0, "es_pct", v) if is_armour else (True, 0, "inc_es", v))
        return tuple(ops)
    if m := _PM_RE_298.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2).lower() == "increased" else -1.0)
        ops.append((False, 0, "ev_pct", v) if is_armour else (True, 0, "inc_evasion", v))
        ops.append((False, 0, "es_pct", v) if is_armour else (True, 0, "inc_es", v))
        return tuple(ops)
    if m := _PM_RE_299.fullmatch(s):
        ops.append((True, 0, "mana_on_kill_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_300.fullmatch(s):
        val_m = float(m.group(1))
        ops.append((True, 0, "mana_leech_speed_pct", val_m if m.group(2).lower() == "faster" else -val_m))
        return tuple(ops)
    if m := _PM_RE_301.fullmatch(s):
        ops.append((True, 0, "attack_cost_efficiency", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_302.fullmatch(s):
        ops.append((True, 0, "mana_cost_eff", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_303.fullmatch(s):
        ops.append((True, 0, "flask_charges_gained_inc", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_304.fullmatch(s):
        key = "flask_life_rec_inc" if m.group(2).lower() == "life" else "flask_mana_rec_inc"
        ops.append((True, 0, key, float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_305.fullmatch(s):
        key = "flask_removes_life_as_mana_pct" if m.group(2).lower() == "life" else "flask_removes_mana_as_life_pct"
        ops.append((True, 0, key, float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_306.fullmatch(s):
        key = "flask_more_recovery_low_life_pct" if m.group(2).lower() == "life" else "flask_more_recovery_low_mana_pct"
        ops.append((True, 0, key, float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_307.fullmatch(s):
        ops.append((True, 0, "instant_flask_recovery_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_308.fullmatch(s):
        ops.append((True, 0, "flask_minion_recovery_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_309.fullmatch(s):
        key = "charm_life_on_use" if m.group(2).lower() == "life" else "charm_mana_on_use"
        ops.append((True, 0, key, float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_310.fullmatch(s):
        ops.append((True, 0, "charm_guard_on_use", float(m.group(1))))
        return tuple(ops)

    # --- Wave 21: Original Sin, dropped augments, & desecrated dual resistances ---
    if _PM_RE_311.fullmatch(s):
        ops.append((True, 1, "ele_to_chaos_100", 1.0))
        return tuple(ops)
    if m := _PM_RE_312.fullmatch(s):
        ops.append((True, 0, "inc_attack_dmg_vs_rare_unique", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_313.fullmatch(s):
        ops.append((True, 0, "ele_pen_all", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_314.fullmatch(s):
        ek = "light" if m.group(2).lower() == "lightning" else m.group(2).lower()
        ops.append((True, 0, f"{ek}_pen", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_315.fullmatch(s):
        ops.append((True, 0, "strike_gem_lv", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_316.fullmatch(s):
        ops.append((True, 0, "inc_skill_speed_per_corrupted", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_317.fullmatch(s):
        ops.append((True, 0, "inc_spirit_per_corrupted", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_318.fullmatch(s):
        ops.append((True, 0, "chaos_res_per_corrupted", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_319.fullmatch(s):
        ops.append((True, 0, "extra_random_ele_per_rune", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_320.fullmatch(s):
        ops.append((True, 0, "spirit_per_idol", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_321.fullmatch(s):
        ops.append((True, 0, "cursed_enemies_inc_dmg_taken", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_322.fullmatch(s):
        v = float(m.group(1))
        ek = "light" if m.group(2).lower() == "lightning" else m.group(2).lower()
        ops.append((True, 0, f"{ek}_res", v))
        ops.append((True, 0, "chaos_res", v))
        return tuple(ops)

    # --- PoE2 1.0.1 Pale Sovereign's Demand / Cultivated Adorned global parsers ---
    if m := _PM_RE_323.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2).lower() == "increased" else -1.0)
        ops.append((True, 0, "inc_phys", v))
        return tuple(ops)
    if not is_weapon and (m := _PM_RE_005.fullmatch(s)):
        ops.append((True, 0, "global_base_crit_flat", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_324.fullmatch(s):
        ops.append((True, 0, "spell_cost_efficiency", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_325.fullmatch(s):
        stat_l = m.group(2).lower()
        key = (
            "armour_body_armour"
            if stat_l == "armour"
            else ("evasion_body_armour" if "evasion" in stat_l else "es_body_armour")
        )
        ops.append((True, 0, key, float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_326.fullmatch(s):
        key = "flask_life_rec_inc" if m.group(2).lower() == "life" else "flask_mana_rec_inc"
        ops.append((True, 0, key, float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_327.fullmatch(s):
        key = "life_flask_charges_gained" if m.group(2).lower() == "life" else "mana_flask_charges_gained"
        ops.append((True, 0, key, float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_329.fullmatch(s):
        ek = "light" if m.group(1).lower() == "lightning" else m.group(1).lower()
        ops.append((True, 1, f"ignore_enemy_{ek}_res", 1.0))
        return tuple(ops)
    if m := _PM_RE_330.fullmatch(s):
        key = "phys_recoup_es_pct" if m.group(2).lower() == "physical" else "ele_recoup_es_pct"
        ops.append((True, 0, key, float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_331.fullmatch(s):
        ops.append((True, 0, "attack_aoe_inc", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_332.fullmatch(s):
        ops.append((True, 0, "spell_aoe_inc", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_333.fullmatch(s):
        kind = m.group(2).lower()
        ops.append((True, 0, f"{kind}_reservation_eff_inc", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_334.fullmatch(s):
        ops.append((True, 0, "minion_all_ele_res", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_335.fullmatch(s):
        ops.append((True, 0, "minion_inc_life", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_336.fullmatch(s):
        ops.append((True, 0, "minion_inc_ms", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_337.fullmatch(s):
        ops.append((True, 0, "minion_chaos_res", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_338.fullmatch(s):
        v = float(m.group(1))
        for rk in ("max_fire_res", "max_cold_res", "max_light_res", "max_chaos_res"):
            ops.append((True, 0, rk, v))
        return tuple(ops)
    if m := _PM_RE_339.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2).lower() == "increased" else -1.0)
        ops.append((True, 0, "inc_ele_res_pct", v))
        return tuple(ops)
    if m := _PM_RE_340.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2).lower() == "increased" else -1.0)
        ops.append((True, 0, "deflect_rating_inc", v))
        return tuple(ops)
    if m := _PM_RE_341.fullmatch(s):
        ops.append((True, 0, "deflection_dmg_prevented_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_342.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2).lower() == "increased" else -1.0)
        ops.append((True, 0, "stun_buildup_inc", v))
        return tuple(ops)
    if m := _PM_RE_343.fullmatch(s):
        key = "es_to_stun_threshold" if m.group(2).lower() == "stun" else "es_to_ailment_threshold"
        ops.append((True, 0, key, float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_344.fullmatch(s):
        ek = "light" if m.group(2).lower() == "lightning" else m.group(2).lower()
        ops.append((True, 0, f"inc_{ek}_skill_speed", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_345.fullmatch(s):
        ops.append((True, 0, "poison_chance_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_346.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2).lower() == "increased" else -1.0)
        kmap = {
            "poison": "poison_dur_inc",
            "bleeding": "bleed_dur_inc",
            "ignite": "ignite_dur_inc",
            "chill": "chill_dur_inc",
            "freeze": "freeze_dur_inc",
            "pin": "pin_dur_inc",
        }
        ops.append((True, 0, kmap[m.group(3).lower()], v))
        return tuple(ops)
    if m := _PM_RE_347.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2).lower() == "increased" else -1.0)
        kmap = {
            "poison": "poison_mag_inc",
            "ignite": "ignite_mag_inc",
            "bleeding": "inc_bleed_mag",
            "shock": "shock_mag_inc",
            "chill": "chill_mag_inc",
        }
        ops.append((True, 0, kmap[m.group(3).lower()], v))
        return tuple(ops)
    if m := _PM_RE_348.fullmatch(s):
        ops.append((True, 0, "ignite_faster_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_349.fullmatch(s):
        ops.append((True, 0, "damaging_ailment_faster_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_350.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2).lower() == "increased" else -1.0)
        ops.append((True, 0, "damaging_ailment_dur_inc", v))
        return tuple(ops)
    if m := _PM_RE_351.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2).lower() == "increased" else -1.0)
        ops.append((True, 0, "ailment_chance_inc", v))
        return tuple(ops)
    if m := _PM_RE_352.fullmatch(s):
        ops.append((True, 0, "reduced_ailment_dur_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_353.fullmatch(s):
        ops.append((True, 0, f"inc_{m.group(2).lower()}_dmg", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_354.fullmatch(s):
        ops.append((True, 0, "inc_spell_area_dmg", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_355.fullmatch(s):
        ops.append((True, 0, "melee_strike_range_m", float(m.group(1))))
        return tuple(ops)
    if _PM_RE_356.fullmatch(s):
        ops.append((True, 0, "extra_curse_limit", 1.0))
        return tuple(ops)
    if m := _PM_RE_357.fullmatch(s):
        ops.append((True, 0, "recover_life_on_kill", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_358.fullmatch(s):
        ops.append((True, 0, "aura_mag_inc", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_359.fullmatch(s):
        ops.append((True, 0, "curse_aoe_inc", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_360.fullmatch(s):
        ops.append((True, 0, "faster_curse_activation_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_361.fullmatch(s):
        ops.append((True, 0, "reduced_curse_effect_on_you_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_362.fullmatch(s):
        ops.append((True, 0, "curse_cast_speed_inc", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_363.fullmatch(s):
        ops.append((True, 0, "curse_mana_cost_eff_inc", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_364.fullmatch(s):
        lbl = re.sub(r"\s+", " ", m.group(2).strip().lower())
        kmap = {
            "blind effect": "blind_effect_inc",
            "decay inflicted": "decay_inc",
            "pin buildup": "pin_buildup_inc",
            "impale magnitude": "impale_mag_inc",
            "culling strike threshold": "culling_strike_threshold_inc",
        }
        ops.append((True, 0, kmap[lbl], float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_365.fullmatch(s):
        ops.append((True, 0, "max_impales", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_366.fullmatch(s):
        ops.append((True, 0, "max_poisons", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_367.fullmatch(s):
        ops.append((True, 0, "spell_proj_speed_inc", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_368.fullmatch(s):
        ops.append((True, 0, "minion_revive_speed_inc", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_369.fullmatch(s):
        ops.append((True, 0, "minion_pdr_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_370.fullmatch(s):
        ops.append((True, 0, "minion_life_regen_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_371.fullmatch(s):
        key = "companion_inc_ms" if "movement" in m.group(2).lower() else "companion_inc_life"
        ops.append((True, 0, key, float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_372.fullmatch(s):
        ops.append((True, 0, "companion_all_ele_res", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_373.fullmatch(s):
        ops.append((True, 0, "mark_effect_inc", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_374.fullmatch(s):
        ops.append((True, 0, "warcry_aoe_inc", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_375.fullmatch(s):
        ops.append((True, 0, "warcry_power_inc", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_376.fullmatch(s):
        ops.append((True, 0, "empowered_extra_phys_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_377.fullmatch(s):
        ops.append((True, 0, "reduced_slow_potency_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_378.fullmatch(s):
        ops.append((True, 0, "faster_debuff_expiry_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_379.fullmatch(s):
        ops.append((True, 0, "slower_buff_expiry_pct", float(m.group(1))))
        return tuple(ops)

    # --- PoE2 1.0.1 PR 4 unique equipment parsers ---
    if m := _PM_RE_382.fullmatch(s):
        is_add = m.group(1) == "+"
        key = "charm_slots_delta" if is_add else "charm_slots"
        ops.append((True, 0 if is_add else 1, key, float(m.group(2))))
        return tuple(ops)
    if m := _PM_RE_383.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2).lower() == "increased" else -1.0)
        is_rate = "recovery rate" in s.lower()
        key = (
            ("flask_life_rec_rate_inc" if m.group(3).lower() == "life" else "flask_mana_rec_rate_inc")
            if is_rate
            else ("flask_life_rec_inc" if m.group(3).lower() == "life" else "flask_mana_rec_inc")
        )
        ops.append((True, 0, key, v))
        return tuple(ops)
    if m := _PM_RE_384.fullmatch(s):
        ops.append((True, 0, "offering_buff_effect_inc", float(m.group(1))))
        return tuple(ops)
    if _PM_RE_385.fullmatch(s):
        ops.append((True, 1, "intimidate_on_hit_taken", 1.0))
        return tuple(ops)
    if m := _PM_RE_386.fullmatch(s):
        v = float(m.group(1))
        ops.append((True, 0, "inc_life_regen_rate", v))
        ops.append((True, 0, "mana_regen_pct", v))
        return tuple(ops)
    if m := _PM_RE_387.fullmatch(s):
        ops.append((True, 0, "recoup_speed_inc", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_388.fullmatch(s):
        ops.append((True, 0, "ailment_threshold_flat", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_389.fullmatch(s):
        ek = "light" if m.group(2).lower() == "lightning" else m.group(2).lower()
        ops.append((True, 0, f"max_{ek}_infusions", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_390.fullmatch(s):
        amap = {"strength": "str", "dexterity": "dex", "intelligence": "int"}
        ops.append((True, 0, f"{amap[m.group(2).lower()]}_req_flat", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_391.fullmatch(s):
        amap = {"dexterity": "dex", "intelligence": "int"}
        ops.append((True, 0, f"{amap[m.group(2).lower()]}_req_inc_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_392.fullmatch(s):
        dt = "light" if m.group(2).lower() == "lightning" else m.group(2).lower()[:4]
        if m.group(2).lower() == "chaos":
            dt = "chaos"
        ops.append((True, 0, f"more_spell_{dt}_dmg_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_393.fullmatch(s):
        ops.append((True, 0, "spell_total_cast_time_add_s", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_394.fullmatch(s):
        pool = m.group(2).lower()
        ops.append((True, 0, f"lose_{pool}_pct_on_kill", float(m.group(1))))
        return tuple(ops)
    if _PM_RE_395.fullmatch(s):
        ops.append((True, 1, "no_int_mana_bonus", 1.0))
        return tuple(ops)
    if m := _PM_RE_396.fullmatch(s):
        ops.append((True, 1, "es_recharge_delay_set", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_397.fullmatch(s):
        ops.append((True, 0, "self_bleed_on_hit_chance", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_398.fullmatch(s):
        ops.append((True, 0, "less_rage_effect_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_399.fullmatch(s):
        v = float(m.group(1))
        ops.append((True, 0, "more_global_ev_pct", v))
        ops.append((True, 0, "more_global_es_pct", v))
        return tuple(ops)
    if m := _PM_RE_400.fullmatch(s):
        ops.append((True, 0, "bleed_chance_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_401.fullmatch(s):
        ops.append((True, 0, "base_dmg_to_cold_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_402.fullmatch(s):
        ops.append((True, 0, "base_dmg_to_fire_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_403.fullmatch(s):
        dt = "light" if m.group(2).lower() == "lightning" else m.group(2).lower()[:4]
        if m.group(2).lower() == "chaos":
            dt = "chaos"
        ops.append((True, 0, f"attack_extra_{dt}", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_404.fullmatch(s):
        raw_v = float(m.group(1))
        mode = m.group(2).lower()
        target = m.group(3).lower()
        if target == "gained":
            ops.append((True, 0, "charm_charges_gained_inc", raw_v if mode == "increased" else -raw_v))
        else:
            ops.append((True, 0, "charm_charges_used_red", raw_v if mode == "reduced" else -raw_v))
        return tuple(ops)
    if m := _PM_RE_405.fullmatch(s):
        v = float(m.group(1)) * (1.0 if m.group(2).lower() == "increased" else -1.0)
        ops.append((True, 0, "mana_cost_inc", v))
        return tuple(ops)
    if s.lower() == "gain an additional charge when you gain a charge":
        ops.append((True, 0, "extra_frenzy_charge_chance_pct", 100.0))
        ops.append((True, 0, "extra_power_charge_chance_pct", 100.0))
        ops.append((True, 0, "extra_endurance_charge_chance_pct", 100.0))
        return tuple(ops)
    if m := _PM_RE_406.fullmatch(s):
        v = float(m.group(1)) / 3.0
        ops.append((True, 0, "extra_frenzy_charge_chance_pct", v))
        ops.append((True, 0, "extra_power_charge_chance_pct", v))
        ops.append((True, 0, "extra_endurance_charge_chance_pct", v))
        return tuple(ops)
    if m := _PM_RE_407.fullmatch(s):
        ops.append((True, 0, "charge_retain_chance_pct", float(m.group(1))))
        return tuple(ops)
    if m := _PM_RE_408.fullmatch(s):
        v = float(m.group(1))
        ops.append((True, 0, "charge_duration_inc", v if m.group(2).lower() == "increased" else -v))
        return tuple(ops)
    # Priority-1 natural weapon/quiver suffixes (Crossbows, Daggers, Maces, Quivers, Staves, Wands, Talismans)
    if m := re.fullmatch(r"Loads (an|\d+) additional bolts?", s):
        ops.append((True, 0, "extra_bolts", 1.0 if m.group(1) == "an" else float(m.group(1))))
        return tuple(ops)
    if m := re.fullmatch(r"Grenade Skills have \+(\d+) Cooldown Uses?", s):
        ops.append((True, 0, "grenade_cooldown_uses", float(m.group(1))))
        return tuple(ops)
    if m := re.fullmatch(r"\+(\d+) to Shade Limit", s):
        ops.append((True, 0, "shade_limit_add", float(m.group(1))))
        return tuple(ops)
    if m := re.fullmatch(
        r"Skills which create Fissures have a (\d+(?:\.\d+)?)% chance to create an additional Fissure", s
    ):
        ops.append((True, 0, "extra_fissure_chance_pct", float(m.group(1))))
        return tuple(ops)
    if s == "Warcries Empower an additional Attack":
        ops.append((True, 0, "warcry_extra_empowered", 1.0))
        return tuple(ops)
    if m := re.fullmatch(
        r"(\d+(?:\.\d+)?)% Surpassing chance for Slam Skills you use yourself to cause an Aftershock", s
    ):
        ops.append((True, 0, "slam_aftershock_chance_pct", float(m.group(1))))
        return tuple(ops)
    if m := re.fullmatch(r"\+(\d+(?:\.\d+)?)% Surpassing chance to Pierce a target", s):
        ops.append((True, 0, "pierce_chance_pct", float(m.group(1))))
        return tuple(ops)
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% chance for Spell Skills to fire (\d+) additional Projectiles?", s):
        ops.append((True, 0, "spell_extra_proj_chance_pct", float(m.group(1))))
        return tuple(ops)
    if m := re.fullmatch(r"\+(\d+) to maximum number of Elemental Infusions", s):
        ops.append((True, 0, "max_ele_infusions_add", float(m.group(1))))
        return tuple(ops)
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased bonuses gained from Shapeshifting forms", s):
        ops.append((True, 0, "shapeshift_bonus_inc_pct", float(m.group(1))))
        return tuple(ops)

    # Exact standalone metadata lines
    if s in ("Corrupted", "Mirrored", "Sanctified", "Unmodifiable"):
        return tuple(ops)

    # Anchored known non-combat / PoE2 metadata lines (avoid bare substrings swallowing combat lines)
    if (
        re.fullmatch(r"\+?\d+(?:\.\d+)? to Stun Threshold", s)
        or re.fullmatch(r"\d+(?:\.\d+)?% (?:increased|reduced) Light Radius", s)
        or re.fullmatch(r"Break \d+(?:\.\d+)?% increased Armour", s)
    ):
        return tuple(ops)

    # Known non-numeric / descriptive / charm / thorns lines
    if any(
        k in s
        for k in (
            "Charm Slot",
            "Charm Effect Duration",
            "Legacy of Mage",
            "Mage's Legacies",
            "Bleeding Duration",
            "Melee Strike Range",
            "Ignite Duration on you",
            "Fire Thorns damage",
            "You lose 5% of maximum Energy Shield",
            "Grants Skill:",
            "Chance to Deflect",
            "Surprise enemies",
            "Shades cannot be damaged",
            "Only Soul Cores can be Socketed",
            "Skills from Corrupted Gems have",
            "This item gains bonuses from Socketed Soul Cores",
            "Has 6 Augment Sockets",
            "Gain a random Charge on reaching Maximum Rage",
            "Power Charge Remnant instead",
            "count as on Full Mana",
            "bypasses Energy Shield",
            "Physical Thorns damage",
            "Lose 1% of maximum Life per second while you have a Soul",
            "less Life Regeneration Rate",
            "increased Life Regeneration rate per Soul",
            "Tailwind when you enter Stealth",
            "Shocks you when you reach maximum Power Charges",
            "chance to gain a Power Charge on Hit",
            "reduced Attribute Requirements",
            "increased Quantity of Gold",
            "Extra blood",
        )
    ):
        return tuple(ops)
    raise ValueError(f"Unrecognized affix line in strict item parser: {s!r}")


def parse_mod_line(
    line: str,
    is_weapon: bool,
    is_armour: bool,
    loc: dict[str, float],
    glob: dict[str, float],
) -> None:
    """Parse one rendered PoE2 1.0 affix/unique line cleanly into `loc` and `glob` without double-counting."""
    s = line.strip()
    if not s:
        return
    ops = _parse_mod_line_ops(s, bool(is_weapon), bool(is_armour))
    if not ops:
        return
    for is_glob, op, k, v in ops:
        target = glob if is_glob else loc
        if op == 0:
            target[k] = target.get(k, 0.0) + v
        elif op == 1:
            target[k] = v
        else:
            target[k] = max(target.get(k, 0.0), v)


# ===========================================================================
# 5. Item Finalizer & Rare / Unique Constructors
# ===========================================================================


def _apply_bonded_augments(
    aug_lines: Sequence[str],
    *,
    is_weapon: bool,
    is_armour: bool,
    eff_mult: float,
    glob: dict[str, float] | None = None,
    loc: dict[str, float] | None = None,
    unparsed_out: list[str] | None = None,
    glob_ops_out: list[tuple[int, str, float]] | None = None,
) -> bool:
    """Parse and apply bonded augment lines via one shared helper; record unparsed lines fail-closed."""
    has_local = False
    for bl in aug_lines:
        bs = bl.strip()
        if not bs:
            continue
        try:
            b_ops = _parse_mod_line_ops(bs, is_weapon, is_armour)
        except ValueError:
            if unparsed_out is not None:
                unparsed_out.append(bs)
            continue
        for is_glob, op, k, raw_v in b_ops:
            v = float(math.floor(raw_v * eff_mult + 1e-9)) if (op == 0 and eff_mult != 1.0) else float(raw_v)
            if glob_ops_out is not None and is_glob:
                glob_ops_out.append((op, k, v))
            elif is_glob and glob is not None:
                if op == 0:
                    glob[k] = glob.get(k, 0.0) + v
                elif op == 1:
                    glob[k] = float(raw_v)
                else:
                    glob[k] = max(glob.get(k, 0.0), float(raw_v))
            elif not is_glob:
                has_local = True
                if loc is not None:
                    if op == 0:
                        loc[k] = loc.get(k, 0.0) + v
                    elif op == 1:
                        loc[k] = float(raw_v)
                    else:
                        loc[k] = max(loc.get(k, 0.0), float(raw_v))
    return has_local


def finalize_item(
    item: LiteralItem,
    *,
    req_lv_override: int | None = None,
    enforce_ordinary_socket_cap: bool = False,
    can_use_bonded: bool = False,
    bases: Mapping[str, BaseItemDef] | None = None,
) -> LiteralItem:
    """Validate affix counts & ModFamily exclusivity, and compute exact local & global stats.

    When ``enforce_ordinary_socket_cap=True`` and the item is not corrupted, augments are capped at the ordinary
    Artificer's Orb socket limit (2 for 2H weapons/Body Armour; 1 for 1H weapons/Helm/Gloves/Boots) instead of the
    corrupted/Exceptional hard socket limit. Default ``False`` preserves all legacy callers.
    """
    base = (BASES if bases is None else bases)[item.base_name]
    is_weapon = base.item_class in WEAPON_CLASSES
    is_armour = base.item_class in ARMOUR_CLASSES

    if item.rarity in ("Rare", "Magic"):
        for a in item.affixes:
            validate_mod_table_for_base(a.table, base)
        p_cnt = sum(1 for a in item.affixes if a.gen == "P")
        s_cnt = sum(1 for a in item.affixes if a.gen == "S")
        if item.rarity == "Magic":
            max_p, max_s = 1, 1
        else:
            max_p = 2 if base.item_class == "Jewels" else 3
            max_s = 2 if base.item_class == "Jewels" else 3
        if p_cnt > max_p or s_cnt > max_s:
            raise ValueError(f"{item.name} ({base.base_name}): illegal affix counts {p_cnt}P/{s_cnt}S")
        if item.rarity == "Rare" and base.item_class == "Jewels" and len(item.affixes) > 3:
            raise ValueError(f"Publishability rule: rare jewel {item.name} must have <= 3 mods")
        seen_fams: set[str] = set()
        seen_sigs: set[tuple[str, str]] = set()
        for a in item.affixes:
            fams = canonicalize_mod_families(a.families)
            for f in fams:
                if f in seen_fams:
                    raise ValueError(f"{item.name}: duplicate ModFamily {f!r}")
                seen_fams.add(f)
            sig = normalize_mod_stat_signature(a.text or "")
            if sig and len(sig) >= 8:
                sig_k = (str(a.gen or "").strip().upper(), sig)
                if sig_k in seen_sigs:
                    raise ValueError(f"{item.name}: duplicate normalized affix mod {sig!r} ({sig_k[0]})")
                seen_sigs.add(sig_k)
        item.ilvl = max([base.req_lv] + [a.level for a in item.affixes])

    item.req_lv = int(req_lv_override) if req_lv_override is not None else int(base.req_lv)
    item.req_str = int(base.req_str)
    item.req_dex = int(base.req_dex)
    item.req_int = int(base.req_int)

    loc: dict[str, float] = {}
    imp_eff = item.implicit_effects_override if item.implicit_effects_override is not None else base.implicit_effects
    glob: dict[str, float] = {k: float(v) for k, v in imp_eff.items()}

    eff_corrupted = bool(item.corrupted or item.is_corrupted)
    for ln in item.all_explicit_lines():
        parse_mod_line(ln, is_weapon, is_armour, loc, glob)
    if eff_corrupted:
        for ln in item.corrupted_implicit_lines:
            parse_mod_line(ln, is_weapon, is_armour, loc, glob)

    if glob.get("no_attr_requirements", 0.0) > 0.0:
        item.req_str = 0
        item.req_dex = 0
        item.req_int = 0
    else:
        if glob.get("str_req_flat", 0.0) != 0.0:
            item.req_str = max(0, item.req_str + round(glob["str_req_flat"]))
        if glob.get("dex_req_flat", 0.0) != 0.0:
            item.req_dex = max(0, item.req_dex + round(glob["dex_req_flat"]))
        if glob.get("int_req_flat", 0.0) != 0.0:
            item.req_int = max(0, item.req_int + round(glob["int_req_flat"]))
        if glob.get("attr_req_inc_pct", 0.0) != 0.0:
            req_mult = max(0.0, 1.0 + glob["attr_req_inc_pct"] / 100.0)
            item.req_str = math.floor(item.req_str * req_mult + 1e-9)
            item.req_dex = math.floor(item.req_dex * req_mult + 1e-9)
            item.req_int = math.floor(item.req_int * req_mult + 1e-9)
        if glob.get("str_req_inc_pct", 0.0) != 0.0:
            str_mult = max(0.0, 1.0 + glob["str_req_inc_pct"] / 100.0)
            item.req_str = math.floor(item.req_str * str_mult + 1e-9)
        if glob.get("dex_req_inc_pct", 0.0) != 0.0:
            dex_mult = max(0.0, 1.0 + glob["dex_req_inc_pct"] / 100.0)
            item.req_dex = math.floor(item.req_dex * dex_mult + 1e-9)
        if glob.get("int_req_inc_pct", 0.0) != 0.0:
            int_mult = max(0.0, 1.0 + glob["int_req_inc_pct"] / 100.0)
            item.req_int = math.floor(item.req_int * int_mult + 1e-9)

    only_soul_cores = glob.get("only_soul_cores", 0.0) > 0.0
    max_sock_override = max(
        int(glob.get("augment_socket_override", 0.0) or 0.0),
        int(item.computed_global.get("augment_socket_override", 0.0) or 0.0),
        int(item.computed_global.get("socket_count", 0.0) or 0.0),
    )
    if max_sock_override <= 0:
        low_nm = item.name.lower()
        if "atziri's splendour" in low_nm or "atziri's splendor" in low_nm:
            max_sock_override = 6
        elif "morior invictus" in low_nm:
            max_sock_override = max(
                4,
                int(item.computed_global.get("morior_socket_count", 0.0) or 0.0),
            )
        elif "darkness enthroned" in low_nm:
            max_sock_override = 2
    sock_caps = val.get_augment_socket_caps(
        base.item_class,
        item.slot,
        explicit_socket_override=max_sock_override if max_sock_override > 0 else None,
        base_name=base.base_name,
        is_bejewelled=(
            float(glob.get("bejewelled", 0.0) or 0.0) > 0.0
            or val.is_bejewelled_base(base.base_name, base.implicit_lines)
        ),
    )
    if sock_caps is not None:
        ordinary_sock_cap, _, hard_sock_cap = sock_caps
        if len(item.augments) > hard_sock_cap:
            raise ValueError(
                f"{item.name} ({base.item_class}): has {len(item.augments)} augments, exceeding socket cap {hard_sock_cap}"
            )
        if enforce_ordinary_socket_cap and not eff_corrupted and len(item.augments) > ordinary_sock_cap:
            raise ValueError(
                f"{item.name} ({base.item_class}): has {len(item.augments)} augments, exceeding ordinary socket cap "
                f"{ordinary_sock_cap} (uncorrupted item)"
            )
    additional_slot_types = parse_additional_augment_slot_types(item.all_explicit_lines())
    eff_can_use_bonded = bool(can_use_bonded or glob.get("socketed_idols_use_bonded_modifiers", 0.0) > 0.0)
    item.bonded_applied = bool(eff_can_use_bonded and item.augments)

    # Two-pass order-independent augment resolution: resolve all augments and sum augment-effect
    # modifiers before scaling any individual augment (excludes an augment's own self-bonus).
    resolved_augs: list[tuple[str, AugmentDef]] = []
    aug_eff_totals: dict[str, float] = {k: float(glob.get(k, 0.0) or 0.0) for k in _AUG_EFF_KEYS}
    for aug_key in item.augments:
        if rp.is_unobtainable_augment_1_0(aug_key):
            raise ValueError(f"{item.name}: augment {aug_key!r} is unobtainable in PoE2 1.0+")
        validate_augment_slot_compatibility(
            aug_key,
            base.item_class,
            additional_slot_types=additional_slot_types,
            base_item=base,
            item_name=item.name,
        )
        aug = _resolve_augment(aug_key)
        assert aug is not None  # already validated above
        if rp.is_unobtainable_augment_1_0(aug.name):
            raise ValueError(f"{item.name}: augment {aug.name!r} is unobtainable in PoE2 1.0+")
        if (
            only_soul_cores
            and aug.aug_type != "SoulCore"
            and (aug.aug_type or ("soul core" not in aug.name.lower() and "soul core" not in aug_key.lower()))
        ):
            raise ValueError(f"{item.name}: Only Soul Cores can be Socketed in this item (got {aug_key!r})")
        if item.rarity == "Unique" and not aug.can_socket_in_unique:
            raise ValueError(f"{item.name}: augment {aug.name!r} cannot be socketed in Unique items")
        for ek in _AUG_EFF_KEYS:
            if ek in aug.effects:
                aug_eff_totals[ek] += float(aug.effects[ek])
        resolved_augs.append((aug_key, aug))

    for aug_key, aug in resolved_augs:
        eff_glob = {ek: aug_eff_totals[ek] - float(aug.effects.get(ek, 0.0) or 0.0) for ek in _AUG_EFF_KEYS}
        eff_mult, _ = compute_augment_effect_mult(aug_key, aug.name, eff_glob, aug_type=aug.aug_type)
        for k, raw_v in aug.effects.items():
            v = float(math.floor(raw_v * eff_mult + 1e-9)) if eff_mult != 1.0 else float(raw_v)
            if k in (
                "local_phys_pct",
                "local_ele_pct",
                "local_fire_pct",
                "local_cold_pct",
                "local_light_pct",
                "local_ar_pct",
                "local_ev_pct",
                "local_es_pct",
                "local_aps_pct",
                "local_crit_flat",
                "local_crit_pct",
                "local_ar_flat",
                "local_ev_flat",
                "local_es_flat",
            ) or (k.startswith("local_") and k.endswith(("_min", "_max"))):
                lk = k[len("local_") :]
                loc[lk] = loc.get(lk, 0.0) + v
            else:
                glob[k] = glob.get(k, 0.0) + v
        if eff_can_use_bonded and aug.bonded_lines:
            _apply_bonded_augments(
                aug.bonded_lines,
                is_weapon=is_weapon,
                is_armour=is_armour,
                eff_mult=eff_mult,
                glob=glob,
                loc=loc,
            )

    n_sock = len(item.augments)
    if n_sock > 0:
        _per_socket_targets: dict[str, tuple[str, ...]] = {
            "item_rarity_per_socket": ("item_rarity",),
            "all_attrs_per_socket": ("str", "dex", "int"),
            "all_ele_res_per_socket": ("fire_res", "cold_res", "light_res"),
            "life_per_socket": ("flat_life",),
            "mana_per_socket": ("flat_mana",),
            "chaos_res_per_socket": ("chaos_res",),
            "global_def_pct_per_socket": ("inc_armour", "inc_evasion", "inc_es"),
            "life_regen_per_socket": ("life_regen_flat",),
            "reduced_crit_taken_per_socket": ("reduced_crit_dmg_taken",),
            "spirit_per_socket": ("spirit",),
            "stun_thresh_per_socket": ("stun_threshold_flat",),
        }
        for k in list(glob.keys()):
            if not k.endswith("_per_socket"):
                continue
            per_v = glob[k]
            if per_v == 0.0:
                continue
            targets = _per_socket_targets.get(k, (k[: -len("_per_socket")],))
            for tk in targets:
                glob[tk] = glob.get(tk, 0.0) + per_v * n_sock

    if isinstance(item.quality, bool) or not isinstance(item.quality, int):
        raise TypeError(f"item.quality must be int, not {type(item.quality).__name__}")
    _q_cls = str(base.item_class)
    if _q_cls in ("Charms", "Charm") or item.slot.startswith("Charm"):
        if item.quality != 0:
            raise ValueError(f"Charm quality must be 0, got {item.quality}")
    elif _q_cls in ("Flask", "Flasks", "Life Flasks", "Mana Flasks", "Utility Flasks") or item.slot.startswith(
        ("LifeFlask", "ManaFlask", "Flask")
    ):
        if item.quality < 0 or item.quality > 20:
            raise ValueError(f"Flask quality must be in [0, 20], got {item.quality}")
    else:
        _max_q_allowed = round(30.0 + max(0.0, float(glob.get("max_quality_bonus", 0.0) or 0.0)))
        if item.quality < 0 or item.quality > _max_q_allowed:
            raise ValueError(f"item.quality must be in [0, {_max_q_allowed}], got {item.quality}")
    eff_quality = float(item.quality) + float(glob.get("quality_bonus", 0.0) or 0.0)
    max_q_cap = 20.0 + float(glob.get("max_quality_bonus", 0.0) or 0.0)
    if glob.get("quality_bonus", 0.0) > 0.0 or glob.get("max_quality_bonus", 0.0) > 0.0:
        eff_quality = min(eff_quality, max(float(item.quality), max_q_cap))
    q_mult = 1.0 + eff_quality / 100.0
    comp_loc: dict[str, float] = {}
    if is_weapon:
        # Priority-1 PoB2 `Item.lua:2760-2785` + `ModParser.lua:3666`:
        # - Weapon Quality (`q_mult`) applies strictly to Physical base weapon damage (NOT innate Fire/Cold/Light/Chaos).
        # - Local weapon `% increased Elemental Damage` (`ele_pct` + per-elem) scales innate Fire/Cold/Light (NOT Phys/Chaos).
        # - Guard base cold/fire split so bases that already bake the split into cold_max/fire_max (e.g. Crone Knife)
        #   are never double-converted.
        base_cold_frac = (
            max(0.0, min(1.0, glob.get("base_dmg_to_cold_pct", 0.0) / 100.0)) if base.cold_max <= 0.0 else 0.0
        )
        base_fire_frac = (
            max(0.0, min(1.0 - base_cold_frac, glob.get("base_dmg_to_fire_pct", 0.0) / 100.0))
            if base.fire_max <= 0.0
            else 0.0
        )
        eff_base_pmin = base.phys_min * (1.0 - base_cold_frac - base_fire_frac)
        eff_base_pmax = base.phys_max * (1.0 - base_cold_frac - base_fire_frac)
        eff_base_cmin = base.cold_min + base.phys_min * base_cold_frac
        eff_base_cmax = base.cold_max + base.phys_max * base_cold_frac
        eff_base_fmin = base.fire_min + base.phys_min * base_fire_frac
        eff_base_fmax = base.fire_max + base.phys_max * base_fire_frac
        if glob.get("no_phys_dmg", 0.0) > 0.0:
            pmin, pmax = 0.0, 0.0
        else:
            pmin = (eff_base_pmin + loc.get("phys_min", 0.0)) * (1.0 + loc.get("phys_pct", 0.0) / 100.0) * q_mult
            pmax = (eff_base_pmax + loc.get("phys_max", 0.0)) * (1.0 + loc.get("phys_pct", 0.0) / 100.0) * q_mult
        ele_pct = loc.get("ele_pct", 0.0)
        c_mult = max(0.0, 1.0 + (ele_pct + loc.get("cold_pct", 0.0)) / 100.0)
        f_mult = max(0.0, 1.0 + (ele_pct + loc.get("fire_pct", 0.0)) / 100.0)
        l_mult = max(0.0, 1.0 + (ele_pct + loc.get("light_pct", 0.0)) / 100.0)

        def _pob_round_ep(val: float) -> float:
            return float(math.floor(val + 0.5)) if val > 0.0 else 0.0

        cmin = _pob_round_ep((eff_base_cmin + loc.get("cold_min", 0.0)) * c_mult)
        cmax = _pob_round_ep((eff_base_cmax + loc.get("cold_max", 0.0)) * c_mult)
        fmin = _pob_round_ep((eff_base_fmin + loc.get("fire_min", 0.0)) * f_mult)
        fmax = _pob_round_ep((eff_base_fmax + loc.get("fire_max", 0.0)) * f_mult)
        lmin = _pob_round_ep((base.lightning_min + loc.get("light_min", 0.0)) * l_mult)
        lmax = _pob_round_ep((base.lightning_max + loc.get("light_max", 0.0)) * l_mult)
        chmin = _pob_round_ep(base.chaos_min + loc.get("chaos_min", 0.0))
        chmax = _pob_round_ep(base.chaos_max + loc.get("chaos_max", 0.0))
        aps = base.base_aps * (1.0 + loc.get("aps_pct", 0.0) / 100.0)
        crit = (base.base_crit + loc.get("crit_flat", 0.0)) * (1.0 + loc.get("crit_pct", 0.0) / 100.0)
        pdps = 0.5 * (pmin + pmax) * aps
        edps = 0.5 * (cmin + cmax + fmin + fmax + lmin + lmax) * aps
        cdps = 0.5 * (chmin + chmax) * aps
        comp_loc.update(
            {
                "phys_min": round(pmin, 1),
                "phys_max": round(pmax, 1),
                "cold_min": cmin,
                "cold_max": cmax,
                "fire_min": fmin,
                "fire_max": fmax,
                "light_min": lmin,
                "light_max": lmax,
                "chaos_min": chmin,
                "chaos_max": chmax,
                "aps": round(aps, 3),
                "crit_chance": round(crit, 2),
                "pdps": round(pdps, 1),
                "edps": round(edps, 1),
                "cdps": round(cdps, 1),
                "total_dps": round(pdps + edps + cdps, 1),
            }
        )
    if is_armour:
        ar = (base.base_armour + loc.get("ar_flat", 0.0)) * (1.0 + loc.get("ar_pct", 0.0) / 100.0) * q_mult
        ev = (base.base_evasion + loc.get("ev_flat", 0.0)) * (1.0 + loc.get("ev_pct", 0.0) / 100.0) * q_mult
        es = (base.base_es + loc.get("es_flat", 0.0)) * (1.0 + loc.get("es_pct", 0.0) / 100.0) * q_mult
        blk = base.base_block
        if base.item_class in SHIELD_CLASSES and glob.get("inc_block", 0.0) != 0.0:
            # Priority-1 `Redblade_Banner.txt:103`: `% increased Block chance` on Shields/Bucklers is LOCAL (`local block chance +%`).
            loc_blk_pct = float(glob.pop("inc_block", 0.0))
            blk = float(math.floor(base.base_block * max(0.0, 1.0 + loc_blk_pct / 100.0) + 0.5))
        comp_loc.update(
            {
                "armour": round(ar, 1),
                "evasion": round(ev, 1),
                "es": round(es, 1),
                "block": blk,
                "ms_pen": base.base_ms_pen,
            }
        )
    if base.item_class == "Mana Flasks" and glob.get("laviangas_spirits", 0.0) > 0.0:
        # Verbatim `Laviangas_Spirits.txt`: Gargantuan Mana Flask = 185 base Mana over 2.0s; 20% quality = 1.20x.
        red_pct = glob.get("flask_reduced_amount_pct", 75.0)
        base_mps = 185.0 * (1.0 - red_pct / 100.0) * q_mult / 2.0
        comp_loc["laviangas_base_mps"] = round(base_mps, 4)
        glob["laviangas_base_mps"] = round(base_mps, 4)

    item.computed_local = comp_loc
    item.computed_global = glob
    return item


def build_rare(
    slot: str,
    name: str,
    base_name: str,
    table: str,
    affix_specs: Sequence[tuple[str, Sequence[float]]],
    augments: Sequence[str] = (),
    *,
    quality: int = 20,
    anoint_node: str | None = None,
    anoint_name: str | None = None,
    tier: str | None = None,
    mods_dir: Path = _P.MODS_DIR,
) -> LiteralItem:
    """Construct and validate a rare item from PoE2DB `mods_json` (enforcing base-class compatibility & `roll_policy`)."""
    base = BASES[base_name]
    validate_mod_table_for_base(table, base)
    tbl_data = load_mod_table(table, mods_dir)
    affs = []
    ranges_and_vals: list[tuple[str, list[tuple[float, float]], tuple[float, ...]]] = []
    for mname, vals in affix_specs:
        raw_html = str((tbl_data.get(mname) or {}).get("str", ""))
        eff_vals = rp.clamp_rare_affix_values(raw_html, vals, tier) if tier is not None else vals
        aff = make_affix(table, mname, eff_vals, mods_dir=mods_dir)
        affs.append(aff)
        ranges_and_vals.append((mname, rp.parse_rare_mod_ranges(raw_html), tuple(aff.values)))
    if tier is not None:
        exp_lines = [ln for a in affs for ln in a.text.split("\n") if ln.strip()]
        errs = rp.validate_rare_item_policy(
            tier,
            slot=slot,
            item_name=name,
            explicit_lines=exp_lines,
            affix_tiers=[a.affix_tier for a in affs],
            affix_mod_count=len(affs),
            affix_ranges_and_values=ranges_and_vals,
            base_name=base_name,
        )
        if errs:
            raise ValueError("; ".join(errs))
    return finalize_item(
        LiteralItem(
            slot=slot,
            rarity="Rare",
            name=name,
            base_name=base_name,
            ilvl=0,
            quality=quality,
            affixes=affs,
            unique_lines=[],
            augments=list(augments),
            anoint_node=anoint_node,
            anoint_name=anoint_name,
        )
    )


def build_unique(
    slot: str,
    name: str,
    base_name: str,
    ilvl: int,
    unique_lines: Sequence[str],
    augments: Sequence[str] = (),
    *,
    quality: int = 20,
    req_lv: int | None = None,
    anoint_node: str | None = None,
    anoint_name: str | None = None,
    implicit_lines_override: tuple[str, ...] | None = None,
    implicit_effects_override: dict[str, float] | None = None,
    notes: str = "",
) -> LiteralItem:
    """Construct and finalize a Unique item with optional exact `req_lv` and implicit overrides."""
    return finalize_item(
        LiteralItem(
            slot=slot,
            rarity="Unique",
            name=name,
            base_name=base_name,
            ilvl=ilvl,
            quality=quality,
            affixes=[],
            unique_lines=list(unique_lines),
            augments=list(augments),
            anoint_node=anoint_node,
            anoint_name=anoint_name,
            implicit_lines_override=implicit_lines_override,
            implicit_effects_override=implicit_effects_override,
            notes=notes,
        ),
        req_lv_override=req_lv,
    )


# ===========================================================================
# 6. Priority-1 PoE2DB-Verified Shared Unique Builders (with roll_policy)
# ===========================================================================


def _assert_no_policy_errors(errors: Sequence[str]) -> None:
    if errors:
        raise ValueError("; ".join(errors))


def make_hinekoras_sight(
    tier: str = "late",
    *,
    acc: int | None = None,
    ev: int | None = None,
    all_attr: int | None = None,
    anoint_node: str | None = None,
    anoint_name: str | None = None,
    slot: str = "Amulet1",
) -> LiteralItem:
    """PoE2 1.0.0 `Hinekora's Sight` (`data/poe2db_1.0/Hinekoras_Sight.txt:52-77`).

    * Base: `Stellar Amulet`, **Requires Level 24** (`Req. level 31 (Effective: 24)`; `Future-Past` removed in 1.0.0).
    * Implicit: `+(5-7) to all Attributes`.
    * Explicits: `+(500-1000)` Accuracy & Evasion (Chase capped `<= 900` per `roll_policy`), `Cannot be Blinded`,
      **`Inevitable Attack Critical Hits`**.
    """
    t = tier.strip().lower()
    for _fld_nm, _fld_v in (("acc", acc), ("ev", ev), ("all_attr", all_attr)):
        if _fld_v is not None and (isinstance(_fld_v, bool) or not isinstance(_fld_v, int)):
            raise TypeError(f"Hinekora's Sight {_fld_nm} must be int, not {type(_fld_v).__name__}")
    default_acc_ev = {"early": 750, "mid": 780, "late": 850, "chase": 900}[t]
    default_attr = {"early": 6, "mid": 6, "late": 6, "chase": 6}[t]
    acc_v = int(default_acc_ev if acc is None else acc)
    ev_v = int(default_acc_ev if ev is None else ev)
    attr_v = int(default_attr if all_attr is None else all_attr)

    _assert_no_policy_errors(
        rp.validate_named_unique(
            "Hinekora's Sight",
            {"all_attributes": attr_v, "accuracy": acc_v, "evasion": ev_v},
            t,
        )
    )
    return build_unique(
        slot=slot,
        name="Hinekora's Sight",
        base_name="Stellar Amulet",
        ilvl=max(24, {"early": 75, "mid": 80, "late": 80, "chase": 82}[t]),
        req_lv=24,
        unique_lines=[
            f"+{acc_v} to Accuracy Rating",
            f"+{ev_v} to Evasion Rating",
            "Cannot be Blinded",
            "Inevitable Attack Critical Hits",
        ],
        quality=0,
        anoint_node=anoint_node,
        anoint_name=anoint_name,
        implicit_lines_override=(f"+{attr_v} to all Attributes",),
        implicit_effects_override={"str": float(attr_v), "dex": float(attr_v), "int": float(attr_v)},
        notes="PoE2 1.0.0 rework (Hinekoras_Sight.txt:52-77): Req Lv 24, Inevitable Attack Critical Hits, Cannot be Blinded.",
    )


def make_cloak_of_flame(
    tier: str = "late",
    *,
    es: int | None = None,
    fire_res: int | None = None,
    reduced_ignite: int | None = None,
    augments: Sequence[str] = ("Greater Body Rune", "Greater Body Rune"),
    quality: int = 20,
    slot: str = "BodyArmour1",
) -> LiteralItem:
    """PoE2 1.0 `Cloak of Flame` (`data/poe2db_1.0/Cloak_of_Flame.txt:40-84,318-320`).

    Chase cap strictly enforces `<= 46` ES / `<= 46%` Fire Res / `<= 46%` reduced Ignite (`0.80` on `[30, 50]`).
    """
    t = tier.strip().lower()
    for _fld_nm, _fld_v in (
        ("es", es),
        ("fire_res", fire_res),
        ("reduced_ignite", reduced_ignite),
    ):
        if _fld_v is not None and (isinstance(_fld_v, bool) or not isinstance(_fld_v, int)):
            raise TypeError(f"Cloak of Flame {_fld_nm} must be int, not {type(_fld_v).__name__}")
    if isinstance(quality, bool) or not isinstance(quality, int):
        raise TypeError(f"Cloak of Flame quality must be int, not {type(quality).__name__}")
    if quality < 0 or quality > 20:
        raise ValueError(f"Cloak of Flame quality must be in [0, 20], got {quality}")
    default_roll = {"early": 40, "mid": 42, "late": 44, "chase": 46}[t]
    es_v = int(default_roll if es is None else es)
    fr_v = int(default_roll if fire_res is None else fire_res)
    ig_v = int((40 if t != "chase" else 44) if reduced_ignite is None else reduced_ignite)

    _assert_no_policy_errors(
        rp.validate_named_unique(
            "Cloak of Flame",
            {"energy_shield": es_v, "fire_res": fr_v, "reduced_ignite_duration": ig_v},
            t,
        )
    )
    return build_unique(
        slot=slot,
        name="Cloak of Flame",
        base_name="Silk Robe",
        ilvl=22,
        req_lv=22,
        unique_lines=[
            f"+{es_v} to maximum Energy Shield",
            f"+{fr_v}% to Fire Resistance",
            f"{ig_v}% reduced Ignite Duration on you",
            "50% of Physical Damage taken as Fire Damage",
            "25 to 35 Fire Thorns damage",
        ],
        augments=list(augments),
        quality=quality,
        notes="PoE2 1.0 Cloak of Flame (Cloak_of_Flame.txt:40-84): 50% Physical Damage taken as Fire Damage.",
    )


def make_soul_tether(
    tier: str = "late",
    *,
    es: int | None = None,
    intelligence: int | None = None,
    charm_dur: int | None = None,
    charm_slots: int = 2,
    slot: str = "Belt1",
) -> LiteralItem:
    """PoE2 1.0 `Soul Tether` (`data/poe2db_1.0/Soul_Tether.txt:40-76`)."""
    t = tier.strip().lower()
    for _fld_nm, _fld_v in (
        ("es", es),
        ("intelligence", intelligence),
        ("charm_dur", charm_dur),
    ):
        if _fld_v is not None and (isinstance(_fld_v, bool) or not isinstance(_fld_v, int)):
            raise TypeError(f"Soul Tether {_fld_nm} must be int, not {type(_fld_v).__name__}")
    if isinstance(charm_slots, bool) or not isinstance(charm_slots, int):
        raise TypeError(f"Soul Tether charm_slots must be int, not {type(charm_slots).__name__}")
    es_v = int({"early": 50, "mid": 52, "late": 54, "chase": 56}[t] if es is None else es)
    int_v = int({"early": 25, "mid": 26, "late": 27, "chase": 28}[t] if intelligence is None else intelligence)
    cd_v = int({"early": 17, "mid": 18, "late": 18, "chase": 19}[t] if charm_dur is None else charm_dur)
    cs_v = int(charm_slots)

    _assert_no_policy_errors(
        rp.validate_unique_rolls(
            "Soul Tether",
            [
                rp.UniqueRoll("energy_shield", es_v, 40.0, 60.0),
                rp.UniqueRoll("intelligence", int_v, 20.0, 30.0),
                rp.UniqueRoll("charm_effect_duration", cd_v, 15.0, 20.0),
                rp.UniqueRoll("charm_slots", cs_v, 1.0, 3.0),
            ],
            t,
        )
    )
    cs_lbl = "Charm Slot" if cs_v == 1 else "Charm Slots"
    return build_unique(
        slot=slot,
        name="Soul Tether",
        base_name="Long Belt",
        ilvl=20,
        req_lv=20,
        unique_lines=[
            f"Has {cs_v} {cs_lbl}",
            f"{cd_v}% increased Charm Effect Duration",
            f"+{es_v} to maximum Energy Shield",
            f"+{int_v} to Intelligence",
            "You lose 5% of maximum Energy Shield per second",
            "Excess Life Recovery from Leech is applied to Energy Shield",
        ],
        quality=0,
        implicit_lines_override=(f"Has {cs_v} {cs_lbl}", f"{cd_v}% increased Charm Effect Duration"),
        implicit_effects_override={"charm_slots": float(cs_v)},
        notes="PoE2 1.0 Soul Tether (Soul_Tether.txt:40-76): Excess Life Recovery from Leech applied to ES.",
    )


def make_mageblood(
    tier: str = "chase",
    *,
    duplicate_effect: int = 40,
    charm_slots: int = 2,
    preset: Literal["crit_res", "speed_res", "crit_speed", "ev_es"] = "crit_res",
    legacies: Sequence[str] | None = None,
    justified: Iterable[str] = (),
    slot: str = "Belt1",
) -> LiteralItem:
    """PoE2 1.0 `Mageblood` (`data/poe2db_1.0/Mageblood.txt:62-95,539-628`).

    Enforces `roll_policy` caps (`duplicate_effect <= 40%`, `charm_slots <= 2` unless explicitly justified).
    Computes exact scaled legacy lines from the 4 equipped Mage's Legacies (`1 + n_dups * dup_effect / 100`).
    """
    t = tier.strip().lower()
    if isinstance(duplicate_effect, bool) or not isinstance(duplicate_effect, (int, float)):
        raise TypeError(f"Mageblood duplicate_effect must be int or float, not {type(duplicate_effect).__name__}")
    if isinstance(charm_slots, bool) or not isinstance(charm_slots, int):
        raise TypeError(f"Mageblood charm_slots must be int, not {type(charm_slots).__name__}")
    _assert_no_policy_errors(
        rp.validate_named_unique(
            "Mageblood",
            {"duplicate_effect": duplicate_effect, "charm_slots": charm_slots},
            t,
            justified=justified,
        )
    )
    preset_map: dict[str, tuple[str, str, str, str]] = {
        "crit_res": ("Diamond", "Diamond", "Quicksilver", "Bismuth"),
        "speed_res": ("Silver", "Silver", "Quicksilver", "Bismuth"),
        "crit_speed": ("Diamond", "Diamond", "Quicksilver", "Silver"),
        "ev_es": ("Silver", "Silver", "Quicksilver", "Bismuth"),
    }
    chosen = tuple(legacies) if legacies is not None else preset_map[preset]
    if len(chosen) != 4:
        raise ValueError(f"Mageblood must have exactly 4 Mage's Legacies, got {len(chosen)}")
    for leg in chosen:
        if leg not in MAGEBLOOD_LEGACY_BASE:
            raise KeyError(f"Unknown Mage's Legacy {leg!r}; expected one of {sorted(MAGEBLOOD_LEGACY_BASE)}")

    # Duplicate count = 4 - len(unique_legacies); each distinct legacy applies once at (1 + dup_count * dup_eff / 100)
    unique_legs = list(dict.fromkeys(chosen))
    dup_count = len(chosen) - len(unique_legs)
    eff_mult = 1.0 + dup_count * (float(duplicate_effect) / 100.0)

    leg_lines: list[str] = []
    for leg in unique_legs:
        tmpl, base_effs = MAGEBLOOD_LEGACY_BASE[leg]
        first_val = next(iter(base_effs.values()))
        scaled = math.floor(first_val * eff_mult + 1e-9)
        leg_lines.append(f"Mageblood Legacy ({leg}): {tmpl.format(v=scaled)}")
        if leg == "Sulphur":
            # Verbatim `Mageblood.txt:615-620`: Sulphur also creates Consecrated Ground within 2.5m while stationary.
            leg_lines.append(
                "Mageblood Legacy (Sulphur Ground): Makes the area within 2.5 metres of you Consecrated Ground while you're stationary"
            )
        # Ruby/Sapphire/Topaz also grant +5% max res (scaled!)
        for mk in ("max_fire_res", "max_cold_res", "max_light_res"):
            if mk in base_effs:
                el = {"max_fire_res": "Fire", "max_cold_res": "Cold", "max_light_res": "Lightning"}[mk]
                sc_max = math.floor(base_effs[mk] * eff_mult + 1e-9)
                leg_lines.append(f"Mageblood Legacy ({leg} MaxRes): +{sc_max}% to Maximum {el} Resistance")

    mb_cs_lbl = "Charm Slot" if charm_slots == 1 else "Charm Slots"
    return build_unique(
        slot=slot,
        name="Mageblood",
        base_name="Utility Belt",
        ilvl=75,
        req_lv=55,
        unique_lines=[
            f"Has {charm_slots} {mb_cs_lbl}",
            f"All Mage's Legacies have {duplicate_effect}% increased effect per duplicate Mage's Legacy you have",
            *leg_lines,
        ],
        quality=0,
        implicit_lines_override=(f"Has {charm_slots} {mb_cs_lbl}", "20% of Flask Recovery applied Instantly"),
        implicit_effects_override={"charm_slots": float(charm_slots), "instant_flask_recovery_pct": 20.0},
        notes=f"PoE2 1.0 Mageblood ({', '.join(chosen)}; {dup_count} duplicate(s) -> {eff_mult:.2f}x effect).",
    )


def make_kalandras_touch(
    opposite_ring: LiteralItem | None = None,
    *,
    slot: Literal["Ring1", "Ring2"] = "Ring2",
) -> LiteralItem:
    """PoE2 1.0 `Kalandra's Touch` (`data/poe2db_1.0/Kalandras_Touch.txt:37-43,90-91`).

    If `opposite_ring` is supplied, its global stats are mirrored cleanly (otherwise mirrored dynamically inside
    `aggregate_loadout`). Cannot reflect another `Kalandra's Touch`.
    """
    it = build_unique(
        slot=slot,
        name="Kalandra's Touch",
        base_name="Ring",
        ilvl=80,
        req_lv=1,
        unique_lines=["Reflects opposite Ring"],
        quality=0,
        notes="PoE2 1.0 Kalandra's Touch (Kalandras_Touch.txt:37-43): Reflects opposite Ring.",
    )
    if opposite_ring is not None:
        if opposite_ring.name == "Kalandra's Touch":
            raise ValueError("Kalandra's Touch cannot reflect another Kalandra's Touch")
        for k, v in opposite_ring.computed_global.items():
            if k != "kalandras_touch" and not str(k).startswith("_"):
                if isinstance(v, bool) or not isinstance(v, (int, float)):
                    continue
                fv = float(v)
                if not math.isfinite(fv):
                    continue
                it.computed_global[k] = it.computed_global.get(k, 0.0) + fv
        it.computed_global["_kalandra_mirrored"] = 1.0
    return it


def make_laviangas_spirits(
    tier: str = "late",
    *,
    reduced_amount_pct: float = 75.0,
    quality: int = 20,
    slot: str = "ManaFlask1",
) -> LiteralItem:
    """PoE2 1.0 `Lavianga's Spirits` (`data/poe2db_1.0/Laviangas_Spirits.txt:40-63,80-114`).

    * Base: `Gargantuan Mana Flask` (`Req Lv 49`, 185 base Mana over 2.0s).
    * Roll: `(70-80)% reduced Amount Recovered` (`higher_is_better=False`; default `75%` median -> `27.75/s` at 20Q).
    * Always active (`This Flask cannot be Used but applies its Effect constantly`).
    """
    t = tier.strip().lower()
    if isinstance(reduced_amount_pct, bool) or not isinstance(reduced_amount_pct, (int, float)):
        raise TypeError(
            f"Lavianga's Spirits reduced_amount_pct must be int or float, not {type(reduced_amount_pct).__name__}"
        )
    if isinstance(quality, bool) or not isinstance(quality, int):
        raise TypeError(f"Lavianga's Spirits quality must be int, not {type(quality).__name__}")
    if quality < 0 or quality > 20:
        raise ValueError(f"Lavianga's Spirits quality must be in [0, 20], got {quality}")
    try:
        red_pct_f = float(reduced_amount_pct)
    except OverflowError as exc:
        raise ValueError(f"Lavianga's Spirits reduced_amount_pct overflow: {reduced_amount_pct!r}") from exc
    if not math.isfinite(red_pct_f):
        raise ValueError(f"Lavianga's Spirits reduced_amount_pct must be finite, got {reduced_amount_pct!r}")
    _assert_no_policy_errors(
        rp.validate_unique_rolls(
            "Lavianga's Spirits",
            [rp.UniqueRoll("reduced_amount_recovered", red_pct_f, 70.0, 80.0, higher_is_better=False)],
            t,
        )
    )
    val_str = str(int(red_pct_f)) if red_pct_f.is_integer() else f"{red_pct_f:.1f}"
    return build_unique(
        slot=slot,
        name="Lavianga's Spirits",
        base_name="Gargantuan Mana Flask",
        ilvl=62,
        req_lv=49,
        unique_lines=[
            "This Flask cannot be Used but applies its Effect constantly",
            f"{val_str}% reduced Amount Recovered",
        ],
        quality=quality,
        notes=f"PoE2 1.0 Lavianga's Spirits (Laviangas_Spirits.txt:40-63): {val_str}% reduced -> {185.0 * (1.0 - red_pct_f / 100.0) * (1.0 + quality / 100.0) / 2.0:.2f} base Mana/s.",
    )


# ===========================================================================
# 7. Campaign Karui Lesson + Tattoo Helper (Rakiata vs Kaom, Zero Boons)
# ===========================================================================


def resolve_campaign_gear_ledger(
    *,
    karui_lesson: Literal["rakiata", "kaom"] = "rakiata",
    venom_draught: Literal["stone", "veil", "clarity"] = "stone",
    clan_relic: Literal["kabala", "sun"] = "kabala",
    goddess_of_justice: Literal["life_flask", "mana_flask"] = "life_flask",
    tattoos: tuple[Literal["fire_res", "str"], Literal["cold_res", "int"], Literal["light_res", "dex"]] = (
        "fire_res",
        "cold_res",
        "light_res",
    ),
    boons: mech.ExpeditionBoons = mech.DEFAULT_ENDGAME_BOONS,
) -> mech.CampaignRewards:
    """Resolve full PoE2 1.0 Acts 1-6 campaign ledger (Rakiata 3-part vs Kaom + 3 Res Tattoos = -45% net Ele Res)."""
    choices = mech.CampaignChoices(
        clan_relic=clan_relic,
        venom_draught=venom_draught,
        karui_lesson=karui_lesson,
        tattoo_ngamahu=tattoos[0],
        tattoo_tasalio=tattoos[1],
        tattoo_tawhoa=tattoos[2],
        goddess_of_justice=goddess_of_justice,
    )
    return mech.resolve_campaign_rewards(choices=choices, boons=boons)


# ===========================================================================
# 8. Unified Gear Loadout Aggregator
# ===========================================================================


@dataclass(frozen=True)
class LoadoutAggregation:
    """Complete aggregated weapon, defence, attribute, resist, Spirit, and flag summary for a loadout."""

    weapon_set: int
    is_dual_wield: bool
    weapon_bases: tuple[str, ...]
    # Active weapon local averages (all 5 PoE2 damage types)
    weapon_phys_min: float
    weapon_phys_max: float
    weapon_cold_min: float
    weapon_cold_max: float
    weapon_fire_min: float
    weapon_fire_max: float
    weapon_light_min: float
    weapon_light_max: float
    weapon_chaos_min: float
    weapon_chaos_max: float
    weapon_aps: float
    weapon_crit: float
    weapon_pdps: float
    weapon_edps: float
    weapon_cdps: float
    weapon_total_dps: float
    # Global flat attack damage across all 5 damage types
    glob_phys: tuple[float, float]
    glob_cold: tuple[float, float]
    glob_fire: tuple[float, float]
    glob_light: tuple[float, float]
    glob_chaos: tuple[float, float]
    # Local armour totals
    gear_local_armour: float
    gear_local_evasion: float
    gear_local_es: float
    body_local_armour: float
    body_local_evasion: float
    body_local_es: float
    helm_local_es: float
    shield_block: float
    gear_ms_pen: float
    # Equipment requirements
    req_lv: int
    req_str: int
    req_dex: int
    req_int: int
    # Spirit audit
    equipment_spirit: float
    stripped_equipment_spirit: float
    # Key mechanical flags
    cannot_be_blinded: bool
    inevitable_attack_crits: bool
    phys_taken_as_fire_pct: float
    soul_tether: bool
    blood_magic: bool
    blood_price_pct: float
    crit_ignores_ele_res: bool
    laviangas_spirits_base_mps: float
    # Full merged global stat dict
    global_stats: dict[str, float]


_MAX_MERGE_KEYS: frozenset[str] = frozenset(
    {
        "blood_magic",
        "cannot_be_blinded",
        "inevitable_attack_crits",
        "soul_tether",
        "kalandras_touch",
        "laviangas_spirits",
        "crit_ignores_ele_res",
        "infinite_shades",
        "fidelio_curtain_call",
        "chernobog_extra_fire_per_block",
        "has_flamewalker",
        "blood_price_pct",
        "boss_life_reserved_pct",
        "ryslatha_more_max_phys",
        "ryslatha_less_min_phys",
        "laviangas_base_mps",
    }
)


def aggregate_loadout(
    items: Sequence[LiteralItem],
    *,
    weapon_set: Literal[1, 2, 3] = 1,
    lead_me_through_grace: bool = False,
    giants_blood: bool = False,
    weapon_attr_red_pct: float = 0.0,
    enforce_limited_augments: bool = True,
    bases: Mapping[str, BaseItemDef] | None = None,
    can_use_bonded: bool = False,
) -> LoadoutAggregation:
    """Aggregate weapon DPS (all 5 types), global flat damage, local/global defences, attributes, resists, Spirit, and flags.

    * `lead_me_through_grace=True` enforces `CannotGainSpiritFromEquipment` (`CalcSetup.lua:1522-1530`): flat Spirit
      from EVERY item slot (equipment AND jewel items!) is stripped from `global_stats["spirit"]` and recorded in
      `stripped_equipment_spirit`.
    * Automatically resolves `Kalandra's Touch` reflection if it was constructed without `opposite_ring`.
    * Enforces PoE2 1.0 `Limited to: 1` augments via `core.validators.validate_limited_augments` when enabled.
    * Optional `bases` overrides `BASES` lookup without mutating the global registry.
    """
    base_map = BASES if bases is None else bases
    for it in items:
        base = base_map.get(it.base_name)
        if it.augments:
            add_slots = (
                parse_additional_augment_slot_types(it.all_explicit_lines()) if base is not None else frozenset()
            )
            only_sc = it.computed_global.get("only_soul_cores", 0.0) > 0.0
            for aug_key in it.augments:
                if rp.is_unobtainable_augment_1_0(aug_key):
                    raise ValueError(f"{it.name}: augment {aug_key!r} is unobtainable in PoE2 1.0+")
                aug_def = _resolve_augment(aug_key)
                if aug_def is not None:
                    if rp.is_unobtainable_augment_1_0(aug_def.name):
                        raise ValueError(f"{it.name}: augment {aug_def.name!r} is unobtainable in PoE2 1.0+")
                    if base is not None:
                        validate_augment_slot_compatibility(
                            aug_key,
                            base.item_class,
                            additional_slot_types=add_slots,
                            base_item=base,
                            item_name=it.name,
                        )
                        if (
                            only_sc
                            and aug_def.aug_type != "SoulCore"
                            and (
                                aug_def.aug_type
                                or ("soul core" not in aug_def.name.lower() and "soul core" not in aug_key.lower())
                            )
                        ):
                            raise ValueError(
                                f"{it.name}: Only Soul Cores can be Socketed in this item (got {aug_key!r})"
                            )
                        if it.rarity == "Unique" and not aug_def.can_socket_in_unique:
                            raise ValueError(f"{it.name}: augment {aug_def.name!r} cannot be socketed in Unique items")
    if enforce_limited_augments:
        aug_inputs = []
        for it in items:
            base = base_map.get(it.base_name)
            wsets: frozenset[int]
            if it.slot in ("Weapon1", "Offhand1"):
                wsets = frozenset({1})
            elif it.slot in ("Weapon2", "Offhand2"):
                wsets = frozenset({2})
            elif it.slot in ("Weapon3", "Offhand3"):
                wsets = frozenset({3})
            else:
                wsets = frozenset({1, 2, 3})
            sock_ov = max(
                int(it.computed_global.get("augment_socket_override", 0.0) or 0.0),
                int(it.computed_global.get("socket_count", 0.0) or 0.0),
            )
            if sock_ov <= 0:
                low_nm = it.name.lower()
                if "atziri's splendour" in low_nm or "atziri's splendor" in low_nm:
                    sock_ov = 6
                elif "morior invictus" in low_nm:
                    sock_ov = max(4, int(it.computed_global.get("morior_socket_count", 0.0) or 0.0))
                elif "darkness enthroned" in low_nm:
                    sock_ov = 2
            aug_names: list[str] = []
            if it.augments:
                for aug_key in it.augments:
                    aug_def = _resolve_augment(aug_key)
                    aug_names.append(aug_def.name if aug_def is not None else aug_key)
            aug_inputs.append(
                val.ItemAugmentSpec(
                    slot=it.slot,
                    augments=tuple(aug_names),
                    item_class=base.item_class if base is not None else "",
                    max_sockets=sock_ov if sock_ov > 0 else None,
                    allow_socket_override=sock_ov > 0,
                    weapon_sets=wsets,
                )
            )
        aug_errs = val.validate_limited_augments(aug_inputs, weapon_sets=(weapon_set,))
        if aug_errs:
            raise ValueError("; ".join(aug_errs))

    # Select active weapon slots for the requested weapon_set (fall back cleanly to WS1 if only WS1 is present)
    all_ws_slots = {"Weapon1", "Offhand1", "Weapon2", "Offhand2", "Weapon3", "Offhand3"}
    mh_pref, oh_pref = f"Weapon{weapon_set}", f"Offhand{weapon_set}"
    by_slot = {it.slot: it for it in items}
    if mh_pref in by_slot or oh_pref in by_slot:
        active_ws_slots = {mh_pref, oh_pref}
        mh = by_slot.get(mh_pref)
        oh = by_slot.get(oh_pref)
    else:
        active_ws_slots = {"Weapon1", "Offhand1"}
        mh = by_slot.get("Weapon1")
        oh = by_slot.get("Offhand1")
    inactive_slots = all_ws_slots - active_ws_slots

    active_items = [it for it in items if it.slot not in inactive_slots]
    is_dw = bool(
        mh is not None
        and oh is not None
        and base_map[mh.base_name].item_class in _MARTIAL_WEAPON_CLASSES
        and base_map[oh.base_name].item_class in _MARTIAL_WEAPON_CLASSES
    )

    # Active weapon local averages (5 damage types)
    active_weapons = [w for w in (mh, oh) if w is not None and base_map[w.base_name].item_class in WEAPON_CLASSES]
    weapon_locals_by_slot: dict[str, dict[str, float]] = {w.slot: w.computed_local for w in active_weapons}
    n_w = max(1, len(active_weapons))

    def _wavg(k: str, default: float = 0.0) -> float:
        if not active_weapons:
            return default
        return sum(weapon_locals_by_slot[w.slot].get(k, 0.0) for w in active_weapons) / n_w

    # Aggregate armour, requirements & global stats (resolving Kalandra's Touch dynamically if not pre-populated)
    tot_ar = tot_ev = tot_es = tot_ms_pen = 0.0
    body_ar = body_ev = body_es = helm_es = shield_blk = 0.0
    req_lv = req_str = req_dex = req_int = 0
    glob: dict[str, float] = {}
    stripped_spirit = 0.0

    ring_by_slot = {it.slot: it for it in active_items if it.slot in ("Ring1", "Ring2")}
    martial_classes = WEAPON_CLASSES - {"Wands", "Staves", "Sceptres", "Talismans"}

    for it in active_items:
        base = base_map[it.base_name]
        s_req, d_req, i_req = it.req_str, it.req_dex, it.req_int
        if base.item_class in martial_classes:
            mult = 3.0 if giants_blood else 1.0
            scale = max(0.0, 1.0 - weapon_attr_red_pct / 100.0)
            s_req = math.floor(s_req * mult * scale)
            d_req = math.floor(d_req * mult * scale)
            i_req = math.floor(i_req * mult * scale)
        req_lv = max(req_lv, int(it.req_lv))
        req_str = max(req_str, int(s_req))
        req_dex = max(req_dex, int(d_req))
        req_int = max(req_int, int(i_req))

        # Effective item global stats (mirror opposite ring for Kalandra's Touch if unpopulated)
        it_glob = it.computed_global
        if it_glob.get("kalandras_touch", 0.0) > 0.0 and not (it_glob.get("_kalandra_mirrored", 0.0) > 0.0):
            eff_glob = dict(it_glob)
            opp_slot = "Ring1" if it.slot == "Ring2" else "Ring2"
            opp = ring_by_slot.get(opp_slot)
            if opp is not None and opp.name != "Kalandra's Touch":
                for ok, ov in opp.computed_global.items():
                    if ok != "kalandras_touch" and not ok.startswith("_"):
                        if isinstance(ov, bool) or not isinstance(ov, (int, float)):
                            continue
                        fov = float(ov)
                        if not math.isfinite(fov):
                            continue
                        eff_glob[ok] = eff_glob.get(ok, 0.0) + fov
        else:
            eff_glob = it_glob

        item_has_bonded_flag = it_glob.get("socketed_idols_use_bonded_modifiers", 0.0) > 0.0
        eff_local = it.computed_local
        b_glob_ops_to_apply: list[tuple[int, str, float]] = []
        if (can_use_bonded or item_has_bonded_flag) and it.augments and not it.bonded_applied:
            is_w_it = base.item_class in WEAPON_CLASSES
            is_a_it = base.item_class in ARMOUR_CLASSES
            if any(ek in it_glob for ek in _AUG_EFF_KEYS):
                it_ref = finalize_item(copy.copy(it), req_lv_override=it.req_lv, can_use_bonded=True, bases=base_map)
                eff_local = it_ref.computed_local
                eff_glob = it_ref.computed_global
                if it.slot in weapon_locals_by_slot:
                    weapon_locals_by_slot[it.slot] = eff_local
            else:
                has_local_bonded = False
                for aug_key in it.augments:
                    aug_def = _resolve_augment(aug_key)
                    if aug_def is None or not aug_def.bonded_lines:
                        continue
                    eff_aug_glob = {
                        ek: float(it_glob.get(ek, 0.0) or 0.0) - float(aug_def.effects.get(ek, 0.0) or 0.0)
                        for ek in _AUG_EFF_KEYS
                    }
                    eff_mult, _ = compute_augment_effect_mult(
                        aug_key, aug_def.name, eff_aug_glob, aug_type=aug_def.aug_type
                    )
                    if _apply_bonded_augments(
                        aug_def.bonded_lines,
                        is_weapon=is_w_it,
                        is_armour=is_a_it,
                        eff_mult=eff_mult,
                        glob_ops_out=b_glob_ops_to_apply,
                    ):
                        has_local_bonded = True
                if has_local_bonded:
                    it_ref = finalize_item(
                        copy.copy(it), req_lv_override=it.req_lv, can_use_bonded=True, bases=base_map
                    )
                    eff_local = it_ref.computed_local
                    if it.slot in weapon_locals_by_slot:
                        weapon_locals_by_slot[it.slot] = eff_local

        if base.item_class in ARMOUR_CLASSES:
            ar = eff_local.get("armour", 0.0)
            ev = eff_local.get("evasion", 0.0)
            es = eff_local.get("es", 0.0)
            tot_ar += ar
            tot_ev += ev
            tot_es += es
            tot_ms_pen += eff_local.get("ms_pen", 0.0)
            if it.slot == "BodyArmour1":
                body_ar, body_ev, body_es = ar, ev, es
            elif it.slot == "Helm1":
                helm_es = es
            elif base.item_class in SHIELD_CLASSES:
                shield_blk = eff_local.get("block", 0.0)

        item_mom_val = eff_glob.get("mom_pct", 0.0)
        item_has_mom = (
            isinstance(item_mom_val, (int, float))
            and not isinstance(item_mom_val, bool)
            and math.isfinite(float(item_mom_val))
            and float(item_mom_val) != 0.0
        ) or any(
            bk == "mom_pct"
            and isinstance(bv, (int, float))
            and not isinstance(bv, bool)
            and math.isfinite(float(bv))
            and float(bv) != 0.0
            for _op, bk, bv in b_glob_ops_to_apply
        )
        for k, v in eff_glob.items():
            if k == "dmg_taken_from_mana_before_life_pct" and item_has_mom:
                # Per-item dedupe for legacy single-item dicts that dual-emit both keys.
                continue
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                continue
            fv = float(v)
            if not math.isfinite(fv):
                continue
            if k == "spirit" and lead_me_through_grace:
                # `CalcSetup.lua:1522-1530`: CannotGainSpiritFromEquipment strips flat Spirit from ALL item slots
                # (including jewel items!); passive-area Spirit is handled outside item_model in compute_spirit_ledger.
                stripped_spirit += fv
                continue
            if k in _MAX_MERGE_KEYS:
                glob[k] = max(glob.get(k, 0.0), fv)
            else:
                glob[k] = glob.get(k, 0.0) + fv

        for op, bk, bv in b_glob_ops_to_apply:
            if bk == "dmg_taken_from_mana_before_life_pct" and item_has_mom:
                continue
            if isinstance(bv, bool) or not isinstance(bv, (int, float)):
                continue
            fbv = float(bv)
            if not math.isfinite(fbv):
                continue
            if bk == "spirit" and lead_me_through_grace:
                stripped_spirit += fbv
                continue
            if op == 1:
                glob[bk] = fbv
            elif op == 2 or bk in _MAX_MERGE_KEYS:
                glob[bk] = max(glob.get(bk, 0.0), fbv)
            else:
                glob[bk] = glob.get(bk, 0.0) + fbv

    return LoadoutAggregation(
        weapon_set=weapon_set,
        is_dual_wield=is_dw,
        weapon_bases=tuple(w.base_name for w in active_weapons),
        weapon_phys_min=round(_wavg("phys_min"), 1),
        weapon_phys_max=round(_wavg("phys_max"), 1),
        weapon_cold_min=round(_wavg("cold_min"), 1),
        weapon_cold_max=round(_wavg("cold_max"), 1),
        weapon_fire_min=round(_wavg("fire_min"), 1),
        weapon_fire_max=round(_wavg("fire_max"), 1),
        weapon_light_min=round(_wavg("light_min"), 1),
        weapon_light_max=round(_wavg("light_max"), 1),
        weapon_chaos_min=round(_wavg("chaos_min"), 1),
        weapon_chaos_max=round(_wavg("chaos_max"), 1),
        weapon_aps=round(_wavg("aps", 1.0), 3),
        weapon_crit=round(_wavg("crit_chance", 5.0), 2),
        weapon_pdps=round(_wavg("pdps"), 1),
        weapon_edps=round(_wavg("edps"), 1),
        weapon_cdps=round(_wavg("cdps"), 1),
        weapon_total_dps=round(_wavg("total_dps"), 1),
        glob_phys=(
            glob.get("glob_phys_min", 0.0) + glob.get("flat_phys_min", 0.0) + glob.get("flat_phys", 0.0),
            glob.get("glob_phys_max", 0.0) + glob.get("flat_phys_max", 0.0) + glob.get("flat_phys", 0.0),
        ),
        glob_cold=(
            glob.get("glob_cold_min", 0.0) + glob.get("flat_cold_min", 0.0) + glob.get("flat_cold", 0.0),
            glob.get("glob_cold_max", 0.0) + glob.get("flat_cold_max", 0.0) + glob.get("flat_cold", 0.0),
        ),
        glob_fire=(
            glob.get("glob_fire_min", 0.0) + glob.get("flat_fire_min", 0.0) + glob.get("flat_fire", 0.0),
            glob.get("glob_fire_max", 0.0) + glob.get("flat_fire_max", 0.0) + glob.get("flat_fire", 0.0),
        ),
        glob_light=(
            glob.get("glob_light_min", 0.0) + glob.get("flat_light_min", 0.0) + glob.get("flat_light", 0.0),
            glob.get("glob_light_max", 0.0) + glob.get("flat_light_max", 0.0) + glob.get("flat_light", 0.0),
        ),
        glob_chaos=(
            glob.get("glob_chaos_min", 0.0) + glob.get("flat_chaos_min", 0.0) + glob.get("flat_chaos", 0.0),
            glob.get("glob_chaos_max", 0.0) + glob.get("flat_chaos_max", 0.0) + glob.get("flat_chaos", 0.0),
        ),
        gear_local_armour=round(tot_ar, 1),
        gear_local_evasion=round(tot_ev, 1),
        gear_local_es=round(tot_es, 1),
        body_local_armour=round(body_ar, 1),
        body_local_evasion=round(body_ev, 1),
        body_local_es=round(body_es, 1),
        helm_local_es=round(helm_es, 1),
        shield_block=round(shield_blk, 1),
        gear_ms_pen=round(tot_ms_pen, 1),
        req_lv=req_lv,
        req_str=req_str,
        req_dex=req_dex,
        req_int=req_int,
        equipment_spirit=round(glob.get("spirit", 0.0), 1),
        stripped_equipment_spirit=round(stripped_spirit, 1),
        cannot_be_blinded=glob.get("cannot_be_blinded", 0.0) > 0.0,
        inevitable_attack_crits=glob.get("inevitable_attack_crits", 0.0) > 0.0,
        phys_taken_as_fire_pct=glob.get("phys_taken_as_fire", 0.0),
        soul_tether=glob.get("soul_tether", 0.0) > 0.0,
        blood_magic=glob.get("blood_magic", 0.0) > 0.0,
        blood_price_pct=glob.get("blood_price_pct", 0.0),
        crit_ignores_ele_res=glob.get("crit_ignores_ele_res", 0.0) > 0.0,
        laviangas_spirits_base_mps=glob.get("laviangas_base_mps", 0.0),
        global_stats=glob,
    )
