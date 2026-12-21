"""Thin PoE2 1.0 Invoker Dagger Simulator wired directly to ``sebbuild_poe2.core``.

All PoE2 1.0 mechanics, damage pipelines, ailment/leech/glory/defence/spirit formulas,
jewel serialization, and tier budgets delegate to ``sebbuild_poe2.core.*``:
  * Tier levels & budgets: Early Lv75 (98), Mid Lv85 (108), Late Lv95 (118), Chase Lv98 (121),
    with ZERO Expedition Boons (``-45%`` net Ele Res, 24 quest passives, 100 campaign Spirit).
  * ``Hinekora's Sight`` additive Inevitable Attack Critical Hits (``core.mechanics.effective_crit_expectation``).
  * Full 5-type multi-support ``Elemental Expression`` feeding ``AilmentTracker`` + open Ascendancy competition.
  * PoE2 1.0 ``Unbound Avatar`` (50% more Ele, zero ailment bonus), ``...and Protect me from Harm`` (25% less EV),
    and ``Lead me through Grace`` (strips flat Spirit from ALL equipment & jewel items; keeps passive-area Spirit).
  * All 4 ordinary 20Q fixes (``Grim Bargain``, ``Eclipse``, ``Shroud``, ``Shade Dash`` — zero Gemling leaks).
  * ``Lavianga's Spirits`` ``tot_mreg_pct`` strictly gated on ``Celestial Concoction`` (``54425``) + Lv82 ``93.16%`` leech res.
  * ``Rakiata's Flow`` compatible with ``Sunder my Enemies`` / penetration; zero Herald self-chaining; CI support.
  * Explicit **Bossing** vs. **Clearing** metrics in ``eval_v7_build``.
"""

from __future__ import annotations

import copy
import ctypes
import functools
import json
import math
import os
import random
import re
import tempfile
from collections import defaultdict, deque
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from sebbuild_poe2.core import gem_meta as gm
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.core import progression as prog
from sebbuild_poe2.core import sustain_combat as sc
from sebbuild_poe2.core.stage_export import deserialize_jewel, serialize_jewel
from sebbuild_poe2.invoker import _combat_accel as _inv_accel
from sebbuild_poe2.invoker import ehp_gate as _ehp_gate
from sebbuild_poe2.invoker import items as v7it
from sebbuild_poe2.invoker import items_base as dit
from sebbuild_poe2.invoker import sim_base as v10

_USE_CPP_BOSS_LOOP = True
_USE_CPP_PACK_CLEAR = True
_USE_CPP_CAMP_BOSS = True
_USE_CPP_CAMP_PACK = True

__all__ = [
    "ASC_STATS_BY_SET",
    "DEF_EHP_TARGETS",
    "EE_SUPPORT_PROFILES",
    "INVOKER_BUILD_DUMP_STATS",
    "INVOKER_CONDITIONAL_ASSUMPTIONS",
    "INVOKER_GOOD_NOTABLES",
    "INVOKER_META_SKILLS",
    "INVOKER_SUPPORTED_SPECIAL_EFFECT_KEYS",
    "OUT_JSON",
    "POOL_FLOORS",
    "SA_SUPPORT_CATALOG",
    "SIM_EHP_FLOORS",
    "STAGE_BUDGETS",
    "STANDALONE_OUT_JSON",
    "SUPPORTED_FLESH_CRUCIBLE_KEYSTONES",
    "TIER_LEVELS",
    "V7_GEAR_CACHE",
    "V7_GEAR_CACHE_NO_JEWELS",
    "V7_NODE_STATS",
    "V7_SUPPORT_PROFILES",
    "V7_VARIANTS",
    "AilmentTracker",
    "_save_results_non_destructive",
    "apply_lunaris_conversion",
    "build_sa_support_profile",
    "can_reset_shroud_on_kill",
    "compute_build_stage_attrs",
    "compute_falcon_as_pct",
    "compute_killer_instinct_uptimes",
    "compute_mom_pool",
    "compute_time_lost_travel_attr_deltas",
    "default_travel_map",
    "deserialize_jewel",
    "enumerate_invoker_ascendancies",
    "estimate_pob_default_total_ehp",
    "eval_campaign_stage_build",
    "eval_v7_build",
    "generate_legal_sa_support_profiles",
    "get_invoker_node_stats",
    "meets_defense_pool_floor",
    "meets_sim_ehp_floor",
    "resolve_campaign_skill_bar_config",
    "resolve_endgame_skill_bar_config",
    "serialize_jewel",
    "step_ee_cooldown_prob",
    "validate_ascendancy_tree",
]

OUT_JSON = str(_P.INVOKER_RESULTS_JSON)
STANDALONE_OUT_JSON = str(_P.RESULTS_DIR / "invoker_sim_standalone_results.json")

# Canonical PoE2 1.0 tier levels & passive budgets (0 Expedition Boons, 24 quest passives)
TIER_LEVELS: dict[str, int] = {k.lower(): v for k, v in mech.TIER_LEVELS.items()}
STAGE_BUDGETS: dict[str, int] = {
    t: mech.stage_passive_budget(t.capitalize()) for t in ("early", "mid", "late", "chase")
}
POOL_FLOORS: dict[str, int] = {"early": 5800, "mid": 6200, "late": 6800, "chase": 7000}
SIM_EHP_FLOORS: dict[str, float] = dict(_ehp_gate.SIM_EHP_FLOORS)
DEF_EHP_TARGETS: dict[str, float] = dict(_ehp_gate.DEF_EHP_TARGETS)
# Single canonical Wind Dancer level cap shared by sim.py and builder.py (`GEM_SINGLE_ATTR[12] == 82` Dex; full +30% more EV!)
WIND_DANCER_LEVEL_CAP: int = 12

# Node stat view wired from thin sim_base (which delegates to core.tree_parser)
V7_NODE_STATS: dict[str, dict[str, float]] = {}
V7_PEN_NODES: set[str] = set()
for _nid, _n in v10.EFF_NODES.items():
    if _nid not in v10.VALID:
        continue
    _st = dict(v10.NODE_STATS[_nid])
    _clean_lines = [v10.clean_stat(r).lower() for r in _n.get("stats", ())]
    _joined = " | ".join(_clean_lines)
    if "while you have a totem" in _joined:
        _st = {}
    if _st.get("inc_aoe", 0.0) > 0.0 and not any(
        "area of effect" in ln
        and "ancestrally boosted" not in ln
        and "ground surface" not in ln
        and "presence" not in ln
        and "companion" not in ln
        for ln in _clean_lines
    ):
        _st.pop("inc_aoe", None)
    if "penetrate" in _joined:
        V7_PEN_NODES.add(_nid)
    if _n.get("name") == "Harness the Elements":
        _st["harness_elements"] = 1.0
    for _cl in _clean_lines:
        _dm = re.search(r"(\d+(?:\.\d+)?)%\s+increased\s+decay\s+inflicted", _cl)
        if _dm:
            _st["inc_decay"] = float(_st.get("inc_decay", 0.0)) + float(_dm.group(1))
        if "inflict 20% of their decay on another enemy" in _cl:
            _st["necrolyte_decay_spread"] = 0.20
    V7_NODE_STATS[_nid] = _st

# Exact Monk2 Invoker Ascendancy node sets (`tree-1.0.0.json`)
# Start: 9994
# Branches (small -> notable):
#   I am the Blizzard...:            25434 -> 23587
#   I am the Thunder...:             17268 -> 7621
#   ...and I Shall Rage (Unbound):   29133 -> 64031
#   Sunder my Enemies...:            44357 -> 63713
#   ...and Scatter Them to the Winds (EE): 57181 -> 52448
#   Lead me through Grace...:        23415 -> 8143
#   ...and Protect me from Harm:     16100 -> 65173
#   Faith is a Choice (Meditate):    27686 -> 12876
ASC_NODES_V6 = ["9994", "25434", "23587", "44357", "63713", "57181", "52448", "23415", "8143"]
ASC_NODES_V7_THUNDER = ["9994", "25434", "23587", "17268", "7621", "44357", "63713", "23415", "8143"]
ASC_NODES_V7_NONCHASE = ["9994", "25434", "23587", "29133", "64031", "44357", "63713", "23415", "8143"]
ASC_NODES_V7_CHASE = ["9994", "25434", "23587", "29133", "64031", "27686", "12876", "23415", "8143"]
# Verified connected 8-pt Invoker ascendancies (`data/reference/tree-1.0.0.json`: 63713 -> 57181 -> 52448 required for EE!)
ASC_NODES_EE_UNBOUND = ["9994", "25434", "23587", "29133", "64031", "44357", "63713", "57181", "52448"]
ASC_NODES_EE_PROTECT = ["9994", "44357", "63713", "57181", "52448", "23415", "8143", "16100", "65173"]
ASC_NODES_PROTECT_UNBOUND = ["9994", "25434", "23587", "29133", "64031", "23415", "8143", "16100", "65173"]
ASC_NODES_THUNDER_EE = ["9994", "17268", "7621", "44357", "63713", "57181", "52448", "23415", "8143"]
ASC_NODES_EE_MEDITATE = ["9994", "44357", "63713", "57181", "52448", "27686", "12876", "23415", "8143"]
ASC_NODES_BLIZZ_PROTECT_SUNDER = ["9994", "25434", "23587", "44357", "63713", "23415", "8143", "16100", "65173"]
ASC_NODES_THUNDER_UNBOUND_GRACE = ["9994", "17268", "7621", "55611", "64031", "44357", "63713", "23415", "8143"]


# All 3 Monk Ascendancies from `data/reference/tree-1.0.0.json` (`classId=10`)
MONK_ASCENDANCIES: dict[str, dict[str, object]] = {
    "invoker": {"id": "Monk2", "ascend_class_id": 2, "name": "Invoker", "root": "9994"},
    "acolyte_of_chayula": {"id": "Monk3", "ascend_class_id": 3, "name": "Acolyte of Chayula", "root": "74"},
    "martial_artist": {"id": "Monk1", "ascend_class_id": 1, "name": "Martial Artist", "root": "11495"},
}
MONK_ASCENDANCY_ROOTS: frozenset[str] = frozenset({"9994", "74", "11495"})
_MONK_ROOT_TO_KEY: dict[str, str] = {
    "9994": "invoker",
    "74": "acolyte_of_chayula",
    "11495": "martial_artist",
}
_MONK_ASC_ALIASES: dict[str, str] = {
    "invoker": "invoker",
    "monk2": "invoker",
    "acolyte_of_chayula": "acolyte_of_chayula",
    "acolyte of chayula": "acolyte_of_chayula",
    "chayula": "acolyte_of_chayula",
    "monk3": "acolyte_of_chayula",
    "martial_artist": "martial_artist",
    "martial artist": "martial_artist",
    "martial": "martial_artist",
    "monk1": "martial_artist",
}
# Stealth.txt: minion hits break the Stealth buff, so Order of the Keepers (18826) & Shared Teachings (41076)
# disable manual Shroud Stealth Ambush (`stealth_blocked_by_minion`), while remaining 100% legal for Eclipse
# (attacks count as Stealth without holding Stealth buff) and non-Stealth kits (Whirling Blades / Blade Vortex / Decay).
CHAYULA_EXCLUDED_STEALTH_NODES: frozenset[str] = frozenset()
CHAYULA_KEEPER_NOTABLES: frozenset[str] = frozenset({"18826", "41076"})
# Hollow Form (1739) is Dagger-legal (`Skills/other.lua:8899`) and modeled with its honest 0.595x sustained rate
# (1 * 0.70 AS * 0.85 dmg, no Power Charge gain while channelling, astral images do not Echo Shades).
MARTIAL_EXCLUDED_HOLLOW_FORM_NODES: frozenset[str] = frozenset()

CHAYULA_ASC_NOTABLE_FLAGS: dict[str, str] = {
    "50098": "chayula_waking_dream",
    "52395": "chayula_lucid_dreaming",
    "3781": "chayula_threads_of_chaos",
    "34817": "chayula_herald_of_dreamer",
    "59759": "chayula_gift",
    "34567": "chayula_archon",
    "25781": "chayula_sap_of_nightmares",
    "31116": "chayula_grasp_of_void",
    "18826": "chayula_order_of_keepers",
    "41076": "chayula_shared_teachings",
}
_CHAYULA_ASC_SLUG: dict[str, str] = {
    "50098": "waking_dream",
    "52395": "lucid_dreaming",
    "3781": "threads_of_chaos",
    "34817": "herald_of_dreamer",
    "59759": "gift",
    "34567": "archon",
    "25781": "sap",
    "31116": "void_illusion",
    "18826": "keepers",
    "41076": "shared_teachings",
}

MARTIAL_ASC_NOTABLE_FLAGS: dict[str, str] = {
    "39595": "martial_stonefist",
    "39552": "martial_runic_meridians",
    "19370": "martial_hollow_focus",
    "17356": "martial_hollow_resonance",
    "51546": "martial_mountain",
    "41751": "martial_adept",
    "61586": "martial_master",
    "1739": "martial_hollow_form",
}
_MARTIAL_ASC_SLUG: dict[str, str] = {
    "39595": "stonefist",
    "39552": "runic_meridians",
    "19370": "hollow_focus",
    "17356": "hollow_resonance",
    "51546": "mountain",
    "41751": "adept",
    "61586": "master",
    "1739": "hollow_form",
}


def _dash_capsule_end(
    x0: float, y0: float, tx: float, ty: float, *, ext_m: float = 1.2, max_len_m: float = 6.8
) -> tuple[float, float]:
    """Endpoint of a directional dash capsule from ``(x0, y0)`` through ``(tx, ty)`` extending ``ext_m`` past target."""
    dx = tx - x0
    dy = ty - y0
    d = math.hypot(dx, dy)
    if d > 1e-9:
        dash_len = min(max_len_m, d + ext_m)
        inv_d = dash_len / d
        return (x0 + dx * inv_d, y0 + dy * inv_d)
    return (x0, y0 + min(max_len_m, ext_m))


def _point_to_segment_dist(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> float:
    """Exact Euclidean distance from point ``(px, py)`` to finite segment ``(ax, ay)-(bx, by)``."""
    vx = bx - ax
    vy = by - ay
    len2 = vx * vx + vy * vy
    if len2 <= 1e-12:
        return math.hypot(px - ax, py - ay)
    t = ((px - ax) * vx + (py - ay) * vy) / len2
    if t < 0.0:
        t = 0.0
    elif t > 1.0:
        t = 1.0
    return math.hypot(px - (ax + t * vx), py - (ay + t * vy))


def normalize_monk_ascendancy(ascendancy: str | None) -> str:
    """Normalize any Monk ascendancy identifier to ``invoker`` / ``acolyte_of_chayula`` / ``martial_artist``."""
    if not ascendancy:
        return "invoker"
    key = _MONK_ASC_ALIASES.get(str(ascendancy).strip().lower())
    if key is None:
        raise ValueError(f"Unknown Monk ascendancy {ascendancy!r}")
    return key


def infer_ascendancy_from_nodes(
    asc_nodes: Sequence[str] | None, asc_overrides: Mapping[str, object] | None = None
) -> str:
    """Infer Monk ascendancy key from ascendancy node IDs or ``asc_overrides`` flags."""
    if asc_nodes:
        ns = {str(n) for n in asc_nodes}
        for root_id, asc_k in _MONK_ROOT_TO_KEY.items():
            if root_id in ns:
                return asc_k
    if asc_overrides:
        if any(str(k).startswith("chayula_") and v for k, v in asc_overrides.items()):
            return "acolyte_of_chayula"
        if any(str(k).startswith("martial_") and v for k, v in asc_overrides.items()):
            return "martial_artist"
        if any(str(k).startswith("chayula_") for k in asc_overrides):
            return "acolyte_of_chayula"
        if any(str(k).startswith("martial_") for k in asc_overrides):
            return "martial_artist"
    return "invoker"


@functools.lru_cache(maxsize=512)
def _validate_ascendancy_tree_cached(asc_tuple: tuple[str, ...], max_points: int) -> tuple[bool, str]:
    node_set = set(asc_tuple)
    roots_present = sorted(node_set & MONK_ASCENDANCY_ROOTS, key=int)
    if not roots_present:
        return False, "Missing Monk ascendancy root ('9994', '74', or '11495')"
    if len(roots_present) > 1:
        return False, f"Cannot mix multiple Monk ascendancy roots: {roots_present}"
    root_id = roots_present[0]
    spent = len(node_set - {root_id})
    if spent > max_points:
        return False, f"Ascendancy spends {spent} points > max {max_points}"
    for nid in node_set:
        if nid not in v10.RAW_NODES:
            return False, f"Unknown ascendancy node {nid!r}"
    # BFS connectivity from root_id using undirected tree-1.0.0.json edges restricted to node_set
    seen: set[str] = {root_id}
    q: deque[str] = deque([root_id])
    while q:
        cur = q.popleft()
        raw = v10.RAW_NODES[cur]
        neighbors = {str(x) for x in raw.get("out", ())} | {str(x) for x in raw.get("in", ())}
        for nb in neighbors:
            if nb in node_set and nb not in seen:
                seen.add(nb)
                q.append(nb)
    disconnected = sorted(node_set - seen)
    if disconnected:
        return False, f"Disconnected Monk ascendancy node(s): {disconnected}"
    return True, ""


def validate_ascendancy_tree(asc_nodes: Sequence[str], *, max_points: int = 8) -> tuple[bool, str]:
    """Verify a Monk ascendancy allocation is connected to its root (9994/74/11495) and within ``max_points``."""
    return _validate_ascendancy_tree_cached(tuple(str(n) for n in asc_nodes), max_points)


# Mapping from Invoker ascendancy notable node IDs (`data/reference/tree-1.0.0.json`) to eval_v7_build flags
INVOKER_ASC_NOTABLE_FLAGS: dict[str, str] = {
    "23587": "use_blizzard",
    "7621": "use_thunder",
    "64031": "use_unbound",
    "63713": "use_sunder",
    "52448": "use_ee",
    "8143": "use_grace",
    "65173": "use_protect",
    "12876": "use_meditate",
    "63236": "use_soul_springs",
}
_INVOKER_ASC_SLUG: dict[str, str] = {
    "23587": "blizzard",
    "7621": "thunder",
    "64031": "unbound",
    "63713": "sunder",
    "52448": "ee",
    "8143": "grace",
    "65173": "protect",
    "12876": "meditate",
    "63236": "soul_springs",
}
_INVOKER_META_SPELL_NODES: frozenset[str] = frozenset({"13065", "63236"})


def enumerate_invoker_ascendancies(
    *,
    num_notables: int = 4,
    max_points: int = 8,
    include_meta_spell_branch: bool = False,
) -> list[dict]:
    """Dynamically enumerate ALL legal connected Invoker Ascendancy allocations from ``tree-1.0.0.json``.

    Traverses the Invoker ascendancy subgraph rooted at ``9994`` (excluding Monk main-tree start ``44683``).
    With ``num_notables=4, max_points=8, include_meta_spell_branch=False`` (the 8 Attack/Defence Invoker
    notables modeled by the Dagger simulator), returns all **31** unique legal connected 4-notable
    allocations; with ``include_meta_spell_branch=True`` includes ``The Soul Springs Eternal (63236)`` (56).
    """
    excluded_branch = set() if include_meta_spell_branch else set(_INVOKER_META_SPELL_NODES)
    subgraph: dict[str, dict] = {"9994": v10.RAW_NODES["9994"]}
    q: deque[str] = deque(["9994"])
    while q:
        cur = q.popleft()
        raw = v10.RAW_NODES[cur]
        for nb in list(raw.get("out", ())) + list(raw.get("in", ())):
            snb = str(nb)
            if snb == v10.START_ID or snb in excluded_branch or snb in subgraph:
                continue
            if snb in v10.RAW_NODES:
                subgraph[snb] = v10.RAW_NODES[snb]
                q.append(snb)

    adj: dict[str, list[str]] = {
        nid: sorted(
            {str(x) for x in (list(n.get("out", ())) + list(n.get("in", ()))) if str(x) in subgraph},
            key=int,
        )
        for nid, n in subgraph.items()
    }
    notable_ids_all = {nid for nid, n in subgraph.items() if n.get("isNotable")}
    target_size = 1 + max_points

    raw_allocs: list[frozenset[str]] = []

    def _dfs(cur_set: frozenset[str], frontier: frozenset[str], blocked: frozenset[str]) -> None:
        if len(cur_set) == target_size:
            if len(cur_set & notable_ids_all) == num_notables:
                raw_allocs.append(cur_set)
            return
        if not frontier:
            return
        rem = target_size - len(cur_set)
        if len(cur_set & notable_ids_all) + rem < num_notables:
            return
        nxt = min(frontier, key=int)
        new_set = cur_set | {nxt}
        new_front = (frontier - {nxt}) | (frozenset(adj[nxt]) - new_set - blocked)
        _dfs(new_set, new_front, blocked)
        _dfs(cur_set, frontier - {nxt}, blocked | {nxt})

    _dfs(frozenset({"9994"}), frozenset(adj["9994"]), frozenset({"9994"}))

    # Deduplicate by unique notable set (e.g. Blizzard+Thunder+Unbound can connect via 29133 or 55611, identical +12% Ele)
    by_notables: dict[tuple[str, ...], list[str]] = {}
    for alloc in raw_allocs:
        n_key = tuple(sorted(alloc & notable_ids_all, key=int))
        cand_list = sorted(alloc, key=int)
        prev = by_notables.get(n_key)
        # Prefer canonical 29133 path when Blizzard + Thunder + Unbound are all allocated
        if prev is None or ("29133" in cand_list and "29133" not in prev):
            by_notables[n_key] = cand_list

    out: list[dict] = []
    for n_key in sorted(by_notables.keys()):
        asc_list = by_notables[n_key]
        ok, err = validate_ascendancy_tree(asc_list, max_points=max_points)
        if not ok:
            raise AssertionError(f"Enumerated invalid Invoker ascendancy {asc_list}: {err}")
        slugs = sorted(_INVOKER_ASC_SLUG.get(nid, nid) for nid in n_key)
        flags = {flag: (nid in n_key) for nid, flag in INVOKER_ASC_NOTABLE_FLAGS.items()}
        out.append(
            {
                "ascendancy": "invoker",
                "key": "asc_" + "_".join(slugs),
                "notable_ids": n_key,
                "notable_names": tuple(str(subgraph[nid].get("name", nid)) for nid in n_key),
                "asc_nodes": asc_list,
                "asc_overrides": flags,
                "use_ee": "52448" in n_key,
                "use_grace": "8143" in n_key,
            }
        )
    out.sort(key=lambda d: d["key"])
    return out


def _enumerate_monk_subgraph(
    asc_key: str,
    root_id: str,
    excluded_nodes: frozenset[str],
    flag_map: Mapping[str, str],
    slug_map: Mapping[str, str],
    *,
    num_notables: int = 4,
    max_points: int = 8,
    key_prefix: str = "asc_",
) -> list[dict]:
    subgraph: dict[str, dict] = {root_id: v10.RAW_NODES[root_id]}
    q: deque[str] = deque([root_id])
    while q:
        cur = q.popleft()
        raw = v10.RAW_NODES[cur]
        for nb in list(raw.get("out", ())) + list(raw.get("in", ())):
            snb = str(nb)
            if snb == v10.START_ID or snb in excluded_nodes or snb in subgraph:
                continue
            if snb in v10.RAW_NODES:
                subgraph[snb] = v10.RAW_NODES[snb]
                q.append(snb)
    adj: dict[str, list[str]] = {
        nid: sorted(
            {str(x) for x in (list(n.get("out", ())) + list(n.get("in", ()))) if str(x) in subgraph},
            key=int,
        )
        for nid, n in subgraph.items()
    }
    notable_ids_all = {nid for nid, n in subgraph.items() if n.get("isNotable")}
    target_size = 1 + max_points
    raw_allocs: list[frozenset[str]] = []

    def _dfs(cur_set: frozenset[str], frontier: frozenset[str], blocked: frozenset[str]) -> None:
        if len(cur_set) == target_size:
            if len(cur_set & notable_ids_all) == num_notables:
                raw_allocs.append(cur_set)
            return
        if not frontier:
            return
        rem = target_size - len(cur_set)
        if len(cur_set & notable_ids_all) + rem < num_notables:
            return
        nxt = min(frontier, key=int)
        new_set = cur_set | {nxt}
        new_front = (frontier - {nxt}) | (frozenset(adj[nxt]) - new_set - blocked)
        _dfs(new_set, new_front, blocked)
        _dfs(cur_set, frontier - {nxt}, blocked | {nxt})

    _dfs(frozenset({root_id}), frozenset(adj[root_id]), frozenset({root_id}))
    by_notables: dict[tuple[str, ...], list[str]] = {}
    for alloc in raw_allocs:
        n_key = tuple(sorted(alloc & notable_ids_all, key=int))
        by_notables.setdefault(n_key, sorted(alloc, key=int))
    out: list[dict] = []
    for n_key in sorted(by_notables.keys()):
        asc_list = by_notables[n_key]
        ok, err = validate_ascendancy_tree(asc_list, max_points=max_points)
        if not ok:
            raise AssertionError(f"Enumerated invalid {asc_key} ascendancy {asc_list}: {err}")
        slugs = sorted(slug_map.get(nid, nid) for nid in n_key)
        flags = {flag: (nid in n_key) for nid, flag in flag_map.items()}
        out.append(
            {
                "ascendancy": asc_key,
                "key": key_prefix + "_".join(slugs),
                "notable_ids": n_key,
                "notable_names": tuple(str(subgraph[nid].get("name", nid)) for nid in n_key),
                "asc_nodes": asc_list,
                "asc_overrides": flags,
                "use_ee": False,
                "use_grace": False,
            }
        )
    out.sort(key=lambda d: d["key"])
    return out


def enumerate_chayula_ascendancies(*, num_notables: int = 4, max_points: int = 8) -> list[dict]:
    """Enumerate all legal connected Acolyte of Chayula (Monk3) allocations, excluding Keeper of the Flame."""
    return _enumerate_monk_subgraph(
        "acolyte_of_chayula",
        "74",
        CHAYULA_EXCLUDED_STEALTH_NODES,
        CHAYULA_ASC_NOTABLE_FLAGS,
        _CHAYULA_ASC_SLUG,
        num_notables=num_notables,
        max_points=max_points,
        key_prefix="chayula_",
    )


def enumerate_martial_ascendancies(*, num_notables: int = 4, max_points: int = 8) -> list[dict]:
    """Enumerate all legal connected Martial Artist (Monk1) allocations, excluding Hollow Form."""
    return _enumerate_monk_subgraph(
        "martial_artist",
        "11495",
        MARTIAL_EXCLUDED_HOLLOW_FORM_NODES,
        MARTIAL_ASC_NOTABLE_FLAGS,
        _MARTIAL_ASC_SLUG,
        num_notables=num_notables,
        max_points=max_points,
        key_prefix="martial_",
    )


def enumerate_all_monk_ascendancies(
    *,
    num_notables: int = 4,
    max_points: int = 8,
    include_meta_spell_branch: bool = False,
) -> list[dict]:
    """Enumerate all legal Monk ascendancy allocations across Invoker, Acolyte of Chayula, and Martial Artist."""
    return (
        enumerate_invoker_ascendancies(
            num_notables=num_notables,
            max_points=max_points,
            include_meta_spell_branch=include_meta_spell_branch,
        )
        + enumerate_chayula_ascendancies(num_notables=num_notables, max_points=max_points)
        + enumerate_martial_ascendancies(num_notables=num_notables, max_points=max_points)
    )


def _asc_nodes_for_chayula(flags: Mapping[str, object]) -> list[str]:
    nodes = ["74"]
    if flags.get("chayula_waking_dream"):
        nodes.extend(["1347", "50098"])
    if flags.get("chayula_lucid_dreaming"):
        nodes.extend(["11771", "52395"])
    if flags.get("chayula_threads_of_chaos"):
        nodes.extend(["47344", "3781"])
    if flags.get("chayula_herald_of_dreamer"):
        nodes.extend(["32771", "34817"])
    if flags.get("chayula_gift"):
        nodes.extend(["24475", "59759"])
    if flags.get("chayula_archon"):
        nodes.extend(["60251", "34567"])
    if flags.get("chayula_sap_of_nightmares"):
        nodes.extend(["36788", "25781"])
    if flags.get("chayula_grasp_of_void"):
        nodes.extend(["25885", "31116"])
    if flags.get("chayula_order_of_keepers"):
        nodes.extend(["17923", "18826"])
    if flags.get("chayula_shared_teachings"):
        nodes.extend(["25779", "41076"])
    return sorted(dict.fromkeys(nodes), key=int)


def _asc_nodes_for_martial(flags: Mapping[str, object]) -> list[str]:
    nodes = ["11495"]
    if flags.get("martial_stonefist"):
        nodes.extend(["52295", "39595"])
    if flags.get("martial_runic_meridians"):
        nodes.extend(["20437", "39552"])
    if flags.get("martial_hollow_focus"):
        nodes.extend(["34081", "19370"])
    if flags.get("martial_hollow_resonance"):
        nodes.extend(["57449", "17356"])
    if flags.get("martial_mountain"):
        nodes.extend(["37604", "51546"])
    if flags.get("martial_adept"):
        nodes.extend(["53280", "41751"])
    if flags.get("martial_master"):
        nodes.extend(["65228", "61586"])
    if flags.get("martial_hollow_form"):
        nodes.extend(["36643", "1739"])
    return sorted(dict.fromkeys(nodes), key=int)


def _asc_nodes_for_flags(
    *,
    use_blizzard: bool,
    use_thunder: bool,
    use_unbound: bool,
    use_sunder: bool,
    use_ee: bool,
    use_grace: bool,
    use_protect: bool,
    use_meditate: bool,
    use_soul_springs: bool = False,
) -> list[str]:
    nodes = ["9994"]
    if use_blizzard:
        nodes.extend(["25434", "23587"])
    if use_thunder:
        nodes.extend(["17268", "7621"])
    if use_unbound:
        # 64031 connects via 29133 from Blizzard (23587) or via 55611 from Thunder (7621)
        nodes.extend(["55611", "64031"] if (use_thunder and not use_blizzard) else ["29133", "64031"])
    if use_sunder:
        nodes.extend(["44357", "63713"])
    if use_ee:
        nodes.extend(["57181", "52448"])
    if use_grace:
        nodes.extend(["23415", "8143"])
    if use_protect:
        nodes.extend(["16100", "65173"])
    if use_meditate:
        nodes.extend(["27686", "12876"])
    if use_soul_springs:
        nodes.extend(["13065", "63236"])
    return nodes


# Open Fair Ascendancy Competition: ALL legal 4-notable Invoker Ascendancy combos compete freely!
V7_VARIANTS: dict[str, dict] = {
    "v6_baseline": {
        "label": "Invoker (Blizzard + Sunder + EE + Grace | Rare Garb)",
        "body_mode": "rare_garb",
        "helm_mode": "rare_tiara",
        "use_blizzard": True,
        "use_unbound": False,
        "use_ee": True,
        "use_thunder": False,
        "use_sunder": True,
        "use_grace": True,
        "use_protect": False,
        "use_meditate_chase": False,
        "shroud_1charge": False,
        "uses_her_decl": False,
        "uses_cloak": True,
        "uses_clarity2": True,
        "weapon_style": "phys",
    },
    "v7_thunder_early": {
        "label": "Invoker Early (Blizzard + Sunder + Thunder + Grace)",
        "body_mode": "rare_garb",
        "helm_mode": "rare_tiara",
        "use_blizzard": True,
        "use_unbound": False,
        "use_ee": False,
        "use_thunder": True,
        "use_sunder": True,
        "use_grace": True,
        "use_protect": False,
        "use_meditate_chase": False,
        "shroud_1charge": True,
        "uses_her_decl": False,
        "uses_cloak": False,
        "uses_clarity2": True,
        "weapon_style": "phys",
    },
    "v7_unbound_garb": {
        "label": "Invoker Phys (Blizzard + Unbound + Sunder/Meditate + Grace)",
        "body_mode": "rare_garb",
        "helm_mode": "rare_tiara",
        "use_blizzard": True,
        "use_unbound": True,
        "use_ee": False,
        "use_thunder": False,
        "use_sunder": True,
        "use_grace": True,
        "use_protect": False,
        "use_meditate_chase": True,
        "shroud_1charge": True,
        "uses_her_decl": True,
        "uses_cloak": False,
        "uses_clarity2": True,
        "weapon_style": "phys",
    },
    "v8_ele_early": {
        "label": "Invoker Early Triple-Ele (Blizzard + Sunder + Thunder + Grace)",
        "body_mode": "rare_garb",
        "helm_mode": "rare_tiara",
        "use_blizzard": True,
        "use_unbound": False,
        "use_ee": False,
        "use_thunder": True,
        "use_sunder": True,
        "use_grace": True,
        "use_protect": False,
        "use_meditate_chase": False,
        "shroud_1charge": True,
        "uses_her_decl": False,
        "uses_cloak": False,
        "uses_clarity2": True,
        "weapon_style": "triple_ele",
    },
    "v8_ele_honed": {
        "label": "Invoker Triple-Ele (Blizzard + Sunder + Unbound + Grace)",
        "body_mode": "rare_garb",
        "helm_mode": "rare_tiara",
        "use_blizzard": True,
        "use_unbound": True,
        "use_ee": False,
        "use_thunder": False,
        "use_sunder": True,
        "use_grace": True,
        "use_protect": False,
        "use_meditate_chase": False,
        "shroud_1charge": True,
        "uses_her_decl": True,
        "uses_cloak": False,
        "uses_clarity2": True,
        "weapon_style": "triple_ele",
    },
    # PoE2 1.0 Open Competition Presets — EVERY preset is 100% connected & <=8 pts (`tree-1.0.0.json`!)
    # Note: `52448 (...and Scatter Them to the Winds)` strictly requires `63713 (Sunder my Enemies)`.
    "v10_ee_unbound": {
        "label": "Invoker 1.0 Triple-Ele (Blizzard + Unbound + Sunder + EE | Solar Amulet)",
        "body_mode": "rare_garb",
        "helm_mode": "rare_tiara",
        "use_blizzard": True,
        "use_unbound": True,
        "use_ee": True,
        "use_thunder": False,
        "use_sunder": True,
        "use_grace": False,
        "use_protect": False,
        "use_meditate": False,
        "use_meditate_chase": False,
        "use_solar_amulet": True,
        "shroud_1charge": True,
        "uses_her_decl": False,
        "uses_cloak": False,
        "uses_clarity2": False,
        "weapon_style": "triple_ele",
    },
    "v10_ee_sunder": {
        "label": "Invoker 1.0 Triple-Ele (Blizzard + Sunder + EE + Grace)",
        "body_mode": "rare_garb",
        "helm_mode": "rare_tiara",
        "use_blizzard": True,
        "use_unbound": False,
        "use_ee": True,
        "use_thunder": False,
        "use_sunder": True,
        "use_grace": True,
        "use_protect": False,
        "use_meditate": False,
        "use_meditate_chase": False,
        "shroud_1charge": True,
        "uses_her_decl": True,
        "uses_cloak": False,
        "uses_clarity2": True,
        "weapon_style": "triple_ele",
    },
    "v10_ee_protect": {
        "label": "Invoker 1.0 Triple-Ele (Sunder + EE + Grace + Protect)",
        "body_mode": "rare_garb",
        "helm_mode": "rare_tiara",
        "use_blizzard": False,
        "use_unbound": False,
        "use_ee": True,
        "use_thunder": False,
        "use_sunder": True,
        "use_grace": True,
        "use_protect": True,
        "use_meditate": False,
        "use_meditate_chase": False,
        "shroud_1charge": True,
        "uses_her_decl": True,
        "uses_cloak": False,
        "uses_clarity2": True,
        "weapon_style": "triple_ele",
    },
    "v10_protect_unbound": {
        "label": "Invoker 1.0 Triple-Ele (Blizzard + Unbound + Grace + Protect)",
        "body_mode": "rare_garb",
        "helm_mode": "rare_tiara",
        "use_blizzard": True,
        "use_unbound": True,
        "use_ee": False,
        "use_thunder": False,
        "use_sunder": False,
        "use_grace": True,
        "use_protect": True,
        "use_meditate": False,
        "use_meditate_chase": False,
        "shroud_1charge": True,
        "uses_her_decl": True,
        "uses_cloak": False,
        "uses_clarity2": True,
        "weapon_style": "triple_ele",
    },
    "v10_thunder_ee": {
        "label": "Invoker 1.0 Triple-Ele (Thunder + Sunder + EE + Grace)",
        "body_mode": "rare_garb",
        "helm_mode": "rare_tiara",
        "use_blizzard": False,
        "use_unbound": False,
        "use_ee": True,
        "use_thunder": True,
        "use_sunder": True,
        "use_grace": True,
        "use_protect": False,
        "use_meditate": False,
        "use_meditate_chase": False,
        "shroud_1charge": True,
        "uses_her_decl": True,
        "uses_cloak": False,
        "uses_clarity2": True,
        "weapon_style": "triple_ele",
    },
    "v10_ee_meditate": {
        "label": "Invoker 1.0 Triple-Ele (Sunder + EE + Meditate + Grace)",
        "body_mode": "rare_garb",
        "helm_mode": "rare_tiara",
        "use_blizzard": False,
        "use_unbound": False,
        "use_ee": True,
        "use_thunder": False,
        "use_sunder": True,
        "use_grace": True,
        "use_protect": False,
        "use_meditate": True,
        "use_meditate_chase": False,
        "shroud_1charge": True,
        "uses_her_decl": True,
        "uses_cloak": False,
        "uses_clarity2": True,
        "weapon_style": "triple_ele",
    },
    "v10_blizz_protect_sunder": {
        "label": "Invoker 1.0 Triple-Ele (Blizzard + Sunder + Grace + Protect)",
        "body_mode": "rare_garb",
        "helm_mode": "rare_tiara",
        "use_blizzard": True,
        "use_unbound": False,
        "use_ee": False,
        "use_thunder": False,
        "use_sunder": True,
        "use_grace": True,
        "use_protect": True,
        "use_meditate": False,
        "use_meditate_chase": False,
        "shroud_1charge": True,
        "uses_her_decl": True,
        "uses_cloak": False,
        "uses_clarity2": True,
        "weapon_style": "triple_ele",
    },
    "v10_thunder_unbound_grace": {
        "label": "Invoker 1.0 Triple-Ele (Thunder + Unbound + Sunder + Grace)",
        "body_mode": "rare_garb",
        "helm_mode": "rare_tiara",
        "use_blizzard": False,
        "use_unbound": True,
        "use_ee": False,
        "use_thunder": True,
        "use_sunder": True,
        "use_grace": True,
        "use_protect": False,
        "use_meditate": False,
        "use_meditate_chase": False,
        "shroud_1charge": True,
        "uses_her_decl": True,
        "uses_cloak": False,
        "uses_clarity2": True,
        "weapon_style": "triple_ele",
    },
}

# Verified PoE2 1.0 Support Profiles for Shadow Assault
V7_SUPPORT_PROFILES: dict[str, dict] = {
    "early_eff2_cc2_coldatt_rapid2": {
        "label": "Eff2 + CC2 + ColdAtt + Rapid2 (Early 4-Sup)",
        "supports": ["Efficiency II", "Close Combat II", "Cold Attunement", "Rapid Attacks II"],
        "cost_mult": 0.60 * 1.20,
        "eff2": True,
        "cc2": True,
        "vorana": False,
        "ea2": False,
        "cold_att": True,
        "rigwald2": False,
        "rapid2": True,
        "rakiata": False,
        "ice_bite2": False,
        "red": 1,
        "green": 2,
        "blue": 1,
        "tiers": ("early",),
    },
    "early_eff2_cc2_coldatt_ea2_rapid2": {
        "label": "Eff2 + CC2 + ColdAtt + EleArm2 + Rapid2 (Early/Mid 5-Sup)",
        "supports": [
            "Efficiency II",
            "Close Combat II",
            "Cold Attunement",
            "Elemental Armament II",
            "Rapid Attacks II",
        ],
        "cost_mult": 0.60 * 1.20 * 1.20,
        "eff2": True,
        "cc2": True,
        "vorana": False,
        "ea2": True,
        "cold_att": True,
        "rigwald2": False,
        "rapid2": True,
        "rakiata": False,
        "ice_bite2": False,
        "red": 2,
        "green": 2,
        "blue": 1,
        "tiers": ("early", "mid"),
    },
    "late_eff2_cc2_vorana_coldatt_ea2": {
        "label": "Eff2 + CC2 + Vorana + ColdAtt + EleArm2 (Late Safe Mana)",
        "supports": ["Efficiency II", "Close Combat II", "Vorana's Siege", "Cold Attunement", "Elemental Armament II"],
        "cost_mult": 0.60 * 1.20 * 1.20,
        "eff2": True,
        "cc2": True,
        "vorana": True,
        "ea2": True,
        "cold_att": True,
        "rigwald2": False,
        "rapid2": False,
        "rakiata": False,
        "ice_bite2": False,
        "red": 2,
        "green": 1,
        "blue": 1,
        "tiers": ("late",),
    },
    "late_cc2_vorana_coldatt_ea2_rapid2": {
        "label": "CC2 + Vorana + ColdAtt + EleArm2 + Rapid2 (Late No-Eff2)",
        "supports": [
            "Close Combat II",
            "Vorana's Siege",
            "Cold Attunement",
            "Elemental Armament II",
            "Rapid Attacks II",
        ],
        "cost_mult": 1.20 * 1.20,
        "eff2": False,
        "cc2": True,
        "vorana": True,
        "ea2": True,
        "cold_att": True,
        "rigwald2": False,
        "rapid2": True,
        "rakiata": False,
        "ice_bite2": False,
        "red": 1,
        "green": 2,
        "blue": 1,
        "tiers": ("late",),
    },
    "chase_v6_eff2_cc2_vorana_ea2_rigwald2": {
        "label": "Eff2 + CC2 + Vorana + EleArm2 + Rigwald(WS2)",
        "supports": [
            "Efficiency II",
            "Close Combat II",
            "Vorana's Siege",
            "Elemental Armament II",
            "Rigwald's Ferocity",
        ],
        "cost_mult": 0.60 * 1.20 * 1.20,
        "eff2": True,
        "cc2": True,
        "vorana": True,
        "ea2": True,
        "cold_att": False,
        "rigwald2": True,
        "rapid2": False,
        "rakiata": False,
        "ice_bite2": False,
        "red": 2,
        "green": 2,
        "blue": 0,
        "tiers": ("chase",),
    },
    "chase_rakiata_eff2_cc2_vorana_rigwald2": {
        "label": "Rakiata + Eff2 + CC2 + Vorana + Rigwald(WS2)",
        "supports": ["Rakiata's Flow", "Efficiency II", "Close Combat II", "Vorana's Siege", "Rigwald's Ferocity"],
        "cost_mult": 1.20 * 0.60 * 1.20,
        "eff2": True,
        "cc2": True,
        "vorana": True,
        "ea2": False,
        "cold_att": False,
        "rigwald2": True,
        "rapid2": False,
        "rakiata": True,
        "ice_bite2": False,
        "red": 1,
        "green": 3,
        "blue": 0,
        "tiers": ("chase",),
    },
    "chase_rakiata_cc2_vorana_rigwald2_coldatt": {
        "label": "Rakiata + CC2 + Vorana + Rigwald(WS2) + ColdAtt",
        "supports": ["Rakiata's Flow", "Close Combat II", "Vorana's Siege", "Rigwald's Ferocity", "Cold Attunement"],
        "cost_mult": 1.20 * 1.20,
        "eff2": False,
        "cc2": True,
        "vorana": True,
        "ea2": False,
        "cold_att": True,
        "rigwald2": True,
        "rapid2": False,
        "rakiata": True,
        "ice_bite2": False,
        "red": 0,
        "green": 3,
        "blue": 1,
        "tiers": ("chase",),
    },
    "v8_eff2_cc2_ea2_rapid2_ib2": {
        "label": "Eff2 + CC2 + EleArm2 + Rapid2 + IceBite2 (Early/Mid Triple-Ele)",
        "supports": ["Efficiency II", "Close Combat II", "Elemental Armament II", "Rapid Attacks II", "Ice Bite II"],
        "cost_mult": 0.60 * 1.20 * 1.20,
        "eff2": True,
        "cc2": True,
        "vorana": False,
        "ea2": True,
        "cold_att": False,
        "rigwald2": False,
        "rapid2": True,
        "rakiata": False,
        "ice_bite2": True,
        "red": 2,
        "green": 2,
        "blue": 1,
        "tiers": ("early", "mid"),
    },
    "v8_late_eff2_cc2_vorana_ea2_rapid2": {
        "label": "Eff2 + CC2 + Vorana + EleArm2 + Rapid2 (Late Safe Mana)",
        "supports": ["Efficiency II", "Close Combat II", "Vorana's Siege", "Elemental Armament II", "Rapid Attacks II"],
        "cost_mult": 0.60 * 1.20 * 1.20,
        "eff2": True,
        "cc2": True,
        "vorana": True,
        "ea2": True,
        "cold_att": False,
        "rigwald2": False,
        "rapid2": True,
        "rakiata": False,
        "ice_bite2": False,
        "red": 2,
        "green": 2,
        "blue": 0,
        "tiers": ("late", "chase"),
    },
    "v8_late_eff2_cc2_vorana_ea2_ib2": {
        "label": "Eff2 + CC2 + Vorana + EleArm2 + IceBite2 (Late Safe Mana IB2)",
        "supports": ["Efficiency II", "Close Combat II", "Vorana's Siege", "Elemental Armament II", "Ice Bite II"],
        "cost_mult": 0.60 * 1.20 * 1.20,
        "eff2": True,
        "cc2": True,
        "vorana": True,
        "ea2": True,
        "cold_att": False,
        "rigwald2": False,
        "rapid2": False,
        "rakiata": False,
        "ice_bite2": True,
        "red": 2,
        "green": 1,
        "blue": 1,
        "tiers": ("late", "chase"),
    },
    "v8_late_cc2_vorana_ea2_rapid2_ib2": {
        "label": "CC2 + Vorana + EleArm2 + Rapid2 + IceBite2 (Late/Chase 5-Dmg)",
        "supports": ["Close Combat II", "Vorana's Siege", "Elemental Armament II", "Rapid Attacks II", "Ice Bite II"],
        "cost_mult": 1.20 * 1.20,
        "eff2": False,
        "cc2": True,
        "vorana": True,
        "ea2": True,
        "cold_att": False,
        "rigwald2": False,
        "rapid2": True,
        "rakiata": False,
        "ice_bite2": True,
        "red": 1,
        "green": 2,
        "blue": 1,
        "tiers": ("late", "chase"),
    },
    "v8_chase_eff2_cc2_vorana_ea2_rig2": {
        "label": "Eff2 + CC2 + Vorana + EleArm2 + Rigwald(WS2) (Chase Safe Mana)",
        "supports": [
            "Efficiency II",
            "Close Combat II",
            "Vorana's Siege",
            "Elemental Armament II",
            "Rigwald's Ferocity",
        ],
        "cost_mult": 0.60 * 1.20 * 1.20,
        "eff2": True,
        "cc2": True,
        "vorana": True,
        "ea2": True,
        "cold_att": False,
        "rigwald2": True,
        "rapid2": False,
        "rakiata": False,
        "ice_bite2": False,
        "red": 2,
        "green": 2,
        "blue": 0,
        "tiers": ("chase",),
    },
    "v8_chase_cc2_vorana_ea2_rig2_ib2": {
        "label": "CC2 + Vorana + EleArm2 + Rigwald(WS2) + IceBite2 (Chase 5-Dmg)",
        "supports": ["Close Combat II", "Vorana's Siege", "Elemental Armament II", "Rigwald's Ferocity", "Ice Bite II"],
        "cost_mult": 1.20 * 1.20,
        "eff2": False,
        "cc2": True,
        "vorana": True,
        "ea2": True,
        "cold_att": False,
        "rigwald2": True,
        "rapid2": False,
        "rakiata": False,
        "ice_bite2": True,
        "red": 1,
        "green": 2,
        "blue": 1,
        "tiers": ("chase",),
    },
    # --- Expanded PoE2 1.0 Support Search Space (Priority 1 GGPK verified) ---
    "v10_early_eff2_cc2_ea2_cresc2_ib2": {
        "label": "Eff2 + CC2 + EleArm2 + Crescendo2 + IceBite2 (Early/Mid)",
        "supports": ["Efficiency II", "Close Combat II", "Elemental Armament II", "Crescendo II", "Ice Bite II"],
        "cost_mult": 0.60 * 1.20 * 1.20 * 1.20,
        "eff2": True,
        "cc2": True,
        "vorana": False,
        "ea2": True,
        "cold_att": False,
        "rigwald2": False,
        "rapid2": False,
        "rakiata": False,
        "ice_bite2": True,
        "crescendo2": True,
        "red": 2,
        "green": 1,
        "blue": 2,
        "tiers": ("early", "mid"),
    },
    "v10_early_eff2_cc2_ea2_over2_ib2": {
        "label": "Eff2 + CC2 + EleArm2 + Overabundance2 + IceBite2 (Early/Mid)",
        "supports": ["Efficiency II", "Close Combat II", "Elemental Armament II", "Overabundance II", "Ice Bite II"],
        "cost_mult": 0.60 * 1.20 * 1.20,
        "eff2": True,
        "cc2": True,
        "vorana": False,
        "ea2": True,
        "cold_att": False,
        "rigwald2": False,
        "rapid2": False,
        "rakiata": False,
        "ice_bite2": True,
        "overabundance2": True,
        "red": 2,
        "green": 2,
        "blue": 1,
        "tiers": ("early", "mid"),
    },
    "v10_early_eff2_cc2_ea2_elefoc_cresc2": {
        "label": "Eff2 + CC2 + EleArm2 + EleFocus + Crescendo2 (Early/Mid)",
        "supports": ["Efficiency II", "Close Combat II", "Elemental Armament II", "Elemental Focus", "Crescendo II"],
        "cost_mult": 0.60 * 1.20 * 1.20 * 1.20,
        "eff2": True,
        "cc2": True,
        "vorana": False,
        "ea2": True,
        "cold_att": False,
        "rigwald2": False,
        "rapid2": False,
        "rakiata": False,
        "ice_bite2": False,
        "crescendo2": True,
        "ele_focus": True,
        "red": 2,
        "green": 1,
        "blue": 2,
        "tiers": ("early", "mid"),
    },
    "v10_early_eff2_cc2_ea2_supcrit_cresc2": {
        "label": "Eff2 + CC2 + EleArm2 + Supercritical + Crescendo2 (Early/Mid)",
        "supports": ["Efficiency II", "Close Combat II", "Elemental Armament II", "Supercritical", "Crescendo II"],
        "cost_mult": 0.60 * 1.20 * 1.20 * 1.20,
        "eff2": True,
        "cc2": True,
        "vorana": False,
        "ea2": True,
        "cold_att": False,
        "rigwald2": False,
        "rapid2": False,
        "rakiata": False,
        "ice_bite2": False,
        "crescendo2": True,
        "supercritical": True,
        "red": 2,
        "green": 1,
        "blue": 2,
        "tiers": ("early", "mid"),
    },
    "v10_early_eff2_cc2_ea2_over2_cresc2": {
        "label": "Eff2 + CC2 + EleArm2 + Overabundance2 + Crescendo2 (Early/Mid)",
        "supports": ["Efficiency II", "Close Combat II", "Elemental Armament II", "Overabundance II", "Crescendo II"],
        "cost_mult": 0.60 * 1.20 * 1.20 * 1.20,
        "eff2": True,
        "cc2": True,
        "vorana": False,
        "ea2": True,
        "cold_att": False,
        "rigwald2": False,
        "rapid2": False,
        "rakiata": False,
        "ice_bite2": False,
        "overabundance2": True,
        "crescendo2": True,
        "red": 2,
        "green": 2,
        "blue": 1,
        "tiers": ("early", "mid"),
    },
    "v10_late_eff2_cc2_vorana_ea2_cresc2": {
        "label": "Eff2 + CC2 + Vorana + EleArm2 + Crescendo2 (Late/Chase)",
        "supports": ["Efficiency II", "Close Combat II", "Vorana's Siege", "Elemental Armament II", "Crescendo II"],
        "cost_mult": 0.60 * 1.20 * 1.20 * 1.20,
        "eff2": True,
        "cc2": True,
        "vorana": True,
        "ea2": True,
        "cold_att": False,
        "rigwald2": False,
        "rapid2": False,
        "rakiata": False,
        "ice_bite2": False,
        "crescendo2": True,
        "red": 2,
        "green": 1,
        "blue": 1,
        "tiers": ("late", "chase"),
    },
    "v10_late_eff2_cc2_vorana_ea2_over2": {
        "label": "Eff2 + CC2 + Vorana + EleArm2 + Overabundance2 (Late/Chase)",
        "supports": ["Efficiency II", "Close Combat II", "Vorana's Siege", "Elemental Armament II", "Overabundance II"],
        "cost_mult": 0.60 * 1.20 * 1.20,
        "eff2": True,
        "cc2": True,
        "vorana": True,
        "ea2": True,
        "cold_att": False,
        "rigwald2": False,
        "rapid2": False,
        "rakiata": False,
        "ice_bite2": False,
        "overabundance2": True,
        "red": 2,
        "green": 2,
        "blue": 0,
        "tiers": ("late", "chase"),
    },
    "v10_late_eff2_cc2_vorana_ea2_elefoc": {
        "label": "Eff2 + CC2 + Vorana + EleArm2 + EleFocus (Late/Chase)",
        "supports": ["Efficiency II", "Close Combat II", "Vorana's Siege", "Elemental Armament II", "Elemental Focus"],
        "cost_mult": 0.60 * 1.20 * 1.20,
        "eff2": True,
        "cc2": True,
        "vorana": True,
        "ea2": True,
        "cold_att": False,
        "rigwald2": False,
        "rapid2": False,
        "rakiata": False,
        "ice_bite2": False,
        "ele_focus": True,
        "red": 2,
        "green": 1,
        "blue": 1,
        "tiers": ("late", "chase"),
    },
    "v10_late_eff2_cc2_vorana_ea2_supcrit": {
        "label": "Eff2 + CC2 + Vorana + EleArm2 + Supercritical (Late/Chase)",
        "supports": ["Efficiency II", "Close Combat II", "Vorana's Siege", "Elemental Armament II", "Supercritical"],
        "cost_mult": 0.60 * 1.20 * 1.20,
        "eff2": True,
        "cc2": True,
        "vorana": True,
        "ea2": True,
        "cold_att": False,
        "rigwald2": False,
        "rapid2": False,
        "rakiata": False,
        "ice_bite2": False,
        "supercritical": True,
        "red": 2,
        "green": 1,
        "blue": 1,
        "tiers": ("late", "chase"),
    },
    "v10_late_eff2_cc2_vorana_confl_cresc2": {
        "label": "Eff2 + CC2 + Vorana + EleConfluence + Crescendo2 (Late/Chase)",
        # Actual PoE2 1.0 Support Gem name (`Gems.lua:12233`, `SupportGemPrimalArmamentThree`, `is_support=True`),
        # NOT active Spirit skill `Elemental Conflux` (`is_support=False`)!
        "supports": ["Efficiency II", "Close Combat II", "Vorana's Siege", "Elemental Confluence", "Crescendo II"],
        "cost_mult": 0.60 * 1.20 * 1.20 * 1.20,
        "eff2": True,
        "cc2": True,
        "vorana": True,
        "ea2": False,
        "ele_confluence": True,
        "cold_att": False,
        "rigwald2": False,
        "rapid2": False,
        "rakiata": False,
        "ice_bite2": False,
        "crescendo2": True,
        "red": 2,
        "green": 1,
        "blue": 1,
        "tiers": ("late", "chase"),
    },
    "v10_late_eff2_cc2_vorana_ea2_darktort": {
        "label": "Eff2 + CC2 + Vorana + EleArm2 + DarkTorture (Late/Chase)",
        "supports": ["Efficiency II", "Close Combat II", "Vorana's Siege", "Elemental Armament II", "Dark Torture"],
        "cost_mult": 0.60 * 1.20 * 1.20,
        "eff2": True,
        "cc2": True,
        "vorana": True,
        "ea2": True,
        "cold_att": False,
        "rigwald2": False,
        "rapid2": False,
        "rakiata": False,
        "ice_bite2": False,
        "dark_torture": True,
        "red": 2,
        "green": 2,
        "blue": 0,
        "tiers": ("late", "chase"),
    },
    "v10_late_eff2_cc2_vorana_ea2_anccresc": {
        "label": "Eff2 + CC2 + Vorana + EleArm2 + AncestralCrescendo (Late/Chase)",
        "supports": [
            "Efficiency II",
            "Close Combat II",
            "Vorana's Siege",
            "Elemental Armament II",
            "Ancestral Crescendo",
        ],
        "cost_mult": 0.60 * 1.20 * 1.20 * 1.20,
        "eff2": True,
        "cc2": True,
        "vorana": True,
        "ea2": True,
        "cold_att": False,
        "rigwald2": False,
        "rapid2": False,
        "rakiata": False,
        "ice_bite2": False,
        "ancestral_crescendo": True,
        "red": 2,
        "green": 1,
        "blue": 1,
        "tiers": ("late", "chase"),
    },
    "v10_late_cc2_vorana_ea2_over2_cresc2": {
        "label": "CC2 + Vorana + EleArm2 + Overabundance2 + Crescendo2 (Late/Chase 5-Dmg)",
        "supports": ["Close Combat II", "Vorana's Siege", "Elemental Armament II", "Overabundance II", "Crescendo II"],
        "cost_mult": 1.20 * 1.20 * 1.20,
        "eff2": False,
        "cc2": True,
        "vorana": True,
        "ea2": True,
        "cold_att": False,
        "rigwald2": False,
        "rapid2": False,
        "rakiata": False,
        "ice_bite2": False,
        "overabundance2": True,
        "crescendo2": True,
        "red": 1,
        "green": 2,
        "blue": 1,
        "tiers": ("late", "chase"),
    },
    "v10_chase_eff2_cc2_vorana_rig2_cresc2": {
        "label": "Eff2 + CC2 + Vorana + Rigwald(WS2) + Crescendo2 (Chase)",
        "supports": ["Efficiency II", "Close Combat II", "Vorana's Siege", "Rigwald's Ferocity", "Crescendo II"],
        "cost_mult": 0.60 * 1.20 * 1.20,
        "eff2": True,
        "cc2": True,
        "vorana": True,
        "ea2": False,
        "cold_att": False,
        "rigwald2": True,
        "rapid2": False,
        "rakiata": False,
        "ice_bite2": False,
        "crescendo2": True,
        "red": 1,
        "green": 2,
        "blue": 1,
        "tiers": ("chase",),
    },
    "v10_chase_eff2_cc2_vorana_rig2_over2": {
        "label": "Eff2 + CC2 + Vorana + Rigwald(WS2) + Overabundance2 (Chase)",
        "supports": ["Efficiency II", "Close Combat II", "Vorana's Siege", "Rigwald's Ferocity", "Overabundance II"],
        "cost_mult": 0.60 * 1.20,
        "eff2": True,
        "cc2": True,
        "vorana": True,
        "ea2": False,
        "cold_att": False,
        "rigwald2": True,
        "rapid2": False,
        "rakiata": False,
        "ice_bite2": False,
        "overabundance2": True,
        "red": 1,
        "green": 3,
        "blue": 0,
        "tiers": ("chase",),
    },
    "v10_chase_cc2_vorana_ea2_rig2_cresc2": {
        "label": "CC2 + Vorana + EleArm2 + Rigwald(WS2) + Crescendo2 (Chase 5-Dmg)",
        "supports": [
            "Close Combat II",
            "Vorana's Siege",
            "Elemental Armament II",
            "Rigwald's Ferocity",
            "Crescendo II",
        ],
        "cost_mult": 1.20 * 1.20 * 1.20,
        "eff2": False,
        "cc2": True,
        "vorana": True,
        "ea2": True,
        "cold_att": False,
        "rigwald2": True,
        "rapid2": False,
        "rakiata": False,
        "ice_bite2": False,
        "crescendo2": True,
        "red": 1,
        "green": 2,
        "blue": 1,
        "tiers": ("chase",),
    },
    "v10_chase_cc2_vorana_ea2_rig2_over2": {
        "label": "CC2 + Vorana + EleArm2 + Rigwald(WS2) + Overabundance2 (Chase 5-Dmg)",
        "supports": [
            "Close Combat II",
            "Vorana's Siege",
            "Elemental Armament II",
            "Rigwald's Ferocity",
            "Overabundance II",
        ],
        "cost_mult": 1.20 * 1.20,
        "eff2": False,
        "cc2": True,
        "vorana": True,
        "ea2": True,
        "cold_att": False,
        "rigwald2": True,
        "rapid2": False,
        "rakiata": False,
        "ice_bite2": False,
        "overabundance2": True,
        "red": 1,
        "green": 3,
        "blue": 0,
        "tiers": ("chase",),
    },
    "v10_chase_cc2_vorana_rig2_over2_cresc2": {
        "label": "CC2 + Vorana + Rigwald(WS2) + Overabundance2 + Crescendo2 (Chase 5-Dmg)",
        "supports": ["Close Combat II", "Vorana's Siege", "Rigwald's Ferocity", "Overabundance II", "Crescendo II"],
        "cost_mult": 1.20 * 1.20,
        "eff2": False,
        "cc2": True,
        "vorana": True,
        "ea2": False,
        "cold_att": False,
        "rigwald2": True,
        "rapid2": False,
        "rakiata": False,
        "ice_bite2": False,
        "overabundance2": True,
        "crescendo2": True,
        "red": 0,
        "green": 3,
        "blue": 1,
        "tiers": ("chase",),
    },
    "v10_chase_cc2_vorana_ea2_rig2_supcrit": {
        "label": "CC2 + Vorana + EleArm2 + Rigwald(WS2) + Supercritical (Chase 5-Dmg)",
        "supports": [
            "Close Combat II",
            "Vorana's Siege",
            "Elemental Armament II",
            "Rigwald's Ferocity",
            "Supercritical",
        ],
        "cost_mult": 1.20 * 1.20,
        "eff2": False,
        "cc2": True,
        "vorana": True,
        "ea2": True,
        "cold_att": False,
        "rigwald2": True,
        "rapid2": False,
        "rakiata": False,
        "ice_bite2": False,
        "supercritical": True,
        "red": 1,
        "green": 2,
        "blue": 1,
        "tiers": ("chase",),
    },
    "v10_chase_cc2_vorana_ea2_rig2_elefoc": {
        "label": "CC2 + Vorana + EleArm2 + Rigwald(WS2) + EleFocus (Chase 5-Dmg)",
        "supports": [
            "Close Combat II",
            "Vorana's Siege",
            "Elemental Armament II",
            "Rigwald's Ferocity",
            "Elemental Focus",
        ],
        "cost_mult": 1.20 * 1.20,
        "eff2": False,
        "cc2": True,
        "vorana": True,
        "ea2": True,
        "cold_att": False,
        "rigwald2": True,
        "rapid2": False,
        "rakiata": False,
        "ice_bite2": False,
        "ele_focus": True,
        "red": 1,
        "green": 2,
        "blue": 1,
        "tiers": ("chase",),
    },
}


# Priority-1 PoE2DB-verified Shadow Assault support catalog (`data/poe2db_1.0/Shadow_Assault.txt`,
# `PoB2 Data/Skills/sup_*.lua`). Note: Rage-generating supports (`Rage I-III`, `Inner Rage`) are
# intentionally excluded because PoE2 1.0 `Keywords.txt` specifies "Rage and Darkness fight for control
# of your emotions" — gaining Rage empties Darkness and breaks Eclipse/Ambush scaling.
# Volatile Shades explosion Attack Damage (% of base) by level (`data/poe2db_1.0/Volatile_Shades.txt:20,37-118`,
# live `poe2db.tw/us/Volatile_Shades`): "This Skill will copy the Level of the Gem it is Socketed in" -> each
# explosion uses the level of the Shade's CREATOR skill gem (Shroud vs Shadow Assault).
VOLATILE_SHADES_AD_PCT: dict[int, int] = {
    1: 60, 2: 66, 3: 73, 4: 80, 5: 87, 6: 94, 7: 102, 8: 109, 9: 116, 10: 123,
    11: 131, 12: 140, 13: 149, 14: 160, 15: 171, 16: 183, 17: 197, 18: 211, 19: 227, 20: 245,
    21: 264, 22: 284, 23: 306, 24: 330, 25: 355, 26: 383, 27: 413, 28: 444, 29: 479, 30: 516,
    31: 556, 32: 599, 33: 645, 34: 695, 35: 748, 36: 806, 37: 869, 38: 936, 39: 1008, 40: 1086,
}  # fmt: skip


def volatile_shades_ad_mult(creator_gem_lv: int) -> float:
    """Volatile Shades explosion Attack Damage multiplier for a Shade created by a Lv`creator_gem_lv` skill gem."""
    return VOLATILE_SHADES_AD_PCT[max(1, min(40, int(creator_gem_lv)))] / 100.0


# Minimum measured on-pack Volatile Shades explosions across the 8 measured standard+spread packs (>= 0.5/pack),
# requiring procs on BOTH standard and spread layouts AND >= 8% of measured capped clear damage, before Volatile
# Shades earns fun-comfort visual/auto-trigger credit (blocks off-pack expirations and low-impact ~3.5% chip procs).
VOLATILE_SHADES_MIN_CLEAR_PROCS: int = 4
VOLATILE_SHADES_MIN_CLEAR_SHARE_PCT: float = 8.0

# Minimum measured boss DPS share OR clear proc/damage contribution before Meta Trigger Comet (`coc_comet` / `coea_comet`)
# earns flashy visual/auto-trigger/other-fun credit (closes the ~0.004%-DPS unscaled Lv11 Comet gimmick loophole).
META_COMET_MIN_BOSS_SHARE_PCT: float = 5.0
META_COMET_MIN_CLEAR_PROCS: int = 4
META_COMET_MIN_CLEAR_SHARE_PCT: float = 5.0

# Priority-1 GGPK-verified Remnant supports legal on `Into the Breach` (`Into_the_Breach.txt`, `sup_int.lua`, `sup_str.lua`).
ITB_ALLOWED_SUPPORTS: frozenset[str] = frozenset(
    {
        "Abundant Remnants I",
        "Abundant Remnants II",
        "Harmonic Remnants I",
        "Harmonic Remnants II",
        "Remnant Potency",
        "Remnant Resonance",
    }
)
_ITB_EXCLUSIVITY_GROUPS: tuple[frozenset[str], ...] = (
    frozenset({"Abundant Remnants I", "Abundant Remnants II"}),
    frozenset({"Harmonic Remnants I", "Harmonic Remnants II"}),
    frozenset({"Remnant Potency", "Remnant Resonance"}),
)

# Priority-1 GGPK-verified supports legal on `Archon of Chayula` / `Chayula's Will` (`Archon_of_Chayula.txt`, `sup_*.lua`).
ARCHON_ALLOWED_SUPPORTS: frozenset[str] = frozenset(
    {
        "Prolonged Duration II",
        "Concentrated Area",
        "Chaos Attunement",
        "Close Combat II",
        "Execute II",
        "Execute III",
        "Supercritical",
        "Chaos Mastery",
        "Elemental Armament II",
        "Withering Touch",
    }
)
_ARCHON_EXCLUSIVITY_GROUPS: tuple[frozenset[str], ...] = (frozenset({"Execute II", "Execute III"}),)
ARCHON_TORNADO_AD_TABLE: dict[int, float] = {
    1: 0.45, 2: 0.49, 3: 0.54, 4: 0.60, 5: 0.64, 6: 0.70, 7: 0.75, 8: 0.80, 9: 0.84, 10: 0.89,
    11: 0.94, 12: 1.00, 13: 1.06, 14: 1.12, 15: 1.19, 16: 1.27, 17: 1.35, 18: 1.43, 19: 1.53, 20: 1.63,
    21: 1.74, 22: 1.85, 23: 1.98, 24: 2.11, 25: 2.25,
}  # fmt: skip


SA_SUPPORT_CATALOG: dict[str, dict] = {
    "Efficiency II": {"cost_mult": 1.00, "more_cost": 0.60, "flag": "eff2", "tiers": ("early", "mid", "late", "chase")},
    "Efficiency I": {"cost_mult": 1.00, "more_cost": 0.70, "flag": "eff1", "tiers": ("early", "mid", "late", "chase")},
    "Close Combat II": {
        "cost_mult": 1.20,
        "more_cost": 1.00,
        "flag": "cc2",
        "tiers": ("early", "mid", "late", "chase"),
    },
    "Elemental Armament II": {
        "cost_mult": 1.20,
        "more_cost": 1.00,
        "flag": "ea2",
        "tiers": ("early", "mid", "late", "chase"),
    },
    "Elemental Confluence": {
        "cost_mult": 1.20,
        "more_cost": 1.00,
        "flag": "ele_confluence",
        "tiers": ("early", "mid", "late", "chase"),
    },
    "Elemental Focus": {
        "cost_mult": 1.00,
        "more_cost": 1.00,
        "flag": "ele_focus",
        "tiers": ("early", "mid", "late", "chase"),
    },
    "Rapid Attacks II": {
        "cost_mult": 1.00,
        "more_cost": 1.00,
        "flag": "rapid2",
        "tiers": ("early", "mid", "late", "chase"),
    },
    "Crescendo II": {
        "cost_mult": 1.20,
        "more_cost": 1.00,
        "flag": "crescendo2",
        "tiers": ("early", "mid", "late", "chase"),
    },
    "Ancestral Crescendo": {
        "cost_mult": 1.20,
        "more_cost": 1.00,
        "flag": "ancestral_crescendo",
        "tiers": ("early", "mid", "late", "chase"),
    },
    "Overabundance II": {
        "cost_mult": 1.00,
        "more_cost": 1.00,
        "flag": "overabundance2",
        "tiers": ("early", "mid", "late", "chase"),
    },
    "Ice Bite II": {
        "cost_mult": 1.00,
        "more_cost": 1.00,
        "flag": "ice_bite2",
        "tiers": ("early", "mid", "late", "chase"),
    },
    "Cold Attunement": {
        "cost_mult": 1.00,
        "more_cost": 1.00,
        "flag": "cold_att",
        "tiers": ("early", "mid", "late", "chase"),
    },
    "Supercritical": {
        "cost_mult": 1.00,
        "more_cost": 1.00,
        "flag": "supercritical",
        "tiers": ("early", "mid", "late", "chase"),
    },
    "Execute II": {
        "cost_mult": 1.10,
        "more_cost": 1.00,
        "flag": "execute2",
        "tiers": ("early", "mid", "late", "chase"),
    },
    "Execute III": {
        "cost_mult": 1.10,
        "more_cost": 1.00,
        "flag": "execute3",
        "tiers": ("early", "mid", "late", "chase"),
    },
    "Chaos Attunement": {
        "cost_mult": 1.20,
        "more_cost": 1.00,
        "flag": "chaos_att",
        "tiers": ("early", "mid", "late", "chase"),
    },
    "Withering Touch": {
        "cost_mult": 1.00,
        "more_cost": 1.00,
        "flag": "withering_touch",
        "tiers": ("early", "mid", "late", "chase"),
    },
    "Heavy Swing": {
        "cost_mult": 1.00,
        "more_cost": 1.00,
        "flag": "heavy_swing",
        "tiers": ("early", "mid", "late", "chase"),
    },
    "Dark Torture": {
        "cost_mult": 1.00,
        "more_cost": 1.00,
        "flag": "dark_torture",
        "tiers": ("early", "mid", "late", "chase"),
    },
    "Concentrated Area": {
        "cost_mult": 1.00,
        "more_cost": 1.00,
        "flag": "conc_area",
        "tiers": ("early", "mid", "late", "chase"),
    },
    "Embitter": {
        "cost_mult": 1.00,
        "more_cost": 1.00,
        "flag": "embitter",
        "tiers": ("early", "mid", "late", "chase"),
    },
    "Vorana's Siege": {"cost_mult": 1.00, "more_cost": 1.00, "flag": "vorana", "tiers": ("late", "chase")},
    "Rakiata's Flow": {"cost_mult": 1.20, "more_cost": 1.00, "flag": "rakiata", "tiers": ("late", "chase")},
    "Tul's Stillness": {"cost_mult": 1.20, "more_cost": 1.00, "flag": "tul_stillness", "tiers": ("late", "chase")},
    "Rigwald's Ferocity": {"cost_mult": 1.00, "more_cost": 1.00, "flag": "rigwald2", "tiers": ("chase",)},
    "Frozen Spite": {
        "cost_mult": 1.00,
        "more_cost": 1.00,
        "flag": "frozen_spite",
        "tiers": ("early", "mid", "late", "chase"),
    },
    # `Volatile_Shades.txt:9,13` (Shadow Assault listed under Supported Gem): Cost Multiplier 120%; ONLY Shades
    # created by the supported Skill explode.
    "Volatile Shades": {
        "cost_mult": 1.20,
        "more_cost": 1.00,
        "flag": "volatile_shades",
        "tiers": ("early", "mid", "late", "chase"),
    },
    # `Magnified_Area_II.txt:70-78`: Cost Multiplier 130%, 45% increased Area of Effect (Vorana-exclusive category).
    "Magnified Area II": {
        "cost_mult": 1.30,
        "more_cost": 1.00,
        "flag": "mag2",
        "tiers": ("early", "mid", "late", "chase"),
    },
    # Priority-1 GGPK `Gems.lua:637-653`, `sup_int.lua:7442-7471` (`Oisin's Oath`, Lineage Limit: 1, +5 Int, Req Lv 65):
    # Mana Leech recovers based on Elemental damage instead of Physical damage (requires real % leech source; zero free leech).
    # Absent from committed 2026-12-18 market snapshot -> strictly Chase-only (never priced 0.0D on Late!).
    "Oisin's Oath": {
        "cost_mult": 1.00,
        "more_cost": 1.00,
        "flag": "oisins_oath",
        "tiers": ("chase",),
    },
    # Priority-1 GGPK `Gems.lua:21498-21516`, `other.lua:2998-3040`, `Breachlords_Rift.txt` (`Breachlord's Rift`,
    # Lineage Limit: 1, 0/0/0 attr, Req Lv 65, family `ArmourBreak`): Breaks 50% Armour on Freeze/Electrocute;
    # Fully Broken Armour (+25% for 15.0s per `Keywords.txt:1763-1771`, `Misc.lua:199`) also applies to Cold & Lightning Hits.
    # Verified 3.82 Div in `economy_snapshot_2026_12_18.json` -> legal on Late & Chase.
    "Breachlord's Rift": {
        "cost_mult": 1.00,
        "more_cost": 1.00,
        "flag": "breachlords_rift",
        "tiers": ("late", "chase"),
    },
}

# Support-gem category exclusivity groups verified against `data/poe2db_1.0/*.txt`
_SA_EXCLUSIVITY_GROUPS: tuple[frozenset[str], ...] = (
    frozenset({"Efficiency I", "Efficiency II"}),
    frozenset({"Elemental Armament I", "Elemental Armament II", "Elemental Confluence"}),
    frozenset({"Crescendo I", "Crescendo II", "Ancestral Crescendo"}),
    frozenset({"Overabundance II", "Overabundance III"}),
    frozenset({"Vorana's Siege", "Magnified Area I", "Magnified Area II", "Concentrated Area"}),
    frozenset({"Close Combat I", "Close Combat II"}),
    frozenset({"Rapid Attacks I", "Rapid Attacks II"}),
    frozenset({"Tul's Stillness", "Xoph's Pyre"}),  # Breachlord category
    frozenset({"Execute I", "Execute II", "Execute III"}),  # Execute category
)


@functools.lru_cache(maxsize=1)
def _sa_poe2db_supported_text() -> str:
    return (_P.POE2DB_DIR / "Shadow_Assault.txt").read_text(encoding="utf-8", errors="ignore")


@functools.lru_cache(maxsize=1)
def _bon_poe2db_supported_text() -> str:
    return (_P.POE2DB_DIR / "Blade_of_Night.txt").read_text(encoding="utf-8", errors="ignore")


# Priority-1 PoE2DB & GGPK-verified Blade of Night support catalog (`Blade_of_Night.txt`, `Data/Skills/sup_*.lua`).
BON_SUPPORT_CATALOG: dict[str, dict] = {
    "Magnified Area II": {
        "cost_mult": 1.30,
        "more_cost": 1.00,
        "flag": "mag2",
        "tiers": ("early", "mid", "late", "chase"),
    },
    "Elemental Armament II": {
        "cost_mult": 1.20,
        "more_cost": 1.00,
        "flag": "ea2",
        "tiers": ("early", "mid", "late", "chase"),
    },
    "Close Combat II": {
        "cost_mult": 1.20,
        "more_cost": 1.00,
        "flag": "cc2",
        "tiers": ("early", "mid", "late", "chase"),
    },
    "Efficiency II": {
        "cost_mult": 1.00,
        "more_cost": 0.60,
        "flag": "eff2",
        "tiers": ("early", "mid", "late", "chase"),
    },
    "Efficiency I": {
        "cost_mult": 1.00,
        "more_cost": 0.70,
        "flag": "eff1",
        "tiers": ("early", "mid", "late", "chase"),
    },
    "Rapid Attacks II": {
        "cost_mult": 1.00,
        "more_cost": 1.00,
        "flag": "rapid2",
        "tiers": ("early", "mid", "late", "chase"),
    },
    "Momentum": {
        "cost_mult": 1.20,
        "more_cost": 1.00,
        "flag": "momentum",
        "tiers": ("early", "mid", "late", "chase"),
    },
    "Embitter": {
        "cost_mult": 1.00,
        "more_cost": 1.00,
        "flag": "embitter",
        "tiers": ("early", "mid", "late", "chase"),
    },
    "Chaos Attunement": {
        "cost_mult": 1.20,
        "more_cost": 1.00,
        "flag": "chaos_att",
        "tiers": ("early", "mid", "late", "chase"),
    },
    "Withering Touch": {
        "cost_mult": 1.00,
        "more_cost": 1.00,
        "flag": "withering_touch",
        "tiers": ("early", "mid", "late", "chase"),
    },
    "Elemental Focus": {
        "cost_mult": 1.00,
        "more_cost": 1.00,
        "flag": "ele_focus",
        "tiers": ("early", "mid", "late", "chase"),
    },
    "Ice Bite II": {
        "cost_mult": 1.00,
        "more_cost": 1.00,
        "flag": "ice_bite2",
        "tiers": ("early", "mid", "late", "chase"),
    },
    "Cold Attunement": {
        "cost_mult": 1.00,
        "more_cost": 1.00,
        "flag": "cold_att",
        "tiers": ("early", "mid", "late", "chase"),
    },
    "Lightning Attunement": {
        "cost_mult": 1.00,
        "more_cost": 1.00,
        "flag": "light_att",
        "tiers": ("early", "mid", "late", "chase"),
    },
    "Freeze": {
        "cost_mult": 1.20,
        "more_cost": 1.00,
        "flag": "freeze",
        "tiers": ("early", "mid", "late", "chase"),
    },
    "Execute II": {
        "cost_mult": 1.10,
        "more_cost": 1.00,
        "flag": "execute2",
        "tiers": ("early", "mid", "late", "chase"),
    },
    "Oisin's Oath": {
        "cost_mult": 1.00,
        "more_cost": 1.00,
        "flag": "oisins_oath",
        "tiers": ("chase",),
    },
    "Breachlord's Rift": {
        "cost_mult": 1.00,
        "more_cost": 1.00,
        "flag": "breachlords_rift",
        "tiers": ("late", "chase"),
    },
    "Execute III": {
        "cost_mult": 1.10,
        "more_cost": 1.00,
        "flag": "execute3",
        "tiers": ("early", "mid", "late", "chase"),
    },
    "Vorana's Siege": {
        "cost_mult": 1.00,
        "more_cost": 1.00,
        "flag": "vorana",
        "tiers": ("late", "chase"),
    },
    "Frozen Spite": {
        "cost_mult": 1.00,
        "more_cost": 1.00,
        "flag": "frozen_spite",
        "tiers": ("early", "mid", "late", "chase"),
    },
}

DEFAULT_BON_SUPPORTS_BY_TIER: dict[str, tuple[str, ...]] = {
    "early": ("Magnified Area II", "Close Combat II", "Efficiency II"),
    "mid": ("Magnified Area II", "Close Combat II", "Efficiency II", "Ice Bite II"),
    "late": ("Magnified Area II", "Elemental Armament II", "Close Combat II", "Efficiency II"),
    "chase": ("Magnified Area II", "Elemental Armament II", "Close Combat II", "Efficiency II", "Momentum"),
}


def build_bon_support_profile(
    supports: Sequence[str],
    *,
    tier: str | None = None,
    require_area_coverage: bool = True,
) -> dict:
    """Construct and validate a legal PoE2 1.0 Blade of Night clear support profile."""
    sups = tuple(str(s) for s in supports)
    if len(sups) != len(set(sups)) or not (1 <= len(sups) <= 5):
        raise ValueError(f"Illegal Blade of Night support count/duplicates: {sups}")
    if require_area_coverage and not any(s in ("Magnified Area II", "Vorana's Siege") for s in sups):
        raise ValueError(
            f"Dedicated Blade of Night clear must preserve expanded area coverage (Magnified Area II): {sups}"
        )
    meta = gm.load_all_gem_meta()
    bon_txt = _bon_poe2db_supported_text()
    seen_cats: set[str] = set()
    for grp in _SA_EXCLUSIVITY_GROUPS:
        if len(set(sups) & grp) > 1:
            raise ValueError(f"Category-exclusive Blade of Night supports combined: {sorted(set(sups) & grp)}")
    cost_mult = 1.0
    more_cost = 1.0
    flags: dict[str, bool] = {
        "mag2": False,
        "ea2": False,
        "cc2": False,
        "eff2": False,
        "eff1": False,
        "rapid2": False,
        "momentum": False,
        "embitter": False,
        "chaos_att": False,
        "ele_focus": False,
        "ice_bite2": False,
        "cold_att": False,
        "light_att": False,
        "freeze": False,
        "execute2": False,
        "execute3": False,
        "vorana": False,
        "frozen_spite": False,
        "oisins_oath": False,
        "breachlords_rift": False,
    }
    allowed_tiers = {"early", "mid", "late", "chase"}
    seen_fams: set[str] = set()
    for sn in sups:
        spec = BON_SUPPORT_CATALOG.get(sn)
        if spec is None:
            raise ValueError(f"Unmodeled Blade of Night support {sn!r}")
        m = meta.get(sn)
        if m is None or not m.is_support:
            raise ValueError(f"{sn!r} is not a valid PoE2DB support gem")
        if sn not in bon_txt:
            leg_errs = gm.validate_skill_bar_legality([("Blade of Night", [sn], "")])
            if leg_errs:
                raise ValueError(f"{sn!r} is not compatible with Blade of Night: {'; '.join(leg_errs)}")
        for fam in gm.SUPPORT_GEM_FAMILIES.get(gm._norm_key(sn), ()):
            fk = fam.strip().lower()
            if fk in seen_fams:
                raise ValueError(f"Duplicate support family {fam!r} via {sn!r}")
            seen_fams.add(fk)
        if m.categories:
            for cat in m.categories:
                cat_k = cat.strip().lower()
                if cat_k in seen_cats:
                    raise ValueError(f"Duplicate support category {cat!r} via {sn!r}")
                seen_cats.add(cat_k)
        allowed_tiers &= set(spec["tiers"])
        cost_mult *= float(spec["cost_mult"])
        more_cost *= float(spec["more_cost"])
        flags[spec["flag"]] = True
    if tier is not None and tier.strip().lower() not in allowed_tiers:
        raise ValueError(f"Blade of Night supports {sups} not legal in tier {tier!r}")
    return {
        "label": " + ".join(sups),
        "supports": list(sups),
        "cost_mult": cost_mult * more_cost,
        "sup_mana_mult": cost_mult,
        "more_cost_mult": more_cost,
        **flags,
    }


def build_sa_support_profile(
    supports: Sequence[str],
    *,
    tier: str | None = None,
    label: str | None = None,
) -> dict:
    """Construct and validate a legal PoE2 1.0 Shadow Assault support profile dynamically."""
    sups = tuple(str(s) for s in supports)
    if len(sups) != len(set(sups)) or not (1 <= len(sups) <= 5):
        raise ValueError(f"Illegal Shadow Assault support count/duplicates: {sups}")
    meta = gm.load_all_gem_meta()
    sa_txt = _sa_poe2db_supported_text()
    seen_cats: set[str] = set()
    for grp in _SA_EXCLUSIVITY_GROUPS:
        if len(set(sups) & grp) > 1:
            raise ValueError(f"Category-exclusive Shadow Assault supports combined: {sorted(set(sups) & grp)}")
    cost_mult = 1.0
    more_cost = 1.0
    flags: dict[str, bool] = {
        "eff2": False,
        "eff1": False,
        "cc2": False,
        "conc_area": False,
        "embitter": False,
        "vorana": False,
        "ea2": False,
        "ele_confluence": False,
        "ele_focus": False,
        "cold_att": False,
        "rigwald2": False,
        "rapid2": False,
        "rakiata": False,
        "ice_bite2": False,
        "crescendo2": False,
        "ancestral_crescendo": False,
        "overabundance2": False,
        "supercritical": False,
        "execute2": False,
        "execute3": False,
        "chaos_att": False,
        "heavy_swing": False,
        "dark_torture": False,
        "tul_stillness": False,
        "volatile_shades": False,
        "mag2": False,
        "oisins_oath": False,
        "breachlords_rift": False,
    }
    red = green = blue = 0
    allowed_tiers = {"early", "mid", "late", "chase"}
    seen_fams: set[str] = set()
    for sn in sups:
        spec = SA_SUPPORT_CATALOG.get(sn)
        if spec is None:
            raise ValueError(f"Unmodeled Shadow Assault support {sn!r}")
        m = meta.get(sn)
        if m is None or not m.is_support:
            raise ValueError(f"{sn!r} is not a valid PoE2DB support gem")
        if sn not in sa_txt:
            leg_errs = gm.validate_skill_bar_legality([("Shadow Assault", [sn], "")])
            if leg_errs:
                raise ValueError(f"{sn!r} is not compatible with Shadow Assault: {'; '.join(leg_errs)}")
        for fam in gm.SUPPORT_GEM_FAMILIES.get(gm._norm_key(sn), ()):
            fk = fam.strip().lower()
            if fk in seen_fams:
                raise ValueError(f"Duplicate support family {fam!r} via {sn!r}")
            seen_fams.add(fk)
        if m.categories:
            for cat in m.categories:
                cat_k = cat.strip().lower()
                if cat_k in seen_cats:
                    raise ValueError(f"Duplicate support category {cat!r} via {sn!r}")
                seen_cats.add(cat_k)
        allowed_tiers &= set(spec["tiers"])
        cost_mult *= float(spec["cost_mult"])
        more_cost *= float(spec["more_cost"])
        flags[spec["flag"]] = True
        red += 1 if m.support_req_str > 0 else 0
        green += 1 if m.support_req_dex > 0 else 0
        blue += 1 if m.support_req_int > 0 else 0
    if tier is not None and tier.strip().lower() not in allowed_tiers:
        raise ValueError(f"Supports {sups} not legal in tier {tier!r} (allowed={sorted(allowed_tiers)})")
    return {
        "label": label or (" + ".join(sups)),
        "supports": list(sups),
        "cost_mult": cost_mult * more_cost,
        "sup_mana_mult": cost_mult,
        "more_cost_mult": more_cost,
        **flags,
        "red": red,
        "green": green,
        "blue": blue,
        "tiers": tuple(t for t in ("early", "mid", "late", "chase") if t in allowed_tiers),
    }


_SA_SUPPORT_KEY_TOKENS: dict[str, str] = {
    "Efficiency II": "eff2",
    "Efficiency I": "eff1",
    "Close Combat II": "cc2",
    "Close Combat I": "cc1",
    "Elemental Armament II": "ea2",
    "Overabundance II": "over2",
    "Crescendo II": "cresc2",
    "Ancestral Crescendo": "acresc",
    "Execute II": "exec2",
    "Execute III": "exec3",
    "Ice Bite II": "ib2",
    "Vorana's Siege": "vorana",
    "Rigwald's Ferocity": "rig2",
    "Rakiata's Flow": "rakiata",
    "Rapid Attacks II": "rapid2",
    "Rapid Attacks I": "rapid1",
    "Supercritical": "supcrit",
    "Concentrated Area": "conc",
    "Magnified Area II": "mag2",
    "Elemental Focus": "elefoc",
    "Elemental Confluence": "confl",
    "Cold Attunement": "coldatt",
    "Lightning Attunement": "lightatt",
    "Fire Attunement": "fireatt",
    "Heft": "heft",
    "Brutality II": "brut2",
    "Ambrosia": "ambrosia",
    "Embitter": "embitter",
    "Dialla's Desire": "dialla",
    "Volatile Shades": "volsh",
    "Oisin's Oath": "oisin",
    "Breachlord's Rift": "breachrift",
}


def canonical_sa_support_key(
    supports: Sequence[str],
    *,
    tier: str | None = None,
    preferred_key: str | None = None,
) -> str:
    """Return a canonical profile key matching the exact ``supports`` multiset (never a stale mismatched key)."""
    sup_set = frozenset(supports)
    t_norm = tier.strip().lower() if tier else None
    if preferred_key and preferred_key in V7_SUPPORT_PROFILES:
        pref = V7_SUPPORT_PROFILES[preferred_key]
        if frozenset(pref["supports"]) == sup_set and (t_norm is None or t_norm in pref["tiers"]):
            return preferred_key
    for k, prof in V7_SUPPORT_PROFILES.items():
        if frozenset(prof["supports"]) == sup_set and (t_norm is None or t_norm in prof["tiers"]):
            return k
    toks = [_SA_SUPPORT_KEY_TOKENS.get(s, "".join(ch for ch in s.lower() if ch.isalnum())[:10]) for s in supports]
    return f"v10_{t_norm or 'sa'}_{'_'.join(toks)}"


_TOKEN_TO_SA_SUPPORT: dict[str, str] = {tok: name for name, tok in _SA_SUPPORT_KEY_TOKENS.items()}


def _decode_canonical_sa_support_key(sup_key: str) -> list[str] | None:
    """Decode a canonical ``v10_<tier>_<tok1>_...`` key back into its exact PoE2 support gem list."""
    if not sup_key.startswith("v10_"):
        return None
    parts = sup_key.split("_")
    if len(parts) < 3:
        return None
    toks = parts[2:]
    out: list[str] = []
    for tok in toks:
        name = _TOKEN_TO_SA_SUPPORT.get(tok)
        if name is None:
            return None
        out.append(name)
    return out


def generate_legal_sa_support_profiles(
    tier: str,
    *,
    weapon_style: str = "triple_ele",
    include_rakiata: bool = True,
    allow_concentrated_area: bool = False,
    max_profiles: int = 80,
) -> list[tuple[str, tuple[str, ...]]]:
    """Deterministically generate legal 5-support Shadow Assault combinations for ``tier`` from ``SA_SUPPORT_CATALOG``.

    By default (``allow_concentrated_area=False``), follows ``docs/BUILD_PRINCIPLES.md`` §1.1 ("Protect Area of Effect &
    Coverage") so mapping/exported defaults never auto-adopt ``Concentrated Area`` (50% less Area ≈ 0.707x radius).
    Pass ``allow_concentrated_area=True`` explicitly for stationary-boss-swap / ladder benchmark comparisons.
    """
    import itertools

    t = tier.strip().lower()
    if t not in ("early", "mid", "late", "chase"):
        raise ValueError(f"Unknown tier {tier!r}")
    # Core high-impact legal pool per tier & weapon style (includes Embitter; Concentrated Area gated by flag!)
    if weapon_style == "phys":
        base_pool = [
            "Close Combat II",
            *(("Concentrated Area",) if allow_concentrated_area else ()),
            "Overabundance II",
            "Elemental Armament II",
            "Embitter",
            "Heavy Swing",
            "Crescendo II",
            "Rapid Attacks II",
            "Supercritical",
            "Execute II",
            "Execute III",
            "Chaos Attunement",
            "Ice Bite II",
            "Cold Attunement",
            "Efficiency II",
            "Efficiency I",
        ]
    else:
        base_pool = [
            "Close Combat II",
            *(("Concentrated Area",) if allow_concentrated_area else ()),
            "Overabundance II",
            "Elemental Armament II",
            "Embitter",
            "Elemental Focus",
            "Elemental Confluence",
            "Crescendo II",
            "Ancestral Crescendo",
            "Rapid Attacks II",
            "Supercritical",
            "Execute II",
            "Execute III",
            "Chaos Attunement",
            "Ice Bite II",
            "Efficiency II",
            "Efficiency I",
            "Dark Torture",
        ]
    if t in ("late", "chase"):
        base_pool.extend(["Vorana's Siege", "Tul's Stillness"])
        if include_rakiata:
            base_pool.append("Rakiata's Flow")
    if t == "chase":
        base_pool.append("Rigwald's Ferocity")

    # Keep only supports legal in `tier`
    legal_pool = [s for s in dict.fromkeys(base_pool) if t in SA_SUPPORT_CATALOG[s]["tiers"]]

    # Mandatory core anchors to keep combinatorial search tight yet genuinely diverse:
    out: list[tuple[str, tuple[str, ...]]] = []
    seen: set[frozenset[str]] = set()

    def _try_add(sups: Sequence[str]) -> None:
        if (not allow_concentrated_area) and ("Concentrated Area" in sups):
            return
        fs = frozenset(sups)
        if fs in seen or len(fs) != 5:
            return
        try:
            build_sa_support_profile(sups, tier=t)
        except ValueError:
            return
        seen.add(fs)
        slug = "gen_" + "_".join(s.lower().replace("'", "").replace(" ", "")[:6] for s in sorted(sups))
        out.append((slug, tuple(sups)))

    # 1. Seed all existing tier-legal V7_SUPPORT_PROFILES + coverage-preserving & benchmark sets first
    for pspec in V7_SUPPORT_PROFILES.values():
        if t in pspec["tiers"] and len(pspec["supports"]) == 5:
            if weapon_style == "triple_ele" and pspec.get("cold_att"):
                continue
            _try_add(pspec["supports"])

    for explicit_set in (
        ("Crescendo II", "Close Combat II", "Concentrated Area", "Elemental Armament II", "Embitter"),
        ("Crescendo II", "Close Combat II", "Concentrated Area", "Elemental Armament II", "Chaos Attunement"),
        ("Efficiency II", "Close Combat II", "Vorana's Siege", "Elemental Armament II", "Crescendo II"),
        ("Efficiency II", "Close Combat II", "Concentrated Area", "Elemental Armament II", "Crescendo II"),
        ("Efficiency II", "Close Combat II", "Concentrated Area", "Elemental Armament II", "Overabundance II"),
        ("Efficiency II", "Close Combat II", "Concentrated Area", "Elemental Armament II", "Embitter"),
        ("Efficiency II", "Close Combat II", "Concentrated Area", "Overabundance II", "Crescendo II"),
        ("Efficiency II", "Close Combat II", "Concentrated Area", "Rigwald's Ferocity", "Elemental Armament II"),
        ("Efficiency II", "Close Combat II", "Concentrated Area", "Rigwald's Ferocity", "Overabundance II"),
        ("Efficiency II", "Close Combat II", "Concentrated Area", "Rigwald's Ferocity", "Crescendo II"),
        ("Efficiency II", "Close Combat II", "Concentrated Area", "Rigwald's Ferocity", "Embitter"),
        ("Efficiency II", "Close Combat II", "Vorana's Siege", "Rigwald's Ferocity", "Crescendo II"),
        ("Efficiency II", "Close Combat II", "Vorana's Siege", "Rigwald's Ferocity", "Embitter"),
        ("Efficiency II", "Close Combat II", "Vorana's Siege", "Elemental Armament II", "Embitter"),
        ("Efficiency II", "Close Combat II", "Overabundance II", "Elemental Armament II", "Crescendo II"),
        ("Efficiency II", "Close Combat II", "Overabundance II", "Elemental Armament II", "Embitter"),
        ("Efficiency II", "Close Combat II", "Overabundance II", "Elemental Armament II", "Ice Bite II"),
        ("Close Combat II", "Overabundance II", "Elemental Armament II", "Crescendo II", "Ice Bite II"),
        ("Close Combat II", "Overabundance II", "Elemental Armament II", "Execute II", "Ice Bite II"),
        ("Close Combat II", "Overabundance II", "Elemental Armament II", "Crescendo II", "Embitter"),
        ("Close Combat II", "Concentrated Area", "Overabundance II", "Elemental Armament II", "Embitter"),
        ("Close Combat II", "Concentrated Area", "Overabundance II", "Elemental Armament II", "Elemental Focus"),
        ("Close Combat II", "Concentrated Area", "Overabundance II", "Elemental Armament II", "Crescendo II"),
        ("Close Combat II", "Concentrated Area", "Overabundance II", "Elemental Armament II", "Supercritical"),
        ("Close Combat II", "Concentrated Area", "Overabundance II", "Elemental Armament II", "Chaos Attunement"),
        ("Close Combat II", "Concentrated Area", "Overabundance II", "Embitter", "Rakiata's Flow"),
        ("Close Combat II", "Concentrated Area", "Overabundance II", "Elemental Armament II", "Rakiata's Flow"),
        ("Close Combat II", "Concentrated Area", "Overabundance II", "Rigwald's Ferocity", "Embitter"),
        ("Close Combat II", "Concentrated Area", "Overabundance II", "Rigwald's Ferocity", "Elemental Armament II"),
        ("Close Combat II", "Concentrated Area", "Rigwald's Ferocity", "Elemental Armament II", "Embitter"),
    ):
        _try_add(explicit_set)

    # 2. Round-robin across ALL tier anchors so no single anchor can starve downstream anchors when capped at `max_profiles`!
    anchors_by_tier = {
        "early": [
            ("Close Combat II", "Concentrated Area", "Overabundance II"),
            ("Close Combat II", "Concentrated Area", "Elemental Armament II"),
            ("Close Combat II", "Overabundance II"),
            ("Close Combat II", "Elemental Armament II"),
            ("Overabundance II", "Elemental Armament II"),
        ],
        "mid": [
            ("Close Combat II", "Concentrated Area", "Overabundance II"),
            ("Close Combat II", "Concentrated Area", "Elemental Armament II"),
            ("Close Combat II", "Overabundance II"),
            ("Close Combat II", "Elemental Armament II"),
            ("Overabundance II", "Elemental Armament II"),
        ],
        "late": [
            ("Close Combat II", "Vorana's Siege", "Elemental Armament II"),
            ("Close Combat II", "Vorana's Siege", "Overabundance II"),
            ("Close Combat II", "Concentrated Area", "Elemental Armament II"),
            ("Close Combat II", "Concentrated Area", "Overabundance II"),
            ("Close Combat II", "Vorana's Siege", "Rakiata's Flow"),
            ("Close Combat II", "Concentrated Area", "Rakiata's Flow"),
            ("Close Combat II", "Overabundance II", "Rakiata's Flow"),
            ("Close Combat II", "Elemental Armament II", "Rakiata's Flow"),
        ],
        "chase": [
            ("Close Combat II", "Vorana's Siege", "Rigwald's Ferocity"),
            ("Close Combat II", "Concentrated Area", "Rigwald's Ferocity"),
            ("Close Combat II", "Vorana's Siege", "Overabundance II"),
            ("Close Combat II", "Concentrated Area", "Overabundance II"),
            ("Close Combat II", "Vorana's Siege", "Rakiata's Flow"),
            ("Close Combat II", "Concentrated Area", "Rakiata's Flow"),
            ("Close Combat II", "Overabundance II", "Rigwald's Ferocity"),
            ("Close Combat II", "Overabundance II", "Rakiata's Flow"),
            ("Close Combat II", "Rigwald's Ferocity", "Rakiata's Flow"),
        ],
    }
    anchor_iters = []
    for anchor in anchors_by_tier[t]:
        if any(a not in legal_pool for a in anchor):
            continue
        rem_k = 5 - len(anchor)
        rest = [s for s in legal_pool if s not in anchor]
        anchor_iters.append((anchor, iter(itertools.combinations(rest, rem_k))))
    while anchor_iters and len(out) < max_profiles:
        next_iters = []
        for anchor, it_c in anchor_iters:
            try:
                tail = next(it_c)
            except StopIteration:
                continue
            _try_add((*anchor, *tail))
            if len(out) >= max_profiles:
                return out
            next_iters.append((anchor, it_c))
        anchor_iters = next_iters
    return out


def resolve_endgame_skill_bar_config(
    tier: str,
    sa_supports: Sequence[str],
    *,
    use_unbound: bool,
    use_ee: bool,
    ee_supports: Sequence[str],
    herald_mode: str = "ice",
    use_wind_dancer: bool = True,
    use_ghost_dance: bool = True,
    clarity_tier: int = 2,
    precision_tier: int = 0,
    her_decl_active: bool = False,
    uses_cloak_tier: bool = False,
    has_dialla_grim: bool = False,
    extra_spirit_buff: str = "none",
    utility_supports: Mapping[str, object] | None = None,
    clear_skill_mode: str = "shadow_assault",
    bon_supports: Sequence[str] | None = None,
    herald_supports: Sequence[str] | None = None,
    use_jagged_edge: bool = False,
    use_despair: bool = False,
    use_blink: bool = False,
    blink_support_mode: str = "none",
    use_blasphemy_curse: bool = False,
    blasphemy_curse: str | None = None,
    blasphemy_quality: int = 20,
    use_soul_springs: bool = False,
    meta_trigger_mode: str = "none",
    meta_comet_supports: Sequence[str] | None = None,
    use_volatile_shades: bool = False,
    use_frozen_spite: bool = False,
    use_belmunds_bane: bool = False,
    amulet_mode: str | None = None,
    chayula_skills: Sequence[str] = (),
    martial_skills: Sequence[str] = (),
    all_skill_quality_bonus: int = 0,
    coming_calamity: bool = False,
    boss_skill_mode: str = "shadow_assault",
    use_wb_glory_battery: bool = False,
    use_blade_vortex: bool = False,
    use_ethereal_knives: bool = False,
    use_shadow_extraction: bool = False,
    player_low_life: bool = False,
    itb_supports: Sequence[str] | None = None,
    archon_supports: Sequence[str] | None = None,
    use_withering_presence: bool = False,
    withering_presence_prolonged: bool = False,
) -> dict:
    """Single source of truth for Endgame skill bar, utility supports, and Spirit host bindings.

    Shared by BOTH ``invoker.sim`` (Spirit ledger, support attr reqs, skill costs/CDs/empowerments)
    and ``invoker.builder`` (``.build`` and PoB2 XML exports) for exact 1-to-1 skill/gear parity.
    """
    us = dict(utility_supports or {})
    t_low = tier.strip().lower()
    shroud_eff = str(us.get("shroud_eff", "eff2")).lower()
    shroud_cdr = bool(us.get("shroud_cdr", False))
    shroud_resilient = bool(us.get("shroud_resilient", True))
    shroud_rapid_attacks = bool(us.get("shroud_rapid_attacks", True))
    shroud_deatheater = bool(us.get("shroud_deatheater", t_low == "chase"))
    shroud_mag_area = bool(us.get("shroud_mag_area", False))
    eclipse_eff = str(us.get("eclipse_eff", "eff2")).lower()
    eclipse_rapid_cast = bool(us.get("eclipse_rapid_cast", True))
    eclipse_mobility = bool(us.get("eclipse_mobility", True))
    eclipse_reprieve = bool(us.get("eclipse_reprieve", t_low == "chase"))
    whispers_eff = str(us.get("whispers_eff", "eff2")).lower()
    whispers_cdr = bool(us.get("whispers_cdr", True))
    whispers_tireless = bool(us.get("whispers_tireless", False))
    whispers_chaos_mastery = bool(us.get("whispers_chaos_mastery", True))
    whispers_mobility = bool(us.get("whispers_mobility", True))
    whispers_prolonged_dur = bool(us.get("whispers_prolonged_dur", False))
    whispers_cast_mode = str(us.get("whispers_cast_mode", "eclipse_only")).lower()
    unbound_cdr = bool(us.get("unbound_cdr", True))
    unbound_dur = bool(us.get("unbound_dur", True))
    gd_cdr = bool(us.get("gd_cdr", True))
    conflux_cold_mastery = bool(us.get("conflux_cold_mastery", True))
    conflux_prolonged_dur = bool(us.get("conflux_prolonged_dur", True))
    conflux_uhtred = str(us.get("conflux_uhtred", "none")).lower()
    if conflux_uhtred not in ("none", "omen", "augury"):
        conflux_uhtred = "none"
    grim_uhtred_exodus = bool(us.get("grim_uhtred_exodus", False))
    wd_maim = bool(us.get("wd_maim", True))
    wd_culling = bool(us.get("wd_culling", t_low in ("late", "chase")))
    wd_mag_area = bool(us.get("wd_mag_area", False))
    _def_buff_map = {
        "warm_blooded": "Warm Blooded",
        "cool_headed": "Cool Headed",
        "herbalism1": "Herbalism I",
        "cannibalism1": "Cannibalism I",
        "vitality1": "Vitality I",
    }
    gd_defensive_buff = str(us.get("gd_defensive_buff", "none")).lower()
    if gd_defensive_buff not in _def_buff_map:
        gd_defensive_buff = "none"
    grim_defensive_buff = str(us.get("grim_defensive_buff", "none")).lower()
    if grim_defensive_buff not in _def_buff_map:
        grim_defensive_buff = "none"

    def _eff_gem(mode: str) -> str | None:
        if mode == "eff2":
            return "Efficiency II"
        if mode == "eff1":
            return "Efficiency I"
        return None

    # Active non-Spirit skills (all supports verified against Priority-1 PoE2DB & PoB2 v0.26 tables)
    ecl_sups: list[str] = []
    if eg := _eff_gem(eclipse_eff):
        ecl_sups.append(eg)
    ecl_sups.append("Glorious Carnage")
    if eclipse_rapid_cast and len(ecl_sups) < 5:
        ecl_sups.append("Rapid Casting II")
    if eclipse_mobility and len(ecl_sups) < 5:
        ecl_sups.append("Mobility")
    if eclipse_reprieve and len(ecl_sups) < 5:
        ecl_sups.append("Reprieve")

    shroud_sups: list[str] = ["Conceal"]
    if sg := _eff_gem(shroud_eff):
        shroud_sups.append(sg)
    if use_volatile_shades and len(shroud_sups) < 5:
        shroud_sups.append("Volatile Shades")
    if shroud_rapid_attacks and len(shroud_sups) < 5:
        shroud_sups.append("Rapid Attacks II")
    if shroud_cdr and len(shroud_sups) < 5:
        shroud_sups.append("Cooldown Recovery II")
    if shroud_resilient and len(shroud_sups) < 5:
        shroud_sups.append("Resilient Shades II")
    if shroud_deatheater and len(shroud_sups) < 5:
        shroud_sups.append("Deatheater")
    if shroud_mag_area and len(shroud_sups) < 5:
        shroud_sups.append("Magnified Area II")

    whisp_sups: list[str] = []
    if whispers_cdr:
        whisp_sups.append("Cooldown Recovery II")
    if wg := _eff_gem(whispers_eff):
        whisp_sups.append(wg)
    if whispers_tireless and len(whisp_sups) < 5:
        whisp_sups.append("Tireless")
    if whispers_chaos_mastery and len(whisp_sups) < 5:
        whisp_sups.append("Chaos Mastery")
    if whispers_mobility and len(whisp_sups) < 5:
        whisp_sups.append("Mobility")
    if whispers_prolonged_dur and len(whisp_sups) < 5:
        whisp_sups.append("Prolonged Duration II")
    if not whisp_sups:
        whisp_sups.append("Prolonged Duration II")

    unb_sups: list[str] = []
    if unbound_dur:
        unb_sups.append("Prolonged Duration II")
    if unbound_cdr:
        unb_sups.append("Cooldown Recovery II")
    if not unb_sups:
        unb_sups.append("Prolonged Duration II")

    # Persistent Spirit hosts & optimal Spirit-efficiency attachment of Clarity / Precision / Her Declaration
    h_mode = (herald_mode or "ice").strip().lower()
    if h_mode not in ("ice", "thunder", "ash", "blood", "none"):
        raise ValueError(f"Unknown herald_mode {herald_mode!r}")

    grim_sups: list[str] = ["Dialla's Desire"] if has_dialla_grim else []
    gd_sups: list[str] = []
    wd_sups: list[str] = []
    if use_wind_dancer:
        wd_sups.append("Pin")
        if wd_maim:
            wd_sups.append("Maim")
        if wd_culling:
            wd_sups.append("Culling Strike II")
        if wd_mag_area:
            wd_sups.append("Magnified Area II")
    herald_skill_name: str | None = None
    herald_sups: list[str] = []
    eff_herald_override = (
        list(herald_supports)
        if herald_supports is not None
        else (list(us["herald_supports"]) if isinstance(us.get("herald_supports"), (list, tuple)) else None)
    )
    if h_mode == "ice":
        herald_skill_name = "Herald of Ice"
        if eff_herald_override is not None:
            herald_sups = list(eff_herald_override)
        elif t_low == "chase":
            herald_sups = [
                "Magnified Area II",
                "Elemental Armament II",
                "Cold Attunement",
                "Elemental Focus",
                "Chaos Attunement",
            ]
        else:
            herald_sups = ["Magnified Area II", "Elemental Armament II", "Cold Attunement", "Elemental Focus"]
    elif h_mode == "thunder":
        herald_skill_name = "Herald of Thunder"
        if eff_herald_override is not None:
            herald_sups = list(eff_herald_override)
        elif t_low == "chase":
            herald_sups = [
                "Magnified Area II",
                "Elemental Armament II",
                "Lightning Attunement",
                "Elemental Focus",
                "Chaos Attunement",
            ]
        else:
            herald_sups = ["Magnified Area II", "Elemental Armament II", "Lightning Attunement", "Elemental Focus"]
    elif h_mode == "ash":
        herald_skill_name = "Herald of Ash"
        herald_sups = list(eff_herald_override) if eff_herald_override is not None else ["Magnified Area II"]
    elif h_mode == "blood":
        herald_skill_name = "Herald of Blood"
        herald_sups = list(eff_herald_override) if eff_herald_override is not None else ["Magnified Area II"]

    # Attach Clarity I/II to Ghost Dance if active (20Q +20% Res Eff saves Spirit!), else Grim Bargain
    clarity_gem = "Clarity II" if clarity_tier == 2 else ("Clarity I" if clarity_tier == 1 else None)
    if clarity_gem is not None:
        if use_ghost_dance:
            gd_sups.append(clarity_gem)
        else:
            grim_sups.append(clarity_gem)

    # Ghost Dance.txt:14-16: "Modifiers to Cooldown Recovery Rate also apply to Ghost Shroud gain frequency."
    # Always retain Cooldown Recovery II (+40% CDR, 0 Spirit!) even when Clarity/Precision/Her Declaration is attached!
    if use_ghost_dance and gd_cdr and "Cooldown Recovery II" not in gd_sups and len(gd_sups) < 5:
        gd_sups.append("Cooldown Recovery II")

    # Attach Precision I/II to Ghost Dance (if space & active) or Grim Bargain
    prec_gem = "Precision II" if precision_tier == 2 else ("Precision I" if precision_tier == 1 else None)
    if prec_gem is not None:
        if use_ghost_dance and len(gd_sups) < 5:
            gd_sups.append(prec_gem)
        else:
            grim_sups.append(prec_gem)

    # Attach Her Declaration (+30 Spirit) to Wind Dancer if active, else Ghost Dance (20Q Res Eff!), else Grim Bargain
    if her_decl_active:
        if use_wind_dancer and len(wd_sups) < 5:
            wd_sups.insert(0, "Her Declaration")
        elif use_ghost_dance and len(gd_sups) < 5:
            gd_sups.append("Her Declaration")
        else:
            grim_sups.append("Her Declaration")

    # Optional defensive persistent buff supports on Ghost Dance / Grim Bargain (using leftover Spirit; never duplicate)
    gd_def_active = "none"
    if use_ghost_dance and gd_defensive_buff != "none":
        _g_nm = _def_buff_map[gd_defensive_buff]
        if _g_nm not in gd_sups and len(gd_sups) < 5:
            gd_sups.append(_g_nm)
            gd_def_active = gd_defensive_buff

    grim_def_active = "none"
    if grim_defensive_buff != "none" and not grim_uhtred_exodus:
        _gb_nm = _def_buff_map[grim_defensive_buff]
        if _gb_nm not in grim_sups and _gb_nm not in gd_sups and len(grim_sups) < 5:
            grim_sups.append(_gb_nm)
            grim_def_active = grim_defensive_buff

    # Uhtred's Exodus (+3 Lv when 0 other supports, 0 Spirit) on Grim Bargain when eligible
    grim_uhtred_active = bool(grim_uhtred_exodus and not grim_sups and not has_dialla_grim)
    if grim_uhtred_active:
        grim_sups.append("Uhtred's Exodus")

    meta = gm.load_all_gem_meta()

    def _host_extra_spirit(sups: Sequence[str]) -> float:
        return float(sum(meta[sn].additional_reservation_spirit for sn in sups if sn in meta))

    spirit_skills: list[sc.PersistentSpiritSkill] = [
        sc.PersistentSpiritSkill(
            "Grim Bargain",
            60.0,
            extra_spirit=_host_extra_spirit(grim_sups),
            res_mult=0.90 if has_dialla_grim else 1.0,
        )
    ]
    am_low = (amulet_mode or "").strip().lower()
    meta_mode_norm = (meta_trigger_mode or "none").strip().lower()
    if meta_mode_norm not in ("none", "coea_comet", "coc_comet"):
        raise ValueError(f"Unknown meta_trigger_mode {meta_trigger_mode!r}")
    soul_springs_meta_res_eff = 50.0 if use_soul_springs else 0.0

    if coming_calamity:
        # Live `poe2db.tw/us/The_Coming_Calamity`: Grants Lv14 Herald of Ice, Thunder, and Ash with NORMAL 30-Spirit
        # reservation each (PoE2 1.0 has NO 'Herald Skills have no Reservation' line!).
        for _cc_h in ("Herald of Ice", "Herald of Thunder", "Herald of Ash"):
            _cc_sups = (
                herald_sups
                if _cc_h == herald_skill_name
                else (
                    ["Magnified Area II", "Elemental Armament II", "Cold Attunement", "Elemental Focus"]
                    if _cc_h == "Herald of Ice"
                    else (
                        ["Magnified Area II", "Elemental Armament II", "Lightning Attunement", "Elemental Focus"]
                        if _cc_h == "Herald of Thunder"
                        else ["Magnified Area II"]
                    )
                )
            )
            _cc_base_sp = 0.0 if (am_low == "lament_herald" and _cc_h == herald_skill_name) else 30.0
            spirit_skills.append(
                sc.PersistentSpiritSkill(_cc_h, _cc_base_sp, extra_spirit=_host_extra_spirit(_cc_sups))
            )
    elif herald_skill_name is not None:
        herald_base_sp = 0.0 if am_low == "lament_herald" else 30.0
        spirit_skills.append(
            sc.PersistentSpiritSkill(herald_skill_name, herald_base_sp, extra_spirit=_host_extra_spirit(herald_sups))
        )
    if use_ghost_dance:
        spirit_skills.append(
            sc.PersistentSpiritSkill(
                "Ghost Dance",
                30.0,
                extra_spirit=_host_extra_spirit(gd_sups),
                inc_eff=20.0 + float(all_skill_quality_bonus),
            )
        )
    if use_wind_dancer:
        spirit_skills.append(sc.PersistentSpiritSkill("Wind Dancer", 30.0, extra_spirit=_host_extra_spirit(wd_sups)))
    if uses_cloak_tier:
        spirit_skills.append(sc.PersistentSpiritSkill("Cloak of Darkness", 60.0))
    conflux_sups: list[str] = []
    conflux_uhtred_active = "none"
    if extra_spirit_buff == "elemental_conflux":
        if conflux_cold_mastery:
            conflux_sups.append("Cold Mastery")
        if conflux_uhtred == "omen" and len(conflux_sups) == 1:
            conflux_sups.append("Uhtred's Omen")
            conflux_uhtred_active = "omen"
        else:
            if conflux_prolonged_dur:
                conflux_sups.append("Prolonged Duration II")
            if conflux_uhtred == "augury" and len(conflux_sups) == 2:
                conflux_sups.append("Uhtred's Augury")
                conflux_uhtred_active = "augury"
    if extra_spirit_buff == "attrition":
        spirit_skills.append(sc.PersistentSpiritSkill("Attrition", 30.0))
    elif extra_spirit_buff == "elemental_conflux":
        spirit_skills.append(sc.PersistentSpiritSkill("Elemental Conflux", 60.0))
    if use_jagged_edge:
        # Jagged_Edge.txt: 30 Spirit, Persistent, Buff, Duration
        spirit_skills.append(sc.PersistentSpiritSkill("Jagged Edge", 30.0))
    wp_sups: list[str] = []
    if use_withering_presence:
        # GGPK `act_int.lua:WitheringPresencePlayer`: 30 Spirit, Persistent, Aura, Chaos, Duration.
        if withering_presence_prolonged:
            wp_sups = ["Prolonged Duration II"]
        spirit_skills.append(sc.PersistentSpiritSkill("Withering Presence", 30.0))
    blink_sup_mode = (blink_support_mode or "none").strip().lower()
    blink_sups: list[str] = []
    if use_blink:
        if blink_sup_mode == "cdr2":
            blink_sups = ["Cooldown Recovery II"]
        elif blink_sup_mode == "uhtred":
            blink_sups = ["Uhtred's Constellation"]
        # Blink.txt:12,16,157: 60 Spirit (0 Spirit if granted by Chase Portent Amulet), 0 Mana, active in both Weapon Sets.
        spirit_skills.append(sc.PersistentSpiritSkill("Blink", 0.0 if am_low == "portent_blink" else 60.0))
    eff_blasphemy_curse_skill: str | None = None
    if use_blasphemy_curse:
        _bc_norm = (blasphemy_curse or "").strip().lower()
        eff_blasphemy_curse_skill = (
            "Despair" if (_bc_norm in ("despair", "d") or (not _bc_norm and use_despair)) else "Elemental Weakness"
        )
        # Blasphemy.txt:73-78,85-91: 60 Spirit per socketed Curse; quality grants (0-10)% inc Reservation Efficiency at 20Q.
        # The Soul Springs Eternal (63236) adds +50% Meta Reservation Efficiency on Meta skills (`Blasphemy` has Meta tag!).
        _blas_q_tot = max(0, min(30, int(blasphemy_quality))) + int(all_skill_quality_bonus)
        _blas_res_eff = float(int(_blas_q_tot * 0.5)) + soul_springs_meta_res_eff
        spirit_skills.append(sc.PersistentSpiritSkill("Blasphemy", 60.0, inc_eff=_blas_res_eff))

    meta_host_name: str | None = None
    meta_host_sups: list[str] = []
    if meta_mode_norm in ("coea_comet", "coc_comet"):
        meta_host_name = "Cast on Elemental Ailment" if meta_mode_norm == "coea_comet" else "Cast on Critical"
        raw_mc = (
            list(meta_comet_supports) if meta_comet_supports is not None else ["Boundless Energy II", "Spell Cascade"]
        )
        _meta_excluded = gm.TRIGGERED_EXCLUDED_SUPPORTS | {"uhtred's constellation"}
        for s_mc in raw_mc:
            if str(s_mc).strip().lower() in _meta_excluded:
                raise ValueError(
                    f"Support {s_mc!r} is illegal on Meta/Triggered skill {meta_host_name!r} "
                    "(GGPK excludeSkillTypes: Triggered / Instant / Meta)!"
                )
        meta_host_sups = ["Comet", *[s for s in raw_mc if s != "Comet"][:4]]
        # GGPK `Skills/act_int.lua:2541-2546`: CoEA +2%/Q Reservation Efficiency is `altQualityStats` (Gemling-only!).
        # Monk CoEA normal quality grants +0.75%/Q Energy only (0% Res Eff); CoC normal quality grants +0.5%/Q Res Eff
        # (`act_int.lua:2075-2077`, 0% if item-granted Absent Amulet per `CalcSetup.lua:2038`).
        _meta_free = (am_low == "absent_coea" and meta_mode_norm == "coea_comet") or (
            am_low == "absent_coc" and meta_mode_norm == "coc_comet"
        )
        _meta_q_eff = (
            0.0
            if (_meta_free or meta_mode_norm == "coea_comet")
            else float(int((20 + int(all_skill_quality_bonus)) * 0.5))
        )
        spirit_skills.append(
            sc.PersistentSpiritSkill(
                meta_host_name,
                0.0 if _meta_free else 100.0,
                inc_eff=_meta_q_eff + soul_springs_meta_res_eff,
            )
        )

    eff_clear_mode = (clear_skill_mode or "shadow_assault").strip().lower()
    if eff_clear_mode not in ("shadow_assault", "blade_of_night", "whirling_blades"):
        raise ValueError(f"Unknown clear_skill_mode {clear_skill_mode!r}")
    resolved_bon_sups: list[str] = []
    if eff_clear_mode == "blade_of_night":
        t_k = tier.strip().lower()
        raw_bon = (
            bon_supports
            if bon_supports is not None
            else DEFAULT_BON_SUPPORTS_BY_TIER.get(t_k, DEFAULT_BON_SUPPORTS_BY_TIER["late"])
        )
        resolved_bon_sups = list(build_bon_support_profile(raw_bon, tier=t_k)["supports"])
        if use_frozen_spite and "Frozen Spite" not in resolved_bon_sups:
            if len(resolved_bon_sups) < 5:
                resolved_bon_sups.append("Frozen Spite")
            else:
                resolved_bon_sups[-1] = "Frozen Spite"
    active_clear_sups = resolved_bon_sups if eff_clear_mode == "blade_of_night" else list(sa_supports)
    frozen_spite_socketed = "Frozen Spite" in active_clear_sups

    _boss_mode_norm = (boss_skill_mode or "shadow_assault").strip().lower()
    _need_wb_gem = bool(
        eff_clear_mode == "whirling_blades" or use_wb_glory_battery or _boss_mode_norm == "chayula_decay_bv_wb"
    )
    _need_bv_gem = bool(use_blade_vortex or _boss_mode_norm == "chayula_decay_bv_wb")
    _need_ek_gem = bool(use_ethereal_knives or _boss_mode_norm == "chayula_decay_bv_wb")
    _need_bon_for_engulfed = bool(
        eff_clear_mode != "blade_of_night" and (use_wb_glory_battery or _boss_mode_norm == "chayula_decay_bv_wb")
    )

    skill_entries: list[tuple[str, list[str]]] = [("Shadow Assault", list(sa_supports))]
    if eff_clear_mode == "blade_of_night":
        skill_entries.append(("Blade of Night", resolved_bon_sups))
    elif _need_bon_for_engulfed:
        skill_entries.append(("Blade of Night", ["Rapid Attacks II", "Efficiency II"]))
    if _need_wb_gem:
        # Whirling Blades inherently Impales and excludes SupportGemImpale in PoE2 1.0 GGPK!
        # Use lightweight legal support (Rapid Attacks II) for Perma-Eclipse battery to avoid unnecessary
        # Str/Int travel overhead while preserving full speed and 0-OOM sustain.
        wb_sups = (
            ["Rapid Attacks II"]
            if (use_wb_glory_battery and eff_clear_mode != "whirling_blades")
            else (
                ["Rapid Attacks II", "Close Combat II", "Efficiency II"]
                if _boss_mode_norm == "chayula_decay_bv_wb"
                else ["Rapid Attacks II", "Close Combat II", "Elemental Armament II", "Ice Bite II", "Efficiency II"]
            )
        )
        skill_entries.append(("Whirling Blades", wb_sups))
    if _need_bv_gem:
        bv_sups = ["Excision", "Concentrated Area", "Rapid Attacks II", "Efficiency II", "Chaos Attunement"]
        skill_entries.append(("Blade Vortex", bv_sups))
    if _need_ek_gem:
        # `Ethereal_Knives.txt:17`: Stealth EK throws non-hitting spectral knives that apply Spectral Impales natively;
        # `SupportGemImpale` is illegal on `SkillGemEtherealKnives` (use legal `Fork` matching campaign bar).
        skill_entries.append(("Ethereal Knives", ["Rapid Attacks II", "Efficiency II", "Fork"]))
    if use_shadow_extraction:
        skill_entries.append(("Shadow Extraction", ["Rapid Attacks II"]))
    if use_unbound:
        skill_entries.append(("Unbound Avatar", unb_sups))
    if use_ee:
        skill_entries.append(("Elemental Expression", list(ee_supports)))
    resolved_itb_sups: list[str] = []
    if itb_supports:
        for sn in itb_supports:
            sn_s = str(sn)
            if sn_s not in ITB_ALLOWED_SUPPORTS:
                raise ValueError(f"Unsupported Into the Breach support {sn_s!r}")
            if sn_s not in resolved_itb_sups:
                resolved_itb_sups.append(sn_s)
        for grp in _ITB_EXCLUSIVITY_GROUPS:
            if len(grp & set(resolved_itb_sups)) > 1:
                raise ValueError(f"Mutually exclusive Into the Breach supports: {sorted(grp & set(resolved_itb_sups))}")
        if len(resolved_itb_sups) > 5:
            raise ValueError(f"Into the Breach has {len(resolved_itb_sups)} supports > max 5")

    resolved_archon_sups: list[str] = []
    if archon_supports:
        for sn in archon_supports:
            sn_s = str(sn)
            if sn_s not in ARCHON_ALLOWED_SUPPORTS:
                raise ValueError(f"Unsupported Archon of Chayula support {sn_s!r}")
            if sn_s not in resolved_archon_sups:
                resolved_archon_sups.append(sn_s)
        for grp in _ARCHON_EXCLUSIVITY_GROUPS:
            if len(grp & set(resolved_archon_sups)) > 1:
                raise ValueError(
                    f"Mutually exclusive Archon of Chayula supports: {sorted(grp & set(resolved_archon_sups))}"
                )
        if len(resolved_archon_sups) > 5:
            raise ValueError(f"Archon of Chayula has {len(resolved_archon_sups)} supports > max 5")

    for _asc_sk in chayula_skills:
        if str(_asc_sk) == "Herald of Chayula":
            # Priority-1 GGPK verified legal 5-link (`Herald_of_Chayula.txt`, `Skills/other.lua:27437`, `sup_int.lua:1748`):
            # SupportDecayPlayer requires SkillType.AppliesDecay which HeraldOfChayulaPlayer lacks; Chaos Mastery (+1 Lv) is legal!
            _hoc_sups = [
                "Concentrated Area",
                "Chaos Attunement",
                "Supercritical",
                "Execute III" if player_low_life else "Execute II",
                "Chaos Mastery",
            ]
            skill_entries.append(("Herald of Chayula", _hoc_sups))
        elif str(_asc_sk) == "Into the Breach":
            skill_entries.append(("Into the Breach", list(resolved_itb_sups)))
        elif str(_asc_sk) == "Archon of Chayula":
            skill_entries.append(("Archon of Chayula", list(resolved_archon_sups)))
        else:
            skill_entries.append((str(_asc_sk), []))
    for _asc_sk in martial_skills:
        skill_entries.append((str(_asc_sk), []))
    skill_entries.extend(
        [
            ("Eclipse", ecl_sups),
            ("Shroud", shroud_sups),
            ("Whispers of the Damned", whisp_sups),
            ("Grim Bargain", grim_sups),
        ]
    )
    if coming_calamity:
        skill_entries.append(
            (
                "Herald of Ice",
                herald_sups
                if herald_skill_name == "Herald of Ice"
                else ["Magnified Area II", "Elemental Armament II", "Cold Attunement", "Elemental Focus"],
            )
        )
        skill_entries.append(
            (
                "Herald of Thunder",
                herald_sups
                if herald_skill_name == "Herald of Thunder"
                else ["Magnified Area II", "Elemental Armament II", "Lightning Attunement", "Elemental Focus"],
            )
        )
        skill_entries.append(
            ("Herald of Ash", herald_sups if herald_skill_name == "Herald of Ash" else ["Magnified Area II"])
        )
    elif herald_skill_name is not None:
        skill_entries.append((herald_skill_name, herald_sups))
    if use_ghost_dance:
        skill_entries.append(("Ghost Dance", gd_sups))
    if use_wind_dancer:
        skill_entries.append(("Wind Dancer", wd_sups))
    if uses_cloak_tier:
        skill_entries.append(("Cloak of Darkness", ["Prolonged Duration II"]))
    if extra_spirit_buff == "elemental_conflux":
        skill_entries.append(("Elemental Conflux", conflux_sups))
    elif extra_spirit_buff == "attrition":
        skill_entries.append(("Attrition", []))
    if use_jagged_edge:
        skill_entries.append(("Jagged Edge", []))
    if use_withering_presence:
        skill_entries.append(("Withering Presence", list(wp_sups)))
    if use_blink:
        skill_entries.append(("Blink", blink_sups))
    if use_blasphemy_curse and eff_blasphemy_curse_skill is not None:
        # Blasphemy Meta Skill Gem sockets the active curse directly inside its links (`Blasphemy.txt:68-78,115`).
        skill_entries.append(("Blasphemy", [eff_blasphemy_curse_skill]))
    if meta_host_name is not None:
        # CoEA/CoC Meta Skill Gem sockets Comet + supports directly inside ONE `<Skill>` group.
        skill_entries.append((meta_host_name, meta_host_sups))
    if use_belmunds_bane:
        skill_entries.append(("Batwing Brume", ["Cooldown Recovery II"]))
    if am_low == "choir_of_the_storm":
        skill_entries.append(("Lightning Bolt", []))
    # Note: The Everlasting Gaze's item-granted `Blessing of Lunaris` is not a PoE2 skill gem in `core.gem_meta`;
    # PoB2 grants it automatically from the equipped amulet's `Grants Skill: Level 1 Blessing of Lunaris` line.
    if use_despair and eff_blasphemy_curse_skill != "Despair":
        skill_entries.append(("Despair", []))

    return {
        "skill_entries": skill_entries,
        "spirit_skills": spirit_skills,
        "frozen_spite_socketed": bool(frozen_spite_socketed),
        "shroud_eff": shroud_eff,
        "shroud_cdr": "Cooldown Recovery II" in shroud_sups,
        "shroud_resilient": "Resilient Shades II" in shroud_sups,
        "shroud_rapid_attacks": "Rapid Attacks II" in shroud_sups,
        "shroud_deatheater": "Deatheater" in shroud_sups,
        "shroud_mag_area": "Magnified Area II" in shroud_sups,
        "eclipse_eff": eclipse_eff,
        "eclipse_rapid_cast": eclipse_rapid_cast,
        "eclipse_mobility": eclipse_mobility,
        "eclipse_reprieve": eclipse_reprieve,
        "whispers_eff": whispers_eff,
        "whispers_cdr": whispers_cdr,
        "whispers_tireless": whispers_tireless,
        "whispers_chaos_mastery": whispers_chaos_mastery,
        "whispers_mobility": whispers_mobility,
        "whispers_prolonged_dur": whispers_prolonged_dur,
        "whispers_cast_mode": whispers_cast_mode,
        "unbound_cdr": unbound_cdr,
        "unbound_dur": unbound_dur,
        "gd_cdr": gd_cdr,
        "conflux_cold_mastery": conflux_cold_mastery,
        "conflux_prolonged_dur": conflux_prolonged_dur,
        "conflux_uhtred": conflux_uhtred_active,
        "grim_uhtred_exodus": grim_uhtred_active,
        "wd_maim": wd_maim,
        "wd_culling": wd_culling,
        "wd_mag_area": wd_mag_area,
        "gd_defensive_buff": gd_def_active,
        "grim_defensive_buff": grim_def_active,
        "herald_mode": h_mode,
        "herald_skill_name": herald_skill_name,
        "use_wind_dancer": use_wind_dancer,
        "use_ghost_dance": use_ghost_dance,
        "clarity_tier": clarity_tier,
        "precision_tier": precision_tier,
        "grim_sups": grim_sups,
        "gd_sups": gd_sups,
        "wd_sups": wd_sups,
        "herald_sups": herald_sups,
        "conflux_sups": conflux_sups,
        "ecl_sups": ecl_sups,
        "shroud_sups": shroud_sups,
        "whisp_sups": whisp_sups,
        "unb_sups": unb_sups,
        "clear_skill_mode": eff_clear_mode,
        "bon_sups": resolved_bon_sups,
        "itb_sups": resolved_itb_sups,
        "archon_sups": resolved_archon_sups,
        "use_withering_presence": bool(use_withering_presence),
        "wp_sups": wp_sups,
    }


def validate_support_profile_gems() -> list[str]:
    """Validate every gem listed in ``V7_SUPPORT_PROFILES`` and ``EE_SUPPORT_PROFILES`` is a real Support gem via ``core.gem_meta``."""
    meta = gm.load_all_gem_meta()
    errs: list[str] = []
    for prof_map_name, prof_map in (
        ("V7_SUPPORT_PROFILES", V7_SUPPORT_PROFILES),
        ("EE_SUPPORT_PROFILES", EE_SUPPORT_PROFILES),
    ):
        for pkey, spec in prof_map.items():
            for sn in spec.get("supports", ()):
                m = meta.get(sn)
                if m is None:
                    errs.append(f"{prof_map_name}[{pkey}]: unknown gem {sn!r}")
                elif not m.is_support:
                    errs.append(f"{prof_map_name}[{pkey}]: {sn!r} is NOT a support gem (is_support=False)")
    return errs


def sa_combo_step(combo_step: int, *, is_ambush: bool, has_crescendo2: bool) -> tuple[bool, int, int]:
    """Shared PoE2 1.0 Shadow Assault combo progression for Boss & Clear (`Shadow_Assault.txt:16-21`, `Crescendo_II.txt`).

    Returns ``(is_final_strike, n_player_hits, next_combo_step)``:
      * ``is_ambush=True``: skips straight to Final Strike (2 dual-wield hits) and restarts combo at Strike 1 (``0``).
      * ``combo_step=0`` (Strike 1): non-final, 2 dual-wield hits -> ``1``.
      * ``combo_step=1`` (Strike 2): non-final, 1 hit -> ``2``.
      * ``combo_step=2`` (Strike 3 / Final Strike): final, 2 dual-wield hits -> ``3`` if ``has_crescendo2`` else ``0``.
      * ``combo_step=3`` (Crescendo II repeated Final Strike): final, 2 dual-wield hits -> ``0``.
    """
    if is_ambush:
        return True, 2, 0
    combo_len = 4 if has_crescendo2 else 3
    step = combo_step % combo_len
    if step == 0:
        return False, 2, 1
    if step == 1:
        return False, 1, 2
    if step == 2:
        return True, 2, (3 if has_crescendo2 else 0)
    return True, 2, 0


def advance_eclipse_stepped_darkness(
    dark_cur: float,
    ecl_active_t: float,
    dt_s: float,
    *,
    max_dark: float,
    dark_regen_in_ecl_s: float,
    grace_s: float,
    base_drain_s: float,
) -> tuple[float, float, bool]:
    """Advance Eclipse Darkness across exact 1000ms stepped drain boundaries (`act_int.lua:27059-27061`).

    Matches ``core.sustain_combat.eclipse_duration_stepped`` analytically:
      * For ``t in [0, grace_s]``: drain is ``0``, Darkness gains ``dark_regen_in_ecl_s`` (capped at ``max_dark``).
      * For each 1.0s step ``k = floor(t - grace_s) >= 0``: drain rate is ``base_drain_s * (1 + k)``.
    Returns ``(new_dark_cur, new_ecl_active_t, still_in_eclipse)``.
    """
    if dt_s <= 0.0:
        return dark_cur, ecl_active_t, dark_cur > 1e-9
    t = float(ecl_active_t)
    t_end = t + float(dt_s)
    dark = float(dark_cur)
    while t < t_end - 1e-12:
        if t < grace_s - 1e-12:
            seg = min(t_end, grace_s) - t
            dark = min(float(max_dark), dark + dark_regen_in_ecl_s * seg)
            t += seg
            if dark <= 1e-9 and t >= grace_s - 1e-12:
                return 0.0, 0.0, False
            continue
        u = max(0.0, t - grace_s)
        step_k = math.floor(u + 1e-12)
        next_bound = grace_s + float(step_k + 1)
        seg = min(t_end, next_bound) - t
        net_drain = base_drain_s * (1.0 + step_k) - dark_regen_in_ecl_s
        if net_drain <= 0.0:
            dark = min(float(max_dark), dark - net_drain * seg)
            t += seg
        else:
            if dark <= net_drain * seg + 1e-12:
                return 0.0, 0.0, False
            dark -= net_drain * seg
            t += seg
    return dark, t, dark > 1e-9


# Real PoE2DB-verified multi-support profiles for Elemental Expression (up to 5 supports; validated via core.gem_meta)
# All 5 non-Lineage supports verified in `data/poe2db_1.0/Elemental_Expression.txt` Supported By table!
EE_SUPPORT_PROFILES: dict[str, dict] = {
    "ee_default_5link": {
        "supports": (
            "Elemental Armament II",
            "Close Combat II",
            "Cooldown Recovery II",
            "Supercritical",
            "Efficiency II",
        ),
        "more_ele": 1.25,
        "more_atk_melee": 1.30,
        "cdr_inc": 40.0,
        "cdb_inc": 75.0,
        "crit_more": 0.80,
        "low_life_more": 1.0,
        "rakiata": False,
        "cost_mult": 1.20 * 1.20 * 1.30 * 1.00 * 0.60,
        "red": 2,
        "green": 2,
        "blue": 1,
    },
    "ee_execute_5link": {
        "supports": ("Elemental Armament II", "Close Combat II", "Cooldown Recovery II", "Supercritical", "Execute II"),
        "more_ele": 1.25,
        "more_atk_melee": 1.30,
        "cdr_inc": 40.0,
        "cdb_inc": 75.0,
        "crit_more": 0.80,
        "low_life_more": 1.1321,  # Execute II harmonic TTK avg: 1 / (0.65/1.0 + 0.35/1.50) = 1.1321
        "rakiata": False,
        "cost_mult": 1.20 * 1.20 * 1.30 * 1.00 * 1.10,
        "red": 2,
        "green": 2,
        "blue": 1,
    },
    "ee_rakiata_5link": {
        "supports": (
            "Elemental Armament II",
            "Close Combat II",
            "Cooldown Recovery II",
            "Supercritical",
            "Rakiata's Flow",
        ),
        "more_ele": 1.25,
        "more_atk_melee": 1.30,
        "cdr_inc": 40.0,
        "cdb_inc": 75.0,
        "crit_more": 0.80,
        "low_life_more": 1.0,
        "rakiata": True,
        "cost_mult": 1.20 * 1.20 * 1.30 * 1.00 * 1.20,
        "red": 1,
        "green": 3,
        "blue": 1,
    },
    # Low-Mana / Zero-OOM PoE2DB-verified EE 5-links (`Elemental_Expression.txt` Supported By):
    # `Elemental Focus` (100% cost, 25% more Ele, cannot inflict ailments — SA+Shades already inflict ailments!),
    # `Efficiency II` (60% cost, +5 Str), `Supercritical` (100% cost), `Concentrated Area` (100% cost, Fiery Explosion AoE).
    "ee_focus_cc2_eff_5link": {
        "supports": (
            "Elemental Armament II",
            "Elemental Focus",
            "Close Combat II",
            "Supercritical",
            "Efficiency II",
        ),
        "more_ele": 1.25 * 1.25,
        "more_atk_melee": 1.30,
        "cdr_inc": 0.0,
        "cdb_inc": 75.0,
        "crit_more": 0.80,
        "low_life_more": 1.0,
        "no_ailments": True,
        "rakiata": False,
        "cost_mult": 1.20 * 1.00 * 1.20 * 1.00 * 0.60,
        "red": 2,
        "green": 1,
        "blue": 2,
    },
    "ee_focus_eff_5link": {
        "supports": (
            "Elemental Armament II",
            "Elemental Focus",
            "Supercritical",
            "Execute II",
            "Efficiency II",
        ),
        "more_ele": 1.25 * 1.25,
        "more_atk_melee": 1.0,
        "cdr_inc": 0.0,
        "cdb_inc": 75.0,
        "crit_more": 0.80,
        "low_life_more": 1.1321,
        "no_ailments": True,
        "rakiata": False,
        "cost_mult": 1.20 * 1.00 * 1.00 * 1.10 * 0.60,
        "red": 3,
        "green": 0,
        "blue": 2,
    },
    "ee_focus_cdr_eff_5link": {
        "supports": (
            "Elemental Armament II",
            "Elemental Focus",
            "Cooldown Recovery II",
            "Supercritical",
            "Efficiency II",
        ),
        "more_ele": 1.25 * 1.25,
        "more_atk_melee": 1.0,
        "cdr_inc": 40.0,
        "cdb_inc": 75.0,
        "crit_more": 0.80,
        "low_life_more": 1.0,
        "no_ailments": True,
        "rakiata": False,
        "cost_mult": 1.20 * 1.00 * 1.30 * 1.00 * 0.60,
        "red": 2,
        "green": 1,
        "blue": 2,
    },
    "ee_ultra_lowcost_5link": {
        "supports": (
            "Elemental Focus",
            "Supercritical",
            "Concentrated Area",
            "Execute II",
            "Efficiency II",
        ),
        "more_ele": 1.25,
        "more_atk_melee": 1.0,
        "fire_more": 1.30,  # Concentrated Area: 30% more Area Damage on Fiery Explosion (`is area damage [1]`)
        "cdr_inc": 0.0,
        "cdb_inc": 75.0,
        "crit_more": 0.80,
        "low_life_more": 1.1321,
        "no_ailments": True,
        "rakiata": False,
        "cost_mult": 1.00 * 1.00 * 1.00 * 1.10 * 0.60,
        "red": 2,
        "green": 0,
        "blue": 3,
    },
    "ee_atalui_5link": {
        "supports": (
            "Elemental Armament II",
            "Elemental Focus",
            "Close Combat II",
            "Supercritical",
            "Atalui's Bloodletting",
        ),
        "more_ele": 1.25 * 1.25,
        "more_atk_melee": 1.30,
        "cdr_inc": 0.0,
        "cdb_inc": 75.0,
        "crit_more": 0.80,
        "low_life_more": 1.0,
        "no_ailments": True,
        "mana_to_life": True,  # Atalui's Bloodletting (`Ataluis_Bloodletting.txt:61-69`): 0 Mana cost, Life cost + 2% phys/20 Life
        "rakiata": False,
        "cost_mult": 1.20 * 1.00 * 1.20 * 1.00 * 1.00,
        "red": 2,
        "green": 1,
        "blue": 2,
    },
    # Flashy Elemental Expression chaining/nova upgrades (`Dominus' Grasp` 2x Chains, `Nova Projectiles` 360° ring)
    "ee_dominus_grasp_5link": {
        "supports": (
            "Elemental Armament II",
            "Close Combat II",
            "Cooldown Recovery II",
            "Dominus' Grasp",
            "Efficiency II",
        ),
        "more_ele": 1.25,
        "more_atk_melee": 1.30,
        "cdr_inc": 40.0,
        "cdb_inc": 0.0,
        "crit_more": 1.0,
        "low_life_more": 1.0,
        "rakiata": False,
        "ee_clear_radius_mult": 1.15,
        "ee_clear_chain_mult": 1.18,
        "cost_mult": 1.20 * 1.20 * 1.30 * 1.00 * 0.60,
        "red": 2,
        "green": 2,
        "blue": 1,
    },
    "ee_nova_5link": {
        "supports": (
            "Elemental Armament II",
            "Close Combat II",
            "Cooldown Recovery II",
            "Nova Projectiles",
            "Efficiency II",
        ),
        "more_ele": 1.25,
        "more_atk_melee": 1.30,
        "cdr_inc": 40.0,
        "cdb_inc": 0.0,
        "crit_more": 1.0,
        "low_life_more": 1.0,
        "rakiata": False,
        "ee_clear_radius_mult": 1.35,
        "ee_clear_chain_mult": 1.00,
        "cost_mult": 1.20 * 1.20 * 1.30 * 1.00 * 0.60,
        "red": 2,
        "green": 2,
        "blue": 1,
    },
}


@functools.lru_cache(maxsize=256)
def _agg_asc_cached(asc_tuple: tuple[str, ...]) -> tuple[tuple[str, float], ...]:
    agg: dict[str, float] = defaultdict(float)
    for nid in asc_tuple:
        for k, v in v10.parse_node_stats(v10.RAW_NODES[nid], nid).items():
            agg[k] += v
    return tuple(agg.items())


def _agg_asc(asc_nodes: Sequence[str]) -> dict[str, float]:
    return dict(_agg_asc_cached(tuple(str(n) for n in asc_nodes)))


ASC_STATS_BY_SET: dict[str, dict[str, float]] = {
    "v6": _agg_asc(ASC_NODES_V6),
    "v7_thunder": _agg_asc(ASC_NODES_V7_THUNDER),
    "v7_nonchase": _agg_asc(ASC_NODES_V7_NONCHASE),
    "v7_chase": _agg_asc(ASC_NODES_V7_CHASE),
    "ee_unbound": _agg_asc(ASC_NODES_EE_UNBOUND),
    "ee_protect": _agg_asc(ASC_NODES_EE_PROTECT),
    "protect_unbound": _agg_asc(ASC_NODES_PROTECT_UNBOUND),
    "thunder_ee": _agg_asc(ASC_NODES_THUNDER_EE),
    "ee_meditate": _agg_asc(ASC_NODES_EE_MEDITATE),
    "blizz_protect_sunder": _agg_asc(ASC_NODES_BLIZZ_PROTECT_SUNDER),
    "thunder_unbound_grace": _agg_asc(ASC_NODES_THUNDER_UNBOUND_GRACE),
}


# Exact effect keys with verified REAL consumers in `invoker/sim.py` (audited via `core.special_variants.audit_variant_sim_support`).
# Mechanics NOT listed here (e.g., `phys_life_leech`, `soul_tether`, `es_degen_pct_per_sec`, `inc_es_recovery_rate`,
# `life_regen_to_es`, `cannot_be_light_stunned_deflected`, `deflection_dmg_prevented_pct`, `inc_deflection_while_moving`,
# `adorned_corrupted_rare_jewel_eff_pct`, `max_power_charges`, `max_endurance_charges`, `soul_eater`, `boss_soul_eater`,
# `corrupted_gem_mana_to_life_pct`, `soul_core_also_helmet`, `granted_skill_idle_hands`, `surrounded_fewer_enemies`)
# are NEVER ranked as fully simulated and are reported separately in `unsupported_mechanics_not_ranked`.
INVOKER_SUPPORTED_SPECIAL_EFFECT_KEYS: frozenset[str] = frozenset(
    {
        "str",
        "dex",
        "int",
        "flat_life",
        "flat_mana",
        "global_flat_es",
        "global_flat_ev",
        "global_flat_ar",
        "inc_es",
        "inc_evasion",
        "inc_as",
        "inc_skill_speed",
        "inc_crit",
        "inc_crit_dmg",
        "cc_ambush",
        "inc_ms",
        "inc_aoe",
        "flat_acc",
        "mana_regen_pct",
        "phys_mana_leech",
        "fire_res",
        "cold_res",
        "light_res",
        "chaos_res",
        "max_fire_res",
        "max_cold_res",
        "max_light_res",
        "phys_taken_as_fire",
        "melee_gem_lv",
        "all_gem_lv",
        "strike_gem_lv",
        "shadow_assault_gem_lv",
        "extra_fire_all",
        "extra_cold_all",
        "extra_light_all",
        "extra_chaos_all",
        "glob_phys_min",
        "glob_phys_max",
        "glob_cold_min",
        "glob_cold_max",
        "glob_fire_min",
        "glob_fire_max",
        "glob_light_min",
        "glob_light_max",
        "glob_chaos_min",
        "glob_chaos_max",
        "inc_glory_gen",
        "max_darkness",
        "spirit",
        "cost_efficiency",
        "ev_to_deflection_pct",
        "cannot_be_blinded",
        "inevitable_attack_crits",
        "infinite_shades",
        "local_pdps",
        "local_edps",
        "local_cdps",
        "local_aps",
        "local_crit_chance",
        "local_armour",
        "local_evasion",
        "local_es",
        "local_armour_defences",
        "local_ev_flat",
        "augment_socket_effect",
        "sanctified_scaled_affixes",
        "sacrificed_explicit_affix",
    }
)


def _norm_v7_gear(
    tier: str,
    body_mode: str,
    helm_mode: str,
    weapon_style: str = "phys",
    *,
    include_jewels: bool = True,
    use_solar_amulet: bool = False,
    weapon_base: str | None = None,
    oh_weapon_base: str | None = None,
    is_ci: bool = False,
    ring_polcirkeln: bool = False,
    ring_original_sin: bool = False,
    ring_blackflame: bool = False,
    gear_suffix_profile: str = "balanced",
    amulet_mode: str | None = None,
    boots_mode: str = "rare",
    belt_mode: str = "default",
    use_belmunds_bane: bool = False,
    rune_profile: str = "default",
    mageblood_preset: str = "crit_res",
    special_variant: str | None = None,
    special_variant_removed_affix_index: int | None = None,
    belt_cowards_legacy: bool = False,
    fists_preset: str | None = None,
    use_rune_of_renown: bool | None = None,
    runic_meridians: bool = False,
) -> dict:
    eff_am = amulet_mode
    if eff_am is None:
        eff_am = "solar" if use_solar_amulet else ("amber" if tier == "early" else "hinekora")
    its = v7it.build_v7_dagger_loadout(
        tier=tier,
        body_mode=body_mode,
        helm_mode=helm_mode,
        use_hinekora=(eff_am == "hinekora"),
        anoint_name="Celestial Concoction",
        ring2_nirvana=(tier != "early"),
        weapon_style=weapon_style,
        use_solar_amulet=(eff_am == "solar"),
        weapon_base=weapon_base,
        oh_weapon_base=oh_weapon_base,
        is_ci=is_ci,
        ring_polcirkeln=ring_polcirkeln,
        ring_original_sin=ring_original_sin,
        ring_blackflame=ring_blackflame,
        gear_suffix_profile=gear_suffix_profile,
        amulet_mode=eff_am,
        boots_mode=boots_mode,
        belt_mode=belt_mode,
        use_belmunds_bane=use_belmunds_bane,
        rune_profile=rune_profile,
        mageblood_preset=mageblood_preset,
        special_variant=special_variant,
        special_variant_removed_affix_index=special_variant_removed_affix_index,
        belt_cowards_legacy=belt_cowards_legacy,
        fists_preset=fists_preset,
        use_rune_of_renown=use_rune_of_renown,
        runic_meridians=runic_meridians,
    )
    if not include_jewels:
        its = [it for it in its if not it.slot.startswith("Jewel")]
    raw = dit.aggregate_dagger_loadout(its, lead_me_through_grace=False)
    mh = dict(raw["mh_local"])
    oh = dict(raw["oh_local"])
    g = dict(raw["global"])
    if any(it.slot == "Weapon2" and it.computed_global.get("grants_batwing_brume", 0.0) > 0.0 for it in its):
        g["grants_batwing_brume"] = 1.0
        # Priority-1 `Belmunds_Bane.txt:10`: "Hits with this Weapon Impale 5 times" is strictly LOCAL
        # to hits made with Belmund's Bane itself. When Belmund's Bane is only on Weapon Set II (for Batwing Brume),
        # WS1 attacks (Shadow Assault, Blade of Night, Whirling Blades, Blade Vortex) MUST NOT receive 5x Impales/hit!
        if not any(it.slot in ("Weapon1", "Offhand1") and it.name == "Belmund's Bane" for it in its):
            g["belmunds_bane"] = 0.0
    w_aps = float(raw["weapon_aps"])
    w_crit = float(raw["weapon_crit"])
    req_str = int(raw["req_str"])
    req_dex = int(raw["req_dex"])
    req_int = int(raw["req_int"])
    for sr in raw.get("slot_attr_reqs", ()):
        if int(sr["req_str"]) > 0:
            req_str = max(req_str, int(sr["req_str"]) + int(sr["give_str"]))
        if int(sr["req_dex"]) > 0:
            req_dex = max(req_dex, int(sr["req_dex"]) + int(sr["give_dex"]))
        if int(sr["req_int"]) > 0:
            req_int = max(req_int, int(sr["req_int"]) + int(sr["give_int"]))
    has_lucky_ambush = False

    if weapon_base in dit.EXTRA_DAGGER_BASES:
        eb = dit.EXTRA_DAGGER_BASES[weapon_base]
        req_dex = max(req_dex, int(eb["req_dex"]))
        req_int = max(req_int, int(eb["req_int"]))
        has_lucky_ambush = bool(eb["lucky_ambush"])

    gear_max_dark = float(g.get("max_darkness", 0.0))
    if gear_max_dark == 0.0 and weapon_base == "Spectral Kris":
        gear_max_dark = 14.0  # Dual-wielding 2x Spectral Kris (+7 each)

    def _avg_pair(kmin: str, kmax: str) -> tuple[float, float]:
        return (
            0.5 * (float(mh.get(kmin, 0.0)) + float(oh.get(kmin, 0.0))),
            0.5 * (float(mh.get(kmax, 0.0)) + float(oh.get(kmax, 0.0))),
        )

    def _hand_dict(h: dict) -> dict:
        return {
            "phys": (float(h.get("phys_min", 0.0)), float(h.get("phys_max", 0.0))),
            "cold": (float(h.get("cold_min", 0.0)), float(h.get("cold_max", 0.0))),
            "fire": (float(h.get("fire_min", 0.0)), float(h.get("fire_max", 0.0))),
            "light": (float(h.get("light_min", 0.0)), float(h.get("light_max", 0.0))),
            "chaos": (float(h.get("chaos_min", 0.0)), float(h.get("chaos_max", 0.0))),
            "aps": float(h.get("aps", w_aps)),
            "crit": float(h.get("crit_chance", w_crit)),
        }

    return {
        "mh": {
            "phys": _avg_pair("phys_min", "phys_max"),
            "cold": _avg_pair("cold_min", "cold_max"),
            "fire": _avg_pair("fire_min", "fire_max"),
            "light": _avg_pair("light_min", "light_max"),
            "chaos": _avg_pair("chaos_min", "chaos_max"),
            "aps": w_aps,
            "crit": w_crit,
        },
        "mh_hand": _hand_dict(mh),
        "oh_hand": _hand_dict(oh),
        "gear_ev": float(raw["gear_local_evasion"]),
        "gear_es": float(raw["gear_local_es"]),
        "gear_ar": float(raw["gear_local_armour"]),
        "body_ev": float(raw["body_local_evasion"]),
        "body_es": float(raw["body_local_es"]),
        "helm_es": float(raw["helm_local_es"]),
        "ms_pen": float(raw["gear_ms_pen"]),
        "req_str": req_str,
        "req_dex": req_dex,
        "req_int": req_int,
        "flat_str": float(g.get("str", 0.0)),
        "flat_dex": float(g.get("dex", 0.0)),
        "flat_int": float(g.get("int", 0.0)),
        "has_lunaris": bool(raw["has_lunaris_ambush"]),
        "has_lucky_ambush": has_lucky_ambush,
        "has_ambush_bleed_hands": int(raw.get("has_ambush_bleed_hands", 0)),
        "weapon_base": weapon_base
        or ("Honed Dagger" if (tier == "early" or weapon_style == "triple_ele") else "Crescent Dagger"),
        "weapon_style": weapon_style,
        "amulet_mode": eff_am,
        "rune_profile": rune_profile,
        "mageblood_preset": mageblood_preset,
        "oh_weapon_base": raw.get("oh_weapon_base"),
        "is_ci": bool(is_ci),
        "ring_polcirkeln": bool(ring_polcirkeln),
        "g": {
            "str": float(g.get("str", 0.0)),
            "dex": float(g.get("dex", 0.0)),
            "int": float(g.get("int", 0.0)),
            "flat_life": float(g.get("flat_life", 0.0)),
            "flat_mana": float(g.get("flat_mana", 0.0)),
            "glob_es": float(g.get("global_flat_es", 0.0)),
            "glob_ev": float(g.get("global_flat_ev", 0.0)),
            "glob_ar": float(g.get("global_flat_ar", 0.0)),
            "inc_es": float(g.get("inc_es", 0.0)),
            "inc_ev": float(g.get("inc_evasion", 0.0)),
            "inc_as": float(g.get("inc_as", 0.0)),
            "inc_skill_speed": float(g.get("inc_skill_speed", 0.0)),
            "inc_crit": float(g.get("inc_crit", 0.0)),
            "inc_crit_dmg": float(g.get("inc_crit_dmg", 0.0)),
            "cc_ambush": float(g.get("cc_ambush", 0.0)),
            "inc_ms": float(g.get("inc_ms", 0.0)),
            "inc_aoe": float(g.get("inc_aoe", 0.0)),
            "flat_acc": float(g.get("flat_acc", 0.0)),
            "mreg": float(g.get("mana_regen_pct", 0.0)),
            "phys_mana_leech": float(g.get("phys_mana_leech", 0.0)),
            "glob_phys": (float(g.get("glob_phys_min", 0.0)), float(g.get("glob_phys_max", 0.0))),
            "glob_cold": (float(g.get("glob_cold_min", 0.0)), float(g.get("glob_cold_max", 0.0))),
            "glob_fire": (float(g.get("glob_fire_min", 0.0)), float(g.get("glob_fire_max", 0.0))),
            "glob_light": (float(g.get("glob_light_min", 0.0)), float(g.get("glob_light_max", 0.0))),
            "glob_chaos": (float(g.get("glob_chaos_min", 0.0)), float(g.get("glob_chaos_max", 0.0))),
            "fire_res": float(g.get("fire_res", 0.0)),
            "cold_res": float(g.get("cold_res", 0.0)),
            "light_res": float(g.get("light_res", 0.0)),
            "chaos_res": float(g.get("chaos_res", 0.0)),
            "max_fire_res": float(g.get("max_fire_res", 0.0)),
            "max_cold_res": float(g.get("max_cold_res", 0.0)),
            "max_light_res": float(g.get("max_light_res", 0.0)),
            "phys_taken_as_fire": float(g.get("phys_taken_as_fire", 0.0)),
            "ev_to_deflection_pct": float(g.get("ev_to_deflection_pct", 0.0)),
            "cost_efficiency": float(g.get("cost_efficiency", 0.0)),
            "melee_lv": int(g.get("melee_gem_lv", 0.0)),
            "all_gem_lv": int(g.get("all_gem_lv", 0.0)),
            "strike_gem_lv": int(g.get("strike_gem_lv", 0.0)),
            "sa_extra_lv": int(g.get("shadow_assault_gem_lv", 0.0)),
            "extra_fire_all": float(g.get("extra_fire_all", 0.0)),
            "extra_cold_all": float(g.get("extra_cold_all", 0.0)),
            "extra_light_all": float(g.get("extra_light_all", 0.0)),
            "extra_chaos_all": float(g.get("extra_chaos_all", 0.0)),
            "inc_glory_gen": float(g.get("inc_glory_gen", 0.0)),
            "max_darkness": gear_max_dark,
            "inev_crit": bool(raw["inevitable_attack_crits"]),
            "cannot_be_blinded": bool(raw["cannot_be_blinded"]),
            "infinite_shades": float(g.get("infinite_shades", 0.0)) > 0.0,
            "fidelio": float(g.get("fidelio_curtain_call", 0.0)) > 0.0,
            "equipment_spirit": float(raw["equipment_spirit"]),
            "max_chaos_res": float(g.get("max_chaos_res", 0.0)),
            "flask_mana_rec_inc": float(g.get("flask_mana_rec_inc", 0.0)),
            "cowards_legacy": float(g.get("cowards_legacy", 0.0)),
            "always_low_life": float(g.get("always_low_life", 0.0)),
            "cursed_with_despair": float(g.get("cursed_with_despair", 0.0)),
            "fists_of_stone": float(g.get("fists_of_stone", 0.0)),
            "fists_onslaught_chance": float(g.get("fists_onslaught_chance", 0.0)),
            "flat_base_crit": float(g.get("flat_base_crit", 0.0)),
            "fists_all_skill_qual": float(g.get("fists_all_skill_qual", 0.0)),
            "less_dmg_taken_low_life_pct": float(g.get("less_dmg_taken_low_life_pct", 0.0)),
            "extra_phys_all": float(g.get("extra_phys_all", 0.0)),
            "impale_chance": float(g.get("impale_chance", 0.0)),
            "shade_limit": float(g.get("shade_limit", 0.0)),
            "stealth_ms_bonus": float(g.get("stealth_ms_bonus", 0.0)),
            "trampletoe_overkill_frac": float(g.get("trampletoe_overkill_frac", 0.0)),
            "trampletoe": float(g.get("trampletoe", 0.0)),
            "legacy_of_trampletoe": float(g.get("legacy_of_trampletoe", 0.0)),
            "nightwalker": float(g.get("nightwalker", 0.0)),
            "seven_league_step": float(g.get("seven_league_step", 0.0)),
            "reckoner_tailwind_on_stealth": float(g.get("reckoner_tailwind_on_stealth", 0.0)),
            "queen_of_the_forest": float(g.get("queen_of_the_forest", 0.0)),
            "temporalis": float(g.get("temporalis", 0.0)),
            "flat_skill_cd_s": float(g.get("flat_skill_cd_s", 0.0)),
            "life_recoup_pct": float(g.get("life_recoup_pct", 0.0)),
            "mana_recoup_pct": float(g.get("mana_recoup_pct", 0.0)),
            "choir_of_the_storm": float(g.get("choir_of_the_storm", 0.0)),
            "crit_ignores_light_res": float(g.get("crit_ignores_light_res", 0.0)),
            "everlasting_gaze": float(g.get("everlasting_gaze", 0.0)),
            "mana_as_extra_es_pct": float(g.get("mana_as_extra_es_pct", 0.0)),
            "zealots_oath": float(g.get("zealots_oath", 0.0)),
            "ele_to_chaos_conv_pct": float(g.get("ele_to_chaos_conv_pct", 0.0)),
            "enemy_chaos_res_zero": float(g.get("enemy_chaos_res_zero", 0.0)),
            "original_sin": float(g.get("original_sin", 0.0)),
            "blackflame": float(g.get("blackflame", 0.0)),
            "ignite_mag_inc": float(g.get("ignite_mag_inc", 0.0)),
            "reduced_ignite_dur": float(g.get("reduced_ignite_dur", 0.0)),
            "ignite_deals_chaos": float(g.get("ignite_deals_chaos", 0.0)),
            "wither_fire_hit_taken": float(g.get("wither_fire_hit_taken", 0.0)),
            "wither_no_expire_ignited": float(g.get("wither_no_expire_ignited", 0.0)),
            "headhunter": float(g.get("headhunter", 0.0)),
            "belmunds_bane": float(g.get("belmunds_bane", 0.0)),
            "grants_batwing_brume": float(g.get("grants_batwing_brume", 0.0)),
            "cdr_inc": float(g.get("cdr_inc", 0.0)),
            "skill_dur_inc": float(g.get("skill_dur_inc", 0.0)),
            "quipolatl_flow": float(g.get("quipolatl_flow", 0.0)),
            "grant_portent_blink": float(g.get("grant_portent_blink", 0.0)),
            "grant_lament_herald": float(g.get("grant_lament_herald", 0.0)),
            "grant_absent_coea": float(g.get("grant_absent_coea", 0.0)),
            "grant_absent_coc": float(g.get("grant_absent_coc", 0.0)),
            "coming_calamity": float(g.get("coming_calamity", 0.0)),
            "herald_inc_dmg": float(g.get("herald_inc_dmg", 0.0)),
            "gloomform_presence_blind": float(g.get("gloomform_presence_blind", 0.0)),
            "gloomform_shadow_illusion": float(g.get("gloomform_shadow_illusion", 0.0)),
            "eventide_petals": float(g.get("eventide_petals", 0.0)),
            "runic_ward": float(g.get("runic_ward", 0.0)),
            "legacy_winters_bite": float(g.get("legacy_winters_bite", 0.0)),
            "freeze_buildup_inc": float(g.get("freeze_buildup_inc", 0.0)),
        },
    }


V7_GEAR_CACHE: dict[tuple, dict] = {
    (t, bm, hm, ws): _norm_v7_gear(t, bm, hm, ws, include_jewels=True)
    for t in ("early", "mid", "late", "chase")
    for bm in ("rare_garb", "sorrowshroud")
    for hm in ("rare_tiara", "fidelio")
    for ws in ("phys", "triple_ele")
    if not (t == "early" and (bm != "rare_garb" or hm != "rare_tiara"))
}
V7_GEAR_CACHE_NO_JEWELS: dict[tuple, dict] = {
    (t, bm, hm, ws): _norm_v7_gear(t, bm, hm, ws, include_jewels=False)
    for t in ("early", "mid", "late", "chase")
    for bm in ("rare_garb", "sorrowshroud")
    for hm in ("rare_tiara", "fidelio")
    for ws in ("phys", "triple_ele")
    if not (t == "early" and (bm != "rare_garb" or hm != "rare_tiara"))
}
for _t in ("early", "mid", "late", "chase"):
    for _vk, _vc in V7_VARIANTS.items():
        _bm = "rare_garb" if _t == "early" else _vc["body_mode"]
        _hm = "rare_tiara" if _t == "early" else _vc["helm_mode"]
        _ws = _vc.get("weapon_style", "phys")
        _sol = bool(_vc.get("use_solar_amulet", False))
        if _sol:
            V7_GEAR_CACHE_NO_JEWELS[(_t, _vk)] = _norm_v7_gear(
                _t, _bm, _hm, _ws, include_jewels=False, use_solar_amulet=True
            )
        else:
            V7_GEAR_CACHE_NO_JEWELS[(_t, _vk)] = V7_GEAR_CACHE_NO_JEWELS[(_t, _bm, _hm, _ws)]


def _get_v7_gear(
    tier: str,
    body_mode: str,
    helm_mode: str,
    weapon_style: str,
    *,
    include_jewels: bool,
    use_solar_amulet: bool = False,
    weapon_base: str | None = None,
    oh_weapon_base: str | None = None,
    is_ci: bool = False,
    ring_polcirkeln: bool = False,
    ring_original_sin: bool = False,
    ring_blackflame: bool = False,
    gear_suffix_profile: str = "balanced",
    amulet_mode: str | None = None,
    boots_mode: str = "rare",
    belt_mode: str = "default",
    use_belmunds_bane: bool = False,
    rune_profile: str = "default",
    mageblood_preset: str = "crit_res",
    special_variant: str | None = None,
    special_variant_removed_affix_index: int | None = None,
    belt_cowards_legacy: bool = False,
    fists_preset: str | None = None,
    use_rune_of_renown: bool | None = None,
    runic_meridians: bool = False,
) -> dict:
    tbl = V7_GEAR_CACHE if include_jewels else V7_GEAR_CACHE_NO_JEWELS
    gprof = (gear_suffix_profile or "balanced").strip().lower()
    rprof = (rune_profile or "default").strip().lower()
    mbp = (mageblood_preset or "crit_res").strip().lower()
    eff_boots = (boots_mode or "rare").strip().lower()
    eff_belt = (belt_mode or "default").strip().lower()
    eff_am = (
        amulet_mode.strip().lower()
        if amulet_mode is not None
        else ("solar" if use_solar_amulet else ("amber" if tier == "early" else "hinekora"))
    )
    default_am = "amber" if tier == "early" else "hinekora"
    if (
        body_mode in ("rare_garb", "sorrowshroud")
        and eff_am == default_am
        and weapon_base is None
        and oh_weapon_base is None
        and not is_ci
        and not ring_polcirkeln
        and not ring_original_sin
        and not ring_blackflame
        and eff_boots == "rare"
        and eff_belt == "default"
        and not use_belmunds_bane
        and gprof == "balanced"
        and rprof == "default"
        and mbp == "crit_res"
        and special_variant is None
        and not belt_cowards_legacy
        and not fists_preset
        and use_rune_of_renown is None
        and not runic_meridians
    ):
        return tbl[(tier, body_mode, helm_mode, weapon_style)]
    key = (
        tier,
        body_mode,
        helm_mode,
        weapon_style,
        eff_am,
        weapon_base or "default",
        oh_weapon_base or "same",
        bool(is_ci),
        bool(ring_polcirkeln),
        bool(ring_original_sin),
        bool(ring_blackflame),
        eff_boots,
        eff_belt,
        bool(use_belmunds_bane),
        gprof,
        rprof,
        mbp,
        special_variant or "",
        special_variant_removed_affix_index,
        bool(belt_cowards_legacy),
        fists_preset or "",
        use_rune_of_renown,
        bool(runic_meridians),
    )
    if key not in tbl:
        tbl[key] = _norm_v7_gear(
            tier,
            body_mode,
            helm_mode,
            weapon_style,
            include_jewels=include_jewels,
            use_solar_amulet=(eff_am == "solar"),
            weapon_base=weapon_base,
            oh_weapon_base=oh_weapon_base,
            is_ci=is_ci,
            ring_polcirkeln=ring_polcirkeln,
            ring_original_sin=ring_original_sin,
            ring_blackflame=ring_blackflame,
            gear_suffix_profile=gprof,
            amulet_mode=eff_am,
            boots_mode=eff_boots,
            belt_mode=eff_belt,
            use_belmunds_bane=use_belmunds_bane,
            rune_profile=rprof,
            mageblood_preset=mbp,
            special_variant=special_variant,
            special_variant_removed_affix_index=special_variant_removed_affix_index,
            belt_cowards_legacy=belt_cowards_legacy,
            fists_preset=fists_preset,
            use_rune_of_renown=use_rune_of_renown,
            runic_meridians=runic_meridians,
        )
    return tbl[key]


# Jewel pricing / meta / keystone allowlist constants
INVOKER_META_SKILLS: frozenset[str] = je.DEFAULT_META_SKILLS | frozenset(
    {"Shadow Assault", "Eclipse", "Grim Bargain", "Shroud"}
)
INVOKER_GOOD_NOTABLES: frozenset[str] = frozenset(
    {
        "A Debt to Darkness",
        "Agile Succession",
        "Ancient Aegis",
        "Aspiring Genius",
        "Biting Frost",
        "Blinding Strike",
        "Brain Storm",
        "Celestial Concoction",
        "Chakra of Impact",
        "Chakra of Thought",
        "Coming Calamity",
        "Conservative Casting",
        "Deceptive Coin",
        "Desensitisation",
        "Dissimulation",
        "Dizzying Sweep",
        "Echoing Flames",
        "Echoing Frost",
        "Echoing Thunder",
        "Efficient Casting",
        "Falcon Technique",
        "First Principle of the Hollow",
        "Harness the Elements",
        "Heavy Buffer",
        "Honed Blade",
        "Inner Faith",
        "Insightfulness",
        "Invocated Efficiency",
        "Melding",
        "Mental Toughness",
        "Mind Eraser",
        "Oath of the Brotherhood",
        "Pure Chaos",
        "Rapier",
        "Reaching Strike",
        "Refocus",
        "Shatter Palm",
        "Silent Steps",
        "Soul Bloom",
        "The Soul Meridian",
        "Throatseeker",
        "Volcanic Skin",
    }
)
INVOKER_BUILD_DUMP_STATS: frozenset[str] = frozenset()
SUPPORTED_FLESH_CRUCIBLE_KEYSTONES: frozenset[str] = frozenset(
    {
        "Avatar of Fire",
        "Chaos Inoculation",
        "Eldritch Battery",
        "Embrace the Night",
        "Mind Over Matter",
        "Resolute Technique",
    }
)
TIME_LOST_UNSCALABLE_KEYS: frozenset[str] = frozenset(
    {
        "celestial_concoction",
        "harness_elements",
        "falcon_technique",
        "falcon_as_rate",
        "falcon_as_step",
        "falcon_as_cap",
        "spectral_ward",
        "chaos_inoculation",
        "glorious_anticipation",
    }
)

INVOKER_CONDITIONAL_ASSUMPTIONS: dict[str, dict[str, object]] = {
    "biting_frost": {
        "notables": ["Biting Frost (38329)"],
        "verbatim_stats": [
            "20% reduced Freeze Duration on Enemies",
            "Enemies Frozen by you take 20% increased Cold Damage",
        ],
        "model": "Enemy Cold Damage Taken bucket += 0.20 ONLY on ticks when the boss is Frozen by the player; Freeze duration *= (1 + freeze_dur_inc / 100).",
        "parameter_or_rule": "Active iff frozen_by_player and t < freeze_until_t; base Freeze 4.0s -> 3.2s with -20% duration; 0% in Clear and 0% when boss is not Frozen; Shade-triggered Freezes are excluded.",
        "rationale": "Enemy Cold Damage Taken stacks additively with Shock and Intimidate and affects only Cold damage, while -20% Freeze Duration shortens the Frozen window honestly.",
    },
    "chakra_of_thought": {
        "notables": ["Chakra of Thought (29306)"],
        "verbatim_stats": [
            "8% of Damage is taken from Mana before Life",
            "15% increased Attack Speed while not on Low Mana",
        ],
        "model": "Dynamic per-action Attack Speed (+15% AS iff mana_cur > 0.35 * max_mana) + exact MoM pool contribution min(avail_mana, life * m / (1 - m)).",
        "parameter_or_rule": "PoE2 1.0 Low Mana threshold = <= 35% of Maximum Mana; hard defense pool floor gates strictly on Life + ES (pool).",
        "rationale": "Evaluated tick-by-tick against the real discrete-event Mana curve so Mana-starved builds lose the 15% AS whenever Mana dips to <=35%.",
    },
    "crashing_wave": {
        "notables": ["Crashing Wave (34168)"],
        "verbatim_stats": [
            "35% increased Damage if you've dealt a Critical Hit in the past 8 seconds",
        ],
        "model": "Rolling 8.0s player-only Critical Hit probability queue: p_crit_8s(t) = 1 - prod((1 - p_hit_crit)^n_hits) over player hits in (t - 8.0, t].",
        "parameter_or_rule": "0.0 before first player crit; 0.0 if crit chance is 0%; decays strictly to 0.0 after 8.0s without a player crit; Shade hits excluded.",
        "rationale": "Captures both Hinekora's Sight Inevitable Attack Crits and Early probabilistic crit curves without ever granting pre-crit or post-expiry uptime.",
    },
    "vile_wounds": {
        "notables": ["Vile Wounds (30695)", "Wasting (51213)"],
        "verbatim_stats": [
            "33% increased Damage with Hits against Enemies affected by Ailments",
            "30% increased Damage with Hits against Enemies affected by Ailments",
        ],
        "model": "Dynamic hit-time AilmentTracker query: p_any_ailment(t) = 1.0 if Chill/Chilled Ground/Freeze active else 1 - (1 - p_shock(t)) * (1 - p_ignite(t)).",
        "parameter_or_rule": "0.0 on fresh target / Clear opener and whenever all boss ailments have expired; weighted by exact p_any_ailment(t) on each boss hit.",
        "rationale": "Prevents crediting Vile Wounds / Wasting before an ailment is actually inflicted.",
    },
    "echoing_frost": {
        "notables": ["Echoing Frost (5257)"],
        "verbatim_stats": [
            "30% increased Elemental Damage if you've Chilled an Enemy Recently",
        ],
        "model": "Player-only Chill timestamp tracker: active iff player inflicted a >=30% magnitude Chill within the past 4.0s; Elemental damage only.",
        "parameter_or_rule": "Active iff t - last_player_chill_t <= 4.0; 0.0 if Cold hit < 30% Chill cutoff or > 4.0s elapsed; Shade hits excluded.",
        "rationale": "Enforces PoE2 1.0's 30% minimum Chill threshold, 4.0s Recently window, and Elemental-only damage bucket.",
    },
    "echoing_thunder": {
        "notables": ["Echoing Thunder (5703)"],
        "verbatim_stats": [
            "30% increased Elemental Damage if you've Shocked an Enemy Recently",
        ],
        "model": "Rolling 4.0s player-only Shock probability queue; Elemental damage only.",
        "parameter_or_rule": "0.0 when Lightning hit damage is 0 (outside Unbound); decays strictly to 0.0 after 4.0s; Shade hits excluded.",
        "rationale": "Tracks actual probabilistic Shock procs from player hits over the exact 4.0s Recently window.",
    },
    "echoing_flames": {
        "notables": ["Echoing Flames (60692)"],
        "verbatim_stats": [
            "30% increased Elemental Damage if you've Ignited an Enemy Recently",
        ],
        "model": "Rolling 4.0s player-only Ignite probability queue gated on Fire/Unbound hits (flam_1 > 0); Elemental damage only.",
        "parameter_or_rule": "0.0 when Fire hit damage is 0 (outside Unbound); decays strictly to 0.0 after 4.0s; Shade hits excluded.",
        "rationale": "Ensures zero-Fire hits cannot trigger Echoing Flames even if leftover Flammability exists.",
    },
    "combat_alchemy": {
        "notables": ["Combat Alchemy (10053)"],
        "verbatim_stats": [
            "10% chance for Flasks you use to not consume Charges",
            "30% increased Life and Mana Recovery from Flasks",
        ],
        "model": "Adds +30% to flask_mana_rec_inc, stacking additively with Act 4 Goddess of Justice (+30%) and Celestial Concoction Mana Regen on Lavianga's Spirits recovery.",
        "parameter_or_rule": "Applies to Mid/Late/Chase Lavianga's Spirits via core.sustain_combat.compute_laviangas_spirits_rate; 0 Mana/s in Early.",
        "rationale": "Lavianga's Spirits constantly applies its Mana Flask recovery effect, while Charge non-consumption does not apply because it cannot be Used.",
    },
    "altered_brain_chemistry": {
        "notables": ["Altered Brain Chemistry (48974)"],
        "verbatim_stats": [
            "40% increased Mana Recovery from Flasks",
            "10% increased Mana Recovery Rate if you've used a Mana Flask in the past 8 seconds",
        ],
        "model": "Always adds +40% Mana Recovery from Flasks. The +10% recovery rate requires actively using a Mana Flask in the past 8 seconds.",
        "parameter_or_rule": "Per Laviangas_Spirits.txt:59 ('This Flask cannot be Used'), Lavianga's Spirits NEVER satisfies the 'used a Mana Flask in the past 8 seconds' condition; only the unconditional +40% Mana Recovery from Flasks applies.",
        "rationale": "Lavianga's Spirits constantly applies its Mana Flask effect without being Used, so recent-use 8s flask modifiers stay inactive under Lavianga's Spirits.",
    },
    "shattering": {
        "notables": ["Shattering (48658)"],
        "verbatim_stats": [
            "30% increased Freeze Buildup",
            "20% increased Chill Duration on Enemies",
            "20% increased Magnitude of Chill you inflict",
        ],
        "model": "Feeds +30% directly into freeze_buildup_mult, +20% into chill_dur_mult, and +20% into chill_mag_mult in AilmentTracker.",
        "parameter_or_rule": "Unconditional ailment modifiers evaluated dynamically inside AilmentTracker's boss threshold/duration math.",
        "rationale": "All three verbatim stats directly affect real Freeze frequency, Chill cutoff qualification, and Chill duration on Pinnacle bosses.",
    },
    "falcon_technique": {
        "notables": ["Falcon Technique (31172)"],
        "verbatim_stats": [
            "1% increased Attack Speed per 20 Dexterity, up to a maximum of 12%",
        ],
        "model": "falcon_as_pct = min(12.0, float(tot_dex // 20)) computed dynamically from exact solved total Dexterity.",
        "parameter_or_rule": "Integer floor per 20 Dexterity, hard-capped at +12% Attack Speed (>=240 Dex).",
        "rationale": "Uses the actual solved character Dexterity and strictly enforces the 12% cap from tree-1.0.0.json.",
    },
    "killer_instinct": {
        "notables": ["Killer Instinct (56453)"],
        "verbatim_stats": [
            "40% increased Attack Damage while on Full Life",
            "60% increased Attack Damage while on Low Life",
        ],
        "model": "Explicit defensive-layer uptime model compute_killer_instinct_uptimes(es, overflow_es, ev_chance, chaos_res, use_meditate).",
        "parameter_or_rule": "Bounded in [0.20, 0.85] Full Life and <=0.05 Low Life based on ES buffer, Evasion chance, and Chaos Res.",
        "rationale": "Never silently hardcoded to 100%; reflects realistic ES/Evasion Full-Life maintenance.",
    },
    "dizzying_sweep": {
        "notables": ["Dizzying Sweep (1420)"],
        "verbatim_stats": [
            "20% increased Attack Area Damage",
            "10% increased Area of Effect for Attacks",
        ],
        "model": "Parsed cleanly into unconditional inc_area (+20%) and inc_aoe (+10%); applies to Shadow Assault and Fire EE.",
        "parameter_or_rule": "Verified verbatim in tree-1.0.0.json: PoE2 1.0 Dizzying Sweep grants Attack Area Damage & Attack AoE.",
        "rationale": "Matches verbatim PoE2 1.0 tree text.",
    },
    "agile_succession": {
        "notables": ["Agile Succession (56493)", "Afterimage (4716)"],
        "verbatim_stats": [
            "6% increased Attack Speed",
            "30% increased Evasion Rating if you have Hit an Enemy Recently",
            "60% increased Evasion Rating if you have Hit an Enemy Recently",
        ],
        "model": "+6% AS is unconditional; conditional Evasion Rating if Hit Recently is 0% in static defenses and integrated over 4.0s post-hit window.",
        "parameter_or_rule": "Active iff t - last_hit_t <= 4.0; never leaks into ev_static.",
        "rationale": "Separates pre-hit static survival from sustained active-combat Evasion.",
    },
    "disorientation": {
        "notables": ["Disorientation (38459)"],
        "verbatim_stats": [
            "25% increased Blind Effect",
            "25% increased Damage with Hits against Blinded Enemies",
        ],
        "model": "Exact piecewise-integrated rolling 4.0s on-hit Blind probability queue combined with Shroud's verbatim 4.0s Unique Blind window.",
        "parameter_or_rule": "If blind_chance_on_hit == 0 and shroud_blinds is False, blind_uptime is strictly 0.0 and damage bonus is strictly 0%.",
        "rationale": "Prevents phantom vs-Blinded damage when no Blind source is active.",
    },
    "distracted_target": {
        "notables": ["Distracted Target (32721)"],
        "verbatim_stats": [
            "20% increased Damage with Hits against Blinded Enemies",
            "20% increased Damage with Ambushing Skills",
        ],
        "model": "+20% Ambushing Skill Damage applies on Ambushing Strikes; +20% Hit Damage vs Blinded Enemies uses the exact dynamic blind_probs(t) tracker.",
        "parameter_or_rule": "Shares the exact rolling 4.0s on-hit + Shroud-cast Blind tracker with Disorientation.",
        "rationale": "Evaluates the Ambushing line and conditional vs-Blinded line in their separate exact buckets.",
    },
}


def _is_jewel_price_cap_error(err: str) -> bool:
    return "single-jewel cap (" in err or "total cap (" in err


def default_travel_map(all_nodes: Iterable[str | int], attr_split: tuple[int, int, int]) -> dict[str, str]:
    attr_nids = sorted([str(n) for n in all_nodes if str(n) in v10.ATTR_NODES], key=int)
    ns, nd, _ni = attr_split
    tmap: dict[str, str] = {}
    for idx, nid in enumerate(attr_nids):
        if idx < ns:
            tmap[nid] = "str"
        elif idx < ns + nd:
            tmap[nid] = "dex"
        else:
            tmap[nid] = "int"
    return tmap


def compute_time_lost_travel_attr_deltas(
    tl_small_sets: Sequence[tuple[frozenset[str], float]],
    travel_map: Mapping[str, str],
) -> tuple[int, int, int]:
    """Compute ``(delta_str, delta_dex, delta_int)`` from Time-Lost small-node effect scaling on travel nodes.

    Per PoE2 1.0 `Keywords.txt:2708-2711` and PoB2 `CalcSetup.lua:225-231, 394`, selectable Attribute
    travel passives (`v10.ATTR_NODES` / `isGenericAttribute`) are NOT Small Passive Skills and are
    excluded from Time-Lost Small Passive effect scaling.
    """
    if not tl_small_sets:
        return 0, 0, 0
    ds = dd = di = 0.0
    for small_set, net_pct in tl_small_sets:
        if abs(net_pct) <= 1e-12:
            continue
        delta = 5.0 * max(-1.0, float(net_pct) / 100.0)
        for nid in small_set:
            if nid in v10.ATTR_NODES:
                continue
            ch = travel_map.get(nid)
            if ch == "str":
                ds += delta
            elif ch == "dex":
                dd += delta
            elif ch == "int":
                di += delta
    return math.floor(ds + 1e-9), math.floor(dd + 1e-9), math.floor(di + 1e-9)


_EXTRA_NODE_STATS_CACHE: dict[str, dict[str, float]] = {}


def get_invoker_node_stats(nid: str) -> dict[str, float]:
    sid = str(nid)
    cached = V7_NODE_STATS.get(sid)
    if cached is not None:
        return cached
    cached2 = _EXTRA_NODE_STATS_CACHE.get(sid)
    if cached2 is not None:
        return cached2
    raw = v10.RAW_NODES.get(sid)
    if raw is None:
        return {}
    st = dict(v10.parse_node_stats(raw, sid))
    joined = " | ".join(v10.clean_stat(r).lower() for r in raw.get("stats", ()))
    if "while you have a totem" in joined:
        st = {}
    if raw.get("name") == "Harness the Elements":
        st["harness_elements"] = 1.0
    _EXTRA_NODE_STATS_CACHE[sid] = st
    return st


_JEWEL_STAT_TO_AGG: dict[str, str | tuple[str, ...]] = {
    "crit_chance_inc": "crit_chance_inc",
    "crit_multi": "crit_multi",
    "attack_speed": "attack_speed",
    "attack_speed_boss": "attack_speed_boss",
    "cast_speed": "cast_speed",
    "skill_speed": "skill_speed",
    "inc_attack": "inc_attack",
    "inc_melee": "inc_melee",
    "inc_dagger": "inc_dagger",
    "inc_area": "inc_area",
    "inc_aoe": "inc_aoe",
    "inc_ele": "inc_ele",
    "inc_cold": "inc_cold",
    "inc_fire": "inc_fire",
    "inc_light": "inc_light",
    "inc_phys": "inc_phys",
    "inc_chaos": "inc_chaos",
    "inc_ambush": "inc_ambush",
    "cm_ambush": "cm_ambush",
    "cc_ambush": "cc_ambush",
    "inc_hit_boss": "inc_hit_boss",
    "extra_cold": "extra_cold",
    "extra_light": "extra_light",
    "extra_lightning": "extra_light",
    "extra_fire": "extra_fire",
    "extra_chaos": "extra_chaos",
    "es_pct": "es_pct",
    "evasion_pct": "evasion_pct",
    "armour_pct": "armour_pct",
    "body_es_inc": "body_es_inc",
    "body_ev_inc": "body_ev_inc",
    "helm_es_inc": "helm_es_inc",
    "life_flat": "life_flat",
    "life_pct": "life_pct",
    "mana_flat": "mana_flat",
    "mana_pct": "mana_pct",
    "mana_regen_pct": "mana_regen_pct",
    "mana_cost_eff": "mana_cost_eff",
    "mana_cost_inc": "mana_cost_inc",
    "flask_mana_rec_inc": "flask_mana_rec_inc",
    "mom_pct": "mom_pct",
    "move_speed": "move_speed",
    "shade_dur_inc": "shade_dur_inc",
    "freeze_buildup_inc": "freeze_buildup_inc",
    "chill_dur_inc": "chill_dur_inc",
    "chill_mag": "chill_mag",
    "shock_mag": "shock_mag",
    "shock_chance_inc": "shock_chance_inc",
    "cdr_inc": "cdr_inc",
    "str": "str",
    "dex": "dex",
    "int": "int",
    "str_pct": "str_pct",
    "dex_pct": "dex_pct",
    "int_pct": "int_pct",
    "fire_res": "fire_res",
    "cold_res": "cold_res",
    "light_res": "light_res",
    "lightning_res": "light_res",
    "chaos_res": "chaos_res",
    "max_fire_res": "max_fire_res",
    "max_cold_res": "max_cold_res",
    "max_light_res": "max_light_res",
    "max_lightning_res": "max_light_res",
    "max_chaos_res": "max_chaos_res",
    "strength": "str",
    "dexterity": "dex",
    "intelligence": "int",
    "gain_extra_cold_pct": "extra_cold",
    "gain_extra_lightning_pct": "extra_light",
    "gain_extra_fire_pct": "extra_fire",
    "gain_extra_chaos_pct": "extra_chaos",
    "flat_life": "life_flat",
    "flat_mana": "mana_flat",
    "inc_str_pct": "str_pct",
    "inc_dex_pct": "dex_pct",
    "inc_int_pct": "int_pct",
    "attack_speed_presence": "attack_speed_boss",
    "attack_speed_rare_unique_presence": "attack_speed_boss",
    "inc_dmg_while_herald": "inc_dmg_while_herald",
    "inc_generic_dmg": "inc_generic_dmg",
    "herald_crit_chance": "herald_crit_chance",
    "es_body_armour": "body_es_inc",
    "evasion_body_armour": "body_ev_inc",
    "mana_cost_efficiency": "mana_cost_eff",
    "all_max_ele_res": ("max_fire_res", "max_cold_res", "max_light_res"),
    "cooldown_recovery": "cdr_inc",
    "cooldown_recovery_suffix": "cdr_inc",
    "crit_chance": "crit_chance_inc",
    "crit_damage_bonus": "crit_multi",
    "damage_taken_from_mana": "mom_pct",
    "mana_regen_rate": "mana_regen_pct",
    "movement_speed": "move_speed",
    "skill_effect_duration": "shade_dur_inc",
    "skill_effect_duration_suffix": "shade_dur_inc",
    "critical_damage": "crit_multi",
    "critical_chance": "crit_chance_inc",
    "critical_hit": "crit_chance_inc",
    "energy_shield": "es_pct",
    "evasion": "evasion_pct",
    "armour_evasion_energy_shield": ("armour_pct", "evasion_pct", "es_pct"),
    "elemental_damage": "inc_ele",
    "cold_damage": "inc_cold",
    "lightning_damage": "inc_light",
    "fire_damage": "inc_fire",
    "chaos_damage": "inc_chaos",
    "physical_damage": "inc_phys",
    "attack_damage": "inc_attack",
    "melee_damage": "inc_melee",
    "damage_dagger": "inc_dagger",
    "damage_ambushing": "inc_ambush",
    "damage_hit_rare_unique": "inc_hit_boss",
    "area": "inc_aoe",
    "mana_regeneration": "mana_regen_pct",
    "mana_recovery_flask": "flask_mana_rec_inc",
    "damage_mana_life": "mom_pct",
    "freeze_buildup": "freeze_buildup_inc",
    "chill_duration": "chill_dur_inc",
    "magnitude_shock": "shock_mag",
    "shock": "shock_chance_inc",
    "life": "life_pct",
    "mana": "mana_pct",
    "shade_duration": "shade_dur_inc",
    "inc_es": "es_pct",
    "inc_evasion": "evasion_pct",
    "inc_crit_dmg": "crit_multi",
    "inc_as": "attack_speed",
    "inc_ms": "move_speed",
    "cdr": "cdr_inc",
    "inc_dmg_vs_rare_unique": "inc_hit_boss",
    "all_ele_res": ("fire_res", "cold_res", "light_res"),
}


def _apply_jewel_stat(
    agg: dict[str, float],
    extra: dict[str, float],
    stat_key: str,
    value: float,
    *,
    is_passive_area: bool = False,
) -> None:
    """Apply a jewel stat delta while separating passive-area Spirit from jewel-item Spirit!"""
    v = float(value)
    if v == 0.0:
        return
    if stat_key in ("flat_spirit", "spirit"):
        bucket = "passive_area_spirit" if is_passive_area else "jewel_item_spirit"
        extra[bucket] = extra.get(bucket, 0.0) + v
        return
    if stat_key == "lightning_lucky":
        extra["lightning_lucky_chance"] = extra.get("lightning_lucky_chance", 0.0) + v / 100.0
        return
    if stat_key in ("mana_cost_converted_to_life", "mana_costs_converted_life"):
        extra["mana_cost_to_life"] = extra.get("mana_cost_to_life", 0.0) + v
        return
    if "penetration" in stat_key:
        extra["pen_ele"] = extra.get("pen_ele", 0.0) + v
        return
    mapped = _JEWEL_STAT_TO_AGG.get(stat_key)
    if mapped is None:
        return
    if isinstance(mapped, tuple):
        for k in mapped:
            agg[k] += v
    else:
        agg[mapped] += v


def _resolve_anoint_nid(amulet_anoint: str | int | None, geom: je.PassiveTreeGeometry | None = None) -> str | None:
    if not amulet_anoint:
        return None
    s = str(amulet_anoint).strip()
    nid = dit.ANOINT_IDS.get(s)
    if nid is not None:
        return nid
    g_an = geom if geom is not None else je.get_default_geometry()
    try:
        return g_an.resolve_anointable_notable_nid(s)
    except (KeyError, ValueError):
        return None


def compute_build_stage_attrs(
    reg_nodes: Sequence[str],
    asc_nodes: Sequence[str],
    travel_map: Mapping[str, str],
    gear_attrs: tuple[int, int, int],
    *,
    custom_jewels: Sequence[je.Jewel] = (),
    disconnected_nodes: Sequence[str] = (),
    amulet_anoint: str | int | None = "Celestial Concoction",
    geom: je.PassiveTreeGeometry | None = None,
) -> tuple[int, int, int]:
    """Single-source-of-truth Invoker Str/Dex/Int calculation shared between sim & builder."""
    all_nodes = [str(n) for n in reg_nodes] + [str(n) for n in disconnected_nodes]
    agg: dict[str, float] = defaultdict(float)
    for nid in asc_nodes:
        for k, v in v10.parse_node_stats(v10.RAW_NODES[str(nid)], str(nid)).items():
            agg[k] += v
    for nid in all_nodes:
        for k, v in get_invoker_node_stats(nid).items():
            agg[k] += v
    an_nid = _resolve_anoint_nid(amulet_anoint, geom)
    if an_nid is not None and an_nid not in set(all_nodes):
        for k, v in get_invoker_node_stats(an_nid).items():
            agg[k] += v

    if custom_jewels:
        g_geom = geom if geom is not None else je.get_default_geometry()
        extra: dict[str, float] = {}
        for jw in custom_jewels:
            if jw.corrupt_implicit is not None:
                _apply_jewel_stat(agg, extra, jw.corrupt_implicit.key, jw.corrupt_implicit.value)
            if isinstance(jw, je.TimeLostJewel):
                tl_eval = je.evaluate_time_lost_effects(jw, all_nodes, g_geom, get_invoker_node_stats)
                for sk, sv in tl_eval.scaled_stat_deltas.items():
                    if sk not in TIME_LOST_UNSCALABLE_KEYS:
                        agg[sk] += sv
                for gk, gv in tl_eval.grant_stat_deltas.items():
                    _apply_jewel_stat(agg, extra, gk, gv, is_passive_area=True)
            elif isinstance(jw, je.MegalomaniacJewel):
                mg_eval = je.evaluate_megalomaniac(
                    jw, all_nodes, g_geom, amulet_anoint=amulet_anoint, node_stat_fn=get_invoker_node_stats
                )
                for mk, mv in mg_eval.stat_totals.items():
                    agg[mk] += mv
            elif isinstance(jw, je.AgainstTheDarknessJewel):
                atd_eval = je.evaluate_against_the_darkness(jw, all_nodes, g_geom)
                for ak, av in atd_eval.stat_totals.items():
                    _apply_jewel_stat(agg, extra, ak, av, is_passive_area=True)
            elif isinstance(jw, je.StandardRareJewel):
                for rm in jw.mods:
                    _apply_jewel_stat(agg, extra, rm.stat_key, rm.value)

    gs, gd, gi = gear_attrs
    ts = v10.BASE_STR + int(agg["str"]) + gs
    td = v10.BASE_DEX + int(agg["dex"]) + gd
    ti = v10.BASE_INT + int(agg["int"]) + gi
    for nid in all_nodes:
        if nid in v10.ATTR_NODES:
            ch = travel_map[nid]
            if ch == "str":
                ts += 5
            elif ch == "dex":
                td += 5
            else:
                ti += 5
    if custom_jewels:
        tl_ds, tl_dd, tl_di = prog.compute_time_lost_travel_attr_deltas(
            all_nodes, travel_map, custom_jewels, geom=geom, strict_sockets=False
        )
        ts += tl_ds
        td += tl_dd
        ti += tl_di
    if agg["str_pct"] != 0.0:
        ts = math.floor(ts * (1.0 + agg["str_pct"] / 100.0))
    if agg["dex_pct"] != 0.0:
        td = math.floor(td * (1.0 + agg["dex_pct"] / 100.0))
    if agg["int_pct"] != 0.0:
        ti = math.floor(ti * (1.0 + agg["int_pct"] / 100.0))
    return ts, td, ti


def compute_mom_pool(life: int, avail_mana: float, mom_pct: float) -> float:
    """Extra Life+Mana EHP pool contributed by Mind Over Matter via ``core.sustain_combat.compute_mom_pool``."""
    if life <= 0 or avail_mana <= 0.0 or mom_pct <= 0.0:
        return 0.0
    return max(0.0, sc.compute_mom_pool(float(life), float(avail_mana), float(mom_pct) / 100.0) - float(life))


def compute_falcon_as_pct(tot_dex: int, agg: Mapping[str, float]) -> float:
    if agg.get("falcon_technique", 0.0) <= 0.0:
        return 0.0
    rate = agg.get("falcon_as_rate", 1.0)
    step = max(1, round(agg.get("falcon_as_step", 20.0)))
    cap = agg.get("falcon_as_cap", 12.0)
    return min(float(cap), float(rate) * float(max(0, tot_dex) // step))


# Priority-1 `Despair.txt:21-22,60-204` & `Elemental_Weakness.txt:86`: 1.5s application delay, per-level
# `(mana_cost, duration_s, res_pen_frac, max_enemy_level)` where `max_enemy_level == 0` means uncapped.
DESPAIR_APPLY_DELAY_S: float = 1.5
ELEMENTAL_WEAKNESS_APPLY_DELAY_S: float = 1.5
DESPAIR_LEVEL_TABLE: dict[int, tuple[float, float, float, int]] = {
    9: (89.0, 8.4, 0.41, 47),
    10: (96.0, 8.4, 0.41, 52),
    11: (103.0, 8.4, 0.42, 56),
    12: (110.0, 8.6, 0.43, 61),
    13: (118.0, 8.6, 0.44, 66),
    14: (126.0, 8.6, 0.44, 72),
    15: (134.0, 8.8, 0.45, 74),
    16: (142.0, 8.8, 0.46, 76),
    17: (151.0, 8.8, 0.47, 78),
    18: (160.0, 9.0, 0.47, 0),
    19: (169.0, 9.0, 0.48, 0),
    20: (178.0, 9.0, 0.49, 0),
    21: (188.0, 9.2, 0.50, 0),
    22: (198.0, 9.2, 0.50, 0),
    23: (208.0, 9.2, 0.51, 0),
    24: (219.0, 9.4, 0.52, 0),
    25: (230.0, 9.4, 0.53, 0),
}

# Priority-1 `Blink.txt:12-13,16,50-104` + GGPK `Data/Skills/act_int.lua:1304-1396` (`BlinkPlayer`):
# 60 Spirit, 0 Mana, Must be active in both Weapon Sets. Per-level `(req_level, req_int, base_cd_s, base_dist_m)`.
# Normal `qualityStats`: `+0.5%/Q` Cooldown Recovery Rate (`altQualityStats` travel distance is Gemling-only).
BLINK_LEVEL_TABLE: dict[int, tuple[int, int, float, float]] = {
    8: (26, 48, 4.1, 4.3),
    9: (31, 57, 4.1, 4.4),
    10: (36, 65, 4.0, 4.4),
    11: (41, 74, 4.0, 4.5),
    12: (46, 82, 3.9, 4.5),
    13: (52, 92, 3.9, 4.6),
    14: (58, 103, 3.8, 4.6),
    15: (64, 113, 3.8, 4.7),
    16: (66, 116, 3.7, 4.7),
    17: (72, 126, 3.7, 4.8),
    18: (78, 137, 3.6, 4.8),
    19: (84, 147, 3.6, 4.9),
    20: (90, 157, 3.5, 4.9),
}

# Priority-1 `Keywords.txt:1562-1571`: curse effect multipliers by enemy rarity (15%/30%/50% less on Magic/Rare/Unique).
CURSE_RARITY_MULT: dict[str, float] = {
    "normal": 1.0,
    "magic": 0.85,
    "rare": 0.70,
    "unique": 0.50,
}

# Priority-1 `Blasphemy.txt:73-78,85-114,134-206`: Reserves 60 Spirit per socketed Curse.
# Supported Curses have `(41-47)% less Magnitudes` at Lv8-20 (40% at Lv21).
# Normal qualityStats (0-20Q): Buff `(0-10)% inc Reservation Efficiency` (+0.5%/Q);
# Curse-magnitude quality is Gemling-only `altQualityStats` (excluded for Monk).
BLASPHEMY_LESS_MAG_PCT: dict[int, int] = {
    8: 47,
    9: 46,
    10: 46,
    11: 45,
    12: 45,
    13: 44,
    14: 44,
    15: 43,
    16: 43,
    17: 42,
    18: 42,
    19: 41,
    20: 41,
    21: 40,
    22: 40,
    23: 39,
    24: 39,
    25: 38,
}

# Priority-1 `Elemental_Weakness.txt:169-310`: per-level
# `(mana_cost, duration_s, ele_res_pen_frac, max_enemy_level)` where `max_enemy_level == 0` means uncapped.
ELEMENTAL_WEAKNESS_LEVEL_TABLE: dict[int, tuple[float, float, float, int]] = {
    7: (76.0, 8.2, 0.46, 39),
    8: (82.0, 8.2, 0.47, 43),
    9: (89.0, 8.4, 0.48, 47),
    10: (96.0, 8.4, 0.49, 52),
    11: (103.0, 8.4, 0.50, 56),
    12: (110.0, 8.6, 0.51, 61),
    13: (118.0, 8.6, 0.52, 66),
    14: (126.0, 8.6, 0.53, 72),
    15: (134.0, 8.8, 0.54, 74),
    16: (142.0, 8.8, 0.55, 76),
    17: (151.0, 8.8, 0.56, 78),
    18: (160.0, 9.0, 0.57, 0),
    19: (169.0, 9.0, 0.58, 0),
    20: (178.0, 9.0, 0.59, 0),
    21: (188.0, 9.2, 0.60, 0),
    22: (198.0, 9.2, 0.61, 0),
    23: (208.0, 9.2, 0.62, 0),
    24: (219.0, 9.4, 0.63, 0),
    25: (230.0, 9.4, 0.64, 0),
}

# Priority-1 `Skills/other.lua:27521-27640`: per-level Decay inflicted by non-Herald Attack Hits (Lv1..35).
# Verified live PoB2 v0.26.0 (`CalcActiveSkill.lua:843-862`, `CalcOffence.lua:2706-2707`):
# `HeraldOfChayulaPlayer` statSets[2] (`Explosion`) overrides base critChance to `14.0%` on all levels!
HERALD_OF_CHAYULA_EXPLOSION_BASE_CRIT: float = 14.0
HERALD_OF_CHAYULA_DECAY_TABLE: dict[int, float] = {
    1: 4.0,
    2: 5.0,
    3: 7.0,
    4: 10.0,
    5: 12.0,
    6: 15.0,
    7: 18.0,
    8: 21.0,
    9: 25.0,
    10: 29.0,
    11: 34.0,
    12: 39.0,
    13: 45.0,
    14: 51.0,
    15: 58.0,
    16: 66.0,
    17: 75.0,
    18: 85.0,
    19: 95.0,
    20: 108.0,
    21: 121.0,
    22: 136.0,
    23: 153.0,
    24: 173.0,
    25: 194.0,
    26: 218.0,
    27: 244.0,
    28: 274.0,
    29: 308.0,
    30: 346.0,
    31: 389.0,
    32: 437.0,
    33: 491.0,
    34: 552.0,
    35: 621.0,
}

# Priority-1 `Skills/act_int.lua:32085-32210` (`WhirlingBladesPlayer`): additionalAttackTime=0.60, 200% more Impale Mag.
WHIRLING_BLADES_AD_TABLE: dict[int, float] = {
    1: 0.30,
    2: 0.33,
    3: 0.36,
    4: 0.40,
    5: 0.43,
    6: 0.46,
    7: 0.49,
    8: 0.52,
    9: 0.54,
    10: 0.57,
    11: 0.59,
    12: 0.62,
    13: 0.65,
    14: 0.68,
    15: 0.71,
    16: 0.74,
    17: 0.77,
    18: 0.80,
    19: 0.84,
    20: 0.87,
    21: 0.91,
    22: 0.94,
    23: 0.98,
    24: 1.03,
    25: 1.07,
    26: 1.11,
    27: 1.16,
    28: 1.21,
    29: 1.26,
    30: 1.31,
    31: 1.37,
    32: 1.43,
    33: 1.49,
    34: 1.55,
    35: 1.61,
}
WHIRLING_BLADES_MANA_TABLE: dict[int, float] = {
    1: 10.0,
    2: 12.0,
    3: 14.0,
    4: 16.0,
    5: 18.0,
    6: 20.0,
    7: 22.0,
    8: 25.0,
    9: 27.0,
    10: 30.0,
    11: 33.0,
    12: 36.0,
    13: 40.0,
    14: 44.0,
    15: 48.0,
    16: 52.0,
    17: 56.0,
    18: 61.0,
    19: 66.0,
    20: 71.0,
    21: 77.0,
    22: 83.0,
    23: 89.0,
    24: 96.0,
    25: 103.0,
    26: 111.0,
    27: 119.0,
    28: 128.0,
    29: 137.0,
    30: 147.0,
    31: 157.0,
    32: 167.0,
    33: 179.0,
    34: 191.0,
    35: 204.0,
}

# Priority-1 `Skills/act_int.lua:24415-24722` (`BladeVortexPlayer`): 200% base AS (x1.30 DW), max 50 blades, 1.50 rev/s.
BLADE_VORTEX_AD_TABLE: dict[int, float] = {
    1: 0.08,
    2: 0.09,
    3: 0.10,
    4: 0.10,
    5: 0.11,
    6: 0.12,
    7: 0.13,
    8: 0.14,
    9: 0.14,
    10: 0.15,
    11: 0.15,
    12: 0.16,
    13: 0.16,
    14: 0.17,
    15: 0.18,
    16: 0.18,
    17: 0.19,
    18: 0.20,
    19: 0.20,
    20: 0.21,
    21: 0.22,
    22: 0.23,
    23: 0.23,
    24: 0.24,
    25: 0.25,
    26: 0.26,
    27: 0.27,
    28: 0.27,
    29: 0.28,
    30: 0.29,
    31: 0.30,
    32: 0.31,
    33: 0.32,
    34: 0.33,
    35: 0.34,
}
BLADE_VORTEX_MAX_HITS_TABLE: dict[int, float] = {
    1: 5.0,
    2: 5.0,
    3: 5.0,
    4: 5.0,
    5: 5.0,
    6: 5.0,
    7: 6.0,
    8: 6.0,
    9: 6.0,
    10: 6.0,
    11: 6.0,
    12: 6.0,
    13: 7.0,
    14: 7.0,
    15: 7.0,
    16: 7.0,
    17: 7.0,
    18: 7.0,
    19: 8.0,
    20: 8.0,
    21: 8.0,
    22: 8.0,
    23: 8.0,
    24: 8.0,
    25: 9.0,
    26: 9.0,
    27: 9.0,
    28: 9.0,
    29: 9.0,
    30: 9.0,
    31: 10.0,
    32: 10.0,
    33: 10.0,
    34: 10.0,
    35: 10.0,
}
BLADE_VORTEX_MANA_S_TABLE: dict[int, float] = {
    lv: round(mpm / 60.0, 4)
    for lv, mpm in {
        1: 242.0,
        2: 279.0,
        3: 320.0,
        4: 364.0,
        5: 410.0,
        6: 460.0,
        7: 514.0,
        8: 571.0,
        9: 632.0,
        10: 697.0,
        11: 766.0,
        12: 840.0,
        13: 919.0,
        14: 1003.0,
        15: 1093.0,
        16: 1188.0,
        17: 1290.0,
        18: 1397.0,
        19: 1512.0,
        20: 1634.0,
        21: 1763.0,
        22: 1900.0,
        23: 2046.0,
        24: 2200.0,
        25: 2364.0,
        26: 2538.0,
        27: 2722.0,
        28: 2917.0,
        29: 3124.0,
        30: 3343.0,
        31: 3575.0,
        32: 3820.0,
        33: 4080.0,
        34: 4355.0,
        35: 4646.0,
    }.items()
}

# Priority-1 `Skills/act_int.lua:27350-27558` (`EtherealKnivesPlayer`): 75% AS, Stealth Spectral Impale without breaking Stealth.
ETHEREAL_KNIVES_STD_AD_TABLE: dict[int, float] = {
    1: 0.30,
    2: 0.33,
    3: 0.36,
    4: 0.39,
    5: 0.42,
    6: 0.45,
    7: 0.48,
    8: 0.51,
    9: 0.53,
    10: 0.55,
    11: 0.57,
    12: 0.60,
    13: 0.62,
    14: 0.64,
    15: 0.67,
    16: 0.69,
    17: 0.72,
    18: 0.74,
    19: 0.77,
    20: 0.79,
    21: 0.82,
    22: 0.84,
    23: 0.87,
    24: 0.90,
    25: 0.93,
    26: 0.96,
    27: 0.99,
    28: 1.03,
    29: 1.06,
    30: 1.10,
    31: 1.13,
    32: 1.17,
    33: 1.21,
    34: 1.25,
    35: 1.29,
}
ETHEREAL_KNIVES_STEALTH_AD_TABLE: dict[int, float] = {
    1: 1.05,
    2: 1.16,
    3: 1.27,
    4: 1.38,
    5: 1.49,
    6: 1.60,
    7: 1.71,
    8: 1.81,
    9: 1.89,
    10: 1.98,
    11: 2.07,
    12: 2.17,
    13: 2.26,
    14: 2.36,
    15: 2.47,
    16: 2.58,
    17: 2.69,
    18: 2.80,
    19: 2.92,
    20: 3.05,
    21: 3.17,
    22: 3.31,
    23: 3.45,
    24: 3.59,
    25: 3.74,
    26: 3.90,
    27: 4.06,
    28: 4.23,
    29: 4.41,
    30: 4.60,
    31: 4.79,
    32: 4.99,
    33: 5.20,
    34: 5.42,
    35: 5.65,
}
ETHEREAL_KNIVES_PROJ_TABLE: dict[int, int] = {
    lv: (10 if lv < 10 else (11 if lv < 18 else (12 if lv < 28 else 13))) for lv in range(1, 36)
}
ETHEREAL_KNIVES_MANA_TABLE: dict[int, float] = {
    1: 5.0,
    2: 6.0,
    3: 7.0,
    4: 7.0,
    5: 8.0,
    6: 10.0,
    7: 11.0,
    8: 12.0,
    9: 13.0,
    10: 15.0,
    11: 16.0,
    12: 18.0,
    13: 20.0,
    14: 21.0,
    15: 23.0,
    16: 26.0,
    17: 28.0,
    18: 30.0,
    19: 33.0,
    20: 35.0,
    21: 38.0,
    22: 41.0,
    23: 44.0,
    24: 48.0,
    25: 51.0,
    26: 55.0,
    27: 59.0,
    28: 63.0,
    29: 68.0,
    30: 73.0,
    31: 78.0,
    32: 83.0,
    33: 89.0,
    34: 95.0,
    35: 101.0,
}

# Priority-1 `Skills/act_int.lua:30420-30652` (`ShadowExtractionPlayer` + `ShadowExtractionBackstabPlayer`): 55% AS.
SHADOW_EXTRACTION_AD_TABLE: dict[int, float] = {
    1: 0.60,
    2: 0.66,
    3: 0.73,
    4: 0.79,
    5: 0.85,
    6: 0.92,
    7: 0.98,
    8: 1.04,
    9: 1.09,
    10: 1.15,
    11: 1.21,
    12: 1.27,
    13: 1.33,
    14: 1.40,
    15: 1.47,
    16: 1.54,
    17: 1.62,
    18: 1.70,
    19: 1.78,
    20: 1.87,
    21: 1.96,
    22: 2.06,
    23: 2.17,
    24: 2.27,
    25: 2.39,
    26: 2.51,
    27: 2.63,
    28: 2.76,
    29: 2.90,
    30: 3.05,
    31: 3.20,
    32: 3.36,
    33: 3.53,
    34: 3.71,
    35: 3.89,
}
SHADOW_EXTRACTION_BACKSTAB_AD_TABLE: dict[int, float] = {
    1: 0.90,
    2: 0.99,
    3: 1.09,
    4: 1.19,
    5: 1.28,
    6: 1.38,
    7: 1.47,
    8: 1.56,
    9: 1.64,
    10: 1.72,
    11: 1.81,
    12: 1.90,
    13: 1.99,
    14: 2.09,
    15: 2.20,
    16: 2.31,
    17: 2.42,
    18: 2.55,
    19: 2.67,
    20: 2.81,
    21: 2.95,
    22: 3.09,
    23: 3.25,
    24: 3.41,
    25: 3.58,
    26: 3.76,
    27: 3.95,
    28: 4.15,
    29: 4.35,
    30: 4.57,
    31: 4.80,
    32: 5.04,
    33: 5.29,
    34: 5.56,
    35: 5.84,
}
SHADOW_EXTRACTION_MANA_TABLE: dict[int, float] = {
    1: 12.0,
    2: 14.0,
    3: 16.0,
    4: 18.0,
    5: 20.0,
    6: 23.0,
    7: 25.0,
    8: 28.0,
    9: 31.0,
    10: 35.0,
    11: 38.0,
    12: 42.0,
    13: 46.0,
    14: 50.0,
    15: 55.0,
    16: 59.0,
    17: 65.0,
    18: 70.0,
    19: 76.0,
    20: 82.0,
    21: 88.0,
    22: 95.0,
    23: 103.0,
    24: 110.0,
    25: 119.0,
    26: 127.0,
    27: 137.0,
    28: 147.0,
    29: 157.0,
    30: 168.0,
    31: 180.0,
    32: 192.0,
    33: 205.0,
    34: 219.0,
    35: 234.0,
}


def compute_killer_instinct_uptimes(
    es: int,
    overflow_es: int,
    ev_chance: float,
    chaos_res: int,
    use_meditate: bool,
    *,
    is_ci: bool = False,
    always_low_life: bool = False,
) -> tuple[float, float]:
    """Return `(full_life_uptime, low_life_uptime)` for Killer Instinct (`56453`).

    CRITICAL-4: A Chaos Inoculation character has 1/1 Life and is ALWAYS on Full Life while alive.
    Per `Cowards_Legacy.txt:77-78,396`, Coward's Legacy sets "You count as on Low Life" (`1.0`),
    which stacks simultaneously with Full Life under CI.
    """
    if is_ci:
        return 1.0, (1.0 if always_low_life else 0.0)
    eff_es = float(overflow_es if use_meditate else es)
    es_prot = min(1.0, max(0.0, eff_es) / 3500.0)
    ev_prot = max(0.0, min(0.95, float(ev_chance)))
    chaos_pen = 0.004 * max(0, 75 - int(chaos_res))
    off_full_no_es = 0.65 * (1.0 - 0.55 * ev_prot) + chaos_pen
    off_full_high_es = 0.15 + 0.10 * (1.0 - ev_prot) + chaos_pen
    off_full = off_full_no_es * (1.0 - es_prot) + off_full_high_es * es_prot
    full_life_uptime = round(max(0.20, min(0.85, 1.0 - off_full)), 4)
    low_life_uptime = 1.0 if always_low_life else round(min(0.05, 0.05 * (1.0 - full_life_uptime)), 4)
    return full_life_uptime, low_life_uptime


def can_reset_shroud_on_kill(
    *,
    shroud_uses: int,
    in_stealth: bool,
    reset_mode: str,
    is_ambush_swing: bool,
    source_skill: str = "primary",
) -> bool:
    """Return True if a kill resets Shroud's cooldown (`Shroud.txt:83-85`, `Version_1.0.0c.txt:87`).

    Per 1.0.0c (`Version_1.0.0c.txt:87`): "Fixed a bug where Shroud's damage was able to
    reset its own cooldown if it killed an enemy." Rejects `source_skill == "shroud"`.
    """
    if source_skill.strip().lower() == "shroud":
        return False
    if shroud_uses != 0 or in_stealth or reset_mode == "never":
        return False
    return not (reset_mode == "non_ambush_only" and is_ambush_swing)


def apply_lunaris_conversion(
    bp: float, bc: float, amb: bool, lunaris_boost: bool, is_shade: bool
) -> tuple[float, float, bool]:
    """PoE2 1.0 Lunaris Boosted converts 100% Phys->Cold ONLY on player's Ambushing Strike, never Shade echoes."""
    is_emp_lunaris = bool(amb and lunaris_boost and not is_shade)
    if is_emp_lunaris:
        return 0.0, bc + bp, True
    return bp, bc, False


@dataclass
class AilmentTracker(sc.AilmentTracker):
    """Invoker adapter over ``core.sustain_combat.AilmentTracker`` with real Lv82 Pinnacle thresholds & Harness 20%."""

    harness_inc_per_ailment: float = 20.0

    def __init__(
        self,
        boss_ail_thresh: float | None = None,
        *,
        ailment_threshold: float | None = None,
        poise_threshold: float | None = None,
        boss_poise_mult: float | None = None,
        harness_inc_per_ailment: float = 20.0,
        **kwargs: object,
    ) -> None:
        mon82_def = mech.monster_stats(82, "pinnacle")
        if boss_ail_thresh is not None:
            ail_th = float(boss_ail_thresh)
            poise_th = float(boss_ail_thresh) if poise_threshold is None else float(poise_threshold)
            poise_m = 1.0 if boss_poise_mult is None else float(boss_poise_mult)
        else:
            # Priority-1/2 Lv82 Pinnacle thresholds (`Misc.lua:13-14`, `CalcOffence.lua:5334,5939`):
            # ailment_threshold=71,303; poise_threshold=236,905 * 56.28 = 13,333,013!
            ail_th = float(mon82_def.ailment_threshold) if ailment_threshold is None else float(ailment_threshold)
            poise_th = float(mon82_def.poise_threshold) if poise_threshold is None else float(poise_threshold)
            poise_m = float(mon82_def.poise_threshold_mult) if boss_poise_mult is None else float(boss_poise_mult)
        super().__init__(
            ailment_threshold=ail_th,
            poise_threshold=poise_th,
            boss_poise_mult=poise_m,
            **kwargs,  # type: ignore[arg-type]
        )
        self.harness_inc_per_ailment = float(harness_inc_per_ailment)

    def taken_and_harness(self, now_t: float) -> tuple[float, float, float]:
        """Return ``(enemy_dmg_taken_mult, harness_generic_inc_add, exp_ailment_count)`` at timestamp ``now_t``."""
        p_sh = self._shock_prob_fast(now_t)
        taken = 1.0 + p_sh * self.shock_val
        ig_ev = self.ignite_events
        if not ig_ev:
            p_ig = 0.0
        elif ig_ev[-1][1] == 0.0 and (ig_ev[-1][0] - 5.0) - 1e-9 <= now_t < ig_ev[-1][0] - 1e-9:
            p_ig = 1.0
        else:
            p_ig = self._queue_prob(ig_ev, now_t, 5.0)
        cw = self.chill_windows
        if cw:
            lst, lex = cw[-1]
            if lst - 1e-9 <= now_t < lex - 1e-9:
                chill_on = True
            elif now_t >= lex - 1e-9 and len(cw) == 1:
                chill_on = False
            else:
                chill_on = len(cw) > 1 and self._in_any_window(cw, now_t)
        else:
            chill_on = False
        if not chill_on:
            cgw = self.chilled_ground_windows
            if cgw:
                lst, lex = cgw[-1]
                if lst - 1e-9 <= now_t < lex - 1e-9:
                    chill_on = True
                elif now_t >= self.chilled_ground_until_t - 1e-9:
                    chill_on = False
                else:
                    chill_on = len(cgw) > 1 and self._in_any_window(cgw, now_t)
        fw = self.freeze_windows
        if fw:
            lst, lex = fw[-1]
            if lst - 1e-9 <= now_t < lex - 1e-9:
                frz_on = True
            elif now_t >= self.freeze_until_t - 1e-9:
                frz_on = False
            else:
                frz_on = len(fw) > 1 and self._in_any_window(fw, now_t)
        else:
            frz_on = False
        exp_ail = (1.0 if chill_on else 0.0) + (1.0 if frz_on else 0.0) + p_sh + p_ig
        harness_add = (self.harness_inc_per_ailment * exp_ail) if self.has_harness else 0.0
        return taken, harness_add, exp_ail


def estimate_pob_default_total_ehp(
    *,
    life: float,
    energy_shield: float,
    armour: float,
    evade_chance: float,
    deflect_chance: float = 0.0,
    deflect_effect: float = 0.40,
    fire_res_pct: float = 75.0,
    cold_res_pct: float = 75.0,
    light_res_pct: float = 75.0,
    chaos_res_pct: float = 0.0,
    phys_taken_as_fire_pct: float = 0.0,
    chaos_inoculation: bool = False,
    mom_pool: float = 0.0,
    pinnacle_pen_pct: float = 3.0,
    enemy_hit_base: float = 2022.0,
) -> float:
    """Simulator estimate of PoB2 v0.26.0 default TotalEHP (Average luck, Pinnacle).

    Mirrors ``CalcDefence.lua:2202-3399``, ``ConfigOptions.lua:2130-2139``, and
    ``Data.lua:308`` (``EHPUnluckyWorstOf=1``, equal Phys/Fire/Cold/Light weights
    plus ``0.4x`` Chaos weight, ``pinnacleBossPen = 15/5 = 3%``, 2x Chaos damage
    against ES, 5% enemy crit with +30% bonus scaled by ``(1 - evade_chance)``,
    and static unbuffed combat stats).

    NOTE: This is a search-time simulator estimate ONLY, NEVER authoritative proof;
    final acceptance and live publish require actual raw headless PoB2 measurement.
    """
    ev_c = max(0.0, min(0.95, float(evade_chance)))
    crit_eff = 1.0 + 0.05 * (1.0 - ev_c) * 0.30
    p_shift = max(0.0, min(1.0, float(phys_taken_as_fire_pct) / 100.0))
    d_base = max(1.0, float(enemy_hit_base))
    phys_after_shift = d_base * (1.0 - p_shift)
    arm_v = max(0.0, float(armour))
    arm_pdr = min(0.90, arm_v / (arm_v + 10.0 * phys_after_shift)) if (arm_v > 0.0 and phys_after_shift > 0.0) else 0.0
    phys_taken = phys_after_shift * (1.0 - arm_pdr) * crit_eff
    fire_taken = (
        (d_base + d_base * p_shift) * max(0.0, 1.0 - (float(fire_res_pct) - pinnacle_pen_pct) / 100.0) * crit_eff
    )
    cold_taken = d_base * max(0.0, 1.0 - (float(cold_res_pct) - pinnacle_pen_pct) / 100.0) * crit_eff
    light_taken = d_base * max(0.0, 1.0 - (float(light_res_pct) - pinnacle_pen_pct) / 100.0) * crit_eff
    chaos_taken = 0.0 if chaos_inoculation else (0.4 * d_base * max(0.0, 1.0 - float(chaos_res_pct) / 100.0) * crit_eff)
    def_c = max(0.0, min(1.0, float(deflect_chance)))
    deflect_mult = 1.0 - def_c * max(0.0, min(1.0, float(deflect_effect)))
    es_dmg = (phys_taken + fire_taken + cold_taken + light_taken + 2.0 * chaos_taken) * deflect_mult
    life_dmg = (phys_taken + fire_taken + cold_taken + light_taken + chaos_taken) * deflect_mult
    eff_life = max(0.0, float(life)) + max(0.0, float(mom_pool))
    hits_es = max(0.0, float(energy_shield)) / es_dmg if es_dmg > 1e-9 else 0.0
    hits_life = eff_life / life_dmg if life_dmg > 1e-9 else 0.0
    return ((hits_es + hits_life) / max(0.05, 1.0 - ev_c)) * (4.4 * d_base)


def meets_defense_pool_floor(res: Mapping | None, tier: str) -> bool:
    if res is None:
        return False
    floor = POOL_FLOORS.get(tier)
    if floor is None:
        raise KeyError(f"Unknown tier {tier!r} for defense pool floor")
    return float(res["defenses"]["pool"]) >= float(floor)


def meets_sim_ehp_floor(res: Mapping | None, tier: str) -> bool:
    """Return True iff simulator PoB-default TotalEHP estimate clears the stage search floor."""
    if res is None:
        return False
    floor = SIM_EHP_FLOORS.get(tier)
    if floor is None:
        raise KeyError(f"Unknown tier {tier!r} for simulator EHP floor")
    if floor <= 0.0:
        return True
    ehp_est = res.get("defenses", {}).get("pob_default_total_ehp_est")
    if ehp_est is None:
        return False
    return float(ehp_est) >= float(floor)


def step_ee_cooldown_prob(
    cd_events: list[tuple[float, float]],
    now_t: float,
    cd_s: float,
    p_swing_crit: float,
) -> float:
    """Exact probabilistic Elemental Expression cooldown step across discrete swings.

    Tracks active cooldown probability mass in ``cd_events`` as ``(expires_at, prob_mass)``
    so partial hit/crit probabilities consume cooldown strictly in proportion to trigger probability
    (e.g., two 20%-trigger swings inside one cooldown yield ``0.20 + 0.80 * 0.20 = 0.36``).
    """
    if cd_events:
        cutoff = now_t + 1e-9
        # Filter the full list so unsorted/non-monotonic expiry times are handled identically to monotonic ones.
        cd_events[:] = [(exp_t, pm) for exp_t, pm in cd_events if exp_t > cutoff]
    p_busy = sum(pm for _, pm in cd_events)
    p_ready = max(0.0, 1.0 - p_busy)
    p_trig = p_ready * max(0.0, min(1.0, float(p_swing_crit)))
    if p_trig > 0.0:
        cd_events.append((now_t + cd_s, p_trig))
    return p_trig


_ORIG_STEP_EE_COOLDOWN_PROB = step_ee_cooldown_prob


def _select_ee_profile(
    sa_supports: Sequence[str],
    ee_profile_key: str | None = None,
) -> tuple[str, dict]:
    """Select a legal PoE2 1.0 Elemental Expression support profile respecting Lineage uniqueness."""
    sa_lineage = {gm._norm_key(s) for s in sa_supports if gm.get_gem_meta(s).is_lineage}
    key = ee_profile_key or "ee_default_5link"
    prof = EE_SUPPORT_PROFILES[key]
    if prof["rakiata"] and gm._norm_key("Rakiata's Flow") in sa_lineage:
        key = "ee_default_5link"
        prof = EE_SUPPORT_PROFILES[key]
    return key, prof


def _pob2_staged_mana_cost(
    base_cost: float,
    support_mana_mult: float,
    *,
    inc_pct: float = 0.0,
    more_type_mult: float = 1.0,
    more_cost_mult: float = 1.0,
    cost_eff_pct: float = 0.0,
    life_conv_frac: float = 0.0,
) -> float:
    """PoB2 staged upfront Mana cost rounding (`Modules/CalcOffence.lua:2396-2505`).

    Applies support mana multiplier (`floor`), `% inc/red Cost` (`ceil` if `<0` else `floor`),
    type-specific `more/less Mana Cost` (e.g., Eldritch Battery `2.0x`), generic `more/less Cost`
    (e.g., Efficiency II `0.60x`), Cost Efficiency (`round`), and Life-cost conversion (`floor`).
    """
    if base_cost <= 0.0:
        return 0.0
    c = float(math.floor(base_cost * support_mana_mult + 1e-9))
    if inc_pct < 0.0:
        c = float(max(0, math.ceil((1.0 + inc_pct / 100.0) * c - 1e-9)))
    elif inc_pct > 0.0:
        c = float(max(0, math.floor((1.0 + inc_pct / 100.0) * c + 1e-9)))
    if more_type_mult < 1.0:
        c = float(max(0, math.ceil(more_type_mult * c - 1e-9)))
    elif more_type_mult > 1.0:
        c = float(max(0, math.floor(more_type_mult * c + 1e-9)))
    if more_cost_mult < 1.0:
        c = float(max(0, math.ceil(more_cost_mult * c - 1e-9)))
    elif more_cost_mult > 1.0:
        c = float(max(0, math.floor(more_cost_mult * c + 1e-9)))
    eff = max(0.1, 1.0 + cost_eff_pct / 100.0)
    c = float(max(0, int(mech.lua_round(c / eff))))
    if life_conv_frac > 0.0:
        c = float(max(0, math.floor((1.0 - min(1.0, life_conv_frac)) * c + 1e-9)))
    return c


def _freeze_profile(
    life: float,
    poise: float,
    buildup: float,
    total: float,
    cold: float,
    rolls: dict[str, float],
    can_freeze: bool,
) -> dict:
    """Unbuffed per-hand strike against a normal monster, before Darkness or Ice Bite.

    The ratio compares buildup to damage as a fraction of full life. At 1.0
    it freezes by lethal damage even without any overkill, provided that the
    same damage mix is maintained. Actual pack results count other hits too.
    """
    if total <= 0 or not can_freeze:
        return {}
    share = cold / total
    per_cold = mech.freeze_buildup_fraction(1.0, poise, buildup)
    if per_cold <= 0:
        return {}
    return {
        "normal_hp": life,
        "normal_poise": poise,
        "cold_share": round(share, 6),
        "buildup_multiplier": round(buildup, 5),
        "cold_required": round(1.0 / per_cold, 2),
        "required_cold_share_without_overkill": round(1.0 / (life * per_cold), 6),
        "buildup_at_lethal_damage": share * life * per_cold,
        "cold_per_hand": {k: round(v, 2) for k, v in rolls.items()},
        "buildup_per_hand_at_double_threshold": {
            k: round(mech.freeze_buildup_fraction(v, 2 * poise, buildup), 6) for k, v in rolls.items()
        },
    }


def eval_active_ignites_step(
    active_ignites: list[tuple[float, float, float]],
    t_start: float,
    dt_s: float,
) -> tuple[float, float]:
    """Exact piecewise-constant strongest-only Ignite coverage & base DoT energy over ``[t_start, t_start + dt_s]``.

    Prunes expired Ignites (``exp_t <= t_start + 1e-9``) in place and integrates across exact sorted expiry
    breakpoints so overlapping Ignites (e.g. expiring at ``0.4s`` and ``0.6s`` within a ``1.0s`` step) yield
    deterministic coverage ``min(dt_s, max_ignite_rem)`` (``0.60s``, NEVER an inflated independent-probability product).
    Returns ``(ignited_dt, ign_energy)``.
    """
    if active_ignites:
        active_ignites[:] = [x for x in active_ignites if x[0] > t_start + 1e-9]
    if not active_ignites or dt_s <= 0.0:
        return 0.0, 0.0
    t_end = t_start + dt_s
    cuts = [t_start, t_end]
    for exp_t, _b_dps, _p_w in active_ignites:
        if t_start + 1e-9 < exp_t < t_end - 1e-9:
            cuts.append(exp_t)
    cuts.sort()
    ignited_dt = 0.0
    ign_energy = 0.0
    prev_t = cuts[0]
    for next_t in cuts[1:]:
        sub_dt = next_t - prev_t
        if sub_dt <= 1e-9:
            continue
        rem_p = 1.0
        sub_dps = 0.0
        for exp_t, b_dps, p_w in active_ignites:
            if exp_t < next_t - 1e-9:
                continue
            sub_dps += rem_p * p_w * b_dps
            rem_p *= 1.0 - p_w
            if rem_p <= 1e-9:
                break
        ignited_dt += (1.0 - rem_p) * sub_dt
        ign_energy += sub_dps * sub_dt
        prev_t = next_t
    return ignited_dt, ign_energy


def eval_v7_build(
    node_ids: Sequence[str],
    variant_key: str,
    tier: str,
    sup_key: str,
    detailed: bool = False,
    empty_start: bool = False,
    lavianga_roll_pct: float = 75.0,
    attr_split_override: tuple[int, int, int] | None = None,
    enforce_pool_floor: bool = False,
    blind_chance_override: float | None = None,
    shroud_blinds: bool = True,
    shroud_in_hit_range: bool = True,
    full_life_uptime_override: float | None = None,
    jewel_loadout: Sequence[je.Jewel] | None = None,
    disconnected_nodes: Sequence[str] = (),
    amulet_anoint: str | None = "Celestial Concoction",
    enforce_jewel_price_caps: bool = True,
    enforce_jewel_tier_budget: bool | None = None,
    enforce_jewel_obtainability: bool = True,
    jewel_market_evidence: je.JewelMarketEvidence | None = None,
    travel_map: Mapping[str, str] | None = None,
    travel_map_override: Mapping[str, str] | None = None,
    geom: je.PassiveTreeGeometry | None = None,
    karui_lesson: Literal["rakiata", "kaom"] = "rakiata",
    ee_support_profile: str | None = None,
    ee_quality: int = 0,
    asc_overrides: Mapping[str, bool] | None = None,
    boss_enemy_power: int = 20,
    use_solar_amulet: bool | None = None,
    weapon_base: str | None = None,
    oh_weapon_base: str | None = None,
    ring_polcirkeln: bool = False,
    extra_spirit_buff: Literal["none", "attrition", "elemental_conflux"] = "none",
    use_herald_of_ice: bool = True,
    gear_suffix_profile: str = "balanced",
    sa_supports_override: Sequence[str] | None = None,
    utility_supports: Mapping[str, object] | None = None,
    herald_mode: Literal["ice", "thunder", "ash", "blood", "none"] = "ice",
    use_wind_dancer: bool = True,
    use_ghost_dance: bool = True,
    clarity_tier: int | None = None,
    precision_tier: int = 0,
    use_her_decl: bool | None = None,
    use_cloak: bool | None = None,
    weapon_style: str | None = None,
    amulet_mode: str | None = None,
    body_mode_override: str | None = None,
    helm_mode_override: str | None = None,
    boots_mode: str = "rare",
    belt_mode: str = "default",
    ring_original_sin: bool = False,
    ring_blackflame: bool = False,
    use_belmunds_bane: bool = False,
    meta_trigger_mode: Literal["none", "coea_comet", "coc_comet"] = "none",
    meta_comet_supports: Sequence[str] | None = None,
    blink_support_mode: Literal["none", "cdr2", "uhtred"] = "none",
    use_volatile_shades: bool = False,
    use_frozen_spite: bool = False,
    rune_profile: str = "default",
    mageblood_preset: str = "crit_res",
    special_variant: str | None = None,
    special_variant_removed_affix_index: int | None = None,
    use_lavianga: bool | None = None,
    utility_gem_lv_cap: int | None = None,
    clear_skill_mode: Literal["shadow_assault", "blade_of_night", "whirling_blades"] = "shadow_assault",
    boss_skill_mode: Literal["shadow_assault", "chayula_decay_bv_wb"] = "shadow_assault",
    use_wb_glory_battery: bool = False,
    use_blade_vortex: bool = False,
    use_hoc_decay_support: bool = True,
    use_ethereal_knives: bool = False,
    use_shadow_extraction: bool = False,
    use_hollow_form: bool = False,
    bon_supports_override: Sequence[str] | None = None,
    bon_quality: int = 20,
    herald_supports_override: Sequence[str] | None = None,
    shroud_reset_mode: Literal["break_on_use", "non_ambush_only", "never"] = "break_on_use",
    bon_entry_dist_m: float = 0.0,
    ambush_trials: int = 0,
    ambush_trial_offset: int = 0,
    ascendancy: str | None = None,
    asc_nodes_override: Sequence[str] | None = None,
    belt_cowards_legacy: bool = False,
    fists_preset: str | None = None,
    use_jagged_edge: bool = False,
    use_rune_of_renown: bool | None = None,
    use_despair: bool = False,
    use_blink: bool = False,
    blink_level: int | None = None,
    blink_quality: int = 20,
    use_blasphemy_curse: bool = False,
    blasphemy_curse: str | None = None,
    blasphemy_quality: int = 20,
    lucid_flame: Literal["purple", "blue", "red"] = "purple",
    threads_of_chaos: Literal["none", "ignite", "freeze", "shock", "unravelling"] = "none",
    archon_quality: int = 0,
    itb_supports: Sequence[str] | None = None,
    archon_supports: Sequence[str] | None = None,
    use_withering_presence: bool = False,
    withering_presence_prolonged: bool = False,
    _ttk_22m_only: bool = False,
    _skip_uptimes: bool = False,
    skip_diagnostics: bool = False,
) -> dict | None:
    """Evaluate an Invoker Dagger build under verified PoE2 1.0 mechanics with Bossing/Clearing split."""
    vc = V7_VARIANTS[variant_key]
    eff_clear_mode = (clear_skill_mode or "shadow_assault").strip().lower()
    if eff_clear_mode not in ("shadow_assault", "blade_of_night", "whirling_blades"):
        return None
    eff_boss_mode = (boss_skill_mode or "shadow_assault").strip().lower()
    if eff_boss_mode not in ("shadow_assault", "chayula_decay_bv_wb"):
        return None
    eff_use_blade_vortex = bool(use_blade_vortex or eff_boss_mode == "chayula_decay_bv_wb")
    eff_use_wb_battery = bool(use_wb_glory_battery or eff_boss_mode == "chayula_decay_bv_wb")
    bon_sp: dict | None = None
    if eff_clear_mode == "blade_of_night":
        raw_bon_sups = list(
            bon_supports_override
            if bon_supports_override is not None
            else DEFAULT_BON_SUPPORTS_BY_TIER.get(tier, DEFAULT_BON_SUPPORTS_BY_TIER["late"])
        )
        # Mirror `resolve_endgame_skill_bar_config`'s Frozen Spite substitution BEFORE building `bon_sp`
        # so the damage/cost/freeze profile matches the exported 5-support Blade of Night bar 1-to-1!
        if use_frozen_spite and "Frozen Spite" not in raw_bon_sups:
            if len(raw_bon_sups) < 5:
                raw_bon_sups.append("Frozen Spite")
            else:
                raw_bon_sups[-1] = "Frozen Spite"
        try:
            bon_sp = build_bon_support_profile(raw_bon_sups, tier=tier)
        except ValueError:
            return None
    if sa_supports_override is not None:
        try:
            sp = build_sa_support_profile(sa_supports_override, tier=tier)
        except ValueError:
            return None
        resolved_sup_key = canonical_sa_support_key(sp["supports"], tier=tier, preferred_key=sup_key)
    elif sup_key in V7_SUPPORT_PROFILES:
        sp = V7_SUPPORT_PROFILES[sup_key]
        if tier not in sp["tiers"]:
            return None
        resolved_sup_key = sup_key
    else:
        decoded_sups = _decode_canonical_sa_support_key(sup_key)
        if decoded_sups is None:
            raise KeyError(sup_key)
        try:
            sp = build_sa_support_profile(decoded_sups, tier=tier)
        except ValueError:
            return None
        resolved_sup_key = canonical_sa_support_key(sp["supports"], tier=tier, preferred_key=sup_key)
    lv = TIER_LEVELS[tier]
    is_early = tier == "early"
    is_chase = tier == "chase"

    # Resolve Monk Ascendancy (Invoker / Acolyte of Chayula / Martial Artist; open fair competition)
    ov = asc_overrides or {}
    if ascendancy is not None:
        try:
            eff_asc = normalize_monk_ascendancy(ascendancy)
        except ValueError:
            return None
    else:
        eff_asc = infer_ascendancy_from_nodes(asc_nodes_override, ov)

    use_blizzard = False
    use_thunder = False
    use_unbound = False
    use_meditate = False
    use_sunder = False
    use_ee = False
    use_grace = False
    use_protect = False
    use_soul_springs = False

    chayula_waking_dream = False
    chayula_lucid_dreaming = False
    chayula_threads_of_chaos = False
    chayula_herald_of_dreamer = False
    chayula_gift = False
    chayula_archon = False
    chayula_sap_of_nightmares = False
    chayula_grasp_of_void = False
    chayula_order_of_keepers = False
    chayula_shared_teachings = False

    martial_stonefist = False
    martial_runic_meridians = False
    martial_hollow_focus = False
    martial_hollow_resonance = False
    martial_mountain = False
    martial_adept = False
    martial_master = False
    martial_hollow_form = False

    if asc_nodes_override is not None:
        asc_nodes = list(dict.fromkeys(str(n) for n in asc_nodes_override))
    elif eff_asc == "invoker":
        use_blizzard = bool(ov.get("use_blizzard", vc.get("use_blizzard", True)))
        use_thunder = bool(ov.get("use_thunder", vc.get("use_thunder", False)))
        use_unbound = bool(ov.get("use_unbound", vc.get("use_unbound", False)))
        meditate_default = bool(vc.get("use_meditate", False) or (vc.get("use_meditate_chase", False) and is_chase))
        use_meditate = bool(ov.get("use_meditate", meditate_default))
        sunder_default = (
            False if (vc.get("use_meditate_chase", False) and is_chase) else bool(vc.get("use_sunder", True))
        )
        use_sunder = bool(ov.get("use_sunder", sunder_default))
        use_ee = bool(ov.get("use_ee", vc.get("use_ee", False)))
        use_grace = bool(ov.get("use_grace", vc.get("use_grace", True)))
        use_protect = bool(ov.get("use_protect", vc.get("use_protect", False)))
        use_soul_springs = bool(ov.get("use_soul_springs", False))
        asc_nodes = _asc_nodes_for_flags(
            use_blizzard=use_blizzard,
            use_thunder=use_thunder,
            use_unbound=use_unbound,
            use_sunder=use_sunder,
            use_ee=use_ee,
            use_grace=use_grace,
            use_protect=use_protect,
            use_meditate=use_meditate,
            use_soul_springs=use_soul_springs,
        )
    elif eff_asc == "acolyte_of_chayula":
        asc_nodes = _asc_nodes_for_chayula(ov)
    else:  # martial_artist
        asc_nodes = _asc_nodes_for_martial(ov)

    asc_node_set = set(asc_nodes)
    asc_ok, _asc_err = validate_ascendancy_tree(asc_nodes, max_points=8)
    if not asc_ok:
        return None

    # Sync all ascendancy notable flags directly from validated asc_node_set
    if eff_asc == "invoker":
        use_blizzard = "23587" in asc_node_set
        use_thunder = "7621" in asc_node_set
        use_unbound = "64031" in asc_node_set
        use_sunder = "63713" in asc_node_set
        use_ee = "52448" in asc_node_set
        use_grace = "8143" in asc_node_set
        use_protect = "65173" in asc_node_set
        use_meditate = "12876" in asc_node_set
        use_soul_springs = "63236" in asc_node_set
    elif eff_asc == "acolyte_of_chayula":
        chayula_waking_dream = "50098" in asc_node_set
        chayula_lucid_dreaming = "52395" in asc_node_set
        chayula_threads_of_chaos = "3781" in asc_node_set
        chayula_herald_of_dreamer = "34817" in asc_node_set
        chayula_gift = "59759" in asc_node_set
        chayula_archon = "34567" in asc_node_set
        chayula_sap_of_nightmares = "25781" in asc_node_set
        chayula_grasp_of_void = "31116" in asc_node_set
        chayula_order_of_keepers = "18826" in asc_node_set
        chayula_shared_teachings = "41076" in asc_node_set
    elif eff_asc == "martial_artist":
        martial_stonefist = "39595" in asc_node_set
        martial_runic_meridians = "39552" in asc_node_set
        martial_hollow_focus = "19370" in asc_node_set
        martial_hollow_resonance = "17356" in asc_node_set
        martial_mountain = "51546" in asc_node_set
        martial_adept = "41751" in asc_node_set
        martial_master = "61586" in asc_node_set
        martial_hollow_form = "1739" in asc_node_set

    # Priority-1 (`Stealth.txt:51`): Keeper of the Flame minion hits break the Stealth buff, so Order of the Keepers
    # disables manual Shroud Stealth Ambush while remaining 100% legal for Eclipse and non-Stealth kits!
    stealth_blocked_by_minion = bool(chayula_order_of_keepers)
    eff_hollow_form = bool(martial_hollow_form and use_hollow_form)

    eff_fists_preset: str | None = v7it.resolve_effective_fists_preset(fists_preset, has_stonefist=martial_stonefist)
    eff_runic_meridians = bool(martial_runic_meridians)
    # PoE2 1.0 `Keywords.txt:1921` & PoB2 `Modules/CalcSetup.lua:2032-2038`: Ascendancy-granted skills
    # (`Archon of Chayula` via `Tree:54313`) are forced to 0% quality (cannot receive Gemcutter's Prisms).
    eff_archon_q = 0

    use_custom_jewels = jewel_loadout is not None
    w_style = str(weapon_style) if weapon_style is not None else str(vc.get("weapon_style", "phys"))
    if amulet_mode is not None:
        eff_amulet = str(amulet_mode).strip().lower()
        if is_early and eff_amulet == "hinekora":
            return None
        use_solar = eff_amulet == "solar"
    elif use_solar_amulet is not None:
        use_solar = bool(use_solar_amulet)
        eff_amulet = "solar" if use_solar else ("amber" if is_early else "hinekora")
    else:
        use_solar = bool(vc.get("use_solar_amulet", False) or (not use_grace and not is_early))
        eff_amulet = "solar" if use_solar else ("amber" if is_early else "hinekora")
    eff_body_mode = (body_mode_override or ("rare_garb" if is_early else vc["body_mode"])).strip().lower()
    eff_helm_mode = (helm_mode_override or ("rare_tiara" if is_early else vc["helm_mode"])).strip().lower()
    eff_boots_mode = (boots_mode or "rare").strip().lower()
    eff_belt_mode = "cowards_legacy" if belt_cowards_legacy else (belt_mode or "default").strip().lower()
    eff_meta_mode = (meta_trigger_mode or "none").strip().lower()
    eff_blink_sup_mode = (blink_support_mode or "none").strip().lower()
    # Hard Priority-1 legality gates for flashy/chase gear:
    if eff_body_mode == "rare_garb_spirit" and use_grace:
        return None  # Lead me through Grace (`CannotGainSpiritFromEquipment`) strips Body Spirit prefix!
    if eff_body_mode == "temporalis" and not is_chase:
        return None
    if rune_profile == "legacy_winters_bite" and eff_boots_mode == "rare_legacy_trampletoe":
        return None  # AldursLegacyLimit1: Limit 1 Aldur's Legacy rune across all equipment!
    if eff_belt_mode == "headhunter" and not is_chase:
        return None
    if eff_boots_mode == "rare_legacy_trampletoe" and not is_chase:
        return None
    if use_belmunds_bane and (not is_chase or sp.get("rigwald2", False)):
        return None  # Belmund's Bane occupies WS2; conflicts with Rigwald's Ferocity WS2 lock!
    if sum(bool(x) for x in (ring_polcirkeln, ring_original_sin, ring_blackflame)) > 1:
        return None
    if eff_amulet in v7it.CHASE_SPIRIT_GRANT_AMULET_MODES and not is_chase:
        return None
    if eff_amulet == "portent_blink" and not use_blink:
        use_blink = True
    if eff_amulet == "absent_coea" and eff_meta_mode == "none":
        eff_meta_mode = "coea_comet"
    if eff_amulet == "absent_coc" and eff_meta_mode == "none":
        eff_meta_mode = "coc_comet"
    try:
        gear = _get_v7_gear(
            tier,
            eff_body_mode,
            eff_helm_mode,
            w_style,
            include_jewels=not use_custom_jewels,
            use_solar_amulet=use_solar,
            weapon_base=weapon_base,
            oh_weapon_base=oh_weapon_base,
            is_ci=("56349" in {str(n) for n in node_ids} or "56349" in {str(n) for n in (disconnected_nodes or ())}),
            ring_polcirkeln=ring_polcirkeln,
            ring_original_sin=ring_original_sin,
            ring_blackflame=ring_blackflame,
            gear_suffix_profile=gear_suffix_profile,
            amulet_mode=eff_amulet,
            boots_mode=eff_boots_mode,
            belt_mode=eff_belt_mode,
            use_belmunds_bane=use_belmunds_bane,
            rune_profile=rune_profile,
            mageblood_preset=mageblood_preset,
            special_variant=special_variant,
            special_variant_removed_affix_index=special_variant_removed_affix_index,
            belt_cowards_legacy=belt_cowards_legacy,
            fists_preset=eff_fists_preset,
            use_rune_of_renown=use_rune_of_renown,
            runic_meridians=eff_runic_meridians,
        )
    except ValueError:
        return None
    mh = gear["mh"]
    g = gear["g"]

    base_nodes = list(dict.fromkeys(str(n) for n in node_ids))
    disc_nodes = [str(n) for n in (disconnected_nodes or ())]
    if len(set(disc_nodes)) != len(disc_nodes):
        return None
    if set(base_nodes) & set(disc_nodes):
        return None
    all_nodes = base_nodes + disc_nodes
    if disc_nodes and len(all_nodes) > STAGE_BUDGETS[tier]:
        return None

    # Validate custom jewels & disconnected unlocks via core.jewel_engine
    jewel_validation: je.LoadoutValidationResult | None = None
    active_keystones: set[str] = set()
    jewel_extra: dict[str, float] = {}
    tl_small_sets: list[tuple[frozenset[str], float]] = []
    mega_granted_names: list[str] = []
    mega_dup_names: list[str] = []
    time_lost_reports: list[dict] = []
    atd_reports: list[dict] = []
    prism_skill_bonuses: dict[str, int] = defaultdict(int)
    flesh_less_mults: dict[str, float] = defaultdict(lambda: 1.0)
    flesh_less_spirit_pct = 0.0
    cm_ele_res_pen = 0.0
    cm_chaos_res_pen = 0.0

    # Aggregate passive + ascendancy stats
    agg: dict[str, float] = defaultdict(float)
    for k, v in _agg_asc(asc_nodes).items():
        agg[k] += v
    n_attr = 0
    n_jewel = 0
    for nid in all_nodes:
        if nid in v10.ATTR_NODES:
            n_attr += 1
        elif nid in v10.JEWEL_NODES:
            n_jewel += 1
        for k, v in get_invoker_node_stats(nid).items():
            agg[k] += v
        rn = v10.EFF_NODES.get(nid) or v10.RAW_NODES.get(nid, {})
        if rn.get("isKeystone") and rn.get("name"):
            active_keystones.add(str(rn["name"]))

    # Apply amulet anoint stats when not already allocated on tree (supports ANY anointable notable in tree-1.0.0.json)
    an_nid: str | None = None
    if amulet_anoint:
        an_nid = _resolve_anoint_nid(amulet_anoint, geom)
        if an_nid is not None and an_nid not in set(all_nodes):
            for k, v in get_invoker_node_stats(an_nid).items():
                agg[k] += v

    if use_custom_jewels or disc_nodes:
        g_geom = geom if geom is not None else je.get_default_geometry()
        jw_list = list(jewel_loadout or ())
        jewel_validation = je.validate_jewel_loadout(
            jw_list,
            tier=tier,
            allocated_nodes=base_nodes,
            geom=g_geom,
            disconnected_nodes=disc_nodes,
            meta_skills=INVOKER_META_SKILLS,
            build_dump_stats=INVOKER_BUILD_DUMP_STATS,
            good_notables=INVOKER_GOOD_NOTABLES,
            enforce_obtainability=enforce_jewel_obtainability,
            market_evidence=jewel_market_evidence,
        )
        check_price = enforce_jewel_price_caps if enforce_jewel_tier_budget is None else bool(enforce_jewel_tier_budget)
        hard_errs = (
            list(jewel_validation.errors)
            if check_price
            else [e for e in jewel_validation.errors if not _is_jewel_price_cap_error(e)]
        )
        if hard_errs:
            return None
        for jw in jw_list:
            if jw.corrupt_implicit is not None:
                _apply_jewel_stat(
                    agg, jewel_extra, jw.corrupt_implicit.key, jw.corrupt_implicit.value, is_passive_area=False
                )
            if isinstance(jw, je.ControlledMetamorphosisJewel):
                cm_ele_res_pen += float(jw.all_ele_res_penalty)
                cm_chaos_res_pen += float(jw.chaos_res_penalty)
            elif isinstance(jw, je.PrismOfBeliefJewel):
                sk_canon = je.canonicalize_poe2_skill_name(jw.skill_name)
                prism_skill_bonuses[sk_canon] += int(jw.level_bonus)
            elif isinstance(jw, je.FleshCrucibleJewel):
                ks_canon = g_geom.canonical_keystone_name(jw.keystone_name)
                if ks_canon not in SUPPORTED_FLESH_CRUCIBLE_KEYSTONES:
                    return None
                active_keystones.add(ks_canon)
                if jw.penalty_type == "less_spirit":
                    flesh_less_spirit_pct += float(jw.penalty_pct)
                else:
                    flesh_less_mults[jw.penalty_type] *= max(0.0, 1.0 - float(jw.penalty_pct) / 100.0)
            elif isinstance(jw, je.MegalomaniacJewel):
                mg_eval = je.evaluate_megalomaniac(
                    jw, all_nodes, g_geom, amulet_anoint=amulet_anoint, node_stat_fn=get_invoker_node_stats
                )
                for mk, mv in mg_eval.stat_totals.items():
                    agg[mk] += mv
                mega_granted_names.extend(mg_eval.newly_granted_notables)
                mega_dup_names.extend(mg_eval.duplicate_notables)
            elif isinstance(jw, je.TimeLostJewel):
                tl_eval = je.evaluate_time_lost_effects(jw, all_nodes, g_geom, get_invoker_node_stats)
                for sk, sv in tl_eval.scaled_stat_deltas.items():
                    if sk not in TIME_LOST_UNSCALABLE_KEYS:
                        agg[sk] += sv
                for gk, gv in tl_eval.grant_stat_deltas.items():
                    _apply_jewel_stat(agg, jewel_extra, gk, gv, is_passive_area=True)
                if tl_eval.net_small_effect_pct != 0.0:
                    tl_small_sets.append((tl_eval.small_nodes, tl_eval.net_small_effect_pct))
                time_lost_reports.append(
                    {
                        "socket_nid": jw.socket_nid,
                        "radius_tier": jw.radius_tier,
                        "n_small": len(tl_eval.small_nodes),
                        "n_notable": len(tl_eval.notable_nodes),
                        "small_count": len(tl_eval.small_nodes),
                        "notable_count": len(tl_eval.notable_nodes),
                        "net_small_effect_pct": tl_eval.net_small_effect_pct,
                        "net_notable_effect_pct": tl_eval.net_notable_effect_pct,
                        "notable_effect_pct": tl_eval.net_notable_effect_pct,
                    }
                )
            elif isinstance(jw, je.AgainstTheDarknessJewel):
                atd_eval = je.evaluate_against_the_darkness(jw, all_nodes, g_geom)
                for ak, av in atd_eval.stat_totals.items():
                    _apply_jewel_stat(agg, jewel_extra, ak, av, is_passive_area=True)
                atd_reports.append(
                    {
                        "socket_nid": jw.socket_nid,
                        "n_small": len(atd_eval.small_nodes),
                        "n_notable": len(atd_eval.notable_nodes),
                        "small_count": len(atd_eval.small_nodes),
                        "notable_count": len(atd_eval.notable_nodes),
                        "stat_totals": dict(atd_eval.stat_totals),
                    }
                )
            elif isinstance(jw, je.HeartOfTheWellJewel):
                for pr in jw.prefixes:
                    _apply_jewel_stat(agg, jewel_extra, pr.mod_key, pr.value, is_passive_area=False)
                for sf in jw.suffixes:
                    _apply_jewel_stat(agg, jewel_extra, sf.mod_key, sf.value, is_passive_area=False)
            elif isinstance(jw, je.StandardRareJewel):
                for rm in jw.mods:
                    _apply_jewel_stat(agg, jewel_extra, rm.stat_key, rm.value, is_passive_area=False)

    # Keystone flags
    is_ci = "Chaos Inoculation" in active_keystones or agg.get("chaos_inoculation", 0.0) > 0.0
    # Re-fetch CI-adapted gear if CI came from a jewel (e.g. Flesh Crucible) rather than node 56349.
    if bool(is_ci) != bool(gear.get("is_ci", False)):
        try:
            gear = _get_v7_gear(
                tier,
                eff_body_mode,
                eff_helm_mode,
                w_style,
                include_jewels=not use_custom_jewels,
                use_solar_amulet=use_solar,
                weapon_base=weapon_base,
                oh_weapon_base=oh_weapon_base,
                is_ci=is_ci,
                ring_polcirkeln=ring_polcirkeln,
                ring_original_sin=ring_original_sin,
                ring_blackflame=ring_blackflame,
                gear_suffix_profile=gear_suffix_profile,
                amulet_mode=eff_amulet,
                rune_profile=rune_profile,
                mageblood_preset=mageblood_preset,
                special_variant=special_variant,
                special_variant_removed_affix_index=special_variant_removed_affix_index,
                belt_cowards_legacy=belt_cowards_legacy,
                fists_preset=eff_fists_preset,
                use_rune_of_renown=use_rune_of_renown,
                runic_meridians=eff_runic_meridians,
            )
        except ValueError:
            return None
        mh = gear["mh"]
        g = gear["g"]
    has_mom_ks = "Mind Over Matter" in active_keystones
    has_eb_ks = "Eldritch Battery" in active_keystones
    has_aof_ks = "Avatar of Fire" in active_keystones
    has_rt_ks = "Resolute Technique" in active_keystones
    has_embrace_night_ks = "Embrace the Night" in active_keystones
    all_nodes_set = set(all_nodes)
    # Withering Disintegration (59451): Withered also increases Chaos Hit Damage Taken; You deal no Damage over Time.
    has_wither_disint = "Withering Disintegration" in active_keystones or "59451" in all_nodes_set
    # Strict mutual exclusion: Blackflame (Chaos Ignite + Wither non-expiration on Ignited enemies) is strictly
    # incompatible with Withering Disintegration (59451: "You deal no Damage over Time").
    _ring_blackflame_on = bool(ring_blackflame or g.get("blackflame", 0.0) > 0.0)
    if _ring_blackflame_on and has_wither_disint:
        return None
    # Dominion (26214): 66% less effect of Archon Buffs on you; no recovery period.
    has_dominion = (
        "26214" in all_nodes_set
        or an_nid == "26214"
        or "Dominion" in mega_granted_names
        or str(amulet_anoint or "").strip().lower() == "dominion"
    )
    # Blighted Blade (4423): 50% chance to Wither on Hit for 4s with Ambushing Dagger Skills.
    has_blighted_blade = (
        "4423" in all_nodes_set
        or an_nid == "4423"
        or "Blighted Blade" in mega_granted_names
        or str(amulet_anoint or "").strip().lower() == "blighted blade"
    )

    # Campaign ledger (ZERO Expedition Boons -> -45% Ele Res, 100 Spirit, +25% Mana Regen, +30% Mana Flask Rec, 3-part Rakiata vs Kaom!)
    camp_choices = mech.CampaignChoices(
        karui_lesson=karui_lesson,
        venom_draught="clarity",
        goddess_of_justice="mana_flask",
    )
    base_st, camp_rew = sc.campaign_ledger(lv, choices=camp_choices)

    # Elemental Expression support profile (real 5-support link validated against Lineage uniqueness)
    ee_prof_key, ee_prof = _select_ee_profile(sp["supports"], ee_support_profile)

    # Spirit ledger via core.sustain_combat.compute_spirit_ledger (computed BEFORE attribute reqs so active optional
    # Spirit supports `Clarity II` vs `Cooldown Recovery II`, `Her Declaration`, `Elemental Conflux`, and `Attrition`
    # match `builder.stage_skill_bar` and PoB2 1-to-1!).
    # Embrace the Night (`tree-1.0.0.json` node 14793): "You have no Spirit" -> illegal on Spirit-using builds!
    if has_embrace_night_ks:
        return None

    has_dialla_grim = is_chase and not any("Dialla" in s for s in sp["supports"])
    use_attrition = extra_spirit_buff == "attrition"
    use_ele_conflux_buff = extra_spirit_buff == "elemental_conflux"
    eff_precision_tier = int(precision_tier)
    if eff_precision_tier not in (0, 1, 2):
        return None

    # Resolve canonical skill bar & Spirit host bindings (shared 1-to-1 with `builder.stage_skill_bar`!)
    # Backward compatibility: `use_herald_of_ice=False` disables Herald when `herald_mode` was left at default `"ice"`.
    if str(herald_mode or "").strip().lower() == "chayula":
        if not chayula_herald_of_dreamer:
            return None  # `Herald_of_Chayula.txt:311`: requires Herald of the Dreamer (node 34817).
        eff_herald_in = "none"  # Granted at 0 Spirit via `chayula_granted_skills`.
    else:
        eff_herald_in = "none" if (not use_herald_of_ice and herald_mode == "ice") else herald_mode

    chayula_granted_skills: list[str] = []
    if chayula_waking_dream:
        chayula_granted_skills.append("Into the Breach")
    if chayula_herald_of_dreamer:
        chayula_granted_skills.append("Herald of Chayula")
    if chayula_archon:
        chayula_granted_skills.append("Archon of Chayula")
    if chayula_grasp_of_void:
        chayula_granted_skills.append("Void Illusion")
    if chayula_order_of_keepers:
        chayula_granted_skills.append("Keeper of the Flame")
    if chayula_shared_teachings:
        chayula_granted_skills.append("Dreamer's Path")
    martial_granted_skills: list[str] = []
    if martial_hollow_focus:
        martial_granted_skills.append("Hollow Focus")
    if martial_hollow_resonance:
        martial_granted_skills.append("Hollow Resonance")

    eff_blink_q_in = max(0, min(30, int(blink_quality)))
    eff_blas_q_in = max(0, min(30, int(blasphemy_quality)))
    eff_blas_curse: str | None = None
    if use_blasphemy_curse:
        _bc_raw = (blasphemy_curse or "").strip().lower()
        if _bc_raw in ("despair", "elemental_weakness"):
            eff_blas_curse = _bc_raw
        elif not _bc_raw or _bc_raw == "auto":
            eff_blas_curse = "despair" if (use_despair or eff_asc == "acolyte_of_chayula") else "elemental_weakness"
        else:
            return None

    def _eval_spirit_and_bar(cloak_on: bool, her_decl_on: bool, cl_tier: int) -> tuple[dict, sc.SpiritLedgerResult]:
        bar_cfg = resolve_endgame_skill_bar_config(
            tier,
            sp["supports"],
            use_unbound=use_unbound,
            use_ee=use_ee,
            ee_supports=ee_prof["supports"] if use_ee else (),
            herald_mode=eff_herald_in,
            use_wind_dancer=use_wind_dancer,
            use_ghost_dance=use_ghost_dance,
            clarity_tier=cl_tier,
            precision_tier=eff_precision_tier,
            her_decl_active=her_decl_on,
            uses_cloak_tier=cloak_on,
            has_dialla_grim=has_dialla_grim,
            extra_spirit_buff=extra_spirit_buff,
            utility_supports=utility_supports,
            clear_skill_mode=eff_clear_mode,
            bon_supports=bon_sp["supports"] if bon_sp is not None else None,
            herald_supports=herald_supports_override,
            use_jagged_edge=use_jagged_edge,
            use_despair=use_despair,
            use_blink=use_blink,
            blink_support_mode=eff_blink_sup_mode,
            use_blasphemy_curse=use_blasphemy_curse,
            blasphemy_curse=eff_blas_curse,
            blasphemy_quality=eff_blas_q_in,
            use_soul_springs=use_soul_springs,
            meta_trigger_mode=eff_meta_mode,
            meta_comet_supports=meta_comet_supports,
            use_volatile_shades=use_volatile_shades,
            use_frozen_spite=use_frozen_spite,
            use_belmunds_bane=use_belmunds_bane,
            amulet_mode=eff_amulet,
            chayula_skills=chayula_granted_skills,
            martial_skills=martial_granted_skills,
            all_skill_quality_bonus=int(g.get("fists_all_skill_qual", 0.0)),
            coming_calamity=bool(g.get("coming_calamity", 0.0) > 0.0),
            boss_skill_mode=boss_skill_mode,
            use_wb_glory_battery=bool(use_wb_glory_battery),
            use_blade_vortex=bool(use_blade_vortex),
            use_ethereal_knives=bool(use_ethereal_knives),
            use_shadow_extraction=bool(use_shadow_extraction),
            player_low_life=bool(belt_cowards_legacy or g.get("cowards_legacy", 0.0) > 0.0),
            itb_supports=itb_supports if chayula_waking_dream else None,
            archon_supports=archon_supports if chayula_archon else None,
            use_withering_presence=bool(use_withering_presence),
            withering_presence_prolonged=bool(withering_presence_prolonged),
        )
        ledger = sc.compute_spirit_ledger(
            bar_cfg["spirit_skills"],
            campaign_spirit=camp_rew.spirit,
            equipment_flat_spirit=g["equipment_spirit"],
            jewel_item_flat_spirit=jewel_extra.get("jewel_item_spirit", 0.0),
            passive_area_spirit=jewel_extra.get("passive_area_spirit", 0.0),
            lead_me_through_grace=use_grace,
            body_local_evasion=gear["body_ev"],
            body_local_es=gear["body_es"],
            global_inc_res_eff_pct=agg.get("spirit_res_eff", 0.0),
            less_spirit_pct=flesh_less_spirit_pct + agg.get("less_spirit", 0.0),
        )
        return bar_cfg, ledger

    explicit_spirit_cfg = (clarity_tier is not None) or (use_her_decl is not None) or (use_cloak is not None)
    uses_cloak_tier = bool(use_cloak) if use_cloak is not None else bool(vc.get("uses_cloak", False) and not is_early)
    her_decl_active = (
        bool(use_her_decl)
        if use_her_decl is not None
        else bool(vc.get("uses_her_decl", False) and tier in ("late", "chase"))
    )
    eff_clarity_tier = int(clarity_tier) if clarity_tier is not None else (2 if vc.get("uses_clarity2", True) else 0)
    if eff_clarity_tier not in (0, 1, 2):
        return None
    try:
        skill_bar_cfg, sp_ledger = _eval_spirit_and_bar(uses_cloak_tier, her_decl_active, eff_clarity_tier)
    except ValueError:
        return None
    if (
        not sp_ledger.is_legal
        and (not explicit_spirit_cfg)
        and (not use_grace or use_attrition or use_ele_conflux_buff or use_blink or use_blasphemy_curse)
    ):
        for c_on, hd_on, cl_t in (
            (False, her_decl_active, eff_clarity_tier),
            (False, False, eff_clarity_tier),
            (False, False, 0),
        ):
            cand_bar, cand_ledger = _eval_spirit_and_bar(c_on, hd_on, cl_t)
            if cand_ledger.is_legal:
                uses_cloak_tier, her_decl_active, eff_clarity_tier = c_on, hd_on, cl_t
                skill_bar_cfg, sp_ledger = cand_bar, cand_ledger
                break
    if not sp_ledger.is_legal:
        return None
    clarity2_active = eff_clarity_tier == 2
    eff_herald_mode = str(skill_bar_cfg["herald_mode"])

    # Attribute requirements derived directly from `core.gem_meta` across ALL active & support gems
    # in `skill_bar_cfg["skill_entries"]` (matching `builder.stage_skill_bar` and PoB2 1-to-1!).
    gem_base_lv = 17 if is_early else (19 if tier == "mid" else 20)
    _gm_meta = gm.load_all_gem_meta()
    # Count PoE2 1.0 Skill Gem Slots used (tagging item-granted skills as free; enforced in acceptance & export).
    _coming_cal_flag = bool(g.get("coming_calamity", 0.0) > 0.0)
    _eff_am_l = (eff_amulet or "").strip().lower()
    _slot_items_eg: list[dict[str, object]] = []
    for _sk_n, _ in skill_bar_cfg["skill_entries"]:
        _is_item_grant = bool(
            (_coming_cal_flag and _sk_n in ("Herald of Ice", "Herald of Thunder", "Herald of Ash"))
            or (_eff_am_l == "portent_blink" and _sk_n == "Blink")
            or (
                _eff_am_l == "lament_herald"
                and _sk_n in ("Herald of Ice", "Herald of Ash", "Herald of Thunder", "Herald of Blood")
            )
            or (_eff_am_l == "absent_coea" and _sk_n == "Cast on Elemental Ailment")
            or (_eff_am_l == "absent_coc" and _sk_n == "Cast on Critical")
        )
        _slot_items_eg.append({"name": _sk_n, "enabled": True, "source": "Item" if _is_item_grant else ""})
    _slot_used_eg, _, _ = gm.count_skill_gem_slots(_slot_items_eg, meta=_gm_meta)
    _all_sups: list[str] = []
    _seen_lineage: set[str] = set()
    for _sk_n, _sk_sups in skill_bar_cfg["skill_entries"]:
        _all_sups.extend(_sk_sups)
        for _sn in _sk_sups:
            _sm = _gm_meta.get(_sn)
            if _sm is not None and _sm.is_lineage:
                if _sm.req_level is not None and lv < int(_sm.req_level):
                    return None
                _lk = gm._norm_key(_sn)
                if _lk in _seen_lineage:
                    return None
                _seen_lineage.add(_lk)
    sup_req_s = sum(_gm_meta[sn].support_req_str for sn in _all_sups if sn in _gm_meta)
    sup_req_d = sum(_gm_meta[sn].support_req_dex for sn in _all_sups if sn in _gm_meta)
    sup_req_i = sum(_gm_meta[sn].support_req_int for sn in _all_sups if sn in _gm_meta)
    # Herald of Thunder (pure Dex) / Herald of Ash (pure Str) / Herald of Blood (dual Str/Dex) require at least Lv4.
    wd_dex_req = gm.GEM_SINGLE_ATTR[WIND_DANCER_LEVEL_CAP] if use_wind_dancer else 0
    hot_min_dex = gm.GEM_SINGLE_ATTR[4] if eff_herald_mode == "thunder" else 0
    hoa_min_str = gm.GEM_SINGLE_ATTR[4] if eff_herald_mode == "ash" else 0
    hob_min_str = gm.GEM_DUAL_ATTR[4] if eff_herald_mode == "blood" else 0
    hob_min_dex = gm.GEM_DUAL_ATTR[4] if eff_herald_mode == "blood" else 0
    util_base_lv = min(gem_base_lv, int(utility_gem_lv_cap)) if utility_gem_lv_cap is not None else gem_base_lv
    blink_req_int = 0
    _eff_am_norm = str(eff_amulet or "").strip().lower()
    if use_blink:
        if _eff_am_norm == "portent_blink":
            # Portent Amulet grants Level 18 Blink (Lv78, 137 INT, 0Q, 0 Spirit; overrides `blink_level`).
            _b_req_lv, blink_req_int, _, _ = BLINK_LEVEL_TABLE[18]
            if lv < _b_req_lv:
                return None
        else:
            if util_base_lv < 8:
                return None
            if blink_level is not None:
                _blv_req = max(8, min(20, int(blink_level), util_base_lv))
                _b_req_lv, blink_req_int, _, _ = BLINK_LEVEL_TABLE[_blv_req]
                if lv < _b_req_lv:
                    return None
            else:
                if lv < 26:
                    return None
                blink_req_int = 48  # Blink Lv8 minimum requirement (`Blink.txt:54-56`)
    blas_req_int = 0
    if use_blasphemy_curse:
        _min_c_gem_lv = 9 if eff_blas_curse == "despair" else 7
        if util_base_lv < max(8, _min_c_gem_lv):
            return None
        _min_c_lv = 31 if eff_blas_curse == "despair" else 26
        if lv < _min_c_lv:
            return None
        blas_req_int = max(48, 57 if eff_blas_curse == "despair" else 41)
    # Priority-1 `Keywords.txt:1565`: default curse limit is 1; reject simultaneous manual Despair + Blasphemy EW.
    curse_limit = 1 + int(agg.get("extra_curse_limit", 0.0))
    if use_despair and use_blasphemy_curse and eff_blas_curse != "despair" and curse_limit < 2:
        return None
    lament_req_s = lament_req_d = lament_req_i = 0
    if _eff_am_norm == "lament_herald" and skill_bar_cfg.get("herald_skill_name"):
        _l_hm = _gm_meta.get(str(skill_bar_cfg["herald_skill_name"]))
        if _l_hm is not None:
            _l_req = _l_hm.req_at_level(18)
            if lv < _l_req.req_level:
                return None
            lament_req_s, lament_req_d, lament_req_i = _l_req.req_str, _l_req.req_dex, _l_req.req_int
    req_s = max(
        gear["req_str"],
        sup_req_s,
        hoa_min_str,
        hob_min_str,
        lament_req_s,
        gm.GEM_DUAL_ATTR[util_base_lv] if use_attrition else 0,
    )
    req_d = max(
        gear["req_dex"], gm.GEM_DUAL_ATTR[gem_base_lv], wd_dex_req, hot_min_dex, hob_min_dex, lament_req_d, sup_req_d
    )
    meta_req_int = 0
    if eff_meta_mode in ("coea_comet", "coc_comet"):
        if gem_base_lv < 14 or lv < 58:
            return None
        # CoEA/CoC T14 requires Int (103 at Lv14..157 at Lv20); Absent grants Lv14 (103 Int, zero scaling >Lv14).
        meta_req_int = 103
    req_i = max(
        gear["req_int"],
        gm.GEM_DUAL_ATTR[gem_base_lv],
        sup_req_i,
        gm.GEM_SINGLE_ATTR[max(14, util_base_lv)] if use_ele_conflux_buff else 0,
        blink_req_int,
        blas_req_int,
        meta_req_int,
        lament_req_i,
    )

    base_s = v10.BASE_STR + int(agg["str"]) + int(g["str"])
    base_d = v10.BASE_DEX + int(agg["dex"]) + int(g["dex"])
    base_i = v10.BASE_INT + int(agg["int"]) + int(g["int"])
    str_m = 1.0 + agg["str_pct"] / 100.0
    dex_m = 1.0 + agg["dex_pct"] / 100.0
    int_m = 1.0 + agg["int_pct"] / 100.0

    tmap_in = travel_map if travel_map is not None else travel_map_override
    if tmap_in is not None:
        tmap = {str(k): str(v) for k, v in tmap_in.items()}
        ns = sum(1 for n in all_nodes if n in v10.ATTR_NODES and tmap.get(n) == "str")
        nd = sum(1 for n in all_nodes if n in v10.ATTR_NODES and tmap.get(n) == "dex")
        ni = sum(1 for n in all_nodes if n in v10.ATTR_NODES and tmap.get(n) == "int")
        attr_split = (ns, nd, ni)
    elif attr_split_override is not None:
        attr_split = tuple(int(x) for x in attr_split_override)
        ns, nd, ni = attr_split
        tmap = default_travel_map(all_nodes, attr_split)
    else:
        need_s = max(0, math.ceil((req_s / str_m - base_s) / 5.0 - 1e-9))
        need_d = max(0, math.ceil((req_d / dex_m - base_d) / 5.0 - 1e-9))
        need_i = max(0, math.ceil((req_i / int_m - base_i) / 5.0 - 1e-9))
        if need_s + need_d + need_i > n_attr:
            return None
        extra_attr = n_attr - (need_s + need_d + need_i)
        ns, nd, ni = need_s, need_d, need_i + extra_attr
        attr_split = (ns, nd, ni)
        tmap = default_travel_map(all_nodes, attr_split)

    tl_ds, tl_dd, tl_di = compute_time_lost_travel_attr_deltas(tl_small_sets, tmap)
    tot_str = math.floor((base_s + 5 * ns + tl_ds) * str_m + 1e-9)
    tot_dex = math.floor((base_d + 5 * nd + tl_dd) * dex_m + 1e-9)
    tot_int = math.floor((base_i + 5 * ni + tl_di) * int_m + 1e-9)
    if (
        (tot_str < req_s or tot_dex < req_d or tot_int < req_i)
        and tmap_in is None
        and attr_split_override is None
        and tl_small_sets
    ):
        for _ in range(4):
            if tot_str < req_s and ni > 0:
                ns += 1
                ni -= 1
            elif tot_dex < req_d and ni > 0:
                nd += 1
                ni -= 1
            else:
                break
            attr_split = (ns, nd, ni)
            tmap = default_travel_map(all_nodes, attr_split)
            tl_ds, tl_dd, tl_di = compute_time_lost_travel_attr_deltas(tl_small_sets, tmap)
            tot_str = math.floor((base_s + 5 * ns + tl_ds) * str_m + 1e-9)
            tot_dex = math.floor((base_d + 5 * nd + tl_dd) * dex_m + 1e-9)
            tot_int = math.floor((base_i + 5 * ni + tl_di) * int_m + 1e-9)
            if tot_str >= req_s and tot_dex >= req_d and tot_int >= req_i:
                break
    if tot_str < req_s or tot_dex < req_d or tot_int < req_i:
        return None

    # Priority-1 `Laviangas_Spirits.txt:59` ("This Flask cannot be Used"): Lavianga's Spirits is passively active
    # and NEVER counts as having "used a Flask in the past 8 seconds" for Imbibed Power (50912), Stimulants (7163),
    # Crystal Elixir (38895), Fortified Flask (29875), Distilled Power (4544), or Altered Brain Chemistry (48974).
    eff_use_lavianga = (not is_early) if use_lavianga is None else bool(use_lavianga)
    recent_mana_flask = False
    player_low_life = bool(g.get("always_low_life", 0.0) > 0.0)
    # Coward's Legacy (1.0.0 rework): "You are Cursed with Despair" (Despair.txt Lv20 = -49% Chaos Res, conservative).
    # Chaos Inoculation is immune to Chaos damage so the Despair penalty does not hurt CI EHP.
    despair_self_res_pen = -49.0 if (g.get("cursed_with_despair", 0.0) > 0.0) else 0.0
    low_life_dr_pct = min(50.0, float(g.get("less_dmg_taken_low_life_pct", 0.0))) if player_low_life else 0.0
    low_life_dr_ehp_mult = 1.0 / max(0.50, 1.0 - low_life_dr_pct / 100.0)

    # Resistances (Zero Expedition Boons -> -45% Ele Res via campaign_ledger + compute_defense_summary!)
    raw_f_res = g["fire_res"] + agg["fire_res"] + cm_ele_res_pen
    raw_c_res = g["cold_res"] + agg["cold_res"] + cm_ele_res_pen
    raw_l_res = g["light_res"] + agg["light_res"] + cm_ele_res_pen
    raw_ch_res_base = g["chaos_res"] + agg["chaos_res"] + cm_chaos_res_pen + (0.0 if is_ci else despair_self_res_pen)
    if chayula_gift and not is_ci:
        # Chayula's Gift (59759): Chaos Resistance is doubled (and +10% max Chaos Res already parsed into agg["max_chaos_res"]).
        _net_ch_pre = raw_ch_res_base + camp_rew.net_res_pct["chaos"]
        raw_ch_res = 2.0 * _net_ch_pre - camp_rew.net_res_pct["chaos"]
    else:
        raw_ch_res = raw_ch_res_base
    max_f_res = min(90.0, 75.0 + agg["max_fire_res"] + g.get("max_fire_res", 0.0))
    max_c_res = min(90.0, 75.0 + agg["max_cold_res"] + g.get("max_cold_res", 0.0))
    max_l_res = min(90.0, 75.0 + agg["max_light_res"] + g.get("max_light_res", 0.0))
    max_ch_res = min(90.0, 75.0 + agg["max_chaos_res"] + g.get("max_chaos_res", 0.0))

    f_res = int(min(max_f_res, raw_f_res + camp_rew.net_res_pct["fire"]))
    c_res = int(min(max_c_res, raw_c_res + camp_rew.net_res_pct["cold"]))
    l_res = int(min(max_l_res, raw_l_res + camp_rew.net_res_pct["lightning"]))
    ch_res = 100 if is_ci else int(min(max_ch_res, raw_ch_res + camp_rew.net_res_pct["chaos"]))
    if min(f_res, c_res, l_res) < 75:
        return None
    if not is_ci and ch_res < (70 if is_early else 75):
        return None

    # Pools: Life, ES, Mana (wired to core.mechanics base_stats + campaign_ledger!)
    raw_life_pre_conv = base_st.life + camp_rew.flat_life + 2.0 * tot_str + g["flat_life"] + agg["life_flat"]
    life_to_es_frac = min(0.99, max(0.0, agg.get("life_to_es_conv_pct", 0.0) / 100.0))
    conv_life_to_es = 0.0 if is_ci else (raw_life_pre_conv * life_to_es_frac)
    raw_life = raw_life_pre_conv - conv_life_to_es
    life_inc = camp_rew.inc_life_pct + agg["life_pct"]
    life = (
        1 if is_ci else max(1, int(mech.lua_round(raw_life * (1.0 + life_inc / 100.0) * flesh_less_mults["less_life"])))
    )

    # Spectral Ward: +1 flat ES per 12 Item Evasion on Equipped Body Armour.
    # Exact PoB2 additive per-slot formula (`CalcDefence.lua:1243-1265, 1443-1453`):
    # slot-specific %ES (`body_es_inc`, `helm_es_inc`) adds to global `es_inc` on that slot's base ONLY (NEVER double-dips!).
    spec_ward_es = math.floor(gear["body_ev"] / 12.0) if agg.get("spectral_ward", 0.0) > 0.0 else 0.0
    other_es_base = (
        max(0.0, gear["gear_es"] - gear["body_es"] - gear["helm_es"]) + g["glob_es"] + spec_ward_es + conv_life_to_es
    )
    es_inc = g["inc_es"] + agg["es_pct"] + float(camp_rew.inc_global_defences_pct)
    raw_es = max(
        0.0,
        (
            gear["body_es"] * max(0.0, 1.0 + (es_inc + agg["body_es_inc"]) / 100.0)
            + gear["helm_es"] * max(0.0, 1.0 + (es_inc + agg["helm_es_inc"]) / 100.0)
            + other_es_base * max(0.0, 1.0 + es_inc / 100.0)
        )
        * flesh_less_mults["less_defences"],
    )
    es = 0 if has_eb_ks else int(mech.lua_round(raw_es))
    overflow_es = int(mech.lua_round(es * 1.5)) if use_meditate else es

    # Eldritch Battery (`CalcDefence.lua:1355-1457`): converts BASE ES (NOT %ES-scaled `raw_es`!) to Base Mana!
    eb_base_es = gear["gear_es"] + g["glob_es"] + spec_ward_es + conv_life_to_es
    raw_mana = base_st.mana + 2.0 * tot_int + g["flat_mana"] + agg["mana_flat"] + (eb_base_es if has_eb_ks else 0.0)
    mana_inc = camp_rew.inc_mana_pct + agg["mana_pct"]
    mana = max(1, int(mech.lua_round(raw_mana * (1.0 + mana_inc / 100.0) * flesh_less_mults["less_mana"])))
    # The Everlasting Gaze (1.0 rework): Gain (4-6)% of maximum Mana as Extra maximum Energy Shield.
    if g.get("mana_as_extra_es_pct", 0.0) > 0.0 and not has_eb_ks:
        es += int(mech.lua_round(float(mana) * (g["mana_as_extra_es_pct"] / 100.0)))
        overflow_es = int(mech.lua_round(es * 1.5)) if use_meditate else es

    # Evasion (static, Wind Dancer 3-stage, combat) — exact PoB2 additive per-slot formula (`CalcDefence.lua:1285-1302, 1443-1453`):
    # `body_ev_inc` adds to global `ev_inc` on Body Armour base EV ONLY (NEVER double-dips!).
    # Subterfuge Mask (`55193`): +1 to Evasion Rating per 1 Item Energy Shield on Equipped Helmet
    # Immaterial (`19156`): 30% increased Evasion while you have Energy Shield (`es > 0`)
    subterfuge_ev = gear["helm_es"] if agg.get("subterfuge_mask", 0.0) > 0.0 else 0.0
    other_ev_base = mech.BASE_EVASION + max(0.0, gear["gear_ev"] - gear["body_ev"]) + g["glob_ev"] + subterfuge_ev
    # Reckoner Jacket (`Reckoner_Jacket.txt`): Gain 1 Tailwind when entering Stealth (conservative Evade-aware stacks:
    # 3 stacks on boss / 4 on clear -> +3%/+4% Skill Speed, +4% map MS, +45% Evasion).
    reckoner_tailwind_stacks_boss = 3.0 if g.get("reckoner_tailwind_on_stealth", 0.0) > 0.0 else 0.0
    reckoner_tailwind_stacks_clear = 4.0 if g.get("reckoner_tailwind_on_stealth", 0.0) > 0.0 else 0.0
    ev_inc_static = (
        g["inc_ev"]
        + agg["evasion_pct"]
        + (agg.get("evasion_while_has_es", 0.0) if es > 0 else 0.0)
        + 15.0 * reckoner_tailwind_stacks_boss
        + float(camp_rew.inc_global_defences_pct)
    )
    ev_raw_static = (
        gear["body_ev"] * max(0.0, 1.0 + (ev_inc_static + agg["body_ev_inc"]) / 100.0)
        + other_ev_base * max(0.0, 1.0 + ev_inc_static / 100.0)
    ) * flesh_less_mults["less_defences"]
    armour_raw = (
        (gear["gear_ar"] + g["glob_ar"])
        * (1.0 + (agg["armour_pct"] + float(camp_rew.inc_global_defences_pct)) / 100.0)
        * flesh_less_mults["less_defences"]
    )

    flask_mom_8s = agg.get("mom_used_mflask_8s", 0.0) if recent_mana_flask else 0.0
    mom_pct_eff = 100.0 if has_mom_ks else (agg["mom_pct"] + flask_mom_8s)
    mom_pool_static = compute_mom_pool(life, float(mana), mom_pct_eff)
    ev_to_deflect_pct = agg.get("ev_to_deflect", 0.0) + g.get("ev_to_deflection_pct", 0.0)
    phys_as_fire_pct = g.get("phys_taken_as_fire", 0.0)
    # Chayula's Gift (59759): 20% of Physical damage taken as Chaos damage.
    def_hit_conv: dict[str, dict[str, float]] | None = {"physical": {"chaos": 0.20}} if chayula_gift else None
    faster_es_rech_pct = agg.get("faster_es_recharge_start", 0.0)

    def_static = sc.compute_defense_summary(
        level=lv,
        life=float(life),
        energy_shield=float(es),
        armour=armour_raw,
        evasion=ev_raw_static,
        raw_fire_res_pct=raw_f_res,
        raw_cold_res_pct=raw_c_res,
        raw_light_res_pct=raw_l_res,
        raw_chaos_res_pct=raw_ch_res,
        max_fire_res_pct=max_f_res,
        max_cold_res_pct=max_c_res,
        max_light_res_pct=max_l_res,
        max_chaos_res_pct=max_ch_res,
        deflection_pct_of_evasion=ev_to_deflect_pct,
        faster_es_recharge_start_pct=faster_es_rech_pct,
        phys_taken_as_fire_pct=phys_as_fire_pct,
        hit_conversions=def_hit_conv,
        protect_me_from_harm=use_protect,
        chaos_inoculation=is_ci,
        mind_over_matter_pct=mom_pct_eff,
        available_mana=float(mana),
        campaign_choices=camp_choices,
        monster_level=82,
        monster_profile="pinnacle",
    )
    def_pinnacle_pen = sc.compute_defense_summary(
        level=lv,
        life=float(life),
        energy_shield=float(es),
        armour=armour_raw,
        evasion=ev_raw_static,
        raw_fire_res_pct=raw_f_res,
        raw_cold_res_pct=raw_c_res,
        raw_light_res_pct=raw_l_res,
        raw_chaos_res_pct=raw_ch_res,
        max_fire_res_pct=max_f_res,
        max_cold_res_pct=max_c_res,
        max_light_res_pct=max_l_res,
        max_chaos_res_pct=max_ch_res,
        deflection_pct_of_evasion=ev_to_deflect_pct,
        faster_es_recharge_start_pct=faster_es_rech_pct,
        phys_taken_as_fire_pct=phys_as_fire_pct,
        hit_conversions=def_hit_conv,
        protect_me_from_harm=use_protect,
        chaos_inoculation=is_ci,
        mind_over_matter_pct=mom_pct_eff,
        available_mana=float(mana),
        campaign_choices=camp_choices,
        monster_level=82,
        monster_profile="pinnacle",
        include_boss_ele_pen=True,
    )
    def_med = (
        def_static
        if overflow_es == es
        else sc.compute_defense_summary(
            level=lv,
            life=float(life),
            energy_shield=float(overflow_es),
            armour=armour_raw,
            evasion=ev_raw_static,
            raw_fire_res_pct=raw_f_res,
            raw_cold_res_pct=raw_c_res,
            raw_light_res_pct=raw_l_res,
            raw_chaos_res_pct=raw_ch_res,
            max_fire_res_pct=max_f_res,
            max_cold_res_pct=max_c_res,
            max_light_res_pct=max_l_res,
            max_chaos_res_pct=max_ch_res,
            deflection_pct_of_evasion=ev_to_deflect_pct,
            faster_es_recharge_start_pct=faster_es_rech_pct,
            phys_taken_as_fire_pct=phys_as_fire_pct,
            hit_conversions=def_hit_conv,
            protect_me_from_harm=use_protect,
            chaos_inoculation=is_ci,
            mind_over_matter_pct=mom_pct_eff,
            available_mana=float(mana),
            campaign_choices=camp_choices,
            monster_level=82,
            monster_profile="pinnacle",
        )
    )
    ev_static = int(mech.lua_round(def_static.evasion))
    ev_c_static = def_static.evade_chance
    # Wind Dancer 3 stages (+30% more EV -> 1.30x ONLY when Wind Dancer is active!)
    wd_ev_mult = 1.30 if use_wind_dancer else 1.0
    ev_wd3 = int(mech.lua_round(def_static.evasion * wd_ev_mult))
    ev_c_wd3 = mech.player_evade_chance(float(ev_wd3), def_static.enemy_accuracy_eff)
    pool = life + es
    pool_with_mom = int(mech.lua_round(pool + mom_pool_static))
    pool_med = life + overflow_es
    pool_med_with_mom = int(mech.lua_round(pool_med + mom_pool_static))
    if enforce_pool_floor and pool < POOL_FLOORS[tier]:
        return None

    # Skill levels (Sim-to-Export parity P1-12: Chase Vaal Lv21 for Shadow Assault, Grim Bargain, Eclipse, Whispers!)
    # P1-6: Jiquani's Soul Core (`strike_gem_lv`) applies ONLY to eligible Strike skills (`Shadow Assault`), NOT Shroud/EE!
    melee_lv = g["melee_lv"]
    all_gem_lv = int(g.get("all_gem_lv", 0))
    strike_lv = g.get("strike_gem_lv", 0)
    chase_core_base = 21 if is_chase else gem_base_lv
    util_core_base = 21 if is_chase else max(13, util_base_lv)
    sa_lv = min(
        40,
        chase_core_base
        + melee_lv
        + all_gem_lv
        + strike_lv
        + g["sa_extra_lv"]
        + prism_skill_bonuses.get("Shadow Assault", 0),
    )
    bon_base_lv = 21 if (is_chase and eff_clear_mode == "blade_of_night") else (20 if is_chase else util_base_lv)
    bon_lv = min(
        40,
        bon_base_lv + melee_lv + all_gem_lv + strike_lv + prism_skill_bonuses.get("Blade of Night", 0),
    )
    bon_q_eff = max(0, min(20, int(bon_quality))) if eff_clear_mode == "blade_of_night" else 0
    whisp_lv = min(
        30,
        util_core_base
        + all_gem_lv
        + (1 if skill_bar_cfg["whispers_chaos_mastery"] else 0)
        + prism_skill_bonuses.get("Whispers of the Damned", 0),
    )
    grim_lv = min(
        30,
        util_core_base
        + all_gem_lv
        + (1 if has_dialla_grim else 0)
        + (3 if skill_bar_cfg["grim_uhtred_exodus"] else 0)
        + prism_skill_bonuses.get("Grim Bargain", 0),
    )
    fists_qual_bonus = int(g.get("fists_all_skill_qual", 0.0))
    grim_q_lv = (25 if has_dialla_grim else 20) + fists_qual_bonus
    ecl_lv = min(25, util_core_base + all_gem_lv + prism_skill_bonuses.get("Eclipse", 0))
    shroud_lv = min(33, util_base_lv + melee_lv + all_gem_lv + prism_skill_bonuses.get("Shroud", 0))
    unb_lv = min(25, gm.max_legal_gem_lv("Unbound Avatar", lv, tot_str, tot_dex, tot_int, cap_override=20) + all_gem_lv)
    # FIX #5: Exact PoE2DB level curve for Elemental Expression (Early Lv75 -> Lv17, Mid Lv85 -> Lv19, Late/Chase -> Lv20)
    ee_lv = min(
        25, gm.max_legal_gem_lv("Elemental Expression", lv, tot_str, tot_dex, tot_int, cap_override=20) + all_gem_lv
    )

    # Darkness & Grim Bargain (Priority-1 verified:
    # `Ambushing.txt:15`: 30 base Maximum Darkness, 2% more damage per Darkness expended;
    # `Grim_Bargain.txt:17-19`: skills count as consuming (10-22)% + quality (0-5% at 20Q, +6% at 25Q w/ Dialla's) increased Darkness;
    # `Diallas_Desire.txt:13-14`: +1 Level & +5% Quality; `Spectral Kris`: +(5-7) Max Darkness each!)
    grim_q = mech.get_skill_quality_effects("Grim Bargain", quality=grim_q_lv, gemling_quality=False)
    grim_dark_count_pct = float(grim_q.get("skill_buff_grants_skills_count_as_consuming_darkness_amount_+%", 0))
    grim_dark_lv_pct = 100.0 * v10.GRIM_DARK_INC.get(grim_lv, 0.22)
    max_dark = 30 + int(agg["max_darkness"]) + int(g.get("max_darkness", 0.0))
    eff_dark = max_dark * (1.0 + (grim_dark_lv_pct + grim_dark_count_pct) / 100.0)
    has_dark_torture = bool(sp.get("dark_torture", False))
    dark_more = 1.0 + 0.02 * eff_dark * (0.70 if has_dark_torture else 1.0)
    cloak_guard = int(max_dark * v10.CLOAK_GUARD_PER_DARK.get(grim_lv, 22)) if uses_cloak_tier else 0

    # Shroud & Shades (P0-2 & P1-15: Base Shade Limit = 3 (`Shade.txt:249`), Sorrowshroud gives infinite duration ONLY — NO +1 Limit!
    # Shadow Assault ordinary 20Q grants +20% Shade Duration (`act_int.lua:30188-30190`); Overabundance II: +1 Limit, 40% less dur!)
    shroud_q = mech.get_skill_quality_effects("Shroud", quality=20 + fists_qual_bonus, gemling_quality=False)
    shroud_shade_life_mult = 1.0 + float(shroud_q.get("shade_maximum_life_+%", 0)) / 100.0
    # Quipolatl's Soul Core of Flow (+8% CDR / +8% Duration) & Temporalis (-1.50s flat CD, min 100ms per 0.1.1+ rule).
    gear_cdr_inc = float(g.get("cdr_inc", 0.0))
    flat_skill_cd_s = float(g.get("flat_skill_cd_s", 0.0))

    def _effective_skill_cd(base_cd_s: float, extra_cdr_inc: float = 0.0, *, cdr_more_mult: float = 1.0) -> float:
        adj_base = max(0.10, base_cd_s + flat_skill_cd_s)
        rate = max(0.1, (1.0 + (agg["cdr_inc"] + gear_cdr_inc + extra_cdr_inc) / 100.0) * cdr_more_mult)
        return mech.server_tick_cooldown(max(0.10, adj_base / rate))

    shroud_cdr_bonus = 40.0 if skill_bar_cfg["shroud_cdr"] else 0.0
    shroud_cd = _effective_skill_cd(9.0, shroud_cdr_bonus)
    has_overabundance2 = bool(sp.get("overabundance2", False))
    shades_total = 3 + int(agg["shade_limit"]) + int(g.get("shade_limit", 0.0)) + (1 if has_overabundance2 else 0)
    sa_q_shade_dur = float(
        mech.get_skill_quality_effects("Shadow Assault", quality=20 + fists_qual_bonus, gemling_quality=False).get(
            "shade_duration_+%", 20
        )
    )
    skill_dur_inc_tot = agg.get("skill_dur_inc", 0.0) + float(g.get("skill_dur_inc", 0.0))
    shade_dur = (
        999.0
        if g["infinite_shades"]
        else 6.0
        * (1.0 + (sa_q_shade_dur + agg["shade_dur_inc"] + skill_dur_inc_tot) / 100.0)
        * (0.60 if has_overabundance2 else 1.0)
    )
    shroud_shade_dur = (
        999.0 if g["infinite_shades"] else 6.0 * (1.0 + (agg["shade_dur_inc"] + skill_dur_inc_tot) / 100.0)
    )

    # Eclipse reference duration/recharge (P0-2/Part B #2: Do NOT convert discrete Conceal +10 Darkness into
    # permanent regen! Real Darkness regen, recent-crit Grim Bargain gating, discrete Conceal +10 Darkness on
    # Shroud casts, Shroud Ambush Darkness emptying, and event-driven Glory->Eclipse triggering run inside the
    # discrete combat loop below!)
    cast_spd = max(
        0.2,
        1.0 + (agg["skill_speed"] + agg["cast_speed"] + (20.0 if skill_bar_cfg["eclipse_rapid_cast"] else 0.0)) / 100.0,
    )
    t_ecl_cast = 0.75 / cast_spd
    glory_gen_inc_pct = agg.get("glory_gen_inc", 0.0) + g.get("inc_glory_gen", 0.0)
    glory_gen_mult = 1.0 + glory_gen_inc_pct / 100.0
    has_glorious_ant = agg.get("glorious_anticipation", 0.0) > 0.0
    glory_res = sc.sim_glory_uptime(
        mode="eclipse",
        start_darkness=float(max_dark),
        max_darkness=float(max_dark),
        darkness_regen_per_s=3.0,
        glory_gen_inc_pct=glory_gen_inc_pct,
        cast_time_s=t_ecl_cast,
        eclipse_level=ecl_lv,
        quality=20 + fists_qual_bonus,
        gemling_quality=False,
        has_glorious_anticipation=has_glorious_ant,
        rare_unique_in_presence=1,
        fight_dur_s=180.0,
    )
    ecl_dur = glory_res.active_duration_s
    recharge_s = glory_res.charge_time_s
    ecl_uptime_steady = glory_res.uptime
    # Normal Invoker 20Q Eclipse (`act_int.lua:26997-27003, 27059-27061`, verified live poe2db.tw):
    # `qualityStats` = 25% chance to retain 40% Glory ONLY (`altQualityStats` +2s grace / +2/s drain is Gemling-only!).
    q_ecl_norm = mech.get_skill_quality_effects("Eclipse", quality=20 + fists_qual_bonus, gemling_quality=False)
    ecl_retain_pct_int = max(0, min(100, int(q_ecl_norm.get("chance_to_retain_40%_of_glory_on_use_%", 25))))
    ecl_grace_s = (
        mech.ECLIPSE_BASE_DRAIN_DELAY_MS + q_ecl_norm.get("eclipse_duration_until_darkness_drain_starts_ms", 0)
    ) / 1000.0
    ecl_drain_base_s = (
        max(60.0, 558.0 - 6.0 * int(ecl_lv)) + q_ecl_norm.get("eclipse_base_darkness_drain_per_minute", 0)
    ) / 60.0

    # Unbound Avatar Lv17/19/20 / 0%Q (`other.lua:19692`: base duration 8.0 + 0.1 * (lv - 1), base CD 12.0s!)
    unb_base_dur = 8.0 + 0.1 * (unb_lv - 1)
    unb_dur = unb_base_dur * (1.35 if skill_bar_cfg["unbound_dur"] else 1.0) if use_unbound else 0.0
    unb_cdr_bonus = 40.0 if skill_bar_cfg["unbound_cdr"] else 0.0
    unb_cd_s = _effective_skill_cd(12.0, unb_cdr_bonus)

    # Accuracy & Hit chance vs Lv82 Pinnacle boss (`core.mechanics`), plus Blind (-20% enemy evasion) & Clear Lv82 map monster (941 EV)
    mon82 = mech.monster_stats(82, "pinnacle")
    clear_mon_ev = float(mech.MONSTER_EVASION_TABLE[81])  # 941 at Lv82 (`Misc.lua:6`)
    clear_mon_armour = float(mech.MONSTER_ARMOUR_TABLE[81])  # 5,375 at Lv82 (`Misc.lua:12`)
    precision_acc_pct = 50.0 if eff_precision_tier == 2 else (30.0 if eff_precision_tier == 1 else 0.0)
    # Exact PoB2 `CalcSetup.lua:977` base accuracy: `6 * (lv - 1)` via `base_st.accuracy`!
    tot_acc = (base_st.accuracy + mech.ACCURACY_PER_DEXTERITY * tot_dex + g["flat_acc"] + agg["acc_flat"]) * (
        1.0 + (agg["acc_pct"] + precision_acc_pct) / 100.0
    )
    hit_chance = 1.0 if has_rt_ks else mech.player_hit_chance(tot_acc, mon82.evasion)
    hit_chance_blinded = (
        1.0
        if has_rt_ks
        else mech.player_hit_chance(
            tot_acc, mon82.evasion * max(0.5, 1.0 - 0.20 * max(0.1, 1.0 + agg["blind_effect_inc"] / 100.0))
        )
    )
    clear_hit_chance = 1.0 if has_rt_ks else mech.player_hit_chance(tot_acc, clear_mon_ev)

    # Attack speed (Priority 1 verified: Rapid_Attacks_II.txt +20% inc AS, Rigwalds_Ferocity.txt -10% red AS in WS2,
    # Shadow_Assault.txt Strikes 110% of base — Player Ambush uses Player Final Strike 110%, NOT Shade Dash 90%!)
    # 8s-flask passives (`Stimulants` 7163: +10% AS, `Imbibed Power` 50912: +6% AS) activated on `recent_mana_flask`.
    flask_as_8s = agg.get("as_used_flask_8s", 0.0) if recent_mana_flask else 0.0
    # Fists of Stone Onslaught on Hit (`Keywords.txt`: 20% inc Skill Speed + 10% inc MS for 4s).
    _onslaught_p = min(1.0, max(0.0, float(g.get("fists_onslaught_chance", 0.0)) / 100.0))
    _est_pre_hits_4s = max(4.0, 4.0 * mh["aps"] * 1.1 * (1.0 + (g["inc_as"] + agg["attack_speed"]) / 100.0))
    onslaught_uptime = (1.0 - (1.0 - _onslaught_p) ** _est_pre_hits_4s) if _onslaught_p > 0.0 else 0.0
    onslaught_ss_pct = onslaught_uptime * 20.0
    onslaught_ms_pct = onslaught_uptime * 10.0
    falcon_as_pct = compute_falcon_as_pct(tot_dex, agg)
    inc_as_clear = (
        g["inc_as"]
        + g["inc_skill_speed"]
        + agg["attack_speed"]
        + agg["skill_speed"]
        + falcon_as_pct
        + flask_as_8s
        + onslaught_ss_pct
    )
    inc_as_base = inc_as_clear + agg.get("attack_speed_boss", 0.0)
    as_sup_inc = (20.0 if sp["rapid2"] else 0.0) + (-10.0 if sp["rigwald2"] else 0.0)
    sa_as_more_mult = 0.90 if sp.get("heavy_swing", False) else 1.0
    has_crescendo2 = bool(sp.get("crescendo2", False))
    has_anc_crescendo = bool(sp.get("ancestral_crescendo", False))
    base_sa_aps = mh["aps"]

    # Crit chance & Crit Damage Bonus (Hinekora's Sight additive Inevitable Crit; Supercritical: +75% CDB, 20% less crit!)
    inev = bool(g["inev_crit"] and not has_rt_ks)
    cw_stacks = 0  # FIX #5d: Shade Dash ordinary 20Q grants ZERO Critical Weakness stacks!
    base_crit_pct = mh["crit"] + 0.5 * cw_stacks + float(g.get("flat_base_crit", 0.0))
    inc_crit_uncond = g["inc_crit"] + agg["crit_chance_inc"]
    inc_crit_amb = inc_crit_uncond + g["cc_ambush"] + agg["cc_ambush"]
    sa_crit_more = 0.80 if sp.get("supercritical", False) else 1.0
    sa_cdb_bonus = 75.0 if sp.get("supercritical", False) else 0.0
    cdb_base = 100.0 + g["inc_crit_dmg"] + agg["crit_multi"]
    cdb_clear_uncond = cdb_base + agg.get("opening_blow_crit_multi", 0.0)
    cdb_clear_amb = cdb_clear_uncond + agg["cm_ambush"]
    cdb_uncond = cdb_base + agg["cm_boss"]
    cdb_amb = cdb_uncond + agg["cm_ambush"]

    if has_rt_ks:
        crit_0 = 0.0
        crit_10_amb = 0.0
        crit_exp_norm = mech.CritExpectation(0.0, 1.0, 1.0, 0)
        crit_exp_amb = mech.CritExpectation(0.0, 1.0, 1.0, 0)
        crit_exp_clear_norm = mech.CritExpectation(0.0, 1.0, 1.0, 0)
        crit_exp_clear_amb = mech.CritExpectation(0.0, 1.0, 1.0, 0)
    else:
        crit_0 = min(1.0, (base_crit_pct / 100.0) * max(0.0, 1.0 + inc_crit_uncond / 100.0))
        crit_10_amb = min(1.0, (base_crit_pct / 100.0) * max(0.0, 1.0 + inc_crit_amb / 100.0))
        sa_crit_0 = min(1.0, crit_0 * sa_crit_more)
        sa_crit_amb = min(1.0, crit_10_amb * sa_crit_more)
        crit_exp_norm = mech.effective_crit_expectation(
            sa_crit_0, hit_chance, (cdb_uncond + sa_cdb_bonus) / 100.0, inevitable=inev, accuracy_check=True
        )
        crit_exp_amb = mech.effective_crit_expectation(
            sa_crit_amb, hit_chance, (cdb_amb + sa_cdb_bonus) / 100.0, inevitable=inev, accuracy_check=True
        )
        crit_exp_clear_norm = mech.effective_crit_expectation(
            sa_crit_0, clear_hit_chance, (cdb_clear_uncond + sa_cdb_bonus) / 100.0, inevitable=inev, accuracy_check=True
        )
        crit_exp_clear_amb = mech.effective_crit_expectation(
            sa_crit_amb, clear_hit_chance, (cdb_clear_amb + sa_cdb_bonus) / 100.0, inevitable=inev, accuracy_check=True
        )
    cm_boss_amb = 1.0 + (cdb_amb + sa_cdb_bonus) / 100.0

    # Mana cost via exact PoB2 staged rounding (`CalcOffence.lua:2396-2505`), Efficiency II as separate 0.60x moreCost,
    # Eldritch Battery `Mana Costs are Doubled` (2.0x moreType), and Conceal 1.20x cost multiplier on Shroud!
    has_celestial = bool(agg.get("celestial_concoction", 0.0) > 0.0 or amulet_anoint == "Celestial Concoction")
    cost_eff_pct = agg["mana_cost_eff"] + agg.get("cost_efficiency", 0.0) + g.get("cost_efficiency", 0.0)
    # Priority-1 `Laviangas_Spirits.txt:59` ("This Flask cannot be Used"): Lavianga's Spirits NEVER triggers
    # "if you've used a (Mana) Flask in the past 8 seconds" passives (`4544`, `48974`, `50912`, `7163`, `38895`, `29875`).
    recent_mana_flask = False
    attack_eff_pct = cost_eff_pct + (agg["attack_cost_eff_used_mflask_8s"] if recent_mana_flask else 0.0)
    cost_inc_pct = agg["mana_cost_inc"]
    eb_mana_more = 2.0 if has_eb_ks else 1.0
    # HIGH-3: Fix `extra["mana_cost_to_life"]` vs `agg["mana_cost_to_life_pct"]` mismatch; reject CI when > 0.
    life_conv_frac = min(
        1.0,
        max(
            0.0,
            (
                agg.get("mana_cost_to_life_pct", 0.0)
                + agg.get("mana_cost_to_life", 0.0)
                + jewel_extra.get("mana_cost_to_life", 0.0)
            )
            / 100.0,
        ),
    )
    if is_ci and life_conv_frac > 0.0:
        return None
    cost_div = (1.0 + cost_eff_pct / 100.0) / max(0.25, (1.0 + cost_inc_pct / 100.0) * eb_mana_more)

    def _eff_more_cost(mode: str) -> float:
        if mode == "eff2":
            return 0.60
        if mode == "eff1":
            return 0.70
        return 1.0

    sa_base_mana = float(v10.SA_MANA.get(sa_lv, v10.SA_MANA[max(v10.SA_MANA)]))
    sa_more_cost = 0.60 if sp.get("eff2") else (0.70 if sp.get("eff1") else 1.0)
    sa_sup_mult = (
        float(sp["sup_mana_mult"])
        if "sup_mana_mult" in sp
        else (sp["cost_mult"] / sa_more_cost if sa_more_cost < 1.0 else sp["cost_mult"])
    )
    sa_cost = max(
        1.0,
        _pob2_staged_mana_cost(
            sa_base_mana,
            sa_sup_mult,
            inc_pct=cost_inc_pct,
            more_type_mult=eb_mana_more,
            more_cost_mult=sa_more_cost,
            cost_eff_pct=attack_eff_pct,
            life_conv_frac=life_conv_frac,
        ),
    )
    bon_cost = 0.0
    if bon_sp is not None:
        bon_base_mana = float(v10.BON_MANA.get(bon_lv, v10.BON_MANA[max(v10.BON_MANA)]))
        bon_cost = max(
            1.0,
            _pob2_staged_mana_cost(
                bon_base_mana,
                float(bon_sp["sup_mana_mult"]),
                inc_pct=cost_inc_pct,
                more_type_mult=eb_mana_more,
                more_cost_mult=float(bon_sp["more_cost_mult"]),
                cost_eff_pct=attack_eff_pct,
                life_conv_frac=life_conv_frac,
            ),
        )
    # Shroud linked with Conceal (1.20x) + optional CDR II (1.30x) + optional Magnified Area II (1.30x) + optional Efficiency I/II
    shroud_sup_mult = (
        1.20 * (1.30 if skill_bar_cfg["shroud_cdr"] else 1.0) * (1.30 if skill_bar_cfg["shroud_mag_area"] else 1.0)
    )
    shroud_cost = max(
        1.0,
        _pob2_staged_mana_cost(
            float(v10.SHROUD_MANA.get(shroud_lv, 110)),
            shroud_sup_mult,
            inc_pct=cost_inc_pct,
            more_type_mult=eb_mana_more,
            more_cost_mult=_eff_more_cost(skill_bar_cfg["shroud_eff"]),
            cost_eff_pct=attack_eff_pct,
            life_conv_frac=life_conv_frac,
        ),
    )
    # Eclipse linked with Glorious Carnage (1.00x) + Rapid Casting II (1.00x) + Mobility/Reprieve (1.00x) + optional Efficiency I/II
    ecl_cost = max(
        1.0,
        _pob2_staged_mana_cost(
            float(v10.ECLIPSE_MANA.get(ecl_lv, 116)),
            1.00,
            inc_pct=cost_inc_pct,
            more_type_mult=eb_mana_more,
            more_cost_mult=_eff_more_cost(skill_bar_cfg["eclipse_eff"]),
            cost_eff_pct=cost_eff_pct,
            life_conv_frac=life_conv_frac,
        ),
    )
    # Whispers of the Damned linked with optional CDR II (1.30x), Tireless (1.20x), Prolonged Duration II (1.20x), Chaos Mastery (1.00x), Mobility (1.00x), Efficiency I/II
    whisp_sup_mult = (
        (1.30 if skill_bar_cfg["whispers_cdr"] else 1.0)
        * (1.20 if skill_bar_cfg["whispers_tireless"] else 1.0)
        * (1.20 if skill_bar_cfg["whispers_prolonged_dur"] else 1.0)
    )
    whisp_cost = max(
        1.0,
        _pob2_staged_mana_cost(
            float(v10.WHISPERS_MANA.get(whisp_lv, 85)),
            whisp_sup_mult,
            inc_pct=cost_inc_pct,
            more_type_mult=eb_mana_more,
            more_cost_mult=_eff_more_cost(skill_bar_cfg["whispers_eff"]),
            cost_eff_pct=cost_eff_pct,
            life_conv_frac=life_conv_frac,
        ),
    )
    whisp_cdr_bonus = 40.0 if skill_bar_cfg["whispers_cdr"] else 0.0
    whisp_cd_s = _effective_skill_cd(6.0, whisp_cdr_bonus)
    whisp_charge_step = 0.75 if skill_bar_cfg["whispers_tireless"] else 1.0
    whisp_cast_mode = str(skill_bar_cfg["whispers_cast_mode"])
    if sp.get("rakiata", False) and (not utility_supports or "whispers_cast_mode" not in utility_supports):
        whisp_cast_mode = "on_cooldown"
    ee_has_eff2 = "Efficiency II" in ee_prof["supports"]
    ee_sup_mult = ee_prof["cost_mult"] / 0.60 if ee_has_eff2 else ee_prof["cost_mult"]
    ee_mana_to_life = bool(use_ee and ee_prof.get("mana_to_life", False))
    # MEDIUM-2: When EE is converted to Life cost (`Atalui's Bloodletting`), do NOT apply Mana-only cost modifiers
    # (`agg["mana_cost_inc"]`, `agg["mana_cost_eff"]`); only generic `cost_efficiency` + `attack_cost_eff_used_mflask_8s` apply.
    _ee_generic_cost_eff = (
        agg.get("cost_efficiency", 0.0)
        + g.get("cost_efficiency", 0.0)
        + (agg["attack_cost_eff_used_mflask_8s"] if recent_mana_flask else 0.0)
    )
    ee_raw_cost = (
        max(
            1.0,
            _pob2_staged_mana_cost(
                float(v10.EE_MANA.get(ee_lv, 39)),
                ee_sup_mult,
                inc_pct=0.0 if ee_mana_to_life else cost_inc_pct,
                more_type_mult=1.0 if ee_mana_to_life else eb_mana_more,
                more_cost_mult=0.60 if ee_has_eff2 else 1.0,
                cost_eff_pct=_ee_generic_cost_eff if ee_mana_to_life else attack_eff_pct,
                life_conv_frac=0.0 if ee_mana_to_life else life_conv_frac,
            ),
        )
        if use_ee
        else 0.0
    )
    ee_cost = 0.0 if ee_mana_to_life else ee_raw_cost
    ee_life_cost = ee_raw_cost if ee_mana_to_life else 0.0
    ee_atalui_extra_phys = min(0.40, 0.02 * float(int(ee_life_cost // 20.0))) if ee_mana_to_life else 0.0

    # Mana regeneration & Lavianga's Spirits rate (includes Act 3 Clarity +25% Mana Regen & Act 4 Goddess +30% Mana Flask!)
    # Priority-1 `Laviangas_Spirits.txt:59`: "This Flask cannot be Used but applies its Effect constantly".
    # Be conservative on Altered Brain Chemistry (48974)'s "10% increased Mana Recovery Rate if you've used a Mana
    # Flask in the past 8 seconds" line: only credit its unconditional "+40% increased Mana Recovery from Flasks"
    # line (NOT the unverified 1.10x global rate multiplier) so Late/Chase sustain is 100% bulletproof in-game.
    keystone_mana_rec_mult = 0.50 if has_mom_ks else 1.0
    clarity_mreg_bonus = 50.0 if eff_clarity_tier == 2 else (30.0 if eff_clarity_tier == 1 else 0.0)
    tot_mreg_pct_base = g["mreg"] + agg["mana_regen_pct"] + float(camp_rew.inc_mana_regen_pct) + clarity_mreg_bonus
    tot_mreg_pct = tot_mreg_pct_base + agg["mreg_not_low_mana"]
    flask_rec_inc_tot = (
        float(camp_rew.inc_mana_flask_recovery_pct)
        + agg["flask_mana_rec_inc"]
        + float(g.get("flask_mana_rec_inc", 0.0))
    )
    lav_base_mps = 0.0 if (not eff_use_lavianga) else (185.0 * (1.0 - lavianga_roll_pct / 100.0) * 1.20 / 2.0)
    lav_norm = sc.compute_laviangas_spirits_rate(
        lav_base_mps,
        flask_recovery_inc_pct=flask_rec_inc_tot,
        mana_regen_inc_pct=tot_mreg_pct,
        has_celestial_concoction=has_celestial,
        recovery_rate_mult=keystone_mana_rec_mult,
    )
    lav_ecl = lav_norm

    # Jagged Edge (`Jagged_Edge.txt`, 30 Spirit): 3-4 flat Phys with Melee Attacks per Impale extracted, max 21 shards (8s dur).
    # STRICT RULE: credit 0 shards unless the build actually has an Impale extraction source!
    _impale_chance = min(1.0, max(0.0, (agg.get("impale_chance", 0.0) + g.get("impale_chance", 0.0)) / 100.0))
    _has_impale_sup = any("Impale" in s for s in sp["supports"])
    _has_impale_source = _impale_chance > 0.0 or _has_impale_sup
    if use_jagged_edge and _has_impale_source:
        _je_max = 21 if lv >= 90 else (19 if lv >= 80 else 17)
        _je_min_per, _je_max_per = (3.0, 4.0) if lv >= 90 else (2.0, 3.0)
        _est_hits_8s = max(4.0, 8.0 * mh["aps"] * 1.1 * (1.0 + inc_as_base / 100.0))
        _eff_imp = _impale_chance if _impale_chance > 0.0 else 0.50
        jagged_edge_shards = min(_je_max, round(_est_hits_8s * _eff_imp))
        _je_flat_min = _je_min_per * jagged_edge_shards
        _je_flat_max = _je_max_per * jagged_edge_shards
    else:
        jagged_edge_shards = 0
        _je_flat_min = 0.0
        _je_flat_max = 0.0

    # Base weapon + global flat damage (ALL 5 damage types!)
    base_min_map = {
        "physical": mh["phys"][0] + g["glob_phys"][0] + _je_flat_min,
        "cold": mh["cold"][0] + g["glob_cold"][0],
        "fire": mh["fire"][0] + g["glob_fire"][0],
        "lightning": mh["light"][0] + g["glob_light"][0],
        "chaos": mh["chaos"][0] + g["glob_chaos"][0],
    }
    base_max_map = {
        "physical": mh["phys"][1] + g["glob_phys"][1] + _je_flat_max,
        "cold": mh["cold"][1] + g["glob_cold"][1],
        "fire": mh["fire"][1] + g["glob_fire"][1],
        "lightning": mh["light"][1] + g["glob_light"][1],
        "chaos": mh["chaos"][1] + g["glob_chaos"][1],
    }

    # Global/type % increased damage & gained-as-extra
    # FIX #1: _agg_asc(asc_nodes) ALREADY parses Blizzard (+15% extra_cold) & Thunder (+15% extra_light)! Do NOT double-count!
    # FIX #6: Keep Shadow Assault's skill-local Cold Attunement (+25%) strictly local to SA — NEVER leak into EE!
    # Dynamism (`3688`): 40% increased Damage if you've Triggered a Skill Recently -> active whenever EE is triggering!
    # Nodes 28835 / 56847 (`inc_dmg_while_herald`): generic Damage for ALL hits ONLY when any Herald is active!
    # Specific Herald nodes (`hoi_inc_cold`, `hoa_inc_fire`, `hot_inc_light`): ONLY when THAT specific Herald is active!
    # Global generic Damage (`inc_generic_dmg`, e.g. Apocalypse `38398` -30% reduced Damage): additive on ALL pools!
    hoi_active = eff_herald_mode == "ice"
    hot_active = eff_herald_mode == "thunder"
    hoa_active = eff_herald_mode == "ash"
    ho_chayula_active = bool(chayula_herald_of_dreamer)
    has_active_herald = (eff_herald_mode != "none") or ho_chayula_active
    inc_triggered_rec = (
        agg.get("inc_dmg_triggered_rec", 0.0) if (use_ee or chayula_archon or martial_hollow_resonance) else 0.0
    )
    inc_while_herald = agg.get("inc_dmg_while_herald", 0.0) if has_active_herald else 0.0
    inc_generic_all = agg.get("inc_generic_dmg", 0.0)
    inc_atk_base = (
        agg["inc_attack"]
        + agg["inc_melee"]
        + agg["inc_dagger"]
        + agg["inc_area"]
        + inc_generic_all
        + inc_triggered_rec
        + inc_while_herald
    )
    sa_strike_ad = float(v10.SA_STRIKE_AD.get(sa_lv, v10.SA_STRIKE_AD[max(v10.SA_STRIKE_AD)]))
    sa_dash_ad = float(v10.SA_DASH_AD.get(sa_lv, v10.SA_DASH_AD[max(v10.SA_DASH_AD)]))
    # FIX #4: Whispers of the Damned (`Whispers_of_the_Damned.txt:22-33`) grants Extra Chaos from ALL damage
    # ONLY on empowered attacks (1 per 10 enemy Power, min 1 if >0 Power, max 5 at >=50 Power; Unique boss = 20 Power -> 2).
    whisp_q = mech.get_skill_quality_effects(
        "Whispers of the Damned", quality=20 + fists_qual_bonus, gemling_quality=False
    )
    whisp_q_extra = float(whisp_q.get("dark_whispers_cry_gain_all_damage_%_as_chaos", 10)) / 100.0
    whisp_extra_ch = float(v10.WHISPERS_EXTRA_CH.get(whisp_lv, 0.49)) + whisp_q_extra
    whisp_emp_per_cast = min(5, max(1, int(boss_enemy_power) // 10)) if int(boss_enemy_power) > 0 else 0
    # P1-6: Restore Saqawal's Rune (`extra_cold_all`, `extra_fire_all`, `extra_light_all`) & Fenumus' Rune (`extra_chaos_all`)!
    # Acolyte of Chayula (`Monk3`): Into the Breach (50098) + Lucid Dreaming (52395) Purple/Blue Flames,
    # plus Priority-1 GGPK socketed Remnant supports (`Abundant Remnants I/II`, `Harmonic Remnants I/II`,
    # `Remnant Potency` / `Remnant Resonance`) ONLY when actually socketed & cost-accounted in `skill_bar_cfg`.
    _itb_sups_set = set(skill_bar_cfg.get("itb_sups") or ()) if chayula_waking_dream else set()
    _itb_spawn_mult = (
        1.35 if "Abundant Remnants II" in _itb_sups_set else (1.25 if "Abundant Remnants I" in _itb_sups_set else 1.0)
    )
    _itb_pickup_frac = (
        0.93 if "Harmonic Remnants II" in _itb_sups_set else (0.88 if "Harmonic Remnants I" in _itb_sups_set else 0.80)
    )
    _itb_sup_eff = (
        0.40 if "Remnant Resonance" in _itb_sups_set else (0.25 if "Remnant Potency" in _itb_sups_set else 0.0)
    )
    # Priority-1 GGPK `sup_str.lua:6530-6531`: `Remnant Resonance` imposes a 5000ms (5.0s) pickup delay
    # (`remnant_delay_X_ms = 5000`), discounting cold-start/moving-boss uptime (~0.80x) and fast map-clear
    # pickup uptime (~0.25x, since packs die in <2.5s while moving forward), whereas `Remnant Potency` has 0ms delay!
    _itb_has_resonance_delay = "Remnant Resonance" in _itb_sups_set
    _itb_delay_boss_mult = 0.80 if _itb_has_resonance_delay else 1.0
    _itb_delay_clear_mult = 0.25 if _itb_has_resonance_delay else 1.0
    if chayula_waking_dream:
        _itb_interval = 1.21 if lv >= 90 else (1.22 if lv >= 84 else (1.24 if lv >= 72 else 1.26))
        _itb_inc_eff = 0.50 if lv >= 90 else (0.47 if lv >= 84 else (0.42 if lv >= 72 else 0.36))
        _itb_eff_mult = 1.0 + _itb_inc_eff + (0.50 if chayula_lucid_dreaming else 0.0) + _itb_sup_eff
        _eff_lucid = (lucid_flame or "purple").strip().lower()
        _purple_share = (1.0 if _eff_lucid == "purple" else 0.0) if chayula_lucid_dreaming else (1.0 / 3.0)
        _purple_raw_stacks = (8.0 / _itb_interval) * _itb_spawn_mult * _purple_share * _itb_pickup_frac
        purple_flame_stacks = min(10.0, _purple_raw_stacks * _itb_delay_boss_mult)
        purple_flame_stacks_clear = min(10.0, _purple_raw_stacks * _itb_delay_clear_mult)
        purple_extra_chaos = purple_flame_stacks * 0.07 * _itb_eff_mult
        purple_extra_chaos_clear = purple_flame_stacks_clear * 0.07 * _itb_eff_mult
    else:
        purple_flame_stacks = 0.0
        purple_flame_stacks_clear = 0.0
        purple_extra_chaos = 0.0
        purple_extra_chaos_clear = 0.0

    extra_phys_base = g.get("extra_phys_all", 0.0) / 100.0
    extra_cold_global = (agg["extra_cold"] + g.get("extra_cold_all", 0.0)) / 100.0
    sa_extra_cold_local = 0.25 if sp["cold_att"] else 0.0
    sa_extra_chaos_local = 0.20 if sp.get("chaos_att", False) else 0.0
    extra_light_global = (agg["extra_light"] + g.get("extra_light_all", 0.0)) / 100.0
    extra_fire_base = (agg["extra_fire"] + g.get("extra_fire_all", 0.0)) / 100.0
    # Shared Teachings (41076, `Acolyte_of_Chayula.txt:83-85`, `Keywords.txt:7577-7584`):
    # Keeper of the Flame Melee Hits grant Flame Training (max 5 stacks x 4% = +20% Gain Damage as Extra Chaos).
    flame_training_extra_chaos = 0.20 if chayula_shared_teachings else 0.0
    extra_chaos_base = (
        (agg["extra_chaos"] + g.get("extra_chaos_all", 0.0)) / 100.0 + purple_extra_chaos + flame_training_extra_chaos
    )
    extra_chaos_clear_base = (
        (agg["extra_chaos"] + g.get("extra_chaos_all", 0.0)) / 100.0
        + purple_extra_chaos_clear
        + flame_training_extra_chaos
    )
    _sa_tul_stillness = bool(sp.get("tul_stillness", False))
    _sa_heavy_swing = bool(sp.get("heavy_swing", False))
    _sa_execute2 = bool(sp.get("execute2", False))
    _sa_execute3 = bool(sp.get("execute3", False))
    # Execute II (`Execute_II.txt:46`): 50% more Hit Damage vs Low Life (<35% HP) -> exact harmonic steady-state 1/(0.65+0.35/1.5)
    # Execute III (`Execute_III.txt`): 30% more Hit Damage while YOU are on Low Life + 30% more vs Low-Life enemies (<35% HP).
    _sa_execute2_ss_mult = (1.0 / (0.65 + 0.35 / 1.50)) if _sa_execute2 else 1.0
    _sa_execute3_player_mult = 1.30 if (_sa_execute3 and player_low_life) else 1.0
    _sa_execute3_enemy_ss_mult = (1.0 / (0.65 + 0.35 / 1.30)) if _sa_execute3 else 1.0
    _sa_execute3_ss_mult = _sa_execute3_player_mult * _sa_execute3_enemy_ss_mult
    emp_extra_cold = agg.get("emp_extra_cold", 0.0) / 100.0
    emp_extra_light = agg.get("emp_extra_lightning", 0.0) / 100.0
    emp_extra_fire = agg.get("emp_extra_fire", 0.0) / 100.0
    # Post-conversion type-to-type extra gains (Physical->Chaos + Drenched/Ice Storm/Lightning Storm/Climate Change!)
    extra_phys_chaos_frac = agg["extra_phys_chaos"] / 100.0

    def _build_gain_from_type(is_frozen: bool, *, sa_tul: bool = False) -> dict[str, dict[str, float]] | None:
        gft: dict[str, dict[str, float]] = {}
        if extra_phys_chaos_frac > 0.0:
            gft.setdefault("physical", {})["chaos"] = extra_phys_chaos_frac
        if sa_tul:
            gft.setdefault("cold", {})["chaos"] = gft.get("cold", {}).get("chaos", 0.0) + 0.40
        for src_el in ("cold", "lightning", "fire"):
            for dst_el in ("cold", "lightning", "fire"):
                v_el = agg.get(f"gain_{src_el}_as_{dst_el}", 0.0) / 100.0
                if is_frozen:
                    v_el += agg.get(f"gain_{src_el}_as_{dst_el}_frozen", 0.0) / 100.0
                if v_el > 0.0:
                    gft.setdefault(src_el, {})[dst_el] = v_el
        return gft or None

    _gft_unfrozen = _build_gain_from_type(False)
    _gft_frozen = _build_gain_from_type(True)
    _gft_sa_unfrozen = _build_gain_from_type(False, sa_tul=_sa_tul_stillness)
    _gft_sa_frozen = _build_gain_from_type(True, sa_tul=_sa_tul_stillness)
    _has_frozen_gft = _gft_frozen != _gft_unfrozen

    # Enemy resistance multiplier helper (Rakiata inverts FIRST; Sunder/pen ONLY affect positive res!)
    # P1-13 & P2: Use mon82.chaos_res (0.0) and compute enemy_armour_reduction(armour, actual_phys_hit) dynamically!
    pen_ele_frac = (agg.get("pen_ele", 0.0) + jewel_extra.get("pen_ele", 0.0)) / 100.0
    pen_by_dtype = {
        "cold": pen_ele_frac + agg.get("pen_cold", 0.0) / 100.0,
        "fire": pen_ele_frac + agg.get("pen_fire", 0.0) / 100.0,
        "lightning": pen_ele_frac + agg.get("pen_light", 0.0) / 100.0,
    }
    # Archon of Chayula (34567) + Dominion (26214) + Withered / Withering Disintegration (59451) + Despair curse.
    # Archon_of_Chayula.txt: 20Q grants +5% more Phys & Chaos (25% at 20Q, 20% at 0Q); 25% Wither on Hit (4s);
    # Chayula's Will is a secondary triggered skill (unscaled by Dominion's 66% less Archon Buff effect!),
    # and `Prolonged Duration II` (`sup_str.lua`) grants +35% more duration to BOTH Archon of Chayula and Chayula's Will.
    _archon_sups_set = set(skill_bar_cfg.get("archon_sups") or ()) if chayula_archon else set()
    _arch_prolonged = "Prolonged Duration II" in _archon_sups_set
    _has_any_chaos_dmg = (
        extra_chaos_base > 0.0
        or sa_extra_chaos_local > 0.0
        or whisp_extra_ch > 0.0
        or base_max_map["chaos"] > 0.0
        or extra_phys_chaos_frac > 0.0
        or ho_chayula_active
        or g.get("ele_to_chaos_conv_pct", 0.0) > 0.0
    )
    if chayula_archon and _has_any_chaos_dmg:
        _arch_dur = 10.0 * (1.35 if _arch_prolonged else 1.0)
        _arch_rec = 0.0 if has_dominion else 20.0
        _arch_charge_s = max(0.5, (100.0 / max(1.0, float(boss_enemy_power))) / max(0.5, glory_gen_mult) * 0.20)
        archon_uptime = _arch_dur / (_arch_dur + _arch_rec + _arch_charge_s)
        _arch_buff_scale = 0.34 if has_dominion else 1.0
        _arch_more_pc_base = 0.20 + 0.05 * (float(eff_archon_q) / 20.0)
        archon_more_pc_eff = _arch_more_pc_base * _arch_buff_scale
        archon_avg_more_pc = 1.0 + archon_uptime * archon_more_pc_eff
        _arch_wither_ch = 0.25 * _arch_buff_scale
    else:
        archon_uptime = 0.0
        archon_more_pc_eff = 0.0
        archon_avg_more_pc = 1.0
        _arch_wither_ch = 0.0

    # Withering Presence (`act_int.lua:WitheringPresencePlayer`): 30 Spirit, Lv4..20, frequency 1800-20*(lv-1) ms,
    # base duration 6.0s (+50ms per 1% quality -> 7.0s at 20Q), scaled by Prolonged Duration II (1.35x) & skill_dur_inc.
    wp_active_lv = 0
    wp_wither_stacks = 0.0
    _wp_freq_s = 0.0
    _wp_dur_s = 0.0
    if use_withering_presence:
        if util_base_lv < 4:
            return None
        try:
            wp_active_lv = gm.max_legal_gem_lv(
                "Withering Presence", lv, tot_str, tot_dex, tot_int, cap_override=util_base_lv
            )
        except ValueError:
            return None
        if wp_active_lv < 4:
            return None
        _wp_freq_s = (1800.0 - 20.0 * float(wp_active_lv - 1)) / 1000.0
        _wp_q_tot = 20 + fists_qual_bonus
        _wp_dur_s = (
            (6.0 + 0.05 * float(_wp_q_tot))
            * (1.35 if withering_presence_prolonged else 1.0)
            * max(0.25, 1.0 + (agg.get("skill_dur_inc", 0.0) + g.get("skill_dur_inc", 0.0)) / 100.0)
        )
        wp_wither_stacks = _wp_dur_s / max(0.1, _wp_freq_s)

    # Withered stack steady-state (max 10 per `Withered.txt:52-53`, 4s hit duration, 5% inc Chaos Hit Damage Taken each
    # with Withering Disintegration `59451`). Only counts genuinely active/equipped sources:
    # Archon of Chayula, Blighted Blade, Withering Presence, and Withering Touch (`sup_int.lua`: 175% per 100% ail_th,
    # rollovercapped, 4s duration) on Shadow Assault or Chayula's Will!
    _est_boss_aps = max(1.0, mh["aps"] * 1.1 * (1.0 + (inc_as_base + as_sup_inc) / 100.0))
    _est_total_hits_s = _est_boss_aps * (1.5 + 0.4 * shades_total)
    _wt_wither_rate_s = 0.0
    _sa_has_wt = bool(sp.get("withering_touch", False))
    _arch_has_wt = "Withering Touch" in _archon_sups_set
    if _sa_has_wt or (_arch_has_wt and chayula_archon and archon_uptime > 0.0):
        # Conservative pre-Wither Chaos hit estimate for Withering Touch (`1.75 * chaos_hit / boss_ail_th`, rollovercapped).
        _wt_base_phys = 0.5 * (base_min_map["physical"] + base_max_map["physical"])
        _wt_base_ele = sum(0.5 * (base_min_map[dt] + base_max_map[dt]) for dt in ("fire", "cold", "lightning"))
        _wt_base_ch = 0.5 * (base_min_map["chaos"] + base_max_map["chaos"])
        _wt_conv_ch = _wt_base_ele if g.get("ele_to_chaos_conv_pct", 0.0) >= 100.0 else 0.0
        _wt_base_tot = _wt_base_phys + _wt_base_ele + _wt_base_ch
        _wt_inc_ch = max(1.0, 1.0 + (inc_atk_base + agg["inc_chaos"]) / 100.0)
        _wt_cm = 1.0 + min(1.0, crit_0) * max(0.0, cdb_uncond / 100.0) if not has_rt_ks else 1.0
        _wt_ail_th = max(1.0, float(mon82.ailment_threshold))
        if _sa_has_wt:
            _wt_sa_ch_raw = (
                (
                    _wt_base_ch
                    + _wt_conv_ch
                    + _wt_base_phys * extra_phys_chaos_frac
                    + _wt_base_tot * (extra_chaos_base + sa_extra_chaos_local)
                )
                * sa_strike_ad
                * _wt_inc_ch
                * archon_avg_more_pc
                * _wt_cm
                * hit_chance
            )
            _wt_wither_rate_s += _est_total_hits_s * (1.75 * _wt_sa_ch_raw / _wt_ail_th)
        if _arch_has_wt and chayula_archon and archon_uptime > 0.0:
            _cw_lv_wt = (20 if lv >= 90 else (19 if lv >= 84 else (17 if lv >= 72 else 15))) + (
                1 if "Chaos Mastery" in _archon_sups_set else 0
            )
            _cw_ad_wt = ARCHON_TORNADO_AD_TABLE.get(_cw_lv_wt, 1.63)
            _cw_dur_wt = 8.0 * (1.35 if _arch_prolonged else 1.0)
            _cw_hps_wt = (_cw_dur_wt / 3.0) * 5.0 * archon_uptime
            _cw_more_wt = (1.30 if "Concentrated Area" in _archon_sups_set else 1.0) * (
                1.30 if "Close Combat II" in _archon_sups_set else 1.0
            )
            _cw_ch_ext = extra_chaos_base + (0.20 if "Chaos Attunement" in _archon_sups_set else 0.0)
            _wt_cw_ch_raw = (
                (_wt_base_ch + _wt_conv_ch + _wt_base_phys * (0.70 + extra_phys_chaos_frac) + _wt_base_tot * _cw_ch_ext)
                * _cw_ad_wt
                * _wt_inc_ch
                * _cw_more_wt
                * archon_avg_more_pc
                * _wt_cm
                * hit_chance
            )
            _wt_wither_rate_s += _cw_hps_wt * (1.75 * _wt_cw_ch_raw / _wt_ail_th)
    _wither_rate_s = (
        archon_uptime * _arch_wither_ch * _est_total_hits_s
        + (0.50 * _est_boss_aps * 0.55 if has_blighted_blade else 0.0)
        + _wt_wither_rate_s
    )
    wither_stacks = min(10.0, wp_wither_stacks + _wither_rate_s * 4.0)
    wither_chaos_taken_mult = (1.0 + 0.05 * wither_stacks) if has_wither_disint else 1.0

    # Blink travel skill (`Blink.txt:12-31,50-107`): 60 Spirit, 0 Mana, Must be active in both Weapon Sets.
    # Portent Amulet grants Level 20 Blink at 0 Spirit and 0% quality (no INT gem-level cap, no 20Q CDR per `CalcSetup.lua:2038`).
    blink_active_lv = 0
    blink_cd_s: float | None = None
    blink_dist_m: float | None = None
    _portent_blink_grant = str(eff_amulet or "").strip().lower() == "portent_blink"
    if use_blink:
        if _portent_blink_grant:
            blink_active_lv = 18
            _, _, _b_cd, _b_dist = BLINK_LEVEL_TABLE[18]
            _b_q_tot = 0
        elif blink_level is not None:
            blink_active_lv = max(8, min(20, int(blink_level), util_base_lv))
            _b_rlv, _b_rint, _b_cd, _b_dist = BLINK_LEVEL_TABLE[blink_active_lv]
            if lv < _b_rlv or tot_int < _b_rint:
                return None
            _b_q_tot = eff_blink_q_in + fists_qual_bonus
        else:
            if util_base_lv < 8:
                return None
            blink_active_lv = gm.max_legal_gem_lv("Blink", lv, tot_str, tot_dex, tot_int, cap_override=util_base_lv)
            if blink_active_lv <= 0:
                return None
            blink_active_lv = max(8, min(20, blink_active_lv))
            _, _, _b_cd, _b_dist = BLINK_LEVEL_TABLE[blink_active_lv]
            _b_q_tot = eff_blink_q_in + fists_qual_bonus
        _b_sup_cdr = 40.0 if eff_blink_sup_mode == "cdr2" else 0.0
        _b_more_cdr = 0.50 if eff_blink_sup_mode == "uhtred" else 1.0
        blink_cd_s = round(_effective_skill_cd(_b_cd, _b_q_tot * 0.5 + _b_sup_cdr, cdr_more_mult=_b_more_cdr), 3)
        # GGPK `act_int.lua:1311-1316`: travel distance is `altQualityStats` (Gemling-only); Monk gets CDR quality only.
        blink_dist_m = round(_b_dist, 2)
    batwing_brume_active = bool(use_belmunds_bane and g.get("grants_batwing_brume", 0.0) > 0.0)
    batwing_brume_cd_s = round(_effective_skill_cd(4.0, 40.0), 3) if batwing_brume_active else None

    # Blasphemy auto-curse aura (`Blasphemy.txt:73-115,134-206`, GGPK `act_int.lua:950-1090`):
    # 60 Spirit per socketed Curse, 0 cast time / 0 mana cost, (41-47)% less Curse Magnitudes at Lv8-20.
    # Normal qualityStats: `+0.5%/Q` Reservation Efficiency only (`curse_effect_+%` altQualityStats is Gemling-only).
    blas_active_lv = 0
    blas_less_mag_pct = 0
    blas_mag_mult = 1.0
    if use_blasphemy_curse:
        if util_base_lv < 8:
            return None
        blas_active_lv = gm.max_legal_gem_lv("Blasphemy", lv, tot_str, tot_dex, tot_int, cap_override=util_base_lv)
        if blas_active_lv <= 0:
            return None
        blas_less_mag_pct = BLASPHEMY_LESS_MAG_PCT[max(8, min(25, blas_active_lv))]
        blas_mag_mult = 1.0 - blas_less_mag_pct / 100.0

    # Despair curse (`Despair.txt:18,21-22,23,31-32,60-204`, GGPK `act_int.lua:5425-5435`): 0.70s cast time,
    # 1.5s application delay, enemy-level cap (0 = uncapped), normal qualityStats `+0.5%/Q` Curse Magnitude.
    despair_via_blasphemy = bool(use_blasphemy_curse and eff_blas_curse == "despair")
    use_despair_manual = bool(use_despair and not despair_via_blasphemy)
    despair_cost = 0.0
    despair_dur_s = 9.0
    despair_cast_dt = (
        0.0 if despair_via_blasphemy else 0.70 / max(0.2, 1.0 + (agg["skill_speed"] + agg["cast_speed"]) / 100.0)
    )
    despair_active_lv = 0
    despair_max_enemy_lv = 0
    despair_blocked_by_cap = False
    despair_uptime = 0.0
    despair_base_pen_unscaled = 0.0  # Before enemy rarity mult & level cap
    if use_despair or despair_via_blasphemy:
        if util_base_lv < 9:
            return None
        _desp_lv_raw = gm.max_legal_gem_lv("Despair", lv, tot_str, tot_dex, tot_int, cap_override=util_base_lv)
        if _desp_lv_raw > 0:
            _desp_lv_clamped = max(9, min(25, _desp_lv_raw))
            _desp_base_mana, despair_dur_s, _desp_raw, despair_max_enemy_lv = DESPAIR_LEVEL_TABLE[_desp_lv_clamped]
            _desp_q_mag_pct = float(int((20 + fists_qual_bonus) * 0.5))
            if despair_via_blasphemy:
                despair_active_lv = _desp_lv_clamped
                despair_uptime = 1.0
                despair_base_pen_unscaled = _desp_raw * (1.0 + _desp_q_mag_pct / 100.0) * blas_mag_mult
                if despair_max_enemy_lv > 0 and 82 > despair_max_enemy_lv:
                    despair_blocked_by_cap = True
                despair_cost = 0.0
            elif despair_max_enemy_lv > 0 and 82 > despair_max_enemy_lv:
                despair_blocked_by_cap = True
            else:
                despair_active_lv = _desp_lv_clamped
                despair_uptime = despair_dur_s / (despair_dur_s + DESPAIR_APPLY_DELAY_S + despair_cast_dt)
                despair_base_pen_unscaled = _desp_raw * (1.0 + _desp_q_mag_pct / 100.0) * despair_uptime
                despair_cost = max(
                    1.0,
                    _pob2_staged_mana_cost(
                        _desp_base_mana,
                        1.00,
                        inc_pct=cost_inc_pct,
                        more_type_mult=eb_mana_more,
                        more_cost_mult=1.0,
                        cost_eff_pct=cost_eff_pct,
                        life_conv_frac=life_conv_frac,
                    ),
                )
    despair_enemy_res_pen = (
        0.0
        if (despair_max_enemy_lv > 0 and 82 > despair_max_enemy_lv)
        else despair_base_pen_unscaled * CURSE_RARITY_MULT["unique"]
    )

    # Elemental Weakness via Blasphemy (`Elemental_Weakness.txt:169-310`, GGPK `act_int.lua:6168-6178`).
    ew_active_lv = 0
    ew_max_enemy_lv = 0
    ew_blocked_by_cap = False
    ew_base_pen_unscaled = 0.0  # Before enemy rarity mult & level cap
    if use_blasphemy_curse and eff_blas_curse == "elemental_weakness":
        if util_base_lv < 7:
            return None
        _ew_lv_raw = gm.max_legal_gem_lv("Elemental Weakness", lv, tot_str, tot_dex, tot_int, cap_override=util_base_lv)
        if _ew_lv_raw > 0:
            _ew_lv_clamped = max(7, min(25, _ew_lv_raw))
            _, _, _ew_raw, ew_max_enemy_lv = ELEMENTAL_WEAKNESS_LEVEL_TABLE[_ew_lv_clamped]
            ew_active_lv = _ew_lv_clamped
            _ew_q_mag_pct = float(int((20 + fists_qual_bonus) * 0.5))
            ew_base_pen_unscaled = _ew_raw * (1.0 + _ew_q_mag_pct / 100.0) * blas_mag_mult
            if ew_max_enemy_lv > 0 and 82 > ew_max_enemy_lv:
                ew_blocked_by_cap = True
    ew_enemy_res_pen = (
        0.0 if (ew_max_enemy_lv > 0 and 82 > ew_max_enemy_lv) else ew_base_pen_unscaled * CURSE_RARITY_MULT["unique"]
    )

    _res_mult_cache: dict[tuple[str, bool, bool, float, bool, str, int], float] = {}

    def _res_mult(
        dtype: str,
        *,
        is_crit: bool,
        rakiata_on: bool,
        boss_ele_res: float = 0.50,
        is_clear: bool = False,
        enemy_rarity: str | None = None,
        enemy_lv: int = 82,
    ) -> float:
        if dtype == "physical":
            return 1.0  # Physical armour mitigation applied dynamically per-hit with actual physical hit damage!
        # Default clear rarity is "rare" (30% less curse effect, conservative for the 10-mob pack with a 12x HP Rare leader).
        rar = enemy_rarity if enemy_rarity is not None else ("rare" if is_clear else "unique")
        ck = (dtype, is_crit, rakiata_on, boss_ele_res, is_clear, rar, enemy_lv)
        val = _res_mult_cache.get(ck)
        if val is not None:
            return val
        rar_mult = CURSE_RARITY_MULT[rar]
        if dtype == "chaos":
            if g.get("enemy_chaos_res_zero", 0.0) > 0.0:
                # Original Sin (1.0 rework): "Chaos Resistance of Enemies in your Presence is 0" (overrides Despair;
                # Withered is increased Chaos Damage Taken so it still multiplies on boss!).
                val = 1.0 if is_clear else wither_chaos_taken_mult
                _res_mult_cache[ck] = val
                return val
            if is_clear:
                _d_pen = (
                    despair_base_pen_unscaled * rar_mult
                    if (despair_via_blasphemy and (despair_max_enemy_lv == 0 or enemy_lv <= despair_max_enemy_lv))
                    else 0.0
                )
                val = 1.0 - (float(mon82.chaos_res) - _d_pen)
            else:
                _d_pen = (
                    despair_base_pen_unscaled * rar_mult
                    if (despair_max_enemy_lv == 0 or enemy_lv <= despair_max_enemy_lv)
                    else 0.0
                )
                val = (1.0 - (float(mon82.chaos_res) - _d_pen)) * wither_chaos_taken_mult
            _res_mult_cache[ck] = val
            return val
        if g.get("coming_calamity", 0.0) > 0.0:
            # Priority-1 live `poe2db.tw/us/The_Coming_Calamity`:
            # "Enemies in your Presence have no Elemental Resistances"
            # Overrides enemy Elemental Resistances to 0% for ALL hits across all 3 Monk ascendancies!
            val = 1.0
            _res_mult_cache[ck] = val
            return val
        _ew_pen = ew_base_pen_unscaled * rar_mult if (ew_max_enemy_lv == 0 or enemy_lv <= ew_max_enemy_lv) else 0.0
        _base_r = boss_ele_res - _ew_pen
        res = -_base_r if rakiata_on else _base_r
        if (
            is_crit
            and (use_sunder or (dtype == "lightning" and g.get("crit_ignores_light_res", 0.0) > 0.0))
            and res > 0.0
        ):
            res = 0.0
        eff_res = mech.effective_penetration_res(res, pen_by_dtype.get(dtype, pen_ele_frac))
        val = 1.0 - eff_res
        _res_mult_cache[ck] = val
        return val

    # Persistent Spirit buffs (`Attrition` Lv17/19/20 + 20Q; `Elemental Conflux` Lv17/19/20 + all_gem_lv + 20Q)
    conflux_lv = min(
        30,
        util_base_lv
        + all_gem_lv
        + (1 if skill_bar_cfg["conflux_cold_mastery"] else 0)
        + (2 if skill_bar_cfg["conflux_uhtred"] in ("omen", "augury") else 0),
    )
    _conflux_q_more = float(int((20 + fists_qual_bonus) * 0.5)) / 100.0
    conflux_more_single = (((39.0 + float(conflux_lv)) / 100.0) + _conflux_q_more) if use_ele_conflux_buff else 0.0
    # Randomly picks Fire, Cold, or Lightning each cycle (equal 1/3 probability -> expected 1 + conflux_more/3 per element!)
    _conflux_ele_more = 1.0 + conflux_more_single / 3.0
    attrition_max_pct = {17: 56.0, 19: 58.0, 20: 59.0}.get(util_base_lv, 59.0) if use_attrition else 0.0
    # Attrition quality (`act_str.lua:1194-1196`): -0.25 stacks per quality -> 20Q = -5 stacks (32-5=27s Lv17, 31-5=26s Lv19/20).
    _attr_q_red = int((20 + fists_qual_bonus) * 0.25)
    attrition_cull_s = max(1.0, float((32 if util_base_lv <= 17 else 31) - _attr_q_red)) if use_attrition else 1e9

    # Precomputed constants & memoized pipeline stages for Shadow Assault (exact parity with resolve_damage_pipeline)
    if has_aof_ks:
        _sa_global_conv: dict[str, dict[str, float]] | None = {
            "physical": {"fire": 0.75},
            "cold": {"fire": 0.75},
            "lightning": {"fire": 0.75},
        }
    elif g.get("ele_to_chaos_conv_pct", 0.0) >= 100.0:
        # Original Sin (1.0 rework): 100% of Elemental Damage Converted to Chaos Damage.
        _sa_global_conv = {
            "cold": {"chaos": 1.0},
            "fire": {"chaos": 1.0},
            "lightning": {"chaos": 1.0},
        }
    else:
        _sa_global_conv = None
    # Keywords.txt:2621-2636,7848-7853. Spectral Shades convert all physical
    # damage to chaos. Other global conversion competes for the same damage.
    _spectral_shades = bool(agg.get("spectral_shades"))
    _shade_conv = dict(_sa_global_conv or {})
    if _spectral_shades:
        _shade_conv["physical"] = {**_shade_conv.get("physical", {}), "chaos": 1.0}
    _sa_has_lunaris = bool(gear["has_lunaris"])
    _sa_has_lucky_ambush = bool(gear.get("has_lucky_ambush", False))
    _ambush_bleed_hands = int(gear.get("has_ambush_bleed_hands", 0))
    _base_bleed_chance = (
        0.0
        if has_wither_disint
        else min(1.0, max(0.0, (agg.get("bleed_chance", 0.0) + agg.get("bleed_chance_pct", 0.0)) / 100.0))
    )
    _sa_has_ib2 = bool(sp.get("ice_bite2", False))
    _sa_oisins_oath = bool(sp.get("oisins_oath", False))
    _sa_breachlords_rift = bool(sp.get("breachlords_rift", False))
    _sa_rakiata_on = bool(sp["rakiata"])
    _sa_ele_focus = bool(sp.get("ele_focus", False))
    _sa_ele_confl = bool(sp.get("ele_confluence", False))
    _sa_can_ailment = not (_sa_ele_focus or _sa_ele_confl)
    _sa_ea_more = (
        (1.25 if sp["ea2"] else (1.20 if _sa_ele_confl else 1.0)) * (1.25 if _sa_ele_focus else 1.0) * _conflux_ele_more
    )
    _sa_cold_att_pen = 0.50 if sp["cold_att"] else 1.0
    # P1-7: Vorana's Siege grants 25% MORE damage ONLY against isolated targets (`boss`), 1.0x against non-isolated pack clear!
    # Concentrated Area (`Concentrated_Area.txt:13-14, 358`; `Shadow_Assault.txt:24, 35, 46` all 3 stat sets `is area damage [1]`):
    # 30% MORE Area Damage on all SA strikes & Shade dashes, at 50% LESS Area of Effect (applied to Clear coverage + AoE QoL)!
    # Embitter (`Embitter.txt:63-94, 137-140`, `CalcOffence.lua:4305-4309`): 100% cost mult in 1.0.0, redirects ALL extra gained damage to Cold!
    # Part B #4: Close Combat II (`Close_Combat_II.txt:13-16`): 1.30x point-blank player melee (<=1m), 1.15x midpoint on Shade dashes & Clear!
    _sa_vorana_boss = 1.25 if sp["vorana"] else 1.0
    _sa_conc_area = bool(sp.get("conc_area", False))
    _sa_embitter = bool(sp.get("embitter", False))
    _sa_cc2_on = bool(sp["cc2"])
    _sa_g_more_common_no_vorana = (
        (1.30 if sp["rigwald2"] else 1.0) * (1.30 if _sa_conc_area else 1.0) * flesh_less_mults["less_damage"]
    )
    _agg_inc_ambush = agg["inc_ambush"]
    _agg_shade_dmg_inc = agg.get("shade_dmg_inc", 0.0)
    # Way of the Mountain (51546): 15% more damage ONLY on "Attacks you use yourself" (STRICTLY excludes Shade Echoes!).
    # Dynamic Freeze/Stun cadence replaces hardcoded 0.25: updated from actual boss freezes after boss loop, seeded here
    # cleanly by whether the build has Cold/Freeze capability (0.0 if Resolute/no-ailment without Freeze).
    _mountain_init_u = (
        0.65
        if (martial_mountain and _sa_can_ailment and base_max_map.get("cold", 0.0) + extra_cold_global > 0.0)
        else (0.20 if martial_mountain else 0.0)
    )
    mountain_uptime = _mountain_init_u
    # Martial Master (61586) + Martial Adept (41751): Combo Finisher II (+50% more damage on player melee hits every 8
    # Combo; Adept doubles Combo gain -> every 4 hits) strictly on player hits (NEVER Shade Echoes!).
    _martial_combo_player_more = (1.0 + 0.50 / (4.0 if martial_adept else 8.0)) if martial_master else 1.0
    # Hollow Form (1739, `Skills/other.lua:8899-8990`): channels at 0.70x AS with -15% less damage (0.595x sustained,
    # cannot gain Power Charges while channelling, astral images are NOT Shades so Shade Echoes do NOT trigger).
    _hollow_form_player_mult = 0.595 if eff_hollow_form else 1.0
    _mountain_player_more = (1.0 + 0.15 * mountain_uptime) * _martial_combo_player_more * _hollow_form_player_mult
    # 8s-flask passive Crystal Elixir (38895): +50% inc Elemental Damage with Attack Skills when recent_mana_flask.
    flask_ele_atk_8s = agg.get("inc_ele_atk_used_flask_8s", 0.0) if recent_mana_flask else 0.0
    # `HeraldOfBloodPlayer` (`act_str.lua:7491`): +20% inc Physical damage is Gemling-only `altQualityStats`!
    _agg_inc_phys = agg["inc_phys"]
    _agg_inc_cold_all = (
        agg["inc_ele"] + agg["inc_cold"] + flask_ele_atk_8s + (agg["hoi_inc_cold"] if hoi_active else 0.0)
    )
    _agg_inc_fire_all = (
        agg["inc_ele"] + agg["inc_fire"] + flask_ele_atk_8s + (agg.get("hoa_inc_fire", 0.0) if hoa_active else 0.0)
    )
    _agg_inc_light_all = (
        agg["inc_ele"] + agg["inc_light"] + flask_ele_atk_8s + (agg.get("hot_inc_light", 0.0) if hot_active else 0.0)
    )
    _agg_inc_chaos = agg["inc_chaos"]
    _more_max_light_mult = 1.0 + agg.get("more_max_light_dmg", 0.0) / 100.0
    _floor = math.floor

    _sa_base_pipe_cache: dict[tuple[bool, bool, bool, bool, bool, bool, bool], tuple[tuple[float, float], ...]] = {}
    _sa_mit_cache: dict[
        tuple[bool, bool, float, bool], tuple[float, float, float, float, float, float, float, float, float]
    ] = {}
    _sa_state_cache: dict[tuple[bool, bool, bool, bool, bool, bool, float, bool, bool], list] = {}

    def _get_sa_base_ranges(
        lunaris_conv: bool,
        ib_eff: bool,
        whisp_eff: bool,
        emp_eff: bool,
        is_frozen: bool,
        spectral: bool,
        is_clear: bool = False,
    ) -> tuple[tuple[float, float], ...]:
        frz_k = is_frozen and _has_frozen_gft
        bk = (lunaris_conv, ib_eff, whisp_eff, emp_eff, frz_k, spectral, is_clear)
        cached = _sa_base_pipe_cache.get(bk)
        if cached is not None:
            return cached
        gft_use = _gft_sa_frozen if frz_k else _gft_sa_unfrozen
        _ex_ch_sa = extra_chaos_clear_base if is_clear else extra_chaos_base
        gfa_use = {
            **({"physical": extra_phys_base} if extra_phys_base > 0.0 else {}),
            "cold": extra_cold_global
            + sa_extra_cold_local
            + (0.30 if ib_eff else 0.0)
            + (emp_extra_cold if emp_eff else 0.0),
            "lightning": extra_light_global + (emp_extra_light if emp_eff else 0.0),
            "fire": extra_fire_base + (emp_extra_fire if emp_eff else 0.0),
            "chaos": _ex_ch_sa + sa_extra_chaos_local + (whisp_extra_ch if whisp_eff else 0.0),
        }
        if _sa_embitter:
            # Exact PoB2 `CalcOffence.lua:4305-4309` (`DamageGainIsOnlyCold`): all non-Cold extra gains become Extra Cold!
            gfa_use = {
                "cold": gfa_use["cold"] + gfa_use["lightning"] + gfa_use["fire"] + gfa_use["chaos"],
                "lightning": 0.0,
                "fire": 0.0,
                "chaos": 0.0,
            }
            if gft_use:
                gft_use = {src_t: {"cold": sum(dst_map.values())} for src_t, dst_map in gft_use.items()}
        pipe = mech.resolve_damage_pipeline(
            base_min_map,
            base_max_map,
            skill_conv={"physical": {"cold": 1.0}} if lunaris_conv else None,
            global_conv=_shade_conv if spectral else _sa_global_conv,
            gain_from_type=gft_use,
            gain_from_all=gfa_use,
            round_endpoints=False,
        )
        res = tuple(
            (
                pipe.post_conversion_min[dt] + pipe.gained_min[dt],
                (pipe.post_conversion_max[dt] + pipe.gained_max[dt])
                * (_more_max_light_mult if dt == "lightning" else 1.0),
            )
            for dt in mech.DAMAGE_TYPES
        )
        _sa_base_pipe_cache[bk] = res
        return res

    def _get_sa_mit(
        is_ambush: bool, is_clear: bool, boss_ele_res: float, is_empowered: bool = False
    ) -> tuple[float, float, float, float, float, float, float, float, float]:
        # PoE2 1.0 Rakiata's Flow (`data/poe2db_1.0/Rakiatas_Flow.txt:15,39-40`):
        # ONLY inverts enemy Monster Elemental Resistance values if the Attack is Empowered
        # (via Whispers of the Damned OR Ancestral Crescendo Final Strike per `CalcOffence.lua:3886`!).
        rak_eff = _sa_rakiata_on and is_empowered
        mk = (is_ambush, is_clear, boss_ele_res, rak_eff)
        cached = _sa_mit_cache.get(mk)
        if cached is not None:
            return cached
        if is_clear:
            ce = crit_exp_clear_amb if is_ambush else crit_exp_clear_norm
            h_ch = clear_hit_chance
            cdb_tot = (cdb_clear_amb if is_ambush else cdb_clear_uncond) + sa_cdb_bonus
        else:
            ce = crit_exp_amb if is_ambush else crit_exp_norm
            h_ch = hit_chance
            cdb_tot = (cdb_amb if is_ambush else cdb_uncond) + sa_cdb_bonus
        p_crit = ce.effective_crit_chance
        crit_mult = ce.damage_multiplier
        crit_hit_mult = 1.0 + cdb_tot / 100.0
        nc_sh = max(0.0, 1.0 - p_crit)
        cr_sh = max(0.0, crit_mult - nc_sh)
        factors: list[float] = []
        for dt in mech.DAMAGE_TYPES:
            rm_nc = _res_mult(dt, is_crit=False, rakiata_on=rak_eff, boss_ele_res=boss_ele_res, is_clear=is_clear)
            rm_cr = _res_mult(dt, is_crit=True, rakiata_on=rak_eff, boss_ele_res=boss_ele_res, is_clear=is_clear)
            if p_crit <= 0.0:
                eff_rm = rm_nc
            else:
                eff_rm = (nc_sh * rm_nc + cr_sh * rm_cr) / max(1e-9, crit_mult)
            factors.append(crit_mult * h_ch * eff_rm)
        # Return (p_crit, mf_p, mf_f, mf_c, mf_l, mf_ch, unmit_factor, crit_hit_mult, crit_share_frac)
        unmit_factor = crit_mult * h_ch
        crit_share_frac = cr_sh / max(1e-9, crit_mult)
        res = (
            p_crit,
            factors[0],
            factors[1],
            factors[2],
            factors[3],
            factors[4],
            unmit_factor,
            crit_hit_mult,
            crit_share_frac,
        )
        _sa_mit_cache[mk] = res
        return res

    def _compute_sa_hit_pos(
        is_ambush: bool,
        is_shade: bool,
        unb_on: bool,
        ice_bite_on: bool,
        cond_inc_add: float,
        cond_ele_add: float,
        taken_mult: float,
        cold_taken_add: float,
        boss_ele_res: float = 0.50,
        whisp_empowered: bool = False,
        is_clear: bool = False,
        is_frozen: bool = False,
        extra_more_mult: float = 1.0,
        is_anc_boosted: bool = False,
        light_taken_add: float = 0.0,
        fire_taken_add: float = 0.0,
        phys_taken_add: float = 0.0,
        armour_broken_frac: float = 0.0,
    ) -> tuple[float, float, float, float, float, float, float, float]:
        ib_eff = ice_bite_on and _sa_has_ib2
        whisp_eff = whisp_empowered and (not is_shade)
        emp_eff = (whisp_empowered or is_anc_boosted) and (not is_shade)
        frz_eff = is_frozen and _has_frozen_gft
        sk = (is_ambush, is_shade, unb_on, ib_eff, whisp_eff, emp_eff, boss_ele_res, is_clear, frz_eff)
        slot = _sa_state_cache.get(sk)
        if slot is None:
            lunaris_conv = is_ambush and _sa_has_lunaris and (not is_shade)
            (p_min, p_max), (f_min, f_max), (c_min, c_max), (l_min, l_max), (ch_min, ch_max) = _get_sa_base_ranges(
                lunaris_conv, ib_eff, whisp_eff, emp_eff, frz_eff, is_shade and _spectral_shades, is_clear=is_clear
            )
            p_crit, mf_p, mf_f, mf_c, mf_l, mf_ch, unmit_f, cr_hm, cr_sf = _get_sa_mit(
                is_ambush, is_clear, boss_ele_res, is_empowered=emp_eff
            )
            # P2: Wire shade_dmg_inc into Shade hits!
            inc_base = (
                inc_atk_base + (_agg_inc_ambush if is_ambush else 0.0) + (_agg_shade_dmg_inc if is_shade else 0.0)
            )
            ele_more = _sa_ea_more * (sc.UNBOUND_AVATAR_MORE_ELE if unb_on else 1.0)
            # P0-4: Player Ambush uses Player Final Strike (`sa_strike_ad`), NEVER Shade Dash (`sa_dash_ad`)!
            # P1-7: Vorana's Siege 1.25x applies ONLY vs isolated boss, 1.0x in non-isolated pack clear!
            # Part B #4: Close Combat II applies 1.30x on point-blank player boss melee (<=1m) and 1.15x midpoint on Shade dashes & Clear!
            vorana_m = 1.0 if is_clear else _sa_vorana_boss
            cc2_m = (1.15 if (is_shade or is_clear) else 1.30) if _sa_cc2_on else 1.0
            g_more = (
                (sa_dash_ad if is_shade else sa_strike_ad)
                * _sa_g_more_common_no_vorana
                * cc2_m
                * vorana_m
                * (dark_more if (is_ambush and not is_shade) else 1.0)
                * (_mountain_player_more if not is_shade else 1.0)
            )
            g_more = max(g_more, 0.0)
            is_lucky = bool(is_ambush and not is_shade and _sa_has_lucky_ambush)
            enemy_ar = clear_mon_armour if is_clear else mon82.armour
            slot = [
                None,
                None,
                None,
                0.0 if has_aof_ks else p_min,
                0.0 if has_aof_ks else p_max,
                f_min,
                f_max,
                0.0 if has_aof_ks else c_min,
                0.0 if has_aof_ks else c_max,
                0.0 if has_aof_ks else l_min,
                0.0 if has_aof_ks else l_max,
                0.0 if has_aof_ks else ch_min,
                0.0 if has_aof_ks else ch_max,
                mf_p,
                mf_f,
                mf_c,
                mf_l,
                mf_ch,
                p_crit,
                g_more,
                g_more * (ele_more * _sa_cold_att_pen),
                g_more * ele_more,
                inc_base + _agg_inc_phys,
                inc_base + _agg_inc_fire_all,
                inc_base + _agg_inc_cold_all,
                inc_base + _agg_inc_light_all,
                inc_base + _agg_inc_chaos,
                is_lucky,
                enemy_ar,
                unmit_f,
                cr_hm,
                cr_sf,
            ]
            _sa_state_cache[sk] = slot

        if slot[0] == cond_inc_add and slot[1] == cond_ele_add:
            avg_p, out_p, out_p_fb, out_f, out_f_unmit, out_c, out_l, out_ch, p_crit = slot[2]
        else:
            (
                _,
                _,
                _,
                p_min,
                p_max,
                f_min,
                f_max,
                c_min,
                c_max,
                l_min,
                l_max,
                ch_min,
                ch_max,
                mf_p,
                mf_f,
                mf_c,
                mf_l,
                mf_ch,
                p_crit,
                g_more,
                g_fl,
                g_c,
                ib_p,
                ib_f,
                ib_c,
                ib_l,
                ib_ch,
                is_lucky,
                enemy_ar,
                unmit_f,
                cr_hm,
                cr_sf,
            ) = slot
            w_min = (1.0 / 3.0) if is_lucky else 0.5
            w_max = (2.0 / 3.0) if is_lucky else 0.5

            if p_min == 0.0 and p_max == 0.0:
                avg_p = 0.0
                out_p = 0.0
                out_p_fb = 0.0
            else:
                inc_p = 1.0 + (ib_p + cond_inc_add) / 100.0
                if inc_p <= 0.0:
                    avg_p = 0.0
                    out_p = 0.0
                    out_p_fb = 0.0
                else:
                    g_phys = g_more * (1.35 if _sa_heavy_swing else 1.0) * archon_avg_more_pc
                    avg_p = int(p_min * inc_p * g_phys + 0.5) * w_min + int(p_max * inc_p * g_phys + 0.5) * w_max
                    # Evaluate non-linear enemy Armour mitigation separately for Non-Crit vs Crit hits!
                    phys_mit_nc = 1.0 - mech.enemy_armour_reduction(enemy_ar, max(1.0, avg_p))
                    phys_mit_cr = 1.0 - mech.enemy_armour_reduction(enemy_ar, max(1.0, avg_p * cr_hm))
                    eff_phys_mit = (1.0 - cr_sf) * phys_mit_nc + cr_sf * phys_mit_cr
                    out_p_fb = avg_p * mf_p
                    out_p = out_p_fb * eff_phys_mit

            if f_min == 0.0 and f_max == 0.0:
                out_f = 0.0
                out_f_unmit = 0.0
            else:
                inc_f = 1.0 + (ib_f + cond_inc_add + cond_ele_add) / 100.0
                if inc_f <= 0.0:
                    out_f = 0.0
                    out_f_unmit = 0.0
                else:
                    raw_f = int(f_min * inc_f * g_fl + 0.5) * w_min + int(f_max * inc_f * g_fl + 0.5) * w_max
                    out_f = raw_f * mf_f
                    out_f_unmit = raw_f * unmit_f

            if c_min == 0.0 and c_max == 0.0:
                out_c = 0.0
            else:
                inc_c = 1.0 + (ib_c + cond_inc_add + cond_ele_add) / 100.0
                if inc_c <= 0.0:
                    out_c = 0.0
                else:
                    out_c = (int(c_min * inc_c * g_c + 0.5) * w_min + int(c_max * inc_c * g_c + 0.5) * w_max) * mf_c

            if l_min == 0.0 and l_max == 0.0:
                out_l = 0.0
            else:
                inc_l = 1.0 + (ib_l + cond_inc_add + cond_ele_add) / 100.0
                if inc_l <= 0.0:
                    out_l = 0.0
                else:
                    out_l = (int(l_min * inc_l * g_fl + 0.5) * w_min + int(l_max * inc_l * g_fl + 0.5) * w_max) * mf_l

            if ch_min == 0.0 and ch_max == 0.0:
                out_ch = 0.0
            else:
                inc_ch = 1.0 + (ib_ch + cond_inc_add) / 100.0
                if inc_ch <= 0.0:
                    out_ch = 0.0
                else:
                    g_ch = g_more * archon_avg_more_pc
                    out_ch = (
                        int(ch_min * inc_ch * g_ch + 0.5) * w_min + int(ch_max * inc_ch * g_ch + 0.5) * w_max
                    ) * mf_ch

            slot[0] = cond_inc_add
            slot[1] = cond_ele_add
            slot[2] = (avg_p, out_p, out_p_fb, out_f, out_f_unmit, out_c, out_l, out_ch, p_crit)

        tm = taken_mult * extra_more_mult
        if armour_broken_frac >= 1.0 - 1e-9:
            o_p = out_p_fb * ((taken_mult + phys_taken_add) * extra_more_mult)
        elif armour_broken_frac > 0.0 and out_p_fb > 0.0:
            _ar_cur = slot[28] * (1.0 - armour_broken_frac)
            _cr_hm_s = slot[30]
            _cr_sf_s = slot[31]
            _pm_nc_p = 1.0 - mech.enemy_armour_reduction(_ar_cur, max(1.0, avg_p))
            _pm_cr_p = 1.0 - mech.enemy_armour_reduction(_ar_cur, max(1.0, avg_p * _cr_hm_s))
            _p_part = out_p_fb * ((1.0 - _cr_sf_s) * _pm_nc_p + _cr_sf_s * _pm_cr_p)
            o_p = _p_part * ((taken_mult + phys_taken_add) * extra_more_mult) if phys_taken_add != 0.0 else _p_part * tm
        else:
            o_p = out_p * ((taken_mult + phys_taken_add) * extra_more_mult) if phys_taken_add != 0.0 else out_p * tm
        o_f = out_f * ((taken_mult + fire_taken_add) * extra_more_mult) if fire_taken_add != 0.0 else out_f * tm
        o_f_unmit = (
            out_f_unmit * extra_more_mult
        )  # Pre-mitigation Fire for Flammability (`core.mechanics.flammability_gain`)!
        o_c = out_c * ((taken_mult + cold_taken_add) * extra_more_mult)
        o_l = out_l * ((taken_mult + light_taken_add) * extra_more_mult) if light_taken_add != 0.0 else out_l * tm
        o_ch = out_ch * tm
        # Return (total, cold, fire_mit, light, phys_post_mit, p_crit, chaos, fire_pre_mit)
        return o_p + o_f + o_c + o_l + o_ch, o_c, o_f, o_l, o_p, p_crit, o_ch, o_f_unmit

    def _compute_sa_hit(
        *,
        is_ambush: bool,
        is_shade: bool,
        unb_on: bool,
        ice_bite_on: bool,
        cond_inc_add: float,
        cond_ele_add: float,
        taken_mult: float,
        cold_taken_add: float,
        boss_ele_res: float = 0.50,
        whisp_empowered: bool = False,
        is_clear: bool = False,
    ) -> tuple[float, float, float, float, float, float]:
        """Compute one Shadow Assault hit via memoized ``core.mechanics.resolve_damage_pipeline`` stages."""
        tot, oc, of, ol, op, pc, _och, _of_pre = _compute_sa_hit_pos(
            is_ambush,
            is_shade,
            unb_on,
            ice_bite_on,
            cond_inc_add,
            cond_ele_add,
            taken_mult,
            cold_taken_add,
            boss_ele_res,
            whisp_empowered,
            is_clear,
        )
        return tot, oc, of, ol, op, pc

    # Elemental Expression hit calculator (FIX #3: Full 5-type weapon+global flat + 5-support link + server_tick_cooldown!)
    # PoE2 1.0 `Keywords.txt:1921` & PoB2 `Modules/CalcSetup.lua:2032-2039`: Tree-granted Ascendancy skills (`Tree:52448`)
    # are forced to `quality = 0` (cannot receive Gemcutter's Prisms -> zero unearned +20% base quality CDR!).
    eff_ee_quality = 0
    ee_cdr_total = agg["cdr_inc"] + float(eff_ee_quality) + ee_prof["cdr_inc"]
    ee_cd_s = _effective_skill_cd(0.25, ee_cdr_total - agg["cdr_inc"])
    ee_fire_ad, ee_cold_ad, ee_light_ad = v10.EE_AD.get(ee_lv, v10.EE_AD[20])
    attr_sum = max(1.0, float(tot_str + tot_dex + tot_int))
    w_ee_fire = float(tot_str) / attr_sum
    w_ee_cold = float(tot_int) / attr_sum
    w_ee_light = float(tot_dex) / attr_sum

    if has_rt_ks:
        ee_crit_exp = mech.CritExpectation(0.0, 1.0, 1.0, 0)
        ee_crit_exp_clear = mech.CritExpectation(0.0, 1.0, 1.0, 0)
    else:
        ee_raw_crit = min(1.0, crit_0 * ee_prof["crit_more"])
        ee_cdb = (cdb_uncond + ee_prof["cdb_inc"]) / 100.0
        ee_cdb_clear = (cdb_clear_uncond + ee_prof["cdb_inc"]) / 100.0
        ee_crit_exp = mech.effective_crit_expectation(
            ee_raw_crit, hit_chance, ee_cdb, inevitable=inev, accuracy_check=True
        )
        ee_crit_exp_clear = mech.effective_crit_expectation(
            ee_raw_crit, hit_chance, ee_cdb_clear, inevitable=inev, accuracy_check=True
        )

    # Precomputed memoized stages for Elemental Expression.
    # Priority-1 tags: `Elemental_Expression.txt:42-43` is `Attack, Trigger, Projectile, AoE, Lightning, Cold, Fire, Chaining`.
    # Per PoE2 1.0.0c (`Version_1.0.0c.txt:65`, `Whispers_of_the_Damned.txt:48-56`), `Whispers of the Damned` now
    # empowers ALL subsequent Attacks including triggered attacks (so triggered EE consumes/benefits from
    # `whisp_emp_charges` in the boss loop; `Grasp of Darkness` [`Blade_of_Night.txt:127-160`, Attack/Trigger] and
    # Heralds [`Herald_of_Ice.txt:68-69`, `Herald_of_Thunder.txt:12-13`, `Herald_of_Ash.txt:44-45`,
    # `Herald_of_Blood.txt:46-47`, all Attack-tagged] are pack-clear only where Whispers is not cast).
    _ee_rakiata = bool(ee_prof.get("rakiata", False))
    _ee_gain_from_all = {
        "cold": extra_cold_global,
        "lightning": extra_light_global,
        "fire": extra_fire_base,
        "chaos": extra_chaos_base,
    }
    _ee_fire_branch_more = float(ee_prof.get("fire_more", 1.0))
    _ee_no_ailments = bool(ee_prof.get("no_ailments", False))
    _ee_base_branches: list[tuple[float, float, float, tuple[tuple[float, float], ...]]] = []
    _ee_base_branches_emp: list[tuple[float, float, float, tuple[tuple[float, float], ...]]] = []
    if use_ee:
        for is_emp_br, dst_list in ((False, _ee_base_branches), (True, _ee_base_branches_emp)):
            if is_emp_br and whisp_emp_per_cast <= 0:
                continue
            for weight, ad_mult, target_el, tag_inc, branch_more in (
                (w_ee_fire, ee_fire_ad, "fire", agg["inc_area"], _ee_fire_branch_more),
                (w_ee_cold, ee_cold_ad, "cold", agg.get("inc_proj", 0.0), 1.0),
                (w_ee_light, ee_light_ad, "lightning", 0.0, 1.0),
            ):
                if weight <= 0.0:
                    continue
                ee_gfa = dict(_ee_gain_from_all)
                if ee_atalui_extra_phys > 0.0:
                    # Atalui's Bloodletting extra Phys converts 100% to target_el via EE skill conversion!
                    ee_gfa[target_el] = ee_gfa.get(target_el, 0.0) + ee_atalui_extra_phys
                if is_emp_br:
                    ee_gfa["chaos"] = ee_gfa.get("chaos", 0.0) + whisp_extra_ch
                    if emp_extra_cold:
                        ee_gfa["cold"] = ee_gfa.get("cold", 0.0) + emp_extra_cold
                    if emp_extra_light:
                        ee_gfa["lightning"] = ee_gfa.get("lightning", 0.0) + emp_extra_light
                    if emp_extra_fire:
                        ee_gfa["fire"] = ee_gfa.get("fire", 0.0) + emp_extra_fire
                p_ee = mech.resolve_damage_pipeline(
                    base_min_map,
                    base_max_map,
                    skill_conv={"physical": {target_el: 1.0}},
                    global_conv=_sa_global_conv,
                    gain_from_type=_gft_unfrozen,
                    gain_from_all=ee_gfa,
                    round_endpoints=False,
                )
                ranges = tuple(
                    (
                        p_ee.post_conversion_min[dt] + p_ee.gained_min[dt],
                        (p_ee.post_conversion_max[dt] + p_ee.gained_max[dt])
                        * (_more_max_light_mult if dt == "lightning" else 1.0),
                    )
                    for dt in mech.DAMAGE_TYPES
                )
                dst_list.append(
                    (
                        weight,
                        ad_mult * branch_more,
                        agg["inc_attack"]
                        + agg["inc_dagger"]
                        + inc_generic_all
                        + inc_triggered_rec
                        + inc_while_herald
                        + tag_inc,
                        ranges,
                    )
                )

    _ee_mit_cache: dict[
        tuple[bool, float, bool], tuple[float, float, float, float, float, float, float, float, float]
    ] = {}
    _ee_unscaled_cache: dict[
        tuple[bool, float, float, float, bool, bool, bool], tuple[float, float, float, float, float, float, float]
    ] = {}

    def _get_ee_mit(
        is_clear: bool, boss_ele_res: float, empowered: bool = False
    ) -> tuple[float, float, float, float, float, float, float, float, float]:
        # Priority-1 (`Rakiatas_Flow.txt:15`, `Skills/sup_dex.lua:4592`): Rakiata's Flow inverts enemy Elemental
        # Resistances STRICTLY on Empowered hits — never on unempowered Elemental Expression triggers!
        eff_rakiata = bool(_ee_rakiata and empowered)
        mk = (is_clear, boss_ele_res, eff_rakiata)
        cached = _ee_mit_cache.get(mk)
        if cached is not None:
            return cached
        ee_ce = ee_crit_exp_clear if is_clear else ee_crit_exp
        h_ch = clear_hit_chance if is_clear else hit_chance
        ee_cdb_tot = (cdb_clear_uncond if is_clear else cdb_uncond) + ee_prof["cdb_inc"]
        p_c = ee_ce.effective_crit_chance
        cm_e = ee_ce.damage_multiplier
        ee_cr_hm = 1.0 + ee_cdb_tot / 100.0
        nc_sh = max(0.0, 1.0 - p_c)
        cr_sh = max(0.0, cm_e - nc_sh)
        factors: list[float] = []
        for dt in mech.DAMAGE_TYPES:
            rm_nc = _res_mult(dt, is_crit=False, rakiata_on=eff_rakiata, boss_ele_res=boss_ele_res, is_clear=is_clear)
            rm_cr = _res_mult(dt, is_crit=True, rakiata_on=eff_rakiata, boss_ele_res=boss_ele_res, is_clear=is_clear)
            if p_c <= 0.0:
                eff_rm = rm_nc
            else:
                eff_rm = (nc_sh * rm_nc + cr_sh * rm_cr) / max(1e-9, cm_e)
            factors.append(cm_e * h_ch * eff_rm)
        res = (
            p_c,
            factors[0],
            factors[1],
            factors[2],
            factors[3],
            factors[4],
            cm_e * h_ch,
            ee_cr_hm,
            cr_sh / max(1e-9, cm_e),
        )
        _ee_mit_cache[mk] = res
        return res

    def _compute_ee_trigger_hit(
        *,
        unb_on: bool,
        cond_inc_add: float,
        cond_ele_add: float,
        taken_mult: float,
        cold_taken_add: float,
        boss_ele_res: float = 0.50,
        is_clear: bool = False,
        whisp_empowered: bool = False,
        light_taken_add: float = 0.0,
        fire_taken_add: float = 0.0,
        phys_taken_add: float = 0.0,
        armour_broken_frac: float = 0.0,
    ) -> tuple[float, float, float, float, float, float]:
        """Expected damage of ONE Elemental Expression trigger (weighted Str Fire / Int Cold / Dex Light)."""
        if not use_ee:
            return 0.0, 0.0, 0.0, 0.0, 0.0, 0.0
        eff_emp = bool(whisp_empowered and _ee_base_branches_emp)
        rak_emp = bool(whisp_empowered)
        uk = (unb_on, cond_inc_add, cond_ele_add, boss_ele_res, is_clear, eff_emp, rak_emp)
        entry = _ee_unscaled_cache.get(uk)
        if entry is None:
            ee_ele_more = ee_prof["more_ele"] * _conflux_ele_more * (sc.UNBOUND_AVATAR_MORE_ELE if unb_on else 1.0)
            ee_g_more = (
                (1.15 if (is_clear and ee_prof["more_atk_melee"] > 1.0) else ee_prof["more_atk_melee"])
                * (1.0 if is_clear else ee_prof["low_life_more"])
                * flesh_less_mults["less_damage"]
            )
            p_c, mf_p, mf_f, mf_c, mf_l, mf_ch, ee_unmit_f, ee_cr_hm, ee_cr_sf = _get_ee_mit(
                is_clear, boss_ele_res, empowered=rak_emp
            )
            ee_enemy_ar = clear_mon_armour if is_clear else mon82.armour
            s_p = s_p_fb = s_f = s_f_unmit = s_c = s_l = s_ch = 0.0
            p_br_list: list[tuple[float, float]] = []
            for weight, ad_mult, base_inc_c, ranges in _ee_base_branches_emp if eff_emp else _ee_base_branches:
                inc_c = base_inc_c + cond_inc_add
                g_m = ad_mult * ee_g_more
                g_m = max(g_m, 0.0)
                g_ele = g_m * ee_ele_more
                (p_min, p_max), (f_min, f_max), (c_min, c_max), (l_min, l_max), (ch_min, ch_max) = ranges

                if not has_aof_ks and (p_min != 0.0 or p_max != 0.0):
                    inc_p = 1.0 + (inc_c + _agg_inc_phys) / 100.0
                    if inc_p > 0.0:
                        sc_p = inc_p * g_m
                        ee_avg_p = (_floor(p_min * sc_p + 0.5) + _floor(p_max * sc_p + 0.5)) * 0.5
                        pm_nc = 1.0 - mech.enemy_armour_reduction(ee_enemy_ar, max(1.0, ee_avg_p))
                        pm_cr = 1.0 - mech.enemy_armour_reduction(ee_enemy_ar, max(1.0, ee_avg_p * ee_cr_hm))
                        wmf_p = weight * ee_avg_p * mf_p
                        p_br_list.append((ee_avg_p, wmf_p))
                        s_p_fb += wmf_p
                        s_p += wmf_p * ((1.0 - ee_cr_sf) * pm_nc + ee_cr_sf * pm_cr)
                if f_min != 0.0 or f_max != 0.0:
                    inc_f = 1.0 + (inc_c + _agg_inc_fire_all + cond_ele_add) / 100.0
                    if inc_f > 0.0:
                        sc_f = inc_f * g_ele
                        ee_raw_f = (_floor(f_min * sc_f + 0.5) + _floor(f_max * sc_f + 0.5)) * 0.5
                        s_f += weight * ee_raw_f * mf_f
                        s_f_unmit += weight * ee_raw_f * ee_unmit_f
                if not has_aof_ks and (c_min != 0.0 or c_max != 0.0):
                    inc_co = 1.0 + (inc_c + _agg_inc_cold_all + cond_ele_add) / 100.0
                    if inc_co > 0.0:
                        sc_co = inc_co * g_ele
                        s_c += weight * ((_floor(c_min * sc_co + 0.5) + _floor(c_max * sc_co + 0.5)) * 0.5) * mf_c
                if not has_aof_ks and (l_min != 0.0 or l_max != 0.0):
                    inc_l = 1.0 + (inc_c + _agg_inc_light_all + cond_ele_add) / 100.0
                    if inc_l > 0.0:
                        sc_l = inc_l * g_ele
                        s_l += weight * ((_floor(l_min * sc_l + 0.5) + _floor(l_max * sc_l + 0.5)) * 0.5) * mf_l
                if not has_aof_ks and (ch_min != 0.0 or ch_max != 0.0):
                    inc_ch = 1.0 + (inc_c + _agg_inc_chaos) / 100.0
                    if inc_ch > 0.0:
                        sc_ch = inc_ch * g_m
                        s_ch += weight * ((_floor(ch_min * sc_ch + 0.5) + _floor(ch_max * sc_ch + 0.5)) * 0.5) * mf_ch

            entry = (
                s_p,
                s_p_fb,
                s_f,
                s_f_unmit,
                s_c,
                s_l,
                s_ch,
                p_c,
                tuple(p_br_list),
                ee_enemy_ar,
                ee_cr_hm,
                ee_cr_sf,
            )
            _ee_unscaled_cache[uk] = entry

        s_p, s_p_fb, s_f, s_f_unmit, s_c, s_l, s_ch, p_c, p_br_t, ee_ar_c, ee_chm_c, ee_csf_c = entry
        if armour_broken_frac >= 1.0 - 1e-9:
            tot_p = s_p_fb * (taken_mult + phys_taken_add)
        elif armour_broken_frac > 0.0 and p_br_t:
            _ee_rem_ar = ee_ar_c * (1.0 - armour_broken_frac)
            _s_p_part = 0.0
            for _ap_b, _wmf_b in p_br_t:
                _pm_nc_b = 1.0 - mech.enemy_armour_reduction(_ee_rem_ar, max(1.0, _ap_b))
                _pm_cr_b = 1.0 - mech.enemy_armour_reduction(_ee_rem_ar, max(1.0, _ap_b * ee_chm_c))
                _s_p_part += _wmf_b * ((1.0 - ee_csf_c) * _pm_nc_b + ee_csf_c * _pm_cr_b)
            tot_p = _s_p_part * (taken_mult + phys_taken_add) if phys_taken_add != 0.0 else _s_p_part * taken_mult
        else:
            tot_p = s_p * (taken_mult + phys_taken_add) if phys_taken_add != 0.0 else s_p * taken_mult
        tot_f = s_f * (taken_mult + fire_taken_add) if fire_taken_add != 0.0 else s_f * taken_mult
        tot_c = s_c * (taken_mult + cold_taken_add)
        tot_l = s_l * (taken_mult + light_taken_add) if light_taken_add != 0.0 else s_l * taken_mult
        tot_ch = s_ch * taken_mult
        return tot_p + tot_f + tot_c + tot_l + tot_ch, tot_c, tot_f, tot_l, p_c, s_f_unmit

    # Killer Instinct honest Full/Low Life uptimes (CRITICAL-4: CI is always 1/1 Full Life; Coward's Legacy sets Low Life = 1.0 simultaneously; Hybrid uses static `ev_c_static` per PRINCIPLES.md:119)
    full_life_uptime, low_life_uptime = compute_killer_instinct_uptimes(
        es, overflow_es, ev_c_static, ch_res, use_meditate, is_ci=is_ci, always_low_life=player_low_life
    )
    if full_life_uptime_override is not None:
        full_life_uptime = max(0.0, min(1.0, float(full_life_uptime_override)))
        low_life_uptime = 1.0 if player_low_life else min(0.05, 0.05 * (1.0 - full_life_uptime))
    ki_inc = full_life_uptime * agg["inc_atk_full_life"] + low_life_uptime * agg["inc_atk_low_life"]

    # Chronological Boss Simulation (exact Eclipse+Whispers+Shroud cycle-aligned steady-state window:
    # fast 1+5 cycles when detailed=False, full 2+25 cycles when detailed=True for smooth Unbound/Freeze averaging!)
    t_whisp_cast = 0.80 / cast_spd
    whisp_cycle_dt = t_whisp_cast if whisp_emp_per_cast > 0 else 0.0
    cycle_len = max(5.0, ecl_dur + t_ecl_cast + recharge_s + whisp_cycle_dt)
    if empty_start:
        steady_start = 0.0
        sim_dur = 60.0
    elif not detailed:
        steady_start = 1.0 * cycle_len
        sim_dur = 6.0 * cycle_len
        _skip_uptimes = True
    else:
        steady_start = 2.0 * cycle_len
        sim_dur = 27.0 * cycle_len
    blind_on_hit = (
        float(blind_chance_override)
        if blind_chance_override is not None
        else min(1.0, agg.get("blind_chance_on_hit", 0.0) / 100.0)
    )
    if (
        skip_diagnostics
        and not _skip_uptimes
        and agg["ev_hit_recently"] == 0.0
        and blind_on_hit == 0.0
        and not shroud_blinds
    ):
        _skip_uptimes = True
    _w_crit8 = agg["inc_dmg_crit_8s"]
    _w_ech_ch = agg["inc_ele_chilled_rec"]
    _w_ech_sh = agg["inc_ele_shocked_rec"]
    _w_ech_ig = agg["inc_ele_ignited_rec"]
    _need_echoing = (_w_ech_ch != 0.0) or (_w_ech_sh != 0.0) or (_w_ech_ig != 0.0)
    _harness_inc_per = agg.get("dmg_per_ele_ailment", 20.0) if agg.get("harness_elements", 0.0) > 0.0 else 0.0
    _mreg_shock_extra = agg.get("mreg_shocked_recently", 0.0)
    ail = AilmentTracker(
        freeze_buildup_mult=max(0.1, 1.0 + (agg["freeze_buildup_inc"] + g.get("freeze_buildup_inc", 0.0)) / 100.0),
        freeze_dur_mult=max(0.1, 1.0 + agg["freeze_dur_inc"] / 100.0),
        chill_dur_mult=max(0.1, 1.0 + agg["chill_dur_inc"] / 100.0),
        chill_mag_mult=max(0.1, 1.0 + agg["chill_mag"] / 100.0),
        shock_chance_mult=max(0.1, 1.0 + agg["shock_chance_inc"] / 100.0),
        shock_val=0.20 * max(0.1, 1.0 + agg["shock_mag"] / 100.0),
        frozen_cold_taken_add=agg["frozen_cold_taken"] / 100.0,
        blind_chance_on_hit=blind_on_hit,
        blind_effect_mult=max(0.1, 1.0 + agg["blind_effect_inc"] / 100.0),
        use_unbound=use_unbound,
        has_ice_bite2=bool(sp.get("ice_bite2", False)),
        has_harness=agg.get("harness_elements", 0.0) > 0.0,
        harness_inc_per_ailment=_harness_inc_per if _harness_inc_per > 0.0 else 20.0,
        track_echoing=((not _skip_uptimes) and (not skip_diagnostics)) or _need_echoing or (_mreg_shock_extra != 0.0),
        track_crit_8s=((not _skip_uptimes) and (not skip_diagnostics)) or (_w_crit8 != 0.0),
        ice_bite_source_skill="shadow_assault",
    )
    if use_unbound and not empty_start:
        ail.unb_fury = 100.0

    # Physical mana leech units fix: `core.item_model` parses "Leech 8.5% of Physical Attack Damage as Mana" as
    # percentage points (8.5), while `core.mechanics.leech_hit_amount` expects a fraction (`0.085`).
    leech_frac = (g["phys_mana_leech"] + agg.get("mana_leech_pct", 0.0)) / 100.0
    leech_amount_mult = max(0.0, 1.0 + agg.get("inc_mana_leeched", 0.0) / 100.0)
    instant_leech_frac = max(0.0, min(1.0, agg.get("instant_leech_pct", 0.0) / 100.0))

    # Chakra of Thought (`mreg_not_low_mana`) conditional regen & Lavianga rate: dynamically switched on >35% Mana!
    _mreg_not_low_extra = agg["mreg_not_low_mana"]
    _regen_mult_high = max(0.1, 1.0 + tot_mreg_pct / 100.0)
    _regen_mult_low = max(0.1, 1.0 + tot_mreg_pct_base / 100.0)
    _flask_rate_high = sc.compute_laviangas_spirits_rate(
        lav_base_mps,
        flask_recovery_inc_pct=flask_rec_inc_tot,
        mana_regen_inc_pct=tot_mreg_pct,
        has_celestial_concoction=has_celestial,
        recovery_rate_mult=keystone_mana_rec_mult,
    )
    _flask_rate_low = sc.compute_laviangas_spirits_rate(
        lav_base_mps,
        flask_recovery_inc_pct=flask_rec_inc_tot,
        mana_regen_inc_pct=tot_mreg_pct_base,
        has_celestial_concoction=has_celestial,
        recovery_rate_mult=keystone_mana_rec_mult,
    )
    _mana_low_thresh_init = 0.35 * float(mana)

    mana_ledger = sc.LeechSustainLedger(
        pool_max=float(mana),
        pct_regen_per_s=mech.BASE_MANA_REGEN_PCT_PER_S,
        regen_rate_mult=_regen_mult_high,
        recovery_rate_mult=keystone_mana_rec_mult,
        leech_pct=leech_frac,
        leech_amount_mult=leech_amount_mult,
        instant_leech_frac=instant_leech_frac,
        monster_level=82,
        laviangas_base_mps=lav_base_mps,
        flask_recovery_inc_pct=flask_rec_inc_tot,
        mana_regen_inc_pct=tot_mreg_pct,
        has_celestial_concoction=has_celestial,
    )

    # P2 #9b: Define non-destructive `_ledger_spend` & Chakra-aware `_ledger_advance` BEFORE opener casts!
    _raw_ledger_advance = mana_ledger.advance_to
    _raw_ledger_spend = mana_ledger.spend

    def _ledger_advance(t_s: float) -> None:
        if _mreg_shock_extra != 0.0:
            p_sh_rec = ail.echoing_probs(t_s)[1]
            cur_mreg = (
                tot_mreg_pct_base
                + (_mreg_not_low_extra if mana_ledger.cur > _mana_low_thresh_init else 0.0)
                + p_sh_rec * _mreg_shock_extra
            )
            mana_ledger.regen_rate_mult = max(0.1, 1.0 + cur_mreg / 100.0)
            mana_ledger.flask_rate_s = sc.compute_laviangas_spirits_rate(
                lav_base_mps,
                flask_recovery_inc_pct=flask_rec_inc_tot,
                mana_regen_inc_pct=cur_mreg,
                has_celestial_concoction=has_celestial,
                recovery_rate_mult=keystone_mana_rec_mult,
            )
        elif _mreg_not_low_extra != 0.0:
            if mana_ledger.cur > _mana_low_thresh_init:
                mana_ledger.regen_rate_mult = _regen_mult_high
                mana_ledger.flask_rate_s = _flask_rate_high
            else:
                mana_ledger.regen_rate_mult = _regen_mult_low
                mana_ledger.flask_rate_s = _flask_rate_low
        _raw_ledger_advance(t_s)

    def _ledger_spend(t_s: float, cost: float) -> bool:
        _ledger_advance(t_s)
        c = max(0.0, float(cost))
        if mana_ledger.cur < c - 1e-9:
            mana_ledger.oom_events += 1
            mana_ledger.total_drain_deficit += max(0.0, c - mana_ledger.cur)
            mana_ledger.min_pool = min(mana_ledger.min_pool, mana_ledger.cur)
            return False
        return _raw_ledger_spend(t_s, c)

    def _eval_simple_attack_hit(
        ad_mult: float,
        *,
        phys_to_chaos: float = 0.0,
        always_crit: bool = False,
        shade_dmg_applies: bool = False,
        mountain_applies: bool = False,
        extra_inc: float = 0.0,
        extra_chaos_add: float = 0.0,
        more_all_mult: float = 1.0,
        more_ele_mult: float = 1.0,
        crit_chance_more: float = 1.0,
        crit_multi_add: float = 0.0,
        is_clear: bool = False,
    ) -> float:
        _gfa = {
            **({"physical": extra_phys_base} if extra_phys_base > 0.0 else {}),
            "cold": extra_cold_global,
            "lightning": extra_light_global,
            "fire": extra_fire_base,
            "chaos": (extra_chaos_clear_base if is_clear else extra_chaos_base) + extra_chaos_add,
        }
        _sconv = {"physical": {"chaos": phys_to_chaos}} if phys_to_chaos > 0.0 else None
        _pipe = mech.resolve_damage_pipeline(
            base_min_map,
            base_max_map,
            skill_conv=_sconv,
            global_conv=_sa_global_conv,
            gain_from_type=_gft_unfrozen,
            gain_from_all=_gfa,
            round_endpoints=False,
        )
        _inc_common = inc_atk_base + (_agg_shade_dmg_inc if shade_dmg_applies else 0.0) + extra_inc
        _inc_by_dt = {
            "physical": 1.0 + (_inc_common + _agg_inc_phys) / 100.0,
            "fire": 1.0 + (_inc_common + _agg_inc_fire_all) / 100.0,
            "cold": 1.0 + (_inc_common + _agg_inc_cold_all) / 100.0,
            "lightning": 1.0 + (_inc_common + _agg_inc_light_all) / 100.0,
            "chaos": 1.0 + (_inc_common + _agg_inc_chaos) / 100.0,
        }
        if always_crit and not has_rt_ks:
            _cm_m = 1.0 + (cdb_uncond + crit_multi_add) / 100.0
        elif (crit_chance_more != 1.0 or crit_multi_add != 0.0) and not has_rt_ks:
            _ce_loc = mech.effective_crit_expectation(
                min(1.0, crit_0 * crit_chance_more),
                hit_chance,
                (cdb_uncond + crit_multi_add) / 100.0,
                inevitable=inev,
                accuracy_check=True,
            )
            _cm_m = _ce_loc.damage_multiplier
        else:
            _cm_m = crit_exp_norm.damage_multiplier
        _g_m = (
            ad_mult
            * more_all_mult
            * flesh_less_mults["less_damage"]
            * (_mountain_player_more if mountain_applies else 1.0)
        )
        _tot = 0.0
        for _dt in mech.DAMAGE_TYPES:
            _avg = 0.5 * (
                _pipe.post_conversion_min[_dt]
                + _pipe.gained_min[_dt]
                + _pipe.post_conversion_max[_dt]
                + _pipe.gained_max[_dt]
            )
            if _avg <= 0.0:
                continue
            _dt_more = archon_avg_more_pc if _dt in ("physical", "chaos") else (_conflux_ele_more * more_ele_mult)
            _raw = _avg * max(0.0, _inc_by_dt[_dt]) * _g_m * _dt_more
            if _dt == "physical":
                _mit = 1.0 - mech.enemy_armour_reduction(mon82.armour, max(1.0, _raw))
            else:
                _mit = _res_mult(_dt, is_crit=always_crit or (crit_0 > 0.5), rakiata_on=False, boss_ele_res=0.50)
            _tot += _raw * _cm_m * hit_chance * _mit
        return _tot

    # Volatile Shades (`Volatile_Shades.txt:13`): "Supports Skills which create Shades, causing them to Trigger an
    # explosion on death" -> ONLY Shades created by the SUPPORTED skill explode, so the creator is tracked per Shade:
    # Shroud Shades are volatile iff Volatile Shades is linked to Shroud (`use_volatile_shades`), Shadow Assault
    # Final-Strike Shades iff it is linked to Shadow Assault (`sp["volatile_shades"]`). 1.6m AoE. The explosion copies
    # the CREATOR skill gem's level (`Volatile_Shades.txt:18-20`), so Shroud Shades explode at `shroud_lv` and Shadow
    # Assault Shades at `sa_lv` (e.g. Lv30 -> 516%, Lv31 -> 556%); each Shade stores its own explosion hit.
    shroud_shades_volatile = bool(use_volatile_shades)
    sa_shades_volatile = bool(sp.get("volatile_shades", False))
    shroud_volatile_pct = float(VOLATILE_SHADES_AD_PCT[max(1, min(40, int(shroud_lv)))])
    sa_volatile_pct = float(VOLATILE_SHADES_AD_PCT[max(1, min(40, int(sa_lv)))])
    shroud_volatile_hit = (
        _eval_simple_attack_hit(shroud_volatile_pct / 100.0, shade_dmg_applies=True) if shroud_shades_volatile else 0.0
    )
    sa_volatile_hit = (
        _eval_simple_attack_hit(sa_volatile_pct / 100.0, shade_dmg_applies=True) if sa_shades_volatile else 0.0
    )
    # The SAME creator-tracked explosion hits apply in the boss loop: each Shade carries its own hit, an expiring or
    # evicted volatile Shade explodes next to the boss (1.6m AoE in melee range), and Chayula's Void Illusion Shades
    # (created by neither Shroud nor Shadow Assault) carry 0.0. `TriggeredVolatileShadesExplosionPlayer`
    # (`sup_int.lua:12040-12130`): Attack/Area/Physical Hit, "Modifiers to Shade damage apply to explosion damage";
    # it is NOT Shadow Assault, so Shadow Assault's other damage supports never apply. Boss armour/res/curses/crit
    # and the static boss-conditional increases every boss hit gets (`inc_hit_boss` vs Rare/Unique, Ki full/low-life
    # uptime) are evaluated here; the boss loop scales each explosion by the live enemy-damage-taken
    # (Shock/Her Declaration), Attrition and Blind-accuracy state of the latest Shadow Assault step.
    _vol_boss_inc = agg["inc_hit_boss"] + ki_inc
    shroud_volatile_boss_hit = (
        _eval_simple_attack_hit(shroud_volatile_pct / 100.0, shade_dmg_applies=True, extra_inc=_vol_boss_inc)
        if shroud_shades_volatile
        else 0.0
    )
    sa_volatile_boss_hit = (
        _eval_simple_attack_hit(sa_volatile_pct / 100.0, shade_dmg_applies=True, extra_inc=_vol_boss_inc)
        if sa_shades_volatile
        else 0.0
    )

    # ------------------------------------------------------------------
    # P0/P1 Deep Skill Precomputation (shared 1-to-1 by Boss & Clear loops, Python & C++!)
    # ------------------------------------------------------------------
    # 1. Herald of Chayula (`Skills/other.lua:27431-27780`) + Dreamer's Wrath (`HeraldOfChayulaActivePlayer`):
    #    Verified live PoB2 v0.26.0 (`CalcActiveSkill.lua:843-862`, `CalcOffence.lua:2706-2707`):
    #    statSets[2] (`Explosion`) sets `critChance = 14` on all levels [1..40]!
    #    Priority-1 GGPK verified legal 5-link (`Herald_of_Chayula.txt`, `Skills/other.lua:27437`,
    #    `Skills/sup_int.lua:1748,10072`): SupportDecayPlayer requires SkillType.AppliesDecay which
    #    HeraldOfChayulaPlayer does NOT possess; Chaos Mastery (+1 Chaos skill gem level) IS legal alongside
    #    Concentrated Area (1.30x Area), Chaos Attunement (+20% Gain as Extra Chaos), Supercritical (+75% CDB,
    #    0.80x crit), and Execute II/III.
    hoc_decay_per_hit = 0.0
    hoc_dmg_per_decay = 0.0
    hoc_dmg_per_decay_boss = 0.0
    _hoc_rm_boss = 1.0
    hoc_necrolyte_spread = float(agg.get("necrolyte_decay_spread", 0.0))
    _hoc_inc_decay_pct = float(agg.get("inc_decay", 0.0))
    _hoc_chaos_mastery_lv = 1 if (use_hoc_decay_support and ho_chayula_active) else 0
    if ho_chayula_active:
        _hoc_lv_raw = gm.max_legal_gem_lv("Herald of Chayula", lv, tot_str, tot_dex, tot_int, cap_override=20)
        _hoc_lv_eff = max(1, min(35, _hoc_lv_raw + all_gem_lv + _hoc_chaos_mastery_lv))
        hoc_decay_per_hit = HERALD_OF_CHAYULA_DECAY_TABLE[_hoc_lv_eff] * max(0.1, 1.0 + _hoc_inc_decay_pct / 100.0)
        _hoc_has_supercrit = not has_rt_ks
        _hoc_crit_more = 0.80 if _hoc_has_supercrit else 1.0
        _hoc_cdb_add = 75.0 if _hoc_has_supercrit else 0.0
        _hoc_crit_0 = min(
            1.0,
            ((HERALD_OF_CHAYULA_EXPLOSION_BASE_CRIT + agg.get("herald_crit_chance", 0.0)) / 100.0)
            * max(0.0, 1.0 + inc_crit_uncond / 100.0)
            * _hoc_crit_more,
        )
        _hoc_ce_cl = (
            mech.CritExpectation(0.0, 1.0, 1.0, 0)
            if has_rt_ks
            else mech.effective_crit_expectation(
                _hoc_crit_0, 1.0, (cdb_clear_uncond + _hoc_cdb_add) / 100.0, inevitable=inev, accuracy_check=False
            )
        )
        _hoc_ce_boss = (
            mech.CritExpectation(0.0, 1.0, 1.0, 0)
            if has_rt_ks
            else mech.effective_crit_expectation(
                _hoc_crit_0, 1.0, (cdb_uncond + _hoc_cdb_add) / 100.0, inevitable=inev, accuracy_check=False
            )
        )
        _hoc_inc = max(
            0.0,
            1.0
            + (
                agg["inc_attack"]
                + agg["inc_area"]
                + agg["herald_inc_dmg"]
                + g.get("herald_inc_dmg", 0.0)
                + inc_generic_all
                + inc_triggered_rec
                + inc_while_herald
                + _agg_inc_chaos
            )
            / 100.0,
        )
        _hoc_inc_boss = max(0.0, _hoc_inc + (agg["inc_hit_boss"] + ki_inc) / 100.0)
        # Concentrated Area: 1.30x Area; Chaos Attunement: +20% Gain as Extra Chaos;
        # Execute III when player_low_life (1.30 * harmonic) else Execute II (harmonic boss avg).
        _hoc_extra_ch_mult_cl = 1.0 + extra_chaos_clear_base + 0.20
        _hoc_extra_ch_mult_boss = 1.0 + extra_chaos_base + 0.20
        _hoc_sup_more_cl = 1.30 * _hoc_extra_ch_mult_cl
        _hoc_exec_boss = (1.30 * (1.0 / (0.65 + 0.35 / 1.30))) if player_low_life else (1.0 / (0.65 + 0.35 / 1.50))
        _hoc_sup_more_boss = 1.30 * _hoc_extra_ch_mult_boss * _hoc_exec_boss
        _hoc_rm_cl = _res_mult("chaos", is_crit=False, rakiata_on=False, boss_ele_res=0.0, is_clear=True)
        _hoc_rm_boss = _res_mult("chaos", is_crit=False, rakiata_on=False, boss_ele_res=0.0, is_clear=False)
        hoc_dmg_per_decay = (
            _hoc_inc
            * _hoc_sup_more_cl
            * archon_avg_more_pc
            * flesh_less_mults["less_damage"]
            * _hoc_ce_cl.damage_multiplier
            * _hoc_rm_cl
        )
        hoc_dmg_per_decay_boss = (
            _hoc_inc_boss
            * _hoc_sup_more_boss
            * archon_avg_more_pc
            * flesh_less_mults["less_damage"]
            * _hoc_ce_boss.damage_multiplier
            * _hoc_rm_boss
        )

    # 2. Helper for pre-mitigation weapon Phys+Cold (for Impale magnitude, incl. Legacy of Winter's Bite!)
    _legacy_winters_bite_on = g.get("legacy_winters_bite", 0.0) > 0.0
    _impale_mag_inc = float(agg.get("impale_mag_inc", 0.0))
    _belmunds_on = g.get("belmunds_bane", 0.0) > 0.0
    _impale_phys_mit_boss = max(
        0.1,
        1.0
        - mech.enemy_armour_reduction(
            mon82.armour, max(1.0, 0.5 * (base_min_map["physical"] + base_max_map["physical"]) * 3.0)
        ),
    )
    _impale_chaos_mit_boss = _res_mult("chaos", is_crit=False, rakiata_on=False, boss_ele_res=0.0, is_clear=False)

    def _premit_impale_base(ad_mult: float, extra_inc: float = 0.0, more_mult: float = 1.0) -> float:
        _p_avg = 0.5 * (base_min_map["physical"] + base_max_map["physical"])
        _c_avg = 0.5 * (base_min_map["cold"] + base_max_map["cold"]) if _legacy_winters_bite_on else 0.0
        _ip = max(0.0, 1.0 + (inc_atk_base + _agg_inc_phys + extra_inc) / 100.0)
        _ic = max(0.0, 1.0 + (inc_atk_base + _agg_inc_cold_all + extra_inc) / 100.0) if _legacy_winters_bite_on else 0.0
        return (
            (_p_avg * _ip + _c_avg * _ic)
            * ad_mult
            * more_mult
            * flesh_less_mults["less_damage"]
            * crit_exp_norm.damage_multiplier
        )

    # 3. Whirling Blades (`WhirlingBladesPlayer`, `act_int.lua:32085-32210`):
    #    additionalAttackTime=0.60, 200% more Impale Mag (3.0x), N_proj = floor((20+floor(0.25*Q)+amb_dark)*1.35 DW).
    #    All attack-speed, hit-damage, and Impale multipliers are derived STRICTLY from socketed `Whirling Blades` supports
    #    (`Rapid Attacks II` = +20% AS per `Rapid_Attacks_II.txt:54` & `sup_dex.lua:4653`; zero phantom multipliers!).
    _wb_socketed_sups = next((list(s_l) for s_n, s_l in skill_bar_cfg["skill_entries"] if s_n == "Whirling Blades"), [])
    _wb_sups_set = set(_wb_socketed_sups)
    _wb_lv = max(1, min(35, util_base_lv + all_gem_lv))
    _wb_q = 20 + fists_qual_bonus
    _wb_ad = WHIRLING_BLADES_AD_TABLE[_wb_lv]
    _wb_ra_as = 20.0 if "Rapid Attacks II" in _wb_sups_set else (15.0 if "Rapid Attacks I" in _wb_sups_set else 0.0)
    _wb_as_mult = max(0.2, 1.0 + (inc_as_base + _wb_ra_as) / 100.0)
    _wb_boss_dt = (1.0 / max(0.5, mh["aps"]) + 0.60) / _wb_as_mult
    _wb_base_mana = WHIRLING_BLADES_MANA_TABLE[_wb_lv]
    _wb_has_eff2 = "Efficiency II" in _wb_sups_set
    # Exact GGPK mana multipliers: Close Combat II (`sup_dex.lua:1345`: 1.20), Elemental Armament II (`sup_str.lua:3173`: 1.20);
    # Ice Bite II (`sup_int.lua:5724`) and Rapid Attacks II (`sup_dex.lua:4643`) have NO manaMultiplier (1.0x).
    _wb_cost_mult_prod = (1.20 if "Close Combat II" in _wb_sups_set else 1.0) * (
        1.20 if "Elemental Armament II" in _wb_sups_set else 1.0
    )
    _wb_cost = max(
        1.0,
        _pob2_staged_mana_cost(
            _wb_base_mana,
            _wb_cost_mult_prod,
            inc_pct=cost_inc_pct,
            more_type_mult=eb_mana_more,
            more_cost_mult=0.60 if _wb_has_eff2 else 1.0,
            cost_eff_pct=attack_eff_pct,
            life_conv_frac=life_conv_frac,
        ),
    )
    _wb_n_proj_norm = math.floor((20 + int(0.25 * _wb_q)) * 1.35)
    _wb_n_proj_amb = math.floor((20 + int(0.25 * _wb_q) + round(eff_dark)) * 1.35)
    _wb_boss_hits_norm = min(_wb_n_proj_norm, max(4, round(0.20 * _wb_n_proj_norm)))
    _wb_boss_hits_amb = min(_wb_n_proj_amb, max(4, round(0.20 * _wb_n_proj_amb)))
    _wb_needed = bool(eff_use_wb_battery or eff_clear_mode == "whirling_blades")
    # Support-derived multipliers ONLY (Close Combat II +25% boss / +15% clear close-range; Ele Arm II +25% Ele share;
    # zero multiplier when socketed only with Rapid Attacks II!).
    _wb_tot_base_dmg = sum(0.5 * (base_min_map[dt] + base_max_map[dt]) for dt in mech.DAMAGE_TYPES)
    _wb_ele_base_share = sum(0.5 * (base_min_map[dt] + base_max_map[dt]) for dt in ("fire", "cold", "lightning")) / max(
        1e-9, _wb_tot_base_dmg
    )
    _wb_cc_boss = 1.25 if "Close Combat II" in _wb_sups_set else 1.0
    _wb_cc_clear = 1.15 if "Close Combat II" in _wb_sups_set else 1.0
    _wb_ea_mult = (1.0 + 0.25 * _wb_ele_base_share) if "Elemental Armament II" in _wb_sups_set else 1.0
    _wb_sup_more_boss = _wb_cc_boss * _wb_ea_mult
    _wb_sup_more_clear = _wb_cc_clear * _wb_ea_mult
    _wb_impale_more = _wb_cc_boss * (
        1.25 if ("Elemental Armament II" in _wb_sups_set and _legacy_winters_bite_on) else 1.0
    )
    _wb_hit_boss_1 = (
        _eval_simple_attack_hit(_wb_ad * _wb_sup_more_boss, extra_inc=_vol_boss_inc + agg.get("inc_proj", 0.0))
        if _wb_needed
        else 0.0
    )
    _wb_hit_clear_1 = (
        _eval_simple_attack_hit(_wb_ad * _wb_sup_more_clear, extra_inc=agg.get("inc_proj", 0.0), is_clear=True)
        if eff_clear_mode == "whirling_blades"
        else 0.0
    )
    _wb_impale_stored_1 = (
        0.30 * (1.0 + _impale_mag_inc / 100.0) * 3.0 * _premit_impale_base(_wb_ad * _wb_impale_more, _vol_boss_inc)
    )
    _wb_impales_per_hit = 5 if _belmunds_on else 1

    # 4. Blade Vortex (`BladeVortexPlayer`, `act_int.lua:24415-24722`):
    #    200% base AS x 1.30 DW = 260% extraction rate; max 50 blades; 1.50 rev/s; 8+2Q hits/blade Boss (div 0.35 Clear);
    #    Excision extracts 2 Impales -> +100% more blade dmg (2.0x); Spectral Impale -> +50% Gain as Extra Chaos!
    #    All support scaling derived strictly from socketed Blade Vortex supports (`Rapid Attacks II` = +20% AS!).
    _bv_socketed_sups = next((list(s_l) for s_n, s_l in skill_bar_cfg["skill_entries"] if s_n == "Blade Vortex"), [])
    _bv_sups_set = set(_bv_socketed_sups)
    _bv_lv = max(1, min(35, util_base_lv + all_gem_lv))
    _bv_q = 20 + fists_qual_bonus
    _bv_ad = BLADE_VORTEX_AD_TABLE[_bv_lv]
    _bv_max_hits_boss = BLADE_VORTEX_MAX_HITS_TABLE[_bv_lv] + float(int(0.10 * _bv_q))
    _bv_ra_as = 20.0 if "Rapid Attacks II" in _bv_sups_set else (15.0 if "Rapid Attacks I" in _bv_sups_set else 0.0)
    # Per GGPK `act_int.lua:24490,24498` (`active_skill_attack_speed_+%_final_while_dual_wielding = 30`,
    # `attack_speed_modifiers_apply_to_over_time_cost`), Attack Speed modifiers (DW 1.30x more + inc AS + Rapid Attacks)
    # scale both Blade Vortex's extraction speed AND its channeled Mana/sec drain.
    _bv_as_mult = 1.30 * max(0.2, 1.0 + (inc_as_base + _bv_ra_as) / 100.0)
    _bv_extract_as = max(0.5, mh["aps"] * 2.0 * _bv_as_mult)
    _bv_extract_dt = 1.0 / _bv_extract_as
    # Exact GGPK mana multipliers: Chaos Attunement (`sup_int.lua:1707`: 1.20), Excision (`sup_dex.lua:6822`: 1.10);
    # Concentrated Area (`sup_int.lua:2039`) and Rapid Attacks II (`sup_dex.lua:4643`) have NO manaMultiplier (1.0x).
    _bv_mana_per_s = max(
        1.0,
        _pob2_staged_mana_cost(
            BLADE_VORTEX_MANA_S_TABLE[_bv_lv],
            (1.20 if "Chaos Attunement" in _bv_sups_set else 1.0) * (1.10 if "Excision" in _bv_sups_set else 1.0),
            inc_pct=cost_inc_pct,
            more_type_mult=eb_mana_more,
            more_cost_mult=0.60 if "Efficiency II" in _bv_sups_set else 1.0,
            cost_eff_pct=attack_eff_pct,
            life_conv_frac=life_conv_frac,
        )
        * _bv_as_mult,
    )
    _bv_extract_mana = _bv_mana_per_s * _bv_extract_dt
    _bv_sup_more = (1.30 if "Concentrated Area" in _bv_sups_set else 1.0) * (
        1.0 + (0.20 * _impale_chaos_mit_boss if "Chaos Attunement" in _bv_sups_set else 0.0)
    )
    _bv_excision_mult = 2.0 if "Excision" in _bv_sups_set else 1.0
    _bv_extract_hit = (
        _eval_simple_attack_hit(_bv_ad * _bv_sup_more, extra_inc=_vol_boss_inc + agg["inc_area"])
        if eff_use_blade_vortex
        else 0.0
    )
    _bv_blade_hit_boss = _bv_extract_hit * _bv_excision_mult
    _bv_blade_hit_spectral = _bv_blade_hit_boss * (1.0 + 0.50 * _impale_chaos_mit_boss)
    _bv_blade_hit_clear = (
        _eval_simple_attack_hit(_bv_ad * _bv_sup_more, extra_inc=agg["inc_area"], is_clear=True) * _bv_excision_mult
        if eff_use_blade_vortex
        else 0.0
    )

    # 5. Blade of Night Boss Enabler (applies Engulfed in Darkness 6.0s / 3 consumes + Blind for Perma-Eclipse & Decay!)
    _bon_boss_lv = max(1, min(35, util_base_lv + g["melee_lv"] + all_gem_lv))
    _bon_boss_ad = float(v10.BON_NORM_AD.get(_bon_boss_lv, 1.72)) if hasattr(v10, "BON_NORM_AD") else 1.72
    _bon_boss_dt = 1.0 / max(0.5, mh["aps"] * max(0.2, 1.0 + inc_as_base / 100.0))
    _bon_boss_cost = (
        bon_cost
        if bon_cost > 0.0
        else max(
            1.0,
            _pob2_staged_mana_cost(
                float(v10.BON_MANA.get(_bon_boss_lv, 58.0)),
                1.0,
                inc_pct=cost_inc_pct,
                more_type_mult=eb_mana_more,
                more_cost_mult=0.60,
                cost_eff_pct=attack_eff_pct,
                life_conv_frac=life_conv_frac,
            ),
        )
    )
    _bon_boss_hit = (
        _eval_simple_attack_hit(_bon_boss_ad, extra_inc=_vol_boss_inc)
        if (eff_use_wb_battery or eff_boss_mode == "chayula_decay_bv_wb")
        else 0.0
    )

    # 6. Ethereal Knives (`EtherealKnivesPlayer`) & Shadow Extraction (`ShadowExtractionPlayer`) optional rotation skills
    _ek_lv = max(1, min(35, util_base_lv + all_gem_lv))
    _ek_dt = 1.0 / max(0.5, mh["aps"] * 0.75 * max(0.2, 1.0 + inc_as_base / 100.0))
    _ek_cost = max(
        1.0,
        _pob2_staged_mana_cost(
            ETHEREAL_KNIVES_MANA_TABLE[_ek_lv],
            1.20,
            inc_pct=cost_inc_pct,
            more_type_mult=eb_mana_more,
            more_cost_mult=0.60,
            cost_eff_pct=attack_eff_pct,
            life_conv_frac=life_conv_frac,
        ),
    )
    _ek_n_proj = math.floor((ETHEREAL_KNIVES_PROJ_TABLE[_ek_lv] + int(0.15 * (20 + fists_qual_bonus))) * 1.35)
    _ek_boss_hits = min(_ek_n_proj, max(6, round(0.70 * _ek_n_proj)))  # Tight 20° Stealth cone shotgun
    _ek_spectral_stored_1 = (
        0.30
        * (1.0 + _impale_mag_inc / 100.0)
        * _premit_impale_base(ETHEREAL_KNIVES_STEALTH_AD_TABLE[_ek_lv], _vol_boss_inc)
    )

    _se_lv = max(1, min(35, util_base_lv + g["melee_lv"] + all_gem_lv))
    _se_dt = 1.0 / max(0.5, mh["aps"] * 0.55 * max(0.2, 1.0 + inc_as_base / 100.0))
    _se_cost = max(
        1.0,
        _pob2_staged_mana_cost(
            SHADOW_EXTRACTION_MANA_TABLE[_se_lv],
            1.0,
            inc_pct=cost_inc_pct,
            more_type_mult=eb_mana_more,
            more_cost_mult=1.0,
            cost_eff_pct=attack_eff_pct,
            life_conv_frac=life_conv_frac,
        ),
    )
    _se_spin_hit = (
        3.0 * _eval_simple_attack_hit(SHADOW_EXTRACTION_AD_TABLE[_se_lv], extra_inc=_vol_boss_inc)
        if use_shadow_extraction
        else 0.0
    )
    _se_backstab_hit = (
        1.30
        * _eval_simple_attack_hit(
            SHADOW_EXTRACTION_BACKSTAB_AD_TABLE[_se_lv], shade_dmg_applies=True, extra_inc=_vol_boss_inc
        )
        if use_shadow_extraction
        else 0.0
    )
    _se_grasp_hit = (
        _eval_simple_attack_hit(1.02 if _bon_boss_lv <= 20 else 2.15, extra_inc=_vol_boss_inc)
        if use_shadow_extraction
        else 0.0
    )

    _sa_impales_per_hit = 5 if _belmunds_on else (1 if _has_impale_source else 0)
    _sa_impale_stored_1 = (
        0.30 * (1.0 + _impale_mag_inc / 100.0) * _premit_impale_base(sa_strike_ad, _vol_boss_inc)
        if _sa_impales_per_hit > 0
        else 0.0
    )
    _fidelio_on = bool(g.get("fidelio", False))
    _gloomform_blind_on = g.get("gloomform_presence_blind", 0.0) > 0.0
    _gloomform_illusion_on = g.get("gloomform_shadow_illusion", 0.0) > 0.0
    _eventide_on = g.get("eventide_petals", 0.0) > 0.0
    # Eventide Petals (`MidnightStarPlayer`, `other.lua:11179-11350`): 5 Ice Crystals per 10 Arctic Petals, Lv20 47-70 Cold (11% base crit).
    _mz_hit_clear = 0.0
    _mz_boss_dps = 0.0
    if _eventide_on and not has_rt_ks:
        _mz_crit = min(1.0, 0.11 * max(0.0, 1.0 + inc_crit_uncond / 100.0))
        _mz_ce = mech.effective_crit_expectation(
            _mz_crit, 1.0, cdb_clear_uncond / 100.0, inevitable=inev, accuracy_check=False
        )
        _mz_inc = max(0.0, 1.0 + (inc_generic_all + agg["inc_area"] + _agg_inc_cold_all) / 100.0)
        _mz_rm_cl = _res_mult("cold", is_crit=True, rakiata_on=False, boss_ele_res=0.25, is_clear=True)
        _mz_rm_boss = _res_mult("cold", is_crit=True, rakiata_on=False, boss_ele_res=0.50, is_clear=False)
        _mz_crystal_1 = 58.5 * _mz_inc * _conflux_ele_more * flesh_less_mults["less_damage"] * _mz_ce.damage_multiplier
        _mz_hit_clear = 5.0 * _mz_crystal_1 * _mz_rm_cl
        _mz_boss_dps = 5.0 * _mz_crystal_1 * _mz_rm_boss * 0.5  # ~1 crystal burst per 2s on boss crits
    _coming_calamity_on = g.get("coming_calamity", 0.0) > 0.0
    _wrath_cycle_s = 2.5 if eff_boss_mode == "chayula_decay_bv_wb" else 3.0

    # Unified Event-Driven Darkness & Glory Ledger (Part B #2) + Per-Shade 90% AS Readiness (Part B #1):
    # - `dark_cur` is shared across Grim Bargain (3/s ONLY if crit within past 4.0s; 80% less during Eclipse),
    #   discrete Conceal (+10 Darkness on Shroud cast outside Eclipse), Shroud Ambush (empties `dark_cur` and
    #   scales Ambush damage by ACTUAL expended Darkness!), Dark Torture (consumes 30 Darkness from same pool),
    #   and Eclipse drain (`ecl_grace_20q` grace + accelerating `ecl_drain_base_20q` until `dark_cur <= 0`).
    # - `glory_cur` accumulates 100% of Darkness gained outside Eclipse (× `glory_gen_mult` for Rune of Renown)
    #   plus Glorious Anticipation (`0.5/s`); Eclipse triggers ONLY when `glory_cur >= 100` (with 1-in-4 40% retention).
    # - `active_shades` stores `[rem_dur_s, ready_at_t, vol_hit_boss]` so every Shade obeys Shade Dash's real 90%
    #   attack time and explodes (Volatile Shades) with its OWN creator's level-scaled hit on expiry/eviction!
    t_now = 0.0
    whisp_emp_charges = 0.0
    next_whisp_ready = 0.0
    unb_cd_ready_t = 0.0
    in_ecl = False
    ecl_active_t = 0.0
    ecl_cycle_count = 0
    dark_cur = float(max_dark) if not empty_start else 0.0
    glory_cur = 100.0 if not empty_start else 0.0
    paid_casts: dict[str, int] = defaultdict(int)
    failed_casts: dict[str, int] = defaultdict(int)
    mana_spend_by_skill: dict[str, float] = defaultdict(float)
    # Sliding 4.0s window of recent swing non-crit probabilities `(t_swing, p_no_crit_swing)` for Grim Bargain
    # (`Grim_Bargain.txt:15-19`: 3 Darkness/s if you've dealt a Critical Hit Recently).
    recent_no_crit: list[tuple[float, float]] = [(0.0, 0.0)] if not empty_start else []
    # Her Declaration (`Her_Declaration.txt:14`): Enemies entering your Presence are Intimidated for 4s (t=0 approach + Stealth exit)
    her_decl_until = 4.0 if her_decl_active else -1.0
    active_shades: list[list[float]] = []  # [rem_dur_s, ready_at_t, vol_hit_boss]
    _void_ill_next_t = 0.0
    _void_ill_cd = _effective_skill_cd(4.0)
    despair_expires_t = -1.0
    # Hollow Resonance (`Hollow_Resonance.txt:9`, PoB2 `Data/Skills/other.lua:9210`): 0.50s CD, 3 stored uses, on crit.
    _hr_active = bool(martial_hollow_resonance and not has_rt_ks)
    _hr_cd_s = _effective_skill_cd(0.50) if _hr_active else 0.50
    _hr_max_uses = 3.0
    _hr_charges = _hr_max_uses if not empty_start else 0.0
    _hr_last_t = 0.0
    ss_hr_triggers = 0.0
    dark_eff_factor = eff_dark / max(1.0, float(max_dark))
    dark_tort_dmg_scale = 0.70 if has_dark_torture else 1.0

    def _p_recent_crit(now_t: float) -> float:
        cutoff = now_t - 4.0 - 1e-9
        while recent_no_crit and recent_no_crit[0][0] < cutoff:
            recent_no_crit.pop(0)
        p_none = 1.0
        for _, p_nc in recent_no_crit:
            p_none *= p_nc
            if p_none <= 1e-12:
                return 1.0
        return max(0.0, min(1.0, 1.0 - p_none))

    def _advance_dark_and_glory(dt_s: float) -> None:
        nonlocal dark_cur, glory_cur, in_ecl, ecl_active_t
        if dt_s <= 0.0:
            return
        # Grim Bargain 3 Darkness/s scaled by actual probability of having dealt a Critical Hit in the last 4.0s
        base_regen_rate = 3.0 * _p_recent_crit(t_now)
        if in_ecl:
            # 80% less Darkness gained during Eclipse (`Eclipse.txt:23`); exact 1000ms stepped drain (`act_int.lua:27059-27061`)
            dark_cur, ecl_active_t, in_ecl = advance_eclipse_stepped_darkness(
                dark_cur,
                ecl_active_t,
                dt_s,
                max_dark=float(max_dark),
                dark_regen_in_ecl_s=base_regen_rate * 0.20,
                grace_s=ecl_grace_s,
                base_drain_s=ecl_drain_base_s,
            )
        else:
            # Conservative modeling assumption (unspecified in Priority 1/2/3 whether overcap Darkness grants Glory):
            # credit Glory ONLY on actual capped Darkness gained (`min(max_dark, dark_cur + raw) - dark_cur`).
            raw_dark_gain = base_regen_rate * dt_s
            new_dark = min(float(max_dark), dark_cur + raw_dark_gain)
            actual_dark_gain = max(0.0, new_dark - dark_cur)
            dark_cur = new_dark
            glory_gain = actual_dark_gain * glory_gen_mult + (0.5 * glory_gen_mult * dt_s if has_glorious_ant else 0.0)
            glory_cur = min(100.0, glory_cur + glory_gain)

    _use_cpp_boss = bool(
        _USE_CPP_BOSS_LOOP
        and step_ee_cooldown_prob is _ORIG_STEP_EE_COOLDOWN_PROB
        and (_inv_accel._load_combat_accel() is not None)
    )
    if not empty_start and not _use_cpp_boss:
        if whisp_emp_per_cast > 0:
            if _ledger_spend(t_now, whisp_cost):
                whisp_emp_charges = float(whisp_emp_per_cast) / whisp_charge_step
                paid_casts["whispers"] += 1
                mana_spend_by_skill["whispers"] += whisp_cost
                t_now += t_whisp_cast
                next_whisp_ready = t_now + whisp_cd_s
            else:
                failed_casts["whispers"] += 1
        if glory_cur >= 100.0 - 1e-9 and dark_cur > 1e-9:
            if _ledger_spend(t_now, ecl_cost):
                paid_casts["eclipse"] += 1
                mana_spend_by_skill["eclipse"] += ecl_cost
                t_now += t_ecl_cast
                in_ecl = True
                ecl_active_t = 0.0
                ecl_cycle_count += 1
                _retained_glory = (ecl_cycle_count * ecl_retain_pct_int) // 100 > (
                    (ecl_cycle_count - 1) * ecl_retain_pct_int
                ) // 100
                glory_cur = 40.0 if _retained_glory else 0.0
            else:
                failed_casts["eclipse"] += 1
    unb_active_until = -1.0
    next_shroud_t = t_now
    ee_cd_events: list[tuple[float, float]] = []
    shroud_ambush_pending = False
    ss_dmg_tot = 0.0
    ss_dmg_player = 0.0
    ss_dmg_shades = 0.0
    ss_dmg_player_ecl = 0.0
    ss_dmg_shades_ecl = 0.0
    ss_dmg_player_norm = 0.0
    ss_dmg_shades_norm = 0.0
    ss_dmg_ecl = 0.0
    ss_dmg_norm = 0.0
    ss_dmg_ee = 0.0
    ss_dmg_vol_shades = 0.0
    ss_vol_shades_procs = 0
    ss_dmg_wrath = 0.0
    ss_dmg_wb = 0.0
    ss_dmg_bv = 0.0
    ss_dmg_ek_se = 0.0
    ss_wrath_procs = 0
    ss_boss_decay_detonated = 0.0
    ss_impale_dark_gained = 0.0
    ss_bv_avg_blades_w = 0.0
    ss_dmg_ignite = 0.0
    ss_fb_time = 0.0
    ss_ab_procs = 0
    ss_fb_procs = 0
    ss_wither_stacks_w = 0.0
    ss_ignite_time_w = 0.0
    ab_frac = 0.0
    ab_until_t = -1.0
    fb_until_t = -1.0
    fb_ele_cl = False
    _toc = (threads_of_chaos or "none").strip().lower() if chayula_threads_of_chaos else "none"
    _toc_c = 1.0 if _toc == "freeze" else (1.0 / 3.0 if _toc == "unravelling" else 0.0)
    _toc_f = 1.0 if _toc == "ignite" else (1.0 / 3.0 if _toc == "unravelling" else 0.0)
    _toc_l = 1.0 if _toc == "shock" else (1.0 / 3.0 if _toc == "unravelling" else 0.0)
    _ignite_dot_on = (not has_wither_disint) and (_ring_blackflame_on or _toc_f > 0.0)
    _eff_ignite_dur_s = 5.0 * max(
        0.10,
        1.0
        + (agg.get("ignite_dur_inc", 0.0) + agg.get("ailment_dur_inc", 0.0) - g.get("reduced_ignite_dur", 0.0)) / 100.0,
    )
    _ignite_mag_mult = max(0.10, 1.0 + (agg.get("ignite_mag_inc", 0.0) + g.get("ignite_mag_inc", 0.0)) / 100.0)
    _rm_ch_boss_dot = _res_mult("chaos", is_crit=False, rakiata_on=False, boss_ele_res=0.50, is_clear=False)
    _ew_pen_boss_dot = (
        ew_base_pen_unscaled * CURSE_RARITY_MULT["unique"] if (ew_max_enemy_lv == 0 or 82 <= ew_max_enemy_lv) else 0.0
    )
    _ignite_res_mult = _rm_ch_boss_dot if _ring_blackflame_on else (1.0 - (0.50 - _ew_pen_boss_dot))
    _active_ignites: list[tuple[float, float, float]] = []
    _wither_q: list[list[float]] = []
    _wp_timer = 0.0
    _cur_wither_stacks = 0.0

    def _on_rift_proc(now_t: float, in_ss_flag: bool) -> None:
        nonlocal ab_frac, ab_until_t, fb_until_t, fb_ele_cl, ss_ab_procs, ss_fb_procs
        if now_t < fb_until_t - 1e-9:
            return
        if ab_frac > 0.0 and now_t >= ab_until_t - 1e-9:
            ab_frac = 0.0
        ab_frac += 0.50
        if in_ss_flag:
            ss_ab_procs += 1
        if ab_frac >= 1.0 - 1e-9:
            ab_frac = 0.0
            ab_until_t = -1.0
            fb_until_t = now_t + mech.FULLY_BROKEN_ARMOUR_DURATION_S
            fb_ele_cl = True
            if in_ss_flag:
                ss_fb_procs += 1
        else:
            ab_until_t = now_t + mech.FULLY_BROKEN_ARMOUR_DURATION_S

    def _push_ignite_dot(now_t: float, n_h: int, contrib_landed_1: float, hit_prob: float, prev_flam: float) -> None:
        if not _ignite_dot_on or n_h <= 0 or contrib_landed_1 <= 0.0 or hit_prob <= 1e-9:
            return
        ail_th = ail.ailment_threshold
        if ail_th <= 0.0:
            return
        flam_1 = sc._IGNITE_CHANCE_MULT * (contrib_landed_1 * hit_prob / ail_th) * ail.ignite_chance_mult
        if flam_1 <= 0.0:
            return
        cf = prev_flam
        q_no = 1.0
        for _ in range(n_h):
            cf += flam_1
            p_k = min(1.0, cf) * hit_prob
            q_no *= 1.0 - p_k
        p_inf = 1.0 - q_no
        if p_inf <= 1e-9:
            return
        b_dps = 0.20 * contrib_landed_1 * _ignite_mag_mult
        exp_t = now_t + _eff_ignite_dur_s
        kept: list[tuple[float, float, float]] = []
        for et, bd, pw in _active_ignites:
            if et <= now_t + 1e-9:
                continue
            if p_inf >= 0.999 and et <= exp_t + 1e-9 and bd <= b_dps + 1e-9:
                continue
            kept.append((et, bd, pw))
        kept.append((exp_t, b_dps, p_inf))
        kept.sort(key=lambda x: x[1], reverse=True)
        if len(kept) > 16:
            del kept[16:]
        _active_ignites[:] = kept

    def _advance_boss_dot_and_fb(t_start: float, dt_s: float, in_ss_flag: bool) -> None:
        nonlocal ss_fb_time, ss_dmg_ignite, ss_wither_stacks_w, ss_ignite_time_w
        nonlocal _wp_timer, _cur_wither_stacks, cum_dmg_from_0, ttk_5m, ttk_22m
        nonlocal ss_dmg_tot, ss_dmg_ecl, ss_dmg_norm, opener_ecl_dmg
        if dt_s <= 0.0:
            return
        t_end = t_start + dt_s
        if in_ss_flag and fb_until_t > t_start + 1e-9:
            ss_fb_time += max(0.0, min(t_end, fb_until_t) - t_start)
        if not _ignite_dot_on:
            return
        # 1. Evaluate strongest-only active Ignite over exact piecewise expiry sub-intervals of [t_start, t_end]
        ignited_dt, ign_energy = eval_active_ignites_step(_active_ignites, t_start, dt_s)
        # 2. Compute Ignite DoT damage with dynamic Wither (+5%/stack DoT taken) + Shock + Her Declaration
        if ign_energy > 0.0:
            _ail_prune(t_start)
            tm_dot, _, _ = _ail_taken_harness(t_start)
            if her_decl_active and t_start < her_decl_until - 1e-9:
                tm_dot += 0.10
            dot_tm = tm_dot + 0.05 * _cur_wither_stacks
            ign_dmg = ign_energy * _ignite_res_mult * dot_tm
            if ign_dmg > 0.0:
                cum_dmg_from_0 += ign_dmg
                if ttk_5m is None and cum_dmg_from_0 >= mech.SCENARIO_HP_ARBITER_T3:
                    ttk_5m = round(t_end, 2)
                if ttk_22m is None and cum_dmg_from_0 >= mech.SCENARIO_HP_UBER:
                    ttk_22m = round(t_end, 2)
                if not empty_start and in_ecl and ecl_cycle_count == 1:
                    opener_ecl_dmg += ign_dmg
                if in_ss_flag:
                    ss_dmg_ignite += ign_dmg
                    ss_dmg_tot += ign_dmg
                    if in_ecl:
                        ss_dmg_ecl += ign_dmg
                    else:
                        ss_dmg_norm += ign_dmg
        if in_ss_flag:
            ss_wither_stacks_w += _cur_wither_stacks * dt_s
            ss_ignite_time_w += ignited_dt
        # 3. Advance Withered stack queue: Blackflame pauses Wither expiration strictly during ignited_dt!
        decay_dt = max(0.0, dt_s - ignited_dt) if _ring_blackflame_on else dt_s
        if _wither_q and decay_dt > 0.0:
            nwq: list[list[float]] = []
            for rem_d, amt in _wither_q:
                nd = rem_d - decay_dt
                if nd > 1e-9:
                    nwq.append([nd, amt])
            _wither_q[:] = nwq
        if _wp_freq_s > 0.0:
            _wp_timer += dt_s
            while _wp_timer >= _wp_freq_s - 1e-9:
                _wp_timer -= _wp_freq_s
                _wither_q.append([_wp_dur_s, 1.0])
        if _wither_rate_s > 0.0:
            _wither_q.append([4.0, _wither_rate_s * dt_s])
        if _wither_q:
            _wither_q.sort(key=lambda x: x[0], reverse=True)
            tot_w = 0.0
            trimmed: list[list[float]] = []
            for entry_w in _wither_q:
                if tot_w >= 10.0 - 1e-9:
                    break
                take_w = min(entry_w[1], 10.0 - tot_w)
                trimmed.append([entry_w[0], take_w])
                tot_w += take_w
            _wither_q[:] = trimmed
            _cur_wither_stacks = min(10.0, tot_w)
        else:
            _cur_wither_stacks = 0.0

    boss_engulfed_until_t = -1.0
    boss_engulfed_consumes_rem = 0
    impale_stacks: list[tuple[float, int]] = []
    imp_dark_win_t = 0.0
    imp_dark_win_used = 0.0
    boss_decay_cur = 0.0
    next_wrath_t = _wrath_cycle_s
    bv_blades = 0.0
    bv_dur_total = 0.0
    bv_spectral_blades = 0.0
    bv_last_created_t = -1e9
    next_fidelio_t = 0.0

    def _push_boss_impales(t_ev: float, k: int, stored_1: float, is_spec: int, in_ss_now: bool) -> None:
        nonlocal dark_cur, glory_cur, imp_dark_win_t, imp_dark_win_used, ss_impale_dark_gained
        if k <= 0:
            return
        if stored_1 > 0.0:
            for _ in range(min(k, 20)):
                if len(impale_stacks) < 20:
                    impale_stacks.append((stored_1, is_spec))
                else:
                    min_i = min(range(20), key=lambda idx_i: impale_stacks[idx_i][0])
                    if stored_1 > impale_stacks[min_i][0]:
                        impale_stacks[min_i] = (stored_1, is_spec)
        if t_ev < boss_engulfed_until_t - 1e-9:
            if t_ev >= imp_dark_win_t + 1.0 - 1e-9:
                imp_dark_win_t = t_ev
                imp_dark_win_used = 0.0
            gain = min(float(k), max(0.0, 50.0 - imp_dark_win_used))
            if gain > 0.0:
                imp_dark_win_used += gain
                if in_ecl:
                    dark_cur = min(float(max_dark), dark_cur + gain * 0.20)
                    if in_ss_now:
                        ss_impale_dark_gained += gain * 0.20
                else:
                    dark_cur = min(float(max_dark), dark_cur + gain)
                    glory_cur = min(100.0, glory_cur + gain * glory_gen_mult)
                    if in_ss_now:
                        ss_impale_dark_gained += gain

    def _pop_boss_impales(max_n: int, tm_now: float, em_now: float) -> tuple[float, int]:
        if not impale_stacks or max_n <= 0:
            return 0.0, 0
        tot = 0.0
        n_spec = 0
        for _ in range(min(max_n, len(impale_stacks))):
            best_i = max(range(len(impale_stacks)), key=lambda idx_i: impale_stacks[idx_i][0])
            sv, sp_f = impale_stacks[best_i]
            impale_stacks[best_i] = impale_stacks[-1]
            impale_stacks.pop()
            if sp_f:
                n_spec += 1
                tot += 1.60 * sv * _impale_chaos_mit_boss * tm_now * em_now
            else:
                tot += sv * _impale_phys_mit_boss * tm_now * em_now
        return tot, n_spec

    def _tick_boss_bv(dt_s: float, in_ss_now: bool, tm_now: float, em_now: float) -> float:
        nonlocal bv_blades, bv_dur_total, bv_spectral_blades, boss_decay_cur, ss_bv_avg_blades_w
        if not eff_use_blade_vortex or bv_blades <= 1e-9 or dt_s <= 0.0:
            return 0.0
        if t_now - bv_last_created_t > 30.0:
            bv_blades = 0.0
            bv_dur_total = 0.0
            bv_spectral_blades = 0.0
            return 0.0
        hits = 1.50 * bv_blades * dt_s
        spec_frac = min(1.0, max(0.0, bv_spectral_blades / max(1e-9, bv_blades)))
        hit1 = (1.0 - spec_frac) * _bv_blade_hit_boss + spec_frac * _bv_blade_hit_spectral
        dmg = hits * hit1 * tm_now * em_now
        if ho_chayula_active and hoc_decay_per_hit > 0.0:
            boss_decay_cur += hits * hoc_decay_per_hit
        bv_dur_total = max(0.0, bv_dur_total - hits)
        old_b = bv_blades
        bv_blades = min(bv_blades, bv_dur_total / max(1.0, _bv_max_hits_boss))
        if old_b > 1e-9:
            bv_spectral_blades *= bv_blades / old_b
        if in_ss_now:
            ss_bv_avg_blades_w += bv_blades * dt_s
        return dmg

    def _record_boss_extra_step(
        dt_s: float,
        dmg_tot: float,
        dmg_wb: float,
        dmg_bv: float,
        dmg_wrath: float,
        dmg_ek_se: float,
        in_ss_now: bool,
        cost_paid: float,
        not_low_m: bool,
    ) -> None:
        nonlocal t_now, cum_dmg_from_0, ttk_5m, ttk_22m, opener_ecl_dmg, opener_ecl_t
        nonlocal ss_dmg_tot, ss_dmg_player, ss_dmg_wb, ss_dmg_bv, ss_dmg_wrath, ss_dmg_ek_se
        nonlocal ss_dmg_ecl, ss_dmg_player_ecl, ss_time_ecl, ss_mana_spend_ecl, ss_chakra_ecl_time
        nonlocal ss_dmg_norm, ss_dmg_player_norm, ss_time_norm, ss_mana_spend_norm, ss_chakra_norm_time
        nonlocal ss_chakra_time
        cum_dmg_from_0 += dmg_tot
        if ttk_5m is None and cum_dmg_from_0 >= mech.SCENARIO_HP_ARBITER_T3:
            ttk_5m = round(t_now + dt_s, 2)
        if ttk_22m is None and cum_dmg_from_0 >= mech.SCENARIO_HP_UBER:
            ttk_22m = round(t_now + dt_s, 2)
        if not empty_start and in_ecl and ecl_cycle_count == 1:
            opener_ecl_dmg += dmg_tot
            opener_ecl_t += dt_s
        t_next = t_now + dt_s
        _advance_shades(dt_s, in_ecl)
        _advance_dark_and_glory(dt_s)
        _advance_boss_dot_and_fb(t_now, dt_s, in_ss_now)
        if in_ss_now:
            ss_dmg_tot += dmg_tot
            ss_dmg_player += dmg_tot
            ss_dmg_wb += dmg_wb
            ss_dmg_bv += dmg_bv
            ss_dmg_wrath += dmg_wrath
            ss_dmg_ek_se += dmg_ek_se
            if in_ecl:
                ss_dmg_ecl += dmg_tot
                ss_dmg_player_ecl += dmg_tot
                ss_time_ecl += dt_s
                ss_mana_spend_ecl += cost_paid
                if not_low_m:
                    ss_chakra_ecl_time += dt_s
            else:
                ss_dmg_norm += dmg_tot
                ss_dmg_player_norm += dmg_tot
                ss_time_norm += dt_s
                ss_mana_spend_norm += cost_paid
                if not_low_m:
                    ss_chakra_norm_time += dt_s
            if not_low_m:
                ss_chakra_time += dt_s
            if not _skip_uptimes:
                if skip_diagnostics:
                    _ag, _bl = ail.integrate_combat_uptimes(t_now, t_next)
                    up_acc["agile_rec"] += _ag
                    up_acc["blind"] += _bl
                else:
                    for uk, uv in ail.integrate_uptimes(t_now, t_next).items():
                        up_acc[uk] += uv
        if _has_mana_leech and in_ss_now:
            _finish_leech_step(t_next, in_ecl)
        t_now = t_next

    # Live boss multiplier for Volatile Shades explosions (enemy dmg taken x Attrition x Blind accuracy), refreshed
    # every Shadow Assault step; 1.0 before the first step.
    _vol_dyn_m = 1.0
    ss_player_swings = 0
    ss_final_strikes = 0
    ss_shade_dash_echoes = 0
    ss_shade_hits = 0
    ss_active_shades_w = 0.0
    ss_time_ecl = 0.0
    ss_time_norm = 0.0
    ss_time_unb = 0.0
    ss_chakra_time = 0.0
    ss_chakra_ecl_time = 0.0
    ss_chakra_norm_time = 0.0
    ss_shock_rec_time = 0.0
    ss_mana_spend_ecl = 0.0
    ss_mana_spend_norm = 0.0
    ss_ee_life_spend = 0.0
    ss_aps_sum = 0.0
    ss_aps_w = 0.0
    ss_whisp_casts = 0
    ss_whisp_emp_attacks = 0.0
    ss_whisp_emp_ee_triggers = 0.0
    ss_meta_comet_triggers = 0
    ss_dmg_meta_comet = 0.0

    # Precompute CoEA / CoC Meta Comet parameters BEFORE the boss & clear loops so Energy accumulation,
    # discrete Comet triggers, and Comet mana deductions run live inside both Python and C++ loops!
    _eff_am_low = str(eff_amulet or "").strip().lower()
    _meta_mode_id = 0
    _meta_energy_mult = 1.0
    meta_comet_single_cost = 0.0
    _meta_comet_boss_hit = 0.0
    _meta_comet_clear_hit = 0.0
    _meta_comet_radius_m = 2.80
    _meta_ignite_unmit_mult = max(0.1, 1.0 + agg.get("ignite_mag", 0.0) / 100.0) * max(
        0.1, 1.0 + agg.get("ignite_dur", 0.0) / 100.0
    )
    _meta_coc_crit_ratio_norm = (
        (1.0 + (cdb_uncond + sa_cdb_bonus) / 100.0) / max(1.0, crit_exp_norm.damage_multiplier)
        if crit_exp_norm.effective_crit_chance > 0.0
        else 1.0
    )
    _meta_coc_crit_ratio_amb = (
        (1.0 + (cdb_amb + sa_cdb_bonus) / 100.0) / max(1.0, crit_exp_amb.damage_multiplier)
        if crit_exp_amb.effective_crit_chance > 0.0
        else 1.0
    )
    if eff_meta_mode in ("coea_comet", "coc_comet"):
        _mc_lv = gm.max_legal_gem_lv("Comet", lv, tot_str, tot_dex, tot_int, cap_override=util_base_lv)
        if _mc_lv > 0:
            _mc_lv = max(11, min(20, _mc_lv))
            # Exact GGPK `Skills/act_int.lua` / `Comet.txt:98-156` Cold Damage avg & Mana cost for Lv11-20.
            _mc_base_avg = {
                11: 265.0,
                12: 310.0,
                13: 361.0,
                14: 419.0,
                15: 485.0,
                16: 560.0,
                17: 646.0,
                18: 744.0,
                19: 856.0,
                20: 984.0,
            }.get(_mc_lv, 984.0)
            _mc_base_mana = {
                11: 67.0,
                12: 75.0,
                13: 84.0,
                14: 93.0,
                15: 104.0,
                16: 115.0,
                17: 128.0,
                18: 142.0,
                19: 157.0,
                20: 173.0,
            }.get(_mc_lv, 173.0)
            _meta_mode_id = 1 if eff_meta_mode == "coea_comet" else 2
            _mc_raw = (
                list(meta_comet_supports)
                if meta_comet_supports is not None
                else ["Boundless Energy II", "Spell Cascade"]
            )
            _mc_sups_set = set([s for s in _mc_raw if s != "Comet"][:4])
            _mc_has_be2 = "Boundless Energy II" in _mc_sups_set
            _mc_has_casc = "Spell Cascade" in _mc_sups_set
            meta_comet_single_cost = float(
                _pob2_staged_mana_cost(
                    _mc_base_mana,
                    1.15 if _mc_has_be2 else 1.0,
                    inc_pct=cost_inc_pct,
                    more_type_mult=eb_mana_more,
                    cost_eff_pct=cost_eff_pct,
                    life_conv_frac=life_conv_frac,
                )
            )
            _energy_more = 1.35 if use_soul_springs else 1.0
            _meta_sk_name = "Cast on Elemental Ailment" if eff_meta_mode == "coea_comet" else "Cast on Critical"
            _meta_cap = max(14, int(util_base_lv)) if util_base_lv is not None else None
            _meta_lv = (
                14
                if _eff_am_low in ("absent_coea", "absent_coc")
                else max(
                    14,
                    gm.max_legal_gem_lv(_meta_sk_name, lv, tot_str, tot_dex, tot_int, cap_override=_meta_cap),
                )
            )
            # GGPK `Skills/act_int.lua`: `energy_generated_+% = 3 * (level - 1)`; CoEA 20Q = +15% (0% on Absent Amulet).
            _meta_lv_energy = 3.0 * max(0, _meta_lv - 1)
            _coea_q_energy = (
                0.0
                if _eff_am_low == "absent_coea"
                else (
                    float(int((20 + int(g.get("fists_all_skill_qual", 0.0))) * 0.75))
                    if eff_meta_mode == "coea_comet"
                    else 0.0
                )
            )
            _meta_energy_mult = (1.0 + (_meta_lv_energy + _coea_q_energy + (45.0 if _mc_has_be2 else 0.0)) / 100.0) * (
                _energy_more
            )
            _mc_crit = min(1.0, 0.13 * max(0.0, 1.0 + (agg["crit_chance_inc"] + g["inc_crit"]) / 100.0))
            _mc_cm = 1.0 + _mc_crit * max(0.0, (100.0 + agg["crit_multi"] + g["inc_crit_dmg"]) / 100.0)
            _mc_inc = 1.0 + (agg["inc_ele"] + agg["inc_cold"] + agg.get("inc_spell_dmg", 0.0)) / 100.0
            _mc_res_boss = _res_mult("cold", is_crit=(_mc_crit > 0.5), rakiata_on=False, boss_ele_res=0.50)
            _mc_res_clear = _res_mult(
                "cold", is_crit=(_mc_crit > 0.5), rakiata_on=False, boss_ele_res=0.25, is_clear=True
            )
            # Spell Cascade (`Spell_Cascade.txt`): 30% less dmg + 20% less AoE -> conservative 1.15x overlap (net 0.805x).
            _mc_more = (0.80 if eff_meta_mode == "coc_comet" else 1.0) * (0.70 * 1.15 if _mc_has_casc else 1.0)
            _meta_comet_boss_hit = _mc_base_avg * _mc_inc * _mc_cm * _mc_res_boss * _mc_more
            _meta_comet_clear_hit = _mc_base_avg * _mc_inc * _mc_cm * _mc_res_clear * _mc_more
            _meta_comet_radius_m = (
                2.80
                * math.sqrt(max(0.25, 1.0 + (g["inc_aoe"] + agg["inc_aoe"]) / 100.0))
                * (0.80 if _mc_has_casc else 1.0)
            )

    cum_dmg_from_0 = 0.0
    ttk_5m: float | None = None
    ttk_22m: float | None = None
    opener_ecl_dmg = 0.0
    opener_ecl_t = 0.0

    # Precompute uptime accumulators and loop-invariant locals
    up_acc = defaultdict(float)
    _mana_low_thresh = 0.35 * float(mana)
    _as_not_low_mana = agg["as_not_low_mana"]
    _inc_as_base_sup = inc_as_base + as_sup_inc
    _cond_inc_static = agg["inc_hit_boss"] + ki_inc
    # HIGH-3: Finality (`51867`, +60% inc hit vs Low Life) & Dispatch Foes (`58939`, +50% crit dmg vs Low Life)
    # exact 35% harmonic-mean boss phase (0% on clear), matching Execute II (`1 / (0.65 + 0.35 / m)`).
    _ll_hit_inc = agg.get("low_life_enemy_hit_dmg", 0.0)
    _ll_crit_inc = agg.get("low_life_enemy_crit_dmg", 0.0)
    _ll_hit_m = 1.0 + _ll_hit_inc / max(100.0, 100.0 + inc_atk_base + _cond_inc_static) if _ll_hit_inc != 0.0 else 1.0
    _ll_hit_ss_mult = (1.0 / (0.65 + 0.35 / _ll_hit_m)) if _ll_hit_m != 1.0 else 1.0
    if _ll_crit_inc != 0.0 and not has_rt_ks:
        _ll_pc = crit_exp_amb.effective_crit_chance
        _ll_cdb_base = cdb_amb + sa_cdb_bonus
        _ll_crit_m = (1.0 + _ll_pc * (_ll_cdb_base + _ll_crit_inc) / 100.0) / max(
            1e-9, 1.0 + _ll_pc * _ll_cdb_base / 100.0
        )
        _ll_crit_ss_mult = 1.0 / (0.65 + 0.35 / _ll_crit_m)
    else:
        _ll_crit_m = 1.0
        _ll_crit_ss_mult = 1.0
    _w_ail = agg["inc_hit_vs_ailment"]
    _w_blind = agg["inc_hit_vs_blinded"]
    _need_cold_taken = ail.frozen_cold_taken_add != 0.0
    _has_mana_leech = leech_frac > 0.0
    _tul_freeze_flags = sc.HitSourceFlags(
        can_chill=False,
        can_freeze=_sa_can_ailment,
        can_shock=False,
        can_ignite=False,
        can_grant_unbound_fury=False,
        is_player=True,
        is_shade=False,
        source_skill="shadow_assault",
    )
    _tul_shade_freeze_flags = sc.HitSourceFlags(
        can_chill=False,
        can_freeze=_sa_can_ailment,
        can_shock=False,
        can_ignite=False,
        can_grant_unbound_fury=False,
        is_player=False,
        is_shade=True,
        source_skill="shadow_assault",
    )
    _inf_shades = bool(g["infinite_shades"])
    _ail_prune = ail._prune
    _ail_taken_harness = ail.taken_and_harness
    _ail_on_hit_pos = ail._on_hit_group_pos
    _player_flags = sc.HitSourceFlags(
        can_chill=_sa_can_ailment,
        can_freeze=_sa_can_ailment,
        can_shock=_sa_can_ailment,
        can_ignite=_sa_can_ailment,
        is_player=True,
        is_shade=False,
        source_skill="shadow_assault",
    )
    _shade_flags = sc.HitSourceFlags(
        can_chill=_sa_can_ailment,
        can_freeze=_sa_can_ailment,
        can_shock=_sa_can_ailment,
        can_ignite=_sa_can_ailment,
        can_grant_unbound_fury=False,
        is_player=False,
        is_shade=True,
        source_skill="shadow_assault",
    )
    _blind_hit_ratio = hit_chance_blinded / max(1e-9, hit_chance)

    def _volatile_shade_explodes(vol_hit: float) -> None:
        # Volatile Shades: an expiring/evicted Shade of a supported creator explodes on the boss (`Volatile_Shades.txt:13`).
        nonlocal cum_dmg_from_0, ss_dmg_tot, ss_dmg_vol_shades, ss_vol_shades_procs, ss_dmg_ecl, ss_dmg_norm
        if vol_hit <= 0.0:
            return
        vol_dmg = vol_hit * _vol_dyn_m
        cum_dmg_from_0 += vol_dmg
        if t_now >= steady_start - 1e-9:
            ss_dmg_tot += vol_dmg
            ss_dmg_vol_shades += vol_dmg
            ss_vol_shades_procs += 1
            if in_ecl:
                ss_dmg_ecl += vol_dmg
            else:
                ss_dmg_norm += vol_dmg

    def _advance_shades(dt_s: float, frozen_dur: bool) -> None:
        if not active_shades or frozen_dur or _inf_shades:
            return
        i = 0
        while i < len(active_shades):
            rem_s = active_shades[i][0] - dt_s
            if rem_s > 1e-9:
                active_shades[i][0] = rem_s
                i += 1
            else:
                _volatile_shade_explodes(active_shades.pop(i)[2])

    def _spawn_shade(dur_s: float, now_t: float, vol_hit: float) -> None:
        if shades_total <= 0:
            return
        if len(active_shades) >= shades_total:
            _volatile_shade_explodes(active_shades.pop(0)[2])
        active_shades.append([dur_s, now_t, vol_hit])

    def _pause_cooldowns_if_stealth(dt_s: float) -> None:
        nonlocal next_shroud_t, next_whisp_ready, unb_cd_ready_t
        # Priority-1 `Stealth.txt`: "Your Cooldowns are paused, and you have no Presence" while in real Shroud Stealth!
        if shroud_ambush_pending and dt_s > 0.0:
            next_shroud_t += dt_s
            next_whisp_ready += dt_s
            unb_cd_ready_t += dt_s

    # Eclipse Ambushes can convert all physical damage to cold. Attribute
    # recovery to the phase that actually received it, including the tail
    # of a normal hit during activation (Keywords.txt:456-466).
    ss_leech = [0.0, 0.0]

    def _finish_leech_step(end_time: float, eclipse: bool) -> None:
        before = mana_ledger.total_leech_effective
        _ledger_advance(end_time)
        ss_leech[int(eclipse)] += mana_ledger.total_leech_effective - before

    _cpp_sustain_rep: sc.SustainLedgerReport | None = None
    if _use_cpp_boss:
        _slot_rows: list[tuple[int, list]] = []
        _unb_vals = (False, True) if use_unbound else (False,)
        _ib_vals = (False, True) if _sa_has_ib2 else (False,)
        _frz_vals = (False, True) if _has_frozen_gft else (False,)
        _has_wh = whisp_emp_per_cast > 0
        for _is_sh in (False, True):
            _amb_vals = (False,) if _is_sh else (False, True)
            if _is_sh:
                _we_pairs = ((False, False),)
            elif _has_wh and has_anc_crescendo:
                _we_pairs = ((False, False), (False, True), (True, False))
            elif _has_wh:
                _we_pairs = ((False, False), (True, False))
            elif has_anc_crescendo:
                _we_pairs = ((False, False), (False, True))
            else:
                _we_pairs = ((False, False),)
            for _is_amb in _amb_vals:
                for _u in _unb_vals:
                    for _ib in _ib_vals:
                        for _wh, _anc in _we_pairs:
                            _emp = _wh or _anc
                            for _frz in _frz_vals:
                                _sk = (_is_amb, _is_sh, _u, _ib, _wh, _emp, 0.50, False, _frz)
                                _sl = _sa_state_cache.get(_sk)
                                if _sl is None:
                                    _compute_sa_hit_pos(
                                        _is_amb, _is_sh, _u, _ib, 0.0, 0.0, 1.0, 0.0, 0.50, _wh, False, _frz, 1.0, _anc
                                    )
                                    _sl = _sa_state_cache[_sk]
                                _mask = (
                                    (1 if _is_amb else 0)
                                    | (2 if _is_sh else 0)
                                    | (4 if _u else 0)
                                    | (8 if _ib else 0)
                                    | (16 if _wh else 0)
                                    | (32 if _emp else 0)
                                    | (64 if _frz else 0)
                                )
                                _slot_rows.append((_mask, _sl))
        _sa_arr = _inv_accel.pack_sa_slots(_slot_rows)
        _ee_arr, _n_ee_b = _inv_accel.pack_ee_branches(_ee_base_branches)
        _ee_emp_arr, _n_ee_be = _inv_accel.pack_ee_branches(_ee_base_branches_emp)
        if use_ee:
            _ee_pc, _ee_mfp, _ee_mff, _ee_mfc, _ee_mfl, _ee_mfch, _ee_uf, _ee_chm, _ee_csf = _get_ee_mit(
                False, 0.50, empowered=False
            )
            _, _ee_mfp_e, _ee_mff_e, _ee_mfc_e, _ee_mfl_e, _ee_mfch_e, _, _, _ = _get_ee_mit(
                False, 0.50, empowered=True
            )
        else:
            _ee_pc = _ee_mfp = _ee_mff = _ee_mfc = _ee_mfl = _ee_mfch = _ee_uf = _ee_chm = _ee_csf = 0.0
            _ee_mfp_e = _ee_mff_e = _ee_mfc_e = _ee_mfl_e = _ee_mfch_e = 0.0
        _binp = _inv_accel.BossLoopInput(
            freeze_dmg_scale=sc._FREEZE_DMG_SCALE,
            chill_eff_frac=sc._CHILL_EFF_FRAC,
            chill_min_mag=sc._CHILL_MIN_MAG,
            shock_chance_mult_c=sc._SHOCK_CHANCE_MULT,
            ignite_chance_mult_c=sc._IGNITE_CHANCE_MULT,
            flam_dur_s=sc._FLAM_DUR_S,
            bleed_base_dps_frac=mech.BLEED_BASE_DPS_FRAC,
            bleed_dur_monster_s=mech.BLEED_DURATION_MONSTER_S,
            bleed_aggravated_mult=mech.BLEED_AGGRAVATED_MULT,
            blind_less_ev_acc_frac=sc.BLIND_LESS_EV_ACC_FRAC,
            leech_hit_cap=float(mech.LEECH_HIT_DAMAGE_CAP),
            leech_res_mod=_inv_accel._LEECH_RES_MOD_82,
            scenario_hp_arbiter=float(mech.SCENARIO_HP_ARBITER_T3),
            scenario_hp_uber=float(mech.SCENARIO_HP_UBER),
            despair_apply_delay_s=float(DESPAIR_APPLY_DELAY_S),
            unbound_more_ele=float(sc.UNBOUND_AVATAR_MORE_ELE),
            base_mana_regen_pct_per_s=float(mech.BASE_MANA_REGEN_PCT_PER_S),
            ailment_threshold=ail.ailment_threshold,
            poise_threshold=ail.poise_threshold,
            boss_poise_mult=ail.boss_poise_mult,
            freeze_buildup_mult=ail.freeze_buildup_mult,
            freeze_dur_mult=ail.freeze_dur_mult,
            chill_dur_mult=ail.chill_dur_mult,
            chill_mag_mult=ail.chill_mag_mult,
            shock_chance_mult=ail.shock_chance_mult,
            shock_val=ail.shock_val,
            frozen_cold_taken_add=ail.frozen_cold_taken_add,
            blind_chance_on_hit=ail.blind_chance_on_hit,
            blind_effect_mult=ail.blind_effect_mult,
            harness_inc_per_ailment=ail.harness_inc_per_ailment,
            use_unbound=1 if use_unbound else 0,
            has_ice_bite2=1 if ail.has_ice_bite2 else 0,
            has_harness=1 if ail.has_harness else 0,
            track_echoing=1 if ail.track_echoing else 0,
            track_crit_8s=1 if ail.track_crit_8s else 0,
            sa_can_ailment=1 if _sa_can_ailment else 0,
            mana_max=float(mana),
            tot_mreg_pct=float(tot_mreg_pct),
            tot_mreg_pct_base=float(tot_mreg_pct_base),
            mreg_not_low_extra=float(_mreg_not_low_extra),
            mreg_shock_extra=float(_mreg_shock_extra),
            regen_mult_high=float(_regen_mult_high),
            regen_mult_low=float(_regen_mult_low),
            flask_rate_high=float(_flask_rate_high),
            flask_rate_low=float(_flask_rate_low),
            lav_base_mps=float(lav_base_mps),
            flask_rec_inc_tot=float(flask_rec_inc_tot),
            keystone_mana_rec_mult=float(keystone_mana_rec_mult),
            leech_frac=float(leech_frac),
            leech_amount_mult=float(leech_amount_mult),
            instant_leech_frac=float(instant_leech_frac),
            has_celestial=1 if has_celestial else 0,
            sim_dur=float(sim_dur),
            steady_start=float(steady_start),
            empty_start=1 if empty_start else 0,
            skip_uptimes=1 if _skip_uptimes else 0,
            skip_diagnostics=1 if skip_diagnostics else 0,
            ttk_22m_only=1 if _ttk_22m_only else 0,
            compensated_sum=1 if _inv_accel._USE_COMPENSATED_SUM else 0,
            max_dark=float(max_dark),
            eff_dark=float(eff_dark),
            dark_more=float(dark_more),
            glory_gen_mult=float(glory_gen_mult),
            ecl_grace_s=float(ecl_grace_s),
            ecl_drain_base_s=float(ecl_drain_base_s),
            ecl_cost=float(ecl_cost),
            t_ecl_cast=float(t_ecl_cast),
            ecl_retain_pct_int=int(ecl_retain_pct_int),
            has_glorious_ant=1 if has_glorious_ant else 0,
            has_dark_torture=1 if has_dark_torture else 0,
            whisp_emp_per_cast=int(whisp_emp_per_cast),
            whisp_charge_step=float(whisp_charge_step),
            whisp_cost=float(whisp_cost),
            t_whisp_cast=float(t_whisp_cast),
            whisp_cd_s=float(whisp_cd_s),
            whisp_on_cooldown=1 if whisp_cast_mode == "on_cooldown" else 0,
            shroud_cost=float(shroud_cost),
            shroud_cd=float(shroud_cd),
            shroud_shade_dur=float(shroud_shade_dur),
            shroud_rapid_attacks=1 if skill_bar_cfg["shroud_rapid_attacks"] else 0,
            shroud_blinds=1 if shroud_blinds else 0,
            shroud_in_hit_range=1 if shroud_in_hit_range else 0,
            shroud_volatile_hit=float(shroud_volatile_boss_hit),
            sa_volatile_hit=float(sa_volatile_boss_hit),
            use_despair=1 if use_despair_manual else 0,
            despair_active_lv=int(despair_active_lv),
            despair_cost=float(despair_cost),
            despair_cast_dt=float(despair_cast_dt),
            despair_dur_s=float(despair_dur_s),
            chayula_grasp_of_void=1 if chayula_grasp_of_void else 0,
            void_ill_cd=float(_void_ill_cd),
            her_decl_active=1 if her_decl_active else 0,
            inf_shades=1 if _inf_shades else 0,
            shades_total=int(shades_total),
            shade_dur=float(shade_dur),
            unb_dur=float(unb_dur),
            unb_cd_s=float(unb_cd_s),
            has_crescendo2=1 if has_crescendo2 else 0,
            has_anc_crescendo=1 if has_anc_crescendo else 0,
            sa_heavy_swing=1 if _sa_heavy_swing else 0,
            sa_ele_confl=1 if _sa_ele_confl else 0,
            sa_execute2=1 if _sa_execute2 else 0,
            sa_execute3=1 if _sa_execute3 else 0,
            sa_tul_stillness=1 if _sa_tul_stillness else 0,
            has_aof_ks=1 if has_aof_ks else 0,
            has_frozen_gft=1 if _has_frozen_gft else 0,
            sa_has_ib2=1 if _sa_has_ib2 else 0,
            chayula_sap_of_nightmares=1 if chayula_sap_of_nightmares else 0,
            sa_cost=float(sa_cost),
            base_sa_aps=float(base_sa_aps),
            inc_as_base=float(inc_as_base),
            inc_as_base_sup=float(_inc_as_base_sup),
            as_not_low_mana=float(_as_not_low_mana),
            attack_speed_boss=float(agg.get("attack_speed_boss", 0.0)),
            sa_as_more_mult=float(sa_as_more_mult),
            archon_avg_more_pc=float(archon_avg_more_pc),
            sa_execute2_ss_mult=float(_sa_execute2_ss_mult),
            sa_execute3_ss_mult=float(_sa_execute3_ss_mult),
            sa_execute3_player_mult=float(_sa_execute3_player_mult),
            ll_hit_m=float(_ll_hit_m),
            ll_crit_m=float(_ll_crit_m),
            ll_hit_ss_mult=float(_ll_hit_ss_mult),
            ll_crit_ss_mult=float(_ll_crit_ss_mult),
            cond_inc_static=float(_cond_inc_static),
            w_crit8=float(_w_crit8),
            w_ail=float(_w_ail),
            w_blind=float(_w_blind),
            need_echoing=1 if _need_echoing else 0,
            w_ech_ch=float(_w_ech_ch),
            w_ech_sh=float(_w_ech_sh),
            w_ech_ig=float(_w_ech_ig),
            hit_chance=float(hit_chance),
            blind_hit_ratio=float(_blind_hit_ratio),
            use_attrition=1 if use_attrition else 0,
            attrition_max_pct=float(attrition_max_pct),
            attrition_cull_s=float(attrition_cull_s),
            hr_active=1 if _hr_active else 0,
            hr_cd_s=float(_hr_cd_s),
            toc_c=float(_toc_c),
            toc_f=float(_toc_f),
            toc_l=float(_toc_l),
            use_ee=1 if use_ee else 0,
            ee_no_ailments=1 if _ee_no_ailments else 0,
            ee_cd_s=float(ee_cd_s),
            ee_cost=float(ee_cost),
            ee_life_cost=float(ee_life_cost),
            ee_more_ele_base=float(ee_prof["more_ele"] * _conflux_ele_more),
            ee_g_more_boss=float(
                ee_prof["more_atk_melee"] * ee_prof["low_life_more"] * flesh_less_mults["less_damage"]
            ),
            ee_enemy_ar=float(mon82.armour),
            ee_p_c=float(_ee_pc),
            ee_mf_p=float(_ee_mfp),
            ee_mf_f=float(_ee_mff),
            ee_mf_c=float(_ee_mfc),
            ee_mf_l=float(_ee_mfl),
            ee_mf_ch=float(_ee_mfch),
            ee_mf_p_emp=float(_ee_mfp_e),
            ee_mf_f_emp=float(_ee_mff_e),
            ee_mf_c_emp=float(_ee_mfc_e),
            ee_mf_l_emp=float(_ee_mfl_e),
            ee_mf_ch_emp=float(_ee_mfch_e),
            ee_unmit_f=float(_ee_uf),
            ee_cr_hm=float(_ee_chm),
            ee_cr_sf=float(_ee_csf),
            agg_inc_phys=float(_agg_inc_phys),
            agg_inc_fire_all=float(_agg_inc_fire_all),
            agg_inc_cold_all=float(_agg_inc_cold_all),
            agg_inc_light_all=float(_agg_inc_light_all),
            agg_inc_chaos=float(_agg_inc_chaos),
            n_ee_branches=_n_ee_b,
            n_ee_branches_emp=_n_ee_be,
            sa_slots=_sa_arr,
            ee_branches=_ee_arr,
            ee_branches_emp=_ee_emp_arr,
            boss_skill_mode=1 if eff_boss_mode == "chayula_decay_bv_wb" else 0,
            stealth_blocked_by_minion=1 if stealth_blocked_by_minion else 0,
            use_wb_glory_battery=1 if eff_use_wb_battery else 0,
            use_blade_vortex=1 if eff_use_blade_vortex else 0,
            use_ethereal_knives=1 if use_ethereal_knives else 0,
            use_shadow_extraction=1 if use_shadow_extraction else 0,
            use_hollow_form=1 if eff_hollow_form else 0,
            fidelio_curtain_call=1 if _fidelio_on else 0,
            gloomform_presence_blind=1 if _gloomform_blind_on else 0,
            ho_chayula_active=1 if ho_chayula_active else 0,
            hoc_decay_per_hit=float(hoc_decay_per_hit),
            hoc_dmg_per_decay_boss=float(hoc_dmg_per_decay_boss),
            wrath_cycle_s=float(_wrath_cycle_s),
            bon_boss_dt=float(_bon_boss_dt),
            bon_boss_cost=float(_bon_boss_cost),
            bon_boss_hit=float(_bon_boss_hit),
            wb_boss_dt=float(_wb_boss_dt),
            wb_boss_cost=float(_wb_cost),
            wb_boss_hits_norm=int(_wb_boss_hits_norm),
            wb_boss_hits_amb=int(_wb_boss_hits_amb),
            wb_boss_hit_1=float(_wb_hit_boss_1),
            wb_impale_stored_1=float(_wb_impale_stored_1),
            wb_impales_per_hit=int(_wb_impales_per_hit),
            bv_extract_dt=float(_bv_extract_dt),
            bv_extract_mana=float(_bv_extract_mana),
            bv_max_hits_boss=float(_bv_max_hits_boss),
            bv_extract_hit=float(_bv_extract_hit),
            bv_blade_hit=float(_bv_blade_hit_boss),
            bv_blade_hit_spectral=float(_bv_blade_hit_spectral),
            ek_dt=float(_ek_dt),
            ek_cost=float(_ek_cost),
            ek_boss_hits=int(_ek_boss_hits),
            ek_spectral_stored_1=float(_ek_spectral_stored_1),
            se_dt=float(_se_dt),
            se_cost=float(_se_cost),
            se_spin_hit=float(_se_spin_hit),
            se_backstab_hit=float(_se_backstab_hit),
            se_grasp_hit=float(_se_grasp_hit),
            impale_phys_mit_factor=float(_impale_phys_mit_boss),
            impale_chaos_mit_factor=float(_impale_chaos_mit_boss),
            sa_impales_per_hit=int(_sa_impales_per_hit),
            sa_impale_stored_1=float(_sa_impale_stored_1),
            meta_mode_id=int(_meta_mode_id),
            meta_boss_power=float(boss_enemy_power),
            meta_energy_mult=float(_meta_energy_mult),
            meta_comet_single_cost=float(meta_comet_single_cost),
            meta_comet_boss_hit=float(_meta_comet_boss_hit),
            meta_ignite_unmit_mult=float(_meta_ignite_unmit_mult),
            meta_coc_crit_ratio_norm=float(_meta_coc_crit_ratio_norm),
            meta_coc_crit_ratio_amb=float(_meta_coc_crit_ratio_amb),
            meta_sa_can_ail=1 if _sa_can_ailment else 0,
            sa_oisins_oath=1 if _sa_oisins_oath else 0,
            sa_breachlords_rift=1 if _sa_breachlords_rift else 0,
            fully_broken_dur_s=float(mech.FULLY_BROKEN_ARMOUR_DURATION_S),
            fully_broken_taken_inc=float(mech.FULLY_BROKEN_ARMOUR_PHYS_TAKEN_INC),
            ring_blackflame=1 if _ring_blackflame_on else 0,
            ignite_dot_on=1 if _ignite_dot_on else 0,
            eff_ignite_dur_s=float(_eff_ignite_dur_s),
            ignite_mag_mult=float(_ignite_mag_mult),
            ignite_res_mult=float(_ignite_res_mult),
            rm_ch_boss_dot=float(_rm_ch_boss_dot),
            hoc_rm_boss=float(_hoc_rm_boss),
            wp_freq_s=float(_wp_freq_s),
            wp_dur_s=float(_wp_dur_s),
            wither_rate_s=float(_wither_rate_s),
        )
        _cpp_ret = _inv_accel.run_boss_loop_cpp(_binp)
        if _cpp_ret is not None:
            _bo, paid_casts, failed_casts, mana_spend_by_skill, up_acc = _cpp_ret
            ss_dmg_tot = _bo.ss_dmg_tot
            ss_dmg_player = _bo.ss_dmg_player
            ss_dmg_shades = _bo.ss_dmg_shades
            ss_dmg_player_ecl = _bo.ss_dmg_player_ecl
            ss_dmg_shades_ecl = _bo.ss_dmg_shades_ecl
            ss_dmg_player_norm = _bo.ss_dmg_player_norm
            ss_dmg_shades_norm = _bo.ss_dmg_shades_norm
            ss_dmg_ecl = _bo.ss_dmg_ecl
            ss_dmg_norm = _bo.ss_dmg_norm
            ss_dmg_ee = _bo.ss_dmg_ee
            ss_dmg_vol_shades = _bo.ss_dmg_vol_shades
            ss_vol_shades_procs = int(_bo.ss_vol_shades_procs)
            ss_dmg_wrath = _bo.ss_dmg_wrath
            ss_meta_comet_triggers = int(_bo.ss_meta_comet_triggers)
            ss_dmg_meta_comet = float(_bo.ss_dmg_meta_comet)
            ss_dmg_wb = _bo.ss_dmg_wb
            ss_dmg_bv = _bo.ss_dmg_bv
            ss_dmg_ek_se = _bo.ss_dmg_ek_se
            ss_wrath_procs = int(_bo.ss_wrath_procs)
            ss_boss_decay_detonated = _bo.ss_boss_decay_detonated
            ss_impale_dark_gained = _bo.ss_impale_dark_gained
            ss_bv_avg_blades_w = _bo.ss_bv_avg_blades_w
            ss_dmg_ignite = float(_bo.ss_dmg_ignite)
            ss_fb_time = float(_bo.ss_fb_time)
            ss_ab_procs = int(_bo.ss_ab_procs)
            ss_fb_procs = int(_bo.ss_fb_procs)
            ss_wither_stacks_w = float(_bo.ss_wither_stacks_w)
            ss_ignite_time_w = float(_bo.ss_ignite_time_w)
            ss_player_swings = int(_bo.ss_player_swings)
            ss_final_strikes = int(_bo.ss_final_strikes)
            ss_shade_dash_echoes = int(_bo.ss_shade_dash_echoes)
            ss_shade_hits = int(_bo.ss_shade_hits)
            ss_active_shades_w = _bo.ss_active_shades_w
            ss_time_ecl = _bo.ss_time_ecl
            ss_time_norm = _bo.ss_time_norm
            ss_time_unb = _bo.ss_time_unb
            ss_chakra_time = _bo.ss_chakra_time
            ss_chakra_ecl_time = _bo.ss_chakra_ecl_time
            ss_chakra_norm_time = _bo.ss_chakra_norm_time
            ss_shock_rec_time = _bo.ss_shock_rec_time
            ss_mana_spend_ecl = _bo.ss_mana_spend_ecl
            ss_mana_spend_norm = _bo.ss_mana_spend_norm
            ss_ee_life_spend = _bo.ss_ee_life_spend
            ss_aps_sum = _bo.ss_aps_sum
            ss_aps_w = _bo.ss_aps_w
            ss_whisp_casts = int(_bo.ss_whisp_casts)
            ss_whisp_emp_attacks = _bo.ss_whisp_emp_attacks
            ss_whisp_emp_ee_triggers = _bo.ss_whisp_emp_ee_triggers
            ss_hr_triggers = _bo.ss_hr_triggers
            ss_leech[0] = _bo.ss_leech_0
            ss_leech[1] = _bo.ss_leech_1
            cum_dmg_from_0 = _bo.cum_dmg_from_0
            ttk_5m = None if _bo.ttk_5m < 0.0 else float(_bo.ttk_5m)
            ttk_22m = None if _bo.ttk_22m < 0.0 else float(_bo.ttk_22m)
            opener_ecl_dmg = _bo.opener_ecl_dmg
            opener_ecl_t = _bo.opener_ecl_t
            ecl_cycle_count = int(_bo.ecl_cycle_count)
            ail.ss_freezes = int(_bo.ail_ss_freezes)
            mana_ledger.total_leech_effective = _bo.ml_total_leech_effective
            _cpp_sustain_rep = _inv_accel.build_sustain_report(_bo, min_pool_pct_gate=5.0)
            t_now = sim_dur

    meta_energy = 0.0

    def _add_boss_meta_energy(
        n_h: int,
        tot_d: float,
        l_d: float,
        f_d_pre: float,
        p_cr: float,
        cr_ratio: float,
        can_sh: bool,
        can_ig: bool,
        did_player_freeze: bool,
        unb_on_now: bool,
        prev_flam: float,
    ) -> None:
        nonlocal meta_energy
        if _meta_mode_id == 0 or n_h <= 0 or tot_d <= 0.0:
            return
        ail_th = ail.ailment_threshold
        bp = float(boss_enemy_power)
        em = _meta_energy_mult
        if _meta_mode_id == 1:
            if did_player_freeze:
                meta_energy += 10.0 * bp * em
            dn = float(n_h)
            per_tot = tot_d / dn
            per_l = per_tot if unb_on_now else (l_d / dn if l_d > 0.0 else 0.0)
            if can_sh and per_l > 0.0 and ail_th > 0.0:
                p_sh_1 = min(1.0, sc._SHOCK_CHANCE_MULT * (per_l / ail_th) * ail.shock_chance_mult)
                meta_energy += (dn * p_sh_1) * bp * em
            per_f = per_tot if unb_on_now else (f_d_pre / dn if f_d_pre > 0.0 else 0.0)
            if can_ig and per_f > 0.0 and ail_th > 0.0:
                flam_1 = sc._IGNITE_CHANCE_MULT * (per_f / ail_th) * ail.ignite_chance_mult
                sum_p_ig = 0.0
                if flam_1 > 0.0:
                    cf = prev_flam
                    if cf >= 1.0:
                        sum_p_ig = dn
                    else:
                        for _ in range(n_h):
                            cf += flam_1
                            sum_p_ig += min(1.0, cf)
                ign_e = min(bp * (per_f * _meta_ignite_unmit_mult) / ail_th, bp)
                meta_energy += sum_p_ig * ign_e * em
        elif _meta_mode_id == 2 and p_cr > 0.0 and ail_th > 0.0:
            dn = float(n_h)
            per_cr = (tot_d / dn) * cr_ratio
            cr_e = min(bp * per_cr / ail_th, bp)
            meta_energy += (dn * p_cr) * cr_e * em

    strike_idx = 0
    while t_now < sim_dur - 1e-9:
        in_ss = t_now >= steady_start - 1e-9
        # Event-driven Eclipse trigger: ONLY when Glory reaches 100 AND Darkness > 0 (never a hardcoded constant timer!)
        if not in_ecl and glory_cur >= 100.0 - 1e-9 and dark_cur >= min(float(max_dark), 15.0) - 1e-9:
            if whisp_emp_per_cast > 0 and whisp_emp_charges <= 1e-9 and t_now >= next_whisp_ready - 1e-9:
                _ledger_advance(t_now)
                w_not_low = mana_ledger.cur > _mana_low_thresh
                if _ledger_spend(t_now, whisp_cost):
                    whisp_emp_charges = float(whisp_emp_per_cast) / whisp_charge_step
                    paid_casts["whispers"] += 1
                    mana_spend_by_skill["whispers"] += whisp_cost
                    w_dt = min(t_whisp_cast, sim_dur - t_now)
                    t_after_w = t_now + w_dt
                    _pause_cooldowns_if_stealth(w_dt)
                    next_whisp_ready = t_after_w + whisp_cd_s
                    _advance_shades(w_dt, False)
                    _advance_dark_and_glory(w_dt)
                    _advance_boss_dot_and_fb(t_now, w_dt, in_ss)
                    if in_ss:
                        ss_mana_spend_norm += whisp_cost
                        ss_time_norm += w_dt
                        ss_whisp_casts += 1
                        if w_not_low:
                            ss_chakra_time += w_dt
                            ss_chakra_norm_time += w_dt
                        if not _skip_uptimes:
                            if skip_diagnostics:
                                _ag, _bl = ail.integrate_combat_uptimes(t_now, t_after_w)
                                up_acc["agile_rec"] += _ag
                                up_acc["blind"] += _bl
                            else:
                                for uk, uv in ail.integrate_uptimes(t_now, t_after_w).items():
                                    up_acc[uk] += uv
                    if _has_mana_leech and in_ss:
                        _finish_leech_step(t_after_w, in_ecl)
                    t_now = t_after_w
                    if t_now >= sim_dur - 1e-9:
                        break
                    in_ss = t_now >= steady_start - 1e-9
                else:
                    failed_casts["whispers"] += 1
            _ledger_advance(t_now)
            e_not_low = mana_ledger.cur > _mana_low_thresh
            if _ledger_spend(t_now, ecl_cost):
                paid_casts["eclipse"] += 1
                mana_spend_by_skill["eclipse"] += ecl_cost
                e_dt = min(t_ecl_cast, sim_dur - t_now)
                t_after_e = t_now + e_dt
                _pause_cooldowns_if_stealth(e_dt)
                _advance_shades(e_dt, False)
                _advance_dark_and_glory(e_dt)
                _advance_boss_dot_and_fb(t_now, e_dt, in_ss)
                if in_ss:
                    ss_mana_spend_ecl += ecl_cost
                    ss_time_ecl += e_dt
                    if e_not_low:
                        ss_chakra_time += e_dt
                        ss_chakra_ecl_time += e_dt
                    if not _skip_uptimes:
                        if skip_diagnostics:
                            _ag, _bl = ail.integrate_combat_uptimes(t_now, t_after_e)
                            up_acc["agile_rec"] += _ag
                            up_acc["blind"] += _bl
                        else:
                            for uk, uv in ail.integrate_uptimes(t_now, t_after_e).items():
                                up_acc[uk] += uv
                if _has_mana_leech and in_ss:
                    _finish_leech_step(t_after_e, True)
                t_now = t_after_e
                if t_now >= sim_dur - 1e-9:
                    break
                in_ss = t_now >= steady_start - 1e-9
                in_ecl = True
                ecl_active_t = 0.0
                ecl_cycle_count += 1
                _retained_glory = (ecl_cycle_count * ecl_retain_pct_int) // 100 > (
                    (ecl_cycle_count - 1) * ecl_retain_pct_int
                ) // 100
                glory_cur = 40.0 if _retained_glory else 0.0
            else:
                failed_casts["eclipse"] += 1

        # Active Whispers recasting (`on_cooldown` mode, e.g. for `Rakiata's Flow` empowered inversion or high Chaos uptime)
        if (
            whisp_cast_mode == "on_cooldown"
            and whisp_emp_per_cast > 0
            and whisp_emp_charges <= 1e-9
            and t_now >= next_whisp_ready - 1e-9
        ):
            _ledger_advance(t_now)
            w_not_low = mana_ledger.cur > _mana_low_thresh
            if _ledger_spend(t_now, whisp_cost):
                whisp_emp_charges = float(whisp_emp_per_cast) / whisp_charge_step
                paid_casts["whispers"] += 1
                mana_spend_by_skill["whispers"] += whisp_cost
                w_dt = min(t_whisp_cast, sim_dur - t_now)
                t_after_w = t_now + w_dt
                _pause_cooldowns_if_stealth(w_dt)
                next_whisp_ready = t_after_w + whisp_cd_s
                _advance_shades(w_dt, in_ecl)
                _advance_dark_and_glory(w_dt)
                _advance_boss_dot_and_fb(t_now, w_dt, in_ss)
                if in_ss:
                    if in_ecl:
                        ss_mana_spend_ecl += whisp_cost
                        ss_time_ecl += w_dt
                    else:
                        ss_mana_spend_norm += whisp_cost
                        ss_time_norm += w_dt
                    ss_whisp_casts += 1
                    if w_not_low:
                        ss_chakra_time += w_dt
                        if in_ecl:
                            ss_chakra_ecl_time += w_dt
                        else:
                            ss_chakra_norm_time += w_dt
                    if not _skip_uptimes:
                        if skip_diagnostics:
                            _ag, _bl = ail.integrate_combat_uptimes(t_now, t_after_w)
                            up_acc["agile_rec"] += _ag
                            up_acc["blind"] += _bl
                        else:
                            for uk, uv in ail.integrate_uptimes(t_now, t_after_w).items():
                                up_acc[uk] += uv
                if _has_mana_leech and in_ss:
                    _finish_leech_step(t_after_w, in_ecl)
                t_now = t_after_w
                if t_now >= sim_dur - 1e-9:
                    break
                in_ss = t_now >= steady_start - 1e-9
            else:
                failed_casts["whispers"] += 1

        # Check Shroud cast during Recharge (P1-9, P1-10, P2 #9d: own 80% AS WITHOUT Shadow Assault support AS,
        # Conceal 120% cost + discrete +10 Darkness & Glory on Stealth entry, avoid burning Darkness right before 100 Glory!)
        if (
            not stealth_blocked_by_minion
            and not in_ecl
            and t_now >= next_shroud_t - 1e-9
            and (glory_cur < 75.0 or dark_cur >= float(max_dark) - 2.0)
        ):
            _ledger_advance(t_now)
            sh_not_low = mana_ledger.cur > _mana_low_thresh
            if _ledger_spend(t_now, shroud_cost):
                paid_casts["shroud"] += 1
                mana_spend_by_skill["shroud"] += shroud_cost
                sh_as_inc = (
                    inc_as_base
                    + (_as_not_low_mana if sh_not_low else 0.0)
                    + (20.0 if skill_bar_cfg["shroud_rapid_attacks"] else 0.0)
                )
                sh_aps = max(0.5, base_sa_aps * max(0.2, 1.0 + sh_as_inc * 0.01) * 0.80)
                sh_dt = min(1.0 / sh_aps, sim_dur - t_now)
                t_after_sh = t_now + sh_dt
                _pause_cooldowns_if_stealth(sh_dt)
                _advance_shades(sh_dt, False)
                _spawn_shade(shroud_shade_dur, t_after_sh, shroud_volatile_boss_hit)
                # Discrete Conceal +10 Darkness on Stealth entry (`Conceal.txt:10-13`) -> conservative actual gain feeds Glory!
                new_dark_sh = min(float(max_dark), dark_cur + 10.0)
                actual_dark_sh = max(0.0, new_dark_sh - dark_cur)
                dark_cur = new_dark_sh
                glory_cur = min(100.0, glory_cur + actual_dark_sh * glory_gen_mult)
                _advance_dark_and_glory(sh_dt)
                _advance_boss_dot_and_fb(t_now, sh_dt, in_ss)
                if in_ss:
                    ss_mana_spend_norm += shroud_cost
                    ss_time_norm += sh_dt
                    if sh_not_low:
                        ss_chakra_time += sh_dt
                        ss_chakra_norm_time += sh_dt
                    if not _skip_uptimes:
                        if skip_diagnostics:
                            _ag, _bl = ail.integrate_combat_uptimes(t_now, t_after_sh)
                            up_acc["agile_rec"] += _ag
                            up_acc["blind"] += _bl
                        else:
                            for uk, uv in ail.integrate_uptimes(t_now, t_after_sh).items():
                                up_acc[uk] += uv
                ail.on_shroud_cast(t_now, applies_blind=shroud_blinds, hits_target=shroud_in_hit_range)
                shroud_ambush_pending = True
                next_shroud_t = t_after_sh + shroud_cd
                if _has_mana_leech and in_ss:
                    _finish_leech_step(t_after_sh, False)
                t_now = t_after_sh
                if t_now >= sim_dur - 1e-9:
                    break
                in_ss = t_now >= steady_start - 1e-9
            else:
                failed_casts["shroud"] += 1

        # Despair curse refresh inside the real mana ledger & timeline (`Despair.txt:18,60-204`: 0.70s cast time).
        if use_despair_manual and despair_active_lv > 0 and t_now >= despair_expires_t - 1e-9:
            _ledger_advance(t_now)
            d_not_low = mana_ledger.cur > _mana_low_thresh
            if _ledger_spend(t_now, despair_cost):
                paid_casts["despair"] += 1
                mana_spend_by_skill["despair"] += despair_cost
                d_dt = min(despair_cast_dt, sim_dur - t_now)
                t_after_d = t_now + d_dt
                _pause_cooldowns_if_stealth(d_dt)
                _advance_shades(d_dt, in_ecl)
                _advance_dark_and_glory(d_dt)
                _advance_boss_dot_and_fb(t_now, d_dt, in_ss)
                despair_expires_t = t_after_d + DESPAIR_APPLY_DELAY_S + despair_dur_s
                if in_ss:
                    if in_ecl:
                        ss_mana_spend_ecl += despair_cost
                        ss_time_ecl += d_dt
                    else:
                        ss_mana_spend_norm += despair_cost
                        ss_time_norm += d_dt
                    if d_not_low:
                        ss_chakra_time += d_dt
                        if in_ecl:
                            ss_chakra_ecl_time += d_dt
                        else:
                            ss_chakra_norm_time += d_dt
                    if not _skip_uptimes:
                        if skip_diagnostics:
                            _ag, _bl = ail.integrate_combat_uptimes(t_now, t_after_d)
                            up_acc["agile_rec"] += _ag
                            up_acc["blind"] += _bl
                        else:
                            for uk, uv in ail.integrate_uptimes(t_now, t_after_d).items():
                                up_acc[uk] += uv
                if _has_mana_leech and in_ss:
                    _finish_leech_step(t_after_d, in_ecl)
                t_now = t_after_d
                if t_now >= sim_dur - 1e-9:
                    break
                in_ss = t_now >= steady_start - 1e-9
            else:
                failed_casts["despair"] += 1

        # Void Illusion (`Void_Illusion.txt:12`, Grasp of the Void 31116): dodge roll spawns a real Shade
        # (2s dur, 1 Life, 4s CD, 3 uses), subject to normal Shade limit and paused during Eclipse.
        if chayula_grasp_of_void and t_now >= _void_ill_next_t - 1e-9 and len(active_shades) < shades_total:
            _spawn_shade(999.0 if _inf_shades else 2.0, t_now, 0.0)
            _void_ill_next_t = t_now + max(6.0, _void_ill_cd)

        if _fidelio_on and t_now >= next_fidelio_t - 1e-9:
            if len(active_shades) < shades_total:
                _spawn_shade(999.0 if _inf_shades else shade_dur, t_now, 0.0)
            ail.on_shroud_cast(t_now, applies_blind=True, hits_target=True)
            next_fidelio_t = t_now + 2.5
        if _gloomform_blind_on:
            ail.on_shroud_cast(t_now, applies_blind=True, hits_target=True)

        # Dreamer's Wrath living-boss Decay detonation (`HeraldOfChayulaActivePlayer`, `other.lua:27643-27780`).
        if (
            ho_chayula_active
            and hoc_dmg_per_decay_boss > 0.0
            and boss_decay_cur > 1e-9
            and t_now >= next_wrath_t - 1e-9
        ):
            _ledger_advance(t_now)
            wr_not_low = mana_ledger.cur > _mana_low_thresh
            wr_as = max(0.2, 1.0 + (inc_as_base + (_as_not_low_mana if wr_not_low else 0.0)) * 0.01)
            wr_dt = min(0.50 / wr_as, sim_dur - t_now)
            _ail_prune(t_now)
            wr_tm, _, _ = _ail_taken_harness(t_now)
            if her_decl_active and t_now < her_decl_until - 1e-9:
                wr_tm += 0.10
            wr_em = 1.0
            if use_attrition:
                _at_s = (
                    min(attrition_max_pct, 0.5 * max(2.0, float(ttk_22m)))
                    if (in_ss and ttk_22m is not None)
                    else min(attrition_max_pct, max(0.0, t_now))
                )
                wr_em *= 1.0 + _at_s / 100.0
            wr_dmg = boss_decay_cur * hoc_dmg_per_decay_boss * wr_tm * wr_em
            if _ignite_dot_on and _toc_f > 0.0 and wr_dmg > 0.0:
                _ail_prune(t_now)
                _prev_flam_wr = ail._flam_sum
                _wr_pre_ch = wr_dmg / max(1e-9, wr_tm * _hoc_rm_boss)
                _ail_on_hit_pos(
                    t_now,
                    1,
                    wr_dmg,
                    0.0,
                    _toc_f * _wr_pre_ch,
                    0.0,
                    0.0,
                    _player_flags,
                    False,
                    in_ss,
                    0.0,
                    None,
                    False,
                )
                _push_ignite_dot(t_now, 1, _toc_f * _wr_pre_ch, 1.0, _prev_flam_wr)
            bv_d = _tick_boss_bv(wr_dt, in_ss, wr_tm, wr_em)
            if in_ss:
                ss_wrath_procs += 1
                ss_boss_decay_detonated += boss_decay_cur
            boss_decay_cur = 0.0
            next_wrath_t = t_now + wr_dt + _wrath_cycle_s
            _record_boss_extra_step(wr_dt, wr_dmg + bv_d, 0.0, bv_d, wr_dmg, 0.0, in_ss, 0.0, wr_not_low)
            if _ttk_22m_only and ttk_22m is not None:
                break
            continue

        # Perma-Eclipse Glory Battery OR Acolyte of Decay primary boss rotation (`chayula_decay_bv_wb`)
        _run_battery = (
            eff_boss_mode == "shadow_assault" and eff_use_wb_battery and not in_ecl and glory_cur < 100.0 - 1e-9
        )
        if eff_boss_mode == "chayula_decay_bv_wb" or _run_battery:
            _ledger_advance(t_now)
            ex_not_low = mana_ledger.cur > _mana_low_thresh
            _ail_prune(t_now)
            ex_tm, _, _ = _ail_taken_harness(t_now)
            if her_decl_active and t_now < her_decl_until - 1e-9:
                ex_tm += 0.10
            ex_em = 1.0
            if use_attrition:
                _at_s = (
                    min(attrition_max_pct, 0.5 * max(2.0, float(ttk_22m)))
                    if (in_ss and ttk_22m is not None)
                    else min(attrition_max_pct, max(0.0, t_now))
                )
                ex_em *= 1.0 + _at_s / 100.0
            if t_now >= boss_engulfed_until_t - 0.5:
                dt_s = min(_bon_boss_dt, sim_dur - t_now)
                paid_c = 0.0
                d_hit = 0.0
                if _ledger_spend(t_now, _bon_boss_cost):
                    paid_c = _bon_boss_cost
                    d_hit = _bon_boss_hit * ex_tm * ex_em
                    boss_engulfed_until_t = t_now + dt_s + 6.0
                    boss_engulfed_consumes_rem = 3
                    ail.on_shroud_cast(t_now, applies_blind=True, hits_target=True)
                    if ho_chayula_active and hoc_decay_per_hit > 0.0:
                        boss_decay_cur += hoc_decay_per_hit
                    if _sa_impales_per_hit > 0:
                        _push_boss_impales(t_now, _sa_impales_per_hit, _sa_impale_stored_1, 0, in_ss)
                    if d_hit > 0.0:
                        _ail_on_hit_pos(
                            t_now,
                            1,
                            d_hit,
                            d_hit * 0.35,
                            d_hit * 0.15,
                            d_hit * 0.35,
                            0.0,
                            _player_flags,
                            False,
                            in_ss,
                            0.5,
                            None,
                            False,
                        )
                bv_d = _tick_boss_bv(dt_s, in_ss, ex_tm, ex_em)
                _record_boss_extra_step(dt_s, d_hit + bv_d, d_hit, bv_d, 0.0, 0.0, in_ss, paid_c, ex_not_low)
                if _ttk_22m_only and ttk_22m is not None:
                    break
                continue
            elif (
                eff_boss_mode == "chayula_decay_bv_wb"
                and use_ethereal_knives
                and shroud_ambush_pending
                and len(impale_stacks) < 12
            ):
                dt_s = min(_ek_dt, sim_dur - t_now)
                paid_c = 0.0
                if _ledger_spend(t_now, _ek_cost):
                    paid_c = _ek_cost
                    _push_boss_impales(t_now, _ek_boss_hits, _ek_spectral_stored_1, 1, in_ss)
                    if ho_chayula_active and hoc_decay_per_hit > 0.0:
                        boss_decay_cur += float(_ek_boss_hits) * hoc_decay_per_hit
                bv_d = _tick_boss_bv(dt_s, in_ss, ex_tm, ex_em)
                _record_boss_extra_step(dt_s, bv_d, 0.0, bv_d, 0.0, 0.0, in_ss, paid_c, ex_not_low)
                if _ttk_22m_only and ttk_22m is not None:
                    break
                continue
            elif (
                eff_boss_mode == "chayula_decay_bv_wb"
                and len(impale_stacks) >= 2
                and bv_blades < 49.0
                and not (not in_ecl and glory_cur < 100.0 - 1e-9)
            ):
                dt_s = min(_bv_extract_dt, sim_dur - t_now)
                paid_c = 0.0
                d_ext = 0.0
                if _ledger_spend(t_now, _bv_extract_mana):
                    paid_c = _bv_extract_mana
                    imp_d, n_spec = _pop_boss_impales(2, ex_tm, ex_em)
                    d_ext = _bv_extract_hit * ex_tm * ex_em + imp_d
                    if bv_blades < 50.0:
                        add_b = min(1.0, 50.0 - bv_blades)
                        bv_blades += add_b
                        bv_dur_total = min(50.0 * _bv_max_hits_boss, bv_dur_total + add_b * _bv_max_hits_boss)
                        if n_spec > 0:
                            bv_spectral_blades = min(bv_blades, bv_spectral_blades + add_b)
                    bv_last_created_t = t_now
                    if ho_chayula_active and hoc_decay_per_hit > 0.0:
                        boss_decay_cur += hoc_decay_per_hit
                bv_d = _tick_boss_bv(dt_s, in_ss, ex_tm, ex_em)
                _record_boss_extra_step(dt_s, d_ext + bv_d, 0.0, d_ext + bv_d, 0.0, 0.0, in_ss, paid_c, ex_not_low)
                if _ttk_22m_only and ttk_22m is not None:
                    break
                continue
            else:
                dt_s = min(_wb_boss_dt, sim_dur - t_now)
                paid_c = 0.0
                d_wb = 0.0
                wb_amb = in_ecl or shroud_ambush_pending
                amb_m = 1.0
                if _ledger_spend(t_now, _wb_cost):
                    paid_c = _wb_cost
                    if not in_ecl and shroud_ambush_pending:
                        exp_d = dark_cur
                        dark_cur = 0.0
                        shroud_ambush_pending = False
                        if her_decl_active:
                            her_decl_until = t_now + 4.0
                        amb_m = 1.0 + 0.02 * (exp_d * dark_eff_factor) * dark_tort_dmg_scale
                    elif in_ecl:
                        amb_m = dark_more
                    wb_hits = _wb_boss_hits_amb if wb_amb else _wb_boss_hits_norm
                    d_wb = float(wb_hits) * _wb_hit_boss_1 * amb_m * ex_tm * ex_em
                    _push_boss_impales(t_now, wb_hits * _wb_impales_per_hit, _wb_impale_stored_1, 0, in_ss)
                    if ho_chayula_active and hoc_decay_per_hit > 0.0:
                        boss_decay_cur += float(wb_hits) * hoc_decay_per_hit
                    if d_wb > 0.0:
                        _ail_on_hit_pos(
                            t_now,
                            wb_hits,
                            d_wb,
                            d_wb * 0.35,
                            d_wb * 0.15,
                            d_wb * 0.35,
                            0.0,
                            _player_flags,
                            False,
                            in_ss,
                            0.5,
                            None,
                            False,
                        )
                bv_d = _tick_boss_bv(dt_s, in_ss, ex_tm, ex_em)
                _record_boss_extra_step(dt_s, d_wb + bv_d, d_wb, bv_d, 0.0, 0.0, in_ss, paid_c, ex_not_low)
                if _ttk_22m_only and ttk_22m is not None:
                    break
                continue

        if (
            eff_boss_mode == "shadow_assault"
            and use_shadow_extraction
            and boss_engulfed_consumes_rem > 0
            and t_now < boss_engulfed_until_t - 1e-9
            and len(active_shades) < shades_total
        ):
            _ledger_advance(t_now)
            se_not_low = mana_ledger.cur > _mana_low_thresh
            dt_s = min(_se_dt, sim_dur - t_now)
            if _ledger_spend(t_now, _se_cost):
                boss_engulfed_consumes_rem -= 1
                se_d = _se_spin_hit + _se_backstab_hit + _se_grasp_hit
                _spawn_shade(999.0 if _inf_shades else shade_dur, t_now + dt_s, 0.0)
                if in_ecl:
                    dark_cur = min(float(max_dark), dark_cur + 3.0 * 0.20)
                else:
                    dark_cur = min(float(max_dark), dark_cur + 3.0)
                    glory_cur = min(100.0, glory_cur + 3.0 * glory_gen_mult)
                if ho_chayula_active and hoc_decay_per_hit > 0.0:
                    boss_decay_cur += 5.0 * hoc_decay_per_hit
                bv_d = _tick_boss_bv(dt_s, in_ss, 1.0, 1.0)
                _record_boss_extra_step(dt_s, se_d + bv_d, 0.0, bv_d, 0.0, se_d, in_ss, _se_cost, se_not_low)
                if _ttk_22m_only and ttk_22m is not None:
                    break
                continue

        # Check Unbound Avatar activation synced with Eclipse & obeying real 12s/CDR cooldown (`Unbound_Avatar.txt:78-79`)!
        if (
            use_unbound
            and in_ecl
            and t_now >= unb_active_until - 1e-9
            and t_now >= unb_cd_ready_t - 1e-9
            and ail.unb_fury >= 100.0 - 1e-9
        ):
            ail.unb_fury = 0.0
            unb_active_until = t_now + unb_dur
            unb_cd_ready_t = t_now + unb_cd_s
            paid_casts["unbound_avatar"] += 1
        unb_on = use_unbound and t_now < unb_active_until - 1e-9

        # Determine Shadow Assault combo step via shared `sa_combo_step` (P0-4: Player Ambush = Player Final Strike 110% AS)
        dark_tort_amb = bool(has_dark_torture and not in_ecl and not shroud_ambush_pending and dark_cur >= 30.0 - 1e-9)
        is_amb = in_ecl or shroud_ambush_pending or dark_tort_amb
        is_final_strike, n_player_hits, next_combo_step = sa_combo_step(
            strike_idx, is_ambush=is_amb, has_crescendo2=has_crescendo2
        )

        # Dynamic Chakra of Thought (>35% Mana) & Player Shadow Assault 110% base AS (+25% Crescendo II non-Final, 0.90x Heavy Swing)
        # Note: `Stealth.txt` ("you have no Presence") disables `attack_speed_boss` (Rare/Unique in Presence) while in Shroud Stealth!
        _ledger_advance(t_now)
        not_low_mana = mana_ledger.cur > _mana_low_thresh
        cresc_as_inc = 25.0 if (has_crescendo2 and not is_final_strike) else 0.0
        stealth_pres_pen = agg.get("attack_speed_boss", 0.0) if shroud_ambush_pending else 0.0
        cur_as_inc = _inc_as_base_sup - stealth_pres_pen + (_as_not_low_mana if not_low_mana else 0.0) + cresc_as_inc
        as_mult = max(0.2, 1.0 + cur_as_inc * 0.01) * sa_as_more_mult
        cur_aps = max(0.5, base_sa_aps * as_mult * 1.10)
        # Shade Dash real 90% attack speed (`Shadow_Assault.txt:40-43`, `act_int.lua:30335`)
        shade_dash_as_mult = (
            max(0.2, 1.0 + (_inc_as_base_sup - stealth_pres_pen + (_as_not_low_mana if not_low_mana else 0.0)) * 0.01)
            * sa_as_more_mult
        )
        shade_dash_dt = 1.0 / max(0.5, base_sa_aps * shade_dash_as_mult * 0.90)
        inv_aps = 1.0 / cur_aps
        rem_sim = sim_dur - t_now
        dt_step = min(rem_sim, inv_aps)

        # P0-3: Strictly enforce Shadow Assault Mana payment! If unaffordable, emit ZERO damage/ailments/triggers!
        if not _ledger_spend(t_now, sa_cost):
            failed_casts["shadow_assault"] += 1
            strike_idx = 0
            t_next = t_now + dt_step
            _pause_cooldowns_if_stealth(dt_step)
            _advance_shades(dt_step, in_ecl)
            _advance_dark_and_glory(dt_step)
            _advance_boss_dot_and_fb(t_now, dt_step, in_ss)
            if in_ss:
                if in_ecl:
                    ss_time_ecl += dt_step
                else:
                    ss_time_norm += dt_step
                if unb_on:
                    ss_time_unb += dt_step
                ss_aps_sum += cur_aps * dt_step
                ss_aps_w += dt_step
                if not _skip_uptimes:
                    if skip_diagnostics:
                        _ag, _bl = ail.integrate_combat_uptimes(t_now, t_next)
                        up_acc["agile_rec"] += _ag
                        up_acc["blind"] += _bl
                    else:
                        for uk, uv in ail.integrate_uptimes(t_now, t_next).items():
                            up_acc[uk] += uv
            if _has_mana_leech and in_ss:
                _finish_leech_step(t_next, in_ecl)
            t_now = t_next
            continue

        paid_casts["shadow_assault"] += 1
        mana_spend_by_skill["shadow_assault"] += sa_cost
        if in_ss:
            if in_ecl:
                ss_mana_spend_ecl += sa_cost
            else:
                ss_mana_spend_norm += sa_cost

        # Part B #2: Real Ambush Darkness expenditure from shared `dark_cur` pool (`Ambushing.txt:15`, `Eclipse.txt:17`)!
        # - During Eclipse: counts as expending max_dark WITHOUT emptying `dark_cur`.
        # - Shroud Ambush: CONSUMES and empties `dark_cur` (scales damage by actual expended Darkness!) & exits Stealth.
        # - Dark Torture: consumes 30 Darkness from the exact same shared `dark_cur` pool.
        amb_dark_ratio = 1.0
        if not in_ecl and shroud_ambush_pending:
            expended_dark = dark_cur
            dark_cur = 0.0
            shroud_ambush_pending = False
            if her_decl_active:
                her_decl_until = t_now + 4.0
            actual_dark_more = 1.0 + 0.02 * (expended_dark * dark_eff_factor) * dark_tort_dmg_scale
            amb_dark_ratio = actual_dark_more / max(1e-9, dark_more)
        elif dark_tort_amb:
            expended_dark = min(30.0, dark_cur)
            dark_cur = max(0.0, dark_cur - 30.0)
            actual_dark_more = 1.0 + 0.02 * (expended_dark * dark_eff_factor) * dark_tort_dmg_scale
            amb_dark_ratio = actual_dark_more / max(1e-9, dark_more)
        strike_idx = next_combo_step

        # Dynamic conditional damage multipliers at t_now (P1-11: Harness 20% generic inc_add; Her Declaration 4s +10% taken!)
        _ail_prune(t_now)
        taken_m, h_generic_add, exp_ail_cnt = _ail_taken_harness(t_now)
        if her_decl_active and t_now < her_decl_until - 1e-9:
            taken_m += 0.10
        cold_t_add = ail.cold_taken_add(t_now) if _need_cold_taken else 0.0
        is_fully_broken_now = t_now < fb_until_t - 1e-9
        cur_ab_frac = (
            1.0 if is_fully_broken_now else (ab_frac if (ab_frac > 0.0 and t_now < ab_until_t - 1e-9) else 0.0)
        )
        fb_phys_add = mech.FULLY_BROKEN_ARMOUR_PHYS_TAKEN_INC if is_fully_broken_now else 0.0
        fb_cl_add = mech.FULLY_BROKEN_ARMOUR_PHYS_TAKEN_INC if (is_fully_broken_now and fb_ele_cl) else 0.0
        if fb_cl_add != 0.0:
            cold_t_add += fb_cl_add
        light_t_add = fb_cl_add
        fire_t_add = (0.05 * _cur_wither_stacks) if _ring_blackflame_on else 0.0
        cond_inc_add = _cond_inc_static + h_generic_add
        if _w_crit8 != 0.0:
            cond_inc_add += ail.p_crit_8s(t_now) * _w_crit8
        if _w_ail != 0.0:
            cond_inc_add += ail.p_any_ailment(t_now) * _w_ail
        p_blind_now = ail.blind_probs(t_now)[0]
        if _w_blind != 0.0:
            cond_inc_add += p_blind_now * _w_blind
        cond_ele_add = 0.0
        if _need_echoing:
            p_ch_r, p_sh_r, p_ig_r = ail.echoing_probs(t_now)
            cond_ele_add += p_ch_r * _w_ech_ch + p_sh_r * _w_ech_sh + p_ig_r * _w_ech_ig
        ice_bite_on = t_now < ail.ice_bite_until_t - 1e-9
        is_boss_frozen = t_now < ail.freeze_until_t - 1e-9

        # Attrition ramp (+1% more Hit dmg/sec vs rare/unique up to 56/58/59%):
        extra_more_now = 1.0
        if use_attrition:
            if in_ss and ttk_22m is not None:
                attr_stacks = min(attrition_max_pct, 0.5 * max(2.0, float(ttk_22m)))
            else:
                attr_stacks = min(attrition_max_pct, max(0.0, t_now))
            extra_more_now *= 1.0 + attr_stacks / 100.0
        # SA-only Elemental Confluence MUST NOT leak to triggered Elemental Expression!
        sa_confl_mult = (1.0 + 0.05 * exp_ail_cnt) if (_sa_ele_confl and exp_ail_cnt > 0.0) else 1.0
        # Blind (-20% enemy evasion) increases effective hit chance during boss Blind windows!
        blind_acc_mult = 1.0 + p_blind_now * (_blind_hit_ratio - 1.0)
        _vol_dyn_m = taken_m * extra_more_now * blind_acc_mult
        exec2_m = (
            _sa_execute2_ss_mult
            if in_ss
            else (1.50 if (_sa_execute2 and cum_dmg_from_0 >= 0.65 * mech.SCENARIO_HP_UBER) else 1.0)
        )
        exec3_m = (
            _sa_execute3_ss_mult
            if in_ss
            else (
                _sa_execute3_player_mult
                * (1.30 if (_sa_execute3 and cum_dmg_from_0 >= 0.65 * mech.SCENARIO_HP_UBER) else 1.0)
            )
        )
        _is_boss_ll = cum_dmg_from_0 >= 0.65 * mech.SCENARIO_HP_UBER
        _ll_pass_m = (
            (_ll_hit_ss_mult * _ll_crit_ss_mult) if in_ss else ((_ll_hit_m * _ll_crit_m) if _is_boss_ll else 1.0)
        )
        extra_more_eff = extra_more_now * sa_confl_mult * blind_acc_mult * exec2_m * exec3_m * _ll_pass_m

        # P2 #9c: Attrition Unique Culling Strike is 5% remaining HP (95% dealt) checked BEFORE hit damage (`Keywords.txt:214-217`)!
        if use_attrition and t_now >= attrition_cull_s:
            if ttk_5m is None and cum_dmg_from_0 >= mech.SCENARIO_HP_ARBITER_T3 * 0.95:
                ttk_5m = round(t_now, 2)
            if ttk_22m is None and cum_dmg_from_0 >= mech.SCENARIO_HP_UBER * 0.95:
                ttk_22m = round(t_now, 2)
                if _ttk_22m_only:
                    break

        # Whispers of the Damned empowers 1 attack per charge (`Tireless` -> expected `emp_per_cast / 0.75` attacks!).
        # Ancestral Crescendo makes EVERY player Final Strike Ancestrally Boosted -> Empowered (`CalcOffence.lua:3886`)!
        is_anc_boost_now = bool(has_anc_crescendo and is_final_strike)
        emp_prob = min(1.0, max(0.0, whisp_emp_charges))
        if emp_prob > 1e-9:
            whisp_emp_charges = max(0.0, whisp_emp_charges - 1.0)
            if in_ss:
                ss_whisp_emp_attacks += emp_prob
        if emp_prob >= 1.0 - 1e-9:
            p1_tot, p1_c, p1_f, p1_l, p1_phys, p_crit, p1_ch, p1_f_pre = _compute_sa_hit_pos(
                is_amb,
                False,
                unb_on,
                ice_bite_on,
                cond_inc_add,
                cond_ele_add,
                taken_m,
                cold_t_add,
                0.50,
                True,
                False,
                is_boss_frozen,
                extra_more_eff * amb_dark_ratio,
                is_anc_boost_now,
                light_t_add,
                fire_t_add,
                fb_phys_add,
                cur_ab_frac,
            )
        elif emp_prob <= 1e-9:
            p1_tot, p1_c, p1_f, p1_l, p1_phys, p_crit, p1_ch, p1_f_pre = _compute_sa_hit_pos(
                is_amb,
                False,
                unb_on,
                ice_bite_on,
                cond_inc_add,
                cond_ele_add,
                taken_m,
                cold_t_add,
                0.50,
                False,
                False,
                is_boss_frozen,
                extra_more_eff * amb_dark_ratio,
                is_anc_boost_now,
                light_t_add,
                fire_t_add,
                fb_phys_add,
                cur_ab_frac,
            )
        else:
            e_t, e_c, e_f, e_l, e_p, e_pc, e_ch, e_fp = _compute_sa_hit_pos(
                is_amb,
                False,
                unb_on,
                ice_bite_on,
                cond_inc_add,
                cond_ele_add,
                taken_m,
                cold_t_add,
                0.50,
                True,
                False,
                is_boss_frozen,
                extra_more_eff * amb_dark_ratio,
                is_anc_boost_now,
                light_t_add,
                fire_t_add,
                fb_phys_add,
                cur_ab_frac,
            )
            n_t, n_c, n_f, n_l, n_p, n_pc, n_ch, n_fp = _compute_sa_hit_pos(
                is_amb,
                False,
                unb_on,
                ice_bite_on,
                cond_inc_add,
                cond_ele_add,
                taken_m,
                cold_t_add,
                0.50,
                False,
                False,
                is_boss_frozen,
                extra_more_eff * amb_dark_ratio,
                is_anc_boost_now,
                light_t_add,
                fire_t_add,
                fb_phys_add,
                cur_ab_frac,
            )
            w_n = 1.0 - emp_prob
            p1_tot = emp_prob * e_t + w_n * n_t
            p1_c = emp_prob * e_c + w_n * n_c
            p1_f = emp_prob * e_f + w_n * n_f
            p1_l = emp_prob * e_l + w_n * n_l
            p1_phys = emp_prob * e_p + w_n * n_p
            p_crit = emp_prob * e_pc + w_n * n_pc
            p1_ch = emp_prob * e_ch + w_n * n_ch
            p1_f_pre = emp_prob * e_fp + w_n * n_fp
        p_tot, p_c, _p_f, p_l, _p_phys, p_ch, p_f_pre = (
            n_player_hits * p1_tot,
            n_player_hits * p1_c,
            n_player_hits * p1_f,
            n_player_hits * p1_l,
            n_player_hits * p1_phys,
            n_player_hits * p1_ch,
            n_player_hits * p1_f_pre,
        )

        # Update 4.0s recent-crit probability window for Grim Bargain (`Grim_Bargain.txt:15-19`)!
        eff_hit_now = min(1.0, hit_chance * blind_acc_mult)
        p_hit_and_crit = eff_hit_now * p_crit
        p_no_crit_swing = (1.0 - p_hit_and_crit) ** n_player_hits
        p_any_crit_swing = 1.0 - p_no_crit_swing
        recent_no_crit.append((t_now, p_no_crit_swing))
        if _hr_active:
            _hr_dt = max(0.0, t_now - _hr_last_t)
            if _hr_dt > 0.0:
                _hr_charges = min(_hr_max_uses, _hr_charges + _hr_dt / _hr_cd_s)
                _hr_last_t = t_now
            _hr_trig = min(_hr_charges, float(n_player_hits) * p_hit_and_crit)
            _hr_charges -= _hr_trig
            if in_ss:
                ss_hr_triggers += _hr_trig

        # Part B #1 (P0): Every Final Strike spawns 1 new Shade AND triggers Shade Dash ONLY on Shades whose
        # per-Shade `ready_at` timestamp has completed their 90%-speed Shade Dash (`Shadow_Assault.txt:40-43`)!
        if is_final_strike and not eff_hollow_form:
            _spawn_shade(shade_dur, t_now, sa_volatile_boss_hit)
            n_shades_act = 0
            for sh_entry in active_shades:
                if sh_entry[1] <= t_now + 1e-9:
                    n_shades_act += 1
                    sh_entry[1] = t_now + shade_dash_dt
        else:
            n_shades_act = 0
        if n_shades_act > 0:
            s1_tot, s1_c, s1_f, s1_l, _s1_phys, _, s1_ch, s1_f_pre = _compute_sa_hit_pos(
                False,
                True,
                unb_on,
                ice_bite_on,
                cond_inc_add,
                cond_ele_add,
                taken_m,
                cold_t_add,
                0.50,
                False,
                False,
                is_boss_frozen,
                extra_more_eff,
                False,
                light_t_add,
                fire_t_add,
                fb_phys_add,
                cur_ab_frac,
            )
            n_shade_hits = 2 * n_shades_act
            shades_tot = n_shade_hits * s1_tot
            s_c, _s_f, s_l, s_ch, s_f_pre = (
                n_shade_hits * s1_c,
                n_shade_hits * s1_f,
                n_shade_hits * s1_l,
                n_shade_hits * s1_ch,
                n_shade_hits * s1_f_pre,
            )
        else:
            n_shade_hits = 0
            shades_tot = s_c = s_l = s_ch = s_f_pre = 0.0

        # Feed player & Shade hits into AilmentTracker (pre-mitigation Fire `p_f_pre`/`s_f_pre` for Flammability!) & per-hit Mana Leech
        if n_player_hits > 0 and p_tot > 0.0:
            _prev_frz = ail.freeze_count
            _prev_flam = 0.0
            if _meta_mode_id == 1 or _ignite_dot_on:
                ail._prune(t_now)
                _prev_flam = ail._flam_sum
            _p_ch_pre = (p_ch / max(1e-9, taken_m * _rm_ch_boss_dot)) if (_ignite_dot_on and _toc_f > 0.0) else p_ch
            _ail_on_hit_pos(
                t_now,
                n_player_hits,
                p_tot,
                p_c + _toc_c * p_ch,
                p_f_pre + _toc_f * _p_ch_pre,
                p_l + _toc_l * p_ch,
                0.0,
                _player_flags,
                unb_on,
                in_ss,
                p_crit,
                None,
                False,
            )
            if _sa_tul_stillness and not unb_on and p_ch > 0.0:
                _ail_on_hit_pos(
                    t_now, n_player_hits, p_ch, p_ch, 0.0, 0.0, 0.0, _tul_freeze_flags, False, in_ss, 0.0, None, False
                )
            if _sa_breachlords_rift and ail.freeze_count > _prev_frz:
                _on_rift_proc(t_now, in_ss)
            if _ignite_dot_on and _sa_can_ailment and eff_hit_now > 1e-9:
                _p1_ch_pre = (p1_ch / max(1e-9, taken_m * _rm_ch_boss_dot)) if _toc_f > 0.0 else 0.0
                _p1_contrib_landed = (p1_f_pre + _toc_f * _p1_ch_pre) / eff_hit_now
                if _p1_contrib_landed > 0.0:
                    _push_ignite_dot(t_now, n_player_hits, _p1_contrib_landed, eff_hit_now, _prev_flam)
            if _meta_mode_id != 0:
                _did_frz = (ail.freeze_count > _prev_frz) and ail.frozen_by_player
                _cr_rat = _meta_coc_crit_ratio_amb if is_amb else _meta_coc_crit_ratio_norm
                _add_boss_meta_energy(
                    n_player_hits,
                    p_tot,
                    p_l + _toc_l * p_ch,
                    p_f_pre + _toc_f * _p_ch_pre,
                    eff_hit_now * p_crit,
                    _cr_rat,
                    _sa_can_ailment,
                    _sa_can_ailment,
                    _did_frz,
                    unb_on,
                    _prev_flam,
                )
        if n_shade_hits > 0 and shades_tot > 0.0:
            _prev_frz_sh = ail.freeze_count
            _prev_flam_sh = 0.0
            if _ignite_dot_on:
                ail._prune(t_now)
                _prev_flam_sh = ail._flam_sum
            _s_ch_pre = (s_ch / max(1e-9, taken_m * _rm_ch_boss_dot)) if (_ignite_dot_on and _toc_f > 0.0) else s_ch
            _ail_on_hit_pos(
                t_now,
                n_shade_hits,
                shades_tot,
                s_c + _toc_c * s_ch,
                s_f_pre + _toc_f * _s_ch_pre,
                s_l + _toc_l * s_ch,
                0.0,
                _shade_flags,
                unb_on,
                in_ss,
                0.0,
                None,
                False,
            )
            if _sa_tul_stillness and not unb_on and s_ch > 0.0:
                _ail_on_hit_pos(
                    t_now,
                    n_shade_hits,
                    s_ch,
                    s_ch,
                    0.0,
                    0.0,
                    0.0,
                    _tul_shade_freeze_flags,
                    False,
                    in_ss,
                    0.0,
                    None,
                    False,
                )
            if _sa_breachlords_rift and ail.freeze_count > _prev_frz_sh:
                _on_rift_proc(t_now, in_ss)
            if _ignite_dot_on and _sa_can_ailment and eff_hit_now > 1e-9:
                _s1_ch_pre = (_s_ch_pre / float(n_shade_hits)) if _toc_f > 0.0 else 0.0
                _s1_contrib_landed = ((s_f_pre / float(n_shade_hits)) + _toc_f * _s1_ch_pre) / eff_hit_now
                if _s1_contrib_landed > 0.0:
                    _push_ignite_dot(t_now, n_shade_hits, _s1_contrib_landed, eff_hit_now, _prev_flam_sh)
        # Per-hit Mana Leech: Physical by default, OR Elemental instead of Physical with `Oisin's Oath`
        # (+ Chaos with `Sap of Nightmares` 25781). Zero free leech: strictly requires `leech_frac > 0.0`!
        _leech_base_1 = (p1_f + p1_c + p1_l) if _sa_oisins_oath else p1_phys
        _leech_elig_1 = _leech_base_1 + (p1_ch if chayula_sap_of_nightmares else 0.0)
        if _has_mana_leech and _leech_elig_1 > 0.0 and eff_hit_now > 1e-9:
            landed_tot_1 = p1_tot / eff_hit_now
            landed_elig_1 = _leech_elig_1 / eff_hit_now
            eff_lp = leech_frac * eff_hit_now
            for _ in range(n_player_hits):
                instant_gain, _ = mana_ledger.on_hit(
                    t_now,
                    total_hit=landed_tot_1,
                    eligible_hit=landed_elig_1,
                    leech_pct_override=eff_lp,
                )
                if in_ss:
                    ss_leech[int(in_ecl)] += instant_gain

        # Elemental Expression trigger on player Melee Crit off cooldown (`CalcOffence.lua:4059-4061`):
        # P2 #9a: Verify full `ee_cost` affordability BEFORE firing or consuming EE cooldown (no fractional spend when OOM!)
        ee_step_dmg = 0.0
        if use_ee and p_any_crit_swing > 0.0:
            _ledger_advance(t_now)
            if ee_cost <= 0.0 or mana_ledger.cur >= ee_cost - 1e-9:
                p_ee_trig = step_ee_cooldown_prob(ee_cd_events, t_now, ee_cd_s, p_any_crit_swing)
                if p_ee_trig > 0.0:
                    ee_paid = True
                    if ee_cost > 0.0:
                        ee_paid = _ledger_spend(t_now, p_ee_trig * ee_cost)
                        if ee_paid:
                            mana_spend_by_skill["elemental_expression"] += p_ee_trig * ee_cost
                            if in_ss:
                                if in_ecl:
                                    ss_mana_spend_ecl += p_ee_trig * ee_cost
                                else:
                                    ss_mana_spend_norm += p_ee_trig * ee_cost
                    if ee_paid:
                        paid_casts["elemental_expression"] += 1
                        # `Version_1.0.0c.txt:65`: Whispers empowers triggered attacks (`Elemental_Expression.txt:42-43` is Attack+Trigger).
                        ee_emp_prob = min(1.0, max(0.0, whisp_emp_charges))
                        if ee_emp_prob > 1e-9 and p_ee_trig > 1e-9:
                            ee_emp_consume = min(whisp_emp_charges, p_ee_trig * ee_emp_prob)
                            whisp_emp_charges = max(0.0, whisp_emp_charges - ee_emp_consume)
                            if in_ss:
                                ss_whisp_emp_attacks += ee_emp_consume
                                ss_whisp_emp_ee_triggers += ee_emp_consume
                        if ee_emp_prob >= 1.0 - 1e-9:
                            ee_tot, ee_c, _ee_f, ee_l, ee_pc, ee_f_pre = _compute_ee_trigger_hit(
                                unb_on=unb_on,
                                cond_inc_add=cond_inc_add,
                                cond_ele_add=cond_ele_add,
                                taken_mult=taken_m,
                                cold_taken_add=cold_t_add,
                                whisp_empowered=True,
                                light_taken_add=light_t_add,
                                fire_taken_add=fire_t_add,
                                phys_taken_add=fb_phys_add,
                                armour_broken_frac=cur_ab_frac,
                            )
                        elif ee_emp_prob <= 1e-9:
                            ee_tot, ee_c, _ee_f, ee_l, ee_pc, ee_f_pre = _compute_ee_trigger_hit(
                                unb_on=unb_on,
                                cond_inc_add=cond_inc_add,
                                cond_ele_add=cond_ele_add,
                                taken_mult=taken_m,
                                cold_taken_add=cold_t_add,
                                whisp_empowered=False,
                                light_taken_add=light_t_add,
                                fire_taken_add=fire_t_add,
                                phys_taken_add=fb_phys_add,
                                armour_broken_frac=cur_ab_frac,
                            )
                        else:
                            _e0 = _compute_ee_trigger_hit(
                                unb_on=unb_on,
                                cond_inc_add=cond_inc_add,
                                cond_ele_add=cond_ele_add,
                                taken_mult=taken_m,
                                cold_taken_add=cold_t_add,
                                whisp_empowered=False,
                                light_taken_add=light_t_add,
                                fire_taken_add=fire_t_add,
                                phys_taken_add=fb_phys_add,
                                armour_broken_frac=cur_ab_frac,
                            )
                            _e1 = _compute_ee_trigger_hit(
                                unb_on=unb_on,
                                cond_inc_add=cond_inc_add,
                                cond_ele_add=cond_ele_add,
                                taken_mult=taken_m,
                                cold_taken_add=cold_t_add,
                                whisp_empowered=True,
                                light_taken_add=light_t_add,
                                fire_taken_add=fire_t_add,
                                phys_taken_add=fb_phys_add,
                                armour_broken_frac=cur_ab_frac,
                            )
                            _ew0 = 1.0 - ee_emp_prob
                            ee_tot = _ew0 * _e0[0] + ee_emp_prob * _e1[0]
                            ee_c = _ew0 * _e0[1] + ee_emp_prob * _e1[1]
                            _ee_f = _ew0 * _e0[2] + ee_emp_prob * _e1[2]
                            ee_l = _ew0 * _e0[3] + ee_emp_prob * _e1[3]
                            ee_pc = _ew0 * _e0[4] + ee_emp_prob * _e1[4]
                            ee_f_pre = _ew0 * _e0[5] + ee_emp_prob * _e1[5]
                        ee_more_eff = extra_more_now * blind_acc_mult
                        ee_step_dmg = p_ee_trig * ee_tot * ee_more_eff
                        if ee_life_cost > 0.0 and in_ss:
                            ss_ee_life_spend += p_ee_trig * ee_life_cost
                        if not _ee_no_ailments:
                            _ec_d = p_ee_trig * ee_c * ee_more_eff
                            _ef_d = p_ee_trig * ee_f_pre * ee_more_eff
                            _el_d = p_ee_trig * ee_l * ee_more_eff
                            _prev_frz_ee = ail.freeze_count
                            _prev_flam_ee = 0.0
                            if _meta_mode_id == 1:
                                ail._prune(t_now)
                                _prev_flam_ee = ail._flam_sum
                            ail.on_elemental_expression_hit(
                                t_now,
                                cold_dmg=_ec_d,
                                fire_dmg=_ef_d,
                                light_dmg=_el_d,
                                unb_on=unb_on,
                                in_steady=in_ss,
                                p_hit_crit=p_ee_trig * ee_pc,
                            )
                            if _meta_mode_id == 1:
                                _etot_d = max(0.0, _ec_d) + max(0.0, _ef_d) + max(0.0, _el_d)
                                _did_frz_ee = (ail.freeze_count > _prev_frz_ee) and ail.frozen_by_player
                                _add_boss_meta_energy(
                                    1, _etot_d, _el_d, _ef_d, 0.0, 1.0, True, True, _did_frz_ee, unb_on, _prev_flam_ee
                                )
                    else:
                        failed_casts["elemental_expression"] += 1
            else:
                failed_casts["elemental_expression"] += 1
                mana_ledger.oom_events += 1
                mana_ledger.min_pool = min(mana_ledger.min_pool, mana_ledger.cur)

        meta_step_dmg = 0.0
        if _meta_mode_id != 0 and meta_energy >= 240.0 - 1e-9 and _meta_comet_boss_hit > 0.0:
            _ledger_advance(t_now)
            if meta_comet_single_cost <= 0.0 or mana_ledger.cur >= meta_comet_single_cost - 1e-9:
                _mc_paid = True
                if meta_comet_single_cost > 0.0:
                    _mc_paid = _ledger_spend(t_now, meta_comet_single_cost)
                    if _mc_paid:
                        mana_spend_by_skill["meta_comet"] += meta_comet_single_cost
                        if in_ss:
                            if in_ecl:
                                ss_mana_spend_ecl += meta_comet_single_cost
                            else:
                                ss_mana_spend_norm += meta_comet_single_cost
                if _mc_paid:
                    meta_energy = 0.0
                    paid_casts["meta_comet"] += 1
                    meta_step_dmg = _meta_comet_boss_hit * extra_more_now
                    if in_ss:
                        ss_meta_comet_triggers += 1
                        ss_dmg_meta_comet += meta_step_dmg
                else:
                    failed_casts["meta_comet"] += 1
                    meta_energy = 240.0
            else:
                failed_casts["meta_comet"] += 1
                mana_ledger.oom_events += 1
                mana_ledger.min_pool = min(mana_ledger.min_pool, mana_ledger.cur)
                meta_energy = 240.0

        step_dmg = p_tot + shades_tot + ee_step_dmg + meta_step_dmg
        if ho_chayula_active and hoc_decay_per_hit > 0.0:
            boss_decay_cur += float(n_player_hits + n_shade_hits) * hoc_decay_per_hit
        if impale_stacks:
            _imp_d_sa, _ = _pop_boss_impales(n_player_hits, taken_m, extra_more_now)
            p_tot += _imp_d_sa
            step_dmg += _imp_d_sa
        if _sa_impales_per_hit > 0:
            _push_boss_impales(t_now, n_player_hits * _sa_impales_per_hit, _sa_impale_stored_1, 0, in_ss)
        if eff_use_blade_vortex:
            bv_d_sa = _tick_boss_bv(dt_step, in_ss, taken_m, extra_more_now)
            p_tot += bv_d_sa
            step_dmg += bv_d_sa
            if in_ss:
                ss_dmg_bv += bv_d_sa
        cum_dmg_from_0 += step_dmg
        if ttk_5m is None and cum_dmg_from_0 >= mech.SCENARIO_HP_ARBITER_T3:
            ttk_5m = round(t_now + dt_step, 2)
        if ttk_22m is None and cum_dmg_from_0 >= mech.SCENARIO_HP_UBER:
            ttk_22m = round(t_now + dt_step, 2)
            if _ttk_22m_only:
                break
        if not empty_start and in_ecl and ecl_cycle_count == 1:
            opener_ecl_dmg += step_dmg
            opener_ecl_t += dt_step

        t_next = t_now + dt_step
        _advance_shades(dt_step, in_ecl)
        _advance_dark_and_glory(dt_step)
        _advance_boss_dot_and_fb(t_now, dt_step, in_ss)
        if _ttk_22m_only and ttk_22m is not None:
            break
        if in_ss:
            ss_dmg_tot += step_dmg
            ss_dmg_player += p_tot
            ss_dmg_shades += shades_tot
            ss_dmg_ee += ee_step_dmg
            ss_player_swings += 1
            if is_final_strike:
                ss_final_strikes += 1
            ss_shade_dash_echoes += n_shades_act
            ss_shade_hits += n_shade_hits
            ss_active_shades_w += float(len(active_shades)) * dt_step
            if in_ecl:
                ss_dmg_ecl += step_dmg
                ss_dmg_player_ecl += p_tot
                ss_dmg_shades_ecl += shades_tot
                ss_time_ecl += dt_step
                if not_low_mana:
                    ss_chakra_ecl_time += dt_step
            else:
                ss_dmg_norm += step_dmg
                ss_dmg_player_norm += p_tot
                ss_dmg_shades_norm += shades_tot
                ss_time_norm += dt_step
                if not_low_mana:
                    ss_chakra_norm_time += dt_step
            if unb_on:
                ss_time_unb += dt_step
            if not_low_mana:
                ss_chakra_time += dt_step
            if _mreg_shock_extra != 0.0:
                ss_shock_rec_time += dt_step * ail.echoing_probs(t_now)[1]
            ss_aps_sum += cur_aps * dt_step
            ss_aps_w += dt_step
            if not _skip_uptimes:
                if skip_diagnostics:
                    _ag, _bl = ail.integrate_combat_uptimes(t_now, t_next)
                    up_acc["agile_rec"] += _ag
                    up_acc["blind"] += _bl
                else:
                    u_step = ail.integrate_uptimes(t_now, t_next)
                    for uk, uv in u_step.items():
                        up_acc[uk] += uv
        if _has_mana_leech and in_ss:
            _finish_leech_step(t_next, in_ecl)
        t_now = t_next

    if _cpp_sustain_rep is not None:
        sustain_rep = _cpp_sustain_rep
    else:
        _ledger_advance(sim_dur)
        sustain_rep = mana_ledger.report(min_pool_pct_gate=5.0)
    ss_dur = max(1e-6, ss_time_ecl + ss_time_norm)
    sustained_boss_dps = ss_dmg_tot / ss_dur
    player_boss_dps = ss_dmg_player / ss_dur
    shade_echo_boss_dps = ss_dmg_shades / ss_dur
    ecl_burst_dps = ss_dmg_ecl / max(1e-6, ss_time_ecl) if ss_time_ecl > 0.0 else sustained_boss_dps
    player_ecl_dps = ss_dmg_player_ecl / max(1e-6, ss_time_ecl) if ss_time_ecl > 0.0 else player_boss_dps
    shade_echo_ecl_dps = ss_dmg_shades_ecl / max(1e-6, ss_time_ecl) if ss_time_ecl > 0.0 else shade_echo_boss_dps
    nonecl_dps = ss_dmg_norm / max(1e-6, ss_time_norm) if ss_time_norm > 0.0 else sustained_boss_dps
    player_nonecl_dps = ss_dmg_player_norm / max(1e-6, ss_time_norm) if ss_time_norm > 0.0 else player_boss_dps
    shade_echo_nonecl_dps = ss_dmg_shades_norm / max(1e-6, ss_time_norm) if ss_time_norm > 0.0 else shade_echo_boss_dps
    ee_boss_dps = ss_dmg_ee / ss_dur
    volatile_shades_boss_dps = ss_dmg_vol_shades / ss_dur

    # Additional Monk ascendancy triggered attack DPS (Acolyte of Chayula & Martial Artist):
    # Chayula's Will tornado (`Archon_of_Chayula.txt`: secondary triggered skill every 3s while Archon active,
    # 8s dur, 5 hits/s, 163% base Lv20, 70% Phys->Chaos; UNSCALED by Dominion's 66% less Archon Buff effect!),
    # evaluated with its actual legal socketed & exported supports (`archon_supports`).
    if chayula_archon and archon_uptime > 0.0:
        _cw_base_lv = 20 if lv >= 90 else (19 if lv >= 84 else (17 if lv >= 72 else 15))
        if _archon_sups_set:
            _cw_lv = _cw_base_lv + (1 if "Chaos Mastery" in _archon_sups_set else 0)
            _cw_ad = ARCHON_TORNADO_AD_TABLE.get(_cw_lv, 1.63)
        else:
            _cw_ad = 1.63 if lv >= 90 else (1.55 if lv >= 84 else (1.40 if lv >= 72 else 1.25))
        _cw_more = (
            (1.30 if "Concentrated Area" in _archon_sups_set else 1.0)
            * (1.30 if "Close Combat II" in _archon_sups_set else 1.0)
            * ((1.0 / (0.65 + 0.35 / 1.50)) if "Execute II" in _archon_sups_set else 1.0)
            * (
                ((1.30 if player_low_life else 1.0) * (1.0 / (0.65 + 0.35 / 1.30)))
                if "Execute III" in _archon_sups_set
                else 1.0
            )
        )
        _cw_hit = _eval_simple_attack_hit(
            _cw_ad,
            phys_to_chaos=0.70,
            extra_chaos_add=0.20 if "Chaos Attunement" in _archon_sups_set else 0.0,
            more_all_mult=_cw_more,
            more_ele_mult=1.25 if "Elemental Armament II" in _archon_sups_set else 1.0,
            crit_chance_more=0.80 if "Supercritical" in _archon_sups_set else 1.0,
            crit_multi_add=75.0 if "Supercritical" in _archon_sups_set else 0.0,
        )
        _cw_dur_s = 8.0 * (1.35 if _arch_prolonged else 1.0)
        _cw_hits_per_s = (_cw_dur_s / 3.0) * 5.0 * archon_uptime
        chayula_tornado_dps = _cw_hit * _cw_hits_per_s
        dominion_tornado_scaled_dps = chayula_tornado_dps * (0.34 if has_dominion else 1.0)
    else:
        chayula_tornado_dps = 0.0
        dominion_tornado_scaled_dps = 0.0

    # Void Illusion (`Void_Illusion.txt`: 1268% base Lv20 explosion when destroyed by an enemy hit; conservative 0.35 proc rate).
    if chayula_grasp_of_void:
        _vi_ad = 12.68 if lv >= 90 else (11.80 if lv >= 84 else (10.10 if lv >= 72 else 8.80))
        _vi_hit = _eval_simple_attack_hit(_vi_ad, shade_dmg_applies=True)
        void_illusion_dps = _vi_hit * (0.35 / max(6.0, _void_ill_cd))
    else:
        void_illusion_dps = 0.0

    # Hollow Focus (`Hollow_Focus.txt`: 237% base Lv20 shockwave every 2.05s, always Crits, scales with CDR & flat CD).
    if martial_hollow_focus:
        _hf_ad = 2.37 if lv >= 90 else (2.25 if lv >= 84 else (2.03 if lv >= 72 else 1.80))
        _hf_int = 2.05 if lv >= 90 else (2.10 if lv >= 84 else (2.20 if lv >= 72 else 2.30))
        _hf_hit = _eval_simple_attack_hit(_hf_ad, always_crit=True, mountain_applies=True)
        _hf_cd_s = _effective_skill_cd(_hf_int)
        hollow_focus_dps = _hf_hit / max(0.10, _hf_cd_s)
    else:
        hollow_focus_dps = 0.0

    # Hollow Resonance (`Hollow_Resonance.txt:9`, PoB2 `other.lua:9210`: 187% base Lv20 shockwave on crit,
    # 0.50s CD, 3 stored uses, CDR-scaled; measured directly from the boss loop's 3-use cooldown bucket).
    if _hr_active:
        _hr_ad = 1.87 if lv >= 90 else (1.78 if lv >= 84 else (1.62 if lv >= 72 else 1.45))
        _hr_hit = _eval_simple_attack_hit(_hr_ad, mountain_applies=True)
        _hr_rate = ss_hr_triggers / ss_dur
        hollow_resonance_dps = _hr_hit * _hr_rate
    else:
        _hr_rate = 0.0
        hollow_resonance_dps = 0.0

    # Priority-1 Flashy Auto-Triggered Spells (Cast on Elemental Ailment / Cast on Critical + Comet,
    # Choir of the Storm Lv13 Lightning Bolt) and manual Blessing of Lunaris buff (The Everlasting Gaze):
    # Meta Comet triggers, DPS, and discrete mana deductions were already simulated live inside the boss loop!
    meta_comet_triggers_s = float(ss_meta_comet_triggers) / ss_dur if _meta_mode_id != 0 else 0.0
    meta_comet_boss_dps = ss_dmg_meta_comet / ss_dur if _meta_mode_id != 0 else 0.0
    meta_comet_clear_procs = 0.0
    meta_comet_mana_per_s = meta_comet_triggers_s * meta_comet_single_cost

    choir_bolt_dps = 0.0
    if g.get("choir_of_the_storm", 0.0) > 0.0 and crit_exp_norm.effective_crit_chance > 0.0:
        # Choir of the Storm (`Choir_of_the_Storm.txt:42`, GGPK `UniqueBreachLightningBoltPlayer`):
        # 0-Spirit, 0-Mana Level 13 Lightning Bolt (12-221, avg 116.5), 0.5s CD, 10% base crit.
        _lb_cd = _effective_skill_cd(0.50)
        _lb_rate = min(1.0 / max(0.10, _lb_cd), (ss_player_swings / ss_dur) * crit_exp_norm.effective_crit_chance)
        _lb_crit = min(1.0, 0.10 * max(0.0, 1.0 + (agg["crit_chance_inc"] + g["inc_crit"]) / 100.0))
        _lb_cm = 1.0 + _lb_crit * max(0.0, (100.0 + agg["crit_multi"] + g["inc_crit_dmg"]) / 100.0)
        _lb_inc = 1.0 + (agg["inc_ele"] + agg["inc_light"] + agg.get("inc_spell_dmg", 0.0)) / 100.0
        _lb_res = _res_mult("lightning", is_crit=(_lb_crit > 0.35), rakiata_on=False, boss_ele_res=0.50)
        choir_bolt_dps = 116.5 * _lb_inc * _lb_cm * _lb_res * _lb_rate

    # The Everlasting Gaze (1.0 rework, GGPK `Skills/act_str.lua:22769-22783`):
    # Manual buff `Blessing of Lunaris` (Lv1: 30 ES cost, 20s CD, 1.0s cast time) -> Moonbeams strictly on Cold Spell
    # Hits (`Elemental Expression` is an Attack, NOT a Cold Spell, so it never triggers Moonbeams).
    everlasting_moonbeams_active = bool(
        g.get("everlasting_gaze", 0.0) > 0.0 and es >= 30.0 and meta_comet_triggers_s > 0.0
    )

    # Dynamic Way of the Mountain (51546) uptime from actual boss Freeze cadence (`20` stacks/Freeze, max 30,
    # consumed per player attack + boss hit taken, 8s decay window).
    if martial_mountain:
        _boss_frz_s = float(ail.ss_freezes) / max(1e-6, ss_dur)
        _player_atk_s = float(ss_player_swings) / max(1e-6, ss_dur)
        _m_stacks_s = _boss_frz_s * 20.0
        _m_dyn_u = min(1.0, max(0.0, _m_stacks_s / max(0.5, _player_atk_s + 0.5)))
        if _boss_frz_s <= 1e-9:
            _m_dyn_u = 0.0
        mountain_uptime = round(_m_dyn_u, 4)

    extra_asc_boss_dps = (
        chayula_tornado_dps
        + void_illusion_dps
        + hollow_focus_dps
        + hollow_resonance_dps
        + choir_bolt_dps
        + _mz_boss_dps
    )
    if extra_asc_boss_dps > 0.0:
        _prev_boss_dps = max(1.0, sustained_boss_dps)
        sustained_boss_dps += extra_asc_boss_dps
        _dps_scale = _prev_boss_dps / sustained_boss_dps
        if ttk_5m is not None:
            ttk_5m = round(ttk_5m * _dps_scale, 2)
        if ttk_22m is not None:
            ttk_22m = round(ttk_22m * _dps_scale, 2)
    player_share_pct = round(100.0 * ss_dmg_player / max(1e-9, ss_dmg_tot), 2)
    shade_echo_share_pct = round(100.0 * ss_dmg_shades / max(1e-9, ss_dmg_tot), 2)
    ee_share_pct = round(100.0 * ss_dmg_ee / max(1e-9, ss_dmg_tot), 2)
    volatile_shades_share_pct = round(100.0 * ss_dmg_vol_shades / max(1e-9, ss_dmg_tot), 2)
    avg_active_shades = round(ss_active_shades_w / ss_dur, 2)
    avg_shades_per_final_strike = round(ss_shade_dash_echoes / max(1, ss_final_strikes), 2)
    opener_ecl_burst_dps = opener_ecl_dmg / max(1e-6, opener_ecl_t) if opener_ecl_t > 0.0 else ecl_burst_dps
    avg_aps = ss_aps_sum / max(1e-6, ss_aps_w)
    unb_uptime_pct = round(100.0 * ss_time_unb / ss_dur, 1)
    ecl_uptime_steady = ss_time_ecl / ss_dur

    if ttk_5m is None and sustained_boss_dps > 0.0:
        ttk_5m = round(mech.SCENARIO_HP_ARBITER_T3 / sustained_boss_dps, 2)
    if ttk_22m is None and sustained_boss_dps > 0.0:
        ttk_22m = round(mech.SCENARIO_HP_UBER / sustained_boss_dps, 2)

    chakra_as_u = ss_chakra_time / ss_dur
    # Part B #3 (P1): Explicit Timed Clear Rotation + Real Datamined Heralds (`ice`/`thunder`/`ash`/`none`)!
    # Models pack-to-pack clearing (Lv82 map monster: 941 EV, 5,375 Armour, 25% Ele Res):
    # - Real Shroud 80% own AS cast time + Mana cost (CD resets on pack kill per `Shroud.txt:24-25`)
    # - Real Ambush Darkness consumption & Shade creation/expiry/90% readiness across packs
    # - Herald of Ice (`Herald_of_Ice.txt:118-139`), Herald of Thunder (`Herald_of_Thunder.txt:15-37, 102-145`,
    #   `act_dex.lua` 20Q = +2 bolts -> 5 bolts), Herald of Ash (`Herald_of_Ash.txt:53-63, 216-217`), or None.
    herald_ice_hit = 0.0
    herald_thunder_hit = 0.0
    herald_blood_base_hit = 0.0
    hob_blood_loss_frac = 0.0
    hot_lv = 0
    hoa_lv = 0
    hob_lv = 0
    # `attack is not melee override [1]`: excludes `inc_melee`! Includes attack, dagger, area, herald, generic, triggered, while-herald.
    hoi_inc_base = (
        agg["inc_attack"]
        + agg["inc_dagger"]
        + agg["inc_area"]
        + agg["herald_inc_dmg"]
        + g.get("herald_inc_dmg", 0.0)
        + inc_generic_all
        + inc_triggered_rec
        + inc_while_herald
    )
    # Apocalypse `38398`: `+8% to Critical Hit Chance of Herald Skills` (`CritChance BASE` with `SkillType.Herald`,
    # `ModParser.lua:1114`) adds flat BASE crit exclusively to Herald Skills (NEVER to Shadow Assault or EE!).
    hoi_crit_0 = min(
        1.0,
        ((base_crit_pct + agg.get("herald_crit_chance", 0.0)) / 100.0) * max(0.0, 1.0 + inc_crit_uncond / 100.0),
    )
    hoi_ce = (
        mech.CritExpectation(0.0, 1.0, 1.0, 0)
        if has_rt_ks
        else mech.effective_crit_expectation(
            hoi_crit_0, 1.0, cdb_clear_uncond / 100.0, inevitable=inev, accuracy_check=False
        )
    )
    hoi_p_crit = hoi_ce.effective_crit_chance
    hoi_cm = hoi_ce.damage_multiplier
    her_sups_set = set(skill_bar_cfg.get("herald_sups") or ())
    her_ele_arm_m = (
        1.25 if "Elemental Armament II" in her_sups_set else (1.20 if "Elemental Armament I" in her_sups_set else 1.0)
    )
    her_ele_focus_m = 1.25 if "Elemental Focus" in her_sups_set else 1.0
    her_chaos_att = 0.20 if "Chaos Attunement" in her_sups_set else 0.0
    her_cold_att = 0.25 if "Cold Attunement" in her_sups_set else 0.0
    her_light_att = 0.25 if "Lightning Attunement" in her_sups_set else 0.0
    her_less_non_cold = 0.50 if "Cold Attunement" in her_sups_set else 1.0
    her_less_non_light = 0.50 if "Lightning Attunement" in her_sups_set else 1.0
    hoi_ele_more = her_ele_arm_m * her_ele_focus_m * _conflux_ele_more

    her_embitter = "Embitter" in her_sups_set

    def _compute_herald_attack_hit(ad_mult: float, target_el: str) -> float:
        h_gft = _gft_unfrozen
        h_gfa = {
            "cold": extra_cold_global + her_cold_att,
            "lightning": extra_light_global + her_light_att,
            "fire": extra_fire_base,
            "chaos": extra_chaos_clear_base + her_chaos_att,
        }
        if her_embitter:
            # Exact PoB2 `CalcOffence.lua:4305-4309` (`DamageGainIsOnlyCold`): all extra gains become Extra Cold!
            h_gfa = {
                "cold": h_gfa["cold"] + h_gfa["lightning"] + h_gfa["fire"] + h_gfa["chaos"],
                "lightning": 0.0,
                "fire": 0.0,
                "chaos": 0.0,
            }
            if h_gft:
                h_gft = {src_t: {"cold": sum(dst_map.values())} for src_t, dst_map in h_gft.items()}
        h_pipe = mech.resolve_damage_pipeline(
            base_min_map,
            base_max_map,
            skill_conv={"physical": {target_el: 1.0}},
            global_conv=_sa_global_conv,
            gain_from_type=h_gft,
            gain_from_all=h_gfa,
            round_endpoints=False,
        )
        tot_h = 0.0
        for dt_k in mech.DAMAGE_TYPES:
            d_lo = h_pipe.post_conversion_min[dt_k] + h_pipe.gained_min[dt_k]
            d_hi = (h_pipe.post_conversion_max[dt_k] + h_pipe.gained_max[dt_k]) * (
                _more_max_light_mult if dt_k == "lightning" else 1.0
            )
            if d_lo <= 0.0 and d_hi <= 0.0:
                continue
            if dt_k == "physical":
                inc_t = 1.0 + (hoi_inc_base + _agg_inc_phys) / 100.0
                m_t = ad_mult * flesh_less_mults["less_damage"]
            elif dt_k == "cold":
                inc_t = 1.0 + (hoi_inc_base + _agg_inc_cold_all) / 100.0
                m_t = ad_mult * hoi_ele_more * her_less_non_light * flesh_less_mults["less_damage"]
            elif dt_k == "fire":
                inc_t = 1.0 + (hoi_inc_base + _agg_inc_fire_all) / 100.0
                m_t = ad_mult * hoi_ele_more * her_less_non_cold * her_less_non_light * flesh_less_mults["less_damage"]
            elif dt_k == "lightning":
                inc_t = 1.0 + (hoi_inc_base + _agg_inc_light_all) / 100.0
                m_t = ad_mult * hoi_ele_more * her_less_non_cold * flesh_less_mults["less_damage"]
            else:
                inc_t = 1.0 + (hoi_inc_base + _agg_inc_chaos) / 100.0
                m_t = ad_mult * flesh_less_mults["less_damage"]
            if inc_t <= 0.0:
                continue
            avg_d = 0.5 * (d_lo + d_hi) * inc_t * m_t
            if dt_k == "physical":
                rm = 1.0 - mech.enemy_armour_reduction(clear_mon_armour, max(1.0, avg_d))
            else:
                rm_nc = _res_mult(dt_k, is_crit=False, rakiata_on=False, boss_ele_res=0.25, is_clear=True)
                rm_cr = _res_mult(dt_k, is_crit=True, rakiata_on=False, boss_ele_res=0.25, is_clear=True)
                nc_sh = max(0.0, 1.0 - hoi_p_crit)
                cr_sh = max(0.0, hoi_cm - nc_sh)
                rm = (nc_sh * rm_nc + cr_sh * rm_cr) / max(1e-9, hoi_cm) if hoi_p_crit > 0.0 else rm_nc
            tot_h += avg_d * hoi_cm * rm  # Can't be Evaded -> hit_chance = 1.0
        return tot_h

    if eff_herald_mode == "ice" or _coming_calamity_on:
        _hoi_ad_table = {
            14: 1.86,
            15: 1.99,
            16: 2.14,
            17: 2.29,
            18: 2.47,
            19: 2.65,
            20: 2.86,
            21: 3.08,
            22: 3.32,
            23: 3.57,
            24: 3.85,
            25: 4.15,
            26: 4.47,
        }
        hoi_base_lv = (
            14
            if _coming_calamity_on
            else gm.max_legal_gem_lv("Herald of Ice", lv, tot_str, tot_dex, tot_int, cap_override=util_base_lv)
        )
        if hoi_base_lv <= 0:
            return None
        hoi_lv_eff = min(26, hoi_base_lv + all_gem_lv + (1 if "Cold Mastery" in her_sups_set else 0))
        herald_ice_hit = round(_compute_herald_attack_hit(_hoi_ad_table.get(hoi_lv_eff, 2.86), "cold"), 1)
    if eff_herald_mode == "thunder" or _coming_calamity_on:
        _hot_ad_table = {
            4: 0.40,
            5: 0.44,
            6: 0.47,
            7: 0.51,
            8: 0.55,
            9: 0.58,
            10: 0.62,
            11: 0.66,
            12: 0.70,
            13: 0.75,
            14: 0.80,
            15: 0.85,
            16: 0.92,
            17: 0.98,
            18: 1.06,
            19: 1.14,
            20: 1.22,
            21: 1.32,
            22: 1.42,
            23: 1.53,
            24: 1.65,
        }
        hot_lv = (
            14
            if _coming_calamity_on
            else gm.max_legal_gem_lv("Herald of Thunder", lv, tot_str, tot_dex, tot_int, cap_override=util_base_lv)
        )
        if hot_lv <= 0:
            return None
        hot_lv_eff = min(24, hot_lv + all_gem_lv + (1 if "Lightning Mastery" in her_sups_set else 0))
        herald_thunder_hit = round(_compute_herald_attack_hit(_hot_ad_table.get(hot_lv_eff, 0.70), "lightning"), 1)
    if eff_herald_mode == "ash" or _coming_calamity_on:
        hoa_lv = (
            14
            if _coming_calamity_on
            else gm.max_legal_gem_lv("Herald of Ash", lv, tot_str, tot_dex, tot_int, cap_override=util_base_lv)
        )
        if hoa_lv <= 0:
            return None
        hoa_lv = min(24, hoa_lv + all_gem_lv + (1 if "Fire Mastery" in her_sups_set else 0))
    if eff_herald_mode == "blood":
        # `Herald_of_Blood.txt:46-158, 212-345`: Tier 4 Spirit (30 Spirit), Str/Dex dual, Req Lv 10-90.
        # Non-weapon base Physical Attack damage + (15% + 4% at 20Q = 19%) of exploded enemy's Blood Loss.
        _hob_base_phys = {
            4: (14.0, 21.0),
            5: (18.0, 27.0),
            6: (22.0, 33.0),
            7: (27.0, 40.0),
            8: (31.0, 47.0),
            9: (36.0, 54.0),
            10: (41.0, 62.0),
            11: (47.0, 70.0),
            12: (53.0, 79.0),
            13: (58.0, 88.0),
            14: (65.0, 97.0),
            15: (71.0, 107.0),
            16: (78.0, 116.0),
            17: (85.0, 127.0),
            18: (92.0, 138.0),
            19: (99.0, 149.0),
            20: (107.0, 160.0),
            21: (114.0, 172.0),
            22: (123.0, 184.0),
            23: (131.0, 196.0),
            24: (139.0, 209.0),
        }
        hob_lv = gm.max_legal_gem_lv("Herald of Blood", lv, tot_str, tot_dex, tot_int, cap_override=util_base_lv)
        if hob_lv <= 0:
            return None
        hob_lv_eff = min(24, hob_lv + all_gem_lv + (1 if "Physical Mastery" in her_sups_set else 0))
        _hb_lo, _hb_hi = _hob_base_phys.get(hob_lv_eff, (107.0, 160.0))
        _hb_inc = max(0.0, 1.0 + (hoi_inc_base + _agg_inc_phys) / 100.0)
        _hb_raw = 0.5 * (_hb_lo + _hb_hi) * _hb_inc * flesh_less_mults["less_damage"]
        _hb_rm = 1.0 - mech.enemy_armour_reduction(clear_mon_armour, max(1.0, _hb_raw))
        herald_blood_base_hit = round(_hb_raw * hoi_cm * _hb_rm, 1)
        _hob_q = mech.get_skill_quality_effects("Herald of Blood", quality=20 + fists_qual_bonus, gemling_quality=False)
        _hob_q_pct = float(
            _hob_q.get("skill_herald_bleeding_enemies_explode_for_%_blood_loss_as_unscalable_physical_damage", 4)
        )
        hob_blood_loss_frac = 0.15 + _hob_q_pct / 100.0  # 15% base + 4% at 20Q (`Herald_of_Blood.txt:124-149`)

    # Herald of Chayula (`hoc_decay_per_hit`, `hoc_dmg_per_decay`, `hoc_dmg_per_decay_boss`) is already
    # precomputed above with verified Priority-1 14% Explosion base crit + SupportDecayPlayer + inc_decay!

    # Movement speed & AoE — exact PoB2 multiplicative BASE MovementPenalty (`Item.lua:2783-2784`, `CalcDefence.lua:1893`):
    # MovementSpeedMod = (1 + gear_ms_pen/100) * (1 + (inc_ms + tree_ms)/100) * less_ms!
    # Queen of the Forest (`Queen_of_the_Forest.txt`): overrides non-Sprint MS to `25% + 1%/600 EV` up to `+75%`!
    if g.get("queen_of_the_forest", 0.0) > 0.0:
        _qotf_ms_pct = min(75.0, 25.0 + float(ev_raw_static) / 600.0)
        eff_ms_mult = 1.0 + _qotf_ms_pct / 100.0
    else:
        _stealth_ms_eff = 0.50 * float(g.get("stealth_ms_bonus", 0.0))
        _reckoner_ms_eff = reckoner_tailwind_stacks_clear  # 1% MS per Tailwind stack (4% conservative clear avg)
        eff_ms_mult = (
            (1.0 + gear["ms_pen"] / 100.0)
            * max(
                0.1,
                1.0 + (g["inc_ms"] + agg["move_speed"] + onslaught_ms_pct + _stealth_ms_eff + _reckoner_ms_eff) / 100.0,
            )
            * flesh_less_mults["less_ms"]
        )
    eff_ms_pct = round((eff_ms_mult - 1.0) * 100.0, 1)
    # Zero fabricated Headhunter MS bonus (stolen rare mods are ungrounded stat-only buffs; must NOT feed Criteria F/G!).
    sustained_map_ms_pct = eff_ms_pct
    # Vorana's Siege (`Voranas_Siege.txt:57-66, 110-113`): "Supported Skills have 35% increased Area of Effect" ->
    # strictly scoped to Shadow Assault & its Shades ONLY; NEVER leaks into global AoE (Elemental Expression / Heralds)!
    inc_aoe_global_pct = g["inc_aoe"] + agg["inc_aoe"]
    inc_aoe_sa_pct = inc_aoe_global_pct + (35.0 if sp["vorana"] else 0.0) + (45.0 if sp.get("mag2", False) else 0.0)
    global_aoe_mult = max(0.25, 1.0 + inc_aoe_global_pct / 100.0)
    sa_aoe_mult = max(0.25, (1.0 + inc_aoe_sa_pct / 100.0) * (0.50 if _sa_conc_area else 1.0))
    sa_aoe_inc_pct = round((sa_aoe_mult - 1.0) * 100.0, 1)
    inc_aoe_bon_pct = inc_aoe_global_pct + (
        (45.0 if bon_sp["mag2"] else 0.0) + (35.0 if bon_sp["vorana"] else 0.0) if bon_sp is not None else 0.0
    )
    bon_aoe_mult = max(0.25, 1.0 + inc_aoe_bon_pct / 100.0)
    active_clear_aoe_mult = bon_aoe_mult if eff_clear_mode == "blade_of_night" else sa_aoe_mult
    inc_aoe_pct = round((active_clear_aoe_mult - 1.0) * 100.0, 1)
    # Skill-scoped Clear AoE radii are modeled explicitly inside `_run_pack_ttk_clear_sim` (`r_sa_m`, `r_bon_amb_m`,
    # `r_bon_norm_m`, `r_grasp_m`, `r_ee_m`, `r_hoi_m`, `r_hoa_m`) without any blanket AoE multipliers.

    # Explicit timed pack-to-pack clear simulation sharing `sa_combo_step` & `sc.LeechSustainLedger` Mana handling
    # (6 consecutive packs: Travel -> Shroud 80% own AS -> Ambush -> Combo [Strike 1 -> Strike 2 -> Final!])
    # Crescendo II (`Crescendo_II.txt:114-117`): +25% increased Attack Speed on non-Final Strikes only (applied per strike!).
    # HIGH-3: Adrenaline Rush (`17340`) killed-recently AS/MS applies on CLEAR ONLY (0% on solo boss).
    clear_as_own = inc_as_clear + chakra_as_u * agg["as_not_low_mana"] + agg.get("killed_recently_as", 0.0)
    clear_aps_final = max(
        0.5, base_sa_aps * max(0.2, 1.0 + (clear_as_own + as_sup_inc) / 100.0) * sa_as_more_mult * 1.10
    )
    clear_aps_nonfinal = max(
        0.5,
        base_sa_aps
        * max(0.2, 1.0 + (clear_as_own + as_sup_inc + (25.0 if has_crescendo2 else 0.0)) / 100.0)
        * sa_as_more_mult
        * 1.10,
    )
    clear_shroud_dt = 1.0 / max(
        0.5,
        base_sa_aps
        * max(0.2, 1.0 + (clear_as_own + (20.0 if skill_bar_cfg["shroud_rapid_attacks"] else 0.0)) / 100.0)
        * 0.80,
    )
    clear_shade_dt = 1.0 / max(
        0.5, base_sa_aps * max(0.2, 1.0 + (clear_as_own + as_sup_inc) / 100.0) * sa_as_more_mult * 0.90
    )
    clear_sa_dt_final = 1.0 / clear_aps_final
    clear_sa_dt_nonfinal = 1.0 / clear_aps_nonfinal
    clear_aps = 4.0 / (2.0 * clear_sa_dt_final + 2.0 * clear_sa_dt_nonfinal) if has_crescendo2 else clear_aps_final
    _clear_ms_kr = agg.get("killed_recently_ms", 0.0)
    _eff_ms_mult_clear = eff_ms_mult * (1.0 + _clear_ms_kr / max(100.0, 100.0 + g["inc_ms"] + agg["move_speed"]))
    clear_travel_dt = (0.28 if eff_clear_mode == "whirling_blades" else 0.45) / max(0.5, _eff_ms_mult_clear)
    clear_hit_amb, clear_c_amb_raw, clear_f_amb, clear_l_amb, clear_phys_amb, clear_pc_amb, _, _ = _compute_sa_hit_pos(
        True, False, False, False, 0.0, 0.0, 1.0, 0.0, 0.25, False, True, False, 1.0, has_anc_crescendo
    )
    (
        clear_hit_norm,
        clear_c_norm_raw,
        clear_f_norm,
        clear_l_norm,
        clear_phys_norm,
        clear_pc_norm,
        _,
        clear_f_pre_norm,
    ) = _compute_sa_hit_pos(False, False, False, False, 0.0, 0.0, 1.0, 0.0, 0.25, False, True, False, 1.0, False)
    clear_ele_amb = clear_f_amb + clear_c_amb_raw + clear_l_amb
    clear_ele_norm = clear_f_norm + clear_c_norm_raw + clear_l_norm
    _, _, _, _, clear_phys_amb_half, _, _, _ = _compute_sa_hit_pos(
        True,
        False,
        False,
        False,
        0.0,
        0.0,
        1.0,
        0.0,
        0.25,
        False,
        True,
        False,
        1.0,
        has_anc_crescendo,
        0.0,
        0.0,
        0.0,
        0.5,
    )
    _, _, _, _, clear_phys_amb_unmit, _, _, _ = _compute_sa_hit_pos(
        True,
        False,
        False,
        False,
        0.0,
        0.0,
        1.0,
        0.0,
        0.25,
        False,
        True,
        False,
        1.0,
        has_anc_crescendo,
        0.0,
        0.0,
        0.0,
        1.0,
    )
    _, _, _, _, clear_phys_norm_half, _, _, _ = _compute_sa_hit_pos(
        False, False, False, False, 0.0, 0.0, 1.0, 0.0, 0.25, False, True, False, 1.0, False, 0.0, 0.0, 0.0, 0.5
    )
    _, _, _, _, clear_phys_norm_unmit, _, _, _ = _compute_sa_hit_pos(
        False, False, False, False, 0.0, 0.0, 1.0, 0.0, 0.25, False, True, False, 1.0, False, 0.0, 0.0, 0.0, 1.0
    )
    clear_shade_hit, clear_shade_c, _, clear_shade_l, clear_shade_phys, _, _, _ = _compute_sa_hit_pos(
        False, True, False, False, 0.0, 0.0, 1.0, 0.0, 0.25, False, True, False, 1.0, False
    )
    _, _, _, _, clear_shade_phys_half, _, _, _ = _compute_sa_hit_pos(
        False, True, False, False, 0.0, 0.0, 1.0, 0.0, 0.25, False, True, False, 1.0, False, 0.0, 0.0, 0.0, 0.5
    )
    _, _, _, _, clear_shade_phys_unmit, _, _, _ = _compute_sa_hit_pos(
        False, True, False, False, 0.0, 0.0, 1.0, 0.0, 0.25, False, True, False, 1.0, False, 0.0, 0.0, 0.0, 1.0
    )
    ee_clear_hit, _, _, _, _, _ = _compute_ee_trigger_hit(
        unb_on=False,
        cond_inc_add=0.0,
        cond_ele_add=0.0,
        taken_mult=1.0,
        cold_taken_add=0.0,
        boss_ele_res=0.25,
        is_clear=True,
    )
    ee_clear_hit *= float(ee_prof.get("ee_clear_chain_mult", 1.0))
    anc_clear_mult = 1.30 if has_anc_crescendo else 1.0
    cl_mana = sc.LeechSustainLedger(
        pool_max=float(mana),
        pct_regen_per_s=mech.BASE_MANA_REGEN_PCT_PER_S,
        regen_rate_mult=_regen_mult_high,
        recovery_rate_mult=keystone_mana_rec_mult,
        leech_pct=leech_frac,
        leech_amount_mult=leech_amount_mult,
        instant_leech_frac=instant_leech_frac,
        monster_level=82,
        laviangas_base_mps=lav_base_mps,
        flask_recovery_inc_pct=flask_rec_inc_tot,
        mana_regen_inc_pct=tot_mreg_pct,
        has_celestial_concoction=has_celestial,
    )

    def _cl_advance(t_s: float) -> None:
        if _mreg_not_low_extra != 0.0:
            if cl_mana.cur > _mana_low_thresh_init:
                cl_mana.regen_rate_mult = _regen_mult_high
                cl_mana.flask_rate_s = _flask_rate_high
            else:
                cl_mana.regen_rate_mult = _regen_mult_low
                cl_mana.flask_rate_s = _flask_rate_low
        cl_mana.advance_to(t_s)

    def _cl_spend(t_s: float, cost: float) -> bool:
        _cl_advance(t_s)
        c = max(0.0, float(cost))
        if cl_mana.cur < c - 1e-9:
            cl_mana.oom_events += 1
            cl_mana.total_drain_deficit += max(0.0, c - cl_mana.cur)
            cl_mana.min_pool = min(cl_mana.min_pool, cl_mana.cur)
            return False
        return cl_mana.spend(t_s, c)

    cl_ail_th = float(mech.MONSTER_AILMENT_THRESHOLD_TABLE[81])
    cl_poise_th = float(mech.MONSTER_POISE_THRESHOLD_TABLE[81])
    cl_frz_mult_base = max(0.1, 1.0 + (agg["freeze_buildup_inc"] + g.get("freeze_buildup_inc", 0.0)) / 100.0)
    r_wb_m = 4.20 * math.sqrt(global_aoe_mult)
    r_bv_m = 1.50 + 0.70 * math.sqrt(global_aoe_mult)
    r_bv_ext_m = 6.0 * math.sqrt(global_aoe_mult)
    _bv_impales_per_blade = 2 if "Excision" in _bv_sups_set else 1
    _wb_impales_per_hit_clear = _wb_impales_per_hit if _wb_impale_stored_1 > 0.0 else 0
    hoc_wrath_clear_dt = 0.50 / max(0.2, 1.0 + clear_as_own / 100.0)
    mz_clear_r_m = 2.20 * math.sqrt(global_aoe_mult)
    cl_mon_life = float(mech.MONSTER_LIFE_TABLE[81])
    clear_magic_hp_ref = 2.5 * cl_mon_life
    clear_rare_hp_ref = 12.0 * cl_mon_life
    _PACK_TEMPLATE: tuple[tuple[str, float, float, float, float], ...] = (
        # (rarity, hp_mult, ail_mult, x_m, y_m) — 10-enemy Lv82 map pack = 24.0 * cl_mon_life total HP
        ("rare", 12.0, 4.0, 0.00, 0.00),
        ("magic", 2.5, 2.0, -0.95, 0.55),
        ("magic", 2.5, 2.0, 0.95, 0.55),
        ("white", 1.0, 1.0, 0.00, -1.05),
        ("white", 1.0, 1.0, -1.15, -0.35),
        ("white", 1.0, 1.0, 1.15, -0.35),
        ("white", 1.0, 1.0, -1.80, 0.90),
        ("white", 1.0, 1.0, 1.80, 0.90),
        ("white", 1.0, 1.0, -1.55, -1.50),
        ("white", 1.0, 1.0, 1.55, -1.50),
    )
    _SCATTERED_PACK_TEMPLATE: tuple[tuple[str, float, float, float, float], ...] = (
        # Realistic wide-scattered Lv82 map pack (off-axis Rare + stragglers to ~3.7m radius, same 24.0x HP)
        ("rare", 12.0, 4.0, 0.85, 0.65),
        ("magic", 2.5, 2.0, -2.05, 1.35),
        ("magic", 2.5, 2.0, 2.25, -0.95),
        ("white", 1.0, 1.0, -1.20, -1.45),
        ("white", 1.0, 1.0, 1.35, 2.35),
        ("white", 1.0, 1.0, -2.95, -0.40),
        ("white", 1.0, 1.0, 3.15, 1.15),
        ("white", 1.0, 1.0, -0.55, 3.05),
        ("white", 1.0, 1.0, -2.45, -2.55),
        ("white", 1.0, 1.0, 2.55, -2.65),
    )
    _PACK_TOTAL_HP = sum(r_hp for _, r_hp, _, _, _ in _PACK_TEMPLATE) * cl_mon_life
    _SHADE_ECHO_DELAY_S = 0.06
    _REMNANT_CONSERVATIVE_PICKUP_RATE = 0.50
    _REMNANT_MAX_COLLECT_PER_PACK = 2.0
    _MAX_PACK_SWINGS = 18
    _PLAYER_BASE_MOVE_MPS = 4.0 * max(0.5, _eff_ms_mult_clear)
    _MELEE_REACH_M = 1.25

    def _discrete_2dw_exceed_prob(hit_p: float, crit_p: float, hit_nc: float, hit_cr: float, hp_thresh: float) -> float:
        """Exact discrete probability that 2 independent DW hits deal >= ``hp_thresh``."""
        if hp_thresh <= 0.0:
            return 1.0
        hp = max(0.0, min(1.0, hit_p))
        cp = max(0.0, min(1.0, crit_p))
        p_miss = 1.0 - hp
        p_nc = hp * (1.0 - cp)
        p_cr = hp * cp
        outcomes = ((p_miss, 0.0), (p_nc, hit_nc), (p_cr, hit_cr))
        prob = 0.0
        for p1, d1 in outcomes:
            for p2, d2 in outcomes:
                if d1 + d2 >= hp_thresh:
                    prob += p1 * p2
        return max(0.0, min(1.0, prob))

    # Precompute hit profiles once for the active clear skill (no blanket multipliers!)
    bon_can_ail = True
    bon_dt_amb = clear_sa_dt_final
    bon_dt_norm = clear_sa_dt_nonfinal
    bon_amb_1w_base = 0.0
    bon_amb_l_base = 0.0
    bon_amb_p_base = 0.0
    bon_amb_p_half_base = 0.0
    bon_amb_p_unmit_base = 0.0
    bon_amb_ele_base = 0.0
    bon_amb_ele_ib_base = 0.0
    bon_amb_c_base = 0.0
    bon_pc_amb = clear_pc_amb
    bon_amb_1w_nc_base = 0.0
    bon_amb_1w_cr_base = 0.0
    bon_norm_1 = 0.0
    bon_norm_l = 0.0
    bon_norm_p = 0.0
    bon_norm_p_half = 0.0
    bon_norm_p_unmit = 0.0
    bon_norm_ele = 0.0
    bon_norm_ele_ib = 0.0
    bon_norm_c = 0.0
    bon_pc_norm = clear_pc_norm
    bon_amb_1w_ib_base = 0.0
    bon_amb_c_ib_base = 0.0
    bon_norm_1_ib = 0.0
    bon_norm_c_ib = 0.0
    cl_grasp_hit_val = 0.0
    cl_grasp_cold_val = 0.0
    cl_grasp_hit_ib_val = 0.0
    cl_grasp_cold_ib_val = 0.0
    bon_has_ice_bite2 = False
    bon_has_execute2 = False
    bon_has_execute3 = False
    bon_has_momentum = False
    bon_has_oisins_oath = False
    bon_has_breachlords_rift = False
    bon_frz_more = 1.0
    cold_rolls = {}
    freeze_profile = {}
    if eff_clear_mode == "blade_of_night" and bon_sp is not None:
        # Priority-1 PoE2DB & PoB2 v0.26.0 verified Blade of Night + Grasp of Darkness:
        # - `Blade_of_Night.txt` / `act_int.lua:24723-24903`: 80% base AS; Normal Strikes +30% more AS while DW (1.04x, 1 hit);
        #   Ambushing +40% more AS (1.12x), both weapons Hit separately with 35% less damage (2 * 0.65 = 1.30x) in a wide swathe;
        #   ordinary Q grants +Q% of damage as Chaos; Momentum (+40% more) applies ONLY on Ambush dash (>=2.0m);
        #   Cold Attunement (+25% Gain as Extra Cold, 50% less Fire & Lightning); Execute II (+50% more vs Low Life <=35% HP);
        #   Ice Bite II (+30% Gain as Extra Cold for 6s ONLY after Freezing a target); Elemental Focus (+25% more Ele, cannot inflict Ele Ailments).
        # - `Grasp of Darkness` (`Blade_of_Night.txt:150-184`, `act_int.lua:24905-25013`): triggered per hit enemy (Engulfed in Darkness),
        #   explodes ONLY on death, Immobilisation (Freeze), or Debuff consumption in 1.8m * sqrt(bon_aoe_mult) radius, leaving +3 Darkness Remnant.
        bon_ad = float(v10.BON_AD.get(bon_lv, v10.BON_AD[max(v10.BON_AD)]))
        grasp_ad = float(v10.GRASP_AD.get(bon_lv, v10.GRASP_AD[max(v10.GRASP_AD)]))
        bon_as_sup_inc = 20.0 if bon_sp["rapid2"] else 0.0
        bon_aps_amb = max(0.5, base_sa_aps * max(0.2, 1.0 + (clear_as_own + bon_as_sup_inc) / 100.0) * 0.80 * 1.40)
        bon_aps_norm = max(0.5, base_sa_aps * max(0.2, 1.0 + (clear_as_own + bon_as_sup_inc) / 100.0) * 0.80 * 1.30)
        bon_dt_amb = 1.0 / bon_aps_amb
        bon_dt_norm = 1.0 / bon_aps_norm
        bon_can_ail = not bool(bon_sp["ele_focus"])
        bon_ele_more = (1.25 if bon_sp["ea2"] else 1.0) * (1.25 if bon_sp["ele_focus"] else 1.0) * _conflux_ele_more
        bon_cc2_m = 1.15 if bon_sp["cc2"] else 1.0
        bon_has_momentum = bool(bon_sp["momentum"])
        bon_embitter = bool(bon_sp["embitter"])
        bon_chaos_att = 0.20 if bon_sp["chaos_att"] else 0.0
        bon_cold_att = 0.25 if bon_sp["cold_att"] else 0.0
        bon_cold_att_less_fl = 0.50 if bon_sp["cold_att"] else 1.0
        bon_light_att = 0.25 if bon_sp["light_att"] else 0.0
        bon_light_att_less_cf = 0.50 if bon_sp["light_att"] else 1.0
        bon_frz_more = 1.50 if bon_sp["freeze"] else 1.0
        bon_has_ice_bite2 = bool(bon_sp["ice_bite2"])
        bon_has_execute2 = bool(bon_sp["execute2"])
        bon_has_execute3 = bool(bon_sp.get("execute3", False))
        bon_has_oisins_oath = bool(bon_sp.get("oisins_oath", False))
        bon_has_breachlords_rift = bool(bon_sp.get("breachlords_rift", False))
        bon_q_chaos = float(bon_q_eff + fists_qual_bonus) / 100.0
        bon_ce_norm = (
            mech.CritExpectation(0.0, 1.0, 1.0, 0)
            if has_rt_ks
            else mech.effective_crit_expectation(
                crit_0, clear_hit_chance, cdb_clear_uncond / 100.0, inevitable=inev, accuracy_check=True
            )
        )
        bon_ce_amb = (
            mech.CritExpectation(0.0, 1.0, 1.0, 0)
            if has_rt_ks
            else mech.effective_crit_expectation(
                crit_10_amb, clear_hit_chance, cdb_clear_amb / 100.0, inevitable=inev, accuracy_check=True
            )
        )

        def _compute_bon_or_grasp_hit(
            ad_mult: float,
            *,
            is_ambush: bool,
            is_grasp: bool,
            extra_more: float = 1.0,
            ice_bite_active: bool = False,
        ) -> tuple[float, float, float, float, float, float, float, float, float, float]:
            """Return ``(total_hit, light_hit, phys_hit, cold_hit, p_crit, nc_land, cr_land, ele_hit, phys_half, phys_unmit)`` for Lv82 clear pack."""
            lun_conv = is_ambush and _sa_has_lunaris and (not is_grasp)
            ib_extra_cold = 0.30 if (ice_bite_active and bon_has_ice_bite2) else 0.0
            gfa_b = {
                "cold": extra_cold_global + bon_cold_att + ib_extra_cold,
                "lightning": extra_light_global + bon_light_att,
                "fire": extra_fire_base,
                "chaos": extra_chaos_clear_base + bon_chaos_att + (0.0 if is_grasp else bon_q_chaos),
            }
            gft_b = _gft_unfrozen
            if bon_embitter:
                gfa_b = {
                    "cold": gfa_b["cold"] + gfa_b["lightning"] + gfa_b["fire"] + gfa_b["chaos"],
                    "lightning": 0.0,
                    "fire": 0.0,
                    "chaos": 0.0,
                }
                if gft_b:
                    gft_b = {src_t: {"cold": sum(dst_m.values())} for src_t, dst_m in gft_b.items()}
            b_pipe = mech.resolve_damage_pipeline(
                base_min_map,
                base_max_map,
                skill_conv={"physical": {"cold": 1.0}} if lun_conv else None,
                global_conv=_sa_global_conv,
                gain_from_type=gft_b,
                gain_from_all=gfa_b,
                round_endpoints=False,
            )
            ce_b = bon_ce_amb if (is_ambush and not is_grasp) else bon_ce_norm
            cdm_b = (cdb_clear_amb if (is_ambush and not is_grasp) else cdb_clear_uncond) / 100.0
            pc_b = ce_b.effective_crit_chance
            cm_b = ce_b.damage_multiplier
            nc_sh = max(0.0, 1.0 - pc_b)
            cr_sh = max(0.0, cm_b - nc_sh)
            inc_b = (
                (
                    agg["inc_attack"]
                    + agg["inc_dagger"]
                    + agg["inc_area"]
                    + inc_generic_all
                    + inc_triggered_rec
                    + inc_while_herald
                )
                if is_grasp
                else (inc_atk_base + (_agg_inc_ambush if is_ambush else 0.0))
            )
            g_m = ad_mult * bon_cc2_m * extra_more * flesh_less_mults["less_damage"]
            is_lucky_b = bool(is_ambush and (not is_grasp) and _sa_has_lucky_ambush)
            tot_h = 0.0
            tot_nc = 0.0
            tot_cr = 0.0
            light_h = 0.0
            cold_h = 0.0
            phys_h = 0.0
            phys_half_h = 0.0
            phys_unmit_h = 0.0
            ele_h = 0.0
            for dt_k in mech.DAMAGE_TYPES:
                d_lo = (
                    0.0
                    if (has_aof_ks and dt_k != "fire")
                    else (b_pipe.post_conversion_min[dt_k] + b_pipe.gained_min[dt_k])
                )
                d_hi = (
                    0.0
                    if (has_aof_ks and dt_k != "fire")
                    else (
                        (b_pipe.post_conversion_max[dt_k] + b_pipe.gained_max[dt_k])
                        * (_more_max_light_mult if dt_k == "lightning" else 1.0)
                    )
                )
                if d_lo <= 0.0 and d_hi <= 0.0:
                    continue
                if dt_k == "physical":
                    inc_t = 1.0 + (inc_b + _agg_inc_phys) / 100.0
                    m_t = g_m
                elif dt_k == "cold":
                    inc_t = 1.0 + (inc_b + _agg_inc_cold_all) / 100.0
                    m_t = g_m * bon_ele_more * bon_light_att_less_cf
                elif dt_k == "fire":
                    inc_t = 1.0 + (inc_b + _agg_inc_fire_all) / 100.0
                    m_t = g_m * bon_ele_more * bon_cold_att_less_fl * bon_light_att_less_cf
                elif dt_k == "lightning":
                    inc_t = 1.0 + (inc_b + _agg_inc_light_all) / 100.0
                    m_t = g_m * bon_ele_more * bon_cold_att_less_fl
                else:
                    inc_t = 1.0 + (inc_b + _agg_inc_chaos) / 100.0
                    m_t = g_m
                if inc_t <= 0.0:
                    continue
                base_avg = ((2.0 * d_hi + d_lo) / 3.0) if is_lucky_b else (0.5 * (d_lo + d_hi))
                raw_d = base_avg * inc_t * m_t
                if dt_k == "physical":
                    rm = 1.0 - mech.enemy_armour_reduction(clear_mon_armour, max(1.0, raw_d))
                    rm_half = 1.0 - mech.enemy_armour_reduction(0.5 * clear_mon_armour, max(1.0, raw_d))
                    d_nc_land = raw_d * rm
                    d_cr_land = raw_d * (1.0 + cdm_b) * rm
                    d_unmit = raw_d * cm_b * clear_hit_chance
                    d_out = d_unmit * rm
                    phys_h += d_out
                    phys_half_h += d_unmit * rm_half
                    phys_unmit_h += d_unmit
                else:
                    rm_nc = _res_mult(dt_k, is_crit=False, rakiata_on=False, boss_ele_res=0.25, is_clear=True)
                    rm_cr = _res_mult(dt_k, is_crit=True, rakiata_on=False, boss_ele_res=0.25, is_clear=True)
                    d_nc_land = raw_d * rm_nc
                    d_cr_land = raw_d * (1.0 + cdm_b) * rm_cr
                    eff_rm = (nc_sh * rm_nc + cr_sh * rm_cr) / max(1e-9, cm_b) if pc_b > 0.0 else rm_nc
                    d_out = raw_d * cm_b * clear_hit_chance * eff_rm
                    if dt_k in ("fire", "cold", "lightning"):
                        ele_h += d_out
                    if dt_k == "lightning":
                        light_h += d_out
                    elif dt_k == "cold":
                        cold_h += d_out
                        if not is_grasp and not ice_bite_active and base_avg > 0:
                            cold_rolls[is_ambush] = {
                                f"{kind}_{roll}": value * endpoint / base_avg
                                for kind, value in (("noncrit", d_nc_land), ("crit", d_cr_land))
                                for roll, endpoint in (("min", d_lo), ("mean", base_avg), ("max", d_hi))
                            }
                tot_nc += d_nc_land
                tot_cr += d_cr_land
                tot_h += d_out
            return tot_h, light_h, phys_h, cold_h, pc_b, tot_nc, tot_cr, ele_h, phys_half_h, phys_unmit_h

        (
            bon_amb_1w_base,
            bon_amb_l_base,
            bon_amb_p_base,
            bon_amb_c_base,
            bon_pc_amb,
            bon_amb_1w_nc_base,
            bon_amb_1w_cr_base,
            bon_amb_ele_base,
            bon_amb_p_half_base,
            bon_amb_p_unmit_base,
        ) = _compute_bon_or_grasp_hit(bon_ad * 0.65, is_ambush=True, is_grasp=False, extra_more=1.0)
        (
            bon_norm_1,
            bon_norm_l,
            bon_norm_p,
            bon_norm_c,
            bon_pc_norm,
            _,
            _,
            bon_norm_ele,
            bon_norm_p_half,
            bon_norm_p_unmit,
        ) = _compute_bon_or_grasp_hit(bon_ad, is_ambush=False, is_grasp=False, extra_more=1.0)
        cl_grasp_hit_val, _, _, cl_grasp_cold_val, _, _, _, _, _, _ = _compute_bon_or_grasp_hit(
            grasp_ad, is_ambush=False, is_grasp=True, extra_more=1.0
        )
        if bon_has_ice_bite2:
            bon_amb_1w_ib_base, _, _, bon_amb_c_ib_base, _, _, _, bon_amb_ele_ib_base, _, _ = _compute_bon_or_grasp_hit(
                bon_ad * 0.65, is_ambush=True, is_grasp=False, extra_more=1.0, ice_bite_active=True
            )
            bon_norm_1_ib, _, _, bon_norm_c_ib, _, _, _, bon_norm_ele_ib, _, _ = _compute_bon_or_grasp_hit(
                bon_ad, is_ambush=False, is_grasp=False, extra_more=1.0, ice_bite_active=True
            )
            cl_grasp_hit_ib_val, _, _, cl_grasp_cold_ib_val, _, _, _, _, _, _ = _compute_bon_or_grasp_hit(
                grasp_ad, is_ambush=False, is_grasp=True, extra_more=1.0, ice_bite_active=True
            )
        else:
            bon_amb_1w_ib_base, bon_amb_c_ib_base = bon_amb_1w_base, bon_amb_c_base
            bon_amb_ele_ib_base = bon_amb_ele_base
            bon_norm_1_ib, bon_norm_c_ib = bon_norm_1, bon_norm_c
            bon_norm_ele_ib = bon_norm_ele
            cl_grasp_hit_ib_val = cl_grasp_hit_val
            cl_grasp_cold_ib_val = cl_grasp_cold_val
        if eff_herald_mode == "ice":
            # Elemental_Conflux.txt:16-22,135-142. Cold is only one of three
            # possible rolls. Do not count the average buff toward a minimum.
            for amb, hit, cold in ((True, bon_amb_1w_base, bon_amb_c_base), (False, bon_norm_1, bon_norm_c)):
                mult = (cl_frz_mult_base + float(amb and _sa_has_lunaris)) * bon_frz_more
                freeze_profile["ambush" if amb else "normal"] = _freeze_profile(
                    cl_mon_life,
                    cl_poise_th,
                    mult,
                    hit - cold + cold / _conflux_ele_more,
                    cold / _conflux_ele_more,
                    {k: v / _conflux_ele_more for k, v in cold_rolls.get(amb, {}).items()},
                    bon_can_ail,
                )
    # Also precompute cold component for Shadow Assault clear hits (used for honest Herald of Ice chill/freeze checks)
    _, clear_c_amb, _, _, _, _, _, _ = _compute_sa_hit_pos(
        True, False, False, False, 0.0, 0.0, 1.0, 0.0, 0.25, False, True, False, 1.0, has_anc_crescendo
    )
    _, clear_c_norm, _, _, _, _, _, _ = _compute_sa_hit_pos(
        False, False, False, False, 0.0, 0.0, 1.0, 0.0, 0.25, False, True, False, 1.0, False
    )
    if eff_clear_mode == "shadow_assault" and eff_herald_mode == "ice":
        # CRITICAL-1: Populate `freeze_profile` for Shadow Assault using its actual per-hand
        # unbuffed (pre-Darkness) ambush/normal hit and cold damage, applying the same
        # `no_cold_conflux` rule as Blade of Night (`Elemental_Conflux.txt:16-22,135-142`).
        _sa_amb_div = max(1e-9, dark_more)
        for amb, hit_raw, cold_raw, is_anc_cl in (
            (True, clear_hit_amb / _sa_amb_div, clear_c_amb / _sa_amb_div, has_anc_crescendo),
            (False, clear_hit_norm, clear_c_norm, False),
        ):
            _sa_sk = (amb, False, False, False, False, bool(is_anc_cl), 0.25, True, False)
            _sa_slot = _sa_state_cache.get(_sa_sk)
            _sa_rolls: dict[str, float] = {}
            if _sa_slot is not None and not has_aof_ks:
                _c_lo, _c_hi = float(_sa_slot[7]), float(_sa_slot[8])
                if _c_lo > 0.0 or _c_hi > 0.0:
                    _inc_c = 1.0 + float(_sa_slot[25]) / 100.0
                    _g_c = float(_sa_slot[21]) / (_sa_amb_div if amb else 1.0)
                    _cdb_cl = (cdb_clear_amb if amb else cdb_clear_uncond) + sa_cdb_bonus
                    _rm_nc = _res_mult("cold", is_crit=False, rakiata_on=False, boss_ele_res=0.25, is_clear=True)
                    _rm_cr = _res_mult("cold", is_crit=True, rakiata_on=False, boss_ele_res=0.25, is_clear=True)
                    _w_lo = (1.0 / 3.0) if bool(_sa_slot[27]) else 0.5
                    _c_mean = _c_lo * _w_lo + _c_hi * (1.0 - _w_lo)
                    _base_nc = _c_mean * max(0.0, _inc_c) * _g_c * _rm_nc / _conflux_ele_more
                    _base_cr = _c_mean * max(0.0, _inc_c) * _g_c * (1.0 + _cdb_cl / 100.0) * _rm_cr / _conflux_ele_more
                    if _c_mean > 0.0:
                        _sa_rolls = {
                            f"{kind}_{roll}": value * endpoint / _c_mean
                            for kind, value in (("noncrit", _base_nc), ("crit", _base_cr))
                            for roll, endpoint in (("min", _c_lo), ("mean", _c_mean), ("max", _c_hi))
                        }
            _sa_mult = cl_frz_mult_base + float(amb and _sa_has_lunaris)
            freeze_profile["ambush" if amb else "normal"] = _freeze_profile(
                cl_mon_life,
                cl_poise_th,
                _sa_mult,
                hit_raw - cold_raw + cold_raw / _conflux_ele_more,
                cold_raw / _conflux_ele_more,
                _sa_rolls,
                _sa_can_ailment,
            )
    _hoa_q_add = 0.0 if _coming_calamity_on else float(int((20 + fists_qual_bonus) * 0.25))
    # Priority-1 `Herald_of_Ash.txt:54-59, 216-217`: Herald of Ash deals no Hit damage and Ignites as unscalable
    # Fire Overkill damage. `Lightning Attunement` (50% less Cold and Fire) and `Cold Attunement` (50% less Fire
    # and Lightning) halve Fire Overkill ignite base; `Elemental Focus` prevents Ignites altogether (0.0).
    _hoa_sup_mult = (
        (0.0 if "Elemental Focus" in her_sups_set else (her_less_non_light * her_less_non_cold))
        if eff_herald_mode == "ash"
        else 1.0
    )
    hoa_overkill_frac_cl = (
        min(0.49 + _hoa_q_add / 100.0, (29.0 + float(hoa_lv) + _hoa_q_add) / 100.0) * _hoa_sup_mult
        if (eff_herald_mode == "ash" or _coming_calamity_on)
        else 0.0
    )

    # Explicit skill-scoped radii (metres) — SA supports NEVER affect EE/Heralds; BoN supports ONLY affect BoN & Grasp!
    # Priority-1 datamined base radii:
    # - Grasp of Darkness (`Blade_of_Night.txt:175-177`): 1.8m
    # - Herald of Ice (`Herald_of_Ice.txt:125-127, 142-146`): 1.6m base + 0.4m at 20Q = 2.0m
    # - Herald of Ash (`Herald_of_Ash.txt:57, 220`): 1.2m
    # Modeled geometric assumptions (no single circular radius in P1 datamine; labeled in `mapping_score_assumptions`):
    # - Shadow Assault strike / Shade Dash strip: 1.55m * sqrt(sa_aoe_mult)
    # - Blade of Night Ambush ("wide swathe") / Normal cleave: 2.15m / 1.55m * sqrt(bon_aoe_mult)
    # - Elemental Expression (explosion/wave/bolt): 2.10m * sqrt(global_aoe_mult)
    her_aoe_inc_add = (
        45.0 if "Magnified Area II" in her_sups_set else (35.0 if "Magnified Area I" in her_sups_set else 0.0)
    )
    herald_aoe_mult = max(0.25, 1.0 + (inc_aoe_global_pct + her_aoe_inc_add) / 100.0)
    # Shadow Assault Ambush Dash & Shade Dash use a narrow directional capsule (`w_sa_dash_m = 0.70 * sqrt(aoe)`),
    # while non-dash normal SA strikes use a compact circular splash (`r_sa_m = 1.15 * sqrt(aoe)`).
    r_sa_m = 1.15 * math.sqrt(sa_aoe_mult)
    w_sa_dash_m = 0.70 * math.sqrt(sa_aoe_mult)
    r_bon_amb_m = 2.15 * math.sqrt(bon_aoe_mult)
    r_bon_norm_m = 1.55 * math.sqrt(bon_aoe_mult)
    r_grasp_m = 1.80 * math.sqrt(bon_aoe_mult)
    r_ee_m = 2.10 * math.sqrt(global_aoe_mult) * float(ee_prof.get("ee_clear_radius_mult", 1.0))
    trampletoe_overkill_frac = float(g.get("trampletoe_overkill_frac", 0.0))
    trampletoe_radius_m = 2.0
    volatile_shades_radius_m = 1.60 * math.sqrt(global_aoe_mult)
    # Frozen Spite (`Frozen_Spite.txt:45-55`): ONLY active when actually socketed on the active clearing skill!
    # Fires 3 Ice Fragments after 1.5s detonation delay with 1.5m explosion radius dealing 10% slain Max Life as Cold.
    frozen_spite_socketed = bool(skill_bar_cfg.get("frozen_spite_socketed", False))
    frozen_spite_hit_frac = (
        0.10 * _res_mult("cold", is_crit=False, rakiata_on=False, boss_ele_res=0.25, is_clear=True)
        if frozen_spite_socketed
        else 0.0
    )
    frozen_spite_radius_m = 1.50 * math.sqrt(global_aoe_mult)
    # Item-granted Herald via Lament Amulet has 0% quality (`CalcSetup.lua:2038`).
    _herald_q_eff = 0 if _eff_am_low == "lament_herald" else (20 + fists_qual_bonus)
    # `Herald_of_Ice.txt:141-146`: 1.6m base + 0.02m per quality (+0.4m at 20Q = 2.0m).
    r_hoi_m = (1.60 + 0.02 * float(_herald_q_eff)) * math.sqrt(herald_aoe_mult)
    # `Herald_of_Thunder.txt:21-26`: 3 base bolts + 0.1 per quality (+2 at 20Q = 5 bolts).
    hot_bolts_per_kill = float(3 + int(_herald_q_eff * 0.1))
    r_hoa_m = 1.20 * math.sqrt(herald_aoe_mult)
    r_hob_m = 1.50 * math.sqrt(herald_aoe_mult)  # `Herald_of_Blood.txt:121-123`
    r_hoc_m = (2.00 + 0.02 * float(fists_qual_bonus)) * math.sqrt(
        herald_aoe_mult
    )  # `Herald_of_Chayula.txt:78-79,95-99`

    _shroud_sups_set = set(skill_bar_cfg.get("shroud_sups") or ())
    shroud_max_uses_cl = 2 if ("Second Wind I" in _shroud_sups_set or "Second Wind II" in _shroud_sups_set) else 1

    def _run_pack_ttk_clear_sim(
        coord_scale: float,
        *,
        record_shared_ledgers: bool,
        reset_mode: Literal["break_on_use", "non_ambush_only", "never"] = shroud_reset_mode,
        entry_dist_m: float = bon_entry_dist_m,
        hp_scale: float = 1.0,
        freeze_threshold_scale: float = 1.0,
        roll_rng: random.Random | None = None,
        shared_crit: bool = False,
        minimum_roll: bool = False,
        template: tuple[tuple[str, float, float, float, float], ...] = _PACK_TEMPLATE,
    ) -> dict:
        """Honest discrete 10-enemy Pack-TTK simulator shared identically by Shadow Assault AND Blade of Night.

        - Every hit is CAPPED to each living enemy's remaining HP (ZERO overkill credited).
        - Stops immediately when all 10 enemies are dead (ZERO post-kill swings, mana spend, leech, echoes, or procs).
        - Delayed Shade Dash echoes fire strictly AFTER player Final Strike resolves and ONLY if living enemies remain.
        - Per-target Grasp of Darkness explodes ONLY on engulfed enemies that die or Freeze, overlapping ONLY other
          currently-living enemies within ``1.8m * sqrt(bon_aoe_mult)``; Remnants collected conservatively.
        - Surviving packs (not cleared within ``_MAX_PACK_SWINGS``) get ZERO free kills and pay honest
          ``eff_pack_t = actual_pack_t / max(0.05, cleared_hp_frac)`` penalty.
        """
        if (
            _USE_CPP_PACK_CLEAR
            and step_ee_cooldown_prob is _ORIG_STEP_EE_COOLDOWN_PROB
            and roll_rng is None
            and (not record_shared_ledgers or (cl_mana.now_t == 0.0 and cl_mana.total_spent == 0.0))
            and (_inv_accel._load_combat_accel() is not None)
        ):
            _pt_arr, _pt_n = _inv_accel.pack_enemy_template(template)
            _pinp = _inv_accel.PackClearInput(
                n_tmpl=_pt_n,
                tmpl_cap=len(_pt_arr),
                max_pack_swings=_MAX_PACK_SWINGS,
                clear_mode=2
                if eff_clear_mode == "whirling_blades"
                else (1 if eff_clear_mode == "blade_of_night" else 0),
                herald_mode=_inv_accel._HERALD_MAP.get(eff_herald_mode, 0),
                reset_mode=_inv_accel._RESET_MAP.get(reset_mode, 0),
                record_shared_ledgers=1 if record_shared_ledgers else 0,
                ho_chayula_active=1 if ho_chayula_active else 0,
                ring_polcirkeln=1 if ring_polcirkeln else 0,
                has_wither_disint=1 if has_wither_disint else 0,
                compensated_sum=1 if _inv_accel._USE_COMPENSATED_SUM else 0,
                coord_scale=float(coord_scale),
                entry_dist_m=float(entry_dist_m),
                hp_scale=float(hp_scale),
                freeze_threshold_scale=float(freeze_threshold_scale),
                pack_total_hp=float(_PACK_TOTAL_HP),
                cl_mon_life=float(cl_mon_life),
                cl_ail_th=float(cl_ail_th),
                cl_poise_th=float(cl_poise_th),
                melee_reach_m=float(_MELEE_REACH_M),
                player_base_move_mps=float(_PLAYER_BASE_MOVE_MPS),
                shade_echo_delay_s=float(_SHADE_ECHO_DELAY_S),
                remnant_max_collect=float(_REMNANT_MAX_COLLECT_PER_PACK),
                remnant_pickup_rate=float(_REMNANT_CONSERVATIVE_PICKUP_RATE),
                clear_travel_dt=float(clear_travel_dt),
                clear_shroud_dt=float(clear_shroud_dt),
                freeze_dmg_scale=sc._FREEZE_DMG_SCALE,
                chill_eff_frac=sc._CHILL_EFF_FRAC,
                chill_min_mag=sc._CHILL_MIN_MAG,
                shock_chance_mult_c=sc._SHOCK_CHANCE_MULT,
                leech_hit_cap=float(mech.LEECH_HIT_DAMAGE_CAP),
                leech_res_mod=_inv_accel._LEECH_RES_MOD_82,
                base_mana_regen_pct_per_s=float(mech.BASE_MANA_REGEN_PCT_PER_S),
                chill_mag_mult=max(0.1, 1.0 + agg["chill_mag"] / 100.0),
                shock_chance_mult=max(0.1, 1.0 + agg["shock_chance_inc"] / 100.0),
                cl_frz_mult_base=float(cl_frz_mult_base),
                conflux_ele_more=float(_conflux_ele_more),
                fire_res_mult_clear=float(
                    _res_mult("fire", is_crit=False, rakiata_on=False, boss_ele_res=0.25, is_clear=True)
                )
                if (eff_herald_mode == "ash" or _coming_calamity_on)
                else 0.0,
                clear_hit_chance=float(clear_hit_chance),
                mana_max=float(mana),
                mreg_not_low_extra=float(_mreg_not_low_extra),
                regen_mult_high=float(_regen_mult_high),
                regen_mult_low=float(_regen_mult_low),
                flask_rate_high=float(_flask_rate_high),
                flask_rate_low=float(_flask_rate_low),
                lav_base_mps=float(lav_base_mps),
                flask_rec_inc_tot=float(flask_rec_inc_tot),
                tot_mreg_pct=float(tot_mreg_pct),
                keystone_mana_rec_mult=float(keystone_mana_rec_mult),
                leech_frac=float(leech_frac),
                leech_amount_mult=float(leech_amount_mult),
                instant_leech_frac=float(instant_leech_frac),
                has_celestial=1 if has_celestial else 0,
                max_dark=float(max_dark),
                dark_eff_factor=float(dark_eff_factor),
                dark_more=float(dark_more),
                dark_tort_dmg_scale=float(dark_tort_dmg_scale),
                shades_total=int(shades_total),
                shade_dur=float(shade_dur),
                shroud_shade_dur=float(shroud_shade_dur),
                shroud_max_uses_cl=int(shroud_max_uses_cl),
                shroud_cd=float(shroud_cd),
                shroud_cost=float(shroud_cost),
                sa_has_lunaris=1 if _sa_has_lunaris else 0,
                sa_can_ailment=1 if _sa_can_ailment else 0,
                has_crescendo2=1 if has_crescendo2 else 0,
                player_low_life=1 if player_low_life else 0,
                bon_present=1 if bon_sp is not None else 0,
                bon_can_ail=1 if bon_can_ail else 0,
                bon_has_ice_bite2=1 if bon_has_ice_bite2 else 0,
                bon_has_execute2=1 if bon_has_execute2 else 0,
                bon_has_execute3=1 if bon_has_execute3 else 0,
                bon_has_momentum=1 if bon_has_momentum else 0,
                bon_frz_more=float(bon_frz_more),
                bon_cost=float(bon_cost),
                bon_dt_amb=float(bon_dt_amb),
                bon_dt_norm=float(bon_dt_norm),
                r_bon_amb_m=float(r_bon_amb_m),
                r_bon_norm_m=float(r_bon_norm_m),
                r_grasp_m=float(r_grasp_m),
                bon_amb_1w_base=float(bon_amb_1w_base),
                bon_amb_1w_ib_base=float(bon_amb_1w_ib_base),
                bon_amb_c_base=float(bon_amb_c_base),
                bon_amb_c_ib_base=float(bon_amb_c_ib_base),
                bon_amb_p_base=float(bon_amb_p_base),
                bon_amb_l_base=float(bon_amb_l_base),
                bon_norm_1=float(bon_norm_1),
                bon_norm_1_ib=float(bon_norm_1_ib),
                bon_norm_c=float(bon_norm_c),
                bon_norm_c_ib=float(bon_norm_c_ib),
                bon_norm_p=float(bon_norm_p),
                bon_norm_l=float(bon_norm_l),
                bon_pc_amb=float(bon_pc_amb),
                bon_pc_norm=float(bon_pc_norm),
                cl_grasp_hit_val=float(cl_grasp_hit_val),
                cl_grasp_hit_ib_val=float(cl_grasp_hit_ib_val),
                cl_grasp_cold_val=float(cl_grasp_cold_val),
                cl_grasp_cold_ib_val=float(cl_grasp_cold_ib_val),
                sa_cost=float(sa_cost),
                clear_sa_dt_nonfinal=float(clear_sa_dt_nonfinal),
                clear_sa_dt_final=float(clear_sa_dt_final),
                clear_shade_dt=float(clear_shade_dt),
                r_sa_m=float(r_sa_m),
                w_sa_dash_m=float(w_sa_dash_m),
                anc_clear_mult=float(anc_clear_mult),
                clear_hit_amb=float(clear_hit_amb),
                clear_phys_amb=float(clear_phys_amb),
                clear_l_amb=float(clear_l_amb),
                clear_c_amb=float(clear_c_amb),
                clear_pc_amb=float(clear_pc_amb),
                clear_hit_norm=float(clear_hit_norm),
                clear_phys_norm=float(clear_phys_norm),
                clear_l_norm=float(clear_l_norm),
                clear_c_norm=float(clear_c_norm),
                clear_pc_norm=float(clear_pc_norm),
                clear_shade_hit=float(clear_shade_hit),
                clear_shade_c=float(clear_shade_c),
                base_bleed_chance=float(_base_bleed_chance),
                ambush_bleed_hands=int(_ambush_bleed_hands),
                use_ee=1 if use_ee else 0,
                ee_cost=float(ee_cost),
                ee_cd_s=float(ee_cd_s),
                ee_clear_hit=float(ee_clear_hit),
                r_ee_m=float(r_ee_m),
                herald_ice_hit=float(herald_ice_hit),
                r_hoi_m=float(r_hoi_m),
                hoa_overkill_frac_cl=float(hoa_overkill_frac_cl),
                r_hoa_m=float(r_hoa_m),
                herald_thunder_hit=float(herald_thunder_hit),
                hot_bolts_per_kill=float(hot_bolts_per_kill),
                herald_blood_base_hit=float(herald_blood_base_hit),
                hob_blood_loss_frac=float(hob_blood_loss_frac),
                r_hob_m=float(r_hob_m),
                hoc_decay_per_hit=float(hoc_decay_per_hit),
                hoc_dmg_per_decay=float(hoc_dmg_per_decay),
                r_hoc_m=float(r_hoc_m),
                trampletoe_overkill_frac=float(trampletoe_overkill_frac),
                trampletoe_radius_m=float(trampletoe_radius_m),
                shroud_volatile_hit=float(shroud_volatile_hit),
                sa_volatile_hit=float(sa_volatile_hit),
                volatile_shades_radius_m=float(volatile_shades_radius_m),
                frozen_spite_hit_frac=float(frozen_spite_hit_frac),
                frozen_spite_radius_m=float(frozen_spite_radius_m),
                shroud_shades_volatile=int(shroud_shades_volatile),
                sa_shades_volatile=int(sa_shades_volatile),
                tmpl=_pt_arr,
                stealth_blocked_by_minion=(2 if chayula_shared_teachings else 1) if stealth_blocked_by_minion else 0,
                wb_clear_cost=float(_wb_cost),
                wb_clear_dt=float(_wb_boss_dt),
                wb_clear_n_proj_norm=int(_wb_n_proj_norm),
                wb_clear_n_proj_amb=int(_wb_n_proj_amb),
                wb_clear_hit_1=float(_wb_hit_clear_1),
                r_wb_m=float(r_wb_m),
                use_blade_vortex=1 if eff_use_blade_vortex else 0,
                bv_clear_hit_1=float(_bv_blade_hit_clear),
                r_bv_m=float(r_bv_m),
                hoc_wrath_clear_dt=float(hoc_wrath_clear_dt),
                necrolyte_decay_spread=float(hoc_necrolyte_spread),
                coming_calamity_tri=1 if _coming_calamity_on else 0,
                midnight_zenith_hit=float(_mz_hit_clear),
                midnight_zenith_r_m=float(mz_clear_r_m),
                meta_mode_id=int(_meta_mode_id),
                meta_energy_mult=float(_meta_energy_mult),
                meta_comet_single_cost=float(meta_comet_single_cost),
                meta_comet_clear_hit=float(_meta_comet_clear_hit),
                meta_comet_radius_m=float(_meta_comet_radius_m),
                meta_ignite_unmit_mult=float(_meta_ignite_unmit_mult),
                meta_clear_crit_chance=float(clear_hit_chance * clear_pc_norm),
                meta_coc_crit_ratio=float(_meta_coc_crit_ratio_norm),
                meta_clear_light_frac=float(clear_l_norm / max(1e-9, clear_hit_norm)),
                meta_clear_fire_frac=float(clear_f_pre_norm / max(1e-9, clear_hit_norm)),
                ignite_chance_mult_c=float(sc._IGNITE_CHANCE_MULT),
                ignite_chance_mult_cl=float(ail.ignite_chance_mult),
                bv_extract_dt=float(_bv_extract_dt),
                bv_mana_per_s=float(_bv_mana_per_s),
                bv_max_hits=float(_bv_max_hits_boss),
                r_bv_ext_m=float(r_bv_ext_m),
                bv_impales_per_blade=int(_bv_impales_per_blade),
                wb_impales_per_hit=int(_wb_impales_per_hit_clear),
                sa_oisins_oath=1 if _sa_oisins_oath else 0,
                bon_oisins_oath=1 if bon_has_oisins_oath else 0,
                sa_breachlords_rift=1 if _sa_breachlords_rift else 0,
                bon_breachlords_rift=1 if bon_has_breachlords_rift else 0,
                fully_broken_dur_s=float(mech.FULLY_BROKEN_ARMOUR_DURATION_S),
                fully_broken_taken_inc=float(mech.FULLY_BROKEN_ARMOUR_PHYS_TAKEN_INC),
                clear_ele_amb=float(clear_ele_amb),
                clear_ele_norm=float(clear_ele_norm),
                bon_amb_ele_base=float(bon_amb_ele_base),
                bon_amb_ele_ib_base=float(bon_amb_ele_ib_base),
                bon_norm_ele=float(bon_norm_ele),
                bon_norm_ele_ib=float(bon_norm_ele_ib),
                bon_amb_p_half_base=float(bon_amb_p_half_base),
                bon_amb_p_unmit_base=float(bon_amb_p_unmit_base),
                bon_norm_p_half=float(bon_norm_p_half),
                bon_norm_p_unmit=float(bon_norm_p_unmit),
                clear_phys_amb_half=float(clear_phys_amb_half),
                clear_phys_amb_unmit=float(clear_phys_amb_unmit),
                clear_phys_norm_half=float(clear_phys_norm_half),
                clear_phys_norm_unmit=float(clear_phys_norm_unmit),
                clear_shade_phys=float(clear_shade_phys),
                clear_shade_phys_half=float(clear_shade_phys_half),
                clear_shade_phys_unmit=float(clear_shade_phys_unmit),
                clear_shade_l=float(clear_shade_l),
            )
            _pres = _inv_accel.run_pack_clear_cpp(
                _pinp,
                ho_chayula_active=bool(ho_chayula_active),
                pack_total_hp=float(_PACK_TOTAL_HP),
                hp_scale=float(hp_scale),
                cl_mana=cl_mana if record_shared_ledgers else None,
                paid_casts=paid_casts if record_shared_ledgers else None,
                failed_casts=failed_casts if record_shared_ledgers else None,
                mana_spend_by_skill=mana_spend_by_skill if record_shared_ledgers else None,
                tmpl_arr=_pt_arr,
            )
            if _pres is not None:
                return _pres

        m_ledger = (
            cl_mana
            if record_shared_ledgers
            else sc.LeechSustainLedger(
                pool_max=float(mana),
                pct_regen_per_s=mech.BASE_MANA_REGEN_PCT_PER_S,
                regen_rate_mult=_regen_mult_high,
                recovery_rate_mult=keystone_mana_rec_mult,
                leech_pct=leech_frac,
                leech_amount_mult=leech_amount_mult,
                instant_leech_frac=instant_leech_frac,
                monster_level=82,
                laviangas_base_mps=lav_base_mps,
                flask_recovery_inc_pct=flask_rec_inc_tot,
                mana_regen_inc_pct=tot_mreg_pct,
                has_celestial_concoction=has_celestial,
            )
        )

        def _adv_m(t_s: float) -> None:
            if _mreg_not_low_extra != 0.0:
                if m_ledger.cur > _mana_low_thresh_init:
                    m_ledger.regen_rate_mult = _regen_mult_high
                    m_ledger.flask_rate_s = _flask_rate_high
                else:
                    m_ledger.regen_rate_mult = _regen_mult_low
                    m_ledger.flask_rate_s = _flask_rate_low
            m_ledger.advance_to(t_s)

        def _spend_m(t_s: float, cost: float) -> bool:
            _adv_m(t_s)
            c = max(0.0, float(cost))
            if m_ledger.cur < c - 1e-9:
                m_ledger.oom_events += 1
                m_ledger.total_drain_deficit += max(0.0, c - m_ledger.cur)
                m_ledger.min_pool = min(m_ledger.min_pool, m_ledger.cur)
                return False
            return m_ledger.spend(t_s, c)

        t_cur = 0.0
        dark_cur = float(max_dark)
        # [rem_dur_s, ready_at_t, volatile explosion hit (0.0 iff creator lacks Volatile Shades), at_pack (1.0 iff on Pack N)]
        # `Shroud.txt:48-51` creates Shades at your previous location (`at_pack = 0.0`); carried-over Shades from
        # Pack N-1 also start `at_pack = 0.0` until `Shadow Assault` Final Strike's Shade Dash teleports them onto Pack N.
        shades_cur: list[list[float]] = []
        bv_blades_dur: list[float] = []
        bv_last_created_t = -1e9

        def _decay_vol(shs: list[list[float]], dt_s: float) -> tuple[list[list[float]], list[float]]:
            kept: list[list[float]] = []
            expired: list[float] = []
            for s_r, s_rd, s_v, s_at in shs:
                if s_r - dt_s > 1e-9:
                    kept.append([s_r - dt_s, s_rd, s_v, s_at])
                elif s_v > 0.0 and s_at > 0.5:
                    expired.append(s_v)
            return kept, expired

        ee_ev_cur: list[tuple[float, float]] = []
        rec_nc: list[tuple[float, float]] = [(0.0, 0.0)]
        hot_bolts_rem = 0.0
        ib_until_t = -1.0
        prev_remnants_dropped = 0
        # Persist Shroud uses, cooldown, and Stealth state across packs & travel (`Shroud.txt:13,24-25`, `Keywords.txt:7317-7329`)
        shroud_uses_cl = shroud_max_uses_cl
        shroud_rech_cl = 0.0
        in_stealth_cl = False
        m_shroud_casts = 0
        m_shroud_resets = 0
        m_momentum_procs = 0

        def _adv_shroud_cd(dt_s: float) -> None:
            nonlocal shroud_uses_cl, shroud_rech_cl
            if dt_s <= 0.0 or in_stealth_cl or shroud_uses_cl >= shroud_max_uses_cl:
                return
            shroud_rech_cl += dt_s
            while shroud_uses_cl < shroud_max_uses_cl and shroud_rech_cl >= shroud_cd - 1e-9:
                shroud_rech_cl -= shroud_cd
                shroud_uses_cl += 1
            if shroud_uses_cl >= shroud_max_uses_cl:
                shroud_rech_cl = 0.0

        def _maybe_reset_shroud_on_kill(*, is_ambush_swing: bool, is_meas: bool, source_skill: str = "primary") -> None:
            nonlocal shroud_uses_cl, shroud_rech_cl, m_shroud_resets
            if not can_reset_shroud_on_kill(
                shroud_uses=shroud_uses_cl,
                in_stealth=in_stealth_cl,
                reset_mode=reset_mode,
                is_ambush_swing=is_ambush_swing,
                source_skill=source_skill,
            ):
                return
            shroud_uses_cl = 1
            shroud_rech_cl = 0.0
            if is_meas:
                m_shroud_resets += 1

        def _p_rc(now_t: float) -> float:
            cutoff = now_t - 4.0 - 1e-9
            while rec_nc and rec_nc[0][0] < cutoff:
                rec_nc.pop(0)
            p_none = 1.0
            for _, p_n in rec_nc:
                p_none *= p_n
                if p_none <= 1e-12:
                    return 1.0
            return max(0.0, min(1.0, 1.0 - p_none))

        # Measured counters (packs 2..5 = 4 steady-state packs after 2 warm-up packs)
        m_cap_primary = 0.0
        m_cap_shade = 0.0
        m_cap_grasp = 0.0
        m_cap_herald = 0.0
        m_cap_herald_chayula = 0.0
        m_cap_ee = 0.0
        m_cap_extra = 0.0
        m_cap_vol_shades = 0.0
        m_raw_primary = 0.0
        m_raw_shade = 0.0
        m_raw_grasp = 0.0
        m_raw_herald = 0.0
        m_raw_ee = 0.0
        m_raw_extra = 0.0
        m_trampletoe_procs = 0
        m_volatile_shades_procs = 0
        m_frozen_spite_procs = 0
        m_meta_comet_clear_procs = 0
        m_cap_meta_comet = 0.0
        m_bv_blades_created = 0
        m_cap_bv_clear = 0.0
        clear_meta_energy = 0.0
        _meta_clear_light_frac = float(clear_l_norm / max(1e-9, clear_hit_norm))
        _meta_clear_fire_frac = float(clear_f_pre_norm / max(1e-9, clear_hit_norm))
        _meta_clear_crit_ch = float(clear_hit_chance * clear_pc_norm)
        _cl_shock_chance_mult_meta = max(0.1, 1.0 + agg["shock_chance_inc"] / 100.0)
        m_eff_time = 0.0
        m_actual_time = 0.0
        m_mana_spend = 0.0
        m_packs_cleared = 0
        m_whites_killed = 0
        m_magics_killed = 0
        m_rares_killed = 0
        m_surviving_hp_frac_sum = 0.0
        m_swings_sum = 0
        ice_events = {
            "freezes_before_kill": 0,
            "freezes_on_kill": 0,
            "non_herald_shatters": 0,
            "packs_with_non_rare_shatter": 0,
            "white_shatters": 0,
            "magic_shatters": 0,
            "rare_shatters": 0,
            "damaging_ice_explosions": 0,
            "ice_hits": 0,
            "ash_overkills": 0,
            "damaging_ash_explosions": 0,
            "ash_explosions": 0,
            "ash_hits": 0,
            "packs_with_herald_damage": 0,
            "thunder_bolts": 0.0,
            "blood_explosions": 0,
            "damaging_blood_explosions": 0,
            "blood_hits": 0,
            **(
                {
                    "chayula_explosions": 0,
                    "damaging_chayula_explosions": 0,
                    "chayula_hits": 0,
                    "chayula_decay_consumed": 0.0,
                    "packs_with_chayula_damage": 0,
                }
                if ho_chayula_active
                else {}
            ),
        }
        m_earned_grasp_sum = 0
        m_grasp_overlap_hits_sum = 0
        m_remnants_collected_sum = 0.0
        m_shade_echoes_fired = 0
        m_shade_echoes_skipped_dead = 0
        ambush_dmg_sample = 0.0
        ambush_dark_sample = dark_more
        least_ambush_mult = math.inf
        packs_with_secondary_damage = 0

        for pack_i in range(6):
            # At doubled threshold alone, test isolated packs with no Ice Bite carried in.
            if freeze_threshold_scale > hp_scale:
                ib_until_t = -1.0
            meas = pack_i >= 2
            herald_before = m_cap_herald
            hoc_before = m_cap_herald_chayula
            grasp_before = m_cap_grasp
            extra_before = m_cap_extra
            pack_start_t = t_cur

            # 1. Travel to next pack (Darkness Remnants collected CONSERVATIVELY ONLY from earned prior-pack drops!)
            rem_collected = (
                min(_REMNANT_MAX_COLLECT_PER_PACK, _REMNANT_CONSERVATIVE_PICKUP_RATE * float(prev_remnants_dropped))
                if (eff_clear_mode == "blade_of_night" and prev_remnants_dropped > 0)
                else 0.0
            )
            if meas:
                m_remnants_collected_sum += rem_collected
            dark_cur = min(float(max_dark), dark_cur + 3.0 * rem_collected + 3.0 * _p_rc(t_cur) * clear_travel_dt)
            t_cur += clear_travel_dt
            _adv_m(t_cur)
            _adv_shroud_cd(clear_travel_dt)
            if shades_cur:
                # Carried-over Shades remain at Pack N-1 (`at_pack = 0.0`) until a Final Strike teleports them to Pack N.
                shades_cur = [
                    [s_r - clear_travel_dt, s_rd, s_v, 0.0]
                    for s_r, s_rd, s_v, _s_at in shades_cur
                    if s_r - clear_travel_dt > 1e-9
                ]

            # Build fresh 10-enemy pack for this encounter
            enemies: list[dict] = [
                {
                    "rarity": rar,
                    "max_hp": hp_m * cl_mon_life * hp_scale,
                    "hp": hp_m * cl_mon_life * hp_scale,
                    "ail_th": ail_m * cl_ail_th,
                    "poise_th": ail_m * cl_poise_th * freeze_threshold_scale,
                    "x": px * coord_scale,
                    "y": py * coord_scale,
                    "engulfed": False,
                    "grasp_exploded": False,
                    "cum_cold": 0.0,
                    "freeze_buildup": 0.0,
                    "frozen": False,
                    "chilled": False,
                    "killed_by": None,
                    "shock_prob": 0.0,
                    "bleed_prob": 0.0,
                    "blood_loss": 0.0,
                    "herald_processed": False,
                    "chayula_herald_processed": False,
                    "trampletoe_processed": False,
                    "frozen_spite_processed": False,
                    "decay": 0.0,
                    "overkill": 0.0,
                    "impales": 0,
                    "ignites": [],
                    "armour_broken_frac": 0.0,
                    "armour_break_until_t": -1.0,
                    "fully_broken_cl": False,
                    "fully_broken_until_t": -1.0,
                }
                for rar, hp_m, ail_m, px, py in template
            ]

            # 2. Shroud dash into pack entry point `(0, -entry_dist_m)` (ONLY when ready & not in Stealth!)
            px_cur, py_cur = 0.0, -max(0.0, float(entry_dist_m))
            pending_vol_shades: list[float] = []
            if not stealth_blocked_by_minion and not in_stealth_cl and shroud_uses_cl >= 1:
                if _spend_m(t_cur, shroud_cost):
                    if record_shared_ledgers:
                        paid_casts["shroud_clear"] += 1
                        mana_spend_by_skill["shroud_clear"] += shroud_cost
                    if meas:
                        m_mana_spend += shroud_cost
                        m_shroud_casts += 1
                    shroud_uses_cl -= 1
                    dark_cur = min(float(max_dark), dark_cur + 10.0 + 3.0 * _p_rc(t_cur) * clear_shroud_dt)
                    t_cur += clear_shroud_dt
                    _adv_m(t_cur)
                    _adv_shroud_cd(clear_shroud_dt)
                    if shades_cur:
                        shades_cur, _exp_v = _decay_vol(shades_cur, clear_shroud_dt)
                        pending_vol_shades.extend(_exp_v)
                    if (eff_clear_mode != "blade_of_night" or shroud_shades_volatile) and shades_total > 0:
                        if len(shades_cur) >= shades_total:
                            _ev = shades_cur.pop(0)
                            if _ev[2] > 0.0 and _ev[3] > 0.5:
                                pending_vol_shades.append(_ev[2])
                        # `Shroud.txt:48-51`: Shroud creates the Shade at your previous location (off-pack, `at_pack = 0.0`).
                        shades_cur.append([shroud_shade_dur, t_cur, shroud_volatile_hit, 0.0])
                    in_stealth_cl = True
                elif record_shared_ledgers:
                    failed_casts["shroud_clear"] += 1
            elif stealth_blocked_by_minion and eff_clear_mode != "whirling_blades":
                # Without Stealth Shroud dash (`Order of the Keepers` minion breaks Stealth), closing into pack melee
                # takes either Dreamer's Path dash animation (`Shared Teachings`, 1.0s CD) or walking the 3.0m gap.
                _close_dt = clear_shroud_dt if chayula_shared_teachings else (3.0 / _PLAYER_BASE_MOVE_MPS)
                dark_cur = min(float(max_dark), dark_cur + 3.0 * _p_rc(t_cur) * _close_dt)
                t_cur += _close_dt
                _adv_m(t_cur)
                _adv_shroud_cd(_close_dt)
                if shades_cur:
                    shades_cur, _exp_v = _decay_vol(shades_cur, _close_dt)
                    pending_vol_shades.extend(_exp_v)

            pack_remnants_dropped = 0
            pack_swings = 0
            combo_step = 0

            def _apply_dmg(
                e: dict,
                dmg: float,
                src: str,
                cold_part: float = 0.0,
                *,
                frz_mult: float = cl_frz_mult_base,
                _meas: bool = meas,
                now_t: float = -1.0,
            ) -> bool:
                """Apply capped damage to a living enemy; returns True if enemy died on this hit."""
                nonlocal m_cap_primary, m_cap_shade, m_cap_grasp, m_cap_herald, m_cap_ee, m_cap_extra
                nonlocal m_raw_primary, m_raw_shade, m_raw_grasp, m_raw_herald, m_raw_ee, m_raw_extra
                nonlocal clear_meta_energy
                if dmg <= 0.0 or e["hp"] <= 1e-9:
                    return False
                applied = min(e["hp"], dmg)
                e["hp"] -= applied
                if ho_chayula_active and hoc_decay_per_hit > 0.0 and src in ("primary", "shade", "grasp"):
                    e["decay"] += hoc_decay_per_hit
                was_frozen = bool(e["frozen"])
                if cold_part > 0.0 and src not in ("herald", "extra"):
                    e["cum_cold"] += cold_part
                    e["freeze_buildup"] += mech.freeze_buildup_fraction(
                        cold_part, e["poise_th"], frz_mult, boss_threshold_mult=1.0
                    )
                    if not e["frozen"] and e["freeze_buildup"] >= 1.0 - 1e-9:
                        if _meas:
                            ice_events["freezes_before_kill" if e["hp"] > 1e-9 else "freezes_on_kill"] += 1
                        e["frozen"] = True
                        _clear_has_rift = (
                            bon_has_breachlords_rift
                            if eff_clear_mode == "blade_of_night"
                            else (_sa_breachlords_rift if eff_clear_mode == "shadow_assault" else False)
                        )
                        if _clear_has_rift and src in ("primary", "shade"):
                            _t_ev = max(0.0, now_t)
                            _e_fb_now = e["fully_broken_cl"] and (_t_ev < e["fully_broken_until_t"] - 1e-9)
                            if not _e_fb_now:
                                if e["fully_broken_cl"]:
                                    e["fully_broken_cl"] = False
                                    e["fully_broken_until_t"] = -1.0
                                if e["armour_broken_frac"] > 0.0 and _t_ev >= e["armour_break_until_t"] - 1e-9:
                                    e["armour_broken_frac"] = 0.0
                                    e["armour_break_until_t"] = -1.0
                                _rar_ab_m = 3.0 if e["rarity"] == "white" else (2.0 if e["rarity"] == "magic" else 1.0)
                                e["armour_broken_frac"] += 0.50 * _rar_ab_m
                                if e["armour_broken_frac"] >= 1.0 - 1e-9:
                                    e["armour_broken_frac"] = 0.0
                                    e["armour_break_until_t"] = -1.0
                                    e["fully_broken_cl"] = True
                                    e["fully_broken_until_t"] = _t_ev + mech.FULLY_BROKEN_ARMOUR_DURATION_S
                                else:
                                    e["armour_break_until_t"] = _t_ev + mech.FULLY_BROKEN_ARMOUR_DURATION_S
                    if ring_polcirkeln and not e["chilled"]:
                        _cm = mech.chill_magnitude(
                            cold_part,
                            e["ail_th"] * freeze_threshold_scale,
                            max(0.1, 1.0 + agg["chill_mag"] / 100.0),
                        )
                        if _cm > 0.0:
                            e["chilled"] = True
                if _meta_mode_id != 0 and src in ("primary", "ee"):
                    _e_pow = 5.0 if e["rarity"] == "rare" else (2.0 if e["rarity"] == "magic" else 1.0)
                    _can_ail_cl = (
                        True
                        if src == "ee"
                        else (bon_can_ail if eff_clear_mode == "blade_of_night" else _sa_can_ailment)
                    )
                    if _meta_mode_id == 1:
                        if not was_frozen and e["frozen"]:
                            clear_meta_energy += 10.0 * _e_pow * _meta_energy_mult
                        if _can_ail_cl and _meta_clear_light_frac > 0.0 and e["ail_th"] > 0.0:
                            _l_h = dmg * _meta_clear_light_frac
                            _p_sh = mech.shock_chance(_l_h, e["ail_th"], _cl_shock_chance_mult_meta)
                            clear_meta_energy += _p_sh * _e_pow * _meta_energy_mult
                        if _can_ail_cl and _meta_clear_fire_frac > 0.0 and e["ail_th"] > 0.0:
                            _f_h = dmg * _meta_clear_fire_frac
                            _p_ig = min(1.0, sc._IGNITE_CHANCE_MULT * (_f_h / e["ail_th"]) * ail.ignite_chance_mult)
                            _ign_e = min(_e_pow * (_f_h * _meta_ignite_unmit_mult) / e["ail_th"], _e_pow)
                            clear_meta_energy += _p_ig * _ign_e * _meta_energy_mult
                    elif _meta_mode_id == 2 and e["ail_th"] > 0.0 and _meta_clear_crit_ch > 0.0:
                        _cr_e = min(_e_pow * (dmg * _meta_coc_crit_ratio_norm) / e["ail_th"], _e_pow)
                        clear_meta_energy += _meta_clear_crit_ch * _cr_e * _meta_energy_mult
                if _meas:
                    if src == "primary":
                        m_cap_primary += applied
                        m_raw_primary += dmg
                    elif src == "shade":
                        m_cap_shade += applied
                        m_raw_shade += dmg
                    elif src == "grasp":
                        m_cap_grasp += applied
                        m_raw_grasp += dmg
                    elif src == "herald":
                        m_cap_herald += applied
                        m_raw_herald += dmg
                    elif src == "ee":
                        m_cap_ee += applied
                        m_raw_ee += dmg
                    elif src == "extra":
                        m_cap_extra += applied
                        m_raw_extra += dmg
                if e["hp"] <= 1e-9:
                    e["hp"] = 0.0
                    e["overkill"] = max(e["overkill"], dmg - applied)
                    e["killed_by"] = src
                    if src == "herald":
                        e["herald_processed"] = True
                        e["chayula_herald_processed"] = True
                    return True
                return False

            def _trigger_vol_shades(
                hits: list[float], cx: float, cy: float, _enemies: list[dict] = enemies, _meas: bool = meas
            ) -> None:
                nonlocal m_volatile_shades_procs, m_cap_vol_shades
                for v_hit in hits:
                    if v_hit <= 0.0:
                        continue
                    hit_any = False
                    for o in _enemies:
                        if o["hp"] <= 1e-9:
                            continue
                        if math.hypot(o["x"] - cx, o["y"] - cy) <= volatile_shades_radius_m + 1e-9:
                            if not hit_any:
                                if _meas:
                                    m_volatile_shades_procs += 1
                                hit_any = True
                            before_hp = o["hp"]
                            _apply_dmg(o, v_hit, "extra")
                            if _meas:
                                m_cap_vol_shades += before_hp - o["hp"]

            if pending_vol_shades:
                _trigger_vol_shades(pending_vol_shades, px_cur, py_cur)
                pending_vol_shades = []

            pending_fs: list[tuple[float, float, float, float]] = []

            def _tick_ash(
                start: float,
                end: float,
                _enemies=enemies,
                _pending_fs=pending_fs,
                _meas: bool = meas,
            ) -> None:
                nonlocal m_frozen_spite_procs
                if eff_herald_mode == "ash":
                    for e in _enemies:
                        if e["hp"] > 1e-9 and e["ignites"] and not has_wither_disint:
                            _apply_dmg(e, mech.ignite_damage_over_interval(e["ignites"], start, end), "herald")
                if _pending_fs:
                    # Frozen_Spite.txt:48-55: 3 Ice Fragments detonate after 1.5s delay in 1.5m radius (cannot Freeze).
                    keep_fs: list[tuple[float, float, float, float]] = []
                    for det_t, sx, sy, fs_dmg in _pending_fs:
                        if det_t <= end + 1e-9:
                            frags_hit = 0
                            for o in _enemies:
                                if frags_hit >= 3:
                                    break
                                if o["hp"] <= 1e-9:
                                    continue
                                if math.hypot(o["x"] - sx, o["y"] - sy) <= frozen_spite_radius_m + 1e-9:
                                    if frags_hit == 0 and _meas:
                                        m_frozen_spite_procs += 1
                                    frags_hit += 1
                                    _apply_dmg(o, fs_dmg, "extra")
                        else:
                            keep_fs.append((det_t, sx, sy, fs_dmg))
                    _pending_fs[:] = keep_fs

            def _resolve_earned_grasps_and_heralds(
                now_t: float,
                *,
                _enemies: list[dict] = enemies,
                _meas: bool = meas,
                _pending_fs: list[tuple[float, float, float, float]] = pending_fs,
            ) -> None:
                """Resolve earned per-target Grasp of Darkness chains & non-self-chaining Herald death payoffs."""
                nonlocal pack_remnants_dropped, m_earned_grasp_sum, m_grasp_overlap_hits_sum
                nonlocal ib_until_t, hot_bolts_rem, m_cap_herald_chayula
                nonlocal m_trampletoe_procs, m_frozen_spite_procs
                # A. Earned per-target Grasp of Darkness explosions (BFS queue; each engulfed enemy explodes <= once)
                if eff_clear_mode == "blade_of_night":
                    grasp_q: list[dict] = []
                    for e in _enemies:
                        if e["engulfed"] and not e["grasp_exploded"]:
                            is_dead = e["hp"] <= 1e-9
                            is_frozen = bon_can_ail and e["frozen"]
                            if is_frozen and bon_has_ice_bite2:
                                ib_until_t = max(ib_until_t, now_t + 6.0)
                            if is_dead or is_frozen:
                                e["grasp_exploded"] = True
                                grasp_q.append(e)
                    while grasp_q:
                        src_e = grasp_q.pop(0)
                        pack_remnants_dropped += 1
                        if _meas:
                            m_earned_grasp_sum += 1
                        # Ice_Bite_II.txt:61-82,127-135. Use the same buff state for the hit and its cold portion.
                        buffed = bon_has_ice_bite2 and now_t <= ib_until_t
                        g_hit = cl_grasp_hit_ib_val if buffed else cl_grasp_hit_val
                        g_cold = cl_grasp_cold_ib_val if buffed else cl_grasp_cold_val
                        if freeze_threshold_scale > 1 and eff_herald_mode == "ice":
                            g_hit -= g_cold - g_cold / _conflux_ele_more
                            g_cold /= _conflux_ele_more
                        for o in _enemies:
                            if o is src_e or o["hp"] <= 1e-9:
                                continue
                            if math.hypot(o["x"] - src_e["x"], o["y"] - src_e["y"]) <= r_grasp_m + 1e-9:
                                _g_ex3 = (1.30 if (bon_has_execute3 and player_low_life) else 1.0) * (
                                    1.30 if (bon_has_execute3 and o["hp"] <= 0.35 * o["max_hp"] + 1e-9) else 1.0
                                )
                                eff_g_hit = (
                                    g_hit * 1.50
                                    if (bon_has_execute2 and o["hp"] <= 0.35 * o["max_hp"] + 1e-9)
                                    else g_hit * _g_ex3
                                )
                                if _meas:
                                    m_grasp_overlap_hits_sum += 1
                                _apply_dmg(
                                    o,
                                    eff_g_hit,
                                    "grasp",
                                    cold_part=g_cold * eff_g_hit / max(1e-9, g_hit) if bon_can_ail else 0.0,
                                    frz_mult=cl_frz_mult_base * bon_frz_more,
                                )
                                if o["engulfed"] and not o["grasp_exploded"]:
                                    o_dead = o["hp"] <= 1e-9
                                    o_frozen = bon_can_ail and o["frozen"]
                                    if o_frozen and bon_has_ice_bite2:
                                        ib_until_t = max(ib_until_t, now_t + 6.0)
                                    if o_dead or o_frozen:
                                        o["grasp_exploded"] = True
                                        grasp_q.append(o)

                # B. Non-self-chaining Herald death payoffs on enemies newly killed by non-Herald hits
                # (`Keywords.txt:1739-1741`: Frozen enemies Shatter when killed;
                #  `Herald_of_Ice.txt:103-115`: Shattering an enemy with a non-Herald Attack Hit)
                if eff_herald_mode != "none" or _coming_calamity_on:
                    newly_dead = [
                        e
                        for e in _enemies
                        if e["hp"] <= 1e-9 and not e["herald_processed"] and e["killed_by"] != "herald"
                    ]
                    for dead_e in newly_dead:
                        dead_e["herald_processed"] = True
                        if (
                            (eff_herald_mode == "ice" or _coming_calamity_on)
                            and herald_ice_hit > 0.0
                            and (dead_e["frozen"] or (ring_polcirkeln and dead_e["chilled"]))
                        ):
                            hit_any = False
                            for o in _enemies:
                                if o["hp"] <= 1e-9:
                                    continue
                                if math.hypot(o["x"] - dead_e["x"], o["y"] - dead_e["y"]) <= r_hoi_m + 1e-9:
                                    if _meas:
                                        ice_events["ice_hits"] += 1
                                        if not hit_any:
                                            ice_events["damaging_ice_explosions"] += 1
                                            hit_any = True
                                    _apply_dmg(o, herald_ice_hit, "herald")
                        if (
                            (eff_herald_mode == "ash" or _coming_calamity_on)
                            and hoa_overkill_frac_cl > 0.0
                            and dead_e["overkill"] >= 0.20 * dead_e["max_hp"] - 1e-9
                        ):
                            if _meas:
                                ice_events["ash_overkills"] += 1
                            fire_base = (
                                dead_e["overkill"]
                                * hoa_overkill_frac_cl
                                * _res_mult("fire", is_crit=False, rakiata_on=False, boss_ele_res=0.25, is_clear=True)
                            )
                            hit_any_ash = False
                            for o in _enemies:
                                if o["hp"] <= 1e-9:
                                    continue
                                if math.hypot(o["x"] - dead_e["x"], o["y"] - dead_e["y"]) <= r_hoa_m + 1e-9:
                                    if _meas:
                                        ice_events["ash_hits"] += 1
                                        if not hit_any_ash:
                                            ice_events["damaging_ash_explosions"] += 1
                                            ice_events["ash_explosions"] += 1
                                            hit_any_ash = True
                                    o["ignites"].append((now_t, fire_base))
                        if (eff_herald_mode == "thunder" or _coming_calamity_on) and dead_e["shock_prob"] > 0.0:
                            hot_bolts_rem = max(hot_bolts_rem, hot_bolts_per_kill * dead_e["shock_prob"])
                        if eff_herald_mode == "blood" and dead_e["bleed_prob"] > 0.0 and herald_blood_base_hit > 0.0:
                            _hb_dmg = (
                                herald_blood_base_hit * dead_e["bleed_prob"]
                                + hob_blood_loss_frac * dead_e["blood_loss"]
                            )
                            hit_any_blood = False
                            for o in _enemies:
                                if o["hp"] <= 1e-9:
                                    continue
                                if math.hypot(o["x"] - dead_e["x"], o["y"] - dead_e["y"]) <= r_hob_m + 1e-9:
                                    if _meas:
                                        ice_events["blood_hits"] += 1
                                        if not hit_any_blood:
                                            ice_events["damaging_blood_explosions"] += 1
                                            ice_events["blood_explosions"] += 1
                                            hit_any_blood = True
                                    _apply_dmg(o, _hb_dmg, "herald")

                # C. Herald of Chayula (`Herald_of_Chayula.txt:48-79,316`): independent 0-Spirit ascendancy Herald.
                # Non-Herald Attack killing blows consume Decay to explode for 1 Chaos damage per Decay consumed.
                if ho_chayula_active and hoc_dmg_per_decay > 0.0:
                    newly_dead_hoc = [
                        e
                        for e in _enemies
                        if e["hp"] <= 1e-9
                        and not e["chayula_herald_processed"]
                        and e["killed_by"] in ("primary", "shade", "grasp")
                    ]
                    for dead_e in newly_dead_hoc:
                        dead_e["chayula_herald_processed"] = True
                        consumed_decay = float(dead_e["decay"])
                        if consumed_decay <= 1e-9:
                            continue
                        dead_e["decay"] = 0.0
                        if hoc_necrolyte_spread > 0.0:
                            best_n = None
                            best_d = 3.0 + 1e-9
                            for o in _enemies:
                                if o["hp"] <= 1e-9:
                                    continue
                                d_n = math.hypot(o["x"] - dead_e["x"], o["y"] - dead_e["y"])
                                if d_n <= best_d:
                                    best_d = d_n
                                    best_n = o
                            if best_n is not None:
                                best_n["decay"] += consumed_decay * hoc_necrolyte_spread
                        _hoc_dmg = consumed_decay * hoc_dmg_per_decay
                        if _meas:
                            ice_events["chayula_explosions"] += 1
                            ice_events["chayula_decay_consumed"] += consumed_decay
                        hit_any_hoc = False
                        for o in _enemies:
                            if o["hp"] <= 1e-9:
                                continue
                            if math.hypot(o["x"] - dead_e["x"], o["y"] - dead_e["y"]) <= r_hoc_m + 1e-9:
                                if _meas:
                                    ice_events["chayula_hits"] += 1
                                    if not hit_any_hoc:
                                        ice_events["damaging_chayula_explosions"] += 1
                                        hit_any_hoc = True
                                _before_hoc_dmg = m_cap_herald
                                _apply_dmg(o, _hoc_dmg, "herald")
                                if _meas:
                                    m_cap_herald_chayula += m_cap_herald - _before_hoc_dmg

                # D. Trampletoe / Legacy of Trampletoe (`30%` / `10%` Overkill within `2.0m`)
                if trampletoe_overkill_frac > 0.0:
                    newly_dead_tt = [
                        e
                        for e in _enemies
                        if e["hp"] <= 1e-9
                        and not e["trampletoe_processed"]
                        and e["overkill"] > 1e-9
                        and e["killed_by"] != "extra"
                    ]
                    for dead_e in newly_dead_tt:
                        dead_e["trampletoe_processed"] = True
                        ok_dmg = dead_e["overkill"] * trampletoe_overkill_frac
                        hit_any_tt = False
                        for o in _enemies:
                            if o["hp"] <= 1e-9:
                                continue
                            if math.hypot(o["x"] - dead_e["x"], o["y"] - dead_e["y"]) <= trampletoe_radius_m + 1e-9:
                                if not hit_any_tt:
                                    if _meas:
                                        m_trampletoe_procs += 1
                                    hit_any_tt = True
                                _apply_dmg(o, ok_dmg, "extra")

                # E. Frozen Spite (`Frozen_Spite.txt:48-55`: schedule 3 Ice Fragments, 1.5s delay, 1.5m radius, 10% slain Max Life)
                if frozen_spite_hit_frac > 0.0:
                    newly_dead_fs = [
                        e
                        for e in _enemies
                        if e["hp"] <= 1e-9
                        and not e["frozen_spite_processed"]
                        and e["frozen"]
                        and e["killed_by"] in ("primary", "shade", "grasp")
                    ]
                    for dead_e in newly_dead_fs:
                        dead_e["frozen_spite_processed"] = True
                        _pending_fs.append(
                            (now_t + 1.50, dead_e["x"], dead_e["y"], dead_e["max_hp"] * frozen_spite_hit_frac)
                        )

            def _try_trigger_clear_comet(
                now_t: float,
                px_now: float,
                py_now: float,
                _enemies=enemies,
                _meas: bool = meas,
            ) -> None:
                nonlocal clear_meta_energy, m_meta_comet_clear_procs, m_cap_meta_comet, m_mana_spend
                if _meta_mode_id != 0 and clear_meta_energy >= 240.0 - 1e-9 and _meta_comet_clear_hit > 0.0:
                    _alive_mc = [o for o in _enemies if o["hp"] > 1e-9]
                    if not _alive_mc:
                        clear_meta_energy = 240.0
                        return
                    if _spend_m(now_t, meta_comet_single_cost):
                        clear_meta_energy = 0.0
                        if _meas:
                            m_meta_comet_clear_procs += 1
                            m_mana_spend += meta_comet_single_cost
                        _ctgt = min(_alive_mc, key=lambda o: math.hypot(o["x"] - px_now, o["y"] - py_now))
                        _cx, _cy = _ctgt["x"], _ctgt["y"]
                        for _o in _enemies:
                            if (
                                _o["hp"] > 1e-9
                                and math.hypot(_o["x"] - _cx, _o["y"] - _cy) <= _meta_comet_radius_m + 1e-9
                            ):
                                _before_mc_hp = _o["hp"]
                                _apply_dmg(_o, _meta_comet_clear_hit, "extra")
                                if _meas:
                                    m_cap_meta_comet += _before_mc_hp - _o["hp"]
                        _resolve_earned_grasps_and_heralds(now_t)
                    else:
                        clear_meta_energy = 240.0

            # 3. Swing until ALL 10 enemies are dead OR `_MAX_PACK_SWINGS` reached (ZERO post-kill swings/sustain!)
            attempts = 0
            while attempts < _MAX_PACK_SWINGS:
                living = [e for e in enemies if e["hp"] > 1e-9]
                if not living:
                    break
                # Target highest-HP living enemy (Pack Rare first on Ambush, then Magic/remaining stragglers)
                tgt = max(living, key=lambda e: (e["hp"], -math.hypot(e["x"] - px_cur, e["y"] - py_cur)))
                dist_to_tgt = math.hypot(tgt["x"] - px_cur, tgt["y"] - py_cur)
                if not in_stealth_cl and dist_to_tgt > _MELEE_REACH_M:
                    step_dt = max(0.02, (dist_to_tgt - 0.90) / _PLAYER_BASE_MOVE_MPS)
                    _tick_ash(t_cur, t_cur + step_dt)
                    t_cur += step_dt
                    _adv_m(t_cur)
                    _adv_shroud_cd(step_dt)
                    dark_cur = min(float(max_dark), dark_cur + 3.0 * _p_rc(t_cur) * step_dt)
                    if shades_cur:
                        shades_cur = [
                            [s_r - step_dt, s_rd, s_v, s_at]
                            for s_r, s_rd, s_v, s_at in shades_cur
                            if s_r - step_dt > 1e-9
                        ]
                    living = [e for e in living if e["hp"] > 1e-9]
                    if not living:
                        break
                    if tgt["hp"] <= 1e-9:
                        continue
                attempts += 1
                alive_before_sw = len(living)

                if eff_clear_mode == "whirling_blades":
                    is_amb = in_stealth_cl
                    px_cur, py_cur = tgt["x"], tgt["y"]
                    strike_dt = _wb_boss_dt
                    if not _spend_m(t_cur, _wb_cost):
                        if record_shared_ledgers:
                            failed_casts["shadow_assault_clear"] += 1
                        _tick_ash(t_cur, t_cur + strike_dt)
                        t_cur += strike_dt
                        _adv_shroud_cd(strike_dt)
                        dark_cur = min(float(max_dark), dark_cur + 3.0 * _p_rc(t_cur) * strike_dt)
                        continue
                    pack_swings += 1
                    if record_shared_ledgers:
                        paid_casts["shadow_assault_clear"] += 1
                        mana_spend_by_skill["shadow_assault_clear"] += _wb_cost
                    if meas:
                        m_mana_spend += _wb_cost
                    in_stealth_cl = False
                    amb_dm = 1.0
                    if is_amb:
                        amb_dm = 1.0 + 0.02 * (dark_cur * dark_eff_factor)
                        if meas and amb_dm < least_ambush_mult:
                            least_ambush_mult = amb_dm
                        dark_cur = 0.0
                    n_proj = _wb_n_proj_amb if is_amb else _wb_n_proj_norm
                    in_rad = sum(
                        1
                        for e in enemies
                        if e["hp"] > 1e-9 and math.hypot(e["x"] - px_cur, e["y"] - py_cur) <= r_wb_m + 1e-9
                    )
                    hits_per_mob = min(6.0, max(1.0, float(n_proj) / max(1, in_rad)))
                    wb_hits_int = math.floor(hits_per_mob + 1e-9)
                    h_tot = hits_per_mob * _wb_hit_clear_1 * amb_dm
                    if pack_i == 2 and is_amb:
                        ambush_dmg_sample = h_tot
                        ambush_dark_sample = amb_dm
                    for e in enemies:
                        if e["hp"] <= 1e-9:
                            continue
                        if math.hypot(e["x"] - px_cur, e["y"] - py_cur) <= r_wb_m + 1e-9:
                            if _wb_impales_per_hit_clear > 0:
                                e["impales"] = min(20, e["impales"] + wb_hits_int * _wb_impales_per_hit_clear)
                            if ho_chayula_active and hoc_decay_per_hit > 0.0 and hits_per_mob > 1.0:
                                e["decay"] += (hits_per_mob - 1.0) * hoc_decay_per_hit
                            _apply_dmg(e, h_tot, "primary")
                    if eff_use_blade_vortex and _bv_blade_hit_clear > 0.0:
                        if bv_blades_dur and (t_cur - bv_last_created_t) >= 30.0 - 1e-9:
                            bv_blades_dur.clear()
                        if bv_blades_dur:
                            bv_hits = 1.50 * float(len(bv_blades_dur)) * strike_dt
                            wear_per_blade = 0.0
                            for e in enemies:
                                if e["hp"] <= 1e-9:
                                    continue
                                if math.hypot(e["x"] - px_cur, e["y"] - py_cur) <= r_bv_m + 1e-9:
                                    if ho_chayula_active and hoc_decay_per_hit > 0.0:
                                        e["decay"] += bv_hits * hoc_decay_per_hit
                                    before_hp_bv = e["hp"]
                                    _apply_dmg(e, bv_hits * _bv_blade_hit_clear, "primary")
                                    if meas:
                                        m_cap_bv_clear += before_hp_bv - e["hp"]
                                    wear_per_blade += 1.50 * strike_dt * (1.0 if e["rarity"] == "rare" else 0.35)
                            if wear_per_blade > 0.0:
                                bv_blades_dur = [d - wear_per_blade for d in bv_blades_dur if d - wear_per_blade > 1e-9]
                    if _mz_hit_clear > 0.0:
                        for e in enemies:
                            if e["hp"] > 1e-9 and math.hypot(e["x"] - px_cur, e["y"] - py_cur) <= mz_clear_r_m + 1e-9:
                                _apply_dmg(e, _mz_hit_clear, "extra")
                    _resolve_earned_grasps_and_heralds(t_cur)
                    _try_trigger_clear_comet(t_cur, px_cur, py_cur)
                    if ho_chayula_active and hoc_dmg_per_decay > 0.0:
                        n_dec = sum(1 for e in enemies if e["hp"] > 1e-9 and e["decay"] > 1e-9)
                        if n_dec >= 2:
                            t_cur += hoc_wrath_clear_dt
                            _adv_m(t_cur)
                            chain_cnt = 0
                            for e in enemies:
                                if chain_cnt >= 20:
                                    break
                                if e["hp"] <= 1e-9 or e["decay"] <= 1e-9:
                                    continue
                                cd = float(e["decay"])
                                e["decay"] = 0.0
                                hd = cd * hoc_dmg_per_decay
                                chain_cnt += 1
                                if meas:
                                    ice_events["chayula_explosions"] += 1
                                    ice_events["chayula_decay_consumed"] += cd
                                hit_any_w = False
                                for o in enemies:
                                    if o["hp"] <= 1e-9:
                                        continue
                                    if math.hypot(o["x"] - e["x"], o["y"] - e["y"]) <= r_hoc_m + 1e-9:
                                        if meas:
                                            ice_events["chayula_hits"] += 1
                                            if not hit_any_w:
                                                ice_events["damaging_chayula_explosions"] += 1
                                                hit_any_w = True
                                        _bh = m_cap_herald
                                        _apply_dmg(o, hd, "herald")
                                        if meas:
                                            m_cap_herald_chayula += m_cap_herald - _bh
                    _tick_ash(t_cur, t_cur + strike_dt)
                    t_cur += strike_dt
                    _adv_m(t_cur)
                    _adv_shroud_cd(strike_dt)
                    dark_cur = min(float(max_dark), dark_cur + 3.0 * _p_rc(t_cur) * strike_dt)
                    if shades_cur:
                        shades_cur, _exp_v = _decay_vol(shades_cur, strike_dt)
                        _trigger_vol_shades(_exp_v, px_cur, py_cur)
                    # Paid Blade Vortex channeling pulse: extracts real Impales from living enemies or corpses
                    # within `r_bv_ext_m` (6m * sqrt(AoE), `Blade_Vortex.txt:19,26`), paying real time & mana.
                    if (
                        eff_use_blade_vortex
                        and _bv_blade_hit_clear > 0.0
                        and _bv_extract_dt > 0.0
                        and _bv_impales_per_blade > 0
                        and len(bv_blades_dur) < 12
                    ):
                        # Per `Blade_Vortex.txt:19-26` & `Excision.txt:65-70`, each extraction hits ONE target/corpse;
                        # floor-divide per individual enemy so 1 Impale on Target A + 1 on Target B NEVER forms a 2-Impale blade!
                        max_from_imp = sum(
                            e["impales"] // _bv_impales_per_blade
                            for e in enemies
                            if e["impales"] >= _bv_impales_per_blade
                            and math.hypot(e["x"] - px_cur, e["y"] - py_cur) <= r_bv_ext_m + 1e-9
                        )
                        max_from_cap = min(50, 12) - len(bv_blades_dur)
                        max_chan = max(1, math.floor(0.35 / _bv_extract_dt + 1e-9))
                        n_chan = min(max_from_imp, max_from_cap, max_chan)
                        if n_chan > 0:
                            pulse_dt = float(n_chan) * _bv_extract_dt
                            pulse_cost = _bv_mana_per_s * pulse_dt
                            if _spend_m(t_cur, pulse_cost):
                                rem_blades = n_chan
                                for e in enemies:
                                    if rem_blades <= 0:
                                        break
                                    if (
                                        e["impales"] >= _bv_impales_per_blade
                                        and math.hypot(e["x"] - px_cur, e["y"] - py_cur) <= r_bv_ext_m + 1e-9
                                    ):
                                        take_bl = min(rem_blades, e["impales"] // _bv_impales_per_blade)
                                        e["impales"] -= take_bl * _bv_impales_per_blade
                                        rem_blades -= take_bl
                                for _ in range(n_chan):
                                    bv_blades_dur.append(_bv_max_hits_boss)
                                bv_last_created_t = t_cur
                                if meas:
                                    m_bv_blades_created += n_chan
                                    m_mana_spend += pulse_cost
                                _tick_ash(t_cur, t_cur + pulse_dt)
                                t_cur += pulse_dt
                                _adv_m(t_cur)
                                _adv_shroud_cd(pulse_dt)
                                dark_cur = min(float(max_dark), dark_cur + 3.0 * _p_rc(t_cur) * pulse_dt)
                                if shades_cur:
                                    shades_cur, _exp_v = _decay_vol(shades_cur, pulse_dt)
                                    _trigger_vol_shades(_exp_v, px_cur, py_cur)
                    continue
                elif eff_clear_mode == "blade_of_night" and bon_sp is not None:
                    is_amb = in_stealth_cl
                    # Priority-1 `act_int.lua:24789,24791`: Ambush dashes up to 7.8m with -0.4m placement offset;
                    # `Momentum.txt:57-60`: +40% more ONLY if BoN itself moves >=2.0m during this use (not Shroud!).
                    bon_dash_dist = min(7.8, max(0.0, dist_to_tgt - 0.4)) if is_amb else 0.0
                    px_cur, py_cur = tgt["x"], tgt["y"]
                    strike_dt = bon_dt_amb if is_amb else bon_dt_norm
                    if not _spend_m(t_cur, bon_cost):
                        if record_shared_ledgers:
                            failed_casts["blade_of_night_clear"] += 1
                        _tick_ash(t_cur, t_cur + strike_dt)
                        t_cur += strike_dt
                        _adv_shroud_cd(strike_dt)
                        dark_cur = min(float(max_dark), dark_cur + 3.0 * _p_rc(t_cur) * strike_dt)
                        continue
                    pack_swings += 1
                    if record_shared_ledgers:
                        paid_casts["blade_of_night_clear"] += 1
                        mana_spend_by_skill["blade_of_night_clear"] += bon_cost
                    if meas:
                        m_mana_spend += bon_cost
                    # Ambushing attack breaks Stealth on use (`Keywords.txt:7322-7329`), keeping `is_amb` distinct!
                    in_stealth_cl = False
                    ib_on = bon_has_ice_bite2 and (t_cur <= ib_until_t)
                    if is_amb:
                        mom_m = 1.40 if (bon_has_momentum and bon_dash_dist >= 2.0 - 1e-9) else 1.0
                        if mom_m > 1.0 and meas:
                            m_momentum_procs += 1
                        amb_dm_base = 1.0 + 0.02 * (dark_cur * dark_eff_factor)
                        amb_dm = amb_dm_base * mom_m
                        if meas:
                            least_ambush_mult = min(least_ambush_mult, amb_dm)
                        dark_cur = 0.0
                        n_hits = 2
                        h_base = (bon_amb_1w_ib_base if ib_on else bon_amb_1w_base) * amb_dm
                        c_base = (bon_amb_c_ib_base if ib_on else bon_amb_c_base) * amb_dm
                        p_base = bon_amb_p_base * amb_dm
                        p_half = bon_amb_p_half_base * amb_dm
                        p_unmit = bon_amb_p_unmit_base * amb_dm
                        ele_base = (bon_amb_ele_ib_base if ib_on else bon_amb_ele_base) * amb_dm
                        l_base = bon_amb_l_base * amb_dm
                        p_sw_pc = bon_pc_amb
                        hit_rad = r_bon_amb_m
                        if pack_i == 2:
                            ambush_dmg_sample = 2.0 * h_base
                            ambush_dark_sample = amb_dm_base
                    else:
                        n_hits = 1
                        h_base = bon_norm_1_ib if ib_on else bon_norm_1
                        c_base = bon_norm_c_ib if ib_on else bon_norm_c
                        p_base = bon_norm_p
                        p_half = bon_norm_p_half
                        p_unmit = bon_norm_p_unmit
                        ele_base = bon_norm_ele_ib if ib_on else bon_norm_ele
                        l_base = bon_norm_l
                        p_sw_pc = bon_pc_norm
                        hit_rad = r_bon_norm_m
                    if freeze_threshold_scale > 1 and eff_herald_mode == "ice":
                        h_base -= c_base - c_base / _conflux_ele_more
                        c_base /= _conflux_ele_more

                    in_range = [e for e in living if math.hypot(e["x"] - px_cur, e["y"] - py_cur) <= hit_rad + 1e-9]
                    if not in_range:
                        in_range = [tgt]
                    # Apply player swing to every living enemy within hit radius
                    sw_frz_mult = (cl_frz_mult_base + (1.0 if (is_amb and _sa_has_lunaris) else 0.0)) * bon_frz_more
                    # Optional release diagnostic for fully cold Ambush. Vary just
                    # the opener, sharing each hand's roll across its swathe.
                    # Neither across-hand correlation is assumed to be game fact.
                    hands = [(h_base, c_base)] * n_hits
                    if is_amb and roll_rng is not None:
                        crits = [roll_rng.random() < p_sw_pc for _ in range(n_hits)]
                        if shared_crit:
                            crits[1] = crits[0]
                        p_sw_pc = float(any(crits))  # EE and recent-crit checks use this actual swing
                        rolls = freeze_profile["ambush"]["cold_per_hand"]
                        hands = []
                        for crit in crits:
                            prefix = "crit_" if crit else "noncrit_"
                            damage = rolls[prefix + "min"]
                            if not minimum_roll:
                                damage = roll_rng.uniform(damage, rolls[prefix + "max"])
                            hands.append((damage * amb_dm, damage * amb_dm))
                    for e in in_range:
                        e["engulfed"] = True
                        for hit, cold in hands:
                            if e["hp"] <= 1e-9:
                                break
                            _b_ex3 = (1.30 if (bon_has_execute3 and player_low_life) else 1.0) * (
                                1.30 if (bon_has_execute3 and e["hp"] <= 0.35 * e["max_hp"] + 1e-9) else 1.0
                            )
                            execute = 1.50 if bon_has_execute2 and e["hp"] <= 0.35 * e["max_hp"] + 1e-9 else _b_ex3
                            # Execute II.txt:45-46 applies before the leech cap. The second
                            # hand only generates a hit if its target survived the first.
                            _e_fb_act = e["fully_broken_cl"] and (t_cur < e["fully_broken_until_t"] - 1e-9)
                            _e_ab_act = (
                                1.0
                                if _e_fb_act
                                else (
                                    e["armour_broken_frac"]
                                    if (e["armour_broken_frac"] > 0.0 and t_cur < e["armour_break_until_t"] - 1e-9)
                                    else 0.0
                                )
                            )
                            _p_eff_b = p_unmit if _e_fb_act else (p_half if _e_ab_act > 0.0 else p_base)
                            _p_delta_b = (_p_eff_b - p_base) if (_e_fb_act or _e_ab_act > 0.0) else 0.0
                            _bon_fb_bonus = (
                                mech.FULLY_BROKEN_ARMOUR_PHYS_TAKEN_INC * (cold + l_base + _p_eff_b)
                                if _e_fb_act
                                else 0.0
                            )
                            _bon_hit_eff = (hit + _p_delta_b + _bon_fb_bonus) * execute
                            _bon_leech_base = ele_base if bon_has_oisins_oath else _p_eff_b
                            if _has_mana_leech and _bon_leech_base > 0.0 and clear_hit_chance > 1e-9:
                                _bon_l_elig = (
                                    (_bon_leech_base + mech.FULLY_BROKEN_ARMOUR_PHYS_TAKEN_INC * (cold + l_base))
                                    if (bon_has_oisins_oath and _e_fb_act)
                                    else (
                                        (_bon_leech_base * (1.0 + mech.FULLY_BROKEN_ARMOUR_PHYS_TAKEN_INC))
                                        if (not bon_has_oisins_oath and _e_fb_act)
                                        else _bon_leech_base
                                    )
                                )
                                m_ledger.on_hit(
                                    t_cur,
                                    total_hit=_bon_hit_eff / clear_hit_chance,
                                    eligible_hit=_bon_l_elig * execute / clear_hit_chance,
                                    leech_pct_override=leech_frac * clear_hit_chance,
                                )
                            _apply_dmg(
                                e,
                                _bon_hit_eff,
                                "primary",
                                cold_part=(
                                    (cold * (1.0 + mech.FULLY_BROKEN_ARMOUR_PHYS_TAKEN_INC) if _e_fb_act else cold)
                                    * execute
                                    if bon_can_ail
                                    else 0.0
                                ),
                                frz_mult=sw_frz_mult,
                                now_t=t_cur,
                            )
                            if bon_can_ail and l_base > 0.0:
                                p_sh = mech.shock_chance(
                                    l_base, e["ail_th"], max(0.1, 1.0 + agg["shock_chance_inc"] / 100.0)
                                )
                                e["shock_prob"] = 1.0 - (1.0 - e["shock_prob"]) * (1.0 - p_sh)
                            if eff_herald_mode == "blood" and not has_wither_disint and _p_eff_b > 0.0:
                                # `Daggers.txt:121-126`: Midnight Dirk guarantees Bleeding on Ambushing hits with that weapon.
                                _amb_bl = (
                                    (0.5 * float(_ambush_bleed_hands)) if (is_amb and _ambush_bleed_hands > 0) else 0.0
                                )
                                _bl_ch = min(1.0, max(_base_bleed_chance, _amb_bl))
                                if _bl_ch > 0.0:
                                    e["bleed_prob"] = 1.0 - (1.0 - e["bleed_prob"]) * (1.0 - _bl_ch)
                                    _p_bl_b = (
                                        _p_eff_b * (1.0 + mech.FULLY_BROKEN_ARMOUR_PHYS_TAKEN_INC)
                                        if _e_fb_act
                                        else _p_eff_b
                                    )
                                    e["blood_loss"] += _p_bl_b * execute * 0.15 * _bl_ch
                            if bon_can_ail and bon_has_ice_bite2 and e["frozen"]:
                                ib_until_t = max(ib_until_t, t_cur + 6.0)
                    # Herald of Thunder bolts hit currently-living target ONLY
                    if eff_herald_mode == "thunder" and hot_bolts_rem > 1e-9 and herald_thunder_hit > 0.0:
                        alive_hot = [e for e in enemies if e["hp"] > 1e-9]
                        if alive_hot:
                            bolts_f = min(hot_bolts_rem, float(n_hits))
                            hot_bolts_rem = max(0.0, hot_bolts_rem - bolts_f)
                            _rem_b = bolts_f
                            while _rem_b > 1e-9:
                                alive_hot = [e for e in enemies if e["hp"] > 1e-9]
                                if not alive_hot:
                                    break
                                _step_b = min(1.0, _rem_b)
                                _rem_b -= _step_b
                                if meas:
                                    ice_events["thunder_bolts"] += _step_b
                                _apply_dmg(
                                    max(alive_hot, key=lambda x: x["hp"]), herald_thunder_hit * _step_b, "herald"
                                )
                    rec_nc.append((t_cur, (1.0 - clear_hit_chance * p_sw_pc) ** n_hits))
                    # Elemental Expression triggers on Melee Crit onto living enemies in `r_ee_m` (global AoE ONLY!)
                    if use_ee:
                        p_any_c = 1.0 - (1.0 - clear_hit_chance * p_sw_pc) ** n_hits
                        _adv_m(t_cur)
                        if ee_cost <= 0.0 or m_ledger.cur >= ee_cost - 1e-9:
                            p_ee = step_ee_cooldown_prob(ee_ev_cur, t_cur, ee_cd_s, p_any_c)
                            if p_ee > 0.0:
                                ee_paid = True
                                if ee_cost > 0.0:
                                    ee_paid = _spend_m(t_cur, p_ee * ee_cost)
                                    if ee_paid:
                                        if record_shared_ledgers:
                                            mana_spend_by_skill["elemental_expression_clear"] += p_ee * ee_cost
                                        if meas:
                                            m_mana_spend += p_ee * ee_cost
                                if ee_paid:
                                    if record_shared_ledgers:
                                        paid_casts["elemental_expression_clear"] += 1
                                    ee_dmg_e = p_ee * ee_clear_hit
                                    for e in enemies:
                                        if (
                                            e["hp"] > 1e-9
                                            and math.hypot(e["x"] - px_cur, e["y"] - py_cur) <= r_ee_m + 1e-9
                                        ):
                                            _apply_dmg(e, ee_dmg_e, "ee")
                                elif record_shared_ledgers:
                                    failed_casts["elemental_expression_clear"] += 1
                        else:
                            if record_shared_ledgers:
                                failed_casts["elemental_expression_clear"] += 1
                            m_ledger.oom_events += 1
                            m_ledger.min_pool = min(m_ledger.min_pool, m_ledger.cur)

                    _resolve_earned_grasps_and_heralds(t_cur)
                    _try_trigger_clear_comet(t_cur, px_cur, py_cur)
                    _tick_ash(t_cur, t_cur + strike_dt)
                    alive_after_sw = sum(1 for e in enemies if e["hp"] > 1e-9)
                    if alive_after_sw < alive_before_sw:
                        _maybe_reset_shroud_on_kill(is_ambush_swing=is_amb, is_meas=meas, source_skill=eff_clear_mode)
                    t_cur += strike_dt
                    _adv_shroud_cd(strike_dt)
                    dark_cur = min(float(max_dark), dark_cur + 3.0 * _p_rc(t_cur) * strike_dt)
                    if shades_cur:
                        shades_cur, _exp_v = _decay_vol(shades_cur, strike_dt)
                        if _exp_v:
                            _trigger_vol_shades(_exp_v, px_cur, py_cur)
                    if alive_after_sw == 0:
                        break
                else:
                    orig_x, orig_y = px_cur, py_cur
                    px_cur, py_cur = tgt["x"], tgt["y"]
                    is_amb = in_stealth_cl
                    is_final, n_hits, next_step = sa_combo_step(
                        combo_step, is_ambush=is_amb, has_crescendo2=has_crescendo2
                    )
                    strike_dt = clear_sa_dt_nonfinal if (has_crescendo2 and not is_final) else clear_sa_dt_final
                    if not _spend_m(t_cur, sa_cost):
                        if record_shared_ledgers:
                            failed_casts["shadow_assault_clear"] += 1
                        combo_step = 0
                        _tick_ash(t_cur, t_cur + strike_dt)
                        t_cur += strike_dt
                        _adv_shroud_cd(strike_dt)
                        dark_cur = min(float(max_dark), dark_cur + 3.0 * _p_rc(t_cur) * strike_dt)
                        if shades_cur:
                            shades_cur, _exp_v = _decay_vol(shades_cur, strike_dt)
                            if _exp_v:
                                _trigger_vol_shades(_exp_v, px_cur, py_cur)
                        continue
                    pack_swings += 1
                    if record_shared_ledgers:
                        paid_casts["shadow_assault_clear"] += 1
                        mana_spend_by_skill["shadow_assault_clear"] += sa_cost
                    if meas:
                        m_mana_spend += sa_cost
                    # Ambushing attack breaks Stealth on use (`Keywords.txt:7322-7329`), keeping `is_amb` distinct!
                    in_stealth_cl = False
                    combo_step = next_step
                    if is_amb:
                        amb_ratio = (1.0 + 0.02 * (dark_cur * dark_eff_factor) * dark_tort_dmg_scale) / max(
                            1e-9, dark_more
                        )
                        if meas:
                            least_ambush_mult = min(least_ambush_mult, amb_ratio * dark_more)
                        dark_cur = 0.0
                        h_base = clear_hit_amb * amb_ratio * anc_clear_mult
                        p_base = clear_phys_amb * amb_ratio * anc_clear_mult
                        p_half_sa = clear_phys_amb_half * amb_ratio * anc_clear_mult
                        p_unmit_sa = clear_phys_amb_unmit * amb_ratio * anc_clear_mult
                        ele_base_sa = clear_ele_amb * amb_ratio * anc_clear_mult
                        l_base = clear_l_amb * amb_ratio * anc_clear_mult
                        c_base = clear_c_amb * amb_ratio * anc_clear_mult
                        p_sw_pc = clear_pc_amb
                        if pack_i == 2:
                            ambush_dmg_sample = n_hits * h_base
                    else:
                        f_m = anc_clear_mult if is_final else 1.0
                        h_base = clear_hit_norm * f_m
                        p_base = clear_phys_norm * f_m
                        p_half_sa = clear_phys_norm_half * f_m
                        p_unmit_sa = clear_phys_norm_unmit * f_m
                        ele_base_sa = clear_ele_norm * f_m
                        l_base = clear_l_norm * f_m
                        c_base = clear_c_norm * f_m
                        p_sw_pc = clear_pc_norm
                    if freeze_threshold_scale > 1 and eff_herald_mode == "ice":
                        h_base -= c_base - c_base / _conflux_ele_more
                        c_base /= _conflux_ele_more

                    if is_amb:
                        _bx, _by = _dash_capsule_end(orig_x, orig_y, px_cur, py_cur, ext_m=1.2, max_len_m=6.8)
                        _w_lim = w_sa_dash_m + 1e-9
                        in_range = [
                            e
                            for e in living
                            if _point_to_segment_dist(e["x"], e["y"], orig_x, orig_y, _bx, _by) <= _w_lim
                        ]
                    else:
                        _r_sa_lim = r_sa_m + 1e-9
                        in_range = [
                            e
                            for e in living
                            if abs(e["x"] - px_cur) <= _r_sa_lim
                            and abs(e["y"] - py_cur) <= _r_sa_lim
                            and math.hypot(e["x"] - px_cur, e["y"] - py_cur) <= _r_sa_lim
                        ]
                    if not in_range:
                        in_range = [tgt]
                    _sa_cl_leech_base = ele_base_sa if _sa_oisins_oath else p_base
                    if _has_mana_leech and _sa_cl_leech_base > 0.0 and clear_hit_chance > 1e-9:
                        cl_landed_tot = h_base / clear_hit_chance
                        cl_landed_elig = _sa_cl_leech_base / clear_hit_chance
                        cl_eff_lp = leech_frac * clear_hit_chance
                        for _ in range(n_hits):
                            m_ledger.on_hit(
                                t_cur,
                                total_hit=cl_landed_tot,
                                eligible_hit=cl_landed_elig,
                                leech_pct_override=cl_eff_lp,
                            )
                    sa_frz_mult = cl_frz_mult_base + (1.0 if (is_amb and _sa_has_lunaris) else 0.0)
                    _cl_shock_chance_mult = max(0.1, 1.0 + agg["shock_chance_inc"] / 100.0)
                    for e in in_range:
                        for _ in range(n_hits):
                            if e["hp"] <= 1e-9:
                                break
                            _e_fb_act = e["fully_broken_cl"] and (t_cur < e["fully_broken_until_t"] - 1e-9)
                            _e_ab_act = (
                                1.0
                                if _e_fb_act
                                else (
                                    e["armour_broken_frac"]
                                    if (e["armour_broken_frac"] > 0.0 and t_cur < e["armour_break_until_t"] - 1e-9)
                                    else 0.0
                                )
                            )
                            _p_eff_s = p_unmit_sa if _e_fb_act else (p_half_sa if _e_ab_act > 0.0 else p_base)
                            _p_delta_s = (_p_eff_s - p_base) if (_e_fb_act or _e_ab_act > 0.0) else 0.0
                            _sa_fb_b = (
                                mech.FULLY_BROKEN_ARMOUR_PHYS_TAKEN_INC * (c_base + l_base + _p_eff_s)
                                if _e_fb_act
                                else 0.0
                            )
                            _apply_dmg(
                                e,
                                h_base + _p_delta_s + _sa_fb_b,
                                "primary",
                                cold_part=(
                                    (c_base * (1.0 + mech.FULLY_BROKEN_ARMOUR_PHYS_TAKEN_INC) if _e_fb_act else c_base)
                                    if _sa_can_ailment
                                    else 0.0
                                ),
                                frz_mult=sa_frz_mult,
                                now_t=t_cur,
                            )
                            if _sa_can_ailment and l_base > 0.0:
                                p_sh = mech.shock_chance(l_base, e["ail_th"], _cl_shock_chance_mult)
                                e["shock_prob"] = 1.0 - (1.0 - e["shock_prob"]) * (1.0 - p_sh)
                            if eff_herald_mode == "blood" and not has_wither_disint and _p_eff_s > 0.0:
                                # `Daggers.txt:121-126`: Midnight Dirk guarantees Bleeding on Ambushing hits with that weapon.
                                _amb_bl = (
                                    (0.5 * float(_ambush_bleed_hands)) if (is_amb and _ambush_bleed_hands > 0) else 0.0
                                )
                                _bl_ch = min(1.0, max(_base_bleed_chance, _amb_bl))
                                if _bl_ch > 0.0:
                                    e["bleed_prob"] = 1.0 - (1.0 - e["bleed_prob"]) * (1.0 - _bl_ch)
                                    _p_bl_s = (
                                        _p_eff_s * (1.0 + mech.FULLY_BROKEN_ARMOUR_PHYS_TAKEN_INC)
                                        if _e_fb_act
                                        else _p_eff_s
                                    )
                                    e["blood_loss"] += _p_bl_s * 0.15 * _bl_ch
                    if eff_herald_mode == "thunder" and hot_bolts_rem > 1e-9 and herald_thunder_hit > 0.0:
                        alive_hot = [e for e in enemies if e["hp"] > 1e-9]
                        if alive_hot:
                            bolts_f = min(hot_bolts_rem, float(n_hits))
                            hot_bolts_rem = max(0.0, hot_bolts_rem - bolts_f)
                            _rem_b = bolts_f
                            while _rem_b > 1e-9:
                                alive_hot = [e for e in enemies if e["hp"] > 1e-9]
                                if not alive_hot:
                                    break
                                _step_b = min(1.0, _rem_b)
                                _rem_b -= _step_b
                                if meas:
                                    ice_events["thunder_bolts"] += _step_b
                                _apply_dmg(
                                    max(alive_hot, key=lambda x: x["hp"]), herald_thunder_hit * _step_b, "herald"
                                )
                    rec_nc.append((t_cur, (1.0 - clear_hit_chance * p_sw_pc) ** n_hits))
                    # Elemental Expression on Melee Crit onto currently-living enemies in `r_ee_m` (global AoE ONLY!)
                    if use_ee:
                        p_any_c = 1.0 - (1.0 - clear_hit_chance * p_sw_pc) ** n_hits
                        _adv_m(t_cur)
                        if ee_cost <= 0.0 or m_ledger.cur >= ee_cost - 1e-9:
                            p_ee = step_ee_cooldown_prob(ee_ev_cur, t_cur, ee_cd_s, p_any_c)
                            if p_ee > 0.0:
                                ee_paid = True
                                if ee_cost > 0.0:
                                    ee_paid = _spend_m(t_cur, p_ee * ee_cost)
                                    if ee_paid:
                                        if record_shared_ledgers:
                                            mana_spend_by_skill["elemental_expression_clear"] += p_ee * ee_cost
                                        if meas:
                                            m_mana_spend += p_ee * ee_cost
                                if ee_paid:
                                    if record_shared_ledgers:
                                        paid_casts["elemental_expression_clear"] += 1
                                    ee_dmg_e = p_ee * ee_clear_hit
                                    for e in enemies:
                                        if (
                                            e["hp"] > 1e-9
                                            and math.hypot(e["x"] - px_cur, e["y"] - py_cur) <= r_ee_m + 1e-9
                                        ):
                                            _apply_dmg(e, ee_dmg_e, "ee")
                                elif record_shared_ledgers:
                                    failed_casts["elemental_expression_clear"] += 1
                        else:
                            if record_shared_ledgers:
                                failed_casts["elemental_expression_clear"] += 1
                            m_ledger.oom_events += 1
                            m_ledger.min_pool = min(m_ledger.min_pool, m_ledger.cur)

                    _resolve_earned_grasps_and_heralds(t_cur)
                    _try_trigger_clear_comet(t_cur, px_cur, py_cur)

                    # Spawn Shade on Final Strike; delayed Shade Dash echo fires ONLY if living enemies remain after player hit!
                    echo_delay = min(_SHADE_ECHO_DELAY_S, 0.5 * strike_dt)
                    tick_from = t_cur
                    if is_final and shades_total > 0:
                        if len(shades_cur) >= shades_total:
                            _ev = shades_cur.pop(0)
                            if _ev[2] > 0.0 and _ev[3] > 0.5:
                                _trigger_vol_shades([_ev[2]], px_cur, py_cur)
                        # Final Strike creates a new Shade right on Pack N (`at_pack = 1.0`).
                        shades_cur.append([shade_dur, t_cur, sa_volatile_hit, 1.0])
                        living_after_player = [e for e in enemies if e["hp"] > 1e-9]
                        if not living_after_player:
                            # Pack is already dead — ZERO Shade Dash echo damage/hits credited!
                            if meas:
                                m_shade_echoes_skipped_dead += 1
                            if alive_before_sw > 0:
                                _maybe_reset_shroud_on_kill(
                                    is_ambush_swing=is_amb, is_meas=meas, source_skill="shadow_assault"
                                )
                            t_cur += strike_dt
                            _adv_shroud_cd(strike_dt)
                            dark_cur = min(float(max_dark), dark_cur + 3.0 * _p_rc(t_cur) * strike_dt)
                            shades_cur = [
                                [s_r - strike_dt, s_rd, s_v, s_at]
                                for s_r, s_rd, s_v, s_at in shades_cur
                                if s_r - strike_dt > 1e-9
                            ]
                            break
                        # Advance to delayed echo timestamp (`t_cur + echo_delay`) and fire ready Shades along the
                        # player's locked Final Strike target & dash line (`Shadow_Assault.txt:16`, no straggler re-aiming!).
                        t_echo = t_cur + echo_delay
                        _tick_ash(t_cur, t_echo)
                        tick_from = t_echo
                        _sh_dx = px_cur - orig_x
                        _sh_dy = py_cur - orig_y
                        _sh_dist = math.hypot(_sh_dx, _sh_dy)
                        if _sh_dist > 4.8:
                            _sh_sc = 4.8 / _sh_dist
                            _sh_sx = px_cur - _sh_dx * _sh_sc
                            _sh_sy = py_cur - _sh_dy * _sh_sc
                        else:
                            _sh_sx, _sh_sy = orig_x, orig_y
                        _sbx, _sby = _dash_capsule_end(_sh_sx, _sh_sy, px_cur, py_cur, ext_m=1.2, max_len_m=6.0)
                        _sw_lim = w_sa_dash_m + 1e-9
                        ready_shades = [sh_e for sh_e in shades_cur if sh_e[1] <= t_cur + 1e-9]
                        for sh_e in ready_shades:
                            sh_in_r = [
                                e
                                for e in enemies
                                if e["hp"] > 1e-9
                                and _point_to_segment_dist(e["x"], e["y"], _sh_sx, _sh_sy, _sbx, _sby) <= _sw_lim
                            ]
                            if not sh_in_r:
                                break
                            sh_e[1] = t_echo + clear_shade_dt
                            # `Shadow_Assault.txt:16`: Shade Dash teleports the Shade onto Pack N (`at_pack = 1.0`).
                            sh_e[3] = 1.0
                            if meas:
                                m_shade_echoes_fired += 1
                            for e in sh_in_r:
                                for _ in range(2):
                                    if e["hp"] <= 1e-9:
                                        break
                                    _e_fb_sh = e["fully_broken_cl"] and (t_echo < e["fully_broken_until_t"] - 1e-9)
                                    _e_ab_sh = (
                                        1.0
                                        if _e_fb_sh
                                        else (
                                            e["armour_broken_frac"]
                                            if (
                                                e["armour_broken_frac"] > 0.0
                                                and t_echo < e["armour_break_until_t"] - 1e-9
                                            )
                                            else 0.0
                                        )
                                    )
                                    _sh_p_eff = (
                                        clear_shade_phys_unmit
                                        if _e_fb_sh
                                        else (clear_shade_phys_half if _e_ab_sh > 0.0 else clear_shade_phys)
                                    )
                                    _sh_p_delta = (
                                        (_sh_p_eff - clear_shade_phys) if (_e_fb_sh or _e_ab_sh > 0.0) else 0.0
                                    )
                                    _sh_fb_b = (
                                        mech.FULLY_BROKEN_ARMOUR_PHYS_TAKEN_INC
                                        * (clear_shade_c + clear_shade_l + _sh_p_eff)
                                        if _e_fb_sh
                                        else 0.0
                                    )
                                    _apply_dmg(
                                        e,
                                        clear_shade_hit + _sh_p_delta + _sh_fb_b,
                                        "shade",
                                        cold_part=(
                                            (
                                                clear_shade_c * (1.0 + mech.FULLY_BROKEN_ARMOUR_PHYS_TAKEN_INC)
                                                if _e_fb_sh
                                                else clear_shade_c
                                            )
                                            if _sa_can_ailment
                                            else 0.0
                                        ),
                                        frz_mult=cl_frz_mult_base,
                                        now_t=t_echo,
                                    )
                        _resolve_earned_grasps_and_heralds(t_echo)
                        if not any(e["hp"] > 1e-9 for e in enemies):
                            # Echo finished the last enemy; player's own swing animation (`strike_dt`) still completes!
                            finish_dt = max(strike_dt, echo_delay)
                            if alive_before_sw > 0:
                                _maybe_reset_shroud_on_kill(
                                    is_ambush_swing=is_amb, is_meas=meas, source_skill="shadow_assault"
                                )
                            t_cur += finish_dt
                            _adv_shroud_cd(finish_dt)
                            dark_cur = min(float(max_dark), dark_cur + 3.0 * _p_rc(t_cur) * finish_dt)
                            shades_cur = [
                                [s_r - finish_dt, s_rd, s_v, s_at]
                                for s_r, s_rd, s_v, s_at in shades_cur
                                if s_r - finish_dt > 1e-9
                            ]
                            break

                    _tick_ash(tick_from, t_cur + strike_dt)
                    alive_after_sw = sum(1 for e in enemies if e["hp"] > 1e-9)
                    if alive_after_sw < alive_before_sw:
                        _maybe_reset_shroud_on_kill(is_ambush_swing=is_amb, is_meas=meas, source_skill=eff_clear_mode)
                    t_cur += strike_dt
                    _adv_shroud_cd(strike_dt)
                    dark_cur = min(float(max_dark), dark_cur + 3.0 * _p_rc(t_cur) * strike_dt)
                    if shades_cur:
                        shades_cur, _exp_v = _decay_vol(shades_cur, strike_dt)
                        if _exp_v:
                            _trigger_vol_shades(_exp_v, px_cur, py_cur)
                    if alive_after_sw == 0:
                        break

            prev_remnants_dropped = pack_remnants_dropped
            rem_hp = sum(e["hp"] for e in enemies)
            cleared_hp_frac = max(0.0, min(1.0, 1.0 - rem_hp / max(1.0, _PACK_TOTAL_HP * hp_scale)))
            pack_cleared = rem_hp <= 1e-6
            pack_actual_t = max(1e-6, t_cur - pack_start_t)
            pack_eff_t = pack_actual_t if pack_cleared else (pack_actual_t / max(0.05, cleared_hp_frac))
            if meas:
                her_delta = m_cap_herald - herald_before
                hoc_delta = m_cap_herald_chayula - hoc_before
                if ho_chayula_active:
                    ice_events["packs_with_chayula_damage"] += int(hoc_delta > 1e-9)
                prim_her_hit = (her_delta - hoc_delta > 1e-9) if eff_herald_mode != "none" else (hoc_delta > 1e-9)
                ice_events["packs_with_herald_damage"] += int(prim_her_hit)
                packs_with_secondary_damage += int(
                    her_delta > 1e-9 or m_cap_grasp > grasp_before or m_cap_extra > extra_before
                )
                ice_events["packs_with_non_rare_shatter"] += int(
                    any(
                        e["rarity"] != "rare"
                        and (e["frozen"] or (ring_polcirkeln and e["chilled"]))
                        and e["killed_by"] in ("primary", "shade", "grasp", "ee")
                        for e in enemies
                    )
                )
                for e in enemies:
                    if (e["frozen"] or (ring_polcirkeln and e["chilled"])) and e["killed_by"] in (
                        "primary",
                        "shade",
                        "grasp",
                        "ee",
                    ):
                        ice_events["non_herald_shatters"] += 1
                        rk = f"{e['rarity']}_shatters"
                        if rk in ice_events:
                            ice_events[rk] += 1
                m_actual_time += pack_actual_t
                m_eff_time += pack_eff_t
                m_swings_sum += pack_swings
                if pack_cleared:
                    m_packs_cleared += 1
                m_whites_killed += sum(1 for e in enemies if e["rarity"] == "white" and e["hp"] <= 1e-9)
                m_magics_killed += sum(1 for e in enemies if e["rarity"] == "magic" and e["hp"] <= 1e-9)
                m_rares_killed += sum(1 for e in enemies if e["rarity"] == "rare" and e["hp"] <= 1e-9)
                m_surviving_hp_frac_sum += 1.0 - cleared_hp_frac

        _adv_m(t_cur)
        m_rep = m_ledger.report(min_pool_pct_gate=5.0)
        m_sustain_ok = bool(m_rep.is_sustainable and m_ledger.oom_events == 0)
        cap_tot = m_cap_primary + m_cap_shade + m_cap_grasp + m_cap_herald + m_cap_ee + m_cap_extra
        raw_tot = m_raw_primary + m_raw_shade + m_raw_grasp + m_raw_herald + m_raw_ee + m_raw_extra
        eff_dur = max(1e-6, m_eff_time)
        act_dur = max(1e-6, m_actual_time)
        # Single-layout effective clear throughput with ZERO double penalty for failed packs:
        # `pack_eff_t = pack_actual_t / max(0.05, cleared_hp_frac)` already projects 100% pack clear time, so
        # dividing `4 * _PACK_TOTAL_HP` by `eff_dur` yields exact capped HP/s dealt (scaled to 0 below 5% cleared).
        cleared_avg = max(0.0, min(1.0, 1.0 - m_surviving_hp_frac_sum / 4.0))
        layout_clear_dps = (
            ((4.0 * _PACK_TOTAL_HP * hp_scale) / eff_dur) * min(1.0, cleared_avg / 0.05) if cap_tot > 1e-6 else 0.0
        )
        cap_denom = max(1e-9, cap_tot)
        return {
            "ice_events": ice_events,
            "t_end": t_cur,
            "eff_dur": eff_dur,
            "act_dur": act_dur,
            "cap_tot": cap_tot,
            "cap_primary": m_cap_primary,
            "cap_shade": m_cap_shade,
            "cap_grasp": m_cap_grasp,
            "packs_with_secondary_damage": packs_with_secondary_damage,
            "cap_herald": m_cap_herald,
            "cap_ee": m_cap_ee,
            "cap_extra": m_cap_extra,
            "cap_vol_shades": m_cap_vol_shades,
            "trampletoe_procs": m_trampletoe_procs,
            "volatile_shades_procs": m_volatile_shades_procs,
            "frozen_spite_procs": m_frozen_spite_procs,
            "meta_comet_clear_procs": m_meta_comet_clear_procs,
            "cap_meta_comet": m_cap_meta_comet,
            "bv_blades_created": m_bv_blades_created,
            "cap_bv_clear": m_cap_bv_clear,
            "sustain_ok": m_sustain_ok,
            "oom_events": int(m_ledger.oom_events),
            "clear_dps": layout_clear_dps,
            "clear_primary_dps": layout_clear_dps * (m_cap_primary / cap_denom) if cap_tot > 1e-6 else 0.0,
            "clear_shade_dps": layout_clear_dps * (m_cap_shade / cap_denom) if cap_tot > 1e-6 else 0.0,
            "clear_grasp_dps": layout_clear_dps * (m_cap_grasp / cap_denom) if cap_tot > 1e-6 else 0.0,
            "clear_herald_dps": layout_clear_dps * (m_cap_herald / cap_denom) if cap_tot > 1e-6 else 0.0,
            "ee_clear_dps": layout_clear_dps * (m_cap_ee / cap_denom) if cap_tot > 1e-6 else 0.0,
            "raw_uncapped_clear_dps": raw_tot / act_dur,
            "raw_uncapped_clear_primary_dps": m_raw_primary / act_dur,
            "raw_uncapped_clear_shade_dps": m_raw_shade / act_dur,
            "raw_uncapped_clear_grasp_dps": m_raw_grasp / act_dur,
            "raw_uncapped_ee_clear_dps": m_raw_ee / act_dur,
            "pack_ttk_s": round(eff_dur / 4.0, 3),
            "pack_actual_time_s": round(act_dur / 4.0, 3),
            "packs_cleared_frac": round(m_packs_cleared / 4.0, 3),
            "white_killed_frac": round(m_whites_killed / 28.0, 3),
            "magic_killed_frac": round(m_magics_killed / 8.0, 3),
            "rare_killed_frac": round(m_rares_killed / 4.0, 3),
            "surviving_hp_frac": round(m_surviving_hp_frac_sum / 4.0, 4),
            "avg_swings_per_pack": round(m_swings_sum / 4.0, 2),
            "mana_spend_s": round(m_mana_spend / act_dur, 1),
            "earned_grasp_explosions_per_pack": round(m_earned_grasp_sum / 4.0, 2),
            "grasp_overlap_hits_per_pack": round(m_grasp_overlap_hits_sum / 4.0, 2),
            "remnants_collected_per_pack": round(m_remnants_collected_sum / 4.0, 2),
            "shade_echoes_fired": m_shade_echoes_fired,
            "shade_echoes_skipped_dead": m_shade_echoes_skipped_dead,
            "shroud_casts_4packs": m_shroud_casts,
            "shroud_resets_4packs": m_shroud_resets,
            "momentum_procs_4packs": m_momentum_procs,
            "ambush_dmg_sample": ambush_dmg_sample,
            "ambush_dark_sample": ambush_dark_sample,
            "least_ambush_mult": least_ambush_mult if math.isfinite(least_ambush_mult) else 0.0,
        }

    # Evaluate Standard (1.00x, 45%), Spread (1.45x, 25%), AND Wide-Scattered (off-axis Rare + ~3.7m stragglers, 30%)
    # consistently in fast & detailed paths so narrow-line clear pays honest straggler-cleanup & walking cost!
    cl_std = _run_pack_ttk_clear_sim(1.00, record_shared_ledgers=True)
    cl_spread = _run_pack_ttk_clear_sim(1.45, record_shared_ledgers=False)
    cl_scattered = _run_pack_ttk_clear_sim(1.00, record_shared_ledgers=False, template=_SCATTERED_PACK_TEMPLATE)
    clear_sustain_rep = cl_mana.report(min_pool_pct_gate=5.0)
    clear_sustain_ok = bool(
        clear_sustain_rep.is_sustainable
        and cl_mana.oom_events == 0
        and cl_spread["sustain_ok"]
        and cl_scattered["sustain_ok"]
    )
    clear_leech_mps = cl_mana.total_leech_effective / max(1e-6, float(cl_std["t_end"]))

    _W_STD, _W_SPR, _W_SCAT = 0.45, 0.25, 0.30
    std_eff_pack_t = float(cl_std["eff_dur"]) / 4.0
    spr_eff_pack_t = float(cl_spread["eff_dur"]) / 4.0
    scat_eff_pack_t = float(cl_scattered["eff_dur"]) / 4.0
    mixed_eff_pack_t = _W_STD * std_eff_pack_t + _W_SPR * spr_eff_pack_t + _W_SCAT * scat_eff_pack_t
    mixed_cleared_hp_frac = (
        _W_STD * (1.0 - float(cl_std["surviving_hp_frac"]))
        + _W_SPR * (1.0 - float(cl_spread["surviving_hp_frac"]))
        + _W_SCAT * (1.0 - float(cl_scattered["surviving_hp_frac"]))
    )
    clear_dps = (
        ((_PACK_TOTAL_HP / max(1e-6, mixed_eff_pack_t)) * min(1.0, mixed_cleared_hp_frac / 0.05))
        if (float(cl_std["cap_tot"]) + float(cl_spread["cap_tot"]) + float(cl_scattered["cap_tot"])) > 1e-6
        else 0.0
    )

    def _mixed_comp_dps(key: str) -> float:
        s_sh = float(cl_std[key]) / max(1e-9, float(cl_std["cap_tot"])) if float(cl_std["cap_tot"]) > 1e-6 else 0.0
        p_sh = (
            float(cl_spread[key]) / max(1e-9, float(cl_spread["cap_tot"]))
            if float(cl_spread["cap_tot"]) > 1e-6
            else 0.0
        )
        c_sh = (
            float(cl_scattered[key]) / max(1e-9, float(cl_scattered["cap_tot"]))
            if float(cl_scattered["cap_tot"]) > 1e-6
            else 0.0
        )
        return clear_dps * (_W_STD * s_sh + _W_SPR * p_sh + _W_SCAT * c_sh)

    clear_primary_dps = _mixed_comp_dps("cap_primary")
    clear_shade_dps = _mixed_comp_dps("cap_shade")
    clear_grasp_dps = _mixed_comp_dps("cap_grasp")
    clear_herald_dps = _mixed_comp_dps("cap_herald")
    ee_clear_dps = _mixed_comp_dps("cap_ee")
    clear_pack_time_s = round(mixed_eff_pack_t, 3)
    clear_standard_dps = float(cl_std["clear_dps"])
    clear_standard_pack_ttk_s = float(cl_std["pack_ttk_s"])
    clear_spread_dps = float(cl_spread["clear_dps"])
    clear_spread_pack_ttk_s = float(cl_spread["pack_ttk_s"])
    clear_scattered_dps = float(cl_scattered["clear_dps"])
    clear_scattered_pack_ttk_s = float(cl_scattered["pack_ttk_s"])
    clear_mana_spend_s = float(cl_std["mana_spend_s"])
    cl_ambush_dmg_sample = float(cl_std["ambush_dmg_sample"])
    cl_swings_per_pack = round(
        _W_STD * float(cl_std["avg_swings_per_pack"])
        + _W_SPR * float(cl_spread["avg_swings_per_pack"])
        + _W_SCAT * float(cl_scattered["avg_swings_per_pack"]),
        2,
    )
    cl_darkness_remnants_per_pack = float(cl_std["remnants_collected_per_pack"])
    mixed_packs_cleared_frac = round(
        _W_STD * float(cl_std["packs_cleared_frac"])
        + _W_SPR * float(cl_spread["packs_cleared_frac"])
        + _W_SCAT * float(cl_scattered["packs_cleared_frac"]),
        3,
    )
    mixed_surviving_hp_frac = round(
        _W_STD * float(cl_std["surviving_hp_frac"])
        + _W_SPR * float(cl_spread["surviving_hp_frac"])
        + _W_SCAT * float(cl_scattered["surviving_hp_frac"]),
        4,
    )

    # Dense pack geometry (0.75x) & Shroud kill-reset sensitivity remain diagnostic only inside detailed evaluations!
    pack_geometry_sensitivity: dict = {}
    shroud_reset_sensitivity: dict = {}
    momentum_entry_sensitivity: dict = {}
    if detailed and not skip_diagnostics:
        for _elbl, _edist in (("close_0m", 0.0), ("spaced_2_6m", 2.6)):
            _me_std = (
                cl_std
                if abs(_edist - bon_entry_dist_m) < 1e-6
                else _run_pack_ttk_clear_sim(1.00, record_shared_ledgers=False, entry_dist_m=_edist)
            )
            _me_spr = (
                cl_spread
                if abs(_edist - bon_entry_dist_m) < 1e-6
                else _run_pack_ttk_clear_sim(1.45, record_shared_ledgers=False, entry_dist_m=_edist)
            )
            _me_scat = (
                cl_scattered
                if abs(_edist - bon_entry_dist_m) < 1e-6
                else _run_pack_ttk_clear_sim(
                    1.00, record_shared_ledgers=False, entry_dist_m=_edist, template=_SCATTERED_PACK_TEMPLATE
                )
            )
            _me_t = (
                _W_STD * (float(_me_std["eff_dur"]) / 4.0)
                + _W_SPR * (float(_me_spr["eff_dur"]) / 4.0)
                + _W_SCAT * (float(_me_scat["eff_dur"]) / 4.0)
            )
            _me_clr = (
                _W_STD * (1.0 - float(_me_std["surviving_hp_frac"]))
                + _W_SPR * (1.0 - float(_me_spr["surviving_hp_frac"]))
                + _W_SCAT * (1.0 - float(_me_scat["surviving_hp_frac"]))
            )
            _me_dps = (
                ((_PACK_TOTAL_HP / max(1e-6, _me_t)) * min(1.0, _me_clr / 0.05))
                if (float(_me_std["cap_tot"]) + float(_me_spr["cap_tot"]) + float(_me_scat["cap_tot"])) > 1e-6
                else 0.0
            )
            momentum_entry_sensitivity[_elbl] = {
                "entry_dist_m": _edist,
                "measured_dash_m": round(min(7.8, max(0.0, _edist - 0.4)), 2),
                "mixed_clear_dps": int(mech.lua_round(_me_dps)),
                "mixed_pack_ttk_s": round(_me_t, 3),
                "ambush_dmg_sample": int(mech.lua_round(_me_std["ambush_dmg_sample"])),
                "momentum_procs_4packs_std": int(_me_std["momentum_procs_4packs"]),
                "sustain_ok": bool(_me_std["sustain_ok"] and _me_spr["sustain_ok"] and _me_scat["sustain_ok"]),
            }
        for _rm in ("break_on_use", "non_ambush_only", "never"):
            if _rm == shroud_reset_mode:
                _rs_std, _rs_spr, _rs_scat = cl_std, cl_spread, cl_scattered
            else:
                _rs_std = _run_pack_ttk_clear_sim(1.00, record_shared_ledgers=False, reset_mode=_rm)
                _rs_spr = _run_pack_ttk_clear_sim(1.45, record_shared_ledgers=False, reset_mode=_rm)
                _rs_scat = _run_pack_ttk_clear_sim(
                    1.00, record_shared_ledgers=False, reset_mode=_rm, template=_SCATTERED_PACK_TEMPLATE
                )
            _rs_t = (
                _W_STD * (float(_rs_std["eff_dur"]) / 4.0)
                + _W_SPR * (float(_rs_spr["eff_dur"]) / 4.0)
                + _W_SCAT * (float(_rs_scat["eff_dur"]) / 4.0)
            )
            _rs_clr = (
                _W_STD * (1.0 - float(_rs_std["surviving_hp_frac"]))
                + _W_SPR * (1.0 - float(_rs_spr["surviving_hp_frac"]))
                + _W_SCAT * (1.0 - float(_rs_scat["surviving_hp_frac"]))
            )
            _rs_dps = (
                ((_PACK_TOTAL_HP / max(1e-6, _rs_t)) * min(1.0, _rs_clr / 0.05))
                if (float(_rs_std["cap_tot"]) + float(_rs_spr["cap_tot"]) + float(_rs_scat["cap_tot"])) > 1e-6
                else 0.0
            )
            shroud_reset_sensitivity[_rm] = {
                "mixed_clear_dps": int(mech.lua_round(_rs_dps)),
                "mixed_pack_ttk_s": round(_rs_t, 3),
                "shroud_casts_4packs_std": int(_rs_std["shroud_casts_4packs"]),
                "shroud_resets_4packs_std": int(_rs_std["shroud_resets_4packs"]),
                "packs_cleared_frac": round(
                    _W_STD * float(_rs_std["packs_cleared_frac"])
                    + _W_SPR * float(_rs_spr["packs_cleared_frac"])
                    + _W_SCAT * float(_rs_scat["packs_cleared_frac"]),
                    3,
                ),
                "sustain_ok": bool(_rs_std["sustain_ok"] and _rs_spr["sustain_ok"] and _rs_scat["sustain_ok"]),
            }
        cl_dense = _run_pack_ttk_clear_sim(0.75, record_shared_ledgers=False)
        pack_geometry_sensitivity = {
            "dense": {
                "coord_scale": 0.75,
                "pack_ttk_s": cl_dense["pack_ttk_s"],
                "clear_dps": int(mech.lua_round(cl_dense["clear_dps"])),
                "packs_cleared_frac": cl_dense["packs_cleared_frac"],
                "avg_swings_per_pack": cl_dense["avg_swings_per_pack"],
                "earned_grasp_explosions_per_pack": cl_dense["earned_grasp_explosions_per_pack"],
                "grasp_overlap_hits_per_pack": cl_dense["grasp_overlap_hits_per_pack"],
            },
            "standard": {
                "coord_scale": 1.00,
                "pack_ttk_s": cl_std["pack_ttk_s"],
                "clear_dps": int(mech.lua_round(cl_std["clear_dps"])),
                "packs_cleared_frac": cl_std["packs_cleared_frac"],
                "avg_swings_per_pack": cl_std["avg_swings_per_pack"],
                "earned_grasp_explosions_per_pack": cl_std["earned_grasp_explosions_per_pack"],
                "grasp_overlap_hits_per_pack": cl_std["grasp_overlap_hits_per_pack"],
            },
            "spread": {
                "coord_scale": 1.45,
                "pack_ttk_s": cl_spread["pack_ttk_s"],
                "clear_dps": int(mech.lua_round(cl_spread["clear_dps"])),
                "packs_cleared_frac": cl_spread["packs_cleared_frac"],
                "avg_swings_per_pack": cl_spread["avg_swings_per_pack"],
                "earned_grasp_explosions_per_pack": cl_spread["earned_grasp_explosions_per_pack"],
                "grasp_overlap_hits_per_pack": cl_spread["grasp_overlap_hits_per_pack"],
            },
            "wide_scattered": {
                "coord_scale": 1.85,
                "pack_ttk_s": cl_scattered["pack_ttk_s"],
                "clear_dps": int(mech.lua_round(cl_scattered["clear_dps"])),
                "packs_cleared_frac": cl_scattered["packs_cleared_frac"],
                "avg_swings_per_pack": cl_scattered["avg_swings_per_pack"],
                "earned_grasp_explosions_per_pack": cl_scattered["earned_grasp_explosions_per_pack"],
                "grasp_overlap_hits_per_pack": cl_scattered["grasp_overlap_hits_per_pack"],
            },
        }

    # Separate discrete Ambush 1-shot probabilities from expected Ambush damage!
    if eff_clear_mode == "blade_of_night" and bon_sp is not None:
        amb_dm_s = float(cl_std["ambush_dark_sample"])
        cl_oneshot_white_prob = _discrete_2dw_exceed_prob(
            clear_hit_chance, bon_pc_amb, bon_amb_1w_nc_base * amb_dm_s, bon_amb_1w_cr_base * amb_dm_s, cl_mon_life
        )
        cl_oneshot_magic_prob = _discrete_2dw_exceed_prob(
            clear_hit_chance,
            bon_pc_amb,
            bon_amb_1w_nc_base * amb_dm_s,
            bon_amb_1w_cr_base * amb_dm_s,
            clear_magic_hp_ref,
        )
    else:
        sa_amb_1w_exp = cl_ambush_dmg_sample / 2.0
        sa_cdm_amb = (cdb_clear_amb + sa_cdb_bonus) / 100.0
        sa_amb_cm = 1.0 + clear_pc_amb * sa_cdm_amb
        sa_amb_1w_nc = (sa_amb_1w_exp / max(1e-9, clear_hit_chance)) / max(1e-9, sa_amb_cm)
        sa_amb_1w_cr = sa_amb_1w_nc * (1.0 + sa_cdm_amb)
        cl_oneshot_white_prob = _discrete_2dw_exceed_prob(
            clear_hit_chance, clear_pc_amb, sa_amb_1w_nc, sa_amb_1w_cr, cl_mon_life
        )
        cl_oneshot_magic_prob = _discrete_2dw_exceed_prob(
            clear_hit_chance, clear_pc_amb, sa_amb_1w_nc, sa_amb_1w_cr, clear_magic_hp_ref
        )
    clear_grasp_trigger_prob = (
        round(min(1.0, float(cl_std["earned_grasp_explosions_per_pack"]) / 10.0), 3)
        if eff_clear_mode == "blade_of_night"
        else 0.0
    )
    clear_remnant_collection_prob = (
        round(min(1.0, cl_darkness_remnants_per_pack / _REMNANT_MAX_COLLECT_PER_PACK), 3)
        if eff_clear_mode == "blade_of_night"
        else 0.0
    )
    cl_pack_kill_white_prob = round(
        _W_STD * float(cl_std["white_killed_frac"])
        + _W_SPR * float(cl_spread["white_killed_frac"])
        + _W_SCAT * float(cl_scattered["white_killed_frac"]),
        3,
    )
    cl_pack_kill_magic_prob = round(
        _W_STD * float(cl_std["magic_killed_frac"])
        + _W_SPR * float(cl_spread["magic_killed_frac"])
        + _W_SCAT * float(cl_scattered["magic_killed_frac"]),
        3,
    )
    clear_pack_oneshot_magic = bool(cl_oneshot_magic_prob >= 0.50)
    clear_pack_kill_ratio_magic = round(cl_ambush_dmg_sample / max(1.0, clear_magic_hp_ref), 2)
    clear_grasp_radius_m = round(r_grasp_m, 2) if eff_clear_mode == "blade_of_night" else 0.0
    # Transparent Pack-TTK mapping score: uses the exact same 45% standard + 25% spread + 30% scattered mixed pack TTK & completion!
    clear_mapping_pack_score = round(
        100.0 * mixed_packs_cleared_frac * (2.0 / max(0.25, mixed_eff_pack_t)),
        2,
    )

    # Combat Evasion & EHP (incorporating Agile Succession, Escape Strategy / Careful Consideration, + Blind; additive slot EV!)
    agile_rec_u = up_acc["agile_rec"] / ss_dur if not _skip_uptimes else 1.0
    blind_u = up_acc["blind"] / ss_dur if not _skip_uptimes else 0.0
    p_hit_rec_est = max(0.05, min(0.95, 1.0 - ev_c_static))
    cond_ev_rec = p_hit_rec_est * agg["ev_been_hit_rec"] + (1.0 - p_hit_rec_est) * agg["ev_not_been_hit_rec"]
    # tree-1.0.0.json 30456 (High Alert) shares Killer Instinct's Full Life condition.
    # Neither this bonus nor Agile Succession belongs in unconditional Evasion.
    ev_inc_combat = (
        ev_inc_static + agile_rec_u * agg["ev_hit_recently"] + cond_ev_rec + full_life_uptime * agg["evasion_full_life"]
    )
    ev_raw_combat = (
        (
            gear["body_ev"] * max(0.0, 1.0 + (ev_inc_combat + agg["body_ev_inc"]) / 100.0)
            + other_ev_base * max(0.0, 1.0 + ev_inc_combat / 100.0)
        )
        * wd_ev_mult
        * flesh_less_mults["less_defences"]
    )
    def_combat = sc.compute_defense_summary(
        level=lv,
        life=float(life),
        energy_shield=float(es),
        armour=armour_raw,
        evasion=ev_raw_combat,
        raw_fire_res_pct=raw_f_res,
        raw_cold_res_pct=raw_c_res,
        raw_light_res_pct=raw_l_res,
        raw_chaos_res_pct=raw_ch_res,
        max_fire_res_pct=max_f_res,
        max_cold_res_pct=max_c_res,
        max_light_res_pct=max_l_res,
        max_chaos_res_pct=max_ch_res,
        deflection_pct_of_evasion=ev_to_deflect_pct,
        faster_es_recharge_start_pct=faster_es_rech_pct,
        phys_taken_as_fire_pct=phys_as_fire_pct,
        hit_conversions=def_hit_conv,
        protect_me_from_harm=use_protect,
        chaos_inoculation=is_ci,
        mind_over_matter_pct=mom_pct_eff,
        available_mana=float(sustain_rep.min_pool),
        enemy_blinded=blind_u > 0.0,
        blind_effect_mult=blind_u * (1.0 + agg["blind_effect_inc"] / 100.0),
        campaign_choices=camp_choices,
        monster_level=82,
        monster_profile="pinnacle",
    )
    mom_pool_combat = compute_mom_pool(life, float(sustain_rep.min_pool), mom_pct_eff)

    # Dynamic mana regen & Lavianga's Spirits rate scaled by phase-specific not-on-Low-Mana uptime
    chakra_ecl_u = ss_chakra_ecl_time / max(1e-6, ss_time_ecl) if ss_time_ecl > 0.0 else 0.0
    chakra_norm_u = ss_chakra_norm_time / max(1e-6, ss_time_norm) if ss_time_norm > 0.0 else 0.0
    shock_rec_u = min(1.0, max(0.0, ss_shock_rec_time / max(1e-6, ss_dur))) if _mreg_shock_extra != 0.0 else 0.0
    mreg_extra = agg["mreg_not_low_mana"]
    _mreg_shock_add = shock_rec_u * _mreg_shock_extra
    lav_norm_eff = sc.compute_laviangas_spirits_rate(
        lav_base_mps,
        flask_recovery_inc_pct=flask_rec_inc_tot,
        mana_regen_inc_pct=tot_mreg_pct_base + chakra_norm_u * mreg_extra + _mreg_shock_add,
        has_celestial_concoction=has_celestial,
        recovery_rate_mult=keystone_mana_rec_mult,
    )
    lav_ecl_eff = sc.compute_laviangas_spirits_rate(
        lav_base_mps,
        flask_recovery_inc_pct=flask_rec_inc_tot,
        mana_regen_inc_pct=tot_mreg_pct_base + chakra_ecl_u * mreg_extra + _mreg_shock_add,
        has_celestial_concoction=has_celestial,
        recovery_rate_mult=keystone_mana_rec_mult,
    )
    base_mana_reg = float(mana) * (mech.BASE_MANA_REGEN_PCT_PER_S / 100.0) * keystone_mana_rec_mult
    # Meta Comet triggers already deducted mana live inside the boss combat ledger (`ss_mana_spend_ecl/norm`),
    # so we do NOT double-add `meta_comet_mana_per_s` here!
    mana_cost_ecl = ss_mana_spend_ecl / max(1e-6, ss_time_ecl) if ss_time_ecl > 0.0 else sa_cost * avg_aps
    mana_cost_norm = ss_mana_spend_norm / max(1e-6, ss_time_norm) if ss_time_norm > 0.0 else sa_cost * avg_aps
    leech_mps = mana_ledger.total_leech_effective / max(1e-6, sim_dur)
    norm_leech_mps = ss_leech[0] / max(1e-6, ss_time_norm)
    eclipse_leech_mps = ss_leech[1] / max(1e-6, ss_time_ecl)
    mana_rec_norm = (
        base_mana_reg * max(0.1, 1.0 + (tot_mreg_pct_base + chakra_norm_u * mreg_extra + _mreg_shock_add) / 100.0)
        + lav_norm_eff
        + norm_leech_mps
    )
    mana_rec_ecl = (
        base_mana_reg * max(0.1, 1.0 + (tot_mreg_pct_base + chakra_ecl_u * mreg_extra + _mreg_shock_add) / 100.0)
        + lav_ecl_eff
        + eclipse_leech_mps
    )
    lav_norm = lav_norm_eff
    lav_ecl = lav_ecl_eff
    ee_life_cost_s = ss_ee_life_spend / ss_dur if ee_mana_to_life else 0.0
    # HIGH-3: Deduct converted Mana->Life costs from the honest Life sustain gate as well!
    if life_conv_frac > 0.0:
        _avg_mana_paid_s = (ss_mana_spend_ecl + ss_mana_spend_norm) / max(1e-6, ss_dur)
        conv_life_cost_s = (
            _avg_mana_paid_s * (life_conv_frac / max(1e-6, 1.0 - life_conv_frac))
            if life_conv_frac < 0.999
            else sa_base_mana * sa_sup_mult * avg_aps
        )
    else:
        conv_life_cost_s = 0.0
    total_life_cost_s = ee_life_cost_s + conv_life_cost_s
    # Honest Life sustain gate for Life-cost supports (Atalui's Bloodletting & mana_cost_to_life):
    passive_life_rec_s = float(life) * (agg.get("life_regen_pct", 0.0) / 100.0) + agg.get("life_regen_flat", 0.0)
    life_sustain_ok = (total_life_cost_s <= 0.0) or (
        not is_ci and total_life_cost_s <= passive_life_rec_s + 0.02 * float(life)
    )
    # Meta Comet discrete triggers and mana spikes are accounted live inside `mana_ledger` (both boss & clear).
    boss_oom_events = sustain_rep.oom_events
    clear_oom_events = int(cl_mana.oom_events) + int(cl_spread["oom_events"])
    oom_events = boss_oom_events + clear_oom_events
    sustain_ok_exact = bool(
        sustain_rep.is_sustainable
        and clear_sustain_ok
        and mana_rec_norm >= mana_cost_norm
        and mana_rec_ecl >= mana_cost_ecl
        and life_sustain_ok
    )

    # Honest Multi-Objective Score: Bossing (sustained + TTK), Clearing, and CAPPED Defense!
    # Below safety/EHP floors, def_score rewards climbing cleanly to qualification; once qualified,
    # defense reward is hard-capped (leaving only a <1.0 pt saturating tie-breaker for efficient
    # near-ties) so qualified candidates strictly prioritize Boss + Clear DPS over excess tankiness.
    # Way of the Mountain (51546, `Martial_Artist.txt`): while you have Mountain's Teachings (`mountain_uptime`),
    # hits <= 30% max Life deal 40% less damage + 50% more Stun Threshold (honest multi-hit EHP only; NOT pinnacle one-shot phys_mh!).
    mountain_ehp_mult = 1.0 + 0.15 * mountain_uptime
    # Fidelio Lucky Deflection (+8% effective multi-hit mitigation; not pinnacle one-shot phys_mh)
    fidelio_ehp_mult = 1.08 if _fidelio_on else 1.0
    pob_default_total_ehp_est = (
        estimate_pob_default_total_ehp(
            life=float(life),
            energy_shield=float(es) + float(g.get("runic_ward", 0.0)),
            armour=armour_raw,
            evade_chance=ev_c_static,
            deflect_chance=def_static.deflect_chance,
            fire_res_pct=float(f_res),
            cold_res_pct=float(c_res),
            light_res_pct=float(l_res),
            chaos_res_pct=float(ch_res),
            phys_taken_as_fire_pct=phys_as_fire_pct,
            chaos_inoculation=is_ci,
            mom_pool=mom_pool_static,
        )
        * low_life_dr_ehp_mult
        * mountain_ehp_mult
        * fidelio_ehp_mult
    )
    eff_chaos_mh = (
        4.0 * def_static.phys_max_hit if is_ci else min(4.0 * def_static.phys_max_hit, def_static.chaos_max_hit)
    )
    boss_score = math.log1p(max(0.0, sustained_boss_dps) / 100_000.0) * 100.0
    # AoE coverage is already modeled once and scoped per-skill inside Clear sim (`clear_sa_aoe_cov` / `clear_global_aoe_cov`).
    # Retain movement speed QoL here without double-penalizing reduced AoE.
    clear_mult_qol = 1.0 + 0.004 * max(0.0, eff_ms_pct)
    clear_score = math.log1p(max(0.0, clear_dps * clear_mult_qol) / 100_000.0) * 65.0
    pool_target = float(POOL_FLOORS[tier])
    ehp_target = float(DEF_EHP_TARGETS[tier])
    phys_mh_target = pool_target
    ele_mh_pen_target = pool_target / 0.40
    chaos_mh_target = pool_target * 2.0
    def_base = (
        12.0 * min(1.0, max(0.0, def_static.phys_max_hit) / phys_mh_target)
        + 10.0 * min(1.0, max(0.0, def_pinnacle_pen.ele_max_hit) / ele_mh_pen_target)
        + 6.0 * min(1.0, max(0.0, eff_chaos_mh) / chaos_mh_target)
        + 10.0 * min(1.0, max(0.0, pob_default_total_ehp_est) / ehp_target)
    )
    # Bounded <1.0 pt efficient near-tie bonus ONLY once EHP target is met (never justifies sacrificing DPS).
    ehp_excess_ratio = max(0.0, pob_default_total_ehp_est / ehp_target - 1.0)
    def_tiebreak = 1.0 * (1.0 - math.exp(-0.5 * ehp_excess_ratio))
    def_score = def_base + def_tiebreak
    sim_ehp_floor = float(SIM_EHP_FLOORS[tier])
    ehp_gate_pen = (
        (-40.0 - 40.0 * max(0.0, 1.0 - pob_default_total_ehp_est / sim_ehp_floor))
        if (sim_ehp_floor > 0.0 and pob_default_total_ehp_est < sim_ehp_floor)
        else 0.0
    )
    sust_pen = 0.0 if sustain_ok_exact else (-50.0 - 5.0 * oom_events)
    score = boss_score + clear_score + def_score + sust_pen + ehp_gate_pen

    herald_packs = sum(pk["ice_events"]["packs_with_herald_damage"] for pk in (cl_std, cl_spread))
    ice_shatters = sum(pack["ice_events"]["non_herald_shatters"] for pack in (cl_std, cl_spread))
    damaging_ice_explosions = sum(pack["ice_events"]["damaging_ice_explosions"] for pack in (cl_std, cl_spread))
    non_rare_shatters = sum(
        pack["ice_events"]["white_shatters"] + pack["ice_events"]["magic_shatters"] for pack in (cl_std, cl_spread)
    )
    ash_overkills = sum(pack["ice_events"]["ash_overkills"] for pack in (cl_std, cl_spread))
    ash_explosions = sum(pack["ice_events"]["damaging_ash_explosions"] for pack in (cl_std, cl_spread))
    thunder_bolts = round(sum(pack["ice_events"]["thunder_bolts"] for pack in (cl_std, cl_spread)), 4)
    blood_explosions = sum(pack["ice_events"]["damaging_blood_explosions"] for pack in (cl_std, cl_spread))
    chayula_explosions = sum(int(pack["ice_events"].get("chayula_explosions", 0)) for pack in (cl_std, cl_spread))
    damaging_chayula_explosions = sum(
        int(pack["ice_events"].get("damaging_chayula_explosions", 0)) for pack in (cl_std, cl_spread)
    )
    chayula_decay_consumed = round(
        sum(float(pack["ice_events"].get("chayula_decay_consumed", 0.0)) for pack in (cl_std, cl_spread)), 1
    )
    chayula_packs = sum(int(pack["ice_events"].get("packs_with_chayula_damage", 0)) for pack in (cl_std, cl_spread))
    # Canonical 3-layout (45% standard + 25% spread + 30% scattered) swings per pack shared across all metrics.
    avg_swings_per_pack = cl_swings_per_pack
    # Exact 1-shot wipe detector for the 8 standard+spread packs tested by `passes_flashy_herald_gate`.
    clear_std_spread_oneshot = bool(
        float(cl_std["avg_swings_per_pack"]) <= 1.05 and float(cl_spread["avg_swings_per_pack"]) <= 1.05
    )
    # Stress the freeze threshold independently. Increasing HP can mask a
    # failure by allowing another hit. Keep shock and boss stats unchanged.
    freeze_stress = {}
    freeze_margin_packs = 0
    herald_2x_sustained = False
    herald_packs_2x = 0
    damaging_ice_2x = 0
    damaging_ash_2x = 0
    thunder_bolts_2x = 0.0
    damaging_blood_2x = 0
    damaging_chayula_2x = 0
    chayula_packs_2x = 0
    alternate_clear_2x = {}
    if freeze_profile.get("ambush"):
        amb = freeze_profile["ambush"]
        # Use the weakest observed Ambush on either layout. No Ice Bite credit.
        amb["critical_hit_chance_per_hand"] = clear_hit_chance * (
            bon_pc_amb if eff_clear_mode == "blade_of_night" else clear_pc_amb
        )
        amb["no_cold_conflux"] = True
        amb["polcirkeln"] = bool(ring_polcirkeln)
        if ring_polcirkeln:
            _chill_m = max(0.1, 1.0 + agg["chill_mag"] / 100.0)
            _cold_at_lethal = amb.get("cold_share", 0.0) * cl_mon_life
            amb["polcirkeln_chill_ok"] = mech.chill_magnitude(_cold_at_lethal, cl_ail_th, _chill_m) > 0.0
        amb["min_measured_multiplier"] = min(cl_std["least_ambush_mult"], cl_spread["least_ambush_mult"])
        amb["weak_crit_buildup_at_double_threshold"] = mech.freeze_buildup_fraction(
            amb["cold_per_hand"].get("crit_min", 0) * amb["min_measured_multiplier"],
            2 * cl_poise_th,
            amb["buildup_multiplier"],
        )
    if eff_herald_mode == "ice" and non_rare_shatters >= 8:
        for hp, threshold in ((1, 1), (1, 2), (2, 2), (3, 3), (4, 4)):
            if hp == 4 and (not detailed or skip_diagnostics):
                break
            probes = (
                (cl_std, cl_spread)
                if threshold == 1
                else tuple(
                    _run_pack_ttk_clear_sim(
                        layout, record_shared_ledgers=False, hp_scale=hp, freeze_threshold_scale=threshold
                    )
                    for layout in (1.0, 1.45)
                )
            )
            stats = {
                k: sum(pk["ice_events"][k] for pk in probes)
                for k in (
                    "white_shatters",
                    "magic_shatters",
                    "packs_with_non_rare_shatter",
                    "packs_with_herald_damage",
                    "damaging_ice_explosions",
                )
            }
            stats["sustained"] = all(pk["sustain_ok"] and pk["packs_cleared_frac"] == 1.0 for pk in probes)
            stats["mana_sustained"] = all(pk["sustain_ok"] for pk in probes)
            freeze_stress[f"hp{hp}_threshold{threshold}"] = stats
            if hp == 1 and threshold == 2:
                freeze_margin_packs = stats["packs_with_non_rare_shatter"]
            if hp == 2:
                herald_2x_sustained = stats["sustained"]
                herald_packs_2x = stats["packs_with_herald_damage"]
                damaging_ice_2x = stats["damaging_ice_explosions"]
                if ho_chayula_active:
                    damaging_chayula_2x = sum(
                        int(pk["ice_events"].get("damaging_chayula_explosions", 0)) for pk in probes
                    )
                    chayula_packs_2x = sum(int(pk["ice_events"].get("packs_with_chayula_damage", 0)) for pk in probes)
                    alternate_clear_2x = {
                        "packs_with_grasp_or_herald": sum(pk["packs_with_secondary_damage"] for pk in probes),
                        "packs_with_herald_damage": herald_packs_2x,
                        "packs_with_chayula_damage": chayula_packs_2x,
                        "packs_cleared": sum(round(4 * pk["packs_cleared_frac"]) for pk in probes),
                        "packs_cleared_frac": sum(pk["packs_cleared_frac"] for pk in probes) / 2,
                        "mana_sustained": all(pk["sustain_ok"] for pk in probes),
                        "white_killed_frac": sum(pk["white_killed_frac"] for pk in probes) / 2,
                        "magic_killed_frac": sum(pk["magic_killed_frac"] for pk in probes) / 2,
                    }
            if not detailed and (
                not stats["mana_sustained"]
                or (tier == "chase" and not stats["sustained"])
                or stats["packs_with_non_rare_shatter"] < 8
            ):
                break
    elif eff_herald_mode in ("ash", "thunder", "blood") or ho_chayula_active:
        probes = tuple(
            _run_pack_ttk_clear_sim(layout, record_shared_ledgers=False, hp_scale=2.0, freeze_threshold_scale=2.0)
            for layout in (1.0, 1.45)
        )
        herald_2x_sustained = all(pk["sustain_ok"] and pk["packs_cleared_frac"] == 1.0 for pk in probes)
        herald_packs_2x = sum(pk["ice_events"]["packs_with_herald_damage"] for pk in probes)
        damaging_ash_2x = sum(pk["ice_events"]["damaging_ash_explosions"] for pk in probes)
        thunder_bolts_2x = round(sum(pk["ice_events"]["thunder_bolts"] for pk in probes), 4)
        damaging_blood_2x = sum(pk["ice_events"]["damaging_blood_explosions"] for pk in probes)
        damaging_chayula_2x = sum(int(pk["ice_events"].get("damaging_chayula_explosions", 0)) for pk in probes)
        chayula_packs_2x = sum(int(pk["ice_events"].get("packs_with_chayula_damage", 0)) for pk in probes)
        # Count Grasp & Herald separately at 2x HP so gate can require actual Herald damage + full pack clear.
        alternate_clear_2x = {
            "packs_with_grasp_or_herald": sum(pk["packs_with_secondary_damage"] for pk in probes),
            "packs_with_herald_damage": herald_packs_2x,
            **({"packs_with_chayula_damage": chayula_packs_2x} if ho_chayula_active else {}),
            "packs_cleared": sum(round(4 * pk["packs_cleared_frac"]) for pk in probes),
            "packs_cleared_frac": sum(pk["packs_cleared_frac"] for pk in probes) / 2,
            "mana_sustained": all(pk["sustain_ok"] for pk in probes),
            "white_killed_frac": sum(pk["white_killed_frac"] for pk in probes) / 2,
            "magic_killed_frac": sum(pk["magic_killed_frac"] for pk in probes) / 2,
        }
    if ambush_trials:
        if (
            ambush_trials < 2
            or ambush_trials % 2
            or eff_herald_mode != "ice"
            or not math.isclose(bon_amb_c_base, bon_amb_1w_base)
            or clear_hit_chance != 1.0
            or bon_has_ice_bite2
            or inev
            or _sa_has_lucky_ambush
        ):
            raise ValueError("Ambush sensitivity needs paired layouts and ordinary fully cold, accurate, unbuffed hits")
        # Separate from the ranking score. Other attacks still use expected
        # damage. Count actual neighbor hits, never post-kill blast animations.
        probes_by_mode = {}
        for hp, threshold in ((1, 2), (2, 2), (3, 3), (4, 4)):
            for shared in (False, True):
                for low in (False, True):
                    label = f"hp{hp}_threshold{threshold}_{'shared' if shared else 'independent'}_{'min' if low else 'uniform'}"
                    counts = defaultdict(int)
                    for trial in range(ambush_trials):
                        pk = _run_pack_ttk_clear_sim(
                            (1.0, 1.45)[trial % 2],
                            record_shared_ledgers=False,
                            hp_scale=hp,
                            freeze_threshold_scale=threshold,
                            roll_rng=random.Random(173117 + ambush_trial_offset + trial),
                            shared_crit=shared,
                            minimum_roll=low,
                        )
                        counts["packs"] += 4
                        counts["cleared"] += round(4 * pk["packs_cleared_frac"])
                        counts["shatter"] += pk["ice_events"]["packs_with_non_rare_shatter"]
                        counts["ice_damage"] += pk["ice_events"]["packs_with_herald_damage"]
                        counts["grasp_or_ice_damage"] += pk["packs_with_secondary_damage"]
                        counts["oom_events"] += pk["oom_events"]
                    probes_by_mode[label] = dict(counts)
        freeze_profile["ambush_roll_sensitivity"] = probes_by_mode
    # Verified flashiness sources: STRICTLY observable visual/triggered effects with measured >0 procs/damage
    # (ZERO invisible/stat-only buffs: Unbound Avatar, Into the Breach, Archon of Chayula, Hollow Focus, Mageblood!).
    trampletoe_procs_tot = (
        int(cl_std.get("trampletoe_procs", 0))
        + int(cl_spread.get("trampletoe_procs", 0))
        + int(cl_scattered.get("trampletoe_procs", 0))
    )
    meta_comet_clear_procs = float(
        int(cl_std.get("meta_comet_clear_procs", 0))
        + int(cl_spread.get("meta_comet_clear_procs", 0))
        + int(cl_scattered.get("meta_comet_clear_procs", 0))
    )
    _meta_comet_cap_dmg = (
        float(cl_std.get("cap_meta_comet", 0.0))
        + float(cl_spread.get("cap_meta_comet", 0.0))
        + float(cl_scattered.get("cap_meta_comet", 0.0))
    )
    _clear_cap_all = (
        float(cl_std.get("cap_tot", 0.0))
        + float(cl_spread.get("cap_tot", 0.0))
        + float(cl_scattered.get("cap_tot", 0.0))
    )
    meta_comet_boss_share_pct = round(100.0 * meta_comet_boss_dps / max(1.0, sustained_boss_dps), 3)
    meta_comet_clear_share_pct = round(100.0 * _meta_comet_cap_dmg / max(1.0, _clear_cap_all), 3)
    meta_comet_clear_verified = bool(
        eff_meta_mode in ("coea_comet", "coc_comet")
        and meta_comet_clear_procs >= META_COMET_MIN_CLEAR_PROCS
        and meta_comet_clear_share_pct >= META_COMET_MIN_CLEAR_SHARE_PCT
    )
    meta_comet_flashy_verified = bool(
        eff_meta_mode in ("coea_comet", "coc_comet")
        and meta_comet_triggers_s > 0.0
        and (meta_comet_boss_share_pct >= META_COMET_MIN_BOSS_SHARE_PCT or meta_comet_clear_verified)
    )
    volatile_shades_std_procs = int(cl_std.get("volatile_shades_procs", 0))
    volatile_shades_spread_procs = int(cl_spread.get("volatile_shades_procs", 0))
    volatile_shades_procs_tot = volatile_shades_std_procs + volatile_shades_spread_procs
    _vol_cap_dmg = float(cl_std.get("cap_vol_shades", 0.0)) + float(cl_spread.get("cap_vol_shades", 0.0))
    _clear_cap_tot = float(cl_std.get("cap_tot", 0.0)) + float(cl_spread.get("cap_tot", 0.0))
    volatile_shades_clear_share_pct = round(100.0 * _vol_cap_dmg / max(1.0, _clear_cap_tot), 2)
    volatile_shades_flashy_verified = bool(
        volatile_shades_procs_tot >= VOLATILE_SHADES_MIN_CLEAR_PROCS
        and volatile_shades_std_procs >= 1
        and volatile_shades_spread_procs >= 1
        and volatile_shades_clear_share_pct >= VOLATILE_SHADES_MIN_CLEAR_SHARE_PCT
    )
    frozen_spite_procs_tot = (
        int(cl_std.get("frozen_spite_procs", 0))
        + int(cl_spread.get("frozen_spite_procs", 0))
        + int(cl_scattered.get("frozen_spite_procs", 0))
    )
    flashiness_sources: list[str] = []
    if eff_herald_mode != "none" and (
        herald_packs > 0
        or herald_packs_2x > 0
        or (eff_herald_mode == "ice" and (ice_shatters > 0 or damaging_ice_2x > 0))
        or (eff_herald_mode == "ash" and (ash_explosions > 0 or damaging_ash_2x > 0))
        or (eff_herald_mode == "thunder" and (thunder_bolts > 0 or thunder_bolts_2x > 0))
        or (eff_herald_mode == "blood" and (blood_explosions > 0 or damaging_blood_2x > 0))
    ):
        flashiness_sources.append(f"herald_{eff_herald_mode}")
    if use_ee and (ee_boss_dps > 0.0 or paid_casts.get("elemental_expression_clear", 0) > 0):
        flashiness_sources.append("elemental_expression")
    if ho_chayula_active and (
        chayula_explosions > 0 or damaging_chayula_2x > 0 or chayula_packs > 0 or ss_wrath_procs > 0
    ):
        flashiness_sources.append("herald_of_chayula")
    if _coming_calamity_on and (
        ice_shatters > 0 or ash_explosions > 0 or thunder_bolts > 0 or herald_packs > 0 or herald_packs_2x > 0
    ):
        flashiness_sources.append("coming_calamity_triherald")
    if eff_clear_mode == "whirling_blades" and clear_dps > 0.0:
        flashiness_sources.append("whirling_blades")
    # ONLY credit Blade Vortex in flashiness & clear AoE when Blade Vortex actually creates blades and deals
    # meaningful damage (boss > 0 OR clear blades created > 0 with >= 5% clear damage share; zero credit for phantom BV!).
    bv_clear_blades_created = (
        int(cl_std.get("bv_blades_created", 0))
        + int(cl_spread.get("bv_blades_created", 0))
        + int(cl_scattered.get("bv_blades_created", 0))
    )
    bv_clear_share_pct = round(
        100.0
        * (
            _W_STD * (float(cl_std.get("cap_bv_clear", 0.0)) / max(1e-9, float(cl_std["cap_tot"])))
            + _W_SPR * (float(cl_spread.get("cap_bv_clear", 0.0)) / max(1e-9, float(cl_spread["cap_tot"])))
            + _W_SCAT * (float(cl_scattered.get("cap_bv_clear", 0.0)) / max(1e-9, float(cl_scattered["cap_tot"])))
        ),
        2,
    )
    _bv_clear_active = bool(
        eff_use_blade_vortex
        and eff_clear_mode == "whirling_blades"
        and bv_clear_blades_created > 0
        and bv_clear_share_pct >= 5.0
        and clear_dps > 0.0
    )
    _bv_actually_active = bool(eff_use_blade_vortex and (ss_dmg_bv > 0.0 or _bv_clear_active))
    if _bv_actually_active:
        flashiness_sources.append("blade_vortex")
    if _fidelio_on:
        flashiness_sources.append("fidelio_curtain_call")
    if _eventide_on and (_mz_hit_clear > 0.0 or _mz_boss_dps > 0.0):
        flashiness_sources.append("midnight_zenith")
    if _gloomform_illusion_on:
        flashiness_sources.append("gloomform_shadow_illusion")
    if chayula_shared_teachings:
        flashiness_sources.append("dreamers_path")
    if eff_hollow_form:
        flashiness_sources.append("hollow_form")
    if chayula_grasp_of_void and void_illusion_dps > 0.0:
        flashiness_sources.append("void_illusion")
    if martial_hollow_resonance and hollow_resonance_dps > 0.0:
        flashiness_sources.append("hollow_resonance")
    if eff_clear_mode == "blade_of_night" and float(cl_std.get("earned_grasp_explosions_per_pack", 0.0)) > 0.0:
        flashiness_sources.append("grasp_of_darkness")
    if trampletoe_procs_tot > 0:
        flashiness_sources.append("legacy_of_trampletoe" if g.get("legacy_of_trampletoe", 0.0) > 0.0 else "trampletoe")
    if volatile_shades_flashy_verified:
        flashiness_sources.append("volatile_shades")
    if frozen_spite_procs_tot > 0:
        flashiness_sources.append("frozen_spite")
    if eff_meta_mode == "coea_comet" and meta_comet_flashy_verified:
        flashiness_sources.append("coea_comet")
    elif eff_meta_mode == "coc_comet" and meta_comet_flashy_verified:
        flashiness_sources.append("coc_comet")
    if choir_bolt_dps > 0.0:
        flashiness_sources.append("choir_lightning_bolt")
    if everlasting_moonbeams_active:
        flashiness_sources.append("everlasting_gaze_moonbeams")
    if batwing_brume_active:
        flashiness_sources.append("batwing_brume")
    if g.get("nightwalker", 0.0) > 0.0 and shades_total >= 8:
        flashiness_sources.append("nightwalker_8shades")
    elif shades_total >= 6:
        flashiness_sources.append("shade_swarm_6plus")
    elif shades_total >= 5:
        flashiness_sources.append("shade_swarm_5plus")

    # Effective clear radius (metres) from verified active clear AoE/chains only (never inflated by inactive skills).
    _base_clear_rad = (
        r_wb_m
        if eff_clear_mode == "whirling_blades"
        else (r_bon_amb_m if eff_clear_mode == "blade_of_night" else r_sa_m)
    )
    clear_effective_radius_m = _base_clear_rad
    if _bv_clear_active:
        clear_effective_radius_m = max(clear_effective_radius_m, r_bv_m)
    if eff_clear_mode == "blade_of_night" and float(cl_std.get("earned_grasp_explosions_per_pack", 0.0)) > 0.0:
        clear_effective_radius_m = max(clear_effective_radius_m, r_bon_amb_m + r_grasp_m)
    if eff_herald_mode != "none" and f"herald_{eff_herald_mode}" in flashiness_sources:
        _h_rad = (
            r_hoi_m
            if eff_herald_mode == "ice"
            else (r_hoa_m if eff_herald_mode == "ash" else (r_hob_m if eff_herald_mode == "blood" else 2.2))
        )
        clear_effective_radius_m = max(clear_effective_radius_m, _base_clear_rad + _h_rad)
    if "coming_calamity_triherald" in flashiness_sources:
        clear_effective_radius_m = max(clear_effective_radius_m, _base_clear_rad + max(r_hoi_m, r_hoa_m, 2.2))
    if "herald_of_chayula" in flashiness_sources:
        clear_effective_radius_m = max(clear_effective_radius_m, _base_clear_rad + r_hoc_m)
    if trampletoe_procs_tot > 0:
        clear_effective_radius_m = max(clear_effective_radius_m, _base_clear_rad + trampletoe_radius_m)
    if meta_comet_clear_verified:
        clear_effective_radius_m = max(clear_effective_radius_m, _meta_comet_radius_m)
    if use_ee and paid_casts.get("elemental_expression_clear", 0) > 0:
        clear_effective_radius_m = max(clear_effective_radius_m, r_ee_m)
    clear_effective_radius_m = round(clear_effective_radius_m, 3)

    # Verified active teleport/dash attack (strictly non-hardcoded: requires active ambush dash, WB dash, Dreamer's Path, or Batwing Brume!).
    _clear_shroud_casts_tot = int(cl_std.get("shroud_casts_4packs", 0)) + int(cl_spread.get("shroud_casts_4packs", 0))
    has_active_teleport_attack = bool(
        batwing_brume_active
        or chayula_shared_teachings
        or (
            clear_dps > 0.0
            and (
                eff_clear_mode == "whirling_blades"
                or (eff_clear_mode == "blade_of_night" and _clear_shroud_casts_tot > 0)
                or (eff_clear_mode == "shadow_assault" and (_clear_shroud_casts_tot > 0 or shades_total > 0))
            )
        )
    )
    attack_travel_distance_m = (
        7.8
        if (eff_clear_mode == "blade_of_night" and has_active_teleport_attack)
        else (
            6.0
            if (eff_clear_mode == "whirling_blades" and has_active_teleport_attack)
            else (
                6.8
                if (eff_clear_mode == "shadow_assault" and has_active_teleport_attack)
                else (8.0 if chayula_shared_teachings else 0.0)
            )
        )
    )
    periodic_buff_buttons = (
        (1 if paid_casts.get("whispers", 0) > 0 else 0)
        + (1 if paid_casts.get("unbound_avatar", 0) > 0 else 0)
        + (1 if (use_despair_manual and despair_active_lv > 0) else 0)
        + (1 if (chayula_archon and archon_uptime > 0.0) else 0)
        + (1 if everlasting_moonbeams_active else 0)
    )

    # Distinct active buttons pressed during clear & bossing (Blink replaces dodge roll; Blasphemy is passive aura).
    clear_active_buttons = 1 + (1 if paid_casts.get("shroud_clear", 0) > 0 else 0)
    boss_active_buttons = (
        1
        + (1 if paid_casts.get("eclipse", 0) > 0 else 0)
        + (1 if paid_casts.get("shroud", 0) > 0 else 0)
        + (1 if paid_casts.get("whispers", 0) > 0 else 0)
        + (1 if paid_casts.get("unbound_avatar", 0) > 0 else 0)
        + (1 if (use_despair_manual and despair_active_lv > 0) else 0)
        + (1 if (chayula_archon and archon_uptime > 0.0) else 0)
        + (1 if everlasting_moonbeams_active else 0)
    )

    monk_open_diag: dict[str, object] = {
        "ascendancy": eff_asc,
        "recent_mana_flask": bool(recent_mana_flask),
        "flask_as_8s": round(flask_as_8s, 2),
        "flask_ele_atk_8s": round(flask_ele_atk_8s, 2),
        "flask_mom_8s": round(flask_mom_8s, 2),
        "belt_cowards_legacy": bool(belt_cowards_legacy),
        "player_low_life": bool(player_low_life),
        "despair_self_res_pen": round(0.0 if is_ci else despair_self_res_pen, 1),
        "low_life_dr_pct": round(low_life_dr_pct, 1),
        "jagged_edge_shards": int(jagged_edge_shards),
        "purple_flame_stacks": round(purple_flame_stacks, 2),
        "purple_extra_chaos_pct": round(purple_extra_chaos * 100.0, 1),
        "purple_extra_chaos_clear_pct": round(purple_extra_chaos_clear * 100.0, 1),
        "pickup_frac": _itb_pickup_frac if chayula_waking_dream else 0.0,
        "itb_supports": list(skill_bar_cfg.get("itb_sups") or ()),
        "archon_supports": list(skill_bar_cfg.get("archon_sups") or ()),
        "use_withering_presence": bool(use_withering_presence),
        "withering_presence_prolonged": bool(withering_presence_prolonged),
        "withering_presence_lv": int(wp_active_lv),
        "wp_wither_stacks": round(wp_wither_stacks, 2),
        "wither_stacks": round(wither_stacks, 2),
        "wither_chaos_taken_mult": round(wither_chaos_taken_mult, 4),
        "withering_disintegration": bool(has_wither_disint),
        "blackflame_active": bool(_ring_blackflame_on),
        "ignite_boss_dps": round(ss_dmg_ignite / ss_dur, 1),
        "blackflame_wither_avg_stacks": round(ss_wither_stacks_w / ss_dur, 2) if _ignite_dot_on else 0.0,
        "blackflame_ignite_uptime_pct": round(100.0 * ss_ignite_time_w / ss_dur, 2) if _ignite_dot_on else 0.0,
        "breachlord_fully_broken_uptime_pct": round(100.0 * ss_fb_time / ss_dur, 2),
        "breachlord_armour_breaks": int(ss_ab_procs),
        "breachlord_full_breaks": int(ss_fb_procs),
        "sa_oisins_oath": bool(_sa_oisins_oath),
        "sa_breachlords_rift": bool(_sa_breachlords_rift),
        "bon_oisins_oath": bool(bon_has_oisins_oath),
        "bon_breachlords_rift": bool(bon_has_breachlords_rift),
        "dot_dps": 0.0 if has_wither_disint else round(ss_dmg_ignite / ss_dur, 1),
        "has_dominion": bool(has_dominion),
        "archon_quality": eff_archon_q,
        "archon_uptime": round(archon_uptime, 4),
        "archon_more_pc_pct": round(archon_more_pc_eff * 100.0, 2),
        "chayula_tornado_dps": round(chayula_tornado_dps, 1),
        "dominion_tornado_scaled_dps": round(dominion_tornado_scaled_dps, 1),
        "void_illusion_dps": round(void_illusion_dps, 1),
        "herald_of_chayula_active": bool(ho_chayula_active),
        "clear_chayula_explosions": int(chayula_explosions),
        "clear_damaging_chayula_explosions": int(damaging_chayula_explosions),
        "clear_chayula_decay_consumed": float(chayula_decay_consumed),
        "despair_enemy_res_pen_pct": round(despair_enemy_res_pen * 100.0, 1),
        "despair_paid_casts": int(paid_casts.get("despair", 0)),
        "despair_failed_casts": int(failed_casts.get("despair", 0)),
        "despair_mana_spent": round(mana_spend_by_skill.get("despair", 0.0), 1),
        "despair_max_enemy_lv": int(despair_max_enemy_lv),
        "despair_blocked_by_level_cap": bool(despair_blocked_by_cap),
        "despair_uptime": round(despair_uptime, 4),
        "attrition_cull_s": round(attrition_cull_s, 2) if use_attrition else None,
        "hot_bolts_per_kill": float(hot_bolts_per_kill),
        "r_hoi_m": round(r_hoi_m, 4),
        "fists_preset": eff_fists_preset,
        "fists_all_skill_qual": int(fists_qual_bonus),
        "onslaught_uptime": round(onslaught_uptime, 4),
        "runic_meridians_sockets": 5 if eff_runic_meridians else 0,
        "hollow_focus_dps": round(hollow_focus_dps, 1),
        "hollow_resonance_dps": round(hollow_resonance_dps, 1),
        "hollow_resonance_rate_s": round(_hr_rate, 4),
        "mountain_uptime": round(mountain_uptime, 2),
        "extra_asc_boss_dps": round(extra_asc_boss_dps, 1),
        "martial_adept": bool(martial_adept),
        "martial_master": bool(martial_master),
        "martial_hollow_form": bool(martial_hollow_form),
        "martial_adept_es_recharge_delay_red_s": 1.6
        if (martial_adept and martial_master)
        else (0.4 if martial_adept else 0.0),
        "chayula_order_of_keepers": bool(chayula_order_of_keepers),
        "chayula_shared_teachings": bool(chayula_shared_teachings),
        "stealth_blocked_by_minion": bool(stealth_blocked_by_minion),
        "dreamers_path_cd_s": _effective_skill_cd(1.0) if chayula_shared_teachings else None,
        "boss_skill_mode": eff_boss_mode,
        "use_wb_glory_battery": bool(eff_use_wb_battery),
        "use_blade_vortex": bool(eff_use_blade_vortex),
        "wrath_boss_dps": round(ss_dmg_wrath / ss_dur, 1),
        "wb_boss_dps": round(ss_dmg_wb / ss_dur, 1),
        "bv_boss_dps": round(ss_dmg_bv / ss_dur, 1),
        "bv_mana_per_s": round(float(_bv_mana_per_s), 3) if eff_use_blade_vortex else 0.0,
        "bv_clear_blades_created": int(bv_clear_blades_created),
        "bv_clear_share_pct": float(bv_clear_share_pct),
        "ek_se_boss_dps": round(ss_dmg_ek_se / ss_dur, 1),
        "boss_wrath_procs": int(ss_wrath_procs),
        "boss_decay_detonated": round(ss_boss_decay_detonated, 1),
        "impale_dark_gained": round(ss_impale_dark_gained, 1),
        "bv_avg_blades": round(ss_bv_avg_blades_w / ss_dur, 2),
        "hoc_decay_per_hit": round(hoc_decay_per_hit, 2),
        "hoc_inc_decay_pct": round(_hoc_inc_decay_pct, 1),
        "coming_calamity": bool(_coming_calamity_on),
        "eventide_petals": bool(_eventide_on),
        "gloomform": bool(_gloomform_illusion_on),
        "fidelio": bool(_fidelio_on),
        "legacy_winters_bite": bool(_legacy_winters_bite_on),
        "blink_active_lv": int(blink_active_lv),
        "blink_cd_s": blink_cd_s,
        "blink_dist_m": blink_dist_m,
        "blasphemy_active_lv": int(blas_active_lv),
        "blasphemy_curse": eff_blas_curse if use_blasphemy_curse else None,
        "blasphemy_less_mag_pct": int(blas_less_mag_pct),
        "ew_active_lv": int(ew_active_lv),
        "ew_enemy_res_pen_pct": round(ew_enemy_res_pen * 100.0, 1),
        "ew_blocked_by_level_cap": bool(ew_blocked_by_cap),
        "use_soul_springs": bool(use_soul_springs),
        "meta_trigger_mode": eff_meta_mode,
        "meta_comet_triggers_s": round(meta_comet_triggers_s, 3),
        "meta_comet_boss_dps": round(meta_comet_boss_dps, 1),
        "meta_comet_boss_share_pct": float(meta_comet_boss_share_pct),
        "meta_comet_clear_procs": round(meta_comet_clear_procs, 2),
        "meta_comet_clear_share_pct": float(meta_comet_clear_share_pct),
        "meta_comet_clear_verified": bool(meta_comet_clear_verified),
        "meta_comet_flashy_verified": bool(meta_comet_flashy_verified),
        "meta_comet_mana_per_s": round(meta_comet_mana_per_s, 1),
        "choir_bolt_dps": round(choir_bolt_dps, 1),
        "everlasting_moonbeams_active": bool(everlasting_moonbeams_active),
        "batwing_brume_active": bool(batwing_brume_active),
        "batwing_brume_cd_s": batwing_brume_cd_s,
        "trampletoe_procs": int(trampletoe_procs_tot),
        "volatile_shades_procs": int(volatile_shades_procs_tot),
        "volatile_shades_std_procs": int(volatile_shades_std_procs),
        "volatile_shades_spread_procs": int(volatile_shades_spread_procs),
        "volatile_shades_clear_share_pct": float(volatile_shades_clear_share_pct),
        "volatile_shades_creator_levels": {"shroud": int(shroud_lv), "shadow_assault": int(sa_lv)},
        "shroud_volatile_pct": shroud_volatile_pct if shroud_shades_volatile else 0.0,
        "sa_volatile_pct": sa_volatile_pct if sa_shades_volatile else 0.0,
        "shroud_volatile_hit": round(shroud_volatile_hit, 1),
        "sa_volatile_hit": round(sa_volatile_hit, 1),
        "shroud_volatile_boss_hit": round(shroud_volatile_boss_hit, 1),
        "sa_volatile_boss_hit": round(sa_volatile_boss_hit, 1),
        "frozen_spite_procs": int(frozen_spite_procs_tot),
        "body_mode": eff_body_mode,
        "helm_mode": eff_helm_mode,
        "boots_mode": eff_boots_mode,
        "use_hoc_decay_support": bool(use_hoc_decay_support),
        "use_ethereal_knives": bool(use_ethereal_knives),
        "use_shadow_extraction": bool(use_shadow_extraction),
        "use_hollow_form": bool(eff_hollow_form),
        "belt_mode": eff_belt_mode,
        "blink_support_mode": eff_blink_sup_mode,
        "sustained_map_ms_pct": sustained_map_ms_pct,
        "clear_effective_radius_m": clear_effective_radius_m,
        "has_active_teleport_attack": bool(has_active_teleport_attack),
        "attack_travel_distance_m": attack_travel_distance_m,
        "periodic_buff_buttons": int(periodic_buff_buttons),
    }

    if not detailed:
        return {
            "tier": tier,
            "ascendancy": eff_asc,
            "asc_nodes": asc_nodes,
            "herald_mode": eff_herald_mode,
            "herald_of_chayula_active": bool(ho_chayula_active),
            "clear_skill_mode": eff_clear_mode,
            "flashiness_sources": flashiness_sources,
            "use_blink": bool(use_blink),
            "blink_level": int(blink_active_lv),
            "blink_quality": int(eff_blink_q_in),
            "blink_support_mode": eff_blink_sup_mode,
            "blink_cd_s": blink_cd_s,
            "blink_dist_m": blink_dist_m,
            "batwing_brume_active": bool(batwing_brume_active),
            "batwing_brume_cd_s": batwing_brume_cd_s,
            "body_mode": eff_body_mode,
            "helm_mode": eff_helm_mode,
            "boots_mode": eff_boots_mode,
            "boss_skill_mode": eff_boss_mode,
            "use_wb_glory_battery": bool(eff_use_wb_battery),
            "use_blade_vortex": bool(eff_use_blade_vortex),
            "use_hoc_decay_support": bool(use_hoc_decay_support),
            "use_ethereal_knives": bool(use_ethereal_knives),
            "use_shadow_extraction": bool(use_shadow_extraction),
            "use_hollow_form": bool(eff_hollow_form),
            "belt_mode": eff_belt_mode,
            "ring_original_sin": bool(ring_original_sin),
            "ring_blackflame": bool(_ring_blackflame_on),
            "use_belmunds_bane": bool(use_belmunds_bane),
            "meta_trigger_mode": eff_meta_mode,
            "use_volatile_shades": bool(use_volatile_shades),
            "use_frozen_spite": bool(use_frozen_spite),
            "use_soul_springs": bool(use_soul_springs),
            "trampletoe_procs": int(trampletoe_procs_tot),
            "volatile_shades_procs": int(volatile_shades_procs_tot),
            "volatile_shades_std_procs": int(volatile_shades_std_procs),
            "volatile_shades_spread_procs": int(volatile_shades_spread_procs),
            "volatile_shades_clear_share_pct": float(volatile_shades_clear_share_pct),
            "frozen_spite_procs": int(frozen_spite_procs_tot),
            "meta_comet_triggers_s": round(meta_comet_triggers_s, 3),
            "meta_comet_boss_dps": round(meta_comet_boss_dps, 1),
            "meta_comet_boss_share_pct": float(meta_comet_boss_share_pct),
            "meta_comet_clear_procs": round(meta_comet_clear_procs, 2),
            "meta_comet_clear_share_pct": float(meta_comet_clear_share_pct),
            "meta_comet_clear_verified": bool(meta_comet_clear_verified),
            "meta_comet_flashy_verified": bool(meta_comet_flashy_verified),
            "itb_supports": list(skill_bar_cfg.get("itb_sups") or ()),
            "archon_supports": list(skill_bar_cfg.get("archon_sups") or ()),
            "use_withering_presence": bool(use_withering_presence),
            "withering_presence_prolonged": bool(withering_presence_prolonged),
            "choir_bolt_dps": round(choir_bolt_dps, 1),
            "everlasting_moonbeams_active": bool(everlasting_moonbeams_active),
            "clear_effective_radius_m": clear_effective_radius_m,
            "has_active_teleport_attack": bool(has_active_teleport_attack),
            "attack_travel_distance_m": attack_travel_distance_m,
            "sustained_map_ms_pct": sustained_map_ms_pct,
            "periodic_buff_buttons": int(periodic_buff_buttons),
            "flat_skill_cd_s": flat_skill_cd_s,
            "use_blasphemy_curse": bool(use_blasphemy_curse),
            "blasphemy_curse": eff_blas_curse if use_blasphemy_curse else None,
            "blasphemy_quality": int(eff_blas_q_in),
            "clear_active_buttons": int(clear_active_buttons),
            "boss_active_buttons": int(boss_active_buttons),
            "skill_gem_slots_used": int(_slot_used_eg),
            "clear_avg_swings_per_pack": avg_swings_per_pack,
            "clear_std_spread_oneshot": clear_std_spread_oneshot,
            "freeze_profile": freeze_profile,
            "freeze_stress": freeze_stress,
            "clear_freeze_margin_packs": freeze_margin_packs,
            "clear_2x_sustained": herald_2x_sustained,
            "alternate_clear_2x": alternate_clear_2x,
            "clear_packs_with_herald_damage": herald_packs,
            "clear_2x_packs_with_herald_damage": herald_packs_2x,
            "clear_shatters": ice_shatters,
            "clear_damaging_ice_explosions": damaging_ice_explosions,
            "clear_2x_damaging_ice_explosions": damaging_ice_2x,
            "clear_non_rare_shatters": non_rare_shatters,
            "clear_ash_overkills": ash_overkills,
            "clear_ash_explosions": ash_explosions,
            "clear_2x_damaging_ash_explosions": damaging_ash_2x,
            "clear_thunder_bolts": thunder_bolts,
            "clear_2x_thunder_bolts": thunder_bolts_2x,
            "clear_blood_explosions": blood_explosions,
            "clear_2x_damaging_blood_explosions": damaging_blood_2x,
            "clear_chayula_explosions": chayula_explosions,
            "clear_damaging_chayula_explosions": damaging_chayula_explosions,
            "clear_2x_damaging_chayula_explosions": damaging_chayula_2x,
            "clear_packs_with_chayula_damage": chayula_packs,
            "clear_2x_packs_with_chayula_damage": chayula_packs_2x,
            "ring_polcirkeln": bool(ring_polcirkeln),
            "oh_weapon_base": gear.get("oh_weapon_base"),
            "score": round(score, 4),
            "boss_score": round(boss_score, 4),
            "clear_score": round(clear_score, 4),
            "def_score": round(def_score, 4),
            "sustained_boss_dps": int(mech.lua_round(sustained_boss_dps)),
            "clear_uncond_dps": int(mech.lua_round(clear_dps)),
            "defenses": {
                "pool": pool,
                "ehp_combat": int(mech.lua_round(def_combat.phys_ehp * low_life_dr_ehp_mult)),
                "pob_default_total_ehp_est": round(pob_default_total_ehp_est, 2),
            },
            "sustain": {"sustain_ok": sustain_ok_exact, "oom_events": oom_events},
        }

    # Optional empty-start TTK & Lav75 stress check
    empty_ttk_22m: float | None = None
    lav75_ok: bool | None = bool(sustain_ok_exact) if lavianga_roll_pct == 75.0 else None
    if not empty_start and not _ttk_22m_only and not skip_diagnostics and lavianga_roll_pct == 75.0:
        r_empty = eval_v7_build(
            node_ids,
            variant_key,
            tier,
            sup_key,
            detailed=True,
            empty_start=True,
            lavianga_roll_pct=75.0,
            attr_split_override=attr_split_override,
            blind_chance_override=blind_chance_override,
            shroud_blinds=shroud_blinds,
            shroud_in_hit_range=shroud_in_hit_range,
            full_life_uptime_override=full_life_uptime_override,
            jewel_loadout=jewel_loadout,
            disconnected_nodes=disconnected_nodes,
            amulet_anoint=amulet_anoint,
            enforce_jewel_price_caps=enforce_jewel_price_caps,
            enforce_jewel_tier_budget=enforce_jewel_tier_budget,
            travel_map=travel_map,
            travel_map_override=travel_map_override,
            geom=geom,
            karui_lesson=karui_lesson,
            ee_support_profile=ee_support_profile,
            ee_quality=eff_ee_quality,
            asc_overrides=asc_overrides,
            boss_enemy_power=boss_enemy_power,
            use_solar_amulet=use_solar_amulet,
            weapon_base=weapon_base,
            oh_weapon_base=oh_weapon_base,
            ring_polcirkeln=ring_polcirkeln,
            extra_spirit_buff=extra_spirit_buff,
            use_herald_of_ice=use_herald_of_ice,
            gear_suffix_profile=gear_suffix_profile,
            sa_supports_override=sa_supports_override,
            utility_supports=utility_supports,
            herald_mode=herald_mode,
            use_wind_dancer=use_wind_dancer,
            use_ghost_dance=use_ghost_dance,
            clarity_tier=clarity_tier,
            precision_tier=precision_tier,
            use_her_decl=use_her_decl,
            use_cloak=use_cloak,
            weapon_style=weapon_style,
            amulet_mode=amulet_mode,
            body_mode_override=body_mode_override,
            helm_mode_override=helm_mode_override,
            boots_mode=boots_mode,
            belt_mode=belt_mode,
            ring_original_sin=ring_original_sin,
            ring_blackflame=ring_blackflame,
            use_belmunds_bane=use_belmunds_bane,
            meta_trigger_mode=meta_trigger_mode,
            meta_comet_supports=meta_comet_supports,
            blink_support_mode=blink_support_mode,
            use_volatile_shades=use_volatile_shades,
            use_frozen_spite=use_frozen_spite,
            rune_profile=rune_profile,
            mageblood_preset=mageblood_preset,
            special_variant=special_variant,
            special_variant_removed_affix_index=special_variant_removed_affix_index,
            use_lavianga=use_lavianga,
            utility_gem_lv_cap=utility_gem_lv_cap,
            clear_skill_mode=eff_clear_mode,
            boss_skill_mode=eff_boss_mode,
            use_wb_glory_battery=bool(eff_use_wb_battery),
            use_blade_vortex=bool(eff_use_blade_vortex),
            use_hoc_decay_support=bool(use_hoc_decay_support),
            use_ethereal_knives=bool(use_ethereal_knives),
            use_shadow_extraction=bool(use_shadow_extraction),
            use_hollow_form=bool(eff_hollow_form),
            bon_supports_override=bon_sp["supports"] if bon_sp is not None else None,
            bon_quality=bon_q_eff,
            ascendancy=eff_asc,
            asc_nodes_override=asc_nodes,
            belt_cowards_legacy=belt_cowards_legacy,
            fists_preset=eff_fists_preset,
            use_jagged_edge=use_jagged_edge,
            use_rune_of_renown=use_rune_of_renown,
            use_despair=use_despair,
            use_blink=use_blink,
            blink_level=blink_level,
            blink_quality=eff_blink_q_in,
            use_blasphemy_curse=use_blasphemy_curse,
            blasphemy_curse=eff_blas_curse,
            blasphemy_quality=eff_blas_q_in,
            lucid_flame=lucid_flame,
            threads_of_chaos=threads_of_chaos,
            archon_quality=eff_archon_q,
            itb_supports=itb_supports,
            archon_supports=archon_supports,
            use_withering_presence=bool(use_withering_presence),
            withering_presence_prolonged=bool(withering_presence_prolonged),
            _ttk_22m_only=True,
            _skip_uptimes=True,
        )
        empty_ttk_22m = r_empty["offense"]["ttk_uber_22m"] if r_empty else None

    asc_short_names: list[str] = []
    _short_table = {
        "invoker": (
            ("23587", "Blizzard"),
            ("7621", "Thunder"),
            ("63713", "Sunder"),
            ("64031", "Unbound"),
            ("52448", "EE"),
            ("8143", "Grace"),
            ("65173", "Protect"),
            ("12876", "Meditate"),
        ),
        "acolyte_of_chayula": (
            ("50098", "Waking Dream"),
            ("52395", "Lucid Dreaming"),
            ("3781", "Threads of Chaos"),
            ("34817", "Herald of the Dreamer"),
            ("59759", "Chayula's Gift"),
            ("34567", "Archon"),
            ("25781", "Sap"),
            ("31116", "Void Illusion"),
        ),
        "martial_artist": (
            ("39595", "Stonefist"),
            ("39552", "Runic Meridians"),
            ("19370", "Hollow Focus"),
            ("17356", "Hollow Resonance"),
            ("51546", "Mountain"),
            ("41751", "Adept"),
            ("61586", "Master"),
        ),
    }[eff_asc]
    for _nid, _short in _short_table:
        if _nid in asc_nodes:
            asc_short_names.append(_short)
    amulet_lbl = (
        "Solar Amulet" if eff_amulet == "solar" else ("Amber Amulet" if eff_amulet == "amber" else "Hinekora's Sight")
    )
    style_lbl = "Physical" if w_style == "phys" else "Triple-Ele"
    asc_disp_name = str(MONK_ASCENDANCIES[eff_asc]["name"])
    dynamic_label = (
        f"{asc_disp_name} 1.0 {style_lbl} ({' + '.join(asc_short_names)} | {amulet_lbl})"
        if (
            eff_asc != "invoker"
            or asc_overrides is not None
            or asc_nodes_override is not None
            or use_solar_amulet is not None
            or amulet_mode is not None
            or weapon_style is not None
        )
        else vc["label"]
    )

    res_out: dict = {
        "score": round(score, 4),
        "variant": variant_key,
        "label": dynamic_label,
        "tier": tier,
        "level": lv,
        "ascendancy": eff_asc,
        "belt_cowards_legacy": bool(belt_cowards_legacy),
        "fists_preset": eff_fists_preset,
        "use_jagged_edge": bool(use_jagged_edge),
        "use_rune_of_renown": use_rune_of_renown,
        "use_despair": bool(use_despair),
        "use_blink": bool(use_blink),
        "blink_level": int(blink_active_lv),
        "blink_quality": int(eff_blink_q_in),
        "blink_cd_s": blink_cd_s,
        "blink_dist_m": blink_dist_m,
        "use_blasphemy_curse": bool(use_blasphemy_curse),
        "blasphemy_curse": eff_blas_curse if use_blasphemy_curse else None,
        "blasphemy_quality": int(eff_blas_q_in),
        "clear_active_buttons": int(clear_active_buttons),
        "boss_active_buttons": int(boss_active_buttons),
        "lucid_flame": lucid_flame,
        "threads_of_chaos": threads_of_chaos,
        "archon_quality": eff_archon_q,
        "itb_supports": list(skill_bar_cfg.get("itb_sups") or ()),
        "archon_supports": list(skill_bar_cfg.get("archon_sups") or ()),
        "use_withering_presence": bool(use_withering_presence),
        "withering_presence_prolonged": bool(withering_presence_prolonged),
        "flashiness_sources": flashiness_sources,
        "monk_open_diag": monk_open_diag,
        "supports": resolved_sup_key,
        "supports_label": sp["label"],
        "supports_list": list(sp["supports"]),
        "asc_nodes": asc_nodes,
        "karui_lesson": karui_lesson,
        "use_solar_amulet": use_solar,
        "amulet_mode": eff_amulet,
        "body_mode": eff_body_mode,
        "helm_mode": eff_helm_mode,
        "boots_mode": eff_boots_mode,
        "boss_skill_mode": eff_boss_mode,
        "use_wb_glory_battery": bool(eff_use_wb_battery),
        "use_blade_vortex": bool(eff_use_blade_vortex),
        "use_hoc_decay_support": bool(use_hoc_decay_support),
        "use_ethereal_knives": bool(use_ethereal_knives),
        "use_shadow_extraction": bool(use_shadow_extraction),
        "use_hollow_form": bool(eff_hollow_form),
        "belt_mode": eff_belt_mode,
        "ring_original_sin": bool(ring_original_sin),
        "ring_blackflame": bool(_ring_blackflame_on),
        "use_belmunds_bane": bool(use_belmunds_bane),
        "meta_trigger_mode": eff_meta_mode,
        "meta_comet_supports": list(meta_comet_supports) if meta_comet_supports is not None else None,
        "blink_support_mode": eff_blink_sup_mode,
        "use_volatile_shades": bool(use_volatile_shades),
        "use_frozen_spite": bool(use_frozen_spite),
        "use_soul_springs": bool(use_soul_springs),
        "trampletoe_procs": int(trampletoe_procs_tot),
        "volatile_shades_procs": int(volatile_shades_procs_tot),
        "volatile_shades_std_procs": int(volatile_shades_std_procs),
        "volatile_shades_spread_procs": int(volatile_shades_spread_procs),
        "volatile_shades_clear_share_pct": float(volatile_shades_clear_share_pct),
        "frozen_spite_procs": int(frozen_spite_procs_tot),
        "meta_comet_triggers_s": round(meta_comet_triggers_s, 3),
        "meta_comet_boss_dps": round(meta_comet_boss_dps, 1),
        "meta_comet_boss_share_pct": float(meta_comet_boss_share_pct),
        "meta_comet_clear_procs": round(meta_comet_clear_procs, 2),
        "meta_comet_clear_share_pct": float(meta_comet_clear_share_pct),
        "meta_comet_clear_verified": bool(meta_comet_clear_verified),
        "meta_comet_flashy_verified": bool(meta_comet_flashy_verified),
        "choir_bolt_dps": round(choir_bolt_dps, 1),
        "everlasting_moonbeams_active": bool(everlasting_moonbeams_active),
        "batwing_brume_active": bool(batwing_brume_active),
        "batwing_brume_cd_s": batwing_brume_cd_s,
        "clear_effective_radius_m": clear_effective_radius_m,
        "has_active_teleport_attack": bool(has_active_teleport_attack),
        "attack_travel_distance_m": attack_travel_distance_m,
        "sustained_map_ms_pct": sustained_map_ms_pct,
        "periodic_buff_buttons": int(periodic_buff_buttons),
        "flat_skill_cd_s": flat_skill_cd_s,
        "amulet_anoint": amulet_anoint,
        "weapon_base": gear["weapon_base"],
        "weapon_style": w_style,
        "gear_suffix_profile": gear_suffix_profile,
        "rune_profile": rune_profile,
        "mageblood_preset": mageblood_preset,
        "special_variant": special_variant,
        "special_variant_removed_affix_index": special_variant_removed_affix_index,
        "use_lavianga": eff_use_lavianga,
        "utility_gem_lv_cap": utility_gem_lv_cap,
        "extra_spirit_buff": extra_spirit_buff,
        "herald_mode": eff_herald_mode,
        "herald_of_chayula_active": bool(ho_chayula_active),
        "skill_gem_slots_used": int(_slot_used_eg),
        "clear_avg_swings_per_pack": avg_swings_per_pack,
        "clear_std_spread_oneshot": clear_std_spread_oneshot,
        "freeze_profile": freeze_profile,
        "freeze_stress": freeze_stress,
        "clear_freeze_margin_packs": freeze_margin_packs,
        "clear_2x_sustained": herald_2x_sustained,
        "alternate_clear_2x": alternate_clear_2x,
        "clear_packs_with_herald_damage": herald_packs,
        "clear_2x_packs_with_herald_damage": herald_packs_2x,
        "clear_shatters": ice_shatters,
        "clear_damaging_ice_explosions": damaging_ice_explosions,
        "clear_2x_damaging_ice_explosions": damaging_ice_2x,
        "clear_non_rare_shatters": non_rare_shatters,
        "clear_ash_overkills": ash_overkills,
        "clear_ash_explosions": ash_explosions,
        "clear_2x_damaging_ash_explosions": damaging_ash_2x,
        "clear_thunder_bolts": thunder_bolts,
        "clear_2x_thunder_bolts": thunder_bolts_2x,
        "clear_blood_explosions": blood_explosions,
        "clear_2x_damaging_blood_explosions": damaging_blood_2x,
        "clear_chayula_explosions": chayula_explosions,
        "clear_damaging_chayula_explosions": damaging_chayula_explosions,
        "clear_2x_damaging_chayula_explosions": damaging_chayula_2x,
        "clear_packs_with_chayula_damage": chayula_packs,
        "clear_2x_packs_with_chayula_damage": chayula_packs_2x,
        "ring_polcirkeln": bool(ring_polcirkeln),
        "oh_weapon_base": gear.get("oh_weapon_base"),
        "use_wind_dancer": use_wind_dancer,
        "use_ghost_dance": use_ghost_dance,
        "clarity_tier": eff_clarity_tier,
        "precision_tier": eff_precision_tier,
        "utility_supports": {
            "shroud_eff": skill_bar_cfg["shroud_eff"],
            "shroud_cdr": skill_bar_cfg["shroud_cdr"],
            "shroud_resilient": skill_bar_cfg["shroud_resilient"],
            "shroud_rapid_attacks": skill_bar_cfg["shroud_rapid_attacks"],
            "shroud_deatheater": skill_bar_cfg["shroud_deatheater"],
            "shroud_mag_area": skill_bar_cfg["shroud_mag_area"],
            "eclipse_eff": skill_bar_cfg["eclipse_eff"],
            "eclipse_rapid_cast": skill_bar_cfg["eclipse_rapid_cast"],
            "eclipse_mobility": skill_bar_cfg["eclipse_mobility"],
            "eclipse_reprieve": skill_bar_cfg["eclipse_reprieve"],
            "whispers_eff": skill_bar_cfg["whispers_eff"],
            "whispers_cdr": skill_bar_cfg["whispers_cdr"],
            "whispers_tireless": skill_bar_cfg["whispers_tireless"],
            "whispers_chaos_mastery": skill_bar_cfg["whispers_chaos_mastery"],
            "whispers_mobility": skill_bar_cfg["whispers_mobility"],
            "whispers_prolonged_dur": skill_bar_cfg["whispers_prolonged_dur"],
            "whispers_cast_mode": whisp_cast_mode,
            "unbound_cdr": skill_bar_cfg["unbound_cdr"],
            "unbound_dur": skill_bar_cfg["unbound_dur"],
            "gd_cdr": skill_bar_cfg["gd_cdr"],
            "conflux_cold_mastery": skill_bar_cfg["conflux_cold_mastery"],
            "conflux_prolonged_dur": skill_bar_cfg["conflux_prolonged_dur"],
            "conflux_uhtred": skill_bar_cfg["conflux_uhtred"],
            "grim_uhtred_exodus": skill_bar_cfg["grim_uhtred_exodus"],
            "wd_maim": skill_bar_cfg["wd_maim"],
            "wd_culling": skill_bar_cfg["wd_culling"],
            "wd_mag_area": skill_bar_cfg["wd_mag_area"],
            "gd_defensive_buff": skill_bar_cfg["gd_defensive_buff"],
            "grim_defensive_buff": skill_bar_cfg["grim_defensive_buff"],
            "herald_supports": list(skill_bar_cfg.get("herald_sups") or ()),
        },
        "points": len(all_nodes),
        "jewels": n_jewel,
        "attrs": {
            "str": tot_str,
            "dex": tot_dex,
            "int": tot_int,
            "split": attr_split,
            "n_attr": n_attr,
            "req_s": req_s,
            "req_d": req_d,
            "req_i": req_i,
        },
        "spirit": {
            "used": sp_ledger.total_reserved,
            "avail": sp_ledger.total_capacity,
            "grace_body_spirit": sp_ledger.grace_body_spirit,
            "passive_area_spirit": sp_ledger.passive_area_spirit,
            "stripped_item_spirit": sp_ledger.stripped_item_spirit,
            "cloak": uses_cloak_tier,
            "her_decl": her_decl_active,
            "clarity2": clarity2_active,
            "clarity_tier": eff_clarity_tier,
            "precision_tier": eff_precision_tier,
            "herald_mode": eff_herald_mode,
            "use_wind_dancer": use_wind_dancer,
            "use_ghost_dance": use_ghost_dance,
            "attrition": use_attrition,
            "elemental_conflux": use_ele_conflux_buff,
            "global_inc_res_eff_pct": round(float(agg["spirit_res_eff"]), 1),
        },
        "res": {"fire": f_res, "cold": c_res, "light": l_res, "chaos": ch_res},
        "defenses": {
            "life": life,
            "es": es,
            "overflow_es_150": overflow_es,
            "mom_pool_static": int(mech.lua_round(mom_pool_static)),
            "mom_pool_combat": int(mech.lua_round(mom_pool_combat)),
            "pool": pool,
            "pool_with_mom": pool_with_mom,
            "pool_meditate_150": pool_med,
            "pool_meditate_150_with_mom": pool_med_with_mom,
            "ev_static": ev_static,
            "ev_wd3": ev_wd3,
            "ev_combat": int(mech.lua_round(def_combat.evasion)),
            "ev_chance_static": round(ev_c_static * 100.0, 1),
            "ev_chance_wd3": round(ev_c_wd3 * 100.0, 1),
            "ev_chance_combat": round(def_combat.evade_chance * 100.0, 1),
            "deflect_chance": round(def_static.deflect_chance * 100.0, 1),
            "armour_to_ele_pct": round(def_static.armour_applies_to_ele_pct, 1),
            "faster_es_recharge_start_pct": round(def_static.faster_es_recharge_start_pct, 1),
            "protect_me_from_harm": use_protect,
            "chaos_inoculation": is_ci,
            "phys_mh_static": int(mech.lua_round(def_static.phys_max_hit)),
            "phys_mh_meditate_150": int(mech.lua_round(def_med.phys_max_hit)),
            "ele_mh": int(mech.lua_round(def_static.ele_max_hit)),
            "ele_mh_meditate_150": int(mech.lua_round(def_med.ele_max_hit)),
            "phys_mh_pinnacle_pen": int(mech.lua_round(def_pinnacle_pen.phys_max_hit)),
            "ele_mh_pinnacle_pen": int(mech.lua_round(def_pinnacle_pen.ele_max_hit)),
            "ehp_pinnacle_pen": int(mech.lua_round(def_pinnacle_pen.phys_ehp)),
            "chaos_mh": math.inf if is_ci else int(mech.lua_round(def_static.chaos_max_hit)),
            "chaos_mh_meditate_150": math.inf if is_ci else int(mech.lua_round(def_med.chaos_max_hit)),
            "ehp_static": int(mech.lua_round(def_static.phys_ehp)),
            "pob_default_total_ehp_est": round(pob_default_total_ehp_est, 2),
            "def_score": round(def_score, 4),
            "ehp_combat": int(mech.lua_round(def_combat.phys_ehp * low_life_dr_ehp_mult)),
            "ehp_meditate_150": int(mech.lua_round(def_med.phys_ehp)),
            "cloak_guard": cloak_guard,
        },
        "offense": {
            "sa_lv": sa_lv,
            "grim_lv": grim_lv,
            "grim_quality": grim_q_lv,
            "aps": round(clear_aps, 2),
            "falcon_as_pct": round(falcon_as_pct, 2),
            "hit_pct": round(hit_chance * 100.0, 1),
            "inev_crit": inev,
            "crit_base_pct": round(crit_0 * 100.0, 1),
            "crit_10cw_amb_pct": round(crit_10_amb * 100.0, 1),
            "cw_stacks": cw_stacks,
            "cm_boss_amb_pct": round(cm_boss_amb * 100.0, 0),
            "max_dark": max_dark,
            "eff_dark": round(eff_dark, 1),
            "dark_more_x": round(dark_more, 2),
            "shades_total": shades_total,
            "shade_dur_s": round(shade_dur, 2),
            "shroud_cd_s": round(shroud_cd, 3),
            "shroud_shade_life_mult": round(shroud_shade_life_mult, 2),
            "whisp_extra_chaos_pct": round(whisp_extra_ch * 100.0, 1),
            "whisp_emp_per_cast": whisp_emp_per_cast,
            "whisp_ss_casts": ss_whisp_casts,
            "whisp_ss_emp_attacks": ss_whisp_emp_attacks,
            "whisp_ss_emp_ee_triggers": ss_whisp_emp_ee_triggers,
            "ecl_dur_s": round(ecl_dur, 2),
            "ecl_uptime_pct": round(ecl_uptime_steady * 100.0, 1),
            "recharge_s": round(recharge_s, 1),
            "unb_uptime_pct": unb_uptime_pct,
            "unb_lv": unb_lv,
            "unb_dur_s": round(unb_dur, 3),
            "unb_more_ele": sc.UNBOUND_AVATAR_MORE_ELE if use_unbound else 1.0,
            "ee_enabled": use_ee,
            "ee_lv": ee_lv if use_ee else None,
            "ee_quality": 0,
            "ee_profile": ee_prof_key if use_ee else None,
            "ee_cd_s": round(ee_cd_s, 3) if use_ee else None,
            "ee_supports": list(ee_prof["supports"]) if use_ee else [],
            "ee_boss_dps": int(mech.lua_round(ee_boss_dps)),
            "ee_clear_dps": int(mech.lua_round(ee_clear_dps)),
            "freeze_buildup_inc": round(agg["freeze_buildup_inc"], 1),
            "freeze_dur_inc": round(agg["freeze_dur_inc"], 1),
            "chill_dur_inc": round(agg["chill_dur_inc"], 1),
            "shock_chance_inc": round(agg["shock_chance_inc"], 1),
            "chill_mag_inc": round(agg["chill_mag"], 1),
            "freezes_ss": ail.ss_freezes,
            "ecl_burst_dps": int(mech.lua_round(ecl_burst_dps)),
            "opener_ecl_burst_dps": int(mech.lua_round(opener_ecl_burst_dps)),
            "nonecl_boss_dps": int(mech.lua_round(nonecl_dps)),
            "sustained_boss_dps": int(mech.lua_round(sustained_boss_dps)),
            "player_boss_dps": int(mech.lua_round(player_boss_dps)),
            "shade_echo_boss_dps": int(mech.lua_round(shade_echo_boss_dps)),
            "volatile_shades_boss_dps": int(mech.lua_round(volatile_shades_boss_dps)),
            "player_share_pct": player_share_pct,
            "shade_echo_share_pct": shade_echo_share_pct,
            "ee_share_pct": ee_share_pct,
            "volatile_shades_share_pct": volatile_shades_share_pct,
            "clear_uncond_dps": int(mech.lua_round(clear_dps)),
            "ttk_arbiter_5m": ttk_5m,
            "ttk_uber_22m": ttk_22m,
            "ttk_uber_22m_empty_start": empty_ttk_22m,
            "move_speed_pct": eff_ms_pct,
            "inc_aoe_pct": inc_aoe_pct,
            "sa_aoe_inc_pct": sa_aoe_inc_pct,
        },
        "bossing": {
            "boss_score": round(boss_score, 4),
            "sustained_dps": int(mech.lua_round(sustained_boss_dps)),
            "player_dps": int(mech.lua_round(player_boss_dps)),
            "shade_echo_dps": int(mech.lua_round(shade_echo_boss_dps)),
            "ee_boss_dps": int(mech.lua_round(ee_boss_dps)),
            "volatile_shades_boss_dps": int(mech.lua_round(volatile_shades_boss_dps)),
            "boss_volatile_shades_procs": int(ss_vol_shades_procs),
            "player_share_pct": player_share_pct,
            "shade_echo_share_pct": shade_echo_share_pct,
            "ee_share_pct": ee_share_pct,
            "volatile_shades_share_pct": volatile_shades_share_pct,
            "ecl_burst_dps": int(mech.lua_round(ecl_burst_dps)),
            "player_ecl_dps": int(mech.lua_round(player_ecl_dps)),
            "shade_echo_ecl_dps": int(mech.lua_round(shade_echo_ecl_dps)),
            "nonecl_dps": int(mech.lua_round(nonecl_dps)),
            "player_nonecl_dps": int(mech.lua_round(player_nonecl_dps)),
            "shade_echo_nonecl_dps": int(mech.lua_round(shade_echo_nonecl_dps)),
            "ss_player_swings": ss_player_swings,
            "ss_final_strikes": ss_final_strikes,
            "ss_shade_dash_echoes": ss_shade_dash_echoes,
            "ss_shade_hits": ss_shade_hits,
            "avg_active_shades": avg_active_shades,
            "avg_shades_per_final_strike": avg_shades_per_final_strike,
            "ttk_arbiter_5m": ttk_5m,
            "ttk_uber_22m": ttk_22m,
            "eclipse_uptime_pct": round(ecl_uptime_steady * 100.0, 1),
            "unbound_uptime_pct": unb_uptime_pct,
        },
        "clearing": {
            "clear_score": round(clear_score, 4),
            "clear_skill_mode": eff_clear_mode,
            "clear_skill": (
                "Blade of Night"
                if eff_clear_mode == "blade_of_night"
                else ("Whirling Blades" if eff_clear_mode == "whirling_blades" else "Shadow Assault")
            ),
            "clear_supports": list(bon_sp["supports"]) if bon_sp is not None else list(sp["supports"]),
            "bon_lv": bon_lv if eff_clear_mode == "blade_of_night" else None,
            "bon_quality": bon_q_eff,
            "clear_dps": int(mech.lua_round(clear_dps)),
            "clear_standard_dps": int(mech.lua_round(clear_standard_dps)),
            "clear_spread_dps": int(mech.lua_round(clear_spread_dps)),
            "clear_scattered_dps": int(mech.lua_round(clear_scattered_dps)),
            "clear_primary_dps": int(mech.lua_round(clear_primary_dps)),
            "clear_shade_dps": int(mech.lua_round(clear_shade_dps)),
            "clear_grasp_dps": int(mech.lua_round(clear_grasp_dps)),
            "clear_herald_dps": int(mech.lua_round(clear_herald_dps)),
            "ee_clear_dps": int(mech.lua_round(ee_clear_dps)),
            "ee_clear_hit": int(mech.lua_round(ee_clear_hit)),
            "ee_clear_radius_m": round(r_ee_m, 2),
            "raw_uncapped_clear_dps": int(mech.lua_round(cl_std["raw_uncapped_clear_dps"])),
            "raw_uncapped_clear_primary_dps": int(mech.lua_round(cl_std["raw_uncapped_clear_primary_dps"])),
            "raw_uncapped_clear_shade_dps": int(mech.lua_round(cl_std["raw_uncapped_clear_shade_dps"])),
            "raw_uncapped_clear_grasp_dps": int(mech.lua_round(cl_std["raw_uncapped_clear_grasp_dps"])),
            "raw_uncapped_ee_clear_dps": int(mech.lua_round(cl_std["raw_uncapped_ee_clear_dps"])),
            "clear_ambush_dmg": int(mech.lua_round(cl_ambush_dmg_sample)),
            "clear_expected_ambush_dmg": int(mech.lua_round(cl_ambush_dmg_sample)),
            "clear_grasp_hit": int(mech.lua_round(cl_grasp_hit_val)),
            "clear_grasp_trigger_prob": clear_grasp_trigger_prob,
            "clear_earned_grasp_explosions_per_pack": cl_std["earned_grasp_explosions_per_pack"],
            "clear_grasp_overlap_hits_per_pack": cl_std["grasp_overlap_hits_per_pack"],
            "clear_remnant_collection_prob": clear_remnant_collection_prob,
            "clear_shade_echoes_fired": int(cl_std["shade_echoes_fired"]) + int(cl_spread["shade_echoes_fired"]),
            "clear_shade_echoes_skipped_dead": int(cl_std["shade_echoes_skipped_dead"])
            + int(cl_spread["shade_echoes_skipped_dead"]),
            "clear_swings_per_pack": cl_swings_per_pack,
            "clear_pack_time_s": clear_pack_time_s,
            "clear_pack_ttk_s": clear_pack_time_s,
            "clear_mixed_pack_ttk_s": clear_pack_time_s,
            "clear_standard_pack_ttk_s": clear_standard_pack_ttk_s,
            "clear_spread_pack_ttk_s": clear_spread_pack_ttk_s,
            "clear_scattered_pack_ttk_s": clear_scattered_pack_ttk_s,
            "ice_events_4packs": {"standard": cl_std["ice_events"], "spread": cl_spread["ice_events"]},
            "clear_pack_actual_time_s": cl_std["pack_actual_time_s"],
            "clear_packs_cleared_frac": mixed_packs_cleared_frac,
            "clear_surviving_hp_frac": mixed_surviving_hp_frac,
            "clear_mana_spend_s": clear_mana_spend_s,
            "clear_darkness_remnants_per_pack": cl_darkness_remnants_per_pack,
            "clear_oneshot_white_prob": round(cl_oneshot_white_prob, 3),
            "clear_oneshot_magic_prob": round(cl_oneshot_magic_prob, 3),
            "clear_pack_kill_white_prob": cl_pack_kill_white_prob,
            "clear_pack_kill_magic_prob": cl_pack_kill_magic_prob,
            "clear_oneshot_lv82_magic": clear_pack_oneshot_magic,
            "clear_lv82_magic_kill_ratio": clear_pack_kill_ratio_magic,
            "clear_rare_pack_dps": int(mech.lua_round(clear_dps)),
            "clear_mapping_pack_score": clear_mapping_pack_score,
            "pack_geometry_sensitivity": pack_geometry_sensitivity,
            "shroud_reset_sensitivity": shroud_reset_sensitivity,
            "shroud_reset_mode": shroud_reset_mode,
            "momentum_entry_sensitivity": momentum_entry_sensitivity,
            "bon_entry_dist_m": float(bon_entry_dist_m),
            "mapping_score_assumptions": {
                "clear_dps_layout_weights": "0.45 * standard (1.00x) + 0.25 * spread (1.45x) + 0.30 * scattered (1.00x); dense (0.75x) diagnostic only",
                "pack_composition": "1 Rare (12x) + 2 Magic (2.5x) + 7 White (1x) = 24.0x Lv82 monster life",
                "pack_total_hp_ref": int(mech.lua_round(_PACK_TOTAL_HP)),
                "white_hp_ref": int(mech.lua_round(cl_mon_life)),
                "magic_hp_ref": int(mech.lua_round(clear_magic_hp_ref)),
                "rare_hp_ref": int(mech.lua_round(clear_rare_hp_ref)),
                "hit_radius_assumptions": {
                    "grasp_of_darkness_m": "1.80 * sqrt(bon_aoe_mult) [P1 datamined: Blade_of_Night.txt:175-177]",
                    "herald_of_ice_m": "2.00 * sqrt(herald_aoe_mult) [P1 datamined: Herald_of_Ice.txt:125-127,142-146 = 1.6m base + 0.4m at 20Q + linked Magnified Area II (+45% inc AoE)]",
                    "herald_of_ash_m": "1.20 * sqrt(herald_aoe_mult) [P1 datamined: Herald_of_Ash.txt:57,220 + linked Magnified Area II]",
                    "shadow_assault_m": "1.55 * sqrt(sa_aoe_mult) [modeled assumption; Shadow_Assault.txt has no circular radius]",
                    "blade_of_night_ambush_m": "2.15 * sqrt(bon_aoe_mult) [modeled assumption for 'wide swathe'; Blade_of_Night.txt has no circular radius]",
                    "blade_of_night_normal_m": "1.55 * sqrt(bon_aoe_mult) [modeled assumption; Blade_of_Night.txt gives +0.5m strike range]",
                    "elemental_expression_m": "2.10 * sqrt(global_aoe_mult) [modeled assumption; Elemental_Expression.txt has no single circular radius]",
                },
                "spread_spacing_sensitivity_note": (
                    "GGPK act_int.lua specifies +5 melee_range (not base attack strike radius); spread TTK is "
                    "sensitive to assumed pack spacing (e.g. coord_scale 1.45 vs 1.55), so spread differences are "
                    "model-dependent tradeoffs rather than guaranteed in-game gaps."
                ),
                "damage_capped_to_remaining_hp": True,
                "post_kill_procs_or_sustain_credited": False,
                "failed_pack_penalty": "single-counted effective time = actual_t / max(0.05, cleared_hp_frac); zero double-squaring",
                "shade_echo_delay_s": _SHADE_ECHO_DELAY_S,
                "remnant_conservative_pickup_rate": _REMNANT_CONSERVATIVE_PICKUP_RATE,
                "remnant_max_collect_per_pack": _REMNANT_MAX_COLLECT_PER_PACK,
                "grasp_trigger_rule": "per_engulfed_enemy_on_death_or_freeze_explicit_1.8m_overlap",
                "oneshot_gate": "discrete_2dw_prob >= 0.50",
                "score_formula": "100 * mixed_packs_cleared_frac * (2.0 / (0.45 * standard_ttk_s + 0.25 * spread_ttk_s + 0.30 * scattered_ttk_s))",
            },
            "herald_mode": eff_herald_mode,
            "herald_supports": list(skill_bar_cfg.get("herald_sups") or ()),
            "herald_radius_m": round(
                r_hoi_m
                if eff_herald_mode == "ice"
                else (r_hoa_m if eff_herald_mode == "ash" else (r_hob_m if eff_herald_mode == "blood" else 0.0)),
                3,
            ),
            "herald_ice_hit": herald_ice_hit,
            "herald_thunder_hit": herald_thunder_hit,
            "herald_ash_ignite_base_fraction": hoa_overkill_frac_cl,
            "herald_self_chain_credited": False,
            "aoe_inc_pct": inc_aoe_pct,
            "sa_aoe_inc_pct": sa_aoe_inc_pct,
            "clear_aoe_mult": round(active_clear_aoe_mult, 3),
            "clear_radius_mult": round(math.sqrt(active_clear_aoe_mult), 3),
            "clear_grasp_radius_m": clear_grasp_radius_m,
            "move_speed_pct": eff_ms_pct,
        },
        "clear_skill_mode": eff_clear_mode,
        "bon_supports": list(bon_sp["supports"]) if bon_sp is not None else [],
        "bon_quality": bon_q_eff,
        "rotation_summary": {
            "weapon_swaps": 0,
            "gem_swaps": 0,
            "mapping_loop": (
                "Shroud (Stealth + Conceal Darkness"
                + (
                    "; finish >=2m of BoN dash travel from pack for Momentum"
                    if (bon_sp is not None and "Momentum" in bon_sp["supports"])
                    else ""
                )
                + ") -> Blade of Night (Ambush wide swathe + Grasp of Darkness explosions + Darkness Remnants)"
                if eff_clear_mode == "blade_of_night"
                else (
                    "Shroud (Stealth + Conceal Darkness) -> Whirling Blades (360-deg Ambush dagger fan"
                    + (" + paid Blade Vortex Impale extraction" if _bv_clear_active else "")
                    + (" + Herald of Chayula Decay explosions" if ho_chayula_active else "")
                    + ")"
                    if eff_clear_mode == "whirling_blades"
                    else "Shroud (Stealth + Conceal Darkness) -> Shadow Assault (Ambush Final Strike + Shade Dash echoes)"
                )
            ),
            "boss_opener": (
                "Charged Eclipse burst (100 Glory and >=15 Darkness, capped at max Darkness): "
                "Whispers of the Damned -> Eclipse"
                + (" (pop Unbound Avatar once Fury is charged)" if use_unbound else "")
                + " -> hold Shadow Assault (Ambush skips straight to Final Strike during Eclipse)"
            ),
            "boss_recurring": (
                "Normal / Eclipse recharge: Shadow Assault 4-strike combo (Crescendo II: 2 normal + 2 Final Strikes) + "
                "Shroud on CD while Glory < 75 (or Darkness within 2 of cap; hold Shroud at 75+ Glory to avoid spending Darkness right before Eclipse) "
                "-> Whispers + Eclipse at 100 Glory and >=15 Darkness"
                if has_crescendo2
                else "Normal / Eclipse recharge: Shadow Assault 3-strike combo (2 normal + 1 Final Strike) + "
                "Shroud on CD while Glory < 75 (or Darkness within 2 of cap; hold Shroud at 75+ Glory to avoid spending Darkness right before Eclipse) "
                "-> Whispers + Eclipse at 100 Glory and >=15 Darkness"
            ),
            "automatic_triggers": [
                *(
                    ("Grasp of Darkness (on Blade of Night hit/kill/Freeze)",)
                    if eff_clear_mode == "blade_of_night"
                    else ()
                ),
                *(("Elemental Expression (on Melee Crit)",) if use_ee else ()),
                *((f"Herald of {eff_herald_mode.title()} (on pack kill)",) if eff_herald_mode != "none" else ()),
            ],
            "persistent_reservations": [sk.name for sk in skill_bar_cfg["spirit_skills"]],
        },
        "sustain": {
            "mana": mana,
            "cost_div": round(cost_div, 2),
            "tot_mreg_pct": round(tot_mreg_pct, 0),
            "has_celestial_concoction": has_celestial,
            "flask_mana_rec_inc": round(agg["flask_mana_rec_inc"], 1),
            "lav_norm": round(lav_norm, 2),
            "lav_ecl": round(lav_ecl, 2),
            "sa_cost": round(sa_cost, 1),
            "bon_cost": round(bon_cost, 1),
            "shroud_cost": round(shroud_cost, 1),
            "ecl_cost": round(ecl_cost, 1),
            "whisp_cost": round(whisp_cost, 1),
            "ee_cost": round(ee_cost, 1),
            "leech_pct_frac": round(leech_frac, 4),
            "boss_leech_mps": round(leech_mps, 2),
            "normal_leech_mps": round(norm_leech_mps, 2),
            "eclipse_leech_mps": round(eclipse_leech_mps, 2),
            "clear_leech_mps": round(clear_leech_mps, 2),
            "oom_events": oom_events,
            "boss_oom_events": boss_oom_events,
            "clear_oom_events": clear_oom_events,
            "mana_cost_ecl": round(mana_cost_ecl, 1),
            "mana_cost_norm": round(mana_cost_norm, 1),
            "rec_ecl": round(mana_rec_ecl, 1),
            "rec_norm": round(mana_rec_norm, 1),
            "min_mana_pct": round((100.0 * float(sustain_rep.min_pool) / float(mana)) if mana > 0 else 0.0, 1),
            "clear_min_mana_pct": round(clear_sustain_rep.min_pct_exact, 1),
            "clear_sustain_ok": clear_sustain_ok,
            "sustain_ok": sustain_ok_exact,
            "lav75_stress_ok": lav75_ok,
            "paid_casts": dict(paid_casts),
            "failed_casts": dict(failed_casts),
            "mana_spend_by_skill": {k: round(v, 1) for k, v in mana_spend_by_skill.items()},
        },
        "conditional_uptimes": {
            "biting_frost_uptime": round(up_acc["biting_frost"] / ss_dur, 4),
            "chakra_as_uptime": round(ss_chakra_time / ss_dur, 4),
            "chakra_as_uptime_ecl": round(ss_chakra_ecl_time / max(1e-6, ss_time_ecl), 4) if ss_time_ecl > 0 else 0.0,
            "chakra_as_uptime_norm": round(ss_chakra_norm_time / max(1e-6, ss_time_norm), 4)
            if ss_time_norm > 0
            else 0.0,
            "crashing_wave_uptime": round(up_acc["crashing_wave"] / ss_dur, 4),
            "vile_wounds_uptime": round(up_acc["vile_wounds"] / ss_dur, 4),
            "echoing_frost_uptime": round(up_acc["echoing_frost"] / ss_dur, 4),
            "echoing_thunder_uptime": round(up_acc["echoing_thunder"] / ss_dur, 4),
            "echoing_flames_uptime": round(up_acc["echoing_flames"] / ss_dur, 4),
            "killer_instinct_uptime": round(full_life_uptime, 4),
            "killer_instinct_low_life_uptime": round(low_life_uptime, 4),
            "agile_succession_uptime": round(agile_rec_u, 4),
            "high_alert_uptime": round(full_life_uptime, 4) if agg["high_alert"] else 0.0,
            "blind_uptime": round(blind_u, 4),
            "blind_uptime_on_hit": round(up_acc["blind_on_hit"] / ss_dur, 4),
            "blind_uptime_shroud": round(up_acc["blind_shroud"] / ss_dur, 4),
            "falcon_as_pct": round(falcon_as_pct, 2),
            "mom_pct": round(mom_pct_eff, 1),
            "flask_mana_rec_inc": round(agg["flask_mana_rec_inc"], 1),
            "altered_brain_used_flask_uptime": 0.0,
            "distilled_power_uptime": float(attack_eff_pct > cost_eff_pct),
        },
        "notables": sorted(
            [v10.RAW_NODES[n].get("name", "") for n in all_nodes if v10.RAW_NODES.get(n, {}).get("isNotable")]
        ),
        "nodes": sorted(all_nodes, key=int),
    }
    if use_custom_jewels or disc_nodes:
        res_out["disconnected_nodes"] = sorted(disc_nodes, key=int)
        res_out["jewel_eval"] = {
            "tier": tier,
            "total_price_div": jewel_validation.total_price_div if jewel_validation else 0.0,
            "per_jewel_prices": list(jewel_validation.per_jewel_prices) if jewel_validation else [],
            "jewels": [serialize_jewel(jw) for jw in (jewel_loadout or ())],
            "active_keystones": sorted(active_keystones),
            "megalomaniac_granted": mega_granted_names,
            "megalomaniac_duplicates": mega_dup_names,
            "time_lost": time_lost_reports,
            "against_the_darkness": atd_reports,
        }
    return res_out


def _save_results_non_destructive(results: dict, out_path: str) -> None:
    """Atomically merge ``results`` into ``out_path`` without clobbering existing keys (e.g. ``v8_2_nested``)."""
    dest = Path(out_path)
    existing: dict = {}
    if dest.exists():
        raw = json.loads(dest.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError(f"Expected JSON object root in {dest}, got {type(raw).__name__}")
        existing = copy.deepcopy(raw)
    existing.update(results)
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dest.name}.", dir=str(dest.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(existing, fh, indent=2)
            fh.write("\n")
        os.chmod(tmp_name, 0o644)
        os.replace(tmp_name, dest)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


# Priority-1 Campaign Act 1–6 zone/quest progression constants (`Data/Skills/*.lua`, `core.mechanics`).
# All gear stats (weapons, armour, accessories, flasks) come 1-to-1 from `items_base.build_campaign_dagger_loadout`.
CAMPAIGN_STAGE_CONFIG: dict[int, dict] = {
    1: {
        "level": 16,
        "budget": 19,
        "asc_points": 0,
        "quest_spirit": 30,  # Act 1 King in the Mists (+30 Spirit)
        "sa_lv": 5,
        "n_supports": 2,
        "mon_ele_res": 0.10,
        "camp_mreg": 0.0,
        "camp_life_pct": 0.0,
        "camp_def_pct": 0.0,
    },
    2: {
        "level": 28,
        "budget": 35,
        "asc_points": 2,
        "quest_spirit": 30,
        "sa_lv": 8,
        "n_supports": 3,
        "mon_ele_res": 0.15,
        "camp_mreg": 0.0,
        "camp_life_pct": 0.0,
        "camp_def_pct": 0.0,
    },
    3: {
        "level": 44,
        "budget": 55,
        "asc_points": 4,  # 2nd Ascendancy via Act 3 Trial of Chaos
        "quest_spirit": 60,  # +30 Act 3 Ignagduk
        "sa_lv": 11,  # Max legal at Lv44 (Lv11 req Lv41; Lv12 req Lv46!)
        "n_supports": 3,
        "mon_ele_res": 0.20,
        "camp_mreg": 25.0,  # Act 3 Venom Draught (+25% Mana Regen Rate)
        "camp_life_pct": 0.0,
        "camp_def_pct": 0.0,
    },
    4: {
        "level": 54,
        "budget": 69,
        "asc_points": 4,
        "quest_spirit": 60,
        "sa_lv": 13,
        "n_supports": 4,
        "mon_ele_res": 0.25,
        "camp_mreg": 25.0,
        "camp_life_pct": 0.0,
        "camp_def_pct": 30.0,  # Act 4 Kaom's lesson (+30% global defences) when karui_lesson=="kaom"
    },
    5: {
        "level": 60,
        "budget": 79,
        "asc_points": 4,
        "quest_spirit": 100,  # +40 Act 4/Interlude quest Spirit
        "sa_lv": 14,
        "n_supports": 4,
        "mon_ele_res": 0.30,
        "camp_mreg": 25.0,
        "camp_life_pct": 5.0,
        "camp_def_pct": 30.0,
    },
    6: {
        "level": 65,
        "budget": 88,
        "asc_points": 6,
        "quest_spirit": 100,
        "sa_lv": 15,
        "n_supports": 4,
        "mon_ele_res": 0.35,
        "camp_mreg": 25.0,
        "camp_life_pct": 5.0,
        "camp_def_pct": 30.0,
    },
}

# Exact Priority-1 campaign skill base Mana costs & Extra Chaos by gem level (`Data/Skills/act_int.lua` & `poe2db_1.0`)
_CAMP_SHROUD_MANA_LV1: float = 12.0  # Kept Lv1 across campaign for 12 base Mana (`Shroud.txt:66`)
_CAMP_WHISPERS_MANA: dict[int, float] = {5: 30.0, 8: 39.0, 11: 49.0, 12: 52.0, 13: 56.0, 14: 60.0, 15: 64.0}
_CAMP_WHISPERS_EXTRA_CHAOS_PCT: dict[int, float] = {
    5: 34.0,
    8: 37.0,
    11: 40.0,
    12: 41.0,
    13: 42.0,
    14: 43.0,
    15: 44.0,
}  # `Whispers_of_the_Damned.txt:59-135`
_CAMP_ECLIPSE_MANA: dict[int, float] = {13: 65.0, 14: 71.0, 15: 77.0}
_CAMP_ECLIPSE_DRAIN_BASE: dict[int, float] = {13: 8.0, 14: 7.9, 15: 7.8}  # `Eclipse.txt:65,71,77`
# Priority-1 GGPK `Data/Skills/act_int.lua` & `act_dex.lua` campaign tables for Marks, Spirit gems, and Buffs:
_CAMP_FREEZING_MARK_MANA: dict[int, float] = {
    7: 33.0,
    8: 36.0,
    9: 39.0,
    10: 42.0,
    11: 46.0,
    12: 49.0,
    13: 52.0,
    14: 56.0,
    15: 59.0,
}
_CAMP_FREEZING_MARK_FRZ_MORE: dict[int, float] = {
    7: 0.28,
    8: 0.29,
    9: 0.29,
    10: 0.30,
    11: 0.30,
    12: 0.31,
    13: 0.31,
    14: 0.32,
    15: 0.32,
}
_CAMP_SNIPERS_MARK_MANA: dict[int, float] = {
    7: 33.0,
    8: 36.0,
    9: 39.0,
    10: 42.0,
    11: 46.0,
    12: 49.0,
    13: 52.0,
    14: 56.0,
    15: 59.0,
}
_CAMP_SNIPERS_MARK_CRIT_MULTI: dict[int, float] = {
    7: 38.0,
    8: 41.0,
    9: 44.0,
    10: 47.0,
    11: 50.0,
    12: 53.0,
    13: 56.0,
    14: 59.0,
    15: 62.0,
}
_CAMP_JAGGED_EDGE_SHARDS: dict[int, int] = {
    4: 5,
    5: 6,
    6: 7,
    7: 8,
    8: 9,
    9: 10,
    10: 11,
    11: 12,
    12: 13,
    13: 14,
    14: 15,
    15: 16,
}
_CAMP_JAGGED_EDGE_PHYS: dict[int, tuple[float, float]] = {
    4: (1.0, 2.0),
    5: (1.0, 2.0),
    6: (1.0, 2.0),
    7: (1.0, 2.0),
    8: (1.0, 3.0),
    9: (1.0, 3.0),
    10: (1.0, 3.0),
    11: (1.0, 3.0),
    12: (2.0, 3.0),
    13: (2.0, 3.0),
    14: (2.0, 3.0),
    15: (2.0, 3.0),
}
_CAMP_ELE_CONFLUX_MORE_PCT: dict[int, float] = {14: 53.0, 15: 54.0}
_CAMP_CLOAK_DARKNESS_GUARD: dict[int, float] = {14: 10.0, 15: 12.0}
_CAMP_GRIM_BARGAIN_DARK_POTENCY: dict[int, float] = {
    8: 10.0,
    9: 11.0,
    10: 12.0,
    11: 13.0,
    12: 14.0,
    13: 15.0,
    14: 16.0,
    15: 17.0,
}

# Full Tier-legal Shadow Assault support pool per Act for independent single-support swap probing
CAMPAIGN_LEGAL_SA_SUPPORTS_BY_ACT: dict[int, tuple[str, ...]] = {
    1: (
        "Cold Attunement",
        "Lightning Attunement",
        "Brutality I",
        "Volatile Shades",
        "Elemental Armament I",
        "Rapid Attacks I",
        "Crescendo I",
        "Efficiency I",
        "Magnified Area I",
        "Concentrated Area",
    ),
    2: (
        "Cold Attunement",
        "Lightning Attunement",
        "Brutality II",
        "Volatile Shades",
        "Elemental Armament II",
        "Rapid Attacks I",
        "Crescendo I",
        "Efficiency I",
        "Embitter",
        "Magnified Area I",
        "Concentrated Area",
    ),
    3: (
        "Cold Attunement",
        "Lightning Attunement",
        "Brutality II",
        "Volatile Shades",
        "Excision",
        "Elemental Armament II",
        "Close Combat I",
        "Elemental Focus",
        "Ice Bite II",
        "Crescendo I",
        "Rapid Attacks I",
        "Chaos Attunement",
        "Embitter",
        "Supercritical",
        "Magnified Area II",
        "Concentrated Area",
        "Efficiency I",
    ),
    4: (
        "Cold Attunement",
        "Lightning Attunement",
        "Brutality II",
        "Volatile Shades",
        "Excision",
        "Elemental Armament II",
        "Close Combat I",
        "Elemental Focus",
        "Ice Bite II",
        "Crescendo II",
        "Rapid Attacks II",
        "Overabundance II",
        "Execute II",
        "Heavy Swing",
        "Chaos Attunement",
        "Embitter",
        "Supercritical",
        "Magnified Area II",
        "Concentrated Area",
        "Efficiency II",
    ),
    5: (
        "Cold Attunement",
        "Lightning Attunement",
        "Brutality II",
        "Heft",
        "Volatile Shades",
        "Excision",
        "Execute III",
        "Ancestral Crescendo",
        "Elemental Armament II",
        "Close Combat II",
        "Elemental Focus",
        "Ice Bite II",
        "Crescendo II",
        "Rapid Attacks II",
        "Overabundance II",
        "Execute II",
        "Heavy Swing",
        "Chaos Attunement",
        "Embitter",
        "Supercritical",
        "Magnified Area II",
        "Concentrated Area",
        "Efficiency II",
    ),
    6: (
        "Cold Attunement",
        "Lightning Attunement",
        "Brutality II",
        "Heft",
        "Volatile Shades",
        "Excision",
        "Execute III",
        "Ancestral Crescendo",
        "Elemental Armament II",
        "Close Combat II",
        "Elemental Focus",
        "Ice Bite II",
        "Crescendo II",
        "Rapid Attacks II",
        "Overabundance II",
        "Execute II",
        "Heavy Swing",
        "Chaos Attunement",
        "Embitter",
        "Supercritical",
        "Magnified Area II",
        "Concentrated Area",
        "Efficiency II",
    ),
}

# Stage-legal Shadow Assault support candidates per Act 1–6 (verified against PoE2 1.0 gem tier & ilvl drops!)
# Coverage-preserving campaign support defaults (`docs/BUILD_PRINCIPLES.md` §1.1: never default to Concentrated Area 50% less AoE!)
CAMPAIGN_SA_SUPPORT_OPTIONS: dict[int, tuple[tuple[str, ...], ...]] = {
    1: (
        ("Cold Attunement", "Efficiency I"),
        ("Cold Attunement", "Rapid Attacks I"),
        ("Cold Attunement", "Crescendo I"),
        ("Cold Attunement", "Elemental Armament I"),
        ("Cold Attunement", "Magnified Area I"),
        ("Cold Attunement", "Concentrated Area"),
        ("Elemental Armament I", "Efficiency I"),
        ("Elemental Armament I", "Rapid Attacks I"),
        ("Elemental Armament I", "Crescendo I"),
        ("Elemental Armament I", "Concentrated Area"),
        ("Concentrated Area", "Rapid Attacks I"),
        ("Concentrated Area", "Efficiency I"),
        ("Crescendo I", "Rapid Attacks I"),
        ("Crescendo I", "Efficiency I"),
    ),
    2: (
        ("Cold Attunement", "Efficiency I", "Elemental Armament II"),
        ("Cold Attunement", "Efficiency I", "Rapid Attacks I"),
        ("Cold Attunement", "Efficiency I", "Crescendo I"),
        ("Rapid Attacks I", "Efficiency I", "Elemental Armament II"),
        ("Cold Attunement", "Rapid Attacks I", "Elemental Armament II"),
        ("Cold Attunement", "Crescendo I", "Elemental Armament II"),
        ("Crescendo I", "Rapid Attacks I", "Elemental Armament II"),
        ("Crescendo I", "Efficiency I", "Elemental Armament II"),
        ("Cold Attunement", "Crescendo I", "Rapid Attacks I"),
        ("Cold Attunement", "Crescendo I", "Magnified Area I"),
        ("Cold Attunement", "Embitter", "Elemental Armament II"),
        ("Cold Attunement", "Concentrated Area", "Elemental Armament II"),
        ("Cold Attunement", "Concentrated Area", "Rapid Attacks I"),
        ("Cold Attunement", "Concentrated Area", "Efficiency I"),
        ("Concentrated Area", "Rapid Attacks I", "Elemental Armament II"),
        ("Concentrated Area", "Efficiency I", "Elemental Armament II"),
    ),
    3: (
        ("Ice Bite II", "Efficiency I", "Elemental Armament II"),
        ("Close Combat I", "Efficiency I", "Elemental Armament II"),
        ("Crescendo I", "Efficiency I", "Elemental Armament II"),
        ("Crescendo I", "Close Combat I", "Elemental Armament II"),
        ("Crescendo I", "Close Combat I", "Efficiency I"),
        ("Crescendo I", "Ice Bite II", "Elemental Armament II"),
        ("Crescendo I", "Elemental Focus", "Elemental Armament II"),
        ("Crescendo I", "Rapid Attacks I", "Elemental Armament II"),
        ("Crescendo I", "Close Combat I", "Rapid Attacks I"),
        ("Crescendo I", "Magnified Area II", "Elemental Armament II"),
        ("Close Combat I", "Ice Bite II", "Elemental Armament II"),
        ("Close Combat I", "Elemental Focus", "Elemental Armament II"),
        ("Close Combat I", "Rapid Attacks I", "Elemental Armament II"),
        ("Close Combat I", "Supercritical", "Elemental Armament II"),
        ("Close Combat I", "Magnified Area II", "Elemental Armament II"),
        ("Elemental Focus", "Rapid Attacks I", "Elemental Armament II"),
        ("Elemental Focus", "Concentrated Area", "Elemental Armament II"),
        ("Elemental Focus", "Concentrated Area", "Rapid Attacks I"),
        ("Elemental Focus", "Concentrated Area", "Close Combat I"),
        ("Concentrated Area", "Rapid Attacks I", "Elemental Armament II"),
        ("Concentrated Area", "Efficiency I", "Elemental Armament II"),
        ("Concentrated Area", "Close Combat I", "Elemental Armament II"),
        ("Chaos Attunement", "Efficiency I", "Close Combat I"),
        ("Close Combat I", "Rapid Attacks I", "Efficiency I"),
    ),
    4: (
        ("Ice Bite II", "Efficiency II", "Close Combat I", "Elemental Armament II"),
        ("Overabundance II", "Efficiency II", "Close Combat I", "Elemental Armament II"),
        ("Crescendo II", "Efficiency II", "Close Combat I", "Elemental Armament II"),
        ("Crescendo II", "Efficiency II", "Close Combat I", "Overabundance II"),
        ("Crescendo II", "Efficiency II", "Close Combat I", "Elemental Focus"),
        ("Crescendo II", "Efficiency II", "Close Combat I", "Rapid Attacks II"),
        ("Crescendo II", "Efficiency II", "Close Combat I", "Ice Bite II"),
        ("Crescendo II", "Overabundance II", "Close Combat I", "Elemental Armament II"),
        ("Crescendo II", "Rapid Attacks II", "Close Combat I", "Elemental Armament II"),
        ("Crescendo II", "Elemental Focus", "Close Combat I", "Elemental Armament II"),
        ("Crescendo II", "Ice Bite II", "Close Combat I", "Elemental Armament II"),
        ("Crescendo II", "Execute II", "Close Combat I", "Elemental Armament II"),
        ("Crescendo II", "Magnified Area II", "Close Combat I", "Elemental Armament II"),
        ("Crescendo II", "Supercritical", "Close Combat I", "Elemental Armament II"),
        ("Overabundance II", "Ice Bite II", "Close Combat I", "Elemental Armament II"),
        ("Concentrated Area", "Elemental Focus", "Rapid Attacks II", "Elemental Armament II"),
        ("Concentrated Area", "Elemental Focus", "Close Combat I", "Elemental Armament II"),
        ("Concentrated Area", "Elemental Focus", "Efficiency II", "Elemental Armament II"),
        ("Concentrated Area", "Overabundance II", "Elemental Focus", "Elemental Armament II"),
        ("Concentrated Area", "Crescendo II", "Elemental Focus", "Elemental Armament II"),
        ("Concentrated Area", "Efficiency II", "Rapid Attacks II", "Elemental Armament II"),
        ("Heavy Swing", "Efficiency II", "Close Combat I", "Overabundance II"),
        ("Chaos Attunement", "Efficiency II", "Close Combat I", "Overabundance II"),
    ),
    5: (
        ("Efficiency II", "Close Combat II", "Ice Bite II", "Elemental Armament II"),
        ("Efficiency II", "Close Combat II", "Overabundance II", "Elemental Armament II"),
        ("Efficiency II", "Close Combat II", "Crescendo II", "Elemental Armament II"),
        ("Efficiency II", "Close Combat II", "Crescendo II", "Overabundance II"),
        ("Efficiency II", "Close Combat II", "Crescendo II", "Elemental Focus"),
        ("Efficiency II", "Close Combat II", "Crescendo II", "Rapid Attacks II"),
        ("Efficiency II", "Close Combat II", "Crescendo II", "Ice Bite II"),
        ("Close Combat II", "Crescendo II", "Overabundance II", "Elemental Armament II"),
        ("Close Combat II", "Crescendo II", "Rapid Attacks II", "Elemental Armament II"),
        ("Close Combat II", "Crescendo II", "Elemental Focus", "Elemental Armament II"),
        ("Close Combat II", "Crescendo II", "Ice Bite II", "Elemental Armament II"),
        ("Close Combat II", "Crescendo II", "Execute II", "Elemental Armament II"),
        ("Close Combat II", "Crescendo II", "Magnified Area II", "Elemental Armament II"),
        ("Close Combat II", "Crescendo II", "Supercritical", "Elemental Armament II"),
        ("Close Combat II", "Overabundance II", "Ice Bite II", "Elemental Armament II"),
        ("Concentrated Area", "Elemental Focus", "Rapid Attacks II", "Elemental Armament II"),
        ("Concentrated Area", "Elemental Focus", "Close Combat II", "Elemental Armament II"),
        ("Concentrated Area", "Elemental Focus", "Crescendo II", "Elemental Armament II"),
        ("Concentrated Area", "Elemental Focus", "Overabundance II", "Elemental Armament II"),
        ("Concentrated Area", "Elemental Focus", "Efficiency II", "Elemental Armament II"),
        ("Concentrated Area", "Crescendo II", "Rapid Attacks II", "Elemental Armament II"),
        ("Efficiency II", "Close Combat II", "Heavy Swing", "Overabundance II"),
        ("Efficiency II", "Close Combat II", "Chaos Attunement", "Overabundance II"),
    ),
    6: (
        ("Efficiency II", "Close Combat II", "Ice Bite II", "Elemental Armament II"),
        ("Efficiency II", "Close Combat II", "Overabundance II", "Elemental Armament II"),
        ("Efficiency II", "Close Combat II", "Crescendo II", "Elemental Armament II"),
        ("Efficiency II", "Close Combat II", "Crescendo II", "Overabundance II"),
        ("Efficiency II", "Close Combat II", "Crescendo II", "Elemental Focus"),
        ("Efficiency II", "Close Combat II", "Crescendo II", "Rapid Attacks II"),
        ("Efficiency II", "Close Combat II", "Crescendo II", "Ice Bite II"),
        ("Close Combat II", "Crescendo II", "Overabundance II", "Elemental Armament II"),
        ("Close Combat II", "Crescendo II", "Rapid Attacks II", "Elemental Armament II"),
        ("Close Combat II", "Crescendo II", "Elemental Focus", "Elemental Armament II"),
        ("Close Combat II", "Crescendo II", "Ice Bite II", "Elemental Armament II"),
        ("Close Combat II", "Crescendo II", "Execute II", "Elemental Armament II"),
        ("Close Combat II", "Crescendo II", "Magnified Area II", "Elemental Armament II"),
        ("Close Combat II", "Crescendo II", "Supercritical", "Elemental Armament II"),
        ("Close Combat II", "Overabundance II", "Ice Bite II", "Elemental Armament II"),
        ("Concentrated Area", "Elemental Focus", "Rapid Attacks II", "Elemental Armament II"),
        ("Concentrated Area", "Elemental Focus", "Close Combat II", "Elemental Armament II"),
        ("Concentrated Area", "Elemental Focus", "Crescendo II", "Elemental Armament II"),
        ("Concentrated Area", "Elemental Focus", "Overabundance II", "Elemental Armament II"),
        ("Concentrated Area", "Elemental Focus", "Efficiency II", "Elemental Armament II"),
        ("Concentrated Area", "Crescendo II", "Rapid Attacks II", "Elemental Armament II"),
        ("Efficiency II", "Close Combat II", "Heavy Swing", "Overabundance II"),
        ("Efficiency II", "Close Combat II", "Chaos Attunement", "Overabundance II"),
    ),
}


# Full Tier-legal Blade of Night support pool per Act (all verified in `Blade_of_Night.txt` Supported By!)
CAMPAIGN_LEGAL_BON_SUPPORTS_BY_ACT: dict[int, tuple[str, ...]] = {
    1: (
        "Magnified Area I",
        "Efficiency I",
        "Rapid Attacks I",
        "Cold Attunement",
        "Lightning Attunement",
        "Brutality I",
        "Elemental Armament I",
    ),
    2: (
        "Magnified Area I",
        "Efficiency I",
        "Rapid Attacks I",
        "Cold Attunement",
        "Lightning Attunement",
        "Brutality II",
        "Elemental Armament II",
        "Momentum",
        "Freeze",
        "Embitter",
    ),
    3: (
        "Magnified Area II",
        "Efficiency I",
        "Rapid Attacks I",
        "Cold Attunement",
        "Lightning Attunement",
        "Brutality II",
        "Excision",
        "Elemental Armament II",
        "Momentum",
        "Freeze",
        "Embitter",
        "Close Combat I",
        "Ice Bite II",
        "Chaos Attunement",
        "Elemental Focus",
    ),
    4: (
        "Magnified Area II",
        "Efficiency II",
        "Rapid Attacks II",
        "Cold Attunement",
        "Lightning Attunement",
        "Brutality II",
        "Excision",
        "Elemental Armament II",
        "Momentum",
        "Freeze",
        "Embitter",
        "Close Combat I",
        "Ice Bite II",
        "Chaos Attunement",
        "Elemental Focus",
        "Execute II",
        "Heavy Swing",
    ),
    5: (
        "Magnified Area II",
        "Efficiency II",
        "Rapid Attacks II",
        "Cold Attunement",
        "Lightning Attunement",
        "Brutality II",
        "Heft",
        "Excision",
        "Execute III",
        "Elemental Armament II",
        "Momentum",
        "Freeze",
        "Embitter",
        "Close Combat II",
        "Ice Bite II",
        "Chaos Attunement",
        "Elemental Focus",
        "Execute II",
        "Heavy Swing",
    ),
    6: (
        "Magnified Area II",
        "Efficiency II",
        "Rapid Attacks II",
        "Cold Attunement",
        "Lightning Attunement",
        "Brutality II",
        "Heft",
        "Excision",
        "Execute III",
        "Elemental Armament II",
        "Momentum",
        "Freeze",
        "Embitter",
        "Close Combat II",
        "Ice Bite II",
        "Chaos Attunement",
        "Elemental Focus",
        "Execute II",
        "Heavy Swing",
    ),
}

# Stage-legal Blade of Night clear support candidates per Act 1-6 (verified against PoE2 1.0 gem tier & Blade_of_Night.txt)
CAMPAIGN_BON_SUPPORT_OPTIONS: dict[int, tuple[tuple[str, ...], ...]] = {
    1: (
        ("Magnified Area I", "Efficiency I"),
        ("Magnified Area I", "Rapid Attacks I"),
        ("Magnified Area I", "Cold Attunement"),
        ("Magnified Area I", "Elemental Armament I"),
        ("Efficiency I", "Rapid Attacks I"),
        ("Cold Attunement", "Efficiency I"),
        ("Cold Attunement", "Rapid Attacks I"),
        ("Elemental Armament I", "Rapid Attacks I"),
        ("Lightning Attunement", "Rapid Attacks I"),
        ("Magnified Area I", "Lightning Attunement"),
    ),
    2: (
        ("Magnified Area I", "Momentum", "Efficiency I"),
        ("Magnified Area I", "Momentum", "Rapid Attacks I"),
        ("Magnified Area I", "Momentum", "Elemental Armament II"),
        ("Magnified Area I", "Momentum", "Cold Attunement"),
        ("Magnified Area I", "Momentum", "Embitter"),
        ("Magnified Area I", "Elemental Armament II", "Cold Attunement"),
        ("Magnified Area I", "Elemental Armament II", "Rapid Attacks I"),
        ("Magnified Area I", "Cold Attunement", "Rapid Attacks I"),
        ("Magnified Area I", "Rapid Attacks I", "Efficiency I"),
        ("Magnified Area I", "Cold Attunement", "Efficiency I"),
        ("Magnified Area I", "Elemental Armament II", "Efficiency I"),
        ("Momentum", "Rapid Attacks I", "Efficiency I"),
        ("Momentum", "Cold Attunement", "Rapid Attacks I"),
        ("Magnified Area I", "Rapid Attacks I"),
        ("Magnified Area I", "Efficiency I"),
        ("Cold Attunement", "Freeze", "Rapid Attacks I"),
        ("Cold Attunement", "Freeze", "Efficiency I"),
        ("Magnified Area I", "Cold Attunement", "Freeze"),
        ("Lightning Attunement", "Rapid Attacks I", "Efficiency I"),
    ),
    3: (
        ("Magnified Area II", "Momentum", "Efficiency I"),
        ("Magnified Area II", "Momentum", "Rapid Attacks I"),
        ("Magnified Area II", "Momentum", "Close Combat I"),
        ("Magnified Area II", "Momentum", "Elemental Armament II"),
        ("Magnified Area II", "Momentum", "Chaos Attunement"),
        ("Magnified Area II", "Momentum", "Embitter"),
        ("Magnified Area II", "Momentum", "Ice Bite II"),
        ("Magnified Area II", "Elemental Focus", "Elemental Armament II"),
        ("Magnified Area II", "Elemental Focus", "Close Combat I"),
        ("Magnified Area II", "Elemental Focus", "Rapid Attacks I"),
        ("Magnified Area II", "Elemental Focus", "Efficiency I"),
        ("Magnified Area II", "Elemental Armament II", "Close Combat I"),
        ("Magnified Area II", "Elemental Armament II", "Rapid Attacks I"),
        ("Magnified Area II", "Close Combat I", "Efficiency I"),
        ("Magnified Area II", "Close Combat I", "Rapid Attacks I"),
        ("Magnified Area II", "Elemental Armament II", "Efficiency I"),
        ("Magnified Area II", "Rapid Attacks I", "Efficiency I"),
        ("Momentum", "Close Combat I", "Rapid Attacks I"),
        ("Magnified Area II", "Rapid Attacks I"),
        ("Cold Attunement", "Freeze", "Rapid Attacks I"),
        ("Cold Attunement", "Freeze", "Elemental Armament II"),
        ("Magnified Area II", "Cold Attunement", "Freeze"),
        ("Lightning Attunement", "Rapid Attacks I", "Elemental Armament II"),
    ),
    4: (
        ("Magnified Area II", "Momentum", "Rapid Attacks II", "Efficiency II"),
        ("Magnified Area II", "Momentum", "Close Combat I", "Efficiency II"),
        ("Magnified Area II", "Momentum", "Close Combat I", "Rapid Attacks II"),
        ("Magnified Area II", "Momentum", "Elemental Armament II", "Efficiency II"),
        ("Magnified Area II", "Momentum", "Elemental Armament II", "Rapid Attacks II"),
        ("Magnified Area II", "Momentum", "Chaos Attunement", "Rapid Attacks II"),
        ("Magnified Area II", "Momentum", "Embitter", "Rapid Attacks II"),
        ("Magnified Area II", "Momentum", "Embitter", "Efficiency II"),
        ("Magnified Area II", "Momentum", "Ice Bite II", "Rapid Attacks II"),
        ("Magnified Area II", "Momentum", "Execute II", "Rapid Attacks II"),
        ("Magnified Area II", "Elemental Focus", "Elemental Armament II", "Close Combat I"),
        ("Magnified Area II", "Elemental Focus", "Elemental Armament II", "Rapid Attacks II"),
        ("Magnified Area II", "Elemental Focus", "Elemental Armament II", "Efficiency II"),
        ("Magnified Area II", "Elemental Focus", "Close Combat I", "Rapid Attacks II"),
        ("Magnified Area II", "Elemental Focus", "Rapid Attacks II", "Efficiency II"),
        ("Magnified Area II", "Close Combat I", "Rapid Attacks II", "Efficiency II"),
        ("Magnified Area II", "Elemental Armament II", "Close Combat I", "Efficiency II"),
        ("Magnified Area II", "Momentum", "Rapid Attacks II"),
        ("Cold Attunement", "Freeze", "Rapid Attacks II", "Efficiency II"),
        ("Cold Attunement", "Freeze", "Embitter", "Rapid Attacks II"),
        ("Magnified Area II", "Cold Attunement", "Freeze", "Efficiency II"),
        ("Cold Attunement", "Execute II", "Rapid Attacks II", "Elemental Armament II"),
        ("Execute II", "Close Combat I", "Rapid Attacks II", "Efficiency II"),
        ("Execute II", "Close Combat I", "Rapid Attacks II", "Elemental Armament II"),
        ("Lightning Attunement", "Rapid Attacks II", "Elemental Armament II", "Efficiency II"),
    ),
    5: (
        ("Magnified Area II", "Momentum", "Close Combat II", "Rapid Attacks II"),
        ("Magnified Area II", "Momentum", "Close Combat II", "Efficiency II"),
        ("Magnified Area II", "Momentum", "Rapid Attacks II", "Efficiency II"),
        ("Magnified Area II", "Momentum", "Elemental Armament II", "Efficiency II"),
        ("Magnified Area II", "Momentum", "Elemental Armament II", "Close Combat II"),
        ("Magnified Area II", "Momentum", "Chaos Attunement", "Rapid Attacks II"),
        ("Magnified Area II", "Momentum", "Embitter", "Rapid Attacks II"),
        ("Magnified Area II", "Momentum", "Embitter", "Close Combat II"),
        ("Magnified Area II", "Momentum", "Ice Bite II", "Close Combat II"),
        ("Magnified Area II", "Momentum", "Execute II", "Close Combat II"),
        ("Magnified Area II", "Elemental Focus", "Elemental Armament II", "Close Combat II"),
        ("Magnified Area II", "Elemental Focus", "Elemental Armament II", "Rapid Attacks II"),
        ("Magnified Area II", "Elemental Focus", "Elemental Armament II", "Efficiency II"),
        ("Magnified Area II", "Elemental Focus", "Close Combat II", "Rapid Attacks II"),
        ("Magnified Area II", "Elemental Focus", "Close Combat II", "Efficiency II"),
        ("Magnified Area II", "Elemental Focus", "Rapid Attacks II", "Efficiency II"),
        ("Magnified Area II", "Close Combat II", "Rapid Attacks II", "Efficiency II"),
        ("Magnified Area II", "Elemental Armament II", "Close Combat II", "Efficiency II"),
        ("Magnified Area II", "Momentum", "Rapid Attacks II"),
        ("Cold Attunement", "Freeze", "Rapid Attacks II", "Efficiency II"),
        ("Cold Attunement", "Freeze", "Embitter", "Rapid Attacks II"),
        ("Magnified Area II", "Cold Attunement", "Freeze", "Efficiency II"),
        ("Cold Attunement", "Execute II", "Rapid Attacks II", "Elemental Armament II"),
        ("Execute II", "Close Combat II", "Rapid Attacks II", "Efficiency II"),
        ("Execute II", "Close Combat II", "Rapid Attacks II", "Elemental Armament II"),
        ("Lightning Attunement", "Rapid Attacks II", "Elemental Armament II", "Efficiency II"),
    ),
    6: (
        ("Magnified Area II", "Momentum", "Close Combat II", "Rapid Attacks II"),
        ("Magnified Area II", "Momentum", "Close Combat II", "Efficiency II"),
        ("Magnified Area II", "Momentum", "Rapid Attacks II", "Efficiency II"),
        ("Magnified Area II", "Momentum", "Elemental Armament II", "Efficiency II"),
        ("Magnified Area II", "Momentum", "Elemental Armament II", "Close Combat II"),
        ("Magnified Area II", "Momentum", "Chaos Attunement", "Rapid Attacks II"),
        ("Magnified Area II", "Momentum", "Embitter", "Rapid Attacks II"),
        ("Magnified Area II", "Momentum", "Embitter", "Close Combat II"),
        ("Magnified Area II", "Momentum", "Ice Bite II", "Close Combat II"),
        ("Magnified Area II", "Momentum", "Execute II", "Close Combat II"),
        ("Magnified Area II", "Elemental Focus", "Elemental Armament II", "Close Combat II"),
        ("Magnified Area II", "Elemental Focus", "Elemental Armament II", "Rapid Attacks II"),
        ("Magnified Area II", "Elemental Focus", "Elemental Armament II", "Efficiency II"),
        ("Magnified Area II", "Elemental Focus", "Close Combat II", "Rapid Attacks II"),
        ("Magnified Area II", "Elemental Focus", "Close Combat II", "Efficiency II"),
        ("Magnified Area II", "Elemental Focus", "Rapid Attacks II", "Efficiency II"),
        ("Magnified Area II", "Close Combat II", "Rapid Attacks II", "Efficiency II"),
        ("Magnified Area II", "Elemental Armament II", "Close Combat II", "Efficiency II"),
        ("Magnified Area II", "Momentum", "Rapid Attacks II"),
        ("Cold Attunement", "Freeze", "Rapid Attacks II", "Efficiency II"),
        ("Cold Attunement", "Freeze", "Embitter", "Rapid Attacks II"),
        ("Magnified Area II", "Cold Attunement", "Freeze", "Efficiency II"),
        ("Cold Attunement", "Execute II", "Rapid Attacks II", "Elemental Armament II"),
        ("Execute II", "Close Combat II", "Rapid Attacks II", "Efficiency II"),
        ("Execute II", "Close Combat II", "Rapid Attacks II", "Elemental Armament II"),
        ("Lightning Attunement", "Rapid Attacks II", "Elemental Armament II", "Efficiency II"),
    ),
}


def resolve_campaign_skill_bar_config(
    stage_num: int,
    *,
    sa_supports: Sequence[str] | None = None,
    bon_supports: Sequence[str] | None = None,
    clear_skill_mode: Literal["blade_of_night", "shadow_assault", "whirling_blades"] = "blade_of_night",
    herald_mode: Literal["ice", "thunder", "ash", "blood", "chayula", "none"] = "ice",
    use_wind_dancer: bool | None = None,
    use_ghost_dance: bool = False,
    clarity_tier: int = 0,
    use_whispers: bool | None = None,
    use_eclipse: bool | None = None,
    use_shroud_second_wind2: bool | None = None,
    use_ethereal_knives: bool = False,
    use_blade_vortex: bool = False,
    use_shadow_extraction: bool = False,
    use_grim_bargain: bool = False,
    use_elemental_conflux: bool = False,
    use_cloak_of_darkness: bool = False,
    use_jagged_edge: bool = False,
    boss_debuff_skill: Literal["none", "snipers_mark", "freezing_mark", "elemental_weakness", "despair"] = "none",
    asc_nodes: Sequence[str] = (),
    spirit_avail: int = 30,
) -> dict | None:
    """Resolve canonical Act-legal skill bar, Spirit budget, and exact skill costs/cooldowns (shared 1-to-1 with builder)."""
    if stage_num not in CAMPAIGN_STAGE_CONFIG:
        return None
    eff_clear_mode = (clear_skill_mode or "blade_of_night").strip().lower()
    if eff_clear_mode not in ("blade_of_night", "shadow_assault", "whirling_blades"):
        return None
    cfg = CAMPAIGN_STAGE_CONFIG[stage_num]
    lv = int(cfg["level"])
    sa_lv = int(cfg["sa_lv"])
    bon_lv = sa_lv
    n_sa_sups = int(cfg["n_supports"])
    meta = gm.load_all_gem_meta()
    asc_set = {str(n) for n in (asc_nodes or ())}

    # Exact Priority-1 unlock checks:
    # - Ethereal Knives: Tier 1, req_lv=1 (Act 1+)
    # - Blade of Night: Tier 3, req_lv=6 (Act 1 Lv6+; Lv1-5 fallback: Dagger Stab)
    # - Shadow Assault / Whispers of the Damned: Tier 5, req_lv=14 (Act 1+)
    # - Whirling Blades / Shadow Extraction / Marks / Elemental Weakness: Tier 7, req_lv=22 (Act 2+)
    # - Grim Bargain: Tier 8 Spirit, req_lv=26, 60 Spirit (Act 2+)
    # - Despair: Tier 9, req_lv=31 (Act 3+)
    # - Blade Vortex: Tier 11, req_lv=41 (Act 3+)
    # - Eclipse: Tier 13, req_lv=52 (Act 4+)
    # - Elemental Conflux / Cloak of Darkness: Tier 14 Spirit, req_lv=58, 60 Spirit (Act 5+)
    # - Herald of Ice/Thunder/Ash/Blood, Jagged Edge, Wind Dancer, Ghost Dance: Tier 4 Spirit, req_lv=10, 30 Spirit (Act 1+)
    if eff_clear_mode == "blade_of_night" and lv < 6:
        return None
    if eff_clear_mode == "whirling_blades" and lv < 22:
        return None
    eff_ek = bool(use_ethereal_knives)
    eff_bv = bool(use_blade_vortex)
    if eff_bv and lv < 41:
        return None
    eff_se = bool(use_shadow_extraction)
    if eff_se and lv < 22:
        return None
    eff_gb = bool(use_grim_bargain)
    if eff_gb and lv < 26:
        return None
    eff_ec = bool(use_elemental_conflux)
    if eff_ec and lv < 58:
        return None
    eff_cod = bool(use_cloak_of_darkness)
    if eff_cod and lv < 58:
        return None
    eff_je = bool(use_jagged_edge)
    if eff_je and lv < 10:
        return None
    eff_debuff = (boss_debuff_skill or "none").strip().lower()
    if eff_debuff not in ("none", "snipers_mark", "freezing_mark", "elemental_weakness", "despair"):
        return None
    if eff_debuff in ("snipers_mark", "freezing_mark", "elemental_weakness") and lv < 22:
        return None
    if eff_debuff == "despair" and lv < 31:
        return None

    eff_whispers = (stage_num >= 2) if use_whispers is None else bool(use_whispers)
    eff_eclipse = (stage_num >= 5) if use_eclipse is None else bool(use_eclipse)
    if eff_eclipse and lv < 52:
        return None  # Guard: Eclipse requires Lv52 (Tier 13) -> illegal in Acts 1-3!

    eff_herald = herald_mode if herald_mode in ("ice", "thunder", "ash", "blood", "chayula", "none") else "ice"
    if eff_herald == "chayula" and "34817" not in asc_set:
        return None  # `Herald_of_Chayula.txt:311`: requires Herald of the Dreamer (node 34817).
    eff_wd = (stage_num in (3, 4)) if use_wind_dancer is None else bool(use_wind_dancer)
    eff_gd = bool(use_ghost_dance)
    eff_cl = int(clarity_tier)
    if eff_cl not in (0, 1, 2):
        return None
    if eff_cl == 2 and stage_num < 4:
        return None  # Clarity II is Tier 4 support (Act 4+)

    # Spirit budget accounting (30 Spirit per standard Herald/WD/GD/JE; 60 Spirit per GB/EC/CoD; 0 Spirit for HoC; 10/20 Clarity)
    n_sp30 = (
        (1 if eff_herald not in ("none", "chayula") else 0)
        + (1 if eff_wd else 0)
        + (1 if eff_gd else 0)
        + (1 if eff_je else 0)
    )
    n_sp60 = (1 if eff_gb else 0) + (1 if eff_ec else 0) + (1 if eff_cod else 0)
    has_persistent_host = (
        (eff_herald != "none") or ("34817" in asc_set) or eff_wd or eff_gd or eff_je or eff_gb or eff_ec or eff_cod
    )
    if eff_cl > 0 and not has_persistent_host:
        return None  # Clarity MUST be hosted on an active persistent Spirit skill
    spirit_used = 30 * n_sp30 + 60 * n_sp60 + (10 if eff_cl == 1 else (20 if eff_cl == 2 else 0))
    if spirit_used > int(spirit_avail):
        return None

    # Validate Shadow Assault supports (count, existence, tier-legality, uniqueness, categories)
    sups = tuple(sa_supports) if sa_supports is not None else CAMPAIGN_SA_SUPPORT_OPTIONS[stage_num][0]
    if len(sups) != n_sa_sups or len(set(sups)) != len(sups):
        return None
    max_sup_tier_by_act = {1: 1, 2: 2, 3: 3, 4: 4, 5: 5, 6: 5}[stage_num]
    sa_seen_cats: set[str] = set()
    for grp in _SA_EXCLUSIVITY_GROUPS:
        if len(set(sups) & grp) > 1:
            return None
    for sn in sups:
        m = meta.get(sn)
        if m is None or not m.is_support:
            return None
        if m.tier is not None and int(m.tier) > max_sup_tier_by_act:
            return None
        for cat in m.categories:
            if cat in sa_seen_cats:
                return None
            sa_seen_cats.add(cat)

    # Validate independent Blade of Night supports (all verified against Blade_of_Night.txt Supported By!)
    resolved_bon_sups: tuple[str, ...] = ()
    if eff_clear_mode == "blade_of_night":
        b_sups = tuple(bon_supports) if bon_supports is not None else CAMPAIGN_BON_SUPPORT_OPTIONS[stage_num][0]
        if not (1 <= len(b_sups) <= n_sa_sups) or len(set(b_sups)) != len(b_sups):
            return None
        bon_txt = _bon_poe2db_supported_text()
        bon_seen_cats: set[str] = set()
        for grp in _SA_EXCLUSIVITY_GROUPS:
            if len(set(b_sups) & grp) > 1:
                return None
        for sn in b_sups:
            m = meta.get(sn)
            if m is None or not m.is_support:
                return None
            if sn not in bon_txt:
                return None
            if m.tier is not None and int(m.tier) > max_sup_tier_by_act:
                return None
            for cat in m.categories:
                if cat in bon_seen_cats:
                    return None
                bon_seen_cats.add(cat)
        resolved_bon_sups = b_sups

    # Build canonical skill bar entries `(skill_name, supports_list, gem_lv, note)` obeying Act socket caps (2/3/3/4/4/4)
    max_act_sups = 2 if stage_num == 1 else (3 if stage_num in (2, 3) else 4)
    eff_sup = "Efficiency I" if stage_num <= 3 else "Efficiency II"
    mag_sup = "Magnified Area I" if stage_num <= 2 else "Magnified Area II"
    eff_shroud_sw2 = (
        (stage_num >= 4) if use_shroud_second_wind2 is None else bool(use_shroud_second_wind2 and stage_num >= 4)
    )
    shroud_sups = ["Conceal", eff_sup]
    if stage_num >= 4:
        shroud_sups.append("Rapid Attacks II")
    elif stage_num >= 2:
        shroud_sups.append("Resilient Shades I")
    if eff_shroud_sw2 and len(shroud_sups) < max_act_sups:
        shroud_sups.append("Second Wind II")
    elif stage_num >= 4 and len(shroud_sups) < max_act_sups:
        shroud_sups.append("Deatheater")

    if stage_num <= 2:
        whisp_sups = ["Efficiency I", "Tireless"]
    elif stage_num == 3:
        whisp_sups = ["Cooldown Recovery I", "Efficiency I", "Tireless"]
    elif stage_num == 4:
        whisp_sups = ["Cooldown Recovery II", "Efficiency II", "Tireless", "Mobility"]
    else:
        whisp_sups = ["Cooldown Recovery II", "Efficiency II", "Tireless", "Chaos Mastery"]

    ecl_sups = ["Glorious Carnage", "Efficiency II", "Rapid Casting II", "Mobility"]

    entries: list[tuple[str, list[str], int, str]] = []
    if stage_num == 1:
        entries.append(
            (
                "Dagger Stab",
                ["Rapid Attacks I", "Cold Attunement"],
                1,
                "<rgb(110, 195, 255)>{LV1-5 FALLBACK (0 Mana):} Use before Blade of Night unlocks at Lv6, or as a 0-Mana filler.",
            )
        )
    is_chayula_bar = "34817" in asc_set or "74" in asc_set
    if eff_clear_mode == "blade_of_night":
        bon_mom_hint = (
            " End Shroud at least 2m away so Blade of Night's dash triggers Momentum."
            if "Momentum" in resolved_bon_sups
            else ""
        )
        bon_hdr = "AREA CLEAR (Lv6+)" if stage_num == 1 else "AREA CLEAR"
        entries.append(
            (
                "Blade of Night",
                list(resolved_bon_sups),
                bon_lv,
                f"<rgb(110, 195, 255)>{{{bon_hdr}:}} Cast after Shroud for wide Ambush cleave and Grasp of Darkness bursts (+3 Darkness Remnants).{bon_mom_hint}",
            )
        )
        sa_hdr = "BOSS SKILL (Lv14+)" if stage_num == 1 else "BOSS SKILL"
        entries.append(
            (
                "Shadow Assault",
                list(sups),
                sa_lv,
                f"<orange>{{{sa_hdr}:}} Single-target boss attack; Final Strikes command Shades to dash through the boss.",
            )
        )
    elif eff_clear_mode == "whirling_blades":
        wb_sups: list[str] = [
            "Rapid Attacks II" if stage_num >= 4 else "Rapid Attacks I",
            eff_sup,
        ]
        if stage_num >= 3 and len(wb_sups) < max_act_sups:
            wb_sups.append("Fork")
        if len(wb_sups) < max_act_sups:
            wb_sups.append("Chaos Attunement" if (is_chayula_bar and stage_num >= 3) else "Elemental Armament II")
        entries.append(
            (
                "Whirling Blades",
                wb_sups[:max_act_sups],
                max(7, sa_lv),
                "<rgb(110, 195, 255)>{AREA CLEAR:} 6m dash firing spiral knives with high Impale magnitude.",
            )
        )
        entries.append(
            (
                "Shadow Assault",
                list(sups),
                sa_lv,
                "<orange>{BOSS SKILL:} Single-target boss attack; Final Strikes command Shades to dash through the boss.",
            )
        )
    else:
        entries.append(
            (
                "Shadow Assault",
                list(sups),
                sa_lv,
                "<orange>{MAIN SKILL:} Primary boss and clear attack; Final Strikes command Shades to dash.",
            )
        )
    if eff_ek:
        ek_sups: list[str] = ["Rapid Attacks II" if stage_num >= 4 else "Rapid Attacks I", eff_sup]
        if stage_num >= 3 and len(ek_sups) < max_act_sups:
            ek_sups.append("Fork")
        if stage_num >= 4 and len(ek_sups) < max_act_sups:
            ek_sups.append("Chaos Attunement" if is_chayula_bar else "Cold Attunement")
        entries.append(
            (
                "Ethereal Knives",
                ek_sups[:max_act_sups],
                sa_lv,
                "<orange>{STEALTH OPENER:} Cast inside Shroud without breaking Stealth; extracted Spectral Impales explode for Chaos AoE.",
            )
        )
    if eff_bv:
        bv_sups: list[str] = [
            "Excision",
            "Rapid Attacks II" if stage_num >= 4 else "Rapid Attacks I",
            eff_sup,
        ]
        if stage_num >= 4 and len(bv_sups) < max_act_sups:
            bv_sups.append("Chaos Attunement" if is_chayula_bar else "Elemental Armament II")
        entries.append(
            (
                "Blade Vortex",
                bv_sups[:max_act_sups],
                max(11, sa_lv),
                "<rgb(110, 195, 255)>{ORBITING BLADES:} Extracts Impales into orbiting blades that continuously hit nearby enemies.",
            )
        )
    if eff_se:
        se_sups: list[str] = [
            "Rapid Attacks II" if stage_num >= 4 else "Rapid Attacks I",
            eff_sup,
            "Elemental Armament II",
        ]
        if stage_num >= 4 and len(se_sups) < max_act_sups:
            se_sups.append("Close Combat II" if stage_num >= 5 else "Close Combat I")
        entries.append(
            (
                "Shadow Extraction",
                se_sups[:max_act_sups],
                max(7, sa_lv),
                "<orange>{SHADE GENERATOR:} Consumes Engulfed in Darkness for Shade backstabs and Darkness Remnants.",
            )
        )
    entries.append(
        (
            "Shroud",
            list(shroud_sups),
            1,
            "<rgb(110, 195, 255)>{KEEP AT LV1 (12 base Mana):} Enters Stealth (+10 Darkness) and spawns a Shade; resets CD on kill outside Stealth.",
        )
    )
    if eff_whispers:
        entries.append(
            (
                "Whispers of the Damned",
                list(whisp_sups),
                sa_lv,
                "<orange>{BOSS BUFF:} Cast inside Stealth before Shadow Assault for Extra Chaos damage on empowered strikes.",
            )
        )
    if eff_debuff != "none":
        _deb_map = {
            "snipers_mark": (
                "Sniper's Mark",
                max(7, sa_lv),
                "<orange>{BOSS MARK:} Next Crit consumes the Mark for extra Crit damage and a Frenzy Charge.",
            ),
            "freezing_mark": (
                "Freezing Mark",
                max(7, sa_lv),
                "<orange>{BOSS MARK:} Boosts Freeze buildup; Freezing the target grants Extra Cold damage.",
            ),
            "elemental_weakness": (
                "Elemental Weakness",
                max(7, sa_lv),
                "<orange>{BOSS CURSE:} Applies after 1.5s delay to lower Boss Elemental Resistances; refresh every ~8s.",
            ),
            "despair": (
                "Despair",
                max(9, sa_lv),
                "<orange>{BOSS CURSE:} Applies after 1.5s delay to lower Boss Chaos Resistance.",
            ),
        }
        _d_name, _d_lv, _d_note = _deb_map[eff_debuff]
        entries.append((_d_name, [eff_sup], _d_lv, _d_note))
    if eff_eclipse:
        entries.append(
            (
                "Eclipse",
                list(ecl_sups),
                max(13, sa_lv),
                "<orange>{BOSS BURST (100 Glory):} Converts Glory into sustained Ambush strikes with 3s grace then stepped Darkness drain.",
            )
        )

    # Persistent Spirit skills (attach Clarity I/II to first active persistent skill, respecting Act socket caps!)
    clarity_attached = False
    cl_name = "Clarity I" if eff_cl == 1 else ("Clarity II" if eff_cl == 2 else None)
    herald_sups_out: list[str] = []
    if eff_herald != "none":
        h_name = {
            "ice": "Herald of Ice",
            "thunder": "Herald of Thunder",
            "ash": "Herald of Ash",
            "blood": "Herald of Blood",
            "chayula": "Herald of Chayula",
        }[eff_herald]
        h_sups: list[str] = [mag_sup]
        reserve_for_cl = 1 if (cl_name and not clarity_attached) else 0
        h_cap = max(1, max_act_sups - reserve_for_cl)
        # Priority-1 `Herald_of_Ash.txt:54,58-59`: unscalable Fire ignite only; `Herald_of_Blood.txt`: Physical only;
        # `Herald_of_Chayula.txt`: Chaos explosion (14% base crit) — NEVER illegal Decay support!
        if eff_herald in ("ice", "thunder"):
            if stage_num >= 2 and len(h_sups) < h_cap:
                h_sups.append("Elemental Armament II")
            if eff_herald == "ice" and len(h_sups) < h_cap:
                h_sups.append("Cold Attunement")
            elif eff_herald == "thunder" and len(h_sups) < h_cap:
                h_sups.append("Lightning Attunement")
            if stage_num >= 3 and len(h_sups) < h_cap:
                h_sups.append("Elemental Focus")
            if stage_num >= 5 and len(h_sups) < h_cap:
                h_sups.append("Chaos Attunement")
        elif eff_herald == "blood":
            if stage_num >= 2 and len(h_sups) < h_cap:
                h_sups.append("Brutality II")
            if stage_num >= 5 and len(h_sups) < h_cap:
                h_sups.append("Heft")
        elif eff_herald == "chayula":
            if stage_num >= 3 and len(h_sups) < h_cap:
                h_sups.append("Chaos Attunement")
            if stage_num >= 5 and len(h_sups) < h_cap:
                h_sups.append("Chaos Mastery")
            if stage_num >= 4 and len(h_sups) < h_cap:
                h_sups.append("Execute II")
        if cl_name and not clarity_attached and len(h_sups) < max_act_sups:
            h_sups.append(cl_name)
            clarity_attached = True
        herald_sups_out = list(h_sups)
        # Match builder.skill_level_cap: Str/Dex Heralds kept at Lv4 (min level) during campaign
        h_lv = 4 if eff_herald in ("ash", "thunder", "blood") else min(sa_lv, 15)
        _h_cond = {
            "ice": "Shattering Frozen enemies triggers a Cold AoE explosion",
            "thunder": "Killing Shocked enemies calls down Lightning bolts on subsequent attacks",
            "ash": "Overkilling enemies spreads Fire Ignite to nearby targets (keep at Lv4)",
            "blood": "Killing Bleeding enemies triggers a Physical AoE explosion (keep at Lv4)",
            "chayula": "Attack hits inflict Decay; kills and Dreamer's Wrath chain Chaos explosions",
        }[eff_herald]
        _h_sp_lbl = "0 SPIRIT" if eff_herald == "chayula" else "30 SPIRIT"
        entries.append((h_name, h_sups, h_lv, f"<rgb(255, 210, 100)>{{{_h_sp_lbl}:}} {_h_cond}."))
    elif "34817" in asc_set:
        # Herald of the Dreamer grants 0-Spirit Herald of Chayula even when pairing a 30-Spirit Herald or no other Herald
        hoc_sups: list[str] = [mag_sup]
        reserve_for_cl_c = 1 if (cl_name and not clarity_attached) else 0
        c_cap = max(1, max_act_sups - reserve_for_cl_c)
        if stage_num >= 3 and len(hoc_sups) < c_cap:
            hoc_sups.append("Chaos Attunement")
        if stage_num >= 5 and len(hoc_sups) < c_cap:
            hoc_sups.append("Chaos Mastery")
        if stage_num >= 4 and len(hoc_sups) < c_cap:
            hoc_sups.append("Execute II")
        if cl_name and not clarity_attached and len(hoc_sups) < max_act_sups:
            hoc_sups.append(cl_name)
            clarity_attached = True
        herald_sups_out = list(hoc_sups)
        entries.append(
            (
                "Herald of Chayula",
                hoc_sups,
                min(sa_lv, 15),
                "<rgb(255, 210, 100)>{0 SPIRIT:} Attack hits inflict Decay; kills and Dreamer's Wrath chain Chaos explosions.",
            )
        )
    if eff_gb:
        gb_sups = [cl_name] if (cl_name and not clarity_attached) else []
        if gb_sups:
            clarity_attached = True
        entries.append(
            (
                "Grim Bargain",
                gb_sups,
                max(8, min(sa_lv, 15)),
                "<rgb(255, 210, 100)>{60 SPIRIT:} Regenerates 3 Darkness/s on Crit to fuel Eclipse Glory and boost Ambush damage.",
            )
        )
    if eff_ec:
        ec_sups = [cl_name] if (cl_name and not clarity_attached) else []
        if ec_sups:
            clarity_attached = True
        entries.append(
            (
                "Elemental Conflux",
                ec_sups,
                max(14, min(sa_lv, 15)),
                "<rgb(255, 210, 100)>{60 SPIRIT:} Cycles Fire, Cold, and Lightning for a large more Elemental damage boost.",
            )
        )
    if eff_cod:
        cod_sups = [cl_name] if (cl_name and not clarity_attached) else []
        if cod_sups:
            clarity_attached = True
        entries.append(
            (
                "Cloak of Darkness",
                cod_sups,
                max(14, min(sa_lv, 15)),
                "<rgb(255, 210, 100)>{60 SPIRIT:} Converts consumed Darkness into a Guard shield.",
            )
        )
    if eff_je:
        je_sups = [cl_name] if (cl_name and not clarity_attached) else []
        if je_sups:
            clarity_attached = True
        entries.append(
            (
                "Jagged Edge",
                je_sups,
                max(4, min(sa_lv, 15)),
                "<rgb(255, 210, 100)>{30 SPIRIT:} Extracting Impales grants flat Physical damage shards to Melee Attacks.",
            )
        )
    if eff_wd:
        wd_sups = ["Pin"]
        reserve_for_cl_w = 1 if (cl_name and not clarity_attached) else 0
        w_cap = max(1, max_act_sups - reserve_for_cl_w)
        if stage_num >= 2 and len(wd_sups) < w_cap:
            wd_sups.append("Maim")
        if stage_num >= 5 and len(wd_sups) < w_cap:
            wd_sups.append("Culling Strike II")
        if cl_name and not clarity_attached and len(wd_sups) < max_act_sups:
            wd_sups.append(cl_name)
            clarity_attached = True
        entries.append(
            (
                "Wind Dancer",
                wd_sups,
                min(12, sa_lv),
                "<rgb(255, 210, 100)>{30 SPIRIT:} Grants up to 30% more Evasion at 3 stages; triggers Gale Force when Hit.",
            )
        )
    if eff_gd:
        gd_sups = []
        if cl_name and not clarity_attached:
            gd_sups.append(cl_name)
            clarity_attached = True
        gd_cdr_sup = (
            "Cooldown Recovery II"
            if stage_num >= 4
            else ("Cooldown Recovery I" if stage_num == 3 else ("Second Wind I" if stage_num >= 2 else None))
        )
        if gd_cdr_sup is not None and gd_cdr_sup not in gd_sups and len(gd_sups) < max_act_sups:
            gd_sups.append(gd_cdr_sup)
        entries.append(
            (
                "Ghost Dance",
                gd_sups,
                min(12, sa_lv),
                "<rgb(255, 210, 100)>{30 SPIRIT:} Recovers Energy Shield based on Evasion when Hit.",
            )
        )

    use_unbound = "64031" in asc_set
    use_ee = "52448" in asc_set
    if use_unbound:
        u_sups = ["Cooldown Recovery I"] if stage_num <= 3 else ["Cooldown Recovery II"]
        entries.append(("Unbound Avatar", u_sups, sa_lv, "<orange>{ASCENDANCY BURST:} +50% more Elemental Damage."))
    if use_ee:
        ee_sups = (
            ["Elemental Armament II", "Elemental Focus", eff_sup]
            if stage_num >= 3
            else (["Elemental Armament II", eff_sup] if stage_num >= 2 else [eff_sup])
        )
        entries.append(
            (
                "Elemental Expression",
                ee_sups,
                sa_lv,
                "<orange>{ASCENDANCY TRIGGER:} Triggered on Melee Crit (0.25s CD).",
            )
        )
    if "50098" in asc_set:
        entries.append(
            (
                "Into the Breach",
                [],
                sa_lv,
                "<rgb(180, 120, 255)>{ASCENDANCY (0 SPIRIT):} Spawns Flames of Chayula remnants.",
            )
        )
    if "34567" in asc_set:
        entries.append(
            (
                "Archon of Chayula",
                [],
                sa_lv,
                "<rgb(180, 120, 255)>{ASCENDANCY BURST (100 Glory):} +20% more Phys/Chaos + Wither + Chayula's Will.",
            )
        )
    if "19370" in asc_set:
        entries.append(
            (
                "Hollow Focus",
                [],
                sa_lv,
                "<orange>{ASCENDANCY (0 SPIRIT):} Spawns ethereal bells that shatter in guaranteed-crit AoE.",
            )
        )
    if "17356" in asc_set:
        entries.append(
            (
                "Hollow Resonance",
                [],
                sa_lv,
                "<orange>{ASCENDANCY (0 SPIRIT):} Crits trigger back-bell shockwaves (0.50s CD).",
            )
        )

    # Enforce PoE2 1.0 base 9 Skill Gem Slots budget (`core.gem_meta.BASE_SKILL_GEM_SLOTS`).
    _camp_slots_used, _, _ = gm.count_skill_gem_slots([(sk_n, sk_s) for sk_n, sk_s, *_ in entries], meta=meta)
    if _camp_slots_used > gm.BASE_SKILL_GEM_SLOTS:
        return None

    # Compute exact gem & support attribute requirements across the entire exported bar
    req_s = req_d = req_i = 0
    sup_s = sup_d = sup_i = 0
    for sk_name, sk_sups, sk_lv, _ in entries:
        sm = meta.get(sk_name)
        if sm is not None and sm.level_table:
            clv = max(min(sm.level_table.keys()), min(max(sm.level_table.keys()), int(sk_lv)))
            lr = sm.level_table.get(clv)
            if lr is not None:
                req_s = max(req_s, int(lr.req_str))
                req_d = max(req_d, int(lr.req_dex))
                req_i = max(req_i, int(lr.req_int))
        for sn in sk_sups:
            m = meta.get(sn)
            if m is not None and m.is_support:
                sup_s += int(m.support_req_str)
                sup_d += int(m.support_req_dex)
                sup_i += int(m.support_req_int)
    req_s = max(req_s, sup_s)
    req_d = max(req_d, sup_d)
    req_i = max(req_i, sup_i)

    return {
        "stage": stage_num,
        "level": lv,
        "sa_lv": sa_lv,
        "sa_supports": list(sups),
        "clear_skill_mode": eff_clear_mode,
        "bon_lv": bon_lv if eff_clear_mode == "blade_of_night" else 0,
        "bon_supports": list(resolved_bon_sups),
        "herald_mode": eff_herald,
        "herald_supports": herald_sups_out,
        "use_wind_dancer": eff_wd,
        "use_ghost_dance": eff_gd,
        "clarity_tier": eff_cl,
        "has_whispers": eff_whispers,
        "has_eclipse": eff_eclipse,
        "use_shroud_second_wind2": eff_shroud_sw2,
        "use_ethereal_knives": eff_ek,
        "use_blade_vortex": eff_bv,
        "use_shadow_extraction": eff_se,
        "use_grim_bargain": eff_gb,
        "use_elemental_conflux": eff_ec,
        "use_cloak_of_darkness": eff_cod,
        "use_jagged_edge": eff_je,
        "boss_debuff_skill": eff_debuff,
        "use_unbound": use_unbound,
        "use_ee": use_ee,
        "shroud_supports": shroud_sups,
        "whispers_supports": whisp_sups,
        "eclipse_supports": ecl_sups,
        "spirit_used": spirit_used,
        "spirit_avail": int(spirit_avail),
        "gem_req_s": req_s,
        "gem_req_d": req_d,
        "gem_req_i": req_i,
        "skill_entries": entries,
    }


def eval_campaign_stage_build(
    stage_num: int,
    node_ids: Sequence[str],
    *,
    asc_nodes: Sequence[str] | None = None,
    sa_supports: Sequence[str] | None = None,
    bon_supports: Sequence[str] | None = None,
    clear_skill_mode: Literal["blade_of_night", "shadow_assault", "whirling_blades"] = "blade_of_night",
    travel_map: Mapping[str, str] | None = None,
    karui_lesson: Literal["rakiata", "kaom"] = "kaom",
    campaign_jewel_mod: tuple[str, float] = ("es_pct", 15.0),
    dagger_base: str | None = None,
    weapon_style: Literal["ele", "phys"] = "ele",
    amulet_base: str | None = None,
    accessory_profile: str = "attr_life",
    herald_mode: Literal["ice", "thunder", "ash", "blood", "chayula", "none"] = "ice",
    use_wind_dancer: bool | None = None,
    use_ghost_dance: bool = False,
    clarity_tier: int = 0,
    use_whispers: bool | None = None,
    use_eclipse: bool | None = None,
    use_shroud_second_wind2: bool | None = None,
    use_ethereal_knives: bool = False,
    use_blade_vortex: bool = False,
    use_shadow_extraction: bool = False,
    use_grim_bargain: bool = False,
    use_elemental_conflux: bool = False,
    use_cloak_of_darkness: bool = False,
    use_jagged_edge: bool = False,
    boss_debuff_skill: Literal["none", "snipers_mark", "freezing_mark", "elemental_weakness", "despair"] = "none",
    shroud_reset_mode: Literal["break_on_use", "non_ambush_only", "never"] = "break_on_use",
    bon_entry_dist_m: float = 0.0,
    enforce_sustain: bool = False,
    _allow_over_budget_preview: bool = False,
) -> dict | None:
    """Evaluate a Campaign Act 1–6 build on REAL exportable ``LiteralItem`` gear, legal skill bar, and separate Boss & Clear timelines.

    Eliminates synthetic gear configs, ``clear = boss * scalar``, and ``mana_spend = sa_cost * aps + 3``.
    Every cast (Shadow Assault, Shroud, Whispers, Eclipse, Elemental Expression) pays its exact Priority-1
    staged mana cost; Boss sustain uses a finite Act Mana Flask (7 uses over 25s) while Clear uses a separate
    pack-by-pack simulation (6 packs x 5 Act-level monsters) with travel speed, AoE coverage, Herald triggers,
    and per-hit physical mana leech.
    """
    if stage_num not in CAMPAIGN_STAGE_CONFIG:
        raise ValueError(f"Unknown campaign stage_num {stage_num!r}")
    cfg = CAMPAIGN_STAGE_CONFIG[stage_num]
    lv = int(cfg["level"])
    all_nodes = list(dict.fromkeys(str(n) for n in node_ids))
    if not _allow_over_budget_preview and len(all_nodes) > int(cfg["budget"]):
        return None

    # Validate ascendancy tree against exact Act ascendancy point budget
    default_asc_by_stage: dict[int, list[str]] = {
        1: [],
        2: ["9994", "25434", "23587"],
        3: ["9994", "25434", "23587", "44357", "63713"],
        4: ["9994", "25434", "23587", "44357", "63713"],
        5: ["9994", "25434", "23587", "44357", "63713"],
        6: ["9994", "25434", "23587", "44357", "63713", "17268", "7621"],
    }
    eff_asc = list(asc_nodes) if asc_nodes is not None else default_asc_by_stage[stage_num]
    if eff_asc:
        asc_ok, _ = validate_ascendancy_tree(eff_asc, max_points=int(cfg["asc_points"]))
        if not asc_ok:
            return None
    elif int(cfg["asc_points"]) == 0:
        eff_asc = []

    eff_asc_set = {str(n) for n in eff_asc}
    use_sunder = "63713" in eff_asc_set
    use_unbound = "64031" in eff_asc_set
    use_ee = "52448" in eff_asc_set
    use_grace = "8143" in eff_asc_set
    use_protect = "65173" in eff_asc_set
    use_meditate = "12876" in eff_asc_set
    use_chayula_waking = "50098" in eff_asc_set
    use_chayula_lucid = "52395" in eff_asc_set
    use_chayula_archon = "34567" in eff_asc_set
    use_chayula_sap = "25781" in eff_asc_set
    use_chayula_shared = "41076" in eff_asc_set
    use_ma_adept = "41751" in eff_asc_set
    use_ma_master = "61586" in eff_asc_set

    # 1. Build REAL exportable campaign LiteralItem gear & aggregate exact stats
    camp_items, gear_meta = dit.build_campaign_dagger_loadout(
        stage_num,
        dagger_base=dagger_base,
        weapon_style=weapon_style,
        amulet_base=amulet_base,
        accessory_profile=accessory_profile,
    )
    g_raw = dit.aggregate_campaign_loadout(camp_items, lead_me_through_grace=use_grace)
    g = dict(g_raw["global"])
    mh = dict(g_raw["mh_local"])
    oh = dict(g_raw["oh_local"])
    flask_meta = dict(gear_meta["flask"])

    # 2. Resolve exact Spirit & canonical Act-legal skill bar (shared 1-to-1 with builder.stage_skill_bar!)
    spirit_avail = int(cfg["quest_spirit"]) + int(g_raw["equipment_spirit"]) + int(g_raw["grace_body_spirit"])
    bar_cfg = resolve_campaign_skill_bar_config(
        stage_num,
        sa_supports=sa_supports,
        bon_supports=bon_supports,
        clear_skill_mode=clear_skill_mode,
        herald_mode=herald_mode,
        use_wind_dancer=use_wind_dancer,
        use_ghost_dance=use_ghost_dance,
        clarity_tier=clarity_tier,
        use_whispers=use_whispers,
        use_eclipse=use_eclipse,
        use_shroud_second_wind2=use_shroud_second_wind2,
        use_ethereal_knives=use_ethereal_knives,
        use_blade_vortex=use_blade_vortex,
        use_shadow_extraction=use_shadow_extraction,
        use_grim_bargain=use_grim_bargain,
        use_elemental_conflux=use_elemental_conflux,
        use_cloak_of_darkness=use_cloak_of_darkness,
        use_jagged_edge=use_jagged_edge,
        boss_debuff_skill=boss_debuff_skill,
        asc_nodes=eff_asc,
        spirit_avail=spirit_avail,
    )
    if bar_cfg is None:
        return None

    sa_lv = int(bar_cfg["sa_lv"])
    sups = tuple(bar_cfg["sa_supports"])
    eff_clear_mode = str(bar_cfg["clear_skill_mode"])
    bon_lv = int(bar_cfg["bon_lv"])
    bon_sups = tuple(bar_cfg["bon_supports"])
    camp_herald_sups = tuple(bar_cfg.get("herald_supports") or ())
    eff_herald = str(bar_cfg["herald_mode"])
    has_wd = bool(bar_cfg["use_wind_dancer"])
    has_gd = bool(bar_cfg["use_ghost_dance"])
    eff_cl = int(bar_cfg["clarity_tier"])
    has_whispers = bool(bar_cfg["has_whispers"])
    has_eclipse = bool(bar_cfg["has_eclipse"])
    has_shroud_sw2 = bool(bar_cfg["use_shroud_second_wind2"])
    has_ek = bool(bar_cfg.get("use_ethereal_knives", False))
    has_bv = bool(bar_cfg.get("use_blade_vortex", False))
    has_se = bool(bar_cfg.get("use_shadow_extraction", False))
    has_gb = bool(bar_cfg.get("use_grim_bargain", False))
    has_ec = bool(bar_cfg.get("use_elemental_conflux", False))
    has_cod = bool(bar_cfg.get("use_cloak_of_darkness", False))
    has_je = bool(bar_cfg.get("use_jagged_edge", False))
    eff_debuff = str(bar_cfg.get("boss_debuff_skill") or "none")

    # 3. Aggregate passive + ascendancy + Act 2–6 1-mod campaign jewels
    agg: dict[str, float] = defaultdict(float)
    for k, v in _agg_asc(eff_asc).items():
        agg[k] += v
    n_attr = 0
    n_jewel = 0
    for nid in all_nodes:
        if nid in v10.ATTR_NODES:
            n_attr += 1
        elif nid in v10.JEWEL_NODES:
            n_jewel += 1
        for k, v in get_invoker_node_stats(nid).items():
            agg[k] += v
    if stage_num >= 2 and n_jewel > 0:
        jm_k, jm_v = campaign_jewel_mod
        agg[jm_k] += float(n_jewel) * float(jm_v)

    # 4. Exact attribute check (gem reqs + strict per-item self-equip reqs BEFORE each item's own attrs!)
    req_s = max(int(bar_cfg["gem_req_s"]), int(g_raw["req_str"]))
    req_d = max(int(bar_cfg["gem_req_d"]), int(g_raw["req_dex"]))
    req_i = max(int(bar_cfg["gem_req_i"]), int(g_raw["req_int"]))
    for sr in g_raw["slot_attr_reqs"]:
        if int(sr["req_lv"]) > lv:
            return None
        if int(sr["req_str"]) > 0:
            req_s = max(req_s, int(sr["req_str"]) + int(sr["give_str"]))
        if int(sr["req_dex"]) > 0:
            req_d = max(req_d, int(sr["req_dex"]) + int(sr["give_dex"]))
        if int(sr["req_int"]) > 0:
            req_i = max(req_i, int(sr["req_int"]) + int(sr["give_int"]))

    base_s = v10.BASE_STR + round(g.get("str", 0.0)) + int(agg["str"])
    base_d = v10.BASE_DEX + round(g.get("dex", 0.0)) + int(agg["dex"])
    base_i = v10.BASE_INT + round(g.get("int", 0.0)) + int(agg["int"])
    str_m = 1.0 + agg["str_pct"] / 100.0
    dex_m = 1.0 + agg["dex_pct"] / 100.0
    int_m = 1.0 + agg["int_pct"] / 100.0
    if travel_map is not None:
        ns = sum(1 for n in all_nodes if n in v10.ATTR_NODES and travel_map.get(n) == "str")
        nd = sum(1 for n in all_nodes if n in v10.ATTR_NODES and travel_map.get(n) == "dex")
        ni = sum(1 for n in all_nodes if n in v10.ATTR_NODES and travel_map.get(n) == "int")
    else:
        need_s = max(0, math.ceil((req_s / str_m - base_s) / 5.0 - 1e-9))
        need_d = max(0, math.ceil((req_d / dex_m - base_d) / 5.0 - 1e-9))
        need_i = max(0, math.ceil((req_i / int_m - base_i) / 5.0 - 1e-9))
        if need_s + need_d + need_i > n_attr:
            return None
        extra_attr = n_attr - (need_s + need_d + need_i)
        ns, nd, ni = need_s, need_d, need_i + extra_attr
    tot_str = math.floor((base_s + 5 * ns) * str_m + 1e-9)
    tot_dex = math.floor((base_d + 5 * nd) * dex_m + 1e-9)
    tot_int = math.floor((base_i + 5 * ni) * int_m + 1e-9)
    if tot_str < req_s or tot_dex < req_d or tot_int < req_i:
        return None

    # 5. Exact Campaign Defences & Mana Pool (from real LiteralItem stats + core.mechanics.base_stats)
    base_st = mech.base_stats(lv)
    camp_def_pct = float(cfg["camp_def_pct"]) if (stage_num >= 4 and karui_lesson == "kaom") else 0.0
    raw_life = base_st.life + 2.0 * tot_str + g.get("flat_life", 0.0) + agg["life_flat"]
    life = max(1, int(mech.lua_round(raw_life * (1.0 + (float(cfg["camp_life_pct"]) + agg["life_pct"]) / 100.0))))
    base_es = float(g_raw["gear_local_es"]) + g.get("flat_es", 0.0) + agg["es_flat"]
    eb_active = agg.get("eldritch_battery_es_to_mana", 0.0) > 0.0
    if eb_active:
        es = 0
        eb_mana_add = base_es
    else:
        es_inc = agg["es_pct"] + camp_def_pct
        es = int(mech.lua_round(base_es * max(0.0, 1.0 + es_inc / 100.0)))
        eb_mana_add = 0.0
    overflow_es = int(mech.lua_round(es * 1.5)) if use_meditate else es
    raw_mana = base_st.mana + 2.0 * tot_int + g.get("flat_mana", 0.0) + agg["mana_flat"] + eb_mana_add
    mana = max(1, int(mech.lua_round(raw_mana * (1.0 + agg["mana_pct"] / 100.0))))

    ev_inc = agg["evasion_pct"] + camp_def_pct + (agg.get("evasion_while_has_es", 0.0) if es > 0 else 0.0)
    ev_mult = (1.30 if has_wd else 1.0) * (0.75 if use_protect else 1.0)
    evasion = (mech.BASE_EVASION + float(g_raw["gear_local_evasion"])) * max(0.0, 1.0 + ev_inc / 100.0) * ev_mult

    # Monster stats for exact Act level (`core.mechanics` Priority-1 tables)
    mon_idx = max(0, min(len(mech.MONSTER_EVASION_TABLE) - 1, lv - 1))
    mon_ev = float(mech.MONSTER_EVASION_TABLE[mon_idx])
    mon_ar = float(mech.MONSTER_ARMOUR_TABLE[mon_idx])
    mon_acc = float(mech.MONSTER_ACCURACY_TABLE[mon_idx])
    mon_life = float(mech.MONSTER_LIFE_TABLE[mon_idx])
    mon_ail_thr = float(mech.MONSTER_AILMENT_THRESHOLD_TABLE[mon_idx])
    mon_poise_thr = float(mech.MONSTER_POISE_THRESHOLD_TABLE[mon_idx])
    ev_chance = mech.player_evade_chance(evasion, mon_acc)
    # Ghost Dance: recovers 5% of Evasion as ES on hit (modeled as modest effective survivability bonus)
    gd_bonus = (0.08 * min(float(es), 0.05 * evasion)) if (has_gd and es > 0) else 0.0

    tot_acc = (base_st.accuracy + mech.ACCURACY_PER_DEXTERITY * tot_dex + agg["acc_flat"]) * (
        1.0 + agg["acc_pct"] / 100.0
    )
    hit_ch_boss = mech.player_hit_chance(tot_acc, mon_ev * 1.15)
    hit_ch_clear = mech.player_hit_chance(tot_acc, mon_ev)

    # 6. Support multipliers & exact staged skill mana costs (all Priority-1 verified against data/poe2db_1.0/*.txt)
    sup_set = set(sups)
    has_eff2 = "Efficiency II" in sup_set
    has_eff1 = "Efficiency I" in sup_set
    has_cc2 = "Close Combat II" in sup_set
    has_cc1 = "Close Combat I" in sup_set
    has_ea2 = "Elemental Armament II" in sup_set
    has_ea1 = "Elemental Armament I" in sup_set
    has_ele_focus = "Elemental Focus" in sup_set
    has_cold_att = "Cold Attunement" in sup_set
    has_light_att = "Lightning Attunement" in sup_set
    has_brut1 = "Brutality I" in sup_set
    has_brut2 = "Brutality II" in sup_set
    has_pure_brut = "Pure Brutality" in sup_set
    has_heft = "Heft" in sup_set
    has_ib2 = "Ice Bite II" in sup_set
    has_over2 = "Overabundance II" in sup_set
    has_cresc2 = "Crescendo II" in sup_set
    has_cresc1 = "Crescendo I" in sup_set
    has_anc_cresc = "Ancestral Crescendo" in sup_set
    has_cresc_any = has_cresc2 or has_cresc1
    has_rapid2 = "Rapid Attacks II" in sup_set
    has_rapid1 = "Rapid Attacks I" in sup_set
    has_heavy = "Heavy Swing" in sup_set
    has_chaos_att = "Chaos Attunement" in sup_set
    has_conc_area = "Concentrated Area" in sup_set
    has_mag1 = "Magnified Area I" in sup_set
    has_mag2 = "Magnified Area II" in sup_set
    has_exec2 = "Execute II" in sup_set
    has_exec3 = "Execute III" in sup_set
    has_biting2 = "Biting Frost II" in sup_set
    has_sa_impale = "Impale" in sup_set
    has_sa_excision = "Excision" in sup_set
    has_vol_shades = "Volatile Shades" in sup_set
    has_supercrit = "Supercritical" in sup_set
    has_embitter = "Embitter" in sup_set

    sa_base_cost = float(v10.SA_MANA.get(sa_lv, 20))
    sup_cost_m = (
        (1.20 if (has_cc2 or has_cc1) else 1.0)
        * (1.20 if (has_ea2 or has_ea1) else 1.0)
        * (1.20 if (has_cresc_any or has_anc_cresc) else 1.0)
        # `Heavy_Swing.txt` / GGPK `sup_str.lua:4498-4528`: no manaMultiplier (100%)
        * (1.20 if has_chaos_att else 1.0)
        * (1.20 if (has_brut1 or has_brut2 or has_pure_brut) else 1.0)
        * (1.20 if has_heft else 1.0)
        * (1.20 if has_sa_impale else 1.0)
        * (1.10 if has_sa_excision else 1.0)
        * (1.20 if has_vol_shades else 1.0)
        * (1.20 if has_biting2 else 1.0)
        * (1.30 if (has_mag1 or has_mag2) else 1.0)  # `Magnified_Area_I/II.txt:70-71`: 130% Cost Multiplier
        * (1.10 if (has_exec2 or has_exec3) else 1.0)
    )
    sa_more_cost = 0.60 if has_eff2 else (0.70 if has_eff1 else 1.0)
    cost_eff_tot = agg["mana_cost_eff"] + agg.get("cost_efficiency", 0.0)
    sa_cost = max(
        1.0,
        _pob2_staged_mana_cost(
            sa_base_cost,
            sup_cost_m,
            inc_pct=agg["mana_cost_inc"],
            more_cost_mult=sa_more_cost,
            cost_eff_pct=cost_eff_tot,
        ),
    )
    # Exact Priority-1 literal support cost multipliers & CDRs for Shroud, Whispers, Eclipse, EE:
    # - Shroud (`Conceal.txt:10` = 120%, `Second_Wind_II.txt:49,55-58` = 150% cost, 40% less CDR, 2 uses in Act 4+)
    # - Whispers (`Tireless.txt:71` = 120% in Acts 1-2; `Cooldown_Recovery_I.txt:71,81` = 130% & +30% CDR in Act 3;
    #   `Cooldown_Recovery_II.txt:48,58,158` = 130% & +40% CDR in Acts 4-6)
    # - Eclipse (`Glorious_Carnage.txt`: 100% cost, +1 Glory on kill; `Efficiency II`: 0.60x more cost)
    shroud_more_cost = 0.60 if stage_num >= 4 else 0.70
    shroud_sup_m = 1.20 * (1.50 if has_shroud_sw2 else 1.0)
    shroud_cost = max(
        1.0,
        _pob2_staged_mana_cost(
            _CAMP_SHROUD_MANA_LV1,
            shroud_sup_m,
            inc_pct=agg["mana_cost_inc"],
            more_cost_mult=shroud_more_cost,
            cost_eff_pct=cost_eff_tot,
        ),
    )
    whisp_sups_c = set(bar_cfg.get("whispers_supports") or ())
    shroud_sups_c = set(bar_cfg.get("shroud_supports") or ())
    ecl_sups_c = set(bar_cfg.get("eclipse_supports") or ())
    whisp_lv_c = sa_lv + (1 if "Chaos Mastery" in whisp_sups_c else 0)
    whisp_base_cost = _CAMP_WHISPERS_MANA.get(whisp_lv_c, _CAMP_WHISPERS_MANA.get(sa_lv, 56.0))
    whisp_more_cost = 0.60 if stage_num >= 4 else 0.70
    whisp_sup_m = (
        1.30 if ("Cooldown Recovery I" in whisp_sups_c or "Cooldown Recovery II" in whisp_sups_c) else 1.0
    ) * (1.20 if "Tireless" in whisp_sups_c else 1.0)
    whisp_cost = (
        max(
            1.0,
            _pob2_staged_mana_cost(
                whisp_base_cost,
                whisp_sup_m,
                inc_pct=agg["mana_cost_inc"],
                more_cost_mult=whisp_more_cost,
                cost_eff_pct=cost_eff_tot,
            ),
        )
        if has_whispers
        else 0.0
    )
    ecl_base_cost = _CAMP_ECLIPSE_MANA.get(max(13, sa_lv), 71.0)
    ecl_drain_base_s = _CAMP_ECLIPSE_DRAIN_BASE.get(max(13, sa_lv), 7.9)
    ecl_cost = (
        max(
            1.0,
            _pob2_staged_mana_cost(
                ecl_base_cost, 1.0, inc_pct=agg["mana_cost_inc"], more_cost_mult=0.60, cost_eff_pct=cost_eff_tot
            ),
        )
        if has_eclipse
        else 0.0
    )
    ee_links = next((links for name, links, *_ in bar_cfg["skill_entries"] if name == "Elemental Expression"), ())
    ee_cd_s = mech.server_tick_cooldown(0.25 / max(0.2, 1.0 + agg["cdr"] / 100.0))
    ee_cost = (
        max(
            1.0,
            _pob2_staged_mana_cost(
                v10.EE_MANA[sa_lv],
                1.20 if "Elemental Armament II" in ee_links else 1.0,
                inc_pct=agg["mana_cost_inc"],
                more_cost_mult=(0.60 if "Efficiency II" in ee_links else 0.70 if "Efficiency I" in ee_links else 1.0),
                cost_eff_pct=cost_eff_tot,
            ),
        )
        if use_ee
        else 0.0
    )

    # Cooldowns & Shade duration (exact Priority-1 1.0 values)
    shroud_cdr_mult = max(0.1, (1.0 + agg["cdr"] / 100.0) * (0.60 if has_shroud_sw2 else 1.0))
    shroud_cd_s = 9.0 / shroud_cdr_mult
    shroud_max_uses = 2 if has_shroud_sw2 else 1
    whisp_cdr_add = 30.0 if stage_num == 3 else (40.0 if stage_num >= 4 else 0.0)
    whisp_cd_s = 6.0 / max(0.1, 1.0 + (agg["cdr"] + whisp_cdr_add) / 100.0)
    whisp_emp_per_cast = (2.0 / 0.75) if "Tireless" in whisp_sups_c else 2.0
    whisp_extra_ch = _CAMP_WHISPERS_EXTRA_CHAOS_PCT.get(whisp_lv_c, _CAMP_WHISPERS_EXTRA_CHAOS_PCT.get(sa_lv, 42.0))
    t_whisp_cast_s = 0.80 / max(
        0.2, 1.0 + (agg["cast_speed"] + agg["skill_speed"]) / 100.0
    )  # `Whispers_of_the_Damned.txt:15`
    t_ecl_cast_s = 0.75 / max(
        0.2,
        1.0 + (agg["cast_speed"] + agg["skill_speed"] + (20.0 if "Rapid Casting II" in ecl_sups_c else 0.0)) / 100.0,
    )  # `Eclipse.txt:13` + `Rapid_Casting_II.txt`
    unb_cdr_add = 30.0 if stage_num == 3 else (40.0 if stage_num >= 4 else 0.0)
    unb_cd_s = 12.0 / max(0.1, 1.0 + (agg["cdr"] + unb_cdr_add) / 100.0)
    unb_dur_s = 10.0 * (1.0 + agg["skill_dur"] / 100.0)
    # `Ambushing.txt:12`: Shades default duration = 6.0s, scaled by Skill Effect Duration + Shade Duration!
    # `Overabundance_II.txt:61-63`: Supported Skills have 40% less Skill Effect Duration -> applies ONLY to SA-sourced Shades, NOT Shroud-sourced Shades!
    shade_dur_shroud_s = 6.0 * (1.0 + (agg["skill_dur"] + agg.get("shade_dur_pct", 0.0)) / 100.0)
    shade_dur_sa_s = shade_dur_shroud_s * (0.60 if has_over2 else 1.0)

    # Attack Speed (Priority-1 verified: Rapid Attacks I/II = +15%/+20% INCREASED AS, Heavy Swing = 10% less AS,
    # Shadow Assault = 110% of base AS, Shade Dash = 90% of base AS, Shroud = 80% of base AS without SA supports!).
    falcon_as = compute_falcon_as_pct(tot_dex, agg)
    rapid_as_inc = 20.0 if has_rapid2 else (15.0 if has_rapid1 else 0.0)
    shroud_rapid_inc = 20.0 if "Rapid Attacks II" in shroud_sups_c else 0.0
    as_inc_base_clear = agg["attack_speed"] + agg["skill_speed"] + falcon_as
    as_inc_shroud_clear = as_inc_base_clear + shroud_rapid_inc
    as_inc_shroud_boss = as_inc_shroud_clear + agg["attack_speed_boss"]
    as_inc_clear = as_inc_base_clear + rapid_as_inc
    as_inc_boss = as_inc_clear + agg["attack_speed_boss"]
    as_more = (0.90 if has_heavy else 1.0) * 1.10
    aps_boss = max(0.5, float(g_raw["weapon_aps"]) * max(0.2, 1.0 + as_inc_boss / 100.0) * as_more)
    aps_boss_nonfinal = max(
        0.5,
        float(g_raw["weapon_aps"]) * max(0.2, 1.0 + (as_inc_boss + (25.0 if has_cresc2 else 0.0)) / 100.0) * as_more,
    )
    aps_clear = max(0.5, float(g_raw["weapon_aps"]) * max(0.2, 1.0 + as_inc_clear / 100.0) * as_more)
    aps_clear_nonfinal = max(
        0.5,
        float(g_raw["weapon_aps"]) * max(0.2, 1.0 + (as_inc_clear + (25.0 if has_cresc2 else 0.0)) / 100.0) * as_more,
    )
    shroud_dt_boss = 1.0 / max(0.5, float(g_raw["weapon_aps"]) * max(0.2, 1.0 + as_inc_shroud_boss / 100.0) * 0.80)
    shroud_dt_clear = 1.0 / max(0.5, float(g_raw["weapon_aps"]) * max(0.2, 1.0 + as_inc_shroud_clear / 100.0) * 0.80)
    shade_dash_dt_boss = 1.0 / max(
        0.5, float(g_raw["weapon_aps"]) * max(0.2, 1.0 + as_inc_boss / 100.0) * (0.90 if has_heavy else 1.0) * 0.90
    )
    shade_dash_dt_clear = 1.0 / max(
        0.5, float(g_raw["weapon_aps"]) * max(0.2, 1.0 + as_inc_clear / 100.0) * (0.90 if has_heavy else 1.0) * 0.90
    )

    # Campaign dagger implicits from `items_base.py` (all 5 newly wired Priority-1 implicits!)
    has_ambush_bleed = g.get("ambush_bleed", 0.0) > 0.0
    ambush_cb_frac = g.get("ambush_corrupted_blood_pct", 0.0) / 100.0
    ambush_ar_break = g.get("ambush_armour_break", 0.0)
    has_electrified_impales = g.get("electrified_impales", 0.0) > 0.0
    extra_impale_extract = round(g.get("extra_impale_extract", 0.0))
    # Jagged Edge (30 Spirit, Tier 4): shards accumulate dynamically ONLY on actual Impale extractions
    # (never baked globally into base_min/base_max, so clear rotations with zero Impales get 0 Jagged Edge shards!).
    je_max_shards = 0
    je_avg_phys_per_shard = 0.0
    if has_je:
        _je_lv = max(4, min(15, sa_lv))
        je_max_shards = int(_CAMP_JAGGED_EDGE_SHARDS.get(_je_lv, 6))
        _je_lo, _je_hi = _CAMP_JAGGED_EDGE_PHYS.get(_je_lv, (1.0, 2.0))
        je_avg_phys_per_shard = 0.5 * (_je_lo + _je_hi)

    # Pure weapon average base damage (MH+OH average + global flat ele/phys from rings/gloves)
    base_min = {
        "physical": 0.5 * (mh["phys_min"] + oh["phys_min"]) + g.get("flat_phys_min", 0.0),
        "cold": 0.5 * (mh["cold_min"] + oh["cold_min"]) + g.get("flat_cold_min", 0.0),
        "fire": 0.5 * (mh["fire_min"] + oh["fire_min"]) + g.get("flat_fire_min", 0.0),
        "lightning": 0.5 * (mh["light_min"] + oh["light_min"]) + g.get("flat_light_min", 0.0),
        "chaos": 0.0,
    }
    base_max = {
        "physical": 0.5 * (mh["phys_max"] + oh["phys_max"]) + g.get("flat_phys_max", 0.0),
        "cold": 0.5 * (mh["cold_max"] + oh["cold_max"]) + g.get("flat_cold_max", 0.0),
        "fire": 0.5 * (mh["fire_max"] + oh["fire_max"]) + g.get("flat_fire_max", 0.0),
        "lightning": 0.5 * (mh["light_max"] + oh["light_max"]) + g.get("flat_light_max", 0.0),
        "chaos": 0.0,
    }
    has_lunaris = bool(g_raw["has_lunaris_ambush"])
    has_lucky_amb = bool(g_raw["has_lucky_ambush"])
    sa_ad = float(v10.SA_STRIKE_AD.get(sa_lv, 0.90))
    sh_ad = float(v10.SA_DASH_AD.get(sa_lv, 2.00))
    # Elemental Conflux (Tier 14 Spirit, Lv58+): 1/3 uptime on each element -> expected (1 + pct/300) more Ele dmg!
    ec_ele_more = 1.0 + (_CAMP_ELE_CONFLUX_MORE_PCT.get(max(14, min(15, sa_lv)), 53.0) / 300.0) if has_ec else 1.0
    # Martial Adept / Master combo finisher + Archon of Chayula (+20% more Phys & Chaos at conservative 30% uptime)
    ma_finisher_more = (1.10 if use_ma_adept else 1.0) * (1.15 if use_ma_master else 1.0)
    archon_pc_more = 1.06 if use_chayula_archon else 1.0  # 20% more * 30% realistic campaign Glory uptime
    # Grim Bargain Darkness potency (`Grim_Bargain.txt:15`): skills count as consuming (10-17)% increased Darkness
    gb_dark_pot = 1.0 + (_CAMP_GRIM_BARGAIN_DARK_POTENCY.get(max(8, min(15, sa_lv)), 13.0) / 100.0) if has_gb else 1.0
    # Priority-1: Elemental Armament I/II = 20%/25% more Ele; Elemental Focus = 25% more Ele (no SA Ele Ailments);
    # Close Combat I/II = 20%/25% more Attack Damage within 1m; Execute II/III = 50%/30% more vs Low Life;
    # Brutality I/II = 50% less Ele; Pure Brutality = +30% more Phys, 0 Ele/Chaos.
    ele_more_base = (
        (1.25 if has_ea2 else (1.20 if has_ea1 else 1.0))
        * (1.25 if has_ele_focus else 1.0)
        * ec_ele_more
        * (0.50 if (has_brut1 or has_brut2) else 1.0)
        * (0.0 if has_pure_brut else 1.0)
    )
    cc_more = (1.25 if has_cc2 else (1.20 if has_cc1 else 1.0)) * ma_finisher_more * (1.12 if has_anc_cresc else 1.0)
    phys_more = (1.35 if has_heavy else 1.0) * (1.30 if has_pure_brut else 1.0) * archon_pc_more
    chaos_more_sa = (0.0 if has_pure_brut else 1.0) * archon_pc_more
    exec2_boss_ttk_mult = (
        (1.0 / (0.65 + 0.35 / 1.50)) if has_exec2 else ((1.0 / (0.65 + 0.35 / 1.30)) if has_exec3 else 1.0)
    )
    # #28 parity: generic damage (incl. Apocalypse -30% reduced Damage), while-any-Herald damage,
    # and specific Herald bonuses gated strictly to the actual active Herald on the campaign skill bar!
    camp_has_herald = eff_herald != "none"
    camp_inc_generic = agg.get("inc_generic_dmg", 0.0)
    camp_inc_while_herald = agg.get("inc_dmg_while_herald", 0.0) if camp_has_herald else 0.0
    camp_hoi_cold = agg.get("hoi_inc_cold", 0.0) if eff_herald == "ice" else 0.0
    camp_hoa_fire = agg.get("hoa_inc_fire", 0.0) if eff_herald == "ash" else 0.0
    camp_hot_light = agg.get("hot_inc_light", 0.0) if eff_herald == "thunder" else 0.0
    camp_ki_fl, camp_ki_ll = compute_killer_instinct_uptimes(
        es, overflow_es, ev_chance, int(g.get("chaos_res", 0) + agg.get("chaos_res", 0)), use_meditate
    )
    camp_ki_inc = camp_ki_fl * agg.get("inc_atk_full_life", 0.0) + camp_ki_ll * agg.get("inc_atk_low_life", 0.0)
    inc_atk = (
        agg["inc_attack"]
        + agg["inc_melee"]
        + agg["inc_dagger"]
        + agg["inc_area"]
        + camp_inc_generic
        + camp_inc_while_herald
        + camp_ki_inc
    )
    mon_res_boss = float(cfg["mon_ele_res"])
    mon_res_clear = max(0.0, mon_res_boss - 0.10)  # Normal monsters have lower Ele Res than Act bosses
    base_crit = float(g_raw["weapon_crit"]) / 100.0
    p_crit = min(1.0, base_crit * max(0.0, 1.0 + agg["crit_chance_inc"] / 100.0))
    cdb = (100.0 + agg["crit_multi"]) / 100.0
    p_crit_sa = min(1.0, p_crit * (0.80 if has_supercrit else 1.0))
    cdb_sa = (100.0 + agg["crit_multi"] + (75.0 if has_supercrit else 0.0)) / 100.0
    ce_boss = mech.effective_crit_expectation(p_crit_sa, hit_ch_boss, cdb_sa, inevitable=False, accuracy_check=True)
    ce_clear = mech.effective_crit_expectation(p_crit_sa, hit_ch_clear, cdb_sa, inevitable=False, accuracy_check=True)
    ce_ee_boss = mech.effective_crit_expectation(p_crit, hit_ch_boss, cdb, inevitable=False, accuracy_check=True)
    ce_ee_clear = mech.effective_crit_expectation(p_crit, hit_ch_clear, cdb, inevitable=False, accuracy_check=True)

    max_dark = 30 + int(agg["max_darkness"]) + round(g.get("max_darkness", 0.0))
    shades_lim = 3 + int(agg["shade_limit"]) + (1 if has_over2 else 0)

    # Boss Chaos Resistance & Campaign Curse/Mark modifiers (applied cleanly in boss timeline!)
    mon_chaos_res_boss = 0.0
    mon_chaos_res_clear = 0.0
    ew_boss_res_pen = 0.0
    ew_apply_delay_s = 0.0
    ew_dur_s = 0.0
    despair_boss_res_pen = 0.0
    debuff_cast_cost = 0.0
    debuff_cast_dt = 0.0
    debuff_recast_s = 8.0
    if eff_debuff == "elemental_weakness":
        _ew_lv = max(7, min(15, sa_lv))
        _ew_m, _ew_dur, _ew_pen, _ = ELEMENTAL_WEAKNESS_LEVEL_TABLE[_ew_lv]
        ew_boss_res_pen = _ew_pen * CURSE_RARITY_MULT["unique"]
        ew_apply_delay_s = ELEMENTAL_WEAKNESS_APPLY_DELAY_S
        ew_dur_s = float(_ew_dur)
        debuff_cast_cost = max(
            1.0,
            _pob2_staged_mana_cost(
                _ew_m,
                1.0,
                inc_pct=agg["mana_cost_inc"],
                more_cost_mult=(0.60 if stage_num >= 4 else 0.70),
                cost_eff_pct=cost_eff_tot,
            ),
        )
        debuff_cast_dt = 0.70 / max(0.2, 1.0 + (agg["cast_speed"] + agg["skill_speed"]) / 100.0)
        debuff_recast_s = max(6.0, _ew_dur * 0.90)
    elif eff_debuff == "despair":
        _dp_lv = max(9, min(15, sa_lv))
        _dp_m, _dp_dur, _dp_pen, _ = DESPAIR_LEVEL_TABLE[_dp_lv]
        despair_boss_res_pen = _dp_pen * CURSE_RARITY_MULT["unique"]
        debuff_cast_cost = max(
            1.0,
            _pob2_staged_mana_cost(
                _dp_m,
                1.0,
                inc_pct=agg["mana_cost_inc"],
                more_cost_mult=(0.60 if stage_num >= 4 else 0.70),
                cost_eff_pct=cost_eff_tot,
            ),
        )
        debuff_cast_dt = 0.70 / max(0.2, 1.0 + (agg["cast_speed"] + agg["skill_speed"]) / 100.0)
        debuff_recast_s = max(6.0, _dp_dur * 0.90)
    elif eff_debuff == "freezing_mark":
        _fm_lv = max(7, min(15, sa_lv))
        debuff_cast_cost = max(
            1.0,
            _pob2_staged_mana_cost(
                _CAMP_FREEZING_MARK_MANA.get(_fm_lv, 46.0),
                1.0,
                inc_pct=agg["mana_cost_inc"],
                more_cost_mult=(0.60 if stage_num >= 4 else 0.70),
                cost_eff_pct=cost_eff_tot,
            ),
        )
        debuff_cast_dt = 0.50 / max(0.2, 1.0 + (agg["cast_speed"] + agg["skill_speed"]) / 100.0)
        debuff_recast_s = 8.0
    elif eff_debuff == "snipers_mark":
        _sm_lv = max(7, min(15, sa_lv))
        debuff_cast_cost = max(
            1.0,
            _pob2_staged_mana_cost(
                _CAMP_SNIPERS_MARK_MANA.get(_sm_lv, 46.0),
                1.0,
                inc_pct=agg["mana_cost_inc"],
                more_cost_mult=(0.60 if stage_num >= 4 else 0.70),
                cost_eff_pct=cost_eff_tot,
            ),
        )
        debuff_cast_dt = 0.50 / max(0.2, 1.0 + (agg["cast_speed"] + agg["skill_speed"]) / 100.0)
        debuff_recast_s = 6.5

    # Boss effective Ele Res (with Elemental Weakness active after 1.5s delay; uncursed mon_res_boss otherwise)
    # & Chaos Res (with Despair) & Armour (with Mail Breaker)
    mon_res_boss_cursed = mon_res_boss - ew_boss_res_pen
    mon_res_boss_eff = mon_res_boss_cursed
    mon_chaos_res_boss_eff = mon_chaos_res_boss - despair_boss_res_pen
    mon_ar_boss_eff = max(0.0, mon_ar - ambush_ar_break)
    # Sniper's Mark: expected crit multi amortized across strikes during 6.5s CD
    _sm_extra_cm = (
        (_CAMP_SNIPERS_MARK_CRIT_MULTI.get(max(7, min(15, sa_lv)), 50.0) / max(1.0, aps_boss * 6.5))
        if eff_debuff == "snipers_mark"
        else 0.0
    )
    # Chayula Waking Dream (+Lucid Dreaming 1.5x remnant effect) & Shared Teachings (+20% Extra Chaos)
    camp_chayula_extra_chaos = (0.14 * (1.50 if use_chayula_lucid else 1.0) if use_chayula_waking else 0.0) + (
        0.20 if use_chayula_shared else 0.0
    )
    # Campaign Freezing Mark extra Cold when active on boss
    # Priority-1 `Elemental_Focus.txt:59-60` + `Freezing_Mark.txt`: Freezing Mark only activates its +15% Extra Cold
    # buff when the Marked target is Frozen. When Shadow Assault has Elemental Focus ("cannot inflict Elemental
    # Ailments") and no other active boss skill can Freeze, Freezing Mark cannot proc -> 0.0 extra Cold!
    _camp_can_freeze_boss = (not has_ele_focus) or bool(use_ee)
    camp_fm_extra_cold = 0.15 if (eff_debuff == "freezing_mark" and _camp_can_freeze_boss) else 0.0

    # Split timeline dispatch: stat-only new mechanics (Jagged Edge, Elemental Conflux, Cloak of Darkness,
    # Mail Breaker, Brutality/Heft/Execute III/Lightning Attunement/Ancestral Crescendo/Martial Adept/Master)
    # run on the blazing-fast C++ campaign timelines; only timeline-event mechanics route to Python!
    _camp_needs_py_boss = bool(
        has_se
        or (
            eff_clear_mode == "whirling_blades"
            and (eff_herald == "chayula" or ("34817" in eff_asc_set) or has_bv or has_eclipse)
        )
    )
    _camp_needs_py_pack = bool(eff_clear_mode == "whirling_blades" or eff_herald == "blood")

    _single_hit_cache: dict[tuple[object, ...], tuple[float, float, float, float]] = {}
    _pipe_cache: dict[tuple[bool, bool, bool, bool], mech.DamagePipelineResult] = {}

    def _compute_single_hit(
        *,
        ad_mult: float,
        is_ambush: bool,
        is_player: bool,
        unb_on: bool,
        whisp_on: bool,
        dark_stacks: int,
        hit_ch: float,
        ce: mech.CritExpectation,
        mon_res: float,
        target_ar: float,
        apply_cc: bool = True,
        ice_bite_on: bool = False,
        apply_exec_boss: bool = False,
        cold_rolls_out: dict[str, float] | None = None,
    ) -> tuple[float, float, float, float]:
        """Return (total_hit_dmg, landed_phys_hit, landed_cold_hit, landed_light_hit)."""
        eff_dark = min(max_dark, max(0, dark_stacks)) if is_ambush else 0
        eff_whisp = bool(is_player and whisp_on)
        eff_ib = bool(has_ib2 and ice_bite_on)
        eff_unb = bool(unb_on)
        ck = (
            ad_mult,
            is_ambush,
            is_player,
            eff_unb,
            eff_whisp,
            eff_dark,
            hit_ch,
            id(ce),
            mon_res,
            target_ar,
            apply_cc,
            eff_ib,
            apply_exec_boss,
        )
        cached = _single_hit_cache.get(ck) if cold_rolls_out is None else None
        if cached is not None:
            return cached
        spectral = not is_player and bool(agg.get("spectral_shades"))
        pk = (bool(is_player and is_ambush and has_lunaris), eff_whisp, eff_ib, spectral)
        pipe = _pipe_cache.get(pk)
        if pipe is None:
            b_min = dict(base_min)
            b_max = dict(base_max)
            if has_heft:
                b_max["physical"] = b_max["physical"] * 1.30
            # Priority-1 `Daggers.txt:40-45`, `Lunaris_Boosted.txt:49-56` (Moon Dagger):
            # Lunaris Boosted player Ambush Strikes convert 100% Physical to Cold (+100% increased Freeze Buildup); NEVER Shades!
            conv_map = {"physical": {"cold": 1.0}} if pk[0] else None
            # Ice Bite II (`Ice_Bite_II.txt:65-89, 127-135`): conditional 30% Extra Cold ONLY while Ice Bite buff is active
            # (6.0s on non-Unique freeze, 9.0s = +50% more duration on Unique freeze; NEVER unconditional!).
            gfa_c = {
                "physical": (0.30 if has_brut2 else (0.25 if has_brut1 else 0.0)),
                "cold": (
                    agg["extra_cold"] / 100.0
                    + (0.25 if has_cold_att else 0.0)
                    + (0.30 if eff_ib else 0.0)
                    + (camp_fm_extra_cold if apply_exec_boss else 0.0)
                ),
                "lightning": agg["extra_light"] / 100.0 + (0.25 if has_light_att else 0.0),
                "fire": agg["extra_fire"] / 100.0,
                "chaos": (
                    agg["extra_chaos"] / 100.0
                    + camp_chayula_extra_chaos
                    + (0.20 if has_chaos_att else 0.0)
                    + ((whisp_extra_ch / 100.0) if eff_whisp else 0.0)
                ),
            }
            if has_embitter:
                gfa_c = {
                    "physical": gfa_c["physical"],
                    "cold": gfa_c["cold"] + gfa_c["lightning"] + gfa_c["fire"] + gfa_c["chaos"],
                    "lightning": 0.0,
                    "fire": 0.0,
                    "chaos": 0.0,
                }
            pipe = mech.resolve_damage_pipeline(
                b_min,
                b_max,
                skill_conv=conv_map,
                global_conv={"physical": {"chaos": 1.0}} if spectral else None,
                gain_from_all=gfa_c,
                round_endpoints=False,
            )
            _pipe_cache[pk] = pipe
        dark_m = (1.0 + 0.02 * min(max_dark, max(0, dark_stacks)) * gb_dark_pot) if is_ambush else 1.0
        # PoE2 1.0 Unbound Avatar (`Unbound_Avatar.txt:284-287`): 50% more Elemental Damage while Unbound!
        unb_m = 1.50 if unb_on else 1.0
        conc_m = 1.30 if has_conc_area else 1.0
        exec_m = exec2_boss_ttk_mult if apply_exec_boss else 1.0
        cc_m = (cc_more if apply_cc else 1.0) * conc_m * exec_m
        p_c = ce.effective_crit_chance
        nc_w = max(0.0, 1.0 - p_c)
        cr_w = max(0.0, p_c)
        cr_m = 1.0 + cdb_sa + (_sm_extra_cm / 100.0 if apply_exec_boss else 0.0)
        chaos_res_t = mon_chaos_res_boss_eff if apply_exec_boss else mon_chaos_res_clear
        chaos_mit = 1.0 - chaos_res_t

        # mods_json/Emerald.json, Slaying: increased hit damage against rare/unique enemies.
        hit_inc = inc_atk + (agg["inc_hit_boss"] if apply_exec_boss else 0.0)
        # Shade Damage (tree-1.0.0.json:145027-145081) is increased,
        # additive with other applicable increases (CalcOffence.lua:206-209).
        if not is_player:
            hit_inc += agg.get("shade_dmg_inc", 0.0)
        tot = p_land = c_land = l_land = 0.0
        for dt_k in mech.DAMAGE_TYPES:
            lo = pipe.post_conversion_min[dt_k] + pipe.gained_min[dt_k]
            hi = pipe.post_conversion_max[dt_k] + pipe.gained_max[dt_k]
            if lo <= 0.0 and hi <= 0.0:
                continue
            # Lucky Ambush (`Engraved Knife`): E[max(U1, U2)] = lo + 2/3 * (hi - lo) on Ambush hits!
            avg_v = (lo + (2.0 / 3.0) * (hi - lo)) if (is_ambush and has_lucky_amb) else (0.5 * (lo + hi))
            if dt_k == "physical":
                inc_t = max(0.0, 1.0 + (hit_inc + agg["inc_phys"]) / 100.0)
                d_nc = avg_v * inc_t * ad_mult * cc_m * phys_more * dark_m
                d_cr = d_nc * cr_m
                rm_nc = 1.0 - mech.enemy_armour_reduction(target_ar, max(1.0, d_nc))
                rm_cr = 1.0 - mech.enemy_armour_reduction(target_ar, max(1.0, d_cr))
                dmg = hit_ch * (nc_w * d_nc * rm_nc + cr_w * d_cr * rm_cr)
                p_land += dmg
            elif dt_k == "chaos":
                if chaos_more_sa <= 0.0:
                    continue
                inc_t = max(0.0, 1.0 + (hit_inc + agg["inc_chaos"]) / 100.0)
                d_nc = avg_v * inc_t * ad_mult * cc_m * chaos_more_sa * dark_m
                dmg = hit_ch * d_nc * (nc_w + cr_w * cr_m) * chaos_mit
            else:
                if ele_more_base <= 0.0:
                    continue
                el_key = {"cold": "inc_cold", "fire": "inc_fire", "lightning": "inc_light"}[dt_k]
                her_el_bonus = {"cold": camp_hoi_cold, "fire": camp_hoa_fire, "lightning": camp_hot_light}[dt_k]
                inc_t = max(0.0, 1.0 + (hit_inc + agg["inc_ele"] + agg[el_key] + her_el_bonus) / 100.0)
                ca_pen = (0.50 if (has_cold_att and dt_k in ("fire", "lightning")) else 1.0) * (
                    0.50 if (has_light_att and dt_k in ("cold", "fire")) else 1.0
                )
                d_nc = avg_v * inc_t * ad_mult * cc_m * ele_more_base * unb_m * ca_pen * dark_m
                d_cr = d_nc * cr_m
                rm_nc = 1.0 - mech.effective_penetration_res(mon_res, agg.get("pen_ele", 0.0) / 100.0)
                res_cr = 0.0 if (use_sunder and mon_res > 0.0) else mon_res
                rm_cr = 1.0 - mech.effective_penetration_res(res_cr, agg.get("pen_ele", 0.0) / 100.0)
                dmg = hit_ch * (nc_w * d_nc * rm_nc + cr_w * d_cr * rm_cr)
                if dt_k == "cold":
                    c_land += dmg
                    if cold_rolls_out is not None and avg_v > 0:
                        cold_rolls_out.update(
                            {
                                f"{kind}_{roll}": value * endpoint / avg_v
                                for kind, value in (("noncrit", d_nc * rm_nc), ("crit", d_cr * rm_cr))
                                for roll, endpoint in (("min", lo), ("mean", avg_v), ("max", hi))
                            }
                        )
                elif dt_k == "lightning":
                    l_land += dmg
            tot += dmg
        res_h = (tot, p_land, c_land, l_land)
        _single_hit_cache[ck] = res_h
        return res_h

    # Elemental_Expression.txt:70-81, 172-270. All three attacks convert
    # physical damage to elemental, so both linked multipliers apply to it.
    ee_ad = 0.0
    if use_ee:
        fire, cold, lightning = v10.EE_AD[sa_lv]
        ee_ad = (fire * tot_str + cold * tot_int + lightning * tot_dex) / max(1, tot_str + tot_int + tot_dex)
        if "Elemental Armament II" in ee_links:  # Elemental_Armament_II.txt:14
            ee_ad *= 1.25
        if "Elemental Focus" in ee_links:  # Elemental_Focus.txt:55-60
            ee_ad *= 1.25

    def _compute_ee_hit(
        *, boss: bool = False, unb_on: bool, hit_ch: float, ce: mech.CritExpectation, mon_res: float
    ) -> float:
        if not use_ee:
            return 0.0
        # Average of Fiery/Icy/Arcing (100% Phys -> Ele + flat added ele, scaled by EleArm2 when stage >= 2)
        avg_p = 0.5 * (base_min["physical"] + base_max["physical"])
        avg_e = 0.5 * (
            base_min["cold"]
            + base_max["cold"]
            + base_min["fire"]
            + base_max["fire"]
            + base_min["lightning"]
            + base_max["lightning"]
        )
        inc_e = max(
            0.0,
            1.0
            + (
                agg["inc_attack"]
                + agg["inc_ele"]
                + camp_inc_generic
                + camp_inc_while_herald
                + (agg["inc_hit_boss"] if boss else 0.0)
                + (camp_hoi_cold + camp_hoa_fire + camp_hot_light) / 3.0
            )
            / 100.0,
        )
        d_nc = (avg_p + avg_e) * inc_e * ee_ad * (1.50 if unb_on else 1.0)
        rm_nc = 1.0 - mech.effective_penetration_res(mon_res, agg.get("pen_ele", 0.0) / 100.0)
        rm_cr = 1.0 - mech.effective_penetration_res(0.0 if use_sunder else mon_res, agg.get("pen_ele", 0.0) / 100.0)
        p_c = ce.effective_crit_chance
        return hit_ch * ((1.0 - p_c) * d_nc * rm_nc + p_c * d_nc * (1.0 + cdb) * rm_cr)

    # Mana regen & Leech & Flask rates
    cl_mreg_add = 25.0 if eff_cl == 1 else (40.0 if eff_cl == 2 else 0.0)
    mreg_base_pct = g.get("mana_regen_pct", 0.0) + float(cfg["camp_mreg"]) + cl_mreg_add + agg["mana_regen_pct"]
    mreg_not_low_pct = agg.get("mreg_not_low_mana", 0.0)
    mreg_full_s = (
        float(mana)
        * (mech.BASE_MANA_REGEN_PCT_PER_S / 100.0)
        * max(0.1, 1.0 + (mreg_base_pct + mreg_not_low_pct) / 100.0)
    )
    mreg_low_s = float(mana) * (mech.BASE_MANA_REGEN_PCT_PER_S / 100.0) * max(0.1, 1.0 + mreg_base_pct / 100.0)
    leech_frac = (g.get("mana_leech_phys_pct", 0.0) + agg.get("mana_leech_pct", 0.0)) / 100.0
    leech_amt_m = 1.0 + agg.get("inc_mana_leeched", 0.0) / 100.0
    flask_rec_m = 1.0 + (g.get("flask_mana_rec_inc", 0.0) + agg.get("flask_mana_rec_inc", 0.0)) / 100.0
    flask_dur_s = float(flask_meta["duration_s"])
    flask_mps = (float(flask_meta["mana_amount"]) * flask_rec_m) / max(0.5, flask_dur_s)
    flask_max_uses = int(flask_meta["charges_max"]) // int(flask_meta["charges_used"])  # 7 uses!

    # 7. Event-driven BOSS Timeline (T = 60.0s finite 7 Mana Flask uses for sustain qualification; 25.0s burst retained as diagnostic!)
    # Priority-1 parity with endgame:
    # - Empty start by default (`dark_cur=0`, `glory_cur=0`, `unb_fury=0`); separate prebuilt-100-Glory diagnostic retained.
    # - Actual Darkness expenditure on Shroud Ambush (`Ambushing.txt:15`); Eclipse requires 100 earned Glory (`Eclipse.txt:17`)
    #   with stepped drain & paused Shade durations (`Eclipse.txt:20-23`).
    # - Actual cast/use times: Whispers 0.80s (`Whispers_of_the_Damned.txt:15`), Eclipse 0.75s (`Eclipse.txt:13`), Shroud 80% AS.
    # - Exact Shade lifecycle (`Shadow_Assault.txt:16-19,40-43`): every Final Strike spawns a new Shade (capped at `shades_lim`,
    #   6.0s duration, paused during Eclipse) and causes all ready Shades to dash with BOTH weapons (`2 * n_shades_act` hits)!
    boss_T_bench = 60.0
    boss_T_durable = 120.0
    burst_T = 25.0
    dt_boss_final = 1.0 / aps_boss
    dt_boss_nonfinal = 1.0 / aps_boss_nonfinal
    camp_frz_mult = 1.0 + agg.get("freeze_buildup_inc", 0.0) / 100.0
    mon_unique_lv = mech.monster_stats(lv, "pob2_map_boss")
    camp_sa_flags = sc.HitSourceFlags(
        can_chill=not has_ele_focus,
        can_freeze=not has_ele_focus,
        can_shock=not has_ele_focus,
        can_ignite=not has_ele_focus,
        can_grant_unbound_fury=True,
        is_player=True,
        source_skill="shadow_assault",
    )

    def _camp_leech(instances, now, total, physical, chance):
        # Equal simultaneous hits produce one effective instance. Apply the
        # 40k cap to the landed hit before taking its physical share.
        if leech_frac > 0 and physical > 0 and chance > 0:
            amount = mech.leech_hit_amount(total / chance, physical / chance, leech_frac, leech_amt_m, lv)
            if amount > 0:
                instances.append((now + 1.0, amount * chance))

    def _adv_mana(
        cur_t: float,
        dt: float,
        m_c: float,
        f_end: float,
        f_uses: int,
        l_insts: list[tuple[float, float]],
        max_flask_uses: int | None,
    ) -> tuple[float, float, int, float, float]:
        """Advance mana ledger by dt seconds with dynamic low-mana regen, active leech instances, and Mana Flask."""
        if dt <= 0.0:
            return m_c, f_end, f_uses, 0.0, 0.0
        if m_c < 0.70 * mana and cur_t >= f_end and (max_flask_uses is None or f_uses < max_flask_uses):
            f_end = cur_t + flask_dur_s
            f_uses += 1
        fl_dt = max(0.0, min(cur_t + dt, f_end) - cur_t)
        reg_r = mreg_full_s if m_c > 0.35 * mana else mreg_low_s
        l_gain = (
            sc.advance_mana_leech(l_insts, cur_t, cur_t + dt, mana - m_c, reg_r, f_end, flask_mps) if l_insts else 0.0
        )
        rec_gain = reg_r * dt + flask_mps * fl_dt + l_gain
        m_new = min(float(mana), m_c + rec_gain)
        return m_new, f_end, f_uses, rec_gain, l_gain

    # Precompute campaign Herald of Chayula (14.0% base crit!), Whirling Blades, Blade Vortex, Ethereal Knives, Shadow Extraction!
    ho_chayula_active = (eff_herald == "chayula") or ("34817" in eff_asc_set)
    _camp_her_sups_pre = set(camp_herald_sups)
    hoc_decay_per_hit = 0.0
    camp_hoc_dmg_per_decay = 0.0
    camp_hoc_dmg_per_decay_boss = 0.0
    if ho_chayula_active:
        _hoc_lv_base = gm.max_legal_gem_lv("Herald of Chayula", lv, tot_str, tot_dex, tot_int, cap_override=20)
        hoc_lv_c = min(25, _hoc_lv_base + (1 if "Chaos Mastery" in _camp_her_sups_pre else 0))
        hoc_decay_per_hit = HERALD_OF_CHAYULA_DECAY_TABLE[max(1, min(25, hoc_lv_c))] * (
            1.0 + agg.get("inc_decay", 0.0) / 100.0
        )
        _hoc_inc_c = max(
            0.0,
            1.0
            + (
                agg["inc_attack"]
                + agg["inc_area"]
                + agg["herald_inc_dmg"]
                + agg.get("inc_generic_dmg", 0.0)
                + agg.get("inc_chaos", 0.0)
            )
            / 100.0,
        )
        # Priority-1 `Skills/other.lua:27599` (live PoB2 v0.26.0 verified): 14.0% base crit (NOT 7.0%!)
        _hoc_crit_c = min(
            1.0,
            ((HERALD_OF_CHAYULA_EXPLOSION_BASE_CRIT + agg.get("herald_crit_chance", 0.0)) / 100.0)
            * max(0.0, 1.0 + agg.get("crit_chance_inc", 0.0) / 100.0),
        )
        _hoc_cm_c = 1.0 + _hoc_crit_c * max(0.0, (100.0 + agg.get("crit_multi", 0.0)) / 100.0)
        _hoc_sup_more = (1.20 if "Chaos Attunement" in _camp_her_sups_pre else 1.0) * archon_pc_more
        _hoc_exec_boss = (1.0 / (0.65 + 0.35 / 1.50)) if "Execute II" in _camp_her_sups_pre else 1.0
        camp_hoc_dmg_per_decay = _hoc_inc_c * _hoc_cm_c * _hoc_sup_more * (1.0 - mon_chaos_res_clear)
        camp_hoc_dmg_per_decay_boss = (
            _hoc_inc_c * _hoc_cm_c * _hoc_sup_more * _hoc_exec_boss * (1.0 - mon_chaos_res_boss_eff)
        )

    # Isolated per-skill hit calculator for Whirling Blades, Blade Vortex, Ethereal Knives, and Shadow Extraction.
    # Uses ONLY the target skill's own socketed supports (NEVER leaks Shadow Assault's Heft/Attunements/Execute/etc.!).
    def _compute_camp_skill_hit(
        ad_mult: float,
        skill_sups: set[str],
        *,
        is_melee: bool,
        is_boss: bool,
        mon_res: float,
        target_ar: float,
        hit_ch: float,
        ce: mech.CritExpectation,
        is_player: bool = True,
    ) -> tuple[float, float]:
        """Return ``(mitigated_total_hit_dmg, pre_mit_phys_hit_dmg)`` using strictly ``skill_sups``."""
        s_heft = "Heft" in skill_sups
        s_brut1 = "Brutality I" in skill_sups
        s_brut2 = "Brutality II" in skill_sups
        s_pure_brut = "Pure Brutality" in skill_sups
        s_cold_att = "Cold Attunement" in skill_sups
        s_light_att = "Lightning Attunement" in skill_sups
        s_chaos_att = "Chaos Attunement" in skill_sups
        s_embitter = "Embitter" in skill_sups
        s_ea1 = "Elemental Armament I" in skill_sups
        s_ea2 = "Elemental Armament II" in skill_sups
        s_ele_focus = "Elemental Focus" in skill_sups
        s_heavy = "Heavy Swing" in skill_sups
        s_cc1 = "Close Combat I" in skill_sups and is_melee
        s_cc2 = "Close Combat II" in skill_sups and is_melee
        s_exec2 = "Execute II" in skill_sups and is_boss
        s_exec3 = "Execute III" in skill_sups and is_boss

        b_min_s = dict(base_min)
        b_max_s = dict(base_max)
        if s_heft:
            b_max_s["physical"] = b_max_s["physical"] * 1.30
        gfa_s = {
            "physical": (0.30 if s_brut2 else (0.25 if s_brut1 else 0.0)),
            "cold": (
                agg["extra_cold"] / 100.0 + (0.25 if s_cold_att else 0.0) + (camp_fm_extra_cold if is_boss else 0.0)
            ),
            "lightning": agg["extra_light"] / 100.0 + (0.25 if s_light_att else 0.0),
            "fire": agg["extra_fire"] / 100.0,
            "chaos": agg["extra_chaos"] / 100.0 + camp_chayula_extra_chaos + (0.20 if s_chaos_att else 0.0),
        }
        if s_embitter:
            gfa_s = {
                "physical": gfa_s["physical"],
                "cold": gfa_s["cold"] + gfa_s["lightning"] + gfa_s["fire"] + gfa_s["chaos"],
                "lightning": 0.0,
                "fire": 0.0,
                "chaos": 0.0,
            }
        spectral_s = (not is_player) and bool(agg.get("spectral_shades"))
        s_pipe = mech.resolve_damage_pipeline(
            b_min_s,
            b_max_s,
            global_conv={"physical": {"chaos": 1.0}} if spectral_s else None,
            gain_from_all=gfa_s,
            round_endpoints=False,
        )
        s_ele_more = (
            (1.25 if s_ea2 else (1.20 if s_ea1 else 1.0))
            * (1.25 if s_ele_focus else 1.0)
            * ec_ele_more
            * (0.50 if (s_brut1 or s_brut2) else 1.0)
            * (0.0 if s_pure_brut else 1.0)
        )
        s_phys_more = (1.35 if s_heavy else 1.0) * (1.30 if s_pure_brut else 1.0) * archon_pc_more
        s_chaos_more = (0.0 if s_pure_brut else 1.0) * archon_pc_more
        s_cc_m = (
            (1.25 if s_cc2 else (1.20 if s_cc1 else 1.0))
            * (ma_finisher_more if is_melee else 1.0)
            * ((1.0 / (0.65 + 0.35 / 1.50)) if s_exec2 else ((1.0 / (0.65 + 0.35 / 1.30)) if s_exec3 else 1.0))
        )
        hit_inc_s = (
            agg["inc_attack"]
            + (agg["inc_melee"] if is_melee else 0.0)
            + agg["inc_dagger"]
            + agg["inc_area"]
            + camp_inc_generic
            + camp_inc_while_herald
            + camp_ki_inc
            + (agg["inc_hit_boss"] if is_boss else 0.0)
            + (0.0 if is_player else agg.get("shade_dmg_inc", 0.0))
        )
        p_c_s = ce.effective_crit_chance
        nc_w_s = max(0.0, 1.0 - p_c_s)
        cr_w_s = max(0.0, p_c_s)
        cr_m_s = 1.0 + cdb + (_sm_extra_cm / 100.0 if is_boss else 0.0)
        chaos_mit_s = 1.0 - (mon_chaos_res_boss_eff if is_boss else mon_chaos_res_clear)
        tot_s = 0.0
        pre_mit_phys_s = 0.0
        for dt_k in mech.DAMAGE_TYPES:
            lo = s_pipe.post_conversion_min[dt_k] + s_pipe.gained_min[dt_k]
            hi = s_pipe.post_conversion_max[dt_k] + s_pipe.gained_max[dt_k]
            if lo <= 0.0 and hi <= 0.0:
                continue
            avg_v = 0.5 * (lo + hi)
            if dt_k == "physical":
                inc_t = max(0.0, 1.0 + (hit_inc_s + agg["inc_phys"]) / 100.0)
                d_nc = avg_v * inc_t * ad_mult * s_cc_m * s_phys_more
                d_cr = d_nc * cr_m_s
                pre_mit_phys_s += hit_ch * (nc_w_s * d_nc + cr_w_s * d_cr)
                rm_nc = 1.0 - mech.enemy_armour_reduction(target_ar, max(1.0, d_nc))
                rm_cr = 1.0 - mech.enemy_armour_reduction(target_ar, max(1.0, d_cr))
                tot_s += hit_ch * (nc_w_s * d_nc * rm_nc + cr_w_s * d_cr * rm_cr)
            elif dt_k == "chaos":
                if s_chaos_more <= 0.0:
                    continue
                inc_t = max(0.0, 1.0 + (hit_inc_s + agg["inc_chaos"]) / 100.0)
                d_nc = avg_v * inc_t * ad_mult * s_cc_m * s_chaos_more
                tot_s += hit_ch * d_nc * (nc_w_s + cr_w_s * cr_m_s) * chaos_mit_s
            else:
                if s_ele_more <= 0.0:
                    continue
                el_key = {"cold": "inc_cold", "fire": "inc_fire", "lightning": "inc_light"}[dt_k]
                her_el_bonus = {"cold": camp_hoi_cold, "fire": camp_hoa_fire, "lightning": camp_hot_light}[dt_k]
                inc_t = max(0.0, 1.0 + (hit_inc_s + agg["inc_ele"] + agg[el_key] + her_el_bonus) / 100.0)
                ca_pen = (0.50 if (s_cold_att and dt_k in ("fire", "lightning")) else 1.0) * (
                    0.50 if (s_light_att and dt_k in ("cold", "fire")) else 1.0
                )
                d_nc = avg_v * inc_t * ad_mult * s_cc_m * s_ele_more * ca_pen
                d_cr = d_nc * cr_m_s
                rm_nc = 1.0 - mech.effective_penetration_res(mon_res, agg.get("pen_ele", 0.0) / 100.0)
                res_cr = 0.0 if (use_sunder and mon_res > 0.0) else mon_res
                rm_cr = 1.0 - mech.effective_penetration_res(res_cr, agg.get("pen_ele", 0.0) / 100.0)
                tot_s += hit_ch * (nc_w_s * d_nc * rm_nc + cr_w_s * d_cr * rm_cr)
        return tot_s, pre_mit_phys_s

    # Precompute campaign Whirling Blades, Blade Vortex, Ethereal Knives, Shadow Extraction hit & cost parameters
    _camp_skill_sups_map = {sk_n: set(sk_s) for sk_n, sk_s, _, _ in bar_cfg["skill_entries"]}
    wb_cost_c = 0.0
    wb_dt_boss_c = 0.70
    wb_dt_clear_c = 0.70
    wb_hit_boss_c = 0.0
    wb_hit_clear_c = 0.0
    wb_n_proj_base = int(20 * 1.35)
    wb_has_fork_c = False
    if eff_clear_mode == "whirling_blades":
        _wb_sups = _camp_skill_sups_map.get("Whirling Blades", set())
        wb_has_fork_c = "Fork" in _wb_sups
        _wb_lv = max(7, min(15, sa_lv))
        _wb_cost_m = (
            (1.10 if wb_has_fork_c else 1.0)
            * (1.20 if "Chaos Attunement" in _wb_sups else 1.0)
            * (1.20 if "Elemental Armament II" in _wb_sups else 1.0)
        )
        _wb_eff_m = 0.60 if "Efficiency II" in _wb_sups else (0.70 if "Efficiency I" in _wb_sups else 1.0)
        wb_cost_c = max(
            1.0,
            _pob2_staged_mana_cost(
                WHIRLING_BLADES_MANA_TABLE[_wb_lv],
                _wb_cost_m,
                inc_pct=agg["mana_cost_inc"],
                more_cost_mult=_wb_eff_m,
                cost_eff_pct=cost_eff_tot,
            ),
        )
        _wb_rap = 20.0 if "Rapid Attacks II" in _wb_sups else (15.0 if "Rapid Attacks I" in _wb_sups else 0.0)
        wb_dt_boss_c = (1.0 / max(0.5, float(g_raw["weapon_aps"])) + 0.60) / max(
            0.2, 1.0 + (as_inc_base_clear + agg["attack_speed_boss"] + _wb_rap) / 100.0
        )
        wb_dt_clear_c = (1.0 / max(0.5, float(g_raw["weapon_aps"])) + 0.60) / max(
            0.2, 1.0 + (as_inc_base_clear + _wb_rap) / 100.0
        )
        _wb_ad = WHIRLING_BLADES_AD_TABLE[_wb_lv]
        wb_hit_boss_c = _compute_camp_skill_hit(
            _wb_ad,
            _wb_sups,
            is_melee=False,
            is_boss=True,
            mon_res=mon_res_boss_eff,
            target_ar=mon_ar_boss_eff,
            hit_ch=hit_ch_boss,
            ce=ce_ee_boss,
        )[0]
        wb_hit_clear_c = _compute_camp_skill_hit(
            _wb_ad,
            _wb_sups,
            is_melee=False,
            is_boss=False,
            mon_res=mon_res_clear,
            target_ar=mon_ar * 0.75,
            hit_ch=hit_ch_clear,
            ce=ce_ee_clear,
        )[0]

    bv_cost_s_c = 0.0
    bv_hit_boss_c = 0.0
    bv_hit_boss_c_ew = 0.0
    bv_hit_clear_c = 0.0
    bv_blades_per_s = 0.0
    bv_max_hits_boss = 6.0
    bv_impales_per_blade = 1 + extra_impale_extract
    if has_bv:
        _bv_sups = _camp_skill_sups_map.get("Blade Vortex", set())
        _bv_lv = max(11, min(15, sa_lv))
        _bv_cost_m = (
            (1.10 if "Excision" in _bv_sups else 1.0)
            * (1.20 if "Chaos Attunement" in _bv_sups else 1.0)
            * (1.20 if "Elemental Armament II" in _bv_sups else 1.0)
        )
        _bv_eff_m = 0.60 if "Efficiency II" in _bv_sups else (0.70 if "Efficiency I" in _bv_sups else 1.0)
        _bv_rap = 20.0 if "Rapid Attacks II" in _bv_sups else (15.0 if "Rapid Attacks I" in _bv_sups else 0.0)
        # Per GGPK `act_int.lua:24490,24498` (`active_skill_attack_speed_+%_final_while_dual_wielding = 30`,
        # `attack_speed_modifiers_apply_to_over_time_cost`), Attack Speed modifiers scale both extraction speed & Mana/sec.
        _bv_as_mult_c = 1.30 * max(0.2, 1.0 + (as_inc_base_clear + _bv_rap) / 100.0)
        bv_cost_s_c = max(
            1.0,
            _pob2_staged_mana_cost(
                BLADE_VORTEX_MANA_S_TABLE[_bv_lv],
                _bv_cost_m,
                inc_pct=agg["mana_cost_inc"],
                more_cost_mult=_bv_eff_m,
                cost_eff_pct=cost_eff_tot,
            )
            * _bv_as_mult_c,
        )
        bv_blades_per_s = float(g_raw["weapon_aps"]) * 2.0 * _bv_as_mult_c
        bv_max_hits_boss = BLADE_VORTEX_MAX_HITS_TABLE[_bv_lv]
        _bv_extra_imp = (1 if "Excision" in _bv_sups else 0) + extra_impale_extract
        bv_impales_per_blade = 1 + _bv_extra_imp
        _bv_imp_more = 1.0 + float(_bv_extra_imp)  # +100% more blade damage per extra Impale extracted!
        _bv_special_more = (1.50 if has_ek else 1.0) * (1.35 if has_electrified_impales else 1.0)
        _bv_ad = BLADE_VORTEX_AD_TABLE[_bv_lv] * _bv_imp_more * _bv_special_more
        bv_hit_boss_c = _compute_camp_skill_hit(
            _bv_ad,
            _bv_sups,
            is_melee=False,
            is_boss=True,
            mon_res=mon_res_boss,
            target_ar=mon_ar_boss_eff,
            hit_ch=hit_ch_boss,
            ce=ce_ee_boss,
        )[0]
        bv_hit_boss_c_ew = (
            _compute_camp_skill_hit(
                _bv_ad,
                _bv_sups,
                is_melee=False,
                is_boss=True,
                mon_res=mon_res_boss_cursed,
                target_ar=mon_ar_boss_eff,
                hit_ch=hit_ch_boss,
                ce=ce_ee_boss,
            )[0]
            if eff_debuff == "elemental_weakness"
            else bv_hit_boss_c
        )
        bv_hit_clear_c = _compute_camp_skill_hit(
            _bv_ad,
            _bv_sups,
            is_melee=False,
            is_boss=False,
            mon_res=mon_res_clear,
            target_ar=mon_ar * 0.75,
            hit_ch=hit_ch_clear,
            ce=ce_ee_clear,
        )[0]

    ek_cost_c = 0.0
    ek_dt_boss_c = 0.65
    ek_spec_impale_extract_dmg_boss = 0.0
    ek_impales_per_cast = 0
    if has_ek:
        _ek_sups = _camp_skill_sups_map.get("Ethereal Knives", set())
        _ek_lv = max(1, min(15, sa_lv))
        _ek_eff_m = 0.60 if "Efficiency II" in _ek_sups else (0.70 if "Efficiency I" in _ek_sups else 1.0)
        _ek_cost_m = (1.10 if "Fork" in _ek_sups else 1.0) * (1.20 if "Chaos Attunement" in _ek_sups else 1.0)
        ek_cost_c = max(
            1.0,
            _pob2_staged_mana_cost(
                ETHEREAL_KNIVES_MANA_TABLE[_ek_lv],
                _ek_cost_m,
                inc_pct=agg["mana_cost_inc"],
                more_cost_mult=_ek_eff_m,
                cost_eff_pct=cost_eff_tot,
            ),
        )
        _ek_rap = 20.0 if "Rapid Attacks II" in _ek_sups else (15.0 if "Rapid Attacks I" in _ek_sups else 0.0)
        ek_dt_boss_c = 1.0 / max(
            0.5,
            float(g_raw["weapon_aps"])
            * 0.75
            * max(0.2, 1.0 + (as_inc_base_clear + agg["attack_speed_boss"] + _ek_rap) / 100.0),
        )
        ek_impales_per_cast = max(3, int(ETHEREAL_KNIVES_PROJ_TABLE[_ek_lv] * 1.35 * 0.35))
        # Priority-1 `Ethereal_Knives.txt:17,45-53` & `Keywords.txt:3871-3890`:
        # Stealth EK does NOT Hit or deal damage on cast; it inflicts Spectral Impales storing 30% of virtual
        # pre-mitigation Physical damage (computed strictly from EK's own supports — ZERO SA support leakage!).
        # On extraction by a qualifying hit, each Spectral Impale deals 100% stored + 60% AoE = 1.60x unscalable Chaos!
        _, _ek_pre_mit_phys = _compute_camp_skill_hit(
            ETHEREAL_KNIVES_STEALTH_AD_TABLE[_ek_lv],
            _ek_sups,
            is_melee=False,
            is_boss=True,
            mon_res=mon_res_boss_eff,
            target_ar=mon_ar_boss_eff,
            hit_ch=hit_ch_boss,
            ce=ce_ee_boss,
        )
        _ek_stored_phys = 0.30 * _ek_pre_mit_phys * (1.0 + agg.get("inc_impale_mag", 0.0) / 100.0)
        ek_spec_impale_extract_dmg_boss = 1.60 * _ek_stored_phys * (1.0 - mon_chaos_res_boss_eff)

    # Exact marginal Jagged Edge damage per active shard on Melee Attacks (Shadow Assault & Shade Dash),
    # accrued strictly when Impales are actually extracted during the boss timeline!
    sa_ext_per_hit = 0 if has_sa_impale else (1 + (1 if has_sa_excision else 0) + extra_impale_extract)
    shade_ext_per_hit = 1 + extra_impale_extract
    je_sa_dmg_per_shard_boss = 0.0
    je_sh_dmg_per_shard_boss = 0.0
    je_sa_dmg_per_shard_boss_ew = 0.0
    je_sh_dmg_per_shard_boss_ew = 0.0
    if has_je and je_avg_phys_per_shard > 0.0:
        _je_tot_base = max(
            1.0,
            sum(0.5 * (base_min[k] + base_max[k]) for k in mech.DAMAGE_TYPES),
        )
        _je_ref_sa_h = _compute_single_hit(
            ad_mult=sa_ad,
            is_ambush=False,
            is_player=True,
            unb_on=False,
            whisp_on=False,
            dark_stacks=0,
            hit_ch=hit_ch_boss,
            ce=ce_boss,
            mon_res=mon_res_boss,
            target_ar=mon_ar_boss_eff,
            apply_exec_boss=True,
        )[0]
        # Marginal value of +je_avg_phys_per_shard flat base Phys scaled through SA's own hit multiplier
        je_sa_dmg_per_shard_boss = _je_ref_sa_h * (je_avg_phys_per_shard / _je_tot_base)
        _je_ref_sh_h = _compute_single_hit(
            ad_mult=sh_ad,
            is_ambush=False,
            is_player=False,
            unb_on=False,
            whisp_on=False,
            dark_stacks=0,
            hit_ch=hit_ch_boss,
            ce=ce_boss,
            mon_res=mon_res_boss,
            target_ar=mon_ar_boss_eff,
            apply_cc=False,
            apply_exec_boss=True,
        )[0]
        je_sh_dmg_per_shard_boss = _je_ref_sh_h * (je_avg_phys_per_shard / _je_tot_base)
        if eff_debuff == "elemental_weakness":
            _je_ref_sa_h_ew = _compute_single_hit(
                ad_mult=sa_ad,
                is_ambush=False,
                is_player=True,
                unb_on=False,
                whisp_on=False,
                dark_stacks=0,
                hit_ch=hit_ch_boss,
                ce=ce_boss,
                mon_res=mon_res_boss_cursed,
                target_ar=mon_ar_boss_eff,
                apply_exec_boss=True,
            )[0]
            je_sa_dmg_per_shard_boss_ew = _je_ref_sa_h_ew * (je_avg_phys_per_shard / _je_tot_base)
            _je_ref_sh_h_ew = _compute_single_hit(
                ad_mult=sh_ad,
                is_ambush=False,
                is_player=False,
                unb_on=False,
                whisp_on=False,
                dark_stacks=0,
                hit_ch=hit_ch_boss,
                ce=ce_boss,
                mon_res=mon_res_boss_cursed,
                target_ar=mon_ar_boss_eff,
                apply_cc=False,
                apply_exec_boss=True,
            )[0]
            je_sh_dmg_per_shard_boss_ew = _je_ref_sh_h_ew * (je_avg_phys_per_shard / _je_tot_base)
        else:
            je_sa_dmg_per_shard_boss_ew = je_sa_dmg_per_shard_boss
            je_sh_dmg_per_shard_boss_ew = je_sh_dmg_per_shard_boss

    se_cost_c = 0.0
    se_dt_boss_c = 0.85
    se_combo_dmg_boss = 0.0
    se_combo_dmg_boss_ew = 0.0
    if has_se:
        _se_sups = _camp_skill_sups_map.get("Shadow Extraction", set())
        _se_lv = max(7, min(15, sa_lv))
        _se_eff_m = 0.60 if "Efficiency II" in _se_sups else (0.70 if "Efficiency I" in _se_sups else 1.0)
        se_cost_c = max(
            1.0,
            _pob2_staged_mana_cost(
                SHADOW_EXTRACTION_MANA_TABLE[_se_lv],
                1.20,
                inc_pct=agg["mana_cost_inc"],
                more_cost_mult=_se_eff_m,
                cost_eff_pct=cost_eff_tot,
            ),
        )
        _se_rap = 20.0 if "Rapid Attacks II" in _se_sups else (15.0 if "Rapid Attacks I" in _se_sups else 0.0)
        se_dt_boss_c = 1.0 / max(
            0.5,
            float(g_raw["weapon_aps"])
            * 0.55
            * max(0.2, 1.0 + (as_inc_base_clear + agg["attack_speed_boss"] + _se_rap) / 100.0),
        )
        _se_p = _compute_camp_skill_hit(
            SHADOW_EXTRACTION_AD_TABLE[_se_lv],
            _se_sups,
            is_melee=True,
            is_boss=True,
            mon_res=mon_res_boss,
            target_ar=mon_ar_boss_eff,
            hit_ch=hit_ch_boss,
            ce=ce_ee_boss,
            is_player=True,
        )[0]
        _se_sh = _compute_camp_skill_hit(
            SHADOW_EXTRACTION_BACKSTAB_AD_TABLE[_se_lv] * 1.30,
            _se_sups,
            is_melee=True,
            is_boss=True,
            mon_res=mon_res_boss,
            target_ar=mon_ar_boss_eff,
            hit_ch=hit_ch_boss,
            ce=ce_ee_boss,
            is_player=False,
        )[0]
        se_combo_dmg_boss = 3.0 * _se_p + _se_sh
        if eff_debuff == "elemental_weakness":
            _se_p_ew = _compute_camp_skill_hit(
                SHADOW_EXTRACTION_AD_TABLE[_se_lv],
                _se_sups,
                is_melee=True,
                is_boss=True,
                mon_res=mon_res_boss_cursed,
                target_ar=mon_ar_boss_eff,
                hit_ch=hit_ch_boss,
                ce=ce_ee_boss,
                is_player=True,
            )[0]
            _se_sh_ew = _compute_camp_skill_hit(
                SHADOW_EXTRACTION_BACKSTAB_AD_TABLE[_se_lv] * 1.30,
                _se_sups,
                is_melee=True,
                is_boss=True,
                mon_res=mon_res_boss_cursed,
                target_ar=mon_ar_boss_eff,
                hit_ch=hit_ch_boss,
                ce=ce_ee_boss,
                is_player=False,
            )[0]
            se_combo_dmg_boss_ew = 3.0 * _se_p_ew + _se_sh_ew
        else:
            se_combo_dmg_boss_ew = se_combo_dmg_boss

    _camp_boss_cpp_prep: tuple | None = None

    def _run_camp_boss_timeline(
        *,
        prebuilt_opener: bool = False,
        window_s: float = boss_T_durable,
        flask_cap: int = flask_max_uses,
    ) -> dict:
        nonlocal _camp_boss_cpp_prep
        if _USE_CPP_CAMP_BOSS and (not _camp_needs_py_boss) and (_inv_accel._load_combat_accel() is not None):
            if _camp_boss_cpp_prep is None:
                _conc_m = 1.30 if has_conc_area else 1.0
                _cc_m_p = cc_more * _conc_m * exec2_boss_ttk_mult
                _p_c = ce_boss.effective_crit_chance
                _nc_w = max(0.0, 1.0 - _p_c)
                _cr_w = max(0.0, _p_c)
                _cr_m = 1.0 + cdb_sa + _sm_extra_cm / 100.0
                _chaos_mit_b = 1.0 - mon_chaos_res_boss_eff
                _hit_inc = inc_atk + agg["inc_hit_boss"]

                def _build_cpp_slots_for_res(_target_res: float) -> tuple:
                    _ps_x = _inv_accel.CAMP_HIT_SLOT_ARRAY()
                    _rm_nc_e = 1.0 - mech.effective_penetration_res(_target_res, agg.get("pen_ele", 0.0) / 100.0)
                    _rm_cr_e = 1.0 - mech.effective_penetration_res(
                        0.0 if (use_sunder and _target_res > 0.0) else _target_res,
                        agg.get("pen_ele", 0.0) / 100.0,
                    )
                    for _amb in (False, True):
                        for _unb in (False, True) if use_unbound else (False,):
                            for _wh in (False, True) if has_whispers else (False,):
                                for _ib in (False, True) if (has_ib2 and not has_ele_focus) else (False,):
                                    _pk = (bool(_amb and has_lunaris), _wh, _ib, False)
                                    _pipe = _pipe_cache.get(_pk)
                                    if _pipe is None:
                                        _compute_single_hit(
                                            ad_mult=sa_ad,
                                            is_ambush=_amb,
                                            is_player=True,
                                            unb_on=_unb,
                                            whisp_on=_wh,
                                            dark_stacks=0,
                                            hit_ch=hit_ch_boss,
                                            ce=ce_boss,
                                            mon_res=_target_res,
                                            target_ar=mon_ar_boss_eff,
                                            ice_bite_on=_ib,
                                            apply_exec_boss=True,
                                        )
                                        _pipe = _pipe_cache[_pk]
                                    _unb_m = 1.50 if _unb else 1.0
                                    _m = (8 if _amb else 0) | (4 if _unb else 0) | (2 if _wh else 0) | (1 if _ib else 0)
                                    _sl = _ps_x[_m]
                                    _sl.valid = 1
                                    _sl.hit_ch = hit_ch_boss
                                    _sl.nc_w = _nc_w
                                    _sl.cr_w = _cr_w
                                    _sl.cr_m = _cr_m
                                    _sl.ce_dmg_mult = _nc_w + _cr_w * _cr_m
                                    _sl.chaos_mit = _chaos_mit_b
                                    _sl.target_ar = mon_ar_boss_eff
                                    for _di, _dt_k in enumerate(mech.DAMAGE_TYPES):
                                        _lo = _pipe.post_conversion_min[_dt_k] + _pipe.gained_min[_dt_k]
                                        _hi = _pipe.post_conversion_max[_dt_k] + _pipe.gained_max[_dt_k]
                                        if _lo <= 0.0 and _hi <= 0.0:
                                            continue
                                        if _dt_k == "chaos" and chaos_more_sa <= 0.0:
                                            continue
                                        if _dt_k in ("cold", "fire", "lightning") and ele_more_base <= 0.0:
                                            continue
                                        _sl.has_dt[_di] = 1
                                        _avg_v = (
                                            (_lo + (2.0 / 3.0) * (_hi - _lo))
                                            if (_amb and has_lucky_amb)
                                            else (0.5 * (_lo + _hi))
                                        )
                                        if _dt_k == "physical":
                                            _inc_t = max(0.0, 1.0 + (_hit_inc + agg["inc_phys"]) / 100.0)
                                            _sl.d_nc_pre_dark[0] = _avg_v * _inc_t * sa_ad * _cc_m_p * phys_more
                                        elif _dt_k == "chaos":
                                            _inc_t = max(0.0, 1.0 + (_hit_inc + agg["inc_chaos"]) / 100.0)
                                            _sl.d_nc_pre_dark[4] = _avg_v * _inc_t * sa_ad * _cc_m_p * chaos_more_sa
                                        else:
                                            _ek = {"cold": "inc_cold", "fire": "inc_fire", "lightning": "inc_light"}[
                                                _dt_k
                                            ]
                                            _hb = {
                                                "cold": camp_hoi_cold,
                                                "fire": camp_hoa_fire,
                                                "lightning": camp_hot_light,
                                            }[_dt_k]
                                            _inc_t = max(
                                                0.0, 1.0 + (_hit_inc + agg["inc_ele"] + agg[_ek] + _hb) / 100.0
                                            )
                                            _cp = (
                                                0.50 if (has_cold_att and _dt_k in ("fire", "lightning")) else 1.0
                                            ) * (0.50 if (has_light_att and _dt_k in ("cold", "fire")) else 1.0)
                                            _sl.d_nc_pre_dark[_di] = (
                                                _avg_v * _inc_t * sa_ad * _cc_m_p * ele_more_base * _unb_m * _cp
                                            )
                                            _sl.rm_nc[_di] = _rm_nc_e
                                            _sl.rm_cr[_di] = _rm_cr_e
                    _sd_x = [0.0, 0.0, 0.0, 0.0]
                    for _unb in (False, True) if use_unbound else (False,):
                        for _ib in (False, True) if (has_ib2 and not has_ele_focus) else (False,):
                            _sd_x[(2 if _unb else 0) | (1 if _ib else 0)] = _compute_single_hit(
                                ad_mult=sh_ad,
                                is_ambush=False,
                                is_player=False,
                                unb_on=_unb,
                                whisp_on=False,
                                dark_stacks=0,
                                hit_ch=hit_ch_boss,
                                ce=ce_boss,
                                mon_res=_target_res,
                                target_ar=mon_ar_boss_eff,
                                apply_cc=False,
                                ice_bite_on=_ib,
                                apply_exec_boss=True,
                            )[0]
                    _ed_x = [0.0, 0.0]
                    if use_ee:
                        for _unb in (False, True) if use_unbound else (False,):
                            _ed_x[1 if _unb else 0] = _compute_ee_hit(
                                boss=True, unb_on=_unb, hit_ch=hit_ch_boss, ce=ce_ee_boss, mon_res=_target_res
                            )
                    return _ps_x, _sd_x, _ed_x

                _ps, _sd, _ed = _build_cpp_slots_for_res(mon_res_boss)
                if eff_debuff == "elemental_weakness":
                    _ps_ew, _sd_ew, _ed_ew = _build_cpp_slots_for_res(mon_res_boss_cursed)
                else:
                    _ps_ew, _sd_ew, _ed_ew = _ps, _sd, _ed
                _lrm = max(1.0 - mech.monster_leech_resistance(lv), 0.0)
                _camp_boss_cpp_prep = (_ps, _sd, _ed, _ps_ew, _sd_ew, _ed_ew, _lrm)
            _ps, _sd, _ed, _ps_ew, _sd_ew, _ed_ew, _lrm = _camp_boss_cpp_prep
            _cbinp = _inv_accel.CampBossInput(
                ac=_inv_accel._DEFAULT_AIL_CONSTS,
                leech_hit_cap=float(mech.LEECH_HIT_DAMAGE_CAP),
                leech_res_mod=_lrm,
                ail_thresh=float(mon_unique_lv.ailment_threshold),
                poise_thresh=float(mon_unique_lv.poise_threshold),
                boss_poise_mult=float(mon_unique_lv.poise_threshold_mult),
                camp_frz_mult=float(camp_frz_mult),
                use_unbound=1 if use_unbound else 0,
                has_ib2=1 if has_ib2 else 0,
                has_ele_focus=1 if has_ele_focus else 0,
                mana=float(mana),
                mreg_full_s=float(mreg_full_s),
                mreg_low_s=float(mreg_low_s),
                flask_dur_s=float(flask_dur_s),
                flask_mps=float(flask_mps),
                flask_cap=-1 if flask_cap is None else int(flask_cap),
                leech_frac=float(leech_frac),
                leech_amt_m=float(leech_amt_m),
                window_s=float(window_s),
                burst_T=float(burst_T),
                boss_T_bench=float(boss_T_bench),
                prebuilt_opener=1 if prebuilt_opener else 0,
                max_dark=int(max_dark),
                shades_lim=int(shades_lim),
                shade_dur_sa_s=float(shade_dur_sa_s),
                shade_dur_shroud_s=float(shade_dur_shroud_s),
                shroud_max_uses=int(shroud_max_uses),
                shroud_cd_s=float(shroud_cd_s),
                shroud_cost=float(shroud_cost),
                shroud_dt_boss=float(shroud_dt_boss),
                has_eclipse=1 if has_eclipse else 0,
                ecl_cost=float(ecl_cost),
                t_ecl_cast_s=float(t_ecl_cast_s),
                ecl_drain_base_s=float(ecl_drain_base_s),
                has_whispers=1 if has_whispers else 0,
                whisp_cost=float(whisp_cost),
                whisp_emp_per_cast=float(whisp_emp_per_cast),
                t_whisp_cast_s=float(t_whisp_cast_s),
                whisp_cd_s=float(whisp_cd_s),
                unb_dur_s=float(unb_dur_s),
                unb_cd_s=float(unb_cd_s),
                has_cresc_any=1 if has_cresc_any else 0,
                has_cresc2=1 if has_cresc2 else 0,
                has_lunaris=1 if has_lunaris else 0,
                sa_cost=float(sa_cost),
                dt_boss_final=float(dt_boss_final),
                dt_boss_nonfinal=float(dt_boss_nonfinal),
                shade_dash_dt_boss=float(shade_dash_dt_boss),
                hit_ch_boss=float(hit_ch_boss),
                ce_boss_eff_crit=float(ce_boss.effective_crit_chance),
                use_ee=1 if use_ee else 0,
                ee_cost=float(ee_cost),
                ee_cd_s=float(ee_cd_s),
                ee_dmg=(ctypes.c_double * 2)(_ed[0], _ed[1]),
                shade_dmg=(ctypes.c_double * 4)(_sd[0], _sd[1], _sd[2], _sd[3]),
                p_slots=_ps,
                has_ek=1 if has_ek else 0,
                ek_cost=float(ek_cost_c),
                ek_dt_boss=float(ek_dt_boss_c),
                ek_impales_per_cast=int(ek_impales_per_cast),
                ek_spec_impale_extract_dmg=float(ek_spec_impale_extract_dmg_boss),
                sa_ext_per_hit=int(sa_ext_per_hit),
                shade_ext_per_hit=int(shade_ext_per_hit),
                je_max_shards=int(je_max_shards),
                je_sa_dmg_per_shard=float(je_sa_dmg_per_shard_boss),
                je_sh_dmg_per_shard=float(je_sh_dmg_per_shard_boss),
                has_gb=1 if has_gb else 0,
                gb_dark_pot=float(gb_dark_pot),
                ambush_cb_frac=float(ambush_cb_frac),
                debuff_idx=_inv_accel._CAMP_DEBUFF_MAP.get(eff_debuff, -1),
                debuff_cast_cost=float(debuff_cast_cost),
                debuff_cast_dt=float(debuff_cast_dt),
                debuff_recast_s=float(debuff_recast_s),
                fm_frz_more=(
                    1.0 + _CAMP_FREEZING_MARK_FRZ_MORE.get(max(7, min(15, sa_lv)), 0.30)
                    if (eff_debuff == "freezing_mark" and _camp_can_freeze_boss)
                    else 1.0
                ),
                ho_chayula_active=1 if ho_chayula_active else 0,
                hoc_decay_per_hit=float(hoc_decay_per_hit),
                camp_hoc_dmg_per_decay_boss=float(camp_hoc_dmg_per_decay_boss),
                wrath_dt_s=float(0.50 / max(0.3, 1.0 + (as_inc_base_clear + agg["attack_speed_boss"]) / 100.0)),
                eff_leech_chaos_frac=0.04 if use_chayula_sap else 0.0,
                has_bv=1 if has_bv else 0,
                bv_cost_s_c=float(bv_cost_s_c),
                bv_blades_per_s=float(bv_blades_per_s),
                bv_max_hits_boss=float(bv_max_hits_boss),
                bv_hit_boss_c=float(bv_hit_boss_c),
                extra_impale_extract=int(extra_impale_extract),
                bv_impales_per_blade=int(bv_impales_per_blade),
                has_ew_window=1 if eff_debuff == "elemental_weakness" else 0,
                ew_apply_delay_s=float(ew_apply_delay_s),
                ew_dur_s=float(ew_dur_s),
                p_slots_ew=_ps_ew,
                shade_dmg_ew=(ctypes.c_double * 4)(_sd_ew[0], _sd_ew[1], _sd_ew[2], _sd_ew[3]),
                ee_dmg_ew=(ctypes.c_double * 2)(_ed_ew[0], _ed_ew[1]),
                je_sa_dmg_per_shard_ew=float(je_sa_dmg_per_shard_boss_ew),
                je_sh_dmg_per_shard_ew=float(je_sh_dmg_per_shard_boss_ew),
                bv_hit_boss_c_ew=float(bv_hit_boss_c_ew),
            )
            _cbres = _inv_accel.run_camp_boss_cpp(_cbinp)
            if _cbres is not None:
                return _cbres

        boss_T = window_s
        ail_b = AilmentTracker(
            ailment_threshold=float(mon_unique_lv.ailment_threshold),
            poise_threshold=float(mon_unique_lv.poise_threshold),
            boss_poise_mult=float(mon_unique_lv.poise_threshold_mult),
            freeze_buildup_mult=camp_frz_mult,
            use_unbound=use_unbound,
            has_ice_bite2=has_ib2,
            ice_bite_source_skill="shadow_assault",
            track_echoing=False,
            track_crit_8s=False,
        )
        t_b = 0.0
        m_cur = float(mana)
        min_m = m_cur
        b_oom = 0
        b_oom_60s: int | None = None
        b_dmg = 0.0
        b_dmg_25s: float | None = None
        b_dmg_60s: float | None = None
        b_paid: dict[str, int] = defaultdict(int)
        b_failed: dict[str, int] = defaultdict(int)
        b_spend = 0.0
        b_leech = 0.0
        b_rec = 0.0
        fl_uses = 0
        fl_end = -1.0
        l_insts: list[tuple[float, float]] = []
        shroud_uses = shroud_max_uses
        shroud_rech_t = 0.0
        whisp_ready = 0.0
        unb_ready = 0.0
        unb_end = -1.0
        ee_ready = 0.0
        active_shades_b: list[list[float]] = []  # [rem_dur_s, ready_at_t]
        in_ecl = False
        ecl_act_t = 0.0
        dark_b = float(max_dark) if prebuilt_opener else 0.0
        glory_b = 100.0 if prebuilt_opener else 0.0
        shroud_amb_pending = False
        whisp_emp = 0.0
        c_idx = 0
        boss_decay_cur = 0.0
        wrath_ready_t = 2.8
        debuff_ready_t = 0.0
        ew_active_end = -1.0
        ew_pend_start = 1e18
        ew_pend_end = -1.0

        def _ew_is_active(now_t: float) -> bool:
            if eff_debuff != "elemental_weakness":
                return False
            return (now_t < ew_active_end - 1e-9) or (now_t >= ew_pend_start - 1e-9 and now_t < ew_pend_end - 1e-9)

        bv_ready_t = 0.0
        bv_blades_active: list[list[float]] = []  # [rem_hits, next_tick_t]
        wb_boss_ready_t = 0.0
        se_ready_t = 0.0
        ek_done_this_stealth = False
        boss_engulfed_rem = 0
        boss_spec_impales = 0
        boss_impales_cur = 0
        je_shards = 0
        je_expire_t = -1.0
        crit_recently_until = -1.0
        wrath_dt_s = 0.50 / max(0.3, 1.0 + (as_inc_base_clear + agg["attack_speed_boss"]) / 100.0)
        # Sap of Nightmares (`25781`): Chaos damage leeches Mana (modeled alongside physical leech!)
        eff_leech_chaos_frac = 0.04 if use_chayula_sap else 0.0

        def _extract_spec_impales(now_t: float, n_extract_slots: int) -> None:
            nonlocal boss_spec_impales, boss_impales_cur, b_dmg, je_shards, je_expire_t
            if n_extract_slots <= 0:
                return
            if boss_spec_impales > 0:
                n_ext = min(boss_spec_impales, n_extract_slots)
                boss_spec_impales -= n_ext
                b_dmg += float(n_ext) * ek_spec_impale_extract_dmg_boss
                if je_max_shards > 0:
                    cur_sh = je_shards if now_t <= je_expire_t + 1e-9 else 0
                    je_shards = min(je_max_shards, cur_sh + n_ext)
                    je_expire_t = now_t + 8.0
            if boss_impales_cur > 0:
                boss_impales_cur = max(0, boss_impales_cur - n_extract_slots)

        def _spawn_sh(now_t: float, *, from_sa: bool) -> None:
            active_shades_b.append([shade_dur_sa_s if from_sa else shade_dur_shroud_s, now_t])
            if len(active_shades_b) > shades_lim:
                active_shades_b.sort(key=lambda x: x[0])
                del active_shades_b[: len(active_shades_b) - shades_lim]

        def _adv_time(dt_s: float) -> None:
            nonlocal t_b, m_cur, min_m, fl_end, fl_uses, b_rec, b_leech
            nonlocal shroud_uses, shroud_rech_t, dark_b, glory_b, ecl_act_t, in_ecl
            nonlocal b_dmg, boss_decay_cur
            if dt_s <= 0.0:
                return
            m_cur, fl_end, fl_uses, r_g, l_g = _adv_mana(
                t_b, dt_s, m_cur, fl_end, fl_uses, l_insts, max_flask_uses=flask_cap
            )
            min_m = min(min_m, m_cur)
            b_rec += r_g
            b_leech += l_g
            # Advance Shroud cooldown charges (multi-use Second Wind II in Act 4+); PAUSED during Stealth (`Keywords.txt:7317`)
            if shroud_uses < shroud_max_uses and not shroud_amb_pending:
                shroud_rech_t += dt_s
                while shroud_uses < shroud_max_uses and shroud_rech_t >= shroud_cd_s - 1e-9:
                    shroud_rech_t -= shroud_cd_s
                    shroud_uses += 1
                if shroud_uses >= shroud_max_uses:
                    shroud_rech_t = 0.0
            # Advance Shade durations (PAUSED during Eclipse per Eclipse.txt:20!)
            if not in_ecl and active_shades_b:
                keep_sh: list[list[float]] = []
                for sh_e in active_shades_b:
                    sh_e[0] -= dt_s
                    if sh_e[0] > 1e-9:
                        keep_sh.append(sh_e)
                active_shades_b[:] = keep_sh
            # Grim Bargain Darkness regen (+3.0/s when Crit Recently -> fuels Eclipse Glory outside Eclipse!)
            _gb_regen_s = 3.0 if (has_gb and t_b <= crit_recently_until + 1e-9) else 0.0
            if _gb_regen_s > 0.0 and not in_ecl:
                _new_db = min(float(max_dark), dark_b + _gb_regen_s * dt_s)
                _act_dg = max(0.0, _new_db - dark_b)
                dark_b = _new_db
                glory_b = min(100.0, glory_b + _act_dg)
            # Advance Eclipse stepped Darkness drain (`Eclipse.txt:21-22`)
            if in_ecl:
                dark_b, ecl_act_t, in_ecl = advance_eclipse_stepped_darkness(
                    dark_b,
                    ecl_act_t,
                    dt_s,
                    max_dark=float(max_dark),
                    dark_regen_in_ecl_s=_gb_regen_s * 0.20,
                    grace_s=3.0,
                    base_drain_s=ecl_drain_base_s,
                )
            # Advance orbiting Blade Vortex hits (1.50 rev/s = 0.667s per hit per active blade; inflicts HoC Decay!)
            if bv_blades_active and bv_hit_boss_c > 0.0:
                end_t = t_b + dt_s
                keep_bv: list[list[float]] = []
                for bl in bv_blades_active:
                    while bl[0] > 0.0 and bl[1] <= end_t + 1e-9:
                        b_dmg += bv_hit_boss_c_ew if _ew_is_active(bl[1]) else bv_hit_boss_c
                        if ho_chayula_active and hoc_decay_per_hit > 0.0:
                            boss_decay_cur += hoc_decay_per_hit
                        bl[0] -= 1.0
                        bl[1] += 1.0 / 1.50
                    if bl[0] > 0.0:
                        keep_bv.append(bl)
                bv_blades_active[:] = keep_bv
            # Natural Decay expiry over 8s window on living boss
            if boss_decay_cur > 0.0:
                boss_decay_cur *= math.exp(-dt_s / 8.0)
            t_b += dt_s

        def _try_cast_eclipse() -> bool:
            nonlocal m_cur, min_m, b_spend, glory_b, in_ecl, ecl_act_t, b_oom
            if has_eclipse and not in_ecl and glory_b >= 100.0 - 1e-9 and dark_b > 1e-9:
                if m_cur >= ecl_cost:
                    m_cur -= ecl_cost
                    min_m = min(min_m, m_cur)
                    b_spend += ecl_cost
                    b_paid["eclipse"] += 1
                    glory_b = 0.0
                    e_dt = min(t_ecl_cast_s, boss_T - t_b)
                    _adv_time(e_dt)
                    in_ecl = True
                    ecl_act_t = 0.0
                    return True
                b_oom += 1
                b_failed["eclipse"] += 1
            return False

        while t_b < boss_T - 1e-9:
            # 1) Activate Unbound Avatar ONLY when Fury actually reaches 100 (never ready cold!)
            if use_unbound and t_b >= unb_ready and t_b >= unb_end and ail_b.unb_fury >= 100.0 - 1e-9:
                ail_b.unb_fury = 0.0
                unb_end = t_b + unb_dur_s
                unb_ready = unb_end + unb_cd_s
                b_paid["unbound_avatar"] += 1
            unb_on = use_unbound and t_b < unb_end - 1e-9

            # 2) Cast Whispers of the Damned off CD (0.80s Use Time, does NOT break Stealth!)
            if has_whispers and t_b >= whisp_ready - 1e-9 and whisp_emp <= 1e-9:
                if m_cur >= whisp_cost:
                    m_cur -= whisp_cost
                    min_m = min(min_m, m_cur)
                    b_spend += whisp_cost
                    b_paid["whispers"] += 1
                    whisp_emp = whisp_emp_per_cast
                    w_dt = min(t_whisp_cast_s, boss_T - t_b)
                    _adv_time(w_dt)
                    whisp_ready = t_b + whisp_cd_s
                    if t_b >= boss_T - 1e-9:
                        break
                else:
                    b_oom += 1
                    b_failed["whispers"] += 1
                    whisp_ready = t_b + 1.0

            # 2b) Cast Campaign Boss Debuff (Elemental Weakness / Despair / Freezing Mark / Sniper's Mark)
            if eff_debuff != "none" and t_b >= debuff_ready_t - 1e-9:
                if m_cur >= debuff_cast_cost:
                    m_cur -= debuff_cast_cost
                    min_m = min(min_m, m_cur)
                    b_spend += debuff_cast_cost
                    b_paid[eff_debuff] += 1
                    _adv_time(min(debuff_cast_dt, boss_T - t_b))
                    if eff_debuff == "elemental_weakness":
                        if t_b >= ew_pend_start - 1e-9 and ew_pend_end > ew_active_end:
                            ew_active_end = ew_pend_end
                        ew_pend_start = t_b + ew_apply_delay_s
                        ew_pend_end = ew_pend_start + ew_dur_s
                    debuff_ready_t = t_b + debuff_recast_s
                    if t_b >= boss_T - 1e-9:
                        break
                else:
                    b_oom += 1
                    b_failed[eff_debuff] += 1
                    debuff_ready_t = t_b + 1.5

            # 3) Cast Eclipse when 100 Glory and Darkness > 0 are already available (0.75s Cast Time!)
            if _try_cast_eclipse() and t_b >= boss_T - 1e-9:
                break

            # 4) Cast Shroud when not in Eclipse, not already in Stealth, and a CD charge is ready!
            if not in_ecl and not shroud_amb_pending and shroud_uses >= 1:
                if m_cur >= shroud_cost:
                    m_cur -= shroud_cost
                    min_m = min(min_m, m_cur)
                    b_spend += shroud_cost
                    b_paid["shroud"] += 1
                    shroud_uses -= 1
                    sh_dt = min(shroud_dt_boss, boss_T - t_b)
                    _adv_time(sh_dt)
                    _spawn_sh(t_b, from_sa=False)
                    new_d = min(float(max_dark), dark_b + 10.0)
                    actual_gain = max(0.0, new_d - dark_b)
                    dark_b = new_d
                    glory_b = min(100.0, glory_b + actual_gain)
                    shroud_amb_pending = True
                    ek_done_this_stealth = False
                    if t_b >= boss_T - 1e-9:
                        break
                    # Allow Eclipse to fire immediately after Shroud earns 100th Glory + Darkness, before SA empties Darkness!
                    if _try_cast_eclipse() and t_b >= boss_T - 1e-9:
                        break
                else:
                    b_oom += 1
                    b_failed["shroud"] += 1

            # 4b) Stealth Ethereal Knives opener (`Ethereal_Knives.txt:17`: does NOT break Stealth, does NOT Hit or deal
            # immediate damage; strictly loads Spectral Impales up to cap 20 to be extracted by qualifying hits!)
            if has_ek and shroud_amb_pending and (not ek_done_this_stealth) and m_cur >= ek_cost_c:
                m_cur -= ek_cost_c
                min_m = min(min_m, m_cur)
                b_spend += ek_cost_c
                b_paid["ethereal_knives"] += 1
                ek_done_this_stealth = True
                boss_spec_impales = min(20, boss_spec_impales + ek_impales_per_cast)
                boss_impales_cur = min(20, boss_impales_cur + ek_impales_per_cast)
                _adv_time(min(ek_dt_boss_c, boss_T - t_b))
                if t_b >= boss_T - 1e-9:
                    break

            # 4c) Chayula Dreamer's Wrath (0 Mana living-boss Decay detonation every ~2.8s!)
            if ho_chayula_active and boss_decay_cur >= 2.0 * hoc_decay_per_hit and t_b >= wrath_ready_t - 1e-9:
                b_dmg += boss_decay_cur * camp_hoc_dmg_per_decay_boss
                boss_decay_cur = 0.0
                b_paid["dreamers_wrath"] += 1
                _adv_time(min(wrath_dt_s, boss_T - t_b))
                wrath_ready_t = t_b + 2.8
                if t_b >= boss_T - 1e-9:
                    break

            # 4d) Whirling Blades boss Impale/Decay/Glory weave (when WB is on bar + Chayula or BV or Eclipse!)
            if (
                eff_clear_mode == "whirling_blades"
                and (ho_chayula_active or has_bv or has_eclipse)
                and (not shroud_amb_pending)
                and t_b >= wb_boss_ready_t - 1e-9
                and m_cur >= wb_cost_c
            ):
                m_cur -= wb_cost_c
                min_m = min(min_m, m_cur)
                b_spend += wb_cost_c
                b_paid["whirling_blades_boss"] += 1
                _wb_n_hits = max(4, int((wb_n_proj_base + (int(max_dark) if in_ecl else 0)) * 0.20))
                b_dmg += float(_wb_n_hits) * wb_hit_boss_c
                boss_impales_cur = min(20, boss_impales_cur + _wb_n_hits)
                if ho_chayula_active and hoc_decay_per_hit > 0.0:
                    boss_decay_cur += float(_wb_n_hits) * hoc_decay_per_hit
                if boss_engulfed_rem > 0:
                    _eg_gain = 50.0 * wb_dt_boss_c
                    if in_ecl:
                        dark_b = min(float(max_dark), dark_b + _eg_gain * 0.20)
                    else:
                        _nd_wb = min(float(max_dark), dark_b + _eg_gain)
                        glory_b = min(100.0, glory_b + max(0.0, _nd_wb - dark_b))
                        dark_b = _nd_wb
                crit_recently_until = max(crit_recently_until, t_b + 4.0)
                _adv_time(min(wb_dt_boss_c, boss_T - t_b))
                wb_boss_ready_t = t_b + 2.2
                if t_b >= boss_T - 1e-9:
                    break

            # 4e) Blade Vortex brief channel pulse (extracts real Impales into orbiting blades; never creates free blades!)
            if has_bv and (not shroud_amb_pending) and t_b >= bv_ready_t - 1e-9 and len(bv_blades_active) < 12:
                _imp_per_bl = bv_impales_per_blade
                _max_from_imp = (boss_impales_cur // _imp_per_bl) if _imp_per_bl > 0 else 0
                _max_from_cap = 50 - len(bv_blades_active)
                _n_new_bl = min(10, int(bv_blades_per_s * 0.50), _max_from_imp, _max_from_cap)
                if _n_new_bl >= 1:
                    _bv_pulse_dt = min(0.50, float(_n_new_bl) / max(1e-6, bv_blades_per_s))
                    _bv_pulse_cost = bv_cost_s_c * _bv_pulse_dt
                    if m_cur >= _bv_pulse_cost:
                        m_cur -= _bv_pulse_cost
                        min_m = min(min_m, m_cur)
                        b_spend += _bv_pulse_cost
                        b_paid["blade_vortex"] += 1
                        for _bi in range(_n_new_bl):
                            if len(bv_blades_active) < 50:
                                bv_blades_active.append([bv_max_hits_boss, t_b + 0.15 + 0.05 * _bi])
                        _extract_spec_impales(t_b, _n_new_bl * _imp_per_bl)
                        crit_recently_until = max(crit_recently_until, t_b + 4.0)
                        _adv_time(min(_bv_pulse_dt, boss_T - t_b))
                        bv_ready_t = t_b + 3.5
                        if t_b >= boss_T - 1e-9:
                            break

            # 4f) Shadow Extraction (consumes Engulfed for 3 DW hits + Shade Backstab + Shade + 3 Darkness Remnants!)
            if (
                has_se
                and (not shroud_amb_pending)
                and boss_engulfed_rem > 0
                and t_b >= se_ready_t - 1e-9
                and m_cur >= se_cost_c
            ):
                m_cur -= se_cost_c
                min_m = min(min_m, m_cur)
                b_spend += se_cost_c
                b_paid["shadow_extraction"] += 1
                boss_engulfed_rem -= 1
                b_dmg += se_combo_dmg_boss_ew if _ew_is_active(t_b) else se_combo_dmg_boss
                _extract_spec_impales(t_b, 4 * (1 + extra_impale_extract))
                if ho_chayula_active and hoc_decay_per_hit > 0.0:
                    boss_decay_cur += 4.0 * hoc_decay_per_hit
                _spawn_sh(t_b, from_sa=False)
                _rem_d = 3.0 * (1.50 if use_chayula_lucid else 1.0)
                if not in_ecl:
                    _nd_se = min(float(max_dark), dark_b + _rem_d)
                    glory_b = min(100.0, glory_b + max(0.0, _nd_se - dark_b))
                    dark_b = _nd_se
                crit_recently_until = max(crit_recently_until, t_b + 4.0)
                _adv_time(min(se_dt_boss_c, boss_T - t_b))
                se_ready_t = t_b + 4.0
                if t_b >= boss_T - 1e-9:
                    break

            # 5) Cast Shadow Assault (`sa_combo_step`: Ambush skips straight to Final Strike!)
            ambush_now = in_ecl or shroud_amb_pending
            is_final_b, n_hits, next_c = sa_combo_step(c_idx, is_ambush=ambush_now, has_crescendo2=has_cresc_any)
            dt_strike_b = dt_boss_nonfinal if (has_cresc2 and not is_final_b) else dt_boss_final
            if m_cur >= sa_cost:
                m_cur -= sa_cost
                min_m = min(min_m, m_cur)
                b_spend += sa_cost
                b_paid["shadow_assault"] += 1
                c_idx = next_c
                # Actual Darkness expenditure on Shroud Ambush (`Ambushing.txt:15`); max_dark during Eclipse (`Eclipse.txt:18-19`).
                # Always clear pending stealth on first attack even when Eclipse is active.
                if in_ecl:
                    exp_dark = int(max_dark)
                    shroud_amb_pending = False
                elif shroud_amb_pending:
                    exp_dark = round(dark_b)
                    dark_b = 0.0
                    shroud_amb_pending = False
                else:
                    exp_dark = 0
                whisp_on = whisp_emp > 0.0
                if whisp_on:
                    whisp_emp = max(0.0, whisp_emp - 1.0)
                ib_on_b = bool(has_ib2 and not has_ele_focus and t_b < ail_b.ice_bite_until_t - 1e-9)
                ew_on_b = _ew_is_active(t_b)
                cur_mon_res_b = mon_res_boss_cursed if ew_on_b else mon_res_boss
                p1_dmg, p1_phys, p1_cold, p1_light = _compute_single_hit(
                    ad_mult=sa_ad,
                    is_ambush=ambush_now,
                    is_player=True,
                    unb_on=unb_on,
                    whisp_on=whisp_on,
                    dark_stacks=exp_dark,
                    hit_ch=hit_ch_boss,
                    ce=ce_boss,
                    mon_res=cur_mon_res_b,
                    target_ar=mon_ar_boss_eff,
                    ice_bite_on=ib_on_b,
                    apply_exec_boss=True,
                )
                b_dmg += n_hits * p1_dmg
                if je_max_shards > 0 and je_shards > 0 and t_b <= je_expire_t + 1e-9:
                    _je_dm = (1.0 + 0.02 * min(max_dark, max(0, exp_dark)) * gb_dark_pot) if ambush_now else 1.0
                    _je_sa_sh = je_sa_dmg_per_shard_boss_ew if ew_on_b else je_sa_dmg_per_shard_boss
                    b_dmg += float(n_hits) * float(je_shards) * _je_sa_sh * _je_dm
                _extract_spec_impales(t_b, n_hits * sa_ext_per_hit)
                if ambush_now:
                    boss_engulfed_rem = 3
                    if ambush_cb_frac > 0.0:
                        # Bloodletting Dagger: Corrupted Blood DoT equal to 29% of Ambush damage dealt
                        b_dmg += p1_dmg * ambush_cb_frac * 0.65
                if ho_chayula_active and hoc_decay_per_hit > 0.0:
                    boss_decay_cur += float(n_hits) * hoc_decay_per_hit
                if ce_boss.effective_crit_chance > 0.0:
                    crit_recently_until = max(crit_recently_until, t_b + 4.0)
                if p1_dmg > 0.0 and (use_unbound or (has_ib2 and not has_ele_focus)):
                    # `Lunaris_Boosted.txt:54-56`: +100% increased Freeze Buildup on Moon Dagger player Ambush hits ONLY
                    _fm_frz_b = (
                        1.0 + _CAMP_FREEZING_MARK_FRZ_MORE.get(max(7, min(15, sa_lv)), 0.30)
                        if (eff_debuff == "freezing_mark" and _camp_can_freeze_boss)
                        else 1.0
                    )
                    ail_b.freeze_buildup_mult = (
                        camp_frz_mult + (1.0 if (has_lunaris and ambush_now) else 0.0)
                    ) * _fm_frz_b
                    ail_b._on_hit_group_pos(
                        t_b,
                        n_hits,
                        n_hits * p1_dmg,
                        n_hits * p1_cold,
                        0.0,
                        n_hits * p1_light,
                        0.0,
                        camp_sa_flags,
                        unb_on,
                        True,
                        ce_boss.effective_crit_chance,
                        None,
                        False,
                        "shadow_assault",
                    )
                    ail_b.freeze_buildup_mult = camp_frz_mult
                _camp_leech(l_insts, t_b, p1_dmg, p1_phys, hit_ch_boss)
                if eff_leech_chaos_frac > 0.0 and p1_dmg > 0.0:
                    l_insts.append((t_b + 1.0, p1_dmg * 0.25 * eff_leech_chaos_frac))
                # Final Strike creates a new SA-sourced Shade (40% less dur w/ Overabundance II) & repeats ready Shades (`Shadow_Assault.txt:16,40-43`)!
                if is_final_b:
                    _spawn_sh(t_b, from_sa=True)
                    n_sh_act = 0
                    for sh_e in active_shades_b:
                        if sh_e[1] <= t_b + 1e-9:
                            n_sh_act += 1
                            sh_e[1] = t_b + shade_dash_dt_boss
                    if n_sh_act > 0:
                        s1_dmg, _, _, _ = _compute_single_hit(
                            ad_mult=sh_ad,
                            is_ambush=False,
                            is_player=False,
                            unb_on=unb_on,
                            whisp_on=False,
                            dark_stacks=0,
                            hit_ch=hit_ch_boss,
                            ce=ce_boss,
                            mon_res=cur_mon_res_b,
                            target_ar=mon_ar_boss_eff,
                            apply_cc=False,
                            ice_bite_on=ib_on_b,
                            apply_exec_boss=True,
                        )
                        b_dmg += (2 * n_sh_act) * s1_dmg
                        if je_max_shards > 0 and je_shards > 0 and t_b <= je_expire_t + 1e-9:
                            _je_sh_sh = je_sh_dmg_per_shard_boss_ew if ew_on_b else je_sh_dmg_per_shard_boss
                            b_dmg += float(2 * n_sh_act) * float(je_shards) * _je_sh_sh
                        _extract_spec_impales(t_b, (2 * n_sh_act) * shade_ext_per_hit)
                        if ho_chayula_active and hoc_decay_per_hit > 0.0:
                            boss_decay_cur += float(2 * n_sh_act) * hoc_decay_per_hit
                # Paid Elemental Expression trigger on Melee Crit (0.25s CD)
                if use_ee and t_b >= ee_ready:
                    p_any_crit = 1.0 - (1.0 - ce_boss.effective_crit_chance) ** n_hits
                    if p_any_crit > 0.0:
                        exp_ee_cost = ee_cost * p_any_crit
                        if m_cur >= ee_cost:
                            m_cur -= exp_ee_cost
                            min_m = min(min_m, m_cur)
                            b_spend += exp_ee_cost
                            b_paid["elemental_expression"] += 1
                            b_dmg += p_any_crit * _compute_ee_hit(
                                boss=True, unb_on=unb_on, hit_ch=hit_ch_boss, ce=ce_ee_boss, mon_res=cur_mon_res_b
                            )
                            ee_ready = t_b + ee_cd_s
                        else:
                            b_oom += 1
                            b_failed["elemental_expression"] += 1
            else:
                b_oom += 1
                b_failed["shadow_assault"] += 1
                c_idx = 0

            step_dt = min(dt_strike_b, boss_T - t_b)
            _adv_time(step_dt)
            if b_dmg_25s is None and t_b >= burst_T - 1e-9:
                b_dmg_25s = b_dmg
            if b_dmg_60s is None and t_b >= boss_T_bench - 1e-9:
                b_dmg_60s = b_dmg
                b_oom_60s = b_oom

        return {
            "boss_dps": (b_dmg_60s if b_dmg_60s is not None else b_dmg) / min(boss_T, boss_T_bench),
            "boss_dps_25s": (b_dmg_25s if b_dmg_25s is not None else b_dmg) / min(boss_T, burst_T),
            "boss_dps_120s": b_dmg / boss_T,
            "min_mana_pct": 100.0 * min_m / max(1.0, float(mana)),
            "oom": b_oom,
            "oom_60s": b_oom_60s if b_oom_60s is not None else b_oom,
            "paid": dict(b_paid),
            "failed": dict(b_failed),
            "spend_tot": b_spend,
            "rec_tot": b_rec,
            "leech_tot": b_leech,
            "flask_uses": fl_uses,
        }

    boss_res_empty = _run_camp_boss_timeline(prebuilt_opener=False, window_s=boss_T_durable, flask_cap=flask_max_uses)
    boss_dps = boss_res_empty["boss_dps"]
    boss_dps_25s = boss_res_empty["boss_dps_25s"]
    boss_dps_120s = boss_res_empty["boss_dps_120s"]
    boss_min_mana_pct = boss_res_empty["min_mana_pct"]
    boss_oom = boss_res_empty["oom"]
    boss_oom_60s = boss_res_empty["oom_60s"]
    boss_paid = boss_res_empty["paid"]
    boss_failed = boss_res_empty["failed"]
    boss_spend_tot = boss_res_empty["spend_tot"]
    boss_rec_tot = boss_res_empty["rec_tot"]
    boss_leech_tot = boss_res_empty["leech_tot"]
    flask_uses = boss_res_empty["flask_uses"]

    # Bounded 120s no-flask recovery check (flasks completely disabled over full 120.0s; bounded window, not indefinite!)
    boss_res_noflask = _run_camp_boss_timeline(prebuilt_opener=False, window_s=boss_T_durable, flask_cap=0)
    steady_no_flask_oom = int(boss_res_noflask["oom"])
    steady_no_flask_sustain_ok = steady_no_flask_oom == 0

    # Charged opener check (full Darkness + 100 Glory) over FULL 120s finite-flask when Eclipse is equipped!
    if has_eclipse:
        boss_res_charged = _run_camp_boss_timeline(
            prebuilt_opener=True, window_s=boss_T_durable, flask_cap=flask_max_uses
        )
        prebuilt_100_glory_boss_dps: int | None = int(mech.lua_round(boss_res_charged["boss_dps"]))
        prebuilt_100_glory_120s_oom = int(boss_res_charged["oom"])
    else:
        prebuilt_100_glory_boss_dps = None
        prebuilt_100_glory_120s_oom = 0

    # 8. Separate Event-Driven PACK / CLEAR Simulation (6 packs x 5 Act-level normal monsters + 4 tough packs)
    # Supports independent Blade of Night (default, Act 1 Lv6+ through Act 6) OR Shadow Assault clear!
    n_packs = 6
    pack_size = 5
    pack_dist_m = 14.0
    ms_mult = max(0.5, 1.0 + (g.get("move_speed", 0.0) + agg["move_speed"]) / 100.0)
    t_travel = pack_dist_m / (4.0 * ms_mult)
    global_aoe_c_mult = max(0.25, 1.0 + agg["inc_aoe"] / 100.0)
    sa_aoe_inc_add = 45.0 if has_mag2 else (35.0 if has_mag1 else 0.0)  # `Magnified_Area_I/II.txt:76-78`: 35%/45% AoE
    sa_aoe_c_mult = max(0.25, (1.0 + (agg["inc_aoe"] + sa_aoe_inc_add) / 100.0) * (0.50 if has_conc_area else 1.0))
    her_aoe_inc_add = (
        45.0 if "Magnified Area II" in camp_herald_sups else (35.0 if "Magnified Area I" in camp_herald_sups else 0.0)
    )
    her_aoe_c_mult = max(0.25, 1.0 + (agg["inc_aoe"] + her_aoe_inc_add) / 100.0)
    r_sa_c_m = 1.15 * math.sqrt(sa_aoe_c_mult)
    w_sa_dash_c_m = 0.70 * math.sqrt(sa_aoe_c_mult)
    r_ee_c_m = 2.10 * math.sqrt(global_aoe_c_mult)
    r_hoi_c_m = 1.60 * math.sqrt(her_aoe_c_mult)  # `Herald_of_Ice.txt:125-127`: 1.6m base at 0Q + linked Mag Area I/II
    r_hoa_c_m = 1.20 * math.sqrt(her_aoe_c_mult)  # `Herald_of_Ash.txt:57`: 1.2m base + linked Mag Area I/II
    r_hoc_c_m = 2.00 * math.sqrt(her_aoe_c_mult)  # `Herald_of_Chayula.txt:78-79`: 2.0m base at 0Q
    dt_clear_final = 1.0 / aps_clear
    dt_clear_nonfinal = 1.0 / aps_clear_nonfinal

    # Independent Blade of Night support profile, cost, dual-wield Ambush/Normal speeds, AoE & Grasp damage
    bon_sup_set = set(bon_sups)
    bon_has_eff2 = "Efficiency II" in bon_sup_set
    bon_has_eff1 = "Efficiency I" in bon_sup_set
    bon_has_cc2 = "Close Combat II" in bon_sup_set
    bon_has_cc1 = "Close Combat I" in bon_sup_set
    bon_has_ea2 = "Elemental Armament II" in bon_sup_set
    bon_has_ea1 = "Elemental Armament I" in bon_sup_set
    bon_has_ele_focus = "Elemental Focus" in bon_sup_set
    bon_has_cold_att = "Cold Attunement" in bon_sup_set
    bon_has_light_att = "Lightning Attunement" in bon_sup_set
    bon_has_brut1 = "Brutality I" in bon_sup_set
    bon_has_brut2 = "Brutality II" in bon_sup_set
    bon_has_pure_brut = "Pure Brutality" in bon_sup_set
    bon_has_heft = "Heft" in bon_sup_set
    bon_has_exec3 = "Execute III" in bon_sup_set
    bon_has_biting2 = "Biting Frost II" in bon_sup_set
    bon_has_freeze = "Freeze" in bon_sup_set
    cold_rolls = {}
    bon_frz_more_c = 1.50 if bon_has_freeze else 1.0
    bon_has_ib2 = "Ice Bite II" in bon_sup_set
    bon_has_rapid2 = "Rapid Attacks II" in bon_sup_set
    bon_has_rapid1 = "Rapid Attacks I" in bon_sup_set
    bon_has_heavy = "Heavy Swing" in bon_sup_set
    bon_has_chaos_att = "Chaos Attunement" in bon_sup_set
    bon_has_mag1 = "Magnified Area I" in bon_sup_set
    bon_has_mag2 = "Magnified Area II" in bon_sup_set
    bon_has_exec2 = "Execute II" in bon_sup_set
    bon_has_embitter = "Embitter" in bon_sup_set
    bon_has_momentum = "Momentum" in bon_sup_set
    bon_can_ail = (not bon_has_ele_focus) and (not bon_has_biting2)

    bon_cost = 0.0
    bon_dt_amb_c = dt_clear_final
    bon_dt_norm_c = dt_clear_nonfinal
    bon_aoe_c_mult = global_aoe_c_mult
    r_bon_amb_c_m = 2.15 * math.sqrt(bon_aoe_c_mult)
    r_bon_norm_c_m = 1.55 * math.sqrt(bon_aoe_c_mult)
    r_grasp_c_m = 1.80 * math.sqrt(bon_aoe_c_mult)
    bon_amb_1w = bon_amb_phys = bon_amb_cold = bon_amb_light = 0.0
    bon_amb_1w_ib = bon_amb_phys_ib = bon_amb_cold_ib = 0.0
    bon_norm_1w = bon_norm_phys = bon_norm_cold = bon_norm_light = 0.0
    bon_norm_1w_ib = bon_norm_phys_ib = bon_norm_cold_ib = 0.0
    grasp_hit_c = grasp_cold_c = grasp_hit_c_ib = grasp_cold_c_ib = 0.0
    ce_bon_clear = mech.effective_crit_expectation(p_crit, hit_ch_clear, cdb, inevitable=False, accuracy_check=True)

    if eff_clear_mode == "blade_of_night":
        bon_base_cost = float(v10.BON_MANA.get(bon_lv, 20))
        bon_sup_cost_m = (
            (1.20 if (bon_has_cc2 or bon_has_cc1) else 1.0)
            * (1.20 if (bon_has_ea2 or bon_has_ea1) else 1.0)
            # `Heavy_Swing.txt` / GGPK `sup_str.lua:4498-4528`: no manaMultiplier (100%)
            * (1.20 if bon_has_chaos_att else 1.0)
            * (1.20 if (bon_has_brut1 or bon_has_brut2 or bon_has_pure_brut) else 1.0)
            * (1.20 if bon_has_heft else 1.0)
            * (1.20 if bon_has_biting2 else 1.0)
            * (1.20 if bon_has_momentum else 1.0)
            * (1.30 if (bon_has_mag1 or bon_has_mag2) else 1.0)
            * (1.20 if bon_has_freeze else 1.0)
            * (1.10 if (bon_has_exec2 or bon_has_exec3) else 1.0)
        )
        bon_more_cost = 0.60 if bon_has_eff2 else (0.70 if bon_has_eff1 else 1.0)
        bon_cost = max(
            1.0,
            _pob2_staged_mana_cost(
                bon_base_cost,
                bon_sup_cost_m,
                inc_pct=agg["mana_cost_inc"],
                more_cost_mult=bon_more_cost,
                cost_eff_pct=cost_eff_tot,
            ),
        )
        # Priority-1 `Blade_of_Night.txt:66-135`: 80% base AS; Ambush +40% more AS (2 DW hits @ 0.65x);
        # Normal Strike while DW +30% more AS (1 hit @ 1.00x).
        bon_rapid_inc = 20.0 if bon_has_rapid2 else (15.0 if bon_has_rapid1 else 0.0)
        bon_as_inc = as_inc_base_clear + bon_rapid_inc
        bon_as_more_sup = 0.90 if bon_has_heavy else 1.0
        bon_aps_amb_c = max(
            0.5, float(g_raw["weapon_aps"]) * max(0.2, 1.0 + bon_as_inc / 100.0) * bon_as_more_sup * 0.80 * 1.40
        )
        bon_aps_norm_c = max(
            0.5, float(g_raw["weapon_aps"]) * max(0.2, 1.0 + bon_as_inc / 100.0) * bon_as_more_sup * 0.80 * 1.30
        )
        bon_dt_amb_c = 1.0 / bon_aps_amb_c
        bon_dt_norm_c = 1.0 / bon_aps_norm_c
        bon_aoe_inc_add = 45.0 if bon_has_mag2 else (35.0 if bon_has_mag1 else 0.0)
        bon_aoe_c_mult = max(0.25, 1.0 + (agg["inc_aoe"] + bon_aoe_inc_add) / 100.0)
        r_bon_amb_c_m = 2.15 * math.sqrt(bon_aoe_c_mult)
        r_bon_norm_c_m = 1.55 * math.sqrt(bon_aoe_c_mult)
        r_grasp_c_m = 1.80 * math.sqrt(bon_aoe_c_mult)

        bon_ad_c = float(v10.BON_AD.get(bon_lv, v10.BON_AD[max(v10.BON_AD)]))
        grasp_ad_c = float(v10.GRASP_AD.get(bon_lv, v10.GRASP_AD[max(v10.GRASP_AD)]))
        bon_ele_more = (
            (1.25 if bon_has_ea2 else (1.20 if bon_has_ea1 else 1.0))
            * (1.25 if bon_has_ele_focus else 1.0)
            * ec_ele_more
            * (0.50 if (bon_has_brut1 or bon_has_brut2) else 1.0)
            * (0.0 if bon_has_pure_brut else 1.0)
        )
        # Conservative area average matching endgame `sim.py:6732` (`Close_Combat_I/II.txt`: 20%/30% <=1m, 0% >=3.5m)
        bon_cc_more = (1.15 if bon_has_cc2 else (1.10 if bon_has_cc1 else 1.0)) * ma_finisher_more
        bon_phys_more = (1.35 if bon_has_heavy else 1.0) * (1.30 if bon_has_pure_brut else 1.0) * archon_pc_more
        inc_grasp_base = (
            agg["inc_attack"] + agg["inc_dagger"] + agg["inc_area"] + camp_inc_generic + camp_inc_while_herald
        )

        def _compute_camp_bon_hit(
            ad_mult: float,
            *,
            is_ambush: bool,
            is_grasp: bool,
            extra_more: float = 1.0,
            ice_bite_on: bool = False,
        ) -> tuple[float, float, float, float]:
            """Return ``(total_hit, landed_phys, landed_cold, landed_light)`` for campaign BoN or Grasp."""
            eff_ib = bool(bon_has_ib2 and ice_bite_on)
            lun_conv = bool(is_ambush and (not is_grasp) and has_lunaris)
            gfa_b = {
                "physical": (0.30 if bon_has_brut2 else (0.25 if bon_has_brut1 else 0.0)),
                "cold": (agg["extra_cold"] / 100.0 + (0.25 if bon_has_cold_att else 0.0) + (0.30 if eff_ib else 0.0)),
                "lightning": agg["extra_light"] / 100.0 + (0.25 if bon_has_light_att else 0.0),
                "fire": agg["extra_fire"] / 100.0,
                "chaos": agg["extra_chaos"] / 100.0 + camp_chayula_extra_chaos + (0.20 if bon_has_chaos_att else 0.0),
            }
            if bon_has_embitter:
                gfa_b = {
                    "physical": gfa_b["physical"],
                    "cold": gfa_b["cold"] + gfa_b["lightning"] + gfa_b["fire"] + gfa_b["chaos"],
                    "lightning": 0.0,
                    "fire": 0.0,
                    "chaos": 0.0,
                }
            _b_max_b = dict(base_max)
            if bon_has_heft:
                _b_max_b["physical"] = _b_max_b["physical"] * 1.30
            b_pipe = mech.resolve_damage_pipeline(
                dict(base_min),
                _b_max_b,
                skill_conv={"physical": {"cold": 1.0}} if lun_conv else None,
                gain_from_all=gfa_b,
                round_endpoints=False,
            )
            inc_b = inc_grasp_base if is_grasp else inc_atk
            p_c = ce_bon_clear.effective_crit_chance
            nc_w = max(0.0, 1.0 - p_c)
            cr_w = max(0.0, p_c)
            cr_m = 1.0 + cdb
            target_ar_cl = mon_ar * 0.75
            tot = p_land = c_land = l_land = 0.0
            for dt_k in mech.DAMAGE_TYPES:
                lo = b_pipe.post_conversion_min[dt_k] + b_pipe.gained_min[dt_k]
                hi = b_pipe.post_conversion_max[dt_k] + b_pipe.gained_max[dt_k]
                if lo <= 0.0 and hi <= 0.0:
                    continue
                avg_v = (
                    (lo + (2.0 / 3.0) * (hi - lo))
                    if (is_ambush and (not is_grasp) and has_lucky_amb)
                    else (0.5 * (lo + hi))
                )
                if dt_k == "physical":
                    inc_t = max(0.0, 1.0 + (inc_b + agg["inc_phys"]) / 100.0)
                    d_nc = avg_v * inc_t * ad_mult * bon_cc_more * extra_more * bon_phys_more
                    d_cr = d_nc * cr_m
                    rm_nc = 1.0 - mech.enemy_armour_reduction(target_ar_cl, max(1.0, d_nc))
                    rm_cr = 1.0 - mech.enemy_armour_reduction(target_ar_cl, max(1.0, d_cr))
                    dmg = hit_ch_clear * (nc_w * d_nc * rm_nc + cr_w * d_cr * rm_cr)
                    p_land += dmg
                elif dt_k == "chaos":
                    inc_t = max(0.0, 1.0 + (inc_b + agg["inc_chaos"]) / 100.0)
                    d_nc = avg_v * inc_t * ad_mult * bon_cc_more * extra_more
                    dmg = hit_ch_clear * d_nc * ce_bon_clear.damage_multiplier
                else:
                    el_key = {"cold": "inc_cold", "fire": "inc_fire", "lightning": "inc_light"}[dt_k]
                    her_el_bonus = {"cold": camp_hoi_cold, "fire": camp_hoa_fire, "lightning": camp_hot_light}[dt_k]
                    inc_t = max(0.0, 1.0 + (inc_b + agg["inc_ele"] + agg[el_key] + her_el_bonus) / 100.0)
                    ca_pen = (0.50 if (bon_has_cold_att and dt_k in ("fire", "lightning")) else 1.0) * (
                        0.50 if (bon_has_light_att and dt_k in ("cold", "fire")) else 1.0
                    )
                    d_nc = avg_v * inc_t * ad_mult * bon_cc_more * extra_more * bon_ele_more * ca_pen
                    d_cr = d_nc * cr_m
                    rm_nc = 1.0 - mech.effective_penetration_res(mon_res_clear, agg.get("pen_ele", 0.0) / 100.0)
                    res_cr = 0.0 if use_sunder else mon_res_clear
                    rm_cr = 1.0 - mech.effective_penetration_res(res_cr, agg.get("pen_ele", 0.0) / 100.0)
                    dmg = hit_ch_clear * (nc_w * d_nc * rm_nc + cr_w * d_cr * rm_cr)
                    if dt_k == "cold":
                        c_land += dmg
                        if not is_grasp and not ice_bite_on and avg_v > 0:
                            cold_rolls[is_ambush] = {
                                f"{kind}_{roll}": value * endpoint / avg_v
                                for kind, value in (("noncrit", d_nc * rm_nc), ("crit", d_cr * rm_cr))
                                for roll, endpoint in (("min", lo), ("mean", avg_v), ("max", hi))
                            }
                    elif dt_k == "lightning":
                        l_land += dmg
                tot += dmg
            return tot, p_land, c_land, l_land

        bon_amb_1w, bon_amb_phys, bon_amb_cold, bon_amb_light = _compute_camp_bon_hit(
            bon_ad_c * 0.65, is_ambush=True, is_grasp=False, extra_more=1.0, ice_bite_on=False
        )
        bon_norm_1w, bon_norm_phys, bon_norm_cold, bon_norm_light = _compute_camp_bon_hit(
            bon_ad_c, is_ambush=False, is_grasp=False, extra_more=1.0, ice_bite_on=False
        )
        grasp_hit_c, _, grasp_cold_c, _ = _compute_camp_bon_hit(
            grasp_ad_c, is_ambush=False, is_grasp=True, extra_more=1.0, ice_bite_on=False
        )
        if bon_has_ib2:
            bon_amb_1w_ib, bon_amb_phys_ib, bon_amb_cold_ib, _ = _compute_camp_bon_hit(
                bon_ad_c * 0.65, is_ambush=True, is_grasp=False, extra_more=1.0, ice_bite_on=True
            )
            bon_norm_1w_ib, bon_norm_phys_ib, bon_norm_cold_ib, _ = _compute_camp_bon_hit(
                bon_ad_c, is_ambush=False, is_grasp=False, extra_more=1.0, ice_bite_on=True
            )
            grasp_hit_c_ib, _, grasp_cold_c_ib, _ = _compute_camp_bon_hit(
                grasp_ad_c, is_ambush=False, is_grasp=True, extra_more=1.0, ice_bite_on=True
            )
        else:
            bon_amb_1w_ib, bon_amb_phys_ib, bon_amb_cold_ib = bon_amb_1w, bon_amb_phys, bon_amb_cold
            bon_norm_1w_ib, bon_norm_phys_ib, bon_norm_cold_ib = bon_norm_1w, bon_norm_phys, bon_norm_cold
            grasp_hit_c_ib, grasp_cold_c_ib = grasp_hit_c, grasp_cold_c

    # Pre-compute SA clear single-hit tables (used when clear_skill_mode == "shadow_assault")
    sa_cold_rolls: dict[bool, dict[str, float]] = {}
    _sa_cr_amb: dict[str, float] = {}
    _sa_cr_norm: dict[str, float] = {}
    cl_p_amb, cl_p_phys, cl_p_cold, cl_p_light = _compute_single_hit(
        ad_mult=sa_ad,
        is_ambush=True,
        is_player=True,
        unb_on=False,
        whisp_on=False,
        dark_stacks=10,
        hit_ch=hit_ch_clear,
        ce=ce_clear,
        mon_res=mon_res_clear,
        target_ar=mon_ar * 0.75,
        ice_bite_on=False,
        cold_rolls_out=_sa_cr_amb,
    )
    cl_p_norm, cl_pn_phys, cl_pn_cold, cl_pn_light = _compute_single_hit(
        ad_mult=sa_ad,
        is_ambush=False,
        is_player=True,
        unb_on=False,
        whisp_on=False,
        dark_stacks=0,
        hit_ch=hit_ch_clear,
        ce=ce_clear,
        mon_res=mon_res_clear,
        target_ar=mon_ar * 0.75,
        ice_bite_on=False,
        cold_rolls_out=_sa_cr_norm,
    )
    if _sa_cr_amb:
        sa_cold_rolls[True] = _sa_cr_amb
    if _sa_cr_norm:
        sa_cold_rolls[False] = _sa_cr_norm
    cl_sh_dmg, _, cl_sh_cold, _ = _compute_single_hit(
        ad_mult=sh_ad,
        is_ambush=False,
        is_player=False,
        unb_on=False,
        whisp_on=False,
        dark_stacks=0,
        hit_ch=hit_ch_clear,
        ce=ce_clear,
        mon_res=mon_res_clear,
        target_ar=mon_ar * 0.75,
        apply_cc=False,
        ice_bite_on=False,
    )
    if has_ib2:
        cl_p_amb_ib, cl_p_phys_ib, cl_p_cold_ib, _ = _compute_single_hit(
            ad_mult=sa_ad,
            is_ambush=True,
            is_player=True,
            unb_on=False,
            whisp_on=False,
            dark_stacks=10,
            hit_ch=hit_ch_clear,
            ce=ce_clear,
            mon_res=mon_res_clear,
            target_ar=mon_ar * 0.75,
            ice_bite_on=True,
        )
        cl_p_norm_ib, cl_pn_phys_ib, cl_pn_cold_ib, _ = _compute_single_hit(
            ad_mult=sa_ad,
            is_ambush=False,
            is_player=True,
            unb_on=False,
            whisp_on=False,
            dark_stacks=0,
            hit_ch=hit_ch_clear,
            ce=ce_clear,
            mon_res=mon_res_clear,
            target_ar=mon_ar * 0.75,
            ice_bite_on=True,
        )
        cl_sh_dmg_ib, _, cl_sh_cold_ib, _ = _compute_single_hit(
            ad_mult=sh_ad,
            is_ambush=False,
            is_player=False,
            unb_on=False,
            whisp_on=False,
            dark_stacks=0,
            hit_ch=hit_ch_clear,
            ce=ce_clear,
            mon_res=mon_res_clear,
            target_ar=mon_ar * 0.75,
            apply_cc=False,
            ice_bite_on=True,
        )
    else:
        cl_p_amb_ib, cl_p_phys_ib, cl_p_cold_ib = cl_p_amb, cl_p_phys, cl_p_cold
        cl_p_norm_ib, cl_pn_phys_ib, cl_pn_cold_ib = cl_p_norm, cl_pn_phys, cl_pn_cold
        cl_sh_dmg_ib, cl_sh_cold_ib = cl_sh_dmg, cl_sh_cold

    # Herald single-hit damage values (ONLY if Spirit-paid AND trigger condition met; includes Apocalypse +8% Herald base crit & -30% generic!)
    camp_herald_crit_0 = min(
        1.0,
        ((float(g_raw["weapon_crit"]) + agg.get("herald_crit_chance", 0.0)) / 100.0)
        * max(0.0, 1.0 + agg["crit_chance_inc"] / 100.0),
    )
    camp_herald_ce = mech.effective_crit_expectation(
        camp_herald_crit_0, 1.0, cdb, inevitable=False, accuracy_check=False
    )
    camp_herald_inc_base = (
        agg["inc_attack"]
        + agg["inc_dagger"]
        + agg["inc_area"]
        + agg.get("herald_inc_dmg", 0.0)
        + camp_inc_generic
        + camp_inc_while_herald
    )
    camp_hoi_hit = 0.0
    camp_hot_hit = 0.0
    camp_hoa_overkill_frac = 0.0
    _camp_her_sups = set(camp_herald_sups)
    _camp_hoi_ad_table = {
        4: 0.93,
        5: 1.02,
        6: 1.10,
        7: 1.19,
        8: 1.27,
        9: 1.35,
        10: 1.44,
        11: 1.53,
        12: 1.63,
        13: 1.74,
        14: 1.86,
        15: 1.99,
        16: 2.14,
        17: 2.29,
        18: 2.47,
        19: 2.65,
        20: 2.86,
    }
    _camp_hot_ad_table = {
        4: 0.40,
        5: 0.44,
        6: 0.47,
        7: 0.51,
        8: 0.55,
        9: 0.58,
        10: 0.62,
        11: 0.66,
        12: 0.70,
        13: 0.75,
        14: 0.80,
        15: 0.85,
        16: 0.92,
        17: 0.98,
        18: 1.06,
        19: 1.14,
        20: 1.22,
    }

    def _compute_camp_herald_hit(ad_mult: float, target_el: str) -> float:
        her_ea_m = (
            1.25
            if "Elemental Armament II" in _camp_her_sups
            else (1.20 if "Elemental Armament I" in _camp_her_sups else 1.0)
        )
        her_ef_m = 1.25 if "Elemental Focus" in _camp_her_sups else 1.0
        her_ca = 0.25 if "Cold Attunement" in _camp_her_sups else 0.0
        her_la = 0.25 if "Lightning Attunement" in _camp_her_sups else 0.0
        her_cha = 0.20 if "Chaos Attunement" in _camp_her_sups else 0.0
        less_nc = 0.50 if "Cold Attunement" in _camp_her_sups else 1.0
        less_nl = 0.50 if "Lightning Attunement" in _camp_her_sups else 1.0
        ele_more_h = her_ea_m * her_ef_m
        h_pipe = mech.resolve_damage_pipeline(
            dict(base_min),
            dict(base_max),
            skill_conv={"physical": {target_el: 1.0}},
            gain_from_all={
                "cold": agg["extra_cold"] / 100.0 + her_ca,
                "lightning": agg["extra_light"] / 100.0 + her_la,
                "fire": agg["extra_fire"] / 100.0,
                "chaos": agg["extra_chaos"] / 100.0 + her_cha,
            },
            round_endpoints=False,
        )
        tot_h = 0.0
        p_c = camp_herald_ce.effective_crit_chance
        nc_w = max(0.0, 1.0 - p_c)
        cr_w = max(0.0, p_c)
        cr_m = 1.0 + cdb
        for dt_k in mech.DAMAGE_TYPES:
            lo = h_pipe.post_conversion_min[dt_k] + h_pipe.gained_min[dt_k]
            hi = h_pipe.post_conversion_max[dt_k] + h_pipe.gained_max[dt_k]
            if lo <= 0.0 and hi <= 0.0:
                continue
            avg_v = 0.5 * (lo + hi)
            if dt_k == "physical":
                continue  # 100% converted to target_el
            if dt_k == "chaos":
                inc_t = max(0.0, 1.0 + (camp_herald_inc_base + agg["inc_chaos"]) / 100.0)
                tot_h += avg_v * inc_t * ad_mult * camp_herald_ce.damage_multiplier
            else:
                el_key = {"cold": "inc_cold", "fire": "inc_fire", "lightning": "inc_light"}[dt_k]
                her_el_bonus = {"cold": camp_hoi_cold, "fire": camp_hoa_fire, "lightning": camp_hot_light}[dt_k]
                inc_t = max(0.0, 1.0 + (camp_herald_inc_base + agg["inc_ele"] + agg[el_key] + her_el_bonus) / 100.0)
                att_pen = less_nl if dt_k == "cold" else (less_nc if dt_k == "lightning" else less_nc * less_nl)
                d_nc = avg_v * inc_t * ad_mult * ele_more_h * att_pen
                rm_nc = 1.0 - mech.effective_penetration_res(mon_res_clear, agg.get("pen_ele", 0.0) / 100.0)
                res_cr = 0.0 if use_sunder else mon_res_clear
                rm_cr = 1.0 - mech.effective_penetration_res(res_cr, agg.get("pen_ele", 0.0) / 100.0)
                tot_h += nc_w * d_nc * rm_nc + cr_w * d_nc * cr_m * rm_cr  # Can't be Evaded
        return tot_h

    # Match builder.py:1985 XML export: real max legal gem level at (lv, tot_str, tot_dex, tot_int, cap_override=20)
    if eff_herald == "ice":
        hoi_lv_real = gm.max_legal_gem_lv("Herald of Ice", lv, tot_str, tot_dex, tot_int, cap_override=20)
        if hoi_lv_real >= 4:
            camp_hoi_hit = _compute_camp_herald_hit(_camp_hoi_ad_table[min(20, hoi_lv_real)], "cold")
    elif eff_herald == "thunder":
        hot_lv_real = gm.max_legal_gem_lv("Herald of Thunder", lv, tot_str, tot_dex, tot_int, cap_override=20)
        if hot_lv_real >= 4:
            camp_hot_hit = _compute_camp_herald_hit(_camp_hot_ad_table[min(20, hot_lv_real)], "lightning")
    elif eff_herald == "ash" and "Elemental Focus" not in _camp_her_sups:
        hoa_lv_real = gm.max_legal_gem_lv("Herald of Ash", lv, tot_str, tot_dex, tot_int, cap_override=20)
        if hoa_lv_real >= 4:
            # Priority-1 `Herald_of_Ash.txt:58` Level Effect: Lv4=33%, Lv5=34%, ..., Lv20=49% -> (29 + lv)%
            # Apply 50% less Fire damage from Lightning Attunement / Cold Attunement if socketed on Herald of Ash.
            _camp_hoa_less = (0.50 if "Lightning Attunement" in _camp_her_sups else 1.0) * (
                0.50 if "Cold Attunement" in _camp_her_sups else 1.0
            )
            camp_hoa_overkill_frac = ((29.0 + float(min(20, hoa_lv_real))) / 100.0) * _camp_hoa_less
    # Herald of Blood (`Herald_of_Blood.txt`: 15% of enemy max life as Physical AoE in 1.8m on Bleeding enemy kill)
    camp_hob_life_frac = 0.0
    if eff_herald == "blood":
        _hob_inc = max(
            0.0, 1.0 + (agg["inc_phys"] + agg["inc_area"] + agg["herald_inc_dmg"] + camp_inc_generic) / 100.0
        )
        _hob_sup = (1.30 if "Brutality II" in _camp_her_sups else 1.0) * (1.15 if "Heft" in _camp_her_sups else 1.0)
        camp_hob_life_frac = 0.15 * _hob_inc * _hob_sup
    r_hob_c_m = 1.80 * math.sqrt(her_aoe_c_mult)

    cl_ee_hit = _compute_ee_hit(unb_on=False, hit_ch=hit_ch_clear, ce=ce_ee_clear, mon_res=mon_res_clear)

    # Shared discrete enemy-by-enemy pack clear simulator matching Endgame Fix 1 (PR #73) methodology:
    # 8-enemy campaign packs (1 Magic 2.0x leader + 7 White 1.0x = 9.0x mon_life) across 3 geometries:
    # 50% standard (~2.0m), 25% spread (1.40x, ~2.8m), and 25% wide_scattered (off-axis stragglers to ~3.1m),
    # plus tough 7-mob Rare packs!
    _CAMP_STD_PACK_TEMPLATE: tuple[tuple[str, float, float, float, float], ...] = (
        ("magic", 2.0, 2.0, 0.00, 0.00),
        ("white", 1.0, 1.0, -1.00, 0.55),
        ("white", 1.0, 1.0, 1.00, 0.55),
        ("white", 1.0, 1.0, 0.00, -1.05),
        ("white", 1.0, 1.0, -1.20, -0.45),
        ("white", 1.0, 1.0, 1.20, -0.45),
        ("white", 1.0, 1.0, -1.65, 1.05),
        ("white", 1.0, 1.0, 1.65, -1.15),
    )
    _CAMP_SPREAD_SCALE = 1.40
    _CAMP_SPREAD_PACK_TEMPLATE: tuple[tuple[str, float, float, float, float], ...] = tuple(
        (rar, hm, am, round(px * _CAMP_SPREAD_SCALE, 4), round(py * _CAMP_SPREAD_SCALE, 4))
        for rar, hm, am, px, py in _CAMP_STD_PACK_TEMPLATE
    )
    _CAMP_SCATTERED_PACK_TEMPLATE: tuple[tuple[str, float, float, float, float], ...] = (
        ("magic", 2.0, 2.0, 0.65, 0.50),
        ("white", 1.0, 1.0, -1.85, 1.20),
        ("white", 1.0, 1.0, 2.05, -0.85),
        ("white", 1.0, 1.0, -1.05, -1.35),
        ("white", 1.0, 1.0, 1.20, 2.05),
        ("white", 1.0, 1.0, -2.65, -0.35),
        ("white", 1.0, 1.0, 2.85, 1.00),
        ("white", 1.0, 1.0, -2.05, -2.25),
    )
    pack_size = len(_CAMP_STD_PACK_TEMPLATE)
    _CAMP_TOUGH_PACK_TEMPLATE: tuple[tuple[str, float, float, float, float], ...] = (
        ("rare", 8.0, 4.0, 0.00, 0.00),
        ("magic", 2.5, 2.0, -0.95, 0.60),
        ("magic", 2.5, 2.0, 0.95, 0.60),
        ("white", 1.0, 1.0, 0.00, -1.15),
        ("white", 1.0, 1.0, -1.15, -0.40),
        ("white", 1.0, 1.0, -1.85, 1.05),
        ("white", 1.0, 1.0, 1.85, -1.05),
    )

    def _run_camp_pack_sim(
        pack_template: tuple[tuple[str, float, float, float, float], ...],
        n_pk: int,
        max_swings: int,
        *,
        reset_mode: Literal["break_on_use", "non_ambush_only", "never"] = shroud_reset_mode,
        entry_dist_m: float = bon_entry_dist_m,
        freeze_threshold_scale: float = 1.0,
        hp_scale: float = 1.0,
    ) -> dict:
        if _USE_CPP_CAMP_PACK and (not _camp_needs_py_pack) and (_inv_accel._load_combat_accel() is not None):
            _ct_arr, _ct_n = _inv_accel.pack_enemy_template(pack_template)
            _cpinp = _inv_accel.CampPackInput(
                n_tmpl=_ct_n,
                tmpl_cap=len(_ct_arr),
                n_pk=int(n_pk),
                max_swings=int(max_swings),
                clear_mode=2
                if eff_clear_mode == "whirling_blades"
                else (1 if eff_clear_mode == "blade_of_night" else 0),
                herald_mode=_inv_accel._HERALD_MAP.get(eff_herald, 0),
                reset_mode=_inv_accel._RESET_MAP.get(reset_mode, 0),
                ho_chayula_active=1 if ho_chayula_active else 0,
                compensated_sum=1 if _inv_accel._USE_COMPENSATED_SUM else 0,
                entry_dist_m=float(entry_dist_m),
                freeze_threshold_scale=float(freeze_threshold_scale),
                hp_scale=float(hp_scale),
                t_travel=float(t_travel),
                camp_move_mps=float(4.0 * ms_mult),
                mon_life=float(mon_life),
                mon_ail_thr=float(mon_ail_thr),
                mon_poise_thr=float(mon_poise_thr),
                mon_res_clear=float(mon_res_clear),
                camp_frz_mult=float(camp_frz_mult),
                shock_chance_mult=max(0.1, 1.0 + agg["shock_chance_inc"] / 100.0),
                freeze_dmg_scale=sc._FREEZE_DMG_SCALE,
                shock_chance_mult_c=sc._SHOCK_CHANCE_MULT,
                leech_hit_cap=float(mech.LEECH_HIT_DAMAGE_CAP),
                leech_res_mod=max(1.0 - mech.monster_leech_resistance(lv), 0.0),
                mana=float(mana),
                mreg_full_s=float(mreg_full_s),
                mreg_low_s=float(mreg_low_s),
                flask_dur_s=float(flask_dur_s),
                flask_mps=float(flask_mps),
                flask_max_uses=-1 if flask_max_uses is None else int(flask_max_uses),
                leech_frac=float(leech_frac),
                leech_amt_m=float(leech_amt_m),
                hit_ch_clear=float(hit_ch_clear),
                max_dark=int(max_dark),
                shades_lim=int(shades_lim),
                shade_dur_sa_s=float(shade_dur_sa_s),
                shade_dur_shroud_s=float(shade_dur_shroud_s),
                shroud_max_uses=int(shroud_max_uses),
                shroud_cd_s=float(shroud_cd_s),
                shroud_cost=float(shroud_cost),
                shroud_dt_clear=float(shroud_dt_clear),
                has_lunaris=1 if has_lunaris else 0,
                has_ib2=1 if has_ib2 else 0,
                has_ele_focus=1 if has_ele_focus else 0,
                has_cresc_any=1 if has_cresc_any else 0,
                has_cresc2=1 if has_cresc2 else 0,
                bon_can_ail=1 if bon_can_ail else 0,
                bon_has_ib2=1 if bon_has_ib2 else 0,
                bon_has_exec2=1 if bon_has_exec2 else 0,
                bon_has_momentum=1 if bon_has_momentum else 0,
                bon_frz_more_c=float(bon_frz_more_c),
                bon_cost=float(bon_cost),
                bon_dt_amb_c=float(bon_dt_amb_c),
                bon_dt_norm_c=float(bon_dt_norm_c),
                r_bon_amb_c_m=float(r_bon_amb_c_m),
                r_bon_norm_c_m=float(r_bon_norm_c_m),
                r_grasp_c_m=float(r_grasp_c_m),
                bon_amb_1w=float(bon_amb_1w),
                bon_amb_1w_ib=float(bon_amb_1w_ib),
                bon_amb_phys=float(bon_amb_phys),
                bon_amb_phys_ib=float(bon_amb_phys_ib),
                bon_amb_cold=float(bon_amb_cold),
                bon_amb_cold_ib=float(bon_amb_cold_ib),
                bon_amb_light=float(bon_amb_light),
                bon_norm_1w=float(bon_norm_1w),
                bon_norm_1w_ib=float(bon_norm_1w_ib),
                bon_norm_phys=float(bon_norm_phys),
                bon_norm_phys_ib=float(bon_norm_phys_ib),
                bon_norm_cold=float(bon_norm_cold),
                bon_norm_cold_ib=float(bon_norm_cold_ib),
                bon_norm_light=float(bon_norm_light),
                grasp_hit_c=float(grasp_hit_c),
                grasp_hit_c_ib=float(grasp_hit_c_ib),
                grasp_cold_c=float(grasp_cold_c),
                grasp_cold_c_ib=float(grasp_cold_c_ib),
                sa_cost=float(sa_cost),
                dt_clear_final=float(dt_clear_final),
                dt_clear_nonfinal=float(dt_clear_nonfinal),
                shade_dash_dt_clear=float(shade_dash_dt_clear),
                r_sa_c_m=float(r_sa_c_m),
                w_sa_dash_c_m=float(w_sa_dash_c_m),
                cl_p_amb=float(cl_p_amb),
                cl_p_amb_ib=float(cl_p_amb_ib),
                cl_p_phys=float(cl_p_phys),
                cl_p_phys_ib=float(cl_p_phys_ib),
                cl_p_cold=float(cl_p_cold),
                cl_p_cold_ib=float(cl_p_cold_ib),
                cl_p_light=float(cl_p_light),
                cl_p_norm=float(cl_p_norm),
                cl_p_norm_ib=float(cl_p_norm_ib),
                cl_pn_phys=float(cl_pn_phys),
                cl_pn_phys_ib=float(cl_pn_phys_ib),
                cl_pn_cold=float(cl_pn_cold),
                cl_pn_cold_ib=float(cl_pn_cold_ib),
                cl_pn_light=float(cl_pn_light),
                cl_sh_dmg=float(cl_sh_dmg),
                cl_sh_dmg_ib=float(cl_sh_dmg_ib),
                cl_sh_cold=float(cl_sh_cold),
                cl_sh_cold_ib=float(cl_sh_cold_ib),
                use_ee=1 if use_ee else 0,
                ee_cost=float(ee_cost),
                ee_cd_s=float(ee_cd_s),
                cl_ee_hit=float(cl_ee_hit),
                r_ee_c_m=float(r_ee_c_m),
                ce_bon_clear_crit=float(ce_bon_clear.effective_crit_chance)
                if eff_clear_mode == "blade_of_night"
                else 0.0,
                ce_clear_crit=float(ce_clear.effective_crit_chance),
                camp_hoi_hit=float(camp_hoi_hit),
                r_hoi_c_m=float(r_hoi_c_m),
                camp_hoa_overkill_frac=float(camp_hoa_overkill_frac),
                r_hoa_c_m=float(r_hoa_c_m),
                camp_hot_hit=float(camp_hot_hit),
                hoc_decay_per_hit=float(hoc_decay_per_hit),
                camp_hoc_dmg_per_decay=float(camp_hoc_dmg_per_decay),
                r_hoc_c_m=float(r_hoc_c_m),
                tmpl=_ct_arr,
            )
            _cpres = _inv_accel.run_camp_pack_cpp(_cpinp, bool(ho_chayula_active), tmpl_arr=_ct_arr)
            if _cpres is not None:
                return _cpres

        t_p = 0.0
        m_p = float(mana)
        min_m_p = m_p
        oom_p = 0
        spend_p = 0.0
        leech_tot_p = 0.0
        rec_tot_p = 0.0
        fl_end_p = -1.0
        fl_uses_p = 0
        leech_p: list[tuple[float, float]] = []
        paid_p: dict[str, int] = defaultdict(int)
        failed_p: dict[str, int] = defaultdict(int)
        ib_until_p = -1.0
        ee_ready_p = 0.0
        shades_p: list[list[float]] = []
        dark_p = 0.0
        prev_rem_p = 0
        earned_grasps_p = 0
        grasp_packs = 0
        secondary_packs = 0
        packs_failed_p = 0
        hot_bolts_p = 0
        # Persist Shroud uses, cooldown, and Stealth state across packs & travel (`Shroud.txt:13,24-25`, `Keywords.txt:7317-7329`)
        in_stealth_p = False
        shroud_uses_p = shroud_max_uses
        shroud_rech_p = 0.0
        shroud_resets_p = 0
        mom_procs_p = 0
        herald_ev_p = {
            "shatters": 0,
            "white_shatters": 0,
            "magic_shatters": 0,
            "packs_with_non_rare_shatter": 0,
            "damaging_ice_explosions": 0,
            "ice_hits": 0,
            "ash_overkills": 0,
            "damaging_ash_explosions": 0,
            "ash_hits": 0,
            "packs_with_herald_damage": 0,
            "thunder_bolts": 0.0,
            "blood_explosions": 0,
            "damaging_blood_explosions": 0,
            "blood_hits": 0,
            **(
                {
                    "chayula_explosions": 0,
                    "damaging_chayula_explosions": 0,
                    "chayula_hits": 0,
                    "chayula_decay_consumed": 0.0,
                    "packs_with_chayula_damage": 0,
                }
                if ho_chayula_active
                else {}
            ),
        }
        tot_hp_all = float(n_pk) * sum(hm for _, hm, _, _, _ in pack_template) * mon_life * hp_scale

        def _spawn_sh_p(now_t: float, *, from_sa: bool) -> None:
            shades_p.append([shade_dur_sa_s if from_sa else shade_dur_shroud_s, now_t])
            if len(shades_p) > shades_lim:
                shades_p.sort(key=lambda x: x[0])
                del shades_p[: len(shades_p) - shades_lim]

        def _adv_p(dt_s: float, enemies_ref: list[dict] | None = None) -> None:
            nonlocal t_p, m_p, min_m_p, fl_end_p, fl_uses_p, rec_tot_p, leech_tot_p
            nonlocal shroud_uses_p, shroud_rech_p
            if dt_s <= 0.0:
                return
            m_p, fl_end_p, fl_uses_p, rg, lg = _adv_mana(
                t_p, dt_s, m_p, fl_end_p, fl_uses_p, leech_p, max_flask_uses=flask_max_uses
            )
            min_m_p = min(min_m_p, m_p)
            rec_tot_p += rg
            leech_tot_p += lg
            # Advance Shroud cooldown across travel & combat ONLY when not in Stealth (`Keywords.txt:7317`)
            if not in_stealth_p and shroud_uses_p < shroud_max_uses:
                shroud_rech_p += dt_s
                while shroud_uses_p < shroud_max_uses and shroud_rech_p >= shroud_cd_s - 1e-9:
                    shroud_rech_p -= shroud_cd_s
                    shroud_uses_p += 1
                if shroud_uses_p >= shroud_max_uses:
                    shroud_rech_p = 0.0
            if enemies_ref is not None:
                for _e in enemies_ref:
                    if _e["hp"] > 1e-9 and _e["ignites"]:
                        _tick = mech.ignite_damage_over_interval(_e["ignites"], t_p, t_p + dt_s)
                        if _tick > 0:
                            _e["herald_damaged"] = True
                        _e["hp"] -= _tick
                        if _e["hp"] <= 1e-9:
                            _e["hp"] = 0.0
                            _e["overkill"] = 0.0
                            _e["killed_by"] = "ignite"
                            _e["herald_processed"] = True
            if shades_p:
                keep_s: list[list[float]] = []
                for se_p in shades_p:
                    se_p[0] -= dt_s
                    if se_p[0] > 1e-9:
                        keep_s.append(se_p)
                shades_p[:] = keep_s
            t_p += dt_s

        for _ in range(n_pk):
            if freeze_threshold_scale > hp_scale:
                ib_until_p = -1.0
            # Conservative Darkness Remnant pickup between packs (50% pickup, capped at 2 remnants/pack)
            if eff_clear_mode == "blade_of_night" and prev_rem_p > 0:
                rem_c = min(2.0, 0.50 * float(prev_rem_p))
                dark_p = min(float(max_dark), dark_p + 3.0 * rem_c)
            _adv_p(t_travel)
            enemies: list[dict] = [
                {
                    "rarity": rar,
                    "max_hp": hp_m * mon_life * hp_scale,
                    "hp": hp_m * mon_life * hp_scale,
                    "ail_th": ail_m * mon_ail_thr,
                    "poise_th": ail_m * mon_poise_thr * freeze_threshold_scale,
                    "x": px,
                    "y": py,
                    "engulfed": False,
                    "grasp_exploded": False,
                    "freeze_buildup": 0.0,
                    "frozen": False,
                    "chilled": False,
                    "killed_by": None,
                    "shock_prob": 0.0,
                    "bleed_prob": 0.0,
                    "blood_loss": 0.0,
                    "herald_processed": False,
                    "chayula_herald_processed": False,
                    "trampletoe_processed": False,
                    "frozen_spite_processed": False,
                    "decay": 0.0,
                    "overkill": 0.0,
                    "impales": 0,
                    "ignites": [],
                    "armour_broken_frac": 0.0,
                    "armour_break_until_t": -1.0,
                    "fully_broken_cl": False,
                    "fully_broken_until_t": -1.0,
                }
                for rar, hp_m, ail_m, px, py in pack_template
            ]
            pack_remnants = 0
            # Opener Shroud (ONLY when a cooldown use is ready and not already in Stealth; persists across packs!)
            if not in_stealth_p and shroud_uses_p >= 1:
                if m_p >= shroud_cost:
                    m_p -= shroud_cost
                    min_m_p = min(min_m_p, m_p)
                    spend_p += shroud_cost
                    paid_p["shroud_clear"] += 1
                    shroud_uses_p -= 1
                    _adv_p(shroud_dt_clear, enemies)
                    if eff_clear_mode != "blade_of_night":
                        _spawn_sh_p(t_p, from_sa=False)
                    dark_p = min(float(max_dark), dark_p + 10.0)
                    in_stealth_p = True
                else:
                    oom_p += 1
                    failed_p["shroud_clear"] += 1

            def _apply_camp_dmg(
                e: dict,
                dmg: float,
                src: str,
                cold_part: float = 0.0,
                *,
                frz_mult: float = camp_frz_mult,
            ) -> bool:
                if dmg <= 0.0 or e["hp"] <= 1e-9:
                    return False
                if src == "herald":
                    e["herald_damaged"] = True
                elif src == "grasp":
                    e["grasp_damaged"] = True
                applied = min(e["hp"], dmg)
                e["hp"] -= applied
                if ho_chayula_active and hoc_decay_per_hit > 0.0 and src in ("primary", "shade", "grasp"):
                    e["decay"] += hoc_decay_per_hit
                if cold_part > 0.0 and src != "herald":
                    e["freeze_buildup"] += mech.freeze_buildup_fraction(
                        cold_part, e["poise_th"], frz_mult, boss_threshold_mult=1.0
                    )
                    if e["freeze_buildup"] >= 1.0 - 1e-9:
                        e["frozen"] = True
                if e["hp"] <= 1e-9:
                    e["hp"] = 0.0
                    e["overkill"] = max(e["overkill"], dmg - applied)
                    e["killed_by"] = src
                    if src == "herald":
                        e["herald_processed"] = True
                        e["chayula_herald_processed"] = True
                    return True
                return False

            def _resolve_camp_grasps_and_heralds(now_t: float, _enemies: list[dict] = enemies) -> None:
                nonlocal pack_remnants, earned_grasps_p, ib_until_p, hot_bolts_p
                # A. Earned per-target Grasp of Darkness explosions (Blade of Night)
                if eff_clear_mode == "blade_of_night":
                    gq: list[dict] = []
                    for e in _enemies:
                        if e["engulfed"] and not e["grasp_exploded"]:
                            is_d = e["hp"] <= 1e-9
                            is_f = bon_can_ail and e["frozen"]
                            if is_f and bon_has_ib2:
                                ib_until_p = max(ib_until_p, now_t + 6.0)
                            if is_d or is_f:
                                e["grasp_exploded"] = True
                                gq.append(e)
                    while gq:
                        src_e = gq.pop(0)
                        pack_remnants += 1
                        earned_grasps_p += 1
                        g_h = grasp_hit_c_ib if (bon_has_ib2 and now_t <= ib_until_p) else grasp_hit_c
                        g_c = grasp_cold_c_ib if (bon_has_ib2 and now_t <= ib_until_p) else grasp_cold_c
                        for o in _enemies:
                            if o is src_e or o["hp"] <= 1e-9:
                                continue
                            if math.hypot(o["x"] - src_e["x"], o["y"] - src_e["y"]) <= r_grasp_c_m + 1e-9:
                                eff_gh = g_h * 1.50 if (bon_has_exec2 and o["hp"] <= 0.35 * o["max_hp"] + 1e-9) else g_h
                                _apply_camp_dmg(
                                    o,
                                    eff_gh,
                                    "grasp",
                                    cold_part=g_c * eff_gh / max(1e-9, g_h) if bon_can_ail else 0.0,
                                    frz_mult=camp_frz_mult * bon_frz_more_c,
                                )
                                if o["engulfed"] and not o["grasp_exploded"]:
                                    od = o["hp"] <= 1e-9
                                    of = bon_can_ail and o["frozen"]
                                    if of and bon_has_ib2:
                                        ib_until_p = max(ib_until_p, now_t + 6.0)
                                    if od or of:
                                        o["grasp_exploded"] = True
                                        gq.append(o)

                # B. Priority-1 Non-Herald Attack Herald death payoffs (Frozen enemies Shatter on non-Herald Attack kill;
                # Ash requires non-Herald Attack overkill >= 20% max life & ignites over elapsed combat time only!)
                if eff_herald != "none":
                    newly_dead = [
                        e
                        for e in _enemies
                        if e["hp"] <= 1e-9
                        and not e["herald_processed"]
                        and e["killed_by"] in ("primary", "shade", "grasp")
                    ]
                    for dead_e in newly_dead:
                        dead_e["herald_processed"] = True
                        if eff_herald == "ice" and camp_hoi_hit > 0.0:
                            if dead_e["frozen"]:
                                herald_ev_p["shatters"] += 1
                                if dead_e["rarity"] in ("white", "magic"):
                                    herald_ev_p[f"{dead_e['rarity']}_shatters"] += 1
                                hit_any_ice_c = False
                                for o in _enemies:
                                    if o["hp"] <= 1e-9:
                                        continue
                                    if math.hypot(o["x"] - dead_e["x"], o["y"] - dead_e["y"]) <= r_hoi_c_m + 1e-9:
                                        herald_ev_p["ice_hits"] += 1
                                        if not hit_any_ice_c:
                                            herald_ev_p["damaging_ice_explosions"] += 1
                                            hit_any_ice_c = True
                                        _apply_camp_dmg(o, camp_hoi_hit, "herald")
                        elif (
                            eff_herald == "ash"
                            and camp_hoa_overkill_frac > 0.0
                            and dead_e["overkill"] >= 0.20 * dead_e["max_hp"] - 1e-9
                        ):
                            herald_ev_p["ash_overkills"] += 1
                            # `Herald_of_Ash.txt:51-59` + `Keywords.txt:292,313-325`:
                            # ignites as though dealing (29+lv)% of overkill as unscalable Fire damage
                            # -> 20% of that Fire damage per second for 5.0s default duration (NO instant damage!).
                            fire_base = dead_e["overkill"] * camp_hoa_overkill_frac * (1.0 - mon_res_clear)
                            hit_any_ash_c = False
                            for o in _enemies:
                                if o["hp"] <= 1e-9:
                                    continue
                                if math.hypot(o["x"] - dead_e["x"], o["y"] - dead_e["y"]) <= r_hoa_c_m + 1e-9:
                                    herald_ev_p["ash_hits"] += 1
                                    if not hit_any_ash_c:
                                        herald_ev_p["damaging_ash_explosions"] += 1
                                        hit_any_ash_c = True
                                    o["ignites"].append((now_t, fire_base))
                        elif eff_herald == "thunder" and dead_e["shock_prob"] > 0.0:
                            hot_bolts_p = max(hot_bolts_p, round(3.0 * dead_e["shock_prob"]))
                        elif eff_herald == "blood" and camp_hob_life_frac > 0.0 and dead_e["bleed_prob"] > 0.0:
                            herald_ev_p["blood_explosions"] += 1
                            _hob_dmg = dead_e["max_hp"] * camp_hob_life_frac * dead_e["bleed_prob"]
                            hit_any_bl_c = False
                            for o in _enemies:
                                if o["hp"] <= 1e-9:
                                    continue
                                if math.hypot(o["x"] - dead_e["x"], o["y"] - dead_e["y"]) <= r_hob_c_m + 1e-9:
                                    herald_ev_p["blood_hits"] += 1
                                    if not hit_any_bl_c:
                                        herald_ev_p["damaging_blood_explosions"] += 1
                                        hit_any_bl_c = True
                                    _apply_camp_dmg(o, _hob_dmg, "herald")

                if ho_chayula_active and camp_hoc_dmg_per_decay > 0.0:
                    # 20-chain Herald of Chayula + Dreamer's Wrath proliferation (`Herald_of_Chayula.txt:100-119`)
                    _hoc_chains = 0
                    while _hoc_chains < 20:
                        newly_dead_hoc_c = [
                            e
                            for e in _enemies
                            if e["hp"] <= 1e-9 and not e["chayula_herald_processed"] and float(e["decay"]) > 1e-9
                        ]
                        if not newly_dead_hoc_c:
                            break
                        for dead_e in newly_dead_hoc_c:
                            if _hoc_chains >= 20:
                                break
                            dead_e["chayula_herald_processed"] = True
                            consumed_c = float(dead_e["decay"])
                            if consumed_c <= 1e-9:
                                continue
                            dead_e["decay"] = 0.0
                            _hoc_chains += 1
                            herald_ev_p["chayula_explosions"] += 1
                            herald_ev_p["chayula_decay_consumed"] += consumed_c
                            _hoc_dmg_c = consumed_c * camp_hoc_dmg_per_decay
                            hit_any_hoc_c = False
                            for o in _enemies:
                                if o["hp"] <= 1e-9:
                                    continue
                                if math.hypot(o["x"] - dead_e["x"], o["y"] - dead_e["y"]) <= r_hoc_c_m + 1e-9:
                                    herald_ev_p["chayula_hits"] += 1
                                    if not hit_any_hoc_c:
                                        herald_ev_p["damaging_chayula_explosions"] += 1
                                        hit_any_hoc_c = True
                                    _apply_camp_dmg(o, _hoc_dmg_c, "herald")

            c_idx_p = 0
            px_p, py_p = 0.0, -max(0.0, float(entry_dist_m))
            for _sw in range(max_swings):
                living = [e for e in enemies if e["hp"] > 1e-9]
                if not living:
                    break
                tgt = max(living, key=lambda e: (e["hp"], -math.hypot(e["x"] - px_p, e["y"] - py_p)))
                dist_to_tgt_p = math.hypot(tgt["x"] - px_p, tgt["y"] - py_p)

                # Re-cast Shroud mid-pack when off cooldown (or reset by non-Stealth kill) against surviving tough Rare/Magic
                if (
                    not in_stealth_p
                    and shroud_uses_p >= 1
                    and tgt["hp"] > 2.0 * mon_life
                    and m_p >= shroud_cost + (bon_cost if eff_clear_mode == "blade_of_night" else sa_cost)
                ):
                    m_p -= shroud_cost
                    min_m_p = min(min_m_p, m_p)
                    spend_p += shroud_cost
                    paid_p["shroud_clear"] += 1
                    shroud_uses_p -= 1
                    _adv_p(shroud_dt_clear, enemies)
                    if eff_clear_mode != "blade_of_night":
                        _spawn_sh_p(t_p, from_sa=False)
                    dark_p = min(float(max_dark), dark_p + 10.0)
                    in_stealth_p = True
                if not in_stealth_p and dist_to_tgt_p > 1.25 and (4.0 * ms_mult) > 1e-6:
                    step_dt_p = max(0.02, (dist_to_tgt_p - 0.90) / (4.0 * ms_mult))
                    _step_frac_p = (dist_to_tgt_p - 0.90) / dist_to_tgt_p
                    px_p = px_p + (tgt["x"] - px_p) * _step_frac_p
                    py_p = py_p + (tgt["y"] - py_p) * _step_frac_p
                    _adv_p(step_dt_p, enemies)
                    if tgt["hp"] <= 1e-9:
                        living = [e for e in enemies if e["hp"] > 1e-9]
                        if not living:
                            break
                        tgt = max(living, key=lambda e: (e["hp"], -math.hypot(e["x"] - px_p, e["y"] - py_p)))
                        dist_to_tgt_p = math.hypot(tgt["x"] - px_p, tgt["y"] - py_p)
                    else:
                        living = [e for e in enemies if e["hp"] > 1e-9]
                        dist_to_tgt_p = math.hypot(tgt["x"] - px_p, tgt["y"] - py_p)
                alive_before_sw = sum(1 for e in enemies if e["hp"] > 1e-9)

                if eff_clear_mode == "blade_of_night":
                    is_amb_p = in_stealth_p
                    # Measure BoN dash length BEFORE moving (`act_int.lua:24789,24791`; `Momentum.txt:57-60`)
                    bon_dash_dist_p = min(7.8, max(0.0, dist_to_tgt_p - 0.4)) if is_amb_p else 0.0
                    px_p, py_p = tgt["x"], tgt["y"]
                    dt_sw = bon_dt_amb_c if is_amb_p else bon_dt_norm_c
                    if m_p >= bon_cost:
                        m_p -= bon_cost
                        min_m_p = min(min_m_p, m_p)
                        spend_p += bon_cost
                        paid_p["blade_of_night_clear"] += 1
                        # Ambushing attack breaks Stealth on use (`Keywords.txt:7322-7329`), keeping `is_amb_p` distinct!
                        in_stealth_p = False
                        ib_on_p = bool(bon_has_ib2 and bon_can_ail and t_p < ib_until_p - 1e-9)
                        if is_amb_p:
                            mom_m_p = 1.40 if (bon_has_momentum and bon_dash_dist_p >= 2.0 - 1e-9) else 1.0
                            if mom_m_p > 1.0:
                                mom_procs_p += 1
                            dm_p = (1.0 + 0.02 * dark_p) * mom_m_p
                            dark_p = 0.0
                            n_h_p = 2
                            h_b = (bon_amb_1w_ib if ib_on_p else bon_amb_1w) * dm_p
                            p_b = (bon_amb_phys_ib if ib_on_p else bon_amb_phys) * dm_p
                            c_b = (bon_amb_cold_ib if ib_on_p else bon_amb_cold) * dm_p
                            l_b = bon_amb_light * dm_p
                            rad_p = r_bon_amb_c_m
                        else:
                            n_h_p = 1
                            h_b = bon_norm_1w_ib if ib_on_p else bon_norm_1w
                            p_b = bon_norm_phys_ib if ib_on_p else bon_norm_phys
                            c_b = bon_norm_cold_ib if ib_on_p else bon_norm_cold
                            l_b = bon_norm_light
                            rad_p = r_bon_norm_c_m
                        in_r = [e for e in living if math.hypot(e["x"] - px_p, e["y"] - py_p) <= rad_p + 1e-9]
                        if not in_r:
                            in_r = [tgt]
                        sw_frz_m = (camp_frz_mult + (1.0 if (is_amb_p and has_lunaris) else 0.0)) * bon_frz_more_c
                        strongest_hit = 0.0
                        for e in in_r:
                            e["engulfed"] = True
                            if is_amb_p and has_ambush_bleed:
                                e["bleed_prob"] = 1.0
                            for _ in range(n_h_p):
                                if e["hp"] <= 1e-9:
                                    break
                                h_eff = h_b * 1.50 if (bon_has_exec2 and e["hp"] <= 0.35 * e["max_hp"] + 1e-9) else h_b
                                strongest_hit = max(strongest_hit, h_eff)
                                _apply_camp_dmg(
                                    e,
                                    h_eff,
                                    "primary",
                                    cold_part=c_b * h_eff / max(1e-9, h_b) if bon_can_ail else 0.0,
                                    frz_mult=sw_frz_m,
                                )
                                if bon_can_ail and l_b > 0.0:
                                    p_sh = mech.shock_chance(
                                        l_b, e["ail_th"], max(0.1, 1.0 + agg["shock_chance_inc"] / 100.0)
                                    )
                                    e["shock_prob"] = 1.0 - (1.0 - e["shock_prob"]) * (1.0 - p_sh)
                                if bon_can_ail and bon_has_ib2 and e["frozen"]:
                                    ib_until_p = max(ib_until_p, t_p + 6.0)
                        if eff_herald == "thunder" and hot_bolts_p > 0 and camp_hot_hit > 0.0:
                            bolts_f = min(hot_bolts_p, n_h_p)
                            hot_bolts_p -= bolts_f
                            for _ in range(bolts_f):
                                alive_h = [e for e in enemies if e["hp"] > 1e-9]
                                if not alive_h:
                                    break
                                herald_ev_p["thunder_bolts"] += 1
                                _apply_camp_dmg(max(alive_h, key=lambda x: x["hp"]), camp_hot_hit, "herald")
                        if use_ee and cl_ee_hit > 0.0 and t_p >= ee_ready_p - 1e-9:
                            p_cr_p = 1.0 - (1.0 - ce_bon_clear.effective_crit_chance) ** n_h_p
                            if p_cr_p > 0.0:
                                if m_p >= ee_cost:
                                    m_p -= ee_cost * p_cr_p
                                    min_m_p = min(min_m_p, m_p)
                                    spend_p += ee_cost * p_cr_p
                                    paid_p["ee_clear"] += 1
                                    ee_ready_p = t_p + ee_cd_s
                                    for e in enemies:
                                        if (
                                            e["hp"] > 1e-9
                                            and math.hypot(e["x"] - px_p, e["y"] - py_p) <= r_ee_c_m + 1e-9
                                        ):
                                            _apply_camp_dmg(e, p_cr_p * cl_ee_hit, "ee")
                                else:
                                    oom_p += 1
                                    failed_p["ee_clear"] += 1
                        if leech_frac > 0:
                            phys = p_b * strongest_hit / max(1e-9, h_b)
                            _camp_leech(leech_p, t_p, strongest_hit, phys, hit_ch_clear)
                        _resolve_camp_grasps_and_heralds(t_p)
                    else:
                        oom_p += 1
                        failed_p["blade_of_night_clear"] += 1
                    _adv_p(dt_sw, enemies)
                    # Reset Shroud on kill when out of uses outside Stealth (`Shroud.txt:24-25`, `Keywords.txt:7322-7329`)
                    alive_after_sw = sum(1 for e in enemies if e["hp"] > 1e-9)
                    if alive_after_sw < alive_before_sw and can_reset_shroud_on_kill(
                        shroud_uses=shroud_uses_p,
                        in_stealth=in_stealth_p,
                        reset_mode=reset_mode,
                        is_ambush_swing=is_amb_p,
                        source_skill="blade_of_night" if eff_clear_mode == "blade_of_night" else "shadow_assault",
                    ):
                        shroud_uses_p = 1
                        shroud_rech_p = 0.0
                        shroud_resets_p += 1
                    if alive_after_sw == 0:
                        break
                elif eff_clear_mode == "whirling_blades":
                    is_amb_p = in_stealth_p
                    px_p, py_p = tgt["x"], tgt["y"]
                    dt_sw = wb_dt_clear_c
                    if m_p >= wb_cost_c:
                        m_p -= wb_cost_c
                        min_m_p = min(min_m_p, m_p)
                        spend_p += wb_cost_c
                        paid_p["whirling_blades_clear"] += 1
                        in_stealth_p = False
                        _wb_dark_m = (1.0 + 0.02 * dark_p * gb_dark_pot) if is_amb_p else 1.0
                        _wb_n_h = 4 if is_amb_p else 3
                        if is_amb_p:
                            dark_p = 0.0
                        _wb_rad = (2.95 if wb_has_fork_c else 2.60) * math.sqrt(global_aoe_c_mult)
                        in_r = [e for e in living if math.hypot(e["x"] - px_p, e["y"] - py_p) <= _wb_rad + 1e-9]
                        if not in_r:
                            in_r = [tgt]
                        for e in in_r:
                            if is_amb_p and has_ambush_bleed:
                                e["bleed_prob"] = 1.0
                            for _ in range(_wb_n_h):
                                if e["hp"] <= 1e-9:
                                    break
                                _apply_camp_dmg(e, wb_hit_clear_c * _wb_dark_m, "primary")
                        if has_bv and bv_hit_clear_c > 0.0:
                            # Orbiting Blade Vortex blades shred nearby pack targets & add Decay!
                            for e in in_r:
                                if e["hp"] > 1e-9:
                                    _apply_camp_dmg(e, bv_hit_clear_c * 3.0, "primary")
                        _resolve_camp_grasps_and_heralds(t_p)
                        # Chayula Dreamer's Wrath living-target pack detonation if tough mob still alive with stacked Decay!
                        if ho_chayula_active and camp_hoc_dmg_per_decay > 0.0:
                            _liv_dec = [e for e in enemies if e["hp"] > 1e-9 and e["decay"] >= 3.0 * hoc_decay_per_hit]
                            if _liv_dec and len(_liv_dec) <= 2:
                                _src_w = max(_liv_dec, key=lambda x: x["decay"])
                                _det_d = float(_src_w["decay"]) * camp_hoc_dmg_per_decay
                                _src_w["decay"] = 0.0
                                herald_ev_p["chayula_explosions"] += 1
                                for o in enemies:
                                    if (
                                        o["hp"] > 1e-9
                                        and math.hypot(o["x"] - _src_w["x"], o["y"] - _src_w["y"]) <= r_hoc_c_m + 1e-9
                                    ):
                                        herald_ev_p["chayula_hits"] += 1
                                        _apply_camp_dmg(o, _det_d, "herald")
                                _resolve_camp_grasps_and_heralds(t_p)
                    else:
                        oom_p += 1
                        failed_p["whirling_blades_clear"] += 1
                    _adv_p(dt_sw, enemies)
                    alive_after_sw = sum(1 for e in enemies if e["hp"] > 1e-9)
                    if alive_after_sw < alive_before_sw and can_reset_shroud_on_kill(
                        shroud_uses=shroud_uses_p,
                        in_stealth=in_stealth_p,
                        reset_mode=reset_mode,
                        is_ambush_swing=is_amb_p,
                        source_skill="whirling_blades",
                    ):
                        shroud_uses_p = 1
                        shroud_rech_p = 0.0
                        shroud_resets_p += 1
                    if alive_after_sw == 0:
                        break
                else:
                    orig_x_p, orig_y_p = px_p, py_p
                    px_p, py_p = tgt["x"], tgt["y"]
                    is_amb_p = in_stealth_p
                    is_f_p, n_h_p, next_c_p = sa_combo_step(c_idx_p, is_ambush=is_amb_p, has_crescendo2=has_cresc_any)
                    dt_sw = dt_clear_nonfinal if (has_cresc2 and not is_f_p) else dt_clear_final
                    if m_p >= sa_cost:
                        m_p -= sa_cost
                        min_m_p = min(min_m_p, m_p)
                        spend_p += sa_cost
                        paid_p["shadow_assault_clear"] += 1
                        c_idx_p = next_c_p
                        ib_on_p = bool(has_ib2 and not has_ele_focus and t_p < ib_until_p - 1e-9)
                        if is_amb_p:
                            ds_p = (1.0 + 0.02 * dark_p) / 1.20
                            dark_p = 0.0
                            # Ambushing attack breaks Stealth on use (`Keywords.txt:7322-7329`), keeping `is_amb_p` distinct!
                            in_stealth_p = False
                            h_b = (cl_p_amb_ib if ib_on_p else cl_p_amb) * ds_p
                            p_b = (cl_p_phys_ib if ib_on_p else cl_p_phys) * ds_p
                            c_b = (cl_p_cold_ib if ib_on_p else cl_p_cold) * ds_p
                            l_b = cl_p_light * ds_p
                        else:
                            h_b = cl_p_norm_ib if ib_on_p else cl_p_norm
                            p_b = cl_pn_phys_ib if ib_on_p else cl_pn_phys
                            c_b = cl_pn_cold_ib if ib_on_p else cl_pn_cold
                            l_b = cl_pn_light
                        sh_d_p = cl_sh_dmg_ib if ib_on_p else cl_sh_dmg
                        sh_c_p = cl_sh_cold_ib if ib_on_p else cl_sh_cold
                        if is_amb_p:
                            _bx_p, _by_p = _dash_capsule_end(orig_x_p, orig_y_p, px_p, py_p, ext_m=1.2, max_len_m=6.8)
                            _w_lim_p = w_sa_dash_c_m + 1e-9
                            in_r = [
                                e
                                for e in living
                                if _point_to_segment_dist(e["x"], e["y"], orig_x_p, orig_y_p, _bx_p, _by_p) <= _w_lim_p
                            ]
                        else:
                            in_r = [e for e in living if math.hypot(e["x"] - px_p, e["y"] - py_p) <= r_sa_c_m + 1e-9]
                        if not in_r:
                            in_r = [tgt]
                        sw_frz_m = camp_frz_mult + (1.0 if (is_amb_p and has_lunaris) else 0.0)
                        for e in in_r:
                            if is_amb_p and has_ambush_bleed:
                                e["bleed_prob"] = 1.0
                            for _ in range(n_h_p):
                                if e["hp"] <= 1e-9:
                                    break
                                _apply_camp_dmg(
                                    e,
                                    h_b,
                                    "primary",
                                    cold_part=c_b if not has_ele_focus else 0.0,
                                    frz_mult=sw_frz_m,
                                )
                                if not has_ele_focus and l_b > 0.0:
                                    p_sh = mech.shock_chance(
                                        l_b, e["ail_th"], max(0.1, 1.0 + agg["shock_chance_inc"] / 100.0)
                                    )
                                    e["shock_prob"] = 1.0 - (1.0 - e["shock_prob"]) * (1.0 - p_sh)
                                if not has_ele_focus and has_ib2 and e["frozen"]:
                                    ib_until_p = max(ib_until_p, t_p + 6.0)
                        if is_f_p:
                            _spawn_sh_p(t_p, from_sa=True)
                            # Priority-1 `Shadow_Assault.txt:16`: lock all Shades triggered by a Final Strike onto
                            # the player's Final Strike target and dash line (no per-shade re-aiming at stragglers!).
                            _sh_dx_p = px_p - orig_x_p
                            _sh_dy_p = py_p - orig_y_p
                            _sh_dist_p = math.hypot(_sh_dx_p, _sh_dy_p)
                            if _sh_dist_p > 4.8:
                                _sh_sc_p = 4.8 / _sh_dist_p
                                _sh_sx_p = px_p - _sh_dx_p * _sh_sc_p
                                _sh_sy_p = py_p - _sh_dy_p * _sh_sc_p
                            else:
                                _sh_sx_p, _sh_sy_p = orig_x_p, orig_y_p
                            _sbx_p, _sby_p = _dash_capsule_end(_sh_sx_p, _sh_sy_p, px_p, py_p, ext_m=1.2, max_len_m=6.0)
                            _sw_lim_p = w_sa_dash_c_m + 1e-9
                            for se_p in shades_p:
                                if se_p[1] <= t_p + 1e-9:
                                    sh_in = [
                                        e
                                        for e in enemies
                                        if e["hp"] > 1e-9
                                        and _point_to_segment_dist(e["x"], e["y"], _sh_sx_p, _sh_sy_p, _sbx_p, _sby_p)
                                        <= _sw_lim_p
                                    ]
                                    if not sh_in:
                                        break
                                    se_p[1] = t_p + shade_dash_dt_clear
                                    for e in sh_in:
                                        for _ in range(2):
                                            if e["hp"] <= 1e-9:
                                                break
                                            _apply_camp_dmg(
                                                e,
                                                sh_d_p,
                                                "shade",
                                                cold_part=sh_c_p if not has_ele_focus else 0.0,
                                                frz_mult=camp_frz_mult,
                                            )
                        if eff_herald == "thunder" and hot_bolts_p > 0 and camp_hot_hit > 0.0:
                            bolts_f = min(hot_bolts_p, n_h_p)
                            hot_bolts_p -= bolts_f
                            for _ in range(bolts_f):
                                alive_h = [e for e in enemies if e["hp"] > 1e-9]
                                if not alive_h:
                                    break
                                herald_ev_p["thunder_bolts"] += 1
                                _apply_camp_dmg(max(alive_h, key=lambda x: x["hp"]), camp_hot_hit, "herald")
                        if use_ee and cl_ee_hit > 0.0 and t_p >= ee_ready_p - 1e-9:
                            p_cr_p = 1.0 - (1.0 - ce_clear.effective_crit_chance) ** n_h_p
                            if p_cr_p > 0.0:
                                if m_p >= ee_cost:
                                    m_p -= ee_cost * p_cr_p
                                    min_m_p = min(min_m_p, m_p)
                                    spend_p += ee_cost * p_cr_p
                                    paid_p["ee_clear"] += 1
                                    ee_ready_p = t_p + ee_cd_s
                                    for e in enemies:
                                        if (
                                            e["hp"] > 1e-9
                                            and math.hypot(e["x"] - px_p, e["y"] - py_p) <= r_ee_c_m + 1e-9
                                        ):
                                            _apply_camp_dmg(e, p_cr_p * cl_ee_hit, "ee")
                                else:
                                    oom_p += 1
                                    failed_p["ee_clear"] += 1
                        _camp_leech(leech_p, t_p, h_b, p_b, hit_ch_clear)
                        _resolve_camp_grasps_and_heralds(t_p)
                    else:
                        oom_p += 1
                        failed_p["shadow_assault_clear"] += 1
                        c_idx_p = 0
                    _adv_p(dt_sw, enemies)
                    alive_after_sw = sum(1 for e in enemies if e["hp"] > 1e-9)
                    if alive_after_sw < alive_before_sw and can_reset_shroud_on_kill(
                        shroud_uses=shroud_uses_p,
                        in_stealth=in_stealth_p,
                        reset_mode=reset_mode,
                        is_ambush_swing=is_amb_p,
                        source_skill="blade_of_night" if eff_clear_mode == "blade_of_night" else "shadow_assault",
                    ):
                        shroud_uses_p = 1
                        shroud_rech_p = 0.0
                        shroud_resets_p += 1
                    if alive_after_sw == 0:
                        break

            herald_ev_p["packs_with_herald_damage"] += int(any(e.get("herald_damaged") for e in enemies))
            herald_ev_p["packs_with_non_rare_shatter"] += int(
                any(
                    e["rarity"] in ("white", "magic")
                    and e["frozen"]
                    and e["killed_by"] in ("primary", "shade", "grasp")
                    for e in enemies
                )
            )
            grasp_packs += int(any(e.get("grasp_damaged") for e in enemies))
            secondary_packs += int(any(e.get("grasp_damaged") or e.get("herald_damaged") for e in enemies))
            prev_rem_p = pack_remnants
            if any(e["hp"] > 1e-6 for e in enemies):
                packs_failed_p += 1

        return {
            "time_s": t_p,
            "dps": tot_hp_all / max(0.5, t_p),
            "min_mana_pct": 100.0 * min_m_p / max(1.0, float(mana)),
            "oom": oom_p,
            "spend": spend_p,
            "leech_tot": leech_tot_p,
            "paid": dict(paid_p),
            "failed": dict(failed_p),
            "earned_grasps": earned_grasps_p,
            "grasp_packs": grasp_packs,
            "secondary_packs": secondary_packs,
            "packs_failed": packs_failed_p,
            "shroud_casts": int(paid_p.get("shroud_clear", 0)),
            "shroud_resets": shroud_resets_p,
            "momentum_procs": mom_procs_p,
            "herald_events": dict(herald_ev_p),
        }

    cl_res = _run_camp_pack_sim(_CAMP_STD_PACK_TEMPLATE, n_packs, 35)
    cl_spr_res = _run_camp_pack_sim(_CAMP_SPREAD_PACK_TEMPLATE, n_packs, 45)
    cl_scat_res = _run_camp_pack_sim(_CAMP_SCATTERED_PACK_TEMPLATE, n_packs, 50)
    cl_std_dps = float(cl_res["dps"])
    cl_spread_dps = float(cl_spr_res["dps"])
    cl_scattered_dps = float(cl_scat_res["dps"])
    cl_t = 0.50 * float(cl_res["time_s"]) + 0.25 * float(cl_spr_res["time_s"]) + 0.25 * float(cl_scat_res["time_s"])
    _camp_tot_hp_std = float(n_packs) * sum(hm for _, hm, _, _, _ in _CAMP_STD_PACK_TEMPLATE) * mon_life
    clear_dps = _camp_tot_hp_std / max(0.5, cl_t)
    clear_min_mana_pct = min(
        float(cl_res["min_mana_pct"]),
        float(cl_spr_res["min_mana_pct"]),
        float(cl_scat_res["min_mana_pct"]),
    )
    cl_oom = int(cl_res["oom"]) + int(cl_spr_res["oom"]) + int(cl_scat_res["oom"])
    cl_leech_tot = (
        0.50 * float(cl_res["leech_tot"])
        + 0.25 * float(cl_spr_res["leech_tot"])
        + 0.25 * float(cl_scat_res["leech_tot"])
    )
    cl_paid = cl_res["paid"]
    cl_failed = cl_res["failed"]
    cl_earned_grasps = int(cl_res["earned_grasps"])
    cl_packs_failed = int(cl_res["packs_failed"]) + int(cl_spr_res["packs_failed"]) + int(cl_scat_res["packs_failed"])

    # Tougher campaign pack diagnostic (4 packs of 1 Rare 8x + 2 Magic 2.5x + 4 Normal 1x = 17.0x mon_life, finite flasks!)
    tp_res = _run_camp_pack_sim(_CAMP_TOUGH_PACK_TEMPLATE, 4, 60)
    margin_packs = 0
    freeze_stress = {}
    freeze_profile = {}
    if eff_herald == "ice" and tp_res["herald_events"]["damaging_ice_explosions"] >= 8:
        if eff_clear_mode == "blade_of_night":
            _fp_pairs = ((True, bon_amb_1w, bon_amb_cold), (False, bon_norm_1w, bon_norm_cold))
            _fp_frz_extra = bon_frz_more_c
            _fp_can_ail = bon_can_ail
            _fp_rolls_map = cold_rolls
        else:
            _fp_pairs = ((True, cl_p_amb, cl_p_cold), (False, cl_p_norm, cl_pn_cold))
            _fp_frz_extra = 1.0
            _fp_can_ail = not has_ele_focus
            _fp_rolls_map = sa_cold_rolls
        for amb, hit, cold in _fp_pairs:
            mult = (camp_frz_mult + float(amb and has_lunaris)) * _fp_frz_extra
            freeze_profile["ambush" if amb else "normal"] = _freeze_profile(
                mon_life, mon_poise_thr, mult, hit, cold, _fp_rolls_map.get(amb, {}), _fp_can_ail
            )
        for hp, threshold in ((1, 1), (1, 2), (2, 2), (3, 3), (4, 4)):
            probe = (
                tp_res
                if threshold == 1
                else _run_camp_pack_sim(_CAMP_TOUGH_PACK_TEMPLATE, 4, 60, hp_scale=hp, freeze_threshold_scale=threshold)
            )
            stats = dict(probe["herald_events"], sustained=not probe["packs_failed"] and not probe["oom"])
            freeze_stress[f"hp{hp}_threshold{threshold}"] = stats
            if hp == 1 and threshold == 2:
                margin_packs = stats["packs_with_non_rare_shatter"]
    double_pack = {}
    if eff_herald in ("ash", "thunder", "blood", "chayula"):
        probe = _run_camp_pack_sim(_CAMP_TOUGH_PACK_TEMPLATE, 4, 60, hp_scale=2, freeze_threshold_scale=2)
        double_pack = dict(
            probe["herald_events"],
            sustained=not probe["packs_failed"] and not probe["oom"],
            packs_with_grasp_damage=probe["grasp_packs"],
            packs_with_grasp_or_herald=probe["secondary_packs"],
        )
    tp_t = float(tp_res["time_s"])
    clear_tough_pack_dps = float(tp_res["dps"])
    tp_oom = int(tp_res["oom"])
    tp_packs_failed = int(tp_res["packs_failed"])

    # 9. Strict Durable Sustain & Zero-Fail Pack Gate
    boss_spend_s = boss_spend_tot / boss_T_durable
    boss_rec_s = boss_rec_tot / boss_T_durable
    sustain_ratio = boss_rec_s / max(1.0, boss_spend_s)
    total_oom = boss_oom + cl_oom + tp_oom + prebuilt_100_glory_120s_oom
    sustain_ok = (
        (boss_oom == 0)
        and (cl_oom == 0)
        and (tp_oom == 0)
        and (prebuilt_100_glory_120s_oom == 0)
        and (cl_packs_failed == 0)
        and (tp_packs_failed == 0)
    )
    if enforce_sustain and not sustain_ok:
        return None

    # 10. Campaign Multi-Objective Score (60s normal benchmark Boss DPS, Clear Speed, Life+ES+EV+GD+Cloak Survivability, Durable Sustain)
    cod_guard = (
        float(_CAMP_CLOAK_DARKNESS_GUARD.get(max(14, min(15, sa_lv)), 10.0)) * min(float(max_dark), 20.0) * 0.50
        if has_cod
        else 0.0
    )
    pool = life + es
    eff_pool = (float(life + overflow_es) + gd_bonus + cod_guard) * (1.0 + 0.35 * ev_chance)
    dps_ref = max(100.0, 200.0 * (1.11**lv))
    clear_ref = max(60.0, 0.35 * dps_ref)
    pool_ref = max(200.0, 150.0 + 28.0 * lv)
    score = (
        math.log1p(boss_dps / dps_ref) * 145.0
        + math.log1p(clear_dps / clear_ref) * 85.0
        + math.log1p(clear_tough_pack_dps / clear_ref) * 30.0
        + math.log1p(eff_pool / pool_ref) * 10.0
        + min(1.0, sustain_ratio) * 18.0
        + (1.0 if steady_no_flask_sustain_ok else 0.0)
        - (0.0 if sustain_ok else (40.0 + 4.0 * total_oom))
    )

    assumptions_and_proxies = {
        "boss_window_s": boss_T_bench,
        "boss_durable_sustain_window_s": boss_T_durable,
        "steady_no_flask_window_s": boss_T_durable,
        "boss_sustain_policy": (
            "Normal 60.0s benchmark DPS; strict 0-OOM qualification over 120.0s finite-flask (7 uses) on BOTH empty-start "
            "AND charged 100-Glory opener (when Eclipse equipped) + finite-flask 6-pack clear; no-flask recovery (0 uses) "
            "verified over a bounded 120.0s window (not indefinite) and 25.0s burst reported separately"
        ),
        "boss_start_state": "empty_start (0 Darkness, 0 Glory, 0 Unbound Fury); use Shroud first if entering Eclipse with empty Darkness",
        "prebuilt_100_glory_boss_dps_scenario": "charged diagnostic starting at full Darkness (max_dark) + 100 Glory (qualified 0 OOM through 120s)",
        "boss_flask_finite_uses": flask_max_uses,
        "boss_flask_base": flask_meta["mana_base"],
        "boss_mon_ele_res": mon_res_boss,
        "whispers_use_time_s": round(t_whisp_cast_s, 3),
        "eclipse_cast_time_s": round(t_ecl_cast_s, 3),
        "shroud_cast_time_boss_s": round(shroud_dt_boss, 3),
        "shroud_second_wind2": has_shroud_sw2,
        "clear_packs": n_packs,
        "clear_pack_size": pack_size,
        "clear_pack_spacing_m": pack_dist_m,
        "clear_mon_life": round(mon_life),
        "clear_skill_mode": eff_clear_mode,
        "clear_bon_unlock_rule": "Blade of Night unlocks at Lv6 (Tier 3 Uncut Skill Gem, Blade_of_Night.txt:57-83,224-242); Lv1-5 Act 1 fallback is Dagger Stab",
        "clear_flask_finite_uses": flask_max_uses,
        "shroud_reset_mode": shroud_reset_mode,
        "bon_entry_dist_m": float(bon_entry_dist_m),
        "momentum_entry_sensitivity": {
            _elbl: {
                "entry_dist_m": _edist,
                "measured_dash_m": round(min(7.8, max(0.0, _edist - 0.4)), 2),
                "clear_dps": int(mech.lua_round(_rr["dps"])),
                "clear_time_6packs_s": round(float(_rr["time_s"]), 2),
                "momentum_procs": int(_rr["momentum_procs"]),
                "packs_failed": int(_rr["packs_failed"]),
            }
            for _elbl, _edist in (("close_0m", 0.0), ("spaced_3_2m", 3.2))
            for _rr in (
                cl_res
                if abs(_edist - bon_entry_dist_m) < 1e-6
                else _run_camp_pack_sim(_CAMP_STD_PACK_TEMPLATE, n_packs, 35, entry_dist_m=_edist),
            )
        },
        "shroud_reset_sensitivity": {
            _rm: {
                "clear_dps": int(mech.lua_round(_rr["dps"])),
                "clear_time_6packs_s": round(float(_rr["time_s"]), 2),
                "shroud_casts": int(_rr["shroud_casts"]),
                "shroud_resets": int(_rr["shroud_resets"]),
                "packs_failed": int(_rr["packs_failed"]),
            }
            for _rm in ("break_on_use", "non_ambush_only", "never")
            for _rr in (
                cl_res
                if _rm == shroud_reset_mode
                else _run_camp_pack_sim(_CAMP_STD_PACK_TEMPLATE, n_packs, 35, reset_mode=_rm),
            )
        },
        "clear_tough_pack_model": "4 packs x (1 Rare 8x + 2 Magic 2.5x + 4 Normal 1x = 17.0x mon_life), finite 7 flask uses, discrete enemies + earned Grasp + P1 Freeze Shatter",
        "armour_tier_assumption": "act_appropriate_self_found_ev_es_rare",
        "shade_dash_rule": "Priority-1 exact: every Final Strike spawns an SA-sourced Shade (6.0s dur, 40% less w/ Overabundance II; Shroud-sourced Shades stay full 6.0s; paused during Eclipse, capped at shades_lim) and repeats ready Shades hitting separately with BOTH weapons (2 hits per Shade Dash)",
    }

    return {
        "stage": stage_num,
        "level": lv,
        "score": round(score, 4),
        "boss_dps": int(mech.lua_round(boss_dps)),
        "boss_dps_25s": int(mech.lua_round(boss_dps_25s)),
        "boss_dps_120s": int(mech.lua_round(boss_dps_120s)),
        "prebuilt_100_glory_boss_dps": prebuilt_100_glory_boss_dps,
        "prebuilt_100_glory_120s_oom": prebuilt_100_glory_120s_oom,
        "steady_no_flask_sustain_ok": steady_no_flask_sustain_ok,
        "steady_no_flask_oom": steady_no_flask_oom,
        "clear_skill_mode": eff_clear_mode,
        "clear_dps": int(mech.lua_round(clear_dps)),
        "clear_standard_dps": int(mech.lua_round(cl_std_dps)),
        "clear_spread_dps": int(mech.lua_round(cl_spread_dps)),
        "clear_scattered_dps": int(mech.lua_round(cl_scattered_dps)),
        "clear_time_6packs_s": round(cl_t, 2),
        "clear_earned_grasps": cl_earned_grasps,
        "tough_packs_with_grasp_damage": tp_res["grasp_packs"],
        "clear_packs_failed": cl_packs_failed,
        "clear_tough_pack_dps": int(mech.lua_round(clear_tough_pack_dps)),
        "clear_tough_pack_time_s": round(tp_t, 2),
        "clear_tough_pack_oom": tp_oom,
        "clear_tough_pack_failed": tp_packs_failed,
        "pool": pool,
        "life": life,
        "es": es,
        "evasion": int(mech.lua_round(evasion)),
        "ev_chance_pct": round(ev_chance * 100.0, 1),
        "mana": mana,
        "sa_cost": round(sa_cost, 1),
        "bon_cost": round(bon_cost, 1),
        "shroud_cost": round(shroud_cost, 1),
        "whispers_cost": round(whisp_cost, 1),
        "eclipse_cost": round(ecl_cost, 1),
        "bv_cost_s": round(float(bv_cost_s_c), 3) if has_bv else 0.0,
        "mana_rec_s": round(boss_rec_s, 1),
        "mana_spend_s": round(boss_spend_s, 1),
        "boss_leech_mps": round(boss_leech_tot / boss_T_durable, 2),
        "clear_leech_mps": round(cl_leech_tot / max(0.5, cl_t), 2),
        "boss_flask_uses": flask_uses,
        "boss_oom_events": boss_oom,
        "boss_oom_60s": boss_oom_60s,
        "clear_oom_events": cl_oom,
        "oom_events": total_oom,
        "boss_min_mana_pct": round(boss_min_mana_pct, 1),
        "clear_min_mana_pct": round(clear_min_mana_pct, 1),
        "sustain_ratio": round(sustain_ratio, 3),
        "sustain_ok": sustain_ok,
        "paid_casts": {**dict(boss_paid), **dict(cl_paid)},
        "failed_casts": {**dict(boss_failed), **dict(cl_failed)},
        "spirit": {"used": int(bar_cfg["spirit_used"]), "avail": spirit_avail},
        "asc_nodes": list(eff_asc),
        "sa_supports": list(sups),
        "bon_lv": bon_lv if eff_clear_mode == "blade_of_night" else 0,
        "bon_supports": list(bon_sups),
        "dagger_base": gear_meta["dagger_base"],
        "weapon_style": gear_meta["weapon_style"],
        "amulet_base": gear_meta["amulet_base"],
        "accessory_profile": gear_meta["accessory_profile"],
        "herald_mode": eff_herald,
        "clear_herald_packs": int(n_packs),
        "clear_shatters": int(cl_res["herald_events"]["shatters"]),
        "clear_damaging_ice_explosions": int(cl_res["herald_events"]["damaging_ice_explosions"]),
        "clear_ash_overkills": int(cl_res["herald_events"]["ash_overkills"]),
        "clear_ash_explosions": int(cl_res["herald_events"]["damaging_ash_explosions"]),
        "clear_thunder_bolts": int(cl_res["herald_events"]["thunder_bolts"]),
        "clear_herald_events": dict(cl_res["herald_events"]),
        "tough_pack_herald_events": dict(tp_res["herald_events"]),
        "tough_pack_2x_herald_events": double_pack,
        "freeze_profile": freeze_profile,
        "freeze_stress": freeze_stress,
        "tough_freeze_margin_packs": margin_packs,
        "use_wind_dancer": has_wd,
        "use_ghost_dance": has_gd,
        "clarity_tier": eff_cl,
        "has_whispers": has_whispers,
        "has_eclipse": has_eclipse,
        "use_shroud_second_wind2": has_shroud_sw2,
        "use_ethereal_knives": has_ek,
        "use_blade_vortex": has_bv,
        "use_shadow_extraction": has_se,
        "use_grim_bargain": has_gb,
        "use_elemental_conflux": has_ec,
        "use_cloak_of_darkness": has_cod,
        "use_jagged_edge": has_je,
        "boss_debuff_skill": eff_debuff,
        "ek_spec_impale_extract_dmg": round(ek_spec_impale_extract_dmg_boss, 4),
        "jewels": n_jewel,
        "attrs": {"str": tot_str, "dex": tot_dex, "int": tot_int, "req_s": req_s, "req_d": req_d, "req_i": req_i},
        "nodes": sorted(all_nodes, key=int),
        "assumptions_and_proxies": assumptions_and_proxies,
    }
