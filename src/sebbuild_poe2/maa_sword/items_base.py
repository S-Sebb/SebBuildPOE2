"""Thin MAA item & gear-factory layer centralized onto `sebbuild_poe2.core.item_model` & `core.roll_policy`.

Preserves every public symbol used by `maa_sword`, `invoker`, `core.export_helpers`, and tests while
eliminating duplicated mod-table loaders, line parsers, local/global finalizers, and loadout aggregators.
"""

from __future__ import annotations

import math
import re
from collections.abc import Sequence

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
BASES = im.BASES
AUGMENTS = im.AUGMENTS
load_mod_table = im.load_mod_table
make_affix = im.make_affix
build_unique = im.build_unique

LIMITED_1_AUGMENTS: set[str] = {
    "Soul Core of Ticaba",
    "Saqawal's Rune of the Sky",
    "Jiquani's Soul Core of Severing",
    "Farrul's Rune of the Chase",
    "Rune of Renown",
    "Idol of Sirrius",
    "Fenumus' Rune of Agony",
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
    if m := re.fullmatch(r"(\d+)% more maximum Physical Attack Damage", s):
        glob["ryslatha_more_max_phys"] = float(m.group(1))
        return
    if m := re.fullmatch(r"(\d+)% less minimum Physical Attack Damage", s):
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
    if s.startswith("Gain 12% of Damage as Extra Fire Damage per Sacrificial Flame"):
        glob["sacrificial_flame_extra_fire"] = 36.0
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
    im.parse_mod_line(s, is_weapon, is_armour, loc, glob)


_DEFAULT_LINE_PARSER = _parse_single_line_into_effects


def finalize_item(item: LiteralItem, *, req_lv_override: int | None = None) -> LiteralItem:
    """Finalize via `core.item_model.finalize_item`, preserving custom parser extensions if patched."""
    if _parse_single_line_into_effects is _DEFAULT_LINE_PARSER:
        # Fast path: handle MAA-only unique lines not in core.item_model.parse_mod_line cleanly.
        try:
            return im.finalize_item(item, req_lv_override=req_lv_override)
        except ValueError:
            pass
    base = BASES[item.base_name]
    is_weapon = base.item_class in im.WEAPON_CLASSES
    is_armour = base.item_class in im.ARMOUR_CLASSES
    if item.rarity == "Rare":
        p_cnt = sum(1 for a in item.affixes if a.gen == "P")
        s_cnt = sum(1 for a in item.affixes if a.gen == "S")
        max_ps = 2 if base.item_class == "Jewels" else 3
        if p_cnt > max_ps or s_cnt > max_ps:
            raise ValueError(f"{item.name} ({item.base_name}): illegal affix counts {p_cnt}P/{s_cnt}S")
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
    for ak in item.augments:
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
        if glob.get("no_phys_dmg", 0.0) > 0.0:
            pmin = pmax = 0.0
        else:
            pmin = (base.phys_min + loc.get("phys_min", 0.0)) * (1.0 + loc.get("phys_pct", 0.0) / 100.0) * q_mult
            pmax = (base.phys_max + loc.get("phys_max", 0.0)) * (1.0 + loc.get("phys_pct", 0.0) / 100.0) * q_mult
        cmin, cmax = loc.get("cold_min", 0.0), loc.get("cold_max", 0.0)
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
                "block": base.base_block,
                "ms_pen": base.base_ms_pen,
            }
        )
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
    if _parse_single_line_into_effects is _DEFAULT_LINE_PARSER:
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
    affs = [make_affix(table, mname, vals) for mname, vals in affix_specs]
    if tier is not None:
        errs = rp.validate_rare_tier_density([a.affix_tier for a in affs], tier, item_name=name)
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
        specs = [
            ("Tyrannical", (162,)),
            ("Tempered", (35, 58)),
            ("Emperor's", (70, 165)),
            ("of Battle", ()),
            ("of Ruin", (52,)),
            ("of Berserking", (15,)),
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
        specs = [
            ("Tyrannical", (162,)),
            ("Tempered", (35, 58)),
            ("Emperor's", (70, 165)),
            ("of Battle", ()),
            ("of Infamy", (24,)),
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
        s_mods = [
            ("of Immortality", (31.0,)),
            ("of the Leviathan", (29,)) if need_str else ("of Magma", (39,)),
            ("of Exile", (23,)),
        ]
        specs = [("Rapturous", (212,)), ("Impenetrable", (104,)), ("Unmoving", (262,)), *s_mods]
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
            ("of Infamy", (24,)),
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
    s3 = ("of Ruin", (32,)) if crit_suffix else ("of Mastery", (13,))
    if tier == "late":
        specs = [
            ("Virile", (136,)),
            ("Tempered", (13, 22)),
            ("Girded", (88,)),
            ("of Dueling", ()),
            ("of the Lamprey", (8.8,)),
            s3,
        ]
        name = "Vampire's Mitts"
    else:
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
        specs = [
            ("Cheetah's", ()),
            ("Virile", (136,)),
            ("Girded", (88,)),
            ("of the Ice", (40,)),
            ("of the Lightning", (40,)),
            ("of Exile", (23,)),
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
        specs = [
            ("Virile", (130,)),
            ("Marchioness'", (44,)),
            ("Girded", (41,)),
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
    """Amethyst Ring (+11% Chaos Res): Flat Phys, Flat Fire, Life, Phys Life Leech, Cold Res, Chaos Res."""
    if tier == "late":
        specs = [
            ("Tempered", (13, 22)),
            ("Blasting", (22, 34)),
            ("Rotund", (112,)),
            ("of the Remora", (7.5,)),
            ("of the Ice", (40,)),
            ("of Exile", (23,)),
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
        s3 = (
            ("of Exile", (23,))
            if attr_focus == "chaos"
            else (("of the Jaguar", (29,)) if attr_focus == "dex" else ("of the Leviathan", (29,)))
        )
        res1 = ("of the Ice", (40,)) if cold_instead_of_fire else ("of Magma", (40,))
        specs = [
            ("Tempered", (13, 22)),
            ("Blasting", (22, 34)),
            ("Rotund", (112,)),
            res1,
            ("of the Lightning", (40,)),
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
        specs = [
            ("Athlete's", (152,)),
            ("Abating", (285,)),
            ("of Tzteosh", (43,)),
            ("of the Ice", (40,)),
            ("of the Lightning", (40,)),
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


def aggregate_gear(items: list[LiteralItem], giants_blood: bool = True, weapon_attr_red_pct: float = 0.0) -> dict:
    """Aggregate gear stats directly via `core.item_model.aggregate_loadout` (returns legacy dict schema)."""
    # Preserve strict Limited-to-1 augment uniqueness check across all equipped slots.
    seen_limited: dict[str, str] = {}
    for it in items:
        for ak in it.augments or []:
            aname = AUGMENTS[ak].name if ak in AUGMENTS else ak
            if ak in LIMITED_1_AUGMENTS or aname in LIMITED_1_AUGMENTS:
                assert aname not in seen_limited, (
                    f"Illegal duplicate Limited-to-1 augment '{aname}' in {it.slot} (already in {seen_limited[aname]})!"
                )
                seen_limited[aname] = it.slot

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
        # Match legacy 3x 2H weapon requirement scaling cleanly.
        for it in items:
            base = BASES.get(it.base_name)
            if base is not None and base.item_class == "Two Hand Swords":
                mult = 3.0 * (1.0 - weapon_attr_red_pct / 100.0)
                req_str = max(req_str, math.floor(it.req_str * mult))
                req_dex = max(req_dex, math.floor(it.req_dex * mult))
                req_int = max(req_int, math.floor(it.req_int * mult))

    return {
        "weapon_base": weapon.base_name,
        "is_dw": agg.is_dual_wield,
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
        "global": dict(agg.global_stats),
    }
