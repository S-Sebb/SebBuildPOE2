"""Thin Master at Arms tier-item assembly & support configs wired directly to `core.item_model`, `core.mechanics` & `core.roll_policy`."""

from __future__ import annotations

import dataclasses

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.maa_sword import early_mid_items as bmaa
from sebbuild_poe2.maa_sword import items as v3it
from sebbuild_poe2.maa_sword import items_base as v2

OUT_JSON = _P.RESULTS_DIR / "maa_study.json"


def exact_phys_max_hit(pool: float, armour: float, phys_as_fire_pct: float, fire_res_pct: float) -> float:
    """Delegate exact PoE2 1.0 shifted Physical Max Hit directly to `core.mechanics.shifted_max_hit`."""
    defences = mech.DefenceProfile(
        life=max(1.0, float(pool)),
        energy_shield=0.0,
        armour=max(0.0, float(armour)),
        fire_res=float(fire_res_pct) / 100.0,
    )
    conv = {"physical": {"fire": float(phys_as_fire_pct) / 100.0}} if phys_as_fire_pct > 0.0 else None
    return mech.shifted_max_hit("physical", defences, hit_conversions=conv)


def make_cloak_of_flame(tier: str) -> v2.LiteralItem:
    """Delegate directly to `core.item_model.make_cloak_of_flame` (<=46/46% Chase roll policy).

    Uses `Greater Body Rune` (+75 Life x2) on budget Early (Lv75) and `Perfect Body Rune` (+90 Life x2,
    `ModRunes.lua:3798`, `levelReq = 50`) on Mid / Late / Chase.
    """
    t = tier.strip().lower()
    augs = ("Greater Body Rune", "Greater Body Rune") if t == "early" else ("Perfect Body Rune", "Perfect Body Rune")
    return im.make_cloak_of_flame(tier=tier, augments=augs)


def make_soul_tether(tier: str = "late") -> v2.LiteralItem:
    """Delegate directly to `core.item_model.make_soul_tether`."""
    return im.make_soul_tether(tier=tier)


def build_maa_tier_items(
    tier: str,
    use_cloak: bool,
    use_soul_tether: bool,
    chase_bp_spirit: bool = False,
    *,
    gloves_rune: str | None = None,
) -> list[v2.LiteralItem]:
    """Build PoE2DB-verified, `core.roll_policy`-compliant Master at Arms gear for Early / Mid / Late / Chase.

    Every tier handles PoE2 1.0's zero-Expedition-Boon `-45%` net Elemental Resistance penalty AND Mid/Late/Chase
    clear the `>= 86%` raw Chaos Resistance gate for Blood Price with Greater Body Rune.
    """
    t = tier.strip().lower()
    char_lv = mech.TIER_LEVELS[t.capitalize()]
    if t == "early":
        items = list(bmaa.build_early_endgame_items_and_summary()[0])
    elif t == "mid":
        items = list(bmaa.build_mid_endgame_items_and_summary()[0])
    else:
        items = v3it.build_v3_loadout(
            weapon_mode="crit_2h",
            armor_mode="armour_bp",
            tier=t,
            char_lv=char_lv,
            use_hinekora=True,
            anoint_name="Burning Strikes",
            prism_skill="Worldcutter",
            mb_preset="speed_res",
        )

    by_slot = {it.slot: it for it in items}
    if use_cloak:
        by_slot["BodyArmour1"] = make_cloak_of_flame(t)
        if t == "early":
            by_slot["Helm1"] = v3it.build_rare_v3(
                "Helm1",
                "Starter Greathelm",
                "Fierce Greathelm",
                "Helmets_str",
                [
                    ("Virile", (132.0,)),
                    ("Thickened", (76.0,)),
                    ("of Disaster", (24.0,)),
                    ("of the Polar Bear", (35.0,)),
                    ("of Exile", (22.0,)),
                ],
                ["Greater Body Rune"],
                quality=20,
                tier="early",
            )
            by_slot["Amulet1"] = v3it.build_rare_v3(
                "Amulet1",
                "Starter Amber Pendant",
                "Amber Amulet",
                "Amulets",
                [
                    ("Rotund", (112.0,)),
                    ("of Dueling", ()),
                    ("of the Universe", (20.0,)),
                    ("of Fury", (29.0,)),
                ],
                [],
                quality=0,
                tier="early",
            )
            by_slot["Ring1"] = v3it.build_rare_v3(
                "Ring1",
                "Starter Bloodband",
                "Prismatic Ring",
                "Rings",
                [
                    ("Razor-sharp", (10.0, 17.0)),
                    ("Robust", (92.0,)),
                    ("Mazarine", (135.0,)),
                    ("of the Ice", (38.0,)),
                    ("of the Maelstrom", (35.0,)),
                    ("of Expulsion", (19.0,)),
                ],
                [],
                quality=0,
                tier="early",
            )
            by_slot["Ring2"] = v3it.build_rare_v3(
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
                    ("of Expulsion", (19.0,)),
                ],
                [],
                quality=0,
                tier="early",
            )
            by_slot["Boots1"] = v3it.build_rare_v3(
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
                ["Greater Body Rune"],
                quality=20,
                tier="early",
            )
        elif t == "mid":
            by_slot["Ring1"] = v3it.build_rare_v3(
                "Ring1",
                "Bloodband",
                "Amethyst Ring",
                "Rings",
                [
                    ("Tempered", (13.0, 23.0)),
                    ("Rotund", (114.0,)),
                    ("of the Remora", (7.4,)),
                    ("of Variegation", (14.0,)),
                    ("of Exile", (23.0,)),
                ],
                [],
                quality=0,
                tier="mid",
            )
            by_slot["Ring2"] = v3it.build_rare_v3(
                "Ring2",
                "Stormforge Band",
                "Prismatic Ring",
                "Rings",
                [
                    ("Tempered", (13.0, 23.0)),
                    ("Rotund", (114.0,)),
                    ("of Variegation", (14.0,)),
                    ("of Haast", (43.0,)),
                    ("of the Lightning", (40.0,)),
                ],
                [],
                quality=0,
                tier="mid",
            )
            by_slot["Boots1"] = v3it.build_rare_v3(
                "Boots1",
                "Strider's Greaves",
                "Tasalian Greaves",
                "Boots_str",
                [
                    ("Cheetah's", ()),
                    ("Virile", (136.0,)),
                    ("Girded", (88.0,)),
                    ("of the Ice", (40.0,)),
                    ("of Ephij", (43.0,)),
                    ("of Exile", (23.0,)),
                ],
                ["Farrul's Rune of the Chase"],
                quality=20,
                tier="mid",
            )
            glv_m = by_slot["Gloves1"]
            mid_g_rune = gloves_rune or "Perfect Body Rune"
            by_slot["Gloves1"] = v3it.finalize_v3_item(dataclasses.replace(glv_m, augments=[mid_g_rune]))
            by_slot["Belt1"] = v3it.build_rare_v3(
                "Belt1",
                "Titan's Clasp",
                "Heavy Belt",
                "Belts",
                [
                    ("Athlete's", (152.0,)),
                    ("of Tzteosh", (44.0,)),
                    ("of the Leviathan", (29.0,)),
                    ("of Exile", (23.0,)),
                ],
                [],
                quality=0,
                tier="mid",
            )
        elif t == "late":
            by_slot["Ring1"] = v3it.build_rare_v3(
                "Ring1",
                "Bloodband",
                "Prismatic Ring",
                "Rings",
                [
                    ("Tempered", (14.0, 24.0)),
                    ("Rotund", (116.0,)),
                    ("of the Locust", (6.9,)),
                    ("of Variegation", (14.0,)),
                    ("of Bameth", (25.0,)),
                ],
                [],
                quality=0,
                tier="late",
            )
            by_slot["Ring2"] = v3it.build_rare_v3(
                "Ring2",
                "Stormforge Band",
                "Prismatic Ring",
                "Rings",
                [
                    ("Tempered", (14.0, 24.0)),
                    ("Rotund", (116.0,)),
                    ("of Variegation", (14.0,)),
                    ("of the Ice", (40.0,)),
                    ("of Ephij", (44.0,)),
                ],
                [],
                quality=0,
                tier="late",
            )
            by_slot["Boots1"] = v3it.build_rare_v3(
                "Boots1",
                "Strider's Greaves",
                "Tasalian Greaves",
                "Boots_str",
                [
                    ("Cheetah's", ()),
                    ("Virile", (136.0,)),
                    ("Girded", (90.0,)),
                    ("of Haast", (44.0,)),
                    ("of the Lightning", (40.0,)),
                    ("of Exile", (23.0,)),
                ],
                ["Farrul's Rune of the Chase"],
                quality=20,
                tier="late",
            )
            glv_l = by_slot["Gloves1"]
            late_g_rune = gloves_rune or "Idol of Sirrius"
            by_slot["Gloves1"] = v3it.finalize_v3_item(dataclasses.replace(glv_l, augments=[late_g_rune]))
            by_slot["Belt1"] = v3it.build_rare_v3(
                "Belt1",
                "Titan's Clasp",
                "Heavy Belt",
                "Belts",
                [("Athlete's", (156.0,)), ("of Magma", (40.0,)), ("of the Titan", (32.0,)), ("of Bameth", (25.0,))],
                [],
                quality=0,
                tier="late",
            )
        else:
            # Chase: Mageblood speed_res (+63% All Ele Res) + Cloak (+46% Fire) + explicit gear Attributes & 90% Chaos Res
            by_slot["Ring1"] = v3it.build_rare_v3(
                "Ring1",
                "Sanguine Loop",
                "Amethyst Ring",
                "Rings",
                [
                    ("Tempered", (15.0, 25.0)),
                    ("Rotund", (118.0,)),
                    ("of the Remora", (7.8,)),
                    ("of Variegation", (14.0,)),
                    ("of Bameth", (25.0,)),
                ],
                [],
                quality=0,
                tier="chase",
            )
            by_slot["Ring2"] = v3it.build_rare_v3(
                "Ring2",
                "Empyrean Band",
                "Amethyst Ring",
                "Rings",
                [
                    ("Tempered", (15.0, 25.0)),
                    ("Rotund", (118.0,)),
                    ("of the Meteor", (10.0,)),
                    ("of Ephij", (43.0,)),
                    ("of Bameth", (25.0,)),
                ],
                [],
                quality=0,
                tier="chase",
            )
            by_slot["Boots1"] = v3it.build_rare_v3(
                "Boots1",
                "Juggernaut Greaves",
                "Tasalian Greaves",
                "Boots_str",
                [
                    ("Hellion's", ()),
                    ("Virile", (138.0,)),
                    ("Girded", (90.0,)),
                    ("of the Leviathan", (29.0,)),
                    ("of Haast", (43.0,)),
                    ("of Expulsion", (18.0,)),
                ],
                ["Farrul's Rune of the Chase"],
                quality=20,
                tier="chase",
            )
            if gloves_rune is not None:
                by_slot["Gloves1"] = v3it.finalize_v3_item(
                    dataclasses.replace(by_slot["Gloves1"], augments=[gloves_rune])
                )

    if use_cloak and t in ("mid", "late", "chase") and "Helm1" in by_slot and by_slot["Helm1"].name == "Blood Price":
        bp_h = by_slot["Helm1"]
        if t in ("mid", "late"):
            aug = "Soul Core of Tacati"
            note = "Soul Core of Tacati (+13% Chaos Res; frees rings for Prismatic + Life Regen)"
        else:
            aug = "Perfect Body Rune"
            note = "Perfect Body Rune (+90 Life; Chaos Res 90% >= 86% without Tacati)"
        by_slot["Helm1"] = v3it.finalize_v3_item(
            dataclasses.replace(
                bp_h,
                augments=[aug],
                notes=(bp_h.notes + f" | {note}").strip(" |"),
            )
        )

    if use_soul_tether and t in ("mid", "late"):
        by_slot["Belt1"] = make_soul_tether(t)
        by_slot["Gloves1"] = v3it.build_rare_v3(
            "Gloves1",
            "Vampire's Mitts",
            "Massive Mitts",
            "Gloves_str",
            [
                ("Virile", (136.0,)),
                ("Tempered", (13.0, 22.0)),
                ("Girded", (88.0,)),
                ("of Dueling", ()),
                ("of the Lamprey", (8.8,)),
                ("of the Lightning", (40.0,)),
            ],
            [],
            quality=20,
            tier=t,
        )
        by_slot["Ring1"] = v3it.build_rare_v3(
            "Ring1",
            "Bloodband",
            "Amethyst Ring",
            "Rings",
            [
                ("Tempered", (14.0, 24.0)),
                ("Rotund", (116.0,)),
                ("of the Remora", (7.5,)),
                ("of Magma", (40.0,)),
                ("of Exile", (23.0,)),
            ],
            [],
            quality=0,
            tier=t,
        )
        by_slot["Ring2"] = v3it.build_rare_v3(
            "Ring2",
            "Stormforge Band",
            "Amethyst Ring",
            "Rings",
            [
                ("Tempered", (14.0, 24.0)),
                ("Rotund", (116.0,)),
                ("of Magma", (40.0,)),
                ("of Haast", (43.0,)),
                ("of Exile", (23.0,)),
            ],
            [],
            quality=0,
            tier=t,
        )

    if chase_bp_spirit and t == "chase":
        bp_helm = by_slot["Helm1"]
        by_slot["Helm1"] = v3it.finalize_v3_item(
            dataclasses.replace(
                bp_helm,
                unique_lines=list(bp_helm.unique_lines) + ["+25 to Spirit"],
                notes=(bp_helm.notes + " | Vaal Corrupted Enchant: +25 to Spirit").strip(" |"),
            )
        )

    return [by_slot[it.slot] for it in items]


WC_SUP_CONFIGS: dict[str, dict] = {
    "early_v6": {
        "label": "ComboFin2 + Burgeon2 + CC2 + Heft + Eff2 (Early Zero-Flask Mana)",
        "cost_m": 1.00 * 1.20 * 1.20 * 1.20 * 0.60,
        "more_all": 1.50 * 1.30,
        "phys_more": 1.0,
        "heft": True,
        "atalui": False,
        "rakiata": False,
        "rigwald": False,
        "heavy_swing": False,
        "tiers": ("early",),
    },
    "mid_v6": {
        "label": "ComboFin2 + Burgeon2 + CC2 + HeavySwing + Heft (Mid)",
        "cost_m": 1.00 * 1.20 * 1.20 * 1.00 * 1.20,
        "more_all": 1.50 * 1.30,
        "phys_more": 1.35,
        "heft": True,
        "atalui": False,
        "rakiata": False,
        "rigwald": False,
        "heavy_swing": True,
        "tiers": ("mid",),
    },
    "late_atalui": {
        "label": "ComboFin2 + Burgeon2 + CC2 + Vorana + Atalui (Late)",
        "cost_m": 1.00 * 1.20 * 1.20 * 1.00 * 1.00,
        "more_all": 1.50 * 1.30 * 1.25,
        "phys_more": 1.0,
        "heft": False,
        "atalui": True,
        "rakiata": False,
        "rigwald": False,
        "heavy_swing": False,
        "tiers": ("late",),
    },
    "chase_rakiata_cc2_rigwald": {
        "label": "Rakiata + CC2 + Rigwald + ComboFin2 + Burgeon2 (Chase)",
        "cost_m": 1.20 * 1.20 * 1.00 * 1.00 * 1.20,
        "more_all": 1.50 * 1.30 * 1.30,
        "phys_more": 1.0,
        "heft": False,
        "atalui": False,
        "rakiata": True,
        "rigwald": True,
        "heavy_swing": False,
        "tiers": ("chase",),
    },
    "chase_v6": {
        "label": "Atalui + Rakiata + Rigwald + ComboFin2 + Burgeon2 (Chase Atalui)",
        "cost_m": 1.00 * 1.20 * 1.00 * 1.00 * 1.20,
        "more_all": 1.50 * 1.30,
        "phys_more": 1.0,
        "heft": False,
        "atalui": True,
        "rakiata": True,
        "rigwald": True,
        "heavy_swing": False,
        "tiers": ("chase",),
    },
}
