"""Universal build-agnostic PoE2 1.0+ Uniques Engine.

Loads all 501 equippable uniques from ``data/poe2db_1.0/uniques_1.0.json``, enforces strict
fail-closed gating on unmodeled mechanics/downsides, applies roll-/mod-combo-/socket-/price-tier
realism rules from ``core.roll_policy``, and dynamically synthesizes optimal variants driven by
``stat_weights`` + ``constraint_shadows`` (including Morior Invictus, Atziri's Splendour,
Darkness Enthroned, Ingenuity, Loreweave, Mageblood, and Ventor's Gamble).
"""

from __future__ import annotations

import copy
import dataclasses
import functools
import itertools
import json
import math
import re
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from typing import Any

from sebbuild_poe2.core import economy as econ
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import unique_primitives as up
from sebbuild_poe2.unified.specs import StageSpec

__all__ = [
    "BANNED_UNIQUES",
    "MODELED_BESPOKE_UNIQUES",
    "all_legal_uniques_for_slot",
    "estimate_build_total_cost_div",
    "estimate_build_unique_cost_div",
    "is_unique_modeled_and_safe",
    "load_uniques_catalog",
    "prescreen_uniques_for_slot",
    "resolve_roll_ranges",
    "synthesize_unique_item",
    "synthesize_unique_variants",
]

_UNIQUES_JSON_PATH = _P.POE2DB_DIR / "uniques_1.0.json"
_SPECIAL_MODS_JSON_PATH = _P.POE2DB_DIR / "special_mods_1.0.json"

_TWO_HAND_WEAPON_CLASSES: frozenset[str] = im.TWO_HAND_WEAPON_CLASSES
_ONE_HAND_WEAPON_CLASSES: frozenset[str] = im.ONE_HAND_WEAPON_CLASSES

#: Uniques explicitly banned from optimizer selection (and flagged CRITICAL by audit).
#: Note: ``is_unique_modeled_and_safe`` / ``synthesize_unique_variants`` retain them for audit/unit-test inspection;
#: ``prescreen_uniques_for_slot``, ``all_legal_uniques_for_slot``, and ``audit`` enforce ``BANNED_UNIQUES``.
BANNED_UNIQUES: frozenset[str] = frozenset({"Loreweave"})

#: Explicit set of bespoke uniques whose BOTH upsides AND downsides are modeled by
#: ``core/item_model.py`` + ``unified/sim.py``. Everything else fails closed unless it
#: is in ``_JEWEL_ENGINE_UNIQUES``, primitive-modeled by ``unique_primitives``, or is
#: ``generic_ready`` / ``needs_generic_parser`` with every non-cosmetic line parsing cleanly.
MODELED_BESPOKE_UNIQUES: frozenset[str] = frozenset(
    {
        "Morior Invictus",
        "Atziri's Splendour",
        "Darkness Enthroned",
        "Ingenuity",
        "Kalandra's Touch",
        "Loreweave",
        "Mageblood",
        "Ventor's Gamble",
        "Hinekora's Sight",
        "Headhunter",
        "Soul Tether",
        "Ryslatha's Coil",
        "Temporalis",
        "Widowhail",
        "Hand of Wisdom and Action",
        "Ghostwrithe",
        "Kaom's Heart",
        "Original Sin",
        "Cloak of Flame",
        "Blood Price",
        "Oro's Sacrifice",
        "The Brass Dome",
        "Pillar of the Caged God",
        "Maligaro's Virtuosity",
        "Ming's Heart",
        "Abyssus",
        "Yoke of Suffering",
        "Xoph's Blood",
        "Atziri's Disdain",
        "Lightning Coil",
        "Cloak of Defiance",
        "Skin of the Loyal",
        "The Everlasting Gaze",
        "Constricting Command",
    }
)

#: All 14 PoE2 1.0.1 unique jewels modeled in ``core/jewel_engine.py``.
_JEWEL_ENGINE_UNIQUES: frozenset[str] = frozenset(
    {
        "Against the Darkness",
        "Controlled Metamorphosis",
        "Flesh Crucible",
        "From Nothing",
        "Grand Spectrum",
        "Heart of the Well",
        "Heroic Tragedy",
        "Megalomaniac",
        "Pale Sovereign's Demand",
        "Prism of Belief",
        "Split Personality",
        "The Adorned",
        "Undying Hate",
        "Voices",
    }
)

_ITEM_CLASS_TO_CORRUPT_KEYS: Mapping[str, tuple[str, ...]] = {
    "Body Armours": ("body_armour", "armour"),
    "Helmets": ("helmet", "armour"),
    "Gloves": ("gloves", "armour"),
    "Boots": ("boots", "armour"),
    "Tower Shields": ("shield", "str_armour", "armour"),
    "Bucklers": ("shield", "dex_armour", "armour"),
    "Targes": ("shield", "str_dex_armour", "armour"),
    "Crest Shields": ("shield", "str_int_armour", "armour"),
    "Foci": ("focus", "int_armour"),
    "Quivers": ("quiver",),
    "Amulets": ("amulet",),
    "Rings": ("ring",),
    "Belts": ("belt",),
    "Jewels": ("jewel",),
    "Bows": ("bow", "two_hand_weapon", "weapon"),
    "Crossbows": ("crossbow", "two_hand_weapon", "weapon"),
    "Quarterstaves": ("warstaff", "two_hand_weapon", "weapon"),
    "Staves": ("staff", "two_hand_weapon", "weapon"),
    "Wands": ("wand", "one_hand_weapon", "weapon"),
    "Sceptres": ("sceptre", "one_hand_weapon", "weapon"),
    "Daggers": ("dagger", "one_hand_weapon", "weapon"),
    "Spears": ("spear", "one_hand_weapon", "weapon"),
    "One Hand Swords": ("sword", "one_hand_weapon", "weapon"),
    "Two Hand Swords": ("sword", "two_hand_weapon", "weapon"),
    "One Hand Axes": ("axe", "one_hand_weapon", "weapon"),
    "Two Hand Axes": ("axe", "two_hand_weapon", "weapon"),
    "One Hand Maces": ("mace", "one_hand_weapon", "weapon"),
    "Two Hand Maces": ("mace", "two_hand_weapon", "weapon"),
    "Flails": ("flail", "one_hand_weapon", "weapon"),
    "Claws": ("one_hand_weapon", "weapon"),
    "Talismans": ("two_hand_weapon", "weapon"),
}

_FLAGSHIP_COMBO_UNIQUES: frozenset[str] = frozenset(
    {
        "Morior Invictus",
        "Atziri's Splendour",
        "Darkness Enthroned",
        "Ingenuity",
        "Mageblood",
        "Original Sin",
        "Kalandra's Touch",
        "Ventor's Gamble",
        "Ming's Heart",
        "Constricting Command",
    }
)

_ELEMENTAL_ONLY_RES_TOKENS: frozenset[str] = frozenset({"ele", "elemental", "all_ele", "fire", "cold", "lightning"})

#: Bespoke global flags preserved across ``_append_corrupted_variants`` re-finalization.
_BESPOKE_PRESERVED_GLOBAL_KEYS: frozenset[str] = frozenset(
    {
        "socket_count",
        "morior_socket_count",
        "atziris_splendour_target",
        "loreweave_max_res",
        "ingenuity_ring_eff_pct",
        "mageblood_charm_slots",
        "no_attr_requirements",
        "soul_core_effect_pct",
        "socketed_augment_effect_pct",
        "augment_also_body",
        "unmodifiable",
        "cost_efficiency",
        "corrupted_extra_socket",
        "mana_cost_to_life_corrupted",
        "ele_to_chaos_100",
        "onslaught_charm",
        "presence_radius_mult",
        "added_phys_pct_max_life",
        "lucky_block",
        "block_dmg_taken_pct",
        "fire_extra_per_block_pct",
        "cold_pen_vs_frozen",
        "bleed_faster_pct",
        "inc_as_while_leeching",
        "phys_to_chaos_pct",
        "immobilise_threshold_pct",
        "inc_dmg_vs_immobilised",
        "greentusk_parry_engage",
        "base_dmg_to_cold_pct",
        "base_dmg_to_fire_pct",
        "way_of_the_stonefist_variant",
        "less_rage_effect_pct",
        "byrnabas_cold_variant",
        "raven_touched",
        "vertex_equipment_no_attr_req",
        "vertex_gems_no_attr_req",
        "desecrated_custom_mod_slots",
        "fallen_formation_aura_mode",
        "always_ignite_full_life",
        "extra_fire_per_sacrificial_flame_pct",
        "frenzy_per_sec_at_max_sacrificial_flame",
        "bejewelled",
        "parried_debuff_extra_s",
        "base_damage_is_cold_pct",
        "inflict_abyssal_wasting",
        "tailwind_on_stealth",
    }
)
_FORCE_PRESERVE_BESPOKE_KEYS: frozenset[str] = frozenset(
    {
        "socket_count",
        "atziris_splendour_target",
        "loreweave_max_res",
        "morior_socket_count",
        "no_attr_requirements",
        "ingenuity_ring_eff_pct",
        "mageblood_charm_slots",
        "corrupted_extra_socket",
        "bejewelled",
    }
)


def _bespoke_extra_globals(
    unique_name: str,
    roll_pos: float,
    char_lv: int = 1,
) -> tuple[dict[str, float], list[str]]:
    """Return ``(extra_global, extra_parsed_lines)`` for verified PoE2 1.0 unique mechanics."""
    del char_lv  # reserved for future level-scaling uniques
    if unique_name == "Original Sin":
        return {"ele_to_chaos_100": 1.0}, []
    if unique_name == "The Fall of the Axe":
        return {"onslaught_charm": 1.0}, []
    if unique_name == "Alpha's Howl":
        return {"presence_radius_mult": 2.0}, []
    if unique_name == "Bursting Decay":
        return {"added_phys_pct_max_life": 3.0}, []
    if unique_name == "Svalinn":
        _txt, vals = resolve_roll_ranges("You take (0—20)% of damage from Blocked Hits", roll_pos)
        bdt = float(vals[0]) if vals else 10.0
        return {"lucky_block": 1.0, "block_dmg_taken_pct": bdt}, []
    if unique_name == "Chernobog's Pillar":
        return {"fire_extra_per_block_pct": 1.0}, []
    if unique_name == "Agnar":
        return {"cold_pen_vs_frozen": 50.0}, []
    if unique_name == "Sable Edge":
        return {"bleed_faster_pct": 100.0, "inc_as_while_leeching": 25.0}, []
    if unique_name == "Makoto":
        return {"phys_to_chaos_pct": 73.0}, []
    if unique_name == "Sine Aequo":
        _txt, vals = resolve_roll_ranges("(30—50)% increased Damage against Immobilised Enemies", roll_pos)
        dmg_vs_immob = float(vals[0]) if vals else 40.0
        return {"immobilise_threshold_pct": 50.0, "inc_dmg_vs_immobilised": dmg_vs_immob}, []
    if unique_name == "Greentusk":
        return {"greentusk_parry_engage": 1.0}, []
    if unique_name == "Voltaxic Rift":
        # Priority-1 `poe2db.tw/us/Voltaxic_Rift` + `uniques_1.0.json:24237`: hidden implicit flat Chaos 28–64.
        return {}, ["Adds 28 to 64 Chaos Damage"]
    if unique_name == "Fury of the King":
        # Priority-1 `poe2db.tw/us/Fury_of_the_King` + `uniques_1.0.json:28229`: hidden 30% base Fire damage split.
        return {"base_dmg_to_fire_pct": 30.0}, ["local weapon implicit hidden% base damage is fire [30]"]
    return {}, []


def _prepare_unique_lines(
    unique_name: str,
    entry: Mapping[str, Any],
    roll_pos: float,
    char_lv: int,
) -> tuple[list[str], list[str], dict[str, float]]:
    """Build ``(parsed_lines, extra_lines, extra_global)`` for generic/primitive unique synthesis."""
    bsp = entry.get("bespoke_spec")
    raw_src = (
        bsp["cleaned_explicit_lines"]
        if (isinstance(bsp, Mapping) and bsp.get("cleaned_explicit_lines"))
        else entry.get("explicit_lines", ())
    )
    parsed_lines = [resolve_roll_ranges(str(ln), roll_pos)[0] for ln in raw_src if not _is_cosmetic_line(str(ln))]
    extra_lines = [str(ln) for ln in raw_src if _is_cosmetic_line(str(ln))]
    extra_global, extra_parsed = _bespoke_extra_globals(unique_name, roll_pos, char_lv=char_lv)
    if unique_name == "Agnar":
        _txt, vals = resolve_roll_ranges(
            "Hits with this Weapon have (2—4) to (5—7) Added Cold Damage per Player Level",
            roll_pos,
        )
        if len(vals) >= 2:
            c_min = round(vals[0] * max(1, int(char_lv)))
            c_max = round(vals[1] * max(1, int(char_lv)))
            parsed_lines.append(f"Adds {c_min} to {c_max} Cold Damage")
    if extra_parsed:
        parsed_lines.extend(extra_parsed)
    return parsed_lines, extra_lines, extra_global


_TIER_ORDER: Mapping[str, int] = {
    "act1": 1,
    "act2": 2,
    "act3": 3,
    "act4": 4,
    "act5": 5,
    "act6": 6,
    "early": 7,
    "mid": 8,
    "late": 9,
    "chase": 10,
}

_RANGE_PATTERN = re.compile(r"\(\s*(-?\d+(?:\.\d+)?)\s*[—–-]\s*(-?\d+(?:\.\d+)?)\s*\)")

_FB_PCT_RE = re.compile(r"(\d+(?:\.\d+)?)%")
_FB_SPIRIT_RE = re.compile(r"\+(\d+(?:\.\d+)?)\s+to spirit")
_FB_ALL_ELE_RES_RE = re.compile(r"\+(\d+(?:\.\d+)?)%\s+to all elemental resistances")
_FB_ALL_ATTR_RE = re.compile(r"\+(\d+(?:\.\d+)?)\s+to all attributes")

_WEIGHT_DEPENDENT_UNIQUES: frozenset[str] = frozenset(
    {
        "Morior Invictus",
        "Atziri's Splendour",
        "Loreweave",
        "Mageblood",
        "Kalandra's Touch",
    }
)


def _clone_item(item: im.LiteralItem, *, slot: str | None = None) -> im.LiteralItem:
    """Shallow-clone a ``LiteralItem`` copying all mutable container fields."""
    kwargs: dict[str, Any] = {
        "affixes": list(item.affixes),
        "unique_lines": list(item.unique_lines),
        "augments": list(item.augments),
        "computed_local": dict(item.computed_local),
        "computed_global": dict(item.computed_global),
        "implicit_effects_override": (
            None if item.implicit_effects_override is None else dict(item.implicit_effects_override)
        ),
    }
    if slot is not None and item.slot != slot:
        kwargs["slot"] = slot
    return dataclasses.replace(item, **kwargs)


_LOREWEAVE_OFF_ARCHETYPE_RE = re.compile(
    r"\b(?:Grenades?|Crossbows?|Bolts?|Ammunition|Totems?|Minions?|Traps?|Mines?|Ballistas?|Companions?)\b",
    re.IGNORECASE,
)
_LOREWEAVE_WARCRY_RE = re.compile(r"\b(?:Warcry|Warcries)\b", re.IGNORECASE)

_COSMETIC_LINE_RE = re.compile(
    r"^(?:Has \d+ Augment Sockets? \(Hidden\)|Corrupted|Sanctified|Mirrored|Unmodifiable|Extra gore|"
    r"Has \d+ Socket[s]?|Only Soul Cores can be Socketed in this item|"
    r"(?:\d+(?:\.\d+)?%|\(\s*\d+(?:\.\d+)?\s*[—–-]\s*\d+(?:\.\d+)?\s*\)%)\s+increased Light Radius|"
    r"Grants Skill:\s*(?:Parry|Spear Throw|Raise Shield|Chaos Bolt|Impurity))$",
    re.IGNORECASE,
)

_MULTI_VARIANT_EQUIPMENT_UNIQUES: frozenset[str] = frozenset(
    {
        "Byrnabas",
        "Caged Mammoth",
        "The Fallen Formation",
        "The Auspex",
        "The Vertex",
        "Grip of Kulemak",
    }
)

# Morior Invictus 10-entry datamined pool (verified against live poe2db.tw/us/Morior_Invictus).
_MORIOR_META_MOD_TOKENS: tuple[str, ...] = (
    "all elemental resistances",
    "to spirit",
    "all attributes",
    "global armour, evasion and energy shield",
    "chaos resistance",
)

_ATZIRI_CROSS_SLOT_TARGETS: tuple[str, ...] = ("Helmet", "Gloves", "Boots", "Shield")
_ATZIRI_TARGET_STAT_HINTS: Mapping[str, tuple[str, ...]] = {
    "Boots": ("inc_ms", "move_speed", "item_rarity", "ev_flat", "flat_ev", "global_flat_ev", "evasion"),
    "Gloves": (
        "inc_as",
        "inc_attack_speed",
        "aps_pct",
        "attack_speed",
        "inc_skill_speed",
        "phys_pct",
        "inc_phys",
        "crit_mult_flat",
        "crit_multi",
        "inc_crit_dmg",
    ),
    "Helmet": (
        "inc_crit",
        "crit_chance_inc",
        "spirit",
        "fire_res",
        "cold_res",
        "light_res",
        "chaos_res",
        "all_ele_res",
    ),
    "Shield": (
        "ar_flat",
        "flat_ar",
        "global_flat_ar",
        "armour",
        "max_life",
        "flat_life",
        "life",
        "inc_armour",
        "fire_res",
        "cold_res",
        "light_res",
        "all_ele_res",
    ),
}

_FORWARD_REDUCED_OR_LESS_RE = re.compile(
    r"\b(?:"
    r"less\s+(?:[a-z]+\s+){0,2}damage\s+taken"
    r"|reduced\s+(?:[a-z]+\s+){0,2}damage\s+taken"
    r"|reduced\s+attribute\s+requirements"
    r"|reduced\s+cooldown(?!\s+recovery)"
    r"|reduced\s+mana\s+cost(?!\s+efficiency)"
    r"|less\s+cost"
    r"|reduced\s+cost(?!\s+efficiency)"
    r"|reduced\s+spirit\s+cost"
    r"|reduced\s+reservation"
    r"|less\s+reservation"
    r"|reduced\s+charm\s+charges\s+used"
    r"|reduced\s+effect\s+of\s+(?:chill|shock|ignite|freeze|curses?)"
    r"|reduced\s+magnitude\s+of\s+(?:ignite|chill|shock|freeze|bleed|poison)\s+on\s+you"
    r"|reduced\s+critical\s+damage\s+bonus\s+against\s+you"
    r"|hits\s+against\s+you\s+have\b[^\n]*\breduced\b"
    r"|reduced\s+duration\s+of\s+(?:chill|shock|ignite|freeze|curses?)\s+on\s+you"
    r"|reduced\s+duration\s+of\s+debuffs"
    r"|reduced\s+(?:enemy\s+)?stun\s+threshold"
    r"|less\s+duration"
    r")\b",
    re.IGNORECASE,
)

_INVERTED_DOWNSIDE_RE = re.compile(
    r"\b(?:"
    r"reduced\s+movement\s+speed"
    r"|increased\s+(?:[a-z]+\s+){0,2}damage\s+taken"
    r"|reduced\s+maximum\s+(?:life|mana|energy\s+shield)"
    r"|reduced\s+global\b"
    r"|take\s+.*%\s+of\s+damage\s+from\s+blocked\s+hits"
    r"|take\s+.*%\s+of\s+mana\s+costs\s+you\s+pay\s+for\s+skills\s+as\s+[a-z]+\s+damage"
    r"|damage\s+taken[^\n]*bypasses\s+energy\s+shield"
    r"|reduced\s+attack\s+damage\b"
    r"|reduced\s+duration\s+of\s+ignite,\s*shock\s+and\s+chill"
    r"|reduced\s+rarity\s+of\s+items\s+found"
    r"|reduced\s+charm\s+charges\s+gained"
    r"|reduced\s+charm\s+effect\s+duration"
    r"|reduced\s+endurance,\s*frenzy\s+and\s+power\s+charge\s+duration"
    r"|reduced\s+(?:endurance|frenzy|power)\s+charge\s+duration"
    r"|reduced\s+critical\s+damage\s+bonus(?!\s+against\s+you)"
    r"|reduced\s+(?:mana\s+)?cost\s+efficiency"
    r"|reduced\s+cold\s+damage"
    r"|reduced\s+presence\s+area\s+of\s+effect"
    r"|reduced\s+energy\s+shield\s+recharge\s+rate"
    r"|reduced\s+flask\s+life\s+recovery\s+rate"
    r"|reduced\s+recovery\s+rate"
    r"|reduced\s+maximum\s+charges"
    r"|reduced\s+light\s+radius"
    r"|reduced\s+ignite\s+duration\s+on\s+enemies"
    r"|reduced\s+reload\s+speed"
    r"|reduced\s+cooldown\s+recovery(?:\s+rate)?"
    r"|reduced\s+attack\s+and\s+cast\s+speed"
    r"|reduced\s+(?:attack|cast|skill)\s+speed"
    r"|reduced\s+amount\s+recovered"
    r"|increased\s+(?:mana\s+)?cost(?!\s+efficiency)"
    r"|increased\s+(?:flask\s+|charm\s+)?charges\s+(?:per\s+use|used)"
    r"|(?:minions?\s+revive|leech\s+life)\b[^\n]*\bslower\b"
    r"|less\s+(?:armour|evasion|energy\s+shield|life|mana|damage)\b"
    r")\b|\bless\s+",
    re.IGNORECASE,
)

_STAT_KEY_TO_ALIASES: Mapping[str, tuple[str, ...]] = {
    "flat_life": ("life", "max_life", "ehp"),
    "max_life": ("life", "flat_life", "ehp"),
    "life": ("flat_life", "max_life", "ehp"),
    "inc_life": ("life", "max_life", "ehp"),
    "flat_es": ("es", "max_es", "global_flat_es", "ehp"),
    "global_flat_es": ("es", "flat_es", "max_es", "ehp"),
    "max_es": ("es", "flat_es", "ehp"),
    "es_flat": ("es", "flat_es", "global_flat_es", "ehp"),
    "es": ("flat_es", "max_es", "global_flat_es", "ehp"),
    "inc_es": ("es", "max_es", "ehp"),
    "es_pct": ("inc_es", "es", "ehp"),
    "flat_ev": ("evasion", "global_flat_ev", "ehp"),
    "global_flat_ev": ("evasion", "flat_ev", "ehp"),
    "ev_flat": ("evasion", "flat_ev", "global_flat_ev", "ehp"),
    "evasion": ("flat_ev", "global_flat_ev", "ehp"),
    "inc_evasion": ("evasion", "ehp"),
    "ev_pct": ("inc_evasion", "evasion", "ehp"),
    "flat_ar": ("armour", "global_flat_ar", "ehp"),
    "global_flat_ar": ("armour", "flat_ar", "ehp"),
    "ar_flat": ("armour", "flat_ar", "global_flat_ar", "ehp"),
    "armour": ("flat_ar", "global_flat_ar", "ehp"),
    "inc_armour": ("armour", "ehp"),
    "ar_pct": ("inc_armour", "armour", "ehp"),
    "inc_as": ("attack_speed", "aps_pct", "dps"),
    "aps_pct": ("attack_speed", "inc_as", "dps"),
    "attack_speed": ("inc_as", "aps_pct", "dps"),
    "inc_skill_speed": ("attack_speed", "inc_as", "dps"),
    "inc_crit": ("crit_chance_inc", "dps"),
    "crit_chance_inc": ("inc_crit", "dps"),
    "crit_mult_flat": ("crit_multi", "inc_crit_dmg", "dps"),
    "inc_crit_dmg": ("crit_multi", "crit_mult_flat", "dps"),
    "crit_multi": ("crit_mult_flat", "inc_crit_dmg", "dps"),
    "phys_pct": ("inc_phys", "inc_attack", "dps"),
    "inc_phys": ("phys_pct", "inc_attack", "dps"),
    "weapon_dps": ("dps", "inc_attack"),
    "pdps": ("dps", "inc_phys", "inc_attack"),
    "edps": ("dps", "inc_ele", "inc_attack"),
    "inc_ele_attack_dmg": ("inc_ele", "inc_attack", "dps"),
    "inc_fire": ("inc_ele", "dps"),
    "inc_cold": ("inc_ele", "dps"),
    "inc_light": ("inc_ele", "dps"),
    "inc_chaos": ("dps",),
    "inc_generic_dmg": ("inc_attack", "inc_ele", "inc_phys", "dps"),
    "melee_gem_lv": ("inc_attack", "dps"),
    "spell_gem_lv": ("inc_ele", "dps"),
    "projectile_gem_lv": ("inc_attack", "dps"),
    "inc_ms": ("move_speed",),
    "move_speed": ("inc_ms",),
    "max_fire_res": ("fire_res", "ehp"),
    "max_cold_res": ("cold_res", "ehp"),
    "max_light_res": ("light_res", "ehp"),
    "fire_res": ("all_ele_res", "ehp"),
    "cold_res": ("all_ele_res", "ehp"),
    "light_res": ("all_ele_res", "ehp"),
    "chaos_res": ("ehp",),
    "flat_mana": ("mana", "max_mana"),
    "flat_acc": ("accuracy",),
}

_DEFENCE_STAT_KEYS: frozenset[str] = frozenset(
    {
        "max_life",
        "max_es",
        "inc_life",
        "inc_es",
        "inc_armour",
        "inc_evasion",
        "ar_flat",
        "ar_pct",
        "ev_flat",
        "ev_pct",
        "es_flat",
        "es_pct",
        "global_flat_ar",
        "global_flat_ev",
        "global_flat_es",
        "fire_res",
        "cold_res",
        "light_res",
        "chaos_res",
        "all_ele_res",
        "max_fire_res",
        "max_cold_res",
        "max_light_res",
        "loreweave_max_res",
        "life_regen",
        "block_chance",
    }
)


@functools.lru_cache(maxsize=1)
def _load_uniques_catalog_cached() -> dict[str, dict[str, Any]]:
    """Load and cache all 501 equippable uniques from ``data/poe2db_1.0/uniques_1.0.json``."""
    raw = json.loads(_UNIQUES_JSON_PATH.read_text(encoding="utf-8"))
    uniques = raw.get("uniques", {})
    if not isinstance(uniques, dict):
        return {}
    return uniques


def load_uniques_catalog() -> dict[str, dict[str, Any]]:
    """Load and cache all 501 equippable uniques (returns a deep defensive copy)."""
    return copy.deepcopy(_load_uniques_catalog_cached())


@functools.lru_cache(maxsize=1)
def _load_corrupted_implicits_by_key() -> dict[str, tuple[str, ...]]:
    """Load and cache PoE2 1.0+ corrupted implicit lines keyed by ``weight_key``."""
    if not _SPECIAL_MODS_JSON_PATH.is_file():
        return {}
    raw = json.loads(_SPECIAL_MODS_JSON_PATH.read_text(encoding="utf-8"))
    entries = raw.get("corrupted_implicits", ())
    if not isinstance(entries, list):
        return {}
    by_key: dict[str, list[str]] = {}
    seen_per_key: dict[str, set[str]] = {}
    for mod in entries:
        if not isinstance(mod, Mapping):
            continue
        lines = mod.get("lines") or ()
        if not lines:
            continue
        line = str(lines[0]).strip()
        if not line:
            continue
        w_keys = mod.get("weight_key") or ()
        w_vals = mod.get("weight_val") or ()
        for wk, wv in zip(w_keys, w_vals):
            if float(wv or 0.0) <= 0.0:
                continue
            key = str(wk)
            seen = seen_per_key.setdefault(key, set())
            if line in seen:
                continue
            seen.add(line)
            by_key.setdefault(key, []).append(line)
    return {k: tuple(v) for k, v in by_key.items()}


def _policy_sensitivity(raw_sens: str | None) -> str:
    s = str(raw_sens or "normal").strip().lower()
    if s in rp.UNIQUE_SENSITIVITY_ROLL_CAPS:
        return s
    return "normal"


def _policy_tier(stage: StageSpec) -> str:
    return "early" if stage.is_campaign else stage.tier


def _roll_cap_for_stage(stage: StageSpec, sensitivity: str) -> float:
    base_cap = rp.unique_roll_cap_for_tier(_policy_tier(stage), sensitivity)
    if stage.is_campaign:
        return min(0.50, base_cap)
    return base_cap


def _is_cosmetic_line(line: str) -> bool:
    s = line.strip()
    if not s:
        return True
    return _COSMETIC_LINE_RE.match(s) is not None


def _is_decimal_str(s: str) -> bool:
    return "." in s


_REDUCED_OR_LESS_RE = re.compile(r"\b(?:reduced|less)\b", re.IGNORECASE)
_SECONDS_TO_COOLDOWN_RE = re.compile(r"\bseconds?\s+to\s+cooldown\b", re.IGNORECASE)
_NEG_PCT_REDUCED_RE = re.compile(r"-(\d+(?:\.\d+)?)%\s+reduced\b", re.IGNORECASE)
_NEG_PCT_LESS_RE = re.compile(r"-(\d+(?:\.\d+)?)%\s+less\b", re.IGNORECASE)
_CULT_SKELETON_RE = re.compile(r"\([^)]*\)|\d+(?:\.\d+)?")


def is_inverted_downside_line(line: str) -> bool:
    """Return True when ``(min—max)`` in ``line`` interpolates ``hi -> lo`` (lower numeric value = better)."""
    if _FORWARD_REDUCED_OR_LESS_RE.search(line) is not None:
        return False
    # Catch explicit descending-to-negative reduced/less ranges like `(60—-60)% reduced ...`.
    if _REDUCED_OR_LESS_RE.search(line) is not None:
        for m in _RANGE_PATTERN.finditer(line):
            if float(m.group(1)) > float(m.group(2)) and float(m.group(2)) < 0.0:
                return True
    # Negative cooldown delta lines like `Skills have (-2—-1) seconds to Cooldown` (`-2s` is strictly better).
    if _SECONDS_TO_COOLDOWN_RE.search(line) is not None:
        for m in _RANGE_PATTERN.finditer(line):
            if float(m.group(1)) < 0.0 and float(m.group(2)) < 0.0:
                return True
    return _INVERTED_DOWNSIDE_RE.search(line) is not None


def resolve_roll_ranges(line: str, roll_pos: float) -> tuple[str, list[float]]:
    """Resolve ``(min—max)`` / ``(min-max)`` ranges in a PoE2 1.0+ mod line at normalized ``roll_pos``.

    ``roll_pos`` is clamped to ``[0.0, 1.0]``. Always normalizes ``lo, hi = min(a, b), max(a, b)``:
    - Forward buffs (including ``less Damage taken``, ``reduced Attribute Requirements``,
      ``reduced Cooldown``, ``reduced Mana Cost``, ``less Cost``) interpolate ``lo -> hi``
      (higher magnitude = better).
    - Downsides (``reduced Movement Speed``, ``increased Damage taken``, ``reduced maximum Life``,
      ``reduced Global...``, ``take X% of damage from Blocked Hits``, ``reduced Duration of Ignite,
      Shock and Chill``, ``reduced Rarity``, ``less Damage`` etc.) interpolate ``hi -> lo``
      (lower magnitude = better).
    """
    pos = max(0.0, min(1.0, float(roll_pos)))
    is_inverted_downside = is_inverted_downside_line(line)
    values: list[float] = []

    def _replace(match: re.Match[str]) -> str:
        s_lo, s_hi = match.group(1), match.group(2)
        a = float(s_lo)
        b = float(s_hi)
        lo, hi = min(a, b), max(a, b)
        if lo == hi:
            val = lo
        elif is_inverted_downside:
            val = hi + (lo - hi) * pos
        else:
            val = lo + (hi - lo) * pos

        if not _is_decimal_str(s_lo) and not _is_decimal_str(s_hi):
            val_out = float(math.ceil(val - 1e-9)) if is_inverted_downside else float(math.floor(val + 1e-9))
            values.append(val_out)
            return str(int(val_out))

        decs = max(
            len(s_lo.split(".", 1)[1]) if "." in s_lo else 0,
            len(s_hi.split(".", 1)[1]) if "." in s_hi else 0,
        )
        scale = 10.0**decs
        val_out = (
            math.ceil(val * scale - 1e-9) / scale if is_inverted_downside else math.floor(val * scale + 1e-9) / scale
        )
        values.append(val_out)
        formatted = f"{val_out:.{decs}f}".rstrip("0").rstrip(".")
        return formatted if formatted else "0"

    resolved = _RANGE_PATTERN.sub(_replace, line)
    resolved = resolved.replace("+-", "-")
    resolved = _NEG_PCT_REDUCED_RE.sub(r"\1% increased", resolved)
    resolved = _NEG_PCT_LESS_RE.sub(r"\1% more", resolved)
    return resolved, values


@functools.lru_cache(maxsize=8192)
def _line_parses_cleanly(line: str, is_weapon: bool, is_armour: bool) -> bool:
    s = line.strip()
    if _is_cosmetic_line(s):
        return True
    if im.is_safe_non_combat_line(s):
        return True
    resolved, _ = resolve_roll_ranges(s, 0.5)
    if im.is_safe_non_combat_line(resolved):
        return True
    loc: dict[str, float] = {}
    glob: dict[str, float] = {}
    try:
        im.parse_mod_line(resolved, is_weapon, is_armour, loc, glob)
    except ValueError:
        return False
    return bool(loc or glob)


@functools.lru_cache(maxsize=1024)
def is_unique_modeled_and_safe(unique_name: str) -> bool:
    """Strictly fail-closed check whether ``unique_name`` is modeled and safe for synthesis.

    - Returns ``False`` if unknown or ``classification == "fail_closed_unmodeled"``.
    - Returns ``True`` if ``unique_name`` is in ``MODELED_BESPOKE_UNIQUES`` or
      ``_JEWEL_ENGINE_UNIQUES``.
    - Returns ``True`` if ``unique_primitives.is_unique_primitive_modeled(unique_name)`` is ``True``.
    - For ``generic_ready`` / ``needs_generic_parser``: returns ``True`` only if every
      non-cosmetic implicit/explicit line either parses cleanly with ``im.parse_mod_line``
      (using integer mid-roll rounding) or returns ``True`` from ``im.is_safe_non_combat_line``.
    - Returns ``False`` for all other classifications.
    """
    entry = _load_uniques_catalog_cached().get(unique_name)
    if entry is None:
        return False
    cls = str(entry.get("classification", "")).strip()
    if up.is_unique_primitive_modeled(unique_name):
        return True
    if cls == "fail_closed_unmodeled":
        return False
    if unique_name in MODELED_BESPOKE_UNIQUES or unique_name in _JEWEL_ENGINE_UNIQUES:
        return True
    if cls not in ("generic_ready", "needs_generic_parser"):
        return False

    item_class = str(entry.get("item_class", ""))
    is_weapon = item_class in im.WEAPON_CLASSES
    is_armour = item_class in im.ARMOUR_CLASSES

    for line in (*entry.get("implicit_lines", ()), *entry.get("explicit_lines", ())):
        if not _line_parses_cleanly(str(line), is_weapon, is_armour):
            return False
    return True


def _get_or_make_base_def(entry: Mapping[str, Any]) -> im.BaseItemDef:
    base_name = str(entry.get("base_name", ""))
    all_bases = cat.all_base_items()
    if base_name in all_bases:
        return all_bases[base_name]
    return im.BaseItemDef(
        base_name=base_name,
        item_class=str(entry.get("item_class", "Body Armours")),
        req_lv=int(entry.get("req_lv", 1) or 1),
    )


def _combined_weights(
    stat_weights: Mapping[str, float],
    constraint_shadows: Mapping[str, float],
) -> dict[str, float]:
    out: dict[str, float] = {}
    for k, v in stat_weights.items():
        fv = float(v)
        if fv:
            out[k] = out.get(k, 0.0) + fv
    for k, v in constraint_shadows.items():
        fv = float(v)
        if fv:
            out[k] = out.get(k, 0.0) + fv
    return out


def _score_stats_dict(stats: Mapping[str, float], weights: Mapping[str, float]) -> float:
    total = 0.0
    for k, val in stats.items():
        fv = float(val)
        if not fv:
            continue
        if k in weights:
            total += fv * float(weights[k])
            continue
        if k == "all_ele_res":
            total += fv * (
                float(weights.get("fire_res", 0.0))
                + float(weights.get("cold_res", 0.0))
                + float(weights.get("light_res", 0.0))
            )
            if not any(rk in weights for rk in ("fire_res", "cold_res", "light_res")):
                total += fv * float(weights.get("ehp", 0.0))
            continue
        if k in ("all_attributes", "all_attrs"):
            total += fv * (
                float(weights.get("str", 0.0)) + float(weights.get("dex", 0.0)) + float(weights.get("int", 0.0))
            )
            continue
        for alias in _STAT_KEY_TO_ALIASES.get(k, ()):
            if alias in weights:
                total += fv * float(weights[alias])
                break
    return total


@functools.lru_cache(maxsize=2048)
def _parsed_line_ok(line: str, is_weapon: bool, is_armour: bool) -> bool:
    loc_t: dict[str, float] = {}
    glob_t: dict[str, float] = {}
    try:
        cat._parse_unified_mod_line(line, is_weapon, is_armour, loc_t, glob_t)
        return True
    except ValueError:
        return False


@functools.lru_cache(maxsize=2048)
def _parsed_score_line(
    line: str,
    is_weapon: bool,
    is_armour: bool,
    roll_pos: float,
) -> tuple[
    tuple[tuple[str, float], ...],
    tuple[tuple[str, float], ...],
    float,
    float,
    float,
    float,
    float,
]:
    resolved, _ = resolve_roll_ranges(line, roll_pos)
    loc: dict[str, float] = {}
    glob: dict[str, float] = {}
    try:
        im.parse_mod_line(resolved, is_weapon, is_armour, loc, glob)
    except ValueError:
        pass
    low = resolved.lower()
    fb_rarity = 0.0
    if "rarity of items found" in low and "item_rarity" not in glob:
        m = _FB_PCT_RE.search(resolved)
        if m:
            fb_rarity = float(m.group(1))
    fb_spirit = 0.0
    if "to spirit" in low and "spirit" not in glob:
        m = _FB_SPIRIT_RE.search(low)
        if m:
            fb_spirit = float(m.group(1))
    fb_all_ele_res = 0.0
    if "to all elemental resistances" in low and not any(rk in glob for rk in ("fire_res", "cold_res", "light_res")):
        m = _FB_ALL_ELE_RES_RE.search(low)
        if m:
            fb_all_ele_res = float(m.group(1))
    fb_all_attr = 0.0
    if "to all attributes" in low and "all_attributes" not in glob and "all_attrs" not in glob:
        m = _FB_ALL_ATTR_RE.search(low)
        if m:
            fb_all_attr = float(m.group(1))
    fb_global_def = 0.0
    if "global armour, evasion and energy shield" in low:
        m = _FB_PCT_RE.search(resolved)
        if m:
            fb_global_def = float(m.group(1))
    return (
        tuple(loc.items()),
        tuple(glob.items()),
        fb_rarity,
        fb_spirit,
        fb_all_ele_res,
        fb_all_attr,
        fb_global_def,
    )


def _score_line(
    line: str, is_weapon: bool, is_armour: bool, weights: Mapping[str, float], roll_pos: float = 0.5
) -> float:
    loc_items, glob_items, fb_rarity, fb_spirit, fb_all_ele_res, fb_all_attr, fb_global_def = _parsed_score_line(
        line, is_weapon, is_armour, float(roll_pos)
    )
    score = _score_stats_dict(dict(loc_items), weights) + _score_stats_dict(dict(glob_items), weights)
    if fb_rarity:
        score += fb_rarity * weights.get("item_rarity", 0.0)
    if fb_spirit:
        score += fb_spirit * weights.get("spirit", 0.0)
    if fb_all_ele_res:
        score += fb_all_ele_res * (
            weights.get("all_ele_res", 0.0)
            or (weights.get("fire_res", 0.0) + weights.get("cold_res", 0.0) + weights.get("light_res", 0.0))
        )
    if fb_all_attr:
        score += fb_all_attr * (
            weights.get("all_attributes", 0.0)
            + weights.get("all_attrs", 0.0)
            + weights.get("str", 0.0)
            + weights.get("dex", 0.0)
            + weights.get("int", 0.0)
        )
    if fb_global_def:
        score += fb_global_def * (
            weights.get("inc_armour", 0.0)
            + weights.get("inc_evasion", 0.0)
            + weights.get("inc_es", 0.0)
            + weights.get("armour", 0.0)
            + weights.get("evasion", 0.0)
            + weights.get("es", 0.0)
        )
    return score


_PRIMITIVE_TYPE_WEIGHT_HINTS: Mapping[str, tuple[str, ...]] = {
    "stat_per_stat": ("str", "dex", "int", "all_attributes", "all_attrs", "dps", "ehp", "flat_life", "flat_es"),
    "stat_conversion_pool": ("flat_life", "flat_es", "flat_mana", "mana", "armour", "evasion", "ehp"),
    "stat_modifier_applies_to": ("dps", "inc_attack", "inc_ele", "inc_phys", "ehp", "attack_speed"),
    "damage_conversion_global": ("dps", "inc_ele", "inc_fire", "inc_cold", "inc_light", "inc_chaos", "inc_phys"),
    "extra_damage_as": ("dps", "inc_ele", "inc_fire", "inc_cold", "inc_light", "inc_chaos", "inc_attack"),
    "damage_taken_as": ("ehp", "fire_res", "cold_res", "light_res", "chaos_res", "armour"),
    "flat_damage_added": ("dps", "inc_attack", "inc_ele", "pdps", "edps"),
    "res_override_or_cap": ("fire_res", "cold_res", "light_res", "chaos_res", "all_ele_res", "ehp"),
    "defence_mechanic_override": ("ehp", "flat_life", "flat_es", "armour", "evasion", "block_chance"),
    "ailment_interaction": ("dps", "inc_ele", "ehp", "fire_res", "cold_res", "light_res"),
    "crit_override": ("dps", "inc_crit", "crit_chance_inc", "crit_multi", "crit_mult_flat", "inc_crit_dmg"),
    "skill_cost_and_spirit": ("spirit", "mana", "max_mana", "flat_mana"),
    "leech_and_recoup": ("ehp", "flat_life", "mana", "max_life"),
    "keystone_grant": ("dps", "ehp", "spirit", "flat_life", "flat_es"),
    "presence_or_enemy_debuff": ("dps", "ehp", "inc_ele", "inc_attack", "spirit"),
    "conditional_state_override": ("dps", "ehp", "attack_speed", "inc_as", "move_speed", "inc_ms"),
    "socket_or_equipment_override": ("dps", "ehp", "spirit", "all_ele_res", "item_rarity"),
    "weapon_local_override": ("dps", "pdps", "edps", "inc_attack", "attack_speed", "inc_as", "crit_chance_inc"),
    "flask_or_charm_mechanic": ("ehp", "flat_life", "mana", "item_rarity", "move_speed"),
    "rage_or_charge_mechanic": ("dps", "inc_attack", "attack_speed", "inc_as", "crit_chance_inc", "ehp"),
    "damage_luck_roll": ("dps", "inc_light", "inc_ele", "inc_attack", "crit_chance_inc"),
    "self_damage_or_downside": ("ehp", "flat_life", "fire_res", "cold_res", "light_res", "chaos_res"),
}


def _extract_primitive_meta(name: str) -> tuple[bool, tuple[str, ...], frozenset[str], bool]:
    """Extract ``(has_primitives, primitive_types, primitive_tags, has_ele_only_ignore_enemy_res)``."""
    prims = up.get_unique_primitives(name)
    if not prims:
        return False, (), frozenset(), False
    types: list[str] = []
    seen_types: set[str] = set()
    tags: set[str] = set()
    has_ele_only_ign = False
    for entry in prims:
        if isinstance(entry, Mapping):
            ptype = str(entry.get("type", "")).strip().lower()
            if ptype:
                tags.add(ptype)
                if ptype not in seen_types:
                    seen_types.add(ptype)
                    types.append(ptype)
            params = entry.get("params")
            if isinstance(params, Mapping):
                if ptype == "res_override_or_cap" and params.get("ignore_enemy_res") is True:
                    el = str(params.get("element", "")).strip().lower()
                    if el in _ELEMENTAL_ONLY_RES_TOKENS:
                        has_ele_only_ign = True
                for pk, pv in params.items():
                    spk = str(pk).strip().lower()
                    if spk:
                        tags.add(spk)
                    if isinstance(pv, str):
                        spv = pv.strip().lower()
                        if spv:
                            tags.add(spv)
                    elif isinstance(pv, (list, tuple, set, frozenset)):
                        for sub in pv:
                            if isinstance(sub, str):
                                ssub = sub.strip().lower()
                                if ssub:
                                    tags.add(ssub)
        elif isinstance(entry, str):
            ptype = entry.strip().lower()
            if ptype:
                tags.add(ptype)
                if ptype not in seen_types:
                    seen_types.add(ptype)
                    types.append(ptype)
    return bool(prims), tuple(types), frozenset(tags), has_ele_only_ign


def _score_primitive_relevance(
    has_primitives: bool,
    primitive_types: tuple[str, ...],
    primitive_tags: frozenset[str],
    weights: Mapping[str, float],
    *,
    ele_to_chaos_active: bool = False,
    has_ele_only_ignore_enemy_res: bool = False,
) -> float:
    """Compute a strictly positive relevance score for uniques with modeled primitives.

    When ``ele_to_chaos_active`` is True, elemental-only ``ignore_enemy_res`` primitives
    (e.g. ``The Coming Calamity``) are dead and score ``0.0``.
    """
    if not has_primitives:
        return 0.0
    if ele_to_chaos_active and has_ele_only_ignore_enemy_res:
        return 0.0
    score = 0.0
    for ptype in primitive_types:
        hint_keys = _PRIMITIVE_TYPE_WEIGHT_HINTS.get(ptype, ())
        matched = sum(max(0.0, float(weights.get(k, 0.0))) for k in hint_keys)
        score += 1.0 + matched
    if weights and primitive_tags:
        for wk, wv in weights.items():
            fw = float(wv)
            if fw > 0.0 and wk.lower() in primitive_tags:
                score += fw
    return max(1.0, score)


_LIVE_PRICES_LOADER_REF: Any = None
_LIVE_PRICES_SNAP_REF: Any = None
_LIVE_PRICES_RAW_REF: Any = None
_LIVE_PRICES_RAW_LEN: int = -1
_LIVE_PRICES_CACHE: dict[str, float] | None = None


def _live_market_unique_prices() -> dict[str, float]:
    """Read base unique prices from live ``core.economy.load_market_snapshot().get('uniques', {})``."""
    global _LIVE_PRICES_LOADER_REF, _LIVE_PRICES_SNAP_REF, _LIVE_PRICES_RAW_REF
    global _LIVE_PRICES_RAW_LEN, _LIVE_PRICES_CACHE
    loader = econ.load_market_snapshot
    snap = loader()
    raw = snap.get("uniques") if isinstance(snap, Mapping) else None
    raw_len = len(raw) if isinstance(raw, Mapping) else -1
    if (
        _LIVE_PRICES_CACHE is not None
        and loader is _LIVE_PRICES_LOADER_REF
        and snap is _LIVE_PRICES_SNAP_REF
        and raw is _LIVE_PRICES_RAW_REF
        and raw_len == _LIVE_PRICES_RAW_LEN
    ):
        return _LIVE_PRICES_CACHE
    out: dict[str, float] = {}
    if isinstance(raw, Mapping):
        for nm, info in raw.items():
            if isinstance(info, Mapping):
                p = info.get("price_div")
            elif isinstance(info, (int, float)):
                p = info
            else:
                p = None
            if isinstance(p, (int, float)) and p > 0:
                out[econ._fold_name(str(nm))] = float(p)
    _LIVE_PRICES_LOADER_REF = loader
    _LIVE_PRICES_SNAP_REF = snap
    _LIVE_PRICES_RAW_REF = raw
    _LIVE_PRICES_RAW_LEN = raw_len
    _LIVE_PRICES_CACHE = out
    return out


def _resolve_base_unique_price(
    name: str,
    entry: Mapping[str, Any],
    *,
    live_prices: Mapping[str, float] | None = None,
    legacy_market: Mapping[str, float] | None = None,
) -> float:
    """Resolve base unique price: live snapshot first, then ``uniques_1.0.json``, then legacy catalog."""
    live = _live_market_unique_prices() if live_prices is None else live_prices
    live_val = live.get(econ._fold_name(name))
    if live_val is not None and live_val > 0.0:
        return float(live_val)
    price_raw = entry.get("market_price_div")
    if price_raw is not None:
        return float(price_raw)
    legacy = cat.load_unique_market_prices() if legacy_market is None else legacy_market
    return float(legacy.get(name, 0.0) or 0.0)


def _finalize_and_tag(
    *,
    name: str,
    slot: str,
    entry: Mapping[str, Any],
    ilvl: int,
    parsed_lines: Sequence[str],
    extra_lines: Sequence[str] = (),
    extra_global: Mapping[str, float] | None = None,
    price_div: float,
    base_price_div: float | None = None,
    variant_id: str,
    quality: int = 20,
    corrupted: bool = False,
    implicit_override: tuple[str, ...] | None = None,
    notes: str = "",
    has_vaal_extra_socket: bool = False,
    is_cultivated: bool = False,
    combo_synergy_count: int = 0,
) -> im.LiteralItem:
    bdef = _get_or_make_base_def(entry)
    req_lv = int(entry.get("req_lv", 1) or 1)
    is_weapon = bdef.item_class in im.WEAPON_CLASSES
    is_armour = bdef.item_class in im.ARMOUR_CLASSES
    safe_parsed: list[str] = []
    deferred_extra: list[str] = list(extra_lines)
    for ln in parsed_lines:
        s_ln = str(ln).strip()
        if not s_ln:
            continue
        if _parsed_line_ok(s_ln, is_weapon, is_armour):
            safe_parsed.append(s_ln)
        else:
            deferred_extra.append(s_ln)
    imp_eff_override: dict[str, float] | None = None
    if implicit_override:
        imp_loc: dict[str, float] = {}
        imp_glob: dict[str, float] = {}
        for imp_ln in implicit_override:
            s_imp = str(imp_ln).strip()
            if not s_imp:
                continue
            try:
                cat._parse_unified_mod_line(s_imp, is_weapon, is_armour, imp_loc, imp_glob)
            except ValueError:
                continue
        if imp_loc:
            for lk, lv in imp_loc.items():
                key = lk if lk.startswith("local_") else f"local_{lk}"
                imp_glob[key] = imp_glob.get(key, 0.0) + float(lv)
        if imp_glob:
            imp_eff_override = imp_glob
    item = im.LiteralItem(
        slot=slot,
        rarity="Unique",
        name=name,
        base_name=bdef.base_name,
        ilvl=ilvl,
        quality=quality,
        unique_lines=safe_parsed,
        corrupted=corrupted,
        is_corrupted=corrupted,
        implicit_lines_override=implicit_override,
        implicit_effects_override=imp_eff_override,
        notes=notes,
    )
    cat.finalize_unified_item(item, base_def=bdef, req_lv_override=req_lv)
    for ln in deferred_extra:
        item.unique_lines.append(ln)
    if extra_global:
        for k, v in extra_global.items():
            item.computed_global[k] = float(v)
    if "socket_count" not in item.computed_global:
        _sock_rest = str(entry.get("socket_type_restriction") or "").strip().lower()
        if _sock_rest == "jewel":
            item.computed_global["socket_count"] = 0.0
        elif int(entry.get("innate_sockets") or 0) > 0:
            item.computed_global["socket_count"] = float(int(entry["innate_sockets"]))
    item.computed_global["_unique_price_div"] = float(price_div)
    item.computed_global["_unique_base_price_div"] = float(base_price_div if base_price_div is not None else price_div)
    if has_vaal_extra_socket:
        item.computed_global["_unique_has_vaal_extra_socket"] = 1.0
    if is_cultivated:
        item.computed_global["_unique_is_cultivated"] = 1.0
    if combo_synergy_count:
        item.computed_global["_unique_combo_synergy_count"] = float(combo_synergy_count)
    return item


def _budget_ok(price_div: float, remaining_budget_div: float | None) -> bool:
    if remaining_budget_div is None:
        return True
    return float(price_div) <= float(remaining_budget_div) + 1e-9


def _build_meta(
    *,
    variant_id: str,
    price_div: float,
    roll_pos: float,
    sensitivity: str,
    has_vaal_extra_socket: bool = False,
    is_cultivated: bool = False,
    combo_synergy_count: int = 0,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    meta: dict[str, Any] = {
        "variant_id": variant_id,
        "price_div": float(price_div),
        "roll_pos": float(roll_pos),
        "sensitivity": sensitivity,
        "has_vaal_extra_socket": bool(has_vaal_extra_socket),
        "is_cultivated": bool(is_cultivated),
        "combo_synergy_count": int(combo_synergy_count),
    }
    if extra:
        meta.update(extra)
    return meta


def _synthesize_morior_invictus(
    entry: Mapping[str, Any],
    slot: str,
    stage: StageSpec,
    weights: Mapping[str, float],
    remaining_budget_div: float | None,
) -> list[tuple[im.LiteralItem, float, dict[str, Any]]]:
    sensitivity = "high_combo_and_socket_dependent"
    cap = _roll_cap_for_stage(stage, sensitivity)
    pool = list(entry.get("random_mod_pool", ()))

    # Rank pool mods dynamically by stat_weights + constraint_shadows
    scored_mods: list[tuple[float, str]] = []
    for raw_mod in pool:
        s = _score_line(raw_mod, False, True, weights, roll_pos=cap)
        scored_mods.append((s, raw_mod))
    scored_mods.sort(key=lambda pair: (-pair[0], pair[1]))

    def _is_meta(raw_mod: str) -> bool:
        low = raw_mod.lower()
        return any(tok in low for tok in _MORIOR_META_MOD_TOKENS)

    def _make_variant(
        *,
        variant_id: str,
        socket_count: int,
        roll_pos: float,
        price_div: float,
        has_vaal_extra_socket: bool,
        chosen_mods: list[str],
        synergy_count: int,
    ) -> tuple[im.LiteralItem, float, dict[str, Any]] | None:
        if not _budget_ok(price_div, remaining_budget_div):
            return None
        errs = rp.validate_unique_variant_policy(
            _policy_tier(stage),
            name="Morior Invictus",
            price_div=price_div,
            sensitivity=sensitivity,
            has_vaal_extra_socket=has_vaal_extra_socket,
            combo_synergy_count=synergy_count,
            roll_positions=(roll_pos,),
        )
        if errs:
            return None
        base_line, _ = resolve_roll_ranges("(300—400)% increased Armour, Evasion and Energy Shield", roll_pos)
        resolved_mods = [resolve_roll_ranges(m, roll_pos)[0] for m in chosen_mods]
        parsed_lines = [base_line, *resolved_mods]
        extra_lines = [f"Has {socket_count} Augment Sockets (Hidden)"]
        extra_global: dict[str, float] = {
            "socket_count": float(socket_count),
            "morior_socket_count": float(socket_count),
        }
        item = _finalize_and_tag(
            name="Morior Invictus",
            slot=slot,
            entry=entry,
            ilvl=min(82, stage.ilvl_cap),
            parsed_lines=parsed_lines,
            extra_lines=extra_lines,
            extra_global=extra_global,
            price_div=price_div,
            variant_id=variant_id,
            corrupted=has_vaal_extra_socket,
            notes=f"Morior Invictus ({socket_count}s, roll={roll_pos:.2f})",
            has_vaal_extra_socket=has_vaal_extra_socket,
            combo_synergy_count=synergy_count,
        )
        meta = _build_meta(
            variant_id=variant_id,
            price_div=price_div,
            roll_pos=roll_pos,
            sensitivity=sensitivity,
            has_vaal_extra_socket=has_vaal_extra_socket,
            combo_synergy_count=synergy_count,
            extra={
                "socket_count": socket_count,
                "chosen_mods": resolved_mods,
                "chosen_mod_templates": chosen_mods,
            },
        )
        return (item, price_div, meta)

    out: list[tuple[im.LiteralItem, float, dict[str, Any]]] = []
    live_price = _resolve_base_unique_price("Morior Invictus", entry)

    # 4-socket Late/Chase variant (up to 2 meta synergy mods in Late)
    late_chosen: list[str] = []
    meta_used = 0
    for _score, raw_mod in scored_mods:
        if len(late_chosen) >= 3:
            break
        if _is_meta(raw_mod):
            if stage.tier != "chase" and meta_used >= 2:
                continue
            meta_used += 1
        late_chosen.append(raw_mod)
    late_roll = min(0.60, cap)
    late_price = max(live_price, 3.0 if meta_used <= 1 else (8.0 if stage.tier == "late" else 12.0))
    v4 = _make_variant(
        variant_id="morior_invictus_4s_mid",
        socket_count=4,
        roll_pos=late_roll,
        price_div=late_price,
        has_vaal_extra_socket=False,
        chosen_mods=late_chosen,
        synergy_count=min(2, meta_used),
    )
    if v4 is not None:
        out.append(v4)

    # Chase-only 5-socket Vaal corrupted variant with all 3 top synergy mods
    if stage.tier == "chase":
        chase_chosen = [raw_mod for _score, raw_mod in scored_mods[:3]]
        chase_syn = sum(1 for m in chase_chosen if _is_meta(m))
        v5 = _make_variant(
            variant_id="morior_invictus_5s_meta_3mod",
            socket_count=5,
            roll_pos=min(0.80, cap),
            price_div=max(live_price, 50.0),
            has_vaal_extra_socket=True,
            chosen_mods=chase_chosen,
            synergy_count=chase_syn,
        )
        if v5 is not None:
            out.append(v5)

    return out


def _rank_atziri_targets(weights: Mapping[str, float]) -> list[str]:
    """Return cross-slot targets ranked descending by weight score (deterministic tie-break)."""
    scored: list[tuple[float, int, str]] = []
    for idx, target in enumerate(_ATZIRI_CROSS_SLOT_TARGETS):
        hints = _ATZIRI_TARGET_STAT_HINTS.get(target, ())
        sc = sum(float(weights.get(k, 0.0)) for k in hints)
        scored.append((sc, -idx, target))
    scored.sort(key=lambda t: (t[0], t[1]), reverse=True)
    return [t[2] for t in scored]


def _synthesize_atziris_splendour(
    entry: Mapping[str, Any],
    slot: str,
    stage: StageSpec,
    weights: Mapping[str, float],
    remaining_budget_div: float | None,
) -> list[tuple[im.LiteralItem, float, dict[str, Any]]]:
    sensitivity = "high_combo_and_socket_dependent"
    cap = _roll_cap_for_stage(stage, sensitivity)
    ranked_targets = _rank_atziri_targets(weights)
    best_target = ranked_targets[0]
    out: list[tuple[im.LiteralItem, float, dict[str, Any]]] = []

    def _emit(
        *,
        variant_id: str,
        target: str,
        price_div: float,
        roll_pos: float,
        is_cultivated: bool,
        cult_mod_line: str | None = None,
        extra_cult_glob: Mapping[str, float] | None = None,
        no_attr_req: bool = True,
    ) -> None:
        if not _budget_ok(price_div, remaining_budget_div):
            return
        errs = rp.validate_unique_variant_policy(
            _policy_tier(stage),
            name="Atziri's Splendour",
            price_div=price_div,
            sensitivity=sensitivity,
            is_cultivated=is_cultivated,
            roll_positions=(roll_pos,),
        )
        if errs:
            return
        parsed_lines: list[str] = []
        if not is_cultivated:
            parsed_lines.append(
                resolve_roll_ranges("(80—120)% increased Armour, Evasion and Energy Shield", roll_pos)[0]
            )
            parsed_lines.append(resolve_roll_ranges("+(10—20)% to all Elemental Resistances", roll_pos)[0])
        elif cult_mod_line:
            parsed_lines.append(cult_mod_line)
        if no_attr_req:
            parsed_lines.append("Has no Attribute Requirements")

        target_phrase = target if target in ("Gloves", "Boots") else f"a {target}"
        extra_lines = [
            "Only Soul Cores can be Socketed in this item",
            f"This item gains bonuses from Socketed Soul Cores as though it was also {target_phrase}",
            "Skills from Corrupted Gems have 50% of Mana Costs Converted to Life Costs",
        ]

        extra_global: dict[str, float] = {
            "socket_count": 6.0,
            "only_soul_cores": 1.0,
            "mana_cost_to_life_corrupted": 50.0,
        }
        if no_attr_req:
            extra_global["no_attr_requirements"] = 1.0
        if extra_cult_glob:
            extra_global.update(extra_cult_glob)

        item = _finalize_and_tag(
            name="Atziri's Splendour",
            slot=slot,
            entry=entry,
            ilvl=min(82, stage.ilvl_cap),
            parsed_lines=parsed_lines,
            extra_lines=extra_lines,
            extra_global=extra_global,
            price_div=price_div,
            variant_id=variant_id,
            corrupted=is_cultivated,
            implicit_override=("+1 to Level of all Corrupted Skill Gems",),
            notes=f"Atziri's Splendour ({variant_id}, target={target})",
            is_cultivated=is_cultivated,
        )
        if no_attr_req:
            item.req_str = 0
            item.req_dex = 0
            item.req_int = 0
        else:
            # Cultivated variant loses "Has no Attribute Requirements"
            bdef = _get_or_make_base_def(entry)
            item.req_str = int(bdef.req_str)
            item.req_dex = int(bdef.req_dex)
            item.req_int = int(bdef.req_int)
        meta = _build_meta(
            variant_id=variant_id,
            price_div=price_div,
            roll_pos=roll_pos,
            sensitivity=sensitivity,
            is_cultivated=is_cultivated,
            extra={
                "socket_count": 6,
                "atziris_splendour_target": target,
            },
        )
        out.append((item, price_div, meta))

    def _variant_id_for_target(base_id: str, target: str) -> str:
        return base_id if target == best_target else f"{base_id}_{target.lower()}"

    # Base 6-socket Soul-Core-only: all 4 cross-slot targets in late/chase, top 2 in early/mid, best first.
    if stage.tier in ("late", "chase"):
        base_targets = ranked_targets
    elif stage.tier in ("early", "mid"):
        base_targets = ranked_targets[:2]
    else:
        base_targets = ranked_targets[:1]

    base_price = _resolve_base_unique_price("Atziri's Splendour", entry) or 0.04
    for target in base_targets:
        _emit(
            variant_id=_variant_id_for_target("atziris_splendour_base_6s", target),
            target=target,
            price_div=base_price,
            roll_pos=min(0.55, cap),
            is_cultivated=False,
            no_attr_req=True,
        )

    # Bound cultivated cross-slot variants to top 2 targets so synthesis stays fast.
    cult_targets = ranked_targets[:2]
    if stage.tier == "late":
        for target in cult_targets:
            _emit(
                variant_id=_variant_id_for_target("atziris_splendour_cult_cost_eff", target),
                target=target,
                price_div=8.0,
                roll_pos=min(0.70, cap),
                is_cultivated=True,
                cult_mod_line="16% increased Cost Efficiency",
                extra_cult_glob={"cost_efficiency": 16.0},
                no_attr_req=False,
            )
        for target in cult_targets:
            _emit(
                variant_id=_variant_id_for_target("atziris_splendour_cult_soul_core_effect", target),
                target=target,
                price_div=10.0,
                roll_pos=min(0.70, cap),
                is_cultivated=True,
                cult_mod_line="16% increased effect of Socketed Soul Cores",
                extra_cult_glob={"soul_core_effect_pct": 16.0},
                no_attr_req=False,
            )
    elif stage.tier == "chase":
        for target in cult_targets:
            _emit(
                variant_id=_variant_id_for_target("atziris_splendour_chase_cult", target),
                target=target,
                price_div=25.0,
                roll_pos=min(0.80, cap),
                is_cultivated=True,
                cult_mod_line="18% increased effect of Socketed Soul Cores",
                extra_cult_glob={"soul_core_effect_pct": 18.0},
                no_attr_req=False,
            )

    return out


def _synthesize_darkness_enthroned(
    entry: Mapping[str, Any],
    slot: str,
    stage: StageSpec,
    remaining_budget_div: float | None,
) -> list[tuple[im.LiteralItem, float, dict[str, Any]]]:
    sensitivity = "high_combo_and_socket_dependent"
    scale_by_tier = {"campaign": 70.0, "early": 70.0, "mid": 75.0, "late": 80.0, "chase": 90.0}
    price_by_tier = {"campaign": 0.01, "early": 0.01, "mid": 0.25, "late": 1.5, "chase": 10.0}
    scale = scale_by_tier[stage.tier]
    live_price = _resolve_base_unique_price("Darkness Enthroned", entry)
    price_div = max(live_price, price_by_tier[stage.tier])
    roll_pos = (scale - 50.0) / 50.0
    if not _budget_ok(price_div, remaining_budget_div):
        return []
    errs = rp.validate_unique_variant_policy(
        _policy_tier(stage),
        name="Darkness Enthroned",
        price_div=price_div,
        sensitivity=sensitivity,
        roll_positions=(roll_pos,),
    )
    if errs:
        return []
    variant_id = f"darkness_enthroned_{stage.tier}"
    item = _finalize_and_tag(
        name="Darkness Enthroned",
        slot=slot,
        entry=entry,
        ilvl=min(82, stage.ilvl_cap),
        parsed_lines=(
            f"{int(scale)}% increased effect of Socketed Augment Items",
            "This item gains bonuses from Socketed Items as though it was a Body Armour",
        ),
        extra_lines=("Has 2 Augment Sockets (Hidden)",),
        extra_global={
            "augment_also_body": 1.0,
            "socketed_augment_effect_pct": scale,
            "socket_count": 2.0,
        },
        price_div=price_div,
        variant_id=variant_id,
        quality=0,
        notes=f"Darkness Enthroned ({int(scale)}% effect, 2 Body Armour augment sockets)",
    )
    meta = _build_meta(
        variant_id=variant_id,
        price_div=price_div,
        roll_pos=roll_pos,
        sensitivity=sensitivity,
        extra={"socket_count": 2, "socketed_augment_effect_pct": scale},
    )
    return [(item, price_div, meta)]


def _synthesize_ingenuity(
    entry: Mapping[str, Any],
    slot: str,
    stage: StageSpec,
    remaining_budget_div: float | None,
) -> list[tuple[im.LiteralItem, float, dict[str, Any]]]:
    sensitivity = "high_roll_dependent"
    scale_by_tier = {"campaign": 24.0, "early": 24.0, "mid": 25.0, "late": 26.0, "chase": 28.0}
    price_by_tier = {"campaign": 0.04, "early": 0.04, "mid": 0.25, "late": 1.0, "chase": 5.0}
    scale = scale_by_tier[stage.tier]
    live_price = _resolve_base_unique_price("Ingenuity", entry)
    price_div = max(live_price, price_by_tier[stage.tier])
    roll_pos = (scale - 20.0) / 10.0
    if not _budget_ok(price_div, remaining_budget_div):
        return []
    errs = rp.validate_unique_variant_policy(
        _policy_tier(stage),
        name="Ingenuity",
        price_div=price_div,
        sensitivity=sensitivity,
        roll_positions=(roll_pos,),
    )
    if errs:
        return []
    variant_id = f"ingenuity_{stage.tier}"
    charm_gained_line, _ = resolve_roll_ranges("(-20—20)% reduced Charm Charges gained", roll_pos)
    charm_used_line, _ = resolve_roll_ranges("(-10—10)% reduced Charm Charges used", roll_pos)
    imp_lines = tuple(resolve_roll_ranges(str(ln), roll_pos)[0] for ln in entry.get("implicit_lines", ()))
    item = _finalize_and_tag(
        name="Ingenuity",
        slot=slot,
        entry=entry,
        ilvl=min(82, stage.ilvl_cap),
        parsed_lines=(
            f"{int(scale)}% increased bonuses gained from left Equipped Ring",
            f"{int(scale)}% increased bonuses gained from right Equipped Ring",
            charm_gained_line,
            charm_used_line,
        ),
        extra_lines=(),
        extra_global={"ingenuity_ring_eff_pct": scale},
        price_div=price_div,
        variant_id=variant_id,
        quality=0,
        implicit_override=imp_lines if imp_lines else None,
        notes=f"Ingenuity ({int(scale)}% left/right ring effect)",
    )
    meta = _build_meta(
        variant_id=variant_id,
        price_div=price_div,
        roll_pos=roll_pos,
        sensitivity=sensitivity,
        extra={"ingenuity_ring_eff_pct": scale},
    )
    return [(item, price_div, meta)]


# Priority-1 datamined Loreweave exotic modifier pool verified from
# https://poe2db.tw/us/Loreweave (#LoreweaveModifiers, 97 entries).
# Kept strictly to genuine entries from that pool that parse cleanly under PoE2 1.0 item_model;
# deduplicated strictly by mod family during selection (never two from the same family).
_LOREWEAVE_EXOTIC_POOL_LINES: tuple[tuple[str, str], ...] = (
    ("+(10—20)% of Armour also applies to Chaos Damage", "Blackheart"),
    ("+(0—30)% of Armour also applies to Chaos Damage", "Blackheart"),
    ("You have Consecrated Ground around you while stationary", "Gifts from Above"),
    ("Gain (10—15)% of Damage as Extra Chaos Damage", "Ming's Heart"),
    ("Gain (0—25)% of Damage as Extra Chaos Damage", "Ming's Heart"),
    ("(10—15)% increased Quantity of Gold Dropped by Slain Enemies", "Perandus Seal"),
)


@functools.lru_cache(maxsize=1)
def _loreweave_mod_pool_cached() -> tuple[tuple[str, tuple[str, ...], bool], ...]:
    """Parse and cache the Priority-1 datamined Loreweave exotic modifier pool keyed by mod family."""
    seen_mods: set[str] = set()
    pool: list[tuple[str, tuple[str, ...], bool]] = []
    for raw_mod, _src_unique in _LOREWEAVE_EXOTIC_POOL_LINES:
        s_mod = str(raw_mod).strip()
        if not s_mod or s_mod in seen_mods or _is_cosmetic_line(s_mod):
            continue
        if _LOREWEAVE_OFF_ARCHETYPE_RE.search(s_mod):
            continue
        resolved_probe, _ = resolve_roll_ranges(s_mod, 0.8)
        if not _line_parses_cleanly(resolved_probe, False, True):
            continue
        loc: dict[str, float] = {}
        glob: dict[str, float] = {}
        try:
            im.parse_mod_line(resolved_probe, False, True, loc, glob)
        except ValueError:
            continue
        fam_key = tuple(sorted({*loc.keys(), *glob.keys()}))
        if not fam_key:
            continue
        seen_mods.add(s_mod)
        pool.append((s_mod, fam_key, _LOREWEAVE_WARCRY_RE.search(s_mod) is not None))
    return tuple(pool)


def _synthesize_loreweave(
    entry: Mapping[str, Any],
    slot: str,
    stage: StageSpec,
    weights: Mapping[str, float],
    remaining_budget_div: float | None,
) -> list[tuple[im.LiteralItem, float, dict[str, Any]]]:
    sensitivity = "high_combo_and_socket_dependent"
    cap = _roll_cap_for_stage(stage, sensitivity)
    max_res = 75.0 + 5.0 * cap
    live_price = _resolve_base_unique_price("Loreweave", entry)
    price_div = max(live_price, 25.0 if stage.tier == "chase" else 5.0)
    if not _budget_ok(price_div, remaining_budget_div):
        return []

    syn_count = 3 if stage.tier == "chase" else 2
    errs = rp.validate_unique_variant_policy(
        _policy_tier(stage),
        name="Loreweave",
        price_div=price_div,
        sensitivity=sensitivity,
        combo_synergy_count=syn_count,
        roll_positions=((max_res - 75.0) / 5.0,),
    )
    if errs:
        return []

    has_warcry_weight = any("warcry" in k.lower() and float(v) > 0.0 for k, v in weights.items())
    pool = _loreweave_mod_pool_cached()
    eligible_fams: set[tuple[str, ...]] = set()
    scored: list[tuple[float, str, tuple[str, ...]]] = []
    for s_mod, fam_key, is_warcry in pool:
        if is_warcry and not has_warcry_weight:
            continue
        eligible_fams.add(fam_key)
        sc = _score_line(s_mod, False, True, weights, roll_pos=cap)
        scored.append((sc, s_mod, fam_key))

    # Fail closed if fewer than 3 distinct mod families exist in the datamined exotic pool.
    if len(eligible_fams) < 3:
        return []

    scored.sort(key=lambda t: (-t[0], t[1]))
    chosen_raw: list[str] = []
    used_fams: set[tuple[str, ...]] = set()
    for _sc, s_mod, fam_key in scored:
        if fam_key in used_fams:
            continue
        used_fams.add(fam_key)
        chosen_raw.append(s_mod)
        if len(chosen_raw) >= 3:
            break
    if len(chosen_raw) < 3:
        return []
    chosen_resolved = [resolve_roll_ranges(m, cap)[0] for m in chosen_raw]

    base_lines = [
        resolve_roll_ranges(ln, cap)[0]
        for ln in entry.get("explicit_lines", ())
        if "Random 3 Unique Ring" not in ln and "Maximum Resistances" not in ln
    ]
    parsed_lines = [*base_lines, f"Your Maximum Resistances are {int(max_res)}%", *chosen_resolved]
    variant_id = "loreweave_chase_meta_combo" if stage.tier == "chase" else "loreweave_base"
    item = _finalize_and_tag(
        name="Loreweave",
        slot=slot,
        entry=entry,
        ilvl=min(82, stage.ilvl_cap),
        parsed_lines=parsed_lines,
        extra_global={"loreweave_max_res": max_res},
        price_div=price_div,
        variant_id=variant_id,
        notes=f"Loreweave ({int(max_res)}% Max Res, 3 ring mods)",
        combo_synergy_count=syn_count,
    )
    meta = _build_meta(
        variant_id=variant_id,
        price_div=price_div,
        roll_pos=cap,
        sensitivity=sensitivity,
        combo_synergy_count=syn_count,
        extra={"loreweave_max_res": max_res, "chosen_ring_mods": chosen_resolved},
    )
    return [(item, price_div, meta)]


def _synthesize_mageblood(
    entry: Mapping[str, Any],
    slot: str,
    stage: StageSpec,
    weights: Mapping[str, float],
    remaining_budget_div: float | None,
    *,
    max_variants: int = 2,
    constraint_shadows: Mapping[str, float] = {},
) -> list[tuple[im.LiteralItem, float, dict[str, Any]]]:
    if stage.tier != "chase":
        return []
    sensitivity = "high_roll_dependent"
    dup_eff = rp.MAGEBLOOD_DUPLICATE_EFFECT_CAP  # 40% cap per policy

    # Score each of the 14 Mage's Legacies by current weights
    leg_scores: dict[str, float] = {}
    for leg_name, (_tmpl, base_effs) in im.MAGEBLOOD_LEGACY_BASE.items():
        leg_scores[leg_name] = _score_stats_dict(base_effs, weights)

    top_legs = [name for name, _sc in sorted(leg_scores.items(), key=lambda kv: (-kv[1], kv[0]))[:6]]
    # Search best 4-tuple (duplicates allowed!) accounting for duplicate amplification
    best_tuple: tuple[str, ...] = ("Diamond", "Diamond", "Quicksilver", "Bismuth")
    best_score = -1e18
    for combo in itertools.combinations_with_replacement(top_legs, 4):
        distinct = set(combo)
        n_dups = 4 - len(distinct)
        mult = 1.0 + n_dups * (dup_eff / 100.0)
        sc = sum(leg_scores[leg] * mult for leg in distinct)
        if sc > best_score:
            best_score = sc
            best_tuple = combo

    live_price = _resolve_base_unique_price("Mageblood", entry)

    def _emit_variant(
        leg_tuple: tuple[str, ...],
        *,
        is_quicksilver_alt: bool = False,
        alt_tag: str | None = None,
    ) -> tuple[im.LiteralItem, float, dict[str, Any]] | None:
        if rp.validate_named_unique(
            "Mageblood",
            {"duplicate_effect": float(dup_eff), "charm_slots": float(rp.MAGEBLOOD_CHARM_SLOTS_CAP)},
            "chase",
        ):
            return None
        n_dups = 4 - len(set(leg_tuple))
        price_div = max(live_price, 450.0 if n_dups >= 2 else 250.0)
        if not _budget_ok(price_div, remaining_budget_div):
            return None
        mb_item = cat.make_unified_mageblood("chase", slot=slot, legacies=leg_tuple)
        mb_item.computed_global["mageblood_charm_slots"] = float(rp.MAGEBLOOD_CHARM_SLOTS_CAP)
        mb_item.computed_global["_unique_price_div"] = float(price_div)
        mb_item.computed_global["_unique_base_price_div"] = float(price_div)
        tag = alt_tag or ("quicksilver" if is_quicksilver_alt else None)
        if tag is not None:
            variant_id = f"mageblood_chase_{tag}_4dup_combo" if n_dups >= 2 else f"mageblood_chase_{tag}"
        else:
            variant_id = "mageblood_chase_4dup_combo" if n_dups >= 2 else "mageblood_chase_std"
        meta = _build_meta(
            variant_id=variant_id,
            price_div=price_div,
            roll_pos=0.60,
            sensitivity=sensitivity,
            extra={
                "legacies": list(leg_tuple),
                "n_duplicates": n_dups,
                "duplicate_effect_pct": dup_eff,
                "mageblood_charm_slots": rp.MAGEBLOOD_CHARM_SLOTS_CAP,
            },
        )
        return (mb_item, price_div, meta)

    ms_shadow_pos = (
        float(constraint_shadows.get("move_speed", 0.0) or 0.0) > 0.0
        or float(constraint_shadows.get("inc_ms", 0.0) or 0.0) > 0.0
    )
    iir_active = (
        float(weights.get("item_rarity", 0.0) or 0.0) > 0.0
        or float(constraint_shadows.get("item_rarity", 0.0) or 0.0) > 0.0
        or float(stage.min_item_rarity or 0.0) > 0.0
    )

    def _tuple_score(combo: tuple[str, ...]) -> float:
        distinct = set(combo)
        n_dups = 4 - len(distinct)
        mult = 1.0 + n_dups * (dup_eff / 100.0)
        return sum(leg_scores.get(leg, 0.0) * mult for leg in distinct)

    def _best_with_required(req_leg: str, fallback: tuple[str, ...]) -> tuple[str, ...]:
        req_legs = list(top_legs)
        if req_leg not in req_legs and req_leg in leg_scores:
            if req_legs:
                req_legs[-1] = req_leg
            else:
                req_legs.append(req_leg)
        best_r: tuple[str, ...] = fallback
        best_r_sc = -1e18
        for combo in itertools.combinations_with_replacement(req_legs, 4):
            if req_leg not in combo:
                continue
            sc = _tuple_score(combo)
            if sc > best_r_sc:
                best_r_sc = sc
                best_r = combo
        return best_r

    if max_variants <= 1 and ms_shadow_pos and "Quicksilver" not in best_tuple:
        qs_only = _emit_variant(
            _best_with_required("Quicksilver", ("Diamond", "Diamond", "Quicksilver", "Bismuth")),
            is_quicksilver_alt=True,
        )
        return [qs_only] if qs_only is not None else []

    if max_variants <= 2:
        out_sm: list[tuple[im.LiteralItem, float, dict[str, Any]]] = []
        primary = _emit_variant(best_tuple)
        if primary is not None:
            out_sm.append(primary)
        if "Quicksilver" not in best_tuple and (max_variants >= 2 or ms_shadow_pos):
            qs_alt = _emit_variant(
                _best_with_required("Quicksilver", ("Diamond", "Diamond", "Quicksilver", "Bismuth")),
                is_quicksilver_alt=True,
            )
            if qs_alt is not None:
                out_sm.append(qs_alt)
        return out_sm

    # Pareto-diverse candidate pool covering:
    # 1. linear-weight winner, 2. crit+speed+res, 3. crit+dmg+res,
    # 4. pure offensive (best of Silver+Sulphur vs Diamond+Silver),
    # 5. IIR-enabling when IIR shadow/weight/stage requirement is active,
    # 6. Quicksilver alt.
    pure_off_a: tuple[str, ...] = ("Diamond", "Diamond", "Silver", "Sulphur")
    pure_off_b: tuple[str, ...] = ("Diamond", "Diamond", "Diamond", "Silver")
    pure_off_primary, pure_off_alt = (
        (pure_off_a, pure_off_b) if _tuple_score(pure_off_a) >= _tuple_score(pure_off_b) else (pure_off_b, pure_off_a)
    )
    candidates: list[tuple[tuple[str, ...], str | None, bool]] = [
        (best_tuple, None, False),
        (pure_off_primary, "pure_off", False),
        (("Diamond", "Diamond", "Quicksilver", "Bismuth"), "quicksilver", True),
        (("Diamond", "Diamond", "Silver", "Bismuth"), "crit_speed_res", False),
        (("Diamond", "Diamond", "Sulphur", "Bismuth"), "crit_dmg_res", False),
    ]
    if iir_active:
        candidates.append((("Diamond", "Diamond", "Gold", "Bismuth"), "iir_res", False))
    # Additional distinct fallbacks so max_variants=6 stays full even when IIR is inactive or tuples overlap.
    candidates.append((pure_off_alt, "pure_off_alt", False))
    candidates.append((_best_with_required("Bismuth", ("Bismuth", "Bismuth", "Diamond", "Silver")), "bismuth", False))

    limit = max(1, int(max_variants))
    out: list[tuple[im.LiteralItem, float, dict[str, Any]]] = []
    seen_multisets: set[tuple[str, ...]] = set()
    for leg_tuple, alt_tag, is_qs in candidates:
        if len(out) >= limit:
            break
        canon = tuple(sorted(leg_tuple))
        if canon in seen_multisets:
            continue
        emitted = _emit_variant(leg_tuple, is_quicksilver_alt=is_qs, alt_tag=alt_tag)
        if emitted is not None:
            seen_multisets.add(canon)
            out.append(emitted)
    return out


def _synthesize_ventors_gamble(
    entry: Mapping[str, Any],
    slot: str,
    stage: StageSpec,
    remaining_budget_div: float | None,
) -> list[tuple[im.LiteralItem, float, dict[str, Any]]]:
    sensitivity = "high_roll_dependent"
    if stage.tier == "chase":
        price_div = 25.0
        roll_pos = 0.80
        variant_id = "ventors_gamble_chase"
    elif stage.tier == "late":
        price_div = 2.0
        roll_pos = 0.60
        variant_id = "ventors_gamble_late"
    elif stage.tier == "mid":
        price_div = 0.05
        roll_pos = 0.50
        variant_id = "ventors_gamble_mid"
    else:
        price_div = 0.02
        roll_pos = 0.45
        variant_id = f"ventors_gamble_{stage.tier}"

    life = math.floor(80.0 * roll_pos + 1e-9)
    spirit = math.floor(20.0 * roll_pos + 1e-9)
    f_res = math.floor(-40.0 + 80.0 * roll_pos + 1e-9)
    c_res = f_res
    l_res = f_res
    rarity = math.floor(-25.0 + 50.0 * roll_pos + 1e-9)
    eff_roll_pos = max(life / 80.0, spirit / 20.0, (f_res + 40.0) / 80.0, (rarity + 25.0) / 50.0)

    live_price = _resolve_base_unique_price("Ventor's Gamble", entry)
    price_div = max(live_price, price_div)
    if not _budget_ok(price_div, remaining_budget_div):
        return []
    if rp.validate_unique_variant_policy(
        _policy_tier(stage),
        name="Ventor's Gamble",
        price_div=price_div,
        sensitivity=sensitivity,
        roll_positions=(eff_roll_pos,),
    ):
        return []
    rarity_line = (
        f"{rarity}% increased Rarity of Items found" if rarity >= 0 else f"{abs(rarity)}% reduced Rarity of Items found"
    )
    parsed_lines = (
        f"+{life} to maximum Life",
        f"+{spirit} to Spirit",
        f"{f_res:+d}% to Fire Resistance",
        f"{c_res:+d}% to Cold Resistance",
        f"{l_res:+d}% to Lightning Resistance",
        rarity_line,
    )
    imp_lines = tuple(resolve_roll_ranges(str(ln), roll_pos)[0] for ln in entry.get("implicit_lines", ()))
    item = _finalize_and_tag(
        name="Ventor's Gamble",
        slot=slot,
        entry=entry,
        ilvl=min(82, stage.ilvl_cap),
        parsed_lines=parsed_lines,
        price_div=price_div,
        variant_id=variant_id,
        quality=0,
        implicit_override=imp_lines if imp_lines else None,
        notes=f"Ventor's Gamble ({variant_id})",
    )
    meta = _build_meta(
        variant_id=variant_id,
        price_div=price_div,
        roll_pos=roll_pos,
        sensitivity=sensitivity,
        extra={"life": life, "spirit": spirit, "res_each": f_res, "rarity": rarity},
    )
    return [(item, price_div, meta)]


def _synthesize_constricting_command(
    entry: Mapping[str, Any],
    slot: str,
    stage: StageSpec,
    remaining_budget_div: float | None,
) -> list[tuple[im.LiteralItem, float, dict[str, Any]]]:
    """Synthesize Constricting Command variants including the discrete -4 Surrounded breakpoint."""
    tier_policy = _policy_tier(stage)
    sensitivity = _policy_sensitivity(entry.get("price_sensitivity"))
    roll_pos = min(
        _roll_cap_for_stage(stage, sensitivity),
        rp.unique_roll_cap_for_tier(tier_policy, sensitivity),
    )
    base_price = _resolve_base_unique_price("Constricting Command", entry)
    life_line = resolve_roll_ranges("+(80—120) to maximum Life", roll_pos)[0]
    attr_line = resolve_roll_ranges("+(10—15) to all Attributes", roll_pos)[0]
    regen_line = resolve_roll_ranges("(8—12) Life Regeneration per second", roll_pos)[0]
    ilvl = min(82, stage.ilvl_cap)
    out: list[tuple[im.LiteralItem, float, dict[str, Any]]] = []

    def _emit_cc(
        *,
        variant_id: str,
        price_div: float,
        fewer_enemies: int,
        parsed_lines: list[str],
        is_cultivated: bool = False,
        corrupted: bool = False,
        corrupted_implicits: tuple[str, ...] = (),
        note_tag: str = "",
    ) -> None:
        if not _budget_ok(price_div, remaining_budget_div):
            return
        if corrupted_implicits and rp.validate_corruption_policy(
            stage.tier, str(entry.get("item_class", "Helmets")), True, False, corrupted_implicits
        ):
            return
        errs = rp.validate_unique_variant_policy(
            tier_policy,
            name="Constricting Command",
            price_div=price_div,
            sensitivity=sensitivity,
            is_cultivated=is_cultivated,
            roll_positions=(roll_pos,),
        )
        if errs:
            return
        item = _finalize_and_tag(
            name="Constricting Command",
            slot=slot,
            entry=entry,
            ilvl=ilvl,
            parsed_lines=parsed_lines,
            price_div=price_div,
            base_price_div=base_price,
            variant_id=variant_id,
            quality=20,
            corrupted=corrupted,
            notes=f"Constricting Command ({variant_id}{note_tag})",
            is_cultivated=is_cultivated,
        )
        if corrupted_implicits:
            item.is_corrupted = True
            item.corrupted = True
            item.corrupted_implicit_lines = corrupted_implicits
            bdef = _get_or_make_base_def(entry)
            saved_unique_meta = {k: float(v) for k, v in item.computed_global.items() if k.startswith("_unique_")}
            cat.finalize_unified_item(item, base_def=bdef, req_lv_override=int(entry.get("req_lv", 38) or 38))
            for uk, uv in saved_unique_meta.items():
                item.computed_global[uk] = uv
        extra_meta: dict[str, Any] = {"surrounded_fewer_enemies": int(fewer_enemies)}
        if corrupted or corrupted_implicits:
            extra_meta["is_corrupted"] = True
        if corrupted_implicits:
            extra_meta["corrupted_implicit_lines"] = corrupted_implicits
        meta = _build_meta(
            variant_id=variant_id,
            price_div=price_div,
            roll_pos=roll_pos,
            sensitivity=sensitivity,
            is_cultivated=is_cultivated,
            extra=extra_meta,
        )
        out.append((item, price_div, meta))

    # Standard 3-fewer base roll
    _emit_cc(
        variant_id="constricting_command_base",
        price_div=base_price,
        fewer_enemies=3,
        parsed_lines=[life_line, attr_line, regen_line, "Require 3 fewer enemies to be Surrounded"],
    )

    # Discrete 1-in-3 breakpoint: Require 4 fewer enemies to be Surrounded (enables boss Surrounded in Late/Chase!)
    if tier_policy in ("late", "chase"):
        price_4fewer = max(base_price * 6.0, 3.0) if tier_policy == "chase" else max(base_price * 5.0, 2.5)
        lines_4fewer = [life_line, attr_line, regen_line, "Require 4 fewer enemies to be Surrounded"]
        _emit_cc(
            variant_id="constricting_command_4fewer",
            price_div=price_4fewer,
            fewer_enemies=4,
            parsed_lines=lines_4fewer,
            note_tag=", -4 breakpoint",
        )

    if tier_policy == "chase":
        # Cultivated variant keeping -4 fewer & replacing flat Life regen with +24% Attack Damage while Surrounded
        _emit_cc(
            variant_id="constricting_command_cult_4fewer",
            price_div=12.0,
            fewer_enemies=4,
            parsed_lines=[
                life_line,
                attr_line,
                "24% increased Attack Damage while Surrounded",
                "Require 4 fewer enemies to be Surrounded",
            ],
            is_cultivated=True,
            corrupted=True,
            note_tag=", cultivated +24% atk surr",
        )
        _emit_cc(
            variant_id="constricting_command_4fewer_corrupt_spirit",
            price_div=price_4fewer + 2.0,
            fewer_enemies=4,
            parsed_lines=lines_4fewer,
            corrupted=True,
            corrupted_implicits=("+24 to Spirit",),
            note_tag=", corrupted +24 Spirit",
        )
        _emit_cc(
            variant_id="constricting_command_4fewer_corrupt_max_cold",
            price_div=price_4fewer + 1.5,
            fewer_enemies=4,
            parsed_lines=lines_4fewer,
            corrupted=True,
            corrupted_implicits=("+2% to Maximum Cold Resistance",),
            note_tag=", corrupted +2% max Cold Res",
        )

    return out


@functools.lru_cache(maxsize=512)
def _synthesize_static_unique_cached(
    unique_name: str,
    slot: str,
    stage_tier: str,
    stage_num: int,
    char_lv: int,
    ilvl_cap: int,
    is_campaign: bool,
) -> tuple[tuple[im.LiteralItem, float, dict[str, Any]], ...]:
    entry = _load_uniques_catalog_cached().get(unique_name)
    if entry is None:
        return ()

    dummy_stage = StageSpec(
        name=stage_tier,
        tier=stage_tier,
        stage_num=stage_num,
        char_lv=char_lv,
        ilvl_cap=ilvl_cap,
        passive_budget=0,
        asc_pts=0,
        max_support_tier=5,
        allow_lineage=True,
        max_links=6,
        budget_cap_div=None,
        require_ele_res_cap=False,
        min_pob_ehp=0.0,
        max_respec_from_prev=0,
    )
    if unique_name == "Darkness Enthroned":
        return tuple(_synthesize_darkness_enthroned(entry, slot, dummy_stage, None))
    if unique_name == "Ingenuity":
        return tuple(_synthesize_ingenuity(entry, slot, dummy_stage, None))
    if unique_name == "Ventor's Gamble":
        return tuple(_synthesize_ventors_gamble(entry, slot, dummy_stage, None))
    if unique_name == "Constricting Command":
        return tuple(_synthesize_constricting_command(entry, slot, dummy_stage, None))

    # Generic modeled unique synthesis
    sensitivity = _policy_sensitivity(entry.get("price_sensitivity"))
    roll_cap = _roll_cap_for_stage(dummy_stage, sensitivity)
    price_div = _resolve_base_unique_price(unique_name, entry)

    errs = rp.validate_unique_variant_policy(
        _policy_tier(dummy_stage),
        name=unique_name,
        price_div=price_div,
        sensitivity=sensitivity,
        roll_positions=(roll_cap,),
    )
    if errs:
        return ()

    parsed_lines, extra_lines, extra_global = _prepare_unique_lines(unique_name, entry, roll_cap, char_lv)
    imp_lines = tuple(resolve_roll_ranges(str(ln), roll_cap)[0] for ln in entry.get("implicit_lines", ()))
    variant_id = f"{unique_name.lower().replace(' ', '_').replace(chr(39), '')}_{stage_tier}"
    is_weapon_or_armour = str(entry.get("item_class", "")) in (im.WEAPON_CLASSES | im.ARMOUR_CLASSES)
    item = _finalize_and_tag(
        name=unique_name,
        slot=slot,
        entry=entry,
        ilvl=min(82, ilvl_cap),
        parsed_lines=parsed_lines,
        extra_lines=extra_lines,
        extra_global=extra_global or None,
        price_div=price_div,
        variant_id=variant_id,
        quality=20 if is_weapon_or_armour else 0,
        implicit_override=imp_lines if imp_lines else None,
        notes=f"{unique_name} ({stage_tier}, roll_cap={roll_cap:.2f})",
    )
    meta = _build_meta(
        variant_id=variant_id,
        price_div=price_div,
        roll_pos=roll_cap,
        sensitivity=sensitivity,
    )
    return ((item, price_div, meta),)


def _build_generic_variant(
    unique_name: str,
    entry: Mapping[str, Any],
    slot: str,
    stage: StageSpec,
    remaining_budget_div: float | None,
) -> list[tuple[im.LiteralItem, float, dict[str, Any]]]:
    sensitivity = _policy_sensitivity(entry.get("price_sensitivity"))
    roll_cap = _roll_cap_for_stage(stage, sensitivity)
    price_div = _resolve_base_unique_price(unique_name, entry)
    if price_div <= 0.0 and (remaining_budget_div is not None or (not stage.is_campaign and stage.tier != "chase")):
        return []
    if not _budget_ok(price_div, remaining_budget_div):
        return []

    errs = rp.validate_unique_variant_policy(
        _policy_tier(stage),
        name=unique_name,
        price_div=price_div,
        sensitivity=sensitivity,
        roll_positions=(roll_cap,),
    )
    if errs:
        return []

    parsed_lines, extra_lines, extra_global = _prepare_unique_lines(unique_name, entry, roll_cap, stage.char_lv)
    imp_lines = tuple(resolve_roll_ranges(str(ln), roll_cap)[0] for ln in entry.get("implicit_lines", ()))
    variant_id = f"{unique_name.lower().replace(' ', '_').replace(chr(39), '')}_{stage.tier}"
    is_weapon_or_armour = str(entry.get("item_class", "")) in (im.WEAPON_CLASSES | im.ARMOUR_CLASSES)
    item = _finalize_and_tag(
        name=unique_name,
        slot=slot,
        entry=entry,
        ilvl=min(82, stage.ilvl_cap),
        parsed_lines=parsed_lines,
        extra_lines=extra_lines,
        extra_global=extra_global or None,
        price_div=price_div,
        variant_id=variant_id,
        quality=20 if is_weapon_or_armour else 0,
        implicit_override=imp_lines if imp_lines else None,
        notes=f"{unique_name} ({stage.tier}, roll_cap={roll_cap:.2f})",
    )
    meta = _build_meta(
        variant_id=variant_id,
        price_div=price_div,
        roll_pos=roll_cap,
        sensitivity=sensitivity,
    )
    return [(item, price_div, meta)]


_VARIANT_SPACE_PCT_RE = re.compile(r"\s+%")
_VARIANT_SPACE_PLUS_RE = re.compile(r"\+\s+(\d)")
_VARIANT_REQ_LV_RE = re.compile(r"Level\s+(\d+)", re.IGNORECASE)
_VARIANT_REQ_ATTR_RE = re.compile(r"(\d+)\s+(Str|Dex|Int)\b", re.IGNORECASE)


def _normalize_variant_card_line(raw_line: str) -> str:
    s = " ".join(str(raw_line).split())
    s = _VARIANT_SPACE_PCT_RE.sub("%", s)
    s = _VARIANT_SPACE_PLUS_RE.sub(r"+\1", s)
    return s


def _synthesize_multi_variant_equipment(
    unique_name: str,
    entry: Mapping[str, Any],
    slot: str,
    stage: StageSpec,
    remaining_budget_div: float | None,
) -> list[tuple[im.LiteralItem, float, dict[str, Any]]]:
    """Synthesize explicit multi-variant PoE2 1.0.1 unique equipment items from ``variant_cards``."""
    sensitivity = _policy_sensitivity(entry.get("price_sensitivity"))
    roll_cap = _roll_cap_for_stage(stage, sensitivity)
    price_div = _resolve_base_unique_price(unique_name, entry)
    if price_div <= 0.0 and (remaining_budget_div is not None or (not stage.is_campaign and stage.tier != "chase")):
        return []
    if not _budget_ok(price_div, remaining_budget_div):
        return []

    errs = rp.validate_unique_variant_policy(
        _policy_tier(stage),
        name=unique_name,
        price_div=price_div,
        sensitivity=sensitivity,
        roll_positions=(roll_cap,),
    )
    if errs:
        return []

    cards = entry.get("variant_cards") or ()
    if not cards:
        return _build_generic_variant(unique_name, entry, slot, stage, remaining_budget_div)

    slug = unique_name.lower().replace(" ", "_").replace("'", "")
    is_weapon_or_armour = str(entry.get("item_class", "")) in (im.WEAPON_CLASSES | im.ARMOUR_CLASSES)
    variant_labels: Mapping[tuple[str, int], str] = {
        ("Byrnabas", 0): "lightning",
        ("Byrnabas", 1): "cold",
        ("Caged Mammoth", 0): "titan_mitts",
        ("Caged Mammoth", 1): "way_of_the_stonefist",
        ("The Fallen Formation", 0): "regen",
        ("The Fallen Formation", 1): "defences",
        ("The Fallen Formation", 2): "attack_dmg",
        ("The Auspex", 0): "base",
        ("The Auspex", 1): "raven_touched",
        ("The Vertex", 0): "skill_gems_no_req",
        ("The Vertex", 1): "equipment_no_req",
        ("Grip of Kulemak", 0): "0_desecrated",
        ("Grip of Kulemak", 1): "1_desecrated",
        ("Grip of Kulemak", 2): "2_desecrated",
        ("Grip of Kulemak", 3): "3_desecrated",
        ("Grip of Kulemak", 4): "4_desecrated",
    }

    out: list[tuple[im.LiteralItem, float, dict[str, Any]]] = []
    for raw_card in cards:
        v_idx = int(raw_card.get("variant_index", len(out)))
        req_str_raw = str(raw_card.get("requirements") or "")
        m_lv = _VARIANT_REQ_LV_RE.search(req_str_raw)
        v_req_lv = int(m_lv.group(1)) if m_lv else int(entry.get("req_lv", 1) or 1)
        if v_req_lv > int(stage.char_lv):
            continue
        if stage.is_campaign and v_req_lv > int(stage.ilvl_cap):
            continue

        raw_imps = [str(x) for x in (raw_card.get("implicits") or ())]
        raw_exps = [str(x) for x in (raw_card.get("explicits") or ())]
        imp_lines: list[str] = []
        for r_imp in raw_imps:
            for seg in r_imp.split("|"):
                seg_n = _normalize_variant_card_line(seg)
                if seg_n:
                    imp_lines.append(resolve_roll_ranges(seg_n, roll_cap)[0])

        parsed_lines: list[str] = []
        extra_lines: list[str] = []
        extra_global: dict[str, float] = {"_unique_variant_index": float(v_idx)}
        for r_exp in raw_exps:
            for seg in r_exp.split("|"):
                seg_n = _normalize_variant_card_line(seg)
                if not seg_n:
                    continue
                if _is_cosmetic_line(seg_n):
                    extra_lines.append(seg_n)
                else:
                    parsed_lines.append(resolve_roll_ranges(seg_n, roll_cap)[0])

        v_entry = dict(entry)
        v_entry["req_lv"] = v_req_lv
        v_quality = 20 if is_weapon_or_armour else 0
        if unique_name == "Caged Mammoth" and v_idx == 1:
            # 1.0.1 Way of the Stonefist / Fists of Stone variant (`Caged_Mammoth.txt:209-223`, `Version_1.0.1.txt:207`):
            # Uses `"Fists of Stone"` base (0 Armour, Req Lv 1, Unmodifiable).
            # Keep ONLY the clean per-level implicit lines in `imp_lines` (strip internal `local level requirement override [1]`)
            # and apply the flat per-2-levels EV/ES scaling directly via `extra_global` so export never duplicates lines.
            v_entry["base_name"] = "Fists of Stone"
            imp_lines = [ln for ln in imp_lines if "local level requirement override" not in ln.lower()]
            half_lv = max(1, int(stage.char_lv)) // 2
            extra_global["global_flat_ev"] = float(3 * half_lv)
            extra_global["global_flat_es"] = float(1 * half_lv)
            extra_global["way_of_the_stonefist_variant"] = 1.0
            extra_global["unmodifiable"] = 1.0
            extra_global["no_attr_requirements"] = 1.0
            extra_global["less_rage_effect_pct"] = 50.0
            v_quality = 0
        elif unique_name == "Byrnabas" and v_idx == 1:
            extra_global["byrnabas_cold_variant"] = 1.0
        elif unique_name == "The Auspex" and v_idx == 1:
            extra_global["raven_touched"] = 1.0
        elif unique_name == "The Vertex":
            extra_global["vertex_equipment_no_attr_req" if v_idx == 1 else "vertex_gems_no_attr_req"] = 1.0
        elif unique_name == "Grip of Kulemak":
            extra_global["desecrated_custom_mod_slots"] = float(v_idx)
        elif unique_name == "The Fallen Formation":
            extra_global["fallen_formation_aura_mode"] = float(v_idx)

        v_label = variant_labels.get((unique_name, v_idx), f"v{v_idx}")
        variant_id = f"{slug}_{v_label}_{stage.tier}"
        item = _finalize_and_tag(
            name=unique_name,
            slot=slot,
            entry=v_entry,
            ilvl=min(82, stage.ilvl_cap),
            parsed_lines=parsed_lines,
            extra_lines=extra_lines,
            extra_global=extra_global,
            price_div=price_div,
            variant_id=variant_id,
            quality=v_quality,
            implicit_override=tuple(imp_lines) if imp_lines else None,
            notes=f"{unique_name} [{v_label}] ({stage.tier}, roll_cap={roll_cap:.2f})",
        )
        if unique_name == "Caged Mammoth" and v_idx == 1:
            item.req_lv = 1
            item.req_str = 0
            item.req_dex = 0
            item.req_int = 0
        elif req_str_raw:
            for m_at in _VARIANT_REQ_ATTR_RE.finditer(req_str_raw):
                a_val = int(m_at.group(1))
                a_tok = m_at.group(2).lower()
                if a_tok == "str":
                    item.req_str = max(item.req_str, a_val)
                elif a_tok == "dex":
                    item.req_dex = max(item.req_dex, a_val)
                elif a_tok == "int":
                    item.req_int = max(item.req_int, a_val)
        meta = _build_meta(
            variant_id=variant_id,
            price_div=price_div,
            roll_pos=roll_cap,
            sensitivity=sensitivity,
            extra={"variant_index": v_idx, "variant_label": v_label},
        )
        out.append((item, price_div, meta))
    return out


def _append_corrupted_variants(
    variants: list[tuple[im.LiteralItem, float, dict[str, Any]]],
    entry: Mapping[str, Any],
    stage: StageSpec,
    weights: Mapping[str, float],
    remaining_budget_div: float | None,
) -> list[tuple[im.LiteralItem, float, dict[str, Any]]]:
    """Append up to 2 legal corrupted-implicit variants in late/chase while keeping uncorrupted base."""
    if stage.tier not in ("late", "chase") or not variants:
        return variants
    ic = str(entry.get("item_class", "")).strip()
    if ic in rp.UNCORRUPTIBLE_ITEM_CLASSES:
        return variants
    # Prefer the first uncorrupted, non-sanctified, modifiable base variant as the clone source.
    base_triple: tuple[im.LiteralItem, float, dict[str, Any]] | None = None
    for triple in variants:
        it = triple[0]
        if (
            not it.corrupted
            and not it.is_corrupted
            and not it.is_sanctified
            and it.computed_global.get("unmodifiable", 0.0) <= 0.0
        ):
            base_triple = triple
            break
    if base_triple is None:
        return variants

    keys = _ITEM_CLASS_TO_CORRUPT_KEYS.get(ic, ())
    if not keys:
        return variants
    by_key = _load_corrupted_implicits_by_key()
    is_weapon = ic in im.WEAPON_CLASSES
    is_armour = ic in im.ARMOUR_CLASSES
    corrupt_roll_pos = 0.75 if stage.tier == "chase" else 0.50
    tier_policy = _policy_tier(stage)
    slot_cap = rp.TIER_PER_SLOT_DIV_CAP.get(tier_policy)
    eff_budget: float | None = remaining_budget_div
    if eff_budget is None and slot_cap is not None:
        eff_budget = slot_cap
    elif eff_budget is not None and slot_cap is not None:
        eff_budget = min(eff_budget, slot_cap)

    base_item, base_price, base_meta = base_triple
    bdef = _get_or_make_base_def(entry)
    req_lv = int(entry.get("req_lv", 1) or 1)
    saved_unique_meta = {
        k: v
        for k, v in base_item.computed_global.items()
        if k.startswith("_unique_") or k in _BESPOKE_PRESERVED_GLOBAL_KEYS
    }

    seen_lines: set[str] = set()
    candidates: list[tuple[float, str]] = []
    for k in keys:
        for raw_line in by_key.get(k, ()):
            if raw_line in seen_lines:
                continue
            seen_lines.add(raw_line)
            resolved_line, _ = resolve_roll_ranges(raw_line, corrupt_roll_pos)
            if not _line_parses_cleanly(resolved_line, is_weapon, is_armour):
                continue
            if rp.validate_corruption_policy(stage.tier, ic, True, False, (resolved_line,)):
                continue
            sc = _score_line(resolved_line, is_weapon, is_armour, weights, roll_pos=corrupt_roll_pos)
            candidates.append((sc, resolved_line))

    if not candidates:
        return variants

    candidates.sort(key=lambda pair: (-pair[0], pair[1]))
    out = list(variants)
    added = 0
    for _sc, c_line in candidates:
        if added >= 2:
            break
        corrupt_price, _added_cost = econ.estimate_corrupted_item_cost_div(base_price, ic, (c_line,))
        if not _budget_ok(corrupt_price, eff_budget):
            continue
        c_item = _clone_item(base_item)
        c_item.corrupted = True
        c_item.is_corrupted = True
        c_item.corrupted_implicit_lines = (c_line,)
        safe_lines: list[str] = []
        deferred_lines: list[str] = []
        for u_ln in c_item.unique_lines:
            if _parsed_line_ok(u_ln, is_weapon, is_armour):
                safe_lines.append(u_ln)
            else:
                deferred_lines.append(u_ln)
        c_item.unique_lines = safe_lines
        try:
            cat.finalize_unified_item(c_item, base_def=bdef, req_lv_override=req_lv)
        except (ValueError, KeyError, RuntimeError, TypeError):
            continue
        c_item.unique_lines.extend(deferred_lines)
        for uk, uv in saved_unique_meta.items():
            if uk.startswith("_") or uk not in c_item.computed_global or uk in _FORCE_PRESERVE_BESPOKE_KEYS:
                c_item.computed_global[uk] = uv
        c_item.computed_global["_unique_price_div"] = float(corrupt_price)
        c_item.computed_global["_unique_base_price_div"] = float(base_price)
        c_item.computed_global["_unique_price_includes_corrupt"] = 1.0
        c_item.notes = f"{c_item.notes} [corrupted implicit: {c_line}]"
        added += 1
        c_meta = dict(base_meta)
        c_meta["variant_id"] = f"{base_meta.get('variant_id', 'unique')}_corrupt{added}"
        c_meta["price_div"] = float(corrupt_price)
        c_meta["base_price_div"] = float(base_price)
        c_meta["price_includes_corrupt"] = True
        c_meta["is_corrupted"] = True
        c_meta["corrupted_implicit_lines"] = (c_line,)
        out.append((c_item, corrupt_price, c_meta))
    return out


def _cult_mod_skeleton(line: str) -> str:
    s = _CULT_SKELETON_RE.sub("#", " ".join(str(line).split()))
    return s.strip().lower()


def _append_cultivated_variants(
    variants: list[tuple[im.LiteralItem, float, dict[str, Any]]],
    unique_name: str,
    entry: Mapping[str, Any],
    slot: str,
    stage: StageSpec,
    remaining_budget_div: float | None,
) -> list[tuple[im.LiteralItem, float, dict[str, Any]]]:
    """Append generic Vaal Cultivation Orb variants from ``cultivated_pool`` in late/chase."""
    if stage.tier not in ("late", "chase") or not variants:
        return variants
    if unique_name in ("Atziri's Splendour", "Constricting Command"):
        return variants
    cult_pool = entry.get("cultivated_pool") or ()
    if not cult_pool:
        return variants
    base_triple: tuple[im.LiteralItem, float, dict[str, Any]] | None = None
    for triple in variants:
        it = triple[0]
        if (
            not it.corrupted
            and not it.is_corrupted
            and not it.is_sanctified
            and not it.computed_global.get("_unique_is_cultivated", 0.0)
            and it.computed_global.get("unmodifiable", 0.0) <= 0.0
        ):
            base_triple = triple
            break
    if base_triple is None:
        return variants

    tier_policy = _policy_tier(stage)
    sensitivity = _policy_sensitivity(entry.get("price_sensitivity"))
    roll_cap = rp.unique_roll_cap_for_tier(tier_policy, sensitivity)
    cult_roll = min(0.80 if stage.tier == "chase" else 0.60, roll_cap)
    base_item, base_price, _base_meta = base_triple
    cult_price = max(float(base_price) * (2.5 if stage.tier == "chase" else 2.0), 2.0 if stage.tier == "chase" else 1.0)
    if not _budget_ok(cult_price, remaining_budget_div):
        return variants
    if rp.validate_unique_variant_policy(
        tier_policy,
        name=unique_name,
        price_div=cult_price,
        sensitivity=sensitivity,
        is_cultivated=True,
        roll_positions=(cult_roll,),
    ):
        return variants

    ic = str(entry.get("item_class", ""))
    is_weapon = ic in im.WEAPON_CLASSES
    is_armour = ic in im.ARMOUR_CLASSES
    out = list(variants)
    slug = unique_name.lower().replace(" ", "_").replace("'", "")
    # Match removed lines against raw template explicit lines so range-resolved base lines are cleanly dropped.
    base_raw_lines = [str(ln) for ln in (entry.get("explicit_lines") or ())]
    if not base_raw_lines:
        base_raw_lines = list(base_item.unique_lines)

    for idx_c, cult_spec in enumerate(cult_pool):
        if not isinstance(cult_spec, Mapping):
            continue
        added = [str(x).strip() for x in (cult_spec.get("added_mods") or ()) if str(x).strip()]
        if not added:
            continue
        removed_skels = {
            _cult_mod_skeleton(str(x)) for x in (cult_spec.get("removed_or_replaced") or ()) if str(x).strip()
        }
        kept_lines: list[str] = []
        extra_lines: list[str] = []
        # If the variant came from a multi-variant card (e.g. The Vertex), prefer its own unique_lines.
        src_lines = list(base_item.unique_lines) if entry.get("variant_cards") else base_raw_lines
        for raw_ln in src_lines:
            ln_clean = str(raw_ln).strip()
            if not ln_clean or _cult_mod_skeleton(ln_clean) in removed_skels:
                continue
            if _is_cosmetic_line(ln_clean):
                extra_lines.append(ln_clean)
            else:
                kept_lines.append(resolve_roll_ranges(ln_clean, cult_roll)[0])
        for raw_add in added:
            if _is_cosmetic_line(raw_add):
                extra_lines.append(raw_add)
            else:
                kept_lines.append(resolve_roll_ranges(raw_add, cult_roll)[0])
        # Guard against unparsed lines crashing finalize_unified_item while retaining them in extra_lines.
        parsed_lines: list[str] = []
        for ln_k in kept_lines:
            if _parsed_line_ok(ln_k, is_weapon, is_armour):
                parsed_lines.append(ln_k)
            else:
                extra_lines.append(ln_k)
        v_id = f"{slug}_cultivated_{stage.tier}" if idx_c == 0 else f"{slug}_cultivated{idx_c}_{stage.tier}"
        imp_lines = tuple(base_item.implicit_lines_override) if base_item.implicit_lines_override is not None else None
        try:
            c_item = _finalize_and_tag(
                name=unique_name,
                slot=slot,
                entry=entry,
                ilvl=min(82, stage.ilvl_cap),
                parsed_lines=parsed_lines,
                extra_lines=extra_lines,
                price_div=cult_price,
                base_price_div=base_price,
                variant_id=v_id,
                quality=int(base_item.quality),
                corrupted=True,
                implicit_override=imp_lines,
                notes=f"{unique_name} [cultivated] ({stage.tier}, roll={cult_roll:.2f})",
                is_cultivated=True,
            )
        except (ValueError, KeyError, RuntimeError, TypeError):
            continue
        c_meta = _build_meta(
            variant_id=v_id,
            price_div=cult_price,
            roll_pos=cult_roll,
            sensitivity=sensitivity,
            is_cultivated=True,
            extra={"base_price_div": float(base_price), "is_corrupted": True},
        )
        out.append((c_item, cult_price, c_meta))
    return out


def synthesize_unique_variants(
    unique_name: str,
    slot: str,
    stage: StageSpec,
    stat_weights: Mapping[str, float],
    *,
    constraint_shadows: Mapping[str, float] = {},
    remaining_budget_div: float | None = None,
    max_variants: int = 2,
) -> list[tuple[im.LiteralItem, float, dict]]:
    """Synthesize legal, tier-capped, budget-aware variants for ``unique_name`` in ``slot``."""
    if not is_unique_modeled_and_safe(unique_name):
        return []
    entry = _load_uniques_catalog_cached().get(unique_name)
    if entry is None:
        return []

    # Requirement level & min_tier gating (Caged Mammoth Variant 1 is Req Lv 1!)
    req_lv = int(entry.get("req_lv", 1) or 1)
    min_tier = str(entry.get("min_tier", "act1")).strip().lower()
    if unique_name == "Caged Mammoth":
        req_lv = min(req_lv, 1)
        min_tier = "act1"
    if req_lv > int(stage.char_lv):
        return []
    if stage.is_campaign and req_lv > int(stage.ilvl_cap):
        return []
    if _TIER_ORDER.get(min_tier, 1) > int(stage.stage_num):
        return []

    weights = _combined_weights(stat_weights, constraint_shadows)

    if unique_name in _MULTI_VARIANT_EQUIPMENT_UNIQUES:
        out = _synthesize_multi_variant_equipment(unique_name, entry, slot, stage, remaining_budget_div)
        out = _append_cultivated_variants(out, unique_name, entry, slot, stage, remaining_budget_div)
        return _append_corrupted_variants(out, entry, stage, weights, remaining_budget_div)

    if unique_name == "Oro's Sacrifice":
        if slot not in ("Weapon1", "Weapon2") or int(stage.char_lv) < 54:
            return []
        tier_policy = _policy_tier(stage)
        sensitivity = _policy_sensitivity(entry.get("price_sensitivity"))
        roll_cap = _roll_cap_for_stage(stage, sensitivity)
        price_div = _resolve_base_unique_price("Oro's Sacrifice", entry)
        if price_div <= 0.0:
            return []
        if not _budget_ok(price_div, remaining_budget_div):
            return []
        errs = rp.validate_unique_variant_policy(
            tier_policy,
            name="Oro's Sacrifice",
            price_div=price_div,
            sensitivity=sensitivity,
            roll_positions=(roll_cap,),
        )
        if errs:
            return []
        item = cat.make_oros_sacrifice(tier_policy, slot=slot)
        item.augments = []
        item.computed_global["bejewelled"] = 1.0
        item.computed_global["socket_count"] = 0.0
        item.computed_global["_unique_price_div"] = float(price_div)
        item.computed_global["_unique_base_price_div"] = float(price_div)
        variant_id = f"oros_sacrifice_{tier_policy}"
        meta = _build_meta(
            variant_id=variant_id,
            price_div=price_div,
            roll_pos=roll_cap,
            sensitivity=sensitivity,
            extra={"socket_count": 0},
        )
        return [(item, price_div, meta)]

    if unique_name in _WEIGHT_DEPENDENT_UNIQUES:
        if unique_name == "Morior Invictus":
            return _synthesize_morior_invictus(entry, slot, stage, weights, remaining_budget_div)
        if unique_name == "Atziri's Splendour":
            return _synthesize_atziris_splendour(entry, slot, stage, weights, remaining_budget_div)
        if unique_name == "Loreweave":
            return _synthesize_loreweave(entry, slot, stage, weights, remaining_budget_div)
        if unique_name == "Mageblood":
            return _synthesize_mageblood(
                entry,
                slot,
                stage,
                weights,
                remaining_budget_div,
                max_variants=max_variants,
                constraint_shadows=constraint_shadows,
            )
        # Kalandra's Touch and any other state-dependent unique fall through uncached.
        out = _build_generic_variant(unique_name, entry, slot, stage, remaining_budget_div)
        if unique_name not in _FLAGSHIP_COMBO_UNIQUES:
            return _append_corrupted_variants(out, entry, stage, weights, remaining_budget_div)
        return out

    def _finalize_variants(
        vs: list[tuple[im.LiteralItem, float, dict]],
    ) -> list[tuple[im.LiteralItem, float, dict]]:
        if unique_name == "Original Sin":
            for it, _p, _m in vs:
                it.computed_global["ele_to_chaos_100"] = 1.0
        return vs

    if up.is_unique_primitive_modeled(unique_name):
        # Never cache primitive-modeled uniques in _synthesize_static_unique_cached.
        out = _build_generic_variant(unique_name, entry, slot, stage, remaining_budget_div)
        out = _append_cultivated_variants(out, unique_name, entry, slot, stage, remaining_budget_div)
        return _finalize_variants(_append_corrupted_variants(out, entry, stage, weights, remaining_budget_div))

    cached = _synthesize_static_unique_cached(
        unique_name,
        slot,
        str(stage.tier),
        int(stage.stage_num),
        int(stage.char_lv),
        int(stage.ilvl_cap),
        bool(stage.is_campaign),
    )
    out: list[tuple[im.LiteralItem, float, dict]] = []
    for item, price_div, meta in cached:
        if price_div <= 0.0 and (remaining_budget_div is not None or (not stage.is_campaign and stage.tier != "chase")):
            continue
        if _budget_ok(price_div, remaining_budget_div):
            out.append((_clone_item(item), price_div, dict(meta)))
    out = _append_cultivated_variants(out, unique_name, entry, slot, stage, remaining_budget_div)
    if unique_name in _FLAGSHIP_COMBO_UNIQUES:
        return _finalize_variants(out)
    return _finalize_variants(_append_corrupted_variants(out, entry, stage, weights, remaining_budget_div))


def synthesize_unique_item(
    unique_name: str,
    slot: str | None = None,
    stage: StageSpec | None = None,
    stat_weights: Mapping[str, float] | None = None,
    *,
    variant_index: int | None = None,
    remaining_budget_div: float | None = None,
) -> im.LiteralItem:
    """Synthesize a single ``LiteralItem`` for ``unique_name`` (primary or requested ``variant_index``).

    Raises ``KeyError`` if ``unique_name`` is unknown and ``ValueError`` if not modeled/safe or no variant
    matches the requested stage/budget.
    """
    entry = _load_uniques_catalog_cached().get(unique_name)
    if entry is None:
        raise KeyError(f"Unknown unique item: {unique_name!r}")
    if not is_unique_modeled_and_safe(unique_name):
        raise ValueError(f"Unique item is not modeled and safe: {unique_name!r}")
    eff_slot = slot or str(entry.get("slot") or "BodyArmour1")
    if stage is None:
        from sebbuild_poe2.unified import specs as _specs

        chase = _specs.DEFAULT_STAGES[-1]
        req_lv = int(entry.get("req_lv", 1) or 1)
        eff_stage = dataclasses.replace(chase, char_lv=max(int(chase.char_lv), req_lv))
    else:
        eff_stage = stage
    eff_weights: Mapping[str, float] = (
        stat_weights
        if stat_weights
        else {
            "dps": 1.0,
            "life_flat": 1.0,
            "fire_res": 1.0,
            "cold_res": 1.0,
            "light_res": 1.0,
            "chaos_res": 1.0,
            "spirit": 1.0,
        }
    )
    variants = synthesize_unique_variants(
        unique_name,
        eff_slot,
        eff_stage,
        eff_weights,
        remaining_budget_div=remaining_budget_div,
        max_variants=max(2, (variant_index + 1) if variant_index is not None else 2),
    )
    if not variants:
        raise ValueError(f"No legal variant synthesized for {unique_name!r} at stage {eff_stage.name!r}")
    if variant_index is not None:
        if variant_index < 0:
            raise ValueError(f"Variant index {variant_index} must be >= 0 for {unique_name!r}")
        for it, _p, meta in variants:
            if meta.get("variant_index") == variant_index:
                return it
        if variant_index < len(variants):
            return variants[variant_index][0]
        # For rings/uniques without `variant_cards` that define multiple `tier_variants`
        # (e.g. Kalandra's Touch, Ming's Heart, Original Sin, Ventor's Gamble), map variant_index to tier_variants.
        tier_vars = entry.get("tier_variants") or ()
        if not entry.get("variant_cards") and variant_index < len(tier_vars):
            tv = tier_vars[variant_index]
            tv_tier = str(tv.get("min_tier") or eff_stage.tier).strip().lower()
            tv_stage_num = max(int(eff_stage.stage_num), _TIER_ORDER.get(tv_tier, int(eff_stage.stage_num)))
            norm_tier = tv_tier if tv_tier in ("campaign", "early", "mid", "late", "chase") else eff_stage.tier
            tv_stage = dataclasses.replace(eff_stage, tier=norm_tier, stage_num=tv_stage_num)
            tv_variants = synthesize_unique_variants(
                unique_name,
                eff_slot,
                tv_stage,
                eff_weights,
                remaining_budget_div=remaining_budget_div,
                max_variants=2,
            )
            if tv_variants:
                return tv_variants[0][0]
        raise ValueError(
            f"Variant index {variant_index} not available for {unique_name!r} "
            f"(available={len(variants)}, tier_variants={len(tier_vars)})"
        )
    return variants[0][0]


@functools.lru_cache(maxsize=1)
def _precomputed_unique_index() -> dict[str, dict[str, Any]]:
    """Precompute static parsed stats & metadata per modeled-and-safe unique for <50ms prescreening."""
    index: dict[str, dict[str, Any]] = {}
    live_prices = _live_market_unique_prices()
    market = cat.load_unique_market_prices()
    for name, entry in _load_uniques_catalog_cached().items():
        if not is_unique_modeled_and_safe(name):
            continue
        item_class = str(entry.get("item_class", ""))
        is_weapon = item_class in im.WEAPON_CLASSES
        is_armour = item_class in im.ARMOUR_CLASSES
        loc: dict[str, float] = {}
        glob: dict[str, float] = {}
        for line in (*entry.get("implicit_lines", ()), *entry.get("explicit_lines", ())):
            s = str(line).strip()
            if _is_cosmetic_line(s):
                continue
            resolved, _ = resolve_roll_ranges(s, 0.5)
            try:
                im.parse_mod_line(resolved, is_weapon, is_armour, loc, glob)
            except ValueError:
                continue
        stats: dict[str, float] = dict(loc)
        for k, v in glob.items():
            stats[k] = stats.get(k, 0.0) + v
        if name == "Original Sin":
            stats["ele_to_chaos_100"] = 1.0
        price_div = _resolve_base_unique_price(
            name,
            entry,
            live_prices=live_prices,
            legacy_market=market,
        )
        has_prims, prim_types, prim_tags, has_ele_only_ign = _extract_primitive_meta(name)
        idx_req_lv = int(entry.get("req_lv", 1) or 1)
        idx_min_tier_ord = _TIER_ORDER.get(str(entry.get("min_tier", "act1")).strip().lower(), 1)
        if name == "Caged Mammoth":
            idx_req_lv = min(idx_req_lv, 1)
            idx_min_tier_ord = 1
        index[name] = {
            "slot": str(entry.get("slot", "")),
            "item_class": item_class,
            "req_lv": idx_req_lv,
            "min_tier_ord": idx_min_tier_ord,
            "price_div": float(price_div),
            "sensitivity": _policy_sensitivity(entry.get("price_sensitivity")),
            "stats": stats,
            "has_primitives": has_prims,
            "primitive_types": prim_types,
            "primitive_tags": prim_tags,
            "has_ele_only_ignore_enemy_res": has_ele_only_ign,
        }
    return index


def _slot_matches(
    entry_slot: str,
    entry_class: str,
    target_slot: str,
    allowed_weapon_classes: set[str],
    mainhand_class: str | None = None,
    unique_name: str = "",
) -> bool:
    if target_slot in ("Ring1", "Ring2"):
        return entry_slot == "Ring1"
    if target_slot in ("Weapon1", "Weapon2"):
        if entry_slot != "Weapon1":
            return False
        if target_slot == "Weapon2" and not allowed_weapon_classes and entry_class in _TWO_HAND_WEAPON_CLASSES:
            return False
        if allowed_weapon_classes:
            return entry_class in allowed_weapon_classes
        return True
    if target_slot in ("Offhand1", "Offhand2", "Offhand3"):
        if unique_name == "Greentusk":
            if allowed_weapon_classes and "One Hand Swords" not in allowed_weapon_classes:
                return False
            return not (mainhand_class is not None and mainhand_class in _TWO_HAND_WEAPON_CLASSES)
        if mainhand_class is not None:
            if mainhand_class in _TWO_HAND_WEAPON_CLASSES and mainhand_class != "Bows":
                return False
            if mainhand_class == "Bows":
                return entry_class == "Quivers"
        if entry_class in _TWO_HAND_WEAPON_CLASSES:
            return False
        if entry_slot == "Offhand1":
            return True
        if entry_slot == "Weapon1" and allowed_weapon_classes:
            return entry_class in allowed_weapon_classes
        return False
    if target_slot.startswith("LifeFlask"):
        return entry_slot == "LifeFlask1"
    if target_slot.startswith("ManaFlask"):
        return entry_slot == "ManaFlask1"
    if target_slot.startswith("Charm"):
        return entry_slot == "Charm1"
    if target_slot.startswith("Jewel"):
        return entry_slot == "Jewel"
    return entry_slot == target_slot


def prescreen_uniques_for_slot(
    slot: str,
    stage: StageSpec,
    state: Any,
    stat_weights: Mapping[str, float],
    *,
    constraint_shadows: Mapping[str, float] = {},
    allowed_weapon_classes: Sequence[str] = (),
    mainhand_class: str | None = None,
    top_k: int = 12,
    remaining_budget_div: float | None = None,
) -> list[tuple[im.LiteralItem, float, dict]]:
    """Fast-prescreen all 501 uniques for ``slot`` returning a Pareto-diverse ``top_k`` list."""
    del state  # reserved for future context-aware scoring
    if top_k <= 0:
        return []
    weights = _combined_weights(stat_weights, constraint_shadows)
    allowed_wc = set(allowed_weapon_classes)
    tier_policy = _policy_tier(stage)
    slot_cap = rp.TIER_PER_SLOT_DIV_CAP.get(tier_policy)
    eff_budget: float | None = remaining_budget_div
    if eff_budget is None and slot_cap is not None:
        eff_budget = slot_cap
    elif eff_budget is not None and slot_cap is not None:
        eff_budget = min(eff_budget, slot_cap)

    ele_to_chaos_active = (
        float(stat_weights.get("ele_to_chaos_100", 0.0) or 0.0) > 0.0
        or float(constraint_shadows.get("ele_to_chaos_100", 0.0) or 0.0) > 0.0
    )

    scored_names: list[tuple[float, float, float, float, str]] = []
    prim_names: list[tuple[float, str]] = []
    idx = _precomputed_unique_index()
    for name, info in idx.items():
        if name in BANNED_UNIQUES:
            continue
        if not _slot_matches(
            info["slot"], info["item_class"], slot, allowed_wc, mainhand_class=mainhand_class, unique_name=name
        ):
            continue
        if info["req_lv"] > stage.char_lv:
            continue
        if stage.is_campaign and info["req_lv"] > stage.ilvl_cap:
            continue
        if info["min_tier_ord"] > stage.stage_num:
            continue
        # Fail closed on unpriced uniques whenever a finite budget cap is active.
        if name not in _FLAGSHIP_COMBO_UNIQUES and info["price_div"] <= 0.0:
            continue
        # For special combo uniques, let synthesize_unique_variants handle exact variant pricing
        if name not in _FLAGSHIP_COMBO_UNIQUES and not _budget_ok(info["price_div"], eff_budget):
            continue
        stats = info["stats"]
        has_ele_only_ign = bool(info.get("has_ele_only_ignore_enemy_res"))
        score_weights = (
            {k: v for k, v in weights.items() if k != "ignore_enemy_res"}
            if (ele_to_chaos_active and has_ele_only_ign and "ignore_enemy_res" in weights)
            else weights
        )
        lin_score = _score_stats_dict(stats, score_weights)
        prim_score = _score_primitive_relevance(
            bool(info.get("has_primitives")),
            tuple(info.get("primitive_types") or ()),
            info.get("primitive_tags") or frozenset(),
            score_weights,
            ele_to_chaos_active=ele_to_chaos_active,
            has_ele_only_ignore_enemy_res=has_ele_only_ign,
        )
        total_score = lin_score + prim_score
        rar_score = float(stats.get("item_rarity", 0.0))
        def_score = sum(float(stats.get(k, 0.0)) for k in _DEFENCE_STAT_KEYS if k in stats)
        scored_names.append((total_score, prim_score, rar_score, def_score, name))
        if info.get("has_primitives") and not (ele_to_chaos_active and has_ele_only_ign):
            prim_names.append((total_score, name))

    if not scored_names:
        return []

    scored_names.sort(key=lambda t: (-t[0], t[4]))
    candidate_names: list[str] = []
    seen_names: set[str] = set()

    def _add_name(nm: str) -> None:
        if nm not in seen_names and len(candidate_names) < top_k:
            seen_names.add(nm)
            candidate_names.append(nm)

    # 1. Flagship combo uniques whenever legal for this slot & stage (counted against top_k)
    for _tot, _prim, _rar, _def, nm in scored_names:
        if nm in _FLAGSHIP_COMBO_UNIQUES:
            _add_name(nm)

    # 2. Dedicated slots for top primitive-modeled uniques
    if prim_names and len(candidate_names) < top_k:
        prim_quota = max(2, top_k // 3)
        prim_names.sort(key=lambda t: (-t[0], t[1]))
        prim_added = 0
        for _tot, nm in prim_names:
            if prim_added >= prim_quota or len(candidate_names) >= top_k:
                break
            if nm not in seen_names:
                _add_name(nm)
                prim_added += 1

    # 3. Top rarity contributor when rarity shadow > 0
    if float(constraint_shadows.get("item_rarity", 0.0)) > 0.0 and len(candidate_names) < top_k:
        best_rar = max(scored_names, key=lambda t: t[2])
        if best_rar[2] > 0.0:
            _add_name(best_rar[4])

    # 4. Top defensive contributor
    if len(candidate_names) < top_k:
        best_def = max(scored_names, key=lambda t: t[3])
        if best_def[3] > 0.0:
            _add_name(best_def[4])

    # 5. Fill remaining slots by top overall score (plain stats + primitive relevance)
    for _tot, _prim, _rar, _def, nm in scored_names:
        if len(candidate_names) >= top_k:
            break
        _add_name(nm)

    # Synthesize actual variants for shortlisted candidates, emitting round-robin so every unique's
    # primary variant gets in before corrupted/secondary variants consume the variant budget.
    per_unique_variants: list[list[tuple[im.LiteralItem, float, dict]]] = []
    for nm in candidate_names:
        variants = synthesize_unique_variants(
            nm,
            slot,
            stage,
            stat_weights,
            constraint_shadows=constraint_shadows,
            remaining_budget_div=eff_budget,
        )
        if variants:
            per_unique_variants.append(variants)

    max_total_variants = max(top_k, (top_k * 3) // 2)
    results: list[tuple[im.LiteralItem, float, dict]] = []
    seen_keys: set[tuple[str, str]] = set()
    max_rounds = max((len(vs) for vs in per_unique_variants), default=0)
    for v_idx in range(max_rounds):
        for vs in per_unique_variants:
            if len(results) >= max_total_variants:
                return results
            if v_idx >= len(vs):
                continue
            item, price_div, meta = vs[v_idx]
            key = (item.name, str(meta.get("variant_id", "")))
            if key in seen_keys:
                continue
            seen_keys.add(key)
            results.append((item, price_div, meta))
    return results


_ALL_LEGAL_UNIQUES_CACHE_MAXSIZE = 64
_ALL_LEGAL_UNIQUES_CACHE: OrderedDict[
    tuple[Any, ...], tuple[tuple[Any, ...], list[tuple[im.LiteralItem, float, dict]]]
] = OrderedDict()


def _all_legal_uniques_deps() -> tuple[Any, ...]:
    loader = econ.load_market_snapshot
    snap = loader()
    raw = snap.get("uniques") if isinstance(snap, Mapping) else None
    raw_len = len(raw) if isinstance(raw, Mapping) else -1
    return (
        loader,
        snap,
        raw,
        raw_len,
        BANNED_UNIQUES,
        cat._parse_unified_mod_line,
        cat.all_base_items,
        cat.finalize_unified_item,
        cat.load_unique_market_prices,
        cat.make_oros_sacrifice,
        cat.make_unified_mageblood,
        up.get_unique_primitives,
        up.is_unique_primitive_modeled,
        _precomputed_unique_index(),
        _load_uniques_catalog_cached(),
        _load_corrupted_implicits_by_key(),
    )


def _all_legal_deps_match(a: tuple[Any, ...], b: tuple[Any, ...]) -> bool:
    if len(a) != len(b):
        return False
    for i, (xa, xb) in enumerate(zip(a, b)):
        if i == 3:  # raw_len
            if xa != xb:
                return False
        elif xa is not xb:
            return False
    return True


def all_legal_uniques_for_slot(
    slot: str,
    stage: StageSpec,
    state: Any,
    stat_weights: Mapping[str, float],
    *,
    constraint_shadows: Mapping[str, float] = {},
    allowed_weapon_classes: Sequence[str] = (),
    mainhand_class: str | None = None,
    remaining_budget_div: float | None = None,
    max_variants_per_unique: int = 2,
) -> list[tuple[im.LiteralItem, float, dict]]:
    """Return ALL modeled, level-/tier-/slot-/budget-legal unique variants for ``slot`` (no ``top_k`` cap)."""
    del state  # reserved for future context-aware scoring
    if max_variants_per_unique <= 0:
        return []
    allowed_wc = set(allowed_weapon_classes)
    tier_policy = _policy_tier(stage)
    slot_cap = rp.TIER_PER_SLOT_DIV_CAP.get(tier_policy)
    eff_budget: float | None = remaining_budget_div
    if eff_budget is None and slot_cap is not None:
        eff_budget = slot_cap
    elif eff_budget is not None and slot_cap is not None:
        eff_budget = min(eff_budget, slot_cap)

    slot_family = "Ring" if slot in ("Ring1", "Ring2") else slot
    deps = _all_legal_uniques_deps()
    cache_key: tuple[Any, ...] = (
        slot_family,
        str(stage.name),
        str(stage.tier),
        int(stage.stage_num),
        int(stage.char_lv),
        int(stage.ilvl_cap),
        bool(stage.is_campaign),
        float(stage.budget_cap_div) if stage.budget_cap_div is not None else None,
        float(stage.min_item_rarity),
        float(eff_budget) if eff_budget is not None else None,
        tuple(sorted(allowed_wc)),
        mainhand_class,
        int(max_variants_per_unique),
        tuple(sorted((str(k), float(v)) for k, v in stat_weights.items())),
        tuple(sorted((str(k), float(v)) for k, v in constraint_shadows.items())),
    )
    cached_entry = _ALL_LEGAL_UNIQUES_CACHE.get(cache_key)
    if cached_entry is not None and _all_legal_deps_match(cached_entry[0], deps):
        _ALL_LEGAL_UNIQUES_CACHE.move_to_end(cache_key)
        return [(_clone_item(it, slot=slot), price_div, dict(meta)) for it, price_div, meta in cached_entry[1]]

    results: list[tuple[im.LiteralItem, float, dict]] = []
    seen_keys: set[tuple[str, str]] = set()
    idx = _precomputed_unique_index()
    for name, info in idx.items():
        if name in BANNED_UNIQUES:
            continue
        if not _slot_matches(
            info["slot"], info["item_class"], slot, allowed_wc, mainhand_class=mainhand_class, unique_name=name
        ):
            continue
        if info["req_lv"] > stage.char_lv:
            continue
        if stage.is_campaign and info["req_lv"] > stage.ilvl_cap:
            continue
        if info["min_tier_ord"] > stage.stage_num:
            continue
        if name not in _FLAGSHIP_COMBO_UNIQUES and info["price_div"] <= 0.0:
            continue
        if name not in _FLAGSHIP_COMBO_UNIQUES and not _budget_ok(info["price_div"], eff_budget):
            continue

        variants = synthesize_unique_variants(
            name,
            slot,
            stage,
            stat_weights,
            constraint_shadows=constraint_shadows,
            remaining_budget_div=eff_budget,
            max_variants=max_variants_per_unique,
        )
        if not variants:
            continue

        eff_max_vars = (
            max(max_variants_per_unique, 4 if stage.tier in ("late", "chase") else 2)
            if name == "Atziri's Splendour"
            else max_variants_per_unique
        )
        if len(variants) <= eff_max_vars:
            chosen = variants
        elif name == "Atziri's Splendour":
            # Preserve distinct cross-slot targets (up to 4 in late/chase, 2 in early/mid), preferring base variants.
            base_vars = [v for v in variants if not v[0].is_corrupted and not v[0].corrupted]
            alt_vars = [v for v in variants if v[0].is_corrupted or v[0].corrupted]
            chosen = []
            chosen_ids: set[int] = set()
            seen_targets: set[str] = set()
            for pool in (base_vars, alt_vars):
                for v in pool:
                    if len(chosen) >= eff_max_vars:
                        break
                    target = str(v[2].get("atziris_splendour_target", ""))
                    if target and target not in seen_targets:
                        seen_targets.add(target)
                        chosen.append(v)
                        chosen_ids.add(id(v))
            for pool in (base_vars, alt_vars):
                for v in pool:
                    if len(chosen) >= eff_max_vars:
                        break
                    if id(v) in chosen_ids:
                        continue
                    chosen.append(v)
                    chosen_ids.add(id(v))
        else:
            # Prefer best base (uncorrupted) variant + best corrupted/combo variant when >1
            base_vars = [v for v in variants if not v[0].is_corrupted and not v[0].corrupted]
            alt_vars = [v for v in variants if v[0].is_corrupted or v[0].corrupted]
            chosen = []
            if base_vars:
                chosen.append(base_vars[0])
            if alt_vars and len(chosen) < max_variants_per_unique:
                chosen.append(alt_vars[0])
            if len(chosen) < max_variants_per_unique:
                chosen_ids = {id(v) for v in chosen}
                for v in variants:
                    if id(v) in chosen_ids:
                        continue
                    chosen.append(v)
                    if len(chosen) >= max_variants_per_unique:
                        break

        for item, price_div, meta in chosen:
            key = (item.name, str(meta.get("variant_id", "")))
            if key in seen_keys:
                continue
            seen_keys.add(key)
            results.append((item, price_div, meta))
    _ALL_LEGAL_UNIQUES_CACHE[cache_key] = (deps, results)
    _ALL_LEGAL_UNIQUES_CACHE.move_to_end(cache_key)
    while len(_ALL_LEGAL_UNIQUES_CACHE) > _ALL_LEGAL_UNIQUES_CACHE_MAXSIZE:
        _ALL_LEGAL_UNIQUES_CACHE.popitem(last=False)
    return [(_clone_item(it, slot=slot), price_div, dict(meta)) for it, price_div, meta in results]


def estimate_build_total_cost_div(
    state_or_items: Any,
    stage: Any = None,
    *,
    skills: Sequence[Any] = (),
    jewels: Any = None,
    anoint_node: str | None = None,
    anoint_name: str | None = None,
) -> econ.BuildCostBreakdown:
    """Delegate full-build Divine Orb cost aggregation to ``core.economy.estimate_build_total_cost_div``."""
    return econ.estimate_build_total_cost_div(
        state_or_items,
        stage,
        skills=skills,
        jewels=jewels,
        anoint_node=anoint_node,
        anoint_name=anoint_name,
    )


def estimate_build_unique_cost_div(
    items: Mapping[str, im.LiteralItem],
    stage: StageSpec,
) -> tuple[float, list[str]]:
    """Sum divine cost across equipped uniques and validate per-slot & total-build budget caps."""
    catalog = _load_uniques_catalog_cached()
    live_prices = _live_market_unique_prices()
    market = cat.load_unique_market_prices()
    tier = _policy_tier(stage)
    total_div = 0.0
    violations: list[str] = []

    for slot, item in items.items():
        if item.rarity != "Unique":
            continue
        price_raw = item.computed_global.get("_unique_price_div")
        if price_raw is None:
            entry = catalog.get(item.name, {})
            price_div = _resolve_base_unique_price(
                item.name,
                entry,
                live_prices=live_prices,
                legacy_market=market,
            )
        else:
            price_div = float(price_raw or 0.0)
        if price_div <= 0.0 and not stage.is_campaign and tier in ("early", "mid", "late"):
            violations.append(f"Unpriced unique {item.name} ({slot}) cannot be verified against {tier} budget cap")
        total_div += price_div

        entry = catalog.get(item.name, {})
        sensitivity = _policy_sensitivity(entry.get("price_sensitivity"))
        has_vaal_extra_socket = bool(item.computed_global.get("_unique_has_vaal_extra_socket", 0.0))
        is_cultivated = bool(item.computed_global.get("_unique_is_cultivated", 0.0))
        combo_synergy_count = int(item.computed_global.get("_unique_combo_synergy_count", 0.0) or 0)
        per_slot_errs = rp.validate_unique_variant_policy(
            tier,
            name=f"{item.name} ({slot})",
            price_div=price_div,
            sensitivity=sensitivity,
            has_vaal_extra_socket=has_vaal_extra_socket,
            is_cultivated=is_cultivated,
            combo_synergy_count=combo_synergy_count,
        )
        violations.extend(per_slot_errs)

    total_cap = stage.budget_cap_div
    if total_cap is None and tier != "chase":
        total_cap = rp.TIER_TOTAL_BUILD_DIV_CAP.get(tier)
    if total_cap is not None and total_div > float(total_cap) + 1e-9:
        violations.append(
            f"Total unique cost {total_div:.2f} div exceeds {stage.name} ({tier}) budget cap {float(total_cap):.2f} div"
        )

    return round(total_div, 4), violations
