"""
Objective PoE2 1.0 build-legality and export validators shared across every SebBuildPOE2 build.

Strictly limited to unambiguous game rules, PoE2DB / PoB2 datamine invariants, and export integrity checks — never
hardcodes creative buildcraft strategy, archetype preferences, or DPS heuristics. Every validator returns `list[str]`
of human-readable violation messages (`[]` == completely legal).

Validators:
  1. `validate_stage_progression`       — passive budgets (0 Expedition Boons), tree connectivity, respec caps
  2. `validate_attribute_requirements`  — per-weapon-set gear (no self-equip loops), active gems, +5/support colour
  3. `validate_spirit_budget`           — persistent host Spirit sum + Lead me through Grace equipment/jewel block
  4. `validate_resistance_floors`       — `resolve_resistance_floors` + CI waiver + CI/Blood Magic keystone check
  5. `validate_gem_and_support_legality`— Ascendancy Lv20/0%Q, Lineage cap, GGPK support families, non-Gemling alt Q
  6. `validate_limited_augments`        — PoE2DB/ModRunes Limited-to-1 (incl. Ancient/Aldur groups) + socket counts
  7. `validate_jewel_loadout_publication`— `jewel_engine` + `roll_policy` + per-set Anoint/Megalomaniac/tree dedup
  8. `validate_campaign_jewel_socket_legality` — Act 1 0-socket cap & Act 2–6 1-desired-mod StandardRareJewel rule
  9. `validate_pob_xml_export`          — PoB2 XML `<Skill>` weapon-set flags, `.pob2.txt` byte-identity, optional VERSION
"""

from __future__ import annotations

import base64
import binascii
import functools
import json
import math
import re
import unicodedata
import xml.etree.ElementTree as ET
import zlib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from importlib import metadata as importlib_metadata
from pathlib import Path
from typing import Literal

from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import mechanics as m
from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.core import scoring as core_scoring
from sebbuild_poe2.core import versions
from sebbuild_poe2.core.support_families import SUPPORT_GEM_FAMILIES
from sebbuild_poe2.core.tree_graph import TreeGraph

# ===========================================================================
# Shared normalization & PoE2DB-backed datamine registries
# ===========================================================================

_ROMAN_TIER_RE = re.compile(r"\s+(?:I|II|III|IV|V)$")
_SLOT_QUALIFIER_RE = re.compile(r"\s*\([^()]+\)\s*$")


_LOWER_SUPPORT_GEM_FAMILIES: dict[str, tuple[str, ...]] = {
    k: tuple(f.lower() for f in v) for k, v in SUPPORT_GEM_FAMILIES.items()
}


@functools.lru_cache(maxsize=4096)
def _norm_key(text: str) -> str:
    """Fold diacritics (e.g. Mjölner/Mjolner, Oisín/Oisin) and lowercase for deterministic datamine lookup."""
    s = str(text)
    if s.isascii():
        sl = s.strip().lower()
        if (
            "  " not in sl
            and "\t" not in sl
            and "\n" not in sl
            and "\r" not in sl
            and "\v" not in sl
            and "\f" not in sl
        ):
            return sl
        return " ".join(sl.split())
    folded = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii")
    return " ".join(folded.strip().lower().split())


@dataclass(frozen=True)
class AugmentLimitEntry:
    """Datamine record for a Limited-to-N augment (individual or shared limit group)."""

    name: str
    limit: int = 1
    limit_group: str | None = None  # e.g. "Ancient Augment" or "Aldur's Legacy"


#: Committed PoE2DB 1.0 files encoding `Limited to: N` augments (`data/poe2db_1.0/`).
_AUGMENT_POE2DB_FILES: tuple[str, ...] = ("Ancient_Augment.txt", "Rune.txt", "Soul_Core.txt", "Idol.txt")
#: Shared limit-group tags emitted right after `Limited to: 1` in PoE2DB (`ModRunes.lua` `limitId`).
_SHARED_AUGMENT_GROUPS: frozenset[str] = frozenset({"Ancient Augment", "Aldur's Legacy"})
#: Extra GGPK-extracted Limited-to-1 augments in PoB2 `Data/ModRunes.lua` absent from the 4 text dumps above.
_MODRUNES_EXTRA_LIMITED: tuple[AugmentLimitEntry, ...] = (
    AugmentLimitEntry("Raven-Touched Shard", limit=1),  # `Data/ModRunes.lua:11268-11273`
)
#: Extra GGPK-extracted active Lineage supports in PoB2 `Data/Gems.lua` absent from `Lineage_Supports.txt`
#: (plus gems whose PoE2DB card omits the `Support , Lineage` header line).
_GEMS_EXTRA_LINEAGE: tuple[str, ...] = (
    "Bhatair's Vengeance",
    "Daresso's Passion",
    "Lundara's Gale",
    "Morrigan's Insight",
    "Zarokh's Revolt",
)
#: DNT/UNUSED Lineage support entries present in older PoE2DB dumps that must be excluded.
_EXCLUDED_DNT_LINEAGE: frozenset[str] = frozenset(
    {
        "atziri's call",
        "dreamer's knell",
        "styrn's anthem",
    }
)
#: Active PoE2 1.0+ Lineage Support Gems explicitly marked unobtainable in 1.0.0 version history
#: ("Can no longer be obtained.").
UNOBTAINABLE_LINEAGE_1_0: frozenset[str] = frozenset(
    {
        "brutus' brain",
        "catha's brilliance",
    }
)
_LINEAGE_JSON_NAME: str = "lineage_supports_1.0.json"


@functools.lru_cache(maxsize=4)
def load_limited_augments(poe2db_dir: Path = _P.POE2DB_DIR) -> dict[str, AugmentLimitEntry]:
    """Load all PoE2 1.0 Limited-to-1 augments from committed `data/poe2db_1.0/` + `Data/ModRunes.lua` extras.

    Keys are diacritic-folded lowercase names (`_norm_key`). Entries belonging to `Ancient Augment` or
    `Aldur's Legacy` carry their shared `limit_group` so equipping two different augments from the same group
    is rejected (`CalcSetup.lua:1795-1815`).
    """
    entries: dict[str, AugmentLimitEntry] = {}
    for fname in _AUGMENT_POE2DB_FILES:
        fp = poe2db_dir / fname
        if not fp.is_file():
            continue
        lines = [line.strip() for line in fp.read_text(encoding="utf-8", errors="ignore").splitlines()]
        for i, line in enumerate(lines):
            if line != "Limited to:" or i + 1 >= len(lines) or not lines[i + 1].isdigit():
                continue
            limit_val = int(lines[i + 1])
            if i >= 3 and lines[i - 2] == "Stack Size:":
                name = lines[i - 3]
            elif i >= 1:
                name = lines[i - 1]
            else:
                continue
            if not name or name.startswith("["):
                continue
            group = lines[i + 2] if (i + 2 < len(lines) and lines[i + 2] in _SHARED_AUGMENT_GROUPS) else None
            key = _norm_key(name)
            prev = entries.get(key)
            # Prefer an entry that records a shared group if the same augment appears in multiple dumps.
            if prev is None or (prev.limit_group is None and group is not None):
                entries[key] = AugmentLimitEntry(name=name, limit=limit_val, limit_group=group)
    for extra in _MODRUNES_EXTRA_LIMITED:
        entries.setdefault(_norm_key(extra.name), extra)
    return entries


@functools.lru_cache(maxsize=4)
def load_lineage_supports(poe2db_dir: Path = _P.POE2DB_DIR) -> frozenset[str]:
    """Load diacritic-folded lowercase active PoE2 1.0+ Lineage Support names.

    Reads ``data/poe2db_1.0/lineage_supports_1.0.json`` when present, merged with
    ``Lineage_Supports.txt`` and GGPK extras, and excludes DNT/UNUSED entries
    (``atziri's call``, ``dreamer's knell``, ``styrn's anthem``).
    """
    names: set[str] = {_norm_key(n) for n in _GEMS_EXTRA_LINEAGE}
    json_fp = poe2db_dir / _LINEAGE_JSON_NAME
    if json_fp.is_file():
        payload = json.loads(json_fp.read_text(encoding="utf-8"))
        if isinstance(payload, Mapping):
            raw_entries = payload.get("lineage_supports")
            if isinstance(raw_entries, Mapping):
                entries = list(raw_entries.values())
            elif isinstance(raw_entries, list):
                entries = raw_entries
            else:
                entries = payload.get("entries", payload.get("supports", []))
        elif isinstance(payload, list):
            entries = payload
        else:
            entries = []
        for entry in entries:
            if not isinstance(entry, Mapping):
                continue
            raw_name = entry.get("name_en") or entry.get("name")
            if raw_name:
                names.add(_norm_key(str(raw_name)))
    fp = poe2db_dir / "Lineage_Supports.txt"
    if fp.is_file():
        lines = [line.strip() for line in fp.read_text(encoding="utf-8", errors="ignore").splitlines()]
        for i, line in enumerate(lines):
            if line.startswith("Support , Lineage") and i > 0:
                nm = lines[i - 1]
                if nm and not nm.startswith("["):
                    names.add(_norm_key(nm))
    names.difference_update(_EXCLUDED_DNT_LINEAGE)
    return frozenset(names)


_DEFAULT_LINEAGE_SUPPORTS: frozenset[str] | None = None


def is_obtainable_lineage_support(name: str, poe2db_dir: Path = _P.POE2DB_DIR) -> bool:
    """Return True iff ``name`` is an active, obtainable PoE2 1.0+ Lineage Support Gem.

    Returns False for removed/unobtainable gems (``Brutus' Brain``, ``Catha's Brilliance``)
    and DNT/UNUSED entries.
    """
    nk = _norm_key(name)
    if nk in UNOBTAINABLE_LINEAGE_1_0 or nk in _EXCLUDED_DNT_LINEAGE:
        return False
    if poe2db_dir == _P.POE2DB_DIR:
        global _DEFAULT_LINEAGE_SUPPORTS
        if _DEFAULT_LINEAGE_SUPPORTS is None:
            _DEFAULT_LINEAGE_SUPPORTS = load_lineage_supports(_P.POE2DB_DIR)
        return nk in _DEFAULT_LINEAGE_SUPPORTS
    return nk in load_lineage_supports(poe2db_dir)


# ===========================================================================
# 1. Stage progression (passive budget, connectivity, respec caps)
# ===========================================================================


@dataclass(frozen=True)
class StageTreeSnapshot:
    """Single stage passive-tree snapshot for progression validation."""

    stage: str
    allocated_nodes: frozenset[str]
    travel_attrs: Mapping[str, str] | None = None
    disconnected_nodes: frozenset[str] = frozenset()
    max_passives_override: int | None = None
    bonus_asc_passives: int | None = None
    asc_nodes: frozenset[str] | None = None
    ws1_nodes: frozenset[str] | None = None
    ws2_nodes: frozenset[str] | None = None
    ws3_nodes: frozenset[str] | None = None


def _canon_transition_key(name: str) -> str:
    key = " ".join(str(name).replace("->", "→").replace("=>", "→").split())
    return key.replace(" →", "→").replace("→ ", "→").replace("→", " → ")


def validate_stage_progression(
    stages: Sequence[StageTreeSnapshot],
    *,
    tree_graph: TreeGraph | None = None,
    bonus_asc_passives: int = 0,
    respec_cap_overrides: Mapping[str, int | None] | None = None,
    allow_disconnected_nodes: bool = True,
) -> list[str]:
    """Validate passive budgets (0 Expedition Boons), tree connectivity, and stage-to-stage respec limits.

    * Endgame tiers (`Early`/`Mid`/`Late`/`Chase`) are capped at `stage_passive_budget(tier, bonus_asc_passives)`;
      `max_passives_override` may tighten a stage cap but can never exceed the PoE2 tier budget.
    * When `tree_graph` is supplied, every allocated node must exist in `tree_graph.eff_nodes` and the non-disconnected
      backbone must be connected to `tree_graph.roots`.
    * Every consecutive transition is checked against `STAGE_RESPEC_LIMITS` via `measure_stage_respec` +
      `assert_stage_respec_legal`, plus any stricter cap in `respec_cap_overrides`.
    """
    errors: list[str] = []
    tier_lookup = {k.lower(): k for k in m.TIER_LEVELS}
    global_transitions = {k.lower(): k for k in m.STAGE_RESPEC_LIMITS}
    override_caps: dict[str, int | None] = {}
    for k, v in (respec_cap_overrides or {}).items():
        override_caps[_canon_transition_key(k).lower()] = v

    roots = set(tree_graph.roots) if tree_graph is not None else set()
    regular_by_stage: list[set[str]] = []

    for snap in stages:
        alloc = {str(n) for n in snap.allocated_nodes}
        disc = {str(n) for n in snap.disconnected_nodes}
        regular = alloc - roots
        regular_by_stage.append(regular)

        # 1a. Passive count budget (zero Expedition Boons)
        stage_key = snap.stage.strip().lower()
        asc_bonus = bonus_asc_passives if snap.bonus_asc_passives is None else snap.bonus_asc_passives
        if stage_key in tier_lookup:
            tier_budget = m.stage_passive_budget(tier_lookup[stage_key], asc_bonus)
            if snap.max_passives_override is not None and snap.max_passives_override > tier_budget:
                errors.append(
                    f"{snap.stage}: max_passives_override={snap.max_passives_override} exceeds tier budget "
                    f"{tier_budget} (zero Expedition Boons allowed)"
                )
            cap = tier_budget if snap.max_passives_override is None else min(tier_budget, snap.max_passives_override)
            if len(regular) > cap:
                errors.append(f"{snap.stage}: {len(regular)} allocated passives exceeds budget {cap}")
        elif snap.max_passives_override is not None and len(regular) > snap.max_passives_override:
            errors.append(f"{snap.stage}: {len(regular)} allocated passives exceeds cap {snap.max_passives_override}")

        # 1b. Graph-independent weapon-set membership & overlap checks
        ws1_set = {str(n) for n in (snap.ws1_nodes or ())}
        ws2_set = {str(n) for n in (snap.ws2_nodes or ())}
        ws3_set = {str(n) for n in (snap.ws3_nodes or ())}
        ws_union = ws1_set | ws2_set | ws3_set
        if ws_union:
            ws_not_alloc = sorted(ws_union - alloc)
            if ws_not_alloc:
                errors.append(
                    f"{snap.stage}: weapon-set passive node(s) not present in allocated_nodes: {ws_not_alloc}"
                )
            ov_12 = sorted(ws1_set & ws2_set)
            ov_13 = sorted(ws1_set & ws3_set)
            ov_23 = sorted(ws2_set & ws3_set)
            if ov_12 or ov_13 or ov_23:
                errors.append(
                    f"{snap.stage}: overlapping weapon-set passive node(s): "
                    f"ws1∩ws2={ov_12}, ws1∩ws3={ov_13}, ws2∩ws3={ov_23}"
                )

        # 1c. Tree validity, connectivity & regular unlockConstraint prerequisites
        if tree_graph is not None:
            unknown = sorted(n for n in alloc if n not in tree_graph.eff_nodes)
            if unknown:
                errors.append(f"{snap.stage}: invalid/locked passive node(s) not in class tree: {unknown}")
            not_alloc = sorted(disc - alloc)
            if not_alloc:
                errors.append(f"{snap.stage}: disconnected_nodes not present in allocated_nodes: {not_alloc}")
            if not unknown:
                backbone = (alloc - (disc if allow_disconnected_nodes else set())) | roots
                if not tree_graph.is_connected(backbone):
                    errors.append(f"{snap.stage}: passive tree is disconnected from class root(s) {sorted(roots)}")
                banned = core_scoring.find_banned_playfeel_keystones(alloc)
                if banned:
                    names = ", ".join(core_scoring.BANNED_PLAYFEEL_KEYSTONE_NAMES.get(n, n) for n in banned)
                    errors.append(f"{snap.stage}: banned play-feel keystone(s) allocated: {names}")
                unmet = tree_graph.unmet_unlock_constraints(alloc)
                if unmet:
                    details = ", ".join(
                        f"{nid} requires {sorted(reqs, key=lambda x: int(x) if x.isdigit() else 10**9)}"
                        for nid, reqs in unmet.items()
                    )
                    errors.append(f"{snap.stage}: unmet passive unlockConstraint(s): {details}")
                if ws_union:
                    ws_unknown = sorted(n for n in ws_union if n not in tree_graph.eff_nodes)
                    if ws_unknown:
                        errors.append(
                            f"{snap.stage}: invalid/locked weapon-set passive node(s) not in class tree: {ws_unknown}"
                        )
                    ws_disc = disc if allow_disconnected_nodes else set()
                    if not ws_unknown:
                        ws1_eff = (alloc - ws2_set - ws3_set) | ws1_set
                        if not tree_graph.is_connected((ws1_eff - ws_disc) | roots):
                            errors.append(
                                f"{snap.stage} (Set I): passive tree is disconnected from class root(s) {sorted(roots)}"
                            )
                        unmet_ws1 = tree_graph.unmet_unlock_constraints(ws1_eff)
                        if unmet_ws1:
                            details_ws1 = ", ".join(
                                f"{nid} requires {sorted(reqs, key=lambda x: int(x) if x.isdigit() else 10**9)}"
                                for nid, reqs in unmet_ws1.items()
                            )
                            errors.append(f"{snap.stage} (Set I): unmet passive unlockConstraint(s): {details_ws1}")
                        ws2_eff = (alloc - ws1_set - ws3_set) | ws2_set
                        if not tree_graph.is_connected((ws2_eff - ws_disc) | roots):
                            errors.append(
                                f"{snap.stage} (Set II): passive tree is disconnected from class root(s) {sorted(roots)}"
                            )
                        unmet_ws2 = tree_graph.unmet_unlock_constraints(ws2_eff)
                        if unmet_ws2:
                            details_ws2 = ", ".join(
                                f"{nid} requires {sorted(reqs, key=lambda x: int(x) if x.isdigit() else 10**9)}"
                                for nid, reqs in unmet_ws2.items()
                            )
                            errors.append(f"{snap.stage} (Set II): unmet passive unlockConstraint(s): {details_ws2}")
                        if ws3_set:
                            ws3_eff = (alloc - ws1_set - ws2_set) | ws3_set
                            if not tree_graph.is_connected((ws3_eff - ws_disc) | roots):
                                errors.append(
                                    f"{snap.stage} (Set III): passive tree is disconnected from class root(s) {sorted(roots)}"
                                )
                            unmet_ws3 = tree_graph.unmet_unlock_constraints(ws3_eff)
                            if unmet_ws3:
                                details_ws3 = ", ".join(
                                    f"{nid} requires {sorted(reqs, key=lambda x: int(x) if x.isdigit() else 10**9)}"
                                    for nid, reqs in unmet_ws3.items()
                                )
                                errors.append(
                                    f"{snap.stage} (Set III): unmet passive unlockConstraint(s): {details_ws3}"
                                )

    # 2. Consecutive transition respec verification
    for (prev_snap, prev_reg), (cur_snap, cur_reg) in zip(
        zip(stages, regular_by_stage),
        zip(stages[1:], regular_by_stage[1:]),
    ):
        trans = m.stage_transition_name(prev_snap.stage, cur_snap.stage)
        trans_l = _canon_transition_key(trans).lower()
        try:
            report = m.measure_stage_respec(
                prev_reg,
                cur_reg,
                prev_snap.travel_attrs,
                cur_snap.travel_attrs,
                prev_asc_nodes=prev_snap.asc_nodes,
                next_asc_nodes=cur_snap.asc_nodes,
                prev_ws1_nodes=prev_snap.ws1_nodes,
                prev_ws2_nodes=prev_snap.ws2_nodes,
                prev_ws3_nodes=prev_snap.ws3_nodes,
                next_ws1_nodes=cur_snap.ws1_nodes,
                next_ws2_nodes=cur_snap.ws2_nodes,
                next_ws3_nodes=cur_snap.ws3_nodes,
            )
        except ValueError as exc:
            errors.append(f"{trans}: {exc}")
            continue

        if trans_l in global_transitions:
            try:
                m.assert_stage_respec_legal(global_transitions[trans_l], report)
            except m.StageRespecError as exc:
                errors.append(str(exc))
        elif trans_l not in override_caps:
            errors.append(f"{trans}: unknown stage transition (not in STAGE_RESPEC_LIMITS or respec_cap_overrides)")

        if trans_l in override_caps:
            strict_cap = override_caps[trans_l]
            if strict_cap is not None and report.respec_points > strict_cap:
                errors.append(
                    f"{trans}: {report.respec_points} respec points ({report.removed_count} removed + "
                    f"{report.travel_flip_count} travel flips) exceeds build override cap {strict_cap}"
                )

    return errors


# ===========================================================================
# 2. Attribute requirements (per weapon set, zero self-equip loops)
# ===========================================================================

#: PoE2 cumulative support attribute requirement: +5 per socketed support of that colour (`CalcSetup.lua:2729-2731`).
SUPPORT_ATTR_REQ_PER_GEM: int = 5

_SUPPORT_COLOR_TO_ATTR: dict[str, str] = {
    "r": "str",
    "red": "str",
    "str": "str",
    "strength": "str",
    "g": "dex",
    "green": "dex",
    "dex": "dex",
    "dexterity": "dex",
    "b": "int",
    "blue": "int",
    "int": "int",
    "intelligence": "int",
}


@dataclass(frozen=True)
class AttributeTriple:
    """Character `(Str, Dex, Int)` pool."""

    strength: int = 0
    dexterity: int = 0
    intelligence: int = 0

    def __add__(self, other: AttributeTriple) -> AttributeTriple:
        return AttributeTriple(
            self.strength + other.strength,
            self.dexterity + other.dexterity,
            self.intelligence + other.intelligence,
        )

    def __sub__(self, other: AttributeTriple) -> AttributeTriple:
        return AttributeTriple(
            self.strength - other.strength,
            self.dexterity - other.dexterity,
            self.intelligence - other.intelligence,
        )


@dataclass(frozen=True)
class GearAttributeSpec:
    """Equipped item attribute requirements and granted flat attributes."""

    slot: str
    name: str
    req_str: int = 0
    req_dex: int = 0
    req_int: int = 0
    grant_str: int = 0
    grant_dex: int = 0
    grant_int: int = 0
    weapon_sets: frozenset[int] = frozenset({1, 2})

    @property
    def grants(self) -> AttributeTriple:
        return AttributeTriple(self.grant_str, self.grant_dex, self.grant_int)


@dataclass(frozen=True)
class ActiveGemRequirement:
    """Active skill gem attribute requirements at its intrinsic (un-boosted) gem level."""

    name: str
    level: int
    req_str: int = 0
    req_dex: int = 0
    req_int: int = 0
    weapon_sets: frozenset[int] = frozenset({1, 2})


@dataclass(frozen=True)
class SupportGemRequirement:
    """Socketed support gem contributing +5 to its colour's cumulative attribute requirement."""

    name: str
    color: str  # "R"/"G"/"B" or "red"/"green"/"blue" or "str"/"dex"/"int"
    weapon_sets: frozenset[int] = frozenset({1, 2})


def _scale_attrs(
    raw: AttributeTriple, inc_str_pct: float = 0.0, inc_dex_pct: float = 0.0, inc_int_pct: float = 0.0
) -> AttributeTriple:
    return AttributeTriple(
        math.floor(raw.strength * (1.0 + inc_str_pct / 100.0) + 1e-9),
        math.floor(raw.dexterity * (1.0 + inc_dex_pct / 100.0) + 1e-9),
        math.floor(raw.intelligence * (1.0 + inc_int_pct / 100.0) + 1e-9),
    )


def _attr_shortfalls(avail: AttributeTriple, req_str: int, req_dex: int, req_int: int) -> list[str]:
    out: list[str] = []
    if avail.strength < req_str:
        out.append(f"Str {avail.strength} < {req_str}")
    if avail.dexterity < req_dex:
        out.append(f"Dex {avail.dexterity} < {req_dex}")
    if avail.intelligence < req_int:
        out.append(f"Int {avail.intelligence} < {req_int}")
    return out


def _find_unequippable_items(
    base: AttributeTriple,
    items: Sequence[GearAttributeSpec],
    inc_str_pct: float,
    inc_dex_pct: float,
    inc_int_pct: float,
) -> list[GearAttributeSpec]:
    """Return stuck items if no valid equip sequence exists (handles positive and mixed-sign grants)."""
    n = len(items)
    if n == 0:
        return []
    is_non_neg = [it.grant_str >= 0 and it.grant_dex >= 0 and it.grant_int >= 0 for it in items]
    all_mask = (1 << n) - 1

    def attrs_for(mask: int) -> AttributeTriple:
        s, d, i = base.strength, base.dexterity, base.intelligence
        for idx, it in enumerate(items):
            if mask & (1 << idx):
                s += it.grant_str
                d += it.grant_dex
                i += it.grant_int
        return _scale_attrs(AttributeTriple(s, d, i), inc_str_pct, inc_dex_pct, inc_int_pct)

    def absorb_non_neg(mask: int) -> int:
        while True:
            cur_eff = attrs_for(mask)
            nxt = mask
            for idx, it in enumerate(items):
                if (nxt & (1 << idx)) or not is_non_neg[idx]:
                    continue
                if not _attr_shortfalls(cur_eff, it.req_str, it.req_dex, it.req_int):
                    nxt |= 1 << idx
            if nxt == mask:
                return mask
            mask = nxt

    start = absorb_non_neg(0)
    if start == all_mask:
        return []

    visited: set[int] = {start}
    stack: list[int] = [start]
    best_mask = start
    while stack:
        mask = stack.pop()
        if mask.bit_count() > best_mask.bit_count():
            best_mask = mask
        cur_eff = attrs_for(mask)
        for idx, it in enumerate(items):
            if (mask & (1 << idx)) or is_non_neg[idx]:
                continue
            if not _attr_shortfalls(cur_eff, it.req_str, it.req_dex, it.req_int):
                nxt = absorb_non_neg(mask | (1 << idx))
                if nxt == all_mask:
                    return []
                if nxt not in visited:
                    visited.add(nxt)
                    stack.append(nxt)

    return [items[i] for i in range(n) if not (best_mask & (1 << i))]


def validate_attribute_requirements(
    base_attrs: AttributeTriple | Mapping[int, AttributeTriple],
    gear: Sequence[GearAttributeSpec] = (),
    active_gems: Sequence[ActiveGemRequirement] = (),
    support_gems: Sequence[SupportGemRequirement] = (),
    *,
    weapon_sets: Sequence[int] | None = None,
    inc_str_pct: float = 0.0,
    inc_dex_pct: float = 0.0,
    inc_int_pct: float = 0.0,
) -> list[str]:
    """Per-weapon-set verification of gear (zero self-equip loops), intrinsic active gems, and +5/support totals."""
    if isinstance(base_attrs, Mapping):
        base_by_set = dict(base_attrs)
        sets = tuple(weapon_sets) if weapon_sets is not None else tuple(sorted(base_by_set))
    else:
        sets = tuple(weapon_sets) if weapon_sets is not None else (1, 2)
        base_by_set = {ws: base_attrs for ws in sets}

    errors: list[str] = []
    for ws in sets:
        if ws not in base_by_set:
            errors.append(f"Weapon Set {ws}: missing base attribute entry")
            continue
        base = base_by_set[ws]
        active_gear = [g for g in gear if ws in g.weapon_sets]
        total_raw = base
        for item in active_gear:
            total_raw = total_raw + item.grants

        # 1. Per-item requirement check EXCLUDING that item's own granted attributes
        #    and excluding negative grants from *other* items (which may be equipped AFTER
        #    this item in a valid mixed-sign sequence; Step 2 verifies exact reachability).
        direct_failed: set[int] = set()
        for idx, item in enumerate(active_gear):
            other_pos = base
            for o_idx, o_it in enumerate(active_gear):
                if o_idx == idx:
                    continue
                og = o_it.grants
                other_pos = other_pos + AttributeTriple(
                    strength=max(0, og.strength),
                    dexterity=max(0, og.dexterity),
                    intelligence=max(0, og.intelligence),
                )
            avail_without = _scale_attrs(other_pos, inc_str_pct, inc_dex_pct, inc_int_pct)
            short = _attr_shortfalls(avail_without, item.req_str, item.req_dex, item.req_int)
            if short:
                direct_failed.add(idx)
                errors.append(
                    f"Weapon Set {ws}: item {item.slot} ({item.name}) cannot self-equip "
                    f"(excluding own attributes: {', '.join(short)})"
                )

        # 2. Equip-order reachability check (handles positive & mixed-sign grants; catches multi-item loops)
        candidates = [it for idx, it in enumerate(active_gear) if idx not in direct_failed]
        stuck = _find_unequippable_items(base, candidates, inc_str_pct, inc_dex_pct, inc_int_pct)
        if stuck:
            names = ", ".join(f"{it.slot} ({it.name})" for it in stuck)
            errors.append(f"Weapon Set {ws}: circular attribute self-equip loop among items: {names}")

        # 3. Active gem intrinsic-level requirements against full equipped attributes
        full_eff = _scale_attrs(total_raw, inc_str_pct, inc_dex_pct, inc_int_pct)
        for idx, item in enumerate(active_gear):
            if idx in direct_failed:
                continue
            short = _attr_shortfalls(full_eff, item.req_str, item.req_dex, item.req_int)
            if short:
                errors.append(
                    f"Weapon Set {ws}: item {item.slot} ({item.name}) unmet requirement with full gear "
                    f"({', '.join(short)})"
                )
        for gem in active_gems:
            if ws not in gem.weapon_sets:
                continue
            short = _attr_shortfalls(full_eff, gem.req_str, gem.req_dex, gem.req_int)
            if short:
                errors.append(
                    f"Weapon Set {ws}: active gem {gem.name} (Lv{gem.level}) unmet requirement ({', '.join(short)})"
                )

        # 4. Cumulative +5 per support colour (`CalcSetup.lua:2729-2731`)
        counts = {"str": 0, "dex": 0, "int": 0}
        for sup in support_gems:
            if ws not in sup.weapon_sets:
                continue
            attr = _SUPPORT_COLOR_TO_ATTR.get(sup.color.strip().lower())
            if attr is None:
                errors.append(f"Weapon Set {ws}: support gem {sup.name!r} has unknown colour {sup.color!r}")
                continue
            counts[attr] += 1
        sup_req = {k: v * SUPPORT_ATTR_REQ_PER_GEM for k, v in counts.items()}
        short = _attr_shortfalls(full_eff, sup_req["str"], sup_req["dex"], sup_req["int"])
        if short:
            errors.append(
                f"Weapon Set {ws}: cumulative support gem attribute requirement "
                f"({counts['str']}R/{counts['dex']}G/{counts['int']}B x {SUPPORT_ATTR_REQ_PER_GEM}) unmet "
                f"({', '.join(short)})"
            )

    return errors


# ===========================================================================
# 3. Spirit budget & Lead me through Grace (`CalcSetup.lua:1522-1530`)
# ===========================================================================

SpiritSourceKind = Literal["campaign", "ascendancy", "passive_area", "equipment", "jewel_item", "other"]
_BLOCKED_BY_LEAD_ME_THROUGH_GRACE: frozenset[str] = frozenset({"equipment", "jewel_item"})


@dataclass(frozen=True)
class PersistentSpiritHost:
    """One persistent Spirit-reserving skill host evaluated via `mechanics.host_spirit_reservation`."""

    name: str
    base_spirit: float
    extra_spirit: float = 0.0
    res_mult: float = 1.0
    inc_res: float = 0.0
    more_res: float = 1.0
    inc_eff: float = 0.0
    more_eff: float = 1.0
    weapon_sets: frozenset[int] = frozenset({1, 2})


@dataclass(frozen=True)
class SpiritSource:
    """One source of flat maximum Spirit, tagged by origin for `CannotGainSpiritFromEquipment` checks."""

    name: str
    amount: float
    kind: SpiritSourceKind = "other"
    weapon_sets: frozenset[int] = frozenset({1, 2})


def validate_spirit_budget(
    hosts: Sequence[PersistentSpiritHost],
    *,
    spirit_sources: Sequence[SpiritSource] | None = None,
    total_spirit: float | None = None,
    cannot_gain_spirit_from_equipment: bool = False,
    weapon_sets: Sequence[int] = (1, 2),
) -> list[str]:
    """Verify persistent host Spirit reservations <= available Spirit per weapon set.

    When `cannot_gain_spirit_from_equipment=True` (`Lead me through Grace...`, `CalcSetup.lua:1522-1530`), flat
    Spirit from BOTH `equipment` and `jewel_item` sources is rejected and excluded from the available pool, while
    `campaign`, `ascendancy`, and `passive_area` Spirit (e.g. Against the Darkness radius notables) remain legal.
    """
    if spirit_sources is None and total_spirit is None:
        raise ValueError("Provide either spirit_sources or total_spirit")
    if spirit_sources is not None and total_spirit is not None:
        raise ValueError("Provide either spirit_sources or total_spirit, not both")

    errors: list[str] = []
    if cannot_gain_spirit_from_equipment and total_spirit is not None:
        errors.append(
            "CannotGainSpiritFromEquipment (Lead me through Grace) requires explicit spirit_sources "
            "instead of unattributed total_spirit"
        )
    legal_sources: list[SpiritSource] = []
    for src in spirit_sources or ():
        if cannot_gain_spirit_from_equipment and src.kind in _BLOCKED_BY_LEAD_ME_THROUGH_GRACE and src.amount > 0:
            errors.append(
                f"CannotGainSpiritFromEquipment (Lead me through Grace) rejects flat Spirit from "
                f"{src.kind} {src.name!r} (+{src.amount:g})"
            )
            continue
        legal_sources.append(src)

    for ws in weapon_sets:
        reserved = 0
        for host in hosts:
            if ws not in host.weapon_sets:
                continue
            try:
                reserved += m.host_spirit_reservation(
                    host.base_spirit,
                    extra=host.extra_spirit,
                    res_mult=host.res_mult,
                    inc_res=host.inc_res,
                    more_res=host.more_res,
                    inc_eff=host.inc_eff,
                    more_eff=host.more_eff,
                )
            except ValueError as exc:
                errors.append(f"Weapon Set {ws}: invalid Spirit reservation on {host.name!r}: {exc}")

        if spirit_sources is not None:
            avail = sum(s.amount for s in legal_sources if ws in s.weapon_sets)
        else:
            avail = float(total_spirit or 0.0)

        if reserved > avail + 1e-9:
            errors.append(
                f"Weapon Set {ws}: reserved Spirit {reserved} exceeds available Spirit {avail:g} "
                f"(shortfall {reserved - avail:g})"
            )

    return errors


# ===========================================================================
# 4. Resistance floors (with CI waiver & CI/Blood Magic keystone legality)
# ===========================================================================

DEFAULT_RESISTANCE_FLOORS: dict[str, float] = {"fire": 0.75, "cold": 0.75, "lightning": 0.75, "chaos": 0.0}


def validate_resistance_floors(
    resistances: Mapping[str, float],
    base_floors: Mapping[str, float] | None = None,
    *,
    chaos_inoculation: bool = False,
    immune_types: Iterable[str] = (),
    hit_conversions: Mapping[str, Mapping[str, float]] | None = None,
    dot_conversions: Mapping[str, Mapping[str, float]] | None = None,
    blood_price: bool = False,
) -> list[str]:
    """Validate character resistances against `resolve_resistance_floors` with CI waiver.

    Build-specific target floors (e.g. an 86% Chaos Resistance gate on Blood Price builds) belong in `base_floors`.
    When `blood_price=True` (`Blood_Price.txt:401-413` grants Blood Magic) and `chaos_inoculation=True`, the objective
    `Chaos Inoculation + Blood Magic` keystone incompatibility is enforced.
    """
    errors: list[str] = []
    if blood_price and chaos_inoculation:
        errors.extend(m.validate_keystone_combination({"Chaos Inoculation", "Blood Magic"}))

    floors = dict(DEFAULT_RESISTANCE_FLOORS if base_floors is None else base_floors)
    resolved = m.resolve_resistance_floors(
        floors,
        chaos_immune=chaos_inoculation,
        immune_types=immune_types,
        hit_conversions=hit_conversions,
        dot_conversions=dot_conversions,
    )

    res_l = {k.lower(): float(v) for k, v in resistances.items()}
    for dtype, floor in resolved.items():
        if floor is None:
            continue
        actual = res_l.get(dtype.lower())
        if actual is None:
            errors.append(f"Missing {dtype} resistance value (required floor {floor:.1%})")
        elif actual + 1e-9 < floor:
            errors.append(f"{dtype} resistance {actual:.1%} below required floor {floor:.1%}")

    return errors


# ===========================================================================
# 5. Gem & support legality
# ===========================================================================

ASCENDANCY_SKILL_MAX_LEVEL: int = 20
ASCENDANCY_SKILL_MAX_QUALITY: int = 0
MAX_SUPPORT_SOCKETS_PER_HOST: int = 5  # `CalcSetup.lua:2716`


@dataclass(frozen=True)
class SupportGemSpec:
    """One support gem socketed into a skill host."""

    name: str
    category: str | None = None  # optional explicit category/family override
    is_lineage: bool | None = None  # None = look up from PoE2DB `Lineage_Supports.txt`


@dataclass(frozen=True)
class SkillHostSpec:
    """One skill host with its active gem metadata and socketed support gems."""

    name: str
    level: int = 20
    quality: int = 0
    supports: tuple[SupportGemSpec | str, ...] = ()
    is_ascendancy_granted: bool = False
    source: str = ""
    enabled: bool = True
    uses_gemling_alt_quality: bool = False
    claimed_quality_stats: frozenset[str] = frozenset()


def support_category_key(name: str, category: str | None = None) -> str:
    """Fallback support family key (explicit category, or name stripped of Roman tier suffix I..V)."""
    if category is not None and category.strip():
        return _norm_key(category)
    stripped = _ROMAN_TIER_RE.sub("", name.strip())
    return _norm_key(stripped)


def support_families(name: str, category: str | None = None) -> tuple[str, ...]:
    """Return all GGPK support family keys for `name` (explicit `category` overrides; falls back to Roman stripping)."""
    if category is not None and category.strip():
        return (_norm_key(category),)
    ggpk = _LOWER_SUPPORT_GEM_FAMILIES.get(_norm_key(name))
    if ggpk is not None:
        return ggpk
    return (support_category_key(name),)


def validate_gem_and_support_legality(
    hosts: Sequence[SkillHostSpec],
    *,
    is_gemling: bool = False,
    lineage_supports: Iterable[str] | None = None,
    max_supports_per_host: int = MAX_SUPPORT_SOCKETS_PER_HOST,
    max_lineage_count: int = 1,
) -> list[str]:
    """Validate PoE2 1.0 gem and support legality across a character's skill bar.

    * Ascendancy-granted skills are capped at `Lv20 / 0%Q`.
    * Lineage supports are capped at `max_lineage_count` copies per character (`CalcSetup.lua:1027` base `1`,
      supporting `MaxLineageCount` mods; ordinary supports are allowed on multiple hosts).
    * No overlapping GGPK `gemFamily` on the same skill host (e.g. `Brutality II` + `Pure Brutality`, `Lifetap` +
      `Atalui's Bloodletting`, multi-family `Expanse`); falls back to Roman-numeral stripping for custom supports.
    * At most `max_supports_per_host` (5) supports per host.
    * Non-Gemling characters cannot use Gemling `altQualityStats`.
    """
    if max_lineage_count < 1:
        raise ValueError(f"max_lineage_count must be >= 1 (got {max_lineage_count})")
    lineage_set = (
        {_norm_key(x) for x in lineage_supports} if lineage_supports is not None else set(load_lineage_supports())
    )
    errors: list[str] = []
    lineage_holders: dict[str, list[str]] = {}

    for host in hosts:
        if not host.enabled:
            continue

        # 1. Ascendancy-granted skill cap (Lv20 / 0%Q)
        if host.is_ascendancy_granted:
            if host.level > ASCENDANCY_SKILL_MAX_LEVEL:
                errors.append(
                    f"Ascendancy-granted skill {host.name!r} level {host.level} exceeds Lv{ASCENDANCY_SKILL_MAX_LEVEL}"
                )
            if host.quality != ASCENDANCY_SKILL_MAX_QUALITY:
                errors.append(
                    f"Ascendancy-granted skill {host.name!r} quality {host.quality}% must be "
                    f"{ASCENDANCY_SKILL_MAX_QUALITY}%"
                )

        # 2. Non-Gemling altQualityStats rejection
        if not is_gemling:
            if host.uses_gemling_alt_quality:
                errors.append(f"Skill {host.name!r} claims Gemling altQualityStats on a non-Gemling character")
            spec = m.SKILL_QUALITY_SPECS.get(host.name)
            if spec is not None and host.claimed_quality_stats:
                ord_stats = {s for s, _ in spec.quality_stats}
                alt_only = {s for s, _ in spec.alt_quality_stats} - ord_stats
                leaked = sorted(alt_only & set(host.claimed_quality_stats))
                if leaked:
                    errors.append(
                        f"Skill {host.name!r} uses Gemling-only altQualityStats on a non-Gemling character: {leaked}"
                    )

        # 3. Socket count limit per host
        if len(host.supports) > max_supports_per_host:
            errors.append(
                f"Skill {host.name!r} has {len(host.supports)} supports, exceeding max {max_supports_per_host}"
            )

        # 4. Per-host GGPK support family conflict check & character-wide Lineage cap
        host_families: dict[str, str] = {}
        for raw_sup in host.supports:
            sup = SupportGemSpec(raw_sup) if isinstance(raw_sup, str) else raw_sup
            for fam in support_families(sup.name, sup.category):
                if fam in host_families:
                    errors.append(
                        f"Skill {host.name!r} sockets conflicting support family {fam!r}: "
                        f"{host_families[fam]!r} and {sup.name!r}"
                    )
                else:
                    host_families[fam] = sup.name

            sup_key = _norm_key(sup.name)
            if sup_key in UNOBTAINABLE_LINEAGE_1_0 or sup_key in _EXCLUDED_DNT_LINEAGE:
                errors.append(f"Skill {host.name!r}: support {sup.name!r} is unobtainable in PoE2 1.0+")
            is_lin = sup.is_lineage if sup.is_lineage is not None else (sup_key in lineage_set)
            if is_lin:
                holders = lineage_holders.setdefault(sup_key, [])
                holders.append(host.name)
                if len(holders) > max_lineage_count:
                    errors.append(
                        f"Lineage support {sup.name!r} exceeds max {max_lineage_count} per character "
                        f"(locations: {', '.join(holders)})"
                    )

    return errors


# ===========================================================================
# 6. Limited-to-1 augments & socket-count legality (`data/poe2db_1.0/`, `Data/ModRunes.lua`)
# ===========================================================================

#: PoE2 1.0 hard base `socketLimit` per item class (`PathOfBuilding-PoE2` `Data/Bases/*.lua`, singular canonical keys).
BASE_AUGMENT_SOCKET_LIMITS: dict[str, int] = {
    # Two-handed weapons & Body Armour: socketLimit = 4
    "two hand sword": 4,
    "two hand axe": 4,
    "two hand mace": 4,
    "bow": 4,
    "crossbow": 4,
    "staff": 4,
    "quarterstaff": 4,
    "warstaff": 4,
    "talisman": 4,
    "trap": 4,
    "fishing rod": 4,
    "body armour": 4,
    # One-handed weapons, shields, foci & small armour pieces: socketLimit = 3
    "one hand sword": 3,
    "one hand axe": 3,
    "one hand mace": 3,
    "claw": 3,
    "dagger": 3,
    "flail": 3,
    "sceptre": 3,
    "spear": 3,
    "wand": 3,
    "helmet": 3,
    "gloves": 3,
    "glove": 3,
    "boots": 3,
    "boot": 3,
    "shield": 3,
    "crest shield": 3,
    "targe": 3,
    "tower shield": 3,
    "buckler": 3,
    "focus": 3,
    # Jewellery / Quivers / Charms / Flasks / Jewels / Limb / Coin: socketLimit = 0 by default
    "amulet": 0,
    "ring": 0,
    "belt": 0,
    "quiver": 0,
    "charm": 0,
    "flask": 0,
    "mana flask": 0,
    "life flask": 0,
    "jewel": 0,
    "prospero's coin": 0,
    "transcendent limb": 0,
}

_IRREGULAR_ITEM_CLASS_SINGULAR: dict[str, str] = {
    "staves": "staff",
    "quarterstaves": "quarterstaff",
    "warstaves": "warstaff",
    "foci": "focus",
}


_GRID_CAP_6_CLASSES: frozenset[str] = frozenset(
    {
        "body armour",
        "two hand sword",
        "two hand axe",
        "two hand mace",
        "bow",
        "crossbow",
        "staff",
        "quarterstaff",
        "warstaff",
        "talisman",
        "trap",
    }
)
_GRID_CAP_4_CLASSES: frozenset[str] = frozenset(
    {
        "helmet",
        "gloves",
        "glove",
        "boots",
        "boot",
        "shield",
        "crest shield",
        "targe",
        "tower shield",
        "buckler",
        "focus",
    }
)
_GRID_CAP_3_CLASSES: frozenset[str] = frozenset(
    {
        "one hand sword",
        "one hand axe",
        "one hand mace",
        "claw",
        "dagger",
        "flail",
        "sceptre",
        "spear",
        "wand",
    }
)


def _normalize_item_class(item_class: str) -> str:
    key = _norm_key(item_class)
    key = _IRREGULAR_ITEM_CLASS_SINGULAR.get(key, key)
    if key.endswith("s") and key[:-1] in BASE_AUGMENT_SOCKET_LIMITS:
        return key[:-1]
    return key


def _lookup_base_socket_limit(item_class: str, slot: str) -> int | None:
    """Resolve PoE2 1.0 hard GGPK `socketLimit` for singular/plural `item_class` or fallback `slot`.

    Source: Priority-1 GGPK `PathOfBuilding-PoE2` `dev/src/Data/Bases/*.lua` (`socketLimit`: 4 on
    Body Armours & Two-Handed Weapons; 3 on One-Handed Weapons, Shields, Foci, Helmets, Gloves,
    Boots; 0 on Jewellery, Quivers, Charms, Flasks, Jewels). This hard limit ALREADY encompasses
    ordinary Artificer sockets + Exceptional base (+1) + Vaal Orb corruption (+1); never add `+1`
    on top of this ceiling.
    """
    if item_class:
        key = _normalize_item_class(item_class)
        if key in BASE_AUGMENT_SOCKET_LIMITS:
            return BASE_AUGMENT_SOCKET_LIMITS[key]
    return _SLOT_FALLBACK_SOCKET_LIMITS.get(slot.strip().lower())


BEJEWELLED_BASE_NAMES: frozenset[str] = frozenset(
    {
        "twilight longsword",
        "montante",
        "ornate longsword",
        "primordial blade",
    }
)


def is_bejewelled_base(base_name: str = "", implicits: Iterable[str] = ()) -> bool:
    """Return True if ``base_name`` or ``implicits`` denotes a PoE2 1.0+ Bejewelled item (0 Augment Sockets)."""
    if base_name and _norm_key(base_name) in BEJEWELLED_BASE_NAMES:
        return True
    return any(str(ln).strip().lower() == "bejewelled" for ln in implicits)


def get_augment_socket_caps(
    item_class: str,
    slot: str = "",
    *,
    explicit_socket_override: int | None = None,
    base_name: str = "",
    is_bejewelled: bool = False,
) -> tuple[int, int, int] | None:
    """Return `(ordinary_artificer_cap, corrupted_normal_base_cap, hard_socket_limit)` for PoE2 1.0.

    Reconciles Priority-1 GGPK `Data/Bases/*.lua` `socketLimit` (4 for Body Armours & 2H weapons;
    3 for 1H weapons, Shields, Foci, Helmets, Gloves, Boots; 0 for Jewellery/Quivers/Jewels) with
    PoE2 1.0 Artificer's Orb / Vaal Orb socket rules (`data/poe2db_1.0/Vaal_Orb.txt`,
    `poe2db.tw/us/Artificers_Orb`, `poe2wiki.net/wiki/Augment_socket`):
      * Bejewelled bases (e.g. `Ornate Longsword`, `Twilight Longsword`, `Montante`, `Primordial Blade`)
        hold Jewel Sockets and cannot gain Augment Sockets (`data/poe2db_1.0/Bejewelled.txt:38`) -> `(0, 0, 0)`.
      * Ordinary Artificer cap: 2 on Body Armours & 2H weapons, 1 on 1H weapons / small armour /
        shields / foci, 0 on jewellery / quivers / jewels.
      * Normal (non-Exceptional) base + Vaal Orb corruption (+1): 3 on Body Armours & 2H weapons,
        2 on 1H / small armour / shields / foci.
      * Hard GGPK `socketLimit` (Exceptional +1 stacked with Vaal corruption +1): 4 or 3 — NEVER
        double-added beyond `hard_socket_limit`.
      * Explicit unique/base exceptions (`explicit_socket_override > 0`, e.g. `Atziri's Splendour`
        `Has 6 Augment Sockets (Hidden)` on a 2x3 Body Armour): preserves the explicit socket count
        and caps corrupted extra-socket at physical grid space (6 for Body Armours / 2H weapons,
        4 for 2x2 Helmets/Gloves/Boots/Shields, 3 for 1H weapons/Foci, 2 for jewellery/amulets).
    """
    if is_bejewelled or is_bejewelled_base(base_name):
        return (0, 0, 0)
    hard_lim = _lookup_base_socket_limit(item_class, slot)
    if explicit_socket_override is not None and explicit_socket_override > 0:
        ov = int(explicit_socket_override)
        # Physical grid-space ceiling (PoE2 1.0 cannot exceed item grid slots)
        norm_cls = _normalize_item_class(item_class)
        if norm_cls in _GRID_CAP_6_CLASSES:
            grid_cap = 6
        elif norm_cls in _GRID_CAP_4_CLASSES:
            grid_cap = 4
        elif norm_cls in _GRID_CAP_3_CLASSES:
            grid_cap = 3
        else:
            grid_cap = max(ov, 1)
        corrupted_ov = min(max(ov, grid_cap), ov + 1) if ov < grid_cap else ov
        return (ov, corrupted_ov, max(ov, corrupted_ov))

    if hard_lim is None:
        return None
    if hard_lim <= 0:
        return (0, 0, 0)
    ordinary = max(0, hard_lim - 2)
    corrupted_normal = min(hard_lim, ordinary + 1)
    return (ordinary, corrupted_normal, hard_lim)


_SLOT_FALLBACK_SOCKET_LIMITS: dict[str, int] = {
    "bodyarmour1": 4,
    "bodyarmour": 4,
    "helm1": 3,
    "helmet": 3,
    "gloves1": 3,
    "gloves": 3,
    "boots1": 3,
    "boots": 3,
    "amulet1": 0,
    "amulet": 0,
    "ring1": 0,
    "ring2": 0,
    "ring3": 0,
    "belt1": 0,
    "belt": 0,
}


@dataclass(frozen=True)
class ItemAugmentSpec:
    """Equipped item augment sockets for Limited-to-1 and socket-count validation."""

    slot: str
    augments: tuple[str, ...] = ()
    item_class: str = ""
    max_sockets: int | None = None
    allow_socket_override: bool = False  # True for uniques explicitly granting extra sockets
    weapon_sets: frozenset[int] = frozenset({1, 2})


def _canonical_augment_key(raw_name: str) -> str:
    """Strip optional slot suffix like ` (Weapon)` before diacritic-folded lookup."""
    s = raw_name.strip()
    if "(" in s:
        s = _SLOT_QUALIFIER_RE.sub("", s)
    return _norm_key(s)


def validate_limited_augments(
    items: Sequence[ItemAugmentSpec],
    *,
    weapon_sets: Sequence[int] = (1, 2),
    limited_registry: Mapping[str, AugmentLimitEntry] | None = None,
) -> list[str]:
    """Validate PoE2DB/ModRunes Limited-to-1 augments (incl. shared Ancient/Aldur groups) and socket counts."""
    reg = limited_registry if limited_registry is not None else load_limited_augments()
    errors: list[str] = []

    # 1. Per-item socket-count legality
    for item in items:
        base_lim = _lookup_base_socket_limit(item.item_class, item.slot)

        if item.max_sockets is not None:
            if item.max_sockets < 0:
                errors.append(f"Slot {item.slot}: max_sockets={item.max_sockets} cannot be negative")
            elif base_lim is not None and not item.allow_socket_override and item.max_sockets > base_lim:
                errors.append(
                    f"Slot {item.slot} ({item.item_class or item.slot}): max_sockets={item.max_sockets} exceeds "
                    f"PoE2 1.0 base socketLimit {base_lim}"
                )
            if len(item.augments) > item.max_sockets:
                errors.append(
                    f"Slot {item.slot}: {len(item.augments)} socketed augments exceed item max_sockets "
                    f"({item.max_sockets})"
                )
        elif base_lim is not None and len(item.augments) > base_lim:
            errors.append(
                f"Slot {item.slot} ({item.item_class or item.slot}): {len(item.augments)} socketed augments exceed "
                f"PoE2 1.0 base socketLimit {base_lim}"
            )

    # 2. Per-weapon-set Limited-to-1 enforcement (individual augments + shared Ancient Augment / Aldur's Legacy groups)
    resolved_augments: list[tuple[ItemAugmentSpec, list[tuple[AugmentLimitEntry, str]]]] = []
    for item in items:
        if not item.augments:
            continue
        item_hits: list[tuple[AugmentLimitEntry, str]] = []
        for raw_aug in item.augments:
            key = _canonical_augment_key(raw_aug)
            entry = reg.get(key)
            if entry is not None:
                item_hits.append((entry, key))
        if item_hits:
            resolved_augments.append((item, item_hits))

    seen_errors: set[str] = set()
    for ws in weapon_sets:
        group_counts: dict[str, tuple[int, list[str]]] = {}
        for item, item_hits in resolved_augments:
            if ws not in item.weapon_sets:
                continue
            for entry, key in item_hits:
                bucket = f"group:{entry.limit_group}" if entry.limit_group else f"item:{key}"
                lim_max, holders = group_counts.get(bucket, (entry.limit, []))
                holders.append(f"{entry.name} ({item.slot})")
                group_counts[bucket] = (lim_max, holders)

        for bucket, (lim_max, holders) in group_counts.items():
            if len(holders) > lim_max:
                if bucket.startswith("group:"):
                    grp = bucket.split(":", 1)[1]
                    msg = f"Weapon Set {ws}: Limited to {lim_max} {grp} exceeded ({len(holders)}): {', '.join(holders)}"
                else:
                    msg = (
                        f"Weapon Set {ws}: Limited to {lim_max} augment exceeded ({len(holders)}): {', '.join(holders)}"
                    )
                if msg not in seen_errors:
                    seen_errors.add(msg)
                    errors.append(msg)

    return errors


# ===========================================================================
# 7. Unified jewel loadout publication validation
# ===========================================================================


@dataclass(frozen=True)
class _ResolvedNotable:
    nid: str | None
    norm_name: str
    display: str


def _resolve_notable(entry: str, geom: je.PassiveTreeGeometry) -> _ResolvedNotable:
    """Resolve a notable node ID or display name to canonical node ID (when unique) + normalized name."""
    s = str(entry).strip()
    if s in geom.nodes and geom.nodes[s].get("isNotable"):
        disp = str(geom.nodes[s].get("name") or s).strip()
        return _ResolvedNotable(nid=s, norm_name=_norm_key(disp), display=disp)
    try:
        nid = geom.resolve_anointable_notable_nid(s)
        disp = str(geom.nodes[nid].get("name") or s).strip()
        return _ResolvedNotable(nid=nid, norm_name=_norm_key(disp), display=disp)
    except (KeyError, ValueError):
        return _ResolvedNotable(nid=None, norm_name=_norm_key(s), display=s)


def _notables_conflict(a: _ResolvedNotable, b: _ResolvedNotable) -> bool:
    """Compare strictly by canonical node ID whenever both resolve; fall back to name only when an ID is absent."""
    if a.nid is not None and b.nid is not None:
        return a.nid == b.nid
    return a.norm_name == b.norm_name


def _allocated_notables(allocated: Iterable[str | int], geom: je.PassiveTreeGeometry) -> list[_ResolvedNotable]:
    """Return resolved `_ResolvedNotable` entries for every allocated Notable passive in `allocated`."""
    out: list[_ResolvedNotable] = []
    for nid in allocated:
        s = str(nid)
        node = geom.nodes.get(s)
        if node and node.get("isNotable") and node.get("name"):
            display = str(node["name"]).strip()
            out.append(_ResolvedNotable(nid=s, norm_name=_norm_key(display), display=display))
    return out


def validate_jewel_loadout_publication(
    jewels: Sequence[je.Jewel],
    tier: str,
    allocated_nodes: Iterable[str | int],
    geom: je.PassiveTreeGeometry | None = None,
    *,
    disconnected_nodes: Iterable[str | int] = (),
    ascendancy_id: str = "",
    unlocked_nodes: Iterable[str | int] = (),
    eligible_nodes: Iterable[str | int] | None = None,
    anoint_notable: str | None = None,
    allocated_nodes_by_set: Mapping[int, Iterable[str | int]] | None = None,
    anoint_notables_by_set: Mapping[int, str | None] | None = None,
    meta_skills: Iterable[str] = je.DEFAULT_META_SKILLS,
    meta_keystones: Iterable[str] = je.DEFAULT_META_KEYSTONES,
    ultra_meta_keystones: Iterable[str] | None = None,
    build_dump_stats: Iterable[str] = (),
    meta_notables: Iterable[str] = je.DEFAULT_META_NOTABLES,
    good_notables: Iterable[str] = (),
    enforce_obtainability: bool = True,
    market_evidence: je.JewelMarketEvidence | None = None,
) -> list[str]:
    """Unified publication validator: `jewel_engine.validate_jewel_loadout` + `roll_policy` + notable deduplication.

    Checks:
      1. Socket legality, Unique `Limit: 1`, 1.0 mechanics, disconnected radius legality, and price-tier caps.
      2. Roll-realism policy (`roll_policy.validate_jewel_roll_realism`) for every jewel.
      3. Per-weapon-set deduplication across Amulet Anoint + Megalomaniac notables + allocated tree notables.
    """
    tree_geom = geom if geom is not None else je.get_default_geometry()
    alloc_list = [str(n) for n in allocated_nodes]

    loadout = je.validate_jewel_loadout(
        jewels,
        tier,
        alloc_list,
        tree_geom,
        disconnected_nodes=disconnected_nodes,
        ascendancy_id=ascendancy_id,
        unlocked_nodes=unlocked_nodes,
        eligible_nodes=eligible_nodes,
        meta_skills=meta_skills,
        meta_keystones=meta_keystones,
        ultra_meta_keystones=ultra_meta_keystones,
        build_dump_stats=build_dump_stats,
        meta_notables=meta_notables,
        good_notables=good_notables,
        enforce_obtainability=enforce_obtainability,
        market_evidence=market_evidence,
    )
    errors: list[str] = list(loadout.errors)

    # 2. Roll realism for every jewel (only if tier is a valid roll_policy tier)
    if tier.strip().lower() in rp.TIERS:
        for idx, jewel in enumerate(jewels):
            for err in rp.validate_jewel_roll_realism(jewel, tier):
                errors.append(f"Jewel #{idx} ({jewel.family}) roll realism: {err}")

    # 3. Per-weapon-set deduplication across Anoint + Megalomaniac + allocated tree notables
    mega_notables: list[_ResolvedNotable] = []
    for jewel in jewels:
        if isinstance(jewel, je.MegalomaniacJewel):
            for entry in jewel.notables:
                resolved = _resolve_notable(entry, tree_geom)
                if any(_notables_conflict(resolved, prev) for prev in mega_notables):
                    errors.append(f"Megalomaniac grants duplicate notable {resolved.display!r}")
                else:
                    mega_notables.append(resolved)

    if allocated_nodes_by_set is not None:
        set_map: dict[int, Iterable[str | int]] = dict(allocated_nodes_by_set)
    else:
        set_map = {1: alloc_list}

    for ws, ws_nodes in sorted(set_map.items()):
        prefix = f"Weapon Set {ws}: " if allocated_nodes_by_set is not None else ""
        tree_nots = _allocated_notables(ws_nodes, tree_geom)
        ws_anoint = (
            anoint_notables_by_set.get(ws, anoint_notable) if anoint_notables_by_set is not None else anoint_notable
        )
        anoint_resolved = _resolve_notable(ws_anoint, tree_geom) if ws_anoint else None

        if anoint_resolved is not None and any(_notables_conflict(anoint_resolved, tn) for tn in tree_nots):
            errors.append(
                f"{prefix}duplicate notable {anoint_resolved.display!r} granted by both Anoint and allocated passive tree"
            )

        for mn in mega_notables:
            if any(_notables_conflict(mn, tn) for tn in tree_nots):
                errors.append(
                    f"{prefix}duplicate notable {mn.display!r} granted by both Megalomaniac and allocated passive tree"
                )
            if anoint_resolved is not None and _notables_conflict(mn, anoint_resolved):
                errors.append(f"{prefix}duplicate notable {mn.display!r} granted by both Anoint and Megalomaniac")

    return errors


# ===========================================================================
# 7b. Campaign jewel socket & 1-desired-mod jewel legality (Act 1 vs Act 2–6)
# ===========================================================================

CAMPAIGN_JEWEL_MIN_ACT: int = rp.CAMPAIGN_JEWEL_MIN_ACT
CAMPAIGN_JEWEL_MAX_MODS: int = rp.CAMPAIGN_JEWEL_MAX_MODS


def _parse_campaign_act_number(stage: str | int) -> int:
    """Parse a campaign stage label (`'Act 1'`..`'Act 6'`, `'act2'`, or int `1`..`6`) into act number `1..6`."""
    return rp.parse_campaign_act_number(stage)


def validate_campaign_jewel_socket_legality(
    stage: str | int,
    allocated_nodes: Iterable[str | int],
    jewel_loadout: Sequence[je.Jewel] = (),
    *,
    geom: je.PassiveTreeGeometry | None = None,
    nodes_by_id: Mapping[str, Mapping[str, object]] | None = None,
) -> list[str]:
    """Validate campaign jewel socket & jewel legality for Act 1–6 stages.

    * **Act 1** (`stage < CAMPAIGN_JEWEL_MIN_ACT`): `0` jewel sockets allowed — allocating any `isJewelSocket`
      passive node or equipping any jewel in `jewel_loadout` is a validation error.
    * **Act 2–6** (`2 <= stage <= 6`): jewel sockets ARE allowed on the 0-respec campaign tree, and every jewel in
      `jewel_loadout` must occupy a unique allocated jewel socket, be a `StandardRareJewel` with
      `<= CAMPAIGN_JEWEL_MAX_MODS` (1) desired mod (no Unique or Time-Lost jewels), and satisfy `"early"` roll caps.
    """
    act_num = _parse_campaign_act_number(stage)
    stage_label = f"Act {act_num}"
    if nodes_by_id is not None:
        node_map: Mapping[str, Mapping[str, object]] = nodes_by_id
    else:
        tree_geom = geom if geom is not None else je.get_default_geometry()
        node_map = tree_geom.nodes

    alloc_set = {str(n) for n in allocated_nodes}
    alloc_sockets = sorted(nid for nid in alloc_set if bool(node_map.get(nid, {}).get("isJewelSocket")))
    errors: list[str] = []

    if act_num < CAMPAIGN_JEWEL_MIN_ACT:
        if alloc_sockets:
            errors.append(
                f"{stage_label}: 0 jewel sockets allowed before Act {CAMPAIGN_JEWEL_MIN_ACT} "
                f"(allocated jewel socket node(s): {alloc_sockets})"
            )
        if jewel_loadout:
            errors.append(
                f"{stage_label}: 0 jewels allowed before Act {CAMPAIGN_JEWEL_MIN_ACT} "
                f"(got {len(jewel_loadout)} jewel(s))"
            )
        return errors

    seen_sockets: set[str] = set()
    camp_tier = f"act{act_num}"
    for idx, jewel in enumerate(jewel_loadout):
        sid = str(jewel.socket_nid)
        if sid not in alloc_set:
            errors.append(f"{stage_label}: Jewel #{idx} ({jewel.family}) socket {sid!r} is not in allocated_nodes")
        elif not bool(node_map.get(sid, {}).get("isJewelSocket")):
            errors.append(f"{stage_label}: Jewel #{idx} ({jewel.family}) node {sid!r} is not a jewel socket")
        elif sid in seen_sockets:
            errors.append(f"{stage_label}: duplicate jewel socket {sid!r} used by Jewel #{idx} ({jewel.family})")
        else:
            seen_sockets.add(sid)

        for err in rp.validate_jewel_roll_realism(jewel, camp_tier):
            errors.append(f"{stage_label}: Jewel #{idx} ({jewel.family}): {err}")

    return errors


# ===========================================================================
# 8. PoB2 XML & `.pob2.txt` export validation (`Classes/SkillsTab.lua:315-322,507-509`)
# ===========================================================================


def _skill_element_name(skill_elem: ET.Element) -> str:
    """Primary name of a PoB2 `<Skill>` element: first `<Gem nameSpec=...>` or fallback `<Skill label=...>`."""
    first_gem = skill_elem.find("Gem")
    if first_gem is not None:
        ns = (first_gem.attrib.get("nameSpec") or "").strip()
        if ns:
            return ns
    return (skill_elem.attrib.get("label") or "").strip()


def _parse_skill_weapon_sets(skill_elem: ET.Element, num_sets: int) -> tuple[set[int], list[str]]:
    """Read PoB2 XML `<Skill set1=... set2=... set3=...>` flags (`SkillsTab.lua:315-322,507-509`).

    An omitted `set1` or `set2` defaults to enabled; an omitted `set3` (or higher) defaults to disabled whenever any
    preceding weapon set was explicitly set to `"false"` (matching `SkillsTab.lua:319-321`).
    """
    active: set[int] = set()
    errs: list[str] = []
    explicit_false_seen = False
    for idx in range(1, num_sets + 1):
        attr = f"set{idx}"
        raw = skill_elem.attrib.get(attr)
        if raw is None:
            if idx <= 2 or not explicit_false_seen:
                active.add(idx)
        else:
            if raw == "true":
                active.add(idx)
            elif raw == "false":
                explicit_false_seen = True
            else:
                errs.append(f"invalid {attr}={raw!r} (expected literal 'true' or 'false')")
    return active, errs


def validate_pob_xml_export(
    xml_path_or_text: Path | str,
    *,
    pob2_code_path_or_text: Path | str | None = None,
    declared_skill_bindings: Mapping[str, Iterable[int]] | Mapping[str, Mapping[str, Iterable[int]]] | None = None,
    expected_project_version: str | None = None,
    num_weapon_sets: int = 2,
    max_skill_slots: int | Mapping[str, int] | None = None,
) -> list[str]:
    """Verify PoB2 XML `<Skill>` weapon-set flags, `.pob2.txt` byte-identical decoding, and project `VERSION`.

    `declared_skill_bindings` accepts either:
      * Flat `{skill_name: {1} | {2} | {1, 2}}` checked against matching `<Skill>` groups across the XML, or
      * Per-SkillSet `{skillset_id_or_title: {skill_name: {1} | {2} | {1, 2}}}`.

    When `max_skill_slots` is supplied (an `int` applied to every `<SkillSet>`, or a mapping of
    `{skillset_id_or_title: cap}` with optional `"default"` fallback), enforces PoE2 1.0's Skill Gem
    slot budget per `<SkillSet>` (9 base + Unset Rings / Gemling; Ascendancy, weapon/item-granted,
    and Meta-socketed child gems like a Curse inside `Blasphemy` do not consume extra slots).
    """
    errors: list[str] = []

    # 1. Load XML bytes & parse tree
    if isinstance(xml_path_or_text, Path):
        if not xml_path_or_text.is_file():
            return [f"PoB2 XML file not found: {xml_path_or_text}"]
        xml_bytes = xml_path_or_text.read_bytes()
        xml_text = xml_bytes.decode("utf-8")
    else:
        xml_text = str(xml_path_or_text)
        xml_bytes = xml_text.encode("utf-8")

    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        return [f"Malformed PoB2 XML: {exc}"]

    if root.tag not in ("PathOfBuilding2", "PathOfBuilding"):
        errors.append(f"Unexpected PoB2 XML root tag <{root.tag}> (expected <PathOfBuilding2>)")

    # 2. Verify `<Skill>` weapon-set flags against declared bindings
    if declared_skill_bindings:
        is_nested = any(isinstance(v, Mapping) for v in declared_skill_bindings.values())
        skills_node = root.find("Skills")
        if skills_node is None:
            errors.append("PoB2 XML missing <Skills> section")
        else:
            skillsets = skills_node.findall("SkillSet")
            if not skillsets:
                # Support flat `<Skills><Skill .../></Skills>` layout too.
                skillsets = [skills_node]

            if is_nested:
                nested_bindings: dict[str, Mapping[str, Iterable[int]]] = {
                    str(k): v for k, v in declared_skill_bindings.items() if isinstance(v, Mapping)
                }
                matched_sets: set[str] = set()
                for ss in skillsets:
                    ss_id = (ss.attrib.get("id") or "").strip()
                    ss_title = (ss.attrib.get("title") or "").strip()
                    key = ss_id if ss_id in nested_bindings else (ss_title if ss_title in nested_bindings else None)
                    if key is None:
                        continue
                    matched_sets.add(key)
                    expected_map = {_norm_key(sk): {int(x) for x in ws} for sk, ws in nested_bindings[key].items()}
                    found_skills: set[str] = set()
                    for sk_elem in ss.findall("Skill"):
                        sk_name = _skill_element_name(sk_elem)
                        sk_key = _norm_key(sk_name)
                        if sk_key not in expected_map:
                            continue
                        found_skills.add(sk_key)
                        exp_sets = expected_map[sk_key]
                        max_s = max(num_weapon_sets, max(exp_sets, default=num_weapon_sets))
                        actual_sets, parse_errs = _parse_skill_weapon_sets(sk_elem, max_s)
                        for pe in parse_errs:
                            errors.append(f"SkillSet {key!r} skill {sk_name!r}: {pe}")
                        if not parse_errs and actual_sets != exp_sets:
                            errors.append(
                                f"SkillSet {key!r} skill {sk_name!r}: XML weapon sets {sorted(actual_sets)} "
                                f"!= declared {sorted(exp_sets)}"
                            )
                    for orig_sk in nested_bindings[key]:
                        if _norm_key(orig_sk) not in found_skills:
                            errors.append(f"SkillSet {key!r}: declared skill {orig_sk!r} not found in XML")
                for missing_ss in sorted(set(nested_bindings) - matched_sets):
                    errors.append(f"Declared SkillSet {missing_ss!r} not found in PoB2 XML")
            else:
                flat_bindings = {
                    _norm_key(sk): (sk, {int(x) for x in ws})
                    for sk, ws in declared_skill_bindings.items()
                    if not isinstance(ws, Mapping)
                }
                found_any: set[str] = set()
                for ss in skillsets:
                    ss_lbl = ss.attrib.get("title") or ss.attrib.get("id") or "default"
                    for sk_elem in ss.findall("Skill"):
                        sk_name = _skill_element_name(sk_elem)
                        sk_key = _norm_key(sk_name)
                        if sk_key not in flat_bindings:
                            continue
                        found_any.add(sk_key)
                        _, exp_sets = flat_bindings[sk_key]
                        max_s = max(num_weapon_sets, max(exp_sets, default=num_weapon_sets))
                        actual_sets, parse_errs = _parse_skill_weapon_sets(sk_elem, max_s)
                        for pe in parse_errs:
                            errors.append(f"SkillSet {ss_lbl!r} skill {sk_name!r}: {pe}")
                        if not parse_errs and actual_sets != exp_sets:
                            errors.append(
                                f"SkillSet {ss_lbl!r} skill {sk_name!r}: XML weapon sets {sorted(actual_sets)} "
                                f"!= declared {sorted(exp_sets)}"
                            )
                for sk_key, (orig_sk, _) in flat_bindings.items():
                    if sk_key not in found_any:
                        errors.append(f"Declared skill {orig_sk!r} not found in PoB2 XML")

    # 2b. Optional per-SkillSet PoE2 1.0 Skill Gem slot budget verification (`CalcSetup.lua:1026`, `SkillsTab.lua:1899-1941`)
    if max_skill_slots is not None:
        from sebbuild_poe2.core import gem_meta as _GM

        skills_node = root.find("Skills")
        if skills_node is None:
            errors.append("PoB2 XML missing <Skills> section")
        else:
            skillsets = skills_node.findall("SkillSet") or [skills_node]
            if isinstance(max_skill_slots, Mapping):
                slot_map: dict[str, int] | None = {str(k): v for k, v in max_skill_slots.items()}
                matched_slot_keys: set[str] = set()
            else:
                slot_map = None
                matched_slot_keys = set()

            for ss in skillsets:
                ss_id = (ss.attrib.get("id") or "").strip()
                ss_title = (ss.attrib.get("title") or "").strip()
                ss_lbl = ss_title or ss_id or "default"
                if slot_map is not None:
                    if ss_id in slot_map:
                        cap: int = slot_map[ss_id]
                        matched_slot_keys.add(ss_id)
                    elif ss_title in slot_map:
                        cap = slot_map[ss_title]
                        matched_slot_keys.add(ss_title)
                    elif "default" in slot_map:
                        cap = slot_map["default"]
                        matched_slot_keys.add("default")
                    else:
                        continue
                else:
                    cap = max_skill_slots

                slot_entries: list[dict[str, object]] = []
                for sk_elem in ss.findall("Skill"):
                    if _GM._parse_bool_flag(sk_elem.attrib.get("removed"), default=False):
                        continue
                    raw_en = sk_elem.attrib.get("enabled")
                    if raw_en is None:
                        raw_en = sk_elem.attrib.get("active")
                    if not _GM._parse_bool_flag(raw_en, default=True):
                        continue
                    source = (sk_elem.attrib.get("source") or "").strip()
                    # Match PoB2 `Classes/SkillsTab.lua:1899-1941`:
                    # - Empty / label-only `<Skill>` groups and support-only groups consume 0 slots.
                    # - Only enabled non-support `<Gem>` entries (by `nameSpec`, `gemId`, or `skillId`) count.
                    # - A socket group consumes 1 slot iff at least one enabled non-support `<Gem>` is not granted-free.
                    chosen_name: str | None = None
                    for g_elem in sk_elem.findall("Gem"):
                        if not _GM._parse_bool_flag(g_elem.attrib.get("enabled"), default=True):
                            continue
                        resolved_name, is_sup = _GM.resolve_xml_gem_for_slot_count(
                            name_spec=g_elem.attrib.get("nameSpec") or "",
                            gem_id=g_elem.attrib.get("gemId") or "",
                            skill_id=g_elem.attrib.get("skillId") or "",
                        )
                        if not resolved_name or is_sup:
                            continue
                        if chosen_name is None:
                            chosen_name = resolved_name
                        if not _GM.is_granted_free_skill(resolved_name, source=source):
                            chosen_name = resolved_name
                            break
                    if chosen_name is None:
                        continue
                    slot_entries.append({"name": chosen_name, "enabled": True, "source": source})

                for err in _GM.validate_skill_gem_slot_budget(slot_entries, max_skill_slots=cap):
                    errors.append(f"SkillSet {ss_lbl!r}: {err}")

            if slot_map is not None:
                for missing_key in sorted(set(slot_map) - matched_slot_keys - {"default"}):
                    errors.append(f"max_skill_slots SkillSet {missing_key!r} not found in PoB2 XML")

    # 3. Verify `.pob2.txt` share code decodes byte-identically to XML
    if pob2_code_path_or_text is not None:
        if isinstance(pob2_code_path_or_text, Path):
            if not pob2_code_path_or_text.is_file():
                errors.append(f"PoB2 share code file not found: {pob2_code_path_or_text}")
                code_str: str | None = None
            else:
                code_str = pob2_code_path_or_text.read_text(encoding="utf-8").strip()
        else:
            code_str = str(pob2_code_path_or_text).strip()

        if code_str is not None:
            try:
                padded = code_str + "=" * (-len(code_str) % 4)
                decoded = zlib.decompress(base64.urlsafe_b64decode(padded.encode("ascii")))
            except (UnicodeEncodeError, binascii.Error, zlib.error) as exc:
                errors.append(f"Failed to decode .pob2.txt share code: {exc}")
            else:
                if decoded != xml_bytes:
                    errors.append(
                        f".pob2.txt decoded XML ({len(decoded)} bytes) is not byte-identical to XML "
                        f"({len(xml_bytes)} bytes)"
                    )

    # 4. Verify repository project VERSION
    if expected_project_version is not None:
        try:
            actual_ver = versions.get_project_version()
        except (OSError, ValueError, importlib_metadata.PackageNotFoundError) as exc:
            errors.append(f"Failed to read project VERSION: {exc}")
        else:
            if actual_ver != expected_project_version:
                errors.append(f"Project VERSION is {actual_ver!r}, expected {expected_project_version!r}")

    return errors
