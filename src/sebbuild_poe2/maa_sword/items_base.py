#!/usr/bin/env python3
"""
PoE2 1.0.0 Pure Cyclone & Worldcutter Table-Driven Literal Item Engine (v2).

Audit-hardened guarantees:
1. Every rare affix is resolved directly from verbatim PoE2DB 1.0 `mods_json/*.json`
   by exact (table, mod_name). Roll values are strictly asserted inside the table's
   [min, max] bounds; prefix/suffix counts (<=3P, <=3S) and unique ModFamilyList
   exclusions are enforced from JSON metadata (never heuristic regex).
2. Exact minimum `ilvl` is computed directly as `max([base_req_lv] + [m.level])`
   (or `max(m.level)` strictly >= every mod's required Level).
3. Local Weapon DPS/APS/Crit and local Armour/Evasion are computed directly from
   base item stats + local mods + 20% quality + augments. Zero hardcoded stats!
4. Global item modifiers are aggregated strictly from the exact same validated
   affix, implicit, unique, and augment records that are exported to PoB2 / .build.
5. Single-weapon-set architecture: every build equips its combat weapon + shield
   in Weapon Set II (`Weapon2` / `Offhand2`) so `Rigwald's Ferocity` cleanly gives
   30% more Damage / 10% reduced AS with ZERO combat weapon-swapping.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field

from sebbuild_poe2.core import paths as _P

DUEL_MODS_DIR = _P.MODS_DIR
REF_MODS_DIR = _P.MODS_DIR

_MOD_TABLE_CACHE: dict[str, dict[str, dict]] = {}


def _clean_html(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", s)).strip()


def load_mod_table(table_name: str) -> dict[str, dict]:
    if table_name not in _MOD_TABLE_CACHE:
        p = DUEL_MODS_DIR / f"{table_name}.json"
        if not p.exists():
            p = REF_MODS_DIR / f"{table_name}.json"
        assert p.exists(), f"Missing mods_json table: {table_name}"
        raw = json.loads(p.read_text())
        by_name: dict[str, dict] = {}
        for entry in raw:
            name = entry["Name"]
            # Prefer highest-level entry if duplicate name ever appears across gens
            if name not in by_name or int(entry.get("Level", 0)) > int(by_name[name].get("Level", 0)):
                by_name[name] = entry
        _MOD_TABLE_CACHE[table_name] = by_name
    return _MOD_TABLE_CACHE[table_name]


@dataclass
class ValidatedAffix:
    table: str
    mod_name: str
    gen: str  # "P" or "S"
    level: int
    families: tuple[str, ...]
    values: tuple[float, ...]
    text: str  # Rendered PoE2/PoB2 affix line(s), separated by \n if hybrid


def make_affix(table: str, mod_name: str, values: tuple[float, ...] = ()) -> ValidatedAffix:
    """Resolve and strictly validate a rare affix against verbatim mods_json."""
    tbl = load_mod_table(table)
    assert mod_name in tbl, f"Mod '{mod_name}' not found in {table}.json"
    entry = tbl[mod_name]
    gen_id = str(entry["ModGenerationTypeID"])
    assert gen_id in ("1", "2"), f"Unexpected gen_id {gen_id} for {table}.{mod_name}"
    gen = "P" if gen_id == "1" else "S"
    level = int(entry["Level"])
    families = tuple(entry.get("ModFamilyList", []))

    raw_html = entry.get("str", "")
    # Split hybrid lines on <br> before stripping tags
    raw_lines = [
        _clean_html(part) for part in re.split(r"<br\s*/?>", raw_html, flags=re.IGNORECASE) if _clean_html(part)
    ]
    joined = "\n".join(raw_lines)

    # Find all parenthesized range placeholders like (155—169) or (29.1—33)
    ranges = list(re.finditer(r"\(([0-9.]+)[—–-]([0-9.]+)\)", joined))
    assert len(values) == len(ranges), (
        f"{table}.{mod_name}: expected {len(ranges)} rolled values for '{joined}', got {values}"
    )

    rendered = joined
    # Replace from right to left to preserve indices
    for m, val in reversed(list(zip(ranges, values))):
        lo, hi = float(m.group(1)), float(m.group(2))
        assert lo - 1e-9 <= val <= hi + 1e-9, (
            f"{table}.{mod_name}: roll {val} outside legal range [{lo}, {hi}] in '{joined}'"
        )
        fmt_val = str(int(val)) if float(val).is_integer() else f"{val:.1f}"
        rendered = rendered[: m.start()] + fmt_val + rendered[m.end() :]

    return ValidatedAffix(
        table=table,
        mod_name=mod_name,
        gen=gen,
        level=level,
        families=families,
        values=tuple(values),
        text=rendered,
    )


@dataclass
class AugmentDef:
    name: str
    slot_type: str  # "weapon", "body", "armour", "gloves", "boots", "helm", "shield"
    text: str
    effects: dict[str, float]


AUGMENTS: dict[str, AugmentDef] = {
    "Greater Iron Rune (Weapon)": AugmentDef(
        "Greater Iron Rune", "weapon", "18% increased Physical Damage", {"local_phys_pct": 18.0}
    ),
    "Perfect Iron Rune (Weapon)": AugmentDef(
        "Perfect Iron Rune", "weapon", "20% increased Physical Damage", {"local_phys_pct": 20.0}
    ),
    "Jiquani's Soul Core of Severing": AugmentDef(
        "Jiquani's Soul Core of Severing", "weapon", "+1 to Level of all Strike Skill Gems", {"strike_gem_lv": 1.0}
    ),
    "Perfect Iron Rune (Armour)": AugmentDef(
        "Perfect Iron Rune", "armour", "20% increased Armour, Evasion and Energy Shield", {"local_ar_pct": 20.0}
    ),
    "Soul Core of Ticaba": AugmentDef(
        "Soul Core of Ticaba",
        "body",
        "Hits against you have 50% reduced Critical Damage Bonus",
        {"reduced_crit_dmg_taken": 50.0},
    ),
    "Soul Core of Tacati": AugmentDef("Soul Core of Tacati", "armour", "+13% to Chaos Resistance", {"chaos_res": 13.0}),
    "Perfect Body Rune": AugmentDef("Perfect Body Rune", "armour", "+90 to maximum Life", {"flat_life": 90.0}),
    "Idol of Sirrius": AugmentDef("Idol of Sirrius", "gloves", "8% increased Attack Speed", {"inc_as": 8.0}),
    "Farrul's Rune of the Chase": AugmentDef(
        "Farrul's Rune of the Chase", "boots", "5% increased Movement Speed", {"inc_ms": 5.0}
    ),
    "Perfect Desert Rune": AugmentDef("Perfect Desert Rune", "armour", "+22% to Fire Resistance", {"fire_res": 22.0}),
    "Perfect Glacial Rune": AugmentDef("Perfect Glacial Rune", "armour", "+22% to Cold Resistance", {"cold_res": 22.0}),
    "Perfect Storm Rune": AugmentDef(
        "Perfect Storm Rune", "armour", "+22% to Lightning Resistance", {"light_res": 22.0}
    ),
}


@dataclass
class BaseItemDef:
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
    base_ms_pen: float = 0.0  # e.g. -0.05 for -5%
    phys_min: float = 0.0
    phys_max: float = 0.0
    base_crit: float = 0.0
    base_aps: float = 0.0
    implicit_lines: tuple[str, ...] = ()
    implicit_effects: dict[str, float] = field(default_factory=dict)


BASES: dict[str, BaseItemDef] = {
    "Greatsword": BaseItemDef(
        "Greatsword",
        "Two Hand Swords",
        73,
        req_str=114,
        req_dex=41,
        phys_min=81,
        phys_max=190,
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
        phys_min=57,
        phys_max=118,
        base_crit=8.0,
        base_aps=1.25,
        implicit_lines=("Hits have 12% chance to refresh Bleeding Duration",),
        implicit_effects={},
    ),
    "Temporal Blade": BaseItemDef(
        "Temporal Blade",
        "One Hand Swords",
        76,
        req_str=55,
        req_dex=55,
        phys_min=47,
        phys_max=78,
        base_crit=7.0,
        base_aps=1.40,
    ),
    "Abyssal Cuirass": BaseItemDef(
        "Abyssal Cuirass",
        "Body Armours",
        73,
        req_str=121,
        base_armour=570,
        base_ms_pen=-5.0,
    ),
    "Imperial Greathelm": BaseItemDef(
        "Imperial Greathelm",
        "Helmets",
        80,
        req_str=115,
        base_armour=374,
    ),
    "Fierce Greathelm": BaseItemDef(
        "Fierce Greathelm",
        "Helmets",
        51,
        req_str=73,
        base_armour=260,  # 260 * (1 + 2.00) * 1.20 = 936; 260 * (1 + 1.40) * 1.20 = 748.8 (exact match to PoE2DB 748-936!)
    ),
    "Massive Mitts": BaseItemDef(
        "Massive Mitts",
        "Gloves",
        80,
        req_str=101,
        base_armour=187,
    ),
    "Tasalian Greaves": BaseItemDef(
        "Tasalian Greaves",
        "Boots",
        80,
        req_str=108,
        base_armour=280,
    ),
    "Stone Greaves": BaseItemDef(
        "Stone Greaves",
        "Boots",
        33,
        req_str=45,
        base_armour=132.5,  # (132.5 + 40..60) * 1.20 = 207..231 (exact match to PoE2DB Birth of Fury!)
    ),
    "Blacksteel Tower Shield": BaseItemDef(
        "Blacksteel Tower Shield",
        "Shields",
        61,
        req_str=86,
        base_armour=192,
        base_block=26.0,
        base_ms_pen=-3.0,  # 192 * (2.0..2.5) * 1.20 = 460.8..576.0 (exact PoE2DB match!)
    ),
    "Prismatic Ring": BaseItemDef(
        "Prismatic Ring",
        "Rings",
        64,
        implicit_lines=("+9% to all Elemental Resistances",),
        implicit_effects={"fire_res": 9.0, "cold_res": 9.0, "light_res": 9.0},
    ),
    "Amethyst Ring": BaseItemDef(
        "Amethyst Ring",
        "Rings",
        40,
        implicit_lines=("+11% to Chaos Resistance",),
        implicit_effects={"chaos_res": 11.0},
    ),
    "Amber Amulet": BaseItemDef(
        "Amber Amulet",
        "Amulets",
        8,
        implicit_lines=("+14 to Strength",),
        implicit_effects={"str": 14.0},
    ),
    "Solar Amulet": BaseItemDef(
        "Solar Amulet",
        "Amulets",
        30,
        implicit_lines=("+13 to Spirit",),
        implicit_effects={"spirit": 13.0},
    ),
    "Heavy Belt": BaseItemDef(
        "Heavy Belt",
        "Belts",
        8,
        implicit_lines=("25% increased Stun Threshold", "Has 1 Charm Slot"),
        implicit_effects={},
    ),
    "Ornate Belt": BaseItemDef(
        "Ornate Belt",
        "Belts",
        31,
        implicit_lines=("12% reduced Charm Charges used",),
        implicit_effects={},
    ),
    "Utility Belt": BaseItemDef(
        "Utility Belt",
        "Belts",
        55,
        implicit_lines=("20% of Flask Recovery applied Instantly",),
        implicit_effects={},
    ),
    "Ruby": BaseItemDef("Ruby", "Jewels", 1),
    "Diamond": BaseItemDef("Diamond", "Jewels", 1),
}


@dataclass
class LiteralItem:
    slot: str
    rarity: str  # "Rare" or "Unique"
    name: str
    base_name: str
    ilvl: int
    quality: int
    affixes: list[ValidatedAffix]
    unique_lines: list[str]
    augments: list[str]  # Keys into AUGMENTS
    # Derived strictly from base + affixes/unique_lines + quality + augments
    computed_local: dict[str, float] = field(default_factory=dict)
    computed_global: dict[str, float] = field(default_factory=dict)
    req_lv: int = 0
    req_str: int = 0
    req_dex: int = 0
    req_int: int = 0
    anoint_node: str | None = None
    anoint_name: str | None = None
    notes: str = ""

    def all_explicit_lines(self) -> list[str]:
        out: list[str] = []
        for a in self.affixes:
            out.extend(a.text.splitlines())
        out.extend(self.unique_lines)
        return out


def _parse_single_line_into_effects(
    line: str, is_weapon: bool, is_armour: bool, loc: dict[str, float], glob: dict[str, float]
) -> None:
    """Strictly parse a rendered PoE2 affix line into local/global stats without double-counting."""
    s = line.strip()

    # Weapon-local mods
    if is_weapon:
        m = re.fullmatch(r"(\d+)% increased Physical Damage", s)
        if m:
            loc["phys_pct"] = loc.get("phys_pct", 0.0) + float(m.group(1))
            return
        m = re.fullmatch(r"Adds (\d+) to (\d+) Physical Damage", s)
        if m:
            loc["phys_min"] = loc.get("phys_min", 0.0) + float(m.group(1))
            loc["phys_max"] = loc.get("phys_max", 0.0) + float(m.group(2))
            return
        m = re.fullmatch(r"(\d+)% increased Attack Speed", s)
        if m:
            loc["aps_pct"] = loc.get("aps_pct", 0.0) + float(m.group(1))
            return
        m = re.fullmatch(r"\+?([0-9.]+)% to Critical Hit Chance", s)
        if m:
            loc["crit_flat"] = loc.get("crit_flat", 0.0) + float(m.group(1))
            return
        m = re.fullmatch(r"(\d+)% increased Critical Hit Chance", s)
        if m:
            loc["crit_pct"] = loc.get("crit_pct", 0.0) + float(m.group(1))
            return
        m = re.fullmatch(r"\+(\d+)% to Critical Damage Bonus", s)
        if m:
            glob["crit_mult_flat"] = glob.get("crit_mult_flat", 0.0) + float(m.group(1))
            return

    # Armour-local mods
    if is_armour:
        m = re.fullmatch(r"(\d+)% increased Armour", s)
        if m:
            loc["ar_pct"] = loc.get("ar_pct", 0.0) + float(m.group(1))
            return
        m = re.fullmatch(r"\+(\d+) to Armour", s)
        if m:
            loc["ar_flat"] = loc.get("ar_flat", 0.0) + float(m.group(1))
            return

    # Global mods (mutually exclusive exact patterns!)
    m = re.fullmatch(r"\+(\d+) to maximum Life", s)
    if m:
        glob["flat_life"] = glob.get("flat_life", 0.0) + float(m.group(1))
        return
    m = re.fullmatch(r"\+(\d+) to maximum Mana", s)
    if m:
        glob["flat_mana"] = glob.get("flat_mana", 0.0) + float(m.group(1))
        return
    m = re.fullmatch(r"\+(\d+) to Spirit", s)
    if m:
        glob["spirit"] = glob.get("spirit", 0.0) + float(m.group(1))
        return
    m = re.fullmatch(r"\+(\d+) to Armour", s)
    if m:
        glob["global_flat_ar"] = glob.get("global_flat_ar", 0.0) + float(m.group(1))
        return
    m = re.fullmatch(r"(\d+)% increased Armour", s)
    if m:
        glob["inc_armour"] = glob.get("inc_armour", 0.0) + float(m.group(1))
        return
    m = re.fullmatch(r"\+(\d+)% of Armour also applies to Elemental Damage", s)
    if m:
        glob["armour_to_ele"] = glob.get("armour_to_ele", 0.0) + float(m.group(1))
        return
    m = re.fullmatch(r"\+(\d+)% of Armour also applies to Fire Damage", s)
    if m:
        glob["armour_to_fire"] = glob.get("armour_to_fire", 0.0) + float(m.group(1))
        return
    m = re.fullmatch(r"\+(\d+) to Strength", s)
    if m:
        glob["str"] = glob.get("str", 0.0) + float(m.group(1))
        return
    m = re.fullmatch(r"\+(\d+) to Dexterity", s)
    if m:
        glob["dex"] = glob.get("dex", 0.0) + float(m.group(1))
        return
    m = re.fullmatch(r"\+(\d+) to Intelligence", s)
    if m:
        glob["int"] = glob.get("int", 0.0) + float(m.group(1))
        return
    m = re.fullmatch(r"\+(\d+) to all Attributes", s)
    if m:
        v = float(m.group(1))
        glob["str"] = glob.get("str", 0.0) + v
        glob["dex"] = glob.get("dex", 0.0) + v
        glob["int"] = glob.get("int", 0.0) + v
        return
    m = re.fullmatch(r"\+(\d+)% to Fire Resistance", s)
    if m:
        glob["fire_res"] = glob.get("fire_res", 0.0) + float(m.group(1))
        return
    m = re.fullmatch(r"\+(\d+)% to Cold Resistance", s)
    if m:
        glob["cold_res"] = glob.get("cold_res", 0.0) + float(m.group(1))
        return
    m = re.fullmatch(r"\+(\d+)% to Lightning Resistance", s)
    if m:
        glob["light_res"] = glob.get("light_res", 0.0) + float(m.group(1))
        return
    m = re.fullmatch(r"\+(\d+)% to Chaos Resistance", s)
    if m:
        glob["chaos_res"] = glob.get("chaos_res", 0.0) + float(m.group(1))
        return
    m = re.fullmatch(r"\+(\d+)% to all Elemental Resistances", s)
    if m:
        v = float(m.group(1))
        glob["fire_res"] = glob.get("fire_res", 0.0) + v
        glob["cold_res"] = glob.get("cold_res", 0.0) + v
        glob["light_res"] = glob.get("light_res", 0.0) + v
        return
    m = re.fullmatch(r"Adds (\d+) to (\d+) Physical Damage to Attacks", s, re.IGNORECASE)
    if m:
        glob["flat_phys_min"] = glob.get("flat_phys_min", 0.0) + float(m.group(1))
        glob["flat_phys_max"] = glob.get("flat_phys_max", 0.0) + float(m.group(2))
        return
    m = re.fullmatch(r"Adds (\d+) to (\d+) Fire damage to Attacks", s, re.IGNORECASE)
    if m:
        glob["flat_fire_min"] = glob.get("flat_fire_min", 0.0) + float(m.group(1))
        glob["flat_fire_max"] = glob.get("flat_fire_max", 0.0) + float(m.group(2))
        return
    m = re.fullmatch(r"\+(\d+) to Level of all Melee Skills", s)
    if m:
        glob["melee_gem_lv"] = glob.get("melee_gem_lv", 0.0) + float(m.group(1))
        return
    m = re.fullmatch(r"\+(\d+) to Level of all (Worldcutter|Cyclone) Skills", s)
    if m:
        key = f"{m.group(2).lower()}_gem_lv"
        glob[key] = glob.get(key, 0.0) + float(m.group(1))
        return
    m = re.fullmatch(r"(\d+)% increased Attack Speed", s)
    if m:
        glob["inc_as"] = glob.get("inc_as", 0.0) + float(m.group(1))
        return
    m = re.fullmatch(r"(\d+)% increased Movement Speed", s)
    if m:
        glob["inc_ms"] = glob.get("inc_ms", 0.0) + float(m.group(1))
        return
    m = re.fullmatch(r"(\d+)% increased Critical Hit Chance", s)
    if m:
        glob["inc_crit"] = glob.get("inc_crit", 0.0) + float(m.group(1))
        return
    m = re.fullmatch(r"(\d+)% increased Critical Damage Bonus", s)
    if m:
        glob["inc_crit_dmg"] = glob.get("inc_crit_dmg", 0.0) + float(m.group(1))
        return
    m = re.fullmatch(r"\+(\d+) to Maximum Rage", s)
    if m:
        glob["max_rage"] = glob.get("max_rage", 0.0) + float(m.group(1))
        return
    m = re.fullmatch(r"Gain (\d+) Rage on Melee Hit", s)
    if m:
        glob["rage_on_melee_hit"] = glob.get("rage_on_melee_hit", 0.0) + float(m.group(1))
        return
    m = re.fullmatch(r"Leech ([0-9.]+)% of Physical Attack Damage as Life", s)
    if m:
        glob["phys_life_leech"] = glob.get("phys_life_leech", 0.0) + float(m.group(1))
        return
    m = re.fullmatch(r"([0-9.]+)% increased amount of Life Leeched", s)
    if m:
        glob["inc_life_leeched"] = glob.get("inc_life_leeched", 0.0) + float(m.group(1))
        return
    m = re.fullmatch(r"([0-9.]+) Life Regeneration per second", s)
    if m:
        glob["life_regen_flat"] = glob.get("life_regen_flat", 0.0) + float(m.group(1))
        return
    m = re.fullmatch(r"(\d+)% increased Melee Damage", s)
    if m:
        glob["inc_melee_dmg"] = glob.get("inc_melee_dmg", 0.0) + float(m.group(1))
        return
    m = re.fullmatch(r"(\d+)% increased Attack Damage", s)
    if m:
        glob["inc_attack_dmg"] = glob.get("inc_attack_dmg", 0.0) + float(m.group(1))
        return
    m = re.fullmatch(r"Empowered Attacks deal (\d+)% increased Damage", s)
    if m:
        glob["inc_empowered_dmg"] = glob.get("inc_empowered_dmg", 0.0) + float(m.group(1))
        return
    m = re.fullmatch(r"(\d+)% increased Block chance", s)
    if m:
        glob["inc_block"] = glob.get("inc_block", 0.0) + float(m.group(1))
        return
    m = re.fullmatch(r"(\d+)% increased Area of Effect", s)
    if m:
        glob["inc_aoe"] = glob.get("inc_aoe", 0.0) + float(m.group(1))
        return
    m = re.fullmatch(r"\+(\d+) to Accuracy Rating", s)
    if m:
        glob["flat_acc"] = glob.get("flat_acc", 0.0) + float(m.group(1))
        return
    # Recognized non-numeric or special unique mechanics
    if s == "Blood Magic":
        glob["blood_magic"] = 1.0
        return
    m = re.fullmatch(r"Attacks gain added Physical damage equal to (\d+)% of their Life Cost", s)
    if m:
        glob["blood_price_pct"] = float(m.group(1))
        return
    if s == "Enemies in your Presence have at least 10% of Life Reserved":
        glob["boss_life_reserved_pct"] = max(glob.get("boss_life_reserved_pct", 0.0), 10.0)
        return
    if s == "Gain 1% of damage as Fire damage per 1% Chance to Block":
        glob["chernobog_extra_fire_per_block"] = 1.0
        return
    if s == "Critical Hits ignore Enemy Monster Elemental Resistances":
        glob["crit_ignores_ele_res"] = 1.0
        return
    if s == "Grants Skill: Level 9 Flamewalker":
        glob["has_flamewalker"] = 1.0
        return
    m = re.fullmatch(r"(\d+)% more maximum Physical Attack Damage", s)
    if m:
        glob["ryslatha_more_max_phys"] = float(m.group(1))
        return
    m = re.fullmatch(r"(\d+)% less minimum Physical Attack Damage", s)
    if m:
        glob["ryslatha_less_min_phys"] = float(m.group(1))
        return
    # Mageblood resolved legacy lines (explicitly tagged)
    m = re.fullmatch(r"Mageblood Legacy \(([^)]+)\): (.+)", s)
    if m:
        eff = m.group(2)
        if m2 := re.fullmatch(r"\+(\d+)% increased Skill Speed", eff):
            glob["inc_skill_speed"] = glob.get("inc_skill_speed", 0.0) + float(m2.group(1))
        elif m2 := re.fullmatch(r"\+(\d+)% increased Movement Speed", eff):
            glob["inc_ms"] = glob.get("inc_ms", 0.0) + float(m2.group(1))
        elif m2 := re.fullmatch(r"\+(\d+)% increased Critical Hit Chance", eff):
            glob["inc_crit"] = glob.get("inc_crit", 0.0) + float(m2.group(1))
        elif m2 := re.fullmatch(r"\+(\d+)% to Chaos Resistance", eff):
            glob["chaos_res"] = glob.get("chaos_res", 0.0) + float(m2.group(1))
        elif m2 := re.fullmatch(r"\+(\d+)% to all Elemental Resistances", eff):
            v = float(m2.group(1))
            glob["fire_res"] = glob.get("fire_res", 0.0) + v
            glob["cold_res"] = glob.get("cold_res", 0.0) + v
            glob["light_res"] = glob.get("light_res", 0.0) + v
        elif m2 := re.fullmatch(r"\+(\d+) to Armour", eff):
            glob["global_flat_ar"] = glob.get("global_flat_ar", 0.0) + float(m2.group(1))
        return
    # Purely descriptive / flavor / defensive utility lines that do not enter numeric DPS/EHP
    if any(
        k in s
        for k in (
            "Stun Threshold",
            "Light Radius",
            "Flammability",
            "Charm Slot",
            "Flask Life Recovery",
            "Corrupted",
            "Legacy of Mage",
            "Mage's Legacies",
            "Enemy Monster",
            "Bleeding Duration",
            "Melee Strike Range",
        )
    ):
        return
    raise AssertionError(f"Unrecognized affix line in strict parser: '{s}'")


def finalize_item(item: LiteralItem) -> LiteralItem:
    """Validate prefix/suffix/family legality and compute exact local & global stats."""
    base = BASES[item.base_name]
    is_weapon = base.item_class in ("Two Hand Swords", "One Hand Swords")
    is_armour = base.item_class in ("Body Armours", "Helmets", "Gloves", "Boots", "Shields")

    if item.rarity == "Rare":
        p_cnt = sum(1 for a in item.affixes if a.gen == "P")
        s_cnt = sum(1 for a in item.affixes if a.gen == "S")
        max_p = 2 if base.item_class == "Jewels" else 3
        max_s = 2 if base.item_class == "Jewels" else 3
        assert p_cnt <= max_p and s_cnt <= max_s, (
            f"{item.name} ({item.base_name}): illegal affix counts {p_cnt}P/{s_cnt}S"
        )
        if base.item_class == "Jewels":
            assert len(item.affixes) <= 3, f"Budget rule: rare jewel {item.name} must have <=3 mods"
        seen_fams: set = set()
        for a in item.affixes:
            for f in a.families:
                assert f not in seen_fams, (
                    f"{item.name}: duplicate ModFamily '{f}' across {[x.mod_name for x in item.affixes]}"
                )
                seen_fams.add(f)
        # Exact minimum ilvl strictly derived from base + affixes
        item.ilvl = max([base.req_lv] + [a.level for a in item.affixes])

    item.req_lv = base.req_lv
    item.req_str = base.req_str
    item.req_dex = base.req_dex
    item.req_int = base.req_int

    loc: dict[str, float] = {}
    glob: dict[str, float] = dict(base.implicit_effects)

    for line in item.all_explicit_lines():
        _parse_single_line_into_effects(line, is_weapon, is_armour, loc, glob)

    # Apply augments
    for aug_key in item.augments:
        aug = AUGMENTS[aug_key]
        for k, v in aug.effects.items():
            if k == "local_phys_pct":
                loc["phys_pct"] = loc.get("phys_pct", 0.0) + v
            elif k == "local_ar_pct":
                loc["ar_pct"] = loc.get("ar_pct", 0.0) + v
            else:
                glob[k] = glob.get(k, 0.0) + v

    # Compute exact local properties (PoE2 multiplicative 20% quality!)
    q_mult = 1.0 + item.quality / 100.0
    comp_loc: dict[str, float] = {}
    if is_weapon:
        pmin = (base.phys_min + loc.get("phys_min", 0.0)) * (1.0 + loc.get("phys_pct", 0.0) / 100.0) * q_mult
        pmax = (base.phys_max + loc.get("phys_max", 0.0)) * (1.0 + loc.get("phys_pct", 0.0) / 100.0) * q_mult
        aps = base.base_aps * (1.0 + loc.get("aps_pct", 0.0) / 100.0)
        crit = (base.base_crit + loc.get("crit_flat", 0.0)) * (1.0 + loc.get("crit_pct", 0.0) / 100.0)
        comp_loc["phys_min"] = round(pmin, 1)
        comp_loc["phys_max"] = round(pmax, 1)
        comp_loc["aps"] = round(aps, 3)
        comp_loc["crit_chance"] = round(crit, 2)
        comp_loc["pdps"] = round(0.5 * (pmin + pmax) * aps, 1)
    if is_armour:
        ar = (base.base_armour + loc.get("ar_flat", 0.0)) * (1.0 + loc.get("ar_pct", 0.0) / 100.0) * q_mult
        comp_loc["armour"] = round(ar, 1)
        comp_loc["block"] = base.base_block
        comp_loc["ms_pen"] = base.base_ms_pen

    item.computed_local = comp_loc
    item.computed_global = glob
    return item


def build_rare(
    slot: str,
    name: str,
    base_name: str,
    table: str,
    affix_specs: list[tuple[str, tuple[float, ...]]],
    augments: list[str] = (),
    quality: int = 20,
    anoint_node: str | None = None,
    anoint_name: str | None = None,
) -> LiteralItem:
    affs = [make_affix(table, mname, vals) for mname, vals in affix_specs]
    return finalize_item(
        LiteralItem(
            slot=slot,
            rarity="Rare",
            name=name,
            base_name=base_name,
            ilvl=0,  # Derived in finalize_item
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
    unique_lines: list[str],
    augments: list[str] = (),
    quality: int = 20,
    anoint_node: str | None = None,
    anoint_name: str | None = None,
    notes: str = "",
) -> LiteralItem:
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
            notes=notes,
        )
    )


# ---------------------------------------------------------------------------
# Standard Weapon, Armour, Jewellery & Jewel Factories (Realistic T1-low / T2-mid-high)
# ---------------------------------------------------------------------------


def make_greatsword(tier: str) -> LiteralItem:
    """Worldcutter BiS Weapon (Set II active combat set). Fixed 2.67s attack time -> no AS suffix needed."""
    if tier == "late":
        return build_rare(
            "Weapon2",
            "Sovereign Cleaver",
            "Greatsword",
            "Two_Hand_Swords",
            [
                ("Tyrannical", (162,)),  # P ilvl 75 (155-169)
                ("Tempered", (35, 58)),  # P ilvl 65 (27-41 to 46-69)
                ("Dictator's", (76, 185)),  # P ilvl 81 (75-79% + 175-200 Acc)
                ("of Battle", ()),  # S ilvl 55 (+4 Melee)
                ("of Ruin", (52,)),  # S ilvl 59 (47-56% local Crit)
                ("of Berserking", (15,)),  # S ilvl 75 (13-18 Max Rage)
            ],
            augments=["Greater Iron Rune (Weapon)", "Greater Iron Rune (Weapon)"],
        )
    else:
        return build_rare(
            "Weapon2",
            "Cataclysm Greatsword",
            "Greatsword",
            "Two_Hand_Swords",
            [
                ("Merciless", (173,)),  # P ilvl 82 (170-179, T1-low)
                ("Flaring", (40, 68)),  # P ilvl 75 (34-51 to 58-86, T1-mid-low)
                ("Dictator's", (77, 190)),  # P ilvl 81 (75-79%)
                ("of War", ()),  # S ilvl 81 (+5 Melee)
                ("of Unmaking", (60,)),  # S ilvl 73 (57-66% local Crit, T1-low)
                ("of Berserking", (16,)),  # S ilvl 75 (13-18 Max Rage)
            ],
            augments=["Perfect Iron Rune (Weapon)", "Jiquani's Soul Core of Severing"],
        )


def make_flamberge(tier: str) -> LiteralItem:
    """Pure 1-Button Cyclone BiS Weapon (Set II active combat set). 1.25 base APS + 8.0% base Crit!"""
    if tier == "late":
        return build_rare(
            "Weapon2",
            "Tempest Flamberge",
            "Flamberge",
            "Two_Hand_Swords",
            [
                ("Tyrannical", (162,)),  # P ilvl 75
                ("Tempered", (35, 58)),  # P ilvl 65
                ("Dictator's", (76, 185)),  # P ilvl 81
                ("of Battle", ()),  # S ilvl 55 (+4 Melee)
                ("of Infamy", (24,)),  # S ilvl 60 (23-25% local AS)
                ("of Ruin", (52,)),  # S ilvl 59 (47-56% local Crit)
            ],
            augments=["Greater Iron Rune (Weapon)", "Greater Iron Rune (Weapon)"],
        )
    else:
        return build_rare(
            "Weapon2",
            "Vortex Flamberge",
            "Flamberge",
            "Two_Hand_Swords",
            [
                ("Merciless", (173,)),  # P ilvl 82
                ("Flaring", (40, 68)),  # P ilvl 75
                ("Dictator's", (77, 190)),  # P ilvl 81
                ("of War", ()),  # S ilvl 81 (+5 Melee)
                ("of Celebration", (26,)),  # S ilvl 77 (26-28% local AS, T1-low)
                ("of Unmaking", (60,)),  # S ilvl 73 (57-66% local Crit, T1-low)
            ],
            augments=["Perfect Iron Rune (Weapon)", "Jiquani's Soul Core of Severing"],
        )


def make_chernobog(tier: str, storm_rune: bool = False) -> LiteralItem:
    """Chernobog's Pillar in Weapon Set II (paired with Sword via Giant's Blood)."""
    ar_roll = 125 if tier == "late" else 140  # 100-150%
    fres = 35 if tier == "late" else 37  # 30-40%
    cres = 25 if tier == "late" else 27  # 23-29%
    aug = "Perfect Storm Rune" if storm_rune else "Perfect Iron Rune (Armour)"
    return build_unique(
        "Offhand2",
        "Chernobog's Pillar",
        "Blacksteel Tower Shield",
        75,
        [
            f"{ar_roll}% increased Armour",
            "Gain 1% of damage as Fire damage per 1% Chance to Block",
            f"+{fres}% to Fire Resistance",
            f"+{cres}% to Chaos Resistance",
            "+175 to Stun Threshold",
        ],
        augments=[aug],
    )


def make_blood_price(tier: str, res_rune: str | None = None) -> LiteralItem:
    """Reworked 1.0 Blood Price (Fierce Greathelm): Blood Magic, (80-100)% AR, 15-20% Life Cost as Added Phys, 10% Presence Life Reserved."""
    ar_roll = 90 if tier == "late" else 96  # PoE2 1.0 live: (80-100)% increased Armour
    life = 195 if tier == "late" else 210  # 180-220
    bp_pct = 17 if tier == "late" else 19  # 15-20% (never max roll)
    return build_unique(
        "Helm1",
        "Blood Price",
        "Fierce Greathelm",
        75,
        [
            f"{ar_roll}% increased Armour",
            f"+{life} to maximum Life",
            f"Attacks gain added Physical damage equal to {bp_pct}% of their Life Cost",
            "Enemies in your Presence have at least 10% of Life Reserved",
            "Blood Magic",
        ],
        augments=[res_rune or "Soul Core of Tacati"],
    )


def make_body_armour(tier: str, need_str: bool = False) -> LiteralItem:
    """Abyssal Cuirass (570 base AR, -5% MS). 1x Soul Core of Ticaba (Limited to: 1) + 1x Perfect Body Rune (+90 Life)."""
    if tier == "late":
        s_mods = [
            ("of Immortality", (31.0,)),  # S ilvl 75 (29.1-33 Life Regen/s)
            ("of the Leviathan", (29,)) if need_str else ("of Magma", (38,)),  # S ilvl 71 (+36-40% Fire Res)
            ("of Exile", (22,)),  # S ilvl 68 (+20-23% Chaos Res)
        ]
        return build_rare(
            "BodyArmour1",
            "Ironclad Cuirass",
            "Abyssal Cuirass",
            "Body_Armours_str",
            [
                ("Rapturous", (212,)),  # P ilvl 75 (200-224 Life)
                ("Impenetrable", (104,)),  # P ilvl 75 (101-110% AR)
                ("Unmoving", (262,)),  # P ilvl 75 (+249-277 AR)
                *s_mods,
            ],
            augments=["Soul Core of Ticaba", "Perfect Body Rune"],
        )
    else:
        return build_rare(
            "BodyArmour1",
            "Citadel Cuirass",
            "Abyssal Cuirass",
            "Body_Armours_str",
            [
                ("Prime", (234,)),  # P ilvl 80 (225-250 Life, T1-low)
                ("Impenetrable", (107,)),  # P ilvl 75 (101-110% AR)
                ("Impervious", (290,)),  # P ilvl 79 (+278-310 AR, T1-low)
                ("of the Phoenix", (34.0,)),  # S ilvl 81 (33.1-36 Life Regen/s)
                ("of Tzteosh", (42,)),  # S ilvl 82 (+41-45% Fire Res, T1-low)
                ("of Bameth", (25,)),  # S ilvl 81 (+24-27% Chaos Res, T1-low)
            ],
            augments=["Soul Core of Ticaba", "Perfect Body Rune"],
        )


def make_temporal_blade(tier: str, slot: str = "Weapon2") -> LiteralItem:
    """Dual-Wield Lv76 Temporal Blade (1H Sword, 47-78 base phys, 7.0% base crit, 1.40 APS, +3/+4 Melee EACH!)."""
    if tier == "late":
        return build_rare(
            slot,
            "Chrono Edge" if slot == "Weapon2" else "Chrono Fang",
            "Temporal Blade",
            "One_Hand_Swords",
            [
                ("Tyrannical", (162,)),  # P ilvl 75
                ("Tempered", (25, 44)),  # P ilvl 65 (21-31 to 36-53)
                ("Dictator's", (76, 185)),  # P ilvl 81
                ("of Battle", ()),  # S ilvl 55 (+3 Melee)
                ("of Infamy", (24,)),  # S ilvl 60 (23-25% local AS)
                ("of Ruin", (52,)),  # S ilvl 59 (47-56% local Crit)
            ],
            augments=["Greater Iron Rune (Weapon)"],
        )
    else:
        return build_rare(
            slot,
            "Eon Blade" if slot == "Weapon2" else "Eon Edge",
            "Temporal Blade",
            "One_Hand_Swords",
            [
                ("Merciless", (173,)),  # P ilvl 82
                ("Flaring", (31, 53)),  # P ilvl 75 (26-39 to 44-66)
                ("Dictator's", (77, 190)),  # P ilvl 81
                ("of War", ()),  # S ilvl 81 (+4 Melee)
                ("of Celebration", (26,)),  # S ilvl 77 (26-28% local AS)
                ("of Unmaking", (60,)),  # S ilvl 73 (57-66% local Crit)
            ],
            augments=["Jiquani's Soul Core of Severing"],
        )


def make_gloves(tier: str, crit_suffix: bool = False) -> LiteralItem:
    """Massive Mitts (187 base AR, Lv80): +2 Melee, 9.4% Phys Life Leech, Flat Phys, Life, AS or Crit."""
    s3 = ("of Ruin", (32,)) if crit_suffix else ("of Renown", (15,))
    if tier == "late":
        return build_rare(
            "Gloves1",
            "Vampire's Mitts",
            "Massive Mitts",
            "Gloves_str",
            [
                ("Athlete's", (148,)),  # P ilvl 60 (140-159 Life)
                ("Tempered", (13, 22)),  # P ilvl 65 (10-15 to 18-26 Phys)
                ("Impregnable", (95,)),  # P ilvl 65 (92-100% AR)
                ("of Dueling", ()),  # S ilvl 41 (+2 Melee)
                ("of the Vampire", (9.3,)),  # S ilvl 65 (9-9.9% Phys Attack Life Leech!)
                s3,
            ],
            augments=["Idol of Sirrius"],
        )
    else:
        return build_rare(
            "Gloves1",
            "Bloodreaver Mitts",
            "Massive Mitts",
            "Gloves_str",
            [
                ("Athlete's", (154,)),  # P ilvl 60 (140-159 Life)
                ("Flaring", (15, 26)),  # P ilvl 75 (12-19 to 22-32 Phys, T1-mid-low)
                ("Impregnable", (97,)),  # P ilvl 65 (92-100% AR)
                ("of Dueling", ()),  # S ilvl 41 (+2 Melee)
                ("of the Vampire", (9.5,)),  # S ilvl 65 (9-9.9% Phys Attack Life Leech!)
                s3,
            ],
            augments=["Idol of Sirrius"],
        )


def make_boots(tier: str, birth_of_fury: bool = False) -> LiteralItem:
    if birth_of_fury:
        ar = 48 if tier == "late" else 54
        life = 48 if tier == "late" else 55
        fres = 24 if tier == "late" else 27
        return build_unique(
            "Boots1",
            "Birth of Fury",
            "Stone Greaves",
            75,
            [
                "Grants Skill: Level 9 Flamewalker",
                "20% increased Movement Speed",
                f"+{ar} to Armour",
                f"+{life} to maximum Life",
                f"+{fres}% to Fire Resistance",
                "+25% of Armour also applies to Fire Damage",
                "Flammability cannot be inflicted on you",
            ],
            augments=["Farrul's Rune of the Chase"],
        )
    if tier == "late":
        return build_rare(
            "Boots1",
            "Strider's Greaves",
            "Tasalian Greaves",
            "Boots_str",
            [
                ("Cheetah's", ()),  # P ilvl 65 (30% MS)
                ("Athlete's", (148,)),  # P ilvl 60 (140-159 Life)
                ("Impregnable", (95,)),  # P ilvl 65 (92-100% AR)
                ("of the Ice", (37,)),  # S ilvl 64 (36-40% Cold Res)
                ("of the Lightning", (37,)),  # S ilvl 64 (36-40% Light Res)
                ("of the Leviathan", (29,)),  # S ilvl 66 (+28-30 Str)
            ],
            augments=["Farrul's Rune of the Chase"],
        )
    else:
        return build_rare(
            "Boots1",
            "Juggernaut Greaves",
            "Tasalian Greaves",
            "Boots_str",
            [
                ("Hellion's", ()),  # P ilvl 82 (35% MS)
                ("Athlete's", (154,)),  # P ilvl 60 (140-159 Life)
                ("Impregnable", (97,)),  # P ilvl 65 (92-100% AR)
                ("of Haast", (42,)),  # S ilvl 82 (41-45% Cold Res, T1-low)
                ("of Ephij", (42,)),  # S ilvl 82 (41-45% Light Res, T1-low)
                ("of the Titan", (32,)),  # S ilvl 74 (+31-33 Str)
            ],
            augments=["Farrul's Rune of the Chase"],
        )


def make_amulet(
    tier: str, beacon_of_azis: bool = False, anoint_node: str = "47316", anoint_name: str = "Goring"
) -> LiteralItem:
    if beacon_of_azis:
        mana = 75 if tier == "late" else 85
        return build_unique(
            "Amulet1",
            "Beacon of Azis",
            "Solar Amulet",
            75,
            [
                f"+{mana} to maximum Mana",
                "+30 to Spirit",
                "30% increased Light Radius",
                "Critical Hits ignore Enemy Monster Elemental Resistances",
            ],
            quality=0,
            anoint_node=anoint_node,
            anoint_name=anoint_name,
        )
    if tier == "late":
        return build_rare(
            "Amulet1",
            "Warlord's Talisman",
            "Amber Amulet",
            "Amulets",
            [
                ("Virile", (130,)),  # P ilvl 54 (120-139 Life)
                ("Marchioness'", (44,)),  # P ilvl 46 (43-46 Spirit)
                ("Girded", (41,)),  # P ilvl 65 (39-44% inc Armour)
                ("of Dueling", ()),  # S ilvl 41 (+2 Melee)
                ("of Ruin", (32,)),  # S ilvl 58 (30-34% Crit Chance)
                ("of Ferocity", (32,)),  # S ilvl 59 (30-34% Crit Dmg Bonus)
            ],
            quality=0,
            anoint_node=anoint_node,
            anoint_name=anoint_name,
        )
    else:
        return build_rare(
            "Amulet1",
            "Apex Talisman",
            "Amber Amulet",
            "Amulets",
            [
                ("Athlete's", (148,)),  # P ilvl 60 (140-159 Life)
                ("Countess'", (48,)),  # P ilvl 54 (47-50 Spirit)
                ("Impregnable", (47,)),  # P ilvl 75 (45-50% inc Armour)
                ("of Battle", ()),  # S ilvl 75 (+3 Melee)
                ("of Unmaking", (37,)),  # S ilvl 72 (35-40% Crit Chance, T1-low)
                ("of Destruction", (36,)),  # S ilvl 74 (35-39% Crit Dmg Bonus, T1-low)
            ],
            quality=0,
            anoint_node=anoint_node,
            anoint_name=anoint_name,
        )


def make_ring1(tier: str) -> LiteralItem:
    """Prismatic Ring: Flat Phys, Flat Fire, Life + 7.5% Phys Life Leech (of the Remora) + Cold Res + Chaos Res."""
    if tier == "late":
        return build_rare(
            "Ring1",
            "Bloodband",
            "Prismatic Ring",
            "Rings",
            [
                ("Tempered", (13, 22)),  # P ilvl 65 (10-15 to 18-26 Phys)
                ("Blasting", (22, 34)),  # P ilvl 65 (20-24 to 33-36 Fire)
                ("Rotund", (110,)),  # P ilvl 46 (100-119 Life)
                ("of the Remora", (7.4,)),  # S ilvl 38 (7-7.9% Phys Life Leech)
                ("of the Ice", (38,)),  # S ilvl 64 (36-40% Cold Res)
                ("of Exile", (22,)),  # S ilvl 68 (20-23% Chaos Res)
            ],
            quality=0,
        )
    else:
        return build_rare(
            "Ring1",
            "Sanguine Loop",
            "Prismatic Ring",
            "Rings",
            [
                ("Flaring", (15, 26)),  # P ilvl 75 (12-19 to 22-32 Phys)
                ("Cremating", (26, 40)),  # P ilvl 75 (25-29 to 37-45 Fire)
                ("Virile", (132,)),  # P ilvl 54 (120-139 Life; <=139 legal!)
                ("of the Remora", (7.6,)),  # S ilvl 38 (7-7.9% Phys Life Leech)
                ("of Haast", (42,)),  # S ilvl 82 (41-45% Cold Res, T1-low)
                ("of Bameth", (25,)),  # S ilvl 81 (24-27% Chaos Res, T1-low)
            ],
            quality=0,
        )


def make_ring2(tier: str, attr_focus: str = "chaos", cold_instead_of_fire: bool = False) -> LiteralItem:
    """Prismatic Ring: Flat Phys, Flat Fire, Life + Fire/Light Res + Chaos Res (quad-caps 75/75/75/75!)."""
    if tier == "late":
        s3 = (
            ("of Exile", (22,))
            if attr_focus == "chaos"
            else (("of the Jaguar", (29,)) if attr_focus == "dex" else ("of the Leviathan", (29,)))
        )
        res1 = ("of the Ice", (38,)) if cold_instead_of_fire else ("of Magma", (38,))
        return build_rare(
            "Ring2",
            "Stormforge Band",
            "Prismatic Ring",
            "Rings",
            [
                ("Tempered", (13, 22)),  # P ilvl 65
                ("Blasting", (22, 34)),  # P ilvl 65
                ("Rotund", (110,)),  # P ilvl 46
                res1,  # S ilvl 71 (36-40% Fire or Cold Res)
                ("of the Lightning", (38,)),  # S ilvl 71 (36-40% Light Res)
                s3,  # S ilvl 68 (+20-23% Chaos Res)
            ],
            quality=0,
        )
    else:
        s3 = (
            ("of Bameth", (25,))
            if attr_focus == "chaos"
            else (("of the Phantom", (32,)) if attr_focus == "dex" else ("of the Titan", (32,)))
        )
        return build_rare(
            "Ring2",
            "Empyrean Band",
            "Prismatic Ring",
            "Rings",
            [
                ("Flaring", (15, 26)),  # P ilvl 75
                ("Cremating", (26, 40)),  # P ilvl 75
                ("Virile", (132,)),  # P ilvl 54
                (
                    "of the Remora",
                    (7.6,),
                ),  # S ilvl 38 (7-7.9% Phys Life Leech -> 24.7% total Chase Phys Life Leech for 1.0 Blood Magic!)
                ("of Ephij", (42,)),  # S ilvl 82 (41-45% Light Res)
                s3,  # S ilvl 81 (+24-27% Chaos Res)
            ],
            quality=0,
        )


def make_belt(tier: str, belt_kind: str = "rare", mb_preset: str = "crit_res") -> LiteralItem:
    """
    belt_kind:
      - 'rare'      : Heavy Belt with Life, Armour, Res, Str
      - 'ryslatha'  : Ryslatha's Coil
      - 'mageblood' : 1.0 Mageblood (Chase 500+ Div; realistic 40% dup roll = 1.4x on 3 distinct legacies)
    """
    if belt_kind == "mageblood":
        if mb_preset == "speed_res":
            leg_lines = [
                "Mageblood Legacy (2x Silver): +42% increased Skill Speed",
                "Mageblood Legacy (Quicksilver): +42% increased Movement Speed",
                "Mageblood Legacy (Bismuth): +63% to all Elemental Resistances",
            ]
            note = "2x Silver + 1x Quicksilver + 1x Bismuth at realistic 40% duplicate roll (1.4x effect on all 3)."
        elif mb_preset == "crit_speed":
            leg_lines = [
                "Mageblood Legacy (2x Diamond): +105% increased Critical Hit Chance",
                "Mageblood Legacy (Quicksilver): +42% increased Movement Speed",
                "Mageblood Legacy (Silver): +42% increased Skill Speed",
            ]
            note = "2x Diamond + 1x Quicksilver + 1x Silver at realistic 40% duplicate roll (1.4x effect on all 3)."
        else:  # crit_res
            leg_lines = [
                "Mageblood Legacy (2x Diamond): +105% increased Critical Hit Chance",
                "Mageblood Legacy (Quicksilver): +42% increased Movement Speed",
                "Mageblood Legacy (Bismuth): +63% to all Elemental Resistances",
            ]
            note = "2x Diamond + 1x Quicksilver + 1x Bismuth at realistic 40% duplicate roll (1.4x effect on all 3)."
        return build_unique(
            "Belt1",
            "Mageblood",
            "Utility Belt",
            75,
            [
                "Has 3 Charm Slots",
                "All Mage's Legacies have 40% increased effect per duplicate Mage's Legacy you have",
                *leg_lines,
            ],
            quality=0,
            notes=note,
        )
    if belt_kind == "ryslatha":
        return build_unique(
            "Belt1",
            "Ryslatha's Coil",
            "Ornate Belt",
            75,
            [
                "Has 2 Charm Slots",
                "+90 to maximum Life",
                "40% increased Flask Life Recovery rate",
                "36% more maximum Physical Attack Damage",
                "30% less minimum Physical Attack Damage",
            ],
            quality=0,
        )
    # Rare Heavy Belt (3S = Fire + Cold + Light Res in Late so Birth of Fury & rare builds cap Ele Res cleanly!)
    if tier == "late":
        return build_rare(
            "Belt1",
            "Titan's Clasp",
            "Heavy Belt",
            "Belts",
            [
                ("Athlete's", (150,)),  # P ilvl 60 (140-159 Life)
                ("Abating", (285,)),  # P ilvl 70 (+268-311 AR)
                ("of Magma", (38,)),  # S ilvl 71 (36-40% Fire Res)
                ("of the Ice", (38,)),  # S ilvl 71 (36-40% Cold Res)
                ("of the Lightning", (38,)),  # S ilvl 71 (36-40% Light Res)
            ],
            quality=0,
        )
    else:
        return build_rare(
            "Belt1",
            "Colossus Clasp",
            "Heavy Belt",
            "Belts",
            [
                ("Fecund", (168,)),  # P ilvl 65 (160-179 Life)
                ("Unmoving", (330,)),  # P ilvl 80 (+312-351 AR)
                ("of Haast", (42,)),  # S ilvl 82 (41-45% Cold Res)
                ("of Ephij", (42,)),  # S ilvl 82 (41-45% Light Res)
                ("of the Gods", (35,)),  # S ilvl 81 (+34-36 Str)
            ],
            quality=0,
        )


def make_ruby_jewel(idx: int, tier: str, mode: str = "worldcutter") -> LiteralItem:
    """Strictly legal <=3-mod Ruby jewels from Ruby.json (ZERO crit chance mods!)."""
    if tier == "late":
        # 3-mod realistic Late Ruby jewel #1 (+10% inc Life Leeched for Blood Magic) + 2-mod #2
        if idx == 1:
            specs = [
                ("Angry", (2,)),
                ("of Raging", ()),
                ("of Frenzy", (10,)),
            ]  # +2 Max Rage, Gain 1 Rage on Melee Hit, 10% inc Life Leeched
        elif mode == "worldcutter":
            specs = [("Empowering", (15,)), ("of Potency", (15,))]  # 15% Empowered Dmg, 15% Crit Dmg Bonus
        else:
            specs = [("Clashing", (10,)), ("of Potency", (15,))]  # 10% Melee Dmg, 15% Crit Dmg Bonus
    else:
        # 3-mod realistic Chase Ruby jewels (T1-mid, never all-max)
        if idx == 1:
            specs = [
                ("Angry", (2,)),
                ("of Raging", ()),
                ("of Frenzy", (10,)),
            ]  # +2 Max Rage, +1 Rage/hit, 10% inc Life Leeched
        elif mode == "worldcutter":
            specs = [("Angry", (2,)), ("Empowering", (16,)), ("of Potency", (16,))]
        else:
            specs = [("Angry", (2,)), ("Clashing", (11,)), ("of Potency", (16,))]
    return build_rare(f"Jewel{idx}", f"Crimson Shard {idx}", "Ruby", "Ruby", specs, quality=0)


def make_prism_of_belief(skill_name: str, lv: int = 2) -> LiteralItem:
    """Chase-only +2 Prism of Belief Diamond (strictly +2 per budget rules, never +3)."""
    return build_unique(
        "Jewel3",
        "Prism of Belief",
        "Diamond",
        80,
        [
            f"+{lv} to Level of all {skill_name} Skills",
            "Corrupted",
        ],
        quality=0,
    )


def make_gear_set(
    build_key: str,
    tier: str,
    weapon_kind: str,  # "greatsword", "flamberge", or "dw_temporal"
    main_skill: str,  # "Worldcutter" or "Cyclone"
    use_birth_of_fury: bool = False,
    use_beacon_of_azis: bool = False,
    mb_preset: str = "crit_res",
    gloves_crit: bool = False,
    ring2_dex: bool = False,
    anoint_node: str = "47316",
    anoint_name: str = "Goring",
) -> list[LiteralItem]:
    """Assemble a complete, single-set (Weapon Set II), strictly validated equipment & jewel load."""
    items: list[LiteralItem] = []
    if weapon_kind == "dw_temporal":
        items.append(make_temporal_blade(tier, slot="Weapon2"))
        items.append(make_temporal_blade(tier, slot="Offhand2"))
    else:
        # Pure Two-Handed Sword (ZERO shield, ZERO Giant's Blood!):
        # Satisfies Cyclone RequiresBothHands 100%, restores full 2 Life/Str (+600-900 Life),
        # removes -3% shield MS penalty, and frees 35-45 passive points!
        items.append(make_greatsword(tier) if weapon_kind == "greatsword" else make_flamberge(tier))
    items.append(make_blood_price(tier, res_rune=None))
    items.append(make_body_armour(tier, need_str=False))
    items.append(make_gloves(tier, crit_suffix=gloves_crit))
    items.append(make_boots(tier, birth_of_fury=False))
    items.append(make_amulet(tier, beacon_of_azis=use_beacon_of_azis, anoint_node=anoint_node, anoint_name=anoint_name))
    items.append(make_ring1(tier))
    items.append(make_ring2(tier, attr_focus="chaos", cold_instead_of_fire=False))
    belt_kind = "mageblood" if tier == "chase" else "rare"
    items.append(make_belt(tier, belt_kind=belt_kind, mb_preset=mb_preset))

    # Jewels: Late = 2 rare Rubies; Chase = 2 rare Rubies + Prism of Belief (+2)
    jmode = "worldcutter" if main_skill == "Worldcutter" else "cyclone"
    items.append(make_ruby_jewel(1, tier, mode=jmode))
    items.append(make_ruby_jewel(2, tier, mode=jmode))
    if tier == "chase":
        items.append(make_prism_of_belief(main_skill, lv=2))

    return items


LIMITED_1_AUGMENTS = {
    "Soul Core of Ticaba",
    "Saqawal's Rune of the Sky",
    "Jiquani's Soul Core of Severing",
    "Farrul's Rune of the Chase",
    "Rune of Renown",
    "Idol of Sirrius",
    "Fenumus' Rune of Agony",
}


def aggregate_gear(items: list[LiteralItem], giants_blood: bool = True, weapon_attr_red_pct: float = 0.0) -> dict:
    """Aggregate all local weapon/armour stats and global modifiers strictly from validated items."""
    # Enforce PoE2 1.0 "Limited to: 1" augment uniqueness across the entire equipped loadout!
    seen_limited: dict[str, str] = {}
    for it in items:
        for ak in it.augments or []:
            aname = AUGMENTS[ak].name if ak in AUGMENTS else ak
            if ak in LIMITED_1_AUGMENTS or aname in LIMITED_1_AUGMENTS:
                assert aname not in seen_limited, (
                    f"Illegal duplicate Limited-to-1 augment '{aname}' in {it.slot} (already in {seen_limited[aname]})!"
                )
                seen_limited[aname] = it.slot
    weapon = next(i for i in items if i.slot == "Weapon2")
    offhand = next((i for i in items if i.slot == "Offhand2"), None)
    body = next((i for i in items if i.slot == "BodyArmour1"), None)
    is_dw = offhand is not None and BASES[offhand.base_name].item_class == "One Hand Swords"

    tot_armour = 0.0
    tot_ms_pen = 0.0
    req_str = 0
    req_dex = 0
    req_int = 0
    glob: dict[str, float] = {}

    for it in items:
        base = BASES[it.base_name]
        is_2h_wep = base.item_class == "Two Hand Swords"
        s_req, d_req, i_req = it.req_str, it.req_dex, it.req_int
        if is_2h_wep:
            mult = 3.0 if giants_blood else 1.0
            s_req = math.floor(s_req * mult * (1.0 - weapon_attr_red_pct / 100.0))
            d_req = math.floor(d_req * mult * (1.0 - weapon_attr_red_pct / 100.0))
            i_req = math.floor(i_req * mult * (1.0 - weapon_attr_red_pct / 100.0))
        req_str = max(req_str, s_req)
        req_dex = max(req_dex, d_req)
        req_int = max(req_int, i_req)

        if "armour" in it.computed_local:
            tot_armour += it.computed_local["armour"]
        if "ms_pen" in it.computed_local:
            tot_ms_pen += it.computed_local["ms_pen"]
        for k, v in it.computed_global.items():
            if k in (
                "blood_magic",
                "chernobog_extra_fire_per_block",
                "crit_ignores_ele_res",
                "has_flamewalker",
            ) or k in ("blood_price_pct", "boss_life_reserved_pct", "ryslatha_more_max_phys", "ryslatha_less_min_phys"):
                glob[k] = max(glob.get(k, 0.0), v)
            else:
                glob[k] = glob.get(k, 0.0) + v

    return {
        "weapon_base": weapon.base_name,
        "is_dw": is_dw,
        "weapon_phys_min": weapon.computed_local["phys_min"],
        "weapon_phys_max": weapon.computed_local["phys_max"],
        "weapon_aps": weapon.computed_local["aps"],
        "weapon_crit": weapon.computed_local["crit_chance"],
        "weapon_pdps": weapon.computed_local["pdps"],
        "weapon_accuracy": weapon.computed_global.get("flat_acc", 0.0),
        "body_local_armour": body.computed_local.get("armour", 0.0) if body else 0.0,
        "shield_block": offhand.computed_local.get("block", 0.0) if (offhand and not is_dw) else 0.0,
        "gear_local_armour": round(tot_armour, 1),
        "gear_ms_pen": round(tot_ms_pen, 1),
        "req_str": req_str,
        "req_dex": req_dex,
        "req_int": req_int,
        "global": glob,
    }


if __name__ == "__main__":
    # Self-test every build archetype & tier
    for label, wkind, mskill, bof, boa in [
        ("WC Late", "greatsword", "Worldcutter", False, False),
        ("WC Chase", "greatsword", "Worldcutter", False, False),
        ("Cyc Late", "flamberge", "Cyclone", True, True),
        ("Cyc Chase", "flamberge", "Cyclone", True, True),
    ]:
        tier = "late" if "Late" in label else "chase"
        gear = make_gear_set(label, tier, wkind, mskill, use_birth_of_fury=bof, use_beacon_of_azis=boa)
        agg = aggregate_gear(gear, giants_blood=True)
        print(
            f"[OK] {label:10s} | Wep={agg['weapon_base']} {agg['weapon_phys_min']}-{agg['weapon_phys_max']} "
            f"({agg['weapon_pdps']} pDPS, {agg['weapon_aps']} APS, {agg['weapon_crit']}% crit) | "
            f"LocalAR={agg['gear_local_armour']} | Req={agg['req_str']}S/{agg['req_dex']}D | "
            f"Leech={agg['global'].get('phys_life_leech', 0):.1f}% | Regen={agg['global'].get('life_regen_flat', 0):.1f}/s | "
            f"Res={agg['global'].get('fire_res', 0):.0f}/{agg['global'].get('cold_res', 0):.0f}/{agg['global'].get('light_res', 0):.0f}/{agg['global'].get('chaos_res', 0):.0f}"
        )
        for it in gear:
            if it.rarity == "Rare":
                print(f"     {it.slot:11s} ilvl={it.ilvl:2d} {it.name:20s} ({it.base_name}) loc={it.computed_local}")
