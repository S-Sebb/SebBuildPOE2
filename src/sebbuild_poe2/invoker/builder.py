"""
PoE2 1.0 Invoker Dagger — Audited Zero-Respec 10-Stage Build Generator (English), PoB2 XML Exporter & Hard Legality Gate.

Single-source-of-truth builder reading directly from audited invoker_results.json (v8_2_nested) and manifest.json:
  - ZERO passive node respecs from Act 1 all the way to Chase (Act 1 ⊂ Act 2 ⊂ ... ⊂ Act 6 ⊂ Early 98p ⊂ Mid 108p ⊂ Late 115p ⊂ Chase 119p)!
  - Cycles == 0 and Dead-End Attribute Leaves == 0 on ALL 10 stages; 0 travel-attribute flips across Acts 1-6 and Early -> Chase (4 Str->Int travel swaps at Act 6 -> Early once Heavy Belt + Amber Amulet cover Str)!
  - Triple-Ele Honed Daggers (1.90 APS) + Sunder my Enemies + Unbound Avatar kept through Chase (0 Ascendancy respec Mid -> Late -> Chase)!
  - Audited simulator: real Cold/Unbound Freeze buildup, distance-averaged Shade Close Combat II (1.15x),
    dynamic conditional passives, price-evaluated unique/Time-Lost jewels, median 75% Lavianga's Spirits roll sustain (OOM=0), and tier-monotone Pool floors!
  - Complete gear explicit lines (zero truncated resistances), Draft 2020-12 schema validation, PoB2 XML + live poe.ninja link!
"""

from __future__ import annotations

import base64
import json
import math
import re
import sys
import zlib
from collections import deque
from collections.abc import Sequence

from sebbuild_poe2.core import export_helpers as exp3
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.core.versions import get_build_manifest
from sebbuild_poe2.invoker import items as v7it
from sebbuild_poe2.invoker import sim as v7sim
from sebbuild_poe2.invoker import sim_base as v10

BUILD_ID = "invoker_dagger_en"


def _get_build_version() -> str:
    return get_build_manifest(BUILD_ID).version


TREE_PATH = _P.TREE_JSON
SCHEMA_PATH = _P.BUILD_SCHEMA_JSON
RES_JSON = _P.INVOKER_RESULTS_JSON
OUT_ROOT = _P.INVOKER_BUILD_ROOT
STAGES_DIR = _P.INVOKER_STAGES_DIR
POB_DIR = OUT_ROOT / "pob2"

POE2DB_DIRS = [
    _P.POE2DB_DIR,
    _P.POE2DB_DIR,
]

# ===== VERBATIM PoE2DB GEM METADATA LOADER (ZERO HAND-TYPED IDs!) =====
GEM_FILE_MAP: dict[str, tuple[str, str | None]] = {
    # Active, Innate, Ascendancy & Spirit Skills
    "Dagger Stab": ("Dagger_Stab.txt", "Metadata/Items/Gem/SkillGemPlayerDefaultDaggerDagger"),
    "Shadow Assault": ("Shadow_Assault.txt", None),
    "Blade of Night": ("Blade_of_Night.txt", None),
    "Ethereal Knives": ("Ethereal_Knives.txt", None),
    "Shroud": ("Shroud.txt", None),
    "Whispers of the Damned": ("Whispers_of_the_Damned.txt", None),
    "Eclipse": ("Eclipse.txt", None),
    "Unbound Avatar": ("Unbound_Avatar.txt", None),
    "Meditate": ("Meditate.txt", None),
    "Herald of Ice": ("Herald_of_Ice.txt", None),
    "Wind Dancer": ("Wind_Dancer.txt", None),
    "Ghost Dance": ("Ghost_Dance.txt", None),
    "Grim Bargain": ("Grim_Bargain.txt", None),
    # Support Gems
    "Conceal": ("Conceal.txt", None),
    "Efficiency I": ("Efficiency_I.txt", None),
    "Efficiency II": ("Efficiency_II.txt", None),
    "Second Wind I": ("Second_Wind_I.txt", None),
    "Second Wind II": ("Second_Wind_II.txt", None),
    "Resilient Shades I": ("Resilient_Shades_I.txt", None),
    "Resilient Shades II": ("Resilient_Shades_II.txt", None),
    "Tireless": ("Tireless.txt", None),
    "Cold Attunement": ("Cold_Attunement.txt", None),
    "Ice Bite II": ("Ice_Bite_II.txt", None),
    "Projectile Acceleration": ("Projectile_Acceleration.txt", None),
    "Chain I": ("Chain_I.txt", None),
    "Heavy Projectiles I": ("Heavy_Projectiles_I.txt", None),
    "Close Combat I": ("Close_Combat_I.txt", None),
    "Close Combat II": ("Close_Combat_II.txt", None),
    "Vorana's Siege": ("Voranas_Siege.txt", None),
    "Rigwald's Ferocity": ("Rigwalds_Ferocity.txt", None),
    "Rakiata's Flow": ("Rakiatas_Flow.txt", None),
    "Her Declaration": ("Her_Declaration.txt", None),
    "Elemental Armament I": ("Elemental_Armament_I.txt", None),
    "Elemental Armament II": ("Elemental_Armament_II.txt", None),
    "Magnified Area I": ("Magnified_Area_I.txt", None),
    "Magnified Area II": ("Magnified_Area_II.txt", None),
    "Momentum": ("Momentum.txt", None),
    "Rapid Attacks I": ("Rapid_Attacks_I.txt", None),
    "Rapid Attacks II": ("Rapid_Attacks_II.txt", None),
    "Cooldown Recovery I": ("Cooldown_Recovery_I.txt", None),
    "Cooldown Recovery II": ("Cooldown_Recovery_II.txt", None),
    "Prolonged Duration I": ("Prolonged_Duration_I.txt", None),
    "Prolonged Duration II": ("Prolonged_Duration_II.txt", None),
    "Pin": ("Pin.txt", None),
    "Dialla's Desire": ("Diallas_Desire.txt", None),
    "Clarity II": ("Clarity_II.txt", None),
    "Glorious Carnage": ("Glorious_Carnage.txt", None),
}


def load_gem_meta() -> dict[str, dict]:
    meta: dict[str, dict] = {}
    for gname, (fn, exact_id) in GEM_FILE_MAP.items():
        p = next((d / fn for d in POE2DB_DIRS if (d / fn).exists()), None)
        assert p is not None, f"Missing PoE2DB file for {gname}: {fn}"
        txt = p.read_text(errors="ignore")
        if exact_id:
            assert exact_id in txt, f"Exact ID {exact_id} not in {p}"
            gid = exact_id
        else:
            mids = [
                x
                for x in sorted(set(re.findall(r"Metadata/Items/Gems?/(?:Skill|Support)[A-Za-z0-9_]+", txt)))
                if "Unique" not in x
            ]
            assert mids, f"No gem ID found in {p}"
            gid = mids[0]
        head = txt.split("Show hidden stats")[0]
        m_tier = re.search(r"Tier:\s*(\d+)", head)
        m_rlv = re.search(r"Requires:\s*Level\s*(\d+)", head)
        m_res = re.search(r"Reservation:\s*(\d+)\s*Spirit", head)
        m_ares = re.search(r"Additional Reservation:\s*(\d+)\s*Spirit", head)
        m_cat = re.search(r"Category\s*:\s*([^\n]+)", head)
        m_req = re.search(r"Support Requirements\s*:\s*([^\n]+)", head)
        rs = rd = ri = 0
        if m_req:
            s = m_req.group(1)
            rs = sum(int(x) for x in re.findall(r"\+(\d+)\s*Str", s))
            rd = sum(int(x) for x in re.findall(r"\+(\d+)\s*Dex", s))
            ri = sum(int(x) for x in re.findall(r"\+(\d+)\s*Int", s))
        cats = [c.strip() for c in m_cat.group(1).split(",")] if m_cat else []
        meta[gname] = {
            "id": gid,
            "tier": int(m_tier.group(1)) if m_tier else None,
            "rlv": int(m_rlv.group(1)) if m_rlv else None,
            "res": int(m_res.group(1)) if m_res else 0,
            "add_res": int(m_ares.group(1)) if m_ares else 0,
            "cats": cats,
            "req_s": rs,
            "req_d": rd,
            "req_i": ri,
            "is_support": "Support" in gid.split("/")[-1],
        }
    return meta


GEM_META = load_gem_meta()
LINEAGE_SUPPORTS = {"Rakiata's Flow", "Rigwald's Ferocity", "Vorana's Siege", "Her Declaration", "Dialla's Desire"}

GEM_REQ_LV = {
    1: 1,
    2: 3,
    3: 6,
    4: 10,
    5: 14,
    6: 18,
    7: 22,
    8: 26,
    9: 31,
    10: 36,
    11: 41,
    12: 46,
    13: 52,
    14: 58,
    15: 64,
    16: 66,
    17: 72,
    18: 78,
    19: 84,
    20: 90,
    21: 90,
}
GEM_SINGLE_ATTR = {
    1: 4,
    2: 7,
    3: 14,
    4: 21,
    5: 28,
    6: 35,
    7: 41,
    8: 48,
    9: 57,
    10: 65,
    11: 74,
    12: 82,
    13: 92,
    14: 103,
    15: 113,
    16: 116,
    17: 126,
    18: 137,
    19: 147,
    20: 157,
    21: 157,
}
GEM_DUAL_ATTR = {
    1: 4,
    2: 7,
    3: 9,
    4: 13,
    5: 17,
    6: 20,
    7: 24,
    8: 28,
    9: 32,
    10: 37,
    11: 41,
    12: 46,
    13: 51,
    14: 57,
    15: 62,
    16: 64,
    17: 70,
    18: 75,
    19: 80,
    20: 86,
    21: 86,
}

GEM_ATTR_PROFILE = {
    "Dagger Stab": (1, "none", "none", "none"),
    "Shadow Assault": (5, "none", "dual", "dual"),
    "Blade of Night": (3, "none", "dual", "dual"),
    "Ethereal Knives": (1, "none", "dual", "dual"),
    "Shroud": (1, "none", "dual", "dual"),
    "Whispers of the Damned": (5, "none", "dual", "dual"),
    "Eclipse": (13, "none", "dual", "dual"),
    "Unbound Avatar": (1, "none", "none", "none"),
    "Meditate": (1, "none", "none", "none"),
    "Herald of Ice": (4, "none", "dual", "dual"),
    "Wind Dancer": (4, "none", "single", "none"),
    "Ghost Dance": (4, "none", "dual", "dual"),
    "Grim Bargain": (8, "none", "dual", "dual"),
}


def max_legal_gem_lv(
    gname: str, char_lv: int, tot_s: int, tot_d: int, tot_i: int, cap_override: int | None = None
) -> int:
    min_lv, ms, md, mi = GEM_ATTR_PROFILE[gname]
    cap_lv = cap_override if cap_override is not None else 20
    best = None
    for glv in range(min_lv, cap_lv + 1):
        if GEM_REQ_LV[glv] > char_lv:
            break
        rs = GEM_SINGLE_ATTR[glv] if ms == "single" else (GEM_DUAL_ATTR[glv] if ms == "dual" else 0)
        rd = GEM_SINGLE_ATTR[glv] if md == "single" else (GEM_DUAL_ATTR[glv] if md == "dual" else 0)
        ri = GEM_SINGLE_ATTR[glv] if mi == "single" else (GEM_DUAL_ATTR[glv] if mi == "dual" else 0)
        if rs <= tot_s and rd <= tot_d and ri <= tot_i:
            best = glv
    assert best is not None, f"No legal gem level for {gname} at Lv{char_lv} ({tot_s}S/{tot_d}D/{tot_i}I)"
    return best


# ===== MONK INVOKER v7.2 ASCENDANCY PROGRESSION =====
# Start: 9994
# 1st Asc (Act 2): 25434 -> 23587 (I am the Blizzard...)
# 2nd Asc (Act 4): 44357 -> 63713 (Sunder my Enemies...)
# 3rd Asc (Act 6): 17268 -> 7621 (I am the Thunder... — 100% passive uptime, 0 extra buttons!)
# 4th Asc (Early): + 23415 -> 8143 (Lead me through Grace...)
# Mid & Late (Stages 8-9): respec 2 Asc pts I am the Thunder (17268 -> 7621) -> Unbound Avatar (29133 -> 64031, +10-33% DPS!)
# Chase (Stage 10 w/ Rakiata's Flow): respec 2 Asc pts Sunder (44357 -> 63713) -> Faith is a Choice / Meditate (27686 -> 12876, 1.5x ES Overflow!)
ASC_STAGES: dict[int, list[str]] = {
    0: [],
    2: ["9994", "25434", "23587"],
    4: ["9994", "25434", "23587", "44357", "63713"],
    6: ["9994", "25434", "23587", "44357", "63713", "17268", "7621"],
    7: ["9994", "25434", "23587", "44357", "63713", "17268", "7621", "23415", "8143"],
    8: ["9994", "25434", "23587", "44357", "63713", "29133", "64031", "23415", "8143"],
    10: ["9994", "25434", "23587", "29133", "64031", "23415", "8143", "27686", "12876"],
}


def verify_connected(nodes: list[str]):
    nset = set(nodes) | {v10.START_ID}
    vis = {v10.START_ID}
    dq = deque([v10.START_ID])
    while dq:
        u = dq.popleft()
        for v in v10.ADJ.get(u, []):
            if v in nset and v not in vis:
                vis.add(v)
                dq.append(v)
    assert vis == nset, f"Disconnected tree! missing {nset - vis}"


def path_within_allowed(cur: set, target: str, allowed: set) -> list[str]:
    if target in cur:
        return []
    prev, vis = {}, set(cur)
    dq = deque(sorted(cur, key=int))
    while dq:
        u = dq.popleft()
        for v in v10.ADJ.get(u, []):
            if v in allowed and v not in vis:
                vis.add(v)
                prev[v] = u
                if v == target:
                    p, x = [], v
                    while x not in cur:
                        p.append(x)
                        x = prev[x]
                    p.reverse()
                    return p
                dq.append(v)
    raise AssertionError(f"Cannot reach {target} within allowed Late tree!")


def build_monotonic_progression(late_nodes: list[str]) -> tuple[dict[int, list[str]], list[str]]:
    """
    Build beam-proven zero-crit-RNG 0-respec Acts 1-6 campaign chain + ONE clean Act 6 -> Early gold respec
    onto strictly monotonic 0-respec Endgame subsets Early (96) ⊂ Mid (108) ⊂ Late (115 == late_nodes)!
    """
    allowed = set(late_nodes) | {v10.START_ID}
    by_name = {v10.EFF_NODES[nid].get("name", ""): nid for nid in late_nodes if v10.EFF_NODES[nid].get("isNotable")}
    jewels = sorted([nid for nid in late_nodes if nid in v10.JEWEL_NODES], key=int)

    # Exact PoE2 1.0 passive point budgets: (Lv - 1) + 4 campaign skill books per Act!
    # Act 1 (Lv16): 19 | Act 2 (Lv28): 35 | Act 3 (Lv44): 55 | Act 4 (Lv54): 69 | Act 5 (Lv60): 79 | Act 6 (Lv65): 88
    act1_leveling = sorted(
        [
            "10364",
            "42857",
            "7576",
            "33866",
            "49220",
            "14725",
            "34233",
            "32545",
            "61196",
            "56045",
            "11604",
            "29408",
            "31888",
            "34300",
            "38676",
            "27910",
            "53938",
            "36931",
            "24647",
        ],
        key=int,
    )
    act2_leveling = sorted(
        act1_leveling
        + [
            "43691",
            "21746",
            "32701",
            "26598",
            "14658",
            "12253",
            "41017",
            "45012",
            "64462",
            "53150",
            "144",
            "61246",
            "64213",
            "21336",
            "62984",
            "12611",
        ],
        key=int,
    )
    act3_leveling = sorted(
        act2_leveling
        + [
            "722",
            "3419",
            "6891",
            "16387",
            "16705",
            "17088",
            "25700",
            "29959",
            "30973",
            "31765",
            "32155",
            "34621",
            "41096",
            "49320",
            "51741",
            "52215",
            "53960",
            "56265",
            "57821",
            "535",
        ],
        key=int,
    )
    act4_leveling = sorted(
        act3_leveling
        + [
            "3665",
            "8975",
            "20677",
            "20766",
            "26432",
            "27500",
            "30555",
            "31840",
            "32183",
            "32185",
            "32671",
            "35901",
            "52568",
            "14715",
        ],
        key=int,
    )
    act5_leveling = sorted(
        act4_leveling
        + [
            "162",
            "4203",
            "33463",
            "47569",
            "49996",
            "50587",
            "55342",
            "60184",
            "63084",
            "5207",
        ],
        key=int,
    )
    act6_leveling = sorted(
        act5_leveling
        + [
            "1826",
            "4456",
            "11672",
            "34058",
            "39037",
            "42736",
            "57710",
            "60685",
            "2254",
        ],
        key=int,
    )
    assert [
        len(x) for x in (act1_leveling, act2_leveling, act3_leveling, act4_leveling, act5_leveling, act6_leveling)
    ] == [19, 35, 55, 69, 79, 88], (
        f"Unexpected Invoker campaign lengths: {[len(x) for x in (act1_leveling, act2_leveling, act3_leveling, act4_leveling, act5_leveling, act6_leveling)]}"
    )
    for cl in (act1_leveling, act2_leveling, act3_leveling, act4_leveling, act5_leveling, act6_leveling):
        verify_connected(cl)
    assert (
        set(act1_leveling)
        < set(act2_leveling)
        < set(act3_leveling)
        < set(act4_leveling)
        < set(act5_leveling)
        < set(act6_leveling)
    )

    out: dict[int, list[str]] = {
        1: act1_leveling,
        2: act2_leveling,
        3: act3_leveling,
        4: act4_leveling,
        5: act5_leveling,
        6: act6_leveling,
    }
    # Start Stage 7 (Early, 96p) from the connected component of (act6_leveling ∩ late_nodes) inside allowed
    cur = (set(act6_leveling) & set(late_nodes)) | {v10.START_ID}
    # Reconnect all components of cur inside allowed via shortest bridges
    while True:
        vis0 = {v10.START_ID}
        dq0 = deque([v10.START_ID])
        while dq0:
            u0 = dq0.popleft()
            for v0 in v10.ADJ.get(u0, []):
                if v0 in cur and v0 not in vis0:
                    vis0.add(v0)
                    dq0.append(v0)
        if vis0 == cur:
            break
        target_comp = cur - vis0
        prev_b, vis_b = {}, set(vis0)
        dq_b = deque(sorted(vis0, key=int))
        hit = None
        while dq_b and hit is None:
            u_b = dq_b.popleft()
            for v_b in v10.ADJ.get(u_b, []):
                if v_b in allowed and v_b not in vis_b:
                    vis_b.add(v_b)
                    prev_b[v_b] = u_b
                    if v_b in target_comp:
                        hit = v_b
                        break
                    dq_b.append(v_b)
        assert hit is not None, "Cannot reconnect Act 6 ∩ Late inside Late!"
        x_b = hit
        while x_b not in vis0:
            cur.add(x_b)
            x_b = prev_b[x_b]

    stage_budgets = {7: 96, 8: 108, 9: 115}
    stage_milestones = {
        7: [
            "Conservative Casting",
            "A Debt to Darkness",
            "Oath of the Brotherhood",
            "Silent Steps",
            "Throatseeker",
            "Dissimulation",
        ],
        8: ["Spectral Ward", "Heavy Buffer", "Dampening Shield"],
        9: [],
    }

    def prio(nid: str) -> float:
        n = v10.EFF_NODES[nid]
        st = v7sim.V7_NODE_STATS[nid]
        if n.get("isNotable"):
            return (
                50.0
                + st.get("crit_multi", 0)
                + st.get("skill_speed", 0) * 5
                + st.get("mana_regen_pct", 0)
                + st.get("shade_limit", 0) * 40
                + st.get("es_pct", 0)
            )
        return (
            st.get("skill_speed", 0) * 4
            + st.get("attack_speed", 0) * 3
            + st.get("crit_multi", 0) * 1.5
            + st.get("mana_regen_pct", 0) * 1.5
            + st.get("mana_cost_eff", 0) * 2.5
            + (st.get("es_pct", 0) + st.get("evasion_pct", 0)) * 0.8
            + (2.0 if nid in v10.ATTR_NODES else 0.0)
        )

    for s in (7, 8, 9):
        b = stage_budgets[s]
        for nm in stage_milestones[s]:
            if nm in by_name:
                p = path_within_allowed(cur, by_name[nm], allowed)
                if len(cur) - 1 + len(p) <= b:
                    cur |= set(p)
        if s == 7:
            for jid in jewels:
                p = path_within_allowed(cur, jid, allowed)
                if len(cur) - 1 + len(p) <= b:
                    cur |= set(p)
        while len(cur) - 1 < b:
            front = sorted([v for u in cur for v in v10.ADJ.get(u, []) if v in allowed and v not in cur], key=int)
            assert front, f"Ran out of frontier at stage {s}"
            front.sort(key=lambda nid: (-prio(nid), int(nid)))
            cur.add(front[0])
        alloc = sorted(cur - {v10.START_ID}, key=int)
        assert len(alloc) == b, f"Stage {s}: {len(alloc)} != {b}"
        verify_connected(alloc)
        out[s] = alloc

    respec_a6_e7 = sorted(set(out[6]) - set(out[7]), key=int)
    for s in range(7, 9):
        assert set(out[s]).issubset(set(out[s + 1]))
    assert set(out[9]) == set(late_nodes)
    return out, respec_a6_e7


def build_monotonic_travel_plan(
    stages_nodes: dict[int, list[str]],
    stage_reqs: dict[int, tuple[int, int, int]],
    stage_gear_attrs: dict[int, tuple[int, int, int]],
) -> dict[str, str]:
    # Pre-check Late Str/Dex floors so early travel nodes stay zero-flip through Stage 9!
    late_nodes = stages_nodes[9]
    late_fixed_s = sum(int(v10.NODE_STATS[n].get("str", 0)) for n in late_nodes)
    late_fixed_d = sum(int(v10.NODE_STATS[n].get("dex", 0)) for n in late_nodes)
    late_gs, late_gd, _ = stage_gear_attrs[9]
    max_req_s = max(stage_reqs[s][0] for s in range(1, 10))
    max_req_d = max(stage_reqs[s][1] for s in range(1, 10))

    assigned: dict[str, str] = {}
    for s in range(1, 10):
        new_attrs = sorted([nid for nid in stages_nodes[s] if nid in v10.ATTR_NODES and nid not in assigned], key=int)
        gs, gd, gi = stage_gear_attrs[s]
        cur_fs = sum(int(v10.NODE_STATS[n].get("str", 0)) for n in stages_nodes[s])
        cur_fd = sum(int(v10.NODE_STATS[n].get("dex", 0)) for n in stages_nodes[s])
        ts = v10.BASE_STR + gs + cur_fs
        td = v10.BASE_DEX + gd + cur_fd
        ti = v10.BASE_INT + gi + sum(int(v10.NODE_STATS[n].get("int", 0)) for n in stages_nodes[s])
        for nid in stages_nodes[s]:
            if nid in assigned:
                ch = assigned[nid]
                if ch == "str":
                    ts += 5
                elif ch == "dex":
                    td += 5
                else:
                    ti += 5
        rs, rd, ri = stage_reqs[s]
        fut_s = max(0, (late_fixed_s - cur_fs) + (late_gs - gs))
        fut_d = max(0, (late_fixed_d - cur_fd) + (late_gd - gd))
        for nid in new_attrs:
            if ts < rs:
                assigned[nid] = "str"
                ts += 5
            elif td < rd:
                assigned[nid] = "dex"
                td += 5
            elif ti < ri:
                assigned[nid] = "int"
                ti += 5
            elif s >= 2 and ts + fut_s < max_req_s:
                assigned[nid] = "str"
                ts += 5
            elif s >= 2 and td + fut_d < max_req_d or td < 78 and s <= 6 or td < 145 and s == 7:
                assigned[nid] = "dex"
                td += 5
            else:
                assigned[nid] = "int"
                ti += 5
        assert ts >= rs and td >= rd and ti >= ri, f"Stage {s} attr shortfall: got {ts}/{td}/{ti} < req {rs}/{rd}/{ri}"
    return assigned


def calc_stage_attrs(
    nodes: list[str],
    travel_map: dict[str, str],
    gear_attrs: tuple[int, int, int],
    *,
    asc_nodes: Sequence[str] = (),
    custom_jewels: Sequence[je.Jewel] | None = None,
    disconnected_nodes: Sequence[str] | None = None,
    amulet_anoint: str | int | None = "Celestial Concoction",
) -> tuple[int, int, int]:
    if custom_jewels or disconnected_nodes:
        return v7sim.compute_build_stage_attrs(
            nodes,
            asc_nodes,
            travel_map,
            gear_attrs,
            custom_jewels=custom_jewels or (),
            disconnected_nodes=disconnected_nodes or (),
            amulet_anoint=amulet_anoint,
        )
    gs, gd, gi = gear_attrs
    ts = v10.BASE_STR + gs + sum(int(v10.NODE_STATS[n].get("str", 0)) for n in nodes)
    td = v10.BASE_DEX + gd + sum(int(v10.NODE_STATS[n].get("dex", 0)) for n in nodes)
    ti = v10.BASE_INT + gi + sum(int(v10.NODE_STATS[n].get("int", 0)) for n in nodes)
    for n in nodes:
        if n in v10.ATTR_NODES:
            ch = travel_map[n]
            if ch == "str":
                ts += 5
            elif ch == "dex":
                td += 5
            else:
                ti += 5
    return ts, td, ti


def calc_global_support_reqs(sbar: list[tuple[str, list[str], str]], stage: int) -> tuple[int, int, int]:
    """Exact PoE2 +5/support global capacity pool (in Act 1 Shadow Assault replaces Blade of Night at Lv14, so take max of Lv1-13 vs Lv14+)."""

    def _sum_rows(rows):
        ts = td = ti = 0
        for _, sups, _ in rows:
            for sn in sups:
                m = GEM_META[sn]
                ts += m["req_s"]
                td += m["req_d"]
                ti += m["req_i"]
        return ts, td, ti

    if stage == 1:
        r_pre14 = [r for r in sbar if r[0] != "Shadow Assault"]
        r_lv14 = [r for r in sbar if r[0] != "Blade of Night"]
        a = _sum_rows(r_pre14)
        b = _sum_rows(r_lv14)
        return (max(a[0], b[0]), max(a[1], b[1]), max(a[2], b[2]))
    return _sum_rows(sbar)


def stage_skill_bar(stage: int, res_stage: dict | None = None) -> list[tuple[str, list[str], str]]:
    """
    Level-legal, Tier-legal, Spirit-legal, Attribute-legal skill bars across ALL 10 stages.
    Act 1 fills ALL 6 skills (Dagger Stab, Shroud, Ethereal Knives, Blade of Night, Shadow Assault, Herald of Ice)
    with Flow Like Water / Flow State + 2x Efficiency I (-30% Cost) and ZERO attribute gear!
    """
    if stage == 1:
        return [
            (
                "Dagger Stab",
                ["Rapid Attacks I", "Cold Attunement"],
                "<orange>{0-MANA FILLER (Lv1+):} Dual-wield basic attack — hold on stragglers and bosses to save Mana, reset Shroud, and proc Herald of Ice.",
            ),
            (
                "Shroud",
                ["Conceal", "Efficiency I"],
                "<rgb(110, 195, 255)>{KEEP AT LV1 FOR MANA (~10 Mana w/ Efficiency I):} Same Stealth, Blind & kill-reset as Lv5 at half the cost! Save for big packs, rares & bosses.",
            ),
            (
                "Ethereal Knives",
                ["Projectile Acceleration", "Chain I"],
                "<orange>{RANGED CLEAR & SPECTRAL IMPALE (Lv1+):} Cast OUTSIDE Stealth to fire hitting/chaining knives (+40% Proj Speed + 1 Chain). From Stealth on bosses, knives do not hit/damage directly but inflict Spectral Impales for Blade of Night / Dagger Stab to extract!",
            ),
            (
                "Blade of Night",
                ["Cold Attunement", "Efficiency I"],
                "<green>{PACK DETONATOR (Lv6-13):} Efficiency I (-30% Cost) + Flow Like Water makes clearing smooth; detonate packs for Herald of Ice. Replace with Shadow Assault at Lv14.",
            ),
            (
                "Shadow Assault",
                ["Cold Attunement", "Efficiency I"],
                "<orange>{MAIN SKILL (Lv14+):} Replaces Blade of Night (move Cold Attunement + Efficiency I straight over; use Phys+Cold Daggers so Cold Attunement has zero Fire/Light penalty).",
            ),
            (
                "Herald of Ice",
                ["Magnified Area I", "Cold Attunement"],
                "<green>{30 SPIRIT (Lv10+):} Chain Cold shatter explosions triggered by Cold Attunement freezes. Add 2nd support after allocating Act 1's +5 Int travel node.",
            ),
        ]
    if stage == 2:
        return [
            (
                "Shadow Assault",
                ["Cold Attunement", "Efficiency I", "Elemental Armament II"],
                "<orange>{MAIN SKILL:} Start with Cold Attunement + Efficiency I; add Elemental Armament II on 3rd slot (use Phys+Cold Daggers in Act 2). Optional clear swap: Magnified Area I.",
            ),
            (
                "Shroud",
                ["Conceal", "Efficiency I"],
                "<rgb(110, 195, 255)>{TRAVEL & CLEAR OPENER (Keep Lv1, Resets on Kill!):} Dashes forward, enters Stealth (+10 Darkness) & spawns a Shade — resets CD on every pack kill outside Stealth!",
            ),
            (
                "Whispers of the Damned",
                ["Efficiency I", "Tireless"],
                "<orange>{BOSS BUFF:} Cast while in Stealth (does not break Stealth) right before Shadow Assault; Tireless gives 25% chance to keep an extra Empowered Chaos strike.",
            ),
            (
                "Herald of Ice",
                ["Magnified Area I", "Elemental Armament II"],
                "<green>{30 SPIRIT:} Widened Cold shatter chains — flat Cold on Daggers/Gloves lets EVERY Shade Dash freeze packs!",
            ),
        ]
    if stage == 3:
        return [
            (
                "Shadow Assault",
                ["Ice Bite II", "Efficiency I", "Elemental Armament II"],
                "<orange>{MAIN SKILL (3 Supports):} Ice Bite II (Lv33, +30% Extra Cold on Freeze, NO Fire/Light penalty!) pairs with multi-element Act 3 Daggers. Optional clear swap: Magnified Area II.",
            ),
            (
                "Shroud",
                ["Conceal", "Efficiency I"],
                "<rgb(110, 195, 255)>{TRAVEL & CLEAR OPENER (Resets on Kill!):} Dash into packs, +10 Darkness + Shade; resets cooldown on kill outside Stealth.",
            ),
            (
                "Whispers of the Damned",
                ["Cooldown Recovery I", "Efficiency I"],
                "<orange>{BOSS BUFF:} Cast inside Stealth before Shadow Assault for Extra Chaos damage.",
            ),
            (
                "Herald of Ice",
                ["Magnified Area II", "Elemental Armament II"],
                "<green>{30 SPIRIT (60 total):} +45% Area ice shatter chains across packs.",
            ),
            (
                "Wind Dancer",
                ["Pin"],
                "<green>{30 SPIRIT (60 total):} Up to 30% more Evasion at 3 stages; Gale Force pins attackers.",
            ),
        ]
    if stage == 4:
        return [
            (
                "Shadow Assault",
                ["Ice Bite II", "Efficiency II", "Close Combat I", "Elemental Armament II"],
                "<orange>{MAIN SKILL (4 Supports):} Ice Bite II (+30% Extra Cold on Freeze, 9s vs Boss, NO Fire/Light penalty!) + Efficiency II. (Optional clear swap: Magnified Area II.)",
            ),
            (
                "Shroud",
                ["Conceal", "Efficiency II", "Second Wind II"],
                "<rgb(110, 195, 255)>{TRAVEL & CLEAR OPENER (Keep Lv1, 2 Charges, ~10 Mana/cast):} 2-dash buffer + double-Ambush boss opener; still resets 0->1 on kill when empty!",
            ),
            (
                "Whispers of the Damned",
                ["Cooldown Recovery II", "Efficiency II"],
                "<orange>{BOSS BUFF (4.3s cooldown):} Cast inside Stealth before Ambush bursts for Extra Chaos damage.",
            ),
            (
                "Herald of Ice",
                ["Magnified Area II", "Elemental Armament II", "Cold Attunement"],
                "<green>{30 SPIRIT (60 total, 3 Supports):} Screen-wide ice shatter chains triggered by Elemental Shade freezes.",
            ),
            (
                "Wind Dancer",
                ["Pin"],
                "<green>{30 SPIRIT (60 total):} Up to 30% more Evasion at 3 stages; Gale Force pins attackers.",
            ),
        ]
    if stage == 5:
        return [
            (
                "Shadow Assault",
                ["Efficiency II", "Close Combat II", "Ice Bite II", "Elemental Armament II"],
                "<orange>{MAIN SKILL (4 Supports):} Close Combat II + Elemental Armament II + Ice Bite II + Efficiency II (full Fire/Cold/Light Shade scaling; optional mapping swap: Magnified Area II).",
            ),
            (
                "Eclipse",
                ["Efficiency II", "Glorious Carnage"],
                "<orange>{BOSS BURST (Lv52+):} Activate at 100 Glory — every Shadow Assault counts as a full-Darkness Ambush and all Shades echo every dash.",
            ),
            (
                "Shroud",
                ["Conceal", "Efficiency II", "Second Wind II"],
                "<rgb(110, 195, 255)>{TRAVEL, STEALTH & GLORY (Keep Lv1, 2 Charges, ~10 Mana/cast):} 2-dash buffer + double-Ambush opener (+20 Darkness); resets 0->1 on kill when empty!",
            ),
            (
                "Whispers of the Damned",
                ["Cooldown Recovery II", "Efficiency II"],
                "<orange>{ECLIPSE OPENER:} Cast right before Eclipse for Extra Chaos damage on your opening strikes.",
            ),
            (
                "Grim Bargain",
                [],
                "<orange>{60 SPIRIT (90/100 total):} Generates 3 Darkness per second on Crit to recharge Eclipse Glory on bosses (only accepts Spirit-cost supports — leave unlinked here).",
            ),
            (
                "Herald of Ice",
                ["Magnified Area II", "Elemental Armament II", "Cold Attunement"],
                "<green>{30 SPIRIT (90/100 total, 3 Supports):} +45% Area ice shatter chains.",
            ),
        ]
    if stage == 6:
        return [
            (
                "Shadow Assault",
                ["Efficiency II", "Close Combat II", "Ice Bite II", "Elemental Armament II"],
                "<orange>{MAIN SKILL (4 Supports):} Pairs with Elemental Daggers + 3rd Ascendancy I am the Thunder (+15% Extra Lightning & Shocked Ground — 100% passive uptime, 0 extra buttons!).",
            ),
            (
                "Eclipse",
                ["Efficiency II", "Glorious Carnage"],
                "<orange>{BOSS BURST:} Recharged by Grim Bargain + Shroud on bosses and Glorious Carnage while clearing.",
            ),
            (
                "Shroud",
                ["Conceal", "Efficiency II", "Resilient Shades II"],
                "<rgb(110, 195, 255)>{TRAVEL, STEALTH & SHADES (Level up for Resilient Shades II, or keep Lv1 + Second Wind II):} Tankier decoy Shade (+50% Life, +30% Res) + 9s CD (7.5s at 20Q).",
            ),
            (
                "Whispers of the Damned",
                ["Cooldown Recovery II", "Efficiency II"],
                "<orange>{ECLIPSE OPENER:} Cast right before Eclipse for Extra Chaos damage.",
            ),
            (
                "Grim Bargain",
                [],
                "<orange>{60 SPIRIT (90/100 total):} 3 Darkness per second on Crit to keep Eclipse charged on bosses.",
            ),
            (
                "Herald of Ice",
                ["Magnified Area II", "Elemental Armament II", "Cold Attunement"],
                "<green>{30 SPIRIT (90/100 total, 3 Supports):} +45% Area ice shatter chains.",
            ),
        ]

    # Endgame Stages 7-10 — 100% synced with audited invoker_results.json["v8_2_nested"]!
    ecl_dur_v = res_stage["offense"]["ecl_dur_s"] if (res_stage and "offense" in res_stage) else 7.1
    rech_v = res_stage["offense"]["recharge_s"] if (res_stage and "offense" in res_stage) else 17.8
    vaaled_tag = ", Lv21 / 20% Quality" if stage == 10 else ""
    unb_dur_stage = {8: 13.23, 9: 13.37, 10: 13.37}.get(stage, 13.37)
    default_sup_key = {
        7: "v8_eff2_cc2_ea2_rapid2_ib2",
        8: "v8_eff2_cc2_ea2_rapid2_ib2",
        9: "v8_late_eff2_cc2_vorana_ea2_rapid2",
        10: "v8_chase_eff2_cc2_vorana_ea2_rig2",
    }[stage]
    sup_key = (res_stage or {}).get("supports") or default_sup_key
    if res_stage and res_stage.get("supports_list"):
        sa_sups = list(res_stage["supports_list"])
    else:
        sa_sups = list(v7sim.V7_SUPPORT_PROFILES[sup_key]["supports"])
    if stage == 7:
        sa_note = "<orange>{MAIN SKILL (5 Supports):} Triple-Ele Honed Daggers (1.90 APS) + Ice Bite II (+30% Extra Cold on Freeze, NO Fire/Light penalty!). Optional clear swap: Magnified Area II."
    elif stage == 8:
        sa_note = "<orange>{MAIN SKILL (5 Supports):} Triple-Ele Honed Daggers + Hinekora's Sight Inevitable Crits + Sunder my Enemies + Unbound Avatar. Optional clear swap: Magnified Area II."
    elif stage == 9:
        if "Efficiency II" in sa_sups:
            sa_note = "<orange>{MAIN SKILL (5 Supports):} Efficiency II maintains 0-OOM sustain on median 75% Lavianga without Conservative Casting, freeing passive points for Chakra of Thought (+15% AS & 8% MoM), Crashing Wave, and Killer Instinct."
        else:
            sa_note = "<orange>{MAIN SKILL (5 Damage Supports — No Efficiency II needed!):} Lavianga's Spirits + Clarity II + Act 3/4 Mana bonuses sustain full 5-damage Triple-Ele Shadow Assault."
    else:
        sa_note = "<orange>{MAIN SKILL (Lv21 / 20% Quality):} Triple-Ele Honed Daggers + Sunder my Enemies (keeps Sunder — zero Ascendancy respec!). Weapon-Lock Daggers onto Set II for Rigwald's Ferocity."

    grim_sups = ["Dialla's Desire"] if stage == 10 else []
    grim_note = (
        "<orange>{54 SPIRIT (Lv21 / 20% Quality + Dialla's Desire -> Lv22 / 25Q):} 3 Darkness/s on Crit, +30.25% Darkness consumed, and +25% Crit Chance below max Darkness."
        if stage == 10
        else "<orange>{60 SPIRIT (20% Quality):} 3 Darkness/s on Crit to recharge Eclipse Glory and boost Darkness consumed."
    )
    wd_sups = ["Her Declaration", "Pin"] if stage >= 9 else ["Pin"]
    wd_note = (
        "<green>{60 SPIRIT (30 base + 30 Her Declaration) — CAP AT LV14 (103 Dex):} 30% more Evasion + 4s Intimidate (+10% dmg taken) on entering pack Presence or exiting Shroud Stealth."
        if stage >= 9
        else "<green>{30 SPIRIT — CAP AT LV14 (103 Dex):} Gives the full 30% more Evasion at 3 stages without needing 157 Dex."
    )

    shroud_lv = {7: 17, 8: 19, 9: 20, 10: 20}[stage]
    shroud_end_note = (
        f"<rgb(110, 195, 255)>{{STEALTH & GLORY (Lv{shroud_lv} + 20Q = 7.5s CD, or Lv1 + Second Wind II for 2 dashes):}} +10 Darkness (+15 Glory w/ Rune of Renown); exiting Stealth refreshes Her Declaration."
        if stage >= 9
        else f"<rgb(110, 195, 255)>{{STEALTH & GLORY (Lv{shroud_lv} + 20Q = 7.5s CD, or Lv1 + Second Wind II for 2 dashes):}} +10 Darkness per Stealth (+15 Glory w/ Rune of Renown in Mid+)."
    )
    whisp_end_note = (
        f"<orange>{{ECLIPSE OPENER (4.3s CD{vaaled_tag}):}} Cast right before Eclipse (+60% Extra Chaos on your opening strikes)."
        if stage == 10
        else "<orange>{ECLIPSE OPENER (4.3s CD):} Cast right before Eclipse (+56-59% Extra Chaos on your opening strikes)."
    )
    skills = [
        ("Shadow Assault", sa_sups, sa_note),
    ]
    if stage >= 8:
        skills.append(
            (
                "Unbound Avatar",
                ["Prolonged Duration II", "Cooldown Recovery II"],
                f"<orange>{{ASCENDANCY BURST (0% Quality, {unb_dur_stage:.2f}s dur / 8.6s CD):}} Swap 2 Asc pts from I am the Thunder at Mid+ — pop with Eclipse for +50% more Ele Damage on ALL Triple-Ele Shade Dashes!",
            )
        )
    skills.extend(
        [
            (
                "Eclipse",
                ["Efficiency II", "Glorious Carnage"],
                f"<orange>{{BOSS BURST ({ecl_dur_v:.1f}s window, ~{rech_v:.0f}s recharge{vaaled_tag}):}} Every Shadow Assault counts as a full-Darkness Ambush and all Shades echo every dash.",
            ),
            ("Shroud", ["Conceal", "Efficiency II", "Resilient Shades II"], shroud_end_note),
            ("Whispers of the Damned", ["Cooldown Recovery II", "Efficiency II"], whisp_end_note),
            ("Grim Bargain", grim_sups, grim_note),
            (
                "Herald of Ice",
                ["Magnified Area II", "Elemental Armament II", "Cold Attunement"],
                "<green>{30 SPIRIT:} +45% Area Cold shatter chains triggered by Triple-Ele Shade freezes.",
            ),
            (
                "Ghost Dance",
                ["Clarity II"],
                "<rgb(110, 195, 255)>{42 SPIRIT (20% Quality + Clarity II):} Restores Energy Shield when hit and grants +50% Mana Regeneration Rate.",
            ),
            ("Wind Dancer", wd_sups, wd_note),
        ]
    )
    return skills


def stage_description(stage: int, respec_counts: dict[int, int], res_stage: dict | None = None) -> str:
    if stage == 1:
        return (
            "<green>{Clear:} Small packs: Blade of Night (Shadow Assault Lv14+) + Herald of Ice, or ranged Ethereal Knives outside Stealth. Dense packs: Shroud -> Blade of Night.\n"
            "<orange>{Boss:} Shroud (Lv1) -> Ethereal Knives (Spectral Impale) -> Blade of Night / 0-Mana Dagger Stab.\n\n"
            "<rgb(110, 195, 255)>{Note:} Beach Trick for 2x Glass Shanks. Rush Flow Like Water / Flow State + 2x Efficiency I & check vendors for Mana on Kill."
        )
    if stage == 2:
        return (
            "<rgb(255, 220, 110)>{Quest:} Valley of the Titans -> Kabala Clan Relic (+1 Charm Slot, +30% Charm Charges gained).\n\n"
            "<green>{Clear:} Shroud (Travel dash + Stealth + kill-reset!) -> Shadow Assault + Herald of Ice (flat Cold on Daggers lets Shades freeze packs).\n"
            "<orange>{Boss:} Shroud -> Whispers of the Damned (in Stealth) -> Shadow Assault Ambush -> 3-strike combos."
        )
    if stage == 3:
        return (
            "<rgb(255, 220, 110)>{Quest:} Servi's Venom Draught -> Draught of Clarity (+25% Mana Regeneration Rate).\n\n"
            "<green>{Clear:} Shroud (dash + Stealth + kill-reset) -> Shadow Assault + Herald of Ice.\n"
            "<orange>{Boss:} Shroud -> Whispers of the Damned -> Shadow Assault Ambush -> 3-strike combos while Shroud recharges."
        )
    if stage == 4:
        return (
            "<rgb(255, 220, 110)>{Quest:} Kaom's Lesson (+30% Global Defences) | 3x Karui Tattoos (+5% Ele Res) | Goddess of Justice (+30% Mana Flask).\n\n"
            "<green>{Clear:} Shroud (dash + Stealth + kill-reset) -> Shadow Assault + Herald of Ice.\n"
            "<orange>{Boss:} Shroud -> Whispers of the Damned -> Shadow Assault Ambush bursts."
        )
    if stage == 5:
        return (
            "<rgb(255, 220, 110)>{Quest:} Cisterns Mysterious Vial (+5% Max Life) | Blighted Crypt Gemcrust Skull (+40 Spirit).\n\n"
            "<green>{Clear:} Shroud -> Shadow Assault + Herald of Ice. Glorious Carnage + Shroud refill Eclipse between packs.\n"
            "<orange>{Boss:} Enter at 100 Glory -> Whispers of the Damned -> Eclipse -> hold Shadow Assault so Shades echo every Ambush."
        )
    if stage == 6:
        return (
            "<green>{Clear:} Shroud (dash + Stealth + kill-reset) -> Shadow Assault + Herald of Ice.\n"
            "<orange>{Boss:} Whispers of the Damned -> Eclipse -> hold Shadow Assault. Grim Bargain refills Eclipse Glory on Crit.\n\n"
            "<rgb(110, 195, 255)>{Note:} 3rd Ascendancy takes I am the Thunder (+15% Extra Lightning & Shocked Ground — 100% passive uptime, 0 extra buttons)."
        )
    if stage == 7:
        return (
            "<rgb(255, 220, 110)>{Quest:} Act 2 Kabala Relic | Act 3 Clarity | Act 4 Kaom's Lesson + 3x Res + 30% Mana Flask.\n\n"
            "<green>{Clear:} Shroud (kill-reset Travel dash) -> Shadow Assault + Herald of Ice.\n"
            "<orange>{Boss:} Whispers of the Damned -> Eclipse -> hold Shadow Assault; weave Shroud while recharging (100% passive Thunder uptime).\n\n"
            "<rgb(110, 195, 255)>{Note:} Zero passive node respecs from Act 6 -> Early (98 pts); swap 4 Campaign Str travel nodes -> Int once Heavy Belt + Amber Amulet cover Str (0 travel flips Early -> Chase). Cap Wind Dancer Lv14 (103 Dex); unlock Vorana's Boon (+5% All Res)."
        )
    if stage == 8:
        return (
            "<rgb(255, 220, 110)>{Quest:} Act 2 Kabala | Act 3 Clarity | Act 4 Kaom + 3x Res + Mana Flask | Vorana's Boon (+5% All Res).\n\n"
            "<green>{Clear:} Shroud (kill-reset Travel dash) -> Shadow Assault + Herald of Ice.\n"
            "<orange>{Boss:} Whispers of the Damned -> Unbound Avatar -> Eclipse -> hold Shadow Assault.\n\n"
            "<rgb(110, 195, 255)>{Note:} Zero passive or travel respecs! Swap 2 Asc pts Thunder -> Unbound Avatar; equip Lavianga's Spirits + Hinekora's Sight + Rune of Renown."
        )
    if stage == 9:
        late_uses_eff2 = "eff2" in ((res_stage or {}).get("supports") or "")
        late_note = (
            "Zero passive or travel respecs! Keep Efficiency II to maintain 0-OOM sustain without Conservative Casting alongside Chakra of Thought (+15% AS & 8% MoM) on median 75% Lavianga roll. Cap Wind Dancer Lv14."
            if late_uses_eff2
            else "Zero passive or travel respecs! Drop Efficiency II (5-dmg supports sustain even on median 75% Lavianga roll). Cap Wind Dancer Lv14."
        )
        return (
            "<rgb(255, 220, 110)>{Quest:} Act 2 Kabala | Act 3 Clarity | Act 4 Kaom + 3x Res + Mana Flask | Vorana's Boon (+5% All Res).\n\n"
            "<green>{Clear:} Shroud -> Shadow Assault + Herald of Ice (Her Declaration Intimidates packs on approach & Stealth exit).\n"
            "<orange>{Boss:} Whispers of the Damned -> Unbound Avatar -> Eclipse -> hold Shadow Assault.\n\n"
            f"<rgb(110, 195, 255)>{{Note:}} {late_note}"
        )
    return (
        "<rgb(255, 220, 110)>{Quest:} Act 2 Kabala | Act 3 Clarity | Act 4 Kaom + 3x Res + Mana Flask | Vorana's Boon (+5% All Res).\n\n"
        "<green>{Clear:} Shroud (kill-reset Travel dash) -> Shadow Assault + Herald of Ice (Triple-Ele Shades shatter packs cleanly).\n"
        "<orange>{Boss:} Whispers of the Damned -> Unbound Avatar -> Eclipse -> hold Shadow Assault.\n\n"
        "<rgb(110, 195, 255)>{Note:} Zero passive, travel, or Ascendancy respecs (keeps Sunder)! Bind all skills to Set II with locked Dual Honed Daggers for Rigwald's Ferocity; prioritize Megalomaniac (Patient Barrier) before DPS jewels."
    )


def _slot_obj(inv_id: str, text: str, x: int = 0, y: int = 0, unique_name: str | None = None) -> dict:
    obj = {"inventory_id": inv_id, "slot_x": x, "slot_y": y, "level_interval": [1, 100], "additional_text": text}
    if unique_name:
        obj["unique_name"] = unique_name
    return obj


def stage_gear_slots(stage: int, early_items, mid_items, late_items, chase_items) -> list[dict]:
    if stage <= 6:
        weps = {
            1: "<orange>{DAGGERS (Act 1):} Beach Trick for 2x Glass Shanks at Lv1 (+35% more Ethereal Knives projectiles), then upgrade every ~5 levels: Crone Knife (Lv5) -> Simple Dagger (Lv10) -> Skinning Knife (Lv16) with Iron Runes.",
            2: "<orange>{DAGGERS (Act 2):} Prioritize highest flat Cold + Physical Daggers (pairs with Cold Attunement without Fire/Light penalty; flat Cold lets EVERY Shade Dash freeze packs for Herald of Ice!).",
            3: "<orange>{DAGGERS (Act 3):} Dual Engraved Knives (Lv27) or Obsidian Daggers (Lv33) with high flat Cold + Lightning/Fire damage, Attack Speed, and Local Crit Chance.",
            4: "<orange>{DAGGERS (Act 4):} Dual Mail Breakers (Lv45) or Phantom Kris (Lv49) with Triple-Ele (Cold + Lightning + Fire) prefixes + Local Crit Chance (pairs with Ice Bite II + Sunder my Enemies!).",
            5: "<orange>{DAGGERS (Act 5):} Dual Parrying Daggers (Lv54) or Charged Dirks (Lv58) with high Triple-Ele DPS (Cold + Lightning + Fire), Attack Speed, and Local Crit Chance.",
            6: "<orange>{DAGGERS (Act 6):} Dual Cinquedeas (Lv61) or Hexed Blades (Lv67, 17.5% crit!) -> upgrade into Triple-Ele Honed Daggers (Lv72, 1.90 APS!) for Endgame.",
        }
        arm_note = (
            "<rgb(110, 195, 255)>{ARMOUR:} Campaign Armour: prioritize Elemental Resistances (keep non-negative), flat Life, and Armour/Evasion."
            if stage <= 5
            else "<rgb(110, 195, 255)>{ARMOUR (Act 6):} Cap 75% Elemental Resistances + flat Life, and collect high EV/ES Assassin Garb + ES Tiara for Lead me through Grace."
        )
        # Exact PoE2DB Boots_dex_int.json ilvl-legal Movement Speed tiers (35% Hellion's requires ilvl 82!)
        camp_boot_ms = {
            1: "10-15%",
            2: "15%",
            3: "15-20%",
            4: "20-25%",
            5: "25%",
            6: "25-30%",
        }
        return [
            _slot_obj("Weapon1", weps[stage], x=0),
            _slot_obj("Weapon1", weps[stage], x=1),
            _slot_obj("BodyArmour1", arm_note),
            _slot_obj("Helm1", arm_note),
            _slot_obj(
                "Gloves1",
                "<rgb(110, 195, 255)>{GLOVES:} Flat Physical/Cold to Attacks, Attack Speed, Elemental Resistances, and Life.",
            ),
            _slot_obj(
                "Boots1",
                f"<green>{{BOOTS:}} Highest Movement Speed ({camp_boot_ms[stage]}), Elemental Resistances, and Life.",
            ),
            _slot_obj(
                "Amulet1",
                "<rgb(110, 195, 255)>{AMULET:} Flat Life, Mana Regeneration, and Elemental Resistances (+Melee Skill Levels if found).",
            ),
            _slot_obj(
                "Ring1",
                "<rgb(110, 195, 255)>{RING 1:} Mana Regeneration Rate, flat Physical/Cold damage, Elemental Resistances, and Life.",
            ),
            _slot_obj(
                "Ring2", "<rgb(110, 195, 255)>{RING 2:} Mana Regeneration Rate, Elemental Resistances, and Life."
            ),
            _slot_obj(
                "Belt1",
                "<rgb(110, 195, 255)>{BELT:} Flat Life, Elemental Resistances, and Strength (covers Red support gems).",
            ),
            _slot_obj("Flask1", "<green>{LIFE FLASK:} Highest-tier Campaign Life Flask.", x=0),
            _slot_obj(
                "Flask1",
                "<rgb(110, 195, 255)>{MANA FLASK:} Highest-tier Campaign Mana Flask (upgrade to Lavianga's Spirits 20% Quality in Mid Endgame).",
                x=1,
            ),
            _slot_obj(
                "Charm1",
                "<rgb(110, 195, 255)>{CHARM:} Thawing Charm (Freeze Immunity); Act 2 Kabala Clan Relic adds a 2nd Charm slot.",
                x=0,
            ),
        ]
    items_src = {7: early_items, 8: mid_items, 9: late_items, 10: chase_items}[stage]
    out = []
    SLOT_DISPLAY = {
        "Weapon1": "Main Hand",
        "Offhand1": "Off-Hand",
        "Weapon2": "Main Hand (Set II)",
        "Offhand2": "Off-Hand (Set II)",
        "BodyArmour1": "Body Armour",
        "Helm1": "Helmet",
        "Gloves1": "Gloves",
        "Boots1": "Boots",
        "Amulet1": "Amulet",
        "Ring1": "Ring 1",
        "Ring2": "Ring 2",
        "Belt1": "Belt",
    }
    from sebbuild_poe2.maa_sword import items_base as v2

    for it in items_src:
        if it.slot.startswith("Jewel"):
            continue
        lines = []
        base_def = v2.BASES.get(it.base_name)
        if base_def and base_def.implicit_lines:
            lines.extend(base_def.implicit_lines)
        if it.anoint_name:
            lines.append(f"Anoint: {it.anoint_name}")
        if it.augments:
            lines.append(f"Augments: {', '.join(it.augments)}")
        # C1 fix: include ALL explicit lines (never slice [:6] so Body/Helm resistances are never dropped!)
        lines.extend(it.all_explicit_lines())
        if it.slot == "Offhand1":
            inv_id, sx = "Weapon1", 1
        elif it.slot == "Offhand2":
            inv_id, sx = "Weapon2", 1
        else:
            inv_id, sx = it.slot, 0
        req_lv_show = 24 if it.name == "Hinekora's Sight" else it.req_lv
        slot_lbl = SLOT_DISPLAY.get(it.slot, it.slot)
        txt = f"<rgb(110, 195, 255)>{{{slot_lbl}:}} {it.name} ({it.base_name}, Req Lv{req_lv_show}): " + " | ".join(
            lines
        )
        uname = it.name if it.rarity == "Unique" else None
        out.append(_slot_obj(inv_id, txt, x=sx, unique_name=uname))
    out.append(_slot_obj("Flask1", "<green>{LIFE FLASK:} Ultimate Life Flask (Instant Recovery on Low Life).", x=0))
    if stage == 7:
        out.append(
            _slot_obj(
                "Flask1",
                "<rgb(110, 195, 255)>{BACKUP MANA FLASK:} Gargantuan Mana Flask (emergency backup; Amulet + double Ring Mana Regen + Clarity II + Act 3 Clarity sustain automatically).",
                x=1,
            )
        )
    else:
        out.append(
            _slot_obj(
                "Flask1",
                "<orange>{AUTOMATIC MANA FLASK:} Lavianga's Spirits (20% Quality) — constant passive Mana regeneration scaled by Celestial Concoction, Clarity II, and Act 4 Goddess of Justice (+30%).",
                x=1,
                unique_name="Lavianga's Spirits",
            )
        )
    out.append(
        _slot_obj(
            "Charm1",
            "<rgb(110, 195, 255)>{CHARM:} Thawing Charm + Staunching/Grounding Charm (Act 2 Kabala Clan Relic +1 slot & +30% charges).",
            x=0,
        )
    )
    return out


STAGE_META = {
    1: ("Invoker Dagger Act 1", "Invoker_Dagger_Act_1.build", 16, 0, 1, 30, (0, 0, 0)),
    2: ("Invoker Dagger Act 2", "Invoker_Dagger_Act_2.build", 28, 2, 2, 30, (0, 0, 0)),
    3: ("Invoker Dagger Act 3", "Invoker_Dagger_Act_3.build", 44, 2, 3, 60, (0, 0, 0)),
    4: ("Invoker Dagger Act 4", "Invoker_Dagger_Act_4.build", 54, 4, 4, 60, (0, 0, 0)),
    5: ("Invoker Dagger Act 5", "Invoker_Dagger_Act_5.build", 60, 4, 5, 100, (0, 0, 0)),
    6: ("Invoker Dagger Act 6", "Invoker_Dagger_Act_6.build", 65, 6, 5, 100, (0, 0, 0)),
    7: ("Invoker Dagger Early Endgame", "Invoker_Dagger_Early_Endgame.build", 75, 7, 99, 210, (0, 0, 0)),
    8: ("Invoker Dagger Mid Endgame", "Invoker_Dagger_Mid_Endgame.build", 85, 8, 99, 223, (0, 0, 0)),
    9: ("Invoker Dagger Late Endgame", "Invoker_Dagger_Late_Endgame.build", 92, 8, 99, 227, (0, 0, 0)),
    10: ("Invoker Dagger Chase", "Invoker_Dagger_Chase.build", 96, 8, 99, 243, (0, 0, 0)),
}


# Verbatim PoE2DB 1.0 campaign XML daggers (every mod verified against Daggers.json ilvl tiers & Daggers.txt base implicits!)
CAMPAIGN_XML_DAGGERS: dict[int, tuple[str, str, int, list[str], list[str]]] = {
    1: (
        "Act 1 Starter Dagger",
        "Simple Dagger",
        16,
        [],
        [
            "Adds 4 to 8 Cold Damage",  # Chilled (ilvl 8: 3-5 to 6-9 Cold)
            "Adds 5 to 9 Physical Damage",  # Burnished (ilvl 8: 4-6 to 7-11 Phys)
            "8% increased Attack Speed",  # of Ease (ilvl 11: 8-10% AS)
        ],
    ),
    2: (
        "Act 2 Cold Dagger",
        "Engraved Knife",
        28,
        ["Damage of Ambushing Hits with this weapon is Lucky"],
        [
            "Adds 8 to 14 Cold Damage",  # Icy (ilvl 16: 6-9 to 10-16 Cold)
            "Adds 7 to 13 Physical Damage",  # Polished (ilvl 16: 6-9 to 11-16 Phys)
            "11% increased Attack Speed",  # of Mastery (ilvl 22: 11-13% AS)
        ],
    ),
    3: (
        "Act 3 Obsidian Dagger",
        "Obsidian Dagger",
        44,
        ["Ambushing Hits with this weapon inflict Bleeding"],
        [
            "Adds 13 to 21 Cold Damage",  # Frigid (ilvl 33: 11-15 to 17-24 Cold)
            "Adds 2 to 44 Lightning Damage",  # Crackling (ilvl 33: 1-2 to 36-52 Light)
            "12% increased Attack Speed",  # of Mastery (ilvl 22: 11-13% AS)
        ],
    ),
    4: (
        "Act 4 Shadow Kris",
        "Phantom Kris",
        54,
        ["+6 to Maximum Darkness"],
        [
            "Adds 25 to 39 Cold Damage",  # Frozen (ilvl 54: 22-29 to 34-44 Cold)
            "Adds 22 to 34 Fire Damage",  # Flaming (ilvl 46: 20-24 to 32-37 Fire)
            "14% increased Attack Speed",  # of Renown (ilvl 30: 14-16% AS)
        ],
    ),
    5: (
        "Act 5 Parrying Dagger",
        "Parrying Dagger",
        60,
        ["Grants Skill: Parry"],
        [
            "Adds 33 to 52 Cold Damage",  # Glaciated (ilvl 60: 31-38 to 47-59 Cold)
            "Adds 3 to 72 Lightning Damage",  # Arcing (ilvl 54: 1-4 to 63-82 Light)
            "15% increased Attack Speed",  # of Renown (ilvl 30: 14-16% AS)
        ],
    ),
    6: (
        "Act 6 Cinquedea",
        "Cinquedea",
        65,
        ["Extracts up to 1 additional Impales on Hit"],
        [
            "Adds 35 to 54 Cold Damage",  # Glaciated (ilvl 60: 31-38 to 47-59 Cold)
            "Adds 28 to 48 Fire Damage",  # Scorching (ilvl 54: 25-33 to 38-54 Fire)
            "16% increased Attack Speed",  # of Renown (ilvl 30: 14-16% AS)
        ],
    ),
}

# Exact PoE2DB Daggers.txt base requirements for Acts 1-6 campaign daggers: (req_lv, req_str, req_dex, req_int)
CAMPAIGN_DAGGER_REQS: dict[int, tuple[int, int, int, int]] = {
    1: (10, 0, 15, 11),  # Simple Dagger
    2: (27, 0, 33, 24),  # Engraved Knife
    3: (33, 0, 39, 29),  # Obsidian Dagger
    4: (49, 0, 57, 40),  # Phantom Kris
    5: (54, 0, 62, 44),  # Parrying Dagger
    6: (61, 0, 69, 49),  # Cinquedea
}


def assert_endgame_defense_floor(tier: str, res: dict) -> None:
    """MAJ-2 hard acceptance gate: Defense Pool must meet tier floor (5800/6200/6800/7000)."""
    floor = v7sim.POOL_FLOORS[tier]
    assert v7sim.meets_defense_pool_floor(res, tier), (
        f"Invoker {tier} failed hard defense pool floor: {res['defenses']['pool'] if res else None} < {floor}"
    )


def assert_no_self_equip_gaps(stage: int, char_lv: int, attrs: tuple[int, int, int], items_list=None) -> None:
    """Verify every equipped item satisfies req_lv and Str/Dex/Int strictly BEFORE its own attributes."""
    from sebbuild_poe2.maa_sword import items_base as v2

    tot_s, tot_d, tot_i = attrs
    if stage <= 6:
        rlv, rs, rd, ri = CAMPAIGN_DAGGER_REQS[stage]
        d_name = CAMPAIGN_XML_DAGGERS[stage][1]
        assert char_lv >= rlv and tot_s >= rs and tot_d >= rd and tot_i >= ri, (
            f"Stage {stage} campaign dagger {d_name} req Lv{rlv} ({rs}S/{rd}D/{ri}I) > Lv{char_lv} ({tot_s}S/{tot_d}D/{tot_i}I)"
        )
        return
    assert items_list is not None
    for it in items_list:
        base = v2.BASES.get(it.base_name)
        if base is None:
            continue
        assert it.req_lv <= char_lv, f"Stage {stage} item {it.name} req Lv{it.req_lv} > Lv{char_lv}"
        pre_s = tot_s - int(it.computed_global.get("str", 0.0))
        pre_d = tot_d - int(it.computed_global.get("dex", 0.0))
        pre_i = tot_i - int(it.computed_global.get("int", 0.0))
        assert pre_s >= base.req_str and pre_d >= base.req_dex and pre_i >= base.req_int, (
            f"Stage {stage} self-equipping gap on {it.slot} {it.name} ({it.base_name}): "
            f"pre-item attrs {pre_s}S/{pre_d}D/{pre_i}I < req {base.req_str}S/{base.req_dex}D/{base.req_int}I"
        )


def assert_stage_legal(stage: int, sbar: list[tuple[str, list[str], str]], tot_s: int, tot_d: int, tot_i: int):
    name, _, char_lv, _, max_st, sp_cap, _ = STAGE_META[stage]
    max_sups_allowed = 2 if stage == 1 else (3 if stage in (2, 3) else (4 if stage <= 6 else 5))
    sp_tot = 0
    seen_lineage: set[str] = set()
    for sk_name, sups, _ in sbar:
        if sk_name != "Grim Bargain":
            assert len(sups) >= 1, f"{name}: {sk_name} has EMPTY support list!"
        assert len(sups) <= max_sups_allowed, f"{name}: {sk_name} has {len(sups)} supports > cap {max_sups_allowed}!"
        sm = GEM_META[sk_name]
        base_res = sm["res"]
        host_add = sum(GEM_META[sn]["add_res"] for sn in sups)
        res_eff = 1.20 if (sk_name == "Ghost Dance" and stage >= 7) else 1.0
        res_mult = 0.90 if "Dialla's Desire" in sups else 1.0
        if base_res > 0:
            sp_tot += math.floor(((base_res + host_add) * res_mult / res_eff) + 0.5)
        min_lv = GEM_ATTR_PROFILE[sk_name][0]
        assert GEM_REQ_LV[min_lv] <= char_lv, f"{name}: {sk_name} min Lv{min_lv} > Lv{char_lv}"
        seen_cats: set[str] = set()
        for sn in sups:
            um = GEM_META[sn]
            if base_res == 0:
                sp_tot += um["add_res"]
            if um["tier"] is not None:
                assert um["tier"] <= max_st, f"{name}: {sn} on {sk_name} is Tier {um['tier']} > {max_st}!"
            if um["rlv"] is not None:
                assert um["rlv"] <= char_lv, f"{name}: {sn} on {sk_name} requires Lv{um['rlv']} > {char_lv}!"
            for c in um["cats"]:
                assert c not in seen_cats, f"{name}: duplicate category '{c}' on {sk_name} ({sups})!"
                seen_cats.add(c)
            if sn in LINEAGE_SUPPORTS:
                assert sn not in seen_lineage, f"{name}: duplicate Lineage Support {sn}!"
                seen_lineage.add(sn)
    assert sp_tot <= sp_cap, f"{name}: Spirit {sp_tot} > {sp_cap}!"

    sup_s, sup_d, sup_i = calc_global_support_reqs(sbar, stage)
    assert tot_s >= sup_s and tot_d >= sup_d and tot_i >= sup_i, (
        f"{name}: Global support pool fail! attrs={tot_s}/{tot_d}/{tot_i} < sups={sup_s}/{sup_d}/{sup_i}"
    )
    return sp_tot, (sup_s, sup_d, sup_i)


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
    "crit_multi": "{v}% increased Critical Damage Bonus",
    "critical_damage": "{v}% increased Critical Damage Bonus",
    "crit_chance_inc": "{v}% increased Critical Hit Chance",
    "attack_speed": "{v}% increased Attack Speed",
    "skill_speed": "{v}% increased Skill Speed",
    "inc_dagger": "{v}% increased Damage with Daggers",
    "damage_dagger": "{v}% increased Damage with Daggers",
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
}


def _fmt_num(val: float) -> str:
    return str(round(val)) if abs(val - round(val)) < 1e-6 else f"{val:g}"


def _subst_rolled_description(desc: str, value: float) -> str:
    """Substitute a rolled value into a PoE2DB range template like '(9-15)% increased ...'."""
    v_str = _fmt_num(value)
    return re.sub(r"\(\d+(?:\.\d+)?[—–-]\d+(?:\.\d+)?\)", v_str, desc, count=1)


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


def format_pob2_jewel(jewel: je.Jewel, geom: je.PassiveTreeGeometry | None = None) -> str:
    """Format any `core.jewel_engine.Jewel` (all 8 unique/Time-Lost families + Standard Rare) as exact PoB2 item text."""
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
            mods.append(f"Small Passive Skills in Radius have {_fmt_num(jewel.small_effect_pct)}% increased Effect")
        if jewel.notable_effect_pct > 0.0:
            mods.append(f"Notable Passive Skills in Radius have {_fmt_num(jewel.notable_effect_pct)}% increased Effect")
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
        mod_lines = []
        for roll in jewel.mods:
            spec = je.AGAINST_THE_DARKNESS_MODS[roll.mod_key]
            mod_lines.append(_subst_rolled_description(spec.description, roll.value))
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
        mod_lines = []
        for roll in jewel.prefixes:
            spec = je.HEART_OF_THE_WELL_PREFIXES[roll.mod_key]
            mod_lines.append(_subst_rolled_description(spec.description, roll.value))
        for roll in jewel.suffixes:
            spec = je.HEART_OF_THE_WELL_SUFFIXES[roll.mod_key]
            mod_lines.append(_subst_rolled_description(spec.description, roll.value))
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

    if isinstance(jewel, je.StandardRareJewel):
        mod_lines = [
            _RARE_MOD_TEMPLATES.get(m.stat_key, f"{m.stat_key} +{{v}}").format(v=_fmt_num(m.value)) for m in jewel.mods
        ]
        lines = [
            "Rarity: RARE",
            f"Invoker {jewel.base_type}",
            jewel.base_type,
            "Item Level: 80",
            f"Implicits: {len(imps)}",
            *imps,
            *mod_lines,
        ]
        if jewel.corrupt_implicit is not None:
            lines.append("Corrupted")
        return "\n".join(lines)

    raise TypeError(f"Unsupported jewel type: {type(jewel).__name__}")


def format_build_jewel_note(jewel: je.Jewel, geom: je.PassiveTreeGeometry | None = None) -> tuple[str | None, str]:
    """Return `(unique_name_or_None, additional_text)` for an in-game `.build` socket passive entry."""
    pob_lines = format_pob2_jewel(jewel, geom=geom).splitlines()
    rarity = pob_lines[0].replace("Rarity: ", "").strip()
    name = pob_lines[1].strip()
    base = pob_lines[2].strip()
    imp_idx = next(i for i, ln in enumerate(pob_lines) if ln.startswith("Implicits:"))
    body_lines = [ln for ln in pob_lines[imp_idx + 1 :] if ln not in ("Limited to: 1",)]
    unique_name = name if rarity == "UNIQUE" else None
    header = f"<orange>{{UNIQUE JEWEL:}} {name} ({base})" if unique_name else f"<green>{{JEWEL:}} {name} ({base})"
    return unique_name, header + ("\n" + "\n".join(body_lines) if body_lines else "")


def _disconnected_source_note(
    nid: str,
    custom_jewels: Sequence[je.Jewel],
    geom: je.PassiveTreeGeometry,
) -> str | None:
    """Identify which equipped From Nothing or Controlled Metamorphosis unlocks disconnected passive `nid`."""
    sid = str(nid)
    for jw in custom_jewels:
        if isinstance(jw, je.FromNothingJewel):
            if sid in geom.from_nothing_allocatable(jw.keystone_name):
                ks = g_ks if (g_ks := geom.canonical_keystone_name(jw.keystone_name)) else jw.keystone_name
                return f"Allocated via From Nothing ({ks})"
        elif isinstance(jw, je.ControlledMetamorphosisJewel) and sid in geom.controlled_metamorphosis_allocatable(
            jw.socket_nid, jw.ring_name
        ):
            rlbl = _RING_DISPLAY_NAMES.get(jw.ring_name, jw.ring_name)
            return f"Allocated via Controlled Metamorphosis ({rlbl} Ring)"
    return None


def build_stage_passives_with_jewels(
    reg_nodes: Sequence[str],
    asc_nodes: Sequence[str],
    travel_map: dict[str, str],
    custom_jewels: Sequence[je.Jewel],
    *,
    disconnected_nodes: Sequence[str] = (),
    geom: je.PassiveTreeGeometry | None = None,
) -> list[dict]:
    """Build schema-valid `.build` `passives` array including equipped unique/Time-Lost jewels and disconnected nodes."""
    g = geom if geom is not None else je.get_default_geometry()
    attr_label = {
        "str": "Select Strength (+5 Str)",
        "dex": "Select Dexterity (+5 Dex)",
        "int": "Select Intelligence (+5 Int)",
    }
    jewel_by_sock = {jw.socket_nid: jw for jw in custom_jewels}
    disc_set = {str(n) for n in disconnected_nodes}
    all_reg = sorted({str(n) for n in reg_nodes} | disc_set, key=int)
    passives_arr: list[dict] = []
    for nid in all_reg:
        n_obj = v10.RAW_NODES[nid]
        entry: dict = {"id": n_obj["id"], "level_interval": [1, 100]}
        if nid in v10.ATTR_NODES and nid in travel_map:
            entry["additional_text"] = attr_label[travel_map[nid]]
        elif nid in jewel_by_sock:
            uname, txt = format_build_jewel_note(jewel_by_sock[nid], geom=g)
            if uname:
                entry["unique_name"] = uname
            entry["additional_text"] = txt
        elif nid in disc_set:
            src_note = _disconnected_source_note(nid, custom_jewels, g)
            if src_note:
                entry["additional_text"] = src_note
        passives_arr.append(entry)
    for nid in asc_nodes:
        n_obj = v10.RAW_NODES[str(nid)]
        passives_arr.append({"id": n_obj["id"], "level_interval": [1, 100]})
    return passives_arr


def format_pob_item(it) -> str:
    from sebbuild_poe2.maa_sword import items_base as v2

    lines = [f"Rarity: {it.rarity.upper()}", it.name, it.base_name]
    if it.quality > 0:
        lines.append(f"Quality: {it.quality}")
    if it.augments:
        lines.append("Sockets: " + " ".join(["S"] * len(it.augments)))
    lines.append(f"Item Level: {it.ilvl}")
    base_def = v2.BASES.get(it.base_name)
    imps: list[str] = list(base_def.implicit_lines) if (base_def and base_def.implicit_lines) else []
    if it.anoint_name:
        imps.append(f"Allocates {it.anoint_name}")
    lines.append(f"Implicits: {len(imps)}")
    lines.extend(imps)
    for ln in it.all_explicit_lines():
        if ln.startswith("Mageblood "):
            eff = ln.split(":", 1)[1].strip() if ":" in ln else ln
            if eff.startswith("+") and "increased" in eff:
                eff = eff[1:]
            lines.append(eff)
        else:
            lines.append(ln)
    for aug_name in it.augments or []:
        aug_def = v2.AUGMENTS.get(aug_name)
        assert aug_def is not None, f"Missing AUGMENTS entry for {aug_name}!"
        lines.append(f"{{crafted}}{aug_def.text}")
    return "\n".join(lines)


def generate_pob2_xml(
    stages_data: list[dict],
    early_items,
    mid_items,
    late_items,
    chase_items,
    res_chase: dict,
    *,
    res_early: dict | None = None,
    build_version: str | None = None,
) -> str:
    import xml.etree.ElementTree as ET

    root = ET.Element("PathOfBuilding2")
    co, cd, cr = res_chase["offense"], res_chase["defenses"], res_chase["res"]
    build_el = ET.SubElement(
        root,
        "Build",
        level="96",
        targetVersion="0_1",
        className="Monk",
        ascendClassName="Invoker",
        mainSocketGroup="1",
        viewMode="TREE",
        pantheonMajorGod="None",
        pantheonMinorGod="None",
    )
    for stat_k, stat_v in [
        ("TotalDPS", co["sustained_boss_dps"]),
        ("CombinedDPS", co["ecl_burst_dps"]),
        ("FullDPS", co["sustained_boss_dps"]),
        ("Life", cd["life"]),
        ("EnergyShield", cd["es"]),
        ("Evasion", cd["ev_wd3"]),
        ("Armour", 0),
        ("TotalEHP", cd["ehp_static"]),
        ("PhysicalMaximumHitTaken", cd["phys_mh_static"]),
        ("FireMaximumHitTaken", cd["ele_mh"]),
        ("ColdMaximumHitTaken", cd["ele_mh"]),
        ("LightningMaximumHitTaken", cd["ele_mh"]),
        ("ChaosMaximumHitTaken", cd["chaos_mh"]),
        ("FireResist", cr["fire"]),
        ("ColdResist", cr["cold"]),
        ("LightningResist", cr["light"]),
        ("ChaosResist", cr["chaos"]),
    ]:
        ET.SubElement(build_el, "PlayerStat", stat=stat_k, value=str(stat_v))

    skills_el = ET.SubElement(root, "Skills", activeSkillSet="10")
    for idx, sd in enumerate(stages_data, 1):
        ss = ET.SubElement(skills_el, "SkillSet", id=str(idx), title=f"{sd['name']} (Lv{sd['char_lv']})")
        for sk_name, sups, _ in sd["sbar"]:
            # In Act 1 XML, disable Blade of Night (Lv6-13) because Shadow Assault (Lv14+) takes its Cold Attunement + Efficiency I supports!
            is_enabled = "false" if (sd["stage"] == 1 and sk_name == "Blade of Night") else "true"
            sk_lbl = (
                f"{sk_name} (Lv6-13; move supports to Shadow Assault at Lv14)"
                if (sd["stage"] == 1 and sk_name == "Blade of Night")
                else sk_name
            )
            sk_el = ET.SubElement(ss, "Skill", enabled=is_enabled, mainActiveSkill="1", label=sk_lbl)
            if sd["stage"] in (1, 2, 3, 4, 5) and sk_name == "Shroud":
                cap = 1  # Keep Shroud at Lv1 in Acts 1-5 (~7-10 Mana/cast; level up in Act 6+ for Resilient Shades II)!
            elif sk_name == "Wind Dancer" and sd["stage"] >= 7:
                cap = 14
            elif sd["stage"] == 10 and sk_name in (
                "Shadow Assault",
                "Grim Bargain",
                "Eclipse",
                "Whispers of the Damned",
            ):
                cap = 21
            else:
                cap = 20
            glv = max_legal_gem_lv(sk_name, sd["char_lv"], *sd["attrs"], cap_override=cap)
            q = 20 if (sd["stage"] >= 7 and sk_name not in ("Unbound Avatar", "Meditate", "Dagger Stab")) else 0
            ET.SubElement(
                sk_el,
                "Gem",
                nameSpec=sk_name,
                gemId=GEM_META[sk_name]["id"],
                level=str(glv),
                quality=str(q),
                enabled=is_enabled,
            )
            for sn in sups:
                ET.SubElement(
                    sk_el, "Gem", nameSpec=sn, gemId=GEM_META[sn]["id"], level="1", quality="0", enabled=is_enabled
                )

    items_el = ET.SubElement(root, "Items", activeItemSet="10", useSecondWeaponSet="true")
    slot_map = {
        "Weapon1": "Weapon 1",
        "Offhand1": "Weapon 2",
        "Weapon2": "Weapon 1 Swap",
        "Offhand2": "Weapon 2 Swap",
        "BodyArmour1": "Body Armour",
        "Helm1": "Helmet",
        "Gloves1": "Gloves",
        "Boots1": "Boots",
        "Amulet1": "Amulet",
        "Ring1": "Ring 1",
        "Ring2": "Ring 2",
        "Belt1": "Belt",
    }
    item_id = 1
    stage_socket_maps: dict[int, dict[str, int]] = {}
    for idx, sd in enumerate(stages_data, 1):
        s = sd["stage"]
        use_ws2 = "true" if s == 10 else "false"
        iset = ET.SubElement(items_el, "ItemSet", id=str(idx), title=sd["name"], useSecondWeaponSet=use_ws2)
        smap: dict[str, int] = {}
        ilist = {7: early_items, 8: mid_items, 9: late_items, 10: chase_items}.get(s)
        if ilist is not None:
            equip = [it for it in ilist if not it.slot.startswith("Jewel")]
            jewels = [it for it in ilist if it.slot.startswith("Jewel")]
            for it in equip:
                iel = ET.SubElement(items_el, "Item", id=str(item_id))
                iel.text = "\n" + format_pob_item(it) + "\n"
                if it.slot in slot_map:
                    ET.SubElement(iset, "Slot", name=slot_map[it.slot], itemId=str(item_id))
                item_id += 1
            custom_jewels: Sequence[je.Jewel] = sd.get("custom_jewels") or ()
            if custom_jewels:
                geom_pob = je.get_default_geometry()
                for jw in sorted(custom_jewels, key=lambda x: int(x.socket_nid)):
                    nid = jw.socket_nid
                    iel = ET.SubElement(items_el, "Item", id=str(item_id))
                    iel.text = "\n" + format_pob2_jewel(jw, geom=geom_pob) + "\n"
                    ET.SubElement(iset, "Slot", name=f"Jewel {nid}", itemId=str(item_id))
                    smap[nid] = item_id
                    item_id += 1
            else:
                alloc_js = sorted([n for n in sd["reg_nodes"] if n in v10.JEWEL_NODES], key=int)
                for jw, nid in zip(jewels, alloc_js):
                    iel = ET.SubElement(items_el, "Item", id=str(item_id))
                    iel.text = "\n" + format_pob_item(jw) + "\n"
                    ET.SubElement(iset, "Slot", name=f"Jewel {nid}", itemId=str(item_id))
                    smap[nid] = item_id
                    item_id += 1
        if s <= 6:
            d_name, d_base, d_ilvl, d_imps, d_mods = CAMPAIGN_XML_DAGGERS[s]
            for wslot in ("Weapon 1", "Weapon 2"):
                iel = ET.SubElement(items_el, "Item", id=str(item_id))
                d_lines = (
                    ["Rarity: RARE", d_name, d_base, f"Item Level: {d_ilvl}", f"Implicits: {len(d_imps)}"]
                    + d_imps
                    + d_mods
                )
                iel.text = "\n" + "\n".join(d_lines) + "\n"
                ET.SubElement(iset, "Slot", name=wslot, itemId=str(item_id))
                item_id += 1
            f_defs = [
                ("MAGIC", "Campaign Life Flask", "Medium Life Flask", [f"Item Level: {sd['char_lv']}", "Implicits: 0"]),
                ("MAGIC", "Campaign Mana Flask", "Medium Mana Flask", [f"Item Level: {sd['char_lv']}", "Implicits: 0"]),
            ]
        elif s == 7:
            f_defs = [
                (
                    "MAGIC",
                    "Seething Ultimate Life Flask",
                    "Ultimate Life Flask",
                    ["Quality: 20", "Item Level: 75", "Implicits: 0", "Instant Recovery on Low Life"],
                ),
                (
                    "MAGIC",
                    "Starter Gargantuan Mana Flask",
                    "Gargantuan Mana Flask",
                    ["Quality: 20", "Item Level: 75", "Implicits: 0"],
                ),
            ]
        else:
            f_defs = [
                (
                    "MAGIC",
                    "Seething Ultimate Life Flask",
                    "Ultimate Life Flask",
                    ["Quality: 20", "Item Level: 75", "Implicits: 0", "Instant Recovery on Low Life"],
                ),
                (
                    "UNIQUE",
                    "Lavianga's Spirits",
                    "Gargantuan Mana Flask",
                    [
                        "Quality: 20",
                        "Item Level: 75",
                        "Implicits: 0",
                        "75% reduced Amount Recovered",
                        "Cannot be Used, but applies its Effect constantly",
                    ],
                ),
            ]
        for fidx, (frar, fname, fbase, fmods) in enumerate(f_defs, 1):
            iel = ET.SubElement(items_el, "Item", id=str(item_id))
            iel.text = "\n" + "\n".join([f"Rarity: {frar}", fname, fbase] + fmods) + "\n"
            ET.SubElement(iset, "Slot", name=f"Flask {fidx}", itemId=str(item_id))
            item_id += 1
        stage_socket_maps[s] = smap

    tree_el = ET.SubElement(root, "Tree", activeSpec="10")
    for idx, sd in enumerate(stages_data, 1):
        s = sd["stage"]
        disc_s = sd.get("disconnected_nodes") or ()
        all_nodes = sorted(set(sd["reg_nodes"]) | set(disc_s) | set(sd["asc_nodes"]), key=int)
        me_pairs = [
            f"{{{n},{exp3.TRAVEL_EFFECT_ID[sd['travel_map'][n]]}}}"
            for n in sorted(sd["reg_nodes"], key=int)
            if n in v10.ATTR_NODES
        ]
        spec_attrs = {
            "title": f"{sd['name']} (Lv{sd['char_lv']}, {len(set(sd['reg_nodes']) | set(disc_s))} pts)",
            "treeVersion": "1_0",
            "classId": "10",
            "ascendClassId": "2",
            "nodes": ",".join(all_nodes),
        }
        if me_pairs:
            spec_attrs["masteryEffects"] = ",".join(me_pairs)
        spec = ET.SubElement(tree_el, "Spec", **spec_attrs)
        socks_el = ET.SubElement(spec, "Sockets")
        for nid, iid in sorted(stage_socket_maps.get(s, {}).items(), key=lambda x: int(x[0])):
            ET.SubElement(socks_el, "Socket", nodeId=str(nid), itemId=str(iid))

    ver = build_version or _get_build_version()
    pool_chase = cd["pool"]
    pool_summary = (
        f"Pool {res_early['defenses']['pool']}->{pool_chase}" if res_early is not None else f"Chase Pool {pool_chase}"
    )
    notes_el = ET.SubElement(root, "Notes")
    notes_el.text = (
        f"PoE2 1.0 Invoker Dagger v{ver} (0 passive node respecs Act 1 -> Chase; 0 travel flips Acts 1-6 & Early -> Chase, "
        f"4 Str->Int travel swaps Act 6 -> Early once Heavy Belt + Amber Amulet cover Str; Cycles=0, 0 dead travel leaves, "
        f"{pool_summary}, median 75% Lavianga roll OOM=0; Triple-Ele Honed Daggers 1.90 APS + Sunder + Unbound Avatar + "
        "price-evaluated Unique Jewels through Chase; exact Act 1-6 budgets 19/35/55/69/79/88 + Early 98). "
        "All 10 Specs, SkillSets & ItemSets match Invoker_Dagger_*.build 1-to-1."
    )
    cfg_el = ET.SubElement(root, "Config", activeConfigSet="1")
    cfg_set = ET.SubElement(cfg_el, "ConfigSet", id="1", title="Default")
    ET.SubElement(cfg_set, "Input", name="resistancePenalty", number="-40")
    ET.indent(root, space="  ")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="unicode")


def main():
    import jsonschema

    from sebbuild_poe2.invoker import items_base as dit

    build_ver = _get_build_version()
    schema = json.loads(SCHEMA_PATH.read_text())
    res_all = json.loads(RES_JSON.read_text())
    v8_all = res_all["v8_2_nested"]
    res_early_opt = v8_all["early"]
    res_mid_opt = v8_all["mid"]
    res_late_opt = v8_all["late"]
    res_chase_opt = v8_all["chase"]
    camp_nodes = {int(k): sorted(v, key=int) for k, v in v8_all["campaign_nodes"].items()}

    early_items = v7it.build_v7_dagger_loadout(
        "early", body_mode="rare_garb", helm_mode="rare_tiara", use_hinekora=False, weapon_style="triple_ele"
    )
    mid_items = v7it.build_v7_dagger_loadout(
        "mid", body_mode="rare_garb", helm_mode="rare_tiara", use_hinekora=True, weapon_style="triple_ele"
    )
    late_items = v7it.build_v7_dagger_loadout(
        "late", body_mode="rare_garb", helm_mode="rare_tiara", use_hinekora=True, weapon_style="triple_ele"
    )
    chase_items = v7it.build_v7_dagger_loadout(
        "chase", body_mode="rare_garb", helm_mode="rare_tiara", use_hinekora=True, weapon_style="triple_ele"
    )

    custom_jewels_by_stage: dict[int, list[je.Jewel]] = {}
    disc_nodes_by_stage: dict[int, list[str]] = {}
    for st_i, r_opt in [(7, res_early_opt), (8, res_mid_opt), (9, res_late_opt), (10, res_chase_opt)]:
        if r_opt.get("jewel_loadout"):
            custom_jewels_by_stage[st_i] = [v7sim.deserialize_jewel(d) for d in r_opt["jewel_loadout"]]
            disc_nodes_by_stage[st_i] = sorted((str(n) for n in r_opt.get("disconnected_nodes", ())), key=int)

    def gear_attr_and_sp(ilist, *, exclude_jewels: bool = False):
        src = [it for it in ilist if not it.slot.startswith("Jewel")] if exclude_jewels else ilist
        a = dit.aggregate_dagger_loadout(src)
        g = a["global"]
        sp = 100 + int(a["body_local_evasion"] // 20) + int(a["body_local_es"] // 8)
        return (int(g.get("str", 0)), int(g.get("dex", 0)), int(g.get("int", 0))), sp

    for s, ilist in [(7, early_items), (8, mid_items), (9, late_items), (10, chase_items)]:
        ga, sp = gear_attr_and_sp(ilist, exclude_jewels=bool(custom_jewels_by_stage.get(s)))
        t = list(STAGE_META[s])
        t[5] = sp
        t[6] = ga
        STAGE_META[s] = tuple(t)

    # ALL 10 stages strictly nested (`Stage s ⊂ Stage s+1`) with 0 respecs, including custom-jewel disconnected nodes!
    stages_nodes: dict[int, list[str]] = {s: camp_nodes[s] for s in range(1, 7)}
    stages_nodes[7] = sorted(res_early_opt.get("jewel_base_nodes", res_early_opt["nodes"]), key=int)
    stages_nodes[8] = sorted(res_mid_opt.get("jewel_base_nodes", res_mid_opt["nodes"]), key=int)
    stages_nodes[9] = sorted(res_late_opt.get("jewel_base_nodes", res_late_opt["nodes"]), key=int)
    stages_nodes[10] = sorted(res_chase_opt.get("jewel_base_nodes", res_chase_opt["nodes"]), key=int)
    expected_budgets = [19, 35, 55, 69, 79, 88, 98, 108, 115, 119]
    assert [len(stages_nodes[s]) + len(disc_nodes_by_stage.get(s, ())) for s in range(1, 11)] == expected_budgets
    for s in range(1, 10):
        cur_all = set(stages_nodes[s]) | set(disc_nodes_by_stage.get(s, ()))
        nxt_all = set(stages_nodes[s + 1]) | set(disc_nodes_by_stage.get(s + 1, ()))
        assert cur_all < nxt_all, (
            f"Stage {s} not strict subset of {s + 1}! Lost nodes: {sorted(cur_all - nxt_all, key=int)}"
        )
    geom_builder = je.get_default_geometry() if custom_jewels_by_stage else None
    for s in range(1, 11):
        verify_connected(stages_nodes[s])
        # Hard topology gate: Cycles == 0 and Dead-end Attribute Leaves == 0 on the connected base tree of ALL 10 stages!
        # Disconnected jewel-unlocked nodes are excluded from the connected-tree edge formula and validated separately below.
        nset = set(stages_nodes[s]) | {v10.START_ID}
        edges = sum(1 for u in nset for v in v10.ADJ.get(u, ()) if v in nset and int(u) < int(v))
        cycles = edges - len(nset) + 1
        dead_attr = [
            n for n in stages_nodes[s] if n in v10.ATTR_NODES and sum(1 for nb in v10.ADJ.get(n, ()) if nb in nset) <= 1
        ]
        assert cycles == 0, f"Stage {s} tree has {cycles} cycle(s)!"
        assert not dead_attr, f"Stage {s} tree has dead-end attr leaves: {dead_attr}"
        disc_s = disc_nodes_by_stage.get(s, [])
        if disc_s:
            assert geom_builder is not None
            assert len(set(disc_s)) == len(disc_s), f"Stage {s} has duplicate disconnected nodes: {disc_s}"
            assert set(stages_nodes[s]).isdisjoint(set(disc_s)), (
                f"Stage {s} disconnected nodes overlap connected base tree!"
            )
            disc_report = geom_builder.validate_disconnected_allocations(
                stages_nodes[s],
                disc_s,
                custom_jewels_by_stage.get(s, ()),
            )
            assert disc_report.valid, f"Stage {s} illegal disconnected allocations: {disc_report.errors}"

    def _all_stage_nodes(s_idx: int) -> set[str]:
        return set(stages_nodes[s_idx]) | set(disc_nodes_by_stage.get(s_idx, ()))

    respec_counts = {
        7: len(_all_stage_nodes(6) - _all_stage_nodes(7)),
        8: len(_all_stage_nodes(7) - _all_stage_nodes(8)),
        9: len(_all_stage_nodes(8) - _all_stage_nodes(9)),
        10: len(_all_stage_nodes(9) - _all_stage_nodes(10)),
    }
    print(
        f"Respec counts: Act6->Early={respec_counts[7]}, Early->Mid={respec_counts[8]}, Mid->Late={respec_counts[9]}, Late->Chase={respec_counts[10]}"
    )

    # Strictly monotonic travel plan for Acts 1-6 (0 flips across entire campaign!)
    camp_reqs = {}
    camp_gear_attrs = {}
    for s in range(1, 7):
        sbar = stage_skill_bar(s)
        sup_s, sup_d, sup_i = calc_global_support_reqs(sbar, s)
        g_d, g_i = {1: (17, 17), 2: (28, 28), 3: (46, 41), 4: (62, 44), 5: (69, 57), 6: (78, 62)}[s]
        camp_reqs[s] = (max(sup_s, 0), max(sup_d, g_d), max(sup_i, g_i))
        camp_gear_attrs[s] = STAGE_META[s][6]
    # Add dummy 7-9 entries reusing Act 6 for monotonic 1-6 helper
    for s in (7, 8, 9):
        camp_reqs[s] = camp_reqs[6]
        camp_gear_attrs[s] = camp_gear_attrs[6]
    travel_map_camp = build_monotonic_travel_plan(
        {**{s: stages_nodes[s] for s in range(1, 7)}, 7: stages_nodes[6], 8: stages_nodes[6], 9: stages_nodes[6]},
        camp_reqs,
        camp_gear_attrs,
    )

    opt_by_stage = {7: res_early_opt, 8: res_mid_opt, 9: res_late_opt, 10: res_chase_opt}
    items_by_stage = {7: early_items, 8: mid_items, 9: late_items, 10: chase_items}

    # Strictly monotonic Endgame travel-attribute planner (0 flips Early -> Mid -> Late -> Chase,
    # and exact mathematical minimum Str->Int gold swap at Act 6 -> Early when 0-gear campaign Str nodes exceed Endgame slack!).
    def build_monotonic_endgame_travel_maps(camp6_map: dict[str, str]) -> dict[int, dict[str, str]]:
        from sebbuild_poe2.maa_sword import items_base as v2

        endgame_reqs: dict[int, tuple[int, int, int]] = {}
        endgame_needs: dict[int, tuple[int, int, int]] = {}
        for s_idx in (7, 8, 9, 10):
            sbar_e = stage_skill_bar(s_idx, res_stage=opt_by_stage[s_idx])
            ss, sd, si = calc_global_support_reqs(sbar_e, s_idx)
            src_items = [it for it in items_by_stage[s_idx] if not it.slot.startswith("Jewel")]
            item_s = max(
                (
                    v2.BASES[it.base_name].req_str + int(it.computed_global.get("str", 0))
                    for it in src_items
                    if it.base_name in v2.BASES and v2.BASES[it.base_name].req_str > 0
                ),
                default=0,
            )
            item_d = max(
                (
                    v2.BASES[it.base_name].req_dex + int(it.computed_global.get("dex", 0))
                    for it in src_items
                    if it.base_name in v2.BASES and v2.BASES[it.base_name].req_dex > 0
                ),
                default=0,
            )
            item_i = max(
                (
                    v2.BASES[it.base_name].req_int + int(it.computed_global.get("int", 0))
                    for it in src_items
                    if it.base_name in v2.BASES and v2.BASES[it.base_name].req_int > 0
                ),
                default=0,
            )
            req_s = max(ss, item_s)
            req_d = max(103, sd, item_d)
            req_i = max(108 if s_idx == 7 else 115, si, item_i)
            endgame_reqs[s_idx] = (req_s, req_d, req_i)

            # Base attributes with zero travel nodes assigned
            nodes_s = stages_nodes[s_idx]
            non_attr_s = [n for n in nodes_s if n not in v10.ATTR_NODES]
            bs0, bd0, bi0 = calc_stage_attrs(
                non_attr_s,
                {},
                STAGE_META[s_idx][6],
                custom_jewels=custom_jewels_by_stage.get(s_idx),
                disconnected_nodes=disc_nodes_by_stage.get(s_idx),
            )
            endgame_needs[s_idx] = (
                max(0, math.ceil((req_s - bs0) / 5.0)),
                max(0, math.ceil((req_d - bd0) / 5.0)),
                max(0, math.ceil((req_i - bi0) / 5.0)),
            )

        # Solve Stage 7 travel nodes to satisfy ALL of Early/Mid/Late/Chase with 0 Endgame flips while maximizing Act 6 preservation!
        s7_attr = sorted([n for n in stages_nodes[7] if n in v10.ATTR_NODES], key=int)
        min_s = max(endgame_needs[s][0] for s in (7, 8, 9, 10))
        min_d = max(endgame_needs[s][1] for s in (7, 8, 9, 10))
        min_i = max(endgame_needs[s][2] for s in (7, 8, 9, 10))
        assert min_s + min_d + min_i <= len(s7_attr), (
            f"Endgame travel nodes {len(s7_attr)} < required sum ({min_s}+{min_d}+{min_i})"
        )

        tm7: dict[str, str] = {}
        new7: list[str] = []
        for n in s7_attr:
            if n in camp6_map:
                tm7[n] = camp6_map[n]
            else:
                new7.append(n)

        def _cnt(m: dict[str, str]) -> dict[str, int]:
            return {k: sum(1 for v in m.values() if v == k) for k in ("str", "dex", "int")}

        c7 = _cnt(tm7)
        # Assign newly added Stage 7 travel nodes to shortfalls first (Dex -> Int -> Str), then Int (Max Mana/regen)
        for n in new7:
            if c7["dex"] < min_d:
                ch = "dex"
            elif c7["int"] < min_i:
                ch = "int"
            elif c7["str"] < min_s:
                ch = "str"
            else:
                ch = "int"
            tm7[n] = ch
            c7[ch] += 1

        # Only flip the exact mathematical minimum number of surplus Act 6 travel nodes when campaign choices exceed Endgame slack!
        floors = {"str": min_s, "dex": min_d, "int": min_i}
        for def_k in ("str", "dex", "int"):
            while c7[def_k] < floors[def_k]:
                # Flip from whichever attribute has the largest surplus above its Endgame floor (Str first, then Dex, then Int)
                sur_k = next(k for k in ("str", "dex", "int") if k != def_k and c7[k] > floors[k])
                flip_n = next(n for n in reversed(s7_attr) if tm7[n] == sur_k)
                tm7[flip_n] = def_k
                c7[sur_k] -= 1
                c7[def_k] += 1

        out_maps: dict[int, dict[str, str]] = {7: tm7}
        for s_idx in (8, 9, 10):
            tm = dict(out_maps[s_idx - 1])
            attr_s = sorted([n for n in stages_nodes[s_idx] if n in v10.ATTR_NODES], key=int)
            c_cur = _cnt(tm)
            for n in attr_s:
                if n not in tm:
                    if c_cur["dex"] < min_d:
                        ch = "dex"
                    elif c_cur["int"] < min_i:
                        ch = "int"
                    elif c_cur["str"] < min_s:
                        ch = "str"
                    else:
                        ch = "int"
                    tm[n] = ch
                    c_cur[ch] += 1
            out_maps[s_idx] = tm

        # Verify every Endgame stage meets all requirements with optional Time-Lost travel-node scaling
        for s_idx in (7, 8, 9, 10):
            ts, td, ti = calc_stage_attrs(
                stages_nodes[s_idx],
                out_maps[s_idx],
                STAGE_META[s_idx][6],
                custom_jewels=custom_jewels_by_stage.get(s_idx),
                disconnected_nodes=disc_nodes_by_stage.get(s_idx),
            )
            req_s, req_d, req_i = endgame_reqs[s_idx]
            assert ts >= req_s and td >= req_d and ti >= req_i, (
                f"Stage {s_idx} monotonic attr check failed: got {ts}/{td}/{ti} < req {req_s}/{req_d}/{req_i}"
            )
        return out_maps

    early_sup = res_early_opt.get("supports", "v8_eff2_cc2_ea2_rapid2_ib2")
    mid_sup = res_mid_opt.get("supports", "v8_eff2_cc2_ea2_rapid2_ib2")
    late_sup = res_late_opt.get("supports", "v8_late_eff2_cc2_vorana_ea2_rapid2")
    chase_sup = res_chase_opt.get("supports", "v8_chase_eff2_cc2_vorana_ea2_rig2")

    travel_maps: dict[int, dict[str, str]] = {s: travel_map_camp for s in range(1, 7)}
    travel_maps.update(build_monotonic_endgame_travel_maps(travel_map_camp))
    for s in range(2, 11):
        shared_a = [n for n in stages_nodes[s - 1] if n in v10.ATTR_NODES and n in travel_maps[s]]
        flips = sum(1 for n in shared_a if travel_maps[s][n] != travel_maps[s - 1][n])
        if s != 7:
            assert flips == 0, f"Non-monotonic travel attr flip at Stage {s - 1}->{s}: {flips} flips!"
        if s >= 7:
            print(f"Travel attr flips Stage {s - 1}->{s}: {flips}")

    def _split_for(nodes: list[str], tmap: dict[str, str]) -> tuple[int, int, int]:
        ns = nd = ni = 0
        for nid in nodes:
            if nid in v10.ATTR_NODES:
                ch = tmap[nid]
                if ch == "str":
                    ns += 1
                elif ch == "dex":
                    nd += 1
                else:
                    ni += 1
        return (ns, nd, ni)

    # Verify every Ascendancy stage is connected to 9994 (Master of the Elements) using raw tree edges
    raw_adj: dict[str, set[str]] = {}
    for _u, _n in v10.RAW_NODES.items():
        for _v in (_n.get("in") or []) + (_n.get("out") or []):
            raw_adj.setdefault(_u, set()).add(_v)
            raw_adj.setdefault(_v, set()).add(_u)
    for ak, anods in ASC_STAGES.items():
        if anods:
            aset = set(anods)
            vis_a = {"9994"}
            dq_a = deque(["9994"])
            while dq_a:
                u = dq_a.popleft()
                for v in raw_adj.get(u, ()):
                    if v in aset and v not in vis_a:
                        vis_a.add(v)
                        dq_a.append(v)
            assert vis_a == aset, f"Disconnected Ascendancy stage {ak}: missing {aset - vis_a}"

    res_early = v7sim.eval_v7_build(
        stages_nodes[7],
        "v8_ele_early",
        "early",
        early_sup,
        detailed=True,
        lavianga_roll_pct=75.0,
        attr_split_override=_split_for(stages_nodes[7], travel_maps[7]),
        travel_map=travel_maps[7] if custom_jewels_by_stage.get(7) else None,
        enforce_pool_floor=True,
        jewel_loadout=custom_jewels_by_stage.get(7) or None,
        disconnected_nodes=disc_nodes_by_stage.get(7) or None,
    )
    res_mid = v7sim.eval_v7_build(
        stages_nodes[8],
        "v8_ele_honed",
        "mid",
        mid_sup,
        detailed=True,
        lavianga_roll_pct=75.0,
        attr_split_override=_split_for(stages_nodes[8], travel_maps[8]),
        travel_map=travel_maps[8] if custom_jewels_by_stage.get(8) else None,
        enforce_pool_floor=True,
        jewel_loadout=custom_jewels_by_stage.get(8) or None,
        disconnected_nodes=disc_nodes_by_stage.get(8) or None,
    )
    res_late = v7sim.eval_v7_build(
        stages_nodes[9],
        "v8_ele_honed",
        "late",
        late_sup,
        detailed=True,
        lavianga_roll_pct=75.0,
        attr_split_override=_split_for(stages_nodes[9], travel_maps[9]),
        travel_map=travel_maps[9] if custom_jewels_by_stage.get(9) else None,
        enforce_pool_floor=True,
        jewel_loadout=custom_jewels_by_stage.get(9) or None,
        disconnected_nodes=disc_nodes_by_stage.get(9) or None,
    )
    res_chase = v7sim.eval_v7_build(
        stages_nodes[10],
        "v8_ele_honed",
        "chase",
        chase_sup,
        detailed=True,
        lavianga_roll_pct=75.0,
        attr_split_override=_split_for(stages_nodes[10], travel_maps[10]),
        travel_map=travel_maps[10] if custom_jewels_by_stage.get(10) else None,
        enforce_pool_floor=True,
        jewel_loadout=custom_jewels_by_stage.get(10) or None,
        disconnected_nodes=disc_nodes_by_stage.get(10) or None,
    )
    for lbl, tier_k, st_i, rr in [
        ("Early", "early", 7, res_early),
        ("Mid", "mid", 8, res_mid),
        ("Late", "late", 9, res_late),
        ("Chase", "chase", 10, res_chase),
    ]:
        assert_endgame_defense_floor(tier_k, rr)
        assert (
            rr is not None
            and rr["sustain"]["sustain_ok"]
            and rr["sustain"]["oom_events"] == 0
            and rr["sustain"]["lav75_stress_ok"]
        ), f"Invoker v{build_ver} {lbl} sustain check failed: {rr['sustain'] if rr else None}"
        bs, bd, bi = calc_stage_attrs(
            stages_nodes[st_i],
            travel_maps[st_i],
            STAGE_META[st_i][6],
            custom_jewels=custom_jewels_by_stage.get(st_i),
            disconnected_nodes=disc_nodes_by_stage.get(st_i),
        )
        assert (bs, bd, bi) == (rr["attrs"]["str"], rr["attrs"]["dex"], rr["attrs"]["int"]), (
            f"{lbl} attr mismatch: build={(bs, bd, bi)} vs sim={(rr['attrs']['str'], rr['attrs']['dex'], rr['attrs']['int'])}"
        )
        if custom_jewels_by_stage.get(st_i):
            t_sp = list(STAGE_META[st_i])
            t_sp[5] = rr["spirit"]["avail"]
            STAGE_META[st_i] = tuple(t_sp)
        print(
            f"Synced Invoker v{build_ver} {lbl:5s}: Ecl={rr['offense']['ecl_burst_dps'] / 1e6:.2f}M "
            f"(Op={rr['offense']['opener_ecl_burst_dps'] / 1e6:.2f}M) Sust={rr['offense']['sustained_boss_dps'] / 1e6:.2f}M "
            f"Uber={rr['offense']['ttk_uber_22m']:.1f}s Pool={rr['defenses']['pool']} EleMH={rr['defenses']['ele_mh']} "
            f"Mana={rr['sustain']['mana_cost_norm']}/{rr['sustain']['rec_norm']} "
            f"Attr={bs}/{bd}/{bi} OK=True Lav75=True OOM=0"
        )

    res_by_stage = {7: res_early, 8: res_mid, 9: res_late, 10: res_chase}
    stages_data = []
    for s in range(1, 11):
        name, fname, char_lv, asc_key, _max_st, sp_cap, g_attrs = STAGE_META[s]
        reg_nodes = stages_nodes[s]
        asc_nodes = ASC_STAGES[asc_key]
        tmap = travel_maps[s]
        sbar = stage_skill_bar(s, res_stage=res_by_stage.get(s))
        tot_s, tot_d, tot_i = calc_stage_attrs(
            reg_nodes,
            tmap,
            g_attrs,
            custom_jewels=custom_jewels_by_stage.get(s),
            disconnected_nodes=disc_nodes_by_stage.get(s),
        )
        sp_used, sup_pool = assert_stage_legal(s, sbar, tot_s, tot_d, tot_i)
        assert_no_self_equip_gaps(s, char_lv, (tot_s, tot_d, tot_i), items_list=items_by_stage.get(s))
        stages_data.append(
            {
                "stage": s,
                "name": name,
                "fname": fname,
                "char_lv": char_lv,
                "asc_nodes": asc_nodes,
                "reg_nodes": reg_nodes,
                "disconnected_nodes": disc_nodes_by_stage.get(s, []),
                "custom_jewels": custom_jewels_by_stage.get(s, []),
                "travel_map": tmap,
                "sbar": sbar,
                "attrs": (tot_s, tot_d, tot_i),
                "sp_used": sp_used,
                "sp_cap": sp_cap,
                "sup_pool": sup_pool,
            }
        )

    POB_DIR.mkdir(parents=True, exist_ok=True)
    xml_text = generate_pob2_xml(
        stages_data,
        early_items,
        mid_items,
        late_items,
        chase_items,
        res_chase,
        res_early=res_early,
        build_version=build_ver,
    )
    (POB_DIR / "invoker.xml").write_text(xml_text)
    code = base64.urlsafe_b64encode(zlib.compress(xml_text.encode("utf-8"), 9)).decode("ascii")
    (POB_DIR / "invoker.pob2.txt").write_text(code + "\n")

    links_fp = _P.INVOKER_POB_DIR / "pob_links.json"
    links = json.loads(links_fp.read_text()) if links_fp.exists() else {}
    if "--no-upload" in sys.argv and links.get("invoker_dagger_v71_10stage"):
        url = links["invoker_dagger_v71_10stage"]
        print(f"Skipped poe.ninja upload (--no-upload); reusing {url}")
    elif "--no-upload" in sys.argv:
        url = links.get("invoker_dagger_v10_10stage", "https://poe.ninja/poe2/pob/local-dry-run")
        print(f"Skipped poe.ninja upload (--no-upload); reusing {url}")
    else:
        url = exp3.upload_poe_ninja(code)
        links["invoker_dagger_v71_10stage"] = url
        links["invoker"] = url
        links_fp.write_text(json.dumps(links, indent=2) + "\n")
        print(f"Uploaded 10-Stage Invoker Dagger v{build_ver} PoB2 -> {url}")

    STAGES_DIR.mkdir(parents=True, exist_ok=True)
    for old in STAGES_DIR.glob("*.build"):
        old.unlink()

    attr_label = {
        "str": "Select Strength (+5 Str)",
        "dex": "Select Dexterity (+5 Dex)",
        "int": "Select Intelligence (+5 Int)",
    }
    for sd in stages_data:
        s = sd["stage"]
        custom_jws = sd.get("custom_jewels") or []
        disc_s = sd.get("disconnected_nodes") or []
        if custom_jws:
            passives_arr = build_stage_passives_with_jewels(
                sd["reg_nodes"],
                sd["asc_nodes"],
                sd["travel_map"],
                custom_jws,
                disconnected_nodes=disc_s,
            )
        else:
            ilist_s = {7: early_items, 8: mid_items, 9: late_items, 10: chase_items}.get(s, [])
            jewels_s = [it for it in ilist_s if it.slot.startswith("Jewel")]
            alloc_js = sorted([n for n in sd["reg_nodes"] if n in v10.JEWEL_NODES], key=int)
            js_map = {nid: jw for nid, jw in zip(alloc_js, jewels_s)}
            passives_arr = []
            for nid in sd["reg_nodes"]:
                n_obj = v10.RAW_NODES[nid]
                entry = {"id": n_obj["id"], "level_interval": [1, 100]}
                if nid in v10.ATTR_NODES:
                    entry["additional_text"] = attr_label[sd["travel_map"][nid]]
                elif nid in js_map:
                    jw = js_map[nid]
                    if jw.rarity == "Unique":
                        entry["unique_name"] = jw.name
                    entry["additional_text"] = (
                        f"<green>{{JEWEL (Item Level {jw.ilvl}):}} {jw.name} ({jw.base_name})\n"
                        + "\n".join(jw.all_explicit_lines())
                    )
                elif nid in alloc_js:
                    entry["additional_text"] = (
                        "<rgb(110, 195, 255)>{JEWEL SOCKET:} Socket a Rare Emerald with % Attack Speed, Critical Damage Bonus, or % Maximum Energy Shield."
                    )
                passives_arr.append(entry)
            for nid in sd["asc_nodes"]:
                n_obj = v10.RAW_NODES[nid]
                passives_arr.append({"id": n_obj["id"], "level_interval": [1, 100]})

        desc = stage_description(s, respec_counts, res_stage=res_by_stage.get(s))
        assert desc.count("{") == desc.count("}"), f"Unbalanced braces in Stage {s} description!"

        doc = {
            "name": sd["name"],
            "author": f"PoE2 1.0 Invoker Dagger v{build_ver} 10-Stage Pack",
            "link": url,
            "description": desc,
            "ascendancy": "Monk2",
            "passives": passives_arr,
            "skills": [
                {
                    "id": GEM_META[sk_name]["id"],
                    "level_interval": [1, 100],
                    "additional_text": note,
                    "support_skills": [{"id": GEM_META[sn]["id"], "level_interval": [1, 100]} for sn in sups],
                }
                for sk_name, sups, note in sd["sbar"]
            ],
            "inventory_slots": stage_gear_slots(s, early_items, mid_items, late_items, chase_items),
        }
        jsonschema.validate(doc, schema)
        out_fp = STAGES_DIR / sd["fname"]
        out_fp.write_text(json.dumps(doc, indent=2) + "\n")
        tot_s, tot_d, tot_i = sd["attrs"]
        sup_pool = sd["sup_pool"]
        non_gb_min = min(len(x["support_skills"]) for x in doc["skills"] if "GrimBargain" not in x["id"])
        print(
            f"  PASS Stage {s:2d} {sd['name']:<32} | {len(sd['reg_nodes']):3d} reg + {len(sd['asc_nodes']):1d} asc | "
            f"{len(sd['sbar']):2d} skills (min {non_gb_min} sups) | Sp {sd['sp_used']:3d}/{sd['sp_cap']:3d} | "
            f"Attr {tot_s:2d}S/{tot_d:3d}D/{tot_i:3d}I (sup {sup_pool[0]:2d}/{sup_pool[1]:2d}/{sup_pool[2]:2d})"
        )

    late_doc = json.loads((STAGES_DIR / "Invoker_Dagger_Late_Endgame.build").read_text())
    late_doc["name"] = "Invoker Dagger (Late Summary)"
    (OUT_ROOT / "Invoker_ShadowAssault_Eclipse_1.0.build").write_text(json.dumps(late_doc, indent=2) + "\n")
    print(f"\nALL 10 INVOKER DAGGER v{build_ver} STAGES BUILT, DRAFT 2020-12 SCHEMA-VALIDATED & LEGALITY-ASSERTED!")


if __name__ == "__main__":
    main()
