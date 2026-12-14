#!/usr/bin/env python3
"""
PoE2 1.0.0 Sword Pack v3 Cross-Class Simulator & Combinatorial Tree Optimizer.

Verbatim 1.0.0 mechanics modeled from PoE2DB dumps & tree-1.0.0.json:
1. Blood Stance & Sand Stance (Sand Scour / Bloodied Blade / Gladiator's Prowess):
   - Sand-Enhanced Worldcutter: Strike (4.0x Stage 3) + 8-hit Sandstorm (every 0.15s for 1.2s at 4.0x!).
   - Blood-Enhanced Worldcutter: leaves 8s Blood Ground (auto-refreshes Blood-Enhanced Cyclone + Satiated!).
   - Blood-Enhanced Cyclone: spirals 2.5m crimson Blood Waves every 0.62s (scaled by AS!) + Bleeding/Blood Loss.
   - Sand-Enhanced Cyclone: launches expanding Sand Disks every 0.33s (+150% AoE, extends Sandblast up to 26s!).
   - Elemental Cyclone: +50% of damage as Extra Cold / Fire when overlapping Chilled / Ignited Ground!
2. Flashy Secondary Skills & Heralds:
   - Sandblast (100 Glory, 0.5s ICD per monster): 4m (20Q) orbiting Sandstorm Disk hitting every 0.15s for 13-26s!
   - Seething Metal (30 Spirit): liquefies Buried Blades into up to 11 floating metallic swords firing 327%+ AD!
   - Elemental Expression (Invoker): 0.25s CD ice/fire/lightning waves on Melee Crit!
   - Fangs of Agnar (Agnar 2H Sword): 0-Mana dual 8m Ice Crystal walls exploding in 5m blasts!
   - Herald of Ice (freeze shatter pops), Herald of Blood (+20% Phys + 19% Blood Loss explosions), Herald of Ash!
3. Real Crit Scaling & Boss Lockdown:
   - Exact Inevitable Critical Hits formula: E[CDB_mult] = 2p / (1 + p) (Inevitable_Critical_Hits.txt).
   - Freeze Lockdown (Agnar +85-95% Immobilisation Buildup), Pin Lockdown (Tactician Seething Metal + Suppressing Fire),
     Heavy Stun Lockdown (Titan Crushing Impacts + Sand Scour Crushing Blow).
4. Exact PoB2 v0.25.0 Defenses & Sustain:
   - Additive Sturdy Metal (+80% Body Armour) + Stone Skin (50% MORE Body Armour).
   - Invoker Protect me from Harm (65% EV -> Armour), Subterfuge Mask (+2 EV / Helm ES), Lead me through Grace.
   - Exact Mana (Lavianga's Spirits + Regen) OR Blood Magic (Blood Price + 40K cap + 90% Boss Leech Res) audit.
5. 100% Deterministic Combinatorial Nonlinear Tree Optimization (poe2_tree_optimizer.py).
"""

from __future__ import annotations

import functools
import heapq
import json
import math
import operator
import re
from collections.abc import Iterable, Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass

from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.core.tree_graph import PassiveTreeOptimizer, TreeGraph
from sebbuild_poe2.maa_sword import items as v3items
from sebbuild_poe2.maa_sword import sim_base as v2sim

DUEL_DIR = _P.POE2DB_DIR
REF_DIR = _P.REF_DIR
RAW_TREE = json.loads((REF_DIR / "tree-1.0.0.json").read_text())
RAW_NODES = RAW_TREE["nodes"]

# === v7.0 MASTER AT ARMS ENGINE EXTENSIONS ===
v2_mod = v3items.v2
v2_mod.BASES.update(
    {
        "Silk Robe": v2_mod.BaseItemDef("Silk Robe", "Body Armours", 22, req_int=37, base_es=64.0, base_ms_pen=-3.0),
    }
)
v2_mod.AUGMENTS.update(
    {
        "Greater Body Rune": v2_mod.AugmentDef(
            "Greater Body Rune", "armour", "+75 to maximum Life", {"flat_life": 75.0}
        ),
    }
)
_ORIG_V2P = v2_mod._parse_single_line_into_effects
_ORIG_V3P = v3items._v3_parse_line


def _v4_parse_extra(line, is_weapon, is_armour, loc, glob):
    s = line.strip()
    if m := re.fullmatch(r"(\d+)% of Physical Damage taken as Fire Damage", s):
        glob["phys_taken_as_fire"] = glob.get("phys_taken_as_fire", 0.0) + float(m.group(1))
        return True
    if is_armour and (m := re.fullmatch(r"\+(\d+) to maximum Energy Shield", s)):
        loc["es_flat"] = loc.get("es_flat", 0.0) + float(m.group(1))
        return True
    if "reduced Ignite Duration" in s:
        return True
    if m := re.fullmatch(r"(\d+)% increased Life Recovery rate", s, re.IGNORECASE):
        glob["inc_life_recovery_rate"] = glob.get("inc_life_recovery_rate", 0.0) + float(m.group(1))
        return True
    if (m := re.fullmatch(r"(\d+)% chance to inflict Bleeding on Hit", s, re.IGNORECASE)) or (
        m := re.fullmatch(r"Attacks have (\d+)% chance to cause Bleeding", s, re.IGNORECASE)
    ):
        glob["bleed_chance"] = glob.get("bleed_chance", 0.0) + float(m.group(1))
        return True
    return False


def _v4_v2p(line, is_weapon, is_armour, loc, glob):
    if _v4_parse_extra(line, is_weapon, is_armour, loc, glob):
        return
    _ORIG_V2P(line, is_weapon, is_armour, loc, glob)


def _v4_v3p(line, is_weapon, is_armour, loc, glob):
    if _v4_parse_extra(line, is_weapon, is_armour, loc, glob):
        return
    _ORIG_V3P(line, is_weapon, is_armour, loc, glob)


v2_mod._parse_single_line_into_effects = _v4_v2p
v3items._v3_parse_line = _v4_v3p


def exact_phys_max_hit_v4(pool: float, armour: float, phys_as_fire_pct: float, fire_res_pct: float) -> float:
    f = max(0.0, min(1.0, phys_as_fire_pct / 100.0))
    fr = max(-1.0, min(0.90, fire_res_pct / 100.0))
    if f <= 1e-9:
        if armour <= 0.0:
            return pool
        return 0.5 * (pool + math.sqrt(pool * pool + 0.4 * armour * pool))
    lo, hi = pool, pool * 12.0
    for _ in range(45):
        mid = 0.5 * (lo + hi)
        p_rem = (1.0 - f) * mid
        ar_dr = 0.0 if (armour <= 0.0 or p_rem <= 0.0) else min(0.90, armour / (armour + 10.0 * p_rem))
        dmg = f * mid * (1.0 - fr) + p_rem * (1.0 - ar_dr)
        if dmg < pool:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def exact_ele_max_hit_v4(pool: float, armour: float, ele_res_pct: float, armour_applies_ele_pct: float = 0.0) -> float:
    """Exact PoE2 1.0 Elemental Max Hit (including Rakiata's Lesson: 15% of Armour applies to Ele Damage after resistance)."""
    er = max(-1.0, min(0.90, ele_res_pct / 100.0))
    eff_ar = armour * max(0.0, armour_applies_ele_pct / 100.0)
    if eff_ar <= 1e-9:
        return pool / max(0.10, 1.0 - er)
    lo, hi = pool, pool * 15.0
    for _ in range(45):
        mid = 0.5 * (lo + hi)
        post_res = mid * (1.0 - er)
        ar_dr = min(0.90, eff_ar / (eff_ar + 10.0 * post_res)) if post_res > 0.0 else 0.0
        dmg = post_res * (1.0 - ar_dr)
        if dmg < pool:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


MAA_WS2_DEAFENING_6 = ["9528", "28564", "38053", "38707", "47263", "58295"]
MAA_WS1_DEAFENING_6 = MAA_WS2_DEAFENING_6  # backward-compat alias


# ---------------------------------------------------------------------------
# Verbatim PoE2DB Level Table Parsers (Strike + Sand + Blood + Sandblast + Seething Metal)
# ---------------------------------------------------------------------------


def parse_worldcutter_full() -> dict[int, dict[str, float]]:
    lines = [l.strip() for l in (DUEL_DIR / "Worldcutter.txt").read_text().splitlines() if l.strip()]
    idx = next(i for i, l in enumerate(lines) if l.startswith("Level Effect"))
    tbl: dict[int, dict[str, float]] = {}
    i = idx + 10
    while i + 5 < len(lines):
        if not lines[i].isdigit():
            i += 1
            continue
        lv = int(lines[i])
        if lv < 11 or lv > 40:
            break
        if (
            i + 8 < len(lines)
            and lines[i + 4].replace(".", "", 1).isdigit()
            and lines[i + 5].endswith("%")
            and lines[i + 7].endswith("%")
        ):
            tbl[lv] = {
                "mana": float(lines[i + 4]),
                "strike_pct": float(lines[i + 5].rstrip("%")),
                "sand_pct": float(lines[i + 7].rstrip("%")),
            }
            i += 9
        elif lines[i + 1].replace(".", "", 1).isdigit() and lines[i + 2].endswith("%") and lines[i + 4].endswith("%"):
            tbl[lv] = {
                "mana": float(lines[i + 1]),
                "strike_pct": float(lines[i + 2].rstrip("%")),
                "sand_pct": float(lines[i + 4].rstrip("%")),
            }
            i += 6
        else:
            break
    assert 20 in tbl and 30 in tbl, f"WC parse fail: {sorted(tbl)}"
    return tbl


def parse_cyclone_full() -> dict[int, dict[str, float]]:
    lines = [l.strip() for l in (DUEL_DIR / "Cyclone.txt").read_text().splitlines() if l.strip()]
    idx = next(i for i, l in enumerate(lines) if l.startswith("Level Effect"))
    tbl: dict[int, dict[str, float]] = {}
    i = idx + 10
    while i + 5 < len(lines):
        if not lines[i].isdigit():
            i += 1
            continue
        lv = int(lines[i])
        if lv < 7 or lv > 40:
            break
        if (
            i + 8 < len(lines)
            and lines[i + 4].replace(".", "", 1).isdigit()
            and lines[i + 5].endswith("%")
            and lines[i + 8].endswith("%")
        ):
            tbl[lv] = {
                "mana": float(lines[i + 4]),
                "cyc_pct": float(lines[i + 5].rstrip("%")),
                "sand_pct": float(lines[i + 7].rstrip("%")),
                "blood_pct": float(lines[i + 8].rstrip("%")),
            }
            i += 9
        elif lines[i + 1].replace(".", "", 1).isdigit() and lines[i + 2].endswith("%") and lines[i + 5].endswith("%"):
            tbl[lv] = {
                "mana": float(lines[i + 1]),
                "cyc_pct": float(lines[i + 2].rstrip("%")),
                "sand_pct": float(lines[i + 4].rstrip("%")),
                "blood_pct": float(lines[i + 5].rstrip("%")),
            }
            i += 6
        else:
            break
    assert 20 in tbl and 30 in tbl, f"Cyc parse fail: {sorted(tbl)}"
    return tbl


def parse_sandblast_table() -> dict[int, dict[str, float]]:
    lines = [l.strip() for l in (DUEL_DIR / "Sandblast.txt").read_text().splitlines() if l.strip()]
    idx = next(i for i, l in enumerate(lines) if l.startswith("Level Effect"))
    tbl: dict[int, dict[str, float]] = {}
    i = idx + 7
    while i + 2 < len(lines):
        if not lines[i].isdigit():
            i += 1
            continue
        lv = int(lines[i])
        if lv < 13 or lv > 40:
            break
        if lines[i + 1].replace(".", "", 1).isdigit() and lines[i + 2].endswith("%"):
            tbl[lv] = {"mana": float(lines[i + 1]), "disk_pct": float(lines[i + 2].rstrip("%"))}
            i += 3
        elif i + 5 < len(lines) and lines[i + 4].replace(".", "", 1).isdigit() and lines[i + 5].endswith("%"):
            tbl[lv] = {"mana": float(lines[i + 4]), "disk_pct": float(lines[i + 5].rstrip("%"))}
            i += 6
        else:
            break
    assert 20 in tbl and 30 in tbl, f"Sandblast parse fail: {sorted(tbl)}"
    return tbl


def parse_seething_metal_table() -> dict[int, dict[str, float]]:
    lines = [l.strip() for l in (DUEL_DIR / "Seething_Metal.txt").read_text().splitlines() if l.strip()]
    idx = next(i for i, l in enumerate(lines) if l.startswith("Level Effect"))
    tbl: dict[int, dict[str, float]] = {}
    i = idx + 12
    while i + 3 < len(lines):
        if not lines[i].isdigit():
            i += 1
            continue
        lv = int(lines[i])
        if lv < 4 or lv > 40:
            break
        if lines[i + 1].endswith("%") and lines[i + 2].isdigit():
            tbl[lv] = {"proj_pct": float(lines[i + 1].rstrip("%")), "max_swords": int(lines[i + 2])}
            i += 4
        elif i + 6 < len(lines) and lines[i + 4].endswith("%") and lines[i + 5].isdigit():
            tbl[lv] = {"proj_pct": float(lines[i + 4].rstrip("%")), "max_swords": int(lines[i + 5])}
            i += 7
        else:
            break
    assert 20 in tbl and 30 in tbl, f"Seething Metal parse fail: {sorted(tbl)}"
    return tbl


def parse_sand_scour_mana() -> dict[int, float]:
    lines = [l.strip() for l in (DUEL_DIR / "Sand_Scour.txt").read_text().splitlines() if l.strip()]
    idx = next(i for i, l in enumerate(lines) if l.startswith("Level Effect"))
    tbl: dict[int, float] = {}
    i = idx + 9
    while i + 4 < len(lines):
        if not lines[i].isdigit():
            i += 1
            continue
        lv = int(lines[i])
        if lv < 1 or lv > 40:
            break
        if lines[i + 1].replace(".", "", 1).isdigit() and lines[i + 2].endswith("%"):
            tbl[lv] = float(lines[i + 1])
            i += 5
        elif i + 7 < len(lines) and lines[i + 4].replace(".", "", 1).isdigit() and lines[i + 5].endswith("%"):
            tbl[lv] = float(lines[i + 4])
            i += 8
        else:
            break
    assert 1 in tbl and 7 in tbl and 8 in tbl and 20 in tbl and 27 in tbl, f"Sand Scour parse fail: {sorted(tbl)}"
    return tbl


def parse_sand_scour_tables() -> tuple[dict[int, float], dict[int, float]]:
    lines = [l.strip() for l in (DUEL_DIR / "Sand_Scour.txt").read_text().splitlines() if l.strip()]
    idx = next(i for i, l in enumerate(lines) if l.startswith("Level Effect"))
    strike_tbl: dict[int, float] = {}
    disk_tbl: dict[int, float] = {}
    i = idx + 9
    while i + 4 < len(lines):
        if not lines[i].isdigit():
            i += 1
            continue
        lv = int(lines[i])
        if lv < 1 or lv > 40:
            break
        if lines[i + 1].replace(".", "", 1).isdigit() and lines[i + 2].endswith("%"):
            strike_tbl[lv] = float(lines[i + 3].rstrip("%"))
            disk_tbl[lv] = float(lines[i + 4].rstrip("%"))
            i += 5
        elif i + 7 < len(lines) and lines[i + 4].replace(".", "", 1).isdigit() and lines[i + 5].endswith("%"):
            strike_tbl[lv] = float(lines[i + 6].rstrip("%"))
            disk_tbl[lv] = float(lines[i + 7].rstrip("%"))
            i += 8
        else:
            break
    assert 1 in strike_tbl and 20 in strike_tbl and 27 in strike_tbl, f"Sand Scour parse fail: {sorted(strike_tbl)}"
    assert 1 in disk_tbl and 20 in disk_tbl and 27 in disk_tbl, f"Sand Scour disk parse fail: {sorted(disk_tbl)}"
    return strike_tbl, disk_tbl


def parse_bloodied_blade_tables() -> tuple[dict[int, float], dict[int, float], dict[int, float]]:
    lines = [l.strip() for l in (DUEL_DIR / "Bloodied_Blade.txt").read_text().splitlines() if l.strip()]
    idx = next(i for i, l in enumerate(lines) if l.startswith("Level Effect"))
    mana_tbl: dict[int, float] = {}
    strike_tbl: dict[int, float] = {}
    expl_tbl: dict[int, float] = {}
    i = idx + 13
    while i + 5 < len(lines):
        if not lines[i].isdigit():
            i += 1
            continue
        lv = int(lines[i])
        if lv < 1 or lv > 40:
            break
        if lines[i + 1].replace(".", "", 1).isdigit() and lines[i + 2].endswith("%"):
            mana_tbl[lv] = float(lines[i + 1])
            strike_tbl[lv] = float(lines[i + 3].rstrip("%"))
            expl_tbl[lv] = float(lines[i + 4].rstrip("%"))
            j = i + 5
            while j < len(lines) and not (lines[j].isdigit() and int(lines[j]) == lv + 1):
                j += 1
            i = j
        elif i + 7 < len(lines) and lines[i + 4].replace(".", "", 1).isdigit() and lines[i + 5].endswith("%"):
            mana_tbl[lv] = float(lines[i + 4])
            strike_tbl[lv] = float(lines[i + 6].rstrip("%"))
            expl_tbl[lv] = float(lines[i + 7].rstrip("%"))
            j = i + 8
            while j < len(lines) and not (lines[j].isdigit() and int(lines[j]) == lv + 1):
                j += 1
            i = j
        else:
            break
    assert 1 in mana_tbl and 7 in mana_tbl and 8 in mana_tbl and 20 in mana_tbl and 27 in mana_tbl, (
        f"Bloodied Blade parse fail: {sorted(mana_tbl)}"
    )
    assert 1 in strike_tbl and 20 in strike_tbl and 27 in strike_tbl, (
        f"Bloodied Blade strike parse fail: {sorted(strike_tbl)}"
    )
    assert 1 in expl_tbl and 20 in expl_tbl and 27 in expl_tbl, f"Bloodied Blade expl parse fail: {sorted(expl_tbl)}"
    return mana_tbl, strike_tbl, expl_tbl


def parse_gladiators_prowess_mana() -> dict[int, float]:
    lines = [l.strip() for l in (DUEL_DIR / "Gladiators_Prowess.txt").read_text().splitlines() if l.strip()]
    idx = next(i for i, l in enumerate(lines) if l.startswith("Level Effect"))
    tbl: dict[int, float] = {}
    i = idx + 10
    while i + 4 < len(lines):
        if not lines[i].isdigit():
            i += 1
            continue
        lv = int(lines[i])
        if lv < 9 or lv > 40:
            break
        if lines[i + 1].replace(".", "", 1).isdigit() and lines[i + 2].endswith("%"):
            tbl[lv] = float(lines[i + 1])
            i += 6
        elif i + 7 < len(lines) and lines[i + 4].replace(".", "", 1).isdigit() and lines[i + 5].endswith("%"):
            tbl[lv] = float(lines[i + 4])
            i += 9
        else:
            break
    assert 20 in tbl and 28 in tbl and 30 in tbl, f"Gladiator's Prowess parse fail: {sorted(tbl)}"
    return tbl


WC_FULL = parse_worldcutter_full()
CYC_FULL = parse_cyclone_full()
SANDBLAST_TBL = parse_sandblast_table()
SEETHING_TBL = parse_seething_metal_table()
SAND_SCOUR_MANA = parse_sand_scour_mana()
SAND_SCOUR_ATK_PCT, SAND_SCOUR_DISK_PCT = parse_sand_scour_tables()
BLOODIED_BLADE_MANA, BLOODIED_BLADE_STRIKE_PCT, BLOODIED_BLADE_EXPL_PCT = parse_bloodied_blade_tables()
GLADIATORS_PROWESS_MANA = parse_gladiators_prowess_mana()
ICRY_TBL = v2sim.ICRY_TBL


# ---------------------------------------------------------------------------
# Extended Passive Parser (adds Cold, EV, ES, Spirit of Daresso, Frostwalker, Flamewalker, etc.)
# ---------------------------------------------------------------------------


def parse_v3_passive_stats(
    node_ids: Sequence[str],
    eff_nodes: dict[str, dict],
    anoint_node: str | None = None,
    hulking_form: bool = False,
    is_dw: bool = False,
) -> tuple[dict[str, float], list[str]]:
    st, travel = v2sim.parse_passive_stats(
        list(node_ids), eff_nodes, anoint_node=anoint_node, hulking_form=hulking_form, is_dw=is_dw
    )
    # Add v3 cold/ev/es/stance/echo/frenzy buckets
    extra_keys = [
        "inc_cold",
        "inc_light",
        "inc_es",
        "flat_es",
        "flat_evasion",
        "ev_to_deflect",
        "extra_cold_all",
        "extra_fire_all",
        "extra_light_all",
        "frostwalker",
        "flamewalker",
        "subterfuge_mask",
        "spectral_ward",
        "spirit_of_daresso",
        "champ_theopolis",
        "champ_sarn",
        "sanguine_rite",
        "frenzy_dmg_8s",
        "frenzy_speed_8s",
        "mana_regen_pct",
        "mana_cost_red",
        "warcry_cdr",
    ]
    for k in extra_keys:
        st.setdefault(k, 0.0)

    all_nids = list(node_ids)
    if anoint_node and anoint_node not in all_nids and anoint_node in RAW_NODES:
        all_nids.append(anoint_node)

    for nid in all_nids:
        n = eff_nodes.get(nid, RAW_NODES[nid])
        name = n.get("name", "")
        is_small = (
            not n.get("isNotable")
            and not n.get("isKeystone")
            and not n.get("isJewelSocket")
            and not n.get("ascendancyId")
            and nid != anoint_node
        )
        sm = 1.5 if (hulking_form and is_small) else 1.0

        if name == "Subterfuge Mask":
            st["subterfuge_mask"] = 1.0
        elif name == "Spectral Ward":
            st["spectral_ward"] = 1.0
        elif name == "Spirit of Daresso":
            st["spirit_of_daresso"] = 1.0
        elif name == "Champion of Theopolis":
            st["champ_theopolis"] = 1.0
        elif name == "Champion of Sarn":
            st["champ_sarn"] = 1.0
        elif name == "Sanguine Rite":
            st["sanguine_rite"] = 1.0
        elif name == "Frostwalker":
            st["frostwalker"] = 1.0
        elif name == "Flamewalker":
            st["flamewalker"] = 1.0

        for raw_line in n.get("stats", []):
            for sub in raw_line.splitlines():
                s = v2sim._clean_stat_text(sub)
                sl = s.lower()
                # Note: Warcry Cooldown Recovery Rate is ALREADY parsed by v2sim.parse_passive_stats into st["warcry_cdr"]!
                if "to maximum fire resistance if you have at least 5 red" in sl:
                    st["max_fire_res"] += 2.0
                elif m := re.fullmatch(r"(\d+)% increased Cold Damage", s, re.IGNORECASE):
                    st["inc_cold"] += float(m.group(1)) * sm
                elif (not is_dw) and (
                    m := re.fullmatch(
                        r"(\d+)% increased Area of Effect while wielding a Two Handed Melee Weapon", s, re.IGNORECASE
                    )
                ):
                    st["inc_aoe"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+)% increased Lightning Damage", s, re.IGNORECASE):
                    st["inc_light"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+)% increased maximum Energy Shield", s, re.IGNORECASE):
                    st["inc_es"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+)% increased Evasion and Energy Shield", s, re.IGNORECASE):
                    st["inc_evasion"] += float(m.group(1)) * sm
                    st["inc_es"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+)% increased Evasion Rating", s, re.IGNORECASE):
                    st["inc_evasion"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+)% reduced Evasion Rating", s, re.IGNORECASE):
                    st["inc_evasion"] -= float(m.group(1)) * sm
                elif (m := re.fullmatch(r"(\d+)% reduced maximum Energy Shield", s, re.IGNORECASE)) or (
                    m := re.fullmatch(r"(\d+)% reduced Armour, Evasion and Energy Shield", s, re.IGNORECASE)
                ):
                    st["inc_es"] -= float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+)% increased Global Armour, Evasion and Energy Shield", s, re.IGNORECASE):
                    v = float(m.group(1)) * sm
                    st["inc_armour"] += v
                    st["inc_evasion"] += v
                    st["inc_es"] += v
                elif m := re.fullmatch(r"Gain Deflection Rating equal to (\d+)% of Evasion Rating", s, re.IGNORECASE):
                    st["ev_to_deflect"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+)% increased Mana Regeneration Rate", s, re.IGNORECASE):
                    st["mana_regen_pct"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+)% reduced Mana Cost of Skills", s, re.IGNORECASE):
                    st["mana_cost_red"] += float(m.group(1)) * sm
                elif m := re.fullmatch(
                    r"(\d+)% increased Damage if you've consumed a Frenzy Charge in the past 8 seconds",
                    s,
                    re.IGNORECASE,
                ):
                    st["frenzy_dmg_8s"] += float(m.group(1))
                elif m := re.fullmatch(
                    r"(\d+)% increased Skill Speed if you've consumed a Frenzy Charge in the past 8 seconds",
                    s,
                    re.IGNORECASE,
                ):
                    st["frenzy_speed_8s"] += float(m.group(1))
                elif m := re.fullmatch(
                    r"(\d+)% increased Damage if you've dealt a Critical Hit in the past 8 seconds", s, re.IGNORECASE
                ):
                    st["inc_generic_dmg"] += float(m.group(1))
                elif m := re.fullmatch(r"(\d+)% reduced Movement Speed", s, re.IGNORECASE):
                    st["inc_ms"] -= float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+)% reduced Accuracy Rating", s, re.IGNORECASE):
                    st["inc_acc"] -= float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+)% increased Cost Efficiency of Attacks", s, re.IGNORECASE):
                    st["cost_efficiency"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+)% increased Damage with One Handed Weapons", s, re.IGNORECASE):
                    if is_dw:
                        st["inc_attack"] += float(m.group(1)) * sm
    return st, travel


# ---------------------------------------------------------------------------
# Candidate Blueprints (10 Cross-Class Flashy / Comfortable / High-DPS Sword Builds!)
# ---------------------------------------------------------------------------


@dataclass
class V3Blueprint:
    key: str
    short_name: str
    title: str
    class_name: str
    asc_name: str
    asc_id: str
    asc_start: str
    asc_nodes: list[str]
    asc_choices: dict[str, str]
    archetype: str  # "worldcutter" or "cyclone"
    weapon_mode: str  # "agnar", "oro", "crit_2h", "crit_dw"
    armor_mode: str  # "ev_es" or "armour_bp"
    use_hinekora: bool
    heralds: list[
        str
    ]  # ["Herald of Ice"], ["Herald of Blood"], ["Herald of Ash"], ["Herald of Ice", "Herald of Blood"]
    use_seething_metal: bool
    use_sandblast: bool
    use_icry: bool
    stance_mode: str  # "sand_wc_blood_cyc", "blood_sand_dw", "ice_sand_wc"
    boss_lockdown: str
    flashy_effects: list[str]
    flashy_score: float  # 1-10 transparent count of distinct on-screen visual effects!
    anoint_node: str
    anoint_name: str
    extra_passive_pts: int = 0
    # Ascendancy flags
    invoker_blizzard: bool = False
    invoker_sunder: bool = False
    invoker_ee: bool = False
    invoker_grace: bool = False
    invoker_protect: bool = False
    invoker_unbound: bool = False
    invoker_thunder: bool = False
    hulking_form: bool = False
    stone_skin: bool = False
    asc_more_life: float = 0.0
    asc_flat_life: float = 0.0
    karui_phys_pct: float = 0.0
    use_malice_impale: bool = False
    use_her_decl: bool = False
    v7_maa_supports: bool = False
    boss_all_ws2: bool = False
    cc2_dist_m: float = 1.25
    chase_use_atalui: bool = False
    karui_lesson: str = "kaom"  # "kaom" (+30% global AR/EV/ES) | "rakiata" (15% Armour applies to Ele) | "none"
    vaal_fire_leech: bool = False
    lucky_phys: bool = False
    weapon_attr_red_pct: float = 0.0
    tactician_solid_plan: bool = False
    tactician_suppress_pin: bool = False
    tactician_200_ar: bool = False
    tactician_deflect: bool = False
    pathfinder_ms_pen_red: float = 0.0
    pathfinder_warrior_start: bool = False
    pathfinder_traveller_wisdom: bool = False
    amazon_crit_strike: bool = False
    amazon_mystic_harvest: bool = False
    amazon_predatory: bool = False
    warbringer_0cd_cry: bool = False
    warbringer_imploding: bool = False
    oracle_inevitable: bool = False
    bleed_chance_pct: float = 0.0


def get_v3_blueprints() -> list[V3Blueprint]:
    return [
        # 1. INVOKER AGNAR ICE-CYCLONE + SANDSTORM WORLDCUTTER (Freeze Lockdown + Elemental Expression + Herald of Ice + Fangs of Agnar!)
        V3Blueprint(
            key="invoker_agnar_ice_sword",
            short_name="Invoker Sword",
            title="Invoker — Agnar Freeze-Lock Ice-Cyclone, Elemental Expression & Sandstorm Worldcutter",
            class_name="Monk",
            asc_name="Invoker",
            asc_id="Monk2",
            asc_start="9994",
            # 8 exact connected Invoker nodes: Blizzard (Cold+Chilled Ground), Sunder (Ignore Res), Scatter (Elemental Expression), Grace (Spirit), Protect (EV->Armour)!
            # Wait: 4 notables = 8 pts! Choose: Blizzard(2) + Sunder(2) + Scatter/EE(2) + Grace(2) OR Sunder(2)+Scatter(2)+Grace(2)+Protect(2) ->
            # Let's verify exact Monk2 graph! Blizzard -> Sunder is a 4-pt chain; Grace -> Protect is a 4-pt chain; OR Blizzard + Sunder + Scatter(EE) + Grace!
            # We'll pick: Blizzard (Chilled Ground -> +50% Ice Cyclone!) + Sunder (Ignore Boss 75% Ele Res!) + Scatter (Elemental Expression waves!) + Lead me through Grace (200+ Spirit for HoI + Combat Frenzy + Ghost Dance + War Banner!)!
            asc_nodes=["25434", "23587", "44357", "63713", "57181", "52448", "23415", "8143"],
            asc_choices={},
            archetype="worldcutter",
            weapon_mode="agnar",
            armor_mode="ev_es",
            use_hinekora=True,
            heralds=["Herald of Ice"],
            use_seething_metal=False,
            use_sandblast=True,
            use_icry=False,
            stance_mode="ice_sand_wc",
            boss_lockdown="Freeze Lockdown (Agnar +95% Immob -> Freezes bosses solid for Stage 3 Worldcutter!)",
            flashy_effects=[
                "Blue Ice Cyclone (+50% Extra Cold on Chilled Ground + Catalysing Discharge bursts)",
                "Elemental Expression (screen-wide Attack-scaled Ice/Fire/Lightning waves every 0.17s on Crit!)",
                "Herald of Ice (blue shatter explosions across packs)",
                "Sand-Enhanced Worldcutter (8-hit freezing Sandstorm wall of wind)",
                "Fangs of Agnar (0-Mana dual 8m exploding Ice Crystal walls)",
                "Sandblast (4m spinning Sandstorm Disk orbiting you for 13s at 20Q)",
            ],
            flashy_score=10.0,
            anoint_node="6544",
            anoint_name="Burning Strikes",
            invoker_blizzard=True,
            invoker_sunder=True,
            invoker_ee=True,
            invoker_grace=True,
        ),
        # 2. INVOKER AGNAR TANK-EE VARIANT (Sunder + Elemental Expression + Grace + Protect me from Harm -> 75% EV as Armour + Full EE!)
        V3Blueprint(
            key="invoker_agnar_tank_sword",
            short_name="Invoker Tank Sword",
            title="Invoker — Agnar Freeze-Lock Elemental Expression, Protect-Armour & Sandstorm Worldcutter",
            class_name="Monk",
            asc_name="Invoker",
            asc_id="Monk2",
            asc_start="9994",
            asc_nodes=["44357", "63713", "57181", "52448", "23415", "8143", "16100", "65173"],
            asc_choices={},
            archetype="worldcutter",
            weapon_mode="agnar",
            armor_mode="ev_es",
            use_hinekora=True,
            heralds=["Herald of Ice"],
            use_seething_metal=False,
            use_sandblast=True,
            use_icry=False,
            stance_mode="ice_sand_wc",
            boss_lockdown="Freeze Lockdown (Agnar +95% Immob -> Freezes bosses solid!)",
            flashy_effects=[
                "Elemental Expression (screen-wide Attack-scaled Ice/Fire/Lightning waves every 0.17s on Crit!)",
                "Herald of Ice (blue shatter explosions across packs)",
                "Sand-Enhanced Worldcutter (8-hit freezing Sandstorm wall of wind)",
                "Fangs of Agnar (0-Mana dual 8m exploding Ice Crystal walls)",
                "Sandblast (4m 20Q orbiting Sandstorm Disk, 13-26s)",
            ],
            flashy_score=9.6,
            anoint_node="6544",
            anoint_name="Burning Strikes",
            invoker_blizzard=False,
            invoker_sunder=True,
            invoker_ee=True,
            invoker_grace=True,
            invoker_protect=True,
        ),
        # 3. INVOKER DUAL-WIELD ICE + BLOOD CYCLONE (1-Button Spin-to-Win: Ice Cyclone + Blood Waves + EE + HoI + HoB!)
        V3Blueprint(
            key="invoker_dw_ice_blood_cyclone",
            short_name="Invoker DW Sword",
            title="Invoker — Dual-Wield Ice & Blood Cyclone, Elemental Expression, Herald of Ice + Blood",
            class_name="Monk",
            asc_name="Invoker",
            asc_id="Monk2",
            asc_start="9994",
            asc_nodes=["25434", "23587", "44357", "63713", "57181", "52448", "23415", "8143"],
            asc_choices={},
            archetype="cyclone",
            weapon_mode="crit_dw",
            armor_mode="ev_es",
            use_hinekora=True,
            heralds=["Herald of Ice", "Herald of Blood"],
            use_seething_metal=False,
            use_sandblast=True,
            use_icry=False,
            stance_mode="blood_sand_dw",
            boss_lockdown="Pure Mobile Cyclone (Zero 2.67s charge lock + Chill/Freeze slow!)",
            flashy_effects=[
                "Dual-Wield Ice + Blood Cyclone (Chilled Ground +50% Cold + spiraling 2.5m crimson Blood Waves!)",
                "Elemental Expression (constant Ice/Fire/Lightning waves every 0.25s on Crit)",
                "BOTH Herald of Ice (blue shatters) AND Herald of Blood (crimson gore explosions)!",
                "Gladiator's Prowess (Blood explosions + Sand Disks + Master of the Arena)",
                "Sandblast (4m 20Q orbiting Sandstorm Disk extended to 26s)",
            ],
            flashy_score=9.8,
            anoint_node="43370",
            anoint_name="Champion of Sarn",
            invoker_blizzard=True,
            invoker_sunder=True,
            invoker_ee=True,
            invoker_grace=True,
        ),
        # 4. MASTER AT ARMS CRIT BLOOD & SAND WORLDCUTTER + CYCLONE + HERALD OF BLOOD + SEETHING METAL!
        V3Blueprint(
            key="master_at_arms_blood_sand_sword",
            short_name="Master at Arms Sword",
            title="Master at Arms — Crit Blood & Sand Worldcutter, Blood-Wave Cyclone, Herald of Blood & Seething Metal",
            class_name="Duelist",
            asc_name="Master at Arms",
            asc_id="Duelist1",
            asc_start="62386",
            asc_nodes=[
                "34463",
                "50042",
                "13437",
                "8478",
                "32805",
                "45394",
                "30726",
                "1276",
                "57008",
                "27144",
                "34566",
                "49874",
            ],
            asc_choices={
                "Manifold Master (50042)": "Weapon-Locked Set I: Ruin (32805: +1 Glory/kill + +1 Warcry Empowerment) + 6 Set I clear/warcry passives; Set II: Conviction (13437: Lucky Phys) + 6 Set II bossing passives",
                "Formative Years (30726)": "Blood of the Arena (49529) — Physical Hits cause Blood Loss + Leech",
                "Defensive Styles (57008)": "Deflect First Hit Every 4s -> Frenzy Charge (25284)",
                "Traditions of Combat (34566)": "Karui Artefacts (49874) — +200 Life + 15% Life Cost as Added Phys",
            },
            archetype="worldcutter",
            weapon_mode="crit_2h",
            armor_mode="armour_bp",
            use_hinekora=True,
            heralds=["Herald of Blood"],
            use_seething_metal=False,
            use_sandblast=True,
            use_icry=True,
            stance_mode="sand_wc_blood_cyc",
            boss_lockdown="Heavy Stun (Sand Scour Crushing Blow) + Automatic Periodic Deflect",
            flashy_effects=[
                "Blood-Enhanced Cyclone (giant 3.9m AoE + spiraling 2.5m crimson Blood Waves!)",
                "Herald of Blood (crimson gore pack explosions from Blood of the Arena + Bleed)",
                "Sand-Enhanced Worldcutter (8-hit Sandstorm wall of wind + Infernal Cry & Burning Strikes Extra Fire!)",
                "Sandblast (4m spinning Sandstorm Disk orbiting you for 13s at 20Q)",
                "War Banner + Berserk (+69% Rage Effect, Lucky Physical Hits via Conviction!)",
            ],
            flashy_score=9.2,
            anoint_node="6544",
            anoint_name="Burning Strikes",
            extra_passive_pts=1,
            asc_flat_life=200.0,
            karui_phys_pct=15.0,
            lucky_phys=True,
            weapon_attr_red_pct=20.0,
        ),
        # 4b. MASTER AT ARMS PURE DUAL-WIELD CYCLONE (GLADIATOR'S PROWESS BLOOD + SAND + CONVICTION LUCKY PHYS!)
        V3Blueprint(
            key="master_at_arms_dw_cyclone_conviction",
            short_name="Master at Arms DW Cyclone",
            title="Master at Arms — Pure Dual-Wield Gladiator's Prowess Blood & Sand Cyclone (Conviction Lucky Phys + Karui Blood Price)",
            class_name="Duelist",
            asc_name="Master at Arms",
            asc_id="Duelist1",
            asc_start="62386",
            asc_nodes=["34463", "50042", "13437", "8478", "45394", "30726", "1276", "57008", "27144", "34566", "49874"],
            asc_choices={
                "Manifold Master (50042)": "Weapon Mastery: Conviction (13437) on Weapon Set II (Lucky Phys Hits!) + 6 Weapon Set II passives",
                "Formative Years (30726)": "Blood of the Arena (49529)",
                "Defensive Styles (57008)": "Deflect First Hit Every 4s + Frenzy Charge (25284)",
                "Traditions of Combat (34566)": "Karui Artefacts (49874) — +200 Life + 15% of Life Cost as Added Phys",
            },
            archetype="cyclone",
            weapon_mode="crit_dw",
            armor_mode="armour_bp",
            use_hinekora=True,
            heralds=["Herald of Blood"],
            use_seething_metal=False,
            use_sandblast=True,
            use_icry=False,
            stance_mode="blood_sand_dw",
            boss_lockdown="Pure Mobile Spin-to-Win (zero Worldcutter charge lock!) + Automatic Periodic Deflect every 4s!",
            flashy_effects=[
                "Gladiator's Prowess (1-button gore explosions + Sand Disks + BOTH Blood & Sand Stance every 6s!)",
                "Dual-Stance Cyclone (spiraling 2.5m crimson Blood Waves + expanding golden Sand Disks simultaneously!)",
                "Herald of Blood (crimson gore explosions across packs)",
                "Sandblast (3m orbiting Sandstorm Disk extended to 20s by Sand Disks!)",
                "War Banner + Berserk (+69% Rage Effect, Lucky Physical Hits via Conviction!)",
            ],
            flashy_score=9.3,
            anoint_node="43370",
            anoint_name="Champion of Sarn",
            extra_passive_pts=1,
            asc_flat_life=200.0,
            karui_phys_pct=15.0,
            lucky_phys=True,
            weapon_attr_red_pct=20.0,
        ),
        # 4c. MASTER AT ARMS PURE DUAL-WIELD CYCLONE (PINPOINT: 20% LESS CYCLONE MS PENALTY + 20% CDR!)
        V3Blueprint(
            key="master_at_arms_dw_cyclone_pinpoint",
            short_name="Master at Arms Fast DW Cyclone",
            title="Master at Arms — Fast-Spin Dual-Wield Gladiator's Prowess Blood & Sand Cyclone (Pinpoint -20% MS Penalty)",
            class_name="Duelist",
            asc_name="Master at Arms",
            asc_id="Duelist1",
            asc_start="62386",
            asc_nodes=["34463", "50042", "49122", "45394", "30726", "1276", "57008", "27144", "34566", "49874"],
            asc_choices={
                "Manifold Master (50042)": "Weapon Mastery: Pinpoint (49122) on Weapon Set II (20% less MS penalty while spinning + 20% CDR!) + 6 WS2 passives",
                "Formative Years (30726)": "Blood of the Arena (49529)",
                "Defensive Styles (57008)": "Deflect First Hit Every 4s + Frenzy Charge (25284)",
                "Traditions of Combat (34566)": "Karui Artefacts (49874) — +200 Life + 15% of Life Cost as Added Phys",
            },
            archetype="cyclone",
            weapon_mode="crit_dw",
            armor_mode="armour_bp",
            use_hinekora=True,
            heralds=["Herald of Blood"],
            use_seething_metal=False,
            use_sandblast=True,
            use_icry=False,
            stance_mode="blood_sand_dw",
            boss_lockdown="Fast Mobile Spin-to-Win (20% less Cyclone MS penalty, zero charge lock!) + Auto Periodic Deflect!",
            flashy_effects=[
                "Gladiator's Prowess (1-button gore explosions + Sand Disks + BOTH Blood & Sand Stance every 6s!)",
                "Fast Dual-Stance Cyclone (spiraling 2.5m Blood Waves + expanding Sand Disks with 20% less spin slow!)",
                "Herald of Blood (crimson gore explosions across packs)",
                "Sandblast (3m orbiting Sandstorm Disk extended to 20s by Sand Disks!)",
            ],
            flashy_score=9.3,
            anoint_node="43370",
            anoint_name="Champion of Sarn",
            extra_passive_pts=1,
            asc_flat_life=200.0,
            karui_phys_pct=15.0,
            lucky_phys=False,
            weapon_attr_red_pct=20.0,
            pathfinder_ms_pen_red=20.0,
        ),
        # 5. MASTER AT ARMS ORO'S SACRIFICE VAAL-FIRE INFINITE FRENZY!
        V3Blueprint(
            key="master_at_arms_oro_fire_sword",
            short_name="Master at Arms Fire Sword",
            title="Master at Arms — Oro's Sacrifice Infinite-Frenzy Fire-Cyclone, Infernal Step & Sandstorm Worldcutter",
            class_name="Duelist",
            asc_name="Master at Arms",
            asc_id="Duelist1",
            asc_start="62386",
            asc_nodes=["34463", "50042", "13437", "8478", "45394", "30726", "1276", "57008", "27144", "34566", "1718"],
            asc_choices={
                "Manifold Master (50042)": "Weapon Mastery: Conviction (13437) on Weapon Set II + 6 Weapon Set II passives",
                "Formative Years (30726)": "Blood of the Arena (49529)",
                "Defensive Styles (57008)": "Deflect First Hit Every 4s + Frenzy Charge (25284)",
                "Traditions of Combat (34566)": "Vaal Artefacts (1718) — Fire Life Leech + 30% reduced Weapon Attr Reqs",
            },
            archetype="worldcutter",
            weapon_mode="oro",
            armor_mode="armour_bp",
            use_hinekora=True,
            heralds=["Herald of Ash"],
            use_seething_metal=False,
            use_sandblast=True,
            use_icry=True,
            stance_mode="sand_wc_blood_cyc",
            boss_lockdown="Heavy Stun (Sand Scour Crushing Blow) + Automatic Periodic Deflect",
            flashy_effects=[
                "Infernal Step (11-hit fiery Flicker-Strike teleport stacking 3 Sacrificial Flame -> 1 Frenzy/s!)",
                "Fire Cyclone (+50% Extra Fire + Herald of Ash overkill fire explosions)",
                "100% Permanent Sand-Enhanced Worldcutter (8-hit fiery Sandstorm + Rakiata's inverted -75% Fire Res!)",
                "Sandblast (4m 20Q orbiting Sandstorm Disk, 13-26s)",
            ],
            flashy_score=9.0,
            anoint_node="6544",
            anoint_name="Burning Strikes",
            extra_passive_pts=1,
            vaal_fire_leech=True,
            weapon_attr_red_pct=50.0,
        ),
        # 6. TITAN CRIT BLOOD & SAND HEAVY-STUN LOCKDOWN + GIANT AOE!
        V3Blueprint(
            key="titan_blood_sand_crit_sword",
            short_name="Titan Sword",
            title="Titan — Heavy-Stun Lockdown Crit Blood & Sand Worldcutter, Giant-AoE Cyclone & Herald of Blood",
            class_name="Warrior",
            asc_name="Titan",
            asc_id="Warrior1",
            asc_start="32534",
            asc_nodes=["19424", "60634", "27418", "30115", "29323", "24807", "51690", "12000"],
            asc_choices={},
            archetype="worldcutter",
            weapon_mode="crit_2h",
            armor_mode="armour_bp",
            use_hinekora=True,
            heralds=["Herald of Blood"],
            use_seething_metal=False,
            use_sandblast=True,
            use_icry=True,
            stance_mode="sand_wc_blood_cyc",
            boss_lockdown="Heavy Stun Lockdown (Crushing Impacts + Sand Scour Crushing Blow -> safe Stage 3 Worldcutter!)",
            flashy_effects=[
                "Giant Hulking-Form Blood-Enhanced Cyclone (huge screen-wide AoE + spiraling 2.5m Blood Waves!)",
                "Herald of Blood (crimson gore pack explosions)",
                "Sand-Enhanced Worldcutter (8-hit Sandstorm wall of wind + Burning Strikes +12% Extra Fire!)",
                "Sandblast (4m 20Q orbiting Sandstorm Disk, 13-26s)",
            ],
            flashy_score=8.5,
            anoint_node="6544",
            anoint_name="Burning Strikes",
            hulking_form=True,
            stone_skin=True,
            asc_more_life=0.15,
        ),
        # 7. TACTICIAN AGNAR DOUBLE-LOCKDOWN (FREEZE + SEETHING METAL PIN + 5-BUFF SPIRIT STACK!)
        V3Blueprint(
            key="tactician_agnar_pin_freeze_sword",
            short_name="Tactician Sword",
            title="Tactician — Agnar Freeze + Seething-Metal Pin Lockdown, 5-Buff Spirit Stack & Sandstorm Worldcutter",
            class_name="Mercenary",
            asc_name="Tactician",
            asc_id="Mercenary1",
            asc_start="36252",
            # Solid Plan(50% Spirit) + Suppressing Fire(40% more Immob) + Right Where We Want Them(Proj Pin -> enemies can't act!) + Polish That Gear!
            asc_nodes=["29162", "15044", "46522", "44746", "4245", "54838", "54892", "44371"],
            asc_choices={},
            archetype="worldcutter",
            weapon_mode="agnar",
            armor_mode="ev_es",
            use_hinekora=True,
            heralds=["Herald of Ice"],
            use_seething_metal=True,
            use_sandblast=True,
            use_icry=False,
            stance_mode="ice_sand_wc",
            boss_lockdown="DOUBLE Lockdown: Agnar Freeze (+168% Immob!) + Seething Metal Projectile Pin (bosses cannot act!)",
            flashy_effects=[
                "Seething Metal (11 orbiting metallic swords that PIN bosses in place!)",
                "Herald of Ice (blue shatter explosions)",
                "Fangs of Agnar (dual 8m exploding Ice Crystal walls)",
                "Sand-Enhanced Worldcutter (8-hit freezing Sandstorm wall of wind)",
                "Sandblast (4m 20Q orbiting Sandstorm Disk, 13-26s)",
            ],
            flashy_score=9.2,
            anoint_node="6544",
            anoint_name="Burning Strikes",
            tactician_solid_plan=True,
            tactician_suppress_pin=True,
            tactician_deflect=True,
        ),
        # 8. PATHFINDER DUAL-WIELD GLADIATOR'S PROWESS BLOOD & SAND CRIT CYCLONE!
        V3Blueprint(
            key="pathfinder_dw_blood_sand_cyclone",
            short_name="Pathfinder Sword",
            title="Pathfinder — +43% MS Dual-Wield Gladiator's Prowess Blood & Sand Crit Cyclone + Herald of Blood",
            class_name="Ranger",
            asc_name="Pathfinder",
            asc_id="Ranger3",
            asc_start="1583",
            asc_nodes=["9798", "24868", "33736", "61991", "12183", "16433", "36676", "46454"],
            asc_choices={"Path Seeker (16433)": "Warrior Starting Point (57253) — 2H/Sword/Melee/Armour wing"},
            archetype="cyclone",
            weapon_mode="crit_dw",
            armor_mode="armour_bp",
            use_hinekora=True,
            heralds=["Herald of Blood"],
            use_seething_metal=False,
            use_sandblast=True,
            use_icry=False,
            stance_mode="blood_sand_dw",
            boss_lockdown="Pure Mobile Cyclone (+43% spinning MS — zero 2.67s charge vulnerability!)",
            flashy_effects=[
                "Gladiator's Prowess (1-button Blood explosions + Sand Disks + BOTH Blood & Sand Stance + Master of the Arena!)",
                "Blood-Enhanced + Sand-Enhanced Cyclone (spiraling 2.5m Blood Waves + expanding Sand Disks at +43% MS!)",
                "Herald of Blood (crimson gore explosions across packs)",
                "Sandblast (3m orbiting Sandstorm Disk extended to 20s by Sand Disks!)",
            ],
            flashy_score=9.0,
            anoint_node="43370",
            anoint_name="Champion of Sarn",
            extra_passive_pts=6,  # +4 from Path of the Warrior (57253) + 2 from Asc small nodes (12183, 36676)!
            pathfinder_ms_pen_red=50.0,
            pathfinder_warrior_start=True,
            pathfinder_traveller_wisdom=True,
        ),
        # 9. AMAZON AGNAR FREEZE-LOCK CRIT-OVERFLOW ICE/SANDSTORM WORLDCUTTER!
        V3Blueprint(
            key="amazon_agnar_ice_sword",
            short_name="Amazon Sword",
            title="Amazon — Agnar Freeze-Lock Crit-Overflow, Open Weakness & Sandstorm Worldcutter",
            class_name="Huntress",
            asc_name="Amazon",
            asc_id="Huntress1",
            asc_start="41736",
            asc_nodes=["46071", "9294", "528", "41008", "2702", "3065", "35033", "55796"],
            asc_choices={},
            archetype="worldcutter",
            weapon_mode="agnar",
            armor_mode="ev_es",
            use_hinekora=True,
            heralds=["Herald of Ice"],
            use_seething_metal=False,
            use_sandblast=True,
            use_icry=False,
            stance_mode="ice_sand_wc",
            boss_lockdown="Freeze Lockdown (Agnar +95% Immob -> Freezes bosses solid!)",
            flashy_effects=[
                "Herald of Ice (blue freeze shatters)",
                "Fangs of Agnar (dual 8m exploding Ice Crystal walls)",
                "Open Weakness (glowing 1.50x weak points on bosses)",
                "Sand-Enhanced Worldcutter (8-hit freezing Sandstorm wall of wind)",
                "Sandblast (4m 20Q orbiting Sandstorm Disk, 13-26s)",
            ],
            flashy_score=8.5,
            anoint_node="6544",
            anoint_name="Burning Strikes",
            amazon_crit_strike=True,
            amazon_mystic_harvest=True,
            amazon_predatory=True,
        ),
        # 10. WARBRINGER 0-CD CRY + NEGATIVE-ARMOUR CRIT BLOOD & SAND WORLDCUTTER + HERALD OF BLOOD!
        V3Blueprint(
            key="warbringer_blood_sand_crit_sword",
            short_name="Warbringer Sword",
            title="Warbringer — 0-CD Cry Corpse Pops, Crit Blood & Sand Worldcutter & Herald of Blood",
            class_name="Warrior",
            asc_name="Warbringer",
            asc_id="Warrior2",
            asc_start="33812",
            asc_nodes=["38769", "58704", "49380", "36659", "1994", "47097", "18585", "6127"],
            asc_choices={},
            archetype="worldcutter",
            weapon_mode="crit_2h",
            armor_mode="armour_bp",
            use_hinekora=True,
            heralds=["Herald of Blood"],
            use_seething_metal=False,
            use_sandblast=True,
            use_icry=True,
            stance_mode="sand_wc_blood_cyc",
            boss_lockdown="Heavy Stun (Sand Scour) + Encase in Jade panic guard",
            flashy_effects=[
                "0-CD Infernal Cry (spam corpse fire explosions!)",
                "Blood-Enhanced Cyclone (spiraling 2.5m crimson Blood Waves)",
                "Herald of Blood (crimson gore explosions)",
                "Sand-Enhanced Worldcutter (8-hit Sandstorm + Imploding Impacts negative Armour!)",
                "Sandblast (4m 20Q orbiting Sandstorm Disk, 13-26s)",
            ],
            flashy_score=8.8,
            anoint_node="6544",
            anoint_name="Burning Strikes",
            warbringer_0cd_cry=True,
            warbringer_imploding=True,
        ),
        # 11. INVOKER CRIT 2H GREATSWORD — ICE + BLOOD + ELEMENTAL EXPRESSION + BOTH HERALDS + SANDSTORM WORLDCUTTER!
        V3Blueprint(
            key="invoker_crit2h_ice_blood_sword",
            short_name="Invoker 2H Ice-Blood Sword",
            title="Invoker — Crit 2H Ice & Blood Cyclone, Elemental Expression, Herald of Ice + Blood & Sandstorm Worldcutter",
            class_name="Monk",
            asc_name="Invoker",
            asc_id="Monk2",
            asc_start="9994",
            asc_nodes=["25434", "23587", "44357", "63713", "57181", "52448", "23415", "8143"],
            asc_choices={},
            archetype="worldcutter",
            weapon_mode="crit_2h",
            armor_mode="ev_es",
            use_hinekora=True,
            heralds=["Herald of Ice", "Herald of Blood"],
            use_seething_metal=False,
            use_sandblast=True,
            use_icry=True,
            stance_mode="sand_wc_blood_cyc",
            boss_lockdown="Freeze (Cold/Ice) + Heavy Stun (Sand Scour Crushing Blow) — double boss lockdown for Stage 3 Worldcutter!",
            flashy_effects=[
                "Blue Ice + Crimson Blood Cyclone (+50% Extra Cold on Chilled Ground + spiraling 2.5m Blood Waves!)",
                "Elemental Expression (296/265/234% of an 887-pDPS 2H Greatsword every 0.17s on Crit!)",
                "BOTH Herald of Ice (blue shatters) AND Herald of Blood (crimson gore explosions)!",
                "Sand-Enhanced Worldcutter (8-hit Sandstorm wall of wind + Infernal Cry & Burning Strikes Extra Fire!)",
                "Sandblast (4m spinning Sandstorm Disk orbiting you for 13s at 20Q)",
            ],
            flashy_score=10.0,
            anoint_node="6544",
            anoint_name="Burning Strikes",
            invoker_blizzard=True,
            invoker_sunder=True,
            invoker_ee=True,
            invoker_grace=True,
        ),
        # 12. INVOKER CRIT 2H TANK-EE (Sunder + EE + Grace + Protect me from Harm 75% EV->Armour + Blood Waves + HoI + HoB!)
        V3Blueprint(
            key="invoker_crit2h_tank_sword",
            short_name="Invoker 2H Tank Sword",
            title="Invoker — Crit 2H Protect-Armour Blood-Wave Cyclone, Elemental Expression, HoI + HoB & Sandstorm Worldcutter",
            class_name="Monk",
            asc_name="Invoker",
            asc_id="Monk2",
            asc_start="9994",
            asc_nodes=["44357", "63713", "57181", "52448", "23415", "8143", "16100", "65173"],
            asc_choices={},
            archetype="worldcutter",
            weapon_mode="crit_2h",
            armor_mode="ev_es",
            use_hinekora=True,
            heralds=["Herald of Ice", "Herald of Blood"],
            use_seething_metal=False,
            use_sandblast=True,
            use_icry=True,
            stance_mode="sand_wc_blood_cyc",
            boss_lockdown="Heavy Stun (Sand Scour Crushing Blow) + Protect me from Harm 75% EV-as-Armour tank!",
            flashy_effects=[
                "Blood-Enhanced Cyclone (spiraling 2.5m crimson Blood Waves)",
                "Elemental Expression (296/265/234% of an 887-pDPS 2H Greatsword every 0.17s on Crit!)",
                "BOTH Herald of Ice (blue shatters) AND Herald of Blood (crimson gore explosions)!",
                "Sand-Enhanced Worldcutter (8-hit Sandstorm wall of wind + Infernal Cry & Burning Strikes Extra Fire!)",
                "Sandblast (4m spinning Sandstorm Disk orbiting you for 13s at 20Q)",
            ],
            flashy_score=9.7,
            anoint_node="6544",
            anoint_name="Burning Strikes",
            invoker_blizzard=False,
            invoker_sunder=True,
            invoker_ee=True,
            invoker_grace=True,
            invoker_protect=True,
        ),
        # 13. INVOKER UNBOUND AVATAR + SOLAR AMULET (+3 MELEE / +63 SPIRIT / +38% CRIT / +38% CDB -> 5 SPIRIT BUFFS + UNBOUND AVATAR +50% MORE ELE!)
        V3Blueprint(
            key="invoker_unbound_ice_blood_sword",
            short_name="Invoker Unbound Sword",
            title="Invoker — Unbound Avatar (+50% More Ele), Solar Amulet (+3 Melee), Ice & Blood Cyclone, EE, HoI + HoB & Sandstorm Worldcutter",
            class_name="Monk",
            asc_name="Invoker",
            asc_id="Monk2",
            asc_start="9994",
            asc_nodes=["25434", "23587", "29133", "64031", "44357", "63713", "57181", "52448"],
            asc_choices={},
            archetype="worldcutter",
            weapon_mode="crit_2h",
            armor_mode="ev_es",
            use_hinekora=False,
            heralds=["Herald of Ice", "Herald of Blood"],
            use_seething_metal=False,
            use_sandblast=True,
            use_icry=True,
            stance_mode="sand_wc_blood_cyc",
            boss_lockdown="Unbound Avatar (ALL Phys+Ele hits Freeze & Shock bosses solid!) + Heavy Stun (Sand Scour Crushing Blow)!",
            flashy_effects=[
                "Unbound Avatar (glowing Elemental Avatar form: +50% MORE Elemental Damage & All Damage Freezes/Shocks/Ignites!)",
                "Blue Ice + Crimson Blood Cyclone (+50% Extra Cold on Chilled Ground + spiraling 2.5m Blood Waves!)",
                "Elemental Expression (0.156s Fire/Lightning/Ice waves scaled off an 887-pDPS 2H Greatsword!)",
                "BOTH Herald of Ice (blue shatters) AND Herald of Blood (crimson gore explosions)!",
                "Sand-Enhanced Worldcutter (Lv33 670%-AD 5.0x Strike + 8-hit Sandstorm + Infernal Cry & Burning Strikes Extra Fire!)",
                "Sandblast (4m 20Q orbiting Sandstorm Disk, 13-26s)",
            ],
            flashy_score=10.0,
            anoint_node="6544",
            anoint_name="Burning Strikes",
            invoker_blizzard=True,
            invoker_sunder=True,
            invoker_ee=True,
            invoker_unbound=True,
        ),
        # 14. INVOKER BLIZZARD + THUNDER + SUNDER + EE + SOLAR AMULET (100% PERMANENT UPTIME, ZERO RAMP, 5 SPIRIT BUFFS!)
        V3Blueprint(
            key="invoker_thunder_blizzard_sword",
            short_name="Invoker Sword",
            title="Invoker — Blizzard & Thunder (100% Uptime), Solar Amulet (+3 Melee), Ice+Blood+Lightning Cyclone, EE, HoI+HoB & Sandstorm Worldcutter",
            class_name="Monk",
            asc_name="Invoker",
            asc_id="Monk2",
            asc_start="9994",
            asc_nodes=["25434", "23587", "17268", "7621", "44357", "63713", "57181", "52448"],
            asc_choices={},
            archetype="worldcutter",
            weapon_mode="crit_2h",
            armor_mode="ev_es",
            use_hinekora=False,
            heralds=["Herald of Ice", "Herald of Blood"],
            use_seething_metal=False,
            use_sandblast=True,
            use_icry=True,
            stance_mode="sand_wc_blood_cyc",
            boss_lockdown="Freeze + Chilled Ground (I am the Blizzard...) + Shocked Ground (I am the Thunder...) + Heavy Stun (Sand Scour)!",
            flashy_effects=[
                "Blue Ice + Crackling Lightning + Crimson Blood Cyclone (+50% Extra Cold + 15% Extra Lightning + spiraling 2.5m Blood Waves!)",
                "Elemental Expression (0.156s Fire/Lightning/Ice waves scaled off an 887-pDPS 2H Greatsword!)",
                "BOTH Herald of Ice (blue shatters) AND Herald of Blood (crimson gore explosions)!",
                "Chilled Ground (on Freeze) + Shocked Ground (25% on Shock -> ~80% Boss Shock uptime!)",
                "Sand-Enhanced Worldcutter (Lv33 670%-AD 5.0x Strike + 8-hit Sandstorm + Infernal Cry & Burning Strikes Extra Fire!)",
                "Sandblast (4m 20Q orbiting Sandstorm Disk, 13-26s)",
            ],
            flashy_score=10.0,
            anoint_node="6544",
            anoint_name="Burning Strikes",
            invoker_blizzard=True,
            invoker_thunder=True,
            invoker_sunder=True,
            invoker_ee=True,
        ),
    ]


# ---------------------------------------------------------------------------
# Verify Monk2 / Duelist1 / Tactician Ascendancy Connectivity Before Running!
# ---------------------------------------------------------------------------


def verify_asc_nodes(bp: V3Blueprint) -> dict[str, float]:
    asc_all = {nid for nid, n in RAW_NODES.items() if n.get("ascendancyId") == bp.asc_id}
    adj: dict[str, set[str]] = {nid: set() for nid in asc_all}
    for nid in asc_all:
        n = RAW_NODES[nid]
        for nb in list(n.get("out", [])) + list(n.get("in", [])):
            ns = str(nb)
            if ns in asc_all:
                adj[nid].add(ns)
                adj[ns].add(nid)
    chosen = set(bp.asc_nodes)
    free_ch = {"13437", "8478", "32805", "49122", "49874", "1718"} if bp.asc_id == "Duelist1" else set()
    paid = [x for x in bp.asc_nodes if x not in free_ch]
    assert len(paid) == 8, f"{bp.key}: expected 8 paid asc nodes, got {len(paid)} ({bp.asc_nodes})"
    seen = {bp.asc_start}
    q = [bp.asc_start]
    while q:
        u = q.pop(0)
        for v in sorted(adj[u], key=int):
            if v in chosen and v not in seen:
                seen.add(v)
                q.append(v)
    assert seen == (chosen | {bp.asc_start}), f"{bp.key}: disconnected asc {(chosen | {bp.asc_start}) - seen}"

    small = {
        "inc_attack": 0.0,
        "inc_armour": 0.0,
        "inc_evasion": 0.0,
        "inc_es": 0.0,
        "inc_cold": 0.0,
        "inc_ele": 0.0,
        "inc_crit": 0.0,
        "inc_crit_dmg": 0.0,
        "inc_skill_speed": 0.0,
        "inc_spirit": 0.0,
        "inc_armour_break": 0.0,
        "inc_acc": 0.0,
        "inc_life_leeched": 0.0,
        "warcry_speed": 0.0,
        "inc_cdr": 0.0,
    }
    for nid in bp.asc_nodes:
        n = RAW_NODES[nid]
        if n.get("isNotable") or nid in free_ch:
            continue
        for raw_l in n.get("stats", []):
            s = v2sim._clean_stat_text(raw_l)
            if m := re.fullmatch(r"(\d+)% increased Attack Damage", s, re.IGNORECASE):
                small["inc_attack"] += float(m.group(1))
            elif m := re.fullmatch(r"(\d+)% increased Armour and Evasion Rating", s, re.IGNORECASE):
                small["inc_armour"] += float(m.group(1))
                small["inc_evasion"] += float(m.group(1))
            elif m := re.fullmatch(r"(\d+)% increased Evasion and Energy Shield", s, re.IGNORECASE):
                small["inc_evasion"] += float(m.group(1))
                small["inc_es"] += float(m.group(1))
            elif m := re.fullmatch(r"(\d+)% increased Evasion Rating", s, re.IGNORECASE):
                small["inc_evasion"] += float(m.group(1))
            elif m := re.fullmatch(r"(\d+)% increased maximum Energy Shield", s, re.IGNORECASE):
                small["inc_es"] += float(m.group(1))
            elif m := re.fullmatch(r"(\d+)% increased Cold Damage", s, re.IGNORECASE):
                small["inc_cold"] += float(m.group(1))
            elif m := re.fullmatch(r"(\d+)% increased Elemental Damage", s, re.IGNORECASE):
                small["inc_ele"] += float(m.group(1))
            elif m := re.fullmatch(r"(\d+)% increased Critical Hit Chance", s, re.IGNORECASE):
                small["inc_crit"] += float(m.group(1))
            elif m := re.fullmatch(r"(\d+)% increased Critical Damage Bonus", s, re.IGNORECASE):
                small["inc_crit_dmg"] += float(m.group(1))
            elif m := re.fullmatch(r"(\d+)% increased Skill Speed", s, re.IGNORECASE):
                small["inc_skill_speed"] += float(m.group(1))
            elif m := re.fullmatch(r"(\d+)% increased Spirit", s, re.IGNORECASE):
                small["inc_spirit"] += float(m.group(1))
            elif m := re.fullmatch(r"Break (\d+)% increased Armour", s, re.IGNORECASE):
                small["inc_armour_break"] += float(m.group(1))
            elif m := re.fullmatch(r"(\d+)% increased Accuracy Rating", s, re.IGNORECASE):
                small["inc_acc"] += float(m.group(1))
            elif m := re.fullmatch(r"(\d+)% increased Amount of Life Leeched", s, re.IGNORECASE):
                small["inc_life_leeched"] += float(m.group(1))
            elif m := re.fullmatch(r"(\d+)% increased Warcry Speed", s, re.IGNORECASE):
                small["warcry_speed"] += float(m.group(1))
            elif m := re.fullmatch(r"(\d+)% increased Cooldown Recovery Rate", s, re.IGNORECASE):
                small["inc_cdr"] += float(m.group(1))
    return small


# ---------------------------------------------------------------------------
# Exact Hit & 60s Combat Simulator (Worldcutter + Cyclone + Sandstorm + Blood Waves + Sandblast + Seething + EE!)
# ---------------------------------------------------------------------------

MAA_WS1_RUIN_6 = ["11916", "14926", "38779", "44836", "47150", "50609"]

# Explicit registry of all MAA Sword dynamic conditional & complex mechanics modeling assumptions.
MAA_CONDITIONAL_ASSUMPTIONS: dict[str, dict[str, object]] = {
    "finality": {
        "node_id": "51867",
        "name": "Finality",
        "verbatim_stats": ["60% increased Damage with [Hit|Hits] against Enemies that are on [LowLife|Low Life]"],
        "low_life_threshold_pct": 35.0,
        "boss_low_life_hp_share_with_blood_price": 35.0 / 90.0,
        "boss_low_life_hp_share_without_blood_price": 35.0 / 100.0,
        "boss_formula": (
            "Two-phase Boss HP bar combined via harmonic-mean TTK DPS: "
            "DPS_eff = 1 / ((high_hp_share / DPS_high) + (low_hp_share / DPS_low)), "
            "with causal phase crossing at boss_eff_hp - 0.35 * 32M in the discrete-event TTK trace."
        ),
        "clear_uptime": 0.0,
        "rationale": (
            "In PoE2 1.0 (Keywords.txt:426), Low Life is <= 35% of Maximum Life. With Blood Price reserving 10% of "
            "enemy Maximum Life (fightable HP 90% -> 0%), enemies spend 35/90 = 38.89% of fightable HP on Low Life "
            "(35.0% without Blood Price). Harmonic mean of phase DPS is exact for fixed-HP-pool TTK "
            "(unlike linear averaging, which overestimates DPS). On 1-shot map clear, enemies start at 90-100% HP "
            "(not Low Life), so clear uptime is strictly 0.0%."
        ),
    },
    "dispatch_foes": {
        "node_id": "58939",
        "name": "Dispatch Foes",
        "verbatim_stats": [
            "50% increased [CriticalDamageBonus|Critical Damage Bonus] against Enemies that are on [LowLife|Low Life]"
        ],
        "low_life_threshold_pct": 35.0,
        "boss_low_life_hp_share_with_blood_price": 35.0 / 90.0,
        "boss_low_life_hp_share_without_blood_price": 35.0 / 100.0,
        "boss_formula": (
            "Evaluated jointly with Finality in the same two-phase Boss HP model (DPS_high on >35% Max Life, "
            "DPS_low on <=35% Max Life with Low-Life Critical Damage Bonus active, combined via harmonic-mean TTK)."
        ),
        "clear_uptime": 0.0,
        "rationale": (
            "Uses identical PoE2 1.0 <=35% Low Life threshold and harmonic-mean TTK aggregation with Blood Price "
            "(35/90) vs without Blood Price (35/100); strictly 0.0% on 1-shot clear hits."
        ),
    },
    "hale_heart": {
        "node_id": "15374",
        "name": "Hale Heart",
        "verbatim_stats": ["15% increased Life Recovery rate"],
        "formula": (
            "life_recovery_rate_mult = 1 + (tree_inc_life_recovery_rate + gear_inc_life_recovery_rate) / 100; "
            "applied multiplicatively to implemented Life Regen and Life Leech recovery rates (strictly excluded "
            "from Mana Regen and Mana Leech). Life Flask recovery rate (life_flask_recovery_rate_mult) is reported "
            "as a diagnostic metric only (not applied in zero-flask boss sustain); Recoup is not modeled."
        ),
        "applied_streams": ["life_regen", "life_leech"],
        "diagnostic_only_streams": ["life_flask"],
        "unmodeled_streams": ["recoup"],
        "rationale": (
            "PoE2 1.0 increased Life Recovery rate scales the per-second rate of Life recovery-over-time streams, "
            "directly boosting Blood Magic sustain (Life Regen and single-instance 40K-capped Life Leech) without "
            "affecting Mana sustain. Boss sustain is audited zero-flask so Life Flask recovery rate is diagnostic-only."
        ),
    },
    "bloodletting": {
        "node_id": "54990",
        "name": "Bloodletting (+ Bleeding Critical Damage Bonus nodes 57227 / 22864 Tainted Strike)",
        "verbatim_stats": [
            "20% increased [Attack] Damage against [Bleeding] Enemies",
            "[Bleeding] you inflict deals damage 10% faster",
            "15%/30% increased [CriticalDamageBonus|Critical Damage Bonus] against [Bleeding] Enemies (57227 / 22864)",
        ],
        "base_bleed_duration_monsters_s": 8.0,
        "duration_formula": "bleed_dur_s = 8.0 * (1 + inc_bleed_dur / 100) / (1 + bleed_faster_pct / 100) [Set II tst scope]",
        "boss_formula": (
            "Causal event-stream rolling Bleed probability tracked strictly from prior Physical Bleed-inflicting hits "
            "within (t - bleed_dur_s, t). Cycle-conditioned Blood activation group (all sharing cycle p_blood): "
            "Bloodied Blade Explosion (bb_expl: conditional prob = hit_chance, Bloodied_Blade.txt:66), Bloodied Blade "
            "Strikes (bb_hit: conditional prob = hit_chance * bleed_chance), and Blood-Enhanced Cyclone Waves "
            "(cyc_wave: conditional prob = 0.65 * hit_chance, 0.65 boss-hit factor, Cyclone.txt:94). Cycle-conditioned "
            "Sand activation group (all sharing cycle p_sand): Sand Scour Disks (ss_disk) and Worldcutter Sandstorm "
            "ticks (wc_sand_emp/wc_sand_un), each with conditional prob = hit_chance * bleed_chance. Independent hits "
            "use explicit gear/tree/support bleed_chance on Physical hits. Each stance-dependent hit's Bleed damage "
            "bonus conditions on its own cycle stance activation (blood_ci=1 or sand_ci=1) so "
            "E[1_stance * dmg(bleed)] = P(stance) * E[dmg(bleed) | stance] is exact, while time-averaged uptimes "
            "remain unconditional. Builds with 0% Bleed chance & no innate Bleed skills (or no Physical damage) "
            "receive strictly 0.0% uptime. Bleeding Attack Damage and Bleeding Critical Damage Bonus are combined via "
            "Bernoulli expectation (1 - p_bleed)*hit(0) + p_bleed*hit(1)."
        ),
        "fast_eval_proxy": (
            "Passive tree optimizer fast_eval estimates Bleed uptime via 1 - exp(-(0.55 [innate Blood-stance events/s] "
            "+ 4.0 * bleed_chance [explicit hit opportunities/s]) * bleed_dur_s); 0.0 when no Bleed sources or no Phys."
        ),
        "pure_cyclone_approximation": (
            "Pure Cyclone archetype uses Poisson steady-state uptime 1 - exp(-lambda_bleed * bleed_dur_s) with "
            "lambda_bleed = cyc_up * ((eff_as_cyc / 0.62) * 0.65 * hit_chance [if Blood Waves] + cyc_hits_s * hit_chance * bleed_chance)."
        ),
        "clear_uptime": 0.0,
        "rationale": (
            "PoE2 1.0 (Keywords.txt:157, Version_1.0.0.txt:912) sets base Bleeding duration on Monsters to 8.0s "
            "(updated from 5s) and Physical damage never inherently inflicts Bleeding without a source. Faster "
            "Bleeding divides duration by (1 + faster%). Duration uses Set II tst stats (boss tree). Grouping bb_hit, "
            "bb_expl, and cyc_wave under each cycle's shared p_blood (and ss_disk / wc_sand_* under each cycle's "
            "shared p_sand) prevents over-counting correlated stance activations, and conditioning stance-dependent "
            "hit damage on the attack's own stance avoids double-multiplying by p_blood or p_sand. "
            "Current hits never benefit from a Bleed they themselves inflict; 1-shot clear mobs die on Hit 1 (0.0% uptime)."
        ),
    },
    "adrenaline_rush": {
        "node_id": "17340",
        "name": "Adrenaline Rush",
        "verbatim_stats": [
            "4% increased Movement Speed if you've Killed [Recently]",
            "8% increased [Attack] Speed if you've killed [Recently]",
        ],
        "recently_window_s": 4.0,
        "clear_pack_spacing_m": 6.0,
        "boss_uptime": 0.0,
        "clear_uptime_formula": "min(1.0, 4.0 / (6.0 / max(0.5, cyc_spin_mps))) (~1.0 on real mapping tiers)",
        "rationale": (
            "In PoE2 1.0 (Keywords.txt:570), Recently refers to the past 4.0 seconds. During a pure single-target "
            "Pinnacle Boss fight (Set II), zero enemies are killed so Adrenaline Rush has strictly 0.0% uptime. "
            "During Set I map clearing, pack kill cadence is derived from movement speed across an assumed 6.0m "
            "map pack spacing (producing 1.0 uptime whenever spinning movement speed >= 1.5 m/s)."
        ),
    },
    "tireless_impale_joint_state": {
        "name": "Joint (emp_charges, active_casts, cycle_stances, impale_queue) State Tracking (Bounded Tail-Merging in 48-Cycle Runs)",
        "verbatim_stats": [
            "Tireless: Supported Skills have 25% chance to not count Attacks they Empower",
            "Weapon Mastery: Malice: Empowered Attacks Impale (30% pre-mit Phys, 20-stack cap, strongest-first extraction)",
        ],
        "production_max_states": 160,
        "max_states_is_soft_target": True,
        "measured_tail_bias_pct": "<0.02% steady-state DPS vs 4000 states",
        "formula": (
            "Probability distribution over (emp_charges, active_cast_flags, cycle_stance_flags, sorted_impale_queue_tuple) "
            "updated causally per event, branching on Tireless charge retention and fractional hit occurrence (p_hit hit vs "
            "1 - p_hit miss), while retaining each cycle's shared p_blood / p_sand stance outcome across dependent casts "
            "(Bloodied Blade -> Cyclone Blood Waves; Sand Scour -> Worldcutter Sandstorm) so dependent casts in the same "
            "cycle never resample p_blood / p_sand independently. Unbounded mode (max_states=0) is exact; 48-cycle "
            "production simulation uses max_states=160 as a soft pruning target: it keeps the top keep_n = max(16, max_states - 32) = 128 "
            "states verbatim and merges the low-probability tail into 1 expected-queue state per active "
            "(emp_charges, active_casts, cycle_stances) bucket (which can exceed 160 if >32 distinct buckets exist in the tail; "
            "exposing tail_merged_mass_max_step in impale_diag and conditional_uptimes)."
        ),
        "rationale": (
            "Preserves both intra-cast, inter-cast, and intra-cycle stance branch correlation across consecutive attacks "
            "so an unempowered follow-up hit never extracts Impale stacks that only exist in the mutually exclusive empowered "
            "or opposite-stance branch, and fractional hits branch on occurrence rather than depositing deterministic "
            "fractional stacks. Soft-bounding production 48-cycle runs at max_states=160 preserves probability conservation "
            "and marginal (emp_charges, active_casts, cycle_stances) distributions to machine precision with measured <0.02% "
            "steady-state DPS bias vs 4000 states while keeping full 4-tier simulation runtime fast (~3.4s/tier)."
        ),
    },
}


_ITEMGETTER_1 = operator.itemgetter(1)

# Bit-packing layout for JointTirelessImpaleTracker state keys:
#   bits  0..14: 5 cast slots (3 bits each, storing flag + 1 in 0..4 for flags -1..3)
#   bits 15..17: 3 stance bits (0 or 1)
#   bits 18..25: emp_charges (0..255)
#   bits 26+   : interned impale queue ID (qid >= 0; qid == 0 is empty queue ())
_META_BITS = 26
_META_MASK = (1 << _META_BITS) - 1
_CHARGE_SHIFT = 18
_CHARGE_MASK = 0xFF << _CHARGE_SHIFT
_CHARGE_UNIT = 1 << _CHARGE_SHIFT
_INIT_META = (1 << 0) | (1 << 3) | (1 << 6) | (1 << 9) | (1 << 12)


def _impale_q_push_w(
    q: tuple[tuple[float, float], ...],
    val: float,
    w: float,
    max_stacks: float,
    old_w: float = -1.0,
) -> tuple[tuple[tuple[float, float], ...], float]:
    """Fast-path push returning (new_q, new_weight), preserving bit-exact trimming near max_stacks."""
    if val <= 1e-9 or w <= 1e-12:
        return q, old_w
    if not q and w <= max_stacks + 1e-12:
        return ((val, w),), w
    # When strictly below max_stacks (with 1e-6 safety margin), no trimming can occur -> skip list/sum allocations!
    if old_w >= 0.0 and old_w + w <= max_stacks - 1e-6:
        for idx, (s, sw) in enumerate(q):
            diff = s - val
            if -1e-9 <= diff <= 1e-9:
                return q[:idx] + ((s, sw + w),) + q[idx + 1 :], old_w + w
            if diff < -1e-9:
                return q[:idx] + ((val, w),) + q[idx:], old_w + w
        return q + ((val, w),), old_w + w
    items = list(q)
    merged = False
    insert_idx = len(items)
    for idx, (s, sw) in enumerate(items):
        diff = s - val
        if -1e-9 <= diff <= 1e-9:
            items[idx] = (s, sw + w)
            merged = True
            break
        if diff < -1e-9:
            insert_idx = idx
            break
    if not merged:
        items.insert(insert_idx, (val, w))
    tot_w = sum([sw for _, sw in items])
    while tot_w > max_stacks + 1e-12 and items:
        excess = tot_w - max_stacks
        ls, lw = items[-1]
        if lw <= excess + 1e-12:
            tot_w -= lw
            items.pop()
        else:
            items[-1] = (ls, lw - excess)
            tot_w = max_stacks
    return tuple(items), tot_w


def _impale_q_extract(
    q: tuple[tuple[float, float], ...],
    want_w: float,
) -> tuple[tuple[tuple[float, float], ...], float, float]:
    """Extract up to `want_w` strongest Impale stack weight from descending queue; returns (new_q, pre_dmg, extracted_w)."""
    if not q or want_w <= 1e-12:
        return q, 0.0, 0.0
    rem = want_w
    pre_dmg = 0.0
    ext_w = 0.0
    idx = 0
    n = len(q)
    out: list[tuple[float, float]] = []
    while idx < n and rem > 1e-12:
        s, sw = q[idx]
        if sw <= rem + 1e-12:
            pre_dmg += s * sw
            ext_w += sw
            rem -= sw
            idx += 1
        else:
            pre_dmg += s * rem
            ext_w += rem
            out.append((s, sw - rem))
            rem = 0.0
            idx += 1
            break
    if idx < n:
        out.extend(q[idx:])
    return tuple(out), pre_dmg, ext_w


class JointTirelessImpaleTracker:
    """Joint state distribution over `(emp_charges, active_casts, cycle_stances, impale_queue_tuple) -> prob`.

    Tracks Infernal Cry empowerment charges (with Tireless `p_tireless_keep` charge retention),
    per-cast empowerment + optional shared secondary/stance outcome flags for up to 5 overlapping skill slots
    (`wc=0, bb=1, cyc=2, ss=3, sb=4`), retained cycle stance channels (`blood=0, sand_even=1, sand_odd=2`)
    so dependent casts in the same cycle (`Bloodied Blade` -> `Cyclone` wave; `Sand Scour` -> `Worldcutter` sand)
    share the exact same stance activation outcome without independent resampling, and the Malice Impale stack queue.

    Slot flag encoding:
      - `-1`: cast skipped (`1 - p_used`, e.g. `cost_bb` when Blood Stance did not activate)
      - `0`: unempowered, secondary/stance ON
      - `1`: empowered, secondary/stance ON
      - `2`: unempowered, secondary/stance OFF (`1 - p_secondary`)
      - `3`: empowered, secondary/stance OFF (`1 - p_secondary`)

    Mode:
      - `max_states == 0` (default): unbounded exact joint distribution (zero approximation).
      - `max_states > 0` (production 48-cycle sim uses `160` as a soft pruning target): keeps the top
        `keep_n = max(16, max_states - 32)` states verbatim and merges only the remaining low-probability tail per
        `(emp_charges, active_casts, cycle_stances)` bucket (so total states can exceed `max_states` if >32 distinct
        buckets appear in the tail), preserving probability conservation and marginal distributions to machine
        precision (measured `<0.02%` steady-state DPS bias at `max_states=160`).
    """

    SLOT_WC = 0
    SLOT_BB = 1
    SLOT_CYC = 2
    SLOT_SS = 3
    SLOT_SB = 4

    STANCE_BLOOD = 0
    STANCE_SAND_EVEN = 1
    STANCE_SAND_ODD = 2

    def __init__(
        self,
        p_mit_imp: float,
        max_emp_charges: int = 2,
        p_tireless_keep: float = 0.0,
        max_stacks: float = 20.0,
        max_states: int = 0,
        impale_magnitude_pct: float = 0.0,
        _shared_pool: JointTirelessImpaleTracker | None = None,
    ) -> None:
        self.p_mit_imp = max(1e-6, float(p_mit_imp))
        self.max_emp_charges = int(max_emp_charges)
        if not (0 <= self.max_emp_charges < 256):
            raise ValueError(f"max_emp_charges out of range 0..255: {self.max_emp_charges}")
        self.p_tireless_keep = max(0.0, min(1.0, float(p_tireless_keep)))
        self.max_stacks = float(max_stacks)
        self.max_states = int(max_states)
        self.impale_store_frac = 0.30 * max(0.0, 1.0 + float(impale_magnitude_pct) / 100.0)
        # Interned impale queues: qid 0 is always empty queue () (optionally shared across trackers with same max_stacks)
        if _shared_pool is not None and abs(_shared_pool.max_stacks - self.max_stacks) <= 1e-12:
            self._q_tuples = _shared_pool._q_tuples
            self._q_weights = _shared_pool._q_weights
            self._q_to_id = _shared_pool._q_to_id
            self._ext1_cache = _shared_pool._ext1_cache
            self._push_by_val = _shared_pool._push_by_val
            self._round_cache = _shared_pool._round_cache
        else:
            self._q_tuples: list[tuple[tuple[float, float], ...]] = [()]
            self._q_weights: list[float] = [0.0]
            self._q_to_id: dict[tuple[tuple[float, float], ...], int] = {(): 0}
            self._ext1_cache: dict[int, tuple[int, float, float]] = {}
            self._push_by_val: dict[float, dict[int, int]] = {}
            self._round_cache: dict[float, float] = {}
        # Bit-packed state key: (qid << _META_BITS) | meta
        self.states: dict[int, float] = {_INIT_META: 1.0}
        self.stored_total: float = 0.0
        self.extracted_total: float = 0.0
        self.peak_stacks: float = 0.0
        self.max_state_count: int = 1
        # Maximum single-step probability mass folded into per-(charges, active_casts, stances) tail buckets (in [0, 1])
        self.tail_merged_mass_max_step: float = 0.0
        self.tail_merge_steps: int = 0

    def _intern_q(self, q: tuple[tuple[float, float], ...]) -> int:
        qid = self._q_to_id.get(q)
        if qid is None:
            qid = len(self._q_tuples)
            self._q_to_id[q] = qid
            self._q_tuples.append(q)
            self._q_weights.append(-1.0)
        return qid

    @property
    def tail_merged_mass(self) -> float:
        """Backward-compatible alias for `tail_merged_mass_max_step`."""
        return self.tail_merged_mass_max_step

    def _prune_and_store(self, nxt: dict[int, float]) -> None:
        if self.max_states > 0 and len(nxt) > self.max_states:
            # Preserve top states verbatim and merge only the low-probability tail per (emp_charges, active_casts, stances),
            # keeping probability conservation and marginal distributions exact to 1e-15.
            ranked = sorted(nxt.items(), key=_ITEMGETTER_1, reverse=True)
            keep_n = max(16, self.max_states - 32)
            out: dict[int, float] = dict(ranked[:keep_n])
            tail_groups: dict[int, list[tuple[int, float]]] = {}
            step_merged_p = 0.0
            for sk, prob in ranked[keep_n:]:
                bk = sk & _META_MASK
                grp = tail_groups.get(bk)
                if grp is None:
                    tail_groups[bk] = [(sk >> _META_BITS, prob)]
                else:
                    grp.append((sk >> _META_BITS, prob))
            q_tuples = self._q_tuples
            max_st = self.max_stacks
            out_get = out.get
            intern_q = self._intern_q
            round_cache = self._round_cache
            rc_get = round_cache.get
            for bk, items in tail_groups.items():
                grp_p = sum([p for _, p in items])
                if grp_p <= 0.0:
                    continue
                step_merged_p += grp_p
                # Probability-weighted expected queue within the same (emp_charges, active_casts, stances) bucket
                acc: dict[float, float] = {}
                acc_get = acc.get
                for qid, p in items:
                    if not qid:
                        continue
                    w_scale = p / grp_p
                    for s_val, s_w in q_tuples[qid]:
                        rv = rc_get(s_val)
                        if rv is None:
                            rv = round(s_val, 2)
                            round_cache[s_val] = rv
                        w_add = s_w * w_scale
                        if rv > 1e-9 and w_add > 1e-12:
                            acc[rv] = acc_get(rv, 0.0) + w_add
                if acc:
                    m_items = sorted(acc.items(), reverse=True)
                    tot_w = sum([sw for _, sw in m_items])
                    while tot_w > max_st + 1e-12 and m_items:
                        excess = tot_w - max_st
                        ls, lw = m_items[-1]
                        if lw <= excess + 1e-12:
                            tot_w -= lw
                            m_items.pop()
                        else:
                            m_items[-1] = (ls, lw - excess)
                            tot_w = max_st
                    merged_qid = intern_q(tuple(m_items))
                else:
                    merged_qid = 0
                k = (merged_qid << _META_BITS) | bk
                out[k] = out_get(k, 0.0) + grp_p
            if step_merged_p > 0.0:
                self.tail_merged_mass_max_step = max(self.tail_merged_mass_max_step, step_merged_p)
                self.tail_merge_steps += 1
            nxt = out
        self.states = nxt
        self.max_state_count = max(self.max_state_count, len(nxt))

    def total_weight(self) -> float:
        q_weights = self._q_weights
        q_tuples = self._q_tuples
        tot = 0.0
        for sk, prob in self.states.items():
            qid = sk >> _META_BITS
            if qid:
                w = q_weights[qid]
                if w < 0.0:
                    w = sum([sw for _, sw in q_tuples[qid]])
                    q_weights[qid] = w
                tot += prob * w
        return tot

    def charge_dist(self) -> list[float]:
        dist = [0.0] * (self.max_emp_charges + 1)
        for sk, prob in self.states.items():
            dist[(sk >> _CHARGE_SHIFT) & 0xFF] += prob
        return dist

    def reset_charges(self, charges: int | None = None) -> None:
        target_c = self.max_emp_charges if charges is None else int(charges)
        if not (0 <= target_c < 256):
            raise ValueError(f"charges out of range 0..255: {target_c}")
        target_bits = target_c << _CHARGE_SHIFT
        clear_c = ~_CHARGE_MASK
        nxt: dict[int, float] = {}
        nxt_get = nxt.get
        for sk, prob in self.states.items():
            k = (sk & clear_c) | target_bits
            nxt[k] = nxt_get(k, 0.0) + prob
        self._prune_and_store(nxt)

    def clear_stance(self, stance_ch: int) -> None:
        """Clear a retained cycle stance bit once all dependent casts in that cycle have completed."""
        if not (0 <= stance_ch < 3):
            raise IndexError(f"stance channel out of range 0..2: {stance_ch}")
        st_clear = ~(1 << (15 + stance_ch))
        nxt: dict[int, float] = {}
        nxt_get = nxt.get
        for sk, prob in self.states.items():
            k = sk & st_clear
            nxt[k] = nxt_get(k, 0.0) + prob
        self._prune_and_store(nxt)

    def start_cast(
        self,
        slot: int,
        p_used: float = 1.0,
        p_secondary: float = 1.0,
        *,
        record_stance: int | None = None,
        record_secondary_stance: int | None = None,
        inherit_secondary_stance: int | None = None,
    ) -> float:
        """Consume an Infernal Cry charge (with Tireless retention) for `slot` and record cast empowerment & stance flags.

        - `record_stance`: stores whether this cast was used (`1`) vs skipped (`0`) in the given stance channel
          (e.g., `cost_bb` sets `STANCE_BLOOD` so `Cyclone` waves reuse the exact same Blood Stance outcome).
        - `record_secondary_stance`: stores this cast's sampled secondary outcome (`1` vs `0`) in the given stance
          channel (e.g., `ss_hit` sets `STANCE_SAND_EVEN`/`STANCE_SAND_ODD` for `Worldcutter` Sandstorm).
        - `inherit_secondary_stance`: reuses the retained cycle stance channel instead of independently resampling
          `p_secondary` (so `Cyclone` wave / `Worldcutter` sand stay 100% correlated with `Bloodied Blade` / `Sand Scour`).
        """
        if not (0 <= slot < 5):
            raise IndexError(f"slot out of range 0..4: {slot}")
        if record_stance is not None and not (0 <= record_stance < 3):
            raise IndexError(f"record_stance out of range 0..2: {record_stance}")
        if record_secondary_stance is not None and not (0 <= record_secondary_stance < 3):
            raise IndexError(f"record_secondary_stance out of range 0..2: {record_secondary_stance}")
        if inherit_secondary_stance is not None and not (0 <= inherit_secondary_stance < 3):
            raise IndexError(f"inherit_secondary_stance out of range 0..2: {inherit_secondary_stance}")
        pu = max(0.0, min(1.0, float(p_used)))
        ps = max(0.0, min(1.0, float(p_secondary)))
        pk = self.p_tireless_keep
        nxt: dict[int, float] = {}
        nxt_get = nxt.get
        p_emp_num = 0.0

        slot_shift = slot * 3
        slot_clear = ~(7 << slot_shift)
        # Pre-shifted flag values (flag + 1): -1->0, 0->1, 1->2, 2->3, 3->4
        fl_un_on = 1 << slot_shift
        fl_emp_on = 2 << slot_shift
        fl_un_off = 3 << slot_shift
        fl_emp_off = 4 << slot_shift

        rec_st_bit = (1 << (15 + record_stance)) if record_stance is not None else 0
        rec_st_clear = ~rec_st_bit
        rec_sec_bit = (1 << (15 + record_secondary_stance)) if record_secondary_stance is not None else 0
        rec_sec_clear = ~rec_sec_bit
        inh_sec_bit = (1 << (15 + inherit_secondary_stance)) if inherit_secondary_stance is not None else 0

        has_skip = pu < 1.0 - 1e-12
        has_use = pu > 1e-12
        p_skip_f = 1.0 - pu
        has_pk = pk > 1e-12
        p_n_pk = 1.0 - pk
        has_n_pk = p_n_pk > 1e-12
        has_ps = ps > 1e-12
        p_n_ps = 1.0 - ps
        has_n_ps = p_n_ps > 1e-12

        if inh_sec_bit:
            for sk, prob in self.states.items():
                if has_skip:
                    ks = (sk & slot_clear) & rec_st_clear
                    nxt[ks] = nxt_get(ks, 0.0) + prob * p_skip_f
                if has_use:
                    p_use = prob * pu
                    base = (sk | rec_st_bit) & slot_clear
                    c = (sk >> _CHARGE_SHIFT) & 0xFF
                    sec_on = bool(base & inh_sec_bit)
                    if sec_on:
                        base_sec = base | rec_sec_bit
                        if c <= 0:
                            k = base_sec | fl_un_on
                            nxt[k] = nxt_get(k, 0.0) + p_use
                        else:
                            p_emp_num += p_use
                            k_keep = base_sec | fl_emp_on
                            if has_pk:
                                nxt[k_keep] = nxt_get(k_keep, 0.0) + p_use * pk
                            if has_n_pk:
                                k_dec = k_keep - _CHARGE_UNIT
                                nxt[k_dec] = nxt_get(k_dec, 0.0) + p_use * p_n_pk
                    else:
                        base_sec = base & rec_sec_clear
                        if c <= 0:
                            k = base_sec | fl_un_off
                            nxt[k] = nxt_get(k, 0.0) + p_use
                        else:
                            p_emp_num += p_use
                            k_keep = base_sec | fl_emp_off
                            if has_pk:
                                nxt[k_keep] = nxt_get(k_keep, 0.0) + p_use * pk
                            if has_n_pk:
                                k_dec = k_keep - _CHARGE_UNIT
                                nxt[k_dec] = nxt_get(k_dec, 0.0) + p_use * p_n_pk
        else:
            for sk, prob in self.states.items():
                if has_skip:
                    ks = (sk & slot_clear) & rec_st_clear
                    nxt[ks] = nxt_get(ks, 0.0) + prob * p_skip_f
                if has_use:
                    p_use = prob * pu
                    base = (sk | rec_st_bit) & slot_clear
                    c = (sk >> _CHARGE_SHIFT) & 0xFF
                    if c <= 0:
                        if has_ps:
                            k_on = (base | rec_sec_bit) | fl_un_on
                            nxt[k_on] = nxt_get(k_on, 0.0) + p_use * ps
                        if has_n_ps:
                            k_off = (base & rec_sec_clear) | fl_un_off
                            nxt[k_off] = nxt_get(k_off, 0.0) + p_use * p_n_ps
                    else:
                        p_emp_num += p_use
                        if has_pk:
                            pm = p_use * pk
                            if has_ps:
                                k_on = (base | rec_sec_bit) | fl_emp_on
                                nxt[k_on] = nxt_get(k_on, 0.0) + pm * ps
                            if has_n_ps:
                                k_off = (base & rec_sec_clear) | fl_emp_off
                                nxt[k_off] = nxt_get(k_off, 0.0) + pm * p_n_ps
                        if has_n_pk:
                            pm = p_use * p_n_pk
                            base_dec = base - _CHARGE_UNIT
                            if has_ps:
                                k_on = (base_dec | rec_sec_bit) | fl_emp_on
                                nxt[k_on] = nxt_get(k_on, 0.0) + pm * ps
                            if has_n_ps:
                                k_off = (base_dec & rec_sec_clear) | fl_emp_off
                                nxt[k_off] = nxt_get(k_off, 0.0) + pm * p_n_ps
        self._prune_and_store(nxt)
        return (p_emp_num / pu) if has_use else 0.0

    def finish_cast(self, slot: int, *, clear_stance: int | None = None) -> None:
        """Clear in-flight cast flag (and optional cycle stance channel) once all hits of `slot` have resolved."""
        if not (0 <= slot < 5):
            raise IndexError(f"slot out of range 0..4: {slot}")
        if clear_stance is not None and not (0 <= clear_stance < 3):
            raise IndexError(f"clear_stance out of range 0..2: {clear_stance}")
        slot_shift = slot * 3
        clear_mask = ~(7 << slot_shift)
        if clear_stance is not None:
            clear_mask &= ~(1 << (15 + clear_stance))
        slot_zero = 1 << slot_shift
        nxt: dict[int, float] = {}
        nxt_get = nxt.get
        for sk, prob in self.states.items():
            k = (sk & clear_mask) | slot_zero
            nxt[k] = nxt_get(k, 0.0) + prob
        self._prune_and_store(nxt)

    def process_hit(
        self,
        slot: int,
        hit_prob: float,
        emp_pre_mit_phys: float,
        *,
        can_push_emp: bool = True,
        use_slot_skip: bool = False,
        require_secondary: bool = False,
    ) -> float:
        """Resolve one hit of `slot` across all joint states, branching cleanly on fractional hit occurrence (`hit_prob` vs `1 - hit_prob`)."""
        if not (0 <= slot < 5):
            raise IndexError(f"slot out of range 0..4: {slot}")
        hp = max(0.0, min(1.0, float(hit_prob)))
        if hp <= 1e-9:
            return 0.0
        emp_val = (
            self.impale_store_frac * float(emp_pre_mit_phys) if (can_push_emp and emp_pre_mit_phys > 1e-6) else 0.0
        )
        can_push = emp_val > 1e-9
        # Precompute action per encoded slot value raw in 0..4 (st_flag = raw - 1 in -1..3):
        #   0 = keep unchanged, 1 = push emp_val, 2 = extract 1.0
        push_act = 1 if can_push else 0
        if require_secondary:
            act_by_raw = (0, 2, push_act, 0, 0)
        elif use_slot_skip:
            act_by_raw = (0, 2, push_act, 2, push_act)
        else:
            act_by_raw = (push_act, 2, push_act, 2, push_act)

        full_hp = hp >= 1.0 - 1e-12
        miss_hp = 1.0 - hp
        max_st = self.max_stacks
        slot_shift = slot * 3
        q_tuples = self._q_tuples
        q_weights = self._q_weights
        q_to_id = self._q_to_id
        q_to_id_get = q_to_id.get
        ext1_cache = self._ext1_cache
        ext1_get = ext1_cache.get
        val_push_cache: dict[int, int]
        if can_push:
            vp = self._push_by_val.get(emp_val)
            if vp is None:
                vp = {}
                self._push_by_val[emp_val] = vp
            val_push_cache = vp
        else:
            val_push_cache = {}
        vp_get = val_push_cache.get
        push_w_fn = _impale_q_push_w
        extract_fn = _impale_q_extract
        nxt: dict[int, float] = {}
        nxt_get = nxt.get
        exp_pre = 0.0
        exp_ext_w = 0.0
        exp_push_w = 0.0

        if full_hp:
            for sk, prob in self.states.items():
                act = act_by_raw[(sk >> slot_shift) & 7]
                if act == 0:
                    nxt[sk] = nxt_get(sk, 0.0) + prob
                elif act == 1:
                    qid = sk >> _META_BITS
                    qid_hit = vp_get(qid)
                    if qid_hit is None:
                        q_new, new_w = push_w_fn(q_tuples[qid], emp_val, 1.0, max_st, q_weights[qid])
                        qid_hit = q_to_id_get(q_new)
                        if qid_hit is None:
                            qid_hit = len(q_tuples)
                            q_to_id[q_new] = qid_hit
                            q_tuples.append(q_new)
                            q_weights.append(new_w)
                        val_push_cache[qid] = qid_hit
                    kh = (qid_hit << _META_BITS) | (sk & _META_MASK)
                    nxt[kh] = nxt_get(kh, 0.0) + prob
                    exp_push_w += prob
                else:
                    qid = sk >> _META_BITS
                    if not qid:
                        nxt[sk] = nxt_get(sk, 0.0) + prob
                    else:
                        ext_res = ext1_get(qid)
                        if ext_res is None:
                            q_new, pre_d, ew = extract_fn(q_tuples[qid], 1.0)
                            qid_new = q_to_id_get(q_new)
                            if qid_new is None:
                                qid_new = len(q_tuples)
                                q_to_id[q_new] = qid_new
                                q_tuples.append(q_new)
                                old_w = q_weights[qid]
                                q_weights.append((old_w - ew) if old_w >= 0.0 else -1.0)
                            ext_res = (qid_new, pre_d, ew)
                            ext1_cache[qid] = ext_res
                        qid_hit, pre_d, ew = ext_res
                        kh = (qid_hit << _META_BITS) | (sk & _META_MASK)
                        nxt[kh] = nxt_get(kh, 0.0) + prob
                        exp_pre += prob * pre_d
                        exp_ext_w += prob * ew
        else:
            for sk, prob in self.states.items():
                act = act_by_raw[(sk >> slot_shift) & 7]
                if act == 0:
                    nxt[sk] = nxt_get(sk, 0.0) + prob
                elif act == 1:
                    qid = sk >> _META_BITS
                    qid_hit = vp_get(qid)
                    if qid_hit is None:
                        q_new, new_w = push_w_fn(q_tuples[qid], emp_val, 1.0, max_st, q_weights[qid])
                        qid_hit = q_to_id_get(q_new)
                        if qid_hit is None:
                            qid_hit = len(q_tuples)
                            q_to_id[q_new] = qid_hit
                            q_tuples.append(q_new)
                            q_weights.append(new_w)
                        val_push_cache[qid] = qid_hit
                    kh = (qid_hit << _META_BITS) | (sk & _META_MASK)
                    p_hit = prob * hp
                    nxt[kh] = nxt_get(kh, 0.0) + p_hit
                    nxt[sk] = nxt_get(sk, 0.0) + prob * miss_hp
                    exp_push_w += p_hit
                else:
                    qid = sk >> _META_BITS
                    if not qid:
                        nxt[sk] = nxt_get(sk, 0.0) + prob
                    else:
                        ext_res = ext1_get(qid)
                        if ext_res is None:
                            q_new, pre_d, ew = extract_fn(q_tuples[qid], 1.0)
                            qid_new = q_to_id_get(q_new)
                            if qid_new is None:
                                qid_new = len(q_tuples)
                                q_to_id[q_new] = qid_new
                                q_tuples.append(q_new)
                                old_w = q_weights[qid]
                                q_weights.append((old_w - ew) if old_w >= 0.0 else -1.0)
                            ext_res = (qid_new, pre_d, ew)
                            ext1_cache[qid] = ext_res
                        qid_hit, pre_d, ew = ext_res
                        kh = (qid_hit << _META_BITS) | (sk & _META_MASK)
                        p_hit = prob * hp
                        nxt[kh] = nxt_get(kh, 0.0) + p_hit
                        nxt[sk] = nxt_get(sk, 0.0) + prob * miss_hp
                        exp_pre += p_hit * pre_d
                        exp_ext_w += p_hit * ew
        self._prune_and_store(nxt)
        if exp_push_w > 1e-12:
            self.stored_total += exp_push_w
            self.peak_stacks = max(self.peak_stacks, self.total_weight())
        if exp_ext_w > 1e-12:
            self.extracted_total += exp_ext_w
        return exp_pre * self.p_mit_imp


def compute_event_bleed_uptimes(
    all_events: list[tuple[float, str, float, bool, int]],
    cycle_records: list[dict],
    bleed_dur_s: float,
    can_bleed_phys: bool,
    bleed_chance_frac_ws1: float,
    bleed_chance_frac_ws2: float,
    hit_chance_ws1: float,
    hit_chance_ws2: float,
    stance_mode: str,
    tot_sched_t: float,
) -> tuple[list[float], float, float]:
    """Causal rolling-window Bleeding probability per event + time-averaged boss Bleeding uptime.

    Tracks ONLY real Physical Bleed sources, sharing one single-source-of-truth event classifier between
    per-event evaluation and piecewise-constant time integration:
      - Cycle-conditioned Blood activation group (all sharing cycle `p_blood` in `sand_wc_blood_cyc`):
          * Bloodied Blade Explosion (`bb_expl`, Bloodied_Blade.txt:66 "Inflicts Bleeding", q_cond = hit_chance_ws2)
          * Bloodied Blade Strikes (`bb_hit`, explicit bleed_chance, q_cond = hit_chance_ws2 * bleed_chance_frac_ws2)
          * Blood-Enhanced Cyclone Waves (`cyc_wave`, Cyclone.txt:94 "Inflicts Bleeding", q_cond = 0.65 * hit_chance_ws1)
      - Cycle-conditioned Sand activation group (all sharing cycle `p_sand`):
          * Sand Scour Disks (`ss_disk`) and Worldcutter Sandstorm (`wc_sand_emp`, `wc_sand_un`),
            each with explicit bleed_chance `q_cond = hit_chance * bleed_chance`
      - Independent Physical attack hits (`cyc_hit`, `ss_hit`, `wc_strike`, `sb_hit`):
          * Explicit gear/tree/support `bleed_chance`
    Stance-dependent hits (`bb_hit`, `bb_expl`, `cyc_wave`; `ss_disk`, `wc_sand_*`) evaluate `ev_bleed_probs`
    conditioned on their own cycle's stance activation (`blood_ci = 1` or `sand_ci = 1`) so
    `E[1_stance * dmg(bleed)] = P(stance) * E[dmg(bleed) | stance]` is exact, while time-averaged uptimes
    remain unconditional. Strictly excludes the current hit itself (so Hit 1 starts at 0.0% Bleeding uptime).
    Returns `(ev_bleed_probs, avg_uptime_full, avg_uptime_steady)`.
    """
    n_ev = len(all_events)
    if (
        not can_bleed_phys
        or bleed_dur_s <= 1e-9
        or (stance_mode != "sand_wc_blood_cyc" and bleed_chance_frac_ws1 <= 1e-12 and bleed_chance_frac_ws2 <= 1e-12)
    ):
        return [0.0] * n_ev, 0.0, 0.0

    def _classify_bleed_event(ev_k: str, ev_v: float, ev_ws1: bool, ev_ci: int) -> tuple[str | None, float]:
        """Return (group_kind, q_prob) where group_kind is 'blood', 'sand', 'indep', or None."""
        if stance_mode == "sand_wc_blood_cyc" and ev_v > 1e-9:
            if ev_k == "bb_expl":
                return ("blood", hit_chance_ws2) if hit_chance_ws2 > 1e-12 else (None, 0.0)
            if ev_k == "bb_hit":
                q_bb = hit_chance_ws2 * bleed_chance_frac_ws2
                return ("blood", q_bb) if q_bb > 1e-12 else (None, 0.0)
            if ev_k == "cyc_wave":
                q_cw = 0.65 * hit_chance_ws1
                return ("blood", q_cw) if q_cw > 1e-12 else (None, 0.0)
        if ev_k in ("cyc_hit", "ss_hit", "wc_strike", "sb_hit"):
            bc = bleed_chance_frac_ws1 if ev_ws1 else bleed_chance_frac_ws2
            hc = hit_chance_ws1 if ev_ws1 else hit_chance_ws2
            q_hit = hc * bc
            return ("indep", q_hit) if q_hit > 1e-12 else (None, 0.0)
        if ev_k in ("wc_sand_emp", "wc_sand_un", "ss_disk") and ev_v > 1e-9:
            bc = bleed_chance_frac_ws1 if ev_ws1 else bleed_chance_frac_ws2
            hc = hit_chance_ws1 if ev_ws1 else hit_chance_ws2
            q_cond = hc * bc
            return ("sand", q_cond) if q_cond > 1e-12 else (None, 0.0)
        return None, 0.0

    def _eval_bleed_prob_at(
        t_q: float,
        indep_src: list[tuple[float, float]],
        blood_src: dict[int, list[tuple[float, float]]],
        sand_src: dict[int, list[tuple[float, float]]],
        *,
        strict_before: bool,
        cond_blood_ci: int | None = None,
        cond_sand_ci: int | None = None,
    ) -> float:
        t_cut = t_q - bleed_dur_s
        hi_lim = (t_q - 1e-12) if strict_before else t_q
        p_no = 1.0
        for th, qh in indep_src:
            if t_cut < th < hi_lim:
                p_no *= 1.0 - qh
        for ci_k, hlist in blood_src.items():
            p_no_given_b = 1.0
            any_act = False
            for th, qcond in hlist:
                if t_cut < th < hi_lim:
                    p_no_given_b *= 1.0 - qcond
                    any_act = True
            if any_act:
                if cond_blood_ci is not None and ci_k == cond_blood_ci:
                    pb_k = 1.0
                else:
                    pb_k = max(0.0, min(1.0, float(cycle_records[ci_k].get("p_blood", 0.0))))
                p_no *= (1.0 - pb_k) + pb_k * p_no_given_b
        for ci_k, hlist in sand_src.items():
            p_no_given_s = 1.0
            any_act = False
            for th, qcond in hlist:
                if t_cut < th < hi_lim:
                    p_no_given_s *= 1.0 - qcond
                    any_act = True
            if any_act:
                if cond_sand_ci is not None and ci_k == cond_sand_ci:
                    ps_k = 1.0
                else:
                    ps_k = max(0.0, min(1.0, float(cycle_records[ci_k].get("p_sand", 0.0))))
                p_no *= (1.0 - ps_k) + ps_k * p_no_given_s
        return max(0.0, min(1.0, 1.0 - p_no))

    ev_bleed_probs = [0.0] * n_ev
    # Rolling active windows for O(1) causal per-event lookup + complete list for piecewise-constant integration
    indep_active: list[tuple[float, float]] = []
    blood_active: dict[int, list[tuple[float, float]]] = {}
    sand_active: dict[int, list[tuple[float, float]]] = {}
    all_indep: list[tuple[float, float]] = []
    all_blood: dict[int, list[tuple[float, float]]] = {}
    all_sand: dict[int, list[tuple[float, float]]] = {}
    cuts_set: set[float] = {0.0, tot_sched_t, 0.5 * tot_sched_t}

    for idx_e, (ev_t, ev_k, ev_v, ev_ws1, ev_ci) in enumerate(all_events):
        t_cut = ev_t - bleed_dur_s
        if indep_active and indep_active[0][0] <= t_cut:
            indep_active = [(th, qh) for th, qh in indep_active if th > t_cut]
        if blood_active:
            dead_cis = []
            for ci_k, hlist in blood_active.items():
                nh = [(th, qc) for th, qc in hlist if th > t_cut]
                if nh:
                    blood_active[ci_k] = nh
                else:
                    dead_cis.append(ci_k)
            for ci_k in dead_cis:
                del blood_active[ci_k]
        if sand_active:
            dead_s_cis = []
            for ci_k, hlist in sand_active.items():
                nh = [(th, qc) for th, qc in hlist if th > t_cut]
                if nh:
                    sand_active[ci_k] = nh
                else:
                    dead_s_cis.append(ci_k)
            for ci_k in dead_s_cis:
                del sand_active[ci_k]

        cond_b = (
            ev_ci
            if (stance_mode == "sand_wc_blood_cyc" and ev_k in ("bb_hit", "bb_expl", "cyc_wave") and ev_v > 1e-9)
            else None
        )
        cond_s = ev_ci if (ev_k in ("ss_disk", "wc_sand_emp", "wc_sand_un") and ev_v > 1e-9) else None
        ev_bleed_probs[idx_e] = _eval_bleed_prob_at(
            ev_t,
            indep_active,
            blood_active,
            sand_active,
            strict_before=True,
            cond_blood_ci=cond_b,
            cond_sand_ci=cond_s,
        )

        # Record Bleed infliction AFTER evaluating current hit's damage!
        grp, q_val = _classify_bleed_event(ev_k, ev_v, ev_ws1, ev_ci)
        if grp == "blood":
            blood_active.setdefault(ev_ci, []).append((ev_t, q_val))
            all_blood.setdefault(ev_ci, []).append((ev_t, q_val))
            cuts_set.add(ev_t)
            if ev_t + bleed_dur_s < tot_sched_t:
                cuts_set.add(ev_t + bleed_dur_s)
        elif grp == "sand":
            sand_active.setdefault(ev_ci, []).append((ev_t, q_val))
            all_sand.setdefault(ev_ci, []).append((ev_t, q_val))
            cuts_set.add(ev_t)
            if ev_t + bleed_dur_s < tot_sched_t:
                cuts_set.add(ev_t + bleed_dur_s)
        elif grp == "indep":
            indep_active.append((ev_t, q_val))
            all_indep.append((ev_t, q_val))
            cuts_set.add(ev_t)
            if ev_t + bleed_dur_s < tot_sched_t:
                cuts_set.add(ev_t + bleed_dur_s)

    # Time-weighted average Bleed uptime across [0, tot_sched_t] and steady-state [0.5*tot_sched_t, tot_sched_t]
    cuts = sorted(t for t in cuts_set if 0.0 <= t <= tot_sched_t)
    t_mid = 0.5 * tot_sched_t
    area_full = 0.0
    area_steady = 0.0
    for i_c in range(len(cuts) - 1):
        t0, t1 = cuts[i_c], cuts[i_c + 1]
        if t1 <= t0 + 1e-12:
            continue
        p_b = _eval_bleed_prob_at(0.5 * (t0 + t1), all_indep, all_blood, all_sand, strict_before=False)
        seg = t1 - t0
        area_full += p_b * seg
        if t1 > t_mid + 1e-12:
            area_steady += p_b * (t1 - max(t0, t_mid))
    avg_full = area_full / max(0.01, tot_sched_t)
    avg_steady = area_steady / max(0.01, tot_sched_t - t_mid)
    return ev_bleed_probs, avg_full, avg_steady


def compute_event_emp_probs(
    all_events: list[tuple[float, str, float, bool, int]],
    cycle_records: list[dict],
    max_emp_charges: int,
    p_tireless_keep: float,
) -> tuple[list[float], list[int], dict[str, float]]:
    """Exact discrete Markov tracker for Infernal Cry empowerment charges (incl. Tireless 25% retention).

    Returns per-event `(ev_emp_probs, ev_cast_ids, emp_avgs)` so DPS/Impale evaluation and resource/leech replay
    consume identical single-source-of-truth empowerment probabilities.
    """
    emp_dist: list[float] = [1.0] + [0.0] * max_emp_charges
    ev_emp_probs = [0.0] * len(all_events)
    ev_cast_ids = [-1] * len(all_events)

    wc_emp_prob = bb_emp_prob = cyc_emp_prob = ss_emp_prob = sb_emp_prob = 0.0
    cast_seq = 0
    wc_cid = bb_cid = cyc_cid = ss_cid = sb_cid = -1
    cyc_started_ci = -1
    sums = {"wc": 0.0, "bb": 0.0, "cyc": 0.0, "ss": 0.0, "sb": 0.0}
    cnts = {"wc": 0, "bb": 0, "cyc": 0, "ss": 0, "sb": 0}

    def _consume(p_used: float = 1.0) -> float:
        nonlocal emp_dist
        p_emp = sum(emp_dist[1:])
        if p_used > 1e-12:
            pu = min(1.0, max(0.0, p_used))
            nxt = [0.0] * (max_emp_charges + 1)
            nxt[0] = emp_dist[0] + pu * emp_dist[1] * (1.0 - p_tireless_keep)
            for k_c in range(1, max_emp_charges):
                nxt[k_c] = (1.0 - pu) * emp_dist[k_c] + pu * (
                    emp_dist[k_c] * p_tireless_keep + emp_dist[k_c + 1] * (1.0 - p_tireless_keep)
                )
            nxt[max_emp_charges] = (1.0 - pu) * emp_dist[max_emp_charges] + pu * emp_dist[
                max_emp_charges
            ] * p_tireless_keep
            emp_dist = nxt
        return p_emp

    for idx_e, (_, ev_k, _, _, ev_ci) in enumerate(all_events):
        if ev_k == "cost_icry":
            emp_dist = [0.0] * max_emp_charges + [1.0]
        elif ev_k == "cost_wc":
            cast_seq += 1
            wc_cid = cast_seq
            wc_emp_prob = _consume(1.0)
            sums["wc"] += wc_emp_prob
            cnts["wc"] += 1
            ev_emp_probs[idx_e] = wc_emp_prob
            ev_cast_ids[idx_e] = wc_cid
        elif ev_k == "cost_sb":
            cast_seq += 1
            sb_cid = cast_seq
            sb_emp_prob = _consume(1.0)
            sums["sb"] += sb_emp_prob
            cnts["sb"] += 1
            ev_emp_probs[idx_e] = sb_emp_prob
            ev_cast_ids[idx_e] = sb_cid
        elif ev_k == "cost_bb":
            cast_seq += 1
            bb_cid = cast_seq
            pb = cycle_records[ev_ci]["p_blood"]
            bb_emp_prob = _consume(pb)
            if pb > 1e-9:
                sums["bb"] += bb_emp_prob * pb
                cnts["bb"] += 1
            ev_emp_probs[idx_e] = bb_emp_prob
            ev_cast_ids[idx_e] = bb_cid
        elif ev_k in ("wc_strike", "wc_sand_emp", "wc_sand_un"):
            ev_emp_probs[idx_e] = wc_emp_prob
            ev_cast_ids[idx_e] = wc_cid
        elif ev_k in ("cyc_hit", "cyc_wave"):
            if ev_ci != cyc_started_ci:
                cyc_started_ci = ev_ci
                cast_seq += 1
                cyc_cid = cast_seq
                cyc_emp_prob = _consume(1.0)
                sums["cyc"] += cyc_emp_prob
                cnts["cyc"] += 1
            ev_emp_probs[idx_e] = cyc_emp_prob
            ev_cast_ids[idx_e] = cyc_cid
        elif ev_k == "ss_hit":
            cast_seq += 1
            ss_cid = cast_seq
            ss_emp_prob = _consume(1.0)
            sums["ss"] += ss_emp_prob
            cnts["ss"] += 1
            ev_emp_probs[idx_e] = ss_emp_prob
            ev_cast_ids[idx_e] = ss_cid
        elif ev_k == "ss_disk":
            ev_emp_probs[idx_e] = ss_emp_prob
            ev_cast_ids[idx_e] = ss_cid
        elif ev_k in ("bb_hit", "bb_expl"):
            ev_emp_probs[idx_e] = bb_emp_prob
            ev_cast_ids[idx_e] = bb_cid
        elif ev_k == "sb_hit":
            ev_emp_probs[idx_e] = sb_emp_prob
            ev_cast_ids[idx_e] = sb_cid

    avgs = {f"{k}_emp_avg": round(sums[k] / max(1, cnts[k]), 4) for k in sums}
    return ev_emp_probs, ev_cast_ids, avgs


def eval_empowered_leech_rate(
    un_pair: tuple[float, float],
    emp_pair: tuple[float, float],
    scale: float,
    p_emp: float,
    leech_pct_val: float,
    leech_inc_mult: float,
) -> float:
    """PoE2 1.0 40,000-capped Life/Mana Leech rate evaluated separately for empowered vs unempowered hits before weighting."""
    if leech_pct_val <= 1e-9 or scale <= 1e-12:
        return 0.0

    def _single(pair: tuple[float, float]) -> float:
        tot_hit = pair[0] * scale
        phys_hit = pair[1] * scale
        if tot_hit <= 1e-6 or phys_hit <= 1e-6:
            return 0.0
        # Verbatim Keywords.txt:413-415: hits > 40,000 capped at 40,000 total damage keeping damage-type ratios; 90% boss leech res!
        capped_phys = min(40000.0, tot_hit) * (phys_hit / tot_hit)
        return capped_phys * (leech_pct_val / 100.0) * leech_inc_mult * 0.10

    pe = max(0.0, min(1.0, float(p_emp)))
    if pe <= 1e-12:
        return _single(un_pair)
    if pe >= 1.0 - 1e-12:
        return _single(emp_pair)
    return pe * _single(emp_pair) + (1.0 - pe) * _single(un_pair)


def run_wc_resource_sim(
    prof_res: dict,
    pool_max: float,
    reg_ws1_s: float,
    reg_ws2_s: float,
    drain_s: float,
    leech_pct_val: float,
    leech_inc_mult: float,
    *,
    use_ws1_ruin: bool,
    is_maa_early_real: bool,
    cyc_spin_mps: float,
    instant_leech_frac: float = 0.0,
) -> dict:
    """Exact expiry-split discrete-event resource & PoE2 1.0 single-instance Leech replay synchronized with eval_profile."""
    all_ev = prof_res["_all_events"]
    ev_bm = prof_res.get("_ev_buff_mults", [1.0] * len(all_ev))
    tot_time = prof_res["_tot_sched_t"]
    cyc_recs = prof_res["_cycle_records"]
    ev_emp = prof_res.get("_ev_emp_probs")
    if ev_emp is None or len(ev_emp) != len(all_ev):
        ev_emp, _, _ = compute_event_emp_probs(
            all_ev,
            cyc_recs,
            int(prof_res.get("_max_emp_charges", 2)),
            float(prof_res.get("_p_tireless_keep", 0.0)),
        )

    cyc_base = prof_res["_cyc_one"]
    cyc_emp_base = prof_res.get("_cyc_one_emp", cyc_base)
    bw_base = prof_res.get("_bw_one", (0.0, 0.0))
    bw_emp_base = prof_res.get("_bw_one_emp", bw_base)
    ss_base = prof_res["_ss_one"]
    ss_emp_base = prof_res.get("_ss_one_emp", ss_base)
    ss_d_base = prof_res.get("_ss_disk_one", (0.0, 0.0))
    ss_d_emp_base = prof_res.get("_ss_disk_one_emp", ss_d_base)
    bb_s_base = prof_res.get("_bb_strike_one", (0.0, 0.0))
    bb_s_emp_base = prof_res.get("_bb_strike_one_emp", bb_s_base)
    bb_e_base = prof_res.get("_bb_expl_one", (0.0, 0.0))
    bb_e_emp_base = prof_res.get("_bb_expl_one_emp", bb_e_base)
    wc_s_emp_base = prof_res["_wc_st_emp"]
    wc_s_un_base = prof_res["_wc_st_un"]
    wc_sn_emp_base = prof_res["_wc_sn_emp"]
    wc_sn_un_base = prof_res["_wc_sn_un"]
    sb_base = prof_res["_sb_one"]
    sb_emp_base = prof_res.get("_sb_one_emp", sb_base)
    peak_inst = 0.0

    def _is_ws1_at(t_q: float) -> bool:
        if not use_ws1_ruin:
            return False
        for cr in cyc_recs:
            if cr["t_cyc_start"] <= t_q <= cr["t_cyc_start"] + cr["wt"]:
                return True
            iw = cr.get("icry_win")
            if iw is not None and iw[0] <= t_q <= iw[1]:
                return True
        return False

    cur = pool_max
    min_v = pool_max
    oom_events = 0
    active_leeches: list[tuple[float, float]] = []
    tot_reg = 0.0
    tot_eff_reg = 0.0
    tot_leech = 0.0
    tot_cost_spent = 0.0
    t_2m_res = 2.0 / cyc_spin_mps

    def _integrate(t_a: float, t_b: float):
        nonlocal cur, min_v, active_leeches, tot_reg, tot_eff_reg, tot_leech, tot_cost_spent
        if t_b <= t_a + 1e-12:
            return
        t_p = t_a
        ws_cuts = []
        for cr in cyc_recs:
            if t_a < cr["t_cyc_start"] < t_b:
                ws_cuts.append(cr["t_cyc_start"])
            t_ce = cr["t_cyc_start"] + cr["wt"]
            if t_a < t_ce < t_b:
                ws_cuts.append(t_ce)
            iw = cr.get("icry_win")
            if iw is not None:
                if t_a < iw[0] < t_b:
                    ws_cuts.append(iw[0])
                if t_a < iw[1] < t_b:
                    ws_cuts.append(iw[1])
        while t_p < t_b - 1e-12:
            active_leeches = [(ex, rt) for ex, rt in active_leeches if ex > t_p + 1e-9]
            cuts = (
                [t_b]
                + [ex for ex, _ in active_leeches if t_p + 1e-9 < ex < t_b - 1e-12]
                + [wc for wc in ws_cuts if t_p + 1e-9 < wc < t_b - 1e-12]
            )
            t_nxt = min(cuts)
            seg = t_nxt - t_p
            reg_now = reg_ws1_s if _is_ws1_at(0.5 * (t_p + t_nxt)) else reg_ws2_s
            leech_now = max((rt for _, rt in active_leeches), default=0.0) if cur < pool_max - 1e-6 else 0.0
            net_rate = reg_now + leech_now - drain_s
            prev_v = cur
            if prev_v < pool_max - 1e-9 and net_rate > 1e-9 and prev_v + net_rate * seg >= pool_max - 1e-9:
                t_fill = min(seg, max(0.0, pool_max - prev_v) / net_rate)
                tot_cost_spent += drain_s * t_fill
                tot_reg += reg_now * t_fill
                tot_eff_reg += reg_now * t_fill
                if leech_now > 0.0:
                    tot_leech += leech_now * t_fill
                cur = pool_max
                active_leeches.clear()  # Verbatim Keywords.txt:417: all Leech removed at full!
                t_p += t_fill
                if t_fill <= 1e-12:
                    t_p = t_nxt
                continue
            tot_cost_spent += drain_s * seg
            tot_reg += reg_now * seg
            if cur + net_rate * seg >= pool_max - 1e-9:
                tot_eff_reg += min(reg_now, drain_s) * seg
                cur = pool_max
                active_leeches.clear()  # Verbatim Keywords.txt:417: all Leech removed at full!
            else:
                tot_eff_reg += reg_now * seg
                cur = max(0.0, cur + net_rate * seg)
                min_v = min(min_v, cur)
                if leech_now > 0.0:
                    tot_leech += leech_now * seg
            t_p = t_nxt

    def _hit_rate(un_pair: tuple[float, float], emp_pair: tuple[float, float], sc: float, p_e: float) -> float:
        return eval_empowered_leech_rate(un_pair, emp_pair, sc, p_e, leech_pct_val, leech_inc_mult)

    inst_f = max(0.0, min(1.0, float(instant_leech_frac)))

    def _apply_hit_leech(rt: float, ev_t_now: float) -> None:
        nonlocal cur, peak_inst, tot_leech
        if rt <= 0.0:
            return
        if inst_f > 1e-9 and cur < pool_max - 1e-6:
            inst_gain = min(pool_max - cur, rt * inst_f)
            if inst_gain > 0.0:
                cur += inst_gain
                tot_leech += inst_gain
                if cur >= pool_max - 1e-9:
                    cur = pool_max
                    active_leeches.clear()
        rem_rt = rt * (1.0 - inst_f)
        peak_inst = max(peak_inst, rem_rt)
        if rem_rt > 0.0 and cur < pool_max - 1e-6:
            active_leeches.append((ev_t_now + 1.0, rem_rt))

    t_prev = 0.0
    for ev_i, (ev_t, ev_k, ev_v, _, ev_ci) in enumerate(all_ev):
        _integrate(t_prev, ev_t)
        t_prev = ev_t
        bm = ev_bm[ev_i]
        p_e = ev_emp[ev_i]
        cr_ev = cyc_recs[ev_ci]
        if ev_k in ("cost_bb", "cost_icry", "cost_smark", "cost_wc", "cost_sb"):
            tot_cost_spent += ev_v
            if cur < ev_v:
                oom_events += 1
            cur = max(0.0, cur - ev_v)
            min_v = min(min_v, cur)
        elif ev_k == "cyc_hit":
            tot_cost_spent += ev_v
            if cur < ev_v:
                oom_events += 1
            cur = max(0.0, cur - ev_v)
            min_v = min(min_v, cur)
            el_c = max(0.0, ev_t - cr_ev["t_cyc_start"])
            c_mb = (1.40 if el_c >= t_2m_res else 1.0) * (1.0 if is_maa_early_real else (1.0 + min(0.40, 0.20 * el_c)))
            sc = bm * c_mb
            rt = _hit_rate(cyc_base, cyc_emp_base, sc, p_e)
            _apply_hit_leech(rt, ev_t)
        elif ev_k == "cyc_wave":
            el_c = max(0.0, ev_t - cr_ev["t_cyc_start"])
            c_mb = (1.40 if el_c >= t_2m_res else 1.0) * (1.0 if is_maa_early_real else (1.0 + min(0.40, 0.20 * el_c)))
            sc = bm * c_mb
            rt = _hit_rate(bw_base, bw_emp_base, sc, p_e) * ev_v
            _apply_hit_leech(rt, ev_t)
        elif ev_k == "bb_hit":
            rt = _hit_rate(bb_s_base, bb_s_emp_base, bm, p_e) * ev_v
            _apply_hit_leech(rt, ev_t)
        elif ev_k == "bb_expl":
            rt = _hit_rate(bb_e_base, bb_e_emp_base, bm, p_e) * ev_v
            _apply_hit_leech(rt, ev_t)
        elif ev_k == "ss_hit":
            tot_cost_spent += ev_v
            if cur < ev_v:
                oom_events += 1
            cur = max(0.0, cur - ev_v)
            min_v = min(min_v, cur)
            rt = _hit_rate(ss_base, ss_emp_base, bm, p_e)
            _apply_hit_leech(rt, ev_t)
        elif ev_k == "ss_disk":
            rt = _hit_rate(ss_d_base, ss_d_emp_base, bm, p_e) * ev_v
            _apply_hit_leech(rt, ev_t)
        elif ev_k == "wc_strike":
            sc = bm * cr_ev["wc_burgeon_m"]
            rt = _hit_rate(wc_s_un_base, wc_s_emp_base, sc, p_e)
            _apply_hit_leech(rt, ev_t)
        elif ev_k in ("wc_sand_emp", "wc_sand_un"):
            sc = bm * cr_ev["wc_burgeon_m"]
            rt = _hit_rate(wc_sn_un_base, wc_sn_emp_base, sc, p_e) * ev_v
            _apply_hit_leech(rt, ev_t)
        elif ev_k == "sb_hit":
            rt = _hit_rate(sb_base, sb_emp_base, bm, p_e)
            _apply_hit_leech(rt, ev_t)
    _integrate(t_prev, tot_time)

    avg_reg_s = tot_reg / max(0.01, tot_time)
    avg_eff_reg_s = tot_eff_reg / max(0.01, tot_time)
    avg_leech_s = tot_leech / max(0.01, tot_time)
    energy_res = (tot_eff_reg + tot_leech - tot_cost_spent) - (cur - pool_max)
    if oom_events == 0 and min_v > 1e-6:
        assert abs(energy_res) < 1e-6, f"Resource energy conservation drift: {energy_res:.3e}"
    return {
        "min_pct": round(100.0 * min_v / max(1.0, pool_max), 1),
        "end_pct": round(100.0 * cur / max(1.0, pool_max), 1),
        "avg_regen_s": round(avg_reg_s, 1),
        "avg_eff_regen_s": round(avg_eff_reg_s, 1),
        "avg_eff_leech_s": round(avg_leech_s, 1),
        "peak_inst_leech_s": round(peak_inst, 1),
        "realized_cost_s": round(tot_cost_spent / max(0.01, tot_time), 1),
        "energy_residual": round(energy_res, 9),
        "oom_events": oom_events,
        "sb_casts": prof_res["_sb_casts"],
        "first_sb_t": prof_res["_first_sb_t"],
        "icry_casts": prof_res["_icry_casts"],
        "smark_casts": prof_res["_smark_casts"],
        "p_blood_avg": prof_res["_p_blood_avg"],
        "p_sand_avg": prof_res["_p_sand_avg"],
        "zero_entry_p_blood_avg": prof_res["_zero_entry_p_blood_avg"],
        "zero_entry_p_sand_avg": prof_res["_zero_entry_p_sand_avg"],
        "sb_mark_stolen": prof_res["_sb_mark_stolen"],
        "wc_mark_landed": prof_res["_wc_mark_landed"],
        "tot_mark_consumed": prof_res.get("_tot_mark_consumed", 0.0),
        "avg_sb_dur_s": prof_res.get("_avg_sb_dur_s", 0.0),
        "wb_uptime_steady": prof_res.get("_wb_uptime_steady", 0.0),
        "wb_uptime_ttk": prof_res.get("_wb_uptime_ttk", 0.0),
        "fp_residual": prof_res.get("_fp_residual", 0.0),
    }


# ---------------------------------------------------------------------------
# Batch 3B: PoE2 1.0 Unique, Time-Lost & Standard Rare Jewel Engine Integration
# ---------------------------------------------------------------------------

MAA_META_SKILLS: frozenset[str] = je.DEFAULT_META_SKILLS | frozenset(
    {
        "Worldcutter",
        "Sandblast",
        "Bloodied Blade",
        "Sand Scour",
        "Herald of Blood",
    }
)

MAA_META_KEYSTONES: frozenset[str] = je.DEFAULT_META_KEYSTONES

MAA_META_NOTABLES: frozenset[str] = je.DEFAULT_META_NOTABLES | frozenset(
    {
        "Barbaric Strength",
        "Finality",
        "Dispatch Foes",
        "Hale Heart",
        "Bloodletting",
        "Adrenaline Rush",
        "Crushing Verdict",
        "Singular Purpose",
        "Battle Trance",
        "Pure Chaos",
        "Throatseeker",
    }
)

MAA_GOOD_NOTABLES: frozenset[str] = frozenset(
    {
        "Burning Strikes",
        "Heavy Weaponry",
        "Colossal Weapon",
        "Deafening Cries",
        "The Frenzied Bear",
        "Savagery",
        "Direct Approach",
        "Breaking Point",
        "Titanic",
        "Polymathy",
        "Jack of all Trades",
        "Tainted Strike",
        "Price of Freedom",
        "Finish the Job",
        "Blade Catcher",
        "Viciousness",
        "Deep Trance",
        "Battle Fever",
        "Honed Blade",
        "Chakra of Life",
        "Greatsword",
        "Grace of the Ancestors",
        "Shatter Palm",
    }
)

# Canonical PoE2 1.0 active skills genuinely modeled by MAA's skill level tables
MAA_SUPPORTED_PRISM_SKILLS: dict[str, tuple[str, dict[int, object]]] = {
    "Worldcutter": ("worldcutter_gem_lv", WC_FULL),
    "Cyclone": ("cyclone_gem_lv", CYC_FULL),
    "Sandblast": ("sandblast_gem_lv", SANDBLAST_TBL),
    "Sand Scour": ("sand_scour_gem_lv", SAND_SCOUR_ATK_PCT),
    "Bloodied Blade": ("bloodied_blade_gem_lv", BLOODIED_BLADE_MANA),
    "Infernal Cry": ("infernal_cry_gem_lv", ICRY_TBL),
    "Seething Metal": ("seething_metal_gem_lv", SEETHING_TBL),
    "Gladiator's Prowess": ("gladiators_prowess_gem_lv", GLADIATORS_PROWESS_MANA),
}

# Only Keystones whose PoE2 1.0 mechanics are modeled in simulate_v3_build_tier
# (Unwavering Stance excluded — stun immunity / cannot-evade-hit-stun is not modeled as a combat gate;
# Crimson Assault & Primal Hunger partial scope documented explicitly in MAA_JEWEL_ASSUMPTIONS['flesh_crucible_arbitrage'])
MAA_SUPPORTED_FLESH_CRUCIBLE_KEYSTONES: frozenset[str] = frozenset(
    {
        "Blood Magic",
        "Iron Reflexes",
        "Resolute Technique",
        "Glancing Blows",
        "Avatar of Fire",
        "Chaos Inoculation",
        "Mind Over Matter",
        "Eldritch Battery",
        "Primal Hunger",
        "Crimson Assault",
    }
)

# Explicit registry of all MAA Batch 3B jewel-engine modeling assumptions (synced to builds/maa_sword_zh_tw/PRINCIPLES.md).
MAA_JEWEL_ASSUMPTIONS: dict[str, dict[str, object]] = {
    "geometry_and_tier_gating": {
        "id": "MAA-JWL-01",
        "name": "PoE2 1.0 (x, y) Geometry (x0.84), Limit: 1 Uniqueness & Price-Tier Gating",
        "formula": (
            "All jewel loadouts are validated through core.jewel_engine.validate_jewel_loadout against tree-1.0.0.json "
            "(x, y) Euclidean coordinates scaled by JEWEL_DISTANCE_MULTIPLIER_1_0 = 0.84, 66 regular sockets (excluding "
            "ascendancy socket 17788), strict Limit: 1 per unique family (NEVER suppressed when enforce_price_cap=False), "
            "and deterministic Divine Orb tier caps (early 2/4, mid 15/25, late 75/130, chase 400/800 Div)."
        ),
        "rationale": (
            "Prevents illegal duplicate unique jewels, unallocated sockets, or Chase-tier jewels leaking into Early/Mid "
            "builds while keeping price-cap overrides cleanly isolated from mechanical legality."
        ),
    },
    "disconnected_allocations": {
        "id": "MAA-JWL-02",
        "name": "From Nothing (Small 840.0) & Controlled Metamorphosis Annular Rings (-20..-5% All Ele Res)",
        "formula": (
            "Disconnected nodes must lie directly inside From Nothing's Small (840.0) Keystone radius or Controlled "
            "Metamorphosis's annular ring around its allocated regular socket, cost 1 passive point each from the stage "
            "budget (len(alloc_nodes) + len(disconnected_nodes) <= point_budget), allow zero outward chaining, respect "
            "unlockConstraint, and strictly apply Controlled Metamorphosis all_ele_res_penalty (-20..-5%) before the "
            "75/75/75 Elemental Resistance cap check."
        ),
        "rationale": (
            "Makes disconnected passive picks compete honestly on passive-point opportunity cost and real elemental "
            "resistance headroom (no free passives, no chaining, no hidden resistance debt)."
        ),
    },
    "time_lost_radius_and_travel": {
        "id": "MAA-JWL-03",
        "name": "Time-Lost Jewels (Small/Greater/Grand -25%, PoE2DB Grants, Travel Attributes & Impale Magnitude)",
        "formula": (
            "Evaluates core.jewel_engine.evaluate_time_lost_effects on allocated Smalls & Notables inside Small/Medium/Large "
            "(840/966/1092) radius, applying Grand's -25% small-node penalty additively with of Potency (+16..24%), "
            "scaling selected +5 travel attribute nodes inside radius by (1 + net_small_effect_pct/100), and enforcing "
            "verbatim PoE2DB 1.0 mod pools (including Time-Lost Emerald Shanking Impale Magnitude scaling 0.30*(1+mag/100))."
        ),
        "rationale": (
            "Honors PoE2 1.0's exact Grand radius trade-off and travel-node scaling while validating every explicit and "
            "desecrated grant directly against committed PoE2DB JSON pools."
        ),
    },
    "prism_of_belief_gating": {
        "id": "MAA-JWL-04",
        "name": "Prism of Belief Meta-Skill Pricing & Skill-Table Legality",
        "formula": (
            "Canonicalizes skill_name and rejects any skill outside MAA_SUPPORTED_PRISM_SKILLS or any resulting gem "
            "level missing from the skill's PoE2DB level table. Worldcutter, Sandblast, Bloodied Blade, Sand Scour, "
            "and Herald of Blood are in MAA_META_SKILLS (+1=4 Div, +2=22 Div, +3=68 Div -> +3 blocked in Early/Mid)."
        ),
        "rationale": (
            "Prevents KeyError crashes on unsupported skills/levels and prices meta main-skill +3 Prisms realistically "
            "in Late/Chase rather than Early/Mid."
        ),
    },
    "flesh_crucible_arbitrage": {
        "id": "MAA-JWL-05",
        "name": "Flesh Crucible Modeled-Keystone Gate & Blood Magic less_mana Arbitrage",
        "formula": (
            "Accepts ONLY the 10 keystones in MAA_SUPPORTED_FLESH_CRUCIBLE_KEYSTONES (excluding unmodeled keystones "
            "such as Unwavering Stance and Hollow Palm Technique). Strictly applies multiplicative (10-20)% less "
            "penalties; on Blood Magic MAA (Mid/Late/Chase), less_mana is passed in build_dump_stats={'less_mana'} for "
            "honest market-arbitrage pricing (3x multiplier). Partial-scope notes: Crimson Assault models its 1.0s "
            "Bleed duration (Aggravated Bleed DoT is omitted because MAA is hit-based); Primal Hunger models 2x max "
            "Rage with 0% Rage attack-damage effect (auxiliary per-Rage conditional bonuses outside Berserk drain are omitted)."
        ),
        "rationale": (
            "Eliminates fake free keystones from unmodeled mechanics while accurately rewarding and pricing Blood Magic "
            "dump-stat arbitrage and transparently scoping partial hit-based keystones."
        ),
    },
    "megalomaniac_dedup_and_penalties": {
        "id": "MAA-JWL-06",
        "name": "Megalomaniac Canonical-ID Deduplication & Full Notable Penalty Parsing",
        "formula": (
            "Deduplicates 2-3 anointable notables by canonical node ID against allocated tree nodes (including "
            "disconnected picks) and amulet_anoint via evaluate_megalomaniac, then parses every newly granted notable "
            "through parse_v3_passive_stats including all downsides (Barbaric Strength +10% skill cost, -Ele/-Chaos Res, "
            "reduced/less Life/Mana/Armour/EV/ES/Crit/MS/Spirit)."
        ),
        "rationale": (
            "Prevents double-counting notables already allocated or anointed and ensures high-DPS notables like Barbaric "
            "Strength, Cooked, Throatseeker, and Spaghettification always pay their real sustain/defense/res penalties."
        ),
    },
    "against_the_darkness_chaos_and_spirit": {
        "id": "MAA-JWL-07",
        "name": "Against the Darkness Small-Radius (840.0) Scaling, Boss Chaos Res & Spirit",
        "formula": (
            "Evaluates 2 active PoE2 1.0 modifiers multiplied by allocated Small/Notable counts within 840.0 of socket_nid; "
            "Extra Chaos Damage is mitigated by Boss Chaos Res (30% Std / 50% Exp / 0% Clear, never inverted by Rakiata's "
            "Flow); notable_spirit adds directly to total_spirit; notable_pct_str/dex/int scales attributes cleanly."
        ),
        "rationale": (
            "Matches PoE2 1.0's 21-mod active pool and G-MON-03/G-MON-04 boss Chaos Resistance profiles without "
            "over-crediting Extra Chaos against high-res bosses."
        ),
    },
    "heart_of_the_well_mechanics": {
        "id": "MAA-JWL-08",
        "name": "Heart of the Well 2P+2S Desecrated Modifiers, Presence Isolation & Instant Leech",
        "formula": (
            "Maps all applicable 2P+2S modifiers: attack_speed_presence applies strictly to Bosses (0% on generic map "
            "clear); instant_leech splits each physical hit's leech into immediate recovery + over-time leech inside "
            "run_wc_resource_sim with exact energy conservation; mana_cost_efficiency is ignored under Blood Magic."
        ),
        "rationale": (
            "Prevents boss-only Presence attack speed from leaking into generic map clear and models instant leech "
            "honestly inside the 48-cycle Blood Magic sustain replay."
        ),
    },
    "standard_rare_poe2db_validation": {
        "id": "MAA-JWL-09",
        "name": "Standard Rare Jewel PoE2DB Pool Validation & Blood Price >=86% Raw Chaos Gate",
        "formula": (
            "Every StandardRareJewel (Ruby/Emerald/Sapphire) mod is validated against committed data/poe2db_1.0/mods_json/ "
            "ranges and affix types. All 9 jewel families compete under identical MAA hard gates: 75/75/75 Ele Res, "
            ">=86% raw Chaos Res on Blood Price Mid/Late/Chase, 48-cycle sustain_ok, Set I & Set II Str/Dex/Int legality, "
            "Spirit cap, and exact passive point budget."
        ),
        "rationale": (
            "Guarantees apples-to-apples competition between Rare, Unique, and Time-Lost jewels with zero out-of-range "
            "rolls and zero silent erosion of Blood Price's Chaos Res overcap."
        ),
    },
}


@dataclass(frozen=True)
class _RareModPoolSpec:
    stat_key: str
    base_type: str
    affix_type: str
    mod_family: str
    name: str
    min_val: float
    max_val: float
    template: str


# Mapping from (PoE2DB Name, ModFamily) -> canonical MAA StandardRareJewel stat_key
_RARE_POE2DB_TO_STAT_KEY: dict[tuple[str, str], str] = {
    ("Angry", "MaximumRage"): "max_rage",
    ("Empowering", "ExertedAttackDamage"): "inc_empowered",
    ("Clashing", "MeleeDamage"): "inc_melee",
    ("Combat", "AttackDamage"): "inc_attack",
    ("Sharpened", "PhysicalDamagePercent"): "inc_phys",
    ("Vicious", "SpecificWeaponDamage"): "inc_sword",
    ("Armoured", "IncreasedPhysicalDamageReductionRatingPercent"): "inc_armour",
    ("Blasting", "AreaOfEffect"): "inc_aoe",
    ("Flaming", "FireDamagePercentage"): "inc_fire",
    ("Chilling", "ColdDamagePercentage"): "inc_cold",
    ("Humming", "LightningDamagePercentage"): "inc_light",
    ("Chaotic", "IncreasedChaosDamage"): "inc_chaos",
    ("Prismatic", "ElementalDamagePercent"): "inc_ele",
    ("Shattering", "ArmourBreak"): "inc_armour_break",
    ("Accurate", "IncreasedAccuracyPercent"): "inc_acc",
    ("Evasive", "EvasionRatingPercent"): "inc_evasion",
    ("Shimmering", "EnergyShieldPercent"): "inc_es",
    ("of Potency", "CriticalStrikeMultiplier"): "inc_crit_dmg",
    ("of Raging", "RageOnHit"): "rage_on_melee_hit",
    ("of Frenzy", "LifeLeech"): "inc_life_leeched",
    ("of Regeneration", "LifeRegenerationRate"): "inc_life_regen_rate",
    ("of the Phoenix", "MaximumFireResist"): "max_fire_res",
    ("of the Kraken", "MaximumColdResist"): "max_cold_res",
    ("of the Leviathan", "MaximumLightningResistance"): "max_light_res",
    ("of Rallying", "WarcryCooldownSpeed"): "warcry_cdr",
    ("of Lungs", "WarcrySpeed"): "warcry_speed",
    ("of Haemophilia", "BleedDuration"): "inc_bleed_dur",
    ("of Resonating", "ArmourBreakDuration"): "inc_armour_break_dur",
    ("of Alacrity", "IncreasedAttackSpeed"): "inc_as",
    ("of Speed", "MovementVelocity"): "inc_ms",
    ("of Thirsting", "ManaLeechAmount"): "inc_mana_leeched",
    ("of Energy", "ManaRegeneration"): "mana_regen_pct",
}

_RARE_JEWEL_POOL_CACHE: dict[str, dict[str, _RareModPoolSpec]] | None = None
_RANGE_NUM_RE = re.compile(r"\((\d+(?:\.\d+)?)[—–-](\d+(?:\.\d+)?)\)")
_ONE_NUM_RE = re.compile(r"(\d+(?:\.\d+)?)")
_TAG_STRIP_RE = re.compile(r"<[^>]+>")


def _load_standard_rare_jewel_pool() -> dict[str, dict[str, _RareModPoolSpec]]:
    """Load exact PoE2DB 1.0 mod pools & roll ranges from `data/poe2db_1.0/mods_json/{Ruby,Emerald,Sapphire}.json`."""
    global _RARE_JEWEL_POOL_CACHE
    if _RARE_JEWEL_POOL_CACHE is not None:
        return _RARE_JEWEL_POOL_CACHE
    pool: dict[str, dict[str, _RareModPoolSpec]] = {}
    for base in ("Ruby", "Emerald", "Sapphire"):
        raw = json.loads((_P.MODS_DIR / f"{base}.json").read_text(encoding="utf-8"))
        bmap: dict[str, _RareModPoolSpec] = {}
        for entry in raw:
            nm = str(entry.get("Name", ""))
            fams = entry.get("ModFamilyList") or []
            fam = str(fams[0]) if fams else ""
            skey = _RARE_POE2DB_TO_STAT_KEY.get((nm, fam))
            if skey is None:
                continue
            plain = _TAG_STRIP_RE.sub("", str(entry.get("str", ""))).strip()
            m_rng = _RANGE_NUM_RE.search(plain)
            if m_rng:
                lo, hi = float(m_rng.group(1)), float(m_rng.group(2))
            else:
                m_one = _ONE_NUM_RE.search(plain)
                if not m_one:
                    continue
                lo = hi = float(m_one.group(1))
            atype = "prefix" if str(entry.get("ModGenerationTypeID", "")) == "1" else "suffix"
            bmap[skey] = _RareModPoolSpec(
                stat_key=skey,
                base_type=base,
                affix_type=atype,
                mod_family=fam,
                name=nm,
                min_val=lo,
                max_val=hi,
                template=plain,
            )
        pool[base] = bmap
    _RARE_JEWEL_POOL_CACHE = pool
    return pool


def compute_rare_mod_roll_quality(base_type: str, stat_key: str, value: float) -> float:
    """Derive exact `[0.0, 1.0]` PoE2DB roll quality from committed `{Ruby,Emerald,Sapphire}.json` bounds."""
    spec = _load_standard_rare_jewel_pool().get(base_type, {}).get(stat_key)
    if spec is None:
        return 0.5
    if spec.max_val <= spec.min_val + 1e-12:
        return 1.0
    return max(0.0, min(1.0, (float(value) - spec.min_val) / (spec.max_val - spec.min_val)))


def validate_standard_rare_jewel_poe2db(jewel: je.StandardRareJewel) -> list[str]:
    """Validate every mod & derived roll_quality on a `StandardRareJewel` against PoE2DB JSON ranges."""
    pool = _load_standard_rare_jewel_pool()
    bmap = pool.get(jewel.base_type)
    if bmap is None:
        return [f"Unknown StandardRareJewel base_type {jewel.base_type!r}"]
    errors: list[str] = []
    seen_fams: set[str] = set()
    for mod in jewel.mods:
        spec = bmap.get(mod.stat_key)
        if spec is None:
            errors.append(
                f"StandardRareJewel ({jewel.base_type}) stat_key={mod.stat_key!r} is not in PoE2DB {jewel.base_type}.json pool"
            )
            continue
        if mod.affix_type != spec.affix_type:
            errors.append(
                f"StandardRareJewel ({jewel.base_type}) {mod.stat_key!r} has affix_type={mod.affix_type!r}, "
                f"expected {spec.affix_type!r} ({spec.name})"
            )
        if spec.mod_family in seen_fams:
            errors.append(
                f"StandardRareJewel ({jewel.base_type}) duplicate mod family {spec.mod_family!r} ({mod.stat_key!r})"
            )
        seen_fams.add(spec.mod_family)
        if not (spec.min_val <= float(mod.value) <= spec.max_val):
            errors.append(
                f"StandardRareJewel ({jewel.base_type}) {mod.stat_key!r}={mod.value} outside PoE2DB "
                f"{jewel.base_type}.json range [{spec.min_val}, {spec.max_val}]"
            )
        else:
            expected_q = (
                1.0
                if spec.max_val <= spec.min_val + 1e-12
                else (float(mod.value) - spec.min_val) / (spec.max_val - spec.min_val)
            )
            if float(mod.roll_quality) < expected_q - 1e-6:
                errors.append(
                    f"StandardRareJewel ({jewel.base_type}) {mod.stat_key!r}={mod.value} has under-reported "
                    f"roll_quality={mod.roll_quality:.6f} (PoE2DB bounds [{spec.min_val}, {spec.max_val}] "
                    f"require >= {expected_q:.6f})"
                )
    return errors


def serialize_jewel(jewel: je.Jewel) -> dict[str, object]:
    """Losslessly serialize any `core.jewel_engine.Jewel` into a deterministic JSON-safe dict."""
    ci = (
        {"key": jewel.corrupt_implicit.key, "value": float(jewel.corrupt_implicit.value)}
        if jewel.corrupt_implicit is not None
        else None
    )
    base: dict[str, object] = {
        "family": jewel.family,
        "socket_nid": jewel.socket_nid,
        "corrupt_implicit": ci,
    }
    if isinstance(jewel, je.FromNothingJewel):
        base["keystone_name"] = jewel.keystone_name
    elif isinstance(jewel, je.ControlledMetamorphosisJewel):
        base["ring_name"] = jewel.ring_name
        base["all_ele_res_penalty"] = float(jewel.all_ele_res_penalty)
        base["chaos_res_penalty"] = float(jewel.chaos_res_penalty)
    elif isinstance(jewel, je.TimeLostJewel):
        base["base_type"] = jewel.base_type
        base["radius_tier"] = jewel.radius_tier
        base["small_effect_pct"] = float(jewel.small_effect_pct)
        base["notable_effect_pct"] = float(jewel.notable_effect_pct)
        base["small_grants"] = [
            {
                "stat_key": g.stat_key,
                "value": float(g.value),
                "affix_type": g.affix_type,
                "target": g.target,
                "name": g.name,
                "mod_family": g.mod_family,
                "description_match": g.description_match,
            }
            for g in jewel.small_grants
        ]
        base["notable_grants"] = [
            {
                "stat_key": g.stat_key,
                "value": float(g.value),
                "affix_type": g.affix_type,
                "target": g.target,
                "name": g.name,
                "mod_family": g.mod_family,
                "description_match": g.description_match,
            }
            for g in jewel.notable_grants
        ]
        base["desecrated_mod"] = (
            {
                "stat_key": jewel.desecrated_mod.stat_key,
                "value": float(jewel.desecrated_mod.value),
                "affix_type": jewel.desecrated_mod.affix_type,
                "target": jewel.desecrated_mod.target,
                "name": jewel.desecrated_mod.name,
                "mod_family": jewel.desecrated_mod.mod_family,
                "description_match": jewel.desecrated_mod.description_match,
            }
            if jewel.desecrated_mod is not None
            else None
        )
        base["has_liquid_contempt_fracture"] = bool(jewel.has_liquid_contempt_fracture)
    elif isinstance(jewel, je.PrismOfBeliefJewel):
        base["skill_name"] = jewel.skill_name
        base["level_bonus"] = int(jewel.level_bonus)
    elif isinstance(jewel, je.FleshCrucibleJewel):
        base["keystone_name"] = jewel.keystone_name
        base["penalty_type"] = jewel.penalty_type
        base["penalty_pct"] = float(jewel.penalty_pct)
    elif isinstance(jewel, je.MegalomaniacJewel):
        base["notables"] = list(jewel.notables)
    elif isinstance(jewel, je.AgainstTheDarknessJewel):
        base["mods"] = [{"mod_key": r.mod_key, "value": float(r.value)} for r in jewel.mods]
    elif isinstance(jewel, je.HeartOfTheWellJewel):
        base["prefixes"] = [{"mod_key": r.mod_key, "value": float(r.value)} for r in jewel.prefixes]
        base["suffixes"] = [{"mod_key": r.mod_key, "value": float(r.value)} for r in jewel.suffixes]
    elif isinstance(jewel, je.StandardRareJewel):
        base["base_type"] = jewel.base_type
        base["mods"] = [
            {
                "stat_key": m.stat_key,
                "value": float(m.value),
                "affix_type": m.affix_type,
                "roll_quality": float(m.roll_quality),
            }
            for m in jewel.mods
        ]
        base["has_liquid_contempt_fracture"] = bool(jewel.has_liquid_contempt_fracture)
    else:
        raise TypeError(f"Unsupported jewel type: {type(jewel).__name__}")
    return base


def deserialize_jewel(data: Mapping[str, object]) -> je.Jewel:
    """Reconstruct a typed `core.jewel_engine.Jewel` from a serialized dict."""
    fam = str(data["family"])
    sid = str(data["socket_nid"])
    ci_raw = data.get("corrupt_implicit")
    ci = (
        je.CorruptImplicit(key=str(ci_raw["key"]), value=float(ci_raw.get("value", 1.0)))
        if isinstance(ci_raw, Mapping)
        else None
    )
    if fam == "from_nothing":
        return je.FromNothingJewel(keystone_name=str(data["keystone_name"]), socket_nid=sid, corrupt_implicit=ci)
    if fam == "controlled_metamorphosis":
        return je.ControlledMetamorphosisJewel(
            ring_name=str(data["ring_name"]),
            socket_nid=sid,
            all_ele_res_penalty=float(data["all_ele_res_penalty"]),
            chaos_res_penalty=float(data.get("chaos_res_penalty", 0.0)),
            corrupt_implicit=ci,
        )
    if fam == "time_lost":

        def _parse_grant(gd: Mapping[str, object]) -> je.TimeLostGrant:
            return je.TimeLostGrant(
                stat_key=str(gd["stat_key"]),
                value=float(gd["value"]),
                affix_type=str(gd.get("affix_type", "prefix")),  # type: ignore[arg-type]
                target=str(gd.get("target", "notable")),  # type: ignore[arg-type]
                name=str(gd.get("name", "")),
                mod_family=str(gd.get("mod_family", "")),
                description_match=str(gd.get("description_match", "")),
            )

        dm_raw = data.get("desecrated_mod")
        return je.TimeLostJewel(
            base_type=str(data["base_type"]),  # type: ignore[arg-type]
            socket_nid=sid,
            radius_tier=str(data.get("radius_tier", "small")),  # type: ignore[arg-type]
            small_effect_pct=float(data.get("small_effect_pct", 0.0)),
            notable_effect_pct=float(data.get("notable_effect_pct", 0.0)),
            small_grants=tuple(_parse_grant(x) for x in (data.get("small_grants") or ())),  # type: ignore[arg-type]
            notable_grants=tuple(_parse_grant(x) for x in (data.get("notable_grants") or ())),  # type: ignore[arg-type]
            desecrated_mod=_parse_grant(dm_raw) if isinstance(dm_raw, Mapping) else None,
            has_liquid_contempt_fracture=bool(data.get("has_liquid_contempt_fracture", False)),
            corrupt_implicit=ci,
        )
    if fam == "prism_of_belief":
        return je.PrismOfBeliefJewel(
            skill_name=str(data["skill_name"]),
            level_bonus=int(data["level_bonus"]),  # type: ignore[arg-type]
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
            notables=tuple(str(x) for x in (data.get("notables") or ())),  # type: ignore[arg-type]
            socket_nid=sid,
            corrupt_implicit=ci,
        )
    if fam == "against_the_darkness":
        return je.AgainstTheDarknessJewel(
            socket_nid=sid,
            mods=tuple(
                je.AgainstTheDarknessModRoll(mod_key=str(m["mod_key"]), value=float(m["value"]))
                for m in (data.get("mods") or ())  # type: ignore[union-attr]
            ),
            corrupt_implicit=ci,
        )
    if fam == "heart_of_the_well":
        return je.HeartOfTheWellJewel(
            socket_nid=sid,
            prefixes=tuple(
                je.HeartOfTheWellModRoll(mod_key=str(m["mod_key"]), value=float(m["value"]))
                for m in (data.get("prefixes") or ())  # type: ignore[union-attr]
            ),
            suffixes=tuple(
                je.HeartOfTheWellModRoll(mod_key=str(m["mod_key"]), value=float(m["value"]))
                for m in (data.get("suffixes") or ())  # type: ignore[union-attr]
            ),
            corrupt_implicit=ci,
        )
    if fam == "standard_rare":
        return je.StandardRareJewel(
            base_type=str(data["base_type"]),  # type: ignore[arg-type]
            socket_nid=sid,
            mods=tuple(
                je.RareJewelMod(
                    stat_key=str(m["stat_key"]),
                    value=float(m["value"]),
                    affix_type=str(m.get("affix_type", "prefix")),  # type: ignore[arg-type]
                    roll_quality=float(m.get("roll_quality", 0.65)),
                )
                for m in (data.get("mods") or ())  # type: ignore[union-attr]
            ),
            has_liquid_contempt_fracture=bool(data.get("has_liquid_contempt_fracture", False)),
            corrupt_implicit=ci,
        )
    raise ValueError(f"Unknown serialized jewel family: {fam!r}")


def _is_jewel_price_cap_error(msg: str) -> bool:
    """Return True ONLY for exact market-price cap errors from `validate_jewel_loadout` (NEVER Limit: 1!)."""
    return (" single-jewel cap (" in msg) or (" total cap (" in msg)


def _apply_jewel_stat_delta(st: dict[str, float], extra: dict[str, float], stat_key: str, value: float) -> None:
    """Map any jewel stat delta (Rare, Time-Lost, Against the Darkness, Heart of the Well, CorruptImplicit) into MAA stats."""
    v = float(value)
    if abs(v) <= 1e-12:
        return
    # Direct stat keys present in parse_v3_passive_stats dict
    if stat_key in st:
        st[stat_key] += v
        return
    # Canonical aliases & jewel-specific stat keys
    alias_map: dict[str, str] = {
        "strength": "str",
        "dexterity": "dex",
        "intelligence": "int",
        "inc_str_pct": "pct_str",
        "inc_dex_pct": "pct_dex",
        "inc_int_pct": "pct_int",
        "lightning_res": "light_res",
        "max_lightning_res": "max_light_res",
        "gain_extra_chaos_pct": "extra_chaos",
        "extra_chaos": "extra_chaos",
        "gain_extra_cold_pct": "extra_cold_all",
        "extra_cold": "extra_cold_all",
        "gain_extra_fire_pct": "extra_fire_all",
        "extra_fire": "extra_fire_all",
        "gain_extra_lightning_pct": "extra_light_all",
        "extra_lightning": "extra_light_all",
        "armour_body_armour": "body_armour_pct",
        "evasion_body_armour": "body_evasion_pct",
        "es_body_armour": "body_es_pct",
        "skill_speed": "inc_skill_speed",
        "attack_speed": "inc_as",
        "movement_speed": "inc_ms",
        "crit_chance": "inc_crit",
        "crit_damage_bonus": "inc_crit_dmg",
        "cooldown_recovery": "inc_cdr",
        "cooldown_recovery_suffix": "inc_cdr",
        "mana_cost_efficiency": "mana_cost_eff",
        "mana_regen_rate": "mana_regen_pct",
        "mana_regen_moving": "mana_regen_pct",
        "life_regen_rate": "inc_life_regen_rate",
        "damaging_ailments_faster": "bleed_faster_pct",
        "inc_attack_dmg": "inc_attack",
        "inc_melee_dmg": "inc_melee",
        "inc_phys_dmg": "inc_phys",
        "inc_sword_dmg": "inc_sword",
        "inc_empowered_dmg": "inc_empowered",
        "inc_crit_dmg_bonus": "inc_crit_dmg",
        "inc_attack_speed": "inc_as",
        "inc_movement_speed": "inc_ms",
        "inc_area_of_effect": "inc_aoe",
        "inc_armour_pct": "inc_armour",
        "inc_evasion_pct": "inc_evasion",
        "inc_es_pct": "inc_es",
        "inc_life_pct": "pct_life",
        "inc_mana_pct": "pct_mana",
        "inc_warcry_cdr": "warcry_cdr",
        "inc_warcry_speed": "warcry_speed",
        "inc_accuracy": "inc_acc",
        "inc_bleeding_duration": "inc_bleed_dur",
        "inc_life_leech": "inc_life_leeched",
        "inc_life_regen": "inc_life_regen_rate",
    }
    mapped = alias_map.get(stat_key)
    if mapped is not None and mapped in st:
        st[mapped] += v
        return
    if stat_key == "all_max_ele_res":
        st["max_fire_res"] += v
        st["max_cold_res"] += v
        st["max_light_res"] += v
        return
    if stat_key in ("inc_global_defences", "global_armour_evasion_energy_shield"):
        st["inc_armour"] += v
        st["inc_evasion"] += v
        st["inc_es"] += v
        return
    # Dedicated jewel-engine extra buckets (boss-only Presence AS, Spirit, Instant Leech, Impale Magnitude, Lucky Lightning)
    if stat_key == "attack_speed_presence":
        extra["boss_only_as"] = extra.get("boss_only_as", 0.0) + v
    elif stat_key in ("flat_spirit", "spirit"):
        extra["flat_spirit"] = extra.get("flat_spirit", 0.0) + v
    elif stat_key == "instant_leech":
        extra["instant_leech_pct"] = extra.get("instant_leech_pct", 0.0) + v
    elif stat_key in ("impale_magnitude", "impale_magnitude_pct", "inc_impale_magnitude"):
        extra["impale_magnitude_pct"] = extra.get("impale_magnitude_pct", 0.0) + v
    elif stat_key in ("impale_extra_extract_chance", "impale_surpassing_extraction"):
        extra["impale_extra_extract_chance"] = extra.get("impale_extra_extract_chance", 0.0) + v
    elif stat_key == "lightning_lucky":
        extra["lightning_lucky_pct"] = extra.get("lightning_lucky_pct", 0.0) + v
    elif stat_key in ("inc_mana_leeched", "mana_leech_amount"):
        extra["inc_mana_leeched"] = extra.get("inc_mana_leeched", 0.0) + v
    elif stat_key in (
        "immune_maim",
        "cannot_be_hindered",
        "corrupted_blood_immunity",
        "cannot_be_blinded",
        "reduced_freeze_duration_pct",
        "reduced_ignite_duration_pct",
        "reduced_shock_duration_pct",
        "aggravate_bleeding_chance",
        "culling_strike_threshold",
        "skill_effect_duration",
        "skill_effect_duration_suffix",
        "life_regen_after_flask",
        "phys_prevented_recouped_life",
        "recoup_speed",
        "damage_recouped_as_life",
        "damage_taken_from_mana",
        "mana_cost_converted_to_life",
        "recover_life_on_kill",
        "recover_mana_on_kill",
        "stun_threshold",
        "es_to_ailment_threshold",
        "es_to_stun_threshold",
        "ele_ailment_threshold",
        "debuffs_expire_faster",
        "reduced_slow_potency",
        "rage_when_hit",
        "ailment_chance",
        "poison_chance",
        "stun_buildup",
        "exposure_effect",
        "surpassing_pierce_chance",
        "charm_free_trigger_chance",
        "charm_effect",
        "charm_recover_mana",
        "damage_companion_presence",
        "ice_crystal_life",
        "minions_life_as_extra_es",
        "minions_life_regen",
        "minions_revive_speed",
        "minions_attack_cast_speed",
        "minions_crit_chance",
        "minions_all_ele_res",
        "minions_pdr",
        "recover_life_on_poisoned_kill",
        "thorns_crit_chance",
        "phys_thorns_from_body_armour",
        "trigger_refund_half_energy",
        "cast_speed",
        "flask_duration",
        "flask_charges_gained",
        "spell_crit_chance",
        "spell_crit_damage_bonus",
    ):
        extra[stat_key] = extra.get(stat_key, 0.0) + v


def _fmt_rolled_poe2db_line(template: str, value: float) -> str:
    """Substitute PoE2DB `(lo—hi)` range token with the exact rolled value cleanly."""
    v_str = f"{round(value)}" if abs(value - round(value)) < 1e-6 else f"{value:g}"
    if _RANGE_NUM_RE.search(template):
        return _RANGE_NUM_RE.sub(v_str, template, count=1)
    return template


_CORRUPT_IMPLICIT_POB_LINES: dict[str, str] = {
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
    "cannot_be_blinded": "Cannot be Blinded",
}

_RING_DISPLAY_NAME: dict[str, str] = {
    "very_small": "Very Small",
    "small": "Small",
    "medium_small": "Medium-Small",
    "medium": "Medium",
    "medium_large": "Medium-Large",
    "large": "Large",
    "very_large": "Very Large",
    "massive": "Massive",
}

_FLESH_CRUCIBLE_PENALTY_LINE: dict[str, str] = {
    "less_damage": "{v}% less Damage",
    "less_defences": "{v}% less Defences",
    "less_life": "{v}% less maximum Life",
    "less_mana": "{v}% less maximum Mana",
    "less_ms": "{v}% less Movement Speed",
    "less_spirit": "{v}% less Spirit",
}


def jewel_to_item_summary(
    jewel: je.Jewel,
    slot_idx: int,
    geom: je.PassiveTreeGeometry | None = None,
) -> dict:
    """Convert any of the 9 `core.jewel_engine.Jewel` types into a canonical `gear_summary` dict for PoB2 & `.build` export."""
    g = geom if geom is not None else je.get_default_geometry()
    slot = f"Jewel{slot_idx}"
    lines: list[str] = []
    implicits: list[str] = []
    is_corrupted = not jewel.allows_corrupt_implicit

    if jewel.corrupt_implicit is not None:
        is_corrupted = True
        ci = jewel.corrupt_implicit
        v_s = f"{round(ci.value)}" if abs(ci.value - round(ci.value)) < 1e-6 else f"{ci.value:g}"
        implicits.append(_CORRUPT_IMPLICIT_POB_LINES[ci.key].format(v=v_s))

    if isinstance(jewel, je.FromNothingJewel):
        ks_name = g.canonical_keystone_name(jewel.keystone_name)
        rarity, name, base = "Unique", "From Nothing", "Diamond"
        lines.append(f"Passives in radius of {ks_name} can be Allocated without being connected to your tree")
    elif isinstance(jewel, je.ControlledMetamorphosisJewel):
        rarity, name, base = "Unique", "Controlled Metamorphosis", "Diamond"
        rdisp = _RING_DISPLAY_NAME[jewel.ring_name]
        lines.append(f"Only affects Passives in {rdisp} Ring")
        lines.append("Passives in Radius can be Allocated without being connected to your tree")
        pen_s = f"{jewel.all_ele_res_penalty:g}"
        lines.append(f"{pen_s}% to all Elemental Resistances")
    elif isinstance(jewel, je.TimeLostJewel):
        rarity = "Rare"
        name = f"Time-Lost {jewel.base_type} #{slot_idx}"
        base = f"Time-Lost {jewel.base_type}"
        # Verbatim PoE2DB 1.0 Time-Lost radius text (NEVER annular ring text!)
        if jewel.radius_tier == "medium":
            lines.append("Upgrades Radius to Medium")
        elif jewel.radius_tier == "large":
            lines.append("Upgrades Radius to Large")
            lines.append("25% reduced Effect of Small Passive Skills in Radius")
        if jewel.small_effect_pct > 0.0:
            lines.append(f"{jewel.small_effect_pct:g}% increased Effect of Small Passive Skills in Radius")
        if jewel.notable_effect_pct > 0.0:
            lines.append(f"{jewel.notable_effect_pct:g}% increased Effect of Notable Passive Skills in Radius")
        for is_desc, grp in (
            (False, jewel.small_grants),
            (False, jewel.notable_grants),
            (True, (jewel.desecrated_mod,) if jewel.desecrated_mod else ()),
        ):
            for gr in grp:
                spec, _ = je._validate_time_lost_grant(
                    gr,
                    base_type=jewel.base_type,
                    expected_target=None if is_desc else gr.target,
                    is_desecrated=is_desc,
                )
                prefix_lbl = (
                    "Small Passive Skills in Radius also grant "
                    if gr.target == "small"
                    else "Notable Passive Skills in Radius also grant "
                )
                body = (
                    _fmt_rolled_poe2db_line(spec.description, gr.value)
                    if spec is not None
                    else f"{gr.value:g} {gr.stat_key}"
                )
                lines.append(prefix_lbl + body)
    elif isinstance(jewel, je.PrismOfBeliefJewel):
        rarity, name, base = "Unique", "Prism of Belief", "Diamond"
        sk_name = je.canonicalize_poe2_skill_name(jewel.skill_name)
        lines.append(f"+{jewel.level_bonus} to Level of all {sk_name} Skills")
    elif isinstance(jewel, je.FleshCrucibleJewel):
        rarity, name, base = "Unique", "Flesh Crucible", "Diamond"
        ks_name = g.canonical_keystone_name(jewel.keystone_name)
        v_s = (
            f"{round(jewel.penalty_pct)}"
            if abs(jewel.penalty_pct - round(jewel.penalty_pct)) < 1e-6
            else f"{jewel.penalty_pct:g}"
        )
        lines.append(f"Allocates {ks_name}")
        lines.append(_FLESH_CRUCIBLE_PENALTY_LINE[jewel.penalty_type].format(v=v_s))
    elif isinstance(jewel, je.MegalomaniacJewel):
        rarity, name, base = "Unique", "Megalomaniac", "Diamond"
        for entry in jewel.notables:
            nid = g.resolve_anointable_notable_nid(entry)
            nm = str(g.anointable_notables[nid]["name"])
            lines.append(f"Allocates {nm}")
    elif isinstance(jewel, je.AgainstTheDarknessJewel):
        rarity, name, base = "Unique", "Against the Darkness", "Time-Lost Diamond"
        for roll in jewel.mods:
            spec = je.AGAINST_THE_DARKNESS_MODS[roll.mod_key]
            lines.append(_fmt_rolled_poe2db_line(spec.description, roll.value))
    elif isinstance(jewel, je.HeartOfTheWellJewel):
        rarity, name, base = "Unique", "Heart of the Well", "Diamond"
        for roll in jewel.prefixes:
            spec = je.HEART_OF_THE_WELL_PREFIXES[roll.mod_key]
            lines.append(_fmt_rolled_poe2db_line(spec.description, roll.value))
        for roll in jewel.suffixes:
            spec = je.HEART_OF_THE_WELL_SUFFIXES[roll.mod_key]
            lines.append(_fmt_rolled_poe2db_line(spec.description, roll.value))
    elif isinstance(jewel, je.StandardRareJewel):
        rarity, name, base = "Rare", f"Rare {jewel.base_type} #{slot_idx}", jewel.base_type
        bmap = _load_standard_rare_jewel_pool()[jewel.base_type]
        for mod in jewel.mods:
            spec = bmap.get(mod.stat_key)
            if spec is not None:
                lines.append(_fmt_rolled_poe2db_line(spec.template, mod.value))
            else:
                lines.append(f"+{mod.value:g} {mod.stat_key}")
    else:
        raise TypeError(f"Unsupported jewel type: {type(jewel).__name__}")

    if is_corrupted:
        lines.append("Corrupted")

    return {
        "slot": slot,
        "socket_nid": jewel.socket_nid,
        "family": jewel.family,
        "rarity": rarity,
        "name": name,
        "base": base,
        "ilvl": 82,
        "quality": 0,
        "implicits": implicits,
        "lines": implicits + lines,
        "augments": [],
        "anoint_name": "",
        "notes": f"Socket {jewel.socket_nid}",
        "local": {},
    }


def compute_jewel_attr_contributions(
    alloc_nodes: Sequence[str],
    eff_nodes: dict[str, dict],
    jewel_loadout: Sequence[je.Jewel] | None = None,
    disconnected_nodes: Iterable[str] | None = None,
    amulet_anoint: str | None = None,
    *,
    geom: je.PassiveTreeGeometry | None = None,
    hulking_form: bool = False,
    is_dw: bool = False,
) -> tuple[dict[str, float], list[str], dict[str, float]]:
    """
    Shared jewel-aware passive & attribute aggregator used by BOTH `engine.py` AND `builder.py` so travel
    planning, `assert_gear_attrs_legal`, and simulator attributes agree 100% identically!

    Returns `(tst_with_jewels, travel_nodes, travel_scale_ratio_by_nid)` where `travel_scale_ratio_by_nid[tnid]`
    is the additive Time-Lost small-passive effect ratio (`net_small_effect_pct / 100.0`) covering travel node `tnid`.
    """
    g = geom if geom is not None else je.get_default_geometry()
    disc_set = {str(n) for n in (disconnected_nodes or ())}
    eff_anoint_nid: str | None = None
    if amulet_anoint is not None and str(amulet_anoint):
        eff_anoint_nid = g.resolve_anointable_notable_nid(amulet_anoint)
    alloc_all = sorted({str(n) for n in alloc_nodes} | disc_set, key=int)
    tst, travel_nodes = parse_v3_passive_stats(
        alloc_all, eff_nodes, anoint_node=eff_anoint_nid, hulking_form=hulking_form, is_dw=is_dw
    )
    travel_scale_ratio: dict[str, float] = {}
    if not jewel_loadout:
        return tst, travel_nodes, travel_scale_ratio

    extra_dummy: dict[str, float] = {}
    alloc_all_set = set(alloc_all)

    def _base_node_stats(nid: str) -> dict[str, float]:
        s1, _ = parse_v3_passive_stats([nid], eff_nodes, anoint_node=None, hulking_form=False, is_dw=is_dw)
        return {k: v for k, v in s1.items() if abs(v) > 1e-9}

    for jw in jewel_loadout:
        if jw.corrupt_implicit is not None:
            _apply_jewel_stat_delta(tst, extra_dummy, jw.corrupt_implicit.key, jw.corrupt_implicit.value)
        if isinstance(jw, je.ControlledMetamorphosisJewel):
            for rk, rv in jw.resistance_deltas().items():
                _apply_jewel_stat_delta(tst, extra_dummy, rk, rv)
        elif isinstance(jw, je.MegalomaniacJewel):
            meval = je.evaluate_megalomaniac(jw, alloc_all_set, g, amulet_anoint=eff_anoint_nid)
            if meval.newly_granted_nids:
                m_st, _ = parse_v3_passive_stats(
                    list(meval.newly_granted_nids), eff_nodes, anoint_node=None, hulking_form=False, is_dw=is_dw
                )
                for k, v in m_st.items():
                    if abs(v) > 1e-9:
                        tst[k] = tst.get(k, 0.0) + v
        elif isinstance(jw, je.AgainstTheDarknessJewel):
            aeval = je.evaluate_against_the_darkness(jw, alloc_all_set, g)
            for k, v in aeval.stat_totals.items():
                _apply_jewel_stat_delta(tst, extra_dummy, k, v)
        elif isinstance(jw, je.HeartOfTheWellJewel):
            for k, v in je.evaluate_heart_of_the_well(jw).items():
                _apply_jewel_stat_delta(tst, extra_dummy, k, v)
        elif isinstance(jw, je.StandardRareJewel):
            for mod in jw.mods:
                _apply_jewel_stat_delta(tst, extra_dummy, mod.stat_key, mod.value)
        elif isinstance(jw, je.TimeLostJewel):
            teval = je.evaluate_time_lost_effects(jw, alloc_all_set, g, _base_node_stats)
            for k, v in teval.total_stat_deltas.items():
                _apply_jewel_stat_delta(tst, extra_dummy, k, v)
            s_ratio = jw.net_small_effect_pct / 100.0
            if abs(s_ratio) > 1e-12:
                for tnid in travel_nodes:
                    if tnid in teval.small_nodes:
                        travel_scale_ratio[tnid] = travel_scale_ratio.get(tnid, 0.0) + s_ratio

    return tst, travel_nodes, travel_scale_ratio


@functools.lru_cache(maxsize=32)
def _get_v3_tree_and_node_cache(
    class_name: str,
    asc_id: str,
    asc_nodes: tuple[str, ...],
    root_node: str,
    hulking_form: bool,
    is_dw: bool,
) -> tuple[TreeGraph, dict[str, dict[str, float]], set[str], set[str]]:
    tg = TreeGraph(class_name, ascendancy_id=asc_id, asc_nodes=asc_nodes, roots=[root_node])
    eff_nodes = tg.eff_nodes
    node_cache: dict[str, dict[str, float]] = {}
    travel_set: set[str] = set()
    spell_only_notables: set[str] = set()
    for nid, nobj in eff_nodes.items():
        if nid == root_node:
            continue
        st1, tr1 = parse_v3_passive_stats([nid], eff_nodes, anoint_node=None, hulking_form=hulking_form, is_dw=is_dw)
        nz = {k: v for k, v in st1.items() if abs(v) > 1e-9}
        if nz:
            node_cache[nid] = nz
        if tr1:
            travel_set.add(nid)
        if nobj.get("isNotable"):
            stxt = " ".join(nobj.get("stats", []))
            if "Spell" in stxt and not any(
                k in stxt for k in ("Attack", "Melee", "Energy Shield", "Evasion", "Armour", "Life")
            ):
                spell_only_notables.add(nid)
    return tg, node_cache, travel_set, spell_only_notables


def simulate_v3_build_tier(
    bp: V3Blueprint,
    tier: str,
    fixed_jewel_sockets: list[str] | None = None,
    fixed_alloc_nodes: list[str] | None = None,
    travel_allocs_override: dict[str, str] | None = None,
    ws2_nodes_override: list[str] | None = None,
    ws1_nodes_override: list[str] | None = None,
    items_override: list[v2_mod.LiteralItem] | None = None,
    jewel_loadout: Sequence[je.Jewel] | None = None,
    disconnected_nodes: Iterable[str] | None = None,
    amulet_anoint: str | None = None,
    enforce_price_cap: bool = True,
) -> dict:
    char_lv = {"early": 75, "mid": 85, "late": 92, "chase": 96}[tier]
    point_budget = (char_lv - 1) + 24 + bp.extra_passive_pts
    is_dw = bp.weapon_mode == "crit_dw"
    asc_small = verify_asc_nodes(bp)
    geom = je.get_default_geometry()

    eff_anoint_nid: str | None = bp.anoint_node
    eff_anoint_name: str = bp.anoint_name
    if amulet_anoint is not None:
        anoint_raw = str(amulet_anoint).strip()
        if not anoint_raw:
            eff_anoint_nid = None
            eff_anoint_name = ""
        else:
            try:
                eff_anoint_nid = geom.resolve_anointable_notable_nid(anoint_raw)
                eff_anoint_name = str(geom.anointable_notables[eff_anoint_nid]["name"])
            except (KeyError, ValueError) as exc:
                raise ValueError(f"Invalid amulet_anoint {amulet_anoint!r}: {exc}") from exc

    # 1. Build verified literal gear loadout (strip legacy Jewel* slots when explicit jewel_loadout is provided)
    prism_skill = "Worldcutter" if bp.archetype == "worldcutter" else "Cyclone"
    if items_override is not None:
        items = list(items_override)
        # Single authoritative Amulet Anoint in jewel-engine mode when amulet_anoint was not explicitly overridden:
        # match the literal Amulet1 item's anoint (e.g., Early Starter Amber Pendant has no anoint)!
        if amulet_anoint is None and jewel_loadout is not None:
            am_item = next((it for it in items if it.slot == "Amulet1"), None)
            if am_item is not None:
                lit_an = (am_item.anoint_name or "").strip()
                if not lit_an:
                    eff_anoint_nid = None
                    eff_anoint_name = ""
                else:
                    eff_anoint_nid = geom.resolve_anointable_notable_nid(lit_an)
                    eff_anoint_name = str(geom.anointable_notables[eff_anoint_nid]["name"])
    else:
        items = v3items.build_v3_loadout(
            weapon_mode=bp.weapon_mode,
            armor_mode=bp.armor_mode,
            tier=("late" if tier in ("early", "mid", "late") else "chase"),
            char_lv=char_lv,
            use_hinekora=(bp.use_hinekora and tier != "early"),
            anoint_name=eff_anoint_name,
            prism_skill=prism_skill,
        )
    if jewel_loadout is not None:
        items = [it for it in items if not it.slot.startswith("Jewel")]
    agg = v3items.aggregate_v3_loadout(items, weapon_attr_red_pct=bp.weapon_attr_red_pct)
    gg = agg["global"]

    # 2. Build exact TreeGraph + pre-parsed per-node stat table for microsecond combinatorial search!
    _START_MAP = {**v2sim.CLASS_START_NODE, "Monk": "44683"}
    root_node = "47175" if bp.pathfinder_warrior_start else _START_MAP[bp.class_name]
    tg, NODE_CACHE, TRAVEL_SET, SPELL_ONLY_NOTABLES = _get_v3_tree_and_node_cache(
        bp.class_name, bp.asc_id, tuple(bp.asc_nodes), root_node, bp.hulking_form, is_dw
    )
    eff_nodes = tg.eff_nodes
    ANOINT_ST, _ = parse_v3_passive_stats([], eff_nodes, anoint_node=eff_anoint_nid, hulking_form=False, is_dw=is_dw)

    cb_s, cb_d, cb_i = v2sim.CLASS_BASE_ATTRS[bp.class_name]
    # Exact attribute requirements across gear AND every active gem!
    # Invoker runs Infernal Cry Lv15 (113 Str) + Sniper's Mark Lv20 (157 Dex) + Herald of Ice Lv20 (157 Dex) + Ancestral Tiara (115 Int)
    # Non-Invoker Str/Dex builds run Infernal Cry Lv20 (157 Str if use_icry) + Sniper's Mark Lv12 (82 Dex)
    icry_req_str = (
        116
        if (bp.use_icry and bp.asc_id == "Monk2")
        else (157 if (bp.use_icry or bp.armor_mode == "armour_bp") else 86)
    )
    req_str = max(agg["req_str"], icry_req_str, 86)
    req_dex = max(agg["req_dex"], 157 if ("Herald of Ice" in bp.heralds or bp.invoker_blizzard) else 86)
    req_int = max(
        agg["req_int"], 115 if bp.armor_mode == "ev_es" else 25
    )  # 25 Int covers 5x Blue (+5 Int) support gems on Blood Magic builds!
    need_js = 3 if tier == "chase" else 2
    mandatory_t = list(fixed_jewel_sockets) if (tier == "chase" and fixed_jewel_sockets) else []
    if bp.armor_mode == "armour_bp" and tier != "early" and "39085" not in mandatory_t:
        mandatory_t.append("39085")  # Blood Magic keystone (0-button Life sustain + Blood Price!)
    if bp.boss_all_ws2:
        for _dn in MAA_WS2_DEAFENING_6:
            if _dn not in mandatory_t:
                mandatory_t.append(_dn)
    # PoE2 1.0 verbatim campaign bonuses (Quest_us.txt / Quest_tw.txt):
    #   Act 1 Candlemass: +20 flat Max Life; Act 4 Eye of Hinekora: +5% Max Mana;
    #   Act 4 Karui Lesson: Kaom (+30% global AR/EV/ES) OR Rakiata (15% Armour applies to Ele);
    #   Act 5 Mysterious Vial: +5% Max Life; Act 6/Atlas Res Penalty: -45% Early (pre-Vorana), -40% Mid/Late/Chase!
    camp_flat_life = 20.0
    camp_pct_life = 5.0
    camp_pct_mana = 5.0
    camp_kaom_def = 30.0 if bp.karui_lesson == "kaom" else 0.0
    camp_rakiata_ar_ele = 15.0 if bp.karui_lesson == "rakiata" else 0.0
    ele_res_pen = 45.0 if tier == "early" else 40.0

    # Weapon damage components (Set II Conviction Lucky Phys applied CONSISTENTLY to combined weapon+gear Phys range!)
    w_p_min, w_p_max = agg["weapon_phys_min"], agg["weapon_phys_max"]
    g_p_min, g_p_max = gg.get("flat_phys_min", 0.0), gg.get("flat_phys_max", 0.0)
    comb_p_min, comb_p_max = w_p_min + g_p_min, w_p_max + g_p_max
    comb_p_avg_unlucky = 0.5 * (comb_p_min + comb_p_max)
    comb_p_avg_lucky = comb_p_min + (2.0 / 3.0) * (comb_p_max - comb_p_min)
    g_c_avg = 0.5 * (gg.get("flat_cold_min", 0.0) + gg.get("flat_cold_max", 0.0))
    g_f_avg = 0.5 * (gg.get("flat_fire_min", 0.0) + gg.get("flat_fire_max", 0.0))
    base_p_hit = 0.0 if gg.get("no_phys_dmg", 0.0) > 0 else (comb_p_avg_lucky if bp.lucky_phys else comb_p_avg_unlucky)
    base_p_hit_unlucky = 0.0 if gg.get("no_phys_dmg", 0.0) > 0 else comb_p_avg_unlucky
    base_c_hit = g_c_avg
    base_f_hit = g_f_avg
    base_tot_hit = max(1.0, base_p_hit + base_c_hit + base_f_hit)
    is_inev = (gg.get("inevitable_attack_crits", 0.0) > 0) or bp.oracle_inevitable
    has_blood_magic = (bp.armor_mode == "armour_bp") and (tier != "early")

    def fast_eval(allocated: set[str]) -> float:
        st = dict(ANOINT_ST)
        tr_cnt = 0
        for nid in allocated:
            if nid == root_node:
                continue
            if nid in TRAVEL_SET:
                tr_cnt += 1
            nd = NODE_CACHE.get(nid)
            if nd:
                for k, v in nd.items():
                    st[k] = st.get(k, 0.0) + v

        # Attributes
        pm = 1.0 + st.get("pct_attr", 0.0) / 100.0
        s0 = (cb_s + st.get("str", 0.0) + gg.get("str", 0.0)) * pm
        d0 = (cb_d + st.get("dex", 0.0) + gg.get("dex", 0.0)) * pm
        i0 = (cb_i + st.get("int", 0.0) + gg.get("int", 0.0)) * pm
        need_s = max(0, math.ceil((req_str - s0) / (5.0 * pm)))
        need_d = max(0, math.ceil((req_dex - d0) / (5.0 * pm)))
        need_i = max(0, math.ceil((req_int - i0) / (5.0 * pm)))
        rem_tr = tr_cnt - (need_s + need_d + need_i)
        pen = 0.0
        if rem_tr < 0:
            pen += 3.0 * (-rem_tr)
            rem_tr = 0
        # Strictly forbid pure Spell-damage notables (e.g. Raw Power) from being allocated!
        for nid in allocated:
            if nid in SPELL_ONLY_NOTABLES:
                pen += 5.0
        tw_dmg = 0.0
        if bp.pathfinder_traveller_wisdom:
            tw_dmg = 5.0 * rem_tr
            tot_s, tot_d, tot_i = s0 + 5.0 * need_s * pm, d0 + 5.0 * need_d * pm, i0 + 5.0 * need_i * pm
        elif bp.armor_mode == "ev_es":
            # Put extra travel into Int/Dex for ES/Acc/EE
            ex_i = rem_tr // 2
            ex_d = rem_tr - ex_i
            tot_s, tot_d, tot_i = (
                s0 + 5.0 * need_s * pm,
                d0 + 5.0 * (need_d + ex_d) * pm,
                i0 + 5.0 * (need_i + ex_i) * pm,
            )
        else:
            tot_s, tot_d, tot_i = s0 + 5.0 * (need_s + rem_tr) * pm, d0 + 5.0 * need_d * pm, i0 + 5.0 * need_i * pm

        # Defenses (exact PoB2 additive Sturdy Metal + Stone Skin + EV/ES + Protect me from Harm + 1.0 Campaign Bonuses!)
        base_l = (
            28.0
            + 12.0 * char_lv
            + 2.0 * tot_s
            + st.get("flat_life", 0.0)
            + gg.get("flat_life", 0.0)
            + bp.asc_flat_life
            + camp_flat_life
        )
        sat_life = 10.0 if (st.get("sanguine_rite", 0.0) > 0 and bp.stance_mode == "blood_wc") else 0.0
        mlife = base_l * (1.0 + (st.get("pct_life", 0.0) + sat_life + camp_pct_life) / 100.0) * (1.0 + bp.asc_more_life)

        tot_inc_es = st.get("inc_es", 0.0) + gg.get("inc_es", 0.0) + asc_small["inc_es"] + camp_kaom_def
        spec_es = (agg["body_local_evasion"] / 12.0) if st.get("spectral_ward", 0.0) > 0 else 0.0
        es_tot = (agg["gear_local_es"] + gg.get("global_flat_es", 0.0) + spec_es) * max(0.2, 1.0 + tot_inc_es / 100.0)

        tot_inc_ev = st.get("inc_evasion", 0.0) + gg.get("inc_evasion", 0.0) + asc_small["inc_evasion"] + camp_kaom_def
        sub_ev = (2.0 * agg["helm_local_es"]) if st.get("subterfuge_mask", 0.0) > 0 else 0.0
        ev_tot = (agg["gear_local_evasion"] + gg.get("global_flat_ev", 0.0) + sub_ev) * max(
            0.2, 1.0 + tot_inc_ev / 100.0
        )
        if bp.invoker_protect:
            eff_ev = ev_tot * 0.75
            ar_from_ev = eff_ev
        else:
            eff_ev = ev_tot
            ar_from_ev = 0.0

        tot_inc_ar = st.get("inc_armour", 0.0) + gg.get("inc_armour", 0.0) + asc_small["inc_armour"] + camp_kaom_def
        body_ar = (
            agg["body_local_armour"]
            * max(0.2, 1.0 + (tot_inc_ar + st.get("body_armour_pct", 0.0)) / 100.0)
            * (1.50 if bp.stone_skin else 1.0)
        )
        other_ar = (
            (agg["gear_local_armour"] - agg["body_local_armour"])
            + gg.get("global_flat_ar", 0.0)
            + st.get("flat_armour", 0.0)
        ) * max(0.2, 1.0 + tot_inc_ar / 100.0)
        ar_tot = (body_ar + other_ar + ar_from_ev) * (2.0 if bp.tactician_200_ar else 1.0)

        pool = mlife + es_tot
        pmh = exact_phys_max_hit_v4(
            pool,
            ar_tot,
            gg.get("phys_taken_as_fire", 0.0),
            min(75.0 + st.get("max_fire_res", 0.0), st.get("fire_res", 0.0) + gg.get("fire_res", 0.0) - ele_res_pen),
        )
        ev_c = min(0.95, eff_ev / (eff_ev + 4.0 * 1400.0)) if eff_ev > 0 else 0.0
        ehp = pmh / max(0.12, 1.0 - 0.75 * ev_c)

        # Dynamic conditional DPS proxies (NEVER unconditional!):
        # - Finality & Dispatch Foes: exact two-phase harmonic mean over Boss HP bar ([90%->0%] w/ Blood Price, [100%->0%] w/o)
        # - Bloodletting: scaled strictly by estimated boss Bleed uptime (0.0 if no Bleed sources or no Phys damage)
        # - Adrenaline Rush: strictly 0% on single-target Boss DPS proxy!
        boss_res_f_fast = gg.get("boss_life_reserved_pct", 0.0) / 100.0
        bp_div_fast = max(0.10, 1.0 - boss_res_f_fast)
        ll_hp_share_fast = min(1.0, 0.35 / bp_div_fast)
        hl_hp_share_fast = max(0.0, 1.0 - ll_hp_share_fast)
        can_bleed_fast = (base_p_hit > 0.0) and (gg.get("no_phys_dmg", 0.0) <= 0.0)
        fast_bleed_chance = (
            (st.get("bleed_chance", 0.0) + gg.get("bleed_chance", 0.0) + bp.bleed_chance_pct) if can_bleed_fast else 0.0
        )
        has_innate_bleed_fast = can_bleed_fast and (
            bp.stance_mode == "sand_wc_blood_cyc" or (bp.archetype == "cyclone" and bp.stance_mode == "blood_sand_dw")
        )
        if not can_bleed_fast or (not has_innate_bleed_fast and fast_bleed_chance <= 1e-9):
            fast_bleed_up = 0.0
        else:
            fast_bleed_dur = (
                8.0
                * (1.0 + st.get("inc_bleed_dur", 0.0) / 100.0)
                / max(0.1, 1.0 + st.get("bleed_faster_pct", 0.0) / 100.0)
            )
            est_rate_fast = (0.55 if has_innate_bleed_fast else 0.0) + 4.0 * min(1.0, fast_bleed_chance / 100.0)
            fast_bleed_up = 1.0 - math.exp(-est_rate_fast * fast_bleed_dur)
        bleed_inc_fast = st.get("bleeding_enemy_attack_dmg", 0.0) * fast_bleed_up

        # Offense
        two_h = 0.0 if is_dw else st.get("inc_2h", 0.0)
        inc_com = (
            st.get("inc_attack", 0.0)
            + st.get("inc_melee", 0.0)
            + st.get("inc_sword", 0.0)
            + two_h
            + st.get("inc_generic_dmg", 0.0)
            + st.get("inc_area_dmg", 0.0)
            + st.get("boss_only_dmg", 0.0)
            + bleed_inc_fast
            + gg.get("inc_melee_dmg", 0.0)
            + gg.get("inc_attack_dmg", 0.0)
            + asc_small["inc_attack"]
            + tw_dmg
            + st.get("frenzy_dmg_8s", 0.0)
            + (st.get("inc_empowered", 0.0) + gg.get("inc_empowered_dmg", 0.0) if bp.use_icry else 0.0)
        )
        inc_p = 1.0 + (inc_com + st.get("inc_phys", 0.0) + (20.0 if "Herald of Blood" in bp.heralds else 0.0)) / 100.0
        inc_c = (
            1.0
            + (
                inc_com
                + st.get("inc_cold", 0.0)
                + st.get("inc_ele", 0.0)
                + gg.get("inc_cold", 0.0)
                + asc_small["inc_cold"]
                + asc_small["inc_ele"]
            )
            / 100.0
        )
        inc_f = 1.0 + (inc_com + st.get("inc_fire", 0.0) + st.get("inc_ele", 0.0) + asc_small["inc_ele"]) / 100.0
        inc_l = 1.0 + (inc_com + st.get("inc_light", 0.0) + st.get("inc_ele", 0.0) + asc_small["inc_ele"]) / 100.0

        ex_c = (
            gg.get("extra_cold_all", 0.0)
            + (15.0 if bp.invoker_blizzard else 0.0)
            + (15.0 if (bp.invoker_blizzard and st.get("frostwalker", 0.0) > 0) else 0.0)
        ) / 100.0
        ex_f = (
            gg.get("extra_fire_all", 0.0) + gg.get("sacrificial_flame_extra_fire", 0.0) + (59.0 if bp.use_icry else 0.0)
        ) / 100.0
        ex_l = (gg.get("extra_light_all", 0.0) + (15.0 if bp.invoker_thunder else 0.0)) / 100.0
        ex_p = (20.0 if (st.get("sanguine_rite", 0.0) > 0 and bp.stance_mode == "blood_wc") else 0.0) / 100.0

        # Boss res mitigations (Exp 75% Ele Res): Invoker Sunder ignores Res (1.0x), Rakiata inverts (-75% -> 1.75x) on Chase/Oro/Agnar;
        # Strict stage realism: MAA Late uses NO Rakiata's Flow (40-120+ Div Chase-only!) -> real 75% Boss Ele Res (0.25x)!
        is_maa_late_real = bp.key == "master_at_arms_blood_sand_sword" and tier == "late"
        if bp.invoker_sunder:
            c_mit, f_mit, l_mit = 1.0, 1.0, 1.0
        elif is_maa_late_real:
            c_mit, f_mit, l_mit = 0.25, 0.25, 0.25
        elif bp.use_icry or bp.weapon_mode == "oro" or bp.weapon_mode == "agnar":
            c_mit, f_mit, l_mit = 1.75, 1.75, 1.75  # Rakiata's Flow on Worldcutter!
        else:
            c_mit, f_mit, l_mit = 0.25, 0.25, 0.25

        dmg_core = (
            (base_p_hit + base_tot_hit * ex_p) * 0.80 * inc_p
            + (base_c_hit + base_tot_hit * ex_c) * c_mit * inc_c
            + (base_f_hit + base_tot_hit * ex_f + base_p_hit * st.get("extra_fire_from_phys", 0.0) / 100.0)
            * f_mit
            * inc_f
            + (base_tot_hit * ex_l + base_p_hit * st.get("extra_light_from_phys", 0.0) / 100.0) * l_mit * inc_l
        )

        # Speed + Master of the Arena + Frenzy 8s
        mota_spd = (
            15.0
            if (st.get("champ_theopolis", 0.0) > 0 and st.get("champ_sarn", 0.0) > 0)
            else (10.0 if st.get("champ_sarn", 0.0) > 0 else 0.0)
        )
        tot_as = (
            st.get("inc_as", 0.0)
            + st.get("inc_skill_speed", 0.0)
            + st.get("frenzy_speed_8s", 0.0)
            + mota_spd
            + gg.get("inc_as", 0.0)
            + gg.get("inc_skill_speed", 0.0)
            + asc_small["inc_skill_speed"]
        )
        spd_m = max(0.5, 1.0 + tot_as / 100.0)

        # Crit (exact 2p/(1+p) for Inevitable Crits!)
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
                + st.get("bleeding_enemy_crit_dmg", 0.0) * fast_bleed_up
                + asc_small["inc_crit_dmg"]
            )
            / 100.0
        )
        crit_m = (1.0 + cb * (2.0 * p_crit / (1.0 + p_crit))) if is_inev else (1.0 + p_crit * cb)

        aoe_bonus = 0.0055 * min(120.0, st.get("inc_aoe", 0.0))  # Large Cyclone AoE comfort!
        ms_bonus = 0.0030 * st.get("inc_ms", 0.0)
        dps_proxy_high = max(1.0, dmg_core * spd_m * crit_m)
        ll_hit_add = st.get("low_life_enemy_hit_dmg", 0.0)
        ll_cdb_add = st.get("low_life_enemy_crit_dmg", 0.0)
        if ll_hit_add > 0.0 or ll_cdb_add > 0.0:
            ll_frac = ll_hit_add / 100.0
            dmg_core_low = (
                (base_p_hit + base_tot_hit * ex_p) * 0.80 * (inc_p + ll_frac)
                + (base_c_hit + base_tot_hit * ex_c) * c_mit * (inc_c + ll_frac)
                + (base_f_hit + base_tot_hit * ex_f + base_p_hit * st.get("extra_fire_from_phys", 0.0) / 100.0)
                * f_mit
                * (inc_f + ll_frac)
                + (base_tot_hit * ex_l + base_p_hit * st.get("extra_light_from_phys", 0.0) / 100.0)
                * l_mit
                * (inc_l + ll_frac)
            )
            cb_low = cb + ll_cdb_add / 100.0
            crit_m_low = (1.0 + cb_low * (2.0 * p_crit / (1.0 + p_crit))) if is_inev else (1.0 + p_crit * cb_low)
            dps_proxy_low = max(1.0, dmg_core_low * spd_m * crit_m_low)
            dps_proxy = 1.0 / (hl_hp_share_fast / dps_proxy_high + ll_hp_share_fast / dps_proxy_low)
        else:
            dps_proxy = dps_proxy_high

        # Survivability floors
        if bp.armor_mode == "ev_es":
            if pmh < 5200.0:
                pen += 1.5 * (1.0 - pmh / 5200.0)
            if ehp < 18000.0:
                pen += 1.0 * (1.0 - ehp / 18000.0)
        else:
            if mlife < 3200.0:
                pen += 1.5 * (1.0 - mlife / 3200.0)
            if pmh < 4200.0:
                pen += 1.0 * (1.0 - pmh / 4200.0)

        return (
            math.log(dps_proxy)
            + 0.22 * math.log(max(1.0, pmh))
            + 0.08 * math.log(max(1.0, ehp))
            + aoe_bonus
            + ms_bonus
            - pen
        )

    if fixed_alloc_nodes is not None:
        alloc_nodes = sorted(fixed_alloc_nodes, key=int)
    else:
        opt = PassiveTreeOptimizer(
            tg,
            point_budget=point_budget,
            eval_fn=fast_eval,
            mandatory_targets=mandatory_t,
            min_jewel_sockets=need_js,
            max_target_dist=34,
            max_candidates=75,
            seed=300 + (0 if tier == "late" else 1),
        )
        opt_res = opt.optimize(n_sectors=6, ils_rounds=4)
        alloc_nodes = opt_res.alloc_nodes
    assert not (set(alloc_nodes) & SPELL_ONLY_NOTABLES), (
        f"{bp.key} ({tier}): allocated forbidden Spell-only notable(s): {set(alloc_nodes) & SPELL_ONLY_NOTABLES}"
    )

    disc_list: list[str] = sorted({str(n) for n in (disconnected_nodes or ())}, key=int)
    jewels_seq: tuple[je.Jewel, ...] = tuple(jewel_loadout) if jewel_loadout is not None else ()
    has_jewel_engine_inputs = (jewel_loadout is not None) or bool(disc_list)

    # Validate passive point budget, jewel legality, Limit: 1, PoE2DB mod pools, and tier price caps!
    jewel_validation: je.JewelLoadoutValidation | None = None
    if has_jewel_engine_inputs:
        total_pts_spent = len(alloc_nodes) + len(disc_list)
        if total_pts_spent > point_budget:
            raise ValueError(
                f"{bp.key} ({tier}): passive point budget exceeded ({len(alloc_nodes)} connected + "
                f"{len(disc_list)} disconnected = {total_pts_spent} > {point_budget})"
            )
        dump_stats_for_pricing = frozenset({"less_mana"}) if has_blood_magic else frozenset()
        jewel_validation = je.validate_jewel_loadout(
            jewels_seq,
            tier,
            alloc_nodes,
            geom,
            disconnected_nodes=disc_list,
            ascendancy_id=bp.asc_id,
            unlocked_nodes=bp.asc_nodes,
            meta_skills=MAA_META_SKILLS,
            meta_keystones=MAA_META_KEYSTONES,
            build_dump_stats=dump_stats_for_pricing,
            meta_notables=MAA_META_NOTABLES,
            good_notables=MAA_GOOD_NOTABLES,
        )
        active_val_errors = list(jewel_validation.errors)
        if not enforce_price_cap:
            # STRICTLY filter exact price-cap errors only — NEVER suppress Limit: 1 or mechanical errors!
            active_val_errors = [e for e in active_val_errors if not _is_jewel_price_cap_error(e)]
        for idx_j, jw in enumerate(jewels_seq):
            if isinstance(jw, je.StandardRareJewel):
                active_val_errors.extend(validate_standard_rare_jewel_poe2db(jw))
            elif isinstance(jw, je.PrismOfBeliefJewel):
                try:
                    sk_canon = je.canonicalize_poe2_skill_name(jw.skill_name)
                except KeyError:
                    sk_canon = ""
                if sk_canon and sk_canon not in MAA_SUPPORTED_PRISM_SKILLS:
                    active_val_errors.append(
                        f"Jewel #{idx_j} (prism_of_belief): unsupported MAA skill {sk_canon!r}; "
                        f"supported={sorted(MAA_SUPPORTED_PRISM_SKILLS)}"
                    )
            elif isinstance(jw, je.FleshCrucibleJewel):
                try:
                    ks_canon = geom.canonical_keystone_name(jw.keystone_name)
                except KeyError:
                    ks_canon = ""
                if ks_canon and ks_canon not in MAA_SUPPORTED_FLESH_CRUCIBLE_KEYSTONES:
                    active_val_errors.append(
                        f"Jewel #{idx_j} (flesh_crucible): keystone {ks_canon!r} is not modeled in MAA simulator; "
                        f"supported={sorted(MAA_SUPPORTED_FLESH_CRUCIBLE_KEYSTONES)}"
                    )
        if active_val_errors:
            raise ValueError(f"{bp.key} ({tier}) illegal jewel loadout: " + "; ".join(active_val_errors))

    alloc_js = [n for n in alloc_nodes if eff_nodes[n].get("isJewelSocket")]

    # Master at Arms 6 Weapon Set II leaf nodes + optional Weapon-Locked Set I Ruin 6-node clear/warcry branch!
    ws2_nodes: list[str] = []
    ws1_nodes: list[str] = []
    if bp.asc_id == "Duelist1" and "50042" in bp.asc_nodes:
        if ws2_nodes_override is not None:
            ws2_nodes = sorted(ws2_nodes_override, key=int)
        elif bp.boss_all_ws2 and set(MAA_WS2_DEAFENING_6).issubset(set(alloc_nodes)):
            # Set II holds the 6 Deafening Cries boss Warcry nodes (always active during bossing, 0 swaps!)
            ws2_nodes = sorted(MAA_WS2_DEAFENING_6, key=int)
        else:
            js_cur = set(alloc_js)
            sh_set = set(alloc_nodes) | {root_node}
            for _ in range(6):
                leaves = [
                    u
                    for u in sorted(sh_set - {root_node}, key=int, reverse=True)
                    if u not in js_cur and sum(1 for nb in tg.adj.get(u, ()) if nb in sh_set) == 1
                ]
                pick = leaves[0]
                sh_set.remove(pick)
                ws2_nodes.append(pick)
            ws2_nodes.sort(key=int)
        if ws1_nodes_override is not None:
            ws1_nodes = sorted(ws1_nodes_override, key=int)
        elif bp.key == "master_at_arms_blood_sand_sword":
            cand_ws1 = sorted(MAA_WS1_RUIN_6, key=int)
            if not (set(cand_ws1) & set(alloc_nodes)):
                ws1_nodes = cand_ws1
    use_ws1_ruin = bool(ws1_nodes) and (not bp.boss_all_ws2)
    ws1_full_nodes = sorted((set(alloc_nodes) - set(ws2_nodes)) | set(ws1_nodes), key=int) if ws1_nodes else alloc_nodes

    alloc_all_ws2 = sorted(set(alloc_nodes) | set(disc_list), key=int)
    alloc_all_ws1 = sorted(set(ws1_full_nodes) | set(disc_list), key=int)
    tst, travel_nodes = parse_v3_passive_stats(
        alloc_all_ws2, eff_nodes, anoint_node=eff_anoint_nid, hulking_form=bp.hulking_form, is_dw=is_dw
    )
    tst_ws1, ws1_travel_nodes = parse_v3_passive_stats(
        alloc_all_ws1, eff_nodes, anoint_node=eff_anoint_nid, hulking_form=bp.hulking_form, is_dw=is_dw
    )
    ws1_travel_allocs: dict[str, str] = {}
    for tnid in sorted(ws1_travel_nodes, key=int):
        if tnid in set(ws1_nodes):
            ws1_travel_allocs[tnid] = "str"

    # Evaluate all 9 jewel families & populate active keystones, skill bonuses, multiplicative penalties, and travel scaling
    jwl_extra: dict[str, float] = {}
    jwl_extra_ws1: dict[str, float] = {}
    prism_bonuses: dict[str, int] = {}
    active_keystones: set[str] = set()
    for nid in alloc_all_ws2:
        if nid in geom.keystones:
            active_keystones.add(geom.keystone_nid_to_name[nid])
    if has_blood_magic:
        active_keystones.add("Blood Magic")

    fc_dmg_m = 1.0
    fc_def_m = 1.0
    fc_life_m = 1.0
    fc_mana_m = 1.0
    fc_ms_m = 1.0
    fc_spirit_m = 1.0
    megalomaniac_granted: list[str] = []
    megalomaniac_duplicates: list[str] = []
    time_lost_evals: list[dict[str, object]] = []
    atd_evals: list[dict[str, object]] = []
    tl_travel_ratio_ws2: dict[str, float] = {}

    if jewels_seq:
        alloc_all_ws2_set = set(alloc_all_ws2)
        alloc_all_ws1_set = set(alloc_all_ws1)

        def _node_stats_no_travel(nid: str) -> dict[str, float]:
            s1, _ = parse_v3_passive_stats([nid], eff_nodes, anoint_node=None, hulking_form=False, is_dw=is_dw)
            return {k: v for k, v in s1.items() if abs(v) > 1e-9}

        for jw in jewels_seq:
            if jw.corrupt_implicit is not None:
                _apply_jewel_stat_delta(tst, jwl_extra, jw.corrupt_implicit.key, jw.corrupt_implicit.value)
                _apply_jewel_stat_delta(tst_ws1, jwl_extra_ws1, jw.corrupt_implicit.key, jw.corrupt_implicit.value)
            if isinstance(jw, je.ControlledMetamorphosisJewel):
                for rk, rv in jw.resistance_deltas().items():
                    _apply_jewel_stat_delta(tst, jwl_extra, rk, rv)
                    _apply_jewel_stat_delta(tst_ws1, jwl_extra_ws1, rk, rv)
            elif isinstance(jw, je.PrismOfBeliefJewel):
                sk_canon = je.canonicalize_poe2_skill_name(jw.skill_name)
                lv_key, _ = MAA_SUPPORTED_PRISM_SKILLS[sk_canon]
                prism_bonuses[lv_key] = prism_bonuses.get(lv_key, 0) + int(jw.level_bonus)
            elif isinstance(jw, je.FleshCrucibleJewel):
                ks_canon = geom.canonical_keystone_name(jw.keystone_name)
                active_keystones.add(ks_canon)
                p_mult = jw.penalty_multiplier()
                if jw.penalty_type == "less_damage":
                    fc_dmg_m *= p_mult
                elif jw.penalty_type == "less_defences":
                    fc_def_m *= p_mult
                elif jw.penalty_type == "less_life":
                    fc_life_m *= p_mult
                elif jw.penalty_type == "less_mana":
                    fc_mana_m *= p_mult
                elif jw.penalty_type == "less_ms":
                    fc_ms_m *= p_mult
                elif jw.penalty_type == "less_spirit":
                    fc_spirit_m *= p_mult
            elif isinstance(jw, je.MegalomaniacJewel):
                # Evaluate deduplication independently for Set II (boss) vs Set I (clear) so a Set II-exclusive
                # tree notable (e.g., Barbaric Strength) still grants its stats & penalties to Set I cleanly!
                meval2 = je.evaluate_megalomaniac(jw, alloc_all_ws2_set, geom, amulet_anoint=eff_anoint_nid)
                megalomaniac_granted.extend(meval2.newly_granted_notables)
                megalomaniac_duplicates.extend(meval2.duplicate_notables)
                if meval2.newly_granted_nids:
                    m_st2, _ = parse_v3_passive_stats(
                        list(meval2.newly_granted_nids), eff_nodes, anoint_node=None, hulking_form=False, is_dw=is_dw
                    )
                    for k, v in m_st2.items():
                        if abs(v) > 1e-9:
                            tst[k] = tst.get(k, 0.0) + v
                meval1 = je.evaluate_megalomaniac(jw, alloc_all_ws1_set, geom, amulet_anoint=eff_anoint_nid)
                if meval1.newly_granted_nids:
                    m_st1, _ = parse_v3_passive_stats(
                        list(meval1.newly_granted_nids), eff_nodes, anoint_node=None, hulking_form=False, is_dw=is_dw
                    )
                    for k, v in m_st1.items():
                        if abs(v) > 1e-9:
                            tst_ws1[k] = tst_ws1.get(k, 0.0) + v
            elif isinstance(jw, je.AgainstTheDarknessJewel):
                aeval2 = je.evaluate_against_the_darkness(jw, alloc_all_ws2_set, geom)
                for k, v in aeval2.stat_totals.items():
                    _apply_jewel_stat_delta(tst, jwl_extra, k, v)
                aeval1 = je.evaluate_against_the_darkness(jw, alloc_all_ws1_set, geom)
                for k, v in aeval1.stat_totals.items():
                    _apply_jewel_stat_delta(tst_ws1, jwl_extra_ws1, k, v)
                atd_evals.append(
                    {
                        "socket_nid": jw.socket_nid,
                        "small_count": aeval2.small_count,
                        "notable_count": aeval2.notable_count,
                        "stat_totals": {k: round(v, 4) for k, v in sorted(aeval2.stat_totals.items())},
                    }
                )
            elif isinstance(jw, je.HeartOfTheWellJewel):
                hotw_tot = je.evaluate_heart_of_the_well(jw)
                for k, v in hotw_tot.items():
                    _apply_jewel_stat_delta(tst, jwl_extra, k, v)
                    _apply_jewel_stat_delta(tst_ws1, jwl_extra_ws1, k, v)
            elif isinstance(jw, je.StandardRareJewel):
                for mod in jw.mods:
                    _apply_jewel_stat_delta(tst, jwl_extra, mod.stat_key, mod.value)
                    _apply_jewel_stat_delta(tst_ws1, jwl_extra_ws1, mod.stat_key, mod.value)
            elif isinstance(jw, je.TimeLostJewel):
                teval2 = je.evaluate_time_lost_effects(jw, alloc_all_ws2_set, geom, _node_stats_no_travel)
                for k, v in teval2.total_stat_deltas.items():
                    _apply_jewel_stat_delta(tst, jwl_extra, k, v)
                teval1 = je.evaluate_time_lost_effects(jw, alloc_all_ws1_set, geom, _node_stats_no_travel)
                for k, v in teval1.total_stat_deltas.items():
                    _apply_jewel_stat_delta(tst_ws1, jwl_extra_ws1, k, v)
                s_ratio = jw.net_small_effect_pct / 100.0
                if abs(s_ratio) > 1e-12:
                    for tnid in travel_nodes:
                        if tnid in teval2.small_nodes:
                            tl_travel_ratio_ws2[tnid] = tl_travel_ratio_ws2.get(tnid, 0.0) + s_ratio

    # Re-evaluate Blood Magic state if granted via Flesh Crucible / tree Keystone
    if "Blood Magic" in active_keystones:
        has_blood_magic = True

    # 3. Exact deterministic travel attribute allocation (including % Str/Dex/Int, less_attr_log, & Time-Lost travel scaling!)
    less_attr_m = math.exp(tst.get("less_attr_log", 0.0))
    pm_s = max(0.1, (1.0 + (tst["pct_attr"] + tst.get("pct_str", 0.0)) / 100.0) * less_attr_m)
    pm_d = max(0.1, (1.0 + (tst["pct_attr"] + tst.get("pct_dex", 0.0)) / 100.0) * less_attr_m)
    pm_i = max(0.1, (1.0 + (tst["pct_attr"] + tst.get("pct_int", 0.0)) / 100.0) * less_attr_m)
    s0 = (cb_s + tst["str"] + gg.get("str", 0.0)) * pm_s
    d0 = (cb_d + tst["dex"] + gg.get("dex", 0.0)) * pm_d
    i0 = (cb_i + tst["int"] + gg.get("int", 0.0)) * pm_i
    travel_allocs: dict[str, str] = {}
    cur_s, cur_d, cur_i = s0, d0, i0
    tw_dmg_exact = 0.0
    if travel_allocs_override is not None:
        for tnid in sorted(travel_nodes, key=int):
            ch = travel_allocs_override[tnid]
            travel_allocs[tnid] = ch
            tr_step = 5.0 * max(0.0, 1.0 + tl_travel_ratio_ws2.get(tnid, 0.0))
            if ch == "str":
                cur_s += tr_step * pm_s
            elif ch == "dex":
                cur_d += tr_step * pm_d
            elif ch == "int":
                cur_i += tr_step * pm_i
            else:
                tw_dmg_exact += 5.0
    else:
        for tnid in sorted(travel_nodes, key=int):
            tr_step = 5.0 * max(0.0, 1.0 + tl_travel_ratio_ws2.get(tnid, 0.0))
            if cur_s < req_str:
                travel_allocs[tnid] = "str"
                cur_s += tr_step * pm_s
            elif cur_d < req_dex:
                travel_allocs[tnid] = "dex"
                cur_d += tr_step * pm_d
            elif cur_i < req_int:
                travel_allocs[tnid] = "int"
                cur_i += tr_step * pm_i
            elif bp.pathfinder_traveller_wisdom:
                travel_allocs[tnid] = "dmg"
                tw_dmg_exact += 5.0
            elif bp.armor_mode == "ev_es":
                if cur_i <= cur_d:
                    travel_allocs[tnid] = "int"
                    cur_i += tr_step * pm_i
                else:
                    travel_allocs[tnid] = "dex"
                    cur_d += tr_step * pm_d
            else:
                travel_allocs[tnid] = "str"
                cur_s += tr_step * pm_s
    tot_str, tot_dex, tot_int = math.floor(cur_s), math.floor(cur_d), math.floor(cur_i)
    assert tot_str >= req_str and tot_dex >= req_dex and tot_int >= req_int, (
        f"{bp.key} ({tier}): attr shortfall {tot_str}/{tot_dex}/{tot_int} vs {req_str}/{req_dex}/{req_int}"
    )

    # Record complete Time-Lost evaluations INCLUDING resolved travel attribute node deltas for full diagnostics!
    if jewels_seq:
        alloc_all_ws2_set = set(alloc_all_ws2)

        def _node_stats_with_travel(nid: str) -> dict[str, float]:
            s1, tr1 = parse_v3_passive_stats([nid], eff_nodes, anoint_node=None, hulking_form=False, is_dw=is_dw)
            nz_d = {k: v for k, v in s1.items() if abs(v) > 1e-9}
            if tr1 and nid in travel_allocs and travel_allocs[nid] in ("str", "dex", "int"):
                ak = travel_allocs[nid]
                nz_d[ak] = nz_d.get(ak, 0.0) + 5.0
            return nz_d

        for jw in jewels_seq:
            if isinstance(jw, je.TimeLostJewel):
                teval_full = je.evaluate_time_lost_effects(jw, alloc_all_ws2_set, geom, _node_stats_with_travel)
                time_lost_evals.append(
                    {
                        "socket_nid": jw.socket_nid,
                        "base_type": jw.base_type,
                        "radius_tier": jw.radius_tier,
                        "small_count": teval_full.small_count,
                        "notable_count": teval_full.notable_count,
                        "net_small_effect_pct": teval_full.net_small_effect_pct,
                        "net_notable_effect_pct": teval_full.net_notable_effect_pct,
                        "total_stat_deltas": {k: round(v, 4) for k, v in sorted(teval_full.total_stat_deltas.items())},
                    }
                )

    # 4. Exact Defenses (PoB2 v0.25.0 additive Sturdy Metal + Stone Skin + EV/ES + Protect me from Harm + 1.0 Campaign Bonuses!)
    sat_life = 10.0 if (tst["sanguine_rite"] > 0 and bp.stance_mode == "blood_wc") else 0.0
    base_life = (
        28.0
        + 12.0 * char_lv
        + 2.0 * tot_str
        + tst["flat_life"]
        + gg.get("flat_life", 0.0)
        + bp.asc_flat_life
        + camp_flat_life
    )
    max_life = (
        base_life
        * max(0.1, 1.0 + (tst["pct_life"] + sat_life + camp_pct_life) / 100.0)
        * (1.0 + bp.asc_more_life)
        * math.exp(tst.get("less_life_log", 0.0))
        * fc_life_m
    )
    if "Chaos Inoculation" in active_keystones:
        max_life = 1.0

    tot_inc_es = tst["inc_es"] + gg.get("inc_es", 0.0) + asc_small["inc_es"] + camp_kaom_def
    spec_es = (agg["body_local_evasion"] / 12.0) if tst["spectral_ward"] > 0 else 0.0
    body_es_c = agg["body_local_es"] * max(0.2, 1.0 + (tot_inc_es + tst.get("body_es_pct", 0.0)) / 100.0)
    other_es_c = ((agg["gear_local_es"] - agg["body_local_es"]) + gg.get("global_flat_es", 0.0) + spec_es) * max(
        0.2, 1.0 + tot_inc_es / 100.0
    )
    max_es = (body_es_c + other_es_c) * fc_def_m

    mota_def = 45.0 if (tst["champ_theopolis"] > 0 and tst["champ_sarn"] > 0) else 0.0
    tot_inc_ev = (
        tst["inc_evasion"]
        + gg.get("inc_evasion", 0.0)
        + asc_small["inc_evasion"]
        + camp_kaom_def
        + (mota_def if mota_def else (30.0 if tst["champ_sarn"] > 0 else 0.0))
    )
    sub_ev = (2.0 * agg["helm_local_es"]) if tst["subterfuge_mask"] > 0 else 0.0
    body_ev_c = agg["body_local_evasion"] * max(0.2, 1.0 + (tot_inc_ev + tst.get("body_evasion_pct", 0.0)) / 100.0)
    other_ev_c = (
        (agg["gear_local_evasion"] - agg["body_local_evasion"]) + gg.get("global_flat_ev", 0.0) + sub_ev
    ) * max(0.2, 1.0 + tot_inc_ev / 100.0)
    raw_ev = (body_ev_c + other_ev_c) * math.exp(tst.get("less_evasion_log", 0.0)) * fc_def_m
    if bp.invoker_protect:
        eff_ev = raw_ev * 0.75
        ar_from_ev = eff_ev
    else:
        eff_ev = raw_ev
        ar_from_ev = 0.0

    tot_inc_ar = (
        tst["inc_armour"]
        + gg.get("inc_armour", 0.0)
        + asc_small["inc_armour"]
        + camp_kaom_def
        + (mota_def if mota_def else (30.0 if tst["champ_theopolis"] > 0 else 0.0))
    )
    body_ar_c = (
        agg["body_local_armour"]
        * max(0.2, 1.0 + (tot_inc_ar + tst["body_armour_pct"]) / 100.0)
        * (1.50 if bp.stone_skin else 1.0)
    )
    other_ar_c = (
        (agg["gear_local_armour"] - agg["body_local_armour"]) + gg.get("global_flat_ar", 0.0) + tst["flat_armour"]
    ) * max(0.2, 1.0 + tot_inc_ar / 100.0)
    armour = (body_ar_c + other_ar_c) * math.exp(tst.get("less_armour_log", 0.0)) * fc_def_m + ar_from_ev
    if "Iron Reflexes" in active_keystones:
        armour += eff_ev
        eff_ev = 0.0
    deflect_r = (0.20 * armour if bp.tactician_deflect else 0.0) + eff_ev * (tst["ev_to_deflect"] / 100.0)

    # Pre-compute Mana pool so Eldritch Battery / Mind Over Matter apply before Max Hit checks
    eb_es_to_mana = max_es if "Eldritch Battery" in active_keystones else 0.0
    if "Eldritch Battery" in active_keystones:
        max_es = 0.0
    raw_max_mana = (
        (40.0 + 4.0 * char_lv + 2.0 * tot_int + tst.get("flat_mana", 0.0) + gg.get("flat_mana", 0.0))
        * max(0.1, 1.0 + (camp_pct_mana + tst.get("pct_mana", 0.0)) / 100.0)
        * math.exp(tst.get("less_mana_log", 0.0))
        * fc_mana_m
    ) + eb_es_to_mana
    if has_blood_magic:
        raw_max_mana = 0.0

    raw_fire = tst["fire_res"] + gg.get("fire_res", 0.0) - ele_res_pen
    raw_cold = tst["cold_res"] + gg.get("cold_res", 0.0) - ele_res_pen
    raw_light = tst["light_res"] + gg.get("light_res", 0.0) - ele_res_pen
    raw_chaos = tst["chaos_res"] + gg.get("chaos_res", 0.0)
    net_fire = min(min(90.0, 75.0 + tst["max_fire_res"]), raw_fire)
    net_cold = min(min(90.0, 75.0 + tst["max_cold_res"]), raw_cold)
    net_light = min(min(90.0, 75.0 + tst["max_light_res"]), raw_light)
    net_chaos = (
        100.0
        if "Chaos Inoculation" in active_keystones
        else min(min(90.0, 75.0 + tst.get("max_chaos_res", 0.0)), raw_chaos)
    )
    min_ch_req = 35.0 if tier == "early" else 75.0
    assert net_fire >= 75.0 and net_cold >= 75.0 and net_light >= 75.0 and net_chaos >= min_ch_req, (
        f"{bp.key} ({tier}): Uncapped Res {net_fire}/{net_cold}/{net_light}/{net_chaos} "
        f"(raw {raw_fire:.1f}/{raw_cold:.1f}/{raw_light:.1f}/{raw_chaos:.1f})"
    )
    # Enforce MAA Blood Price >= 86% raw Chaos Res overcap gate (Greater Body Rune stays honest!)
    if (
        bp.key == "master_at_arms_blood_sand_sword"
        and has_blood_magic
        and gg.get("blood_price_pct", 0.0) > 0.0
        and "Chaos Inoculation" not in active_keystones
    ):
        assert raw_chaos >= 86.0 - 1e-9, (
            f"{bp.key} ({tier}): Blood Price raw Chaos Res {raw_chaos:.1f}% < 86.0% overcap gate!"
        )

    mom_mana_pool = raw_max_mana if ("Mind Over Matter" in active_keystones and not has_blood_magic) else 0.0
    pool_tot = max_life + max_es + mom_mana_pool
    eff_ar_hit = armour * (2.0 if bp.tactician_200_ar else 1.0)
    static_phys_mh = exact_phys_max_hit_v4(pool_tot, eff_ar_hit, gg.get("phys_taken_as_fire", 0.0), net_fire)
    min_ele_res = min(net_fire, net_cold, net_light)
    static_ele_mh = exact_ele_max_hit_v4(pool_tot, eff_ar_hit, min_ele_res, camp_rakiata_ar_ele)
    static_chaos_mh = (
        999_999_999.0
        if "Chaos Inoculation" in active_keystones
        else (max_life + mom_mana_pool + max_es / 2.0) / max(0.10, 1.0 - net_chaos / 100.0)
    )
    ev_c = min(0.95, eff_ev / (eff_ev + 4.0 * 1400.0)) if eff_ev > 0 else 0.0
    defl_c = min(0.95, deflect_r / (deflect_r + 4.0 * 1400.0)) if deflect_r > 0 else 0.0
    if "Glancing Blows" in active_keystones:
        ev_c = ev_c * ev_c
        defl_c = 1.0 - (1.0 - defl_c) * (1.0 - defl_c)
    ehp_norm = static_phys_mh / max(0.08, (1.0 - 0.75 * ev_c) * (1.0 - 0.40 * defl_c))

    # 5. Exact Spirit Budget (Invoker Lead me through Grace: +1 per 20 Body EV, +1 per 8 Body ES!)
    if bp.invoker_grace:
        total_spirit = math.floor(
            (
                math.floor(agg["body_local_evasion"] / 20.0)
                + math.floor(agg["body_local_es"] / 8.0)
                + jwl_extra.get("flat_spirit", 0.0)
            )
            * fc_spirit_m
        )
    else:
        total_spirit = math.floor(
            (100.0 + gg.get("spirit", 0.0) + jwl_extra.get("flat_spirit", 0.0))
            * (1.0 + asc_small["inc_spirit"] / 100.0)
            * fc_spirit_m
        )
    sp_res_eff_div = max(0.2, 1.0 + tst.get("spirit_res_eff", 0.0) / 100.0)
    sp_mult = (0.50 if bp.tactician_solid_plan else 1.0) / sp_res_eff_div

    # Spirit reservations: Heralds (30 ea), Seething Metal (30), Combat Frenzy (30), Ghost Dance (30), War Banner (30), Berserk (30), Vitality II (+40 only if spare Spirit!)
    sp_used = 0
    active_spirit_gems: list[str] = []
    for h in bp.heralds:
        sp_used += math.ceil(30 * sp_mult)
        active_spirit_gems.append(h)
    if bp.use_seething_metal and sp_used + math.ceil(30 * sp_mult) <= total_spirit:
        sp_used += math.ceil(30 * sp_mult)
        active_spirit_gems.append("Seething Metal")
    use_combat_frenzy = (bp.weapon_mode == "agnar" or bp.tactician_suppress_pin) and (
        sp_used + math.ceil(30 * sp_mult) <= total_spirit
    )
    if use_combat_frenzy:
        sp_used += math.ceil(30 * sp_mult)
        active_spirit_gems.append("Combat Frenzy")
    use_ghost_dance = (bp.armor_mode == "ev_es") and (sp_used + math.ceil(30 * sp_mult) <= total_spirit)
    if use_ghost_dance:
        sp_used += math.ceil(30 * sp_mult)
        active_spirit_gems.append("Ghost Dance")
    wb_sp = math.floor(30 * sp_mult / 1.10)  # War Banner 20Q = 10% increased Reservation Efficiency -> 27 Spirit!
    use_war_banner = sp_used + wb_sp <= total_spirit
    if use_war_banner:
        sp_used += wb_sp
        active_spirit_gems.append("War Banner")
    use_berserk = (
        has_blood_magic
        or (
            gg.get("phys_life_leech", 0.0) >= 5.0
            and bp.weapon_mode not in ("agnar", "oro")
            and not (bp.key == "master_at_arms_blood_sand_sword" and tier == "early")
        )
    ) and (sp_used + math.ceil(30 * sp_mult) <= total_spirit)
    use_precision1_on_berserk = False
    if use_berserk:
        sp_used += math.ceil(30 * sp_mult)
        active_spirit_gems.append("Berserk")
        if sp_used + math.ceil(10 * sp_mult) <= total_spirit:
            sp_used += math.ceil(10 * sp_mult)  # Precision I (+10 Spirit, +30% Accuracy Rating) on Berserk!
            use_precision1_on_berserk = True
    use_her_decl_active = (
        False  # C2: Her Declaration only triggers for 4s on entering Presence (not permanent on melee bosses!)
    )
    intimidate_m_v4 = 1.0
    use_vitality = has_blood_magic and (sp_used + math.ceil(40 * sp_mult) <= total_spirit)
    if use_vitality:
        sp_used += math.ceil(40 * sp_mult)  # Vitality II hosted on Herald only when spare Spirit allows!

    # 6. Exact Gem Levels (NO double-counting; Prism of Belief validates skill table bounds cleanly!)
    base_gem_lv = {"early": 17, "mid": 19, "late": 20, "chase": 21}[tier]
    melee_plus = int(gg.get("melee_gem_lv", 0.0))
    wc_prism = int(gg.get("worldcutter_gem_lv", 0.0)) + prism_bonuses.get("worldcutter_gem_lv", 0)
    cyc_prism = int(gg.get("cyclone_gem_lv", 0.0)) + prism_bonuses.get("cyclone_gem_lv", 0)
    sb_prism = prism_bonuses.get("sandblast_gem_lv", 0)
    icry_prism = prism_bonuses.get("infernal_cry_gem_lv", 0)
    ss_prism = prism_bonuses.get("sand_scour_gem_lv", 0)
    bb_prism = prism_bonuses.get("bloodied_blade_gem_lv", 0)
    sm_prism = prism_bonuses.get("seething_metal_gem_lv", 0)
    gp_prism = prism_bonuses.get("gladiators_prowess_gem_lv", 0)
    wc_lv = base_gem_lv + melee_plus + wc_prism
    cyc_lv = base_gem_lv + melee_plus + cyc_prism
    sb_lv = min(20, base_gem_lv) + melee_plus + sb_prism
    sm_lv = min(20, base_gem_lv) + sm_prism
    icry_lv = (16 if bp.asc_id == "Monk2" else min(20, base_gem_lv)) + icry_prism
    if has_jewel_engine_inputs:
        for _sk_lbl, _lv_val, _tbl_ref in (
            ("Worldcutter", wc_lv, WC_FULL),
            ("Cyclone", cyc_lv, CYC_FULL),
            ("Sandblast", sb_lv, SANDBLAST_TBL),
            ("Infernal Cry", icry_lv, ICRY_TBL),
            ("Seething Metal", sm_lv, SEETHING_TBL),
        ):
            if _lv_val not in _tbl_ref:
                raise ValueError(
                    f"{bp.key} ({tier}): {_sk_lbl} effective level {_lv_val} not supported in PoE2DB skill table "
                    f"[{min(_tbl_ref)}, {max(_tbl_ref)}]"
                )
    else:
        wc_lv = min(40, wc_lv)
        cyc_lv = min(40, cyc_lv)
        sb_lv = min(40, sb_lv)
        sm_lv = min(40, sm_lv)
        icry_lv = min(40, icry_lv)

    # 7. Exact Hit & Combat Rotation Model (Exp 75/50 Uber Arbiter 32M HP + Std 50/30 + Map Clear!)
    prec1_acc = 30.0 if use_precision1_on_berserk else 0.0
    rt_active = "Resolute Technique" in active_keystones
    if rt_active:
        is_inev = False
    tot_acc = (
        (6.0 * char_lv + 6.0 * tot_dex + gg.get("flat_acc", 0.0))
        * max(0.1, 1.0 + (tst["inc_acc"] + asc_small["inc_acc"] + prec1_acc) / 100.0)
        * (2.0 if rt_active else 1.0)
    )
    raw_hit = min(125.0, round(100.0 * 1.25 * tot_acc / (tot_acc + 0.3 * 1200.0)))
    hit_chance = min(1.0, raw_hit / 100.0)
    eb_crit = agg["weapon_crit"] + ((0.25 * max(0.0, raw_hit - 100.0)) if bp.amazon_crit_strike else 0.0)
    p_crit = (
        0.0
        if rt_active
        else max(
            0.0,
            min(
                1.0,
                (eb_crit / 100.0)
                * max(0.0, 1.0 + (tst["inc_crit"] + gg.get("inc_crit", 0.0) + asc_small["inc_crit"]) / 100.0),
            ),
        )
    )
    cdb_base = (
        1.0
        + (
            tst["inc_crit_dmg"]
            + gg.get("inc_crit_dmg", 0.0)
            + gg.get("crit_mult_flat", 0.0)
            + tst["boss_only_crit_dmg"]
            + asc_small["inc_crit_dmg"]
        )
        / 100.0
    )
    crit_mult = (1.0 + cdb_base * (2.0 * p_crit / (1.0 + p_crit))) if is_inev else (1.0 + p_crit * cdb_base)
    cdb_low_life = cdb_base + tst["low_life_enemy_crit_dmg"] / 100.0
    crit_mult_low_life = (
        (1.0 + cdb_low_life * (2.0 * p_crit / (1.0 + p_crit))) if is_inev else (1.0 + p_crit * cdb_low_life)
    )
    crit_mult_clear = (
        1.0
        + (
            1.0
            + (
                tst["inc_crit_dmg"]
                + gg.get("inc_crit_dmg", 0.0)
                + gg.get("crit_mult_flat", 0.0)
                + asc_small["inc_crit_dmg"]
            )
            / 100.0
        )
        * (2.0 * p_crit / (1.0 + p_crit))
        if is_inev
        else 1.0
        + p_crit
        * (
            1.0
            + (
                tst["inc_crit_dmg"]
                + gg.get("inc_crit_dmg", 0.0)
                + gg.get("crit_mult_flat", 0.0)
                + asc_small["inc_crit_dmg"]
            )
            / 100.0
        )
    )
    # Isolated Set I (Ruin) Crit, Hit Chance & Attack Speed (ZERO leakage from Set II-only nodes like 50562!)
    tot_acc_ws1 = (
        (6.0 * char_lv + 6.0 * tot_dex + gg.get("flat_acc", 0.0))
        * max(0.1, 1.0 + (tst_ws1["inc_acc"] + asc_small["inc_acc"]) / 100.0)
        * (2.0 if rt_active else 1.0)
    )
    raw_hit_ws1 = min(125.0, round(100.0 * 1.25 * tot_acc_ws1 / (tot_acc_ws1 + 0.3 * 1200.0)))
    hit_chance_ws1 = min(1.0, raw_hit_ws1 / 100.0)
    eb_crit_ws1 = agg["weapon_crit"] + ((0.25 * max(0.0, raw_hit_ws1 - 100.0)) if bp.amazon_crit_strike else 0.0)
    p_crit_ws1 = (
        0.0
        if rt_active
        else max(
            0.0,
            min(
                1.0,
                (eb_crit_ws1 / 100.0)
                * max(0.0, 1.0 + (tst_ws1["inc_crit"] + gg.get("inc_crit", 0.0) + asc_small["inc_crit"]) / 100.0),
            ),
        )
    )
    cdb_base_ws1 = (
        1.0
        + (
            tst_ws1["inc_crit_dmg"]
            + gg.get("inc_crit_dmg", 0.0)
            + gg.get("crit_mult_flat", 0.0)
            + tst_ws1["boss_only_crit_dmg"]
            + asc_small["inc_crit_dmg"]
        )
        / 100.0
    )
    crit_mult_ws1 = (
        (1.0 + cdb_base_ws1 * (2.0 * p_crit_ws1 / (1.0 + p_crit_ws1))) if is_inev else (1.0 + p_crit_ws1 * cdb_base_ws1)
    )
    cdb_low_life_ws1 = cdb_base_ws1 + tst_ws1["low_life_enemy_crit_dmg"] / 100.0
    crit_mult_low_life_ws1 = (
        (1.0 + cdb_low_life_ws1 * (2.0 * p_crit_ws1 / (1.0 + p_crit_ws1)))
        if is_inev
        else (1.0 + p_crit_ws1 * cdb_low_life_ws1)
    )
    crit_mult_clear_ws1 = (
        1.0
        + (
            1.0
            + (
                tst_ws1["inc_crit_dmg"]
                + gg.get("inc_crit_dmg", 0.0)
                + gg.get("crit_mult_flat", 0.0)
                + asc_small["inc_crit_dmg"]
            )
            / 100.0
        )
        * (2.0 * p_crit_ws1 / (1.0 + p_crit_ws1))
        if is_inev
        else 1.0
        + p_crit_ws1
        * (
            1.0
            + (
                tst_ws1["inc_crit_dmg"]
                + gg.get("inc_crit_dmg", 0.0)
                + gg.get("crit_mult_flat", 0.0)
                + asc_small["inc_crit_dmg"]
            )
            / 100.0
        )
    )

    mota_spd = (
        15.0 if (tst["champ_theopolis"] > 0 and tst["champ_sarn"] > 0) else (10.0 if tst["champ_sarn"] > 0 else 0.0)
    )
    boss_presence_as = jwl_extra.get("boss_only_as", 0.0)
    tot_inc_as_clear = (
        tst["inc_as"]
        + tst["inc_skill_speed"]
        + tst["frenzy_speed_8s"]
        + mota_spd
        + gg.get("inc_as", 0.0)
        + gg.get("inc_skill_speed", 0.0)
        + asc_small["inc_skill_speed"]
    )
    tot_inc_as = tot_inc_as_clear + boss_presence_as
    mota_spd_ws1 = (
        15.0
        if (tst_ws1["champ_theopolis"] > 0 and tst_ws1["champ_sarn"] > 0)
        else (10.0 if tst_ws1["champ_sarn"] > 0 else 0.0)
    )
    tot_inc_as_ws1_clear = (
        tst_ws1["inc_as"]
        + tst_ws1["inc_skill_speed"]
        + tst_ws1["frenzy_speed_8s"]
        + mota_spd_ws1
        + gg.get("inc_as", 0.0)
        + gg.get("inc_skill_speed", 0.0)
        + asc_small["inc_skill_speed"]
    )
    tot_inc_as_ws1 = tot_inc_as_ws1_clear + boss_presence_as

    # Explicit 0.5s Glory ICD model (Keywords.txt:4443: max 1 Glory trigger per 0.5s per monster; Unique boss Power = 20 x 50% less Glory from Unique Monsters [War_Banner.txt:111-115, Sandblast.txt:97-101] = 10 Glory / 0.5s).
    # Average inter-trigger spacing under continuous hitting is icd_s + 0.5 / hits_per_s (zero synthetic dt-aliasing!).
    # War Banner explicitly sets `active skill can generate glory even if an instance of this skill is active [1]` (War_Banner.txt:154)!
    def sim_glory_uptime(
        hits_per_s: float,
        duration_s: float,
        max_glory: float = 100.0,
        glory_per_hit: float = 10.0,
        icd_s: float = 0.5,
        can_gen_while_active: bool = False,
        fight_dur_s: float = 180.0,
    ) -> tuple[float, float]:
        if hits_per_s <= 0.0 or fight_dur_s <= 0.0:
            return 0.0, 999.0
        cast_t = 0.45
        n_triggers = max(1.0, max_glory / glory_per_hit)
        step_g = icd_s + 0.5 / hits_per_s
        charge_t = (n_triggers - 1.0) * step_g
        period = (max(duration_s, charge_t) + cast_t) if can_gen_while_active else (charge_t + cast_t + duration_s)
        rem = max(0.0, fight_dur_s - (charge_t + cast_t))
        if rem <= 0.0:
            return 0.0, period
        n_full = int(rem // period)
        tail = rem - n_full * period
        active_time = n_full * duration_s + min(duration_s, tail)
        return min(1.0, active_time / fight_dur_s), period

    # Estimate boss hit rate for Glory ICD simulation (Cyclone/Worldcutter easily >= 3 hits/s -> saturates 0.5s ICD!)
    est_hits_s = max(3.0, agg["weapon_aps"] * 3.30 * (1.0 + tot_inc_as / 100.0))
    wb_uptime, wb_cycle_s = (
        sim_glory_uptime(est_hits_s, 13.5, can_gen_while_active=True, fight_dur_s=180.0)
        if use_war_banner
        else (0.0, 999.0)
    )
    wb_more = 1.0 + 0.25 * wb_uptime
    wb_as_add = 25.0 * wb_uptime

    # Rage (base 30 + Berserk 20Q +5 max Rage + tree + gear; Primal Hunger doubles max Rage with 0% Rage effect!)
    max_rage = int(30 + (5 if use_berserk else 0) + tst["max_rage"] + gg.get("max_rage", 0.0))
    if "Primal Hunger" in active_keystones:
        max_rage *= 2
        rage_eff = 0.0
    else:
        rage_eff = (1.65 if bp.asc_id == "Monk2" else (1.68 if tier == "mid" else 1.69)) if use_berserk else 1.0
    # Time-resolved 0.5s-ICD Rage ramp simulator (Rage.txt:796 / Keywords.txt: max 1 Rage-on-hit trigger per 0.5s, 4.0s grace before 5/s decay!)
    # Parse real Rage-on-melee-hit sources from passive tree (e.g. node 60068) + gear/jewels (e.g. Ruby jewel +1).
    has_rage3 = use_berserk or (bp.armor_mode != "ev_es")
    rage_on_hit_ws2 = float(tst.get("rage_on_melee_hit", 0.0) + gg.get("rage_on_melee_hit", 0.0))
    rage_on_hit_ws1 = float(
        (tst_ws1.get("rage_on_melee_hit", 0.0) if use_ws1_ruin else tst.get("rage_on_melee_hit", 0.0))
        + gg.get("rage_on_melee_hit", 0.0)
    )

    def sim_time_avg_rage(
        fight_dur_s: float, weave_t: float, cycle_len_s: float, pure_cyc: bool = False
    ) -> tuple[float, float]:
        if not has_rage3 and rage_on_hit_ws1 <= 0.0 and rage_on_hit_ws2 <= 0.0:
            return 0.0, 0.0
        dt = 0.02
        rage = 0.0
        last_gain = -1e9
        t = 0.0
        rage_area = 0.0
        below_max_area = 0.0
        dur = max(dt, fight_dur_s)
        cyc_gain = (5.0 if has_rage3 else 0.0) + rage_on_hit_ws1
        while t < dur - 1e-12:
            seg = min(dt, dur - t)
            phase = t % max(0.5, cycle_len_s)
            if pure_cyc:
                # Continuous 6s Blood-Enhanced Cyclone (periodic refresh gap of cycle_len_s - weave_t!)
                hitting_cyc = phase < weave_t
                if hitting_cyc and (t - last_gain >= 0.50 - 1e-9):
                    rage = min(float(max_rage), rage + cyc_gain)
                    last_gain = t
            else:
                # Worldcutter cycle: [0, weave_t] Cyclone weave -> Sand Scour hit at weave_t -> Cry/Mark/WC channel -> WC hit at cycle_len_s
                if phase <= weave_t:
                    if cyc_gain > 0.0 and (t - last_gain >= 0.50 - 1e-9):
                        rage = min(float(max_rage), rage + cyc_gain)
                        last_gain = t
                elif abs(phase - weave_t) < dt or (cycle_len_s - phase) <= dt:
                    if rage_on_hit_ws2 > 0.0 and (t - last_gain >= 0.50 - 1e-9):
                        rage = min(float(max_rage), rage + rage_on_hit_ws2)
                        last_gain = t
            # Verbatim PoE2 1.0 Rage decay (Rage.txt:796 / Keywords.txt): 4.0s pause after gaining Rage or being Hit, then 1 Rage lost per 0.2s (5/s)!
            if t - last_gain > 4.0:
                rage = max(0.0, rage - 5.0 * seg)
            rage_area += rage * seg
            if rage < float(max_rage) - 1e-6:
                below_max_area += seg
            t += seg
        return rage_area / dur, below_max_area / dur

    avg_rage, avg_rage_below_max = sim_time_avg_rage(30.0, 1.0, 3.8, pure_cyc=(bp.archetype == "cyclone"))
    rage_more = 1.0 + (avg_rage * rage_eff) / 100.0

    def sim_event_stream_rage(
        all_ev: list[tuple[float, str, float, bool, int]],
        tot_sched_t: float,
        fight_dur_s: float,
    ) -> tuple[float, float]:
        """Exact analytical event-stream Rage integrator over real scheduled melee hits in all_ev (0.5s ICD, 4.0s grace, 5/s decay)."""
        if not has_rage3 and rage_on_hit_ws1 <= 0.0 and rage_on_hit_ws2 <= 0.0:
            return 0.0, 0.0
        dur = max(0.01, fight_dur_s)
        cyc_gain = (5.0 if has_rage3 else 0.0) + rage_on_hit_ws1
        # Build deterministic (p == 1.0) melee hit stream over [0, dur] (tile steady second half if dur > tot_sched_t)
        hits: list[tuple[float, float]] = []
        for ev_t, ev_k, ev_v, _, _ in all_ev:
            if ev_t > dur + 1e-12:
                break
            if ev_k == "cyc_hit":
                if cyc_gain > 0.0:
                    hits.append((ev_t, cyc_gain))
            elif ev_k in ("ss_hit", "wc_strike", "sb_hit"):
                if rage_on_hit_ws2 > 0.0:
                    hits.append((ev_t, rage_on_hit_ws2))
            elif ev_k in ("bb_hit", "bb_expl", "ss_disk", "wc_sand_emp", "wc_sand_un"):
                if rage_on_hit_ws2 > 0.0 and ev_v >= 1.0 - 1e-9:
                    hits.append((ev_t, rage_on_hit_ws2))
        if dur > tot_sched_t + 1e-9 and tot_sched_t > 1.0:
            t_mid = 0.5 * tot_sched_t
            span = tot_sched_t - t_mid
            tail_hits: list[tuple[float, float]] = []
            for ev_t, ev_k, ev_v, _, _ in all_ev:
                if ev_t < t_mid - 1e-12:
                    continue
                if ev_k == "cyc_hit":
                    if cyc_gain > 0.0:
                        tail_hits.append((ev_t - t_mid, cyc_gain))
                elif ev_k in ("ss_hit", "wc_strike", "sb_hit"):
                    if rage_on_hit_ws2 > 0.0:
                        tail_hits.append((ev_t - t_mid, rage_on_hit_ws2))
                elif ev_k in ("bb_hit", "bb_expl", "ss_disk", "wc_sand_emp", "wc_sand_un"):
                    if rage_on_hit_ws2 > 0.0 and ev_v >= 1.0 - 1e-9:
                        tail_hits.append((ev_t - t_mid, rage_on_hit_ws2))
            offset = tot_sched_t
            while offset < dur - 1e-12 and tail_hits:
                for dt_h, g_h in tail_hits:
                    t_h = offset + dt_h
                    if t_h > dur + 1e-12:
                        break
                    hits.append((t_h, g_h))
                offset += span

        rage = 0.0
        last_gain = -1e9
        t_cur = 0.0
        rage_area = 0.0
        below_max_area = 0.0
        max_r_f = float(max_rage)

        def _adv_rage(t_to: float):
            nonlocal rage, t_cur, rage_area, below_max_area
            if t_to <= t_cur + 1e-12:
                return
            t_dec = min(t_to, max(t_cur, last_gain + 4.0))
            if t_dec > t_cur:
                seg_c = t_dec - t_cur
                rage_area += rage * seg_c
                if rage < max_r_f - 1e-6:
                    below_max_area += seg_c
            if t_to > t_dec:
                seg_d = t_to - t_dec
                if rage > 0.0:
                    t_zero = min(t_to, t_dec + rage / 5.0)
                    dt_act = t_zero - t_dec
                    r_end = max(0.0, rage - 5.0 * dt_act)
                    rage_area += 0.5 * (rage + r_end) * dt_act
                    rage = r_end
                # Once decay begins (or at 0), Rage is strictly below max across (t_dec, t_to]
                below_max_area += seg_d
            t_cur = t_to

        for h_t, h_gain in hits:
            if h_t > dur:
                break
            _adv_rage(h_t)
            if h_gain > 0.0 and (h_t - last_gain) >= 0.50 - 1e-9:
                rage = min(max_r_f, rage + h_gain)
                last_gain = h_t
        _adv_rage(dur)
        return rage_area / dur, below_max_area / dur

    # Common Increased Damage buckets (Set II for Worldcutter/Bossing; Set I for Weapon-Locked Ruin Cyclone!)
    two_h = 0.0 if is_dw else tst["inc_2h"]
    inc_common = (
        tst["inc_attack"]
        + tst["inc_melee"]
        + tst["inc_sword"]
        + two_h
        + tst["inc_generic_dmg"]
        + tst["inc_area_dmg"]
        + tst["boss_only_dmg"]
        + gg.get("inc_melee_dmg", 0.0)
        + gg.get("inc_attack_dmg", 0.0)
        + asc_small["inc_attack"]
        + tw_dmg_exact
        + tst["frenzy_dmg_8s"]
    )
    two_h_ws1 = 0.0 if is_dw else tst_ws1["inc_2h"]
    inc_common_ws1 = (
        tst_ws1["inc_attack"]
        + tst_ws1["inc_melee"]
        + tst_ws1["inc_sword"]
        + two_h_ws1
        + tst_ws1["inc_generic_dmg"]
        + tst_ws1["inc_area_dmg"]
        + tst_ws1["boss_only_dmg"]
        + gg.get("inc_melee_dmg", 0.0)
        + gg.get("inc_attack_dmg", 0.0)
        + asc_small["inc_attack"]
        + tw_dmg_exact
        + tst_ws1["frenzy_dmg_8s"]
    )
    inc_clear_common = (
        (inc_common_ws1 - tst_ws1["boss_only_dmg"]) if use_ws1_ruin else (inc_common - tst["boss_only_dmg"])
    )
    inc_p_m = 1.0 + (inc_common + tst["inc_phys"] + (20.0 if "Herald of Blood" in bp.heralds else 0.0)) / 100.0
    inc_c_m = (
        1.0
        + (
            inc_common
            + tst["inc_cold"]
            + tst["inc_ele"]
            + gg.get("inc_cold", 0.0)
            + asc_small["inc_cold"]
            + asc_small["inc_ele"]
        )
        / 100.0
    )
    inc_f_m = 1.0 + (inc_common + tst["inc_fire"] + tst["inc_ele"] + asc_small["inc_ele"]) / 100.0
    inc_l_m = 1.0 + (inc_common + tst["inc_light"] + tst["inc_ele"] + asc_small["inc_ele"]) / 100.0
    inc_p_m_ws1 = (
        1.0 + (inc_common_ws1 + tst_ws1["inc_phys"] + (20.0 if "Herald of Blood" in bp.heralds else 0.0)) / 100.0
    )
    inc_c_m_ws1 = (
        1.0
        + (
            inc_common_ws1
            + tst_ws1["inc_cold"]
            + tst_ws1["inc_ele"]
            + gg.get("inc_cold", 0.0)
            + asc_small["inc_cold"]
            + asc_small["inc_ele"]
        )
        / 100.0
    )
    inc_f_m_ws1 = 1.0 + (inc_common_ws1 + tst_ws1["inc_fire"] + tst_ws1["inc_ele"] + asc_small["inc_ele"]) / 100.0
    inc_l_m_ws1 = 1.0 + (inc_common_ws1 + tst_ws1["inc_light"] + tst_ws1["inc_ele"] + asc_small["inc_ele"]) / 100.0

    # Extra Damage multipliers (exact verbatim sources, including tree & jewel Extra Ele / Chaos!)
    ex_cold_base = (
        gg.get("extra_cold_all", 0.0)
        + tst.get("extra_cold_all", 0.0)
        + (15.0 if bp.invoker_blizzard else 0.0)
        + (15.0 if (bp.invoker_blizzard and tst["frostwalker"] > 0) else 0.0)
    )
    ex_fire_base = (
        gg.get("extra_fire_all", 0.0) + tst.get("extra_fire_all", 0.0) + gg.get("sacrificial_flame_extra_fire", 0.0)
    )
    ex_light_base = (
        gg.get("extra_light_all", 0.0) + tst.get("extra_light_all", 0.0) + (15.0 if bp.invoker_thunder else 0.0)
    )
    ex_chaos_base = tst.get("extra_chaos", 0.0) + gg.get("extra_chaos_all", 0.0)
    ex_phys_base = 20.0 if (tst["sanguine_rite"] > 0 and bp.stance_mode == "blood_wc") else 0.0
    icry_extra_fire = (ICRY_TBL[icry_lv]["extra_fire_pct"] + 10.0) if bp.use_icry else 0.0
    aof_active = "Avatar of Fire" in active_keystones
    # Heart of the Well Lucky Lightning chance: uniform [0.1, 1.9] mean=1.0 -> lucky mean = 1.30 (+30% avg * chance)
    light_lucky_m = 1.0 + 0.30 * min(1.0, max(0.0, jwl_extra.get("lightning_lucky_pct", 0.0) / 100.0))

    # Effective resistance multipliers (boss_ele = 50% Std / 75% Exp, boss_chaos = 30% Std / 50% Exp); returns (total, phys_part) when return_split=True!
    def eval_damage_hit(
        ad_pct: float,
        more_mult: float,
        boss_pdr: float,
        boss_ele: float,
        use_rakiata: bool,
        is_empowered: bool,
        is_ice_cyc: bool,
        added_bp_phys: float = 0.0,
        is_boss: bool = True,
        extra_phys_bonus: float = 0.0,
        use_ws1: bool = False,
        phys_more_mult: float = 1.0,
        return_split: bool = False,
        enemy_low_life: bool = False,
        enemy_bleeding_frac: float = 0.0,
        clear_killed_dmg_add: float = 0.0,
        boss_chaos: float = 0.0,
    ):
        p_base_src = base_p_hit_unlucky if (use_ws1 and use_ws1_ruin) else base_p_hit
        p_raw = 0.0 if gg.get("no_phys_dmg", 0.0) > 0 else (p_base_src + added_bp_phys)
        c_raw = base_c_hit
        f_raw = base_f_hit
        tot_raw = p_raw + c_raw + f_raw
        # Apply skill Attack Damage %
        sc = ad_pct / 100.0
        p0, c0, f0, t0 = p_raw * sc, c_raw * sc, f_raw * sc, tot_raw * sc

        ex_c = (ex_cold_base + (50.0 if is_ice_cyc else 0.0)) / 100.0
        ex_f = (ex_fire_base + (icry_extra_fire if is_empowered else 0.0)) / 100.0
        ex_l = ex_light_base / 100.0
        ex_ch = ex_chaos_base / 100.0
        ex_p = (ex_phys_base + extra_phys_bonus) / 100.0

        st_ref = tst_ws1 if (use_ws1 and use_ws1_ruin) else tst
        emp_add = (st_ref["inc_empowered"] + gg.get("inc_empowered_dmg", 0.0)) / 100.0 if is_empowered else 0.0
        cond_add = (
            ((st_ref["low_life_enemy_hit_dmg"] / 100.0) if enemy_low_life else 0.0)
            + ((st_ref["bleeding_enemy_attack_dmg"] * max(0.0, min(1.0, enemy_bleeding_frac))) / 100.0)
            if is_boss
            else (clear_killed_dmg_add / 100.0)
        )
        ip_b = inc_p_m_ws1 if (use_ws1 and use_ws1_ruin) else inc_p_m
        ic_b = inc_c_m_ws1 if (use_ws1 and use_ws1_ruin) else inc_c_m
        if_b = inc_f_m_ws1 if (use_ws1 and use_ws1_ruin) else inc_f_m
        il_b = inc_l_m_ws1 if (use_ws1 and use_ws1_ruin) else inc_l_m
        icm_p = (
            (
                ip_b
                if is_boss
                else (
                    1.0
                    + (inc_clear_common + st_ref["inc_phys"] + (20.0 if "Herald of Blood" in bp.heralds else 0.0))
                    / 100.0
                )
            )
            + emp_add
            + cond_add
        )
        icm_c = (
            (
                ic_b
                if is_boss
                else (
                    1.0
                    + (
                        inc_clear_common
                        + st_ref["inc_cold"]
                        + st_ref["inc_ele"]
                        + gg.get("inc_cold", 0.0)
                        + asc_small["inc_cold"]
                        + asc_small["inc_ele"]
                    )
                    / 100.0
                )
            )
            + emp_add
            + cond_add
        )
        icm_f = (
            (
                if_b
                if is_boss
                else (1.0 + (inc_clear_common + st_ref["inc_fire"] + st_ref["inc_ele"] + asc_small["inc_ele"]) / 100.0)
            )
            + emp_add
            + cond_add
        )
        icm_l = (
            (
                il_b
                if is_boss
                else (1.0 + (inc_clear_common + st_ref["inc_light"] + st_ref["inc_ele"] + asc_small["inc_ele"]) / 100.0)
            )
            + emp_add
            + cond_add
        )
        icm_ch = (
            1.0
            + (
                (inc_common_ws1 if (use_ws1 and use_ws1_ruin) else inc_common)
                if is_boss
                else inc_clear_common + st_ref.get("inc_chaos", 0.0)
            )
            / 100.0
            + (st_ref.get("inc_chaos", 0.0) / 100.0 if is_boss else 0.0)
            + emp_add
            + cond_add
        )

        # Unbound Avatar (+50% more Elemental Damage while Unbound; realistic 30% avg uptime incl. 100-Fury ramp -> 1.15x!)
        unbound_ele_m = 1.15 if (bp.invoker_unbound and is_boss) else (1.10 if bp.invoker_unbound else 1.0)
        if aof_active:
            # Avatar of Fire: 75% of Damage Converted to Fire Damage; Deal no Non-Fire Damage!
            conv_fire = (
                f0
                + t0 * ex_f
                + p0 * st_ref["extra_fire_from_phys"] / 100.0
                + 0.75
                * ((p0 + t0 * ex_p) + (c0 + t0 * ex_c) + (t0 * ex_l + p0 * st_ref["extra_light_from_phys"] / 100.0))
            )
            d_p = 0.0
            d_c = 0.0
            d_l = 0.0
            d_ch = 0.0
            d_f = conv_fire * icm_f * unbound_ele_m
        else:
            d_p = (p0 + t0 * ex_p) * icm_p * phys_more_mult
            d_c = (c0 + t0 * ex_c) * icm_c * unbound_ele_m
            d_f = (f0 + t0 * ex_f + p0 * tst["extra_fire_from_phys"] / 100.0) * icm_f * unbound_ele_m
            d_l = (t0 * ex_l + p0 * tst["extra_light_from_phys"] / 100.0) * icm_l * unbound_ele_m * light_lucky_m
            d_ch = (t0 * ex_ch) * icm_ch if ex_ch > 1e-12 else 0.0

        # Elemental & Chaos resistance mitigation (verbatim 1.0: Rakiata inverts Ele Res ONLY, NEVER Chaos!)
        if not is_boss:
            e_mit_c, e_mit_f, e_mit_l, ch_mit = 1.0, 1.0, 1.0, 1.0
        elif use_rakiata:
            # Rakiata's Flow inverts boss Elemental resistance! (+50% -> -50% = 1.50x; +75% -> -75% = 1.75x!)
            e_mit_c = e_mit_f = e_mit_l = 1.0 + boss_ele
            ch_mit = 1.0 - boss_chaos
        elif bp.invoker_sunder:
            # Sunder my Enemies: Crits IGNORE non-negative Ele Res -> p_crit gets 1.0x (100% if Inevitable!), non-crit gets (1 - boss_ele)!
            eff_sunder_p = 1.0 if is_inev else p_crit
            e_mit_c = e_mit_f = e_mit_l = eff_sunder_p * 1.0 + (1.0 - eff_sunder_p) * (1.0 - boss_ele)
            ch_mit = 1.0 - boss_chaos
        else:
            # Agnar 50% Cold Pen vs Frozen (~50% Frozen uptime -> avg 25% pen)
            c_pen = 0.25 if bp.weapon_mode == "agnar" else 0.0
            e_mit_c = 1.0 - max(0.0, boss_ele - c_pen)
            e_mit_f = 1.0 - boss_ele
            e_mit_l = 1.0 - boss_ele
            ch_mit = 1.0 - boss_chaos

        # Phys mitigation (Warbringer Imploding Impacts -> 1.25x ALL damage taken on Broken Armour!)
        if is_boss and bp.warbringer_imploding:
            p_mit = 1.25
            e_mit_c *= 1.25
            e_mit_f *= 1.25
            e_mit_l *= 1.25
            ch_mit *= 1.25
        else:
            p_mit = 1.0 - boss_pdr

        shock_m = (
            (
                (1.0 + 0.23 * 0.80)
                if bp.invoker_thunder
                else ((1.0 + 0.20 * 0.65) if (bp.invoker_ee or bp.invoker_unbound) else 1.0)
            )
            if is_boss
            else 1.0
        )
        bleed_cdb_add = (
            (st_ref["bleeding_enemy_crit_dmg"] * max(0.0, min(1.0, enemy_bleeding_frac))) / 100.0 if is_boss else 0.0
        )
        if use_ws1 and use_ws1_ruin:
            if is_boss:
                if bleed_cdb_add > 0.0:
                    cdb_eff = (cdb_low_life_ws1 if enemy_low_life else cdb_base_ws1) + bleed_cdb_add
                    cm = (
                        (1.0 + cdb_eff * (2.0 * p_crit_ws1 / (1.0 + p_crit_ws1)))
                        if is_inev
                        else (1.0 + p_crit_ws1 * cdb_eff)
                    )
                else:
                    cm = crit_mult_low_life_ws1 if enemy_low_life else crit_mult_ws1
            else:
                cm = crit_mult_clear_ws1
            hc = hit_chance_ws1
        else:
            if is_boss:
                if bleed_cdb_add > 0.0:
                    cdb_eff = (cdb_low_life if enemy_low_life else cdb_base) + bleed_cdb_add
                    cm = (1.0 + cdb_eff * (2.0 * p_crit / (1.0 + p_crit))) if is_inev else (1.0 + p_crit * cdb_eff)
                else:
                    cm = crit_mult_low_life if enemy_low_life else crit_mult
            else:
                cm = crit_mult_clear
            hc = hit_chance
        eff_more = more_mult * fc_dmg_m
        p_out = d_p * p_mit * eff_more * shock_m * intimidate_m_v4 * cm * hc
        e_out = (
            (d_c * e_mit_c + d_f * e_mit_f + d_l * e_mit_l + d_ch * ch_mit)
            * eff_more
            * shock_m
            * intimidate_m_v4
            * cm
            * hc
        )
        if return_split:
            return (p_out + e_out), p_out
        return p_out + e_out

    # 8. Build Main Skill Bar, Supports, & Exact Boss + Clear DPS!
    # Support multiplier stacks (100% verbatim PoE2 1.0.0 supports, zero Concentrated Area, <=1 of each Lineage!)
    # Note: Rakiata's Flow is BETTER than Invoker Sunder when boss has 75% Res (1.75x vs 1.0x!!); on Invoker we only use Rakiata's on Worldcutter (for 1.75x!) while Sunder covers Cyclone/EE/HoI/Sandblast!
    boss_res_frac = gg.get("boss_life_reserved_pct", 0.0) / 100.0
    bp_res_div = max(0.10, 1.0 - boss_res_frac)
    boss_eff_hp = 32_000_000.0 * bp_res_div
    # Exact PoE2 1.0 Low Life HP phase shares (Keywords.txt:426: <= 35% Max Life):
    #   With Blood Price (10% enemy Life reserved): 35/90 = 38.8889% Low Life, 55/90 = 61.1111% High Life.
    #   Without Blood Price (0% reserved):          35/100 = 35.0% Low Life,   65/100 = 65.0% High Life.
    low_life_hp_share = min(1.0, 0.35 / bp_res_div)
    high_life_hp_share = max(0.0, 1.0 - low_life_hp_share)
    low_life_dmg_threshold = max(0.0, boss_eff_hp - 32_000_000.0 * 0.35)
    has_low_life_mods = (
        tst["low_life_enemy_hit_dmg"] > 0.0
        or tst["low_life_enemy_crit_dmg"] > 0.0
        or (use_ws1_ruin and (tst_ws1["low_life_enemy_hit_dmg"] > 0.0 or tst_ws1["low_life_enemy_crit_dmg"] > 0.0))
    )
    # Real Bleeding sources & PoE2 1.0 duration (Keywords.txt:157, Version_1.0.0.txt:912: 8.0s base on Monsters; Crimson Assault: 1.0s!)
    can_bleed_phys = (base_p_hit > 0.0) and (gg.get("no_phys_dmg", 0.0) <= 0.0) and (not aof_active)
    bleed_chance_pct_ws2 = (
        (tst["bleed_chance"] + gg.get("bleed_chance", 0.0) + bp.bleed_chance_pct) if can_bleed_phys else 0.0
    )
    bleed_chance_pct_ws1 = (
        (
            (tst_ws1["bleed_chance"] if use_ws1_ruin else tst["bleed_chance"])
            + gg.get("bleed_chance", 0.0)
            + bp.bleed_chance_pct
        )
        if can_bleed_phys
        else 0.0
    )
    bleed_chance_frac_ws2 = min(1.0, max(0.0, bleed_chance_pct_ws2 / 100.0))
    bleed_chance_frac_ws1 = min(1.0, max(0.0, bleed_chance_pct_ws1 / 100.0))
    base_bleed_dur = 1.0 if "Crimson Assault" in active_keystones else 8.0
    bleed_dur_s = (
        base_bleed_dur * (1.0 + tst["inc_bleed_dur"] / 100.0) / max(0.1, 1.0 + tst["bleed_faster_pct"] / 100.0)
    )
    has_bleed_dmg_mod = (
        tst["bleeding_enemy_attack_dmg"] > 0.0
        or tst["bleeding_enemy_crit_dmg"] > 0.0
        or (use_ws1_ruin and (tst_ws1["bleeding_enemy_attack_dmg"] > 0.0 or tst_ws1["bleeding_enemy_crit_dmg"] > 0.0))
    )
    amazon_ow_avg = (1.0 - 0.45) * 1.0 + 0.45 * 1.50 if bp.amazon_predatory else 1.0  # 1.225x avg over full boss HP
    # Note: Spirit of Daresso (46565) only echoes Ready Stance (NOT Sand Stance), so zero echo multiplier is applied!
    # Conservative full-max_rage Berserk Life drain (0.1% max Life per Rage per second, Berserk.txt:48)
    berserk_drain_s = (max_life * 0.001 * max_rage) if use_berserk else 0.0

    # Effective Attack Speed — Rigwald's Ferocity "10% reduced Attack Speed" applied ADDITIVELY ONLY when Rigwald's is equipped!
    is_maa_dual = bp.key == "master_at_arms_blood_sand_sword"
    is_maa_early_real = is_maa_dual and tier == "early"
    is_maa_mid_real = is_maa_dual and tier == "mid"
    is_maa_late_real = is_maa_dual and tier == "late"
    is_maa_nonchase = is_maa_early_real or is_maa_mid_real or is_maa_late_real
    rigwald_wc_pen = 0.0 if is_maa_nonchase else -10.0
    # Heavy Swing (Mid MAA ONLY): 10% less Attack Speed (multiplicative!)
    heavy_swing_as_m = 0.90 if is_maa_mid_real else 1.0
    eff_as_wc = max(0.5, (1.0 + (tot_inc_as + wb_as_add + rigwald_wc_pen) / 100.0) * heavy_swing_as_m)
    cyc_as_src = tot_inc_as_ws1 if use_ws1_ruin else tot_inc_as
    eff_as_cyc = max(0.5, 1.0 + (cyc_as_src + wb_as_add + (-10.0 if bp.archetype == "cyclone" else 0.0)) / 100.0)

    # Walk / Cyclone MS (needed BEFORE eval_profile for exact Momentum 2.0m travel distance integration!)
    body_pen = agg["gear_ms_pen"]  # already in % (e.g. -3.0 or -5.0)
    walk_ms_raw = tst["inc_ms"] + gg.get("inc_ms", 0.0) + body_pen
    walk_ms = ((1.0 + walk_ms_raw / 100.0) * fc_ms_m - 1.0) * 100.0
    cyc_pen = 40.0 * 0.80 * (1.0 - bp.pathfinder_ms_pen_red / 100.0)  # 20Q Cyclone reduces 40% pen by 20% -> 32%
    cyc_ms = ((1.0 + walk_ms / 100.0) * (1.0 - cyc_pen / 100.0) - 1.0) * 100.0
    cyc_spin_mps = max(0.5, 3.8 * (1.0 + cyc_ms / 100.0))  # PoE2 base 3.8 m/s scaled by Cyclone spinning MS!

    # Blood Magic vs Mana Sustain calculation (Set II vs isolated Set I cost multipliers!)
    # Note: Mana Cost Efficiency applies ONLY to Mana costs (not Blood Magic Life costs); Eldritch Battery doubles Mana costs!
    eb_cost_m = 2.0 if ("Eldritch Battery" in active_keystones and not has_blood_magic) else 1.0
    mana_eff_add_ws2 = 0.0 if has_blood_magic else tst.get("mana_cost_eff", 0.0)
    mana_eff_add_ws1 = 0.0 if has_blood_magic else tst_ws1.get("mana_cost_eff", 0.0)
    cost_inc_m = (1.0 + (tst["life_cost_inc"] + tst["mana_cost_inc"]) / 100.0) * eb_cost_m
    cost_eff_div = max(0.2, 1.0 + (tst["cost_efficiency"] + tst["mana_cost_red"] + mana_eff_add_ws2) / 100.0)
    cost_inc_m_ws1 = (
        (1.0 + (tst_ws1["life_cost_inc"] + tst_ws1["mana_cost_inc"]) / 100.0) * eb_cost_m
        if use_ws1_ruin
        else cost_inc_m
    )
    cost_eff_div_ws1 = (
        max(0.2, 1.0 + (tst_ws1["cost_efficiency"] + tst_ws1["mana_cost_red"] + mana_eff_add_ws1) / 100.0)
        if use_ws1_ruin
        else cost_eff_div
    )

    # Elemental Expression DPS (VERBATIM PoE2 1.0.0 Element_Expression.txt — 3 independent outcomes weighted by STR/DEX/INT!)
    # Exported supports: Cooldown Recovery II (+40% CDR, 130% Cost) + Elemental Armament II (1.25x Ele, 120% Cost) + Efficiency II (40% less Cost = 0.60x)
    # Exact CD: 0.25s / (1 + 0.20 [20Q] + 0.40 [CDR II]) = 0.156s (max 6.4/s; conservative 4.2/s Cyclone, 2.0/s Worldcutter cycle)
    def calc_ee_dps(
        boss_ele: float,
        is_boss: bool = True,
        enemy_low_life: bool = False,
        enemy_bleeding_frac: float = 0.0,
        clear_killed_dmg_add: float = 0.0,
    ) -> tuple[float, float]:
        if not bp.invoker_ee:
            return 0.0, 0.0
        procs_s = 4.2 if bp.archetype == "cyclone" else 2.0
        attr_sum = max(1.0, tot_str + tot_dex + tot_int)
        w_f, w_l, w_c = tot_str / attr_sum, tot_dex / attr_sum, tot_int / attr_sum
        ee_cond_inc = (
            (tst["low_life_enemy_hit_dmg"] if enemy_low_life else 0.0)
            + tst["bleeding_enemy_attack_dmg"] * max(0.0, min(1.0, enemy_bleeding_frac))
            if is_boss
            else clear_killed_dmg_add
        )
        ee_base_inc = (
            tst["inc_attack"]
            + tst["inc_sword"]
            + two_h
            + tst["inc_generic_dmg"]
            + (tst["boss_only_dmg"] if is_boss else 0.0)
            + ee_cond_inc
            + gg.get("inc_attack_dmg", 0.0)
            + asc_small["inc_attack"]
            + tw_dmg_exact
            + tst["frenzy_dmg_8s"]
        )
        inc_ee_f = 1.0 + (ee_base_inc + tst["inc_fire"] + tst["inc_ele"] + asc_small["inc_ele"]) / 100.0
        inc_ee_c = (
            1.0
            + (
                ee_base_inc
                + tst["inc_cold"]
                + tst["inc_ele"]
                + gg.get("inc_cold", 0.0)
                + asc_small["inc_cold"]
                + asc_small["inc_ele"]
            )
            / 100.0
        )
        inc_ee_l = 1.0 + (ee_base_inc + tst["inc_light"] + tst["inc_ele"] + asc_small["inc_ele"]) / 100.0
        e_mit = 1.0 if (not is_boss or bp.invoker_sunder) else (1.0 - boss_ele)
        if is_boss:
            ee_bl_cdb = (tst["bleeding_enemy_crit_dmg"] * max(0.0, min(1.0, enemy_bleeding_frac))) / 100.0
            if ee_bl_cdb > 0.0:
                cdb_ee = (cdb_low_life if enemy_low_life else cdb_base) + ee_bl_cdb
                cm = (1.0 + cdb_ee * (2.0 * p_crit / (1.0 + p_crit))) if is_inev else (1.0 + p_crit * cdb_ee)
            else:
                cm = crit_mult_low_life if enemy_low_life else crit_mult
        else:
            cm = crit_mult_clear
        ee_more = 1.25 * wb_more * rage_more  # Elemental Armament II (1.25x Ele) + War Banner + Rage!
        ee_hit_eff = 0.65 if is_boss else 0.90

        # Evaluate each of the 3 outcomes independently (Sol #6!) — includes Burning Strikes (extra_fire_from_phys) & Boss Shock (Astra R2 #2!)
        ee_shock_m = (
            (
                (1.0 + 0.23 * 0.80)
                if bp.invoker_thunder
                else ((1.0 + 0.20 * 0.65) if (bp.invoker_ee or bp.invoker_unbound) else 1.0)
            )
            if is_boss
            else 1.0
        )

        def _outcome(ad_pct: float, conv_to: str) -> float:
            sc = ad_pct / 100.0
            p0, c0, f0 = base_p_hit * sc, base_c_hit * sc, base_f_hit * sc
            t0 = p0 + c0 + f0
            df = (
                f0
                + (p0 if conv_to == "fire" else 0.0)
                + t0 * ex_fire_base / 100.0
                + p0 * tst["extra_fire_from_phys"] / 100.0
            ) * inc_ee_f
            dc = (c0 + (p0 if conv_to == "cold" else 0.0) + t0 * ex_cold_base / 100.0) * inc_ee_c
            dl = (
                (p0 if conv_to == "light" else 0.0)
                + t0 * ex_light_base / 100.0
                + p0 * tst["extra_light_from_phys"] / 100.0
            ) * inc_ee_l
            return (df + dc + dl) * e_mit * ee_more * ee_shock_m * cm * hit_chance

        avg_hit = w_f * _outcome(296.0, "fire") + w_l * _outcome(265.0, "light") + w_c * _outcome(234.0, "cold")
        dps = procs_s * ee_hit_eff * avg_hit
        # Exact verbatim Mana cost: 39 * 1.20 (Ele Arm II) * 1.30 (CDR II) * 0.60 (Efficiency II) = 36.504 per proc!
        ee_mana_s = procs_s * 39.0 * 1.20 * 1.30 * 0.60 * cost_inc_m / cost_eff_div
        return dps, ee_mana_s

    # Exact Cyclone AoE metric (uses Set I AoE when Weapon-Locked Ruin Set I is active!)
    cyc_sup_aoe = 35.0 if (bp.archetype == "cyclone" and has_blood_magic) else 45.0
    cyc_inc_aoe = (tst_ws1["inc_aoe"] if use_ws1_ruin else tst["inc_aoe"]) + gg.get("inc_aoe", 0.0) + cyc_sup_aoe
    cyc_more_aoe = 1.20  # 20Q Cyclone: +20% more AoE!
    cyc_radius_m = round(2.2 * math.sqrt((1.0 + cyc_inc_aoe / 100.0) * cyc_more_aoe), 2)

    # Exact DPS calculation across Std (12% PDR / 50% Ele / 30% Chaos) and Exp (20% PDR / 75% Ele / 50% Chaos)
    _wc_stream_cache: dict[str, object] = {}

    def eval_profile(boss_pdr: float, boss_ele: float, boss_chaos: float = 0.0) -> dict[str, float]:
        # Sniper's Mark verbatim Mana (Lv20=79 on Invoker, Lv12=49 on non-Invoker; CDR II 1.30x -> 4.29s CD)
        sm_base_mana = 79.0 if bp.asc_id == "Monk2" else 49.0
        if bp.archetype == "worldcutter":
            # Main 5-link Worldcutter — EXACT verbatim PoE2 1.0.0 Cost Multipliers & Modifiers per stage!
            #   MAA Early (Lv75, 0 Lineage, Mana-based): ComboFin2 (1.00, 1.50x) + Burgeon2 (1.20) + CC2 (1.20, 1.30x) + Heft (1.20, +30% Max Phys) + Efficiency II (0.60) = 1.0368x!
            #   MAA Mid   (Lv85, 0 Lineage, Blood Price): ComboFin2 (1.00, 1.50x) + Burgeon2 (1.20) + CC2 (1.20, 1.30x) + Heavy Swing (1.00, 1.35x Melee Phys, 0.90x AS) + Heft (1.20) = 1.728x!
            #   MAA Late  (Lv92, ONLY Vorana ~1.9 D):     ComboFin2 (1.00, 1.50x) + Burgeon2 (1.20) + CC2 (1.20, 1.30x) + Vorana (1.00, 1.25x) + Heft (1.20) = 1.728x!
            #   MAA Chase (Lv96, 100+ D):                 Atalui (1.00) + Rakiata (1.20) + Rigwald (1.00, 1.30x) + ComboFin2 (1.00, 1.50x) + Burgeon2 (1.20) = 1.44x!
            # Honest Close Combat II distance falloff: +30% at <=1.0m, falling linearly to 0% at 3.5m!
            cc2_more = 1.0 + 0.30 * max(0.0, min(1.0, (3.5 - bp.cc2_dist_m) / 2.5))
            if bp.v7_maa_supports and is_maa_late_real:
                # v7.1 Late MAA: ComboFin2 (1.00, 1.50x) + Burgeon2 (1.20) + CC2 (1.20, dist-scaled) + Vorana (1.00, 1.25x) + Atalui (1.00, floored 2%/20 Life) = 1.44x!
                uses_rakiata_wc = False
                uses_atalui = True
                wc_phys_more = 1.0
                wc_cost_m = 1.00 * 1.20 * 1.20 * 1.00 * 1.00  # 1.44x!
                wc_cost = WC_FULL[wc_lv]["mana"] * wc_cost_m * cost_inc_m / cost_eff_div
                added_bp = wc_cost * (gg.get("blood_price_pct", 0.0) + bp.karui_phys_pct) / 100.0
                added_bp_for_wc = added_bp
                atalui_ex_p = min(40.0, 2.0 * math.floor(wc_cost / 20.0))
                vorana_or_atalui_more = 1.25  # Vorana + Atalui (replaces Heft)!
            elif bp.v7_maa_supports and is_maa_dual and tier == "chase" and (not bp.chase_use_atalui):
                # v7.1 Chase MAA (CC2): Rakiata (1.20) + CC2 (1.20, dist-scaled) + Rigwald (1.00, 1.30x) + ComboFin2 (1.00, 1.50x) + Burgeon2 (1.20) = 1.728x!
                uses_rakiata_wc = True
                uses_atalui = False
                wc_phys_more = 1.0
                wc_cost_m = 1.20 * 1.20 * 1.00 * 1.00 * 1.20  # 1.728x!
                wc_cost = WC_FULL[wc_lv]["mana"] * wc_cost_m * cost_inc_m / cost_eff_div
                added_bp = wc_cost * (gg.get("blood_price_pct", 0.0) + bp.karui_phys_pct) / 100.0
                added_bp_for_wc = added_bp
                atalui_ex_p = 0.0
                vorana_or_atalui_more = cc2_more
            elif bp.v7_maa_supports and is_maa_dual and tier == "chase" and bp.chase_use_atalui:
                # v7.1 Chase MAA (Atalui): Rakiata (1.20) + Atalui (1.00, floored 2%/20 Life, distance-independent!) + Rigwald (1.00, 1.30x) + ComboFin2 (1.00, 1.50x) + Burgeon2 (1.20) = 1.44x!
                uses_rakiata_wc = True
                uses_atalui = True
                wc_phys_more = 1.0
                wc_cost_m = 1.20 * 1.00 * 1.00 * 1.00 * 1.20  # 1.44x!
                wc_cost = WC_FULL[wc_lv]["mana"] * wc_cost_m * cost_inc_m / cost_eff_div
                added_bp = wc_cost * (gg.get("blood_price_pct", 0.0) + bp.karui_phys_pct) / 100.0
                added_bp_for_wc = added_bp
                atalui_ex_p = min(40.0, 2.0 * math.floor(wc_cost / 20.0))
                vorana_or_atalui_more = 1.0
            else:
                uses_rakiata_wc = not is_maa_nonchase
                uses_atalui = has_blood_magic and bp.weapon_mode != "oro" and (not is_maa_nonchase)
                wc_phys_more = 1.35 if is_maa_mid_real else 1.0
                if is_maa_early_real:
                    wc_cost_m = 1.00 * 1.20 * 1.20 * 1.20 * 0.60
                elif is_maa_mid_real or is_maa_late_real:
                    wc_cost_m = 1.00 * 1.20 * 1.20 * 1.00 * 1.20
                else:
                    wc_cost_m = 1.00 * 1.20 * 1.00 * 1.00 * 1.20
                wc_cost = WC_FULL[wc_lv]["mana"] * wc_cost_m * cost_inc_m / cost_eff_div
                added_bp = (
                    wc_cost * (gg.get("blood_price_pct", 0.0) + bp.karui_phys_pct) / 100.0 if has_blood_magic else 0.0
                )
                if is_maa_nonchase:
                    wc_lo = comb_p_min + added_bp
                    wc_hi = (comb_p_max + added_bp) * 1.30
                    wc_heft_avg = (wc_lo + (2.0 / 3.0) * (wc_hi - wc_lo)) if bp.lucky_phys else (0.5 * (wc_lo + wc_hi))
                    added_bp_for_wc = wc_heft_avg - base_p_hit
                    atalui_ex_p = 0.0
                else:
                    added_bp_for_wc = added_bp
                    atalui_ex_p = min(40.0, 2.0 * math.floor(wc_cost / 20.0)) if uses_atalui else 0.0
                vorana_or_atalui_more = 1.0 if uses_atalui else 1.25

            # SINGLE UNIFIED DISCRETE 48-CYCLE COMBAT & RESOURCE EVENT GENERATOR — COUPLED WITH FIGHT-LENGTH WAR BANNER & RAGE!
            # Outer convergence loop drives BOTH War Banner's +25% increased Attack Speed (exact event schedule!) AND +25% MORE Attack Damage
            # from the EXACT SAME converged fight-length War Banner uptime (starting from 0 Glory & 0 Rage at t=0)!
            sb_dur_20q = 13.0
            warcry_spd_m = (
                1.0
                + ((tst_ws1["warcry_speed"] if use_ws1_ruin else tst["warcry_speed"]) + asc_small["warcry_speed"])
                / 100.0
            )
            icry_cast_t = (0.80 / warcry_spd_m) if bp.use_icry else 0.0
            icry_cdr_src = tst_ws1["inc_cdr"] if use_ws1_ruin else tst["inc_cdr"]
            warcry_cdr_src = tst_ws1.get("warcry_cdr", 0.0) if use_ws1_ruin else tst.get("warcry_cdr", 0.0)
            icry_cd = (
                0.0
                if (not bp.use_icry or bp.warbringer_0cd_cry)
                else (8.0 / (1.0 + 0.40 + (icry_cdr_src + warcry_cdr_src + asc_small["inc_cdr"]) / 100.0))
            )
            smark_cd = 6.0 / (1.0 + 0.40 + (tst["inc_cdr"] + asc_small["inc_cdr"]) / 100.0)
            smark_eff_m = (
                0.60 if (not has_blood_magic) else 1.00
            )  # Early exports Efficiency II (-40% cost); Mid-Chase exports CDR II only
            smark_full_cost = sm_base_mana * 1.30 * smark_eff_m * cost_inc_m / cost_eff_div

            # Skill levels & exact per-cast costs needed for the unified schedule
            # Minor 1 fix: Keep Bloodied Blade & Sand Scour leveled in Early (Lv17, matching Act 6 -> Early; no Lv1 downgrade!)
            ss_base_lv = 17 if (not has_blood_magic) else (19 if is_maa_mid_real else 20)
            ss_eff_lv = ss_base_lv + melee_plus + ss_prism
            bb_eff_lv = ss_base_lv + melee_plus + bb_prism
            if has_jewel_engine_inputs:
                if ss_eff_lv not in SAND_SCOUR_ATK_PCT or ss_eff_lv not in SAND_SCOUR_MANA:
                    raise ValueError(f"{bp.key} ({tier}): Sand Scour level {ss_eff_lv} outside PoE2DB skill table")
                if bb_eff_lv not in BLOODIED_BLADE_MANA:
                    raise ValueError(f"{bp.key} ({tier}): Bloodied Blade level {bb_eff_lv} outside PoE2DB skill table")
            else:
                ss_eff_lv = min(40, ss_eff_lv)
                bb_eff_lv = min(40, bb_eff_lv)
            sand_scour_cm = (1.00 * 0.60) if not has_blood_magic else (1.00 * 1.20)
            blood_blade_cm = (
                (1.00 * 0.60) if not has_blood_magic else (1.00 * 1.20)
            )  # Rapid Attacks II (1.00) + Efficiency II (0.60) Early / Heft (1.20) Mid-Chase
            sand_scour_cost = SAND_SCOUR_MANA[ss_eff_lv] * sand_scour_cm * cost_inc_m / cost_eff_div
            blood_blade_cost = (
                (1.0 * BLOODIED_BLADE_MANA[bb_eff_lv] * blood_blade_cm * cost_inc_m / cost_eff_div)
                if bp.stance_mode == "sand_wc_blood_cyc"
                else 0.0
            )
            icry_mana_tbl = {16: 68.0, 17: 72.0, 18: 76.0, 19: 80.0, 20: 85.0}
            icry_base_mana = icry_mana_tbl.get(icry_lv, 85.0)
            # Minor 3 fix: Early exports CDR II (1.30) + Efficiency II (0.60) = 0.78x; Mid-Chase exports CDR II (1.30) + Tireless (1.20) = 1.56x!
            icry_cm = 1.20 if bp.warbringer_0cd_cry else (1.30 * (0.60 if not has_blood_magic else 1.20))
            icry_full_cost = (icry_base_mana * icry_cm * cost_inc_m_ws1 / cost_eff_div_ws1) if bp.use_icry else 0.0
            sb_cost_m = 1.30 * 1.20 * 1.20
            sb_act_cost = (
                (SANDBLAST_TBL[sb_lv]["mana"] * sb_cost_m * cost_inc_m / cost_eff_div) if bp.use_sandblast else 0.0
            )

            # Sandblast Heft (+30% more maximum Physical Hit Damage; exported on all non-Invoker Worldcutter builds!) + Blood Price added phys!
            sb_has_heft = bp.asc_id != "Monk2"
            sb_added_bp = (
                sb_act_cost * (gg.get("blood_price_pct", 0.0) + bp.karui_phys_pct) / 100.0 if has_blood_magic else 0.0
            )
            if sb_has_heft:
                sb_lo = comb_p_min + sb_added_bp
                sb_hi = (comb_p_max + sb_added_bp) * 1.30
                sb_avg_p = (sb_lo + (2.0 / 3.0) * (sb_hi - sb_lo)) if bp.lucky_phys else (0.5 * (sb_lo + sb_hi))
                sb_added_eval = sb_avg_p - base_p_hit
            else:
                sb_added_eval = sb_added_bp

            # Bloodied Blade Heft (+30% max phys on BM tiers) + Blood Price added phys (synced 1-to-1 with exported Rapid Attacks II + Heft!)
            bb_added_bp = (
                blood_blade_cost * (gg.get("blood_price_pct", 0.0) + bp.karui_phys_pct) / 100.0
                if has_blood_magic
                else 0.0
            )
            if has_blood_magic:
                bb_lo = comb_p_min + bb_added_bp
                bb_hi = (comb_p_max + bb_added_bp) * 1.30
                bb_avg_p = (bb_lo + (2.0 / 3.0) * (bb_hi - bb_lo)) if bp.lucky_phys else (0.5 * (bb_lo + bb_hi))
                bb_added_eval = bb_avg_p - base_p_hit
            else:
                bb_added_eval = 0.0

            # Sand Scour Heft (+30% max phys on BM tiers) + Blood Price added phys
            ss_added_bp = (
                sand_scour_cost * (gg.get("blood_price_pct", 0.0) + bp.karui_phys_pct) / 100.0
                if has_blood_magic
                else 0.0
            )
            if has_blood_magic:
                ss_lo = comb_p_min + ss_added_bp
                ss_hi = (comb_p_max + ss_added_bp) * 1.30
                ss_avg_p = (ss_lo + (2.0 / 3.0) * (ss_hi - ss_lo)) if bp.lucky_phys else (0.5 * (ss_lo + ss_hi))
                ss_added_eval = ss_avg_p - base_p_hit
            else:
                ss_added_eval = 0.0

            # Cyclone cost multiplier (constant across War Banner uptime passes)
            cyc_has_heft = has_blood_magic and (not bp.use_seething_metal)
            if is_maa_early_real:
                cyc_cost_m = (
                    1.30 * 1.20 * 0.60 * 1.00
                )  # 0.936x exact (MagArea2 1.30 * Momentum 1.20 * Eff2 0.60 * Rage3 1.00)
            elif not has_blood_magic:
                cyc_cost_m = 1.30 * 1.20 * 1.20 * 0.60 * (1.00 if use_berserk else 1.20)
            else:
                cyc_cost_m = 1.30 * 1.20 * 1.20 * 1.00 * (1.00 if bp.use_seething_metal else 1.20)

            N_DISC_CYCLES = 48
            WC_SAND_TICKS = 8
            SS_DISK_TICKS = 9  # Verbatim Sand_Scour.txt:149-158: 1.4s duration hitting every 0.15s -> 9 ticks (conservative 1 overlapping disk on single boss!)
            SB_TICK_DT = 0.15
            smark_cdb_raw = 0.92 if bp.asc_id == "Monk2" else 0.68
            mark_cond_inc_frac = (
                (smark_cdb_raw * (2.0 * p_crit / (1.0 + p_crit)) / max(1.0, crit_mult))
                if is_inev
                else (smark_cdb_raw / max(1.0, crit_mult))
            )
            if use_ws1_ruin:
                mark_cond_inc_frac_ws1 = (
                    (smark_cdb_raw * (2.0 * p_crit_ws1 / (1.0 + p_crit_ws1)) / max(1.0, crit_mult_ws1))
                    if is_inev
                    else (smark_cdb_raw / max(1.0, crit_mult_ws1))
                )
            else:
                mark_cond_inc_frac_ws1 = mark_cond_inc_frac
            t_2m = 2.0 / cyc_spin_mps

            # Exact algebraically speed-invariant per-hit Cyclone cost & Blood Price/Heft delta!
            cyc_per_hit_cost = CYC_FULL[cyc_lv]["mana"] * cyc_cost_m * cost_inc_m_ws1 / (3.30 * cost_eff_div_ws1)
            cyc_added_bp = (
                cyc_per_hit_cost * (gg.get("blood_price_pct", 0.0) + bp.karui_phys_pct) / 100.0
                if has_blood_magic
                else 0.0
            )
            if cyc_has_heft:
                c_lo = comb_p_min + cyc_added_bp
                c_hi = (comb_p_max + cyc_added_bp) * 1.30
                cyc_added_for_eval = 0.5 * (c_lo + c_hi) - base_p_hit_unlucky
            else:
                cyc_added_for_eval = cyc_added_bp

            def _build_and_trace_stream(p_blood_in: list[float], p_sand_in: list[float], init_frenzy: list[float]):
                t_cur_s = 0.0
                next_icry_t = 0.0
                next_smark_t = 0.0
                # Min-heap of scheduled events: (ev_t, tie_prio, seq, ev_k, ev_v, ev_ws1, ev_ci)
                ev_heap: list[tuple[float, int, int, str, float, bool, int]] = []
                ev_seq = 0
                # Processed chronological tuples: (ev_t, ev_k, ev_v, ev_ws1, ev_ci, wb_m_ev, rg_m_ev)
                processed_ev: list[tuple[float, str, float, bool, int, float, float]] = []
                cyc_recs: list[dict] = []
                icry_c = 0
                smark_c = 0

                # Exact causal forward-in-time War Banner, Sandblast, and Rage state!
                # - War Banner & Sandblast consume REAL non-overlapping scheduled action time (0.45s each).
                # - Glory & Rage trigger ONLY on deterministic (p == 1.0) qualifying hits with exact 0.50s ICD.
                # - Rage integrates analytically (4.0s grace, 5/s decay; Keywords.txt:555-561) with ZERO grid quantization.
                WB_CAST_T = 0.45
                SB_CAST_T = 0.45
                glory_v = 0.0
                last_g_t = -999.0
                sb_active_start = -1.0
                sb_until_t = -1.0
                sb_ext_frac = 0.0
                sb_next_tick_t = -1.0
                sb_durs: list[float] = []
                sb_windows: list[tuple[float, float]] = []
                sb_cast_windows: list[tuple[float, float]] = []
                sb_c = 0
                first_sb = -1.0
                sb_hits_c = 0
                ss_disks_per_cast = (
                    4.0  # All Endgame tiers run 20Q Sand Scour (3 base + 1 from 20Q = 4 disks @ 0.7m radius!)
                )
                wb_glory_v = 0.0
                wb_last_g_t = -999.0
                wb_until_t = -1.0
                wb_windows: list[tuple[float, float]] = []
                wb_cast_windows: list[tuple[float, float]] = []

                rage_v = 0.0
                rage_last_g_t = -1e9
                rage_t_cur = 0.0
                last_popped_t = -1e9
                max_r_f = float(max_rage)
                cyc_rage_gain = (5.0 if has_rage3 else 0.0) + rage_on_hit_ws1

                def _adv_rage_to(t_to: float):
                    nonlocal rage_v, rage_t_cur
                    if t_to <= rage_t_cur + 1e-12:
                        return
                    t_dec = min(t_to, max(rage_t_cur, rage_last_g_t + 4.0))
                    if t_to > t_dec and rage_v > 0.0:
                        rage_v = max(0.0, rage_v - 5.0 * (t_to - t_dec))
                    rage_t_cur = t_to

                def _wb_active_at(t_q: float) -> bool:
                    if not use_war_banner:
                        return False
                    for ws, we in wb_windows:
                        if ws <= t_q < we:
                            return True
                    return False

                def _eff_as_now(t_q: float) -> tuple[float, float, float]:
                    _adv_rage_to(t_q)
                    wb_on = _wb_active_at(t_q)
                    wb_as_n = 25.0 if wb_on else 0.0
                    r3_as_n = 10.0 if (has_rage3 and rage_v < max_r_f - 1e-6) else 0.0
                    as_wc = max(0.5, (1.0 + (tot_inc_as + wb_as_n + rigwald_wc_pen) / 100.0) * heavy_swing_as_m)
                    as_cyc = max(
                        0.5,
                        1.0 + (cyc_as_src + wb_as_n + r3_as_n + (-10.0 if bp.archetype == "cyclone" else 0.0)) / 100.0,
                    )
                    as_s2 = max(0.5, 1.0 + (tot_inc_as + wb_as_n + 20.0) / 100.0)
                    return as_wc, as_cyc, as_s2

                def _push_ev(t_ev: float, k_ev: str, v_ev: float, ws1_ev: bool, ci_ev: int):
                    nonlocal ev_seq
                    ev_seq += 1
                    prio = 0 if k_ev == "smark_apply" else 1
                    heapq.heappush(ev_heap, (t_ev, prio, ev_seq, k_ev, v_ev, ws1_ev, ci_ev))

                def _close_sb(end_t: float):
                    nonlocal sb_active_start
                    if sb_active_start >= 0.0:
                        sb_durs.append(end_t - sb_active_start)
                        sb_windows.append((sb_active_start, end_t))
                        sb_active_start = -1.0

                def _advance_state_to(t_lim: float, ci_tag: int):
                    nonlocal glory_v, last_g_t, sb_active_start, sb_until_t, sb_ext_frac, sb_next_tick_t, sb_hits_c
                    nonlocal wb_glory_v, wb_last_g_t, rage_v, rage_last_g_t, last_popped_t
                    while True:
                        has_sb_tick = sb_active_start >= 0.0 and sb_next_tick_t <= t_lim and sb_next_tick_t < sb_until_t
                        has_heap_ev = bool(ev_heap) and ev_heap[0][0] <= t_lim
                        if has_sb_tick and (not has_heap_ev or sb_next_tick_t < ev_heap[0][0]):
                            t_tk = sb_next_tick_t
                            assert t_tk >= last_popped_t, f"Non-monotonic sb_hit {t_tk:.15f} < {last_popped_t:.15f}"
                            last_popped_t = t_tk
                            sb_next_tick_t += SB_TICK_DT
                            sb_hits_c += 1
                            _adv_rage_to(t_tk)
                            wb_m_ev = 1.25 if _wb_active_at(t_tk) else 1.0
                            rg_m_ev = 1.0 + (rage_v * rage_eff) / 100.0
                            processed_ev.append((t_tk, "sb_hit", 0.0, False, ci_tag, wb_m_ev, rg_m_ev))
                            # Sandblast is a deterministic Melee Attack Hit (p == 1.0) -> builds War Banner Glory & Melee Rage on hit!
                            if use_war_banner and (t_tk - wb_last_g_t) >= 0.50 - 1e-9:
                                wb_glory_v = min(100.0, wb_glory_v + 10.0)
                                wb_last_g_t = t_tk
                            if rage_on_hit_ws2 > 0.0 and (t_tk - rage_last_g_t) >= 0.50 - 1e-9:
                                rage_v = min(max_r_f, rage_v + rage_on_hit_ws2)
                                rage_last_g_t = t_tk
                        elif has_heap_ev:
                            ev_t, _, _, ev_k, ev_v, ev_ws1, ev_ci = heapq.heappop(ev_heap)
                            assert ev_t >= last_popped_t, (
                                f"Non-monotonic event {ev_k} at {ev_t:.15f} < {last_popped_t:.15f}"
                            )
                            last_popped_t = ev_t
                            if sb_active_start >= 0.0 and ev_t >= sb_until_t:
                                _close_sb(sb_until_t)
                            _adv_rage_to(ev_t)
                            wb_m_ev = 1.25 if _wb_active_at(ev_t) else 1.0
                            rg_m_ev = 1.0 + (rage_v * rage_eff) / 100.0
                            processed_ev.append((ev_t, ev_k, ev_v, ev_ws1, ev_ci, wb_m_ev, rg_m_ev))
                            if ev_k == "ss_hit" and sb_active_start >= 0.0 and ev_t < sb_until_t:
                                added_m = ss_disks_per_cast * 0.7 * p_sand_in[ev_ci]
                                sb_ext_frac = min(1.0, sb_ext_frac + 0.10 * added_m)
                                sb_until_t = sb_active_start + sb_dur_20q * (1.0 + sb_ext_frac)
                            if ev_k in (
                                "cyc_hit",
                                "ss_hit",
                                "wc_strike",
                                "wc_sand_emp",
                                "wc_sand_un",
                                "ss_disk",
                                "bb_hit",
                                "bb_expl",
                            ):
                                g_weight = (
                                    ev_v
                                    if ev_k in ("wc_sand_emp", "wc_sand_un", "ss_disk", "bb_hit", "bb_expl")
                                    else 1.0
                                )
                                # Strictly deterministic (p == 1.0) Glory & Rage events -> exact integer triggers & exact 0.50s ICD!
                                if g_weight >= 1.0 - 1e-9:
                                    if use_war_banner and (ev_t - wb_last_g_t) >= 0.50 - 1e-9:
                                        wb_glory_v = min(100.0, wb_glory_v + 10.0)
                                        wb_last_g_t = ev_t
                                    if (
                                        bp.use_sandblast
                                        and sb_active_start < 0.0
                                        and ev_t >= sb_until_t
                                        and (ev_t - last_g_t) >= 0.50 - 1e-9
                                    ):
                                        glory_v = min(100.0, glory_v + 10.0)
                                        last_g_t = ev_t
                                    r_gain = cyc_rage_gain if ev_k == "cyc_hit" else rage_on_hit_ws2
                                    if r_gain > 0.0 and (ev_t - rage_last_g_t) >= 0.50 - 1e-9:
                                        rage_v = min(max_r_f, rage_v + r_gain)
                                        rage_last_g_t = ev_t
                        else:
                            break
                    if sb_active_start >= 0.0 and t_lim >= sb_until_t:
                        _close_sb(sb_until_t)
                    _adv_rage_to(t_lim)

                def _try_cast_glory_skills(ci_tag: int):
                    nonlocal t_cur_s, wb_glory_v, wb_until_t, glory_v, sb_c, first_sb
                    nonlocal sb_active_start, sb_ext_frac, sb_until_t, sb_next_tick_t
                    _advance_state_to(t_cur_s, ci_tag)
                    if use_war_banner and wb_glory_v >= 100.0 - 1e-9 and t_cur_s >= wb_until_t:
                        wb_glory_v = 0.0
                        t_w0 = t_cur_s
                        _push_ev(t_w0, "wb_cast", 0.0, False, ci_tag)
                        t_cur_s += WB_CAST_T
                        wb_cast_windows.append((t_w0, t_cur_s))
                        wb_until_t = t_cur_s + 13.5
                        wb_windows.append((t_cur_s, wb_until_t))
                        _advance_state_to(t_cur_s, ci_tag)
                    if bp.use_sandblast and glory_v >= 100.0 - 1e-9 and sb_active_start < 0.0 and t_cur_s >= sb_until_t:
                        glory_v = 0.0
                        sb_c += 1
                        t_s0 = t_cur_s
                        _push_ev(t_s0, "cost_sb", sb_act_cost, False, ci_tag)
                        t_cur_s += SB_CAST_T
                        sb_cast_windows.append((t_s0, t_cur_s))
                        if first_sb < 0.0:
                            first_sb = t_cur_s
                        sb_active_start = t_cur_s
                        sb_ext_frac = 0.0
                        sb_until_t = t_cur_s + sb_dur_20q
                        sb_next_tick_t = t_cur_s + SB_TICK_DT
                        _advance_state_to(t_cur_s, ci_tag)

                for ci in range(N_DISC_CYCLES):
                    t_c0 = t_cur_s
                    pb = p_blood_in[ci] if bp.stance_mode == "sand_wc_blood_cyc" else 0.0
                    ps = p_sand_in[ci]
                    _advance_state_to(t_cur_s, ci)
                    _, _, eff_as_s2_bb = _eff_as_now(t_cur_s)
                    blood_blade_t_now = (
                        (1.0 / max(0.25, agg["weapon_aps"] * 0.90 * eff_as_s2_bb))
                        if bp.stance_mode == "sand_wc_blood_cyc"
                        else 0.0
                    )
                    if bp.stance_mode == "sand_wc_blood_cyc":
                        _push_ev(t_cur_s, "cost_bb", blood_blade_cost * pb, False, ci)
                        # Verbatim Bloodied_Blade.txt:50,64-67: 2 slashing Strikes + 1 gore Explosion on Frenzy expenditure (b==1)!
                        if blood_blade_t_now > 1e-9:
                            _push_ev(t_cur_s + 0.35 * blood_blade_t_now * max(pb, 0.01), "bb_hit", pb, False, ci)
                            _push_ev(t_cur_s + 0.75 * blood_blade_t_now * max(pb, 0.01), "bb_hit", pb, False, ci)
                            _push_ev(t_cur_s + 0.80 * blood_blade_t_now * max(pb, 0.01), "bb_expl", pb, False, ci)
                        t_cur_s += blood_blade_t_now * pb
                    _advance_state_to(t_cur_s, ci)
                    t_cyc_start = t_cur_s
                    _, eff_as_cyc_0, eff_as_s2_0 = _eff_as_now(t_cyc_start)
                    sand_scour_t_est = 1.0 / max(0.25, agg["weapon_aps"] * 1.00 * eff_as_s2_0)
                    base_wt_now = max(0.90, 7.0 / max(1.0, agg["weapon_aps"] * 3.30 * eff_as_cyc_0))
                    wt_i = base_wt_now
                    t_est_mark = (
                        t_cyc_start
                        + wt_i
                        + sand_scour_t_est
                        + (
                            icry_cast_t
                            if (bp.use_icry and t_cyc_start + wt_i + sand_scour_t_est >= next_icry_t - 1e-9)
                            else 0.0
                        )
                    )
                    if next_smark_t > t_est_mark and (next_smark_t - t_est_mark) <= 0.95:
                        wt_i += (next_smark_t - t_est_mark) + 1e-4
                    # Synchronized chronological Cyclone hit + Blood Wave step loop (strictly monotonic timestamps -> ZERO lookahead!)
                    tk = 0.0
                    has_bw = bp.stance_mode == "sand_wc_blood_cyc"
                    tw = (0.62 / max(0.5, eff_as_cyc_0)) if has_bw else 1e9
                    ch_i = 0
                    bw_i = 0
                    while tk < wt_i - 1e-9 or (has_bw and tw < wt_i - 1e-9):
                        if tk <= tw and tk < wt_i - 1e-9:
                            t_hit = t_cyc_start + tk
                            _push_ev(t_hit, "cyc_hit", cyc_per_hit_cost, True, ci)
                            _advance_state_to(t_hit, ci)
                            _, eff_as_cyc_now, _ = _eff_as_now(t_hit)
                            ch_i += 1
                            tk += 1.0 / max(1.0, agg["weapon_aps"] * 3.30 * eff_as_cyc_now)
                        elif has_bw and tw < wt_i - 1e-9:
                            t_wv = t_cyc_start + tw
                            _push_ev(t_wv, "cyc_wave", pb * 0.65, True, ci)
                            _advance_state_to(t_wv, ci)
                            _, eff_as_wv, _ = _eff_as_now(t_wv)
                            bw_i += 1
                            tw += 0.62 / max(0.5, eff_as_wv)
                        else:
                            break
                    t_cur_s = t_cyc_start + wt_i
                    if bp.weapon_mode == "agnar":
                        _push_ev(t_cur_s, "fangs_weave", 0.50, False, ci)
                    # Boundary A (after Cyclone, before Sand Scour): cast ready War Banner / Sandblast with REAL non-overlapping action time!
                    _try_cast_glory_skills(ci)
                    _, _, eff_as_s2_ss = _eff_as_now(t_cur_s)
                    sand_scour_t_now = 1.0 / max(0.25, agg["weapon_aps"] * 1.00 * eff_as_s2_ss)
                    t_ss = t_cur_s
                    _push_ev(t_ss, "ss_hit", sand_scour_cost, False, ci)
                    # Verbatim Sand_Scour.txt:140-159: Frenzy-consuming Sand Scour fires 4 Sand Disks (20Q) hitting every 0.15s for 1.4s (9 ticks, conservative 1 disk on boss)!
                    for sd_i in range(SS_DISK_TICKS):
                        _push_ev(t_ss + 0.15 * (sd_i + 1), "ss_disk", ps, False, ci)
                    t_cur_s += sand_scour_t_now
                    is_emp_i = False
                    icry_win_i: tuple[float, float] | None = None
                    if bp.use_icry and t_cur_s >= next_icry_t - 1e-9:
                        is_emp_i = True
                        icry_c += 1
                        _push_ev(t_cur_s, "cost_icry", icry_full_cost, True, ci)
                        next_icry_t = t_cur_s + icry_cd
                        icry_win_i = (t_cur_s, t_cur_s + icry_cast_t)
                        t_cur_s += icry_cast_t
                    has_mark_i = False
                    if t_cur_s >= next_smark_t - 1e-9:
                        has_mark_i = True
                        smark_c += 1
                        _push_ev(t_cur_s, "cost_smark", smark_full_cost, False, ci)
                        _push_ev(t_cur_s + 0.35, "smark_apply", 0.0, False, ci)
                        next_smark_t = t_cur_s + smark_cd
                        t_cur_s += 0.35
                    _advance_state_to(t_cur_s, ci)
                    eff_as_wc_now, _, _ = _eff_as_now(t_cur_s)
                    wc_swing_t_now = 2.67 / eff_as_wc_now
                    wc_burg_now = 1.0 + min(0.40, 0.20 * wc_swing_t_now)
                    _push_ev(t_cur_s, "cost_wc", wc_cost, False, ci)
                    t_rel = t_cur_s + wc_swing_t_now
                    _push_ev(t_rel, "wc_strike", 1.0 if is_emp_i else 0.0, False, ci)
                    sn_kind = "wc_sand_emp" if is_emp_i else "wc_sand_un"
                    for sn_i in range(WC_SAND_TICKS):
                        _push_ev(t_rel + 0.15 * (sn_i + 1), sn_kind, ps, False, ci)
                    t_cur_s = t_rel
                    # Boundary B (after Worldcutter release, before next cycle): cast ready War Banner / Sandblast with REAL non-overlapping action time!
                    _try_cast_glory_skills(ci)
                    cyc_mom_ci = (min(wt_i, t_2m) * 1.0 + max(0.0, wt_i - t_2m) * 1.40) / max(0.01, wt_i)
                    cyc_burg_ci = (
                        1.0
                        if is_maa_early_real
                        else (1.0 + (0.10 * wt_i if wt_i <= 2.0 else (0.40 * wt_i - 0.40) / wt_i))
                    )
                    cyc_recs.append(
                        {
                            "ci": ci,
                            "t0": t_c0,
                            "t_end": t_cur_s,
                            "dt": t_cur_s - t_c0,
                            "t_cyc_start": t_cyc_start,
                            "wt": wt_i,
                            "cyc_hits": ch_i,
                            "bw_hits": bw_i,
                            "t_ss": t_ss,
                            "t_rel": t_rel,
                            "wc_swing_t": wc_swing_t_now,
                            "wc_burgeon_m": wc_burg_now,
                            "icry_win": icry_win_i,
                            "cyc_mom_burg": cyc_mom_ci * cyc_burg_ci,
                            "p_blood": pb,
                            "p_sand": ps,
                            "is_emp": is_emp_i,
                            "has_mark": has_mark_i,
                        }
                    )
                tot_t = t_cur_s + 1.25  # Full 1.20s verbatim 8-tick Sandstorm tail!
                _advance_state_to(tot_t, N_DISC_CYCLES - 1)
                if sb_active_start >= 0.0:
                    _close_sb(min(tot_t, sb_until_t))
                avg_sb_dur_s = (sum(sb_durs) / len(sb_durs)) if sb_durs else 0.0
                # Preserve exact causal processing order (NO post-hoc re-sort!) and assert strict non-decreasing timestamps!
                for _i in range(len(processed_ev) - 1):
                    assert processed_ev[_i][0] <= processed_ev[_i + 1][0], (
                        f"Causal order violated at idx {_i}: {processed_ev[_i][0]:.15f} > {processed_ev[_i + 1][0]:.15f}"
                    )
                merged = [(e[0], e[1], e[2], e[3], e[4]) for e in processed_ev]
                ev_buff_mults = [e[5] * e[6] for e in processed_ev]
                # Hard non-overlap gate: zero player attacks/casts may start inside any War Banner or Sandblast cast window!
                action_starts = ("cost_bb", "cyc_hit", "ss_hit", "cost_icry", "cost_smark", "cost_wc")
                for ev_t, ev_k, *_ in merged:
                    if ev_k in action_starts:
                        for cw0, cw1 in wb_cast_windows:
                            assert not (cw0 + 1e-9 < ev_t < cw1 - 1e-9), (
                                f"Action {ev_k} at {ev_t:.4f}s overlaps War Banner cast [{cw0:.4f}, {cw1:.4f}]"
                            )
                        for cw0, cw1 in sb_cast_windows:
                            assert not (cw0 + 1e-9 < ev_t < cw1 - 1e-9), (
                                f"Action {ev_k} at {ev_t:.4f}s overlaps Sandblast cast [{cw0:.4f}, {cw1:.4f}]"
                            )

                # Exact 64-state joint event-stream Markov chain: (frenzy 0..3, mark 0..1, blood_ok 0..1, sand_even 0..1, sand_odd 0..1)!
                joint = [0.0] * 64
                for fk in range(4):
                    joint[fk << 4] = init_frenzy[fk]
                mark_exp_t = -1.0
                p_hit_c_ws2 = hit_chance * (1.0 if is_inev else p_crit)
                p_hit_c_ws1 = (hit_chance_ws1 if use_ws1_ruin else hit_chance) * (
                    1.0 if is_inev else (p_crit_ws1 if use_ws1_ruin else p_crit)
                )
                cons_by_kind = {
                    "sb_hit": 0.0,
                    "wc_strike_emp": 0.0,
                    "wc_strike_un": 0.0,
                    "wc_sand_emp": 0.0,
                    "wc_sand_un": 0.0,
                    "cyc_hit": 0.0,
                    "cyc_wave": 0.0,
                    "ss_hit": 0.0,
                    "ss_disk": 0.0,
                    "bb_hit": 0.0,
                    "bb_expl": 0.0,
                }
                tot_mark_cons = 0.0
                tot_frenzy_refills = 0.0
                sb_cons_events: list[tuple[float, float]] = []
                ev_mark_cons: list[float] = [0.0] * len(merged)
                p_blood_out = [0.0] * N_DISC_CYCLES
                p_sand_out = [0.0] * N_DISC_CYCLES

                bb_checked = [False] * N_DISC_CYCLES

                def _expire_mark_if_needed(now_t: float):
                    if now_t > mark_exp_t + 1e-9:
                        for idx in range(64):
                            if idx & 8:
                                v = joint[idx]
                                if v:
                                    joint[idx & ~8] += v
                                    joint[idx] = 0.0

                def _do_bb(ci_idx: int):
                    nonlocal joint
                    if bb_checked[ci_idx]:
                        return
                    bb_checked[ci_idx] = True
                    nxt = [0.0] * 64
                    if bp.stance_mode != "sand_wc_blood_cyc":
                        p_blood_out[ci_idx] = 0.0
                        for idx, v in enumerate(joint):
                            if v:
                                nxt[idx & ~4] += v
                        joint = nxt
                        return
                    pb_val = 0.0
                    for idx, v in enumerate(joint):
                        if not v:
                            continue
                        fk = idx >> 4
                        low = idx & 0b01011
                        if fk >= 2:
                            pb_val += v
                            nxt[((fk - 1) << 4) | low | 4] += v
                        else:
                            nxt[(fk << 4) | low] += v
                    p_blood_out[ci_idx] = pb_val
                    joint = nxt

                def _consume_mark_hit(
                    ev_idx: int, kind_key: str, p_c_val: float, req_mask: int = 0, ev_time_tag: float = 0.0
                ):
                    nonlocal tot_mark_cons, tot_frenzy_refills, joint
                    c_prob = 0.0
                    full_mask = 8 | req_mask
                    for idx, v in enumerate(joint):
                        if v and (idx & full_mask) == full_mask:
                            c_prob += v * p_c_val
                    if c_prob > 1e-12:
                        cons_by_kind[kind_key] += c_prob
                        ev_mark_cons[ev_idx] = c_prob
                        tot_mark_cons += c_prob
                        if kind_key == "sb_hit":
                            sb_cons_events.append((ev_time_tag, c_prob))
                        nxt = [0.0] * 64
                        refilled = 0.0
                        for idx, v in enumerate(joint):
                            if not v:
                                continue
                            if (idx & full_mask) == full_mask:
                                nxt[idx] += v * (1.0 - p_c_val)
                                refilled += v * p_c_val
                                nxt[48 | (idx & 0b00111)] += v * p_c_val
                            else:
                                nxt[idx] += v
                        tot_frenzy_refills += refilled
                        joint = nxt

                for ev_idx, (ev_t, ev_k, ev_v, ev_ws1, ev_ci) in enumerate(merged):
                    _expire_mark_if_needed(ev_t)
                    if ev_k == "cost_bb":
                        _do_bb(ev_ci)
                    elif ev_k in ("bb_hit", "bb_expl"):
                        if not bb_checked[ev_ci]:
                            _do_bb(ev_ci)
                        if ev_t <= mark_exp_t + 1e-9:
                            _consume_mark_hit(ev_idx, ev_k, p_hit_c_ws2, req_mask=4)
                    elif ev_k == "cyc_hit":
                        if not bb_checked[ev_ci]:
                            _do_bb(ev_ci)
                        if ev_t <= mark_exp_t + 1e-9:
                            _consume_mark_hit(ev_idx, "cyc_hit", p_hit_c_ws1)
                    elif ev_k == "cyc_wave":
                        if not bb_checked[ev_ci]:
                            _do_bb(ev_ci)
                        if ev_t <= mark_exp_t + 1e-9:
                            _consume_mark_hit(ev_idx, "cyc_wave", p_hit_c_ws1 * 0.65, req_mask=4)
                    elif ev_k == "ss_hit":
                        if not bb_checked[ev_ci]:
                            _do_bb(ev_ci)
                        s_bit = 1 if (ev_ci & 1) else 2
                        s_keep = (~s_bit) & 0b01111
                        ps_val = 0.0
                        nxt_s = [0.0] * 64
                        for idx, v in enumerate(joint):
                            if not v:
                                continue
                            fk = idx >> 4
                            low = idx & s_keep
                            if fk >= 1:
                                ps_val += v
                                nxt_s[((fk - 1) << 4) | low | s_bit] += v
                            else:
                                nxt_s[low] += v
                        p_sand_out[ev_ci] = ps_val
                        joint = nxt_s
                        if ev_t <= mark_exp_t + 1e-9:
                            _consume_mark_hit(ev_idx, "ss_hit", p_hit_c_ws2)
                    elif ev_k == "ss_disk":
                        if ev_t <= mark_exp_t + 1e-9:
                            _consume_mark_hit(ev_idx, "ss_disk", p_hit_c_ws2, req_mask=(1 if (ev_ci & 1) else 2))
                    elif ev_k == "smark_apply":
                        for idx in range(64):
                            if not (idx & 8):
                                v = joint[idx]
                                if v:
                                    joint[idx | 8] += v
                                    joint[idx] = 0.0
                        mark_exp_t = ev_t + 8.0
                    elif ev_k == "sb_hit":
                        if ev_t <= mark_exp_t + 1e-9:
                            _consume_mark_hit(ev_idx, "sb_hit", p_hit_c_ws2, ev_time_tag=ev_t)
                    elif ev_k == "wc_strike":
                        if ev_t <= mark_exp_t + 1e-9:
                            _consume_mark_hit(ev_idx, "wc_strike_emp" if ev_v > 0.5 else "wc_strike_un", p_hit_c_ws2)
                    elif ev_k in ("wc_sand_emp", "wc_sand_un"):
                        if ev_t <= mark_exp_t + 1e-9:
                            _consume_mark_hit(ev_idx, ev_k, p_hit_c_ws2, req_mask=(1 if (ev_ci & 1) else 2))
                # Enforce probability conservation, Mark-consumption == Frenzy-refill conservation & 2-cycle parity separation!
                assert abs(sum(joint) - 1.0) < 1e-12, f"Joint probability drift: {sum(joint)}"
                assert abs(tot_mark_cons - tot_frenzy_refills) < 1e-12, (
                    f"Mark/refill mismatch: {tot_mark_cons} vs {tot_frenzy_refills}"
                )
                assert abs(sum(ev_mark_cons) - tot_mark_cons) < 1e-12, "Per-event mark conservation drift"
                for ci_g in range(N_DISC_CYCLES - 2):
                    assert cyc_recs[ci_g + 2]["t_ss"] > cyc_recs[ci_g]["t_rel"] + 0.15 * WC_SAND_TICKS - 1e-9, (
                        f"Sandstorm overlap across 2 cycles at cycle {ci_g}"
                    )
                    assert cyc_recs[ci_g + 2]["t_ss"] > cyc_recs[ci_g]["t_ss"] + 0.15 * SS_DISK_TICKS - 1e-9, (
                        f"Sand Scour disk overlap across 2 cycles at cycle {ci_g}"
                    )
                return {
                    "all_events": merged,
                    "ev_buff_mults": ev_buff_mults,
                    "ev_mark_cons": ev_mark_cons,
                    "cycle_records": cyc_recs,
                    "tot_t": tot_t,
                    "icry_casts": icry_c,
                    "smark_casts": smark_c,
                    "sb_casts": sb_c,
                    "first_sb_t": first_sb,
                    "sb_disk_hits": sb_hits_c,
                    "avg_sb_dur_s": avg_sb_dur_s,
                    "sb_windows": sb_windows,
                    "sb_cons_events": sb_cons_events,
                    "wb_windows": wb_windows,
                    "wb_cast_windows": wb_cast_windows,
                    "sb_cast_windows": sb_cast_windows,
                    "p_blood_out": p_blood_out,
                    "p_sand_out": p_sand_out,
                    "cons_by_kind": cons_by_kind,
                    "tot_mark_cons": tot_mark_cons,
                }

            def _solve_fp(init_fr: list[float]) -> tuple[dict, float]:
                pb_c = [1.0] * N_DISC_CYCLES
                ps_c = [1.0] * N_DISC_CYCLES
                res_tr = None
                fp_res = 1.0
                for _fp in range(40):
                    res_tr = _build_and_trace_stream(pb_c, ps_c, init_fr)
                    fp_res = max(
                        max(abs(a - b) for a, b in zip(pb_c, res_tr["p_blood_out"])),
                        max(abs(a - b) for a, b in zip(ps_c, res_tr["p_sand_out"])),
                    )
                    if fp_res < 1e-10:
                        break
                    if _fp >= 12:
                        pb_c = [0.5 * a + 0.5 * b for a, b in zip(pb_c, res_tr["p_blood_out"])]
                        ps_c = [0.5 * a + 0.5 * b for a, b in zip(ps_c, res_tr["p_sand_out"])]
                    else:
                        pb_c, ps_c = res_tr["p_blood_out"], res_tr["p_sand_out"]
                assert fp_res < 1e-9, (
                    f"{bp.key} ({tier}): Frenzy/Mark fixed-point residual {fp_res:.3e} did not converge!"
                )
                return res_tr, fp_res

            # 100% Causal Forward-in-Time Discrete-Event Evaluation (ZERO outer War Banner/Rage fixed-point approximation!):
            # Event stream, bleed uptimes, rage trace, and empowerment probabilities are independent of boss resistances,
            # so cache them cleanly across Std (12/50/30) and Exp (20/75/50) profile evaluations.
            if "tr" in _wc_stream_cache:
                tr = _wc_stream_cache["tr"]  # type: ignore[assignment]
                fp_residual = _wc_stream_cache["fp_residual"]  # type: ignore[assignment]
                tr_zero = _wc_stream_cache["tr_zero"]  # type: ignore[assignment]
                tr_worst_bb = _wc_stream_cache["tr_worst_bb"]  # type: ignore[assignment]
            else:
                tr, fp_residual = _solve_fp([0.0, 0.0, 1.0, 0.0])
                tr_zero, _ = _solve_fp([1.0, 0.0, 0.0, 0.0])
                tr_worst_bb = (
                    _build_and_trace_stream([1.0] * N_DISC_CYCLES, [1.0] * N_DISC_CYCLES, [0.0, 0.0, 1.0, 0.0])
                    if is_maa_early_real
                    else None
                )
                _wc_stream_cache["tr"] = tr
                _wc_stream_cache["fp_residual"] = fp_residual
                _wc_stream_cache["tr_zero"] = tr_zero
                _wc_stream_cache["tr_worst_bb"] = tr_worst_bb

            all_events = tr["all_events"]
            ev_buff_mults = tr["ev_buff_mults"]
            ev_mark_cons = tr["ev_mark_cons"]
            cycle_records = tr["cycle_records"]
            tot_sched_t = tr["tot_t"]
            avg_cycle_t = sum(cr["dt"] for cr in cycle_records) / len(cycle_records)

            # Base unit hit damages at (wb_m=1.0, rage_m=1.0, per-cycle Burgeon/Momentum=1.0); eval_damage_hit is strictly linear in more_mult!
            if is_maa_early_real or is_maa_mid_real:
                wc_sup_base = 1.50 * cc2_more
            elif is_maa_late_real:
                wc_sup_base = 1.50 * cc2_more * 1.25
            else:
                wc_sup_base = 1.30 * 1.50 * vorana_or_atalui_more

            def _build_phase_unit_hits(
                enemy_low_life: bool, enemy_bleed_frac: float
            ) -> dict[str, tuple[float, float] | float]:
                def _eh(*a, **kw):
                    kw.setdefault("boss_chaos", boss_chaos)
                    return eval_damage_hit(*a, **kw)

                def _wc_base(is_emp: bool, added_bp_ov: float | None = None):
                    abp = added_bp_for_wc if added_bp_ov is None else added_bp_ov
                    st_tot, st_p = _eh(
                        WC_FULL[wc_lv]["strike_pct"] * 5.0,
                        wc_sup_base * amazon_ow_avg,
                        boss_pdr,
                        boss_ele,
                        use_rakiata=(uses_rakiata_wc and is_emp),
                        is_empowered=is_emp,
                        is_ice_cyc=False,
                        added_bp_phys=abp,
                        is_boss=True,
                        extra_phys_bonus=atalui_ex_p,
                        phys_more_mult=wc_phys_more,
                        return_split=True,
                        enemy_low_life=enemy_low_life,
                        enemy_bleeding_frac=enemy_bleed_frac,
                    )
                    sn_tot, sn_p = _eh(
                        WC_FULL[wc_lv]["sand_pct"] * 4.0 * float(WC_SAND_TICKS),
                        wc_sup_base * amazon_ow_avg,
                        boss_pdr,
                        boss_ele,
                        use_rakiata=(uses_rakiata_wc and is_emp),
                        is_empowered=is_emp,
                        is_ice_cyc=False,
                        added_bp_phys=abp,
                        is_boss=True,
                        extra_phys_bonus=atalui_ex_p,
                        phys_more_mult=wc_phys_more,
                        return_split=True,
                        enemy_low_life=enemy_low_life,
                        enemy_bleeding_frac=enemy_bleed_frac,
                    )
                    return st_tot, st_p, sn_tot / float(WC_SAND_TICKS), sn_p / float(WC_SAND_TICKS)

                st_te_, st_pe_, snt_te_, snt_pe_ = _wc_base(True)
                st_tu_, st_pu_, snt_tu_, snt_pu_ = _wc_base(False)
                st_te_nh = st_pe_nh = snt_te_nh = snt_pe_nh = st_tu_nh = st_pu_nh = snt_tu_nh = snt_pu_nh = 0.0
                if is_maa_early_real and (not enemy_low_life) and enemy_bleed_frac <= 0.0:
                    st_te_nh, st_pe_nh, snt_te_nh, snt_pe_nh = _wc_base(True, added_bp_ov=0.0)
                    st_tu_nh, st_pu_nh, snt_tu_nh, snt_pu_nh = _wc_base(False, added_bp_ov=0.0)
                ss_u = _eh(
                    SAND_SCOUR_ATK_PCT[ss_eff_lv],
                    amazon_ow_avg,
                    boss_pdr,
                    boss_ele,
                    use_rakiata=False,
                    is_empowered=False,
                    is_ice_cyc=False,
                    added_bp_phys=ss_added_eval,
                    is_boss=True,
                    return_split=True,
                    enemy_low_life=enemy_low_life,
                    enemy_bleeding_frac=enemy_bleed_frac,
                )
                ss_e = _eh(
                    SAND_SCOUR_ATK_PCT[ss_eff_lv],
                    amazon_ow_avg,
                    boss_pdr,
                    boss_ele,
                    use_rakiata=False,
                    is_empowered=True,
                    is_ice_cyc=False,
                    added_bp_phys=ss_added_eval,
                    is_boss=True,
                    return_split=True,
                    enemy_low_life=enemy_low_life,
                    enemy_bleeding_frac=enemy_bleed_frac,
                )
                ssd_u = _eh(
                    SAND_SCOUR_DISK_PCT[ss_eff_lv],
                    amazon_ow_avg,
                    boss_pdr,
                    boss_ele,
                    use_rakiata=False,
                    is_empowered=False,
                    is_ice_cyc=False,
                    added_bp_phys=ss_added_eval,
                    is_boss=True,
                    return_split=True,
                    enemy_low_life=enemy_low_life,
                    enemy_bleeding_frac=enemy_bleed_frac,
                )
                ssd_e = _eh(
                    SAND_SCOUR_DISK_PCT[ss_eff_lv],
                    amazon_ow_avg,
                    boss_pdr,
                    boss_ele,
                    use_rakiata=False,
                    is_empowered=True,
                    is_ice_cyc=False,
                    added_bp_phys=ss_added_eval,
                    is_boss=True,
                    return_split=True,
                    enemy_low_life=enemy_low_life,
                    enemy_bleeding_frac=enemy_bleed_frac,
                )
                if bp.stance_mode == "sand_wc_blood_cyc":
                    bbs_u = _eh(
                        BLOODIED_BLADE_STRIKE_PCT[bb_eff_lv],
                        amazon_ow_avg,
                        boss_pdr,
                        boss_ele,
                        use_rakiata=False,
                        is_empowered=False,
                        is_ice_cyc=False,
                        added_bp_phys=bb_added_eval,
                        is_boss=True,
                        return_split=True,
                        enemy_low_life=enemy_low_life,
                        enemy_bleeding_frac=enemy_bleed_frac,
                    )
                    bbe_u = _eh(
                        BLOODIED_BLADE_EXPL_PCT[bb_eff_lv],
                        amazon_ow_avg,
                        boss_pdr,
                        boss_ele,
                        use_rakiata=False,
                        is_empowered=False,
                        is_ice_cyc=False,
                        added_bp_phys=bb_added_eval,
                        is_boss=True,
                        return_split=True,
                        enemy_low_life=enemy_low_life,
                        enemy_bleeding_frac=enemy_bleed_frac,
                    )
                    bbs_e = _eh(
                        BLOODIED_BLADE_STRIKE_PCT[bb_eff_lv],
                        amazon_ow_avg,
                        boss_pdr,
                        boss_ele,
                        use_rakiata=False,
                        is_empowered=True,
                        is_ice_cyc=False,
                        added_bp_phys=bb_added_eval,
                        is_boss=True,
                        return_split=True,
                        enemy_low_life=enemy_low_life,
                        enemy_bleeding_frac=enemy_bleed_frac,
                    )
                    bbe_e = _eh(
                        BLOODIED_BLADE_EXPL_PCT[bb_eff_lv],
                        amazon_ow_avg,
                        boss_pdr,
                        boss_ele,
                        use_rakiata=False,
                        is_empowered=True,
                        is_ice_cyc=False,
                        added_bp_phys=bb_added_eval,
                        is_boss=True,
                        return_split=True,
                        enemy_low_life=enemy_low_life,
                        enemy_bleeding_frac=enemy_bleed_frac,
                    )
                else:
                    bbs_u = bbe_u = bbs_e = bbe_e = (0.0, 0.0)
                cyc_extra_base = 1.00 if (has_blood_magic or use_berserk or is_maa_early_real) else 1.12
                is_ice_c = bp.invoker_blizzard
                cyc_u = _eh(
                    CYC_FULL[cyc_lv]["cyc_pct"],
                    cyc_extra_base * amazon_ow_avg,
                    boss_pdr,
                    boss_ele,
                    use_rakiata=False,
                    is_empowered=False,
                    is_ice_cyc=is_ice_c,
                    added_bp_phys=cyc_added_for_eval,
                    is_boss=True,
                    use_ws1=use_ws1_ruin,
                    return_split=True,
                    enemy_low_life=enemy_low_life,
                    enemy_bleeding_frac=enemy_bleed_frac,
                )
                cyc_e = _eh(
                    CYC_FULL[cyc_lv]["cyc_pct"],
                    cyc_extra_base * amazon_ow_avg,
                    boss_pdr,
                    boss_ele,
                    use_rakiata=False,
                    is_empowered=True,
                    is_ice_cyc=is_ice_c,
                    added_bp_phys=cyc_added_for_eval,
                    is_boss=True,
                    use_ws1=use_ws1_ruin,
                    return_split=True,
                    enemy_low_life=enemy_low_life,
                    enemy_bleeding_frac=enemy_bleed_frac,
                )
                if bp.stance_mode == "sand_wc_blood_cyc":
                    bw_u = _eh(
                        CYC_FULL[cyc_lv]["blood_pct"],
                        cyc_extra_base * amazon_ow_avg,
                        boss_pdr,
                        boss_ele,
                        use_rakiata=False,
                        is_empowered=False,
                        is_ice_cyc=is_ice_c,
                        added_bp_phys=cyc_added_for_eval,
                        is_boss=True,
                        use_ws1=use_ws1_ruin,
                        return_split=True,
                        enemy_low_life=enemy_low_life,
                        enemy_bleeding_frac=enemy_bleed_frac,
                    )
                    bw_e = _eh(
                        CYC_FULL[cyc_lv]["blood_pct"],
                        cyc_extra_base * amazon_ow_avg,
                        boss_pdr,
                        boss_ele,
                        use_rakiata=False,
                        is_empowered=True,
                        is_ice_cyc=is_ice_c,
                        added_bp_phys=cyc_added_for_eval,
                        is_boss=True,
                        use_ws1=use_ws1_ruin,
                        return_split=True,
                        enemy_low_life=enemy_low_life,
                        enemy_bleeding_frac=enemy_bleed_frac,
                    )
                else:
                    bw_u = bw_e = (0.0, 0.0)
                fangs_h = 0.0
                if bp.weapon_mode == "agnar":
                    fangs_ad = 480.0 + 180.0 * 2.0 * 0.70 + 78.0 * 3.0 * 0.65
                    fangs_h = _eh(
                        fangs_ad,
                        1.25 * 1.25 * amazon_ow_avg,
                        boss_pdr,
                        boss_ele,
                        use_rakiata=False,
                        is_empowered=False,
                        is_ice_cyc=False,
                        is_boss=True,
                        enemy_low_life=enemy_low_life,
                        enemy_bleeding_frac=enemy_bleed_frac,
                    )
                if bp.use_sandblast:
                    sb_u = _eh(
                        SANDBLAST_TBL[sb_lv]["disk_pct"],
                        cc2_more * amazon_ow_avg,
                        boss_pdr,
                        boss_ele,
                        use_rakiata=False,
                        is_empowered=False,
                        is_ice_cyc=False,
                        added_bp_phys=sb_added_eval,
                        is_boss=True,
                        return_split=True,
                        enemy_low_life=enemy_low_life,
                        enemy_bleeding_frac=enemy_bleed_frac,
                    )
                    sb_e = _eh(
                        SANDBLAST_TBL[sb_lv]["disk_pct"],
                        cc2_more * amazon_ow_avg,
                        boss_pdr,
                        boss_ele,
                        use_rakiata=False,
                        is_empowered=True,
                        is_ice_cyc=False,
                        added_bp_phys=sb_added_eval,
                        is_boss=True,
                        return_split=True,
                        enemy_low_life=enemy_low_life,
                        enemy_bleeding_frac=enemy_bleed_frac,
                    )
                else:
                    sb_u = sb_e = (0.0, 0.0)
                return {
                    "wc_st_e": (st_te_, st_pe_),
                    "wc_st_u": (st_tu_, st_pu_),
                    "wc_sn_e": (snt_te_, snt_pe_),
                    "wc_sn_u": (snt_tu_, snt_pu_),
                    "wc_st_e_nh": (st_te_nh, st_pe_nh),
                    "wc_st_u_nh": (st_tu_nh, st_pu_nh),
                    "wc_sn_e_nh": (snt_te_nh, snt_pe_nh),
                    "wc_sn_u_nh": (snt_tu_nh, snt_pu_nh),
                    "ss_u": ss_u,
                    "ss_e": ss_e,
                    "ssd_u": ssd_u,
                    "ssd_e": ssd_e,
                    "bbs_u": bbs_u,
                    "bbs_e": bbs_e,
                    "bbe_u": bbe_u,
                    "bbe_e": bbe_e,
                    "cyc_u": cyc_u,
                    "cyc_e": cyc_e,
                    "bw_u": bw_u,
                    "bw_e": bw_e,
                    "sb_u": sb_u,
                    "sb_e": sb_e,
                    "fangs": fangs_h,
                }

            # Build phase unit hit tables: high-life (no bleed / with bleed) and, if Low-Life mods allocated, low-life too.
            hits_hi_0 = _build_phase_unit_hits(False, 0.0)
            hits_hi_b = _build_phase_unit_hits(False, 1.0) if has_bleed_dmg_mod else hits_hi_0
            if has_low_life_mods:
                hits_lo_0 = _build_phase_unit_hits(True, 0.0)
                hits_lo_b = _build_phase_unit_hits(True, 1.0) if has_bleed_dmg_mod else hits_lo_0
            else:
                hits_lo_0 = hits_hi_0
                hits_lo_b = hits_hi_b

            st_te, st_pe = hits_hi_0["wc_st_e"]
            st_tu, st_pu = hits_hi_0["wc_st_u"]
            snt_te, snt_pe = hits_hi_0["wc_sn_e"]
            snt_tu, snt_pu = hits_hi_0["wc_sn_u"]
            st_te_noheft, st_pe_noheft = hits_hi_0["wc_st_e_nh"]
            st_tu_noheft, st_pu_noheft = hits_hi_0["wc_st_u_nh"]
            snt_te_noheft, snt_pe_noheft = hits_hi_0["wc_sn_e_nh"]
            snt_tu_noheft, snt_pu_noheft = hits_hi_0["wc_sn_u_nh"]
            ss_one_tot, ss_one_phys = hits_hi_0["ss_u"]
            ss_one_emp_tot, ss_one_emp_phys = hits_hi_0["ss_e"]
            ss_disk_tot, ss_disk_phys = hits_hi_0["ssd_u"]
            ss_disk_emp_tot, ss_disk_emp_phys = hits_hi_0["ssd_e"]
            bb_strike_tot, bb_strike_phys = hits_hi_0["bbs_u"]
            bb_strike_emp_tot, bb_strike_emp_phys = hits_hi_0["bbs_e"]
            bb_expl_tot, bb_expl_phys = hits_hi_0["bbe_u"]
            bb_expl_emp_tot, bb_expl_emp_phys = hits_hi_0["bbe_e"]
            cyc_one_tot, cyc_one_phys = hits_hi_0["cyc_u"]
            cyc_one_emp_tot, cyc_one_emp_phys = hits_hi_0["cyc_e"]
            bw_hit_tot, bw_hit_phys = hits_hi_0["bw_u"]
            bw_hit_emp_tot, bw_hit_emp_phys = hits_hi_0["bw_e"]
            sb_one_tot, sb_one_phys = hits_hi_0["sb_u"]
            sb_one_emp_tot, sb_one_emp_phys = hits_hi_0["sb_e"]

            # Causal per-event rolling Bleeding uptime (8.0s PoE2 1.0 monster base duration, scaled by faster/duration)
            if "ev_bleed_probs" in _wc_stream_cache:
                ev_bleed_probs = _wc_stream_cache["ev_bleed_probs"]  # type: ignore[assignment]
                bleed_uptime_boss = _wc_stream_cache["bleed_uptime_boss"]  # type: ignore[assignment]
                bleed_uptime_boss_steady = _wc_stream_cache["bleed_uptime_boss_steady"]  # type: ignore[assignment]
                avg_rg_full = _wc_stream_cache["avg_rg_full"]  # type: ignore[assignment]
            else:
                ev_bleed_probs, bleed_uptime_boss, bleed_uptime_boss_steady = compute_event_bleed_uptimes(
                    all_events,
                    cycle_records,
                    bleed_dur_s,
                    can_bleed_phys,
                    bleed_chance_frac_ws1,
                    bleed_chance_frac_ws2,
                    hit_chance_ws1 if use_ws1_ruin else hit_chance,
                    hit_chance,
                    bp.stance_mode,
                    tot_sched_t,
                )
                avg_rg_full, _ = sim_event_stream_rage(all_events, tot_sched_t, tot_sched_t)
                _wc_stream_cache["ev_bleed_probs"] = ev_bleed_probs
                _wc_stream_cache["bleed_uptime_boss"] = bleed_uptime_boss
                _wc_stream_cache["bleed_uptime_boss_steady"] = bleed_uptime_boss_steady
                _wc_stream_cache["avg_rg_full"] = avg_rg_full

            # Continuous non-MAA auxiliary DPS (Seething Metal / Elemental Expression; identically 0.0 for Master at Arms Sword!)
            wb_steady_ev = (
                (sum(max(0.0, min(we, tot_sched_t) - ws) for (ws, we) in tr["wb_windows"]) / max(0.01, tot_sched_t))
                if use_war_banner
                else 0.0
            )

            def _cont_dps_for(enemy_low_life: bool) -> tuple[float, float, float]:
                seeth = 0.0
                if bp.use_seething_metal and "Seething Metal" in active_spirit_gems:
                    swords_per_cycle = min(9.0, avg_cycle_t / 1.54) * 0.75
                    seeth = (swords_per_cycle / avg_cycle_t) * eval_damage_hit(
                        SEETHING_TBL[sm_lv]["proj_pct"],
                        1.15 * (1.0 + 0.25 * wb_steady_ev) * (1.0 + avg_rg_full * rage_eff / 100.0) * amazon_ow_avg,
                        boss_pdr,
                        boss_ele,
                        use_rakiata=False,
                        is_empowered=False,
                        is_ice_cyc=False,
                        is_boss=True,
                        enemy_low_life=enemy_low_life,
                        enemy_bleeding_frac=bleed_uptime_boss_steady,
                    )
                ee_d, ee_m = calc_ee_dps(
                    boss_ele,
                    is_boss=True,
                    enemy_low_life=enemy_low_life,
                    enemy_bleeding_frac=bleed_uptime_boss_steady,
                )
                return seeth + ee_d, ee_d, ee_m

            cont_dps_hi, ee_dps, ee_mana_s = _cont_dps_for(False)
            cont_dps_lo = _cont_dps_for(True)[0] if has_low_life_mods else cont_dps_hi
            seething_dps_hi = cont_dps_hi - ee_dps

            # Event-by-event causal boss damage accumulation with joint `(emp_charges, active_casts, impale_queue)` state tracking
            # (production 48-cycle pass uses bounded tail-merging at max_states=160; measured <0.02% bias vs 4000 states).
            p_mit_imp = max(1e-6, 1.0 - boss_pdr)
            has_tireless = bp.use_icry and (has_blood_magic or bp.warbringer_0cd_cry)
            p_tireless_keep = 0.25 if has_tireless else 0.0
            max_emp_charges = 3 if use_ws1_ruin else 2
            if "ev_emp_probs" in _wc_stream_cache:
                ev_emp_probs = _wc_stream_cache["ev_emp_probs"]  # type: ignore[assignment]
                ev_cast_ids = _wc_stream_cache["ev_cast_ids"]  # type: ignore[assignment]
                emp_avgs = _wc_stream_cache["emp_avgs"]  # type: ignore[assignment]
                last_idx_for_cid = _wc_stream_cache["last_idx_for_cid"]  # type: ignore[assignment]
            else:
                ev_emp_probs, ev_cast_ids, emp_avgs = compute_event_emp_probs(
                    all_events, cycle_records, max_emp_charges, p_tireless_keep
                )

                # Precompute final event index of each cast_id so in-flight cast slots clear immediately once done
                last_idx_for_cid: dict[int, int] = {}
                for _idx_c, _cid in enumerate(ev_cast_ids):
                    if _cid >= 0:
                        last_idx_for_cid[_cid] = _idx_c
                _wc_stream_cache["ev_emp_probs"] = ev_emp_probs
                _wc_stream_cache["ev_cast_ids"] = ev_cast_ids
                _wc_stream_cache["emp_avgs"] = emp_avgs
                _wc_stream_cache["last_idx_for_cid"] = last_idx_for_cid

            mark_cond_inc_frac_ll = (
                (smark_cdb_raw * (2.0 * p_crit / (1.0 + p_crit)) / max(1.0, crit_mult_low_life))
                if is_inev
                else (smark_cdb_raw / max(1.0, crit_mult_low_life))
            )
            mark_cond_inc_frac_ws1_ll = (
                (
                    (smark_cdb_raw * (2.0 * p_crit_ws1 / (1.0 + p_crit_ws1)) / max(1.0, crit_mult_low_life_ws1))
                    if is_inev
                    else (smark_cdb_raw / max(1.0, crit_mult_low_life_ws1))
                )
                if use_ws1_ruin
                else mark_cond_inc_frac_ll
            )

            def _interp_pair(h0: dict, hb: dict, key: str, p_bl: float) -> tuple[float, float]:
                a0, b0 = h0[key]
                if p_bl <= 1e-12 or (hb is h0):
                    return a0, b0
                a1, b1 = hb[key]
                return a0 + p_bl * (a1 - a0), b0 + p_bl * (b1 - b0)

            def _run_event_pass(phase_mode: str) -> dict:
                """Run one causal 48-cycle pass with bounded joint (emp_charges, active_casts, impale_queue) tracking (max_states=160).

                phase_mode:
                  - "high": boss strictly above 35% HP (Finality/Dispatch Foes OFF)
                  - "low": boss strictly on Low Life <= 35% HP (Finality/Dispatch Foes ON)
                  - "causal_ttk": starts high-life and switches to low-life once cum_dmg >= low_life_dmg_threshold
                """
                imp_mag_pct = jwl_extra.get("impale_magnitude_pct", 0.0)
                imp_f = JointTirelessImpaleTracker(
                    p_mit_imp,
                    max_emp_charges=max_emp_charges,
                    p_tireless_keep=p_tireless_keep,
                    max_stacks=20.0,
                    max_states=160,
                    impale_magnitude_pct=imp_mag_pct,
                )
                imp_s = JointTirelessImpaleTracker(
                    p_mit_imp,
                    max_emp_charges=max_emp_charges,
                    p_tireless_keep=p_tireless_keep,
                    max_stacks=20.0,
                    max_states=160,
                    impale_magnitude_pct=imp_mag_pct,
                    _shared_pool=imp_f,
                )
                imp_dmg_f = 0.0
                imp_dmg_s = 0.0
                cum_d = 0.0
                cum_ds = 0.0
                cum_d_mid = 0.0
                cum_ds_mid = 0.0
                t_mid_s = 0.5 * tot_sched_t
                mid_rec = False
                ttk_v = -1.0
                t_prev = 0.0
                wc_tot = 0.0
                sec_tot = 0.0
                sb_tot = 0.0
                cyc_started_ci = -1
                slot_wc = JointTirelessImpaleTracker.SLOT_WC
                slot_bb = JointTirelessImpaleTracker.SLOT_BB
                slot_cyc = JointTirelessImpaleTracker.SLOT_CYC
                slot_ss = JointTirelessImpaleTracker.SLOT_SS
                slot_sb = JointTirelessImpaleTracker.SLOT_SB

                for idx_e, (ev_t, ev_k, ev_v, ev_ws1, ev_ci) in enumerate(all_events):
                    in_ll = (phase_mode == "low") or (phase_mode == "causal_ttk" and cum_d >= low_life_dmg_threshold)
                    c_dps_now = cont_dps_lo if in_ll else cont_dps_hi
                    if not mid_rec and ev_t >= t_mid_s:
                        cum_d_mid = cum_d + c_dps_now * max(0.0, t_mid_s - t_prev)
                        cum_ds_mid = cum_ds + c_dps_now * max(0.0, t_mid_s - t_prev)
                        mid_rec = True
                    if c_dps_now > 0.0 and ev_t > t_prev:
                        seg_c = c_dps_now * (ev_t - t_prev)
                        if ttk_v < 0.0 and cum_d + seg_c >= boss_eff_hp:
                            ttk_v = t_prev + (boss_eff_hp - cum_d) / c_dps_now
                        cum_d += seg_c
                        cum_ds += seg_c
                    t_prev = ev_t

                    # Joint charge/cast transitions for Malice Impale (retaining shared cycle p_blood / p_sand stance outcomes!)
                    if bp.use_malice_impale:
                        if ev_k == "cost_icry":
                            imp_f.reset_charges()
                            imp_s.reset_charges()
                        elif ev_k == "cost_wc":
                            s_ch = (
                                JointTirelessImpaleTracker.STANCE_SAND_ODD
                                if (ev_ci & 1)
                                else JointTirelessImpaleTracker.STANCE_SAND_EVEN
                            )
                            imp_f.start_cast(slot_wc, 1.0, inherit_secondary_stance=s_ch)
                            imp_s.start_cast(slot_wc, 1.0, inherit_secondary_stance=s_ch)
                        elif ev_k == "cost_sb":
                            imp_f.start_cast(slot_sb, 1.0)
                            imp_s.start_cast(slot_sb, 1.0)
                        elif ev_k == "cost_bb":
                            pb_c = cycle_records[ev_ci]["p_blood"]
                            imp_f.start_cast(slot_bb, pb_c, record_stance=JointTirelessImpaleTracker.STANCE_BLOOD)
                            imp_s.start_cast(slot_bb, pb_c, record_stance=JointTirelessImpaleTracker.STANCE_BLOOD)
                        elif ev_k in ("cyc_hit", "cyc_wave") and ev_ci != cyc_started_ci:
                            cyc_started_ci = ev_ci
                            if bp.stance_mode == "sand_wc_blood_cyc":
                                imp_f.start_cast(
                                    slot_cyc,
                                    1.0,
                                    inherit_secondary_stance=JointTirelessImpaleTracker.STANCE_BLOOD,
                                )
                                imp_s.start_cast(
                                    slot_cyc,
                                    1.0,
                                    inherit_secondary_stance=JointTirelessImpaleTracker.STANCE_BLOOD,
                                )
                            else:
                                imp_f.start_cast(slot_cyc, 1.0, p_secondary=0.0)
                                imp_s.start_cast(slot_cyc, 1.0, p_secondary=0.0)
                        elif ev_k == "ss_hit":
                            ps_c = cycle_records[ev_ci]["p_sand"]
                            s_ch = (
                                JointTirelessImpaleTracker.STANCE_SAND_ODD
                                if (ev_ci & 1)
                                else JointTirelessImpaleTracker.STANCE_SAND_EVEN
                            )
                            imp_f.start_cast(slot_ss, 1.0, p_secondary=ps_c, record_secondary_stance=s_ch)
                            imp_s.start_cast(slot_ss, 1.0, p_secondary=ps_c, record_secondary_stance=s_ch)

                    in_ll = (phase_mode == "low") or (phase_mode == "causal_ttk" and cum_d >= low_life_dmg_threshold)
                    h0 = hits_lo_0 if in_ll else hits_hi_0
                    hb = hits_lo_b if in_ll else hits_hi_b
                    m_cf = mark_cond_inc_frac_ll if in_ll else mark_cond_inc_frac
                    m_cf_w1 = mark_cond_inc_frac_ws1_ll if in_ll else mark_cond_inc_frac_ws1

                    bm_ev = ev_buff_mults[idx_e]
                    mc_ev = ev_mark_cons[idx_e]
                    p_e = ev_emp_probs[idx_e]
                    cid = ev_cast_ids[idx_e]
                    p_bl = ev_bleed_probs[idx_e]
                    cr_ev = cycle_records[ev_ci]
                    ev_dmg = 0.0
                    ev_dmg_st = 0.0
                    done_slot = -1

                    if ev_k == "wc_strike":
                        done_slot = slot_wc
                        t_e, p_ep = _interp_pair(h0, hb, "wc_st_e", p_bl)
                        t_u, _ = _interp_pair(h0, hb, "wc_st_u", p_bl)
                        m_mark = 1.0 + mc_ev * m_cf
                        u = (p_e * t_e + (1.0 - p_e) * t_u) * cr_ev["wc_burgeon_m"] * bm_ev
                        ev_dmg = m_mark * u
                        ev_dmg_st = ev_dmg
                        if bp.use_malice_impale:
                            pre_p = (p_ep / p_mit_imp) * cr_ev["wc_burgeon_m"] * bm_ev * m_mark
                            ex_f = imp_f.process_hit(slot_wc, 1.0, pre_p, can_push_emp=True)
                            ex_s = imp_s.process_hit(slot_wc, 1.0, pre_p, can_push_emp=True)
                            imp_dmg_f += ex_f
                            imp_dmg_s += ex_s
                            ev_dmg += ex_f
                            ev_dmg_st += ex_s
                        wc_tot += ev_dmg
                    elif ev_k in ("wc_sand_emp", "wc_sand_un"):
                        done_slot = slot_wc
                        t_e, p_ep = _interp_pair(h0, hb, "wc_sn_e", p_bl)
                        t_u, _ = _interp_pair(h0, hb, "wc_sn_u", p_bl)
                        m_mark = ev_v + mc_ev * m_cf
                        u = (p_e * t_e + (1.0 - p_e) * t_u) * cr_ev["wc_burgeon_m"] * bm_ev
                        ev_dmg = m_mark * u
                        ev_dmg_st = ev_dmg
                        if bp.use_malice_impale and ev_v > 1e-9:
                            pre_p = (p_ep / p_mit_imp) * cr_ev["wc_burgeon_m"] * bm_ev * (m_mark / max(1e-9, ev_v))
                            ex_f = imp_f.process_hit(slot_wc, 1.0, pre_p, can_push_emp=True, require_secondary=True)
                            ex_s = imp_s.process_hit(slot_wc, 1.0, pre_p, can_push_emp=False, require_secondary=True)
                            imp_dmg_f += ex_f
                            imp_dmg_s += ex_s
                            ev_dmg += ex_f
                            ev_dmg_st += ex_s
                        wc_tot += ev_dmg
                    elif ev_k == "cyc_hit":
                        done_slot = slot_cyc
                        t_e, p_ep = _interp_pair(h0, hb, "cyc_e", p_bl)
                        t_u, _ = _interp_pair(h0, hb, "cyc_u", p_bl)
                        el_c = max(0.0, ev_t - cr_ev["t_cyc_start"])
                        c_mb = (1.40 if el_c >= t_2m else 1.0) * (
                            1.0 if is_maa_early_real else (1.0 + min(0.40, 0.20 * el_c))
                        )
                        u_tot = (p_e * t_e + (1.0 - p_e) * t_u) * c_mb * bm_ev
                        m_mark = 1.0 + mc_ev * m_cf_w1
                        ev_dmg = m_mark * u_tot
                        ev_dmg_st = ev_dmg
                        if bp.use_malice_impale:
                            pre_p = (p_ep / p_mit_imp) * c_mb * bm_ev * m_mark
                            ex_f = imp_f.process_hit(slot_cyc, 1.0, pre_p, can_push_emp=True)
                            ex_s = imp_s.process_hit(slot_cyc, 1.0, pre_p, can_push_emp=False)
                            imp_dmg_f += ex_f
                            imp_dmg_s += ex_s
                            ev_dmg += ex_f
                            ev_dmg_st += ex_s
                    elif ev_k == "cyc_wave":
                        done_slot = slot_cyc
                        t_e, p_ep = _interp_pair(h0, hb, "bw_e", p_bl)
                        t_u, _ = _interp_pair(h0, hb, "bw_u", p_bl)
                        el_c = max(0.0, ev_t - cr_ev["t_cyc_start"])
                        c_mb = (1.40 if el_c >= t_2m else 1.0) * (
                            1.0 if is_maa_early_real else (1.0 + min(0.40, 0.20 * el_c))
                        )
                        u_tot = (p_e * t_e + (1.0 - p_e) * t_u) * c_mb * bm_ev
                        m_mark = ev_v + mc_ev * m_cf_w1
                        ev_dmg = m_mark * u_tot
                        ev_dmg_st = ev_dmg
                        if bp.use_malice_impale and ev_v > 1e-9:
                            pre_p = (p_ep / p_mit_imp) * c_mb * bm_ev * (m_mark / max(1e-9, ev_v))
                            ex_f = imp_f.process_hit(slot_cyc, 0.65, pre_p, can_push_emp=True, require_secondary=True)
                            ex_s = imp_s.process_hit(slot_cyc, 0.65, pre_p, can_push_emp=False, require_secondary=True)
                            imp_dmg_f += ex_f
                            imp_dmg_s += ex_s
                            ev_dmg += ex_f
                            ev_dmg_st += ex_s
                        sec_tot += ev_dmg
                    elif ev_k == "ss_hit":
                        done_slot = slot_ss
                        t_e, p_ep = _interp_pair(h0, hb, "ss_e", p_bl)
                        t_u, _ = _interp_pair(h0, hb, "ss_u", p_bl)
                        m_mark = 1.0 + mc_ev * m_cf
                        u = (p_e * t_e + (1.0 - p_e) * t_u) * bm_ev
                        ev_dmg = m_mark * u
                        ev_dmg_st = ev_dmg
                        if bp.use_malice_impale:
                            pre_p = (p_ep / p_mit_imp) * bm_ev * m_mark
                            ex_f = imp_f.process_hit(slot_ss, 1.0, pre_p, can_push_emp=True)
                            ex_s = imp_s.process_hit(slot_ss, 1.0, pre_p, can_push_emp=True)
                            imp_dmg_f += ex_f
                            imp_dmg_s += ex_s
                            ev_dmg += ex_f
                            ev_dmg_st += ex_s
                        sec_tot += ev_dmg
                    elif ev_k == "ss_disk":
                        done_slot = slot_ss
                        t_e, p_ep = _interp_pair(h0, hb, "ssd_e", p_bl)
                        t_u, _ = _interp_pair(h0, hb, "ssd_u", p_bl)
                        m_mark = ev_v + mc_ev * m_cf
                        u = (p_e * t_e + (1.0 - p_e) * t_u) * bm_ev
                        ev_dmg = m_mark * u
                        ev_dmg_st = ev_dmg
                        if bp.use_malice_impale and ev_v > 1e-9:
                            pre_p = (p_ep / p_mit_imp) * bm_ev * (m_mark / max(1e-9, ev_v))
                            ex_f = imp_f.process_hit(slot_ss, 1.0, pre_p, can_push_emp=True, require_secondary=True)
                            ex_s = imp_s.process_hit(slot_ss, 1.0, pre_p, can_push_emp=False, require_secondary=True)
                            imp_dmg_f += ex_f
                            imp_dmg_s += ex_s
                            ev_dmg += ex_f
                            ev_dmg_st += ex_s
                        sec_tot += ev_dmg
                    elif ev_k == "bb_hit":
                        done_slot = slot_bb
                        t_e, p_ep = _interp_pair(h0, hb, "bbs_e", p_bl)
                        t_u, _ = _interp_pair(h0, hb, "bbs_u", p_bl)
                        m_mark = ev_v + mc_ev * m_cf
                        u = (p_e * t_e + (1.0 - p_e) * t_u) * bm_ev
                        ev_dmg = m_mark * u
                        ev_dmg_st = ev_dmg
                        if bp.use_malice_impale and ev_v > 1e-9:
                            pre_p = (p_ep / p_mit_imp) * bm_ev * (m_mark / max(1e-9, ev_v))
                            ex_f = imp_f.process_hit(slot_bb, 1.0, pre_p, can_push_emp=True, use_slot_skip=True)
                            ex_s = imp_s.process_hit(slot_bb, 1.0, pre_p, can_push_emp=True, use_slot_skip=True)
                            imp_dmg_f += ex_f
                            imp_dmg_s += ex_s
                            ev_dmg += ex_f
                            ev_dmg_st += ex_s
                        sec_tot += ev_dmg
                    elif ev_k == "bb_expl":
                        done_slot = slot_bb
                        t_e, p_ep = _interp_pair(h0, hb, "bbe_e", p_bl)
                        t_u, _ = _interp_pair(h0, hb, "bbe_u", p_bl)
                        m_mark = ev_v + mc_ev * m_cf
                        u = (p_e * t_e + (1.0 - p_e) * t_u) * bm_ev
                        ev_dmg = m_mark * u
                        ev_dmg_st = ev_dmg
                        if bp.use_malice_impale and ev_v > 1e-9:
                            pre_p = (p_ep / p_mit_imp) * bm_ev * (m_mark / max(1e-9, ev_v))
                            ex_f = imp_f.process_hit(slot_bb, 1.0, pre_p, can_push_emp=True, use_slot_skip=True)
                            ex_s = imp_s.process_hit(slot_bb, 1.0, pre_p, can_push_emp=True, use_slot_skip=True)
                            imp_dmg_f += ex_f
                            imp_dmg_s += ex_s
                            ev_dmg += ex_f
                            ev_dmg_st += ex_s
                        sec_tot += ev_dmg
                    elif ev_k == "sb_hit":
                        done_slot = slot_sb
                        t_e, p_ep = _interp_pair(h0, hb, "sb_e", p_bl)
                        t_u, _ = _interp_pair(h0, hb, "sb_u", p_bl)
                        m_mark = 1.0 + mc_ev * m_cf
                        u = (p_e * t_e + (1.0 - p_e) * t_u) * bm_ev
                        ev_dmg = m_mark * u
                        ev_dmg_st = ev_dmg
                        if bp.use_malice_impale:
                            pre_p = (p_ep / p_mit_imp) * bm_ev * m_mark
                            ex_f = imp_f.process_hit(slot_sb, 1.0, pre_p, can_push_emp=True)
                            ex_s = imp_s.process_hit(slot_sb, 1.0, pre_p, can_push_emp=True)
                            imp_dmg_f += ex_f
                            imp_dmg_s += ex_s
                            ev_dmg += ex_f
                            ev_dmg_st += ex_s
                        sb_tot += ev_dmg
                        sec_tot += ev_dmg
                    elif ev_k == "fangs_weave":
                        f0 = float(h0["fangs"])
                        f1 = float(hb["fangs"])
                        f_h = f0 + p_bl * (f1 - f0) if p_bl > 1e-12 else f0
                        ev_dmg = ev_v * f_h * bm_ev
                        ev_dmg_st = ev_dmg

                    if bp.use_malice_impale and done_slot >= 0 and cid >= 0 and last_idx_for_cid.get(cid) == idx_e:
                        clr_st: int | None = None
                        if done_slot == slot_cyc:
                            clr_st = JointTirelessImpaleTracker.STANCE_BLOOD
                        elif done_slot == slot_wc:
                            clr_st = (
                                JointTirelessImpaleTracker.STANCE_SAND_ODD
                                if (ev_ci & 1)
                                else JointTirelessImpaleTracker.STANCE_SAND_EVEN
                            )
                        imp_f.finish_cast(done_slot, clear_stance=clr_st)
                        imp_s.finish_cast(done_slot, clear_stance=clr_st)

                    cum_d += ev_dmg
                    cum_ds += ev_dmg_st
                    if ttk_v < 0.0 and cum_d >= boss_eff_hp:
                        ttk_v = ev_t

                in_ll_end = (phase_mode == "low") or (phase_mode == "causal_ttk" and cum_d >= low_life_dmg_threshold)
                c_dps_end = cont_dps_lo if in_ll_end else cont_dps_hi
                if c_dps_end > 0.0 and tot_sched_t > t_prev:
                    seg_c = c_dps_end * (tot_sched_t - t_prev)
                    if ttk_v < 0.0 and cum_d + seg_c >= boss_eff_hp:
                        ttk_v = t_prev + (boss_eff_hp - cum_d) / c_dps_end
                    cum_d += seg_c
                    cum_ds += seg_c
                if not mid_rec:
                    cum_d_mid = 0.5 * cum_d
                    cum_ds_mid = 0.5 * cum_ds
                if bp.use_malice_impale:
                    assert abs(sum(imp_f.states.values()) - 1.0) < 1e-6, (
                        f"Joint Impale probability drift: {sum(imp_f.states.values())}"
                    )
                tail_d = max(1.0, (cum_d - cum_d_mid) / max(0.01, tot_sched_t - t_mid_s))
                tail_ds = max(1.0, (cum_ds - cum_ds_mid) / max(0.01, tot_sched_t - t_mid_s))
                return {
                    "imp_f": imp_f,
                    "imp_s": imp_s,
                    "imp_dmg_f": imp_dmg_f,
                    "imp_dmg_s": imp_dmg_s,
                    "cum_d": cum_d,
                    "cum_ds": cum_ds,
                    "tail_d": tail_d,
                    "tail_ds": tail_ds,
                    "ttk_v": ttk_v,
                    "wc_tot": wc_tot,
                    "sec_tot": sec_tot,
                    "sb_tot": sb_tot,
                }

            pass_hi = _run_event_pass("high")
            if has_low_life_mods:
                pass_lo = _run_event_pass("low")
                pass_ttk = _run_event_pass("causal_ttk")
            else:
                pass_lo = pass_hi
                pass_ttk = pass_hi

            tail_dps_hi = pass_hi["tail_d"]
            tail_dps_lo = pass_lo["tail_d"]
            tail_dps_strike_hi = pass_hi["tail_ds"]
            tail_dps_strike_lo = pass_lo["tail_ds"]
            # Exact harmonic-mean steady-state DPS over fightable HP bar [bp_res_div -> 0%]
            tail_dps_raw = 1.0 / (high_life_hp_share / tail_dps_hi + low_life_hp_share / tail_dps_lo)
            tail_dps_strike_raw = 1.0 / (
                high_life_hp_share / tail_dps_strike_hi + low_life_hp_share / tail_dps_strike_lo
            )
            low_life_time_uptime = (low_life_hp_share / tail_dps_lo) / (
                high_life_hp_share / tail_dps_hi + low_life_hp_share / tail_dps_lo
            )

            ttk_s = pass_ttk["ttk_v"]
            if ttk_s < 0.0:
                if pass_ttk["cum_d"] < low_life_dmg_threshold:
                    ttk_s = (
                        tot_sched_t
                        + (low_life_dmg_threshold - pass_ttk["cum_d"]) / tail_dps_hi
                        + (boss_eff_hp - low_life_dmg_threshold) / tail_dps_lo
                    )
                else:
                    ttk_s = tot_sched_t + (boss_eff_hp - pass_ttk["cum_d"]) / tail_dps_lo

            imp_q_full = pass_ttk["imp_f"]
            imp_dmg_full = pass_ttk["imp_dmg_f"]
            imp_dmg_strike = pass_ttk["imp_dmg_s"]
            cum_dmg = pass_ttk["cum_d"]
            cum_dmg_strike = pass_ttk["cum_ds"]
            wc_tot_all = pass_ttk["wc_tot"]
            sec_tot_all = pass_ttk["sec_tot"]
            t_mid_sched = 0.5 * tot_sched_t

            steady_state_dps = tail_dps_raw / bp_res_div
            steady_state_dps_strike = tail_dps_strike_raw / bp_res_div
            raw_trace_dps = (cum_dmg / max(0.01, tot_sched_t)) / bp_res_div
            total_dps = boss_eff_hp / max(0.01, ttk_s)
            eff_dps_32m = 32_000_000.0 / max(0.01, ttk_s)
            if use_war_banner:
                wb_wins = tr["wb_windows"]
                if ttk_s <= tot_sched_t:
                    used_wb_uptime = min(
                        1.0, sum(max(0.0, min(we, ttk_s) - ws) for (ws, we) in wb_wins) / max(0.01, ttk_s)
                    )
                else:
                    wb_act_base = sum(max(0.0, min(we, tot_sched_t) - ws) for (ws, we) in wb_wins)
                    wb_tail = sum(max(0.0, min(we, tot_sched_t) - max(ws, t_mid_sched)) for (ws, we) in wb_wins)
                    wb_tail_rate = wb_tail / max(0.01, tot_sched_t - t_mid_sched)
                    used_wb_uptime = min(1.0, (wb_act_base + (ttk_s - tot_sched_t) * wb_tail_rate) / max(0.01, ttk_s))
            else:
                used_wb_uptime = 0.0

            icry_casts_cnt = tr["icry_casts"]
            smark_casts_cnt = tr["smark_casts"]
            sb_casts_cnt = tr["sb_casts"]
            first_sb_t = tr["first_sb_t"]
            avg_sb_dur_s = tr["avg_sb_dur_s"]
            cons_by_kind = tr["cons_by_kind"]
            tot_mark_cons = tr["tot_mark_cons"]
            p_blood_sum = sum(tr["p_blood_out"])
            p_sand_sum = sum(tr["p_sand_out"])
            p_blood_zero_sum = sum(tr_zero["p_blood_out"])
            p_sand_zero_sum = sum(tr_zero["p_sand_out"])

            bm_berserk_add = berserk_drain_s if has_blood_magic else 0.0
            disc_evt_cost_tot = sum(
                ev_v
                for _, ev_k, ev_v, _, _ in all_events
                if ev_k in ("cost_bb", "cyc_hit", "ss_hit", "cost_icry", "cost_smark", "cost_wc", "cost_sb")
            )
            cost_per_s = disc_evt_cost_tot / max(0.01, tot_sched_t) + ee_mana_s + bm_berserk_add
            return {
                "raw_dps": round(total_dps),
                "eff_dps_32m": round(eff_dps_32m),
                "steady_state_dps": round(steady_state_dps),
                "steady_state_dps_high_life": round(tail_dps_hi / bp_res_div),
                "steady_state_dps_low_life": round(tail_dps_lo / bp_res_div),
                "steady_state_dps_strike_only_impale": round(steady_state_dps_strike),
                "raw_trace_dps": round(raw_trace_dps),
                "ttk_s": round(ttk_s, 2),
                "icry_cd_s": round(icry_cd, 3),
                "impale_diag": {
                    "stored": round(imp_q_full.stored_total, 2),
                    "extracted": round(imp_q_full.extracted_total, 2),
                    "peak_stacks": round(imp_q_full.peak_stacks, 2),
                    "unextracted_end": round(imp_q_full.total_weight(), 2),
                    "impale_dps_share_pct": round(100.0 * imp_dmg_full / max(1.0, cum_dmg), 1),
                    "strike_only_impale_dps_share_pct": round(100.0 * imp_dmg_strike / max(1.0, cum_dmg_strike), 1),
                    "joint_max_states": imp_q_full.max_state_count,
                    "tail_merged_mass_max_step": round(imp_q_full.tail_merged_mass_max_step, 6),
                    "tail_merged_mass": round(imp_q_full.tail_merged_mass_max_step, 6),
                    "tail_merge_steps": imp_q_full.tail_merge_steps,
                },
                "emp_diag": {
                    "has_tireless": has_tireless,
                    "tireless_p_keep": p_tireless_keep,
                    **emp_avgs,
                    "sb_one_unemp_tot": round(sb_one_tot, 2),
                    "sb_one_emp_tot": round(sb_one_emp_tot, 2),
                    "sb_one_unemp_phys": round(sb_one_phys, 2),
                    "sb_one_emp_phys": round(sb_one_emp_phys, 2),
                },
                "avg_rage": round(avg_rg_full, 2),
                "wc_dps_share": round(
                    (wc_tot_all / max(0.01, tot_sched_t)) / max(1.0, cum_dmg / max(0.01, tot_sched_t)) * 100, 1
                ),
                "secondary_dps": round(seething_dps_hi + ee_dps + sec_tot_all / max(0.01, tot_sched_t)),
                "cost_per_s": round(cost_per_s, 1),
                "_low_life_time_uptime": low_life_time_uptime,
                "_bleed_uptime_boss": bleed_uptime_boss,
                "_bleed_uptime_boss_steady": bleed_uptime_boss_steady,
                "_impale_joint_max_states": imp_q_full.max_state_count,
                "_impale_tail_merged_mass_max_step": imp_q_full.tail_merged_mass_max_step,
                "_impale_tail_merged_mass": imp_q_full.tail_merged_mass_max_step,
                "_all_events": all_events,
                "_ev_buff_mults": ev_buff_mults,
                "_ev_emp_probs": ev_emp_probs,
                "_max_emp_charges": max_emp_charges,
                "_p_tireless_keep": p_tireless_keep,
                "_cycle_records": cycle_records,
                "_tot_sched_t": tot_sched_t,
                "_tr_worst_bb": tr_worst_bb,
                "_wc_cost": wc_cost,
                "_icry_full_cost": icry_full_cost,
                "_smark_cost": smark_full_cost,
                "_icry_casts": icry_casts_cnt,
                "_smark_casts": smark_casts_cnt,
                "_p_blood_avg": round(p_blood_sum / N_DISC_CYCLES, 3),
                "_p_sand_avg": round(p_sand_sum / N_DISC_CYCLES, 3),
                "_zero_entry_p_blood_avg": round(p_blood_zero_sum / N_DISC_CYCLES, 3),
                "_zero_entry_p_sand_avg": round(p_sand_zero_sum / N_DISC_CYCLES, 3),
                "_sb_mark_stolen": round(cons_by_kind["sb_hit"], 2),
                "_wc_mark_landed": round(cons_by_kind["wc_strike_emp"] + cons_by_kind["wc_strike_un"], 2),
                "_tot_mark_consumed": round(tot_mark_cons, 2),
                "_sb_casts": sb_casts_cnt,
                "_first_sb_t": round(first_sb_t, 3),
                "_avg_sb_dur_s": round(avg_sb_dur_s, 2),
                "_wb_uptime_steady": round(wb_steady_ev, 3),
                "_wb_uptime_ttk": round(used_wb_uptime, 3),
                "_fp_residual": fp_residual,
                "_wc_st_emp": (st_te, st_pe),
                "_wc_st_un": (st_tu, st_pu),
                "_wc_sn_emp": (snt_te, snt_pe),
                "_wc_sn_un": (snt_tu, snt_pu),
                "_wc_st_emp_noheft": (st_te_noheft, st_pe_noheft),
                "_wc_st_un_noheft": (st_tu_noheft, st_pu_noheft),
                "_wc_sn_emp_noheft": (snt_te_noheft, snt_pe_noheft),
                "_wc_sn_un_noheft": (snt_tu_noheft, snt_pu_noheft),
                "_cyc_one": (cyc_one_tot, cyc_one_phys),
                "_cyc_one_emp": (cyc_one_emp_tot, cyc_one_emp_phys),
                "_bw_one": (bw_hit_tot, bw_hit_phys),
                "_bw_one_emp": (bw_hit_emp_tot, bw_hit_emp_phys),
                "_ss_one": (ss_one_tot, ss_one_phys),
                "_ss_one_emp": (ss_one_emp_tot, ss_one_emp_phys),
                "_ss_disk_one": (ss_disk_tot, ss_disk_phys),
                "_ss_disk_one_emp": (ss_disk_emp_tot, ss_disk_emp_phys),
                "_bb_strike_one": (bb_strike_tot, bb_strike_phys),
                "_bb_strike_one_emp": (bb_strike_emp_tot, bb_strike_emp_phys),
                "_bb_expl_one": (bb_expl_tot, bb_expl_phys),
                "_bb_expl_one_emp": (bb_expl_emp_tot, bb_expl_emp_phys),
                "_sb_one": (sb_one_tot, sb_one_phys),
                "_sb_one_emp": (sb_one_emp_tot, sb_one_emp_phys),
            }
        else:
            smark_cd_dw = 6.0 / (1.0 + 0.40 + (tst["inc_cdr"] + asc_small["inc_cdr"]) / 100.0)
            sm_cost_s = (sm_base_mana * 1.30 * cost_inc_m / cost_eff_div) / smark_cd_dw
            # Pure Dual-Wield Cyclone (Gladiator's Prowess every 6s -> BOTH Blood Waves + Sand Disks + 20s Sandblast!)
            # Exact integrated Burgeon II over 6.0s continuous channel: (2.0*0.20 + 4.0*0.40)/6.0 = 0.3333 -> 1.3333x!
            cyc_6s_burgeon = 1.0 + (2.0 * 0.20 + 4.0 * 0.40) / 6.0
            cyc_sup_more = (
                (1.40 * cyc_6s_burgeon * 1.30 * wb_more * rage_more * amazon_ow_avg)
                if not has_blood_magic
                else (1.30 * 1.40 * cyc_6s_burgeon * 1.30 * 1.25 * wb_more * rage_more * amazon_ow_avg)
            )
            dw_hit_mult = 1.30  # 2 weapons * 0.65 DW AS
            cyc_hits_s = agg["weapon_aps"] * 3.30 * dw_hit_mult * eff_as_cyc
            is_ice_c = bp.invoker_blizzard

            cyc_cost_m = (
                (1.30 * 1.20 * 1.20 * 1.00 * 0.60) if not has_blood_magic else (1.20 * 1.20 * 1.20 * 1.00 * 1.00)
            )
            cyc_cost_s = (
                CYC_FULL[cyc_lv]["mana"]
                * cyc_cost_m
                * agg["weapon_aps"]
                * 0.65
                * eff_as_cyc
                * cost_inc_m
                / cost_eff_div
            )
            per_hit_cost = cyc_cost_s / max(1.0, cyc_hits_s)
            added_bp = (
                per_hit_cost * (gg.get("blood_price_pct", 0.0) + bp.karui_phys_pct) / 100.0 if has_blood_magic else 0.0
            )

            cyc_up = 6.0 / 6.55
            # Real rolling-duration Bleed uptime for Pure Cyclone (Blood Waves + explicit bleed_chance on Phys hits)
            if can_bleed_phys and bleed_dur_s > 1e-9:
                lam_bw = (
                    cyc_up * (eff_as_cyc / 0.62) * 0.65 * hit_chance
                    if bp.stance_mode in ("blood_sand_dw", "sand_wc_blood_cyc")
                    else 0.0
                )
                lam_spin = cyc_up * cyc_hits_s * hit_chance * bleed_chance_frac_ws2
                lam_tot = lam_bw + lam_spin
                cyc_bleed_up = (1.0 - math.exp(-lam_tot * bleed_dur_s)) if lam_tot > 1e-12 else 0.0
            else:
                cyc_bleed_up = 0.0

            sb_cost_s = 0.0
            sb_eff_up = 0.0
            if bp.use_sandblast:
                sb_raw_up, sb_cycle_s = sim_glory_uptime(est_hits_s, 20.0)
                sb_eff_up = sb_raw_up * 0.75
                sb_cost_m = 1.30 * 1.20 * 1.20
                sb_cost_s = (SANDBLAST_TBL[sb_lv]["mana"] * sb_cost_m * cost_inc_m / cost_eff_div) / sb_cycle_s

            def _eval_pure_cyc_phase(enemy_low_life: bool) -> tuple[float, float, float]:
                sp_d = (
                    cyc_up
                    * cyc_hits_s
                    * eval_damage_hit(
                        CYC_FULL[cyc_lv]["cyc_pct"],
                        cyc_sup_more,
                        boss_pdr,
                        boss_ele,
                        use_rakiata=False,
                        is_empowered=False,
                        is_ice_cyc=is_ice_c,
                        added_bp_phys=added_bp,
                        is_boss=True,
                        enemy_low_life=enemy_low_life,
                        enemy_bleeding_frac=cyc_bleed_up,
                    )
                )
                wv_d = (
                    cyc_up
                    * (eff_as_cyc / 0.62)
                    * 0.65
                    * eval_damage_hit(
                        CYC_FULL[cyc_lv]["blood_pct"],
                        cyc_sup_more,
                        boss_pdr,
                        boss_ele,
                        use_rakiata=False,
                        is_empowered=False,
                        is_ice_cyc=is_ice_c,
                        added_bp_phys=added_bp,
                        is_boss=True,
                        enemy_low_life=enemy_low_life,
                        enemy_bleeding_frac=cyc_bleed_up,
                    )
                )
                dk_d = (
                    cyc_up
                    * (1.0 / 0.33)
                    * (8.0 * 0.20)
                    * eval_damage_hit(
                        CYC_FULL[cyc_lv]["sand_pct"],
                        cyc_sup_more,
                        boss_pdr,
                        boss_ele,
                        use_rakiata=False,
                        is_empowered=False,
                        is_ice_cyc=is_ice_c,
                        added_bp_phys=added_bp,
                        is_boss=True,
                        enemy_low_life=enemy_low_life,
                        enemy_bleeding_frac=cyc_bleed_up,
                    )
                )
                sb_d = 0.0
                if bp.use_sandblast:
                    sb_d = (
                        sb_eff_up
                        * (1.0 / 0.15)
                        * eval_damage_hit(
                            SANDBLAST_TBL[sb_lv]["disk_pct"],
                            (1.0 + 0.30 * max(0.0, min(1.0, (3.5 - bp.cc2_dist_m) / 2.5)))
                            * wb_more
                            * rage_more
                            * amazon_ow_avg,
                            boss_pdr,
                            boss_ele,
                            use_rakiata=False,
                            is_empowered=False,
                            is_ice_cyc=False,
                            is_boss=True,
                            enemy_low_life=enemy_low_life,
                            enemy_bleeding_frac=cyc_bleed_up,
                        )
                    )
                ee_d, ee_m = calc_ee_dps(
                    boss_ele,
                    is_boss=True,
                    enemy_low_life=enemy_low_life,
                    enemy_bleeding_frac=cyc_bleed_up,
                )
                return sp_d + wv_d + dk_d + sb_d + ee_d, wv_d + dk_d + sb_d + ee_d, ee_m

            dps_hi_c, sec_hi_c, ee_mana_s = _eval_pure_cyc_phase(False)
            if has_low_life_mods:
                dps_lo_c, sec_lo_c, _ = _eval_pure_cyc_phase(True)
                total_dps = 1.0 / (high_life_hp_share / max(1.0, dps_hi_c) + low_life_hp_share / max(1.0, dps_lo_c))
                ll_time_c = (low_life_hp_share / max(1.0, dps_lo_c)) / (
                    high_life_hp_share / max(1.0, dps_hi_c) + low_life_hp_share / max(1.0, dps_lo_c)
                )
                sec_dps_c = (1.0 - ll_time_c) * sec_hi_c + ll_time_c * sec_lo_c
            else:
                dps_lo_c = dps_hi_c
                total_dps = dps_hi_c
                ll_time_c = low_life_hp_share
                sec_dps_c = sec_hi_c

            gp_eff_lv = 20 + melee_plus + gp_prism
            if has_jewel_engine_inputs and gp_eff_lv not in GLADIATORS_PROWESS_MANA:
                raise ValueError(f"{bp.key} ({tier}): Gladiator's Prowess level {gp_eff_lv} outside PoE2DB skill table")
            gp_eff_lv = min(40, gp_eff_lv)
            gp_cost_s = (
                GLADIATORS_PROWESS_MANA[gp_eff_lv] * 1.30 * cost_inc_m / cost_eff_div
            ) / 6.55  # Exact effective-level Gladiator's Prowess cost!
            bm_berserk_add = berserk_drain_s if has_blood_magic else 0.0
            ttk_s = boss_eff_hp / max(1.0, total_dps)
            eff_dps_32m = 32_000_000.0 / max(0.01, ttk_s)
            return {
                "raw_dps": round(total_dps),
                "eff_dps_32m": round(eff_dps_32m),
                "ttk_s": round(ttk_s, 2),
                "wc_dps_share": 0.0,
                "secondary_dps": round(sec_dps_c),
                "cost_per_s": round(
                    cyc_cost_s * cyc_up + gp_cost_s + sm_cost_s + sb_cost_s + ee_mana_s + bm_berserk_add, 1
                ),
                "_low_life_time_uptime": ll_time_c,
                "_bleed_uptime_boss": cyc_bleed_up,
                "_bleed_uptime_boss_steady": cyc_bleed_up,
                "_impale_joint_max_states": 0,
            }

    std_res = eval_profile(0.12, 0.50, 0.30)
    exp_res = eval_profile(0.20, 0.75, 0.50)

    # Clear Cyclone DPS (unbuffed 6.0s Blood-Enhanced map clear loop: 0% War Banner AS & Damage; includes exact Bloodied Blade / GP refresh pause,
    # exact 6.0s integrated Momentum [2m threshold] & Burgeon II [+20%/s up to 40%], continuous-loop Rage + Rage III +10% AS below max Rage,
    # exact Heft endpoints & Blood Price Added Phys vs map trash 8% PDR / 0% Ele Res!)
    # Dynamic Clear Context (NEVER leaked into Set II single-target Boss!):
    #   - Adrenaline Rush (17340) / Killed Recently (4.0s window, Keywords.txt:570): active on Set I Clear derived from kill cadence
    #     across standard 6.0m map pack spacing; strictly 0.0% on Set II single-target Pinnacle Boss!
    #   - Finality / Dispatch Foes (Low Life <=35%) & Bloodletting (vs Bleeding): strictly 0.0% on 1-shot map trash!
    clr_kr_st = tst_ws1 if ws1_nodes else tst
    clear_pack_spacing_m = 6.0
    clear_kill_cadence_s = clear_pack_spacing_m / max(0.5, cyc_spin_mps)
    killed_recently_clear_uptime = min(1.0, 4.0 / max(1e-6, clear_kill_cadence_s))
    clr_killed_as_add = clr_kr_st["killed_recently_as"] * killed_recently_clear_uptime
    clr_killed_ms_add = clr_kr_st["killed_recently_ms"] * killed_recently_clear_uptime
    clr_killed_dmg_add = clr_kr_st["killed_recently_dmg"] * killed_recently_clear_uptime
    clr_killed_aoe_add = clr_kr_st["killed_recently_aoe"] * killed_recently_clear_uptime
    clear_walk_ms = ((1.0 + (walk_ms_raw + clr_killed_ms_add) / 100.0) * fc_ms_m - 1.0) * 100.0
    clear_cyc_ms = ((1.0 + clear_walk_ms / 100.0) * (1.0 - cyc_pen / 100.0) - 1.0) * 100.0
    clear_cyc_spin_mps = max(0.5, 3.8 * (1.0 + clear_cyc_ms / 100.0))
    clear_cyc_radius_m = round(2.2 * math.sqrt((1.0 + (cyc_inc_aoe + clr_killed_aoe_add) / 100.0) * cyc_more_aoe), 2)

    is_ice_clr = bp.invoker_blizzard
    clr_eff_as_s2 = max(0.5, 1.0 + (tot_inc_as_clear + clr_killed_as_add + 20.0) / 100.0)
    clr_refresh_t = (
        0.55
        if bp.archetype == "cyclone"
        else (1.0 / max(0.25, agg["weapon_aps"] * 0.90 * clr_eff_as_s2) if bp.stance_mode != "ice_sand_wc" else 0.0)
    )
    clr_cyc_up = 6.0 / (6.0 + clr_refresh_t)
    clr_avg_rage, clr_rage_below = sim_time_avg_rage(30.0, 6.0, 6.0 + clr_refresh_t, pure_cyc=True)
    clr_rage_more = 1.0 + (clr_avg_rage * rage_eff) / 100.0
    clr_cyc_as_src = tot_inc_as_ws1_clear if use_ws1_ruin else tot_inc_as_clear
    clr_eff_as_cyc = max(
        0.5,
        1.0
        + (
            clr_cyc_as_src
            + clr_killed_as_add
            + ((10.0 * clr_rage_below) if has_rage3 else 0.0)
            + (-10.0 if bp.archetype == "cyclone" else 0.0)
        )
        / 100.0,
    )
    clr_hits_s = agg["weapon_aps"] * 3.30 * (1.30 if is_dw else 1.0) * clr_eff_as_cyc
    clr_cyc_has_heft = has_blood_magic and (bp.archetype == "worldcutter") and (not bp.use_seething_metal)
    clr_cyc_cost_m = (
        (1.30 * 1.20 * 0.60 * 1.00)
        if is_maa_early_real
        else (
            (1.30 * 1.20 * 1.20 * 0.60 * (1.00 if use_berserk else 1.20))
            if not has_blood_magic
            else (1.30 * 1.20 * 1.20 * 1.00 * (1.00 if bp.use_seething_metal else 1.20))
        )
    )
    clr_cyc_cost_s = (
        CYC_FULL[cyc_lv]["mana"]
        * clr_cyc_cost_m
        * agg["weapon_aps"]
        * (0.65 if is_dw else 1.0)
        * clr_eff_as_cyc
        * cost_inc_m_ws1
        / cost_eff_div_ws1
    )
    clr_per_hit_cost = clr_cyc_cost_s / max(1.0, clr_hits_s)
    clr_added_bp = (
        clr_per_hit_cost * (gg.get("blood_price_pct", 0.0) + bp.karui_phys_pct) / 100.0 if has_blood_magic else 0.0
    )
    if clr_cyc_has_heft:
        clr_added_for_eval = (
            0.5 * ((comb_p_min + clr_added_bp) + (comb_p_max + clr_added_bp) * 1.30) - base_p_hit_unlucky
        )
    else:
        clr_added_for_eval = clr_added_bp
    t_2m_clr = min(6.0, 2.0 / clear_cyc_spin_mps)
    clr_mom_6s = (t_2m_clr * 1.0 + (6.0 - t_2m_clr) * 1.40) / 6.0
    if is_maa_early_real:
        clr_mom_burg_6s = clr_mom_6s  # Early 4-sup Cyclone (no Burgeon II yet!)
    else:
        # Exact piecewise closed-form joint integral of Momentum(t) * BurgeonII(t) over t in [0, 6.0]:
        #   Momentum(t) = 1.0 for t < t_2m_clr else 1.40; BurgeonII(t) = 1.0 + 0.20*min(t, 2.0)
        def _int_burg(a: float, b: float) -> float:
            if b <= a:
                return 0.0
            lo1, hi1 = a, min(b, 2.0)
            p1 = ((hi1 - lo1) + 0.10 * (hi1 * hi1 - lo1 * lo1)) if hi1 > lo1 else 0.0
            lo2, hi2 = max(a, 2.0), b
            p2 = (1.40 * (hi2 - lo2)) if hi2 > lo2 else 0.0
            return p1 + p2

        clr_mom_burg_6s = (1.0 * _int_burg(0.0, t_2m_clr) + 1.40 * _int_burg(t_2m_clr, 6.0)) / 6.0
    if bp.archetype == "cyclone":
        clr_sup_more = (clr_mom_burg_6s * 1.30) if not has_blood_magic else (1.30 * clr_mom_burg_6s * 1.30)
    elif is_maa_early_real:
        clr_sup_more = clr_mom_burg_6s  # Early 4-sup Cyclone (MagArea2 + Momentum + Eff2 + Rage3; no Burgeon II yet!)
    else:
        clr_sup_more = clr_mom_burg_6s * (1.00 if (has_blood_magic or use_berserk) else 1.12)
    clr_more = clr_sup_more * clr_rage_more
    clr_spin = (
        clr_cyc_up
        * clr_hits_s
        * eval_damage_hit(
            CYC_FULL[cyc_lv]["cyc_pct"],
            clr_more,
            0.08,
            0.0,
            False,
            False,
            is_ice_clr,
            added_bp_phys=clr_added_for_eval,
            is_boss=False,
            use_ws1=use_ws1_ruin,
            clear_killed_dmg_add=clr_killed_dmg_add,
        )
    )
    clr_waves = (
        clr_cyc_up
        * (clr_eff_as_cyc / 0.62)
        * eval_damage_hit(
            CYC_FULL[cyc_lv]["blood_pct"],
            clr_more,
            0.08,
            0.0,
            False,
            False,
            is_ice_clr,
            added_bp_phys=clr_added_for_eval,
            is_boss=False,
            use_ws1=use_ws1_ruin,
            clear_killed_dmg_add=clr_killed_dmg_add,
        )
        if bp.stance_mode != "ice_sand_wc"
        else 0.0
    )
    clr_ee, _ = calc_ee_dps(0.0, is_boss=False, clear_killed_dmg_add=clr_killed_dmg_add)
    clear_dps = clr_spin + clr_waves + clr_ee

    # Shared exact expiry-split 48-cycle resource simulator replaying the EXACT SAME discrete event list & empowerment probabilities from eval_profile!
    inst_leech_frac = min(1.0, max(0.0, jwl_extra.get("instant_leech_pct", 0.0) / 100.0))

    def _run_wc_resource_sim(
        prof_res: dict,
        pool_max: float,
        reg_ws1_s: float,
        reg_ws2_s: float,
        drain_s: float,
        leech_pct_val: float,
        leech_inc_mult: float,
    ) -> dict:
        return run_wc_resource_sim(
            prof_res,
            pool_max,
            reg_ws1_s,
            reg_ws2_s,
            drain_s,
            leech_pct_val,
            leech_inc_mult,
            use_ws1_ruin=use_ws1_ruin,
            is_maa_early_real=is_maa_early_real,
            cyc_spin_mps=cyc_spin_mps,
            instant_leech_frac=inst_leech_frac,
        )

    # Sustain Audit — Exact PoE2 1.0 Expiry-Split Single-Instance Leech (Keywords.txt:412-422) & Zero-Flask Early Mana Audit!
    # Hale Heart (15374: 15% increased Life Recovery rate) multiplies ALL Life Recovery-over-time streams (Regen, Leech, Flasks, Recoup),
    # and NEVER applies to Mana Regen or Mana Leech!
    life_rec_rate_m_ws2 = 1.0 + (tst["inc_life_recovery_rate"] + gg.get("inc_life_recovery_rate", 0.0)) / 100.0
    life_rec_rate_m_ws1 = (
        1.0
        + (
            (tst_ws1["inc_life_recovery_rate"] if use_ws1_ruin else tst["inc_life_recovery_rate"])
            + gg.get("inc_life_recovery_rate", 0.0)
        )
        / 100.0
    )
    life_flask_rec_rate_m = (1.0 + tst["inc_flask_life_recovery_rate"] / 100.0) * life_rec_rate_m_ws2
    sustain_detail: dict[str, float] = {}
    if has_blood_magic:
        flat_reg_gear = gg.get("life_regen_flat", 0.0)
        regen_pct_ws2 = (2.0 if use_vitality else 0.0) + tst["life_regen_pct"]
        regen_pct_ws1 = (2.0 if use_vitality else 0.0) + (
            tst_ws1["life_regen_pct"] if use_ws1_ruin else tst["life_regen_pct"]
        )
        reg_s_ws2 = (
            max_life * (regen_pct_ws2 / 100.0) * (1.0 + tst["inc_life_regen_rate"] / 100.0) + flat_reg_gear
        ) * life_rec_rate_m_ws2
        reg_s_ws1 = (
            max_life
            * (regen_pct_ws1 / 100.0)
            * (1.0 + (tst_ws1["inc_life_regen_rate"] if use_ws1_ruin else tst["inc_life_regen_rate"]) / 100.0)
            + flat_reg_gear
        ) * life_rec_rate_m_ws1
        # Minor 7 fix: no silent 12.0 leech fallback (must come from gear!)
        leech_pct = gg.get("phys_life_leech", 0.0) + (5.0 if bp.vaal_fire_leech else 0.0)
        leech_inc_m = (
            1.0 + (tst["inc_life_leeched"] + asc_small["inc_life_leeched"] + gg.get("inc_life_leeched", 0.0)) / 100.0
        ) * life_rec_rate_m_ws2

        if bp.archetype == "worldcutter" and "_all_events" in exp_res:
            rs = _run_wc_resource_sim(exp_res, max_life, reg_s_ws1, reg_s_ws2, berserk_drain_s, leech_pct, leech_inc_m)
            rs_std = _run_wc_resource_sim(
                std_res, max_life, reg_s_ws1, reg_s_ws2, berserk_drain_s, leech_pct, leech_inc_m
            )
            recovery_s = rs["avg_regen_s"] + rs["peak_inst_leech_s"]
            life_recovery_s = rs["avg_eff_regen_s"] + rs["avg_eff_leech_s"]
            exp_res["cost_per_s"] = rs["realized_cost_s"]
            std_res["cost_per_s"] = rs_std["realized_cost_s"]
            sustain_detail = {
                "min_life_pct": rs["min_pct"],
                "std_min_life_pct": rs_std["min_pct"],
                "end_life_pct": rs["end_pct"],
                "std_end_life_pct": rs_std["end_pct"],
                "avg_regen_s": rs["avg_regen_s"],
                "avg_eff_leech_s": rs["avg_eff_leech_s"],
                "peak_instance_leech_s": rs["peak_inst_leech_s"],
                "life_recovery_rate_mult": round(life_rec_rate_m_ws2, 4),
                "realized_cost_s": rs["realized_cost_s"],
                "icry_casts_48cyc": rs["icry_casts"],
                "smark_casts_48cyc": rs["smark_casts"],
                "p_blood_avg_0deflect": rs["p_blood_avg"],
                "p_sand_avg_0deflect": rs["p_sand_avg"],
                "zero_entry_p_blood_avg": rs["zero_entry_p_blood_avg"],
                "zero_entry_p_sand_avg": rs["zero_entry_p_sand_avg"],
                "sb_mark_consumed_48cyc": rs["sb_mark_stolen"],
                "wc_mark_landed_48cyc": rs["wc_mark_landed"],
                "tot_mark_consumed_48cyc": rs["tot_mark_consumed"],
                "first_sb_t": rs["first_sb_t"],
                "sb_casts": rs["sb_casts"],
                "avg_sb_dur_s": rs["avg_sb_dur_s"],
                "wb_uptime_steady": rs["wb_uptime_steady"],
                "wb_uptime_ttk": rs["wb_uptime_ttk"],
                "fp_residual": rs["fp_residual"],
                "sandstorm_ticks": 8,
                "sandblast_tick_s": 0.15,
                "sustain_ok": (
                    rs["min_pct"] >= 60.0
                    and rs["end_pct"] >= 85.0
                    and rs["oom_events"] == 0
                    and rs_std["min_pct"] >= 60.0
                    and rs_std["end_pct"] >= 85.0
                    and rs_std["oom_events"] == 0
                ),
            }
        else:
            recovery_s = reg_s_ws2 + 40000.0 * (leech_pct / 100.0) * leech_inc_m * 0.10
            life_recovery_s = recovery_s
        sustain_type = (
            "Blood Magic (48-cycle unified discrete 1.0 leech, incl. Berserk drain)"
            if use_berserk
            else "Blood Magic (48-cycle unified discrete 1.0 leech)"
        )
    else:
        max_mana = raw_max_mana
        mom_rec_m = 0.50 if "Mind Over Matter" in active_keystones else 1.0
        base_m_regen = (
            0.04
            * max_mana
            * max(0.1, 1.0 + (tst["mana_regen_pct"] + gg.get("mana_regen_pct", 0.0)) / 100.0)
            * mom_rec_m
        )
        m_leech_pct = gg.get("phys_mana_leech", 0.0)
        m_leech_inc_m = (1.0 + jwl_extra.get("inc_mana_leeched", 0.0) / 100.0) * mom_rec_m
        if is_maa_early_real:
            rs_m = _run_wc_resource_sim(exp_res, max_mana, base_m_regen, base_m_regen, 0.0, m_leech_pct, m_leech_inc_m)
            rs_m_std = _run_wc_resource_sim(
                std_res, max_mana, base_m_regen, base_m_regen, 0.0, m_leech_pct, m_leech_inc_m
            )
            # Independent 4-support starter check (Efficiency II + Combo Finisher II + Burgeon II + Close Combat II, 0.864x cost AND true non-Heft damage!)
            wc_4sup_cost = exp_res["_wc_cost"] / 1.20
            ev_4sup = [
                (t, k, (wc_4sup_cost if k == "cost_wc" else v), w, c) for (t, k, v, w, c) in exp_res["_all_events"]
            ]
            prof_4sup = dict(
                exp_res,
                _all_events=ev_4sup,
                _wc_st_emp=exp_res["_wc_st_emp_noheft"],
                _wc_st_un=exp_res["_wc_st_un_noheft"],
                _wc_sn_emp=exp_res["_wc_sn_emp_noheft"],
                _wc_sn_un=exp_res["_wc_sn_un_noheft"],
            )
            rs_m_4sup = _run_wc_resource_sim(
                prof_4sup, max_mana, base_m_regen, base_m_regen, 0.0, m_leech_pct, m_leech_inc_m
            )
            # Independent worst-case deterministic all-48 Bloodied Blade integer path check!
            tr_w = exp_res["_tr_worst_bb"]
            prof_w = dict(
                exp_res,
                _all_events=tr_w["all_events"],
                _ev_buff_mults=tr_w["ev_buff_mults"],
                _ev_emp_probs=None,
                _cycle_records=tr_w["cycle_records"],
                _tot_sched_t=tr_w["tot_t"],
            )
            rs_m_worst = _run_wc_resource_sim(
                prof_w, max_mana, base_m_regen, base_m_regen, 0.0, m_leech_pct, m_leech_inc_m
            )
            wc_open_cost = exp_res["_wc_cost"] + exp_res["_icry_full_cost"] + exp_res["_smark_cost"]
            recovery_s = rs_m["avg_eff_regen_s"] + rs_m["avg_eff_leech_s"]
            exp_res["cost_per_s"] = rs_m["realized_cost_s"]
            std_res["cost_per_s"] = rs_m_std["realized_cost_s"]
            sustain_detail = {
                "max_mana": round(max_mana, 1),
                "wc_cost": round(exp_res["_wc_cost"], 1),
                "wc_4sup_starter_cost": round(wc_4sup_cost, 1),
                "opener_combo_mana": round(wc_open_cost, 1),
                "base_m_regen_s": round(base_m_regen, 1),
                "avg_eff_m_regen_s": rs_m["avg_eff_regen_s"],
                "avg_eff_m_leech_s": rs_m["avg_eff_leech_s"],
                "peak_inst_m_leech_s": rs_m["peak_inst_leech_s"],
                "realized_cost_s": rs_m["realized_cost_s"],
                "icry_casts_48cyc": rs_m["icry_casts"],
                "smark_casts_48cyc": rs_m["smark_casts"],
                "p_blood_avg_0deflect": rs_m["p_blood_avg"],
                "p_sand_avg_0deflect": rs_m["p_sand_avg"],
                "zero_entry_p_blood_avg": rs_m["zero_entry_p_blood_avg"],
                "zero_entry_p_sand_avg": rs_m["zero_entry_p_sand_avg"],
                "sb_mark_consumed_48cyc": rs_m["sb_mark_stolen"],
                "wc_mark_landed_48cyc": rs_m["wc_mark_landed"],
                "tot_mark_consumed_48cyc": rs_m["tot_mark_consumed"],
                "min_mana_pct": rs_m["min_pct"],
                "std_min_mana_pct": rs_m_std["min_pct"],
                "end_mana_pct": rs_m["end_pct"],
                "std_end_mana_pct": rs_m_std["end_pct"],
                "oom_events": rs_m["oom_events"],
                "std_oom_events": rs_m_std["oom_events"],
                "worst_case_all48_bb_min_mana_pct": rs_m_worst["min_pct"],
                "worst_case_all48_bb_oom_events": rs_m_worst["oom_events"],
                "starter_4sup_min_mana_pct": rs_m_4sup["min_pct"],
                "starter_4sup_oom_events": rs_m_4sup["oom_events"],
                "first_sb_t": rs_m["first_sb_t"],
                "sb_casts": rs_m["sb_casts"],
                "avg_sb_dur_s": rs_m["avg_sb_dur_s"],
                "wb_uptime_steady": rs_m["wb_uptime_steady"],
                "wb_uptime_ttk": rs_m["wb_uptime_ttk"],
                "fp_residual": rs_m["fp_residual"],
                "sandstorm_ticks": 8,
                "sandblast_tick_s": 0.15,
                "flask_m_s": 0.0,
                "sustain_ok": (
                    rs_m["oom_events"] == 0
                    and rs_m["min_pct"] >= 10.0
                    and rs_m["end_pct"] >= 20.0
                    and rs_m_std["oom_events"] == 0
                    and rs_m_std["min_pct"] >= 10.0
                    and rs_m_std["end_pct"] >= 20.0
                    and rs_m_4sup["oom_events"] == 0
                    and rs_m_worst["oom_events"] == 0
                ),
            }
            sustain_type = (
                "Early Zero-Flask Mana (48-cycle unified discrete 1.0 Phys Mana Leech + Base Regen; Flask backup only)"
            )
        else:
            lavianga_ps = 33.3  # Lavianga's Spirits 20Q 0-button constant regen!
            boss_phys_share = (base_p_hit / base_tot_hit) * exp_res["raw_dps"] * 0.65
            boss_m_leech = (
                min(max_mana * 0.20, boss_phys_share * (m_leech_pct / 100.0) * 0.10) if m_leech_pct > 0 else 0.0
            )
            recovery_s = base_m_regen + lavianga_ps + boss_m_leech
            sustain_type = "Lavianga's + Mana Leech (0-btn)" if m_leech_pct > 0 else "Lavianga's 0-btn Mana"
        # Separate explicit Life sustain balance for non-BM builds (Hale Heart scales Life Regen + Life Leech rate, never Mana!)
        l_regen_s = (
            max_life * (tst["life_regen_pct"] / 100.0) * (1.0 + tst["inc_life_regen_rate"] / 100.0)
            + gg.get("life_regen_flat", 0.0)
        ) * life_rec_rate_m_ws2
        l_leech_pct = gg.get("phys_life_leech", 0.0)
        boss_phys_share_l = (base_p_hit / base_tot_hit) * exp_res["raw_dps"] * 0.65
        boss_l_leech = (
            (min(max_life * 0.20, boss_phys_share_l * (l_leech_pct / 100.0) * 0.10) * life_rec_rate_m_ws2)
            if l_leech_pct > 0
            else 0.0
        )
        life_recovery_s = l_regen_s + boss_l_leech
        if use_berserk:
            assert life_recovery_s >= berserk_drain_s * 2.0, (
                f"{bp.key} ({tier}): Berserk drain {berserk_drain_s:.1f} Life/s exceeds safe Life recovery {life_recovery_s:.1f} Life/s!"
            )

    # Capture conditional uptime diagnostics before stripping internal keys
    conditional_uptimes = {
        "boss_low_life_hp_share": round(low_life_hp_share, 4),
        "boss_low_life_time_uptime_std": round(float(std_res.get("_low_life_time_uptime", low_life_hp_share)), 4),
        "boss_low_life_time_uptime_exp": round(float(exp_res.get("_low_life_time_uptime", low_life_hp_share)), 4),
        "clear_low_life_uptime": 0.0,
        "finality_parsed_pct": round(tst["low_life_enemy_hit_dmg"], 1),
        "dispatch_foes_parsed_pct": round(tst["low_life_enemy_crit_dmg"], 1),
        "boss_bleed_uptime_std": round(float(std_res.get("_bleed_uptime_boss", 0.0)), 4),
        "boss_bleed_uptime_exp": round(float(exp_res.get("_bleed_uptime_boss", 0.0)), 4),
        "boss_bleed_uptime_steady_exp": round(float(exp_res.get("_bleed_uptime_boss_steady", 0.0)), 4),
        "clear_bleed_uptime": 0.0,
        "bleed_duration_s": round(bleed_dur_s, 3),
        "bleed_chance_pct": round(bleed_chance_pct_ws2, 1),
        "bloodletting_parsed_pct": round(tst["bleeding_enemy_attack_dmg"], 1),
        "bleeding_crit_dmg_parsed_pct": round(tst["bleeding_enemy_crit_dmg"], 1),
        "hale_heart_life_recovery_rate_mult": round(life_rec_rate_m_ws2, 4),
        "life_flask_recovery_rate_mult": round(life_flask_rec_rate_m, 4),
        "adrenaline_rush_boss_uptime": 0.0,
        "adrenaline_rush_clear_uptime": round(killed_recently_clear_uptime, 4),
        "clear_kill_cadence_s": round(clear_kill_cadence_s, 3),
        "adrenaline_rush_clear_as_pct": round(clr_killed_as_add, 2),
        "adrenaline_rush_clear_ms_pct": round(clr_killed_ms_add, 2),
        "impale_joint_max_states_exp": int(exp_res.get("_impale_joint_max_states", 0)),
        "impale_tail_merged_mass_max_step_exp": round(float(exp_res.get("_impale_tail_merged_mass_max_step", 0.0)), 6),
        "impale_tail_merged_mass_exp": round(float(exp_res.get("_impale_tail_merged_mass", 0.0)), 6),
    }

    # Strip internal diagnostic keys from std_res / exp_res before JSON serialization
    for _d in (std_res, exp_res):
        for _k in [k for k in list(_d.keys()) if k.startswith("_")]:
            del _d[_k]

    # Tier-accurate flashy_effects & asc_choices metadata (zero stale Conviction labels!)
    dyn_asc_choices = dict(bp.asc_choices)
    if bp.use_malice_impale and bp.asc_id == "Duelist1":
        dyn_asc_choices["Manifold Master (50042)"] = (
            "Weapon-Locked Set I (Clear: Rending Dash): Weapon Mastery: Ruin (32805: +1 Glory on kill) + 6 Set I utility nodes; "
            "Set II (Boss & Cyclone — 0 swaps!): Weapon Mastery: Malice (8478: Empowered Attacks Impale) + 6 Set II boss/Warcry CDR leaf nodes"
        )
    dyn_flashy = []
    for fe in bp.flashy_effects:
        if "Blood-Enhanced Cyclone (giant 3.9m AoE" in fe:
            dyn_flashy.append(fe.replace("3.9m AoE", f"{cyc_radius_m:.2f}m AoE"))
        elif fe.startswith("War Banner + Berserk"):
            m_tag = "Empowered Impale via Malice!" if bp.use_malice_impale else "Lucky Physical Hits via Conviction!"
            if "Berserk" not in active_spirit_gems:
                dyn_flashy.append(f"War Banner (+25% MORE Attack Damage & +25% AS, {m_tag})")
            else:
                dyn_flashy.append(f"War Banner + Berserk (+69% Rage Effect, {m_tag})")
        else:
            dyn_flashy.append(fe)

    gear_summary_out = [
        {
            "slot": it.slot,
            "rarity": it.rarity,
            "name": it.name,
            "base": it.base_name,
            "ilvl": it.ilvl,
            "quality": it.quality,
            "lines": it.all_explicit_lines(),
            "augments": it.augments,
            "anoint_name": (
                eff_anoint_name
                if (it.slot == "Amulet1" and (amulet_anoint is not None or jewel_loadout is not None))
                else it.anoint_name
            ),
            "notes": it.notes,
            "local": it.computed_local,
        }
        for it in items
    ]
    if jewel_loadout is not None:
        for idx_j, jw in enumerate(jewels_seq, start=1):
            gear_summary_out.append(jewel_to_item_summary(jw, idx_j, geom))

    out_dict = {
        "key": bp.key,
        "short_name": bp.short_name,
        "title": bp.title,
        "tier": tier,
        "char_lv": char_lv,
        "class_name": bp.class_name,
        "asc_name": bp.asc_name,
        "asc_id": bp.asc_id,
        "asc_start": bp.asc_start,
        "asc_nodes": bp.asc_nodes,
        "asc_choices": dyn_asc_choices,
        "root_node": root_node,
        "alloc_nodes": alloc_nodes,
        "disconnected_nodes": disc_list,
        "weapon_set_1_nodes": ws1_nodes,
        "weapon_set_2_nodes": ws2_nodes,
        "ws1_travel_allocs": ws1_travel_allocs,
        "alloc_jewel_sockets": alloc_js,
        "points_spent": len(alloc_nodes) + len(disc_list),
        "point_budget": point_budget,
        "travel_allocs": travel_allocs,
        "anoint_node": eff_anoint_nid,
        "anoint_name": eff_anoint_name,
        "archetype": bp.archetype,
        "weapon_mode": bp.weapon_mode,
        "armor_mode": bp.armor_mode,
        "karui_lesson": bp.karui_lesson,
        "cc2_dist_m": bp.cc2_dist_m,
        "boss_all_ws2": bp.boss_all_ws2,
        "heralds": bp.heralds,
        "active_spirit_gems": active_spirit_gems,
        "spirit": {
            "used": sp_used,
            "total": total_spirit,
            "use_precision1_on_berserk": use_precision1_on_berserk,
            "use_vitality": use_vitality,
        },
        "boss_lockdown": bp.boss_lockdown,
        "flashy_effects": dyn_flashy,
        "flashy_score": bp.flashy_score,
        "attributes": {
            "str": tot_str,
            "dex": tot_dex,
            "int": tot_int,
            "req_str": req_str,
            "req_dex": req_dex,
            "req_int": req_int,
        },
        "offense": {
            "std": std_res,
            "exp": exp_res,
            "clear_dps": round(clear_dps),
            "eff_crit_pct": round(100.0 if is_inev else 100.0 * p_crit, 1),
            "raw_crit_pct": round(100.0 * p_crit, 1),
            "cdb_pct": round(cdb_base * 100.0, 1),
            "cyc_radius_m": cyc_radius_m,
            "clear_cyc_radius_m": clear_cyc_radius_m,
            "cyc_inc_aoe": round(cyc_inc_aoe, 1),
            "wc_lv": wc_lv,
            "cyc_lv": cyc_lv,
            "sb_lv": sb_lv,
            "seething_lv": sm_lv,
            "smark_lv": (20 if bp.asc_id == "Monk2" else 12),
            "max_rage": max_rage,
            "rage_on_melee_hit": rage_on_hit_ws2,
            "cyc_rage_on_hit": (5.0 if has_rage3 else 0.0) + rage_on_hit_ws1,
            "sustain_type": sustain_type,
            "cost_per_s": exp_res["cost_per_s"],
            "recovery_s": round(recovery_s, 1),
            "berserk_drain_s": round(berserk_drain_s, 1),
            "life_recovery_s": round(life_recovery_s, 1),
            "sustain_detail": sustain_detail,
        },
        "defenses": {
            "life": round(max_life),
            "es": round(max_es),
            "armour": round(armour),
            "evasion": round(eff_ev),
            "static_phys_mh": round(static_phys_mh),
            "static_ele_mh": round(static_ele_mh),
            "static_chaos_mh": round(static_chaos_mh),
            "ehp_norm": round(ehp_norm),
            "res": f"{net_fire:.0f}/{net_cold:.0f}/{net_light:.0f}/{net_chaos:.0f}",
            "raw_res": {
                "fire": round(raw_fire, 1),
                "cold": round(raw_cold, 1),
                "light": round(raw_light, 1),
                "chaos": round(raw_chaos, 1),
            },
        },
        "mobility": {
            "walk_ms_pct": round(walk_ms, 1),
            "cyclone_ms_pct": round(cyc_ms, 1),
            "clear_walk_ms_pct": round(clear_walk_ms, 1),
            "clear_cyclone_ms_pct": round(clear_cyc_ms, 1),
        },
        "conditional_uptimes": conditional_uptimes,
        "gear_summary": gear_summary_out,
    }
    if has_jewel_engine_inputs:
        out_dict["jewel_summary"] = {
            "tier": tier,
            "jewels": [serialize_jewel(jw) for jw in jewels_seq],
            "disconnected_nodes": disc_list,
            "total_price_div": jewel_validation.total_price_div if jewel_validation is not None else 0.0,
            "per_jewel_prices": list(jewel_validation.per_jewel_prices) if jewel_validation is not None else [],
            "price_cap_enforced": bool(enforce_price_cap),
            "active_keystones": sorted(active_keystones),
            "megalomaniac_granted": megalomaniac_granted,
            "megalomaniac_duplicates": megalomaniac_duplicates,
            "time_lost_evals": time_lost_evals,
            "against_the_darkness_evals": atd_evals,
            "flesh_crucible_multipliers": {
                "damage": round(fc_dmg_m, 4),
                "defences": round(fc_def_m, 4),
                "life": round(fc_life_m, 4),
                "mana": round(fc_mana_m, 4),
                "ms": round(fc_ms_m, 4),
                "spirit": round(fc_spirit_m, 4),
            },
        }
    return out_dict


def _run_pair(bp: V3Blueprint) -> tuple[str, dict[str, dict]]:
    late = simulate_v3_build_tier(bp, "late")
    chase = simulate_v3_build_tier(bp, "chase", fixed_jewel_sockets=late["alloc_jewel_sockets"])
    return bp.key, {"late": late, "chase": chase}


def main() -> None:
    bps = get_v3_blueprints()
    out: dict[str, dict[str, dict]] = {}
    with ProcessPoolExecutor(max_workers=6) as ex:
        for k, pair in ex.map(_run_pair, bps):
            out[k] = pair

    out_path = _P.MAA_V3_BASELINE_JSON
    out_path.write_text(json.dumps(out, indent=2, sort_keys=True))
    print(f"\nWrote {out_path}\n")
    print(
        f"{'Build':33s} {'Tier':5s} | {'StdDPS':>7s} {'ExpDPS':>7s} {'TTK':>6s} | {'Clear':>7s} | {'Life/ES':>10s} {'PhysMH':>6s} {'EHP':>6s} | {'AoE':>5s} {'Walk/Cyc':>10s} | {'Cost/Rec':>10s} | {'Flash':>5s}"
    )
    print("-" * 150)
    for bp in bps:
        for tk in ("late", "chase"):
            r = out[bp.key][tk]
            o, d, m = r["offense"], r["defenses"], r["mobility"]
            le = f"{d['life']}/{d['es']}" if d["es"] > 0 else f"{d['life']}"
            print(
                f"{bp.key:33s} {tk:5s} | {o['std']['eff_dps_32m'] / 1e6:6.2f}M {o['exp']['eff_dps_32m'] / 1e6:6.2f}M {o['exp']['ttk_s']:5.1f}s "
                f"| {o['clear_dps'] / 1e6:6.2f}M | {le:>10s} {d['static_phys_mh']:6d} {d['ehp_norm'] / 1e3:5.1f}K "
                f"| {o['cyc_radius_m']:4.2f}m {m['walk_ms_pct']:+4.0f}%/{m['cyclone_ms_pct']:+4.0f}% "
                f"| {o['cost_per_s']:4.0f}/{o['recovery_s']:<5.0f} | {r['flashy_score']:4.1f}"
            )


if __name__ == "__main__":
    main()
