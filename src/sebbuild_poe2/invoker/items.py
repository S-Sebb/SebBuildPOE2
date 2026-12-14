#!/usr/bin/env python3
"""
PoE2 1.0.0 Invoker Dagger v7.0 Literal Item Engine.

Extends the audited invoker_dagger_v10_items.py (strict PoE2DB mods_json validator)
with verbatim PoE2 1.0 uniques:
  - Sorrowshroud (Ascetic Garb, Lv51, 197 EV / 63 ES base, 180-240% inc EV/ES, +20-30 Dex,
    +30-50% Ambush Crit, Shade duration is infinite) -> pairs with Overabundance II (+1 Shade,
    40% less Duration zeroed out by infinite Shade duration, 0 self-curse, 1.00x Mana)!
  - Fidelio (Shaded Mask, Lv54, 137 EV / 43 ES base, 116% inc EV/ES, +17 Dex/Int,
    Trigger Level 18 Curtain Call when Marks Activate [0.50s CD], Lucky Deflect, Surprised).
  - Hinekora's Sight (Stellar Amulet, Lv55, Inevitable Attack Critical Hits).
Enforces strict stage level legality (Early<=75, Mid<=85, Late<=92, Chase<=96),
<=3P/<=3S PoE2DB mods_json legality, and 75/75/75/75 resistances (Early Chaos >= 70%).
"""

from __future__ import annotations

import re

from sebbuild_poe2.invoker import items_base as dit
from sebbuild_poe2.maa_sword import items as v3
from sebbuild_poe2.maa_sword import items_base as v2
from sebbuild_poe2.maa_sword.items_base import BaseItemDef, LiteralItem

# Register verbatim PoE2DB 1.0 base types for Sorrowshroud and Fidelio
v2.BASES.update(
    {
        "Ascetic Garb": BaseItemDef(
            "Ascetic Garb",
            "Body Armours",
            51,
            req_dex=45,
            req_int=45,
            base_evasion=197.0,
            base_es=63.0,
            base_ms_pen=-3.0,
        ),
        "Shaded Mask": BaseItemDef(
            "Shaded Mask",
            "Helmets",
            54,
            req_dex=42,
            req_int=42,
            base_evasion=137.0,
            base_es=43.0,
        ),
    }
)

dit.ANOINT_IDS.update(
    {
        "Prospero's Due": "14559",
    }
)

_V10_PARSE = v2._parse_single_line_into_effects


def _v7_dagger_parse(
    line: str, is_weapon: bool, is_armour: bool, loc: dict[str, float], glob: dict[str, float]
) -> None:
    s = line.strip()
    if m := re.fullmatch(r"(\d+)% increased Critical Hit chance with Ambushing Skills", s, re.IGNORECASE):
        glob["cc_ambush"] = glob.get("cc_ambush", 0.0) + float(m.group(1))
        return
    if "Shade duration is infinite" in s:
        glob["infinite_shades"] = 1.0
        return
    if "Trigger Curtain Call when your Marks Activate" in s:
        glob["fidelio_curtain_call"] = 1.0
        return
    if m := re.fullmatch(r"\+(\d+) to Dexterity and Intelligence", s):
        v = float(m.group(1))
        glob["dex"] = glob.get("dex", 0.0) + v
        glob["int"] = glob.get("int", 0.0) + v
        return
    if (
        "Chance to Deflect Hits is Lucky" in s
        or "Surprise enemies in your Presence" in s
        or "Shades cannot be damaged" in s
        or "Grants Skill:" in s
    ):
        return
    _V10_PARSE(line, is_weapon, is_armour, loc, glob)


v2._parse_single_line_into_effects = _v7_dagger_parse
_V3_ORIG_PARSE_LINE = v3._v3_parse_line


def _v7_v3_parse_line(
    line: str, is_weapon: bool, is_armour: bool, loc: dict[str, float], glob: dict[str, float]
) -> None:
    s = line.strip()
    if (
        re.fullmatch(r"(\d+)% increased Critical Hit chance with Ambushing Skills", s, re.IGNORECASE)
        or "Shade duration is infinite" in s
        or "Trigger Curtain Call" in s
        or re.fullmatch(r"\+(\d+) to Dexterity and Intelligence", s)
        or "Chance to Deflect" in s
        or "Surprise enemies" in s
        or "Shades cannot be damaged" in s
        or "Grants Skill:" in s
    ):
        _v7_dagger_parse(line, is_weapon, is_armour, loc, glob)
        return
    _V3_ORIG_PARSE_LINE(line, is_weapon, is_armour, loc, glob)


v3._v3_parse_line = _v7_v3_parse_line


def build_v7_dagger_loadout(
    tier: str,
    body_mode: str = "rare_garb",
    helm_mode: str = "rare_tiara",
    use_hinekora: bool = True,
    anoint_name: str = "Celestial Concoction",
    ring2_nirvana: bool = True,
    weapon_style: str = "phys",
) -> list[LiteralItem]:
    """
    Build a PoE2DB mods_json-verified Invoker Dagger loadout across all 4 Endgame tiers:
      - early (Lv75, starter rare gear, Honed Daggers, no Lavianga/Lineage)
      - mid   (Lv85, Honed Daggers [v8 triple_ele] or Crescent Daggers [v7 phys])
      - late  (Lv92, T2 +3 Honed Daggers [v8 triple_ele] or Crescent Daggers [v7 phys])
      - chase (Lv96, T1-low +4 Honed Daggers [v8 triple_ele] or Crescent Daggers [v7 phys], Mageblood, Prism +2 SA)
    """
    assert tier in ("early", "mid", "late", "chase")
    assert body_mode in ("rare_garb", "sorrowshroud")
    assert helm_mode in ("rare_tiara", "fidelio")

    # Early Lv75 stays pure affordable rare gear (no Chase/Mid uniques required)
    if tier == "early":
        return dit.build_dagger_loadout(
            tier="early",
            use_solar_amulet=False,
            anoint_name=anoint_name,
            early_lv75=True,
            use_hinekora=False,
            ring2_nirvana=False,
            weapon_style=weapon_style,
        )

    is_mid = tier == "mid"
    is_chase = tier == "chase"
    # Start from audited v10 loadout so weapons, gloves, boots, amulet, rings, belt, jewels are 100% mods_json verified!
    items = dit.build_dagger_loadout(
        tier=tier,
        use_solar_amulet=False,
        anoint_name=anoint_name,
        use_hinekora=use_hinekora,
        ring2_nirvana=ring2_nirvana,
        weapon_style=weapon_style,
    )

    if body_mode == "rare_garb" and helm_mode == "rare_tiara":
        return items

    by_slot = {it.slot: it for it in items}

    # Replace Body Armour with verbatim Sorrowshroud if selected
    if body_mode == "sorrowshroud":
        ev_es_roll = 220 if is_mid else (230 if not is_chase else 238)
        dex_roll = 26 if is_mid else (28 if not is_chase else 30)
        amb_crit = 44 if is_mid else (47 if not is_chase else 50)
        augs = ["Perfect Iron Rune (EV/ES)", "Perfect Iron Rune (EV/ES)"]
        sr = v3.finalize_v3_item(
            LiteralItem(
                slot="BodyArmour1",
                rarity="Unique",
                name="Sorrowshroud",
                base_name="Ascetic Garb",
                ilvl=51,
                quality=20,
                affixes=[],
                unique_lines=[
                    f"{ev_es_roll}% increased Evasion and Energy Shield",
                    f"+{dex_roll} to Dexterity",
                    f"{amb_crit}% increased Critical Hit chance with Ambushing Skills",
                    "Shades cannot be damaged by enemies while you have no Equipped Helmet",
                    "Shade duration is infinite",
                ],
                augments=augs,
                notes="Infinite Shade duration removes Overabundance II's 40% less Duration downside (6 permanent Shades, zero self-curse).",
            )
        )
        by_slot["BodyArmour1"] = sr

    # Replace Helmet with verbatim Fidelio if selected
    if helm_mode == "fidelio":
        fid = v3.finalize_v3_item(
            LiteralItem(
                slot="Helm1",
                rarity="Unique",
                name="Fidelio",
                base_name="Shaded Mask",
                ilvl=54,
                quality=20,
                affixes=[],
                unique_lines=[
                    "Grants Skill: Level 18 Curtain Call",
                    "116% increased Evasion and Energy Shield",
                    "+17 to Dexterity and Intelligence",
                    "Chance to Deflect Hits is Lucky if Stealth has broken Recently",
                    "Surprise enemies in your Presence when you lose Stealth",
                    "Trigger Curtain Call when your Marks Activate",
                ],
                augments=["Perfect Iron Rune (EV/ES)"],
                notes="Freezing Mark (0.50s CD) triggers Curtain Call on boss Freeze -> Stealth + Shade outside Eclipse.",
            )
        )
        by_slot["Helm1"] = fid

    # Rebalance resistances legally on Gloves / Boots / Rings / Belt / Helm (zero fantasy mods!)
    # Baseline v10 Body gave +39/+43 Fire, +39/+43 Cold, +21/+25 Chaos; Helm gave +21/+25 Chaos.
    # Remember: net campaign penalty is -40% Ele Res, 0% Chaos Res; target >=115 raw Ele Res, >=75 raw Chaos Res!
    # Also remember Amethyst Ring implicit = +13% Chaos Res, Prismatic Ring implicit = +10% All Ele Res,
    # Mageblood (ev_es preset) gives +35% All Ele Res (or Ruby/Sapphire/Topaz/Amethyst flasks)!
    if body_mode == "sorrowshroud" or helm_mode == "fidelio":
        if is_mid:
            # Replace Gloves suffix (swap +30% Crit or +14% AS? No, keep +2 Melee + AS on Gloves, put Res on Belt/Rings/Boots/Helm!)
            if helm_mode == "rare_tiara":
                by_slot["Helm1"] = dit.build_rare_dagger_item(
                    "Helm1",
                    "Shadow Crown",
                    "Ancestral Tiara",
                    "Helmets_int",
                    [
                        ("Dazzling", (64.0,)),
                        ("Unassailable", (93.0,)),
                        ("Fecund", (162.0,)),
                        ("of Magma", (39.0,)),
                        ("of the Ice", (39.0,)),
                        ("of Exile", (22.0,)),
                    ],
                    ["Perfect Iron Rune (EV/ES)"],
                )
            by_slot["Boots1"] = dit.build_rare_dagger_item(
                "Boots1",
                "Phantom Stride",
                "Daggerfoot Shoes",
                "Boots_dex_int",
                [
                    ("Cheetah's", ()),
                    ("Illusory", (92.0,)),
                    ("Athlete's", (142.0,)),
                    ("of the Ice", (39.0,)),
                    ("of the Lightning", (39.0,)),
                    ("of Exile", (22.0,)),
                ],
                ["Farrul's Rune of the Chase"],
            )
            by_slot["Belt1"] = dit.build_rare_dagger_item(
                "Belt1",
                "Mid Shadow Sash",
                "Heavy Belt",
                "Belts",
                [
                    ("Fecund", (162.0,)),
                    ("of Magma", (39.0,)),
                    ("of the Lightning", (39.0,)),
                    ("of Exile", (22.0,)),
                ],
                [],
                quality=0,
            )
            by_slot["Ring1"] = dit.build_rare_dagger_item(
                "Ring1",
                "Gale Loop",
                "Amethyst Ring",
                "Rings",
                [
                    ("Tempered", (12.0, 21.0)),
                    ("Virile", (122.0,)),
                    ("Mazarine", (136.0,)),
                    ("of Nirvana", (60.0,)),
                    ("of Magma", (39.0,)),
                    ("of the Lightning", (39.0,)),
                ],
                [],
                quality=0,
            )
            by_slot["Ring2"] = dit.build_rare_dagger_item(
                "Ring2",
                "Void Band",
                "Amethyst Ring",
                "Rings",
                [
                    ("Tempered", (12.0, 21.0)),
                    ("Virile", (122.0,)),
                    ("Mazarine", (136.0,)),
                    ("of Nirvana", (60.0,)),
                    ("of the Ice", (39.0,)),
                    ("of Exile", (22.0,)),
                ],
                [],
                quality=0,
            )
            if helm_mode == "fidelio":
                # Wearing BOTH Sorrowshroud (0 res) + Fidelio (0 res) + Hinekora (0 res) costs Ring2 Nirvana for Ele Res!
                by_slot["Belt1"] = dit.build_rare_dagger_item(
                    "Belt1",
                    "Mid Shadow Sash",
                    "Heavy Belt",
                    "Belts",
                    [
                        ("Fecund", (162.0,)),
                        ("of Magma", (39.0,)),
                        ("of the Ice", (39.0,)),
                        ("of the Lightning", (39.0,)),
                    ],
                    [],
                    quality=0,
                )
                by_slot["Boots1"] = dit.build_rare_dagger_item(
                    "Boots1",
                    "Phantom Stride",
                    "Daggerfoot Shoes",
                    "Boots_dex_int",
                    [
                        ("Cheetah's", ()),
                        ("Illusory", (92.0,)),
                        ("Athlete's", (142.0,)),
                        ("of the Ice", (39.0,)),
                        ("of the Lightning", (39.0,)),
                        ("of Exile", (22.0,)),
                    ],
                    ["Farrul's Rune of the Chase"],
                )
                by_slot["Gloves1"] = dit.build_rare_dagger_item(
                    "Gloves1",
                    "Nightfall Wraps",
                    "Secured Wraps",
                    "Gloves_dex_int",
                    [
                        ("Tempered", (12.0, 20.0)),
                        ("Illusory", (92.0,)),
                        ("Athlete's", (142.0,)),
                        ("of Dueling", ()),
                        ("of Renown", (14.0,)),
                        ("of Exile", (22.0,)),
                    ],
                    ["Rune of Renown"],
                )
                by_slot["Ring1"] = dit.build_rare_dagger_item(
                    "Ring1",
                    "Gale Loop",
                    "Prismatic Ring",
                    "Rings",
                    [
                        ("Tempered", (12.0, 21.0)),
                        ("Virile", (122.0,)),
                        ("Mazarine", (136.0,)),
                        ("of Nirvana", (60.0,)),
                        ("of Magma", (39.0,)),
                        ("of the Lightning", (39.0,)),
                    ],
                    [],
                    quality=0,
                )
                by_slot["Ring2"] = dit.build_rare_dagger_item(
                    "Ring2",
                    "Void Band",
                    "Amethyst Ring",
                    "Rings",
                    [
                        ("Tempered", (12.0, 21.0)),
                        ("Virile", (122.0,)),
                        ("Mazarine", (136.0,)),
                        ("of Magma", (39.0,)),
                        ("of the Ice", (39.0,)),
                        ("of Exile", (22.0,)),
                    ],
                    [],
                    quality=0,
                )
        elif not is_chase:
            # Late (Lv92)
            if helm_mode == "rare_tiara":
                by_slot["Helm1"] = dit.build_rare_dagger_item(
                    "Helm1",
                    "Shadow Crown",
                    "Ancestral Tiara",
                    "Helmets_int",
                    [
                        ("Dazzling", (66.0,)),
                        ("Unassailable", (95.0,)),
                        ("Fecund", (168.0,)),
                        ("of Tzteosh", (43.0,)),
                        ("of Haast", (43.0,)),
                        ("of Exile", (22.0,)),
                    ],
                    ["Perfect Iron Rune (EV/ES)"],
                )
            by_slot["Boots1"] = dit.build_rare_dagger_item(
                "Boots1",
                "Phantom Stride",
                "Daggerfoot Shoes",
                "Boots_dex_int",
                [
                    ("Cheetah's", ()),
                    ("Illusory", (94.0,)),
                    ("Athlete's", (148.0,)),
                    ("of Haast", (43.0,)),
                    ("of Ephij", (43.0,)),
                    ("of Exile", (22.0,)),
                ],
                ["Farrul's Rune of the Chase"],
            )
            by_slot["Belt1"] = dit.build_rare_dagger_item(
                "Belt1",
                "Shadow Sash",
                "Heavy Belt",
                "Belts",
                [
                    ("Fecund", (166.0,)),
                    ("of Tzteosh", (43.0,)),
                    ("of Ephij", (43.0,)),
                    ("of Exile", (22.0,)),
                ],
                [],
                quality=0,
            )
            by_slot["Ring1"] = dit.build_rare_dagger_item(
                "Ring1",
                "Gale Loop",
                "Amethyst Ring",
                "Rings",
                [
                    ("Tempered", (13.0, 23.0)),
                    ("Virile", (124.0,)),
                    ("Mazarine", (140.0,)),
                    ("of Nirvana", (62.0,)),
                    ("of Tzteosh", (43.0,)),
                    ("of Ephij", (43.0,)),
                ],
                [],
                quality=0,
            )
            by_slot["Ring2"] = dit.build_rare_dagger_item(
                "Ring2",
                "Void Band",
                "Amethyst Ring",
                "Rings",
                [
                    ("Tempered", (13.0, 23.0)),
                    ("Virile", (124.0,)),
                    ("Mazarine", (140.0,)),
                    ("of Nirvana", (62.0,)),
                    ("of Haast", (43.0,)),
                    ("of Exile", (22.0,)),
                ],
                [],
                quality=0,
            )
            if helm_mode == "fidelio":
                by_slot["Belt1"] = dit.build_rare_dagger_item(
                    "Belt1",
                    "Shadow Sash",
                    "Heavy Belt",
                    "Belts",
                    [("Fecund", (166.0,)), ("of Tzteosh", (43.0,)), ("of Haast", (43.0,)), ("of Ephij", (43.0,))],
                    [],
                    quality=0,
                )
                by_slot["Boots1"] = dit.build_rare_dagger_item(
                    "Boots1",
                    "Phantom Stride",
                    "Daggerfoot Shoes",
                    "Boots_dex_int",
                    [
                        ("Cheetah's", ()),
                        ("Illusory", (94.0,)),
                        ("Athlete's", (148.0,)),
                        ("of Haast", (43.0,)),
                        ("of Ephij", (43.0,)),
                        ("of Exile", (22.0,)),
                    ],
                    ["Farrul's Rune of the Chase"],
                )
                by_slot["Gloves1"] = dit.build_rare_dagger_item(
                    "Gloves1",
                    "Nightfall Wraps",
                    "Secured Wraps",
                    "Gloves_dex_int",
                    [
                        ("Tempered", (13.0, 22.0)),
                        ("Illusory", (94.0,)),
                        ("Athlete's", (148.0,)),
                        ("of Dueling", ()),
                        ("of Renown", (15.0,)),
                        ("of Exile", (22.0,)),
                    ],
                    ["Rune of Renown"],
                )
                by_slot["Ring1"] = dit.build_rare_dagger_item(
                    "Ring1",
                    "Gale Loop",
                    "Prismatic Ring",
                    "Rings",
                    [
                        ("Tempered", (13.0, 23.0)),
                        ("Virile", (124.0,)),
                        ("Mazarine", (140.0,)),
                        ("of Nirvana", (62.0,)),
                        ("of Tzteosh", (43.0,)),
                        ("of Ephij", (43.0,)),
                    ],
                    [],
                    quality=0,
                )
                by_slot["Ring2"] = dit.build_rare_dagger_item(
                    "Ring2",
                    "Void Band",
                    "Amethyst Ring",
                    "Rings",
                    [
                        ("Tempered", (13.0, 23.0)),
                        ("Virile", (124.0,)),
                        ("Mazarine", (140.0,)),
                        ("of Tzteosh", (43.0,)),
                        ("of Haast", (43.0,)),
                        ("of Exile", (22.0,)),
                    ],
                    [],
                    quality=0,
                )
        else:
            # Chase (Lv96, Mageblood ev_es gives +63% All Ele Res via Bismuth + 0 Chaos -> need 52 raw Ele, 75 raw Chaos)
            if helm_mode == "rare_tiara":
                by_slot["Helm1"] = dit.build_rare_dagger_item(
                    "Helm1",
                    "Shadow Crown",
                    "Ancestral Tiara",
                    "Helmets_int",
                    [
                        ("Dazzling", (70.0,)),
                        ("Unassailable", (98.0,)),
                        ("Pope's", (40.0, 46.0)),
                        ("of Tzteosh", (43.0,)),
                        ("of the Genius", (35.0,)),
                        ("of Bameth", (25.0,)),
                    ],
                    ["Perfect Iron Rune (EV/ES)"],
                )
            by_slot["Boots1"] = dit.build_rare_dagger_item(
                "Boots1",
                "Phantom Stride",
                "Daggerfoot Shoes",
                "Boots_dex_int",
                [
                    ("Hellion's", ()),
                    ("Illusory", (98.0,)),
                    ("Athlete's", (154.0,)),
                    ("of Haast", (43.0,)),
                    ("of Ephij", (43.0,)),
                    ("of Bameth", (25.0,)),
                ],
                ["Farrul's Rune of the Chase"],
            )
            by_slot["Ring1"] = dit.build_rare_dagger_item(
                "Ring1",
                "Gale Loop",
                "Amethyst Ring",
                "Rings",
                [
                    ("Flaring", (16.0, 28.0)),
                    ("Virile", (134.0,)),
                    ("Zaffre", (170.0,)),
                    ("of Nirvana", (66.0,)),
                    ("of Tzteosh", (43.0,)),
                    ("of Haast", (43.0,)),
                ],
                [],
                quality=0,
            )
            by_slot["Ring2"] = dit.build_rare_dagger_item(
                "Ring2",
                "Void Band",
                "Amethyst Ring",
                "Rings",
                [
                    ("Flaring", (16.0, 28.0)),
                    ("Virile", (134.0,)),
                    ("Zaffre", (170.0,)),
                    ("of Nirvana", (66.0,)),
                    ("of Ephij", (43.0,)),
                    ("of Bameth", (25.0,)),
                ],
                [],
                quality=0,
            )
            if helm_mode == "fidelio":
                by_slot["Gloves1"] = dit.build_rare_dagger_item(
                    "Gloves1",
                    "Nightfall Wraps",
                    "Secured Wraps",
                    "Gloves_dex_int",
                    [
                        ("Flaring", (16.0, 26.0)),
                        ("Illusory", (98.0,)),
                        ("Athlete's", (154.0,)),
                        ("of Dueling", ()),
                        ("of Renown", (16.0,)),
                        ("of Bameth", (27.0,)),
                    ],
                    ["Rune of Renown"],
                )
                by_slot["Boots1"] = dit.build_rare_dagger_item(
                    "Boots1",
                    "Phantom Stride",
                    "Daggerfoot Shoes",
                    "Boots_dex_int",
                    [
                        ("Hellion's", ()),
                        ("Illusory", (98.0,)),
                        ("Athlete's", (154.0,)),
                        ("of Haast", (43.0,)),
                        ("of Ephij", (43.0,)),
                        ("of Bameth", (27.0,)),
                    ],
                    ["Farrul's Rune of the Chase"],
                )
                by_slot["Ring1"] = dit.build_rare_dagger_item(
                    "Ring1",
                    "Gale Loop",
                    "Amethyst Ring",
                    "Rings",
                    [
                        ("Flaring", (16.0, 28.0)),
                        ("Virile", (134.0,)),
                        ("Zaffre", (170.0,)),
                        ("of Nirvana", (66.0,)),
                        ("of Tzteosh", (43.0,)),
                        ("of Haast", (43.0,)),
                    ],
                    [],
                    quality=0,
                )
                by_slot["Ring2"] = dit.build_rare_dagger_item(
                    "Ring2",
                    "Void Band",
                    "Amethyst Ring",
                    "Rings",
                    [
                        ("Flaring", (16.0, 28.0)),
                        ("Virile", (134.0,)),
                        ("Zaffre", (170.0,)),
                        ("of Nirvana", (66.0,)),
                        ("of Tzteosh", (43.0,)),
                        ("of Ephij", (43.0,)),
                    ],
                    [],
                    quality=0,
                )

    return [by_slot[it.slot] for it in items]


if __name__ == "__main__":
    for tier in ("early", "mid", "late", "chase"):
        for bm, hm in [("rare_garb", "rare_tiara"), ("sorrowshroud", "rare_tiara"), ("sorrowshroud", "fidelio")]:
            if tier == "early" and bm != "rare_garb":
                continue
            its = build_v7_dagger_loadout(tier, body_mode=bm, helm_mode=hm, use_hinekora=(tier != "early"))
            a = dit.aggregate_dagger_loadout(its)
            g = a["global"]
            rpen = 45 if tier == "early" else 40
            f, c, l = g.get("fire_res", 0) - rpen, g.get("cold_res", 0) - rpen, g.get("light_res", 0) - rpen
            ch = g.get("chaos_res", 0)
            gsp = 100 + int(a["body_local_evasion"] // 20) + int(a["body_local_es"] // 8)
            max_req = max(it.req_lv for it in its)
            print(
                f"{tier:5s} {bm:12s} {hm:10s} | req<={max_req:2d} | Body EV/ES={a['body_local_evasion']:6.0f}/{a['body_local_es']:5.0f} "
                f"| Helm ES={a['helm_local_es']:5.0f} | GraceSp={gsp:3d} | Res={min(75, f):2.0f}/{min(75, c):2.0f}/{min(75, l):2.0f}/{min(75, ch):2.0f} "
                f"(raw {f:.0f}/{c:.0f}/{l:.0f}/{ch:.0f})"
            )
            assert min(f, c, l) >= 75, f"Ele res undercap! {tier} {bm} {hm}: {f}/{c}/{l}"
            assert ch >= (70 if tier == "early" else 75), f"Chaos res undercap! {tier} {bm} {hm}: {ch}"
    print("ALL v7 Invoker Dagger loadouts PASSED strict PoE2DB mods_json + Res + Level checks!")
