"""Thin MAA v3 item layer centralized onto `sebbuild_poe2.core.item_model` & `core.roll_policy`.

Delegates `make_hinekoras_sight`, base/augment registries, line parsing, and loadout aggregation
directly to `core.item_model` while keeping full compatibility with `maa_sword` and `invoker`.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.maa_sword import items_base as v2
from sebbuild_poe2.maa_sword.items_base import AugmentDef, BaseItemDef, LiteralItem, make_affix

__all__ = [
    "AugmentDef",
    "BaseItemDef",
    "LiteralItem",
    "aggregate_v3_loadout",
    "build_rare_v3",
    "build_v3_loadout",
    "finalize_v3_item",
    "make_agnar",
    "make_crit_greatsword",
    "make_crit_temporal_blade",
    "make_ev_es_armor_set",
    "make_hinekoras_sight",
    "make_oros_sacrifice",
    "v2",
]


def _v3_parse_line(line: str, is_weapon: bool, is_armour: bool, loc: dict[str, float], glob: dict[str, float]) -> None:
    """Thin compatibility shim delegating to `items_base._parse_single_line_into_effects` / `core.item_model`."""
    v2._parse_single_line_into_effects(line, is_weapon, is_armour, loc, glob)


def finalize_v3_item(item: LiteralItem) -> LiteralItem:
    """Finalize an item (weapons, EV/ES/Armour, uniques) via `items_base.finalize_item` / `core.item_model`."""
    return v2.finalize_item(item)


def build_rare_v3(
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
    """Build and finalize a PoE2DB-validated rare item (enforcing `roll_policy` when `tier` is given)."""
    tbl_data = v2.load_mod_table(table)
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
    return finalize_v3_item(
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


def make_agnar(tier: str, char_lv: int, *, slot: str = "Weapon2", augments: list[str] | None = None) -> LiteralItem:
    """PoE2 1.0 `Agnar` (Vampiric Longsword) with roll-policy-compliant rolls (`Agnar.txt`, `Unique_Two_Hand_Swords.txt:47-57`)."""
    t = tier.strip().lower()
    # Priority-1 `Unique_Two_Hand_Swords.txt:56` specifies fixed `Grants Skill: Level 15 Fangs of Agnar`.
    granted_lv = 15
    if t in ("early", "mid"):
        c_lo, c_hi, crit_add, cdb, leech, immob = 2.0, 5.0, 5.0, 12.0, 9.0, 65.0
    elif t == "late":
        c_lo, c_hi, crit_add, cdb, leech, immob = 3.0, 6.0, 6.0, 15.0, 10.0, 85.0
    else:
        c_lo, c_hi, crit_add, cdb, leech, immob = 3.5, 6.5, 7.0, 18.0, 11.0, 90.0
    eff_augs = (
        list(augments)
        if augments is not None
        else (
            ["Saqawal's Rune of the Sky", "Perfect Iron Rune (Weapon)"]
            if slot == "Weapon2" and t in ("late", "chase")
            else [
                "Greater Iron Rune (Weapon)" if t in ("early", "mid") else "Perfect Iron Rune (Weapon)",
                "Greater Iron Rune (Weapon)" if t in ("early", "mid") else "Perfect Iron Rune (Weapon)",
            ]
        )
    )
    it = finalize_v3_item(
        LiteralItem(
            slot=slot,
            rarity="Unique",
            name="Agnar",
            base_name="Vampiric Longsword",
            ilvl=75 if t != "chase" else 82,
            quality=20,
            affixes=[],
            unique_lines=[
                f"Grants Skill: Level {granted_lv} Fangs of Agnar",
                f"Hits with this Weapon have {c_lo:.1f} to {c_hi:.1f} Added Cold Damage per Player Level",
                f"+{crit_add:.0f}% to Critical Hit Chance",
                f"+{cdb:.0f}% to Critical Damage Bonus",
                "Hits with this Weapon Penetrate 50% Cold Resistance against Frozen Enemies",
                f"{immob:.0f}% increased Immobilisation Buildup",
                "Life Leech recovers based on your Cold damage as well as Physical damage",
            ],
            augments=eff_augs,
            notes=(
                f"At Lv{char_lv}: Adds {c_lo * char_lv:.0f}-{c_hi * char_lv:.0f} Cold per hit "
                f"+ {5.0 + crit_add:.0f}% base Crit + Lv{granted_lv} Fangs of Agnar."
            ),
        )
    )
    cold_lo, cold_hi = round(c_lo * char_lv, 1), round(c_hi * char_lv, 1)
    # Agnar.txt:35-48: "Hits with this Weapon have (2-4) to (5-7) Added Cold Damage per Player Level" -> weapon-local!
    cmin = round(it.computed_local.get("cold_min", 0.0) + cold_lo, 1)
    cmax = round(it.computed_local.get("cold_max", 0.0) + cold_hi, 1)
    it.computed_local["cold_min"] = cmin
    it.computed_local["cold_max"] = cmax
    aps = float(it.computed_local.get("aps", 1.25))
    fmin, fmax = float(it.computed_local.get("fire_min", 0.0)), float(it.computed_local.get("fire_max", 0.0))
    lmin, lmax = float(it.computed_local.get("light_min", 0.0)), float(it.computed_local.get("light_max", 0.0))
    it.computed_local["edps"] = round(0.5 * (cmin + cmax + fmin + fmax + lmin + lmax) * aps, 1)
    it.computed_local["total_dps"] = round(
        float(it.computed_local.get("pdps", 0.0))
        + it.computed_local["edps"]
        + float(it.computed_local.get("cdps", 0.0)),
        1,
    )
    it.computed_global["phys_life_leech"] = leech
    it.computed_global["cold_leech_enabled"] = 1.0
    return it


def make_oros_sacrifice(tier: str, *, slot: str = "Weapon2", augments: list[str] | None = None) -> LiteralItem:
    t = tier.strip().lower()
    if t in ("early", "mid"):
        f_min, f_max, ias = 242, 352, 16
    elif t == "late":
        f_min, f_max, ias = 250, 368, 18
    else:
        f_min, f_max, ias = 262, 396, 20
    if augments:
        raise ValueError(
            "Oro's Sacrifice is Bejewelled (`Two_Hand_Swords.txt:99`, `Bejewelled.txt:38`) and cannot gain Augment Sockets."
        )
    eff_augs: list[str] = []
    return finalize_v3_item(
        LiteralItem(
            slot=slot,
            rarity="Unique",
            name="Oro's Sacrifice",
            base_name="Twilight Longsword",
            ilvl=75 if t != "chase" else 82,
            quality=20,
            affixes=[],
            unique_lines=[
                "Grants Skill: Level 13 Infernal Step",
                "Bejewelled",
                "No Physical Damage",
                f"Adds {f_min} to {f_max} Fire Damage",
                "Hits with this Weapon always Ignite targets that are on Full Life",
                "Gain 12% of Damage as Extra Fire Damage per Sacrificial Flame",
                "Gain 1 Frenzy Charge every 1 second while at maximum Sacrificial Flame",
                f"{ias}% increased Attack Speed",
            ],
            augments=eff_augs,
            notes="Infernal Step stacks 3 Sacrificial Flame (+36% Extra Fire + 1 Frenzy Charge/s).",
        )
    )


def make_crit_greatsword(tier: str) -> LiteralItem:
    """Roll-policy-compliant Crit Greatsword (Late <= 5 T2 mods, 0 T1; Chase <= 6 mods, <= 2 T1)."""
    if tier == "late":
        specs = [
            ("Tyrannical", (162.0,)),
            ("Tempered", (35.0, 58.0)),
            ("Emperor's", (70.0, 162.0)),
            ("of Ruin", (52.0,)),
            ("of Battle", ()),
        ]
    else:
        specs = [
            ("Merciless", (174.0,)),
            ("Tempered", (38.0, 64.0)),
            ("Emperor's", (72.0, 168.0)),
            ("of Ruin", (54.0,)),
            ("of Ferocity", (22.0,)),
            ("of War", ()),
        ]
    return build_rare_v3(
        "Weapon2",
        "Viper Fang",
        "Greatsword",
        "Two_Hand_Swords",
        specs,
        ["Perfect Iron Rune (Weapon)", "Perfect Iron Rune (Weapon)"],
        tier=tier,
    )


def make_crit_temporal_blade(slot: str, tier: str) -> LiteralItem:
    """Roll-policy-compliant Crit Temporal Blade (Late <= 5 T2 mods, 0 T1; Chase <= 6 mods, <= 2 T1)."""
    if tier == "late":
        specs = [
            ("Tyrannical", (160.0,)),
            ("Tempered", (25.0, 44.0)),
            ("Emperor's", (70.0, 162.0)),
            ("of Ruin", (52.0,)),
            ("of Battle", ()),
        ]
    else:
        specs = [
            ("Merciless", (172.0,)),
            ("Tempered", (28.0, 49.0)),
            ("Emperor's", (72.0, 168.0)),
            ("of Ruin", (54.0,)),
            ("of Ferocity", (22.0,)),
            ("of War", ()),
        ]
    return build_rare_v3(
        slot,
        "Tempest Edge" if slot == "Weapon2" else "Tempest Fang",
        "Temporal Blade",
        "One_Hand_Swords",
        specs,
        ["Perfect Iron Rune (Weapon)", "Perfect Iron Rune (Weapon)"],
        tier=tier,
    )


def make_hinekoras_sight(tier: str, anoint_name: str = "") -> LiteralItem:
    """Delegate directly to `core.item_model.make_hinekoras_sight` (Req Lv 24, Chase <= 900, single +6 all attr)."""
    return im.make_hinekoras_sight(tier=tier, anoint_name=anoint_name or None)


def make_ev_es_armor_set(
    tier: str,
    ele_kind: str,
    use_hinekora: bool,
    use_mageblood: bool,
    anoint_name: str,
    prism_skill: str,
    mb_preset: str = "crit_res",
) -> list[LiteralItem]:
    """EV/ES armour suite balanced for PoE2 1.0 -45% net Ele Res (zero Expedition Boons) & roll policy."""
    items: list[LiteralItem] = []
    body_specs = (
        [
            ("Apparition's", (130.0, 40.0)),
            ("Illusory", (95.0,)),
            ("Rogue's", (34.0, 11.0, 35.0)),
            ("of Magma", (40.0,)),
            ("of the Ice", (40.0,)),
            ("of Exile", (23.0,)),
        ]
        if tier == "late"
        else [
            ("Banshee's", (150.0, 45.0)),
            ("Illusory", (98.0,)),
            ("Rogue's", (36.0, 12.0, 37.0)),
            ("of Magma", (40.0,)),
            ("of the Ice", (40.0,)),
            ("of Bameth", (25.0,)),
        ]
    )
    items.append(
        build_rare_v3(
            "BodyArmour1",
            "Shadow Shroud",
            "Assassin Garb",
            "Body_Armours_dex_int",
            body_specs,
            ["Perfect Iron Rune (EV/ES)", "Perfect Iron Rune (EV/ES)"],
        )
    )
    helm_specs = (
        [
            ("Dazzling", (66.0,)),
            ("Unassailable", (95.0,)),
            ("Fecund", (168.0,)),
            ("of Ruin", (32.0,)),
            ("of the Lightning", (40.0,)),
            ("of Exile", (23.0,)),
        ]
        if tier == "late"
        else [
            ("Dazzling", (70.0,)),
            ("Unassailable", (98.0,)),
            ("Pope's", (40.0, 46.0)),
            ("of Ruin", (34.0,)),
            ("of the Lightning", (40.0,)),
            ("of Bameth", (25.0,)),
        ]
    )
    items.append(
        build_rare_v3(
            "Helm1", "Frost Crown", "Ancestral Tiara", "Helmets_int", helm_specs, ["Perfect Iron Rune (EV/ES)"]
        )
    )
    if ele_kind == "cold":
        g_flat = ("Polar", (18.0, 28.0)) if tier == "late" else ("Entombing", (22.0, 34.0))
    else:
        g_flat = ("Tempered", (13.0, 23.0)) if tier == "late" else ("Flaring", (16.0, 28.0))
    items.append(
        build_rare_v3(
            "Gloves1",
            "Glacial Grip",
            "Furtive Wraps",
            "Gloves_dex_int",
            [g_flat, ("Illusory", (94.0,)), ("of Dueling", ()), ("of Mastery", (13.0,)), ("of Ruin", (32.0,))],
            ["Perfect Body Rune"],
        )
    )
    boot_specs = (
        [
            ("Cheetah's", ()),
            ("Illusory", (94.0,)),
            ("of the Ice", (40.0,)),
            ("of the Lightning", (40.0,)),
            ("of Exile", (23.0,)),
        ]
        if tier == "late"
        else [
            ("Hellion's", ()),
            ("Illusory", (98.0,)),
            ("of the Ice", (40.0,)),
            ("of the Lightning", (40.0,)),
            ("of Bameth", (25.0,)),
        ]
    )
    items.append(
        build_rare_v3("Boots1", "Frost Stride", "Velour Shoes", "Boots_dex_int", boot_specs, ["Perfect Body Rune"])
    )

    if use_hinekora:
        items.append(make_hinekoras_sight(tier, anoint_name))
    else:
        am_specs = [
            ("Countess'", (48.0,)),
            ("Scintillating", (74.0,)),
            ("Indomitable", (41.0,)),
            ("of Battle", ()),
            ("of Ruin", (34.0,)),
            ("of Ferocity", (34.0,)),
        ]
        items.append(
            build_rare_v3(
                "Amulet1", "Solar Heart", "Solar Amulet", "Amulets", am_specs, [], quality=0, anoint_name=anoint_name
            )
        )

    if ele_kind == "cold":
        r_flat = ("Polar", (18.0, 28.0)) if tier == "late" else ("Entombing", (22.0, 34.0))
    elif ele_kind == "fire":
        r_flat = ("Blasting", (22.0, 34.0)) if tier == "late" else ("Cremating", (27.0, 41.0))
    else:
        r_flat = ("Tempered", (13.0, 23.0)) if tier == "late" else ("Flaring", (16.0, 28.0))
    r_mana = ("Mazarine", (140.0,)) if tier == "late" else ("Blue", (158.0,))
    r1_s3 = ("of the Ice", (40.0,)) if ele_kind == "cold" else ("of the Remora", (7.5,))
    r2_mana = ("of Nirvana", (62.0,)) if ele_kind == "cold" else ("of the Arid", (6.5,))
    items.append(
        build_rare_v3(
            "Ring1",
            "Winter Loop",
            "Prismatic Ring",
            "Rings",
            [r_flat, ("Rotund", (116.0,)), r_mana, ("of Nirvana", (62.0,)), ("of Magma", (40.0,)), r1_s3],
            [],
            quality=0,
        )
    )
    items.append(
        build_rare_v3(
            "Ring2",
            "Rime Band",
            "Amethyst Ring",
            "Rings",
            [r_flat, ("Rotund", (116.0,)), r_mana, r2_mana, ("of the Lightning", (40.0,)), ("of Exile", (23.0,))],
            [],
            quality=0,
        )
    )

    if use_mageblood:
        items.append(v2.make_belt(tier, belt_kind="mageblood", mb_preset=mb_preset))
    else:
        items.append(
            build_rare_v3(
                "Belt1",
                "Frost Buckle",
                "Heavy Belt",
                "Belts",
                [
                    ("Athlete's", (152.0,)),
                    ("of Magma", (40.0,)),
                    ("of the Ice", (40.0,)),
                    ("of the Lightning", (40.0,)),
                ],
                [],
                quality=0,
            )
        )

    for j_idx in (1, 2):
        if ele_kind == "cold":
            jspecs = [
                ("Shimmering", (15.0 if tier == "late" else 17.0,)),
                ("Blasting", (5.0 if tier == "late" else 6.0,)),
                ("of Potency", (15.0 if tier == "late" else 17.0,)),
            ]
            items.append(
                build_rare_v3(f"Jewel{j_idx}", f"Glacial Shard #{j_idx}", "Sapphire", "Sapphire", jspecs, [], quality=0)
            )
        else:
            jspecs = [
                ("Evasive", (15.0 if tier == "late" else 17.0,)),
                ("of Potency", (15.0 if tier == "late" else 17.0,)),
                ("of Alacrity", (3.0 if tier == "late" else 4.0,)),
            ]
            items.append(
                build_rare_v3(f"Jewel{j_idx}", f"Gale Shard #{j_idx}", "Emerald", "Emerald", jspecs, [], quality=0)
            )
    if tier == "chase":
        items.append(v2.make_prism_of_belief(prism_skill, 2, tier="chase"))
    return items


def build_v3_loadout(
    weapon_mode: str,
    armor_mode: str,
    tier: str,
    char_lv: int,
    use_hinekora: bool,
    anoint_name: str,
    prism_skill: str,
    mb_preset: str = "crit_res",
) -> list[LiteralItem]:
    use_mb = tier == "chase"
    if armor_mode == "ev_es":
        ele_k = "cold" if weapon_mode == "agnar" else ("fire" if weapon_mode == "oro" else "phys")
        items = make_ev_es_armor_set(tier, ele_k, use_hinekora, use_mb, anoint_name, prism_skill, mb_preset)
    else:
        items = v2.make_gear_set(
            build_key=weapon_mode,
            tier=tier,
            weapon_kind="greatsword" if weapon_mode != "crit_dw" else "dw_temporal",
            main_skill=prism_skill,
            use_birth_of_fury=False,
            use_beacon_of_azis=False,
            mb_preset=mb_preset,
            anoint_name=anoint_name,
        )
        items = [it for it in items if it.slot not in ("Weapon2", "Offhand2")]
        if use_hinekora:
            items = [it for it in items if it.slot != "Amulet1"]
            items.append(make_hinekoras_sight(tier, anoint_name))

    weps: list[LiteralItem] = []
    if weapon_mode == "agnar":
        weps.append(make_agnar(tier, char_lv))
    elif weapon_mode == "oro":
        weps.append(make_oros_sacrifice(tier))
    elif weapon_mode == "crit_2h":
        weps.append(make_crit_greatsword(tier))
    elif weapon_mode == "crit_dw_2h":
        weps.append(make_crit_greatsword(tier))
        oh_gs = make_crit_greatsword(tier)
        oh_gs = dataclasses.replace(oh_gs, slot="Offhand2", name="Viper Fang (Offhand)")
        weps.append(oh_gs)
    elif weapon_mode == "crit_dw":
        weps.append(make_crit_temporal_blade("Weapon2", tier))
        weps.append(make_crit_temporal_blade("Offhand2", tier))
    else:
        raise ValueError(weapon_mode)
    return weps + items


def aggregate_v3_loadout(
    items: list[LiteralItem],
    weapon_attr_red_pct: float = 0.0,
    *,
    giants_blood: bool = False,
) -> dict:
    """Delegate directly to `items_base.aggregate_gear` (which wraps `core.item_model.aggregate_loadout`)."""
    return v2.aggregate_gear(items, giants_blood=giants_blood, weapon_attr_red_pct=weapon_attr_red_pct)
