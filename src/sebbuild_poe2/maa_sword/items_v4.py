"""Thin Master at Arms tier-item assembly & support configs wired directly to `core.item_model`, `core.mechanics` & `core.roll_policy`."""

from __future__ import annotations

import dataclasses
from functools import lru_cache
from itertools import combinations

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.core import roll_policy as rp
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
    augs = (
        ("Greater Body Rune", "Greater Body Rune")
        if t in ("early", "mid", "late")
        else ("Perfect Body Rune", "Perfect Body Rune")
    )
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
            mid_g_rune = gloves_rune or "Greater Body Rune"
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
            late_g_rune = gloves_rune or "Greater Body Rune"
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


# ---------------------------------------------------------------------------
# Diverse Equipment Architecture Builder (reassessing ALL fixed gear choices)
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class MaaGearSpec:
    """Complete serializable specification for a Master at Arms endgame equipment loadout.

    Designed for joint search across fixed-unique chassis alternatives, 2H sword bases,
    weapon/armour runes, affix trade-offs (attributes vs res/crit/sustain), and future
    `core.special_variants` integration (`special_variants` tuple).
    """

    helm_mode: str = "blood_price"  # "blood_price" | "rare_crit" | "rare_crit_lightning"
    body_mode: str = "cloak_of_flame"  # "cloak_of_flame" | "rare_armour"
    amulet_mode: str = "hinekora"  # "hinekora" | "rare_melee_spirit" | "rare_melee_crit" | "beacon_of_azis"
    belt_mode: str = "rare_heavy"  # "rare_heavy" | "rare_heavy_armour_str" | "ryslatha" | "soul_tether" | "mageblood_speed_res" | "mageblood_crit_res" | "mageblood_crit_speed" | "mageblood_maxres_speed"
    sword_base: str = "Greatsword"  # "Greatsword" | "Flamberge" | "Holy Longsword" | "Balanced Longsword" | "Khanda" | "Hungering Longsword" | "Lithe Blade"
    sword_suffixes: str = "berserk_ruin"  # "berserk_ruin" | "berserk_infamy" | "berserk_ferocity" | "infamy_ruin" | "infamy_ferocity" | "ruin_ferocity"
    weapon_runes: str = "iron_iron"  # "iron_iron" | "saqawal_iron" | "fenumus_iron" | "jiquani_iron"
    gloves_rune: str = "auto"  # "auto" | "Perfect Body Rune" | "Greater Body Rune" | "Idol of Sirrius"
    gloves_crit: bool = False  # True -> Crit Damage Bonus suffix instead of Attack Speed on Gloves
    boots_mode: str = "armour"  # "armour" | "evasion" | "evasion_deflect" | "atziris_step"
    boots_rune: str = "auto"  # "auto" | "Farrul's Rune of the Chase" | "Perfect Body Rune"
    ring2_mode: str = "rare"  # "rare" | "bereks_grip"
    sustain_mode: str = "blood_magic"  # "blood_magic" | "mana"
    need_cm_ele_buffer: bool = False  # True -> keep +10% Ele Res headroom for Controlled Metamorphosis
    giants_blood: bool = (
        False  # True -> Giant's Blood (32349): wield 2H swords in one hand (3x attr req, half Str Life)
    )
    offhand_mode: str = (
        "none"  # "none" | "same_2h" | "rare_2h" | "agnar" | "sable_edge" | "oro" | "rare_shield" | "redblade_banner"
    )
    offhand_sword_base: str = ""  # Optional override for offhand 2H sword base (empty -> sword_base or "Greatsword")
    use_laviangas: bool = False  # True -> equip Lavianga's Spirits on Mana builds (counts as constant Mana Flask use)
    special_variants: tuple[dict, ...] = ()  # Drop-in hook for `core.special_variants`

    def to_dict(self) -> dict:
        d = dataclasses.asdict(self)
        d["special_variants"] = list(self.special_variants)
        return d

    @classmethod
    def from_dict(cls, raw: dict | None) -> MaaGearSpec:
        if not raw:
            return cls()
        kw = {k: v for k, v in raw.items() if k in cls.__dataclass_fields__}
        if "special_variants" in kw and isinstance(kw["special_variants"], list):
            kw["special_variants"] = tuple(kw["special_variants"])
        return cls(**kw)

    def tag(self) -> str:
        bt = f":b={self.boots_mode}" if self.boots_mode != "armour" else ""
        br = f":br={self.boots_rune}" if self.boots_rune != "auto" else ""
        r2 = f":r2={self.ring2_mode}" if self.ring2_mode != "rare" else ""
        return (
            f"{self.helm_mode}|{self.body_mode}|{self.amulet_mode}|{self.belt_mode}|"
            f"{self.sword_base}:{self.sword_suffixes}:{self.weapon_runes}|"
            f"g={self.gloves_rune}:gc={int(self.gloves_crit)}{bt}{br}{r2}|s={self.sustain_mode}"
        )


def make_ryslathas_coil(tier: str) -> v2.LiteralItem:
    """PoE2 1.0 `Ryslatha's Coil` (`Ryslathas_Coil.txt` 1.0.0: 30-40% more max Phys, 30% less min Phys)."""
    t = tier.strip().lower()
    life = {"early": 90, "mid": 92, "late": 94, "chase": 96}[t]
    flask_rec = {"early": 40, "mid": 42, "late": 44, "chase": 46}[t]
    more_max = {"early": 35, "mid": 36, "late": 37, "chase": 38}[t]
    charms = 2 if t == "chase" else 1
    errs = rp.validate_unique_rolls(
        "Ryslatha's Coil",
        (
            rp.UniqueRoll("life", float(life), 80.0, 100.0),
            rp.UniqueRoll("flask_life_recovery", float(flask_rec), 30.0, 50.0),
            rp.UniqueRoll("more_max_phys", float(more_max), 30.0, 40.0),
        ),
        t,
    )
    if errs:
        raise ValueError("; ".join(errs))
    return v2.build_unique(
        "Belt1",
        "Ryslatha's Coil",
        "Ornate Belt",
        75,
        [
            f"Has {charms} Charm Slot" + ("s" if charms > 1 else ""),
            f"+{life} to maximum Life",
            f"{flask_rec}% increased Flask Life Recovery rate",
            f"{more_max}% more maximum Physical Attack Damage",
            "30% less minimum Physical Attack Damage",
        ],
        quality=0,
    )


def make_beacon_of_azis_tier(tier: str, anoint_name: str = "") -> v2.LiteralItem:
    """PoE2 1.0 `Beacon of Azis` (`Beacon_of_Azis.txt`: +42-44 Spirit, Crits ignore Enemy Monster Ele Res)."""
    t = tier.strip().lower()
    imp_sp = {"early": 12, "mid": 13, "late": 13, "chase": 14}[t]
    mana = {"early": 80, "mid": 84, "late": 88, "chase": 92}[t]
    errs = rp.validate_unique_rolls(
        "Beacon of Azis",
        (
            rp.UniqueRoll("implicit_spirit", float(imp_sp), 10.0, 15.0),
            rp.UniqueRoll("mana", float(mana), 60.0, 100.0),
        ),
        t,
    )
    if errs:
        raise ValueError("; ".join(errs))
    return v2.build_unique(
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
        anoint_name=anoint_name or None,
        implicit_override=[f"+{imp_sp} to Spirit"],
        implicit_effects_override={"spirit": float(imp_sp)},
    )


def make_atziris_step(tier: str) -> v2.LiteralItem:
    """PoE2 1.0 `Atziri's Step` (`data/poe2db_1.0/Atziris_Step.txt`: Cinched Boots, 50% EV->Deflection, -9% Deflect prev)."""
    t = tier.strip().lower()
    ev_inc = {"early": 96, "mid": 100, "late": 106, "chase": 110}[t]
    defl_pct = {"early": 48, "mid": 50, "late": 52, "chase": 54}[t]
    life = {"early": 84, "mid": 88, "late": 90, "chase": 92}[t]
    defl_pen = {"early": -10, "mid": -9, "late": -8, "chase": -8}[t]
    errs = rp.validate_unique_rolls(
        "Atziri's Step",
        (
            rp.UniqueRoll("inc_evasion", float(ev_inc), 80.0, 120.0),
            rp.UniqueRoll("ev_to_deflection_pct", float(defl_pct), 40.0, 60.0),
            rp.UniqueRoll("flat_life", float(life), 70.0, 100.0),
            rp.UniqueRoll("deflection_dmg_prevented_pct", float(defl_pen), -12.0, -6.0),
        ),
        t,
    )
    if errs:
        raise ValueError("; ".join(errs))
    return v2.build_unique(
        "Boots1",
        "Atziri's Step",
        "Cinched Boots",
        65,
        [
            "30% increased Movement Speed",
            f"{ev_inc}% increased Evasion Rating",
            f"Gain Deflection Rating equal to {defl_pct}% of Evasion Rating",
            f"+{life} to maximum Life",
            f"{defl_pen}% to amount of Damage Prevented by Deflection",
            "Cannot be Light Stunned by Deflected Hits",
        ],
        quality=20,
    )


def make_bereks_grip(tier: str) -> v2.LiteralItem:
    """PoE2 1.0 `Berek's Grip` (`Two-Stone Ring`, `ModItemExclusive.lua:2044`, `poe2db.tw/us/Bereks_Grip`)."""
    t = tier.strip().lower()
    imp_cl = {"early": 13, "mid": 14, "late": 14, "chase": 15}[t]
    dex_int = {"early": 14, "mid": 15, "late": 16, "chase": 18}[t]
    exp_cl = {"early": 14, "mid": 15, "late": 16, "chase": 18}[t]
    chill_crit = {"early": 40, "mid": 42, "late": 44, "chase": 46}[t]
    errs = rp.validate_unique_rolls(
        "Berek's Grip",
        (
            rp.UniqueRoll("implicit_cold_light_res", float(imp_cl), 12.0, 16.0),
            rp.UniqueRoll("dex_and_int", float(dex_int), 10.0, 20.0),
            rp.UniqueRoll("cold_light_res", float(exp_cl), 10.0, 20.0),
            rp.UniqueRoll("reduced_crit_while_chilled", float(chill_crit), 35.0, 50.0),
        ),
        t,
    )
    if errs:
        raise ValueError("; ".join(errs))
    return v2.build_unique(
        "Ring2",
        "Berek's Grip",
        "Two-Stone Ring",
        75,
        [
            f"+{dex_int} to Dexterity and Intelligence",
            f"+{exp_cl}% to Cold and Lightning Resistances",
            f"Hits against you have {chill_crit}% reduced Critical Hit Chance while you are Chilled",
            "Wind Skills which can be boosted by Elemental Ground Surfaces count as being boosted by Shocked Ground",
        ],
        quality=0,
        implicit_override=[f"+{imp_cl}% to Cold and Lightning Resistances"],
        implicit_effects_override={"cold_res": float(imp_cl), "light_res": float(imp_cl)},
    )


def make_mageblood_variant(preset: str) -> v2.LiteralItem:
    """Chase `Mageblood` presets strictly enforcing `<= 40%` duplicate effect & `<= 2` Charm Slots via `core.item_model`."""
    from sebbuild_poe2.core import item_model as _im

    p = preset.strip().lower()
    if p == "mageblood_speed_res":
        return _im.make_mageblood("chase", preset="speed_res")
    if p == "mageblood_crit_res":
        return _im.make_mageblood("chase", preset="crit_res")
    if p == "mageblood_crit_speed":
        return _im.make_mageblood("chase", preset="crit_speed")
    if p == "mageblood_maxres_speed":
        return _im.make_mageblood("chase", legacies=("Silver", "Silver", "Ruby", "Bismuth"))
    if p == "mageblood_crit_jade_res":
        return _im.make_mageblood("chase", legacies=("Diamond", "Diamond", "Jade", "Bismuth"))
    if p == "mageblood_speed_jade_res":
        return _im.make_mageblood("chase", legacies=("Silver", "Silver", "Jade", "Bismuth"))
    if p == "mageblood_crit_stib_res":
        return _im.make_mageblood("chase", legacies=("Diamond", "Diamond", "Stibnite", "Bismuth"))
    if p == "mageblood_crit_granite_res":
        return _im.make_mageblood("chase", legacies=("Diamond", "Diamond", "Granite", "Bismuth"))
    if p == "mageblood_crit_ruby_res":
        return _im.make_mageblood("chase", legacies=("Diamond", "Diamond", "Ruby", "Bismuth"))
    if p == "mageblood_jade_stib_crit_res":
        return _im.make_mageblood("chase", legacies=("Diamond", "Jade", "Stibnite", "Bismuth"))
    if p == "mageblood_jade_stib_speed_res":
        return _im.make_mageblood("chase", legacies=("Silver", "Jade", "Stibnite", "Bismuth"))
    if p == "mageblood_granite_basalt_speed_res":
        return _im.make_mageblood("chase", legacies=("Silver", "Granite", "Basalt", "Bismuth"))
    return _im.make_mageblood("chase", preset="speed_res")


@lru_cache(maxsize=4)
def physical_sword_crafts(tier: str) -> dict[str, tuple]:
    """Allocate the scarce high-tier affixes across all six slots on a physical sword.

    Names and roll ranges come from mods_json/Two_Hand_Swords.json. Each
    entry uses the same representative roll across all bases and rune pairs.
    """
    i = ("early", "mid", "late", "chase").index(tier)
    # The prefix families are local physical, added physical and hybrid accuracy.
    ordinary = (
        (("Cruel", (142,)), ("Razor-sharp", (24, 40)), ("Conqueror's", (58, 132))),
        (("Tyrannical", (160,)), ("Tempered", (33, 56)), ("Emperor's", (68, 158))),
        (("Tyrannical", (164,)), ("Tempered", (36, 60)), ("Emperor's", (71, 166))),
        (("Tyrannical", (166,)), ("Tempered", (39, 65)), ("Emperor's", (73, 170))),
    )[i]
    premium = (
        (("Tyrannical", (161,)), ("Tempered", (33, 56)), ("Emperor's", (69, 161))),
        (("Merciless", (174,)), ("Flaring", (41, 70)), ("Dictator's", (77, 185))),
        (("Merciless", (175,)), ("Flaring", (42, 72)), ("Dictator's", (77, 188))),
        (("Merciless", (175,)), ("Flaring", (47, 79)), ("Dictator's", (78, 192))),
    )[i]
    suffixes = (
        (
            (("of Conflict", ()), ("of Battle", ())),
            (("of Fame", (21,)), ("of Infamy", (24,))),
            (("of Calamity", (42,)), ("of Ruin", (51,))),
            (("of Fury", (18,)), ("of Ferocity", (21,))),
            (None, ("of Raging", (10,))),
        )
        if not i
        else (
            (("of Battle", ()), ("of War", ())),
            (("of Infamy", (24 if i < 3 else 25,)), ("of Celebration", (27,))),
            (("of Ruin", ((51, 53, 54)[i - 1],)), ("of Unmaking", (61 + i,))),
            (("of Ferocity", (21 if i == 1 else 22,)), ("of Destruction", (24,))),
            (("of Raging", (10 if i == 1 else 11,)), ("of Berserking", (15 if i < 3 else 16,))),
        )
    )
    quota = rp.RARE_MAX_T1[tier] if i else rp.RARE_MAX_T2[tier]
    crafts = {}
    for suffix_group in combinations(suffixes, 3):
        for promoted in combinations(range(6), quota):
            pairs = (*zip(ordinary, premium, strict=True), *suffix_group)
            mods = tuple(pair[index in promoted] for index, pair in enumerate(pairs))
            if None not in mods:
                key = "craft_" + "_".join(mod[0].removeprefix("of ").lower() for mod in mods)
                crafts[key] = mods
    return crafts


def _dedupe_weapon_augments(
    augs: list[str],
    tier: str,
    used_limited: set[str] | frozenset[str],
) -> list[str]:
    """Replace any `Limited to: 1` augment already socketed in the main-hand weapon with an Iron Rune."""
    fallback = "Greater Iron Rune (Weapon)" if tier in ("early", "mid") else "Perfect Iron Rune (Weapon)"
    out: list[str] = []
    for ak in augs:
        aname = v2.AUGMENTS[ak].name if ak in v2.AUGMENTS else ak
        if (ak in v2.LIMITED_1_AUGMENTS or aname in v2.LIMITED_1_AUGMENTS) and (
            ak in used_limited or aname in used_limited
        ):
            out.append(fallback)
        else:
            out.append(ak)
    return out


def make_echo_of_kalandra(tier: str = "chase", *, slot: str = "Weapon2") -> v2.LiteralItem:
    """PoE2 1.0.0c `Echo of Kalandra` (`Primordial Blade`, Lv90, Main Hand only, Chase; `Two_Hand_Swords.txt`)."""
    t = tier.strip().lower()
    if slot not in ("Weapon1", "Weapon2"):
        raise ValueError(f"Echo of Kalandra can only be wielded in the Main Hand (got slot={slot!r})")
    if t != "chase":
        raise ValueError(f"Echo of Kalandra requires Lv90 and is Chase-only (got tier={tier!r})")
    phys_pct, sword_lv, all_attr = 180, 8, 12
    errs = rp.validate_unique_rolls(
        "Echo of Kalandra",
        (
            rp.UniqueRoll("inc_phys", float(phys_pct), 150.0, 200.0),
            rp.UniqueRoll("sword_gem_lv", float(sword_lv), 5.0, 10.0),
            rp.UniqueRoll("all_attr", float(all_attr), 10.0, 15.0),
        ),
        t,
    )
    if errs:
        raise ValueError("; ".join(errs))
    it = v2.build_unique(
        slot,
        "Echo of Kalandra",
        "Primordial Blade",
        90,
        [
            "Grants Skill: Level 20 Reflection",
            "Bejewelled",
            f"{phys_pct}% increased Physical Damage",
            "Gain 10% of Physical Damage as Extra Fire Damage per Ruby Socketed",
            "Gain 10% of Physical Damage as Extra Lightning Damage per Emerald Socketed",
            "Gain 10% of Physical Damage as Extra Cold Damage per Sapphire Socketed",
            "Gain 10% of Physical Damage as each Damage Types per Diamond Socketed",
            "12% increased Rarity of Items found",
            "15% increased Attack Speed",
            f"+{sword_lv} to Level of all Sword Skill Gems",
            f"+{all_attr} to all Attributes",
            "Can only be wielded in the Main Hand",
        ],
        augments=["Perfect Iron Rune (Weapon)", "Perfect Iron Rune (Weapon)"],
        quality=20,
        req_lv_override=90,
    )
    it.computed_global["sword_gem_lv"] = float(sword_lv)
    it.computed_global["echo_of_kalandra"] = 1.0
    it.computed_global["main_hand_only"] = 1.0
    return it


def make_sable_edge(
    tier: str,
    *,
    slot: str = "Weapon2",
    used_limited: set[str] | frozenset[str] = frozenset(),
) -> v2.LiteralItem:
    """PoE2 1.0.0c `Sable Edge` (`Covetous Blade`, Lv65, Overleech + +2..3 Melee; `Two_Hand_Swords.txt`)."""
    t = tier.strip().lower()
    phys_pct = {"early": 285, "mid": 295, "late": 310, "chase": 325}[t]
    melee_lv = 2 if t in ("early", "mid") else 3
    str_dex = {"early": 23, "mid": 24, "late": 25, "chase": 27}[t]
    leech = {"early": 16, "mid": 17, "late": 17, "chase": 18}[t]
    errs = rp.validate_unique_rolls(
        "Sable Edge",
        (
            rp.UniqueRoll("inc_phys", float(phys_pct), 250.0, 350.0),
            rp.UniqueRoll("melee_gem_lv", float(melee_lv), 2.0, 3.0),
            rp.UniqueRoll("str_and_dex", float(str_dex), 20.0, 30.0),
            rp.UniqueRoll("implicit_phys_leech", float(leech), 15.0, 20.0),
        ),
        t,
    )
    if errs:
        raise ValueError("; ".join(errs))
    iron = "Greater Iron Rune (Weapon)" if t in ("early", "mid") else "Perfect Iron Rune (Weapon)"
    augs = _dedupe_weapon_augments([iron, iron], t, used_limited)
    it = v2.build_unique(
        slot,
        "Sable Edge",
        "Covetous Blade",
        75 if t != "chase" else 82,
        [
            "Grants Skill: Level 15 Feasting Blade",
            f"{phys_pct}% increased Physical Damage",
            f"+{melee_lv} to Level of all Melee Skills",
            f"+{str_dex} to Strength and Dexterity",
            "Bleeding you inflict deals damage 100% faster",
            "25% increased Attack Speed while Leeching",
            "Life Leech effects are not removed when Unreserved Life is Filled",
        ],
        augments=augs,
        quality=20,
        implicit_override=[f"Leeches {leech}% of Physical Damage as Life"],
        implicit_effects_override={"phys_life_leech": float(leech)},
    )
    it.computed_global["as_while_leeching"] = 25.0
    it.computed_global["overleech"] = 1.0
    return it


def make_redblade_banner(tier: str, *, slot: str = "Offhand2") -> v2.LiteralItem:
    """PoE2 1.0.0c `Redblade Banner` (`Heraldric Tower Shield`; `Redblade_Banner.txt`)."""
    t = tier.strip().lower()
    blk_pct = {"early": 12, "mid": 12, "late": 13, "chase": 14}[t]
    ar_pct = {"early": 95, "mid": 100, "late": 105, "chase": 110}[t]
    str_val = {"early": 23, "mid": 24, "late": 25, "chase": 27}[t]
    stun_val = {"early": 120, "mid": 125, "late": 130, "chase": 135}[t]
    errs = rp.validate_unique_rolls(
        "Redblade Banner",
        (
            rp.UniqueRoll("inc_block", float(blk_pct), 10.0, 15.0),
            rp.UniqueRoll("inc_armour", float(ar_pct), 80.0, 120.0),
            rp.UniqueRoll("str", float(str_val), 20.0, 30.0),
            rp.UniqueRoll("stun_threshold", float(stun_val), 100.0, 150.0),
        ),
        t,
    )
    if errs:
        raise ValueError("; ".join(errs))
    aug = "Greater Body Rune" if t in ("early", "mid") else "Perfect Iron Rune (Armour)"
    it = v2.build_unique(
        slot,
        "Redblade Banner",
        "Heraldric Tower Shield",
        75 if t != "chase" else 82,
        [
            "Grants Skill: Raise Shield",
            f"{blk_pct}% increased Block chance",
            f"{ar_pct}% increased Armour",
            f"+{str_val} to Strength",
            f"+{stun_val} to Stun Threshold",
            "Enemies in your Presence have double Power",
            "Gain Redblade Ferocity for 8 seconds when your Warcry counts at least 20 Power",
        ],
        augments=[aug],
        quality=20,
    )
    it.computed_local["block"] = round(26.0 * (1.0 + blk_pct / 100.0), 1)
    it.computed_global["double_enemy_power"] = 1.0
    return it


def make_rare_tower_shield(tier: str, *, slot: str = "Offhand2") -> v2.LiteralItem:
    """Conservative PoE2 1.0 `Blacksteel Tower Shield` for `Giant's Blood` `2H + Shield` setups."""
    t = tier.strip().lower()
    life = {"early": 100, "mid": 120, "late": 135, "chase": 150}[t]
    ar_pct = {"early": 70, "mid": 85, "late": 95, "chase": 105}[t]
    res = {"early": 25, "mid": 30, "late": 34, "chase": 38}[t]
    aug = "Greater Body Rune" if t in ("early", "mid") else "Perfect Body Rune"
    return v2.finalize_item(
        v2.LiteralItem(
            slot=slot,
            rarity="Rare",
            name="Bastion Bulwark",
            base_name="Blacksteel Tower Shield",
            ilvl=75 if t != "chase" else 82,
            quality=20,
            unique_lines=[
                f"+{life} to maximum Life",
                f"{ar_pct}% increased Armour",
                f"+{res}% to Fire Resistance",
                f"+{res}% to Cold Resistance",
            ],
            augments=[aug],
            notes="Conservative Giant's Blood 2H+Shield rare Blacksteel Tower Shield (26% base block).",
        )
    )


def make_2h_sword_for_spec(
    tier: str,
    base_name: str,
    suffix_preset: str,
    rune_preset: str,
    *,
    slot: str = "Weapon2",
    used_limited_augments: set[str] | frozenset[str] = frozenset(),
) -> v2.LiteralItem:
    """Build a PoE2DB-validated, `core.roll_policy`-compliant 2H Sword (rare or unique) for any verified base."""
    t = tier.strip().lower()
    char_lv = mech.TIER_LEVELS[t.capitalize()]
    if base_name == "Echo of Kalandra":
        return make_echo_of_kalandra(t, slot=slot)
    if base_name == "Agnar":
        it = v3it.make_agnar(t, char_lv, slot=slot)
        deduped = _dedupe_weapon_augments(list(it.augments or ()), t, used_limited_augments)
        if deduped != list(it.augments or ()):
            it = v3it.make_agnar(t, char_lv, slot=slot, augments=deduped)
        return it
    if base_name == "Sable Edge":
        return make_sable_edge(t, slot=slot, used_limited=used_limited_augments)
    if base_name == "Oro's Sacrifice":
        it = v3it.make_oros_sacrifice(t, slot=slot)
        deduped = _dedupe_weapon_augments(list(it.augments or ()), t, used_limited_augments)
        if deduped != list(it.augments or ()):
            it = v3it.make_oros_sacrifice(t, slot=slot, augments=deduped)
        return it
    if suffix_preset.startswith("craft_"):
        craft = physical_sword_crafts(t)[suffix_preset]
        prefixes, s_melee, s_pair = craft[:3], craft[3], craft[4:]
    elif t == "early":
        # Early: 0 T1, <=1 T2 (Tyrannical T2 or Tempered T2 -> use Cruel T3 + Razor-sharp T3 + Conqueror's T3 + of Battle T2!)
        prefixes = [("Cruel", (142.0,)), ("Razor-sharp", (24.0, 40.0)), ("Conqueror's", (58.0, 132.0))]
        s_melee = ("of Battle", ())  # T2 (+4 Melee Skills) -> consumes the 1 allowed T2!
        # Remaining suffixes MUST be T3+ in Early!
        # Two_Hand_Swords.json: Fame, Calamity and Fury are distinct T3
        # families. Match whole presets ("as" also occurs in "disaster").
        if suffix_preset == "fame_calamity":
            s_pair = [("of Fame", (21.0,)), ("of Calamity", (42.0,))]
        elif suffix_preset == "fame_fury":
            s_pair = [("of Fame", (21.0,)), ("of Fury", (18.0,))]
        elif suffix_preset == "calamity_fury":
            s_pair = [("of Calamity", (42.0,)), ("of Fury", (18.0,))]
        elif "infamy" in suffix_preset.split("_") or "as" in suffix_preset.split("_"):
            s_pair = [("of Mastery", (13.0,)), ("of Fury", (18.0,))]  # T6 AS + T3 CDB
        else:
            s_pair = [("of Disaster", (34.0,)), ("of Mastery", (13.0,))]  # T4 Crit + T6 AS
    elif t == "mid":
        # Mid: <=1 T1
        prefixes = [("Tyrannical", (160.0,)), ("Tempered", (33.0, 56.0)), ("Emperor's", (68.0, 158.0))]
        s_melee = ("of Battle", ())  # T2 (+4)
        s_map = {
            "berserk_ruin": [("of Berserking", (15.0,)), ("of Ruin", (51.0,))],
            "berserk_infamy": [("of Berserking", (15.0,)), ("of Infamy", (24.0,))],
            "berserk_ferocity": [("of Berserking", (15.0,)), ("of Ferocity", (21.0,))],
            "infamy_ruin": [("of Infamy", (24.0,)), ("of Ruin", (51.0,))],
            "infamy_ferocity": [("of Infamy", (24.0,)), ("of Ferocity", (21.0,))],
            "ruin_ferocity": [("of Ruin", (51.0,)), ("of Ferocity", (21.0,))],
        }
        s_pair = s_map.get(suffix_preset, s_map["berserk_ruin"])
    elif t == "late":
        # Late: <=1 T1 -> if berserk used, prefixes stay T2 (Tyrannical/Tempered/Emperor's); else Flaring T1!
        if suffix_preset.startswith("berserk"):
            prefixes = [("Tyrannical", (164.0,)), ("Tempered", (36.0, 60.0)), ("Emperor's", (71.0, 166.0))]
        else:
            prefixes = [("Tyrannical", (164.0,)), ("Flaring", (42.0, 72.0)), ("Emperor's", (71.0, 166.0))]
        s_melee = ("of Battle", ())  # T2 (+4)
        s_map = {
            "berserk_ruin": [("of Berserking", (15.0,)), ("of Ruin", (53.0,))],
            "berserk_infamy": [("of Berserking", (15.0,)), ("of Infamy", (24.0,))],
            "berserk_ferocity": [("of Berserking", (15.0,)), ("of Ferocity", (22.0,))],
            "infamy_ruin": [("of Infamy", (24.0,)), ("of Ruin", (53.0,))],
            "infamy_ferocity": [("of Infamy", (24.0,)), ("of Ferocity", (22.0,))],
            "ruin_ferocity": [("of Ruin", (53.0,)), ("of Ferocity", (22.0,))],
        }
        s_pair = s_map.get(suffix_preset, s_map["berserk_ruin"])
    else:
        # Of War uses one of the two T1 rolls. With speed + crit the other
        # buys more local physical damage as Flaring than as Merciless.
        if suffix_preset.startswith("berserk"):
            prefixes = [("Tyrannical", (166.0,)), ("Tempered", (39.0, 65.0)), ("Emperor's", (73.0, 170.0))]
        elif suffix_preset == "infamy_ruin":
            # Two_Hand_Swords.json: Flaring ilvl 75 adds (34–51) to (58–86).
            prefixes = [("Tyrannical", (166.0,)), ("Flaring", (47.0, 79.0)), ("Emperor's", (73.0, 170.0))]
        else:
            prefixes = [("Merciless", (175.0,)), ("Tempered", (39.0, 65.0)), ("Emperor's", (73.0, 170.0))]
        s_melee = ("of War", ())  # T1 (+5)
        s_map = {
            "berserk_ruin": [("of Berserking", (16.0,)), ("of Ruin", (54.0,))],
            "berserk_infamy": [("of Berserking", (16.0,)), ("of Infamy", (25.0,))],
            "berserk_ferocity": [("of Berserking", (16.0,)), ("of Ferocity", (22.0,))],
            "infamy_ruin": [("of Infamy", (25.0,)), ("of Ruin", (54.0,))],
            "infamy_ferocity": [("of Infamy", (25.0,)), ("of Ferocity", (22.0,))],
            "ruin_ferocity": [("of Ruin", (54.0,)), ("of Ferocity", (22.0,))],
        }
        s_pair = s_map.get(suffix_preset, s_map["ruin_ferocity"])

    iron = "Greater Iron Rune (Weapon)" if t in ("early", "mid") else "Perfect Iron Rune (Weapon)"
    if rune_preset == "saqawal_iron" and t != "early":
        augs = ["Saqawal's Rune of the Sky", iron]
    elif rune_preset == "fenumus_iron" and t != "early":
        augs = ["Fenumus' Rune of Agony", iron]
    elif rune_preset == "jiquani_iron" and t in ("late", "chase"):
        augs = ["Jiquani's Soul Core of Severing", iron]
    else:
        augs = [iron, iron]

    tag_name = {
        "early": f"Forged {base_name}",
        "mid": f"Tempered {base_name}",
        "late": f"Sovereign {base_name}",
        "chase": f"Cataclysm {base_name}",
    }[t]
    augs = _dedupe_weapon_augments(augs, t, used_limited_augments)
    return v2.build_rare(
        slot,
        tag_name if slot == "Weapon2" else f"{tag_name} (Offhand)",
        base_name,
        "Two_Hand_Swords",
        [*prefixes, s_melee, *s_pair],
        augments=augs,
        quality=20,
        tier=t,
    )


def build_maa_architecture_items(
    tier: str,
    spec: MaaGearSpec,
    *,
    anoint_name: str = "",
) -> list[v2.LiteralItem]:
    """Assemble a complete, roll-policy-compliant, resistance- & sustain-adapted MAA gear loadout for `spec`."""
    t = tier.strip().lower()
    use_cloak = spec.body_mode == "cloak_of_flame"
    items = list(build_maa_tier_items(t, use_cloak=use_cloak, use_soul_tether=(spec.belt_mode == "soul_tether")))
    by_slot = {it.slot: it for it in items if not it.slot.startswith("Jewel")}

    # 1. Weapon2 (2H Sword base, suffixes, runes) & optional Offhand2 (Giant's Blood Dual 2H / 2H + Shield)
    by_slot["Weapon2"] = make_2h_sword_for_spec(t, spec.sword_base, spec.sword_suffixes, spec.weapon_runes)
    by_slot.pop("Offhand2", None)
    if spec.giants_blood and spec.offhand_mode and spec.offhand_mode != "none":
        mh_limited: set[str] = set()
        for ak in by_slot["Weapon2"].augments or ():
            aname = v2.AUGMENTS[ak].name if ak in v2.AUGMENTS else ak
            if ak in v2.LIMITED_1_AUGMENTS or aname in v2.LIMITED_1_AUGMENTS:
                mh_limited.add(ak)
                mh_limited.add(aname)
        om = spec.offhand_mode.strip().lower()
        if om == "redblade_banner":
            by_slot["Offhand2"] = make_redblade_banner(t, slot="Offhand2")
        elif om == "rare_shield":
            by_slot["Offhand2"] = make_rare_tower_shield(t, slot="Offhand2")
        else:
            oh_base = spec.offhand_sword_base.strip() if spec.offhand_sword_base else ""
            if not oh_base:
                if om == "agnar":
                    oh_base = "Agnar"
                elif om == "sable_edge":
                    oh_base = "Sable Edge"
                elif om == "oro":
                    oh_base = "Oro's Sacrifice"
                elif om == "rare_2h" or spec.sword_base == "Echo of Kalandra":
                    oh_base = "Greatsword"
                else:
                    oh_base = spec.sword_base
            if oh_base == "Echo of Kalandra":
                raise ValueError("Echo of Kalandra can only be wielded in the Main Hand (illegal in Offhand2)")
            by_slot["Offhand2"] = make_2h_sword_for_spec(
                t,
                oh_base,
                spec.sword_suffixes,
                spec.weapon_runes,
                slot="Offhand2",
                used_limited_augments=mh_limited,
            )

    # 2. Helmet (Blood Price vs Rare Crit/Life/Res Greathelm)
    if spec.helm_mode == "blood_price":
        bp_rune = "Soul Core of Tacati" if t in ("early", "mid", "late") else "Perfect Body Rune"
        by_slot["Helm1"] = v2.make_blood_price(t, res_rune=bp_rune)
    else:
        h_base = "Fierce Greathelm" if t in ("early", "mid") else "Imperial Greathelm"
        h_rune = "Greater Body Rune" if t in ("early", "mid", "late") else "Perfect Body Rune"
        if t == "early":
            h_specs = [
                ("Virile", (132.0,)),
                ("Thickened", (76.0,)),
                ("of Disaster", (24.0,)),
                ("of the Polar Bear", (35.0,)),
                ("of Exile", (22.0,)),
            ]
        elif t in ("mid", "late"):
            h_specs = [
                ("Athlete's", (152.0,)),
                ("Girded", (88.0,)),
                ("of Ruin", (33.0,)),
                ("of the Ice", (40.0,)),
                ("of Exile", (23.0,)),
            ]
        else:
            h_specs = [
                ("Fecund", (172.0,)),
                ("Girded", (90.0,)),
                ("of Ruin", (34.0,)),
                # Helmets_str.json, ilvl 71, +36–40%. This frees the glove socket on cold-heavy kits.
                ("of the Lightning", (39.0,)) if spec.helm_mode == "rare_crit_lightning" else ("of the Ice", (40.0,)),
                ("of Exile", (23.0,)),
            ]
        by_slot["Helm1"] = v2.build_rare(
            "Helm1",
            "Warlord's Greathelm",
            h_base,
            "Helmets_str",
            h_specs,
            augments=[h_rune],
            quality=20,
            tier=t,
        )

    # 3. Body Armour (Cloak of Flame vs Rare Abyssal Cuirass)
    if spec.body_mode == "cloak_of_flame":
        by_slot["BodyArmour1"] = make_cloak_of_flame(t)
    else:
        if t == "early":
            b_specs = [
                ("Athlete's", (152.0,)),
                ("Thickened", (76.0,)),
                ("of the Volcano", (35.0,)),
                ("of the Polar Bear", (35.0,)),
                ("of Exile", (22.0,)),
            ]
            b_augs = ["Greater Body Rune", "Greater Body Rune"]
        elif t in ("mid", "late"):
            b_specs = [
                ("Rapturous", (212.0,)),
                ("Impenetrable", (104.0,)),
                ("Unmoving", (262.0,)),
                ("of Immortality", (31.0,)),
                ("of Magma", (40.0,)),
                ("of Exile", (23.0,)),
            ]
            b_augs = ["Soul Core of Ticaba", "Greater Body Rune"]
        else:
            b_specs = [
                ("Prime", (234.0,)),
                ("Impenetrable", (107.0,)),
                ("Unmoving", (270.0,)),
                ("of Immortality", (32.0,)),
                ("of Magma", (40.0,)),
                ("of Exile", (23.0,)),
            ]
            b_augs = ["Soul Core of Ticaba", "Perfect Body Rune"]
        by_slot["BodyArmour1"] = v2.build_rare(
            "BodyArmour1",
            "Citadel Cuirass",
            "Abyssal Cuirass",
            "Body_Armours_str",
            b_specs,
            augments=b_augs,
            quality=20,
            tier=t,
        )

    # 4. Amulet (Hinekora's Sight vs Rare +Melee/Spirit/Life/Crit vs Beacon of Azis)
    if spec.amulet_mode == "hinekora":
        by_slot["Amulet1"] = im.make_hinekoras_sight(tier=t, anoint_name=anoint_name)
    elif spec.amulet_mode == "beacon_of_azis":
        by_slot["Amulet1"] = make_beacon_of_azis_tier(t, anoint_name=anoint_name)
    elif spec.amulet_mode == "rare_melee_spirit":
        if t == "early":
            a_specs = [
                ("Rotund", (112.0,)),
                ("Viscountess'", (41.0,)),
                ("of Dueling", ()),
                ("of the Universe", (20.0,)),
                ("of Fury", (28.0,)),
            ]
        elif t in ("mid", "late"):
            # 1 T1 (of Battle +3 Melee) + T2 prefixes/suffixes (Virile +132 Life, Marchioness' +45 Spirit, Optimistic +6% Life, of Ferocity +33% CDB, of Variegation +14% All Res)
            a_specs = [
                ("Virile", (134.0,)),
                ("Marchioness'", (45.0,)),
                ("Optimistic", (6.0,)),
                ("of Battle", ()),
                ("of Ferocity", (33.0,)),
                ("of Variegation", (14.0,)),
            ]
        else:
            # Chase: 2 T1 (of Battle +3 Melee, Countess' +49 Spirit) + T2 rest
            a_specs = [
                ("Virile", (136.0,)),
                ("Countess'", (49.0,)),
                ("Optimistic", (6.0,)),
                ("of Battle", ()),
                ("of Ferocity", (34.0,)),
                ("of Ruin", (33.0,)),
            ]
        by_slot["Amulet1"] = v2.build_rare(
            "Amulet1",
            "Solar Sovereign Pendant",
            "Solar Amulet",
            "Amulets",
            a_specs,
            quality=0,
            anoint_name=anoint_name or None,
            tier=t,
        )
    else:  # rare_melee_crit
        if t == "early":
            a_specs = [
                ("Rotund", (112.0,)),
                ("of Dueling", ()),
                ("of the Universe", (20.0,)),
                ("of Variegation", (14.0,)),
            ]
        elif t in ("mid", "late"):
            a_specs = [
                ("Virile", (134.0,)),
                ("Optimistic", (6.0,)),
                ("of Battle", ()),
                ("of Ruin", (33.0,)),
                ("of Ferocity", (33.0,)),
            ]
        else:
            a_specs = [
                ("Athlete's", (152.0,)),
                ("Optimistic", (6.0,)),
                ("of Battle", ()),
                ("of Ruin", (34.0,)),
                ("of Ferocity", (34.0,)),
            ]
        by_slot["Amulet1"] = v2.build_rare(
            "Amulet1",
            "Warlord's Amulet",
            "Stellar Amulet" if t != "early" else "Amber Amulet",
            "Amulets",
            a_specs,
            quality=0,
            anoint_name=anoint_name or None,
            tier=t,
        )

    # 5. Belt (Rare Heavy vs Ryslatha's Coil vs Soul Tether vs Mageblood presets)
    if spec.belt_mode == "ryslatha":
        by_slot["Belt1"] = make_ryslathas_coil(t)
    elif spec.belt_mode == "soul_tether":
        by_slot["Belt1"] = make_soul_tether(t)
    elif spec.belt_mode.startswith("mageblood_") and t == "chase":
        by_slot["Belt1"] = make_mageblood_variant(spec.belt_mode)
    else:
        if t == "early":
            bl_specs = [
                ("Virile", (132.0,)),
                ("of the Volcano", (35.0,)),
                ("of the Leviathan", (29.0,)),
                ("of Expulsion", (19.0,)),
            ]
        elif t == "mid":
            bl_specs = [
                ("Athlete's", (152.0,)),
                ("of Tzteosh", (44.0,)),
                ("of the Ice", (40.0,)) if spec.ring2_mode == "bereks_grip" else ("of the Leviathan", (29.0,)),
                ("of Exile", (23.0,)),
            ]
        elif spec.belt_mode == "rare_heavy_armour_str":
            # T2 Belts.json prefixes/suffixes: Athlete's (Life) + Abating (ilvl70 +286 Armour) +
            # of Magma (+40% Fire Res) + of the Titan (ilvl74 +32 Str) + of Bameth (+25% Chaos Res).
            bl_specs = [
                ("Athlete's", (156.0,)),
                ("Abating", (286.0,)),
                ("of Magma", (40.0,)),
                ("of the Titan", (32.0,)),
                ("of Bameth", (25.0,)),
            ]
        else:
            bl_specs = [
                ("Athlete's", (156.0,)),
                ("of Magma", (40.0,)),
                ("of the Ice", (40.0,)) if spec.ring2_mode == "bereks_grip" else ("of the Titan", (32.0,)),
                ("of Bameth", (25.0,)),
            ]
        by_slot["Belt1"] = v2.build_rare("Belt1", "Titan's Clasp", "Heavy Belt", "Belts", bl_specs, quality=0, tier=t)

    # 6. Gloves rune & crit-vs-AS suffix
    if t in ("mid", "late", "chase"):
        glv = by_slot["Gloves1"]
        if spec.gloves_crit:
            glv = v2.make_gloves("late" if t in ("mid", "late") else "chase", crit_suffix=True)
        g_rune = spec.gloves_rune
        if g_rune == "auto":
            g_rune = "Greater Body Rune" if t in ("mid", "late") else "Idol of Sirrius"
        by_slot["Gloves1"] = v2.finalize_item(dataclasses.replace(glv, augments=[g_rune]))
    elif spec.gloves_rune not in ("auto", ""):
        by_slot["Gloves1"] = v2.finalize_item(dataclasses.replace(by_slot["Gloves1"], augments=[spec.gloves_rune]))

    # 6b. Boots base/affixes & rune (Armour vs Cinched Boots Evasion / Evasion+Deflection vs Atziri's Step)
    if spec.boots_mode == "atziris_step" and t in ("mid", "late", "chase"):
        by_slot["Boots1"] = make_atziris_step(t)
    elif spec.boots_mode in ("evasion", "evasion_deflect") and t in ("mid", "late", "chase"):
        b_rune = (
            ("Greater Body Rune" if t in ("mid", "late") else "Perfect Body Rune")
            if spec.boots_rune == "Perfect Body Rune"
            else ("Farrul's Rune of the Chase" if spec.boots_rune in ("auto", "") else spec.boots_rune)
        )
        if t == "chase":
            b_ev_affs = [
                ("Hellion's", ()),
                ("Virile", (138.0,)),
                ("Nightmare's", (90.0,)),
                (("of Diversion", (20.0,)) if spec.boots_mode == "evasion_deflect" else ("of the Lightning", (40.0,))),
                ("of Haast", (43.0,)),
                ("of Exile", (23.0,)),
            ]
        else:
            b_ev_affs = [
                ("Cheetah's", ()),
                ("Virile", (136.0,)),
                ("Nightmare's", (88.0,)),
                (
                    ("of Diversion", (19.0,))
                    if spec.boots_mode == "evasion_deflect"
                    else (("of Magma", (40.0,)) if spec.ring2_mode == "bereks_grip" else ("of the Lightning", (40.0,)))
                ),
                ("of Haast", (44.0,)),
                ("of Exile", (23.0,)),
            ]
        by_slot["Boots1"] = v2.build_rare(
            "Boots1",
            "Gale Striders",
            "Cinched Boots",
            "Boots_dex",
            b_ev_affs,
            augments=[b_rune],
            quality=20,
            tier=t,
        )
    elif spec.boots_rune not in ("auto", "") and "Boots1" in by_slot and by_slot["Boots1"].rarity == "Rare":
        by_slot["Boots1"] = v2.finalize_item(dataclasses.replace(by_slot["Boots1"], augments=[spec.boots_rune]))

    # 7. Adaptive Ring & Boot Resist / Sustain balancing so EVERY chassis gets adapted gear!
    # Check current raw Ele & Chaos Res and Leech; adapt Ring1/Ring2/Boots1/Helm rune cleanly if short.
    need_bm_chaos = spec.helm_mode == "blood_price"
    target_chaos = 86.0 if need_bm_chaos else (40.0 if t == "early" else 75.0)
    target_ele = 140.0 if spec.need_cm_ele_buffer else 120.0
    if spec.sustain_mode == "blood_magic" and t == "early":
        # Early Blood Price needs Life Leech on Ring1 instead of Mana Leech!
        by_slot["Ring1"] = v2.build_rare(
            "Ring1",
            "Starter Bloodband",
            "Amethyst Ring",
            "Rings",
            [
                ("Razor-sharp", (10.0, 17.0)),
                ("Robust", (92.0,)),
                ("of the Locust", (6.5,)),
                ("of the Polar Bear", (34.0,)),
                ("of Expulsion", (19.0,)),
            ],
            quality=0,
            tier="early",
        )
        by_slot["Ring2"] = v2.build_rare(
            "Ring2",
            "Starter Stormband",
            "Amethyst Ring",
            "Rings",
            [
                ("Razor-sharp", (9.0, 16.0)),
                ("Robust", (92.0,)),
                ("of Variegation", (14.0,)),
                ("of the Maelstrom", (35.0,)),
                ("of Expulsion", (19.0,)),
            ],
            quality=0,
            tier="early",
        )
    elif spec.sustain_mode == "mana" and t in ("mid", "late", "chase"):
        # Non-BM Rare Helmet Mana build in Mid/Late/Chase needs Mana + Mana Leech on Ring2 while keeping Life Leech on Ring1!
        by_slot["Ring2"] = v2.build_rare(
            "Ring2",
            "Azure Leech Band",
            "Prismatic Ring",
            "Rings",
            [
                ("Tempered", (14.0, 24.0)),
                ("Rotund", (116.0,)),
                ("Mazarine", (145.0,)),
                ("of the Parched", (5.6,)),
                ("of the Ice", (40.0,)),
                ("of Ephij", (43.0,)),
            ],
            quality=0,
            tier=t,
        )

    use_bereks_grip = spec.ring2_mode == "bereks_grip"
    if use_bereks_grip:
        by_slot["Ring2"] = make_bereks_grip(t)

    # Check resistances of current non-jewel gear (with +15% campaign Ele Res already subtracted via target_ele=120 -> 120-45=75!)
    def _res_totals() -> tuple[float, float, float, float]:
        g_agg = v2.aggregate_gear(list(by_slot.values()), giants_blood=spec.giants_blood, weapon_attr_red_pct=20.0)[
            "global"
        ]
        return (
            g_agg.get("fire_res", 0.0),
            g_agg.get("cold_res", 0.0),
            g_agg.get("light_res", 0.0),
            g_agg.get("chaos_res", 0.0),
        )

    rf, rc, rl, rch = _res_totals()
    # If missing Chaos Res or Ele Res (e.g., Ryslatha's Coil or Mageblood crit_speed dropped Belt Res!), adapt Rings/Boots!
    if rf < target_ele or rc < target_ele or rl < target_ele or rch < target_chaos:
        # Step A: If Blood Price is wearing Perfect Body Rune and Chaos Res < target, swap Helm rune to Soul Core of Tacati (+13% Chaos)
        if (
            spec.helm_mode == "blood_price"
            and rch < target_chaos
            and by_slot["Helm1"].augments != ["Soul Core of Tacati"]
        ):
            by_slot["Helm1"] = v2.make_blood_price(t, res_rune="Soul Core of Tacati")
            rf, rc, rl, rch = _res_totals()

        # Step B: Rebuild Ring1 (and Ring2 unless locked to Berek's Grip) adaptively to cover remaining Ele/Chaos shortfalls!
        if rf < target_ele or rc < target_ele or rl < target_ele or rch < target_chaos:
            # Compute deficits strictly from non-rebuilt slots (`base_other`) so ring bases & suffixes hit exact targets!
            r1_old, r2_old = by_slot["Ring1"], by_slot["Ring2"]
            rebuilt_ring_slots = ("Ring1",) if use_bereks_grip else ("Ring1", "Ring2")
            base_other = [it for sl, it in by_slot.items() if sl not in rebuilt_ring_slots]
            g_oth = v2.aggregate_gear(base_other, giants_blood=spec.giants_blood, weapon_attr_red_pct=20.0)["global"]
            need_ch_rings = max(0.0, target_chaos - g_oth.get("chaos_res", 0.0))
            if use_bereks_grip:
                max_1suf_ch = 19.0 if t == "early" else (23.0 if t == "mid" else 25.0)
                r1_base = "Amethyst Ring" if need_ch_rings > max_1suf_ch + 1e-6 else "Prismatic Ring"
                r2_base = ""
            else:
                max_2suf_ch = 38.0 if t == "early" else (46.0 if t == "mid" else 50.0)
                r1_base = "Amethyst Ring" if need_ch_rings > max_2suf_ch + 1e-6 else "Prismatic Ring"
                r2_base = "Amethyst Ring" if need_ch_rings > max_2suf_ch + 11.0 + 1e-6 else "Prismatic Ring"
            f_def = (
                target_ele
                - g_oth.get("fire_res", 0.0)
                - (10.0 if r1_base == "Prismatic Ring" else 0.0)
                - (10.0 if r2_base == "Prismatic Ring" else 0.0)
            )
            c_def = (
                target_ele
                - g_oth.get("cold_res", 0.0)
                - (10.0 if r1_base == "Prismatic Ring" else 0.0)
                - (10.0 if r2_base == "Prismatic Ring" else 0.0)
            )
            l_def = (
                target_ele
                - g_oth.get("light_res", 0.0)
                - (10.0 if r1_base == "Prismatic Ring" else 0.0)
                - (10.0 if r2_base == "Prismatic Ring" else 0.0)
            )
            ch_def = (
                target_chaos
                - g_oth.get("chaos_res", 0.0)
                - (11.0 if r1_base == "Amethyst Ring" else 0.0)
                - (11.0 if r2_base == "Amethyst Ring" else 0.0)
            )

            r_phys = (
                ("Razor-sharp", (10.0, 17.0))
                if t == "early"
                else (("Tempered", (15.0, 25.0)) if t == "chase" else ("Tempered", (14.0, 24.0)))
            )
            r_life = (
                ("Robust", (92.0,))
                if t == "early"
                else (("Rotund", (118.0,)) if t == "chase" else ("Rotund", (116.0,)))
            )
            r1_p = [r_phys, r_life]
            r2_p = [r_phys, r_life]
            if spec.sustain_mode == "mana":
                r1_p.append(("Mazarine", (140.0,)))
                r2_p.append(("Mazarine", (140.0,)))

            # Mandatory leech suffixes
            r1_s: list[tuple[str, tuple[float, ...]]] = []
            r2_s: list[tuple[str, tuple[float, ...]]] = []
            if spec.sustain_mode in ("blood_magic", "passive_bm"):
                # Blood Magic in Mid/Late/Chase (+4..+6 Melee gems) spends ~280-340 Life/s and needs
                # dual-source Phys Life Leech (Gloves + Ring1, ~15% total) unless the sword base
                # already carries implicit Phys Life Leech (Hungering Longsword) or other gear >= 13%.
                leech_floor = 5.0 if t == "early" else 13.0
                if spec.sword_base != "Hungering Longsword" and g_oth.get("phys_life_leech", 0.0) < leech_floor:
                    r1_s.append(("of the Locust", (6.9,)) if t != "chase" else ("of the Remora", (7.8,)))
            else:
                if use_bereks_grip:
                    r1_s.append(("of the Parched", (5.6,)))
                else:
                    r2_s.append(("of the Parched", (5.6,)))
                if spec.sword_base != "Hungering Longsword" and g_oth.get("phys_life_leech", 0.0) < 5.0:
                    r1_s.append(("of the Locust", (6.5,)))

            # Greedily fill remaining ring suffixes (up to 3 each) with Chaos / All-Res / Single-Res to hit targets cleanly!
            def _pick_res_suf(
                used_fams: set[str], allow_t1: bool
            ) -> tuple[str, tuple[float, ...], float, float, float, float]:
                nonlocal f_def, c_def, l_def, ch_def
                if ch_def > 1e-6 and "chaos" not in used_fams:
                    used_fams.add("chaos")
                    if t == "early":
                        return "of Expulsion", (19.0,), 0.0, 0.0, 0.0, 19.0
                    if allow_t1 and t in ("late", "chase"):
                        return "of Bameth", (25.0,), 0.0, 0.0, 0.0, 25.0
                    return "of Exile", (23.0,), 0.0, 0.0, 0.0, 23.0
                # If all 3 ele short, All-Res suffix gives 33-42 total res!
                n_ele_short = sum(1 for x in (f_def, c_def, l_def) if x > 1e-6)
                if n_ele_short >= 2 and "all" not in used_fams:
                    used_fams.add("all")
                    if t == "early":
                        return "of the Kaleidoscope", (11.0,), 11.0, 11.0, 11.0, 0.0
                    return "of Variegation", (14.0,), 14.0, 14.0, 14.0, 0.0
                # Otherwise pick largest single-ele deficit
                cands = [(f_def, "fire"), (c_def, "cold"), (l_def, "light")]
                cands.sort(reverse=True)
                for val, ek in cands:
                    if val > 1e-6 and ek not in used_fams:
                        used_fams.add(ek)
                        if ek == "fire":
                            return (
                                ("of the Volcano", (35.0,), 35.0, 0.0, 0.0, 0.0)
                                if t == "early"
                                else ("of Magma", (40.0,), 40.0, 0.0, 0.0, 0.0)
                            )
                        if ek == "cold":
                            return (
                                ("of the Polar Bear", (35.0,), 0.0, 35.0, 0.0, 0.0)
                                if t == "early"
                                else ("of the Ice", (40.0,), 0.0, 40.0, 0.0, 0.0)
                            )
                        return (
                            ("of the Maelstrom", (35.0,), 0.0, 0.0, 35.0, 0.0)
                            if t == "early"
                            else ("of the Lightning", (40.0,), 0.0, 0.0, 40.0, 0.0)
                        )
                # Surplus suffix: All-Res or Str
                if "all" not in used_fams:
                    used_fams.add("all")
                    if t == "early":
                        return "of the Kaleidoscope", (11.0,), 11.0, 11.0, 11.0, 0.0
                    return "of Variegation", (14.0,), 14.0, 14.0, 14.0, 0.0
                if t == "early":
                    return "of the Goliath", (25.0,), 0.0, 0.0, 0.0, 0.0
                return "of the Leviathan", (29.0,), 0.0, 0.0, 0.0, 0.0

            used1: set[str] = set()
            used2: set[str] = set()
            t1_used1 = any(nm == "of the Remora" for nm, _ in r1_s)
            t1_used2 = False
            while len(r1_s) < 3 or ((not use_bereks_grip) and len(r2_s) < 3):
                if len(r1_s) < 3:
                    nm, vl, df, dc, dl, dch = _pick_res_suf(used1, allow_t1=(not t1_used1))
                    if nm == "of Bameth":
                        t1_used1 = True
                    r1_s.append((nm, vl))
                    f_def -= df
                    c_def -= dc
                    l_def -= dl
                    ch_def -= dch
                if (not use_bereks_grip) and len(r2_s) < 3:
                    nm, vl, df, dc, dl, dch = _pick_res_suf(used2, allow_t1=(not t1_used2))
                    if nm == "of Bameth":
                        t1_used2 = True
                    r2_s.append((nm, vl))
                    f_def -= df
                    c_def -= dc
                    l_def -= dl
                    ch_def -= dch

            try:
                by_slot["Ring1"] = v2.build_rare(
                    "Ring1", "Bloodband", r1_base, "Rings", [*r1_p, *r1_s], quality=0, tier=t
                )
                if not use_bereks_grip:
                    by_slot["Ring2"] = v2.build_rare(
                        "Ring2", "Stormforge Band", r2_base, "Rings", [*r2_p, *r2_s], quality=0, tier=t
                    )
            except ValueError:
                by_slot["Ring1"], by_slot["Ring2"] = r1_old, r2_old

        # Step C: If still short on any Ele Res (e.g., Ryslatha's Coil or Chase crit_speed Mageblood dropped Belt Res!),
        # swap individual armour runes — only protecting Boots1 when Farrul's Rune of the Chase was explicitly requested.
        rf, rc, rl, rch = _res_totals()
        step_c_slots = (
            ("Gloves1", "BodyArmour1", "Helm1", "Boots1")
            if spec.boots_rune == "Farrul's Rune of the Chase"
            else ("Gloves1", "Boots1", "BodyArmour1", "Helm1")
        )
        for slot_k in step_c_slots:
            cur_it = by_slot[slot_k]
            if not cur_it.augments:
                continue
            for aug_idx in range(len(cur_it.augments)):
                if rf >= target_ele and rc >= target_ele and rl >= target_ele and rch >= target_chaos:
                    break
                cur_it = by_slot[slot_k]
                rune_pick = None
                if rch < target_chaos:
                    rune_pick = "Soul Core of Tacati"
                elif rf < target_ele and rf <= rc and rf <= rl:
                    rune_pick = "Perfect Desert Rune"
                elif rc < target_ele and rc <= rl:
                    rune_pick = "Perfect Glacial Rune"
                elif rl < target_ele:
                    rune_pick = "Perfect Storm Rune"
                if rune_pick and rune_pick in v2.AUGMENTS and cur_it.augments[aug_idx] != rune_pick:
                    new_augs = list(cur_it.augments)
                    new_augs[aug_idx] = rune_pick
                    cand_it = v2.finalize_item(dataclasses.replace(cur_it, augments=new_augs))
                    old_it = by_slot[slot_k]
                    by_slot[slot_k] = cand_it
                    nf, nc, nl, nch = _res_totals()
                    if (nch < target_chaos and rch >= target_chaos) or (min(nf, nc, nl) < min(rf, rc, rl)):
                        by_slot[slot_k] = old_it
                    else:
                        rf, rc, rl, rch = nf, nc, nl, nch

    # Keep stable canonical slot ordering
    ordered_slots = [
        "Weapon2",
        "Offhand2",
        "Helm1",
        "BodyArmour1",
        "Gloves1",
        "Boots1",
        "Amulet1",
        "Ring1",
        "Ring2",
        "Belt1",
    ]
    return [by_slot[sl] for sl in ordered_slots if sl in by_slot]
