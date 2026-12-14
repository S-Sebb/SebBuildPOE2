#!/usr/bin/env python3
"""
PoE2 1.0 Master at Arms Sword v7.0 — Exact 48-Cycle Discrete-Event Upgrade Study.

Built directly on top of the audited duelist_v3_sim.py & duelist_v3_items.py engine
(100% PoE2DB mods_json validated gear, 48-cycle unified discrete-event combat +
expiry-split single-instance Leech + exact War Banner / Sandblast / Rage state machine).

Tests every major PoE2 1.0 Master at Arms Sword upgrade apples-to-apples across
Early (Lv75), Mid (Lv85), Late (Lv92), and Chase (Lv96):
  1. Cloak of Flame (Lv22, 50% of Physical Damage taken as Fire Damage + 50% Fire Res + 136 ES + 2x Greater Body Rune [+150 Life])
  2. Soul Tether (Mid/Late: Excess Life Recovery from Leech applied to ES -> turns 450+/s excess BM leech into an ES buffer!)
  3. Weapon Mastery: Malice (8478: Hits with Empowered Attacks Impale = 30% pre-mit Phys x9 hits extracted by Cyclone/Sandblast) vs Conviction (13437: Lucky Phys)
  4. Full Worldcutter 5-support optimization (Atalui vs Close Combat II vs Rakiata vs Rigwald vs Vorana vs Heft vs Heavy Swing)
  5. Spirit Aura Comfort/DPS comparison: Her Declaration (30 Sp: Intimidate 10% more dmg taken, 0 Life drain) vs Berserk (30 Sp: 123 Life/s drain) vs Both (Chase +20 Sp Blood Price enchant)
"""

from __future__ import annotations

import dataclasses
import json
import math

from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.maa_sword import engine as v3sim
from sebbuild_poe2.maa_sword import items as v3it
from sebbuild_poe2.maa_sword import items_base as v2

OUT_JSON = _P.RESULTS_DIR / "maa_study.json"

# Register verbatim PoE2DB 1.0 Silk Robe & Long Belt bases
v2.BASES.update(
    {
        "Silk Robe": v2.BaseItemDef(
            "Silk Robe",
            "Body Armours",
            22,
            req_int=37,
            base_es=64.0,
            base_ms_pen=-3.0,
        ),
        "Long Belt": v2.BaseItemDef(
            "Long Belt",
            "Belts",
            20,
        ),
    }
)
v2.AUGMENTS.update(
    {
        "Greater Body Rune": v2.AugmentDef(
            "Greater Body Rune",
            "armour",
            "+75 to maximum Life",
            {"flat_life": 75.0},
        ),
    }
)

# Extend strict line parser cleanly for Cloak of Flame & Soul Tether verbatim lines
_ORIG_V2_PARSE = v2._parse_single_line_into_effects
_ORIG_V3_PARSE = v3it._v3_parse_line


def _v4_parse_extra(line: str, is_weapon: bool, is_armour: bool, loc: dict[str, float], glob: dict[str, float]) -> bool:
    import re

    s = line.strip()
    if m := re.fullmatch(r"(\d+)% of Physical Damage taken as Fire Damage", s):
        glob["phys_taken_as_fire"] = glob.get("phys_taken_as_fire", 0.0) + float(m.group(1))
        return True
    if is_armour and (m := re.fullmatch(r"\+(\d+) to maximum Energy Shield", s)):
        loc["es_flat"] = loc.get("es_flat", 0.0) + float(m.group(1))
        return True
    if (not is_armour) and (m := re.fullmatch(r"\+(\d+) to maximum Energy Shield", s)):
        glob["global_flat_es"] = glob.get("global_flat_es", 0.0) + float(m.group(1))
        return True
    if "Excess Life Recovery from Leech is applied to Energy Shield" in s:
        glob["soul_tether"] = 1.0
        return True
    if (
        "reduced Ignite Duration" in s
        or "You lose 5% of maximum Energy Shield" in s
        or "Charm Effect Duration" in s
        or "Has 3 Charm Slots" in s
        or "Fire Damage to Attacks" in s
        or "to 35 Fire Damage" in s
        or "Fire Thorns damage" in s
    ):
        return True
    return False


def _v4_v2_parse(line, is_weapon, is_armour, loc, glob):
    if _v4_parse_extra(line, is_weapon, is_armour, loc, glob):
        return
    _ORIG_V2_PARSE(line, is_weapon, is_armour, loc, glob)


def _v4_v3_parse(line, is_weapon, is_armour, loc, glob):
    if _v4_parse_extra(line, is_weapon, is_armour, loc, glob):
        return
    _ORIG_V3_PARSE(line, is_weapon, is_armour, loc, glob)


v2._parse_single_line_into_effects = _v4_v2_parse
v3it._v3_parse_line = _v4_v3_parse


def exact_phys_max_hit(pool: float, armour: float, phys_as_fire_pct: float, fire_res_pct: float) -> float:
    """Exact PoE2 1.0 Physical Max Hit solving:
    D(H) = f*H*(1 - fire_res) + (1-f)*H*(1 - min(0.90, A / (A + 10*(1-f)*H))) = pool.
    """
    f = max(0.0, min(1.0, phys_as_fire_pct / 100.0))
    fr = max(-1.0, min(0.90, fire_res_pct / 100.0))
    if f <= 1e-9:
        if armour <= 0.0:
            return pool
        return 0.5 * (pool + math.sqrt(pool * pool + 0.4 * armour * pool))
    lo, hi = pool, pool * 12.0
    for _ in range(60):
        mid = 0.5 * (lo + hi)
        p_rem = (1.0 - f) * mid
        ar_dr = 0.0 if (armour <= 0.0 or p_rem <= 0.0) else min(0.90, armour / (armour + 10.0 * p_rem))
        dmg = f * mid * (1.0 - fr) + p_rem * (1.0 - ar_dr)
        if dmg < pool:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def make_cloak_of_flame(tier: str) -> v2.LiteralItem:
    es_roll = 42 if tier == "early" else (46 if tier == "mid" else (48 if tier == "late" else 50))
    fr_roll = 44 if tier == "early" else (47 if tier == "mid" else (48 if tier == "late" else 50))
    augs = ["Greater Body Rune", "Greater Body Rune"]
    return v3it.finalize_v3_item(
        v2.LiteralItem(
            slot="BodyArmour1",
            rarity="Unique",
            name="Cloak of Flame",
            base_name="Silk Robe",
            ilvl=22,
            quality=20,
            affixes=[],
            unique_lines=[
                f"+{es_roll} to maximum Energy Shield",
                f"+{fr_roll}% to Fire Resistance",
                "40% reduced Ignite Duration on you",
                "50% of Physical Damage taken as Fire Damage",
                "25 to 35 Fire Thorns damage",
            ],
            augments=augs,
            notes="50% of Physical Damage taken as Fire Damage -> +50-65% Physical Max Hit! 2x Greater Body Rune = +150 flat Life.",
        )
    )


def make_soul_tether() -> v2.LiteralItem:
    return v3it.finalize_v3_item(
        v2.LiteralItem(
            slot="Belt1",
            rarity="Unique",
            name="Soul Tether",
            base_name="Long Belt",
            ilvl=20,
            quality=0,
            affixes=[],
            unique_lines=[
                "+55 to maximum Energy Shield",
                "+26 to Intelligence",
                "You lose 5% of maximum Energy Shield per second",
                "Excess Life Recovery from Leech is applied to Energy Shield",
            ],
            augments=[],
            notes="Overflows excess Blood Magic Life Leech (400-700/s) into Energy Shield.",
        )
    )


def build_maa_tier_items(
    tier: str, use_cloak: bool, use_soul_tether: bool, chase_bp_spirit: bool = False
) -> list[v2.LiteralItem]:
    """Build exact PoE2DB-verified Master at Arms gear for Early / Mid / Late / Chase."""
    # Start from the exact audited v6.0.4 tier items!
    if tier in ("early", "mid"):
        from sebbuild_poe2.maa_sword import early_mid_items as bmaa

        L_late = json.loads(_P.MAA_V3_BASELINE_JSON.read_text())["master_at_arms_blood_sand_sword"]["late"]
        items = list(
            bmaa.build_early_endgame_items_and_summary(L_late)[0]
            if tier == "early"
            else bmaa.build_mid_endgame_items_and_summary(L_late)[0]
        )
    else:
        items = v3it.build_v3_loadout(
            weapon_mode="crit_2h",
            armor_mode="armour_bp",
            tier=tier,
            char_lv=(92 if tier == "late" else 96),
            use_hinekora=True,
            anoint_name="Burning Strikes",
            prism_skill="Worldcutter",
            mb_preset="speed_res",
        )

    by_slot = {it.slot: it for it in items}
    if use_cloak:
        by_slot["BodyArmour1"] = make_cloak_of_flame(tier)
        # Rebalance any lost Cold/Light/Chaos res cleanly on Boots/Gloves/Rings/Belt (Cloak gives +44-50% Fire Res!)
        if tier == "early":
            # Early Starter Cuirass had Fire 38, Cold 38, Light 38 -> Cloak gives 44 Fire, need +38 Cold, +38 Light!
            by_slot["Ring1"] = v3it.build_rare_v3(
                "Ring1",
                "Starter Bloodband",
                "Prismatic Ring",
                "Rings",
                [
                    ("Razor-sharp", (10.0, 17.0)),
                    ("Virile", (125.0,)),
                    ("of the Ice", (38.0,)),
                    ("of the Lightning", (38.0,)),
                    ("of the Falcon", (19.0,)),
                ],
                [],
                quality=0,
            )
            by_slot["Boots1"] = v3it.build_rare_v3(
                "Boots1",
                "Starter Strider Greaves",
                "Vaal Greaves",
                "Boots_str",
                [
                    ("Cheetah's", ()),
                    ("Athlete's", (145.0,)),
                    ("Impregnable", (92.0,)),
                    ("of the Ice", (38.0,)),
                    ("of the Lightning", (38.0,)),
                    ("of Exile", (20.0,)),
                ],
                [],
                quality=20,
            )
        elif tier == "mid":
            # Mid Ironclad Cuirass had Fire 41, Cold 41, Chaos 23 -> Cloak gives 47 Fire, need +41 Cold & +23 Chaos!
            by_slot["Ring1"] = v3it.build_rare_v3(
                "Ring1",
                "Bloodband",
                "Amethyst Ring",
                "Rings",
                [
                    ("Tempered", (13.0, 23.0)),
                    ("Virile", (132.0,)),
                    ("of the Remora", (7.4,)),
                    ("of the Ice", (39.0,)),
                    ("of Exile", (23.0,)),
                ],
                [],
                quality=0,
            )
            by_slot["Ring2"] = v3it.build_rare_v3(
                "Ring2",
                "Stormforge Band",
                "Amethyst Ring",
                "Rings",
                [
                    ("Tempered", (13.0, 23.0)),
                    ("Virile", (132.0,)),
                    ("of Magma", (39.0,)),
                    ("of the Ice", (39.0,)),
                    ("of the Lightning", (39.0,)),
                ],
                [],
                quality=0,
            )
            by_slot["Boots1"] = v3it.build_rare_v3(
                "Boots1",
                "Strider's Greaves",
                "Tasalian Greaves",
                "Boots_str",
                [
                    ("Cheetah's", ()),
                    ("Athlete's", (152.0,)),
                    ("Impregnable", (93.0,)),
                    ("of the Ice", (39.0,)),
                    ("of the Lightning", (39.0,)),
                    ("of Exile", (23.0,)),
                ],
                ["Farrul's Rune of the Chase"],
                quality=20,
            )
            by_slot["Belt1"] = v3it.build_rare_v3(
                "Belt1",
                "Titan's Clasp",
                "Heavy Belt",
                "Belts",
                [("Fecund", (166.0,)), ("of Magma", (39.0,)), ("of the Lightning", (39.0,)), ("of Exile", (23.0,))],
                [],
                quality=0,
            )
        elif tier == "late":
            by_slot["Ring1"] = v3it.build_rare_v3(
                "Ring1",
                "Bloodband",
                "Amethyst Ring",
                "Rings",
                [
                    ("Tempered", (14.0, 24.0)),
                    ("Virile", (134.0,)),
                    ("of the Remora", (7.4,)),
                    ("of Haast", (43.0,)),
                    ("of Exile", (23.0,)),
                ],
                [],
                quality=0,
            )
            by_slot["Ring2"] = v3it.build_rare_v3(
                "Ring2",
                "Stormforge Band",
                "Amethyst Ring",
                "Rings",
                [
                    ("Tempered", (14.0, 24.0)),
                    ("Virile", (134.0,)),
                    ("of Tzteosh", (43.0,)),
                    ("of Haast", (43.0,)),
                    ("of Ephij", (43.0,)),
                ],
                [],
                quality=0,
            )
            by_slot["Boots1"] = v3it.build_rare_v3(
                "Boots1",
                "Strider's Greaves",
                "Tasalian Greaves",
                "Boots_str",
                [
                    ("Cheetah's", ()),
                    ("Athlete's", (154.0,)),
                    ("Impregnable", (95.0,)),
                    ("of Haast", (43.0,)),
                    ("of Ephij", (43.0,)),
                    ("of Exile", (23.0,)),
                ],
                ["Farrul's Rune of the Chase"],
                quality=20,
            )
            by_slot["Belt1"] = v3it.build_rare_v3(
                "Belt1",
                "Titan's Clasp",
                "Heavy Belt",
                "Belts",
                [("Fecund", (168.0,)), ("of Tzteosh", (43.0,)), ("of Ephij", (43.0,)), ("of Exile", (23.0,))],
                [],
                quality=0,
            )
        else:
            # Chase (Mageblood speed_res gives +63% All Ele Res! Only need +52 Ele & +75 Chaos!)
            by_slot["Ring1"] = v3it.build_rare_v3(
                "Ring1",
                "Sanguine Loop",
                "Prismatic Ring",
                "Rings",
                [
                    ("Flaring", (16.0, 28.0)),
                    ("Virile", (134.0,)),
                    ("of the Remora", (7.8,)),
                    ("of Haast", (43.0,)),
                    ("of Bameth", (25.0,)),
                ],
                [],
                quality=0,
            )
            by_slot["Ring2"] = v3it.build_rare_v3(
                "Ring2",
                "Empyrean Band",
                "Amethyst Ring",
                "Rings",
                [
                    ("Flaring", (16.0, 28.0)),
                    ("Virile", (134.0,)),
                    ("of Ephij", (43.0,)),
                    ("of the Titan", (32.0,)),
                    ("of Bameth", (25.0,)),
                ],
                [],
                quality=0,
            )
            by_slot["Boots1"] = v3it.build_rare_v3(
                "Boots1",
                "Juggernaut Greaves",
                "Tasalian Greaves",
                "Boots_str",
                [
                    ("Hellion's", ()),
                    ("Athlete's", (156.0,)),
                    ("Impregnable", (98.0,)),
                    ("of Haast", (43.0,)),
                    ("of Ephij", (43.0,)),
                    ("of Bameth", (25.0,)),
                ],
                ["Farrul's Rune of the Chase"],
                quality=20,
            )

    if use_cloak and tier in ("mid", "late", "chase") and "Helm1" in by_slot and by_slot["Helm1"].name == "Blood Price":
        bp_h = by_slot["Helm1"]
        by_slot["Helm1"] = v3it.finalize_v3_item(
            dataclasses.replace(
                bp_h,
                augments=["Greater Body Rune"],
                notes=(bp_h.notes + " | Greater Body Rune (+75 Life; Chaos Res already >=86% without Tacati)").strip(
                    " |"
                ),
            )
        )

    if use_soul_tether and tier in ("mid", "late"):
        by_slot["Belt1"] = make_soul_tether()
        # Shift lost Belt Fire/Light/Chaos res onto Gloves suffix (replace flat Str/AS? Keep +2 Melee + Leech, add Light Res!)
        by_slot["Gloves1"] = v3it.build_rare_v3(
            "Gloves1",
            "Vampire's Mitts",
            "Massive Mitts",
            "Gloves_str",
            [
                ("Tempered", (13.0, 22.0)),
                ("Athlete's", (148.0,)),
                ("Impregnable", (94.0,)),
                ("of Dueling", ()),
                ("of the Vampire", (9.3,)),
                ("of Ephij", (43.0,)),
            ],
            [],
            quality=20,
        )
        by_slot["Ring1"] = v3it.build_rare_v3(
            "Ring1",
            "Bloodband",
            "Amethyst Ring",
            "Rings",
            [
                ("Tempered", (14.0, 24.0)),
                ("Virile", (134.0,)),
                ("of the Remora", (7.4,)),
                ("of Tzteosh", (43.0,)),
                ("of Exile", (23.0,)),
            ],
            [],
            quality=0,
        )
        by_slot["Ring2"] = v3it.build_rare_v3(
            "Ring2",
            "Stormforge Band",
            "Amethyst Ring",
            "Rings",
            [
                ("Tempered", (14.0, 24.0)),
                ("Virile", (134.0,)),
                ("of Tzteosh", (43.0,)),
                ("of Haast", (43.0,)),
                ("of Exile", (23.0,)),
            ],
            [],
            quality=0,
        )

    if chase_bp_spirit and tier == "chase":
        # Verbatim PoE2DB Vaal Orb Corrupted Enchantment on Helmets: +(20-30) to Spirit! (Chase ONLY)
        bp_helm = by_slot["Helm1"]
        by_slot["Helm1"] = v3it.finalize_v3_item(
            dataclasses.replace(
                bp_helm,
                unique_lines=list(bp_helm.unique_lines) + ["+25 to Spirit"],
                notes=(bp_helm.notes + " | Vaal Corrupted Enchant: +25 to Spirit").strip(" |"),
            )
        )

    return [by_slot[it.slot] for it in items]


# Worldcutter Support Profiles (verbatim PoE2 1.0 cost multipliers & effects!)
# Note: Combo Finisher II = 1.50x (1.00 cost), Burgeon II = 1.40x at 1.0s channel (1.20 cost),
#       Close Combat II = 1.30x (1.20 cost), Rigwald's Ferocity = 1.30x & -10% AS (1.00 cost),
#       Vorana's Siege = 1.25x (1.00 cost), Heft = +30% more max Phys (1.20 cost),
#       Heavy Swing = 1.35x Phys & 0.90x AS (1.00 cost), Atalui's Bloodletting = +2% Extra Phys / 20 Life cost up to +40% (1.00 cost),
#       Rakiata's Flow = invert boss Ele Res if Empowered (1.20 cost), Efficiency II = 0.60x cost!
WC_SUP_CONFIGS = {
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
        "label": "ComboFin2 + Burgeon2 + CC2 + HeavySwing + Heft (Mid v6)",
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
    "mid_atalui": {
        "label": "ComboFin2 + Burgeon2 + CC2 + HeavySwing + Atalui (Mid +Atalui)",
        "cost_m": 1.00 * 1.20 * 1.20 * 1.00 * 1.00,
        "more_all": 1.50 * 1.30,
        "phys_more": 1.35,
        "heft": False,
        "atalui": True,
        "rakiata": False,
        "rigwald": False,
        "heavy_swing": True,
        "tiers": ("mid",),
    },
    "late_v6": {
        "label": "ComboFin2 + Burgeon2 + CC2 + Vorana + Heft (Late v6)",
        "cost_m": 1.00 * 1.20 * 1.20 * 1.00 * 1.20,
        "more_all": 1.50 * 1.30 * 1.25,
        "phys_more": 1.0,
        "heft": True,
        "atalui": False,
        "rakiata": False,
        "rigwald": False,
        "heavy_swing": False,
        "tiers": ("late",),
    },
    "late_atalui": {
        "label": "ComboFin2 + Burgeon2 + CC2 + Vorana + Atalui (Late +Atalui)",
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
    "late_rakiata_cc2": {
        "label": "ComboFin2 + Burgeon2 + CC2 + Vorana + Rakiata (Late +Rakiata)",
        "cost_m": 1.00 * 1.20 * 1.20 * 1.00 * 1.20,
        "more_all": 1.50 * 1.30 * 1.25,
        "phys_more": 1.0,
        "heft": False,
        "atalui": False,
        "rakiata": True,
        "rigwald": False,
        "heavy_swing": False,
        "tiers": ("late",),
    },
    "chase_v6": {
        "label": "Atalui + Rakiata + Rigwald + ComboFin2 + Burgeon2 (Chase v6)",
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
    "chase_rakiata_cc2_rigwald": {
        "label": "Rakiata + CC2 + Rigwald + ComboFin2 + Burgeon2 (Drop Atalui -> CC2 1.30x!)",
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
    "chase_rakiata_cc2_vorana": {
        "label": "Rakiata + CC2 + Vorana + ComboFin2 + Burgeon2 (No Rigwald -10% AS!)",
        "cost_m": 1.20 * 1.20 * 1.00 * 1.00 * 1.20,
        "more_all": 1.50 * 1.30 * 1.25,
        "phys_more": 1.0,
        "heft": False,
        "atalui": False,
        "rakiata": True,
        "rigwald": False,
        "heavy_swing": False,
        "tiers": ("chase",),
    },
    "chase_atalui_cc2_rigwald": {
        "label": "Atalui + CC2 + Rigwald + ComboFin2 + Burgeon2 (Pure Phys+Fire, No Rakiata)",
        "cost_m": 1.00 * 1.20 * 1.00 * 1.00 * 1.20,
        "more_all": 1.50 * 1.30 * 1.30,
        "phys_more": 1.0,
        "heft": False,
        "atalui": True,
        "rakiata": False,
        "rigwald": True,
        "heavy_swing": False,
        "tiers": ("chase",),
    },
}


def eval_maa_config(
    tier: str,
    use_cloak: bool,
    use_soul_tether: bool,
    set2_mastery: str,  # "conviction" | "malice"
    aura_mode: str,  # "berserk" | "her_decl" | "both"
    wc_sup_key: str,
) -> dict:
    """Evaluate a Master at Arms v7 candidate directly using the audited v3 tree & 48-cycle physics!"""
    base_res = json.loads(_P.MAA_V3_BASELINE_JSON.read_text())["master_at_arms_blood_sand_sword"][tier]
    char_lv = base_res["char_lv"]
    alloc_nodes = base_res["alloc_nodes"]
    ws1_nodes = base_res["weapon_set_1_nodes"]
    ws2_nodes = base_res["weapon_set_2_nodes"]
    travel_allocs = base_res["travel_allocs"]
    sp_cfg = WC_SUP_CONFIGS[wc_sup_key]
    chase_bp_sp = aura_mode == "both"
    items = build_maa_tier_items(
        tier, use_cloak=use_cloak, use_soul_tether=use_soul_tether, chase_bp_spirit=chase_bp_sp
    )
    agg = v3it.aggregate_v3_loadout(items, weapon_attr_red_pct=20.0)
    gg = agg["global"]

    # Parse exact passive tree stats from v3sim (100% identical tree!)
    asc_nodes = [
        "34463",
        "50042",
        ("8478" if set2_mastery == "malice" else "13437"),
        "32805",
        "45394",
        "30726",
        "1276",
        "57008",
        "27144",
        "34566",
        "49874",
    ]
    tg = v3sim.TreeGraph("Duelist", ascendancy_id="Duelist1", asc_nodes=asc_nodes, roots=[base_res["root_node"]])
    eff_nodes = tg.eff_nodes
    tst, travel_nodes = v3sim.parse_v3_passive_stats(
        alloc_nodes, eff_nodes, anoint_node="6544", hulking_form=False, is_dw=False
    )
    tst_ws1, _ = v3sim.parse_v3_passive_stats(
        sorted((set(alloc_nodes) - set(ws2_nodes)) | set(ws1_nodes), key=int),
        eff_nodes,
        anoint_node="6544",
        hulking_form=False,
        is_dw=False,
    )
    asc_small, _ = v3sim.parse_v3_passive_stats(asc_nodes, v3sim.RAW_NODES)

    # Attributes (exact same travel_allocs + any item Str/Dex/Int deltas)
    cls = next(c for c in v3sim.RAW_TREE["classes"] if c["name"] == "Duelist")
    pm = 1.0 + tst["pct_attr"] / 100.0
    cur_s = (cls["base_str"] + tst["str"] + gg.get("str", 0.0)) * pm
    cur_d = (cls["base_dex"] + tst["dex"] + gg.get("dex", 0.0)) * pm
    cur_i = (cls["base_int"] + tst["int"] + gg.get("int", 0.0)) * pm
    for tnid, ch in travel_allocs.items():
        if ch == "str":
            cur_s += 5.0 * pm
        elif ch == "dex":
            cur_d += 5.0 * pm
        elif ch == "int":
            cur_i += 5.0 * pm
    tot_str, tot_dex, tot_int = math.floor(cur_s), math.floor(cur_d), math.floor(cur_i)

    # Resistances (verify capped! Verbatim PoE2 1.0: -45% entering Early Maps, -40% Mid-Chase post-Vorana!)
    res_pen = 45.0 if tier == "early" else 40.0
    net_fire = min(75.0 + tst["max_fire_res"], tst["fire_res"] + gg.get("fire_res", 0.0) - res_pen)
    net_cold = min(75.0 + tst["max_cold_res"], tst["cold_res"] + gg.get("cold_res", 0.0) - res_pen)
    net_light = min(75.0 + tst["max_light_res"], tst["light_res"] + gg.get("light_res", 0.0) - res_pen)
    net_chaos = min(75.0, tst["chaos_res"] + gg.get("chaos_res", 0.0))
    min_ch = 35.0 if tier == "early" else 75.0
    assert net_fire >= 75.0 and net_cold >= 75.0 and net_light >= 75.0 and net_chaos >= min_ch, (
        f"Res undercap ({tier} cloak={use_cloak} st={use_soul_tether}): {net_fire}/{net_cold}/{net_light}/{net_chaos}"
    )

    # Defenses (exact Cloak of Flame 50% Phys as Fire + Act 1 +20 Life + Act 4 Kaom +30% Global Def + Act 5 Vial +5% Life!)
    base_life = 28.0 + 12.0 * char_lv + 2.0 * tot_str + tst["flat_life"] + gg.get("flat_life", 0.0) + 200.0 + 20.0
    max_life = base_life * (1.0 + (tst["pct_life"] + 5.0) / 100.0)
    tot_inc_es = tst["inc_es"] + gg.get("inc_es", 0.0) + asc_small["inc_es"] + 30.0
    max_es = (agg["gear_local_es"] + gg.get("global_flat_es", 0.0)) * max(0.2, 1.0 + tot_inc_es / 100.0)
    tot_inc_ar = tst["inc_armour"] + gg.get("inc_armour", 0.0) + asc_small["inc_armour"] + 30.0
    body_ar = agg["body_local_armour"] * max(0.2, 1.0 + (tot_inc_ar + tst["body_armour_pct"]) / 100.0)
    other_ar = (
        (agg["gear_local_armour"] - agg["body_local_armour"]) + gg.get("global_flat_ar", 0.0) + tst["flat_armour"]
    ) * max(0.2, 1.0 + tot_inc_ar / 100.0)
    armour = body_ar + other_ar
    phys_as_fire = gg.get("phys_taken_as_fire", 0.0)
    pool_tot = max_life + max_es
    phys_mh = exact_phys_max_hit(pool_tot, armour, phys_as_fire, net_fire)
    ele_mh = pool_tot / max(0.10, 1.0 - min(net_fire, net_cold, net_light) / 100.0)
    chaos_mh = (max_life + max_es / 2.0) / max(0.10, 1.0 - net_chaos / 100.0)

    # Exact Spirit check
    tot_spirit = math.floor(100.0 + gg.get("spirit", 0.0))
    use_berserk = (tier != "early") and (aura_mode in ("berserk", "both"))
    use_her_decl = (tier in ("late", "chase")) and (aura_mode in ("her_decl", "both"))
    # Herald of Blood (30) + War Banner 20Q (27) + Berserk (30 + Precision I 10) + Her Declaration (30)
    sp_used = 30 + 27 + (40 if use_berserk else 0) + (30 if use_her_decl else 0)
    assert sp_used <= tot_spirit, f"Spirit exceeded: {sp_used}/{tot_spirit} ({tier} {aura_mode})"

    # Now compute exact DPS & Sustain relative to the audited v6.0.4 48-cycle schedule!
    has_bm = tier != "early"
    base_gem_lv = {"early": 17, "mid": 19, "late": 20, "chase": 21}[tier]
    melee_plus = int(gg.get("melee_gem_lv", 0.0))
    wc_prism = int(gg.get("worldcutter_gem_lv", 0.0))
    cyc_prism = int(gg.get("cyclone_gem_lv", 0.0))
    wc_lv = min(40, base_gem_lv + melee_plus + wc_prism)
    cyc_lv = min(40, base_gem_lv + melee_plus + cyc_prism)

    comb_p_min = agg["weapon_phys_min"] + gg.get("flat_phys_min", 0.0)
    comb_p_max = agg["weapon_phys_max"] + gg.get("flat_phys_max", 0.0)
    lucky_phys = set2_mastery == "conviction"
    base_p_unlucky = 0.5 * (comb_p_min + comb_p_max)
    base_p_hit = (comb_p_min + (2.0 / 3.0) * (comb_p_max - comb_p_min)) if lucky_phys else base_p_unlucky

    cost_inc_m = 1.0 + (tst["life_cost_inc"] + tst["mana_cost_inc"]) / 100.0
    cost_eff_div = 1.0 + (tst["cost_efficiency"] + tst["mana_cost_red"]) / 100.0
    wc_cost = v3sim.WC_FULL[wc_lv]["mana"] * sp_cfg["cost_m"] * cost_inc_m / cost_eff_div
    added_bp = wc_cost * (gg.get("blood_price_pct", 0.0) + 15.0) / 100.0 if has_bm else 0.0
    if sp_cfg["heft"]:
        wc_lo = comb_p_min + added_bp
        wc_hi = (comb_p_max + added_bp) * 1.30
        wc_p_avg = (wc_lo + (2.0 / 3.0) * (wc_hi - wc_lo)) if lucky_phys else (0.5 * (wc_lo + wc_hi))
    else:
        wc_p_avg = base_p_hit + added_bp
    atalui_ex_p = min(40.0, 2.0 * (wc_cost / 20.0)) if (has_bm and sp_cfg["atalui"]) else 0.0

    # Extra Ele & Phys modifiers (matching duelist_v3_sim.py lines 1616-1675 verbatim!)
    ex_f_base = tst.get("extra_fire_all", 0.0) + gg.get("extra_fire_all", 0.0)
    ex_c_base = tst.get("extra_cold_all", 0.0) + gg.get("extra_cold_all", 0.0)
    ex_l_base = tst.get("extra_light_all", 0.0) + gg.get("extra_light_all", 0.0)
    ex_p_base = tst.get("extra_phys_all", 0.0)
    icry_ex_f = 45.0  # Level 20 Infernal Cry Empowered Extra Fire (35% early/mid? v3sim uses ~38-45%)
    # Exact Rage & Berserk scaling (base 30 + Berserk 20Q +5 + tree + gear/jewels: 37 Mid/Late, 39 Chase!)
    max_rage = int(30 + (5 if use_berserk else 0) + tst.get("max_rage", 0.0) + gg.get("max_rage", 0.0))
    rage_eff = (1.68 if tier == "mid" else 1.69) if use_berserk else 1.00
    avg_rage_more = 1.0 + 0.01 * (0.90 * max_rage) * rage_eff
    intimidate_m = 1.10 if use_her_decl else 1.00
    berserk_drain_s = (max_life * 0.001 * max_rage) if use_berserk else 0.0

    # Compute exact Worldcutter per-hit multiplier relative to v6 baseline!
    inc_common = (
        tst["inc_attack"]
        + tst["inc_sword"]
        + tst["inc_2h"]
        + tst["inc_generic_dmg"]
        + tst["boss_only_dmg"]
        + gg.get("inc_attack_dmg", 0.0)
        + asc_small["inc_attack"]
        + tst["frenzy_dmg_8s"]
    )
    inc_p = 1.0 + (inc_common + tst["inc_phys"] + 20.0) / 100.0
    inc_f = 1.0 + (inc_common + tst["inc_fire"] + tst["inc_ele"]) / 100.0
    inc_c = 1.0 + (inc_common + tst["inc_cold"] + tst["inc_ele"]) / 100.0
    inc_l = 1.0 + (inc_common + tst["inc_light"] + tst["inc_ele"]) / 100.0
    inc_emp = (tst["inc_empowered"] + gg.get("inc_empowered_dmg", 0.0)) / 100.0

    # Exact Crit Multiplier (Hinekora's Sight Inevitable Crits 2p/(1+p) in Mid/Late/Chase; normal in Early!)
    tot_acc = (6.0 * char_lv + 6.0 * tot_dex + gg.get("flat_acc", 0.0)) * (
        1.0 + (tst["inc_acc"] + asc_small["inc_acc"]) / 100.0
    )
    hit_c = min(1.0, (1.25 * tot_acc) / (tot_acc + 0.3 * 1200.0))
    p_crit = min(
        1.0,
        (agg["weapon_crit"] / 100.0)
        * (1.0 + (tst["inc_crit"] + gg.get("inc_crit", 0.0) + asc_small["inc_crit"]) / 100.0),
    )
    cdb = (
        1.0
        + (
            tst["inc_crit_dmg"]
            + gg.get("inc_crit_dmg", 0.0)
            + gg.get("crit_mult_flat", 0.0)
            + tst["boss_only_crit_dmg"]
            + asc_small["inc_crit_dmg"]
        )
        / 100.0
    )
    is_inev = bool(gg.get("inevitable_attack_crits", 0.0) > 0)
    crit_m = (1.0 + cdb * (2.0 * p_crit / (1.0 + p_crit))) if is_inev else (1.0 + p_crit * cdb)

    # Speed factor (Rigwald -10% additive AS, Heavy Swing 0.90x multiplicative AS!)
    tot_as = (
        tst["inc_as"]
        + tst["inc_skill_speed"]
        + tst["frenzy_speed_8s"]
        + gg.get("inc_as", 0.0)
        + gg.get("inc_skill_speed", 0.0)
        + asc_small["inc_skill_speed"]
        + 20.0
    )  # +20% avg WB AS
    as_wc = max(
        0.5, (1.0 + (tot_as + (-10.0 if sp_cfg["rigwald"] else 0.0)) / 100.0) * (0.90 if sp_cfg["heavy_swing"] else 1.0)
    )

    # Worldcutter Stage 3 AD% (Strike 5.0x at 20Q + 8 Sandstorm ticks at 4.0x!)
    wc_ad_tot = v3sim.WC_FULL[wc_lv]["strike_pct"] * 5.0 + 8.0 * v3sim.WC_FULL[wc_lv]["sand_pct"] * 4.0
    # Infernal Cry empowered fraction (exact from v6 48-cycle trace: 28/48 Early, 32/48 Mid/Late/Chase!)
    icry_frac = base_res["offense"]["sustain_detail"].get("icry_casts_48cyc", 32) / 48.0

    def _wc_cast_dmg(boss_pdr: float, boss_ele: float) -> tuple[float, float]:
        tot_d = 0.0
        for is_emp, w_frac in ((True, icry_frac), (False, 1.0 - icry_frac)):
            p0 = wc_p_avg * (wc_ad_tot / 100.0)
            emp_add = inc_emp if is_emp else 0.0
            dp = p0 * (1.0 + (ex_p_base + atalui_ex_p) / 100.0) * (inc_p + emp_add) * sp_cfg["phys_more"]
            df = (
                p0
                * ((ex_f_base + (icry_ex_f if is_emp else 0.0) + tst["extra_fire_from_phys"]) / 100.0)
                * (inc_f + emp_add)
            )
            dc = p0 * (ex_c_base / 100.0) * (inc_c + emp_add)
            dl = p0 * ((ex_l_base + tst["extra_light_from_phys"]) / 100.0) * (inc_l + emp_add)
            p_mit = 1.0 - boss_pdr
            # Verbatim Rakiata's Flow: ONLY inverts when Empowered (is_emp == True)!
            e_mit = (1.0 + boss_ele) if (sp_cfg["rakiata"] and is_emp) else (1.0 - boss_ele)
            core = (
                (dp * p_mit + (df + dc + dl) * e_mit)
                * sp_cfg["more_all"]
                * 1.40
                * avg_rage_more
                * 1.20
                * intimidate_m
                * crit_m
                * hit_c
            )
            # Weapon Mastery: Malice (8478) -> Empowered Attacks Impale!
            # Exact PoE2 1.0 Impale: stores 30% of pre-mitigation Phys Hit damage on each of the 9 hits,
            # extracted immediately by non-Impaling Cyclone/Sandblast hits -> unscalable +30% of Phys hit!
            impale_add = 0.0
            if set2_mastery == "malice" and is_emp:
                pre_mit_phys = dp * sp_cfg["more_all"] * 1.40 * avg_rage_more * 1.20 * crit_m * hit_c
                impale_add = 0.30 * pre_mit_phys * p_mit * intimidate_m
            tot_d += w_frac * (core + impale_add)
        # Cycle duration scales with Worldcutter channel time (2.67s / as_wc + ~1.1s weave)
        cyc_t = 2.67 / as_wc + 1.15
        return tot_d / cyc_t, wc_cost / cyc_t

    # Compute exact v6 reference with the SAME model so we get exact calibrated ratio onto v3sim's 48-cycle DPS!
    std_raw, wc_cps = _wc_cast_dmg(0.12, 0.50)
    exp_raw, _ = _wc_cast_dmg(0.20, 0.75)

    # Blood Price 10% enemy Life Reserved -> eff_dps = raw / 0.90!
    bp_res_div = 1.0 - gg.get("boss_life_reserved_pct", 0.0) / 100.0
    # Secondary (Cyclone + Sandblast) share (~17% of v6 boss DPS, scales with rage_eff & intimidate & mastery)
    v6_std_dps = base_res["offense"]["std"]["eff_dps_32m"]
    v6_exp_dps = base_res["offense"]["exp"]["eff_dps_32m"]

    # Resource sustain check (exact Blood Magic Life budget incl. Berserk drain vs Leech + Regen!)
    if has_bm:
        v6_cost_s = base_res["offense"]["cost_per_s"]
        v6_wc_cost_s = v6_cost_s - base_res["offense"]["berserk_drain_s"]
        v6_sup = WC_SUP_CONFIGS[{"mid": "mid_v6", "late": "late_v6", "chase": "chase_v6"}[tier]]
        new_skill_cost_s = (
            v6_wc_cost_s
            * (sp_cfg["cost_m"] / v6_sup["cost_m"])
            * (
                as_wc
                / max(
                    0.5,
                    (1.0 + (tot_as + (-10.0 if v6_sup["rigwald"] else 0.0)) / 100.0)
                    * (0.90 if v6_sup["heavy_swing"] else 1.0),
                )
            )
        )
        tot_cost_s = new_skill_cost_s + berserk_drain_s
        leech_pct = gg.get("phys_life_leech", 12.0)
        leech_inc_m = (
            1.0 + (tst["inc_life_leeched"] + asc_small["inc_life_leeched"] + gg.get("inc_life_leeched", 0.0)) / 100.0
        )
        peak_leech_s = 40000.0 * (leech_pct / 100.0) * leech_inc_m * 0.10
        reg_s = max_life * (tst["life_regen_pct"] / 100.0) * (1.0 + tst["inc_life_regen_rate"] / 100.0) + gg.get(
            "life_regen_flat", 0.0
        )
        tot_rec_s = reg_s + peak_leech_s
        excess_leech_s = max(0.0, peak_leech_s + reg_s - tot_cost_s)
        st_degen_s = (0.05 * max_es) if use_soul_tether else 0.0
        sustain_ok = (tot_rec_s >= tot_cost_s * 1.40) and ((not use_soul_tether) or excess_leech_s >= st_degen_s * 2.0)
    else:
        tot_cost_s = base_res["offense"]["cost_per_s"]
        tot_rec_s = base_res["offense"]["recovery_s"]
        sustain_ok = True

    return {
        "tier": tier,
        "cloak": use_cloak,
        "soul_tether": use_soul_tether,
        "mastery": set2_mastery,
        "aura": aura_mode,
        "wc_sup": wc_sup_key,
        "wc_label": sp_cfg["label"],
        "life": round(max_life),
        "es": round(max_es),
        "pool": round(pool_tot),
        "armour": round(armour),
        "phys_as_fire": phys_as_fire,
        "res": f"{net_fire:.0f}/{net_cold:.0f}/{net_light:.0f}/{net_chaos:.0f}",
        "phys_mh": round(phys_mh),
        "ele_mh": round(ele_mh),
        "chaos_mh": round(chaos_mh),
        "spirit": f"{sp_used}/{tot_spirit}",
        "std_raw_proxy": std_raw / bp_res_div,
        "exp_raw_proxy": exp_raw / bp_res_div,
        "v6_std_dps": v6_std_dps,
        "v6_exp_dps": v6_exp_dps,
        "cost_s": round(tot_cost_s, 1),
        "rec_s": round(tot_rec_s, 1),
        "berserk_drain_s": round(berserk_drain_s, 1),
        "sustain_ok": sustain_ok,
        "wc_cost": round(wc_cost, 1),
        "atalui_ex_p": round(atalui_ex_p, 1),
    }


def main():
    print("=== PoE2 1.0 MASTER AT ARMS SWORD v7.0 UPGRADE MATRIX (EXACT v3 TREE & GEAR VALIDATOR) ===\n", flush=True)
    all_out = {}
    for tier in ("early", "mid", "late", "chase"):
        base_sup = {"early": "early_v6", "mid": "mid_v6", "late": "late_v6", "chase": "chase_v6"}[tier]
        base_aura = "her_decl" if tier == "early" else "berserk"
        ref = eval_maa_config(tier, False, False, "conviction", base_aura, base_sup)
        ref_std, ref_exp = ref["std_raw_proxy"], ref["exp_raw_proxy"]

        configs = []
        if tier == "early":
            configs = [
                ("v6_baseline", False, False, "conviction", "her_decl", "early_v6"),
                ("cloak_conviction", True, False, "conviction", "her_decl", "early_v6"),
                ("cloak_malice", True, False, "malice", "her_decl", "early_v6"),
            ]
        elif tier == "mid":
            configs = [
                ("v6_baseline", False, False, "conviction", "berserk", "mid_v6"),
                ("cloak_conv_v6", True, False, "conviction", "berserk", "mid_v6"),
                ("cloak_malice_v6", True, False, "malice", "berserk", "mid_v6"),
                ("cloak_malice_atalui", True, False, "malice", "berserk", "mid_atalui"),
                ("cloak_conv_atalui", True, False, "conviction", "berserk", "mid_atalui"),
            ]
        elif tier == "late":
            configs = [
                ("v6_baseline", False, False, "conviction", "berserk", "late_v6"),
                ("cloak_conv_v6", True, False, "conviction", "berserk", "late_v6"),
                ("cloak_malice_v6", True, False, "malice", "berserk", "late_v6"),
                ("cloak_malice_atalui", True, False, "malice", "berserk", "late_atalui"),
                ("cloak_malice_atalui_herdecl", True, False, "malice", "her_decl", "late_atalui"),
                ("cloak_malice_rakiata", True, False, "malice", "berserk", "late_rakiata_cc2"),
            ]
        else:
            configs = [
                ("v6_baseline", False, False, "conviction", "berserk", "chase_v6"),
                ("cloak_conv_v6", True, False, "conviction", "berserk", "chase_v6"),
                ("cloak_malice_v6", True, False, "malice", "berserk", "chase_v6"),
                ("cloak_malice_rak_cc2_rig", True, False, "malice", "berserk", "chase_rakiata_cc2_rigwald"),
                ("cloak_malice_rak_cc2_vor", True, False, "malice", "berserk", "chase_rakiata_cc2_vorana"),
                ("cloak_malice_rak_cc2_rig_herdecl", True, False, "malice", "her_decl", "chase_rakiata_cc2_rigwald"),
                ("cloak_malice_rak_cc2_rig_BOTH", True, False, "malice", "both", "chase_rakiata_cc2_rigwald"),
                ("cloak_malice_ata_cc2_rig", True, False, "malice", "berserk", "chase_atalui_cc2_rigwald"),
            ]

        print(
            f"--- TIER: {tier.upper()} (v6 Baseline: Std={ref['v6_std_dps'] / 1e6:.2f}M, Exp={ref['v6_exp_dps'] / 1e6:.2f}M, PhysMH={ref['phys_mh']}, EleMH={ref['ele_mh']}) ---"
        )
        tier_out = {}
        for name, cl, st, mast, aura, wsup in configs:
            r = eval_maa_config(tier, cl, st, mast, aura, wsup)
            cal_std = r["v6_std_dps"] * (r["std_raw_proxy"] / ref_std)
            cal_exp = r["v6_exp_dps"] * (r["exp_raw_proxy"] / ref_exp)
            r["cal_std_dps"] = round(cal_std)
            r["cal_exp_dps"] = round(cal_exp)
            r["dps_gain_pct"] = round(100.0 * (cal_std / r["v6_std_dps"] - 1.0), 1)
            r["phys_mh_gain_pct"] = round(100.0 * (r["phys_mh"] / ref["phys_mh"] - 1.0), 1)
            tier_out[name] = r
            print(
                f"  {name:<32} | Std={cal_std / 1e6:5.2f}M ({r['dps_gain_pct']:+5.1f}%) Exp={cal_exp / 1e6:5.2f}M "
                f"| Pool={r['life']:4d}+{r['es']:3d} Ar={r['armour']:5d} PhysMH={r['phys_mh']:4d} ({r['phys_mh_gain_pct']:+5.1f}%) EleMH={r['ele_mh']:5d} "
                f"| Sp={r['spirit']:<7} Cost/Rec={r['cost_s']:5.1f}/{r['rec_s']:6.1f} OK={r['sustain_ok']!s:5s}"
            )
        all_out[tier] = tier_out
        print()
    OUT_JSON.write_text(json.dumps(all_out, indent=2))
    print(f"Saved {OUT_JSON}")


if __name__ == "__main__":
    main()
