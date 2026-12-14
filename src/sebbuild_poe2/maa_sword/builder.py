#!/usr/bin/env python3
"""
PoE2 1.0 Master at Arms Sword — 10-Stage Progression Builder (Official zh-TW), PoB2 XML Exporter & Hard Legality Gate.

Single-source-of-truth builder reading directly from audited maa_sword_results.json and manifest.json:
  - Cloak of Flame (50% Phys taken as Fire, 2x Greater Body Rune = +150 Life) across Early/Mid/Late/Chase
  - Weapon Mastery: Malice (8478, Empowered Attacks Impale) + Deafening Cries on Set II -> ZERO mid-boss weapon swaps!
  - Weapon Mastery: Ruin (32805, +1 Glory/kill) on Set I strictly for Rending Dash clearing!
  - Blood Price (Greater Body Rune +75 Life, Chaos Res >= 86%) + Hinekora's Sight in Mid/Late/Chase
  - Late Worldcutter adds Atalui's Bloodletting; Chase Worldcutter runs Rakiata's Flow + Close Combat II + Rigwald's Ferocity
  - Verbatim PoE2 1.0 campaign bonuses (Kabala Clan Relic, Venom Draught of Stone, Kaom's Lesson +30%, 3x +5% Tattoos, Goddess of Justice +30% Life Flask, Mysterious Vial +5% Life, Gemcrust Skull +40 Spirit)
  - ZERO empty support skill entries in ANY stage (including innate Act 1 2H Sword Slash!)
  - Official zh-TW verbatim names & clean 15-line in-game tooltips
  - Strict Draft 2020-12 schema validation, 100% connectivity on BOTH Weapon Sets, live poe.ninja upload!
"""

from __future__ import annotations

import dataclasses
import json
import math
import re
import sys
import xml.sax.saxutils as sx
from collections import deque
from collections.abc import Iterable, Sequence

from sebbuild_poe2.core import export_helpers as exp3
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.core.tree_graph import TreeGraph
from sebbuild_poe2.core.versions import get_build_manifest
from sebbuild_poe2.maa_sword import engine as v4
from sebbuild_poe2.maa_sword import items as v3items
from sebbuild_poe2.maa_sword import items_base as v2items
from sebbuild_poe2.maa_sword import items_v4 as v4s
from sebbuild_poe2.maa_sword import optimizer as v4r

BUILD_ID = "maa_sword_zh_tw"


def _get_build_version() -> str:
    return get_build_manifest(BUILD_ID).version


OUT_ROOT = _P.MAA_BUILD_ROOT
OUT_STAGES = _P.MAA_STAGES_DIR
POB_DIR = OUT_ROOT / "pob2"
V4_RES_PATH = _P.MAA_RESULTS_JSON
RAW_NODES = v4.RAW_NODES
DUELIST_ROOT = "50986"
BLOOD_MAGIC_NODE = "39085"

# Exact connected Master at Arms (Duelist1) Ascendancy progression from asc_start 62386:
#   2 Asc: 34463 (+1 Passive Pt) -> 50042 (Manifold Master) + FREE 32805 (Set I: Ruin) + FREE 8478 (Set II: Malice!)
#   4 Asc: + 45394 -> 30726 (Formative Years -> 49529 Blood of the Arena)
#   6 Asc: + 1276 -> 57008 (Defensive Styles -> 25284 Deflect First Hit Every 4s + Frenzy Charge!)
#   8 Asc: + 27144 -> 34566 (Traditions of Combat) + FREE 49874 (Karui Artefacts: +200 Life + 15% Life Cost as Added Phys!)
ASC_STAGES: dict[int, list[str]] = {
    0: [],
    2: ["62386", "34463", "50042", "8478", "32805"],
    4: ["62386", "34463", "50042", "8478", "32805", "45394", "30726"],
    6: ["62386", "34463", "50042", "8478", "32805", "45394", "30726", "1276", "57008"],
    8: ["62386", "34463", "50042", "8478", "32805", "45394", "30726", "1276", "57008", "27144", "34566", "49874"],
}

# Extend verbatim PoE2DB gem metadata loader with Act 1-3 gems + innate 2H Sword Slash!
EXTRA_GEM_FILES: dict[str, tuple[str, str | None]] = {
    "Sword Slash": ("Sword_Slash.txt", "Metadata/Items/Gem/SkillGemPlayerDefault2HSword"),
    "Prolonged Duration I": ("Prolonged_Duration_I.txt", None),
    "Cooldown Recovery I": ("Cooldown_Recovery_I.txt", None),
    "Tireless": ("Tireless.txt", None),
    "Raging Cry": ("Raging_Cry.txt", None),
    "Precision I": ("Precision_I.txt", None),
}


def load_all_gem_meta() -> tuple[dict[str, str], dict[str, dict]]:
    id_map: dict[str, str] = dict(exp3.GEM_META)
    info_map: dict[str, dict] = {}
    all_files = {k: (v, None) for k, v in exp3.GEM_FILE_MAP.items()}
    all_files.update(EXTRA_GEM_FILES)
    for gname, (fname, exact_id) in all_files.items():
        p = next((d / fname for d in exp3.POE2DB_DIRS if (d / fname).exists()), None)
        assert p is not None, f"Missing PoE2DB dump for {gname}: {fname}"
        txt = p.read_text(errors="ignore")
        if exact_id:
            assert exact_id in txt, f"Exact ID {exact_id} not found in {p}"
            gid = exact_id
        else:
            m = re.search(r"ItemType\s+(Metadata/Items/Gems?/[A-Za-z0-9_]+)", txt)
            if not m:
                m = re.search(r"(Metadata/Items/Gems?/(?:Skill|Support)Gem[A-Za-z0-9_]+)", txt)
            assert m, f"No gem ID in {p}"
            gid = m.group(1)
        id_map[gname] = gid
        head = txt.split("Show hidden stats")[0]
        m_tier = re.search(r"Tier:\s*(\d+)", head)
        m_rlv = re.search(r"Requires:\s*Level\s*(\d+)", head)
        m_req = re.search(r"Support Requirements\s*:\s*([^\n]+)", head)
        m_cat = re.search(r"Category\s*:\s*([^\n]+)", head)
        m_ares = re.search(r"Additional Reservation:\s*(\d+)\s*Spirit", head)
        rs = rd = ri = 0
        if m_req:
            s = m_req.group(1)
            rs = sum(int(x) for x in re.findall(r"\+(\d+)\s*Str", s))
            rd = sum(int(x) for x in re.findall(r"\+(\d+)\s*Dex", s))
            ri = sum(int(x) for x in re.findall(r"\+(\d+)\s*Int", s))
        cats = [c.strip() for c in m_cat.group(1).split(",")] if m_cat else []
        info_map[gname] = {
            "id": gid,
            "tier": int(m_tier.group(1)) if m_tier else None,
            "rlv": int(m_rlv.group(1)) if m_rlv else None,
            "req_s": rs,
            "req_d": rd,
            "req_i": ri,
            "add_res": int(m_ares.group(1)) if m_ares else 0,
            "cats": cats,
        }
    return id_map, info_map


GEM_META, GEM_INFO = load_all_gem_meta()

GEM_REQ_LV: dict[int, int] = {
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
GEM_SINGLE_ATTR: dict[int, int] = {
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
GEM_DUAL_ATTR: dict[int, int] = {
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

GEM_ATTR_PROFILE: dict[str, tuple[int, str, str, str]] = {
    "Sword Slash": (1, "none", "none", "none"),
    "Worldcutter": (11, "dual", "dual", "none"),
    "Cyclone": (7, "dual", "dual", "none"),
    "Bloodied Blade": (1, "dual", "dual", "none"),
    "Charged Slash": (1, "dual", "dual", "none"),
    "Perforate": (5, "dual", "dual", "none"),
    "Sand Scour": (1, "dual", "dual", "none"),
    "Rending Dash": (5, "dual", "dual", "none"),
    "Sandblast": (13, "dual", "dual", "none"),
    "Infernal Cry": (3, "single", "none", "none"),
    "Sniper's Mark": (7, "none", "single", "none"),
    "Herald of Blood": (4, "dual", "dual", "none"),
    "War Banner": (4, "dual", "dual", "none"),
    "Berserk": (14, "single", "none", "none"),
}


def calc_global_support_reqs(sbar: list[tuple[str, list[str], str]]) -> tuple[int, int, int]:
    ts = td = ti = 0
    for _, sups, _ in sbar:
        for sn in sups:
            inf = GEM_INFO[sn]
            ts += inf["req_s"]
            td += inf["req_d"]
            ti += inf["req_i"]
    return ts, td, ti


def calc_per_skill_support_reqs(
    sbar: list[tuple[str, list[str], str]], char_lv: int, snum: int
) -> tuple[int, int, int]:
    ms_out = md_out = mi_out = 0
    for sk_name, sups, _ in sbar:
        min_lv, ms, md, mi = GEM_ATTR_PROFILE[sk_name]
        if sk_name == "Sniper's Mark":
            cap_lv = {4: 8, 5: 9, 6: 10}.get(snum, 12)
        elif sk_name == "Infernal Cry" and snum == 2:
            cap_lv = 7  # Act 2: Lv7 (41+10=51<=56 on Set I!)
        elif snum == 10 and sk_name in ("Worldcutter", "Cyclone"):
            cap_lv = 21
        else:
            cap_lv = 20
        glv = min_lv
        for cand_lv in range(min_lv, cap_lv + 1):
            if GEM_REQ_LV[cand_lv] <= char_lv:
                glv = cand_lv
        gs = GEM_SINGLE_ATTR[glv] if ms == "single" else (GEM_DUAL_ATTR[glv] if ms == "dual" else 0)
        gd = GEM_SINGLE_ATTR[glv] if md == "single" else (GEM_DUAL_ATTR[glv] if md == "dual" else 0)
        gi = GEM_SINGLE_ATTR[glv] if mi == "single" else (GEM_DUAL_ATTR[glv] if mi == "dual" else 0)
        for sn in sups:
            inf = GEM_INFO[sn]
            gs += inf["req_s"]
            gd += inf["req_d"]
            gi += inf["req_i"]
        ms_out = max(ms_out, gs)
        md_out = max(md_out, gd)
        mi_out = max(mi_out, gi)
    return ms_out, md_out, mi_out


def max_legal_gem_lv(
    gem_name: str,
    char_lv: int,
    tot_s: int,
    tot_d: int,
    tot_i: int,
    allow_corrupt_21: bool = False,
    cap_override: int | None = None,
) -> int:
    min_lv, ms, md, mi = GEM_ATTR_PROFILE[gem_name]
    cap_lv = (
        cap_override
        if cap_override is not None
        else (21 if (allow_corrupt_21 and gem_name in ("Worldcutter", "Cyclone")) else 20)
    )
    best = None
    for glv in range(min_lv, cap_lv + 1):
        if GEM_REQ_LV[glv] > char_lv:
            break
        rs = GEM_SINGLE_ATTR[glv] if ms == "single" else (GEM_DUAL_ATTR[glv] if ms == "dual" else 0)
        rd = GEM_SINGLE_ATTR[glv] if md == "single" else (GEM_DUAL_ATTR[glv] if md == "dual" else 0)
        ri = GEM_SINGLE_ATTR[glv] if mi == "single" else (GEM_DUAL_ATTR[glv] if mi == "dual" else 0)
        if tot_s >= rs and tot_d >= rd and tot_i >= ri:
            best = glv
    assert best is not None, f"No legal gem level for {gem_name} at Lv{char_lv} ({tot_s}S/{tot_d}D/{tot_i}I)!"
    return best


def verify_connected(nodes: list[str], tg: TreeGraph, root: str = DUELIST_ROOT) -> None:
    s = set(nodes)
    seen = {root}
    q = deque([root])
    while q:
        u = q.popleft()
        for nb in tg.adj.get(u, ()):
            if nb in s and nb not in seen:
                seen.add(nb)
                q.append(nb)
    assert seen == (s | {root}), f"Disconnected tree! Missing: {(s | {root}) - seen}"


def grow_campaign_inside_early(
    early_nodes: list[str],
    tg: TreeGraph,
    ws1_nodes: list[str] | None = None,
    ws2_nodes: list[str] | None = None,
) -> dict[int, list[str]]:
    """
    Grow strictly monotonic Act 1 (19) ⊂ Act 2 (36) ⊂ Act 3 (56) ⊂ Act 4 (70) ⊂ Act 5 (80) ⊂ Act 6 (89) ⊂ Early (99)
    directly inside audited early_nodes (ZERO Blood Magic, ZERO empty Jewel Sockets in Acts 1-6!).
    Act 1 excludes permanent `ws2_nodes` so Act 1 shared passives remain 100% monotonic into Weapon Set I & II!
    """
    early_set = set(early_nodes)
    ws2_set = {str(u) for u in (ws2_nodes or ())}
    full_e = early_set | {DUELIST_ROOT}
    sub_adj: dict[str, list[str]] = {
        u: sorted([nb for nb in tg.adj.get(u, ()) if nb in full_e], key=int) for u in full_e
    }
    node_st: dict[str, dict[str, float]] = {}
    for nid in early_set:
        st1, _ = v4.parse_v3_passive_stats([nid], tg.eff_nodes)
        node_st[nid] = st1

    def subtree_score(allocated: set[str], stage_idx: int) -> float:
        st: dict[str, float] = {}
        for nid in allocated:
            if nid == DUELIST_ROOT:
                continue
            for k, v in node_st[nid].items():
                if v:
                    st[k] = st.get(k, 0.0) + v
        inc_dmg = (
            st.get("inc_attack", 0.0)
            + st.get("inc_melee", 0.0)
            + st.get("inc_sword", 0.0)
            + st.get("inc_2h", 0.0)
            + st.get("inc_phys", 0.0)
            + st.get("inc_generic_dmg", 0.0)
            + st.get("inc_area_dmg", 0.0)
            + 0.45 * st.get("boss_only_dmg", 0.0)
            + (0.60 * st.get("frenzy_dmg_8s", 0.0) if stage_idx >= 3 else 0.0)
        )
        spd_m = 1.0 + (st.get("inc_as", 0.0) + st.get("inc_skill_speed", 0.0)) / 100.0
        base_crit = 0.08 if stage_idx <= 3 else 0.10
        p_c = min(0.65, base_crit * (1.0 + st.get("inc_crit", 0.0) / 100.0))
        cdb = 1.0 + (st.get("inc_crit_dmg", 0.0) + (40.0 if stage_idx >= 4 else 20.0)) / 100.0
        crit_m = 1.0 + p_c * cdb
        dps_proxy = (1.0 + inc_dmg / 100.0) * max(0.5, spd_m) * crit_m
        js_cnt = sum(1 for n in allocated if RAW_NODES[n].get("isJewelSocket"))
        warcry_bonus = 0.012 * st.get("warcry_cdr", 0.0) if stage_idx >= 3 else 0.0
        return (
            math.log(max(1.0, dps_proxy))
            + 0.0060 * st.get("inc_aoe", 0.0)
            + 0.0150 * st.get("inc_ms", 0.0)
            + (0.0018 if stage_idx <= 5 else 0.0032) * st.get("pct_life", 0.0)
            + (0.0005 if stage_idx <= 5 else 0.0015) * (st.get("inc_armour", 0.0) + st.get("body_armour_pct", 0.0))
            + warcry_bonus
            - 5.0 * js_cnt
        )

    def grow_to(cur: set[str], budget: int, stage_idx: int, forbid: set[str] | None = None) -> set[str]:
        cur = set(cur)
        forbid_s = forbid or set()
        while len(cur) < budget:
            rem = budget - len(cur)
            parent: dict[str, str] = {}
            dist: dict[str, int] = {}
            q = deque()
            for u in sorted(cur | {DUELIST_ROOT}, key=int):
                dist[u] = 0
                q.append(u)
            while q:
                u = q.popleft()
                if dist[u] >= min(rem, 14):
                    continue
                for nb in sub_adj[u]:
                    if nb not in dist and nb not in forbid_s:
                        dist[nb] = dist[u] + 1
                        parent[nb] = u
                        q.append(nb)
            base_sc = subtree_score(cur, stage_idx)
            best_gpp, best_path = -1e18, []
            for target, d in sorted(dist.items(), key=lambda x: (x[1], int(x[0]))):
                if d == 0 or d > rem:
                    continue
                is_spec = RAW_NODES[target].get("isNotable") or RAW_NODES[target].get("isJewelSocket")
                if d > 1 and not is_spec:
                    continue
                path = []
                x = target
                while x not in cur and x != DUELIST_ROOT:
                    path.append(x)
                    x = parent[x]
                gpp = (subtree_score(cur | set(path), stage_idx) - base_sc) / len(path)
                if gpp > best_gpp + 1e-12:
                    best_gpp, best_path = gpp, path
            assert best_path, f"No growth path at stage {stage_idx}"
            cur.update(best_path)
        return cur

    # Exact PoE2 1.0 Act 1-6 strictly monotonic progression grown directly inside Early (ZERO Projectile waste, ZERO Act 1 -> Late respecs!)
    cur: set[str] = set()
    out: dict[int, list[str]] = {}
    # Partition ws1_nodes into connected components; each component only needs ONE (its closest!) attachment node in Act 2
    ws1_set = {str(u) for u in (ws1_nodes or ())}
    ws1_comps: list[set[str]] = []
    seen_w1: set[str] = set()
    for u in sorted(ws1_set, key=int):
        if u in seen_w1:
            continue
        comp = {u}
        dq_c = deque([u])
        seen_w1.add(u)
        while dq_c:
            x = dq_c.popleft()
            for nb in tg.adj.get(x, ()):
                if nb in ws1_set and nb not in seen_w1:
                    seen_w1.add(nb)
                    comp.add(nb)
                    dq_c.append(nb)
        ws1_comps.append(comp)

    for st_i, bgt in [(1, 19), (2, 36), (3, 56), (4, 70), (5, 80), (6, 89)]:
        if st_i == 2 and ws1_comps:
            # Connect shortest path inside early_set to the closest attachment node of EACH ws1 component so Set I stays 100% connected from Act 2 -> Chase!
            for comp in ws1_comps:
                comp_att = {nb for u in comp for nb in tg.adj.get(u, ()) if nb in early_set or nb == DUELIST_ROOT}
                if not comp_att or (comp_att & (cur | {DUELIST_ROOT})):
                    continue
                par_w: dict[str, str] = {}
                vis_w = set(cur) | {DUELIST_ROOT}
                dq_w = deque(sorted(vis_w, key=int))
                hit = None
                while dq_w and hit is None:
                    u = dq_w.popleft()
                    for nb in sub_adj[u]:
                        if nb not in vis_w:
                            vis_w.add(nb)
                            par_w[nb] = u
                            if nb in comp_att:
                                hit = nb
                                break
                            dq_w.append(nb)
                if hit is not None:
                    x = hit
                    while x not in cur and x != DUELIST_ROOT:
                        cur.add(x)
                        x = par_w[x]
        # Exclude permanent Set II nodes from Act 1's shared 19-node plan so Act 1 -> Act 2 -> Late stays strictly monotonic on Set I!
        cur = grow_to(cur, bgt, st_i, forbid=(ws2_set if st_i == 1 else None))
        alloc = sorted(cur, key=int)
        verify_connected(alloc, tg)
        out[st_i] = alloc
    assert [len(out[i]) for i in range(1, 7)] == [19, 36, 56, 70, 80, 89], (
        f"Unexpected MAA campaign lengths: {[len(out[i]) for i in range(1, 7)]}"
    )
    for st_i in range(1, 6):
        assert set(out[st_i]).issubset(set(out[st_i + 1])), f"Act {st_i} not subset of Act {st_i + 1}"
    assert set(out[6]).issubset(early_set), "Act 6 not subset of Early!"
    return out


def eval_stage_attrs(
    alloc_nodes: list[str],
    plan: dict[str, str],
    gs: float,
    gd: float,
    gi: float,
    *,
    jewel_loadout: Sequence[je.Jewel] | None = None,
    disconnected_nodes: Iterable[str] | None = None,
    amulet_anoint: str | None = None,
) -> tuple[dict[str, str], int, int, int]:
    tst, tr_nodes, tl_travel_ratio = v4.compute_jewel_attr_contributions(
        alloc_nodes,
        RAW_NODES,
        jewel_loadout=jewel_loadout,
        disconnected_nodes=disconnected_nodes,
        amulet_anoint=amulet_anoint,
    )
    less_attr_m = math.exp(tst.get("less_attr_log", 0.0))
    pm_s = max(0.1, (1.0 + (tst["pct_attr"] + tst.get("pct_str", 0.0)) / 100.0) * less_attr_m)
    pm_d = max(0.1, (1.0 + (tst["pct_attr"] + tst.get("pct_dex", 0.0)) / 100.0) * less_attr_m)
    pm_i = max(0.1, (1.0 + (tst["pct_attr"] + tst.get("pct_int", 0.0)) / 100.0) * less_attr_m)
    cs = (11.0 + tst["str"] + gs) * pm_s
    cd = (11.0 + tst["dex"] + gd) * pm_d
    ci = (7.0 + tst["int"] + gi) * pm_i
    sub: dict[str, str] = {}
    for tnid in sorted(tr_nodes, key=int):
        ch = plan.get(tnid, "str")
        sub[tnid] = ch
        tr_step = 5.0 * max(0.0, 1.0 + tl_travel_ratio.get(tnid, 0.0))
        if ch == "str":
            cs += tr_step * pm_s
        elif ch == "dex":
            cd += tr_step * pm_d
        else:
            ci += tr_step * pm_i
    return sub, math.floor(cs), math.floor(cd), math.floor(ci)


def build_monotonic_travel_plan(
    stage_inputs: list[tuple[int, list[str], int, int, int, float, float, float]],
    late_nodes: list[str],
    *,
    stage_jewel_extras: dict[int, tuple[Sequence[je.Jewel] | None, Iterable[str] | None, str | None]] | None = None,
) -> dict[str, str]:
    # Pre-compute fixed tree + gear + jewel stats for every stage so we satisfy the TIGHTEST future stage
    # (e.g. Early Endgame Cloak of Flame 37 Int with 0 gear Int!) without ever flipping a travel node!
    extras = stage_jewel_extras or {}
    precomp = []
    for snum, alloc_nodes, req_s, req_d, req_i, gs, gd, gi in stage_inputs:
        j_load, j_disc, j_anoint = extras.get(snum, (None, None, None))
        tst, tr_nodes, tl_ratio = v4.compute_jewel_attr_contributions(
            alloc_nodes,
            RAW_NODES,
            jewel_loadout=j_load,
            disconnected_nodes=j_disc,
            amulet_anoint=j_anoint,
        )
        less_attr_m = math.exp(tst.get("less_attr_log", 0.0))
        pm_s = max(0.1, (1.0 + (tst["pct_attr"] + tst.get("pct_str", 0.0)) / 100.0) * less_attr_m)
        pm_d = max(0.1, (1.0 + (tst["pct_attr"] + tst.get("pct_dex", 0.0)) / 100.0) * less_attr_m)
        pm_i = max(0.1, (1.0 + (tst["pct_attr"] + tst.get("pct_int", 0.0)) / 100.0) * less_attr_m)
        precomp.append((snum, alloc_nodes, req_s, req_d, req_i, gs, gd, gi, tst, tr_nodes, tl_ratio, pm_s, pm_d, pm_i))

    plan: dict[str, str] = {}
    for idx_s, (
        snum,
        alloc_nodes,
        req_s,
        req_d,
        req_i,
        gs,
        gd,
        gi,
        tst,
        tr_nodes,
        tl_ratio,
        pm_s,
        pm_d,
        pm_i,
    ) in enumerate(precomp):
        cs = (11.0 + tst["str"] + gs) * pm_s
        cd = (11.0 + tst["dex"] + gd) * pm_d
        ci = (7.0 + tst["int"] + gi) * pm_i
        new_tr: list[str] = []
        for tnid in sorted(tr_nodes, key=int):
            tr_step = 5.0 * max(0.0, 1.0 + tl_ratio.get(tnid, 0.0))
            if tnid in plan:
                if plan[tnid] == "str":
                    cs += tr_step * pm_s
                elif plan[tnid] == "dex":
                    cd += tr_step * pm_d
                else:
                    ci += tr_step * pm_i
            else:
                new_tr.append(tnid)

        def _future_stage_needs(j: int, cur_tnid: str) -> tuple[int, int, int, int]:
            """Return (slack, need_str, need_dex, need_int) for future stage j if cur_tnid is in tr_j."""
            _, _, r_s, r_d, r_i, g_s, g_d, g_i, t_j, tr_j, tl_j, pm_s_j, pm_d_j, pm_i_j = precomp[j]
            if cur_tnid not in tr_j:
                return (999, 0, 0, 0)
            ts_j = sum(5.0 * max(0.0, 1.0 + tl_j.get(n, 0.0)) for n in tr_j if plan.get(n) == "str")
            td_j = sum(5.0 * max(0.0, 1.0 + tl_j.get(n, 0.0)) for n in tr_j if plan.get(n) == "dex")
            ti_j = sum(5.0 * max(0.0, 1.0 + tl_j.get(n, 0.0)) for n in tr_j if plan.get(n) == "int")
            sh_s = max(0.0, r_s - math.floor((11.0 + t_j["str"] + g_s + ts_j) * pm_s_j))
            sh_d = max(0.0, r_d - math.floor((11.0 + t_j["dex"] + g_d + td_j) * pm_d_j))
            sh_i = max(0.0, r_i - math.floor((7.0 + t_j["int"] + g_i + ti_j) * pm_i_j))
            rem_after = [n for n in tr_j if n not in plan and n != cur_tnid]
            step_base = min((5.0 * max(0.0, 1.0 + tl_j.get(n, 0.0)) for n in rem_after), default=5.0)
            if step_base <= 1e-9:
                step_base = 5.0
            ns = math.ceil(sh_s / (step_base * pm_s_j)) if sh_s > 0 else 0
            nd = math.ceil(sh_d / (step_base * pm_d_j)) if sh_d > 0 else 0
            ni = math.ceil(sh_i / (step_base * pm_i_j)) if sh_i > 0 else 0
            slack = len(rem_after) - (ns + nd + ni)
            return (slack, ns, nd, ni)

        def _pick_future_attr(cur_tnid: str, _idx: int = idx_s) -> str:
            """Earliest-deadline / minimum-slack monotonic selector across all future stages."""
            critical: list[tuple[int, int, int, int, int]] = []
            earliest_need: tuple[int, int, int, int] | None = None
            for j in range(_idx + 1, len(precomp)):
                slack, ns, nd, ni = _future_stage_needs(j, cur_tnid)
                if ns + nd + ni <= 0:
                    continue
                if earliest_need is None:
                    earliest_need = (j, ns, nd, ni)
                if slack < 0:
                    critical.append((slack, j, ns, nd, ni))
            if critical:
                critical.sort(key=lambda x: (x[0], x[1]))
                _, _, ns, nd, ni = critical[0]
                if ni > 0:
                    return "int"
                if nd > 0:
                    return "dex"
                if ns > 0:
                    return "str"
            if earliest_need is not None:
                _, ns, nd, ni = earliest_need
                if ns > 0:
                    return "str"
                if nd > 0:
                    return "dex"
                if ni > 0:
                    return "int"
            return "str"

        for tnid in new_tr:
            tr_step = 5.0 * max(0.0, 1.0 + tl_ratio.get(tnid, 0.0))
            if math.floor(ci) < req_i:
                ch = "int"
            elif math.floor(cd) < req_d:
                ch = "dex"
            elif math.floor(cs) < req_s:
                ch = "str"
            else:
                ch = _pick_future_attr(tnid)
            plan[tnid] = ch
            if ch == "int":
                ci += tr_step * pm_i
            elif ch == "dex":
                cd += tr_step * pm_d
            else:
                cs += tr_step * pm_s
        ts, td, ti = math.floor(cs), math.floor(cd), math.floor(ci)
        assert ts >= req_s and td >= req_d and ti >= req_i, (
            f"Stage {snum} monotonic travel shortfall: got {ts}/{td}/{ti} vs req {req_s}/{req_d}/{req_i}!"
        )
    late_j = extras.get(9, (None, None, None))
    _, late_tr, _ = v4.compute_jewel_attr_contributions(
        late_nodes, RAW_NODES, jewel_loadout=late_j[0], disconnected_nodes=late_j[1], amulet_anoint=late_j[2]
    )
    for tnid in sorted(late_tr, key=int):
        plan.setdefault(tnid, "str")
    return plan


def stage_skill_bar(stage_num: int, end_result: dict | None = None) -> list[tuple[str, list[str], str]]:
    """
    Level-legal, Support-Tier-legal, Spirit-legal, Attribute-legal skill bars across ALL 10 stages (Official zh-TW).
    ZERO empty support lists on ANY skill (including Act 1 innate 2H Sword Slash)!
    Stages 2-10 bind ALL boss/Cyclone skills to Weapon Set II (ZERO mid-boss weapon swaps -> Combo Finisher II 100% safe!)
    and bind Rending Dash to Weapon Set I (Weapon Mastery: Ruin +1 Glory/kill; Rending Dash is not a Strike)!
    """
    if stage_num == 1:
        # Act 1 Duelist attrs: 36 Str / 26 Dex / 7 Int -> capacity 7 Red / 5 Green / 1 Blue!
        # Exact colors used: 6 Red (30S), 4 Green (20D), 1 Blue (5I) — ZERO empty skills!
        return [
            (
                "Sword Slash",
                ["Brutality I", "Rapid Attacks I"],
                "<orange>{0 魔力普攻：}空檔或打王缺魔時按住輸出，串野性殘暴 I＋疾速攻擊 I 穩定補刀。",
            ),
            (
                "Charged Slash",
                ["Lightning Attunement", "Elemental Armament I"],
                "<green>{清怪與感電：}清怪先按住浴血之刃進準備姿態再放充能斬；打王在非準備姿態輕點上感電。",
            ),
            (
                "Bloodied Blade",
                ["Rage I", "Rapid Attacks I"],
                "<orange>{準備姿態與盛怒：}按住進入準備姿態銜接充能斬或裂地刺穿，同時疊加盛怒。",
            ),
            (
                "Perforate",
                ["Efficiency I", "Rapid Attacks I"],
                "<orange>{打王輸出：}從準備姿態施放直接蓄力流血突刺，搭配煉獄戰吼打爆發。",
            ),
            (
                "Infernal Cry",
                ["Tireless"],
                "<rgb(110, 195, 255)>{打王賦能：}充能斬上感電後施放強化裂地刺穿（不破姿態）。",
            ),
            (
                "War Banner",
                ["Prolonged Duration I", "Magnified Area I"],
                "<orange>{30 精魂：}打王滿 100 榮耀插旗，獲得 +25% 更多攻擊傷害與提高 25% 攻擊速度。",
            ),
        ]
    if stage_num == 2:
        return [
            (
                "Perforate",
                ["Brutality II", "Rapid Attacks I", "Efficiency I"],
                "<orange>{主要打王技（沿用到 41 等換滅世天切）：}先放浴血之刃再放煉獄戰吼 → 裂地刺穿直出最終鑽擊＋血波浪，高傷打穿護甲並疊大量惡意穿刺。",
            ),
            (
                "Cyclone",
                ["Efficiency I", "Momentum"],
                "<green>{清怪與拔穿刺：}按住旋轉清怪；打王僅在裂地刺穿後輕轉半秒抽出惡意穿刺，勿單靠旋風斬硬磨王。",
            ),
            (
                "Bloodied Blade",
                ["Rage I", "Rapid Attacks I"],
                "<orange>{血腥姿態與盛怒：}消耗風切突刺獲得的狂怒球進入血腥姿態，讓裂地刺穿直出終段鑽擊並強化旋風斬。",
            ),
            (
                "Charged Slash",
                ["Lightning Attunement", "Rapid Attacks I"],
                "<green>{前期清怪與感電：}解鎖旋風斬前從準備姿態清怪；打王非準備姿態輕點一下可補感電。",
            ),
            (
                "Infernal Cry",
                ["Raging Cry", "Tireless"],
                "<rgb(110, 195, 255)>{打王賦能：}浴血之刃後、裂地刺穿前施放，套裝 II 惡意讓整段鑽擊賦能並附加大量穿刺。",
            ),
            (
                "Rending Dash",
                ["Efficiency I", "Rapid Attacks I"],
                "<green>{位移清怪與狂怒球：}綁套裝 I 吃「武器專精：毀滅」擊殺 +1 榮耀，快速位移清怪兼拿狂怒球。",
            ),
            (
                "Herald of Blood",
                ["Magnified Area I", "Brutality II"],
                "<orange>{30 精魂：}引爆流血敵人連鎖清怪，搭配浴血之刃與血腥姿態旋風斬。",
            ),
        ]
    if stage_num == 3:
        return [
            (
                "Perforate",
                ["Close Combat I", "Brutality II", "Rapid Attacks I"],
                "<orange>{41 等前主打王技：}拿到滅世天切前繼續用「浴血之刃 → 煉獄戰吼 → 裂地刺穿」打王；41 等直接 1 換 1 替換成滅世天切。",
            ),
            (
                "Worldcutter",
                ["Combo Finisher II", "Close Combat I", "Efficiency I"],
                "<orange>{41 等起打王終結技（取代裂地刺穿）：}與旋風斬同綁套裝 II 不切武，連擊終結 II 吃滿 8 連擊 +50% 更多傷害並觸發惡意穿刺。",
            ),
            (
                "Cyclone",
                ["Magnified Area II", "Efficiency I", "Momentum"],
                "<green>{主要清怪與拔穿刺（3 輔助）：}清怪主力；41 等前輕轉拔裂地刺穿穿刺，41 等後轉 1 秒疊 8 連擊並抽出滅世天切穿刺。",
            ),
            (
                "Bloodied Blade",
                ["Rapid Attacks I", "Efficiency I"],
                "<orange>{血腥姿態：}按住進入血腥姿態，41 等前銜接裂地刺穿，41 等後維持旋風斬血波浪。",
            ),
            (
                "Sand Scour",
                ["Rapid Attacks I", "Efficiency I"],
                "<rgb(110, 195, 255)>{沙戮姿態（41 等後打王用）：}蓄力滅世天切前按住進入沙戮姿態，放出沙盤並抽出穿刺。",
            ),
            (
                "Rending Dash",
                ["Efficiency I", "Rapid Attacks I"],
                "<green>{位移清怪：}綁套裝 I 吃毀滅擊殺 +1 榮耀，帶狂怒球進王房。",
            ),
            (
                "Infernal Cry",
                ["Cooldown Recovery I", "Efficiency I"],
                "<orange>{打王賦能：}41 等前在浴血之刃後放給裂地刺穿；41 等後在沙塵斬後放給滅世天切（皆不破姿態），串效率 I 省魔。",
            ),
            (
                "Herald of Blood",
                ["Magnified Area II", "Brutality II"],
                "<orange>{30 精魂：}引爆競技場之血（二昇）與浴血之刃造成的失血連鎖爆炸。",
            ),
            (
                "War Banner",
                ["Prolonged Duration II", "Magnified Area I"],
                "<rgb(110, 195, 255)>{30 精魂：}滿 100 榮耀插旗，獲得 +25% 更多攻擊傷害與提高 25% 攻擊速度。",
            ),
        ]
    if stage_num == 4:
        return [
            (
                "Worldcutter",
                ["Burgeon II", "Combo Finisher II", "Heavy Swing", "Efficiency II"],
                "<orange>{打王終結技（4 輔助）：}旋風斬 1 秒（8 連擊）→ 沙塵斬 → 煉獄戰吼 → 狙擊者印記 → 滅世天切蓄滿釋放。",
            ),
            (
                "Cyclone",
                ["Magnified Area II", "Efficiency II", "Momentum"],
                "<green>{主要清怪與拔穿刺（3 輔助）：}效率 II（-40% 消耗）＋物理魔力偷取戒指，全程套裝 II 不切武器。",
            ),
            (
                "Bloodied Blade",
                ["Rapid Attacks I", "Efficiency II"],
                "<orange>{血腥姿態：}三昇防禦架勢每 4 秒偏斜自動給狂怒球，搭配狙擊者印記穩定維持姿態。",
            ),
            (
                "Sand Scour",
                ["Rapid Attacks I", "Efficiency II"],
                "<rgb(110, 195, 255)>{沙戮姿態：}滅世天切蓄力前按住進入沙戮姿態。",
            ),
            (
                "Rending Dash",
                ["Efficiency II", "Rapid Attacks I"],
                "<green>{位移清怪：}綁套裝 I 吃毀滅擊殺 +1 榮耀，位移清怪兼充能戰爭之旗與沙暴。",
            ),
            (
                "Infernal Cry",
                ["Cooldown Recovery II", "Efficiency II"],
                "<orange>{打王賦能：}沙塵斬後、滅世天切前施放（不破姿態），觸發惡意穿刺與額外火焰傷害，串效率 II 省魔。",
            ),
            (
                "Sandblast",
                ["Close Combat I", "Brutality II"],
                "<orange>{100 榮耀技能：}滿 100 榮耀施放，召喚環繞沙盤持續輸出並抽出穿刺。",
            ),
            (
                "Sniper's Mark",
                ["Cooldown Recovery II", "Efficiency II"],
                "<rgb(110, 195, 255)>{打王印記（第 4 章上限 8 等）：}滅世天切前施放，暴擊獲高暴傷與 3 顆狂怒球。",
            ),
            ("Herald of Blood", ["Magnified Area II", "Brutality II"], "<orange>{30 精魂：}引爆敵人失血連鎖清怪。"),
            (
                "War Banner",
                ["Prolonged Duration II", "Magnified Area II"],
                "<rgb(110, 195, 255)>{30 精魂：}打王滿 100 榮耀插旗，+25% 更多攻擊傷害與提高 25% 攻擊速度。",
            ),
        ]
    if stage_num in (5, 6):
        sm_cap = "上限 9 等（57 敏捷）" if stage_num == 5 else "上限 10 等（65 敏捷）"
        return [
            (
                "Worldcutter",
                ["Burgeon II", "Combo Finisher II", "Close Combat II", "Efficiency II"],
                "<orange>{打王終結技（4 輔助）：}貼王施放吃滿近身戰 II，終局前期補第 5 顆輔助「分量」。",
            ),
            (
                "Cyclone",
                ["Magnified Area II", "Efficiency II", "Rage III", "Momentum"],
                "<green>{主要清怪與疊怒（4 輔助）：}盛怒 III 邊轉邊疊盛怒並瞬間抽出惡意穿刺。",
            ),
            (
                "Bloodied Blade",
                ["Rapid Attacks II", "Efficiency II"],
                "<orange>{血腥姿態：}每 6 秒補一次，維持旋風斬血波浪清怪。",
            ),
            (
                "Sand Scour",
                ["Rapid Attacks II", "Heft"],
                "<rgb(110, 195, 255)>{沙戮姿態：}滅世天切蓄力前按住進入沙戮姿態。",
            ),
            (
                "Rending Dash",
                ["Efficiency II", "Rapid Attacks II"],
                "<green>{位移清怪：}綁套裝 I 吃毀滅擊殺 +1 榮耀，位移清怪兼充能戰爭之旗與沙暴。",
            ),
            (
                "Infernal Cry",
                ["Cooldown Recovery II", "Efficiency II"],
                "<orange>{打王賦能：}沙塵斬後、滅世天切前施放，觸發惡意穿刺與額外火焰傷害，串效率 II 省魔。",
            ),
            ("Sandblast", ["Close Combat II", "Heft"], "<orange>{100 榮耀技能：}滿 100 榮耀施放，召喚環繞沙盤。"),
            (
                "Sniper's Mark",
                ["Cooldown Recovery II", "Efficiency II"],
                f"<rgb(110, 195, 255)>{{打王印記（{sm_cap}）：}}滅世天切前施放，暴擊獲暴傷加成與 3 顆狂怒球。",
            ),
            (
                "Herald of Blood",
                ["Magnified Area II", "Brutality II", "Heft"],
                "<orange>{30 精魂：}引爆敵人失血連鎖清怪。",
            ),
            (
                "War Banner",
                ["Prolonged Duration II", "Magnified Area II"],
                "<rgb(110, 195, 255)>{30 精魂：}打王滿 100 榮耀插旗，+25% 更多攻擊傷害與提高 25% 攻擊速度。",
            ),
        ]

    # Endgame Stages 7-10 — 100% synced with audited duelist_v4_engine.py!
    if stage_num == 7:
        # Early Endgame (Lv75, Mana-based, 0 Lineage, 57/100 Spirit)
        return [
            (
                "Worldcutter",
                ["Combo Finisher II", "Burgeon II", "Close Combat II", "Heft", "Efficiency II"],
                "<orange>{打王終結技（5 輔助）：}效率 II＋戒指 2 物理魔力偷取可全程零藥水續航；與旋風斬同綁套裝 II 零切武。",
            ),
            (
                "Cyclone",
                ["Magnified Area II", "Momentum", "Efficiency II", "Rage III"],
                "<green>{清怪與疊連擊（4 輔助）：}王戰轉 1 秒疊滿 8 連擊並抽出惡意穿刺。",
            ),
            (
                "Bloodied Blade",
                ["Rapid Attacks II", "Efficiency II"],
                "<orange>{血腥姿態：}進入血腥姿態讓旋風斬發射血波浪（維持正常升級即可，續航充裕）。",
            ),
            (
                "Sand Scour",
                ["Rapid Attacks II", "Efficiency II"],
                "<rgb(110, 195, 255)>{沙戮姿態：}滅世天切蓄力前按住進入沙戮姿態（維持正常升級即可）。",
            ),
            (
                "Rending Dash",
                ["Efficiency II", "Rapid Attacks II"],
                "<green>{位移清怪：}綁套裝 I 吃毀滅擊殺 +1 榮耀，加速充能戰爭之旗與沙暴。",
            ),
            (
                "Infernal Cry",
                ["Cooldown Recovery II", "Efficiency II"],
                "<orange>{打王賦能（4.32 秒冷卻）：}套裝 II 震耳吶喊讓每輪滅世天切 100% 賦能並附加惡意穿刺，串效率 II 省魔。",
            ),
            (
                "Sandblast",
                ["Close Combat II", "Heft", "Magnified Area II"],
                "<orange>{100 榮耀技能：}滿 100 榮耀施放，20% 品質召喚 4 公尺環繞沙盤。",
            ),
            (
                "Sniper's Mark",
                ["Cooldown Recovery II", "Efficiency II"],
                "<rgb(110, 195, 255)>{打王印記（停在 12 等）：}滅世天切前施放，暴擊回滿 3 顆狂怒球。",
            ),
            (
                "Herald of Blood",
                ["Magnified Area II", "Brutality II", "Heft"],
                "<orange>{30 精魂：}引爆敵人失血連鎖清怪。",
            ),
            (
                "War Banner",
                ["Prolonged Duration II", "Magnified Area II"],
                "<rgb(110, 195, 255)>{27 精魂（20% 品質）：}滿 100 榮耀插旗，+25% 更多攻擊傷害與提高 25% 攻擊速度。",
            ),
        ]

    # Mid (8), Late (9), Chase (10) — Blood Magic via Blood Price + Cloak of Flame + 87/100 Spirit!
    if stage_num == 8:
        wc_sups = ["Combo Finisher II", "Burgeon II", "Close Combat II", "Heavy Swing", "Heft"]
        wc_note = "<orange>{打王終結技（5 輔助，0 傳承輔助）：}血之代價開啟祭血術後拔掉效率 II，改串沉重揮擊＋分量暴增物傷並觸發惡意穿刺。"
    elif stage_num == 9:
        wc_sups = ["Combo Finisher II", "Burgeon II", "Close Combat II", "Vorana's Siege", "Atalui's Bloodletting"]
        wc_note = "<orange>{打王終結技（5 輔助）：}升級沃拉娜的圍攻＋阿特路伊的出血（依生命消耗轉 30% 額外物理傷害，大幅放大惡意穿刺）。"
    else:
        chase_atalui = bool(end_result.get("chase_use_atalui", False)) if end_result is not None else False
        if chase_atalui:
            wc_sups = [
                "Rakiata's Flow",
                "Atalui's Bloodletting",
                "Rigwald's Ferocity",
                "Combo Finisher II",
                "Burgeon II",
            ]
            wc_note = "<orange>{打王終結技（21 等 20% 品質）：}萊基亞塔的流動反轉頭目 75% 元素抗性為 -75%，串阿特路伊的出血＋瑞佛的狂暴＋惡意穿刺，不受距離限制。"
        else:
            wc_sups = ["Rakiata's Flow", "Close Combat II", "Rigwald's Ferocity", "Combo Finisher II", "Burgeon II"]
            wc_note = "<orange>{打王終結技（21 等 20% 品質）：}萊基亞塔的流動反轉頭目 75% 元素抗性為 -75%，貼王吃滿近身戰 II＋瑞佛的狂暴＋惡意穿刺。"

    icry_end_note = (
        "<orange>{打王賦能（4.32 秒冷卻）：}套裝 II 震耳吶喊達成每輪 100% 賦能，觸發惡意穿刺與萊基亞塔的流動。"
        if stage_num == 10
        else "<orange>{打王賦能（4.32 秒冷卻）：}套裝 II 震耳吶喊達成每輪 100% 賦能，每輪穩定附加惡意穿刺。"
    )
    berserk_max_rage = (
        int(end_result["offense"]["max_rage"])
        if (end_result is not None and "max_rage" in end_result.get("offense", {}))
        else (39 if stage_num == 10 else 37)
    )
    sp_info = end_result.get("spirit", {}) if end_result is not None else {}
    act_sp_gems = set(end_result.get("active_spirit_gems", ())) if end_result is not None else set()
    include_berserk = (not act_sp_gems) or ("Berserk" in act_sp_gems)
    use_prec1 = bool(sp_info.get("use_precision1_on_berserk", int(sp_info.get("total", 100)) >= 97))
    use_vit = bool(sp_info.get("use_vitality", False))
    bar_out: list[tuple[str, list[str], str]] = [
        ("Worldcutter", wc_sups, wc_note),
        (
            "Cyclone",
            ["Magnified Area II", "Momentum", "Burgeon II", "Rage III", "Heft"],
            "<green>{清怪與拔穿刺（5 輔助）：}全程套裝 II 零切武，1 秒疊滿 8 連擊並抽出所有惡意穿刺。",
        ),
        (
            "Bloodied Blade",
            ["Rapid Attacks II", "Heft"],
            "<orange>{血腥姿態：}煉獄戰吼第二段賦能會強化浴血之刃，額外疊加惡意穿刺並維持血波浪。",
        ),
        (
            "Sand Scour",
            ["Rapid Attacks II", "Heft"],
            "<rgb(110, 195, 255)>{沙戮姿態（20% 品質 4 個沙盤）：}滅世天切蓄力前施放，延長沙暴衝擊並抽出穿刺。",
        ),
        (
            "Rending Dash",
            ["Rapid Attacks II", "Momentum"],
            "<green>{位移清怪：}綁套裝 I 吃毀滅擊殺 +1 榮耀，加速充能戰爭之旗與沙暴。",
        ),
        ("Infernal Cry", ["Cooldown Recovery II", "Tireless"], icry_end_note),
        (
            "Sandblast",
            ["Close Combat II", "Heft", "Magnified Area II"],
            "<orange>{100 榮耀技能（20% 品質）：}召喚 4 公尺環繞沙盤，持續輸出並高速抽取穿刺。",
        ),
        (
            "Sniper's Mark",
            ["Cooldown Recovery II"],
            "<rgb(110, 195, 255)>{打王印記（停在 12 等）：}滅世天切前施放，暴擊獲高額暴傷並回滿 3 顆狂怒球。",
        ),
        (
            "Herald of Blood",
            ["Magnified Area II", "Brutality II", "Heft", "Vitality II"]
            if use_vit
            else ["Magnified Area II", "Brutality II", "Heft"],
            "<orange>{70 精魂（本體 30＋活力 II 40）：}引爆敵人失血連鎖清怪，並以多餘精魂附加活力 II 提供每秒 2% 最大生命回復。"
            if use_vit
            else "<orange>{30 精魂：}引爆敵人失血連鎖清怪。",
        ),
        (
            "War Banner",
            ["Prolonged Duration II", "Magnified Area II"],
            "<rgb(110, 195, 255)>{27 精魂（20% 品質）：}滿 100 榮耀插旗，+25% 更多攻擊傷害與提高 25% 攻擊速度。",
        ),
    ]
    if include_berserk:
        if use_prec1:
            bar_out.append(
                (
                    "Berserk",
                    ["Precision I"],
                    f"<orange>{{40 精魂（本體 30＋精準 I 10，20% 品質）：}}{berserk_max_rage} 層盛怒提供 +{68 if stage_num == 8 else 69}% 盛怒效果與 +30% 命中率，高生命偷取輕鬆覆蓋掉血。",
                )
            )
        else:
            bar_out.append(
                (
                    "Berserk",
                    [],
                    f"<orange>{{30 精魂（本體 30，20% 品質；精魂上限不足故卸除精準 I）：}}{berserk_max_rage} 層盛怒提供 +{68 if stage_num == 8 else 69}% 盛怒效果，高生命偷取輕鬆覆蓋掉血。",
                )
            )
    return bar_out


ZH_BASE_MAP = {
    "Amber Amulet": "琥珀護身符",
    "Amethyst Ring": "紫晶戒指",
    "Diamond": "鑽石",
    "Emerald": "綠寶石",
    "Fierce Greathelm": "兇猛巨盔",
    "Greatsword": "宏偉巨劍",
    "Heavy Belt": "重革腰帶",
    "Massive Mitts": "巨型長手套",
    "Prismatic Ring": "三相戒指",
    "Ruby": "紅寶石",
    "Sapphire": "藍寶石",
    "Silk Robe": "絲質之袍",
    "Stellar Amulet": "恆星項鍊",
    "Tasalian Greaves": "塔薩里奧脛甲",
    "Time-Lost Diamond": "時光遺落鑽石",
    "Time-Lost Emerald": "時光遺落綠寶石",
    "Time-Lost Ruby": "時光遺落紅寶石",
    "Time-Lost Sapphire": "時光遺落藍寶石",
    "Utility Belt": "實用腰帶",
    "Vaal Greaves": "瓦爾脛甲",
    "Vaal Mitts": "瓦爾長手套",
}
ZH_UNIQUE_MAP = {
    "Against the Darkness": "力抗黑暗",
    "Blood Price": "血之代價",
    "Cloak of Flame": "烈炎之袍",
    "Controlled Metamorphosis": "受控蛻變",
    "Flesh Crucible": "血肉熔爐",
    "From Nothing": "虛空之中",
    "Heart of the Well": "源泉之心",
    "Hinekora's Sight": "悉妮蔻拉之眼",
    "Mageblood": "魔血",
    "Megalomaniac": "妄想症",
    "Prism of Belief": "信仰棱鏡",
}
ZH_KEYSTONE_MAP: dict[str, str] = {
    "Ancestral Bond": "先祖魂約",
    "Arcane Archery": "奧術射術",
    "Avatar of Fire": "火之化身",
    "Blackflame Covenant": "黑焰契約",
    "Blood Magic": "祭血術",
    "Bulwark": "壁壘",
    "Chaos Inoculation": "異靈之體",
    "Conduit": "能量連結",
    "Crimson Assault": "緋紅突襲",
    "Eldritch Battery": "異能魔力",
    "Elemental Equilibrium": "元素之相",
    "Embrace the Night": "擁抱黑夜",
    "Emergency Aid": "緊急救援",
    "Eternal Youth": "青春永駐",
    "Giant's Blood": "巨人之血",
    "Glancing Blows": "擦身一擊",
    "Heartstopper": "心跳驟停",
    "Hollow Palm Technique": "空掌之術",
    "Indomitable Will": "不屈意志",
    "Iron Reflexes": "霸體",
    "Lord of the Wilds": "荒野之王",
    "Mind Over Matter": "心靈昇華",
    "Necromantic Talisman": "死靈護符",
    "Oasis": "綠洲",
    "Pain Attunement": "苦痛靈曲",
    "Primal Hunger": "原始飢渴",
    "Resolute Technique": "堅毅之心",
    "Resonance": "共鳴",
    "Ritual Cadence": "儀式韻律",
    "Scarred Faith": "傷痕信仰",
    "Trarthan Ingenuity": "特拉圖斯巧思",
    "Trusted Kinship": "信賴同盟",
    "Unwavering Stance": "烈士意志",
    "Vaal Pact": "瓦爾冥約",
    "Whispers of Doom": "滅世之語",
    "Wildsurge Incantation": "狂湧咒語",
    "Withering Disintegration": "凋零瓦解",
    "Zealot's Oath": "狂熱誓言",
}
ZH_NOTABLE_MAP: dict[str, str] = {
    "Acceleration": "加速",
    "Admonisher": "告誡者",
    "Adrenaline Rush": "腎上腺素激增",
    "Agile Succession": "敏捷演替",
    "Barbaric Strength": "蠻荒之力",
    "Battle Fever": "戰鬥狂熱",
    "Battle Trance": "戰鬥恍惚",
    "Blade Catcher": "接刃手",
    "Blood Rush": "血脈奔湧",
    "Bloodletting": "放血",
    "Blurred Motion": "無影行蹤",
    "Bolstering Yell": "壯膽咆哮",
    "Bond of the Wolf": "狼之羈絆",
    "Breaking Point": "臨界點",
    "Brinerot Ferocity": "海盜兇殘",
    "Burning Strikes": "灼熱打擊",
    "Chakra of Life": "生命脈輪",
    "Chakra of Rhythm": "韻律脈輪",
    "Champion of Sarn": "薩恩之冠",
    "Champion of Theopolis": "費歐普羅斯之冠",
    "Colossal Weapon": "巨型武器",
    "Concussive Attack": "連續攻擊",
    "Cooked": "熟透",
    "Crushing Fear": "死懼碎擊",
    "Crushing Judgement": "粉碎審判",
    "Crushing Verdict": "粉碎裁決",
    "Deafening Cries": "震耳吶喊",
    "Deep Trance": "深度恍惚",
    "Desensitisation": "麻木適應",
    "Direct Approach": "直搗黃龍",
    "Dispatch Foes": "殲滅強敵",
    "Distant Dreamer": "遠方夢境者",
    "Dizzying Sweep": "眩旋橫掃",
    "Drenched": "浸透",
    "Enhanced Reflexes": "強化反射",
    "Escape Strategy": "脫身策略",
    "Finality": "終結",
    "Finish the Job": "斬草除根",
    "Giantslayer": "泰坦殺手",
    "Goring": "刺穿",
    "Grace of the Ancestors": "先祖恩澤",
    "Greatsword": "巨劍專精",
    "Hale Heart": "強健之心",
    "Heavy Frost": "重霜",
    "Heavy Weaponry": "重型武器",
    "Honed Blade": "精磨利刃",
    "Jack of all Trades": "博學多才",
    "Killer Instinct": "殺手本能",
    "Lightning Rod": "避雷針",
    "Mass Hysteria": "群體癲狂",
    "Master Fletching": "造箭大師",
    "Overwhelm": "鎮壓",
    "Overwhelming Strike": "鎮壓打擊",
    "Patient Barrier": "沉著屏障",
    "Polymathy": "通才",
    "Precision Salvo": "精準齊射",
    "Price of Freedom": "自由之代價",
    "Pure Chaos": "純粹混沌",
    "Pure Power": "純粹力量",
    "Reaching Strike": "延伸打擊",
    "Reinvigoration": "重新振作",
    "Sand in the Eyes": "迷眼飛沙",
    "Savagery": "野蠻",
    "Savoured Blood": "鮮味之血",
    "Shatter Palm": "碎掌",
    "Shattering": "碎裂",
    "Singular Purpose": "專一意志",
    "Sniper": "狙擊手",
    "Spaghettification": "麵條化",
    "Spectral Ward": "靈體護衛",
    "Stormcharged": "風暴充能",
    "Stylebender": "風格轉換",
    "Subterfuge Mask": "詭計面具",
    "Tainted Strike": "汙染打擊",
    "Tenfold Attacks": "十重打擊",
    "The Frenzied Bear": "狂暴巨熊",
    "Throatseeker": "割喉者",
    "Titanic": "泰坦之力",
    "Unforgiving": "嚴苛",
    "Urgent Call": "緊急呼喚",
    "Viciousness": "兇殘",
    "Wild Storm": "狂野風暴",
}
ZH_RING_MAP: dict[str, str] = {
    "Very Small": "極小型",
    "Small": "小型",
    "Medium-Small": "中小型",
    "Medium": "中型",
    "Medium-Large": "中大型",
    "Large": "大型",
    "Very Large": "極大型",
    "Massive": "巨型",
}
ZH_PRISM_SKILL_MAP: dict[str, str] = {
    "Worldcutter": "滅世天切",
    "Cyclone": "旋風斬",
    "Bloodied Blade": "浴血之刃",
    "Sand Scour": "沙塵斬",
    "Rending Dash": "風切突刺",
    "Infernal Cry": "煉獄戰吼",
    "Sandblast": "沙暴衝擊",
    "Seething Metal": "沸騰之鐵",
    "Gladiator's Prowess": "角鬥士之威",
    "Herald of Blood": "鮮血之捷",
    "War Banner": "戰爭之旗",
    "Berserk": "狂戰",
    "Sniper's Mark": "狙擊者印記",
}


def _translate_passive_node_name_zh(name: str) -> str:
    if name in ZH_KEYSTONE_MAP:
        return ZH_KEYSTONE_MAP[name]
    if name in ZH_NOTABLE_MAP:
        return ZH_NOTABLE_MAP[name]
    for nid, nobj in RAW_NODES.items():
        if nobj.get("name") == name:
            return f"核心天賦節點 #{nid}"
    return "指定核心天賦節點"


def _jewel_display_name_zh(jw: dict) -> str:
    if jw["rarity"] == "Unique":
        return ZH_UNIQUE_MAP[jw["name"]]
    if jw.get("family") in ("time_lost", "standard_rare"):
        base_zh = ZH_BASE_MAP[jw["base"]]
        return f"稀有{base_zh}珠寶" if jw.get("family") == "standard_rare" else f"{base_zh}珠寶"
    return ZH_SLOT_RARE_NAME.get(jw["slot"], "稀有珠寶")


ZH_AUG_MAP = {
    "Farrul's Rune of the Chase": "費爾羅的追擊符文",
    "Greater Body Rune": "高階肉體符文",
    "Greater Iron Rune (Weapon)": "高階鍛鐵符文",
    "Idol of Sirrius": "席里斯魔偶",
    "Perfect Iron Rune (Weapon)": "完美鍛鐵符文",
}
ZH_SLOT_RARE_NAME = {
    "Weapon2": "稀有雙手巨劍",
    "Helm1": "稀有護甲頭盔",
    "BodyArmour1": "稀有護甲胸甲",
    "Gloves1": "稀有護甲手套",
    "Boots1": "稀有護甲鞋子",
    "Amulet1": "稀有項鍊",
    "Ring1": "稀有戒指 1",
    "Ring2": "稀有戒指 2",
    "Belt1": "稀有腰帶",
    "Jewel1": "稀有紅寶石珠寶",
    "Jewel2": "稀有紅寶石珠寶",
    "Jewel3": "稀有紅寶石珠寶",
}


def translate_mod_zh(line: str) -> str:
    s = line.strip()
    exact = {
        "Blood Magic": "祭血術",
        "Cannot be Blinded": "不會被致盲",
        "Corrupted": "已汙染",
        "Inevitable Attack Critical Hits": "絕對暴擊",
        "Enemies in your Presence have at least 10% of Life Reserved": "在你存在範圍內的敵人至少擁有 10% 生命保留",
        "50% of Physical Damage taken as Fire Damage": "承受的 50% 物理傷害轉為火焰傷害",
        "25 to 35 Fire Thorns damage": "25 至 35 火焰荊棘傷害",
        "40% reduced Ignite Duration on you": "你身上的點燃持續時間縮短 40%",
        "Gain 1 Rage on Melee Hit": "近戰擊中時獲得 1 層盛怒",
        "Has 3 Charm Slots": "擁有 3 個護符欄位",
        "All Mage's Legacies have 40% increased effect per duplicate Mage's Legacy you have": "每擁有 1 個重複的魔遺，所有魔遺效果提高 40%",
        "Mageblood Legacy (2x Silver): +42% increased Skill Speed": "魔遺（雙白銀）：技能速度提高 42%",
        "Mageblood Legacy (Bismuth): +63% to all Elemental Resistances": "魔遺（鉍晶）：全部元素抗性 +63%",
        "Mageblood Legacy (Quicksilver): +42% increased Movement Speed": "魔遺（水銀）：移動速度提高 42%",
        "20% of Flasks Recovery applied Instantly": "20% 藥劑恢復立即生效",
        "20% of Flask Recovery applied Instantly": "20% 藥劑恢復立即生效",
        "25% increased Melee Strike Range with this weapon": "此武器近戰打擊範圍提高 25%",
        "25% increased Stun Threshold": "暈眩門檻提高 25%",
        "Has 1 Charm Slot": "擁有 1 個護符欄位",
        "You cannot be Maimed": "你無法被癱瘓",
        "You cannot be Hindered": "你無法被阻礙",
        "Corrupted Blood cannot be inflicted on you": "你不會受到腐化之血影響",
        "Passives in Radius can be Allocated without being connected to your tree": "半徑內的天賦無需連結天賦樹即可配置",
        "Upgrades Radius to Medium": "半徑升級為中型",
        "Upgrades Radius to Large": "半徑升級為大型",
    }
    if s in exact:
        return exact[s]

    # Prefix-recursive rules for Time-Lost / Against the Darkness radius grant lines
    m_sm = re.match(r"^Small Passive Skills in Radius also grant (.+)$", s)
    if m_sm:
        return f"半徑內小型天賦額外賦予：{translate_mod_zh(m_sm.group(1))}"
    m_nb = re.match(r"^Notable Passive Skills in Radius also grant (.+)$", s)
    if m_nb:
        return f"半徑內核心天賦額外賦予：{translate_mod_zh(m_nb.group(1))}"

    # Keystone / Notable / Ring / Skill-name parameterized unique jewel lines
    m_fn = re.match(r"^Passives in radius of (.+) can be Allocated without being connected to your tree$", s)
    if m_fn:
        ks_zh = _translate_passive_node_name_zh(m_fn.group(1).strip())
        return f"「{ks_zh}」半徑內的天賦無需連結天賦樹即可配置"
    m_ring = re.match(r"^Only affects Passives in (.+) Ring$", s)
    if m_ring:
        r_zh = ZH_RING_MAP.get(m_ring.group(1).strip(), "指定")
        return f"僅影響{r_zh}環狀範圍內的天賦"
    m_alloc = re.match(r"^Allocates (.+)$", s)
    if m_alloc:
        nd_zh = _translate_passive_node_name_zh(m_alloc.group(1).strip())
        return f"配置「{nd_zh}」"
    m_prism = re.match(r"^\+(\d+) to Level of all (.+) Skills$", s)
    if m_prism and m_prism.group(2) != "Melee":
        sk_zh = ZH_PRISM_SKILL_MAP.get(m_prism.group(2).strip(), "指定")
        return f"{sk_zh}技能等級 +{m_prism.group(1)}"

    pats = [
        (r"^\+(\d+) to maximum Life$", r"+\1 最大生命"),
        (r"^\+(\d+) to maximum Mana$", r"+\1 最大魔力"),
        (r"^\+(\d+) to maximum Energy Shield$", r"+\1 最大能量護盾"),
        (r"^\+([0-9.]+) to Spirit$", r"+\1 精魂"),
        (r"^\+(\d+) to Accuracy Rating$", r"+\1 命中值"),
        (r"^\+(\d+) to Evasion Rating$", r"+\1 閃避值"),
        (r"^\+([0-9.]+) to Strength$", r"+\1 力量"),
        (r"^\+([0-9.]+) to Dexterity$", r"+\1 敏捷"),
        (r"^\+([0-9.]+) to Intelligence$", r"+\1 智慧"),
        (r"^\+(\d+) to all Attributes$", r"+\1 點全部能力值"),
        (r"^\+(\d+) to Stun Threshold$", r"+\1 暈眩門檻"),
        (r"^\+([0-9.]+) to Maximum Rage$", r"+\1 最大盛怒上限"),
        (r"^\+([0-9.]+)% to Fire Resistance$", r"+\1% 火焰抗性"),
        (r"^\+([0-9.]+)% to Cold Resistance$", r"+\1% 冰冷抗性"),
        (r"^\+([0-9.]+)% to Lightning Resistance$", r"+\1% 閃電抗性"),
        (r"^\+([0-9.]+)% to Chaos Resistance$", r"+\1% 混沌抗性"),
        (r"^\+([0-9.]+)% to all Elemental Resistances$", r"+\1% 全部元素抗性"),
        (r"^(-[0-9.]+)% to all Elemental Resistances$", r"\1% 全部元素抗性"),
        (r"^\+([0-9.]+)% to Maximum Fire Resistance$", r"+\1% 最大火焰抗性"),
        (r"^\+([0-9.]+)% to Maximum Cold Resistance$", r"+\1% 最大冰冷抗性"),
        (r"^\+([0-9.]+)% to Maximum Lightning Resistance$", r"+\1% 最大閃電抗性"),
        (r"^\+([0-9.]+)% to Maximum Chaos Resistance$", r"+\1% 最大混沌抗性"),
        (r"^\+([0-9.]+)% to all Maximum Elemental Resistances$", r"+\1% 全部最大元素抗性"),
        (r"^\+(\d+)% to Critical Damage Bonus$", r"+\1% 暴擊傷害加成"),
        (r"^\+(\d+) to Level of all Melee Skills$", r"所有近戰技能等級 +\1"),
        (r"^\+(\d+) to Level of all Worldcutter Skills$", r"滅世天切技能等級 +\1"),
        (r"^([0-9.]+)% increased Physical Damage$", r"物理傷害提高 \1%"),
        (r"^([0-9.]+)% increased Global Physical Damage$", r"全域物理傷害提高 \1%"),
        (r"^([0-9.]+)% increased Attack Damage$", r"攻擊傷害提高 \1%"),
        (r"^([0-9.]+)% increased Melee Damage$", r"近戰傷害提高 \1%"),
        (r"^([0-9.]+)% increased Damage with Swords$", r"劍類傷害提高 \1%"),
        (r"^([0-9.]+)% increased Elemental Damage$", r"元素傷害提高 \1%"),
        (r"^([0-9.]+)% increased Fire Damage$", r"火焰傷害提高 \1%"),
        (r"^([0-9.]+)% increased Cold Damage$", r"冰冷傷害提高 \1%"),
        (r"^([0-9.]+)% increased Lightning Damage$", r"閃電傷害提高 \1%"),
        (r"^([0-9.]+)% increased Chaos Damage$", r"混沌傷害提高 \1%"),
        (r"^([0-9.]+)% increased Global Armour, Evasion and Energy Shield$", r"全域護甲、閃避與能量護盾提高 \1%"),
        (r"^([0-9.]+)% increased Armour$", r"護甲值提高 \1%"),
        (r"^([0-9.]+)% increased Evasion Rating$", r"閃避值提高 \1%"),
        (r"^([0-9.]+)% increased maximum Life$", r"最大生命提高 \1%"),
        (r"^([0-9.]+)% increased maximum Energy Shield$", r"最大能量護盾提高 \1%"),
        (r"^([0-9.]+)% increased Accuracy Rating$", r"命中值提高 \1%"),
        (r"^([0-9.]+)% increased Strength$", r"力量提高 \1%"),
        (r"^([0-9.]+)% increased Dexterity$", r"敏捷提高 \1%"),
        (r"^([0-9.]+)% increased Intelligence$", r"智慧提高 \1%"),
        (r"^([0-9.]+)% increased Attack Speed$", r"攻擊速度提高 \1%"),
        (r"^([0-9.]+)% increased Skill Speed$", r"技能速度提高 \1%"),
        (r"^([0-9.]+)% increased Cast Speed$", r"施放速度提高 \1%"),
        (r"^([0-9.]+)% increased Movement Speed$", r"移動速度提高 \1%"),
        (r"^([0-9.]+)% increased Critical Hit Chance$", r"暴擊率提高 \1%"),
        (r"^([0-9.]+)% increased Critical Hit Chance for Spells$", r"法術暴擊率提高 \1%"),
        (r"^([0-9.]+)% increased Critical Damage Bonus$", r"暴擊傷害加成提高 \1%"),
        (r"^([0-9.]+)% increased Critical Spell Damage Bonus$", r"法術暴擊傷害加成提高 \1%"),
        (r"^([0-9.]+)% increased Area of Effect$", r"範圍效果提高 \1%"),
        (r"^([0-9.]+)% increased amount of Life Leeched$", r"生命偷取量提高 \1%"),
        (r"^([0-9.]+)% increased amount of Mana Leeched$", r"魔力偷取量提高 \1%"),
        (r"^([0-9.]+)% increased Life Regeneration rate$", r"生命回復率提高 \1%"),
        (r"^([0-9.]+)% increased Mana Regeneration Rate$", r"魔力回復率提高 \1%"),
        (r"^([0-9.]+)% increased Mana Regeneration Rate while moving$", r"移動時魔力回復率提高 \1%"),
        (r"^([0-9.]+)% increased Cooldown Recovery Rate$", r"冷卻恢復速度提高 \1%"),
        (r"^([0-9.]+)% increased Warcry Cooldown Recovery Rate$", r"戰吼冷卻恢復速度提高 \1%"),
        (r"^([0-9.]+)% increased Warcry Speed$", r"戰吼速度提高 \1%"),
        (r"^([0-9.]+)% increased Impale Magnitude$", r"穿刺效果強度提高 \1%"),
        (r"^([0-9.]+)% increased Bleeding Duration$", r"流血持續時間延長 \1%"),
        (r"^([0-9.]+)% increased Magnitude of Bleeding you inflict$", r"造成流血效果強度提高 \1%"),
        (r"^Damaging Ailments deal damage ([0-9.]+)% faster$", r"傷害性異常狀態造成傷害速度加快 \1%"),
        (r"^Debuffs on you expire ([0-9.]+)% faster$", r"你身上的減益效果消退速度加快 \1%"),
        (r"^([0-9.]+)% reduced Slowing Potency of Debuffs on You$", r"你身上減益效果的緩速強度降低 \1%"),
        (r"^([0-9.]+)% increased Armour Break Duration$", r"破甲持續時間延長 \1%"),
        (r"^Break ([0-9.]+)% increased Armour$", r"破甲量提高 \1%"),
        (r"^([0-9.]+)% increased Stun Threshold$", r"暈眩門檻提高 \1%"),
        (r"^([0-9.]+)% increased Stun Buildup$", r"暈眩累積提高 \1%"),
        (r"^([0-9.]+)% increased Skill Effect Duration$", r"技能效果持續時間延長 \1%"),
        (r"^([0-9.]+)% increased Flask Effect Duration$", r"藥劑效果持續時間延長 \1%"),
        (r"^([0-9.]+)% increased Flask Charges gained$", r"獲得藥劑充能提高 \1%"),
        (r"^([0-9.]+)% increased Mana Cost Efficiency$", r"魔力消耗效率提高 \1%"),
        (r"^([0-9.]+)% increased Culling Strike Threshold$", r"撲殺門檻提高 \1%"),
        (r"^([0-9.]+)% increased Exposure Effect$", r"曝曬效果提高 \1%"),
        (r"^([0-9.]+)% increased Ice Crystal Life$", r"冰晶生命提高 \1%"),
        (r"^([0-9.]+)% increased chance to inflict Ailments$", r"造成異常狀態的機率提高 \1%"),
        (r"^([0-9.]+)% increased Elemental Ailment Threshold$", r"元素異常狀態門檻提高 \1%"),
        (r"^([0-9.]+)% chance to Poison on Hit$", r"擊中有 \1% 機率造成中毒"),
        (r"^([0-9.]+)% chance for Lightning Damage with Hits to be Lucky$", r"擊中閃電傷害有 \1% 機率為幸運"),
        (r"^([0-9.]+)% increased Damage while your Companion is in your Presence$", r"夥伴在存在範圍內時傷害提高 \1%"),
        (r"^([0-9.]+)% increased speed of Recoup Effects$", r"傷害轉化恢復速度提高 \1%"),
        (r"^([0-9.]+)% of Physical Damage prevented Recouped as Life$", r"格擋減免物理傷害的 \1% 轉化為生命恢復"),
        (r"^([0-9.]+)% of Damage taken Recouped as Mana$", r"承受傷害的 \1% 轉化為魔力恢復"),
        (r"^Recover ([0-9.]+)% of maximum Life on Killing a Poisoned Enemy$", r"擊殺中毒敵人時回復 \1% 最大生命"),
        (
            r"^Regenerate ([0-9.]+)% of maximum Life per Second if you've used a Life Flask in the past 10 seconds$",
            r"過去 10 秒內使用過生命藥劑時每秒回復 \1% 最大生命",
        ),
        (r"^Charms applied to you have ([0-9.]+)% increased Effect$", r"套用於你的護符效果提高 \1%"),
        (
            r"^([0-9.]+)% chance when a Charm is used to use another Charm without consuming Charges$",
            r"使用護符時有 \1% 機率不消耗充能觸發另一護符",
        ),
        (r"^Recover ([0-9.]+)% of maximum Mana when a Charm is used$", r"使用護符時回復 \1% 最大魔力"),
        (r"^Charms gain ([0-9.]+) charges per Second$", r"護符每秒獲得 \1 充能"),
        (r"^Life Flasks gain ([0-9.]+) charges per Second$", r"生命藥劑每秒獲得 \1 充能"),
        (r"^Mana Flasks gain ([0-9.]+) charges per Second$", r"魔力藥劑每秒獲得 \1 充能"),
        (r"^\+([0-9.]+)% Surpassing chance to Pierce a target$", r"+\1% 超越穿透目標機率"),
        (r"^\+([0-9.]+)% to Thorns Critical Hit Chance$", r"+\1% 荊棘暴擊率"),
        (
            r"^Gain Physical Thorns damage equal to ([0-9.]+)% of Item Armour on Equipped Body Armour$",
            r"獲得等同裝備胸甲護甲值 \1% 的物理荊棘傷害",
        ),
        (
            r"^([0-9.]+)% chance for Trigger skills to refund half of Energy Spent$",
            r"觸發技能有 \1% 機率返還一半消耗能量",
        ),
        (
            r"^Add ([0-9.]+)% of maximum Energy Shield to your Ailment Threshold$",
            r"將 \1% 最大能量護盾計入異常狀態門檻",
        ),
        (r"^Add ([0-9.]+)% of maximum Energy Shield to your Stun Threshold$", r"將 \1% 最大能量護盾計入暈眩門檻"),
        (
            r"^Minions gain ([0-9.]+)% of their maximum Life as Extra maximum Energy Shield$",
            r"召喚物獲得 \1% 最大生命的額外最大能量護盾",
        ),
        (r"^Minions Regenerate ([0-9.]+)% of maximum Life per second$", r"召喚物每秒回復 \1% 最大生命"),
        (r"^Minions Revive ([0-9.]+)% faster$", r"召喚物復活速度加快 \1%"),
        (r"^Minions have ([0-9.]+)% increased Attack and Cast Speed$", r"召喚物攻擊與施放速度提高 \1%"),
        (r"^Minions have ([0-9.]+)% increased Critical Hit Chance$", r"召喚物暴擊率提高 \1%"),
        (r"^Minions have \+([0-9.]+)% to all Elemental Resistances$", r"召喚物全部元素抗性 +\1%"),
        (r"^Minions have ([0-9.]+)% additional Physical Damage Reduction$", r"召喚物獲得額外 \1% 物理傷害減免"),
        (
            r"^([0-9.]+)% increased Damage with Hits against Rare and Unique Enemies$",
            r"對稀有與傳奇敵人的擊中傷害提高 \1%",
        ),
        (
            r"^([0-9.]+)% increased Attack Speed while a Rare or Unique Enemy is in your Presence$",
            r"存在範圍內有稀有或傳奇敵人時攻擊速度提高 \1%",
        ),
        (r"^([0-9.]+)% increased Armour from Equipped Body Armour$", r"裝備胸甲護甲值提高 \1%"),
        (r"^([0-9.]+)% increased Evasion Rating from Equipped Body Armour$", r"裝備胸甲閃避值提高 \1%"),
        (r"^([0-9.]+)% increased Energy Shield from Equipped Body Armour$", r"裝備胸甲能量護盾提高 \1%"),
        (r"^([0-9.]+)% of Leech is Instant$", r"\1% 偷取效果立即生效"),
        (r"^Gain ([0-9.]+)% of Damage as Extra Fire Damage$", r"獲得 \1% 傷害的額外火焰傷害"),
        (r"^Gain ([0-9.]+)% of Damage as Extra Cold Damage$", r"獲得 \1% 傷害的額外冰冷傷害"),
        (r"^Gain ([0-9.]+)% of Damage as Extra Lightning Damage$", r"獲得 \1% 傷害的額外閃電傷害"),
        (r"^Gain ([0-9.]+)% of Damage as Extra Chaos Damage$", r"獲得 \1% 傷害的額外混沌傷害"),
        (r"^Damage Penetrates ([0-9.]+)% Fire Resistance$", r"傷害穿透 \1% 火焰抗性"),
        (r"^Damage Penetrates ([0-9.]+)% Cold Resistance$", r"傷害穿透 \1% 冰冷抗性"),
        (r"^Damage Penetrates ([0-9.]+)% Lightning Resistance$", r"傷害穿透 \1% 閃電抗性"),
        (r"^([0-9.]+)% chance to inflict Bleeding$", r"\1% 機率造成流血"),
        (r"^([0-9.]+)% chance to Aggravate Bleeding on targets you Hit with Attacks$", r"攻擊擊中有 \1% 機率加重流血"),
        (r"^([0-9.]+)% increased Effect of Small Passive Skills in Radius$", r"半徑內小型天賦效果提高 \1%"),
        (r"^([0-9.]+)% reduced Effect of Small Passive Skills in Radius$", r"半徑內小型天賦效果降低 \1%"),
        (r"^([0-9.]+)% increased Effect of Notable Passive Skills in Radius$", r"半徑內核心天賦效果提高 \1%"),
        (r"^([0-9.]+)% less Damage$", r"傷害總降 \1%"),
        (r"^([0-9.]+)% less Defences$", r"防禦總降 \1%"),
        (r"^([0-9.]+)% less maximum Life$", r"最大生命總降 \1%"),
        (r"^([0-9.]+)% less maximum Mana$", r"最大魔力總降 \1%"),
        (r"^([0-9.]+)% less Movement Speed$", r"移動速度總降 \1%"),
        (r"^([0-9.]+)% less Spirit$", r"精魂總降 \1%"),
        (r"^([0-9.]+)% reduced Freeze Duration on you$", r"你身上的冰凍持續時間縮短 \1%"),
        (r"^([0-9.]+)% reduced Ignite Duration on you$", r"你身上的點燃持續時間縮短 \1%"),
        (r"^([0-9.]+)% reduced Shock [Dd]uration on you$", r"你身上的感電持續時間縮短 \1%"),
        (r"^([0-9.]+)% increased Glory generation for Banner Skills$", r"戰旗技能榮耀獲取提高 \1%"),
        (r"^([0-9.]+)% of Skill Mana Costs Converted to Life Costs$", r"\1% 技能魔力消耗轉為生命消耗"),
        (r"^([0-9.]+)% of Damage taken Recouped as Life$", r"承受傷害的 \1% 轉化為生命恢復"),
        (r"^([0-9.]+)% of Damage is taken from Mana before Life$", r"\1% 傷害先由魔力承擔"),
        (r"^Gain ([0-9.]+) Rage when Hit by an Enemy$", r"被敵人擊中時獲得 \1 層盛怒"),
        (r"^Recover ([0-9.]+)% of maximum Life on Kill$", r"擊殺時回復 \1% 最大生命"),
        (r"^Recover ([0-9.]+)% of maximum Mana on Kill$", r"擊殺時回復 \1% 最大魔力"),
        (r"^Empowered Attacks deal ([0-9.]+)% increased Damage$", r"賦能攻擊傷害提高 \1%"),
        (r"^Adds (\d+) to (\d+) Physical Damage to Attacks$", r"攻擊附加 \1 至 \2 點物理傷害"),
        (r"^Adds (\d+) to (\d+) Physical Damage$", r"附加 \1 至 \2 點物理傷害"),
        (
            r"^Attacks gain added Physical damage equal to (\d+)% of their Life Cost$",
            r"攻擊獲得相當於生命消耗 \1% 的附加物理傷害",
        ),
        (r"^Leech ([0-9.]+)% of Physical Attack Damage as Life$", r"偷取 \1% 物理攻擊傷害作為生命"),
        (r"^Leech ([0-9.]+)% of Physical Attack Damage as Mana$", r"偷取 \1% 物理攻擊傷害作為魔力"),
        (r"^(\d+)% increased Area of Effect for Attacks$", r"攻擊範圍效果提高 \1%"),
        (r"^Culling Strike against Unique Enemies$", r"對傳奇敵人具有撲殺效果"),
    ]
    for pat, rep in pats:
        m = re.match(pat, s)
        if m:
            return re.sub(pat, rep, s)
    raise AssertionError(f"Untranslated MAA item mod line: {s!r}")


def stage_gear_notes(stage_num: int, gear_list: list[dict] | None = None) -> list[dict]:
    """Official zh-TW gear slot hints for Master at Arms Sword v7.1."""
    if stage_num <= 6:
        weps = {
            1: "選物理秒傷最高的雙手劍（半手劍 5 等 → 吸血長劍 9 等自帶物理生命偷取），插鍛鐵符文。",
            2: "選物理秒傷最高的雙手劍（祭儀長劍 23 等 → 弧形彎刀 27 等），鎖定到套裝 I（毀滅：風切突刺）與套裝 II（惡意：旋風斬／戰吼）。",
            3: "選物理秒傷最高的雙手劍（鋸齒大劍 37 等），鎖定到套裝 I 與 II，插 2 顆鍛鐵符文。",
            4: "高物理秒傷雙手劍（雙手大劍 51 等自帶對傳奇撲殺），鎖定到套裝 I 與 II，插 2 顆鍛鐵符文。",
            5: "高物理秒傷雙手劍（蒙坦特大劍 56 等自帶攻擊範圍），鎖定到套裝 I 與 II，插 2 顆高階鍛鐵符文。",
            6: "高物理秒傷雙手劍（貪婪之劍 65 等自帶物理生命偷取），維持鎖定到套裝 I 與 II。",
        }
        arm_note = (
            "章節防具：優先補元素抗性（勿為負）、最大生命與護甲值。"
            if stage_num <= 5
            else "補滿 75% 元素抗性與生命；終局可直接換「烈炎之袍（絲質之袍）」50% 物轉火大幅提升物理耐打度。"
        )
        w_lbl = "武器套裝 I" if stage_num == 1 else "武器鎖定套裝 I（毀滅：風切突刺清怪）"
        w_entries = [
            {
                "inventory_id": "Weapon1",
                "slot_x": 0,
                "slot_y": 0,
                "level_interval": [1, 100],
                "additional_text": f"<orange>{{雙手劍（第 {stage_num} 章，{w_lbl}）：}}{weps[stage_num]}",
            },
        ]
        if stage_num >= 2:
            w_entries.append(
                {
                    "inventory_id": "Weapon2",
                    "slot_x": 0,
                    "slot_y": 0,
                    "level_interval": [1, 100],
                    "additional_text": f"<orange>{{雙手劍（鎖定套裝 II，第 {stage_num} 章）：}}同一把雙手劍鎖定於套裝 I（風切突刺）與套裝 II（所有王戰與旋風斬技能，零切武保連擊）。",
                }
            )
        return w_entries + [
            {
                "inventory_id": "BodyArmour1",
                "slot_x": 0,
                "slot_y": 0,
                "level_interval": [1, 100],
                "additional_text": f"<green>{{胸甲：}}{arm_note}",
            },
            {
                "inventory_id": "Helm1",
                "slot_x": 0,
                "slot_y": 0,
                "level_interval": [1, 100],
                "additional_text": f"<green>{{頭盔：}}{arm_note}",
            },
            {
                "inventory_id": "Gloves1",
                "slot_x": 0,
                "slot_y": 0,
                "level_interval": [1, 100],
                "additional_text": "<green>{手套：}攻擊附加物理點傷、攻擊速度、生命與元素抗性"
                + ("（第 4-6 章有物理生命偷取或 +2 近戰更佳）。" if stage_num >= 4 else "。"),
            },
            {
                "inventory_id": "Boots1",
                "slot_x": 0,
                "slot_y": 0,
                "level_interval": [1, 100],
                "additional_text": "<green>{鞋子：}最高移動速度（15-25%+）、生命與元素抗性。",
            },
            {
                "inventory_id": "Amulet1",
                "slot_x": 0,
                "slot_y": 0,
                "level_interval": [1, 100],
                "additional_text": "<rgb(110, 195, 255)>{項鍊：}力量／敏捷、生命、元素抗性與魔力回復（有 +近戰技能更佳）。",
            },
            {
                "inventory_id": "Ring1",
                "slot_x": 0,
                "slot_y": 0,
                "level_interval": [1, 100],
                "additional_text": "<rgb(110, 195, 255)>{戒指 1：}物理點傷、生命、元素抗性與物理攻擊生命偷取。",
            },
            {
                "inventory_id": "Ring2",
                "slot_x": 0,
                "slot_y": 0,
                "level_interval": [1, 100],
                "additional_text": "<rgb(110, 195, 255)>{戒指 2：}物理攻擊魔力偷取（第 2-6 章極重要，旋風斬不缺魔直到祭血術）、生命與抗性。",
            },
            {
                "inventory_id": "Belt1",
                "slot_x": 0,
                "slot_y": 0,
                "level_interval": [1, 100],
                "additional_text": "<rgb(110, 195, 255)>{腰帶：}重革腰帶（加暈眩門檻），搭生命與元素抗性。",
            },
            {
                "inventory_id": "Flask1",
                "slot_x": 0,
                "slot_y": 0,
                "level_interval": [1, 100],
                "additional_text": "<green>{生命藥劑：}最高階章節生命藥劑。",
            },
            {
                "inventory_id": "Flask1",
                "slot_x": 1,
                "slot_y": 0,
                "level_interval": [1, 100],
                "additional_text": "<rgb(110, 195, 255)>{魔力藥劑：}最高階章節魔力藥劑（保留到終局中期換血之代價獲得祭血術）。",
            },
            {
                "inventory_id": "Charm1",
                "slot_x": 0,
                "slot_y": 0,
                "level_interval": [1, 100],
                "additional_text": "<rgb(110, 195, 255)>{護符：}解凍護符（免疫冰凍），第 2 章卡巴拉聖物解鎖第 2 格補防流血／感電。",
            },
        ]

    assert gear_list is not None
    by_slot = {it["slot"]: it for it in gear_list}
    tier_tag = {7: "終局前期", 8: "終局中期", 9: "終局後期", 10: "頂配"}[stage_num]
    slots = []
    for skey in ("Weapon2", "Helm1", "BodyArmour1", "Gloves1", "Boots1", "Amulet1", "Ring1", "Ring2", "Belt1"):
        it = by_slot.get(skey)
        if not it:
            continue
        augs = "、".join(ZH_AUG_MAP[a] for a in it["augments"]) if it["augments"] else "無"
        anoint_nm = str(it.get("anoint_name") or "").strip()
        anoint = f"\n塗油：{_translate_passive_node_name_zh(anoint_nm)}" if anoint_nm else ""
        prefix_note = ""
        if skey == "BodyArmour1":
            prefix_note = "<orange>{防禦核心：}烈炎之袍（絲質之袍，承受 50% 物理傷害轉為火焰傷害，需求 37 智慧），插 2 顆高階肉體符文（+150 生命）大幅拉高物理最大承傷。\n"
        elif stage_num == 7 and skey == "Helm1":
            prefix_note = "<rgb(110, 195, 255)>{過渡護甲頭盔（魔力版）：}稀有兇猛巨盔（生命＋護甲＋抗性＋高階肉體符文），終局中期換血之代價。\n"
        elif stage_num >= 8 and skey == "Helm1":
            prefix_note = "<rgb(110, 195, 255)>{祭血術核心：}血之代價（兇猛巨盔，插高階肉體符文 +75 生命）賦予祭血術並保留身邊所有敵人 10% 生命。\n"
        elif skey == "Weapon2":
            ws2_bonus = (
                "萊基亞塔的流動＋瑞佛的狂暴＋惡意穿刺" if stage_num == 10 else "惡意賦能穿刺＋震耳吶喊 4.32 秒戰吼"
            )
            prefix_note = f"<rgb(110, 195, 255)>{{雙套裝武器鎖定：}}套裝 I（風切突刺 → 毀滅擊殺 +1 榮耀）與套裝 II（旋風斬／滅世天切／戰吼不切武 → {ws2_bonus}）共用同一把雙手劍。\n"
            slots.append(
                {
                    "inventory_id": "Weapon1",
                    "slot_x": 0,
                    "slot_y": 0,
                    "level_interval": [1, 100],
                    "additional_text": "<rgb(110, 195, 255)>{套裝 I（風切突刺）：}鎖定與套裝 II 同一把雙手劍，吃毀滅擊殺 +1 榮耀。",
                }
            )
        base_zh = ZH_BASE_MAP[it["base"]]
        name_zh = ZH_UNIQUE_MAP[it["name"]] if it["rarity"] == "Unique" else ZH_SLOT_RARE_NAME[skey]
        base_def = v2items.BASES.get(it["base"])
        impl_zh = (
            [translate_mod_zh(x) for x in base_def.implicit_lines] if (base_def and base_def.implicit_lines) else []
        )
        impl_prefix = ("基底詞綴：" + "；".join(impl_zh) + "\n") if impl_zh else ""
        mods_zh = "；".join(translate_mod_zh(x) for x in it["lines"])
        txt = (
            f"{prefix_note}<orange>{{{tier_tag}：}}{name_zh}（{base_zh}）｜符文：{augs}\n{impl_prefix}{mods_zh}{anoint}"
        )
        entry: dict = {
            "inventory_id": skey,
            "slot_x": 0,
            "slot_y": 0,
            "level_interval": [1, 100],
            "additional_text": txt,
        }
        if it["rarity"] == "Unique":
            entry["unique_name"] = it["name"]
        slots.append(entry)
    slots.append(
        {
            "inventory_id": "Flask1",
            "slot_x": 0,
            "slot_y": 0,
            "level_interval": [1, 100],
            "additional_text": "<green>{生命藥劑：}終極生命藥劑（低血時立即回復，20% 品質）。",
        }
    )
    if stage_num == 7:
        slots.append(
            {
                "inventory_id": "Flask1",
                "slot_x": 1,
                "slot_y": 0,
                "level_interval": [1, 100],
                "additional_text": "<rgb(110, 195, 255)>{備用魔力藥劑：}終極魔力藥劑（備用；效率 II＋戒指 2 物理魔力偷取已可自動續航，終局中期換血之代價後免用）。",
            }
        )
    else:
        slots.append(
            {
                "inventory_id": "Flask1",
                "slot_x": 1,
                "slot_y": 0,
                "level_interval": [1, 100],
                "additional_text": "<rgb(110, 195, 255)>{魔力藥劑：}免用（血之代價提供祭血術，技能改耗生命並靠高生命偷取續航）。",
            }
        )
    slots.append(
        {
            "inventory_id": "Charm1",
            "slot_x": 0,
            "slot_y": 0,
            "level_interval": [1, 100],
            "additional_text": "<rgb(110, 195, 255)>{護符：}免疫冰凍、暈眩與流血護符（第 2 章卡巴拉部落聖物 +1 護符欄位＆+30% 充能）。",
        }
    )
    return slots


def assert_stage_legal(
    stage_num: int,
    sbar: list[tuple[str, list[str], str]],
    clv: int,
    ts: int,
    td: int,
    ti: int,
    max_st: int,
    sp_cap: int,
):
    max_sups = 2 if stage_num == 1 else (3 if stage_num in (2, 3) else (4 if stage_num <= 6 else 5))
    seen_lineage: set[str] = set()
    sp_used = 0
    for sk, sups, _ in sbar:
        allow_empty_berserk = (sk == "Berserk") and (sp_cap < 97)
        assert len(sups) >= 1 or allow_empty_berserk, f"Stage {stage_num} {sk} has EMPTY support list!"
        assert len(sups) <= max_sups, f"Stage {stage_num} {sk} has {len(sups)} supports > cap {max_sups}"
        if sk == "Herald of Blood":
            sp_used += 30
        elif sk == "War Banner":
            sp_used += 27 if stage_num >= 7 else 30
        elif sk == "Berserk":
            sp_used += 30
        min_lv = GEM_ATTR_PROFILE[sk][0]
        assert GEM_REQ_LV[min_lv] <= clv, f"Stage {stage_num} {sk} min Lv{min_lv} > Lv{clv}"
        seen_cats: set[str] = set()
        for sn in sups:
            inf = GEM_INFO[sn]
            sp_used += inf.get("add_res", 0)
            if inf["tier"] is not None:
                assert inf["tier"] <= max_st, f"Stage {stage_num} {sn} on {sk} is Tier {inf['tier']} > {max_st}"
            if inf["rlv"] is not None:
                assert inf["rlv"] <= clv, f"Stage {stage_num} {sn} on {sk} req Lv{inf['rlv']} > {clv}"
            for c in inf["cats"]:
                assert c not in seen_cats, f"Stage {stage_num} duplicate category '{c}' on {sk}: {sups}"
                seen_cats.add(c)
            if sn in exp3.LINEAGE_SUPPORTS:
                assert sn not in seen_lineage, f"Stage {stage_num} duplicate Lineage Support {sn}!"
                seen_lineage.add(sn)
    assert sp_used <= sp_cap, f"Stage {stage_num} Spirit {sp_used} > {sp_cap}"
    gs, gd, gi = calc_global_support_reqs(sbar)
    ps, pd, pi = calc_per_skill_support_reqs(sbar, clv, stage_num)
    assert ts >= max(gs, ps) and td >= max(gd, pd) and ti >= max(gi, pi), (
        f"Stage {stage_num} attr shortfall: {ts}/{td}/{ti} < global {gs}/{gd}/{gi} / per-skill {ps}/{pd}/{pi}"
    )
    return sp_used, (gs, gd, gi)


def assert_gear_attrs_legal(
    stage_num: int,
    items: list[v2items.LiteralItem],
    alloc_nodes: list[str],
    tmap: dict[str, str],
    weapon_attr_red_pct: float,
    label: str,
    *,
    jewel_loadout: Sequence[je.Jewel] | None = None,
    disconnected_nodes: Iterable[str] | None = None,
    amulet_anoint: str | None = None,
) -> None:
    """Verify every equipped item meets Str/Dex/Int reqs with ZERO circular self-equipping gaps."""
    tst, _, tl_ratio = v4.compute_jewel_attr_contributions(
        alloc_nodes,
        RAW_NODES,
        jewel_loadout=jewel_loadout,
        disconnected_nodes=disconnected_nodes,
        amulet_anoint=amulet_anoint,
    )
    less_attr_m = math.exp(tst.get("less_attr_log", 0.0))
    pm_s = max(0.1, (1.0 + (tst["pct_attr"] + tst.get("pct_str", 0.0)) / 100.0) * less_attr_m)
    pm_d = max(0.1, (1.0 + (tst["pct_attr"] + tst.get("pct_dex", 0.0)) / 100.0) * less_attr_m)
    pm_i = max(0.1, (1.0 + (tst["pct_attr"] + tst.get("pct_int", 0.0)) / 100.0) * less_attr_m)
    sub_tmap, base_s_raw, base_d_raw, base_i_raw = eval_stage_attrs(
        alloc_nodes,
        tmap,
        0.0,
        0.0,
        0.0,
        jewel_loadout=jewel_loadout,
        disconnected_nodes=disconnected_nodes,
        amulet_anoint=amulet_anoint,
    )
    # Reuse the resolved travel map returned by eval_stage_attrs so topological equipping matches identically.
    tr_s = sum(5.0 * max(0.0, 1.0 + tl_ratio.get(tnid, 0.0)) for tnid, ch in sub_tmap.items() if ch == "str")
    tr_d = sum(5.0 * max(0.0, 1.0 + tl_ratio.get(tnid, 0.0)) for tnid, ch in sub_tmap.items() if ch == "dex")
    tr_i = sum(5.0 * max(0.0, 1.0 + tl_ratio.get(tnid, 0.0)) for tnid, ch in sub_tmap.items() if ch == "int")
    cur_s = 11.0 + tst["str"] + tr_s
    cur_d = 11.0 + tst["dex"] + tr_d
    cur_i = 7.0 + tst["int"] + tr_i
    remaining = [it for it in items if not it.slot.startswith("Jewel")] if jewel_loadout is not None else list(items)
    while remaining:
        progressed = False
        nxt: list[v2items.LiteralItem] = []
        eff_s, eff_d, eff_i = math.floor(cur_s * pm_s), math.floor(cur_d * pm_d), math.floor(cur_i * pm_i)
        for it in remaining:
            is_wep = it.slot in ("Weapon1", "Weapon2")
            w_mult = max(0.0, 1.0 - weapon_attr_red_pct / 100.0) if is_wep else 1.0
            rs = math.floor(it.req_str * w_mult)
            rd = math.floor(it.req_dex * w_mult)
            ri = math.floor(it.req_int * w_mult)
            if eff_s >= rs and eff_d >= rd and eff_i >= ri:
                cur_s += float(it.computed_global.get("str", 0.0))
                cur_d += float(it.computed_global.get("dex", 0.0))
                cur_i += float(it.computed_global.get("int", 0.0))
                progressed = True
            else:
                nxt.append(it)
        if not progressed:
            blocked = [(it.slot, it.name, it.req_str, it.req_dex, it.req_int) for it in nxt]
            raise AssertionError(
                f"Stage {stage_num} ({label}) self-equipping/attr gap: have {eff_s}/{eff_d}/{eff_i} "
                f"(base {base_s_raw}/{base_d_raw}/{base_i_raw}), blocked={blocked}"
            )
        remaining = nxt


def _bind_jewels_to_sockets(jewels: list[dict], alloc_js: list[str]) -> list[tuple[dict, str]]:
    """Bind exported jewel summaries to their exact `socket_nid` when present, falling back to positional order."""
    bound: list[tuple[dict, str]] = []
    used_sids: set[str] = set()
    pos_idx = 0
    for jw in jewels:
        explicit = jw.get("socket_nid")
        if explicit is not None and str(explicit) in alloc_js and str(explicit) not in used_sids:
            sid = str(explicit)
            used_sids.add(sid)
            bound.append((jw, sid))
        else:
            while pos_idx < len(alloc_js) and alloc_js[pos_idx] in used_sids:
                pos_idx += 1
            if pos_idx < len(alloc_js):
                sid = alloc_js[pos_idx]
                used_sids.add(sid)
                bound.append((jw, sid))
                pos_idx += 1
    return bound


def _deserialize_stage_jewels(raw_stage: dict) -> tuple[tuple[je.Jewel, ...] | None, list[str]]:
    """Deserialize optional `jewel_summary.jewels` and `disconnected_nodes` from a stage result dict."""
    jsum = raw_stage.get("jewel_summary")
    if not isinstance(jsum, dict) or not jsum.get("jewels"):
        return None, []
    jewels = tuple(v4.deserialize_jewel(jd) for jd in jsum["jewels"])
    disc = [str(n) for n in jsum.get("disconnected_nodes", raw_stage.get("disconnected_nodes", ()))]
    return jewels, disc


def _saved_stage_anoint(raw_stage: dict, jewels: Sequence[je.Jewel] | None) -> str | None:
    """Return the saved explicit `amulet_anoint` (including `""` for un-anointed Early) when jewel-engine data is present."""
    if jewels is None or "anoint_name" not in raw_stage:
        return None
    return str(raw_stage["anoint_name"] or "").strip()


_SLOT_MAP_POB = {
    "Weapon2": "Weapon 1 Swap",
    "BodyArmour1": "Body Armour",
    "Helm1": "Helmet",
    "Gloves1": "Gloves",
    "Boots1": "Boots",
    "Amulet1": "Amulet",
    "Ring1": "Ring 1",
    "Ring2": "Ring 2",
    "Belt1": "Belt",
}
_MAA_TRAVEL_LABEL_ZH = {"str": "選擇力量（+5 力量）", "dex": "選擇敏捷（+5 敏捷）", "int": "選擇智慧（+5 智慧）"}
_MAA_ASC_CHOICE_NOTES_ZH = {
    "32805": "<green>{武器專精套裝 I：}選擇「武器專精：毀滅」（擊殺生成 1 榮耀，加速充能戰爭之旗與沙暴）。",
    "8478": "<orange>{武器專精套裝 II：}選擇「武器專精：惡意」（賦能攻擊擊中附加穿刺，配震耳吶喊每輪 100% 賦能）。",
    "30726": "<green>{二昇選擇：}選擇「競技場之血」。",
    "57008": "<green>{三昇選擇：}選擇「防禦架勢」（每 4 秒偏斜首次擊中並賦予狂怒球）。",
    "34566": "<green>{四昇選擇：}選擇「卡魯神器」（+200 最大生命、攻擊獲得生命消耗 15% 附加物理傷害）。",
}
_MAA_SKILL_ZH = {
    "Sword Slash": "劍刃斬",
    "Cyclone": "旋風斬",
    "Infernal Cry": "煉獄戰吼",
    "Rending Dash": "風切突刺",
    "Worldcutter": "滅世天切",
    "Bloodied Blade": "浴血之刃",
    "Sand Scour": "沙塵斬",
    "Sandblast": "沙暴衝擊",
    "Charged Slash": "充能斬",
    "Perforate": "裂地刺穿",
    "Herald of Blood": "鮮血之捷",
    "War Banner": "戰爭之旗",
    "Berserk": "狂戰",
    "Sniper's Mark": "狙擊者印記",
}
# ZERO mid-boss weapon swaps: Set I = Rending Dash ONLY; Set II = ALL bossing & Cyclone skills; Both = Persistent Spirit buffs!
_MAA_SKILL_WS_BINDING = {
    "Rending Dash": ("I", "<green>{【套裝 I】}"),
    "Worldcutter": ("II", "<orange>{【套裝 II】}"),
    "Cyclone": ("II", "<orange>{【套裝 II】}"),
    "Bloodied Blade": ("II", "<orange>{【套裝 II】}"),
    "Sand Scour": ("II", "<orange>{【套裝 II】}"),
    "Infernal Cry": ("II", "<orange>{【套裝 II】}"),
    "Sandblast": ("II", "<orange>{【套裝 II】}"),
    "Charged Slash": ("II", "<orange>{【套裝 II】}"),
    "Perforate": ("II", "<orange>{【套裝 II】}"),
    "Sniper's Mark": ("II", "<orange>{【套裝 II】}"),
    "Herald of Blood": ("BOTH", "<rgb(110, 195, 255)>{【兩套皆開】}"),
    "War Banner": ("BOTH", "<rgb(110, 195, 255)>{【兩套皆開】}"),
    "Berserk": ("BOTH", "<rgb(110, 195, 255)>{【兩套皆開】}"),
}


def _build_stage_items_and_spec_xml(
    *,
    snum: int,
    sname: str,
    clv: int,
    pts: int,
    alloc_nodes: list[str],
    disc_list: list[str],
    ws1_nodes: list[str],
    ws2_nodes: list[str],
    asc_nodes: list[str],
    ws1_tmap: dict[str, str],
    gear_list: list[dict] | None,
    next_iid: int,
    include_flasks: bool = True,
) -> tuple[list[str], str, str, int]:
    """Single-source-of-truth PoB2 `<Item>` / `<ItemSet>` / `<Spec>` XML builder shared by `main()` and tests."""
    items_xml: list[str] = []
    srefs: list[str] = []
    smap: dict[str, int] = {}
    if gear_list is not None:
        jewels = [it for it in gear_list if it["slot"].startswith("Jewel")]
        equip = [it for it in gear_list if not it["slot"].startswith("Jewel")]
        for it in equip:
            items_xml.append(f'\t\t<Item id="{next_iid}">\n{sx.escape(exp3.item_summary_to_pob_text(it))}\n\t\t</Item>')
            if it["slot"] == "Weapon2":
                srefs.append(f'\t\t\t<Slot name="Weapon 1" itemId="{next_iid}"/>')
                srefs.append(f'\t\t\t<Slot name="Weapon 1 Swap" itemId="{next_iid}"/>')
            else:
                srefs.append(f'\t\t\t<Slot name="{_SLOT_MAP_POB[it["slot"]]}" itemId="{next_iid}"/>')
            next_iid += 1
        alloc_js = [n for n in alloc_nodes if RAW_NODES[n].get("isJewelSocket")]
        for jw, nid in _bind_jewels_to_sockets(jewels, alloc_js):
            items_xml.append(f'\t\t<Item id="{next_iid}">\n{sx.escape(exp3.item_summary_to_pob_text(jw))}\n\t\t</Item>')
            srefs.append(f'\t\t\t<Slot name="Jewel {nid}" itemId="{next_iid}"/>')
            smap[nid] = next_iid
            next_iid += 1

    if include_flasks:
        if snum <= 6:
            camp_wep_defs = {
                1: (
                    "Vampiric Longsword",
                    [
                        "Implicits: 1",
                        "Leeches 10% of Physical Damage as Life",
                        "45% increased Physical Damage",
                        "Adds 5 to 9 Physical Damage",
                    ],
                ),
                2: ("Arced Blade", ["Implicits: 0", "55% increased Physical Damage", "Adds 9 to 16 Physical Damage"]),
                3: (
                    "Saw Blade",
                    [
                        "Implicits: 1",
                        "Skills used while Readied have 22% increased Area of Effect",
                        "65% increased Physical Damage",
                        "Adds 13 to 22 Physical Damage",
                    ],
                ),
                4: (
                    "Claymore",
                    [
                        "Implicits: 1",
                        "Culling Strike against Unique Enemies",
                        "75% increased Physical Damage",
                        "Adds 16 to 28 Physical Damage",
                    ],
                ),
                5: (
                    "Montante",
                    [
                        "Implicits: 1",
                        "18% increased Area of Effect for Attacks",
                        "85% increased Physical Damage",
                        "Adds 18 to 32 Physical Damage",
                    ],
                ),
                6: (
                    "Covetous Blade",
                    [
                        "Implicits: 1",
                        "Leeches 18% of Physical Damage as Life",
                        "95% increased Physical Damage",
                        "Adds 20 to 36 Physical Damage",
                    ],
                ),
            }
            wb, wi = camp_wep_defs[snum]
            wtxt = "\n".join(["Rarity: RARE", f"Campaign Act {snum} 2H Sword", wb, f"Item Level: {clv}"] + wi)
            items_xml.append(f'\t\t<Item id="{next_iid}">\n{sx.escape(wtxt)}\n\t\t</Item>')
            srefs.append(f'\t\t\t<Slot name="Weapon 1" itemId="{next_iid}"/>')
            if snum >= 2:
                srefs.append(f'\t\t\t<Slot name="Weapon 1 Swap" itemId="{next_iid}"/>')
            next_iid += 1
            f_defs = [
                ("MAGIC", "Campaign Life Flask", "Medium Life Flask", [f"Item Level: {clv}", "Implicits: 0"]),
                ("MAGIC", "Campaign Mana Flask", "Medium Mana Flask", [f"Item Level: {clv}", "Implicits: 0"]),
            ]
        elif snum == 7:
            f_defs = [
                (
                    "MAGIC",
                    "Seething Ultimate Life Flask",
                    "Ultimate Life Flask",
                    ["Quality: 20", "Item Level: 75", "Implicits: 0", "Instant Recovery on Low Life"],
                ),
                (
                    "MAGIC",
                    "Starter Ultimate Mana Flask",
                    "Ultimate Mana Flask",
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
                    "NORMAL",
                    "Unused Mana Flask (Blood Magic)",
                    "Ultimate Mana Flask",
                    ["Quality: 0", "Item Level: 75", "Implicits: 0"],
                ),
            ]
        for fidx, (frar, fname, fbase, fmods) in enumerate(f_defs, start=1):
            ftxt = "\n".join([f"Rarity: {frar}", fname, fbase] + fmods)
            items_xml.append(f'\t\t<Item id="{next_iid}">\n{sx.escape(ftxt)}\n\t\t</Item>')
            srefs.append(f'\t\t\t<Slot name="Flask {fidx}" itemId="{next_iid}"/>')
            next_iid += 1

    use_ws2 = "true" if snum >= 2 else "false"
    itemset_id = snum if include_flasks else 1
    itemset_xml = (
        f'\t\t<ItemSet id="{itemset_id}" title="{sx.escape(sname)}" useSecondWeaponSet="{use_ws2}">\n'
        + "\n".join(srefs)
        + "\n\t\t</ItemSet>"
    )

    all_nodes = sorted(set(alloc_nodes + disc_list + ws1_nodes + asc_nodes), key=int)
    me_pairs = [
        f"{{{tnid},{exp3.TRAVEL_EFFECT_ID[tc]}}}"
        for tnid, tc in sorted(ws1_tmap.items(), key=lambda kv: int(kv[0]))
        if tnid in set(alloc_nodes + disc_list + ws1_nodes)
    ]
    for anid, eff_id in exp3.ASC_VARIANT_EFFECTS.get("Duelist1", []):
        if str(anid) in asc_nodes:
            me_pairs.append(f"{{{anid},{eff_id}}}")
    me_attr = f' masteryEffects="{",".join(me_pairs)}"' if me_pairs else ""
    slines = "\n".join(
        f'\t\t\t\t<Socket nodeId="{nid}" itemId="{iid}"/>' for nid, iid in sorted(smap.items(), key=lambda x: int(x[0]))
    )
    ws_xml_parts: list[str] = []
    if ws1_nodes:
        ws1_full_xml = sorted(set(ws1_nodes) | ({"32805"} if "32805" in asc_nodes else set()), key=int)
        ws_xml_parts.append(f'\n\t\t\t<WeaponSet1 nodes="{",".join(ws1_full_xml)}"/>')
    if ws2_nodes:
        ws2_full_xml = sorted(set(ws2_nodes) | ({"8478"} if "8478" in asc_nodes else set()), key=int)
        ws_xml_parts.append(f'\n\t\t\t<WeaponSet2 nodes="{",".join(ws2_full_xml)}"/>')
    spec_xml = (
        f'\t\t<Spec title="{sx.escape(sname)} (Lv{clv}, {pts} pts)" treeVersion="1_0" classId="3" ascendClassId="1" nodes="{",".join(all_nodes)}"{me_attr}>\n'
        f"\t\t\t<Sockets>\n{slines}\n\t\t\t</Sockets>{''.join(ws_xml_parts)}\n\t\t</Spec>"
    )
    return items_xml, itemset_xml, spec_xml, next_iid


def _build_stage_build_doc(
    *,
    snum: int,
    sname: str,
    slug: str,
    alloc_nodes: list[str],
    disc_list: list[str],
    asc_nodes: list[str],
    ws1_nodes: list[str],
    ws2_nodes: list[str],
    tmap: dict[str, str],
    sbar: list[tuple[str, list[str], str]],
    gear_list: list[dict] | None,
    guide_txt: str,
    pob_url: str,
) -> dict:
    """Single-source-of-truth official `zh-TW` `.build` JSON builder & validator shared by `main()` and tests."""
    disc_set = set(disc_list)
    ws1_set, ws2_set = set(ws1_nodes), set(ws2_nodes)
    jewels = [it for it in gear_list if it["slot"].startswith("Jewel")] if gear_list else []
    alloc_js = [n for n in alloc_nodes if RAW_NODES[n].get("isJewelSocket")]
    js_map = {nid: jw for jw, nid in _bind_jewels_to_sockets(jewels, alloc_js)}

    passives: list[dict] = []
    seen_ids: set[str] = set()
    for nid in sorted(set(alloc_nodes) | disc_set | ws1_set, key=int) + asc_nodes:
        pid = exp3.HASH_TO_ID.get(str(nid))
        if not pid or pid in seen_ids:
            continue
        seen_ids.add(pid)
        entry: dict = {"id": pid, "level_interval": [1, 100]}
        if ws1_set and ((nid in ws1_set) or nid == "32805"):
            entry["weapon_set"] = 1
        elif ws2_set and ((nid in ws2_set) or nid == "8478"):
            entry["weapon_set"] = 2
        if nid in tmap and nid in set(alloc_nodes) | disc_set | ws1_set:
            entry["additional_text"] = _MAA_TRAVEL_LABEL_ZH[tmap[nid]]
        elif nid in js_map:
            jw = js_map[nid]
            if jw["rarity"] == "Unique":
                entry["unique_name"] = jw["name"]
            jname_zh = _jewel_display_name_zh(jw)
            jbase_zh = ZH_BASE_MAP[jw["base"]]
            jmods_zh = "\n".join(translate_mod_zh(x) for x in jw["lines"])
            entry["additional_text"] = f"<green>{{珠寶：}}{jname_zh}（{jbase_zh}）\n{jmods_zh}"
        elif nid in disc_set:
            entry["additional_text"] = (
                "<rgb(110, 195, 255)>{珠寶跨距配置：}透過虛空之中或受控蛻變珠寶半徑直接配置，無需與天賦樹相連。"
            )
        elif nid in alloc_js:
            entry["additional_text"] = (
                "<rgb(110, 195, 255)>{珠寶插槽：}插紅寶石（% 最大生命、近戰傷害、暴擊傷害加成）。"
            )
        elif nid in _MAA_ASC_CHOICE_NOTES_ZH:
            entry["additional_text"] = _MAA_ASC_CHOICE_NOTES_ZH[nid]
        elif nid in ws1_set:
            entry["additional_text"] = "<green>{武器套裝 I 天賦（風切突刺清怪）：}使用武器套裝 I 天賦點數配置。"
        elif nid in ws2_set:
            entry["additional_text"] = "<orange>{武器套裝 II 天賦（王戰與旋風斬）：}使用武器套裝 II 天賦點數配置。"
        passives.append(entry)

    skills = []
    ws1_names: list[str] = []
    ws2_names: list[str] = []
    wsb_names: list[str] = []
    for sk, sups, note in sbar:
        if snum >= 2:
            ws_code, ws_prefix = _MAA_SKILL_WS_BINDING[sk]
            note_out = ws_prefix + note
            sk_zh = _MAA_SKILL_ZH[sk]
            if ws_code == "I":
                ws1_names.append(sk_zh)
            elif ws_code == "II":
                ws2_names.append(sk_zh)
            else:
                wsb_names.append(sk_zh)
        else:
            note_out = note
        skills.append(
            {
                "id": GEM_META[sk],
                "level_interval": [1, 100],
                "additional_text": note_out,
                "support_skills": [{"id": GEM_META[sn], "level_interval": [1, 100]} for sn in sups],
            }
        )

    desc = guide_txt
    if snum >= 2:
        desc += (
            f"\n\n<rgb(110, 195, 255)>{{套裝 I：}}{'、'.join(ws1_names)}\n"
            f"<rgb(110, 195, 255)>{{套裝 II：}}{'、'.join(ws2_names)}\n"
            f"<rgb(110, 195, 255)>{{兩套皆開：}}{'、'.join(wsb_names)}"
        )
    assert desc.count("{") == desc.count("}"), f"Unbalanced braces in {slug} description!"

    def _assert_zh_clean(raw_s: str, ctx: str) -> None:
        plain = re.sub(r"<[^>]+>", "", raw_s)
        bad = [w for w in re.findall(r"[A-Za-z]+", plain) if w not in ("I", "II", "III")]
        assert not bad, f"English leakage in {slug} {ctx}: {bad} | {plain[:120]}"

    _assert_zh_clean(desc, "description")
    for sk_o in skills:
        _assert_zh_clean(sk_o["additional_text"], f"skill {sk_o['id']}")
    for p_o in passives:
        if "additional_text" in p_o:
            _assert_zh_clean(p_o["additional_text"], f"passive {p_o['id']}")
    inv_slots = stage_gear_notes(snum, gear_list)
    for g_o in inv_slots:
        _assert_zh_clean(g_o["additional_text"], f"gear {g_o['inventory_id']}")

    build_ver = _get_build_version()
    doc = {
        "name": sname,
        "author": f"流亡黯道 2 1.0 萬兵之主雙手劍 v{build_ver} 十階段流派包",
        "link": pob_url,
        "description": desc,
        "ascendancy": "Duelist1",
        "passives": passives,
        "skills": skills,
        "inventory_slots": inv_slots,
    }
    exp3.validate_schema(doc, slug)
    return doc


def export_endgame_stage_with_jewels(
    stage_num: int,
    sim_result: dict,
    items: list[v2items.LiteralItem],
    *,
    jewel_loadout: Sequence[je.Jewel] | None = None,
    disconnected_nodes: Iterable[str] | None = None,
    pob_url: str = "https://poe.ninja/poe2/pob/local-dry-run",
) -> tuple[dict, str]:
    """
    Export an MAA endgame stage (`7..10`) with an explicit 9-family jewel loadout through the exact same
    shared `_build_stage_items_and_spec_xml` & `_build_stage_build_doc` pipeline used by `main()`.
    """
    assert stage_num in (7, 8, 9, 10), f"Endgame stage must be 7..10, got {stage_num}"
    meta_by_stage = {
        7: ("萬兵之主雙手劍 終局前期", "Master_at_Arms_Sword_Early_Endgame", 75, 99),
        8: ("萬兵之主雙手劍 終局中期", "Master_at_Arms_Sword_Mid_Endgame", 85, 109),
        9: ("萬兵之主雙手劍 終局後期", "Master_at_Arms_Sword_Late_Endgame", 92, 116),
        10: ("萬兵之主雙手劍 頂配", "Master_at_Arms_Sword_Chase", 96, 120),
    }
    sname, slug, clv, pts = meta_by_stage[stage_num]
    tg = TreeGraph("Duelist", ascendancy_id="Duelist1", asc_nodes=ASC_STAGES[8], roots=[DUELIST_ROOT])

    j_seq: tuple[je.Jewel, ...] | None = tuple(jewel_loadout) if jewel_loadout is not None else None
    disc_list: list[str] = sorted({str(n) for n in (disconnected_nodes or ())}, key=int)
    if j_seq is None:
        j_seq, disc_from_res = _deserialize_stage_jewels(sim_result)
        if not disc_list:
            disc_list = sorted({str(n) for n in disc_from_res}, key=int)
    disc_set = set(disc_list)

    alloc_nodes = sorted([str(n) for n in sim_result["alloc_nodes"] if str(n) not in disc_set], key=int)
    asc_nodes = list(ASC_STAGES[8])
    ws1_nodes = list(sim_result.get("weapon_set_1_nodes", ()))
    ws2_nodes = list(sim_result.get("weapon_set_2_nodes", ()))
    verify_connected(alloc_nodes, tg)
    if j_seq is not None and disc_set:
        geom = je.get_default_geometry()
        d_rep = geom.validate_disconnected_allocations(alloc_nodes, disc_set, j_seq, ascendancy_id="Duelist1")
        assert d_rep.valid, f"Invalid disconnected allocations on stage {stage_num}: {d_rep.errors}"

    equip_items = [it for it in items if not it.slot.startswith("Jewel")] if j_seq is not None else list(items)
    agg = v3items.aggregate_v3_loadout(equip_items, weapon_attr_red_pct=20.0)
    gg = agg["global"]
    gs_v, gd_v, gi_v = float(gg.get("str", 0)), float(gg.get("dex", 0)), float(gg.get("int", 0))
    # Authoritative simulated anoint (explicit "" means un-anointed — never drift back to default!)
    sim_anoint_name = str(sim_result.get("anoint_name") or "").strip()
    amulet_anoint: str | None = sim_anoint_name if sim_anoint_name else None

    sbar = stage_skill_bar(stage_num, sim_result)
    sp_cap = int(sim_result.get("spirit", {}).get("total", 100))
    gs_req, gd_req, gi_req = calc_global_support_reqs(sbar)
    ps_req, pd_req, pi_req = calc_per_skill_support_reqs(sbar, clv, stage_num)
    need_s = max(int(agg["req_str"]), gs_req, ps_req)
    need_d = max(int(agg["req_dex"]), gd_req, pd_req)
    need_i = max(int(agg["req_int"]), gi_req, pi_req)

    tmap = dict(sim_result.get("travel_allocs", {}))
    ws1_full_sync = (
        sorted((set(alloc_nodes) - set(ws2_nodes)) | set(ws1_nodes), key=int) if ws1_nodes else list(alloc_nodes)
    )
    if ws1_nodes:
        _, ws1_tr_init = v4.parse_v3_passive_stats(ws1_nodes, RAW_NODES)
        for tnid in ws1_tr_init:
            tmap.setdefault(tnid, "str")
    # Sync shared travel nodes using jewel-aware eval_stage_attrs so BOTH Set I and Set II meet gear + support reqs!
    for _ in range(16):
        sub2, s2, d2, i2 = eval_stage_attrs(
            alloc_nodes,
            tmap,
            gs_v,
            gd_v,
            gi_v,
            jewel_loadout=j_seq,
            disconnected_nodes=disc_list,
            amulet_anoint=amulet_anoint,
        )
        _, s1, d1, i1 = eval_stage_attrs(
            ws1_full_sync,
            tmap,
            gs_v,
            gd_v,
            gi_v,
            jewel_loadout=j_seq,
            disconnected_nodes=disc_list,
            amulet_anoint=amulet_anoint,
        )
        if min(s1, s2) >= need_s and min(d1, d2) >= need_d and min(i1, i2) >= need_i:
            break
        sh_str = [k for k in sorted(sub2, key=int) if sub2[k] == "str" and k not in set(ws2_nodes)]
        if min(d1, d2) < need_d and sh_str:
            tmap[sh_str[0]] = "dex"
        elif min(i1, i2) < need_i and sh_str:
            tmap[sh_str[0]] = "int"
        else:
            break

    tmap, ts, td, ti = eval_stage_attrs(
        alloc_nodes,
        tmap,
        gs_v,
        gd_v,
        gi_v,
        jewel_loadout=j_seq,
        disconnected_nodes=disc_list,
        amulet_anoint=amulet_anoint,
    )
    ws1_tmap = dict(tmap)
    if ws1_nodes:
        shared = sorted(set(alloc_nodes) - set(ws2_nodes), key=int)
        verify_connected(shared, tg)
        ws1_full = sorted(set(shared) | set(ws1_nodes), key=int)
        verify_connected(ws1_full, tg)
        _, ws1_tr_list = v4.parse_v3_passive_stats(ws1_nodes, RAW_NODES)
        for tnid in ws1_tr_list:
            ws1_tmap.setdefault(tnid, "str")
        _, ts1, td1, ti1 = eval_stage_attrs(
            ws1_full,
            ws1_tmap,
            gs_v,
            gd_v,
            gi_v,
            jewel_loadout=j_seq,
            disconnected_nodes=disc_list,
            amulet_anoint=amulet_anoint,
        )
        assert_stage_legal(stage_num, sbar, clv, ts1, td1, ti1, 99, sp_cap)
        assert_gear_attrs_legal(
            stage_num,
            items,
            ws1_full,
            ws1_tmap,
            20.0,
            "Set I",
            jewel_loadout=j_seq,
            disconnected_nodes=disc_list,
            amulet_anoint=amulet_anoint,
        )

    assert_stage_legal(stage_num, sbar, clv, ts, td, ti, 99, sp_cap)
    assert_gear_attrs_legal(
        stage_num,
        items,
        alloc_nodes,
        tmap,
        20.0,
        "Set II",
        jewel_loadout=j_seq,
        disconnected_nodes=disc_list,
        amulet_anoint=amulet_anoint,
    )

    gear_list = [dict(it) for it in sim_result["gear_summary"]]
    for it in gear_list:
        if it["slot"] == "Amulet1":
            it["anoint_name"] = sim_anoint_name
    if j_seq is not None:
        geom = je.get_default_geometry()
        non_j = [it for it in gear_list if not it["slot"].startswith("Jewel")]
        j_dicts = [v4.jewel_to_item_summary(jw, i + 1, geom) for i, jw in enumerate(j_seq)]
        gear_list = non_j + j_dicts

    items_xml, itemset_xml, spec_xml, _ = _build_stage_items_and_spec_xml(
        snum=stage_num,
        sname=sname,
        clv=clv,
        pts=pts,
        alloc_nodes=alloc_nodes,
        disc_list=disc_list,
        ws1_nodes=ws1_nodes,
        ws2_nodes=ws2_nodes,
        asc_nodes=asc_nodes,
        ws1_tmap=ws1_tmap,
        gear_list=gear_list,
        next_iid=1,
        include_flasks=False,
    )
    pob_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<PathOfBuilding2>\n"
        f'\t<Build level="{clv}" targetVersion="0_1" mainSocketGroup="1" viewMode="TREE" className="Duelist" ascendClassName="Master at Arms"/>\n'
        '\t<Tree activeSpec="1">\n'
        f"{spec_xml}\n"
        "\t</Tree>\n"
        '\t<Items activeItemSet="1" useSecondWeaponSet="true">\n'
        + "\n".join(items_xml)
        + "\n"
        + itemset_xml
        + "\n\t</Items>\n</PathOfBuilding2>\n"
    )
    guide_txt = (
        "<green>{清怪：}風切突刺 → 每 6 秒補浴血之刃 → 旋風斬＋鮮血之捷。\n"
        "<orange>{打王：}浴血之刃 → 旋風斬 1 秒 → 沙塵斬 → 煉獄戰吼 → 狙擊者印記 → 滅世天切蓄滿釋放。"
    )
    doc = _build_stage_build_doc(
        snum=stage_num,
        sname=sname,
        slug=slug,
        alloc_nodes=alloc_nodes,
        disc_list=disc_list,
        asc_nodes=asc_nodes,
        ws1_nodes=ws1_nodes,
        ws2_nodes=ws2_nodes,
        tmap=ws1_tmap,
        sbar=sbar,
        gear_list=gear_list,
        guide_txt=guide_txt,
        pob_url=pob_url,
    )
    return doc, pob_xml


def sync_endgame_with_monotonic_travel(
    E_raw: dict,
    M_raw: dict,
    L_raw: dict,
    C_raw: dict,
    *,
    karui_lesson: str | None = None,
    chase_use_atalui: bool | None = None,
    sensitivity: dict | None = None,
) -> dict:
    """
    Build the single strictly monotonic Act 1 -> Late travel-attribute plan and Chase Set I/II travel plan,
    and re-simulate Early / Mid / Late / Chase so `maa_sword_results.json`, `.build` stages, and PoB2 XML match 1-to-1.
    """
    build_ver = _get_build_version()
    tg = TreeGraph("Duelist", ascendancy_id="Duelist1", asc_nodes=ASC_STAGES[8], roots=[DUELIST_ROOT])
    camp_trees = grow_campaign_inside_early(
        E_raw["alloc_nodes"],
        tg,
        ws1_nodes=E_raw["weapon_set_1_nodes"],
        ws2_nodes=E_raw["weapon_set_2_nodes"],
    )

    e_jewels, e_disc = _deserialize_stage_jewels(E_raw)
    m_jewels, m_disc = _deserialize_stage_jewels(M_raw)
    l_jewels, l_disc = _deserialize_stage_jewels(L_raw)
    c_jewels, c_disc = _deserialize_stage_jewels(C_raw)
    stage_jewel_extras: dict[int, tuple[Sequence[je.Jewel] | None, Iterable[str] | None, str | None]] = {
        7: (e_jewels, e_disc, _saved_stage_anoint(E_raw, e_jewels)),
        8: (m_jewels, m_disc, _saved_stage_anoint(M_raw, m_jewels)),
        9: (l_jewels, l_disc, _saved_stage_anoint(L_raw, l_jewels)),
        10: (c_jewels, c_disc, _saved_stage_anoint(C_raw, c_jewels)),
    }

    early_items = v4s.build_maa_tier_items("early", use_cloak=True, use_soul_tether=False)
    mid_items = v4s.build_maa_tier_items("mid", use_cloak=True, use_soul_tether=False)
    late_items = v4s.build_maa_tier_items("late", use_cloak=True, use_soul_tether=False)
    chase_items = v4s.build_maa_tier_items("chase", use_cloak=True, use_soul_tether=False)

    e_agg = v3items.aggregate_v3_loadout(
        [it for it in early_items if not it.slot.startswith("Jewel")] if e_jewels is not None else early_items,
        weapon_attr_red_pct=20.0,
    )
    m_agg = v3items.aggregate_v3_loadout(
        [it for it in mid_items if not it.slot.startswith("Jewel")] if m_jewels is not None else mid_items,
        weapon_attr_red_pct=20.0,
    )
    l_agg = v3items.aggregate_v3_loadout(
        [it for it in late_items if not it.slot.startswith("Jewel")] if l_jewels is not None else late_items,
        weapon_attr_red_pct=20.0,
    )
    c_agg = v3items.aggregate_v3_loadout(
        [it for it in chase_items if not it.slot.startswith("Jewel")] if c_jewels is not None else chase_items,
        weapon_attr_red_pct=20.0,
    )
    eg, mg, lg, cg = e_agg["global"], m_agg["global"], l_agg["global"], c_agg["global"]
    eg_s, eg_d, eg_i = float(eg.get("str", 0)), float(eg.get("dex", 0)), float(eg.get("int", 0))
    mg_s, mg_d, mg_i = float(mg.get("str", 0)), float(mg.get("dex", 0)), float(mg.get("int", 0))
    lg_s, lg_d, lg_i = float(lg.get("str", 0)), float(lg.get("dex", 0)), float(lg.get("int", 0))
    cg_s, cg_d, cg_i = float(cg.get("str", 0)), float(cg.get("dex", 0)), float(cg.get("int", 0))

    # Build ONE strictly monotonic travel-node plan across Act 1 -> Late (ZERO travel flips across 9 stages!)
    camp_base_req = {
        1: (28, 20, 5),
        2: (28, 28, 10),
        3: (41, 41, 15),
        4: (51, 51, 20),
        5: (57, 57, 25),
        6: (62, 65, 25),
    }
    camp_lv_map = {1: 16, 2: 28, 3: 44, 4: 54, 5: 60, 6: 65, 7: 75, 8: 85, 9: 92, 10: 96}
    stage_node_seq = [
        (1, camp_trees[1]),
        (2, camp_trees[2]),
        (3, camp_trees[3]),
        (4, camp_trees[4]),
        (5, camp_trees[5]),
        (6, camp_trees[6]),
        (7, E_raw["alloc_nodes"]),
        (8, M_raw["alloc_nodes"]),
        (9, L_raw["alloc_nodes"]),
    ]
    raw_end_by_snum = {7: E_raw, 8: M_raw, 9: L_raw}
    plan_inputs = []
    for snum, an in stage_node_seq:
        sbar_tmp = stage_skill_bar(snum, raw_end_by_snum.get(snum))
        gs, gd, gi = calc_global_support_reqs(sbar_tmp)
        ps, pd, pi = calc_per_skill_support_reqs(sbar_tmp, camp_lv_map[snum], snum)
        if snum <= 6:
            bs, bd, bi = camp_base_req[snum]
            # +15 Str (Act 2) / +10 Str (Act 3-6) & +5 Dex Set I buffer so removing 6 Set II leaves never dips Set I below reqs!
            str_buf = 20 if snum == 2 else (15 if snum >= 3 else 0)
            plan_inputs.append(
                (
                    snum,
                    an,
                    max(bs, gs, ps) + str_buf,
                    max(bd, gd, pd) + (5 if snum >= 2 else 0),
                    max(bi, gi, pi),
                    0.0,
                    0.0,
                    0.0,
                )
            )
        elif snum == 7:
            plan_inputs.append(
                (
                    snum,
                    an,
                    max(126, e_agg["req_str"], gs, ps),
                    max(86, e_agg["req_dex"], gd, pd),
                    max(37, e_agg["req_int"], gi, pi),
                    eg_s,
                    eg_d,
                    eg_i,
                )
            )
        elif snum == 8:
            plan_inputs.append(
                (
                    snum,
                    an,
                    max(147, m_agg["req_str"], gs, ps),
                    max(86, m_agg["req_dex"], gd, pd),
                    max(37, m_agg["req_int"], gi, pi),
                    mg_s,
                    mg_d,
                    mg_i,
                )
            )
        else:
            plan_inputs.append(
                (
                    snum,
                    an,
                    max(157, l_agg["req_str"], gs, ps),
                    max(86, l_agg["req_dex"], gd, pd),
                    max(37, l_agg["req_int"], gi, pi),
                    lg_s,
                    lg_d,
                    lg_i,
                )
            )
    monotonic_travel_plan = build_monotonic_travel_plan(
        plan_inputs, L_raw["alloc_nodes"], stage_jewel_extras=stage_jewel_extras
    )
    act1_travel_plan = dict(monotonic_travel_plan)

    if karui_lesson is not None:
        eff_karui = str(karui_lesson)
    elif L_raw.get("karui_lesson"):
        eff_karui = str(L_raw["karui_lesson"])
    elif sensitivity and "late_rakiata_lesson" in sensitivity and "late_kaom_malice" in sensitivity:
        eff_karui = (
            "rakiata"
            if (
                sensitivity["late_rakiata_lesson"]["ele_mh"] + sensitivity["late_rakiata_lesson"]["phys_mh"]
                > sensitivity["late_kaom_malice"]["ele_mh"] + sensitivity["late_kaom_malice"]["phys_mh"]
            )
            else "kaom"
        )
    else:
        eff_karui = "kaom"

    if chase_use_atalui is not None:
        eff_chase_atalui = bool(chase_use_atalui)
    elif "chase_use_atalui" in C_raw:
        eff_chase_atalui = bool(C_raw["chase_use_atalui"])
    elif sensitivity and "chase_atalui_anydist" in sensitivity and "chase_cc2_1.25m" in sensitivity:
        eff_chase_atalui = (
            sensitivity["chase_atalui_anydist"]["exp_steady"] >= sensitivity["chase_cc2_1.25m"]["exp_steady"] * 0.96
        )
    else:
        eff_chase_atalui = False

    # Re-sync ALL 4 Endgame tiers through engine with the EXACT monotonic travel plan so Simulator == .build == PoB2 XML 100%!
    bps = v4.get_v3_blueprints()
    maa_v6 = next(b for b in bps if b.key == "master_at_arms_blood_sand_sword")
    maa_v7 = dataclasses.replace(
        maa_v6,
        asc_nodes=["34463", "50042", "8478", "32805", "45394", "30726", "1276", "57008", "27144", "34566", "49874"],
        lucky_phys=False,
        use_malice_impale=True,
        use_her_decl=False,
        v7_maa_supports=True,
        boss_all_ws2=True,
        cc2_dist_m=1.25,
        chase_use_atalui=eff_chase_atalui,
        karui_lesson=eff_karui,
    )
    maa_em = dataclasses.replace(maa_v7, v7_maa_supports=False)

    tplan_e = {k: monotonic_travel_plan[k] for k in E_raw["travel_allocs"]}
    tplan_m = {k: monotonic_travel_plan[k] for k in M_raw["travel_allocs"]}
    tplan_l = {k: monotonic_travel_plan[k] for k in L_raw["travel_allocs"]}

    E = v4.simulate_v3_build_tier(
        maa_em,
        "early",
        fixed_alloc_nodes=E_raw["alloc_nodes"],
        travel_allocs_override=tplan_e,
        ws2_nodes_override=E_raw["weapon_set_2_nodes"],
        ws1_nodes_override=E_raw["weapon_set_1_nodes"],
        items_override=early_items,
        jewel_loadout=e_jewels,
        disconnected_nodes=e_disc or None,
        amulet_anoint=stage_jewel_extras[7][2],
    )
    M = v4.simulate_v3_build_tier(
        maa_em,
        "mid",
        fixed_alloc_nodes=M_raw["alloc_nodes"],
        travel_allocs_override=tplan_m,
        ws2_nodes_override=M_raw["weapon_set_2_nodes"],
        ws1_nodes_override=M_raw["weapon_set_1_nodes"],
        items_override=mid_items,
        jewel_loadout=m_jewels,
        disconnected_nodes=m_disc or None,
        amulet_anoint=stage_jewel_extras[8][2],
    )
    L = v4.simulate_v3_build_tier(
        maa_v7,
        "late",
        fixed_alloc_nodes=L_raw["alloc_nodes"],
        travel_allocs_override=tplan_l,
        ws2_nodes_override=L_raw["weapon_set_2_nodes"],
        ws1_nodes_override=L_raw["weapon_set_1_nodes"],
        items_override=late_items,
        jewel_loadout=l_jewels,
        disconnected_nodes=l_disc or None,
        amulet_anoint=stage_jewel_extras[9][2],
    )
    # Sync Chase travel plan guaranteeing BOTH Set I and Set II meet full gem + Cloak (37 Int) + support reqs!
    C_raw_eff = dict(C_raw, chase_use_atalui=eff_chase_atalui)
    chase_sbar = stage_skill_bar(10, C_raw_eff)
    c_gs, c_gd, c_gi = calc_global_support_reqs(chase_sbar)
    c_ps, c_pd, c_pi = calc_per_skill_support_reqs(chase_sbar, 96, 10)
    c_req_s = max(157, c_agg["req_str"], c_gs, c_ps)
    c_req_d = max(86, c_agg["req_dex"], c_gd, c_pd)
    c_req_i = max(37, c_agg["req_int"], c_gi, c_pi)
    c_tplan = dict(C_raw["travel_allocs"])
    c_ws1_full = sorted(
        (set(C_raw["alloc_nodes"]) - set(C_raw["weapon_set_2_nodes"])) | set(C_raw["weapon_set_1_nodes"]), key=int
    )
    for _ in range(12):
        _, s2, d2, i2 = eval_stage_attrs(
            C_raw["alloc_nodes"],
            c_tplan,
            cg_s,
            cg_d,
            cg_i,
            jewel_loadout=c_jewels,
            disconnected_nodes=c_disc or None,
            amulet_anoint=stage_jewel_extras[10][2],
        )
        _, s1, d1, i1 = eval_stage_attrs(
            c_ws1_full,
            c_tplan,
            cg_s,
            cg_d,
            cg_i,
            jewel_loadout=c_jewels,
            disconnected_nodes=c_disc or None,
            amulet_anoint=stage_jewel_extras[10][2],
        )
        if min(s1, s2) >= c_req_s and min(d1, d2) >= c_req_d and min(i1, i2) >= c_req_i:
            break
        sh_str = [
            k for k in sorted(c_tplan, key=int) if c_tplan[k] == "str" and k not in set(C_raw["weapon_set_2_nodes"])
        ]
        if min(d1, d2) < c_req_d and sh_str:
            c_tplan[sh_str[0]] = "dex"
        elif min(i1, i2) < c_req_i and sh_str:
            c_tplan[sh_str[0]] = "int"
        else:
            break
    C = v4.simulate_v3_build_tier(
        maa_v7,
        "chase",
        fixed_alloc_nodes=C_raw["alloc_nodes"],
        travel_allocs_override=c_tplan,
        ws2_nodes_override=C_raw["weapon_set_2_nodes"],
        ws1_nodes_override=C_raw["weapon_set_1_nodes"],
        items_override=chase_items,
        jewel_loadout=c_jewels,
        disconnected_nodes=c_disc or None,
        amulet_anoint=stage_jewel_extras[10][2],
    )
    C["chase_use_atalui"] = eff_chase_atalui

    for lbl, rr in [("Early", E), ("Mid", M), ("Late", L), ("Chase", C)]:
        sd = rr["offense"]["sustain_detail"]
        assert sd.get("sustain_ok"), f"MAA v{build_ver} {lbl} sustain failed: {sd}"

    return {
        "tg": tg,
        "camp_trees": camp_trees,
        "stage_jewel_extras": stage_jewel_extras,
        "early_items": early_items,
        "mid_items": mid_items,
        "late_items": late_items,
        "chase_items": chase_items,
        "gear_attrs": {
            7: (eg_s, eg_d, eg_i),
            8: (mg_s, mg_d, mg_i),
            9: (lg_s, lg_d, lg_i),
            10: (cg_s, cg_d, cg_i),
        },
        "monotonic_travel_plan": monotonic_travel_plan,
        "act1_travel_plan": act1_travel_plan,
        "karui_lesson": eff_karui,
        "chase_use_atalui": eff_chase_atalui,
        "E": E,
        "M": M,
        "L": L,
        "C": C,
    }


def main() -> None:
    build_ver = _get_build_version()
    OUT_STAGES.mkdir(parents=True, exist_ok=True)
    POB_DIR.mkdir(parents=True, exist_ok=True)
    for old in OUT_STAGES.glob("*.build"):
        old.unlink()

    v4_all = json.loads(V4_RES_PATH.read_text())
    E_raw, M_raw, L_raw, C_raw = v4_all["early"], v4_all["mid"], v4_all["late"], v4_all["chase"]

    synced = sync_endgame_with_monotonic_travel(
        E_raw,
        M_raw,
        L_raw,
        C_raw,
        sensitivity=v4_all.get("sensitivity"),
    )
    eff_karui = synced["karui_lesson"]
    eff_chase_atalui = synced["chase_use_atalui"]
    karui_act4_zh = "萊基亞塔的教誨（15% 護甲套用元素傷害）" if eff_karui == "rakiata" else "岡姆的教誨（+30% 防禦）"
    karui_short_zh = "萊基亞塔" if eff_karui == "rakiata" else "岡姆"
    chase_sup_note_zh = (
        "施放滅世天切搭配阿特路伊的出血與萊基亞塔的流動"
        if eff_chase_atalui
        else "貼王施放滅世天切吃滿近身戰 II 與萊基亞塔的流動"
    )
    tg = synced["tg"]
    camp_trees = synced["camp_trees"]
    stage_jewel_extras = synced["stage_jewel_extras"]
    early_items = synced["early_items"]
    mid_items = synced["mid_items"]
    late_items = synced["late_items"]
    chase_items = synced["chase_items"]
    eg_s, eg_d, eg_i = synced["gear_attrs"][7]
    mg_s, mg_d, mg_i = synced["gear_attrs"][8]
    lg_s, lg_d, lg_i = synced["gear_attrs"][9]
    cg_s, cg_d, cg_i = synced["gear_attrs"][10]
    monotonic_travel_plan = synced["monotonic_travel_plan"]
    act1_travel_plan = synced["act1_travel_plan"]
    E, M, L, C = synced["E"], synced["M"], synced["L"], synced["C"]

    act1_to_act2_refunds = sorted(set(camp_trees[1]) - set(camp_trees[2]), key=int)
    print(f"Act 1 -> Act 2 Lab 1 gold refunds: {len(act1_to_act2_refunds)} nodes ({act1_to_act2_refunds})")

    for lbl, rr in [("Early", E), ("Mid", M), ("Late", L), ("Chase", C)]:
        print(
            f"Synced MAA v{build_ver} {lbl:5s}: StdSt={rr['offense']['std']['steady_state_dps'] / 1e6:.2f}M "
            f"ExpSt={rr['offense']['exp']['steady_state_dps'] / 1e6:.2f}M TTK={rr['offense']['exp']['ttk_s']:.1f}s "
            f"Pool={rr['defenses']['life']}+{rr['defenses']['es']} PhysMH={rr['defenses']['static_phys_mh']} "
            f"EleMH={rr['defenses']['static_ele_mh']} ChMH={rr['defenses']['static_chaos_mh']} Res={rr['defenses']['res']} OK=True"
        )

    STAGES = [
        (
            1,
            "萬兵之主雙手劍 第 1 章",
            "Master_at_Arms_Sword_Act_1",
            16,
            19,
            0,
            1,
            30,
            camp_trees[1],
            None,
            None,
            "<green>{清怪：}按住浴血之刃（準備姿態）→ 充能斬。\n"
            "<orange>{打王：}戰爭之旗 → 非準備姿態輕點充能斬（感電）→ 按住劍刃斬；解鎖裂地刺穿後改準備姿態 → 煉獄戰吼 → 裂地刺穿。\n\n"
            "<rgb(110, 195, 255)>{備註：}打第 1 章尾王前向烏娜買藍玉戒指。",
        ),
        (
            2,
            "萬兵之主雙手劍 第 2 章",
            "Master_at_Arms_Sword_Act_2",
            28,
            36,
            2,
            2,
            30,
            camp_trees[2],
            None,
            None,
            "<rgb(255, 220, 110)>{任務選擇：}泰坦之谷選卡巴拉部落聖物（+1 護符欄位、+30% 護符充能獲取）。\n\n"
            "<green>{清怪：}風切突刺 → 浴血之刃 → 旋風斬（22 等前用充能斬）＋鮮血之捷。\n"
            "<orange>{打王：}浴血之刃 → 煉獄戰吼 → 裂地刺穿（輕轉旋風斬拔穿刺；一路沿用到 41 等換滅世天切）。\n"
            "<rgb(110, 195, 255)>{備註：}絲克瑪試煉點多重大師（0 退點銜接第 1 章），雙手劍鎖定套裝 I 與 II。",
        ),
        (
            3,
            "萬兵之主雙手劍 第 3 章",
            "Master_at_Arms_Sword_Act_3",
            44,
            56,
            4,
            3,
            60,
            camp_trees[3],
            None,
            None,
            "<rgb(255, 220, 110)>{任務選擇：}岩石之劇毒藥水（+25% 暈眩門檻）。\n\n"
            "<green>{清怪：}風切突刺 → 浴血之刃 → 旋風斬＋鮮血之捷。\n"
            "<orange>{打王：}41 等前沿用浴血之刃 → 煉獄戰吼 → 裂地刺穿；41 等換滅世天切改旋風斬 1 秒 → 沙塵斬 → 煉獄戰吼 → 滅世天切。\n"
            "<rgb(110, 195, 255)>{備註：}41 等直接 1 換 1 替換裂地刺穿；滿 100 榮耀插戰爭之旗。",
        ),
        (
            4,
            "萬兵之主雙手劍 第 4 章",
            "Master_at_Arms_Sword_Act_4",
            54,
            70,
            6,
            4,
            60,
            camp_trees[4],
            None,
            None,
            f"<rgb(255, 220, 110)>{{任務選擇：}}{karui_act4_zh}｜先祖刺青三抗 +5%｜正義女神 +30% 藥劑生命恢復。\n\n"
            "<green>{清怪：}風切突刺 → 浴血之刃 → 旋風斬＋鮮血之捷。\n"
            "<orange>{打王：}浴血之刃 → 旋風斬 1 秒 → 沙塵斬 → 煉獄戰吼 → 狙擊者印記 → 滅世天切蓄滿釋放。\n"
            "<rgb(110, 195, 255)>{備註：}狙擊者印記停在 8 等；沙暴衝擊與戰爭之旗滿 100 榮耀施放。",
        ),
        (
            5,
            "萬兵之主雙手劍 第 5 章",
            "Master_at_Arms_Sword_Act_5",
            60,
            80,
            6,
            5,
            100,
            camp_trees[5],
            None,
            None,
            "<rgb(255, 220, 110)>{任務選擇：}蓄水池神秘藥罈（+5% 生命）；腐疫墓穴寶石殼顱骨（+40 精魂）。\n\n"
            "<green>{清怪：}風切突刺 → 每 6 秒補浴血之刃 → 旋風斬＋鮮血之捷。\n"
            "<orange>{打王：}浴血之刃 → 旋風斬 1 秒 → 沙塵斬 → 煉獄戰吼 → 狙擊者印記 → 滅世天切蓄滿釋放。\n"
            "<rgb(110, 195, 255)>{備註：}狙擊者印記停在 9 等；狂戰等終局中期換血之代價再開啟。",
        ),
        (
            6,
            "萬兵之主雙手劍 第 6 章",
            "Master_at_Arms_Sword_Act_6",
            65,
            89,
            6,
            5,
            100,
            camp_trees[6],
            None,
            None,
            "<green>{清怪：}風切突刺 → 每 6 秒補浴血之刃 → 旋風斬＋鮮血之捷。\n"
            "<orange>{打王：}浴血之刃 → 旋風斬 1 秒 → 沙塵斬 → 煉獄戰吼 → 狙擊者印記 → 滅世天切蓄滿釋放。\n"
            "<rgb(110, 195, 255)>{備註：}狙擊者印記停在 10 等；進異界後解探險沃拉娜的恩惠（+5% 全元素抗性），可換烈炎之袍。",
        ),
        (
            7,
            "萬兵之主雙手劍 終局前期",
            "Master_at_Arms_Sword_Early_Endgame",
            75,
            99,
            8,
            99,
            100,
            E["alloc_nodes"],
            E,
            E["gear_summary"],
            f"<rgb(255, 220, 110)>{{任務選擇：}}第 2 章卡巴拉聖物｜第 3 章暈眩門檻｜第 4 章{karui_short_zh}＋三抗＋30% 生命藥劑。\n\n"
            "<green>{清怪：}風切突刺 → 每 6 秒補浴血之刃 → 旋風斬＋鮮血之捷。\n"
            "<orange>{打王：}浴血之刃 → 旋風斬 1 秒 → 沙塵斬 → 煉獄戰吼 → 狙擊者印記 → 滅世天切蓄滿釋放。\n"
            "<rgb(110, 195, 255)>{備註：}狙擊者印記停在 12 等；穿烈炎之袍需 37 智慧；解異界沃拉娜的恩惠補 +5% 全元素抗性。",
        ),
        (
            8,
            "萬兵之主雙手劍 終局中期",
            "Master_at_Arms_Sword_Mid_Endgame",
            85,
            109,
            8,
            99,
            100,
            M["alloc_nodes"],
            M,
            M["gear_summary"],
            f"<rgb(255, 220, 110)>{{任務選擇：}}第 2 章卡巴拉｜第 3 章暈眩｜第 4 章{karui_short_zh}＋三抗＋藥劑｜異界沃拉娜（+5% 全抗）。\n\n"
            "<green>{清怪：}風切突刺 → 每 6 秒補浴血之刃 → 旋風斬＋鮮血之捷。\n"
            "<orange>{打王：}浴血之刃 → 旋風斬 1 秒 → 沙塵斬 → 煉獄戰吼 → 狙擊者印記 → 滅世天切蓄滿釋放。\n"
            "<rgb(110, 195, 255)>{備註：}裝備血之代價後開啟狂戰；血之代價插高階肉體符文；狙擊者印記停在 12 等。",
        ),
        (
            9,
            "萬兵之主雙手劍 終局後期",
            "Master_at_Arms_Sword_Late_Endgame",
            92,
            116,
            8,
            99,
            100,
            L["alloc_nodes"],
            L,
            L["gear_summary"],
            f"<rgb(255, 220, 110)>{{任務選擇：}}第 2 章卡巴拉｜第 3 章暈眩｜第 4 章{karui_short_zh}＋三抗＋藥劑｜異界沃拉娜（+5% 全抗）。\n\n"
            "<green>{清怪：}風切突刺 → 每 6 秒補浴血之刃 → 旋風斬＋鮮血之捷。\n"
            "<orange>{打王：}浴血之刃 → 旋風斬 1 秒 → 沙塵斬 → 煉獄戰吼 → 狙擊者印記 → 滅世天切蓄滿釋放。\n"
            "<rgb(110, 195, 255)>{備註：}狙擊者印記停在 12 等；沙暴衝擊與戰爭之旗滿 100 榮耀施放。",
        ),
        (
            10,
            "萬兵之主雙手劍 頂配",
            "Master_at_Arms_Sword_Chase",
            96,
            120,
            8,
            99,
            100,
            C["alloc_nodes"],
            C,
            C["gear_summary"],
            f"<rgb(255, 220, 110)>{{任務選擇：}}第 2 章卡巴拉｜第 3 章暈眩｜第 4 章{karui_short_zh}＋三抗＋藥劑｜異界沃拉娜（+5% 全抗）。\n\n"
            "<green>{清怪：}風切突刺 → 每 6 秒補浴血之刃 → 旋風斬＋鮮血之捷。\n"
            "<orange>{打王：}浴血之刃 → 旋風斬 1 秒 → 沙塵斬 → 煉獄戰吼 → 狙擊者印記 → 滅世天切蓄滿釋放。\n"
            f"<rgb(110, 195, 255)>{{備註：}}狙擊者印記停在 12 等；{chase_sup_note_zh}；終局後期轉頂配需重配部分天賦與套裝 II 節點。",
        ),
    ]

    # Pick connected 6-node WS2 / WS1 branches for campaign Acts 2-6 & synced Endgame stages 7-10!
    spec_xmls: list[str] = []
    skillset_xmls: list[str] = []
    items_xml: list[str] = []
    itemsets_xml: list[str] = []
    next_iid = 1

    stage_built: list[dict] = []
    # Strictly monotonic Set I & Set II branches across Act 1 -> Act 2 -> Act 6 -> Early -> Mid -> Late!
    # E["weapon_set_1_nodes"] attaches to Act 2+ with 0 overlap through Chase (ZERO Set I respec EVER!)
    ws1_perm = list(E["weapon_set_1_nodes"])
    ws2_end = list(E["weapon_set_2_nodes"])
    assert not (set(camp_trees[1]) & set(ws2_end)), (
        f"Act 1 shared tree overlaps permanent Set II nodes: {sorted(set(camp_trees[1]) & set(ws2_end), key=int)}"
    )
    ws1_attach_prot = {nb for u in ws1_perm for nb in tg.adj.get(u, ()) if nb in set(camp_trees[2])}
    ws2_by_stage: dict[int, list[str]] = {}
    # Seed prev_shared_2_6 with Act 1's shared nodes so Act 2 NEVER converts an Act 1 shared passive into Set II-only!
    prev_shared_2_6: set[str] = set(camp_trees[1])
    for s_c in range(2, 7):
        c_set = set(camp_trees[s_c])
        if set(ws2_end).issubset(c_set) and not (prev_shared_2_6 & set(ws2_end)):
            ws2_by_stage[s_c] = list(ws2_end)
        else:
            # Protect all nodes already in previous stage's Shared (= Set I) AND any ws1 attachment nodes,
            # while preferring nodes from ws2_end so BOTH Set I & Set II are 100% strictly monotonic Act 1 -> Late!
            ws2_by_stage[s_c] = v4r.pick_leaf_ws2_6(
                camp_trees[s_c],
                DUELIST_ROOT,
                tg,
                ws1_attach_prot | prev_shared_2_6,
                set(ws2_end),
            )
        prev_shared_2_6 = c_set - set(ws2_by_stage[s_c])

    # Hard assertion: BOTH Weapon Set I and Weapon Set II MUST be independently monotonic from Act 1 through Late!
    prev_ws1_full: set[str] | None = None
    prev_ws2_full: set[str] | None = None
    for s_idx_m in range(1, 10):
        if s_idx_m == 1:
            cur_ws1_m = set(camp_trees[1])
            cur_ws2_m = set(camp_trees[1])
        elif s_idx_m <= 6:
            cur_ws2_m = set(camp_trees[s_idx_m])
            cur_ws1_m = (cur_ws2_m - set(ws2_by_stage[s_idx_m])) | set(ws1_perm)
        else:
            end_m = {7: E, 8: M, 9: L}[s_idx_m]
            disc_m = set(stage_jewel_extras[s_idx_m][1] or ())
            cur_ws2_m = set(end_m["alloc_nodes"]) | disc_m
            cur_ws1_m = (
                (set(end_m["alloc_nodes"]) - set(end_m["weapon_set_2_nodes"]))
                | set(end_m["weapon_set_1_nodes"])
                | disc_m
            )
        if prev_ws1_full is not None and prev_ws2_full is not None:
            dropped_ws1 = sorted(prev_ws1_full - cur_ws1_m, key=int)
            dropped_ws2 = sorted(prev_ws2_full - cur_ws2_m, key=int)
            assert not dropped_ws1, f"Stage {s_idx_m - 1} -> {s_idx_m} broke Weapon Set I monotonicity: -{dropped_ws1}"
            assert not dropped_ws2, f"Stage {s_idx_m - 1} -> {s_idx_m} broke Weapon Set II monotonicity: -{dropped_ws2}"
        prev_ws1_full, prev_ws2_full = cur_ws1_m, cur_ws2_m
    for snum, sname, slug, clv, pts, asc_pts, max_st, sp_cap, alloc_nodes, end_r, gear_list, guide_txt in STAGES:
        asc_nodes = ASC_STAGES[asc_pts]
        eff_sp_cap = int(end_r["spirit"]["total"]) if end_r is not None else sp_cap
        sbar = stage_skill_bar(snum, end_r)
        st_j_load, st_j_disc, st_j_anoint = stage_jewel_extras.get(snum, (None, None, None))
        st_disc_list = sorted({str(n) for n in (st_j_disc or ())}, key=int)
        if snum == 1:
            tmap, ts, td, ti = eval_stage_attrs(alloc_nodes, act1_travel_plan, 0.0, 0.0, 0.0)
            ws1_nodes, ws2_nodes = [], []
        elif snum <= 6:
            tmap, ts, td, ti = eval_stage_attrs(alloc_nodes, monotonic_travel_plan, 0.0, 0.0, 0.0)
            ws1_nodes = list(ws1_perm)
            ws2_nodes = list(ws2_by_stage[snum])
        else:
            gs_v, gd_v, gi_v = {
                7: (eg_s, eg_d, eg_i),
                8: (mg_s, mg_d, mg_i),
                9: (lg_s, lg_d, lg_i),
                10: (cg_s, cg_d, cg_i),
            }[snum]
            t_base = monotonic_travel_plan if snum <= 9 else C["travel_allocs"]
            tmap, ts, td, ti = eval_stage_attrs(
                alloc_nodes,
                t_base,
                gs_v,
                gd_v,
                gi_v,
                jewel_loadout=st_j_load,
                disconnected_nodes=st_disc_list or None,
                amulet_anoint=st_j_anoint,
            )
            ws2_nodes = list(end_r["weapon_set_2_nodes"])
            ws1_nodes = list(end_r["weapon_set_1_nodes"])

        # Verify Set I and Set II connectivity & independent attribute sufficiency!
        verify_connected(alloc_nodes, tg)
        ws1_tmap = dict(tmap)
        if ws1_nodes:
            shared = sorted(set(alloc_nodes) - set(ws2_nodes), key=int)
            verify_connected(shared, tg)
            assert len(ws1_nodes) == 6 and len(ws2_nodes) == 6
            assert not (set(ws1_nodes) & set(alloc_nodes)) and set(ws2_nodes).issubset(set(alloc_nodes))
            ws1_full = sorted(set(shared) | set(ws1_nodes), key=int)
            verify_connected(ws1_full, tg)
            _, ws1_tr_list = v4.parse_v3_passive_stats(ws1_nodes, RAW_NODES)
            for tnid in ws1_tr_list:
                ws1_tmap[tnid] = "str"
            gs_v, gd_v, gi_v = (
                (0.0, 0.0, 0.0)
                if snum <= 6
                else {7: (eg_s, eg_d, eg_i), 8: (mg_s, mg_d, mg_i), 9: (lg_s, lg_d, lg_i), 10: (cg_s, cg_d, cg_i)}[snum]
            )
            _, ts1, td1, ti1 = eval_stage_attrs(
                ws1_full,
                ws1_tmap,
                gs_v,
                gd_v,
                gi_v,
                jewel_loadout=st_j_load,
                disconnected_nodes=st_disc_list or None,
                amulet_anoint=st_j_anoint,
            )
            # Check Set I legality too!
            assert_stage_legal(snum, sbar, clv, ts1, td1, ti1, max_st, eff_sp_cap)
            if snum >= 7:
                end_items_map = {7: early_items, 8: mid_items, 9: late_items, 10: chase_items}
                assert_gear_attrs_legal(
                    snum,
                    end_items_map[snum],
                    ws1_full,
                    ws1_tmap,
                    20.0,
                    "Set I",
                    jewel_loadout=st_j_load,
                    disconnected_nodes=st_disc_list or None,
                    amulet_anoint=st_j_anoint,
                )

        sp_used, sup_pool = assert_stage_legal(snum, sbar, clv, ts, td, ti, max_st, eff_sp_cap)
        if snum >= 7:
            end_items_map = {7: early_items, 8: mid_items, 9: late_items, 10: chase_items}
            assert_gear_attrs_legal(
                snum,
                end_items_map[snum],
                alloc_nodes,
                tmap,
                20.0,
                "Set II",
                jewel_loadout=st_j_load,
                disconnected_nodes=st_disc_list or None,
                amulet_anoint=st_j_anoint,
            )

        # PoB2 SkillSet XML
        sblocks: list[str] = []
        gq = 20 if snum >= 7 else 0
        for sk_name, sups, _ in sbar:
            if sk_name == "Sniper's Mark":
                cap_ov = {4: 8, 5: 9, 6: 10}.get(snum, 12)
            elif sk_name == "Infernal Cry" and snum == 2:
                cap_ov = 7
            else:
                cap_ov = None
            glv = max_legal_gem_lv(sk_name, clv, ts, td, ti, allow_corrupt_21=(snum == 10), cap_override=cap_ov)
            is_en = "false" if (snum == 3 and sk_name == "Perforate") else "true"
            sk_lbl = (
                "Perforate (Lv28-40 bossing; swap to Worldcutter at Lv41)"
                if (snum == 3 and sk_name == "Perforate")
                else sk_name
            )
            gxml = [
                f'\t\t\t\t<Gem nameSpec="{sx.escape(sk_name)}" gemId="{GEM_META[sk_name]}" level="{glv}" quality="{gq}" enabled="{is_en}"/>'
            ]
            for sn in sups:
                gxml.append(
                    f'\t\t\t\t<Gem nameSpec="{sx.escape(sn)}" gemId="{GEM_META[sn]}" level="1" quality="0" enabled="{is_en}"/>'
                )
            sblocks.append(
                f'\t\t\t<Skill mainActiveSkill="1" enabled="{is_en}" label="{sx.escape(sk_lbl)}">\n'
                + "\n".join(gxml)
                + "\n\t\t\t</Skill>"
            )
        skillset_xmls.append(
            f'\t\t<SkillSet id="{snum}" title="{sx.escape(sname)} (Lv{clv})">\n'
            + "\n".join(sblocks)
            + "\n\t\t</SkillSet>"
        )

        # PoB2 ItemSet & Spec XML (single-source-of-truth helper shared with export_endgame_stage_with_jewels!)
        st_items_xml, st_itemset_xml, st_spec_xml, next_iid = _build_stage_items_and_spec_xml(
            snum=snum,
            sname=sname,
            clv=clv,
            pts=pts,
            alloc_nodes=alloc_nodes,
            disc_list=st_disc_list,
            ws1_nodes=ws1_nodes,
            ws2_nodes=ws2_nodes,
            asc_nodes=asc_nodes,
            ws1_tmap=ws1_tmap,
            gear_list=gear_list,
            next_iid=next_iid,
            include_flasks=True,
        )
        items_xml.extend(st_items_xml)
        itemsets_xml.append(st_itemset_xml)
        spec_xmls.append(st_spec_xml)

        stage_built.append(
            {
                "snum": snum,
                "sname": sname,
                "slug": slug,
                "clv": clv,
                "pts": pts,
                "alloc_nodes": alloc_nodes,
                "disconnected_nodes": st_disc_list,
                "asc_nodes": asc_nodes,
                "ws1_nodes": ws1_nodes,
                "ws2_nodes": ws2_nodes,
                "travel_allocs": ws1_tmap,
                "sbar": sbar,
                "gear_list": gear_list,
                "guide_txt": guide_txt,
                "attrs": (ts, td, ti),
                "sp_used": sp_used,
                "sp_cap": eff_sp_cap,
                "sup_pool": sup_pool,
            }
        )

    Cd, Co = C["defenses"], C["offense"]
    C_res = [int(x) for x in Cd["res"].split("/")]
    pob_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<PathOfBuilding2>
\t<Build level="96" targetVersion="0_1" mainSocketGroup="1" viewMode="TREE" className="Duelist" ascendClassName="Master at Arms">
\t\t<PlayerStat stat="TotalDPS" value="{Co["exp"]["steady_state_dps"]}"/>
\t\t<PlayerStat stat="CombinedDPS" value="{Co["exp"]["steady_state_dps"]}"/>
\t\t<PlayerStat stat="FullDPS" value="{Co["exp"]["steady_state_dps"]}"/>
\t\t<PlayerStat stat="Life" value="{Cd["life"]}"/>
\t\t<PlayerStat stat="EnergyShield" value="{Cd["es"]}"/>
\t\t<PlayerStat stat="Evasion" value="{Cd["evasion"]}"/>
\t\t<PlayerStat stat="Armour" value="{Cd["armour"]}"/>
\t\t<PlayerStat stat="TotalEHP" value="{Cd["ehp_norm"]}"/>
\t\t<PlayerStat stat="PhysicalMaximumHitTaken" value="{Cd["static_phys_mh"]}"/>
\t\t<PlayerStat stat="FireMaximumHitTaken" value="{Cd["static_ele_mh"]}"/>
\t\t<PlayerStat stat="ColdMaximumHitTaken" value="{Cd["static_ele_mh"]}"/>
\t\t<PlayerStat stat="LightningMaximumHitTaken" value="{Cd["static_ele_mh"]}"/>
\t\t<PlayerStat stat="ChaosMaximumHitTaken" value="{Cd["static_chaos_mh"]}"/>
\t\t<PlayerStat stat="FireResist" value="{C_res[0]}"/>
\t\t<PlayerStat stat="ColdResist" value="{C_res[1]}"/>
\t\t<PlayerStat stat="LightningResist" value="{C_res[2]}"/>
\t\t<PlayerStat stat="ChaosResist" value="{C_res[3]}"/>
\t</Build>
\t<Tree activeSpec="10">
{chr(10).join(spec_xmls)}
\t</Tree>
\t<Skills activeSkillSet="10">
{chr(10).join(skillset_xmls)}
\t</Skills>
\t<Items activeItemSet="10" useSecondWeaponSet="true">
{chr(10).join(items_xml)}
{chr(10).join(itemsets_xml)}
\t</Items>
\t<Config activeConfigSet="1">
\t\t<ConfigSet id="1" title="Default">
\t\t\t<Input name="resistancePenalty" number="-40"/>
\t\t</ConfigSet>
\t</Config>
\t<Notes>PoE2 1.0 Master at Arms Sword v{build_ver} (0-respec Act 1 -> Late; exact Act 1-6 budgets 19/36/56/70/80/89; dead Projectile branches removed; Cloak of Flame + Malice Impale + Deafening Cries Set II + price-evaluated PoE2 1.0 Unique &amp; Time-Lost Jewels). All 10 Specs, SkillSets &amp; ItemSets match Master_at_Arms_Sword_*.build 1-to-1.</Notes>
</PathOfBuilding2>
"""
    pob_code = exp3.encode_pob_code(pob_xml)
    (POB_DIR / "master_at_arms_sword_10stage.xml").write_text(pob_xml)
    (POB_DIR / "master_at_arms_sword_10stage.pob2.txt").write_text(pob_code)
    links_path = _P.MAA_POB_DIR / "pob_links.json"
    links = json.loads(links_path.read_text()) if links_path.exists() else {}
    if "--no-upload" in sys.argv:
        pob_url = links.get("master_at_arms_sword_10stage", "https://poe.ninja/poe2/pob/local-dry-run")
        print(f"Skipped poe.ninja upload (--no-upload); reusing {pob_url}")
    else:
        pob_url = exp3.upload_poe_ninja(pob_code)
        print(f"Uploaded 10-stage Master at Arms Sword v{build_ver} PoB2 -> {pob_url}")
        links["master_at_arms_sword_10stage"] = pob_url
        links_path.write_text(json.dumps(links, indent=2) + "\n")

    for sd in stage_built:
        snum, sname, slug = sd["snum"], sd["sname"], sd["slug"]
        alloc_nodes, asc_nodes = sd["alloc_nodes"], sd["asc_nodes"]
        doc = _build_stage_build_doc(
            snum=snum,
            sname=sname,
            slug=slug,
            alloc_nodes=alloc_nodes,
            disc_list=list(sd.get("disconnected_nodes", ())),
            asc_nodes=asc_nodes,
            ws1_nodes=sd["ws1_nodes"],
            ws2_nodes=sd["ws2_nodes"],
            tmap=sd["travel_allocs"],
            sbar=sd["sbar"],
            gear_list=sd["gear_list"],
            guide_txt=sd["guide_txt"],
            pob_url=pob_url,
        )
        out_file = OUT_STAGES / f"{slug}.build"
        out_file.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n")
        ts, td, ti = sd["attrs"]
        sp = sd["sup_pool"]
        skills = doc["skills"]
        print(
            f"  PASS Stage {snum:2d} {out_file.name:<40} | {len(alloc_nodes):3d} reg + {len(asc_nodes):2d} asc | "
            f"{len(skills):2d} skills (min {min(len(x['support_skills']) for x in skills)} sups) | "
            f"Sp {sd['sp_used']:2d}/{sd['sp_cap']:3d} | Attr {ts:3d}S/{td:3d}D/{ti:2d}I (sup {sp[0]:2d}/{sp[1]:2d}/{sp[2]:2d})"
        )

    print(f"\nALL 10 MASTER AT ARMS SWORD v{build_ver} STAGES BUILT & SCHEMA-VALIDATED IN {OUT_STAGES}!")


if __name__ == "__main__":
    main()
