"""Universal PoE2 1.0+ rare equipment, base type, affix, and socketable synthesizer.

Provides build-agnostic synthesis over ALL legal PoE2 1.0+ bases (`data/poe2db_1.0/bases_1.0.json`
merged with `catalog.all_base_items()`), ALL legal `mods_json` prefix/suffix pools filtered strictly
through `core.roll_policy`, ALL 318 socketables from `data/poe2db_1.0/augments_1.0.json`, and
coordinate polish directly against an evaluator callback.
"""

from __future__ import annotations

import copy
import ctypes
import dataclasses
import functools
import json
import math
import re
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from sebbuild_poe2.core import _blood_bridge as _bb
from sebbuild_poe2.core import economy as econ
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.core import validators as val
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified.specs import StageSpec

__all__ = [
    "all_legal_affixes_for_base",
    "all_legal_augments_for_item",
    "all_legal_bases_for_slot",
    "load_bases_1_0",
    "load_special_mods_1_0",
    "mod_table_for_base",
    "optimize_socketables_global",
    "polish_rare_affixes_exact",
    "synthesize_combined_special_upgrades",
    "synthesize_corrupted_implicit_upgrade",
    "synthesize_desecrated_upgrade",
    "synthesize_essence_upgrade",
    "synthesize_optimal_flask_or_charm",
    "synthesize_optimal_rare",
    "synthesize_pareto_rares_for_slot",
]

_BASES_JSON_PATH = _P.POE2DB_DIR / "bases_1.0.json"
_AUGMENTS_JSON_PATH = _P.POE2DB_DIR / "augments_1.0.json"
_SPECIAL_MODS_JSON_PATH = _P.POE2DB_DIR / "special_mods_1.0.json"

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_RANGE_RE = re.compile(r"\(\s*([0-9]+(?:\.[0-9]+)?)\s*[-–—]\s*([0-9]+(?:\.[0-9]+)?)\s*\)")
_BR_SPLIT_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
_EXTRA_SKILL_SLOT_RE = re.compile(r"Grants\s+(\d+)\s+additional\s+Skill\s+Slots?", re.IGNORECASE)
_DUAL_ATTR_RE = re.compile(
    r"\+(\d+)\s+to\s+(?:Strength|Dexterity|Intelligence)\s+and\s+(?:Strength|Dexterity|Intelligence)",
    re.IGNORECASE,
)
_AUG_SUFFIX_RE = re.compile(r"\s*\([^)]+\)\s*$")
_PRESERVE_SOCKET_META_KEYS: frozenset[str] = frozenset(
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
        # Mirror `uniques_engine._BESPOKE_PRESERVED_GLOBAL_KEYS` so socketing never strips bespoke flags.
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
_FORCE_PRESERVE_SOCKET_META_KEYS: frozenset[str] = frozenset(
    {
        "socket_count",
        "morior_socket_count",
        "atziris_splendour_target",
        "loreweave_max_res",
        "ingenuity_ring_eff_pct",
        "mageblood_charm_slots",
        "no_attr_requirements",
        "corrupted_extra_socket",
    }
)


def _clone_item(item: im.LiteralItem) -> im.LiteralItem:
    """Shallow-clone a ``LiteralItem`` copying all mutable container fields."""
    return dataclasses.replace(
        item,
        affixes=list(item.affixes),
        unique_lines=list(item.unique_lines),
        augments=list(item.augments),
        computed_local=dict(item.computed_local),
        computed_global=dict(item.computed_global),
        implicit_effects_override=(
            None if item.implicit_effects_override is None else dict(item.implicit_effects_override)
        ),
    )


_DIRECT_MOD_TABLES: dict[str, str] = {
    "Daggers": "Daggers",
    "Two Hand Swords": "Two_Hand_Swords",
    "One Hand Swords": "One_Hand_Swords",
    "Bows": "Bows",
    "Quarterstaves": "Quarterstaves",
    "Two Hand Maces": "Two_Hand_Maces",
    "One Hand Maces": "One_Hand_Maces",
    "Two Hand Axes": "Two_Hand_Axes",
    "One Hand Axes": "One_Hand_Axes",
    "Spears": "Spears",
    "Crossbows": "Crossbows",
    "Claws": "Claws",
    "Flails": "Flails",
    "Wands": "Wands",
    "Staves": "Staves",
    "Sceptres": "Sceptres",
    "Talismans": "Talismans",
    "Quivers": "Quivers",
    "Foci": "Foci_int",
    "Bucklers": "Bucklers_dex",
    "Amulets": "Amulets",
    "Rings": "Rings",
    "Belts": "Belts",
}

_ARMOUR_DEF_TAG_CLASSES: frozenset[str] = frozenset({"Body Armours", "Helmets", "Gloves", "Boots"})
_TWO_HAND_WEAPON_CLASSES: frozenset[str] = im.TWO_HAND_WEAPON_CLASSES
_ONE_HAND_WEAPON_CLASSES: frozenset[str] = im.ONE_HAND_WEAPON_CLASSES
_OFFHAND_CLASSES: frozenset[str] = frozenset(
    {"Shields", "Tower Shields", "Targes", "Crest Shields", "Bucklers", "Foci", "Quivers"}
)
_SKIP_CLASSES: frozenset[str] = frozenset({"Life Flasks", "Mana Flasks", "Charms"})
_MODIFIERS_ALLOWED_RE = re.compile(r"modifiers?\s+allowed", re.IGNORECASE)
_LIGHT_RADIUS_RE = re.compile(r"light radius", re.IGNORECASE)
_EPHEMERAL_BASES: frozenset[str] = frozenset(
    {
        "Energy Blade",
        "Energy Blade One Handed",
        "Energy Blade Two Handed",
        "Fists of Stone",
        "Runeforged Fists of Stone",
    }
)
_LOCAL_WEAPON_PHYS_KEYS: frozenset[str] = frozenset(
    {"phys_min", "phys_max", "flat_phys_min", "flat_phys_max", "phys_pct", "inc_phys"}
)
_LOCAL_WEAPON_ELE_KEYS: frozenset[str] = frozenset(
    {
        "fire_min",
        "fire_max",
        "cold_min",
        "cold_max",
        "light_min",
        "light_max",
        "chaos_min",
        "chaos_max",
        "flat_ele_min",
        "flat_ele_max",
    }
)
_LOCAL_WEAPON_APS_CRIT_KEYS: frozenset[str] = frozenset({"aps_pct", "inc_as", "crit_flat", "flat_crit", "crit_pct"})

_ARCHETYPE_TO_TAG: dict[str, str] = {
    "ar": "str",
    "str": "str",
    "ev": "dex",
    "dex": "dex",
    "es": "int",
    "int": "int",
    "ar_ev": "str_dex",
    "str_dex": "str_dex",
    "ar_es": "str_int",
    "str_int": "str_int",
    "ev_es": "dex_int",
    "dex_int": "dex_int",
}

_ITEM_CLASS_TO_AUGMENT_SLOTS: dict[str, frozenset[str]] = {
    "Body Armours": frozenset({"body armour", "armour"}),
    "Helmets": frozenset({"helmet", "armour"}),
    "Gloves": frozenset({"gloves", "armour"}),
    "Boots": frozenset({"boots", "armour"}),
    "Shields": frozenset({"shield", "armour"}),
    "Tower Shields": frozenset({"shield", "armour"}),
    "Targes": frozenset({"shield", "armour"}),
    "Crest Shields": frozenset({"shield", "armour"}),
    "Bucklers": frozenset({"buckler", "armour"}),
    "Foci": frozenset({"focus", "armour"}),
    "Daggers": frozenset({"dagger", "weapon"}),
    "Claws": frozenset({"claw", "weapon"}),
    "One Hand Swords": frozenset({"one hand sword", "sword", "weapon"}),
    "Two Hand Swords": frozenset({"two hand sword", "sword", "weapon"}),
    "One Hand Axes": frozenset({"one hand axe", "weapon"}),
    "Two Hand Axes": frozenset({"two hand axe", "weapon"}),
    "One Hand Maces": frozenset({"one hand mace", "weapon"}),
    "Two Hand Maces": frozenset({"two hand mace", "weapon"}),
    "Spears": frozenset({"spear", "weapon"}),
    "Quarterstaves": frozenset({"quarterstaff", "weapon"}),
    "Bows": frozenset({"bow", "weapon"}),
    "Crossbows": frozenset({"crossbow", "weapon"}),
    "Flails": frozenset({"flail", "weapon"}),
    "Wands": frozenset({"wand", "caster", "weapon"}),
    "Staves": frozenset({"staff", "caster", "weapon"}),
    "Sceptres": frozenset({"sceptre", "caster", "weapon"}),
    "Talismans": frozenset({"talisman", "weapon"}),
}

_ADDITIONAL_SLOT_TO_AUGMENT_KEYS: dict[str, frozenset[str]] = {
    "body": frozenset({"body armour", "armour"}),
    "helmet": frozenset({"helmet", "armour"}),
    "gloves": frozenset({"gloves", "armour"}),
    "boots": frozenset({"boots", "armour"}),
    "shield": frozenset({"shield", "armour"}),
    "focus": frozenset({"focus", "armour"}),
    "weapon": frozenset({"weapon"}),
}

_PROBE_TO_CANONICAL_WEIGHTS: dict[str, tuple[str, ...]] = {
    "life": ("flat_life", "inc_life"),
    "es": ("flat_es", "global_flat_es", "inc_es"),
    "evasion": ("flat_ev", "global_flat_ev", "inc_evasion"),
    "armour": ("flat_ar", "global_flat_ar", "inc_armour"),
    "attack_speed": ("inc_as", "aps_pct", "local_aps_pct", "inc_skill_speed", "inc_skill_speed_per_corrupted"),
    "crit_chance_inc": ("inc_crit", "local_crit_pct"),
    "crit_chance": ("inc_crit", "local_crit_pct"),
    "crit_multi": ("crit_mult_flat", "inc_crit_dmg"),
    "crit_dmg": ("crit_mult_flat", "inc_crit_dmg"),
    "inc_phys": ("weapon_dps", "pdps", "local_phys_pct", "inc_phys_dmg", "extra_phys", "extra_phys_all"),
    "phys_flat": (
        "weapon_dps",
        "pdps",
        "local_phys_min",
        "local_phys_max",
        "flat_phys_min",
        "flat_phys_max",
    ),
    "inc_ele": (
        "weapon_dps",
        "edps",
        "inc_ele_attack_dmg",
        "inc_ele_dmg",
        "inc_fire",
        "inc_cold",
        "inc_light",
        "extra_fire",
        "extra_cold",
        "extra_light",
        "extra_fire_all",
        "extra_cold_all",
        "extra_light_all",
        "ele_pen_all",
        "pen_ele",
        "fire_pen",
        "pen_fire",
        "cold_pen",
        "pen_cold",
        "light_pen",
        "pen_light",
        "extra_random_ele_per_rune",
    ),
    "inc_chaos": ("inc_chaos_dmg", "extra_chaos", "extra_chaos_all"),
    "extra_phys": ("extra_phys_all",),
    "extra_phys_all": ("extra_phys",),
    "extra_fire": ("extra_fire_all",),
    "extra_fire_all": ("extra_fire",),
    "extra_cold": ("extra_cold_all",),
    "extra_cold_all": ("extra_cold",),
    "extra_light": ("extra_light_all",),
    "extra_light_all": ("extra_light",),
    "extra_chaos": ("extra_chaos_all",),
    "extra_chaos_all": ("extra_chaos",),
    "ele_pen_all": ("pen_ele", "fire_pen", "cold_pen", "light_pen", "pen_fire", "pen_cold", "pen_light"),
    "pen_ele": ("ele_pen_all", "fire_pen", "cold_pen", "light_pen", "pen_fire", "pen_cold", "pen_light"),
    "fire_pen": ("pen_fire",),
    "pen_fire": ("fire_pen",),
    "cold_pen": ("pen_cold",),
    "pen_cold": ("cold_pen",),
    "light_pen": ("pen_light",),
    "pen_light": ("light_pen",),
    "melee_gem_lv": ("strike_gem_lv",),
    "attack_gem_lv": ("strike_gem_lv",),
    "inc_attack_dmg": ("inc_attack_dmg_vs_rare_unique",),
    "inc_generic_dmg": ("cursed_enemies_inc_dmg_taken",),
    "inc_skill_speed": ("inc_skill_speed_per_corrupted",),
    "chaos_res": ("chaos_res_per_corrupted",),
    "inc_attack": (
        "inc_attack_dmg",
        "inc_atk_dmg",
        "inc_melee_dmg",
        "melee_gem_lv",
        "projectile_gem_lv",
    ),
    "inc_atk_while_surrounded": ("inc_attack_dmg_surrounded", "inc_atk_while_surrounded"),
    "inc_as_while_surrounded": ("inc_as_while_surrounded",),
    "move_speed": ("inc_ms",),
    "mana_flat": ("flat_mana", "inc_mana"),
    "mana_regen_pct": ("mana_regen_pct",),
    "mana_cost_eff": ("mana_cost_eff", "mana_cost_efficiency", "cost_efficiency"),
    "cost_efficiency": (
        "cost_efficiency",
        "mana_cost_eff",
        "mana_cost_efficiency",
        "attack_cost_efficiency",
        "life_cost_eff",
        "life_cost_efficiency",
    ),
    "attack_cost_efficiency": (
        "attack_cost_efficiency",
        "cost_efficiency",
        "mana_cost_eff",
        "mana_cost_efficiency",
    ),
    "life_cost_eff": ("life_cost_eff", "life_cost_efficiency"),
    "phys_mana_leech": ("phys_mana_leech", "mana_leech"),
    "inc_mana_leeched": ("inc_mana_leeched",),
    "mana_on_kill_pct": ("mana_on_kill_pct", "recover_mana_on_kill_pct"),
    "mana_on_kill": ("mana_on_kill", "recover_mana_on_kill"),
    "mana_on_hit": ("mana_on_hit", "attack_mana_on_hit"),
    "mana_cost_to_life_pct": ("mana_cost_to_life_pct", "spell_mana_cost_to_life_pct"),
    "flask_mana_rec_inc": (
        "flask_mana_rec_inc",
        "flask_inc_amount_pct",
        "flask_amount_recovered_inc",
        "flask_more_recovery_low_mana_pct",
        "charm_mana_on_use",
    ),
    "flask_charges_gained_inc": ("flask_charges_gained_inc", "flask_charges_gained"),
    "mana_flask_charges_per_s": ("mana_flask_charges_per_s", "flask_charges_per_second"),
    "spirit": ("spirit", "flat_spirit", "spirit_pct", "spirit_res_eff", "inc_spirit_per_corrupted", "spirit_per_idol"),
    "spirit_pct": ("spirit_pct", "spirit", "flat_spirit", "inc_spirit_per_corrupted"),
    "spirit_res_eff": ("spirit_res_eff",),
    "ehp": (
        "flat_life",
        "inc_life",
        "flat_es",
        "global_flat_es",
        "inc_es",
        "flat_ev",
        "global_flat_ev",
        "inc_evasion",
        "flat_ar",
        "global_flat_ar",
        "inc_armour",
    ),
    "dps": (
        "weapon_dps",
        "pdps",
        "edps",
        "inc_as",
        "aps_pct",
        "inc_crit",
        "crit_mult_flat",
        "inc_crit_dmg",
        "inc_ele_attack_dmg",
        "inc_generic_dmg",
        "inc_attack_dmg",
        "inc_attack_dmg_vs_rare_unique",
        "melee_gem_lv",
        "strike_gem_lv",
        "spell_gem_lv",
        "projectile_gem_lv",
        "flat_acc",
        "extra_phys",
        "extra_phys_all",
        "extra_fire",
        "extra_fire_all",
        "extra_cold",
        "extra_cold_all",
        "extra_light",
        "extra_light_all",
        "extra_chaos",
        "extra_chaos_all",
        "ele_pen_all",
        "pen_ele",
        "fire_pen",
        "pen_fire",
        "cold_pen",
        "pen_cold",
        "light_pen",
        "pen_light",
        "inc_skill_speed_per_corrupted",
        "extra_random_ele_per_rune",
        "cursed_enemies_inc_dmg_taken",
    ),
}

_DPS_WEIGHT_KEYS: frozenset[str] = frozenset(
    {
        "dps",
        "weapon_dps",
        "pdps",
        "edps",
        "local_phys_pct",
        "local_phys_min",
        "local_phys_max",
        "local_fire_min",
        "local_fire_max",
        "local_cold_min",
        "local_cold_max",
        "local_light_min",
        "local_light_max",
        "local_chaos_min",
        "local_chaos_max",
        "local_aps_pct",
        "local_crit_flat",
        "local_crit_pct",
        "flat_phys_min",
        "flat_phys_max",
        "flat_fire_min",
        "flat_fire_max",
        "flat_cold_min",
        "flat_cold_max",
        "flat_light_min",
        "flat_light_max",
        "flat_chaos_min",
        "flat_chaos_max",
        "inc_as",
        "aps_pct",
        "inc_skill_speed",
        "inc_crit",
        "crit_mult_flat",
        "inc_crit_dmg",
        "crit_dmg_bonus",
        "melee_gem_lv",
        "attack_gem_lv",
        "projectile_gem_lv",
        "spell_gem_lv",
        "all_gem_lv",
        "all_skill_lv",
        "inc_phys",
        "inc_phys_dmg",
        "inc_ele",
        "inc_ele_dmg",
        "inc_ele_attack_dmg",
        "inc_fire",
        "inc_cold",
        "inc_light",
        "inc_chaos",
        "inc_chaos_dmg",
        "inc_attack",
        "inc_attack_dmg",
        "inc_atk_dmg",
        "inc_melee_dmg",
        "inc_spell_dmg",
        "inc_generic_dmg",
        "flat_acc",
        "global_flat_acc",
        "extra_phys",
        "extra_phys_all",
        "extra_fire",
        "extra_fire_all",
        "extra_cold",
        "extra_cold_all",
        "extra_light",
        "extra_light_all",
        "extra_chaos",
        "extra_chaos_all",
        "inc_attack_dmg_vs_rare_unique",
        "ele_pen_all",
        "pen_ele",
        "fire_pen",
        "pen_fire",
        "cold_pen",
        "pen_cold",
        "light_pen",
        "pen_light",
        "strike_gem_lv",
        "inc_skill_speed_per_corrupted",
        "extra_random_ele_per_rune",
        "cursed_enemies_inc_dmg_taken",
    }
)
_EHP_WEIGHT_KEYS: frozenset[str] = frozenset(
    {
        "ehp",
        "life",
        "flat_life",
        "inc_life",
        "pct_life",
        "life_regen_flat",
        "life_regen_pct",
        "es",
        "flat_es",
        "global_flat_es",
        "inc_es",
        "evasion",
        "flat_ev",
        "global_flat_ev",
        "inc_evasion",
        "armour",
        "flat_ar",
        "global_flat_ar",
        "inc_armour",
        "local_ar_flat",
        "local_ar_pct",
        "local_ev_flat",
        "local_ev_pct",
        "local_es_flat",
        "local_es_pct",
        "fire_res",
        "cold_res",
        "light_res",
        "chaos_res",
        "all_ele_res",
        "max_fire_res",
        "max_cold_res",
        "max_light_res",
        "max_chaos_res",
        "flat_mana",
        "inc_mana",
        "reduced_crit_dmg_taken",
    }
)
_RES_ATTR_WEIGHT_KEYS: frozenset[str] = frozenset(
    {
        "fire_res",
        "cold_res",
        "light_res",
        "chaos_res",
        "all_ele_res",
        "str",
        "dex",
        "int",
        "all_attrs",
        "all_attributes",
    }
)


# ===========================================================================
# 1. Base Type Loader & Slot Mapping
# ===========================================================================


def _clean_html(text: str) -> str:
    return _HTML_TAG_RE.sub("", str(text or "")).strip()


def _format_num(val_num: float) -> str:
    if abs(val_num - round(val_num)) <= 1e-9:
        return str(round(val_num))
    return f"{val_num:.2f}".rstrip("0").rstrip(".")


def _render_implicit_midroll(line: str) -> str:
    def _sub(match: re.Match[str]) -> str:
        lo = float(match.group(1))
        hi = float(match.group(2))
        mid = 0.5 * (lo + hi)
        if float(lo).is_integer() and float(hi).is_integer():
            return str(math.floor((lo + hi) / 2.0 + 1e-9))
        return _format_num(round(mid, 2))

    return _RANGE_RE.sub(_sub, str(line).strip())


def _midroll_values_for_lines(raw_lines: Sequence[str]) -> tuple[float, ...]:
    vals: list[float] = []
    for raw_ln in raw_lines:
        for match in _RANGE_RE.finditer(str(raw_ln).strip()):
            lo = float(match.group(1))
            hi = float(match.group(2))
            if float(lo).is_integer() and float(hi).is_integer():
                vals.append(float(math.floor((lo + hi) / 2.0 + 1e-9)))
            else:
                vals.append(round(0.5 * (lo + hi), 2))
    return tuple(vals)


def _parse_implicit_effects(lines: Sequence[str], item_class: str) -> dict[str, float]:
    is_weapon = item_class in im.WEAPON_CLASSES
    is_armour = item_class in im.ARMOUR_CLASSES or item_class == "Bucklers"
    loc: dict[str, float] = {}
    glob: dict[str, float] = {}
    for raw_ln in lines:
        rendered = _render_implicit_midroll(raw_ln)
        if not rendered:
            continue
        if m := _EXTRA_SKILL_SLOT_RE.search(rendered):
            glob["extra_skill_slots"] = glob.get("extra_skill_slots", 0.0) + float(m.group(1))
            continue
        try:
            im.parse_mod_line(rendered, is_weapon, is_armour, loc, glob)
        except ValueError:
            continue
    if loc:
        for lk, lv in loc.items():
            key = lk if lk.startswith("local_") else f"local_{lk}"
            glob[key] = glob.get(key, 0.0) + float(lv)
    return glob


def _armour_defence_tag(base_def: im.BaseItemDef) -> str:
    tags: list[str] = []
    if base_def.base_armour > 0.0:
        tags.append("str")
    if base_def.base_evasion > 0.0:
        tags.append("dex")
    if base_def.base_es > 0.0:
        tags.append("int")
    return "_".join(tags)


@functools.lru_cache(maxsize=1)
def _load_bases_1_0_cached() -> dict[str, im.BaseItemDef]:
    if not _BASES_JSON_PATH.is_file():
        return {}
    raw = json.loads(_BASES_JSON_PATH.read_text(encoding="utf-8"))
    bases_raw = raw.get("bases", raw) if isinstance(raw, Mapping) else {}
    out: dict[str, im.BaseItemDef] = {}
    if not isinstance(bases_raw, Mapping):
        return out
    for name_key, obj in bases_raw.items():
        if not isinstance(obj, Mapping):
            continue
        bname = str(obj.get("name") or name_key).strip()
        icls = str(obj.get("item_class") or "").strip()
        if not bname or not icls:
            continue
        imp_lines = tuple(str(x).strip() for x in (obj.get("implicit_lines") or ()) if str(x).strip())
        imp_eff = _parse_implicit_effects(imp_lines, icls)
        out[bname] = im.BaseItemDef(
            base_name=bname,
            item_class=icls,
            req_lv=int(obj.get("req_lv", 0) or 0),
            req_str=int(obj.get("req_str", 0) or 0),
            req_dex=int(obj.get("req_dex", 0) or 0),
            req_int=int(obj.get("req_int", 0) or 0),
            base_armour=float(obj.get("base_armour", 0.0) or 0.0),
            base_evasion=float(obj.get("base_evasion", 0.0) or 0.0),
            base_es=float(obj.get("base_es", 0.0) or 0.0),
            base_block=float(obj.get("base_block", 0.0) or 0.0),
            base_ms_pen=float(obj.get("base_ms_pen", 0.0) or 0.0),
            phys_min=float(obj.get("phys_min", 0.0) or 0.0),
            phys_max=float(obj.get("phys_max", 0.0) or 0.0),
            base_crit=float(obj.get("base_crit", 0.0) or 0.0),
            base_aps=float(obj.get("base_aps", 0.0) or 0.0),
            implicit_lines=imp_lines,
            implicit_effects=imp_eff,
            cold_min=float(obj.get("cold_min", 0.0) or 0.0),
            cold_max=float(obj.get("cold_max", 0.0) or 0.0),
            fire_min=float(obj.get("fire_min", 0.0) or 0.0),
            fire_max=float(obj.get("fire_max", 0.0) or 0.0),
            lightning_min=float(obj.get("lightning_min", 0.0) or 0.0),
            lightning_max=float(obj.get("lightning_max", 0.0) or 0.0),
            chaos_min=float(obj.get("chaos_min", 0.0) or 0.0),
            chaos_max=float(obj.get("chaos_max", 0.0) or 0.0),
        )
    return out


def load_bases_1_0() -> dict[str, im.BaseItemDef]:
    """Load and cache all 1,800 GGPK PoE2 1.0+ base items (returns defensive copies of mutable ``implicit_effects``)."""
    return {
        k: dataclasses.replace(v, implicit_effects=dict(v.implicit_effects))
        for k, v in _load_bases_1_0_cached().items()
    }


@functools.lru_cache(maxsize=1)
def _available_mod_tables() -> frozenset[str]:
    if not _P.MODS_DIR.is_dir():
        return frozenset()
    return frozenset(p.stem for p in _P.MODS_DIR.glob("*.json"))


def _table_exists(table_name: str) -> bool:
    return table_name in _available_mod_tables()


@functools.lru_cache(maxsize=1)
def _merged_bases_cached() -> dict[str, im.BaseItemDef]:
    merged = dict(_load_bases_1_0_cached())
    # Preserve canonical catalog overrides where both exist.
    merged.update(cat.all_base_items())
    return merged


def mod_table_for_base(slot: str, base_def: im.BaseItemDef) -> str | None:
    """Map ANY PoE2 1.0+ base item across all 32 classes to its ``mods_json`` table name, or ``None``."""
    del slot  # table identity is strictly determined by the base item itself
    cls = base_def.item_class
    if cls in _SKIP_CLASSES:
        return None
    if cls == "Jewels":
        bname = base_def.base_name
        if bname in ("Ruby", "Sapphire", "Emerald", "Diamond") and _table_exists(bname):
            return bname
        for jewel_tok in ("Ruby", "Sapphire", "Emerald", "Diamond"):
            if jewel_tok in bname and _table_exists(jewel_tok):
                return jewel_tok
        return None
    if cls in _DIRECT_MOD_TABLES:
        tbl = _DIRECT_MOD_TABLES[cls]
        return tbl if _table_exists(tbl) else None
    if cls in ("Shields", "Tower Shields", "Targes", "Crest Shields"):
        tag = _armour_defence_tag(base_def)
        if not tag:
            return None
        cand = f"Shields_{tag}"
        return cand if _table_exists(cand) else None
    if cls in _ARMOUR_DEF_TAG_CLASSES:
        prefix = cls.replace(" ", "_")
        tag = _armour_defence_tag(base_def)
        if tag:
            cand = f"{prefix}_{tag}"
            if _table_exists(cand):
                return cand
        # Priority-1 note (poe2db.tw): all 17 tri-stat (str_dex_int) bases are either unique-only
        # (Grand Regalia/Sacrificial Regalia/Grand Visage/Grand Manchettes/Grand Cuisses),
        # race-reward (Golden Mantle / BodyDemigods1), or Breach Ring-mod-only (Grasping Mail:
        # "Can roll Ring Modifiers"). core/item_model.py:validate_mod_table_for_base strictly rejects
        # cross-tag/cross-class tables, so returning None is required for PoE2 1.0+ legality.
        return None
    return None


def _slot_target_kind(slot: str) -> str:
    s = str(slot).strip().lower()
    if s.startswith(("bodyarmour", "body armour", "body_armour", "body")):
        return "body"
    if s.startswith("helm"):
        return "helmet"
    if s.startswith("glove"):
        return "gloves"
    if s.startswith("boot"):
        return "boots"
    if s.startswith("ring"):
        return "ring"
    if s.startswith("amulet"):
        return "amulet"
    if s.startswith("belt"):
        return "belt"
    if s.startswith("offhand"):
        return "offhand"
    if s.startswith("weapon"):
        return "weapon"
    if s.startswith(("jewel", "socket")):
        return "jewel"
    return s


def _base_sort_key(bdef: im.BaseItemDef) -> tuple[int, float, str]:
    wdps = 0.0
    if bdef.item_class in im.WEAPON_CLASSES and bdef.base_aps > 0.0:
        avg_dmg = 0.5 * (
            bdef.phys_min
            + bdef.phys_max
            + bdef.fire_min
            + bdef.fire_max
            + bdef.cold_min
            + bdef.cold_max
            + bdef.lightning_min
            + bdef.lightning_max
            + bdef.chaos_min
            + bdef.chaos_max
        )
        wdps = avg_dmg * bdef.base_aps
    def_score = bdef.base_armour + bdef.base_evasion + bdef.base_es * 2.5
    return (-int(bdef.req_lv), -(wdps if wdps > 0.0 else def_score), bdef.base_name)


@functools.lru_cache(maxsize=256)
def _all_legal_bases_for_slot_cached(
    slot: str,
    ilvl_cap: int,
    char_lv: int,
    allowed_w_key: tuple[str, ...],
    arch_tag: str | None,
    mainhand_class: str | None,
) -> tuple[im.BaseItemDef, ...]:
    merged = _merged_bases_cached()

    kind = _slot_target_kind(slot)
    if (
        kind == "offhand"
        and mainhand_class is not None
        and mainhand_class in _TWO_HAND_WEAPON_CLASSES
        and mainhand_class != "Bows"
    ):
        return ()

    max_req_lv = min(ilvl_cap, char_lv)
    allowed_w = set(allowed_w_key)

    simple_map = {
        "body": "Body Armours",
        "helmet": "Helmets",
        "gloves": "Gloves",
        "boots": "Boots",
        "ring": "Rings",
        "amulet": "Amulets",
        "belt": "Belts",
        "jewel": "Jewels",
    }

    unsupported_bases = cat.POB2_UNSUPPORTED_BASES
    out: list[im.BaseItemDef] = []
    for bdef in merged.values():
        if bdef.base_name in _EPHEMERAL_BASES or bdef.base_name in unsupported_bases:
            continue
        if int(bdef.req_lv) > max_req_lv:
            continue
        cls = bdef.item_class
        if kind in simple_map:
            if cls != simple_map[kind]:
                continue
        elif kind == "weapon":
            if cls not in im.WEAPON_CLASSES:
                continue
            if allowed_w and cls not in allowed_w:
                continue
        elif kind == "offhand":
            if mainhand_class == "Bows":
                if cls != "Quivers":
                    continue
            elif cls in _OFFHAND_CLASSES:
                pass
            elif cls in _ONE_HAND_WEAPON_CLASSES:
                if allowed_w and cls not in allowed_w:
                    continue
            else:
                continue
        else:
            continue

        if (
            arch_tag is not None
            and (
                cls in _ARMOUR_DEF_TAG_CLASSES
                or cls in ("Shields", "Tower Shields", "Targes", "Crest Shields", "Bucklers", "Foci")
            )
            and _armour_defence_tag(bdef) != arch_tag
        ):
            continue

        # Fail-closed on unmodeled special/variant bases (e.g. Portent/Absent/Distorted Amulets,
        # Tenebrous/Penumbra/Dusk/Gloam Rings).
        if any("{variant:" in imp or _MODIFIERS_ALLOWED_RE.search(imp) for imp in (bdef.implicit_lines or ())):
            continue

        if cls not in _SKIP_CLASSES and mod_table_for_base(slot, bdef) is None:
            continue
        out.append(bdef)

    out.sort(key=_base_sort_key)
    return tuple(out)


def all_legal_bases_for_slot(
    slot: str,
    stage: StageSpec,
    *,
    allowed_weapon_classes: Sequence[str] = (),
    archetype: str | None = None,
    mainhand_class: str | None = None,
) -> list[im.BaseItemDef]:
    """Return all legal PoE2 1.0+ base items for ``slot`` at ``stage`` across all defence combos."""
    allowed_w_key = tuple(sorted({str(w) for w in allowed_weapon_classes if str(w).strip()}))
    arch_tag: str | None = None
    if archetype is not None:
        arch_tag = _ARCHETYPE_TO_TAG.get(str(archetype).strip().lower())
    return list(
        _all_legal_bases_for_slot_cached(
            slot,
            int(stage.ilvl_cap),
            int(stage.char_lv),
            allowed_w_key,
            arch_tag,
            mainhand_class,
        )
    )


# ===========================================================================
# 2. Legal Rare Affix Enumeration & Policy Filtering
# ===========================================================================


def _render_affix_lines(raw_html: str, ranges: Sequence[tuple[float, float]], vals: Sequence[float]) -> tuple[str, ...]:
    parts = [_clean_html(part) for part in _BR_SPLIT_RE.split(str(raw_html or ""))]
    joined = "\n".join(p for p in parts if p)
    matches = list(_RANGE_RE.finditer(joined))
    if len(matches) != len(vals):
        return tuple(ln.strip() for ln in joined.splitlines() if ln.strip())
    rendered = joined
    for match, val_num in reversed(list(zip(matches, vals, strict=True))):
        rendered = rendered[: match.start()] + _format_num(float(val_num)) + rendered[match.end() :]
    return tuple(ln.strip() for ln in rendered.splitlines() if ln.strip())


def _is_weapon_slot(slot: str, base_def: im.BaseItemDef) -> bool:
    del slot
    return base_def.item_class in im.WEAPON_CLASSES


@functools.lru_cache(maxsize=256)
def _affix_pool_cached(
    table_name: str,
    slot: str,
    base_name: str,
    item_class: str,
    tier: str,
    stage_num: int,
    ilvl_cap: int,
    max_attr_suffix_points: int | None,
) -> tuple[tuple[dict[str, Any], ...], tuple[dict[str, Any], ...]]:
    is_weapon = item_class in im.WEAPON_CLASSES
    is_armour = item_class in im.ARMOUR_CLASSES or item_class == "Bucklers"
    tbl = im.load_mod_table(table_name)
    cap = rp.RARE_ROLL_POSITION_CAP.get(tier)
    frac = 0.75 if cap is None else min(0.50, float(cap)) if tier == "campaign" else float(cap)
    max_t1 = rp.RARE_MAX_T1.get(tier, 0)
    stage_attr_bud = rp.stage_generic_rare_attr_budget(stage_num, tier)
    eff_attr_cap: int | None
    if stage_attr_bud is not None:
        eff_attr_cap = (
            max(0, int(stage_attr_bud))
            if max_attr_suffix_points is None
            else max(0, min(int(stage_attr_bud), int(max_attr_suffix_points)))
        )
    else:
        eff_attr_cap = None if max_attr_suffix_points is None else max(0, int(max_attr_suffix_points))
    allow_attrs = False if is_weapon else (eff_attr_cap is None or eff_attr_cap > 0)

    prefixes: list[dict[str, Any]] = []
    suffixes: list[dict[str, Any]] = []

    for mod_name, entry in tbl.items():
        gen_id = str(entry.get("ModGenerationTypeID", ""))
        if gen_id not in ("1", "2"):
            continue
        lv = int(entry.get("Level", 1))
        if lv > ilvl_cap:
            continue
        atier = int(entry.get("_tier", 1))
        if tier != "campaign" and max_t1 == 0 and atier == 1 and item_class != "Jewels":
            continue

        raw_html = str(entry.get("str", ""))
        ranges = tuple(rp.parse_rare_mod_ranges(raw_html))
        raw_vals: list[float] = []
        for lo, hi in ranges:
            raw_v = lo + (hi - lo) * frac
            if float(lo).is_integer() and float(hi).is_integer():
                raw_vals.append(float(int(raw_v + 1e-9)))
            else:
                raw_vals.append(round(raw_v, 2))
        clamped = rp.clamp_rare_affix_values(raw_html, raw_vals, tier)
        vals = tuple(
            float(round(v)) if (float(lo).is_integer() and float(hi).is_integer()) else float(v)
            for v, (lo, hi) in zip(clamped, ranges, strict=True)
        )

        lines = _render_affix_lines(raw_html, ranges, vals)
        if not lines:
            continue

        # Parse every line fail-closed; skip mods that raise or yield zero stats.
        loc: dict[str, float] = {}
        glob: dict[str, float] = {}
        parse_ok = True
        for ln in lines:
            before_loc = dict(loc)
            before_glob = dict(glob)
            try:
                im.parse_mod_line(ln, is_weapon, is_armour, loc, glob)
            except ValueError:
                if _LIGHT_RADIUS_RE.search(ln):
                    continue
                parse_ok = False
                break
            if loc == before_loc and glob == before_glob:
                if _LIGHT_RADIUS_RE.search(ln):
                    continue
                parse_ok = False
                break
        if not parse_ok or (not loc and not glob):
            continue

        attr_cost = rp.count_rare_explicit_attr_points(lines)[3]
        if attr_cost == 0:
            for ln_a in lines:
                m_dual = _DUAL_ATTR_RE.fullmatch(ln_a.strip())
                if m_dual:
                    attr_cost += 2 * int(m_dual.group(1))
        if tier in rp.GENERIC_ONLY_RARE_TIERS and eff_attr_cap is not None and attr_cost > eff_attr_cap:
            continue
        if max_attr_suffix_points is not None and attr_cost > max_attr_suffix_points:
            continue

        if tier in rp.GENERIC_ONLY_RARE_TIERS:
            pol_errs = rp.validate_rare_item_policy(
                tier,
                slot=slot,
                item_name=base_name,
                explicit_lines=lines,
                affix_tiers=(atier,),
                affix_ranges_and_values=((mod_name, ranges, vals),),
                stage_num=stage_num,
                allow_generic_attrs=allow_attrs,
            )
            if pol_errs:
                continue

        gen = "P" if gen_id == "1" else "S"
        rec = {
            "mod_name": mod_name,
            "family": im.canonicalize_mod_families(str(f) for f in entry.get("ModFamilyList", ())),
            "generation": gen,
            "affix_tier": atier,
            "level": lv,
            "values": vals,
            "ranges": ranges,
            "parsed_stats": glob,
            "local_stats": loc,
            "attr_cost": int(attr_cost),
            "line_text": "\n".join(lines),
            "table_name": table_name,
        }
        if gen == "P":
            prefixes.append(rec)
        else:
            suffixes.append(rec)

    prefixes.sort(key=lambda r: (r["level"], -r["affix_tier"], r["mod_name"]), reverse=True)
    suffixes.sort(key=lambda r: (r["level"], -r["affix_tier"], r["mod_name"]), reverse=True)
    return (tuple(prefixes), tuple(suffixes))


def _all_legal_affixes_for_base_ro(
    slot: str,
    base_def: im.BaseItemDef,
    stage: StageSpec,
    *,
    max_attr_suffix_points: int | None = None,
) -> tuple[tuple[dict[str, Any], ...], tuple[dict[str, Any], ...]]:
    """Read-only no-copy helper returning cached ``(prefixes, suffixes)`` tuples."""
    table_name = mod_table_for_base(slot, base_def)
    if table_name is None:
        return ((), ())
    tier = str(stage.tier)
    if tier in rp.GENERIC_ONLY_RARE_TIERS:
        pool_slot = str(slot)
        pool_base_name = base_def.base_name
    else:
        pool_slot = ""
        pool_base_name = ""
    return _affix_pool_cached(
        table_name,
        pool_slot,
        pool_base_name,
        base_def.item_class,
        tier,
        int(stage.stage_num),
        int(stage.ilvl_cap),
        None if max_attr_suffix_points is None else int(max_attr_suffix_points),
    )


def _copy_affix_dict(a: dict[str, Any]) -> dict[str, Any]:
    out = dict(a)
    for key in ("parsed_stats", "local_stats"):
        val_d = out.get(key)
        if isinstance(val_d, dict):
            out[key] = dict(val_d)
    return out


def all_legal_affixes_for_base(
    slot: str,
    base_def: im.BaseItemDef,
    stage: StageSpec,
    *,
    max_attr_suffix_points: int | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return ``(legal_prefixes, legal_suffixes)`` for ``base_def`` under ``stage`` and ``roll_policy``."""
    prefs, suffs = _all_legal_affixes_for_base_ro(
        slot,
        base_def,
        stage,
        max_attr_suffix_points=max_attr_suffix_points,
    )
    return ([_copy_affix_dict(p) for p in prefs], [_copy_affix_dict(s) for s in suffs])


# ===========================================================================
# 3. Rare Affix Scoring & Exact Optimal Rare Synthesis
# ===========================================================================


_EHP_PROJECTION_SCALES: dict[str, float] = {
    "flat_life": 0.002,
    "flat_es": 0.002,
    "global_flat_es": 0.002,
    "flat_ev": 0.0005,
    "global_flat_ev": 0.0005,
    "flat_ar": 0.0005,
    "global_flat_ar": 0.0005,
    "inc_life": 0.008,
    "inc_es": 0.008,
    "inc_evasion": 0.008,
    "inc_armour": 0.008,
}


_EXTRA_PROJECTION_KEYS: frozenset[str] = frozenset(
    {
        "extra_phys",
        "extra_phys_all",
        "extra_fire",
        "extra_fire_all",
        "extra_cold",
        "extra_cold_all",
        "extra_light",
        "extra_light_all",
        "extra_chaos",
        "extra_chaos_all",
    }
)
_EXTRA_FROM_INC_PROBES: frozenset[str] = frozenset({"inc_phys", "inc_ele", "inc_chaos", "dps"})
_EXTRA_FROM_INC_SCALE: float = 8.0


def _project_stat_weights(raw_weights: Mapping[str, float]) -> dict[str, float]:
    """Project optimizer probe keys into canonical scoring keys using max (never double-summing)."""
    out: dict[str, float] = {}
    for k, v in raw_weights.items():
        ks = str(k)
        fv = float(v)
        out[ks] = fv if ks not in out else max(out[ks], fv)
    for probe_key, canon_keys in _PROBE_TO_CANONICAL_WEIGHTS.items():
        pv = float(raw_weights.get(probe_key, 0.0))
        if pv == 0.0:
            continue
        if probe_key == "ehp":
            for ck in canon_keys:
                out[ck] = max(out.get(ck, 0.0), pv * _EHP_PROJECTION_SCALES[ck])
        elif probe_key in _EXTRA_FROM_INC_PROBES:
            for ck in canon_keys:
                scale = _EXTRA_FROM_INC_SCALE if ck in _EXTRA_PROJECTION_KEYS else 1.0
                out[ck] = max(out.get(ck, 0.0), pv * scale)
        else:
            for ck in canon_keys:
                out[ck] = max(out.get(ck, 0.0), pv)
    return out


_DPS_SHADOW_ATTENUATE_KEYS: frozenset[str] = frozenset(
    {
        "fire_res",
        "cold_res",
        "light_res",
        "chaos_res",
        "all_ele_res",
        "str",
        "dex",
        "int",
        "all_attrs",
        "all_attributes",
        "item_rarity",
        "ehp",
    }
)


def _effective_weights(
    stat_weights: Mapping[str, float],
    constraint_shadows: Mapping[str, float],
    focus_mode: str,
) -> dict[str, float]:
    mode = str(focus_mode or "balanced").strip().lower()
    raw_combined: dict[str, float] = {}
    for k, v in stat_weights.items():
        ks = str(k)
        raw_combined[ks] = raw_combined.get(ks, 0.0) + float(v)
    for k, v in constraint_shadows.items():
        ks = str(k)
        fv = float(v)
        if mode == "dps" and ks in _DPS_SHADOW_ATTENUATE_KEYS:
            fv *= 0.10
        elif mode == "res_attr" and ks in _RES_ATTR_WEIGHT_KEYS:
            fv *= 1.2
        raw_combined[ks] = raw_combined.get(ks, 0.0) + fv
    combined = _project_stat_weights(raw_combined)

    if mode == "dps":
        for k in list(combined):
            if k in _DPS_WEIGHT_KEYS:
                combined[k] *= 2.0
    elif mode == "ehp":
        for k in list(combined):
            if k in _EHP_WEIGHT_KEYS:
                combined[k] *= 2.0
    elif mode == "rarity":
        cur = combined.get("item_rarity", 0.0)
        combined["item_rarity"] = max(cur, 0.06) * 2.5
    elif mode == "res_attr":
        for k in list(combined):
            if k in _RES_ATTR_WEIGHT_KEYS:
                combined[k] *= 2.5
    return combined


_FLAT_PHYS_KEYS: frozenset[str] = frozenset({"flat_phys_min", "flat_phys_max", "glob_phys_min", "glob_phys_max"})
_FLAT_ELE_KEYS: frozenset[str] = frozenset(
    {
        "flat_fire_min",
        "flat_fire_max",
        "glob_fire_min",
        "glob_fire_max",
        "flat_cold_min",
        "flat_cold_max",
        "glob_cold_min",
        "glob_cold_max",
        "flat_light_min",
        "flat_light_max",
        "glob_light_min",
        "glob_light_max",
    }
)
_FLAT_CHAOS_KEYS: frozenset[str] = frozenset({"flat_chaos_min", "flat_chaos_max", "glob_chaos_min", "glob_chaos_max"})


@dataclasses.dataclass(frozen=True, slots=True)
class _ScorerCtx:
    w_dps: float
    w_pdps: float
    w_edps: float
    w_all_ele_res: float
    w_all_attrs: float
    w_inc_ele_fb: float
    w_flat_phys_fb: float
    w_flat_ele_fb: float
    w_flat_chaos_fb: float
    w_inc_crit_x5: float
    w_flat_ar: float
    w_flat_ev: float
    w_flat_es: float
    q_mult: float
    is_weapon: bool
    is_armour: bool
    aps: float
    base_phys_q: float
    base_ele: float
    base_crit: float
    base_armour_q: float
    base_evasion_q: float
    base_es_q: float
    crit_mult_eff: float = 1.5


def _resolve_crit_mult_eff(weights: Mapping[str, float], crit_mult_eff: float | None = None) -> float:
    """Resolve effective crit damage bonus multiplier in ``[1.0, 5.0]``."""
    if crit_mult_eff is not None:
        return max(1.0, min(5.0, float(crit_mult_eff)))
    explicit = weights.get("crit_mult_eff")
    if explicit is not None:
        try:
            fv = float(explicit)
            if fv > 0.0:
                return max(1.0, min(5.0, fv))
        except (TypeError, ValueError):
            pass
    w_cdb = max(
        float(weights.get("crit_dmg_bonus", 0.0) or 0.0),
        float(weights.get("crit_mult_flat", 0.0) or 0.0),
        float(weights.get("inc_crit_dmg", 0.0) or 0.0),
        float(weights.get("crit_multi", 0.0) or 0.0),
        float(weights.get("crit_dmg", 0.0) or 0.0),
    )
    w_cc = max(
        float(weights.get("inc_crit", 0.0) or 0.0),
        float(weights.get("crit_chance_inc", 0.0) or 0.0),
        float(weights.get("crit_chance", 0.0) or 0.0),
    )
    if w_cdb > 0.0 and w_cc > 0.0:
        return max(1.0, min(5.0, 1.5 * (w_cdb / w_cc)))
    return 1.5


def _build_scorer_ctx(
    weights: Mapping[str, float],
    base_def: im.BaseItemDef | None = None,
    quality: int = 20,
    *,
    crit_mult_eff: float | None = None,
) -> _ScorerCtx:
    w_dps = float(weights.get("weapon_dps", 0.0)) or float(weights.get("dps", 0.0))
    w_pdps = float(weights.get("pdps", 0.0))
    w_edps = float(weights.get("edps", 0.0))
    w_inc_phys = float(weights.get("inc_phys", 0.0))
    w_inc_ele = float(weights.get("inc_ele", 0.0))
    w_inc_chaos = float(weights.get("inc_chaos", 0.0))
    w_res_sum = (
        float(weights.get("fire_res", 0.0)) + float(weights.get("cold_res", 0.0)) + float(weights.get("light_res", 0.0))
    )
    w_attr_sum = float(weights.get("str", 0.0)) + float(weights.get("dex", 0.0)) + float(weights.get("int", 0.0))
    q_mult = 1.0 + max(0, int(quality)) / 100.0
    is_weapon = False
    is_armour = False
    aps = 0.1
    base_phys_q = 0.0
    base_ele = 0.0
    base_crit = 0.0
    base_armour_q = 0.0
    base_evasion_q = 0.0
    base_es_q = 0.0
    if base_def is not None:
        if base_def.item_class in im.WEAPON_CLASSES:
            is_weapon = True
            aps = max(0.1, float(base_def.base_aps))
            base_phys_q = 0.5 * (base_def.phys_min + base_def.phys_max) * q_mult
            base_ele = 0.5 * (
                base_def.fire_min
                + base_def.fire_max
                + base_def.cold_min
                + base_def.cold_max
                + base_def.lightning_min
                + base_def.lightning_max
                + base_def.chaos_min
                + base_def.chaos_max
            )
            base_crit = float(base_def.base_crit)
        elif base_def.item_class in im.ARMOUR_CLASSES or base_def.item_class == "Bucklers":
            is_armour = True
            base_armour_q = float(base_def.base_armour) * q_mult
            base_evasion_q = float(base_def.base_evasion) * q_mult
            base_es_q = float(base_def.base_es) * q_mult
    return _ScorerCtx(
        w_dps=w_dps,
        w_pdps=w_pdps,
        w_edps=w_edps,
        w_all_ele_res=max(float(weights.get("all_ele_res", 0.0)), w_res_sum),
        w_all_attrs=max(
            float(weights.get("all_attrs", 0.0)),
            float(weights.get("all_attributes", 0.0)),
            w_attr_sum,
        ),
        w_inc_ele_fb=max(float(weights.get("inc_ele_dmg", 0.0)), float(weights.get("inc_ele_attack_dmg", 0.0))),
        w_flat_phys_fb=0.5 * max(w_pdps, w_inc_phys * 0.25),
        w_flat_ele_fb=0.5 * max(w_edps, w_inc_ele * 0.25),
        w_flat_chaos_fb=0.5 * max(w_edps, w_inc_chaos * 0.25),
        w_inc_crit_x5=float(weights.get("inc_crit", 0.0)) * 5.0,
        w_flat_ar=float(weights.get("flat_ar", 0.0)),
        w_flat_ev=float(weights.get("flat_ev", 0.0)),
        w_flat_es=float(weights.get("flat_es", 0.0)),
        q_mult=q_mult,
        is_weapon=is_weapon,
        is_armour=is_armour,
        aps=aps,
        base_phys_q=base_phys_q,
        base_ele=base_ele,
        base_crit=base_crit,
        base_armour_q=base_armour_q,
        base_evasion_q=base_evasion_q,
        base_es_q=base_es_q,
        crit_mult_eff=_resolve_crit_mult_eff(weights, crit_mult_eff),
    )


def _score_with_ctx(
    local_stats: Mapping[str, float],
    global_stats: Mapping[str, float],
    weights: Mapping[str, float],
    ctx: _ScorerCtx,
) -> float:
    score = 0.0
    for k, v in global_stats.items():
        fv = float(v)
        if k == "all_ele_res":
            score += fv * ctx.w_all_ele_res
            continue
        if k in ("all_attrs", "all_attributes"):
            score += fv * ctx.w_all_attrs
            continue
        w_direct = weights.get(k)
        if w_direct:
            score += fv * float(w_direct)
            continue
        if k == "inc_ele":
            score += fv * ctx.w_inc_ele_fb
        elif k in _FLAT_PHYS_KEYS:
            score += fv * ctx.w_flat_phys_fb
        elif k in _FLAT_ELE_KEYS:
            score += fv * ctx.w_flat_ele_fb
        elif k in _FLAT_CHAOS_KEYS:
            score += fv * ctx.w_flat_chaos_fb

    if local_stats:
        for k, v in local_stats.items():
            lk = k if k.startswith("local_") else f"local_{k}"
            w_direct = weights.get(lk)
            if w_direct:
                score += float(v) * float(w_direct)

        if ctx.is_weapon:
            aps = ctx.aps
            flat_phys = 0.5 * (local_stats.get("phys_min", 0.0) + local_stats.get("phys_max", 0.0))
            flat_ele = 0.5 * (
                local_stats.get("fire_min", 0.0)
                + local_stats.get("fire_max", 0.0)
                + local_stats.get("cold_min", 0.0)
                + local_stats.get("cold_max", 0.0)
                + local_stats.get("light_min", 0.0)
                + local_stats.get("light_max", 0.0)
                + local_stats.get("chaos_min", 0.0)
                + local_stats.get("chaos_max", 0.0)
            )
            phys_pct = local_stats.get("phys_pct", 0.0)
            aps_pct = local_stats.get("aps_pct", 0.0)
            new_phys = (ctx.base_phys_q + flat_phys * ctx.q_mult) * (1.0 + phys_pct / 100.0)
            delta_pdps = (new_phys - ctx.base_phys_q) * aps + (ctx.base_phys_q + ctx.base_ele) * aps * (aps_pct / 100.0)
            delta_edps = flat_ele * aps
            score += delta_pdps * (ctx.w_dps + ctx.w_pdps)
            score += delta_edps * (ctx.w_dps + ctx.w_edps)
            if (crit_flat := local_stats.get("crit_flat", 0.0)) != 0.0:
                score += crit_flat * ctx.w_inc_crit_x5
            if (crit_pct := local_stats.get("crit_pct", 0.0)) != 0.0:
                score += ctx.base_crit * (crit_pct / 100.0) * ctx.w_inc_crit_x5
        elif ctx.is_armour:
            d_ar = local_stats.get("ar_flat", 0.0) * ctx.q_mult + ctx.base_armour_q * (
                local_stats.get("ar_pct", 0.0) / 100.0
            )
            d_ev = local_stats.get("ev_flat", 0.0) * ctx.q_mult + ctx.base_evasion_q * (
                local_stats.get("ev_pct", 0.0) / 100.0
            )
            d_es = local_stats.get("es_flat", 0.0) * ctx.q_mult + ctx.base_es_q * (
                local_stats.get("es_pct", 0.0) / 100.0
            )
            score += d_ar * ctx.w_flat_ar
            score += d_ev * ctx.w_flat_ev
            score += d_es * ctx.w_flat_es
    return score


def _score_local_and_global_stats(
    local_stats: Mapping[str, float],
    global_stats: Mapping[str, float],
    weights: Mapping[str, float],
    base_def: im.BaseItemDef | None = None,
    quality: int = 20,
) -> float:
    return _score_with_ctx(local_stats, global_stats, weights, _build_scorer_ctx(weights, base_def, quality))


def _dedupe_affix_candidates(
    affixes: Sequence[dict[str, Any]],
    scores: Mapping[str, float],
    max_t1: int,
    max_per_fam: int = 2,
    *,
    allow_t1: bool = False,
) -> list[tuple[float, dict[str, Any]]]:
    """Keep the strongest non-dominated candidate(s) per ``(family, is_t1)`` bucket."""
    best_by_bucket: dict[tuple[tuple[str, ...], bool], list[tuple[float, dict[str, Any]]]] = {}
    for a in affixes:
        sc = float(scores.get(a["mod_name"], 0.0))
        if sc <= 0.0:
            continue
        is_t1 = int(a["affix_tier"]) == 1
        if is_t1 and max_t1 <= 0 and not allow_t1:
            continue
        key = (tuple(a["family"]), is_t1)
        bucket = best_by_bucket.setdefault(key, [])
        bucket.append((sc, a))
    out: list[tuple[float, dict[str, Any]]] = []
    for bucket in best_by_bucket.values():
        bucket.sort(key=lambda x: x[0], reverse=True)
        out.extend(bucket[:max_per_fam])
    out.sort(key=lambda x: x[0], reverse=True)
    return out


def _score_affix_combo(
    chosen: Sequence[dict[str, Any]],
    base_def: im.BaseItemDef,
    quality: int,
    eff_w: Mapping[str, float],
    sctx: _ScorerCtx,
    *,
    is_weapon: bool,
    is_armour: bool,
) -> float:
    """Score a combined affix set nonlinearly for local weapon DPS and local armour defences."""
    sum_local: dict[str, float] = {}
    sum_global: dict[str, float] = {}
    for aff in chosen:
        loc_map = aff.get("local_stats")
        if loc_map:
            for k, v in loc_map.items():
                sum_local[k] = sum_local.get(k, 0.0) + float(v)
        glob_map = aff.get("parsed_stats")
        if glob_map:
            for k, v in glob_map.items():
                sum_global[k] = sum_global.get(k, 0.0) + float(v)

    score = _score_with_ctx({}, sum_global, eff_w, sctx)

    q_frac = max(0, int(quality)) / 100.0
    q_mult = 1.0 + q_frac
    w_pdps_eff = sctx.w_dps + sctx.w_pdps
    w_edps_eff = sctx.w_dps + sctx.w_edps
    skip_phys = is_weapon and w_pdps_eff != 0.0
    skip_ele = is_weapon and w_edps_eff != 0.0
    skip_aps_crit = is_weapon and (w_pdps_eff != 0.0 or w_edps_eff != 0.0)

    if sum_local:
        for k, v in sum_local.items():
            if skip_phys and k in _LOCAL_WEAPON_PHYS_KEYS:
                continue
            if skip_ele and k in _LOCAL_WEAPON_ELE_KEYS:
                continue
            if skip_aps_crit and k in _LOCAL_WEAPON_APS_CRIT_KEYS:
                continue
            lk = k if k.startswith("local_") else f"local_{k}"
            w_direct = eff_w.get(lk)
            if w_direct:
                score += float(v) * float(w_direct)

    if is_weapon:
        base_phys_avg = 0.5 * (float(base_def.phys_min) + float(base_def.phys_max))
        base_ele_avg = 0.5 * (
            float(base_def.fire_min)
            + float(base_def.fire_max)
            + float(base_def.cold_min)
            + float(base_def.cold_max)
            + float(base_def.lightning_min)
            + float(base_def.lightning_max)
            + float(base_def.chaos_min)
            + float(base_def.chaos_max)
        )
        flat_phys_avg = 0.5 * (
            sum_local.get("phys_min", 0.0)
            + sum_local.get("phys_max", 0.0)
            + sum_local.get("flat_phys_min", 0.0)
            + sum_local.get("flat_phys_max", 0.0)
        )
        flat_ele_avg = 0.5 * (
            sum_local.get("fire_min", 0.0)
            + sum_local.get("fire_max", 0.0)
            + sum_local.get("cold_min", 0.0)
            + sum_local.get("cold_max", 0.0)
            + sum_local.get("light_min", 0.0)
            + sum_local.get("light_max", 0.0)
            + sum_local.get("chaos_min", 0.0)
            + sum_local.get("chaos_max", 0.0)
            + sum_local.get("flat_ele_min", 0.0)
            + sum_local.get("flat_ele_max", 0.0)
        )
        inc_phys = sum_local.get("phys_pct", 0.0) + sum_local.get("inc_phys", 0.0)
        inc_as = sum_local.get("aps_pct", 0.0) + sum_local.get("inc_as", 0.0)
        flat_crit = sum_local.get("crit_flat", 0.0) + sum_local.get("flat_crit", 0.0)
        crit_pct = sum_local.get("crit_pct", 0.0)
        base_aps = max(0.1, float(base_def.base_aps))
        base_crit = float(base_def.base_crit)
        base_eff_crit = base_crit / 100.0
        new_eff_crit = max(0.0, (base_crit + flat_crit) * (1.0 + crit_pct / 100.0)) / 100.0
        aps_crit_base = base_aps * (1.0 + base_eff_crit * sctx.crit_mult_eff)
        aps_crit_new = base_aps * (1.0 + inc_as / 100.0) * (1.0 + new_eff_crit * sctx.crit_mult_eff)
        base_phys_q = base_phys_avg * q_mult
        new_phys_q = (base_phys_avg + flat_phys_avg) * (1.0 + inc_phys / 100.0) * q_mult
        delta_pdps = new_phys_q * aps_crit_new - base_phys_q * aps_crit_base
        delta_edps = (base_ele_avg + flat_ele_avg) * aps_crit_new - base_ele_avg * aps_crit_base
        score += delta_pdps * w_pdps_eff + delta_edps * w_edps_eff
        if w_pdps_eff == 0.0 and w_edps_eff == 0.0 and sctx.w_inc_crit_x5 != 0.0:
            if flat_crit != 0.0:
                score += flat_crit * sctx.w_inc_crit_x5
            if crit_pct != 0.0:
                score += base_crit * (crit_pct / 100.0) * sctx.w_inc_crit_x5
    elif is_armour:
        hyb_ar_ev = sum_local.get("inc_ar_ev", 0.0)
        hyb_ar_es = sum_local.get("inc_ar_es", 0.0)
        hyb_ev_es = sum_local.get("inc_ev_es", 0.0)
        hyb_all = sum_local.get("inc_ar_ev_es", 0.0)
        inc_ar = sum_local.get("ar_pct", 0.0) + sum_local.get("inc_ar", 0.0) + hyb_ar_ev + hyb_ar_es + hyb_all
        inc_ev = sum_local.get("ev_pct", 0.0) + sum_local.get("inc_ev", 0.0) + hyb_ar_ev + hyb_ev_es + hyb_all
        inc_es = sum_local.get("es_pct", 0.0) + sum_local.get("inc_es", 0.0) + hyb_ar_es + hyb_ev_es + hyb_all
        flat_ar = sum_local.get("ar_flat", 0.0) + sum_local.get("flat_ar", 0.0)
        flat_ev = sum_local.get("ev_flat", 0.0) + sum_local.get("flat_ev", 0.0)
        flat_es = sum_local.get("es_flat", 0.0) + sum_local.get("flat_es", 0.0)
        base_ar = float(base_def.base_armour)
        base_ev = float(base_def.base_evasion)
        base_es = float(base_def.base_es)
        d_ar = (base_ar + flat_ar) * (1.0 + inc_ar / 100.0) * q_mult - base_ar * q_mult
        d_ev = (base_ev + flat_ev) * (1.0 + inc_ev / 100.0) * q_mult - base_ev * q_mult
        d_es = (base_es + flat_es) * (1.0 + inc_es / 100.0) * q_mult - base_es * q_mult
        score += d_ar * sctx.w_flat_ar + d_ev * sctx.w_flat_ev + d_es * sctx.w_flat_es
    return score


def _score_finalized_item(
    item: im.LiteralItem,
    base_def: im.BaseItemDef,
    eff_w: Mapping[str, float],
    is_weapon: bool | None = None,
    is_armour: bool | None = None,
    *,
    crit_mult_eff: float | None = None,
) -> float:
    """Score a finalized ``LiteralItem`` from its final ``computed_local`` totals minus base totals at ``item.quality``."""
    if is_weapon is None:
        is_weapon = base_def.item_class in im.WEAPON_CLASSES
    if is_armour is None:
        is_armour = base_def.item_class in im.ARMOUR_CLASSES or base_def.item_class == "Bucklers"
    sctx = _build_scorer_ctx(eff_w, base_def, item.quality, crit_mult_eff=crit_mult_eff)
    score = _score_with_ctx({}, item.computed_global, eff_w, sctx)
    comp_loc = item.computed_local
    if not comp_loc:
        return score

    q_mult = 1.0 + max(0, int(item.quality)) / 100.0
    if is_weapon:
        base_phys_avg = 0.5 * (float(base_def.phys_min) + float(base_def.phys_max))
        base_ele_avg = 0.5 * (
            float(base_def.fire_min)
            + float(base_def.fire_max)
            + float(base_def.cold_min)
            + float(base_def.cold_max)
            + float(base_def.lightning_min)
            + float(base_def.lightning_max)
            + float(base_def.chaos_min)
            + float(base_def.chaos_max)
        )
        base_aps = max(0.0, float(base_def.base_aps))
        base_crit = float(base_def.base_crit)
        base_pdps = base_phys_avg * q_mult * base_aps
        base_edps = base_ele_avg * base_aps
        fin_pdps = float(comp_loc.get("pdps", 0.0))
        fin_edps = float(comp_loc.get("edps", 0.0)) + float(comp_loc.get("cdps", 0.0))
        fin_crit = max(0.0, float(comp_loc.get("crit_chance", base_crit)))
        delta_pdps = fin_pdps * (1.0 + (fin_crit / 100.0) * sctx.crit_mult_eff) - base_pdps * (
            1.0 + (base_crit / 100.0) * sctx.crit_mult_eff
        )
        delta_edps = fin_edps * (1.0 + (fin_crit / 100.0) * sctx.crit_mult_eff) - base_edps * (
            1.0 + (base_crit / 100.0) * sctx.crit_mult_eff
        )
        w_pdps_eff = sctx.w_dps + sctx.w_pdps
        w_edps_eff = sctx.w_dps + sctx.w_edps
        score += delta_pdps * w_pdps_eff + delta_edps * w_edps_eff
        if w_pdps_eff == 0.0 and w_edps_eff == 0.0 and sctx.w_inc_crit_x5 != 0.0:
            score += (fin_crit - base_crit) * sctx.w_inc_crit_x5
    elif is_armour:
        d_ar = float(comp_loc.get("armour", 0.0)) - float(base_def.base_armour) * q_mult
        d_ev = float(comp_loc.get("evasion", 0.0)) - float(base_def.base_evasion) * q_mult
        d_es = float(comp_loc.get("es", 0.0)) - float(base_def.base_es) * q_mult
        score += d_ar * sctx.w_flat_ar + d_ev * sctx.w_flat_ev + d_es * sctx.w_flat_es
    return score


_STAT_BUCKET_CHAMPION_KEYS: tuple[str, ...] = (
    "fire_res",
    "cold_res",
    "light_res",
    "chaos_res",
    "all_ele_res",
    "str",
    "dex",
    "int",
    "all_attr",
    "inc_ms",
    "item_rarity",
    "max_life",
    "max_es",
    "ar_flat",
    "ev_flat",
    "es_flat",
    "phys_pct",
    "phys_min",
    "fire_min",
    "cold_min",
    "light_min",
    "aps_pct",
    "crit_chance_inc",
    "crit_mult_flat",
    "inc_ele_attack_dmg",
    "inc_attack_dmg_surrounded",
    "inc_atk_while_surrounded",
    "inc_as_while_surrounded",
    "melee_gem_lv",
    "attack_gem_lv",
    "spell_gem_lv",
    "projectile_gem_lv",
    "all_gem_lv",
    "all_skill_lv",
    "spirit",
    "spirit_pct",
    "spirit_res_eff",
    "mana_flat",
    "flat_mana",
    "inc_mana",
    "mana_regen_pct",
    "mana_cost_eff",
    "mana_cost_efficiency",
    "cost_efficiency",
    "attack_cost_efficiency",
    "life_cost_eff",
    "life_cost_efficiency",
    "phys_mana_leech",
    "inc_mana_leeched",
    "mana_on_kill_pct",
    "mana_on_kill",
    "mana_on_hit",
    "mana_cost_to_life_pct",
    "flask_mana_rec_inc",
    "flask_charges_gained_inc",
    "mana_flask_charges_per_s",
    "extra_phys",
    "extra_phys_all",
    "extra_fire",
    "extra_fire_all",
    "extra_cold",
    "extra_cold_all",
    "extra_light",
    "extra_light_all",
    "extra_chaos",
    "extra_chaos_all",
    "inc_attack_dmg_vs_rare_unique",
    "ele_pen_all",
    "pen_ele",
    "fire_pen",
    "pen_fire",
    "cold_pen",
    "pen_cold",
    "light_pen",
    "pen_light",
    "strike_gem_lv",
    "inc_skill_speed_per_corrupted",
    "inc_spirit_per_corrupted",
    "chaos_res_per_corrupted",
    "extra_random_ele_per_rune",
    "spirit_per_idol",
    "cursed_enemies_inc_dmg_taken",
)


def _augment_pool_with_bucket_champions(
    scored_side: Sequence[tuple[float, dict[str, Any]]],
    base_limit: int = 24,
) -> list[tuple[float, dict[str, Any]]]:
    """Keep top ``base_limit`` affixes plus the best-scoring champion per key stat bucket."""
    pool = list(scored_side[:base_limit])
    seen_names = {a["mod_name"] for _sc, a in pool}
    champs: dict[str, tuple[float, dict[str, Any]]] = {}
    for sc, aff in scored_side[base_limit:]:
        ps = aff.get("parsed_stats") or {}
        ls = aff.get("local_stats") or {}
        for bk in _STAT_BUCKET_CHAMPION_KEYS:
            val_b = float(ps.get(bk, 0.0) or 0.0) + float(ls.get(bk, 0.0) or 0.0)
            if val_b <= 0.0:
                continue
            prev = champs.get(bk)
            if prev is None or sc > prev[0]:
                champs[bk] = (sc, aff)
    for sc, aff in champs.values():
        nm = aff["mod_name"]
        if nm not in seen_names:
            seen_names.add(nm)
            pool.append((sc, aff))
    return pool


_BLOOD_TIER_CODES: dict[str, int] = {
    "early": _bb.TIER_EARLY,
    "mid": _bb.TIER_MID,
    "late": _bb.TIER_LATE,
    "chase": _bb.TIER_CHASE,
}
_BLOOD_BUCKET_CODES: dict[str, int] = {
    "standard": _bb.BUCKET_STANDARD,
    "core": _bb.BUCKET_CORE,
    "premium": _bb.BUCKET_PREMIUM,
}


def _pack_blood_base_cfg(
    slot: str,
    base_def: im.BaseItemDef,
    quality: int,
    eff_w: Mapping[str, float],
    sctx: _ScorerCtx,
    *,
    tier_code: int = _bb.TIER_LATE,
    is_weapon: bool,
    is_armour: bool,
    max_t1: int = -1,
    max_t2: int = -1,
    max_attr_pts: int = -1,
    pres_overhead: float = 0.35,
    target_cap: float = 0.0,
) -> _bb.GearBaseCfgC:
    base_phys_avg = 0.5 * (float(base_def.phys_min) + float(base_def.phys_max))
    base_ele_avg = 0.5 * (
        float(base_def.fire_min)
        + float(base_def.fire_max)
        + float(base_def.cold_min)
        + float(base_def.cold_max)
        + float(base_def.lightning_min)
        + float(base_def.lightning_max)
        + float(base_def.chaos_min)
        + float(base_def.chaos_max)
    )
    return _bb.GearBaseCfgC(
        tier_code=tier_code,
        is_weapon=1 if is_weapon else 0,
        is_armour=1 if is_armour else 0,
        is_amulet=1 if (base_def.item_class == "Amulets" or str(slot).startswith("Amulet")) else 0,
        is_boots=1 if (base_def.item_class == "Boots" or str(slot).startswith("Boot")) else 0,
        max_t1=max_t1,
        max_t2=max_t2,
        max_attr_pts=max_attr_pts,
        quality=int(quality),
        has_corr=0,
        base_phys_avg=base_phys_avg,
        base_ele_avg=base_ele_avg,
        base_aps=max(0.1, float(base_def.base_aps)),
        base_crit=float(base_def.base_crit),
        crit_mult_eff=float(sctx.crit_mult_eff),
        w_pdps_eff=float(sctx.w_dps + sctx.w_pdps),
        w_edps_eff=float(sctx.w_dps + sctx.w_edps),
        w_inc_crit_x5=float(sctx.w_inc_crit_x5),
        base_ar=float(base_def.base_armour),
        base_ev=float(base_def.base_evasion),
        base_es=float(base_def.base_es),
        w_flat_ar=float(sctx.w_flat_ar),
        w_flat_ev=float(sctx.w_flat_ev),
        w_flat_es=float(sctx.w_flat_es),
        pres_overhead=float(pres_overhead),
        corr_mult=1.0,
        corr_add=0.0,
        target_cap=float(target_cap),
    )


@functools.lru_cache(maxsize=8192)
def _classify_affix_for_blood_cached(
    table_name: str,
    mod_name: str,
    text: str,
    is_weapon: bool,
    is_amulet: bool,
    is_boots: bool,
) -> tuple[str, bool, int]:
    bucket_str, is_local_dps = econ._classify_rare_affix(text, table_name, mod_name, is_weapon)
    flags = 0
    if is_amulet:
        if econ._SKILL_LEVEL_RE.search(text):
            flags |= _bb.FLAG_AMU_SKILLS
        if (
            econ._SPIRIT_RE.search(text)
            or econ._CRIT_CHANCE_RE.search(text)
            or econ._CRIT_BONUS_RE.search(text)
            or econ._regex_sum(econ._RARITY_RE, text) >= 18.0
        ):
            flags |= _bb.FLAG_AMU_PARTNER
    if is_boots:
        if econ._regex_sum(econ._MS_RE, text) >= 25.0:
            flags |= _bb.FLAG_BOOTS_MS
        if econ._LIFE_ES_RE.search(text):
            flags |= _bb.FLAG_BOOTS_LIFE_ES
        if econ._regex_sum(econ._RARITY_RE, text) >= 18.0:
            flags |= _bb.FLAG_BOOTS_RARITY
    return (bucket_str, is_local_dps, flags)


def _pack_blood_affix_entry(
    *,
    gen: str,
    affix_tier: int,
    bucket_code: int,
    is_local_dps: bool,
    is_desecrated: bool,
    is_essence: bool,
    is_high_ess: bool,
    flags: int,
    attr_pts: int,
    fam_lo: int,
    fam_hi: int,
    loc_map: Mapping[str, float] | None,
    glob_map: Mapping[str, float] | None,
    eff_w: Mapping[str, float],
    sctx: _ScorerCtx,
    is_weapon: bool,
    is_armour: bool,
    pts: float = 0.0,
    des_cost: float = 0.0,
    ess_cost: float = 0.0,
) -> _bb.GearAffixEntryC:
    global_score = _score_with_ctx({}, glob_map, eff_w, sctx) if glob_map else 0.0
    w_pdps_eff = sctx.w_dps + sctx.w_pdps
    w_edps_eff = sctx.w_dps + sctx.w_edps
    skip_phys = is_weapon and w_pdps_eff != 0.0
    skip_ele = is_weapon and w_edps_eff != 0.0
    skip_aps_crit = is_weapon and (w_pdps_eff != 0.0 or w_edps_eff != 0.0)
    extra_local_score = 0.0
    flat_phys_avg = 0.0
    flat_ele_avg = 0.0
    inc_phys = 0.0
    inc_as = 0.0
    flat_crit = 0.0
    crit_pct = 0.0
    flat_ar = 0.0
    flat_ev = 0.0
    flat_es = 0.0
    inc_ar = 0.0
    inc_ev = 0.0
    inc_es = 0.0
    if loc_map:
        for k, v in loc_map.items():
            if skip_phys and k in _LOCAL_WEAPON_PHYS_KEYS:
                continue
            if skip_ele and k in _LOCAL_WEAPON_ELE_KEYS:
                continue
            if skip_aps_crit and k in _LOCAL_WEAPON_APS_CRIT_KEYS:
                continue
            lk = k if k.startswith("local_") else f"local_{k}"
            w_direct = eff_w.get(lk)
            if w_direct:
                extra_local_score += float(v) * float(w_direct)
        if is_weapon:
            flat_phys_avg = 0.5 * (
                float(loc_map.get("phys_min", 0.0))
                + float(loc_map.get("phys_max", 0.0))
                + float(loc_map.get("flat_phys_min", 0.0))
                + float(loc_map.get("flat_phys_max", 0.0))
            )
            flat_ele_avg = 0.5 * (
                float(loc_map.get("fire_min", 0.0))
                + float(loc_map.get("fire_max", 0.0))
                + float(loc_map.get("cold_min", 0.0))
                + float(loc_map.get("cold_max", 0.0))
                + float(loc_map.get("light_min", 0.0))
                + float(loc_map.get("light_max", 0.0))
                + float(loc_map.get("chaos_min", 0.0))
                + float(loc_map.get("chaos_max", 0.0))
                + float(loc_map.get("flat_ele_min", 0.0))
                + float(loc_map.get("flat_ele_max", 0.0))
            )
            inc_phys = float(loc_map.get("phys_pct", 0.0)) + float(loc_map.get("inc_phys", 0.0))
            inc_as = float(loc_map.get("aps_pct", 0.0)) + float(loc_map.get("inc_as", 0.0))
            flat_crit = float(loc_map.get("crit_flat", 0.0)) + float(loc_map.get("flat_crit", 0.0))
            crit_pct = float(loc_map.get("crit_pct", 0.0))
        elif is_armour:
            hyb_ar_ev = float(loc_map.get("inc_ar_ev", 0.0))
            hyb_ar_es = float(loc_map.get("inc_ar_es", 0.0))
            hyb_ev_es = float(loc_map.get("inc_ev_es", 0.0))
            hyb_all = float(loc_map.get("inc_ar_ev_es", 0.0))
            inc_ar = (
                float(loc_map.get("ar_pct", 0.0)) + float(loc_map.get("inc_ar", 0.0)) + hyb_ar_ev + hyb_ar_es + hyb_all
            )
            inc_ev = (
                float(loc_map.get("ev_pct", 0.0)) + float(loc_map.get("inc_ev", 0.0)) + hyb_ar_ev + hyb_ev_es + hyb_all
            )
            inc_es = (
                float(loc_map.get("es_pct", 0.0)) + float(loc_map.get("inc_es", 0.0)) + hyb_ar_es + hyb_ev_es + hyb_all
            )
            flat_ar = float(loc_map.get("ar_flat", 0.0)) + float(loc_map.get("flat_ar", 0.0))
            flat_ev = float(loc_map.get("ev_flat", 0.0)) + float(loc_map.get("flat_ev", 0.0))
            flat_es = float(loc_map.get("es_flat", 0.0)) + float(loc_map.get("flat_es", 0.0))
    return _bb.GearAffixEntryC(
        gen=_bb.GEN_PREFIX if gen == "P" else _bb.GEN_SUFFIX,
        affix_tier=int(affix_tier),
        bucket=bucket_code,
        is_local_dps=1 if is_local_dps else 0,
        is_desecrated=1 if is_desecrated else 0,
        is_essence=1 if is_essence else 0,
        is_high_ess=1 if is_high_ess else 0,
        flags=flags,
        attr_pts=int(attr_pts),
        _pad=0,
        fam_mask_lo=fam_lo,
        fam_mask_hi=fam_hi,
        global_score=global_score,
        pts=pts,
        des_cost=des_cost,
        ess_cost=ess_cost,
        flat_phys_avg=flat_phys_avg,
        flat_ele_avg=flat_ele_avg,
        inc_phys=inc_phys,
        inc_as=inc_as,
        flat_crit=flat_crit,
        crit_pct=crit_pct,
        flat_ar=flat_ar,
        flat_ev=flat_ev,
        flat_es=flat_es,
        inc_ar=inc_ar,
        inc_ev=inc_ev,
        inc_es=inc_es,
        extra_local_score=extra_local_score,
    )


def _select_optimal_affixes(
    scored_prefixes: Sequence[tuple[float, dict[str, Any]]],
    scored_suffixes: Sequence[tuple[float, dict[str, Any]]],
    *,
    max_p: int,
    max_s: int,
    max_mods: int,
    max_t1: int,
    max_t2: int | None,
    max_attr_cost: int | None,
    beam_width: int = 64,
    base_def: im.BaseItemDef | None = None,
    quality: int = 20,
    eff_w: Mapping[str, float] | None = None,
    is_weapon: bool = False,
    is_armour: bool = False,
    slot: str = "",
) -> list[dict[str, Any]]:
    """Beam-exact selection of disjoint-family P/S affixes respecting all tier & budget caps."""
    # Interleave top candidates across P and S, augmented with per-stat-bucket champions so
    # resistance/attribute/MS/IIR/flat-vs-pct synergy affixes are never truncated before beam search.
    pool_p = _augment_pool_with_bucket_champions(scored_prefixes, base_limit=24)
    pool_s = _augment_pool_with_bucket_champions(scored_suffixes, base_limit=24)
    cands = sorted(pool_p + pool_s, key=lambda x: x[0], reverse=True)

    use_nonlinear = base_def is not None and bool(eff_w) and (is_weapon or is_armour)
    sctx = _build_scorer_ctx(eff_w, base_def, quality) if use_nonlinear and eff_w is not None else None

    # Pre-pack Blood batch scorer once if <= 128 canonical families.
    blood_cfg: _bb.GearBaseCfgC | None = None
    blood_pool: Any = None
    if use_nonlinear and base_def is not None and eff_w is not None and sctx is not None:
        fam_bits: set[str] = set()
        for _sc, aff in cands:
            fam_bits.update(aff["family"])
        if len(fam_bits) <= 128:
            blood_cfg = _pack_blood_base_cfg(
                slot,
                base_def,
                quality,
                eff_w,
                sctx,
                is_weapon=is_weapon,
                is_armour=is_armour,
            )
            blood_pool = (_bb.GearAffixEntryC * len(cands))(
                *[
                    _pack_blood_affix_entry(
                        gen=aff["generation"],
                        affix_tier=int(aff["affix_tier"]),
                        bucket_code=_bb.BUCKET_STANDARD,
                        is_local_dps=False,
                        is_desecrated=False,
                        is_essence=False,
                        is_high_ess=False,
                        flags=0,
                        attr_pts=int(aff["attr_cost"]),
                        fam_lo=0,
                        fam_hi=0,
                        loc_map=aff.get("local_stats"),
                        glob_map=aff.get("parsed_stats"),
                        eff_w=eff_w,
                        sctx=sctx,
                        is_weapon=is_weapon,
                        is_armour=is_armour,
                    )
                    for _sc, aff in cands
                ]
            )

    # State tuple: (score, n_p, n_s, n_t1, n_t2, attr_used, used_fams, chosen_tuple, chosen_idx_tuple)
    beam: list[tuple[float, int, int, int, int, int, frozenset[str], tuple[dict[str, Any], ...], tuple[int, ...]]] = [
        (0.0, 0, 0, 0, 0, 0, frozenset(), (), ())
    ]
    best = beam[0]

    for cand_idx, (sc, aff) in enumerate(cands):
        gen = aff["generation"]
        atier = int(aff["affix_tier"])
        is_t1 = 1 if atier == 1 else 0
        is_t2 = 1 if atier == 2 else 0
        acost = int(aff["attr_cost"])
        fams = frozenset(aff["family"])
        nxt_beam = list(beam)
        pending: list[
            tuple[float, int, int, int, int, int, frozenset[str], tuple[dict[str, Any], ...], tuple[int, ...]]
        ] = []
        for b_sc, np_, ns_, nt1, nt2, aused, ufams, chosen, chosen_idxs in beam:
            if np_ + ns_ >= max_mods:
                continue
            if gen == "P" and np_ >= max_p:
                continue
            if gen == "S" and ns_ >= max_s:
                continue
            if nt1 + is_t1 > max_t1:
                continue
            if max_t2 is not None and nt2 + is_t2 > max_t2:
                continue
            if max_attr_cost is not None and aused + acost > max_attr_cost:
                continue
            if ufams & fams:
                continue
            new_chosen = chosen + (aff,)
            new_idxs = chosen_idxs + (cand_idx,)
            pending.append(
                (
                    b_sc + sc,
                    np_ + (1 if gen == "P" else 0),
                    ns_ + (1 if gen == "S" else 0),
                    nt1 + is_t1,
                    nt2 + is_t2,
                    aused + acost,
                    ufams | fams,
                    new_chosen,
                    new_idxs,
                )
            )
        if not pending:
            continue
        if use_nonlinear and base_def is not None and eff_w is not None and sctx is not None:
            batched_scores: list[float] | None = None
            if blood_cfg is not None and blood_pool is not None and len(pending) >= 16:
                combo_off: list[int] = [0]
                combo_idx: list[int] = []
                for p in pending:
                    idxs = p[8]
                    combo_idx.extend(idxs)
                    combo_off.append(len(combo_idx))
                batched_scores = _bb.gear_score_affix_combo_batch_blood(
                    blood_cfg,
                    blood_pool,
                    combo_off,
                    combo_idx,
                    len(pending),
                )
            if batched_scores is not None:
                for p, new_sc in zip(pending, batched_scores, strict=True):
                    ns = (new_sc, p[1], p[2], p[3], p[4], p[5], p[6], p[7], p[8])
                    nxt_beam.append(ns)
                    if ns[0] > best[0]:
                        best = ns
            else:
                for p in pending:
                    new_sc = _score_affix_combo(
                        p[7],
                        base_def,
                        quality,
                        eff_w,
                        sctx,
                        is_weapon=is_weapon,
                        is_armour=is_armour,
                    )
                    ns = (new_sc, p[1], p[2], p[3], p[4], p[5], p[6], p[7], p[8])
                    nxt_beam.append(ns)
                    if ns[0] > best[0]:
                        best = ns
        else:
            for ns in pending:
                nxt_beam.append(ns)
                if ns[0] > best[0]:
                    best = ns
        # Prune duplicates on (used_fams, np_, ns_, nt1, nt2, aused) keeping max score, then top beam_width.
        dedup: dict[
            tuple[frozenset[str], int, int, int, int, int],
            tuple[float, int, int, int, int, int, frozenset[str], tuple[dict[str, Any], ...], tuple[int, ...]],
        ] = {}
        for st in nxt_beam:
            dkey = (st[6], st[1], st[2], st[3], st[4], st[5])
            prev = dedup.get(dkey)
            if prev is None or st[0] > prev[0]:
                dedup[dkey] = st
        beam = sorted(dedup.values(), key=lambda x: x[0], reverse=True)[:beam_width]

    return list(best[7])


def synthesize_optimal_rare(
    slot: str,
    base_def: im.BaseItemDef,
    stage: StageSpec,
    stat_weights: Mapping[str, float],
    *,
    constraint_shadows: Mapping[str, float] = {},
    augments: Sequence[str] = (),
    quality: int = 20,
    anoint_node: str | None = None,
    anoint_name: str | None = None,
    max_attr_suffix_points: int | None = None,
    focus_mode: str = "balanced",
) -> im.LiteralItem:
    """Synthesize an optimal, 100% ``roll_policy``-legal rare ``LiteralItem`` for ``base_def``."""
    tier = str(stage.tier)
    is_weapon = _is_weapon_slot(slot, base_def)
    max_p = 2 if base_def.item_class == "Jewels" else 3
    max_s = 2 if base_def.item_class == "Jewels" else 3
    max_mods = rp.RARE_WEAPON_MAX_MODS[tier] if is_weapon else rp.RARE_MAX_MODS[tier]
    max_t1 = 6 if tier == "campaign" else rp.RARE_MAX_T1[tier]
    max_t2 = None if tier == "campaign" else rp.RARE_MAX_T2[tier]

    stage_attr_bud = rp.stage_generic_rare_attr_budget(int(stage.stage_num), tier)
    eff_attr_cap: int | None
    if stage_attr_bud is not None:
        eff_attr_cap = (
            max(0, int(stage_attr_bud))
            if max_attr_suffix_points is None
            else max(0, min(int(stage_attr_bud), int(max_attr_suffix_points)))
        )
    else:
        eff_attr_cap = None if max_attr_suffix_points is None else max(0, int(max_attr_suffix_points))

    eff_w = _effective_weights(stat_weights, constraint_shadows, focus_mode)
    if str(slot).rstrip("123") == "Boots" and (
        stage.min_boots_ms > 0.0
        or float(constraint_shadows.get("move_speed", 0.0)) > 0.0
        or float(constraint_shadows.get("inc_ms", 0.0)) > 0.0
    ):
        # Always protect Boots Movement Speed natively regardless of `focus_mode` (including `focus_mode="ehp"`),
        # honoring both `move_speed` and `inc_ms` shadows and preventing defensive prefixes from crowding it out.
        def_peak = max(
            (
                float(eff_w.get(k, 0.0))
                for k in (
                    "armour",
                    "evasion",
                    "es",
                    "flat_life",
                    "flat_es",
                    "flat_ar",
                    "flat_ev",
                    "global_flat_ar",
                    "global_flat_ev",
                    "global_flat_es",
                    "life_flat",
                    "es_flat",
                    "armour_flat",
                    "evasion_flat",
                    "inc_armour",
                    "inc_evasion",
                    "inc_es",
                )
            ),
            default=0.0,
        )
        ms_floor = max(
            float(eff_w.get("inc_ms", 0.0)),
            float(constraint_shadows.get("move_speed", 0.0)),
            float(constraint_shadows.get("inc_ms", 0.0)),
            1.0,
        )
        if stage.min_boots_ms > 0.0 and def_peak > 0.0:
            base_def_sum = float(base_def.base_armour + base_def.base_evasion + base_def.base_es)
            ms_floor = max(ms_floor, def_peak * max(2.5, base_def_sum / 15.0))
        eff_w["inc_ms"] = ms_floor
    prefs, suffs = _all_legal_affixes_for_base_ro(
        slot,
        base_def,
        stage,
        max_attr_suffix_points=(0 if is_weapon else eff_attr_cap),
    )

    sctx = _build_scorer_ctx(eff_w, base_def, quality)
    p_scores = {a["mod_name"]: _score_with_ctx(a["local_stats"], a["parsed_stats"], eff_w, sctx) for a in prefs}
    s_scores = {a["mod_name"]: _score_with_ctx(a["local_stats"], a["parsed_stats"], eff_w, sctx) for a in suffs}

    is_jewel = base_def.item_class == "Jewels"
    cand_p = _dedupe_affix_candidates(prefs, p_scores, max_t1=max_t1, allow_t1=is_jewel)
    cand_s = _dedupe_affix_candidates(suffs, s_scores, max_t1=max_t1, allow_t1=is_jewel)

    is_armour = base_def.item_class in im.ARMOUR_CLASSES or base_def.item_class == "Bucklers"
    chosen = _select_optimal_affixes(
        cand_p,
        cand_s,
        max_p=max_p,
        max_s=max_s,
        max_mods=max_mods,
        max_t1=max_mods if is_jewel else max_t1,
        max_t2=max_t2,
        max_attr_cost=eff_attr_cap,
        base_def=base_def,
        quality=quality,
        eff_w=eff_w,
        is_weapon=is_weapon,
        is_armour=is_armour,
        slot=str(slot),
    )

    affixes = [im.make_affix(a["table_name"], a["mod_name"], a["values"]) for a in chosen]
    eff_ilvl = (
        max(int(base_def.req_lv), int(stage.ilvl_cap))
        if not stage.is_campaign
        else min(int(stage.ilvl_cap), max([int(base_def.req_lv)] + [a.level for a in affixes]))
    )
    eff_ilvl = min(int(stage.ilvl_cap), eff_ilvl)
    item = im.LiteralItem(
        slot=str(slot),
        rarity="Rare",
        name=f"Synthesized {base_def.base_name}",
        base_name=base_def.base_name,
        ilvl=eff_ilvl,
        quality=int(quality),
        affixes=affixes,
        augments=list(augments),
        anoint_node=(anoint_node if str(slot) == "Amulet1" else None),
        anoint_name=(anoint_name if str(slot) == "Amulet1" else None),
    )
    finalized = cat.finalize_unified_item(item, base_def=base_def)
    finalized.ilvl = min(int(stage.ilvl_cap), max(int(finalized.ilvl), eff_ilvl))

    ranges_and_vals = [(a["mod_name"], a["ranges"], a["values"]) for a in chosen]
    errors = rp.validate_rare_item_policy(
        tier,
        slot=str(slot),
        item_name=finalized.name,
        explicit_lines=finalized.all_explicit_lines(),
        affix_tiers=[a.affix_tier for a in finalized.affixes],
        affix_ranges_and_values=ranges_and_vals,
        fail_closed_missing_ranges=True,
        stage_num=int(stage.stage_num),
        allow_generic_attrs=(not is_weapon and (eff_attr_cap is None or eff_attr_cap > 0)),
    )
    if errors:
        raise ValueError(f"Synthesized rare failed roll_policy ({slot}, {base_def.base_name}): {errors}")
    return finalized


# ===========================================================================
# 4. Universal PoE2 1.0+ Augment Loader & Global Optimizer
# ===========================================================================


_RE_AUG_ATK_VS_RARE_UNIQUE = re.compile(r"^(\d+(?:\.\d+)?)% increased Attack Damage against Rare or Unique Enemies$")
_RE_AUG_ELE_PEN_ALL = re.compile(
    r"^(?:Attacks|Hits) with this Weapon Penetrate (\d+(?:\.\d+)?)% Elemental Resistances$"
)
_RE_AUG_STRIKE_GEM_LV = re.compile(r"^\+(\d+(?:\.\d+)?) to Level of all Strike Skill Gems$")
_RE_AUG_SKILL_SPEED_PER_CORR = re.compile(r"^(\d+(?:\.\d+)?)% increased Skill Speed for each Corrupted Item Equipped$")
_RE_AUG_SPIRIT_PER_CORR = re.compile(r"^(\d+(?:\.\d+)?)% increased Spirit for each Corrupted Item Equipped$")
_RE_AUG_CHAOS_RES_PER_CORR = re.compile(r"^\+(\d+(?:\.\d+)?)% to Chaos Resistance for each Corrupted Item Equipped$")
_RE_AUG_LIFE_PER_CORR = re.compile(r"^(\d+(?:\.\d+)?)% increased Maximum Life for each Corrupted Item Equipped$")
_RE_AUG_EXTRA_RANDOM_ELE_PER_RUNE = re.compile(
    r"^Gain (\d+(?:\.\d+)?)% of Damage as Extra Damage of a random Element per Rune Socketed in Equipped Items$"
)
_RE_AUG_SPIRIT_PER_IDOL = re.compile(r"^\+(\d+(?:\.\d+)?) to Spirit per Idol socketed in your Equipment$")
_RE_AUG_CURSED_INC_DMG_TAKEN = re.compile(r"^Cursed Enemies take (\d+(?:\.\d+)?)% increased Damage$", re.IGNORECASE)
_AUG_IGNORED_META_LINES: frozenset[str] = frozenset({"corrupting will always result in change"})


def _parse_augment_fallback_line(line: str, glob: dict[str, float]) -> bool:
    """Parse PoE2 1.0 ``augments_1.0.json`` lines not yet covered by ``item_model.parse_mod_line``."""
    s = line.strip()
    if m := _RE_AUG_ATK_VS_RARE_UNIQUE.fullmatch(s):
        glob["inc_attack_dmg_vs_rare_unique"] = glob.get("inc_attack_dmg_vs_rare_unique", 0.0) + float(m.group(1))
        return True
    if m := _RE_AUG_ELE_PEN_ALL.fullmatch(s):
        glob["ele_pen_all"] = glob.get("ele_pen_all", 0.0) + float(m.group(1))
        return True
    if m := _RE_AUG_STRIKE_GEM_LV.fullmatch(s):
        glob["strike_gem_lv"] = glob.get("strike_gem_lv", 0.0) + float(m.group(1))
        return True
    if m := _RE_AUG_SKILL_SPEED_PER_CORR.fullmatch(s):
        glob["inc_skill_speed_per_corrupted"] = glob.get("inc_skill_speed_per_corrupted", 0.0) + float(m.group(1))
        return True
    if m := _RE_AUG_SPIRIT_PER_CORR.fullmatch(s):
        glob["inc_spirit_per_corrupted"] = glob.get("inc_spirit_per_corrupted", 0.0) + float(m.group(1))
        return True
    if m := _RE_AUG_CHAOS_RES_PER_CORR.fullmatch(s):
        glob["chaos_res_per_corrupted"] = glob.get("chaos_res_per_corrupted", 0.0) + float(m.group(1))
        return True
    if m := _RE_AUG_LIFE_PER_CORR.fullmatch(s):
        glob["inc_life_per_corrupted"] = glob.get("inc_life_per_corrupted", 0.0) + float(m.group(1))
        return True
    if m := _RE_AUG_EXTRA_RANDOM_ELE_PER_RUNE.fullmatch(s):
        glob["extra_random_ele_per_rune"] = glob.get("extra_random_ele_per_rune", 0.0) + float(m.group(1))
        return True
    if m := _RE_AUG_SPIRIT_PER_IDOL.fullmatch(s):
        glob["spirit_per_idol"] = glob.get("spirit_per_idol", 0.0) + float(m.group(1))
        return True
    if m := _RE_AUG_CURSED_INC_DMG_TAKEN.fullmatch(s):
        glob["cursed_enemies_inc_dmg_taken"] = glob.get("cursed_enemies_inc_dmg_taken", 0.0) + float(m.group(1))
        return True
    return False


@functools.lru_cache(maxsize=1)
def _load_augments_raw_cached() -> tuple[dict[str, Any], ...]:
    if not _AUGMENTS_JSON_PATH.is_file():
        return ()
    raw = json.loads(_AUGMENTS_JSON_PATH.read_text(encoding="utf-8"))
    aug_map = raw.get("augments", {}) if isinstance(raw, Mapping) else {}
    entries: list[dict[str, Any]] = []
    for name_key, obj in aug_map.items():
        if not isinstance(obj, Mapping):
            continue
        name = str(obj.get("name") or name_key).strip()
        slots = obj.get("slots")
        if not isinstance(slots, Mapping):
            continue
        for slot_raw, sdata in slots.items():
            if not isinstance(sdata, Mapping):
                continue
            slot_key = str(slot_raw).strip().lower()
            raw_lines = tuple(str(x).strip() for x in (sdata.get("lines") or ()) if str(x).strip())
            if not raw_lines:
                continue
            is_w = slot_key in (
                "weapon",
                "dagger",
                "claw",
                "sword",
                "one hand sword",
                "two hand sword",
                "one hand axe",
                "two hand axe",
                "one hand mace",
                "two hand mace",
                "spear",
                "quarterstaff",
                "bow",
                "crossbow",
                "flail",
                "wand",
                "staff",
                "sceptre",
                "talisman",
                "caster",
            )
            is_a = not is_w
            loc: dict[str, float] = {}
            glob: dict[str, float] = {}
            parse_ok = True
            for ln in raw_lines:
                if ln.lower() in _AUG_IGNORED_META_LINES:
                    continue
                b_loc = dict(loc)
                b_glob = dict(glob)
                try:
                    im.parse_mod_line(ln, is_w, is_a, loc, glob)
                except ValueError:
                    if not _parse_augment_fallback_line(ln, glob):
                        parse_ok = False
                        break
                if loc == b_loc and glob == b_glob and not _parse_augment_fallback_line(ln, glob):
                    parse_ok = False
                    break
            if not parse_ok and len(raw_lines) > 1:
                # Retry wrapped multi-line augments (e.g. Emergent Possibility gloves).
                non_meta = [ln for ln in raw_lines if ln.lower() not in _AUG_IGNORED_META_LINES]
                joined = " ".join(non_meta).strip()
                j_loc: dict[str, float] = {}
                j_glob: dict[str, float] = {}
                try:
                    im.parse_mod_line(joined, is_w, is_a, j_loc, j_glob)
                    if j_loc or j_glob:
                        loc, glob, parse_ok = j_loc, j_glob, True
                except ValueError:
                    if _parse_augment_fallback_line(joined, j_glob):
                        loc, glob, parse_ok = j_loc, j_glob, True
            if not parse_ok or (not loc and not glob):
                continue
            effects: dict[str, float] = {}
            for lk, lv in loc.items():
                effects[lk if lk.startswith("local_") else f"local_{lk}"] = float(lv)
            for gk, gv in glob.items():
                effects[gk] = float(gv)
            limit = sdata.get("limit")
            limit_id = sdata.get("limit_id")
            eff_lim_id = (str(limit_id) if limit_id else f"name::{name}") if limit == 1 else None
            entries.append(
                {
                    "name": name,
                    "key": f"{name} ({slot_raw.title()})",
                    "slot_key": slot_key,
                    "slot_type": slot_key,
                    "type": str(sdata.get("type") or ""),
                    "limit": int(limit) if limit is not None else None,
                    "limit_id": str(limit_id) if limit_id is not None else None,
                    "effective_limit_id": eff_lim_id,
                    "local_mod": bool(sdata.get("local_mod", False)),
                    "level_req": int(sdata.get("level_req", 0) or 0),
                    "can_socket_in_unique": bool(sdata.get("can_socket_in_unique", True)),
                    "lines": raw_lines,
                    "effects": effects,
                    "local_stats": loc,
                    "global_stats": glob,
                }
            )
    return tuple(entries)


def _lookup_base_def(base_name: str) -> im.BaseItemDef | None:
    b = _load_bases_1_0_cached().get(base_name)
    if b is not None:
        return b
    return cat.all_base_items().get(base_name)


def _shield_subslot_keys(base_def: im.BaseItemDef) -> frozenset[str]:
    ar = base_def.base_armour > 0.0
    ev = base_def.base_evasion > 0.0
    es = base_def.base_es > 0.0
    if ar and not ev and not es:
        return frozenset({"tower shield"})
    if ar and ev and not es:
        return frozenset({"targe"})
    if ar and not ev and es:
        return frozenset({"crest shield"})
    return frozenset()


def _allowed_augment_slot_keys(item: im.LiteralItem) -> set[str]:
    base_def = _lookup_base_def(item.base_name)
    allowed: set[str] = set()
    if base_def is not None:
        allowed.update(_ITEM_CLASS_TO_AUGMENT_SLOTS.get(base_def.item_class, frozenset()))
        if base_def.item_class == "Shields":
            allowed.update(_shield_subslot_keys(base_def))
    if "darkness enthroned" in item.name.lower():
        allowed.update({"body armour", "armour"})
    for extra in im.parse_additional_augment_slot_types(item.all_explicit_lines()):
        allowed.update(_ADDITIONAL_SLOT_TO_AUGMENT_KEYS.get(extra, frozenset()))
    allowed.discard("trap")
    return allowed


def _item_socket_restrictions(item: im.LiteralItem) -> tuple[bool, bool]:
    only_soul_cores = bool(item.computed_global.get("only_soul_cores", 0.0) > 0.0)
    only_runes = bool(item.computed_global.get("only_runes", 0.0) > 0.0)
    low_name = item.name.lower()
    if "atziri's splendour" in low_name or "atziri's splendor" in low_name:
        only_soul_cores = True
    if "runeseeker's call" in low_name:
        only_runes = True
    for ln in item.all_explicit_lines():
        ll = ln.lower()
        if "only soul cores" in ll:
            only_soul_cores = True
        if "only runes" in ll:
            only_runes = True
    return (only_soul_cores, only_runes)


def _all_legal_augments_for_item_ro(
    slot: str,
    item: im.LiteralItem,
    stage: StageSpec,
    *,
    used_limit_ids: set[str] | frozenset[str] = frozenset(),
) -> tuple[dict[str, Any], ...]:
    """Read-only no-copy helper returning compatible augments sorted by ``(name, slot_key)``."""
    del slot
    if _item_socket_count(item) == 0:
        return ()
    allowed_slots = _allowed_augment_slot_keys(item)
    if not allowed_slots:
        return ()
    only_sc, only_runes = _item_socket_restrictions(item)
    is_unique = item.rarity == "Unique"
    used = used_limit_ids if isinstance(used_limit_ids, (set, frozenset)) else {str(u) for u in used_limit_ids}

    best_by_name: dict[str, dict[str, Any]] = {}
    char_lv = int(stage.char_lv)
    for entry in _load_augments_raw_cached():
        if rp.is_unobtainable_augment_1_0(entry["name"]):
            continue
        if entry["slot_key"] not in allowed_slots:
            continue
        if int(entry["level_req"]) > char_lv:
            continue
        if is_unique and not entry["can_socket_in_unique"]:
            continue
        if only_sc and entry["type"] != "SoulCore":
            continue
        if only_runes and entry["type"] != "Rune":
            continue
        if (
            used
            and entry["limit"] == 1
            and (
                entry["effective_limit_id"] in used
                or (entry["limit_id"] is not None and entry["limit_id"] in used)
                or entry["name"] in used
            )
        ):
            continue
        prev = best_by_name.get(entry["name"])
        # Prefer the more specific slot entry (e.g. "body armour" / "helmet" over generic "armour").
        if prev is None or (prev["slot_key"] in ("armour", "weapon") and entry["slot_key"] not in ("armour", "weapon")):
            best_by_name[entry["name"]] = entry

    out = list(best_by_name.values())
    out.sort(key=lambda e: (e["name"], e["slot_key"]))
    return tuple(out)


def _copy_augment_dict(e: dict[str, Any]) -> dict[str, Any]:
    out = dict(e)
    for key in ("effects", "local_stats", "global_stats"):
        val_d = out.get(key)
        if isinstance(val_d, dict):
            out[key] = dict(val_d)
    return out


def all_legal_augments_for_item(
    slot: str,
    item: im.LiteralItem,
    stage: StageSpec,
    *,
    used_limit_ids: set[str] | frozenset[str] = frozenset(),
) -> list[dict[str, Any]]:
    """Return all legal PoE2 1.0+ augments compatible with ``item`` at ``stage``."""
    return [
        _copy_augment_dict(e) for e in _all_legal_augments_for_item_ro(slot, item, stage, used_limit_ids=used_limit_ids)
    ]


def _item_socket_count(item: im.LiteralItem, *, tier: str = "") -> int:
    explicit = getattr(item, "socket_count", None)
    if explicit is not None:
        return max(0, int(explicit))
    if float(item.computed_global.get("bejewelled", 0.0) or 0.0) > 0.0:
        return 0
    cg_sock = int(item.computed_global.get("socket_count", 0.0) or 0.0)
    if "socket_count" in item.computed_global and cg_sock == 0:
        return 0
    if cg_sock > 0:
        return max(len(item.augments), cg_sock)
    low = item.name.lower()
    if "atziri's splendour" in low or "atziri's splendor" in low:
        return max(len(item.augments), 6)
    if "morior invictus" in low:
        return max(len(item.augments), 4)
    if "darkness enthroned" in low:
        return max(len(item.augments), 2)
    base_def = _lookup_base_def(item.base_name)
    if base_def is not None:
        ov = int(item.computed_global.get("augment_socket_override", 0.0) or 0.0)
        caps = val.get_augment_socket_caps(
            base_def.item_class,
            item.slot,
            explicit_socket_override=ov if ov > 0 else None,
            base_name=base_def.base_name,
            is_bejewelled=(
                float((item.computed_global or {}).get("bejewelled", 0.0) or 0.0) > 0.0
                or val.is_bejewelled_base(base_def.base_name, base_def.implicit_lines)
            ),
        )
        if caps is not None:
            is_corr = bool(getattr(item, "is_corrupted", False) or getattr(item, "corrupted", False))
            notes_str = str(getattr(item, "notes", "") or "")
            has_extra_flag = bool(
                item.computed_global.get("corrupted_extra_socket", 0.0) > 0.0
                or "ordinary_vaal_socket" in notes_str
                or "corrupted_extra_socket" in notes_str
            )
            has_conflicting_implicit = bool(
                any(str(ln).strip() for ln in (getattr(item, "corrupted_implicit_lines", ()) or ()))
            )
            allow_corr_socket = (
                is_corr
                and str(tier or "").strip().lower() == "chase"
                and has_extra_flag
                and not has_conflicting_implicit
            )
            cap_idx = 1 if allow_corr_socket else 0
            return max(len(item.augments), min(int(caps[2]), int(caps[cap_idx])))
    return len(item.augments)


def _extract_eval_score(res: Any) -> tuple[int, float, float]:
    if hasattr(res, "objective"):
        legal = 1 if getattr(res, "legal", True) else 0
        viols = getattr(res, "violations", ()) or ()
        return (legal, -float(len(viols)), float(res.objective))
    if isinstance(res, Mapping):
        legal = 1 if res.get("legal", True) else 0
        viols = res.get("violations", ()) or ()
        obj = float(res.get("objective", res.get("score", 0.0)))
        return (legal, -float(len(viols)), obj)
    if isinstance(res, tuple):
        return (
            (1, 0.0, float(res[-1]))
            if len(res) == 1
            else (
                int(res[0]),
                float(res[1]),
                float(res[2]) if len(res) >= 3 else 0.0,
            )
        )
    return (1, 0.0, float(res))


def _replace_state_items(state: Any, new_items: dict[str, im.LiteralItem]) -> Any:
    if dataclasses.is_dataclass(state):
        return dataclasses.replace(state, items=new_items)
    cloned = copy.copy(state)
    cloned.items = new_items
    return cloned


@functools.lru_cache(maxsize=1)
def _augment_limit_ids_by_name() -> dict[str, frozenset[str]]:
    idx: dict[str, set[str]] = {}
    for entry in _load_augments_raw_cached():
        if entry["limit"] == 1:
            s = idx.setdefault(entry["name"], set())
            s.add(entry["name"])
            if entry["effective_limit_id"]:
                s.add(entry["effective_limit_id"])
            if entry["limit_id"]:
                s.add(entry["limit_id"])
    # Include all Limit: 1 entries from validators.load_limited_augments() (covers unparsed lines too).
    for ventry in val.load_limited_augments().values():
        if int(ventry.limit) == 1:
            nm = str(ventry.name).strip()
            s = idx.setdefault(nm, set())
            s.add(nm)
            s.add(f"name::{nm}")
            if ventry.limit_group:
                s.add(f"group::{ventry.limit_group}")
                s.add(str(ventry.limit_group))
    # Also scan raw augments_1.0.json so every Limit: 1 Soul Core/augment is tracked across all slots.
    aug_path = _P.POE2DB_DIR / "augments_1.0.json"
    if aug_path.is_file():
        raw_doc = json.loads(aug_path.read_text(encoding="utf-8"))
        raw_augs = raw_doc.get("augments", {}) if isinstance(raw_doc, Mapping) else {}
        if isinstance(raw_augs, Mapping):
            for nm, info in raw_augs.items():
                if not isinstance(info, Mapping):
                    continue
                slots_map = info.get("slots", {})
                if not isinstance(slots_map, Mapping):
                    continue
                for slot_info in slots_map.values():
                    if not isinstance(slot_info, Mapping):
                        continue
                    lim = slot_info.get("limit")
                    if lim == 1:
                        nm_s = str(nm).strip()
                        s = idx.setdefault(nm_s, set())
                        s.add(nm_s)
                        s.add(f"name::{nm_s}")
                        lid = slot_info.get("limit_id")
                        if lid:
                            s.add(str(lid))
    return {k: frozenset(v) for k, v in idx.items()}


def _used_limit_ids_excluding(
    working_slots: Mapping[str, Sequence[str]],
    excl_slot: str,
    excl_idx: int,
    lim_idx: Mapping[str, frozenset[str]],
) -> set[str]:
    used: set[str] = set()
    for sl, augs in working_slots.items():
        for i, aug_name in enumerate(augs):
            if not aug_name or (sl == excl_slot and i == excl_idx):
                continue
            base_name = _AUG_SUFFIX_RE.sub("", str(aug_name)).strip()
            if base_name in lim_idx:
                used.update(lim_idx[base_name])
            elif aug_name in lim_idx:
                used.update(lim_idx[aug_name])
    return used


def _finalize_socketed_item(item: im.LiteralItem, aug_slots: list[str]) -> im.LiteralItem | None:
    """Return a copy of ``item`` with non-empty ``augments`` re-finalized, or ``None`` on failure."""
    out = _clone_item(item)
    out.augments = [a for a in aug_slots if a]
    saved_meta = {k: v for k, v in item.computed_global.items() if k.startswith("_") or k in _PRESERVE_SOCKET_META_KEYS}
    deferred_unique_lines: list[str] = []
    if out.rarity == "Unique" and out.unique_lines:
        bdef = cat.all_base_items().get(out.base_name)
        is_wpn = bool(bdef is not None and bdef.item_class in im.WEAPON_CLASSES)
        is_arm = bool(bdef is not None and (bdef.item_class in im.ARMOUR_CLASSES or bdef.item_class == "Bucklers"))
        safe_u_lines: list[str] = []
        for ln in out.unique_lines:
            s_ln = str(ln).strip()
            if not s_ln:
                continue
            try:
                cat._parse_unified_mod_line(s_ln, is_wpn, is_arm, {}, {})
                safe_u_lines.append(s_ln)
            except ValueError:
                deferred_unique_lines.append(s_ln)
        out.unique_lines = safe_u_lines
    try:
        cat.finalize_unified_item(out)
    except (KeyError, ValueError, RuntimeError, TypeError):
        return None
    if deferred_unique_lines:
        out.unique_lines.extend(deferred_unique_lines)
    for k, v in saved_meta.items():
        if k.startswith("_") or k not in out.computed_global or k in _FORCE_PRESERVE_SOCKET_META_KEYS:
            out.computed_global[k] = v
    if float(item.computed_global.get("way_of_the_stonefist_variant", 0.0) or 0.0) > 0.0:
        for _wkey in ("global_flat_ev", "global_flat_es"):
            if _wkey in item.computed_global and _wkey not in out.computed_global:
                out.computed_global[_wkey] = item.computed_global[_wkey]
    if out.computed_global.get("no_attr_requirements", 0.0) > 0.0:
        out.req_str = 0
        out.req_dex = 0
        out.req_int = 0
    return out


@functools.lru_cache(maxsize=2048)
def _augment_unit_cost_div(aug_name: str, tier: str) -> float:
    """Return cached unit Divine Orb cost for one augment at ``tier`` (``0.0`` in campaign)."""
    if str(tier).strip().lower() == "campaign" or not aug_name:
        return 0.0
    probe = im.LiteralItem(
        slot="_probe",
        rarity="Normal",
        name="",
        base_name="",
        ilvl=1,
        quality=0,
        augments=[str(aug_name)],
    )
    return float(econ.estimate_socketables_cost_div({"_probe": probe}, str(tier)))


def _score_result(res: Any, score_fn: Callable[[Any], float] | None) -> Any:
    if score_fn is not None:
        return float(score_fn(res))
    return _extract_eval_score(res)


def _score_not_worse(trial_score: Any, cur_score: Any) -> bool:
    if isinstance(trial_score, tuple) and isinstance(cur_score, tuple):
        return trial_score[0] >= cur_score[0] and trial_score[1] >= cur_score[1]
    return float(trial_score) >= float(cur_score) - 1e-12


def optimize_socketables_global(
    state: Any,
    stage: StageSpec,
    eval_fn: Callable[[Any], Any],
    *,
    stat_weights: Mapping[str, float],
    constraint_shadows: Mapping[str, float] = {},
    max_rounds: int = 2,
    top_k_per_socket: int = 12,
    budget_ok_fn: Callable[[Any], bool] | None = None,
    score_fn: Callable[[Any], float] | None = None,
    deadline: float | None = None,
    pinned_slots: frozenset[str] = frozenset(),
    eval_batch_fn: Callable[[list[Any]], list[Any]] | None = None,
) -> tuple[Any, Any]:
    """Jointly optimize socketables across all socketed slots in ``state.items`` with global ``Limit: 1`` checks."""
    eff_w = _effective_weights(stat_weights, constraint_shadows, "balanced")
    lim_idx = _augment_limit_ids_by_name()
    tier = str(stage.tier)
    tier_cap = rp.TIER_PER_SLOT_DIV_CAP.get(tier) if tier != "chase" else None
    use_budget_filter = budget_ok_fn is not None or stage.budget_cap_div is not None or tier_cap is not None
    if stage.budget_cap_div is not None and tier_cap is not None:
        max_aug_cost = min(float(stage.budget_cap_div), float(tier_cap))
    elif tier_cap is not None:
        max_aug_cost = float(tier_cap)
    elif stage.budget_cap_div is not None:
        max_aug_cost = float(stage.budget_cap_div)
    else:
        max_aug_cost = float("inf")

    cur_items: dict[str, im.LiteralItem] = {k: _clone_item(v) for k, v in state.items.items()}
    cur_state = _replace_state_items(state, cur_items)
    cur_res = eval_fn(cur_state)
    cur_score = _score_result(cur_res, score_fn)

    socket_slots = [
        sl for sl, it in cur_items.items() if sl not in pinned_slots and _item_socket_count(it, tier=tier) > 0
    ]
    working_slots: dict[str, list[str]] = {}
    for sl in socket_slots:
        it = cur_items[sl]
        n_sock = _item_socket_count(it, tier=tier)
        working_slots[sl] = list(it.augments) + [""] * max(0, n_sock - len(it.augments))

    timed_out = False
    for _rnd in range(max(1, int(max_rounds))):
        if deadline is not None and time.perf_counter() >= deadline:
            break
        improved_any = False
        for sl in socket_slots:
            if deadline is not None and time.perf_counter() >= deadline:
                timed_out = True
                break
            item = cur_items[sl]
            slot_augs = working_slots[sl]
            n_sock = _item_socket_count(item, tier=tier)
            base_def = _lookup_base_def(item.base_name)
            all_legal_augs = _all_legal_augments_for_item_ro(sl, item, stage, used_limit_ids=frozenset())
            if not all_legal_augs:
                continue
            sctx = _build_scorer_ctx(eff_w, base_def, item.quality)
            all_scored_augs = sorted(
                ((_score_with_ctx(a["local_stats"], a["global_stats"], eff_w, sctx), a) for a in all_legal_augs),
                key=lambda x: x[0],
                reverse=True,
            )
            all_cheapest_augs = (
                sorted(
                    all_scored_augs,
                    key=lambda x: (_augment_unit_cost_div(x[1]["name"], tier), -x[0]),
                )
                if use_budget_filter
                else []
            )
            for idx in range(n_sock):
                if deadline is not None and time.perf_counter() >= deadline:
                    timed_out = True
                    break
                used = _used_limit_ids_excluding(working_slots, sl, idx, lim_idx)
                top_cands: list[dict[str, Any]] = []
                seen_keys: set[str] = set()
                for _sc, a in all_scored_augs:
                    if (
                        used
                        and a["limit"] == 1
                        and (
                            a["effective_limit_id"] in used
                            or (a["limit_id"] is not None and a["limit_id"] in used)
                            or a["name"] in used
                        )
                    ):
                        continue
                    if use_budget_filter and _augment_unit_cost_div(a["name"], tier) > max_aug_cost:
                        continue
                    top_cands.append(a)
                    seen_keys.add(a["key"])
                    if len(top_cands) >= top_k_per_socket:
                        break
                if use_budget_filter:
                    cheap_added = 0
                    for _sc, a in all_cheapest_augs:
                        if _augment_unit_cost_div(a["name"], tier) > max_aug_cost:
                            break
                        if (
                            used
                            and a["limit"] == 1
                            and (
                                a["effective_limit_id"] in used
                                or (a["limit_id"] is not None and a["limit_id"] in used)
                                or a["name"] in used
                            )
                        ):
                            continue
                        if a["key"] in seen_keys:
                            continue
                        if _augment_unit_cost_div(a["name"], tier) > max_aug_cost:
                            continue
                        top_cands.append(a)
                        seen_keys.add(a["key"])
                        cheap_added += 1
                        if cheap_added >= 4:
                            break
                    # Fallback only when zero legal augments satisfy max_aug_cost AND budget_ok_fn can approve.
                    if not top_cands and budget_ok_fn is not None:
                        for _sc, a in all_cheapest_augs:
                            if (
                                used
                                and a["limit"] == 1
                                and (
                                    a["effective_limit_id"] in used
                                    or (a["limit_id"] is not None and a["limit_id"] in used)
                                    or a["name"] in used
                                )
                            ):
                                continue
                            if a["key"] in seen_keys:
                                continue
                            top_cands.append(a)
                            seen_keys.add(a["key"])
                            cheap_added += 1
                            if cheap_added >= 4:
                                break
                if not top_cands:
                    continue
                old_aug = slot_augs[idx]
                best_aug = old_aug
                best_item = item
                best_res = cur_res
                best_score = cur_score
                force_fill_empty = old_aug == "" and (
                    int(stage.stage_num) >= 5
                    or bool(getattr(stage, "require_full_runes", False))
                    or (item.rarity == "Unique" and n_sock > 0)
                )
                pending_sock: list[tuple[str, im.LiteralItem, Any]] = []
                for cand in top_cands:
                    if deadline is not None and time.perf_counter() >= deadline:
                        timed_out = True
                        break
                    cand_key = cand["key"]
                    if cand_key == old_aug:
                        continue
                    trial_slot_augs = list(slot_augs)
                    trial_slot_augs[idx] = cand_key
                    trial_item = _finalize_socketed_item(item, trial_slot_augs)
                    if trial_item is None:
                        continue
                    trial_items = dict(cur_items)
                    trial_items[sl] = trial_item
                    trial_state = _replace_state_items(state, trial_items)
                    if budget_ok_fn is not None and not budget_ok_fn(trial_state):
                        continue
                    pending_sock.append((cand_key, trial_item, trial_state))
                batch_sock_res: list[Any] | None = None
                if eval_batch_fn is not None and len(pending_sock) > 1:
                    batch_sock_res = eval_batch_fn([p[2] for p in pending_sock])
                for p_i, (cand_key, trial_item, trial_state) in enumerate(pending_sock):
                    if batch_sock_res is not None:
                        trial_res = batch_sock_res[p_i] if p_i < len(batch_sock_res) else None
                        if trial_res is None:
                            continue
                    else:
                        if deadline is not None and time.perf_counter() >= deadline:
                            timed_out = True
                            break
                        try:
                            trial_res = eval_fn(trial_state)
                        except (ValueError, KeyError):
                            continue
                        if trial_res is None:
                            continue
                    trial_score = _score_result(trial_res, score_fn)
                    if trial_score > best_score or (
                        force_fill_empty and best_aug == "" and _score_not_worse(trial_score, best_score)
                    ):
                        best_score = trial_score
                        best_res = trial_res
                        best_aug = cand_key
                        best_item = trial_item
                if best_aug != old_aug:
                    slot_augs[idx] = best_aug
                    item = best_item
                    cur_items[sl] = best_item
                    cur_res = best_res
                    cur_score = best_score
                    improved_any = True
                if timed_out:
                    break
            if timed_out:
                break
            # Budget-constrained socket-fill rescue: if mandatory sockets remain empty because earlier
            # sockets picked pricier augments (e.g. 5x Tacati leaving <0.12 Div for the 6th socket),
            # downgrade the priciest filled sockets to cheaper legal augments until all sockets fill.
            force_fill_slot = (
                int(stage.stage_num) >= 5
                or bool(getattr(stage, "require_full_runes", False))
                or (item.rarity == "Unique" and n_sock > 0)
            )
            if force_fill_slot and use_budget_filter and all_cheapest_augs and any(a == "" for a in slot_augs):
                for _rescue_step in range(n_sock * 2):
                    if deadline is not None and time.perf_counter() >= deadline:
                        timed_out = True
                        break
                    empty_idxs = [i for i, a in enumerate(slot_augs) if a == ""]
                    if not empty_idxs:
                        break
                    # First try filling an empty socket directly with the cheapest legal augment.
                    filled_one = False
                    e_idx = empty_idxs[0]
                    used_e = _used_limit_ids_excluding(working_slots, sl, e_idx, lim_idx)
                    for _sc, a in all_cheapest_augs:
                        if deadline is not None and time.perf_counter() >= deadline:
                            timed_out = True
                            break
                        if _augment_unit_cost_div(a["name"], tier) > max_aug_cost:
                            break
                        if (
                            used_e
                            and a["limit"] == 1
                            and (
                                a["effective_limit_id"] in used_e
                                or (a["limit_id"] is not None and a["limit_id"] in used_e)
                                or a["name"] in used_e
                            )
                        ):
                            continue
                        trial_slot_augs = list(slot_augs)
                        trial_slot_augs[e_idx] = a["key"]
                        trial_item = _finalize_socketed_item(item, trial_slot_augs)
                        if trial_item is None:
                            continue
                        trial_items = dict(cur_items)
                        trial_items[sl] = trial_item
                        trial_state = _replace_state_items(state, trial_items)
                        if budget_ok_fn is not None and not budget_ok_fn(trial_state):
                            continue
                        try:
                            trial_res = eval_fn(trial_state)
                        except (ValueError, KeyError):
                            continue
                        trial_score = _score_result(trial_res, score_fn)
                        if _score_not_worse(trial_score, cur_score):
                            slot_augs[e_idx] = a["key"]
                            item = trial_item
                            cur_items[sl] = trial_item
                            cur_res = trial_res
                            cur_score = trial_score
                            improved_any = True
                            filled_one = True
                            break
                    if timed_out:
                        break
                    if filled_one:
                        continue
                    # Otherwise downgrade the most expensive filled socket to a strictly cheaper legal augment.
                    filled_costs = sorted(
                        ((_augment_unit_cost_div(a, tier), i, a) for i, a in enumerate(slot_augs) if a != ""),
                        key=lambda t: (-t[0], t[1]),
                    )
                    downgraded = False
                    for cur_c, f_idx, f_key in filled_costs:
                        if deadline is not None and time.perf_counter() >= deadline:
                            timed_out = True
                            break
                        used_f = _used_limit_ids_excluding(working_slots, sl, f_idx, lim_idx)
                        for _sc, a in all_cheapest_augs:
                            if deadline is not None and time.perf_counter() >= deadline:
                                timed_out = True
                                break
                            if a["key"] == f_key:
                                continue
                            acost = _augment_unit_cost_div(a["name"], tier)
                            if acost > max_aug_cost or acost >= cur_c - 1e-6:
                                break
                            if (
                                used_f
                                and a["limit"] == 1
                                and (
                                    a["effective_limit_id"] in used_f
                                    or (a["limit_id"] is not None and a["limit_id"] in used_f)
                                    or a["name"] in used_f
                                )
                            ):
                                continue
                            trial_slot_augs = list(slot_augs)
                            trial_slot_augs[f_idx] = a["key"]
                            trial_item = _finalize_socketed_item(item, trial_slot_augs)
                            if trial_item is None:
                                continue
                            trial_items = dict(cur_items)
                            trial_items[sl] = trial_item
                            trial_state = _replace_state_items(state, trial_items)
                            if budget_ok_fn is not None and not budget_ok_fn(trial_state):
                                continue
                            try:
                                trial_res = eval_fn(trial_state)
                            except (ValueError, KeyError):
                                continue
                            trial_score = _score_result(trial_res, score_fn)
                            if _score_not_worse(trial_score, cur_score):
                                slot_augs[f_idx] = a["key"]
                                item = trial_item
                                cur_items[sl] = trial_item
                                cur_res = trial_res
                                cur_score = trial_score
                                improved_any = True
                                downgraded = True
                                break
                        if downgraded or timed_out:
                            break
                    if not downgraded or timed_out:
                        break
            if timed_out:
                break
        if timed_out or not improved_any:
            break

    # Ensure returned items never contain empty placeholder strings.
    for sl in socket_slots:
        cur_items[sl].augments = [a for a in cur_items[sl].augments if a]
    return (_replace_state_items(state, cur_items), cur_res)


# ===========================================================================
# 5. Exact 1-for-1 Rare Affix & Base Coordinate Polish
# ===========================================================================


def _affix_ranges_and_values(
    item: im.LiteralItem,
) -> list[tuple[str, tuple[tuple[float, float], ...], tuple[float, ...]]]:
    out: list[tuple[str, tuple[tuple[float, float], ...], tuple[float, ...]]] = []
    for aff in item.affixes:
        tbl = im.load_mod_table(aff.table)
        entry = tbl.get(aff.mod_name)
        raw_html = str(entry.get("str", "")) if isinstance(entry, Mapping) else ""
        ranges = tuple(rp.parse_rare_mod_ranges(raw_html))
        vals = tuple(float(v) for v in aff.values)
        out.append((aff.mod_name, ranges, vals))
    return out


def _rare_item_sig(item: im.LiteralItem) -> tuple[Any, ...]:
    return (
        item.base_name,
        item.rarity,
        item.ilvl,
        item.quality,
        tuple((a.table, a.mod_name, tuple(float(v) for v in a.values)) for a in item.affixes),
        tuple(item.augments),
        tuple(item.unique_lines),
        item.corrupted,
        item.is_corrupted,
        item.is_sanctified,
        item.corrupted_implicit_lines,
        item.anoint_node,
        item.anoint_name,
        item.implicit_lines_override,
        tuple(sorted(item.implicit_effects_override.items())) if item.implicit_effects_override is not None else None,
        tuple(sorted(item.computed_local.items())),
        tuple(sorted(item.computed_global.items())),
    )


def polish_rare_affixes_exact(
    state: Any,
    stage: StageSpec,
    eval_fn: Callable[[Any], Any],
    *,
    stat_weights: Mapping[str, float] = {},
    constraint_shadows: Mapping[str, float] = {},
    slots: Sequence[str] | None = None,
    max_cands_per_slot: int = 20,
    max_rounds: int = 2,
    budget_ok_fn: Callable[[Any], bool] | None = None,
    score_fn: Callable[[Any], float] | None = None,
    deadline: float | None = None,
    allowed_weapon_classes: Sequence[str] | None = None,
    mainhand_class: str | None = None,
    eval_batch_fn: Callable[[list[Any]], list[Any]] | None = None,
) -> tuple[Any, Any]:
    """Coordinate-polish Rare slots via 1-for-1 legal affix replacements and alternative base swaps."""
    tier = str(stage.tier)
    eff_w = _effective_weights(stat_weights, constraint_shadows, "balanced")
    max_t1 = 6 if tier == "campaign" else rp.RARE_MAX_T1[tier]
    max_t2 = None if tier == "campaign" else rp.RARE_MAX_T2[tier]
    stage_attr_bud = rp.stage_generic_rare_attr_budget(int(stage.stage_num), tier)

    def _item_attr_pts(it: im.LiteralItem) -> int:
        if it.rarity != "Rare":
            return 0
        return int(rp.count_rare_explicit_attr_points(it.all_explicit_lines())[3])

    cur_items: dict[str, im.LiteralItem] = {k: _clone_item(v) for k, v in state.items.items()}
    cur_state = _replace_state_items(state, cur_items)
    cur_res = eval_fn(cur_state)
    cur_score = _score_result(cur_res, score_fn)

    target_slots = list(slots) if slots is not None else list(cur_items.keys())
    rare_slots = [
        sl
        for sl in target_slots
        if sl in cur_items
        and cur_items[sl].rarity == "Rare"
        and not str(sl).startswith("Jewel")
        and _item_is_modifiable(cur_items[sl])
    ]

    timed_out = False
    allowed_wc = tuple(allowed_weapon_classes) if allowed_weapon_classes is not None else ()
    for _rnd in range(max(1, int(max_rounds))):
        if deadline is not None and time.perf_counter() >= deadline:
            break
        improved_any = False
        for sl in rare_slots:
            if deadline is not None and time.perf_counter() >= deadline:
                timed_out = True
                break
            item = cur_items[sl]
            base_def = _lookup_base_def(item.base_name)
            if base_def is None:
                continue
            is_weapon = _is_weapon_slot(sl, base_def)
            other_attr_pts = sum(
                _item_attr_pts(it) for s_k, it in cur_items.items() if s_k != sl and it.rarity == "Rare"
            )
            rem_attr = None if stage_attr_bud is None else max(0, int(stage_attr_bud) - other_attr_pts)
            prefs_ro, suffs_ro = _all_legal_affixes_for_base_ro(sl, base_def, stage, max_attr_suffix_points=rem_attr)
            all_by_gen: dict[str, list[dict[str, Any]]] = {"P": list(prefs_ro), "S": list(suffs_ro)}
            if eff_w:
                sctx = _build_scorer_ctx(eff_w, base_def, item.quality)
                for gkey in ("P", "S"):
                    all_by_gen[gkey].sort(
                        key=lambda a: _score_with_ctx(a["local_stats"], a["parsed_stats"], eff_w, sctx),
                        reverse=True,
                    )

            base_rav = _affix_ranges_and_values(item)
            affix_cache: dict[tuple[str, str, tuple[float, ...]], im.ValidatedAffix] = {}

            # 1-for-1 affix replacements
            for a_idx in range(len(item.affixes)):
                if deadline is not None and time.perf_counter() >= deadline:
                    timed_out = True
                    break
                old_aff = item.affixes[a_idx]
                others = [item.affixes[j] for j in range(len(item.affixes)) if j != a_idx]
                used_fams = {cf for o in others for cf in im.canonicalize_mod_families(o.families)}
                other_t1 = sum(1 for o in others if int(o.affix_tier) == 1)
                other_t2 = sum(1 for o in others if int(o.affix_tier) == 2)
                cands = all_by_gen.get(old_aff.gen, ())[: max(1, int(max_cands_per_slot))]

                best_trial_item: im.LiteralItem | None = None
                best_trial_rav: list[tuple[str, tuple[tuple[float, float], ...], tuple[float, ...]]] | None = None
                best_res = cur_res
                best_score = cur_score
                pending_aff: list[
                    tuple[
                        im.LiteralItem,
                        list[tuple[str, tuple[tuple[float, float], ...], tuple[float, ...]]],
                        Any,
                    ]
                ] = []
                seen_aff_sigs: set[tuple[Any, ...]] = set()
                for cand in cands:
                    if deadline is not None and time.perf_counter() >= deadline:
                        timed_out = True
                        break
                    if cand["mod_name"] == old_aff.mod_name:
                        continue
                    if set(im.canonicalize_mod_families(cand["family"])) & used_fams:
                        continue
                    atier = int(cand["affix_tier"])
                    if atier == 1 and other_t1 + 1 > max_t1:
                        continue
                    if max_t2 is not None and atier == 2 and other_t2 + 1 > max_t2:
                        continue
                    try:
                        c_key = (cand["table_name"], cand["mod_name"], tuple(cand["values"]))
                        new_aff = affix_cache.get(c_key)
                        if new_aff is None:
                            new_aff = im.make_affix(cand["table_name"], cand["mod_name"], cand["values"])
                            affix_cache[c_key] = new_aff
                        trial_item = _clone_item(item)
                        trial_item.affixes[a_idx] = new_aff
                        trial_item = cat.finalize_unified_item(trial_item, base_def=base_def)
                    except (ValueError, KeyError):
                        continue
                    if stage_attr_bud is not None and (other_attr_pts + _item_attr_pts(trial_item)) > int(
                        stage_attr_bud
                    ):
                        continue
                    trial_rav = list(base_rav)
                    trial_rav[a_idx] = (
                        cand["mod_name"],
                        cand["ranges"],
                        tuple(float(v) for v in new_aff.values),
                    )
                    pol_errs = rp.validate_rare_item_policy(
                        tier,
                        slot=sl,
                        item_name=trial_item.name,
                        explicit_lines=trial_item.all_explicit_lines(),
                        affix_tiers=[a.affix_tier for a in trial_item.affixes],
                        affix_ranges_and_values=trial_rav,
                        fail_closed_missing_ranges=True,
                        stage_num=int(stage.stage_num),
                        allow_generic_attrs=(not is_weapon and (rem_attr is None or rem_attr > 0)),
                    )
                    if pol_errs:
                        continue
                    sig = _rare_item_sig(trial_item)
                    if sig in seen_aff_sigs:
                        continue
                    seen_aff_sigs.add(sig)
                    trial_items = dict(cur_items)
                    trial_items[sl] = trial_item
                    trial_state = _replace_state_items(state, trial_items)
                    if budget_ok_fn is not None and not budget_ok_fn(trial_state):
                        continue
                    pending_aff.append((trial_item, trial_rav, trial_state))
                batch_aff_res: list[Any] | None = None
                if eval_batch_fn is not None and len(pending_aff) > 1:
                    batch_aff_res = eval_batch_fn([p[2] for p in pending_aff])
                for p_i, (trial_item, trial_rav, trial_state) in enumerate(pending_aff):
                    if batch_aff_res is not None:
                        trial_res = batch_aff_res[p_i] if p_i < len(batch_aff_res) else None
                        if trial_res is None:
                            continue
                    else:
                        if deadline is not None and time.perf_counter() >= deadline:
                            timed_out = True
                            break
                        trial_res = eval_fn(trial_state)
                        if trial_res is None:
                            continue
                    trial_score = _score_result(trial_res, score_fn)
                    if trial_score > best_score:
                        best_score = trial_score
                        best_res = trial_res
                        best_trial_item = trial_item
                        best_trial_rav = trial_rav
                if best_trial_item is not None:
                    item = best_trial_item
                    if best_trial_rav is not None:
                        base_rav = best_trial_rav
                    cur_items[sl] = item
                    cur_res = best_res
                    cur_score = best_score
                    improved_any = True
                if timed_out:
                    break
            if timed_out:
                break

            # Try top alternative legal bases (e.g. Gold Ring, Gold Amulet, Prismatic Ring)
            alt_bases = [
                b
                for b in all_legal_bases_for_slot(
                    sl,
                    stage,
                    allowed_weapon_classes=allowed_wc,
                    mainhand_class=mainhand_class,
                )
                if b.base_name != item.base_name
                and not (
                    sl == "Weapon2" and allowed_weapon_classes is None and b.item_class in _TWO_HAND_WEAPON_CLASSES
                )
            ]
            if eff_w:
                alt_bases.sort(
                    key=lambda b: _score_local_and_global_stats({}, b.implicit_effects, eff_w, b, item.quality),
                    reverse=True,
                )
            best_alt_item: im.LiteralItem | None = None
            best_alt_res = cur_res
            best_alt_score = cur_score
            pending_alt: list[tuple[im.LiteralItem, Any]] = []
            seen_alt_sigs: set[tuple[Any, ...]] = set()
            for alt_base in alt_bases[:5]:
                if deadline is not None and time.perf_counter() >= deadline:
                    timed_out = True
                    break
                try:
                    trial_item = _clone_item(item)
                    trial_item.base_name = alt_base.base_name
                    trial_item.name = f"Synthesized {alt_base.base_name}"
                    if not stage.is_campaign:
                        trial_item.ilvl = min(int(stage.ilvl_cap), max(int(alt_base.req_lv), int(stage.ilvl_cap)))
                    trial_item = cat.finalize_unified_item(trial_item, base_def=alt_base)
                    if not stage.is_campaign:
                        trial_item.ilvl = min(int(stage.ilvl_cap), max(int(alt_base.req_lv), int(stage.ilvl_cap)))
                except (ValueError, KeyError):
                    continue
                if stage_attr_bud is not None and (other_attr_pts + _item_attr_pts(trial_item)) > int(stage_attr_bud):
                    continue
                pol_errs = rp.validate_rare_item_policy(
                    tier,
                    slot=sl,
                    item_name=trial_item.name,
                    explicit_lines=trial_item.all_explicit_lines(),
                    affix_tiers=[a.affix_tier for a in trial_item.affixes],
                    affix_ranges_and_values=base_rav,
                    fail_closed_missing_ranges=True,
                    stage_num=int(stage.stage_num),
                    allow_generic_attrs=(not is_weapon and (rem_attr is None or rem_attr > 0)),
                )
                if pol_errs:
                    continue
                sig = _rare_item_sig(trial_item)
                if sig in seen_alt_sigs:
                    continue
                seen_alt_sigs.add(sig)
                trial_items = dict(cur_items)
                trial_items[sl] = trial_item
                trial_state = _replace_state_items(state, trial_items)
                if budget_ok_fn is not None and not budget_ok_fn(trial_state):
                    continue
                pending_alt.append((trial_item, trial_state))
            batch_alt_res: list[Any] | None = None
            if eval_batch_fn is not None and len(pending_alt) > 1:
                batch_alt_res = eval_batch_fn([p[1] for p in pending_alt])
            for p_i, (trial_item, trial_state) in enumerate(pending_alt):
                if batch_alt_res is not None:
                    trial_res = batch_alt_res[p_i] if p_i < len(batch_alt_res) else None
                    if trial_res is None:
                        continue
                else:
                    if deadline is not None and time.perf_counter() >= deadline:
                        timed_out = True
                        break
                    trial_res = eval_fn(trial_state)
                    if trial_res is None:
                        continue
                trial_score = _score_result(trial_res, score_fn)
                if trial_score > best_alt_score:
                    best_alt_score = trial_score
                    best_alt_res = trial_res
                    best_alt_item = trial_item
            if best_alt_item is not None:
                cur_items[sl] = best_alt_item
                cur_res = best_alt_res
                cur_score = best_alt_score
                improved_any = True
            if timed_out:
                break

        if timed_out or not improved_any:
            break

    return (_replace_state_items(state, cur_items), cur_res)


# ===========================================================================
# 6. Special Mods 1.0+ (Desecrated, Essence, Corruption, Flasks & Charms)
# ===========================================================================

_ITEM_CLASS_TO_WEIGHT_KEYS: dict[str, frozenset[str]] = {
    "Body Armours": frozenset({"body_armour", "armour"}),
    "Helmets": frozenset({"helmet", "armour"}),
    "Gloves": frozenset({"gloves", "armour"}),
    "Boots": frozenset({"boots", "armour"}),
    "Shields": frozenset({"shield", "armour"}),
    "Bucklers": frozenset({"shield", "buckler", "armour", "dex_armour"}),
    "Foci": frozenset({"focus", "armour", "int_armour"}),
    "Amulets": frozenset({"amulet"}),
    "Rings": frozenset({"ring"}),
    "Belts": frozenset({"belt"}),
    "Quivers": frozenset({"quiver"}),
    "Jewels": frozenset({"jewel"}),
    "Bows": frozenset({"bow", "two_hand_weapon", "weapon"}),
    "Crossbows": frozenset({"crossbow", "two_hand_weapon", "weapon"}),
    "Quarterstaves": frozenset({"warstaff", "staff", "two_hand_weapon", "weapon"}),
    "Staves": frozenset({"staff", "two_hand_weapon", "weapon"}),
    "Wands": frozenset({"wand", "one_hand_weapon", "weapon"}),
    "Sceptres": frozenset({"sceptre", "one_hand_weapon", "weapon"}),
    "Daggers": frozenset({"dagger", "one_hand_weapon", "weapon"}),
    "Claws": frozenset({"claw", "one_hand_weapon", "weapon"}),
    "Flails": frozenset({"flail", "one_hand_weapon", "weapon"}),
    "Spears": frozenset({"spear", "one_hand_weapon", "weapon"}),
    "Talismans": frozenset({"talisman", "two_hand_weapon", "weapon"}),
    "One Hand Swords": frozenset({"sword", "one_hand_weapon", "weapon"}),
    "Two Hand Swords": frozenset({"sword", "two_hand_weapon", "weapon"}),
    "One Hand Axes": frozenset({"axe", "one_hand_weapon", "weapon"}),
    "Two Hand Axes": frozenset({"axe", "two_hand_weapon", "weapon"}),
    "One Hand Maces": frozenset({"mace", "one_hand_weapon", "weapon"}),
    "Two Hand Maces": frozenset({"mace", "two_hand_weapon", "weapon"}),
}

_ITEM_CLASS_TO_ESSENCE_SLOTS: dict[str, frozenset[str]] = {
    "Body Armours": frozenset({"Body Armour"}),
    "Helmets": frozenset({"Helmet"}),
    "Gloves": frozenset({"Gloves"}),
    "Boots": frozenset({"Boots"}),
    "Amulets": frozenset({"Amulet"}),
    "Rings": frozenset({"Ring"}),
    "Belts": frozenset({"Belt"}),
    "Quivers": frozenset({"Quiver"}),
    "Foci": frozenset({"Focus"}),
    "Bucklers": frozenset({"Buckler"}),
    "Quarterstaves": frozenset({"Warstaff", "Staff"}),
    "Staves": frozenset({"Staff"}),
    "Wands": frozenset({"Wand"}),
    "Sceptres": frozenset({"Sceptre"}),
    "Bows": frozenset({"Bow"}),
    "Crossbows": frozenset({"Crossbow"}),
    "Daggers": frozenset({"Dagger"}),
    "Flails": frozenset({"Flail"}),
    "Spears": frozenset({"Spear"}),
    "Talismans": frozenset({"Talisman"}),
    "One Hand Swords": frozenset({"One Hand Sword"}),
    "Two Hand Swords": frozenset({"Two Hand Sword"}),
    "One Hand Axes": frozenset({"One Hand Axe"}),
    "Two Hand Axes": frozenset({"Two Hand Axe"}),
    "One Hand Maces": frozenset({"One Hand Mace"}),
    "Two Hand Maces": frozenset({"Two Hand Mace"}),
}

_SHIELD_SUBSLOT_TO_ESSENCE: dict[str, str] = {
    "tower shield": "TowerShield",
    "targe": "Targe",
    "crest shield": "CrestShield",
}

_FLASK_CHARM_SLOT_MAP: dict[str, tuple[str, str, frozenset[str]]] = {
    "lifeflask": ("Life Flasks", "flask_mods", frozenset({"life_flask", "default"})),
    "manaflask": ("Mana Flasks", "flask_mods", frozenset({"mana_flask", "default"})),
    "charm": ("Charms", "charm_mods", frozenset({"utility_flask", "default"})),
}


@functools.lru_cache(maxsize=1)
def _load_special_mods_1_0_cached() -> Mapping[str, Any]:
    if not _SPECIAL_MODS_JSON_PATH.is_file():
        return {}
    raw = json.loads(_SPECIAL_MODS_JSON_PATH.read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping):
        return {}
    cleaned = dict(raw)
    for pool_key in ("desecrated_mods", "flask_mods", "charm_mods", "corrupted_implicits"):
        pool = cleaned.get(pool_key)
        if isinstance(pool, list):
            new_pool: list[Any] = []
            for e in pool:
                if isinstance(e, Mapping) and e.get("spawnable") is False:
                    continue
                if isinstance(e, dict):
                    e = dict(e)
                    wks = e.get("weight_key") or ()
                    wvs = e.get("weight_val") or ()
                    pairs: list[tuple[str, bool]] = []
                    pos_keys: set[str] = set()
                    all_positive = True
                    for wk, wv in zip(wks, wvs, strict=False):
                        wk_low = str(wk).strip().lower()
                        try:
                            is_pos = bool(float(wv) > 0.0)
                        except (TypeError, ValueError):
                            is_pos = False
                        pairs.append((wk_low, is_pos))
                        if is_pos:
                            pos_keys.add(wk_low)
                        else:
                            all_positive = False
                    if all_positive:
                        e["_pos_weight_keys"] = frozenset(pos_keys)
                    else:
                        e["_weight_pairs"] = tuple(pairs)
                new_pool.append(e)
            cleaned[pool_key] = new_pool
    return cleaned


def load_special_mods_1_0() -> dict[str, Any]:
    """Load and cache ``data/poe2db_1.0/special_mods_1.0.json`` (returns a defensive copy; ``{}`` if missing)."""
    return copy.deepcopy(dict(_load_special_mods_1_0_cached()))


_DEFAULT_LOAD_SPECIAL_MODS = load_special_mods_1_0


def _load_special_mods_1_0_ro() -> Mapping[str, Any]:
    """Read-only access to special mods that honors monkeypatches to ``load_special_mods_1_0``."""
    if load_special_mods_1_0 is not _DEFAULT_LOAD_SPECIAL_MODS:
        return load_special_mods_1_0()
    return _load_special_mods_1_0_cached()


def _weight_keys_for_base(base_def: im.BaseItemDef) -> frozenset[str]:
    cls = base_def.item_class
    keys = set(_ITEM_CLASS_TO_WEIGHT_KEYS.get(cls, frozenset()))
    if cls in _ARMOUR_DEF_TAG_CLASSES or cls == "Shields":
        tag = _armour_defence_tag(base_def)
        if tag:
            keys.add(f"{tag}_armour")
    if cls == "Jewels":
        bname = base_def.base_name.lower()
        if "ruby" in bname:
            keys.add("strjewel")
        elif "emerald" in bname:
            keys.add("dexjewel")
        elif "sapphire" in bname:
            keys.add("intjewel")
    return frozenset(keys)


def _essence_slots_for_base(base_def: im.BaseItemDef) -> frozenset[str]:
    cls = base_def.item_class
    if cls == "Shields":
        sub = _shield_subslot_keys(base_def)
        mapped = {_SHIELD_SUBSLOT_TO_ESSENCE[k] for k in sub if k in _SHIELD_SUBSLOT_TO_ESSENCE}
        return frozenset(mapped) if mapped else frozenset({"TowerShield", "Targe", "CrestShield"})
    return _ITEM_CLASS_TO_ESSENCE_SLOTS.get(cls, frozenset())


def _entry_matches_weight_keys(entry: Mapping[str, Any], allowed_keys: frozenset[str]) -> bool:
    pos_keys = entry.get("_pos_weight_keys")
    if pos_keys is not None:
        return not pos_keys.isdisjoint(allowed_keys)
    pairs = entry.get("_weight_pairs")
    if pairs is not None:
        for wk, is_pos in pairs:
            if wk in allowed_keys:
                return is_pos
        return False
    wks = entry.get("weight_key") or ()
    wvs = entry.get("weight_val") or ()
    for wk, wv in zip(wks, wvs, strict=False):
        if str(wk).strip().lower() in allowed_keys:
            try:
                return bool(float(wv) > 0.0)
            except (TypeError, ValueError):
                return False
    return False


_RE_FC_CHARGES_GAINED = re.compile(r"^(\d+(?:\.\d+)?)% increased Charges gained$")
_RE_FC_INC_LIFE_MANA_REC = re.compile(r"^(\d+(?:\.\d+)?)% increased (Life|Mana) Recovered$")
_RE_FC_REMOVES_OTHER = re.compile(r"^Removes (\d+(?:\.\d+)?)% of (Life|Mana) Recovered from (Mana|Life) when used$")
_RE_FC_MORE_LOW_POOL = re.compile(r"^(\d+(?:\.\d+)?)% more Recovery if used while on Low (Life|Mana)$")
_RE_FC_PARTIAL_INSTANT = re.compile(r"^(\d+(?:\.\d+)?)% of Recovery applied Instantly$")
_RE_FC_MINION_REC = re.compile(r"^Grants (\d+(?:\.\d+)?)% of Life Recovery to Minions$")
_RE_FC_CHARM_RECOVER_ON_USE = re.compile(r"^Recover (\d+(?:\.\d+)?) (Life|Mana) when Used$")
_RE_FC_CHARM_GUARD = re.compile(r"^Also grants (\d+(?:\.\d+)?) Guard$")


def _parse_flask_charm_mod_line(rendered: str, glob: dict[str, float]) -> bool:
    """Parse PoE2 1.0 Magic Flask & Charm lines not yet recognized by ``item_model.parse_mod_line``."""
    s = rendered.strip()
    if m := _RE_FC_CHARGES_GAINED.fullmatch(s):
        glob["flask_charges_gained_inc"] = glob.get("flask_charges_gained_inc", 0.0) + float(m.group(1))
        return True
    if m := _RE_FC_INC_LIFE_MANA_REC.fullmatch(s):
        key = "flask_life_rec_inc" if m.group(2) == "Life" else "flask_mana_rec_inc"
        glob[key] = glob.get(key, 0.0) + float(m.group(1))
        return True
    if m := _RE_FC_REMOVES_OTHER.fullmatch(s):
        key = "flask_removes_life_as_mana_pct" if m.group(2) == "Life" else "flask_removes_mana_as_life_pct"
        glob[key] = glob.get(key, 0.0) + float(m.group(1))
        return True
    if m := _RE_FC_MORE_LOW_POOL.fullmatch(s):
        key = "flask_more_recovery_low_life_pct" if m.group(2) == "Life" else "flask_more_recovery_low_mana_pct"
        glob[key] = glob.get(key, 0.0) + float(m.group(1))
        return True
    if m := _RE_FC_PARTIAL_INSTANT.fullmatch(s):
        glob["instant_flask_recovery_pct"] = glob.get("instant_flask_recovery_pct", 0.0) + float(m.group(1))
        return True
    if m := _RE_FC_MINION_REC.fullmatch(s):
        glob["flask_minion_recovery_pct"] = glob.get("flask_minion_recovery_pct", 0.0) + float(m.group(1))
        return True
    if m := _RE_FC_CHARM_RECOVER_ON_USE.fullmatch(s):
        key = "charm_life_on_use" if m.group(2) == "Life" else "charm_mana_on_use"
        glob[key] = glob.get(key, 0.0) + float(m.group(1))
        return True
    if m := _RE_FC_CHARM_GUARD.fullmatch(s):
        glob["charm_guard_on_use"] = glob.get("charm_guard_on_use", 0.0) + float(m.group(1))
        return True
    return False


def _parse_special_mod_lines(
    raw_lines: Sequence[str],
    is_weapon: bool,
    is_armour: bool,
    *,
    allow_flask_charm: bool = False,
) -> tuple[tuple[str, ...], dict[str, float], dict[str, float]] | None:
    rendered_lines: list[str] = []
    loc: dict[str, float] = {}
    glob: dict[str, float] = {}
    for raw_ln in raw_lines:
        rendered = _render_implicit_midroll(str(raw_ln).strip())
        if not rendered:
            continue
        before_loc = dict(loc)
        before_glob = dict(glob)
        if allow_flask_charm:
            try:
                cat._parse_unified_mod_line(rendered, is_weapon, is_armour, loc, glob)
            except ValueError:
                if not _parse_flask_charm_mod_line(rendered, glob):
                    return None
        else:
            try:
                im.parse_mod_line(rendered, is_weapon, is_armour, loc, glob)
            except ValueError:
                return None
        if loc == before_loc and glob == before_glob:
            return None
        rendered_lines.append(rendered)
    if not rendered_lines or (not loc and not glob):
        return None
    return (tuple(rendered_lines), loc, glob)


def _score_affix_obj(
    aff: im.ValidatedAffix,
    is_weapon: bool,
    is_armour: bool,
    eff_w: Mapping[str, float],
    sctx: _ScorerCtx,
) -> float:
    loc: dict[str, float] = {}
    glob: dict[str, float] = {}
    for ln in str(aff.text).splitlines():
        try:
            im.parse_mod_line(ln.strip(), is_weapon, is_armour, loc, glob)
        except ValueError:
            continue
    return _score_with_ctx(loc, glob, eff_w, sctx)


def _build_rare_with_replaced_affix(
    item: im.LiteralItem,
    base_def: im.BaseItemDef,
    new_aff: im.ValidatedAffix,
    is_weapon: bool,
    is_armour: bool,
    eff_w: Mapping[str, float],
    sctx: _ScorerCtx,
    *,
    replace_existing_desecrated: bool = False,
    max_mods: int | None = None,
) -> im.LiteralItem | None:
    affixes = list(item.affixes)
    new_fams = set(im.canonicalize_mod_families(new_aff.families))

    if replace_existing_desecrated:
        des_indices = [i for i, a in enumerate(affixes) if bool(getattr(a, "is_desecrated", False))]
        if des_indices:
            affixes = [a for i, a in enumerate(affixes) if i != des_indices[0]]

    def _fam_conflict(excl_idx: int = -1) -> bool:
        return any(
            (set(im.canonicalize_mod_families(a.families)) & new_fams) for i, a in enumerate(affixes) if i != excl_idx
        )

    same_side = [i for i, a in enumerate(affixes) if a.gen == new_aff.gen]
    if len(same_side) >= 3:
        # Replace the weakest same-side affix (never displace an existing desecrated affix with an essence).
        eligible = [
            i for i in same_side if replace_existing_desecrated or not bool(getattr(affixes[i], "is_desecrated", False))
        ]
        if not eligible:
            return None
        weakest_idx = min(eligible, key=lambda i: _score_affix_obj(affixes[i], is_weapon, is_armour, eff_w, sctx))
        if _fam_conflict(weakest_idx):
            return None
        affixes[weakest_idx] = new_aff
    elif max_mods is not None and len(affixes) >= max_mods:
        # Respect the tier's total explicit mod cap by replacing the weakest eligible affix.
        eligible = [
            i
            for i in range(len(affixes))
            if replace_existing_desecrated or not bool(getattr(affixes[i], "is_desecrated", False))
        ]
        if not eligible:
            return None
        weakest_idx = min(eligible, key=lambda i: _score_affix_obj(affixes[i], is_weapon, is_armour, eff_w, sctx))
        if _fam_conflict(weakest_idx):
            return None
        affixes[weakest_idx] = new_aff
    else:
        if _fam_conflict():
            return None
        affixes.append(new_aff)

    p_cnt = sum(1 for a in affixes if a.gen == "P")
    s_cnt = sum(1 for a in affixes if a.gen == "S")
    if p_cnt > 3 or s_cnt > 3:
        return None

    trial = _clone_item(item)
    trial.affixes = affixes
    try:
        finalized = cat.finalize_unified_item(trial, base_def=base_def)
    except (ValueError, KeyError, RuntimeError, TypeError):
        return None
    return finalized


def _effective_slot_budget_cap(tier: str, remaining_budget_div: float | None) -> float | None:
    """Return effective per-slot Divine cap combining ``remaining_budget_div`` and ``TIER_PER_SLOT_DIV_CAP``."""
    tier_cap = rp.TIER_PER_SLOT_DIV_CAP.get(str(tier))
    if remaining_budget_div is None:
        return None if tier_cap is None else float(tier_cap)
    rem = float(remaining_budget_div)
    if tier_cap is None:
        return rem
    return min(rem, float(tier_cap))


def _item_is_modifiable(item: im.LiteralItem) -> bool:
    """True when an item is neither corrupted (incl. legacy/implicits), sanctified, nor unmodifiable."""
    return not (
        bool(getattr(item, "is_corrupted", False))
        or bool(getattr(item, "corrupted", False))
        or bool(getattr(item, "corrupted_implicit_lines", ()))
        or bool(getattr(item, "is_sanctified", False))
        or float((getattr(item, "computed_global", None) or {}).get("unmodifiable", 0.0) or 0.0) > 0.0
    )


def synthesize_desecrated_upgrade(
    slot: str,
    item: im.LiteralItem,
    stage: StageSpec,
    stat_weights: Mapping[str, float],
    *,
    constraint_shadows: Mapping[str, float] = {},
    remaining_budget_div: float | None = None,
    top_k: int = 3,
) -> list[im.LiteralItem]:
    """Return top ``top_k`` distinct Desecrated-affix upgrades for a Rare item, gated by ``roll_policy``."""
    if item.rarity != "Rare" or top_k <= 0 or not _item_is_modifiable(item):
        return []
    base_def = _lookup_base_def(item.base_name)
    if base_def is None:
        return []
    table_name = mod_table_for_base(slot, base_def)
    if table_name is None:
        return []

    tier = str(stage.tier)
    eff_cap = _effective_slot_budget_cap(tier, remaining_budget_div)
    des_stub = im.ValidatedAffix(
        table=table_name,
        mod_name="__desecrated_probe__",
        gen="P",
        level=1,
        families=("__desecrated_probe__",),
        values=(),
        text="",
        is_desecrated=True,
    )
    if rp.validate_desecrated_affix_policy(tier, [des_stub]):
        return []

    special = _load_special_mods_1_0_ro()
    des_mods = special.get("desecrated_mods")
    if not isinstance(des_mods, Sequence):
        return []

    allowed_keys = _weight_keys_for_base(base_def)
    if not allowed_keys:
        return []
    is_weapon = base_def.item_class in im.WEAPON_CLASSES
    is_armour = base_def.item_class in im.ARMOUR_CLASSES or base_def.item_class == "Bucklers"
    stage_attr_bud = rp.stage_generic_rare_attr_budget(int(stage.stage_num), tier)
    allow_attrs = (not is_weapon) and (stage_attr_bud is None or stage_attr_bud > 0)
    eff_w = _effective_weights(stat_weights, constraint_shadows, "balanced")
    sctx = _build_scorer_ctx(eff_w, base_def, item.quality)

    best_by_text: dict[str, tuple[float, str, int, Mapping[str, Any]]] = {}
    for entry in des_mods:
        if not isinstance(entry, Mapping):
            continue
        if entry.get("spawnable") is False:
            continue
        aff_side = str(entry.get("affix") or "").strip()
        if aff_side not in ("Prefix", "Suffix"):
            continue
        lv = int(entry.get("level", 1) or 1)
        if lv > int(stage.ilvl_cap):
            continue
        if not _entry_matches_weight_keys(entry, allowed_keys):
            continue
        parsed = _parse_special_mod_lines(entry.get("lines") or (), is_weapon, is_armour)
        if parsed is None:
            continue
        rendered_lines, loc, glob = parsed
        text = "\n".join(rendered_lines)
        sc = _score_with_ctx(loc, glob, eff_w, sctx)
        if sc <= 0.0:
            continue
        prev = best_by_text.get(text)
        if prev is None or sc > prev[0]:
            best_by_text[text] = (sc, text, lv, entry)

    candidates = sorted(best_by_text.values(), key=lambda x: (x[0], x[1]), reverse=True)
    max_mods = rp.RARE_WEAPON_MAX_MODS[tier] if is_weapon else rp.RARE_MAX_MODS[tier]
    accepted: list[im.LiteralItem] = []
    for _sc, text, lv, entry in candidates:
        aff_side = str(entry.get("affix") or "").strip()
        gen = "P" if aff_side == "Prefix" else "S"
        group = str(entry.get("group") or entry.get("id") or text)
        rolled_vals = _midroll_values_for_lines(entry.get("lines") or ())
        mod_id_des = str(entry.get("id") or group)
        canon_fams = im.canonicalize_mod_families((group,))
        new_aff = im.ValidatedAffix(
            table=table_name,
            mod_name=mod_id_des,
            gen=gen,
            level=lv,
            families=canon_fams,
            values=rolled_vals,
            text=text,
            affix_tier=1,
            is_desecrated=True,
            tags=im.resolve_affix_tags(table_name, mod_id_des, text, mod_families=canon_fams),
        )
        upgraded = _build_rare_with_replaced_affix(
            item,
            base_def,
            new_aff,
            is_weapon,
            is_armour,
            eff_w,
            sctx,
            replace_existing_desecrated=True,
            max_mods=max_mods,
        )
        if upgraded is None:
            continue
        if rp.validate_desecrated_affix_policy(tier, upgraded.affixes):
            continue
        special_idxs = [
            i
            for i, a in enumerate(upgraded.affixes)
            if getattr(a, "is_desecrated", False) or getattr(a, "is_essence", False)
        ]
        if rp.validate_rare_item_policy(
            tier,
            slot=slot,
            item_name=upgraded.name,
            explicit_lines=upgraded.all_explicit_lines(),
            affix_tiers=[a.affix_tier for a in upgraded.affixes],
            special_affix_indices=special_idxs,
            fail_closed_missing_ranges=False,
            stage_num=int(stage.stage_num),
            allow_generic_attrs=allow_attrs,
        ):
            continue
        if eff_cap is not None:
            cost_div, _ = econ.estimate_rare_item_cost_div(upgraded, tier)
            if cost_div > eff_cap + 1e-6:
                continue
        accepted.append(upgraded)
        if len(accepted) >= int(top_k):
            break

    return accepted


def synthesize_essence_upgrade(
    slot: str,
    item: im.LiteralItem,
    stage: StageSpec,
    stat_weights: Mapping[str, float],
    *,
    constraint_shadows: Mapping[str, float] = {},
    remaining_budget_div: float | None = None,
    top_k: int = 3,
) -> list[im.LiteralItem]:
    """Return top ``top_k`` distinct Essence-affix upgrades for a Rare item, gated by ``roll_policy``."""
    if item.rarity != "Rare" or top_k <= 0 or not _item_is_modifiable(item):
        return []
    base_def = _lookup_base_def(item.base_name)
    if base_def is None:
        return []
    table_name = mod_table_for_base(slot, base_def)
    if table_name is None:
        return []

    tier = str(stage.tier)
    eff_cap = _effective_slot_budget_cap(tier, remaining_budget_div)
    special = _load_special_mods_1_0_ro()
    essences = special.get("essences")
    if not isinstance(essences, Sequence):
        return []

    allowed_slots = _essence_slots_for_base(base_def)
    if not allowed_slots:
        return []
    is_weapon = base_def.item_class in im.WEAPON_CLASSES
    is_armour = base_def.item_class in im.ARMOUR_CLASSES or base_def.item_class == "Bucklers"
    stage_attr_bud = rp.stage_generic_rare_attr_budget(int(stage.stage_num), tier)
    allow_attrs = (not is_weapon) and (stage_attr_bud is None or stage_attr_bud > 0)
    eff_w = _effective_weights(stat_weights, constraint_shadows, "balanced")
    sctx = _build_scorer_ctx(eff_w, base_def, item.quality)

    best_by_text: dict[str, tuple[float, str, int, Mapping[str, Any]]] = {}
    for ess in essences:
        if not isinstance(ess, Mapping):
            continue
        tier_class = str(ess.get("tier_class") or "").strip()
        if rp.validate_essence_policy(tier, tier_class):
            continue
        tier_lv = int(ess.get("tier_level", 1) or 1)
        for sm in ess.get("slot_mods") or ():
            if not isinstance(sm, Mapping):
                continue
            if not sm.get("resolved", False):
                continue
            if str(sm.get("slot") or "").strip() not in allowed_slots:
                continue
            aff_side = str(sm.get("affix") or "").strip()
            if aff_side not in ("Prefix", "Suffix"):
                continue
            parsed = _parse_special_mod_lines(sm.get("lines") or (), is_weapon, is_armour)
            if parsed is None:
                continue
            rendered_lines, loc, glob = parsed
            text = "\n".join(rendered_lines)
            sc = _score_with_ctx(loc, glob, eff_w, sctx)
            if sc <= 0.0:
                continue
            prev = best_by_text.get(text)
            if prev is None or sc > prev[0]:
                best_by_text[text] = (sc, text, tier_lv, sm)

    candidates = sorted(best_by_text.values(), key=lambda x: (x[0], x[1]), reverse=True)
    max_mods = rp.RARE_WEAPON_MAX_MODS[tier] if is_weapon else rp.RARE_MAX_MODS[tier]
    accepted: list[im.LiteralItem] = []
    for _sc, text, tier_lv, sm in candidates:
        aff_side = str(sm.get("affix") or "").strip()
        gen = "P" if aff_side == "Prefix" else "S"
        group = str(sm.get("group") or sm.get("mod_id") or text)
        rolled_vals = _midroll_values_for_lines(sm.get("lines") or ())
        mod_id_ess = str(sm.get("mod_id") or group)
        canon_fams = im.canonicalize_mod_families((group,))
        new_aff = im.ValidatedAffix(
            table=table_name,
            mod_name=mod_id_ess,
            gen=gen,
            level=min(int(stage.ilvl_cap), max(1, tier_lv)),
            families=canon_fams,
            values=rolled_vals,
            text=text,
            affix_tier=1,
            is_essence=True,
            tags=im.resolve_affix_tags(table_name, mod_id_ess, text, mod_families=canon_fams),
        )
        upgraded = _build_rare_with_replaced_affix(
            item,
            base_def,
            new_aff,
            is_weapon,
            is_armour,
            eff_w,
            sctx,
            replace_existing_desecrated=False,
            max_mods=max_mods,
        )
        if upgraded is None:
            continue
        if rp.validate_desecrated_affix_policy(tier, upgraded.affixes):
            continue
        special_idxs = [
            i
            for i, a in enumerate(upgraded.affixes)
            if getattr(a, "is_desecrated", False) or getattr(a, "is_essence", False)
        ]
        if rp.validate_rare_item_policy(
            tier,
            slot=slot,
            item_name=upgraded.name,
            explicit_lines=upgraded.all_explicit_lines(),
            affix_tiers=[a.affix_tier for a in upgraded.affixes],
            special_affix_indices=special_idxs,
            fail_closed_missing_ranges=False,
            stage_num=int(stage.stage_num),
            allow_generic_attrs=allow_attrs,
        ):
            continue
        if eff_cap is not None:
            cost_div, _ = econ.estimate_rare_item_cost_div(upgraded, tier)
            if cost_div > eff_cap + 1e-6:
                continue
        accepted.append(upgraded)
        if len(accepted) >= int(top_k):
            break

    return accepted


_SOCKETABLE_CORRUPT_SLOTS: frozenset[str] = frozenset(
    {
        "weapon1",
        "weapon2",
        "weapon3",
        "offhand1",
        "offhand2",
        "offhand3",
        "bodyarmour1",
        "bodyarmour",
        "helm1",
        "helm",
        "helmet",
        "gloves1",
        "gloves",
        "boots1",
        "boots",
    }
)


def synthesize_corrupted_implicit_upgrade(
    slot: str,
    item: im.LiteralItem,
    stage: StageSpec,
    stat_weights: Mapping[str, float],
    *,
    constraint_shadows: Mapping[str, float] = {},
    remaining_budget_div: float | None = None,
    top_k: int = 3,
) -> list[im.LiteralItem]:
    """Return top ``top_k`` distinct corrupted-implicit (and Chase ``+1`` socket) upgrades, never corrupting Flask/Charm/Sanctified."""
    if top_k <= 0 or not _item_is_modifiable(item):
        return []
    base_def = _lookup_base_def(item.base_name)
    if base_def is None:
        return []
    tier = str(stage.tier)
    eff_cap = _effective_slot_budget_cap(tier, remaining_budget_div)
    ic = base_def.item_class
    is_sanctified = bool(getattr(item, "is_sanctified", False))
    if rp.validate_corruption_policy(tier, ic, True, is_sanctified, ()):
        return []

    special = _load_special_mods_1_0_ro()
    corrupted_implicits = special.get("corrupted_implicits")
    if not isinstance(corrupted_implicits, Sequence):
        corrupted_implicits = ()

    allowed_keys = _weight_keys_for_base(base_def)
    is_weapon = ic in im.WEAPON_CLASSES
    is_armour = ic in im.ARMOUR_CLASSES or ic == "Bucklers"
    eff_w = _effective_weights(stat_weights, constraint_shadows, "balanced")
    sctx = _build_scorer_ctx(eff_w, base_def, item.quality)

    pool_entries: list[tuple[Mapping[str, Any], bool]] = [
        (entry, False) for entry in corrupted_implicits if isinstance(entry, Mapping)
    ]
    if stage.allow_corrupt_gem_21 or tier == "chase":
        upgraded_implicits = special.get("upgraded_corrupted_implicits")
        if isinstance(upgraded_implicits, Sequence):
            pool_entries.extend((entry, True) for entry in upgraded_implicits if isinstance(entry, Mapping))

    best_by_text: dict[str, tuple[float, str, bool]] = {}
    if allowed_keys:
        for entry, is_upgraded in pool_entries:
            if entry.get("spawnable") is False:
                continue
            lv = int(entry.get("level", 1) or 1)
            if lv > int(stage.ilvl_cap):
                continue
            if not _entry_matches_weight_keys(entry, allowed_keys):
                continue
            parsed = _parse_special_mod_lines(entry.get("lines") or (), is_weapon, is_armour)
            if parsed is None:
                continue
            rendered_lines, loc, glob = parsed
            line = "\n".join(rendered_lines)
            sc = _score_with_ctx(loc, glob, eff_w, sctx)
            if sc <= 0.0:
                continue
            prev = best_by_text.get(line)
            if prev is None or sc > prev[0] or (sc == prev[0] and prev[2] and not is_upgraded):
                best_by_text[line] = (sc, line, is_upgraded)

    candidates = sorted(best_by_text.values(), key=lambda x: (x[0], not x[2], x[1]), reverse=True)
    base_cost: float | None = None

    def _get_base_cost() -> float:
        nonlocal base_cost
        if base_cost is None:
            if item.rarity == "Unique":
                base_cost, _ = econ.estimate_unique_item_cost_div(item, tier)
            else:
                base_cost, _ = econ.estimate_rare_item_cost_div(item, tier)
        return base_cost

    def _finalize_corrupt_cand(cand_it: im.LiteralItem) -> im.LiteralItem | None:
        saved_meta = {
            k: v for k, v in item.computed_global.items() if k.startswith("_") or k in _PRESERVE_SOCKET_META_KEYS
        }
        deferred_unique_lines: list[str] = []
        if cand_it.rarity == "Unique" and cand_it.unique_lines:
            is_wpn_c = bool(base_def.item_class in im.WEAPON_CLASSES)
            is_arm_c = bool(base_def.item_class in im.ARMOUR_CLASSES or base_def.item_class == "Bucklers")
            safe_u_lines: list[str] = []
            for ln in cand_it.unique_lines:
                s_ln = str(ln).strip()
                if not s_ln:
                    continue
                try:
                    cat._parse_unified_mod_line(s_ln, is_wpn_c, is_arm_c, {}, {})
                    safe_u_lines.append(s_ln)
                except ValueError:
                    deferred_unique_lines.append(s_ln)
            cand_it.unique_lines = safe_u_lines
        try:
            fin_it = cat.finalize_unified_item(cand_it, base_def=base_def)
        except (ValueError, KeyError, RuntimeError, TypeError):
            return None
        if deferred_unique_lines:
            fin_it.unique_lines.extend(deferred_unique_lines)
        for k, v in saved_meta.items():
            if k.startswith("_") or k not in fin_it.computed_global or k in _FORCE_PRESERVE_SOCKET_META_KEYS:
                fin_it.computed_global[k] = v
        if float(item.computed_global.get("way_of_the_stonefist_variant", 0.0) or 0.0) > 0.0:
            for _wkey in ("global_flat_ev", "global_flat_es"):
                if _wkey in item.computed_global and _wkey not in fin_it.computed_global:
                    fin_it.computed_global[_wkey] = item.computed_global[_wkey]
        if fin_it.computed_global.get("no_attr_requirements", 0.0) > 0.0:
            fin_it.req_str = 0
            fin_it.req_dex = 0
            fin_it.req_int = 0
        return fin_it

    # In Chase, also build a clean (+1 extra rune socket, is_corrupted=True) candidate for socketable slots.
    extra_sock_cand: im.LiteralItem | None = None
    if (stage.allow_corrupt_gem_21 or tier == "chase") and str(slot or "").strip().lower() in _SOCKETABLE_CORRUPT_SLOTS:
        ov = int(item.computed_global.get("augment_socket_override", 0.0) or 0.0)
        caps = val.get_augment_socket_caps(
            ic,
            slot,
            explicit_socket_override=ov if ov > 0 else None,
            base_name=item.base_name,
            is_bejewelled=(float((item.computed_global or {}).get("bejewelled", 0.0) or 0.0) > 0.0),
        )
        if (
            caps is not None
            and caps[1] > caps[0]
            and not rp.validate_corruption_policy(tier, ic, True, is_sanctified, ())
        ):
            tot_s = 0.0
            if eff_cap is not None or item.rarity == "Unique":
                tot_s, _added_s = econ.estimate_corrupted_item_cost_div(_get_base_cost(), ic, ("+1 additional socket",))
            if eff_cap is None or tot_s <= eff_cap + 1e-6:
                trial_augs_base = list(item.augments)
                cand_aug_lists: list[tuple[list[str], float]] = []
                if len(trial_augs_base) < int(caps[1]):
                    lim_idx = _augment_limit_ids_by_name()
                    used_lids = _used_limit_ids_excluding({slot: trial_augs_base}, "", -1, lim_idx)
                    scored_augs: list[tuple[float, float, str]] = []
                    for aug_e in _all_legal_augments_for_item_ro(slot, item, stage, used_limit_ids=used_lids):
                        aug_cost = _augment_unit_cost_div(aug_e["name"], tier)
                        if eff_cap is not None and tot_s + aug_cost > eff_cap + 1e-6:
                            continue
                        aug_sc = _score_with_ctx(
                            aug_e.get("local_stats") or {},
                            aug_e.get("global_stats") or {},
                            eff_w,
                            sctx,
                        )
                        if aug_sc <= 0.0:
                            continue
                        scored_augs.append((aug_sc, -aug_cost, aug_e["key"]))
                    scored_augs.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)
                    for _a_sc, neg_a_cost, a_key in scored_augs[:8]:
                        cand_augs = [*trial_augs_base, a_key]
                        if not val.validate_limited_augments(
                            [
                                val.ItemAugmentSpec(
                                    slot=slot,
                                    augments=tuple(cand_augs),
                                    item_class=ic,
                                    max_sockets=int(caps[1]),
                                    allow_socket_override=ov > 0,
                                )
                            ]
                        ):
                            cand_aug_lists.append((cand_augs, -neg_a_cost))
                cand_aug_lists.append((trial_augs_base, 0.0))
                for aug_list, _aug_cost in cand_aug_lists:
                    trial_sock = _clone_item(item)
                    trial_sock.augments = list(aug_list)
                    trial_sock.is_corrupted = True
                    trial_sock.corrupted = True
                    trial_sock.corrupted_implicit_lines = ()
                    trial_sock.computed_global["corrupted_extra_socket"] = 1.0
                    if "corrupted_extra_socket" not in str(trial_sock.notes or ""):
                        trial_sock.notes = (f"{trial_sock.notes} [corrupted_extra_socket]").strip()
                    fin_sock = _finalize_corrupt_cand(trial_sock)
                    if fin_sock is None:
                        continue
                    fin_sock.is_corrupted = True
                    fin_sock.corrupted = True
                    fin_sock.corrupted_implicit_lines = ()
                    fin_sock.computed_global["corrupted_extra_socket"] = 1.0
                    if fin_sock.rarity == "Unique":
                        fin_sock.computed_global["_unique_price_div"] = float(tot_s)
                        fin_sock.computed_global["_unique_price_includes_corrupt"] = 1.0
                        fin_sock.computed_global["_unique_has_vaal_extra_socket"] = 1.0
                    if "corrupted_extra_socket" not in str(fin_sock.notes or ""):
                        fin_sock.notes = (f"{fin_sock.notes} [corrupted_extra_socket]").strip()
                    if not val.validate_limited_augments(
                        [
                            val.ItemAugmentSpec(
                                slot=slot,
                                augments=tuple(fin_sock.augments),
                                item_class=ic,
                                max_sockets=int(caps[1]),
                                allow_socket_override=ov > 0,
                            )
                        ]
                    ):
                        extra_sock_cand = fin_sock
                        break

    implicit_limit = int(top_k) - 1 if (extra_sock_cand is not None and int(top_k) >= 2) else int(top_k)
    accepted: list[im.LiteralItem] = []
    for _sc, line, is_upgraded in candidates:
        if len(accepted) >= implicit_limit:
            break
        if rp.validate_corruption_policy(tier, ic, True, is_sanctified, (line,)):
            continue
        trial = _clone_item(item)
        trial.is_corrupted = True
        trial.corrupted = True
        trial.corrupted_implicit_lines = (line,)
        if is_upgraded and "upgraded_corrupted_implicit" not in str(trial.notes or ""):
            trial.notes = (f"{trial.notes} [upgraded_corrupted_implicit]").strip()
        finalized = _finalize_corrupt_cand(trial)
        if finalized is None:
            continue
        finalized.is_corrupted = True
        finalized.corrupted = True
        finalized.corrupted_implicit_lines = (line,)
        if is_upgraded and "upgraded_corrupted_implicit" not in str(finalized.notes or ""):
            finalized.notes = (f"{finalized.notes} [upgraded_corrupted_implicit]").strip()
        if eff_cap is not None or finalized.rarity == "Unique":
            # Gate on total post-corruption item cost consistent with `uniques_engine.py`.
            bc = _get_base_cost()
            total_cost, _added_cost = econ.estimate_corrupted_item_cost_div(bc, ic, (line,))
            if is_upgraded:
                total_cost = max(total_cost * 1.5, bc + 5.0)
            if eff_cap is not None and total_cost > eff_cap + 1e-6:
                continue
            if finalized.rarity == "Unique":
                finalized.computed_global["_unique_price_div"] = float(total_cost)
                finalized.computed_global["_unique_price_includes_corrupt"] = 1.0
        accepted.append(finalized)

    if extra_sock_cand is not None and len(accepted) < int(top_k):
        accepted.append(extra_sock_cand)

    return accepted


def _item_dedup_key(it: im.LiteralItem) -> tuple[str, tuple[str, ...], bool, tuple[str, ...]]:
    return (
        it.base_name,
        tuple(sorted(a.text for a in it.affixes)),
        bool(getattr(it, "is_corrupted", False) or getattr(it, "corrupted", False)),
        tuple(getattr(it, "corrupted_implicit_lines", ()) or ()),
    )


def synthesize_combined_special_upgrades(
    slot: str,
    item: im.LiteralItem,
    stage: StageSpec,
    stat_weights: Mapping[str, float],
    *,
    constraint_shadows: Mapping[str, float] = {},
    remaining_budget_div: float | None = None,
    top_k: int = 4,
) -> list[im.LiteralItem]:
    """Return top ``top_k`` budget-legal Desecrated, Essence, combined, and Corrupted crafts for a Rare item.

    Always applies Desecrated and Essence upgrades strictly BEFORE Corrupted outcomes so
    premature corruption never locks out Desecration or Essence crafts.
    """
    if item.rarity != "Rare" or top_k <= 0 or not _item_is_modifiable(item):
        return []
    base_def = _lookup_base_def(item.base_name)
    if base_def is None:
        return []
    tier = str(stage.tier)
    eff_cap = _effective_slot_budget_cap(tier, remaining_budget_div)
    is_weapon = base_def.item_class in im.WEAPON_CLASSES
    is_armour = base_def.item_class in im.ARMOUR_CLASSES or base_def.item_class == "Bucklers"
    stage_attr_bud = rp.stage_generic_rare_attr_budget(int(stage.stage_num), tier)
    allow_attrs = (not is_weapon) and (stage_attr_bud is None or stage_attr_bud > 0)
    eff_w = _effective_weights(stat_weights, constraint_shadows, "balanced")

    def _is_legal_and_affordable(cand: im.LiteralItem) -> tuple[bool, float]:
        if rp.validate_desecrated_affix_policy(tier, cand.affixes):
            return (False, 0.0)
        special_idxs = [
            i
            for i, a in enumerate(cand.affixes)
            if getattr(a, "is_desecrated", False) or getattr(a, "is_essence", False)
        ]
        if rp.validate_rare_item_policy(
            tier,
            slot=slot,
            item_name=cand.name,
            explicit_lines=cand.all_explicit_lines(),
            affix_tiers=[a.affix_tier for a in cand.affixes],
            special_affix_indices=special_idxs,
            fail_closed_missing_ranges=False,
            stage_num=int(stage.stage_num),
            allow_generic_attrs=allow_attrs,
        ):
            return (False, 0.0)
        if (getattr(cand, "is_corrupted", False) or getattr(cand, "corrupted_implicit_lines", ())) and (
            rp.validate_corruption_policy(
                tier,
                base_def.item_class,
                bool(getattr(cand, "is_corrupted", False)),
                bool(getattr(cand, "is_sanctified", False)),
                tuple(getattr(cand, "corrupted_implicit_lines", ()) or ()),
            )
        ):
            return (False, 0.0)
        cost_div, _ = econ.estimate_rare_item_cost_div(cand, tier)
        if eff_cap is not None:
            if getattr(cand, "is_corrupted", False) and (
                getattr(cand, "corrupted_implicit_lines", ())
                or cand.computed_global.get("corrupted_extra_socket", 0.0) > 0.0
            ):
                # Evaluate post-corruption base_cost from the non-corrupted parent carrying cand's
                # Desecrated/Essence affixes rather than the unmodified original item.
                _parent_no_corr = dataclasses.replace(
                    cand,
                    corrupted=False,
                    is_corrupted=False,
                    corrupted_implicit_lines=(),
                )
                if "corrupted_extra_socket" in _parent_no_corr.computed_global:
                    _parent_cg = dict(_parent_no_corr.computed_global)
                    _parent_cg.pop("corrupted_extra_socket", None)
                    _parent_no_corr = dataclasses.replace(_parent_no_corr, computed_global=_parent_cg)
                base_cost, _ = econ.estimate_rare_item_cost_div(_parent_no_corr, tier)
                c_lines = tuple(getattr(cand, "corrupted_implicit_lines", ()) or ())
                if not c_lines:
                    c_lines = ("+1 additional socket",)
                tot_c, _added_c = econ.estimate_corrupted_item_cost_div(
                    base_cost,
                    base_def.item_class,
                    c_lines,
                )
                if "upgraded_corrupted_implicit" in str(getattr(cand, "notes", "") or ""):
                    tot_c = max(tot_c * 1.5, base_cost + 5.0)
                if tot_c > eff_cap + 1e-6:
                    return (False, cost_div)
            elif cost_div > eff_cap + 1e-6:
                return (False, cost_div)
        return (True, cost_div)

    seen: set[tuple[str, tuple[str, ...], bool, tuple[str, ...]]] = set()
    scored: list[tuple[float, float, im.LiteralItem]] = []

    def _add(cand: im.LiteralItem) -> None:
        key = _item_dedup_key(cand)
        if key in seen:
            return
        ok, cost_div = _is_legal_and_affordable(cand)
        if not ok:
            return
        seen.add(key)
        sc = _score_finalized_item(cand, base_def, eff_w, is_weapon, is_armour)
        scored.append((sc, -cost_div, cand))

    # 1. Desecrated alone
    des_list = synthesize_desecrated_upgrade(
        slot,
        item,
        stage,
        stat_weights,
        constraint_shadows=constraint_shadows,
        remaining_budget_div=remaining_budget_div,
        top_k=2,
    )
    for d_it in des_list:
        _add(d_it)

    # 2. Essence alone
    ess_list = synthesize_essence_upgrade(
        slot,
        item,
        stage,
        stat_weights,
        constraint_shadows=constraint_shadows,
        remaining_budget_div=remaining_budget_div,
        top_k=2,
    )
    for e_it in ess_list:
        _add(e_it)

    # 3. Desecrated + Essence together
    combo_list: list[im.LiteralItem] = []
    for d_it in des_list[:2]:
        nested = synthesize_essence_upgrade(
            slot,
            d_it,
            stage,
            stat_weights,
            constraint_shadows=constraint_shadows,
            remaining_budget_div=remaining_budget_div,
            top_k=2,
        )
        for de_it in nested:
            combo_list.append(de_it)
            _add(de_it)

    # 4. Corrupted implicit on top of base item and top Desecrated/Essence/combo candidates
    corr_parents: list[im.LiteralItem] = [item]
    if combo_list:
        combo_list.sort(
            key=lambda it: _score_finalized_item(it, base_def, eff_w, is_weapon, is_armour),
            reverse=True,
        )
        corr_parents.append(combo_list[0])
    if des_list:
        corr_parents.append(des_list[0])
    if ess_list:
        corr_parents.append(ess_list[0])

    for parent in corr_parents:
        for c_it in synthesize_corrupted_implicit_upgrade(
            slot,
            parent,
            stage,
            stat_weights,
            constraint_shadows=constraint_shadows,
            remaining_budget_div=remaining_budget_div,
            top_k=3,
        ):
            _add(c_it)

    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return [it for _, _, it in scored[: int(top_k)]]


def _prune_rare_to_budget_blood(
    slot: str,
    cur: im.LiteralItem,
    base_def: im.BaseItemDef,
    stage: StageSpec,
    eff_w: Mapping[str, float],
    sctx: _ScorerCtx,
    pool_by_gen: dict[str, tuple[dict[str, Any], ...]],
    target_cap: float,
    *,
    is_weapon: bool,
    is_armour: bool,
    allow_generic_attrs: bool,
) -> tuple[bool, tuple[im.LiteralItem, float] | None]:
    """Run native Blood greedy rare pruning for supported items.

    Returns ``(handled, result)`` where ``handled=False`` routes unsupported
    domain cases to the Python path.
    """
    tier = str(stage.tier)
    tier_code = _BLOOD_TIER_CODES.get(tier)
    if tier_code is None:
        return (False, None)
    if (cur.is_corrupted or cur.corrupted) and cur.corrupted_implicit_lines:
        return (False, None)
    if not cur.affixes:
        return (False, None)

    is_amulet = base_def.item_class == "Amulets" or str(slot).startswith("Amulet")
    is_boots = base_def.item_class == "Boots" or str(slot).startswith("Boot")
    is_jewel = base_def.item_class == "Jewels"
    max_mods = rp.RARE_WEAPON_MAX_MODS[tier] if is_weapon else rp.RARE_MAX_MODS[tier]
    max_t1 = max_mods if is_jewel else int(rp.RARE_MAX_T1[tier])
    raw_max_t2 = rp.RARE_MAX_T2[tier]
    max_t2 = -1 if raw_max_t2 is None else int(raw_max_t2)
    stage_attr_bud = rp.stage_generic_rare_attr_budget(int(stage.stage_num), tier)
    if tier in rp.GENERIC_ONLY_RARE_TIERS:
        if not allow_generic_attrs:
            max_attr_pts = 0
        elif stage_attr_bud is None:
            max_attr_pts = -1
        else:
            max_attr_pts = max(0, int(stage_attr_bud))
    else:
        max_attr_pts = -1

    # Index current affixes first (indices 0..n_init-1).
    pool_by_mod_gen: dict[tuple[str, str], dict[str, Any]] = {}
    for g_key, g_pool in pool_by_gen.items():
        for cand in g_pool:
            pool_by_mod_gen.setdefault((g_key, cand["mod_name"]), cand)

    n_init = len(cur.affixes)
    min_tier_by_gen_fam: dict[tuple[str, str], int] = {}
    cur_fams_list: list[tuple[str, ...]] = []
    for old_aff in cur.affixes:
        if old_aff.is_desecrated or old_aff.is_essence:
            # Special affixes require special_affix_indices handling in Python policy checks.
            return (False, None)
        cfams = tuple(im.canonicalize_mod_families(old_aff.families))
        cur_fams_list.append(cfams)
        ot = int(old_aff.affix_tier)
        for cf in cfams:
            gk = (old_aff.gen, cf)
            prev = min_tier_by_gen_fam.get(gk)
            if prev is None or ot < prev:
                min_tier_by_gen_fam[gk] = ot

    # Reachable lower-tier candidates across the same families (exact closure for Phase 1).
    extra_cands: list[dict[str, Any]] = []
    seen_extra: set[tuple[str, str]] = {(a.gen, a.mod_name) for a in cur.affixes}
    while True:
        added_any = False
        for g_key, g_pool in pool_by_gen.items():
            for cand in g_pool:
                ck = (g_key, cand["mod_name"])
                if ck in seen_extra:
                    continue
                ct = int(cand["affix_tier"])
                cfams = cand["family"]
                match_min: int | None = None
                for cf in cfams:
                    mt = min_tier_by_gen_fam.get((g_key, cf))
                    if mt is not None and ct > mt:
                        match_min = mt if match_min is None else min(match_min, mt)
                if match_min is not None:
                    seen_extra.add(ck)
                    extra_cands.append(cand)
                    added_any = True
                    for cf in cfams:
                        gk = (g_key, cf)
                        prev = min_tier_by_gen_fam.get(gk)
                        if prev is None or ct < prev:
                            min_tier_by_gen_fam[gk] = ct
        if not added_any:
            break

    # Assign unique canonical family bits (limit 128).
    fam_to_bit: dict[str, int] = {}
    for cfams in cur_fams_list:
        for cf in cfams:
            if cf not in fam_to_bit:
                if len(fam_to_bit) >= 128:
                    return (False, None)
                fam_to_bit[cf] = len(fam_to_bit)
    for cand in extra_cands:
        for cf in cand["family"]:
            if cf not in fam_to_bit:
                if len(fam_to_bit) >= 128:
                    return (False, None)
                fam_to_bit[cf] = len(fam_to_bit)

    def _fam_mask(cfams: Sequence[str]) -> tuple[int, int]:
        lo = 0
        hi = 0
        for cf in cfams:
            bit = fam_to_bit[cf]
            if bit < 64:
                lo |= 1 << bit
            else:
                hi |= 1 << (bit - 64)
        return (lo, hi)

    des_core, des_prem = econ._load_market_desecrated_anchors()
    has_live_ess = bool(econ._load_market_essence_prices()[1])
    pres_overhead = 0.35 if has_live_ess else 1.0

    pool_entries: list[_bb.GearAffixEntryC] = []
    for old_aff, cfams in zip(cur.affixes, cur_fams_list, strict=True):
        matched = pool_by_mod_gen.get((old_aff.gen, old_aff.mod_name))
        if matched is not None and tuple(old_aff.values) == tuple(matched["values"]):
            loc_map: Mapping[str, float] | None = matched.get("local_stats")
            glob_map: Mapping[str, float] | None = matched.get("parsed_stats")
            attr_pts = int(matched["attr_cost"])
        else:
            loc_d: dict[str, float] = {}
            glob_d: dict[str, float] = {}
            for raw_ln in old_aff.text.splitlines():
                ln = raw_ln.strip()
                if not ln:
                    continue
                im.parse_mod_line(ln, loc_d, glob_d, is_weapon=is_weapon, is_armour=is_armour)
            loc_map = loc_d
            glob_map = glob_d
            lines = [ln.strip() for ln in old_aff.text.splitlines() if ln.strip()]
            attr_pts = rp.count_rare_explicit_attr_points(lines)[3]
            if attr_pts == 0:
                for ln_a in lines:
                    m_dual = _DUAL_ATTR_RE.fullmatch(ln_a)
                    if m_dual:
                        attr_pts += 2 * int(m_dual.group(1))
        bucket_str, is_local_dps, flags = _classify_affix_for_blood_cached(
            old_aff.table,
            old_aff.mod_name,
            old_aff.text,
            is_weapon,
            is_amulet,
            is_boots,
        )
        if attr_pts > 0:
            flags |= _bb.FLAG_IS_GENERIC_ATTR
        des_c = (des_prem if bucket_str == "premium" else des_core) if old_aff.is_desecrated else 0.0
        ess_c, is_hi = (
            econ._essence_tier_cost(old_aff.mod_name, int(old_aff.level), tier) if old_aff.is_essence else (0.0, False)
        )
        flo, fhi = _fam_mask(cfams)
        pool_entries.append(
            _pack_blood_affix_entry(
                gen=old_aff.gen,
                affix_tier=int(old_aff.affix_tier),
                bucket_code=_BLOOD_BUCKET_CODES[bucket_str],
                is_local_dps=is_local_dps,
                is_desecrated=bool(old_aff.is_desecrated),
                is_essence=bool(old_aff.is_essence),
                is_high_ess=is_hi,
                flags=flags,
                attr_pts=attr_pts,
                fam_lo=flo,
                fam_hi=fhi,
                loc_map=loc_map,
                glob_map=glob_map,
                eff_w=eff_w,
                sctx=sctx,
                is_weapon=is_weapon,
                is_armour=is_armour,
                pts=float(econ._affix_pts(bucket_str, int(old_aff.affix_tier))),
                des_cost=float(des_c),
                ess_cost=float(ess_c),
            )
        )

    for cand in extra_cands:
        bucket_str, is_local_dps, flags = _classify_affix_for_blood_cached(
            cand["table_name"],
            cand["mod_name"],
            cand["line_text"],
            is_weapon,
            is_amulet,
            is_boots,
        )
        attr_pts = int(cand["attr_cost"])
        if attr_pts > 0:
            flags |= _bb.FLAG_IS_GENERIC_ATTR
        flo, fhi = _fam_mask(cand["family"])
        pool_entries.append(
            _pack_blood_affix_entry(
                gen=cand["generation"],
                affix_tier=int(cand["affix_tier"]),
                bucket_code=_BLOOD_BUCKET_CODES[bucket_str],
                is_local_dps=is_local_dps,
                is_desecrated=False,
                is_essence=False,
                is_high_ess=False,
                flags=flags,
                attr_pts=attr_pts,
                fam_lo=flo,
                fam_hi=fhi,
                loc_map=cand.get("local_stats"),
                glob_map=cand.get("parsed_stats"),
                eff_w=eff_w,
                sctx=sctx,
                is_weapon=is_weapon,
                is_armour=is_armour,
                pts=float(econ._affix_pts(bucket_str, int(cand["affix_tier"]))),
            )
        )

    cfg = _pack_blood_base_cfg(
        slot,
        base_def,
        int(cur.quality),
        eff_w,
        sctx,
        tier_code=tier_code,
        is_weapon=is_weapon,
        is_armour=is_armour,
        max_t1=max_t1,
        max_t2=max_t2,
        max_attr_pts=max_attr_pts,
        pres_overhead=pres_overhead,
        target_cap=target_cap,
    )
    pool_buf = (_bb.GearAffixEntryC * len(pool_entries))(*pool_entries)
    init_buf = (ctypes.c_int32 * n_init)(*range(n_init))
    res = _bb.gear_prune_rare_to_budget_blood(cfg, pool_buf, init_buf, pool_len=len(pool_entries), init_len=n_init)
    if res is None:
        return (False, None)
    status, out_idx, _out_cost, _out_score = res
    if status == 0:
        return (True, None)

    trial = _clone_item(cur)
    new_affixes: list[im.Affix] = []
    for p_idx in out_idx:
        if p_idx < n_init:
            new_affixes.append(cur.affixes[p_idx])
        else:
            cand = extra_cands[p_idx - n_init]
            try:
                new_affixes.append(im.make_affix(cand["table_name"], cand["mod_name"], cand["values"]))
            except (ValueError, KeyError):
                return (False, None)
    trial.affixes = new_affixes
    try:
        trial = cat.finalize_unified_item(trial, base_def=base_def)
    except (ValueError, KeyError, RuntimeError, TypeError):
        return (False, None)
    trial.ilvl = min(int(stage.ilvl_cap), max(int(trial.ilvl), int(base_def.req_lv)))
    if rp.validate_rare_item_policy(
        tier,
        slot=slot,
        item_name=trial.name,
        explicit_lines=trial.all_explicit_lines(),
        affix_tiers=[a.affix_tier for a in trial.affixes],
        affix_ranges_and_values=_affix_ranges_and_values(trial),
        fail_closed_missing_ranges=True,
        stage_num=int(stage.stage_num),
        allow_generic_attrs=allow_generic_attrs,
    ):
        return (False, None)
    fin_cost, _ = econ.estimate_rare_item_cost_div(trial, tier)
    if fin_cost > target_cap + 1e-6:
        return (False, None)
    return (True, (trial, fin_cost))


def _prune_rare_to_budget(
    slot: str,
    item: im.LiteralItem,
    base_def: im.BaseItemDef,
    stage: StageSpec,
    eff_w: Mapping[str, float],
    sctx: _ScorerCtx,
    target_cap: float,
    *,
    allow_generic_attrs: bool,
) -> tuple[im.LiteralItem, float] | None:
    """Repair rare cost to ``<= target_cap`` by downgrading same-family tiers before dropping affixes."""
    tier = str(stage.tier)
    is_weapon = base_def.item_class in im.WEAPON_CLASSES
    is_armour = base_def.item_class in im.ARMOUR_CLASSES or base_def.item_class == "Bucklers"
    cur = item
    cur_cost, _ = econ.estimate_rare_item_cost_div(cur, tier)
    if cur_cost <= target_cap + 1e-6:
        return (cur, cur_cost)

    prefs_ro, suffs_ro = _all_legal_affixes_for_base_ro(
        slot,
        base_def,
        stage,
        max_attr_suffix_points=(0 if is_weapon else None),
    )
    pool_by_gen: dict[str, tuple[dict[str, Any], ...]] = {"P": prefs_ro, "S": suffs_ro}

    handled, blood_res = _prune_rare_to_budget_blood(
        slot,
        cur,
        base_def,
        stage,
        eff_w,
        sctx,
        pool_by_gen,
        target_cap,
        is_weapon=is_weapon,
        is_armour=is_armour,
        allow_generic_attrs=allow_generic_attrs,
    )
    if handled:
        return blood_res

    # Phase 1: Same-family tier downgrade (T1 -> T2 -> T3 -> ...) to keep full mod coverage.
    seen_aff_sigs: set[tuple[str, ...]] = {tuple(sorted(a.mod_name for a in cur.affixes))}
    for _step in range(max(1, len(cur.affixes) * 3)):
        best_afford: tuple[float, float, im.LiteralItem] | None = None
        best_step: tuple[float, float, im.LiteralItem] | None = None
        for idx, old_aff in enumerate(cur.affixes):
            old_tier = int(old_aff.affix_tier)
            old_fams = set(im.canonicalize_mod_families(old_aff.families))
            other_fams = {
                cf for j, o in enumerate(cur.affixes) if j != idx for cf in im.canonicalize_mod_families(o.families)
            }
            for cand in pool_by_gen.get(old_aff.gen, ()):
                if int(cand["affix_tier"]) <= old_tier:
                    continue
                cfams = set(im.canonicalize_mod_families(cand["family"]))
                if not (cfams & old_fams):
                    continue
                if cfams & other_fams:
                    continue
                if cand["mod_name"] == old_aff.mod_name:
                    continue
                try:
                    new_aff = im.make_affix(cand["table_name"], cand["mod_name"], cand["values"])
                except (ValueError, KeyError):
                    continue
                trial = _clone_item(cur)
                trial.affixes[idx] = new_aff
                sig = tuple(sorted(a.mod_name for a in trial.affixes))
                if sig in seen_aff_sigs:
                    continue
                try:
                    trial = cat.finalize_unified_item(trial, base_def=base_def)
                except (ValueError, KeyError, RuntimeError, TypeError):
                    continue
                trial.ilvl = min(int(stage.ilvl_cap), max(int(trial.ilvl), int(base_def.req_lv)))
                if rp.validate_rare_item_policy(
                    tier,
                    slot=slot,
                    item_name=trial.name,
                    explicit_lines=trial.all_explicit_lines(),
                    affix_tiers=[a.affix_tier for a in trial.affixes],
                    affix_ranges_and_values=_affix_ranges_and_values(trial),
                    fail_closed_missing_ranges=True,
                    stage_num=int(stage.stage_num),
                    allow_generic_attrs=allow_generic_attrs,
                ):
                    continue
                t_cost, _ = econ.estimate_rare_item_cost_div(trial, tier)
                t_score = _score_finalized_item(trial, base_def, eff_w, is_weapon, is_armour)
                if t_cost <= target_cap + 1e-6:
                    c_tup = (t_score, -t_cost, trial)
                    if best_afford is None or c_tup[:2] > best_afford[:2]:
                        best_afford = c_tup
                elif t_cost < cur_cost - 1e-6:
                    c_tup = (-t_cost, t_score, trial)
                    if best_step is None or c_tup[:2] > best_step[:2]:
                        best_step = c_tup
        if best_afford is not None:
            return (best_afford[2], -best_afford[1])
        if best_step is None:
            break
        cur = best_step[2]
        cur_cost = -best_step[0]
        seen_aff_sigs.add(tuple(sorted(a.mod_name for a in cur.affixes)))

    # Phase 2: Fall back to greedily dropping lowest-value/highest-cost whole affixes.
    while len(cur.affixes) > 1:
        best_afford: tuple[float, float, im.LiteralItem] | None = None
        best_next: tuple[float, float, im.LiteralItem] | None = None
        for idx in range(len(cur.affixes)):
            trial = _clone_item(cur)
            trial.affixes.pop(idx)
            try:
                trial = cat.finalize_unified_item(trial, base_def=base_def)
            except (ValueError, KeyError, RuntimeError, TypeError):
                continue
            trial.ilvl = min(int(stage.ilvl_cap), max(int(trial.ilvl), int(base_def.req_lv)))
            if rp.validate_rare_item_policy(
                tier,
                slot=slot,
                item_name=trial.name,
                explicit_lines=trial.all_explicit_lines(),
                affix_tiers=[a.affix_tier for a in trial.affixes],
                affix_ranges_and_values=_affix_ranges_and_values(trial),
                fail_closed_missing_ranges=True,
                stage_num=int(stage.stage_num),
                allow_generic_attrs=allow_generic_attrs,
            ):
                continue
            t_cost, _ = econ.estimate_rare_item_cost_div(trial, tier)
            t_score = _score_finalized_item(trial, base_def, eff_w, is_weapon, is_armour)
            if t_cost <= target_cap + 1e-6:
                cand = (t_score, -t_cost, trial)
                if best_afford is None or cand[:2] > best_afford[:2]:
                    best_afford = cand
            else:
                # Prefer candidates that cut cost aggressively while preserving score.
                cand = (-t_cost, t_score, trial)
                if best_next is None or cand[:2] > best_next[:2]:
                    best_next = cand
        if best_afford is not None:
            return (best_afford[2], -best_afford[1])
        if best_next is None:
            break
        cur = best_next[2]
        cur_cost = -best_next[0]

    return None


def synthesize_pareto_rares_for_slot(
    slot: str,
    bases: Sequence[im.BaseItemDef],
    stage: StageSpec,
    stat_weights: Mapping[str, float],
    *,
    constraint_shadows: Mapping[str, float] = {},
    focus_modes: Sequence[str] = ("balanced",),
    remaining_budget_div: float | None = None,
    max_attr_suffix_points: int | None = None,
    include_special_mods: bool = True,
    quality: int = 20,
    augments: Sequence[str] = (),
    augments_for_base: Callable[[im.BaseItemDef], Sequence[str]] | None = None,
    anoint_node: str | None = None,
    anoint_name: str | None = None,
) -> list[tuple[im.LiteralItem, float]]:
    """Synthesize a budget-stratified Pareto frontier of legal ``(item, cost_div)`` rares across ``bases``."""
    if not bases:
        return []
    tier = str(stage.tier)
    eff_cap = _effective_slot_budget_cap(tier, remaining_budget_div)
    if eff_cap is not None and eff_cap < -1e-6:
        return []

    budget_cap = 2.0 if eff_cap is None else min(2.0, eff_cap)
    mid_cap = 6.0 if eff_cap is None else min(6.0, eff_cap)
    prem_cap = eff_cap

    bal_w = _effective_weights(stat_weights, constraint_shadows, "balanced")
    stage_attr_bud = rp.stage_generic_rare_attr_budget(int(stage.stage_num), tier)
    eff_attr_cap: int | None
    if stage_attr_bud is not None:
        eff_attr_cap = (
            max(0, int(stage_attr_bud))
            if max_attr_suffix_points is None
            else max(0, min(int(stage_attr_bud), int(max_attr_suffix_points)))
        )
    else:
        eff_attr_cap = None if max_attr_suffix_points is None else max(0, int(max_attr_suffix_points))

    budget_bucket: list[tuple[float, float, im.LiteralItem]] = []
    mid_bucket: list[tuple[float, float, im.LiteralItem]] = []
    prem_bucket: list[tuple[float, float, im.LiteralItem]] = []

    def _record(
        bucket: list[tuple[float, float, im.LiteralItem]],
        cand: im.LiteralItem,
        cost_div: float,
        base_def: im.BaseItemDef,
    ) -> None:
        if eff_cap is not None and cost_div > eff_cap + 1e-6:
            return
        sc = _score_finalized_item(cand, base_def, bal_w)
        bucket.append((sc, cost_div, cand))

    modes = tuple(focus_modes) if focus_modes else ("balanced",)
    for base_def in bases:
        is_weapon = _is_weapon_slot(slot, base_def)
        allow_attrs = (not is_weapon) and (eff_attr_cap is None or eff_attr_cap > 0)
        sctx_b = _build_scorer_ctx(bal_w, base_def, quality)
        base_augs = tuple(augments_for_base(base_def)) if augments_for_base is not None else tuple(augments)

        seen_base_sigs: set[tuple[tuple[str, str], ...]] = set()
        for mode in modes:
            try:
                base_item = synthesize_optimal_rare(
                    slot,
                    base_def,
                    stage,
                    stat_weights,
                    constraint_shadows=constraint_shadows,
                    augments=base_augs,
                    quality=quality,
                    anoint_node=(anoint_node if str(slot) == "Amulet1" else None),
                    anoint_name=(anoint_name if str(slot) == "Amulet1" else None),
                    max_attr_suffix_points=max_attr_suffix_points,
                    focus_mode=mode,
                )
            except ValueError:
                continue
            base_sig = tuple(sorted((a.mod_name, a.text) for a in base_item.affixes))
            if base_sig in seen_base_sigs:
                continue
            seen_base_sigs.add(base_sig)
            base_cost, _ = econ.estimate_rare_item_cost_div(base_item, tier)

            # Premium tier
            if prem_cap is None or base_cost <= prem_cap + 1e-6:
                _record(prem_bucket, base_item, base_cost, base_def)
            else:
                pruned_p = _prune_rare_to_budget(
                    slot,
                    base_item,
                    base_def,
                    stage,
                    bal_w,
                    sctx_b,
                    prem_cap,
                    allow_generic_attrs=allow_attrs,
                )
                if pruned_p is not None:
                    _record(prem_bucket, pruned_p[0], pruned_p[1], base_def)

            if include_special_mods and base_item.rarity == "Rare":
                for sp_item in synthesize_combined_special_upgrades(
                    slot,
                    base_item,
                    stage,
                    stat_weights,
                    constraint_shadows=constraint_shadows,
                    remaining_budget_div=remaining_budget_div,
                    top_k=3,
                ):
                    sp_cost, _ = econ.estimate_rare_item_cost_div(sp_item, tier)
                    _record(prem_bucket, sp_item, sp_cost, base_def)

            if eff_cap is not None:
                # Mid tier (<= 6.0 Div)
                mid_res = _prune_rare_to_budget(
                    slot,
                    base_item,
                    base_def,
                    stage,
                    bal_w,
                    sctx_b,
                    mid_cap,
                    allow_generic_attrs=allow_attrs,
                )
                if mid_res is not None:
                    _record(mid_bucket, mid_res[0], mid_res[1], base_def)

                # Budget tier (<= 2.0 Div)
                bud_res = _prune_rare_to_budget(
                    slot,
                    base_item,
                    base_def,
                    stage,
                    bal_w,
                    sctx_b,
                    budget_cap,
                    allow_generic_attrs=allow_attrs,
                )
                if bud_res is not None:
                    _record(budget_bucket, bud_res[0], bud_res[1], base_def)

    # Keep diverse representatives across budget, mid, and premium buckets.
    selected_by_key: dict[tuple[str, tuple[str, ...], bool, tuple[str, ...]], tuple[float, float, im.LiteralItem]] = {}
    if eff_cap is None:
        prem_bucket.sort(key=lambda x: (x[0], -x[1]), reverse=True)
        seen_bases: set[str] = set()
        for entry in prem_bucket:
            sc, cost_div, it = entry
            if it.base_name in seen_bases:
                continue
            seen_bases.add(it.base_name)
            key = _item_dedup_key(it)
            prev = selected_by_key.get(key)
            if prev is None or (sc, -cost_div) > (prev[0], -prev[1]):
                selected_by_key[key] = entry
            if len(selected_by_key) >= 14:
                break
        if len(selected_by_key) < 14:
            for entry in prem_bucket:
                sc, cost_div, it = entry
                key = _item_dedup_key(it)
                if key in selected_by_key:
                    continue
                selected_by_key[key] = entry
                if len(selected_by_key) >= 14:
                    break
    else:
        for bucket, limit in ((budget_bucket, 4), (mid_bucket, 4), (prem_bucket, 6)):
            bucket.sort(key=lambda x: (x[0], -x[1]), reverse=True)
            for entry in bucket[:limit]:
                sc, cost_div, it = entry
                if cost_div > eff_cap + 1e-6:
                    continue
                key = _item_dedup_key(it)
                prev = selected_by_key.get(key)
                if prev is None or (sc, -cost_div) > (prev[0], -prev[1]):
                    selected_by_key[key] = entry

    final_entries = sorted(selected_by_key.values(), key=lambda x: (x[0], -x[1]), reverse=True)
    return [(it, float(cost_div)) for _sc, cost_div, it in final_entries]


def synthesize_optimal_flask_or_charm(
    slot: str,
    stage: StageSpec,
    stat_weights: Mapping[str, float],
    *,
    constraint_shadows: Mapping[str, float] = {},
    top_k: int = 4,
) -> list[im.LiteralItem]:
    """Synthesize top ``top_k`` Magic Flask/Charm ``LiteralItem``s (1P/1S cap, Charm ``quality=0``)."""
    if top_k <= 0:
        return []
    slot_key = re.sub(r"\d+$", "", str(slot).strip().lower())
    spec = _FLASK_CHARM_SLOT_MAP.get(slot_key)
    if spec is None:
        return []
    item_class, mod_pool_key, allowed_wkeys = spec

    bases = [
        b for b in _merged_bases_cached().values() if b.item_class == item_class and int(b.req_lv) <= int(stage.char_lv)
    ]
    if not bases:
        return []
    bases.sort(key=lambda b: (int(b.req_lv), b.base_name), reverse=True)
    selected_bases = bases[:4]

    special = load_special_mods_1_0()
    raw_mods = special.get(mod_pool_key)
    if not isinstance(raw_mods, Sequence):
        return []

    tier = str(stage.tier)
    eff_w = _effective_weights(stat_weights, constraint_shadows, "balanced")
    sctx = _build_scorer_ctx(eff_w, None, 0)
    quality = 0 if item_class == "Charms" else 20
    table_name = item_class.replace(" ", "_")

    prefixes: list[tuple[float, dict[str, Any], str]] = []
    suffixes: list[tuple[float, dict[str, Any], str]] = []
    for entry in raw_mods:
        if not isinstance(entry, Mapping):
            continue
        if entry.get("spawnable") is False:
            continue
        mtype = str(entry.get("type") or "").strip()
        if mtype not in ("Prefix", "Suffix"):
            continue
        lv = int(entry.get("level", 1) or 1)
        if lv > int(stage.ilvl_cap):
            continue
        if not _entry_matches_weight_keys(entry, allowed_wkeys):
            continue
        parsed = _parse_special_mod_lines(entry.get("lines") or (), False, False, allow_flask_charm=True)
        if parsed is None:
            continue
        rendered_lines, loc, glob = parsed
        text = "\n".join(rendered_lines)
        sc = _score_with_ctx(loc, glob, eff_w, sctx)
        rec = (sc, dict(entry), text)
        if mtype == "Prefix":
            prefixes.append(rec)
        else:
            suffixes.append(rec)

    prefixes.sort(key=lambda x: (x[0], int(x[1].get("level", 1) or 1), x[2]), reverse=True)
    suffixes.sort(key=lambda x: (x[0], int(x[1].get("level", 1) or 1), x[2]), reverse=True)

    # Deduplicate by mod group keeping the highest-scoring tier.
    def _top_by_group(
        cands: Sequence[tuple[float, dict[str, Any], str]], limit: int = 3
    ) -> list[tuple[float, dict[str, Any], str]]:
        seen: set[str] = set()
        out: list[tuple[float, dict[str, Any], str]] = []
        for sc, e, txt in cands:
            g = str(e.get("group") or e.get("id") or txt)
            if g in seen:
                continue
            seen.add(g)
            out.append((sc, e, txt))
            if len(out) >= limit:
                break
        return out

    top_p = _top_by_group(prefixes, 3)
    top_s = _top_by_group(suffixes, 3)

    combos: list[tuple[list[tuple[float, dict[str, Any], str]], float]] = []
    if top_p and top_s:
        for p in top_p:
            for s in top_s:
                combos.append(([p, s], p[0] + s[0]))
    elif top_p:
        for p in top_p:
            combos.append(([p], p[0]))
    elif top_s:
        for s in top_s:
            combos.append(([s], s[0]))
    else:
        combos.append(([], 0.0))

    combos.sort(key=lambda x: x[1], reverse=True)

    scored: list[tuple[float, str, im.LiteralItem]] = []
    seen_keys: set[tuple[str, tuple[str, ...]]] = set()
    for base_def in selected_bases:
        for chosen_mods, combo_sc in combos[:6]:
            affixes: list[im.ValidatedAffix] = []
            for _sc, e, txt in chosen_mods:
                gen = "P" if str(e.get("type")) == "Prefix" else "S"
                affixes.append(
                    im.ValidatedAffix(
                        table=table_name,
                        mod_name=str(e.get("id") or txt),
                        gen=gen,
                        level=int(e.get("level", 1) or 1),
                        families=(str(e.get("group") or e.get("id") or txt),),
                        values=(),
                        text=txt,
                        affix_tier=1,
                    )
                )
            if rp.validate_flask_charm_policy(tier, item_class, affixes, quality=quality):
                continue
            dedup_key = (base_def.base_name, tuple(a.text for a in affixes))
            if dedup_key in seen_keys:
                continue
            item = im.LiteralItem(
                slot=str(slot),
                rarity="Magic",
                name=f"Synthesized {base_def.base_name}",
                base_name=base_def.base_name,
                ilvl=min(int(stage.ilvl_cap), max([int(base_def.req_lv)] + [a.level for a in affixes])),
                quality=quality,
                affixes=affixes,
            )
            try:
                finalized = cat.finalize_unified_item(item, base_def=base_def)
            except ValueError:
                # Fallback only for Magic Flasks/Charms whose every affix line parsed cleanly above.
                aff_glob: dict[str, float] = {k: float(v) for k, v in base_def.implicit_effects.items()}
                aff_loc: dict[str, float] = {}
                ok = True
                for a in affixes:
                    parsed_aff = _parse_special_mod_lines(
                        str(a.text).splitlines(), False, False, allow_flask_charm=True
                    )
                    if parsed_aff is None:
                        ok = False
                        break
                    for k, v in parsed_aff[1].items():
                        aff_loc[k] = aff_loc.get(k, 0.0) + float(v)
                    for k, v in parsed_aff[2].items():
                        aff_glob[k] = aff_glob.get(k, 0.0) + float(v)
                if not ok:
                    continue
                item.req_lv = int(base_def.req_lv)
                item.req_str = int(base_def.req_str)
                item.req_dex = int(base_def.req_dex)
                item.req_int = int(base_def.req_int)
                item.computed_local = aff_loc
                item.computed_global = aff_glob
                finalized = item
            except (KeyError, RuntimeError, TypeError):
                continue
            if item_class == "Charms":
                finalized.quality = 0
            if rp.validate_flask_charm_policy(tier, item_class, finalized.affixes, quality=finalized.quality):
                continue
            seen_keys.add(dedup_key)
            scored.append((combo_sc + float(base_def.req_lv) * 0.01, base_def.base_name, finalized))

    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return [it for _, _, it in scored[: int(top_k)]]


# ---------------------------------------------------------------------------
# Wave 23: Expedition Flux Resistance Swapping & Chase Sanctification
# ---------------------------------------------------------------------------

_FLUX_RES_META: dict[str, tuple[str, str, str]] = {
    "fire": ("Fire Resistance", "FireResistance", "Blazing Flux"),
    "cold": ("Cold Resistance", "ColdResistance", "Chilling Flux"),
    "light": ("Lightning Resistance", "LightningResistance", "Crackling Flux"),
    "chaos": ("Chaos Resistance", "ChaosResistance", "Void Flux"),
}


def synthesize_flux_res_swap(
    slot: str,
    item: im.LiteralItem,
    stage: StageSpec,
    target_res: str,
    *,
    source_res: str | None = None,
) -> im.LiteralItem | None:
    """Apply a 1:1 PoE2 1.0 Flux resistance swap preserving Desecrated hybrid mods and preventing duplicates."""
    tgt = str(target_res).strip().lower()
    if item.rarity != "Rare" or tgt not in _FLUX_RES_META or not _item_is_modifiable(item):
        return None
    tgt_label, tgt_fam, flux_name = _FLUX_RES_META[tgt]
    existing_fams = {cf for a in item.affixes for cf in im.canonicalize_mod_families(a.families)}
    if tgt_fam in existing_fams:
        return None

    swap_idx = -1
    src_label = ""
    for i, aff in enumerate(item.affixes):
        if bool(getattr(aff, "is_desecrated", False)):
            continue
        if tgt == "chaos" and "and Chaos" in aff.text:
            continue
        for rk, (rlabel, _rfam, _fname) in _FLUX_RES_META.items():
            if rk == tgt or rk == "chaos":
                continue
            if source_res is not None and rk != str(source_res).strip().lower():
                continue
            if f"to {rlabel}" in aff.text and "and " not in aff.text and "all Elemental" not in aff.text:
                swap_idx = i
                src_label = rlabel
                break
        if swap_idx >= 0:
            break
    if swap_idx < 0:
        return None

    old_aff = item.affixes[swap_idx]
    base_def = _lookup_base_def(item.base_name)
    if base_def is None:
        return None
    if tgt == "chaos":
        _, suffs_ro = _all_legal_affixes_for_base_ro(slot, base_def, stage)
        chaos_cands = [
            a
            for a in suffs_ro
            if tgt_fam in im.canonicalize_mod_families(tuple(a.get("family") or ()))
            and "and " not in str(a.get("line_text", ""))
        ]
        if not chaos_cands:
            return None
        # Choose the highest-tier legal Chaos Res suffix at or worse than `old_aff.affix_tier` (or worst legal).
        eligible = [a for a in chaos_cands if int(a.get("affix_tier", 99)) >= int(old_aff.affix_tier)]
        pick_pool = eligible if eligible else chaos_cands
        pick = min(pick_pool, key=lambda a: (int(a.get("affix_tier", 99)), -float((a.get("values") or (0.0,))[0])))
        new_aff = im.ValidatedAffix(
            table=str(pick["table_name"]),
            mod_name=str(pick["mod_name"]),
            gen=str(pick["generation"]),
            level=int(pick["level"]),
            families=(tgt_fam,),
            values=tuple(float(v) for v in (pick.get("values") or ())),
            text=str(pick["line_text"]),
            affix_tier=int(pick.get("affix_tier", old_aff.affix_tier)),
            is_desecrated=old_aff.is_desecrated,
            is_essence=old_aff.is_essence,
            tags=im.resolve_affix_tags(
                str(pick["table_name"]), str(pick["mod_name"]), str(pick["line_text"]), mod_families=(tgt_fam,)
            ),
        )
    else:
        _, suffs_ro = _all_legal_affixes_for_base_ro(slot, base_def, stage)
        tgt_cands = [
            a
            for a in suffs_ro
            if tgt_fam in im.canonicalize_mod_families(tuple(a.get("family") or ()))
            and "and " not in str(a.get("line_text", ""))
        ]
        if not tgt_cands:
            return None
        exact = [a for a in tgt_cands if int(a.get("affix_tier", -1)) == int(old_aff.affix_tier)]
        eligible = [a for a in tgt_cands if int(a.get("affix_tier", 99)) >= int(old_aff.affix_tier)]
        pick_pool = exact if exact else (eligible if eligible else tgt_cands)
        pick = min(pick_pool, key=lambda a: (int(a.get("affix_tier", 99)), -float((a.get("values") or (0.0,))[0])))
        new_tier = int(pick.get("affix_tier", old_aff.affix_tier))
        new_mod_name = str(pick["mod_name"])
        new_level = int(pick["level"])
        new_table = str(pick.get("table_name") or old_aff.table)
        new_gen = str(pick.get("generation") or old_aff.gen)
        pick_ranges = pick.get("ranges") or ()
        if (
            bool(exact)
            and len(pick_ranges) == len(old_aff.values)
            and all(
                min(float(lo), float(hi)) - 1e-6 <= float(v) <= max(float(lo), float(hi)) + 1e-6
                for (lo, hi), v in zip(pick_ranges, old_aff.values, strict=True)
            )
        ):
            new_vals = old_aff.values
            new_text = old_aff.text.replace(src_label, tgt_label)
        else:
            new_vals = tuple(float(x) for x in (pick.get("values") or ()))
            new_text = str(pick.get("line_text") or old_aff.text.replace(src_label, tgt_label))
        new_aff = im.ValidatedAffix(
            table=new_table,
            mod_name=new_mod_name,
            gen=new_gen,
            level=new_level,
            families=(tgt_fam,),
            values=new_vals,
            text=new_text,
            affix_tier=new_tier,
            is_desecrated=old_aff.is_desecrated,
            is_essence=old_aff.is_essence,
            tags=im.resolve_affix_tags(new_table, new_mod_name, new_text, mod_families=(tgt_fam,)),
        )
    new_affs = list(item.affixes)
    new_affs[swap_idx] = new_aff
    if rp.validate_affix_family_exclusivity(new_affs):
        return None
    trial = _clone_item(item)
    trial.affixes = new_affs
    try:
        fin = cat.finalize_unified_item(trial, base_def=base_def)
    except (ValueError, KeyError, RuntimeError, TypeError):
        return None
    note_tag = f"[flux_swap:{flux_name}]"
    if note_tag not in (fin.notes or ""):
        fin.notes = f"{fin.notes} {note_tag}".strip() if fin.notes else note_tag
    return fin
