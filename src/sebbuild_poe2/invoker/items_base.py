#!/usr/bin/env python3
"""
PoE2 1.0.0 Overhauled Invoker Dagger (v10) Literal Item Engine.

Reuses the strict PoE2DB mods_json validator from duelist_v3_items / duelist_v2_items:
- Every rare affix verified against verbatim PoE2DB 1.0 mods_json (<=3P, <=3S, zero duplicate ModFamily, exact ilvl, T2-mid / T1-low rolls).
- Dual Crescent Daggers (Lv79, 15% base crit, 1.80 APS, Lunaris Boosted Ambush) in Late/Chase; level-legal Honed Daggers (Lv72, 15% base crit, 1.90 APS) in Early Endgame!
- Level-legal Kamasan Tiara (Lv75, 103 ES, 107 Int), Furtive Wraps (Lv54), Velour Shoes (Lv54) in Early; Ancestral Tiara (Lv80), Secured Wraps (Lv80), Daggerfoot Shoes (Lv80) in Mid/Late/Chase!
- Guaranteed 75/75/75/75 resistances in BOTH Late AND Chase (fixing old v9 Chase 52% Chaos Res!).
- 0-button Mana sustain: Lavianga's Spirits (Gargantuan Mana Flask, 20Q) + Ring of the Arid (6.5% Phys Mana Leech) + Nirvana Mana Regen!
"""

from __future__ import annotations

from sebbuild_poe2.maa_sword import items as v3
from sebbuild_poe2.maa_sword import items_base as v2
from sebbuild_poe2.maa_sword.items_base import AugmentDef, BaseItemDef, LiteralItem, build_unique

# Register verbatim PoE2DB 1.0 Dagger & EV/ES Endgame Bases
v2.BASES.update(
    {
        "Honed Dagger": BaseItemDef(
            "Honed Dagger",
            "Daggers",
            72,
            req_dex=88,
            req_int=67,
            phys_min=22.0,
            phys_max=51.0,
            base_crit=15.0,
            base_aps=1.90,
        ),
        "Crescent Dagger": BaseItemDef(
            "Crescent Dagger",
            "Daggers",
            79,
            req_dex=102,
            req_int=82,
            phys_min=22.0,
            phys_max=50.0,
            base_crit=15.0,
            base_aps=1.80,
            implicit_lines=("Ambushing Strikes are Lunaris Boosted",),
            implicit_effects={"lunaris_ambush": 1.0},
        ),
        "Spectral Kris": BaseItemDef(
            "Spectral Kris",
            "Daggers",
            76,
            req_dex=96,
            req_int=76,
            phys_min=18.0,
            phys_max=55.0,
            base_crit=15.0,
            base_aps=1.75,
            implicit_lines=("+7 to Maximum Darkness",),
            implicit_effects={"max_darkness": 7.0},
        ),
        "Secured Wraps": BaseItemDef(
            "Secured Wraps",
            "Gloves",
            80,
            req_dex=55,
            req_int=55,
            base_evasion=94.0,
            base_es=29.0,
        ),
        "Daggerfoot Shoes": BaseItemDef(
            "Daggerfoot Shoes",
            "Boots",
            80,
            req_dex=59,
            req_int=59,
            base_evasion=140.0,
            base_es=43.0,
        ),
    }
)

v2.AUGMENTS.update(
    {
        "Iron Rune (Weapon)": AugmentDef(
            "Iron Rune",
            "weapon",
            "16% increased Physical Damage",
            {"local_phys_pct": 16.0},
        ),
        "Greater Glacial Rune (Weapon)": AugmentDef(
            "Greater Glacial Rune",
            "weapon",
            "Adds 9 to 15 Cold Damage",
            {"local_cold_min": 9.0, "local_cold_max": 15.0},
        ),
        "Greater Iron Rune (EV/ES)": AugmentDef(
            "Greater Iron Rune",
            "armour",
            "18% increased Armour, Evasion and Energy Shield",
            {"local_ar_pct": 18.0, "local_ev_pct": 18.0, "local_es_pct": 18.0},
        ),
        "Greater Body Rune": AugmentDef(
            "Greater Body Rune",
            "armour",
            "+75 to maximum Life",
            {"flat_life": 75.0},
        ),
        "Fenumus' Rune of Agony": AugmentDef(
            "Fenumus' Rune of Agony",
            "weapon",
            "Gain 13% of Damage as Extra Chaos Damage",
            {"extra_chaos_all": 13.0},
        ),
        "Rune of Renown": AugmentDef(
            "Rune of Renown",
            "gloves",
            "50% increased Glory generation",
            {"inc_glory_gen": 50.0},
        ),
    }
)

# Extend strict line parser cleanly for local weapon flat Cold & weapon +Crit Damage Bonus
_V3_PARSE = v2._parse_single_line_into_effects


ANOINT_IDS = {
    "Celestial Concoction": "54425",
    "Burning Strikes": "6544",
    "Direct Approach": "24483",
    "Spectral Ward": "34324",
    "Conservative Casting": "34300",
    "Efficient Casting": "16790",
}


def _v10_dagger_parse(
    line: str, is_weapon: bool, is_armour: bool, loc: dict[str, float], glob: dict[str, float]
) -> None:
    import re

    s = line.strip()
    if is_weapon and (m := re.fullmatch(r"Adds (\d+) to (\d+) Cold Damage", s)):
        loc["cold_min"] = loc.get("cold_min", 0.0) + float(m.group(1))
        loc["cold_max"] = loc.get("cold_max", 0.0) + float(m.group(2))
        return
    if is_weapon and (m := re.fullmatch(r"Adds (\d+) to (\d+) Fire Damage", s)):
        loc["fire_min"] = loc.get("fire_min", 0.0) + float(m.group(1))
        loc["fire_max"] = loc.get("fire_max", 0.0) + float(m.group(2))
        return
    if is_weapon and (m := re.fullmatch(r"Adds (\d+) to (\d+) Lightning Damage", s)):
        loc["light_min"] = loc.get("light_min", 0.0) + float(m.group(1))
        loc["light_max"] = loc.get("light_max", 0.0) + float(m.group(2))
        return
    if is_weapon and (m := re.fullmatch(r"\+(\d+)% to Critical Damage Bonus", s)):
        glob["crit_mult_flat"] = glob.get("crit_mult_flat", 0.0) + float(m.group(1))
        return
    if m := re.fullmatch(r"\+(\d+) to Level of all Shadow Assault Skills", s):
        glob["sa_prism_lv"] = glob.get("sa_prism_lv", 0.0) + float(m.group(1))
        return
    if "Inevitable Attack Critical Hits" in s:
        glob["inevitable_attack_crits"] = 1.0
        return
    if (not is_armour) and (m := re.fullmatch(r"\+(\d+) to Evasion Rating", s)):
        glob["global_flat_ev"] = glob.get("global_flat_ev", 0.0) + float(m.group(1))
        return
    if (not is_weapon) and (m := re.fullmatch(r"\+(\d+) to Accuracy Rating", s)):
        v = float(m.group(1))
        glob["global_flat_acc"] = glob.get("global_flat_acc", 0.0) + v
        glob["flat_acc"] = (
            glob.get("flat_acc", 0.0) + v
        )  # keep duelist_v2/v3 parser parity if imported in same process!
        return
    if m := re.fullmatch(r"\+(\d+) to all Attributes", s):
        v = float(m.group(1))
        glob["str"] = glob.get("str", 0.0) + v
        glob["dex"] = glob.get("dex", 0.0) + v
        glob["int"] = glob.get("int", 0.0) + v
        return
    if "Gain Accuracy Rating equal to your Intelligence" in s:
        glob["acc_equals_int"] = 1.0
        return
    _V3_PARSE(line, is_weapon, is_armour, loc, glob)


v2._parse_single_line_into_effects = _v10_dagger_parse


def build_rare_dagger_item(
    slot: str,
    name: str,
    base_name: str,
    mod_table: str,
    specs: list[tuple[str, tuple[float, ...]]],
    augments: list[str],
    quality: int = 20,
    anoint_name: str | None = None,
) -> LiteralItem:
    base = v2.BASES[base_name]
    is_dag = base.item_class == "Daggers"
    if is_dag:
        object.__setattr__(base, "item_class", "One Hand Swords")
    try:
        it = v3.build_rare_v3(
            slot, name, base_name, mod_table, specs, augments, quality=quality, anoint_name=anoint_name
        )
    finally:
        if is_dag:
            object.__setattr__(base, "item_class", "Daggers")
    if is_dag:
        import re

        cmin = cmax = fmin = fmax = lmin = lmax = 0.0
        for ln in it.all_explicit_lines():
            s = ln.strip()
            if m := re.fullmatch(r"Adds (\d+) to (\d+) Cold Damage", s):
                cmin += float(m.group(1))
                cmax += float(m.group(2))
            elif m := re.fullmatch(r"Adds (\d+) to (\d+) Fire Damage", s):
                fmin += float(m.group(1))
                fmax += float(m.group(2))
            elif m := re.fullmatch(r"Adds (\d+) to (\d+) Lightning Damage", s):
                lmin += float(m.group(1))
                lmax += float(m.group(2))
        for ak in it.augments or []:
            ad = v2.AUGMENTS[ak]
            cmin += ad.effects.get("local_cold_min", 0.0)
            cmax += ad.effects.get("local_cold_max", 0.0)
            fmin += ad.effects.get("local_fire_min", 0.0)
            fmax += ad.effects.get("local_fire_max", 0.0)
            lmin += ad.effects.get("local_light_min", 0.0)
            lmax += ad.effects.get("local_light_max", 0.0)
        it.computed_local["cold_min"] = round(cmin, 1)
        it.computed_local["cold_max"] = round(cmax, 1)
        it.computed_local["fire_min"] = round(fmin, 1)
        it.computed_local["fire_max"] = round(fmax, 1)
        it.computed_local["light_min"] = round(lmin, 1)
        it.computed_local["light_max"] = round(lmax, 1)
        it.computed_local["edps"] = round(
            0.5 * (cmin + cmax + fmin + fmax + lmin + lmax) * it.computed_local.get("aps", base.base_aps), 1
        )
        it.computed_local["total_dps"] = round(it.computed_local.get("pdps", 0.0) + it.computed_local["edps"], 1)
    return it


def build_dagger_loadout(
    tier: str,
    use_solar_amulet: bool,
    anoint_name: str = "Celestial Concoction",
    early_lv75: bool = False,
    use_hinekora: bool = False,
    ring2_nirvana: bool = True,
    weapon_style: str = "phys",
) -> list[LiteralItem]:
    """
    Build a 100% PoE2DB mods_json-verified Invoker Dagger loadout across 4 genuine Endgame tiers:
    - 'early' (Lv75, ~30-50 ex): T3/T4 Honed Daggers (Set I), starter T3 Assassin Garb (210 Sp), Rare +2 Melee Amber Amulet, normal Mana Flask (NO Lavianga), all req_lv <= 75!
    - 'mid'   (Lv85, ~2-6 Div):  Budget T2/T3 Crescent Daggers (Set I), Rare +2 Melee Crit Amber Amulet (optional Hinekora's Sight swap), Lavianga's Spirits 20Q, Assassin Garb (223 Sp for Cloak of Darkness), Rune of Renown!
    - 'late'  (Lv92, ~10-20 Div): Realistic T2/T3 +3 Melee Crescent Daggers (Set I, NO Rigwald!), Saqawal (5.5ex) + Jiquani (+1 Strike, 20ex), Rare +3 Melee Amber Amulet, 75/75/75/75 Res!
    - 'chase' (Lv96, 100+ Div):  T1-low +4 Melee Crescent Daggers (Set II for Rigwald's Ferocity!), Rare +3 Melee Amber Amulet, Mageblood, Prism of Belief (+2 SA), 75/75/75/75 Res!
    """
    if early_lv75:
        tier = "early"
    assert tier in ("early", "mid", "late", "chase"), f"Unknown tier: {tier}"
    is_early = tier == "early"
    is_mid = tier == "mid"
    is_chase = tier == "chase"
    # Early/Mid/Late use Weapon Set I (no Rigwald lock needed); Chase locks Dual Daggers to Weapon Set II for Rigwald's Ferocity!
    mh_slot = "Weapon2" if is_chase else "Weapon1"
    oh_slot = "Offhand2" if is_chase else "Offhand1"
    items: list[LiteralItem] = []

    # 1. Dual Daggers: Genuine 4-tier progression (1 socket each, strictly <=3P / <=3S)
    if weapon_style == "triple_ele":
        # v8.0 Triple-Ele Honed Daggers (1.90 APS base, Lv72!) — 100% mods_json verified!
        # Shades do NOT inherit Lunaris Boosted, so native Triple-Ele Honed Daggers scale all 5 Shades
        # unconditionally with Sunder my Enemies + Elemental Armament II + Unbound Avatar!
        w_base = "Honed Dagger"
        if is_early:
            w_pairs = [
                (mh_slot, "Starter Storm Fang", "Saqawal's Rune of the Sky"),
                (oh_slot, "Starter Frost Edge", "Greater Glacial Rune (Weapon)"),
            ]
            w_specs = [
                ("Incinerating", (39.0, 63.0)),  # P ilvl 60 (35-44 to 56-71 Fire)
                ("Shocking", (4.0, 95.0)),  # P ilvl 60 (1-6 to 85-107 Light)
                ("Glaciated", (34.0, 52.0)),  # P ilvl 60 (31-38 to 47-59 Cold)
                ("of Conflict", ()),  # S ilvl 36 (+2 Melee)
                ("of Acclaim", (18.0,)),  # S ilvl 37 (17-19% AS)
                ("of Calamity", (41.0,)),  # S ilvl 44 (37-46% local Crit)
            ]
        elif is_mid:
            w_pairs = [
                (mh_slot, "Mid Storm Fang", "Saqawal's Rune of the Sky"),
                (oh_slot, "Mid Frost Edge", "Jiquani's Soul Core of Severing"),
            ]
            w_specs = [
                ("Blasting", (52.0, 85.0)),  # P ilvl 65 (47-59 to 74-97 Fire)
                ("Discharging", (5.0, 130.0)),  # P ilvl 65 (1-8 to 111-152 Light)
                ("Polar", (45.0, 70.0)),  # P ilvl 65 (40-53 to 62-80 Cold)
                ("of Conflict", ()),  # S ilvl 36 (+2 Melee)
                ("of Fame", (21.0,)),  # S ilvl 45 (20-22% AS)
                ("of Ruin", (49.0,)),  # S ilvl 59 (47-56% local Crit)
            ]
        elif not is_chase:
            w_pairs = [
                (mh_slot, "Tempest Fang", "Saqawal's Rune of the Sky"),
                (oh_slot, "Glacier Edge", "Jiquani's Soul Core of Severing"),
            ]
            w_specs = [
                ("Cremating", (72.0, 114.0)),  # P ilvl 75 (62-85 to 101-129 Fire)
                ("Electrocuting", (6.0, 176.0)),  # P ilvl 75 (1-10 to 157-196 Light)
                ("Entombing", (60.0, 92.0)),  # P ilvl 75 (55-69 to 83-106 Cold)
                ("of Battle", ()),  # S ilvl 55 (+3 Melee)
                ("of Infamy", (24.0,)),  # S ilvl 60 (23-25% AS)
                ("of Ruin", (52.0,)),  # S ilvl 59 (47-56% local Crit -> 22.8% base crit!)
            ]
        else:
            w_pairs = [
                (mh_slot, "Tempest Fang", "Saqawal's Rune of the Sky"),
                (oh_slot, "Glacier Edge", "Jiquani's Soul Core of Severing"),
            ]
            w_specs = [
                ("Carbonising", (92.0, 140.0)),  # P ilvl 81 (88-101 to 133-154 Fire, T1-low)
                ("Vapourising", (6.0, 212.0)),  # P ilvl 81 (1-12 to 202-234 Light, T1-low)
                ("Crystalising", (75.0, 115.0)),  # P ilvl 81 (72-81 to 110-123 Cold, T1-low)
                ("of War", ()),  # S ilvl 81 (+4 Melee!)
                ("of Celebration", (26.0,)),  # S ilvl 77 (26-28% AS, T1-low)
                ("of Unmaking", (60.0,)),  # S ilvl 73 (57-66% local Crit -> 24.0% base crit!)
            ]
    else:
        w_base = "Honed Dagger" if is_early else "Crescent Dagger"
        if is_early:
            w_pairs = [
                (mh_slot, "Starter Honed Fang", "Iron Rune (Weapon)"),
                (oh_slot, "Starter Honed Edge", "Iron Rune (Weapon)"),
            ]
            w_specs = [
                ("Cruel", (142.0,)),  # P ilvl 60 (135-154% Phys)
                ("Razor-sharp", (19.0, 33.0)),  # P ilvl 60 (16-24 to 28-42 Phys)
                ("Glaciated", (34.0, 52.0)),  # P ilvl 60 (31-38 to 47-59 Cold)
                ("of Conflict", ()),  # S ilvl 36 (+2 Melee)
                ("of Acclaim", (18.0,)),  # S ilvl 37 (17-19% AS)
                ("of Calamity", (41.0,)),  # S ilvl 44 (37-46% local Crit)
            ]
        elif is_mid:
            w_pairs = [
                (mh_slot, "Mid Crescent Fang", "Greater Iron Rune (Weapon)"),
                (oh_slot, "Mid Crescent Edge", "Greater Iron Rune (Weapon)"),
            ]
            w_specs = [
                ("Cruel", (150.0,)),  # P ilvl 60 (135-154% Phys)
                ("Tempered", (22.0, 39.0)),  # P ilvl 65 (21-31 to 36-53 Phys)
                ("Polar", (45.0, 70.0)),  # P ilvl 65 (40-53 to 62-80 Cold)
                ("of Conflict", ()),  # S ilvl 36 (+2 Melee)
                ("of Fame", (21.0,)),  # S ilvl 45 (20-22% AS)
                ("of Ruin", (49.0,)),  # S ilvl 59 (47-56% local Crit)
            ]
        elif not is_chase:
            # Late (10-20 Div): T2/T3 +3 Melee Crescent Daggers + Saqawal (5.5ex) + Jiquani (+1 Strike, 20ex)!
            w_pairs = [
                (mh_slot, "Lunar Fang", "Saqawal's Rune of the Sky"),
                (oh_slot, "Shadow Edge", "Jiquani's Soul Core of Severing"),
            ]
            w_specs = [
                ("Tyrannical", (162.0,)),  # P ilvl 75 (155-169% Phys)
                ("Tempered", (25.0, 44.0)),  # P ilvl 65 (21-31 to 36-53 Phys)
                ("Entombing", (60.0, 92.0)),  # P ilvl 75 (55-69 to 83-106 Cold)
                ("of Battle", ()),  # S ilvl 55 (+3 Melee)
                ("of Infamy", (24.0,)),  # S ilvl 60 (23-25% AS)
                ("of Ruin", (52.0,)),  # S ilvl 59 (47-56% local Crit -> 22.8% base crit!)
            ]
        else:
            w_pairs = [
                (mh_slot, "Lunar Fang", "Saqawal's Rune of the Sky"),
                (oh_slot, "Shadow Edge", "Jiquani's Soul Core of Severing"),
            ]
            w_specs = [
                ("Merciless", (173.0,)),  # P ilvl 82 (170-179% Phys, T1-low)
                ("Flaring", (31.0, 53.0)),  # P ilvl 75 (26-39 to 44-66 Phys)
                ("Crystalising", (75.0, 115.0)),  # P ilvl 81 (72-81 to 110-123 Cold, T1-low)
                ("of War", ()),  # S ilvl 81 (+4 Melee!)
                ("of Celebration", (26.0,)),  # S ilvl 77 (26-28% AS, T1-low)
                ("of Unmaking", (60.0,)),  # S ilvl 73 (57-66% local Crit -> 24.0% base crit!)
            ]
    for wslot, wname, waug in w_pairs:
        items.append(build_rare_dagger_item(wslot, wname, w_base, "Daggers", w_specs, [waug]))

    # 2. Body Armour: Assassin Garb (285 EV / 87 ES, Lv73)
    #   Early: ~1,200 EV / 370 ES -> 206 Sp (covers 162 Sp without Cloak!)
    #   Mid:   ~1,410 EV / 435 ES -> 224 Sp (covers 222 Sp WITH Cloak of Darkness, NO Dialla!)
    #   Late:  ~1,460 EV / 452 ES -> 227 Sp (covers 222 Sp WITH Cloak of Darkness, NO Dialla!)
    #   Chase: ~1,630 EV / 497 ES -> 243 Sp (covers 216 Sp WITH Dialla!)
    if is_early:
        body_specs = [
            ("Eidolon's", (105.0, 33.0)),
            ("Unreal", (85.0,)),
            ("Phantom's", (25.0, 9.0, 29.0)),
            ("of Magma", (37.0,)),
            ("of the Ice", (37.0,)),
            ("of Exile", (20.0,)),
        ]
        body_augs = ["Greater Iron Rune (EV/ES)", "Greater Iron Rune (EV/ES)"]
    elif is_mid:
        body_specs = [
            ("Apparition's", (126.0, 39.0)),
            ("Illusory", (94.0,)),
            ("Phantom's", (28.0, 10.0, 31.0)),
            ("of Magma", (39.0,)),
            ("of the Ice", (39.0,)),
            ("of Exile", (21.0,)),
        ]
        body_augs = ["Perfect Iron Rune (EV/ES)", "Perfect Iron Rune (EV/ES)"]
    elif not is_chase:
        body_specs = [
            ("Apparition's", (130.0, 40.0)),
            ("Illusory", (95.0,)),
            ("Rogue's", (34.0, 11.0, 35.0)),
            ("of Tzteosh", (43.0,)),
            ("of Haast", (43.0,)),
            ("of Exile", (22.0,)),
        ]
        body_augs = ["Perfect Iron Rune (EV/ES)", "Perfect Iron Rune (EV/ES)"]
    else:
        body_specs = [
            ("Banshee's", (150.0, 45.0)),
            ("Incorporeal", (104.0,)),
            ("Stalker's", (44.0, 14.0, 40.0)),
            ("of Tzteosh", (43.0,)),
            ("of Haast", (43.0,)),
            ("of Bameth", (25.0,)),
        ]
        body_augs = ["Perfect Iron Rune (EV/ES)", "Perfect Iron Rune (EV/ES)"]
    items.append(
        build_rare_dagger_item(
            "BodyArmour1",
            "Starter Assassin Garb" if is_early else "Eclipse Garb",
            "Assassin Garb",
            "Body_Armours_dex_int",
            body_specs,
            body_augs,
        )
    )

    # 3. Helmet: Kamasan Tiara (Early Lv75) or Ancestral Tiara (Mid/Late/Chase Lv80)
    h_base = "Kamasan Tiara" if is_early else "Ancestral Tiara"
    if is_early:
        helm_specs = [
            ("Dazzling", (62.0,)),
            ("Indomitable", (85.0,)),
            ("Athlete's", (145.0,)),
            ("of Calamity", (26.0,)),
            ("of the Savant", (29.0,)),
            ("of Exile", (20.0,)),
        ]
        helm_augs = ["Greater Iron Rune (EV/ES)"]
    elif is_mid:
        helm_specs = [
            ("Dazzling", (64.0,)),
            ("Unassailable", (93.0,)),
            ("Fecund", (162.0,)),
            ("of Ruin", (30.0,)),
            ("of the Virtuoso", (31.0,)),
            ("of Exile", (21.0,)),
        ]
        helm_augs = ["Perfect Iron Rune (EV/ES)"]
    elif not is_chase:
        helm_specs = [
            ("Dazzling", (66.0,)),
            ("Unassailable", (95.0,)),
            ("Fecund", (168.0,)),
            ("of Ruin", (32.0,)),
            ("of the Virtuoso", (32.0,)),
            ("of Exile", (21.0,)),
        ]
        helm_augs = ["Perfect Iron Rune (EV/ES)"]
    else:
        helm_specs = [
            ("Dazzling", (70.0,)),
            ("Unassailable", (98.0,)),
            ("Pope's", (40.0, 46.0)),
            ("of Ruin", (34.0,)),
            ("of the Genius", (35.0,)),
            ("of Bameth", (25.0,)),
        ]
        helm_augs = ["Perfect Iron Rune (EV/ES)"]
    items.append(
        build_rare_dagger_item(
            "Helm1",
            "Starter Tiara" if is_early else "Shadow Crown",
            h_base,
            "Helmets_int",
            helm_specs,
            helm_augs,
        )
    )

    # 4. Gloves: Furtive Wraps (Early Lv75) or Secured Wraps (Mid/Late/Chase Lv80)
    g_base = "Furtive Wraps" if is_early else "Secured Wraps"
    if is_early:
        glove_specs = [
            ("Razor-sharp", (10.0, 17.0)),
            ("Unreal", (85.0,)),
            ("Virile", (125.0,)),
            ("of Dueling", ()),
            ("of Mastery", (12.0,)),
            ("of Calamity", (26.0,)),
        ]
        glove_augs = ["Greater Body Rune"]
    elif is_mid:
        glove_specs = [
            ("Tempered", (12.0, 20.0)),
            ("Illusory", (92.0,)),
            ("Athlete's", (142.0,)),
            ("of Dueling", ()),
            ("of Renown", (14.0,)),
            ("of Ruin", (30.0,)),
        ]
        glove_augs = ["Rune of Renown"]
    elif not is_chase:
        glove_specs = [
            ("Tempered", (13.0, 22.0)),
            ("Illusory", (94.0,)),
            ("Athlete's", (148.0,)),
            ("of Dueling", ()),
            ("of Renown", (15.0,)),
            ("of Ruin", (32.0,)),
        ]
        glove_augs = ["Rune of Renown"]
    else:
        glove_specs = [
            ("Flaring", (16.0, 26.0)),
            ("Illusory", (98.0,)),
            ("Athlete's", (154.0,)),
            ("of Dueling", ()),
            ("of Renown", (16.0,)),
            ("of Ruin", (34.0,)),
        ]
        glove_augs = ["Rune of Renown"]
    items.append(
        build_rare_dagger_item(
            "Gloves1",
            "Starter Wraps" if is_early else "Nightfall Wraps",
            g_base,
            "Gloves_dex_int",
            glove_specs,
            glove_augs,
        )
    )

    # 5. Boots: Velour Shoes (Early Lv75) or Daggerfoot Shoes (Mid/Late/Chase Lv80)
    b_base = "Velour Shoes" if is_early else "Daggerfoot Shoes"
    if is_early:
        boot_specs = [
            ("Cheetah's", ()),
            ("Unreal", (85.0,)),
            ("Virile", (125.0,)),
            ("of the Falcon", (20.0,)),
            ("of the Ice", (37.0,)),
            ("of the Lightning", (37.0,)),
        ]
        boot_augs = ["Greater Body Rune"]
    elif is_mid:
        boot_specs = [
            ("Cheetah's", ()),
            ("Illusory", (92.0,)),
            ("Athlete's", (142.0,)),
            ("of the Phantom", (31.0,)),
            ("of the Ice", (39.0,)),
            ("of the Lightning", (39.0,)),
        ]
        boot_augs = ["Farrul's Rune of the Chase"]
    elif not is_chase:
        boot_specs = [
            ("Cheetah's", ()),
            ("Illusory", (94.0,)),
            ("Athlete's", (148.0,)),
            ("of the Phantom", (32.0,)),
            ("of Haast", (43.0,)),
            ("of Ephij", (43.0,)),
        ]
        boot_augs = ["Farrul's Rune of the Chase"]
    else:
        boot_specs = [
            ("Hellion's", ()),
            ("Illusory", (98.0,)),
            ("Athlete's", (154.0,)),
            ("of the Phantom", (33.0,)),
            ("of Haast", (43.0,)),
            ("of Ephij", (43.0,)),
        ]
        boot_augs = ["Farrul's Rune of the Chase"]
    items.append(
        build_rare_dagger_item(
            "Boots1",
            "Starter Shoes" if is_early else "Phantom Stride",
            b_base,
            "Boots_dex_int",
            boot_specs,
            boot_augs,
        )
    )

    # 6. Amulet:
    #   Early (Lv75): Starter Rare Amber Amulet (+2 Melee, Life, ES, Crit, Res — NO Hinekora!)
    #   Mid/Late/Chase: Hinekora's Sight (if use_hinekora) OR Rare Solar/Amber Amulet (+3 Melee)!
    if is_early:
        am_specs = [
            ("Robust", (92.0,)),
            ("Dazzling", (65.0,)),
            ("Dauntless", (35.0,)),
            ("of Dueling", ()),
            ("of Ruin", (31.0,)),
            ("of Euphoria", (54.0,)),
        ]
        items.append(
            build_rare_dagger_item(
                "Amulet1",
                "Starter Amber Pendant",
                "Amber Amulet",
                "Amulets",
                am_specs,
                [],
                quality=0,
                anoint_name=anoint_name,
            )
        )
    elif use_hinekora:
        ev_r = 780 if is_mid else (850 if not is_chase else 920)
        acc_r = 780 if is_mid else (850 if not is_chase else 920)
        items.append(
            v2.build_unique(
                "Amulet1",
                "Hinekora's Sight",
                "Stellar Amulet",
                55,
                [
                    f"+{acc_r} to Accuracy Rating",
                    f"+{ev_r} to Evasion Rating",
                    "Cannot be Blinded",
                    "Inevitable Attack Critical Hits",
                ],
                quality=0,
                anoint_node=ANOINT_IDS.get(anoint_name, "54425"),
                anoint_name=anoint_name,
            )
        )
    else:
        if use_solar_amulet:
            am_base, am_name = "Solar Amulet", "Solar Pendant"
            am_p1 = ("Countess'", (48.0 if not is_chase else 49.0,))
        else:
            am_base, am_name = "Amber Amulet", ("Mid Vesper Pendant" if is_mid else "Vesper Pendant")
            am_p1 = ("Athlete's", (142.0 if is_mid else (146.0 if not is_chase else 154.0),))
        if is_mid and not use_solar_amulet:
            am_specs = [
                am_p1,
                ("Dazzling", (65.0,)),
                ("Dauntless", (36.0,)),
                ("of Dueling", ()),
                ("of Ruin", (32.0,)),
                ("of Ferocity", (32.0,)),
            ]
        elif not is_chase:
            am_specs = [
                am_p1,
                ("Scintillating", (74.0,)),
                ("Indomitable", (41.0,)),
                ("of Battle", ()),
                ("of Unmaking", (37.0,)),
                ("of Destruction", (37.0,)),
            ]
        else:
            am_specs = [
                am_p1,
                ("Incandescent", (84.0,)),
                ("Unassailable", (47.0,)),
                ("of Battle", ()),
                ("of Unmaking", (38.0,)),
                ("of Destruction", (38.0,)),
            ]
        items.append(
            build_rare_dagger_item(
                "Amulet1",
                am_name,
                am_base,
                "Amulets",
                am_specs,
                [],
                quality=0,
                anoint_name=anoint_name,
            )
        )

    # 7. Rings: Genuine 4-tier progression (Early uses of Euphoria + of the Arid Phys Mana Leech; Mid/Late/Chase use double of Nirvana!)
    if is_early:
        r1_specs = [
            ("Razor-sharp", (9.0, 16.0)),
            ("Robust", (90.0,)),
            ("Mazarine", (130.0,)),
            ("of Euphoria", (54.0,)),
            ("of Magma", (37.0,)),
            ("of the Lightning", (37.0,)),
        ]
        r2_mana_early = ("of Euphoria", (54.0,)) if weapon_style == "triple_ele" else ("of the Arid", (6.5,))
        r2_specs = [
            ("Razor-sharp", (9.0, 16.0)),
            ("Robust", (90.0,)),
            ("Mazarine", (130.0,)),
            r2_mana_early,
            ("of the Ice", (37.0,)),
            ("of Exile", (20.0,)),
        ]
    elif is_mid:
        r1_specs = [
            ("Tempered", (12.0, 21.0)),
            ("Virile", (122.0,)),
            ("Mazarine", (136.0,)),
            ("of Nirvana", (60.0,)),
            ("of Magma", (39.0,)),
            ("of the Lightning", (39.0,)),
        ]
        r2_specs = [
            ("Tempered", (12.0, 21.0)),
            ("Virile", (122.0,)),
            ("Mazarine", (136.0,)),
            ("of Nirvana", (60.0,)),
            ("of the Ice", (39.0,)),
            ("of Exile", (22.0,)),
        ]
    elif not is_chase:
        r_flat = ("Tempered", (13.0, 23.0))
        r_mana = ("Mazarine", (140.0,))
        r1_specs = [
            r_flat,
            ("Virile", (124.0,)),
            r_mana,
            ("of Nirvana", (62.0,)),
            ("of Tzteosh", (43.0,)),
            ("of Ephij", (43.0,)),
        ]
        r2_mana_suf = ("of Nirvana", (62.0,)) if ring2_nirvana else ("of the Arid", (6.5,))
        r2_specs = [r_flat, ("Virile", (124.0,)), r_mana, r2_mana_suf, ("of Haast", (43.0,)), ("of Exile", (22.0,))]
    else:
        r_flat = ("Flaring", (16.0, 28.0))
        r_mana = ("Zaffre", (170.0,))
        r1_specs = [
            r_flat,
            ("Virile", (134.0,)),
            r_mana,
            ("of Nirvana", (66.0,)),
            ("of the Titan", (32.0,)),
            ("of Tzteosh", (43.0,)),
        ]
        r2_mana_suf = ("of Nirvana", (66.0,)) if ring2_nirvana else ("of the Arid", (6.5,))
        r2_specs = [r_flat, ("Virile", (134.0,)), r_mana, r2_mana_suf, ("of Ephij", (43.0,)), ("of Bameth", (25.0,))]
    items.append(build_rare_dagger_item("Ring1", "Gale Loop", "Prismatic Ring", "Rings", r1_specs, [], quality=0))
    items.append(build_rare_dagger_item("Ring2", "Void Band", "Amethyst Ring", "Rings", r2_specs, [], quality=0))

    # 8. Belt: Rare Heavy Belt (Early/Mid/Late) / Mageblood (Chase ONLY!)
    if is_chase:
        items.append(v2.make_belt("chase", belt_kind="mageblood", mb_preset="ev_es"))
    elif is_early:
        items.append(
            build_rare_dagger_item(
                "Belt1",
                "Starter Heavy Belt",
                "Heavy Belt",
                "Belts",
                [
                    ("Athlete's", (146.0,)),
                    ("Chalybeous", (115.0,)),
                    ("of the Gorilla", (24.0,)),
                    ("of Magma", (37.0,)),
                    ("of the Lightning", (37.0,)),
                ],
                [],
                quality=0,
            )
        )
    elif is_mid:
        items.append(
            build_rare_dagger_item(
                "Belt1",
                "Mid Shadow Sash",
                "Heavy Belt",
                "Belts",
                [("Fecund", (162.0,)), ("of the Titan", (33.0,)), ("of Magma", (39.0,)), ("of the Lightning", (39.0,))],
                [],
                quality=0,
            )
        )
    else:
        items.append(
            build_rare_dagger_item(
                "Belt1",
                "Shadow Sash",
                "Heavy Belt",
                "Belts",
                [("Fecund", (166.0,)), ("of the Titan", (33.0,)), ("of Tzteosh", (43.0,)), ("of Ephij", (43.0,))],
                [],
                quality=0,
            )
        )

    # 9. Jewels: 2x 2-mod (Early) / 2x 3-mod (Mid/Late) Sapphire + Prism of Belief (+2 SA, Chase ONLY!)
    for j_idx in (1, 2):
        if is_early:
            jspecs = [("Shimmering", (13.0,)), ("of Potency", (13.0,))]
        elif is_mid:
            jspecs = [("Shimmering", (14.0,)), ("Blasting", (5.0,)), ("of Potency", (14.0,))]
        else:
            jspecs = [
                ("Shimmering", (15.0 if not is_chase else 17.0,)),
                ("Blasting", (5.0 if not is_chase else 6.0,)),
                ("of Potency", (15.0 if not is_chase else 17.0,)),
            ]
        items.append(
            build_rare_dagger_item(
                f"Jewel{j_idx}", f"Lunar Shard #{j_idx}", "Sapphire", "Sapphire", jspecs, [], quality=0
            )
        )
    if is_chase:
        items.append(
            build_unique(
                "Jewel3",
                "Prism of Belief",
                "Diamond",
                80,
                ["+2 to Level of all Shadow Assault Skills", "Corrupted"],
                quality=0,
                notes="2-skill Chase budget target (+2 Shadow Assault)",
            )
        )
    return items


def aggregate_dagger_loadout(items: list[LiteralItem]) -> dict[str, any]:
    """Aggregate Dual-Wield Dagger weapons + armour + global stats cleanly."""
    import dataclasses

    norm_items = [
        dataclasses.replace(
            it, slot=("Weapon2" if it.slot == "Weapon1" else ("Offhand2" if it.slot == "Offhand1" else it.slot))
        )
        for it in items
    ]
    agg = v3.aggregate_v3_loadout(norm_items)
    # Support Weapon1/Offhand1 (Early/Mid/Late Set I) AND Weapon2/Offhand2 (Chase Set II)!
    mh = next(it for it in items if it.slot in ("Weapon1", "Weapon2"))
    oh = next(it for it in items if it.slot in ("Offhand1", "Offhand2"))
    agg["mh_local"] = dict(mh.computed_local)
    agg["oh_local"] = dict(oh.computed_local)
    agg["weapon_cold_min"] = 0.5 * (mh.computed_local.get("cold_min", 0.0) + oh.computed_local.get("cold_min", 0.0))
    agg["weapon_cold_max"] = 0.5 * (mh.computed_local.get("cold_max", 0.0) + oh.computed_local.get("cold_max", 0.0))
    agg["weapon_phys_min"] = 0.5 * (mh.computed_local.get("phys_min", 0.0) + oh.computed_local.get("phys_min", 0.0))
    agg["weapon_phys_max"] = 0.5 * (mh.computed_local.get("phys_max", 0.0) + oh.computed_local.get("phys_max", 0.0))
    agg["weapon_aps"] = 0.5 * (mh.computed_local.get("aps", 1.8) + oh.computed_local.get("aps", 1.8))
    agg["weapon_crit"] = 0.5 * (mh.computed_local.get("crit_chance", 15.0) + oh.computed_local.get("crit_chance", 15.0))
    agg["has_lunaris_ambush"] = mh.base_name == "Crescent Dagger" or oh.base_name == "Crescent Dagger"
    # Per-item attribute contributions & base requirements for strict zero self-equipping gap checks
    slot_attr_reqs: list[dict[str, int | str]] = []
    for it in items:
        base = v2.BASES.get(it.base_name)
        if base is None:
            continue
        slot_attr_reqs.append(
            {
                "slot": it.slot,
                "name": it.name,
                "base_name": it.base_name,
                "req_lv": int(it.req_lv),
                "req_str": int(base.req_str),
                "req_dex": int(base.req_dex),
                "req_int": int(base.req_int),
                "give_str": int(it.computed_global.get("str", 0.0)),
                "give_dex": int(it.computed_global.get("dex", 0.0)),
                "give_int": int(it.computed_global.get("int", 0.0)),
            }
        )
    agg["slot_attr_reqs"] = slot_attr_reqs
    # Prism of Belief +2 Shadow Assault already parsed in _v10_dagger_parse!
    return agg


if __name__ == "__main__":
    for tier in ("late", "chase"):
        for sol in (False, True):
            its = build_dagger_loadout(tier, use_solar_amulet=sol)
            a = aggregate_dagger_loadout(its)
            g = a["global"]
            f = g.get("fire_res", 0) - 60
            c = g.get("cold_res", 0) - 60
            l = g.get("light_res", 0) - 60
            ch = g.get("chaos_res", 0)
            print(
                f"{tier:5s} solar={sol!s:5s} | MH/OH pDPS={a['mh_local']['pdps']:.0f} eDPS={a['mh_local']['edps']:.0f} tot={a['mh_local']['total_dps']:.0f} "
                f"crit={a['weapon_crit']:.1f}% | Body EV/ES={a['body_local_evasion']:.0f}/{a['body_local_es']:.0f} "
                f"| GraceSp={100 + int(a['body_local_evasion'] // 20) + int(a['body_local_es'] // 8)} "
                f"| Res={f:.0f}/{c:.0f}/{l:.0f}/{ch:.0f} | +Melee={g.get('melee_gem_lv', 0):.0f}"
            )
    e_its = build_dagger_loadout("late", use_solar_amulet=False, early_lv75=True)
    for it in e_its:
        assert it.req_lv <= 75, f"Early item {it.name} req Lv{it.req_lv} > 75!"
    print("Early Lv75 dagger loadout PASSED all req_lv <= 75 checks!")
