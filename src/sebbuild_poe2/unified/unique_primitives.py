"""Composable, fail-closed primitive interpreter for PoE2 1.0+ unique items.

Loads ``data/poe2db_1.0/unique_primitives_1.0.json`` (gracefully returning an empty mapping if
the catalog file is absent) and evaluates the 22 canonical PoE2 1.0 unique primitives across
pre-stat aggregation, hit/DPS modifiers, defensive/EHP modifiers, and spirit/reservation rules.

Design invariants:
- Strictly fail-closed: a unique is considered modeled ONLY when ``generic_lines_ok is True``,
  every primitive has a ``type`` in ``CANONICAL_PRIMITIVES`` and mapping ``params``, and
  ``primitives`` is non-empty (unless explicitly flagged ``generic_only: true``).
- Zero-overhead fast path: when no equipped unique has modeled primitives, extraction returns
  ``()`` without allocations and modifier helpers return immediately without copying dicts.
- Conservative boss defaults: ``on_kill_clear_only`` conditional overrides default to
  ``uptime_boss=0.0`` and ``uptime_clear=1.0``.
"""

from __future__ import annotations

import functools
import json
import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from sebbuild_poe2.core import paths as _P

__all__ = [
    "AZMERI_SPIRIT_BUFFS",
    "CANONICAL_PRIMITIVES",
    "DEFAULT_PRIMITIVES_JSON_PATH",
    "FrozenMapping",
    "apply_pre_stat_primitives",
    "collect_granted_keystones",
    "collect_primitive_warnings",
    "compute_defense_primitive_mods",
    "compute_hit_primitive_mods",
    "compute_spirit_primitive_mods",
    "expected_lucky_prob",
    "expected_lucky_range",
    "extract_equipped_primitives",
    "get_unique_primitives",
    "is_unique_primitive_modeled",
    "load_unique_primitives_catalog",
    "resolve_azmeri_spirit_buff",
]

DEFAULT_PRIMITIVES_JSON_PATH: Path = _P.POE2DB_DIR / "unique_primitives_1.0.json"

#: Exact 22 canonical primitive types shared with ``data/poe2db_1.0/unique_primitives_1.0.json``.
CANONICAL_PRIMITIVES: frozenset[str] = frozenset(
    {
        "stat_per_stat",
        "stat_conversion_pool",
        "stat_modifier_applies_to",
        "damage_conversion_global",
        "extra_damage_as",
        "damage_taken_as",
        "flat_damage_added",
        "res_override_or_cap",
        "defence_mechanic_override",
        "ailment_interaction",
        "crit_override",
        "skill_cost_and_spirit",
        "leech_and_recoup",
        "keystone_grant",
        "presence_or_enemy_debuff",
        "conditional_state_override",
        "socket_or_equipment_override",
        "weapon_local_override",
        "flask_or_charm_mechanic",
        "rage_or_charge_mechanic",
        "damage_luck_roll",
        "self_damage_or_downside",
    }
)


def _rebuild_frozen_mapping(data: dict[str, Any]) -> FrozenMapping:
    """Pickle reconstructor for ``FrozenMapping``."""
    return FrozenMapping(data)


class FrozenMapping(Mapping[str, Any]):
    """Picklable read-only mapping (replaces unpicklable ``MappingProxyType``)."""

    __slots__ = ("_data",)

    def __init__(self, data: Mapping[str, Any] = ()) -> None:
        object.__setattr__(self, "_data", dict(data))

    def __getitem__(self, key: str) -> Any:
        return self._data[key]

    def __iter__(self):
        return iter(self._data)

    def __len__(self) -> int:
        return len(self._data)

    def __contains__(self, key: object) -> bool:
        return key in self._data

    def __setitem__(self, key: str, value: Any) -> None:
        raise TypeError("'FrozenMapping' object does not support item assignment")

    def __delitem__(self, key: str) -> None:
        raise TypeError("'FrozenMapping' object does not support item deletion")

    def __repr__(self) -> str:
        return f"FrozenMapping({self._data!r})"

    def __eq__(self, other: object) -> bool:
        if isinstance(other, FrozenMapping):
            return self._data == other._data
        if isinstance(other, Mapping):
            return self._data == dict(other)
        return NotImplemented

    def __reduce__(self) -> tuple[Any, tuple[dict[str, Any]]]:
        return (_rebuild_frozen_mapping, (dict(self._data),))


_EMPTY_MAPPING: Mapping[str, Any] = FrozenMapping({})
_ELEMENT_NAMES: tuple[str, ...] = ("fire", "cold", "lightning")
_ALL_RES_ELEMENTS: tuple[str, ...] = ("fire", "cold", "lightning", "chaos")
_SCOPE_WILDCARDS: frozenset[str] = frozenset({"", "all", "any", "global", "hit", "hits", "damage"})

#: Priority-1 PoE2 1.0.1 Azmeri Spirit possession player buffs (live ``poe2db.tw/us/Spirit_Of_The_*``).
#: ``primate`` is disabled from 1.0.1 random spawns (``Version_1.0.1.txt:261``), so ``random`` averages the other 8.
AZMERI_SPIRIT_BUFFS: Mapping[str, Mapping[str, float]] = FrozenMapping(
    {
        "bear": FrozenMapping(
            {
                "inc_life_regen_rate": 30.0,
                "stun_threshold_inc": 60.0,
                "stun_buildup_inc": 60.0,
                "dmg_taken_red_pct": 8.0,
            }
        ),
        "boar": FrozenMapping(
            {
                "extra_phys_pct": 20.0,
                "inc_bleed_mag": 50.0,
                "dmg_taken_red_pct": 8.0,
            }
        ),
        "cat": FrozenMapping(
            {
                "inc_evasion": 60.0,
                "crit_chance_inc": 30.0,
                "skill_speed": 10.0,
                "move_speed": 5.0,
            }
        ),
        "owl": FrozenMapping(
            {
                "es_recharge_rate_inc": 25.0,
                "inc_generic_dmg": 30.0,
                "extra_cold_pct": 20.0,
            }
        ),
        "ox": FrozenMapping(
            {
                "reduced_slow_potency_pct": 50.0,
                "ele_ailment_threshold_inc": 60.0,
                "inc_armour": 60.0,
                "dmg_taken_red_pct": 8.0,
            }
        ),
        "primate": FrozenMapping(
            {
                "chaos_res": 23.0,
                "max_chaos_res": 3.0,
                "minion_inc_dmg": 30.0,
            }
        ),
        "serpent": FrozenMapping(
            {
                "extra_chaos_pct": 20.0,
                "poison_mag_inc": 50.0,
                "inc_generic_dmg": 30.0,
            }
        ),
        "stag": FrozenMapping(
            {
                "max_fire_res": 3.0,
                "max_cold_res": 3.0,
                "max_light_res": 3.0,
                "skill_speed": 10.0,
                "move_speed": 5.0,
                "extra_light_pct": 20.0,
            }
        ),
        "wolf": FrozenMapping(
            {
                "skill_speed": 10.0,
                "move_speed": 5.0,
                "armour_break_hit_pct": 3.0,
            }
        ),
    }
)

_RANDOM_AZMERI_SPIRITS_101: tuple[str, ...] = (
    "bear",
    "boar",
    "cat",
    "owl",
    "ox",
    "serpent",
    "stag",
    "wolf",
)


def resolve_azmeri_spirit_buff(spirit_name: str) -> dict[str, float]:
    """Return Priority-1 PoE2 1.0.1 player buff stats for an Azmeri Spirit (``random`` excludes Primate)."""
    key = spirit_name.strip().lower().removeprefix("spirit of the ").removeprefix("spirit_of_the_")
    if key == "random":
        out: dict[str, float] = {}
        n = float(len(_RANDOM_AZMERI_SPIRITS_101))
        for sp in _RANDOM_AZMERI_SPIRITS_101:
            for sk, sv in AZMERI_SPIRIT_BUFFS[sp].items():
                out[sk] = out.get(sk, 0.0) + float(sv) / n
        return out
    buff = AZMERI_SPIRIT_BUFFS.get(key)
    return dict(buff) if buff is not None else {}


_COSMETIC_GRANTED_SKILLS: frozenset[str] = frozenset({"parry", "spear throw", "raise shield", "chaos bolt", "impurity"})

#: Primitive kinds whose mechanics are fully modeled directly in ``sim.py`` (no automatic unmodeled-aux warning needed).
_FULLY_MODELED_PRIMITIVE_KINDS: frozenset[str] = frozenset(
    {
        # defence_mechanic_override
        "cannot_block",
        "cannot_evade",
        "cannot_have_es",
        "no_life_regen",
        "no_mana_regen",
        "lucky_block",
        "block_lucky",
        "block_dmg_taken_pct",
        "damage_from_blocked_hits_pct",
        "runic_ward_max",
        "runic_ward_to_guard_pct",
        "runic_influx",
        "fragile_regrowth",
        "daressos_dance",
        "aegis_es_on_block_pct",
        "magic_barrier_on_parry",
        "petrified_blood_cb_threshold",
        "ar_to_deflect_pct",
        "defend_with_armour_mult",
        "dmg_taken_red_pct",
        "armour_applies_to_lightning_ignore_res",
        "es_recharge_delay_set",
        "qotf_ms_override",
        "ms_override_evasion_cap",
        "divinity_from_es",
        "dot_bypass_es",
        "max_cap:max_evade_chance",
        "max_evade_chance_cap",
        "max_cap:max_phys_dr",
        "max_phys_dr_cap",
        "no_ele_res",
        "es_from_str_pct",
        "no_es_regen_from_pre_es",
        # presence_or_enemy_debuff
        "enemy_dmg_taken_inc_pct",
        "enemy_res_delta",
        "enemy_pdr_delta",
        "parried_mode_spell",
        "parried_mag_inc_pct",
        "parried_dur_inc_pct",
        "parry_crit_weakness_stacks",
        "executioner_buff",
        # weapon_local_override
        "cold_pen_vs_frozen",
        "no_phys_dmg",
        # ailment_interaction
        "more_dmg_per_ailment",
        "more_dmg_vs_ailment",
        "bleed_faster_pct",
        "immobilise_threshold_pct",
        "freeze_duration_less_pct",
        # skill_cost_and_spirit
        "no_spirit",
        "spirit_set",
        "spirit_flat",
        "spirit_per_stat",
        "reservation_eff_pct",
        "skill_cost_inc_pct",
        "blood_magic_life_cost",
        "extra_max_life_cost_pct",
        "extra_life_cost_pct_mana",
        "life_cost_on_skill_use",
        "indigon_cost_per_200_mana_recent",
        # rage_or_charge_mechanic
        "max_rage_delta",
        "max_frenzy_delta",
        "max_power_delta",
        "max_endurance_delta",
        "max_charges_all_delta",
        # socket_or_equipment_override
        "all_stats_inc_pct",
        "cannot_use_other_ring",
        "disable_body_armour",
        "cannot_dual_wield",
        "gem_or_equipment_no_attr_req",
        "bejewelled",
        # flask_or_charm_mechanic
        "onslaught_charm",
    }
)


def collect_primitive_warnings(
    equipped_prims: Sequence[tuple[str, Mapping[str, Any]]],
) -> tuple[str, ...]:
    """Collect deduplicated diagnostic warnings from equipped unique primitives (strict honesty invariant).

    Emits both explicit ``warning`` strings AND automatic concise warnings for any equipped unique
    carrying an unmodeled ``granted_skill``, ``triggered_skill_on_event``, or auxiliary primitive.
    """
    if not equipped_prims:
        return ()
    seen: list[str] = []
    seen_set: set[str] = set()

    def _add(name: str, text: str) -> None:
        msg = f"{name}: {text.strip()}"
        if msg not in seen_set:
            seen_set.add(msg)
            seen.append(msg)

    for name, entry in equipped_prims:
        ptype = str(entry.get("type") or "")
        p = entry.get("params", {})
        if not isinstance(p, Mapping):
            continue
        sub = p.get("params") if isinstance(p.get("params"), Mapping) else _EMPTY_MAPPING
        w = p.get("warning") or sub.get("warning")
        if isinstance(w, str) and w.strip():
            _add(name, w)
            continue
        kind = str(p.get("kind", "")).strip().lower()
        if kind == "granted_skill":
            sk_nm = str(sub.get("skill_name") or p.get("skill_name") or "").strip()
            if sk_nm and sk_nm.lower() not in _COSMETIC_GRANTED_SKILLS:
                lv = sub.get("level") or p.get("level")
                lv_s = f" (Lv{lv})" if lv else ""
                _add(name, f"Granted skill {sk_nm}{lv_s} is unmodeled in solo combat sim.")
        elif kind == "triggered_skill_on_event":
            sk_nm = str(sub.get("skill_name") or p.get("skill_name") or "triggered skill").strip()
            trig = str(sub.get("trigger") or p.get("trigger") or "on event").strip()
            _add(name, f"Triggered skill {sk_nm} ({trig}) is conservatively omitted from baseline DPS.")
        elif (
            ptype
            in (
                "presence_or_enemy_debuff",
                "ailment_interaction",
                "weapon_local_override",
                "flask_or_charm_mechanic",
                "leech_and_recoup",
                "rage_or_charge_mechanic",
                "defence_mechanic_override",
                "crit_override",
                "skill_cost_and_spirit",
                "socket_or_equipment_override",
            )
            and kind
            and (
                (
                    ptype == "crit_override"
                    and kind == "crit_override"
                    and str(sub.get("action") or "").strip().lower()
                    not in {"set_weapon_crit_chance", "phys_damage_lucky"}
                )
                or (
                    ptype == "crit_override"
                    and kind != "crit_override"
                    and kind
                    not in {
                        "set_crit_chance",
                        "set_base_weapon_crit",
                        "set:base_crit_chance_weapons",
                        "set_crit_multi",
                        "crit_chance_more_pct",
                        "crit_multi_delta",
                        "cannot_crit",
                        "always_crit",
                        "lucky_crit",
                        "unlucky_crit",
                        "bifurcate_crits",
                    }
                )
                or (
                    ptype == "skill_cost_and_spirit"
                    and kind == "skill_cost_and_spirit"
                    and str(sub.get("action") or "").strip().lower()
                    not in {"mana_cost_to_life_pct", "max_charges_bonus"}
                )
                or (
                    ptype == "skill_cost_and_spirit"
                    and kind != "skill_cost_and_spirit"
                    and kind not in _FULLY_MODELED_PRIMITIVE_KINDS
                )
                or (
                    ptype == "socket_or_equipment_override"
                    and kind == "socket_or_equipment_override"
                    and str(sub.get("action") or "").strip().lower() not in {"only_socket_type", "socketed_effect_mult"}
                )
                or (
                    ptype == "socket_or_equipment_override"
                    and kind != "socket_or_equipment_override"
                    and kind
                    not in {
                        "cannot_dual_wield",
                        "bejewelled",
                        "disable_body_armour",
                        "wield_2h_in_1h",
                        "gem_or_equipment_no_attr_req",
                        "cannot_use_other_ring",
                        "jewel_meta_scaling",
                        "all_stats_inc_pct",
                    }
                )
                or (
                    ptype not in ("crit_override", "skill_cost_and_spirit", "socket_or_equipment_override")
                    and kind not in _FULLY_MODELED_PRIMITIVE_KINDS
                )
            )
        ):
            detail = str(
                sub.get("action")
                or sub.get("mode")
                or sub.get("debuff")
                or sub.get("effect")
                or p.get("ailment")
                or kind
            ).strip()
            _add(name, f"Auxiliary mechanic ({ptype}:{detail}) is conservatively approximated or omitted.")
        elif ptype == "res_override_or_cap":
            if (
                p.get("set_value") is None
                and not p.get("ignore_enemy_res")
                and not p.get("enemy_res_equals_yours")
                and p.get("pen_floor") is None
                and not p.get("enemy_res_lowest")
                and sub
            ):
                detail = ", ".join(str(k) for k in sorted(sub))
                _add(
                    name,
                    f"Auxiliary mechanic (res_override_or_cap:{detail}) is conservatively approximated or omitted.",
                )
        elif kind == "overencumbrance_on_dodge_roll":
            _add(name, "Overencumbrance on Dodge Roll downside is enforced conservatively.")
    return tuple(seen)


def _freeze(value: Any) -> Any:
    """Recursively freeze dicts/lists into picklable read-only FrozenMapping/tuple structures."""
    if isinstance(value, Mapping):
        return FrozenMapping({str(k): _freeze(v) for k, v in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(v) for v in value)
    return value


@functools.lru_cache(maxsize=8)
def _load_catalog_cached(path_str: str) -> Mapping[str, Mapping[str, Any]]:
    path = Path(path_str)
    if not path.is_file():
        return _EMPTY_MAPPING
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return _EMPTY_MAPPING
    if not isinstance(raw, Mapping):
        return _EMPTY_MAPPING
    uniques = raw.get("uniques")
    if not isinstance(uniques, Mapping):
        return _EMPTY_MAPPING
    frozen: dict[str, Mapping[str, Any]] = {}
    for name, rec in uniques.items():
        if isinstance(name, str) and isinstance(rec, Mapping):
            frozen[name] = _freeze(rec)
    return FrozenMapping(frozen)


def load_unique_primitives_catalog(
    path: Path | None = None,
) -> Mapping[str, Mapping[str, Any]]:
    """Load and cache read-only unique primitive records from JSON.

    Gracefully returns an empty read-only mapping if ``path`` (or the default
    ``data/poe2db_1.0/unique_primitives_1.0.json``) does not exist.
    """
    target = DEFAULT_PRIMITIVES_JSON_PATH if path is None else Path(path)
    return _load_catalog_cached(str(target))


def _is_valid_primitive_entry(entry: Any) -> bool:
    if not isinstance(entry, Mapping):
        return False
    ptype = entry.get("type")
    params = entry.get("params")
    return isinstance(ptype, str) and ptype in CANONICAL_PRIMITIVES and isinstance(params, Mapping)


def is_unique_primitive_modeled(
    name: str,
    *,
    catalog: Mapping[str, Mapping[str, Any]] | None = None,
) -> bool:
    """Strictly fail-closed check for whether a unique item is completely modeled by primitives.

    Returns ``True`` ONLY iff:
    - ``name`` exists in ``catalog``;
    - ``generic_lines_ok is True``;
    - ``primitives`` is a non-empty sequence (or the record explicitly sets ``generic_only: True``);
    - every entry in ``primitives`` has ``type in CANONICAL_PRIMITIVES`` and mapping ``params``.
    """
    cat = load_unique_primitives_catalog() if catalog is None else catalog
    rec = cat.get(name)
    if not isinstance(rec, Mapping):
        return False
    if rec.get("generic_lines_ok") is not True:
        return False
    prims = rec.get("primitives")
    if not isinstance(prims, Sequence) or isinstance(prims, (str, bytes)):
        return False
    if not prims:
        return rec.get("generic_only") is True
    return all(_is_valid_primitive_entry(entry) for entry in prims)


def get_unique_primitives(
    name: str,
    *,
    catalog: Mapping[str, Mapping[str, Any]] | None = None,
) -> tuple[Mapping[str, Any], ...]:
    """Return validated primitive entries for ``name``, or ``()`` if not modeled."""
    cat = load_unique_primitives_catalog() if catalog is None else catalog
    if not is_unique_primitive_modeled(name, catalog=cat):
        return ()
    rec = cat[name]
    prims = rec.get("primitives")
    if not prims:
        return ()
    return tuple(prims)


def _is_cultivated_unique_item(it: Any) -> bool:
    return bool(
        float((getattr(it, "computed_global", None) or {}).get("_unique_is_cultivated", 0.0) or 0.0) > 0.0
        or "cultivated" in str(getattr(it, "notes", "") or "").lower()
    )


def _primitive_kept_on_cultivated(
    entry: Mapping[str, Any], unique_lines_low: tuple[str, ...], *, unique_name: str = ""
) -> bool:
    """Drop primitives whose backing mod line was removed on a Vaal Cultivated unique."""
    if not unique_lines_low:
        return True
    ptype = str(entry.get("type", "") or "")
    params = entry.get("params") or {}
    joined = "\n".join(unique_lines_low)
    if ptype == "keystone_grant":
        kn = str(params.get("keystone_name", "") or "").strip().lower()
        return (not kn) or (kn in joined)
    if ptype == "stat_per_stat":
        src = str(params.get("src_stat", "") or "")
        dst = str(params.get("dst_stat", "") or "")
        if src == "max_es_pre_zero" and dst == "life_regen":
            return "life per second per maximum energy shield" in joined
        if src == "max_life" and dst == "spell_crit_inc":
            return "spell critical hit chance per 100 maximum life" in joined
        if src == "max_life" and dst == "spell_dmg_inc":
            return "spell damage per 100 maximum life" in joined
    if ptype == "defence_mechanic_override":
        kind = str(params.get("kind", "") or "")
        p_sub = params.get("params") or {}
        if kind == "cannot_have_es":
            return "cannot have energy shield" in joined
        if kind == "count_as_low_life":
            return "count as on low life" in joined
        if kind == "armour_applies_to_lightning_ignore_res":
            return "lightning resistance does not affect" in joined
        if kind == "life_recharges":
            return "life recharges" in joined
        if kind == "quiver_block_chance":
            return "to block chance" in joined
        if kind == "unique_equipment_auxiliary" and unique_name.strip().lower() == "mahuxotl's machination":
            return "everlasting sacrifice" in joined
        if kind == "cross_low_life_low_mana_threshold":
            return "low life while at" in joined or "low mana while at" in joined
        if kind == "immunity_or_avoid":
            eff = str(p_sub.get("effect", "") or "").strip().lower()
            if eff == "chill":
                return "cannot be chilled" in joined
            if eff == "freeze":
                return "cannot be frozen" in joined or "chilled or frozen" in joined
            if eff == "corrupted_blood":
                return "corrupted blood cannot be inflicted" in joined
    if ptype == "self_damage_or_downside":
        kind = str(params.get("kind", "") or "")
        if kind == "self_cursed_despair":
            return "cursed with despair" in joined
        if kind == "cannot_inflict_ele_ailments":
            return "cannot inflict elemental ailments" in joined
        if kind == "curses_reflected_to_self":
            return "reflected" in joined
        if kind == "extra_max_life_cost_pct":
            return ("cost an additional" in joined and "maximum life" in joined) or (
                "sacrifice" in joined and "maximum life" in joined
            )
        if kind == "extra_life_cost_pct_mana":
            return "mana cost as extra life cost" in joined
        if kind == "life_drain_per_s_pct":
            return "lose " in joined and "maximum life per second" in joined
        if kind == "random_curse_on_totem_death":
            return "random curse on you when your totems die" in joined
    if ptype == "ailment_interaction":
        kind = str(params.get("kind", "") or "")
        p_sub = params.get("params") or {}
        action = str(p_sub.get("action", "") or "").strip().lower()
        ail = str(params.get("ailment", "") or "").strip().lower()
        if kind == "magnitude_inc" and "blood loss" in str(p_sub.get("note", "") or "").lower():
            return "blood loss" in joined
        if kind == "all_dmg_poison_mag":
            return "all damage from hits contributes to poison magnitude" in joined
        if kind == "max_poisons_delta":
            return "of your poisons" in joined
        if action == "immune" and ail == "poison":
            return "cannot be poisoned" in joined
        if action == "aggravate" and ail == "ignite":
            return "aggravating" in joined and "ignites" in joined
        if ail == "electrocute":
            return "electrocution buildup" in joined
        if ail == "electrocuted_as_frozen":
            return "electrocuted targets as though also frozen" in joined or "consume electrocution" in joined
        if action == "self_shock_on_max_charge":
            return "shocks you when you reach maximum power charges" in joined
    if ptype == "res_override_or_cap":
        elem = str(params.get("element", "") or "lightning").strip().lower()
        if params.get("enemy_res_equals_yours"):
            return f"{elem} resistance equal to yours" in joined
        if "set_value" in params:
            if float(params.get("set_value", 0.0) or 0.0) == 0.0:
                return f"{elem} resistance is zero" in joined
            return f"{elem} resistance is" in joined
    if ptype == "damage_taken_as":
        src_t = str(params.get("src_type", "") or "").strip().lower()
        dst_t = str(params.get("dst_type", "") or "").strip().lower()
        if src_t and dst_t:
            return "taken as " in joined and src_t in joined and dst_t in joined
    if ptype == "stat_conversion_pool":
        src_p = str(params.get("src_pool", "") or "").strip().lower()
        dst_p = str(params.get("dst_pool", "") or "").strip().lower()
        if src_p == "evasion" and dst_p == "deflection_rating":
            return "deflection rating equal to" in joined and "evasion rating" in joined
    if ptype == "conditional_state_override":
        cond = str(params.get("condition", "") or "").strip().lower()
        if cond == "on_kill_clear_only":
            return "soul eater" in joined
        if cond == "on_low_life":
            return "while on low life" in joined
    if ptype == "leech_and_recoup":
        kind = str(params.get("kind", "") or "")
        p_sub = params.get("params") or {}
        action = str(p_sub.get("action", "") or "").strip().lower()
        if action == "life_flask_overflow":
            return "flasks can overflow maximum life" in joined
        if action == "life_flask_instant":
            return "life recovery from flasks is instant" in joined
        if kind == "fire_contributes_to_life_leech":
            return "fire damage as well as physical damage" in joined
    if ptype == "crit_override":
        val_d = params.get("value")
        p_sub_c = params.get("params") or {}
        if "set_crit_multi" in params or (isinstance(val_d, Mapping) and "set_crit_multi" in val_d):
            return "no critical damage bonus" in joined or "critical damage bonus" in joined
        if (
            "set_weapon_crit_chance" in params
            or "set_crit_chance" in params
            or str(p_sub_c.get("action", "") or "").strip().lower() in ("set_weapon_crit_chance", "set_crit_chance")
            or (isinstance(val_d, Mapping) and ("set_weapon_crit_chance" in val_d or "set_crit_chance" in val_d))
        ):
            return "critical hit chance is" in joined
        return "critical hit chance is 100%" in joined
    if ptype == "extra_damage_as" and str(params.get("scope", "") or "") == "spells_which_cost_life":
        return "spells which cost life gain" in joined
    if ptype == "damage_conversion_global" and str(params.get("scope", "") or "") == "werewolf_ice_fragment":
        return "converted to lightning damage" in joined
    if ptype == "rage_or_charge_mechanic":
        p_sub = params.get("params") or {}
        mode = str(p_sub.get("mode", "") or "").strip().lower()
        if mode == "gain_on_hit":
            return any(
                ("rage on hit" in ln or "rage on melee hit" in ln) and "if you would" not in ln
                for ln in unique_lines_low
            )
        if mode == "max_rage_delta":
            return "to maximum rage" in joined
        if mode == "random_charge_on_max_rage_lose_all":
            return (
                "random charge on reaching maximum rage" in joined or "lose all rage on reaching maximum rage" in joined
            )
        if mode == "additional_charge_on_gain":
            return "additional charge when you gain a charge" in joined
    if ptype == "flask_or_charm_mechanic":
        p_sub = params.get("params") or {}
        if str(p_sub.get("mode", "") or "").strip().lower() == "charges_shared_charm_life":
            return "charges consumed by used charms" in joined
    if ptype == "skill_cost_and_spirit":
        p_sub = params.get("params") or {}
        action = str(p_sub.get("action", "") or "").strip().lower()
        sfilter = str(p_sub.get("skill_filter", "") or "").strip().lower()
        if action == "max_charges_bonus" and sfilter == "power":
            return "to maximum power charges" in joined
        if action == "charge_on_crit_or_hit" and sfilter == "power_on_hit":
            return "chance to gain a power charge on hit" in joined
        if action == "lose_charges_at_max" and str(params.get("value", "") or "").strip().lower() == "power":
            return "shocks you when you reach maximum power charges" in joined or "lose all power charges" in joined
    if ptype == "weapon_local_override":
        kind_wl = str(params.get("kind", "") or "").strip().lower()
        if kind_wl == "projectile_behavior":
            return any(tok in joined for tok in ("chain", "fork", "pierce"))
        if kind_wl == "unique_weapon_auxiliary" and unique_name.strip().lower() == "the flesh poppet":
            return "copy a random modifier" in joined
        p_sub = params.get("params") or {}
        action = str(p_sub.get("action", "") or "").strip().lower()
        if action == "arrows_return_on_pierce":
            return "return if they pierced" in joined
        if action == "proj_dmg_inc_per_pierce":
            return "damage with hits for each time they have pierced" in joined
        if action == "proj_crit_inc_per_pierce":
            return "critical hit chance for each time they have pierced" in joined
    if ptype == "socket_or_equipment_override":
        if str(params.get("kind", "") or "") == "gem_or_equipment_no_attr_req":
            return "no attribute requirements" in joined
        p_sub_so = params.get("params") or {}
        if str(p_sub_so.get("action", "") or "").strip().lower() == "corrupted_modifiable":
            return "modified while corrupted" in joined
    return True


def extract_equipped_primitives(
    items: Mapping[str, Any],
    *,
    catalog: Mapping[str, Mapping[str, Any]] | None = None,
) -> tuple[tuple[str, Mapping[str, Any]], ...]:
    """Extract ``(unique_name, primitive_entry)`` pairs for all equipped Unique items.

    Zero-overhead fast path: returns ``()`` immediately with zero list/dict allocations when
    no equipped Unique item has modeled primitives.
    """
    if not items:
        return ()
    cat = load_unique_primitives_catalog() if catalog is None else catalog
    if not cat:
        return ()
    out: list[tuple[str, Mapping[str, Any]]] | None = None
    for it in items.values():
        if it is None or getattr(it, "rarity", None) != "Unique":
            continue
        name = getattr(it, "name", "")
        if not name:
            continue
        prims = get_unique_primitives(name, catalog=cat)
        if not prims:
            continue
        is_cult = _is_cultivated_unique_item(it)
        ul_low = tuple(str(ln).lower() for ln in (getattr(it, "unique_lines", ()) or ())) if is_cult else ()
        joined_low = "\n".join(ul_low) if is_cult else ""
        for entry in prims:
            if is_cult and not _primitive_kept_on_cultivated(entry, ul_low, unique_name=name):
                continue
            out_entry = entry
            if (
                is_cult
                and entry.get("type") == "presence_or_enemy_debuff"
                and (entry.get("params") or {}).get("kind") == "bloodbarrier_corrupted_blood_parry"
            ):
                has_blk_cb = "corrupted blood equal to" in joined_low
                has_parry_cb = "when inflicting parried" in joined_low
                if not has_blk_cb and not has_parry_cb:
                    continue
                if not has_blk_cb and has_parry_cb:
                    p_copy = {k: v for k, v in (entry.get("params") or {}).items() if k != "cb_pct_max_life_on_block"}
                    p_copy["warning"] = "On-Parry 5% CB detonation DPS is conservatively omitted from solo boss DPS."
                    out_entry = {**entry, "params": p_copy}
            if out is None:
                out = []
            out.append((name, out_entry))
    return () if out is None else tuple(out)


def collect_granted_keystones(
    items: Mapping[str, Any],
    *,
    catalog: Mapping[str, Mapping[str, Any]] | None = None,
) -> frozenset[str]:
    """Collect all keystone names granted by equipped Unique ``keystone_grant`` primitives."""
    equipped = extract_equipped_primitives(items, catalog=catalog)
    if not equipped:
        return frozenset()
    found: set[str] | None = None
    for _name, entry in equipped:
        if entry.get("type") != "keystone_grant":
            continue
        ks = entry.get("params", {}).get("keystone_name")
        if isinstance(ks, str) and ks:
            if found is None:
                found = set()
            found.add(ks)
    return frozenset() if found is None else frozenset(found)


def expected_lucky_range(lo: float, hi: float, *, lucky: bool = True) -> float:
    """Exact PoE2 expected value of a lucky/unlucky uniform roll on ``[lo, hi]``.

    - Lucky (max of two independent uniform draws): ``(lo + 2 * hi) / 3``
    - Unlucky (min of two independent uniform draws): ``(2 * lo + hi) / 3``
    """
    a, b = (float(lo), float(hi)) if lo <= hi else (float(hi), float(lo))
    if lucky:
        return (a + 2.0 * b) / 3.0
    return (2.0 * a + b) / 3.0


def expected_lucky_prob(p: float, *, lucky: bool = True) -> float:
    """Exact PoE2 expected probability of a lucky/unlucky Bernoulli roll clamped to ``[0, 1]``.

    - Lucky: ``1 - (1 - p)^2``
    - Unlucky: ``p^2``
    """
    cp = max(0.0, min(1.0, float(p)))
    if lucky:
        return 1.0 - (1.0 - cp) ** 2
    return cp * cp


def _clamp_uptime(value: Any, default: float = 0.0) -> float:
    if value is None:
        return default
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    return max(0.0, min(1.0, v))


def _resolve_conditional_uptime(params: Mapping[str, Any], context: str) -> float:
    """Resolve conservative uptime weight for a ``conditional_state_override`` primitive."""
    cond = str(params.get("condition", "")).strip().lower()
    ctx = context.strip().lower()
    if cond in {"always", "static", "while_equipped", "permanent"}:
        return 1.0
    if cond == "on_kill_clear_only":
        default_boss = 0.0
        default_clear = 1.0
    else:
        default_boss = 0.0
        default_clear = 0.0

    if ctx == "boss":
        return _clamp_uptime(params.get("uptime_boss"), default_boss)
    if ctx == "clear":
        return _clamp_uptime(params.get("uptime_clear"), default_clear)
    if ctx == "expedition":
        raw_exp = params.get("uptime_expedition")
        if raw_exp is not None:
            return _clamp_uptime(raw_exp, default_clear)
        return _clamp_uptime(params.get("uptime_clear"), default_clear)
    # Unknown context fails conservative to boss uptime.
    return _clamp_uptime(params.get("uptime_boss"), default_boss)


def _expand_elements(element: Any) -> tuple[str, ...]:
    el = str(element or "").strip().lower()
    if el in {"all", "all_res", "all_elements_and_chaos"}:
        return _ALL_RES_ELEMENTS
    if el in {"ele", "elemental", "all_ele"}:
        return _ELEMENT_NAMES
    if el in _ALL_RES_ELEMENTS:
        return (el,)
    return ()


_SCOPE_ALIASES: FrozenMapping[str, str] = FrozenMapping(
    {
        "attacks": "attack",
        "spells": "spell",
        "projectiles": "projectile",
        "hits": "hit",
        "weapon": "attack",
    }
)


def _scope_matches(scope: Any, skill_tags: frozenset[str]) -> bool:
    if scope is None:
        return True
    s = str(scope).strip().lower()
    s = _SCOPE_ALIASES.get(s, s)
    if s in _SCOPE_WILDCARDS:
        return True
    if not skill_tags:
        return False
    norm_tags = {t.strip().lower() for t in skill_tags}
    return s in norm_tags


_ALL_DAMAGE_TYPES: tuple[str, ...] = ("physical", "fire", "cold", "lightning", "chaos")


def _expand_damage_types(raw: Any) -> tuple[str, ...]:
    s = str(raw or "").strip().lower().replace(" ", "").replace("-", "_")
    if s in {"physical", "phys"}:
        return ("physical",)
    if s == "fire":
        return ("fire",)
    if s == "cold":
        return ("cold",)
    if s in {"lightning", "light"}:
        return ("lightning",)
    if s == "chaos":
        return ("chaos",)
    if s in {"elemental", "ele", "eachelement", "each_element", "all_ele"}:
        return ("fire", "cold", "lightning")
    if s in {"all", "damage", "all_damage"}:
        return _ALL_DAMAGE_TYPES
    return ()


def _as_float(value: Any, default: float = 0.0) -> float:
    if value is None:
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def apply_pre_stat_primitives(
    equipped_prims: Sequence[tuple[str, Mapping[str, Any]]],
    base_stats: dict[str, float],
    *,
    context: str = "boss",
) -> dict[str, float]:
    """Apply pre-stat unique primitives to ``base_stats``.

    Returns ``base_stats`` directly with zero overhead when ``equipped_prims`` is empty;
    otherwise returns a new modified dictionary leaving ``base_stats`` untouched.
    """
    if not equipped_prims:
        return base_stats

    stats: dict[str, float] = dict(base_stats)

    # Pass 1: additive, multiplier, conversion, and scaling primitives.
    # 1a. Pool conversions first so downstream per-stat / modifier rules see converted totals.
    for _name, entry in equipped_prims:
        if entry.get("type") != "stat_conversion_pool":
            continue
        p = entry.get("params", {})
        src = str(p.get("src_pool", ""))
        dst = str(p.get("dst_pool", ""))
        pct = _as_float(p.get("pct"))
        if not src or not dst or pct == 0.0:
            continue
        src_val = _as_float(stats.get(src, 0.0))
        converted = src_val * (pct / 100.0)
        if p.get("override") is True:
            stats[dst] = converted
            if dst == "es":
                stats["max_es"] = converted
            elif dst == "max_es":
                stats["es"] = converted
            elif dst == "life":
                stats["max_life"] = converted
            elif dst == "mana":
                stats["max_mana"] = converted
        elif p.get("remove_src") is True:
            removed = src_val * (min(max(pct, 0.0), 100.0) / 100.0)
            if src == dst:
                stats[dst] = src_val - removed + converted
            else:
                stats[dst] = _as_float(stats.get(dst, 0.0)) + converted
                stats[src] = src_val - removed
        else:
            stats[dst] = _as_float(stats.get(dst, 0.0)) + converted

    # 1b. Modifier cross-application (e.g. increases to X also apply to Y at pct%).
    for _name, entry in equipped_prims:
        if entry.get("type") != "stat_modifier_applies_to":
            continue
        p = entry.get("params", {})
        src_mod = str(p.get("src_mod", ""))
        dst_mod = str(p.get("dst_mod", ""))
        pct = _as_float(p.get("pct"))
        if not src_mod or not dst_mod or pct == 0.0:
            continue
        src_val = _as_float(stats.get(src_mod, 0.0))
        stats[dst_mod] = _as_float(stats.get(dst_mod, 0.0)) + src_val * (pct / 100.0)

    # Snapshot pre-zero ES before any `cannot_have_es` / `no_es_regen_from_pre_es` zeroes ES.
    stats["max_es_pre_zero"] = max(
        _as_float(stats.get("max_es_pre_zero", 0.0)),
        _as_float(stats.get("max_es", 0.0)),
        _as_float(stats.get("es", 0.0)),
    )

    # 1c. Attribute/stat-per-stat scaling with optional cap.
    for _name, entry in equipped_prims:
        if entry.get("type") != "stat_per_stat":
            continue
        p = entry.get("params", {})
        src_stat = str(p.get("src_stat", ""))
        dst_stat = str(p.get("dst_stat", ""))
        per_amt = _as_float(p.get("per_amount"))
        dst_amt = _as_float(p.get("dst_amount"))
        if not src_stat or not dst_stat or per_amt <= 0.0 or dst_amt == 0.0:
            continue
        src_val = max(0.0, _as_float(stats.get(src_stat, 0.0)))
        meta = p.get("meta") if isinstance(p.get("meta"), Mapping) else _EMPTY_MAPPING
        mode = str(meta.get("mode", "floor")).strip().lower()
        steps = (src_val / per_amt) if mode == "continuous" else float(math.floor(src_val / per_amt))
        gain = steps * dst_amt
        cap = p.get("cap")
        if cap is not None:
            gain = min(gain, _as_float(cap))
        if dst_stat == "all_attributes":
            for ak in ("str", "dex", "int"):
                if ak in stats:
                    stats[ak] = max(0.0, _as_float(stats[ak]) + gain)
        else:
            stats[dst_stat] = _as_float(stats.get(dst_stat, 0.0)) + gain

    # 1d. Remaining additive/scaling rules (deltas, flat/per_stat spirit, charges, socket, conditional, downsides).
    for _name, entry in equipped_prims:
        ptype = entry.get("type")
        p = entry.get("params", {})

        if ptype == "res_override_or_cap":
            if p.get("max_res_delta") is not None:
                elements = _expand_elements(p.get("element"))
                md = _as_float(p.get("max_res_delta"))
                for el in elements:
                    key = f"{el}_max_res"
                    stats[key] = _as_float(stats.get(key, 75.0)) + md

        elif ptype == "skill_cost_and_spirit":
            kind = str(p.get("kind", "")).strip().lower()
            val = _as_float(p.get("value"))
            if kind == "spirit_flat":
                stats["spirit"] = _as_float(stats.get("spirit", 0.0)) + val
            elif kind == "spirit_per_stat":
                extra = p.get("params") if isinstance(p.get("params"), Mapping) else _EMPTY_MAPPING
                src_stat = str(extra.get("src_stat", p.get("src_stat", "")))
                per_amt = _as_float(extra.get("per_amount", p.get("per_amount")))
                dst_amt = _as_float(extra.get("dst_amount", p.get("dst_amount", val)))
                if src_stat and per_amt > 0.0 and dst_amt != 0.0:
                    src_val = max(0.0, _as_float(stats.get(src_stat, 0.0)))
                    gain = math.floor(src_val / per_amt) * dst_amt
                    cap = extra.get("cap", p.get("cap"))
                    if cap is not None:
                        cap_f = _as_float(cap)
                        gain = max(gain, cap_f) if cap_f < 0.0 else min(gain, cap_f)
                    stats["spirit"] = _as_float(stats.get("spirit", 0.0)) + gain
            elif kind == "reservation_eff_pct":
                stats["reservation_eff_pct"] = _as_float(stats.get("reservation_eff_pct", 0.0)) + val
            elif kind == "skill_cost_inc_pct":
                stats["skill_cost_inc_pct"] = _as_float(stats.get("skill_cost_inc_pct", 0.0)) + val
            elif kind == "blood_magic_life_cost":
                stats["blood_magic_life_cost"] = 1.0

        elif ptype == "rage_or_charge_mechanic":
            kind = str(p.get("kind", "")).strip().lower()
            val = _as_float(p.get("value"))
            if kind == "max_rage_delta":
                stats["max_rage"] = _as_float(stats.get("max_rage", 30.0)) + val
            elif kind == "max_frenzy_delta":
                stats["max_frenzy"] = _as_float(stats.get("max_frenzy", 3.0)) + val
            elif kind == "max_power_delta":
                stats["max_power"] = _as_float(stats.get("max_power", 3.0)) + val
            elif kind == "max_endurance_delta":
                stats["max_endurance"] = _as_float(stats.get("max_endurance", 3.0)) + val
            elif kind == "max_charges_all_delta":
                for ck, default in (("max_frenzy", 3.0), ("max_power", 3.0), ("max_endurance", 3.0)):
                    stats[ck] = _as_float(stats.get(ck, default)) + val
            elif kind:
                stats[kind] = _as_float(stats.get(kind, 0.0)) + val

        elif ptype == "socket_or_equipment_override":
            kind = str(p.get("kind", "")).strip().lower()
            val = _as_float(p.get("value"))
            if kind == "all_stats_inc_pct":
                mult = 1.0 + val / 100.0
                for sk in ("str", "dex", "int"):
                    if sk in stats:
                        stats[sk] = stats[sk] * mult

        elif ptype == "conditional_state_override":
            uptime = _resolve_conditional_uptime(p, context)
            if uptime > 0.0:
                effects = p.get("effects")
                if isinstance(effects, Mapping):
                    for ek, ev in effects.items():
                        stats[str(ek)] = _as_float(stats.get(str(ek), 0.0)) + _as_float(ev) * uptime

        elif ptype == "defence_mechanic_override":
            kind = str(p.get("kind", "")).strip().lower()
            val = _as_float(p.get("value"))
            if kind == "runic_ward_max":
                stats["runic_ward_max"] = _as_float(stats.get("runic_ward_max", 0.0)) + val
            elif kind == "ar_to_deflect_pct":
                stats["ar_to_deflect_pct"] = _as_float(stats.get("ar_to_deflect_pct", 0.0)) + val
            elif kind == "defend_with_armour_mult" and val > 0.0:
                if "armour" in stats:
                    stats["armour"] = stats["armour"] * val
            elif kind == "es_from_str_pct" and val > 0.0:
                gain = _as_float(stats.get("str", 0.0)) * (val / 100.0)
                stats["es"] = _as_float(stats.get("es", 0.0)) + gain
                stats["max_es"] = _as_float(stats.get("max_es", 0.0)) + gain
            elif kind == "no_es_regen_from_pre_es":
                pre_es = max(_as_float(stats.get("max_es_pre_zero", 0.0)), _as_float(stats.get("max_es", 0.0)))
                rate = val if val > 0.0 else 5.0
                stats["life_regen"] = _as_float(stats.get("life_regen", 0.0)) + pre_es * (rate / 100.0)
                stats["es"] = 0.0
                stats["max_es"] = 0.0
            elif kind == "cannot_have_es":
                stats["es"] = 0.0
                stats["max_es"] = 0.0
            elif kind == "divinity_from_es":
                pre_es = max(
                    _as_float(stats.get("max_es_pre_zero", 0.0)),
                    _as_float(stats.get("max_es", 0.0)),
                    _as_float(stats.get("es", 0.0)),
                )
                stats["max_divinity"] = _as_float(stats.get("max_divinity", 0.0)) + pre_es
                stats["es"] = 0.0
                stats["max_es"] = 0.0
            elif kind == "es_recharge_delay_set" and val > 0.0:
                stats["es_recharge_delay_set"] = max(_as_float(stats.get("es_recharge_delay_set", 0.0)), val)

        elif ptype == "self_damage_or_downside" and str(p.get("kind", "")).strip().lower() != "no_spirit":
            _apply_downside_pre_stat(stats, p)

    # Pass 2: absolute overrides (set_value, max_res_set, spirit_set).
    for _name, entry in equipped_prims:
        ptype = entry.get("type")
        p = entry.get("params", {})

        if ptype == "res_override_or_cap":
            elements = _expand_elements(p.get("element"))
            if p.get("set_value") is not None:
                sv = _as_float(p.get("set_value"))
                for el in elements:
                    stats[f"{el}_res"] = sv
            if p.get("max_res_set") is not None:
                ms = _as_float(p.get("max_res_set"))
                for el in elements:
                    stats[f"{el}_max_res"] = ms

        elif ptype == "skill_cost_and_spirit" and str(p.get("kind", "")).strip().lower() == "spirit_set":
            stats["spirit"] = _as_float(p.get("value"))

    # Pass 3: hard zeroing (no_spirit ALWAYS wins last regardless of item order).
    for _name, entry in equipped_prims:
        ptype = entry.get("type")
        p = entry.get("params", {})
        if ptype in {"skill_cost_and_spirit", "self_damage_or_downside"} and (
            str(p.get("kind", "")).strip().lower() == "no_spirit"
        ):
            stats["spirit"] = 0.0

    return stats


def _apply_downside_pre_stat(stats: dict[str, float], params: Mapping[str, Any]) -> None:
    kind = str(params.get("kind", "")).strip().lower()
    val = _as_float(params.get("value"))
    extra = params.get("params") if isinstance(params.get("params"), Mapping) else _EMPTY_MAPPING

    if kind == "res_penalty_all":
        penalty = abs(val)
        for el in _ELEMENT_NAMES:
            key = f"{el}_res"
            stats[key] = _as_float(stats.get(key, 0.0)) - penalty
        if extra.get("include_chaos") is True:
            stats["chaos_res"] = _as_float(stats.get("chaos_res", 0.0)) - penalty
    elif kind == "res_penalty_ele":
        penalty = abs(val)
        for el in _ELEMENT_NAMES:
            key = f"{el}_res"
            stats[key] = _as_float(stats.get(key, 0.0)) - penalty
    elif kind in {"res_penalty_fire", "res_penalty_cold", "res_penalty_lightning", "res_penalty_chaos"}:
        el = kind.removeprefix("res_penalty_")
        key = f"{el}_res"
        stats[key] = _as_float(stats.get(key, 0.0)) - abs(val)
    elif kind == "max_life_less_pct":
        mult = max(0.0, 1.0 - abs(val) / 100.0)
        for lk in ("life", "max_life"):
            if lk in stats:
                stats[lk] = stats[lk] * mult
    elif kind == "max_es_less_pct":
        mult = max(0.0, 1.0 - abs(val) / 100.0)
        for ek in ("es", "max_es"):
            if ek in stats:
                stats[ek] = stats[ek] * mult
    elif kind == "max_mana_less_pct":
        mult = max(0.0, 1.0 - abs(val) / 100.0)
        for mk in ("mana", "max_mana"):
            if mk in stats:
                stats[mk] = stats[mk] * mult
    elif kind == "life_less_flat":
        for lk in ("life", "max_life"):
            if lk in stats:
                stats[lk] = max(0.0, stats[lk] - abs(val))
    elif kind == "es_less_flat":
        for ek in ("es", "max_es"):
            if ek in stats:
                stats[ek] = max(0.0, stats[ek] - abs(val))
    elif kind == "mana_less_flat":
        for mk in ("mana", "max_mana"):
            if mk in stats:
                stats[mk] = max(0.0, stats[mk] - abs(val))
    elif kind in {"str_less_pct", "dex_less_pct", "int_less_pct"}:
        sk = kind.removesuffix("_less_pct")
        if sk in stats:
            stats[sk] = stats[sk] * max(0.0, 1.0 - abs(val) / 100.0)
    elif kind == "attr_less_pct":
        mult = max(0.0, 1.0 - abs(val) / 100.0)
        for sk in ("str", "dex", "int"):
            if sk in stats:
                stats[sk] = stats[sk] * mult
    elif kind == "no_spirit":
        stats["spirit"] = 0.0
    elif kind == "no_life_regen":
        stats["life_regen"] = 0.0
    elif kind == "no_mana_regen" or kind == "no_mana_recovery":
        stats["mana_regen"] = 0.0
        if kind == "no_mana_recovery":
            stats["non_regen_mana_lock"] = 1.0
    elif kind == "no_int_mana_bonus":
        stats["no_int_mana_bonus"] = 1.0
    elif kind == "es_recharge_delay_set" and val > 0.0:
        stats["es_recharge_delay_set"] = max(_as_float(stats.get("es_recharge_delay_set", 0.0)), val)
    elif kind == "lose_life_pct_on_kill":
        stats["lose_life_pct_on_kill"] = _as_float(stats.get("lose_life_pct_on_kill", 0.0)) + abs(val)
    elif kind == "lose_mana_pct_on_kill":
        stats["lose_mana_pct_on_kill"] = _as_float(stats.get("lose_mana_pct_on_kill", 0.0)) + abs(val)
    elif kind == "self_bleed_on_hit":
        stats["self_bleed_on_hit_chance"] = _as_float(stats.get("self_bleed_on_hit_chance", 0.0)) + abs(val)
    elif kind == "non_regen_mana_lock":
        stats["non_regen_mana_lock"] = 1.0
    elif kind == "no_life_flask_use":
        stats["no_life_flask_use"] = 1.0
    elif kind == "less_rage_effect_pct":
        stats["less_rage_effect_pct"] = _as_float(stats.get("less_rage_effect_pct", 0.0)) + abs(val)
    elif kind == "self_cursed_despair":
        pen = abs(val) if val != 0.0 else 41.0
        stats["chaos_res"] = _as_float(stats.get("chaos_res", 0.0)) - pen
    elif kind == "cannot_increase_rarity":
        stats["cannot_increase_rarity"] = 1.0
    elif kind == "stat_penalty":
        stat_name = str(extra.get("stat", ""))
        if stat_name:
            stats[stat_name] = _as_float(stats.get(stat_name, 0.0)) - abs(val)


def compute_hit_primitive_mods(
    equipped_prims: Sequence[tuple[str, Mapping[str, Any]]],
    *,
    context: str = "boss",
    skill_tags: frozenset[str] = frozenset(),
    enemy_ailments: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Aggregate hit/offence primitive modifiers for the given combat ``context``."""
    result: dict[str, Any] = {
        "conversions": [],
        "extra_as": [],
        "flat_added": {},
        "ailment_mods": [],
        "crit_mods": {
            "set_crit_chance": None,
            "set_base_weapon_crit": None,
            "set_crit_multi": None,
            "crit_chance_more_pct": 0.0,
            "crit_multi_delta": 0.0,
            "cannot_crit": False,
            "always_crit": False,
            "lucky_crit": None,
            "bifurcate_crits": False,
        },
        "weapon_mods": [],
        "presence_mods": [],
        "enemy_res_delta": {},
        "enemy_pdr_delta": 0.0,
        "ignore_enemy_res": [],
        "crit_ignore_enemy_res": [],
        "enemy_res_lowest": False,
        "pen_floor": None,
        "enemy_dmg_taken_inc_pct": 0.0,
        "luck_rolls": [],
        "lucky_damage": None,
        "unlucky_damage": False,
        "lucky_damage_scopes": set(),
        "unlucky_damage_scopes": set(),
        "lucky_crit_spell_chance": 0.0,
        "bimodal_min_or_max": False,
        "conditional_effects": {},
        "dmg_less_pct": 0.0,
        "attack_speed_less_pct": 0.0,
        "cast_speed_less_pct": 0.0,
        "crit_multi_less_pct": 0.0,
        "crit_spell_dmg_bonus_red_per_recent_crit": 0.0,
        "reduced_cold_damage_pct": 0.0,
        "cannot_use_proj_attacks": False,
        "no_warcries": False,
        "cannot_inflict_ele_ailments": False,
        "cannot_immobilise": False,
        "cannot_load_ammunition": False,
        "freeze_duration_less_pct": 0.0,
        "self_phys_pct_mana_cost": 0.0,
        "fire_dmg_on_ignite": 0.0,
        "dmg_more_mult": 1.0,
        "speed_more_mult": 1.0,
        "downsides": [],
        "cold_pen_vs_frozen": 0.0,
        "bleed_faster_pct": 0.0,
        "immobilise_threshold_pct": None,
        "fire_extra_per_block_pct": 0.0,
        "added_phys_pct_max_life": 0.0,
        "added_cold_pct_max_mana_min": 0.0,
        "added_cold_pct_max_mana_max": 0.0,
        "added_fire_per_25_str_min": 0.0,
        "added_fire_per_25_str_max": 0.0,
        "added_light_pct_max_mana_min": 0.0,
        "added_light_pct_max_mana_max": 0.0,
        "added_phys_per_block_min": 0.0,
        "added_phys_per_block_max": 0.0,
        "spell_total_cast_time_add_s": 0.0,
        "extra_max_life_cost_pct": 0.0,
        "extra_life_cost_pct_mana": 0.0,
        "life_cost_on_skill_use": 0.0,
        "spell_crit_per_100_life": 0.0,
        "spell_dmg_per_100_life": 0.0,
        "no_ele_dmg": False,
        "less_rage_effect_pct": 0.0,
        "molten_gold": False,
        "molten_gold_uptime": 0.0,
        "parried_mode_spell": False,
        "parried_mag_inc_pct": 0.0,
        "parried_dur_inc_pct": 0.0,
        "parry_crit_weakness_stacks": 0.0,
        "executioner_low_life_inc_pct": 0.0,
        "azmeri_spirit": None,
        "azmeri_spirit_uptime": 0.0,
    }
    if not equipped_prims:
        return result

    norm_ailments = {a.strip().lower() for a in enemy_ailments}
    conversions: list[tuple[str, str, float]] = result["conversions"]
    extra_as: list[tuple[str, str, float, str]] = result["extra_as"]
    flat_added: dict[str, tuple[float, float]] = result["flat_added"]
    ailment_mods: list[dict[str, Any]] = result["ailment_mods"]
    crit_mods: dict[str, Any] = result["crit_mods"]
    weapon_mods: list[dict[str, Any]] = result["weapon_mods"]
    presence_mods: list[dict[str, Any]] = result["presence_mods"]
    enemy_res_delta: dict[str, float] = result["enemy_res_delta"]
    ignore_enemy_res: list[str] = result["ignore_enemy_res"]
    crit_ignore_enemy_res: list[str] = result["crit_ignore_enemy_res"]
    luck_rolls: list[tuple[str, bool]] = result["luck_rolls"]
    lucky_scopes: set[str] = result["lucky_damage_scopes"]
    unlucky_scopes: set[str] = result["unlucky_damage_scopes"]
    cond_effects: dict[str, float] = result["conditional_effects"]
    downsides: list[dict[str, Any]] = result["downsides"]
    has_lucky_crit = False
    has_unlucky_crit = False

    for _name, entry in equipped_prims:
        ptype = entry.get("type")
        p = entry.get("params", {})

        if ptype == "damage_conversion_global":
            scope = p.get("scope")
            if scope is not None and not _scope_matches(scope, skill_tags):
                continue
            srcs = _expand_damage_types(p.get("src_type"))
            dsts = _expand_damage_types(p.get("dst_type"))
            pct = _as_float(p.get("pct"))
            if srcs and dsts and pct != 0.0:
                for s_dt in srcs:
                    for d_dt in dsts:
                        if s_dt != d_dt:
                            conversions.append((s_dt, d_dt, pct))

        elif ptype == "stat_per_stat":
            src_stat = str(p.get("src_stat", "")).strip().lower()
            dst_stat = str(p.get("dst_stat", "")).strip().lower()
            if src_stat == "max_life" and dst_stat == "flat_phys_attack":
                per_amt = _as_float(p.get("per_amount"), 1.0)
                dst_amt = _as_float(p.get("dst_amount"))
                if per_amt > 0.0 and dst_amt != 0.0:
                    result["added_phys_pct_max_life"] += (dst_amt / per_amt) * 100.0
            elif src_stat == "max_life" and dst_stat == "spell_crit_inc":
                per_amt = _as_float(p.get("per_amount"), 100.0)
                dst_amt = _as_float(p.get("dst_amount"))
                if per_amt > 0.0 and dst_amt != 0.0:
                    result["spell_crit_per_100_life"] += dst_amt * (100.0 / per_amt)
            elif src_stat == "max_life" and dst_stat == "spell_dmg_inc":
                per_amt = _as_float(p.get("per_amount"), 100.0)
                dst_amt = _as_float(p.get("dst_amount"))
                if per_amt > 0.0 and dst_amt != 0.0:
                    result["spell_dmg_per_100_life"] += dst_amt * (100.0 / per_amt)
            elif src_stat == "max_mana" and dst_stat == "flat_cold_attack_min_max":
                result["added_cold_pct_max_mana_min"] += _as_float(p.get("min_pct"), 7.0)
                result["added_cold_pct_max_mana_max"] += _as_float(p.get("max_pct"), 11.0)
            elif src_stat == "str" and dst_stat == "flat_fire_attack_min_max":
                per_amt = max(1e-9, _as_float(p.get("per_amount"), 25.0))
                scale_25 = 25.0 / per_amt
                result["added_fire_per_25_str_min"] += _as_float(p.get("min_per"), 5.0) * scale_25
                result["added_fire_per_25_str_max"] += _as_float(p.get("max_per"), 10.0) * scale_25
            elif src_stat == "max_mana" and dst_stat == "flat_light_attack_min_max":
                result["added_light_pct_max_mana_min"] += _as_float(p.get("min_pct"), 0.0)
                result["added_light_pct_max_mana_max"] += _as_float(p.get("max_pct"), 7.5)
            elif src_stat == "block_chance" and dst_stat == "flat_phys_attack_min_max":
                result["added_phys_per_block_min"] += _as_float(p.get("min_per"), 1.5)
                result["added_phys_per_block_max"] += _as_float(p.get("max_per"), 4.5)

        elif ptype == "extra_damage_as":
            scope = str(p.get("scope", "all")).strip().lower()
            src_raw = str(p.get("src_type", "")).strip().lower()
            dsts = _expand_damage_types(p.get("dst_type"))
            pct = _as_float(p.get("pct"))
            if scope == "block_chance" and "fire" in dsts and pct != 0.0:
                result["fire_extra_per_block_pct"] += pct
                continue
            if not _scope_matches(scope, skill_tags):
                continue
            if dsts and pct != 0.0:
                if src_raw in {"all", "", "damage"}:
                    for d_dt in dsts:
                        extra_as.append(("all", d_dt, pct, scope))
                else:
                    for s_dt in _expand_damage_types(src_raw):
                        for d_dt in dsts:
                            extra_as.append((s_dt, d_dt, pct, scope))

        elif ptype == "flat_damage_added":
            scope = str(p.get("scope", "all")).strip().lower()
            if not _scope_matches(scope, skill_tags):
                continue
            dmg_type = str(p.get("dmg_type", "")).strip().lower()
            if not dmg_type:
                continue
            lo = _as_float(p.get("min_val"))
            hi = _as_float(p.get("max_val"))
            prev_lo, prev_hi = flat_added.get(dmg_type, (0.0, 0.0))
            flat_added[dmg_type] = (prev_lo + lo, prev_hi + hi)

        elif ptype == "ailment_interaction":
            kind = str(p.get("kind", "")).strip().lower()
            ailment = str(p.get("ailment", "")).strip().lower() if p.get("ailment") else None
            val = _as_float(p.get("value"))
            extra = dict(p.get("params")) if isinstance(p.get("params"), Mapping) else {}
            ailment_mods.append({"kind": kind, "ailment": ailment, "value": val, "params": extra})
            if kind == "more_dmg_per_ailment" and norm_ailments:
                result["dmg_more_mult"] *= 1.0 + (val * len(norm_ailments)) / 100.0
            elif kind == "more_dmg_vs_ailment" and ailment and ailment in norm_ailments:
                result["dmg_more_mult"] *= 1.0 + val / 100.0
            elif kind == "bleed_faster_pct" or (ailment == "bleed" and extra.get("action") == "deal_damage_faster"):
                result["bleed_faster_pct"] += val
            elif kind == "immobilise_threshold_pct" and val > 0.0:
                cur_thr = result["immobilise_threshold_pct"]
                result["immobilise_threshold_pct"] = val if cur_thr is None else min(cur_thr, val)
            elif kind == "freeze_duration_less_pct" and val > 0.0:
                result["freeze_duration_less_pct"] += val

        elif ptype == "crit_override":
            scope = p.get("scope")
            if scope is not None and not _scope_matches(scope, skill_tags):
                continue
            kind = str(p.get("kind", "")).strip().lower()
            val = p.get("value")
            if kind == "set_crit_chance" and val is not None:
                crit_mods["set_crit_chance"] = _as_float(val)
            elif kind in {"set_base_weapon_crit", "set:base_crit_chance_weapons"} and val is not None:
                crit_mods["set_base_weapon_crit"] = _as_float(val)
            elif kind == "set_crit_multi" and val is not None:
                crit_mods["set_crit_multi"] = _as_float(val)
            elif kind == "crit_chance_more_pct" and val is not None:
                crit_mods["crit_chance_more_pct"] += _as_float(val)
            elif kind == "crit_multi_delta" and val is not None:
                crit_mods["crit_multi_delta"] += _as_float(val)
            elif kind == "cannot_crit":
                crit_mods["cannot_crit"] = True
            elif kind == "always_crit":
                crit_mods["always_crit"] = True
            elif kind == "lucky_crit":
                has_lucky_crit = True
            elif kind == "unlucky_crit":
                has_unlucky_crit = True
            elif kind == "bifurcate_crits":
                crit_mods["bifurcate_crits"] = True
            elif kind == "crit_override":
                sub_p = p.get("params") if isinstance(p.get("params"), Mapping) else _EMPTY_MAPPING
                action = str(sub_p.get("action", "")).strip().lower()
                if action == "set_weapon_crit_chance" and val is not None:
                    crit_mods["set_base_weapon_crit"] = _as_float(val)
                elif action == "phys_damage_lucky" and bool(val):
                    luck_rolls.append(("physical", True))
                    lucky_scopes.add("physical")
            # Also support direct parameter-key form (e.g. {"set_crit_multi": 0.0}, {"set_base_weapon_crit": 7.0}).
            if not kind:
                if p.get("set_crit_chance") is not None:
                    crit_mods["set_crit_chance"] = _as_float(p.get("set_crit_chance"))
                if p.get("set_base_weapon_crit") is not None:
                    crit_mods["set_base_weapon_crit"] = _as_float(p.get("set_base_weapon_crit"))
                if p.get("set_crit_multi") is not None:
                    crit_mods["set_crit_multi"] = _as_float(p.get("set_crit_multi"))
                if p.get("crit_chance_more_pct") is not None:
                    crit_mods["crit_chance_more_pct"] += _as_float(p.get("crit_chance_more_pct"))
                if p.get("crit_multi_delta") is not None:
                    crit_mods["crit_multi_delta"] += _as_float(p.get("crit_multi_delta"))
                if p.get("cannot_crit") is True:
                    crit_mods["cannot_crit"] = True
                if p.get("always_crit") is True:
                    crit_mods["always_crit"] = True
                if p.get("lucky_crit") is not None:
                    if bool(p.get("lucky_crit")):
                        has_lucky_crit = True
                    else:
                        has_unlucky_crit = True

        elif ptype == "res_override_or_cap":
            elements = _expand_elements(p.get("element"))
            if p.get("ignore_enemy_res") is True:
                target_list = crit_ignore_enemy_res if p.get("crit_only") is True else ignore_enemy_res
                for el in elements:
                    if el not in target_list:
                        target_list.append(el)
            if p.get("enemy_res_lowest") is True:
                result["enemy_res_lowest"] = True
            if p.get("pen_floor") is not None:
                pf = _as_float(p.get("pen_floor"))
                cur_pf = result["pen_floor"]
                result["pen_floor"] = pf if cur_pf is None else min(cur_pf, pf)

        elif ptype == "weapon_local_override":
            kind = str(p.get("kind", "")).strip().lower()
            val = _as_float(p.get("value"))
            extra = dict(p.get("params")) if isinstance(p.get("params"), Mapping) else {}
            weapon_mods.append({"kind": kind, "value": val, "params": extra})
            if kind == "cold_pen_vs_frozen" or extra.get("action") == "pen_res_vs_frozen":
                result["cold_pen_vs_frozen"] += val
            elif kind == "cannot_load_ammunition":
                result["cannot_load_ammunition"] = True

        elif ptype == "skill_cost_and_spirit":
            kind = str(p.get("kind", "")).strip().lower()
            extra = dict(p.get("params")) if isinstance(p.get("params"), Mapping) else {}
            action = str(extra.get("action", "")).strip().lower()
            val = _as_float(p.get("value"))
            if kind == "extra_max_life_cost_pct" or action == "extra_max_life_cost_pct":
                result["extra_max_life_cost_pct"] += abs(val)
            elif kind == "extra_life_cost_pct_mana" or action == "extra_life_cost_pct_mana":
                result["extra_life_cost_pct_mana"] += abs(val)
            elif kind == "life_cost_on_skill_use" or action == "life_cost_on_skill_use":
                result["life_cost_on_skill_use"] += abs(val)

        elif ptype == "presence_or_enemy_debuff":
            kind = str(p.get("kind", "")).strip().lower()
            val = _as_float(p.get("value"))
            extra = dict(p.get("params")) if isinstance(p.get("params"), Mapping) else {}
            presence_mods.append({"kind": kind, "value": val, "params": extra})
            if kind == "enemy_dmg_taken_inc_pct":
                result["enemy_dmg_taken_inc_pct"] += val
            elif kind == "enemy_res_delta":
                for el in _expand_elements(p.get("element") or extra.get("element", "ele")):
                    enemy_res_delta[el] = enemy_res_delta.get(el, 0.0) + val
            elif kind == "enemy_pdr_delta":
                result["enemy_pdr_delta"] += val
            elif kind == "molten_gold":
                mg_u = (
                    _clamp_uptime(p.get("uptime_boss"), 0.0)
                    if context.strip().lower() == "boss"
                    else _clamp_uptime(p.get("uptime_clear"), 0.0)
                )
                if mg_u > 0.0:
                    result["molten_gold"] = True
                    result["molten_gold_uptime"] = max(result["molten_gold_uptime"], mg_u)
            elif kind == "parried_mode_spell":
                result["parried_mode_spell"] = True
            elif kind == "parried_mag_inc_pct":
                result["parried_mag_inc_pct"] += val
            elif kind == "parried_dur_inc_pct":
                result["parried_dur_inc_pct"] += val
            elif kind == "parry_crit_weakness_stacks":
                result["parry_crit_weakness_stacks"] += val
            elif kind == "executioner_buff":
                result["executioner_low_life_inc_pct"] = max(
                    result["executioner_low_life_inc_pct"], val if val > 0.0 else 100.0
                )

        elif ptype == "damage_luck_roll":
            scope = str(p.get("scope", "damage")).strip().lower()
            lucky = bool(p.get("lucky", True))
            luck_rolls.append((scope, lucky))
            if scope in {"damage", "hit", "all", "elemental", "ele", "physical", "fire", "cold", "lightning", "chaos"}:
                if lucky:
                    lucky_scopes.add(scope)
                else:
                    unlucky_scopes.add(scope)
            elif scope == "crit":
                if lucky:
                    has_lucky_crit = True
                else:
                    has_unlucky_crit = True
            elif scope == "player_crit_spell_damage:all" and lucky:
                ch_pct = _as_float(p.get("chance_pct"), 22.5)
                result["lucky_crit_spell_chance"] = min(
                    1.0, result["lucky_crit_spell_chance"] + max(0.0, ch_pct) / 100.0
                )
            elif scope == "bimodal_min_or_max":
                result["bimodal_min_or_max"] = True

        elif ptype == "conditional_state_override":
            uptime = _resolve_conditional_uptime(p, context)
            spirit_nm = p.get("azmeri_spirit")
            if isinstance(spirit_nm, str) and spirit_nm and uptime > 0.0:
                result["azmeri_spirit"] = spirit_nm
                result["azmeri_spirit_uptime"] = max(result["azmeri_spirit_uptime"], uptime)
                sbuff = resolve_azmeri_spirit_buff(spirit_nm)
                for sk, sv in sbuff.items():
                    if sk == "extra_phys_pct":
                        extra_as.append(("all", "physical", sv * uptime, "all"))
                    elif sk == "extra_cold_pct":
                        extra_as.append(("all", "cold", sv * uptime, "all"))
                    elif sk == "extra_light_pct":
                        extra_as.append(("all", "lightning", sv * uptime, "all"))
                    elif sk == "extra_chaos_pct":
                        extra_as.append(("all", "chaos", sv * uptime, "all"))
                    else:
                        cond_effects[sk] = cond_effects.get(sk, 0.0) + sv * uptime
            if uptime > 0.0:
                effects = p.get("effects")
                if isinstance(effects, Mapping):
                    for ek, ev in effects.items():
                        key = str(ek)
                        cond_effects[key] = cond_effects.get(key, 0.0) + _as_float(ev) * uptime

        elif ptype == "self_damage_or_downside":
            kind = str(p.get("kind", "")).strip().lower()
            val = abs(_as_float(p.get("value")))
            extra = dict(p.get("params")) if isinstance(p.get("params"), Mapping) else {}
            downsides.append({"kind": kind, "value": val, "params": extra})
            if kind == "dmg_less_pct":
                result["dmg_less_pct"] += val
                result["dmg_more_mult"] *= max(0.0, 1.0 - val / 100.0)
            elif kind == "attack_speed_less_pct":
                result["attack_speed_less_pct"] += val
                result["speed_more_mult"] *= max(0.0, 1.0 - val / 100.0)
            elif kind == "cast_speed_less_pct":
                result["cast_speed_less_pct"] += val
            elif kind == "crit_multi_less_pct":
                result["crit_multi_less_pct"] += val
            elif kind == "spell_total_cast_time_add_s":
                result["spell_total_cast_time_add_s"] += val
            elif kind == "extra_max_life_cost_pct":
                result["extra_max_life_cost_pct"] += val
            elif kind == "extra_life_cost_pct_mana":
                result["extra_life_cost_pct_mana"] += val
            elif kind == "life_cost_on_skill_use":
                result["life_cost_on_skill_use"] += val
            elif kind == "no_ele_dmg":
                result["no_ele_dmg"] = True
            elif kind == "less_rage_effect_pct":
                result["less_rage_effect_pct"] += val
            elif kind == "cannot_use_proj_attacks":
                result["cannot_use_proj_attacks"] = True
            elif kind == "no_warcries":
                result["no_warcries"] = True
            elif kind == "cannot_inflict_ele_ailments":
                result["cannot_inflict_ele_ailments"] = True
            elif kind == "cannot_immobilise":
                result["cannot_immobilise"] = True
            elif kind == "reduced_cold_damage":
                result["reduced_cold_damage_pct"] += val
            elif kind == "crit_spell_dmg_bonus_red_per_recent_crit":
                result["crit_spell_dmg_bonus_red_per_recent_crit"] += val
            elif kind == "self_phys_pct_mana_cost":
                result["self_phys_pct_mana_cost"] += val
            elif kind == "self_damage_or_cost":
                mode = str(extra.get("mode", "")).strip().lower()
                mv = abs(_as_float(extra.get("value"), val))
                if mode == "fire_dmg_on_ignite":
                    result["fire_dmg_on_ignite"] += mv

    # Cancel lucky and unlucky rolls applying to the same scope (expanding global vs scoped cleanly).
    if has_lucky_crit and has_unlucky_crit:
        crit_mods["lucky_crit"] = None
    elif has_lucky_crit:
        crit_mods["lucky_crit"] = True
    elif has_unlucky_crit:
        crit_mods["lucky_crit"] = False
    global_luck_scopes = {"damage", "hit", "all"}
    ele_luck_scopes = {"elemental", "ele"}
    all_elem_types = {"fire", "cold", "lightning"}
    all_dmg_types = {"physical", "fire", "cold", "lightning", "chaos"}

    def _expand_luck(raw_scopes: set[str]) -> set[str]:
        out: set[str] = set()
        for sc_nm in raw_scopes:
            s_l = sc_nm.strip().lower()
            if s_l in global_luck_scopes:
                out.update(all_dmg_types)
            elif s_l in ele_luck_scopes:
                out.update(all_elem_types)
            else:
                out.add(s_l)
        return out

    if lucky_scopes and unlucky_scopes:
        eff_lk = _expand_luck(lucky_scopes)
        eff_uk = _expand_luck(unlucky_scopes)
        overlap = eff_lk & eff_uk
        if overlap:
            eff_lk -= overlap
            eff_uk -= overlap
            lucky_scopes.clear()
            lucky_scopes.update(eff_lk)
            unlucky_scopes.clear()
            unlucky_scopes.update(eff_uk)
    if lucky_scopes and not unlucky_scopes and _expand_luck(lucky_scopes) >= all_dmg_types:
        result["lucky_damage"] = True
        result["unlucky_damage"] = False
    elif unlucky_scopes and not lucky_scopes and _expand_luck(unlucky_scopes) >= all_dmg_types:
        result["lucky_damage"] = False
        result["unlucky_damage"] = True
    else:
        # Neutral, scoped, or mixed non-overlapping scopes: sim.py inspects lucky_damage_scopes / unlucky_damage_scopes.
        result["lucky_damage"] = None
        result["unlucky_damage"] = False

    return result


def compute_defense_primitive_mods(
    equipped_prims: Sequence[tuple[str, Mapping[str, Any]]],
    *,
    context: str = "boss",
) -> dict[str, Any]:
    """Aggregate defensive/EHP primitive modifiers for the given combat ``context``."""
    result: dict[str, Any] = {
        "damage_taken_as": [],
        "res_overrides": {},
        "max_res_deltas": {},
        "max_res_sets": {},
        "ignore_enemy_res": [],
        "crit_ignore_enemy_res": [],
        "enemy_res_equals_yours": [],
        "defence_overrides": [],
        "leech_recoup": [],
        "flask_charm": [],
        "dmg_taken_inc_pct": 0.0,
        "ele_dmg_taken_inc_pct": 0.0,
        "phys_dmg_taken_inc_pct": 0.0,
        "chaos_dmg_taken_inc_pct": 0.0,
        "max_life_less_pct": 0.0,
        "max_es_less_pct": 0.0,
        "max_mana_less_pct": 0.0,
        "life_drain_per_s_pct": 0.0,
        "life_recovery_rate_red_pct": 0.0,
        "res_penalty_all": 0.0,
        "no_life_regen": False,
        "no_mana_regen": False,
        "cannot_evade": False,
        "cannot_block": False,
        "lucky_block": False,
        "block_dmg_taken_pct": None,
        "onslaught_charm": False,
        "max_life_mult": 1.0,
        "max_es_mult": 1.0,
        "max_mana_mult": 1.0,
        "ehp_taken_mult": 1.0,
        "conditional_effects": {},
        "downsides": [],
        "self_bleed_on_hit_chance": 0.0,
        "no_int_mana_bonus": False,
        "es_recharge_delay_set": None,
        "lose_life_pct_on_kill": 0.0,
        "lose_mana_pct_on_kill": 0.0,
        "non_regen_mana_lock": False,
        "no_life_flask_use": False,
        "max_phys_dr_cap": None,
        "max_evade_chance_cap": None,
        "mana_loss_pct_on_block": 0.0,
        "self_cursed_despair_chaos_pen": 0.0,
        "dot_bypass_es": False,
        "enemies_extra_fire_pct": 0.0,
        "res_penalty_per_power_charge": 0.0,
        "dark_whisper_drain": False,
        "cannot_use_other_ring": False,
        "disable_body_armour": False,
        "cannot_dual_wield": False,
        "self_life_pct_no_runic_ward": 0.0,
        "less_life_recovered_pct": 0.0,
        "runic_ward_max": 0.0,
        "runic_ward_to_guard_pct": 0.0,
        "runic_influx": False,
        "fragile_regrowth": False,
        "daressos_dance": False,
        "aegis_es_on_block_pct": 0.0,
        "magic_barrier_deflect_prevent_pct": 0.0,
        "reins_petrified_blood": False,
        "ar_to_deflect_pct": 0.0,
        "armour_mult": 1.0,
        "dmg_taken_red_pct": 0.0,
        "doryani_armour_to_light": False,
        "qotf_ms_override": False,
        "qotf_ms_params": None,
        "immaculate_divinity": False,
        "cannot_have_es": False,
        "flask_charges_used_inc_pct": 0.0,
        "hit_bypass_es_below_half_pct": 0.0,
        "self_chaos_per_endurance": 0.0,
        "entropic_wasting_chaos_dot": 0.0,
        "fire_dmg_on_ignite": 0.0,
        "chaos_dmg_pct_current_mana_on_flask_end": 0.0,
        "overencumbrance_on_dodge_roll": False,
        "charms_cannot_be_used": False,
        "curses_reflected_to_self": False,
        "lose_life_flat_on_kill": 0.0,
        "enemy_hit_unlucky_scopes": set(),
    }
    if not equipped_prims:
        return result

    taken_as: list[tuple[str, str, float, bool]] = result["damage_taken_as"]
    res_overrides: dict[str, float] = result["res_overrides"]
    max_res_deltas: dict[str, float] = result["max_res_deltas"]
    max_res_sets: dict[str, float] = result["max_res_sets"]
    ignore_enemy_res: list[str] = result["ignore_enemy_res"]
    crit_ignore_enemy_res: list[str] = result["crit_ignore_enemy_res"]
    enemy_res_eq: list[str] = result["enemy_res_equals_yours"]
    defence_overrides: list[dict[str, Any]] = result["defence_overrides"]
    leech_recoup: list[dict[str, Any]] = result["leech_recoup"]
    flask_charm: list[dict[str, Any]] = result["flask_charm"]
    cond_effects: dict[str, float] = result["conditional_effects"]
    downsides: list[dict[str, Any]] = result["downsides"]

    for _name, entry in equipped_prims:
        ptype = entry.get("type")
        p = entry.get("params", {})

        if ptype == "damage_taken_as":
            src_raw = str(p.get("src_type", "")).strip().lower()
            dsts = _expand_damage_types(p.get("dst_type"))
            pct = _as_float(p.get("pct"))
            hit_only = bool(p.get("hit_only", False))
            if dsts and pct != 0.0:
                if src_raw in {"non_fire", "non-fire", "all_non_fire"}:
                    for d_dt in dsts:
                        taken_as.append(("non_fire", d_dt, pct, hit_only))
                else:
                    for s_dt in _expand_damage_types(src_raw):
                        for d_dt in dsts:
                            if s_dt != d_dt:
                                taken_as.append((s_dt, d_dt, pct, hit_only))

        elif ptype == "res_override_or_cap":
            elements = _expand_elements(p.get("element"))
            if p.get("set_value") is not None:
                sv = _as_float(p.get("set_value"))
                for el in elements:
                    res_overrides[el] = sv
            if p.get("max_res_delta") is not None:
                md = _as_float(p.get("max_res_delta"))
                for el in elements:
                    max_res_deltas[el] = max_res_deltas.get(el, 0.0) + md
            if p.get("max_res_set") is not None:
                ms = _as_float(p.get("max_res_set"))
                for el in elements:
                    max_res_sets[el] = ms
            if p.get("ignore_enemy_res") is True:
                target_list = crit_ignore_enemy_res if p.get("crit_only") is True else ignore_enemy_res
                for el in elements:
                    if el not in target_list:
                        target_list.append(el)
            if p.get("enemy_res_equals_yours") is True:
                for el in elements:
                    if el not in enemy_res_eq:
                        enemy_res_eq.append(el)

        elif ptype == "defence_mechanic_override":
            kind = str(p.get("kind", "")).strip().lower()
            val = _as_float(p.get("value"))
            extra = dict(p.get("params")) if isinstance(p.get("params"), Mapping) else {}
            defence_overrides.append({"kind": kind, "value": val, "params": extra})
            if kind == "cannot_block":
                result["cannot_block"] = True
            elif kind == "cannot_evade":
                result["cannot_evade"] = True
            elif kind == "no_life_regen":
                result["no_life_regen"] = True
            elif kind == "no_mana_regen":
                result["no_mana_regen"] = True
            elif kind in {"lucky_block", "block_lucky"}:
                result["lucky_block"] = True
            elif kind in {"block_dmg_taken_pct", "damage_from_blocked_hits_pct"}:
                result["block_dmg_taken_pct"] = val
            elif kind == "runic_ward_max":
                result["runic_ward_max"] += val
            elif kind == "runic_ward_to_guard_pct":
                result["runic_ward_to_guard_pct"] = max(result["runic_ward_to_guard_pct"], val)
            elif kind == "runic_influx":
                result["runic_influx"] = True
            elif kind == "fragile_regrowth":
                result["fragile_regrowth"] = True
            elif kind == "daressos_dance":
                result["daressos_dance"] = True
            elif kind == "aegis_es_on_block_pct":
                result["aegis_es_on_block_pct"] += val
            elif kind == "magic_barrier_on_parry":
                result["magic_barrier_deflect_prevent_pct"] += val
            elif kind == "petrified_blood_cb_threshold":
                result["reins_petrified_blood"] = True
            elif kind == "ar_to_deflect_pct":
                result["ar_to_deflect_pct"] += val
            elif kind == "defend_with_armour_mult" and val > 0.0:
                result["armour_mult"] *= val
            elif kind == "dmg_taken_red_pct":
                result["dmg_taken_red_pct"] += val
            elif kind == "armour_applies_to_lightning_ignore_res":
                result["doryani_armour_to_light"] = True
            elif kind == "es_recharge_delay_set" and val > 0.0:
                cur_d = result["es_recharge_delay_set"]
                result["es_recharge_delay_set"] = val if cur_d is None else max(cur_d, val)
            elif kind in {"ms_override_evasion_cap", "qotf_ms_override"}:
                result["qotf_ms_override"] = True
                raw_v = p.get("value")
                if isinstance(raw_v, Mapping):
                    result["qotf_ms_params"] = dict(raw_v)
                else:
                    result["qotf_ms_params"] = {"base_ms_pct": 25.0, "evasion_per_1pct": 600.0, "cap_pct": 75.0}
            elif kind == "cannot_have_es":
                result["cannot_have_es"] = True
            elif kind == "divinity_from_es":
                result["immaculate_divinity"] = True
            elif kind == "dot_bypass_es":
                result["dot_bypass_es"] = True
            elif kind in {"max_cap:max_evade_chance", "max_evade_chance_cap"} and val > 0.0:
                cur_ev = result["max_evade_chance_cap"]
                result["max_evade_chance_cap"] = val if cur_ev is None else min(cur_ev, val)
            elif kind in {"max_cap:max_phys_dr", "max_phys_dr_cap"} and val > 0.0:
                cur_pd = result["max_phys_dr_cap"]
                result["max_phys_dr_cap"] = val if cur_pd is None else min(cur_pd, val)

        elif ptype == "leech_and_recoup":
            kind = str(p.get("kind", "")).strip().lower()
            val = _as_float(p.get("value"))
            extra = dict(p.get("params")) if isinstance(p.get("params"), Mapping) else {}
            leech_recoup.append({"kind": kind, "value": val, "params": extra})

        elif ptype == "flask_or_charm_mechanic":
            kind = str(p.get("kind", "")).strip().lower()
            val = _as_float(p.get("value"))
            extra = dict(p.get("params")) if isinstance(p.get("params"), Mapping) else {}
            flask_charm.append({"kind": kind, "value": val, "params": extra})
            if kind == "onslaught_charm" and val > 0.0:
                result["onslaught_charm"] = True

        elif ptype == "conditional_state_override":
            uptime = _resolve_conditional_uptime(p, context)
            spirit_nm = p.get("azmeri_spirit")
            if isinstance(spirit_nm, str) and spirit_nm and uptime > 0.0:
                sbuff = resolve_azmeri_spirit_buff(spirit_nm)
                if sbuff.get("dmg_taken_red_pct", 0.0) > 0.0:
                    result["dmg_taken_red_pct"] += sbuff["dmg_taken_red_pct"] * uptime
                for sk, sv in sbuff.items():
                    cond_effects[sk] = cond_effects.get(sk, 0.0) + sv * uptime
            if uptime > 0.0:
                effects = p.get("effects")
                if isinstance(effects, Mapping):
                    for ek, ev in effects.items():
                        key = str(ek)
                        cond_effects[key] = cond_effects.get(key, 0.0) + _as_float(ev) * uptime

        elif ptype == "socket_or_equipment_override":
            kind = str(p.get("kind", "")).strip().lower()
            if kind == "cannot_use_other_ring":
                result["cannot_use_other_ring"] = True
            elif kind == "disable_body_armour":
                result["disable_body_armour"] = True
            elif kind == "cannot_dual_wield":
                result["cannot_dual_wield"] = True

        elif ptype == "damage_luck_roll":
            if p.get("during_charm_effect") or p.get("conditional"):
                continue
            scope = str(p.get("scope", "")).strip().lower()
            lucky = bool(p.get("lucky", True))
            if not lucky:
                if scope == "damage_taken":
                    result["enemy_hit_unlucky_scopes"].add("all_low_life")
                elif scope == "enemy_hit_damage:lightning":
                    result["enemy_hit_unlucky_scopes"].add("lightning")
                elif scope == "enemy_phys_hit":
                    result["enemy_hit_unlucky_scopes"].add("physical")

        elif ptype == "self_damage_or_downside":
            kind = str(p.get("kind", "")).strip().lower()
            val = abs(_as_float(p.get("value")))
            extra = dict(p.get("params")) if isinstance(p.get("params"), Mapping) else {}
            downsides.append({"kind": kind, "value": val, "params": extra})
            mode = str(extra.get("mode", "")).strip().lower()
            if kind == "dmg_taken_inc_pct":
                result["dmg_taken_inc_pct"] += val
            elif kind == "ele_dmg_taken_inc_pct":
                result["ele_dmg_taken_inc_pct"] += val
            elif kind == "phys_dmg_taken_inc_pct":
                result["phys_dmg_taken_inc_pct"] += val
            elif kind == "chaos_dmg_taken_inc_pct":
                result["chaos_dmg_taken_inc_pct"] += val
            elif kind == "max_life_less_pct":
                result["max_life_less_pct"] += val
                result["max_life_mult"] *= max(0.0, 1.0 - val / 100.0)
            elif kind == "max_es_less_pct":
                result["max_es_less_pct"] += val
                result["max_es_mult"] *= max(0.0, 1.0 - val / 100.0)
            elif kind == "max_mana_less_pct":
                result["max_mana_less_pct"] += val
                result["max_mana_mult"] *= max(0.0, 1.0 - val / 100.0)
            elif kind == "life_drain_per_s_pct":
                result["life_drain_per_s_pct"] += val
            elif kind == "life_recovery_rate_red_pct":
                result["life_recovery_rate_red_pct"] += val
            elif kind == "res_penalty_all":
                result["res_penalty_all"] += val
            elif kind == "no_life_regen":
                result["no_life_regen"] = True
            elif kind == "no_mana_regen":
                result["no_mana_regen"] = True
            elif kind == "cannot_evade":
                result["cannot_evade"] = True
            elif kind == "cannot_block":
                result["cannot_block"] = True
            elif kind == "self_bleed_on_hit":
                result["self_bleed_on_hit_chance"] += val
            elif kind == "no_int_mana_bonus":
                result["no_int_mana_bonus"] = True
            elif kind == "es_recharge_delay_set" and val > 0.0:
                cur_d = result["es_recharge_delay_set"]
                result["es_recharge_delay_set"] = val if cur_d is None else max(cur_d, val)
            elif kind == "lose_life_pct_on_kill":
                result["lose_life_pct_on_kill"] += val
            elif kind == "lose_mana_pct_on_kill":
                result["lose_mana_pct_on_kill"] += val
            elif kind == "non_regen_mana_lock":
                result["non_regen_mana_lock"] = True
            elif kind == "no_life_flask_use":
                result["no_life_flask_use"] = True
            elif kind == "max_phys_dr_cap" and val > 0.0:
                cur_c = result["max_phys_dr_cap"]
                result["max_phys_dr_cap"] = val if cur_c is None else min(cur_c, val)
            elif kind == "mana_loss_pct_on_block" or mode == "mana_loss_pct_on_block":
                ml_v = val if val > 0.0 else abs(_as_float(extra.get("value")))
                result["mana_loss_pct_on_block"] += ml_v
            elif kind == "self_cursed_despair":
                result["self_cursed_despair_chaos_pen"] += val if val > 0.0 else 41.0
            elif kind == "self_dot_bypass_es":
                result["dot_bypass_es"] = True
            elif kind == "enemies_extra_fire_pct":
                result["enemies_extra_fire_pct"] += val
            elif kind == "res_penalty_per_power_charge":
                result["res_penalty_per_power_charge"] += val
            elif kind == "dark_whisper_drain":
                result["dark_whisper_drain"] = True
            elif kind == "cannot_use_other_ring":
                result["cannot_use_other_ring"] = True
            elif kind == "disable_body_armour":
                result["disable_body_armour"] = True
            elif kind == "cannot_dual_wield":
                result["cannot_dual_wield"] = True
            elif kind == "self_life_pct_no_runic_ward":
                result["self_life_pct_no_runic_ward"] += val
            elif kind == "less_life_recovered_pct":
                result["less_life_recovered_pct"] = max(result["less_life_recovered_pct"], val)
            elif kind == "block_dmg_taken_pct":
                result["block_dmg_taken_pct"] = val
            elif kind == "flask_charges_used_inc_pct":
                result["flask_charges_used_inc_pct"] += val
            elif kind == "hit_bypass_es_below_half_pct":
                result["hit_bypass_es_below_half_pct"] += val
            elif kind == "self_chaos_per_endurance":
                result["self_chaos_per_endurance"] += val
            elif kind == "entropic_wasting_chaos_dot":
                result["entropic_wasting_chaos_dot"] += val
            elif kind == "overencumbrance_on_dodge_roll":
                result["overencumbrance_on_dodge_roll"] = True
            elif kind == "charms_cannot_be_used":
                result["charms_cannot_be_used"] = True
            elif kind == "curses_reflected_to_self":
                result["curses_reflected_to_self"] = True
            elif kind == "lose_life_flat_on_kill":
                result["lose_life_flat_on_kill"] += val
            elif kind == "no_mana_recovery":
                result["no_mana_regen"] = True
                result["non_regen_mana_lock"] = True
            elif kind == "self_damage_or_cost":
                mv = abs(_as_float(extra.get("value"), val))
                if mode == "fire_dmg_on_ignite":
                    result["fire_dmg_on_ignite"] += mv
                elif mode == "chaos_dmg_pct_current_mana_on_flask_end":
                    result["chaos_dmg_pct_current_mana_on_flask_end"] += mv

    result["ehp_taken_mult"] = 1.0 + result["dmg_taken_inc_pct"] / 100.0
    return result


def compute_spirit_primitive_mods(
    equipped_prims: Sequence[tuple[str, Mapping[str, Any]]],
) -> dict[str, Any]:
    """Aggregate spirit, reservation, and Blood Magic primitive modifiers."""
    result: dict[str, Any] = {
        "no_spirit": False,
        "spirit_set": None,
        "spirit_flat": 0.0,
        "reservation_eff_pct": 0.0,
        "spirit_per_stat": [],
        "blood_magic_life_cost": False,
        "downsides": [],
    }
    if not equipped_prims:
        return result

    spirit_per_stat: list[dict[str, Any]] = result["spirit_per_stat"]
    downsides: list[dict[str, Any]] = result["downsides"]

    for _name, entry in equipped_prims:
        ptype = entry.get("type")
        p = entry.get("params", {})

        if ptype == "skill_cost_and_spirit":
            kind = str(p.get("kind", "")).strip().lower()
            val = p.get("value")
            extra = dict(p.get("params")) if isinstance(p.get("params"), Mapping) else {}
            if kind == "no_spirit":
                result["no_spirit"] = True
            elif kind == "spirit_set" and val is not None:
                result["spirit_set"] = _as_float(val)
            elif kind == "spirit_flat" and val is not None:
                result["spirit_flat"] += _as_float(val)
            elif kind == "reservation_eff_pct" and val is not None:
                result["reservation_eff_pct"] += _as_float(val)
            elif kind == "spirit_per_stat":
                spirit_per_stat.append(
                    {
                        "src_stat": str(extra.get("src_stat", "")),
                        "per_amount": _as_float(extra.get("per_amount")),
                        "dst_amount": _as_float(extra.get("dst_amount", val)),
                        "cap": _as_float(extra["cap"]) if extra.get("cap") is not None else None,
                    }
                )
            elif kind == "blood_magic_life_cost":
                result["blood_magic_life_cost"] = True

        elif ptype == "stat_per_stat":
            if str(p.get("dst_stat", "")).strip().lower() == "spirit":
                spirit_per_stat.append(
                    {
                        "src_stat": str(p.get("src_stat", "")),
                        "per_amount": _as_float(p.get("per_amount")),
                        "dst_amount": _as_float(p.get("dst_amount")),
                        "cap": _as_float(p["cap"]) if p.get("cap") is not None else None,
                    }
                )

        elif ptype == "self_damage_or_downside":
            kind = str(p.get("kind", "")).strip().lower()
            val = abs(_as_float(p.get("value")))
            extra = dict(p.get("params")) if isinstance(p.get("params"), Mapping) else {}
            if kind == "no_spirit":
                result["no_spirit"] = True
                downsides.append({"kind": kind, "value": val, "params": extra})
            elif kind == "blood_magic_life_cost":
                result["blood_magic_life_cost"] = True
                downsides.append({"kind": kind, "value": val, "params": extra})

    return result
