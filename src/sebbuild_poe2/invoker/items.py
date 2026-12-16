"""Thin Invoker Dagger v7/v10 item variants (Sorrowshroud / Fidelio / Hinekora's Sight) wired to ``core.item_model``.

Enforces PoE2 1.0 tier levels (Early=75, Mid=85, Late=95, Chase=98), Zero Expedition Boons (``-45%`` net Ele Res
-> ``>=120%`` raw Ele Res & ``>=75%`` Chaos Res; Early Chaos ``>=70%``), and ``core.roll_policy`` on every item.
"""

from __future__ import annotations

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.core.item_model import BaseItemDef, LiteralItem
from sebbuild_poe2.invoker import items_base as dit

__all__ = [
    "BaseItemDef",
    "LiteralItem",
    "build_v7_dagger_loadout",
    "make_fidelio",
    "make_sorrowshroud",
]


def make_sorrowshroud(tier: str = "late", *, slot: str = "BodyArmour1") -> LiteralItem:
    """PoE2 1.0 ``Sorrowshroud`` (``data/poe2db_1.0/Sorrowshroud.txt``) with ``roll_policy``-capped rolls."""
    t = tier.strip().lower()
    ev_es = {"early": 212, "mid": 216, "late": 222, "chase": 228}[t]  # [180..240]
    dex = {"early": 25, "mid": 26, "late": 27, "chase": 28}[t]  # [20..30]
    amb_crit = {"early": 41, "mid": 42, "late": 44, "chase": 46}[t]  # [30..50]
    errs = rp.validate_unique_rolls(
        "Sorrowshroud",
        [
            rp.UniqueRoll("ev_es_pct", float(ev_es), 180.0, 240.0),
            rp.UniqueRoll("dex", float(dex), 20.0, 30.0),
            rp.UniqueRoll("ambush_crit", float(amb_crit), 30.0, 50.0),
        ],
        t,
    )
    if errs:
        raise ValueError("; ".join(errs))
    return im.build_unique(
        slot=slot,
        name="Sorrowshroud",
        base_name="Ascetic Garb",
        ilvl=51,
        req_lv=51,
        unique_lines=[
            f"{ev_es}% increased Evasion and Energy Shield",
            f"+{dex} to Dexterity",
            f"{amb_crit}% increased Critical Hit chance with Ambushing Skills",
            "Shades cannot be damaged by enemies while you have no Equipped Helmet",
            "Shade duration is infinite",
        ],
        augments=["Perfect Iron Rune (EV/ES)", "Perfect Iron Rune (EV/ES)"],
        quality=20,
        notes="Infinite Shade duration removes Overabundance II's 40% less Duration downside (base 3 Shade Limit, no +1 limit).",
    )


def make_fidelio(*, slot: str = "Helm1") -> LiteralItem:
    """PoE2 1.0 ``Fidelio`` (``data/poe2db_1.0/Fidelio.txt``: fixed 116% EV/ES, +17 Dex/Int, Curtain Call)."""
    return im.build_unique(
        slot=slot,
        name="Fidelio",
        base_name="Shaded Mask",
        ilvl=54,
        req_lv=54,
        unique_lines=[
            "Grants Skill: Level 18 Curtain Call",
            "116% increased Evasion and Energy Shield",
            "+17 to Dexterity and Intelligence",
            "Chance to Deflect Hits is Lucky if Stealth has broken Recently",
            "Surprise enemies in your Presence when you lose Stealth",
            "Trigger Curtain Call when your Marks Activate",
        ],
        augments=["Perfect Iron Rune (EV/ES)"],
        quality=20,
        notes="Mark activation triggers Level 18 Curtain Call -> Stealth + Shade outside Eclipse.",
    )


def build_v7_dagger_loadout(
    tier: str,
    body_mode: str = "rare_garb",
    helm_mode: str = "rare_tiara",
    use_hinekora: bool = True,
    anoint_name: str = "Celestial Concoction",
    ring2_nirvana: bool = True,
    weapon_style: str = "phys",
    use_solar_amulet: bool = False,
    weapon_base: str | None = None,
    gear_suffix_profile: str = "balanced",
    *,
    amulet_mode: str | None = None,
    rune_profile: str = "default",
    mageblood_preset: str = "crit_res",
    use_weapon_set_2: bool | None = None,
) -> list[LiteralItem]:
    """Build a PoE2 1.0 Invoker Dagger loadout across Early/Mid/Late/Chase with Sorrowshroud/Fidelio support."""
    t = tier.strip().lower()
    if t not in rp.TIERS:
        raise ValueError(f"Unknown tier {tier!r}")
    if body_mode not in ("rare_garb", "sorrowshroud"):
        raise ValueError(f"Unknown body_mode {body_mode!r}")
    if helm_mode not in ("rare_tiara", "fidelio"):
        raise ValueError(f"Unknown helm_mode {helm_mode!r}")

    if t == "early":
        return dit.build_dagger_loadout(
            tier="early",
            use_solar_amulet=use_solar_amulet,
            anoint_name=anoint_name,
            early_lv75=True,
            use_hinekora=False,
            ring2_nirvana=False,
            weapon_style=weapon_style,
            weapon_base=weapon_base,
            gear_suffix_profile=gear_suffix_profile,
            amulet_mode=amulet_mode,
            rune_profile=rune_profile,
            mageblood_preset=mageblood_preset,
            use_weapon_set_2=use_weapon_set_2,
        )

    items = dit.build_dagger_loadout(
        tier=t,
        use_solar_amulet=use_solar_amulet,
        anoint_name=anoint_name,
        use_hinekora=False if use_solar_amulet else use_hinekora,
        ring2_nirvana=ring2_nirvana,
        weapon_style=weapon_style,
        weapon_base=weapon_base,
        gear_suffix_profile=gear_suffix_profile,
        amulet_mode=amulet_mode,
        rune_profile=rune_profile,
        mageblood_preset=mageblood_preset,
        use_weapon_set_2=use_weapon_set_2,
    )
    if body_mode == "rare_garb" and helm_mode == "rare_tiara":
        return items

    by_slot = {it.slot: it for it in items}
    if body_mode == "sorrowshroud":
        by_slot["BodyArmour1"] = make_sorrowshroud(t)
    if helm_mode == "fidelio":
        by_slot["Helm1"] = make_fidelio()

    # Rebalance resistances legally for Zero Expedition Boons (-45% Ele Res -> >=120% raw Ele, >=75% Chaos)
    # while preserving core.roll_policy rare tier density (Mid/Late <=1 T1, Chase <=2 T1).
    if t in ("mid", "late"):
        r_phys = ("Tempered", (13.0, 22.0)) if t == "mid" else ("Tempered", (14.0, 25.0))
        r_life = ("Rotund", (114.0,)) if t == "mid" else ("Rotund", (116.0,))
        r_mana = ("Mazarine", (138.0,)) if t == "mid" else ("Blue", (158.0,))
        r_mreg = ("of Nirvana", (62.0,)) if t == "mid" else ("of Nirvana", (64.0,))
        ch_val = 22.0 if t == "mid" else 23.0
        es_pct = 94.0 if t == "mid" else 96.0
        ev_es = 88.0 if t == "mid" else 90.0
        life_b = 134.0 if t == "mid" else 136.0
        life_belt = 164.0 if t == "mid" else 170.0
        belt_name = "Mid Shadow Sash" if t == "mid" else "Shadow Sash"

        if helm_mode == "rare_tiara":
            # Sorrowshroud + Rare Tiara: Helm carries Fire+Cold+Chaos; Boots Cold+Light+Chaos; Belt Fire+Light+Chaos
            # + Ring1 Prismatic (+10 all) Fire+Light, Ring2 Amethyst (+13 chaos) Cold+Chaos -> F=130, C=130, L=130, Ch=101!
            by_slot["Helm1"] = dit.build_rare_dagger_item(
                "Helm1",
                "Shadow Crown",
                "Ancestral Tiara",
                "Helmets_int",
                [
                    ("Blazing", (58.0 if t == "mid" else 60.0,)),
                    ("Unassailable", (es_pct,)),
                    ("Athlete's", (154.0 if t == "mid" else 156.0,)),
                    ("of Magma", (40.0,)),
                    ("of the Ice", (40.0,)),
                    ("of Exile", (ch_val,)),
                ],
                ["Perfect Iron Rune (EV/ES)"],
                tier=t,
            )
            by_slot["Boots1"] = dit.build_rare_dagger_item(
                "Boots1",
                "Phantom Stride",
                "Daggerfoot Shoes",
                "Boots_dex_int",
                [
                    ("Cheetah's", ()),
                    ("Unreal", (ev_es,)),
                    ("Virile", (life_b,)),
                    ("of the Ice", (40.0,)),
                    ("of the Lightning", (40.0,)),
                    ("of Exile", (ch_val,)),
                ],
                ["Farrul's Rune of the Chase"],
                tier=t,
            )
            by_slot["Belt1"] = dit.build_rare_dagger_item(
                "Belt1",
                belt_name,
                "Heavy Belt",
                "Belts",
                [
                    ("Fecund", (life_belt,)),
                    ("of Magma", (40.0,)),
                    ("of the Lightning", (40.0,)),
                    ("of Exile", (ch_val,)),
                ],
                [],
                quality=0,
                tier=t,
            )
            by_slot["Ring1"] = dit.build_rare_dagger_item(
                "Ring1",
                "Gale Loop",
                "Prismatic Ring",
                "Rings",
                [r_phys, r_life, r_mana, r_mreg, ("of Magma", (40.0,)), ("of the Lightning", (40.0,))],
                [],
                quality=0,
                tier=t,
            )
            by_slot["Ring2"] = dit.build_rare_dagger_item(
                "Ring2",
                "Void Band",
                "Amethyst Ring",
                "Rings",
                [r_phys, r_life, r_mana, r_mreg, ("of the Ice", (40.0,)), ("of Exile", (ch_val,))],
                [],
                quality=0,
                tier=t,
            )
        else:
            # Sorrowshroud/RareGarb + Fidelio (0 res on helm) + Hinekora (0 res on amulet):
            # Belt (F+C+L), Boots (C+L+Ch), Gloves (+2 Melee + AS + Ch), Ring1 Prismatic (F+L+Nirvana), Ring2 Amethyst (F+C+Ch)
            # -> F=130, C=130, L=130, Ch=79+!
            by_slot["Belt1"] = dit.build_rare_dagger_item(
                "Belt1",
                belt_name,
                "Heavy Belt",
                "Belts",
                [
                    ("Fecund", (life_belt,)),
                    ("of Magma", (40.0,)),
                    ("of the Ice", (40.0,)),
                    ("of the Lightning", (40.0,)),
                ],
                [],
                quality=0,
                tier=t,
            )
            by_slot["Boots1"] = dit.build_rare_dagger_item(
                "Boots1",
                "Phantom Stride",
                "Daggerfoot Shoes",
                "Boots_dex_int",
                [
                    ("Cheetah's", ()),
                    ("Unreal", (ev_es,)),
                    ("Virile", (life_b,)),
                    ("of the Ice", (40.0,)),
                    ("of the Lightning", (40.0,)),
                    ("of Exile", (ch_val,)),
                ],
                ["Farrul's Rune of the Chase"],
                tier=t,
            )
            by_slot["Gloves1"] = dit.build_rare_dagger_item(
                "Gloves1",
                "Nightfall Wraps",
                "Secured Wraps",
                "Gloves_dex_int",
                [
                    r_phys,
                    ("Unreal", (ev_es,)),
                    ("Virile", (life_b,)),
                    ("of Dueling", ()),
                    ("of Mastery", (13.0,)),
                    ("of Exile", (ch_val,)),
                ],
                ["Rune of Renown"],
                tier=t,
            )
            by_slot["Ring1"] = dit.build_rare_dagger_item(
                "Ring1",
                "Gale Loop",
                "Prismatic Ring",
                "Rings",
                [r_phys, r_life, r_mana, r_mreg, ("of Magma", (40.0,)), ("of the Lightning", (40.0,))],
                [],
                quality=0,
                tier=t,
            )
            by_slot["Ring2"] = dit.build_rare_dagger_item(
                "Ring2",
                "Void Band",
                "Amethyst Ring",
                "Rings",
                [r_phys, r_life, r_mana, ("of Magma", (40.0,)), ("of the Ice", (40.0,)), ("of Exile", (ch_val,))],
                [],
                quality=0,
                tier=t,
            )
    else:
        # Chase (Mageblood ev_es Bismuth gives +49% All Ele Res -> need >=71% more Ele Res and >=75% Chaos Res)
        if helm_mode == "rare_tiara":
            by_slot["Helm1"] = dit.build_rare_dagger_item(
                "Helm1",
                "Shadow Crown",
                "Ancestral Tiara",
                "Helmets_int",
                [
                    ("Dazzling", (70.0,)),  # T1 (#1)
                    ("Unassailable", (98.0,)),  # T1 (#2)
                    ("Exarch's", (37.0, 40.0)),  # T2
                    ("of Magma", (40.0,)),
                    ("of the Virtuoso", (33.0,)),
                    ("of Exile", (23.0,)),
                ],
                ["Perfect Iron Rune (EV/ES)"],
                tier="chase",
            )
            by_slot["Boots1"] = dit.build_rare_dagger_item(
                "Boots1",
                "Phantom Stride",
                "Daggerfoot Shoes",
                "Boots_dex_int",
                [
                    ("Hellion's", ()),  # T1 (#1)
                    ("Unreal", (90.0,)),
                    ("Virile", (138.0,)),
                    ("of the Ice", (40.0,)),
                    ("of the Lightning", (40.0,)),
                    ("of Bameth", (26.0,)),  # T1 (#2)
                ],
                ["Farrul's Rune of the Chase"],
                tier="chase",
            )
            by_slot["Ring1"] = dit.build_rare_dagger_item(
                "Ring1",
                "Gale Loop",
                "Amethyst Ring",
                "Rings",
                [
                    ("Flaring", (17.0, 29.0)),  # T1 (#1)
                    ("Rotund", (118.0,)),
                    ("Blue", (162.0,)),
                    ("of Nirvana", (67.0,)),  # T1 (#2)
                    ("of Magma", (40.0,)),
                    ("of the Ice", (40.0,)),
                ],
                [],
                quality=0,
                tier="chase",
            )
            by_slot["Ring2"] = dit.build_rare_dagger_item(
                "Ring2",
                "Void Band",
                "Amethyst Ring",
                "Rings",
                [
                    ("Flaring", (17.0, 29.0)),  # T1 (#1)
                    ("Rotund", (118.0,)),
                    ("Blue", (162.0,)),
                    ("of Nirvana", (67.0,)),  # T1 (#2)
                    ("of the Lightning", (40.0,)),
                    ("of Exile", (23.0,)),
                ],
                [],
                quality=0,
                tier="chase",
            )
        else:
            # Chase + Fidelio: Gloves +2 Melee + AS + Chaos, Boots Cold+Light+Chaos + Tacati (+13 Chaos), Ring1/2 Amethyst
            # -> F=49+40+40=129, C=49+40+40=129, L=49+40+40=129, Ch=11+11+23+26+13=84!
            by_slot["Gloves1"] = dit.build_rare_dagger_item(
                "Gloves1",
                "Nightfall Wraps",
                "Secured Wraps",
                "Gloves_dex_int",
                [
                    ("Tempered", (15.0, 26.0)),
                    ("Unreal", (90.0,)),
                    ("Virile", (138.0,)),
                    ("of Dueling", ()),  # T1 (#1)
                    ("of Renown", (16.0,)),  # T1 (#2)
                    ("of Exile", (23.0,)),
                ],
                ["Soul Core of Tacati"],
                tier="chase",
            )
            by_slot["Boots1"] = dit.build_rare_dagger_item(
                "Boots1",
                "Phantom Stride",
                "Daggerfoot Shoes",
                "Boots_dex_int",
                [
                    ("Hellion's", ()),  # T1 (#1)
                    ("Unreal", (90.0,)),
                    ("Virile", (138.0,)),
                    ("of the Ice", (40.0,)),
                    ("of the Lightning", (40.0,)),
                    ("of Bameth", (26.0,)),  # T1 (#2)
                ],
                ["Farrul's Rune of the Chase"],
                tier="chase",
            )
            by_slot["Ring1"] = dit.build_rare_dagger_item(
                "Ring1",
                "Gale Loop",
                "Amethyst Ring",
                "Rings",
                [
                    ("Flaring", (17.0, 29.0)),  # T1 (#1)
                    ("Rotund", (118.0,)),
                    ("Blue", (162.0,)),
                    ("of Nirvana", (67.0,)),  # T1 (#2)
                    ("of Magma", (40.0,)),
                    ("of the Ice", (40.0,)),
                ],
                [],
                quality=0,
                tier="chase",
            )
            by_slot["Ring2"] = dit.build_rare_dagger_item(
                "Ring2",
                "Void Band",
                "Amethyst Ring",
                "Rings",
                [
                    ("Flaring", (17.0, 29.0)),  # T1 (#1)
                    ("Rotund", (118.0,)),
                    ("Blue", (162.0,)),
                    ("of Nirvana", (67.0,)),  # T1 (#2)
                    ("of Magma", (40.0,)),
                    ("of the Lightning", (40.0,)),
                ],
                [],
                quality=0,
                tier="chase",
            )

    return [by_slot[it.slot] for it in items]
