"""Thin Invoker Dagger literal item builder wired directly to ``sebbuild_poe2.core.item_model``.

Replaces legacy ``maa_sword`` monkey-patching with centralized PoE2 1.0 bases, augments,
``core.roll_policy`` rare-tier & unique-roll enforcement, and ``core.item_model.aggregate_loadout``.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.core.item_model import AugmentDef, BaseItemDef, LiteralItem, build_unique

__all__ = [
    "ANOINT_IDS",
    "AugmentDef",
    "BaseItemDef",
    "LiteralItem",
    "aggregate_dagger_loadout",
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
    return im.build_rare(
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
            specs = [
                ("Blasting", (52.0, 82.0)),  # T3 Fire
                ("Discharging", (4.0, 130.0)),  # T3 Light
                ("Polar", (45.0, 70.0)),  # T3 Cold
                ("of Conflict", ()),  # T3 +2 Melee
                ("of Mastery", (12.0,)),  # T6 AS (realistic Early budget)
                ("of Calamity", (42.0,)),  # T3 Crit
            ]
        elif tier == "mid":
            w_aug_mh = "Perfect Iron Rune (Weapon)" if rprof == "phys_iron" else "Greater Glacial Rune (Weapon)"
            w_aug_oh = "Perfect Iron Rune (Weapon)" if rprof == "phys_iron" else "Jiquani's Soul Core of Severing"
            pairs = [
                (mh_slot, "Tempest Fang", w_aug_mh),
                (oh_slot, "Glacier Edge", w_aug_oh),
            ]
            specs = [
                ("Cremating", (72.0, 114.0)),  # T2 Fire
                ("Electrocuting", (5.0, 174.0)),  # T2 Light
                ("Entombing", (62.0, 94.0)),  # T2 Cold
                ("of Conflict", ()),  # T3 +2 Melee
                ("of Fame", (22.0,)),  # T3 AS
                ("of Ruin", (51.0,)),  # T2 Crit
            ]
        elif tier == "late":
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
                ("Cremating", (80.0, 124.0)),  # T2 Fire
                ("Electrocuting", (8.0, 188.0)),  # T2 Light
                ("Entombing", (66.0, 100.0)),  # T2 Cold
                ("of Battle", ()),  # T2 +3 Melee
                ("of Infamy", (24.0,)),  # T2 AS
                ("of Unmaking", (60.0,)),  # T1 Crit (1 T1)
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
            specs = [
                ("Cruel", (142.0,)),  # T3 %Phys
                ("Razor-sharp", (19.0, 34.0)),  # T3 Flat Phys
                ("Polar", (45.0, 70.0)),  # T3 Cold
                ("of Conflict", ()),  # T3 +2 Melee
                ("of Mastery", (12.0,)),  # T6 AS (realistic Early budget)
                ("of Calamity", (42.0,)),  # T3 Crit
            ]
        elif tier == "mid":
            w_aug_mh = "Perfect Iron Rune (Weapon)" if rprof == "phys_iron" else "Greater Iron Rune (Weapon)"
            w_aug_oh = "Perfect Iron Rune (Weapon)" if rprof == "phys_iron" else "Jiquani's Soul Core of Severing"
            pairs = [
                (mh_slot, "Lunar Fang", w_aug_mh),
                (oh_slot, "Shadow Edge", w_aug_oh),
            ]
            specs = [
                ("Cruel", (150.0,)),  # T3 %Phys
                ("Tempered", (25.0, 44.0)),  # T2 Flat Phys
                ("Polar", (48.0, 74.0)),  # T3 Cold
                ("of Conflict", ()),  # T3 +2 Melee
                ("of Fame", (22.0,)),  # T3 AS
                ("of Ruin", (51.0,)),  # T2 Crit
            ]
        elif tier == "late":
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
                ("Tyrannical", (164.0,)),  # T2 %Phys
                ("Tempered", (27.0, 47.0)),  # T2 Flat Phys
                ("Entombing", (64.0, 98.0)),  # T2 Cold
                ("of Battle", ()),  # T2 +3 Melee
                ("of Infamy", (24.0,)),  # T2 AS
                ("of Unmaking", (60.0,)),  # T1 Crit (1 T1)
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


VALID_GEAR_SUFFIX_PROFILES: tuple[str, ...] = (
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
) -> list[LiteralItem]:
    """Build a PoE2 1.0 Invoker Dagger loadout enforcing ``core.roll_policy`` and Zero Expedition Boons (``-45%`` Ele Res).

    Supports independent amulet selection (``amulet_mode``: ``"hinekora"`` / ``"solar"`` / ``"amber"``),
    gear affix swaps including Mana Leech vs Mana Regen (``gear_suffix_profile``), rune swaps
    (``rune_profile``), Chase Mageblood legacy presets, and Weapon Set I vs Set II parity.
    """
    norm_tier = "early" if (early_lv75 or tier == "early") else tier.strip().lower()
    if norm_tier not in rp.TIERS:
        raise ValueError(f"Unknown Invoker tier {tier!r}; expected one of {rp.TIERS}")
    gprof = (gear_suffix_profile or "balanced").strip().lower()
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
        if am_mode not in ("hinekora", "solar", "amber"):
            raise ValueError(f"Unknown amulet_mode {amulet_mode!r}")
        if is_early and am_mode == "hinekora":
            am_mode = "amber"
        eff_solar = am_mode == "solar"
        eff_hinekora = am_mode == "hinekora"
    else:
        eff_solar = bool(use_solar_amulet)
        eff_hinekora = bool(use_hinekora and not eff_solar and not is_early)

    items: list[LiteralItem] = []

    # 1. Dual-Wield Daggers
    w_base, w_pairs, w_specs = _dagger_specs(
        norm_tier,
        weapon_style,
        weapon_base=weapon_base,
        use_weapon_set_2=use_weapon_set_2,
        rune_profile=rprof,
    )
    core_w_base = w_base if w_base in im.BASES else "Honed Dagger"
    for wslot, wname, waug in w_pairs:
        it = build_rare_dagger_item(wslot, wname, core_w_base, "Daggers", w_specs, [waug], tier=norm_tier)
        if w_base in EXTRA_DAGGER_BASES:
            eb = EXTRA_DAGGER_BASES[w_base]
            loc = _recompute_extra_dagger_local(it, eb)
            it = dataclasses.replace(
                it,
                base_name=w_base,
                req_lv=int(eb["req_lv"]),
                req_dex=int(eb["req_dex"]),
                req_int=int(eb["req_int"]),
                implicit_lines_override=tuple(eb["implicit_lines"]),
                computed_local=loc,
            )
        items.append(it)

    # 2. Body Armour: Assassin Garb (285 EV / 87 ES, Req Lv 73)
    if is_early:
        body_specs = [
            ("Eidolon's", (105.0, 33.0)),  # T3
            ("Unreal", (85.0,)),  # T3
            ("Phantom's", (25.0, 9.0, 29.0)),  # T3
            ("of the Volcano", (35.0,)),  # T3 Fire
            ("of the Polar Bear", (35.0,)),  # T3 Cold
            ("of Exile", (22.0,)),  # T2 Chaos (1 T2)
        ]
        body_augs = ["Greater Iron Rune (EV/ES)", "Greater Iron Rune (EV/ES)"]
    elif is_mid:
        body_specs = [
            ("Apparition's", (130.0, 40.0)),  # T2
            ("Illusory", (95.0,)),  # T2
            ("Phantom's", (28.0, 10.0, 31.0)),  # T3
            ("of Tzteosh", (43.0,)),  # T1 Fire (1 T1)
            ("of the Ice", (40.0,)),  # T2 Cold
            ("of Exile", (22.0,)),  # T2 Chaos
        ]
        body_augs = ["Perfect Iron Rune (EV/ES)", "Perfect Iron Rune (EV/ES)"]
    elif not is_chase:
        body_specs = [
            ("Banshee's", (150.0, 45.0)),  # T1 (1 T1)
            ("Illusory", (98.0,)),  # T2
            ("Rogue's", (35.0, 12.0, 36.0)),  # T2
            ("of Magma", (40.0,)),  # T2 Fire
            ("of the Ice", (40.0,)),  # T2 Cold
            ("of Exile", (23.0,)),  # T2 Chaos
        ]
        body_augs = ["Perfect Iron Rune (EV/ES)", "Perfect Iron Rune (EV/ES)"]
    else:
        body_specs = [
            ("Banshee's", (156.0, 47.0)),  # T1 (#1)
            ("Incorporeal", (107.0,)),  # T1 (#2)
            ("Rogue's", (38.0, 12.0, 38.0)),  # T2-high
            ("of Magma", (40.0,)),  # T2 Fire
            ("of the Ice", (40.0,)),  # T2 Cold
            ("of Exile", (23.0,)),  # T2 Chaos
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
            tier=norm_tier,
        )
    )

    # 3. Helmet: Kamasan Tiara (Early Lv75) or Ancestral Tiara (Mid/Late/Chase)
    h_base = "Kamasan Tiara" if is_early else "Ancestral Tiara"
    _want_helm_crit = gprof in ("helm_crit", "helm_crit_leech")
    if is_early:
        if _want_helm_crit or gprof == "helm_ruin":
            helm_specs = [
                ("Pulsing", (46.0,)),  # T3 flat ES
                ("Dauntless", (76.0,)),  # T3 %ES (frees Early's 1 T2 slot for Helmet Crit!)
                ("Virile", (132.0,)),  # T3 Life
                ("of Calamity", (28.0,)),  # T2 Crit (1 T2)
                ("of the Maelstrom", (35.0,)),  # T3 Light
                ("of Expulsion", (19.0,)),  # T3 Chaos
            ]
        else:
            helm_specs = [
                ("Pulsing", (46.0,)),  # T3 flat ES
                ("Indomitable", (88.0,)),  # T2 %ES (1 T2)
                ("Virile", (132.0,)),  # T3 Life
                ("of Disaster", (22.0,)),  # T3 Crit
                ("of the Maelstrom", (35.0,)),  # T3 Light (zero self-equip Int spike; Int moved to 0-req Rings!)
                ("of Expulsion", (19.0,)),  # T3 Chaos
            ]
        helm_augs = ["Greater Iron Rune (EV/ES)"]
    elif is_mid:
        if gprof == "helm_ruin":
            helm_specs = [
                ("Blazing", (58.0,)),  # T2 flat ES
                ("Indomitable", (88.0,)),  # T2 %ES (frees 1 T1 slot for T1 Crit!)
                ("Athlete's", (154.0,)),  # T2 Life
                ("of Ruin", (32.0,)),  # T1 Crit (1 T1; Cold Res moved to Ring2 replacing surplus Int!)
                ("of the Lightning", (40.0,)),  # T2 Light
                ("of Exile", (22.0,)),  # T2 Chaos
            ]
        elif _want_helm_crit:
            helm_specs = [
                ("Blazing", (58.0,)),  # T2 flat ES
                ("Unassailable", (94.0,)),  # T1 %ES (1 T1)
                ("Athlete's", (154.0,)),  # T2 Life
                ("of Calamity", (28.0,)),  # T2 Crit (Cold Res moved to Ring2 replacing surplus Int!)
                ("of the Lightning", (40.0,)),  # T2 Light
                ("of Exile", (22.0,)),  # T2 Chaos
            ]
        else:
            helm_specs = [
                ("Blazing", (58.0,)),  # T2 flat ES
                ("Unassailable", (94.0,)),  # T1 %ES (1 T1)
                ("Athlete's", (154.0,)),  # T2 Life
                ("of the Lightning", (40.0,)),  # T2 Light (caps all 3 Ele Res so Rings carry +60 Int / +30 Dex!)
                ("of the Ice", (40.0,)),  # T2 Cold
                ("of Exile", (22.0,)),  # T2 Chaos
            ]
        helm_augs = ["Perfect Iron Rune (EV/ES)"]
    elif not is_chase:
        if gprof == "helm_ruin":
            helm_specs = [
                ("Blazing", (60.0,)),  # T2 flat ES
                ("Indomitable", (90.0,)),  # T2 %ES (frees 1 T1 slot for T1 Crit!)
                ("Athlete's", (156.0,)),  # T2 Life
                ("of Ruin", (33.0,)),  # T1 Crit (1 T1; Cold Res moved to Ring2 replacing surplus Int!)
                ("of the Lightning", (40.0,)),  # T2 Light
                ("of Exile", (23.0,)),  # T2 Chaos
            ]
        elif _want_helm_crit:
            helm_specs = [
                ("Blazing", (60.0,)),  # T2 flat ES
                ("Unassailable", (96.0,)),  # T1 %ES (1 T1)
                ("Athlete's", (156.0,)),  # T2 Life
                ("of Calamity", (29.0,)),  # T2 Crit (Cold Res moved to Ring2 replacing surplus Int!)
                ("of the Lightning", (40.0,)),  # T2 Light
                ("of Exile", (23.0,)),  # T2 Chaos
            ]
        else:
            helm_specs = [
                ("Blazing", (60.0,)),  # T2 flat ES
                ("Unassailable", (96.0,)),  # T1 %ES (1 T1)
                ("Athlete's", (156.0,)),  # T2 Life
                ("of the Lightning", (40.0,)),  # T2 Light (caps all 3 Ele Res so Rings carry +60 Int / +30 Dex!)
                ("of the Ice", (40.0,)),  # T2 Cold
                ("of Exile", (23.0,)),  # T2 Chaos
            ]
        helm_augs = ["Perfect Iron Rune (EV/ES)"]
    else:
        if gprof == "helm_ruin":
            helm_specs = [
                ("Blazing", (58.0,)),  # T2-high flat ES (keeps <= 2 T1 cap!)
                ("Unassailable", (98.0,)),  # T1 %ES (#1)
                ("Exarch's", (37.0, 40.0)),  # T2 hybrid ES/Life
                ("of Ruin", (33.0,)),  # T1 Crit (#2)
                ("of Light", (38.0,)),  # T2 Accuracy (Light Res moved to Ring1 replacing surplus Int!)
                ("of Exile", (23.0,)),  # T2 Chaos
            ]
        elif _want_helm_crit:
            helm_specs = [
                ("Dazzling", (70.0,)),  # T1 flat ES (#1)
                ("Unassailable", (98.0,)),  # T1 %ES (#2)
                ("Exarch's", (37.0, 40.0)),  # T2 hybrid ES/Life
                ("of Calamity", (29.0,)),  # T2 Crit
                ("of Light", (38.0,)),  # T2 Accuracy (Light Res moved to Ring1 replacing surplus Int!)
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

    # 4. Gloves: Furtive Wraps (Early) or Secured Wraps (Mid/Late/Chase)
    g_base = "Furtive Wraps" if is_early else "Secured Wraps"
    _gloves_mana_leech = gprof in ("mana_leech_gloves", "dual_leech_regen")
    if is_early:
        gl_s3 = ("of the Arid", (6.4,)) if _gloves_mana_leech else ("of Disaster", (22.0,))
        glove_specs = [
            ("Razor-sharp", (10.0, 17.0)),  # T3 Phys
            ("Evanescent", (75.0,)),  # T3 %EV/ES
            ("Rotund", (114.0,)),  # T3 Life
            ("of Combat", ()),  # T2 +1 Melee (1 T2)
            ("of Ease", (10.0,)),  # T3 AS
            gl_s3,  # T3 Mana Leech or T3 Crit
        ]
        glove_augs = ["Greater Body Rune"]
    elif is_mid:
        gl_s3 = ("of the Drought", (7.4,)) if _gloves_mana_leech else ("of Calamity", (28.0,))
        glove_specs = [
            ("Tempered", (13.0, 22.0)),  # T2 Phys
            ("Unreal", (88.0,)),  # T2 %EV/ES
            ("Virile", (134.0,)),  # T2 Life
            ("of Dueling", ()),  # T1 +2 Melee (1 T1)
            ("of Mastery", (13.0,)),  # T2 AS
            gl_s3,  # T2 Mana Leech or T2 Crit
        ]
        glove_augs = (
            ["Idol of Sirrius"]
            if rprof == "sirrius"
            else (["Perfect Body Rune"] if rprof == "life_runes" else ["Rune of Renown"])
        )
    elif not is_chase:
        gl_s3 = ("of the Drought", (7.6,)) if _gloves_mana_leech else ("of Calamity", (29.0,))
        glove_specs = [
            ("Tempered", (14.0, 24.0)),  # T2 Phys
            ("Unreal", (90.0,)),  # T2 %EV/ES
            ("Virile", (136.0,)),  # T2 Life
            ("of Dueling", ()),  # T1 +2 Melee (1 T1)
            ("of Mastery", (13.0,)),  # T2 AS
            gl_s3,  # T2 Mana Leech or T2 Crit
        ]
        glove_augs = (
            ["Idol of Sirrius"]
            if rprof == "sirrius"
            else (["Perfect Body Rune"] if rprof == "life_runes" else ["Rune of Renown"])
        )
    else:
        gl_s3 = ("of the Drought", (7.8,)) if _gloves_mana_leech else ("of Calamity", (29.0,))
        glove_specs = [
            ("Tempered", (15.0, 26.0)),  # T2-high Phys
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

    # 5. Boots: Velour Shoes (Early) or Daggerfoot Shoes (Mid/Late/Chase)
    b_base = "Velour Shoes" if is_early else "Daggerfoot Shoes"
    if is_early:
        boot_specs = [
            ("Cheetah's", ()),  # T2 30% MS (1 T2)
            ("Evanescent", (75.0,)),  # T3 %EV/ES
            ("Rotund", (114.0,)),  # T3 Life
            ("of the Volcano", (35.0,)),  # T3 Fire (Dex moved to 0-req Ring1 -> 0 self-equip Dex spike!)
            ("of the Polar Bear", (35.0,)),  # T3 Cold
            ("of the Maelstrom", (35.0,)),  # T3 Light
        ]
        boot_augs = ["Greater Body Rune"]
    elif is_mid:
        boot_specs = [
            ("Cheetah's", ()),  # T2 30% MS
            ("Unreal", (88.0,)),  # T2 %EV/ES
            ("Virile", (134.0,)),  # T2 Life
            ("of Magma", (40.0,)),  # T2 Fire (Dex moved to 0-req Ring1 -> 0 self-equip Dex spike!)
            ("of Haast", (43.0,)),  # T1 Cold (1 T1)
            ("of the Lightning", (40.0,)),  # T2 Light
        ]
        boot_augs = ["Perfect Body Rune"] if rprof == "life_runes" else ["Farrul's Rune of the Chase"]
    elif not is_chase:
        boot_specs = [
            ("Cheetah's", ()),  # T2 30% MS
            ("Unreal", (90.0,)),  # T2 %EV/ES
            ("Virile", (136.0,)),  # T2 Life
            ("of Magma", (40.0,)),  # T2 Fire (Dex moved to 0-req Ring1 -> 0 self-equip Dex spike!)
            ("of the Ice", (40.0,)),  # T2 Cold
            ("of Ephij", (43.0,)),  # T1 Light (1 T1)
        ]
        boot_augs = ["Perfect Body Rune"] if rprof == "life_runes" else ["Farrul's Rune of the Chase"]
    else:
        boot_specs = [
            ("Hellion's", ()),  # T1 35% MS (#1)
            ("Unreal", (90.0,)),  # T2-high %EV/ES
            ("Virile", (138.0,)),  # T2-high Life
            ("of Magma", (40.0,)),  # T2 Fire (Dex moved to 0-req Ring2 -> 0 self-equip Dex spike!)
            ("of the Ice", (40.0,)),  # T2 Cold
            ("of the Lightning", (40.0,)),  # T2 Light
        ]
        boot_augs = ["Perfect Body Rune"] if rprof == "life_runes" else ["Farrul's Rune of the Chase"]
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

    # 6. Amulet: Starter Rare Amber/Solar (Early) / PoE2 1.0 Hinekora's Sight (Mid/Late/Chase) / Rare Solar or Amber
    if is_early:
        if eff_solar:
            am_base, am_name = "Solar Amulet", "Starter Solar Pendant"
            am_p1 = ("Viscountess'", (40.0,))  # T3 Spirit (+13 implicit + 40 = +53 Spirit -> 153 total)
        else:
            am_base, am_name = "Amber Amulet", "Starter Amber Pendant"
            am_p1 = ("Robust", (92.0,))  # T4 Life
        am_specs = [
            am_p1,
            ("Dazzling", (66.0,)),  # T3 flat ES
            ("Dauntless", (36.0,)),  # T3 %ES
            ("of Dueling", ()),  # T2 +2 Melee (1 T2)
            ("of Variegation", (13.0,)),  # T3 +13% All Ele Res
            ("of Bliss", (49.0,)),  # T3 ManaRegen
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
            am_p1 = ("Countess'", (48.0 if not is_chase else 49.0,))  # T1 Spirit
        else:
            am_base, am_name = "Amber Amulet", ("Mid Vesper Pendant" if is_mid else "Vesper Pendant")
            am_p1 = ("Virile", (134.0 if is_mid else 138.0,))  # T2 Life
        if is_mid and not eff_solar:
            am_specs = [
                am_p1,
                ("Dazzling", (66.0,)),  # T3 ES
                ("Dauntless", (36.0,)),  # T3 %ES
                ("of Dueling", ()),  # T2 +2 Melee
                ("of Ruin", (32.0,)),  # T2 Crit
                ("of Ferocity", (32.0,)),  # T2 CritDmg
            ]
        elif not is_chase:
            am_specs = [
                am_p1,
                ("Scintillating", (76.0,)),  # T2 ES
                ("Indomitable", (42.0,)),  # T2 %ES
                ("of Dueling" if eff_solar else "of Battle", ()),  # <= 1 T1 for Mid/Late
                ("of Ruin", (34.0,)),  # T2 Crit
                ("of Ferocity", (34.0,)),  # T2 CritDmg
            ]
        else:
            am_specs = [
                am_p1,
                ("Scintillating", (78.0,)),  # T2-high ES
                ("Indomitable", (44.0,)),  # T2-high %ES
                ("of Battle", ()),  # T1 +3 Melee
                ("of Ruin" if eff_solar else "of Unmaking", (34.0 if eff_solar else 38.0,)),  # <= 2 T1
                ("of Ferocity", (34.0,)),  # T2-high CritDmg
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

    # 7. Rings: Zero-requirement attribute suffixes (Str/Dex/Int on Rings so passive tree needs ZERO non-travel attr nodes!)
    _ring2_leech = gprof in ("mana_leech_ring", "helm_crit_leech") or (not ring2_nirvana and not is_early)
    _ring_needs_res = gprof in ("helm_crit", "helm_ruin", "helm_crit_leech")
    if is_early:
        r1_specs = [
            ("Razor-sharp", (10.0, 18.0)),  # T3 Phys
            ("Robust", (92.0,)),  # T3 Life
            ("Mazarine", (149.0,)),  # T3 Mana
            ("of Bliss", (49.0,)),  # T3 ManaRegen
            ("of the Sage", (27.0,)),  # T3 Int (0-req Ring!)
            ("of the Jaguar", (29.0,)),  # T2 Dex (1 T2, 0-req Ring!)
        ]
        if gprof in ("mana_leech_ring", "helm_crit_leech"):
            r2_mana_early = ("of the Parched", (5.5,))  # T2 Mana Leech
        elif gprof in ("balanced", "helm_crit", "helm_ruin", "mana_leech_gloves", "dual_leech_regen"):
            r2_mana_early = ("of Euphoria", (58.0,)) if weapon_style == "triple_ele" else ("of the Parched", (5.5,))
        else:
            r2_mana_early = ("of Euphoria", (58.0,))
        r2_specs = [
            ("Razor-sharp", (10.0, 18.0)),  # T3 Phys
            ("Robust", (92.0,)),  # T3 Life
            ("Mazarine", (149.0,)),  # T3 Mana
            r2_mana_early,  # T2 (1 T2)
            ("of the Polar Bear", (35.0,)),  # T3 Cold
            ("of Expulsion", (19.0,)),  # T3 Chaos
        ]
    elif is_mid:
        r1_specs = [
            ("Tempered", (13.0, 22.0)),  # T2 Phys
            ("Rotund", (114.0,)),  # T2 Life
            ("Mazarine", (138.0,)),  # T3 Mana
            ("of Nirvana", (62.0,)),  # T1 ManaRegen (1 T1)
            ("of the Savant", (30.0,)),  # T2 Int (0-req Ring!)
            ("of the Jaguar", (30.0,)),  # T2 Dex (0-req Ring!)
        ]
        r2_mana_mid = ("of the Arid", (6.5,)) if _ring2_leech else ("of Nirvana", (62.0,))
        r2_s2 = ("of the Ice", (40.0,)) if _ring_needs_res else ("of the Savant", (30.0,))
        r2_specs = [
            ("Tempered", (13.0, 22.0)),  # T2 Phys
            ("Rotund", (114.0,)),  # T2 Life
            ("Mazarine", (138.0,)),  # T3 Mana
            r2_mana_mid,  # T1 Mana Leech or T1 ManaRegen (1 T1)
            r2_s2,  # T2 Cold Res (when Helm runs Crit) or T2 Int
            ("of Exile", (22.0,)),  # T2 Chaos
        ]
    elif not is_chase:
        r1_specs = [
            ("Tempered", (14.0, 25.0)),  # T2 Phys
            ("Rotund", (116.0,)),  # T2 Life
            ("Blue", (158.0,)),  # T2 Mana
            ("of Nirvana", (64.0,)),  # T1 ManaRegen (1 T1)
            ("of the Savant", (30.0,)),  # T2 Int (0-req Ring!)
            ("of the Jaguar", (30.0,)),  # T2 Dex (0-req Ring!)
        ]
        r2_mana_suf = ("of the Arid", (6.6,)) if _ring2_leech else ("of Nirvana", (64.0,))
        r2_s2 = ("of the Ice", (40.0,)) if _ring_needs_res else ("of the Savant", (30.0,))
        r2_specs = [
            ("Tempered", (14.0, 25.0)),  # T2 Phys
            ("Rotund", (116.0,)),  # T2 Life
            ("Blue", (158.0,)),  # T2 Mana
            r2_mana_suf,  # T1 Mana Leech or T1 ManaRegen
            r2_s2,  # T2 Cold Res (when Helm runs Crit) or T2 Int
            ("of Exile", (23.0,)),  # T2 Chaos
        ]
    else:
        r1_s3 = ("of the Lightning", (40.0,)) if _ring_needs_res else ("of the Savant", (30.0,))
        r1_specs = [
            ("Flaring", (17.0, 29.0)),  # T1 Phys (#1)
            ("Rotund", (118.0,)),  # T2-high Life
            ("Blue", (162.0,)),  # T2-high Mana
            ("of Nirvana", (67.0,)),  # T1 ManaRegen (#2)
            ("of the Leviathan", (30.0,)),  # T2-high Str (0-req Ring!)
            r1_s3,  # T2-high Light Res (when Helm runs Accuracy) or T2-high Int
        ]
        r2_mana_suf = ("of the Arid", (6.7,)) if _ring2_leech else ("of Nirvana", (67.0,))
        r2_specs = [
            ("Flaring", (17.0, 29.0)),  # T1 Phys (#1)
            ("Rotund", (118.0,)),  # T2-high Life
            ("Blue", (162.0,)),  # T2-high Mana
            r2_mana_suf,  # T1 (#2)
            ("of the Jaguar", (30.0,)),  # T2-high Dex (0-req Ring!)
            ("of Exile", (23.0,)),  # T2-high Chaos
        ]
    items.append(
        build_rare_dagger_item("Ring1", "Gale Loop", "Prismatic Ring", "Rings", r1_specs, [], quality=0, tier=norm_tier)
    )
    items.append(
        build_rare_dagger_item("Ring2", "Void Band", "Amethyst Ring", "Rings", r2_specs, [], quality=0, tier=norm_tier)
    )

    # 8. Belt: Heavy Belt (Early/Mid/Late) / PoE2 1.0 Mageblood (Chase ONLY, <=40% dup / <=2 charms)
    if is_chase:
        mb_preset = (
            mageblood_preset if mageblood_preset in ("crit_res", "speed_res", "crit_speed", "ev_es") else "crit_res"
        )
        items.append(im.make_mageblood("chase", duplicate_effect=40, charm_slots=2, preset=mb_preset, slot="Belt1"))  # type: ignore[arg-type]
    elif is_early:
        items.append(
            build_rare_dagger_item(
                "Belt1",
                "Starter Heavy Belt",
                "Heavy Belt",
                "Belts",
                [
                    ("Virile", (134.0,)),  # T3 Life
                    ("Opalescent", (89.0,)),  # T3 Mana
                    ("of the Goliath", (25.0,)),  # T4 Str
                    ("of Magma", (40.0,)),  # T2 Fire (1 T2)
                    ("of the Maelstrom", (35.0,)),  # T3 Light
                ],
                [],
                quality=0,
                tier=norm_tier,
            )
        )
    elif is_mid:
        items.append(
            build_rare_dagger_item(
                "Belt1",
                "Mid Shadow Sash",
                "Heavy Belt",
                "Belts",
                [
                    ("Athlete's", (154.0,)),  # T2 Life
                    ("of the Titan", (33.0,)),  # T2 Str (7 base + 33 = 40 pre-Hinekora!)
                    ("of Magma", (40.0,)),  # T2 Fire
                    ("of Ephij", (43.0,)),  # T1 Light (1 T1)
                ],
                [],
                quality=0,
                tier=norm_tier,
            )
        )
    else:
        items.append(
            build_rare_dagger_item(
                "Belt1",
                "Shadow Sash",
                "Heavy Belt",
                "Belts",
                [
                    ("Fecund", (170.0,)),  # T1 Life (1 T1)
                    ("of the Titan", (33.0,)),  # T2 Str
                    ("of Magma", (40.0,)),  # T2 Fire
                    ("of the Lightning", (40.0,)),  # T2 Light
                ],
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
    core_items = [
        dataclasses.replace(it, base_name="Honed Dagger") if it.base_name in EXTRA_DAGGER_BASES else it for it in items
    ]
    agg_core = im.aggregate_loadout(core_items, weapon_set=ws, lead_me_through_grace=lead_me_through_grace)

    mh = next(it for it in items if it.slot in ("Weapon1", "Weapon2"))
    oh = next(it for it in items if it.slot in ("Offhand1", "Offhand2"))

    slot_attr_reqs: list[dict[str, int | str]] = []
    for it in items:
        base = im.BASES.get(it.base_name)
        if base is not None:
            r_s, r_d, r_i = int(base.req_str), int(base.req_dex), int(base.req_int)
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
        "has_lunaris_ambush": mh.base_name == "Crescent Dagger" or oh.base_name == "Crescent Dagger",
        "slot_attr_reqs": slot_attr_reqs,
        "equipment_spirit": agg_core.equipment_spirit,
        "stripped_equipment_spirit": agg_core.stripped_equipment_spirit,
        "inevitable_attack_crits": agg_core.inevitable_attack_crits,
        "cannot_be_blinded": agg_core.cannot_be_blinded,
        "laviangas_spirits_base_mps": agg_core.laviangas_spirits_base_mps,
        "core_agg": agg_core,
    }
