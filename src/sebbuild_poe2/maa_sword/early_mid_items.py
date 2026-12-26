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
    """Genuine Lv75 Early Endgame starter gear compliant with `core.roll_policy` (generic-only rares, 0 T1, <=1 T2)."""
    early_objs: list[v2items.LiteralItem] = [
        v2items.build_rare(
            "Weapon2",
            "Starter Greatsword",
            "Greatsword",
            "Two_Hand_Swords",
            [
                ("Cruel", (142.0,)),
                ("Razor-sharp", (25.0, 44.0)),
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
                ("Virile", (130.0,)),
                ("Thickened", (74.0,)),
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
                ("Vigorous", (184.0,)),
                ("Girded", (84.0,)),
                ("Carapaced", (142.0,)),
            ],
            augments=["Greater Body Rune", "Greater Body Rune"],
            tier="early",
        ),
        v2items.build_rare(
            "Gloves1",
            "Starter Vaal Mitts",
            "Vaal Mitts",
            "Gloves_str",
            [
                ("Rotund", (112.0,)),
                ("Thickened", (74.0,)),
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
                ("Thickened", (74.0,)),
            ],
            augments=["Greater Body Rune"],
            tier="early",
        ),
        v2items.build_rare(
            "Amulet1",
            "Starter Bloodstone Pendant",
            "Bloodstone Amulet",
            "Amulets",
            [
                ("Rotund", (112.0,)),
            ],
            augments=[],
            quality=0,
            tier="early",
        ),
        v2items.build_rare(
            "Ring1",
            "Starter Iron Band",
            "Iron Ring",
            "Rings",
            [
                ("Robust", (90.0,)),
                ("Mazarine", (135.0,)),
            ],
            augments=[],
            quality=0,
            tier="early",
        ),
        v2items.build_rare(
            "Ring2",
            "Starter Ruby Band",
            "Ruby Ring",
            "Rings",
            [
                ("Robust", (90.0,)),
                ("Mazarine", (135.0,)),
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
                ("Virile", (130.0,)),
                ("Enveloped", (240.0,)),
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
    """Genuine Lv85 Mid Endgame gear compliant with `core.roll_policy` (generic-only rares, 0 T1, <=2 T2)."""
    mid_objs: list[v2items.LiteralItem] = [
        v2items.build_rare(
            "Weapon2",
            "Mid Greatsword",
            "Greatsword",
            "Two_Hand_Swords",
            [
                ("Tyrannical", (160.0,)),
                ("Tempered", (32.0, 54.0)),
                ("Polar", (66.0, 100.0)),
            ],
            augments=["Greater Iron Rune (Weapon)", "Greater Iron Rune (Weapon)"],
            tier="mid",
        ),
        v2items.make_blood_price("mid", res_rune="Greater Body Rune"),
        v2items.build_rare(
            "BodyArmour1",
            "Mid Cuirass",
            "Abyssal Cuirass",
            "Body_Armours_str",
            [
                ("Rapturous", (206.0,)),
                ("Impregnable", (95.0,)),
                ("Carapaced", (145.0,)),
            ],
            augments=["Greater Body Rune", "Greater Body Rune"],
            tier="mid",
        ),
        v2items.build_rare(
            "Gloves1",
            "Mid Massive Mitts",
            "Massive Mitts",
            "Gloves_str",
            [
                ("Virile", (132.0,)),
                ("Girded", (85.0,)),
            ],
            augments=["Greater Body Rune"],
            tier="mid",
        ),
        v2items.build_rare(
            "Boots1",
            "Mid Strider Greaves",
            "Tasalian Greaves",
            "Boots_str",
            [
                ("Cheetah's", ()),
                ("Virile", (132.0,)),
                ("Thickened", (74.0,)),
            ],
            augments=["Farrul's Rune of the Chase"],
            tier="mid",
        ),
        v3items.make_hinekoras_sight("mid", "Burning Strikes"),
        v2items.build_rare(
            "Ring1",
            "Mid Iron Band",
            "Iron Ring",
            "Rings",
            [
                ("Rotund", (112.0,)),
                ("Mazarine", (140.0,)),
            ],
            augments=[],
            quality=0,
            tier="mid",
        ),
        v2items.build_rare(
            "Ring2",
            "Mid Ruby Band",
            "Ruby Ring",
            "Rings",
            [
                ("Rotund", (112.0,)),
                ("Mazarine", (140.0,)),
            ],
            augments=[],
            quality=0,
            tier="mid",
        ),
        v2items.build_rare(
            "Belt1",
            "Mid Heavy Belt",
            "Heavy Belt",
            "Belts",
            [
                ("Athlete's", (150.0,)),
                ("Abating", (275.0,)),
            ],
            augments=[],
            quality=0,
            tier="mid",
        ),
        v2items.make_ruby_jewel(1, "late", mode="worldcutter"),
        v2items.make_ruby_jewel(2, "late", mode="worldcutter"),
    ]
    return mid_objs, _items_to_summary(mid_objs)
