"""Thin Invoker Dagger literal item builder wired directly to ``sebbuild_poe2.core.item_model``.

Replaces legacy ``maa_sword`` monkey-patching with centralized PoE2 1.0 bases, augments,
``core.roll_policy`` rare-tier & unique-roll enforcement, and ``core.item_model.aggregate_loadout``.
"""

from __future__ import annotations

import dataclasses
import functools
import math
import re
from collections.abc import Sequence

from sebbuild_poe2.core import gear_attributes as ga
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.core.item_model import AugmentDef, BaseItemDef, LiteralItem, build_unique

# Ensure all Priority-1 PoE2 1.0 attribute amulet bases (`Amber`/`Jade`/`Lapis`/`Stellar`) are registered via core.
ga.register_attribute_amulet_bases(im.BASES, single_attr_roll=14, all_attr_roll=6, base_cls=BaseItemDef)

__all__ = [
    "ANOINT_IDS",
    "CAMPAIGN_ACCESSORY_PROFILES",
    "CAMPAIGN_AMULET_BASES",
    "CAMPAIGN_AMULET_OPTIONS_BY_ACT",
    "CAMPAIGN_DAGGER_BASES",
    "CAMPAIGN_DAGGER_OPTIONS_BY_ACT",
    "CAMPAIGN_MANA_FLASKS",
    "AugmentDef",
    "BaseItemDef",
    "LiteralItem",
    "aggregate_campaign_loadout",
    "aggregate_dagger_loadout",
    "build_campaign_dagger_loadout",
    "build_dagger_loadout",
    "build_rare_dagger_item",
    "build_unique",
]

ANOINT_IDS: dict[str, str] = {
    "Celestial Concoction": "54425",
    "Prospero's Due": "14559",
    "Vengeance": "42914",
    "Drenched": "5201",
    "Volatile Catalyst": "38800",
    "Staggering Strikes": "58751",
    "Master Fletching": "1619",
    "Heartstopping": "21506",
    "Deadly Force": "12345",
}


def _resolve_anoint_node(anoint_name: str | None) -> str | None:
    if not anoint_name:
        return None
    nid = ANOINT_IDS.get(anoint_name)
    if nid is not None:
        return nid
    try:
        return je.get_default_geometry().resolve_anointable_notable_nid(anoint_name)
    except (KeyError, ValueError):
        return None


def build_rare_dagger_item(
    slot: str,
    name: str,
    base_name: str,
    table: str,
    affix_specs: Sequence[tuple[str, Sequence[float]]],
    augments: Sequence[str] = (),
    *,
    quality: int = 20,
    anoint_name: str | None = None,
    tier: str | None = None,
) -> LiteralItem:
    """Construct and validate a rare Invoker item via ``core.item_model.build_rare``."""
    anoint_node = _resolve_anoint_node(anoint_name)
    enforce_tier = tier if im.BASES[base_name].item_class != "Jewels" else None
    it = im.build_rare(
        slot=slot,
        name=name,
        base_name=base_name,
        table=table,
        affix_specs=affix_specs,
        augments=augments,
        quality=quality,
        anoint_node=anoint_node,
        anoint_name=anoint_name,
        tier=enforce_tier,
    )
    # Priority-1 GGPK `Data/Bases/belt.lua:87-94`: Heavy Belt requires Level 50.
    if base_name == "Heavy Belt" and it.req_lv < 50:
        it = dataclasses.replace(it, req_lv=50)
    return it


# Priority-1 GGPK dagger bases (`Data/Bases/dagger.lua`) not registered in core.item_model.BASES
EXTRA_DAGGER_BASES: dict[str, dict] = {
    "Ornate Knife": {
        "req_lv": 77,
        "req_dex": 98,
        "req_int": 78,
        "phys_min": 17.0,
        "phys_max": 68.0,
        "cold_min": 0.0,
        "cold_max": 0.0,
        "light_min": 0.0,
        "light_max": 0.0,
        "base_crit": 15.0,
        "base_aps": 1.60,
        "lucky_ambush": True,
        "implicit_lines": ("Damage of Ambushing Hits with this weapon is Lucky",),
    },
    "Hexed Blade": {
        "req_lv": 67,
        "req_dex": 78,
        "req_int": 57,
        "phys_min": 20.0,
        "phys_max": 42.0,
        "cold_min": 6.0,
        "cold_max": 14.0,
        "light_min": 0.0,
        "light_max": 0.0,
        "base_crit": 17.5,
        "base_aps": 1.80,
        "lucky_ambush": False,
        "implicit_lines": (),
    },
    "Midnight Dirk": {
        "req_lv": 74,
        "req_dex": 92,
        "req_int": 72,
        "phys_min": 16.0,
        "phys_max": 49.0,
        "cold_min": 0.0,
        "cold_max": 0.0,
        "light_min": 0.0,
        "light_max": 0.0,
        "base_crit": 17.0,
        "base_aps": 1.80,
        "lucky_ambush": False,
        "implicit_lines": ("Ambushing Hits with this weapon inflict Bleeding",),
    },
    "Plate Piercer": {
        "req_lv": 75,
        "req_dex": 94,
        "req_int": 74,
        "phys_min": 24.0,
        "phys_max": 50.0,
        "cold_min": 0.0,
        "cold_max": 0.0,
        "light_min": 0.0,
        "light_max": 0.0,
        "base_crit": 15.0,
        "base_aps": 1.80,
        "lucky_ambush": False,
        "implicit_lines": ("Ambushing Hits with this weapon Break 1750 Armour",),
    },
    "Ritual Dagger": {
        "req_lv": 78,
        "req_dex": 100,
        "req_int": 80,
        "phys_min": 20.0,
        "phys_max": 53.0,
        "cold_min": 0.0,
        "cold_max": 0.0,
        "light_min": 0.0,
        "light_max": 0.0,
        "base_crit": 16.0,
        "base_aps": 1.70,
        "lucky_ambush": False,
        "implicit_lines": (
            "Ambushing Hits with this Weapon inflict Corrupted Blood on Hit equal to 29% of Damage dealt",
        ),
    },
    "Storm Dagger": {
        "req_lv": 77,
        "req_dex": 98,
        "req_int": 78,
        "phys_min": 10.0,
        "phys_max": 60.0,
        "cold_min": 0.0,
        "cold_max": 0.0,
        "light_min": 4.0,
        "light_max": 25.0,
        "base_crit": 15.0,
        "base_aps": 1.70,
        "lucky_ambush": False,
        "implicit_lines": ("Impales inflicted with this Weapon are Electrified",),
    },
}


def _recompute_extra_dagger_local(it: LiteralItem, eb: dict) -> dict[str, float]:
    """Recompute exact PoB2 local weapon stats (`Item.lua:2681-2735`) for a dagger base in ``EXTRA_DAGGER_BASES``.

    Avoids ratio-scaling flat Physical affixes when swapping away from ``Honed Dagger``, and keeps
    Weapon Quality scaling strictly on Physical damage (never elemental base damage).
    """
    loc_mods: dict[str, float] = {}
    glob_dummy: dict[str, float] = {}
    for ln in it.all_explicit_lines():
        im.parse_mod_line(ln, True, False, loc_mods, glob_dummy)
    for aug_name in it.augments:
        aug = im.AUGMENTS.get(aug_name)
        if aug is None:
            continue
        for k, v in aug.effects.items():
            if k.startswith("local_"):
                lk = k[len("local_") :]
                loc_mods[lk] = loc_mods.get(lk, 0.0) + float(v)

    q_mult = 1.0 + float(it.quality) / 100.0
    phys_inc_mult = 1.0 + float(loc_mods.get("phys_pct", 0.0)) / 100.0
    phys_min = float(round((float(eb["phys_min"]) + float(loc_mods.get("phys_min", 0.0))) * phys_inc_mult * q_mult))
    phys_max = float(round((float(eb["phys_max"]) + float(loc_mods.get("phys_max", 0.0))) * phys_inc_mult * q_mult))
    cold_min = float(round(float(eb.get("cold_min", 0.0)) + float(loc_mods.get("cold_min", 0.0))))
    cold_max = float(round(float(eb.get("cold_max", 0.0)) + float(loc_mods.get("cold_max", 0.0))))
    fire_min = float(round(float(eb.get("fire_min", 0.0)) + float(loc_mods.get("fire_min", 0.0))))
    fire_max = float(round(float(eb.get("fire_max", 0.0)) + float(loc_mods.get("fire_max", 0.0))))
    light_min = float(round(float(eb.get("light_min", 0.0)) + float(loc_mods.get("light_min", 0.0))))
    light_max = float(round(float(eb.get("light_max", 0.0)) + float(loc_mods.get("light_max", 0.0))))
    chaos_min = float(round(float(loc_mods.get("chaos_min", 0.0))))
    chaos_max = float(round(float(loc_mods.get("chaos_max", 0.0))))

    aps = round(float(eb["base_aps"]) * (1.0 + float(loc_mods.get("aps_pct", 0.0)) / 100.0), 2)
    crit = round(
        (float(eb["base_crit"]) + float(loc_mods.get("crit_flat", 0.0)))
        * (1.0 + float(loc_mods.get("crit_pct", 0.0)) / 100.0),
        2,
    )
    pdps = round(0.5 * (phys_min + phys_max) * aps, 1)
    edps = round(0.5 * (cold_min + cold_max + fire_min + fire_max + light_min + light_max) * aps, 1)
    cdps = round(0.5 * (chaos_min + chaos_max) * aps, 1)
    return {
        "phys_min": phys_min,
        "phys_max": phys_max,
        "cold_min": cold_min,
        "cold_max": cold_max,
        "fire_min": fire_min,
        "fire_max": fire_max,
        "light_min": light_min,
        "light_max": light_max,
        "chaos_min": chaos_min,
        "chaos_max": chaos_max,
        "aps": aps,
        "crit_chance": crit,
        "pdps": pdps,
        "edps": edps,
        "cdps": cdps,
        "total_dps": round(pdps + edps + cdps, 1),
    }


def _dagger_specs(
    tier: str,
    weapon_style: str,
    weapon_base: str | None = None,
    *,
    use_weapon_set_2: bool | None = None,
    rune_profile: str = "default",
) -> tuple[str, list[tuple[str, str, str]], list[tuple[str, tuple[float, ...]]]]:
    """Return ``(base_name, [(slot, name, aug), ...], affix_specs)`` complying with ``core.roll_policy``."""
    is_ws2 = (tier == "chase") if use_weapon_set_2 is None else bool(use_weapon_set_2)
    mh_slot = "Weapon2" if is_ws2 else "Weapon1"
    oh_slot = "Offhand2" if is_ws2 else "Offhand1"
    rprof = (rune_profile or "default").strip().lower()
    if weapon_base is not None:
        w_base = weapon_base
    else:
        w_base = "Honed Dagger" if (tier == "early" or weapon_style == "triple_ele") else "Crescent Dagger"

    if weapon_style == "triple_ele":
        if tier == "early":
            w_aug_mh = "Greater Iron Rune (Weapon)" if rprof == "phys_iron" else "Greater Glacial Rune (Weapon)"
            w_aug_oh = "Greater Iron Rune (Weapon)" if rprof == "phys_iron" else "Greater Glacial Rune (Weapon)"
            pairs = [
                (mh_slot, "Starter Spark Dagger", w_aug_mh),
                (oh_slot, "Starter Frost Dagger", w_aug_oh),
            ]
            # Early generic-only weapon policy: max 2 generic damage mods, 0 T1, <=1 T2, roll <= 0.55
            specs = [
                ("Blasting", (50.0, 78.0)),  # T3 Fire
                ("Polar", (43.0, 66.0)),  # T3 Cold
            ]
        elif tier == "mid":
            if rprof == "budget_ele":
                w_aug_mh, w_aug_oh = "Saqawal's Rune of the Sky", "Fenumus' Rune of Agony"
            elif rprof == "phys_iron":
                w_aug_mh, w_aug_oh = "Perfect Iron Rune (Weapon)", "Perfect Iron Rune (Weapon)"
            else:
                w_aug_mh, w_aug_oh = "Greater Glacial Rune (Weapon)", "Jiquani's Soul Core of Severing"
            pairs = [
                (mh_slot, "Tempest Fang", w_aug_mh),
                (oh_slot, "Glacier Edge", w_aug_oh),
            ]
            # Mid generic-only weapon policy: max 3 generic damage mods, 0 T1, <=2 T2, roll <= 0.60
            specs = [
                ("Cremating", (72.0, 114.0)),  # T2 Fire (#1)
                ("Electrocuting", (5.0, 174.0)),  # T2 Light (#2)
                ("Polar", (45.0, 68.0)),  # T3 Cold
            ]
        elif tier == "late":
            if rprof == "fenumus":
                w_aug_mh, w_aug_oh = "Fenumus' Rune of Agony", "Jiquani's Soul Core of Severing"
            elif rprof in ("saqawal_fenumus", "budget_ele"):
                w_aug_mh, w_aug_oh = "Saqawal's Rune of the Sky", "Fenumus' Rune of Agony"
            elif rprof == "phys_iron":
                w_aug_mh, w_aug_oh = "Perfect Iron Rune (Weapon)", "Perfect Iron Rune (Weapon)"
            else:
                w_aug_mh, w_aug_oh = "Saqawal's Rune of the Sky", "Jiquani's Soul Core of Severing"
            pairs = [
                (mh_slot, "Tempest Fang", w_aug_mh),
                (oh_slot, "Glacier Edge", w_aug_oh),
            ]
            # Late policy: max 5 T2 mods, 0 T1, roll <= 0.70
            specs = [
                ("Cremating", (80.0, 124.0)),  # T2 Fire
                ("Electrocuting", (8.0, 188.0)),  # T2 Light
                ("Entombing", (66.0, 100.0)),  # T2 Cold
                ("of Battle", ()),  # T2 +3 Melee
                ("of Ruin", (53.0,)),  # T2 Crit
            ]
        else:  # chase: <= 2 T1 + T2-high
            if rprof == "fenumus":
                w_aug_mh, w_aug_oh = "Fenumus' Rune of Agony", "Jiquani's Soul Core of Severing"
            elif rprof == "saqawal_fenumus":
                w_aug_mh, w_aug_oh = "Saqawal's Rune of the Sky", "Fenumus' Rune of Agony"
            elif rprof == "phys_iron":
                w_aug_mh, w_aug_oh = "Perfect Iron Rune (Weapon)", "Perfect Iron Rune (Weapon)"
            else:
                w_aug_mh, w_aug_oh = "Saqawal's Rune of the Sky", "Jiquani's Soul Core of Severing"
            pairs = [
                (mh_slot, "Tempest Fang", w_aug_mh),
                (oh_slot, "Glacier Edge", w_aug_oh),
            ]
            specs = [
                ("Cremating", (84.0, 128.0)),  # T2-high Fire
                ("Vapourising", (10.0, 224.0)),  # T1 Light (#1)
                ("Entombing", (68.0, 104.0)),  # T2-high Cold
                ("of War", ()),  # T1 +4 Melee (#2)
                ("of Infamy", (25.0,)),  # T2-high AS
                ("of Ruin", (55.0,)),  # T2-high Crit
            ]
    else:
        if tier == "early":
            pairs = [
                (mh_slot, "Starter Honed Dagger", "Greater Iron Rune (Weapon)"),
                (oh_slot, "Starter Offhand Dagger", "Greater Iron Rune (Weapon)"),
            ]
            # Early generic-only weapon policy: max 2 generic damage mods, 0 T1, <=1 T2, roll <= 0.55
            specs = [
                ("Cruel", (142.0,)),  # T3 %Phys
                ("Razor-sharp", (19.0, 34.0)),  # T3 Flat Phys
            ]
        elif tier == "mid":
            w_aug_mh = "Perfect Iron Rune (Weapon)" if rprof == "phys_iron" else "Greater Iron Rune (Weapon)"
            w_aug_oh = "Perfect Iron Rune (Weapon)" if rprof == "phys_iron" else "Jiquani's Soul Core of Severing"
            pairs = [
                (mh_slot, "Lunar Fang", w_aug_mh),
                (oh_slot, "Shadow Edge", w_aug_oh),
            ]
            # Mid generic-only weapon policy: max 3 generic damage mods, 0 T1, <=2 T2, roll <= 0.60
            specs = [
                ("Cruel", (148.0,)),  # T3 %Phys
                ("Tempered", (25.0, 44.0)),  # T2 Flat Phys (#1)
                ("Polar", (46.0, 70.0)),  # T3 Cold
            ]
        elif tier == "late":
            if rprof == "fenumus":
                w_aug_mh, w_aug_oh = "Fenumus' Rune of Agony", "Jiquani's Soul Core of Severing"
            elif rprof in ("saqawal_fenumus", "budget_ele"):
                w_aug_mh, w_aug_oh = "Saqawal's Rune of the Sky", "Fenumus' Rune of Agony"
            elif rprof == "phys_iron":
                w_aug_mh, w_aug_oh = "Perfect Iron Rune (Weapon)", "Perfect Iron Rune (Weapon)"
            else:
                w_aug_mh, w_aug_oh = "Saqawal's Rune of the Sky", "Jiquani's Soul Core of Severing"
            pairs = [
                (mh_slot, "Lunar Fang", w_aug_mh),
                (oh_slot, "Shadow Edge", w_aug_oh),
            ]
            # Late policy: max 5 T2 mods, 0 T1, roll <= 0.70
            specs = [
                ("Tyrannical", (162.0,)),  # T2 %Phys
                ("Tempered", (27.0, 47.0)),  # T2 Flat Phys
                ("Entombing", (64.0, 98.0)),  # T2 Cold
                ("of Battle", ()),  # T2 +3 Melee
                ("of Ruin", (53.0,)),  # T2 Crit
            ]
        else:  # chase: <= 2 T1 + T2-high
            if rprof == "fenumus":
                w_aug_mh, w_aug_oh = "Fenumus' Rune of Agony", "Jiquani's Soul Core of Severing"
            elif rprof == "saqawal_fenumus":
                w_aug_mh, w_aug_oh = "Saqawal's Rune of the Sky", "Fenumus' Rune of Agony"
            elif rprof == "phys_iron":
                w_aug_mh, w_aug_oh = "Perfect Iron Rune (Weapon)", "Perfect Iron Rune (Weapon)"
            else:
                w_aug_mh, w_aug_oh = "Saqawal's Rune of the Sky", "Jiquani's Soul Core of Severing"
            pairs = [
                (mh_slot, "Lunar Fang", w_aug_mh),
                (oh_slot, "Shadow Edge", w_aug_oh),
            ]
            specs = [
                ("Merciless", (175.0,)),  # T1 %Phys (#1)
                ("Tempered", (30.0, 51.0)),  # T2-high Flat Phys
                ("Entombing", (68.0, 104.0)),  # T2-high Cold
                ("of War", ()),  # T1 +4 Melee (#2)
                ("of Infamy", (25.0,)),  # T2-high AS
                ("of Ruin", (55.0,)),  # T2-high Crit
            ]
    return w_base, pairs, specs


VALID_RING_MANA_TAGS: frozenset[str] = frozenset({"", "regen", "leech", "double_leech", "glove_leech"})
VALID_GEAR_ATTR_SUFFIX_TAGS: frozenset[str] = ga.VALID_GEAR_ATTR_SUFFIX_TAGS


def split_gear_profile(profile: str) -> tuple[str, str, frozenset[str]]:
    """Separate ``base`` preset, optional ring mana suffix, and orthogonal ``+attr`` suffix modifiers."""
    return ga.split_gear_profile_with_attrs(
        profile,
        valid_ring_tags=VALID_RING_MANA_TAGS,
        valid_attr_tags=VALID_GEAR_ATTR_SUFFIX_TAGS,
    )


def split_ring_profile(profile: str) -> tuple[str, str]:
    """Separate the ring mana suffix from the rest of the equipment preset."""
    base, rings, _attrs = split_gear_profile(profile)
    return base, rings


def ring_mana_suffix(tier: str, leech: bool) -> tuple[str, tuple[float]]:
    # mods_json/Rings.json: T2 ManaLeech `of the Parched` (5-5.9%) / T1 `of the Arid` (6-6.9%);
    # T2 ManaRegen `of Euphoria` (50-59%) / T1 `of Nirvana` (60-69%). Late allows 0 T1 (T2 max).
    if tier in ("early", "mid", "late"):
        return ("of the Parched", (5.5,)) if leech else ("of Euphoria", (56.0,))
    if leech:
        return "of the Arid", (6.7,)
    return "of Nirvana", (67.0,)


VALID_GEAR_SUFFIX_PROFILES: tuple[str, ...] = (
    "int_body",
    "balanced",
    "helm_crit",
    "helm_ruin",
    "mana_leech_ring",
    "mana_leech_gloves",
    "helm_crit_leech",
    "dual_leech_regen",
)
VALID_RUNE_PROFILES: tuple[str, ...] = (
    "default",
    "fenumus",
    "sirrius",
    "life_runes",
    "saqawal_fenumus",
    "phys_iron",
    "budget_ele",
    "flow",
)


def build_dagger_loadout(
    tier: str,
    use_solar_amulet: bool = False,
    anoint_name: str = "Celestial Concoction",
    early_lv75: bool = False,
    use_hinekora: bool = True,
    ring2_nirvana: bool = True,
    weapon_style: str = "phys",
    weapon_base: str | None = None,
    gear_suffix_profile: str = "balanced",
    *,
    amulet_mode: str | None = None,
    rune_profile: str = "default",
    mageblood_preset: str = "crit_res",
    use_weapon_set_2: bool | None = None,
    oh_weapon_base: str | None = None,
    is_ci: bool = False,
) -> list[LiteralItem]:
    """Build a PoE2 1.0 Invoker Dagger loadout enforcing ``core.roll_policy`` and Zero Expedition Boons (``-45%`` Ele Res).

    Supports independent amulet selection (``amulet_mode``: ``"hinekora"`` / ``"solar"`` / ``"amber"``),
    gear affix swaps including Mana Leech vs Mana Regen (``gear_suffix_profile``), rune swaps
    (``rune_profile``), Chase Mageblood legacy presets, and Weapon Set I vs Set II parity.
    """
    norm_tier = "early" if (early_lv75 or tier == "early") else tier.strip().lower()
    if norm_tier not in rp.TIERS:
        raise ValueError(f"Unknown Invoker tier {tier!r}; expected one of {rp.TIERS}")
    gprof, rings, attr_tags = split_gear_profile((gear_suffix_profile or "balanced").strip().lower())
    if gprof not in VALID_GEAR_SUFFIX_PROFILES:
        raise ValueError(f"Unknown gear_suffix_profile {gear_suffix_profile!r}")
    rprof = (rune_profile or "default").strip().lower()
    if rprof not in VALID_RUNE_PROFILES:
        raise ValueError(f"Unknown rune_profile {rune_profile!r}")

    is_early = norm_tier == "early"
    is_mid = norm_tier == "mid"
    is_chase = norm_tier == "chase"

    if amulet_mode is not None:
        am_mode = amulet_mode.strip().lower()
        if am_mode not in ("hinekora", "solar", "amber", "lapis", "stellar"):
            raise ValueError(f"Unknown amulet_mode {amulet_mode!r}")
        if is_early and am_mode == "hinekora":
            am_mode = "amber"
        eff_solar = am_mode == "solar"
        eff_hinekora = am_mode == "hinekora"
    else:
        eff_solar = bool(use_solar_amulet)
        eff_hinekora = bool(use_hinekora and not eff_solar and not is_early)
        am_mode = "solar" if eff_solar else ("hinekora" if eff_hinekora else "amber")

    items: list[LiteralItem] = []

    # 1. Dual-Wield Daggers (supports optional asymmetric off-hand base via `oh_weapon_base`)
    w_base, w_pairs, w_specs = _dagger_specs(
        norm_tier,
        weapon_style,
        weapon_base=weapon_base,
        use_weapon_set_2=use_weapon_set_2,
        rune_profile=rprof,
    )
    if oh_weapon_base is not None and (
        oh_weapon_base not in EXTRA_DAGGER_BASES
        and (oh_weapon_base not in im.BASES or im.BASES[oh_weapon_base].item_class != "Daggers")
    ):
        raise ValueError(f"Unknown dagger base for oh_weapon_base: {oh_weapon_base!r}")
    eff_oh_base = oh_weapon_base if oh_weapon_base is not None else w_base
    for wslot, wname, waug in w_pairs:
        slot_base = w_base if wslot in ("Weapon1", "Weapon2") else eff_oh_base
        core_w_base = slot_base if slot_base in im.BASES else "Honed Dagger"
        it = build_rare_dagger_item(wslot, wname, core_w_base, "Daggers", w_specs, [waug], tier=norm_tier)
        if slot_base in EXTRA_DAGGER_BASES:
            eb = EXTRA_DAGGER_BASES[slot_base]
            loc = _recompute_extra_dagger_local(it, eb)
            it = dataclasses.replace(
                it,
                base_name=slot_base,
                ilvl=max(int(it.ilvl), int(eb["req_lv"])),
                req_lv=int(eb["req_lv"]),
                req_dex=int(eb["req_dex"]),
                req_int=int(eb["req_int"]),
                implicit_lines_override=tuple(eb["implicit_lines"]),
                computed_local=loc,
            )
        items.append(it)

    # 2. Body Armour: Assassin Garb (285 EV / 87 ES, Req Lv 73)
    if is_early:
        # Early generic survival only: <= 3 mods, 0 T1, <= 1 T2, zero Res/Attr/Spirit
        body_specs = [
            ("Eidolon's", (105.0, 33.0)),  # T3 flat EV/ES
            ("Unreal", (85.0,)),  # T3 %EV/ES
            ("Phantom's", (25.0, 9.0, 29.0)),  # T3 hybrid EV/ES
        ]
        body_augs = ["Greater Iron Rune (EV/ES)", "Greater Iron Rune (EV/ES)"]
    elif is_mid:
        # Mid generic survival only: <= 3 mods, 0 T1, <= 2 T2, zero Res/Attr/Spirit
        body_specs = [
            ("Apparition's", (125.0, 38.0)),  # T2 (#1)
            ("Illusory", (94.0,)),  # T2 (#2)
            ("Phantom's", (27.0, 9.0, 30.0)),  # T3
        ]
        body_augs = (
            ["Greater Iron Rune (EV/ES)", "Greater Iron Rune (EV/ES)"]
            if rprof == "budget_ele"
            else ["Perfect Iron Rune (EV/ES)", "Perfect Iron Rune (EV/ES)"]
        )
    elif not is_chase:
        # Late: max 5 mods, 0 T1 (all T2), clamped <= 0.70
        body_specs = [
            ("Apparition's", (130.0, 40.0)),  # T2
            ("Illusory", (96.0,)),  # T2
            ("of Magma", (39.0,)),  # T2 Fire
            ("of the Ice", (39.0,)),  # T2 Cold
            ("of Exile", (22.0,)),  # T2 Chaos
        ]
        body_augs = (
            ["Greater Iron Rune (EV/ES)", "Greater Iron Rune (EV/ES)"]
            if rprof == "budget_ele"
            else ["Perfect Iron Rune (EV/ES)", "Perfect Iron Rune (EV/ES)"]
        )
    else:
        body_specs = [
            ("Banshee's", (156.0, 47.0)),  # T1 (#1)
            ("Incorporeal", (107.0,)),  # T1 (#2)
            ("Rogue's", (38.0, 12.0, 38.0)),  # T2-high
            ("of Magma", (40.0,)),  # T2 Fire
            ("of the Savant", (30.0,)) if (gprof == "int_body" or "int_body" in attr_tags) else ("of the Ice", (40.0,)),
            ("of Exile", (23.0,)),  # T2 Chaos
        ]
        body_augs = ["Perfect Iron Rune (EV/ES)", "Perfect Iron Rune (EV/ES)"]
    if is_ci:
        _ci_body_light = ("of the Maelstrom", (33.0,)) if (is_early or is_mid) else ("of the Lightning", (39.0,))
        body_specs = [(_ci_body_light if nm in ("of Exile", "of Expulsion") else (nm, vals)) for nm, vals in body_specs]
    items.append(
        build_rare_dagger_item(
            "BodyArmour1",
            "Starter Assassin Garb" if is_early else "Eclipse Garb",
            "Assassin Garb",
            "Body_Armours_dex_int",
            body_specs,
            body_augs,
            tier=norm_tier,
        )
    )

    # 3. Helmet: Kamasan Tiara (Early Lv75) or Ancestral Tiara (Mid/Late/Chase)
    h_base = "Kamasan Tiara" if is_early else "Ancestral Tiara"
    _want_helm_crit = gprof in ("helm_crit", "helm_crit_leech")
    if is_early:
        # Early generic survival only: <= 3 mods, 0 T1, <= 1 T2, zero Res/Crit
        helm_specs = [
            ("Pulsing", (46.0,)),  # T3 flat ES
            ("Indomitable", (86.0,)),  # T2 %ES (1 T2)
            ("Virile", (130.0,)),  # T3 Life
        ]
        helm_augs = ["Greater Iron Rune (EV/ES)"]
    elif is_mid:
        # Mid generic survival only: <= 3 mods, 0 T1, <= 2 T2, zero Res/Crit
        helm_specs = [
            ("Blazing", (56.0,)),  # T2 flat ES (#1)
            ("Indomitable", (87.0,)),  # T2 %ES (#2)
            ("Virile", (132.0,)),  # T3 Life
        ]
        helm_augs = ["Greater Iron Rune (EV/ES)"] if rprof == "budget_ele" else ["Perfect Iron Rune (EV/ES)"]
    elif not is_chase:
        # Late: max 5 mods, 0 T1 (all T2), clamped <= 0.70
        if _want_helm_crit or gprof == "helm_ruin":
            helm_specs = [
                ("Blazing", (58.0,)),  # T2 flat ES
                ("Indomitable", (88.0,)),  # T2 %ES
                ("Athlete's", (152.0,)),  # T2 Life
                ("of Calamity", (28.0,)),  # T2 Crit
                ("of the Lightning", (39.0,)),  # T2 Light
            ]
        else:
            helm_specs = [
                ("Blazing", (58.0,)),  # T2 flat ES
                ("Indomitable", (88.0,)),  # T2 %ES
                ("Athlete's", (152.0,)),  # T2 Life
                ("of the Lightning", (39.0,)),  # T2 Light
                ("of the Ice", (39.0,)),  # T2 Cold
            ]
        helm_augs = ["Greater Iron Rune (EV/ES)"] if rprof == "budget_ele" else ["Perfect Iron Rune (EV/ES)"]
    else:
        if gprof == "helm_ruin":
            helm_specs = [
                ("Blazing", (58.0,)),  # T2-high flat ES (keeps <= 2 T1 cap!)
                ("Unassailable", (98.0,)),  # T1 %ES (#1)
                ("Exarch's", (37.0, 40.0)),  # T2 hybrid ES/Life
                ("of Ruin", (33.0,)),  # T1 Crit (#2)
                (
                    "of the Lightning",
                    (40.0,),
                ),  # T2 Light Res (keeps +30 Int on 0-req Ring1 -> frees 6 INT travel nodes!)
                ("of Exile", (23.0,)),  # T2 Chaos
            ]
        elif _want_helm_crit:
            helm_specs = [
                ("Dazzling", (70.0,)),  # T1 flat ES (#1)
                ("Unassailable", (98.0,)),  # T1 %ES (#2)
                ("Exarch's", (37.0, 40.0)),  # T2 hybrid ES/Life
                ("of Calamity", (29.0,)),  # T2 Crit
                (
                    "of the Lightning",
                    (40.0,),
                ),  # T2 Light Res (keeps +30 Int on 0-req Ring1 -> frees 6 INT travel nodes!)
                ("of Exile", (23.0,)),  # T2 Chaos
            ]
        else:
            helm_specs = [
                ("Dazzling", (70.0,)),  # T1 flat ES (#1)
                ("Unassailable", (98.0,)),  # T1 %ES (#2)
                ("Exarch's", (37.0, 40.0)),  # T2 hybrid ES/Life
                ("of Calamity", (29.0,)),  # T2 Crit
                ("of the Lightning", (40.0,)),  # T2 Light (Int moved to 0-req Rings -> 0 self-equip Int spike!)
                ("of Exile", (23.0,)),  # T2 Chaos
            ]
        helm_augs = ["Perfect Iron Rune (EV/ES)"]
    if is_ci:
        _helm_ci_map = {
            "Virile": ("Celestial", (30.0, 24.0)),  # T3 hybrid %ES/Mana
            "Athlete's": ("Heavenly", (36.0, 30.0)),  # T2 hybrid %ES/Mana
            "Exarch's": ("Heavenly", (37.0, 31.0)),  # T2 hybrid %ES/Mana (no dead Life)
            "of Expulsion": ("of the Volcano", (33.0,)) if (is_early or is_mid) else ("of the Savant", (29.0,)),
            "of Exile": ("of the Volcano", (34.0,)) if (is_early or is_mid) else ("of the Virtuoso", (32.0,)),
        }
        helm_specs = [_helm_ci_map.get(nm, (nm, vals)) for nm, vals in helm_specs]
    items.append(
        build_rare_dagger_item(
            "Helm1",
            "Starter Tiara" if is_early else "Shadow Crown",
            h_base,
            "Helmets_int",
            helm_specs,
            helm_augs,
            tier=norm_tier,
        )
    )

    # 4. War Wraps match Secured Wraps' defenses and are available before level 80.
    g_base = "War Wraps" if is_early else "Secured Wraps"
    _gloves_mana_leech = rings == "glove_leech" or gprof in ("mana_leech_gloves", "dual_leech_regen")
    _ring2_leech = gprof in ("mana_leech_ring", "helm_crit_leech") or (not ring2_nirvana and not is_early)
    _uses_phys_leech = (
        _gloves_mana_leech
        or _ring2_leech
        or rings in ("leech", "double_leech", "glove_leech")
        or gprof in ("mana_leech_ring", "mana_leech_gloves", "helm_crit_leech", "dual_leech_regen")
    )
    _ele_flat_acc = (weapon_style == "triple_ele") and (not _uses_phys_leech)

    def _glove_s3(
        default_crit: tuple[str, tuple[float, ...]], leech_spec: tuple[str, tuple[float, ...]]
    ) -> tuple[str, tuple[float, ...]]:
        if _gloves_mana_leech:
            return leech_spec
        if "int_gloves" in attr_tags:
            return ("of the Sage", (27.0,)) if is_early else ("of the Savant", (30.0,))
        if "dex_gloves" in attr_tags:
            return ("of the Lynx", (27.0,)) if is_early else ("of the Jaguar", (30.0,))
        if "str_gloves" in attr_tags:
            return ("of the Goliath", (27.0,)) if is_early else ("of the Leviathan", (30.0,))
        return default_crit

    if is_early:
        # Early generic survival only: <= 3 mods, zero flat dmg / +Melee / AS / Crit / Leech / Attr / Res
        glove_specs = [
            ("Evanescent", (75.0,)),  # T3 %EV/ES
            ("Rotund", (112.0,)),  # T3 Life
        ]
        glove_augs = ["Greater Body Rune"]
    elif is_mid:
        # Mid generic survival only: <= 3 mods, 0 T1, <= 2 T2, zero offensive/sustain/attr/res mods
        glove_specs = [
            ("Unreal", (86.0,)),  # T2 %EV/ES (#1)
            ("Virile", (132.0,)),  # T2 Life (#2)
        ]
        glove_augs = (
            ["Idol of Sirrius"]
            if rprof == "sirrius"
            else (["Perfect Body Rune"] if rprof == "life_runes" else ["Rune of Renown"])
        )
    elif not is_chase:
        # Late: max 5 mods, 0 T1 (all T2), clamped <= 0.70
        gl_s3 = _glove_s3(("of Calamity", (28.0,)), ("of the Drought", (7.5,)))
        gl_p1 = ("Discharging", (2.0, 54.0)) if _ele_flat_acc else ("Tempered", (14.0, 23.0))  # T2 Light vs T2 Phys
        glove_specs = [
            gl_p1,
            ("Unreal", (88.0,)),  # T2 %EV/ES
            ("of Combat", ()),  # T2 +1 Melee (0 T1!)
            ("of Mastery", (13.0,)),  # T2 AS
            gl_s3,  # T2 Mana Leech, Attr, or T2 Crit
        ]
        glove_augs = (
            ["Idol of Sirrius"]
            if rprof == "sirrius"
            else (["Perfect Body Rune"] if rprof == "life_runes" else ["Rune of Renown"])
        )
    else:
        gl_s3 = _glove_s3(("of Calamity", (29.0,)), ("of the Drought", (7.8,)))
        gl_p1 = (
            ("Discharging", (3.0, 56.0)) if _ele_flat_acc else ("Tempered", (15.0, 26.0))
        )  # T2-high Light vs T2-high Phys
        glove_specs = [
            gl_p1,
            ("Unreal", (90.0,)),  # T2-high %EV/ES
            ("Virile", (138.0,)),  # T2-high Life
            ("of Dueling", ()),  # T1 +2 Melee (#1)
            ("of Renown", (16.0,)),  # T1 AS (#2)
            gl_s3,  # T2-high Mana Leech or T2-high Crit (obeys <=2 T1 cap!)
        ]
        glove_augs = (
            ["Idol of Sirrius"]
            if rprof == "sirrius"
            else (["Perfect Body Rune"] if rprof == "life_runes" else ["Rune of Renown"])
        )
    if is_ci:
        _gl_ci_map = {
            "Rotund": ("Nymph's", (28.0, 12.0)),  # T3 flat EV/ES
            "Virile": ("Sylph's", (56.0 if not is_chase else 59.0, 19.0 if not is_chase else 20.0)),  # T2 flat EV/ES
        }
        glove_specs = [_gl_ci_map.get(nm, (nm, vals)) for nm, vals in glove_specs]
        if is_early or is_mid:
            glove_specs = [
                (("of the Maelstrom", (33.0,)) if nm == "of Expulsion" else (nm, vals)) for nm, vals in glove_specs
            ]
        glove_augs = [
            (
                "Greater Iron Rune (EV/ES)"
                if a == "Greater Body Rune"
                else ("Perfect Iron Rune (EV/ES)" if a == "Perfect Body Rune" else a)
            )
            for a in glove_augs
        ]
    items.append(
        build_rare_dagger_item(
            "Gloves1",
            "Starter Wraps" if is_early else "Nightfall Wraps",
            g_base,
            "Gloves_dex_int",
            glove_specs,
            glove_augs,
            tier=norm_tier,
        )
    )

    # 5. Use the highest available EV/ES boots at the tier's level.
    b_base = "Quickslip Shoes" if is_early else "Daggerfoot Shoes"
    if is_early:
        # Early generic survival only: <= 3 mods, 0 T1, <= 1 T2, zero Res
        boot_specs = [
            ("Cheetah's", ()),  # T2 30% MS (1 T2)
            ("Evanescent", (75.0,)),  # T3 %EV/ES
            ("Rotund", (112.0,)),  # T3 Life
        ]
        boot_augs = ["Greater Body Rune"]
    elif is_mid:
        # Mid generic survival only: <= 3 mods, 0 T1, <= 2 T2, zero Res
        boot_specs = [
            ("Cheetah's", ()),  # T2 30% MS (#1)
            ("Unreal", (86.0,)),  # T2 %EV/ES (#2)
            ("Rotund", (112.0,)),  # T3 Life
        ]
        boot_augs = ["Perfect Body Rune"] if rprof == "life_runes" else ["Farrul's Rune of the Chase"]
    elif not is_chase:
        # Late: max 5 mods, 0 T1 (all T2), clamped <= 0.70
        boot_specs = [
            ("Cheetah's", ()),  # T2 30% MS
            ("Unreal", (88.0,)),  # T2 %EV/ES
            ("of Magma", (39.0,)),  # T2 Fire
            ("of the Ice", (39.0,)),  # T2 Cold
            ("of the Lightning", (39.0,)),  # T2 Light
        ]
        boot_augs = ["Perfect Body Rune"] if rprof == "life_runes" else ["Farrul's Rune of the Chase"]
    else:
        boot_specs = [
            ("Hellion's", ()),  # T1 35% MS (#1)
            ("Unreal", (90.0,)),  # T2-high %EV/ES
            ("Virile", (138.0,)),  # T2-high Life
            ("of Magma", (40.0,)),  # T2 Fire (Dex moved to 0-req Ring2 -> 0 self-equip Dex spike!)
            ("of Haast", (45.0,)) if (gprof == "int_body" or "int_body" in attr_tags) else ("of the Ice", (40.0,)),
            ("of the Lightning", (40.0,)),  # T2 Light
        ]
        boot_augs = ["Perfect Body Rune"] if rprof == "life_runes" else ["Farrul's Rune of the Chase"]
    if is_ci:
        _bt_ci_map = {
            "Rotund": ("Nymph's", (28.0, 12.0)),  # T3 flat EV/ES
            "Virile": ("Sylph's", (56.0 if not is_chase else 59.0, 19.0 if not is_chase else 20.0)),  # T2 flat EV/ES
        }
        boot_specs = [_bt_ci_map.get(nm, (nm, vals)) for nm, vals in boot_specs]
        boot_augs = [
            (
                "Greater Iron Rune (EV/ES)"
                if a == "Greater Body Rune"
                else ("Perfect Iron Rune (EV/ES)" if a == "Perfect Body Rune" else a)
            )
            for a in boot_augs
        ]
    items.append(
        build_rare_dagger_item(
            "Boots1",
            "Starter Shoes" if is_early else "Phantom Stride",
            b_base,
            "Boots_dex_int",
            boot_specs,
            boot_augs,
            tier=norm_tier,
        )
    )

    # 6. Amulet: Starter Rare (Early) / Hinekora's Sight / Rare Solar, Amber, Lapis, or Stellar
    _rare_am_base = ga.resolve_attribute_amulet_base(am_mode, default="Amber Amulet", allow_solar=True)
    if is_early:
        if eff_solar:
            am_base, am_name = "Solar Amulet", "Starter Solar Pendant"
        else:
            am_base = _rare_am_base
            am_name = f"Starter {am_base.split()[0]} Pendant"
        # Early generic survival only: <= 3 mods, zero +Melee, Mana Regen, Spirit explicit, Attr, Res
        am_specs = [
            *(() if is_ci else (("Robust", (90.0,)),)),  # T4 Life (omitted on CI)
            ("Dazzling", (64.0,)),  # T3 flat ES
            ("Dauntless", (35.0,)),  # T3 %ES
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
                tier=norm_tier,
            )
        )
    elif eff_hinekora:
        # PoE2 1.0 Hinekora's Sight (`Hinekoras_Sight.txt:52-77`): Req Lv 24, Chase Acc/EV <= 900, Inevitable Crit!
        items.append(
            im.make_hinekoras_sight(
                norm_tier,
                anoint_node=_resolve_anoint_node(anoint_name) or "54425",
                anoint_name=anoint_name,
                slot="Amulet1",
            )
        )
    else:
        if eff_solar:
            am_base, am_name = "Solar Amulet", "Solar Pendant"
            am_p1 = ("Countess'", (49.0,)) if is_chase else ("Marchioness'", (44.0,))  # T2 Spirit on Late (0 T1!)
        else:
            am_base = _rare_am_base
            _am_pfx = "Vesper" if am_base == "Amber Amulet" else am_base.split()[0]
            am_name = f"Mid {_am_pfx} Pendant" if is_mid else f"{_am_pfx} Pendant"
            am_p1 = (
                ("Marchioness'", (44.0 if not is_chase else 45.0,))  # T2 Spirit (CI)
                if is_ci
                else ("Virile", (134.0 if is_mid else 138.0,))  # T2 Life
            )
        am_s3_end = ("of the Savant", (30.0,)) if "int_amulet" in attr_tags else ("of Ferocity", (34.0,))
        if is_mid:
            # Mid generic survival only: <= 3 mods, 0 T1, <= 2 T2, zero +Melee/Crit/Spirit-explicit/Attr/Res
            am_specs = [
                *(() if is_ci else (("Rotund", (112.0,)),)),  # T3 Life (omitted on CI)
                ("Scintillating", (74.0,)),  # T2 ES (#1)
                ("Indomitable", (41.0,)),  # T2 %ES (#2)
            ]
        elif not is_chase:
            # Late: max 5 mods, 0 T1 (all T2), clamped <= 0.70; T2 All Ele Res caps 75/75/75 cleanly across all 3 ascendancies
            am_specs = [
                am_p1,
                ("Scintillating", (76.0,)),  # T2 ES
                ("Indomitable", (42.0,)),  # T2 %ES
                ("of Dueling", ()),  # T2 +2 Melee (0 T1!)
                ("of the Rainbow", (15.0,)),  # T2 All Ele Res (15-16%, clamped <=0.70)
            ]
        else:
            am_specs = [
                am_p1,
                ("Scintillating", (78.0,)),  # T2-high ES
                ("Indomitable", (44.0,)),  # T2-high %ES
                ("of Battle", ()),  # T1 +3 Melee
                ("of Ruin" if eff_solar else "of Unmaking", (34.0 if eff_solar else 38.0,)),  # <= 2 T1
                am_s3_end,  # T2-high +30 Int or T2-high CritDmg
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
                tier=norm_tier,
            )
        )

    # 7. Rings: Generic survival on Early/Mid; build-specific <=5 T2 on Late; <=6 (<=2 T1) on Chase.
    _ring_needs_res = gprof in ("helm_crit", "helm_ruin", "helm_crit_leech")
    _want_int_ring = "int_ring" in attr_tags
    if is_early:
        # Early generic survival only: <= 3 mods, zero flat attack dmg, mana regen, mana leech, attributes, res
        r1_specs = [
            ("Robust", (90.0,)),  # T3 Life
            ("Mazarine", (142.0,)),  # T3 Mana
        ]
        r2_specs = [
            ("Robust", (90.0,)),  # T3 Life
            ("Mazarine", (142.0,)),  # T3 Mana
        ]
    elif is_mid:
        # Mid generic survival only: <= 3 mods, 0 T1, <= 2 T2, zero flat attack dmg, mana regen, mana leech, attributes, res
        r1_specs = [
            ("Rotund", (112.0,)),  # T2 Life (#1)
            ("Mazarine", (142.0,)),  # T3 Mana
        ]
        r2_specs = [
            ("Rotund", (112.0,)),  # T2 Life (#1)
            ("Mazarine", (142.0,)),  # T3 Mana
        ]
    elif not is_chase:
        # Late: max 5 mods, 0 T1 (all T2), clamped <= 0.70
        _r_p1_l = ("Discharging", (2.0, 54.0)) if _ele_flat_acc else ("Tempered", (14.0, 24.0))  # T2 Light vs T2 Phys
        r1_s3_late = ("of the Ice", (39.0,)) if (_want_int_ring and _ring_needs_res) else ("of the Jaguar", (29.0,))
        r1_specs = [
            _r_p1_l,
            ("Rotund", (114.0,)),  # T2 Life
            ring_mana_suffix(norm_tier, False),  # T2 ManaRegen (0 T1!)
            ("of the Savant", (29.0,)),  # T2 Int
            r1_s3_late,  # T2 Cold or T2 Dex
        ]
        r2_mana_suf = ring_mana_suffix(norm_tier, _ring2_leech)
        r2_s2 = ("of the Ice", (39.0,)) if (_ring_needs_res and not _want_int_ring) else ("of the Savant", (29.0,))
        r2_specs = [
            _r_p1_l,
            ("Rotund", (114.0,)),  # T2 Life
            r2_mana_suf,  # T2 Mana Leech or T2 ManaRegen (0 T1!)
            r2_s2,  # T2 Cold or T2 Int
            ("of Exile", (22.0,)),  # T2 Chaos
        ]
    else:
        # Chase Helmet always carries T2 Lightning Res across all profiles, so 0-req Ring1 always keeps +30 Int!
        _r_p1_c = (
            ("Electrocuting", (3.0, 68.0)) if _ele_flat_acc else ("Flaring", (17.0, 29.0))
        )  # T1 Light (#1) vs T1 Phys (#1)
        r1_s3 = ("of the Savant", (30.0,))
        r1_specs = [
            _r_p1_c,
            ("Rotund", (118.0,)),  # T2-high Life
            ("Blue", (162.0,)),  # T2-high Mana
            ring_mana_suffix(norm_tier, False),  # T1 ManaRegen (#2)
            ("of the Leviathan", (30.0,)),  # T2-high Str (0-req Ring!)
            r1_s3,  # T2-high Int (0-req Ring -> avoids burning 6+ INT travel nodes!)
        ]
        r2_mana_suf = ring_mana_suffix(norm_tier, _ring2_leech)
        r2_s2_chase = ("of the Savant", (30.0,)) if _want_int_ring else ("of the Jaguar", (30.0,))
        r2_specs = [
            _r_p1_c,
            ("Rotund", (118.0,)),  # T2-high Life
            ("Blue", (162.0,)),  # T2-high Mana
            r2_mana_suf,  # T1 (#2)
            r2_s2_chase,  # T2-high Int (+60 INT total on 0-req Rings!) or T2-high Dex
            ("of Exile", (23.0,)),  # T2-high Chaos
        ]
    if rings and not (is_early or is_mid):
        _rm_idx = 2 if not is_chase else 3
        if rings == "double_leech":
            r1_specs[_rm_idx] = ring_mana_suffix(norm_tier, True)
        r2_specs[_rm_idx] = ring_mana_suffix(norm_tier, rings in ("leech", "double_leech"))
    r2_base = "Amethyst Ring"
    if is_ci:
        if is_early or is_mid:
            _ring_ci_map = {
                "Robust": ("Cobalt", (118.0,)),  # T4 Mana (no flat attack dmg!)
                "Rotund": ("Cobalt", (118.0,)),
                "of Expulsion": ("of the Kaleidoscope", (10.0,)),  # T3 All Ele Res
            }
            # Avoid duplicate IncreasedMana family when Mazarine is already present
            r1_specs = [x for x in r1_specs if x[0] not in ("Robust", "Rotund")]
            r2_specs = [x for x in r2_specs if x[0] not in ("Robust", "Rotund")]
            r1_specs = [_ring_ci_map.get(nm, (nm, vals)) for nm, vals in r1_specs]
            r2_specs = [_ring_ci_map.get(nm, (nm, vals)) for nm, vals in r2_specs]
        else:
            _ring_ci_map = {
                "Robust": ("Glaciated", (14.0, 23.0)),  # T3 flat Cold
                "Rotund": ("Polar", (18.0 if not is_chase else 19.0, 28.0 if not is_chase else 29.0)),  # T2 flat Cold
                "of Expulsion": ("of the Kaleidoscope", (10.0,)),  # T3 All Ele Res
                "of Exile": ("of Variegation", (13.0,)),  # T2 All Ele Res
            }
            r1_specs = [_ring_ci_map.get(nm, (nm, vals)) for nm, vals in r1_specs]
            r2_specs = [_ring_ci_map.get(nm, (nm, vals)) for nm, vals in r2_specs]
        r2_base = "Prismatic Ring"
    items.append(
        build_rare_dagger_item("Ring1", "Gale Loop", "Prismatic Ring", "Rings", r1_specs, [], quality=0, tier=norm_tier)
    )
    items.append(
        build_rare_dagger_item("Ring2", "Void Band", r2_base, "Rings", r2_specs, [], quality=0, tier=norm_tier)
    )

    # 8. Belt: Heavy Belt (Early/Mid/Late) / PoE2 1.0 Mageblood (Chase ONLY, <=40% dup / <=2 charms)
    if is_chase:
        mb_preset = (
            mageblood_preset if mageblood_preset in ("crit_res", "speed_res", "crit_speed", "ev_es") else "crit_res"
        )
        items.append(im.make_mageblood("chase", duplicate_effect=40, charm_slots=2, preset=mb_preset, slot="Belt1"))  # type: ignore[arg-type]
    elif is_early:
        # Early generic survival only: <= 3 mods, zero +STR or Res suffixes
        items.append(
            build_rare_dagger_item(
                "Belt1",
                "Starter Heavy Belt",
                "Heavy Belt",
                "Belts",
                [
                    ("Enveloped", (240.0,)) if is_ci else ("Virile", (130.0,)),  # T3 Armour (CI) or T3 Life
                    ("Opalescent", (86.0,)),  # T3 Mana
                ],
                [],
                quality=0,
                tier=norm_tier,
            )
        )
    elif is_mid:
        # Mid generic survival only: <= 3 mods, 0 T1, <= 2 T2, zero +STR or Res suffixes
        items.append(
            build_rare_dagger_item(
                "Belt1",
                "Mid Shadow Sash",
                "Heavy Belt",
                "Belts",
                [
                    ("Gentian", (96.0,)) if is_ci else ("Athlete's", (150.0,)),  # T2 Mana (CI) or T2 Life (#1)
                    ("Enveloped", (240.0,)),  # T3 Armour
                ],
                [],
                quality=0,
                tier=norm_tier,
            )
        )
    else:
        # Late: max 5 mods (2P/3S), 0 T1 (all T2), clamped <= 0.70 (includes T2 Chaos Res unless CI)
        belt_late_specs = [
            ("Gentian", (98.0,)) if is_ci else ("Athlete's", (152.0,)),  # T2 Mana (CI) or T2 Life (0 T1!)
            ("Abating", (282.0,)),  # T2 Armour (2nd prefix)
            ("of Magma", (39.0,)),  # T2 Fire
            ("of the Lightning", (39.0,)),  # T2 Light
            ("of the Ice", (39.0,)) if is_ci else ("of Exile", (22.0,)),  # T2 Cold (CI) or T2 Chaos
        ]
        items.append(
            build_rare_dagger_item(
                "Belt1",
                "Shadow Sash",
                "Heavy Belt",
                "Belts",
                belt_late_specs,
                [],
                quality=0,
                tier=norm_tier,
            )
        )

    # 9. Placeholder Jewels (overridden by optimizer custom_jewels when present; obeys <=3 mods & roll_policy)
    for j_idx in (1, 2):
        if is_early:
            jspecs = [("Shimmering", (12.0,)), ("of Potency", (12.0,))]
        elif is_mid:
            jspecs = [("Shimmering", (13.0,)), ("Blasting", (5.0,)), ("of Potency", (13.0,))]
        elif not is_chase:
            jspecs = [("Shimmering", (14.0,)), ("Blasting", (5.0,)), ("of Potency", (14.0,))]
        else:
            jspecs = [("Shimmering", (16.0,)), ("Blasting", (6.0,)), ("of Potency", (16.0,))]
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
                notes="Chase Prism of Belief (+2/+3 Shadow Assault)",
            )
        )
    return items


def aggregate_dagger_loadout(
    items: Sequence[LiteralItem],
    *,
    lead_me_through_grace: bool = False,
) -> dict[str, object]:
    """Aggregate Dual-Wield Dagger loadout via ``core.item_model.aggregate_loadout``."""
    has_ws1 = any(it.slot in ("Weapon1", "Offhand1") for it in items)
    ws = 1 if has_ws1 else 2
    _base_aliases = {
        "Sapphire Ring": "Ring",
        "Mail Belt": "Heavy Belt",
        "Fists of Stone": "Furtive Wraps",
        "Frayed Shoes": "Quickslip Shoes",
        "Trimmed Greaves": "Quickslip Shoes",
        "Smuggler Coat": "Ascetic Garb",
        "Featherweight Boots": "Quickslip Shoes",
        "Jade Amulet": "Amber Amulet",
        "Azure Amulet": "Amber Amulet",
        "Portent Amulet": "Amber Amulet",
        "Lament Amulet": "Amber Amulet",
        "Absent Amulet": "Amber Amulet",
        "Winged Dagger": "Honed Dagger",
    }
    core_items = [
        dataclasses.replace(it, base_name="Honed Dagger")
        if it.base_name in EXTRA_DAGGER_BASES
        else (dataclasses.replace(it, base_name=_base_aliases[it.base_name]) if it.base_name in _base_aliases else it)
        for it in items
    ]
    agg_core = im.aggregate_loadout(core_items, weapon_set=ws, lead_me_through_grace=lead_me_through_grace)

    mh = next(it for it in items if it.slot in ("Weapon1", "Weapon2"))
    oh = next(it for it in items if it.slot in ("Offhand1", "Offhand2"))

    slot_attr_reqs: list[dict[str, int | str]] = []
    for it in items:
        if it.base_name in _base_aliases:
            r_s, r_d, r_i = int(it.req_str), int(it.req_dex), int(it.req_int)
        else:
            base = im.BASES.get(it.base_name)
            if base is not None:
                r_s = int(it.req_str) if it.req_str else int(base.req_str)
                r_d = int(it.req_dex) if it.req_dex else int(base.req_dex)
                r_i = int(it.req_int) if it.req_int else int(base.req_int)
            elif it.base_name in EXTRA_DAGGER_BASES:
                eb = EXTRA_DAGGER_BASES[it.base_name]
                r_s, r_d, r_i = 0, int(eb["req_dex"]), int(eb["req_int"])
            else:
                continue
        slot_attr_reqs.append(
            {
                "slot": it.slot,
                "name": it.name,
                "base_name": it.base_name,
                "req_lv": int(it.req_lv),
                "req_str": r_s,
                "req_dex": r_d,
                "req_int": r_i,
                "give_str": int(it.computed_global.get("str", 0.0)),
                "give_dex": int(it.computed_global.get("dex", 0.0)),
                "give_int": int(it.computed_global.get("int", 0.0)),
            }
        )

    return {
        "weapon_base": mh.base_name,
        "oh_weapon_base": oh.base_name,
        "is_dw": agg_core.is_dual_wield,
        "weapon_phys_min": agg_core.weapon_phys_min,
        "weapon_phys_max": agg_core.weapon_phys_max,
        "weapon_cold_min": agg_core.weapon_cold_min,
        "weapon_cold_max": agg_core.weapon_cold_max,
        "weapon_fire_min": agg_core.weapon_fire_min,
        "weapon_fire_max": agg_core.weapon_fire_max,
        "weapon_light_min": agg_core.weapon_light_min,
        "weapon_light_max": agg_core.weapon_light_max,
        "weapon_chaos_min": agg_core.weapon_chaos_min,
        "weapon_chaos_max": agg_core.weapon_chaos_max,
        "weapon_aps": agg_core.weapon_aps,
        "weapon_crit": agg_core.weapon_crit,
        "weapon_pdps": agg_core.weapon_pdps,
        "weapon_edps": agg_core.weapon_edps,
        "weapon_accuracy": agg_core.global_stats.get("flat_acc", 0.0),
        "body_local_armour": agg_core.body_local_armour,
        "body_local_evasion": agg_core.body_local_evasion,
        "body_local_es": agg_core.body_local_es,
        "helm_local_es": agg_core.helm_local_es,
        "shield_block": agg_core.shield_block,
        "gear_local_armour": agg_core.gear_local_armour,
        "gear_local_evasion": agg_core.gear_local_evasion,
        "gear_local_es": agg_core.gear_local_es,
        "gear_ms_pen": agg_core.gear_ms_pen,
        "req_str": agg_core.req_str,
        "req_dex": agg_core.req_dex,
        "req_int": agg_core.req_int,
        "global": dict(agg_core.global_stats),
        "mh_local": dict(mh.computed_local),
        "oh_local": dict(oh.computed_local),
        "has_lunaris_ambush": mh.base_name in ("Crescent Dagger", "Moon Dagger")
        or oh.base_name in ("Crescent Dagger", "Moon Dagger"),
        "has_lucky_ambush": mh.base_name in ("Ornate Knife", "Engraved Knife")
        or oh.base_name in ("Ornate Knife", "Engraved Knife"),
        # `Daggers.txt:121-126`: Midnight Dirk — "Ambushing Hits with this weapon inflict Bleeding".
        "has_ambush_bleed_hands": (1 if mh.base_name == "Midnight Dirk" else 0)
        + (1 if oh.base_name == "Midnight Dirk" else 0),
        "slot_attr_reqs": slot_attr_reqs,
        "equipment_spirit": agg_core.equipment_spirit,
        "stripped_equipment_spirit": agg_core.stripped_equipment_spirit,
        "inevitable_attack_crits": agg_core.inevitable_attack_crits,
        "cannot_be_blinded": agg_core.cannot_be_blinded,
        "laviangas_spirits_base_mps": agg_core.laviangas_spirits_base_mps,
        "core_agg": agg_core,
    }


# ---------------------------------------------------------------------------
# Priority-1 Campaign Act 1–6 Item Tables & Single-Source Loadout Builder
# Verified directly against PoB2 `Data/Bases/{dagger,amulet,ring,body,helmet,gloves,boots,belt,flask}.lua`
# and `data/poe2db_1.0/mods_json/{Daggers,Amulets,Rings,Gloves_dex_int}.json`.
# ---------------------------------------------------------------------------

CAMPAIGN_DAGGER_BASES: dict[str, dict] = {
    "Simple Dagger": {
        "req_lv": 10,
        "req_dex": 15,
        "req_int": 11,
        "phys_min": 6.0,
        "phys_max": 14.0,
        "cold_min": 0.0,
        "cold_max": 0.0,
        "light_min": 0.0,
        "light_max": 0.0,
        "crit": 15.0,
        "aps": 1.90,
        "implicits": (),
        "global_imp": {},
    },
    "Crone Knife": {
        "req_lv": 5,
        "req_dex": 9,
        "req_int": 8,
        "phys_min": 4.0,
        "phys_max": 9.0,
        "cold_min": 1.0,
        "cold_max": 3.0,
        "light_min": 0.0,
        "light_max": 0.0,
        "crit": 17.0,
        "aps": 1.80,
        "implicits": (),
        "global_imp": {},
    },
    "Skinning Knife": {
        "req_lv": 16,
        "req_dex": 21,
        "req_int": 16,
        "phys_min": 8.0,
        "phys_max": 21.0,
        "cold_min": 0.0,
        "cold_max": 0.0,
        "light_min": 0.0,
        "light_max": 0.0,
        "crit": 14.0,
        "aps": 1.70,
        "implicits": ("Gain 10 Life per enemy killed",),
        "global_imp": {"life_on_kill": 10.0},
    },
    "Moon Dagger": {
        "req_lv": 20,
        "req_dex": 25,
        "req_int": 19,
        "phys_min": 9.0,
        "phys_max": 20.0,
        "cold_min": 0.0,
        "cold_max": 0.0,
        "light_min": 0.0,
        "light_max": 0.0,
        "crit": 15.0,
        "aps": 1.80,
        "implicits": ("Ambushing Strikes are Lunaris Boosted",),
        "global_imp": {},
    },
    "Engraved Knife": {
        "req_lv": 27,
        "req_dex": 33,
        "req_int": 24,
        "phys_min": 8.0,
        "phys_max": 33.0,
        "cold_min": 0.0,
        "cold_max": 0.0,
        "light_min": 0.0,
        "light_max": 0.0,
        "crit": 15.0,
        "aps": 1.60,
        "implicits": ("Damage of Ambushing Hits with this weapon is Lucky",),
        "global_imp": {},
    },
    "Obsidian Dagger": {
        "req_lv": 33,
        "req_dex": 39,
        "req_int": 29,
        "phys_min": 10.0,
        "phys_max": 29.0,
        "cold_min": 0.0,
        "cold_max": 0.0,
        "light_min": 0.0,
        "light_max": 0.0,
        "crit": 16.0,
        "aps": 1.80,
        "implicits": ("Ambushing Hits with this weapon inflict Bleeding",),
        "global_imp": {"ambush_bleed": 1.0},
    },
    "Bloodletting Dagger": {
        "req_lv": 39,
        "req_dex": 46,
        "req_int": 33,
        "phys_min": 13.0,
        "phys_max": 34.0,
        "cold_min": 0.0,
        "cold_max": 0.0,
        "light_min": 0.0,
        "light_max": 0.0,
        "crit": 15.0,
        "aps": 1.70,
        "implicits": ("Ambushing Hits with this Weapon inflict Corrupted Blood on Hit equal to 29% of Damage dealt",),
        "global_imp": {"ambush_corrupted_blood_pct": 29.0},
    },
    "Mail Breaker": {
        "req_lv": 45,
        "req_dex": 52,
        "req_int": 37,
        "phys_min": 17.0,
        "phys_max": 35.0,
        "cold_min": 0.0,
        "cold_max": 0.0,
        "light_min": 0.0,
        "light_max": 0.0,
        "crit": 15.0,
        "aps": 1.80,
        "implicits": ("Ambushing Hits with this weapon Break 450 Armour",),
        "global_imp": {"ambush_armour_break": 450.0},
    },
    "Phantom Kris": {
        "req_lv": 49,
        "req_dex": 57,
        "req_int": 40,
        "phys_min": 14.0,
        "phys_max": 43.0,
        "cold_min": 0.0,
        "cold_max": 0.0,
        "light_min": 0.0,
        "light_max": 0.0,
        "crit": 15.0,
        "aps": 1.75,
        "implicits": ("+6 to Maximum Darkness",),
        "global_imp": {"max_darkness": 6.0},
    },
    "Parrying Dagger": {
        "req_lv": 54,
        "req_dex": 62,
        "req_int": 44,
        "phys_min": 14.0,
        "phys_max": 49.0,
        "cold_min": 0.0,
        "cold_max": 0.0,
        "light_min": 0.0,
        "light_max": 0.0,
        "crit": 15.0,
        "aps": 1.80,
        "implicits": ("Grants Skill: Parry",),
        "global_imp": {},
    },
    "Charged Dirk": {
        "req_lv": 58,
        "req_dex": 66,
        "req_int": 47,
        "phys_min": 9.0,
        "phys_max": 49.0,
        "cold_min": 0.0,
        "cold_max": 0.0,
        "light_min": 3.0,
        "light_max": 21.0,
        "crit": 15.0,
        "aps": 1.70,
        "implicits": ("Impales inflicted with this Weapon are Electrified",),
        "global_imp": {"electrified_impales": 1.0},
    },
    "Cinquedea": {
        "req_lv": 61,
        "req_dex": 69,
        "req_int": 49,
        "phys_min": 15.0,
        "phys_max": 45.0,
        "cold_min": 0.0,
        "cold_max": 0.0,
        "light_min": 0.0,
        "light_max": 0.0,
        "crit": 15.0,
        "aps": 1.75,
        "implicits": ("Extracts an additional Impale on Hit",),
        "global_imp": {"extra_impale_extract": 1.0},
    },
}

_PREFERRED_CAMPAIGN_DAGGERS: dict[int, tuple[str, ...]] = {
    1: ("Simple Dagger", "Crone Knife"),
    2: ("Engraved Knife", "Moon Dagger", "Skinning Knife"),
    3: ("Obsidian Dagger", "Bloodletting Dagger", "Moon Dagger", "Engraved Knife"),
    4: ("Phantom Kris", "Mail Breaker", "Moon Dagger"),
    5: ("Parrying Dagger", "Charged Dirk", "Phantom Kris"),
    6: ("Cinquedea", "Charged Dirk", "Parrying Dagger", "Phantom Kris"),
}

# Exact Priority-1 amulet bases (`Data/Bases/amulet.lua`, attribute bases sourced from `core.gear_attributes`)
CAMPAIGN_AMULET_BASES: dict[str, dict] = {
    "Azure Amulet": {
        "req_lv": 0,
        "imp_line": "25% increased Mana Regeneration Rate",
        "stats": {"mana_regen_pct": 25.0},
    },
    **{
        spec.base_name: {
            "req_lv": spec.req_lv,
            "imp_line": spec.implicit_line(),
            "stats": spec.implicit_effects(),
        }
        for spec in (
            ga.ATTRIBUTE_AMULET_BASES["amber"],
            ga.ATTRIBUTE_AMULET_BASES["jade"],
            ga.ATTRIBUTE_AMULET_BASES["lapis"],
        )
    },
    "Lunar Amulet": {"req_lv": 14, "imp_line": "+25 to maximum Energy Shield", "stats": {"flat_es": 25.0}},
    "Stellar Amulet": {
        "req_lv": ga.ATTRIBUTE_AMULET_BASES["stellar"].req_lv,
        "imp_line": ga.ATTRIBUTE_AMULET_BASES["stellar"].implicit_line(),
        "stats": ga.ATTRIBUTE_AMULET_BASES["stellar"].implicit_effects(),
    },
    "Solar Amulet": {"req_lv": 30, "imp_line": "+13 to Spirit", "stats": {"spirit": 13.0}},
}

CAMPAIGN_ACCESSORY_PROFILES: tuple[str, ...] = (
    "attr_life",
    "mana_sustain",
    "flat_ele_dmg",
    "phys_leech",
    "spirit_amulet",
)

# Exact Priority-1 Life & Mana Flasks by Act (`Data/Bases/flask.lua`)
CAMPAIGN_MANA_FLASKS: dict[int, dict] = {
    1: {
        "life_base": "Greater Life Flask",
        "mana_base": "Greater Mana Flask",
        "req_lv": 10,
        "mana_amount": 90.0,
        "duration_s": 2.5,
        "charges_used": 10,
        "charges_max": 70,
    },
    2: {
        "life_base": "Giant Life Flask",
        "mana_base": "Giant Mana Flask",
        "req_lv": 23,
        "mana_amount": 165.0,
        "duration_s": 3.5,
        "charges_used": 10,
        "charges_max": 75,
    },
    3: {
        "life_base": "Gargantuan Life Flask",
        "mana_base": "Gargantuan Mana Flask",
        "req_lv": 40,
        "mana_amount": 185.0,
        "duration_s": 2.0,
        "charges_used": 10,
        "charges_max": 75,
    },
    4: {
        "life_base": "Transcendent Life Flask",
        "mana_base": "Transcendent Mana Flask",
        "req_lv": 50,
        "mana_amount": 285.0,
        "duration_s": 3.5,
        "charges_used": 10,
        "charges_max": 75,
    },
    5: {
        "life_base": "Ultimate Life Flask",
        "mana_base": "Ultimate Mana Flask",
        "req_lv": 60,
        "mana_amount": 310.0,
        "duration_s": 3.0,
        "charges_used": 10,
        "charges_max": 75,
    },
    6: {
        "life_base": "Ultimate Life Flask",
        "mana_base": "Ultimate Mana Flask",
        "req_lv": 60,
        "mana_amount": 310.0,
        "duration_s": 3.0,
        "charges_used": 10,
        "charges_max": 75,
    },
}

# Priority-1 PoE2 1.0 campaign item-level cap per Act (strictly derived from `rp.CAMPAIGN_ACT_MAX_AREA_LEVEL`
# and capped at each Act's character level so every drop/craft base and affix is 100% area-level legal).
_CAMPAIGN_ACT_CHAR_LV: dict[int, int] = {1: 16, 2: 28, 3: 44, 4: 54, 5: 60, 6: 65}
CAMPAIGN_ACT_ILVL: dict[int, int] = {
    act: min(_CAMPAIGN_ACT_CHAR_LV[act], rp.CAMPAIGN_ACT_MAX_AREA_LEVEL[act]) for act in range(1, 7)
}

# Exact Priority-1 EV/ES leveling armour bases (`Data/Bases/{body,helmet,gloves,boots}.lua`).
# Explicit affix lines and values are NEVER hardcoded — they are resolved live from `data/poe2db_1.0/mods_json/`
# via `_pick_campaign_affix` at `ilvl <= CAMPAIGN_ACT_ILVL[act]` and `roll_frac <= 0.50`.
_CAMPAIGN_ARMOUR_BY_ACT: dict[int, dict[str, dict]] = {
    1: {
        "body": {
            "base": "Waxed Jacket",
            "req_lv": 11,
            "req_dex": 13,
            "req_int": 13,
            "ev": 53.0,
            "es": 25.0,
        },
        "helm": {
            "base": "Face Mask",
            "req_lv": 10,
            "req_dex": 10,
            "req_int": 10,
            "ev": 32.0,
            "es": 16.0,
        },
        "gloves": {
            "base": "Gauze Wraps",
            "req_lv": 0,
            "req_dex": 6,
            "req_int": 6,
            "ev": 9.0,
            "es": 6.0,
        },
        "boots": {
            "base": "Frayed Shoes",
            "req_lv": 5,
            "req_dex": 7,
            "req_int": 7,
            "ev": 15.0,
            "es": 10.0,
        },
    },
    2: {
        "body": {
            "base": "Marabout Garb",
            "req_lv": 16,
            "req_dex": 17,
            "req_int": 17,
            "ev": 71.0,
            "es": 30.0,
        },
        "helm": {
            "base": "Hooded Mask",
            "req_lv": 16,
            "req_dex": 15,
            "req_int": 15,
            "ev": 46.0,
            "es": 19.0,
        },
        "gloves": {
            "base": "Linen Wraps",
            "req_lv": 16,
            "req_dex": 13,
            "req_int": 13,
            "ev": 23.0,
            "es": 10.0,
        },
        "boots": {
            "base": "Threaded Shoes",
            "req_lv": 16,
            "req_dex": 14,
            "req_int": 14,
            "ev": 35.0,
            "es": 15.0,
        },
    },
    3: {
        "body": {
            "base": "Anchorite Garb",
            "req_lv": 33,
            "req_dex": 31,
            "req_int": 31,
            "ev": 132.0,
            "es": 46.0,
        },
        "helm": {
            "base": "Tribal Mask",
            "req_lv": 33,
            "req_dex": 27,
            "req_int": 27,
            "ev": 87.0,
            "es": 30.0,
        },
        "gloves": {
            "base": "Spiral Wraps",
            "req_lv": 33,
            "req_dex": 24,
            "req_int": 24,
            "ev": 43.0,
            "es": 15.0,
        },
        "boots": {
            "base": "Hunting Shoes",
            "req_lv": 33,
            "req_dex": 26,
            "req_int": 26,
            "ev": 65.0,
            "es": 22.0,
        },
    },
    4: {
        "body": {
            "base": "Scoundrel Jacket",
            "req_lv": 45,
            "req_dex": 41,
            "req_int": 41,
            "ev": 176.0,
            "es": 57.0,
        },
        "helm": {
            "base": "Solid Mask",
            "req_lv": 45,
            "req_dex": 36,
            "req_int": 36,
            "ev": 115.0,
            "es": 37.0,
        },
        "gloves": {
            "base": "Buckled Wraps",
            "req_lv": 45,
            "req_dex": 32,
            "req_int": 32,
            "ev": 58.0,
            "es": 19.0,
        },
        "boots": {
            "base": "Steelpoint Shoes",
            "req_lv": 45,
            "req_dex": 34,
            "req_int": 34,
            "ev": 86.0,
            "es": 28.0,
        },
    },
    5: {
        "body": {
            "base": "Clandestine Jacket",
            "req_lv": 54,
            "req_dex": 48,
            "req_int": 48,
            "ev": 208.0,
            "es": 65.0,
        },
        "helm": {
            "base": "Shaded Mask",
            "req_lv": 54,
            "req_dex": 42,
            "req_int": 42,
            "ev": 137.0,
            "es": 43.0,
        },
        "gloves": {
            "base": "Furtive Wraps",
            "req_lv": 54,
            "req_dex": 37,
            "req_int": 37,
            "ev": 68.0,
            "es": 21.0,
        },
        "boots": {
            "base": "Velour Shoes",
            "req_lv": 54,
            "req_dex": 40,
            "req_int": 40,
            "ev": 102.0,
            "es": 32.0,
        },
    },
    6: {
        "body": {
            "base": "Reckoner Jacket",
            "req_lv": 61,
            "req_dex": 62,
            "req_int": 62,
            "ev": 234.0,
            "es": 72.0,
            "implicits": ("Gain 1 Tailwind when you enter Stealth",),
        },
        "helm": {
            "base": "Death Mask",
            "req_lv": 61,
            "req_dex": 48,
            "req_int": 48,
            "ev": 153.0,
            "es": 47.0,
        },
        "gloves": {
            "base": "Utility Wraps",
            "req_lv": 61,
            "req_dex": 42,
            "req_int": 42,
            "ev": 77.0,
            "es": 24.0,
        },
        "boots": {
            "base": "Bladed Shoes",
            "req_lv": 61,
            "req_dex": 45,
            "req_int": 45,
            "ev": 115.0,
            "es": 35.0,
        },
    },
}


@functools.lru_cache(maxsize=256)
def _pick_campaign_affix(
    table: str,
    *,
    max_lv: int,
    family: str,
    gen: str = "P",
    must_contain: str = "",
    exclude_contain: str = "",
    roll_frac: float = 0.50,
    step_down: int = 0,
) -> tuple[im.ValidatedAffix, tuple[tuple[float, float], ...]]:
    """Resolve one PoE2DB `mods_json` campaign affix with `req_level <= max_lv` and roll strictly `<= 0.50`."""
    tbl = im.load_mod_table(table)
    gen_id = "1" if gen == "P" else "2"
    cands: list[tuple[int, str, dict]] = []
    for mname, entry in tbl.items():
        if str(entry.get("ModGenerationTypeID")) != gen_id:
            continue
        mlv = int(entry.get("Level", 999))
        if mlv > int(max_lv):
            continue
        fams = tuple(entry.get("ModFamilyList") or ())
        if fams != (family,):
            continue
        txt = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", str(entry.get("str", "")))).strip()
        if must_contain and must_contain.lower() not in txt.lower():
            continue
        if exclude_contain and exclude_contain.lower() in txt.lower():
            continue
        cands.append((mlv, mname, entry))
    if not cands:
        raise ValueError(f"No legal campaign affix in {table}.json for family={family!r} at max_lv={max_lv}")
    cands.sort(key=lambda x: (-x[0], x[1]))
    _, mname, entry = cands[min(len(cands) - 1, max(0, int(step_down)))]
    raw_html = str(entry.get("str", ""))
    ranges = tuple(rp.parse_rare_mod_ranges(raw_html))
    raw_vals: list[float] = []
    for lo, hi in ranges:
        v = lo + (hi - lo) * float(roll_frac)
        if float(lo).is_integer() and float(hi).is_integer():
            raw_vals.append(float(math.floor(v + 1e-9)))
        else:
            raw_vals.append(round(math.floor(v * 10.0 + 1e-9) / 10.0, 1))
    clamped = rp.clamp_rare_affix_values(raw_html, raw_vals, "campaign")
    aff = im.make_affix(table, mname, clamped)
    if aff.level > int(max_lv):
        raise ValueError(f"{table}.{mname} requires ilvl {aff.level} > {max_lv}")
    return aff, ranges


def _campaign_dagger_affixes_for(
    stage_num: int, wstyle: str
) -> list[tuple[im.ValidatedAffix, tuple[tuple[float, float], ...]]]:
    """Generate 2 generic damage dagger affixes directly from `Daggers.json` at `ilvl <= CAMPAIGN_ACT_ILVL[act]`."""
    ilvl = int(CAMPAIGN_ACT_ILVL[stage_num])
    if wstyle == "phys":
        return [
            _pick_campaign_affix(
                "Daggers",
                max_lv=ilvl,
                family="LocalPhysicalDamagePercent",
                must_contain="% increased Physical Damage",
                exclude_contain="Accuracy",
                roll_frac=0.50,
                step_down=0,
            ),
            _pick_campaign_affix(
                "Daggers",
                max_lv=ilvl,
                family="PhysicalDamage",
                must_contain="Physical Damage",
                roll_frac=0.50,
                step_down=0,
            ),
        ]
    second_fam = "PhysicalDamage" if stage_num <= 2 else ("LightningDamage" if stage_num in (3, 5) else "FireDamage")
    return [
        _pick_campaign_affix("Daggers", max_lv=ilvl, family="ColdDamage", roll_frac=0.50, step_down=0),
        _pick_campaign_affix("Daggers", max_lv=ilvl, family=second_fam, roll_frac=0.50, step_down=0),
    ]


# Keep the default dagger first for callers without an explicit base. Earlier
# bases and attribute amulets remain craftable at later campaign item levels.
CAMPAIGN_DAGGER_OPTIONS_BY_ACT: dict[int, tuple[str, ...]] = {}
CAMPAIGN_AMULET_OPTIONS_BY_ACT: dict[int, tuple[str, ...]] = {}
for _act, _preferred in _PREFERRED_CAMPAIGN_DAGGERS.items():
    _level = CAMPAIGN_ACT_ILVL[_act]
    CAMPAIGN_DAGGER_OPTIONS_BY_ACT[_act] = _preferred + tuple(
        name for name, base in CAMPAIGN_DAGGER_BASES.items() if name not in _preferred and base["req_lv"] <= _level
    )
    CAMPAIGN_AMULET_OPTIONS_BY_ACT[_act] = tuple(
        name for name, base in CAMPAIGN_AMULET_BASES.items() if base["req_lv"] <= _level
    )


def build_campaign_dagger_loadout(
    stage_num: int,
    *,
    dagger_base: str | None = None,
    weapon_style: str = "ele",
    amulet_base: str | None = None,
    accessory_profile: str = "attr_life",
) -> tuple[list[LiteralItem], dict]:
    """Build exact Priority-1 exportable ``LiteralItem`` campaign gear for Act ``stage_num`` (1–6).

    Every single explicit rare affix is resolved directly from ``data/poe2db_1.0/mods_json/`` via
    ``core.item_model`` at ``ilvl <= CAMPAIGN_ACT_ILVL[stage_num] <= CAMPAIGN_ACT_MAX_AREA_LEVEL[stage_num]``
    and within-tier roll strictly ``<= 0.50``, with strictly generic survival affixes on non-weapons.
    Used identically by BOTH ``sim.eval_campaign_stage_build`` and ``builder.generate_pob2_xml`` so
    simulated campaign stats and exported PoB2 XML / ``.build`` items match 1-to-1.
    """
    if stage_num not in (1, 2, 3, 4, 5, 6):
        raise ValueError(f"stage_num must be 1..6, got {stage_num!r}")
    wstyle = weapon_style if weapon_style in ("ele", "phys") else "ele"
    base_profile, rings = split_ring_profile(accessory_profile)
    aprofile = base_profile if base_profile in CAMPAIGN_ACCESSORY_PROFILES else "attr_life"
    if rings and (
        stage_num == 1 or rings == "glove_leech" or aprofile not in ("flat_ele_dmg", "mana_sustain", "spirit_amulet")
    ):
        raise ValueError("Campaign ring mana swap needs ilvl 21 and an existing regeneration suffix")
    if stage_num == 1 and aprofile == "phys_leech":
        # Ring/Gloves physical mana leech requires ilvl 21 (`Rings.json: of the Parched`) -> illegal in Act 1 (ilvl 15)!
        aprofile = "attr_life"

    act_area_cap = int(rp.CAMPAIGN_ACT_MAX_AREA_LEVEL[stage_num])
    ilvl = min(int(CAMPAIGN_ACT_ILVL[stage_num]), act_area_cap)
    # Realistic campaign density: Act 1 uses highest available low-level tier (Lv2/Lv6 <= 15);
    # Acts 2-6 step down 1 tier on armour/accessory Life & %EV/ES (matching MAA `arm_step=1`).
    surv_step = 0 if stage_num == 1 else 1

    legal_dags = CAMPAIGN_DAGGER_OPTIONS_BY_ACT[stage_num]
    eff_dag = dagger_base if (dagger_base in legal_dags) else legal_dags[0]
    db = CAMPAIGN_DAGGER_BASES[eff_dag]
    dag_aff_pairs = _campaign_dagger_affixes_for(stage_num, wstyle)
    dag_affs = [a for a, _ in dag_aff_pairs]
    dag_lines = [a.text for a in dag_affs]
    dag_ranges_vals = [(a.mod_name, list(rngs), list(a.values)) for a, rngs in dag_aff_pairs]

    legal_ams = CAMPAIGN_AMULET_OPTIONS_BY_ACT[stage_num]
    default_am = "Lunar Amulet"
    eff_am = amulet_base if (amulet_base in legal_ams) else default_am
    amb = CAMPAIGN_AMULET_BASES[eff_am]

    # Exact PoB2 `Item.lua:2681-2735` local weapon computation derived directly from parsed `mods_json` affixes
    loc_d: dict[str, float] = {}
    glob_d: dict[str, float] = {}
    for ln in dag_lines:
        im.parse_mod_line(ln, True, False, loc_d, glob_d)
    p_mult = 1.0 + float(loc_d.get("phys_pct", 0.0)) / 100.0
    p_lo = float(round((db["phys_min"] + loc_d.get("phys_min", 0.0)) * p_mult))
    p_hi = float(round((db["phys_max"] + loc_d.get("phys_max", 0.0)) * p_mult))
    c_lo = float(db["cold_min"] + loc_d.get("cold_min", 0.0))
    c_hi = float(db["cold_max"] + loc_d.get("cold_max", 0.0))
    f_lo = float(loc_d.get("fire_min", 0.0))
    f_hi = float(loc_d.get("fire_max", 0.0))
    l_lo = float(db["light_min"] + loc_d.get("light_min", 0.0))
    l_hi = float(db["light_max"] + loc_d.get("light_max", 0.0))
    w_aps = round(float(db["aps"]) * (1.0 + float(loc_d.get("aps_pct", 0.0)) / 100.0), 4)
    w_crit = float(db["crit"])
    dag_local = {
        "phys_min": p_lo,
        "phys_max": p_hi,
        "cold_min": c_lo,
        "cold_max": c_hi,
        "fire_min": f_lo,
        "fire_max": f_hi,
        "light_min": l_lo,
        "light_max": l_hi,
        "chaos_min": 0.0,
        "chaos_max": 0.0,
        "aps": w_aps,
        "crit": w_crit,
    }
    dag_global = dict(db["global_imp"])
    items: list[LiteralItem] = []
    item_ranges_by_slot: dict[str, list[tuple[str, list[tuple[float, float]], list[float]]]] = {}
    for slot_k, lbl in (("Weapon1", "Main Hand"), ("Offhand1", "Off Hand")):
        items.append(
            LiteralItem(
                slot=slot_k,
                rarity="Rare",
                name=f"Act {stage_num} {eff_dag}",
                base_name=eff_dag,
                ilvl=ilvl,
                quality=0,
                affixes=[],
                unique_lines=list(dag_lines),
                computed_local=dict(dag_local),
                computed_global=dict(dag_global),
                req_lv=int(db["req_lv"]),
                req_str=0,
                req_dex=int(db["req_dex"]),
                req_int=int(db["req_int"]),
                implicit_lines_override=tuple(db["implicits"]),
                notes=f"Campaign Act {stage_num} ({wstyle}) {lbl}",
            )
        )
        item_ranges_by_slot[slot_k] = dag_ranges_vals

    # EV/ES leveling armour (Body, Helm, Gloves, Boots) — strictly generic survival only per `core.roll_policy`,
    # generated directly from `data/poe2db_1.0/mods_json/` at `ilvl <= CAMPAIGN_ACT_ILVL[stage_num]`, `roll_frac=0.50`.
    arm_cfg = _CAMPAIGN_ARMOUR_BY_ACT[stage_num]
    arm_tables = {
        "body": ("Body_Armours_dex_int", "Body_Armours_dex_int"),
        "helm": ("Body_Armours_dex_int", "Helmets_int"),
        "gloves": ("Gloves_dex_int", "Gloves_dex_int"),
        "boots": ("Boots_dex_int", "Boots_dex_int"),
    }
    for key, slot_k, title in (
        ("body", "BodyArmour1", f"Act {stage_num} Leveling Garb"),
        ("helm", "Helm1", f"Act {stage_num} Leveling Mask"),
        ("gloves", "Gloves1", f"Act {stage_num} Leveling Wraps"),
        ("boots", "Boots1", f"Act {stage_num} Leveling Shoes"),
    ):
        ac = arm_cfg[key]
        def_tbl, life_tbl = arm_tables[key]
        arm_pairs: list[tuple[im.ValidatedAffix, tuple[tuple[float, float], ...]]] = []
        if key == "boots":
            arm_pairs.append(
                _pick_campaign_affix(
                    "Boots_dex_int",
                    max_lv=ilvl,
                    family="MovementVelocity",
                    roll_frac=0.50,
                    step_down=0,
                )
            )
        arm_pairs.append(
            _pick_campaign_affix(
                def_tbl,
                max_lv=ilvl,
                family="DefencesPercent",
                must_contain="Evasion and Energy Shield",
                roll_frac=0.50,
                step_down=surv_step,
            )
        )
        arm_pairs.append(
            _pick_campaign_affix(
                life_tbl,
                max_lv=ilvl,
                family="IncreasedLife",
                must_contain="to maximum Life",
                exclude_contain="%",
                roll_frac=0.50,
                step_down=surv_step,
            )
        )
        arm_affs = [a for a, _ in arm_pairs]
        loc_a: dict[str, float] = {}
        glob_a: dict[str, float] = {}
        for a in arm_affs:
            im.parse_mod_line(a.text, False, True, loc_a, glob_a)
        ev_mult = 1.0 + float(loc_a.get("ev_pct", 0.0)) / 100.0
        es_mult = 1.0 + float(loc_a.get("es_pct", 0.0)) / 100.0
        loc_ev = float(round(ac["ev"] * ev_mult))
        loc_es = float(round(ac["es"] * es_mult))
        gstats: dict[str, float] = {"flat_life": float(glob_a.get("flat_life", 0.0))}
        if key == "boots":
            gstats["move_speed"] = float(glob_a.get("inc_ms", 0.0))
        items.append(
            LiteralItem(
                slot=slot_k,
                rarity="Rare",
                name=title,
                base_name=ac["base"],
                ilvl=ilvl,
                quality=0,
                affixes=arm_affs,
                unique_lines=[],
                computed_local={"evasion": loc_ev, "es": loc_es, "armour": 0.0},
                computed_global=gstats,
                req_lv=int(ac["req_lv"]),
                req_str=0,
                req_dex=int(ac["req_dex"]),
                req_int=int(ac["req_int"]),
                implicit_lines_override=tuple(ac.get("implicits", ())),
            )
        )
        item_ranges_by_slot[slot_k] = [(a.mod_name, list(rngs), list(a.values)) for a, rngs in arm_pairs]

    # Amulet — strictly generic survival only (Life + Mana from `Amulets.json` at `ilvl <= CAMPAIGN_ACT_ILVL[act]`)
    am_pairs = [
        _pick_campaign_affix(
            "Amulets",
            max_lv=ilvl,
            family="IncreasedLife",
            must_contain="to maximum Life",
            exclude_contain="%",
            roll_frac=0.50,
            step_down=surv_step,
        ),
        _pick_campaign_affix(
            "Amulets",
            max_lv=ilvl,
            family="IncreasedMana",
            must_contain="to maximum Mana",
            exclude_contain="%",
            roll_frac=0.50,
            step_down=0,
        ),
    ]
    am_affs = [a for a, _ in am_pairs]
    am_g: dict[str, float] = dict(amb["stats"])
    for a in am_affs:
        im.parse_mod_line(a.text, False, False, {}, am_g)
    items.append(
        LiteralItem(
            slot="Amulet1",
            rarity="Rare",
            name=f"Act {stage_num} Leveling Amulet",
            base_name=eff_am,
            ilvl=ilvl,
            quality=0,
            affixes=am_affs,
            unique_lines=[],
            computed_local={},
            computed_global=am_g,
            req_lv=int(amb["req_lv"]),
            req_str=0,
            req_dex=0,
            req_int=0,
            implicit_lines_override=(amb["imp_line"],),
        )
    )
    item_ranges_by_slot["Amulet1"] = [(a.mod_name, list(rngs), list(a.values)) for a, rngs in am_pairs]

    # Ring 1 & Ring 2 — strictly generic survival only (Life + Mana from `Rings.json` at `ilvl <= CAMPAIGN_ACT_ILVL[act]`)
    # Act 1 (Area Lv 1-15) uses Ruby (Lv8) + Sapphire (Lv12); Topaz Ring (Lv16) unlocks Act 2+!
    ring_pairs = [
        _pick_campaign_affix(
            "Rings",
            max_lv=ilvl,
            family="IncreasedLife",
            must_contain="to maximum Life",
            exclude_contain="%",
            roll_frac=0.50,
            step_down=surv_step,
        ),
        _pick_campaign_affix(
            "Rings",
            max_lv=ilvl,
            family="IncreasedMana",
            must_contain="to maximum Mana",
            exclude_contain="%",
            roll_frac=0.50,
            step_down=0,
        ),
    ]
    ring_affs = [a for a, _ in ring_pairs]
    ring_rv = [(a.mod_name, list(rngs), list(a.values)) for a, rngs in ring_pairs]
    ring_slots = ("Ring1", "Ring2")
    for r_idx, r_slot in enumerate(ring_slots):
        if stage_num == 1:
            r_base = "Ruby Ring" if r_idx == 0 else "Sapphire Ring"
            r_res_k = "fire_res" if r_idx == 0 else "cold_res"
            r_res_lbl = "Fire" if r_idx == 0 else "Cold"
            r_req_lv = 8 if r_idx == 0 else 12
        else:
            r_base = "Sapphire Ring" if r_idx == 0 else "Topaz Ring"
            r_res_k = "cold_res" if r_idx == 0 else "light_res"
            r_res_lbl = "Cold" if r_idx == 0 else "Lightning"
            r_req_lv = 12 if r_idx == 0 else 16
        r_res_v = min(28, 20 + 2 * (stage_num - 1))
        r_imp = f"+{r_res_v}% to {r_res_lbl} Resistance"
        r_g: dict[str, float] = {r_res_k: float(r_res_v)}
        for a in ring_affs:
            im.parse_mod_line(a.text, False, False, {}, r_g)
        items.append(
            LiteralItem(
                slot=r_slot,
                rarity="Rare",
                name=f"Act {stage_num} Leveling Ring {r_idx + 1}",
                base_name=r_base,
                ilvl=ilvl,
                quality=0,
                affixes=list(ring_affs),
                unique_lines=[],
                computed_local={},
                computed_global=r_g,
                req_lv=r_req_lv,
                req_str=0,
                req_dex=0,
                req_int=0,
                implicit_lines_override=(r_imp,),
            )
        )
        item_ranges_by_slot[r_slot] = ring_rv

    # Belt — strictly generic survival only (Life from `Belts.json` at `ilvl <= CAMPAIGN_ACT_ILVL[act]`)
    belt_pairs = [
        _pick_campaign_affix(
            "Belts",
            max_lv=ilvl,
            family="IncreasedLife",
            must_contain="to maximum Life",
            exclude_contain="%",
            roll_frac=0.50,
            step_down=surv_step,
        )
    ]
    belt_affs = [a for a, _ in belt_pairs]
    b_base = "Linen Belt" if aprofile == "mana_sustain" else "Rawhide Belt"
    b_imps = (
        ("Has 1 Charm Slot", "35% increased Mana Recovery from Flasks")
        if aprofile == "mana_sustain"
        else ("Has 1 Charm Slot", "35% increased Life Recovery from Flasks")
    )
    b_g: dict[str, float] = {}
    for a in belt_affs:
        im.parse_mod_line(a.text, False, False, {}, b_g)
    if aprofile == "mana_sustain":
        b_g["flask_mana_rec_inc"] = 35.0
    items.append(
        LiteralItem(
            slot="Belt1",
            rarity="Rare",
            name=f"Act {stage_num} Leveling Belt",
            base_name=b_base,
            ilvl=ilvl,
            quality=0,
            affixes=belt_affs,
            unique_lines=[],
            computed_local={},
            computed_global=b_g,
            req_lv=0,
            req_str=0,
            req_dex=0,
            req_int=0,
            implicit_lines_override=b_imps,
        )
    )
    item_ranges_by_slot["Belt1"] = [(a.mod_name, list(rngs), list(a.values)) for a, rngs in belt_pairs]

    for it_c in items:
        if int(it_c.req_lv) > act_area_cap:
            raise ValueError(
                f"Campaign Act {stage_num} item {it_c.name} ({it_c.base_name}) requires Lv{it_c.req_lv} "
                f"> Act {stage_num} max area level {act_area_cap}"
            )
        if int(it_c.ilvl) > act_area_cap:
            raise ValueError(
                f"Campaign Act {stage_num} item {it_c.name} ilvl {it_c.ilvl} > Act {stage_num} max area level {act_area_cap}"
            )
        for af_c in it_c.affixes:
            if int(af_c.level) > int(it_c.ilvl):
                raise ValueError(
                    f"Campaign Act {stage_num} item {it_c.name} affix {af_c.mod_name} requires ilvl {af_c.level} > {it_c.ilvl}"
                )
        c_errs = rp.validate_rare_item_policy(
            "campaign",
            slot=it_c.slot,
            item_name=it_c.name,
            explicit_lines=it_c.all_explicit_lines(),
            affix_mod_count=len(it_c.all_explicit_lines()),
            affix_ranges_and_values=item_ranges_by_slot.get(it_c.slot, ()),
        )
        if c_errs:
            raise ValueError("; ".join(c_errs))

    flask_meta = dict(CAMPAIGN_MANA_FLASKS[stage_num])
    return items, {
        "stage": stage_num,
        "dagger_base": eff_dag,
        "weapon_style": wstyle,
        "amulet_base": eff_am,
        "accessory_profile": accessory_profile if rings else aprofile,
        "flask": flask_meta,
    }


def aggregate_campaign_loadout(
    items: Sequence[LiteralItem],
    *,
    lead_me_through_grace: bool = False,
) -> dict[str, object]:
    """Aggregate exact stats from campaign ``LiteralItem`` list (1-to-1 with PoB2 exported XML)."""
    mh = next(it for it in items if it.slot == "Weapon1")
    oh = next(it for it in items if it.slot == "Offhand1")
    body = next((it for it in items if it.slot == "BodyArmour1"), None)

    g: dict[str, float] = {}
    local_ev = 0.0
    local_es = 0.0
    local_ar = 0.0
    slot_attr_reqs: list[dict[str, int | str]] = []
    req_s = req_d = req_i = 0

    for it in items:
        for k, v in it.computed_global.items():
            g[k] = g.get(k, 0.0) + float(v)
        if it.slot not in ("Weapon1", "Offhand1", "Weapon2", "Offhand2"):
            local_ev += float(it.computed_local.get("evasion", 0.0))
            local_es += float(it.computed_local.get("es", 0.0))
            local_ar += float(it.computed_local.get("armour", 0.0))
        req_s = max(req_s, int(it.req_str))
        req_d = max(req_d, int(it.req_dex))
        req_i = max(req_i, int(it.req_int))
        slot_attr_reqs.append(
            {
                "slot": it.slot,
                "name": it.name,
                "base_name": it.base_name,
                "req_lv": int(it.req_lv),
                "req_str": int(it.req_str),
                "req_dex": int(it.req_dex),
                "req_int": int(it.req_int),
                "give_str": int(it.computed_global.get("str", 0.0)),
                "give_dex": int(it.computed_global.get("dex", 0.0)),
                "give_int": int(it.computed_global.get("int", 0.0)),
            }
        )

    body_ev = float(body.computed_local.get("evasion", 0.0)) if body else 0.0
    body_es = float(body.computed_local.get("es", 0.0)) if body else 0.0
    equip_spirit = round(g.get("spirit", 0.0))
    if lead_me_through_grace:
        # Priority-1 `data/reference/tree-1.0.0.json:169803-4` & PoB2 `TreeData/1_0/tree.lua:40372-40373`:
        # +1 Spirit per 20 Evasion Rating and +1 Spirit per 8 Energy Shield on equipped Body Armour.
        grace_spirit = int(body_ev // 20.0) + int(body_es // 8.0)
        stripped_spirit = equip_spirit
        eff_equip_spirit = 0
    else:
        grace_spirit = 0
        stripped_spirit = 0
        eff_equip_spirit = equip_spirit

    return {
        "weapon_base": mh.base_name,
        "mh_local": dict(mh.computed_local),
        "oh_local": dict(oh.computed_local),
        "weapon_aps": 0.5 * (float(mh.computed_local["aps"]) + float(oh.computed_local["aps"])),
        "weapon_crit": 0.5 * (float(mh.computed_local["crit"]) + float(oh.computed_local["crit"])),
        "gear_local_evasion": local_ev,
        "gear_local_es": local_es,
        "gear_local_armour": local_ar,
        "body_local_evasion": body_ev,
        "body_local_es": body_es,
        "global": g,
        "req_str": req_s,
        "req_dex": req_d,
        "req_int": req_i,
        "slot_attr_reqs": slot_attr_reqs,
        "equipment_spirit": eff_equip_spirit,
        "grace_body_spirit": grace_spirit,
        "stripped_equipment_spirit": stripped_spirit,
        "has_lunaris_ambush": mh.base_name == "Moon Dagger" or oh.base_name == "Moon Dagger",
        "has_lucky_ambush": mh.base_name == "Engraved Knife" or oh.base_name == "Engraved Knife",
    }
