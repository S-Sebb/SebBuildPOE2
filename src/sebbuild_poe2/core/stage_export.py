"""Unified `.build` stage assembler, lossless jewel serializer, PoB2 XML weapon-set exporter, and link/manifest sync.

Centralizes export plumbing previously duplicated across ``invoker/builder.py``, ``invoker/sim.py``,
``maa_sword/builder.py``, and ``core/export_helpers.py``:
  1. Lossless ``serialize_jewel`` / ``deserialize_jewel`` for all 9 ``core.jewel_engine`` jewel families.
  2. PoB2 jewel text formatting & ``build_stage_passives_with_jewels`` (EN & ``zh-TW`` via optional translator
     callback, with automatic disconnected-node unlock verification).
  3. ``make_inventory_slot`` / ``build_inventory_slots`` & ``assemble_build_stage_doc`` with Draft 2020-12
     ``jsonschema`` validation and strict balanced ``{}`` markup brace checks.
  4. ``build_pob2_xml_with_weapon_sets`` emitting strict lowercase ``set1="true"/"false"`` ``set2="true"/"false"``
     attributes and self-validating through ``core.validators.validate_pob_xml_export``.
  5. ``sync_pob_links_and_manifest`` supporting deterministic offline ``--no-upload`` runs and live uploads.
"""

from __future__ import annotations

import base64
import functools
import json
import os
import re
import tempfile
import xml.etree.ElementTree as ET
import zlib
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import jsonschema

from sebbuild_poe2.core import gem_meta as gm
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.core import validators as _V

# ---------------------------------------------------------------------------
# Constants & formatting templates
# ---------------------------------------------------------------------------

TRAVEL_EFFECT_ID: dict[str, int] = {
    "str": 26297,
    "dex": 14927,
    "int": 57022,
    "dmg": 46793,
}

_EFFECT_ID_TO_TRAVEL_CODE: dict[int, str] = {eff_id: code for code, eff_id in TRAVEL_EFFECT_ID.items()}

#: PoB2 ``<AttributeOverride><other id="..." dn="..."/></AttributeOverride>`` display names (`PassiveSpec.lua:260-268,393`).
_TRAVEL_OTHER_DN: dict[str, str] = {
    "dmg": "Damage",
}

DEFAULT_TRAVEL_LABELS_EN: dict[str, str] = {
    "str": "Select Strength (+5 Str)",
    "dex": "Select Dexterity (+5 Dex)",
    "int": "Select Intelligence (+5 Int)",
    "dmg": "Traveller's Wisdom: +5% increased Damage",
}

DEFAULT_TRAVEL_LABELS_ZH_TW: dict[str, str] = {
    "str": "選擇力量（+5 力量）",
    "dex": "選擇敏捷（+5 敏捷）",
    "int": "選擇智慧（+5 智慧）",
    "dmg": "選擇傷害（+5% 傷害）",
}

_RING_DISPLAY_NAMES: dict[str, str] = {
    "very_small": "Very Small",
    "small": "Small",
    "medium_small": "Medium-Small",
    "medium": "Medium",
    "medium_large": "Medium-Large",
    "large": "Large",
    "very_large": "Very Large",
    "massive": "Massive",
}

_FLESH_CRUCIBLE_PENALTY_LABELS: dict[str, str] = {
    "less_damage": "Damage",
    "less_defences": "Global Defences",
    "less_life": "Maximum Life",
    "less_mana": "Maximum Mana",
    "less_ms": "Movement Speed",
    "less_spirit": "Maximum Spirit",
}

_CORRUPT_IMPLICIT_TEMPLATES: dict[str, str] = {
    "strength": "+{v} to Strength",
    "dexterity": "+{v} to Dexterity",
    "intelligence": "+{v} to Intelligence",
    "fire_res": "+{v}% to Fire Resistance",
    "cold_res": "+{v}% to Cold Resistance",
    "lightning_res": "+{v}% to Lightning Resistance",
    "chaos_res": "+{v}% to Chaos Resistance",
    "immune_maim": "You cannot be Maimed",
    "cannot_be_hindered": "You cannot be Hindered",
    "corrupted_blood_immunity": "Corrupted Blood cannot be inflicted on you",
    "cannot_be_blinded": "You cannot be Blinded",
}

_RARE_MOD_TEMPLATES: dict[str, str] = {
    "es_pct": "{v}% increased maximum Energy Shield",
    "energy_shield": "{v}% increased maximum Energy Shield",
    "evasion_pct": "{v}% increased Evasion Rating",
    "evasion": "{v}% increased Evasion Rating",
    "armour_pct": "{v}% increased Armour",
    "crit_multi": "{v}% increased Critical Damage Bonus",
    "critical_damage": "{v}% increased Critical Damage Bonus",
    "crit_chance_inc": "{v}% increased Critical Hit Chance",
    "crit_chance": "{v}% increased Critical Hit Chance",
    "attack_speed": "{v}% increased Attack Speed",
    "skill_speed": "{v}% increased Skill Speed",
    "inc_dagger": "{v}% increased Damage with Daggers",
    "damage_dagger": "{v}% increased Damage with Daggers",
    "inc_sword": "{v}% increased Damage with Swords",
    "inc_two_hand": "{v}% increased Damage with Two Handed Weapons",
    "inc_phys": "{v}% increased Physical Damage",
    "inc_ele": "{v}% increased Elemental Damage",
    "elemental_damage": "{v}% increased Elemental Damage",
    "inc_cold": "{v}% increased Cold Damage",
    "inc_light": "{v}% increased Lightning Damage",
    "inc_fire": "{v}% increased Fire Damage",
    "inc_attack": "{v}% increased Attack Damage",
    "inc_melee": "{v}% increased Melee Damage",
    "inc_ambush": "{v}% increased Damage with Ambushing Skills",
    "inc_aoe": "{v}% increased Area of Effect",
    "mana_regen_pct": "{v}% increased Mana Regeneration Rate",
    "flask_mana_rec_inc": "{v}% increased Mana Recovery from Flasks",
    "mom_pct": "{v}% of Damage is taken from Mana before Life",
    "shade_dur_inc": "{v}% increased Shade Duration",
    "max_cold_res": "+{v}% to Maximum Cold Resistance",
    "max_fire_res": "+{v}% to Maximum Fire Resistance",
    "max_light_res": "+{v}% to Maximum Lightning Resistance",
    "max_chaos_res": "+{v}% to Maximum Chaos Resistance",
}


def _fmt_num(val: float) -> str:
    return str(round(val)) if abs(val - round(val)) < 1e-6 else f"{val:g}"


def _subst_rolled_description(desc: str, value: float) -> str:
    """Substitute a rolled value into a PoE2DB range template like ``(9-15)% increased ...``."""
    v_str = _fmt_num(value)
    return re.sub(r"\(\d+(?:\.\d+)?[—–-]\d+(?:\.\d+)?\)", v_str, desc, count=1)


@functools.lru_cache(maxsize=2)
def load_build_schema(schema_path: Path = _P.BUILD_SCHEMA_JSON) -> dict:
    """Load and cache the Draft 2020-12 ``.build`` JSON schema."""
    return json.loads(schema_path.read_text(encoding="utf-8"))


# ===========================================================================
# 1. Lossless Jewel Serialization / Deserialization (all 9 jewel families)
# ===========================================================================


def serialize_jewel(jewel: je.Jewel) -> dict[str, object]:
    """Losslessly serialize any ``core.jewel_engine.Jewel`` into a deterministic JSON-safe dict."""
    raw_ci = jewel.corrupt_implicit
    ci: object
    if isinstance(raw_ci, str):
        ci = raw_ci
    elif raw_ci is not None:
        ci = {"key": raw_ci.key, "value": raw_ci.value}
    else:
        ci = None
    if isinstance(jewel, je.FromNothingJewel):
        return {
            "family": jewel.family,
            "socket_nid": jewel.socket_nid,
            "keystone_name": jewel.keystone_name,
            "corrupt_implicit": ci,
        }
    if isinstance(jewel, je.ControlledMetamorphosisJewel):
        return {
            "family": jewel.family,
            "socket_nid": jewel.socket_nid,
            "ring_name": jewel.ring_name,
            "all_ele_res_penalty": jewel.all_ele_res_penalty,
            "chaos_res_penalty": jewel.chaos_res_penalty,
            "corrupt_implicit": ci,
        }
    if isinstance(jewel, je.TimeLostJewel):

        def _ser_grant(g: je.TimeLostGrant) -> dict[str, object]:
            return {
                "stat_key": g.stat_key,
                "value": g.value,
                "affix_type": g.affix_type,
                "target": g.target,
                "name": g.name,
                "mod_family": g.mod_family,
                "description_match": g.description_match,
            }

        return {
            "family": jewel.family,
            "socket_nid": jewel.socket_nid,
            "base_type": jewel.base_type,
            "radius_tier": jewel.radius_tier,
            "small_effect_pct": jewel.small_effect_pct,
            "notable_effect_pct": jewel.notable_effect_pct,
            "small_grants": [_ser_grant(g) for g in jewel.small_grants],
            "notable_grants": [_ser_grant(g) for g in jewel.notable_grants],
            "desecrated_mod": _ser_grant(jewel.desecrated_mod) if jewel.desecrated_mod is not None else None,
            "has_liquid_contempt_fracture": jewel.has_liquid_contempt_fracture,
            "corrupt_implicit": ci,
        }
    if isinstance(jewel, je.PrismOfBeliefJewel):
        return {
            "family": jewel.family,
            "socket_nid": jewel.socket_nid,
            "skill_name": jewel.skill_name,
            "level_bonus": jewel.level_bonus,
            "corrupt_implicit": ci,
        }
    if isinstance(jewel, je.FleshCrucibleJewel):
        return {
            "family": jewel.family,
            "socket_nid": jewel.socket_nid,
            "keystone_name": jewel.keystone_name,
            "penalty_type": jewel.penalty_type,
            "penalty_pct": jewel.penalty_pct,
            "corrupt_implicit": ci,
        }
    if isinstance(jewel, je.MegalomaniacJewel):
        return {
            "family": jewel.family,
            "socket_nid": jewel.socket_nid,
            "notables": list(jewel.notables),
            "corrupt_implicit": ci,
        }
    if isinstance(jewel, je.AgainstTheDarknessJewel):
        return {
            "family": jewel.family,
            "socket_nid": jewel.socket_nid,
            "mods": [{"mod_key": r.mod_key, "value": r.value} for r in jewel.mods],
            "corrupt_implicit": ci,
        }
    if isinstance(jewel, je.HeartOfTheWellJewel):
        return {
            "family": jewel.family,
            "socket_nid": jewel.socket_nid,
            "prefixes": [{"mod_key": r.mod_key, "value": r.value} for r in jewel.prefixes],
            "suffixes": [{"mod_key": r.mod_key, "value": r.value} for r in jewel.suffixes],
            "corrupt_implicit": ci,
        }
    if isinstance(jewel, je.GrandSpectrumJewel):
        return {
            "family": jewel.family,
            "socket_nid": jewel.socket_nid,
            "variant": jewel.variant,
            "corrupt_implicit": ci,
        }
    if isinstance(jewel, je.TheAdornedJewel):
        return {
            "family": jewel.family,
            "socket_nid": jewel.socket_nid,
            "effect_pct": jewel.effect_pct,
            "rare_effect_pct": jewel.rare_effect_pct,
            "is_cultivated": jewel.is_cultivated,
            "cultivated_penalty_key": jewel.cultivated_penalty_key,
            "cultivated_penalty_value": jewel.cultivated_penalty_value,
            "corrupt_implicit": ci,
        }
    if isinstance(jewel, je.HeroicTragedyJewel):
        return {
            "family": jewel.family,
            "socket_nid": jewel.socket_nid,
            "leader": jewel.leader,
            "seed": jewel.seed,
            "corrupt_implicit": ci,
        }
    if isinstance(jewel, je.UndyingHateJewel):
        return {
            "family": jewel.family,
            "socket_nid": jewel.socket_nid,
            "leader": jewel.leader,
            "seed": jewel.seed,
            "desecrated_mods": [{"mod_key": r.mod_key, "value": r.value} for r in jewel.desecrated_mods],
            "corrupt_implicit": ci,
        }
    if isinstance(jewel, je.VoicesJewel):
        return {
            "family": jewel.family,
            "socket_nid": jewel.socket_nid,
            "sinister_sockets": jewel.sinister_sockets,
            "allocated_sinister_sockets": list(jewel.allocated_sinister_sockets),
            "corrupt_implicit": ci,
        }
    if isinstance(jewel, je.SplitPersonalityJewel):
        return {
            "family": jewel.family,
            "socket_nid": jewel.socket_nid,
            "starting_class": jewel.starting_class,
            "corrupt_implicit": ci,
        }
    if isinstance(jewel, je.PaleSovereignsDemandJewel):
        return {
            "family": jewel.family,
            "socket_nid": jewel.socket_nid,
            "lesser_affinity": jewel.lesser_affinity,
            "moderate_affinity": jewel.moderate_affinity,
            "greater_affinity": jewel.greater_affinity,
            "corrupt_implicit": ci,
        }
    if isinstance(jewel, je.StandardRareJewel):
        return {
            "family": jewel.family,
            "socket_nid": jewel.socket_nid,
            "base_type": jewel.base_type,
            "mods": [
                {
                    "stat_key": r.stat_key,
                    "value": r.value,
                    "affix_type": r.affix_type,
                    "roll_quality": r.roll_quality,
                }
                for r in jewel.mods
            ],
            "has_liquid_contempt_fracture": jewel.has_liquid_contempt_fracture,
            "is_corrupted": bool(getattr(jewel, "is_corrupted", False)),
            "corrupt_implicit": ci,
        }
    raise TypeError(f"Unsupported jewel type: {type(jewel).__name__}")


def deserialize_jewel(data: Mapping[str, object]) -> je.Jewel:
    """Reconstruct a typed ``core.jewel_engine.Jewel`` from a serialized dict."""
    fam = str(data["family"])
    sid = str(data["socket_nid"])
    raw_ci = data.get("corrupt_implicit")
    ci = (
        je.CorruptImplicit(key=str(raw_ci["key"]), value=float(raw_ci.get("value", 1.0)))
        if isinstance(raw_ci, Mapping)
        else None
    )
    if fam == "from_nothing":
        return je.FromNothingJewel(keystone_name=str(data["keystone_name"]), socket_nid=sid, corrupt_implicit=ci)
    if fam == "controlled_metamorphosis":
        return je.ControlledMetamorphosisJewel(
            ring_name=str(data["ring_name"]),
            socket_nid=sid,
            all_ele_res_penalty=float(data["all_ele_res_penalty"]),  # type: ignore[arg-type]
            chaos_res_penalty=float(data.get("chaos_res_penalty", 0.0)),  # type: ignore[arg-type]
            corrupt_implicit=ci,
        )
    if fam == "time_lost":

        def _deser_grant(g: Mapping[str, object]) -> je.TimeLostGrant:
            return je.TimeLostGrant(
                stat_key=str(g["stat_key"]),
                value=float(g["value"]),  # type: ignore[arg-type]
                affix_type=str(g.get("affix_type", "prefix")),  # type: ignore[arg-type]
                target=str(g.get("target", "notable")),  # type: ignore[arg-type]
                name=str(g.get("name", "")),
                mod_family=str(g.get("mod_family", "")),
                description_match=str(g.get("description_match", "")),
            )

        raw_dm = data.get("desecrated_mod")
        return je.TimeLostJewel(
            base_type=str(data["base_type"]),  # type: ignore[arg-type]
            socket_nid=sid,
            radius_tier=str(data.get("radius_tier", "small")),  # type: ignore[arg-type]
            small_effect_pct=float(data.get("small_effect_pct", 0.0)),  # type: ignore[arg-type]
            notable_effect_pct=float(data.get("notable_effect_pct", 0.0)),  # type: ignore[arg-type]
            small_grants=tuple(_deser_grant(x) for x in data.get("small_grants", ())),  # type: ignore[union-attr]
            notable_grants=tuple(_deser_grant(x) for x in data.get("notable_grants", ())),  # type: ignore[union-attr]
            desecrated_mod=_deser_grant(raw_dm) if isinstance(raw_dm, Mapping) else None,
            has_liquid_contempt_fracture=bool(data.get("has_liquid_contempt_fracture", False)),
            corrupt_implicit=ci,
        )
    if fam == "prism_of_belief":
        return je.PrismOfBeliefJewel(
            skill_name=str(data["skill_name"]),
            level_bonus=int(data["level_bonus"]),  # type: ignore[call-overload]
            socket_nid=sid,
            corrupt_implicit=ci,
        )
    if fam == "flesh_crucible":
        return je.FleshCrucibleJewel(
            keystone_name=str(data["keystone_name"]),
            penalty_type=str(data["penalty_type"]),  # type: ignore[arg-type]
            penalty_pct=float(data["penalty_pct"]),  # type: ignore[arg-type]
            socket_nid=sid,
            corrupt_implicit=ci,
        )
    if fam == "megalomaniac":
        return je.MegalomaniacJewel(
            notables=tuple(str(x) for x in data["notables"]),  # type: ignore[union-attr]
            socket_nid=sid,
            corrupt_implicit=ci,
        )
    if fam == "against_the_darkness":
        return je.AgainstTheDarknessJewel(
            socket_nid=sid,
            mods=tuple(
                je.AgainstTheDarknessModRoll(mod_key=str(r["mod_key"]), value=float(r["value"]))
                for r in data["mods"]  # type: ignore[union-attr]
            ),
            corrupt_implicit=ci,
        )
    if fam == "heart_of_the_well":
        return je.HeartOfTheWellJewel(
            socket_nid=sid,
            prefixes=tuple(
                je.HeartOfTheWellModRoll(mod_key=str(r["mod_key"]), value=float(r["value"]))
                for r in data.get("prefixes", ())  # type: ignore[union-attr]
            ),
            suffixes=tuple(
                je.HeartOfTheWellModRoll(mod_key=str(r["mod_key"]), value=float(r["value"]))
                for r in data.get("suffixes", ())  # type: ignore[union-attr]
            ),
            corrupt_implicit=ci,
        )
    if fam == "grand_spectrum":
        gs_ci: je.CorruptImplicit | str | None = str(raw_ci) if isinstance(raw_ci, str) else ci
        return je.GrandSpectrumJewel(
            variant=str(data["variant"]),  # type: ignore[arg-type]
            socket_nid=sid,
            corrupt_implicit=gs_ci,
        )
    if fam == "the_adorned":
        raw_pk = data.get("cultivated_penalty_key")
        return je.TheAdornedJewel(
            effect_pct=float(data["effect_pct"]),  # type: ignore[arg-type]
            rare_effect_pct=float(data.get("rare_effect_pct", 16.0)),  # type: ignore[arg-type]
            is_cultivated=bool(data.get("is_cultivated", False)),
            cultivated_penalty_key=str(raw_pk) if raw_pk is not None else None,
            cultivated_penalty_value=float(data.get("cultivated_penalty_value", 0.0)),  # type: ignore[arg-type]
            socket_nid=sid,
            corrupt_implicit=ci,
        )
    if fam == "heroic_tragedy":
        return je.HeroicTragedyJewel(
            leader=str(data["leader"]),
            seed=int(data["seed"]),  # type: ignore[call-overload]
            socket_nid=sid,
            corrupt_implicit=ci,
        )
    if fam == "undying_hate":
        return je.UndyingHateJewel(
            leader=str(data["leader"]),
            seed=int(data["seed"]),  # type: ignore[call-overload]
            socket_nid=sid,
            desecrated_mods=tuple(
                je.UndyingHateDesecratedRoll(mod_key=str(r["mod_key"]), value=float(r["value"]))
                for r in data.get("desecrated_mods", ())  # type: ignore[union-attr]
            ),
            corrupt_implicit=ci,
        )
    if fam == "voices":
        return je.VoicesJewel(
            sinister_sockets=int(data["sinister_sockets"]),  # type: ignore[call-overload]
            socket_nid=sid,
            allocated_sinister_sockets=tuple(str(x) for x in data.get("allocated_sinister_sockets", ())),  # type: ignore[union-attr]
            corrupt_implicit=ci,
        )
    if fam == "split_personality":
        return je.SplitPersonalityJewel(
            starting_class=str(data["starting_class"]),
            socket_nid=sid,
            corrupt_implicit=ci,
        )
    if fam == "pale_sovereigns_demand":
        raw_ga = data.get("greater_affinity")
        return je.PaleSovereignsDemandJewel(
            lesser_affinity=str(data["lesser_affinity"]),
            moderate_affinity=str(data["moderate_affinity"]),
            greater_affinity=str(raw_ga) if raw_ga is not None else None,
            socket_nid=sid,
            corrupt_implicit=ci,
        )
    if fam == "standard_rare":
        return je.StandardRareJewel(
            base_type=str(data["base_type"]),  # type: ignore[arg-type]
            socket_nid=sid,
            mods=tuple(
                je.RareJewelMod(
                    stat_key=str(r["stat_key"]),
                    value=float(r["value"]),
                    affix_type=str(r.get("affix_type", "prefix")),  # type: ignore[arg-type]
                    roll_quality=float(r.get("roll_quality", 0.65)),
                )
                for r in data.get("mods", ())  # type: ignore[union-attr]
            ),
            has_liquid_contempt_fracture=bool(data.get("has_liquid_contempt_fracture", False)),
            is_corrupted=bool(data.get("is_corrupted", False)),
            corrupt_implicit=ci,
        )
    raise ValueError(f"Unknown serialized jewel family: {fam!r}")


# ===========================================================================
# 2. Jewel formatting & `.build` Passives Assembly (EN & zh-TW)
# ===========================================================================


def _format_corrupt_implicit_line(ci: je.CorruptImplicit) -> str:
    tmpl = _CORRUPT_IMPLICIT_TEMPLATES.get(ci.key)
    if tmpl is None:
        return f"{ci.key}: {_fmt_num(ci.value)}"
    return tmpl.format(v=_fmt_num(ci.value))


def _format_time_lost_grant_line(grant: je.TimeLostGrant, base_type: str, *, is_desecrated: bool = False) -> str:
    prefix = (
        "Small Passive Skills in Radius also grant "
        if grant.target == "small"
        else "Notable Passive Skills in Radius also grant "
    )
    specs = je.get_time_lost_mod_specs(base_type, desecrated_only=is_desecrated)
    for sp in specs:
        if (
            (not grant.mod_family or sp.mod_family == grant.mod_family)
            and (not grant.name or sp.name == grant.name)
            and (not grant.description_match or grant.description_match.casefold() in sp.description.casefold())
            and sp.target == grant.target
            and sp.affix_type == grant.affix_type
        ):
            return prefix + _subst_rolled_description(sp.description, grant.value)
    tmpl = _RARE_MOD_TEMPLATES.get(grant.stat_key, f"{grant.stat_key} +{{v}}")
    return prefix + tmpl.format(v=_fmt_num(grant.value))


def _format_rare_jewel_mod_line(base_type: str, mod: je.RareJewelMod) -> str:
    """Format a Standard Rare Jewel modifier prioritizing verbatim PoE2DB ``RareJewelPoolSpec.template``."""
    pool = je.load_standard_rare_jewel_pool().get(base_type, {})
    spec = pool.get(je.canonical_rare_jewel_stat_key(mod.stat_key))
    if spec is not None and spec.template:
        return _subst_rolled_description(spec.template, mod.value)
    tmpl = _RARE_MOD_TEMPLATES.get(mod.stat_key)
    if tmpl is not None:
        return tmpl.format(v=_fmt_num(mod.value))
    return f"{mod.stat_key} +{_fmt_num(mod.value)}"


def format_pob2_jewel(
    jewel: je.Jewel,
    geom: je.PassiveTreeGeometry | None = None,
    *,
    rare_name_prefix: str = "Rare",
) -> str:
    """Format any ``core.jewel_engine.Jewel`` as exact PoB2 item text (including ``Radius: Small`` headers)."""
    g = geom if geom is not None else je.get_default_geometry()
    imps: list[str] = []
    if jewel.corrupt_implicit is not None:
        imps.append(_format_corrupt_implicit_line(jewel.corrupt_implicit))

    if isinstance(jewel, je.FromNothingJewel):
        ks = g.canonical_keystone_name(jewel.keystone_name)
        lines = [
            "Rarity: UNIQUE",
            "From Nothing",
            "Diamond",
            "Item Level: 80",
            "Radius: Small",
            f"Implicits: {len(imps)}",
            *imps,
            f"Passives in Radius of {ks} can be Allocated without being connected to your tree",
            "Limited to: 1",
            "Corrupted",
        ]
        return "\n".join(lines)

    if isinstance(jewel, je.ControlledMetamorphosisJewel):
        ring_lbl = _RING_DISPLAY_NAMES.get(jewel.ring_name, jewel.ring_name)
        lines = [
            "Rarity: UNIQUE",
            "Controlled Metamorphosis",
            "Diamond",
            "Item Level: 80",
            "Radius: Variable",
            f"Implicits: {len(imps)}",
            *imps,
            f"Only affects Passives in {ring_lbl} Ring",
            "Passives in Radius can be Allocated without being connected to your tree",
            f"{_fmt_num(jewel.all_ele_res_penalty)}% to all Elemental Resistances",
            "Limited to: 1",
        ]
        if jewel.corrupt_implicit is not None:
            lines.append("Corrupted")
        return "\n".join(lines)

    if isinstance(jewel, je.TimeLostJewel):
        base_name = f"Time-Lost {jewel.base_type}"
        radius_prefix = {"small": "", "medium": "Greater ", "large": "Grand "}.get(jewel.radius_tier, "")
        title = f"{radius_prefix}{base_name}"
        mods: list[str] = []
        if jewel.radius_tier == "medium":
            mods.append("Upgrades Radius to Medium")
        elif jewel.radius_tier == "large":
            mods.append("Upgrades Radius to Large")
            mods.append("25% reduced Effect of Small Passive Skills in Radius")
        if jewel.small_effect_pct > 0.0:
            mods.append(f"{_fmt_num(jewel.small_effect_pct)}% increased Effect of Small Passive Skills in Radius")
        if jewel.notable_effect_pct > 0.0:
            mods.append(f"{_fmt_num(jewel.notable_effect_pct)}% increased Effect of Notable Passive Skills in Radius")
        for gr in jewel.small_grants:
            mods.append(_format_time_lost_grant_line(gr, jewel.base_type, is_desecrated=False))
        for gr in jewel.notable_grants:
            mods.append(_format_time_lost_grant_line(gr, jewel.base_type, is_desecrated=False))
        if jewel.desecrated_mod is not None:
            mods.append(_format_time_lost_grant_line(jewel.desecrated_mod, jewel.base_type, is_desecrated=True))
        lines = [
            "Rarity: RARE",
            title,
            base_name,
            "Item Level: 80",
            "Radius: Small",
            f"Implicits: {len(imps)}",
            *imps,
            *mods,
        ]
        if jewel.corrupt_implicit is not None:
            lines.append("Corrupted")
        return "\n".join(lines)

    if isinstance(jewel, je.PrismOfBeliefJewel):
        sk = je.canonicalize_poe2_skill_name(jewel.skill_name)
        lines = [
            "Rarity: UNIQUE",
            "Prism of Belief",
            "Diamond",
            "Item Level: 80",
            f"Implicits: {len(imps)}",
            *imps,
            f"+{jewel.level_bonus} to Level of all {sk} Skills",
            "Limited to: 1",
            "Corrupted",
        ]
        return "\n".join(lines)

    if isinstance(jewel, je.FleshCrucibleJewel):
        ks = g.canonical_keystone_name(jewel.keystone_name)
        pen_lbl = _FLESH_CRUCIBLE_PENALTY_LABELS.get(jewel.penalty_type, jewel.penalty_type)
        lines = [
            "Rarity: UNIQUE",
            "Flesh Crucible",
            "Diamond",
            "Item Level: 80",
            f"Implicits: {len(imps)}",
            *imps,
            f"Allocates {ks}",
            f"{_fmt_num(jewel.penalty_pct)}% less {pen_lbl}",
            "Limited to: 1",
            "Corrupted",
        ]
        return "\n".join(lines)

    if isinstance(jewel, je.MegalomaniacJewel):
        notable_lines = []
        for entry in jewel.notables:
            nid = g.resolve_anointable_notable_nid(entry)
            nm = str(g.anointable_notables[nid].get("name", entry))
            notable_lines.append(f"Allocates {nm}")
        lines = [
            "Rarity: UNIQUE",
            "Megalomaniac",
            "Diamond",
            "Item Level: 80",
            f"Implicits: {len(imps)}",
            *imps,
            *notable_lines,
            "Limited to: 1",
            "Corrupted",
        ]
        return "\n".join(lines)

    if isinstance(jewel, je.AgainstTheDarknessJewel):
        mod_lines = [
            _subst_rolled_description(je.AGAINST_THE_DARKNESS_MODS[roll.mod_key].description, roll.value)
            for roll in jewel.mods
        ]
        lines = [
            "Rarity: UNIQUE",
            "Against the Darkness",
            "Time-Lost Diamond",
            "Item Level: 80",
            "Radius: Small",
            f"Implicits: {len(imps)}",
            *imps,
            *mod_lines,
            "Limited to: 1",
        ]
        if jewel.corrupt_implicit is not None:
            lines.append("Corrupted")
        return "\n".join(lines)

    if isinstance(jewel, je.HeartOfTheWellJewel):
        mod_lines = [
            _subst_rolled_description(je.HEART_OF_THE_WELL_PREFIXES[r.mod_key].description, r.value)
            for r in jewel.prefixes
        ] + [
            _subst_rolled_description(je.HEART_OF_THE_WELL_SUFFIXES[r.mod_key].description, r.value)
            for r in jewel.suffixes
        ]
        lines = [
            "Rarity: UNIQUE",
            "Heart of the Well",
            "Diamond",
            "Item Level: 80",
            f"Implicits: {len(imps)}",
            *imps,
            *mod_lines,
            "Limited to: 1",
        ]
        if jewel.corrupt_implicit is not None:
            lines.append("Corrupted")
        return "\n".join(lines)

    if isinstance(jewel, je.GrandSpectrumJewel):
        _gs_lines = {
            "ruby": "2% increased Maximum Life per socketed Grand Spectrum",
            "emerald": "2% increased Spirit per socketed Grand Spectrum",
            "sapphire": "+6% to all Elemental Resistances per socketed Grand Spectrum",
        }
        gs_imps = [jewel.corrupt_implicit] if isinstance(jewel.corrupt_implicit, str) else imps
        lines = [
            "Rarity: UNIQUE",
            "Grand Spectrum",
            jewel.variant.title(),
            "Item Level: 80",
            f"Implicits: {len(gs_imps)}",
            *gs_imps,
            _gs_lines[jewel.variant],
            "Limited to: 3",
        ]
        if gs_imps:
            lines.append("Corrupted")
        return "\n".join(lines)

    if isinstance(jewel, je.TheAdornedJewel):
        if jewel.is_cultivated:
            adorned_lines = [
                f"{_fmt_num(jewel.rare_effect_pct)}% increased Effect of Jewel Socket Passive Skills containing Corrupted Rare Jewels"
            ]
            if jewel.cultivated_penalty_key and jewel.cultivated_penalty_key in je.THE_ADORNED_CULTIVATED_PENALTIES:
                _sk, _sgn, pos_tmpl, neg_tmpl = je.THE_ADORNED_CULTIVATED_PENALTIES[jewel.cultivated_penalty_key]
                pv = float(jewel.cultivated_penalty_value)
                if pv < 0.0:
                    adorned_lines.append(neg_tmpl.format(av=_fmt_num(abs(pv))))
                else:
                    adorned_lines.append(pos_tmpl.format(v=_fmt_num(pv)))
        else:
            adorned_lines = [
                f"{_fmt_num(jewel.effect_pct)}% increased Effect of Jewel Socket Passive Skills containing Corrupted Magic Jewels"
            ]
        lines = [
            "Rarity: UNIQUE",
            "The Adorned",
            "Diamond",
            "Item Level: 80",
            f"Implicits: {len(imps)}",
            *imps,
            *adorned_lines,
            "Limited to: 1",
            "Corrupted",
        ]
        return "\n".join(lines)

    if isinstance(jewel, je.HeroicTragedyJewel):
        lines = [
            "Rarity: UNIQUE",
            "Heroic Tragedy",
            "Timeless Jewel",
            "Item Level: 80",
            "Radius: Very Large",
            f"Implicits: {len(imps)}",
            *imps,
            f"Remembrancing {jewel.seed} songworthy deeds by the line of {jewel.leader}",
            "Passives in radius are Conquered by the Kalguur",
            "Historic",
        ]
        if jewel.corrupt_implicit is not None:
            lines.append("Corrupted")
        return "\n".join(lines)

    if isinstance(jewel, je.UndyingHateJewel):
        des_lines = [
            _subst_rolled_description(je.UNDYING_HATE_DESECRATED_MODS[r.mod_key].description, r.value)
            for r in jewel.desecrated_mods
            if r.mod_key in je.UNDYING_HATE_DESECRATED_MODS
        ]
        lines = [
            "Rarity: UNIQUE",
            "Undying Hate",
            "Timeless Jewel",
            "Item Level: 80",
            "Radius: Very Large",
            f"Implicits: {len(imps)}",
            *imps,
            f"Glorifying the defilement of {jewel.seed} souls in tribute to {jewel.leader}",
            "Passives in radius are Conquered by the Abyssals",
            *des_lines,
            "Desecration makes this item unstable",
            "Historic",
        ]
        if jewel.corrupt_implicit is not None:
            lines.append("Corrupted")
        return "\n".join(lines)

    if isinstance(jewel, je.VoicesJewel):
        lines = [
            "Rarity: UNIQUE",
            "Voices",
            "Sapphire",
            "Item Level: 80",
            f"Implicits: {len(imps)}",
            *imps,
            f"Allocates {jewel.sinister_sockets} Sinister Jewel sockets",
            "Limited to: 1",
            "Corrupted",
        ]
        return "\n".join(lines)

    if isinstance(jewel, je.SplitPersonalityJewel):
        lines = [
            "Rarity: UNIQUE",
            "Split Personality",
            "Ruby",
            "Item Level: 80",
            f"Implicits: {len(imps)}",
            *imps,
            f"Can Allocate Passive Skills from the {jewel.starting_class}'s starting point",
            "Limited to: 1",
            "Corrupted",
        ]
        return "\n".join(lines)

    if isinstance(jewel, je.PaleSovereignsDemandJewel):
        aff_lines = [f"Grants {aff.title()}" for aff in jewel.active_affinities]
        lines = [
            "Rarity: UNIQUE",
            "Pale Sovereign's Demand",
            "Diamond",
            "Item Level: 80",
            f"Implicits: {len(imps)}",
            *imps,
            *aff_lines,
            "Limited to: 1",
        ]
        if jewel.corrupt_implicit is not None:
            lines.append("Corrupted")
        return "\n".join(lines)

    if isinstance(jewel, je.StandardRareJewel):
        mod_lines = [_format_rare_jewel_mod_line(jewel.base_type, mod) for mod in jewel.mods]
        is_corr_magic = je.is_corrupted_magic_jewel(jewel)
        lines = [
            "Rarity: MAGIC" if is_corr_magic else "Rarity: RARE",
            f"{rare_name_prefix} {jewel.base_type}",
            jewel.base_type,
            "Item Level: 80",
            f"Implicits: {len(imps)}",
            *imps,
            *mod_lines,
        ]
        if jewel.corrupt_implicit is not None or bool(getattr(jewel, "is_corrupted", False)):
            lines.append("Corrupted")
        return "\n".join(lines)

    raise TypeError(f"Unsupported jewel type: {type(jewel).__name__}")


def format_build_jewel_note(
    jewel: je.Jewel,
    geom: je.PassiveTreeGeometry | None = None,
    *,
    rare_name_prefix: str = "Rare",
    translator: Callable[[str], str] | None = None,
) -> tuple[str | None, str]:
    """Return ``(unique_name_or_None, additional_text)`` for a ``.build`` jewel-socket passive entry."""
    pob_lines = format_pob2_jewel(jewel, geom=geom, rare_name_prefix=rare_name_prefix).splitlines()
    rarity = pob_lines[0].replace("Rarity: ", "").strip()
    name = pob_lines[1].strip()
    base = pob_lines[2].strip()
    imp_idx = next(i for i, ln in enumerate(pob_lines) if ln.startswith("Implicits:"))
    body_lines = [ln for ln in pob_lines[imp_idx + 1 :] if not ln.startswith("Limited to:")]
    if translator is not None:
        body_lines = [translator(ln) for ln in body_lines]
        disp_name = translator(name)
        disp_base = translator(base)
    else:
        disp_name, disp_base = name, base
    unique_name = name if rarity == "UNIQUE" else None
    u_lbl = translator("UNIQUE JEWEL:") if translator is not None else "UNIQUE JEWEL:"
    r_lbl = translator("JEWEL:") if translator is not None else "JEWEL:"
    header = (
        f"<orange>{{{u_lbl}}} {disp_name} ({disp_base})"
        if unique_name
        else f"<green>{{{r_lbl}}} {disp_name} ({disp_base})"
    )
    return unique_name, header + ("\n" + "\n".join(body_lines) if body_lines else "")


def _disconnected_source_note(
    nid: str,
    custom_jewels: Sequence[je.Jewel],
    geom: je.PassiveTreeGeometry,
    *,
    translator: Callable[[str], str] | None = None,
) -> str | None:
    sid = str(nid)
    for jw in custom_jewels:
        if isinstance(jw, je.FromNothingJewel):
            if sid in geom.from_nothing_allocatable(jw.keystone_name):
                ks = geom.canonical_keystone_name(jw.keystone_name)
                note = f"Allocated via From Nothing ({ks})"
                return translator(note) if translator is not None else note
        elif isinstance(jw, je.ControlledMetamorphosisJewel) and sid in geom.controlled_metamorphosis_allocatable(
            jw.socket_nid, jw.ring_name
        ):
            rlbl = _RING_DISPLAY_NAMES.get(jw.ring_name, jw.ring_name)
            note = f"Allocated via Controlled Metamorphosis ({rlbl} Ring)"
            return translator(note) if translator is not None else note
    return None


def _validate_exported_jewels(
    custom_jewels: Sequence[je.Jewel],
    allocated_tree_nodes: set[str],
    geom: je.PassiveTreeGeometry,
) -> dict[str, je.Jewel]:
    """Validate duplicate sockets, socket allocation/eligibility, and Limit: 1 unique caps BEFORE export."""
    jewel_by_sock: dict[str, je.Jewel] = {}
    unique_counts: dict[str, int] = {}
    errors: list[str] = []

    for idx, jw in enumerate(custom_jewels):
        sid = str(jw.socket_nid)
        if sid not in geom.regular_jewel_sockets:
            errors.append(f"Jewel #{idx} ({jw.family}): socket {sid!r} is not a regular PoE2 1.0 jewel socket")
        elif sid not in allocated_tree_nodes:
            errors.append(f"Jewel #{idx} ({jw.family}): socket {sid!r} is not allocated in stage passive tree")
        elif sid in jewel_by_sock:
            errors.append(
                f"Duplicate jewel socket {sid!r}: occupied by both {jewel_by_sock[sid].family!r} and {jw.family!r}"
            )
        else:
            jewel_by_sock[sid] = jw

        if jw.unique_limit is not None:
            unique_counts[jw.family] = unique_counts.get(jw.family, 0) + 1
            if unique_counts[jw.family] > jw.unique_limit:
                errors.append(
                    f"Unique jewel family {jw.family!r} exceeds Limit: {jw.unique_limit} ({unique_counts[jw.family]} equipped)"
                )

        mech_errs = je.validate_jewel_mechanics(jw, geom)
        for me in mech_errs:
            errors.append(f"Jewel #{idx} ({jw.family}): {me}")

    if errors:
        raise ValueError(f"Illegal jewel loadout for export: {errors}")
    return jewel_by_sock


def build_stage_passives_with_jewels(
    reg_nodes: Sequence[str | int],
    asc_nodes: Sequence[str | int],
    travel_map: Mapping[str, str],
    custom_jewels: Sequence[je.Jewel] = (),
    *,
    disconnected_nodes: Sequence[str | int] = (),
    ws1_nodes: Iterable[str | int] = (),
    ws2_nodes: Iterable[str | int] = (),
    asc_notes: Mapping[str | int, str] | None = None,
    travel_labels: Mapping[str, str] | None = None,
    translator: Callable[[str], str] | None = None,
    rare_name_prefix: str = "Rare",
    verify_disconnected: bool = True,
    geom: je.PassiveTreeGeometry | None = None,
    hash_to_id: Mapping[str, str] | None = None,
    level_interval: tuple[int, int] = (1, 100),
) -> list[dict]:
    """Assemble schema-valid ``.build`` ``passives`` entries for EN or ``zh-TW`` with jewel & disconnected checks.

    Validates duplicate sockets, unique ``Limit: 1`` exclusivity, socket allocation (including WS1/WS2 nodes),
    travel attribute codes, unknown node IDs, and (when ``verify_disconnected=True``) disconnected-node unlock
    legality via ``core.jewel_engine.PassiveTreeGeometry.validate_disconnected_allocations``.
    """
    g = geom if geom is not None else je.get_default_geometry()
    labels_norm = {
        str(k).strip().lower(): str(v)
        for k, v in (DEFAULT_TRAVEL_LABELS_EN if travel_labels is None else travel_labels).items()
    }
    disc_set = {str(n) for n in disconnected_nodes}
    reg_set = {str(n) for n in reg_nodes}
    ws1_set = {str(n) for n in ws1_nodes}
    ws2_set = {str(n) for n in ws2_nodes}
    asc_list = [str(n) for n in asc_nodes]

    # Include WS1/WS2 nodes in base tree so sockets allocated on weapon sets are recognized, and do NOT strip
    # `disc_set` so `validate_disconnected_allocations` catches overlap if a node is listed in both!
    base_tree_nodes = reg_set | ws1_set | ws2_set
    jewel_by_sock = _validate_exported_jewels(custom_jewels, base_tree_nodes, g)

    if verify_disconnected and disc_set:
        rep = g.validate_disconnected_allocations(
            base_tree_nodes,
            disc_set,
            custom_jewels,
        )
        if not rep.valid:
            raise ValueError(
                f"Illegal disconnected passive allocation(s): illegal={sorted(rep.illegal_nodes)}, "
                f"chained={sorted(rep.chained_nodes)}, errors={list(rep.errors)}"
            )

    def _node_pid(nid: str) -> str:
        if hash_to_id is not None and nid in hash_to_id:
            return hash_to_id[nid]
        node = g.nodes.get(nid)
        if node and node.get("id"):
            return str(node["id"])
        raise ValueError(f"Unknown passive node ID {nid!r} (not found in tree or hash_to_id)")

    travel_norm: dict[str, str] = {}
    for k, val in travel_map.items():
        code = str(val).strip().lower()
        if code not in TRAVEL_EFFECT_ID:
            raise ValueError(
                f"Invalid travel attribute code {val!r} on node {k!r}; expected one of {sorted(TRAVEL_EFFECT_ID)}"
            )
        travel_norm[str(k)] = code

    all_reg = sorted(
        reg_set | disc_set | ws1_set | ws2_set, key=lambda x: (0, int(x), "") if x.isdigit() else (1, 0, x)
    )
    passives_arr: list[dict] = []
    seen_pids: set[str] = set()
    iv = [int(level_interval[0]), int(level_interval[1])]

    for nid in all_reg:
        pid = _node_pid(nid)
        if pid in seen_pids:
            continue
        seen_pids.add(pid)
        entry: dict = {"id": pid, "level_interval": list(iv)}
        if nid in ws1_set and nid not in ws2_set:
            entry["weapon_set"] = 1
        elif nid in ws2_set and nid not in ws1_set:
            entry["weapon_set"] = 2

        node = g.nodes.get(nid, {})
        if node.get("isGenericAttribute") and nid in travel_norm:
            tc = travel_norm[nid]
            raw_lbl = labels_norm.get(tc, DEFAULT_TRAVEL_LABELS_EN[tc])
            entry["additional_text"] = (
                translator(raw_lbl) if (translator is not None and travel_labels is None) else raw_lbl
            )
        elif nid in jewel_by_sock:
            uname, txt = format_build_jewel_note(
                jewel_by_sock[nid],
                geom=g,
                rare_name_prefix=rare_name_prefix,
                translator=translator,
            )
            if uname:
                entry["unique_name"] = uname
            entry["additional_text"] = txt
        elif nid in disc_set:
            src_note = _disconnected_source_note(nid, custom_jewels, g, translator=translator)
            if src_note:
                entry["additional_text"] = src_note
        passives_arr.append(entry)

    asc_note_map = {str(k): str(v) for k, v in (asc_notes or {}).items()}
    for nid in asc_list:
        pid = _node_pid(nid)
        if pid in seen_pids:
            continue
        seen_pids.add(pid)
        entry = {"id": pid, "level_interval": list(iv)}
        if nid in ws1_set and nid not in ws2_set:
            entry["weapon_set"] = 1
        elif nid in ws2_set and nid not in ws1_set:
            entry["weapon_set"] = 2
        if nid in asc_note_map:
            entry["additional_text"] = asc_note_map[nid]
        passives_arr.append(entry)

    return passives_arr


# ===========================================================================
# 3. Inventory Slot Builder & `.build` Document Assembler
# ===========================================================================


def make_inventory_slot(
    inventory_id: str,
    additional_text: str,
    *,
    slot_x: int = 0,
    slot_y: int = 0,
    level_interval: tuple[int, int] = (1, 100),
    unique_name: str | None = None,
) -> dict:
    """Create a schema-valid ``.build`` ``BuildItem`` inventory slot entry."""
    obj: dict = {
        "inventory_id": str(inventory_id),
        "slot_x": int(slot_x),
        "slot_y": int(slot_y),
        "level_interval": [int(level_interval[0]), int(level_interval[1])],
        "additional_text": str(additional_text),
    }
    if unique_name:
        obj["unique_name"] = str(unique_name)
    return obj


def build_inventory_slots(
    slots: Sequence[
        Mapping[str, object] | tuple[str, str] | tuple[str, str, int, int] | tuple[str, str, int, int, str | None]
    ],
    *,
    default_level_interval: tuple[int, int] = (1, 100),
) -> list[dict]:
    """Normalize a list of slot dicts or tuples into schema-valid ``inventory_slots`` entries."""
    out: list[dict] = []
    for entry in slots:
        if isinstance(entry, Mapping):
            iv_raw = entry.get("level_interval", default_level_interval)
            iv = (int(iv_raw[0]), int(iv_raw[1]))  # type: ignore[index]
            out.append(
                make_inventory_slot(
                    str(entry["inventory_id"]),
                    str(entry.get("additional_text", "")),
                    slot_x=int(entry.get("slot_x", 0)),  # type: ignore[call-overload]
                    slot_y=int(entry.get("slot_y", 0)),  # type: ignore[call-overload]
                    level_interval=iv,
                    unique_name=str(entry["unique_name"]) if entry.get("unique_name") else None,
                )
            )
        elif len(entry) == 2:
            inv_id, txt = entry
            out.append(make_inventory_slot(inv_id, txt, level_interval=default_level_interval))
        elif len(entry) == 4:
            inv_id, txt, sx_i, sy_i = entry
            out.append(
                make_inventory_slot(inv_id, txt, slot_x=sx_i, slot_y=sy_i, level_interval=default_level_interval)
            )
        elif len(entry) == 5:
            inv_id, txt, sx_i, sy_i, uname = entry
            out.append(
                make_inventory_slot(
                    inv_id, txt, slot_x=sx_i, slot_y=sy_i, level_interval=default_level_interval, unique_name=uname
                )
            )
        else:
            raise TypeError(f"Unsupported inventory slot entry: {entry!r}")
    return out


def check_balanced_braces(text: str, *, label: str = "text") -> None:
    """Verify PoE2 BuildPlanner markup braces ``{}`` are strictly balanced (never negative depth)."""
    depth = 0
    for idx, ch in enumerate(text):
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth < 0:
                raise ValueError(f"Unbalanced closing '}}' at index {idx} in {label}")
    if depth != 0:
        raise ValueError(f"Unbalanced '{{}}' braces in {label}: {text.count('{')} '{{' vs {text.count('}')} '}}'")


def assemble_build_stage_doc(
    *,
    name: str,
    ascendancy: str,
    passives: list[dict],
    skills: list[dict],
    inventory_slots: list[dict],
    description: str = "",
    author: str | None = None,
    link: str | None = None,
    validate_schema: bool = True,
    check_braces: bool = True,
    schema_path: Path = _P.BUILD_SCHEMA_JSON,
) -> dict:
    """Assemble a ``.build`` stage document, check balanced ``{}`` braces, and validate against Draft 2020-12 schema."""
    doc: dict[str, object] = {"name": str(name)}
    if author:
        doc["author"] = str(author)
    if link:
        doc["link"] = str(link)
    if description:
        doc["description"] = str(description)
    if ascendancy:
        doc["ascendancy"] = str(ascendancy)
    doc["passives"] = list(passives)
    doc["skills"] = list(skills)
    doc["inventory_slots"] = list(inventory_slots)

    if check_braces:
        if description:
            check_balanced_braces(description, label=f"{name}.description")
        for idx, p in enumerate(passives):
            if isinstance(p, Mapping) and p.get("additional_text"):
                check_balanced_braces(str(p["additional_text"]), label=f"{name}.passives[{idx}]")
        for idx, sk in enumerate(skills):
            if isinstance(sk, Mapping):
                if sk.get("additional_text"):
                    check_balanced_braces(str(sk["additional_text"]), label=f"{name}.skills[{idx}]")
                for sidx, sup in enumerate(sk.get("support_skills") or ()):
                    if isinstance(sup, Mapping) and sup.get("additional_text"):
                        check_balanced_braces(
                            str(sup["additional_text"]), label=f"{name}.skills[{idx}].support_skills[{sidx}]"
                        )
        for idx, sl in enumerate(inventory_slots):
            if isinstance(sl, Mapping) and sl.get("additional_text"):
                check_balanced_braces(str(sl["additional_text"]), label=f"{name}.inventory_slots[{idx}]")

    if validate_schema:
        schema = load_build_schema(schema_path)
        validator = jsonschema.Draft202012Validator(schema)
        errs = sorted(validator.iter_errors(doc), key=lambda e: list(e.absolute_path))
        if errs:
            msgs = [f"{list(e.absolute_path)}: {e.message}" for e in errs[:5]]
            raise ValueError(f".build schema validation failed for {name!r}: {msgs}")

    return doc


# ===========================================================================
# 4. PoB2 XML Skill-Set & Weapon-Set Exporter (self-validated!)
# ===========================================================================


@dataclass(frozen=True)
class PobSkillSpec:
    """One PoB2 ``<Skill>`` group with explicit weapon-set bindings (emits strict lowercase ``true``/``false``)."""

    name: str
    level: int = 20
    quality: int = 20
    supports: tuple[str, ...] = ()
    enabled: bool = True
    label: str | None = None
    weapon_sets: frozenset[int] = frozenset({1, 2})
    gem_id_override: str | None = None
    support_level: int = 1
    support_quality: int = 0
    support_level_overrides: Mapping[str, int] | None = None
    support_quality_overrides: Mapping[str, int] | None = None


@dataclass(frozen=True)
class PobStageSpec:
    """One stage/spec bundle for ``build_pob2_xml_with_weapon_sets``."""

    title: str
    char_level: int
    class_id: int
    ascend_class_id: int
    nodes: Sequence[str | int]
    skills: Sequence[PobSkillSpec]
    travel_map: Mapping[str, str] = None  # type: ignore[assignment]
    extra_mastery_effects: Sequence[tuple[int, int]] = ()
    ws1_nodes: Sequence[str | int] = ()
    ws2_nodes: Sequence[str | int] = ()
    items_by_slot: Mapping[str, str] = None  # type: ignore[assignment]
    jewels: Sequence[je.Jewel] = ()
    use_second_weapon_set: bool = False
    point_budget: int | None = None
    variant_overrides: Mapping[str | int, int] | Sequence[tuple[str | int, int]] = ()

    def __post_init__(self) -> None:
        if self.travel_map is None:
            object.__setattr__(self, "travel_map", {})
        if self.items_by_slot is None:
            object.__setattr__(self, "items_by_slot", {})
        if self.variant_overrides is None:
            object.__setattr__(self, "variant_overrides", ())


def format_skill_weapon_set_attrs(
    weapon_sets: Iterable[int],
    *,
    num_weapon_sets: int = 2,
) -> dict[str, str]:
    """Return strict lowercase ``{'set1': 'true'|'false', 'set2': 'true'|'false', ...}`` attributes for PoB2 XML."""
    active = {int(ws) for ws in weapon_sets}
    return {f"set{i}": ("true" if i in active else "false") for i in range(1, num_weapon_sets + 1)}


def encode_pob_code(xml_str: str) -> str:
    """Compress and URL-safe base64-encode PoB2 XML into a ``.pob2.txt`` share code."""
    return base64.urlsafe_b64encode(zlib.compress(xml_str.encode("utf-8"), 9)).decode("ascii")


def decode_pob_code(code: str) -> str:
    """Decode a ``.pob2.txt`` share code back into UTF-8 XML text."""
    s = code.strip()
    padded = s + "=" * (-len(s) % 4)
    return zlib.decompress(base64.urlsafe_b64decode(padded.encode("ascii"))).decode("utf-8")


def build_pob2_xml_with_weapon_sets(
    stages: Sequence[PobStageSpec],
    *,
    class_name: str,
    ascend_class_name: str,
    player_stats: Mapping[str, object] | None = None,
    notes: str = "",
    active_stage_index: int | None = None,
    resistance_penalty: int = -60,
    num_weapon_sets: int = 2,
    gem_meta_map: Mapping[str, gm.GemMeta] | None = None,
    geom: je.PassiveTreeGeometry | None = None,
    validate: bool = True,
) -> str:
    """Emit a multi-stage PoB2 XML document with strict lowercase ``set1``/``set2`` flags and self-validation.

    When ``validate=True`` (default), validates the emitted XML AND its encoded ``.pob2.txt`` share code against
    ``core.validators.validate_pob_xml_export`` (including every skill's declared weapon-set bindings).
    """
    if not stages:
        raise ValueError("At least one PobStageSpec is required")

    active_idx = active_stage_index if active_stage_index is not None else len(stages)
    if not (1 <= active_idx <= len(stages)):
        raise ValueError(f"active_stage_index={active_idx} out of range 1..{len(stages)}")
    active_stage = stages[active_idx - 1]
    g = geom if geom is not None else je.get_default_geometry()

    root = ET.Element("PathOfBuilding2")
    build_el = ET.SubElement(
        root,
        "Build",
        level=str(active_stage.char_level),
        targetVersion="0_1",
        className=str(class_name),
        ascendClassName=str(ascend_class_name),
        mainSocketGroup="1",
        viewMode="TREE",
    )
    for stat_k, stat_v in (player_stats or {}).items():
        ET.SubElement(build_el, "PlayerStat", stat=str(stat_k), value=str(stat_v))

    # Build <Skills> with strict lowercase set1/set2 attributes and per-occurrence validation records
    skills_el = ET.SubElement(root, "Skills", activeSkillSet=str(active_idx))
    declared_occurrences: dict[str, list[tuple[str, frozenset[int]]]] = {}
    unique_declared_bindings: dict[str, dict[str, frozenset[int]]] = {}

    for idx, st in enumerate(stages, start=1):
        ss_id = str(idx)
        ss_el = ET.SubElement(skills_el, "SkillSet", id=ss_id, title=st.title)
        occ_list: list[tuple[str, frozenset[int]]] = []
        name_counts: dict[str, int] = {}
        for sk in st.skills:
            ws_attrs = format_skill_weapon_set_attrs(sk.weapon_sets, num_weapon_sets=num_weapon_sets)
            sk_attrs = {
                "enabled": "true" if sk.enabled else "false",
                "mainActiveSkill": "1",
                "label": sk.label if sk.label is not None else sk.name,
                **ws_attrs,
            }
            sk_el = ET.SubElement(ss_el, "Skill", **sk_attrs)
            gid = sk.gem_id_override or gm.get_gem_meta(sk.name, meta=gem_meta_map).metadata_id
            ET.SubElement(
                sk_el,
                "Gem",
                nameSpec=sk.name,
                gemId=gid,
                level=str(sk.level),
                quality=str(sk.quality),
                enabled="true" if sk.enabled else "false",
            )
            for sn in sk.supports:
                sgid = gm.get_gem_meta(sn, meta=gem_meta_map).metadata_id
                s_lv = (
                    int(sk.support_level_overrides[sn])
                    if sk.support_level_overrides and sn in sk.support_level_overrides
                    else int(sk.support_level)
                )
                s_q = (
                    int(sk.support_quality_overrides[sn])
                    if sk.support_quality_overrides and sn in sk.support_quality_overrides
                    else int(sk.support_quality)
                )
                ET.SubElement(
                    sk_el,
                    "Gem",
                    nameSpec=sn,
                    gemId=sgid,
                    level=str(s_lv),
                    quality=str(s_q),
                    enabled="true" if sk.enabled else "false",
                )
            occ_list.append((sk.name, frozenset(int(w) for w in sk.weapon_sets)))
            name_counts[sk.name] = name_counts.get(sk.name, 0) + 1
        if occ_list:
            declared_occurrences[ss_id] = occ_list
            # Only pass non-duplicated skill names to name-keyed validator; repeated skill names are validated
            # per-occurrence below so two weapon-set copies of the same skill never overwrite each other!
            uniq_map = {nm: ws for nm, ws in occ_list if name_counts[nm] == 1}
            if uniq_map:
                unique_declared_bindings[ss_id] = uniq_map

    # Build <Items> and socket maps (validating duplicate sockets & Limit: 1 before emitting!)
    use_ws2_global = "true" if active_stage.use_second_weapon_set else "false"
    items_el = ET.SubElement(root, "Items", activeItemSet=str(active_idx), useSecondWeaponSet=use_ws2_global)
    item_id = 1
    socket_maps: dict[int, dict[str, int]] = {}

    for idx, st in enumerate(stages, start=1):
        stage_all_nodes = {str(n) for n in st.nodes} | {str(n) for n in st.ws1_nodes} | {str(n) for n in st.ws2_nodes}
        if st.jewels:
            _validate_exported_jewels(st.jewels, stage_all_nodes, g)

        iset_el = ET.SubElement(
            items_el,
            "ItemSet",
            id=str(idx),
            title=st.title,
            useSecondWeaponSet="true" if st.use_second_weapon_set else "false",
        )
        smap: dict[str, int] = {}
        for slot_name, item_txt in st.items_by_slot.items():
            iel = ET.SubElement(items_el, "Item", id=str(item_id))
            iel.text = "\n" + item_txt.strip() + "\n"
            ET.SubElement(iset_el, "Slot", name=slot_name, itemId=str(item_id))
            item_id += 1
        for jw in sorted(
            st.jewels, key=lambda x: (0, int(x.socket_nid), "") if x.socket_nid.isdigit() else (1, 0, x.socket_nid)
        ):
            iel = ET.SubElement(items_el, "Item", id=str(item_id))
            iel.text = "\n" + format_pob2_jewel(jw, geom=g) + "\n"
            ET.SubElement(iset_el, "Slot", name=f"Jewel {jw.socket_nid}", itemId=str(item_id))
            smap[jw.socket_nid] = item_id
            item_id += 1
        socket_maps[idx] = smap

    # Build <Tree>
    tree_el = ET.SubElement(root, "Tree", activeSpec=str(active_idx))
    expected_spec_overrides: list[
        tuple[list[str], list[str], list[str], list[tuple[str, str]], list[tuple[str, int]]]
    ] = []

    def _nid_sort_key(nid: str) -> tuple[int, int, str]:
        return (0, int(nid), "") if nid.isdigit() else (1, 0, nid)

    def _valid_variant_effect_ids(node: Mapping[str, object]) -> set[int]:
        return {
            int(ve["effect"])
            for ve in (node.get("variantEffects") or ())  # type: ignore[union-attr]
            if isinstance(ve, Mapping) and "effect" in ve
        }

    def _record_me(me_pairs: list[str], me_seen: set[tuple[str, int]], nid_str: str, eff_int: int) -> None:
        key = (nid_str, eff_int)
        if key not in me_seen:
            me_pairs.append(f"{{{nid_str},{eff_int}}}")
            me_seen.add(key)

    def _record_attr_override(title: str, attr_map: dict[str, str], nid_str: str, code: str) -> None:
        prev = attr_map.get(nid_str)
        if prev is not None and prev != code:
            raise ValueError(
                f"Spec {title!r}: conflicting travel attribute override on node {nid_str!r}: {prev!r} vs {code!r}"
            )
        attr_map[nid_str] = code

    def _record_variant_override(title: str, var_map: dict[str, int], nid_str: str, eff_int: int) -> None:
        prev = var_map.get(nid_str)
        if prev is not None and prev != eff_int:
            raise ValueError(f"Spec {title!r}: conflicting variant override on node {nid_str!r}: {prev} vs {eff_int}")
        var_map[nid_str] = eff_int

    for idx, st in enumerate(stages, start=1):
        all_nodes = sorted(
            {str(n) for n in st.nodes} | {str(n) for n in st.ws1_nodes} | {str(n) for n in st.ws2_nodes},
            key=_nid_sort_key,
        )
        all_nodes_set = set(all_nodes)
        unknown_nodes = [nid for nid in all_nodes if nid not in g.nodes]
        if unknown_nodes:
            raise ValueError(f"Spec {st.title!r} contains unknown passive node ID(s): {unknown_nodes}")
        if st.point_budget is not None:
            # Count regular passive points (excluding ascendancy nodes and class start nodes)
            reg_only = [
                nid
                for nid in all_nodes
                if not g.nodes[nid].get("ascendancyId") and g.nodes[nid].get("classStartIndex") is None
            ]
            # Weapon-set split pairs share budget (max(len(ws1), len(ws2)) + shared)
            ws1_reg = {str(n) for n in st.ws1_nodes if str(n) in set(reg_only)}
            ws2_reg = {str(n) for n in st.ws2_nodes if str(n) in set(reg_only)}
            shared_reg = set(reg_only) - ws1_reg - ws2_reg
            effective_pts = len(shared_reg) + max(len(ws1_reg), len(ws2_reg))
            if effective_pts > st.point_budget:
                raise ValueError(
                    f"Spec {st.title!r} allocates {effective_pts} regular passive points, exceeding point_budget={st.point_budget}"
                )

        me_pairs: list[str] = []
        me_seen: set[tuple[str, int]] = set()
        attr_override_code: dict[str, str] = {}
        variant_override_map: dict[str, int] = {}

        for tnid_raw, tc_raw in sorted(
            st.travel_map.items(),
            key=lambda kv: _nid_sort_key(str(kv[0])),
        ):
            tnid = str(tnid_raw)
            tc = str(tc_raw).strip().lower()
            if tc not in TRAVEL_EFFECT_ID:
                raise ValueError(
                    f"Spec {st.title!r}: invalid travel attribute code {tc_raw!r} on node {tnid!r}; "
                    f"expected one of {sorted(TRAVEL_EFFECT_ID)}"
                )
            if tnid in all_nodes_set:
                _record_me(me_pairs, me_seen, tnid, TRAVEL_EFFECT_ID[tc])
                if g.nodes[tnid].get("isGenericAttribute"):
                    _record_attr_override(st.title, attr_override_code, tnid, tc)

        for anid_raw, eff_raw in st.extra_mastery_effects:
            anid = str(anid_raw)
            eff_id = int(eff_raw)
            node = g.nodes.get(anid)
            if node is not None and node.get("isMultipleChoiceVariant"):
                valid_effs = _valid_variant_effect_ids(node)
                if eff_id not in valid_effs:
                    raise ValueError(
                        f"Spec {st.title!r}: invalid variant effectId={eff_id} for node {anid!r} "
                        f"({node.get('name')!r}); expected one of {sorted(valid_effs)}"
                    )
                if anid in all_nodes_set:
                    _record_variant_override(st.title, variant_override_map, anid, eff_id)
                    _record_me(me_pairs, me_seen, anid, eff_id)
            elif node is not None and node.get("isGenericAttribute") and eff_id in _EFFECT_ID_TO_TRAVEL_CODE:
                if anid in all_nodes_set:
                    _record_attr_override(st.title, attr_override_code, anid, _EFFECT_ID_TO_TRAVEL_CODE[eff_id])
                    _record_me(me_pairs, me_seen, anid, eff_id)
            else:
                _record_me(me_pairs, me_seen, anid, eff_id)

        raw_variants: Iterable[tuple[str | int, int]] = (
            st.variant_overrides.items() if isinstance(st.variant_overrides, Mapping) else st.variant_overrides
        )
        for vnid_raw, veff_raw in raw_variants:
            vnid = str(vnid_raw)
            veff = int(veff_raw)
            node = g.nodes.get(vnid)
            if node is None or not node.get("isMultipleChoiceVariant"):
                raise ValueError(f"Spec {st.title!r}: node {vnid!r} is not a multi-choice variant node")
            valid_effs = _valid_variant_effect_ids(node)
            if veff not in valid_effs:
                raise ValueError(
                    f"Spec {st.title!r}: invalid variant effectId={veff} for node {vnid!r} "
                    f"({node.get('name')!r}); expected one of {sorted(valid_effs)}"
                )
            if vnid in all_nodes_set:
                _record_variant_override(st.title, variant_override_map, vnid, veff)
                _record_me(me_pairs, me_seen, vnid, veff)

        str_nodes: list[str] = []
        dex_nodes: list[str] = []
        int_nodes: list[str] = []
        other_attr_nodes: list[tuple[str, str]] = []
        for tnid in sorted(attr_override_code, key=_nid_sort_key):
            tc = attr_override_code[tnid]
            if tc == "str":
                str_nodes.append(tnid)
            elif tc == "dex":
                dex_nodes.append(tnid)
            elif tc == "int":
                int_nodes.append(tnid)
            elif tc in _TRAVEL_OTHER_DN:
                other_attr_nodes.append((tnid, _TRAVEL_OTHER_DN[tc]))

        sorted_variants = [
            (vnid, variant_override_map[vnid]) for vnid in sorted(variant_override_map, key=_nid_sort_key)
        ]
        expected_spec_overrides.append((str_nodes, dex_nodes, int_nodes, other_attr_nodes, sorted_variants))

        _pob2_class_int_id = {
            "Witch": 1,
            "Ranger": 2,
            "Duelist": 3,
            "Shadow": 4,
            "Warrior": 6,
            "Sorceress": 7,
            "Huntress": 8,
            "Mercenary": 9,
            "Monk": 10,
            "Druid": 11,
        }.get(str(class_name), int(st.class_id))
        _asc_internal_id = ""
        for _nid in all_nodes:
            _aid = g.nodes.get(_nid, {}).get("ascendancyId")
            if _aid:
                _asc_internal_id = str(_aid)
                break
        if not _asc_internal_id and int(st.ascend_class_id) > 0:
            _asc_name_to_id = {
                "Master at Arms": "Duelist1",
                "Knight": "Duelist2",
                "Martial Artist": "Monk1",
                "Invoker": "Monk2",
                "Acolyte of Chayula": "Monk3",
                "Deadeye": "Ranger1",
                "Pathfinder": "Ranger3",
            }
            _asc_internal_id = _asc_name_to_id.get(str(ascend_class_name), f"{class_name}{int(st.ascend_class_id)}")

        spec_attrs: dict[str, str] = {
            "title": st.title,
            "treeVersion": "1_0",
            "classId": str(st.class_id),
            "classInternalId": str(_pob2_class_int_id),
            "ascendClassId": str(st.ascend_class_id),
            "ascendancyInternalId": _asc_internal_id,
            "nodes": ",".join(all_nodes),
        }
        if me_pairs:
            spec_attrs["masteryEffects"] = ",".join(me_pairs)
        spec_el = ET.SubElement(tree_el, "Spec", **spec_attrs)
        socks_el = ET.SubElement(spec_el, "Sockets")
        for nid, iid in sorted(
            socket_maps[idx].items(),
            key=lambda kv: _nid_sort_key(kv[0]),
        ):
            ET.SubElement(socks_el, "Socket", nodeId=nid, itemId=str(iid))
        if st.ws1_nodes:
            ws1_sorted = sorted({str(n) for n in st.ws1_nodes}, key=_nid_sort_key)
            ET.SubElement(spec_el, "WeaponSet1", nodes=",".join(ws1_sorted))
        if st.ws2_nodes:
            ws2_sorted = sorted({str(n) for n in st.ws2_nodes}, key=_nid_sort_key)
            ET.SubElement(spec_el, "WeaponSet2", nodes=",".join(ws2_sorted))

        # PoB2 PassiveSpec.lua:224-275,372-409 reads travel attributes & multi-choice variants from <Overrides>
        overrides_el = ET.SubElement(spec_el, "Overrides")
        for vnid, veff in sorted_variants:
            ET.SubElement(overrides_el, "VariantOverride", nodeId=vnid, effectId=str(veff))
        attr_ov_el = ET.SubElement(
            overrides_el,
            "AttributeOverride",
            strNodes=",".join(str_nodes),
            dexNodes=",".join(dex_nodes),
            intNodes=",".join(int_nodes),
        )
        for other_id, other_dn in other_attr_nodes:
            ET.SubElement(attr_ov_el, "other", id=other_id, dn=other_dn)

    if notes:
        notes_el = ET.SubElement(root, "Notes")
        notes_el.text = notes

    cfg_el = ET.SubElement(root, "Config", activeConfigSet="1")
    cfg_set = ET.SubElement(cfg_el, "ConfigSet", id="1", title="Default")
    ET.SubElement(cfg_set, "Input", name="resistancePenalty", number=str(resistance_penalty))

    ET.indent(root, space="  ")
    xml_text = '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="unicode")

    if validate:
        code = encode_pob_code(xml_text)
        errs = _V.validate_pob_xml_export(
            xml_text,
            pob2_code_path_or_text=code,
            declared_skill_bindings=unique_declared_bindings or None,
            num_weapon_sets=num_weapon_sets,
        )
        # Per-occurrence validation catches repeated skill names across different weapon sets!
        parsed_root = ET.fromstring(xml_text)
        for ss_el in parsed_root.findall("./Skills/SkillSet"):
            ss_id = ss_el.attrib.get("id", "")
            expected_occs = declared_occurrences.get(ss_id, [])
            actual_elems = ss_el.findall("Skill")
            if len(actual_elems) != len(expected_occs):
                errs.append(
                    f"SkillSet {ss_id!r}: XML has {len(actual_elems)} <Skill> elements, expected {len(expected_occs)}"
                )
                continue
            for occ_idx, (sk_elem, (exp_name, exp_ws)) in enumerate(zip(actual_elems, expected_occs)):
                act_name = _V._skill_element_name(sk_elem)
                if act_name != exp_name:
                    errs.append(f"SkillSet {ss_id!r} skill #{occ_idx}: name {act_name!r} != {exp_name!r}")
                max_s = max(num_weapon_sets, max(exp_ws, default=num_weapon_sets))
                act_ws, parse_errs = _V._parse_skill_weapon_sets(sk_elem, max_s)
                for pe in parse_errs:
                    errs.append(f"SkillSet {ss_id!r} skill #{occ_idx} ({exp_name!r}): {pe}")
                if not parse_errs and act_ws != set(exp_ws):
                    errs.append(
                        f"SkillSet {ss_id!r} skill #{occ_idx} ({exp_name!r}): XML weapon sets {sorted(act_ws)} != declared {sorted(exp_ws)}"
                    )
        # Verify every <Spec> carries <Overrides><AttributeOverride> & expected <VariantOverride> elements
        parsed_specs = parsed_root.findall("./Tree/Spec")
        if len(parsed_specs) != len(expected_spec_overrides):
            errs.append(f"<Tree> has {len(parsed_specs)} <Spec> elements, expected {len(expected_spec_overrides)}")
        else:
            for sp_idx, (sp_el, (exp_str, exp_dex, exp_int, exp_other, exp_vars)) in enumerate(
                zip(parsed_specs, expected_spec_overrides), start=1
            ):
                ov_el = sp_el.find("Overrides")
                if ov_el is None:
                    errs.append(f"Spec #{sp_idx} ({sp_el.attrib.get('title', '')!r}): missing <Overrides>")
                    continue
                ao_el = ov_el.find("AttributeOverride")
                if ao_el is None:
                    errs.append(f"Spec #{sp_idx} ({sp_el.attrib.get('title', '')!r}): missing <AttributeOverride>")
                else:
                    for attr_name, exp_list in (
                        ("strNodes", exp_str),
                        ("dexNodes", exp_dex),
                        ("intNodes", exp_int),
                    ):
                        if attr_name not in ao_el.attrib:
                            errs.append(f"Spec #{sp_idx}: <AttributeOverride> missing required {attr_name!r} attribute")
                        elif ao_el.attrib[attr_name] != ",".join(exp_list):
                            errs.append(
                                f"Spec #{sp_idx}: <AttributeOverride {attr_name}={ao_el.attrib[attr_name]!r}> != {','.join(exp_list)!r}"
                            )
                    act_other = [(o.attrib.get("id", ""), o.attrib.get("dn", "")) for o in ao_el.findall("other")]
                    if act_other != exp_other:
                        errs.append(f"Spec #{sp_idx}: <AttributeOverride><other> {act_other} != {exp_other}")
                act_vars = [
                    (vo.attrib.get("nodeId", ""), int(vo.attrib.get("effectId", "0")))
                    for vo in ov_el.findall("VariantOverride")
                ]
                if act_vars != exp_vars:
                    errs.append(f"Spec #{sp_idx}: <VariantOverride> {act_vars} != {exp_vars}")
        if errs:
            raise ValueError(f"Generated PoB2 XML failed self-validation: {errs}")

    return xml_text


# ===========================================================================
# 5. Offline-deterministic / Live PoB Link & Manifest Sync
# ===========================================================================


@dataclass(frozen=True)
class PobSyncResult:
    """Result returned by ``sync_pob_links_and_manifest``."""

    xml_path: Path
    code_path: Path
    links_path: Path
    pob_url: str
    uploaded: bool


def _atomic_write_text(dest: Path, content: str) -> None:
    """Atomically write UTF-8 text to ``dest`` via a same-directory temp file + ``os.replace``."""
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dest.name}.", dir=str(dest.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.chmod(tmp_name, 0o644)
        os.replace(tmp_name, dest)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def sync_pob_links_and_manifest(
    xml_text: str,
    *,
    pob_dir: Path,
    stem: str,
    link_key: str,
    upload: bool = False,
    alias_keys: Sequence[str] = (),
    fallback_keys: Sequence[str] = (),
    default_offline_url: str = "https://poe.ninja/poe2/pob/local-dry-run",
    upload_fn: Callable[[str], str] | None = None,
    declared_skill_bindings: Mapping[str, Iterable[int]] | Mapping[str, Mapping[str, Iterable[int]]] | None = None,
    expected_project_version: str | None = None,
) -> PobSyncResult:
    """Validate PoB2 XML & share code IN MEMORY, then atomically write ``<stem>.xml``/``.pob2.txt`` & sync links.

    Invalid exports fail BEFORE touching or overwriting any existing files on disk. Preserves existing key order
    in ``pob_links.json``.
    """
    code = encode_pob_code(xml_text)

    # Validate completely in memory BEFORE creating or overwriting any files on disk
    errs = _V.validate_pob_xml_export(
        xml_text,
        pob2_code_path_or_text=code,
        declared_skill_bindings=declared_skill_bindings,
        expected_project_version=expected_project_version,
    )
    if errs:
        raise ValueError(f"PoB2 export verification failed for {stem!r}: {errs}")

    xml_path = pob_dir / f"{stem}.xml"
    code_path = pob_dir / f"{stem}.pob2.txt"
    links_path = pob_dir / "pob_links.json"

    links: dict[str, str] = {}
    if links_path.is_file():
        raw = json.loads(links_path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            links = {str(k): str(v) for k, v in raw.items()}

    if not upload:
        pob_dir.mkdir(parents=True, exist_ok=True)
        _atomic_write_text(xml_path, xml_text)
        _atomic_write_text(code_path, code + "\n")
        url = links.get(link_key)
        if not url:
            for fk in fallback_keys:
                if links.get(fk):
                    url = links[fk]
                    break
        if not url:
            url = default_offline_url
        return PobSyncResult(
            xml_path=xml_path,
            code_path=code_path,
            links_path=links_path,
            pob_url=url,
            uploaded=False,
        )

    if upload_fn is None:
        from sebbuild_poe2.core.export_helpers import upload_poe_ninja

        upload_fn = upload_poe_ninja

    # Upload BEFORE touching xml_path/code_path/links_path so upload failures never leave stale or partial files on disk.
    url = str(upload_fn(code))
    pob_dir.mkdir(parents=True, exist_ok=True)
    _atomic_write_text(xml_path, xml_text)
    _atomic_write_text(code_path, code + "\n")
    links[link_key] = url
    for ak in alias_keys:
        links[str(ak)] = url
    # Preserve existing key insertion order in pob_links.json
    _atomic_write_text(links_path, json.dumps(links, indent=2) + "\n")
    return PobSyncResult(
        xml_path=xml_path,
        code_path=code_path,
        links_path=links_path,
        pob_url=url,
        uploaded=True,
    )
