"""Exact PoE2 1.0 Timeless Jewel Engine (`Heroic Tragedy` & `Undying Hate`).

Uses GGG's PoE2 swapped-x/y TinyMT32 variant verified bit-exact against
``PathOfBuilding-PoE2`` PR #3194 lookup tables (3,125/3,125 on both
``HeroicTragedy.zip`` and ``UndyingHate.zip``, 6/6 break records, 12/12
desecrated override placement records), executed directly via the native
Blood engine (``core._blood_bridge``).
"""

from __future__ import annotations

import functools
import json
import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from sebbuild_poe2.core import _blood_bridge
from sebbuild_poe2.core import paths as _P

_TIMELESS_DATA_PATH = _P.POE2DB_DIR / "timeless_passives_1.0.json"

HEROIC_TRAGEDY_VERSION = 6
UNDYING_HATE_VERSION = 7

_M32 = 0xFFFFFFFF

_TRIBUTE_PER_RE = re.compile(
    r"\s*per\s+(\d+)\s+Tribute(?:\s+you\s+have)?(?:\s+when\s+following\s+Commands)?\s*$",
    re.IGNORECASE,
)
_TRIBUTE_MIN_RE = re.compile(r"\s*if\s+you\s+have\s+at\s+least\s+(\d+)\s+Tribute\s*$", re.IGNORECASE)

# Explicit canonical stat-key parsers for the Kalguur / Abyssal / Override lines that
# `item_model.parse_mod_line` does not natively recognize (verified in `01_timeless_engine.md` §4).
_EXTRA_PATTERNS: tuple[tuple[re.Pattern[str], str, float], ...] = (
    (re.compile(r"^\+?(\d+(?:\.\d+)?)% increased Tribute$", re.IGNORECASE), "inc_tribute_pct", 1.0),
    (re.compile(r"^\+?(\d+(?:\.\d+)?)% increased Curse Duration$", re.IGNORECASE), "inc_curse_duration_pct", 1.0),
    (
        re.compile(r"^\+?(\d+(?:\.\d+)?)% increased effect of Arcane Surge on you$", re.IGNORECASE),
        "arcane_surge_effect_pct",
        1.0,
    ),
    (
        re.compile(r"^\+?(\d+(?:\.\d+)?)% increased Cold Exposure Effect$", re.IGNORECASE),
        "cold_exposure_effect_pct",
        1.0,
    ),
    (
        re.compile(r"^\+?(\d+(?:\.\d+)?)% increased Fire Exposure Effect$", re.IGNORECASE),
        "fire_exposure_effect_pct",
        1.0,
    ),
    (
        re.compile(r"^\+?(\d+(?:\.\d+)?)% increased Lightning Exposure Effect$", re.IGNORECASE),
        "light_exposure_effect_pct",
        1.0,
    ),
    (re.compile(r"^\+?(\d+(?:\.\d+)?)% increased Totem Life$", re.IGNORECASE), "inc_totem_life_pct", 1.0),
    (
        re.compile(r"^\+?(\d+(?:\.\d+)?)% increased Warcry Cooldown Recovery Rate$", re.IGNORECASE),
        "warcry_cdr_pct",
        1.0,
    ),
    (
        re.compile(
            r"^\+?(\d+(?:\.\d+)?)% increased Armour, Evasion and Energy Shield from Equipped Shield$", re.IGNORECASE
        ),
        "inc_shield_defences_pct",
        1.0,
    ),
    (
        re.compile(r"^\+?(\d+(?:\.\d+)?)% Surpassing chance to Pierce a target$", re.IGNORECASE),
        "pierce_chance_pct",
        1.0,
    ),
    (
        re.compile(r"^\+?(\d+(?:\.\d+)?)% increased Flask and Charm Charges gained$", re.IGNORECASE),
        "flask_charges_gained_inc",
        1.0,
    ),
    (re.compile(r"^\+?(\d+(?:\.\d+)?)% chance to Blind Enemies on Hit$", re.IGNORECASE), "blind_chance_on_hit", 1.0),
    (
        re.compile(
            r"^Projectiles have (\d+(?:\.\d+)?)% chance to Chain an additional time from terrain$", re.IGNORECASE
        ),
        "terrain_chain_chance_pct",
        1.0,
    ),
    (
        re.compile(r"^Minions have (\d+(?:\.\d+)?)% increased Attack and Cast Speed$", re.IGNORECASE),
        "minion_attack_speed",
        1.0,
    ),
    (re.compile(r"^Minions deal (\d+(?:\.\d+)?)% increased damage$", re.IGNORECASE), "minion_inc_dmg", 1.0),
    (
        re.compile(r"^Minions have (\d+(?:\.\d+)?)% increased Cooldown Recovery Rate$", re.IGNORECASE),
        "minion_cdr_pct",
        1.0,
    ),
    (re.compile(r"^(\d+(?:\.\d+)?)% increased damage taken$", re.IGNORECASE), "inc_dmg_taken_pct", 1.0),
    (re.compile(r"^(\d+(?:\.\d+)?)% increased Attack Critical Hit Chance$", re.IGNORECASE), "inc_crit", 1.0),
    (
        re.compile(r"^(\d+(?:\.\d+)?)% increased Spirit Reservation Efficiency of Skills$", re.IGNORECASE),
        "spirit_res_eff",
        1.0,
    ),
    (re.compile(r"^(\d+(?:\.\d+)?)% increased Parried Debuff Duration$", re.IGNORECASE), "parried_debuff_dur_pct", 1.0),
    (
        re.compile(r"^(\d+(?:\.\d+)?)% chance when you gain a Charge to gain an additional Charge$", re.IGNORECASE),
        "extra_charge_chance_pct",
        1.0,
    ),
    (re.compile(r"^Empowered Attacks deal (\d+(?:\.\d+)?)% increased damage$", re.IGNORECASE), "inc_empowered", 1.0),
    (
        re.compile(r"^Remnants you create have (\d+(?:\.\d+)?)% increased effect$", re.IGNORECASE),
        "remnant_effect_pct",
        1.0,
    ),
    (re.compile(r"^Inherent loss of Rage is (\d+(?:\.\d+)?)% slower$", re.IGNORECASE), "rage_loss_slower_pct", 1.0),
    (
        re.compile(r"^(\d+(?:\.\d+)?)% reduced Duration of Damaging Ailments$", re.IGNORECASE),
        "reduced_damaging_ailment_dur_pct",
        1.0,
    ),
    (
        re.compile(r"^Charms applied to you have (\d+(?:\.\d+)?)% increased Effect$", re.IGNORECASE),
        "charm_effect_pct",
        1.0,
    ),
    (re.compile(r"^\+(\d+(?:\.\d+)?)% to Thorns Critical Hit Chance$", re.IGNORECASE), "thorns_crit_chance_pct", 1.0),
    (
        re.compile(r"^Non-Instant skills with Cooldowns have \+(\d+) Cooldown use$", re.IGNORECASE),
        "extra_cooldown_uses",
        1.0,
    ),
    (re.compile(r"^Warcries Empower an additional Attack$", re.IGNORECASE), "warcry_extra_empowered_attack", 1.0),
    (re.compile(r"^(\d+(?:\.\d+)?)% increased Glory generation$", re.IGNORECASE), "glory_gen_pct", 1.0),
    (
        re.compile(r"^Remnants can be collected from (\d+(?:\.\d+)?)% further away$", re.IGNORECASE),
        "remnant_pickup_range_inc",
        1.0,
    ),
    (re.compile(r"^(\d+(?:\.\d+)?)% of Thorns Damage Leeched as Life$", re.IGNORECASE), "thorns_life_leech_pct", 1.0),
    (re.compile(r"^(\d+(?:\.\d+)?)% increased Aura Magnitudes$", re.IGNORECASE), "aura_mag_inc", 1.0),
    (re.compile(r"^\+(\d+) Charm Slots?$", re.IGNORECASE), "extra_charm_slots", 1.0),
    (
        re.compile(r"^(\d+(?:\.\d+)?)% increased Damage with Hits against Rare and Unique Enemies$", re.IGNORECASE),
        "inc_attack_dmg_vs_rare_unique",
        1.0,
    ),
    (
        re.compile(r"^(\d+(?:\.\d+)?)% of Physical Damage prevented Recouped as Life$", re.IGNORECASE),
        "phys_prevented_recoup_life_pct",
        1.0,
    ),
    (re.compile(r"^\+(\d+(?:\.\d+)?)% to all maximum Resistances$", re.IGNORECASE), "all_max_res_pct", 1.0),
    (re.compile(r"^(\d+(?:\.\d+)?)% increased Attack Damage$", re.IGNORECASE), "inc_attack", 1.0),
    (re.compile(r"^(\d+(?:\.\d+)?)% increased Melee Damage$", re.IGNORECASE), "inc_melee", 1.0),
    (re.compile(r"^Minions lose (\d+(?:\.\d+)?)% Life$", re.IGNORECASE), "minion_lose_life_pct", 1.0),
    (
        re.compile(
            r"^Projectiles have (\d+(?:\.\d+)?)% chance for an additional Projectile when Forking$", re.IGNORECASE
        ),
        "fork_extra_proj_chance_pct",
        1.0,
    ),
    (re.compile(r"^(\d+(?:\.\d+)?)% reduced Light Radius$", re.IGNORECASE), "light_radius_inc", -1.0),
    (
        re.compile(r"^Your Heavy Stun buildup empties (\d+(?:\.\d+)?)% faster$", re.IGNORECASE),
        "heavy_stun_decay_faster_pct",
        1.0,
    ),
    (
        re.compile(r"^(\d+(?:\.\d+)?)% chance for Thorns to Retaliate against Non-Melee Hits$", re.IGNORECASE),
        "thorns_retaliate_non_melee_pct",
        1.0,
    ),
)


@dataclass(frozen=True)
class TimelessNotableDef:
    id: str
    dn: str
    sd: tuple[str, ...]
    weight: int
    hash_val: int = 0  # Non-zero only for Undying Hate desecrated override notables.


@dataclass(frozen=True)
class TimelessStatDelta:
    stats: dict[str, float]
    per_tribute_denom: int = 0
    min_tribute: int = 0
    unparsed: tuple[str, ...] = ()


@dataclass(frozen=True)
class TimelessSeedResult:
    jewel_kind: str  # "heroic_tragedy" | "undying_hate"
    socket_nid: str
    seed: int
    break_value: int
    replaced_notables: dict[str, TimelessNotableDef]  # nid -> conquered notable def
    override_placements: dict[str, TimelessNotableDef]  # nid -> desecrated override def
    total_tribute: int
    stat_totals: dict[str, float]


@functools.lru_cache(maxsize=1)
def load_timeless_data() -> dict[str, Any]:
    return json.loads(_TIMELESS_DATA_PATH.read_text(encoding="utf-8"))


@functools.lru_cache(maxsize=4)
def _get_pool_defs(kind: str) -> tuple[TimelessNotableDef, ...]:
    data = load_timeless_data()
    section = data[kind]
    return tuple(
        TimelessNotableDef(
            id=str(e["id"]),
            dn=str(e["dn"]),
            sd=tuple(str(s) for s in e["sd"]),
            weight=int(e["weight"]),
        )
        for e in section["pool"]
    )


@functools.lru_cache(maxsize=1)
def get_override_defs() -> tuple[TimelessNotableDef, ...]:
    data = load_timeless_data()
    return tuple(
        TimelessNotableDef(
            id=str(e["id"]),
            dn=str(e["dn"]),
            sd=tuple(str(s) for s in e["sd"]),
            weight=0,
            hash_val=int(e["hash"]),
        )
        for e in data["undying_hate"]["overrides"]
    )


@functools.lru_cache(maxsize=1)
def get_override_by_name() -> dict[str, TimelessNotableDef]:
    return {o.dn: o for o in get_override_defs()}


def compute_break_value(seed: int, version: int, slot_idx: int) -> int:
    blood_res = _blood_bridge.timeless_eval_seed_blood(int(seed) & _M32, int(version), int(slot_idx), [], [])
    if blood_res is None:
        raise RuntimeError("Native Blood engine unavailable for timeless_engine.compute_break_value")
    return int(blood_res[0])


def eval_conquered_notables(
    kind: str,
    socket_nid: str | int,
    seed: int,
    node_ids: Sequence[str | int] | None = None,
) -> tuple[int, dict[str, TimelessNotableDef]]:
    """Return ``(break_value, {nid_str: TimelessNotableDef})`` for one socket and seed."""
    data = load_timeless_data()
    sid_s = str(socket_nid)
    slot_map = data["jewel_slots"]
    if sid_s not in slot_map:
        return 0, {}
    slot_idx = int(slot_map[sid_s])
    pool = _get_pool_defs(kind)
    ver = int(data[kind]["version"])
    if node_ids is None:
        raw_nids = [int(n) for n in data[kind]["sockets"].get(sid_s, ())]
    else:
        valid_set = {int(n) for n in data[kind]["sockets"].get(sid_s, ())}
        raw_nids = [int(n) for n in node_ids if int(n) in valid_set]
    if not raw_nids:
        return compute_break_value(seed, ver, slot_idx), {}

    weights = [p.weight for p in pool]
    blood_res = _blood_bridge.timeless_eval_seed_blood(
        int(seed) & _M32,
        ver,
        slot_idx,
        raw_nids,
        weights,
    )
    if blood_res is None:
        raise RuntimeError("Native Blood engine unavailable for timeless_engine.eval_conquered_notables")
    brk_val, picks = blood_res
    return int(brk_val), {str(raw_nids[i]): pool[int(picks[i])] for i in range(len(raw_nids))}


def place_undying_hate_overrides(
    socket_nid: str | int,
    break_value: int,
    override_names: Sequence[str],
) -> dict[str, TimelessNotableDef]:
    """Return ``{replaced_nid_str: override_def}`` for 1 or 2 desecrated Undying Hate override lines."""
    if not override_names:
        return {}
    data = load_timeless_data()
    sid_s = str(socket_nid)
    ov_sock = data["undying_hate"]["override_sockets"].get(sid_s)
    if not ov_sock:
        return {}
    cands: list[int] = [int(x) for x in ov_sock["candidates"]]
    if not cands:
        return {}
    hbase = int(ov_sock["acc_base"])
    key3 = cands[-1] if (cands[0] & 1) else int(sid_s)
    ov_map = get_override_by_name()
    defs = [ov_map[nm] for nm in override_names if nm in ov_map][:2]
    if not defs:
        return {}
    h1 = defs[0].hash_val
    has2 = len(defs) > 1
    h2 = defs[1].hash_val if has2 else 0

    blood_res = _blood_bridge.timeless_place_overrides_blood(
        int(break_value),
        hbase & _M32,
        key3 & _M32,
        len(cands),
        h1 & _M32,
        has2,
        h2 & _M32,
    )
    if blood_res is None:
        raise RuntimeError("Native Blood engine unavailable for timeless_engine.place_undying_hate_overrides")
    first_idx, second_idx = int(blood_res[0]), int(blood_res[1])

    res: dict[str, TimelessNotableDef] = {}
    if 0 <= first_idx < len(cands):
        res[str(cands[first_idx])] = defs[0]
    if has2 and 0 <= second_idx < len(cands):
        res[str(cands[second_idx])] = defs[1]
    return res


# ---------------------------------------------------------------------------
# Stat-line parsing (reuses item_model.parse_mod_line + Tribute hooks)
# ---------------------------------------------------------------------------


@functools.lru_cache(maxsize=512)
def parse_timeless_stat_line(line: str) -> TimelessStatDelta:
    """Parse one Kalguur/Abyssal/Override notable stat line into canonical stat deltas."""
    from sebbuild_poe2.core import item_model as im

    raw = str(line or "").strip()
    if not raw:
        return TimelessStatDelta(stats={})

    per_denom = 0
    min_trib = 0
    body = raw
    m_per = _TRIBUTE_PER_RE.search(body)
    if m_per:
        per_denom = int(m_per.group(1))
        body = body[: m_per.start()].strip()
    m_min = _TRIBUTE_MIN_RE.search(body)
    if m_min:
        min_trib = int(m_min.group(1))
        body = body[: m_min.start()].strip()

    # Handle case-insensitive "damage" wording from Abyssal notables before item_model lookup.
    parsed: dict[str, float] = {}
    matched_extra = False
    for pat, skey, mult in _EXTRA_PATTERNS:
        m = pat.match(body)
        if m:
            val = float(m.group(1)) * mult if m.lastindex else mult
            parsed[skey] = parsed.get(skey, 0.0) + val
            matched_extra = True
            break
    if not matched_extra:
        loc: dict[str, float] = {}
        glob: dict[str, float] = {}
        ok = False
        for cand_line in (body, re.sub(r"\bdamage\b", "Damage", body)):
            loc.clear()
            glob.clear()
            try:
                im.parse_mod_line(cand_line, False, False, loc, glob)
                ok = bool(loc or glob)
                if ok:
                    break
            except ValueError:
                continue
        if ok:
            for k, v in loc.items():
                parsed[k] = parsed.get(k, 0.0) + float(v)
            for k, v in glob.items():
                parsed[k] = parsed.get(k, 0.0) + float(v)
        else:
            return TimelessStatDelta(stats={}, per_tribute_denom=per_denom, min_tribute=min_trib, unparsed=(raw,))

    return TimelessStatDelta(stats=parsed, per_tribute_denom=per_denom, min_tribute=min_trib)


def score_notable_def(ndef: TimelessNotableDef, stat_weights: Mapping[str, float], *, tribute_est: int = 0) -> float:
    """Linearized Jacobian score for one conquered notable definition."""
    total = 0.0
    for line in ndef.sd:
        td = parse_timeless_stat_line(line)
        if td.min_tribute and tribute_est < td.min_tribute:
            continue
        mult = float(tribute_est // td.per_tribute_denom) if td.per_tribute_denom > 0 else 1.0
        if mult <= 0.0:
            continue
        for sk, sv in td.stats.items():
            w = float(stat_weights.get(sk, 0.0))
            if w != 0.0:
                total += w * float(sv) * mult
    return total


def scan_best_seeds(
    kind: str,
    socket_nid: str | int,
    allocated_notables: Iterable[str | int],
    stat_weights: Mapping[str, float],
    *,
    tribute_est: int = 0,
    top_k: int = 8,
) -> list[tuple[int, float]]:
    """Fast full-range Blood seed scan returning ``[(seed, linearized_score), ...]`` sorted descending."""
    data = load_timeless_data()
    sid_s = str(socket_nid)
    slot_map = data["jewel_slots"]
    if sid_s not in slot_map or top_k <= 0:
        return []
    section = data[kind]
    valid_nids = {int(n) for n in section["sockets"].get(sid_s, ())}
    raw_nids = sorted({int(n) for n in allocated_notables if int(n) in valid_nids})
    if not raw_nids:
        return []

    pool = _get_pool_defs(kind)
    pool_scores = [score_notable_def(p, stat_weights, tribute_est=tribute_est) for p in pool]
    if not any(s > 0.0 for s in pool_scores):
        return []
    weights = [p.weight for p in pool]
    ver = int(section["version"])
    smin = int(section["seed_min"])
    smax = int(section["seed_max"])
    slot_idx = int(slot_map[sid_s])

    blood_hits = _blood_bridge.timeless_scan_top_seeds_blood(
        ver,
        slot_idx,
        smin,
        smax,
        raw_nids,
        weights,
        pool_scores,
        int(top_k),
    )
    if blood_hits is None:
        raise RuntimeError("Native Blood engine unavailable for timeless_engine.scan_best_seeds")
    return [(int(seed), float(score)) for seed, score in blood_hits if float(score) > 0.0]


def evaluate_timeless_seed(
    kind: str,
    socket_nid: str | int,
    seed: int,
    conquered_notables: Iterable[str | int],
    *,
    num_small: int = 0,
    num_attr: int = 0,
    extra_tribute_flat: int = 0,
    override_names: Sequence[str] = (),
) -> TimelessSeedResult:
    """Evaluate exact conquered notables, Tribute scaling, and desecrated overrides for one seed."""
    sid_s = str(socket_nid)
    brk, replaced = eval_conquered_notables(kind, sid_s, seed, list(conquered_notables))
    conq_set = {str(n) for n in conquered_notables}
    override_placements: dict[str, TimelessNotableDef] = {}
    if kind == "undying_hate" and override_names:
        all_placed = place_undying_hate_overrides(sid_s, brk, override_names)
        override_placements = {nid: odef for nid, odef in all_placed.items() if nid in conq_set}

    # Effective notable per allocated conquered node (override supersedes base conquered notable).
    effective: dict[str, TimelessNotableDef] = dict(replaced)
    effective.update(override_placements)

    base_tribute = (5 * int(num_small) + 3 * int(num_attr) + int(extra_tribute_flat)) if kind == "undying_hate" else 0
    inc_tribute_pct = 0.0
    if kind == "undying_hate":
        for ndef in effective.values():
            for line in ndef.sd:
                td = parse_timeless_stat_line(line)
                inc_tribute_pct += td.stats.get("inc_tribute_pct", 0.0)
    total_tribute = math.floor(base_tribute * (1.0 + inc_tribute_pct / 100.0) + 1e-9)

    totals: dict[str, float] = {}
    for ndef in effective.values():
        for line in ndef.sd:
            td = parse_timeless_stat_line(line)
            if td.min_tribute and total_tribute < td.min_tribute:
                continue
            mult = float(total_tribute // td.per_tribute_denom) if td.per_tribute_denom > 0 else 1.0
            if mult <= 0.0:
                continue
            for sk, sv in td.stats.items():
                if sk == "inc_tribute_pct":
                    continue
                totals[sk] = totals.get(sk, 0.0) + float(sv) * mult

    return TimelessSeedResult(
        jewel_kind=kind,
        socket_nid=sid_s,
        seed=int(seed),
        break_value=brk,
        replaced_notables=replaced,
        override_placements=override_placements,
        total_tribute=total_tribute,
        stat_totals=totals,
    )
