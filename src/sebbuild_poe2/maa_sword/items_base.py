"""Thin MAA item & gear-factory layer centralized onto `sebbuild_poe2.core.item_model` & `core.roll_policy`.

Preserves every public symbol used by `maa_sword`, `invoker`, `core.export_helpers`, and tests while
eliminating duplicated mod-table loaders, line parsers, local/global finalizers, and loadout aggregators.
"""

from __future__ import annotations

import functools
import json
import math
import re
from collections.abc import Collection, Sequence
from pathlib import Path

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.core import roll_policy as rp

# Re-export core item model types, registries, and builders directly (single source of truth).
DUEL_MODS_DIR = _P.MODS_DIR
REF_MODS_DIR = _P.MODS_DIR
ValidatedAffix = im.ValidatedAffix
AugmentDef = im.AugmentDef
BaseItemDef = im.BaseItemDef
LiteralItem = im.LiteralItem
BASES: dict[str, BaseItemDef] = {
    **im.BASES,
    # Verified Priority-1 GGPK PoE2 1.0 2H Sword bases (`Data/Bases/sword.lua`)
    "Corroded Longsword": BaseItemDef(
        "Corroded Longsword", "Two Hand Swords", 1, 0, 0, 0, phys_min=9.0, phys_max=14.0, base_crit=5.0, base_aps=1.30
    ),
    "Bastard Sword": BaseItemDef(
        "Bastard Sword", "Two Hand Swords", 5, 9, 8, 0, phys_min=12.0, phys_max=22.0, base_crit=5.0, base_aps=1.25
    ),
    "Vampiric Longsword": BaseItemDef(
        "Vampiric Longsword",
        "Two Hand Swords",
        9,
        14,
        11,
        0,
        phys_min=15.0,
        phys_max=25.0,
        base_crit=5.0,
        base_aps=1.25,
        implicit_lines=("Leeches 10% of Physical Damage as Life",),
        implicit_effects={"phys_life_leech": 10.0},
    ),
    "Rippled Longsword": BaseItemDef(
        "Rippled Longsword",
        "Two Hand Swords",
        16,
        21,
        16,
        0,
        phys_min=18.0,
        phys_max=38.0,
        base_crit=8.0,
        base_aps=1.25,
        implicit_lines=("Hits have 12% chance to refresh Bleeding Duration",),
    ),
    "Ritual Sword": BaseItemDef(
        "Ritual Sword",
        "Two Hand Swords",
        23,
        29,
        21,
        0,
        phys_min=26.0,
        phys_max=49.0,
        base_crit=5.0,
        base_aps=1.20,
        implicit_lines=("Breaks 12 Armour on Hit",),
    ),
    "Arced Blade": BaseItemDef(
        "Arced Blade", "Two Hand Swords", 27, 33, 24, 0, phys_min=30.0, phys_max=55.0, base_crit=5.0, base_aps=1.30
    ),
    "Flourished Longsword": BaseItemDef(
        "Flourished Longsword",
        "Two Hand Swords",
        33,
        39,
        29,
        0,
        phys_min=45.0,
        phys_max=60.0,
        base_crit=5.0,
        base_aps=1.20,
        implicit_lines=("Grants Skill: Parry",),
    ),
    "Saw Blade": BaseItemDef(
        "Saw Blade",
        "Two Hand Swords",
        37,
        44,
        32,
        0,
        phys_min=49.0,
        phys_max=73.0,
        base_crit=5.0,
        base_aps=1.15,
        implicit_lines=("Skills used while Readied have 22% increased Area of Effect",),
    ),
    # Verified Priority-1 PoE2 1.0 Two-Stone Ring base (Berek's Grip, `ModItemExclusive.lua:2044`, `poe2db.tw/us/Bereks_Grip`)
    "Two-Stone Ring": BaseItemDef(
        "Two-Stone Ring",
        "Rings",
        42,
        0,
        0,
        0,
        implicit_lines=("+14% to Cold and Lightning Resistances",),
        implicit_effects={"cold_res": 14.0, "light_res": 14.0},
    ),
    # Verified Priority-1 PoE2 1.0 Boots base (`Data/Bases/boots.lua`: Secured Leggings, Wake of Destruction)
    "Secured Leggings": BaseItemDef(
        "Secured Leggings",
        "Boots",
        16,
        14,
        0,
        14,
        base_armour=41.0,
        base_es=15.0,
    ),
    # Verified Priority-1 PoE2 1.0 Helmet base (`Data/Bases/helmet.lua`)
    "Viper Cap": BaseItemDef(
        "Viper Cap",
        "Helmets",
        38,
        0,
        54,
        0,
        base_evasion=179.0,
    ),
    "Claymore": BaseItemDef(
        "Claymore",
        "Two Hand Swords",
        51,
        59,
        42,
        0,
        phys_min=67.0,
        phys_max=91.0,
        base_crit=5.0,
        base_aps=1.20,
        implicit_lines=("Culling Strike against Unique Enemies",),
    ),
    "Twilight Longsword": BaseItemDef(
        "Twilight Longsword",
        "Two Hand Swords",
        54,
        62,
        44,
        0,
        phys_min=48.0,
        phys_max=101.0,
        base_crit=5.0,
        base_aps=1.25,
        implicit_lines=("Bejewelled",),
    ),
    "Montante": BaseItemDef(
        "Montante",
        "Two Hand Swords",
        56,
        64,
        46,
        0,
        phys_min=67.0,
        phys_max=100.0,
        base_crit=6.5,
        base_aps=1.15,
        implicit_lines=("17% increased Area of Effect for Attacks",),
        implicit_effects={"inc_aoe": 17.0},
    ),
    "Regalia Longsword": BaseItemDef(
        "Regalia Longsword",
        "Two Hand Swords",
        58,
        68,
        48,
        0,
        phys_min=63.0,
        phys_max=104.0,
        base_crit=5.0,
        base_aps=1.25,
        implicit_lines=("Purifies on Killing Blow",),
    ),
    "Dread Longsword": BaseItemDef(
        "Dread Longsword",
        "Two Hand Swords",
        61,
        75,
        53,
        0,
        phys_min=54.0,
        phys_max=112.0,
        base_crit=5.0,
        base_aps=1.20,
        implicit_lines=("Intimidate enemies in your Presence on kill",),
    ),
    "Hungering Longsword": BaseItemDef(
        "Hungering Longsword",
        "Two Hand Swords",
        67,
        78,
        56,
        0,
        phys_min=64.0,
        phys_max=107.0,
        base_crit=5.0,
        base_aps=1.25,
        implicit_lines=("Leeches 12% of Physical Damage as Life",),
        implicit_effects={"phys_life_leech": 12.0},
    ),
    "Lithe Blade": BaseItemDef(
        "Lithe Blade", "Two Hand Swords", 72, 89, 63, 0, phys_min=64.0, phys_max=118.0, base_crit=5.0, base_aps=1.30
    ),
    "Holy Longsword": BaseItemDef(
        "Holy Longsword",
        "Two Hand Swords",
        75,
        95,
        67,
        0,
        phys_min=79.0,
        phys_max=131.0,
        base_crit=5.0,
        base_aps=1.25,
        implicit_lines=("Purifies on Killing Blow",),
    ),
    "Khanda": BaseItemDef(
        "Khanda",
        "Two Hand Swords",
        77,
        100,
        71,
        0,
        phys_min=72.0,
        phys_max=133.0,
        base_crit=5.0,
        base_aps=1.20,
        implicit_lines=("Breaks 125 Armour on Hit",),
    ),
    "Tyrant Blade": BaseItemDef(
        "Tyrant Blade",
        "Two Hand Swords",
        78,
        102,
        73,
        0,
        phys_min=66.0,
        phys_max=138.0,
        base_crit=5.0,
        base_aps=1.20,
        implicit_lines=("Intimidate enemies in your Presence on kill",),
    ),
    "Balanced Longsword": BaseItemDef(
        "Balanced Longsword",
        "Two Hand Swords",
        79,
        104,
        74,
        0,
        phys_min=92.0,
        phys_max=124.0,
        base_crit=5.0,
        base_aps=1.20,
        implicit_lines=("Grants Skill: Parry",),
    ),
    # Verified Priority-1 PoE2 1.0.0c 2H Sword bases (`data/poe2db_1.0/Two_Hand_Swords.txt`)
    "Covetous Blade": BaseItemDef(
        "Covetous Blade",
        "Two Hand Swords",
        65,
        84,
        59,
        0,
        phys_min=62.0,
        phys_max=104.0,
        base_crit=5.0,
        base_aps=1.25,
        implicit_lines=("Leeches 17% of Physical Damage as Life",),
        implicit_effects={"phys_life_leech": 17.0},
    ),
    "Runemastered Vampiric Longsword": BaseItemDef(
        "Runemastered Vampiric Longsword",
        "Two Hand Swords",
        65,
        94,
        52,
        0,
        phys_min=0.0,
        phys_max=0.0,
        base_crit=7.5,
        base_aps=1.25,
        implicit_lines=("Leeches 10% of Physical Damage as Life",),
        implicit_effects={"phys_life_leech": 10.0, "base_cold_min": 91.0, "base_cold_max": 152.0},
    ),
    # Verified Priority-1 live poe2db.tw PoE2 1.0.0c Tower Shield base (`Heraldric_Tower_Shield` & `Redblade_Banner`:
    # 111 base AR, 26% base block; 80-120% inc AR at 20Q -> 239-293 AR, 20-30% inc block)
    "Heraldric Tower Shield": BaseItemDef(
        "Heraldric Tower Shield",
        "Shields",
        33,
        req_str=48,
        base_armour=111.0,
        base_block=26.0,
        base_ms_pen=-3.0,
    ),
    # Verified Priority-1 GGPK PoE2 1.0 Campaign Armour & Armour/Evasion Bases (`Data/Bases/{body,helmet,gloves,boots}.lua`)
    "Iron Cuirass": BaseItemDef("Iron Cuirass", "Body Armours", 11, req_str=21, base_armour=115.0, base_ms_pen=-5.0),
    "Steel Plate": BaseItemDef("Steel Plate", "Body Armours", 27, req_str=45, base_armour=228.0, base_ms_pen=-5.0),
    "Vaal Cuirass": BaseItemDef("Vaal Cuirass", "Body Armours", 37, req_str=60, base_armour=298.0, base_ms_pen=-5.0),
    "Chieftain Cuirass": BaseItemDef(
        "Chieftain Cuirass", "Body Armours", 50, req_str=80, base_armour=390.0, base_ms_pen=-5.0
    ),
    "Colosseum Plate": BaseItemDef(
        "Colosseum Plate", "Body Armours", 54, req_str=86, base_armour=418.0, base_ms_pen=-5.0
    ),
    "Arming Longsword": BaseItemDef(
        "Arming Longsword",
        "Two Hand Swords",
        45,
        req_str=52,
        req_dex=37,
        phys_min=46.0,
        phys_max=96.0,
        base_crit=5.0,
        base_aps=1.20,
    ),
    "Closed Helm": BaseItemDef(
        "Closed Helm", "Helmets", 45, req_str=36, req_dex=36, base_armour=128.0, base_evasion=115.0
    ),
    "Detailed Mitts": BaseItemDef("Detailed Mitts", "Gloves", 45, req_str=56, base_armour=116.0),
    "Plate Gauntlets": BaseItemDef(
        "Plate Gauntlets", "Gloves", 45, req_str=32, req_dex=32, base_armour=64.0, base_evasion=58.0
    ),
    "Reefsteel Greaves": BaseItemDef("Reefsteel Greaves", "Boots", 45, req_str=60, base_armour=174.0),
    "Covered Sabatons": BaseItemDef(
        "Covered Sabatons", "Boots", 45, req_str=34, req_dex=34, base_armour=96.0, base_evasion=86.0
    ),
    "Champion Cuirass": BaseItemDef(
        "Champion Cuirass", "Body Armours", 58, req_str=92, base_armour=446.0, base_ms_pen=-5.0
    ),
    "Glorious Plate": BaseItemDef(
        "Glorious Plate", "Body Armours", 61, req_str=113, base_armour=467.0, base_ms_pen=-5.0
    ),
    "Rogue Armour": BaseItemDef(
        "Rogue Armour",
        "Body Armours",
        11,
        req_str=13,
        req_dex=13,
        base_armour=63.0,
        base_evasion=53.0,
        base_ms_pen=-4.0,
    ),
    "Cloaked Mail": BaseItemDef(
        "Cloaked Mail",
        "Body Armours",
        26,
        req_str=25,
        req_dex=25,
        base_armour=121.0,
        base_evasion=107.0,
        base_ms_pen=-4.0,
    ),
    "Scale Mail": BaseItemDef(
        "Scale Mail",
        "Body Armours",
        37,
        req_str=34,
        req_dex=34,
        base_armour=164.0,
        base_evasion=147.0,
        base_ms_pen=-4.0,
    ),
    "Lamellar Mail": BaseItemDef(
        "Lamellar Mail",
        "Body Armours",
        54,
        req_str=48,
        req_dex=48,
        base_armour=230.0,
        base_evasion=208.0,
        base_ms_pen=-4.0,
    ),
    "Gladiator Armour": BaseItemDef(
        "Gladiator Armour",
        "Body Armours",
        58,
        req_str=51,
        req_dex=51,
        base_armour=245.0,
        base_evasion=223.0,
        base_ms_pen=-4.0,
    ),
    "Heroic Armour": BaseItemDef(
        "Heroic Armour",
        "Body Armours",
        61,
        req_str=62,
        req_dex=62,
        base_armour=257.0,
        base_evasion=234.0,
        base_ms_pen=-4.0,
    ),
    "Soldier Greathelm": BaseItemDef("Soldier Greathelm", "Helmets", 12, req_str=19, base_armour=80.0),
    "Spired Greathelm": BaseItemDef("Spired Greathelm", "Helmets", 27, req_str=40, base_armour=149.0),
    "Warrior Greathelm": BaseItemDef("Warrior Greathelm", "Helmets", 36, req_str=52, base_armour=191.0),
    "Sentinel Greathelm": BaseItemDef("Sentinel Greathelm", "Helmets", 54, req_str=77, base_armour=274.0),
    "Goliath Greathelm": BaseItemDef("Goliath Greathelm", "Helmets", 58, req_str=82, base_armour=293.0),
    "Guardian Greathelm": BaseItemDef("Guardian Greathelm", "Helmets", 61, req_str=86, base_armour=306.0),
    "Guarded Helm": BaseItemDef(
        "Guarded Helm", "Helmets", 11, req_str=11, req_dex=11, base_armour=42.0, base_evasion=34.0
    ),
    "Cowled Helm": BaseItemDef(
        "Cowled Helm", "Helmets", 26, req_str=22, req_dex=22, base_armour=80.0, base_evasion=70.0
    ),
    "Shielded Helm": BaseItemDef(
        "Shielded Helm", "Helmets", 33, req_str=27, req_dex=27, base_armour=97.0, base_evasion=87.0
    ),
    "Decorated Helm": BaseItemDef(
        "Decorated Helm", "Helmets", 54, req_str=42, req_dex=42, base_armour=151.0, base_evasion=137.0
    ),
    "Gallant Helm": BaseItemDef(
        "Gallant Helm", "Helmets", 61, req_str=48, req_dex=48, base_armour=169.0, base_evasion=153.0
    ),
    "Riveted Mitts": BaseItemDef("Riveted Mitts", "Gloves", 11, req_str=16, base_armour=38.0),
    "Bolstered Mitts": BaseItemDef("Bolstered Mitts", "Gloves", 27, req_str=35, base_armour=75.0),
    "Moulded Mitts": BaseItemDef("Moulded Mitts", "Gloves", 33, req_str=42, base_armour=89.0),
    "Titan Mitts": BaseItemDef("Titan Mitts", "Gloves", 54, req_str=67, base_armour=137.0),
    "Destroyer Mitts": BaseItemDef("Destroyer Mitts", "Gloves", 61, req_str=76, base_armour=153.0),
    "Ringmail Gauntlets": BaseItemDef(
        "Ringmail Gauntlets", "Gloves", 6, req_str=6, req_dex=6, base_armour=14.0, base_evasion=11.0
    ),
    "Layered Gauntlets": BaseItemDef(
        "Layered Gauntlets", "Gloves", 16, req_str=13, req_dex=13, base_armour=27.0, base_evasion=23.0
    ),
    "Doubled Gauntlets": BaseItemDef(
        "Doubled Gauntlets", "Gloves", 33, req_str=24, req_dex=24, base_armour=49.0, base_evasion=43.0
    ),
    "Burnished Gauntlets": BaseItemDef(
        "Burnished Gauntlets", "Gloves", 54, req_str=37, req_dex=37, base_armour=75.0, base_evasion=68.0
    ),
    "Ornate Gauntlets": BaseItemDef(
        "Ornate Gauntlets", "Gloves", 61, req_str=42, req_dex=42, base_armour=84.0, base_evasion=77.0
    ),
    "Iron Greaves": BaseItemDef("Iron Greaves", "Boots", 11, req_str=17, base_armour=57.0),
    "Trimmed Greaves": BaseItemDef("Trimmed Greaves", "Boots", 27, req_str=38, base_armour=112.0),
    "Stone Greaves": BaseItemDef("Stone Greaves", "Boots", 33, req_str=45, base_armour=133.0),
    "Monument Greaves": BaseItemDef("Monument Greaves", "Boots", 54, req_str=72, base_armour=206.0),
    "Totemic Greaves": BaseItemDef("Totemic Greaves", "Boots", 61, req_str=81, base_armour=230.0),
    "Mail Sabatons": BaseItemDef(
        "Mail Sabatons", "Boots", 6, req_str=7, req_dex=7, base_armour=22.0, base_evasion=17.0
    ),
    "Braced Sabatons": BaseItemDef(
        "Braced Sabatons", "Boots", 16, req_str=14, req_dex=14, base_armour=41.0, base_evasion=35.0
    ),
    "Stacked Sabatons": BaseItemDef(
        "Stacked Sabatons", "Boots", 33, req_str=26, req_dex=26, base_armour=73.0, base_evasion=65.0
    ),
    "Flexile Sabatons": BaseItemDef(
        "Flexile Sabatons", "Boots", 54, req_str=40, req_dex=40, base_armour=113.0, base_evasion=102.0
    ),
    "Bold Sabatons": BaseItemDef(
        "Bold Sabatons", "Boots", 61, req_str=45, req_dex=45, base_armour=126.0, base_evasion=115.0
    ),
    # Verified Priority-1 GGPK PoE2 1.0 Campaign Rings, Amulets & Belts (`Data/Bases/{ring,amulet,belt}.lua`)
    "Iron Ring": BaseItemDef(
        "Iron Ring",
        "Rings",
        1,
        implicit_lines=("Adds 1 to 4 Physical Damage to Attacks",),
        implicit_effects={"flat_phys_min": 1.0, "flat_phys_max": 4.0, "glob_phys_min": 1.0, "glob_phys_max": 4.0},
    ),
    "Ruby Ring": BaseItemDef(
        "Ruby Ring", "Rings", 8, implicit_lines=("+25% to Fire Resistance",), implicit_effects={"fire_res": 25.0}
    ),
    "Sapphire Ring": BaseItemDef(
        "Sapphire Ring", "Rings", 12, implicit_lines=("+25% to Cold Resistance",), implicit_effects={"cold_res": 25.0}
    ),
    "Topaz Ring": BaseItemDef(
        "Topaz Ring",
        "Rings",
        16,
        implicit_lines=("+25% to Lightning Resistance",),
        implicit_effects={"light_res": 25.0},
    ),
    "Azure Amulet": BaseItemDef(
        "Azure Amulet",
        "Amulets",
        1,
        implicit_lines=("25% increased Mana Regeneration Rate",),
        implicit_effects={"inc_mana_regen": 25.0},
    ),
    "Jade Amulet": BaseItemDef(
        "Jade Amulet", "Amulets", 8, implicit_lines=("+13 to Dexterity",), implicit_effects={"dex": 13.0}
    ),
    "Bloodstone Amulet": BaseItemDef(
        "Bloodstone Amulet",
        "Amulets",
        18,
        implicit_lines=("+35 to maximum Life",),
        implicit_effects={"flat_life": 35.0},
    ),
    "Enriched Bloodstone Amulet": BaseItemDef(
        "Enriched Bloodstone Amulet",
        "Amulets",
        65,
        implicit_lines=("6% increased maximum Life",),
        implicit_effects={"pct_life": 6.0},
    ),
    "Enriched Crimson Amulet": BaseItemDef(
        "Enriched Crimson Amulet",
        "Amulets",
        65,
        implicit_lines=("Regenerate 2.5% of maximum Life per second",),
        implicit_effects={"life_regen_pct": 2.5},
    ),
    "Rawhide Belt": BaseItemDef(
        "Rawhide Belt",
        "Belts",
        1,
        implicit_lines=("Has 1 Charm Slot", "35% increased Life Recovery from Flasks"),
        implicit_effects={"inc_flask_life_recovery_rate": 35.0},
    ),
    "Linen Belt": BaseItemDef(
        "Linen Belt",
        "Belts",
        1,
        implicit_lines=("Has 1 Charm Slot", "35% increased Mana Recovery from Flasks"),
        implicit_effects={"inc_flask_mana_recovery_rate": 35.0},
    ),
    "Plate Belt": BaseItemDef(
        "Plate Belt",
        "Belts",
        24,
        implicit_lines=("Has 1 Charm Slot", "+160 to Armour"),
        implicit_effects={"global_flat_ar": 160.0},
    ),
    "Double Belt": BaseItemDef(
        "Double Belt",
        "Belts",
        44,
        implicit_lines=("Has 1 Charm Slot", "25% increased Charm Charges gained"),
        implicit_effects={"charm_charges_gained_pct": 25.0},
    ),
    # Verified Priority-1 GGPK PoE2 1.0 bases for flashy/speed uniques & special Chase bases
    "Tethering Bands": BaseItemDef(
        "Tethering Bands",
        "Gloves",
        65,
        req_str=55,
        req_int=55,
        base_armour=98.0,
        base_es=27.0,
    ),
    "Ancestral Mail": BaseItemDef(
        "Ancestral Mail",
        "Body Armours",
        50,
        req_str=44,
        req_dex=44,
        base_armour=214.0,
        base_evasion=194.0,
        base_ms_pen=-4.0,
    ),
    "Warlord Cuirass": BaseItemDef(
        "Warlord Cuirass",
        "Body Armours",
        80,
        req_str=121,
        base_armour=496.0,
        base_ms_pen=-5.0,
        implicit_lines=("+25% of Armour also applies to Elemental Damage",),
        implicit_effects={"armour_to_ele": 25.0},
    ),
    "Portent Amulet": BaseItemDef(
        "Portent Amulet",
        "Amulets",
        42,
        implicit_lines=("-1 Suffix Modifier allowed", "Grants Skill: Level 11 Blink"),
        implicit_effects={"max_suffix_delta": -1.0, "free_spirit_blink": 1.0},
    ),
    "Lament Amulet": BaseItemDef(
        "Lament Amulet",
        "Amulets",
        42,
        implicit_lines=("-1 Prefix Modifier allowed", "Grants Skill: Level 11 Herald of Blood"),
        implicit_effects={"max_prefix_delta": -1.0, "free_spirit_hob": 1.0},
    ),
    "Absent Amulet": BaseItemDef(
        "Absent Amulet",
        "Amulets",
        50,
        implicit_lines=(
            "-1 Prefix Modifier allowed",
            "-1 Suffix Modifier allowed",
            "Grants Skill: Level 14 Cast on Critical",
        ),
        implicit_effects={"max_prefix_delta": -1.0, "max_suffix_delta": -1.0, "free_spirit_coc": 1.0},
    ),
}
AUGMENTS: dict[str, AugmentDef] = {
    **im.AUGMENTS,
    # Priority-1 GGPK ModRunes.lua (base lines ONLY — bonded lines inactive without Shaman/Fox Idol)
    "Quipolatl's Soul Core of Flow": AugmentDef(
        "Quipolatl's Soul Core of Flow",
        "helmet",
        "8% increased Skill Effect Duration; 8% increased Cooldown Recovery Rate",
        {"inc_cdr": 8.0, "inc_skill_dur": 8.0},
    ),
    "Ancient Rune of Blades": AugmentDef(
        "Ancient Rune of Blades",
        "sword",
        "20% reduced Movement Speed Penalty while Readied",
        {"readied_ms_pen_red": 20.0},
    ),
    "Legacy of Trampletoe": AugmentDef(
        "Legacy of Trampletoe",
        "boots",
        "Deal 10% of Overkill damage to enemies within 2 metres of the enemy killed",
        {"trampletoe_overkill_pct": 10.0, "has_legacy_trampletoe": 1.0},
    ),
    "Legacy of Foxshade": AugmentDef(
        "Legacy of Foxshade",
        "body",
        "10% increased Movement Speed when on Full Life; 100% increased Evasion Rating when on Full Life",
        {"full_life_inc_ms": 10.0, "full_life_inc_ev": 100.0},
    ),
}
load_mod_table = im.load_mod_table
make_affix = im.make_affix


def build_unique(
    slot: str,
    name: str,
    base_name: str,
    ilvl: int,
    unique_lines: Sequence[str],
    augments: Sequence[str] = (),
    quality: int = 20,
    anoint_node: str | None = None,
    anoint_name: str | None = None,
    *,
    implicit_override: Sequence[str] | None = None,
    implicit_effects_override: dict[str, float] | None = None,
    req_lv_override: int | None = None,
) -> LiteralItem:
    if (
        base_name in im.BASES
        and all(ak in im.AUGMENTS for ak in augments)
        and implicit_override is None
        and implicit_effects_override is None
        and req_lv_override is None
        and not any(
            (
                "more maximum Physical Attack Damage" in ln
                or "less minimum Physical Attack Damage" in ln
                or "Overkill damage" in ln
                or "Attribute Requirements" in ln
                or "Herald of the Royal Queen" in ln
                or "Vaal Pact" in ln
                or "Lightning Bolt" in ln
                or "Ignore Enemy Monster Lightning Resistance" in ln
                or "Bleeding Enemies you Kill" in ln
                or "Spirit Of The Boar" in ln
                or "Valako's Charge" in ln
                or "Physical damage from Hits taken as Lightning" in ln
                or "Glory per second during Life Flasks" in ln
                or "Rare monster, you gain its Modifiers" in ln
                or "seconds to Cooldown" in ln
                or "Ignited Ground" in ln
                or "Flamewalker" in ln
                or "Reveal Weaknesses" in ln
            )
            for ln in unique_lines
        )
    ):
        return im.build_unique(
            slot,
            name,
            base_name,
            ilvl,
            unique_lines,
            augments,
            quality=quality,
            anoint_node=anoint_node,
            anoint_name=anoint_name,
        )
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
            implicit_lines_override=list(implicit_override) if implicit_override is not None else None,
            implicit_effects_override=dict(implicit_effects_override)
            if implicit_effects_override is not None
            else None,
        ),
        req_lv_override=req_lv_override,
    )


LIMITED_1_AUGMENTS: set[str] = {
    "Soul Core of Ticaba",
    "Saqawal's Rune of the Sky",
    "Jiquani's Soul Core of Severing",
    "Farrul's Rune of the Chase",
    "Rune of Renown",
    "Idol of Sirrius",
    "Fenumus' Rune of Agony",
    "Quipolatl's Soul Core of Flow",
    "Ancient Rune of Blades",
    "Legacy of Trampletoe",
    "Legacy of Foxshade",
}


def _parse_single_line_into_effects(
    line: str,
    is_weapon: bool,
    is_armour: bool,
    loc: dict[str, float],
    glob: dict[str, float],
) -> None:
    """Parse one mod line via `core.item_model.parse_mod_line` plus legacy MAA unique lines."""
    s = line.strip()
    if not s:
        return
    if m := re.fullmatch(r"Gain (\d+)% of damage as Fire damage per 1% Chance to Block", s):
        glob["chernobog_extra_fire_per_block"] = float(m.group(1))
        return
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased Mana Recovery from Flasks", s):
        glob["inc_flask_mana_recovery_rate"] = glob.get("inc_flask_mana_recovery_rate", 0.0) + float(m.group(1))
        return
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased Life Recovery from Flasks", s):
        glob["inc_flask_life_recovery_rate"] = glob.get("inc_flask_life_recovery_rate", 0.0) + float(m.group(1))
        return
    if m := re.fullmatch(r"\+(\d+) to Level of all Skills", s):
        glob["all_skill_lv"] = glob.get("all_skill_lv", 0.0) + float(m.group(1))
        return
    if m := re.fullmatch(r"You lose (\d+(?:\.\d+)?)% of (?:maximum )?Energy Shield per second", s):
        glob["es_degen_pct"] = glob.get("es_degen_pct", 0.0) + float(m.group(1))
        return
    if m := re.fullmatch(r"Lose (\d+(?:\.\d+)?)% of maximum Life per second", s):
        glob["life_degen_pct"] = glob.get("life_degen_pct", 0.0) + float(m.group(1))
        return
    if s == "Life Regeneration is applied to Energy Shield instead":
        glob["life_regen_to_es"] = 1.0
        return
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased Energy Shield Recovery rate", s):
        glob["inc_es_recovery_rate"] = glob.get("inc_es_recovery_rate", 0.0) + float(m.group(1))
        return
    if m := re.fullmatch(r"\+(\d+)% to all Maximum Elemental Resistances", s):
        v = float(m.group(1))
        glob["max_fire_res"] = glob.get("max_fire_res", 0.0) + v
        glob["max_cold_res"] = glob.get("max_cold_res", 0.0) + v
        glob["max_light_res"] = glob.get("max_light_res", 0.0) + v
        return
    if m := re.fullmatch(r"\+(\d+)% to Maximum (Fire|Cold|Lightning) Resistance", s):
        k_map = {"Fire": "max_fire_res", "Cold": "max_cold_res", "Lightning": "max_light_res"}
        k = k_map[m.group(2)]
        glob[k] = glob.get(k, 0.0) + float(m.group(1))
        return
    if m := re.fullmatch(r"(\d+)% additional Physical Damage Reduction", s):
        glob["phys_dr_pct"] = glob.get("phys_dr_pct", 0.0) + float(m.group(1))
        return
    if m := re.fullmatch(r"(\d+)% more maximum Physical Attack Damage", s, re.IGNORECASE):
        glob["ryslatha_more_max_phys"] = float(m.group(1))
        return
    if m := re.fullmatch(r"(\d+)% less minimum Physical Attack Damage", s, re.IGNORECASE):
        glob["ryslatha_less_min_phys"] = float(m.group(1))
        return
    if m := re.fullmatch(r"(\d+)% increased Immobilisation Buildup", s):
        glob["immob_buildup_pct"] = glob.get("immob_buildup_pct", 0.0) + float(m.group(1))
        return
    if s == "Life Leech recovers based on your Cold damage as well as Physical damage":
        glob["cold_leech_enabled"] = 1.0
        return
    if s.startswith("Hits with this Weapon Penetrate 50% Cold Resistance against Frozen"):
        glob["cold_pen_frozen"] = 50.0
        return
    if m := re.fullmatch(r"Gain (\d+(?:\.\d+)?)% of Damage as Extra Fire Damage per Sacrificial Flame", s):
        glob["oro_extra_fire_per_flame"] = float(m.group(1))
        return
    if s.startswith("Gain 1 Frenzy Charge every 1 second while at maximum Sacrificial Flame"):
        glob["oro_frenzy_per_s"] = 1.0
        return
    if s.startswith("Hits with this Weapon have") and "Cold Damage per Player Level" in s:
        return
    if not is_weapon and (m := re.fullmatch(r"Adds (\d+(?:\.\d+)?) to (\d+(?:\.\d+)?) Fire Damage", s)):
        lo_v, hi_v = float(m.group(1)), float(m.group(2))
        glob["flat_fire_min"] = glob.get("flat_fire_min", 0.0) + lo_v
        glob["flat_fire_max"] = glob.get("flat_fire_max", 0.0) + hi_v
        glob["glob_fire_min"] = glob.get("glob_fire_min", 0.0) + lo_v
        glob["glob_fire_max"] = glob.get("glob_fire_max", 0.0) + hi_v
        return
    if any(k in s for k in ("Bejewelled", "always Ignite targets")):
        return
    if s == "Grants Skill: Level 9 Flamewalker":
        glob["has_flamewalker"] = 1.0
        return
    if m := re.fullmatch(r"\+(\d+) to Dexterity and Intelligence", s):
        v = float(m.group(1))
        glob["dex"] = glob.get("dex", 0.0) + v
        glob["int"] = glob.get("int", 0.0) + v
        return
    if m := re.fullmatch(r"\+(\d+)% to Cold and Lightning Resistances", s):
        v = float(m.group(1))
        glob["cold_res"] = glob.get("cold_res", 0.0) + v
        glob["light_res"] = glob.get("light_res", 0.0) + v
        return
    if re.fullmatch(r"Hits against you have (\d+)% reduced Critical Hit Chance while you are Chilled", s):
        return
    if m := re.fullmatch(r"\+(\d+) to Strength and Dexterity", s):
        v = float(m.group(1))
        glob["str"] = glob.get("str", 0.0) + v
        glob["dex"] = glob.get("dex", 0.0) + v
        return
    if m := re.fullmatch(r"\+(\d+) to Level of all Sword Skill Gems", s):
        glob["sword_gem_lv"] = glob.get("sword_gem_lv", 0.0) + float(m.group(1))
        return
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased Attack Speed while Leeching", s):
        glob["as_while_leeching"] = glob.get("as_while_leeching", 0.0) + float(m.group(1))
        return
    if s == "Life Leech effects are not removed when Unreserved Life is Filled":
        glob["overleech"] = 1.0
        return
    if re.fullmatch(r"Bleeding you inflict deals damage \d+% faster", s):
        return
    if s == "Can only be wielded in the Main Hand":
        glob["main_hand_only"] = 1.0
        return
    if re.fullmatch(r"\d+% increased Rarity of Items found", s):
        return
    if is_armour and (m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased Block chance", s)):
        loc["block_pct"] = loc.get("block_pct", 0.0) + float(m.group(1))
        return
    if s == "Enemies in your Presence have double Power":
        glob["double_enemy_power"] = 1.0
        return
    if s.startswith("Gain Redblade Ferocity for 8 seconds"):
        return
    if m := re.fullmatch(r"\+(\d+(?:\.\d+)?)% to maximum Block chance", s):
        glob["max_block_pct"] = glob.get("max_block_pct", 0.0) + float(m.group(1))
        return
    if s == "Wind Skills which can be boosted by Elemental Ground Surfaces count as being boosted by Shocked Ground":
        glob["wind_shocked_ground"] = 1.0
        return
    if s == "Wind Skills which can be boosted by Elemental Ground Surfaces count as being boosted by Ignited Ground":
        glob["wind_ignited_ground"] = 1.0
        return
    if s == "Wind Skills which can be boosted by Elemental Ground Surfaces have:":
        return
    if m := re.fullmatch(
        r"(\d+(?:\.\d+)?)% chance to count as being boosted by (?:Ignited|Shocked|Chilled) Ground",
        s,
    ):
        glob["wind_taming_ground_chance_pct"] = max(glob.get("wind_taming_ground_chance_pct", 0.0), float(m.group(1)))
        return
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased Damage for each type of Elemental Ailment on Enemy", s):
        glob["inc_dmg_per_ele_ailment"] = glob.get("inc_dmg_per_ele_ailment", 0.0) + float(m.group(1))
        return
    if s == "Drop Shocked Ground while moving, lasting 8 seconds":
        glob["drop_shocked_ground_moving"] = 1.0
        return
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased Armour and Energy Shield", s):
        loc["inc_armour"] = loc.get("inc_armour", 0.0) + float(m.group(1))
        loc["inc_es"] = loc.get("inc_es", 0.0) + float(m.group(1))
        return
    if m := re.fullmatch(r"Banner Skills have (\d+(?:\.\d+)?)% increased Aura Magnitudes", s):
        glob["inc_banner_aura_mag"] = glob.get("inc_banner_aura_mag", 0.0) + float(m.group(1))
        return
    if m := re.fullmatch(r"Herald Skills deal (\d+(?:\.\d+)?)% increased Damage", s):
        glob["inc_herald_dmg"] = glob.get("inc_herald_dmg", 0.0) + float(m.group(1))
        return
    if s == "Enemies in your Presence have no Elemental Resistances":
        glob["enemies_zero_ele_res"] = 1.0
        return
    if re.fullmatch(r"Grants Skill: Level \d+ Herald of (?:Ash|Ice|Thunder)", s):
        glob["coming_calamity_triherald"] = 1.0
        return
    if m := re.fullmatch(r"Require (\d+(?:\.\d+)?) fewer enemies to be Surrounded", s):
        glob["surrounded_fewer_enemies"] = max(glob.get("surrounded_fewer_enemies", 0.0), float(m.group(1)))
        return
    if s == "Grants Skill: Level 9 Herald of the Royal Queen":
        glob["has_herald_royal_queen"] = 1.0
        return
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% of Physical damage dealt by your Hits causes Blood Loss", s):
        glob["hits_blood_loss_pct"] = glob.get("hits_blood_loss_pct", 0.0) + float(m.group(1))
        return
    if s == "Vaal Pact":
        glob["has_vaal_pact"] = 1.0
        return
    if m := re.fullmatch(r"Deal (\d+(?:\.\d+)?)% of Overkill damage to enemies within 2 metres of the enemy killed", s):
        glob["trampletoe_overkill_pct"] = max(glob.get("trampletoe_overkill_pct", 0.0), float(m.group(1)))
        return
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased Attribute Requirements", s):
        loc["inc_attr_req"] = loc.get("inc_attr_req", 0.0) + float(m.group(1))
        return
    if s == "Bleeding Enemies you Kill with Hits Shatter":
        glob["venopuncture_shatter"] = 1.0
        return
    if s == "Critical Hits Ignore Enemy Monster Lightning Resistance":
        glob["crit_ignore_light_res"] = 1.0
        return
    if s in ("Grants Skill: Level 13 Lightning Bolt", "Trigger Lightning Bolt Skill on Critical Hit"):
        glob["has_choir_lightning_bolt"] = 1.0
        return
    if s == "Grants Skill: Level 15 Untether":
        glob["has_untether"] = 1.0
        return
    if s == "Reveal Weaknesses against Rare and Unique enemies":
        glob["has_masters_reach"] = 1.0
        return
    if s == "Eat a Soul when you Hit an enemy with an Open Weakness":
        glob["has_masters_reach_souleater"] = 1.0
        return
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% of damage taken from enemies with an Open Weakness Recouped as Life", s):
        glob["open_weakness_life_recoup"] = glob.get("open_weakness_life_recoup", 0.0) + float(m.group(1))
        return
    if s == "Possessed by Spirit Of The Boar":
        glob["spirit_of_the_boar"] = 1.0
        glob["extra_phys_all"] = glob.get("extra_phys_all", 0.0) + 20.0
        glob["bleed_mag_inc"] = glob.get("bleed_mag_inc", 0.0) + 50.0
        glob["boar_dr_pct"] = 8.0
        return
    if s in (
        "Cannot be Heavy Stunned while Sprinting",
        "Flammability cannot be inflicted on you",
        "50% increased Flask Charges used",
        "100% increased Flask Charges gained",
    ):
        return
    if re.fullmatch(r"\d+ to \d+ Physical Thorns damage", s):
        return
    if "Contributes to Magnitude of Chill on you" in s:
        return
    if s == "Grants Skill: Level 12 Valako's Charge":
        glob["has_valakos_charge"] = 1.0
        return
    if s == "Grants Skill: Level 11 Cast on Charm Use":
        glob["has_cast_on_charm_use"] = 1.0
        return
    if m := re.fullmatch(r"Has \+(\d+) Charm Slots?", s, re.IGNORECASE):
        glob["extra_charm_slots"] = glob.get("extra_charm_slots", 0.0) + float(m.group(1))
        return
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased Charm Charges gained", s, re.IGNORECASE):
        glob["charm_charges_gained_pct"] = glob.get("charm_charges_gained_pct", 0.0) + float(m.group(1))
        return
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% reduced Charm Effect Duration", s, re.IGNORECASE):
        glob["charm_duration_red_pct"] = glob.get("charm_duration_red_pct", 0.0) + float(m.group(1))
        return
    if s == "50% of Charges consumed by used Life Flasks are granted to your Charms":
        glob["zerphi_life_flask_to_charm_pct"] = 50.0
        return
    if s == "50% of Charges consumed by used Charms are granted to your Life Flasks":
        glob["zerphi_charm_to_life_flask_pct"] = 50.0
        return
    if s == "Corrupted Blood cannot be inflicted on you":
        glob["corrupted_blood_immune"] = 1.0
        return
    if re.fullmatch(r"\d+(?:\.\d+)?% increased Corrupted Charms effect duration", s, re.IGNORECASE):
        return
    if re.fullmatch(
        r"Skills from Corrupted Gems have \d+(?:\.\d+)?% increased Cost Efficiency during any Flask Effect",
        s,
        re.IGNORECASE,
    ):
        return
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% of Physical damage from Hits taken as Lightning damage", s, re.IGNORECASE):
        glob["phys_taken_as_light"] = glob.get("phys_taken_as_light", 0.0) + float(m.group(1))
        return
    if m := re.fullmatch(r"(-?\d+(?:\.\d+)?)% to Lightning Resistance", s):
        glob["light_res"] = glob.get("light_res", 0.0) + float(m.group(1))
        return
    if m := re.fullmatch(r"\+(\d+)% to Fire and Lightning Resistances", s):
        v = float(m.group(1))
        glob["fire_res"] = glob.get("fire_res", 0.0) + v
        glob["light_res"] = glob.get("light_res", 0.0) + v
        return
    if m := re.fullmatch(r"\+(\d+(?:\.\d+)?)% of Armour also applies to Fire Damage", s):
        glob["armour_to_fire"] = glob.get("armour_to_fire", 0.0) + float(m.group(1))
        return
    if m := re.fullmatch(r"\+(\d+(?:\.\d+)?)% of Armour also applies to Elemental Damage", s):
        glob["armour_to_ele"] = glob.get("armour_to_ele", 0.0) + float(m.group(1))
        return
    if m := re.fullmatch(r"Gain (\d+(?:\.\d+)?) Glory per second during Life Flasks", s):
        glob["meginord_glory_per_s"] = glob.get("meginord_glory_per_s", 0.0) + float(m.group(1))
        return
    if m := re.fullmatch(r"Gain (\d+(?:\.\d+)?) Rage when a Life Flask Ends if you have at least 200 Strength", s):
        glob["meginord_rage_on_flask"] = glob.get("meginord_rage_on_flask", 0.0) + float(m.group(1))
        return
    if s == "When you kill a Rare monster, you gain its Modifiers for 60 seconds":
        glob["has_headhunter"] = 1.0
        return
    if m := re.fullmatch(r"Skills have (-?\d+(?:\.\d+)?) seconds to Cooldown", s):
        glob["flat_cd_delta_s"] = glob.get("flat_cd_delta_s", 0.0) + float(m.group(1))
        return
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% of Damage taken Recouped as Life", s):
        glob["life_recoup_pct"] = glob.get("life_recoup_pct", 0.0) + float(m.group(1))
        return
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% of Damage taken Recouped as Mana", s):
        glob["mana_recoup_pct"] = glob.get("mana_recoup_pct", 0.0) + float(m.group(1))
        return
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased Critical Damage Bonus while Shocked", s):
        glob["cdb_while_shocked"] = glob.get("cdb_while_shocked", 0.0) + float(m.group(1))
        return
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased Magnitude of Bleeding you inflict", s):
        glob["bleed_mag_inc"] = glob.get("bleed_mag_inc", 0.0) + float(m.group(1))
        return
    if (m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased Armour and Energy Shield", s)) and is_armour:
        v = float(m.group(1))
        loc["ar_pct"] = loc.get("ar_pct", 0.0) + v
        loc["es_pct"] = loc.get("es_pct", 0.0) + v
        return
    if (m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased Armour and Evasion", s)) and is_armour:
        v = float(m.group(1))
        loc["ar_pct"] = loc.get("ar_pct", 0.0) + v
        loc["ev_pct"] = loc.get("ev_pct", 0.0) + v
        return
    if s in ("-1 Prefix Modifier allowed", "-1 Suffix Modifier allowed"):
        return
    if s.startswith("Grants Skill: Level "):
        return
    im.parse_mod_line(s, is_weapon, is_armour, loc, glob)


_DEFAULT_LINE_PARSER = _parse_single_line_into_effects


def finalize_item(item: LiteralItem, *, req_lv_override: int | None = None) -> LiteralItem:
    """Finalize via `core.item_model.finalize_item`, preserving custom parser extensions & MAA-local bases."""
    if (
        _parse_single_line_into_effects is _DEFAULT_LINE_PARSER
        and item.base_name in im.BASES
        and im.BASES[item.base_name] == BASES.get(item.base_name)
        and all(ak in im.AUGMENTS for ak in item.augments)
    ):
        # Fast path: handle MAA-only unique lines not in core.item_model.parse_mod_line cleanly.
        try:
            res = im.finalize_item(item, req_lv_override=req_lv_override)
            if (
                BASES[res.base_name].item_class in im.WEAPON_CLASSES
                and res.computed_global.pop("no_phys_dmg", 0.0) > 0.0
            ):
                res.computed_local["no_phys_dmg"] = 1.0
            return res
        except (ValueError, KeyError):
            pass
    base = BASES[item.base_name]
    is_weapon = base.item_class in im.WEAPON_CLASSES
    is_armour = base.item_class in im.ARMOUR_CLASSES
    imp_eff_pre = (
        item.implicit_effects_override if item.implicit_effects_override is not None else base.implicit_effects
    )
    if item.rarity == "Rare":
        p_cnt = sum(1 for a in item.affixes if a.gen == "P")
        s_cnt = sum(1 for a in item.affixes if a.gen == "S")
        max_p = (2 if base.item_class == "Jewels" else 3) + int(imp_eff_pre.get("max_prefix_delta", 0.0))
        max_s = (2 if base.item_class == "Jewels" else 3) + int(imp_eff_pre.get("max_suffix_delta", 0.0))
        if p_cnt > max_p or s_cnt > max_s:
            raise ValueError(
                f"{item.name} ({item.base_name}): illegal affix counts {p_cnt}P/{s_cnt}S (cap {max_p}P/{max_s}S)"
            )
        if base.item_class == "Jewels" and len(item.affixes) > 3:
            raise ValueError(f"Publishability rule: rare jewel {item.name} must have <= 3 mods")
        seen: set[str] = set()
        for a in item.affixes:
            for f in a.families:
                if f in seen:
                    raise ValueError(f"{item.name}: duplicate ModFamily {f!r}")
                seen.add(f)
        item.ilvl = max([base.req_lv] + [a.level for a in item.affixes])

    item.req_lv = int(req_lv_override) if req_lv_override is not None else int(base.req_lv)
    item.req_str, item.req_dex, item.req_int = int(base.req_str), int(base.req_dex), int(base.req_int)
    loc: dict[str, float] = {}
    imp_eff = item.implicit_effects_override if item.implicit_effects_override is not None else base.implicit_effects
    glob: dict[str, float] = {k: float(v) for k, v in imp_eff.items()}
    for ln in item.all_explicit_lines():
        _parse_single_line_into_effects(ln, is_weapon, is_armour, loc, glob)
    from sebbuild_poe2.core import validators as _val

    is_bejewelled = any("bejewelled" in ln.strip().lower() for ln in (*base.implicit_lines, *item.all_explicit_lines()))
    if is_bejewelled and item.augments:
        raise ValueError(
            f"{item.name} ({base.item_class}): Bejewelled items cannot gain Augment Sockets "
            f"(`Bejewelled.txt:38`, `Keywords.txt:7156-7161`; got augments={item.augments!r})"
        )
    max_sock_override = int(glob.get("augment_socket_override", 0.0))
    sock_caps = _val.get_augment_socket_caps(
        base.item_class,
        item.slot,
        explicit_socket_override=max_sock_override if max_sock_override > 0 else None,
    )
    if sock_caps is not None:
        _, _, hard_sock_cap = sock_caps
        if len(item.augments) > hard_sock_cap:
            raise ValueError(
                f"{item.name} ({base.item_class}): has {len(item.augments)} augments, exceeding socket cap {hard_sock_cap}"
            )
    additional_slot_types = im.parse_additional_augment_slot_types(item.all_explicit_lines())
    for ak in item.augments:
        if ak in im.AUGMENTS:
            im.validate_augment_slot_compatibility(
                ak,
                base.item_class,
                additional_slot_types=additional_slot_types,
                item_name=item.name,
            )
        for k, v in AUGMENTS[ak].effects.items():
            if k == "local_phys_pct":
                loc["phys_pct"] = loc.get("phys_pct", 0.0) + v
            elif (
                k in ("local_ar_pct", "local_ev_pct", "local_es_pct")
                or k.startswith("local_")
                and k.endswith(("_min", "_max"))
            ):
                loc[k[6:]] = loc.get(k[6:], 0.0) + v
            else:
                glob[k] = glob.get(k, 0.0) + v

    q_mult = 1.0 + item.quality / 100.0
    comp_loc: dict[str, float] = {}
    if is_weapon:
        if glob.pop("no_phys_dmg", 0.0) > 0.0 or loc.get("no_phys_dmg", 0.0) > 0.0:
            pmin = pmax = 0.0
            comp_loc["no_phys_dmg"] = 1.0
        else:
            pmin = (base.phys_min + loc.get("phys_min", 0.0)) * (1.0 + loc.get("phys_pct", 0.0) / 100.0) * q_mult
            pmax = (base.phys_max + loc.get("phys_max", 0.0)) * (1.0 + loc.get("phys_pct", 0.0) / 100.0) * q_mult
        base_cmin = glob.pop("base_cold_min", 0.0)
        base_cmax = glob.pop("base_cold_max", 0.0)
        cmin, cmax = base_cmin + loc.get("cold_min", 0.0), base_cmax + loc.get("cold_max", 0.0)
        fmin, fmax = loc.get("fire_min", 0.0), loc.get("fire_max", 0.0)
        lmin, lmax = loc.get("light_min", 0.0), loc.get("light_max", 0.0)
        chmin, chmax = loc.get("chaos_min", 0.0), loc.get("chaos_max", 0.0)
        aps = base.base_aps * (1.0 + loc.get("aps_pct", 0.0) / 100.0)
        crit = (base.base_crit + loc.get("crit_flat", 0.0)) * (1.0 + loc.get("crit_pct", 0.0) / 100.0)
        pdps = 0.5 * (pmin + pmax) * aps
        edps = 0.5 * (cmin + cmax + fmin + fmax + lmin + lmax) * aps
        cdps = 0.5 * (chmin + chmax) * aps
        comp_loc.update(
            {
                "phys_min": round(pmin, 1),
                "phys_max": round(pmax, 1),
                "cold_min": round(cmin, 1),
                "cold_max": round(cmax, 1),
                "fire_min": round(fmin, 1),
                "fire_max": round(fmax, 1),
                "light_min": round(lmin, 1),
                "light_max": round(lmax, 1),
                "chaos_min": round(chmin, 1),
                "chaos_max": round(chmax, 1),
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
        comp_loc.update(
            {
                "armour": round(ar, 1),
                "evasion": round(ev, 1),
                "es": round(es, 1),
                "block": round(base.base_block * (1.0 + loc.get("block_pct", 0.0) / 100.0), 1),
                "ms_pen": base.base_ms_pen,
            }
        )
    if loc.get("inc_attr_req", 0.0) > 0.0:
        req_m = 1.0 + loc["inc_attr_req"] / 100.0
        item.req_str = math.ceil(item.req_str * req_m)
        item.req_dex = math.ceil(item.req_dex * req_m)
        item.req_int = math.ceil(item.req_int * req_m)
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
    quality: int = 20,
    anoint_node: str | None = None,
    anoint_name: str | None = None,
    *,
    tier: str | None = None,
) -> LiteralItem:
    """Delegate rare item construction directly to `core.item_model.build_rare` (with optional `roll_policy` tier)."""
    if (
        _parse_single_line_into_effects is _DEFAULT_LINE_PARSER
        and base_name in im.BASES
        and im.BASES[base_name] == BASES.get(base_name)
        and all(ak in im.AUGMENTS for ak in augments)
    ):
        return im.build_rare(
            slot,
            name,
            base_name,
            table,
            affix_specs,
            augments,
            quality=quality,
            anoint_node=anoint_node,
            anoint_name=anoint_name,
            tier=tier,
        )
    tbl_data = load_mod_table(table)
    affs = []
    ranges_and_vals: list[tuple[str, list[tuple[float, float]], tuple[float, ...]]] = []
    for mname, vals in affix_specs:
        raw_html = str((tbl_data.get(mname) or {}).get("str", ""))
        eff_vals = rp.clamp_rare_affix_values(raw_html, vals, tier) if tier is not None else vals
        aff = make_affix(table, mname, eff_vals)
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


# ---------------------------------------------------------------------------
# Roll-Policy-Compliant MAA Equipment Factories (Late <= 1 T1, Chase <= 2 T1)
# ---------------------------------------------------------------------------


def make_greatsword(tier: str) -> LiteralItem:
    if tier == "late":
        # Late: max 5 mods, 0 T1 (all T2), roll <= 0.70
        specs = [
            ("Tyrannical", (162,)),
            ("Tempered", (35, 58)),
            ("Emperor's", (70, 165)),
            ("of Battle", ()),
            ("of Ruin", (52,)),
        ]
        augs = ["Greater Iron Rune (Weapon)", "Greater Iron Rune (Weapon)"]
        name = "Sovereign Cleaver"
    else:
        specs = [
            ("Merciless", (173,)),
            ("Tempered", (38, 64)),
            ("Emperor's", (72, 168)),
            ("of War", ()),
            ("of Ruin", (54,)),
            ("of Ferocity", (22,)),
        ]
        augs = ["Perfect Iron Rune (Weapon)", "Jiquani's Soul Core of Severing"]
        name = "Cataclysm Greatsword"
    return build_rare("Weapon2", name, "Greatsword", "Two_Hand_Swords", specs, augments=augs, tier=tier)


def make_flamberge(tier: str) -> LiteralItem:
    if tier == "late":
        # Late: max 5 mods, 0 T1 (all T2), roll <= 0.70
        specs = [
            ("Tyrannical", (162,)),
            ("Tempered", (35, 58)),
            ("Emperor's", (70, 165)),
            ("of Battle", ()),
            ("of Ruin", (52,)),
        ]
        augs = ["Greater Iron Rune (Weapon)", "Greater Iron Rune (Weapon)"]
        name = "Tempest Flamberge"
    else:
        specs = [
            ("Merciless", (173,)),
            ("Tempered", (38, 64)),
            ("Emperor's", (72, 168)),
            ("of War", ()),
            ("of Infamy", (25,)),
            ("of Ruin", (54,)),
        ]
        augs = ["Perfect Iron Rune (Weapon)", "Jiquani's Soul Core of Severing"]
        name = "Vortex Flamberge"
    return build_rare("Weapon2", name, "Flamberge", "Two_Hand_Swords", specs, augments=augs, tier=tier)


def make_chernobog(tier: str, storm_rune: bool = False) -> LiteralItem:
    ar_roll = 125 if tier == "late" else 140
    fres = 35 if tier == "late" else 37
    cres = 25 if tier == "late" else 27
    aug = "Perfect Storm Rune" if storm_rune else "Perfect Iron Rune (Armour)"
    return finalize_item(
        LiteralItem(
            slot="Offhand2",
            rarity="Unique",
            name="Chernobog's Pillar",
            base_name="Blacksteel Tower Shield",
            ilvl=75,
            quality=20,
            unique_lines=[
                f"{ar_roll}% increased Armour",
                "Gain 1% of damage as Fire damage per 1% Chance to Block",
                f"+{fres}% to Fire Resistance",
                f"+{cres}% to Chaos Resistance",
                "+175 to Stun Threshold",
            ],
            augments=[aug],
        )
    )


def make_blood_price(tier: str, res_rune: str | None = None) -> LiteralItem:
    """PoE2 1.0 `Blood Price` validated against `core.roll_policy`."""
    t = tier.strip().lower()
    ar_roll = {"early": 90, "mid": 92, "late": 92, "chase": 96}[t]
    life = {"early": 195, "mid": 204, "late": 204, "chase": 210}[t]
    bp_pct = {"early": 17, "mid": 18, "late": 18, "chase": 19}[t]
    errs = rp.validate_named_unique(
        "Blood Price",
        {"inc_armour": float(ar_roll), "life": float(life), "life_cost_as_phys": float(bp_pct)},
        t,
    )
    if errs:
        raise ValueError("; ".join(errs))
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
    if tier == "late":
        # Late: max 5 mods, 0 T1 (all T2), roll <= 0.70
        s_mods = [
            ("of Immortality", (30.0,)),
            ("of the Leviathan", (29,)) if need_str else ("of Magma", (39,)),
            ("of Exile", (22,)),
        ]
        specs = [("Rapturous", (210,)), ("Impregnable", (96,)), *s_mods]
        name = "Ironclad Cuirass"
    else:
        specs = [
            ("Prime", (234,)),
            ("Impenetrable", (107,)),
            ("Unmoving", (270,)),
            ("of Immortality", (32.0,)),
            ("of Magma", (40,)),
            ("of Exile", (23,)),
        ]
        name = "Citadel Cuirass"
    return build_rare(
        "BodyArmour1",
        name,
        "Abyssal Cuirass",
        "Body_Armours_str",
        specs,
        augments=["Soul Core of Ticaba", "Perfect Body Rune"],
        tier=tier,
    )


def make_temporal_blade(tier: str, slot: str = "Weapon2") -> LiteralItem:
    if tier == "late":
        specs = [
            ("Tyrannical", (162,)),
            ("Tempered", (25, 44)),
            ("Emperor's", (70, 165)),
            ("of Battle", ()),
            ("of Ruin", (52,)),
        ]
        augs = ["Greater Iron Rune (Weapon)"]
        name = "Chrono Edge" if slot == "Weapon2" else "Chrono Fang"
    else:
        specs = [
            ("Merciless", (173,)),
            ("Tempered", (28, 49)),
            ("Emperor's", (72, 168)),
            ("of War", ()),
            ("of Infamy", (25,)),
            ("of Ruin", (54,)),
        ]
        augs = ["Jiquani's Soul Core of Severing"] if slot == "Weapon2" else ["Perfect Iron Rune (Weapon)"]
        name = "Eon Blade" if slot == "Weapon2" else "Eon Edge"
    return build_rare(slot, name, "Temporal Blade", "One_Hand_Swords", specs, augments=augs, tier=tier)


def make_gloves(tier: str, crit_suffix: bool = False) -> LiteralItem:
    if tier == "late":
        # Late: max 5 mods, 0 T1 (all T2), roll <= 0.70
        s3 = ("of Calamity", (28,)) if crit_suffix else ("of Mastery", (13,))
        specs = [
            ("Virile", (135,)),
            ("Tempered", (13, 22)),
            ("of Combat", ()),
            ("of the Lamprey", (8.6,)),
            s3,
        ]
        name = "Vampire's Mitts"
    else:
        s3 = ("of Ruin", (32,)) if crit_suffix else ("of Mastery", (13,))
        specs = [
            ("Virile", (138,)),
            ("Tempered", (15, 25)),
            ("Girded", (90,)),
            ("of Dueling", ()),
            ("of the Vampire", (9.5,)),
            s3,
        ]
        name = "Bloodreaver Mitts"
    return build_rare("Gloves1", name, "Massive Mitts", "Gloves_str", specs, augments=["Idol of Sirrius"], tier=tier)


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
        # Late: max 5 mods, 0 T1 (all T2), roll <= 0.70
        specs = [
            ("Cheetah's", ()),
            ("Virile", (135,)),
            ("of the Ice", (39,)),
            ("of the Lightning", (39,)),
            ("of Exile", (22,)),
        ]
        name = "Strider's Greaves"
    else:
        specs = [
            ("Hellion's", ()),
            ("Virile", (138,)),
            ("Girded", (90,)),
            ("of the Ice", (40,)),
            ("of the Lightning", (40,)),
            ("of Bameth", (25,)),
        ]
        name = "Juggernaut Greaves"
    return build_rare(
        "Boots1", name, "Tasalian Greaves", "Boots_str", specs, augments=["Farrul's Rune of the Chase"], tier=tier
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
        # Late: max 5 mods, 0 T1 (all T2), roll <= 0.70
        specs = [
            ("Virile", (130,)),
            ("Marchioness'", (44,)),
            ("of Dueling", ()),
            ("of Ruin", (32,)),
            ("of Ferocity", (32,)),
        ]
        name = "Warlord's Talisman"
    else:
        specs = [
            ("Virile", (136,)),
            ("Countess'", (48,)),
            ("Girded", (43,)),
            ("of Battle", ()),
            ("of Ruin", (34,)),
            ("of Ferocity", (34,)),
        ]
        name = "Apex Talisman"
    return build_rare(
        "Amulet1",
        name,
        "Amber Amulet",
        "Amulets",
        specs,
        quality=0,
        anoint_node=anoint_node,
        anoint_name=anoint_name,
        tier=tier,
    )


def make_ring1(tier: str) -> LiteralItem:
    """Amethyst Ring (+11% Chaos Res): Flat Phys, Life, Phys Life Leech, Cold Res, Chaos Res."""
    if tier == "late":
        # Late: max 5 mods, 0 T1 (all T2), roll <= 0.70
        specs = [
            ("Tempered", (13, 22)),
            ("Rotund", (112,)),
            ("of the Locust", (6.7,)),
            ("of the Ice", (39,)),
            ("of Exile", (22,)),
        ]
        name = "Bloodband"
    else:
        specs = [
            ("Tempered", (15, 25)),
            ("Blasting", (23, 35)),
            ("Rotund", (118,)),
            ("of the Remora", (7.8,)),
            ("of the Ice", (40,)),
            ("of Bameth", (25,)),
        ]
        name = "Sanguine Loop"
    return build_rare("Ring1", name, "Amethyst Ring", "Rings", specs, quality=0, tier=tier)


def make_ring2(tier: str, attr_focus: str = "chaos", cold_instead_of_fire: bool = False) -> LiteralItem:
    """Amethyst Ring (+11% Chaos Res): guarantees >= 86% Blood Price Chaos Res & >= 120% raw Ele Res (-45% net)."""
    if tier == "late":
        # Late: max 5 mods, 0 T1 (all T2), roll <= 0.70
        s3 = (
            ("of Exile", (22,))
            if attr_focus == "chaos"
            else (("of the Jaguar", (29,)) if attr_focus == "dex" else ("of the Leviathan", (29,)))
        )
        res1 = ("of the Ice", (39,)) if cold_instead_of_fire else ("of Magma", (39,))
        specs = [
            ("Tempered", (13, 22)),
            ("Rotund", (112,)),
            res1,
            ("of the Lightning", (39,)),
            s3,
        ]
        name = "Stormforge Band"
    else:
        s3 = (
            ("of Bameth", (25,))
            if attr_focus == "chaos"
            else (("of the Phantom", (32,)) if attr_focus == "dex" else ("of the Titan", (32,)))
        )
        specs = [
            ("Flaring", (16, 28)),
            ("Blasting", (23, 35)),
            ("Rotund", (118,)),
            ("of Magma", (40,)),
            ("of the Lightning", (40,)),
            s3,
        ]
        name = "Empyrean Band"
    return build_rare("Ring2", name, "Amethyst Ring", "Rings", specs, quality=0, tier=tier)


def make_belt(tier: str, belt_kind: str = "rare", mb_preset: str = "crit_res") -> LiteralItem:
    """Belt factory delegating MAA Mageblood to `core.item_model.make_mageblood` (<=40% dup, <=2 Charm slots)."""
    if belt_kind == "mageblood":
        if mb_preset == "ev_es":
            # Temporary compatibility shim for pre-PR#20 invoker/items_base.py (legacy ev_es Mageblood lines).
            return build_unique(
                "Belt1",
                "Mageblood",
                "Utility Belt",
                75,
                [
                    "Has 3 Charm Slots",
                    "All Mage's Legacies have 40% increased effect per duplicate Mage's Legacy you have",
                    "Mageblood Legacy (2x Diamond): +105% increased Critical Hit Chance",
                    "Mageblood Legacy (Quicksilver): +42% increased Movement Speed",
                    "Mageblood Legacy (Bismuth): +63% to all Elemental Resistances",
                ],
                quality=0,
                notes="2x Diamond + 1x Quicksilver + 1x Bismuth at realistic 40% duplicate roll (1.4x effect on all 3).",
            )
        valid_preset = mb_preset if mb_preset in ("crit_res", "speed_res", "crit_speed") else "crit_res"
        return im.make_mageblood(tier="chase", duplicate_effect=40, charm_slots=2, preset=valid_preset)
    if belt_kind == "ryslatha":
        return finalize_item(
            LiteralItem(
                slot="Belt1",
                rarity="Unique",
                name="Ryslatha's Coil",
                base_name="Ornate Belt",
                ilvl=75,
                quality=0,
                unique_lines=[
                    "Has 2 Charm Slots",
                    "+90 to maximum Life",
                    "40% increased Flask Life Recovery rate",
                    "36% more maximum Physical Attack Damage",
                    "30% less minimum Physical Attack Damage",
                ],
            )
        )
    if tier == "late":
        # Late: max 5 mods, 0 T1 (all T2), roll <= 0.70
        specs = [
            ("Athlete's", (152,)),
            ("Abating", (282,)),
            ("of Magma", (39,)),
            ("of the Ice", (39,)),
            ("of the Lightning", (39,)),
        ]
        name = "Titan's Clasp"
    else:
        specs = [
            ("Fecund", (168,)),
            ("Abating", (300,)),
            ("of the Ice", (40,)),
            ("of the Lightning", (40,)),
            ("of the Gods", (35,)),
        ]
        name = "Colossus Clasp"
    return build_rare("Belt1", name, "Heavy Belt", "Belts", specs, quality=0, tier=tier)


def make_ruby_jewel(idx: int, tier: str, mode: str = "worldcutter") -> LiteralItem:
    """Strictly legal <=3-mod Ruby jewels from Ruby.json (roll positions within `core.roll_policy`)."""
    if tier == "late":
        if idx == 1:
            specs = [("Angry", (2,)), ("of Raging", ()), ("of Frenzy", (10,))]
        elif mode == "worldcutter":
            specs = [("Empowering", (15,)), ("of Potency", (15,))]
        else:
            specs = [("Clashing", (10,)), ("of Potency", (15,))]
    else:
        if idx == 1:
            specs = [("Angry", (2,)), ("of Raging", ()), ("of Frenzy", (10,))]
        elif mode == "worldcutter":
            specs = [("Angry", (2,)), ("Empowering", (16,)), ("of Potency", (16,))]
        else:
            specs = [("Angry", (2,)), ("Clashing", (11,)), ("of Potency", (16,))]
    return build_rare(f"Jewel{idx}", f"Crimson Shard {idx}", "Ruby", "Ruby", specs, quality=0)


def make_prism_of_belief(skill_name: str, lv: int = 2, tier: str = "chase") -> LiteralItem:
    errs = rp.validate_prism_of_belief(lv, tier)
    if errs:
        raise ValueError("; ".join(errs))
    return build_unique(
        "Jewel3",
        "Prism of Belief",
        "Diamond",
        80,
        [f"+{lv} to Level of all {skill_name} Skills", "Corrupted"],
        quality=0,
    )


def make_gear_set(
    build_key: str,
    tier: str,
    weapon_kind: str,
    main_skill: str,
    use_birth_of_fury: bool = False,
    use_beacon_of_azis: bool = False,
    mb_preset: str = "crit_res",
    gloves_crit: bool = False,
    ring2_dex: bool = False,
    anoint_node: str = "47316",
    anoint_name: str = "Goring",
) -> list[LiteralItem]:
    """Assemble a complete, roll-policy-compliant, -45%-Ele-Res & >=86%-Chaos-Res gear set."""
    items: list[LiteralItem] = []
    if weapon_kind == "dw_temporal":
        items.append(make_temporal_blade(tier, slot="Weapon2"))
        items.append(make_temporal_blade(tier, slot="Offhand2"))
    else:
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

    jmode = "worldcutter" if main_skill == "Worldcutter" else "cyclone"
    items.append(make_ruby_jewel(1, tier, mode=jmode))
    items.append(make_ruby_jewel(2, tier, mode=jmode))
    if tier == "chase":
        items.append(make_prism_of_belief(main_skill, lv=2, tier="chase"))
    return items


def _augment_global_from_special_lines(active_items: Sequence[LiteralItem], glob: dict[str, float]) -> None:
    """Ensure explicit special-variant / Soul Tether lines missed by core.item_model are ALWAYS extracted cleanly."""
    for it in active_items:
        for raw_ln in it.all_explicit_lines():
            ln_s = raw_ln.strip()
            if (
                "es_degen_pct" not in it.computed_global
                and "es_degen_pct_per_sec" not in it.computed_global
                and (m_ed := re.fullmatch(r"You lose (\d+(?:\.\d+)?)% of (?:maximum )?Energy Shield per second", ln_s))
            ):
                glob["es_degen_pct"] = glob.get("es_degen_pct", 0.0) + float(m_ed.group(1))
            if "life_degen_pct" not in it.computed_global and (
                m_ld := re.fullmatch(r"Lose (\d+(?:\.\d+)?)% of maximum Life per second", ln_s)
            ):
                glob["life_degen_pct"] = glob.get("life_degen_pct", 0.0) + float(m_ld.group(1))
            if (
                "life_regen_to_es" not in it.computed_global
                and ln_s == "Life Regeneration is applied to Energy Shield instead"
            ):
                glob["life_regen_to_es"] = 1.0
            if "inc_es_recovery_rate" not in it.computed_global and (
                m_er := re.fullmatch(r"(\d+(?:\.\d+)?)% increased Energy Shield Recovery rate", ln_s)
            ):
                glob["inc_es_recovery_rate"] = glob.get("inc_es_recovery_rate", 0.0) + float(m_er.group(1))
            if (
                "all_skill_lv" not in it.computed_global
                and "all_gem_lv" not in it.computed_global
                and (m_as := re.fullmatch(r"\+(\d+) to Level of all Skills", ln_s))
            ):
                glob["all_skill_lv"] = glob.get("all_skill_lv", 0.0) + float(m_as.group(1))
            if "phys_dr_pct" not in it.computed_global and (
                m_pdr := re.fullmatch(r"(\d+(?:\.\d+)?)% additional Physical Damage Reduction", ln_s)
            ):
                glob["phys_dr_pct"] = glob.get("phys_dr_pct", 0.0) + float(m_pdr.group(1))
            if (
                "wind_shocked_ground" not in it.computed_global
                and ln_s
                == "Wind Skills which can be boosted by Elemental Ground Surfaces count as being boosted by Shocked Ground"
            ):
                glob["wind_shocked_ground"] = 1.0
            if "sword_gem_lv" not in it.computed_global and (
                m_sw := re.fullmatch(r"\+(\d+) to Level of all Sword Skill Gems", ln_s)
            ):
                glob["sword_gem_lv"] = glob.get("sword_gem_lv", 0.0) + float(m_sw.group(1))
            if "as_while_leeching" not in it.computed_global and (
                m_asl := re.fullmatch(r"(\d+(?:\.\d+)?)% increased Attack Speed while Leeching", ln_s)
            ):
                glob["as_while_leeching"] = glob.get("as_while_leeching", 0.0) + float(m_asl.group(1))
            if (
                "overleech" not in it.computed_global
                and ln_s == "Life Leech effects are not removed when Unreserved Life is Filled"
            ):
                glob["overleech"] = 1.0
            if (
                "cold_leech_enabled" not in it.computed_global
                and ln_s == "Life Leech recovers based on your Cold damage as well as Physical damage"
            ):
                glob["cold_leech_enabled"] = 1.0
            if "oro_extra_fire_per_flame" not in it.computed_global and (
                m_oro := re.fullmatch(
                    r"Gain (\d+(?:\.\d+)?)% of Damage as Extra Fire Damage per Sacrificial Flame", ln_s
                )
            ):
                glob["oro_extra_fire_per_flame"] = max(glob.get("oro_extra_fire_per_flame", 0.0), float(m_oro.group(1)))
            if "main_hand_only" not in it.computed_global and ln_s == "Can only be wielded in the Main Hand":
                glob["main_hand_only"] = 1.0
            if "double_enemy_power" not in it.computed_global and ln_s == "Enemies in your Presence have double Power":
                glob["double_enemy_power"] = 1.0
            if "max_block_pct" not in it.computed_global and (
                m_mb := re.fullmatch(r"\+(\d+(?:\.\d+)?)% to maximum Block chance", ln_s)
            ):
                glob["max_block_pct"] = glob.get("max_block_pct", 0.0) + float(m_mb.group(1))


# Obtainability rule: a unique with no market price and no verified drop source is unobtainable by default.
UNOBTAINABLE_UNIQUES: frozenset[str] = frozenset({"Echo of Kalandra"})
VERIFIED_DROP_SOURCE_UNIQUES: frozenset[str] = frozenset()

_NON_STACKING_UNIQUE_GLOBAL_KEYS: frozenset[str] = frozenset(
    {
        "cannot_be_blinded",
        "inevitable_attack_crits",
        "blood_magic",
        "soul_tether",
        "life_regen_to_es",
        "crit_ignores_ele_res",
        "boss_life_reserved_pct",
        "cold_leech_enabled",
        "cold_pen_frozen",
        "oro_extra_fire_per_flame",
        "oro_frenzy_per_s",
        "overleech",
        "main_hand_only",
        "double_enemy_power",
    }
)


@functools.lru_cache(maxsize=1)
def load_market_priced_uniques() -> frozenset[str]:
    """Return unique item names with a positive market price and listing count in the committed snapshot."""
    p = Path(_P.REPO_ROOT) / "data" / "poe2db_1.0" / "special_variant_market_2026-12-16.json"
    if not p.exists():
        p = Path(__file__).resolve().parents[3] / "data" / "poe2db_1.0" / "special_variant_market_2026-12-16.json"
    if not p.exists():
        return frozenset()
    data = json.loads(p.read_text(encoding="utf-8"))
    bu = data.get("base_uniques") or {}
    return frozenset(
        str(nm)
        for nm, row in bu.items()
        if isinstance(row, dict) and row.get("price_div") is not None and int(row.get("listing_count", 0)) > 0
    )


def is_unique_obtainable(
    name: str,
    *,
    market_uniques: Collection[str] | None = None,
    verified_drop_sources: Collection[str] = VERIFIED_DROP_SOURCE_UNIQUES,
) -> bool:
    """True iff `name` is not explicitly unobtainable and has a market price or a verified drop source."""
    if name in UNOBTAINABLE_UNIQUES:
        return False
    if name in verified_drop_sources:
        return True
    eff_market = load_market_priced_uniques() if market_uniques is None else market_uniques
    return name in eff_market


def assert_unique_obtainable(
    name: str,
    *,
    market_uniques: Collection[str] | None = None,
    verified_drop_sources: Collection[str] = VERIFIED_DROP_SOURCE_UNIQUES,
) -> None:
    """Raise ValueError if `name` is unobtainable (no market price and no verified drop source)."""
    if not is_unique_obtainable(name, market_uniques=market_uniques, verified_drop_sources=verified_drop_sources):
        raise ValueError(
            f"Unique item {name!r} is unobtainable by default (no market price in committed snapshot and no verified drop source)."
        )


def _weapon_local_with_flags(w: LiteralItem | None) -> dict[str, float]:
    """Return a weapon's local stat dict, propagating local-only weapon flags stored in `computed_global`."""
    if w is None or BASES[w.base_name].item_class not in im.WEAPON_CLASSES:
        return {}
    loc = dict(w.computed_local)
    if float(w.computed_global.get("no_phys_dmg", 0.0)) > 0.0:
        loc["no_phys_dmg"] = 1.0
    for lk in ("phys_life_leech", "phys_mana_leech"):
        lv = float(w.computed_global.get(lk, 0.0))
        if lv > 0.0:
            loc[lk] = lv
    return loc


def _extract_hand_leech(
    active_items: Sequence[LiteralItem],
    mh: LiteralItem | None,
    oh: LiteralItem | None,
) -> dict[str, float]:
    """Expose per-hand weapon-local leech rates alongside non-weapon global leech (`Oros_Sacrifice` / `Agnar`)."""
    mh_is_wep = mh is not None and BASES[mh.base_name].item_class in im.WEAPON_CLASSES
    oh_is_wep = oh is not None and BASES[oh.base_name].item_class in im.WEAPON_CLASSES
    wep_slots = {w.slot for w, ok in ((mh, mh_is_wep), (oh, oh_is_wep)) if ok and w is not None}
    out: dict[str, float] = {}
    for lk in ("phys_life_leech", "phys_mana_leech"):
        non_wep = sum(float(it.computed_global.get(lk, 0.0)) for it in active_items if it.slot not in wep_slots)
        mh_v = float(mh.computed_global.get(lk, 0.0)) if (mh_is_wep and mh is not None) else 0.0
        oh_v = float(oh.computed_global.get(lk, 0.0)) if (oh_is_wep and oh is not None) else 0.0
        out[f"non_wep_{lk}"] = round(non_wep, 4)
        out[f"mh_{lk}"] = round(mh_v, 4)
        out[f"oh_{lk}"] = round(oh_v, 4)
    return out


def _normalize_dw_globals(
    active_items: Sequence[LiteralItem],
    active_weapons: Sequence[LiteralItem],
    g_out: dict[str, float],
) -> None:
    """Prevent dual-wielding from double-counting boolean unique flags or leaking weapon-local mods globally."""
    wep_slots = {w.slot for w in active_weapons}
    # `no_phys_dmg` on a weapon is local (`Oros_Sacrifice.txt:472-487`); keep only non-weapon `no_phys_dmg` in `g_out`.
    if "no_phys_dmg" in g_out:
        non_wep_np = max(
            (float(it.computed_global.get("no_phys_dmg", 0.0)) for it in active_items if it.slot not in wep_slots),
            default=0.0,
        )
        if non_wep_np > 0.0:
            g_out["no_phys_dmg"] = non_wep_np
        else:
            del g_out["no_phys_dmg"]
    for k in _NON_STACKING_UNIQUE_GLOBAL_KEYS:
        if k in g_out:
            max_v = max((float(it.computed_global.get(k, 0.0)) for it in active_items), default=0.0)
            if max_v > 0.0:
                g_out[k] = max_v
    # Store nominal unweighted reference `non_wep + avg_wep` for scalar callers (exact when both weapons share the same
    # leech rate); mixed-DW callers (`engine.py`) resolve exact per-hand leech via `mh_*`/`oh_*`/`non_wep_*` fields.
    if len(active_weapons) > 1:
        n_w = float(len(active_weapons))
        for lk in ("phys_life_leech", "phys_mana_leech"):
            non_wep = sum(float(it.computed_global.get(lk, 0.0)) for it in active_items if it.slot not in wep_slots)
            avg_wep = sum(float(w.computed_global.get(lk, 0.0)) for w in active_weapons) / n_w
            g_out[lk] = round(non_wep + avg_wep, 4)


def aggregate_gear(items: list[LiteralItem], giants_blood: bool = True, weapon_attr_red_pct: float = 0.0) -> dict:
    """Aggregate gear stats directly via `core.item_model.aggregate_loadout` (returns legacy dict schema)."""
    # Preserve strict Limited-to-1 augment uniqueness check across all equipped slots.
    seen_limited: dict[str, str] = {}
    for it in items:
        if it.slot in ("Weapon3", "Offhand3"):
            continue
        for ak in it.augments or []:
            aname = AUGMENTS[ak].name if ak in AUGMENTS else ak
            if ak in LIMITED_1_AUGMENTS or aname in LIMITED_1_AUGMENTS:
                assert aname not in seen_limited, (
                    f"Illegal duplicate Limited-to-1 augment '{aname}' in {it.slot} (already in {seen_limited[aname]})!"
                )
                seen_limited[aname] = it.slot

    if all(it.base_name in im.BASES for it in items):
        agg = im.aggregate_loadout(
            items,
            weapon_set=2,
            giants_blood=giants_blood,
            weapon_attr_red_pct=weapon_attr_red_pct,
            enforce_limited_augments=True,
        )
        weapon = next((i for i in items if i.slot == "Weapon2"), next(i for i in items if i.slot.startswith("Weapon")))
        req_str, req_dex, req_int = agg.req_str, agg.req_dex, agg.req_int
        if giants_blood:
            for it in items:
                base = BASES.get(it.base_name)
                if base is not None and base.item_class == "Two Hand Swords":
                    mult = 3.0 * (1.0 - weapon_attr_red_pct / 100.0)
                    req_str = max(req_str, math.floor(it.req_str * mult))
                    req_dex = max(req_dex, math.floor(it.req_dex * mult))
                    req_int = max(req_int, math.floor(it.req_int * mult))
        g_out = dict(agg.global_stats)
        by_slot_m = {it.slot: it for it in items}
        mh_m = by_slot_m.get("Weapon2") or by_slot_m.get("Weapon1")
        oh_m = by_slot_m.get("Offhand2") if "Weapon2" in by_slot_m else by_slot_m.get("Offhand1")
        inactive_m = ({"Weapon1", "Offhand1"} if "Weapon2" in by_slot_m else set()) | {"Weapon3", "Offhand3"}
        active_items_m = [it for it in items if it.slot not in inactive_m]
        active_weps_m = [
            w for w in (mh_m, oh_m) if w is not None and BASES[w.base_name].item_class in im.WEAPON_CLASSES
        ]
        _augment_global_from_special_lines(active_items_m, g_out)
        _normalize_dw_globals(active_items_m, active_weps_m, g_out)
        return {
            "weapon_base": weapon.base_name,
            "is_dw": agg.is_dual_wield,
            "mh_local": _weapon_local_with_flags(mh_m),
            "oh_local": _weapon_local_with_flags(oh_m),
            **_extract_hand_leech(active_items_m, mh_m, oh_m),
            "weapon_phys_min": agg.weapon_phys_min,
            "weapon_phys_max": agg.weapon_phys_max,
            "weapon_cold_min": agg.weapon_cold_min,
            "weapon_cold_max": agg.weapon_cold_max,
            "weapon_fire_min": agg.weapon_fire_min,
            "weapon_fire_max": agg.weapon_fire_max,
            "weapon_light_min": agg.weapon_light_min,
            "weapon_light_max": agg.weapon_light_max,
            "weapon_chaos_min": agg.weapon_chaos_min,
            "weapon_chaos_max": agg.weapon_chaos_max,
            "weapon_aps": agg.weapon_aps,
            "weapon_crit": agg.weapon_crit,
            "weapon_pdps": agg.weapon_pdps,
            "weapon_accuracy": weapon.computed_global.get("flat_acc", 0.0),
            "body_local_armour": agg.body_local_armour,
            "shield_block": agg.shield_block,
            "gear_local_armour": agg.gear_local_armour,
            "gear_local_evasion": agg.gear_local_evasion,
            "gear_local_es": agg.gear_local_es,
            "body_local_evasion": agg.body_local_evasion,
            "body_local_es": agg.body_local_es,
            "helm_local_es": agg.helm_local_es,
            "gear_ms_pen": agg.gear_ms_pen,
            "req_str": req_str,
            "req_dex": req_dex,
            "req_int": req_int,
            "global": g_out,
        }

    # Local MAA_BASES aggregation path (mirrors `core.item_model.aggregate_loadout` exactly for MAA-local 2H Sword bases)
    by_slot = {it.slot: it for it in items}
    mh = by_slot.get("Weapon2") or by_slot.get("Weapon1")
    oh = by_slot.get("Offhand2") if "Weapon2" in by_slot else by_slot.get("Offhand1")
    inactive_slots = ({"Weapon1", "Offhand1"} if "Weapon2" in by_slot else set()) | {"Weapon3", "Offhand3"}
    active_items = [it for it in items if it.slot not in inactive_slots]
    is_dw = bool(
        mh is not None
        and oh is not None
        and BASES[mh.base_name].item_class in im.WEAPON_CLASSES
        and BASES[oh.base_name].item_class in im.WEAPON_CLASSES
    )
    active_weapons = [w for w in (mh, oh) if w is not None and BASES[w.base_name].item_class in im.WEAPON_CLASSES]
    n_w = max(1, len(active_weapons))

    def _wavg(k: str, default: float = 0.0) -> float:
        return sum(w.computed_local.get(k, 0.0) for w in active_weapons) / n_w if active_weapons else default

    tot_ar = tot_ev = tot_es = tot_ms_pen = 0.0
    body_ar = body_ev = body_es = helm_es = shield_blk = 0.0
    req_str = req_dex = req_int = 0
    glob: dict[str, float] = {}
    _max_merge = {
        "cannot_be_blinded",
        "inevitable_attack_crits",
        "blood_magic",
        "soul_tether",
        "life_regen_to_es",
        "crit_ignores_ele_res",
        "boss_life_reserved_pct",
    }
    for it in active_items:
        base = BASES[it.base_name]
        s_req, d_req, i_req = it.req_str, it.req_dex, it.req_int
        if base.item_class in ("Two Hand Swords", "Two Hand Axes", "Two Hand Maces"):
            mult = 3.0 if giants_blood else 1.0
            scale = max(0.0, 1.0 - weapon_attr_red_pct / 100.0)
            s_req = math.floor(s_req * mult * scale)
            d_req = math.floor(d_req * mult * scale)
            i_req = math.floor(i_req * mult * scale)
        req_str = max(req_str, int(s_req))
        req_dex = max(req_dex, int(d_req))
        req_int = max(req_int, int(i_req))
        if base.item_class in im.ARMOUR_CLASSES:
            ar = it.computed_local.get("armour", 0.0)
            ev = it.computed_local.get("evasion", 0.0)
            es = it.computed_local.get("es", 0.0)
            tot_ar += ar
            tot_ev += ev
            tot_es += es
            tot_ms_pen += it.computed_local.get("ms_pen", 0.0)
            if it.slot == "BodyArmour1":
                body_ar, body_ev, body_es = ar, ev, es
            elif it.slot == "Helm1":
                helm_es = es
            elif base.item_class == "Shields":
                shield_blk = it.computed_local.get("block", 0.0)
        for k, v in it.computed_global.items():
            if k in _max_merge:
                glob[k] = max(glob.get(k, 0.0), float(v))
            else:
                glob[k] = glob.get(k, 0.0) + float(v)
    _augment_global_from_special_lines(active_items, glob)
    _normalize_dw_globals(active_items, active_weapons, glob)
    weapon = active_weapons[0]
    return {
        "weapon_base": weapon.base_name,
        "is_dw": is_dw,
        "mh_local": _weapon_local_with_flags(mh),
        "oh_local": _weapon_local_with_flags(oh),
        **_extract_hand_leech(active_items, mh, oh),
        "weapon_phys_min": round(_wavg("phys_min"), 1),
        "weapon_phys_max": round(_wavg("phys_max"), 1),
        "weapon_cold_min": round(_wavg("cold_min"), 1),
        "weapon_cold_max": round(_wavg("cold_max"), 1),
        "weapon_fire_min": round(_wavg("fire_min"), 1),
        "weapon_fire_max": round(_wavg("fire_max"), 1),
        "weapon_light_min": round(_wavg("light_min"), 1),
        "weapon_light_max": round(_wavg("light_max"), 1),
        "weapon_chaos_min": round(_wavg("chaos_min"), 1),
        "weapon_chaos_max": round(_wavg("chaos_max"), 1),
        "weapon_aps": round(_wavg("aps", 1.0), 3),
        "weapon_crit": round(_wavg("crit_chance", 5.0), 2),
        "weapon_pdps": round(_wavg("pdps"), 1),
        "weapon_accuracy": weapon.computed_global.get("flat_acc", 0.0),
        "body_local_armour": round(body_ar, 1),
        "shield_block": round(shield_blk, 1),
        "gear_local_armour": round(tot_ar, 1),
        "gear_local_evasion": round(tot_ev, 1),
        "gear_local_es": round(tot_es, 1),
        "body_local_evasion": round(body_ev, 1),
        "body_local_es": round(body_es, 1),
        "helm_local_es": round(helm_es, 1),
        "gear_ms_pen": round(tot_ms_pen, 1),
        "req_str": req_str,
        "req_dex": req_dex,
        "req_int": req_int,
        "global": glob,
    }
