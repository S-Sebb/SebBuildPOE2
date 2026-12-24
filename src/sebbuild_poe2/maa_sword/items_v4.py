"""Thin Master at Arms tier-item assembly & support configs wired directly to `core.item_model`, `core.mechanics` & `core.roll_policy`."""

from __future__ import annotations

import dataclasses
from functools import lru_cache
from itertools import combinations

from sebbuild_poe2.core import gear_attributes as GA
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.maa_sword import early_mid_items as bmaa
from sebbuild_poe2.maa_sword import items as v3it
from sebbuild_poe2.maa_sword import items_base as v2

OUT_JSON = _P.RESULTS_DIR / "maa_study.json"

# Register Priority-1 PoE2 1.0 `Unset Ring` (`Data/Bases/ring.lua:94-100`: Req Lv 44, +1 Skill Slot, 0% implicit res)
v2.BASES.setdefault(
    "Unset Ring",
    v2.BaseItemDef(
        base_name="Unset Ring",
        item_class="Rings",
        req_lv=44,
        req_str=0,
        req_dex=0,
        req_int=0,
        base_armour=0.0,
        base_evasion=0.0,
        base_es=0.0,
        base_block=0.0,
        base_ms_pen=0.0,
        phys_min=0.0,
        phys_max=0.0,
        base_crit=0.0,
        base_aps=0.0,
        implicit_lines=("Grants 1 additional Skill Slot",),
        implicit_effects={},
    ),
)
# Register Priority-1 PoE2 1.0 attribute amulet bases (including `Lapis Amulet` +13 INT representative roll) via core.
GA.register_attribute_amulet_bases(v2.BASES, single_attr_roll=13, all_attr_roll=6, base_cls=v2.BaseItemDef)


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
    helm_rune: str = "auto"  # "auto" | "Quipolatl's Soul Core of Flow" | "Perfect Body Rune" | "Greater Body Rune" | "Soul Core of Tacati"
    body_mode: str = "cloak_of_flame"  # "cloak_of_flame" | "rare_armour" | "warlord_cuirass" | "edyrns_tusks" | "lightning_coil" | "temporalis"
    amulet_mode: str = "hinekora"  # "hinekora" | "rare_melee_spirit" | "rare_melee_spirit_attr" | "rare_melee_crit" | "beacon_of_azis" | "choir_of_the_storm" | "portent_blink" | "lament_hob" | "absent_coc"
    belt_mode: str = "rare_heavy"  # "rare_heavy" | "rare_heavy_armour_str" | "ryslatha" | "soul_tether" | "headhunter" | "meginords_girdle" | "bijouborne" | "zerphis_genesis" | "mageblood_*"
    sword_base: str = "Greatsword"  # "Greatsword" | "Flamberge" | "Holy Longsword" | "Balanced Longsword" | "Khanda" | "Hungering Longsword" | "Lithe Blade" | "Sable Edge" | "Oro's Sacrifice"
    ws1_sword_base: str = ""  # Optional WS1 clear 2H Sword swap (e.g. "Oro's Sacrifice" for Infernal Step WS1 + Rare Greatsword WS2 Worldcutter)
    sword_suffixes: str = "berserk_ruin"  # "berserk_ruin" | "berserk_infamy" | "berserk_ferocity" | "infamy_ruin" | "infamy_ferocity" | "ruin_ferocity"
    weapon_runes: str = "iron_iron"  # "iron_iron" | "saqawal_iron" | "fenumus_iron" | "jiquani_iron" | "ancient_iron"
    gloves_mode: str = "rare"  # "rare" | "atziris_acuity" | "masters_reach"
    gloves_rune: str = "auto"  # "auto" | "Perfect Body Rune" | "Greater Body Rune" | "Idol of Sirrius"
    gloves_crit: bool = False  # True -> Crit Damage Bonus suffix instead of Attack Speed on Gloves
    boots_mode: str = (
        "armour"  # "armour" | "evasion" | "evasion_deflect" | "atziris_step" | "trampletoe" | "birth_of_fury"
    )
    boots_rune: str = "auto"  # "auto" | "Farrul's Rune of the Chase" | "Perfect Body Rune" | "Legacy of Trampletoe"
    ring2_mode: str = "rare"  # "rare" | "bereks_grip" | "venopuncture" | "bereks_respite"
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
    use_cradle_of_blood: bool = False  # True -> equip Cradle of Blood Mana Flask on Blood Magic builds (Bloodwell buff)
    use_valakos_roar: bool = (
        False  # True -> equip Valako's Roar Unique Topaz Charm (Frenzy Charge on Lightning Hit taken)
    )
    use_ws3_greentusk: bool = (
        False  # True -> MAA Manifold Master (`50042`) Set III Dual Greentusk + Engage (3 Frenzy + Parried)
    )
    ws3_warband_sword_base: str = ""  # Dedicated Set III thrown sword for MAA Warband (`Forge`/`Conduit`/`Tempest`; e.g. "Greatsword", "Agnar", "Oro's Sacrifice")
    amulet_base: str = ""  # Optional rare amulet implicit override: "" | "Amber Amulet" | "Jade Amulet" | "Lapis Amulet" | "Stellar Amulet"
    gear_attr_suffix: str = ""  # Optional decoupled rare attribute suffix: "" | "<slot>:<str|dex|int|all>" (comma-separated, e.g. "ring1:dex" or "boots:str,ring1:int")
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
        gm = f":gm={self.gloves_mode}" if self.gloves_mode != "rare" else ""
        hr = f":hr={self.helm_rune}" if self.helm_rune != "auto" else ""
        r2 = f":r2={self.ring2_mode}" if self.ring2_mode != "rare" else ""
        ws1 = f":ws1={self.ws1_sword_base}" if self.ws1_sword_base else ""
        cb = ":cb=1" if self.use_cradle_of_blood else ""
        vr = ":vr=1" if self.use_valakos_roar else ""
        gt = ":ws3gt=1" if self.use_ws3_greentusk else ""
        wb3 = f":ws3wb={self.ws3_warband_sword_base}" if self.ws3_warband_sword_base else ""
        ab = f":ab={self.amulet_base}" if self.amulet_base else ""
        gas = f":gas={self.gear_attr_suffix}" if self.gear_attr_suffix else ""
        return (
            f"{self.helm_mode}{hr}|{self.body_mode}|{self.amulet_mode}{ab}|{self.belt_mode}|"
            f"{self.sword_base}{ws1}:{self.sword_suffixes}:{self.weapon_runes}|"
            f"g={self.gloves_rune}{gm}:gc={int(self.gloves_crit)}{bt}{br}{r2}{cb}{vr}{gt}{wb3}{gas}|s={self.sustain_mode}"
        )


def make_atziris_acuity(tier: str) -> v2.LiteralItem:
    """PoE2 1.0 `Atziri's Acuity` (`Atziris_Acuity.txt`: Lv9 Herald of the Royal Queen, 10% Phys Leech, Vaal Pact)."""
    t = tier.strip().lower()
    ar_pct = {"early": 175, "mid": 175, "late": 180, "chase": 190}[t]
    life = {"early": 125, "mid": 125, "late": 130, "chase": 140}[t]
    aug = "Greater Body Rune" if t in ("early", "mid", "late") else "Perfect Body Rune"
    return v2.build_unique(
        "Gloves1",
        "Atziri's Acuity",
        "Moulded Mitts",
        65,
        [
            "Grants Skill: Level 9 Herald of the Royal Queen",
            f"{ar_pct}% increased Armour",
            f"+{life} to maximum Life",
            "Leech 10% of Physical Attack Damage as Life",
            "10% of Physical damage dealt by your Hits causes Blood Loss",
            "Vaal Pact",
        ],
        augments=[aug],
        quality=20,
    )


def make_masters_reach(tier: str) -> v2.LiteralItem:
    """PoE2 1.0 `The Master's Reach` (`The_Masters_Reach.txt`: Reveal Weaknesses + Boss Soul Eater + Untether)."""
    t = tier.strip().lower()
    ar_es = {"early": 250, "mid": 250, "late": 260, "chase": 280}[t]
    life = {"early": 100, "mid": 100, "late": 105, "chase": 115}[t]
    iv = {"early": 20, "mid": 20, "late": 21, "chase": 23}[t]
    rec = {"early": 90, "mid": 90, "late": 92, "chase": 96}[t]
    aug = "Greater Body Rune" if t in ("early", "mid", "late") else "Perfect Body Rune"
    return v2.build_unique(
        "Gloves1",
        "The Master's Reach",
        "Tethering Bands",
        65,
        [
            "Grants Skill: Level 15 Untether",
            f"{ar_es}% increased Armour and Energy Shield",
            f"+{life} to maximum Life",
            f"+{iv} to Intelligence",
            "Reveal Weaknesses against Rare and Unique enemies",
            "Eat a Soul when you Hit an enemy with an Open Weakness",
            f"{rec}% of damage taken from enemies with an Open Weakness Recouped as Life",
        ],
        augments=[aug],
        quality=20,
    )


def make_trampletoe(tier: str, *, boots_rune: str = "auto") -> v2.LiteralItem:
    """PoE2 1.0 `Trampletoe` (`Trampletoe.txt` 1.0.0 rework: 20% MS, 30% Overkill 2m blast, +50% attr reqs)."""
    t = tier.strip().lower()
    ar_pct = {"early": 75, "mid": 75, "late": 80, "chase": 90}[t]
    aug = (
        ("Farrul's Rune of the Chase" if t in ("late", "chase") else "Greater Body Rune")
        if boots_rune in ("auto", "")
        else boots_rune
    )
    return v2.build_unique(
        "Boots1",
        "Trampletoe",
        "Trimmed Greaves",
        65,
        [
            "20% increased Movement Speed",
            f"{ar_pct}% increased Armour",
            "50% increased Attribute Requirements",
            "Deal 30% of Overkill damage to enemies within 2 metres of the enemy killed",
        ],
        augments=[aug],
        quality=20,
    )


def make_birth_of_fury_1_0(tier: str, *, boots_rune: str = "auto") -> v2.LiteralItem:
    """PoE2 1.0 `Birth of Fury` (`Birth_of_Fury.txt` 1.0.0 rework: Flamewalker trail, 20% MS, +25% AR to Fire)."""
    t = tier.strip().lower()
    ar = {"early": 50, "mid": 50, "late": 52, "chase": 56}[t]
    life = {"early": 50, "mid": 50, "late": 52, "chase": 56}[t]
    fres = {"early": 25, "mid": 25, "late": 26, "chase": 28}[t]
    aug = (
        ("Farrul's Rune of the Chase" if t in ("late", "chase") else "Greater Body Rune")
        if boots_rune in ("auto", "")
        else boots_rune
    )
    return v2.build_unique(
        "Boots1",
        "Birth of Fury",
        "Stone Greaves",
        65,
        [
            "Grants Skill: Level 9 Flamewalker",
            "20% increased Movement Speed",
            f"+{ar} to Armour",
            f"+{life} to maximum Life",
            f"+{fres}% to Fire Resistance",
            "+25% of Armour also applies to Fire Damage",
            "Flammability cannot be inflicted on you",
        ],
        augments=[aug],
        quality=20,
    )


def make_venopuncture(tier: str) -> v2.LiteralItem:
    """PoE2 1.0 `Venopuncture` (`Venopuncture.txt` 1.0.0 rework: Bleeding enemies killed with Hits Shatter)."""
    t = tier.strip().lower()
    pmin = 6 if t != "chase" else 7
    pmax = 11 if t != "chase" else 12
    str_v = {"early": 25, "mid": 25, "late": 26, "chase": 28}[t]
    bmag = {"early": 20, "mid": 20, "late": 21, "chase": 23}[t]
    return v2.build_unique(
        "Ring2",
        "Venopuncture",
        "Iron Ring",
        65,
        [
            f"Adds {pmin} to {pmax} Physical Damage to Attacks",
            f"+{str_v} to Strength",
            f"{bmag}% increased Magnitude of Bleeding you inflict",
            "Bleeding Enemies you Kill with Hits Shatter",
        ],
        quality=0,
        req_lv_override=36,
    )


def make_bereks_respite(tier: str) -> v2.LiteralItem:
    """PoE2 1.0 `Berek's Respite` (`Bereks_Respite.txt`: Wind skills count as on Ignited Ground)."""
    t = tier.strip().lower()
    sd = {"early": 15, "mid": 15, "late": 16, "chase": 18}[t]
    fl_res = {"early": 15, "mid": 15, "late": 16, "chase": 18}[t]
    cdb = {"early": 20, "mid": 20, "late": 21, "chase": 23}[t]
    return v2.build_unique(
        "Ring2",
        "Berek's Respite",
        "Two-Stone Ring",
        65,
        [
            f"+{sd} to Strength and Dexterity",
            f"+{fl_res}% to Fire and Lightning Resistances",
            f"{cdb}% increased Critical Damage Bonus while Shocked",
            "Wind Skills which can be boosted by Elemental Ground Surfaces count as being boosted by Ignited Ground",
        ],
        quality=0,
        implicit_override=("+14% to Fire and Lightning Resistances",),
        implicit_effects_override={"fire_res": 14.0, "light_res": 14.0},
        req_lv_override=42,
    )


def make_choir_of_the_storm(tier: str, *, anoint_name: str = "") -> v2.LiteralItem:
    """PoE2 1.0 `Choir of the Storm` (`Choir_of_the_Storm.txt`: auto Lightning Bolt on Crit + Crits Ignore Light Res)."""
    t = tier.strip().lower()
    dex = {"early": 12, "mid": 13, "late": 13, "chase": 14}[t]
    lres = {"early": 75, "mid": 75, "late": 80, "chase": 90}[t]
    return v2.build_unique(
        "Amulet1",
        "Choir of the Storm",
        "Jade Amulet",
        65,
        [
            "Grants Skill: Level 13 Lightning Bolt",
            f"+{dex} to Dexterity",
            f"+{lres}% to Lightning Resistance",
            "Critical Hits Ignore Enemy Monster Lightning Resistance",
            "Trigger Lightning Bolt Skill on Critical Hit",
        ],
        quality=0,
        anoint_name=anoint_name or None,
        req_lv_override=55,
    )


def make_edyrns_tusks(tier: str) -> v2.LiteralItem:
    """PoE2 1.0 `Edyrn's Tusks` (`Edyrns_Tusks.txt` 1.0.0 rework: Spirit Of The Boar + exploding Boars)."""
    t = tier.strip().lower()
    ar_pct = {"early": 140, "mid": 140, "late": 144, "chase": 152}[t]
    aug = "Greater Body Rune" if t in ("early", "mid", "late") else "Perfect Body Rune"
    return v2.build_unique(
        "BodyArmour1",
        "Edyrn's Tusks",
        "Iron Cuirass",
        65,
        [
            f"{ar_pct}% increased Armour",
            "Cannot be Heavy Stunned while Sprinting",
            "Possessed by Spirit Of The Boar",
            "18 to 28 Physical Thorns damage",
        ],
        augments=[aug, aug],
        quality=20,
    )


def make_lightning_coil(tier: str) -> v2.LiteralItem:
    """PoE2 1.0 `Lightning Coil` (`Lightning_Coil.txt`: Valako's Charge + 30-50% Phys from Hits taken as Lightning)."""
    t = tier.strip().lower()
    ar_ev = {"early": 100, "mid": 100, "late": 104, "chase": 112}[t]
    life = {"early": 90, "mid": 90, "late": 92, "chase": 96}[t]
    dex = {"early": 25, "mid": 25, "late": 26, "chase": 28}[t]
    lres = {"early": -35, "mid": -35, "late": -34, "chase": -32}[t]
    ptal = {"early": 40, "mid": 40, "late": 42, "chase": 46}[t]
    aug = "Greater Body Rune" if t in ("early", "mid", "late") else "Perfect Body Rune"
    return v2.build_unique(
        "BodyArmour1",
        "Lightning Coil",
        "Ancestral Mail",
        65,
        [
            "Grants Skill: Level 12 Valako's Charge",
            f"{ar_ev}% increased Armour and Evasion",
            f"+{life} to maximum Life",
            f"+{dex} to Dexterity",
            f"{lres}% to Lightning Resistance",
            f"{ptal}% of Physical damage from Hits taken as Lightning damage",
        ],
        augments=[aug, aug],
        quality=20,
    )


def make_bijouborne(tier: str) -> v2.LiteralItem:
    """PoE2 1.0 `Bijouborne` (`Belts.txt:489-533`: Lv11 Cast on Charm Use, +2 Charm Slots, reduced Charm Duration)."""
    t = tier.strip().lower()
    mana = {"early": 75, "mid": 75, "late": 80, "chase": 90}[t]
    dur_red = {"early": 30, "mid": 30, "late": 38, "chase": 46}[t]
    dex = {"early": 20, "mid": 20, "late": 21, "chase": 23}[t]
    chg_exp = {"early": 25, "mid": 25, "late": 26, "chase": 28}[t]
    return v2.build_unique(
        "Belt1",
        "Bijouborne",
        "Double Belt",
        65,
        [
            "Grants Skill: Level 11 Cast on Charm Use",
            f"+{mana} to maximum Mana",
            f"{dur_red}% reduced Charm Effect Duration",
            f"+{dex} to Dexterity",
            "Has +2 Charm Slots",
            f"{chg_exp}% increased Charm Charges gained",
        ],
        quality=0,
        req_lv_override=44,
    )


def make_zerphis_genesis(tier: str) -> v2.LiteralItem:
    """PoE2 1.0 `Zerphi's Genesis` (`Belts.txt:606-640`, `Zerphis_Genesis.txt`: 50% Life Flask <-> Charm Charges)."""
    t = tier.strip().lower()
    str_v = {"early": 20, "mid": 20, "late": 22, "chase": 26}[t]
    charms = 2 if t == "chase" else 1
    return v2.build_unique(
        "Belt1",
        "Zerphi's Genesis",
        "Heavy Belt",
        65,
        [
            f"Has {charms} Charm Slot" + ("s" if charms > 1 else ""),
            "50% of Charges consumed by used Charms are granted to your Life Flasks",
            "50% of Charges consumed by used Life Flasks are granted to your Charms",
            "35% increased Corrupted Charms effect duration",
            f"+{str_v} to Strength",
            "Skills from Corrupted Gems have 20% increased Cost Efficiency during any Flask Effect",
            "Corrupted Blood cannot be inflicted on you",
        ],
        quality=0,
        req_lv_override=56,
    )


def make_valakos_roar_pob_text(tier: str, *, ilvl: int = 80) -> str:
    """PoE2 1.0 `Valako's Roar` Unique Topaz Charm (`poe2db.tw/us/Valakos_Roar`: Grants a Frenzy Charge on use).

    Exported at 0% quality (`4.0s` base duration per `Data/Bases/flask.lua:96-103`) because Charm Quality
    lengthens duration (`4.8s` at 20Q), slowing Frenzy Charge re-triggers and mismatching `engine.py`'s `4.0s`.
    """
    t = tier.strip().lower()
    chg_inc = {"early": 35, "mid": 35, "late": 36, "chase": 38}.get(t, 35)
    return (
        f"Rarity: UNIQUE\nValako's Roar\nTopaz Charm\nQuality: 0\nItem Level: {max(5, int(ilvl))}\n"
        "Implicits: 1\nUsed when you take Lightning damage from a Hit\n"
        f"{chg_inc}% increased Charges gained\n"
        "Grants a Frenzy Charge on use"
    )


def make_meginords_girdle(tier: str) -> v2.LiteralItem:
    """PoE2 1.0 `Meginord's Girdle` (`Meginords_Girdle.txt` 1.0.0 rework: +10 Glory/s during Life Flasks + Rage)."""
    t = tier.strip().lower()
    str_v = {"early": 45, "mid": 45, "late": 46, "chase": 48}[t]
    cres = {"early": 38, "mid": 38, "late": 39, "chase": 42}[t]
    rage = {"early": 18, "mid": 18, "late": 20, "chase": 24}[t]
    return v2.build_unique(
        "Belt1",
        "Meginord's Girdle",
        "Rawhide Belt",
        65,
        [
            f"+{str_v} to Strength",
            f"+{cres}% to Cold Resistance",
            "50% increased Flask Charges used",
            "100% increased Flask Charges gained",
            "Gain 10 Glory per second during Life Flasks",
            f"Gain {rage} Rage when a Life Flask Ends if you have at least 200 Strength",
        ],
        quality=0,
        req_lv_override=40,
    )


def make_headhunter(tier: str = "chase") -> v2.LiteralItem:
    """PoE2 1.0 `Headhunter` (`Headhunter.txt` 1.0.0: +40-60 Life, +10-20 Str/Dex, steal Rare mods 60s)."""
    t = tier.strip().lower()
    life = 56 if t == "chase" else 52
    sd = 18 if t == "chase" else 16
    return v2.build_unique(
        "Belt1",
        "Headhunter",
        "Heavy Belt",
        82,
        [
            f"+{life} to maximum Life",
            f"+{sd} to Strength",
            f"+{sd} to Dexterity",
            "When you kill a Rare monster, you gain its Modifiers for 60 seconds",
        ],
        quality=0,
        req_lv_override=50,
    )


def make_temporalis(tier: str = "chase") -> v2.LiteralItem:
    """PoE2 1.0 `Temporalis` (`Temporalis.txt`: -2..-1s Cooldown pooled-roll midpoint -1.5s, 100ms floor)."""
    t = tier.strip().lower()
    es = 135 if t == "chase" else 125
    ares = 17 if t == "chase" else 15
    rec = 22 if t == "chase" else 18
    aug = "Perfect Body Rune" if t == "chase" else "Greater Body Rune"
    return v2.build_unique(
        "BodyArmour1",
        "Temporalis",
        "Silk Robe",
        82,
        [
            f"+{es} to maximum Energy Shield",
            f"+{ares}% to all Elemental Resistances",
            f"{rec}% of Damage taken Recouped as Life",
            f"{rec}% of Damage taken Recouped as Mana",
            "Skills have -1.5 seconds to Cooldown",
        ],
        augments=[aug, aug],
        quality=20,
        req_lv_override=64,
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


def make_the_taming(tier: str) -> v2.LiteralItem:
    """PoE2 1.0 `The Taming` (`Prismatic Ring`, `ModItemExclusive.lua:2930,2934`, `poe2db.tw/us/The_Taming`)."""
    t = tier.strip().lower()
    imp_all = {"early": 8, "mid": 8, "late": 9, "chase": 9}[t]
    exp_all = {"early": 13, "mid": 14, "late": 16, "chase": 18}[t]
    dmg_ail = {"early": 13, "mid": 14, "late": 16, "chase": 18}[t]
    gnd_ch = {"early": 32, "mid": 36, "late": 40, "chase": 45}[t]
    errs = rp.validate_unique_rolls(
        "The Taming",
        (
            rp.UniqueRoll("implicit_all_ele_res", float(imp_all), 7.0, 10.0),
            rp.UniqueRoll("all_ele_res", float(exp_all), 10.0, 20.0),
            rp.UniqueRoll("inc_dmg_per_ele_ailment", float(dmg_ail), 10.0, 20.0),
            rp.UniqueRoll("wind_ele_ground_chance", float(gnd_ch), 25.0, 50.0),
        ),
        t,
    )
    if errs:
        raise ValueError("; ".join(errs))
    return v2.build_unique(
        "Ring2",
        "The Taming",
        "Prismatic Ring",
        75,
        [
            f"+{exp_all}% to all Elemental Resistances",
            f"{dmg_ail}% increased Damage for each type of Elemental Ailment on Enemy",
            "Wind Skills which can be boosted by Elemental Ground Surfaces have:",
            f"{gnd_ch}% chance to count as being boosted by Ignited Ground",
            f"{gnd_ch}% chance to count as being boosted by Shocked Ground",
            f"{gnd_ch}% chance to count as being boosted by Chilled Ground",
        ],
        quality=0,
        implicit_override=[f"+{imp_all}% to all Elemental Resistances"],
        implicit_effects_override={"fire_res": float(imp_all), "cold_res": float(imp_all), "light_res": float(imp_all)},
    )


def make_the_coming_calamity(tier: str) -> v2.LiteralItem:
    """PoE2 1.0 `The Coming Calamity` (`Heroic Armour`, `poe2db.tw/us/The_Coming_Calamity`: Lv61, 62 Str/Dex, Lv14 Heralds with normal Spirit reservation + 0% Enemy Ele Res in Presence)."""
    t = tier.strip().lower()
    her_lv = 14
    ban_mag = {"early": 15, "mid": 16, "late": 17, "chase": 18}[t]
    all_res = {"early": 33, "mid": 35, "late": 36, "chase": 38}[t]
    her_dmg = {"early": 65, "mid": 75, "late": 82, "chase": 90}[t]
    errs = rp.validate_unique_rolls(
        "The Coming Calamity",
        (
            rp.UniqueRoll("banner_aura_mag", float(ban_mag), 12.0, 20.0),
            rp.UniqueRoll("all_ele_res", float(all_res), 30.0, 40.0),
            rp.UniqueRoll("herald_dmg", float(her_dmg), 50.0, 100.0),
        ),
        t,
    )
    if errs:
        raise ValueError("; ".join(errs))
    aug = "Greater Body Rune" if t in ("early", "mid") else "Perfect Body Rune"
    return v2.build_unique(
        "BodyArmour1",
        "The Coming Calamity",
        "Heroic Armour",
        61,
        [
            f"Grants Skill: Level {her_lv} Herald of Ash",
            f"Grants Skill: Level {her_lv} Herald of Ice",
            f"Grants Skill: Level {her_lv} Herald of Thunder",
            f"+{all_res}% to all Elemental Resistances",
            f"Herald Skills deal {her_dmg}% increased Damage",
            "Enemies in your Presence have no Elemental Resistances",
        ],
        augments=[aug, aug],
        quality=20,
        implicit_override=[f"Banner Skills have {ban_mag}% increased Aura Magnitudes"],
        implicit_effects_override={"inc_banner_aura_mag": float(ban_mag)},
    )


def make_constricting_command(tier: str, *, helm_rune: str = "auto") -> v2.LiteralItem:
    """PoE2 1.0 `Constricting Command` (`Viper Cap`, `Constricting_Command.txt`, `ModItemExclusive.lua:UniqueLessEnemiesToBeSurrounded1`)."""
    t = tier.strip().lower()
    life = {"early": 96, "mid": 100, "late": 106, "chase": 112}[t]
    all_attr = {"early": 12, "mid": 12, "late": 13, "chase": 14}[t]
    regen = {"early": 9, "mid": 10, "late": 10, "chase": 11}[t]
    fewer = {"early": 3, "mid": 3, "late": 3, "chase": 3}[t]
    errs = rp.validate_unique_rolls(
        "Constricting Command",
        (
            rp.UniqueRoll("max_life", float(life), 80.0, 120.0),
            rp.UniqueRoll("all_attr", float(all_attr), 10.0, 15.0),
            rp.UniqueRoll("life_regen", float(regen), 8.0, 12.0),
            rp.UniqueRoll("fewer_surrounded", float(fewer), 2.0, 4.0),
        ),
        t,
    )
    if errs:
        raise ValueError("; ".join(errs))
    aug = (
        ("Greater Body Rune" if t in ("early", "mid", "late") else "Perfect Body Rune")
        if helm_rune in ("auto", "")
        else helm_rune
    )
    return v2.build_unique(
        "Helm1",
        "Constricting Command",
        "Viper Cap",
        75,
        [
            f"+{life} to maximum Life",
            f"+{all_attr} to all Attributes",
            f"{regen} Life Regeneration per second",
            f"Require {fewer} fewer enemies to be Surrounded",
        ],
        augments=[aug],
        quality=20,
    )


def make_wake_of_destruction(tier: str, *, boots_rune: str = "auto") -> v2.LiteralItem:
    """PoE2 1.0 `Wake of Destruction` (`Secured Leggings`, `ModItemExclusive.lua:1896`, `poe2db.tw/us/Wake_of_Destruction`)."""
    t = tier.strip().lower()
    inc_ar_es = {"early": 40, "mid": 44, "late": 48, "chase": 54}[t]
    l_max = {"early": 36, "mid": 40, "late": 42, "chase": 46}[t]
    errs = rp.validate_unique_rolls(
        "Wake of Destruction",
        (
            rp.UniqueRoll("inc_ar_es", float(inc_ar_es), 30.0, 60.0),
            rp.UniqueRoll("add_light_max", float(l_max), 30.0, 50.0),
        ),
        t,
    )
    if errs:
        raise ValueError("; ".join(errs))
    aug = (
        ("Greater Body Rune" if t in ("early", "mid", "late") else "Perfect Body Rune")
        if boots_rune in ("auto", "")
        else boots_rune
    )
    return v2.build_unique(
        "Boots1",
        "Wake of Destruction",
        "Secured Leggings",
        75,
        [
            "10% increased Movement Speed",
            f"{inc_ar_es}% increased Armour and Energy Shield",
            f"Adds 1 to {l_max} Lightning damage to Attacks",
            "Drop Shocked Ground while moving, lasting 8 seconds",
        ],
        augments=[aug],
        quality=20,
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
    """PoE2 1.0.0c `Redblade Banner` (`Heraldric Tower Shield`; live `poe2db.tw/us/Redblade_Banner`: 20-30% block, 80-120% AR)."""
    t = tier.strip().lower()
    blk_pct = {"early": 23, "mid": 24, "late": 25, "chase": 27}[t]
    ar_pct = {"early": 95, "mid": 100, "late": 105, "chase": 110}[t]
    str_val = {"early": 23, "mid": 24, "late": 25, "chase": 27}[t]
    stun_val = {"early": 120, "mid": 125, "late": 130, "chase": 135}[t]
    errs = rp.validate_unique_rolls(
        "Redblade Banner",
        (
            rp.UniqueRoll("inc_block", float(blk_pct), 20.0, 30.0),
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
    if base_name in v2.UNOBTAINABLE_UNIQUES:
        raise ValueError(f"{base_name!r} is unobtainable (no market price and no verified drop source).")
    if base_name == "Agnar":
        it = v3it.make_agnar(t, char_lv, slot=slot)
        deduped = _dedupe_weapon_augments(list(it.augments or ()), t, used_limited_augments)
        if deduped != list(it.augments or ()):
            it = v3it.make_agnar(t, char_lv, slot=slot, augments=deduped)
        return it
    if base_name == "Sable Edge":
        return make_sable_edge(t, slot=slot, used_limited=used_limited_augments)
    if base_name == "Oro's Sacrifice":
        return v3it.make_oros_sacrifice(t, slot=slot, augments=[])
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
    elif rune_preset == "ancient_iron":
        augs = ["Ancient Rune of Blades", iron]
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

    # 1. Weapon2 (2H Sword base, suffixes, runes), optional Weapon1 WS1 clear swap (e.g. Oro's Sacrifice),
    # and optional Offhand2 (Giant's Blood Dual 2H / 2H + Shield)
    by_slot["Weapon2"] = make_2h_sword_for_spec(t, spec.sword_base, spec.sword_suffixes, spec.weapon_runes)
    by_slot.pop("Weapon1", None)
    _ws1_sw = str(spec.ws1_sword_base or "").strip()
    if _ws1_sw and _ws1_sw != spec.sword_base:
        by_slot["Weapon1"] = make_2h_sword_for_spec(t, _ws1_sw, spec.sword_suffixes, spec.weapon_runes, slot="Weapon1")
    by_slot.pop("Weapon3", None)
    _ws3_wb = str(spec.ws3_warband_sword_base or "").strip()
    if _ws3_wb and not spec.use_ws3_greentusk:
        # Dedicated Set III thrown sword for MAA Warband (`Tempest_of_the_Snowy_Peaks.txt:43`:
        # "Cannot Attack with thrown weapon until recalled"). Uses clean iron runes (no Limited-1 collision).
        _ws3_runes = "iron_iron"
        by_slot["Weapon3"] = make_2h_sword_for_spec(t, _ws3_wb, spec.sword_suffixes, _ws3_runes, slot="Weapon3")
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
                elif om == "rare_2h":
                    oh_base = "Greatsword"
                else:
                    oh_base = spec.sword_base
            if oh_base in v2.UNOBTAINABLE_UNIQUES:
                raise ValueError(f"{oh_base!r} is unobtainable (no market price and no verified drop source).")
            by_slot["Offhand2"] = make_2h_sword_for_spec(
                t,
                oh_base,
                spec.sword_suffixes,
                spec.weapon_runes,
                slot="Offhand2",
                used_limited_augments=mh_limited,
            )

    # 2. Helmet (Blood Price vs Constricting Command vs Rare Crit/Life/Res Greathelm)
    if spec.helm_mode == "constricting_command":
        by_slot["Helm1"] = make_constricting_command(t, helm_rune=spec.helm_rune)
    elif spec.helm_mode == "blood_price":
        bp_rune = (
            spec.helm_rune
            if spec.helm_rune not in ("auto", "")
            else ("Soul Core of Tacati" if t in ("early", "mid", "late") else "Perfect Body Rune")
        )
        if bp_rune == "Quipolatl's Soul Core of Flow":
            bp_base = v2.make_blood_price(t, res_rune="Perfect Body Rune")
            by_slot["Helm1"] = v2.finalize_item(dataclasses.replace(bp_base, augments=[bp_rune]))
        else:
            by_slot["Helm1"] = v2.make_blood_price(t, res_rune=bp_rune)
    else:
        h_base = "Fierce Greathelm" if t in ("early", "mid") else "Imperial Greathelm"
        h_rune = (
            spec.helm_rune
            if spec.helm_rune not in ("auto", "")
            else ("Greater Body Rune" if t in ("early", "mid", "late") else "Perfect Body Rune")
        )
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

    # 3. Body Armour (Cloak of Flame vs The Coming Calamity vs Rare Abyssal/Warlord Cuirass vs Edyrn's Tusks vs Lightning Coil vs Chase Temporalis)
    if spec.body_mode == "cloak_of_flame":
        by_slot["BodyArmour1"] = make_cloak_of_flame(t)
    elif spec.body_mode == "coming_calamity":
        by_slot["BodyArmour1"] = make_the_coming_calamity(t)
    elif spec.body_mode == "edyrns_tusks":
        by_slot["BodyArmour1"] = make_edyrns_tusks(t)
    elif spec.body_mode == "lightning_coil":
        by_slot["BodyArmour1"] = make_lightning_coil(t)
    elif spec.body_mode == "temporalis" and t == "chase":
        by_slot["BodyArmour1"] = make_temporalis(t)
    else:
        b_base = "Warlord Cuirass" if (spec.body_mode == "warlord_cuirass" and t == "chase") else "Abyssal Cuirass"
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
            "Warlord's Bulwark" if b_base == "Warlord Cuirass" else "Citadel Cuirass",
            b_base,
            "Body_Armours_str",
            b_specs,
            augments=b_augs,
            quality=20,
            tier=t,
        )

    # 4. Amulet (Hinekora vs Rare +Melee/Spirit[/AllAttr]/Crit vs Beacon vs Choir vs Chase Portent/Lament/Absent)
    if spec.amulet_mode == "hinekora":
        by_slot["Amulet1"] = im.make_hinekoras_sight(tier=t, anoint_name=anoint_name)
    elif spec.amulet_mode == "beacon_of_azis":
        by_slot["Amulet1"] = make_beacon_of_azis_tier(t, anoint_name=anoint_name)
    elif spec.amulet_mode == "choir_of_the_storm":
        by_slot["Amulet1"] = make_choir_of_the_storm(t, anoint_name=anoint_name)
    elif spec.amulet_mode == "portent_blink" and t == "chase":
        # Chase-only Portent Amulet (`Portent_Amulet.txt`): 0-Spirit Lv11 Blink, -1 Suffix allowed (max 3P/2S!).
        a_specs = [
            ("Virile", (136.0,)),
            ("Countess'", (49.0,)),
            ("Optimistic", (6.0,)),
            ("of Battle", ()),
            ("of the Universe", (20.0,)),
        ]
        by_slot["Amulet1"] = v2.build_rare(
            "Amulet1",
            "Portent Blink Pendant",
            "Portent Amulet",
            "Amulets",
            a_specs,
            quality=0,
            anoint_name=anoint_name or None,
            tier=t,
        )
    elif spec.amulet_mode == "lament_hob" and t == "chase":
        # Chase-only Lament Amulet (`Lament_Amulet.txt`): 0-Spirit Lv11 Herald of Blood, -1 Prefix allowed (max 2P/3S!).
        a_specs = [
            ("Virile", (136.0,)),
            ("Countess'", (49.0,)),
            ("of Battle", ()),
            ("of Ferocity", (34.0,)),
            ("of the Universe", (20.0,)),
        ]
        by_slot["Amulet1"] = v2.build_rare(
            "Amulet1",
            "Lament Herald Pendant",
            "Lament Amulet",
            "Amulets",
            a_specs,
            quality=0,
            anoint_name=anoint_name or None,
            tier=t,
        )
    elif spec.amulet_mode == "absent_coc" and t == "chase":
        # Chase-only Absent Amulet (`Absent_Amulet.txt`): 0-Spirit Lv14 Cast on Critical (+ Comet), -1P/-1S (max 2P/2S!).
        a_specs = [
            ("Virile", (136.0,)),
            ("Countess'", (49.0,)),
            ("of Battle", ()),
            ("of the Universe", (20.0,)),
        ]
        by_slot["Amulet1"] = v2.build_rare(
            "Amulet1",
            "Absent Critical Pendant",
            "Absent Amulet",
            "Amulets",
            a_specs,
            quality=0,
            anoint_name=anoint_name or None,
            tier=t,
        )
    elif spec.amulet_mode in ("rare_melee_spirit", "rare_melee_spirit_attr"):
        use_attr_suf = spec.amulet_mode == "rare_melee_spirit_attr"
        if t == "early":
            a_specs = [
                ("Rotund", (112.0,)),
                ("Viscountess'", (41.0,)),
                ("of Dueling", ()),
                ("of the Universe", (20.0,)),
                ("of Fury", (28.0,)),
            ]
        elif t in ("mid", "late"):
            a_specs = [
                ("Virile", (134.0,)),
                ("Marchioness'", (45.0,)),
                ("Optimistic", (6.0,)),
                ("of Battle", ()),
                ("of the Universe", (20.0,)) if use_attr_suf else ("of Ferocity", (33.0,)),
                ("of Variegation", (14.0,)),
            ]
        else:
            a_specs = [
                ("Virile", (136.0,)),
                ("Countess'", (49.0,)),
                ("Optimistic", (6.0,)),
                ("of Battle", ()),
                ("of Ferocity", (34.0,)),
                ("of the Universe", (20.0,)) if use_attr_suf else ("of Ruin", (33.0,)),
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
        _am_base_crit = GA.resolve_attribute_amulet_base(
            spec.amulet_base,
            default=("Stellar Amulet" if t != "early" else "Amber Amulet"),
        )
        by_slot["Amulet1"] = v2.build_rare(
            "Amulet1",
            "Warlord's Amulet",
            _am_base_crit,
            "Amulets",
            a_specs,
            quality=0,
            anoint_name=anoint_name or None,
            tier=t,
        )

    # 5. Belt (Rare Heavy vs Ryslatha's Coil vs Soul Tether vs Meginord's Girdle vs Chase Headhunter/Mageblood)
    if spec.belt_mode == "ryslatha":
        by_slot["Belt1"] = make_ryslathas_coil(t)
    elif spec.belt_mode == "soul_tether":
        by_slot["Belt1"] = make_soul_tether(t)
    elif spec.belt_mode == "meginords_girdle":
        by_slot["Belt1"] = make_meginords_girdle(t)
    elif spec.belt_mode == "bijouborne":
        by_slot["Belt1"] = make_bijouborne(t)
    elif spec.belt_mode == "zerphis_genesis":
        by_slot["Belt1"] = make_zerphis_genesis(t)
    elif spec.belt_mode == "headhunter" and t == "chase":
        by_slot["Belt1"] = make_headhunter(t)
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

    # 6. Gloves (Rare vs Atziri's Acuity vs The Master's Reach)
    if spec.gloves_mode == "atziris_acuity" and t in ("mid", "late", "chase"):
        by_slot["Gloves1"] = make_atziris_acuity(t)
    elif spec.gloves_mode == "masters_reach" and t in ("late", "chase"):
        by_slot["Gloves1"] = make_masters_reach(t)
    elif t in ("mid", "late", "chase"):
        glv = by_slot["Gloves1"]
        if spec.gloves_crit:
            glv = v2.make_gloves("late" if t in ("mid", "late") else "chase", crit_suffix=True)
        g_rune = spec.gloves_rune
        if g_rune == "auto":
            g_rune = "Greater Body Rune" if t in ("mid", "late") else "Idol of Sirrius"
        by_slot["Gloves1"] = v2.finalize_item(dataclasses.replace(glv, augments=[g_rune]))
    elif spec.gloves_rune not in ("auto", ""):
        by_slot["Gloves1"] = v2.finalize_item(dataclasses.replace(by_slot["Gloves1"], augments=[spec.gloves_rune]))

    # 6b. Boots (Armour vs Evasion/Deflect vs Atziri's Step vs Trampletoe vs Birth of Fury vs Wake of Destruction)
    if spec.boots_mode == "atziris_step" and t in ("mid", "late", "chase"):
        by_slot["Boots1"] = make_atziris_step(t)
    elif spec.boots_mode == "trampletoe" and t in ("mid", "late", "chase"):
        by_slot["Boots1"] = make_trampletoe(t, boots_rune=spec.boots_rune)
    elif spec.boots_mode == "birth_of_fury" and t in ("mid", "late", "chase"):
        by_slot["Boots1"] = make_birth_of_fury_1_0(t, boots_rune=spec.boots_rune)
    elif spec.boots_mode == "wake_of_destruction" and t in ("mid", "late", "chase"):
        by_slot["Boots1"] = make_wake_of_destruction(t, boots_rune=spec.boots_rune)
    elif spec.boots_mode in ("evasion", "evasion_deflect") and t in ("early", "mid", "late", "chase"):
        b_rune = (
            ("Greater Body Rune" if t in ("early", "mid", "late") else "Perfect Body Rune")
            if spec.boots_rune == "Perfect Body Rune"
            else (
                ("Greater Body Rune" if t == "early" else "Farrul's Rune of the Chase")
                if spec.boots_rune in ("auto", "")
                else spec.boots_rune
            )
        )
        if t == "early":
            b_ev_affs = [
                ("Cheetah's", ()),
                ("Rotund", (112.0,)),
                ("Phantasm's", (76.0,)),
                (("of Curvation", (16.0,)) if spec.boots_mode == "evasion_deflect" else ("of the Maelstrom", (35.0,))),
                ("of the Polar Bear", (35.0,)),
                ("of Expulsion", (19.0,)),
            ]
        elif t == "chase":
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
            "Starter Gale Striders" if t == "early" else "Gale Striders",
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
    use_unset_ring2 = spec.ring2_mode == "unset_ring" and t in ("late", "chase")
    use_unique_ring2 = spec.ring2_mode in ("bereks_grip", "the_taming", "venopuncture", "bereks_respite")
    if use_bereks_grip:
        by_slot["Ring2"] = make_bereks_grip(t)
    elif spec.ring2_mode == "the_taming":
        by_slot["Ring2"] = make_the_taming(t)
    elif spec.ring2_mode == "venopuncture":
        by_slot["Ring2"] = make_venopuncture(t)
    elif spec.ring2_mode == "bereks_respite":
        by_slot["Ring2"] = make_bereks_respite(t)
    elif use_unset_ring2:
        # Rare Unset Ring (`Data/Bases/ring.lua:94-100`): +1 Skill Gem Slot, paying the REAL lost ring base
        # implicit (e.g. Prismatic Ring +9% all Ele Res or Amethyst Ring +11% Chaos Res) while keeping the
        # ring's explicit affixes intact (Step B below still enforces 75/75/75/75 res legally).
        r2_cur = by_slot["Ring2"]
        old_bdef = v2.BASES.get(r2_cur.base_name)
        new_cg = dict(r2_cur.computed_global)
        if old_bdef is not None:
            for eff_k, eff_v in old_bdef.implicit_effects.items():
                new_cg[eff_k] = new_cg.get(eff_k, 0.0) - float(eff_v)
        by_slot["Ring2"] = dataclasses.replace(
            r2_cur,
            base_name="Unset Ring",
            computed_global=new_cg,
            notes="PoE2 1.0 Unset Ring (Data/Bases/ring.lua:94-100): Grants 1 additional Skill Slot (0% implicit res).",
        )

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

    # 7b. Parse & apply decoupled rare gear attribute suffixes (`spec.gear_attr_suffix`) via `core.gear_attributes`
    #     BEFORE Step B so ring/belt resistance balancing covers any replaced resist suffix WITHOUT cannibalizing Body Runes!
    _ring_attr_reqs = GA.apply_decoupled_gear_attr_suffixes(
        by_slot,
        spec.gear_attr_suffix,
        tier=t,
        load_mod_table_fn=v2.load_mod_table,
        build_rare_fn=v2.build_rare,
        res_totals_fn=_res_totals,
    )

    rf, rc, rl, rch = _res_totals()
    # If missing Chaos Res or Ele Res (or explicit Ring attribute suffix requested), adapt Rings/Boots!
    if rf < target_ele or rc < target_ele or rl < target_ele or rch < target_chaos or bool(_ring_attr_reqs):
        # Step A: If Blood Price is wearing Perfect Body Rune and Chaos Res < target, swap Helm rune to Soul Core of Tacati (+13% Chaos)
        if (
            spec.helm_mode == "blood_price"
            and rch < target_chaos
            and by_slot["Helm1"].augments != ["Soul Core of Tacati"]
        ):
            by_slot["Helm1"] = v2.make_blood_price(t, res_rune="Soul Core of Tacati")
            rf, rc, rl, rch = _res_totals()

        # Step B: Rebuild Ring1 (and Ring2 unless locked to Berek's Grip) adaptively to cover remaining Ele/Chaos shortfalls!
        if rf < target_ele or rc < target_ele or rl < target_ele or rch < target_chaos or bool(_ring_attr_reqs):
            # Compute deficits strictly from non-rebuilt slots (`base_other`) so ring bases & suffixes hit exact targets!
            r1_old, r2_old = by_slot["Ring1"], by_slot["Ring2"]
            rebuilt_ring_slots = ("Ring1",) if use_unique_ring2 else ("Ring1", "Ring2")
            base_other = [it for sl, it in by_slot.items() if sl not in rebuilt_ring_slots]
            g_oth = v2.aggregate_gear(base_other, giants_blood=spec.giants_blood, weapon_attr_red_pct=20.0)["global"]
            need_ch_rings = max(0.0, target_chaos - g_oth.get("chaos_res", 0.0))
            if use_unique_ring2:
                max_1suf_ch = 19.0 if t == "early" else (23.0 if t == "mid" else 25.0)
                r1_base = "Amethyst Ring" if need_ch_rings > max_1suf_ch + 1e-6 else "Prismatic Ring"
                r2_base = ""
            elif use_unset_ring2:
                max_2suf_ch = 38.0 if t == "early" else (46.0 if t == "mid" else 50.0)
                r1_base = "Amethyst Ring" if need_ch_rings > max_2suf_ch + 1e-6 else "Prismatic Ring"
                r2_base = "Unset Ring"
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
                if use_unique_ring2:
                    r1_s.append(("of the Parched", (5.6,)))
                else:
                    r2_s.append(("of the Parched", (5.6,)))
                if spec.sword_base != "Hungering Longsword" and g_oth.get("phys_life_leech", 0.0) < 5.0:
                    r1_s.append(("of the Locust", (6.5,)))
            if "ring1" in _ring_attr_reqs and len(r1_s) < 3:
                r1_s.append(_ring_attr_reqs["ring1"])
            if "ring2" in _ring_attr_reqs and (not use_unique_ring2) and len(r2_s) < 3:
                r2_s.append(_ring_attr_reqs["ring2"])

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
            while len(r1_s) < 3 or ((not use_unique_ring2) and len(r2_s) < 3):
                if len(r1_s) < 3:
                    nm, vl, df, dc, dl, dch = _pick_res_suf(used1, allow_t1=(not t1_used1))
                    if nm == "of Bameth":
                        t1_used1 = True
                    r1_s.append((nm, vl))
                    f_def -= df
                    c_def -= dc
                    l_def -= dl
                    ch_def -= dch
                if (not use_unique_ring2) and len(r2_s) < 3:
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
                if not use_unique_ring2:
                    by_slot["Ring2"] = v2.build_rare(
                        "Ring2", "Stormforge Band", r2_base, "Rings", [*r2_p, *r2_s], quality=0, tier=t
                    )
            except ValueError:
                by_slot["Ring1"], by_slot["Ring2"] = r1_old, r2_old

        # Step B2: If a new unique Boots/Body/Gloves/Amulet/Ring (e.g. Trampletoe/Lightning Coil/Headhunter) still leaves
        # Ele Res short, adapt a Rare Belt1's suffixes cleanly to cover the deficient elements (preserving exact replay of legacy loadouts!).
        _uses_new_res_unique = bool(
            spec.boots_mode in ("trampletoe", "birth_of_fury")
            or spec.body_mode in ("lightning_coil", "edyrns_tusks", "temporalis")
            or spec.gloves_mode in ("atziris_acuity", "masters_reach")
            or spec.amulet_mode in ("choir_of_the_storm", "portent_blink", "lament_hob", "absent_coc")
            or spec.ring2_mode in ("venopuncture", "bereks_respite", "bereks_grip")
            or spec.belt_mode in ("headhunter", "meginords_girdle", "bijouborne", "zerphis_genesis")
        )
        rf, rc, rl, rch = _res_totals()
        if (
            _uses_new_res_unique
            and (rf < target_ele or rc < target_ele or rl < target_ele or rch < target_chaos)
            and "Belt1" in by_slot
            and by_slot["Belt1"].rarity == "Rare"
        ):
            bl_old = by_slot["Belt1"]
            bl_oth = [it for sl, it in by_slot.items() if sl != "Belt1"]
            g_bl = v2.aggregate_gear(bl_oth, giants_blood=spec.giants_blood, weapon_attr_red_pct=20.0)["global"]
            bf_def = target_ele - g_bl.get("fire_res", 0.0)
            bc_def = target_ele - g_bl.get("cold_res", 0.0)
            bl_def = target_ele - g_bl.get("light_res", 0.0)
            bch_def = target_chaos - g_bl.get("chaos_res", 0.0)
            bl_p = [("Athlete's", (156.0,))] if t != "early" else [("Virile", (132.0,))]
            if spec.belt_mode == "rare_heavy_armour_str" and t != "early":
                bl_p.append(("Abating", (286.0,)))
            bl_s: list[tuple[str, tuple[float, ...]]] = []
            bl_used: set[str] = set()
            for _ in range(3):
                if bch_def > 0.0 and "chaos" not in bl_used:
                    bl_used.add("chaos")
                    bl_s.append(("of Expulsion", (19.0,)) if t == "early" else ("of Exile", (23.0,)))
                    bch_def -= 19.0 if t == "early" else 23.0
                else:
                    defs_e = [
                        (bf_def, "fire", ("of the Volcano", (35.0,)) if t == "early" else ("of Magma", (40.0,))),
                        (bc_def, "cold", ("of the Polar Bear", (35.0,)) if t == "early" else ("of the Ice", (40.0,))),
                        (
                            bl_def,
                            "light",
                            ("of the Maelstrom", (35.0,)) if t == "early" else ("of the Lightning", (40.0,)),
                        ),
                    ]
                    defs_e = [x for x in defs_e if x[1] not in bl_used]
                    defs_e.sort(key=lambda x: x[0], reverse=True)
                    if defs_e and defs_e[0][0] > 0.0:
                        _, ek, spec_e = defs_e[0]
                        bl_used.add(ek)
                        bl_s.append(spec_e)
                        if ek == "fire":
                            bf_def -= 35.0 if t == "early" else 40.0
                        elif ek == "cold":
                            bc_def -= 35.0 if t == "early" else 40.0
                        else:
                            bl_def -= 35.0 if t == "early" else 40.0
                    elif "str" not in bl_used:
                        bl_used.add("str")
                        bl_s.append(("of the Leviathan", (29.0,)) if t == "early" else ("of the Titan", (32.0,)))
            try:
                by_slot["Belt1"] = v2.build_rare(
                    "Belt1", "Titan's Clasp", "Heavy Belt", "Belts", [*bl_p, *bl_s], quality=0, tier=t
                )
                nf, nc, nl, nch = _res_totals()
                if min(nf, nc, nl) < min(rf, rc, rl) and nch <= rch:
                    by_slot["Belt1"] = bl_old
            except ValueError:
                by_slot["Belt1"] = bl_old

        # Step B2b: When a unique Belt (`Bijouborne`/`Zerphi's Genesis`/`Headhunter`/`Meginord's Girdle`) or
        # `Berek's Grip` still leaves Ele/Chaos Res short, adapt rare Boots1 suffixes cleanly without clobbering
        # Mageblood setups or explicit `gear_attr_suffix` slots!
        _uses_unique_belt = spec.belt_mode in ("headhunter", "meginords_girdle", "bijouborne", "zerphis_genesis")
        _explicit_gas_slots = {
            part.split(":")[0].strip().lower() for part in (spec.gear_attr_suffix or "").split(",") if ":" in part
        }
        rf, rc, rl, rch = _res_totals()
        if (
            (_uses_unique_belt or spec.ring2_mode == "bereks_grip")
            and "boots" not in _explicit_gas_slots
            and (rf < target_ele or rc < target_ele or rl < target_ele or rch < target_chaos)
            and "Boots1" in by_slot
            and by_slot["Boots1"].rarity == "Rare"
        ):
            bt_old = by_slot["Boots1"]
            bt_oth = [it for sl, it in by_slot.items() if sl != "Boots1"]
            g_bt = v2.aggregate_gear(bt_oth, giants_blood=spec.giants_blood, weapon_attr_red_pct=20.0)["global"]
            bt_prefixes = [(a.mod_name, a.values) for a in bt_old.affixes if a.gen == "P"]
            bt_f = target_ele - g_bt.get("fire_res", 0.0)
            bt_c = target_ele - g_bt.get("cold_res", 0.0)
            bt_l = target_ele - g_bt.get("light_res", 0.0)
            bt_ch = target_chaos - g_bt.get("chaos_res", 0.0)
            bt_s: list[tuple[str, tuple[float, ...]]] = []
            bt_used: set[str] = set()
            for _ in range(3):
                if bt_ch > 35.0 and "chaos" not in bt_used:
                    bt_used.add("chaos")
                    bt_s.append(("of Expulsion", (19.0,)) if t == "early" else ("of Exile", (23.0,)))
                    bt_ch -= 19.0 if t == "early" else 23.0
                else:
                    defs_b = [
                        (bt_f, "fire", ("of the Volcano", (35.0,)) if t == "early" else ("of Magma", (40.0,))),
                        (bt_c, "cold", ("of the Polar Bear", (35.0,)) if t == "early" else ("of the Ice", (40.0,))),
                        (
                            bt_l,
                            "light",
                            ("of the Maelstrom", (35.0,)) if t == "early" else ("of the Lightning", (40.0,)),
                        ),
                    ]
                    defs_b = [x for x in defs_b if x[1] not in bt_used]
                    defs_b.sort(key=lambda x: x[0], reverse=True)
                    if defs_b and defs_b[0][0] > 0.0:
                        _, ek, spec_e = defs_b[0]
                        bt_used.add(ek)
                        bt_s.append(spec_e)
                        _dv_b = 35.0 if t == "early" else 40.0
                        if ek == "fire":
                            bt_f -= _dv_b
                        elif ek == "cold":
                            bt_c -= _dv_b
                        else:
                            bt_l -= _dv_b
                    elif bt_ch > 0.0 and "chaos" not in bt_used:
                        bt_used.add("chaos")
                        bt_s.append(("of Expulsion", (19.0,)) if t == "early" else ("of Exile", (23.0,)))
                        bt_ch -= 19.0 if t == "early" else 23.0
            try:
                if bt_s:
                    bt_tbl = bt_old.affixes[0].table if bt_old.affixes else "Boots_str"
                    by_slot["Boots1"] = v2.build_rare(
                        "Boots1",
                        bt_old.name,
                        bt_old.base_name,
                        bt_tbl,
                        [*bt_prefixes, *bt_s],
                        augments=list(bt_old.augments),
                        quality=bt_old.quality,
                        tier=t,
                    )
                    nf, nc, nl, nch = _res_totals()
                    if min(nf, nc, nl) < min(rf, rc, rl) and nch <= rch:
                        by_slot["Boots1"] = bt_old
            except ValueError:
                by_slot["Boots1"] = bt_old

        # Step B2c: If unique Body + unique Belt still leaves Ele Res short, swap any attribute-only suffix on
        # rare Gloves1 (preserving +Melee Skills / Attack Speed / Crit / Leech AND explicit `gear_attr_suffix`!).
        rf, rc, rl, rch = _res_totals()
        if (
            _uses_unique_belt
            and "gloves" not in _explicit_gas_slots
            and (rf < target_ele or rc < target_ele or rl < target_ele)
            and "Gloves1" in by_slot
            and by_slot["Gloves1"].rarity == "Rare"
        ):
            gl_old = by_slot["Gloves1"]
            gl_tbl = gl_old.affixes[0].table if gl_old.affixes else "Gloves_str"
            gl_pre = [(a.mod_name, a.values) for a in gl_old.affixes if a.gen == "P"]
            gl_suf = [(a.mod_name, a.values) for a in gl_old.affixes if a.gen == "S"]
            _attr_suf_names = {
                "of the Titan",
                "of the Leviathan",
                "of the Gorilla",
                "of the Phantom",
                "of the Falcon",
                "of the Lynx",
                "of the Genius",
                "of the Philosopher",
                "of the Virtuoso",
            }
            attr_idx = next((i for i, (nm, _) in enumerate(gl_suf) if nm in _attr_suf_names), None)
            if attr_idx is not None:
                _gl_defs = [
                    (target_ele - rf, ("of Magma", (40.0,))),
                    (target_ele - rc, ("of the Ice", (40.0,))),
                    (target_ele - rl, ("of the Lightning", (40.0,))),
                ]
                _gl_defs.sort(key=lambda x: x[0], reverse=True)
                _rep_g = next((sp for dv, sp in _gl_defs if dv > 0.0 and sp[0] not in {nm for nm, _ in gl_suf}), None)
                if _rep_g is not None:
                    new_gl_suf = list(gl_suf)
                    new_gl_suf[attr_idx] = _rep_g
                    try:
                        by_slot["Gloves1"] = v2.build_rare(
                            "Gloves1",
                            gl_old.name,
                            gl_old.base_name,
                            gl_tbl,
                            [*gl_pre, *new_gl_suf],
                            augments=list(gl_old.augments),
                            quality=gl_old.quality,
                            tier=t,
                        )
                    except ValueError:
                        by_slot["Gloves1"] = gl_old

        # Step B2c2: If still short on Ele Res with unique Body + unique Belt and Amulet1 is Rare,
        # replace an attribute suffix (`of the Universe`/etc.) on Amulet1 with All Elemental Resistances (`of Variegation`)!
        rf, rc, rl, rch = _res_totals()
        if (
            _uses_unique_belt
            and "amulet" not in _explicit_gas_slots
            and (rf < target_ele or rc < target_ele or rl < target_ele)
            and "Amulet1" in by_slot
            and by_slot["Amulet1"].rarity == "Rare"
        ):
            am_old = by_slot["Amulet1"]
            am_pre = [(a.mod_name, a.values) for a in am_old.affixes if a.gen == "P"]
            am_suf = [(a.mod_name, a.values) for a in am_old.affixes if a.gen == "S"]
            _am_attr_idx = next(
                (
                    i
                    for i, (nm, _) in enumerate(am_suf)
                    if nm
                    in (
                        "of the Universe",
                        "of the Heavens",
                        "of the Sky",
                        "of the Titan",
                        "of the Phantom",
                        "of the Genius",
                    )
                ),
                None,
            )
            if _am_attr_idx is not None and "of Variegation" not in {nm for nm, _ in am_suf}:
                new_am_suf = list(am_suf)
                new_am_suf[_am_attr_idx] = ("of Variegation", (14.0,))
                try:
                    by_slot["Amulet1"] = v2.build_rare(
                        "Amulet1",
                        am_old.name,
                        am_old.base_name,
                        "Amulets",
                        [*am_pre, *new_am_suf],
                        quality=am_old.quality,
                        anoint_name=am_old.anoint_name,
                        tier=t,
                    )
                except ValueError:
                    by_slot["Amulet1"] = am_old

        # Step B2d: If still short on Ele Res while Chaos Res is overcapped (or 1-2% shy of Blood Price 86% cap so
        # Step C wouldn't burn a second armour rune socket on Tacati!), balance Ring1/Ring2 cleanly!
        _ch_floor_eff = target_chaos
        rf, rc, rl, rch = _res_totals()
        if (
            _uses_unique_belt
            and (rf < target_ele or rc < target_ele or rl < target_ele)
            and need_bm_chaos
            and 71.0 <= rch < _ch_floor_eff
            and "Ring1" in by_slot
            and by_slot["Ring1"].rarity == "Rare"
        ):
            r1_old = by_slot["Ring1"]
            r1_pre = [(a.mod_name, a.values) for a in r1_old.affixes if a.gen == "P"]
            r1_suf = [(a.mod_name, a.values) for a in r1_old.affixes if a.gen == "S"]
            if any(nm == "of the Remora" for nm, _ in r1_suf) and any(nm == "of Exile" for nm, _ in r1_suf):
                r1_suf_b = [
                    ("of the Locust", (6.9,))
                    if nm == "of the Remora"
                    else (("of Bameth", (25.0,)) if nm == "of Exile" else (nm, vl))
                    for nm, vl in r1_suf
                ]
                try:
                    by_slot["Ring1"] = v2.build_rare(
                        "Ring1",
                        r1_old.name,
                        r1_old.base_name,
                        "Rings",
                        [*r1_pre, *r1_suf_b],
                        quality=r1_old.quality,
                        tier=t,
                    )
                except ValueError:
                    by_slot["Ring1"] = r1_old
        rf, rc, rl, rch = _res_totals()
        if (
            _uses_unique_belt
            and (rf < target_ele or rc < target_ele or rl < target_ele)
            and rch >= _ch_floor_eff + 15.0
        ):
            for r_slot in ("Ring2", "Ring1"):
                rf, rc, rl, rch = _res_totals()
                if rf >= target_ele and rc >= target_ele and rl >= target_ele:
                    break
                r_old = by_slot.get(r_slot)
                if r_old is None or r_old.rarity != "Rare":
                    continue
                r_pre = [(a.mod_name, a.values) for a in r_old.affixes if a.gen == "P"]
                r_suf = [(a.mod_name, a.values) for a in r_old.affixes if a.gen == "S"]
                ch_idx = next(
                    (i for i, (nm, _) in enumerate(r_suf) if nm in ("of Bameth", "of Exile", "of Expulsion")),
                    None,
                )
                if ch_idx is None:
                    continue
                if rch - r_suf[ch_idx][1][0] < _ch_floor_eff:
                    continue
                _el_defs = [
                    (target_ele - rf, ("of Magma", (40.0,))),
                    (target_ele - rc, ("of the Ice", (40.0,))),
                    (target_ele - rl, ("of the Lightning", (40.0,))),
                ]
                _el_defs.sort(key=lambda x: x[0], reverse=True)
                _rep_s = next(
                    (sp for dv, sp in _el_defs if dv > 0.0 and sp[0] not in {nm for nm, _ in r_suf}),
                    None,
                )
                if _rep_s is None:
                    continue
                new_r_suf = list(r_suf)
                new_r_suf[ch_idx] = _rep_s
                new_r_base = (
                    "Prismatic Ring"
                    if (r_old.base_name == "Amethyst Ring" and rch - r_suf[ch_idx][1][0] - 11.0 >= _ch_floor_eff)
                    else r_old.base_name
                )
                try:
                    by_slot[r_slot] = v2.build_rare(
                        r_slot, r_old.name, new_r_base, "Rings", [*r_pre, *new_r_suf], quality=r_old.quality, tier=t
                    )
                except ValueError:
                    by_slot[r_slot] = r_old

        # Step B2e: Before burning armour rune sockets in Step C, if any Ele Res is still short while Rare Belt1
        # holds a single-element suffix that is heavily overcapped (>= target_ele + 35), swap that overcapped
        # element suffix to the most deficient element (e.g. Late + Berek's Grip: Light 159% -> Fire 93% -> 133%!).
        rf, rc, rl, rch = _res_totals()
        if (
            _uses_new_res_unique
            and (rf < target_ele or rc < target_ele or rl < target_ele)
            and "Belt1" in by_slot
            and by_slot["Belt1"].rarity == "Rare"
        ):
            bl_old2 = by_slot["Belt1"]
            bl_pre2 = [(a.mod_name, a.values) for a in bl_old2.affixes if a.gen == "P"]
            bl_suf2 = [(a.mod_name, a.values) for a in bl_old2.affixes if a.gen == "S"]
            _ov_map = [
                (rf - target_ele, {"of the Volcano", "of Magma", "of Tzteosh"}),
                (rc - target_ele, {"of the Polar Bear", "of the Ice", "of the Yeti"}),
                (rl - target_ele, {"of the Maelstrom", "of the Lightning", "of Ephij"}),
            ]
            _ov_map.sort(key=lambda x: x[0], reverse=True)
            _def_map = [
                (target_ele - rf, ("of the Volcano", (35.0,)) if t == "early" else ("of Magma", (40.0,))),
                (target_ele - rc, ("of the Polar Bear", (35.0,)) if t == "early" else ("of the Ice", (40.0,))),
                (target_ele - rl, ("of the Maelstrom", (35.0,)) if t == "early" else ("of the Lightning", (40.0,))),
            ]
            _def_map.sort(key=lambda x: x[0], reverse=True)
            if _ov_map[0][0] >= 35.0 and _def_map[0][0] > 0.0:
                _ov_idx = next((i for i, (nm, _) in enumerate(bl_suf2) if nm in _ov_map[0][1]), None)
                _rep_el = next((sp for dv, sp in _def_map if dv > 0.0 and sp[0] not in {nm for nm, _ in bl_suf2}), None)
                if _ov_idx is not None and _rep_el is not None:
                    _nsuf2 = list(bl_suf2)
                    _nsuf2[_ov_idx] = _rep_el
                    try:
                        by_slot["Belt1"] = v2.build_rare(
                            "Belt1",
                            bl_old2.name,
                            bl_old2.base_name,
                            "Belts",
                            [*bl_pre2, *_nsuf2],
                            quality=bl_old2.quality,
                            tier=t,
                        )
                    except ValueError:
                        by_slot["Belt1"] = bl_old2

        # Step C: If still short on any Ele Res (e.g., Ryslatha's Coil or Chase crit_speed Mageblood dropped Belt Res!),
        # swap individual armour runes — protecting explicitly requested Boots/Helm runes.
        rf, rc, rl, rch = _res_totals()
        _protect_boots = spec.boots_rune in ("Farrul's Rune of the Chase", "Legacy of Trampletoe")
        _protect_helm = spec.helm_rune == "Quipolatl's Soul Core of Flow"
        step_c_slots = tuple(
            s
            for s in ("Gloves1", "BodyArmour1", "Helm1", "Boots1")
            if not ((s == "Boots1" and _protect_boots) or (s == "Helm1" and _protect_helm))
        ) + tuple(
            s for s in ("Helm1", "Boots1") if (s == "Boots1" and _protect_boots) or (s == "Helm1" and _protect_helm)
        )
        for _c_pass in range(2):
            for slot_k in step_c_slots:
                cur_it = by_slot[slot_k]
                if not cur_it.augments:
                    continue
                for aug_idx in range(len(cur_it.augments)):
                    if rf >= target_ele and rc >= target_ele and rl >= target_ele and rch >= _ch_floor_eff:
                        break
                    cur_it = by_slot[slot_k]
                    rune_pick = None
                    if rch < _ch_floor_eff:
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
                        if (nch < _ch_floor_eff and rch >= _ch_floor_eff) or (min(nf, nc, nl) < min(rf, rc, rl)):
                            by_slot[slot_k] = old_it
                        else:
                            rf, rc, rl, rch = nf, nc, nl, nch

    # Keep stable canonical slot ordering
    ordered_slots = [
        "Weapon1",
        "Weapon2",
        "Offhand2",
        "Weapon3",
        "Helm1",
        "BodyArmour1",
        "Gloves1",
        "Boots1",
        "Amulet1",
        "Ring1",
        "Ring2",
        "Belt1",
    ]
    for it in by_slot.values():
        if it.rarity.upper() == "UNIQUE":
            v2.assert_unique_obtainable(it.name)
    return [by_slot[sl] for sl in ordered_slots if sl in by_slot]
