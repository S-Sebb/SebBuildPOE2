"""Thin Early (Lv75) & Mid (Lv85) Master at Arms Endgame gear builders wired to `core.item_model` & `core.roll_policy`.

Legacy v1/v2 progression, travel-planner, and builder boilerplate was deleted and centralized into
`sebbuild_poe2.core.progression`, `core.gem_meta`, `core.stage_export`, and `maa_sword.builder`.
"""

from __future__ import annotations

from sebbuild_poe2.maa_sword import items as v3items
from sebbuild_poe2.maa_sword import items_base as v2items


def _items_to_summary(objs: list[v2items.LiteralItem]) -> list[dict]:
    return [
        {
            "slot": it.slot,
            "rarity": it.rarity,
            "name": it.name,
            "base": it.base_name,
            "ilvl": it.ilvl,
            "quality": it.quality,
            "lines": it.all_explicit_lines(),
            "augments": it.augments,
            "anoint_name": it.anoint_name,
            "notes": it.notes,
            "local": it.computed_local,
        }
        for it in objs
    ]


def build_early_endgame_items_and_summary(L: dict | None = None) -> tuple[list[v2items.LiteralItem], list[dict]]:
    """Genuine Lv75 Early Endgame starter gear compliant with `core.roll_policy` (0 T1, <=1 T2) & -45% Ele Res."""
    early_objs: list[v2items.LiteralItem] = [
        v2items.build_rare(
            "Weapon2",
            "Starter Greatsword",
            "Greatsword",
            "Two_Hand_Swords",
            [
                ("Cruel", (142.0,)),
                ("Razor-sharp", (25.0, 44.0)),
                ("Conqueror's", (58.0, 132.0)),
                ("of Calamity", (41.0,)),
                ("of Fury", (18.0,)),
                ("of Conflict", ()),
            ],
            augments=["Greater Iron Rune (Weapon)", "Greater Iron Rune (Weapon)"],
            tier="early",
        ),
        v2items.build_rare(
            "Helm1",
            "Starter Greathelm",
            "Fierce Greathelm",
            "Helmets_str",
            [
                ("Virile", (132.0,)),
                ("Thickened", (76.0,)),
                ("of the Volcano", (35.0,)),
                ("of the Polar Bear", (35.0,)),
                ("of Exile", (22.0,)),
            ],
            augments=["Greater Body Rune"],
            tier="early",
        ),
        v2items.build_rare(
            "BodyArmour1",
            "Starter Cuirass",
            "Abyssal Cuirass",
            "Body_Armours_str",
            [
                ("Vigorous", (186.0,)),
                ("Thickened", (76.0,)),
                ("Carapaced", (145.0,)),
                ("of the Volcano", (35.0,)),
                ("of the Maelstrom", (35.0,)),
                ("of the Troll", (11.0,)),
            ],
            augments=["Greater Body Rune", "Greater Body Rune"],
            tier="early",
        ),
        v2items.build_rare(
            "Gloves1",
            "Starter Vampire Mitts",
            "Vaal Mitts",
            "Gloves_str",
            [
                ("Rotund", (112.0,)),
                ("Razor-sharp", (9.0, 16.0)),
                ("Thickened", (76.0,)),
                ("of Combat", ()),
                ("of the Remora", (7.5,)),
                ("of Ease", (10.0,)),
            ],
            augments=["Greater Body Rune"],
            tier="early",
        ),
        v2items.build_rare(
            "Boots1",
            "Starter Strider Greaves",
            "Vaal Greaves",
            "Boots_str",
            [
                ("Cheetah's", ()),
                ("Rotund", (112.0,)),
                ("Thickened", (76.0,)),
                ("of the Polar Bear", (35.0,)),
                ("of the Maelstrom", (35.0,)),
                ("of Expulsion", (19.0,)),
            ],
            augments=["Greater Body Rune"],
            tier="early",
        ),
        v2items.build_rare(
            "Amulet1",
            "Starter Amber Pendant",
            "Amber Amulet",
            "Amulets",
            [
                ("Rotund", (112.0,)),
                ("of Dueling", ()),
                ("of the Volcano", (35.0,)),
                ("of the Polar Bear", (35.0,)),
            ],
            augments=[],
            quality=0,
            tier="early",
        ),
        v2items.build_rare(
            "Ring1",
            "Starter Bloodband",
            "Prismatic Ring",
            "Rings",
            [
                ("Razor-sharp", (10.0, 17.0)),
                ("Robust", (92.0,)),
                ("Mazarine", (135.0,)),
                ("of the Locust", (6.8,)),
                ("of the Maelstrom", (35.0,)),
                ("of Expulsion", (19.0,)),
            ],
            augments=[],
            quality=0,
            tier="early",
        ),
        v2items.build_rare(
            "Ring2",
            "Starter Leech Band",
            "Prismatic Ring",
            "Rings",
            [
                ("Razor-sharp", (9.0, 16.0)),
                ("Robust", (92.0,)),
                ("Mazarine", (135.0,)),
                ("of the Parched", (5.8,)),
                ("of the Volcano", (35.0,)),
                ("of the Polar Bear", (35.0,)),
            ],
            augments=[],
            quality=0,
            tier="early",
        ),
        v2items.build_rare(
            "Belt1",
            "Starter Heavy Belt",
            "Heavy Belt",
            "Belts",
            [
                ("Virile", (132.0,)),
                ("Gentian", (98.0,)),
                ("of the Goliath", (27.0,)),
                ("of the Volcano", (35.0,)),
                ("of the Maelstrom", (35.0,)),
            ],
            augments=[],
            quality=0,
            tier="early",
        ),
        v2items.build_rare(
            "Jewel1", "Starter Ruby #1", "Ruby", "Ruby", [("Angry", (2.0,)), ("of Raging", ())], augments=[], quality=0
        ),
        v2items.build_rare(
            "Jewel2",
            "Starter Ruby #2",
            "Ruby",
            "Ruby",
            [("Empowering", (14.0,)), ("of Potency", (14.0,))],
            augments=[],
            quality=0,
        ),
    ]
    for it in early_objs:
        assert it.req_lv <= 75, f"Early Endgame item {it.name} ({it.base_name}) requires Lv{it.req_lv} > 75!"
    return early_objs, _items_to_summary(early_objs)


def build_mid_endgame_items_and_summary(L: dict | None = None) -> tuple[list[v2items.LiteralItem], list[dict]]:
    """Genuine Lv85 Mid Endgame gear compliant with `core.roll_policy` (<=1 T1) & -45% Ele Res."""
    base_items = v3items.build_v3_loadout(
        "crit_2h",
        "armour_bp",
        "late",
        85,
        use_hinekora=True,
        anoint_name="Burning Strikes",
        prism_skill="Worldcutter",
    )
    mid_sword = v2items.build_rare(
        "Weapon2",
        "Mid Greatsword",
        "Greatsword",
        "Two_Hand_Swords",
        [
            ("Cruel", (150.0,)),
            ("Tempered", (31.0, 54.0)),
            ("Conqueror's", (62.0, 140.0)),
            ("of Ruin", (49.0,)),
            ("of Ferocity", (20.0,)),
            ("of Conflict", ()),
        ],
        augments=["Greater Iron Rune (Weapon)", "Greater Iron Rune (Weapon)"],
        tier="mid",
    )
    mid_amulet = v3items.make_hinekoras_sight("mid", "Burning Strikes")
    mid_objs = [
        mid_sword if it.slot == "Weapon2" else (mid_amulet if it.slot == "Amulet1" else it) for it in base_items
    ]
    return mid_objs, _items_to_summary(mid_objs)
