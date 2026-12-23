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

# Register Priority-1 PoE2 1.0 `Lapis Amulet` (`Data/Bases/amulet.lua:38-44`: req lv 8, `+(10-15) to Intelligence`,
# matching `Amber Amulet`'s `+14` representative roll) without modifying `core/`.
im.BASES.setdefault(
    "Lapis Amulet",
    BaseItemDef(
        base_name="Lapis Amulet",
        item_class="Amulets",
        req_lv=8,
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
        implicit_lines=("+14 to Intelligence",),
        implicit_effects={"int": 14.0},
    ),
)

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
            specs = [
                ("Blasting", (52.0, 82.0)),  # T3 Fire
                ("Discharging", (4.0, 130.0)),  # T3 Light
                ("Polar", (45.0, 70.0)),  # T3 Cold
                ("of Conflict", ()),  # T3 +2 Melee
                ("of Mastery", (12.0,)),  # T6 AS (realistic Early budget)
                ("of Calamity", (42.0,)),  # T3 Crit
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


VALID_RING_MANA_TAGS: frozenset[str] = frozenset({"", "regen", "leech", "double_leech", "glove_leech"})
VALID_GEAR_ATTR_SUFFIX_TAGS: frozenset[str] = frozenset(
    {"int_ring", "int_gloves", "int_amulet", "int_body", "dex_gloves", "str_gloves"}
)


def split_gear_profile(profile: str) -> tuple[str, str, frozenset[str]]:
    """Separate ``base`` preset, optional ring mana suffix, and orthogonal ``+attr`` suffix modifiers."""
    parts = [p.strip().lower() for p in (profile or "balanced").split("+") if p.strip()]
    if not parts:
        return "balanced", "", frozenset()
    base = parts[0]
    rings = ""
    attrs: set[str] = set()
    for tag in parts[1:]:
        if tag in VALID_RING_MANA_TAGS and tag:
            if rings:
                raise ValueError(f"Duplicate ring suffix choice in {profile!r}")
            rings = tag
        elif tag in VALID_GEAR_ATTR_SUFFIX_TAGS:
            attrs.add(tag)
        else:
            raise ValueError(f"Unknown gear suffix modifier {tag!r} in {profile!r}")
    if "dex_gloves" in attrs and "int_gloves" in attrs:
        raise ValueError(f"Conflicting glove attribute tags in {profile!r}")
    if "str_gloves" in attrs and ("int_gloves" in attrs or "dex_gloves" in attrs):
        raise ValueError(f"Conflicting glove attribute tags in {profile!r}")
    return base, rings, frozenset(attrs)


def split_ring_profile(profile: str) -> tuple[str, str]:
    """Separate the ring mana suffix from the rest of the equipment preset."""
    base, rings, _attrs = split_gear_profile(profile)
    return base, rings


def ring_mana_suffix(tier: str, leech: bool) -> tuple[str, tuple[float]]:
    # mods_json/Rings.json: ManaLeech ilvl 21 (5–5.9%) or 38 (6–6.9%).
    if tier == "early":
        return ("of the Parched", (5.5,)) if leech else ("of Euphoria", (58.0,))
    if leech:
        return "of the Arid", ({"mid": 6.5, "late": 6.6, "chase": 6.7}[tier],)
    return "of Nirvana", ({"mid": 62.0, "late": 64.0, "chase": 67.0}[tier],)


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
        body_augs = (
            ["Greater Iron Rune (EV/ES)", "Greater Iron Rune (EV/ES)"]
            if rprof == "budget_ele"
            else ["Perfect Iron Rune (EV/ES)", "Perfect Iron Rune (EV/ES)"]
        )
    elif not is_chase:
        body_specs = [
            ("Banshee's", (150.0, 45.0)),  # T1 (1 T1)
            ("Illusory", (98.0,)),  # T2
            ("Rogue's", (35.0, 12.0, 36.0)),  # T2
            ("of Magma", (40.0,)),  # T2 Fire
            ("of the Ice", (40.0,)),  # T2 Cold
            ("of Exile", (23.0,)),  # T2 Chaos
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
        body_specs = [
            (("of the Lightning", (38.0 if is_early else 40.0,)) if nm == "of Exile" else (nm, vals))
            for nm, vals in body_specs
        ]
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
                ("of the Maelstrom", (35.0,)),  # T3 Light (caps all 3 Ele Res so Rings carry +54 Int / +29 Dex!)
                ("of the Polar Bear", (35.0,)),  # T3 Cold (mirrors Mid/Late balanced Helm -> frees Ring2 for +27 Int!)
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
        helm_augs = ["Greater Iron Rune (EV/ES)"] if rprof == "budget_ele" else ["Perfect Iron Rune (EV/ES)"]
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
            "of Expulsion": ("of the Savant", (29.0,)),  # T3 Int
            "of Exile": ("of the Virtuoso", (32.0,)),  # T2 Int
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
        gl_s3 = _glove_s3(("of Disaster", (22.0,)), ("of the Arid", (6.4,)))
        gl_p1 = ("Shocking", (2.0, 44.0)) if _ele_flat_acc else ("Razor-sharp", (10.0, 17.0))  # T3 Light vs T3 Phys
        glove_specs = [
            gl_p1,
            ("Evanescent", (75.0,)),  # T3 %EV/ES
            ("Rotund", (114.0,)),  # T3 Life
            ("of Combat", ()),  # T2 +1 Melee (1 T2)
            ("of Ease", (10.0,)),  # T3 AS
            gl_s3,  # T3 Mana Leech, Attr, or T3 Crit
        ]
        glove_augs = ["Greater Body Rune"]
    elif is_mid:
        gl_s3 = _glove_s3(("of Calamity", (28.0,)), ("of the Drought", (7.4,)))
        gl_p1 = ("Discharging", (2.0, 53.0)) if _ele_flat_acc else ("Tempered", (13.0, 22.0))  # T2 Light vs T2 Phys
        glove_specs = [
            gl_p1,
            ("Unreal", (88.0,)),  # T2 %EV/ES
            ("Virile", (134.0,)),  # T2 Life
            ("of Dueling", ()),  # T1 +2 Melee (1 T1)
            ("of Mastery", (13.0,)),  # T2 AS
            gl_s3,  # T2 Mana Leech, Attr, or T2 Crit
        ]
        glove_augs = (
            ["Idol of Sirrius"]
            if rprof == "sirrius"
            else (["Perfect Body Rune"] if rprof == "life_runes" else ["Rune of Renown"])
        )
    elif not is_chase:
        gl_s3 = _glove_s3(("of Calamity", (29.0,)), ("of the Drought", (7.6,)))
        gl_p1 = ("Discharging", (2.0, 55.0)) if _ele_flat_acc else ("Tempered", (14.0, 24.0))  # T2 Light vs T2 Phys
        glove_specs = [
            gl_p1,
            ("Unreal", (90.0,)),  # T2 %EV/ES
            ("Virile", (136.0,)),  # T2 Life
            ("of Dueling", ()),  # T1 +2 Melee (1 T1)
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

    # 6. Amulet: Starter Rare Amber/Lapis/Stellar/Solar (Early) / Hinekora's Sight / Rare Solar, Amber, Lapis, or Stellar
    _rare_am_base = {
        "lapis": "Lapis Amulet",
        "stellar": "Stellar Amulet",
        "solar": "Solar Amulet",
    }.get(am_mode, "Amber Amulet")
    if is_early:
        if eff_solar:
            am_base, am_name = "Solar Amulet", "Starter Solar Pendant"
            am_p1 = ("Viscountess'", (40.0,))  # T3 Spirit (+13 implicit + 40 = +53 Spirit -> 153 total)
        else:
            am_base = _rare_am_base
            am_name = f"Starter {am_base.split()[0]} Pendant"
            am_p1 = ("Baronness'", (35.0,)) if is_ci else ("Robust", (92.0,))  # T4 Spirit (CI) or T4 Life
        am_s3_early = ("of the Sage", (27.0,)) if "int_amulet" in attr_tags else ("of Bliss", (49.0,))
        am_specs = [
            am_p1,
            ("Dazzling", (66.0,)),  # T3 flat ES
            ("Dauntless", (36.0,)),  # T3 %ES
            ("of Dueling", ()),  # T2 +2 Melee (1 T2)
            ("of Variegation", (13.0,)),  # T3 +13% All Ele Res
            am_s3_early,  # T3 +27 Int or T3 ManaRegen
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
            am_base = _rare_am_base
            _am_pfx = "Vesper" if am_base == "Amber Amulet" else am_base.split()[0]
            am_name = f"Mid {_am_pfx} Pendant" if is_mid else f"{_am_pfx} Pendant"
            am_p1 = (
                ("Marchioness'", (44.0 if not is_chase else 45.0,))  # T2 Spirit (CI)
                if is_ci
                else ("Virile", (134.0 if is_mid else 138.0,))  # T2 Life
            )
        am_s3_end = ("of the Savant", (30.0,)) if "int_amulet" in attr_tags else ("of Ferocity", (34.0,))
        if is_mid and not eff_solar:
            am_specs = [
                am_p1,
                ("Scintillating", (76.0,)),  # T2 ES (matches Mid Solar tier; zero dead Spirit under Grace!)
                ("Indomitable", (42.0,)),  # T2 %ES
                ("of Dueling", ()),  # T2 +2 Melee
                ("of Ruin", (34.0,)),  # T2 Crit
                am_s3_end,  # T2 +30 Int or T2 CritDmg
            ]
        elif not is_chase:
            am_specs = [
                am_p1,
                ("Scintillating", (76.0,)),  # T2 ES
                ("Indomitable", (42.0,)),  # T2 %ES
                ("of Dueling" if eff_solar else "of Battle", ()),  # <= 1 T1 for Mid/Late
                ("of Ruin", (34.0,)),  # T2 Crit
                am_s3_end,  # T2 +30 Int or T2 CritDmg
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

    # 7. Rings: Zero-requirement attribute suffixes (Str/Dex/Int on Rings so passive tree needs ZERO non-travel attr nodes!)
    _ring_needs_res = gprof in ("helm_crit", "helm_ruin", "helm_crit_leech")
    _want_int_ring = "int_ring" in attr_tags
    if is_early:
        _r_p1_e = ("Shocking", (2.0, 44.0)) if _ele_flat_acc else ("Razor-sharp", (10.0, 18.0))  # T3 Light vs T3 Phys
        r1_s3_early = (
            ("of the Polar Bear", (35.0,)) if (_want_int_ring and _ring_needs_res) else ("of the Jaguar", (29.0,))
        )
        r1_specs = [
            _r_p1_e,
            ("Robust", (92.0,)),  # T3 Life
            ("Mazarine", (149.0,)),  # T3 Mana
            ("of Bliss", (49.0,)),  # T3 ManaRegen
            ("of the Sage", (27.0,)),  # T3 Int (0-req Ring!)
            r1_s3_early,  # T3 Cold Res (freeing Ring2 for +27 Int!) or T2 Dex (1 T2, 0-req Ring!)
        ]
        if gprof in ("mana_leech_ring", "helm_crit_leech"):
            r2_mana_early = ("of the Parched", (5.5,))  # T2 Mana Leech
        elif gprof in ("balanced", "helm_crit", "helm_ruin", "mana_leech_gloves", "dual_leech_regen"):
            r2_mana_early = ("of Euphoria", (58.0,)) if weapon_style == "triple_ele" else ("of the Parched", (5.5,))
        else:
            r2_mana_early = ("of Euphoria", (58.0,))
        r2_s2_early = (
            ("of the Polar Bear", (35.0,)) if (_ring_needs_res and not _want_int_ring) else ("of the Sage", (27.0,))
        )
        r2_specs = [
            _r_p1_e,
            ("Robust", (92.0,)),  # T3 Life
            ("Mazarine", (149.0,)),  # T3 Mana
            r2_mana_early,  # T2 (1 T2)
            r2_s2_early,  # T3 Cold Res (when Helm runs Crit) or T3 +27 Int (mirrors Mid/Late!)
            ("of Expulsion", (19.0,)),  # T3 Chaos
        ]
    elif is_mid:
        _r_p1_m = ("Discharging", (2.0, 53.0)) if _ele_flat_acc else ("Tempered", (13.0, 22.0))  # T2 Light vs T2 Phys
        r1_s3_mid = ("of the Ice", (40.0,)) if (_want_int_ring and _ring_needs_res) else ("of the Jaguar", (30.0,))
        r1_specs = [
            _r_p1_m,
            ("Rotund", (114.0,)),  # T2 Life
            ("Mazarine", (138.0,)),  # T3 Mana
            ring_mana_suffix(norm_tier, False),  # T1 ManaRegen (1 T1)
            ("of the Savant", (30.0,)),  # T2 Int (0-req Ring!)
            r1_s3_mid,  # T2 Cold Res (freeing Ring2 for +30 Int!) or T2 Dex
        ]
        r2_mana_mid = ring_mana_suffix(norm_tier, _ring2_leech)
        r2_s2 = ("of the Ice", (40.0,)) if (_ring_needs_res and not _want_int_ring) else ("of the Savant", (30.0,))
        r2_specs = [
            _r_p1_m,
            ("Rotund", (114.0,)),  # T2 Life
            ("Mazarine", (138.0,)),  # T3 Mana
            r2_mana_mid,  # T1 Mana Leech or T1 ManaRegen (1 T1)
            r2_s2,  # T2 Cold Res (when Helm runs Crit) or T2 Int
            ("of Exile", (22.0,)),  # T2 Chaos
        ]
    elif not is_chase:
        _r_p1_l = ("Discharging", (2.0, 55.0)) if _ele_flat_acc else ("Tempered", (14.0, 25.0))  # T2 Light vs T2 Phys
        r1_s3_late = ("of the Ice", (40.0,)) if (_want_int_ring and _ring_needs_res) else ("of the Jaguar", (30.0,))
        r1_specs = [
            _r_p1_l,
            ("Rotund", (116.0,)),  # T2 Life
            ("Blue", (158.0,)),  # T2 Mana
            ring_mana_suffix(norm_tier, False),  # T1 ManaRegen (1 T1)
            ("of the Savant", (30.0,)),  # T2 Int (0-req Ring!)
            r1_s3_late,  # T2 Cold Res (freeing Ring2 for +30 Int!) or T2 Dex
        ]
        r2_mana_suf = ring_mana_suffix(norm_tier, _ring2_leech)
        r2_s2 = ("of the Ice", (40.0,)) if (_ring_needs_res and not _want_int_ring) else ("of the Savant", (30.0,))
        r2_specs = [
            _r_p1_l,
            ("Rotund", (116.0,)),  # T2 Life
            ("Blue", (158.0,)),  # T2 Mana
            r2_mana_suf,  # T1 Mana Leech or T1 ManaRegen
            r2_s2,  # T2 Cold Res (when Helm runs Crit) or T2 Int
            ("of Exile", (23.0,)),  # T2 Chaos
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
    if rings:
        # Ring 1 already spends Early's sole T2 roll on Dexterity.
        if rings == "double_leech" and is_early:
            raise ValueError("Early Ring 1 cannot take another T2 suffix")
        if rings == "double_leech":
            r1_specs[3] = ring_mana_suffix(norm_tier, True)
        r2_specs[3] = ring_mana_suffix(norm_tier, rings in ("leech", "double_leech"))
    r2_base = "Amethyst Ring"
    if is_ci:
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
        items.append(
            build_rare_dagger_item(
                "Belt1",
                "Starter Heavy Belt",
                "Heavy Belt",
                "Belts",
                [
                    ("Enveloped", (245.0,)) if is_ci else ("Virile", (134.0,)),  # T3 Armour (CI) or T3 Life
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
                    ("Gentian", (98.0,)) if is_ci else ("Athlete's", (154.0,)),  # T2 Mana (CI) or T2 Life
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
                    ("Chalybeous", (118.0,)) if is_ci else ("Fecund", (170.0,)),  # T1 Mana (CI) or T1 Life (1 T1)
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
    1: ("Simple Dagger", "Crone Knife", "Skinning Knife"),
    2: ("Engraved Knife", "Moon Dagger", "Skinning Knife"),
    3: ("Obsidian Dagger", "Bloodletting Dagger", "Moon Dagger", "Engraved Knife"),
    4: ("Phantom Kris", "Mail Breaker", "Parrying Dagger", "Moon Dagger"),
    5: ("Parrying Dagger", "Charged Dirk", "Phantom Kris"),
    6: ("Cinquedea", "Charged Dirk", "Parrying Dagger", "Phantom Kris"),
}

# Exact Priority-1 amulet bases (`Data/Bases/amulet.lua`)
CAMPAIGN_AMULET_BASES: dict[str, dict] = {
    "Azure Amulet": {
        "req_lv": 0,
        "imp_line": "25% increased Mana Regeneration Rate",
        "stats": {"mana_regen_pct": 25.0},
    },
    "Amber Amulet": {"req_lv": 8, "imp_line": "+14 to Strength", "stats": {"str": 14.0}},
    "Jade Amulet": {"req_lv": 8, "imp_line": "+14 to Dexterity", "stats": {"dex": 14.0}},
    "Lapis Amulet": {"req_lv": 8, "imp_line": "+14 to Intelligence", "stats": {"int": 14.0}},
    "Lunar Amulet": {"req_lv": 14, "imp_line": "+25 to maximum Energy Shield", "stats": {"flat_es": 25.0}},
    "Stellar Amulet": {"req_lv": 24, "imp_line": "+6 to all Attributes", "stats": {"str": 6.0, "dex": 6.0, "int": 6.0}},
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
        "life_base": "Grand Life Flask",
        "mana_base": "Grand Mana Flask",
        "req_lv": 16,
        "mana_amount": 110.0,
        "duration_s": 2.5,
        "charges_used": 10,
        "charges_max": 75,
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

# Exact Priority-1 EV/ES leveling armour bases (`Data/Bases/{body,helmet,gloves,boots}.lua`)
_CAMPAIGN_ARMOUR_BY_ACT: dict[int, dict[str, dict]] = {
    1: {
        "body": {
            "base": "Waxed Jacket",
            "req_lv": 11,
            "req_dex": 13,
            "req_int": 13,
            "ev": 53.0,
            "es": 25.0,
            "life": 28.0,
            "ev_es_pct": 25.0,
            "res": 12.0,
        },
        "helm": {
            "base": "Face Mask",
            "req_lv": 10,
            "req_dex": 10,
            "req_int": 10,
            "ev": 32.0,
            "es": 16.0,
            "life": 22.0,
            "ev_es_pct": 20.0,
            "res": 10.0,
        },
        "gloves": {
            "base": "Gauze Wraps",
            "req_lv": 0,
            "req_dex": 6,
            "req_int": 6,
            "ev": 9.0,
            "es": 6.0,
            "life": 18.0,
            "ev_es_pct": 15.0,
            "res": 8.0,
        },
        "boots": {
            "base": "Frayed Shoes",
            "req_lv": 5,
            "req_dex": 7,
            "req_int": 7,
            "ev": 15.0,
            "es": 10.0,
            "life": 18.0,
            "ev_es_pct": 15.0,
            "ms": 10.0,
            "res": 8.0,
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
            "life": 42.0,
            "ev_es_pct": 35.0,
            "res": 18.0,
        },
        "helm": {
            "base": "Hooded Mask",
            "req_lv": 16,
            "req_dex": 15,
            "req_int": 15,
            "ev": 46.0,
            "es": 19.0,
            "life": 32.0,
            "ev_es_pct": 30.0,
            "res": 15.0,
        },
        "gloves": {
            "base": "Linen Wraps",
            "req_lv": 16,
            "req_dex": 13,
            "req_int": 13,
            "ev": 23.0,
            "es": 10.0,
            "life": 26.0,
            "ev_es_pct": 25.0,
            "res": 12.0,
        },
        "boots": {
            "base": "Threaded Shoes",
            "req_lv": 16,
            "req_dex": 14,
            "req_int": 14,
            "ev": 35.0,
            "es": 15.0,
            "life": 26.0,
            "ev_es_pct": 25.0,
            "ms": 15.0,
            "res": 12.0,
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
            "life": 58.0,
            "ev_es_pct": 45.0,
            "res": 24.0,
        },
        "helm": {
            "base": "Tribal Mask",
            "req_lv": 33,
            "req_dex": 27,
            "req_int": 27,
            "ev": 87.0,
            "es": 30.0,
            "life": 44.0,
            "ev_es_pct": 40.0,
            "res": 20.0,
        },
        "gloves": {
            "base": "Spiral Wraps",
            "req_lv": 33,
            "req_dex": 24,
            "req_int": 24,
            "ev": 43.0,
            "es": 15.0,
            "life": 34.0,
            "ev_es_pct": 35.0,
            "res": 18.0,
        },
        "boots": {
            "base": "Hunting Shoes",
            "req_lv": 33,
            "req_dex": 26,
            "req_int": 26,
            "ev": 65.0,
            "es": 22.0,
            "life": 36.0,
            "ev_es_pct": 35.0,
            "ms": 20.0,
            "res": 18.0,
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
            "life": 72.0,
            "ev_es_pct": 55.0,
            "res": 28.0,
        },
        "helm": {
            "base": "Solid Mask",
            "req_lv": 45,
            "req_dex": 36,
            "req_int": 36,
            "ev": 115.0,
            "es": 37.0,
            "life": 55.0,
            "ev_es_pct": 45.0,
            "res": 24.0,
        },
        "gloves": {
            "base": "Buckled Wraps",
            "req_lv": 45,
            "req_dex": 32,
            "req_int": 32,
            "ev": 58.0,
            "es": 19.0,
            "life": 44.0,
            "ev_es_pct": 40.0,
            "res": 22.0,
        },
        "boots": {
            "base": "Steelpoint Shoes",
            "req_lv": 45,
            "req_dex": 34,
            "req_int": 34,
            "ev": 86.0,
            "es": 28.0,
            "life": 44.0,
            "ev_es_pct": 40.0,
            "ms": 25.0,
            "res": 22.0,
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
            "life": 84.0,
            "ev_es_pct": 65.0,
            "res": 32.0,
        },
        "helm": {
            "base": "Shaded Mask",
            "req_lv": 54,
            "req_dex": 42,
            "req_int": 42,
            "ev": 137.0,
            "es": 43.0,
            "life": 64.0,
            "ev_es_pct": 55.0,
            "res": 28.0,
        },
        "gloves": {
            "base": "Furtive Wraps",
            "req_lv": 54,
            "req_dex": 37,
            "req_int": 37,
            "ev": 68.0,
            "es": 21.0,
            "life": 50.0,
            "ev_es_pct": 45.0,
            "res": 24.0,
        },
        "boots": {
            "base": "Velour Shoes",
            "req_lv": 54,
            "req_dex": 40,
            "req_int": 40,
            "ev": 102.0,
            "es": 32.0,
            "life": 52.0,
            "ev_es_pct": 45.0,
            "ms": 25.0,
            "res": 24.0,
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
            "life": 94.0,
            "ev_es_pct": 70.0,
            "res": 34.0,
            "implicits": ("Gain 1 Tailwind when you enter Stealth",),
        },
        "helm": {
            "base": "Death Mask",
            "req_lv": 61,
            "req_dex": 48,
            "req_int": 48,
            "ev": 153.0,
            "es": 47.0,
            "life": 72.0,
            "ev_es_pct": 60.0,
            "res": 30.0,
        },
        "gloves": {
            "base": "Utility Wraps",
            "req_lv": 61,
            "req_dex": 42,
            "req_int": 42,
            "ev": 77.0,
            "es": 24.0,
            "life": 58.0,
            "ev_es_pct": 50.0,
            "res": 26.0,
        },
        "boots": {
            "base": "Bladed Shoes",
            "req_lv": 61,
            "req_dex": 45,
            "req_int": 45,
            "ev": 115.0,
            "es": 35.0,
            "life": 58.0,
            "ev_es_pct": 50.0,
            "ms": 30.0,
            "res": 26.0,
        },
    },
}

# Verified Priority-1 `Daggers.json` ilvl-legal campaign dagger explicit affixes (exact mid-tier rolls <= stage ilvl)
_CAMPAIGN_DAGGER_AFFIXES: dict[tuple[int, str], dict] = {
    (1, "ele"): {
        "ilvl": 16,
        "lines": ["Adds 4 to 8 Cold Damage", "Adds 5 to 9 Physical Damage", "8% increased Attack Speed"],
        "add_phys": (5.0, 9.0),
        "add_cold": (4.0, 8.0),
        "add_fire": (0.0, 0.0),
        "add_light": (0.0, 0.0),
        "local_phys_pct": 0.0,
        "local_as_pct": 8.0,
    },
    (1, "phys"): {
        "ilvl": 16,
        "lines": ["55% increased Physical Damage", "Adds 5 to 9 Physical Damage", "8% increased Attack Speed"],
        "add_phys": (5.0, 9.0),
        "add_cold": (0.0, 0.0),
        "add_fire": (0.0, 0.0),
        "add_light": (0.0, 0.0),
        "local_phys_pct": 55.0,
        "local_as_pct": 8.0,
    },
    (2, "ele"): {
        "ilvl": 28,
        "lines": ["Adds 8 to 14 Cold Damage", "Adds 7 to 13 Physical Damage", "11% increased Attack Speed"],
        "add_phys": (7.0, 13.0),
        "add_cold": (8.0, 14.0),
        "add_fire": (0.0, 0.0),
        "add_light": (0.0, 0.0),
        "local_phys_pct": 0.0,
        "local_as_pct": 11.0,
    },
    (2, "phys"): {
        "ilvl": 28,
        "lines": ["75% increased Physical Damage", "Adds 7 to 13 Physical Damage", "11% increased Attack Speed"],
        "add_phys": (7.0, 13.0),
        "add_cold": (0.0, 0.0),
        "add_fire": (0.0, 0.0),
        "add_light": (0.0, 0.0),
        "local_phys_pct": 75.0,
        "local_as_pct": 11.0,
    },
    (3, "ele"): {
        "ilvl": 44,
        "lines": ["Adds 13 to 21 Cold Damage", "Adds 2 to 44 Lightning Damage", "14% increased Attack Speed"],
        "add_phys": (0.0, 0.0),
        "add_cold": (13.0, 21.0),
        "add_fire": (0.0, 0.0),
        "add_light": (2.0, 44.0),
        "local_phys_pct": 0.0,
        "local_as_pct": 14.0,
    },
    (3, "phys"): {
        "ilvl": 44,
        "lines": ["95% increased Physical Damage", "Adds 10 to 18 Physical Damage", "14% increased Attack Speed"],
        "add_phys": (10.0, 18.0),
        "add_cold": (0.0, 0.0),
        "add_fire": (0.0, 0.0),
        "add_light": (0.0, 0.0),
        "local_phys_pct": 95.0,
        "local_as_pct": 14.0,
    },
    (4, "ele"): {
        "ilvl": 54,
        "lines": ["Adds 25 to 39 Cold Damage", "Adds 22 to 34 Fire Damage", "17% increased Attack Speed"],
        "add_phys": (0.0, 0.0),
        "add_cold": (25.0, 39.0),
        "add_fire": (22.0, 34.0),
        "add_light": (0.0, 0.0),
        "local_phys_pct": 0.0,
        "local_as_pct": 17.0,
    },
    (4, "phys"): {
        "ilvl": 54,
        "lines": ["120% increased Physical Damage", "Adds 13 to 23 Physical Damage", "17% increased Attack Speed"],
        "add_phys": (13.0, 23.0),
        "add_cold": (0.0, 0.0),
        "add_fire": (0.0, 0.0),
        "add_light": (0.0, 0.0),
        "local_phys_pct": 120.0,
        "local_as_pct": 17.0,
    },
    (5, "ele"): {
        "ilvl": 60,
        "lines": ["Adds 33 to 52 Cold Damage", "Adds 3 to 72 Lightning Damage", "20% increased Attack Speed"],
        "add_phys": (0.0, 0.0),
        "add_cold": (33.0, 52.0),
        "add_fire": (0.0, 0.0),
        "add_light": (3.0, 72.0),
        "local_phys_pct": 0.0,
        "local_as_pct": 20.0,
    },
    (5, "phys"): {
        "ilvl": 60,
        "lines": ["125% increased Physical Damage", "Adds 16 to 29 Physical Damage", "20% increased Attack Speed"],
        "add_phys": (16.0, 29.0),
        "add_cold": (0.0, 0.0),
        "add_fire": (0.0, 0.0),
        "add_light": (0.0, 0.0),
        "local_phys_pct": 125.0,
        "local_as_pct": 20.0,
    },
    (6, "ele"): {
        "ilvl": 65,
        "lines": ["Adds 35 to 54 Cold Damage", "Adds 28 to 48 Fire Damage", "20% increased Attack Speed"],
        "add_phys": (0.0, 0.0),
        "add_cold": (35.0, 54.0),
        "add_fire": (28.0, 48.0),
        "add_light": (0.0, 0.0),
        "local_phys_pct": 0.0,
        "local_as_pct": 20.0,
    },
    (6, "phys"): {
        "ilvl": 65,
        "lines": ["142% increased Physical Damage", "Adds 20 to 35 Physical Damage", "20% increased Attack Speed"],
        "add_phys": (20.0, 35.0),
        "add_cold": (0.0, 0.0),
        "add_fire": (0.0, 0.0),
        "add_light": (0.0, 0.0),
        "local_phys_pct": 142.0,
        "local_as_pct": 20.0,
    },
}


# Keep the default dagger first for callers without an explicit base. Earlier
# bases and attribute amulets remain craftable at later campaign item levels.
CAMPAIGN_DAGGER_OPTIONS_BY_ACT: dict[int, tuple[str, ...]] = {}
CAMPAIGN_AMULET_OPTIONS_BY_ACT: dict[int, tuple[str, ...]] = {}
for _act, _preferred in _PREFERRED_CAMPAIGN_DAGGERS.items():
    _level = _CAMPAIGN_DAGGER_AFFIXES[_act, "phys"]["ilvl"]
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
        # Ring/Gloves physical mana leech requires ilvl 21 (`Rings.json: of the Parched`) -> illegal in Act 1 (ilvl 16)!
        aprofile = "attr_life"

    legal_dags = CAMPAIGN_DAGGER_OPTIONS_BY_ACT[stage_num]
    eff_dag = dagger_base if (dagger_base in legal_dags) else legal_dags[0]
    db = CAMPAIGN_DAGGER_BASES[eff_dag]
    da = _CAMPAIGN_DAGGER_AFFIXES[(stage_num, wstyle)]
    ilvl = int(da["ilvl"])

    legal_ams = CAMPAIGN_AMULET_OPTIONS_BY_ACT[stage_num]
    default_am = "Azure Amulet" if stage_num == 1 else ("Jade Amulet" if stage_num == 2 else "Amber Amulet")
    eff_am = amulet_base if (amulet_base in legal_ams) else default_am
    amb = CAMPAIGN_AMULET_BASES[eff_am]

    # Exact PoB2 `Item.lua:2681-2735` local weapon computation
    p_mult = 1.0 + float(da["local_phys_pct"]) / 100.0
    p_lo = float(round((db["phys_min"] + da["add_phys"][0]) * p_mult))
    p_hi = float(round((db["phys_max"] + da["add_phys"][1]) * p_mult))
    c_lo = float(db["cold_min"] + da["add_cold"][0])
    c_hi = float(db["cold_max"] + da["add_cold"][1])
    f_lo = float(da["add_fire"][0])
    f_hi = float(da["add_fire"][1])
    l_lo = float(db["light_min"] + da["add_light"][0])
    l_hi = float(db["light_max"] + da["add_light"][1])
    w_aps = round(float(db["aps"]) * (1.0 + float(da["local_as_pct"]) / 100.0), 4)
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
    for slot_k, lbl in (("Weapon1", "Main Hand"), ("Offhand1", "Off Hand")):
        items.append(
            LiteralItem(
                slot=slot_k,
                rarity="Rare",
                name=f"Act {stage_num} {eff_dag}",
                base_name=eff_dag,
                ilvl=ilvl,
                quality=0,
                unique_lines=list(da["lines"]),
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

    # EV/ES leveling armour (Body, Helm, Gloves, Boots)
    arm_cfg = _CAMPAIGN_ARMOUR_BY_ACT[stage_num]
    # Flat Cold on Gloves when `flat_ele_dmg` profile is active (`Gloves_dex_int.json` ilvl-legal!)
    flat_cold_by_act = {
        1: (5.0, 10.0),  # Icy ilvl16
        2: (5.0, 10.0),  # Icy ilvl16
        3: (7.0, 13.0),  # Frigid ilvl33
        4: (11.0, 19.0),  # Frozen ilvl54
        5: (14.0, 23.0),  # Glaciated ilvl60
        6: (17.0, 27.0),  # Polar ilvl65
    }
    flat_phys_by_act = {
        1: (2.0, 6.0),  # Polished ilvl16
        2: (3.0, 7.0),  # Polished ilvl16
        3: (5.0, 10.0),  # Honed ilvl33
        4: (7.0, 14.0),  # Annealed ilvl54
        5: (9.0, 17.0),  # Razor-sharp ilvl60
        6: (12.0, 21.0),  # Tempered ilvl65
    }

    # Priority-1 `Data/ModItem.lua` ilvl-verified elemental resistance suffix caps per Act:
    # ilvl 12: 11-15%, ilvl 24: 16-20%, ilvl 36: 21-25%, ilvl 48: 26-30%, ilvl 60: 31-35%.
    res_tier_cap_by_act = {1: 14, 2: 19, 3: 24, 4: 29, 5: 32, 6: 34}
    res_cap_s = res_tier_cap_by_act[stage_num]
    armour_res_plan: dict[str, tuple[tuple[str, str], ...]] = {
        "body": (("Fire", "fire_res"), ("Lightning", "light_res")),
        "helm": (("Cold", "cold_res"), ("Fire", "fire_res")),
        "gloves": (("Lightning", "light_res"), ("Cold", "cold_res")),
        "boots": (("Fire", "fire_res"), ("Lightning", "light_res")),
    }
    for key, slot_k, title in (
        ("body", "BodyArmour1", f"Act {stage_num} Leveling Garb"),
        ("helm", "Helm1", f"Act {stage_num} Leveling Mask"),
        ("gloves", "Gloves1", f"Act {stage_num} Leveling Wraps"),
        ("boots", "Boots1", f"Act {stage_num} Leveling Shoes"),
    ):
        ac = arm_cfg[key]
        mult_def = 1.0 + float(ac["ev_es_pct"]) / 100.0
        loc_ev = float(round(ac["ev"] * mult_def))
        loc_es = float(round(ac["es"] * mult_def))
        res_v = min(res_cap_s, int(ac["res"]))
        lines = [
            f"{int(ac['ev_es_pct'])}% increased Evasion and Energy Shield",
            f"+{int(ac['life'])} to maximum Life",
        ]
        gstats: dict[str, float] = {"flat_life": float(ac["life"])}
        if key == "boots":
            lines.insert(0, f"{int(ac['ms'])}% increased Movement Speed")
            gstats["move_speed"] = float(ac["ms"])
        res_pairs = armour_res_plan[key]
        # Respect max 3 suffixes: gloves with phys_leech (Act 4+) uses 1 suffix for Mana Leech + 1 for Lightning Res.
        if key == "gloves" and aprofile == "phys_leech" and stage_num >= 4:
            res_pairs = res_pairs[:1]
        for res_lbl, res_key in res_pairs:
            lines.append(f"+{res_v}% to {res_lbl} Resistance")
            gstats[res_key] = gstats.get(res_key, 0.0) + float(res_v)
        if key == "gloves" and aprofile == "flat_ele_dmg":
            fc_lo, fc_hi = flat_cold_by_act[stage_num]
            lines.append(f"Adds {int(fc_lo)} to {int(fc_hi)} Cold damage to Attacks")
            gstats["flat_cold_min"] = fc_lo
            gstats["flat_cold_max"] = fc_hi
        elif key == "gloves" and aprofile == "phys_leech" and stage_num >= 4:
            # Gloves ilvl 54 `of the Drought` (7.0-7.9%), ilvl 65 `of the Desperate` (8.0-8.9%)
            g_leech = 7.4 if stage_num < 6 else 8.2
            lines.append(f"Leech {g_leech:.1f}% of Physical Attack Damage as Mana")
            gstats["mana_leech_phys_pct"] = g_leech
        items.append(
            LiteralItem(
                slot=slot_k,
                rarity="Rare",
                name=title,
                base_name=ac["base"],
                ilvl=ilvl,
                quality=0,
                unique_lines=lines,
                computed_local={"evasion": loc_ev, "es": loc_es, "armour": 0.0},
                computed_global=gstats,
                req_lv=int(ac["req_lv"]),
                req_str=0,
                req_dex=int(ac["req_dex"]),
                req_int=int(ac["req_int"]),
                implicit_lines_override=tuple(ac.get("implicits", ())),
            )
        )

    # Amulet (real attribute vs mana sustain vs spirit vs ES opportunity cost!)
    am_attr_by_act = {1: 8, 2: 11, 3: 14, 4: 17, 5: 20, 6: 22}
    am_life_by_act = {1: 24, 2: 34, 3: 46, 4: 58, 5: 68, 6: 76}
    am_mreg_by_act = {1: 16, 2: 24, 3: 36, 4: 44, 5: 52, 6: 56}
    am_mana_by_act = {1: 26, 2: 40, 3: 56, 4: 72, 5: 88, 6: 102}
    am_spirit_by_act = {1: 30, 2: 34, 3: 38, 4: 44, 5: 47, 6: 48}  # Amulets.json ilvl 16..54!

    am_lines: list[str] = []
    am_g: dict[str, float] = dict(amb["stats"])
    if aprofile == "attr_life":
        av = am_attr_by_act[stage_num]
        lv_a = am_life_by_act[stage_num]
        am_lines.extend([f"+{lv_a} to maximum Life", f"+{av} to Dexterity", f"+{av} to Intelligence"])
        am_g["flat_life"] = am_g.get("flat_life", 0.0) + float(lv_a)
        am_g["dex"] = am_g.get("dex", 0.0) + float(av)
        am_g["int"] = am_g.get("int", 0.0) + float(av)
    elif aprofile == "mana_sustain":
        mr = am_mreg_by_act[stage_num]
        mn = am_mana_by_act[stage_num]
        lv_a = int(am_life_by_act[stage_num] * 0.8)
        am_lines.extend(
            [f"+{lv_a} to maximum Life", f"+{mn} to maximum Mana", f"{mr}% increased Mana Regeneration Rate"]
        )
        am_g["flat_life"] = am_g.get("flat_life", 0.0) + float(lv_a)
        am_g["flat_mana"] = am_g.get("flat_mana", 0.0) + float(mn)
        am_g["mana_regen_pct"] = am_g.get("mana_regen_pct", 0.0) + float(mr)
    elif aprofile == "spirit_amulet":
        sp_v = am_spirit_by_act[stage_num]
        mr = int(am_mreg_by_act[stage_num] * 0.8)
        av = int(am_attr_by_act[stage_num] * 0.75)
        am_lines.extend([f"+{sp_v} to Spirit", f"{mr}% increased Mana Regeneration Rate", f"+{av} to Intelligence"])
        am_g["spirit"] = am_g.get("spirit", 0.0) + float(sp_v)
        am_g["mana_regen_pct"] = am_g.get("mana_regen_pct", 0.0) + float(mr)
        am_g["int"] = am_g.get("int", 0.0) + float(av)
    else:  # flat_ele_dmg or phys_leech: balanced Life + smaller attr + mana regen (+ legal Act 1-3 Mana prefix on flat_ele_dmg)
        av = int(am_attr_by_act[stage_num] * 0.7)
        lv_a = am_life_by_act[stage_num]
        mr = int(am_mreg_by_act[stage_num] * 0.65)
        am_lines.extend([f"+{lv_a} to maximum Life", f"+{av} to Dexterity", f"{mr}% increased Mana Regeneration Rate"])
        am_g["flat_life"] = am_g.get("flat_life", 0.0) + float(lv_a)
        am_g["dex"] = am_g.get("dex", 0.0) + float(av)
        am_g["mana_regen_pct"] = am_g.get("mana_regen_pct", 0.0) + float(mr)
        # Priority-1 `data/poe2db_1.0/mods_json/Amulets.json` Intelligence 3rd suffix on Acts 1-6 `flat_ele_dmg`
        # (of the Pupil 5-8 ilvl 1 / of the Student 9-12 ilvl 11 / of the Prodigy 13-16 ilvl 22): mirrors Dex.
        if aprofile == "flat_ele_dmg":
            am_lines.append(f"+{av} to Intelligence")
            am_g["int"] = am_g.get("int", 0.0) + float(av)
        # Priority-1 `data/poe2db_1.0/mods_json/Amulets.json` IncreasedMana prefix (4th mod on Acts 1-3 flat_ele_dmg):
        # Azure ilvl 16 (25-34) -> +30, Teal ilvl 25 (35-54) -> +40, Cerulean ilvl 33 (55-64) -> +56.
        if aprofile == "flat_ele_dmg" and stage_num <= 3:
            am_mn_e = {1: 30, 2: 40, 3: 56}[stage_num]
            am_lines.append(f"+{am_mn_e} to maximum Mana")
            am_g["flat_mana"] = am_g.get("flat_mana", 0.0) + float(am_mn_e)

    items.append(
        LiteralItem(
            slot="Amulet1",
            rarity="Rare",
            name=f"Act {stage_num} Leveling Amulet",
            base_name=eff_am,
            ilvl=ilvl,
            quality=0,
            unique_lines=am_lines,
            computed_local={},
            computed_global=am_g,
            req_lv=int(amb["req_lv"]),
            req_str=0,
            req_dex=0,
            req_int=0,
            implicit_lines_override=(amb["imp_line"],),
        )
    )

    # Ring 1 (Sapphire Ring, req Lv12) and Ring 2 (Topaz Ring, req Lv16) — BOTH legal across Acts 1–6 (Act 1 = Lv16)!
    # Priority-1 `data/poe2db_1.0/Rings.txt:1499-1514`: Sapphire & Topaz implicits are +(20-30)%!
    # Priority-1 `data/poe2db_1.0/mods_json/Rings.json` ilvl-verified IncreasedMana (prefix) & ManaRegeneration (suffix):
    # ilvl 16/28/44/54/60/65 -> Mana +(25-34)/(35-54)/(65-79)/(90-104)/(105-124)/(125-149),
    # Mana Regen (10-19)/(20-29)/(40-49)/(40-49)/(50-59)/(50-59)%.
    ring_mana_by_act = {1: 28, 2: 42, 3: 70, 4: 94, 5: 112, 6: 132}
    ring_mreg_by_act = {1: 16, 2: 24, 3: 44, 4: 46, 5: 54, 6: 56}
    ring_slots = ("Ring1", "Ring2")
    for r_idx, r_slot in enumerate(ring_slots):
        r_base = "Sapphire Ring" if r_idx == 0 else "Topaz Ring"
        r_res_k = "cold_res" if r_idx == 0 else "light_res"
        r_res_v = min(28, 20 + 2 * (stage_num - 1))
        r_imp = f"+{r_res_v}% to {'Cold' if r_idx == 0 else 'Lightning'} Resistance"
        r_req_lv = 12 if r_idx == 0 else 16
        r_lines: list[str] = []
        r_g: dict[str, float] = {r_res_k: float(r_res_v)}
        r_life = 18 + 8 * stage_num
        r_lines.append(f"+{r_life} to maximum Life")
        r_g["flat_life"] = float(r_life)
        if aprofile == "attr_life":
            av = am_attr_by_act[stage_num]
            r_lines.extend([f"+{av} to Dexterity", f"+{av} to Intelligence"])
            r_g["dex"] = float(av)
            r_g["int"] = float(av)
        elif aprofile == "mana_sustain":
            mr = ring_mreg_by_act[stage_num]
            mn = ring_mana_by_act[stage_num]
            r_lines.extend([f"+{mn} to maximum Mana", f"{mr}% increased Mana Regeneration Rate"])
            r_g["flat_mana"] = float(mn)
            r_g["mana_regen_pct"] = float(mr)
        elif aprofile == "flat_ele_dmg":
            fc_lo, fc_hi = flat_cold_by_act[stage_num]
            mn = ring_mana_by_act[stage_num]
            mr = ring_mreg_by_act[stage_num]
            r_lines.extend(
                [
                    f"Adds {int(fc_lo)} to {int(fc_hi)} Cold damage to Attacks",
                    f"+{mn} to maximum Mana",
                    f"{mr}% increased Mana Regeneration Rate",
                ]
            )
            r_g["flat_cold_min"] = fc_lo
            r_g["flat_cold_max"] = fc_hi
            # Rings.json: Ring 1 carries Dex (`of the Lynx` 9-12 ilvl 11 / `of the Fox` 13-16 ilvl 22 / `of the Falcon` 17-20 ilvl 33);
            # Ring 2 carries symmetric Int (`of the Student` 9-12 ilvl 11 / `of the Prodigy` 13-16 ilvl 22 / `of the Augur` 17-20 ilvl 33)
            # so campaign trees don't burn extra Attribute travel nodes just to cover gem Int requirements.
            if r_idx == 0 and stage_num >= 2:
                dexterity = 10 if stage_num == 2 else (15 if stage_num <= 4 else 18)
                r_lines.append(f"+{dexterity} to Dexterity")
                r_g["dex"] = float(dexterity)
            elif r_idx == 1 and stage_num >= 2:
                intelligence = 10 if stage_num == 2 else (15 if stage_num <= 4 else 18)
                r_lines.append(f"+{intelligence} to Intelligence")
                r_g["int"] = float(intelligence)
            r_g["flat_mana"] = float(mn)
            r_g["mana_regen_pct"] = float(mr)
        elif aprofile == "phys_leech":
            fp_lo, fp_hi = flat_phys_by_act[stage_num]
            mn = ring_mana_by_act[stage_num]
            r_lines.extend(
                [
                    f"Adds {int(fp_lo)} to {int(fp_hi)} Physical Damage to Attacks",
                    f"+{mn} to maximum Mana",
                ]
            )
            r_g["flat_phys_min"] = fp_lo
            r_g["flat_phys_max"] = fp_hi
            r_g["flat_mana"] = float(mn)
            if r_idx == 0:
                # Rings.json: ilvl 21 `of the Parched` (5.0-5.9%), ilvl 38 `of the Arid` (6.0-6.9%)
                r_leech = 5.4 if ilvl < 38 else 6.4
                r_lines.append(f"Leech {r_leech:.1f}% of Physical Attack Damage as Mana")
                r_g["mana_leech_phys_pct"] = r_leech
            else:
                av = int(am_attr_by_act[stage_num] * 0.8)
                mr = ring_mreg_by_act[stage_num]
                r_lines.append(f"{mr}% increased Mana Regeneration Rate")
                r_g["mana_regen_pct"] = float(mr)
                r_lines.append(f"+{av} to Dexterity")
                r_g["dex"] = float(av)
        else:  # spirit_amulet
            av = int(am_attr_by_act[stage_num] * 0.85)
            mr = int(am_mreg_by_act[stage_num] * 0.7)
            r_lines.extend([f"+{av} to Dexterity", f"{mr}% increased Mana Regeneration Rate"])
            r_g["dex"] = float(av)
            r_g["mana_regen_pct"] = float(mr)
        if rings == "double_leech" or (rings == "leech" and r_idx == 1):
            # Keep flat damage, attributes, mana and every other slot intact.
            amount = 5.4 if ilvl < 38 else 6.4
            del r_g["mana_regen_pct"]
            r_g["mana_leech_phys_pct"] = amount
            r_lines = [
                f"Leech {amount:.1f}% of Physical Attack Damage as Mana"
                if line.endswith("increased Mana Regeneration Rate")
                else line
                for line in r_lines
            ]
        items.append(
            LiteralItem(
                slot=r_slot,
                rarity="Rare",
                name=f"Act {stage_num} Leveling Ring {r_idx + 1}",
                base_name=r_base,
                ilvl=ilvl,
                quality=0,
                unique_lines=r_lines,
                computed_local={},
                computed_global=r_g,
                req_lv=r_req_lv,
                req_str=0,
                req_dex=0,
                req_int=0,
                implicit_lines_override=(r_imp,),
            )
        )

    # Belt (`Linen Belt` +35% Mana Recovery from Flasks on `mana_sustain`, else `Rawhide Belt` +35% Life Recovery)
    b_life = 22 + 10 * stage_num
    b_res = min(res_cap_s, 12 + 4 * stage_num)
    if aprofile == "mana_sustain":
        b_base = "Linen Belt"
        b_imps = ("Has 1 Charm Slot", "35% increased Mana Recovery from Flasks")
        b_g = {
            "flat_life": float(b_life),
            "fire_res": float(b_res),
            "cold_res": float(b_res),
            "flask_mana_rec_inc": 35.0,
        }
    else:
        b_base = "Rawhide Belt"
        b_imps = ("Has 1 Charm Slot", "35% increased Life Recovery from Flasks")
        b_g = {"flat_life": float(b_life), "fire_res": float(b_res), "cold_res": float(b_res)}
    items.append(
        LiteralItem(
            slot="Belt1",
            rarity="Rare",
            name=f"Act {stage_num} Leveling Belt",
            base_name=b_base,
            ilvl=ilvl,
            quality=0,
            unique_lines=[
                f"+{b_life} to maximum Life",
                f"+{b_res}% to Fire Resistance",
                f"+{b_res}% to Cold Resistance",
            ],
            computed_local={},
            computed_global=b_g,
            req_lv=0,
            req_str=0,
            req_dex=0,
            req_int=0,
            implicit_lines_override=b_imps,
        )
    )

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
