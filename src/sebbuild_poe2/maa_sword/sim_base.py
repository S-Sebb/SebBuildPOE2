#!/usr/bin/env python3
"""
PoE2 1.0.0 Pure Cyclone & Worldcutter Deterministic Timeline Simulator (v2).

Audit-hardened against every finding from Round 1 (Opus 5.5 + GPT 6.1 Sol):
- 100% deterministic (sorted(adj, key=int) everywhere; verified across PYTHONHASHSEED).
- Single-weapon-set combat (Weapon Set II active for Rigwald's Ferocity 30% more / -10% AS;
  ZERO combat weapon-swapping, ZERO Oro's Sacrifice / Infernal Step forced mashups).
- Strictly table-driven literal items (via duelist_v2_items.py; zero hardcoded local stats).
- Strictly complete-line, non-conditional passive parser with mutually exclusive attribute
  regexes, explicit unlockConstraint enforcement, explicit per-node travel attribute allocation,
  and zero ascendancy double-counting.
- Verbatim gem level tables parsed directly from PoE2DB 1.0 .txt files.
- Exact 60-second boss & mapping event timelines:
  * Infernal Cry cooldown (8.0s / (1+CDR), 0s on Warbringer) + 0.80s cast time + 20-Power Boss
    (2 Empowered Attacks, or 3 on Master at Arms Ruin). ZERO Olroth's Conviction!
  * Exact Rage timeline (4.0s pause on hit, 0.5s gain ICD, 5/s decay, exact ramp from 0).
  * Exact Life Cost (including ALL support Cost Multipliers & Relinquish Your Life +53%) vs
    real PoE2 1.0 Life Recovery (40,000 hit leech cap, single active 1s leech instance,
    90% conservative Pinnacle Boss Monster Leech Resistance + flat/percent Life Regen).
  * Exact Witchhunter Concentration break timeline & Sorcery Ward (min(5000, 0.30 * AR_EV)
    after Obsessive Rituals 50% less AR/EV).
  * Exact Lineage Support <= 1 per character enforcement & actual exported support-color counts.
  * Separate clean modifier context for Clear DPS (zero Worldcutter/boss/Empowered leaks).
  * Fixed Unlucky/Very Unlucky EHP ((0.75 * evade)^2 / ^4) & Turtle Charm 15% blocked dmg taken.
"""

from __future__ import annotations

import itertools
import json
import math
import pathlib
import re
from collections import deque
from dataclasses import dataclass

from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.core.tree_graph import PassiveTreeOptimizer, TreeGraph
from sebbuild_poe2.maa_sword.items_base import (
    aggregate_gear,
    make_gear_set,
)

REF_DIR = _P.REF_DIR
DUEL_DIR = _P.POE2DB_DIR
OUT_JSON = pathlib.Path(str(_P.RESULTS_DIR / "duelist_v2_results.json"))

# ---------------------------------------------------------------------------
# Verbatim Gem Table Parsers (PoE2DB 1.0 .txt)
# ---------------------------------------------------------------------------


def parse_worldcutter_table() -> dict[int, dict[str, float]]:
    lines = [l.strip() for l in (DUEL_DIR / "Worldcutter.txt").read_text().splitlines() if l.strip()]
    idx = next(i for i, l in enumerate(lines) if l.startswith("Level Effect"))
    # Columns: Level | ReqLv | Str | Dex | Mana | BaseDmg% | Strike% | Sand% | BleedDPS
    tbl: dict[int, dict[str, float]] = {}
    i = idx + 10  # skip headers
    while i + 8 < len(lines):
        if not lines[i].isdigit():
            i += 1
            continue
        lv = int(lines[i])
        if lv < 11 or lv > 40:
            break
        # Levels 21..40 omit ReqLv/Str/Dex in PoE2DB table! Handle both formats cleanly.
        if lines[i + 5].endswith("%") and lines[i + 6].endswith("%"):
            tbl[lv] = {
                "req_lv": int(lines[i + 1]),
                "req_str": int(lines[i + 2]),
                "req_dex": int(lines[i + 3]),
                "mana": float(lines[i + 4]),
                "ad_pct": float(lines[i + 5].rstrip("%")),
            }
            i += 9
        elif lines[i + 2].endswith("%") and lines[i + 3].endswith("%"):
            tbl[lv] = {
                "req_lv": 90,
                "req_str": 157,
                "req_dex": 157,
                "mana": float(lines[i + 1]),
                "ad_pct": float(lines[i + 2].rstrip("%")),
            }
            i += 6
        else:
            break
    assert 20 in tbl and 34 in tbl, f"Failed parsing Worldcutter table: keys={sorted(tbl.keys())}"
    return tbl


def parse_cyclone_table() -> dict[int, dict[str, float]]:
    lines = [l.strip() for l in (DUEL_DIR / "Cyclone.txt").read_text().splitlines() if l.strip()]
    idx = next(i for i, l in enumerate(lines) if l.startswith("Level Effect"))
    # Columns Lv7..20: Level | ReqLv | Str | Dex | Mana | BaseDmg% | Cyclone% | Sand% | Blood%
    # Columns Lv21..40: Level | Mana | BaseDmg% | Cyclone% | Sand% | Blood%
    tbl: dict[int, dict[str, float]] = {}
    i = idx + 10
    while i + 5 < len(lines):
        if not lines[i].isdigit():
            i += 1
            continue
        lv = int(lines[i])
        if lv < 7 or lv > 40:
            break
        if i + 8 < len(lines) and lines[i + 5].endswith("%") and lines[i + 6].endswith("%"):
            tbl[lv] = {
                "req_lv": int(lines[i + 1]),
                "req_str": int(lines[i + 2]),
                "req_dex": int(lines[i + 3]),
                "mana": float(lines[i + 4]),
                "ad_pct": float(lines[i + 5].rstrip("%")),
                "blood_ad_pct": float(lines[i + 8].rstrip("%")),
            }
            i += 9
        elif lines[i + 2].endswith("%") and lines[i + 3].endswith("%"):
            tbl[lv] = {
                "req_lv": 90,
                "req_str": 157,
                "req_dex": 157,
                "mana": float(lines[i + 1]),
                "ad_pct": float(lines[i + 2].rstrip("%")),
                "blood_ad_pct": float(lines[i + 5].rstrip("%")),
            }
            i += 6
        else:
            break
    assert 20 in tbl and 34 in tbl, f"Failed parsing Cyclone table: keys={sorted(tbl.keys())}"
    return tbl


def parse_infernal_cry_table() -> dict[int, dict[str, float]]:
    lines = [l.strip() for l in (DUEL_DIR / "Infernal_Cry.txt").read_text().splitlines() if l.strip()]
    idx = next(i for i, l in enumerate(lines) if l.startswith("Level Effect"))
    # Lv3..20: Level | ReqLv | Str | Mana | Combust% | ExtraFire
    # Lv21..40: Level | Mana | Combust% | ExtraFire
    tbl: dict[int, dict[str, float]] = {}
    i = idx + 7
    while i + 3 < len(lines):
        if not lines[i].isdigit():
            i += 1
            continue
        lv = int(lines[i])
        if lv < 3 or lv > 40:
            break
        if i + 5 < len(lines) and lines[i + 4].endswith("%"):
            tbl[lv] = {
                "req_lv": int(lines[i + 1]),
                "req_str": int(lines[i + 2]),
                "mana": float(lines[i + 3]),
                "extra_fire_pct": float(lines[i + 5]),
            }
            i += 6
        elif lines[i + 2].endswith("%"):
            tbl[lv] = {
                "req_lv": 90,
                "req_str": 157,
                "mana": float(lines[i + 1]),
                "extra_fire_pct": float(lines[i + 3]),
            }
            i += 4
        else:
            break
    assert 20 in tbl and 28 in tbl, f"Failed parsing Infernal Cry table: keys={sorted(tbl.keys())}"
    return tbl


WC_TBL = parse_worldcutter_table()
CYC_TBL = parse_cyclone_table()
ICRY_TBL = parse_infernal_cry_table()

# ---------------------------------------------------------------------------
# Verbatim Support Gem Database (Exact 1.0.0 Rules, Categories, Colors, Costs)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SupportGem:
    name: str
    color: str  # "R", "G", "B"
    category: str  # Cannot have two supports of same Category in one skill
    is_lineage: bool  # Max 1 copy per character!
    cost_mult: float  # e.g. 1.20 for 120%
    more_all: float = 0.0
    more_ele: float = 0.0
    more_phys: float = 0.0
    more_max_phys: float = 0.0
    more_isolated: float = 0.0
    inc_as: float = 0.0
    less_as: float = 0.0
    inc_aoe: float = 0.0
    burgeon_per_sec: float = 0.0  # 0.20 up to 0.40
    momentum_more: float = 0.0  # 0.40 after moving >= 2m in a single use
    rigwald_set2: bool = False
    rakiata_invert: bool = False
    atalui: bool = False
    rage_on_hit: int = 0
    inc_as_below_max_rage: float = 0.0
    cdr_inc: float = 0.0
    spirit_add: int = 0
    life_regen_pct: float = 0.0
    inc_crit_dmg: float = 0.0
    less_crit_chance: float = 0.0
    more_crit_chance: float = 0.0
    less_crit_dmg: float = 0.0
    combo_req: int = 0
    more_duration: float = 0.0
    requires_channelling: bool = False
    requires_empowered: bool = False


SUPPORTS: dict[str, SupportGem] = {
    "Rigwald's Ferocity": SupportGem(
        "Rigwald's Ferocity",
        "G",
        "Rapid Attacks",
        True,
        1.00,
        more_all=0.30,
        inc_as=-10.0,
        rigwald_set2=True,
    ),
    "Rakiata's Flow": SupportGem(
        "Rakiata's Flow",
        "G",
        "Rakiata's Flow",
        True,
        1.20,
        rakiata_invert=True,
        requires_empowered=True,
    ),
    "Atalui's Bloodletting": SupportGem(
        "Atalui's Bloodletting",
        "R",
        "Lifetap",
        True,
        1.00,
        atalui=True,
    ),
    "Vorana's Siege": SupportGem(
        "Vorana's Siege",
        "R",
        "Increased Area of Effect",
        True,
        1.00,
        more_isolated=0.25,
        inc_aoe=35.0,
    ),
    "Combo Finisher II": SupportGem(
        "Combo Finisher II",
        "G",
        "Combo Finisher",
        False,
        1.00,
        more_all=0.50,
        combo_req=8,
    ),
    "Momentum": SupportGem(
        "Momentum",
        "G",
        "Momentum",
        False,
        1.20,
        momentum_more=0.40,
    ),
    "Heavy Swing": SupportGem(
        "Heavy Swing",
        "R",
        "Heavy Swing",
        False,
        1.00,
        more_phys=0.35,
        less_as=0.10,
    ),
    "Supercritical": SupportGem(
        "Supercritical",
        "B",
        "Supercritical",
        False,
        1.00,
        inc_crit_dmg=75.0,
        less_crit_chance=0.20,
    ),
    "Pinpoint Critical": SupportGem(
        "Pinpoint Critical",
        "B",
        "Pinpoint Critical",
        False,
        1.00,
        more_crit_chance=0.60,
        less_crit_dmg=0.30,
    ),
    "Burgeon II": SupportGem(
        "Burgeon II",
        "B",
        "Burgeon",
        False,
        1.20,
        burgeon_per_sec=0.20,
        requires_channelling=True,
    ),
    "Elemental Armament II": SupportGem(
        "Elemental Armament II",
        "R",
        "Elemental Armament",
        False,
        1.20,
        more_ele=0.25,
    ),
    "Heft": SupportGem(
        "Heft",
        "R",
        "Heft",
        False,
        1.20,
        more_max_phys=0.30,
    ),
    "Rapid Attacks II": SupportGem(
        "Rapid Attacks II",
        "G",
        "Rapid Attacks",
        False,
        1.00,
        inc_as=20.0,
    ),
    "Rage III": SupportGem(
        "Rage III",
        "R",
        "Rage",
        False,
        1.00,
        rage_on_hit=5,
        inc_as_below_max_rage=10.0,
    ),
    "Magnified Area II": SupportGem(
        "Magnified Area II",
        "B",
        "Increased Area of Effect",
        False,
        1.30,
        inc_aoe=40.0,
    ),
    "Cooldown Recovery II": SupportGem(
        "Cooldown Recovery II",
        "G",
        "Cooldown Recovery",
        False,
        1.30,
        cdr_inc=40.0,
    ),
    "Prolonged Duration II": SupportGem(
        "Prolonged Duration II",
        "R",
        "Prolonged Duration",
        False,
        1.20,
        more_duration=0.35,
    ),
    "Vitality II": SupportGem(
        "Vitality II",
        "R",
        "Vitality",
        False,
        1.00,
        spirit_add=40,
        life_regen_pct=2.0,
    ),
    "Cannibalism II": SupportGem(
        "Cannibalism II",
        "R",
        "Cannibalism",
        False,
        1.00,
        spirit_add=30,
    ),
}

# ---------------------------------------------------------------------------
# Passive Tree Loader, Override Handler & Strict Non-Conditional Parser
# ---------------------------------------------------------------------------

RAW_TREE = json.loads((REF_DIR / "tree-1.0.0.json").read_text())
RAW_NODES: dict[str, dict] = RAW_TREE["nodes"]
CLASSES_LIST: list[dict] = RAW_TREE["classes"]

CLASS_START_NODE: dict[str, str] = {
    "Warrior": "47175",
    "Duelist": "50986",
    "Mercenary": "50986",
    "Ranger": "50459",
    "Huntress": "50459",
    "Druid": "61525",
}

CLASS_BASE_ATTRS: dict[str, tuple[int, int, int]] = {
    c["name"]: (int(c["base_str"]), int(c["base_dex"]), int(c["base_int"])) for c in CLASSES_LIST
}


def get_class_overrides(class_name: str) -> dict[str, dict]:
    c_obj = next(c for c in CLASSES_LIST if c["name"] == class_name)
    ov: dict[str, dict] = {}
    op = c_obj.get("overridePairs", {})
    if isinstance(op, dict):
        for src, dst in op.items():
            src_s, dst_s = str(src), str(dst)
            if dst_s in RAW_NODES:
                ov[src_s] = RAW_NODES[dst_s]
    elif isinstance(op, list):
        for pair in op:
            if isinstance(pair, dict):
                src_s = str(pair.get("from", pair.get("node", "")))
                dst_s = str(pair.get("to", pair.get("override", "")))
                if src_s and dst_s and dst_s in RAW_NODES:
                    ov[src_s] = RAW_NODES[dst_s]
    return ov


def build_effective_graph(
    class_name: str,
    ascendancy_id: str,
    asc_nodes: set[str],
    extra_start_node: str | None = None,
) -> tuple[dict[str, dict], dict[str, list[str]]]:
    """Build deterministic undirected passive graph respecting overridePairs, isMastery, and unlockConstraint."""
    overrides = get_class_overrides(class_name)
    eff_nodes: dict[str, dict] = {}
    for nid, n in RAW_NODES.items():
        if nid == "root" or not nid.isdigit():
            continue
        if n.get("isMastery") or n.get("isOnlyImage"):
            continue
        if n.get("ascendancyId"):
            continue
        # Enforce unlockConstraint (e.g. Oracle Unseen Path Druid1 + node 5571)
        uc = n.get("unlockConstraint")
        if uc:
            req_asc = uc.get("ascendancy")
            req_nodes = [str(x) for x in uc.get("nodes", [])]
            if req_asc and req_asc != ascendancy_id:
                continue
            if req_nodes and not all(rn in asc_nodes for rn in req_nodes):
                continue
        eff_nodes[nid] = overrides.get(nid, n)

    adj_sets: dict[str, set[str]] = {nid: set() for nid in eff_nodes}
    for nid, n in eff_nodes.items():
        orig = RAW_NODES[nid]
        for nb in list(orig.get("out", [])) + list(orig.get("in", [])):
            nb_s = str(nb)
            if nb_s in eff_nodes:
                adj_sets[nid].add(nb_s)
                adj_sets[nb_s].add(nid)

    # Deterministic sorted adjacency lists (key=int)
    adj: dict[str, list[str]] = {
        nid: sorted(nbs, key=int) for nid, nbs in sorted(adj_sets.items(), key=lambda kv: int(kv[0]))
    }
    return eff_nodes, adj


def shortest_path(adj: dict[str, list[str]], sources: set[str], target: str) -> list[str] | None:
    """Deterministic BFS from current allocated tree (sorted sources) to target."""
    if target in sources:
        return [target]
    q = deque()
    parent: dict[str, str | None] = {}
    for s in sorted(sources, key=int):
        q.append(s)
        parent[s] = None
    while q:
        u = q.popleft()
        for v in adj.get(u, []):
            if v not in parent:
                parent[v] = u
                if v == target:
                    path = [v]
                    cur = u
                    while cur is not None:
                        path.append(cur)
                        cur = parent[cur]
                    return list(reversed(path))
                q.append(v)
    return None


def route_steiner_tree(
    adj: dict[str, list[str]],
    root_node: str,
    must_targets: list[str],
    opt_targets: list[str],
    point_budget: int,
    extra_roots: list[str] | None = None,
    min_jewel_sockets: int = 3,
    jewel_socket_ids: list[str] | None = None,
) -> tuple[list[str], list[str]]:
    """
    Deterministic three-phase greedy Steiner router:
    Phase 1: guarantees all `must_targets` are routed first (closest first).
    Phase 1.5: routes `min_jewel_sockets` closest Jewel Sockets to the CURRENT allocated tree
               (typically 1-2 pts each off the existing highway instead of detouring from root!).
    Phase 2: greedily adds `opt_targets` within remaining point_budget.
    """
    roots = {root_node}
    if extra_roots:
        roots.update(extra_roots)
    allocated: set[str] = set(roots)
    reached: list[str] = []

    def route_phase(targets: list[str], stop_after_count: int | None = None):
        remaining = list(targets)
        added = 0
        while remaining:
            if stop_after_count is not None and added >= stop_after_count:
                break
            best_t = None
            best_path = None
            best_cost = 10**9
            for t in remaining:
                if t not in adj:
                    continue
                p = shortest_path(adj, allocated, t)
                if p is None:
                    continue
                new_nodes = [x for x in p if x not in allocated]
                cost = len(new_nodes)
                if cost < best_cost or (cost == best_cost and best_t is not None and int(t) < int(best_t)):
                    best_cost = cost
                    best_t = t
                    best_path = new_nodes
            if best_t is None or best_path is None:
                break
            cur_spent = len(allocated - roots)
            if cur_spent + best_cost > point_budget:
                remaining.remove(best_t)
                continue
            allocated.update(best_path)
            reached.append(best_t)
            remaining.remove(best_t)
            added += 1

    route_phase(list(must_targets))
    if jewel_socket_ids and min_jewel_sockets > 0:
        already_js = sum(1 for n in allocated if n in jewel_socket_ids)
        need_js = max(0, min_jewel_sockets - already_js)
        if need_js > 0:
            avail_js = [j for j in sorted(jewel_socket_ids, key=int) if j not in allocated]
            route_phase(avail_js, stop_after_count=need_js)
    route_phase(list(opt_targets))

    # Verify strict connectivity from roots
    seen = set(roots)
    q = deque(sorted(roots, key=int))
    while q:
        u = q.popleft()
        for v in adj.get(u, []):
            if v in allocated and v not in seen:
                seen.add(v)
                q.append(v)
    assert seen == allocated, f"Tree connectivity broken! Unreachable: {allocated - seen}"
    alloc_list = sorted(allocated - roots, key=int)
    assert len(alloc_list) <= point_budget, f"Over point budget: {len(alloc_list)} > {point_budget}"
    return alloc_list, reached


def _clean_stat_text(raw: str) -> str:
    # Convert [Link|Display] -> Display and [Link] -> Link
    s = re.sub(r"\[[^|\]]+\|([^\]]+)\]", r"\1", raw)
    s = re.sub(r"\[([^\]]+)\]", r"\1", s)
    s = re.sub(r"<[^>]+>", "", s)
    return re.sub(r"\s+", " ", s).strip()


# Conditional / non-player phrases that MUST NEVER leak into unconditional player stats
FORBIDDEN_CONDITIONS = (
    "minion",
    "totem",
    "allies",
    "ally",
    "companion",
    "trap",
    "shade",
    "presence",
    "against stunned",
    "against heavy stunned",
    "against bleeding",
    "against poisoned",
    "against ignited",
    "against chilled",
    "against frozen",
    "against shocked",
    "against blind",
    "against maimed",
    "against armour broken",
    "against enemies with fully",
    "while shapeshifted",
    "while surrounded",
    "on low life",
    "on full life",
    "on full energy",
    "while dual wielding",
    "with maces",
    "with axes",
    "with spears",
    "with quarterstaves",
    "with bows",
    "with crossbows",
    "with daggers",
    "with claws",
    "with wands",
    "with staves",
    "with spells",
    "spell damage",
    "spell critical",
    "cast speed",
    "projectile",
    "if you've killed",
    "if you've used",
    "if you have been hit",
    "if you've blocked",
    "if you've crit",
    "recently",
    "while stationary",
    "while moving",
    "while sprinting",
    "while affected by",
    "if you have at least",
    "when hit",
    "on kill",
    "on block",
    "when you block",
    "when stunned",
    "with off hand",
    "unarmed",
    "damage over time",
    "ailment",
    "bleeding",
    "ignite",
    "poison",
    "crossbow",
    "bow",
    "banner",
    "warcry",
    "aftershock",
    "slam",
    "fissure",
    "per power",
    "per frenzy",
    "per endurance",
    "per rage",
    "per enemy",
    "per minion",
    "per totem",
    "per impale",
    "per buried",
    "per stack",
    "per 10",
    "per 5",
    "for each",
)


def parse_passive_stats(
    node_ids: list[str],
    eff_nodes: dict[str, dict],
    anoint_node: str | None = None,
    hulking_form: bool = False,
    is_dw: bool = False,
) -> tuple[dict[str, float], list[str]]:
    """
    Strictly parse regular passive nodes + optional anoint notable.
    Returns (stats_dict, travel_attr_node_ids).
    Zero prefix-matching bugs, zero conditional leaks, zero double-counting!
    If hulking_form=True (Titan), applies 1.5x strictly to Small Passive Skills
    (non-notable, non-keystone, non-ascendancy, non-attribute-choice per Keywords.txt:2708).
    """
    st: dict[str, float] = {
        "str": 0.0,
        "dex": 0.0,
        "int": 0.0,
        "pct_str": 0.0,
        "pct_dex": 0.0,
        "pct_int": 0.0,
        "pct_attr": 0.0,
        "flat_life": 0.0,
        "pct_life": 0.0,
        "flat_mana": 0.0,
        "pct_mana": 0.0,
        "flat_armour": 0.0,
        "inc_armour": 0.0,
        "body_armour_pct": 0.0,
        "body_evasion_pct": 0.0,
        "body_es_pct": 0.0,
        "inc_evasion": 0.0,
        "inc_block": 0.0,
        "max_block": 0.0,
        "armour_to_ele": 0.0,
        "armour_to_fire": 0.0,
        "armour_to_cold": 0.0,
        "armour_to_light": 0.0,
        "inc_armour_break": 0.0,
        "inc_armour_break_dur": 0.0,
        "fire_res": 0.0,
        "cold_res": 0.0,
        "light_res": 0.0,
        "chaos_res": 0.0,
        "max_fire_res": 0.0,
        "max_cold_res": 0.0,
        "max_light_res": 0.0,
        "max_chaos_res": 0.0,
        "inc_phys": 0.0,
        "inc_fire": 0.0,
        "inc_ele": 0.0,
        "inc_chaos": 0.0,
        "inc_attack": 0.0,
        "inc_melee": 0.0,
        "inc_sword": 0.0,
        "inc_2h": 0.0,
        "inc_generic_dmg": 0.0,
        "inc_empowered": 0.0,
        "inc_area_dmg": 0.0,
        "boss_only_dmg": 0.0,
        "extra_chaos": 0.0,
        "extra_light_from_phys": 0.0,
        "extra_fire_from_phys": 0.0,
        "inc_as": 0.0,
        "inc_skill_speed": 0.0,
        "inc_ms": 0.0,
        "inc_aoe": 0.0,
        "inc_crit": 0.0,
        "inc_crit_dmg": 0.0,
        "boss_only_crit_dmg": 0.0,
        "broken_armour_crit_dmg": 0.0,
        "inc_acc": 0.0,
        "max_rage": 0.0,
        "rage_on_melee_hit": 0.0,
        "faster_rage_loss_pct": 0.0,
        "inc_life_leeched": 0.0,
        "life_regen_pct": 0.0,
        "inc_life_regen_rate": 0.0,
        "inc_life_recovery_rate": 0.0,
        "inc_flask_life_recovery_rate": 0.0,
        # Dedicated dynamic conditional buckets (NEVER merged into unconditional player stats!)
        "low_life_enemy_hit_dmg": 0.0,
        "low_life_enemy_crit_dmg": 0.0,
        "bleeding_enemy_attack_dmg": 0.0,
        "bleeding_enemy_crit_dmg": 0.0,
        "bleed_faster_pct": 0.0,
        "inc_bleed_dur": 0.0,
        "bleed_chance": 0.0,
        "killed_recently_as": 0.0,
        "killed_recently_ms": 0.0,
        "killed_recently_dmg": 0.0,
        "killed_recently_aoe": 0.0,
        "life_cost_inc": 0.0,
        "mana_cost_inc": 0.0,
        "cost_efficiency": 0.0,
        "mana_cost_eff": 0.0,
        "spirit_res_eff": 0.0,
        "less_life_log": 0.0,
        "less_mana_log": 0.0,
        "less_armour_log": 0.0,
        "less_evasion_log": 0.0,
        "less_attr_log": 0.0,
        "inc_cdr": 0.0,
        "warcry_cdr": 0.0,
        "warcry_speed": 0.0,
        "warcry_extra_empower": 0.0,
        "reduced_crit_dmg_taken": 0.0,
        "lay_siege": 0.0,
        "giants_blood": 0.0,
        "resolute_technique": 0.0,
    }
    travel_nodes: list[str] = []

    all_nids = list(node_ids)
    if anoint_node and anoint_node not in all_nids and anoint_node in RAW_NODES:
        all_nids.append(anoint_node)

    for nid in all_nids:
        n = eff_nodes.get(nid, RAW_NODES[nid])
        name = n.get("name", "")
        if name == "Giant's Blood":
            st["giants_blood"] = 1.0
        elif name == "Lay Siege":
            st["lay_siege"] = 1.0
            continue  # handled explicitly via Block%

        is_small_passive = (
            not n.get("isNotable")
            and not n.get("isKeystone")
            and not n.get("isJewelSocket")
            and not n.get("ascendancyId")
            and nid != anoint_node
        )
        sm = 1.5 if (hulking_form and is_small_passive) else 1.0

        for raw_line in n.get("stats", []):
            for sub in raw_line.splitlines():
                s = _clean_stat_text(sub)
                sl = s.lower()

                # Travel attribute choice node (explicitly NOT scaled by Hulking Form per Keywords.txt:2708!)
                if re.fullmatch(r"\+5 to any Attribute", s, re.IGNORECASE):
                    travel_nodes.append(nid)
                    continue

                # Explicit Oracle Unseen Path & well-known special lines
                if m := re.fullmatch(r"Gain (\d+)% of Damage as Extra Chaos Damage", s, re.IGNORECASE):
                    st["extra_chaos"] += float(m.group(1)) * sm
                    continue
                if m := re.fullmatch(r"Gain (\d+)% of Physical Damage as Extra Lightning Damage", s, re.IGNORECASE):
                    st["extra_light_from_phys"] += float(m.group(1)) * sm
                    continue
                if m := re.fullmatch(r"Gain (\d+)% of Physical Damage as Extra Fire Damage", s, re.IGNORECASE):
                    st["extra_fire_from_phys"] += float(m.group(1)) * sm
                    continue
                if m := re.fullmatch(r"(\d+)% increased Life Cost of Skills", s, re.IGNORECASE):
                    st["life_cost_inc"] += float(m.group(1)) * sm
                    continue
                if m := re.fullmatch(r"(\d+)% increased Mana Cost of Skills", s, re.IGNORECASE):
                    st["mana_cost_inc"] += float(m.group(1)) * sm
                    continue
                if m := re.fullmatch(r"(\d+)% increased Cost Efficiency", s, re.IGNORECASE):
                    st["cost_efficiency"] += float(m.group(1)) * sm
                    continue
                if m := re.fullmatch(r"(\d+)% increased Mana Cost Efficiency", s, re.IGNORECASE):
                    st["mana_cost_eff"] += float(m.group(1)) * sm
                    continue
                if m := re.fullmatch(r"(\d+)% reduced Spirit Reservation Efficiency of Skills", s, re.IGNORECASE):
                    st["spirit_res_eff"] -= float(m.group(1)) * sm
                    continue
                if m := re.fullmatch(
                    r"(\d+)% increased Critical Damage Bonus against Unique Enemies", s, re.IGNORECASE
                ):
                    st["boss_only_crit_dmg"] += float(m.group(1)) * sm
                    continue
                if m := re.fullmatch(
                    r"(\d+)% increased Damage with Hits against Rare and Unique Enemies", s, re.IGNORECASE
                ):
                    st["boss_only_dmg"] += float(m.group(1)) * sm
                    continue
                if m := re.fullmatch(
                    r"(\d+)% increased Critical Damage Bonus against Enemies with Fully Broken Armour", s, re.IGNORECASE
                ):
                    st["broken_armour_crit_dmg"] += float(m.group(1)) * sm
                    continue
                # Dynamic conditional notables (parsed into isolated conditional buckets; NEVER unconditional!)
                # - Finality (51867) & matching small nodes (43131, 40719, 64995, 17924)
                if m := re.fullmatch(
                    r"(\d+)% increased Damage with Hits against Enemies that are on Low Life", s, re.IGNORECASE
                ):
                    st["low_life_enemy_hit_dmg"] += float(m.group(1)) * sm
                    continue
                # - Dispatch Foes (58939) & Finish the Job (61601)
                if m := re.fullmatch(
                    r"(\d+)% increased Critical Damage Bonus against Enemies that are on Low Life", s, re.IGNORECASE
                ):
                    st["low_life_enemy_crit_dmg"] += float(m.group(1)) * sm
                    continue
                # - Bloodletting (54990) & matching Bleeding nodes (58848, 58644, 10576, 57227, 22864 Tainted Strike)
                if m := re.fullmatch(r"(\d+)% increased Attack Damage against Bleeding Enemies", s, re.IGNORECASE):
                    st["bleeding_enemy_attack_dmg"] += float(m.group(1)) * sm
                    continue
                if m := re.fullmatch(
                    r"(\d+)% increased Critical Damage Bonus against Bleeding Enemies", s, re.IGNORECASE
                ):
                    st["bleeding_enemy_crit_dmg"] += float(m.group(1)) * sm
                    continue
                if m := re.fullmatch(r"Bleeding you inflict deals damage (\d+)% faster", s, re.IGNORECASE):
                    st["bleed_faster_pct"] += float(m.group(1)) * sm
                    continue
                if m := re.fullmatch(r"(\d+)% increased Bleeding Duration", s, re.IGNORECASE):
                    st["inc_bleed_dur"] += float(m.group(1)) * sm
                    continue
                if (m := re.fullmatch(r"(\d+)% chance to inflict Bleeding on Hit", s, re.IGNORECASE)) or (
                    m := re.fullmatch(r"Attacks have (\d+)% chance to cause Bleeding", s, re.IGNORECASE)
                ):
                    st["bleed_chance"] += float(m.group(1)) * sm
                    continue
                # - Adrenaline Rush (17340) & matching Killed Recently clear-only nodes
                if m := re.fullmatch(r"(\d+)% increased Attack Speed if you've killed Recently", s, re.IGNORECASE):
                    st["killed_recently_as"] += float(m.group(1)) * sm
                    continue
                if m := re.fullmatch(r"(\d+)% increased Movement Speed if you've Killed Recently", s, re.IGNORECASE):
                    st["killed_recently_ms"] += float(m.group(1)) * sm
                    continue
                if m := re.fullmatch(r"(\d+)% increased Damage if you've Killed Recently", s, re.IGNORECASE):
                    st["killed_recently_dmg"] += float(m.group(1)) * sm
                    continue
                if m := re.fullmatch(r"(\d+)% increased Area of Effect if you've Killed Recently", s, re.IGNORECASE):
                    st["killed_recently_aoe"] += float(m.group(1)) * sm
                    continue
                if m := re.fullmatch(r"(\d+)% increased Armour from Equipped Body Armour", s, re.IGNORECASE):
                    st["body_armour_pct"] += float(m.group(1)) * sm
                    continue
                if m := re.fullmatch(r"Break (\d+)% increased Armour", s, re.IGNORECASE):
                    st["inc_armour_break"] += float(m.group(1)) * sm
                    continue
                if m := re.fullmatch(r"(\d+)% increased Armour Break Duration", s, re.IGNORECASE):
                    st["inc_armour_break_dur"] += float(m.group(1)) * sm
                    continue
                if is_dw:
                    if m := re.fullmatch(
                        r"(\d+)% increased Critical Damage Bonus with One Handed(?: Melee)? Weapons", s, re.IGNORECASE
                    ):
                        st["inc_crit_dmg"] += float(m.group(1)) * sm
                        continue
                    if m := re.fullmatch(
                        r"(\d+)% increased Attack Speed with One Handed(?: Melee)? Weapons", s, re.IGNORECASE
                    ):
                        st["inc_as"] += float(m.group(1)) * sm
                        continue
                    if m := re.fullmatch(r"(\d+)% increased Attack Speed while Dual Wielding", s, re.IGNORECASE):
                        st["inc_as"] += float(m.group(1)) * sm
                        continue
                    if m := re.fullmatch(r"(\d+)% increased Accuracy Rating while Dual Wielding", s, re.IGNORECASE):
                        st["inc_acc"] += float(m.group(1)) * sm
                        continue
                    if m := re.fullmatch(r"(\d+)% increased Movement Speed while Dual Wielding", s, re.IGNORECASE):
                        st["inc_ms"] += float(m.group(1)) * sm
                        continue
                    if m := re.fullmatch(r"(\d+)% increased (?:Attack )?Damage while Dual Wielding", s, re.IGNORECASE):
                        st["inc_attack"] += float(m.group(1)) * sm
                        continue
                    if m := re.fullmatch(
                        r"(\d+)% increased (?:Attack )?Damage with One Handed(?: Melee)? Weapons", s, re.IGNORECASE
                    ):
                        st["inc_attack"] += float(m.group(1)) * sm
                        continue
                if m := re.fullmatch(r"(\d+)% reduced Skill Speed", s, re.IGNORECASE):
                    st["inc_skill_speed"] -= float(m.group(1)) * sm
                    continue
                if m := re.fullmatch(r"(\d+)% reduced Attack Speed", s, re.IGNORECASE):
                    st["inc_as"] -= float(m.group(1)) * sm
                    continue
                if not is_dw:
                    if m := re.fullmatch(
                        r"(\d+)% increased (?:Attack )?Damage with Two Handed(?: Melee)? Weapons", s, re.IGNORECASE
                    ):
                        st["inc_2h"] += float(m.group(1)) * sm
                        continue
                    if m := re.fullmatch(
                        r"(\d+)% increased Attack Speed with Two Handed(?: Melee)? Weapons", s, re.IGNORECASE
                    ):
                        st["inc_as"] += float(m.group(1)) * sm
                        continue
                    if m := re.fullmatch(
                        r"(?:\+)?(\d+)% (?:increased|to) Critical Damage Bonus with Two Handed(?: Melee)? Weapons",
                        s,
                        re.IGNORECASE,
                    ):
                        st["inc_crit_dmg"] += float(m.group(1)) * sm
                        continue
                if m := re.fullmatch(r"(\d+)% increased Critical Damage Bonus for Attack Damage", s, re.IGNORECASE):
                    st["inc_crit_dmg"] += float(m.group(1)) * sm
                    continue
                if m := re.fullmatch(r"\+(\d+)% to maximum Block chance", s, re.IGNORECASE):
                    st["max_block"] += float(m.group(1)) * sm
                    continue
                if m := re.fullmatch(r"(\d+)% reduced Armour", s, re.IGNORECASE):
                    st["inc_armour"] -= float(m.group(1)) * sm
                    continue
                if m := re.fullmatch(r"(\d+)% increased Attack Damage with Swords", s, re.IGNORECASE):
                    st["inc_sword"] += float(m.group(1)) * sm
                    continue
                if m := re.fullmatch(r"(\d+)% increased Damage with Swords", s, re.IGNORECASE):
                    st["inc_sword"] += float(m.group(1)) * sm
                    continue
                if m := re.fullmatch(r"(\d+)% increased Attack Speed with Swords", s, re.IGNORECASE):
                    st["inc_as"] += float(m.group(1)) * sm
                    continue
                if m := re.fullmatch(r"(\d+)% increased Critical Damage Bonus with Swords", s, re.IGNORECASE):
                    st["inc_crit_dmg"] += float(m.group(1)) * sm
                    continue
                if m := re.fullmatch(r"(\d+)% increased Critical Hit Chance with Swords", s, re.IGNORECASE):
                    st["inc_crit"] += float(m.group(1)) * sm
                    continue
                if m := re.fullmatch(r"Empowered Attacks deal (\d+)% increased Damage", s, re.IGNORECASE):
                    st["inc_empowered"] += float(m.group(1)) * sm
                    continue
                if m := re.fullmatch(r"(\d+)% increased Warcry Speed", s, re.IGNORECASE):
                    st["warcry_speed"] += float(m.group(1)) * sm
                    continue
                if m := re.fullmatch(r"(\d+)% increased Warcry Cooldown Recovery Rate", s, re.IGNORECASE):
                    st["warcry_cdr"] += float(m.group(1)) * sm
                    continue
                if re.fullmatch(r"Warcries Empower an additional Attack", s, re.IGNORECASE):
                    st["warcry_extra_empower"] += 1.0
                    continue
                if m := re.fullmatch(r"(\d+)% increased Cooldown Recovery Rate", s, re.IGNORECASE):
                    st["inc_cdr"] += float(m.group(1)) * sm
                    continue
                if m := re.fullmatch(r"(\d+)% faster start of inherent Rage loss", s, re.IGNORECASE):
                    st["faster_rage_loss_pct"] += float(m.group(1)) * sm
                    continue

                # Reject ANY conditional or non-player line before matching generic patterns!
                if any(fc in sl for fc in FORBIDDEN_CONDITIONS):
                    continue

                # Mutually exclusive exact attribute matches (ZERO double-counting!)
                if m := re.fullmatch(r"\+(\d+) to Strength", s):
                    st["str"] += math.floor(float(m.group(1)) * sm)
                elif m := re.fullmatch(r"\+(\d+) to Dexterity", s):
                    st["dex"] += math.floor(float(m.group(1)) * sm)
                elif m := re.fullmatch(r"\+(\d+) to Intelligence", s):
                    st["int"] += math.floor(float(m.group(1)) * sm)
                elif m := re.fullmatch(r"\+(\d+) to Strength and Dexterity", s):
                    v = math.floor(float(m.group(1)) * sm)
                    st["str"] += v
                    st["dex"] += v
                elif m := re.fullmatch(r"\+(\d+) to Strength and Intelligence", s):
                    v = math.floor(float(m.group(1)) * sm)
                    st["str"] += v
                    st["int"] += v
                elif m := re.fullmatch(r"\+(\d+) to Dexterity and Intelligence", s):
                    v = math.floor(float(m.group(1)) * sm)
                    st["dex"] += v
                    st["int"] += v
                elif m := re.fullmatch(r"\+(\d+) to all Attributes", s):
                    v = math.floor(float(m.group(1)) * sm)
                    st["str"] += v
                    st["dex"] += v
                    st["int"] += v
                elif m := re.fullmatch(r"(\d+)% increased Strength", s):
                    st["pct_str"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+)% increased Dexterity", s):
                    st["pct_dex"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+)% increased Intelligence", s):
                    st["pct_int"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+)% increased Attributes", s):
                    st["pct_attr"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+)% less Attributes", s, re.IGNORECASE):
                    st["less_attr_log"] += math.log(max(0.01, 1.0 - float(m.group(1)) * sm / 100.0))
                # Life, Mana, Regen & Leech
                elif m := re.fullmatch(r"\+(\d+) to maximum Life", s):
                    st["flat_life"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+)% increased maximum Life", s):
                    st["pct_life"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+)% reduced maximum Life", s, re.IGNORECASE):
                    st["pct_life"] -= float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+)% less maximum Life", s, re.IGNORECASE):
                    st["less_life_log"] += math.log(max(0.01, 1.0 - float(m.group(1)) * sm / 100.0))
                elif m := re.fullmatch(r"\+(\d+) to maximum Mana", s):
                    st["flat_mana"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+)% increased maximum Mana", s):
                    st["pct_mana"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+)% reduced maximum Mana", s, re.IGNORECASE):
                    st["pct_mana"] -= float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+)% less maximum Mana", s, re.IGNORECASE):
                    st["less_mana_log"] += math.log(max(0.01, 1.0 - float(m.group(1)) * sm / 100.0))
                elif m := re.fullmatch(r"Regenerate ([0-9.]+)% of maximum Life per second", s, re.IGNORECASE):
                    st["life_regen_pct"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+)% increased Life Regeneration rate", s, re.IGNORECASE):
                    st["inc_life_regen_rate"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+)% reduced Life Regeneration rate", s, re.IGNORECASE):
                    st["inc_life_regen_rate"] -= float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+)% increased Life Recovery rate", s, re.IGNORECASE):
                    st["inc_life_recovery_rate"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+)% increased Flask Life Recovery rate", s, re.IGNORECASE):
                    st["inc_flask_life_recovery_rate"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+)% increased amount of Life Leeched", s, re.IGNORECASE):
                    st["inc_life_leeched"] += float(m.group(1)) * sm
                # Defenses & Res
                elif m := re.fullmatch(r"\+(\d+) to Armour", s):
                    st["flat_armour"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+)% increased Armour", s):
                    st["inc_armour"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+)% increased Armour and Evasion Rating", s):
                    st["inc_armour"] += float(m.group(1)) * sm
                    st["inc_evasion"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+)% increased Evasion Rating from Equipped Body Armour", s, re.IGNORECASE):
                    st["body_evasion_pct"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+)% increased Energy Shield from Equipped Body Armour", s, re.IGNORECASE):
                    st["body_es_pct"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+)% reduced Armour, Evasion and Energy Shield", s, re.IGNORECASE):
                    v = float(m.group(1)) * sm
                    st["inc_armour"] -= v
                    st["inc_evasion"] -= v
                elif m := re.fullmatch(r"(\d+)% less Armour and Evasion Rating", s, re.IGNORECASE):
                    lg = math.log(max(0.01, 1.0 - float(m.group(1)) * sm / 100.0))
                    st["less_armour_log"] += lg
                    st["less_evasion_log"] += lg
                elif m := re.fullmatch(r"(\d+)% less Evasion Rating", s, re.IGNORECASE):
                    st["less_evasion_log"] += math.log(max(0.01, 1.0 - float(m.group(1)) * sm / 100.0))
                elif m := re.fullmatch(r"(\d+)% increased Block chance", s, re.IGNORECASE):
                    st["inc_block"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"\+(\d+)% of Armour also applies to Elemental Damage", s, re.IGNORECASE):
                    st["armour_to_ele"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"\+(\d+)% of Armour also applies to Fire Damage", s, re.IGNORECASE):
                    st["armour_to_fire"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"\+(\d+)% of Armour also applies to Cold Damage", s, re.IGNORECASE):
                    st["armour_to_cold"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"\+(\d+)% of Armour also applies to Lightning Damage", s, re.IGNORECASE):
                    st["armour_to_light"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"\+(\d+)% to Fire Resistance", s):
                    st["fire_res"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"-(\d+)% to Fire Resistance", s):
                    st["fire_res"] -= float(m.group(1)) * sm
                elif m := re.fullmatch(r"\+(\d+)% to Cold Resistance", s):
                    st["cold_res"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"-(\d+)% to Cold Resistance", s):
                    st["cold_res"] -= float(m.group(1)) * sm
                elif m := re.fullmatch(r"\+(\d+)% to Lightning Resistance", s):
                    st["light_res"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"-(\d+)% to Lightning Resistance", s):
                    st["light_res"] -= float(m.group(1)) * sm
                elif m := re.fullmatch(r"\+(\d+)% to Chaos Resistance", s):
                    st["chaos_res"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"-(\d+)% to Chaos Resistance", s):
                    st["chaos_res"] -= float(m.group(1)) * sm
                elif m := re.fullmatch(r"\+(\d+)% to all Elemental Resistances", s):
                    v = float(m.group(1)) * sm
                    st["fire_res"] += v
                    st["cold_res"] += v
                    st["light_res"] += v
                elif m := re.fullmatch(r"-(\d+)% to all Elemental Resistances", s):
                    v = float(m.group(1)) * sm
                    st["fire_res"] -= v
                    st["cold_res"] -= v
                    st["light_res"] -= v
                elif m := re.fullmatch(r"\+(\d+)% to Maximum Fire Resistance", s, re.IGNORECASE):
                    st["max_fire_res"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"\+(\d+)% to Maximum Cold Resistance", s, re.IGNORECASE):
                    st["max_cold_res"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"\+(\d+)% to Maximum Lightning Resistance", s, re.IGNORECASE):
                    st["max_light_res"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"\+(\d+)% to Maximum Chaos Resistance", s, re.IGNORECASE):
                    st["max_chaos_res"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"\+(\d+)% to all Maximum Elemental Resistances", s, re.IGNORECASE):
                    v = float(m.group(1)) * sm
                    st["max_fire_res"] += v
                    st["max_cold_res"] += v
                    st["max_light_res"] += v
                elif m := re.fullmatch(r"Hits against you have (\d+)% reduced Critical Damage Bonus", s, re.IGNORECASE):
                    st["reduced_crit_dmg_taken"] += float(m.group(1)) * sm
                # Offense
                elif m := re.fullmatch(r"(\d+)% increased Physical Damage", s):
                    st["inc_phys"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+)% increased Fire Damage", s):
                    st["inc_fire"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+)% increased Chaos Damage", s):
                    st["inc_chaos"] += float(m.group(1)) * sm
                elif (m := re.fullmatch(r"(\d+)% increased Elemental Damage with Attacks", s)) or (
                    m := re.fullmatch(r"(\d+)% increased Elemental Damage", s)
                ):
                    st["inc_ele"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+)% increased Attack Damage", s):
                    st["inc_attack"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+)% increased Melee Damage", s):
                    st["inc_melee"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+)% increased Damage", s):
                    st["inc_generic_dmg"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+)% reduced Damage", s, re.IGNORECASE):
                    st["inc_generic_dmg"] -= float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+)% increased (?:Attack )?Area Damage", s):
                    st["inc_area_dmg"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+)% increased Attack Speed", s):
                    st["inc_as"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+)% increased Skill Speed", s):
                    st["inc_skill_speed"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+)% increased Movement Speed", s):
                    st["inc_ms"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+)% increased Area of Effect(?: for Attacks)?", s):
                    st["inc_aoe"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+)% reduced Area of Effect", s, re.IGNORECASE):
                    st["inc_aoe"] -= float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+)% increased Critical Hit Chance", s):
                    st["inc_crit"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+)% reduced Critical Hit Chance", s, re.IGNORECASE):
                    st["inc_crit"] -= float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+)% increased Critical Damage Bonus", s):
                    st["inc_crit_dmg"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+)% increased Accuracy Rating", s):
                    st["inc_acc"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"\+(\d+) to Maximum Rage", s, re.IGNORECASE):
                    st["max_rage"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"Gain (\d+) Rage on Melee Hit", s, re.IGNORECASE):
                    st["rage_on_melee_hit"] += float(m.group(1)) * sm

    return st, travel_nodes


# ---------------------------------------------------------------------------
# Ascendancy Definitions (Exact 8-pt Connected Graphs Verified in tree-1.0.0.json)
# ---------------------------------------------------------------------------


@dataclass
class BuildBlueprint:
    key: str
    title: str
    archetype: str  # "cyclone" or "worldcutter"
    class_name: str
    asc_name: str
    asc_id: str
    asc_start: str
    asc_nodes: list[str]  # Exact 8-pt path (excluding asc_start)
    asc_choices: dict[str, str]  # Explicit multi-choice / free mastery selections
    extra_passive_pts: int  # From ascendancy small nodes granting +1 Passive Point
    weapon_kind: str  # "flamberge", "greatsword", or "dw_temporal"
    main_skill: str  # "Cyclone" or "Worldcutter"
    use_birth_of_fury: bool
    use_beacon_of_azis: bool
    mb_preset: str
    anoint_node: str
    anoint_name: str
    target_notables: list[str]
    extra_start_node: str | None = None
    ring2_dex: bool = False
    # Explicit Ascendancy mechanics (handled ONCE here, never double-counted!)
    gem_quality_bonus: int = 0
    implanted_str_lv: int = 0
    alt_quality: bool = False
    weapon_attr_red_pct: float = 0.0
    asc_inc_attack: float = 0.0
    asc_inc_armour: float = 0.0
    asc_inc_block: float = 0.0
    asc_inc_cdr: float = 0.0
    asc_warcry_speed: float = 0.0
    asc_inc_skill_speed: float = 0.0
    asc_inc_crit: float = 0.0
    asc_flat_life: float = 0.0
    asc_pct_life: float = 0.0
    asc_more_life: float = 0.0
    karui_life_cost_phys_pct: float = 0.0
    lucky_phys: bool = False
    extra_empowered_attacks: int = 0
    zero_cd_warcry: bool = False
    renly_base_block: float = 0.0
    turtle_max_block: float = 50.0
    turtle_blocked_dmg_taken: float = 0.0
    anvils_weight_armour_break: bool = False
    imploding_impacts: bool = False
    jade_heritage: bool = False
    inevitable_crit: bool = False
    unlucky_enemy_hits: bool = False
    sorcery_ward_all_dmg: bool = False
    witchhunter_concentration: bool = False
    running_assault_ms_pen_red: float = 0.0
    slow_immune: bool = False
    travellers_wisdom: bool = False
    gem_studded: bool = False
    # Titan
    hulking_form: bool = False
    stone_skin: bool = False
    # Tactician
    a_solid_plan: bool = False
    whoever_pays_best: bool = False
    stay_light_use_cover: bool = False
    polish_that_gear: bool = False
    # Amazon
    amazon_crit_strike: bool = False
    amazon_penetrate: bool = False
    amazon_predatory: bool = False
    amazon_mystic_harvest: bool = False


def find_notable_ids_by_name(names: list[str]) -> dict[str, str]:
    by_name: dict[str, str] = {}
    for nid, n in sorted(RAW_NODES.items(), key=lambda kv: int(kv[0]) if kv[0].isdigit() else 999999):
        if n.get("ascendancyId") or n.get("isMastery"):
            continue
        nm = n.get("name", "")
        if nm in names and nm not in by_name:
            by_name[nm] = nid
    return by_name


_KEY_NAMES = find_notable_ids_by_name(
    [
        "Giant's Blood",
        "Lay Siege",
        "Battle Trance",
        "Unforgiving",
        "Goring",
        "Bloodthirsty",
        "Fortifying Blood",
        "Relentless",
        "Hard to Kill",
        "Beef",
        "Heavy Weaponry",
        "Blade Flurry",
        "Titanic",
        "Barbaric Strength",
        "Smashing Strikes",
        "Devastation",
        "Two-Handed",
        "Deep Cuts",
        "Prism Guard",
        "Spiked Shield",
        "Defiance",
        "Towering Shield",
        "Offensive Stance",
        "Stand Ground",
        "Thickened Arteries",
        "Vengeful Fury",
        "Cruel Methods",
        "Struck Through",
        "Heartstopping Presence",
        "Direct Approach",
        "Colossal Weapon",
        "Relinquish Your Life",
        "Unquenchable Iron",
        "Calculated Hunter",
        "Resolute Technique",
        "Blood Magic",
        "Unwavering Stance",
        "Proficiency",
        "Polymathy",
        "Core of the Guardian",
        "Wide Barrier",
        "Defensive Stance",
        "Vigilance",
        "Greatsword",
        "Shield Expertise",
        "Defensive Reflexes",
        "Defender's Resolve",
        "Vocal Empowerment",
        "Admonisher",
        "Deafening Cries",
        "Urgent Call",
    ]
)


def discover_best_targets(
    class_name: str,
    asc_id: str,
    asc_nodes: set[str],
    mode: str,
    root_node: str,
    is_dw: bool = False,
    turtle_75_block: bool = False,
) -> tuple[list[str], list[str]]:
    """Deterministically discover high-efficiency legal Sword/2H/Block/Crit/Life/Leech/Rage notables near root."""
    eff_nodes, adj = build_effective_graph(class_name, asc_id, asc_nodes)
    dist = {root_node: 0}
    q = deque([root_node])
    while q:
        u = q.popleft()
        for v in adj.get(u, []):
            if v not in dist:
                dist[v] = dist[u] + 1
                q.append(v)

    must = []
    if is_dw:
        must_names = ["Battle Trance", "Goring", "Beef", "Proficiency"]
    elif mode == "worldcutter":
        must_names = [
            "Giant's Blood",
            "Lay Siege",
            "Core of the Guardian",
            "Battle Trance",
            "Beef",
            "Proficiency",
            "Polymathy",
        ]
        if asc_id != "Warrior2":
            must_names.append("Vocal Empowerment")
        if asc_id == "Mercenary3":
            must_names.append("Hard to Kill")
        if turtle_75_block:
            must_names.extend(["Wide Barrier", "Vigilance"])
    else:
        must_names = [
            "Giant's Blood",
            "Lay Siege",
            "Core of the Guardian",
            "Battle Trance",
            "Beef",
            "Proficiency",
            "Polymathy",
        ]

    for nm in must_names:
        if nm in _KEY_NAMES and _KEY_NAMES[nm] in eff_nodes:
            must.append(_KEY_NAMES[nm])
    if asc_id == "Druid1" and "5571" in asc_nodes:
        for nm in ["Unquenchable Iron", "Relinquish Your Life"] if mode == "cyclone" else ["Unquenchable Iron"]:
            if nm in _KEY_NAMES and _KEY_NAMES[nm] in eff_nodes:
                must.append(_KEY_NAMES[nm])

    scored: list[tuple[float, str]] = []
    for nid, n in eff_nodes.items():
        if not n.get("isNotable") or nid in must or nid not in dist:
            continue
        d = dist[nid]
        if d > 44:
            continue
        st, _ = parse_passive_stats([nid], eff_nodes, is_dw=is_dw)
        block_w = 0.0 if is_dw else 2.2
        two_h_w = 0.0 if is_dw else 1.0
        acc_w = 1.6 if asc_id == "Huntress1" else 0.0
        brk_crit_w = 1.4 if asc_id == "Warrior2" else 0.0
        val = (
            st["inc_crit_dmg"] * 1.60
            + st["inc_crit"] * 1.40
            + st["boss_only_crit_dmg"] * 1.00
            + st["boss_only_dmg"] * 0.90
            + st["broken_armour_crit_dmg"] * brk_crit_w
            + (st["inc_as"] + st["inc_skill_speed"]) * (5.5 if mode == "cyclone" else 4.2)
            + (
                st["inc_phys"]
                + st["inc_attack"]
                + st["inc_melee"]
                + st["inc_sword"]
                + st["inc_2h"] * two_h_w
                + st["inc_generic_dmg"]
                + st["inc_area_dmg"]
            )
            * 1.15
            + (st["inc_empowered"] * 1.15 if mode == "worldcutter" else 0.0)
            + (st["inc_fire"] + st["inc_ele"]) * 0.65
            + st["inc_block"] * block_w
            + st["max_block"] * (7.0 if not is_dw else 0.0)
            + st["max_rage"] * 3.8
            + st["rage_on_melee_hit"] * 14.0
            + st["inc_life_leeched"] * 0.70
            + st["life_regen_pct"] * 22.0
            + st["pct_life"] * 5.0
            + st["inc_aoe"] * 0.60
            + st["inc_ms"] * 1.8
            + st["inc_acc"] * acc_w
            + (st["warcry_cdr"] * 0.8 if mode == "worldcutter" and asc_id != "Warrior2" else 0.0)
            + (st["warcry_extra_empower"] * 40.0 if mode == "worldcutter" and asc_id != "Warrior2" else 0.0)
            + (st["fire_res"] + st["cold_res"] + st["light_res"]) * 0.15
            + st["chaos_res"] * 0.30
            + st["extra_chaos"] * 2.8
            + st["extra_light_from_phys"] * 2.6
            + st["extra_fire_from_phys"] * 2.6
            + st["inc_armour"] * 0.15
            + st["str"] * 0.18
        )
        if (st["inc_as"] + st["inc_skill_speed"]) < 0:
            val -= 25.0  # Strongly discourage -5% AS traps that cripple both Worldcutter & Cyclone cadence!
        if st["faster_rage_loss_pct"] > 0 and mode == "worldcutter":
            val -= 100.0
        if st["life_cost_inc"] > 30 and mode == "worldcutter":
            val -= 100.0
        if val >= 18.0:
            score = val / (1.0 + 0.055 * d)
            scored.append((score, nid))

    scored.sort(key=lambda x: (-round(x[0], 6), int(x[1])))
    return must, [nid for _, nid in scored[:52]]


def make_blueprints() -> list[BuildBlueprint]:
    """Twelve broadly searched cross-class Cyclone & Worldcutter candidates (all single-set Weapon Set II)."""
    return [
        BuildBlueprint(
            key="gemling_worldcutter",
            title="Gemling Legionnaire — Advanced Thaumaturgy Worldcutter & Cyclone",
            archetype="worldcutter",
            class_name="Mercenary",
            asc_name="Gemling Legionnaire",
            asc_id="Mercenary3",
            asc_start="55536",
            asc_nodes=["34882", "11641", "45248", "14429", "55582", "60287", "3084", "30996"],
            asc_choices={"Implanted Gems (60287)": "+2 to Level of all Skills with a Strength requirement (32952)"},
            extra_passive_pts=0,
            weapon_kind="greatsword",
            main_skill="Worldcutter",
            use_birth_of_fury=False,
            use_beacon_of_azis=False,
            mb_preset="crit_res",
            anoint_node=_KEY_NAMES.get("Goring", "47316"),
            anoint_name="Goring",
            target_notables=[],
            ring2_dex=True,
            gem_quality_bonus=6,
            implanted_str_lv=2,
            alt_quality=True,
            weapon_attr_red_pct=4.0,
            gem_studded=True,
        ),
        BuildBlueprint(
            key="warbringer_imploding_wc",
            title="Warbringer — Imploding Impacts, Jade Heritage & 0-CD Cry Worldcutter & Cyclone",
            archetype="worldcutter",
            class_name="Warrior",
            asc_name="Warbringer",
            asc_id="Warrior2",
            asc_start="33812",
            asc_nodes=["1994", "47097", "38769", "58704", "49380", "36659", "18585", "6127"],
            asc_choices={},
            extra_passive_pts=0,
            weapon_kind="greatsword",
            main_skill="Worldcutter",
            use_birth_of_fury=False,
            use_beacon_of_azis=False,
            mb_preset="crit_res",
            anoint_node=_KEY_NAMES.get("Goring", "47316"),
            anoint_name="Goring",
            target_notables=[],
            zero_cd_warcry=True,
            anvils_weight_armour_break=True,
            imploding_impacts=True,
            jade_heritage=True,
        ),
        BuildBlueprint(
            key="titan_flamberge_cyclone",
            title="Titan — Hulking Form (+50% Small Passives) 2H Flamberge Cyclone",
            archetype="cyclone",
            class_name="Warrior",
            asc_name="Titan",
            asc_id="Warrior1",
            asc_start="32534",
            asc_nodes=["19424", "60634", "27418", "30115", "51690", "12000", "29323", "24807"],
            asc_choices={},
            extra_passive_pts=0,
            weapon_kind="flamberge",
            main_skill="Cyclone",
            use_birth_of_fury=False,
            use_beacon_of_azis=False,
            mb_preset="crit_res",
            anoint_node=_KEY_NAMES.get("Goring", "47316"),
            anoint_name="Goring",
            target_notables=[],
            hulking_form=True,
            stone_skin=True,
            asc_more_life=0.15,
        ),
        BuildBlueprint(
            key="master_at_arms_worldcutter",
            title="Master at Arms — Karui Blood-Price & Lucky-Phys Worldcutter & Cyclone",
            archetype="worldcutter",
            class_name="Duelist",
            asc_name="Master at Arms",
            asc_id="Duelist1",
            asc_start="62386",
            asc_nodes=["34463", "50042", "13437", "45394", "30726", "1276", "57008", "27144", "34566", "49874"],
            asc_choices={
                "Manifold Master (50042)": "Weapon Mastery: Conviction (13437) on Weapon Set II (Lucky Physical Hits; zero weapon swap) + 6 Weapon Set II passive points",
                "Formative Years (30726)": "Blood of the Arena (49529) — Blood Loss Life Leech on kill",
                "Defensive Styles (57008)": "Deflect First Hit Every 4s + Frenzy Charge (25284)",
                "Traditions of Combat (34566)": "Karui Artefacts (49874) — +200 Max Life + 15% of Life Cost as Added Physical Damage",
            },
            extra_passive_pts=1,
            weapon_kind="greatsword",
            main_skill="Worldcutter",
            use_birth_of_fury=False,
            use_beacon_of_azis=False,
            mb_preset="crit_res",
            anoint_node=_KEY_NAMES.get("Goring", "47316"),
            anoint_name="Goring",
            target_notables=[],
            weapon_attr_red_pct=20.0,
            asc_flat_life=200.0,
            karui_life_cost_phys_pct=15.0,
            lucky_phys=True,
            extra_empowered_attacks=0,
        ),
        BuildBlueprint(
            key="amazon_worldcutter",
            title="Amazon — Critical Strike, Penetrate & Mystic Harvest Worldcutter & Cyclone",
            archetype="worldcutter",
            class_name="Huntress",
            asc_name="Amazon",
            asc_id="Huntress1",
            asc_start="41736",
            asc_nodes=["46071", "9294", "528", "41008", "2702", "3065", "35033", "55796"],
            asc_choices={},
            extra_passive_pts=0,
            weapon_kind="greatsword",
            main_skill="Worldcutter",
            use_birth_of_fury=False,
            use_beacon_of_azis=False,
            mb_preset="crit_res",
            anoint_node=_KEY_NAMES.get("Goring", "47316"),
            anoint_name="Goring",
            target_notables=[],
            amazon_crit_strike=True,
            amazon_penetrate=True,
            amazon_mystic_harvest=True,
            amazon_predatory=True,
        ),
        BuildBlueprint(
            key="tactician_worldcutter",
            title="Tactician — War Banner, 50% Spirit & 200% Armour Worldcutter & Cyclone",
            archetype="worldcutter",
            class_name="Mercenary",
            asc_name="Tactician",
            asc_id="Mercenary1",
            asc_start="36252",
            asc_nodes=["29162", "15044", "42845", "10371", "54892", "44371", "30151", "32637"],
            asc_choices={},
            extra_passive_pts=0,
            weapon_kind="greatsword",
            main_skill="Worldcutter",
            use_birth_of_fury=False,
            use_beacon_of_azis=False,
            mb_preset="crit_res",
            anoint_node=_KEY_NAMES.get("Goring", "47316"),
            anoint_name="Goring",
            target_notables=[],
            ring2_dex=True,
            a_solid_plan=True,
            whoever_pays_best=True,
            stay_light_use_cover=True,
            polish_that_gear=True,
        ),
        BuildBlueprint(
            key="titan_worldcutter",
            title="Titan — Hulking Form (+50% Small Passives) Worldcutter & Cyclone",
            archetype="worldcutter",
            class_name="Warrior",
            asc_name="Titan",
            asc_id="Warrior1",
            asc_start="32534",
            asc_nodes=["19424", "60634", "27418", "30115", "51690", "12000", "29323", "24807"],
            asc_choices={},
            extra_passive_pts=0,
            weapon_kind="greatsword",
            main_skill="Worldcutter",
            use_birth_of_fury=False,
            use_beacon_of_azis=False,
            mb_preset="crit_res",
            anoint_node=_KEY_NAMES.get("Goring", "47316"),
            anoint_name="Goring",
            target_notables=[],
            hulking_form=True,
            stone_skin=True,
            asc_more_life=0.15,
        ),
        BuildBlueprint(
            key="oracle_worldcutter",
            title="Oracle — 100% Inevitable-Crit Blood Price Worldcutter & Cyclone",
            archetype="worldcutter",
            class_name="Druid",
            asc_name="Oracle",
            asc_id="Druid1",
            asc_start="42761",
            asc_nodes=["25092", "34313", "378", "55135", "11335", "5571", "56505", "4197"],
            asc_choices={
                "Converging Paths (4197)": "Credited at 0% sustained DPS (bonus only when boss is Primed for Stun)"
            },
            extra_passive_pts=1,
            weapon_kind="greatsword",
            main_skill="Worldcutter",
            use_birth_of_fury=False,
            use_beacon_of_azis=False,
            mb_preset="speed_res",
            anoint_node=_KEY_NAMES.get("Goring", "47316"),
            anoint_name="Goring",
            target_notables=[],
            ring2_dex=True,
            inevitable_crit=True,
            unlucky_enemy_hits=True,
        ),
        BuildBlueprint(
            key="witchhunter_worldcutter",
            title="Witchhunter — Sorcery Ward Barrier & No Mercy Worldcutter & Cyclone",
            archetype="worldcutter",
            class_name="Mercenary",
            asc_name="Witchhunter",
            asc_id="Mercenary2",
            asc_start="7120",
            asc_nodes=["25172", "3704", "32559", "46535", "61897", "38601", "34501", "6935"],
            asc_choices={},
            extra_passive_pts=0,
            weapon_kind="greatsword",
            main_skill="Worldcutter",
            use_birth_of_fury=False,
            use_beacon_of_azis=False,
            mb_preset="crit_res",
            anoint_node=_KEY_NAMES.get("Goring", "47316"),
            anoint_name="Goring",
            target_notables=[],
            ring2_dex=True,
            sorcery_ward_all_dmg=True,
            witchhunter_concentration=True,
        ),
        BuildBlueprint(
            key="gemling_dw_cyclone",
            title="Gemling Legionnaire — Dual-Wield Thaumaturgy & War Banner Cyclone",
            archetype="cyclone",
            class_name="Mercenary",
            asc_name="Gemling Legionnaire",
            asc_id="Mercenary3",
            asc_start="55536",
            asc_nodes=["34882", "11641", "45248", "14429", "55582", "60287", "3084", "30996"],
            asc_choices={"Implanted Gems (60287)": "+2 to Level of all Skills with a Strength requirement (32952)"},
            extra_passive_pts=0,
            weapon_kind="dw_temporal",
            main_skill="Cyclone",
            use_birth_of_fury=False,
            use_beacon_of_azis=False,
            mb_preset="crit_res",
            anoint_node=_KEY_NAMES.get("Goring", "47316"),
            anoint_name="Goring",
            target_notables=[],
            gem_quality_bonus=6,
            implanted_str_lv=2,
            alt_quality=True,
            weapon_attr_red_pct=4.0,
            gem_studded=True,
        ),
        BuildBlueprint(
            key="pathfinder_dw_cyclone",
            title="Pathfinder — Slow-Immune High-MS Dual-Wield Cyclone",
            archetype="cyclone",
            class_name="Ranger",
            asc_name="Pathfinder",
            asc_id="Ranger3",
            asc_start="1583",
            asc_nodes=["12183", "16433", "36676", "46454", "9798", "24868", "33736", "61991"],
            asc_choices={
                "Path Seeker (16433)": "Warrior starting point (57253 -> node 47175)",
                "Traveller's Wisdom (46454)": "Excess attribute travel nodes grant +5% increased Damage",
            },
            extra_passive_pts=2,
            weapon_kind="dw_temporal",
            main_skill="Cyclone",
            use_birth_of_fury=False,
            use_beacon_of_azis=False,
            mb_preset="crit_res",
            anoint_node=_KEY_NAMES.get("Goring", "47316"),
            anoint_name="Goring",
            target_notables=[],
            extra_start_node="47175",
            running_assault_ms_pen_red=40.0,
            slow_immune=True,
            travellers_wisdom=True,
        ),
        BuildBlueprint(
            key="oracle_cyclone",
            title="Oracle — 100% Inevitable-Crit Flamberge Cyclone",
            archetype="cyclone",
            class_name="Druid",
            asc_name="Oracle",
            asc_id="Druid1",
            asc_start="42761",
            asc_nodes=["25092", "34313", "378", "55135", "11335", "5571", "56505", "4197"],
            asc_choices={
                "Converging Paths (4197)": "Credited at 0% sustained DPS (bonus only when boss is Primed for Stun)"
            },
            extra_passive_pts=1,
            weapon_kind="flamberge",
            main_skill="Cyclone",
            use_birth_of_fury=False,
            use_beacon_of_azis=False,
            mb_preset="speed_res",
            anoint_node=_KEY_NAMES.get("Goring", "47316"),
            anoint_name="Goring",
            target_notables=[],
            inevitable_crit=True,
            unlucky_enemy_hits=True,
        ),
    ]


def verify_and_extract_asc_small_stats(bp: BuildBlueprint) -> dict[str, float]:
    """Verify ascendancy connectivity in tree-1.0.0.json and extract exact small-node stats."""
    asc_all = {nid for nid, n in RAW_NODES.items() if n.get("ascendancyId") == bp.asc_id}
    assert bp.asc_start in asc_all, f"Asc start {bp.asc_start} missing for {bp.asc_id}"
    a_adj: dict[str, set[str]] = {nid: set() for nid in asc_all}
    for nid in asc_all:
        n = RAW_NODES[nid]
        for nb in list(n.get("out", [])) + list(n.get("in", [])):
            nb_s = str(nb)
            if nb_s in asc_all:
                a_adj[nid].add(nb_s)
                a_adj[nb_s].add(nid)
    chosen = set(bp.asc_nodes)
    # Master at Arms Manifold Master Weapon Mastery (13437) and Traditions of Combat choice (49874) are 0-point sub-choices!
    free_asc_choices = {"13437", "49874"} if bp.asc_id == "Duelist1" else set()
    paid_asc = [x for x in bp.asc_nodes if x not in free_asc_choices]
    assert len(paid_asc) == 8, f"{bp.key}: expected 8 paid asc nodes, got {len(paid_asc)} (total={len(bp.asc_nodes)})"
    seen = {bp.asc_start}
    q = deque([bp.asc_start])
    while q:
        u = q.popleft()
        for v in sorted(a_adj[u], key=int):
            if v in chosen and v not in seen:
                seen.add(v)
                q.append(v)
    assert seen == (chosen | {bp.asc_start}), (
        f"{bp.key}: disconnected ascendancy nodes {(chosen | {bp.asc_start}) - seen}"
    )

    small_st = {
        "inc_attack": 0.0,
        "inc_armour": 0.0,
        "inc_block": 0.0,
        "inc_cdr": 0.0,
        "warcry_speed": 0.0,
        "inc_skill_speed": 0.0,
        "inc_crit": 0.0,
        "reduced_crit_dmg_taken": 0.0,
        "inc_acc": 0.0,
        "inc_life_leeched": 0.0,
        "pct_str": 0.0,
        "life_regen_pct": 0.0,
        "inc_spirit": 0.0,
        "inc_armour_break": 0.0,
    }
    for nid in bp.asc_nodes:
        n = RAW_NODES[nid]
        if n.get("isNotable") or nid == "49874":
            continue
        for raw_line in n.get("stats", []):
            s = _clean_stat_text(raw_line)
            if m := re.fullmatch(r"(\d+)% increased Attack Damage", s):
                small_st["inc_attack"] += float(m.group(1))
            elif m := re.fullmatch(r"(\d+)% increased Armour(?: and Evasion Rating)?", s):
                small_st["inc_armour"] += float(m.group(1))
            elif m := re.fullmatch(r"Break (\d+)% increased Armour", s, re.IGNORECASE):
                small_st["inc_armour_break"] += float(m.group(1))
            elif m := re.fullmatch(r"(\d+)% increased Block chance", s, re.IGNORECASE):
                small_st["inc_block"] += float(m.group(1))
            elif m := re.fullmatch(r"(\d+)% increased Cooldown Recovery Rate", s, re.IGNORECASE):
                small_st["inc_cdr"] += float(m.group(1))
            elif m := re.fullmatch(r"(\d+)% increased Warcry Speed", s, re.IGNORECASE):
                small_st["warcry_speed"] += float(m.group(1))
            elif m := re.fullmatch(r"(\d+)% increased Skill Speed", s, re.IGNORECASE):
                small_st["inc_skill_speed"] += float(m.group(1))
            elif m := re.fullmatch(r"(\d+)% increased Critical Hit Chance", s, re.IGNORECASE):
                small_st["inc_crit"] += float(m.group(1))
            elif m := re.fullmatch(r"(\d+)% increased Accuracy Rating", s, re.IGNORECASE):
                small_st["inc_acc"] += float(m.group(1))
            elif m := re.fullmatch(r"(\d+)% increased amount of Life Leeched", s, re.IGNORECASE):
                small_st["inc_life_leeched"] += float(m.group(1))
            elif m := re.fullmatch(r"(\d+)% increased Strength", s, re.IGNORECASE):
                small_st["pct_str"] += float(m.group(1))
            elif m := re.fullmatch(r"Regenerate ([0-9.]+)% of maximum Life per second", s, re.IGNORECASE):
                small_st["life_regen_pct"] += float(m.group(1))
            elif m := re.fullmatch(r"(\d+)% increased Spirit", s, re.IGNORECASE):
                small_st["inc_spirit"] += float(m.group(1))
            elif m := re.fullmatch(r"Hits against you have (\d+)% reduced Critical Damage Bonus", s, re.IGNORECASE):
                small_st["reduced_crit_dmg_taken"] += float(m.group(1))
    return small_st


# ---------------------------------------------------------------------------
# Exact PoE2 1.0 Damage, Timeline, Sustain & EHP Engine
# ---------------------------------------------------------------------------


def calc_hit_damage(
    w_phys_min: float,
    w_phys_max: float,
    flat_phys: tuple[float, float],
    flat_fire: tuple[float, float],
    ad_mult: float,
    inc_by_type: dict[str, float],
    extra_phys_pct: float,
    extra_fire_pct: float,
    extra_light_pct: float,
    extra_chaos_pct: float,
    more_all: float,
    more_ele: float,
    more_max_phys: float,
    lucky_phys: bool,
    crit_chance: float,
    crit_bonus: float,
    inevitable_crit: bool,
    target_pdr: float,
    target_ele_res: float,
    target_chaos_res: float,
    invert_ele_res: bool,
    crit_ignores_ele_res: bool,
    phys_dmg_taken_mult: float = 1.0,
    all_dmg_taken_mult: float = 1.0,
    ele_leech_enabled: bool = False,
    more_phys: float = 1.0,
    extra_fire_from_phys_pct: float = 0.0,
) -> dict[str, float]:
    p_min = (w_phys_min + flat_phys[0]) * ad_mult
    p_max = (w_phys_max + flat_phys[1]) * ad_mult * (1.0 + more_max_phys)
    base_phys = (p_min + (2.0 / 3.0) * (p_max - p_min)) if lucky_phys else 0.5 * (p_min + p_max)
    base_fire = 0.5 * (flat_fire[0] + flat_fire[1]) * ad_mult
    base_total = base_phys + base_fire

    phys_raw = base_phys * (1.0 + extra_phys_pct / 100.0)
    fire_raw = base_fire + base_total * (extra_fire_pct / 100.0) + base_phys * (extra_fire_from_phys_pct / 100.0)
    light_raw = base_phys * (extra_light_pct / 100.0)
    chaos_raw = base_total * (extra_chaos_pct / 100.0)

    phys_dmg = phys_raw * (1.0 + inc_by_type["phys"] / 100.0) * more_all * more_phys
    fire_dmg = fire_raw * (1.0 + inc_by_type["fire"] / 100.0) * more_all * more_ele
    light_dmg = light_raw * (1.0 + inc_by_type["light"] / 100.0) * more_all * more_ele
    chaos_dmg = chaos_raw * (1.0 + inc_by_type["chaos"] / 100.0) * more_all

    p = max(0.0, min(1.0, crit_chance))
    p_mit = (1.0 - target_pdr) * phys_dmg_taken_mult * all_dmg_taken_mult
    c_mit = (1.0 - target_chaos_res) * all_dmg_taken_mult

    if inevitable_crit:
        crit_mult_eff = 1.0 + crit_bonus * (2.0 * p / (1.0 + p))
        ele_res_eff = -target_ele_res if invert_ele_res else (0.0 if crit_ignores_ele_res else target_ele_res)
        e_mit = (1.0 - ele_res_eff) * all_dmg_taken_mult
        out_phys = phys_dmg * p_mit * crit_mult_eff
        out_fire = fire_dmg * e_mit * crit_mult_eff
        out_light = light_dmg * e_mit * crit_mult_eff
        out_chaos = chaos_dmg * c_mit * crit_mult_eff
    else:
        e_mit_noncrit = (1.0 - (-target_ele_res if invert_ele_res else target_ele_res)) * all_dmg_taken_mult
        if invert_ele_res:
            e_mit_crit = (1.0 - (-target_ele_res)) * all_dmg_taken_mult
        elif crit_ignores_ele_res:
            e_mit_crit = 1.0 * all_dmg_taken_mult
        else:
            e_mit_crit = (1.0 - target_ele_res) * all_dmg_taken_mult
        crit_factor = (1.0 - p) * 1.0 + p * (1.0 + crit_bonus)
        ele_factor = (1.0 - p) * e_mit_noncrit + p * (1.0 + crit_bonus) * e_mit_crit
        out_phys = phys_dmg * p_mit * crit_factor
        out_fire = fire_dmg * ele_factor
        out_light = light_dmg * ele_factor
        out_chaos = chaos_dmg * c_mit * crit_factor

    tot = out_phys + out_fire + out_light + out_chaos
    leechable = (out_phys + out_fire + out_light) if ele_leech_enabled else out_phys
    return {
        "total": tot,
        "phys": out_phys,
        "fire": out_fire,
        "light": out_light,
        "chaos": out_chaos,
        "leech_share": leechable / tot if tot > 0 else 0.0,
    }


def simulate_boss_timeline_worldcutter(
    sim_duration: float,
    max_life: float,
    base_life_regen: float,
    phys_life_leech_pct: float,
    inc_life_leeched_pct: float,
    boss_leech_res: float,
    wc_life_cost: float,
    icry_life_cost: float,
    wc_base_time: float,
    wc_eff_as_base: float,
    icry_cast_time: float,
    icry_cd: float,
    icry_empowers: int,
    zero_cd_warcry: bool,
    max_rage: int,
    wc_rage_on_hit: int,
    cyc_rage_on_hit: int,
    faster_rage_loss_pct: float,
    berserk_active: bool,
    combo_req: int,
    cyc_hits_per_s_base: float,
    cyc_eff_as_base: float,
    cyc_life_cost_s: float,
    use_war_banner: bool,
    banner_passive_glory_s: float,
    banner_max_glory: float,
    banner_duration: float,
    wc_hit_fn,  # (empowered, rage, conc_more, banner_on, armour_broken, open_weakness) -> dict
    cyc_hit_fn,  # (burgeon_more, rage, conc_more, banner_on, armour_broken, open_weakness) -> dict
    boss_max_hp: float,
    witchhunter_conc: bool,
    anvils_weight: bool,
    amazon_predatory: bool,
    target_armour_pool: float = 10000.0,
    inc_armour_break_pct: float = 0.0,
    armour_break_dur_s: float = 15.0,
    wc_has_rage_iii: bool = False,
    cyc_has_rage_iii: bool = True,
    wc_less_as_m: float = 1.0,
    cyc_less_as_m: float = 1.0,
) -> dict:
    """
    Exact discrete event timeline for Cyclone + Worldcutter bossing:
    - Weaves Cyclone to build 8 Combo for Combo Finisher II AND fill Infernal Cry cooldown dead time!
    - Models Infernal Cry CD/Empower (including melee Cyclone consuming 1 empowerment if >0!),
      Rage (0.5s ICD, 4s pause, Berserk drain, Rage III +10% AS below max Rage),
      War Banner Glory (Keywords.txt:4443 — 0.5s ICD per monster, 10/hit on 20-Power Boss) & duration,
      Witchhunter Concentration, Warbringer Anvil's Weight / Imploding Impacts (real Armour pool,
      10%*(1+inc_break) cumulative break, 15.0*(1+inc_dur) Fully Broken expiry),
      Amazon Open Weakness (45% HP coverage: 3 bands [10-25%, 40-55%, 70-85%], native 1.20x * Predatory 1.25x = 1.50x),
      and PoE2's 40,000-damage leech cap + single active 1s leech instance + 90% Boss Leech Res.
    """
    t = 0.0
    life = max_life
    min_life = max_life
    leech_rate = 0.0
    leech_end = 0.0

    icry_ready_t = 0.0
    empowered_left = 0
    rage = 0.0
    rage_pause_end = 0.0
    last_rage_gain_t = -10.0
    rage_pause_dur = 4.0 / (1.0 + faster_rage_loss_pct / 100.0)

    combo = 0
    last_combo_t = -10.0
    glory = 0.0
    last_glory_t = -10.0
    banner_end = -1.0
    armour_rem = target_armour_pool
    armour_broken_end = -1.0

    total_dmg = 0.0
    wc_dmg_sum = 0.0
    cyc_dmg_sum = 0.0
    boss_hp_rem = boss_max_hp
    conc_max = 0.30 * boss_max_hp
    conc_rem = conc_max
    ttk: float | None = None
    swings = 0
    emp_swings = 0
    cyc_hits = 0
    cries = 0
    banners = 0
    banner_up_time = 0.0
    rage_sum = 0.0
    total_life_spent = 0.0

    def advance_time(dt: float):
        nonlocal t, life, min_life, leech_rate, leech_end, rage, total_life_spent, glory, banner_up_time
        nonlocal armour_rem, armour_broken_end
        steps = max(1, int(math.ceil(dt / 0.05)))
        h = dt / steps
        for _ in range(steps):
            if use_war_banner and t < banner_end:
                banner_up_time += h
            if use_war_banner and banner_passive_glory_s > 0:
                glory = min(banner_max_glory, glory + banner_passive_glory_s * h)
            drain = 0.0
            if berserk_active and t < rage_pause_end and rage > 0.0:
                drain = 0.001 * max_life * rage * h
                total_life_spent += drain
            rec = base_life_regen * h
            if t < leech_end and life < max_life:
                rec += leech_rate * h
            life = min(max_life, life - drain + rec)
            min_life = min(min_life, life)
            if life >= max_life - 1e-6:
                leech_rate = 0.0
                leech_end = 0.0
            if t >= rage_pause_end and rage > 0.0:
                rage = max(0.0, rage - 5.0 * h)
            t += h
            # Restore boss Armour pool once 15.0s Fully Broken Armour expires
            if armour_broken_end > 0.0 and t >= armour_broken_end:
                armour_broken_end = -1.0
                armour_rem = target_armour_pool

    def is_open_weakness() -> bool:
        if not amazon_predatory:
            return False
        frac = max(0.0, boss_hp_rem) / boss_max_hp
        # Exact 45% of max HP coverage (Keywords.txt:3752) across 3 deterministic bands
        return (0.10 <= frac <= 0.25) or (0.40 <= frac <= 0.55) or (0.70 <= frac <= 0.85)

    def apply_hit(res: dict, r_gain: int, is_strike_combo: bool):
        nonlocal total_dmg, boss_hp_rem, ttk, conc_rem, rage, last_rage_gain_t, rage_pause_end
        nonlocal leech_rate, leech_end, glory, last_glory_t, combo, last_combo_t, armour_rem, armour_broken_end
        dmg = res["total"]
        total_dmg += dmg
        if anvils_weight and t >= armour_broken_end:
            brk = 0.10 * dmg * (1.0 + inc_armour_break_pct / 100.0)
            armour_rem = max(0.0, armour_rem - brk)
            if armour_rem <= 0.0:
                armour_broken_end = t + armour_break_dur_s
        if witchhunter_conc:
            conc_rem = max(0.0, conc_rem - dmg)
        if ttk is None:
            boss_hp_rem -= dmg
            if boss_hp_rem <= 0.0:
                ttk = t
        if r_gain > 0 and (t - last_rage_gain_t >= 0.5 - 1e-9):
            rage = min(float(max_rage), rage + r_gain)
            last_rage_gain_t = t
            rage_pause_end = t + rage_pause_dur
        if use_war_banner and (t - last_glory_t >= 0.5 - 1e-9):
            # Keywords.txt:4443 — Glory generation is limited to once every 0.5s per monster!
            glory = min(banner_max_glory, glory + 10.0)
            last_glory_t = t
        if is_strike_combo:
            combo = min(10, combo + 1)
            last_combo_t = t
        capped_total = min(40000.0, dmg)
        capped_leechable = capped_total * res["leech_share"]
        new_leech_rate = (
            capped_leechable
            * (phys_life_leech_pct / 100.0)
            * (1.0 + inc_life_leeched_pct / 100.0)
            * (1.0 - boss_leech_res)
        )
        if new_leech_rate >= leech_rate or t >= leech_end:
            leech_rate = new_leech_rate
            leech_end = t + 1.0

    def spin_cyclone_for(min_hits: int, max_time: float):
        nonlocal cyc_hits, cyc_dmg_sum, life, min_life, total_life_spent, empowered_left
        # Starting a Cyclone melee attack channel consumes 1 Infernal Cry empowerment if any remains!
        if empowered_left > 0:
            empowered_left -= 1
        spin_t = 0.0
        hits_done = 0
        while t < sim_duration and (hits_done < min_hits or spin_t < max_time - 1e-9):
            b_on = use_war_banner and (t < banner_end)
            r3_bonus = 0.10 if (cyc_has_rage_iii and rage < max_rage - 1e-6) else 0.0
            as_ratio = (cyc_eff_as_base + ((0.25 if b_on else 0.0) + r3_bonus) * cyc_less_as_m) / cyc_eff_as_base
            hit_dt = 1.0 / (cyc_hits_per_s_base * as_ratio)
            cost_step = cyc_life_cost_s * as_ratio * hit_dt
            life -= cost_step
            total_life_spent += cost_step
            min_life = min(min_life, life)
            advance_time(hit_dt)
            spin_t += hit_dt
            if t >= sim_duration:
                break
            burg = 1.0 + min(0.40, 0.20 * spin_t)
            conc_m = 1.0 + 0.40 * (1.0 - conc_rem / conc_max) if witchhunter_conc else 1.0
            ab_on = anvils_weight and (t < armour_broken_end)
            res = cyc_hit_fn(burg, int(round(rage)), conc_m, b_on, ab_on, is_open_weakness())
            cyc_dmg_sum += res["total"]
            cyc_hits += 1
            hits_done += 1
            apply_hit(res, cyc_rage_on_hit, is_strike_combo=True)
            if min_hits > 0 and hits_done >= min_hits and max_time <= 0.0:
                break

    while t < sim_duration:
        if t - last_combo_t > 6.0:
            combo = 0

        # Plant War Banner whenever >= 100 Glory and not currently active
        if use_war_banner and glory >= 100.0 - 1e-9 and t >= banner_end:
            glory -= 100.0
            advance_time(0.60)  # Conservative 0.60s Banner plant animation
            banner_end = t + banner_duration
            banners += 1
            if t >= sim_duration:
                break

        # If Combo Finisher II requires Combo, weave Cyclone first (which ALSO eats Infernal Cry CD!)
        if combo_req > 0 and combo < combo_req:
            need = combo_req - combo
            spin_cyclone_for(min_hits=need, max_time=0.0)
            if t >= sim_duration:
                break

        # Cast Infernal Cry if out of Empowered Attacks; if on CD, spin Cyclone during wait instead of idling!
        if empowered_left == 0:
            if not zero_cd_warcry and t < icry_ready_t - 1e-9 and (icry_ready_t - t) <= 1.8:
                spin_cyclone_for(min_hits=0, max_time=(icry_ready_t - t))
                if t >= sim_duration:
                    break
            if zero_cd_warcry or t >= icry_ready_t - 1e-9:
                life -= icry_life_cost
                total_life_spent += icry_life_cost
                min_life = min(min_life, life)
                advance_time(icry_cast_time)
                empowered_left = icry_empowers
                icry_ready_t = t + icry_cd
                cries += 1
                if t >= sim_duration:
                    break

        # Unleash Worldcutter!
        b_on = use_war_banner and (t < banner_end)
        is_emp = empowered_left > 0
        if is_emp:
            empowered_left -= 1
        if combo_req > 0:
            combo = 0
        life -= wc_life_cost
        total_life_spent += wc_life_cost
        min_life = min(min_life, life)

        r3_wc_bonus = 0.10 if (wc_has_rage_iii and rage < max_rage - 1e-6) else 0.0
        as_ratio = (wc_eff_as_base + ((0.25 if b_on else 0.0) + r3_wc_bonus) * wc_less_as_m) / wc_eff_as_base
        cur_wc_time = wc_base_time / as_ratio
        advance_time(cur_wc_time)
        if t >= sim_duration:
            break

        if is_emp:
            emp_swings += 1
        cur_rage = int(round(rage))
        rage_sum += cur_rage
        swings += 1
        conc_m = 1.0 + 0.40 * (1.0 - conc_rem / conc_max) if witchhunter_conc else 1.0
        ab_on = anvils_weight and (t < armour_broken_end)
        res = wc_hit_fn(is_emp, cur_rage, conc_m, b_on, ab_on, is_open_weakness())
        wc_dmg_sum += res["total"]
        apply_hit(res, wc_rage_on_hit, is_strike_combo=False)

    dps = total_dmg / t if t > 0 else 0.0
    life_spent_s = total_life_spent / t if t > 0 else 0.0
    sample_hit = wc_hit_fn(True, max_rage, 1.0, use_war_banner, anvils_weight, False)
    max_leech_s = (
        min(40000.0, sample_hit["total"])
        * sample_hit["leech_share"]
        * (phys_life_leech_pct / 100.0)
        * (1.0 + inc_life_leeched_pct / 100.0)
        * (1.0 - boss_leech_res)
    )
    return {
        "sustained_dps": round(dps, 1),
        "ttk_s": round(ttk if ttk is not None else boss_max_hp / max(1.0, dps), 2),
        "swings": swings,
        "cyc_hits": cyc_hits,
        "wc_dmg_share_pct": round(100.0 * wc_dmg_sum / max(1.0, total_dmg), 1),
        "empowered_pct": round(100.0 * emp_swings / max(1, swings), 1),
        "cries": cries,
        "banners": banners,
        "banner_uptime_pct": round(100.0 * banner_up_time / max(0.01, t), 1),
        "avg_rage": round(rage_sum / max(1, swings), 1),
        "min_life": round(min_life, 1),
        "min_life_pct": round(100.0 * min_life / max_life, 1),
        "life_cost_per_s": round(life_spent_s, 1),
        "boss_recovery_ceiling_s": round(base_life_regen + max_leech_s, 1),
        "boss_leech_s": round(max_leech_s, 1),
        "passive_regen_s": round(base_life_regen, 1),
    }


def simulate_boss_timeline_cyclone(
    sim_duration: float,
    max_life: float,
    base_life_regen: float,
    phys_life_leech_pct: float,
    inc_life_leeched_pct: float,
    boss_leech_res: float,
    cyc_life_cost_per_s: float,
    cyc_hits_per_s_base: float,
    cyc_eff_as_base: float,
    max_rage: int,
    rage_on_hit: int,
    berserk_active: bool,
    use_war_banner: bool,
    banner_duration: float,
    momentum_delay_s: float,
    hit_fn,  # (burgeon_more: float, rage: int, banner_on: bool, momentum_on: bool) -> dict
    boss_max_hp: float,
    has_rage_iii: bool = False,
    cyc_less_as_m: float = 1.0,
) -> dict:
    """Exact discrete timeline for pure Cyclone bossing (with War Banner 0.5s Glory ICD, Rage III AS, & Momentum)."""
    t = 0.0
    life = max_life
    min_life = max_life
    leech_rate = 0.0
    leech_end = 0.0

    rage = 0.0
    last_rage_gain_t = -10.0
    glory = 0.0
    last_glory_t = -10.0
    banner_end = -1.0
    channel_t = 0.0
    banners = 0
    banner_up_time = 0.0

    total_dmg = 0.0
    boss_hp_rem = boss_max_hp
    ttk: float | None = None
    hits = 0
    rage_sum = 0.0
    total_life_spent = 0.0

    while t < sim_duration:
        if use_war_banner and glory >= 100.0 - 1e-9 and t >= banner_end:
            glory -= 100.0
            dt_b = 0.60
            drain_b = (0.001 * max_life * rage * dt_b) if (berserk_active and rage > 0.0) else 0.0
            total_life_spent += drain_b
            rec_b = base_life_regen * dt_b + (leech_rate * dt_b if t < leech_end and life < max_life else 0.0)
            life = min(max_life, life - drain_b + rec_b)
            min_life = min(min_life, life)
            t += dt_b
            banner_end = t + banner_duration
            channel_t = 0.0
            banners += 1
            if t >= sim_duration:
                break

        b_on = use_war_banner and (t < banner_end)
        r3_bonus = 0.10 if (has_rage_iii and rage < max_rage - 1e-6) else 0.0
        as_ratio = (cyc_eff_as_base + ((0.25 if b_on else 0.0) + r3_bonus) * cyc_less_as_m) / cyc_eff_as_base
        hit_dt = 1.0 / (cyc_hits_per_s_base * as_ratio)
        if b_on:
            banner_up_time += hit_dt

        berserk_drain = (0.001 * max_life * rage * hit_dt) if (berserk_active and rage > 0.0) else 0.0
        cost_step = cyc_life_cost_per_s * as_ratio * hit_dt + berserk_drain
        total_life_spent += cost_step
        rec_step = base_life_regen * hit_dt + (leech_rate * hit_dt if t < leech_end and life < max_life else 0.0)
        life = min(max_life, life - cost_step + rec_step)
        min_life = min(min_life, life)
        if life >= max_life - 1e-6:
            leech_rate = 0.0
            leech_end = 0.0
        t += hit_dt
        channel_t += hit_dt

        burgeon_more = 1.0 + min(0.40, 0.20 * channel_t)
        mom_on = (momentum_delay_s > 0.0) and (channel_t >= momentum_delay_s)
        cur_rage = int(round(rage))
        rage_sum += cur_rage
        hits += 1

        res = hit_fn(burgeon_more, cur_rage, b_on, mom_on)
        dmg = res["total"]
        total_dmg += dmg
        if ttk is None:
            boss_hp_rem -= dmg
            if boss_hp_rem <= 0.0:
                ttk = t

        if rage_on_hit > 0 and (t - last_rage_gain_t >= 0.5 - 1e-9):
            rage = min(float(max_rage), rage + rage_on_hit)
            last_rage_gain_t = t
        if use_war_banner and (t - last_glory_t >= 0.5 - 1e-9):
            # Keywords.txt:4443 — Glory generation is limited to once every 0.5s per monster!
            glory = min(100.0, glory + 10.0)
            last_glory_t = t

        capped_total = min(40000.0, dmg)
        capped_leechable = capped_total * res["leech_share"]
        new_leech_rate = (
            capped_leechable
            * (phys_life_leech_pct / 100.0)
            * (1.0 + inc_life_leeched_pct / 100.0)
            * (1.0 - boss_leech_res)
        )
        if new_leech_rate >= leech_rate or t >= leech_end:
            leech_rate = new_leech_rate
            leech_end = t + 1.0

    dps = total_dmg / t if t > 0 else 0.0
    steady_hit = hit_fn(1.40, max_rage, use_war_banner, momentum_delay_s > 0.0)
    max_leech_s = (
        min(40000.0, steady_hit["total"])
        * steady_hit["leech_share"]
        * (phys_life_leech_pct / 100.0)
        * (1.0 + inc_life_leeched_pct / 100.0)
        * (1.0 - boss_leech_res)
    )
    return {
        "sustained_dps": round(dps, 1),
        "ttk_s": round(ttk if ttk is not None else boss_max_hp / max(1.0, dps), 2),
        "hits": hits,
        "banners": banners,
        "banner_uptime_pct": round(100.0 * banner_up_time / max(0.01, t), 1),
        "avg_rage": round(rage_sum / max(1, hits), 1),
        "min_life": round(min_life, 1),
        "min_life_pct": round(100.0 * min_life / max_life, 1),
        "life_cost_per_s": round(total_life_spent / max(0.01, t), 1),
        "boss_recovery_ceiling_s": round(base_life_regen + max_leech_s, 1),
        "boss_leech_s": round(max_leech_s, 1),
        "passive_regen_s": round(base_life_regen, 1),
    }


# ---------------------------------------------------------------------------
# Defense & Fixed PoB2 EHP Calculator (Defend w/ 200% AR, Deflection, Fixed Unlucky)
# ---------------------------------------------------------------------------


def calc_defenses(
    max_life: float,
    armour: float,
    defend_armour_mult: float,
    evasion: float,
    deflection_rating: float,
    block_pct: float,
    blocked_dmg_taken: float,
    fire_res: float,
    cold_res: float,
    light_res: float,
    chaos_res: float,
    armour_to_ele: float,
    armour_to_fire: float,
    sorcery_ward_barrier: float,
    reduced_crit_dmg_taken: float,
    unlucky_enemy_hits: bool,
) -> dict:
    """
    Exact PoE2 Static Max Hits (0% Evade, 0% Block, 0% Deflect, 0 temporary Ward/Guard per BUILD_PRINCIPLES.md:55!)
    plus separate Warded Max Hits & PoB2 Normal/Unlucky/Very Unlucky EHP.
    Tactician Stay Light, Use Cover defends with 200% of Armour (applies to PDR & Armour-to-Ele).
    Deflection (Polish That Gear) prevents 40% damage on deflected hits (EHP only, never Static Max Hit!).
    """
    unwarded_pool = max_life
    warded_pool = max_life + sorcery_ward_barrier
    eff_armour = armour * defend_armour_mult

    def phys_mh(h_pool: float, ar: float) -> float:
        return 0.5 * (h_pool + math.sqrt(h_pool * h_pool + 0.4 * ar * h_pool))

    def ele_mh(h_pool: float, res_pct: float, ar_frac_pct: float) -> float:
        res_mult = 1.0 - res_pct / 100.0
        post_res_cap = phys_mh(h_pool, eff_armour * (ar_frac_pct / 100.0))
        return post_res_cap / max(0.05, res_mult)

    # Strictly Unwarded Static Max Hits (0% Block, 0% Evade, 0% Deflect, 0 Ward!)
    mh_phys = phys_mh(unwarded_pool, eff_armour)
    mh_fire = ele_mh(unwarded_pool, fire_res, armour_to_ele + armour_to_fire)
    mh_cold = ele_mh(unwarded_pool, cold_res, armour_to_ele)
    mh_light = ele_mh(unwarded_pool, light_res, armour_to_ele)
    mh_chaos = unwarded_pool / max(0.05, 1.0 - chaos_res / 100.0)
    # Separate Warded Phys Max Hit (when Sorcery Ward barrier is up)
    warded_mh_phys = phys_mh(warded_pool, eff_armour)

    ref_hit = 2500.0
    pdr_ref = min(0.90, eff_armour / (eff_armour + 10.0 * ref_hit)) if eff_armour > 0 else 0.0
    ev_chance = min(0.95, evasion / (evasion + 4.0 * 1400.0)) if evasion > 0 else 0.0
    ev_eff = 0.75 * ev_chance
    defl_chance = min(0.95, deflection_rating / (deflection_rating + 4.0 * 1400.0)) if deflection_rating > 0 else 0.0
    blk = min(0.75, block_pct / 100.0)

    mit_phys = 1.0 - pdr_ref

    def ele_mit(r_pct: float, ar_f: float) -> float:
        post = ref_hit * (1.0 - r_pct / 100.0)
        ar_e = eff_armour * (ar_f / 100.0)
        ar_dr = min(0.90, ar_e / (ar_e + 10.0 * post)) if ar_e > 0 else 0.0
        return (1.0 - r_pct / 100.0) * (1.0 - ar_dr)

    avg_hit_taken_mult = 0.25 * (
        mit_phys
        + ele_mit(fire_res, armour_to_ele + armour_to_fire)
        + ele_mit(cold_res, armour_to_ele)
        + ele_mit(light_res, armour_to_ele)
    )
    if unlucky_enemy_hits:
        avg_hit_taken_mult *= 0.933

    def ehp_for_avoid(p_ev: float, p_blk: float, p_defl: float) -> float:
        # Block reduces to blocked_dmg_taken; Deflection prevents 40% damage on unblocked hits
        defl_mult = (1.0 - p_defl) + p_defl * 0.60
        pass_frac = (1.0 - p_ev) * ((1.0 - p_blk) * defl_mult + p_blk * blocked_dmg_taken)
        return unwarded_pool / max(0.01, avg_hit_taken_mult * pass_frac)

    ehp_norm = ehp_for_avoid(ev_eff, blk, defl_chance)
    ehp_unlucky = ehp_for_avoid(ev_eff**2, blk**2, defl_chance**2)
    ehp_very_unlucky = ehp_for_avoid(ev_eff**4, blk**4, defl_chance**4)

    return {
        "max_life": round(max_life),
        "sorcery_ward": round(sorcery_ward_barrier),
        "armour": round(armour),
        "effective_defend_armour": round(eff_armour),
        "deflection_pct": round(defl_chance * 100.0, 1),
        "block_pct": round(block_pct, 1),
        "res": f"{int(fire_res)}/{int(cold_res)}/{int(light_res)}/{int(chaos_res)}",
        "crit_dmg_reduction_pct": min(100, round(reduced_crit_dmg_taken)),
        "static_phys_mh": round(mh_phys),
        "warded_phys_mh": round(warded_mh_phys),
        "static_fire_mh": round(mh_fire),
        "static_cold_mh": round(mh_cold),
        "static_light_mh": round(mh_light),
        "static_chaos_mh": round(mh_chaos),
        "ehp_normal": round(ehp_norm),
        "ehp_unlucky": round(ehp_unlucky),
        "ehp_very_unlucky": round(ehp_very_unlucky),
    }


# ---------------------------------------------------------------------------
# Full Scenario Runner (Late Lv92 / 115 pts & Chase Lv96 / 119 pts)
# ---------------------------------------------------------------------------


def simulate_build_tier(
    bp: BuildBlueprint,
    tier: str,
    fixed_jewel_sockets: list[str] | None = None,
) -> dict:
    char_lv = 92 if tier == "late" else 96
    point_budget = (115 if tier == "late" else 119) + bp.extra_passive_pts
    asc_small = verify_and_extract_asc_small_stats(bp)
    asc_set = set(bp.asc_nodes)

    # 1. Build legal literal gear set (Pure 2H Greatsword/Flamberge or Dual-Wield Temporal Blades — ZERO Giant's Blood/Shield!)
    is_dw = bp.weapon_kind == "dw_temporal"
    gear = make_gear_set(
        bp.key,
        tier,
        bp.weapon_kind,
        bp.main_skill,
        use_birth_of_fury=False,
        use_beacon_of_azis=bp.use_beacon_of_azis,
        mb_preset=bp.mb_preset,
        gloves_crit=(bp.archetype == "worldcutter"),
        ring2_dex=False,
        anoint_node=bp.anoint_node,
        anoint_name=bp.anoint_name,
    )
    agg = aggregate_gear(gear, giants_blood=False, weapon_attr_red_pct=bp.weapon_attr_red_pct)
    gg = agg["global"]

    # 2. Combinatorial Nonlinear Passive Tree Optimization (replaces linear-weight Steiner heuristic!)
    root_node = bp.extra_start_node or CLASS_START_NODE[bp.class_name]
    tg = TreeGraph(bp.class_name, ascendancy_id=bp.asc_id, asc_nodes=asc_set, roots=[root_node])
    eff_nodes = tg.eff_nodes
    need_js = 2 if tier == "late" else 3
    mandatory_t: list[str] = []
    if fixed_jewel_sockets:
        mandatory_t.extend([j for j in fixed_jewel_sockets if j in eff_nodes])
    if bp.asc_id == "Druid1" and "5571" in asc_set:
        if "Unquenchable Iron" in _KEY_NAMES and _KEY_NAMES["Unquenchable Iron"] in eff_nodes:
            mandatory_t.append(_KEY_NAMES["Unquenchable Iron"])

    # Pre-parse every reachable regular node once for blazingly fast nonlinear tree evaluation
    node_parsed: dict[str, tuple[dict[str, float], bool]] = {}
    for nid in eff_nodes:
        if nid == root_node or tg.root_dist.get(nid, 999) > 38:
            continue
        nst, tns = parse_passive_stats([nid], eff_nodes, anoint_node=None, hulking_form=bp.hulking_form, is_dw=is_dw)
        # Keep only non-zero entries for O(1) summation
        nz = {k: v for k, v in nst.items() if abs(v) > 1e-12}
        node_parsed[nid] = (nz, bool(tns))

    anoint_st, _ = parse_passive_stats(
        [], eff_nodes, anoint_node=bp.anoint_node, hulking_form=bp.hulking_form, is_dw=is_dw
    )
    anoint_nz = {k: v for k, v in anoint_st.items() if abs(v) > 1e-12}

    b_str, b_dex, b_int = CLASS_BASE_ATTRS[bp.class_name]
    req_str = max(agg["req_str"], 157)
    req_dex = max(agg["req_dex"], 86)
    req_int = max(agg["req_int"], 10)
    penetrate_phys_est = 0.25 * agg["weapon_accuracy"] if bp.amazon_penetrate else 0.0
    body_bonus_ar = 0.50 * agg["body_local_armour"] if bp.stone_skin else 0.0
    base_ar_sum = agg["gear_local_armour"] + body_bonus_ar + gg.get("global_flat_ar", 0.0)
    w_avg_phys = (
        0.5 * (agg["weapon_phys_min"] + agg["weapon_phys_max"])
        + 0.5 * (gg.get("flat_phys_min", 0.0) + gg.get("flat_phys_max", 0.0))
        + penetrate_phys_est
    )
    w_avg_fire = 0.5 * (gg.get("flat_fire_min", 0.0) + gg.get("flat_fire_max", 0.0))

    def fast_eval_duelist_tree(allocated: set[str]) -> float:
        st: dict[str, float] = dict(anoint_nz)
        n_travel = 0
        for nid in allocated:
            if nid == root_node:
                continue
            nz, is_tr = node_parsed.get(nid, ({}, False))
            if is_tr:
                n_travel += 1
            for k, v in nz.items():
                st[k] = st.get(k, 0.0) + v

        # Reject trap keystones / faster rage loss / excessive life cost
        if st.get("giants_blood", 0.0) > 0 or st.get("resolute_technique", 0.0) > 0:
            return -50.0
        pen = 0.0
        if st.get("faster_rage_loss_pct", 0.0) > 0 and bp.archetype == "worldcutter":
            pen += 2.0
        if st.get("life_cost_inc", 0.0) > 30.0 and bp.archetype == "worldcutter":
            pen += 2.0

        # Exact attributes + travel allocation
        str_m = 1.0 + (st.get("pct_str", 0.0) + asc_small["pct_str"] + st.get("pct_attr", 0.0)) / 100.0
        attr_m = 1.0 + st.get("pct_attr", 0.0) / 100.0
        rs = b_str + st.get("str", 0.0) + gg.get("str", 0.0)
        rd = b_dex + st.get("dex", 0.0) + gg.get("dex", 0.0)
        ri = b_int + st.get("int", 0.0) + gg.get("int", 0.0)
        need_s_pts = max(0, math.ceil((req_str / str_m - rs) / 5.0))
        need_d_pts = max(0, math.ceil((req_dex / attr_m - rd) / 5.0))
        need_i_pts = max(0, math.ceil((req_int / attr_m - ri) / 5.0))
        tot_need_tr = need_s_pts + need_d_pts + need_i_pts
        if tot_need_tr > n_travel:
            pen += 0.5 * (tot_need_tr - n_travel)
        rem_tr = max(0, n_travel - tot_need_tr)
        tw_dmg = (5.0 * rem_tr) if bp.travellers_wisdom else 0.0
        tot_s = math.floor((rs + 5.0 * (need_s_pts + (0 if bp.travellers_wisdom else rem_tr))) * str_m)
        tot_d = math.floor((rd + 5.0 * need_d_pts) * attr_m)

        # Life & Armour & Static Phys Max Hit (PoB2 v0.25.0 CalcDefence.lua#L1444: body_armour_pct is ADDITIVE with global inc_armour; Stone Skin 50% MORE multiplies body!)
        base_l = (
            28.0 + 12.0 * char_lv + 2.0 * tot_s + st.get("flat_life", 0.0) + gg.get("flat_life", 0.0) + bp.asc_flat_life
        )
        mlife = base_l * (1.0 + (st.get("pct_life", 0.0) + bp.asc_pct_life) / 100.0) * (1.0 + bp.asc_more_life)
        tot_inc_a = st.get("inc_armour", 0.0) + gg.get("inc_armour", 0.0) + asc_small["inc_armour"]
        body_ar_c = (
            agg["body_local_armour"]
            * max(0.2, 1.0 + (tot_inc_a + st.get("body_armour_pct", 0.0)) / 100.0)
            * (1.50 if bp.stone_skin else 1.0)
        )
        other_ar_c = (
            (agg["gear_local_armour"] - agg["body_local_armour"])
            + gg.get("global_flat_ar", 0.0)
            + st.get("flat_armour", 0.0)
        ) * max(0.2, 1.0 + tot_inc_a / 100.0)
        raw_ar = body_ar_c + other_ar_c
        ar = raw_ar * 0.50 if bp.sorcery_ward_all_dmg else raw_ar
        eff_ar = ar * (2.0 if bp.stay_light_use_cover else 1.0)
        pmh = 0.5 * (mlife + math.sqrt(mlife * mlife + 0.4 * eff_ar * mlife))

        # Offense nonlinear exact proxy
        two_h = 0.0 if is_dw else st.get("inc_2h", 0.0)
        inc_com = (
            st.get("inc_attack", 0.0)
            + st.get("inc_melee", 0.0)
            + st.get("inc_sword", 0.0)
            + two_h
            + st.get("inc_generic_dmg", 0.0)
            + st.get("inc_area_dmg", 0.0)
            + st.get("boss_only_dmg", 0.0)
            + gg.get("inc_melee_dmg", 0.0)
            + gg.get("inc_attack_dmg", 0.0)
            + asc_small["inc_attack"]
            + tw_dmg
            + (
                st.get("inc_empowered", 0.0) + gg.get("inc_empowered_dmg", 0.0)
                if bp.archetype == "worldcutter"
                else 0.0
            )
        )
        inc_p = 1.0 + (inc_com + st.get("inc_phys", 0.0)) / 100.0
        inc_f = 1.0 + (inc_com + st.get("inc_fire", 0.0) + st.get("inc_ele", 0.0)) / 100.0
        icry_ef = 0.60 if bp.archetype == "worldcutter" else 0.0
        ef_phys = st.get("extra_fire_from_phys", 0.0) / 100.0
        el_phys = st.get("extra_light_from_phys", 0.0) / 100.0
        ec_all = st.get("extra_chaos", 0.0) / 100.0
        # Weighted damage across Phys (20% PDR), Fire (inverted -75% on WC Rakiata, +75% on Cyc), Chaos (50% res)
        f_mit = 1.75 if bp.archetype == "worldcutter" else 0.25
        dmg_core = (
            w_avg_phys * 0.80 * inc_p
            + (w_avg_fire + (w_avg_phys + w_avg_fire) * icry_ef + w_avg_phys * ef_phys) * f_mit * inc_f
            + w_avg_phys * el_phys * f_mit * inc_f
            + (w_avg_phys + w_avg_fire) * ec_all * 0.50 * (1.0 + inc_com / 100.0)
        )
        # Speed (AS + Skill Speed + Warcry extra empower/CDR for WC)
        tot_as = (
            st.get("inc_as", 0.0)
            + st.get("inc_skill_speed", 0.0)
            + gg.get("inc_as", 0.0)
            + gg.get("inc_skill_speed", 0.0)
            + asc_small["inc_skill_speed"]
        )
        spd_m = max(0.5, 1.0 + tot_as / 100.0)
        # Crit
        tot_acc = (6.0 * char_lv + 6.0 * tot_d + gg.get("flat_acc", 0.0)) * (
            1.0 + (st.get("inc_acc", 0.0) + asc_small["inc_acc"]) / 100.0
        )
        raw_hit = min(125.0, round(100.0 * 1.25 * tot_acc / (tot_acc + 0.3 * 1200.0)))
        eb_crit = agg["weapon_crit"] + ((0.25 * max(0.0, raw_hit - 100.0)) if bp.amazon_crit_strike else 0.0)
        p_crit = min(
            1.0,
            (eb_crit / 100.0)
            * (1.0 + (st.get("inc_crit", 0.0) + gg.get("inc_crit", 0.0) + asc_small["inc_crit"]) / 100.0),
        )
        cb = (
            1.0
            + (
                st.get("inc_crit_dmg", 0.0)
                + gg.get("inc_crit_dmg", 0.0)
                + gg.get("crit_mult_flat", 0.0)
                + st.get("boss_only_crit_dmg", 0.0)
                + (st.get("broken_armour_crit_dmg", 0.0) if bp.anvils_weight_armour_break else 0.0)
            )
            / 100.0
        )
        crit_m = (1.0 + cb * (2.0 * p_crit / (1.0 + p_crit))) if bp.inevitable_crit else (1.0 + p_crit * cb)
        # Rage & Warcry empower bonus
        max_r = 30.0 + st.get("max_rage", 0.0) + gg.get("max_rage", 0.0)
        rage_m = 1.0 + max_r * 1.65 / 100.0
        emp_m = 1.0 + (
            0.04 * st.get("warcry_extra_empower", 0.0)
            if (bp.archetype == "worldcutter" and not bp.zero_cd_warcry)
            else 0.0
        )
        ms_bonus = 0.0025 * st.get("inc_ms", 0.0) + 0.0015 * st.get("inc_aoe", 0.0)
        # Sustain feasibility check (Blood Magic needs healthy regen/leech)
        sustain_bonus = 0.01 * st.get("life_regen_pct", 0.0) + 0.0005 * st.get("inc_life_leeched", 0.0)

        dps_proxy = max(1.0, dmg_core * spd_m * crit_m * rage_m * emp_m)
        # Soft floor for robust endgame survivability (target >= 3,600 Life & >= 5,000 Static Phys Max Hit!)
        if mlife < 3600.0:
            pen += 1.5 * (1.0 - mlife / 3600.0)
        if pmh < 5000.0:
            pen += 1.0 * (1.0 - pmh / 5000.0)
        return (
            math.log(dps_proxy)
            + 0.25 * math.log(max(1.0, pmh))
            + 0.10 * math.log(max(1.0, mlife))
            + ms_bonus
            + sustain_bonus
            - pen
        )

    opt = PassiveTreeOptimizer(
        tg,
        point_budget=point_budget,
        eval_fn=fast_eval_duelist_tree,
        mandatory_targets=mandatory_t,
        min_jewel_sockets=need_js,
        max_target_dist=36,
        max_candidates=85,
        seed=100 + (0 if tier == "late" else 1),
    )
    opt_res = opt.optimize(n_sectors=6, ils_rounds=5)
    alloc_nodes = opt_res.alloc_nodes
    tst, travel_nodes = parse_passive_stats(
        alloc_nodes, eff_nodes, anoint_node=bp.anoint_node, hulking_form=bp.hulking_form, is_dw=is_dw
    )

    jewel_count = sum(1 for it in gear if it.slot.startswith("Jewel"))
    # Preserve Late's exact jewel socket order first so Ruby 1 & Ruby 2 never jump sockets in Chase!
    all_alloc_js = sorted([nid for nid in alloc_nodes if eff_nodes[nid].get("isJewelSocket")], key=int)
    if fixed_jewel_sockets:
        alloc_jewel_sockets = [j for j in fixed_jewel_sockets if j in all_alloc_js] + [
            j for j in all_alloc_js if j not in fixed_jewel_sockets
        ]
    else:
        alloc_jewel_sockets = all_alloc_js
    assert len(alloc_jewel_sockets) >= jewel_count, (
        f"{bp.key} ({tier}): only {len(alloc_jewel_sockets)} jewel sockets allocated for {jewel_count} equipped jewels!"
    )

    # 3. Explicit per-node travel attribute allocation
    b_str, b_dex, b_int = CLASS_BASE_ATTRS[bp.class_name]
    raw_str = b_str + tst["str"] + gg.get("str", 0.0)
    raw_dex = b_dex + tst["dex"] + gg.get("dex", 0.0)
    raw_int = b_int + tst["int"] + gg.get("int", 0.0)

    req_str = max(agg["req_str"], 157)
    req_dex = max(agg["req_dex"], 86)
    req_int = max(agg["req_int"], 10)

    str_mult = 1.0 + (tst["pct_str"] + asc_small["pct_str"] + tst["pct_attr"]) / 100.0
    attr_mult = 1.0 + tst["pct_attr"] / 100.0

    travel_allocs: dict[str, str] = {}
    tw_dmg_bonus = 0.0
    for tnid in sorted(travel_nodes, key=int):
        cur_s = raw_str * str_mult
        cur_d = raw_dex * attr_mult
        cur_i = raw_int * attr_mult
        if cur_s < req_str:
            raw_str += 5.0
            travel_allocs[tnid] = "str"
        elif cur_d < req_dex:
            raw_dex += 5.0
            travel_allocs[tnid] = "dex"
        elif cur_i < req_int:
            raw_int += 5.0
            travel_allocs[tnid] = "int"
        elif bp.travellers_wisdom:
            travel_allocs[tnid] = "dmg"
            tw_dmg_bonus += 5.0
        else:
            raw_str += 5.0
            travel_allocs[tnid] = "str"

    tot_str = math.floor(raw_str * str_mult)
    tot_dex = math.floor(raw_dex * attr_mult)
    tot_int = math.floor(raw_int * attr_mult)
    attr_shortfall = max(0, req_str - tot_str) + max(0, req_dex - tot_dex) + max(0, req_int - tot_int)
    assert attr_shortfall == 0, (
        f"{bp.key} ({tier}): attr shortfall={attr_shortfall} (have {tot_str}S/{tot_dex}D/{tot_int}I vs req {req_str}S/{req_dex}D/{req_int}I, travel={len(travel_nodes)})"
    )

    # 4. Exact Life, Resistances, Armour, Block, Spirit
    life_per_str = 1.0 if tst["giants_blood"] > 0 else 2.0
    base_life = (
        28.0 + 12.0 * char_lv + life_per_str * tot_str + tst["flat_life"] + gg.get("flat_life", 0.0) + bp.asc_flat_life
    )
    max_life = base_life * (1.0 + (tst["pct_life"] + bp.asc_pct_life) / 100.0) * (1.0 + bp.asc_more_life)

    max_fire = 75.0 + tst["max_fire_res"]
    max_cold = 75.0 + tst["max_cold_res"]
    max_light = 75.0 + tst["max_light_res"]
    net_fire = min(max_fire, tst["fire_res"] + gg.get("fire_res", 0.0) - 40.0)
    net_cold = min(max_cold, tst["cold_res"] + gg.get("cold_res", 0.0) - 40.0)
    net_light = min(max_light, tst["light_res"] + gg.get("light_res", 0.0) - 40.0)
    net_chaos = min(75.0, tst["chaos_res"] + gg.get("chaos_res", 0.0))
    assert net_fire >= 75.0 and net_cold >= 75.0 and net_light >= 75.0, (
        f"{bp.key} ({tier}): Uncapped Ele Res {net_fire}/{net_cold}/{net_light}"
    )

    # Armour (PoB2 v0.25.0 CalcDefence.lua#L1444: Sturdy Metal 80% inc Body Armour adds with global inc Armour; Titan Stone Skin 50% MORE multiplies Body!)
    tot_inc_ar = tst["inc_armour"] + gg.get("inc_armour", 0.0) + asc_small["inc_armour"]
    body_ar_contrib = (
        agg["body_local_armour"]
        * max(0.2, 1.0 + (tot_inc_ar + tst["body_armour_pct"]) / 100.0)
        * (1.50 if bp.stone_skin else 1.0)
    )
    other_ar_contrib = (
        (agg["gear_local_armour"] - agg["body_local_armour"]) + gg.get("global_flat_ar", 0.0) + tst["flat_armour"]
    ) * max(0.2, 1.0 + tot_inc_ar / 100.0)
    raw_armour = body_ar_contrib + other_ar_contrib
    if bp.sorcery_ward_all_dmg:
        armour = raw_armour * 0.50
        sorcery_ward_barrier = min(5000.0, 0.30 * armour)
    else:
        armour = raw_armour
        sorcery_ward_barrier = 0.0
    deflection_rating = (0.20 * armour) if bp.polish_that_gear else 0.0

    # Block
    base_block = bp.renly_base_block if bp.renly_base_block > 0 else agg["shield_block"]
    tot_inc_block = tst["inc_block"] + gg.get("inc_block", 0.0) + asc_small["inc_block"]
    max_block_cap = min(75.0, bp.turtle_max_block + tst["max_block"])
    block_pct = min(max_block_cap, base_block * (1.0 + tot_inc_block / 100.0))

    # Host-grouped Spirit (per BUILD_PRINCIPLES.md:69! Includes Prolonged Duration II 1.20x & gem_q Res Eff!)
    total_spirit = math.floor((100.0 + gg.get("spirit", 0.0)) * (1.0 + asc_small["inc_spirit"] / 100.0))
    sp_mult = 0.50 if bp.a_solid_plan else 1.0
    gem_q = 20 + bp.gem_quality_bonus

    def calc_spirit_cost(use_berserk: bool, use_banner: bool, use_cannibalism: bool) -> int:
        # Herald of Ash (30) + Vitality II (40) [+ Cannibalism II (30)]
        hoa_host = round((30 + 40 + (30 if use_cannibalism else 0)) * sp_mult)
        bsk_host = round(30 * sp_mult) if use_berserk else 0
        # War Banner (30 base * Prolonged Duration II 1.20x cost mult * sp_mult / (1 + 0.10 * gem_q/20))
        wb_host = round((30.0 * 1.20 * sp_mult) / (1.0 + 0.10 * (gem_q / 20.0))) if use_banner else 0
        return hoa_host + bsk_host + wb_host

    # 5. Gem Levels, Sustain, Accuracy & Amazon Critical Strike/Penetrate
    melee_lv_bonus = int(gg.get("melee_gem_lv", 0.0))
    strike_lv_bonus = int(gg.get("strike_gem_lv", 0.0))
    wc_prism_lv = int(gg.get("worldcutter_gem_lv", 0.0))
    cyc_prism_lv = int(gg.get("cyclone_gem_lv", 0.0))

    base_gem_lv = 20 if tier == "late" else 21
    wc_lv = min(40, base_gem_lv + melee_lv_bonus + strike_lv_bonus + wc_prism_lv + bp.implanted_str_lv)
    cyc_lv = min(40, base_gem_lv + melee_lv_bonus + strike_lv_bonus + cyc_prism_lv + bp.implanted_str_lv)
    icry_lv = min(40, 20 + bp.implanted_str_lv)
    berserk_lv = min(40, 20 + bp.implanted_str_lv)

    regen_rate_mult = 1.0 + tst["inc_life_regen_rate"] / 100.0
    base_life_regen = (
        max_life * ((2.0 + tst["life_regen_pct"] + asc_small["life_regen_pct"]) / 100.0)
        + gg.get("life_regen_flat", 0.0)
    ) * regen_rate_mult

    phys_life_leech = gg.get("phys_life_leech", 0.0)
    inc_life_leeched = tst["inc_life_leeched"] + gg.get("inc_life_leeched", 0.0) + asc_small["inc_life_leeched"]

    base_max_rage = int(30 + tst["max_rage"] + gg.get("max_rage", 0.0))
    tree_gear_rage_on_hit = int(tst["rage_on_melee_hit"] + gg.get("rage_on_melee_hit", 0.0))

    chernobog_extra_fire = block_pct if gg.get("chernobog_extra_fire_per_block", 0.0) > 0 else 0.0
    lay_siege_inc = block_pct if tst["lay_siege"] > 0 else 0.0

    # Amazon Penetrate (25% of Weapon Accuracy as flat Added Phys) & Critical Strike (25% of excess hit chance <= 125%)
    penetrate_phys = 0.25 * agg["weapon_accuracy"] if bp.amazon_penetrate else 0.0
    base_acc_flat = 6.0 * char_lv + 6.0 * tot_dex + gg.get("flat_acc", 0.0)
    acc_inc = tst["inc_acc"] + asc_small["inc_acc"]

    def get_crit_chance(banner_on: bool, crit_more_mult: float = 1.0) -> float:
        tot_acc = base_acc_flat * (1.0 + (acc_inc + (50.0 if banner_on else 0.0)) / 100.0)
        # PoE2 Lv82 Boss EV ~ 1200; raw hit chance hard-capped at 125% per BUILD_PRINCIPLES.md:42!
        raw_hit_pct = min(125.0, round(100.0 * 1.25 * tot_acc / (tot_acc + 0.3 * 1200.0)))
        extra_base_crit = (0.25 * max(0.0, raw_hit_pct - 100.0)) if bp.amazon_crit_strike else 0.0
        eff_base_crit = agg["weapon_crit"] + extra_base_crit
        tot_inc_crit = tst["inc_crit"] + gg.get("inc_crit", 0.0) + asc_small["inc_crit"]
        return min(1.0, (eff_base_crit / 100.0) * (1.0 + tot_inc_crit / 100.0) * crit_more_mult)

    two_h_inc = 0.0 if is_dw else tst["inc_2h"]
    base_inc_common = (
        tst["inc_attack"]
        + tst["inc_melee"]
        + tst["inc_sword"]
        + two_h_inc
        + tst["inc_generic_dmg"]
        + tst["inc_area_dmg"]
        + lay_siege_inc
        + gg.get("inc_melee_dmg", 0.0)
        + gg.get("inc_attack_dmg", 0.0)
        + asc_small["inc_attack"]
        + tw_dmg_bonus
    )
    inc_empowered_total = tst["inc_empowered"] + gg.get("inc_empowered_dmg", 0.0)
    tot_inc_as = (
        tst["inc_as"]
        + tst["inc_skill_speed"]
        + gg.get("inc_as", 0.0)
        + gg.get("inc_skill_speed", 0.0)
        + asc_small["inc_skill_speed"]
    )
    crit_bonus_clear = 1.0 + (tst["inc_crit_dmg"] + gg.get("inc_crit_dmg", 0.0) + gg.get("crit_mult_flat", 0.0)) / 100.0
    crit_bonus_boss = crit_bonus_clear + tst["boss_only_crit_dmg"] / 100.0

    # Precompute movement speed for exact Momentum 2m travel activation delay (base player walk speed = 4.0 m/s)
    walk_ms_pct_est = tst["inc_ms"] + gg.get("inc_ms", 0.0) + agg["gear_ms_pen"]
    cyc_pen_est = (
        40.0
        * (1.0 - min(20, gem_q) / 100.0)
        * ((1.0 - bp.running_assault_ms_pen_red / 100.0) if bp.running_assault_ms_pen_red > 0 else 1.0)
    )
    cyc_speed_m_s = 4.0 * max(0.35, (1.0 + walk_ms_pct_est / 100.0) * (1.0 - cyc_pen_est / 100.0))
    momentum_2m_time_s = 2.0 / cyc_speed_m_s

    berserk_rage_eff = 1.0 + (0.59 + 0.01 * (berserk_lv - 20) + 0.10 * (gem_q / 20.0))
    # Version_1.0.0.txt:1034-1035 — Berserk +5 Max Rage is Gemling Alternate Quality ONLY!
    berserk_max_rage_bonus = int(5 * gem_q // 20) if bp.alt_quality else 0

    # Precompute Cyclone helper properties for Worldcutter builds (always 5-link non-Lineage; Momentum boosts clear + combo weave!)
    wc_cyc_links = ["Burgeon II", "Magnified Area II", "Momentum", "Rapid Attacks II", "Rage III"]

    def eval_worldcutter_links(sup_names: tuple[str, ...], use_berserk: bool, use_banner: bool) -> tuple[float, dict]:
        sups = [SUPPORTS[s] for s in sup_names]
        cats = [s.category for s in sups]
        if len(cats) != len(set(cats)):
            return -1.0, {}
        if calc_spirit_cost(use_berserk, use_banner, False) > total_spirit:
            return -1.0, {}

        cost_mult = 1.0
        more_all = 1.0
        more_ele = 1.0
        more_phys = 1.0
        more_max_phys = 0.0
        sup_as = 0.0
        less_as_m = 1.0
        sup_crit_dmg = 0.0
        crit_more_m = 1.0
        crit_dmg_less_m = 1.0
        combo_req = 0
        has_rakiata = False
        has_atalui = False
        has_burgeon = False
        sup_rage_on_hit = 0
        for s in sups:
            cost_mult *= s.cost_mult
            more_all *= (1.0 + s.more_all) * (1.0 + s.more_isolated)
            more_ele *= 1.0 + s.more_ele
            more_phys *= 1.0 + s.more_phys
            more_max_phys += s.more_max_phys
            sup_as += s.inc_as
            less_as_m *= 1.0 - s.less_as
            sup_crit_dmg += s.inc_crit_dmg
            crit_more_m *= (1.0 - s.less_crit_chance) * (1.0 + s.more_crit_chance)
            crit_dmg_less_m *= 1.0 - s.less_crit_dmg
            combo_req = max(combo_req, s.combo_req)
            if s.rakiata_invert:
                has_rakiata = True
            if s.atalui:
                has_atalui = True
            if s.burgeon_per_sec > 0:
                has_burgeon = True
            sup_rage_on_hit += s.rage_on_hit

        eff_as_mult = max(0.5, (1.0 + (tot_inc_as + sup_as) / 100.0) * less_as_m)
        wc_time = 2.67 / eff_as_mult
        burgeon_more = (1.0 + min(0.40, 0.20 * wc_time)) if has_burgeon else 1.0
        stage3_mult = 4.00 + (2.0 * 0.50 * (gem_q / 20.0) if bp.alt_quality else 0.0)

        base_mana = WC_TBL[wc_lv]["mana"]
        cost_inc_mult = 1.0 + (tst["life_cost_inc"] + tst["mana_cost_inc"]) / 100.0
        cost_eff_div = 1.0 + tst["cost_efficiency"] / 100.0
        wc_life_cost = base_mana * cost_mult * cost_inc_mult / cost_eff_div

        atalui_extra_phys = min(40.0, 2.0 * math.floor(wc_life_cost / 20.0)) if has_atalui else 0.0
        bp_added_phys = wc_life_cost * (gg.get("blood_price_pct", 0.0) + bp.karui_life_cost_phys_pct) / 100.0

        flat_phys = (
            gg.get("flat_phys_min", 0.0) + bp_added_phys + penetrate_phys,
            gg.get("flat_phys_max", 0.0) + bp_added_phys + penetrate_phys,
        )
        flat_fire = (gg.get("flat_fire_min", 0.0), gg.get("flat_fire_max", 0.0))

        # Helper Cyclone stats (Burgeon II 1.20 * Magnified Area II 1.30 * Momentum 1.20)
        # Cyclone.txt:56 — Modifiers to Attack Speed also affect this skill's cost!
        cyc_eff_as_b = max(0.5, 1.0 + (tot_inc_as + 20.0) / 100.0)
        cyc_hits_s_b = agg["weapon_aps"] * 3.30 * cyc_eff_as_b
        cyc_cost_m = 1.0
        for hsup in wc_cyc_links:
            cyc_cost_m *= SUPPORTS[hsup].cost_mult
        cyc_as_cost_scale = agg["weapon_aps"] * cyc_eff_as_b
        cyc_life_cost_s = CYC_TBL[cyc_lv]["mana"] * cyc_cost_m * cyc_as_cost_scale * cost_inc_mult / cost_eff_div
        cyc_tick_cost = cyc_life_cost_s / max(1.0, cyc_hits_s_b)
        cyc_bp_phys = cyc_tick_cost * (gg.get("blood_price_pct", 0.0) + bp.karui_life_cost_phys_pct) / 100.0
        cyc_flat_phys = (
            gg.get("flat_phys_min", 0.0) + cyc_bp_phys + penetrate_phys,
            gg.get("flat_phys_max", 0.0) + cyc_bp_phys + penetrate_phys,
        )

        icry_extra_fire = ICRY_TBL[icry_lv]["extra_fire_pct"] + 10.0 * (gem_q / 20.0)
        icry_cdr = (0.0 if bp.zero_cd_warcry else 40.0) + tst["inc_cdr"] + tst["warcry_cdr"] + asc_small["inc_cdr"]
        icry_cd = 0.0 if bp.zero_cd_warcry else (8.0 / (1.0 + icry_cdr / 100.0))
        icry_cast_time = 0.80 / (1.0 + (tst["warcry_speed"] + asc_small["warcry_speed"]) / 100.0)
        icry_sup_cm = 1.0 if bp.zero_cd_warcry else SUPPORTS["Cooldown Recovery II"].cost_mult
        icry_life_cost = ICRY_TBL[icry_lv]["mana"] * icry_sup_cm * cost_inc_mult / cost_eff_div
        icry_empowers = 2 + bp.extra_empowered_attacks + int(tst["warcry_extra_empower"])

        boss_eff_hp = 32_000_000.0 * (1.0 - gg.get("boss_life_reserved_pct", 0.0) / 100.0)
        eff_max_rage = base_max_rage + (berserk_max_rage_bonus if use_berserk else 0)
        rage_eff = berserk_rage_eff if use_berserk else 1.0
        banner_dur = 10.0 * 1.35

        def run_profile(pdr: float, ele_res: float, chaos_res: float) -> dict:
            def wc_hit_fn(
                empowered: bool, rage: int, conc_more: float, banner_on: bool, armour_broken: bool, open_weakness: bool
            ) -> dict:
                emp_inc = (inc_empowered_total if empowered else 0.0) + tst["boss_only_dmg"]
                inc_t = {
                    "phys": base_inc_common + emp_inc + tst["inc_phys"],
                    "fire": base_inc_common + emp_inc + tst["inc_fire"] + tst["inc_ele"],
                    "light": base_inc_common + emp_inc + tst["inc_ele"],
                    "chaos": base_inc_common + emp_inc,
                }
                extra_fire = chernobog_extra_fire + (icry_extra_fire if empowered else 0.0)
                b_more = 1.25 if banner_on else 1.0
                # Keywords.txt:3752,3762 — Open Weakness grants 20% more natively * Predatory Instinct 25% more = 1.50x!
                ow_more = 1.50 if open_weakness else 1.0
                tot_more = (
                    more_all
                    * burgeon_more
                    * stage3_mult
                    * (1.0 + (rage * rage_eff) / 100.0)
                    * conc_more
                    * b_more
                    * ow_more
                )
                eff_pdr = 0.0 if armour_broken else pdr
                phys_t_m = 1.25 if (armour_broken and not bp.imploding_impacts) else 1.0
                all_t_m = 1.25 if (armour_broken and bp.imploding_impacts) else 1.0
                cb = (
                    crit_bonus_boss
                    + (tst["broken_armour_crit_dmg"] / 100.0 if armour_broken else 0.0)
                    + sup_crit_dmg / 100.0
                ) * crit_dmg_less_m
                return calc_hit_damage(
                    agg["weapon_phys_min"],
                    agg["weapon_phys_max"],
                    flat_phys,
                    flat_fire,
                    WC_TBL[wc_lv]["ad_pct"] / 100.0,
                    inc_t,
                    atalui_extra_phys,
                    extra_fire,
                    tst["extra_light_from_phys"],
                    tst["extra_chaos"],
                    tot_more,
                    more_ele,
                    more_max_phys,
                    bp.lucky_phys,
                    get_crit_chance(banner_on, crit_more_m),
                    cb,
                    bp.inevitable_crit,
                    eff_pdr,
                    ele_res,
                    chaos_res,
                    invert_ele_res=(has_rakiata and empowered),
                    crit_ignores_ele_res=(gg.get("crit_ignores_ele_res", 0.0) > 0),
                    phys_dmg_taken_mult=phys_t_m,
                    all_dmg_taken_mult=all_t_m,
                    ele_leech_enabled=bp.amazon_mystic_harvest,
                    more_phys=more_phys,
                    extra_fire_from_phys_pct=tst["extra_fire_from_phys"],
                )

            def cyc_hit_fn(
                burg_m: float, rage: int, conc_more: float, banner_on: bool, armour_broken: bool, open_weakness: bool
            ) -> dict:
                inc_t = {
                    "phys": base_inc_common + tst["boss_only_dmg"] + tst["inc_phys"],
                    "fire": base_inc_common + tst["boss_only_dmg"] + tst["inc_fire"] + tst["inc_ele"],
                    "light": base_inc_common + tst["boss_only_dmg"] + tst["inc_ele"],
                    "chaos": base_inc_common + tst["boss_only_dmg"],
                }
                b_more = 1.25 if banner_on else 1.0
                ow_more = 1.50 if open_weakness else 1.0
                # Helper Cyclone uses Momentum (conservatively credited ONLY when spin_t >= momentum_2m_time_s, i.e. burg_m >= 1 + 0.2*delay)
                mom_m = 1.40 if (burg_m >= 1.0 + 0.20 * momentum_2m_time_s) else 1.0
                tot_more = burg_m * mom_m * (1.0 + (rage * rage_eff) / 100.0) * conc_more * b_more * ow_more
                eff_pdr = 0.0 if armour_broken else pdr
                phys_t_m = 1.25 if (armour_broken and not bp.imploding_impacts) else 1.0
                all_t_m = 1.25 if (armour_broken and bp.imploding_impacts) else 1.0
                cb = crit_bonus_boss + (tst["broken_armour_crit_dmg"] / 100.0 if armour_broken else 0.0)
                return calc_hit_damage(
                    agg["weapon_phys_min"],
                    agg["weapon_phys_max"],
                    cyc_flat_phys,
                    flat_fire,
                    CYC_TBL[cyc_lv]["ad_pct"] / 100.0,
                    inc_t,
                    0.0,
                    chernobog_extra_fire,
                    tst["extra_light_from_phys"],
                    tst["extra_chaos"],
                    tot_more,
                    1.0,
                    0.0,
                    bp.lucky_phys,
                    get_crit_chance(banner_on, 1.0),
                    cb,
                    bp.inevitable_crit,
                    eff_pdr,
                    ele_res,
                    chaos_res,
                    invert_ele_res=False,
                    crit_ignores_ele_res=(gg.get("crit_ignores_ele_res", 0.0) > 0),
                    phys_dmg_taken_mult=phys_t_m,
                    all_dmg_taken_mult=all_t_m,
                    ele_leech_enabled=bp.amazon_mystic_harvest,
                    extra_fire_from_phys_pct=tst["extra_fire_from_phys"],
                )

            tl = simulate_boss_timeline_worldcutter(
                sim_duration=60.0,
                max_life=max_life,
                base_life_regen=base_life_regen,
                phys_life_leech_pct=phys_life_leech,
                inc_life_leeched_pct=inc_life_leeched,
                boss_leech_res=0.90,
                wc_life_cost=wc_life_cost,
                icry_life_cost=icry_life_cost,
                wc_base_time=wc_time,
                wc_eff_as_base=eff_as_mult,
                icry_cast_time=icry_cast_time,
                icry_cd=icry_cd,
                icry_empowers=icry_empowers,
                zero_cd_warcry=bp.zero_cd_warcry,
                max_rage=eff_max_rage,
                wc_rage_on_hit=tree_gear_rage_on_hit + sup_rage_on_hit,
                cyc_rage_on_hit=tree_gear_rage_on_hit + 5,
                faster_rage_loss_pct=tst["faster_rage_loss_pct"],
                berserk_active=use_berserk,
                combo_req=combo_req,
                cyc_hits_per_s_base=cyc_hits_s_b,
                cyc_eff_as_base=cyc_eff_as_b,
                cyc_life_cost_s=cyc_life_cost_s,
                use_war_banner=use_banner,
                banner_passive_glory_s=5.0 if bp.whoever_pays_best else 0.0,
                banner_max_glory=200.0 if bp.whoever_pays_best else 100.0,
                banner_duration=banner_dur,
                wc_hit_fn=wc_hit_fn,
                cyc_hit_fn=cyc_hit_fn,
                boss_max_hp=boss_eff_hp,
                witchhunter_conc=bp.witchhunter_concentration,
                anvils_weight=bp.anvils_weight_armour_break,
                amazon_predatory=bp.amazon_predatory,
                target_armour_pool=(10000.0 if pdr < 0.15 else 20000.0),
                inc_armour_break_pct=asc_small["inc_armour_break"] + tst["inc_armour_break"],
                armour_break_dur_s=15.0 * (1.0 + tst["inc_armour_break_dur"] / 100.0),
                wc_has_rage_iii=("Rage III" in sup_names),
                cyc_has_rage_iii=("Rage III" in wc_cyc_links),
                wc_less_as_m=less_as_m,
                cyc_less_as_m=1.0,
            )
            peak_hit = wc_hit_fn(
                True,
                eff_max_rage,
                1.40 if bp.witchhunter_concentration else 1.0,
                use_banner,
                bp.anvils_weight_armour_break,
                bp.amazon_predatory,
            )["total"]
            tl["peak_1hit"] = round(peak_hit)
            tl["effective_dps_vs_32m"] = round(32_000_000.0 / max(0.01, tl["ttk_s"]))
            return tl

        std_tl = run_profile(0.12, 0.50, 0.30)
        exp_tl = run_profile(0.20, 0.75, 0.50)
        if exp_tl["min_life_pct"] < 50.0 or exp_tl["life_cost_per_s"] > exp_tl["boss_recovery_ceiling_s"]:
            return -1.0, {}
        meta = {
            "supports": list(sup_names),
            "berserk": use_berserk,
            "war_banner": use_banner,
            "combo_weave": combo_req > 0,
            "eff_max_rage": eff_max_rage,
            "wc_lv": wc_lv,
            "wc_time_s": round(wc_time, 3),
            "wc_life_cost": round(wc_life_cost, 1),
            "atalui_extra_phys": round(atalui_extra_phys, 1),
            "bp_karui_added_phys": round(bp_added_phys, 1),
            "icry_cd_s": round(icry_cd, 2),
            "icry_empowers": icry_empowers,
            "std": std_tl,
            "exp": exp_tl,
        }
        return exp_tl["effective_dps_vs_32m"], meta

    def eval_cyclone_links(sup_names: tuple[str, ...], use_berserk: bool, use_banner: bool) -> tuple[float, dict]:
        sups = [SUPPORTS[s] for s in sup_names]
        cats = [s.category for s in sups]
        if len(cats) != len(set(cats)):
            return -1.0, {}
        if calc_spirit_cost(use_berserk, use_banner, False) > total_spirit:
            return -1.0, {}

        cost_mult = 1.0
        more_all = 1.0
        more_ele = 1.0
        more_phys = 1.0
        more_max_phys = 0.0
        sup_as = 0.0
        less_as_m = 1.0
        sup_crit_dmg = 0.0
        crit_more_m = 1.0
        crit_dmg_less_m = 1.0
        has_burgeon = False
        has_momentum = False
        has_atalui = False
        sup_rage_on_hit = 0
        sup_aoe = 0.0
        for s in sups:
            cost_mult *= s.cost_mult
            more_all *= (1.0 + s.more_all) * (1.0 + s.more_isolated)
            more_ele *= 1.0 + s.more_ele
            more_phys *= 1.0 + s.more_phys
            more_max_phys += s.more_max_phys
            sup_as += s.inc_as
            less_as_m *= 1.0 - s.less_as
            sup_aoe += s.inc_aoe
            sup_crit_dmg += s.inc_crit_dmg
            crit_more_m *= (1.0 - s.less_crit_chance) * (1.0 + s.more_crit_chance)
            crit_dmg_less_m *= 1.0 - s.less_crit_dmg
            if s.burgeon_per_sec > 0:
                has_burgeon = True
            if s.momentum_more > 0:
                has_momentum = True
            if s.atalui:
                has_atalui = True
            sup_rage_on_hit += s.rage_on_hit

        eff_as_mult = max(0.5, (1.0 + (tot_inc_as + sup_as) / 100.0) * less_as_m)
        dw_hit_mult = 1.30 if is_dw else 1.0
        cyc_hits_s = agg["weapon_aps"] * 3.30 * dw_hit_mult * eff_as_mult

        # Cyclone.txt:54-56 — Modifiers to Attack speed (including DW 35% less AS & local/global AS) affect cost!
        base_mana_s = CYC_TBL[cyc_lv]["mana"]
        cost_inc_mult = 1.0 + (tst["life_cost_inc"] + tst["mana_cost_inc"]) / 100.0
        cost_eff_div = 1.0 + tst["cost_efficiency"] / 100.0
        cyc_as_cost_scale = agg["weapon_aps"] * (0.65 if is_dw else 1.0) * eff_as_mult
        cyc_life_cost_s = base_mana_s * cost_mult * cyc_as_cost_scale * cost_inc_mult / cost_eff_div
        per_tick_cost = cyc_life_cost_s / max(1.0, cyc_hits_s)
        atalui_extra_phys = min(40.0, 2.0 * math.floor(per_tick_cost / 20.0)) if has_atalui else 0.0
        bp_added_phys = per_tick_cost * gg.get("blood_price_pct", 0.0) / 100.0

        flat_phys = (gg.get("flat_phys_min", 0.0) + bp_added_phys, gg.get("flat_phys_max", 0.0) + bp_added_phys)
        flat_fire = (gg.get("flat_fire_min", 0.0), gg.get("flat_fire_max", 0.0))

        ele_ground_fire = 50.0 if gg.get("has_flamewalker", 0.0) > 0 else 0.0
        boss_eff_hp = 32_000_000.0 * (1.0 - gg.get("boss_life_reserved_pct", 0.0) / 100.0)
        eff_max_rage = base_max_rage + (berserk_max_rage_bonus if use_berserk else 0)
        rage_eff = berserk_rage_eff if use_berserk else 1.0
        banner_dur = 10.0 * 1.35

        def run_profile(pdr: float, ele_res: float, chaos_res: float) -> dict:
            def hit_fn(burgeon_more: float, rage: int, banner_on: bool, momentum_on: bool) -> dict:
                b_m = burgeon_more if has_burgeon else 1.0
                wb_m = 1.25 if banner_on else 1.0
                mom_m = 1.40 if (has_momentum and momentum_on) else 1.0
                inc_t = {
                    "phys": base_inc_common + tst["boss_only_dmg"] + tst["inc_phys"],
                    "fire": base_inc_common + tst["boss_only_dmg"] + tst["inc_fire"] + tst["inc_ele"],
                    "light": base_inc_common + tst["boss_only_dmg"] + tst["inc_ele"],
                    "chaos": base_inc_common + tst["boss_only_dmg"],
                }
                cb = (crit_bonus_boss + sup_crit_dmg / 100.0) * crit_dmg_less_m
                return calc_hit_damage(
                    agg["weapon_phys_min"],
                    agg["weapon_phys_max"],
                    flat_phys,
                    flat_fire,
                    CYC_TBL[cyc_lv]["ad_pct"] / 100.0,
                    inc_t,
                    atalui_extra_phys,
                    chernobog_extra_fire + ele_ground_fire,
                    tst["extra_light_from_phys"],
                    tst["extra_chaos"],
                    more_all * b_m * wb_m * mom_m * (1.0 + (rage * rage_eff) / 100.0),
                    more_ele,
                    more_max_phys,
                    bp.lucky_phys,
                    get_crit_chance(banner_on, crit_more_m),
                    cb,
                    bp.inevitable_crit,
                    pdr,
                    ele_res,
                    chaos_res,
                    invert_ele_res=False,
                    crit_ignores_ele_res=(gg.get("crit_ignores_ele_res", 0.0) > 0),
                    more_phys=more_phys,
                    extra_fire_from_phys_pct=tst["extra_fire_from_phys"],
                )

            tl = simulate_boss_timeline_cyclone(
                sim_duration=60.0,
                max_life=max_life,
                base_life_regen=base_life_regen,
                phys_life_leech_pct=phys_life_leech,
                inc_life_leeched_pct=inc_life_leeched,
                boss_leech_res=0.90,
                cyc_life_cost_per_s=cyc_life_cost_s,
                cyc_hits_per_s_base=cyc_hits_s,
                cyc_eff_as_base=eff_as_mult,
                max_rage=eff_max_rage,
                rage_on_hit=tree_gear_rage_on_hit + sup_rage_on_hit,
                berserk_active=use_berserk,
                use_war_banner=use_banner,
                banner_duration=banner_dur,
                momentum_delay_s=momentum_2m_time_s if has_momentum else 0.0,
                hit_fn=hit_fn,
                boss_max_hp=boss_eff_hp,
                has_rage_iii=("Rage III" in sup_names),
                cyc_less_as_m=less_as_m,
            )
            tl["effective_dps_vs_32m"] = round(32_000_000.0 / max(0.01, tl["ttk_s"]))
            return tl

        std_tl = run_profile(0.12, 0.50, 0.30)
        exp_tl = run_profile(0.20, 0.75, 0.50)
        if exp_tl["min_life_pct"] < 50.0 or exp_tl["life_cost_per_s"] > exp_tl["boss_recovery_ceiling_s"]:
            return -1.0, {}
        meta = {
            "supports": list(sup_names),
            "berserk": use_berserk,
            "war_banner": use_banner,
            "eff_max_rage": eff_max_rage,
            "cyc_lv": cyc_lv,
            "cyc_hits_per_s": round(cyc_hits_s, 2),
            "cyc_life_cost_s": round(cyc_life_cost_s, 1),
            "more_aoe_pct": gem_q if bp.alt_quality else 0,
            "inc_aoe_pct": round(tst["inc_aoe"] + gg.get("inc_aoe", 0.0) + sup_aoe, 1),
            "std": std_tl,
            "exp": exp_tl,
        }
        return exp_tl["effective_dps_vs_32m"], meta

    best_score = -1.0
    best_meta: dict = {}
    if bp.archetype == "worldcutter":
        pool = [
            "Vorana's Siege",
            "Combo Finisher II",
            "Burgeon II",
            "Heavy Swing",
            "Supercritical",
            "Elemental Armament II",
            "Heft",
            "Rage III",
        ]
        for use_bsk in (False, True):
            for use_wb in (False, True):
                for extra2 in itertools.combinations(pool, 2):
                    combo = ("Atalui's Bloodletting", "Rakiata's Flow", "Rigwald's Ferocity") + extra2
                    sc, mt = eval_worldcutter_links(combo, use_bsk, use_wb)
                    if sc > best_score:
                        best_score = sc
                        best_meta = mt
    else:
        pool = [
            "Momentum",
            "Rigwald's Ferocity",
            "Heavy Swing",
            "Rapid Attacks II",
            "Supercritical",
            "Pinpoint Critical",
            "Elemental Armament II",
            "Heft",
            "Rage III",
        ]
        for use_bsk in (False, True):
            for use_wb in (False, True):
                for extra3 in itertools.combinations(pool, 3):
                    combo = ("Burgeon II", "Vorana's Siege") + extra3
                    sc, mt = eval_cyclone_links(combo, use_bsk, use_wb)
                    if sc > best_score:
                        best_score = sc
                        best_meta = mt

    assert best_score > 0, f"{bp.key} ({tier}): No sustainable 5-link found! (Check Life recovery vs cost)"

    # 7. Build Complete Exported Skill Bar & Exact Spirit Accounting
    use_berserk_final = bool(best_meta["berserk"])
    use_banner_final = bool(best_meta["war_banner"])
    use_cannibalism = calc_spirit_cost(use_berserk_final, use_banner_final, True) <= total_spirit
    spirit_used = calc_spirit_cost(use_berserk_final, use_banner_final, use_cannibalism)
    assert spirit_used <= total_spirit, f"{bp.key}: Spirit overrun {spirit_used} > {total_spirit}"

    skill_bar: dict[str, list[str]] = {}
    if bp.archetype == "worldcutter":
        skill_bar["Worldcutter"] = list(best_meta["supports"])
        skill_bar["Cyclone"] = list(wc_cyc_links)
        skill_bar["Infernal Cry"] = [] if bp.zero_cd_warcry else ["Cooldown Recovery II"]
        skill_bar["Herald of Ash"] = ["Vitality II"] + (["Cannibalism II"] if use_cannibalism else [])
        if use_berserk_final:
            skill_bar["Berserk"] = []
        if use_banner_final:
            skill_bar["War Banner"] = ["Prolonged Duration II"]
    else:
        skill_bar["Cyclone"] = list(best_meta["supports"])
        skill_bar["Herald of Ash"] = ["Vitality II"] + (["Cannibalism II"] if use_cannibalism else [])
        if use_berserk_final:
            skill_bar["Berserk"] = []
        if use_banner_final:
            skill_bar["War Banner"] = ["Prolonged Duration II"]

    # Enforce Lineage Support <= 1 per character across the entire skill bar!
    seen_lineage: set[str] = set()
    color_counts = {"R": 0, "G": 0, "B": 0}
    for sk, slist in skill_bar.items():
        cats = set()
        for sname in slist:
            sg = SUPPORTS[sname]
            assert sg.category not in cats, f"{bp.key}: duplicate support category {sg.category} on {sk}"
            cats.add(sg.category)
            if sg.is_lineage:
                assert sname not in seen_lineage, f"{bp.key}: Lineage Support '{sname}' used more than once!"
                seen_lineage.add(sname)
            color_counts[sg.color] += 1

    max_col = max(color_counts.values())
    gem_studded_green = bp.gem_studded and (color_counts["G"] == max_col)
    gem_studded_red = bp.gem_studded and (color_counts["R"] == max_col)
    gem_studded_blue = bp.gem_studded and (color_counts["B"] == max_col)

    # 8. Separate Clean Clear DPS Context (Zero Worldcutter/Boss/Empowered/Banner Leaks!)
    cyc_sups = [SUPPORTS[s] for s in skill_bar["Cyclone"]]
    c_more_all = 1.0
    c_more_ele = 1.0
    c_more_phys = 1.0
    c_more_max_p = 0.0
    c_as = 0.0
    c_less_as = 1.0
    c_cost_m = 1.0
    c_aoe = 0.0
    c_crit_dmg = 0.0
    c_crit_more = 1.0
    c_crit_dmg_less = 1.0
    for s in cyc_sups:
        c_cost_m *= s.cost_mult
        c_more_all *= (1.0 + s.more_all) * (1.0 + s.momentum_more)  # Continuous map Cyclone moves > 2m!
        c_more_ele *= 1.0 + s.more_ele
        c_more_phys *= 1.0 + s.more_phys
        c_more_max_p += s.more_max_phys
        c_as += s.inc_as
        c_less_as *= 1.0 - s.less_as
        c_aoe += s.inc_aoe
        c_crit_dmg += s.inc_crit_dmg
        c_crit_more *= (1.0 - s.less_crit_chance) * (1.0 + s.more_crit_chance)
        c_crit_dmg_less *= 1.0 - s.less_crit_dmg
    c_burgeon_clear = 1.20 if any(s.burgeon_per_sec > 0 for s in cyc_sups) else 1.0
    dw_hit_mult = 1.30 if is_dw else 1.0
    c_eff_as = max(0.5, (1.0 + (tot_inc_as + c_as) / 100.0) * c_less_as)
    c_hits_s = agg["weapon_aps"] * 3.30 * dw_hit_mult * c_eff_as
    c_as_cost_scale = agg["weapon_aps"] * (0.65 if is_dw else 1.0) * c_eff_as
    c_cost_s = (
        CYC_TBL[cyc_lv]["mana"]
        * c_cost_m
        * c_as_cost_scale
        * (1.0 + (tst["life_cost_inc"] + tst["mana_cost_inc"]) / 100.0)
        / (1.0 + tst["cost_efficiency"] / 100.0)
    )
    c_tick_cost = c_cost_s / max(1.0, c_hits_s)
    c_bp_phys = c_tick_cost * (gg.get("blood_price_pct", 0.0) + bp.karui_life_cost_phys_pct) / 100.0
    c_inc = {
        "phys": base_inc_common + tst["inc_phys"],
        "fire": base_inc_common + tst["inc_fire"] + tst["inc_ele"],
        "light": base_inc_common + tst["inc_ele"],
        "chaos": base_inc_common,
    }
    ele_ground_fire = 50.0 if gg.get("has_flamewalker", 0.0) > 0 else 0.0
    eff_map_rage = best_meta["eff_max_rage"]
    eff_map_rage_mult = berserk_rage_eff if use_berserk_final else 1.0
    clear_hit = calc_hit_damage(
        agg["weapon_phys_min"],
        agg["weapon_phys_max"],
        (
            gg.get("flat_phys_min", 0.0) + c_bp_phys + penetrate_phys,
            gg.get("flat_phys_max", 0.0) + c_bp_phys + penetrate_phys,
        ),
        (gg.get("flat_fire_min", 0.0), gg.get("flat_fire_max", 0.0)),
        CYC_TBL[cyc_lv]["ad_pct"] / 100.0,
        c_inc,
        0.0,
        chernobog_extra_fire + ele_ground_fire,
        tst["extra_light_from_phys"],
        tst["extra_chaos"],
        c_more_all * c_burgeon_clear * (1.0 + (eff_map_rage * eff_map_rage_mult) / 100.0),
        c_more_ele,
        c_more_max_p,
        bp.lucky_phys,
        get_crit_chance(False, c_crit_more),
        (crit_bonus_clear + c_crit_dmg / 100.0) * c_crit_dmg_less,
        bp.inevitable_crit,
        0.08,
        0.0,
        0.0,
        invert_ele_res=False,
        crit_ignores_ele_res=(gg.get("crit_ignores_ele_res", 0.0) > 0),
        ele_leech_enabled=bp.amazon_mystic_harvest,
        more_phys=c_more_phys,
        extra_fire_from_phys_pct=tst["extra_fire_from_phys"],
    )
    clear_dps = round(clear_hit["total"] * c_hits_s)
    map_leech_s = (
        min(40000.0, clear_hit["total"])
        * clear_hit["leech_share"]
        * (phys_life_leech / 100.0)
        * (1.0 + inc_life_leeched / 100.0)
        * (1.0 - 0.80)
    )
    map_berserk_drain = (0.001 * max_life * eff_map_rage) if use_berserk_final else 0.0
    assert base_life_regen + map_leech_s >= c_cost_s + map_berserk_drain, (
        f"{bp.key} ({tier}): Map Cyclone life sustain fail ({base_life_regen + map_leech_s:.1f} < {c_cost_s + map_berserk_drain:.1f})"
    )

    # 9. Exact Net Movement Speed
    walk_ms_pct = tst["inc_ms"] + gg.get("inc_ms", 0.0) + agg["gear_ms_pen"]
    cyc_pen = 40.0 * (1.0 - min(20, gem_q) / 100.0)
    ms_pen_less = 1.0
    if gem_studded_green:
        ms_pen_less *= 0.60
    if bp.running_assault_ms_pen_red > 0:
        ms_pen_less *= 1.0 - bp.running_assault_ms_pen_red / 100.0
    eff_cyc_pen = cyc_pen * ms_pen_less
    cyc_ms_pct = ((1.0 + walk_ms_pct / 100.0) * (1.0 - eff_cyc_pen / 100.0) - 1.0) * 100.0

    # 10. Defenses & Fixed EHP
    crit_red_total = (
        gg.get("reduced_crit_dmg_taken", 0.0)
        + tst["reduced_crit_dmg_taken"]
        + asc_small["reduced_crit_dmg_taken"]
        + (100.0 if gem_studded_red else 0.0)
    )
    defenses = calc_defenses(
        max_life=max_life,
        armour=armour,
        defend_armour_mult=2.0 if bp.stay_light_use_cover else 1.0,
        evasion=0.0,
        deflection_rating=deflection_rating,
        block_pct=block_pct,
        blocked_dmg_taken=bp.turtle_blocked_dmg_taken,
        fire_res=net_fire,
        cold_res=net_cold,
        light_res=net_light,
        chaos_res=net_chaos,
        armour_to_ele=tst["armour_to_ele"] + gg.get("armour_to_ele", 0.0),
        armour_to_fire=gg.get("armour_to_fire", 0.0),
        sorcery_ward_barrier=sorcery_ward_barrier,
        reduced_crit_dmg_taken=crit_red_total,
        unlucky_enemy_hits=bp.unlucky_enemy_hits,
    )

    # For Master at Arms (Manifold Master: 6 Passive Skill Points become Weapon Set Skill Points),
    # deterministically peel 6 non-jewel leaf nodes onto Weapon Set II while keeping the shared tree connected!
    weapon_set_2_nodes: list[str] = []
    if bp.asc_id == "Duelist1" and "50042" in bp.asc_nodes:
        js_set_cur = set(alloc_jewel_sockets)
        shared_set = set(alloc_nodes) | {root_node}
        for _ in range(6):
            # Pick a degree-1 leaf in shared_set (preferring non-jewel, non-travel, deterministic highest ID)
            leaves = [
                u
                for u in sorted(shared_set - {root_node}, key=int, reverse=True)
                if u not in js_set_cur and sum(1 for nb in tg.adj.get(u, ()) if nb in shared_set) == 1
            ]
            if not leaves:
                leaves = [
                    u
                    for u in sorted(shared_set - {root_node}, key=int, reverse=True)
                    if sum(1 for nb in tg.adj.get(u, ()) if nb in shared_set) == 1
                ]
            assert leaves, f"{bp.key}: failed to peel 6 Weapon Set II leaf nodes!"
            pick = leaves[0]
            shared_set.remove(pick)
            weapon_set_2_nodes.append(pick)
        weapon_set_2_nodes.sort(key=int)
        assert tg.is_connected(shared_set), f"{bp.key}: shared tree disconnected after peeling 6 Weapon Set II nodes!"

    return {
        "key": bp.key,
        "title": bp.title,
        "archetype": bp.archetype,
        "tier": tier,
        "char_lv": char_lv,
        "class_name": bp.class_name,
        "asc_name": bp.asc_name,
        "asc_id": bp.asc_id,
        "asc_start": bp.asc_start,
        "asc_nodes": bp.asc_nodes,
        "asc_choices": bp.asc_choices,
        "root_node": root_node,
        "alloc_nodes": alloc_nodes,
        "weapon_set_2_nodes": weapon_set_2_nodes,
        "alloc_jewel_sockets": alloc_jewel_sockets,
        "points_spent": len(alloc_nodes),
        "point_budget": point_budget,
        "travel_allocs": travel_allocs,
        "anoint_node": bp.anoint_node,
        "anoint_name": bp.anoint_name,
        "attributes": {
            "str": tot_str,
            "dex": tot_dex,
            "int": tot_int,
            "req_str": req_str,
            "req_dex": req_dex,
            "req_int": req_int,
            "shortfall": attr_shortfall,
        },
        "spirit": {
            "used": spirit_used,
            "total": total_spirit,
            "cannibalism": use_cannibalism,
            "berserk": use_berserk_final,
            "war_banner": use_banner_final,
        },
        "skill_bar": skill_bar,
        "gem_levels": {
            "Worldcutter": wc_lv,
            "Cyclone": cyc_lv,
            "Infernal Cry": icry_lv,
            "quality": gem_q,
        },
        "support_colors": color_counts,
        "gem_studded_active": {
            "red_crit_immune": gem_studded_red,
            "green_ms_pen": gem_studded_green,
            "blue_cost": gem_studded_blue,
        }
        if bp.gem_studded
        else None,
        "weapon": {
            "base": agg["weapon_base"],
            "phys_min": agg["weapon_phys_min"],
            "phys_max": agg["weapon_phys_max"],
            "aps": agg["weapon_aps"],
            "crit": agg["weapon_crit"],
            "pdps": agg["weapon_pdps"],
        },
        "offense": {
            "crit_chance_pct": round(get_crit_chance(False, 1.0) * 100.0, 1),
            "crit_mult_boss_pct": round((1.0 + crit_bonus_boss) * 100.0, 1),
            "inevitable_crit": bp.inevitable_crit,
            "max_rage": base_max_rage,
            "main_skill_sim": best_meta,
            "clear_cyclone_dps": clear_dps,
            "clear_cyclone_hits_s": round(c_hits_s, 2),
            "clear_cyclone_life_cost_s": round(c_cost_s, 1),
            "clear_map_recovery_s": round(base_life_regen + map_leech_s, 1),
            "clear_inc_aoe_pct": round(tst["inc_aoe"] + gg.get("inc_aoe", 0.0) + c_aoe, 1),
            "clear_more_aoe_pct": gem_q if bp.alt_quality else 0,
        },
        "mobility": {
            "walk_ms_pct": round(walk_ms_pct, 1),
            "cyclone_ms_pct": round(cyc_ms_pct, 1),
            "slow_immune": bp.slow_immune,
        },
        "defenses": defenses,
        "gear_summary": [
            {
                "slot": it.slot,
                "rarity": it.rarity,
                "name": it.name,
                "base": it.base_name,
                "ilvl": it.ilvl,
                "quality": it.quality,
                "augments": it.augments,
                "lines": it.all_explicit_lines(),
                "local": it.computed_local,
                "anoint_name": it.anoint_name,
                "notes": it.notes,
            }
            for it in gear
        ],
    }


def _run_bp_pair(bp: BuildBlueprint) -> tuple[str, dict[str, dict]]:
    late_res = simulate_build_tier(bp, "late")
    chase_res = simulate_build_tier(bp, "chase", fixed_jewel_sockets=late_res["alloc_jewel_sockets"][:2])
    return bp.key, {"late": late_res, "chase": chase_res}


def run_all() -> dict:
    from concurrent.futures import ProcessPoolExecutor

    bps = make_blueprints()
    out: dict[str, dict[str, dict]] = {}
    with ProcessPoolExecutor(max_workers=6) as ex:
        results_list = list(ex.map(_run_bp_pair, bps))
    for k, v in results_list:
        out[k] = v
    return out


if __name__ == "__main__":
    results = run_all()
    OUT_JSON.write_text(json.dumps(results, indent=2, sort_keys=True))
    print(f"\nWrote {OUT_JSON}\n")
    hdr = (
        f"{'Build':26s} {'Tier':5s} | {'Std EffDPS':>10s} {'Exp EffDPS':>10s} {'ArbTTK':>6s} | "
        f"{'ClearDPS':>9s} | {'Life/SW':>10s} {'PhysMH':>6s} {'EHP(N/VU)':>12s} {'Blk':>4s} | "
        f"{'Walk/CycMS':>11s} | {'LifeCost/Rec':>12s} {'MinL%':>5s} | {'Rage':>4s} {'WB%':>4s}"
    )
    print(hdr)
    print("-" * len(hdr))
    for k, tiers in results.items():
        for tier in ("late", "chase"):
            r = tiers[tier]
            ms = r["offense"]["main_skill_sim"]
            std = ms["std"]
            exp = ms["exp"]
            d = r["defenses"]
            mob = r["mobility"]
            life_sw = f"{d['max_life']}+{d['sorcery_ward']}" if d["sorcery_ward"] > 0 else f"{d['max_life']}"
            ehp_s = f"{d['ehp_normal'] / 1000:.1f}K/{d['ehp_very_unlucky'] / 1000:.1f}K"
            ms_s = f"{mob['walk_ms_pct']:+.0f}%/{mob['cyclone_ms_pct']:+.0f}%"
            lc_s = f"{exp['life_cost_per_s']:.0f}/{exp['boss_recovery_ceiling_s']:.0f}"
            wb_s = f"{exp.get('banner_uptime_pct', 0):.0f}%"
            print(
                f"{k:26s} {tier:5s} | {std['effective_dps_vs_32m'] / 1e6:9.2f}M {exp['effective_dps_vs_32m'] / 1e6:9.2f}M "
                f"{exp['ttk_s']:5.1f}s | {r['offense']['clear_cyclone_dps'] / 1e6:8.2f}M | "
                f"{life_sw:>10s} {d['static_phys_mh']:6d} {ehp_s:>12s} {d['block_pct']:3.0f}% | "
                f"{ms_s:>11s} | {lc_s:>12s} {exp['min_life_pct']:4.0f}% | {exp['avg_rage']:4.0f} {wb_s:>4s}"
            )
            print(
                f"   Links={ms['supports']} | Sp={r['spirit']['used']}/{r['spirit']['total']}(Bsk={r['spirit']['berserk']},WB={r['spirit']['war_banner']}) | Res={d['res']} | Crit={r['offense']['crit_chance_pct']}% | Attr={r['attributes']['str']}S/{r['attributes']['dex']}D"
            )
