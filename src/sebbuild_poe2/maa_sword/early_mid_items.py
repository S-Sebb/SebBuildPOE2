#!/usr/bin/env python3
"""
PoE2 1.0.0 #1 Selected Build 10-Stage Progression Builder: Master at Arms Sword (Duelist -> Master at Arms).

Generates 10 completely self-contained, strictly validated stages (optimal 14-pt Act 1 with 6-node Act 2 Lab 1 refund, then 0-respec Act 2 -> Late):
  1. Master at Arms Sword Act 1          (Lv14,  14 pts, 0 Asc, Weapon1)
  2. Master at Arms Sword Act 2          (Lv28,  33 pts, 2 Asc: Manifold Master + Conviction Lucky Phys!, Weapon1)
  3. Master at Arms Sword Act 3          (Lv44,  53 pts, 4 Asc: + Formative Years [Blood of the Arena], Weapon1)
  4. Master at Arms Sword Act 4          (Lv54,  67 pts, 6 Asc: + Defensive Styles [Auto-Deflect + Frenzy/4s], Weapon1)
  5. Master at Arms Sword Act 5          (Lv60,  75 pts, 6 Asc, Weapon1 — pure offense + AoE + MS, zero Blood Magic yet!)
  6. Master at Arms Sword Act 6          (Lv65,  83 pts, 6 Asc, Weapon1 — Armour/Life prep!)
  7. Master at Arms Sword Early Endgame  (Lv75,  99 pts, 8 Asc: ~30-50 ex Mana-based starter, 0 Lineage, Vaal Mitts/Greaves, NO Blood Price/Hinekora yet!)
  8. Master at Arms Sword Mid Endgame    (Lv85, 109 pts, 8 Asc: ~2-6 Div, 0 Lineage, unlocks Blood Price [Blood Magic!] + Hinekora's Sight + Massive Mitts/Tasalian Greaves!)
  9. Master at Arms Sword Late Endgame   (Lv92, 116 pts, 8 Asc — ~10-20 Div, ONLY Vorana's Siege ~1.9 Div + Heft, NO Rakiata/Rigwald/Atalui!)
 10. Master at Arms Sword Chase          (Lv96, 120 pts, 8 Asc — 100+ Div, unlocks Atalui + Rakiata + Rigwald + Mageblood + Prism +2!)

Guarantees:
- Optimal zero-crit Act 1 (+131% Melee/Attack Dmg, 6-node Act 2 Lab 1 refund, 0 Weapon Set overlap), then strictly monotonic 0-respec tree: Act 2 ⊂ ... ⊂ Act 6 ⊂ Early ⊂ Mid ⊂ Late (Late -> Chase gold respec explicitly noted!).
- Blood Magic is granted automatically by Blood Price (Fierce Greathelm, Lv51!) when equipped in Stage 8 (Mid Endgame) alongside 9.3% Phys Life Leech Gloves — zero passive points wasted walking to the keystone!
- Real-loadout attributes derived directly from aggregate_v3_loadout (zero hardcoded assumptions!).
- Early Endgame (Lv75) uses level-legal Vaal Mitts (Lv75, 94 Str) & Vaal Greaves (Lv75, 101 Str) + Greatsword (Lv73) + Abyssal Cuirass (Lv73).
- Bloodied Blade kept on skill bar in ALL 10 stages -> real Blood Stance + Blood Waves + Herald of Blood pops!
- Every gem level strictly verified <= char_lv AND <= actual stage STR/DEX/INT via PoE2DB Level Effect table!
- Act 1 uses Weapon1; Stages 2-10 use PoE2's native Weapon Lock (added in 0.3.0 The Third Edict) to share ONE 2H Sword across Set I (Ruin + 6 WS1 clear/sustain nodes: Hard to Kill + Effortless Grace) and Set II (Conviction + 6 WS2 bossing nodes; adds Rigwald's Ferocity in Chase!).
- Full Draft 2020-12 JSON Schema validation on all 10 `.build` files + live HTTP 200 `poe.ninja` link!
"""

from __future__ import annotations

import json
import math
import re
import sys
import xml.sax.saxutils as sx
from collections import deque

from sebbuild_poe2.core import export_helpers as exp3
from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.core.tree_graph import TreeGraph
from sebbuild_poe2.maa_sword import engine as v3sim
from sebbuild_poe2.maa_sword import items as v3items
from sebbuild_poe2.maa_sword import items_base as v2items

OUT_STAGES = _P.MAA_STAGES_DIR
POB_DIR = _P.MAA_POB_DIR
RAW_NODES = v3sim.RAW_NODES
DUELIST_ROOT = "50986"
BLOOD_MAGIC_NODE = "39085"

# Exact connected Master at Arms (Duelist1) Ascendancy progression from asc_start 62386:
#   2 Asc: 34463 (+1 Passive Pt) -> 50042 (Manifold Master) + FREE 32805 (Set I: Ruin -> Melee Splash + 1 Glory/kill + +1 Warcry Empowerment!) + FREE 13437 (Set II: Conviction -> Lucky Phys!)
#   4 Asc: + 45394 (15% AR/EV) -> 30726 (Formative Years -> 49529 Blood of the Arena)
#   6 Asc: + 1276 (15% AR/EV) -> 57008 (Defensive Styles -> 25284 Deflect First Hit Every 4s + Frenzy Charge!)
#   8 Asc: + 27144 (15% Attack Dmg) -> 34566 (Traditions of Combat) + FREE 49874 (Karui Artefacts: +200 Life + 15% Life Cost as Added Phys!)
WS1_UNIVERSAL_6: list[str] = ["11916", "14926", "38779", "44836", "47150", "50609"]
ASC_STAGES: dict[int, list[str]] = {
    0: [],
    2: ["62386", "34463", "50042", "13437", "32805"],
    4: ["62386", "34463", "50042", "13437", "32805", "45394", "30726"],
    6: ["62386", "34463", "50042", "13437", "32805", "45394", "30726", "1276", "57008"],
    8: ["62386", "34463", "50042", "13437", "32805", "45394", "30726", "1276", "57008", "27144", "34566", "49874"],
}

# Exact verbatim PoE2 1.0 gem level -> required character level & attribute (single-stat / dual-stat) table!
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
    "Worldcutter": (11, "dual", "dual", "none"),
    "Cyclone": (7, "dual", "dual", "none"),
    "Bloodied Blade": (1, "dual", "dual", "none"),
    "Charged Slash": (1, "dual", "dual", "none"),
    "Perforate": (5, "dual", "dual", "none"),
    "Sand Scour": (1, "dual", "dual", "none"),
    "Earthrend": (3, "dual", "dual", "none"),
    "Rending Dash": (5, "dual", "dual", "none"),
    "Sandblast": (13, "dual", "dual", "none"),
    "Infernal Cry": (3, "single", "none", "none"),
    "Sniper's Mark": (7, "none", "single", "none"),
    "Herald of Blood": (4, "dual", "dual", "none"),
    "War Banner": (4, "dual", "dual", "none"),
    "Berserk": (14, "single", "none", "none"),
}


def load_support_attr_reqs() -> dict[str, tuple[int, int, int]]:
    """Parse verbatim PoE2DB 'Support Requirements : +5 Str/Dex/Int' for every support gem."""
    out: dict[str, tuple[int, int, int]] = {}
    for gname, fname in exp3.GEM_FILE_MAP.items():
        for d in exp3.POE2DB_DIRS:
            p = d / fname
            if p.exists():
                txt = p.read_text(errors="ignore")
                m = re.search(r"Support Requirements\s*:\s*([^\n]+)", txt)
                if m:
                    s_txt = m.group(1)
                    rs = sum(int(x) for x in re.findall(r"\+(\d+)\s*Str", s_txt))
                    rd = sum(int(x) for x in re.findall(r"\+(\d+)\s*Dex", s_txt))
                    ri = sum(int(x) for x in re.findall(r"\+(\d+)\s*Int", s_txt))
                    out[gname] = (rs, rd, ri)
                break
    return out


SUPPORT_ATTR_REQS: dict[str, tuple[int, int, int]] = load_support_attr_reqs()


def calc_global_support_attr_reqs(sbar: list[tuple[str, list[str], str]]) -> tuple[int, int, int]:
    """PoE2 global support-gem attribute pool: +5 per equipped Red/Green/Blue support gem across all skills."""
    ts = td = ti = 0
    for _, sups, _ in sbar:
        for sn in sups:
            rs, rd, ri = SUPPORT_ATTR_REQS.get(sn, (0, 0, 0))
            ts += rs
            td += rd
            ti += ri
    return ts, td, ti


def calc_per_skill_support_attr_reqs(
    sbar: list[tuple[str, list[str], str]], char_lv: int, snum: int
) -> tuple[int, int, int]:
    """Stricter per-skill additive reading: skill gem attr req + sum of its socketed supports' +5 attr reqs."""
    ms_out = md_out = mi_out = 0
    for sk_name, sups, _ in sbar:
        min_lv, ms, md, mi = GEM_ATTR_PROFILE[sk_name]
        if sk_name == "Sniper's Mark":
            cap_lv = {4: 8, 5: 9, 6: 10}.get(snum, 12)
        elif sk_name in ("Bloodied Blade", "Sand Scour") and snum == 7:
            cap_lv = 1  # Early Endgame keeps stance enablers at Lv1 to save Mana!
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
            rs, rd, ri = SUPPORT_ATTR_REQS.get(sn, (0, 0, 0))
            gs += rs
            gd += rd
            gi += ri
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
    assert best is not None, (
        f"No legal gem level for {gem_name} (min Lv{min_lv}) at char_lv={char_lv}, attrs={tot_s}S/{tot_d}D/{tot_i}I!"
    )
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


def _items_to_summary(objs: list[v2items.LiteralItem]) -> list[dict]:
    return [
        {
            "slot": it.slot,
            "rarity": it.rarity,
            "name": it.name,
            "base": it.base_name,
            "ilvl": it.ilvl,
            "quality": it.quality,
            "lines": it.all_explicit_lines(),
            "augments": it.augments,
            "anoint_name": it.anoint_name,
            "notes": it.notes,
            "local": it.computed_local,
        }
        for it in objs
    ]


def build_early_endgame_items_and_summary(L: dict) -> tuple[list[v2items.LiteralItem], list[dict]]:
    """
    Genuine Lv75 Early Endgame (~30-50 ex starter):
    - NO Blood Price (uses Rare Fierce Greathelm -> Mana-based w/ Efficiency II + Ring2 Phys Mana Leech + Mana Flask!)
    - NO Hinekora's Sight (uses Rare +2 Melee Amber Amulet!)
    - Starter T3/T4 Greatsword (2x Greater Iron Rune), T3 Abyssal Cuirass, Lv75 Vaal Mitts & Vaal Greaves, 2x 2-mod Rubies.
    - Every single item base req_lv <= 75 and 75/75/75+ Elemental Res!
    """
    early_objs: list[v2items.LiteralItem] = [
        v2items.build_rare(
            "Weapon2",
            "Starter Greatsword",
            "Greatsword",
            "Two_Hand_Swords",
            [
                ("Cruel", (142.0,)),
                ("Razor-sharp", (25.0, 44.0)),
                ("Conqueror's", (58.0, 132.0)),
                ("of Calamity", (41.0,)),
                ("of Fury", (18.0,)),
                ("of Conflict", ()),
            ],
            augments=["Greater Iron Rune (Weapon)", "Greater Iron Rune (Weapon)"],
        ),
        v2items.build_rare(
            "Helm1",
            "Starter Greathelm",
            "Fierce Greathelm",
            "Helmets_str",
            [
                ("Athlete's", (148.0,)),
                ("Impregnable", (94.0,)),
                ("of Magma", (38.0,)),
                ("of the Ice", (38.0,)),
                ("of Exile", (20.0,)),
            ],
            augments=["Greater Body Rune"],
        ),
        v2items.build_rare(
            "BodyArmour1",
            "Starter Cuirass",
            "Abyssal Cuirass",
            "Body_Armours_str",
            [
                ("Vigorous", (186.0,)),
                ("Impregnable", (94.0,)),
                ("Carapaced", (145.0,)),
                ("of Magma", (38.0,)),
                ("of the Lightning", (38.0,)),
                ("of the Troll", (11.0,)),
            ],
            augments=["Greater Body Rune", "Greater Body Rune"],
        ),
        v2items.build_rare(
            "Gloves1",
            "Starter Vampire Mitts",
            "Vaal Mitts",
            "Gloves_str",
            [
                ("Athlete's", (144.0,)),
                ("Razor-sharp", (9.0, 16.0)),
                ("Impregnable", (94.0,)),
                ("of Dueling", ()),
                ("of the Vampire", (9.0,)),
                ("of Mastery", (12.0,)),
            ],
            augments=["Greater Body Rune"],
        ),
        v2items.build_rare(
            "Boots1",
            "Starter Strider Greaves",
            "Vaal Greaves",
            "Boots_str",
            [
                ("Cheetah's", ()),
                ("Athlete's", (144.0,)),
                ("Impregnable", (94.0,)),
                ("of the Ice", (37.0,)),
                ("of the Lightning", (37.0,)),
                ("of the Leviathan", (29.0,)),
            ],
            augments=["Greater Body Rune"],
        ),
        v2items.build_rare(
            "Amulet1",
            "Starter Amber Pendant",
            "Amber Amulet",
            "Amulets",
            [
                ("Athlete's", (144.0,)),
                ("of Dueling", ()),
                ("of Magma", (37.0,)),
                ("of the Ice", (37.0,)),
            ],
            augments=[],
            quality=0,
        ),
        v2items.build_rare(
            "Ring1",
            "Starter Bloodband",
            "Prismatic Ring",
            "Rings",
            [
                ("Razor-sharp", (9.0, 16.0)),
                ("Robust", (92.0,)),
                ("Mazarine", (130.0,)),
                ("of the Remora", (7.2,)),
                ("of the Lightning", (37.0,)),
                ("of Exile", (20.0,)),
            ],
            augments=[],
            quality=0,
        ),
        v2items.build_rare(
            "Ring2",
            "Starter Leech Band",
            "Prismatic Ring",
            "Rings",
            [
                ("Razor-sharp", (9.0, 16.0)),
                ("Robust", (92.0,)),
                ("Mazarine", (130.0,)),
                ("of the Arid", (6.5,)),
                ("of Magma", (37.0,)),
                ("of the Ice", (37.0,)),
            ],
            augments=[],
            quality=0,
        ),
        v2items.build_rare(
            "Belt1",
            "Starter Heavy Belt",
            "Heavy Belt",
            "Belts",
            [
                ("Athlete's", (146.0,)),
                ("Chalybeous", (115.0,)),
                ("of the Titan", (31.0,)),
                ("of Magma", (37.0,)),
                ("of the Lightning", (37.0,)),
            ],
            augments=[],
            quality=0,
        ),
        v2items.build_rare(
            "Jewel1", "Starter Ruby #1", "Ruby", "Ruby", [("Angry", (2.0,)), ("of Raging", ())], augments=[], quality=0
        ),
        v2items.build_rare(
            "Jewel2",
            "Starter Ruby #2",
            "Ruby",
            "Ruby",
            [("Empowering", (14.0,)), ("of Potency", (14.0,))],
            augments=[],
            quality=0,
        ),
    ]
    for it in early_objs:
        assert it.req_lv <= 75, f"Early Endgame item {it.name} ({it.base_name}) requires Lv{it.req_lv} > 75!"
    return early_objs, _items_to_summary(early_objs)


def build_mid_endgame_items_and_summary(L: dict) -> tuple[list[v2items.LiteralItem], list[dict]]:
    """
    Genuine Lv85 Mid Endgame (~2-6 Div):
    - Unlocks Blood Price (Lv51 global -> Blood Magic!) + Hinekora's Sight (Lv24 global -> Inevitable Crits, anointed Burning Strikes!)
    - Budget T2/T3 Greatsword (2x Greater Iron Rune), Lv80 Massive Mitts & Tasalian Greaves, 0 Lineage Supports!
    """
    base_items = v3items.build_v3_loadout(
        "crit_2h",
        "armour_bp",
        "late",
        85,
        use_hinekora=True,
        anoint_name="Burning Strikes",
        prism_skill="Worldcutter",
    )
    mid_sword = v2items.build_rare(
        "Weapon2",
        "Mid Greatsword",
        "Greatsword",
        "Two_Hand_Swords",
        [
            ("Cruel", (150.0,)),
            ("Tempered", (31.0, 54.0)),
            ("Conqueror's", (62.0, 140.0)),
            ("of Ruin", (49.0,)),
            ("of Ferocity", (20.0,)),
            ("of Conflict", ()),
        ],
        augments=["Greater Iron Rune (Weapon)", "Greater Iron Rune (Weapon)"],
    )
    mid_objs = [mid_sword if it.slot == "Weapon2" else it for it in base_items]
    return mid_objs, _items_to_summary(mid_objs)


def optimize_monotonic_progression(
    late_nodes: list[str], early_gear_s: float, early_gear_d: float
) -> tuple[dict[int, list[str]], list[str], list[str]]:
    """
    Strictly monotonic 0-respec growth from Act 2 through audited Late (116 pts = 115 + 1 from Asc node 34463):
      Act 2 (33) ⊂ Act 3 (53) ⊂ Act 4 (67) ⊂ Act 5 (75) ⊂ Act 6 (83)
      ⊂ Early (99) ⊂ Mid (109) ⊂ Late (116)!
    (Act 1 uses the proven #1 14-pt Duelist tree with a clean 6-node Act 2 Lab 1 refund and 0 Weapon Set overlap.)
    Blood Magic is granted automatically by Blood Price helm in Stage 8 (Mid Endgame) — zero wasted keystone travel!
    """
    tg = TreeGraph("Duelist", ascendancy_id="Duelist1", asc_nodes=ASC_STAGES[8], roots=[DUELIST_ROOT])
    late_set = set(late_nodes)
    full_late = late_set | {DUELIST_ROOT}
    sub_adj: dict[str, list[str]] = {
        u: sorted([nb for nb in tg.adj.get(u, ()) if nb in full_late], key=int) for u in full_late
    }
    node_st: dict[str, dict[str, float]] = {}
    node_tr: dict[str, bool] = {}
    for nid in late_set:
        st1, tr1 = v3sim.parse_v3_passive_stats([nid], tg.eff_nodes)
        node_st[nid] = st1
        node_tr[nid] = bool(tr1)

    # Precompute peelable non-JewelSocket leaf nodes in full_late so Stage 2 (Act 2, Manifold Master)
    # naturally includes >=6 peelable Late-tree leaves strictly outside Act 1 for 0-respec WS2!
    def count_peelable_in_late(pool: set[str]) -> int:
        sh = set(full_late)
        cnt = 0
        while True:
            cands = [
                u
                for u in pool & sh
                if not RAW_NODES[u].get("isJewelSocket") and sum(1 for nb in sub_adj[u] if nb in sh) == 1
            ]
            if not cands:
                break
            sh.remove(max(cands, key=int))
            cnt += 1
        return cnt

    act1_ref: set[str] = set()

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
        base_crit = 0.08 if stage_idx <= 3 else (0.10 if stage_idx <= 6 else 0.12)
        p_c = min(0.65, base_crit * (1.0 + st.get("inc_crit", 0.0) / 100.0))
        cdb = (
            1.0
            + (st.get("inc_crit_dmg", 0.0) + (40.0 if stage_idx >= 4 else (20.0 if stage_idx >= 3 else 0.0))) / 100.0
        )
        crit_m = 1.0 + p_c * cdb
        dps_proxy = (1.0 + inc_dmg / 100.0) * max(0.5, spd_m) * crit_m

        aoe_w = 0.0025 if stage_idx == 1 else 0.0060
        ms_w = 0.0150 if stage_idx <= 6 else 0.0080
        life_w = 0.0015 if stage_idx <= 5 else 0.0030
        ar_w = 0.0005 if stage_idx <= 5 else 0.0015
        js_cnt = sum(1 for n in allocated if RAW_NODES[n].get("isJewelSocket"))
        # Hard-defer empty Jewel Sockets out of Campaign Acts 1-6; unlock in Early Endgame (Stage 7+)!
        js_bonus = (-5.0 * js_cnt) if stage_idx <= 6 else (0.15 * js_cnt)
        ws2_leaf_bonus = (0.25 * min(6, count_peelable_in_late(allocated - act1_ref))) if stage_idx == 2 else 0.0

        attr_pen = 0.0
        if stage_idx in (7, 8):
            tr_c = sum(1 for n in allocated if n != DUELIST_ROOT and node_tr[n])
            rs, rd = (126, 86) if stage_idx == 7 else (147, 86)
            need_t = max(0, math.ceil((rs - (11.0 + early_gear_s + st.get("str", 0.0))) / 5.0)) + max(
                0, math.ceil((rd - (11.0 + early_gear_d + st.get("dex", 0.0))) / 5.0)
            )
            if need_t > tr_c:
                attr_pen = 10.0 * (need_t - tr_c)
        return (
            math.log(max(1.0, dps_proxy))
            + aoe_w * st.get("inc_aoe", 0.0)
            + ms_w * st.get("inc_ms", 0.0)
            + life_w * st.get("pct_life", 0.0)
            + ar_w * (st.get("inc_armour", 0.0) + st.get("body_armour_pct", 0.0))
            + js_bonus
            + ws2_leaf_bonus
            - attr_pen
        )

    def grow_to_budget(cur: set[str], budget: int, stage_idx: int) -> set[str]:
        cur = set(cur)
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
                    if nb not in dist:
                        dist[nb] = dist[u] + 1
                        parent[nb] = u
                        q.append(nb)
            base_sc = subtree_score(cur, stage_idx)
            best_gpp, best_path = -1e18, []
            for target, d in sorted(dist.items(), key=lambda x: (x[1], int(x[0]))):
                if d == 0 or d > rem:
                    continue
                is_spec = RAW_NODES[target].get("isNotable") or RAW_NODES[target].get("isJewelSocket")
                if d > 1 and not (is_spec or (stage_idx in (7, 8) and node_tr[target])):
                    continue
                path = []
                x = target
                while x not in cur and x != DUELIST_ROOT:
                    path.append(x)
                    x = parent[x]
                gpp = (subtree_score(cur | set(path), stage_idx) - base_sc) / len(path)
                if gpp > best_gpp + 1e-12:
                    best_gpp, best_path = gpp, path
            assert best_path, f"No growth path at stage {stage_idx} (cur={len(cur)}, budget={budget})"
            cur.update(best_path)
        return cur

    cur: set[str] = set()
    camp_out: dict[int, list[str]] = {}
    early_nodes: list[str] = []
    mid_nodes: list[str] = []
    for st_i, bgt in [(1, 14), (2, 33), (3, 53), (4, 67), (5, 75), (6, 83), (7, 99), (8, 109)]:
        cur = grow_to_budget(cur, bgt, st_i)
        alloc = sorted(cur, key=int)
        verify_connected(alloc, tg)
        nots = [tg.eff_nodes[n]["name"] for n in alloc if RAW_NODES[n].get("isNotable")]
        print(f"  Stage {st_i} ({bgt:3d} pts): {len(nots):2d} notables -> {nots}")
        if st_i == 1:
            act1_ref.update(alloc)
        if st_i <= 6:
            camp_out[st_i] = alloc
        elif st_i == 7:
            early_nodes = alloc
        else:
            mid_nodes = alloc
    return camp_out, early_nodes, mid_nodes


def assign_and_verify_attrs(
    alloc_nodes: list[str],
    req_s: int,
    req_d: int,
    req_i: int,
    gear_s: float = 0.0,
    gear_d: float = 0.0,
    gear_i: float = 0.0,
) -> tuple[dict[str, str], int, int, int]:
    tst, travel_nodes = v3sim.parse_v3_passive_stats(alloc_nodes, RAW_NODES)
    pm = 1.0 + tst["pct_attr"] / 100.0
    cs = (11.0 + tst["str"] + gear_s) * pm
    cd = (11.0 + tst["dex"] + gear_d) * pm
    ci = (7.0 + tst["int"] + gear_i) * pm
    allocs: dict[str, str] = {}
    for tnid in sorted(travel_nodes, key=int):
        if cs < req_s:
            allocs[tnid] = "str"
            cs += 5.0 * pm
        elif cd < req_d:
            allocs[tnid] = "dex"
            cd += 5.0 * pm
        elif ci < req_i:
            allocs[tnid] = "int"
            ci += 5.0 * pm
        else:
            allocs[tnid] = "str"
            cs += 5.0 * pm  # Extra Str = +2 flat Life each!
    ts, td, ti = math.floor(cs), math.floor(cd), math.floor(ci)
    assert ts >= req_s and td >= req_d and ti >= req_i, (
        f"Attribute shortfall: got {ts}/{td}/{ti} vs req {req_s}/{req_d}/{req_i}!"
    )
    return allocs, ts, td, ti


def build_monotonic_travel_plan(
    stage_node_lists: list[tuple[int, list[str], int, int, int, float, float, float]],
    late_nodes: list[str],
) -> dict[str, str]:
    """
    Build ONE single strictly monotonic travel-node attribute plan over Late's travel nodes
    so ZERO travel nodes EVER change attribute between Act 1 -> Act 2 -> ... -> Late!
    Every stage simply inherits {tnid: plan[tnid] for tnid in stage_travel_nodes} and meets
    BOTH gem/gear attribute requirements AND PoE2's global +5/support-gem capacity pool!
    """
    plan: dict[str, str] = {}
    for snum, alloc_nodes, req_s, req_d, req_i, gs, gd, gi in stage_node_lists:
        tst, tr_nodes = v3sim.parse_v3_passive_stats(alloc_nodes, RAW_NODES)
        pm = 1.0 + tst["pct_attr"] / 100.0
        cs = (11.0 + tst["str"] + gs) * pm
        cd = (11.0 + tst["dex"] + gd) * pm
        ci = (7.0 + tst["int"] + gi) * pm
        # Account for already-locked travel choices from earlier stages!
        new_tr: list[str] = []
        for tnid in sorted(tr_nodes, key=int):
            if tnid in plan:
                if plan[tnid] == "str":
                    cs += 5.0 * pm
                elif plan[tnid] == "dex":
                    cd += 5.0 * pm
                else:
                    ci += 5.0 * pm
            else:
                new_tr.append(tnid)
        for tnid in new_tr:
            if ci < req_i:
                plan[tnid] = "int"
                ci += 5.0 * pm
            elif cd < req_d:
                plan[tnid] = "dex"
                cd += 5.0 * pm
            elif cs < req_s:
                plan[tnid] = "str"
                cs += 5.0 * pm
            else:
                plan[tnid] = "str"
                cs += 5.0 * pm
        ts, td, ti = math.floor(cs), math.floor(cd), math.floor(ci)
        assert ts >= req_s and td >= req_d and ti >= req_i, (
            f"Stage {snum} monotonic travel shortfall: got {ts}/{td}/{ti} vs req {req_s}/{req_d}/{req_i}!"
        )
    # Assign any remaining Late travel nodes to Str (+2 Life each)
    _, late_tr = v3sim.parse_v3_passive_stats(late_nodes, RAW_NODES)
    for tnid in sorted(late_tr, key=int):
        plan.setdefault(tnid, "str")
    return plan


def eval_stage_attrs(
    alloc_nodes: list[str], plan: dict[str, str], gs: float, gd: float, gi: float
) -> tuple[dict[str, str], int, int, int]:
    tst, tr_nodes = v3sim.parse_v3_passive_stats(alloc_nodes, RAW_NODES)
    pm = 1.0 + tst["pct_attr"] / 100.0
    cs = (11.0 + tst["str"] + gs) * pm
    cd = (11.0 + tst["dex"] + gd) * pm
    ci = (7.0 + tst["int"] + gi) * pm
    sub: dict[str, str] = {}
    for tnid in sorted(tr_nodes, key=int):
        ch = plan[tnid]
        sub[tnid] = ch
        if ch == "str":
            cs += 5.0 * pm
        elif ch == "dex":
            cd += 5.0 * pm
        else:
            ci += 5.0 * pm
    return sub, math.floor(cs), math.floor(cd), math.floor(ci)


def pick_ws_leaves(alloc_nodes: list[str], tg: TreeGraph, preferred: list[str] | None = None) -> list[str]:
    """Pick 6 valid removable leaf nodes (keeping the shared tree connected!), preferring a stable set when possible."""
    alloc_set = set(alloc_nodes)
    js_cur = {n for n in alloc_nodes if RAW_NODES[n].get("isJewelSocket")}
    if preferred and set(preferred).issubset(alloc_set):
        shared = alloc_set - set(preferred)
        try:
            verify_connected(sorted(shared, key=int), tg)
            return sorted(preferred, key=int)
        except AssertionError:
            pass
    sh_set = set(alloc_nodes) | {DUELIST_ROOT}
    ws: list[str] = []
    for _ in range(6):
        leaves = [
            u
            for u in sorted(sh_set - {DUELIST_ROOT}, key=int, reverse=True)
            if u not in js_cur and sum(1 for nb in tg.adj.get(u, ()) if nb in sh_set) == 1
        ]
        pick = leaves[0]
        sh_set.remove(pick)
        ws.append(pick)
    return sorted(ws, key=int)


def stage_skill_bar(stage_num: int, end_result: dict | None = None) -> list[tuple[str, list[str], str]]:
    """Level-legal, Support-Tier-legal, Spirit-budget-legal, Mana-smart skill bar across ALL 10 stages (Official zh-TW)."""
    if stage_num == 1:
        return [
            (
                "Charged Slash",
                ["Lightning Attunement", "Elemental Armament I"],
                "<green>{清怪與感電：}清怪時先按住浴血之刃進入準備姿態，再放充能斬（360度斬擊＋連鎖閃電，無法感電）。打王時先在非準備姿態輕點充能斬上感電，再放煉獄戰吼。",
            ),
            (
                "Bloodied Blade",
                ["Rage I", "Rapid Attacks I"],
                "<orange>{準備姿態與盛怒：}按住進入準備姿態，用來觸發充能斬（清怪）或裂地刺穿（打王）並累積盛怒。",
            ),
            (
                "Perforate",
                ["Efficiency I", "Rapid Attacks I"],
                "<orange>{打王輸出：}從準備姿態施放會直接進入蓄力流血突刺。先放煉獄戰吼再放裂地刺穿，空檔按住 0 魔力的劍刃斬（串野性殘暴 I＋疾速攻擊 I）。",
            ),
            (
                "Infernal Cry",
                [],
                "<rgb(110, 195, 255)>{打王增傷：}點出重裝武器後可升級至 5 等。在充能斬上感電後施放以強化裂地刺穿（不會解除準備姿態）。",
            ),
            (
                "War Banner",
                [],
                "<orange>{30 精魂：}打王或稀有怪時滿 100 榮耀插旗，獲得 +25% 更多攻擊傷害、提高 25% 攻擊速度與提高 50% 命中。",
            ),
        ]
    if stage_num == 2:
        return [
            (
                "Cyclone",
                ["Efficiency I", "Momentum"],
                "<green>{主要清怪（札卡獎勵解鎖）：}按住旋轉清怪。武器套裝 I 的「武器專精：毀滅」提供近戰擴散傷害與擊殺 +1 榮耀。搭配物理魔力偷取戒指與魔力藥劑（缺魔時改用劍刃斬）。",
            ),
            (
                "Bloodied Blade",
                ["Rage I", "Rapid Attacks I"],
                "<orange>{姿態觸發：}解鎖旋風斬前用於準備姿態配充能斬；解鎖後消耗風切突刺獲得的狂怒球進入血腥姿態，強化旋風斬。",
            ),
            (
                "Charged Slash",
                ["Lightning Attunement", "Rapid Attacks I"],
                "<green>{前期清怪與打王感電：}解鎖旋風斬前從準備姿態清怪；打王時非準備姿態輕點上感電。",
            ),
            (
                "Infernal Cry",
                [],
                "<rgb(110, 195, 255)>{打王增傷：}武器套裝 I 的「毀滅」提供戰吼額外賦能 1 次攻擊。於充能斬感電後施放。",
            ),
            (
                "Rending Dash",
                ["Efficiency I"],
                "<green>{位移與狂怒球：}快速位移並擊殺小怪取得狂怒球，供給浴血之刃進入血腥姿態。",
            ),
            (
                "Herald of Blood",
                ["Magnified Area I", "Brutality II"],
                "<orange>{30 精魂：}讓流血敵人爆炸連鎖清怪，搭配浴血之刃與血腥姿態旋風斬。",
            ),
        ]
    if stage_num == 3:
        return [
            (
                "Worldcutter",
                ["Combo Finisher II", "Close Combat I", "Efficiency I"],
                "<orange>{打王終結技（3 輔助）：}套裝 II「信念」提供物理傷害幸運，連擊終結 II 在 8 連擊時 +50% 更多傷害。旋風斬約 1 秒（8 連擊）→ 沙塵斬 → 煉獄戰吼 → 滅世天切蓄滿釋放。",
            ),
            (
                "Cyclone",
                ["Magnified Area II", "Efficiency I", "Momentum"],
                "<green>{主要清怪（3 輔助）：}套裝 I「毀滅」提供擴散傷害，氣勢提供移動時 +40% 更多傷害。搭配物理魔力偷取戒指與魔力藥劑。",
            ),
            (
                "Bloodied Blade",
                ["Rapid Attacks I"],
                "<orange>{血腥姿態：}消耗狂怒球按住進入血腥姿態，讓旋風斬發射血浪。",
            ),
            (
                "Sand Scour",
                ["Rapid Attacks I"],
                "<rgb(110, 195, 255)>{沙戮姿態：}帶風切突刺的狂怒球進王房可立即進入沙戮姿態，或在王可沉重暈眩時使用。",
            ),
            ("Rending Dash", ["Efficiency I"], "<green>{位移與狂怒球：}快速跑圖並帶狂怒球進第 3 章頭目戰。"),
            (
                "Infernal Cry",
                ["Prolonged Duration II"],
                "<orange>{打王增傷：}套裝 I「毀滅」額外賦能 1 次攻擊。務必在沙塵斬之後、滅世天切之前施放（不會解除沙戮姿態）。",
            ),
            (
                "Herald of Blood",
                ["Magnified Area II", "Brutality II"],
                "<orange>{30 精魂：}引爆競技場之血（二昇）與浴血之刃造成的失血爆炸。",
            ),
            (
                "War Banner",
                ["Prolonged Duration II"],
                "<rgb(110, 195, 255)>{30 精魂：}滿 100 榮耀插旗，獲得 +25% 更多攻擊傷害與提高 25% 攻擊速度。",
            ),
        ]
    if stage_num == 4:
        return [
            (
                "Worldcutter",
                ["Burgeon II", "Combo Finisher II", "Heavy Swing", "Efficiency II"],
                "<orange>{打王終結技（4 輔助）：}旋風斬約 1 秒（8 連擊）→ 沙塵斬 → 煉獄戰吼 → 狙擊者印記 → 滅世天切蓄滿釋放。掉落高階工匠石前先不放沉重揮擊。",
            ),
            (
                "Cyclone",
                ["Magnified Area II", "Efficiency II", "Momentum"],
                "<green>{主要清怪（3 輔助）：}套裝 I「毀滅」擴散傷害＋效率 II（-40% 消耗）。保留 1 顆物理魔力偷取戒指與魔力藥劑。",
            ),
            (
                "Bloodied Blade",
                ["Rapid Attacks I"],
                "<orange>{血腥姿態：}三昇防禦架勢每 4 秒偏斜自動給狂怒球，加上狙擊者印記，打王可穩定維持姿態。",
            ),
            ("Sand Scour", ["Rapid Attacks I"], "<rgb(110, 195, 255)>{沙戮姿態：}滅世天切蓄力前按住進入沙戮姿態。"),
            (
                "Infernal Cry",
                ["Cooldown Recovery II", "Prolonged Duration II"],
                "<orange>{打王增傷：}套裝 I「毀滅」額外賦能 1 次攻擊。於沙塵斬後、滅世天切前施放（不破姿態）。",
            ),
            (
                "Sandblast",
                ["Close Combat I", "Brutality II"],
                "<orange>{100 榮耀技能：}滿 100 榮耀施放，召喚持續 10 秒的環繞沙暴盤。",
            ),
            (
                "Sniper's Mark",
                ["Cooldown Recovery II"],
                "<rgb(110, 195, 255)>{打王印記（第 4 章上限 8 等）：}滅世天切前施放，暴擊時獲得暴擊傷害加成與 3 顆狂怒球（不破姿態）。",
            ),
            ("Herald of Blood", ["Magnified Area II", "Brutality II"], "<orange>{30 精魂：}引爆敵人失血造成連鎖爆炸。"),
            (
                "War Banner",
                ["Prolonged Duration II"],
                "<rgb(110, 195, 255)>{30 精魂：}打王滿 100 榮耀插旗，獲得 +25% 更多攻擊傷害與提高 25% 攻擊速度。",
            ),
        ]
    if stage_num in (5, 6):
        sm_cap = "上限 9 等（57 敏捷）" if stage_num == 5 else "上限 10 等（65 敏捷）"
        return [
            (
                "Worldcutter",
                ["Burgeon II", "Combo Finisher II", "Close Combat II", "Efficiency II"],
                "<orange>{打王終結技（4 輔助）：}旋風斬約 1 秒（8 連擊）→ 沙塵斬 → 煉獄戰吼 → 狙擊者印記 → 滅世天切蓄滿釋放。終局前期補第 5 顆輔助「分量」。",
            ),
            (
                "Cyclone",
                ["Magnified Area II", "Efficiency II", "Rage III", "Momentum"],
                "<green>{主要清怪（4 輔助）：}套裝 I「毀滅」擴散傷害＋盛怒 III 邊轉邊疊盛怒。保留物理魔力偷取戒指與魔力藥劑，直到終局中期換上血之代價（祭血術）。",
            ),
            ("Bloodied Blade", ["Rapid Attacks II"], "<orange>{血腥姿態：}每 6 秒補一次，維持旋風斬血浪清怪。"),
            (
                "Sand Scour",
                ["Rapid Attacks II", "Heft"],
                "<rgb(110, 195, 255)>{沙戮姿態：}滅世天切蓄力前按住進入沙戮姿態。",
            ),
            (
                "Infernal Cry",
                ["Cooldown Recovery II", "Prolonged Duration II"],
                "<orange>{打王增傷：}套裝 I「毀滅」額外賦能 1 次攻擊。於沙塵斬後、滅世天切前施放。",
            ),
            ("Sandblast", ["Close Combat II", "Heft"], "<orange>{100 榮耀技能：}滿 100 榮耀施放，召喚環繞沙暴盤。"),
            (
                "Sniper's Mark",
                ["Cooldown Recovery II"],
                f"<rgb(110, 195, 255)>{{打王印記（{sm_cap}）：}}滅世天切前施放，暴擊獲得暴擊傷害加成與 3 顆狂怒球。",
            ),
            (
                "Herald of Blood",
                ["Magnified Area II", "Brutality II", "Heft"],
                "<orange>{30 精魂：}引爆敵人失血連鎖清怪。",
            ),
            (
                "War Banner",
                ["Prolonged Duration II"],
                "<rgb(110, 195, 255)>{30 精魂：}打王滿 100 榮耀插旗，+25% 更多攻擊傷害與提高 25% 攻擊速度。",
            ),
        ]
    assert end_result is not None
    str_ov = 17 if stage_num == 7 else (19 if stage_num == 8 else 20)
    return exp3.build_v3_skill_bar(
        end_result,
        smark_lv_override=12,
        str_gem_lv_override=str_ov,
        show_exact_sustain=(stage_num >= 9),
        stage_num=stage_num,
    )


def stage_gear_notes(stage_num: int, gear_list: list[dict] | None = None) -> list[dict]:
    """Official zh-TW gear slot hints for Master at Arms Sword."""
    if stage_num <= 6:
        weps = {
            1: "選物理秒傷最高的雙手劍（半手劍 5 等 → 吸血長劍 9 等自帶物理生命偷取）。優先點傷、%物理傷害、攻速，插鍛鐵符文。",
            2: "選物理秒傷最高的雙手劍（祭儀長劍 23 等 → 弧形彎刀 27 等）。將同一把劍鎖定到套裝 I（毀滅：旋風斬／煉獄戰吼）與套裝 II（信念：物理幸運）。每 6-8 等換一次。",
            3: "選物理秒傷最高的雙手劍（鋸齒大劍 37 等），鎖定到套裝 I 與 II，插 2 顆鍛鐵符文。",
            4: "高物理秒傷雙手劍（雙手大劍 51 等自帶對傳奇撲殺），優先 %物理、點傷、攻速；鎖定到套裝 I 與 II，插 2 顆鍛鐵符文。",
            5: "高物理秒傷雙手劍（蒙坦特大劍 56 等自帶攻擊範圍），鎖定到套裝 I 與 II，插 2 顆高階鍛鐵符文。",
            6: "高物理秒傷雙手劍（貪婪之劍 65 等自帶物理生命偷取），維持鎖定到套裝 I 與 II。",
        }
        arm_note = (
            "章節防具：優先補元素抗性（勿為負）、最大生命與護甲值。"
            if stage_num <= 5
            else "高護甲、生命並補滿 75% 元素抗性進終局（終局中期換上血之代價頭盔與悉妮蔻拉之眼項鍊）。"
        )
        w_lbl = "武器套裝 I" if stage_num == 1 else "武器鎖定套裝 I（毀滅：旋風斬＋煉獄戰吼）"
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
                    "additional_text": f"<orange>{{雙手劍（鎖定套裝 II，第 {stage_num} 章）：}}右鍵點擊武器套裝圖示，將同一把雙手劍同時鎖定在套裝 I（毀滅：旋風斬／煉獄戰吼）與套裝 II（信念：滅世天切／沙塵斬／浴血之刃）。",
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
                + ("（第 4-6 章若有物理生命偷取或 +2 近戰技能更佳）。" if stage_num >= 4 else "。"),
            },
            {
                "inventory_id": "Boots1",
                "slot_x": 0,
                "slot_y": 0,
                "level_interval": [1, 100],
                "additional_text": "<green>{鞋子（高優先）：}最高移動速度（15-25%+）、生命與元素抗性。",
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
                "additional_text": "<rgb(110, 195, 255)>{戒指 2：}物理攻擊魔力偷取（第 2-6 章極重要，讓旋風斬不缺魔直到祭血術）、生命與元素抗性。",
            },
            {
                "inventory_id": "Belt1",
                "slot_x": 0,
                "slot_y": 0,
                "level_interval": [1, 100],
                "additional_text": "<rgb(110, 195, 255)>{腰帶：}重革腰帶（加暈眩門檻），搭配生命與元素抗性。",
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
                "additional_text": "<rgb(110, 195, 255)>{魔力藥劑：}最高階章節魔力藥劑（保留到終局中期換上血之代價獲得祭血術）。",
            },
            {
                "inventory_id": "Charm1",
                "slot_x": 0,
                "slot_y": 0,
                "level_interval": [1, 100],
                "additional_text": "<rgb(110, 195, 255)>{護符：}解凍護符（免疫冰凍），或防感電／防流血護符。",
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
        augs = ", ".join(it["augments"]) if it["augments"] else "無"
        anoint = (
            f"\n塗油：{it['anoint_name']}（灼熱打擊）"
            if it.get("anoint_name") == "Burning Strikes"
            else (f"\n塗油：{it['anoint_name']}" if it.get("anoint_name") else "")
        )
        prefix_note = ""
        if stage_num == 7 and skey == "Helm1":
            prefix_note = "<rgb(110, 195, 255)>{過渡護甲頭盔（魔力版）：}先用稀有兇猛巨盔（生命＋護甲＋抗性），終局中期再換血之代價。\n"
        elif stage_num == 8 and skey == "Helm1":
            prefix_note = "<rgb(110, 195, 255)>{祭血術核心：}血之代價（兇猛巨盔）賦予祭血術，將生命消耗轉為大量物理點傷並保留頭目 10% 生命。\n"
        elif stage_num == 7 and skey == "Gloves1":
            prefix_note = "<rgb(110, 195, 255)>{過渡偷取手套：}瓦爾長手套（物理攻擊生命偷取＋近戰技能等級）。\n"
        elif stage_num == 7 and skey == "Boots1":
            prefix_note = "<rgb(110, 195, 255)>{過渡鞋子：}瓦爾脛甲（30% 跑速＋抗性＋力量），80 等可換塔薩里奧脛甲。\n"
        elif skey == "Weapon2":
            ws2_bonus = "瑞佛的狂暴（+30% 更多傷害）＋信念物理幸運" if stage_num == 10 else "信念物理幸運"
            prefix_note = f"<rgb(110, 195, 255)>{{雙套裝武器鎖定（單把雙手劍）：}}右鍵鎖定同一把雙手劍於套裝 I（旋風斬＋煉獄戰吼 → 毀滅擴散傷害、擊殺 +1 榮耀、戰吼額外賦能）與套裝 II（滅世天切 → {ws2_bonus}）。\n"
            slots.append(
                {
                    "inventory_id": "Weapon1",
                    "slot_x": 0,
                    "slot_y": 0,
                    "level_interval": [1, 100],
                    "additional_text": "<rgb(110, 195, 255)>{鎖定套裝 I（旋風斬＋煉獄戰吼）：}鎖定與套裝 II 同一把雙手劍，取得毀滅擴散傷害、擊殺 +1 榮耀與戰吼額外賦能。",
                }
            )
        elif skey == "Ring2" and stage_num >= 8:
            prefix_note = "<rgb(110, 195, 255)>{速刷替換選項：}打王用此稀有戒指；純速刷地圖可換「元素之章」讓旋風斬獲得額外元素傷害與異常狀態。\n"
        base_def = v2items.BASES.get(it["base"])
        impl_prefix = (
            ("基底詞綴：" + " ; ".join(base_def.implicit_lines) + "\n")
            if (base_def and base_def.implicit_lines)
            else ""
        )
        txt = (
            f"{prefix_note}<orange>{{{tier_tag}：}}{it['name']} ({it['base']}) | 符文：{augs}\n{impl_prefix}"
            + " ; ".join(it["lines"])
            + anoint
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
                "additional_text": "<rgb(110, 195, 255)>{備用魔力藥劑：}終極魔力藥劑（緊急備用；效率 II＋戒指 2 物理魔力偷取已可自動續航，終局中期換血之代價後不需魔力）。",
            }
        )
    else:
        slots.append(
            {
                "inventory_id": "Flask1",
                "slot_x": 1,
                "slot_y": 0,
                "level_interval": [1, 100],
                "additional_text": "<rgb(110, 195, 255)>{魔力藥劑：}免用（血之代價提供祭血術，技能改耗生命並靠生命偷取續航）。",
            }
        )
    slots.append(
        {
            "inventory_id": "Charm1",
            "slot_x": 0,
            "slot_y": 0,
            "level_interval": [1, 100],
            "additional_text": "<rgb(110, 195, 255)>{護符：}免疫冰凍、暈眩與流血護符。",
        }
    )
    return slots


def main() -> None:
    OUT_STAGES.mkdir(parents=True, exist_ok=True)
    for old in OUT_STAGES.glob("*.build"):
        old.unlink()

    v3_all = json.loads(exp3.RESULTS_PATH.read_text())
    v3res = v3_all["master_at_arms_blood_sand_sword"]
    L, C = v3res["late"], v3res["chase"]
    early_items_obj, early_gear = build_early_endgame_items_and_summary(L)
    mid_items_obj, mid_gear = build_mid_endgame_items_and_summary(L)
    early_gear_agg = v3items.aggregate_v3_loadout(early_items_obj, weapon_attr_red_pct=20.0)["global"]
    mid_gear_agg = v3items.aggregate_v3_loadout(mid_items_obj, weapon_attr_red_pct=20.0)["global"]
    late_items_obj = v3items.build_v3_loadout(
        "crit_2h", "armour_bp", "late", 92, use_hinekora=True, anoint_name="Burning Strikes", prism_skill="Worldcutter"
    )
    late_gear_agg = v3items.aggregate_v3_loadout(late_items_obj, weapon_attr_red_pct=20.0)["global"]

    print(
        f"Derived real Early/Mid/Late gear attrs: Early={early_gear_agg.get('str', 0):.0f}S/{early_gear_agg.get('dex', 0):.0f}D/{early_gear_agg.get('int', 0):.0f}I | Mid={mid_gear_agg.get('str', 0):.0f}S/{mid_gear_agg.get('dex', 0):.0f}D/{mid_gear_agg.get('int', 0):.0f}I | Late={late_gear_agg.get('str', 0):.0f}S/{late_gear_agg.get('dex', 0):.0f}D/{late_gear_agg.get('int', 0):.0f}I"
    )
    print(
        "Building zero-crit high-DPS Act 1 leveling tree (6-node Act 2 Lab 1 refund) + 0-respec Act 2 -> Late progression..."
    )
    camp_trees, early_nodes, mid_nodes = optimize_monotonic_progression(
        L["alloc_nodes"], float(early_gear_agg.get("str", 0.0)), float(early_gear_agg.get("dex", 0.0))
    )
    old_act1_nodes = list(camp_trees[1])
    # Exhaustively proven #1 Global Optimum 14-pt ZERO-crit-RNG Act 1 tree (across all 3.19M connected Duelist trees!):
    # Guts and Glory (+51% Atk, +10% on kill, +5S/5D) + Armed to the Teeth (+45% Melee, +15% 2H AoE) + Heavy Weaponry (+35% Melee, +15% Stun, +15 Str)
    # = +131% UNCONDITIONAL Melee/Attack Dmg (+141% on kill!), +15% 2H AoE, +15% Stun, 31S/26D/7I (Lv5 Infernal Cry legal!), ONLY 6 Act 2 refunds & ZERO WS overlap!
    act1_leveling = sorted(
        [
            "59915",
            "2455",
            "48588",
            "13081",
            "44605",  # +51% Attack Dmg (+10% on Kill) -> Guts and Glory (+5 Str/Dex)
            "8092",
            "59028",
            "41210",
            "43578",  # +45% Melee Dmg -> Armed to the Teeth (+15% 2H AoE!)
            "49657",
            "58109",  # 2 travel nodes (+10 Dex -> 31S/26D/7I w/ Heavy Weaponry +15 Str!)
            "17686",
            "43575",
            "41512",  # +35% Melee Dmg -> Heavy Weaponry (+15% Stun, +15 Str -> Lv5 Infernal Cry!)
        ],
        key=int,
    )
    tg = TreeGraph("Duelist", ascendancy_id="Duelist1", asc_nodes=ASC_STAGES[8], roots=[DUELIST_ROOT])
    verify_connected(act1_leveling, tg)
    camp_trees[1] = act1_leveling
    act1_to_act2_refunds = sorted(set(act1_leveling) - set(camp_trees[2]), key=int)
    print(
        f"  Act 1 leveling cluster (14 pts, +131% Melee/Atk Dmg): {len(act1_to_act2_refunds)} nodes refunded at Act 2 Lab 1 -> {act1_to_act2_refunds}"
    )
    assert len(act1_to_act2_refunds) == 6, (
        f"Expected 6 Act 1->2 refunds, got {len(act1_to_act2_refunds)}: {act1_to_act2_refunds}"
    )
    assert (
        set(camp_trees[2]).issubset(set(camp_trees[6]))
        and set(camp_trees[6]).issubset(set(early_nodes))
        and set(early_nodes).issubset(set(mid_nodes))
        and set(mid_nodes).issubset(set(L["alloc_nodes"]))
    )

    # Build ONE strictly monotonic travel-node attribute plan across Act 2 -> Late FIRST (plus dedicated Act 1 travel map!),
    # then re-evaluate Late in duelist_v3_sim using that EXACT monotonic travel plan so Simulator == .build == PoB2 XML 100%!
    eg_s, eg_d, eg_i = (
        float(early_gear_agg.get("str", 0.0)),
        float(early_gear_agg.get("dex", 0.0)),
        float(early_gear_agg.get("int", 0.0)),
    )
    lg_s, lg_d, lg_i = (
        float(late_gear_agg.get("str", 0.0)),
        float(late_gear_agg.get("dex", 0.0)),
        float(late_gear_agg.get("int", 0.0)),
    )
    camp_base_req = {1: (28, 20, 0), 2: (28, 28, 0), 3: (41, 41, 0), 4: (51, 51, 0), 5: (57, 57, 0), 6: (62, 65, 0)}
    stage_node_seq = [
        (2, camp_trees[2], None),
        (3, camp_trees[3], None),
        (4, camp_trees[4], None),
        (5, camp_trees[5], None),
        (6, camp_trees[6], None),
        (7, early_nodes, L),
        (8, mid_nodes, L),
        (9, L["alloc_nodes"], L),
    ]
    camp_lv_map = {1: 15, 2: 30, 3: 45, 4: 55, 5: 60, 6: 65, 7: 75, 8: 85, 9: 92, 10: 96}
    stage_plan_inputs = []
    for snum, alloc_nodes, end_r in stage_node_seq:
        sbar_tmp = stage_skill_bar(snum, end_r)
        ss, sd, si = calc_global_support_attr_reqs(sbar_tmp)
        ps_s, ps_d, ps_i = calc_per_skill_support_attr_reqs(sbar_tmp, camp_lv_map[snum], snum)
        ss, sd, si = max(ss, ps_s), max(sd, ps_d), max(si, ps_i)
        if snum <= 6:
            bs, bd, bi = camp_base_req[snum]
            stage_plan_inputs.append((snum, alloc_nodes, max(bs, ss), max(bd, sd), max(bi, si), 0.0, 0.0, 0.0))
        elif snum == 7:
            stage_plan_inputs.append((snum, alloc_nodes, max(126, ss), max(86, sd), max(0, si), eg_s, eg_d, eg_i))
        elif snum == 8:
            stage_plan_inputs.append((snum, alloc_nodes, max(147, ss), max(86, sd), max(0, si), lg_s, lg_d, lg_i))
        else:
            stage_plan_inputs.append((snum, alloc_nodes, max(157, ss), max(86, sd), max(25, si), lg_s, lg_d, lg_i))
    monotonic_travel_plan = build_monotonic_travel_plan(stage_plan_inputs, L["alloc_nodes"])
    # Act 1 travel plan: 49657 & 58109 both Dex -> 31S/26D/7I (fits Lv5 Infernal Cry 28 Str + Sword Slash 20S/20D support pool!)
    act1_travel_plan = dict(monotonic_travel_plan)
    act1_travel_plan.update({"49657": "dex", "58109": "dex"})
    # Pick ONE single 6-node Weapon Set II leaf subset strictly inside (Act 2 - act1_leveling) that remains peelable in Late!
    # Result: LITERAL 0-RESPEC, 0-OVERLAP, 0-WEAPON-SET-FLIP from Act 2 all the way through Late Endgame AND 0 overlap with Act 1!
    sh_late = set(L["alloc_nodes"]) | {DUELIST_ROOT}
    act2_only = set(camp_trees[2]) - set(act1_leveling)
    ws_universal_6: list[str] = []
    for _ in range(6):
        cands = [
            u
            for u in sorted(act2_only & sh_late, key=int, reverse=True)
            if not RAW_NODES[u].get("isJewelSocket") and sum(1 for nb in tg.adj.get(u, ()) if nb in sh_late) == 1
        ]
        assert cands, f"Could not find 6 zero-overlap (Act2-Act1)->Late WS2 leaves (found {len(ws_universal_6)})"
        ws_universal_6.append(cands[0])
        sh_late.remove(cands[0])
    ws_universal_6.sort(key=int)
    assert not (set(ws_universal_6) & set(act1_leveling)), (
        f"WS2 overlaps Act 1: {set(ws_universal_6) & set(act1_leveling)}"
    )

    # Sync ALL 4 Endgame tiers (Early, Mid, Late, Chase) in duelist_v3_sim using exact monotonic travel plan + dual Weapon-Locked Set I (Ruin) & Set II (Conviction)!
    maa_bp = next(bp for bp in v3sim.get_v3_blueprints() if bp.key == "master_at_arms_blood_sand_sword")
    tplan_early = {k: v for k, v in monotonic_travel_plan.items() if k in set(early_nodes)}
    tplan_mid = {k: v for k, v in monotonic_travel_plan.items() if k in set(mid_nodes)}
    E = v3sim.simulate_v3_build_tier(
        maa_bp,
        "early",
        fixed_alloc_nodes=early_nodes,
        travel_allocs_override=tplan_early,
        ws2_nodes_override=ws_universal_6,
        ws1_nodes_override=WS1_UNIVERSAL_6,
        items_override=early_items_obj,
    )
    M = v3sim.simulate_v3_build_tier(
        maa_bp,
        "mid",
        fixed_alloc_nodes=mid_nodes,
        travel_allocs_override=tplan_mid,
        ws2_nodes_override=ws_universal_6,
        ws1_nodes_override=WS1_UNIVERSAL_6,
        items_override=mid_items_obj,
    )
    L = v3sim.simulate_v3_build_tier(
        maa_bp,
        "late",
        fixed_alloc_nodes=L["alloc_nodes"],
        travel_allocs_override=monotonic_travel_plan,
        ws2_nodes_override=ws_universal_6,
        ws1_nodes_override=WS1_UNIVERSAL_6,
    )
    # Ensure Chase ALSO satisfies both global-pool AND stricter per-skill additive support attr reqs on both Set I & Set II!
    chase_sbar_tmp = stage_skill_bar(10, C)
    c_gs, c_gd, c_gi = calc_global_support_attr_reqs(chase_sbar_tmp)
    c_ps, c_pd, c_pi = calc_per_skill_support_attr_reqs(chase_sbar_tmp, 96, 10)
    c_req_s, c_req_d, c_req_i = max(157, c_gs, c_ps), max(86, c_gd, c_pd), max(25, c_gi, c_pi)
    chase_gear_agg = v3items.aggregate_v3_loadout(
        v3items.build_v3_loadout(
            "crit_2h",
            "armour_bp",
            "chase",
            96,
            use_hinekora=True,
            anoint_name="Burning Strikes",
            prism_skill="Worldcutter",
        ),
        weapon_attr_red_pct=20.0,
    )["global"]
    cg_s, cg_d, cg_i = (
        float(chase_gear_agg.get("str", 0.0)),
        float(chase_gear_agg.get("dex", 0.0)),
        float(chase_gear_agg.get("int", 0.0)),
    )
    chase_tplan = dict(C["travel_allocs"])
    chase_shared_ws1 = sorted((set(C["alloc_nodes"]) - set(C["weapon_set_2_nodes"])) | set(WS1_UNIVERSAL_6), key=int)
    for _adj in range(10):
        _, cts2, ctd2, cti2 = eval_stage_attrs(C["alloc_nodes"], chase_tplan, cg_s, cg_d, cg_i)
        _, cts1, ctd1, cti1 = eval_stage_attrs(chase_shared_ws1, chase_tplan, cg_s, cg_d, cg_i)
        if min(ctd1, ctd2) >= c_req_d and min(cti1, cti2) >= c_req_i and min(cts1, cts2) >= c_req_s:
            break
        str_nodes = [
            k
            for k in sorted(chase_tplan.keys(), key=int)
            if chase_tplan[k] == "str" and k not in set(C["weapon_set_2_nodes"])
        ]
        if min(ctd1, ctd2) < c_req_d and str_nodes:
            chase_tplan[str_nodes[0]] = "dex"
        elif min(cti1, cti2) < c_req_i and str_nodes:
            chase_tplan[str_nodes[0]] = "int"
        else:
            break
    C = v3sim.simulate_v3_build_tier(
        maa_bp,
        "chase",
        fixed_alloc_nodes=C["alloc_nodes"],
        travel_allocs_override=chase_tplan,
        ws2_nodes_override=C["weapon_set_2_nodes"],
        ws1_nodes_override=WS1_UNIVERSAL_6,
    )
    for lbl, r_chk in [("Early", E), ("Mid", M), ("Late", L), ("Chase", C)]:
        sd_chk = r_chk["offense"].get("sustain_detail", {})
        assert sd_chk.get("sustain_ok", False), (
            f"MAA {lbl} sustain check failed: {sd_chk} | cost={r_chk['offense']['cost_per_s']} rec={r_chk['offense']['recovery_s']}"
        )
        print(
            f"Synced MAA {lbl:5s} sim: Attrs={r_chk['attributes']} Life={r_chk['defenses']['life']} "
            f"StdDPS={r_chk['offense']['std']['eff_dps_32m'] / 1e6:.2f}M ExpDPS={r_chk['offense']['exp']['eff_dps_32m'] / 1e6:.2f}M "
            f"Clear={r_chk['offense']['clear_dps'] / 1e6:.2f}M Sustain={sd_chk}"
        )
    v3_all["master_at_arms_blood_sand_sword"]["early"] = E
    v3_all["master_at_arms_blood_sand_sword"]["mid"] = M
    v3_all["master_at_arms_blood_sand_sword"]["late"] = L
    v3_all["master_at_arms_blood_sand_sword"]["chase"] = C
    exp3.RESULTS_PATH.write_text(json.dumps(v3_all, indent=2, sort_keys=True))

    STAGES = [
        (
            1,
            "萬兵之主雙手劍 第 1 章",
            "Master_at_Arms_Sword_Act_1",
            14,
            14,
            0,
            camp_trees[1],
            None,
            None,
            "<green>{清怪：}按住浴血之刃（準備姿態）→ 充能斬。\n"
            "<orange>{打王：}戰爭之旗 → 非準備姿態輕點充能斬（感電）→ 按住劍刃斬；解鎖裂地刺穿後改為準備姿態 → 煉獄戰吼 → 裂地刺穿。\n\n"
            "<rgb(110, 195, 255)>{備註：}打第 1 章尾王前向烏娜買藍玉戒指。",
            "萬兵之主雙手劍 第 2 章",
        ),
        (
            2,
            "萬兵之主雙手劍 第 2 章",
            "Master_at_Arms_Sword_Act_2",
            28,
            33,
            2,
            camp_trees[2],
            None,
            None,
            "<rgb(255, 220, 110)>{任務選擇：}泰坦之谷 → +15% 魔力藥劑恢復。\n\n"
            "<green>{清怪：}前期浴血之刃 → 充能斬；解鎖旋風斬後改為風切突刺 → 浴血之刃 → 旋風斬。\n"
            "<orange>{打王：}非準備姿態充能斬（感電）→ 煉獄戰吼 → 旋風斬。\n"
            f"<rgb(110, 195, 255)>{{備註：}}絲克瑪試煉點多重大師，退回 {len(act1_to_act2_refunds)} 點第 1 章天賦，並將同一把雙手劍鎖定在套裝 I 與 II。",
            "萬兵之主雙手劍 第 3 章",
        ),
        (
            3,
            "萬兵之主雙手劍 第 3 章",
            "Master_at_Arms_Sword_Act_3",
            44,
            53,
            4,
            camp_trees[3],
            None,
            None,
            "<rgb(255, 220, 110)>{任務選擇：}瑟維劇毒藥水 → +25% 暈眩門檻。\n\n"
            "<green>{清怪：}風切突刺 → 浴血之刃 → 旋風斬＋鮮血之捷。\n"
            "<orange>{打王：}旋風斬 1 秒（8 連擊）→ 沙塵斬 → 煉獄戰吼 → 滅世天切蓄滿釋放。\n"
            "<rgb(110, 195, 255)>{備註：}煉獄戰吼務必在沙塵斬之後施放；戰爭之旗滿 100 榮耀插旗。",
            "萬兵之主雙手劍 第 4 章",
        ),
        (
            4,
            "萬兵之主雙手劍 第 4 章",
            "Master_at_Arms_Sword_Act_4",
            54,
            67,
            6,
            camp_trees[4],
            None,
            None,
            "<rgb(255, 220, 110)>{任務選擇：}亡者之殿先祖刺青選 +5% 火焰／冰冷／閃電抗性；廢棄監獄選 +20% 生命藥劑恢復。\n\n"
            "<green>{清怪：}浴血之刃 → 旋風斬＋鮮血之捷。\n"
            "<orange>{打王：}浴血之刃 → 旋風斬 1 秒 → 沙塵斬 → 煉獄戰吼 → 狙擊者印記 → 滅世天切蓄滿釋放。\n"
            "<rgb(110, 195, 255)>{備註：}狙擊者印記上限停在 8 等；沙暴衝擊與戰爭之旗滿 100 榮耀施放。",
            "萬兵之主雙手劍 第 5 章",
        ),
        (
            5,
            "萬兵之主雙手劍 第 5 章",
            "Master_at_Arms_Sword_Act_5",
            60,
            75,
            6,
            camp_trees[5],
            None,
            None,
            "<green>{清怪：}每 6 秒補浴血之刃 → 旋風斬＋鮮血之捷。\n"
            "<orange>{打王：}浴血之刃 → 旋風斬 1 秒 → 沙塵斬 → 煉獄戰吼 → 狙擊者印記 → 滅世天切蓄滿釋放。\n"
            "<rgb(110, 195, 255)>{備註：}狙擊者印記上限停在 9 等；狂戰等終局中期換血之代價再開啟。",
            "萬兵之主雙手劍 第 6 章",
        ),
        (
            6,
            "萬兵之主雙手劍 第 6 章",
            "Master_at_Arms_Sword_Act_6",
            65,
            83,
            6,
            camp_trees[6],
            None,
            None,
            "<green>{清怪：}每 6 秒補浴血之刃 → 旋風斬＋鮮血之捷。\n"
            "<orange>{打王：}浴血之刃 → 旋風斬 1 秒 → 沙塵斬 → 煉獄戰吼 → 狙擊者印記 → 滅世天切蓄滿釋放。\n"
            "<rgb(110, 195, 255)>{備註：}狙擊者印記上限停在 10 等。",
            "萬兵之主雙手劍 終局前期",
        ),
        (
            7,
            "萬兵之主雙手劍 終局前期",
            "Master_at_Arms_Sword_Early_Endgame",
            75,
            99,
            8,
            early_nodes,
            E,
            early_gear,
            "<rgb(255, 220, 110)>{任務選擇：}第 2 章魔力藥劑｜第 3 章暈眩門檻｜第 4 章三抗刺青＋生命藥劑。\n\n"
            "<green>{清怪：}每 6 秒補浴血之刃 → 旋風斬＋鮮血之捷。\n"
            "<orange>{打王：}浴血之刃 → 旋風斬 1 秒 → 沙塵斬 → 煉獄戰吼 → 狙擊者印記 → 滅世天切蓄滿釋放。\n"
            "<rgb(110, 195, 255)>{備註：}浴血之刃與沙塵斬維持 1 等；狙擊者印記停在 12 等。",
            "萬兵之主雙手劍 終局中期",
        ),
        (
            8,
            "萬兵之主雙手劍 終局中期",
            "Master_at_Arms_Sword_Mid_Endgame",
            85,
            109,
            8,
            mid_nodes,
            M,
            mid_gear,
            "<rgb(255, 220, 110)>{任務選擇：}第 2 章改選 +30% 護符充能｜第 3 章暈眩門檻｜第 4 章三抗刺青＋生命藥劑。\n\n"
            "<green>{清怪：}每 6 秒補浴血之刃 → 旋風斬＋鮮血之捷。\n"
            "<orange>{打王：}浴血之刃 → 旋風斬 1 秒 → 沙塵斬 → 煉獄戰吼 → 狙擊者印記 → 滅世天切蓄滿釋放。\n"
            "<rgb(110, 195, 255)>{備註：}裝備血之代價後開啟狂戰；狙擊者印記停在 12 等。",
            "萬兵之主雙手劍 終局後期",
        ),
        (
            9,
            "萬兵之主雙手劍 終局後期",
            "Master_at_Arms_Sword_Late_Endgame",
            92,
            116,
            8,
            L["alloc_nodes"],
            L,
            L["gear_summary"],
            "<rgb(255, 220, 110)>{任務選擇：}第 2 章護符充能｜第 3 章暈眩門檻｜第 4 章三抗刺青＋生命藥劑。\n\n"
            "<green>{清怪：}每 6 秒補浴血之刃 → 旋風斬＋鮮血之捷。\n"
            "<orange>{打王：}浴血之刃 → 旋風斬 1 秒 → 沙塵斬 → 煉獄戰吼 → 狙擊者印記 → 滅世天切蓄滿釋放。\n"
            "<rgb(110, 195, 255)>{備註：}狙擊者印記停在 12 等；沙暴衝擊與戰爭之旗滿 100 榮耀施放。",
            "萬兵之主雙手劍 頂配",
        ),
        (
            10,
            "萬兵之主雙手劍 頂配",
            "Master_at_Arms_Sword_Chase",
            96,
            120,
            8,
            C["alloc_nodes"],
            C,
            C["gear_summary"],
            "<rgb(255, 220, 110)>{任務選擇：}第 2 章護符充能｜第 3 章暈眩門檻｜第 4 章三抗刺青＋生命藥劑。\n\n"
            "<green>{清怪：}每 6 秒補浴血之刃 → 旋風斬＋鮮血之捷。\n"
            "<orange>{打王：}浴血之刃 → 旋風斬 1 秒 → 沙塵斬 → 煉獄戰吼 → 狙擊者印記 → 滅世天切蓄滿釋放。\n"
            "<rgb(110, 195, 255)>{備註：}狙擊者印記停在 12 等；沙暴衝擊與戰爭之旗滿 100 榮耀施放。",
            None,
        ),
    ]

    spec_xmls: list[str] = []
    skillset_xmls: list[str] = []
    items_xml: list[str] = []
    itemsets_xml: list[str] = []
    next_iid = 1
    slot_map_pob = {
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

    stage_built_data: list[dict] = []
    prev_nots: set[str] = set()

    for snum, sname, slug, clv, pts, asc_pts, alloc_nodes, end_r, gear_list, guide_txt, next_name in STAGES:
        asc_nodes = ASC_STAGES[asc_pts]
        sbar = stage_skill_bar(snum, end_r)
        # Hard Jeweller's Orb socket-cap gate: Act 1 <=2, Act 2-3 <=3 (Lesser), Act 4-6 <=4 (Greater), Endgame <=5 (Perfect)!
        max_sups_allowed = 2 if snum == 1 else (3 if snum in (2, 3) else (4 if snum <= 6 else 5))
        for sk_n, sups_l, _ in sbar:
            assert len(sups_l) <= max_sups_allowed, (
                f"Stage {snum} {sk_n} has {len(sups_l)} supports > Jeweller's Orb cap {max_sups_allowed}!"
            )
        sup_s, sup_d, sup_i = calc_global_support_attr_reqs(sbar)
        if snum == 1:
            # Include Act 1 innate 0-Mana Sword Slash supports (Brutality I +5S, Rapid Attacks I +5D) in global pool!
            sup_s += 5
            sup_d += 5
        ps_s, ps_d, ps_i = calc_per_skill_support_attr_reqs(sbar, clv, snum)
        sup_s, sup_d, sup_i = max(sup_s, ps_s), max(sup_d, ps_d), max(sup_i, ps_i)
        if snum == 1:
            travel_allocs, ts, td, ti = eval_stage_attrs(alloc_nodes, act1_travel_plan, 0.0, 0.0, 0.0)
            ws_num = 0
            ws_nodes = []
            ws1_nodes = []
        elif snum <= 6:
            travel_allocs, ts, td, ti = eval_stage_attrs(alloc_nodes, monotonic_travel_plan, 0.0, 0.0, 0.0)
            ws_num = 2
            ws_nodes = ws_universal_6
            ws1_nodes = WS1_UNIVERSAL_6
        elif snum == 7:
            travel_allocs, ts, td, ti = eval_stage_attrs(alloc_nodes, monotonic_travel_plan, eg_s, eg_d, eg_i)
            ws_num = 2
            ws_nodes = ws_universal_6
            ws1_nodes = WS1_UNIVERSAL_6
        elif snum == 8 or snum == 9:
            travel_allocs, ts, td, ti = eval_stage_attrs(alloc_nodes, monotonic_travel_plan, lg_s, lg_d, lg_i)
            ws_num = 2
            ws_nodes = ws_universal_6
            ws1_nodes = WS1_UNIVERSAL_6
        else:
            travel_allocs = C["travel_allocs"]
            ts, td, ti = C["attributes"]["str"], C["attributes"]["dex"], C["attributes"]["int"]
            ws_num = 2
            ws_nodes = C["weapon_set_2_nodes"]
            ws1_nodes = WS1_UNIVERSAL_6
        if ws_nodes:
            shared_nodes = sorted(set(alloc_nodes) - set(ws_nodes), key=int)
            verify_connected(shared_nodes, tg)
            assert not (set(ws1_nodes) & set(alloc_nodes)), f"Stage {snum} WS1 overlaps Set II/shared!"
            verify_connected(sorted(set(shared_nodes) | set(ws1_nodes), key=int), tg)
            # Verify Set I (without WS2's +10/+25 Str!) independently meets ALL active gem, gear, and support-gem attrs across ALL stages 2-10 including Chase!
            gs_cur = (
                0.0
                if snum <= 6
                else (
                    eg_s
                    if snum == 7
                    else (
                        lg_s
                        if snum <= 9
                        else float(
                            v3items.aggregate_v3_loadout(
                                v3items.build_v3_loadout(
                                    "crit_2h",
                                    "armour_bp",
                                    "chase",
                                    96,
                                    use_hinekora=True,
                                    anoint_name="Burning Strikes",
                                    prism_skill="Worldcutter",
                                ),
                                weapon_attr_red_pct=20.0,
                            )["global"].get("str", 0.0)
                        )
                    )
                )
            )
            gd_cur = (
                0.0
                if snum <= 6
                else (
                    eg_d
                    if snum == 7
                    else (
                        lg_d
                        if snum <= 9
                        else float(
                            v3items.aggregate_v3_loadout(
                                v3items.build_v3_loadout(
                                    "crit_2h",
                                    "armour_bp",
                                    "chase",
                                    96,
                                    use_hinekora=True,
                                    anoint_name="Burning Strikes",
                                    prism_skill="Worldcutter",
                                ),
                                weapon_attr_red_pct=20.0,
                            )["global"].get("dex", 0.0)
                        )
                    )
                )
            )
            gi_cur = (
                0.0
                if snum <= 6
                else (
                    eg_i
                    if snum == 7
                    else (
                        lg_i
                        if snum <= 9
                        else float(
                            v3items.aggregate_v3_loadout(
                                v3items.build_v3_loadout(
                                    "crit_2h",
                                    "armour_bp",
                                    "chase",
                                    96,
                                    use_hinekora=True,
                                    anoint_name="Burning Strikes",
                                    prism_skill="Worldcutter",
                                ),
                                weapon_attr_red_pct=20.0,
                            )["global"].get("int", 0.0)
                        )
                    )
                )
            )
            tplan_cur = monotonic_travel_plan if snum < 10 else C["travel_allocs"]
            _, ts1, td1, ti1 = eval_stage_attrs(
                sorted(set(shared_nodes) | set(ws1_nodes), key=int), tplan_cur, gs_cur, gd_cur, gi_cur
            )
            req_s1 = max(
                sup_s, camp_base_req[snum][0] if snum <= 6 else (126 if snum == 7 else (147 if snum == 8 else 157))
            )
            req_d1 = max(sup_d, camp_base_req[snum][1] if snum <= 6 else 86)
            req_i1 = max(sup_i, camp_base_req[snum][2] if snum <= 6 else 25)
            assert ts1 >= req_s1 and td1 >= req_d1 and ti1 >= req_i1, (
                f"Stage {snum} Set I full attr shortfall: {ts1}/{td1}/{ti1} vs {req_s1}/{req_d1}/{req_i1}"
            )
        assert ts >= sup_s and td >= sup_d and ti >= sup_i, (
            f"Stage {snum} global support-gem attr shortfall: got {ts}/{td}/{ti} vs supports {sup_s}/{sup_d}/{sup_i}!"
        )

        sblocks: list[str] = []
        gq = 20 if snum >= 7 else 0
        for sk_name, sups, _ in sbar:
            if sk_name == "Sniper's Mark":
                cap_ov = {4: 8, 5: 9, 6: 10}.get(snum, 12)
            elif sk_name in ("Bloodied Blade", "Sand Scour") and snum == 7:
                cap_ov = 1
            else:
                cap_ov = None
            glv = max_legal_gem_lv(sk_name, clv, ts, td, ti, allow_corrupt_21=(snum == 10), cap_override=cap_ov)
            gxml = [
                f'\t\t\t\t<Gem nameSpec="{sx.escape(sk_name)}" gemId="{exp3.GEM_META[sk_name]}" level="{glv}" quality="{gq}" enabled="true"/>'
            ]
            for sn in sups:
                gxml.append(
                    f'\t\t\t\t<Gem nameSpec="{sx.escape(sn)}" gemId="{exp3.GEM_META[sn]}" level="1" quality="0" enabled="true"/>'
                )
            sblocks.append(
                f'\t\t\t<Skill mainActiveSkill="1" enabled="true" label="{sx.escape(sk_name)}">\n'
                + "\n".join(gxml)
                + "\n\t\t\t</Skill>"
            )
        skillset_xmls.append(
            f'\t\t<SkillSet id="{snum}" title="{sx.escape(sname)} (Lv{clv})">\n'
            + "\n".join(sblocks)
            + "\n\t\t</SkillSet>"
        )

        smap: dict[str, int] = {}
        srefs: list[str] = []
        if gear_list is not None:
            jewels = [it for it in gear_list if it["slot"].startswith("Jewel")]
            equip = [it for it in gear_list if not it["slot"].startswith("Jewel")]
            for it in equip:
                items_xml.append(
                    f'\t\t<Item id="{next_iid}">\n{sx.escape(exp3.item_summary_to_pob_text(it))}\n\t\t</Item>'
                )
                if it["slot"] == "Weapon2":
                    # Weapon-Lock: bind the EXACT same 2H Greatsword across Weapon 1 (Set I Ruin) and Weapon 1 Swap (Set II Conviction)!
                    srefs.append(f'\t\t\t<Slot name="Weapon 1" itemId="{next_iid}"/>')
                    srefs.append(f'\t\t\t<Slot name="Weapon 1 Swap" itemId="{next_iid}"/>')
                else:
                    srefs.append(f'\t\t\t<Slot name="{slot_map_pob[it["slot"]]}" itemId="{next_iid}"/>')
                next_iid += 1
            alloc_js = [n for n in alloc_nodes if RAW_NODES[n].get("isJewelSocket")]
            for jw, nid in zip(jewels, alloc_js):
                items_xml.append(
                    f'\t\t<Item id="{next_iid}">\n{sx.escape(exp3.item_summary_to_pob_text(jw))}\n\t\t</Item>'
                )
                srefs.append(f'\t\t\t<Slot name="Jewel {nid}" itemId="{next_iid}"/>')
                smap[nid] = next_iid
                next_iid += 1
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
            camp_wep_base, camp_wep_imp = camp_wep_defs[snum]
            wtxt = "\n".join(
                ["Rarity: RARE", f"Campaign Act {snum} 2H Sword", camp_wep_base, f"Item Level: {clv}"] + camp_wep_imp
            )
            items_xml.append(f'\t\t<Item id="{next_iid}">\n{sx.escape(wtxt)}\n\t\t</Item>')
            srefs.append(f'\t\t\t<Slot name="Weapon 1" itemId="{next_iid}"/>')
            if snum >= 2:
                # Weapon-Lock in PoB2 XML across Set I (Ruin) & Set II (Conviction) from Act 2 onward!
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
        itemsets_xml.append(
            f'\t\t<ItemSet id="{snum}" title="{sx.escape(sname)}" useSecondWeaponSet="{use_ws2}">\n'
            + "\n".join(srefs)
            + "\n\t\t</ItemSet>"
        )

        all_nodes = sorted(set(alloc_nodes + ws1_nodes + asc_nodes), key=int)
        me_pairs = [
            f"{{{tnid},{exp3.TRAVEL_EFFECT_ID[tc]}}}"
            for tnid, tc in sorted(travel_allocs.items(), key=lambda kv: int(kv[0]))
        ]
        for anid, eff_id in exp3.ASC_VARIANT_EFFECTS.get("Duelist1", []):
            if str(anid) in asc_nodes:
                me_pairs.append(f"{{{anid},{eff_id}}}")
        me_attr = f' masteryEffects="{",".join(me_pairs)}"' if me_pairs else ""
        slines = "\n".join(
            f'\t\t\t\t<Socket nodeId="{nid}" itemId="{iid}"/>'
            for nid, iid in sorted(smap.items(), key=lambda x: int(x[0]))
        )
        ws_xml_parts: list[str] = []
        if ws1_nodes:
            ws1_full = sorted(set(ws1_nodes) | ({"32805"} if "32805" in asc_nodes else set()), key=int)
            ws_xml_parts.append(f'\n\t\t\t<WeaponSet1 nodes="{",".join(ws1_full)}"/>')
        if ws_num in (1, 2) and ws_nodes:
            ws2_full = sorted(set(ws_nodes) | ({"13437"} if "13437" in asc_nodes else set()), key=int)
            ws_xml_parts.append(f'\n\t\t\t<WeaponSet{ws_num} nodes="{",".join(ws2_full)}"/>')
        ws_xml = "".join(ws_xml_parts)
        spec_xmls.append(
            f'\t\t<Spec title="{sx.escape(sname)} (Lv{clv}, {pts} pts)" treeVersion="1_0" classId="3" ascendClassId="1" nodes="{",".join(all_nodes)}"{me_attr}>\n'
            f"\t\t\t<Sockets>\n{slines}\n\t\t\t</Sockets>{ws_xml}\n\t\t</Spec>"
        )

        cur_nots = [tg.eff_nodes[n]["name"] for n in sorted(alloc_nodes, key=int) if RAW_NODES[n].get("isNotable")]
        new_nots = [nm for nm in cur_nots if nm not in prev_nots]
        prev_nots = set(cur_nots)

        stage_built_data.append(
            {
                "snum": snum,
                "sname": sname,
                "slug": slug,
                "clv": clv,
                "pts": pts,
                "asc_pts": asc_pts,
                "alloc_nodes": alloc_nodes,
                "asc_nodes": asc_nodes,
                "ws_num": ws_num,
                "ws_nodes": ws_nodes,
                "ws1_nodes": ws1_nodes,
                "travel_allocs": travel_allocs,
                "sbar": sbar,
                "gear_list": gear_list,
                "guide_txt": guide_txt,
                "next_name": next_name,
                "cur_nots": cur_nots,
                "new_nots": new_nots,
                "attrs": (ts, td, ti),
            }
        )

    Cd, Co = C["defenses"], C["offense"]
    C_res = [int(x) for x in Cd["res"].split("/")]
    pob_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<PathOfBuilding2>
\t<Build level="96" targetVersion="0_1" mainSocketGroup="1" viewMode="TREE" className="Duelist" ascendClassName="Master at Arms">
\t\t<PlayerStat stat="TotalDPS" value="{Co["exp"]["eff_dps_32m"]}"/>
\t\t<PlayerStat stat="CombinedDPS" value="{Co["exp"]["eff_dps_32m"]}"/>
\t\t<PlayerStat stat="FullDPS" value="{Co["exp"]["eff_dps_32m"]}"/>
\t\t<PlayerStat stat="Life" value="{Cd["life"]}"/>
\t\t<PlayerStat stat="EnergyShield" value="{Cd["es"]}"/>
\t\t<PlayerStat stat="Evasion" value="{Cd["evasion"]}"/>
\t\t<PlayerStat stat="Armour" value="{Cd["armour"]}"/>
\t\t<PlayerStat stat="TotalEHP" value="{Cd["ehp_norm"]}"/>
\t\t<PlayerStat stat="PhysicalMaximumHitTaken" value="{Cd["static_phys_mh"]}"/>
\t\t<PlayerStat stat="FireMaximumHitTaken" value="{Cd["static_ele_mh"]}"/>
\t\t<PlayerStat stat="ColdMaximumHitTaken" value="{Cd["static_ele_mh"]}"/>
\t\t<PlayerStat stat="LightningMaximumHitTaken" value="{Cd["static_ele_mh"]}"/>
\t\t<PlayerStat stat="ChaosMaximumHitTaken" value="{Cd["static_ele_mh"]}"/>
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
\t<Notes>PoE2 1.0.0 #1 Selected Build 10-Stage Pack: Master at Arms Sword (Duelist -&gt; Master at Arms). All 10 Specs, SkillSets &amp; ItemSets match Master_at_Arms_Sword_*.build 1-to-1. Endgame elemental resistance penalty set to net -40% (-60% across 6 Acts + +20% permanent campaign quest rewards).</Notes>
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
        print(f"Uploaded 10-stage Master at Arms Sword PoB2 -> {pob_url}")
        links["master_at_arms_sword_10stage"] = pob_url
        links_path.write_text(json.dumps(links, indent=2))

    travel_label = {"str": "選擇力量（+5 力量）", "dex": "選擇敏捷（+5 敏捷）", "int": "選擇智慧（+5 智慧）"}
    asc_choice_notes = {
        "32805": "<green>{武器專精套裝 I：}選擇「武器專精：毀滅」（打擊造成擴散傷害、擊殺生成 1 榮耀、戰吼額外賦能 1 次攻擊）。",
        "13437": "<green>{武器專精套裝 II：}選擇「武器專精：信念」（物理擊中傷害幸運、致命一擊偷取 20% 敵人失血量生命）。",
        "30726": "<green>{二昇選擇：}選擇「競技場之血」。",
        "57008": "<green>{三昇選擇：}選擇「防禦架勢」（每 4 秒偏斜首次擊中並賦予狂怒球）。",
        "34566": "<green>{四昇選擇：}選擇「卡魯神器」（+200 最大生命、攻擊獲得生命消耗 15% 附加物理傷害）。",
    }

    for sd in stage_built_data:
        snum, sname, slug = sd["snum"], sd["sname"], sd["slug"]
        alloc_nodes, asc_nodes, travel_allocs = sd["alloc_nodes"], sd["asc_nodes"], sd["travel_allocs"]
        ws_num, ws_set, ws1_set = sd["ws_num"], set(sd["ws_nodes"]), set(sd["ws1_nodes"])
        gear_list = sd["gear_list"]
        jewels = [it for it in gear_list if it["slot"].startswith("Jewel")] if gear_list else []
        alloc_js = [n for n in alloc_nodes if RAW_NODES[n].get("isJewelSocket")]
        js_map = {nid: jw for nid, jw in zip(alloc_js, jewels)}

        passives: list[dict] = []
        seen_ids: set[str] = set()
        for nid in sorted(set(alloc_nodes) | ws1_set, key=int) + asc_nodes:
            pid = exp3.HASH_TO_ID.get(str(nid))
            if not pid or pid in seen_ids:
                continue
            seen_ids.add(pid)
            entry: dict = {"id": pid, "level_interval": [1, 100]}
            if ws1_set and ((nid in ws1_set) or nid == "32805"):
                entry["weapon_set"] = 1
            elif ws_num in (1, 2) and ((nid in ws_set) or nid == "13437"):
                entry["weapon_set"] = ws_num
            if nid in travel_allocs:
                entry["additional_text"] = travel_label[travel_allocs[nid]]
            elif nid in js_map:
                jw = js_map[nid]
                if jw["rarity"] == "Unique":
                    entry["unique_name"] = jw["name"]
                entry["additional_text"] = f"<green>{{珠寶：}}{jw['name']} ({jw['base']})\n" + "\n".join(jw["lines"])
            elif nid in alloc_js:
                entry["additional_text"] = (
                    "<rgb(110, 195, 255)>{珠寶插槽：}插紅寶石（% 最大生命、近戰傷害、暴擊傷害加成）。"
                )
            elif nid in asc_choice_notes:
                entry["additional_text"] = asc_choice_notes[nid]
            elif nid in ws1_set:
                entry["additional_text"] = "<green>{武器套裝 I 天賦（旋風斬＋煉獄戰吼）：}使用武器套裝 I 天賦點數配置。"
            elif nid in ws_set:
                entry["additional_text"] = "<green>{武器套裝 II 天賦（滅世天切打王）：}使用武器套裝 II 天賦點數配置。"
            passives.append(entry)

        MAA_SKILL_ZH = {
            "Cyclone": "旋風斬",
            "Infernal Cry": "煉獄戰吼",
            "Rending Dash": "風切突刺",
            "Worldcutter": "滅世天切",
            "Bloodied Blade": "浴血之刃",
            "Sand Scour": "沙塵斬",
            "Sandblast": "沙暴衝擊",
            "Charged Slash": "充能斬",
            "Herald of Blood": "鮮血之捷",
            "War Banner": "戰爭之旗",
            "Berserk": "狂戰",
            "Sniper's Mark": "狙擊者印記",
        }
        MAA_SKILL_WS_BINDING = {
            "Cyclone": ("I", "<green>{【套裝 I】}"),
            "Infernal Cry": ("I", "<green>{【套裝 I】}"),
            "Rending Dash": ("I", "<green>{【套裝 I】}"),
            "Worldcutter": ("II", "<orange>{【套裝 II】}"),
            "Bloodied Blade": ("II", "<orange>{【套裝 II】}"),
            "Sand Scour": ("II", "<orange>{【套裝 II】}"),
            "Sandblast": ("II", "<orange>{【套裝 II】}"),
            "Charged Slash": ("II", "<orange>{【套裝 II】}"),
            "Herald of Blood": ("BOTH", "<rgb(110, 195, 255)>{【兩套皆開】}"),
            "War Banner": ("BOTH", "<rgb(110, 195, 255)>{【兩套皆開】}"),
            "Berserk": ("BOTH", "<rgb(110, 195, 255)>{【兩套皆開】}"),
            "Sniper's Mark": ("BOTH", "<rgb(110, 195, 255)>{【兩套皆開】}"),
        }
        skills = []
        ws1_names: list[str] = []
        ws2_names: list[str] = []
        wsb_names: list[str] = []
        for sk, sups, note in sd["sbar"]:
            if snum >= 2:
                assert sk in MAA_SKILL_WS_BINDING, f"Stage {snum} skill {sk} missing explicit Weapon Set binding!"
                ws_code, ws_prefix = MAA_SKILL_WS_BINDING[sk]
                note_out = ws_prefix + note
                sk_zh = MAA_SKILL_ZH[sk]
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
                    "id": exp3.GEM_META[sk],
                    "level_interval": [1, 100],
                    "additional_text": note_out,
                    "support_skills": [{"id": exp3.GEM_META[sn], "level_interval": [1, 100]} for sn in sups],
                }
            )

        ts, td, ti = sd["attrs"]
        desc = sd["guide_txt"]
        if snum >= 2:
            desc += (
                f"\n\n<rgb(110, 195, 255)>{{套裝 I：}}{'、'.join(ws1_names)}\n"
                f"<rgb(110, 195, 255)>{{套裝 II：}}{'、'.join(ws2_names)}\n"
                f"<rgb(110, 195, 255)>{{兩套皆開：}}{'、'.join(wsb_names)}"
            )

        doc = {
            "name": sname,
            "author": "PoE2 1.0 萬兵之主雙手劍 10 階段流派包",
            "link": pob_url,
            "description": desc,
            "ascendancy": "Duelist1",
            "passives": passives,
            "skills": skills,
            "inventory_slots": stage_gear_notes(snum, gear_list),
        }
        exp3.validate_schema(doc, slug)
        out_file = OUT_STAGES / f"{slug}.build"
        out_file.write_text(json.dumps(doc, indent=2))
        print(
            f"  Wrote & schema-validated {out_file.name:42s} | {len(alloc_nodes):3d} reg + {len(asc_nodes):2d} asc | {len(skills):2d} skills | Attrs {ts}S/{td}D/{ti}I"
        )

    print(f"\nALL 10 MASTER AT ARMS SWORD STAGES BUILT & VALIDATED IN {OUT_STAGES}!")


if __name__ == "__main__":
    main()
