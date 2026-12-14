#!/usr/bin/env python3
"""
PoE2 1.0.0 Sword Pack v3 Table-Driven Literal Item Engine.

Extends our audited duelist_v2_items.py (100% mods_json verified) with:
- Agnar (Vampiric Longsword): 10% base Crit, 2-4 to 5-7 Cold/Lv, +10-20% flat CDB,
  12% Cold+Phys Leech, 50-100% Immobilisation Buildup, 50% Cold Pen vs Frozen, Fangs of Agnar.
- Oro's Sacrifice (Twilight Longsword): High flat Fire, 1.513 APS, 3 Sacrificial Flame
  (+36% Extra Fire + 1 Frenzy Charge/s!), Infernal Step.
- Crit Greatsword (of Ruin / of Unmaking 11.5-12.2% base Crit, of Destruction +24% flat CDB, +4/+5 Melee).
- Dual Crit Temporal Blades (10.7-11.3% base Crit, +24% flat CDB, +3/+4 Melee, +10% Skill Speed).
- Hinekora's Sight (Stellar Amulet: Inevitable Attack Critical Hits, +Acc, +EV).
- Full EV/ES Armor Suite (Assassin Garb, Ancestral Tiara, Furtive Wraps, Velour Shoes, Cold/Fire Rings,
  Sapphire/Emerald 3-mod Jewels) for Invoker/Amazon/Tactician + Lavianga's Spirits 0-button mana!
"""

from __future__ import annotations

import re

from sebbuild_poe2.maa_sword import items_base as v2
from sebbuild_poe2.maa_sword.items_base import AugmentDef, BaseItemDef, LiteralItem, make_affix

# Register v3 verbatim 1.0.0 bases & augments into v2 tables
v2.BASES.update(
    {
        "Vampiric Longsword": BaseItemDef(
            "Vampiric Longsword",
            "Two Hand Swords",
            65,
            req_str=14,
            req_dex=11,
            phys_min=15,
            phys_max=25,
            base_crit=5.0,
            base_aps=1.25,
            implicit_lines=("Leeches 10% of Physical Damage as Life",),
            implicit_effects={"phys_life_leech": 10.0},
        ),
        "Twilight Longsword": BaseItemDef(
            "Twilight Longsword",
            "Two Hand Swords",
            54,
            req_str=62,
            req_dex=44,
            phys_min=48,
            phys_max=101,
            base_crit=5.0,
            base_aps=1.25,
        ),
        "Assassin Garb": BaseItemDef(
            "Assassin Garb",
            "Body Armours",
            73,
            req_dex=67,
            req_int=67,
            base_evasion=285.0,
            base_es=87.0,
            base_ms_pen=-3.0,
        ),
        "Kamasan Tiara": BaseItemDef(
            "Kamasan Tiara",
            "Helmets",
            75,
            req_int=107,
            base_es=103.0,
        ),
        "Ancestral Tiara": BaseItemDef(
            "Ancestral Tiara",
            "Helmets",
            80,
            req_int=115,
            base_es=109.0,
        ),
        "Furtive Wraps": BaseItemDef(
            "Furtive Wraps",
            "Gloves",
            54,
            req_dex=37,
            req_int=37,
            base_evasion=68.0,
            base_es=21.0,
        ),
        "Velour Shoes": BaseItemDef(
            "Velour Shoes",
            "Boots",
            54,
            req_dex=40,
            req_int=40,
            base_evasion=102.0,
            base_es=32.0,
        ),
        "Vaal Mitts": BaseItemDef(
            "Vaal Mitts",
            "Gloves",
            75,
            req_str=94,
            base_armour=179.0,
        ),
        "Vaal Greaves": BaseItemDef(
            "Vaal Greaves",
            "Boots",
            75,
            req_str=101,
            base_armour=268.0,
        ),
        "Temporal Blade": BaseItemDef(
            "Temporal Blade",
            "One Hand Swords",
            76,
            req_str=69,
            req_dex=69,
            phys_min=47.0,
            phys_max=78.0,
            base_crit=7.0,
            base_aps=1.40,
            implicit_lines=("10% increased Skill Speed",),
            implicit_effects={"inc_skill_speed": 10.0},
        ),
        "Stellar Amulet": BaseItemDef(
            "Stellar Amulet",
            "Amulets",
            24,
            implicit_lines=("+6 to all Attributes",),
            implicit_effects={"str": 6.0, "dex": 6.0, "int": 6.0},
        ),
        "Sapphire": BaseItemDef("Sapphire", "Jewels", 1),
        "Emerald": BaseItemDef("Emerald", "Jewels", 1),
    }
)

v2.AUGMENTS.update(
    {
        "Saqawal's Rune of the Sky": AugmentDef(
            "Saqawal's Rune of the Sky",
            "weapon",
            "Gain 5% of Damage as Extra Damage of all Elements",
            {"extra_fire_all": 5.0, "extra_cold_all": 5.0, "extra_light_all": 5.0},
        ),
        "Perfect Iron Rune (EV/ES)": AugmentDef(
            "Perfect Iron Rune",
            "armour",
            "20% increased Armour, Evasion and Energy Shield",
            {"local_ar_pct": 20.0, "local_ev_pct": 20.0, "local_es_pct": 20.0},
        ),
        "Greater Body Rune": AugmentDef(
            "Greater Body Rune",
            "armour",
            "+75 to maximum Life",
            {"flat_life": 75.0},
        ),
    }
)

# Extend v2._parse_single_line_into_effects cleanly for v3 Cold/EV/ES/Mana-Regen/Unique lines
_ORIG_PARSE = v2._parse_single_line_into_effects


def _v3_parse_line(line: str, is_weapon: bool, is_armour: bool, loc: dict[str, float], glob: dict[str, float]) -> None:
    s = line.strip()
    if is_armour:
        if m := re.fullmatch(r"(\d+)% increased Evasion and Energy Shield", s):
            v = float(m.group(1))
            loc["ev_pct"] = loc.get("ev_pct", 0.0) + v
            loc["es_pct"] = loc.get("es_pct", 0.0) + v
            return
        if m := re.fullmatch(r"(\d+)% increased Energy Shield", s):
            loc["es_pct"] = loc.get("es_pct", 0.0) + float(m.group(1))
            return
        if m := re.fullmatch(r"(\d+)% increased Evasion Rating", s):
            loc["ev_pct"] = loc.get("ev_pct", 0.0) + float(m.group(1))
            return
        if m := re.fullmatch(r"\+(\d+) to Evasion Rating", s):
            loc["ev_flat"] = loc.get("ev_flat", 0.0) + float(m.group(1))
            return
        if m := re.fullmatch(r"\+(\d+) to maximum Energy Shield", s):
            loc["es_flat"] = loc.get("es_flat", 0.0) + float(m.group(1))
            return

    if m := re.fullmatch(r"Adds (\d+) to (\d+) Cold [Dd]amage to Attacks", s):
        glob["flat_cold_min"] = glob.get("flat_cold_min", 0.0) + float(m.group(1))
        glob["flat_cold_max"] = glob.get("flat_cold_max", 0.0) + float(m.group(2))
        return
    if m := re.fullmatch(r"Adds (\d+) to (\d+) Fire [Dd]amage to Attacks", s):
        glob["flat_fire_min"] = glob.get("flat_fire_min", 0.0) + float(m.group(1))
        glob["flat_fire_max"] = glob.get("flat_fire_max", 0.0) + float(m.group(2))
        return
    if m := re.fullmatch(r"Adds (\d+) to (\d+) Fire Damage", s):
        glob["flat_fire_min"] = glob.get("flat_fire_min", 0.0) + float(m.group(1))
        glob["flat_fire_max"] = glob.get("flat_fire_max", 0.0) + float(m.group(2))
        return
    if m := re.fullmatch(r"(\d+)% increased Mana Regeneration Rate", s):
        glob["mana_regen_pct"] = glob.get("mana_regen_pct", 0.0) + float(m.group(1))
        return
    if m := re.fullmatch(r"(\d+)% increased maximum Energy Shield", s):
        glob["inc_es"] = glob.get("inc_es", 0.0) + float(m.group(1))
        return
    if m := re.fullmatch(r"(\d+)% increased Evasion Rating", s):
        glob["inc_evasion"] = glob.get("inc_evasion", 0.0) + float(m.group(1))
        return
    if m := re.fullmatch(r"\+(\d+) to maximum Energy Shield", s):
        glob["global_flat_es"] = glob.get("global_flat_es", 0.0) + float(m.group(1))
        return
    if m := re.fullmatch(r"\+(\d+) to Evasion Rating", s):
        glob["global_flat_ev"] = glob.get("global_flat_ev", 0.0) + float(m.group(1))
        return
    if m := re.fullmatch(r"(\d+)% increased Area of Effect", s):
        glob["inc_aoe"] = glob.get("inc_aoe", 0.0) + float(m.group(1))
        return
    if m := re.fullmatch(r"(\d+)% increased Cold Damage", s):
        glob["inc_cold"] = glob.get("inc_cold", 0.0) + float(m.group(1))
        return
    if m := re.fullmatch(r"(\d+)% increased Critical Hit Chance", s):
        if not is_weapon:
            glob["inc_crit"] = glob.get("inc_crit", 0.0) + float(m.group(1))
            return
    if m := re.fullmatch(r"(\d+)% increased Critical Damage Bonus", s):
        glob["inc_crit_dmg"] = glob.get("inc_crit_dmg", 0.0) + float(m.group(1))
        return
    if m := re.fullmatch(r"(\d+)% increased Attack Speed", s):
        if not is_weapon:
            glob["inc_as"] = glob.get("inc_as", 0.0) + float(m.group(1))
            return
    if m := re.fullmatch(r"(\d+)% increased Movement Speed", s):
        glob["inc_ms"] = glob.get("inc_ms", 0.0) + float(m.group(1))
        return
    if m := re.fullmatch(r"Leeches (\d+)% of Physical Damage as Life", s):
        glob["phys_life_leech"] = glob.get("phys_life_leech", 0.0) + float(m.group(1))
        return
    if m := re.fullmatch(r"(\d+)% increased Immobilisation Buildup", s):
        glob["immob_buildup_pct"] = glob.get("immob_buildup_pct", 0.0) + float(m.group(1))
        return
    if s == "Inevitable Attack Critical Hits":
        glob["inevitable_attack_crits"] = 1.0
        return
    if m := re.fullmatch(r"Leech ([\d.]+)% of Physical Attack Damage as Life", s):
        glob["phys_life_leech"] = glob.get("phys_life_leech", 0.0) + float(m.group(1))
        return
    if m := re.fullmatch(r"Leech ([\d.]+)% of Physical Attack Damage as Mana", s):
        glob["phys_mana_leech"] = glob.get("phys_mana_leech", 0.0) + float(m.group(1))
        return
    if s == "Life Leech recovers based on your Cold damage as well as Physical damage":
        glob["cold_leech_enabled"] = 1.0
        return
    if s == "No Physical Damage":
        glob["no_phys_dmg"] = 1.0
        return
    if s.startswith("Hits with this Weapon Penetrate 50% Cold Resistance against Frozen"):
        glob["cold_pen_frozen"] = 50.0
        return
    if s.startswith("Gain 12% of Damage as Extra Fire Damage per Sacrificial Flame"):
        glob["sacrificial_flame_extra_fire"] = 36.0  # 3 stacks max
        return
    if s.startswith("Gain 1 Frenzy Charge every 1 second while at maximum Sacrificial Flame"):
        glob["oro_frenzy_per_s"] = 1.0
        return
    if s.startswith("Hits with this Weapon have") and "Cold Damage per Player Level" in s:
        return  # Resolved explicitly by char_lv in make_agnar
    if any(k in s for k in ("Grants Skill:", "Cannot be Blinded", "Bejewelled", "always Ignite targets")):
        return
    _ORIG_PARSE(line, is_weapon, is_armour, loc, glob)


v2._parse_single_line_into_effects = _v3_parse_line


def finalize_v3_item(item: LiteralItem) -> LiteralItem:
    """Finalize item via v2 strict validator AND compute exact local EV & ES on armor pieces."""
    item = v2.finalize_item(item)
    base = v2.BASES[item.base_name]
    is_armour = base.item_class in ("Body Armours", "Helmets", "Gloves", "Boots", "Shields")
    if is_armour:
        loc: dict[str, float] = {}
        glob_tmp: dict[str, float] = {}
        for ln in item.all_explicit_lines():
            _v3_parse_line(ln, False, True, loc, glob_tmp)
        for ak in item.augments:
            ad = v2.AUGMENTS[ak]
            loc["ev_pct"] = loc.get("ev_pct", 0.0) + ad.effects.get("local_ev_pct", 0.0)
            loc["es_pct"] = loc.get("es_pct", 0.0) + ad.effects.get("local_es_pct", 0.0)
        q_mult = 1.0 + item.quality / 100.0
        ev = (base.base_evasion + loc.get("ev_flat", 0.0)) * (1.0 + loc.get("ev_pct", 0.0) / 100.0) * q_mult
        es = (base.base_es + loc.get("es_flat", 0.0)) * (1.0 + loc.get("es_pct", 0.0) / 100.0) * q_mult
        item.computed_local["evasion"] = round(ev, 1)
        item.computed_local["es"] = round(es, 1)
    if item.computed_global.get("no_phys_dmg", 0.0) > 0:
        item.computed_local["phys_min"] = 0.0
        item.computed_local["phys_max"] = 0.0
        item.computed_local["pdps"] = 0.0
    return item


def build_rare_v3(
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


def make_agnar(tier: str, char_lv: int) -> LiteralItem:
    """Agnar (Vampiric Longsword) — conservative base unique (no Runeforging assumed!)."""
    if tier == "late":
        c_lo, c_hi, cdb, leech, immob = 3.0, 6.0, 15.0, 10.0, 85.0
    else:
        c_lo, c_hi, cdb, leech, immob = 3.5, 6.5, 18.0, 12.0, 95.0
    it = finalize_v3_item(
        LiteralItem(
            slot="Weapon2",
            rarity="Unique",
            name="Agnar",
            base_name="Vampiric Longsword",
            ilvl=75 if tier == "late" else 82,
            quality=20,
            affixes=[],
            unique_lines=[
                "Grants Skill: Level 15 Fangs of Agnar",
                f"Hits with this Weapon have {c_lo:.1f} to {c_hi:.1f} Added Cold Damage per Player Level",
                "+5% to Critical Hit Chance",
                f"+{cdb:.0f}% to Critical Damage Bonus",
                "Hits with this Weapon Penetrate 50% Cold Resistance against Frozen Enemies",
                f"{immob:.0f}% increased Immobilisation Buildup",
                "Life Leech recovers based on your Cold damage as well as Physical damage",
            ],
            augments=["Saqawal's Rune of the Sky", "Perfect Iron Rune (Weapon)"],
            notes=f"At Lv{char_lv}: Adds {c_lo * char_lv:.0f}-{c_hi * char_lv:.0f} Cold per hit + 10% base Crit + {immob:.0f}% Immobilisation Buildup (Freezes bosses solid!).",
        )
    )
    it.computed_global["flat_cold_min"] = it.computed_global.get("flat_cold_min", 0.0) + round(c_lo * char_lv, 1)
    it.computed_global["flat_cold_max"] = it.computed_global.get("flat_cold_max", 0.0) + round(c_hi * char_lv, 1)
    it.computed_global["phys_life_leech"] = leech  # implicit roll
    return it


def make_oros_sacrifice(tier: str) -> LiteralItem:
    f_min, f_max = (250, 368) if tier == "late" else (262, 396)
    return finalize_v3_item(
        LiteralItem(
            slot="Weapon2",
            rarity="Unique",
            name="Oro's Sacrifice",
            base_name="Twilight Longsword",
            ilvl=75 if tier == "late" else 82,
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
                "21% increased Attack Speed",
            ],
            augments=["Saqawal's Rune of the Sky", "Perfect Iron Rune (Weapon)"],
            notes="Infernal Step stacks 3 Sacrificial Flame -> +36% Extra Fire + 1 Frenzy Charge EVERY 1.0s (100% permanent Sand & Blood Stances!).",
        )
    )


def make_crit_greatsword(tier: str) -> LiteralItem:
    if tier == "late":
        specs = [
            ("Tyrannical", (158.0,)),
            ("Flaring", (36.0, 62.0)),
            ("Emperor's", (68.0, 158.0)),
            ("of Ruin", (53.0,)),
            ("of Ferocity", (21.0,)),
            ("of Battle", ()),
        ]
    else:
        specs = [
            ("Merciless", (172.0,)),
            ("Flaring", (42.0, 68.0)),
            ("Dictator's", (76.0, 180.0)),
            ("of Unmaking", (62.0,)),
            ("of Destruction", (24.0,)),
            ("of War", ()),
        ]
    return build_rare_v3(
        "Weapon2",
        "Viper Fang",
        "Greatsword",
        "Two_Hand_Swords",
        specs,
        ["Perfect Iron Rune (Weapon)", "Perfect Iron Rune (Weapon)"],
    )


def make_crit_temporal_blade(slot: str, tier: str) -> LiteralItem:
    if tier == "late":
        specs = [
            ("Tyrannical", (158.0,)),
            ("Flaring", (28.0, 46.0)),
            ("Emperor's", (68.0, 158.0)),
            ("of Ruin", (53.0,)),
            ("of Ferocity", (21.0,)),
            ("of Battle", ()),
        ]
    else:
        specs = [
            ("Merciless", (172.0,)),
            ("Flaring", (31.0, 52.0)),
            ("Dictator's", (76.0, 180.0)),
            ("of Unmaking", (62.0,)),
            ("of Destruction", (24.0,)),
            ("of War", ()),
        ]
    return build_rare_v3(
        slot,
        "Tempest Edge" if slot == "Weapon2" else "Tempest Fang",
        "Temporal Blade",
        "One_Hand_Swords",
        specs,
        ["Perfect Iron Rune (Weapon)", "Perfect Iron Rune (Weapon)"],
    )


def make_hinekoras_sight(tier: str, anoint_name: str) -> LiteralItem:
    acc = 750 if tier == "late" else 900
    ev = 750 if tier == "late" else 900
    return finalize_v3_item(
        LiteralItem(
            slot="Amulet1",
            rarity="Unique",
            name="Hinekora's Sight",
            base_name="Stellar Amulet",
            ilvl=75 if tier == "late" else 82,
            quality=0,
            affixes=[],
            unique_lines=[
                "+6 to all Attributes",
                f"+{acc} to Accuracy Rating",
                f"+{ev} to Evasion Rating",
                "Cannot be Blinded",
                "Inevitable Attack Critical Hits",
            ],
            augments=[],
            anoint_name=anoint_name,
            notes="Inevitable Attack Critical Hits: every hit crits (exact 2p/(1+p) CDB scaling!).",
        )
    )


def make_ev_es_armor_set(
    tier: str,
    ele_kind: str,
    use_hinekora: bool,
    use_mageblood: bool,
    anoint_name: str,
    prism_skill: str,
    mb_preset: str = "crit_res",
) -> list[LiteralItem]:
    items: list[LiteralItem] = []

    # Body: Assassin Garb (285 EV, 87 ES) — Triple EV/ES prefixes -> ~1,460 EV / 452 ES (Late: 129 Spirit!) & ~1,630 EV / 497 ES (Chase: 143 Spirit!)
    body_specs = (
        [
            ("Apparition's", (130.0, 40.0)),
            ("Illusory", (95.0,)),
            ("Rogue's", (34.0, 11.0, 35.0)),
            ("of Magma", (38.0,)),
            ("of the Ice", (38.0,)),
            ("of Exile", (22.0,)),
        ]
        if tier == "late"
        else [
            ("Banshee's", (150.0, 45.0)),
            ("Incorporeal", (104.0,)),
            ("Stalker's", (44.0, 14.0, 40.0)),
            ("of Tzteosh", (43.0,)),
            ("of Haast", (43.0,)),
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

    # Helm: Ancestral Tiara (118 ES)
    helm_specs = (
        [
            ("Dazzling", (66.0,)),
            ("Unassailable", (95.0,)),
            ("Fecund", (168.0,)),
            ("of Ruin", (32.0,)),
            ("of the Lightning", (38.0,)),
            ("of Exile", (21.0,)),
        ]
        if tier == "late"
        else [
            ("Dazzling", (70.0,)),
            ("Unassailable", (98.0,)),
            ("Pope's", (40.0, 46.0)),
            ("of Ruin", (34.0,)),
            ("of Ephij", (43.0,)),
            ("of Bameth", (25.0,)),
        ]
    )
    items.append(
        build_rare_v3(
            "Helm1",
            "Frost Crown",
            "Ancestral Tiara",
            "Helmets_int",
            helm_specs,
            ["Perfect Iron Rune (EV/ES)"],
        )
    )

    # Gloves: Furtive Wraps — Flat Cold/Phys + % EV/ES + +2 Melee Skills (of Dueling) + AS (of Renown) + Crit Chance (of Ruin)!
    if ele_kind == "cold":
        g_flat = ("Polar", (18.0, 28.0)) if tier == "late" else ("Entombing", (22.0, 34.0))
    else:
        g_flat = ("Tempered", (13.0, 23.0)) if tier == "late" else ("Flaring", (16.0, 28.0))
    glove_specs = (
        [g_flat, ("Illusory", (94.0,)), ("of Dueling", ()), ("of Renown", (15.0,)), ("of Ruin", (32.0,))]
        if tier == "late"
        else [g_flat, ("Illusory", (98.0,)), ("of Dueling", ()), ("of Renown", (16.0,)), ("of Ruin", (34.0,))]
    )
    items.append(
        build_rare_v3(
            "Gloves1",
            "Glacial Grip",
            "Furtive Wraps",
            "Gloves_dex_int",
            glove_specs,
            ["Perfect Body Rune"],
        )
    )

    # Boots: Velour Shoes
    boot_specs = (
        [
            ("Cheetah's", ()),
            ("Illusory", (94.0,)),
            ("of the Ice", (38.0,)),
            ("of the Lightning", (38.0,)),
            ("of Exile", (22.0,)),
        ]
        if tier == "late"
        else [
            ("Hellion's", ()),
            ("Illusory", (98.0,)),
            ("of Haast", (43.0,)),
            ("of Ephij", (43.0,)),
            ("of Bameth", (25.0,)),
        ]
    )
    items.append(
        build_rare_v3(
            "Boots1",
            "Frost Stride",
            "Velour Shoes",
            "Boots_dex_int",
            boot_specs,
            ["Perfect Body Rune"],
        )
    )

    # Amulet: Hinekora's Sight OR Rare Solar Amulet (+63 Spirit + ES + +3 Melee + Crit + CDB!)
    if use_hinekora:
        items.append(make_hinekoras_sight(tier, anoint_name))
    else:
        am_specs = (
            [
                ("Countess'", (48.0,)),
                ("Scintillating", (74.0,)),
                ("Indomitable", (41.0,)),
                ("of Battle", ()),
                ("of Unmaking", (37.0,)),
                ("of Destruction", (37.0,)),
            ]
            if tier == "late"
            else [
                ("Countess'", (49.0,)),
                ("Incandescent", (84.0,)),
                ("Unassailable", (47.0,)),
                ("of Battle", ()),
                ("of Unmaking", (38.0,)),
                ("of Destruction", (38.0,)),
            ]
        )
        items.append(
            build_rare_v3(
                "Amulet1", "Solar Heart", "Solar Amulet", "Amulets", am_specs, [], quality=0, anoint_name=anoint_name
            )
        )

    # Rings (Flat Cold/Fire/Phys + Life + Max Mana + Phys Life Leech / Mana Regen + Phys Mana Leech + Quad Res!)
    if ele_kind == "cold":
        r_flat = ("Polar", (18.0, 28.0)) if tier == "late" else ("Entombing", (22.0, 34.0))
    elif ele_kind == "fire":
        r_flat = ("Blasting", (22.0, 34.0)) if tier == "late" else ("Cremating", (27.0, 41.0))
    else:
        r_flat = ("Tempered", (13.0, 23.0)) if tier == "late" else ("Flaring", (16.0, 28.0))
    r_mana = ("Mazarine", (140.0,)) if tier == "late" else ("Zaffre", (170.0,))
    r1_s3 = (
        (("of the Ice", (38.0,)) if tier == "late" else ("of Haast", (43.0,)))
        if ele_kind == "cold"
        else ("of the Remora", (7.5,))
    )
    r1_specs = (
        [r_flat, ("Virile", (124.0,)), r_mana, ("of Nirvana", (62.0,)), ("of Magma", (38.0,)), r1_s3]
        if tier == "late"
        else [r_flat, ("Virile", (134.0,)), r_mana, ("of Nirvana", (66.0,)), ("of Tzteosh", (43.0,)), r1_s3]
    )
    r2_mana = ("of Nirvana", (62.0 if tier == "late" else 66.0,)) if ele_kind == "cold" else ("of the Arid", (6.5,))
    r2_specs = (
        [r_flat, ("Virile", (124.0,)), r_mana, r2_mana, ("of the Lightning", (38.0,)), ("of Exile", (22.0,))]
        if tier == "late"
        else [r_flat, ("Virile", (134.0,)), r_mana, r2_mana, ("of Ephij", (43.0,)), ("of Bameth", (25.0,))]
    )
    items.append(build_rare_v3("Ring1", "Winter Loop", "Prismatic Ring", "Rings", r1_specs, [], quality=0))
    items.append(build_rare_v3("Ring2", "Rime Band", "Amethyst Ring", "Rings", r2_specs, [], quality=0))

    # Belt
    if use_mageblood:
        items.append(v2.make_belt(tier, belt_kind="mageblood", mb_preset=mb_preset))
    else:
        items.append(
            build_rare_v3(
                "Belt1",
                "Frost Buckle",
                "Heavy Belt",
                "Belts",
                [("Fecund", (166.0,)), ("of Magma", (38.0,)), ("of the Ice", (38.0,)), ("of the Lightning", (38.0,))],
                [],
                quality=0,
            )
        )

    # Jewels (2x 3-mod Sapphire/Emerald in Late; + Prism +2 in Chase!)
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
        items.append(v2.make_prism_of_belief(prism_skill, 2))
    return items


def build_v3_loadout(
    weapon_mode: str,  # "agnar", "oro", "crit_2h", "crit_dw"
    armor_mode: str,  # "ev_es", "armour_bp"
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
    elif weapon_mode == "crit_dw":
        weps.append(make_crit_temporal_blade("Weapon2", tier))
        weps.append(make_crit_temporal_blade("Offhand2", tier))
    else:
        raise ValueError(weapon_mode)
    return weps + items


def aggregate_v3_loadout(items: list[LiteralItem], weapon_attr_red_pct: float = 0.0) -> dict:
    agg = v2.aggregate_gear(items, giants_blood=False, weapon_attr_red_pct=weapon_attr_red_pct)
    gear_ev, gear_es, body_ev, body_es, helm_es = 0.0, 0.0, 0.0, 0.0, 0.0
    for it in items:
        ev = it.computed_local.get("evasion", 0.0)
        es = it.computed_local.get("es", 0.0)
        gear_ev += ev
        gear_es += es
        if it.slot == "BodyArmour1":
            body_ev, body_es = ev, es
        elif it.slot == "Helm1":
            helm_es = es
    agg["gear_local_evasion"] = round(gear_ev, 1)
    agg["gear_local_es"] = round(gear_es, 1)
    agg["body_local_evasion"] = round(body_ev, 1)
    agg["body_local_es"] = round(body_es, 1)
    agg["helm_local_es"] = round(helm_es, 1)
    return agg


if __name__ == "__main__":
    for wm, am, hk in [
        ("agnar", "ev_es", True),
        ("oro", "armour_bp", True),
        ("crit_2h", "armour_bp", True),
        ("crit_dw", "armour_bp", True),
    ]:
        for t, lv in (("late", 92), ("chase", 96)):
            its = build_v3_loadout(wm, am, t, lv, hk, "Goring", "Worldcutter")
            ag = aggregate_v3_loadout(its)
            g = ag["global"]
            print(
                f"OK {wm:8s} {am:9s} {t:5s} | crit={ag['weapon_crit']:5.2f}% aps={ag['weapon_aps']:.2f} "
                f"pdps={ag['weapon_pdps']:5.0f} | cold={g.get('flat_cold_min', 0):3.0f}-{g.get('flat_cold_max', 0):3.0f} "
                f"fire={g.get('flat_fire_min', 0):3.0f}-{g.get('flat_fire_max', 0):3.0f} | "
                f"AR={ag['gear_local_armour']:4.0f} EV={ag['gear_local_evasion']:4.0f} ES={ag['gear_local_es']:3.0f} | "
                f"Res={g.get('fire_res', 0):.0f}/{g.get('cold_res', 0):.0f}/{g.get('light_res', 0):.0f}/{g.get('chaos_res', 0):.0f}"
            )
