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
    "CANONICAL_PRIMITIVES",
    "DEFAULT_PRIMITIVES_JSON_PATH",
    "FrozenMapping",
    "apply_pre_stat_primitives",
    "collect_granted_keystones",
    "compute_defense_primitive_mods",
    "compute_hit_primitive_mods",
    "compute_spirit_primitive_mods",
    "expected_lucky_prob",
    "expected_lucky_range",
    "extract_equipped_primitives",
    "get_unique_primitives",
    "is_unique_primitive_modeled",
    "load_unique_primitives_catalog",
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
        if out is None:
            out = []
        for entry in prims:
            out.append((name, entry))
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


def _scope_matches(scope: Any, skill_tags: frozenset[str]) -> bool:
    if scope is None:
        return True
    s = str(scope).strip().lower()
    if s in _SCOPE_WILDCARDS:
        return True
    if not skill_tags:
        return False
    norm_tags = {t.strip().lower() for t in skill_tags}
    return s in norm_tags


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
        if p.get("remove_src") is True:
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
        steps = math.floor(src_val / per_amt)
        gain = steps * dst_amt
        cap = p.get("cap")
        if cap is not None:
            gain = min(gain, _as_float(cap))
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
                        gain = min(gain, _as_float(cap))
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
            elif kind:
                stats[kind] = _as_float(stats.get(kind, 0.0)) + val

        elif ptype == "conditional_state_override":
            uptime = _resolve_conditional_uptime(p, context)
            if uptime > 0.0:
                effects = p.get("effects")
                if isinstance(effects, Mapping):
                    for ek, ev in effects.items():
                        stats[str(ek)] = _as_float(stats.get(str(ek), 0.0)) + _as_float(ev) * uptime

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
    elif kind == "no_mana_regen":
        stats["mana_regen"] = 0.0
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
        },
        "weapon_mods": [],
        "presence_mods": [],
        "enemy_res_delta": {},
        "ignore_enemy_res": [],
        "enemy_res_lowest": False,
        "pen_floor": None,
        "enemy_dmg_taken_inc_pct": 0.0,
        "luck_rolls": [],
        "lucky_damage": None,
        "unlucky_damage": False,
        "lucky_damage_scopes": set(),
        "unlucky_damage_scopes": set(),
        "conditional_effects": {},
        "dmg_less_pct": 0.0,
        "attack_speed_less_pct": 0.0,
        "cast_speed_less_pct": 0.0,
        "crit_multi_less_pct": 0.0,
        "dmg_more_mult": 1.0,
        "speed_more_mult": 1.0,
        "downsides": [],
        "cold_pen_vs_frozen": 0.0,
        "bleed_faster_pct": 0.0,
        "immobilise_threshold_pct": None,
        "fire_extra_per_block_pct": 0.0,
        "added_phys_pct_max_life": 0.0,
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
    luck_rolls: list[tuple[str, bool]] = result["luck_rolls"]
    lucky_scopes: set[str] = result["lucky_damage_scopes"]
    unlucky_scopes: set[str] = result["unlucky_damage_scopes"]
    cond_effects: dict[str, float] = result["conditional_effects"]
    downsides: list[dict[str, Any]] = result["downsides"]

    for _name, entry in equipped_prims:
        ptype = entry.get("type")
        p = entry.get("params", {})

        if ptype == "damage_conversion_global":
            src = str(p.get("src_type", "")).strip().lower()
            dst = str(p.get("dst_type", "")).strip().lower()
            pct = _as_float(p.get("pct"))
            if src and dst and pct != 0.0:
                conversions.append((src, dst, pct))

        elif ptype == "stat_per_stat":
            src_stat = str(p.get("src_stat", "")).strip().lower()
            dst_stat = str(p.get("dst_stat", "")).strip().lower()
            if src_stat == "max_life" and dst_stat == "flat_phys_attack":
                per_amt = _as_float(p.get("per_amount"), 1.0)
                dst_amt = _as_float(p.get("dst_amount"))
                if per_amt > 0.0 and dst_amt != 0.0:
                    result["added_phys_pct_max_life"] += (dst_amt / per_amt) * 100.0

        elif ptype == "extra_damage_as":
            scope = str(p.get("scope", "all")).strip().lower()
            src = str(p.get("src_type", "")).strip().lower()
            dst = str(p.get("dst_type", "")).strip().lower()
            pct = _as_float(p.get("pct"))
            if scope == "block_chance" and dst == "fire" and pct != 0.0:
                result["fire_extra_per_block_pct"] += pct
                continue
            if not _scope_matches(scope, skill_tags):
                continue
            if src and dst and pct != 0.0:
                extra_as.append((src, dst, pct, scope))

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

        elif ptype == "crit_override":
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
                crit_mods["lucky_crit"] = True
            elif kind == "unlucky_crit":
                crit_mods["lucky_crit"] = False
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
                    crit_mods["lucky_crit"] = bool(p.get("lucky_crit"))

        elif ptype == "res_override_or_cap":
            elements = _expand_elements(p.get("element"))
            if p.get("ignore_enemy_res") is True:
                for el in elements:
                    if el not in ignore_enemy_res:
                        ignore_enemy_res.append(el)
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

        elif ptype == "damage_luck_roll":
            scope = str(p.get("scope", "damage")).strip().lower()
            lucky = bool(p.get("lucky", True))
            luck_rolls.append((scope, lucky))
            if scope in {"damage", "hit", "all", "lightning", "elemental"}:
                if lucky:
                    lucky_scopes.add(scope)
                else:
                    unlucky_scopes.add(scope)
            elif scope == "crit":
                crit_mods["lucky_crit"] = lucky

        elif ptype == "conditional_state_override":
            uptime = _resolve_conditional_uptime(p, context)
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

    # Cancel lucky and unlucky rolls applying to the same scope (or conflicting global scopes).
    overlap = lucky_scopes & unlucky_scopes
    if overlap:
        lucky_scopes -= overlap
        unlucky_scopes -= overlap
    global_luck_scopes = {"damage", "hit", "all"}
    if (lucky_scopes & global_luck_scopes) and (unlucky_scopes & global_luck_scopes):
        lucky_scopes -= global_luck_scopes
        unlucky_scopes -= global_luck_scopes
    if lucky_scopes and not unlucky_scopes:
        result["lucky_damage"] = True
        result["unlucky_damage"] = False
    elif unlucky_scopes and not lucky_scopes:
        result["lucky_damage"] = False
        result["unlucky_damage"] = True
    else:
        # Neutral: sim.py checks `lucky_damage is not None` to distinguish neutral from unlucky.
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
    }
    if not equipped_prims:
        return result

    taken_as: list[tuple[str, str, float, bool]] = result["damage_taken_as"]
    res_overrides: dict[str, float] = result["res_overrides"]
    max_res_deltas: dict[str, float] = result["max_res_deltas"]
    max_res_sets: dict[str, float] = result["max_res_sets"]
    ignore_enemy_res: list[str] = result["ignore_enemy_res"]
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
            src = str(p.get("src_type", "")).strip().lower()
            dst = str(p.get("dst_type", "")).strip().lower()
            pct = _as_float(p.get("pct"))
            hit_only = bool(p.get("hit_only", False))
            if src and dst and pct != 0.0:
                taken_as.append((src, dst, pct, hit_only))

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
                for el in elements:
                    if el not in ignore_enemy_res:
                        ignore_enemy_res.append(el)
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
